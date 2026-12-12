"""Asynchronous Mapillary Graph API client with graceful OSM-only fallback."""

from collections.abc import Sequence
import logging
import math

import h3
import httpx

from app.config import current_mapillary_token, settings
from app.schemas import BoundingBox, MapillaryImage

logger = logging.getLogger(__name__)

MAPILLARY_IMAGES_ENDPOINT = "https://graph.mapillary.com/images"
MAPILLARY_FIELDS = "id,thumb_1024_url,computed_geometry,compass_angle"
MAX_BBOX_AREA_DEG2 = 0.008


def _subdivide_bbox(bbox: BoundingBox, max_area: float = MAX_BBOX_AREA_DEG2) -> list[BoundingBox]:
    """Split large bounding boxes to stay below Mapillary's 0.01 deg^2 query limit."""
    width = max(1e-6, bbox.east - bbox.west)
    height = max(1e-6, bbox.north - bbox.south)
    area = width * height
    if area <= max_area:
        return [bbox]

    divisions = max(2, math.ceil(math.sqrt(area / max_area)))
    d_lat = height / divisions
    d_lon = width / divisions

    tiles: list[BoundingBox] = []
    for row in range(divisions):
        for col in range(divisions):
            tiles.append(
                BoundingBox(
                    south=bbox.south + row * d_lat,
                    west=bbox.west + col * d_lon,
                    north=min(bbox.north, bbox.south + (row + 1) * d_lat),
                    east=min(bbox.east, bbox.west + (col + 1) * d_lon),
                )
            )
    return tiles


async def fetch_mapillary_images_for_cells(
    bbox: BoundingBox,
    missing_cells: Sequence[str],
    resolution: int | None = None,
    max_images: int | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[MapillaryImage]:
    """Fetch street-level image metadata inside missing H3 cells.

    Returns an empty list without raising if MAPILLARY_TOKEN is missing
    or the Mapillary API cannot be reached (graceful OSM-only degradation).
    """
    token = current_mapillary_token()
    if not token:
        logger.info("MAPILLARY_TOKEN not configured; continuing in OSM-only mode.")
        return []

    if not missing_cells:
        return []

    res = resolution if resolution is not None else settings.h3_resolution
    limit = max_images if max_images is not None else settings.mapillary_max_images_per_scan
    missing_set = set(missing_cells)

    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(local_address="0.0.0.0"),
        timeout=httpx.Timeout(20.0),
    )
    headers = {"Authorization": f"OAuth {token}"}

    collected: dict[str, MapillaryImage] = {}
    tiles = _subdivide_bbox(bbox)

    try:
        for tile in tiles:
            if len(collected) >= limit:
                break

            params = {
                "fields": MAPILLARY_FIELDS,
                "bbox": f"{tile.west:.6f},{tile.south:.6f},{tile.east:.6f},{tile.north:.6f}",
                "limit": min(200, max(20, limit * 2)),
            }
            try:
                resp = await http_client.get(
                    MAPILLARY_IMAGES_ENDPOINT,
                    params=params,
                    headers=headers,
                )
                resp.raise_for_status()
                data = resp.json().get("data") or []
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Mapillary API request failed (graceful degradation): %s", exc)
                continue

            for item in data:
                img_id = str(item.get("id") or "")
                thumb_url = item.get("thumb_1024_url")
                geom = item.get("computed_geometry") or {}
                coords = geom.get("coordinates")
                if not img_id or not thumb_url or not isinstance(coords, list) or len(coords) < 2:
                    continue

                lon, lat = float(coords[0]), float(coords[1])
                cell_idx = h3.latlng_to_cell(lat, lon, res)
                if cell_idx not in missing_set:
                    continue

                compass_raw = item.get("compass_angle")
                compass_angle = float(compass_raw) if compass_raw is not None else None

                collected[img_id] = MapillaryImage(
                    id=img_id,
                    thumb_1024_url=str(thumb_url),
                    lat=lat,
                    lon=lon,
                    compass_angle=compass_angle,
                )
                if len(collected) >= limit:
                    break
    finally:
        if owns_client:
            await http_client.aclose()

    return list(collected.values())
