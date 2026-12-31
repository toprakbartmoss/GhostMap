/* GhostMap Interactive Tactical GIS Frontend */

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
    apiOnline: null, // null until /health answers
    mapillaryEnabled: null,
    mapillaryHint: null,
    settingsFailed: false,
    langChosen: false, // user clicked EN/TR: a late GET /settings must not override it
    freshness: null, // last GET /cache body
    selectedSegment: null,
    route: { status: "idle", meta: null, error: null },
    alert: null, // { msg: () => string, kind }
    progress: null, // () => string
};

// Elements
const el = {
    apiState: document.getElementById("api-state"),
    mapillaryChip: document.getElementById("mapillary-chip"),
    freshness: document.getElementById("freshness"),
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

// Alerts and progress take a function so they can be re-rendered when the language changes.
function showAlert(msg, kind = "info") {
    state.alert = { msg: typeof msg === "function" ? msg : () => msg, kind };
    renderAlert();
}

function renderAlert() {
    el.alertBanner.textContent = state.alert ? state.alert.msg() : "";
    el.alertBanner.className = state.alert ? `alert-banner visible ${state.alert.kind}` : "alert-banner";
}

function clearAlert() {
    state.alert = null;
    renderAlert();
}

// API and OSM text must be escaped before it goes into innerHTML.
function esc(value) {
    return String(value).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

function kvList(rows) {
    return `<div class="kv-list">${rows
        .map(([key, value, color]) =>
            `<div class="kv-row"><span>${esc(t(key))}</span><span${color ? ` style="color:var(--${color})"` : ""}>${esc(value)}</span></div>`)
        .join("")}</div>`;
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
        color: "#E8EEF7",
        fillColor: "#E8EEF7",
        fillOpacity: 1,
        weight: 2,
    }).bindTooltip(t("scan_center"));

    radiusCircle = L.circle([state.lat, state.lon], {
        radius: state.radius,
        color: "#E8EEF7",
        weight: 1.5,
        dashArray: "6 5",
        fillColor: "#E8EEF7",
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
    scheduleFreshness();
    if (pan) {
        map.setView([state.lat, state.lon], zoom ?? Math.max(map.getZoom(), 15));
    }
}

function updateLegend() {
    const [title, low, high, inverted] = {
        ghost_score: ["legend_ghost", "legend_watched", "legend_blind", false],
        surveillance_score: ["legend_surveillance", "legend_low", "legend_dense", true],
        activity_score: ["legend_activity", "legend_quiet", "legend_busy", true],
    }[state.metric];
    el.legendTitle.textContent = t(title);
    el.legendBar.className = inverted ? "legend-bar inverted" : "legend-bar";
    el.legendLow.textContent = t(low);
    el.legendHigh.textContent = t(high);
}

function renderInspector() {
    const p = state.selectedSegment;
    el.segmentInspector.innerHTML = p
        ? kvList([
            ["segment_id", p.way_id],
            ["road_class", p.highway_type],
            ["lit", p.lit ?? t("lit_unknown")],
            ["ghost_score", p.ghost_score, "emerald"],
            ["surveillance_score", p.surveillance_score, "crimson"],
            ["activity_score", p.activity_score, "amber"],
            ["confidence", p.confidence_level],
        ])
        : `<p class="hint">${esc(t("segment_empty"))}</p>`;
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
                `<strong>${esc(t("road_title", { id: p.way_id }))}</strong> (${esc(p.highway_type)})<br>` +
                `${esc(t("ghost_score"))}: <b>${esc(p.ghost_score)}</b><br>` +
                `${esc(t("surveillance_score"))}: <b>${esc(p.surveillance_score)}</b><br>` +
                `${esc(t("activity_score"))}: <b>${esc(p.activity_score)}</b><br>` +
                `${esc(t("lit"))}: ${esc(p.lit ?? t("lit_unknown"))}`
            );
            layer.on("click", (e) => {
                L.DomEvent.stopPropagation(e);
                state.selectedSegment = p;
                renderInspector();
            });
        },
    }).addTo(streetsLayer);
}

