"""Celery task orchestrating Overpass ingestion, Mapillary CV, scoring, and H3 caching."""

import asyncio
from collections.abc import Callable, Sequence
import logging
from typing import Any

from app.config import current_mapillary_token
from app.core.scoring import compute_and_store_scores_for_bbox
from app.core.spatial import compute_cells_bbox, mark_cells_scanned
from app.db.session import create_worker_session_factory
from app.ingestion.mapillary import fetch_mapillary_features, fetch_mapillary_images_for_cells
from app.ingestion.osm import fetch_overpass_data
from app.ingestion.persist import persist_scan
from app.ml.detector import GhostCVPipeline
from app.workers.celery_app import celery_app
from app.workers.inflight import release_cells

logger = logging.getLogger(__name__)

_cv_pipeline: GhostCVPipeline | None = None


def _get_cv_pipeline() -> GhostCVPipeline:
    """Return a per-process CV pipeline so YOLO/ONNX models load once, not on every scan."""
    global _cv_pipeline
    if _cv_pipeline is None:
        _cv_pipeline = GhostCVPipeline()
    return _cv_pipeline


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
            "mapillary_status": "off",
            "mapillary_cameras": 0,
            "street_lights": 0,
            "osm_complete": True,
        }

    # Wider ingestion bbox so POIs/cameras just outside the scoring bbox are available at its edges
    ingest_bbox = compute_cells_bbox(missing_cells, buffer_meters=100.0)
    score_bbox = compute_cells_bbox(missing_cells, buffer_meters=50.0)
    worker_engine, session_factory = create_worker_session_factory()

    try:
        async with session_factory() as session:
            _notify("ingesting_osm", {"missing_cells": len(missing_cells)})
            payload = await fetch_overpass_data(ingest_bbox)
            osm_complete = payload.get("complete", True)

            _notify("fetching_mapillary", {"mapillary_enabled": bool(current_mapillary_token())})
            mapillary_status, cameras, lights = await fetch_mapillary_features(ingest_bbox)
            # Imagery is only worth downloading when a real detector can read it
            pipeline = _get_cv_pipeline() if current_mapillary_token() else None
            images = []
            if pipeline is not None and pipeline.is_available:
                images = await fetch_mapillary_images_for_cells(ingest_bbox, missing_cells)

            osm_res = await persist_scan(
                session, payload, missing_cells, mapillary_status, cameras, lights
            )

            _notify("running_cv", {"image_count": len(images)})
            cv_images_processed = 0
            cv_cameras_upserted = 0
            if images:
                cv_images_processed, cv_cameras_upserted = (
                    await pipeline.process_and_persist_images(session, images)
                )

            _notify("scoring_segments", {"segments_upserted": osm_res.segments_upserted})
            scored_count = await compute_and_store_scores_for_bbox(session, score_bbox)

            _notify("caching_cells", {"cells": len(missing_cells)})
            # A partial OSM result must not be cached as a finished scan
            cells_marked = 0
            if osm_complete:
                cells_marked = await mark_cells_scanned(
                    session, missing_cells, mapillary=mapillary_status == "ok"
                )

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
            "mapillary_status": mapillary_status,
            "mapillary_cameras": osm_res.mapillary_cameras,
            "street_lights": osm_res.street_lights,
            "osm_complete": osm_complete,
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
    try:
        return asyncio.run(
            run_scan_pipeline(
                lat=lat,
                lon=lon,
                radius=radius,
                missing_cells=missing_cells,
                progress_cb=_on_progress,
            )
        )
    finally:
        try:
            release_cells(missing_cells)
        except Exception:  # a Redis outage must not mask the scan result; claims expire via TTL
            logger.warning("Failed to release in-flight claims for job_id=%s", self.request.id, exc_info=True)
