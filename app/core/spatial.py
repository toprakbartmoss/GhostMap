"""Uber H3 (Resolution 10) spatial indexing and PostGIS cache lookup helpers."""

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
import math

import h3
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import current_mapillary_token, settings
from app.db.models import ScannedCell
from app.schemas import BoundingBox

EARTH_RADIUS_M = 6_371_000.0


def get_h3_cells_for_radius(
    lat: float,
    lon: float,
    radius_meters: float,
    resolution: int | None = None,
) -> list[str]:
    """Compute sorted Uber H3 cells covering a circle around (lat, lon).

    Uses h3 v4 APIs (`latlng_to_cell`, `grid_disk`, `great_circle_distance`)
    with a one-edge buffer so boundary streets are not clipped.
    """
    res = resolution if resolution is not None else settings.h3_resolution
    center_cell = h3.latlng_to_cell(lat, lon, res)

    edge_length_m = h3.average_hexagon_edge_length(res, unit="m")
    # Center-to-center spacing along hex ring is ~sqrt(3) * edge_length
    ring_step_m = math.sqrt(3.0) * edge_length_m
    k_rings = max(1, math.ceil(radius_meters / ring_step_m) + 1)

    candidates = h3.grid_disk(center_cell, k_rings)
    max_dist_m = radius_meters + edge_length_m

    covered: list[str] = []
    for cell in candidates:
        c_lat, c_lon = h3.cell_to_latlng(cell)
        dist_m = h3.great_circle_distance((lat, lon), (c_lat, c_lon), unit="m")
        if dist_m <= max_dist_m:
            covered.append(cell)

    if center_cell not in covered:
        covered.append(center_cell)

    return sorted(covered)


async def find_missing_h3_cells(
    session: AsyncSession,
    lat: float,
    lon: float,
    radius_meters: float,
    resolution: int | None = None,
    ttl_hours: int | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Compare requested H3 cells against PostGIS `scanned_cells` cache.

    While a Mapillary token is configured, cells scanned without Mapillary data count as missing.

    Returns:
        (all_cells, cached_cells, missing_cells)
    """
    res = resolution if resolution is not None else settings.h3_resolution
    effective_ttl = ttl_hours if ttl_hours is not None else settings.scan_cache_ttl_hours
    all_cells = get_h3_cells_for_radius(lat, lon, radius_meters, resolution=res)
    if not all_cells:
        return [], [], []

    stmt = select(ScannedCell.h3_index).where(
        ScannedCell.h3_index.in_(all_cells),
        ScannedCell.resolution == res,
    )
    if current_mapillary_token():
        stmt = stmt.where(ScannedCell.mapillary.is_(True))
    if effective_ttl > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=effective_ttl)
        stmt = stmt.where(ScannedCell.last_scanned_at >= cutoff)

    result = await session.execute(stmt)
    cached_set = set(result.scalars().all())

    cached_cells = [cell for cell in all_cells if cell in cached_set]
    missing_cells = [cell for cell in all_cells if cell not in cached_set]
    return all_cells, cached_cells, missing_cells


def compute_cells_bbox(
    h3_indices: Sequence[str],
    buffer_meters: float = 50.0,
) -> BoundingBox:
    """Compute a unified WGS84 BoundingBox enclosing all vertex boundaries of H3 cells."""
    if not h3_indices:
        raise ValueError("h3_indices cannot be empty when computing a bounding box")

    lats: list[float] = []
    lons: list[float] = []
    for cell in h3_indices:
        boundary = h3.cell_to_boundary(cell)
        for v_lat, v_lon in boundary:
            lats.append(v_lat)
            lons.append(v_lon)

    min_lat, max_lat = min(lats), max(lats)
    min_lon, max_lon = min(lons), max(lons)

    mid_lat_rad = math.radians((min_lat + max_lat) / 2.0)
    d_lat = (buffer_meters / EARTH_RADIUS_M) * (180.0 / math.pi)
    cos_lat = max(0.01, math.cos(mid_lat_rad))
    d_lon = (buffer_meters / (EARTH_RADIUS_M * cos_lat)) * (180.0 / math.pi)

    return BoundingBox(
        south=max(-90.0, min_lat - d_lat),
        west=max(-180.0, min_lon - d_lon),
        north=min(90.0, max_lat + d_lat),
        east=min(180.0, max_lon + d_lon),
    )


async def mark_cells_scanned(
    session: AsyncSession,
    h3_indices: Sequence[str],
    resolution: int | None = None,
    mapillary: bool = False,
) -> int:
    """Bulk UPSERT H3 indices into PostGIS `scanned_cells` with current timestamp."""
    if not h3_indices:
        return 0

    res = resolution if resolution is not None else settings.h3_resolution
    now = datetime.now(timezone.utc)
    unique_cells = sorted(set(h3_indices))

    chunk_size = 500
    for i in range(0, len(unique_cells), chunk_size):
        chunk = unique_cells[i : i + chunk_size]
        rows = [
            {
                "h3_index": idx,
                "resolution": res,
                "last_scanned_at": now,
                "mapillary": mapillary,
            }
            for idx in chunk
        ]
        stmt = pg_insert(ScannedCell).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=[ScannedCell.h3_index],
            set_={
                "resolution": stmt.excluded.resolution,
                "last_scanned_at": stmt.excluded.last_scanned_at,
                "mapillary": stmt.excluded.mapillary,
            },
        )
        await session.execute(stmt)

    await session.commit()
    return len(unique_cells)
