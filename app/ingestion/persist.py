"""Write one scan's OSM and Mapillary data into PostGIS, replacing stale rows, in one transaction."""

from collections.abc import Sequence
import json
from typing import Any

import h3
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DetectedCamera, POI, StreetLight, StreetSegment
from app.ingestion.osm import parse_overpass_payload
from app.schemas import OSMIngestionResult

MAPILLARY_CAMERA_CONFIDENCE = 0.80
CAMERA_DEDUPE_M = 10.0
LIGHT_RADIUS_M = 20.0

# GeoJSON union of the rescanned H3 cells
_AREA = "ST_SetSRID(ST_GeomFromGeoJSON(:area), 4326)"


async def _batch_upsert(
    session: AsyncSession,
    model: type[Any],
    rows: list[dict[str, Any]],
    conflict_col: Any,
    update_cols: list[str],
    chunk_size: int = 500,
) -> int:
    """Execute chunked PostgreSQL INSERT ... ON CONFLICT DO UPDATE."""
    if not rows:
        return 0

    for i in range(0, len(rows), chunk_size):
        chunk = rows[i : i + chunk_size]
        stmt = pg_insert(model).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=[conflict_col],
            set_={col: getattr(stmt.excluded, col) for col in update_cols},
        )
        await session.execute(stmt)

    return len(rows)


def _point(item: dict[str, Any]) -> str:
    return f"SRID=4326;POINT({item['lon']:.7f} {item['lat']:.7f})"


async def persist_scan(
    session: AsyncSession,
    payload: dict[str, Any],
    missing_cells: Sequence[str],
    mapillary_status: str = "off",
    mapillary_cameras: Sequence[dict[str, Any]] = (),
    street_lights: Sequence[dict[str, Any]] = (),
) -> OSMIngestionResult:
    """UPSERT a successfully fetched scan and delete what it supersedes inside `missing_cells`.

    A partial OSM payload ("complete": False) only upserts. After a "failed" Mapillary
    request the stored Mapillary cameras and lights are kept.
    """
    segments, pois, osm_cameras = parse_overpass_payload(payload)
    segment_ids = [row["way_id"] for row in segments]
    camera_rows = [
        {
            "id": f"mapillary_feature:{item['id']}",
            "source": "mapillary",
            "camera_type": "cctv",
            "confidence": MAPILLARY_CAMERA_CONFIDENCE,
            "geom": _point(item),
        }
        for item in mapillary_cameras
    ]
    light_rows = [{"id": str(item["id"]), "geom": _point(item)} for item in street_lights]
    camera_ids = [row["id"] for row in camera_rows]

    if payload.get("complete", True):
        params = {
            "area": json.dumps(h3.cells_to_geo(missing_cells)),
            "segment_ids": segment_ids,
            "way_ids": sorted({way_id // 10000 for way_id in segment_ids}),
            "poi_ids": [row["osm_id"] for row in pois],
            "osm_camera_ids": [row["id"] for row in osm_cameras],
            "camera_ids": camera_ids,
            "light_ids": [row["id"] for row in light_rows],
        }
        statements = [
            # segment_scores rows go with their segments (ON DELETE CASCADE)
            f"DELETE FROM street_segments WHERE (ST_Intersects(geom, {_AREA}) "
            "OR way_id / 10000 = ANY(CAST(:way_ids AS BIGINT[]))) "
            "AND way_id <> ALL(CAST(:segment_ids AS BIGINT[]))",
            f"DELETE FROM pois WHERE ST_Intersects(geom, {_AREA}) "
            "AND osm_id <> ALL(CAST(:poi_ids AS BIGINT[]))",
            f"DELETE FROM detected_cameras WHERE source = 'osm' AND ST_Intersects(geom, {_AREA}) "
            "AND id <> ALL(CAST(:osm_camera_ids AS VARCHAR[]))",
            f"DELETE FROM detected_cameras WHERE source = 'mapillary_cv' AND ST_Intersects(geom, {_AREA})",
            f"DELETE FROM cv_observations WHERE ST_Intersects(geom, {_AREA})",
        ]
        if mapillary_status != "failed":
            # "off" has empty id lists, so everything Mapillary inside the area goes
            statements += [
                f"DELETE FROM detected_cameras WHERE source = 'mapillary' AND ST_Intersects(geom, {_AREA}) "
                "AND id <> ALL(CAST(:camera_ids AS VARCHAR[]))",
                f"DELETE FROM street_lights WHERE ST_Intersects(geom, {_AREA}) "
                "AND id <> ALL(CAST(:light_ids AS VARCHAR[]))",
            ]
        for statement in statements:
            await session.execute(text(statement), params)

    segment_count = await _batch_upsert(
        session,
        StreetSegment,
        segments,
        StreetSegment.way_id,
        ["highway_type", "lit", "source", "target", "geom"],
    )
    poi_count = await _batch_upsert(session, POI, pois, POI.osm_id, ["category", "weight", "geom"])
    camera_cols = ["source", "camera_type", "confidence", "geom"]
    osm_camera_count = await _batch_upsert(
        session, DetectedCamera, osm_cameras, DetectedCamera.id, camera_cols
    )
    await _batch_upsert(session, DetectedCamera, camera_rows, DetectedCamera.id, camera_cols)
    light_count = await _batch_upsert(session, StreetLight, light_rows, StreetLight.id, ["geom"])

    # An OSM-mapped camera wins over the Mapillary sighting of the same device
    await session.execute(
        text(
            "DELETE FROM detected_cameras m USING detected_cameras o "
            "WHERE m.source = 'mapillary' AND o.source = 'osm' "
            "AND ST_DWithin(m.geom::geography, o.geom::geography, :meters)"
        ),
        {"meters": CAMERA_DEDUPE_M},
    )
    mapillary_count = await session.scalar(
        text("SELECT COUNT(*) FROM detected_cameras WHERE id = ANY(CAST(:ids AS VARCHAR[]))"),
        {"ids": camera_ids},
    )

    # A detected street light marks an untagged street as lit; an OSM `lit` tag always wins
    await session.execute(
        text(
            "UPDATE street_segments s SET lit = 'yes' "
            "WHERE s.lit IS NULL AND s.way_id = ANY(CAST(:ids AS BIGINT[])) "
            "AND EXISTS (SELECT 1 FROM street_lights l "
            "WHERE ST_DWithin(s.geom::geography, l.geom::geography, :meters))"
        ),
        {"ids": segment_ids, "meters": LIGHT_RADIUS_M},
    )
    await session.commit()

    return OSMIngestionResult(
        segments_upserted=segment_count,
        pois_upserted=poi_count,
        cameras_upserted=osm_camera_count,
        mapillary_cameras=mapillary_count or 0,
        street_lights=light_count,
    )
