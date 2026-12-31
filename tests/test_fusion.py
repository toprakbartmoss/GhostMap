"""Tests for Mapillary fusion, stable segments, stale-data replacement, cache rules and language.

SQL behaviour runs against a real PostGIS named by GHOSTMAP_TEST_DATABASE_URL, inside a
throwaway schema; those tests are skipped when it is unset or unreachable.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
import uuid

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api import main as api_main
from app.config import current_language, settings
from app.core.spatial import find_missing_h3_cells, get_h3_cells_for_radius, mark_cells_scanned
from app.ingestion.mapillary import fetch_mapillary_features
from app.ingestion.osm import build_overpass_query, fetch_overpass_data, parse_overpass_payload
from app.ingestion.persist import persist_scan
from app.ml.detector import CCTVDetector, CrowdDetector, GhostCVPipeline
from app.schemas import BoundingBox, CameraDetection, MapillaryImage
from app.workers import tasks

TOKEN = "MLY|123456|abcdef0123456789"
BBOX = BoundingBox(south=41.008, west=28.978, north=41.009, east=28.979)
INIT_SQL = Path(__file__).resolve().parent.parent / "docker" / "postgis" / "init.sql"


@pytest.fixture(autouse=True)
def env_dir(tmp_path, monkeypatch):
    """Throwaway .env: no token, default language."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MAPILLARY_TOKEN", raising=False)
    monkeypatch.delenv("UI_LANGUAGE", raising=False)
    monkeypatch.delenv("SCAN_CACHE_TTL_HOURS", raising=False)
    return tmp_path


def _mock_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# --- A1: Mapillary map features -------------------------------------------------


def _feature(fid, value, lon=28.9785, lat=41.0085):
    return {"id": fid, "object_value": value, "geometry": {"type": "Point", "coordinates": [lon, lat]}}


def test_mapillary_features_off_without_token():
    assert asyncio.run(fetch_mapillary_features(BBOX)) == ("off", [], [])


def test_mapillary_features_ok(monkeypatch):
    monkeypatch.setenv("MAPILLARY_TOKEN", TOKEN)

    def handler(request):
        assert request.url.path == "/map_features"
        assert request.headers["Authorization"] == f"OAuth {TOKEN}"
        assert request.url.params["object_values"] == "object--cctv-camera,object--street-light"
        assert request.url.params["limit"] == "5000"
        return httpx.Response(
            200,
            json={"data": [_feature("1", "object--cctv-camera"), _feature("2", "object--street-light")]},
        )

    async def run():
        async with _mock_client(handler) as client:
            return await fetch_mapillary_features(BBOX, client)

    status, cameras, lights = asyncio.run(run())
    assert status == "ok"
    assert [c["id"] for c in cameras] == ["1"]
    assert lights == [{"id": "2", "lat": 41.0085, "lon": 28.9785}]


def test_mapillary_features_failed_when_any_tile_fails_without_logging_token(monkeypatch, caplog):
    monkeypatch.setenv("MAPILLARY_TOKEN", TOKEN)
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 2:
            raise httpx.LocalProtocolError(f"Illegal header value b'OAuth {TOKEN}'")
        return httpx.Response(200, json={"data": [_feature("1", "object--cctv-camera")]})

    big = BoundingBox(south=41.0, west=28.9, north=41.1, east=29.0)

    async def run():
        async with _mock_client(handler) as client:
            return await fetch_mapillary_features(big, client)

    with caplog.at_level(logging.DEBUG):
        assert asyncio.run(run()) == ("failed", [], [])
    assert TOKEN not in caplog.text


# --- A2: no CV observations without a crowd model --------------------------------


def _image():
    return MapillaryImage(id="i1", thumb_1024_url="https://example.test/i.jpg", lat=41.0, lon=28.9)


def _run_cv(cctv_cameras):
    crowd = CrowdDetector()
    crowd._unavailable_reason = "not installed"
    cctv = CCTVDetector(model_path="missing.onnx")
    pipeline = GhostCVPipeline(crowd_detector=crowd, cctv_detector=cctv)
    pipeline.analyze_image_bytes = MagicMock(
        return_value=MagicMock(
            image_id="i1", lat=41.0, lon=28.9, cameras=cctv_cameras, person_count=0, vehicle_count=0
        )
    )
    session = AsyncMock()

    async def run():
        async with _mock_client(lambda request: httpx.Response(200, content=b"x")) as client:
            return await pipeline.process_and_persist_images(session, [_image()], client=client)

    return asyncio.run(run()), session


