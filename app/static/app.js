/* GhostMap Interactive Tactical GIS Frontend */

const STAGE_LABELS = {
    ingesting_osm: "OSM sokak ağı, POI ve kameralar çekiliyor...",
    fetching_mapillary: "Mapillary sokak görselleri sorgulanıyor...",
    running_cv: "Bellek içi CV çıkarımı (YOLO11n / CCTV) çalışıyor...",
    scoring_segments: "PostGIS ST_DWithin ile segment skorları hesaplanıyor...",
    caching_cells: "H3 Resolution 10 hücreleri önbelleğe kaydediliyor...",
    completed: "Tarama tamamlandı.",
};

const STAGE_PROGRESS = {
    PENDING: 12,
    STARTED: 20,
    ingesting_osm: 35,
    fetching_mapillary: 55,
    running_cv: 72,
    scoring_segments: 88,
    caching_cells: 96,
    completed: 100,
};

const state = {
    activeTab: "scan",
    lat: 41.0082,
    lon: 28.9784,
    radius: 350,
    metric: "ghost_score",
    darkBasemap: true,
    lastSegmentsFC: null,
    lastOverlaysFC: null,
    routeStart: null,
    routeEnd: null,
    nextRoutePoint: "A",
    pollTimer: null,
};

// Elements
const el = {
    apiBadge: document.getElementById("api-badge"),
    mapillaryBadge: document.getElementById("mapillary-badge"),
    cctvBadge: document.getElementById("cctv-badge"),
    alertBanner: document.getElementById("alert-banner"),
    citySearchInput: document.getElementById("city-search-input"),
    btnCitySearch: document.getElementById("btn-city-search"),
    searchResults: document.getElementById("search-results"),
    scanLat: document.getElementById("scan-lat"),
    scanLon: document.getElementById("scan-lon"),
    scanRadius: document.getElementById("scan-radius"),
    radiusVal: document.getElementById("radius-val"),
    btnScan: document.getElementById("btn-scan"),
    btnRefresh: document.getElementById("btn-refresh"),
    scanProgress: document.getElementById("scan-progress"),
    progressText: document.getElementById("progress-text"),
    progressFill: document.getElementById("progress-fill"),
    metricSelect: document.getElementById("metric-select"),
    useHourFilter: document.getElementById("use-hour-filter"),
    hourSlider: document.getElementById("hour-slider"),
    hourVal: document.getElementById("hour-val"),
    layerStreets: document.getElementById("layer-streets"),
    layerCameras: document.getElementById("layer-cameras"),
    layerPois: document.getElementById("layer-pois"),
    layerCircle: document.getElementById("layer-circle"),
    statSegments: document.getElementById("stat-segments"),
    statGhost: document.getElementById("stat-ghost"),
    statCameras: document.getElementById("stat-cameras"),
    statPois: document.getElementById("stat-pois"),
    segmentInspector: document.getElementById("segment-inspector"),
    wpAText: document.getElementById("wp-a-text"),
    wpBText: document.getElementById("wp-b-text"),
    privacyWeight: document.getElementById("privacy-weight"),
    privacyVal: document.getElementById("privacy-val"),
    btnCalcRoute: document.getElementById("btn-calc-route"),
    btnClearRoute: document.getElementById("btn-clear-route"),
    routeSummary: document.getElementById("route-summary"),
    mapillaryStatus: document.getElementById("mapillary-status"),
    mapillaryToken: document.getElementById("mapillary-token"),
    btnTokenToggle: document.getElementById("btn-token-toggle"),
    btnTokenSave: document.getElementById("btn-token-save"),
    btnTokenClear: document.getElementById("btn-token-clear"),
    mapillaryUrl: document.getElementById("mapillary-url"),
    btnUrlCopy: document.getElementById("btn-url-copy"),
    btnBasemap: document.getElementById("btn-basemap"),
    mapLoadingPill: document.getElementById("map-loading-pill"),
    mapDiv: document.getElementById("map"),
    legendTitle: document.getElementById("legend-title"),
    legendBar: document.getElementById("legend-bar"),
    legendLow: document.getElementById("legend-low"),
    legendHigh: document.getElementById("legend-high"),
};

// Leaflet Map Setup — single shared OSM tile layer with CSS dark mode & idle throttling
const map = L.map("map", { zoomControl: true }).setView([state.lat, state.lon], 16);