function sourceName(source) {
    return ["osm", "mapillary", "mapillary_cv"].includes(source) ? t(`source_name_${source}`) : source;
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
                    `<strong>${esc(t("camera"))}</strong><br>` +
                    `${esc(t("source"))}: ${esc(sourceName(p.source))}<br>` +
                    `${esc(t("type"))}: ${esc(p.camera_type)}<br>` +
                    `${esc(t("confidence"))}: ${esc(p.confidence)}`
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
                    `<strong>${esc(t("poi"))}: ${esc(p.category)}</strong><br>${esc(t("weight"))}: ${esc(p.weight)}`
                )
                .addTo(poisLayer);
        }
    }
}

function renderSources() {
    el.apiState.textContent =
        state.apiOnline === null ? "" : t(state.apiOnline ? "api_ready" : "api_offline");
    el.apiState.className = `api-state${state.apiOnline === false ? " offline" : ""}`;

    const on = state.mapillaryEnabled;
    el.mapillaryChip.textContent =
        on === null ? "Mapillary" : t(on ? "source_mapillary_on" : "source_mapillary_off");
    el.mapillaryChip.title = on === null ? "" : t(on ? "source_mapillary_on_title" : "source_mapillary_off_title");
    el.mapillaryChip.className = `chip${on ? " on" : ""}`;

    el.mapillaryStatus.className = `chip${on ? " on" : ""}`;
    el.mapillaryStatus.textContent = state.settingsFailed
        ? t("mapillary_unreadable")
        : on === null
            ? "…"
            : on
                ? t("mapillary_on", { hint: state.mapillaryHint || "" }).trim()
                : t("mapillary_off");
}

async function fetchHealth() {
    try {
        const resp = await fetch("/health");
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        state.apiOnline = true;
        state.mapillaryEnabled = Boolean(data.mapillary_enabled);
    } catch (err) {
        state.apiOnline = false;
    }
    renderSources();
}

function applySettings(data) {
    state.settingsFailed = false;
    state.mapillaryEnabled = Boolean(data.mapillary_enabled);
    state.mapillaryHint = data.mapillary_token_hint;
    renderSources();
}

async function loadSettings() {
    try {
        const resp = await fetch("/settings");
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        applySettings(data);
        if (!state.langChosen && data.language && data.language !== currentLang) {
            setLanguage(data.language);
        }
    } catch (err) {
        state.settingsFailed = true;
        renderSources();
    }
}

// Re-render everything, static and dynamic, in the given language.
function setLanguage(lang) {
    applyI18n(lang);
    document.querySelectorAll(".lang-btn").forEach((b) => b.classList.toggle("active", b.dataset.lang === currentLang));
    const zoomButtons = [["zoom_in", ".leaflet-control-zoom-in"], ["zoom_out", ".leaflet-control-zoom-out"]];
    zoomButtons.forEach(([key, selector]) => {
        const node = document.querySelector(selector);
        if (node) {
            node.title = t(key);
            node.setAttribute("aria-label", t(key));
        }
    });
    el.btnTokenToggle.textContent = t(el.mapillaryToken.type === "password" ? "show" : "hide");
    el.btnBasemap.textContent = t(state.darkBasemap ? "map_dark" : "map_standard");
    renderSources();
    renderHour();
    updateLegend();
    updateScanCircle();
    renderStreets(state.lastSegmentsFC);
    renderOverlays(state.lastOverlaysFC);
    renderInspector();
    updateWaypointUI();
    renderRouteSummary();
    renderFreshness();
    renderProgressText();
    renderAlert();
}

async function chooseLanguage(lang) {
    state.langChosen = true;
    setLanguage(lang);
    try {
        await fetch("/settings/language", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ language: currentLang }),
        });
    } catch (err) {
        // The UI has already switched; the choice just is not remembered.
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
            const detail = typeof data.detail === "string" ? data.detail : null;
            showAlert(() => detail || t("token_bad"), "error");
            return;
        }
        el.mapillaryToken.value = "";
        applySettings(data);
        showAlert(data.message, "info");
        updateFreshness(); // a token changes which cells count as saved
    } catch (err) {
        showAlert(() => t("token_unreachable"), "error");
    } finally {
        el.btnTokenSave.disabled = el.btnTokenClear.disabled = false;
    }
}