def test_cv_without_crowd_model_writes_no_observations():
    result, session = _run_cv([])
    assert result == (1, 0)
    session.execute.assert_not_called()


def test_cv_with_only_cctv_model_still_writes_cameras():
    result, session = _run_cv([CameraDetection(confidence=0.9)])
    assert result == (1, 1)
    statements = [str(call.args[0]) for call in session.execute.call_args_list]
    assert len(statements) == 1 and "INSERT INTO detected_cameras" in statements[0]


def _run_pipeline(monkeypatch, payload, mapillary=("off", [], [])):
    """Run run_scan_pipeline with every external step mocked; return (result, mocks)."""
    mocks = {
        "fetch_overpass_data": AsyncMock(return_value=payload),
        "fetch_mapillary_features": AsyncMock(return_value=mapillary),
        "fetch_mapillary_images_for_cells": AsyncMock(return_value=[]),
        "persist_scan": AsyncMock(return_value=MagicMock(segments_upserted=0)),
        "compute_and_store_scores_for_bbox": AsyncMock(return_value=0),
        "mark_cells_scanned": AsyncMock(return_value=1),
    }
    for name, mock in mocks.items():
        monkeypatch.setattr(tasks, name, mock)
    engine = MagicMock()
    engine.dispose = AsyncMock()
    monkeypatch.setattr(tasks, "create_worker_session_factory", lambda: (engine, MagicMock()))
    cells = get_h3_cells_for_radius(41.0082, 28.9784, 100.0)
    return asyncio.run(tasks.run_scan_pipeline(41.0082, 28.9784, 100.0, cells)), mocks


def test_pipeline_skips_imagery_without_a_real_detector(monkeypatch):
    monkeypatch.setenv("MAPILLARY_TOKEN", TOKEN)
    monkeypatch.setattr(tasks, "_get_cv_pipeline", lambda: MagicMock(is_available=False))
    result, mocks = _run_pipeline(monkeypatch, {"elements": []}, ("ok", [], []))
    mocks["fetch_mapillary_images_for_cells"].assert_not_called()
    assert result["mapillary_status"] == "ok" and result["osm_complete"] is True
    assert mocks["mark_cells_scanned"].call_args.kwargs["mapillary"] is True


def test_pipeline_does_not_cache_partial_osm(monkeypatch):
    result, mocks = _run_pipeline(monkeypatch, {"elements": [], "complete": False})
    mocks["mark_cells_scanned"].assert_not_called()
    assert result["osm_complete"] is False and result["cells_marked"] == 0


def test_pipeline_failed_mapillary_is_cached_without_the_flag(monkeypatch):
    monkeypatch.setattr(tasks, "_get_cv_pipeline", lambda: MagicMock(is_available=False))
    result, mocks = _run_pipeline(monkeypatch, {"elements": []}, ("failed", [], []))
    assert result["mapillary_status"] == "failed"
    assert mocks["mark_cells_scanned"].call_args.kwargs["mapillary"] is False


# --- A3: stable segments ----------------------------------------------------------

NODES = {
    n: {"type": "node", "id": n, "lat": 41.0080 + n * 0.0001, "lon": 28.9780 + n * 0.0001}
    for n in range(1, 8)
}


def _way(way_id, nodes, tagged=True):
    way = {"type": "way", "id": way_id, "nodes": nodes}
    if tagged:
        way["tags"] = {"highway": "residential"}
    return way