const osmTiles = L.tileLayer("/tiles/osm/{z}/{x}/{y}.png", {
    maxZoom: 19,
    maxNativeZoom: 19,
    updateWhenIdle: true,
    updateWhenZooming: false,
    keepBuffer: 1,
    attribution: "&copy; OpenStreetMap contributors",
});

osmTiles.on("loading", () => {
    el.mapLoadingPill.textContent = "Harita karoları yükleniyor...";
    el.mapLoadingPill.classList.add("visible");
});

osmTiles.on("load", () => {
    el.mapLoadingPill.classList.remove("visible");
});

osmTiles.on("tileerror", (ev) => {
    const img = ev?.tile;
    if (img && !img.dataset.retried) {
        img.dataset.retried = "1";
        setTimeout(() => {
            img.src = img.src.split("?")[0] + "?retry=" + Date.now();
        }, 700);
    }
});

osmTiles.addTo(map);
setTimeout(() => map.invalidateSize(), 200);
window.addEventListener("resize", () => map.invalidateSize());

// Map Layers
const scanCircleLayer = L.layerGroup().addTo(map);
const streetsLayer = L.layerGroup().addTo(map);
const poisLayer = L.layerGroup().addTo(map);
const camerasLayer = L.layerGroup().addTo(map);
const routeLayer = L.layerGroup().addTo(map);
const waypointLayer = L.layerGroup().addTo(map);

let centerMarker = null;
let radiusCircle = null;
let startMarker = null;
let endMarker = null;

function showAlert(msg, kind = "info") {
    el.alertBanner.textContent = msg;
    el.alertBanner.className = `alert-banner visible ${kind}`;
}

function clearAlert() {
    el.alertBanner.className = "alert-banner";
    el.alertBanner.textContent = "";
}

function scoreColor(score, metric) {
    const t = Math.max(0, Math.min(1, Number(score ?? 0.5)));
    if (metric === "ghost_score") {
        if (t < 0.5) {
            return interpolateHex("#ef4444", "#f59e0b", t * 2);
        }
        return interpolateHex("#f59e0b", "#10b981", (t - 0.5) * 2);
    }
    if (t < 0.5) {
        return interpolateHex("#38bdf8", "#f59e0b", t * 2);
    }
    return interpolateHex("#f59e0b", "#ef4444", (t - 0.5) * 2);
}

function interpolateHex(hexA, hexB, t) {
    const a = parseInt(hexA.slice(1), 16);
    const b = parseInt(hexB.slice(1), 16);
    const r = Math.round(((a >> 16) & 255) * (1 - t) + ((b >> 16) & 255) * t);
    const g = Math.round(((a >> 8) & 255) * (1 - t) + ((b >> 8) & 255) * t);
    const bl = Math.round((a & 255) * (1 - t) + (b & 255) * t);
    return `#${((1 << 24) + (r << 16) + (g << 8) + bl).toString(16).slice(1)}`;
}

function updateScanCircle() {
    scanCircleLayer.clearLayers();
    if (!el.layerCircle.checked) return;

    centerMarker = L.circleMarker([state.lat, state.lon], {
        radius: 6,
        color: "#ffffff",
        fillColor: "#ffffff",
        fillOpacity: 1,
        weight: 2,
    }).bindTooltip("Tarama Merkezi");

    radiusCircle = L.circle([state.lat, state.lon], {
        radius: state.radius,
        color: "#ffffff",
        weight: 1.5,
        dashArray: "6 5",
        fillColor: "#ffffff",
        fillOpacity: 0.06,
    });

    centerMarker.addTo(scanCircleLayer);
    radiusCircle.addTo(scanCircleLayer);
}

function setScanCenter(lat, lon, pan = false, zoom = null) {
    state.lat = Number(lat.toFixed(6));
    state.lon = Number(lon.toFixed(6));
    el.scanLat.value = state.lat;
    el.scanLon.value = state.lon;
    updateScanCircle();
    if (pan) {
        map.setView([state.lat, state.lon], zoom ?? Math.max(map.getZoom(), 15));
    }
}

