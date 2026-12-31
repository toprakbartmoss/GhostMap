"""GhostMap launcher: starts PostgreSQL, Redis, Celery and the API, then the desktop window.

Runs with the system python3 (stdlib only; gi is imported lazily and only for the
GUI). Every service is private to the user, bound to 127.0.0.1 on a fixed
high port, and stopped again on exit.
"""

import argparse
import ctypes
import fcntl
import json
import logging
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import quote

PREFIX = Path(os.environ.get("GHOSTMAP_PREFIX", "/opt/ghostmap"))
PG_BIN = Path("/usr/lib/postgresql/18/bin")
PG_PORT, REDIS_PORT, API_PORT = 55432, 56379, 58000
PG_USER = PG_DB = "ghostmap"
API_URL = f"http://127.0.0.1:{API_PORT}"
STOP_TIMEOUT = 10
_libc = ctypes.CDLL("libc.so.6", use_errno=True)  # loaded here: unsafe to do after fork

CONFIG_TEMPLATE = """\
# GhostMap user settings.
# Restart GhostMap after editing this file.
# Database and Redis settings are managed automatically; do not add them here.

# Mapillary access token (leave empty to scan with OpenStreetMap only)
MAPILLARY_TOKEN=
MAPILLARY_MAX_IMAGES_PER_SCAN=40

# Interface language: en or tr
UI_LANGUAGE=en

# Overpass API address
OVERPASS_URL=https://overpass-api.de/api/interpreter

# Computer vision settings
CV_CONFIDENCE_THRESHOLD=0.35
CV_DEVICE=auto
"""

log = logging.getLogger("ghostmap")


class Aborted(Exception):
    """The window was closed while services were still starting."""


class StartupError(Exception):
    def __init__(self, step: str, detail: str):
        super().__init__(f"{step}: {detail}")
        self.step = step
        self.detail = detail


def _xdg(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / default) / "ghostmap"


DATA_DIR = _xdg("XDG_DATA_HOME", ".local/share")
CONFIG_DIR = _xdg("XDG_CONFIG_HOME", ".config")
LOG_DIR = _xdg("XDG_STATE_HOME", ".local/state") / "logs"
TILE_DIR = _xdg("XDG_CACHE_HOME", ".cache") / "tiles"
PGDATA = DATA_DIR / "pgdata"
PG_RUN = PGDATA / "run"


_language = "en"


def _t(en: str, tr: str) -> str:
    """Pick the user-facing text for the configured language."""
    return tr if _language == "tr" else en


def _load_language() -> None:
    """Read UI_LANGUAGE from the config .env; anything but "tr" means English."""
    global _language
    try:
        lines = (CONFIG_DIR / ".env").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key.strip() == "UI_LANGUAGE":
            _language = "tr" if value.strip().strip("\"'").lower() == "tr" else "en"


def _failed_title() -> str:
    return _t("GhostMap could not start", "GhostMap başlatılamadı")


def _see_logs() -> str:
    return _t("See the log folder for details:", "Ayrıntılar için günlük dizinine bakın:") + f"\n{LOG_DIR}"


def _setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S")
    handlers = [logging.FileHandler(LOG_DIR / "launcher.log", encoding="utf-8")]
    if sys.stderr is not None and sys.stderr.isatty():
        handlers.append(logging.StreamHandler(sys.stderr))
    for h in handlers:
        h.setFormatter(fmt)
        log.addHandler(h)
    log.setLevel(logging.INFO)


def _logfile(name: str):
    return open(LOG_DIR / name, "ab")


