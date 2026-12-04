"""Multi-parameter spatial scoring engine using PostGIS ST_DWithin and time-of-day curves."""

import json
import math
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas import BoundingBox, GeoJSONFeature, GeoJSONFeatureCollection

ROAD_CLASS_ACTIVITY: dict[str, float] = {
    "primary": 0.90,
    "secondary": 0.75,
    "tertiary": 0.60,
    "residential": 0.35,
    "footway": 0.30,
    "service": 0.15,
}
DEFAULT_ROAD_ACTIVITY = 0.30

HIGH_SECURITY_POI_CATEGORIES = frozenset(
    {"bank", "atm", "hospital", "public_transport_platform"}
)

POI_CATEGORIES = (
    "hospital",
    "public_transport_platform",
    "restaurant",
    "cafe",
    "bar",
    "bank",
    "pharmacy",
    "atm",
)


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def get_road_activity(highway_type: str | None) -> float:
    """Return baseline pedestrian/traffic activity score for an OSM highway tag."""
    if not highway_type:
        return DEFAULT_ROAD_ACTIVITY
    return ROAD_CLASS_ACTIVITY.get(highway_type, DEFAULT_ROAD_ACTIVITY)


def get_lit_factor(lit: str | None) -> float:
    """Map OSM `lit` tag to a normalized [0, 1] illumination score."""
    if not lit:
        return 0.50
    normalized = lit.strip().lower()
    if normalized in ("yes", "24/7", "automatic", "limited"):
        return 1.00
    if normalized in ("no", "disused"):
        return 0.15
    return 0.50


def get_poi_hour_multiplier(category: str, hour: int) -> float:
    """Return an hourly [0.05, 1.35] activity multiplier for a POI category at `hour` (0..23)."""
    h = int(hour) % 24
    if category == "hospital":
        return 1.00 if 7 <= h <= 21 else 0.75
    if category == "public_transport_platform":
        if h in (7, 8, 9, 17, 18, 19):
            return 1.30
        if 6 <= h <= 23:
            return 0.85
        return 0.20
    if category == "bar":
        if h >= 20 or h <= 2:
            return 1.35
        if 16 <= h < 20:
            return 0.75
        return 0.10
    if category == "restaurant":
        if h in (12, 13, 14, 19, 20, 21, 22):
            return 1.25
        if 8 <= h <= 23:
            return 0.70
        return 0.10
    if category == "cafe":
        if 8 <= h <= 18:
            return 1.15
        if 19 <= h <= 22:
            return 0.55
        return 0.10
    if category == "bank":
        if 9 <= h <= 17:
            return 1.15
        return 0.10
    if category == "pharmacy":
        if 8 <= h <= 19:
            return 1.05
        if 20 <= h <= 23:
            return 0.45
        return 0.15
    if category == "atm":
        if 8 <= h <= 21:
            return 0.90
        return 0.45
    return 1.00


def compute_scores_pure(
    poi_weight_sum: float,
    highway_type: str | None,
    lit: str | None,
    camera_conf_sum: float,
    high_sec_poi_count: int = 0,
    cv_crowd_avg: float | None = None,
    has_cv: bool = False,
    hour: int | None = None,
) -> tuple[float, float, float, float]:
    """Compute (surveillance_score, activity_score, ghost_score, confidence_level).

    Exact formula:
        ghost_score = 1.0 - (0.6 * surveillance_score + 0.4 * activity_score)
    All returned values are clamped to [0.0, 1.0].
    """
    road_act = get_road_activity(highway_type)
    lit_factor = get_lit_factor(lit)
    poi_norm = 1.0 - math.exp(-max(0.0, poi_weight_sum) / 2.5)

    # Nighttime attenuation for streets explicitly tagged unlit vs lit
    night_dampening = 1.0
    if hour is not None and (hour < 6 or hour >= 21):
        night_dampening = 0.70 if lit_factor < 0.30 else 0.90

    if has_cv and cv_crowd_avg is not None:
        cv_crowd_norm = 1.0 - math.exp(-max(0.0, cv_crowd_avg) / 5.0)
        raw_activity = (
            0.35 * road_act + 0.35 * poi_norm + 0.10 * lit_factor + 0.20 * cv_crowd_norm
        ) * night_dampening
    else:
        raw_activity = (0.45 * road_act + 0.40 * poi_norm + 0.15 * lit_factor) * night_dampening
    activity_score = _clamp01(raw_activity)

    cam_signal = 1.0 - math.exp(-max(0.0, camera_conf_sum) / 1.5)
    high_sec_proxy = min(1.0, max(0, high_sec_poi_count) * 0.18)
    raw_surveillance = 0.70 * cam_signal + 0.15 * lit_factor + 0.15 * high_sec_proxy
    surveillance_score = _clamp01(raw_surveillance)

    ghost_score = _clamp01(1.0 - (0.6 * surveillance_score + 0.4 * activity_score))

    confidence_level = 0.40
    if lit is not None:
        confidence_level += 0.15
    if poi_weight_sum > 0.0:
        confidence_level += 0.15
    if camera_conf_sum > 0.0:
        confidence_level += 0.15
    if has_cv:
        confidence_level += 0.15
    confidence_level = _clamp01(confidence_level)

    return (
        round(surveillance_score, 6),
        round(activity_score, 6),
        round(ghost_score, 6),
        round(confidence_level, 6),
    )


