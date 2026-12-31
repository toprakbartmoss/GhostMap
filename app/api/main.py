"""FastAPI application exposing spatial scan, status, map GeoJSON, and ghost routing."""

from datetime import timedelta
import logging
import os
from pathlib import Path
import uuid
from urllib.parse import urlsplit

from celery.result import AsyncResult
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import __version__
from app.config import current_language, current_mapillary_token, set_env_value, settings
from app.core.routing import RouteNotFoundError, compute_ghost_route
from app.core.scoring import query_overlays_geojson, query_scored_segments_geojson
from app.core.spatial import find_missing_h3_cells
from app.db.models import ScannedCell
from app.db.session import get_db
from app.i18n import t
from app.schemas import (
    CacheResponse,
    GeoJSONFeatureCollection,
    HealthResponse,
    LanguageRequest,
    MapillaryTokenRequest,
    MapillaryTokenResponse,
    ScanRequest,
    ScanResponse,
    ScanStatusResponse,
    SettingsResponse,
)
from app.workers.celery_app import celery_app
from app.workers.inflight import claim_cells, job_exists, register_job, release_cells
from app.workers.tasks import scan_area_task

logger = logging.getLogger(__name__)

MAPILLARY_VALIDATE_URL = "https://graph.mapillary.com/images"
LOCAL_HOSTS = ("127.0.0.1", "localhost")

app = FastAPI(
    title="GhostMap API",
    description="Multi-parameter spatial activity & surveillance blind-spot engine.",
    version=__version__,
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
        raise HTTPException(status_code=404, detail=t("unknown_tile_style"))
    if not (0 <= z <= 20) or x < 0 or y < 0:
        raise HTTPException(status_code=422, detail=t("invalid_tile"))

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

    raise HTTPException(status_code=502, detail=t("tile_unavailable"))


@app.get("/geocode", tags=["spatial"])
async def geocode_place(
    q: str = Query(..., min_length=2, max_length=120),
) -> list[dict[str, str | float]]:
    """Search a city or district name via Nominatim over IPv4."""
    client = _get_tile_client()
    try:
        resp = await client.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": q, "format": "json", "limit": 5, "accept-language": current_language()},
            headers={"User-Agent": TILE_USER_AGENT, "Accept": "application/json"},
        )
        resp.raise_for_status()
        items = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=t("geocode_failed", error=exc)) from exc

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
        mapillary_enabled=bool(current_mapillary_token()),
        cctv_model_loaded=settings.cctv_model_exists,
    )


def _token_hint(token: str) -> str | None:
    """Return '…' plus the last 4 characters (just '…' for short tokens), or None when unset."""
    if not token:
        return None
    return "…" + token[-4:] if len(token) > 8 else "…"


def _settings_payload() -> dict[str, bool | str | None]:
    token = current_mapillary_token()
    return {
        "mapillary_enabled": bool(token),
        "mapillary_token_hint": _token_hint(token),
        "language": current_language(),
    }


def require_local_origin(request: Request) -> None:
    """Reject cross-origin and DNS-rebinding requests to write endpoints (CORS is `*`)."""
    if request.url.hostname not in LOCAL_HOSTS:
        raise HTTPException(status_code=403, detail=t("bad_host"))
    origin = request.headers.get("origin")
    if origin is not None:
        parts = urlsplit(origin)
        try:
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            port = None
        own_port = request.url.port or (443 if request.url.scheme == "https" else 80)
        if parts.hostname not in LOCAL_HOSTS or port != own_port:
            raise HTTPException(status_code=403, detail=t("bad_origin"))


async def validate_mapillary_token(
    token: str, client: httpx.AsyncClient | None = None
) -> bool | None:
    """Check a token against the Mapillary Graph API: True valid, False rejected, None unverifiable."""
    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(local_address="0.0.0.0"),
        timeout=httpx.Timeout(10.0),
    )
    try:
        resp = await http_client.get(
            MAPILLARY_VALIDATE_URL,
            params={"fields": "id", "limit": 1, "bbox": "28.97,41.00,28.98,41.01"},
            headers={"Authorization": f"OAuth {token}"},
        )
    except httpx.HTTPError:
        return None
    finally:
        if owns_client:
            await http_client.aclose()
    if resp.status_code in (401, 403):
        return False
    try:
        error = resp.json().get("error")
    except (ValueError, AttributeError):
        error = None
    if isinstance(error, dict) and error.get("type") == "OAuthException":
        return False
    return True if resp.status_code == 200 else None