// -- Freshness of the saved data for the current circle
let freshnessTimer = null;
let freshnessRequest = 0;

function scheduleFreshness() {
    clearTimeout(freshnessTimer);
    freshnessRequest++;
    state.freshness = null;
    renderFreshness();
    freshnessTimer = setTimeout(updateFreshness, 300);
}

async function updateFreshness() {
    const request = ++freshnessRequest;
    let data = null;
    try {
        const resp = await fetch(`/cache?lat=${state.lat}&lon=${state.lon}&radius=${state.radius}`);
        if (resp.ok) data = await resp.json();
    } catch (err) {
        data = null;
    }
    if (request !== freshnessRequest) return; // the circle moved meanwhile
    state.freshness = data;
    renderFreshness();
}

function renderFreshness() {
    const c = state.freshness;
    let text = "";
    if (c && c.total_cells > 0) {
        if (c.valid_cells >= c.total_cells) {
            // A timestamp without a zone is UTC.
            const iso = /(Z|[+-]\d\d:?\d\d)$/.test(c.expires_at) ? c.expires_at : `${c.expires_at}Z`;
            const hours = Math.floor((Date.parse(iso) - Date.now()) / 3600000);
            text = hours >= 1 ? t("fresh_valid", { hours }) : t("fresh_soon");
        } else if (c.valid_cells > 0) {
            text = t("fresh_partial", { valid: c.valid_cells, total: c.total_cells });
        } else {
            text = t("fresh_none", { hours: c.ttl_hours });
        }
    }
    el.freshness.textContent = text;
}

// Errors carry either the server's (already localised) detail or a translatable key.
function apiError(detail, key, vars) {
    const err = new Error(typeof detail === "string" ? detail : key);
    err.msg = typeof detail === "string" ? () => detail : () => t(key, vars);
    return err;
}

function showError(err) {
    showAlert(err.msg || err.message, "error");
}

async function searchCity() {
    const query = el.citySearchInput.value.trim();
    if (query.length < 2) {
        showAlert(() => t("search_short"), "error");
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
            throw apiError(errBody.detail, "search_failed", { status: resp.status });
        }
        const items = await resp.json();
        if (!items || items.length === 0) {
            showAlert(() => t("search_none", { query }), "info");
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
        showError(err);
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
        if (!mapResp.ok) throw apiError(null, "map_error", { status: mapResp.status });
        if (!ovResp.ok) throw apiError(null, "overlay_error", { status: ovResp.status });

        state.lastSegmentsFC = await mapResp.json();
        state.lastOverlaysFC = await ovResp.json();
        renderStreets(state.lastSegmentsFC);
        renderOverlays(state.lastOverlaysFC);

        if ((state.lastSegmentsFC.features?.length ?? 0) === 0) {
            showAlert(() => t("area_empty"), "info");
        }
    } catch (err) {
        showError(err);
    }
}

function setProgress(visible, text = null, pct = 0) {
    state.progress = visible ? text : null;
    el.scanProgress.classList.toggle("visible", visible);
    if (!visible) return;
    renderProgressText();
    el.progressFill.style.width = `${pct}%`;
}

function renderProgressText() {
    el.progressText.textContent = state.progress ? state.progress() : "";
}

async function startScan() {
    clearAlert();
    if (state.pollTimer) {
        clearTimeout(state.pollTimer);
        state.pollTimer = null;
    }

    el.btnScan.disabled = true;
    setProgress(true, () => t("progress_checking"), 10);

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
            throw apiError(errBody.detail, "scan_error", { status: resp.status });
        }
        const data = await resp.json();

        if (data.status === "cached") {
            const message = () => t("scan_cached", { total: data.cached_cells });
            setProgress(true, message, 100);
            await loadMapAndOverlays();
            showAlert(message, "info");
            updateFreshness();
            el.btnScan.disabled = false;
            setTimeout(() => setProgress(false), 1800);
            return;
        }

        pollJobStatus(data.job_id, { cached: data.cached_cells, missing: data.missing_cells });
    } catch (err) {
        showError(err);
        setProgress(false);
        el.btnScan.disabled = false;
    }
}

