"""FastAPI application exposing spatial scan, status, map GeoJSON, and ghost routing."""

from pathlib import Path

from celery.result import AsyncResult
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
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
from app.workers.tasks import scan_area_task

app = FastAPI(
    title="GhostMap API",
    description="Multi-parameter spatial activity & surveillance blind-spot engine.",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
TILE_CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "cache" / "tiles"
TILE_USER_AGENT = "GhostMapDesktop/0.1 (local GIS desktop)"
_tile_client: httpx.AsyncClient | None = None


def _get_tile_client() -> httpx.AsyncClient:
    """Return a shared IPv4-only httpx client for map tile fetching."""
    global _tile_client
    if _tile_client is None or _tile_client.is_closed:
        transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0")
        _tile_client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(10.0),
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )
    return _tile_client


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def serve_desktop_ui() -> FileResponse:
    """Serve the interactive tactical map UI."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/tiles/{style}/{z}/{x}/{y}.png", include_in_schema=False)
async def proxy_map_tile(style: str, z: int, x: int, y: int) -> Response:
    """Fetch and disk-cache map PNG tiles over IPv4 to avoid broken IPv6 timeouts."""
    if style not in ("dark", "osm"):
        raise HTTPException(status_code=404, detail="Unknown tile style")
    if not (0 <= z <= 20) or x < 0 or y < 0:
        raise HTTPException(status_code=422, detail="Invalid tile coordinates")

    cache_path = TILE_CACHE_DIR / style / str(z) / str(x) / f"{y}.png"
    if cache_path.is_file():
        return Response(
            content=cache_path.read_bytes(),
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=604800"},
        )

    if style == "dark":
        urls = [
            f"https://a.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}.png",
            f"https://b.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}.png",
        ]
    else:
        urls = [f"https://tile.openstreetmap.org/{z}/{x}/{y}.png"]

    client = _get_tile_client()
    headers = {"User-Agent": TILE_USER_AGENT}
    for url in urls:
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

    task = scan_area_task.delay(
        payload.lat,
        payload.lon,
        payload.radius,
        missing_cells,
    )
    return ScanResponse(
        status="queued",
        job_id=task.id,
        total_cells=len(all_cells),
        cached_cells=len(cached_cells),
        missing_cells=len(missing_cells),
        message=f"Enqueued scan for {len(missing_cells)} uncached H3 cells.",
    )


@app.get("/status/{job_id}", response_model=ScanStatusResponse, tags=["scan"])
async def get_scan_status(job_id: str) -> ScanStatusResponse:
    """Poll Celery task state and progress for a previously queued scan."""
    res = AsyncResult(job_id, app=celery_app)
    state = res.state

    if state == "PROGRESS":
        info = res.info if isinstance(res.info, dict) else {}
        stage = info.get("stage")
        return ScanStatusResponse(
            job_id=job_id,
            state=state,
            stage=str(stage) if stage is not None else None,
            progress=info,
        )

    if state == "SUCCESS":
        result_data = res.result if isinstance(res.result, dict) else {"value": res.result}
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
            error=str(res.info) if res.info is not None else "Task failed",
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