function updateLegend() {
    if (state.metric === "ghost_score") {
        el.legendTitle.textContent = "Ghost Score (Kör Nokta)";
        el.legendBar.className = "legend-bar";
        el.legendLow.textContent = "0.0 (Gözetimli)";
        el.legendHigh.textContent = "1.0 (Kör Nokta)";
    } else if (state.metric === "surveillance_score") {
        el.legendTitle.textContent = "Gözetim Yoğunluğu";
        el.legendBar.className = "legend-bar inverted";
        el.legendLow.textContent = "0.0 (Düşük)";
        el.legendHigh.textContent = "1.0 (Yoğun)";
    } else {
        el.legendTitle.textContent = "Potansiyel Aktiflik";
        el.legendBar.className = "legend-bar inverted";
        el.legendLow.textContent = "0.0 (Sakin)";
        el.legendHigh.textContent = "1.0 (Kalabalık)";
    }
}

function renderStreets(fc) {
    streetsLayer.clearLayers();
    if (!fc || !fc.features) return;

    const features = fc.features;
    el.statSegments.textContent = features.length;

    if (features.length === 0) {
        el.statGhost.textContent = "-";
    } else {
        const avgGhost =
            features.reduce((acc, f) => acc + (f.properties.ghost_score ?? 0), 0) /
            features.length;
        el.statGhost.textContent = avgGhost.toFixed(2);
    }

    if (!el.layerStreets.checked) return;

    L.geoJSON(fc, {
        style: (feature) => {
            const val = feature.properties?.[state.metric] ?? 0.5;
            return {
                color: scoreColor(val, state.metric),
                weight: 4.5,
                opacity: 0.92,
            };
        },
        onEachFeature: (feature, layer) => {
            const p = feature.properties;
            layer.bindPopup(
                `<strong>Yol #${p.way_id}</strong> (${p.highway_type})<br>` +
                `Ghost Score: <b>${p.ghost_score}</b><br>` +
                `Gözetim: <b>${p.surveillance_score}</b> | Aktiflik: <b>${p.activity_score}</b><br>` +
                `Aydınlatma (lit): ${p.lit ?? "bilinmiyor"}`
            );
            layer.on("click", (e) => {
                L.DomEvent.stopPropagation(e);
                el.segmentInspector.innerHTML = `
                    <div class="kv-list">
                        <div class="kv-row"><span>Segment ID</span><span>${p.way_id}</span></div>
                        <div class="kv-row"><span>Yol Sınıfı</span><span>${p.highway_type}</span></div>
                        <div class="kv-row"><span>Aydınlatma (lit)</span><span>${p.lit ?? "bilinmiyor"}</span></div>
                        <div class="kv-row"><span>Ghost Score</span><span style="color:var(--emerald)">${p.ghost_score}</span></div>
                        <div class="kv-row"><span>Gözetim Skoru</span><span style="color:var(--crimson)">${p.surveillance_score}</span></div>
                        <div class="kv-row"><span>Aktiflik Skoru</span><span style="color:var(--amber)">${p.activity_score}</span></div>
                        <div class="kv-row"><span>Güven Seviyesi</span><span>${p.confidence_level}</span></div>
                    </div>
                `;
            });
        },
    }).addTo(streetsLayer);
}

function renderOverlays(fc) {
    camerasLayer.clearLayers();
    poisLayer.clearLayers();
    if (!fc || !fc.features) return;

    el.statCameras.textContent = fc.metadata?.camera_count ?? 0;
    el.statPois.textContent = fc.metadata?.poi_count ?? 0;

    for (const feat of fc.features) {
        const [lon, lat] = feat.geometry.coordinates;
        const p = feat.properties;

        if (p.feature_type === "camera" && el.layerCameras.checked) {
            L.circleMarker([lat, lon], {
                radius: 5.5,
                color: "#fecaca",
                fillColor: "#ef4444",
                fillOpacity: 0.95,
                weight: 1.5,
            })
                .bindPopup(
                    `<strong>Kamera</strong><br>Kaynak: ${p.source}<br>Tip: ${p.camera_type}<br>Güven: ${p.confidence}`
                )
                .addTo(camerasLayer);
        } else if (p.feature_type === "poi" && el.layerPois.checked) {
            L.circleMarker([lat, lon], {
                radius: 4.5,
                color: "#bae6fd",
                fillColor: "#38bdf8",
                fillOpacity: 0.88,
                weight: 1.2,
            })
                .bindPopup(
                    `<strong>POI: ${p.category}</strong><br>Ağırlık: ${p.weight}`
                )
                .addTo(poisLayer);
        }
    }
}