@app.get("/settings", response_model=SettingsResponse, tags=["system"])
async def get_settings() -> SettingsResponse:
    """Return whether Mapillary is enabled and a masked hint of the saved token."""
    return SettingsResponse(**_settings_payload())


@app.put(
    "/settings/mapillary",
    response_model=MapillaryTokenResponse,
    dependencies=[Depends(require_local_origin)],
    tags=["system"],
)
async def put_mapillary_token(payload: MapillaryTokenRequest) -> MapillaryTokenResponse:
    """Validate and save (or, when empty, remove) the Mapillary token in the user's .env."""
    token = payload.token
    validated: bool | None = None
    if not token:
        message = t("token_removed")
    else:
        verdict = await validate_mapillary_token(token)
        if verdict is False:
            raise HTTPException(status_code=400, detail=t("token_invalid"))
        validated = verdict is True
        message = t("token_saved" if validated else "token_unverified")
    try:
        await run_in_threadpool(set_env_value, "MAPILLARY_TOKEN", token or None)
    except OSError as exc:
        logger.error("Could not write .env: %s", exc)
        raise HTTPException(status_code=500, detail=t("env_write_failed")) from exc
    settings.mapillary_token = token
    logger.info("Mapillary token %s", "updated" if token else "removed")
    return MapillaryTokenResponse(**_settings_payload(), validated=validated, message=message)


@app.put(
    "/settings/language",
    response_model=SettingsResponse,
    dependencies=[Depends(require_local_origin)],
    tags=["system"],
)
async def put_language(payload: LanguageRequest) -> SettingsResponse:
    """Persist the UI language in the user's .env."""
    try:
        await run_in_threadpool(set_env_value, "UI_LANGUAGE", payload.language)
    except OSError as exc:
        logger.error("Could not write .env: %s", exc)
        raise HTTPException(status_code=500, detail=t("env_write_failed")) from exc
    return SettingsResponse(**_settings_payload())


@app.get("/cache", response_model=CacheResponse, tags=["scan"])
async def get_cache_status(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    radius: float = Query(default=500.0, ge=50.0, le=5000.0),
    db: AsyncSession = Depends(get_db),
) -> CacheResponse:
    """Report how much of the requested circle is still valid in the database cache."""
    all_cells, cached_cells, _ = await find_missing_h3_cells(db, lat=lat, lon=lon, radius_meters=radius)
    ttl_hours = settings.scan_cache_ttl_hours
    scanned_at = None
    if cached_cells:
        scanned_at = await db.scalar(
            select(func.min(ScannedCell.last_scanned_at)).where(ScannedCell.h3_index.in_(cached_cells))
        )
    return CacheResponse(
        total_cells=len(all_cells),
        valid_cells=len(cached_cells),
        scanned_at=scanned_at,
        expires_at=scanned_at + timedelta(hours=ttl_hours) if scanned_at and ttl_hours > 0 else None,
        ttl_hours=ttl_hours,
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
            message=t("scan_cached"),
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
            message=t("scan_in_progress"),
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
        message=t("scan_queued", count=len(claimed)),
    )


@app.get("/status/{job_id}", response_model=ScanStatusResponse, tags=["scan"])
async def get_scan_status(job_id: str) -> ScanStatusResponse:
    """Poll Celery task state and progress for a previously queued scan."""
    res = AsyncResult(job_id, app=celery_app)
    # .state/.info/.result hit the Redis backend synchronously; resolve them off the event loop
    state, res_info, res_result = await run_in_threadpool(lambda: (res.state, res.info, res.result))

    if state == "PENDING" and not await run_in_threadpool(job_exists, job_id):
        raise HTTPException(status_code=404, detail=t("unknown_job"))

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
            error=t("scan_failed", error=res_info) if res_info is not None else t("task_failed"),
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
