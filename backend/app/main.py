"""Product Analytics Platform API. Swagger UI: /docs

/api/v1/*  first-draft queries on raw events (kept for before/after benchmarking)
/api/v2/*  optimised queries (indexes + materialised views) with gzip and a short TTL cache
"""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from . import db
from .queries import Filters, V1Naive, V2Optimised

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("product.api")
FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
PAGES = ["overview", "funnel", "cohorts", "ab", "behavior"]
CACHE_TTL_S = 60
_cache: dict[tuple, tuple[float, dict]] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.run_sql_file(db.get_engine(), "schema.sql")
    yield


app = FastAPI(title="Product Analytics Platform", version="1.0.0", lifespan=lifespan,
              description="Funnels, retention cohorts, KPIs and A/B tests over product events.")
app.add_middleware(GZipMiddleware, minimum_size=500)
app.mount("/static", StaticFiles(directory=FRONTEND / "static"), name="static")


@app.middleware("http")
async def timing(request: Request, call_next):
    t = time.perf_counter()
    resp = await call_next(request)
    resp.headers["X-Process-Time-ms"] = f"{(time.perf_counter() - t) * 1000:.1f}"
    return resp


def filters(start_date: date = Query(date(2025, 1, 1)), end_date: date = Query(date(2025, 12, 31)),
            device: str | None = None, country: str | None = None, source: str | None = None) -> Filters:
    if start_date > end_date:
        raise HTTPException(422, "start_date must not be after end_date")
    return Filters(start_date, end_date, device, country, source)


def make_router(version: str) -> APIRouter:
    r = APIRouter(prefix=f"/api/{version}", tags=[f"api {version}"])

    def handler(page: str):
        def endpoint(request: Request, start_date: date = Query(date(2025, 1, 1)), end_date: date = Query(date(2025, 12, 31)),
                     device: str | None = None, country: str | None = None, source: str | None = None):
            f = filters(start_date, end_date, device, country, source)
            engine = db.get_engine()
            if version == "v2":
                if not db.optimised(engine):
                    raise HTTPException(503, "Optimised views are missing. Run database/optimize.sql (analytics/load_data.py --optimize).")
                key = (page, f)
                hit = _cache.get(key)
                bypass = "no-cache" in request.headers.get("cache-control", "")
                if hit and not bypass and time.time() - hit[0] < CACHE_TTL_S:
                    return JSONResponse(hit[1], headers={"X-Cache": "HIT"})
                impl = V2Optimised(engine)
            else:
                impl = V1Naive(engine)
            data = getattr(impl, page)(f)
            if version == "v2":
                _cache[key] = (time.time(), data)
            return JSONResponse(data, headers={"X-Cache": "MISS"})
        endpoint.__name__ = f"{page}_{version}"
        return endpoint

    for page in PAGES:
        r.add_api_route(f"/{page}", handler(page), methods=["GET"], name=f"{page} ({version})")
    return r


app.include_router(make_router("v1"))
app.include_router(make_router("v2"))


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(FRONTEND / "index.html")


@app.get("/health", tags=["system"])
def health():
    try:
        with db.get_engine().connect() as c:
            n = c.execute(text("SELECT COUNT(*) FROM events")).scalar()
        return {"status": "ok", "database": "up", "events": n, "optimised": db.optimised(db.get_engine())}
    except Exception as exc:
        log.exception("health check failed")
        return JSONResponse(status_code=503, content={"status": "degraded", "error": str(exc)[:200]})


@app.get("/api/filters", tags=["system"])
def filter_options():
    with db.get_engine().connect() as c:
        out = {col: [r[0] for r in c.execute(text(f"SELECT DISTINCT {col} FROM users ORDER BY 1"))]
               for col in ("device_type", "country", "traffic_source")}
        lo, hi = c.execute(text("SELECT MIN(event_timestamp)::date, MAX(event_timestamp)::date FROM events")).one()
    out.update(min_date=str(lo), max_date=str(hi))
    return out


@app.post("/admin/refresh", tags=["system"])
def refresh():
    """Rebuild materialised views after loading new events and clear the response cache."""
    if not db.optimised(db.get_engine()):
        raise HTTPException(409, "Nothing to refresh: optimised views are not installed")
    db.run_sql_file(db.get_engine(), "refresh.sql")
    _cache.clear()
    return {"status": "refreshed"}