def test_overlapping_payloads_split_a_way_identically():
    main = _way(10, [1, 2, 3, 4])
    # Scan A has way 20 in its bbox; scan B only learns about it as an untagged connector
    scan_a = [*NODES.values(), main, _way(20, [2, 5]), _way(10, [1, 2, 3, 4], False), _way(20, [2, 5], False)]
    scan_b = [*NODES.values(), main, _way(10, [1, 2, 3, 4], False), _way(20, [2, 5], False)]

    seg_a = {s["way_id"]: s for s in parse_overpass_payload({"elements": scan_a})[0]}
    seg_b = {s["way_id"]: s for s in parse_overpass_payload({"elements": scan_b})[0]}

    assert sorted(seg_b) == [100000, 100001]  # split at node 2, connector itself not emitted
    assert {k: v for k, v in seg_a.items() if k // 10000 == 10} == seg_b
    # Listing a way twice (body and connector copy) must not split it at every node
    assert sorted(seg_a) == [100000, 100001, 200000]


def test_overpass_query_fetches_connectors_for_every_allowed_highway():
    query = build_overpass_query(BBOX)
    assert "way(bn.nodes)" in query and "living_street" in query


def test_overpass_error_remark_tries_the_next_endpoint():
    calls = []

    def handler(request):
        calls.append(request.url.host)
        if len(calls) == 1:
            return httpx.Response(200, json={"elements": [], "remark": "runtime error: Query timed out"})
        return httpx.Response(200, json={"elements": [NODES[1]]})

    async def run():
        async with _mock_client(handler) as client:
            return await fetch_overpass_data(BBOX, client)

    assert len(asyncio.run(run())["elements"]) == 1
    assert len(calls) == 2


def test_v06_fallback_reports_failed_tiles_and_drops_untagged_ways():
    tiles = []

    def handler(request):
        if request.method == "POST":
            return httpx.Response(504)
        tiles.append(request)
        if len(tiles) == 2:
            return httpx.Response(509)
        return httpx.Response(200, json={"elements": [NODES[1], _way(30, [1, 2], False)]})

    big = BoundingBox(south=41.0, west=28.9, north=41.02, east=28.92)

    async def run():
        async with _mock_client(handler) as client:
            return await fetch_overpass_data(big, client)

    data = asyncio.run(run())
    assert data["complete"] is False
    assert [el["type"] for el in data["elements"]] == ["node"]


# --- A6: language -------------------------------------------------------------------

LOCAL = {"Host": "127.0.0.1:8000"}


def test_language_defaults_persists_and_translates(api_client, env_dir):
    assert api_client.get("/settings").json()["language"] == "en"
    (env_dir / ".env").write_text("UI_LANGUAGE=de\n", encoding="utf-8")
    assert current_language() == "en"

    resp = api_client.put("/settings/language", json={"language": "tr"}, headers=LOCAL)
    assert resp.status_code == 200
    assert resp.json() == {"mapillary_enabled": False, "mapillary_token_hint": None, "language": "tr"}
    assert (env_dir / ".env").read_text(encoding="utf-8") == "UI_LANGUAGE=tr\n"
    resp = api_client.put("/settings/mapillary", json={"token": ""}, headers=LOCAL)
    assert resp.json()["message"] == "Mapillary jetonu kaldırıldı."


def test_put_language_rejects_unknown_value_and_foreign_origin(api_client, env_dir):
    assert api_client.put("/settings/language", json={"language": "de"}, headers=LOCAL).status_code == 422
    resp = api_client.put(
        "/settings/language", json={"language": "tr"}, headers={**LOCAL, "Origin": "https://evil.example"}
    )
    assert resp.status_code == 403
    assert not (env_dir / ".env").exists()


def test_geocode_sends_accept_language(api_client, env_dir, monkeypatch):
    (env_dir / ".env").write_text("UI_LANGUAGE=tr\n", encoding="utf-8")
    client = MagicMock()
    client.get = AsyncMock(return_value=MagicMock(json=MagicMock(return_value=[])))
    monkeypatch.setattr(api_main, "_get_tile_client", lambda: client)
    assert api_client.get("/geocode?q=Ankara").status_code == 200
    assert client.get.call_args.kwargs["params"]["accept-language"] == "tr"


# --- A4 / A5 / GET /cache against real PostGIS --------------------------------------

CENTER = (41.0082, 28.9784)


@pytest.fixture
def db():
    """Return run(coroutine_function(session)) bound to a fresh schema built from init.sql."""
    url = os.environ.get("GHOSTMAP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("GHOSTMAP_TEST_DATABASE_URL is not set")
    schema = f"gm_test_{uuid.uuid4().hex[:8]}"
    engine = create_async_engine(
        url, poolclass=NullPool, connect_args={"server_settings": {"search_path": f"{schema},public"}}
    )
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)

    async def setup():
        async with engine.begin() as conn:
            raw = (await conn.get_raw_connection()).driver_connection
            await raw.execute(f"CREATE SCHEMA {schema}")
            # Pre-0.2 table, so init.sql also exercises the upgrade path (and runs twice)
            await raw.execute(
                "CREATE TABLE scanned_cells (h3_index VARCHAR(20) PRIMARY KEY, "
                "resolution SMALLINT NOT NULL DEFAULT 10, last_scanned_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
            )
            script = INIT_SQL.read_text(encoding="utf-8")
            await raw.execute(script)
            await raw.execute(script)

    async def teardown():
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))

    try:
        asyncio.run(setup())
    except (OSError, asyncio.TimeoutError) as exc:
        pytest.skip(f"test database unreachable: {exc}")

    def run(fn):
        async def _go():
            async with factory() as session:
                return await fn(session)

        return asyncio.run(_go())

    run.factory = factory
    yield run
    asyncio.run(teardown())


