"""Privacy-preserving shortest path routing using pgRouting pgr_dijkstra."""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas import GeoJSONFeature, GeoJSONFeatureCollection


# Reject start/end points that would snap farther than this from the scanned street graph.
MAX_SNAP_DISTANCE_M = 250.0


class RouteNotFoundError(Exception):
    """Raised when start/end graph vertices or a connecting path cannot be found."""


async def _find_nearest_vertex(
    session: AsyncSession,
    lat: float,
    lon: float,
) -> tuple[int, float] | None:
    """Find the closest pgRouting vertex ID (source or target) to (lat, lon).

    Returns (vertex_id, snap_distance_m) where the distance is geography meters from the
    query point to the chosen vertex.
    """
    sql = text(
        """
        WITH target_pt AS (
            SELECT ST_SetSRID(ST_MakePoint(:lon, :lat), 4326) AS pt
        ),
        nearest_seg AS (
            SELECT s.source, s.target, s.geom
            FROM street_segments s, target_pt t
            WHERE s.source IS NOT NULL AND s.target IS NOT NULL
            ORDER BY s.geom <-> t.pt
            LIMIT 1
        )
        SELECT
            CASE
                WHEN ST_Distance(ST_StartPoint(geom)::geography, t.pt::geography)
                     <= ST_Distance(ST_EndPoint(geom)::geography, t.pt::geography)
                THEN source
                ELSE target
            END AS vertex_id,
            LEAST(
                ST_Distance(ST_StartPoint(geom)::geography, t.pt::geography),
                ST_Distance(ST_EndPoint(geom)::geography, t.pt::geography)
            ) AS snap_distance_m
        FROM nearest_seg, target_pt t;
        """
    )
    res = await session.execute(sql, {"lat": lat, "lon": lon})
    row = res.first()
    if not row or row[0] is None:
        return None
    return int(row[0]), float(row[1])