async def compute_and_store_scores_for_bbox(
    session: AsyncSession,
    bbox: BoundingBox,
) -> int:
    """Aggregate PostGIS ST_DWithin features (40m POIs, 30m cameras/CV) and UPSERT scores."""
    sql = text(
        """
        WITH target_segments AS (
            SELECT way_id, highway_type, lit, geom
            FROM street_segments
            WHERE geom && ST_MakeEnvelope(:west, :south, :east, :north, 4326)
               OR NOT EXISTS (
                   SELECT 1 FROM segment_scores ss WHERE ss.way_id = street_segments.way_id
               )
        ),
        poi_agg AS (
            SELECT
                s.way_id,
                COALESCE(SUM(p.weight), 0.0) AS poi_weight_sum,
                COALESCE(
                    SUM(
                        CASE
                            WHEN p.category IN ('bank', 'atm', 'hospital', 'public_transport_platform')
                            THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS high_sec_poi_count
            FROM target_segments s
            LEFT JOIN pois p
                ON ST_DWithin(s.geom::geography, p.geom::geography, 40.0)
            GROUP BY s.way_id
        ),
        cam_agg AS (
            SELECT
                s.way_id,
                COALESCE(SUM(c.confidence), 0.0) AS camera_conf_sum
            FROM target_segments s
            LEFT JOIN detected_cameras c
                ON ST_DWithin(s.geom::geography, c.geom::geography, 30.0)
            GROUP BY s.way_id
        ),
        cv_agg AS (
            SELECT
                s.way_id,
                COUNT(o.image_id) AS cv_count,
                COALESCE(AVG(o.person_count + 0.5 * o.vehicle_count), 0.0) AS cv_crowd_avg
            FROM target_segments s
            LEFT JOIN cv_observations o
                ON ST_DWithin(s.geom::geography, o.geom::geography, 30.0)
            GROUP BY s.way_id
        ),
        computed AS (
            SELECT
                s.way_id,
                LEAST(1.0, GREATEST(0.0,
                    0.70 * (1.0 - EXP(-cam.camera_conf_sum / 1.5))
                    + 0.15 * (
                        CASE
                            WHEN LOWER(COALESCE(s.lit, '')) IN ('yes', '24/7', 'automatic', 'limited') THEN 1.0
                            WHEN LOWER(COALESCE(s.lit, '')) IN ('no', 'disused') THEN 0.15
                            ELSE 0.50
                        END
                    )
                    + 0.15 * LEAST(1.0, pa.high_sec_poi_count * 0.18)
                )) AS surveillance_score,
                LEAST(1.0, GREATEST(0.0,
                    CASE
                        WHEN cv.cv_count > 0 THEN
                            0.35 * (
                                CASE s.highway_type
                                    WHEN 'primary' THEN 0.90
                                    WHEN 'secondary' THEN 0.75
                                    WHEN 'tertiary' THEN 0.60
                                    WHEN 'residential' THEN 0.35
                                    WHEN 'footway' THEN 0.30
                                    WHEN 'service' THEN 0.15
                                    ELSE 0.30
                                END
                            )
                            + 0.35 * (1.0 - EXP(-pa.poi_weight_sum / 2.5))
                            + 0.10 * (
                                CASE
                                    WHEN LOWER(COALESCE(s.lit, '')) IN ('yes', '24/7', 'automatic', 'limited') THEN 1.0
                                    WHEN LOWER(COALESCE(s.lit, '')) IN ('no', 'disused') THEN 0.15
                                    ELSE 0.50
                                END
                            )
                            + 0.20 * (1.0 - EXP(-cv.cv_crowd_avg / 5.0))
                        ELSE
                            0.45 * (
                                CASE s.highway_type
                                    WHEN 'primary' THEN 0.90
                                    WHEN 'secondary' THEN 0.75
                                    WHEN 'tertiary' THEN 0.60
                                    WHEN 'residential' THEN 0.35
                                    WHEN 'footway' THEN 0.30
                                    WHEN 'service' THEN 0.15
                                    ELSE 0.30
                                END
                            )
                            + 0.40 * (1.0 - EXP(-pa.poi_weight_sum / 2.5))
                            + 0.15 * (
                                CASE
                                    WHEN LOWER(COALESCE(s.lit, '')) IN ('yes', '24/7', 'automatic', 'limited') THEN 1.0
                                    WHEN LOWER(COALESCE(s.lit, '')) IN ('no', 'disused') THEN 0.15
                                    ELSE 0.50
                                END
                            )
                    END
                )) AS activity_score,
                LEAST(1.0,
                    0.40
                    + CASE WHEN s.lit IS NOT NULL THEN 0.15 ELSE 0.0 END
                    + CASE WHEN pa.poi_weight_sum > 0.0 THEN 0.15 ELSE 0.0 END
                    + CASE WHEN cam.camera_conf_sum > 0.0 THEN 0.15 ELSE 0.0 END
                    + CASE WHEN cv.cv_count > 0 THEN 0.15 ELSE 0.0 END
                ) AS confidence_level
            FROM target_segments s
            JOIN poi_agg pa ON pa.way_id = s.way_id
            JOIN cam_agg cam ON cam.way_id = s.way_id
            JOIN cv_agg cv ON cv.way_id = s.way_id
        )
        INSERT INTO segment_scores (
            way_id,
            surveillance_score,
            activity_score,
            ghost_score,
            confidence_level,
            updated_at
        )
        SELECT
            way_id,
            surveillance_score,
            activity_score,
            LEAST(1.0, GREATEST(0.0, 1.0 - (0.6 * surveillance_score + 0.4 * activity_score))) AS ghost_score,
            confidence_level,
            NOW()
        FROM computed
        ON CONFLICT (way_id) DO UPDATE SET
            surveillance_score = EXCLUDED.surveillance_score,
            activity_score = EXCLUDED.activity_score,
            ghost_score = EXCLUDED.ghost_score,
            confidence_level = EXCLUDED.confidence_level,
            updated_at = NOW();
        """
    )

    result = await session.execute(
        sql,
        {
            "west": bbox.west,
            "south": bbox.south,
            "east": bbox.east,
            "north": bbox.north,
        },
    )
    await session.commit()
    return int(result.rowcount or 0)


