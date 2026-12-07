"""Minimal web service for the testbed: touches Postgres + Redis on every request
and exposes Prometheus metrics (latency histogram, error counter)."""

import os
import random
import time

import psycopg
import redis
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

DATABASE_URL = os.environ["DATABASE_URL"]
REDIS_URL = os.environ["REDIS_URL"]
BAD_DEPLOY = os.environ.get("BAD_DEPLOY", "0") == "1"
BAD_DEPLOY_RATE = float(os.environ.get("BAD_DEPLOY_RATE", "0.3"))

app = FastAPI()
cache = redis.Redis.from_url(REDIS_URL, socket_timeout=2)

REQUESTS = Counter("http_requests_total", "Requests", ["path", "status"])
LATENCY = Histogram("http_request_duration_seconds", "Latency", ["path"])


@app.middleware("http")
async def record_metrics(request: Request, call_next):
    if request.url.path == "/metrics":
        return await call_next(request)
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        LATENCY.labels(request.url.path).observe(time.perf_counter() - start)
        REQUESTS.labels(request.url.path, str(status)).inc()


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/")
def index():
    if BAD_DEPLOY and random.random() < BAD_DEPLOY_RATE:
        raise HTTPException(500, "simulated regression in new release")
    hits = cache.incr("hits")
    with psycopg.connect(DATABASE_URL, connect_timeout=2) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS visits (at timestamptz DEFAULT now())")
        conn.execute("INSERT INTO visits DEFAULT VALUES")
        total = conn.execute("SELECT count(*) FROM visits").fetchone()[0]
    return {"cache_hits": hits, "db_visits": total}


@app.get("/metrics")
def metrics():
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)
