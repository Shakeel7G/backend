from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List, Optional
import subprocess
import asyncio
import json
import os
from datetime import datetime
import pytz
import re
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# LOCAL IMPORT
from scraper_pnp.time_checker import within_crawl_window

# ------------------------------------
#          FASTAPI APP SETUP
# ------------------------------------

app = FastAPI(
    title="Retailer Scraper & Product Search API",
    version="3.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ------------------------------------
#         RESPONSE MODELS
# ------------------------------------

class ScrapeResponse(BaseModel):
    status: str
    message: str
    task_id: Optional[str] = None
    timestamp: str

class ScrapeStatus(BaseModel):
    task_id: str
    status: str
    products_scraped: int
    start_time: str
    end_time: Optional[str] = None

scrape_jobs = {}

# ------------------------------------
#             ROOT
# ------------------------------------

@app.get("/")
async def root():
    return {
        "message": "Retailer Scraper API is running!",
        "status": "active",
        "endpoints": {
            "status": "/scrape/status",
            "start_scraping": "/scrape/start (POST)",
            "get_results": "/scrape/results",
            "search_products": "/products/search",
            "all_products": "/products/all",
            "docs": "/docs"
        }
    }

# ------------------------------------
#          SCRAPER ENDPOINTS
# ------------------------------------

@app.get("/scrape/status")
async def scrape_status():
    allowed, message = within_crawl_window()
    return {
        "scraping_allowed": allowed,
        "message": message,
        "window_utc": "04:00-08:45",
        "window_sast": "06:00-10:45",
        "current_utc": datetime.now(pytz.utc).strftime('%Y-%m-%d %H:%M:%S UTC'),
        "current_sast": datetime.now(pytz.timezone('Africa/Johannesburg')).strftime('%Y-%m-%d %H:%M:%S SAST')
    }

@app.post("/scrape/start", response_model=ScrapeResponse)
async def start_scrape(background_tasks: BackgroundTasks):
    allowed, message = within_crawl_window()

    if not allowed:
        raise HTTPException(status_code=423, detail=f"Scraping not allowed: {message}")

    task_id = datetime.now().strftime("%Y%m%d_%H%M%S")

    scrape_jobs[task_id] = {
        "status": "running",
        "start_time": datetime.now().isoformat(),
        "products_scraped": 0
    }

    background_tasks.add_task(run_scrapy_spider, task_id)

    return ScrapeResponse(
        status="started",
        message="Scraping initiated.",
        task_id=task_id,
        timestamp=datetime.now().isoformat()
    )

@app.get("/scrape/jobs/{task_id}")
async def get_job_status(task_id: str):
    if task_id not in scrape_jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    return scrape_jobs[task_id]

@app.get("/scrape/results")
async def get_scrape_results():
    try:
        with open('data/products.json', 'r', encoding='utf-8') as f:
            products = json.load(f)
        return {"count": len(products), "products": products}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="No results found. Run scraper first.")

async def run_scrapy_spider(task_id: str):
    try:
        process = await asyncio.create_subprocess_exec(
            'python', 'run_scraper.py',
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )

        stdout, stderr = await process.communicate()

        if process.returncode == 0:
            scrape_jobs[task_id]["status"] = "completed"
            scrape_jobs[task_id]["end_time"] = datetime.now().isoformat()

            try:
                with open('data/products.json', 'r', encoding='utf-8') as f:
                    products = json.load(f)
                scrape_jobs[task_id]["products_scraped"] = len(products)
            except:
                scrape_jobs[task_id]["products_scraped"] = 0
        else:
            scrape_jobs[task_id]["status"] = "failed"
            scrape_jobs[task_id]["error"] = stderr.decode()

    except Exception as e:
        scrape_jobs[task_id]["status"] = "failed"
        scrape_jobs[task_id]["error"] = str(e)

# ------------------------------------
#       MONGODB (NEW CLEAN STRUCTURE)
# ------------------------------------

from pymongo import MongoClient

MONGO_URI = os.getenv("MONGO_URI")
DB_NAME = os.getenv("MONGO_DB", "priceapp_db")
COLLECTION_NAME = os.getenv("MONGO_COLLECTION")

client = MongoClient(MONGO_URI)
db = client[DB_NAME]

# NEW: Single collection for ALL products
product_collection = db[COLLECTION_NAME]

# ------------------------------------
#    Utility – Parse price like "R39.99"
# ------------------------------------

def parse_price(price_str):
    if not price_str:
        return None
    cleaned = re.sub(r"[^\d.]", "", str(price_str))
    try:
        return float(cleaned)
    except:
        return None

# ------------------------------------
# 🚀 SEARCH (sorted ascending by price)
# ------------------------------------

@app.get("/products/search")
async def search_products(productName: str):
    if not productName:
        raise HTTPException(status_code=400, detail="productName query parameter is required")

    regex = re.compile(productName, re.IGNORECASE)

    results = list(product_collection.find({"productName": regex}, {"_id": 0}))

    if not results:
        raise HTTPException(status_code=404, detail="No matching products found")

    # Add parsed price field
    for item in results:
        item["numeric_price"] = parse_price(item.get("price"))

    # Sort by price ascending (None values go last)
    results = sorted(results, key=lambda x: (x["numeric_price"] is None, x["numeric_price"]))

    # Cheapest item
    cheapest = next((p for p in results if p["numeric_price"] is not None), "Unavailable")

    return {
        "query": productName,
        "Count": len(results),
        "Best Price": cheapest,
        "Results": results
    }

# ------------------------------------
# 🚀 List ALL products (sorted by price)
# ------------------------------------

@app.get("/products/all")
async def get_all_products():
    products = list(product_collection.find({}, {"_id": 0}))

    if not products:
        raise HTTPException(status_code=404, detail="No products found in database")

    for item in products:
        item["numeric_price"] = parse_price(item.get("price"))

    products = sorted(products, key=lambda x: (x["numeric_price"] is None, x["numeric_price"]))

    return {
        "count": len(products),
        "products": products
    }

# ------------------------------------
#        MAIN ENTRY
# ------------------------------------

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
