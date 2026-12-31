"""Native GTK3 + WebKit2 desktop window hosting the GhostMap interactive map UI."""

import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

# Prevent blank/crashed WebKit2 rendering on Wayland + NVIDIA GPUs
os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")

from gi.repository import Gdk, GLib, Gtk, WebKit2  # noqa: E402

API_HEALTH_URL = os.environ.get("GHOSTMAP_HEALTH_URL", "http://127.0.0.1:8000/health")
APP_URL = os.environ.get("GHOSTMAP_UI_URL", "http://127.0.0.1:8000/")

SPLASH_PATH = Path(__file__).resolve().parents[1] / "static" / "splash.html"
SPLASH_MIN_SECONDS = 1.5
# Longer than a first run can take (initdb 120 s + server start 60 s + Redis 20 s + API 90 s).
HEALTH_TIMEOUT = 300.0

TEXTS = {
    "en": {
        "title": "GhostMap: spatial activity and surveillance blind spots",
        "starting": "Starting local services…",
        "error_title": "The GhostMap API did not start",
        "error_body": "The background API service did not respond in time.",
        "error_logs": "Check {api} and {celery} for details.",
    },
    "tr": {
        "title": "GhostMap: mekânsal aktiflik ve gözetim kör noktaları",
        "starting": "Yerel servisler başlatılıyor…",
        "error_title": "GhostMap API başlatılamadı",
        "error_body": "Arka plan API servisi zamanında yanıt vermedi.",
        "error_logs": "Ayrıntılar için {api} ve {celery} dosyalarına bakın.",
    },
}

ERROR_HTML = """<!DOCTYPE html>
<html lang="__LANG__">
<head>
<meta charset="UTF-8" />
<style>
  body {
    margin: 0;
    height: 100vh;
    background: #0B1020;
    color: #E8EEF7;
    font-family: system-ui, "Ubuntu", sans-serif;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    padding: 32px;
    text-align: center;
    gap: 10px;
  }
  code {
    background: #161E38;
    padding: 2px 6px;
    border-radius: 6px;
  }
</style>
</head>
<body>
  <h2>__TITLE__</h2>
  <p>__BODY__</p>
  <p>__LOGS__</p>
</body>
</html>
"""


def _splash_html(lang: str) -> str:
    html = SPLASH_PATH.read_text(encoding="utf-8")
    return html.replace("__LANG__", lang).replace("__TEXT__", TEXTS[lang]["starting"])


def _error_html(lang: str) -> str:
    texts = TEXTS[lang]
    logs = texts["error_logs"].format(api="<code>logs/api.log</code>", celery="<code>logs/celery.log</code>")
    return (ERROR_HTML.replace("__LANG__", lang).replace("__TITLE__", texts["error_title"])
            .replace("__BODY__", texts["error_body"]).replace("__LOGS__", logs))


def _wait_for_backend(webview: WebKit2.WebView, stop_event: threading.Event, lang: str) -> None:
    """Poll FastAPI /health in background and switch WebView to APP_URL once ready."""
    started = time.monotonic()
    while not stop_event.is_set() and time.monotonic() < started + HEALTH_TIMEOUT:
        try:
            with urllib.request.urlopen(API_HEALTH_URL, timeout=1.5) as resp:
                if resp.status == 200:
                    # Keep the splash on screen long enough to be seen; the page fades itself in.
                    stop_event.wait(max(0.0, started + SPLASH_MIN_SECONDS - time.monotonic()))
                    fresh_url = f"{APP_URL}?v={int(time.time())}"
                    GLib.idle_add(webview.load_uri, fresh_url)
                    return
        except Exception:
            pass
        time.sleep(0.4)

    if not stop_event.is_set():
        GLib.idle_add(webview.load_html, _error_html(lang), "http://127.0.0.1:8000/")


def run_desktop_app(lang: str | None = None) -> int:
    """Launch the native GTK3 + WebKit2 GhostMap desktop window."""
    lang = lang or os.environ.get("UI_LANGUAGE", "en")
    if lang not in TEXTS:
        lang = "en"
    gtk_settings = Gtk.Settings.get_default()
    if gtk_settings is not None:
        gtk_settings.set_property("gtk-application-prefer-dark-theme", True)

    window = Gtk.Window(title=TEXTS[lang]["title"])
    window.set_default_size(1360, 860)
    window.set_position(Gtk.WindowPosition.CENTER)

    rgba = Gdk.RGBA(11 / 255, 16 / 255, 32 / 255, 1.0)  # #0B1020
    webview = WebKit2.WebView()
    ctx = webview.get_context()
    ctx.set_cache_model(WebKit2.CacheModel.DOCUMENT_VIEWER)
    ctx.clear_cache()
    webview.set_background_color(rgba)
    ws = webview.get_settings()
    ws.set_enable_developer_extras(True)

    webview.load_html(_splash_html(lang), "http://127.0.0.1:8000/")

    # Follow the page title, so switching the language in the UI renames the window too.
    def _on_title(view: WebKit2.WebView, _param: object) -> None:
        title = view.get_title()
        if title and title != "GhostMap":
            window.set_title(title)

    webview.connect("notify::title", _on_title)
    window.add(webview)

    stop_event = threading.Event()

    def _on_destroy(_widget: Gtk.Widget) -> None:
        stop_event.set()
        Gtk.main_quit()

    destroy_handler = window.connect("destroy", _on_destroy)
    window.show_all()

    poller = threading.Thread(
        target=_wait_for_backend,
        args=(webview, stop_event, lang),
        daemon=True,
    )
    poller.start()

    Gtk.main()
    if not stop_event.is_set():  # quit from outside (signal, failed boot): close the window too
        stop_event.set()
        window.disconnect(destroy_handler)
        window.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(run_desktop_app())