def _cells():
    return get_h3_cells_for_radius(*CENTER, 100.0)


def _street(way_id, lat, lon, lit=None, first_node=None):
    first = first_node or way_id * 10
    tags = {"highway": "residential", **({"lit": lit} if lit else {})}
    return [
        {"type": "node", "id": first, "lat": lat, "lon": lon},
        {"type": "node", "id": first + 1, "lat": lat, "lon": lon + 0.0002},
        {"type": "way", "id": way_id, "nodes": [first, first + 1], "tags": tags},
    ]


def _node(node_id, lat, lon, tags):
    return {"type": "node", "id": node_id, "lat": lat, "lon": lon, "tags": tags}


def _column(db, sql):
    async def query(session):
        return (await session.execute(text(sql))).scalars().all()

    return db(query)


def test_rescan_replaces_stale_rows_and_partial_payload_does_not(db):
    lat, lon = CENTER
    cafe = {"amenity": "cafe"}
    cam = {"man_made": "surveillance"}
    first = {
        "elements": [
            *_street(1, lat, lon),
            *_street(2, lat + 0.0003, lon),
            *_street(3, lat + 0.05, lon),  # far outside the rescanned cells
            _node(100, lat, lon, cafe),
            _node(101, lat, lon + 0.0001, cam),
        ]
    }
    db(lambda s: persist_scan(s, first, _cells()))

    async def add_cv(session):
        await session.execute(
            text(
                "INSERT INTO cv_observations (image_id, geom) VALUES ('old', ST_SetSRID(ST_MakePoint(:x, :y), 4326))"
            ),
            {"x": lon, "y": lat},
        )
        await session.execute(
            text(
                "INSERT INTO detected_cameras VALUES ('mapillary:old:0', 'mapillary_cv', 'cctv', 0.9, "
                "ST_SetSRID(ST_MakePoint(:x, :y), 4326))"
            ),
            {"x": lon, "y": lat},
        )
        await session.commit()

    db(add_cv)
    second = {"elements": _street(1, lat, lon)}

    db(lambda s: persist_scan(s, {**second, "complete": False}, _cells()))
    assert _column(db, "SELECT way_id FROM street_segments ORDER BY 1") == [10000, 20000, 30000]
    assert len(_column(db, "SELECT id FROM detected_cameras")) == 2

    db(lambda s: persist_scan(s, second, _cells()))
    assert _column(db, "SELECT way_id FROM street_segments ORDER BY 1") == [10000, 30000]
    for table in ("pois", "detected_cameras", "cv_observations"):
        assert _column(db, f"SELECT 1 FROM {table}") == [], table


def test_rescan_drops_old_segments_of_a_resplit_way_outside_the_area(db):
    lat, lon = CENTER

    async def old_piece(session):
        await session.execute(
            text(
                "INSERT INTO street_segments (way_id, highway_type, geom) VALUES "
                "(10007, 'residential', ST_GeomFromText('LINESTRING(28.9 41.2, 28.91 41.2)', 4326))"
            )
        )
        await session.commit()

    db(old_piece)
    db(lambda s: persist_scan(s, {"elements": _street(1, lat, lon)}, _cells()))
    assert _column(db, "SELECT way_id FROM street_segments") == [10000]