def _show_dialog(kind: str, title: str, text: str) -> None:
    """Show a GTK message dialog; silently skipped when GTK or a display is unavailable."""
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk

        dialog = Gtk.MessageDialog(
            flags=0,
            message_type=Gtk.MessageType.ERROR if kind == "error" else Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dialog.format_secondary_text(text)
        dialog.run()
        dialog.destroy()
    except Exception as exc:  # no display, missing gi, ...
        log.info("Could not show dialog (%s): %s %s", exc, title, text)


def _run(step: str, cmd: list[str], env: dict | None = None) -> None:
    """Run a helper command, appending its output to launcher.log; raise StartupError on failure."""
    log.info("[%s] %s", step, " ".join(shlex.quote(c) for c in cmd))
    with _logfile("launcher.log") as out:
        try:
            rc = subprocess.run(cmd, stdout=out, stderr=subprocess.STDOUT, env=env).returncode
        except OSError as exc:
            raise StartupError(step, str(exc)) from exc
    if rc != 0:
        raise StartupError(step, _t(f"command exited with code {rc}: {cmd[0]}", f"komut {rc} koduyla çıktı: {cmd[0]}"))


def _port_busy(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _require_free(step: str, port: int) -> None:
    if _port_busy(port):
        raise StartupError(step, _t(f"port 127.0.0.1:{port} is in use by another process",
                                    f"127.0.0.1:{port} portu başka bir işlem tarafından kullanılıyor"))


def _load_secrets() -> dict:
    path = DATA_DIR / "secrets.json"
    if path.is_file():
        return json.loads(path.read_text())
    import secrets

    data = {"pg_password": secrets.token_urlsafe(24), "redis_password": secrets.token_urlsafe(24)}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    return data


def _redis_ping(password: str) -> bool:
    def enc(*parts: str) -> bytes:
        out = b"*%d\r\n" % len(parts)
        for part in map(str.encode, parts):
            out += b"$%d\r\n%s\r\n" % (len(part), part)
        return out

    try:
        with socket.create_connection(("127.0.0.1", REDIS_PORT), timeout=1) as s:
            s.sendall(enc("AUTH", password) + enc("PING"))
            reply = b""
            while b"+PONG" not in reply and b"-" not in reply[:1]:
                chunk = s.recv(256)
                if not chunk:
                    break
                reply += chunk
            return reply.startswith(b"+OK") and b"+PONG" in reply
    except OSError:
        return False


def _wait_for(check, proc, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        if check():
            return True
        time.sleep(0.3)
    return False


def _api_healthy() -> bool:
    try:
        with urllib.request.urlopen(f"{API_URL}/health", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _child_setup() -> None:
    """Runs in each child before exec: own session, and SIGTERM if the launcher dies (even by SIGKILL)."""
    os.setsid()
    _libc.prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG (fires when the spawning *thread* exits)


class Supervisor:
    def __init__(self) -> None:
        self.procs: list[tuple[str, subprocess.Popen]] = []
        self.pg_managed = False
        self.env = os.environ.copy()
        self.stop = threading.Event()  # set when the window closes during start-up

    def _check(self) -> None:
        if self.stop.is_set():
            raise Aborted()

    # -- helpers ---------------------------------------------------------
    def _spawn(self, name: str, cmd: list[str], logname: str, **kw) -> subprocess.Popen:
        log.info("[%s] starting: %s", name, cmd[0])
        out = _logfile(logname)
        proc = subprocess.Popen(
            cmd, stdout=out, stderr=subprocess.STDOUT, env=self.env, preexec_fn=_child_setup, **kw
        )
        out.close()
        self.procs.append((name, proc))
        return proc

    def _pg(self, tool: str) -> str:
        return str(PG_BIN / tool)

    def _psql(self, db: str, *args: str) -> None:
        _run("PostgreSQL", [self._pg("psql"), "-h", str(PG_RUN), "-p", str(PG_PORT), "-U", PG_USER,
                            "-d", db, "-v", "ON_ERROR_STOP=1", *args], env=self.env)

    # -- steps -----------------------------------------------------------
    def prepare(self, secrets: dict) -> None:
        env = self.env
        env.update(
            GHOSTMAP_PREFIX=str(PREFIX),
            GHOSTMAP_TILE_CACHE_DIR=str(TILE_DIR),
            GHOSTMAP_HEALTH_URL=f"{API_URL}/health",
            GHOSTMAP_UI_URL=f"{API_URL}/",
            WEBKIT_DISABLE_DMABUF_RENDERER="1",
            CCTV_MODEL_PATH=str(DATA_DIR / "models" / "cctv_detector.onnx"),
            POSTGRES_USER=PG_USER,
            POSTGRES_PASSWORD=secrets["pg_password"],
            POSTGRES_DB=PG_DB,
            POSTGRES_HOST="127.0.0.1",
            POSTGRES_PORT=str(PG_PORT),
            DATABASE_URL=f"postgresql+asyncpg://{PG_USER}:{quote(secrets['pg_password'], safe='')}"
            f"@127.0.0.1:{PG_PORT}/{PG_DB}",
        )
        rpw = quote(secrets["redis_password"], safe="")
        env["REDIS_URL"] = f"redis://:{rpw}@127.0.0.1:{REDIS_PORT}/0"
        env["CELERY_BROKER_URL"] = f"redis://:{rpw}@127.0.0.1:{REDIS_PORT}/0"
        env["CELERY_RESULT_BACKEND"] = f"redis://:{rpw}@127.0.0.1:{REDIS_PORT}/1"
        # The window runs in-process and reads these at import time.
        os.environ.update({k: env[k] for k in (
            "GHOSTMAP_HEALTH_URL", "GHOSTMAP_UI_URL", "WEBKIT_DISABLE_DMABUF_RENDERER")})

    def start_postgres(self, password: str) -> None:
        step = "PostgreSQL"
        self._check()
        if not (PG_BIN / "pg_ctl").is_file():
            raise StartupError(step, _t(f"{PG_BIN} not found (is postgresql-18 installed?)",
                                        f"{PG_BIN} bulunamadı (postgresql-18 kurulu mu?)"))
        if not (PGDATA / "PG_VERSION").exists():
            fd, pwfile = tempfile.mkstemp(dir=DATA_DIR, prefix=".pgpw")
            try:
                with os.fdopen(fd, "w") as f:
                    f.write(password + "\n")
                _run(step, [self._pg("initdb"), "-D", str(PGDATA), "-U", PG_USER, f"--pwfile={pwfile}",
                            "--auth-local=trust", "--auth-host=scram-sha-256", "-E", "UTF8",
                            "--locale=C.UTF-8"], env=self.env)
            finally:
                os.unlink(pwfile)
        PG_RUN.mkdir(mode=0o700, exist_ok=True)
        status = subprocess.run([self._pg("pg_ctl"), "-D", str(PGDATA), "status"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
        self.pg_managed = True
        if status == 0:
            log.info("[PostgreSQL] using the server left running by a previous session")
        else:
            _require_free(step, PG_PORT)
            opts = f"-p {PG_PORT} -c listen_addresses=127.0.0.1 -k {shlex.quote(str(PG_RUN))}"
            _run(step, [self._pg("pg_ctl"), "-D", str(PGDATA), "-l", str(LOG_DIR / "postgres.log"),
                        "-w", "-t", "60", "start", "-o", opts], env=self.env)
        self._check()
        exists = subprocess.run(
            [self._pg("psql"), "-h", str(PG_RUN), "-p", str(PG_PORT), "-U", PG_USER, "-d", "postgres",
             "-tAc", f"SELECT 1 FROM pg_database WHERE datname='{PG_DB}'"],
            capture_output=True, text=True, env=self.env)
        if exists.returncode != 0:
            raise StartupError(step, _t("could not query the database: ", "veritabanı sorgulanamadı: ") + exists.stderr.strip())
        if exists.stdout.strip() != "1":
            self._psql("postgres", "-c", f"CREATE DATABASE {PG_DB}")
        init_sql = PREFIX / "share" / "init.sql"
        if not init_sql.is_file():
            raise StartupError(_t("Database schema", "Veritabanı şeması"),
                               _t(f"{init_sql} not found", f"{init_sql} bulunamadı"))
        self._psql(PG_DB, "-q", "-f", str(init_sql))

    def start_redis(self, password: str) -> None:
        step = "Redis"
        self._check()
        exe = shutil.which("redis-server")
        if not exe:
            raise StartupError(step, _t("redis-server not found", "redis-server bulunamadı"))
        _require_free(step, REDIS_PORT)
        redis_dir = DATA_DIR / "redis"
        redis_dir.mkdir(mode=0o700, exist_ok=True)
        # Config goes through stdin so the password never appears in the process list.
        conf = (f"bind 127.0.0.1\nport {REDIS_PORT}\nrequirepass {password}\n"
                f'dir "{redis_dir}"\nsave 60 1\nappendonly no\ndaemonize no\n')
        proc = self._spawn(step, [exe, "-"], "redis.log", stdin=subprocess.PIPE)
        proc.stdin.write(conf.encode())
        proc.stdin.close()
        if not _wait_for(lambda: _redis_ping(password), proc, 20):
            raise StartupError(step, _t("Redis was not ready within 20 seconds",
                                        "Redis 20 saniye içinde hazır olmadı"))

    def start_celery_and_api(self) -> None:
        self._check()
        _require_free("API", API_PORT)
        py = sys.executable
        self._spawn("Celery", [py, "-s", "-c", "import sys; from celery.__main__ import main; sys.exit(main())",
                               "-A", "app.workers.celery_app", "worker", "--loglevel=info",
                               "--concurrency=2"], "celery.log")
        self._spawn("API", [py, "-s", "-m", "uvicorn", "app.api.main:app", "--host", "127.0.0.1",
                            "--port", str(API_PORT)], "api.log")

    def start_all(self, secrets: dict) -> None:
        self.start_postgres(secrets["pg_password"])
        self.start_redis(secrets["redis_password"])
        self.start_celery_and_api()

    def wait_api(self) -> None:
        api = dict(self.procs)["API"]
        if not _wait_for(lambda: _api_healthy() or self.stop.is_set(), api, 90):
            raise StartupError("API", _t("the API did not answer /health within 90 seconds",
                                         "API 90 saniye içinde /health yanıtı vermedi"))
        self._check()

    # -- shutdown --------------------------------------------------------
    def shutdown(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, signal.SIG_IGN)
        for name, proc in reversed(self.procs):  # API, Celery, Redis
            if proc.poll() is not None:
                continue
            log.info("[%s] stopping", name)
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                log.info("[%s] not responding, sending SIGKILL", name)
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            except ProcessLookupError:
                pass
        self.procs.clear()
        if self.pg_managed:
            log.info("[PostgreSQL] stopping")
            subprocess.run([self._pg("pg_ctl"), "-D", str(PGDATA), "stop", "-m", "fast", "-w", "-t", "60"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.pg_managed = False


def _first_run_files() -> None:
    for d in (DATA_DIR, DATA_DIR / "models", CONFIG_DIR, LOG_DIR, TILE_DIR):
        d.mkdir(parents=True, exist_ok=True)
    DATA_DIR.chmod(0o700)
    env_file = CONFIG_DIR / ".env"
    if not env_file.exists():
        env_file.write_text(CONFIG_TEMPLATE, encoding="utf-8")
    os.chdir(CONFIG_DIR)  # pydantic-settings reads ./.env


def _raise_exit(signum, _frame):
    raise SystemExit(0)


def _run_window(sup: Supervisor, secrets: dict) -> None:
    """Open the window right away (splash) and start the services in a background thread."""
    import gi

    gi.require_version("GLib", "2.0")
    from gi.repository import GLib

    GLib.set_prgname("ghostmap")  # must match StartupWMClass in ghostmap.desktop
    GLib.set_application_name("GhostMap")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    Gtk.Window.set_default_icon_name("ghostmap")

    def _quit():
        Gtk.main_quit()
        return GLib.SOURCE_REMOVE

    for sig in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, _quit)

    from app.desktop.main import run_desktop_app

    failure: list[Exception] = []
    booted = threading.Event()

    def boot() -> None:
        try:
            sup.start_all(secrets)
            sup.wait_api()
        except Aborted:
            pass
        except Exception as exc:
            if not sup.stop.is_set():
                failure.append(exc)
                GLib.idle_add(_quit)
        finally:
            booted.set()
        # Never return: PR_SET_PDEATHSIG would stop the services as soon as this thread exits.
        threading.Event().wait()

    threading.Thread(target=boot, daemon=True).start()
    try:
        run_desktop_app(_language)
    finally:
        sup.stop.set()  # window closed
        booted.wait(timeout=180)  # let a step in progress finish before cleaning up
    if failure:
        raise failure[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ghostmap")
    parser.add_argument("--backend-only", action="store_true",
                        help="start the services without the GTK window (test/headless)")
    args = parser.parse_args(argv)
    gui = not args.backend_only

    try:
        _first_run_files()
        _load_language()
        _setup_logging()
    except OSError as exc:
        msg = _t(f"Could not create the data/configuration directories: {exc}",
                 f"Veri/yapılandırma dizinleri oluşturulamadı: {exc}")
        print(msg, file=sys.stderr)
        if gui:
            _show_dialog("error", _failed_title(), msg)
        return 1

    lock = open(DATA_DIR / "ghostmap.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.info("GhostMap is already running")
        running = _t("GhostMap is already running", "GhostMap zaten çalışıyor")
        if gui:
            _show_dialog("info", running, _t("Another instance of the application is open.",
                                             "Uygulamanın başka bir örneği açık."))
        else:
            print(running, file=sys.stderr)
        return 0

    sup = Supervisor()
    signal.signal(signal.SIGINT, _raise_exit)
    signal.signal(signal.SIGTERM, _raise_exit)
    try:
        log.info("GhostMap starting (prefix=%s)", PREFIX)
        secrets = _load_secrets()
        sup.prepare(secrets)
        if gui:
            _run_window(sup, secrets)
        else:
            sup.start_all(secrets)
            sup.wait_api()
            print(f"GHOSTMAP_READY api={API_URL}", flush=True)
            while all(p.poll() is None for _, p in sup.procs):
                time.sleep(1)
            dead = [n for n, p in sup.procs if p.poll() is not None]
            raise StartupError(", ".join(dead), _t("service stopped unexpectedly",
                                                   "servis beklenmedik şekilde sonlandı"))
    except StartupError as exc:
        log.error("ERROR: %s", exc)
        print(f"GhostMap error: {exc}", file=sys.stderr)
        if gui:
            _show_dialog("error", _failed_title(),
                         _t("Step", "Adım") + f": {exc.step}\n{exc.detail}\n\n" + _see_logs())
        return 1
    except Exception as exc:
        log.exception("Unexpected error")
        if gui:
            _show_dialog("error", _failed_title(),
                         _t("Unexpected error", "Beklenmeyen hata") + f": {exc}\n\n" + _see_logs())
        return 1
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 0
    finally:
        sup.shutdown()
        lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