async def compute_ghost_route(
    session: AsyncSession,
    start_lat: float,
    start_lon: float,
    end_lat: float,
    end_lon: float,
    privacy_weight: float = 3.0,
) -> GeoJSONFeatureCollection:
    """Compute the lowest-surveillance, lowest-activity route via pgRouting pgr_dijkstra.

    Edge cost formula:
        cost = ST_Length(geom::geography) * (1.0 + privacy_weight * POWER(1.0 - ghost_score, 2))
    """
    if not (0.0 <= privacy_weight <= 100.0):
        raise ValueError("privacy_weight must be between 0.0 and 100.0")

    start_snap = await _find_nearest_vertex(session, start_lat, start_lon)
    end_snap = await _find_nearest_vertex(session, end_lat, end_lon)
    if start_snap is None or end_snap is None:
        raise RouteNotFoundError("No street graph vertices found near the requested coordinates.")
    start_vertex, start_snap_distance_m = start_snap
    end_vertex, end_snap_distance_m = end_snap

    if start_snap_distance_m > MAX_SNAP_DISTANCE_M:
        raise RouteNotFoundError(
            f"Start point is {start_snap_distance_m:.0f} m from the nearest scanned street; "
            "scan this area first."
        )
    if end_snap_distance_m > MAX_SNAP_DISTANCE_M:
        raise RouteNotFoundError(
            f"End point is {end_snap_distance_m:.0f} m from the nearest scanned street; "
            "scan this area first."
        )

    if start_vertex == end_vertex:
        raise RouteNotFoundError("Start and end snap to the same intersection vertex.")

    pad_deg = 0.025  # ~2.5 km routing envelope around start/end
    west = max(-180.0, min(start_lon, end_lon) - pad_deg)
    east = min(180.0, max(start_lon, end_lon) + pad_deg)
    south = max(-90.0, min(start_lat, end_lat) - pad_deg)
    north = min(90.0, max(start_lat, end_lat) + pad_deg)

    # Numeric literals are strictly float-validated above so inner pgRouting SQL string is safe
    pw = float(privacy_weight)
    edges_sql = (
        "SELECT "
        "s.way_id AS id, "
        "s.source, "
        "s.target, "
        f"(GREATEST(ST_Length(s.geom::geography), 0.1) * (1.0 + {pw:.6f} * POWER(1.0 - COALESCE(sc.ghost_score, 0.5), 2))) AS cost, "
        f"(GREATEST(ST_Length(s.geom::geography), 0.1) * (1.0 + {pw:.6f} * POWER(1.0 - COALESCE(sc.ghost_score, 0.5), 2))) AS reverse_cost "
        "FROM street_segments s "
        "LEFT JOIN segment_scores sc ON sc.way_id = s.way_id "
        "WHERE s.source IS NOT NULL AND s.target IS NOT NULL "
        f"AND s.geom && ST_MakeEnvelope({west:.7f}, {south:.7f}, {east:.7f}, {north:.7f}, 4326)"
    )

    route_sql = text(
        """
        SELECT
            d.seq,
            d.node,
            d.edge,
            d.cost,
            d.agg_cost,
            s.way_id,
            s.highway_type,
            s.lit,
            ST_Length(s.geom::geography) AS length_m,
            COALESCE(sc.surveillance_score, 0.5) AS surveillance_score,
            COALESCE(sc.activity_score, 0.5) AS activity_score,
            COALESCE(sc.ghost_score, 0.5) AS ghost_score,
            ST_AsGeoJSON(s.geom) AS geojson
        FROM pgr_dijkstra(
            :edges_sql,
            CAST(:start_v AS BIGINT),
            CAST(:end_v AS BIGINT),
            directed := false
        ) AS d
        JOIN street_segments s ON s.way_id = d.edge
        LEFT JOIN segment_scores sc ON sc.way_id = s.way_id
        WHERE d.edge <> -1
        ORDER BY d.seq ASC;
        """
    )

    rows = (
        await session.execute(
            route_sql,
            {
                "edges_sql": edges_sql,
                "start_v": start_vertex,
                "end_v": end_vertex,
            },
        )
    ).mappings().all()

    if not rows:
        raise RouteNotFoundError("No valid path found between the requested points.")

    features: list[GeoJSONFeature] = []
    total_distance_m = 0.0
    total_cost = 0.0
    weighted_ghost = 0.0
    weighted_surv = 0.0
    weighted_act = 0.0

    for row in rows:
        length_m = float(row["length_m"])
        ghost = float(row["ghost_score"])
        surv = float(row["surveillance_score"])
        act = float(row["activity_score"])
        total_distance_m += length_m
        total_cost += float(row["cost"])
        weighted_ghost += ghost * length_m
        weighted_surv += surv * length_m
        weighted_act += act * length_m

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
                    "seq": int(row["seq"]),
                    "way_id": int(row["way_id"]),
                    "highway_type": row["highway_type"],
                    "lit": row["lit"],
                    "length_m": round(length_m, 2),
                    "cost": round(float(row["cost"]), 2),
                    "ghost_score": round(ghost, 4),
                    "surveillance_score": round(surv, 4),
                    "activity_score": round(act, 4),
                },
            )
        )

    denom = max(total_distance_m, 1e-6)
    return GeoJSONFeatureCollection(
        features=features,
        metadata={
            "start_vertex": start_vertex,
            "end_vertex": end_vertex,
            "start_snap_distance_m": round(start_snap_distance_m, 2),
            "end_snap_distance_m": round(end_snap_distance_m, 2),
            "privacy_weight": privacy_weight,
            "segment_count": len(features),
            "total_distance_m": round(total_distance_m, 2),
            "total_cost": round(total_cost, 2),
            "avg_ghost_score": round(weighted_ghost / denom, 4),
            "avg_surveillance_score": round(weighted_surv / denom, 4),
            "avg_activity_score": round(weighted_act / denom, 4),
        },
    )
