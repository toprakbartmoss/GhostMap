# GhostMap — Kapsamlı Kaynak Kod ve Mimari Dokümantasyonu

Bu dokümantasyon, **GhostMap** Çok Parametreli Mekânsal Aktiflik, Gözetim Yoğunluğu ve Kör Nokta (Blind-Spot) Motoru'nun tüm kaynak kodlarını, veri tabanı şemasını, matematiksel modellerini, dış API entegrasyonlarını, görüntü işleme (CV) boru hattını, masaüstü arayüzünü ve test altyapısını ayrıntılı olarak açıklar.

> **Not:** Bu projenin kaynak kodlarının, mimarisinin, masaüstü arayüzünün ve dokümantasyonunun büyük çoğunluğu **Antigravity** tarafından geliştirilmiştir.

---

## İçindekiler
1. [Genel Bakış ve Sistem Mimarisi](#1-genel-bakış-ve-sistem-mimarisi)
2. [Yapılandırma ve Veri Sözleşmeleri](#2-yapılandırma-ve-veri-sözleşmeleri)
3. [Altyapı ve Veritabanı Katmanı](#3-altyapı-ve-veritabanı-katmanı)
4. [Mekânsal Çekirdek, Skorlama ve Ghost Routing](#4-mekânsal-çekirdek-skorlama-ve-ghost-routing)
5. [Veri Toplama Katmanı (`OSM` & `Mapillary`)](#5-veri-toplama-katmanı-osm--mapillary)
6. [Görüntü İşleme (CV) Motoru](#6-görüntü-i̇şleme-cv-motoru)
7. [Arka Plan Görevleri ve FastAPI Katmanı](#7-arka-plan-görevleri-ve-fastapi-katmanı)
8. [Masaüstü Uygulaması, Arayüz ve Başlatıcı](#8-masaüstü-uygulaması-arayüz-ve-başlatıcı)
9. [Test Altyapısı](#9-test-altyapısı)

---

## 1. Genel Bakış ve Sistem Mimarisi

GhostMap, verilen bir `(lat, lon, radius)` coğrafi dairesi içindeki sokak segmentlerini, ilgi noktalarını (POI), aydınlatma etiketlerini (`lit`) ve isteğe bağlı sokak seviyesi görselleri analiz ederek her sokak parçası için 3 temel metrik üretir:

- **`surveillance_score` $\in [0, 1]$:** Kamera yoğunluğu, aydınlatma ve yüksek güvenlikli POI yakınlığına dayalı gözetim skoru.
- **`activity_score` $\in [0, 1]$:** Yol sınıfı, yakındaki POI ağırlıkları, aydınlatma ve CV kalabalık tespitine dayalı potansiyel insan/araç aktifliği.
- **`ghost_score` $\in [0, 1]$:** $1.0 - (0.6 \cdot \text{surveillance\_score} + 0.4 \cdot \text{activity\_score})$ formülüyle hesaplanan görünmezlik/kör nokta skoru (yüksek değer = düşük gözetim ve düşük aktiflik).

### Sistem Mimarisi (Bileşen Diyagramı)

```mermaid
flowchart TB
    User["Kullanıcı (Masaüstü Penceresi)"] --> Desktop["app/desktop/main.py<br/>GTK 3.0 + WebKit2 4.1"]
    Desktop --> UI["app/static/{index.html,app.js,styles.css}<br/>Yerel Leaflet.js Harita Arayüzü"]
    UI --> API["app/api/main.py<br/>FastAPI (Uvicorn)"]

    API --> Spatial["app/core/spatial.py<br/>Uber H3 Res 10 Önbellek Kontrolü"]
    API --> Scoring["app/core/scoring.py<br/>ST_DWithin & Saatlik POI Sorgusu"]
    API --> Routing["app/core/routing.py<br/>pgRouting pgr_dijkstra"]
    API --> TileProxy["GET /tiles/{style}/{z}/{x}/{y}.png<br/>IPv4 Karo Proxy + cache/tiles/"]

    API -->|"Eksik H3 Hücresi Varsa"| Redis[("Redis 7<br/>Broker & Result Backend")]
    Redis --> Celery["app/workers/tasks.py<br/>Celery Worker (scan_area_task)"]

    Celery --> OSM["app/ingestion/osm.py<br/>Overpass API + OSM v0.6 Yedek"]
    Celery --> Mapillary["app/ingestion/mapillary.py<br/>Mapillary Graph API v4"]
    Mapillary --> CV["app/ml/detector.py<br/>Bellek İçi ROI + YOLO11n + ONNX/Stub CCTV"]

    Spatial <--> DB[("PostgreSQL 16<br/>PostGIS 3.4 + pgRouting 3.8")]
    Scoring <--> DB
    Routing <--> DB
    OSM --> DB
    CV --> DB
    Celery --> Scoring
    Celery --> Spatial
```

### Tarama ve Rota Akışı (Sequence Diagram)

```mermaid
sequenceDiagram
    participant UI as Masaüstü UI (Leaflet)
    participant API as FastAPI (/scan, /map, /route)
    participant H3 as spatial.py (H3 Res 10)
    participant DB as PostGIS + pgRouting
    participant Q as Celery Worker
    participant Ext as Overpass / OSM v0.6 / Mapillary

    UI->>API: POST /scan {lat, lon, radius}
    API->>H3: find_missing_h3_cells(lat, lon, radius)
    H3->>DB: SELECT h3_index FROM scanned_cells WHERE ...
    alt Tüm H3 hücreleri önbellekte
        API-->>UI: 200 {status: "cached", missing_cells: 0}
    else Eksik H3 hücreleri var
        API->>Q: scan_area_task.delay(lat, lon, radius, missing_cells)
        API-->>UI: 200 {status: "queued", job_id}
        loop Durum Takibi
            UI->>API: GET /status/{job_id}
            API-->>UI: {state: "PROGRESS", stage: "..."}
        end
        Q->>Ext: Eksik hücrelerin BBox'ı için OSM (+ Mapillary) verisi çek
        Q->>DB: street_segments, pois, detected_cameras UPSERT
        Q->>DB: ST_DWithin ile segment_scores hesapla ve UPSERT et
        Q->>DB: scanned_cells içine H3 indekslerini yaz
    end
    UI->>API: GET /map?lat=...&lon=...&radius=...&hour=...
    API->>DB: ST_DWithin + ST_AsGeoJSON(geom)
    API-->>UI: GeoJSON FeatureCollection
    UI->>API: GET /route?start_lat=...&end_lat=...&privacy_weight=5.0
    API->>DB: pgr_dijkstra(directed := false)
    API-->>UI: En düşük gözetimli rota (GeoJSON)
```

### Dosya Haritası

| Dizin / Dosya | Sorumluluk |
|---|---|
| `app/config.py`, `app/schemas.py` | Ortam değişkenleri (`Settings`) ve tüm modüller arası ortak Pydantic v2 veri modelleri |
| `app/db/models.py`, `app/db/session.py` | SQLAlchemy 2.0 + GeoAlchemy2 ORM modelleri ve FastAPI / Celery oturum fabrikaları |
| `app/core/spatial.py` | Uber H3 Resolution 10 hücre üretimi, eksik hücre tespiti, BBox hesabı ve önbellek yazımı |
| `app/core/scoring.py` | PostGIS `ST_DWithin` skor motoru, saatlik POI çarpanları, GeoJSON ve overlay sorguları |
| `app/core/routing.py` | `pgRouting` (`pgr_dijkstra`) tabanlı gizlilik ağırlıklı rota hesaplayıcı |
| `app/ingestion/osm.py` | Asenkron Overpass istemcisi, OSM API v0.6 yedeği, kavşak bazlı yol bölücü ve PostGIS UPSERT |
| `app/ingestion/mapillary.py` | Asenkron Mapillary Graph API v4 istemcisi (token yoksa graceful degradation) |
| `app/ml/detector.py` | Bellek içi (`BytesIO`) görüntü çözme, cephe ROI kırpma, YOLO11n ve ONNX/Stub CCTV tespiti |
| `app/workers/celery_app.py`, `app/workers/tasks.py` | Redis yapılandırması ve 5 aşamalı arka plan tarama boru hattı (`scan_area_task`) |
| `app/api/main.py` | FastAPI REST uç noktaları, statik UI sunumu ve IPv4 disk önbellekli harita karo proxy'si |
| `app/desktop/main.py` | GTK 3.0 + WebKit2 4.1 yerel Linux masaüstü penceresi ve sağlık yoklayıcı |
| `app/static/` | `index.html`, `styles.css`, `app.js` ve yerel `vendor/leaflet/` varlıkları |
| `docker/`, `docker-compose.yml` | PostGIS 16-3.4 + pgRouting 3.8 ve Redis 7 konteyner tanımları ve `init.sql` şeması |
| `run_ghostmap.sh`, `GhostMap.desktop` | Tek tıkla tüm yığını başlatan Linux kabuk betiği ve masaüstü başlatıcısı |
| `tests/` | `conftest.py`, `test_spatial.py` ve `test_api.py` (22 birim & API testi) |

---

## 2. Yapılandırma ve Veri Sözleşmeleri

### `app/config.py`

`Settings(BaseSettings)` sınıfı `.env` dosyasını (`extra="ignore"`) okuyarak tüm çalışma zamanı parametrelerini tekilleştirilmiş `settings` nesnesi üzerinden sunar:

| Değişken | Varsayılan Değer | Açıklama |
|---|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | `ghostmap` | PostgreSQL kimlik ve veritabanı adı |
| `POSTGRES_HOST`, `POSTGRES_PORT` | `localhost`, `5432` | Veritabanı adresi |
| `DATABASE_URL` | `postgresql+asyncpg://ghostmap:ghostmap@localhost:5432/ghostmap` | Async SQLAlchemy bağlantı dizgisi |
| `REDIS_URL`, `CELERY_BROKER_URL` | `redis://localhost:6379/0` | Redis önbellek ve Celery mesaj kuyruğu |
| `CELERY_RESULT_BACKEND` | `redis://localhost:6379/1` | Celery görev durum/sonuç veritabanı |
| `OVERPASS_URL` | `https://overpass-api.de/api/interpreter` | Birincil Overpass QL uç noktası |
| `MAPILLARY_TOKEN` | `""` | İsteğe bağlı Mapillary OAuth token |
| `MAPILLARY_MAX_IMAGES_PER_SCAN` | `40` | Bir taramada işlenecek azami sokak görseli |
| `H3_RESOLUTION` | `10` | Uber H3 ızgara çözünürlüğü (Resolution 10) |
| `SCAN_CACHE_TTL_HOURS` | `24` | Önbellek geçerlilik süresi (24 saat) |
| `UI_LANGUAGE` | `en` | Arayüz ve API mesaj dili (`en` / `tr`; geçersiz değer `en` sayılır) |
| `CCTV_MODEL_PATH` | `models/cctv_detector.onnx` | Özel ONNX CCTV tespit modeli yolu |
| `YOLO_MODEL_PATH` | `yolo11n.pt` | Aşama 1 kalabalık/araç tespit modeli |
| `CV_CONFIDENCE_THRESHOLD` | `0.35` | CV tespitleri için minimum güven eşiği |
| `CV_DEVICE` | `auto` | Çıkarım cihazı (`auto`, `cuda`, `cpu`) |

Yardımcı özellikler:
- `settings.mapillary_enabled`: `MAPILLARY_TOKEN` boş değilse `True`.
- `settings.cctv_model_exists`: `CCTV_MODEL_PATH` diskte mevcutsa `True`.

### `app/schemas.py`

Modüller arası tip güvenliğini sağlayan Pydantic v2 şemaları:

- `BoundingBox(south, west, north, east)`: WGS84 sınır kutusu (`[-90, 90]`, `[-180, 180]`).
- `ScanRequest(lat, lon, radius=500.0)`: `radius` değeri `50.0` ile `5000.0` metre arasında doğrulanır.
- `ScanResponse(status, job_id, total_cells, cached_cells, missing_cells, message)`: `"cached"` veya `"queued"` yanıtı.
- `ScanStatusResponse(job_id, state, stage, progress, result, error)`: Celery durum yanıtı.
- `MapillaryImage(id, thumb_1024_url, lat, lon, compass_angle)`: Sokak görseli metaverisi.
- `CameraDetection(camera_type, confidence, bbox)`: Tekil CV kamera tespiti.
- `CVImageResult(...)`: Bir görseldeki `person_count`, `vehicle_count` ve `cameras` listesi.
- `OSMIngestionResult(segments_upserted, pois_upserted, cameras_upserted)`: OSM aktarım özeti.
- `GeoJSONFeature` ve `GeoJSONFeatureCollection`: `/map`, `/overlays` ve `/route` yanıtları için standart GeoJSON çıktısı.
- `HealthResponse(status, mapillary_enabled, cctv_model_loaded)`: Sistem sağlık ve yetenek bilgisi.

---

## 3. Altyapı ve Veritabanı Katmanı

### Docker ve pgRouting Kurulumu

- **`docker-compose.yml`:** `postgis` (`./docker/postgis` build, `5432:5432`, `ghostmap_pgdata` kalıcı hacmi) ve `redis` (`redis:7-alpine`, `6379:6379`) servislerini sağlık kontrolleriyle (`pg_isready`, `redis-cli ping`) tanımlar.
- **`docker/postgis/Dockerfile`:** `postgis/postgis:16-3.4` (Debian 11 `bullseye`) tabanını alır. PostgreSQL ekibi eski `bullseye-pgdg` deposunu arşiv sunucusuna taşıdığı için `pgdg.list` dosyasını `https://apt-archive.postgresql.org/pub/repos/apt/` olarak günceller ve `Acquire::ForceIPv4=true` ile `postgresql-16-pgrouting` (3.8.0) paketini kurar.

### Veritabanı Şeması (`docker/postgis/init.sql` & `app/db/models.py`)

`init.sql` hem `postgis` hem `pgrouting` eklentilerini etkinleştirir ve SQLAlchemy 2.0 ORM modelleriyle birebir eşleşen 7 tablo oluşturur:

1. **`scanned_cells` (`ScannedCell`):**
   - `h3_index VARCHAR(20) PK`, `resolution SMALLINT`, `last_scanned_at TIMESTAMPTZ`, `mapillary BOOLEAN` (hücre Mapillary verisiyle tarandıysa `true`).
   - `last_scanned_at` üzerinde TTL sorguları için B-tree indeksi bulunur.
2. **`street_segments` (`StreetSegment`):**
   - `way_id BIGINT PK`, `highway_type VARCHAR(64)`, `lit VARCHAR(32)`, `source BIGINT`, `target BIGINT`, `geom GEOMETRY(LineString, 4326)`.
   - `way_id`, aynı OSM yolunun kavşaklarda bölünmesiyle oluşan alt segmentlerin çakışmaması için deterministik `osm_way_id * 10000 + seg_idx` formülüyle atanır.
   - `source` ve `target` sütunları bölünen segmentlerin başlangıç/bitiş OSM düğüm ID'leridir ve `pgRouting` için doğrudan topolojik çizge (graph) düğümlerini oluşturur.
3. **`pois` (`POI`):**
   - `osm_id BIGINT PK`, `category VARCHAR(64)`, `weight DOUBLE PRECISION`, `geom GEOMETRY(Point, 4326)`.
   - Node ve Way OSM ID'lerinin çakışmaması için Way kaynaklı POI'ler `-el_id` (negatif) olarak saklanır.
4. **`detected_cameras` (`DetectedCamera`):**
   - `id VARCHAR(128) PK` (`osm:node:123`, `mapillary_feature:<id>` veya `mapillary:<img_id>:<idx>`), `source VARCHAR(32)` (`osm`, `mapillary` veya `mapillary_cv`), `camera_type VARCHAR(64)`, `confidence DOUBLE PRECISION`, `geom GEOMETRY(Point, 4326)`.
5. **`segment_scores` (`SegmentScore`):**
   - `way_id BIGINT PK FK -> street_segments(way_id) ON DELETE CASCADE`, `surveillance_score`, `activity_score`, `ghost_score`, `confidence_level`, `updated_at`.
6. **`cv_observations` (`CVObservation`):**
   - `image_id VARCHAR(128) PK`, `person_count`, `vehicle_count`, `camera_count`, `compass_angle`, `geom GEOMETRY(Point, 4326)`, `observed_at`.
7. **`street_lights` (`StreetLight`):**
   - `id VARCHAR(128) PK`, `geom GEOMETRY(Point, 4326)`; Mapillary harita nesnelerinden gelen sokak lambaları.

**Performans İndeksleme Stratejisi:** Tüm geometri içeren tablolarda hem `GIST (geom)` (bounding-box / `&&` / `<->` KNN operatörleri için) hem de metre bazlı `ST_DWithin(geom::geography, ..., meters)` sorgularının indeks kullanabilmesi için fonksiyonel **`GIST ((geom::geography))`** indeksleri tanımlanmıştır.

### Oturum Yönetimi (`app/db/session.py`)

- **FastAPI:** Havuzlu (`pool_size=10`, `max_overflow=20`, `pool_pre_ping=True`) `AsyncSessionLocal` ve `get_db()` bağımlılığı kullanılır.
- **Celery Worker (`create_worker_session_factory`):** Celery görevleri senkron worker süreci içinde `asyncio.run(...)` ile yeni bir event loop açtığı için, havuzdaki eski bağlantılardan kaynaklanabilecek `asyncpg` çapraz event-loop hatalarını önlemek amacıyla **`NullPool`** kullanan ayrı bir motor üretir ve iş bitiminde `worker_engine.dispose()` çağırır.

---

## 4. Mekânsal Çekirdek, Skorlama ve Ghost Routing

### Uber H3 Önbellekleme (`app/core/spatial.py`)

- **`get_h3_cells_for_radius(lat, lon, radius_meters, resolution=10)`:**
  - `h3.latlng_to_cell` ile merkez hücreyi bulur.
  - H3 v4 `average_hexagon_edge_length(res, unit="m")` değerini kullanarak halka adımını $\text{ring\_step} = \sqrt{3} \cdot \text{edge\_len}$ olarak hesaplar ve $k = \max(1, \lceil \text{radius} / \text{ring\_step} \rceil + 1)$ yarıçaplı `h3.grid_disk` üretir.
  - Kenar sokaklarının kesilmemesi için merkezden `radius_meters + edge_length_m` mesafesi içindeki tüm hücreleri filtreleyip sıralı liste döndürür.
- **`find_missing_h3_cells(...)`:**
  - Hesaplanan hücreleri `scanned_cells` tablosuyla (`resolution` ve `scan_cache_ttl_hours` kesme tarihi `cutoff` ile) karşılaştırır; `(all_cells, cached_cells, missing_cells)` üçlüsünü döndürür. Mapillary token'ı tanımlıyken `mapillary = false` hücreler eksik sayılır.
- **`compute_cells_bbox(h3_indices, buffer_meters=50.0)`:**
  - Eksik hücrelerin tüm köşe koordinatlarını (`h3.cell_to_boundary`) birleştirir ve enlem kosinüsüne göre metre cinsinden `buffer_meters` tamponu ekleyerek tek bir `BoundingBox` üretir.
- **`mark_cells_scanned(...)`:**
  - Tarama başarılı tamamlandıktan sonra eksik H3 indekslerini 500'lü parçalar halinde `scanned_cells` tablosuna `ON CONFLICT DO UPDATE` ile yazar.

### Çok Parametreli Skorlama (`app/core/scoring.py`)

Hem saf Python (`compute_scores_pure`, birim testleri ve tutarlılık için) hem de tek geçişli PostGIS SQL (`compute_and_store_scores_for_bbox`) birebir aynı matematiksel modeli uygular:

1. **Parametre Ağırlıkları:**
   - **Yol sınıfı (`ROAD_CLASS_ACTIVITY`):** `primary: 0.90`, `secondary: 0.75`, `tertiary: 0.60`, `residential: 0.35`, `footway: 0.30`, `service: 0.15`, diğerleri: `0.30`.
   - **Aydınlatma (`get_lit_factor`):** `yes / 24/7 / automatic / limited -> 1.0`, `no / disused -> 0.15`, etiketsiz (`None`) -> `0.50`.
   - **Yüksek güvenlikli POI kategorileri:** `bank`, `atm`, `hospital`, `public_transport_platform`.

2. **Mekânsal Kümeleme (PostGIS `ST_DWithin`):**
   - Sokak segmentinin **40 metre** çevresindeki POI ağırlıkları (`poi_weight_sum`) ve yüksek güvenlikli POI sayısı (`high_sec_poi_count`).
   - Sokak segmentinin **30 metre** çevresindeki kameraların güven toplamı (`camera_conf_sum`).
   - Sokak segmentinin **30 metre** çevresindeki CV gözlemlerinin ortalama kalabalık yükü ($\text{person\_count} + 0.5 \cdot \text{vehicle\_count}$).

3. **Skor Formülleri:**
   - $\text{poi\_norm} = 1 - e^{-\text{poi\_weight\_sum} / 2.5}$
   - $\text{cam\_signal} = 1 - e^{-\text{camera\_conf\_sum} / 1.5}$
   - $\text{high\_sec\_proxy} = \min(1.0,\ \text{high\_sec\_poi\_count} \cdot 0.18)$
   - **Gözetim Skoru:**
     $$\text{surveillance\_score} = \text{clamp}_{[0,1]}\left(0.70 \cdot \text{cam\_signal} + 0.15 \cdot \text{lit\_factor} + 0.15 \cdot \text{high\_sec\_proxy}\right)$$
   - **Aktiflik Skoru:**
     - CV gözlemi varsa ($\text{cv\_crowd\_norm} = 1 - e^{-\text{cv\_crowd\_avg} / 5.0}$):
       $$\text{activity\_score} = (0.35 \cdot \text{road\_act} + 0.35 \cdot \text{poi\_norm} + 0.10 \cdot \text{lit\_factor} + 0.20 \cdot \text{cv\_crowd\_norm}) \cdot \text{night\_dampening}$$
     - Yalnızca OSM verisi varsa:
       $$\text{activity\_score} = (0.45 \cdot \text{road\_act} + 0.40 \cdot \text{poi\_norm} + 0.15 \cdot \text{lit\_factor}) \cdot \text{night\_dampening}$$
   - **Kör Nokta (Ghost) Skoru:**
     $$\text{ghost\_score} = \text{clamp}_{[0,1]}\left(1.0 - (0.6 \cdot \text{surveillance\_score} + 0.4 \cdot \text{activity\_score})\right)$$
   - **Güven Seviyesi (`confidence_level`):** Baz `0.40` üzerine `lit` (`+0.15`), POI (`+0.15`), kamera (`+0.15`) ve CV gözlemi (`+0.15`) varlığı eklenerek hesaplanır.

4. **Saatlik POI Dinamik Çarpanı (`get_poi_hour_multiplier` & `GET /map?hour=...`):**
   - `hour` parametresi (`0–23`) verildiğinde `segment_scores` tablosundaki baz veriyi bozmadan, sorgu anında her POI kategorisi için saatlik çarpan uygulanır (ör. `bar` 20:00–02:00 arası `1.35` iken sabah `0.10`; `bank` 09:00–17:00 arası `1.15` iken gece `0.10`; `public_transport_platform` yoğun saatlerde `1.30`).
   - Gece saatlerinde (`hour < 6` veya `hour >= 21`) aydınlatmasız sokaklara `0.70`, aydınlatmalılara `0.90` `night_dampening` uygulanır.

### Ghost Routing (`app/core/routing.py`)

- **`_find_nearest_vertex`:** Başlangıç ve bitiş koordinatlarına `<->` (KNN GIST) operatörüyle en yakın `street_segments` satırını bulur; segmentin başlangıç (`source`) ve bitiş (`target`) uçlarından hangisi noktaya coğrafi olarak daha yakınsa o düğüm ID'sini seçer.
- **`compute_ghost_route`:**
  - İki nokta etrafına `0.025°` (~2.5 km) tamponlu bir Bounding Box içindeki kenarları alır.
  - Her kenar için gizlilik ağırlıklı maliyeti hesaplar:
    $$\text{cost} = \max(\text{ST\_Length}(\text{geom::geography}), 0.1) \cdot \left(1.0 + \text{privacy\_weight} \cdot (1.0 - \text{ghost\_score})^2\right)$$
  - `pgr_dijkstra(..., directed := false)` ile en düşük toplam maliyetli yolu çıkarır.
  - Sonuç kenarlarını `ST_AsGeoJSON(s.geom)` ile birleştirerek uzunluk ağırlıklı ortalama skorları (`avg_ghost_score`, `avg_surveillance_score`, `avg_activity_score`) `GeoJSONFeatureCollection` metadata'sında döner. Yol bulunamazsa `RouteNotFoundError` (API'de `HTTP 404`) fırlatır.

---

## 5. Veri Toplama Katmanı (`OSM` & `Mapillary`)

### OpenStreetMap İstemcisi (`app/ingestion/osm.py`)

- **Overpass Sorgusu (`build_overpass_query`):** `ALLOWED_HIGHWAYS` yolları, `man_made=surveillance`, `amenity` POI'leri ve `public_transport=platform` nesnelerini tek sorguda ister (`out body center; >; out skel qt;`). Ardından bu yollarla düğüm paylaşan tüm yollar etiketsiz olarak (`way(bn...)`) istenir; yalnızca bölme noktalarını belirlerler. Böylece bir yol, bbox ne olursa olsun aynı segment ID ve geometrileriyle bölünür. `remark` alanında hata/zaman aşımı bildiren `200` yanıtlar başarısız sayılır. v0.6 yedeği bbox dışındaki bağlantıları göremez; herhangi bir karosu başarısızsa sonuç `complete=False` olur.
- **Otomatik Yedekli İstek Akışı (`fetch_overpass_data`):**
  1. `OSM_HEADERS` (`User-Agent: GhostMapDesktop/0.1`, `Accept: application/json`) ve yalnızca IPv4 taşıyıcısı (`local_address="0.0.0.0"`) ile `settings.overpass_url` ve `OVERPASS_FALLBACK_URL` (`overpass.kumi.systems`) uç noktalarını `15s` zaman aşımıyla dener.
  2. Overpass sunucuları yanıt vermezse veya `406`/timeout dönerse otomatik olarak resmi **OpenStreetMap Core API v0.6** (`https://api.openstreetmap.org/api/0.6/map.json`) uç noktasına geçer (`_fetch_osm_v06_fallback`). Yoğun şehir merkezlerinde 50.000 düğüm limitine takılmamak için alanı `max_area_deg2 = 0.00004` boyutunda en fazla 4×4 alt karoya böler ve `(type, id)` çiftlerini tekilleştirir.
- **Topolojik Ayrıştırıcı (`parse_overpass_payload`):**
  - Yolları `ALLOWED_HIGHWAYS` kümesine göre filtreler.
  - Tüm yolların düğüm kullanım sayısını (`Counter`) çıkarır; 2 veya daha fazla yolun geçtiği ortak kavşak düğümlerinde `_split_way_at_intersections` ile yolu böler. Böylece kavşaklarda kesişen sokaklar `pgRouting` tarafından bağlanabilir.
  - `POI_BASE_WEIGHTS` tablosuna göre POI ağırlıklarını (`hospital: 1.00`, `public_transport_platform: 0.95`, `restaurant: 0.85`, `cafe/bar: 0.80`, `bank: 0.70`, `pharmacy: 0.65`, `atm: 0.55`) atar.

### Kalıcılık (`app/ingestion/persist.py`)

`persist_scan`, tek işlemde yeni veriyi 500'lük yığınlarla `UPSERT` eder ve yeniden taranan H3 hücreleri içinde artık gelmeyen segment, POI, kamera, CV gözlemi ve sokak lambalarını siler (yeniden bölünen yolların eski segmentleri hücre dışında da silinir). OSM sonucu eksikse (`osm_complete=False`) silme yapılmaz ve hücreler taranmış sayılmaz. Mapillary `failed` ise eski Mapillary kameraları ve lambaları korunur, `off` ise silinir. OSM kamerasına 10 m'den yakın Mapillary kameraları atılır; `lit` etiketi olmayan ve 20 m içinde lamba bulunan segmentler `lit='yes'` olur.

### Mapillary İstemcisi (`app/ingestion/mapillary.py`)

- `MAPILLARY_TOKEN` boşsa hata vermeden hemen `[]` döndürür (**graceful OSM-only degradation**).
- `fetch_mapillary_features`, `/map_features` uç noktasından CCTV kameraları ve sokak lambalarını çeker; `(status, cameras, lights)` döner (`off` / `ok` / `failed`, herhangi bir karo başarısızsa `failed`).
- Mapillary Graph API'nin `0.01 deg²` alan sınırını aşmamak için `_subdivide_bbox` ile alanı `<= 0.008 deg²` karolara böler.
- `https://graph.mapillary.com/images` üzerinden `id,thumb_1024_url,computed_geometry,compass_angle` alanlarını yalnızca IPv4 ile çeker, koordinatları `h3.latlng_to_cell` ile kontrol ederek yalnızca `missing_cells` içindeki görüntüleri alır ve `mapillary_max_images_per_scan` ile sınırlar.

---

## 6. Görüntü İşleme (CV) Motoru

`app/ml/detector.py`, NVIDIA RTX 3050 (4 GB VRAM) kısıtına uygun olarak tasarlanmıştır:

1. **Tamamen Bellek İçi İşleme (`decode_image_bytes`):**
   - İndirilen görseller asla diske yazılmaz; `bytes` doğrudan `cv2.imdecode(np.frombuffer(...))` ile (OpenCV kurulu değilse `PIL.Image.open(BytesIO(...))` yedeğiyle) `uint8` NumPy dizisine çözülür.
2. **Bina Cephesi ROI Filtresi (`apply_roi_crop`):**
   - Görüntünün en üst **%10**'unu (gökyüzü) ve en alt **%25**'ini (asfalt/yol) kırparak kameraların ve yayaların bulunduğu orta **%65**'lik cephe/kaldırım bandını izole eder.
3. **İki Aşamalı Çıkarım:**
   - **Aşama 1 (`CrowdDetector`):** `models/yolo11n.onnx` varsa onu, yoksa `yolo11n.pt` ağırlığını lazy-load eder. CUDA mevcutsa 4 GB VRAM tasarrufu için FP16 (`half=True`) modunda çalışır. COCO sınıf `0` (`person`) ve `{1, 2, 3, 5, 7}` (araçlar) sayılarını çıkarır. `ultralytics` kurulu değilse sessizce `(0, 0)` döndürür.
   - **Aşama 2 (`CCTVDetector`):** `models/cctv_detector.onnx` dosyası veya `onnxruntime` yoksa otomatik olarak `StubCCTVDetector` devreye girer ve `[]` döndürür. Model mevcutsa `CUDAExecutionProvider` için `gpu_mem_limit = 1536 MB` (1.5 GB) sınırı koyar, görüntüyü `_resize_letterbox_640` ile `640×640` NCHW tensöre dönüştürür ve IoU tabanlı NMS (`_nms_detections`, eşik `0.45`) uygular.
4. **Kalıcılık ve VRAM Temizliği (`GhostCVPipeline.process_and_persist_images`):**
   - Gerçek bir dedektör yoksa görüntüler indirilmez; `cv_observations` yalnızca kalabalık modeli yüklüyken yazılır.
   - Tespit edilen kameraları `source="mapillary_cv"` ile `detected_cameras` tablosuna, kalabalık sayılarını `cv_observations` tablosuna `UPSERT` eder; işlem sonunda CUDA aktifse `torch.cuda.empty_cache()` çağırır.

---

## 7. Arka Plan Görevleri ve FastAPI Katmanı

### Celery Görevleri (`app/workers/celery_app.py` & `app/workers/tasks.py`)

`scan_area_task` (`ghostmap.scan_area`), `asyncio.run(run_scan_pipeline(...))` üzerinden 5 aşamalı boru hattını yürütür ve her geçişte Celery `PROGRESS` durumunu günceller:
1. `ingesting_osm`: `fetch_overpass_data`
2. `fetching_mapillary`: `fetch_mapillary_features`, `fetch_mapillary_images_for_cells`, ardından `persist_scan`
3. `running_cv`: `GhostCVPipeline.process_and_persist_images`
4. `scoring_segments`: `compute_and_store_scores_for_bbox`
5. `caching_cells`: `mark_cells_scanned`

### FastAPI Uç Noktaları (`app/api/main.py`)

| Metod ve Yol | İşlev |
|---|---|
| `GET /` | Etkileşimli harita arayüzünü (`app/static/index.html`) sunar |
| `GET /static/...` | CSS, JS ve yerel `vendor/leaflet/` statik dosyalarını sunar |
| `GET /tiles/{style}/{z}/{x}/{y}.png` | `dark` (CartoDB Dark Matter) veya `osm` (OSM Standard) karolarını IPv4 üzerinden çekip `cache/tiles/` içine önbellekler |
| `GET /health` | Servis sağlığı, `mapillary_enabled` ve `cctv_model_loaded` bayraklarını döner |
| `POST /scan` | H3 Resolution 10 önbelleğini kontrol eder; eksik hücre yoksa anında `"cached"`, varsa Celery görevi başlatıp `"queued"` + `job_id` döner |
| `GET /cache` | `(lat, lon, radius)` için `total_cells`, `valid_cells`, en eski `scanned_at`, `expires_at`, `ttl_hours` döner |
| `GET /settings` · `PUT /settings/language` | Mapillary durumu ve dil; dili `.env` içindeki `UI_LANGUAGE` olarak kaydeder |
| `GET /status/{job_id}` | Celery `AsyncResult` durumunu (`PENDING`, `PROGRESS`, `SUCCESS`, `FAILURE`) döner |
| `GET /map` | `(lat, lon, radius, hour?)` için skorlanmış sokakları `GeoJSONFeatureCollection` olarak döner |
| `GET /overlays` | `(lat, lon, radius)` içindeki `detected_cameras` ve `pois` noktalarını `GeoJSONFeatureCollection` olarak döner |
| `GET /route` | `(start_lat, start_lon, end_lat, end_lon, privacy_weight)` için `pgRouting` gizli rotasını döner |

---

## 8. Masaüstü Uygulaması, Arayüz ve Başlatıcı

### Yerel GTK3 + WebKit2 Kabuğu (`app/desktop/main.py`)

- Wayland + NVIDIA RTX 3050 ortamında WebKit2'nin boş ekran/DMABUF hatası vermemesi için importlardan önce `WEBKIT_DISABLE_DMABUF_RENDERER=1` ortam değişkenini ayarlar.
- `Gtk.Window` (`1360×860`, koyu GTK teması) içinde `WebKit2.WebView` açar; önce satır içi koyu açılış ekranını (`SPLASH_HTML`) yükler, arka plan iş parçacığında `http://127.0.0.1:8000/health` `200 OK` döndüğünde `GLib.idle_add` ile `http://127.0.0.1:8000/` arayüzüne geçer.

### İnteraktif Harita Arayüzü (`app/static/`)

- **Harita Varlıkları:** `libjs-leaflet` paketi yerel olarak `app/static/vendor/leaflet/` altına yerleştirilmiştir; internet kısıtlarından bağımsız yüklenir.
- **Alan Tarama & Analiz Sekmesi:** Haritaya tıklayarak merkez belirleme, hazır konum kısayolları (Sultanahmet, Taksim, Kadıköy, Kızılay), `100–2000 m` yarıçap çemberi, canlı görev ilerleme çubuğu, metrik seçici (`ghost_score` / `surveillance_score` / `activity_score`), 250 ms debounce'lu saatlik POI kaydırıcısı (`00:00–23:00`), katman anahtarları ve tıklanan sokak segmenti detay paneli sunar.
- **Ghost Rota Sekmesi:** Haritadan sürüklenebilir **A (Başlangıç)** ve **B (Bitiş)** pinleri seçimi, `privacy_weight` (`0.0–20.0`) kaydırıcısı, mor rota çizimi ve toplam mesafe/maliyet/ortalama skor özeti sunar.

### Başlatıcı (`run_ghostmap.sh` & `GhostMap.desktop`)

- `.env` yoksa `.env.example` kopyalar.
- `docker compose` / `docker-compose` / doğrudan `docker` CLI (otomatik `ghostmap-net` ağı ve `ghostmap-postgis:latest` + `redis:7-alpine` konteynerleri) ile altyapıyı başlatır ve sağlık kontrolünü bekler.
- Celery (`logs/celery.log`) ve Uvicorn (`logs/api.log`) süreçlerini arka planda başlatıp PID'lerini kaydeder; ön planda `python -m app.desktop.main` penceresini açar.
- `EXIT`/`INT`/`TERM` trap'i sayesinde masaüstü penceresi kapandığında FastAPI ve Celery temiz şekilde sonlandırılır; hata durumunda ise terminalsiz ortamda GTK hata penceresi gösterir (`logs/launcher.log`).

---

## 9. Test Altyapısı

| Test Dosyası | Kapsam |
|---|---|
| `tests/conftest.py` | `mock_db_session` (`AsyncMock`) ve `get_db` bağımlılığını ezen FastAPI `TestClient` (`api_client`) fixture'ları |
| `tests/test_spatial.py` | H3 Res 10 hücre üretimi ve ölçeklenmesi, önbellek hit/miss/kısmi senaryoları, BBox tampon kontrolü, kavşak bazlı Overpass yol bölme ve `motorway` filtreleme, Overpass başarısızlığında OSM v0.6 fallback testi, ROI kırpma (`%10`/`%25`), eksik ONNX modelinde `StubCCTVDetector` fallback, `MAPILLARY_TOKEN` yokken graceful degradation, `compute_scores_pure` ve saatlik POI çarpanları |
| `tests/test_api.py` | `/health`, önbellek hit ve miss durumlarında `/scan` (Celery tetikleme/tetiklememe), 422 girdi doğrulaması, `/status/{job_id}` durum geçişleri, `/map`, `/route` (ve `404`), `/`, `/overlays` ve `/tiles/{style}/{z}/{x}/{y}.png` disk önbellek testleri |