function showScanResult(result, cells) {
    const segments = result.segments_scored ?? state.lastSegmentsFC?.features?.length ?? 0;
    const warn = result.mapillary_status === "failed" || result.osm_complete === false;
    showAlert(() => {
        const lines = [
            t("scan_done", { segments }),
            t("scan_split", { cached: cells.cached, fetched: cells.missing }),
        ];
        if (result.mapillary_status === "ok") {
            lines.push(t("scan_mapillary_ok", {
                cameras: result.mapillary_cameras ?? 0,
                lights: result.street_lights ?? 0,
            }));
        }
        if (result.mapillary_status === "failed") lines.push(t("scan_mapillary_failed"));
        if (result.osm_complete === false) lines.push(t("scan_osm_incomplete"));
        return lines.join("\n");
    }, warn ? "warn" : "info");
}

async function pollJobStatus(jobId, cells) {
    try {
        const resp = await fetch(`/status/${encodeURIComponent(jobId)}`);
        if (!resp.ok) throw apiError(null, "status_error", { status: resp.status });
        const st = await resp.json();

        const stageKey = st.stage || st.state;
        const pct = STAGE_PROGRESS[stageKey] ?? 30;
        const labelKey = I18N.en[`stage_${stageKey}`] ? `stage_${stageKey}` : "stage_working";
        setProgress(true, () => `${t(labelKey)}\n${t("progress_split", cells)}`, pct);

        if (st.state === "SUCCESS") {
            await loadMapAndOverlays();
            el.btnScan.disabled = false;
            showScanResult(st.result || {}, cells);
            updateFreshness();
            setTimeout(() => setProgress(false), 1500);
            return;
        }

        if (st.state === "FAILURE" || st.state === "REVOKED") {
            throw apiError(st.error || null, "job_failed");
        }

        state.pollTimer = setTimeout(() => pollJobStatus(jobId, cells), 1200);
    } catch (err) {
        showError(err);
        setProgress(false);
        el.btnScan.disabled = false;
    }
}

function updateWaypointUI() {
    el.wpAText.textContent = state.routeStart
        ? `${state.routeStart.lat.toFixed(5)}, ${state.routeStart.lon.toFixed(5)}`
        : t("not_set");
    el.wpBText.textContent = state.routeEnd
        ? `${state.routeEnd.lat.toFixed(5)}, ${state.routeEnd.lon.toFixed(5)}`
        : t("not_set");
    el.btnCalcRoute.disabled = !(state.routeStart && state.routeEnd);
}

