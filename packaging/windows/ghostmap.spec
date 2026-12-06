# PyInstaller spec for GhostMap.exe (windowed, onedir). Run via packaging/windows/build_windows.ps1.
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parents[1]

hiddenimports = []
for pkg in ("uvicorn", "celery", "kombu", "asyncpg", "geoalchemy2", "h3", "webview",
            "pydantic", "pydantic_settings", "anyio", "sqlalchemy.dialects.postgresql"):
    hiddenimports += collect_submodules(pkg)
# The desktop shell for Linux imports gi; keep it (and gi) out of the Windows build.
hiddenimports += collect_submodules("app", filter=lambda name: not name.startswith("app.desktop"))
hiddenimports += [
    "kombu.transport.redis",
    "celery.backends.redis",
    "celery.concurrency.solo",
    "sqlalchemy.dialects.postgresql.asyncpg",
    "h11",
    "httptools",
]

datas = [
    (str(ROOT / "app" / "static"), "app/static"),
    (str(ROOT / "docker" / "postgis" / "init.sql"), "share"),
]
datas += collect_data_files("certifi")
binaries = []
# pywebview's edgechromium backend runs through pythonnet / clr_loader (native + .NET assemblies).
for pkg in ("pythonnet", "clr_loader"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h
hiddenimports.append("clr")

a = Analysis(
    [str(ROOT / "packaging" / "windows" / "ghostmap_win.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["gi", "app.desktop", "tkinter", "pytest"],
)
pyz = PYZ(a.pure)  # app code ships as bytecode inside the PYZ archive, not as .py files
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="GhostMap",
    console=False,
    icon=str(ROOT / "packaging" / "icons" / "ghostmap.ico"),
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="GhostMap", upx=False)