async function fetchHealth() {
    try {
        const resp = await fetch("/health");
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        el.apiBadge.textContent = "API Hazır";
        el.apiBadge.className = "badge ok";
        el.mapillaryBadge.textContent = data.mapillary_enabled
            ? "Mapillary: Aktif"
            : "Mapillary: OSM Modu";
        el.mapillaryBadge.className = `badge ${data.mapillary_enabled ? "ok" : "warn"}`;
        el.cctvBadge.textContent = data.cctv_model_loaded
            ? "CCTV Model: ONNX"
            : "CCTV Model: Stub";
        el.cctvBadge.className = `badge ${data.cctv_model_loaded ? "ok" : "warn"}`;
    } catch (err) {
        el.apiBadge.textContent = "API Bağlantı Yok";
        el.apiBadge.className = "badge warn";
    }
}

function renderMapillaryStatus(data) {
    el.mapillaryStatus.textContent = data.mapillary_enabled
        ? `Açık ${data.mapillary_token_hint || ""}`.trim()
        : "Kapalı";
}

async function loadSettings() {
    try {
        const resp = await fetch("/settings");
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        renderMapillaryStatus(await resp.json());
    } catch (err) {
        el.mapillaryStatus.textContent = "Okunamadı";
    }
}

async function saveMapillaryToken(token) {
    el.btnTokenSave.disabled = el.btnTokenClear.disabled = true;
    try {
        const resp = await fetch("/settings/mapillary", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ token }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
            const detail = typeof data.detail === "string" ? data.detail : "Jeton biçimi geçersiz.";
            showAlert(detail, "error");
            return;
        }
        el.mapillaryToken.value = "";
        renderMapillaryStatus(data);
        showAlert(data.message, "info");
        fetchHealth();
    } catch (err) {
        showAlert("Jeton kaydedilemedi: sunucuya ulaşılamadı.", "error");
    } finally {
        el.btnTokenSave.disabled = el.btnTokenClear.disabled = false;
    }
}

async function searchCity() {
    const query = el.citySearchInput.value.trim();
    if (query.length < 2) {
        showAlert("Arama yapmak için en az 2 karakter girin.", "error");
        return;
    }

    clearAlert();
    el.btnCitySearch.disabled = true;
    el.searchResults.innerHTML = "";
    el.searchResults.classList.remove("visible");

    try {
        const resp = await fetch(`/geocode?q=${encodeURIComponent(query)}`);
        if (!resp.ok) {
            const errBody = await resp.json().catch(() => ({}));
            throw new Error(errBody.detail || `Konum aranamadı (HTTP ${resp.status})`);
        }
        const items = await resp.json();
        if (!items || items.length === 0) {
            showAlert(`'${query}' için sonuç bulunamadı.`, "info");
            return;
        }

        if (items.length === 1) {
            setScanCenter(items[0].lat, items[0].lon, true, 15);
            await loadMapAndOverlays();
            return;
        }

        items.forEach((item) => {
            const btn = document.createElement("button");
            btn.className = "search-item";
            btn.textContent = item.display_name;
            btn.addEventListener("click", async () => {
                el.searchResults.classList.remove("visible");
                setScanCenter(item.lat, item.lon, true, 15);
                await loadMapAndOverlays();
            });
            el.searchResults.appendChild(btn);
        });
        el.searchResults.classList.add("visible");
    } catch (err) {
        showAlert(err.message, "error");
    } finally {
        el.btnCitySearch.disabled = false;
    }
}

async function loadMapAndOverlays() {
    clearAlert();
    const hourParam = el.useHourFilter.checked ? `&hour=${el.hourSlider.value}` : "";
    const mapUrl = `/map?lat=${state.lat}&lon=${state.lon}&radius=${state.radius}${hourParam}`;
    const overlaysUrl = `/overlays?lat=${state.lat}&lon=${state.lon}&radius=${state.radius}`;

    try {
        const [mapResp, ovResp] = await Promise.all([fetch(mapUrl), fetch(overlaysUrl)]);
        if (!mapResp.ok) throw new Error(`Harita verisi alınamadı (HTTP ${mapResp.status})`);
        if (!ovResp.ok) throw new Error(`Overlay verisi alınamadı (HTTP ${ovResp.status})`);

        state.lastSegmentsFC = await mapResp.json();
        state.lastOverlaysFC = await ovResp.json();
        renderStreets(state.lastSegmentsFC);
        renderOverlays(state.lastOverlaysFC);

        if ((state.lastSegmentsFC.features?.length ?? 0) === 0) {
            showAlert(
                "Bu alanda henüz kayıtlı sokak verisi yok. Veriyi çekmek için 'Bölgeyi Tara' butonuna basın.",
                "info"
            );
        }
    } catch (err) {
        showAlert(err.message, "error");
    }
}

