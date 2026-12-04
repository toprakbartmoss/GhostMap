"""Native GTK3 + WebKit2 desktop window hosting the GhostMap interactive map UI."""

import os
import sys
import threading
import time
import urllib.request

# Prevent blank/crashed WebKit2 rendering on Wayland + NVIDIA GPUs
os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")

from gi.repository import Gdk, GLib, Gtk, WebKit2  # noqa: E402

API_HEALTH_URL = os.environ.get("GHOSTMAP_HEALTH_URL", "http://127.0.0.1:8000/health")
APP_URL = os.environ.get("GHOSTMAP_UI_URL", "http://127.0.0.1:8000/")

SPLASH_HTML = """<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8" />
<style>
  body {
    margin: 0;
    height: 100vh;
    background: #000000;
    color: #ffffff;
    font-family: "Inter", "Ubuntu", system-ui, sans-serif;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 14px;
  }
  .spinner {
    width: 38px;
    height: 38px;
    border: 3px solid rgba(255, 255, 255, 0.16);
    border-top-color: #ffffff;
    border-radius: 50%;
    animation: spin 0.9s linear infinite;
  }
  .title { font-size: 20px; font-weight: 700; letter-spacing: 0.4px; color: #ffffff; }
  .sub { font-size: 13px; color: #d4d4d8; }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
  <div class="spinner"></div>
  <div class="title">GhostMap Başlatılıyor...</div>
  <div class="sub">PostGIS, Redis, Celery ve harita motoruna bağlanılıyor.</div>
</body>
</html>
"""

ERROR_HTML = """<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8" />
<style>
  body {
    margin: 0;
    height: 100vh;
    background: #000000;
    color: #ffffff;
    font-family: "Inter", "Ubuntu", system-ui, sans-serif;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    padding: 32px;
    text-align: center;
    gap: 10px;
  }
  code {
    background: #111114;
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 0.16);
    padding: 6px 10px;
    border-radius: 6px;
  }
</style>
</head>
<body>
  <h2>GhostMap API Başlatılamadı</h2>
  <p>Arka plan API servisi 30 saniye içinde yanıt vermedi.</p>
  <p>Ayrıntılar için <code>logs/api.log</code> ve <code>logs/celery.log</code> dosyalarını kontrol edin.</p>
</body>
</html>
"""


def _wait_for_backend(webview: WebKit2.WebView, stop_event: threading.Event) -> None:
    """Poll FastAPI /health in background and switch WebView to APP_URL once ready."""
    deadline = time.monotonic() + 30.0
    while not stop_event.is_set() and time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(API_HEALTH_URL, timeout=1.5) as resp:
                if resp.status == 200:
                    fresh_url = f"{APP_URL}?v={int(time.time())}"
                    GLib.idle_add(webview.load_uri, fresh_url)
                    return
        except Exception:
            pass
        time.sleep(0.4)

    if not stop_event.is_set():
        GLib.idle_add(webview.load_html, ERROR_HTML, "http://127.0.0.1:8000/")


def run_desktop_app() -> int:
    """Launch the native GTK3 + WebKit2 GhostMap desktop window."""
    gtk_settings = Gtk.Settings.get_default()
    if gtk_settings is not None:
        gtk_settings.set_property("gtk-application-prefer-dark-theme", True)

    window = Gtk.Window(title="GhostMap — Mekânsal Aktiflik & Gözetim Kör Noktası Motoru")
    window.set_default_size(1360, 860)
    window.set_position(Gtk.WindowPosition.CENTER)

    rgba = Gdk.RGBA(0.0, 0.0, 0.0, 1.0)
    webview = WebKit2.WebView()
    ctx = webview.get_context()
    ctx.set_cache_model(WebKit2.CacheModel.DOCUMENT_VIEWER)
    ctx.clear_cache()
    webview.set_background_color(rgba)
    ws = webview.get_settings()
    ws.set_enable_developer_extras(True)

    webview.load_html(SPLASH_HTML, "http://127.0.0.1:8000/")
    window.add(webview)

    stop_event = threading.Event()

    def _on_destroy(_widget: Gtk.Widget) -> None:
        stop_event.set()
        Gtk.main_quit()

    window.connect("destroy", _on_destroy)
    window.show_all()

    poller = threading.Thread(
        target=_wait_for_backend,
        args=(webview, stop_event),
        daemon=True,
    )
    poller.start()

    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(run_desktop_app())
