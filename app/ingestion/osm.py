"""Asynchronous OpenStreetMap Overpass API client and payload parser."""

import asyncio
from collections import Counter
import logging
import math
from typing import Any

import httpx
from app.config import settings
from app.schemas import BoundingBox

logger = logging.getLogger(__name__)

AMENITY_REGEX = "^(cafe|restaurant|bank|atm|pharmacy|hospital|bar)$"
OVERPASS_FALLBACK_URL = "https://overpass.kumi.systems/api/interpreter"
OSM_V06_MAP_URL = "https://api.openstreetmap.org/api/0.6/map.json"
OSM_HEADERS = {
    "User-Agent": "GhostMapDesktop/0.1 (Spatial Analysis Engine)",
    "Accept": "application/json, */*;q=0.8",
}
ALLOWED_HIGHWAYS = frozenset(
    {
        "primary",
        "secondary",
        "tertiary",
        "residential",
        "footway",
        "service",
        "living_street",
        "unclassified",
        "pedestrian",
    }
)
HIGHWAY_REGEX = f"^({'|'.join(sorted(ALLOWED_HIGHWAYS))})$"

POI_BASE_WEIGHTS: dict[str, float] = {
    "hospital": 1.00,
    "public_transport_platform": 0.95,
    "restaurant": 0.85,
    "cafe": 0.80,
    "bar": 0.80,
    "bank": 0.70,
    "pharmacy": 0.65,
    "atm": 0.55,
}


def build_overpass_query(bbox: BoundingBox) -> str:
    """Build an Overpass QL query for streets, POIs, and surveillance nodes/ways."""
    b = f"{bbox.south:.7f},{bbox.west:.7f},{bbox.north:.7f},{bbox.east:.7f}"
    return (
        "[out:json][timeout:45];\n"
        f'way["highway"~"{HIGHWAY_REGEX}"]({b})->.streets;\n'
        "(\n"
        "  .streets;\n"
        f'  node["man_made"="surveillance"]({b});\n'
        f'  way["man_made"="surveillance"]({b});\n'
        f'  node["amenity"~"{AMENITY_REGEX}"]({b});\n'
        f'  way["amenity"~"{AMENITY_REGEX}"]({b});\n'
        f'  node["public_transport"="platform"]({b});\n'
        f'  way["public_transport"="platform"]({b});\n'
        ");\n"
        "out body center;\n"
        ">;\n"
        "out skel qt;\n"
        # Connectors: every street sharing a node with the ones above, printed without tags.
        # They only decide where to split, so a way splits identically whatever the bbox.
        "node(w.streets)->.nodes;\n"
        f'way(bn.nodes)["highway"~"{HIGHWAY_REGEX}"];\n'
        "out skel qt;\n"
    )


def _extract_element_coords(
    element: dict[str, Any],
    node_coords: dict[int, tuple[float, float]],
) -> tuple[float, float] | None:
    """Extract (lat, lon) from an OSM node or a way with center/node refs."""
    if element.get("type") == "node":
        lat = element.get("lat")
        lon = element.get("lon")
        if lat is not None and lon is not None:
            return float(lat), float(lon)
        return None

    center = element.get("center")
    if isinstance(center, dict) and "lat" in center and "lon" in center:
        return float(center["lat"]), float(center["lon"])

    nodes = element.get("nodes") or []
    pts = [node_coords[nid] for nid in nodes if nid in node_coords]
    if not pts:
        return None
    avg_lat = sum(p[0] for p in pts) / len(pts)
    avg_lon = sum(p[1] for p in pts) / len(pts)
    return avg_lat, avg_lon


def _split_way_at_intersections(
    way_nodes: list[int],
    node_usage: Counter[int],
) -> list[list[int]]:
    """Split a way's node sequence at shared intersection nodes for pgRouting."""
    if len(way_nodes) < 2:
        return []

    segments: list[list[int]] = []
    current: list[int] = [way_nodes[0]]
    for idx in range(1, len(way_nodes)):
        nid = way_nodes[idx]
        current.append(nid)
        is_last = idx == len(way_nodes) - 1
        if not is_last and node_usage[nid] >= 2:
            segments.append(current)
            current = [nid]
    if len(current) >= 2:
        segments.append(current)
    return segments


