"""Unit tests for H3 spatial caching, Overpass parsing, CV ROI/fallbacks, and scoring."""

from io import BytesIO
from unittest.mock import AsyncMock, MagicMock

import h3
import numpy as np
from PIL import Image
import pytest

from app.config import settings
from app.core.scoring import compute_scores_pure, get_poi_hour_multiplier
from app.core.spatial import (
    compute_cells_bbox,
    find_missing_h3_cells,
    get_h3_cells_for_radius,
)
from app.ingestion.mapillary import fetch_mapillary_images_for_cells
from app.ingestion.osm import parse_overpass_payload
from app.ml.detector import (
    CCTVDetector,
    CrowdDetector,
    GhostCVPipeline,
    apply_roi_crop,
    decode_image_bytes,
)
from app.schemas import MapillaryImage


def test_h3_cells_for_radius_deterministic_and_scales():
    lat, lon = 41.0082, 28.9784
    center = h3.latlng_to_cell(lat, lon, 10)

    small_cells = get_h3_cells_for_radius(lat, lon, 150.0, resolution=10)
    large_cells = get_h3_cells_for_radius(lat, lon, 500.0, resolution=10)

    assert small_cells == get_h3_cells_for_radius(lat, lon, 150.0, resolution=10)
    assert center in small_cells
    assert center in large_cells
    assert len(large_cells) > len(small_cells)
    assert all(h3.get_resolution(c) == 10 for c in large_cells)


@pytest.mark.asyncio
async def test_find_missing_h3_cells_cache_states():
    lat, lon, radius = 41.0082, 28.9784, 200.0
    expected_cells = get_h3_cells_for_radius(lat, lon, radius, resolution=10)
    assert len(expected_cells) >= 3

    def _make_session(cached: list[str]) -> AsyncMock:
        session = AsyncMock()
        scalars_mock = MagicMock()
        scalars_mock.all.return_value = cached
        result_mock = MagicMock()
        result_mock.scalars.return_value = scalars_mock
        session.execute.return_value = result_mock
        return session

    # 1) All missing
    all_c, cached_c, missing_c = await find_missing_h3_cells(
        _make_session([]), lat, lon, radius, resolution=10
    )
    assert all_c == expected_cells
    assert cached_c == []
    assert missing_c == expected_cells

    # 2) Partial cache hit
    partial = expected_cells[:2]
    all_c, cached_c, missing_c = await find_missing_h3_cells(
        _make_session(partial), lat, lon, radius, resolution=10
    )
    assert cached_c == partial
    assert missing_c == expected_cells[2:]

    # 3) 100% cached
    all_c, cached_c, missing_c = await find_missing_h3_cells(
        _make_session(expected_cells), lat, lon, radius, resolution=10
    )
    assert cached_c == expected_cells
    assert missing_c == []


def test_compute_cells_bbox_contains_centers_and_respects_buffer():
    cells = get_h3_cells_for_radius(41.0082, 28.9784, 250.0, resolution=10)
    bbox_small = compute_cells_bbox(cells, buffer_meters=10.0)
    bbox_large = compute_cells_bbox(cells, buffer_meters=200.0)

    assert bbox_large.south < bbox_small.south
    assert bbox_large.west < bbox_small.west
    assert bbox_large.north > bbox_small.north
    assert bbox_large.east > bbox_small.east

    for c in cells:
        c_lat, c_lon = h3.cell_to_latlng(c)
        assert bbox_small.south <= c_lat <= bbox_small.north
        assert bbox_small.west <= c_lon <= bbox_small.east


def test_parse_overpass_payload_splits_intersections_and_extracts_entities():
    payload = {
        "elements": [
            {"type": "node", "id": 1, "lat": 41.001, "lon": 28.971},
            {"type": "node", "id": 2, "lat": 41.002, "lon": 28.972},  # shared intersection
            {"type": "node", "id": 3, "lat": 41.003, "lon": 28.973},
            {"type": "node", "id": 4, "lat": 41.002, "lon": 28.970},
            {"type": "node", "id": 5, "lat": 41.002, "lon": 28.974},
            {
                "type": "way",
                "id": 100,
                "nodes": [1, 2, 3],
                "tags": {"highway": "residential", "lit": "yes"},
            },
            {
                "type": "way",
                "id": 200,
                "nodes": [4, 2, 5],
                "tags": {"highway": "tertiary"},
            },
            {
                "type": "node",
                "id": 9001,
                "lat": 41.0021,
                "lon": 28.9721,
                "tags": {"amenity": "cafe", "name": "Test Cafe"},
            },
            {
                "type": "node",
                "id": 9002,
                "lat": 41.0022,
                "lon": 28.9722,
                "tags": {"man_made": "surveillance", "camera:type": "dome"},
            },
        ]
    }

    segments, pois, cameras = parse_overpass_payload(payload)

    # Both ways cross node 2 -> each splits into 2 connected segments = 4 total
    assert len(segments) == 4
    pairs = {(s["source"], s["target"]) for s in segments}
    assert (1, 2) in pairs and (2, 3) in pairs
    assert (4, 2) in pairs and (2, 5) in pairs
    assert any(s["lit"] == "yes" for s in segments)

    assert len(pois) == 1
    assert pois[0]["category"] == "cafe"
    assert pois[0]["weight"] == pytest.approx(0.80)

    assert len(cameras) == 1
    assert cameras[0]["source"] == "osm"
    assert cameras[0]["camera_type"] == "dome"


