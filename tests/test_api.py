"""API endpoint tests using FastAPI TestClient and mocked dependencies."""

from unittest.mock import AsyncMock, MagicMock

import h3
import pytest

from app.api import main as api_main
from app.core import routing as routing_module
from app.core.routing import RouteNotFoundError
from app.core.spatial import get_h3_cells_for_radius
from app.schemas import GeoJSONFeature, GeoJSONFeatureCollection


def test_health_endpoint(api_client):
    resp = api_client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert isinstance(body["mapillary_enabled"], bool)
    assert isinstance(body["cctv_model_loaded"], bool)


def test_post_scan_cached_returns_immediately_without_celery(api_client, monkeypatch):
    cells = get_h3_cells_for_radius(41.0082, 28.9784, 200.0, resolution=10)
    monkeypatch.setattr(
        api_main,
        "find_missing_h3_cells",
        AsyncMock(return_value=(cells, cells, [])),
    )
    delay_mock = MagicMock()
    monkeypatch.setattr(api_main.scan_area_task, "apply_async", delay_mock)

    resp = api_client.post("/scan", json={"lat": 41.0082, "lon": 28.9784, "radius": 200.0})
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "cached"
    assert data["job_id"] is None
    assert data["missing_cells"] == 0
    assert data["cached_cells"] == len(cells)
    delay_mock.assert_not_called()


def test_post_scan_missing_cells_enqueues_celery(api_client, monkeypatch):
    cells = get_h3_cells_for_radius(41.0082, 28.9784, 200.0, resolution=10)
    cached = cells[:1]
    missing = cells[1:]
    monkeypatch.setattr(
        api_main,
        "find_missing_h3_cells",
        AsyncMock(return_value=(cells, cached, missing)),
    )
    claim_mock = MagicMock(return_value=(missing, None))
    register_mock = MagicMock()
    delay_mock = MagicMock()
    monkeypatch.setattr(api_main, "claim_cells", claim_mock)
    monkeypatch.setattr(api_main, "register_job", register_mock)
    monkeypatch.setattr(api_main.scan_area_task, "apply_async", delay_mock)

    resp = api_client.post("/scan", json={"lat": 41.0082, "lon": 28.9784, "radius": 200.0})
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "queued"
    job_id = data["job_id"]
    assert job_id
    assert data["missing_cells"] == len(missing)
    assert data["cached_cells"] == 1
    claim_mock.assert_called_once_with(missing, job_id)
    register_mock.assert_called_once_with(job_id)
    delay_mock.assert_called_once_with(args=[41.0082, 28.9784, 200.0, missing], task_id=job_id)


def test_post_scan_all_cells_in_flight_returns_in_progress(api_client, monkeypatch):
    cells = get_h3_cells_for_radius(41.0082, 28.9784, 200.0, resolution=10)
    monkeypatch.setattr(
        api_main,
        "find_missing_h3_cells",
        AsyncMock(return_value=(cells, cells[:1], cells[1:])),
    )
    monkeypatch.setattr(api_main, "claim_cells", MagicMock(return_value=([], "existing-job-7")))
    register_mock = MagicMock()
    delay_mock = MagicMock()
    monkeypatch.setattr(api_main, "register_job", register_mock)
    monkeypatch.setattr(api_main.scan_area_task, "apply_async", delay_mock)

    resp = api_client.post("/scan", json={"lat": 41.0082, "lon": 28.9784, "radius": 200.0})
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "in_progress"
    assert data["job_id"] == "existing-job-7"
    delay_mock.assert_not_called()
    register_mock.assert_not_called()


def test_post_scan_enqueue_failure_releases_claims(api_client, monkeypatch):
    cells = get_h3_cells_for_radius(41.0082, 28.9784, 200.0, resolution=10)
    missing = cells[1:]
    monkeypatch.setattr(
        api_main,
        "find_missing_h3_cells",
        AsyncMock(return_value=(cells, cells[:1], missing)),
    )
    monkeypatch.setattr(api_main, "claim_cells", MagicMock(return_value=(missing, None)))
    monkeypatch.setattr(api_main, "register_job", MagicMock())
    release_mock = MagicMock()
    monkeypatch.setattr(api_main, "release_cells", release_mock)
    monkeypatch.setattr(api_main.scan_area_task, "apply_async", MagicMock(side_effect=RuntimeError("broker down")))

    with pytest.raises(RuntimeError, match="broker down"):
        api_client.post("/scan", json={"lat": 41.0082, "lon": 28.9784, "radius": 200.0})
    release_mock.assert_called_once_with(missing)


