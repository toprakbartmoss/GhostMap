# GhostMap — Multi-Parameter Spatial Activity & Surveillance Blind-Spot Engine

GhostMap analyzes street networks, Points of Interest (POIs), and optional street-level imagery inside any geographic `(lat, lon, radius)` query to compute per-segment:

- **`activity_score`** `[0, 1]` — Pedestrian/traffic activity proxy from road class, lighting (`lit`), nearby POIs (40 m `ST_DWithin`), and CV crowd detections.
- **`surveillance_score`** `[0, 1]` — Camera density (30 m `ST_DWithin` over OSM `man_made=surveillance` + Mapillary detections), street lighting, and high-security POI proxies.
- **`ghost_score`** `[0, 1]` — `1.0 - (0.6 * surveillance_score + 0.4 * activity_score)`. Higher means lower surveillance and lower activity ("blind spot").

## Architecture & H3 Spatial Caching

1. **Uber H3 Resolution 10 Grid (`app/core/spatial.py`)**: Incoming `(lat, lon, radius)` queries are mapped to H3 Resolution 10 hexagons and checked against PostGIS `scanned_cells`.
2. **Cache-First Execution**: H3 cells scanned within the last 24 hours are served straight from PostGIS. Only missing or expired cells trigger Overpass API + Mapillary + CV inference, and the fresh result replaces the stored one.
3. **Graceful Degradation**:
   - If `MAPILLARY_TOKEN` is unset, GhostMap scores using OSM data alone. With a token, Mapillary cameras and street lights are added on top of OSM. The token can be set in the desktop app's **Settings** tab or in `.env`.
   - If `models/cctv_detector.onnx` is absent, `StubCCTVDetector` returns zero CV camera detections without crashing.
   - All CV inference runs strictly in-memory (`BytesIO` + NumPy/OpenCV) with FP16/ONNX support tailored for 4 GB VRAM GPUs (e.g., RTX 3050).
4. **Ghost Routing (`app/core/routing.py`)**: Uses `pgRouting` (`pgr_dijkstra`) with edge cost `ST_Length(geom) * (1.0 + privacy_weight * POWER(1.0 - ghost_score, 2))` over topologically split `street_segments`.

## Project Structure

```text
GhostMap/
├── app/
│   ├── api/main.py            # FastAPI endpoints (/, /health, /scan, /status, /map, /overlays, /route, /tiles)
│   ├── desktop/main.py        # Native GTK3 + WebKit2 desktop window
│   ├── static/                # Tactical Leaflet map UI & local vendor assets
│   ├── core/
│   │   ├── spatial.py         # H3 Resolution 10 indexing & PostGIS cache lookup
│   │   ├── scoring.py         # PostGIS ST_DWithin scoring & hourly POI curves
│   │   └── routing.py         # pgRouting pgr_dijkstra ghost pathfinder
│   ├── db/
│   │   ├── models.py          # SQLAlchemy 2.0 + GeoAlchemy2 ORM models
│   │   └── session.py         # Async FastAPI & NullPool Celery session factories
│   ├── ingestion/
│   │   ├── osm.py             # Async Overpass API client & topological way splitter
│   │   ├── mapillary.py       # Async Mapillary Graph API client
│   │   └── persist.py         # One-transaction write that replaces stale rows
│   ├── ml/detector.py         # In-memory ROI + YOLO11n + ONNX/stub CCTV pipeline
│   ├── workers/
│   │   ├── celery_app.py      # Celery Redis configuration
│   │   └── tasks.py           # Background scan_area_task
│   ├── config.py              # Pydantic Settings (.env)
│   └── schemas.py             # Shared Pydantic v2 schemas
├── docker/postgis/
│   ├── Dockerfile             # postgis/postgis:16-3.4 + postgresql-16-pgrouting
│   └── init.sql               # PostGIS + pgRouting schema & GIST spatial indexes
├── models/                    # Optional ONNX weights (cctv_detector.onnx, yolo11n.onnx)
├── tests/
│   ├── test_spatial.py
│   └── test_api.py
├── docker-compose.yml
├── requirements.txt
└── .env.example
```

## Detailed Codebase Documentation

Tüm kaynak kodlarını, veritabanı şemasını, matematiksel skorlama/rota formüllerini, CV boru hattını ve masaüstü arayüzünü açıklayan kapsamlı Türkçe teknik dokümantasyon için bkz:
- [docs/CODEBASE_DOCUMENTATION.md](docs/CODEBASE_DOCUMENTATION.md)

## İndirme / Download

Hazır paketler: <https://github.com/toprakbartmoss/GhostMap/releases>

- **Ubuntu 26.04:** `ghostmap_<sürüm>_amd64.deb` &rarr; `sudo apt install ./ghostmap_<sürüm>_amd64.deb`
- **Windows 10/11 (x64):** `GhostMap-Setup-<sürüm>.exe` (imzasız; SmartScreen: *Daha fazla bilgi &rarr; Yine de çalıştır*)