def _build_hour_case_sql(hour: int) -> str:
    """Build a deterministic SQL CASE expression for hourly POI weighting."""
    clauses = [
        f"WHEN '{cat}' THEN {get_poi_hour_multiplier(cat, hour):.4f}"
        for cat in POI_CATEGORIES
    ]
    return "CASE p.category " + " ".join(clauses) + " ELSE 1.0 END"


async def query_scored_segments_geojson(
    session: AsyncSession,
    lat: float,
    lon: float,
    radius_meters: float,
    hour: int | None = None,
) -> GeoJSONFeatureCollection:
    """Query scored street segments within radius as a GeoJSON FeatureCollection."""
    if hour is None:
        sql = text(
            """
            SELECT
                s.way_id,
                s.highway_type,
                s.lit,
                sc.surveillance_score,
                sc.activity_score,
                sc.ghost_score,
                sc.confidence_level,
                ST_AsGeoJSON(s.geom) AS geojson
            FROM street_segments s
            JOIN segment_scores sc ON sc.way_id = s.way_id
            WHERE ST_DWithin(
                s.geom::geography,
                ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography,
                :radius
            )
            ORDER BY sc.ghost_score DESC, s.way_id ASC;
            """
        )
        rows = (await session.execute(sql, {"lat": lat, "lon": lon, "radius": radius_meters})).mappings().all()
    else:
        hour_case = _build_hour_case_sql(hour)
        is_night = hour < 6 or hour >= 21
        night_sql = (
            "CASE WHEN LOWER(COALESCE(s.lit, '')) IN ('no', 'disused') THEN 0.70 ELSE 0.90 END"
            if is_night
            else "1.0"
        )
        sql = text(
            f"""
            WITH area_segments AS (
                SELECT
                    s.way_id,
                    s.highway_type,
                    s.lit,
                    s.geom,
                    sc.surveillance_score,
                    sc.confidence_level
                FROM street_segments s
                JOIN segment_scores sc ON sc.way_id = s.way_id
                WHERE ST_DWithin(
                    s.geom::geography,
                    ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography,
                    :radius
                )
            ),
            hourly_pois AS (
                SELECT
                    s.way_id,
                    COALESCE(SUM(p.weight * ({hour_case})), 0.0) AS poi_weight_sum
                FROM area_segments s
                LEFT JOIN pois p
                    ON ST_DWithin(s.geom::geography, p.geom::geography, 40.0)
                GROUP BY s.way_id
            ),
            cv_agg AS (
                SELECT
                    s.way_id,
                    COUNT(o.image_id) AS cv_count,
                    COALESCE(AVG(o.person_count + 0.5 * o.vehicle_count), 0.0) AS cv_crowd_avg
                FROM area_segments s
                LEFT JOIN cv_observations o
                    ON ST_DWithin(s.geom::geography, o.geom::geography, 30.0)
                GROUP BY s.way_id
            ),
            recalculated AS (
                SELECT
                    s.way_id,
                    s.highway_type,
                    s.lit,
                    s.surveillance_score,
                    s.confidence_level,
                    ST_AsGeoJSON(s.geom) AS geojson,
                    LEAST(1.0, GREATEST(0.0,
                        (
                            CASE
                                WHEN cv.cv_count > 0 THEN
                                    0.35 * (
                                        CASE s.highway_type
                                            WHEN 'primary' THEN 0.90
                                            WHEN 'secondary' THEN 0.75
                                            WHEN 'tertiary' THEN 0.60
                                            WHEN 'residential' THEN 0.35
                                            WHEN 'footway' THEN 0.30
                                            WHEN 'service' THEN 0.15
                                            ELSE 0.30
                                        END
                                    )
                                    + 0.35 * (1.0 - EXP(-hp.poi_weight_sum / 2.5))
                                    + 0.10 * (
                                        CASE
                                            WHEN LOWER(COALESCE(s.lit, '')) IN ('yes', '24/7', 'automatic', 'limited') THEN 1.0
                                            WHEN LOWER(COALESCE(s.lit, '')) IN ('no', 'disused') THEN 0.15
                                            ELSE 0.50
                                        END
                                    )
                                    + 0.20 * (1.0 - EXP(-cv.cv_crowd_avg / 5.0))
                                ELSE
                                    0.45 * (
                                        CASE s.highway_type
                                            WHEN 'primary' THEN 0.90
                                            WHEN 'secondary' THEN 0.75
                                            WHEN 'tertiary' THEN 0.60
                                            WHEN 'residential' THEN 0.35
                                            WHEN 'footway' THEN 0.30
                                            WHEN 'service' THEN 0.15
                                            ELSE 0.30
                                        END
                                    )
                                    + 0.40 * (1.0 - EXP(-hp.poi_weight_sum / 2.5))
                                    + 0.15 * (
                                        CASE
                                            WHEN LOWER(COALESCE(s.lit, '')) IN ('yes', '24/7', 'automatic', 'limited') THEN 1.0
                                            WHEN LOWER(COALESCE(s.lit, '')) IN ('no', 'disused') THEN 0.15
                                            ELSE 0.50
                                        END
                                    )
                            END
                        ) * ({night_sql})
                    )) AS activity_score
                FROM area_segments s
                JOIN hourly_pois hp ON hp.way_id = s.way_id
                JOIN cv_agg cv ON cv.way_id = s.way_id
            )
            SELECT
                way_id,
                highway_type,
                lit,
                surveillance_score,
                activity_score,
                LEAST(1.0, GREATEST(0.0, 1.0 - (0.6 * surveillance_score + 0.4 * activity_score))) AS ghost_score,
                confidence_level,
                geojson
            FROM recalculated
            ORDER BY ghost_score DESC, way_id ASC;
            """
        )
        rows = (await session.execute(sql, {"lat": lat, "lon": lon, "radius": radius_meters})).mappings().all()

    features: list[GeoJSONFeature] = []
    for row in rows:
        geom_obj: dict[str, Any] = (
            json.loads(row["geojson"])
            if isinstance(row["geojson"], str)
            else row["geojson"]
        )
        features.append(
            GeoJSONFeature(
                id=int(row["way_id"]),
                geometry=geom_obj,
                properties={
                    "way_id": int(row["way_id"]),
                    "highway_type": row["highway_type"],
                    "lit": row["lit"],
                    "surveillance_score": round(float(row["surveillance_score"]), 4),
                    "activity_score": round(float(row["activity_score"]), 4),
                    "ghost_score": round(float(row["ghost_score"]), 4),
                    "confidence_level": round(float(row["confidence_level"]), 4),
                },
            )
        )

    return GeoJSONFeatureCollection(
        features=features,
        metadata={
            "lat": lat,
            "lon": lon,
            "radius": radius_meters,
            "hour": hour,
            "segment_count": len(features),
        },
    )