def test_apply_roi_crop_and_cv_graceful_fallback():
    # Create an in-memory 200x400 RGB PNG
    arr = np.zeros((200, 400, 3), dtype=np.uint8)
    buf = BytesIO()
    Image.fromarray(arr).save(buf, format="PNG")
    raw_bytes = buf.getvalue()

    decoded = decode_image_bytes(raw_bytes)
    assert decoded.shape == (200, 400, 3)

    roi = apply_roi_crop(decoded, top_ratio=0.10, bottom_ratio=0.25)
    # 200 - 20 (top 10%) - 50 (bottom 25%) = 130 rows
    assert roi.shape == (130, 400, 3)

    # Non-existent ONNX model -> StubCCTVDetector returns []
    cctv = CCTVDetector(model_path="models/definitely_missing_cctv.onnx")
    assert cctv.is_stub is True
    assert cctv.detect(roi) == []

    # Mocked CrowdDetector to avoid downloading weights during unit tests
    crowd = CrowdDetector()
    crowd.detect = MagicMock(return_value=(3, 1))

    pipeline = GhostCVPipeline(crowd_detector=crowd, cctv_detector=cctv)
    res = pipeline.analyze_image_bytes(
        raw_bytes,
        MapillaryImage(
            id="img_123",
            thumb_1024_url="https://example.com/123.jpg",
            lat=41.0082,
            lon=28.9784,
            compass_angle=90.0,
        ),
    )
    assert res.person_count == 3
    assert res.vehicle_count == 1
    assert res.cameras == []


@pytest.mark.asyncio
async def test_mapillary_graceful_degradation_without_token(monkeypatch):
    monkeypatch.setattr(settings, "mapillary_token", "")
    cells = get_h3_cells_for_radius(41.0082, 28.9784, 150.0, resolution=10)
    bbox = compute_cells_bbox(cells)

    images = await fetch_mapillary_images_for_cells(bbox, cells)
    assert images == []


def test_compute_scores_pure_and_hourly_poi_multipliers():
    surv, act, ghost, conf = compute_scores_pure(
        poi_weight_sum=2.0,
        highway_type="secondary",
        lit="yes",
        camera_conf_sum=1.8,
        high_sec_poi_count=2,
        cv_crowd_avg=4.0,
        has_cv=True,
    )
    assert 0.0 <= surv <= 1.0
    assert 0.0 <= act <= 1.0
    assert 0.0 <= ghost <= 1.0
    assert 0.0 <= conf <= 1.0
    assert ghost == pytest.approx(1.0 - (0.6 * surv + 0.4 * act), abs=1e-5)

    # Unlit service alley with zero POIs & zero cameras has much higher ghost_score
    _, _, alley_ghost, _ = compute_scores_pure(
        poi_weight_sum=0.0,
        highway_type="service",
        lit="no",
        camera_conf_sum=0.0,
    )
    assert alley_ghost > ghost

    # Hourly POI behavior check
    assert get_poi_hour_multiplier("bar", 22) > get_poi_hour_multiplier("bar", 8)
    assert get_poi_hour_multiplier("bank", 11) > get_poi_hour_multiplier("bank", 22)


def test_parse_overpass_payload_filters_non_street_highways():
    payload = {
        "elements": [
            {"type": "node", "id": 1, "lat": 41.001, "lon": 28.971},
            {"type": "node", "id": 2, "lat": 41.002, "lon": 28.972},
            {
                "type": "way",
                "id": 10,
                "nodes": [1, 2],
                "tags": {"highway": "pedestrian"},
            },
            {
                "type": "way",
                "id": 11,
                "nodes": [1, 2],
                "tags": {"highway": "motorway"},
            },
        ]
    }
    segments, _, _ = parse_overpass_payload(payload)
    assert len(segments) == 1
    assert segments[0]["highway_type"] == "pedestrian"


@pytest.mark.asyncio
async def test_fetch_overpass_falls_back_to_osm_v06():
    import httpx
    from app.ingestion.osm import fetch_overpass_data
    from app.schemas import BoundingBox

    bbox = BoundingBox(south=41.008, west=28.978, north=41.009, east=28.979)

    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_client.post = AsyncMock(side_effect=httpx.ReadTimeout("Overpass timeout"))

    v06_resp = MagicMock()
    v06_resp.raise_for_status = MagicMock()
    v06_resp.json.return_value = {
        "elements": [
            {"type": "node", "id": 1, "lat": 41.0081, "lon": 28.9781},
            {"type": "node", "id": 2, "lat": 41.0085, "lon": 28.9785},
            {"type": "way", "id": 55, "nodes": [1, 2], "tags": {"highway": "residential"}},
        ]
    }
    mock_client.get = AsyncMock(return_value=v06_resp)

    data = await fetch_overpass_data(bbox, client=mock_client)
    assert len(data["elements"]) == 3
    assert mock_client.post.await_count >= 1
    assert mock_client.get.await_count == 1
