"""GhostMap Windows launcher (PyInstaller entry point of GhostMap.exe, windowed onedir build).

Mirrors packaging/ghostmap_launcher.py (Linux): starts a private PostgreSQL, Redis, a Celery
worker and the API on 127.0.0.1, then shows the UI in a WebView2 window (pywebview).

Modes:
  (no args)       GUI
  --backend-only  services only; blocks until Ctrl+C / terminate (used by CI smoke tests)
  --run-api       internal: uvicorn in this process (spawned by the launcher)
  --run-worker    internal: Celery worker in this process (spawned by the launcher)
"""

import ctypes
import json
import logging
import multiprocessing
import os
import secrets as _secrets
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

PG_PORT, REDIS_PORT, API_PORT = 55432, 56379, 58000
PG_USER = PG_DB = "ghostmap"
API_URL = f"http://127.0.0.1:{API_PORT}"
STOP_TIMEOUT = 10
CREATE_NO_WINDOW = 0x08000000
MUTEX_NAME = "Local\\GhostMapSingleInstance"
ERROR_ALREADY_EXISTS = 183

FROZEN = getattr(sys, "frozen", False)
INSTALL_DIR = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent
RUNTIME = INSTALL_DIR / "runtime"
PG_BIN = RUNTIME / "pgsql" / "bin"
REDIS_DIR = RUNTIME / "redis"
# PyInstaller 6 keeps bundled data in <install>\_internal (sys._MEIPASS); older layouts use the exe dir.
INIT_SQL = Path(getattr(sys, "_MEIPASS", INSTALL_DIR)) / "share" / "init.sql"
if not FROZEN:  # source checkout: repo layout
    INIT_SQL = INSTALL_DIR.parent.parent / "docker" / "postgis" / "init.sql"

LOCAL_ROOT = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "GhostMap"
CONFIG_DIR = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "GhostMap"
DATA_DIR = LOCAL_ROOT / "data"
PGDATA = DATA_DIR / "pgdata"
REDIS_DATA = DATA_DIR / "redis"
MODEL_DIR = LOCAL_ROOT / "models"
LOG_DIR = LOCAL_ROOT / "logs"
TILE_DIR = LOCAL_ROOT / "cache" / "tiles"
WEBVIEW_DIR = LOCAL_ROOT / "webview"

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

# Splash page shared with the Linux window; bundled with the rest of app/static.
SPLASH_PATH = Path(getattr(sys, "_MEIPASS", INSTALL_DIR)) / "app" / "static" / "splash.html"
if not FROZEN:
    SPLASH_PATH = INSTALL_DIR.parent.parent / "app" / "static" / "splash.html"
SPLASH_MIN_SECONDS = 1.5

log = logging.getLogger("ghostmap")


class StartupError(Exception):
    def __init__(self, step: str, detail: str):
        super().__init__(f"{step}: {detail}")
        self.step = step
        self.detail = detail


class Aborted(Exception):
    """The window was closed while services were still starting."""


# -- small helpers -----------------------------------------------------------------------------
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


def _message_box(title: str, text: str, error: bool = True) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10 if error else 0x40)  # MB_OK | ICON
    except Exception:  # not Windows / no desktop
        log.info("Could not show message box: %s %s", title, text)


def _setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S")
    handlers = [logging.FileHandler(LOG_DIR / "launcher.log", encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))
    for h in handlers:
        h.setFormatter(fmt)
        log.addHandler(h)
    log.setLevel(logging.INFO)


def _logfile(name: str):
    return open(LOG_DIR / name, "ab")