## Quick Start

### Option A: Native Linux Desktop App (Recommended)

Right-click `run_ghostmap.sh` → **Program olarak çalıştır** (or run from terminal):

```bash
./run_ghostmap.sh
```

This automatically prepares `.env`, starts PostGIS (with pgRouting) + Redis, launches the Celery worker + FastAPI server, and opens the native GTK3/WebKit2 GhostMap desktop window.

### Option B: Manual Setup

#### 1. Environment & Dependencies

```bash
cp .env.example .env
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Start PostGIS (with pgRouting) and Redis

```bash
docker compose up -d
```

### 3. Start Celery Worker & FastAPI Server

```bash
# Terminal 1: Celery worker
python -m celery -A app.workers.celery_app worker --loglevel=info

# Terminal 2: FastAPI server
python -m uvicorn app.api.main:app --host 0.0.0.0 --port 8000 --reload
```

## API Usage Examples

```bash
# Health check
curl http://localhost:8000/health

# Trigger spatial scan (returns "cached" or "queued" with job_id)
curl -X POST http://localhost:8000/scan \
  -H "Content-Type: application/json" \
  -d '{"lat": 41.0082, "lon": 28.9784, "radius": 400}'

# Poll Celery job status
curl http://localhost:8000/status/<job_id>

# Fetch scored street segments as GeoJSON (optional hour=0..23)
curl "http://localhost:8000/map?lat=41.0082&lon=28.9784&radius=400&hour=22"

# Compute lowest-surveillance Ghost Route
curl "http://localhost:8000/route?start_lat=41.0070&start_lon=28.9760&end_lat=41.0100&end_lon=28.9810&privacy_weight=5.0"
```

## Masaüstü paketi (.deb)

Ubuntu 26.04 için kurulabilir masaüstü paketi (logo, uygulama menüsü girdisi ve yerleşik PostgreSQL/Redis yönetimi dahil):

```bash
packaging/build_deb.sh                              # dist/ghostmap_0.2.0_amd64.deb üretir
sudo apt install ./dist/ghostmap_0.2.0_amd64.deb    # bağımlılıklarla birlikte kurar
```

Kurulumdan sonra uygulama menüsünden **GhostMap**'i açın (veya `ghostmap` komutu). PostgreSQL ve Redis kullanıcıya özel olarak ve yalnızca `127.0.0.1` üzerinde çalıştırılır; uygulama kapanınca durdurulur.

| Ne | Nerede |
| --- | --- |
| Veri (pgdata, redis, modeller, `secrets.json`) | `~/.local/share/ghostmap/` |
| Ayarlar (`MAPILLARY_TOKEN` vb.) | `~/.config/ghostmap/.env` |
| Günlükler | `~/.local/state/ghostmap/logs/` |
| Harita karo önbelleği | `~/.cache/ghostmap/tiles/` |

Mapillary jetonunu uygulamadaki **Settings / Ayarlar** sekmesinden girebilirsiniz (isteğe bağlı; `.env` dosyası da çalışmaya devam eder). Bilgisayarlı görü kütüphaneleri (opencv, onnxruntime, ultralytics) pakete **dahil değildir**; uygulama bunlar olmadan yedek (stub) CV hattıyla çalışır.

### Windows kurucusu (.exe)

GitHub Actions (`.github/workflows/release.yml`) Windows kurucusunu üretir ve test eder; `v*` etiketi itildiğinde `.deb` ile birlikte **taslak** (draft) bir GitHub Release oluşturulur. Yerelde (Windows, Python 3.14, Inno Setup 6):

```powershell
powershell -File packaging\windows\build_windows.ps1   # dist\GhostMap-Setup-<sürüm>.exe
```

`fetch_deps.py`, `packaging/windows/deps.json` içinde sabitlenmiş (SHA-256 ile doğrulanan) PostgreSQL, PostGIS/pgRouting ve Redis ikililerini indirip `build/windows/runtime/` altına açar; PyInstaller `GhostMap.exe` dosyasını üretir. Veri `%LOCALAPPDATA%\GhostMap\`, ayarlar `%APPDATA%\GhostMap\.env` altındadır; kaldırma işlemi kullanıcı verisini silmez.

## Running Tests

```bash
pytest -v
```

## License & Attribution

- **Project License:** [MIT License](LICENSE)
- **Third-Party Licenses & Notices:** [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) (covers bundled [Leaflet](app/static/vendor/leaflet/LICENSE) under BSD-2-Clause, Python/desktop/Docker dependencies, and the optional `ultralytics` AGPL-3.0 notice).
- **Map Data & Tiles:** `© OpenStreetMap contributors` (ODbL 1.0), `© CARTO` (CC BY 3.0), and optional Mapillary imagery (CC BY-SA 4.0).
- **AI Development Notice:** The majority of this project's source code, architecture, desktop UI, and documentation was developed with **Antigravity**.