def test_mapillary_cameras_lights_and_lit(db):
    lat, lon = CENTER
    payload = {
        "elements": [
            *_street(1, lat, lon),
            *_street(2, lat + 0.00005, lon, lit="no"),
            _node(101, lat, lon, {"man_made": "surveillance"}),
        ]
    }
    cameras = [
        {"id": "dup", "lat": lat + 0.00003, "lon": lon},  # ~3 m from the OSM camera
        {"id": "new", "lat": lat + 0.0004, "lon": lon},
    ]
    lights = [{"id": "l1", "lat": lat, "lon": lon + 0.0001}]

    res = db(lambda s: persist_scan(s, payload, _cells(), "ok", cameras, lights))
    assert (res.mapillary_cameras, res.street_lights, res.cameras_upserted) == (1, 1, 1)
    assert _column(db, "SELECT id FROM detected_cameras ORDER BY 1") == ["mapillary_feature:new", "osm:node:101"]
    assert _column(db, "SELECT lit FROM street_segments ORDER BY way_id") == ["yes", "no"]

    # "failed" keeps what Mapillary reported earlier and still lights the reset streets
    db(lambda s: persist_scan(s, payload, _cells(), "failed"))
    assert len(_column(db, "SELECT 1 FROM detected_cameras")) == 2
    assert _column(db, "SELECT lit FROM street_segments ORDER BY way_id") == ["yes", "no"]

    # "ok" without the features removes them; "off" removes everything Mapillary
    db(lambda s: persist_scan(s, payload, _cells(), "ok", cameras, []))
    assert _column(db, "SELECT 1 FROM street_lights") == []
    db(lambda s: persist_scan(s, payload, _cells(), "off"))
    assert _column(db, "SELECT id FROM detected_cameras") == ["osm:node:101"]


def _age_cells(db, hours):
    async def age(session):
        await session.execute(
            text("UPDATE scanned_cells SET last_scanned_at = :ts"),
            {"ts": datetime.now(timezone.utc) - timedelta(hours=hours)},
        )
        await session.commit()

    db(age)


def _missing(db):
    return db(lambda s: find_missing_h3_cells(s, *CENTER, 100.0))[2]


def test_cache_ttl_is_24_hours_and_a_new_token_invalidates(db, monkeypatch):
    assert type(settings).model_fields["scan_cache_ttl_hours"].default == 24
    monkeypatch.setattr(settings, "scan_cache_ttl_hours", 24)
    db(lambda s: mark_cells_scanned(s, _cells()))

    _age_cells(db, 23)
    assert _missing(db) == []
    _age_cells(db, 25)
    assert _missing(db) == _cells()

    db(lambda s: mark_cells_scanned(s, _cells()))
    monkeypatch.setenv("MAPILLARY_TOKEN", TOKEN)
    assert _missing(db) == _cells()
    db(lambda s: mark_cells_scanned(s, _cells(), mapillary=True))
    assert _missing(db) == []


def test_get_cache_reports_oldest_scan_and_expiry(db, api_client, monkeypatch):
    monkeypatch.setattr(settings, "scan_cache_ttl_hours", 24)

    async def _override():
        async with db.factory() as session:
            yield session

    api_main.app.dependency_overrides[api_main.get_db] = _override
    url = f"/cache?lat={CENTER[0]}&lon={CENTER[1]}&radius=100"

    empty = api_client.get(url).json()
    assert empty == {
        "total_cells": len(_cells()), "valid_cells": 0, "scanned_at": None, "expires_at": None, "ttl_hours": 24
    }

    db(lambda s: mark_cells_scanned(s, _cells()[:2]))
    _age_cells(db, 5)
    db(lambda s: mark_cells_scanned(s, _cells()[2:3]))
    body = api_client.get(url).json()
    assert body["valid_cells"] == 3
    scanned = datetime.fromisoformat(body["scanned_at"])
    assert timedelta(hours=4.9) < datetime.now(timezone.utc) - scanned < timedelta(hours=5.1)
    assert datetime.fromisoformat(body["expires_at"]) - scanned == timedelta(hours=24)
