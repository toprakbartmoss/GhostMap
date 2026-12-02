"""Celery task orchestrating Overpass ingestion, Mapillary CV, scoring, and H3 caching."""

import asyncio
from collections.abc import Callable, Sequence
import logging
from typing import Any

from app.config import settings
from app.core.scoring import compute_and_store_scores_for_bbox
from app.core.spatial import compute_cells_bbox, mark_cells_scanned
from app.db.session import create_worker_session_factory
from app.ingestion.mapillary import fetch_mapillary_images_for_cells
from app.ingestion.osm import ingest_osm_for_bbox
from app.ml.detector import GhostCVPipeline
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


async def run_scan_pipeline(
    lat: float,
    lon: float,
    radius: float,
    missing_cells: Sequence[str],
    progress_cb: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Execute the full spatial ingestion, CV inference, scoring, and cache write pipeline."""

    def _notify(stage: str, meta: dict[str, Any]) -> None:
        if progress_cb is not None:
            progress_cb(stage, meta)

    if not missing_cells:
        return {
            "status": "completed",
            "lat": lat,
            "lon": lon,
            "radius": radius,
            "cells_marked": 0,
            "segments_upserted": 0,
            "pois_upserted": 0,
            "osm_cameras_upserted": 0,
            "mapillary_images": 0,
            "cv_cameras_upserted": 0,
            "segments_scored": 0,
        }

    bbox = compute_cells_bbox(missing_cells, buffer_meters=50.0)
    worker_engine, session_factory = create_worker_session_factory()

    try:
        async with session_factory() as session:
            _notify("ingesting_osm", {"missing_cells": len(missing_cells)})
            osm_res = await ingest_osm_for_bbox(session, bbox)

            _notify("fetching_mapillary", {"mapillary_enabled": settings.mapillary_enabled})
            images = await fetch_mapillary_images_for_cells(bbox, missing_cells)

            _notify("running_cv", {"image_count": len(images)})
            cv_images_processed = 0
            cv_cameras_upserted = 0
            if images:
                pipeline = GhostCVPipeline()
                cv_images_processed, cv_cameras_upserted = (
                    await pipeline.process_and_persist_images(session, images)
                )

            _notify("scoring_segments", {"segments_upserted": osm_res.segments_upserted})
            scored_count = await compute_and_store_scores_for_bbox(session, bbox)

            _notify("caching_cells", {"cells": len(missing_cells)})
            cells_marked = await mark_cells_scanned(session, missing_cells)

        return {
            "status": "completed",
            "lat": lat,
            "lon": lon,
            "radius": radius,
            "cells_marked": cells_marked,
            "segments_upserted": osm_res.segments_upserted,
            "pois_upserted": osm_res.pois_upserted,
            "osm_cameras_upserted": osm_res.cameras_upserted,
            "mapillary_images": cv_images_processed,
            "cv_cameras_upserted": cv_cameras_upserted,
            "segments_scored": scored_count,
        }
    finally:
        await worker_engine.dispose()


@celery_app.task(bind=True, name="ghostmap.scan_area")
def scan_area_task(
    self: Any,
    lat: float,
    lon: float,
    radius: float,
    missing_cells: list[str],
) -> dict[str, Any]:
    """Celery task wrapper executing `run_scan_pipeline` inside asyncio.run()."""

    def _on_progress(stage: str, meta: dict[str, Any]) -> None:
        self.update_state(state="PROGRESS", meta={"stage": stage, **meta})

    logger.info(
        "Starting scan_area_task job_id=%s lat=%.5f lon=%.5f radius=%.1f missing_cells=%d",
        self.request.id,
        lat,
        lon,
        radius,
        len(missing_cells),
    )
    return asyncio.run(
        run_scan_pipeline(
            lat=lat,
            lon=lon,
            radius=radius,
            missing_cells=missing_cells,
            progress_cb=_on_progress,
        )
    )