function setProgress(visible, text = "", pct = 0) {
    if (!visible) {
        el.scanProgress.classList.remove("visible");
        return;
    }
    el.scanProgress.classList.add("visible");
    el.progressText.textContent = text;
    el.progressFill.style.width = `${pct}%`;
}

async function startScan() {
    clearAlert();
    if (state.pollTimer) {
        clearTimeout(state.pollTimer);
        state.pollTimer = null;
    }

    el.btnScan.disabled = true;
    setProgress(true, "H3 Resolution 10 önbelleği kontrol ediliyor...", 10);

    try {
        const resp = await fetch("/scan", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                lat: state.lat,
                lon: state.lon,
                radius: state.radius,
            }),
        });
        if (!resp.ok) {
            const errBody = await resp.json().catch(() => ({}));
            throw new Error(errBody.detail || `Tarama hatası (HTTP ${resp.status})`);
        }
        const data = await resp.json();

        if (data.status === "cached") {
            setProgress(true, `Önbellekten sunuldu (${data.cached_cells} H3 hücresi).`, 100);
            await loadMapAndOverlays();
            el.btnScan.disabled = false;
            setTimeout(() => setProgress(false), 1800);
            return;
        }

        pollJobStatus(data.job_id, data.missing_cells);
    } catch (err) {
        showAlert(err.message, "error");
        setProgress(false);
        el.btnScan.disabled = false;
    }
}

async function pollJobStatus(jobId, missingCells) {
    try {
        const resp = await fetch(`/status/${encodeURIComponent(jobId)}`);
        if (!resp.ok) throw new Error(`Durum sorgusu başarısız (HTTP ${resp.status})`);
        const st = await resp.json();

        const stageKey = st.stage || st.state;
        const pct = STAGE_PROGRESS[stageKey] ?? 30;
        const label =
            STAGE_LABELS[stageKey] ||
            `İşleniyor (${missingCells} eksik H3 hücresi) - ${st.state}...`;
        setProgress(true, label, pct);

        if (st.state === "SUCCESS") {
            await loadMapAndOverlays();
            el.btnScan.disabled = false;
            const segCount = st.result?.segments_scored ?? state.lastSegmentsFC?.features?.length ?? 0;
            showAlert(`Tarama tamamlandı: ${segCount} sokak segmenti skorlandı.`, "info");
            setTimeout(() => setProgress(false), 1500);
            return;
        }

        if (st.state === "FAILURE" || st.state === "REVOKED") {
            throw new Error(st.error || "Arka plan tarama görevi başarısız oldu.");
        }

        state.pollTimer = setTimeout(() => pollJobStatus(jobId, missingCells), 1200);
    } catch (err) {
        showAlert(err.message, "error");
        setProgress(false);
        el.btnScan.disabled = false;
    }
}

function updateWaypointUI() {
    el.wpAText.textContent = state.routeStart
        ? `${state.routeStart.lat.toFixed(5)}, ${state.routeStart.lon.toFixed(5)}`
        : "Seçilmedi";
    el.wpBText.textContent = state.routeEnd
        ? `${state.routeEnd.lat.toFixed(5)}, ${state.routeEnd.lon.toFixed(5)}`
        : "Seçilmedi";
    el.btnCalcRoute.disabled = !(state.routeStart && state.routeEnd);
}

function setRouteWaypoint(which, lat, lon) {
    const iconColor = which === "A" ? "#ffffff" : "#a855f7";
    const textColor = which === "A" ? "#000000" : "#ffffff";
    const markerIcon = L.divIcon({
        className: "",
        html: `<div style="width:22px;height:22px;border-radius:50%;background:${iconColor};color:${textColor};font-weight:800;font-size:12px;display:flex;align-items:center;justify-content:center;border:2px solid #000;box-shadow:0 2px 8px rgba(0,0,0,0.8);">${which}</div>`,
        iconSize: [22, 22],
        iconAnchor: [11, 11],
    });

    if (which === "A") {
        state.routeStart = { lat, lon };
        if (startMarker) waypointLayer.removeLayer(startMarker);
        startMarker = L.marker([lat, lon], { icon: markerIcon, draggable: true }).addTo(waypointLayer);
        startMarker.on("dragend", (e) => {
            const p = e.target.getLatLng();
            state.routeStart = { lat: p.lat, lon: p.lng };
            updateWaypointUI();
        });
    } else {
        state.routeEnd = { lat, lon };
        if (endMarker) waypointLayer.removeLayer(endMarker);
        endMarker = L.marker([lat, lon], { icon: markerIcon, draggable: true }).addTo(waypointLayer);
        endMarker.on("dragend", (e) => {
            const p = e.target.getLatLng();
            state.routeEnd = { lat: p.lat, lon: p.lng };
            updateWaypointUI();
        });
    }
    updateWaypointUI();
}