def test_post_scan_validation_error(api_client):
    resp = api_client.post("/scan", json={"lat": 120.0, "lon": 28.9784, "radius": 10.0})
    assert resp.status_code == 422


@pytest.mark.parametrize(
    ("state", "info", "result", "expected_stage"),
    [
        ("PENDING", None, None, "pending"),
        ("PROGRESS", {"stage": "ingesting_osm", "missing_cells": 5}, None, "ingesting_osm"),
        ("SUCCESS", None, {"segments_scored": 42}, "completed"),
        ("FAILURE", RuntimeError("Overpass timeout"), None, "failed"),
    ],
)
def test_get_status_states(api_client, monkeypatch, state, info, result, expected_stage):
    fake_res = MagicMock()
    fake_res.state = state
    fake_res.info = info
    fake_res.result = result
    monkeypatch.setattr(api_main, "AsyncResult", MagicMock(return_value=fake_res))
    monkeypatch.setattr(api_main, "job_exists", MagicMock(return_value=True))

    resp = api_client.get("/status/job-123")
    assert resp.status_code == 200
    body = resp.json()
    assert body["job_id"] == "job-123"
    assert body["state"] == state
    assert body["stage"] == expected_stage


def test_get_status_unknown_job_returns_404(api_client, monkeypatch):
    fake_res = MagicMock()
    fake_res.state = "PENDING"
    fake_res.info = None
    fake_res.result = None
    monkeypatch.setattr(api_main, "AsyncResult", MagicMock(return_value=fake_res))
    monkeypatch.setattr(api_main, "job_exists", MagicMock(return_value=False))

    resp = api_client.get("/status/not-a-job")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Unknown job_id"


def test_get_map_returns_geojson_feature_collection(api_client, monkeypatch):
    mock_fc = GeoJSONFeatureCollection(
        features=[
            GeoJSONFeature(
                id=10000,
                geometry={"type": "LineString", "coordinates": [[28.97, 41.00], [28.98, 41.01]]},
                properties={
                    "way_id": 10000,
                    "highway_type": "residential",
                    "lit": "no",
                    "surveillance_score": 0.1,
                    "activity_score": 0.2,
                    "ghost_score": 0.86,
                    "confidence_level": 0.55,
                },
            )
        ],
        metadata={"lat": 41.0082, "lon": 28.9784, "radius": 300.0, "hour": 23, "segment_count": 1},
    )
    query_mock = AsyncMock(return_value=mock_fc)
    monkeypatch.setattr(api_main, "query_scored_segments_geojson", query_mock)

    resp = api_client.get("/map?lat=41.0082&lon=28.9784&radius=300&hour=23")
    assert resp.status_code == 200
    body = resp.json()
    assert body["type"] == "FeatureCollection"
    assert len(body["features"]) == 1
    assert body["features"][0]["properties"]["ghost_score"] == 0.86
    assert body["metadata"]["hour"] == 23
    assert h3.is_valid_cell(h3.latlng_to_cell(41.0082, 28.9784, 10))


