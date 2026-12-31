#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

mkdir -p "$SCRIPT_DIR/logs"
if [[ -t 1 ]]; then
    exec > >(tee -a "$SCRIPT_DIR/logs/launcher.log") 2>&1
else
    exec >>"$SCRIPT_DIR/logs/launcher.log" 2>&1
fi

export WEBKIT_DISABLE_DMABUF_RENDERER="${WEBKIT_DISABLE_DMABUF_RENDERER:-1}"

CELERY_PID=""
API_PID=""
VENV_PY="$SCRIPT_DIR/.venv/bin/python"

show_error_dialog() {
    local msg="$1"
    if [[ -n "${DISPLAY:-}" ]] && [[ -x "$VENV_PY" ]]; then
        "$VENV_PY" - "$msg" <<'PYEOF' >/dev/null 2>&1 || true
import sys
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

dialog = Gtk.MessageDialog(
    flags=0,
    message_type=Gtk.MessageType.ERROR,
    buttons=Gtk.ButtonsType.OK,
    text="GhostMap Baslatilamadi",
)
dialog.format_secondary_text(sys.argv[1])
dialog.run()
dialog.destroy()
PYEOF
    fi
}

cleanup() {
    if [[ -n "$API_PID" ]] && kill -0 "$API_PID" 2>/dev/null; then
        echo "[GhostMap] FastAPI durduruluyor (PID: $API_PID)..."
        kill "$API_PID" 2>/dev/null || true
        wait "$API_PID" 2>/dev/null || true
    fi
    if [[ -n "$CELERY_PID" ]] && kill -0 "$CELERY_PID" 2>/dev/null; then
        echo "[GhostMap] Celery worker durduruluyor (PID: $CELERY_PID)..."
        kill "$CELERY_PID" 2>/dev/null || true
        wait "$CELERY_PID" 2>/dev/null || true
    fi
}

on_error() {
    local exit_code=$?
    local msg="Baslatma sirasinda hata olustu (cikis kodu: $exit_code). Ayrıntılar icin logs/launcher.log dosyasina bakin."
    echo ""
    echo "[GhostMap] $msg"
    show_error_dialog "$msg"
    if [[ -t 0 ]]; then
        read -rp "Kapatmak icin Enter'a basin..." _
    fi
    exit "$exit_code"
}

trap cleanup EXIT INT TERM
trap on_error ERR

echo "=================================================="
echo "  GhostMap - Masaustu Uygulamasi Baslatiliyor"
echo "=================================================="

# 1. .env dosyasini hazirla
if [[ ! -f "$SCRIPT_DIR/.env" ]]; then
    cp "$SCRIPT_DIR/.env.example" "$SCRIPT_DIR/.env"
    echo "[GhostMap] .env bulunamadi, .env.example kopyalandi."
fi

set -a
# shellcheck disable=SC1091
source "$SCRIPT_DIR/.env"
set +a

POSTGRES_USER="${POSTGRES_USER:-ghostmap}"
POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-ghostmap}"
POSTGRES_DB="${POSTGRES_DB:-ghostmap}"
POSTGRES_PORT="${POSTGRES_PORT:-5432}"

# 2. Sanal ortam kontrolu
if [[ ! -x "$VENV_PY" ]]; then
    echo "[GhostMap] HATA: .venv/bin/python bulunamadi."
    exit 1
fi

# 3. Docker servislerini (PostGIS + pgRouting & Redis) baslat
if ! command -v docker >/dev/null 2>&1; then
    echo "[GhostMap] HATA: Docker kurulu degil veya PATH uzerinde bulunamadi."
    exit 1
fi

if docker compose version >/dev/null 2>&1; then
    echo "[GhostMap] 'docker compose up -d' ile veritabani ve Redis baslatiliyor..."
    docker compose up -d
elif command -v docker-compose >/dev/null 2>&1; then
    echo "[GhostMap] 'docker-compose up -d' ile veritabani ve Redis baslatiliyor..."
    docker-compose up -d
