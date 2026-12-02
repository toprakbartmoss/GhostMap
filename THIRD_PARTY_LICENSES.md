# Third-Party Licenses and Data Attributions

GhostMap is licensed under the **MIT License** ([LICENSE](LICENSE)). This document lists all bundled third-party assets, Python dependencies, optional Computer Vision packages, desktop/container runtimes, and external geospatial data/tile providers used by the project.

---

## 1. Bundled Third-Party Code (Included in Repository)

| Component | Path | Version | License | Notice |
|---|---|---|---|---|
| **Leaflet** | `app/static/vendor/leaflet/` | 1.7.1 | **BSD-2-Clause** | Copyright (c) 2010–2023 Volodymyr Agafonkin; Copyright (c) 2010–2011 CloudMade. See [app/static/vendor/leaflet/LICENSE](app/static/vendor/leaflet/LICENSE). |

---

## 2. Core Python Dependencies (`requirements.txt`)

| Package | License | Purpose |
|---|---|---|
| `fastapi` | MIT | Async REST API framework |
| `uvicorn` | BSD-3-Clause | ASGI HTTP server |
| `pydantic`, `pydantic-settings` | MIT | Schema validation and `.env` configuration |
| `httpx` | BSD-3-Clause | Async IPv4 HTTP client for OSM, Mapillary, and tiles |
| `sqlalchemy` | MIT | Async ORM and database engine |
| `asyncpg` | Apache-2.0 | Async PostgreSQL driver |
| `geoalchemy2` | MIT | PostGIS geometry integration for SQLAlchemy |
| `shapely` | BSD-3-Clause | Geometric utility dependency |
| `h3` | Apache-2.0 | Uber H3 hexagonal hierarchical spatial index (Res 10) |
| `celery` | BSD-3-Clause | Distributed background scan task queue |
| `redis` (`redis-py`) | MIT | Python Redis client |
| `numpy` | BSD-3-Clause | In-memory image tensor and array operations |
| `pillow` | MIT-CMU | Image decoding/resizing fallback |
| `pyyaml` | MIT | YAML parsing for configuration/tests |
| `pytest` | MIT | Test runner |
| `pytest-asyncio` | Apache-2.0 | Async test plugin |

---

## 3. Optional Computer Vision Dependencies

| Package | License | Notes |
|---|---|---|
| `opencv-python-headless` | Apache-2.0 | Optional fast in-memory `imdecode` / resize |
| `onnxruntime` | MIT | Optional ONNX inference for `models/cctv_detector.onnx` |
| `ultralytics` (`yolo11n`) | **GNU AGPL-3.0** (or Ultralytics Enterprise) | **Optional & not bundled.** If you install and deploy GhostMap with `ultralytics` enabled in production/networked services, your deployment is subject to `ultralytics`'s AGPL-3.0 obligations unless you hold a commercial license from Ultralytics or disable/replace Stage-1 YOLO detection. |

---

## 4. Desktop Shell & Container Infrastructure (External Runtime)

| Component | License | Role |
|---|---|---|
| `PyGObject` (`gi`) / `GTK 3` / `WebKit2GTK 4.1` | LGPL-2.1+ / BSD | Native Linux desktop window shell (`app/desktop/main.py`) |
| `PostgreSQL 16` | PostgreSQL License | Relational database server |
| `PostGIS 3.4` | GPL-2.0+ | Spatial types, GIST indexes, `ST_DWithin` |
| `pgRouting 3.8` | GPL-2.0+ | `pgr_dijkstra` shortest/privacy path routing |
| `Redis 7` (`redis:7-alpine`) | BSD-3-Clause / RSALv2 / SSPLv1 (per Redis 7.x release) | Celery broker & result backend |

---

## 5. Geospatial Data & Basemap Tile Attributions

When running GhostMap or redistributing screenshots, maps, or derived datasets, preserve the following required data attributions:

- **OpenStreetMap (Overpass API & OSM API v0.6):**
  - Data licensed under the **Open Data Commons Open Database License (ODbL 1.0)**.
  - Required attribution: `© OpenStreetMap contributors`
- **CARTO Basemaps (Dark Matter Tiles):**
  - Tiles licensed under **CC BY 3.0** (subject to CARTO Terms of Service).
  - Required attribution: `© OpenStreetMap contributors, © CARTO`
- **Mapillary (Optional Street-Level Imagery):**
  - Imagery licensed under **CC BY-SA 4.0** (subject to Mapillary Terms of Service and API usage limits).