def test_get_route_success_and_404(api_client, monkeypatch):
    mock_route = GeoJSONFeatureCollection(
        features=[
            GeoJSONFeature(
                id=20001,
                geometry={"type": "LineString", "coordinates": [[28.976, 41.007], [28.981, 41.010]]},
                properties={"seq": 1, "way_id": 20001, "length_m": 120.5, "ghost_score": 0.82},
            )
        ],
        metadata={"privacy_weight": 5.0, "total_distance_m": 120.5, "avg_ghost_score": 0.82},
    )
    monkeypatch.setattr(api_main, "compute_ghost_route", AsyncMock(return_value=mock_route))

    resp = api_client.get(
        "/route?start_lat=41.007&start_lon=28.976&end_lat=41.010&end_lon=28.981&privacy_weight=5.0"
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["type"] == "FeatureCollection"
    assert body["metadata"]["privacy_weight"] == 5.0
    assert body["metadata"]["total_distance_m"] == 120.5

    # 404 when pgRouting finds no path
    monkeypatch.setattr(
        api_main,
        "compute_ghost_route",
        AsyncMock(side_effect=RouteNotFoundError("No valid path found")),
    )
    resp_404 = api_client.get(
        "/route?start_lat=41.007&start_lon=28.976&end_lat=41.010&end_lon=28.981"
    )
    assert resp_404.status_code == 404


def test_get_route_snap_too_far_returns_404(api_client, monkeypatch):
    # Real compute_ghost_route runs; only the DB snap lookup is mocked (start is 1.5 km from a street).
    snaps = iter([(101, 1500.0), (202, 12.0)])
    monkeypatch.setattr(
        routing_module, "_find_nearest_vertex", AsyncMock(side_effect=lambda *a, **k: next(snaps))
    )

    resp = api_client.get(
        "/route?start_lat=41.007&start_lon=28.976&end_lat=41.010&end_lon=28.981"
    )
    assert resp.status_code == 404
    assert "nearest scanned street" in resp.json()["detail"]


def test_desktop_ui_root_serves_html(api_client):
    resp = api_client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers.get("content-type", "")
    assert "GhostMap" in resp.text
    assert "/static/vendor/leaflet/leaflet.js" in resp.text


def test_get_overlays_returns_cameras_and_pois(api_client, monkeypatch):
    mock_overlays = GeoJSONFeatureCollection(
        features=[
            GeoJSONFeature(
                id="osm:node:1",
                geometry={"type": "Point", "coordinates": [28.9784, 41.0082]},
                properties={
                    "feature_type": "camera",
                    "id": "osm:node:1",
                    "source": "osm",
                    "camera_type": "dome",
                    "confidence": 0.95,
                },
            ),
            GeoJSONFeature(
                id=501,
                geometry={"type": "Point", "coordinates": [28.9789, 41.0085]},
                properties={
                    "feature_type": "poi",
                    "osm_id": 501,
                    "category": "cafe",
                    "weight": 0.8,
                },
            ),
        ],
        metadata={"lat": 41.0082, "lon": 28.9784, "radius": 300.0, "camera_count": 1, "poi_count": 1},
    )
    monkeypatch.setattr(api_main, "query_overlays_geojson", AsyncMock(return_value=mock_overlays))

    resp = api_client.get("/overlays?lat=41.0082&lon=28.9784&radius=300")
    assert resp.status_code == 200
    body = resp.json()
    assert body["type"] == "FeatureCollection"
    assert body["metadata"]["camera_count"] == 1
    assert body["metadata"]["poi_count"] == 1
    types = {f["properties"]["feature_type"] for f in body["features"]}
    assert types == {"camera", "poi"}


def test_tile_proxy_invalid_style_and_cached_dark_tile(api_client, tmp_path, monkeypatch):
    bad_resp = api_client.get("/tiles/invalid/1/1/1.png")
    assert bad_resp.status_code == 404

    monkeypatch.setattr(api_main, "TILE_CACHE_DIR", tmp_path)
    fake_png = b"\x89PNG\r\n\x1a\nfake-tile-bytes"

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = fake_png

    mock_client = MagicMock()
    mock_client.get = AsyncMock(return_value=mock_resp)
    monkeypatch.setattr(api_main, "_get_tile_client", MagicMock(return_value=mock_client))

    resp = api_client.get("/tiles/dark/16/38042/24565.png")
    assert resp.status_code == 200
    assert resp.headers.get("content-type") == "image/png"
    assert resp.content == fake_png
    assert (tmp_path / "osm" / "16" / "38042" / "24565.png").read_bytes() == fake_png

    # Second hit (even with osm style) should serve from shared disk cache without calling upstream
    mock_client.get.reset_mock()
    resp_cached = api_client.get("/tiles/osm/16/38042/24565.png")
    assert resp_cached.status_code == 200
    assert resp_cached.content == fake_png
    mock_client.get.assert_not_called()


def test_geocode_endpoint(api_client, monkeypatch):
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = [
        {"display_name": "Ankara, Türkiye", "lat": "39.92077", "lon": "32.85411"}
    ]
    mock_client = MagicMock()
    mock_client.get = AsyncMock(return_value=mock_resp)
    monkeypatch.setattr(api_main, "_get_tile_client", MagicMock(return_value=mock_client))

    resp = api_client.get("/geocode?q=Ankara")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["display_name"] == "Ankara, Türkiye"
    assert data[0]["lat"] == pytest.approx(39.92077)
    assert data[0]["lon"] == pytest.approx(32.85411)