async function calculateGhostRoute() {
    if (!state.routeStart || !state.routeEnd) return;
    clearAlert();
    routeLayer.clearLayers();
    el.btnCalcRoute.disabled = true;
    el.routeSummary.textContent = "pgRouting pgr_dijkstra hesaplanıyor...";

    const pw = Number(el.privacyWeight.value);
    const url =
        `/route?start_lat=${state.routeStart.lat}&start_lon=${state.routeStart.lon}` +
        `&end_lat=${state.routeEnd.lat}&end_lon=${state.routeEnd.lon}&privacy_weight=${pw}`;

    try {
        const resp = await fetch(url);
        if (!resp.ok) {
            const errBody = await resp.json().catch(() => ({}));
            throw new Error(
                errBody.detail ||
                    "Rota bulunamadı. Lütfen önce bu bölgeyi 'Alan Tarama & Analiz' sekmesinden tarayın."
            );
        }

        const fc = await resp.json();
        const routeGeo = L.geoJSON(fc, {
            style: {
                color: "#a855f7",
                weight: 6.5,
                opacity: 0.95,
            },
        }).addTo(routeLayer);

        if (routeGeo.getBounds().isValid()) {
            map.fitBounds(routeGeo.getBounds(), { padding: [45, 45] });
        }

        const m = fc.metadata || {};
        el.routeSummary.innerHTML = `
            <div class="kv-list">
                <div class="kv-row"><span>Toplam Mesafe</span><span>${m.total_distance_m ?? "-"} m</span></div>
                <div class="kv-row"><span>Ağırlıklı Maliyet</span><span>${m.total_cost ?? "-"}</span></div>
                <div class="kv-row"><span>Segment Sayısı</span><span>${m.segment_count ?? "-"}</span></div>
                <div class="kv-row"><span>Ort. Ghost Score</span><span style="color:var(--emerald)">${m.avg_ghost_score ?? "-"}</span></div>
                <div class="kv-row"><span>Ort. Gözetim</span><span style="color:var(--crimson)">${m.avg_surveillance_score ?? "-"}</span></div>
                <div class="kv-row"><span>Ort. Aktiflik</span><span style="color:var(--amber)">${m.avg_activity_score ?? "-"}</span></div>
            </div>
        `;
    } catch (err) {
        showAlert(err.message, "error");
        el.routeSummary.textContent = err.message;
    } finally {
        el.btnCalcRoute.disabled = !(state.routeStart && state.routeEnd);
    }
}

function clearRoute() {
    state.routeStart = null;
    state.routeEnd = null;
    state.nextRoutePoint = "A";
    waypointLayer.clearLayers();
    routeLayer.clearLayers();
    startMarker = null;
    endMarker = null;
    updateWaypointUI();
    el.routeSummary.textContent =
        "Henüz rota hesaplanmadı. Not: Rota hesaplamadan önce bölgenin taranmış olması gerekir.";
    clearAlert();
}

// Event Listeners
document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        state.activeTab = btn.dataset.tab;
        document.getElementById(`tab-${state.activeTab}`).classList.add("active");
        if (state.activeTab === "settings") loadSettings();
    });
});

map.on("click", (e) => {
    const { lat, lng } = e.latlng;
    if (state.activeTab === "scan") {
        setScanCenter(lat, lng, false);
    } else if (state.activeTab === "route") {
        setRouteWaypoint(state.nextRoutePoint, lat, lng);
        state.nextRoutePoint = state.nextRoutePoint === "A" ? "B" : "A";
    }
});

el.btnCitySearch.addEventListener("click", searchCity);
el.citySearchInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
        e.preventDefault();
        searchCity();
    }
});