async def query_overlays_geojson(
    session: AsyncSession,
    lat: float,
    lon: float,
    radius_meters: float,
) -> GeoJSONFeatureCollection:
    """Query detected cameras and POIs inside radius as a GeoJSON FeatureCollection."""
    cam_sql = text(
        """
        SELECT
            id,
            source,
            camera_type,
            confidence,
            ST_AsGeoJSON(geom) AS geojson
        FROM detected_cameras
        WHERE ST_DWithin(
            geom::geography,
            ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography,
            :radius
        )
        ORDER BY confidence DESC, id ASC;
        """
    )
    poi_sql = text(
        """
        SELECT
            osm_id,
            category,
            weight,
            ST_AsGeoJSON(geom) AS geojson
        FROM pois
        WHERE ST_DWithin(
            geom::geography,
            ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography,
            :radius
        )
        ORDER BY weight DESC, osm_id ASC;
        """
    )

    params = {"lat": lat, "lon": lon, "radius": radius_meters}
    cam_rows = (await session.execute(cam_sql, params)).mappings().all()
    poi_rows = (await session.execute(poi_sql, params)).mappings().all()

    features: list[GeoJSONFeature] = []
    for row in cam_rows:
        geom_obj: dict[str, Any] = (
            json.loads(row["geojson"])
            if isinstance(row["geojson"], str)
            else row["geojson"]
        )
        features.append(
            GeoJSONFeature(
                id=str(row["id"]),
                geometry=geom_obj,
                properties={
                    "feature_type": "camera",
                    "id": str(row["id"]),
                    "source": row["source"],
                    "camera_type": row["camera_type"],
                    "confidence": round(float(row["confidence"]), 4),
                },
            )
        )

    for row in poi_rows:
        geom_obj = (
            json.loads(row["geojson"])
            if isinstance(row["geojson"], str)
            else row["geojson"]
        )
        features.append(
            GeoJSONFeature(
                id=int(row["osm_id"]),
                geometry=geom_obj,
                properties={
                    "feature_type": "poi",
                    "osm_id": int(row["osm_id"]),
                    "category": row["category"],
                    "weight": round(float(row["weight"]), 4),
                },
            )
        )

    return GeoJSONFeatureCollection(
        features=features,
        metadata={
            "lat": lat,
            "lon": lon,
            "radius": radius_meters,
            "camera_count": len(cam_rows),
            "poi_count": len(poi_rows),
        },
    )
