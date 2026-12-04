"""FastAPI application exposing spatial scan, status, map GeoJSON, and ghost routing."""

import os
from pathlib import Path
import uuid

from celery.result import AsyncResult
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.routing import RouteNotFoundError, compute_ghost_route
from app.core.scoring import query_overlays_geojson, query_scored_segments_geojson
from app.core.spatial import find_missing_h3_cells
from app.db.session import get_db
from app.schemas import (
    GeoJSONFeatureCollection,
    HealthResponse,
    ScanRequest,
    ScanResponse,
    ScanStatusResponse,
)
from app.workers.celery_app import celery_app
from app.workers.inflight import claim_cells, job_exists, register_job, release_cells
from app.workers.tasks import scan_area_task

app = FastAPI(
    title="GhostMap API",
    description="Multi-parameter spatial activity & surveillance blind-spot engine.",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def disable_ui_static_cache(request: Request, call_next):
    """Ensure local desktop UI HTML/CSS/JS are never served stale from WebKit2 cache."""
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
TILE_CACHE_DIR = (
    Path(os.environ["GHOSTMAP_TILE_CACHE_DIR"])
    if os.environ.get("GHOSTMAP_TILE_CACHE_DIR")
    else Path(__file__).resolve().parent.parent.parent / "cache" / "tiles"
)
TILE_USER_AGENT = "GhostMapDesktop/0.1 (local GIS desktop)"
_tile_client: httpx.AsyncClient | None = None


def _get_tile_client() -> httpx.AsyncClient:
    """Return a shared IPv4-only httpx client for map tile and geocode fetching."""
    global _tile_client
    if _tile_client is None or _tile_client.is_closed:
        transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0")
        _tile_client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(8.0),
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )
    return _tile_client


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def serve_desktop_ui() -> FileResponse:
    """Serve the interactive tactical map UI."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/tiles/{style}/{z}/{x}/{y}.png", include_in_schema=False)
async def proxy_map_tile(
    style: str,
    z: int,
    x: int,
    y: int,
    request: Request,
) -> Response:
    """Fetch and disk-cache real OSM PNG tiles over IPv4 (shared across dark/light modes)."""
    if style not in ("dark", "osm"):
        raise HTTPException(status_code=404, detail="Unknown tile style")
    if not (0 <= z <= 20) or x < 0 or y < 0:
        raise HTTPException(status_code=422, detail="Invalid tile coordinates")

    cache_path = TILE_CACHE_DIR / "osm" / str(z) / str(x) / f"{y}.png"
    if cache_path.is_file():
        return Response(
            content=cache_path.read_bytes(),
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=604800"},
        )

    if await request.is_disconnected():
        return Response(status_code=499)

    urls = [
        f"https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        f"https://a.tile.openstreetmap.fr/osmfr/{z}/{x}/{y}.png",
    ]

    client = _get_tile_client()
    headers = {"User-Agent": TILE_USER_AGENT}
    for url in urls:
        if await request.is_disconnected():
            return Response(status_code=499)
        try:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 200 and resp.content:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_bytes(resp.content)
                return Response(
                    content=resp.content,
                    media_type="image/png",
                    headers={"Cache-Control": "public, max-age=604800"},
                )
        except httpx.HTTPError:
            continue

    raise HTTPException(status_code=502, detail="Upstream tile server unavailable")


@app.get("/geocode", tags=["spatial"])
async def geocode_place(
    q: str = Query(..., min_length=2, max_length=120),
) -> list[dict[str, str | float]]:
    """Search a city or district name via Nominatim over IPv4."""
    client = _get_tile_client()
    try:
        resp = await client.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": q, "format": "json", "limit": 5},
            headers={"User-Agent": TILE_USER_AGENT, "Accept": "application/json"},
        )
        resp.raise_for_status()
        items = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"Konum arama servisi yanıt vermedi: {exc}") from exc

    return [
        {
            "display_name": str(item.get("display_name", q)),
            "lat": float(item["lat"]),
            "lon": float(item["lon"]),
        }
        for item in items
        if "lat" in item and "lon" in item
    ]


@app.get("/health", response_model=HealthResponse, tags=["system"])
async def health_check() -> HealthResponse:
    """Return service health and optional CV/Mapillary capability flags."""
    return HealthResponse(
        status="ok",
        mapillary_enabled=settings.mapillary_enabled,
        cctv_model_loaded=settings.cctv_model_exists,
    )


@app.post("/scan", response_model=ScanResponse, tags=["scan"])
async def trigger_scan(
    payload: ScanRequest,
    db: AsyncSession = Depends(get_db),
) -> ScanResponse:
    """Check H3 Resolution 10 cache and enqueue background scan only for missing cells."""
    all_cells, cached_cells, missing_cells = await find_missing_h3_cells(
        db,
        lat=payload.lat,
        lon=payload.lon,
        radius_meters=payload.radius,
    )

    if not missing_cells:
        return ScanResponse(
            status="cached",
            job_id=None,
            total_cells=len(all_cells),
            cached_cells=len(cached_cells),
            missing_cells=0,
            message="All H3 Resolution 10 cells in requested radius are cached in PostGIS.",
        )

    job_id = str(uuid.uuid4())
    claimed, existing_job_id = await run_in_threadpool(claim_cells, missing_cells, job_id)
    if not claimed:
        return ScanResponse(
            status="in_progress",
            job_id=existing_job_id,
            total_cells=len(all_cells),
            cached_cells=len(cached_cells),
            missing_cells=len(missing_cells),
            message="All uncached H3 cells in requested radius are already being scanned.",
        )

    try:
        await run_in_threadpool(register_job, job_id)
        await run_in_threadpool(
            lambda: scan_area_task.apply_async(
                args=[payload.lat, payload.lon, payload.radius, claimed],
                task_id=job_id,
            )
        )
    except Exception:
        await run_in_threadpool(release_cells, claimed)
        raise
    return ScanResponse(
        status="queued",
        job_id=job_id,
        total_cells=len(all_cells),
        cached_cells=len(cached_cells),
        missing_cells=len(claimed),
        message=f"Enqueued scan for {len(claimed)} uncached H3 cells.",
    )


@app.get("/status/{job_id}", response_model=ScanStatusResponse, tags=["scan"])
async def get_scan_status(job_id: str) -> ScanStatusResponse:
    """Poll Celery task state and progress for a previously queued scan."""
    res = AsyncResult(job_id, app=celery_app)
    # .state/.info/.result hit the Redis backend synchronously; resolve them off the event loop
    state, res_info, res_result = await run_in_threadpool(lambda: (res.state, res.info, res.result))

    if state == "PENDING" and not await run_in_threadpool(job_exists, job_id):
        raise HTTPException(status_code=404, detail="Unknown job_id")

    if state == "PROGRESS":
        info = res_info if isinstance(res_info, dict) else {}
        stage = info.get("stage")
        return ScanStatusResponse(
            job_id=job_id,
            state=state,
            stage=str(stage) if stage is not None else None,
            progress=info,
        )

    if state == "SUCCESS":
        result_data = res_result if isinstance(res_result, dict) else {"value": res_result}
        return ScanStatusResponse(
            job_id=job_id,
            state=state,
            stage="completed",
            result=result_data,
        )

    if state in ("FAILURE", "REVOKED"):
        return ScanStatusResponse(
            job_id=job_id,
            state=state,
            stage="failed",
            error=str(res_info) if res_info is not None else "Task failed",
        )

    return ScanStatusResponse(
        job_id=job_id,
        state=state,
        stage=state.lower(),
    )


@app.get("/map", response_model=GeoJSONFeatureCollection, tags=["spatial"])
async def get_map(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    radius: float = Query(default=500.0, ge=50.0, le=5000.0),
    hour: int | None = Query(default=None, ge=0, le=23),
    db: AsyncSession = Depends(get_db),
) -> GeoJSONFeatureCollection:
    """Return scored street segments inside radius as a GeoJSON FeatureCollection."""
    return await query_scored_segments_geojson(
        db,
        lat=lat,
        lon=lon,
        radius_meters=radius,
        hour=hour,
    )


@app.get("/overlays", response_model=GeoJSONFeatureCollection, tags=["spatial"])
async def get_overlays(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    radius: float = Query(default=500.0, ge=50.0, le=5000.0),
    db: AsyncSession = Depends(get_db),
) -> GeoJSONFeatureCollection:
    """Return detected cameras and POIs inside radius as a GeoJSON FeatureCollection."""
    return await query_overlays_geojson(
        db,
        lat=lat,
        lon=lon,
        radius_meters=radius,
    )


@app.get("/route", response_model=GeoJSONFeatureCollection, tags=["routing"])
async def get_ghost_route(
    start_lat: float = Query(..., ge=-90.0, le=90.0),
    start_lon: float = Query(..., ge=-180.0, le=180.0),
    end_lat: float = Query(..., ge=-90.0, le=90.0),
    end_lon: float = Query(..., ge=-180.0, le=180.0),
    privacy_weight: float = Query(default=3.0, ge=0.0, le=100.0),
    db: AsyncSession = Depends(get_db),
) -> GeoJSONFeatureCollection:
    """Compute a lowest-surveillance, lowest-activity route using pgRouting."""
    try:
        return await compute_ghost_route(
            db,
            start_lat=start_lat,
            start_lon=start_lon,
            end_lat=end_lat,
            end_lon=end_lon,
            privacy_weight=privacy_weight,
        )
    except RouteNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