def _redirect_stdio(logname: str) -> None:
    """Windowed exe has no console: send stdout/stderr (tracebacks, celery/uvicorn output) to a log file."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    f = open(LOG_DIR / logname, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = f
    logging.basicConfig(
        stream=f, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True
    )


def _run(step: str, cmd: list[str], env: dict | None = None, cwd: Path | None = None) -> None:
    """Run a helper command, appending its output to launcher.log; raise StartupError on failure."""
    log.info("[%s] %s", step, subprocess.list2cmdline([str(c) for c in cmd]))
    with _logfile("launcher.log") as out:
        try:
            rc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                env=env, cwd=cwd, creationflags=CREATE_NO_WINDOW).returncode
        except OSError as exc:
            raise StartupError(step, str(exc)) from exc
    if rc != 0:
        name = Path(str(cmd[0])).name
        raise StartupError(step, _t(f"command exited with code {rc}: {name}", f"komut {rc} koduyla çıktı: {name}"))


def _port_busy(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _require_free(step: str, port: int) -> None:
    if _port_busy(port):
        raise StartupError(step, _t(f"port 127.0.0.1:{port} is in use by another process",
                                    f"127.0.0.1:{port} portu başka bir işlem tarafından kullanılıyor"))


def _load_secrets() -> dict:
    path = LOCAL_ROOT / "secrets.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    data = {"pg_password": _secrets.token_urlsafe(24), "redis_password": _secrets.token_urlsafe(24)}
    path.write_text(json.dumps(data), encoding="utf-8")  # %LOCALAPPDATA% is per-user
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


def _log_tail(logname: str, lines: int = 20) -> str:
    try:
        text = (LOG_DIR / logname).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return _t("(could not read the log)", "(günlük okunamadı)")
    return "\n".join(text.splitlines()[-lines:])


def _wait_ready(step: str, check, proc: subprocess.Popen, timeout: float, logname: str) -> None:
    """Wait for check(); if the process died meanwhile, say so (exit code + log tail), else report a timeout."""
    if _wait_for(check, proc, timeout):
        return
    tail = _t("Last log lines", "Son günlük satırları") + f" ({logname}):\n{_log_tail(logname)}"
    rc = proc.poll()
    if rc is not None:
        raise StartupError(step, _t(f"the process exited unexpectedly (exit code {rc}). ",
                                    f"süreç beklenmedik şekilde sonlandı (çıkış kodu {rc}). ") + tail)
    raise StartupError(step, _t(f"not ready within {timeout:.0f} seconds. ",
                                f"{timeout:.0f} saniye içinde hazır olmadı. ") + tail)


def _redis_conf(password: str, data_dir: Path, log_dir: Path) -> str:
    """redis.conf text. Paths use forward slashes: backslashes inside quotes are escapes for Redis."""
    d, lf = data_dir.as_posix(), (log_dir / "redis.log").as_posix()
    # MSOpenTech 3.0 sizes its memory-mapped heap from maxmemory; noeviction keeps Celery broker data.
    return (f'bind 127.0.0.1\nport {REDIS_PORT}\nrequirepass {password}\n'
            f'dir "{d}"\nlogfile "{lf}"\nloglevel notice\nsave 60 1\nappendonly no\n'
            f'maxmemory 256mb\nmaxmemory-policy noeviction\n')


def _api_healthy() -> bool:
    try:
        with urllib.request.urlopen(f"{API_URL}/health", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


# -- Windows process plumbing --------------------------------------------------------------------
def _single_instance_mutex():
    """Returns the mutex handle (keep it referenced), or None if another instance owns it."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    handle = k32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        return None
    return handle or 1  # a failed CreateMutex must not block startup


def _kill_children_with_me() -> None:
    """Put this process in a kill-on-close Job Object: every descendant dies if the launcher dies."""
    from ctypes import wintypes

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class EXTENDED(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = ctypes.c_void_p
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    job = k32.CreateJobObjectW(None, None)
    info = EXTENDED()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))  # ExtendedLimitInformation
    if not ok or not k32.AssignProcessToJobObject(job, k32.GetCurrentProcess()):
        log.warning("Could not create the Job Object (error %d); child processes may survive a forced close", ctypes.get_last_error())
    # The job handle is intentionally never closed: it lives (and kills) with this process.


def _self_cmd(flag: str) -> list[str]:
    return [sys.executable, flag] if FROZEN else [sys.executable, str(Path(__file__).resolve()), flag]