function setRouteWaypoint(which, lat, lon) {
    const markerIcon = L.divIcon({
        className: "",
        html: `<div class="waypoint-pin ${which.toLowerCase()}">${which}</div>`,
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

function renderRouteSummary() {
    const { status, meta: m, error } = state.route;
    if (status === "done") {
        el.routeSummary.innerHTML = kvList([
            ["route_distance", `${m.total_distance_m ?? "-"} m`],
            ["route_cost", m.total_cost ?? "-"],
            ["route_segments", m.segment_count ?? "-"],
            ["avg_ghost", m.avg_ghost_score ?? "-", "emerald"],
            ["avg_surveillance", m.avg_surveillance_score ?? "-", "crimson"],
            ["avg_activity", m.avg_activity_score ?? "-", "amber"],
        ]);
        return;
    }
    const text = status === "error" ? error() : t(status === "computing" ? "route_computing" : "route_idle");
    el.routeSummary.innerHTML = `<p class="hint">${esc(text)}</p>`;
}

async function calculateGhostRoute() {
    if (!state.routeStart || !state.routeEnd) return;
    clearAlert();
    routeLayer.clearLayers();
    el.btnCalcRoute.disabled = true;
    state.route = { status: "computing" };
    renderRouteSummary();

    const pw = Number(el.privacyWeight.value);
    const url =
        `/route?start_lat=${state.routeStart.lat}&start_lon=${state.routeStart.lon}` +
        `&end_lat=${state.routeEnd.lat}&end_lon=${state.routeEnd.lon}&privacy_weight=${pw}`;

    try {
        const resp = await fetch(url);
        if (!resp.ok) {
            const errBody = await resp.json().catch(() => ({}));
            throw apiError(errBody.detail, "route_not_found");
        }

        const fc = await resp.json();
        const routeGeo = L.geoJSON(fc, {
            style: {
                color: "#A78BFA",
                weight: 6.5,
                opacity: 0.95,
            },
        }).addTo(routeLayer);

        if (routeGeo.getBounds().isValid()) {
            map.fitBounds(routeGeo.getBounds(), { padding: [45, 45] });
        }

        state.route = { status: "done", meta: fc.metadata || {} };
        renderRouteSummary();
    } catch (err) {
        showError(err);
        state.route = { status: "error", error: err.msg || (() => err.message) };
        renderRouteSummary();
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
    state.route = { status: "idle" };
    renderRouteSummary();
    clearAlert();
}

// Event Listeners
document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        state.activeTab = btn.dataset.tab;
        el.mapDiv.classList.toggle("picking-route", state.activeTab === "route");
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
    scheduleFreshness();
});

el.btnScan.addEventListener("click", startScan);
el.btnRefresh.addEventListener("click", loadMapAndOverlays);

document.querySelectorAll("#metric-switch .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
        document.querySelectorAll("#metric-switch .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        state.metric = btn.dataset.metric;
        updateLegend();
        renderStreets(state.lastSegmentsFC);
    });
});

document.querySelectorAll(".lang-btn").forEach((btn) => {
    btn.addEventListener("click", () => chooseLanguage(btn.dataset.lang));
});

el.mapillaryChip.addEventListener("click", () => {
    if (!state.mapillaryEnabled) document.querySelector('.tab-btn[data-tab="settings"]').click();
});

function fillSlider(input) {
    const pct = ((input.value - input.min) / (input.max - input.min)) * 100;
    input.style.setProperty("--fill", `${pct}%`);
}

document.querySelectorAll('input[type="range"]').forEach((input) => {
    fillSlider(input);
    input.addEventListener("input", () => fillSlider(input));
});

function renderHour() {
    el.hourVal.textContent = el.useHourFilter.checked
        ? `${String(el.hourSlider.value).padStart(2, "0")}:00`
        : t("hour_base");
}

let hourDebounce = null;
el.useHourFilter.addEventListener("change", () => {
    el.hourSlider.disabled = !el.useHourFilter.checked;
    renderHour();
    if (state.lastSegmentsFC) loadMapAndOverlays();
});

el.hourSlider.addEventListener("input", () => {
    renderHour();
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
    el.btnTokenToggle.textContent = t(hidden ? "hide" : "show");
});

el.btnTokenSave.addEventListener("click", () => {
    const token = el.mapillaryToken.value.trim();
    if (!token) {
        showAlert(() => t("token_empty"), "error");
        return;
    }
    saveMapillaryToken(token);
});

el.btnTokenClear.addEventListener("click", () => saveMapillaryToken(""));

el.btnUrlCopy.addEventListener("click", async () => {
    try {
        await navigator.clipboard.writeText(el.mapillaryUrl.value);
        showAlert(() => t("copied"), "info");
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
        showAlert(() => t(copied ? "copied" : "copy_manual"), "info");
    }
});

el.btnCalcRoute.addEventListener("click", calculateGhostRoute);
el.btnClearRoute.addEventListener("click", clearRoute);

el.btnBasemap.addEventListener("click", () => {
    state.darkBasemap = !state.darkBasemap;
    el.mapDiv.classList.toggle("map-dark", state.darkBasemap);
    el.btnBasemap.textContent = t(state.darkBasemap ? "map_dark" : "map_standard");
});

// Init
setLanguage("en");
loadSettings().then(fetchHealth);
loadMapAndOverlays();
updateFreshness();