else
    docker network inspect ghostmap-net >/dev/null 2>&1 || docker network create ghostmap-net >/dev/null

    if ! docker image inspect ghostmap-postgis:latest >/dev/null 2>&1; then
        echo "[GhostMap] PostGIS + pgRouting imaji olusturuluyor..."
        docker build -t ghostmap-postgis:latest "$SCRIPT_DIR/docker/postgis"
    fi

    if docker ps -a --format '{{.Names}}' | grep -qx 'ghostmap-postgis'; then
        docker start ghostmap-postgis >/dev/null
    else
        docker run -d \
            --name ghostmap-postgis \
            --network ghostmap-net \
            --restart unless-stopped \
            -e POSTGRES_USER="$POSTGRES_USER" \
            -e POSTGRES_PASSWORD="$POSTGRES_PASSWORD" \
            -e POSTGRES_DB="$POSTGRES_DB" \
            -p "${POSTGRES_PORT}:5432" \
            -v ghostmap_pgdata:/var/lib/postgresql/data \
            -v "$SCRIPT_DIR/docker/postgis/init.sql:/docker-entrypoint-initdb.d/01_init.sql:ro" \
            ghostmap-postgis:latest >/dev/null
    fi

    if docker ps -a --format '{{.Names}}' | grep -qx 'ghostmap-redis'; then
        docker start ghostmap-redis >/dev/null
    else
        docker run -d \
            --name ghostmap-redis \
            --network ghostmap-net \
            --restart unless-stopped \
            -p 6379:6379 \
            redis:7-alpine >/dev/null
    fi
fi

# 4. PostGIS ve Redis hazir olana kadar bekle (max 60s)
echo "[GhostMap] PostGIS ve Redis saglik kontrolu bekleniyor..."
for i in $(seq 1 30); do
    PG_OK=0
    REDIS_OK=0
    if docker exec ghostmap-postgis pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
        PG_OK=1
    fi
    if docker exec ghostmap-redis redis-cli ping 2>/dev/null | grep -q "PONG"; then
        REDIS_OK=1
    fi
    if [[ "$PG_OK" -eq 1 && "$REDIS_OK" -eq 1 ]]; then
        echo "[GhostMap] PostGIS ve Redis hazir."
        break
    fi
    if [[ "$i" -eq 30 ]]; then
        echo "[GhostMap] HATA: PostGIS veya Redis 60 saniye icinde hazir olmadi."
        exit 1
    fi
    sleep 2
done

# Sema guncellemeleri (idempotent): init.sql yalnizca bos veritabaninda kendiliginden calisir
docker exec -i ghostmap-postgis psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    <"$SCRIPT_DIR/docker/postgis/init.sql"

# Arayuzden degistirilen ayarlar .env'den okunur; disa aktarilan eski degerler onlari golgelemesin
FRESH_ENV=(env -u MAPILLARY_TOKEN -u UI_LANGUAGE)

# 5. Celery worker'i arka planda baslat
echo "[GhostMap] Celery worker baslatiliyor (log: logs/celery.log)..."
"${FRESH_ENV[@]}" "$VENV_PY" -c "import sys; from celery.__main__ import main; sys.exit(main())" \
    -A app.workers.celery_app worker --loglevel=info --concurrency=4 \
    >"$SCRIPT_DIR/logs/celery.log" 2>&1 &
CELERY_PID=$!

# 6. FastAPI sunucusunu arka planda baslat
echo "[GhostMap] FastAPI baslatiliyor (log: logs/api.log)..."
"${FRESH_ENV[@]}" "$VENV_PY" -m uvicorn app.api.main:app --host 127.0.0.1 --port 8000 \
    >"$SCRIPT_DIR/logs/api.log" 2>&1 &
API_PID=$!

# 7. Native GTK3 + WebKit2 Masaustu Penceresini ac (pencere kapaninca cleanup calisir)
echo "[GhostMap] Masaustu penceresi aciliyor..."
"$VENV_PY" -m app.desktop.main