el.scanLat.addEventListener("change", () => {
    const v = parseFloat(el.scanLat.value);
    if (!Number.isNaN(v)) setScanCenter(v, state.lon, true);
});

el.scanLon.addEventListener("change", () => {
    const v = parseFloat(el.scanLon.value);
    if (!Number.isNaN(v)) setScanCenter(state.lat, v, true);
});

document.querySelectorAll(".chip-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
        el.searchResults.classList.remove("visible");
        const z = btn.dataset.zoom ? parseInt(btn.dataset.zoom, 10) : 15;
        setScanCenter(parseFloat(btn.dataset.lat), parseFloat(btn.dataset.lon), true, z);
        await loadMapAndOverlays();
    });
});

el.scanRadius.addEventListener("input", () => {
    state.radius = Number(el.scanRadius.value);
    el.radiusVal.textContent = `${state.radius} m`;
    updateScanCircle();
});

el.btnScan.addEventListener("click", startScan);
el.btnRefresh.addEventListener("click", loadMapAndOverlays);

el.metricSelect.addEventListener("change", () => {
    state.metric = el.metricSelect.value;
    updateLegend();
    renderStreets(state.lastSegmentsFC);
});

let hourDebounce = null;
el.useHourFilter.addEventListener("change", () => {
    el.hourSlider.disabled = !el.useHourFilter.checked;
    el.hourVal.textContent = el.useHourFilter.checked
        ? `${String(el.hourSlider.value).padStart(2, "0")}:00`
        : "Baz";
    if (state.lastSegmentsFC) loadMapAndOverlays();
});

el.hourSlider.addEventListener("input", () => {
    el.hourVal.textContent = `${String(el.hourSlider.value).padStart(2, "0")}:00`;
    if (hourDebounce) clearTimeout(hourDebounce);
    hourDebounce = setTimeout(() => {
        if (el.useHourFilter.checked && state.lastSegmentsFC) {
            loadMapAndOverlays();
        }
    }, 250);
});

[el.layerStreets, el.layerCameras, el.layerPois, el.layerCircle].forEach((chk) => {
    chk.addEventListener("change", () => {
        updateScanCircle();
        renderStreets(state.lastSegmentsFC);
        renderOverlays(state.lastOverlaysFC);
    });
});

el.privacyWeight.addEventListener("input", () => {
    el.privacyVal.textContent = Number(el.privacyWeight.value).toFixed(1);
});

el.btnTokenToggle.addEventListener("click", () => {
    const hidden = el.mapillaryToken.type === "password";
    el.mapillaryToken.type = hidden ? "text" : "password";
    el.btnTokenToggle.textContent = hidden ? "Gizle" : "Göster";
});

el.btnTokenSave.addEventListener("click", () => {
    const token = el.mapillaryToken.value.trim();
    if (!token) {
        showAlert("Önce bir jeton girin ya da mevcut jetonu kaldırın.", "error");
        return;
    }
    saveMapillaryToken(token);
});

el.btnTokenClear.addEventListener("click", () => saveMapillaryToken(""));

el.btnUrlCopy.addEventListener("click", async () => {
    try {
        await navigator.clipboard.writeText(el.mapillaryUrl.value);
        showAlert("Adres panoya kopyalandı.", "info");
    } catch (err) {
        // WebView without clipboard permission: leave the text selected so Ctrl+C works.
        el.mapillaryUrl.focus();
        el.mapillaryUrl.select();
        let copied = false;
        try {
            copied = document.execCommand("copy");
        } catch (e) {
            copied = false;
        }
        showAlert(copied ? "Adres panoya kopyalandı." : "Adres seçildi; Ctrl+C ile kopyalayabilirsiniz.", "info");
    }
});

el.btnCalcRoute.addEventListener("click", calculateGhostRoute);
el.btnClearRoute.addEventListener("click", clearRoute);

el.btnBasemap.addEventListener("click", () => {
    state.darkBasemap = !state.darkBasemap;
    if (state.darkBasemap) {
        el.mapDiv.classList.add("map-dark");
        el.btnBasemap.textContent = "Harita: Karanlık";
    } else {
        el.mapDiv.classList.remove("map-dark");
        el.btnBasemap.textContent = "Harita: Standart OSM";
    }
});

// Init
updateScanCircle();
updateLegend();
fetchHealth();
loadMapAndOverlays();