def parse_overpass_payload(
    payload: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse raw Overpass JSON into street_segments, pois, and detected_cameras rows."""
    elements = payload.get("elements") or []
    node_coords: dict[int, tuple[float, float]] = {}

    for el in elements:
        if el.get("type") == "node" and "lat" in el and "lon" in el:
            node_coords[int(el["id"])] = (float(el["lat"]), float(el["lon"]))

    highway_ways: list[dict[str, Any]] = []
    # Node refs per way id: tagged streets plus untagged connector ways (see build_overpass_query)
    street_nodes: dict[int, list[int]] = {}

    for el in elements:
        if el.get("type") != "way" or not el.get("nodes"):
            continue
        tags = el.get("tags") or {}
        if tags.get("highway") in ALLOWED_HIGHWAYS:
            highway_ways.append(el)
        elif tags:
            continue
        street_nodes[int(el["id"])] = el["nodes"]

    node_usage: Counter[int] = Counter(int(nid) for nodes in street_nodes.values() for nid in nodes)

    segments: list[dict[str, Any]] = []
    seen_segment_ids: set[int] = set()

    for way in highway_ways:
        osm_way_id = int(way["id"])
        tags = way.get("tags") or {}
        highway_type = str(tags["highway"])[:64]
        lit_raw = tags.get("lit")
        lit = str(lit_raw)[:32] if lit_raw is not None else None
        way_nodes = [int(nid) for nid in way.get("nodes", [])]

        split_parts = _split_way_at_intersections(way_nodes, node_usage)
        for seg_idx, seg_nodes in enumerate(split_parts):
            coords = [node_coords[nid] for nid in seg_nodes if nid in node_coords]
            if len(coords) < 2:
                continue

            # Deterministic synthetic BIGINT ID preserving source/target connectivity
            seg_way_id = osm_way_id * 10000 + seg_idx
            if seg_way_id in seen_segment_ids:
                continue
            seen_segment_ids.add(seg_way_id)

            wkt_coords = ", ".join(f"{lon:.7f} {lat:.7f}" for lat, lon in coords)
            segments.append(
                {
                    "way_id": seg_way_id,
                    "highway_type": highway_type,
                    "lit": lit,
                    "source": seg_nodes[0],
                    "target": seg_nodes[-1],
                    "geom": f"SRID=4326;LINESTRING({wkt_coords})",
                }
            )

    pois_by_id: dict[int, dict[str, Any]] = {}
    cameras_by_id: dict[str, dict[str, Any]] = {}

    for el in elements:
        el_type = el.get("type")
        if el_type not in ("node", "way"):
            continue
        tags = el.get("tags") or {}
        if not tags:
            continue

        coords = _extract_element_coords(el, node_coords)
        if coords is None:
            continue
        lat, lon = coords
        point_wkt = f"SRID=4326;POINT({lon:.7f} {lat:.7f})"
        el_id = int(el["id"])

        # Surveillance tags
        if tags.get("man_made") == "surveillance":
            cam_id = f"osm:{el_type}:{el_id}"
            cam_type = str(tags.get("camera:type") or tags.get("surveillance:type") or "cctv")[:64]
            cameras_by_id[cam_id] = {
                "id": cam_id,
                "source": "osm",
                "camera_type": cam_type,
                "confidence": 0.95,
                "geom": point_wkt,
            }

        # POI tags
        category: str | None = None
        amenity = tags.get("amenity")
        if amenity in POI_BASE_WEIGHTS:
            category = str(amenity)
        elif tags.get("public_transport") == "platform":
            category = "public_transport_platform"

        if category is not None:
            # Negate way IDs so node and way OSM IDs never collide on primary key
            poi_pk = el_id if el_type == "node" else -el_id
            pois_by_id[poi_pk] = {
                "osm_id": poi_pk,
                "category": category,
                "weight": POI_BASE_WEIGHTS[category],
                "geom": point_wkt,
            }

    return segments, list(pois_by_id.values()), list(cameras_by_id.values())


def _subdivide_bbox_for_osm_v06(
    bbox: BoundingBox,
    max_area_deg2: float = 0.00004,
) -> list[BoundingBox]:
    """Subdivide bbox into compact tiles so OSM API v0.6 stays well below 50k nodes."""
    width = max(1e-6, bbox.east - bbox.west)
    height = max(1e-6, bbox.north - bbox.south)
    area = width * height
    if area <= max_area_deg2:
        return [bbox]

    divisions = min(4, max(2, math.ceil(math.sqrt(area / max_area_deg2))))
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


async def _fetch_osm_v06_fallback(
    bbox: BoundingBox,
    client: httpx.AsyncClient,
) -> dict[str, Any]:
    """Fetch full OSM elements via official OpenStreetMap API v0.6 JSON endpoint.

    This API cannot return streets connected outside the bbox, so splitting near the edge
    may differ from Overpass results. "complete" is False when any tile failed.
    """
    tiles = _subdivide_bbox_for_osm_v06(bbox)
    deduped: dict[tuple[str, int], dict[str, Any]] = {}
    any_success = False
    last_exc: Exception | None = None

    for tile in tiles:
        url = (
            f"{OSM_V06_MAP_URL}?bbox="
            f"{tile.west:.6f},{tile.south:.6f},{tile.east:.6f},{tile.north:.6f}"
        )
        try:
            resp = await client.get(url, headers=OSM_HEADERS, timeout=httpx.Timeout(30.0))
            resp.raise_for_status()
            data = resp.json()
            any_success = True
            for el in data.get("elements") or []:
                el_type = str(el.get("type") or "")
                el_id = el.get("id")
                # Untagged ways would be mistaken for Overpass connector ways
                if el_type == "way" and not el.get("tags"):
                    continue
                if el_type and el_id is not None:
                    deduped[(el_type, int(el_id))] = el
        except (httpx.HTTPError, ValueError) as exc:
            last_exc = exc
            logger.warning(
                "OSM API v0.6 tile failed (%s): %s: %s",
                url,
                type(exc).__name__,
                exc,
            )

    if not any_success:
        raise RuntimeError(f"OSM API v0.6 fallback failed: {type(last_exc).__name__}: {last_exc}")

    return {"elements": list(deduped.values()), "complete": last_exc is None}


async def fetch_overpass_data(
    bbox: BoundingBox,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Fetch OSM data from Overpass API with fast mirror + OSM API v0.6 fallback."""
    query = build_overpass_query(bbox)
    urls = [settings.overpass_url]
    if settings.overpass_url != OVERPASS_FALLBACK_URL:
        urls.append(OVERPASS_FALLBACK_URL)

    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(local_address="0.0.0.0"),
        headers=OSM_HEADERS,
        timeout=httpx.Timeout(15.0),
    )
    last_err = ""

    try:
        for url in urls:
            try:
                resp = await http_client.post(
                    url,
                    data={"data": query},
                    headers=OSM_HEADERS,
                    timeout=httpx.Timeout(15.0),
                )
                resp.raise_for_status()
                data = resp.json()
                # Overpass reports runtime errors and timeouts as HTTP 200 with a partial result
                remark = str(data.get("remark") or "")
                if "error" in remark.lower() or "timed out" in remark.lower():
                    raise ValueError(f"partial Overpass response: {remark}")
                return data
            except (httpx.HTTPError, ValueError) as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                logger.warning("Overpass request failed (%s): %s", url, last_err)

        logger.info("Overpass mirrors unavailable; falling back to OpenStreetMap API v0.6.")
        try:
            return await _fetch_osm_v06_fallback(bbox, http_client)
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            raise RuntimeError(f"All OSM/Overpass endpoints failed: {last_err}") from exc
    finally:
        if owns_client:
            await http_client.aclose()