# -- supervisor ----------------------------------------------------------------------------------
class Supervisor:
    def __init__(self) -> None:
        self.procs: list[tuple[str, subprocess.Popen]] = []
        self.pg_managed = False
        self.stop = threading.Event()
        self.env = os.environ.copy()
        self.pg_env = self.env  # replaced in prepare(): PostgreSQL tools get a restricted PATH

    def _check(self) -> None:
        if self.stop.is_set():
            raise Aborted()

    def _spawn(self, name: str, cmd: list[str], logname: str, **kw) -> subprocess.Popen:
        log.info("[%s] starting: %s", name, Path(str(cmd[0])).name)
        with _logfile(logname) as out:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    env=self.env, creationflags=CREATE_NO_WINDOW, **kw)
        self.procs.append((name, proc))
        return proc

    def _pg(self, tool: str) -> str:
        return str(PG_BIN / f"{tool}.exe")

    def _psql(self, db: str, *args: str) -> None:
        _run("PostgreSQL", [self._pg("psql"), "-h", "127.0.0.1", "-p", str(PG_PORT), "-U", PG_USER,
                            "-d", db, "-v", "ON_ERROR_STOP=1", *args], env=self.pg_env)

    def prepare(self, secrets: dict) -> None:
        env = self.env
        env.update(
            GHOSTMAP_TILE_CACHE_DIR=str(TILE_DIR),
            GHOSTMAP_HEALTH_URL=f"{API_URL}/health",
            GHOSTMAP_UI_URL=f"{API_URL}/",
            CCTV_MODEL_PATH=str(MODEL_DIR / "cctv_detector.onnx"),
            POSTGRES_USER=PG_USER,
            POSTGRES_PASSWORD=secrets["pg_password"],
            POSTGRES_DB=PG_DB,
            POSTGRES_HOST="127.0.0.1",
            POSTGRES_PORT=str(PG_PORT),
            DATABASE_URL=f"postgresql+asyncpg://{PG_USER}:{quote(secrets['pg_password'], safe='')}"
            f"@127.0.0.1:{PG_PORT}/{PG_DB}",
            # psql/postgres helpers
            PGPASSWORD=secrets["pg_password"],
            PGCLIENTENCODING="UTF8",
            # PostGIS bundle data (merged into the pgsql tree by fetch_deps.py)
            GDAL_DATA=str(RUNTIME / "pgsql" / "gdal-data"),
            PROJ_DATA=str(RUNTIME / "pgsql" / "share" / "contrib" / "postgis-3.7" / "proj"),
            PROJ_LIB=str(RUNTIME / "pgsql" / "share" / "contrib" / "postgis-3.7" / "proj"),
            # If the launcher itself is a PyInstaller child, don't leak its bootloader state to ours.
            PYINSTALLER_RESET_ENVIRONMENT="1",
        )
        # PostgreSQL tools (and the postgres.exe they start) must only see bundled and Windows system DLLs:
        # DLLs of other installs on the user's PATH (OSGeo4W, another PostgreSQL, Strawberry Perl, ...)
        # would otherwise be picked up by postgis-3.dll's dependencies and can break loading.
        sysroot = os.environ.get("SystemRoot") or r"C:\Windows"
        self.pg_env = {
            **env,
            "PATH": os.pathsep.join([str(PG_BIN), rf"{sysroot}\System32", sysroot, rf"{sysroot}\System32\Wbem"]),
        }
        rpw = quote(secrets["redis_password"], safe="")
        env["REDIS_URL"] = f"redis://:{rpw}@127.0.0.1:{REDIS_PORT}/0"
        env["CELERY_BROKER_URL"] = f"redis://:{rpw}@127.0.0.1:{REDIS_PORT}/0"
        env["CELERY_RESULT_BACKEND"] = f"redis://:{rpw}@127.0.0.1:{REDIS_PORT}/1"

    def start_postgres(self, password: str) -> None:
        step = "PostgreSQL"
        self._check()
        if not (PG_BIN / "pg_ctl.exe").is_file():
            raise StartupError(step, _t(f"{PG_BIN} not found (the installation may be damaged)",
                                        f"{PG_BIN} bulunamadı (kurulum bozuk olabilir)"))
        if not (PGDATA / "PG_VERSION").exists():
            fd, pwfile = tempfile.mkstemp(dir=DATA_DIR, prefix=".pgpw")
            try:
                with os.fdopen(fd, "w") as f:
                    f.write(password + "\n")
                _run(step, [self._pg("initdb"), "-D", str(PGDATA), "-U", PG_USER, f"--pwfile={pwfile}",
                            "--auth=scram-sha-256", "-E", "UTF8", "--no-locale"], env=self.pg_env)
            finally:
                os.unlink(pwfile)
        status = subprocess.run([self._pg("pg_ctl"), "-D", str(PGDATA), "status"], env=self.pg_env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW).returncode
        self.pg_managed = True
        if status == 0:
            log.info("[PostgreSQL] using the server left running by a previous session")
        else:
            _require_free(step, PG_PORT)
            opts = f"-p {PG_PORT} -c listen_addresses=127.0.0.1"
            _run(step, [self._pg("pg_ctl"), "-D", str(PGDATA), "-l", str(LOG_DIR / "postgres.log"),
                        "-w", "-t", "90", "start", "-o", opts], env=self.pg_env)
        self._check()
        exists = subprocess.run(
            [self._pg("psql"), "-h", "127.0.0.1", "-p", str(PG_PORT), "-U", PG_USER, "-d", "postgres",
             "-tAc", f"SELECT 1 FROM pg_database WHERE datname='{PG_DB}'"],
            capture_output=True, text=True, env=self.pg_env, stdin=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW)
        if exists.returncode != 0:
            raise StartupError(step, _t("could not query the database: ", "veritabanı sorgulanamadı: ") + exists.stderr.strip())
        if exists.stdout.strip() != "1":
            self._psql("postgres", "-c", f"CREATE DATABASE {PG_DB}")
        if not INIT_SQL.is_file():
            raise StartupError(_t("Database schema", "Veritabanı şeması"),
                               _t(f"{INIT_SQL} not found", f"{INIT_SQL} bulunamadı"))
        self._psql(PG_DB, "-q", "-f", str(INIT_SQL))

    def start_redis(self, password: str) -> None:
        step = "Redis"
        self._check()
        exe = REDIS_DIR / "redis-server.exe"
        if not exe.is_file():
            raise StartupError(step, _t(f"{exe} not found (the installation may be damaged)",
                                        f"{exe} bulunamadı (kurulum bozuk olabilir)"))
        _require_free(step, REDIS_PORT)
        REDIS_DATA.mkdir(parents=True, exist_ok=True)  # dir and heapdir must exist
        conf = _redis_conf(password, REDIS_DATA, LOG_DIR)
        conf_file = REDIS_DATA / "redis.conf"
        conf_file.write_text(conf, encoding="utf-8")
        masked = "\n".join("requirepass ***" if ln.startswith("requirepass ") else ln for ln in conf.splitlines())
        log.info("[Redis] configuration (%s):\n%s", conf_file, masked)
        proc = self._spawn(step, [str(exe), str(conf_file)], "redis.log", cwd=str(REDIS_DATA))
        _wait_ready(step, lambda: _redis_ping(password), proc, 30, "redis.log")

    def start_celery_and_api(self) -> None:
        self._check()
        _require_free("API", API_PORT)
        self._spawn("Celery", _self_cmd("--run-worker"), "celery.log")
        self._spawn("API", _self_cmd("--run-api"), "api.log")

    def start_all(self, secrets: dict) -> None:
        self.prepare(secrets)
        self.start_postgres(secrets["pg_password"])
        self.start_redis(secrets["redis_password"])
        self.start_celery_and_api()

    def shutdown(self) -> None:
        for name, proc in reversed(self.procs):  # API, Celery, Redis
            if proc.poll() is not None:
                continue
            log.info("[%s] stopping", name)
            proc.terminate()
            try:
                proc.wait(STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                log.info("[%s] not responding, killing", name)
                proc.kill()
                proc.wait()
        self.procs.clear()
        if self.pg_managed:
            log.info("[PostgreSQL] stopping")
            subprocess.run([self._pg("pg_ctl"), "-D", str(PGDATA), "stop", "-m", "fast", "-w", "-t", "60"],
                           env=self.pg_env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
            self.pg_managed = False


# -- modes ---------------------------------------------------------------------------------------
def _first_run_files() -> None:
    for d in (DATA_DIR, MODEL_DIR, CONFIG_DIR, LOG_DIR, TILE_DIR, WEBVIEW_DIR):
        d.mkdir(parents=True, exist_ok=True)
    env_file = CONFIG_DIR / ".env"
    if not env_file.exists():
        env_file.write_text(CONFIG_TEMPLATE, encoding="utf-8")
    os.chdir(CONFIG_DIR)  # pydantic-settings reads ./.env


def _raise_exit(signum, _frame):
    raise SystemExit(0)


def _run_gui(sup: Supervisor, secrets: dict) -> int:
    import webview

    splash = SPLASH_PATH.read_text(encoding="utf-8").replace("__LANG__", _language).replace(
        "__TEXT__", _t("Starting local services…", "Yerel servisler başlatılıyor…"))
    title = _t("GhostMap: spatial activity and surveillance blind spots",
               "GhostMap: mekânsal aktiflik ve gözetim kör noktaları")
    window = webview.create_window(title, html=splash, width=1360, height=860, background_color="#0B1020")
    failure: list[tuple[str, str]] = []

    def boot() -> None:
        shown = time.monotonic()
        try:
            sup.start_all(secrets)
            api = dict(sup.procs)["API"]
            _wait_ready("API", lambda: _api_healthy() or sup.stop.is_set(), api, 90, "api.log")
            # Keep the splash on screen long enough to be seen; the page fades itself in.
            sup.stop.wait(max(0.0, shown + SPLASH_MIN_SECONDS - time.monotonic()))
            sup._check()
            window.load_url(f"{API_URL}/?v={int(time.time())}")
        except Aborted:
            pass
        except StartupError as exc:
            log.error("ERROR: %s", exc)
            failure.append((exc.step, exc.detail))
        except Exception as exc:
            log.exception("Unexpected error")
            failure.append((_t("Unexpected error", "Beklenmeyen hata"), str(exc)))
        if failure:
            _message_box(_failed_title(),
                         _t("Step", "Adım") + f": {failure[0][0]}\n{failure[0][1]}\n\n" + _see_logs())
            window.destroy()

    booter = threading.Thread(target=boot, daemon=True)
    webview.start(booter.start, gui="edgechromium", private_mode=False, storage_path=str(WEBVIEW_DIR))
    sup.stop.set()  # window closed
    booter.join(timeout=180)  # let a step in progress finish before cleaning up
    return 1 if failure else 0


def _run_backend_only(sup: Supervisor, secrets: dict) -> int:
    sup.start_all(secrets)
    _wait_ready("API", _api_healthy, dict(sup.procs)["API"], 90, "api.log")
    ready = f"GHOSTMAP_READY api={API_URL}"
    log.info(ready)
    if sys.stdout is not None:
        print(ready, flush=True)
    while all(p.poll() is None for _, p in sup.procs):
        time.sleep(1)
    dead = [n for n, p in sup.procs if p.poll() is not None]
    raise StartupError(", ".join(dead), _t("service stopped unexpectedly", "servis beklenmedik şekilde sonlandı"))


def run_api() -> int:
    _redirect_stdio("api.log")
    import uvicorn

    uvicorn.run("app.api.main:app", host="127.0.0.1", port=API_PORT, log_config=None)
    return 0


def run_worker() -> int:
    _redirect_stdio("celery.log")
    from app.workers.celery_app import celery_app

    return celery_app.worker_main(["worker", "--pool=solo", "--loglevel=info", "--without-mingle", "--without-gossip",
                                  "--without-heartbeat"]) or 0


def main(argv: list[str]) -> int:
    if "--run-api" in argv:
        return run_api()
    if "--run-worker" in argv:
        return run_worker()
    gui = "--backend-only" not in argv

    _load_language()
    mutex = _single_instance_mutex()
    if mutex is None:
        if gui:
            _message_box("GhostMap", _t("GhostMap is already running.\nAnother instance of the application is open.",
                                        "GhostMap zaten çalışıyor.\nUygulamanın başka bir örneği açık."), error=False)
        elif sys.stderr is not None:
            print(_t("GhostMap is already running", "GhostMap zaten çalışıyor"), file=sys.stderr)
        return 0

    try:
        _first_run_files()
        _setup_logging()
    except OSError as exc:
        msg = _t(f"Could not create the data/configuration directories: {exc}",
                 f"Veri/yapılandırma dizinleri oluşturulamadı: {exc}")
        if sys.stderr is not None:
            print(msg, file=sys.stderr)
        if gui:
            _message_box(_failed_title(), msg)
        return 1

    _kill_children_with_me()
    sup = Supervisor()
    for name in ("SIGINT", "SIGBREAK", "SIGTERM"):
        signal.signal(getattr(signal, name), _raise_exit)
    try:
        log.info("GhostMap starting (install dir=%s)", INSTALL_DIR)
        secrets = _load_secrets()
        return _run_gui(sup, secrets) if gui else _run_backend_only(sup, secrets)
    except StartupError as exc:
        log.error("ERROR: %s", exc)
        if sys.stderr is not None:
            print(f"GhostMap error: {exc}", file=sys.stderr)
        if gui:
            _message_box(_failed_title(), _t("Step", "Adım") + f": {exc.step}\n{exc.detail}\n\n" + _see_logs())
        return 1
    except Exception as exc:
        log.exception("Unexpected error")
        if gui:
            _message_box(_failed_title(),
                         _t("Unexpected error", "Beklenmeyen hata") + f": {exc}\n\n" + _see_logs())
        return 1
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 0
    finally:
        sup.stop.set()
        sup.shutdown()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main(sys.argv[1:]))
