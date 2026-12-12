#!/usr/bin/env python3
"""Download the pinned Windows runtime (PostgreSQL + PostGIS/pgRouting + Redis) into build/windows/runtime/.

Stdlib only. Archives are cached in build/windows/downloads/, verified against the SHA-256 in
deps.json (hard failure on mismatch) and only extracted, never executed.
"""

import hashlib
import json
import shutil
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUILD = HERE.parents[1] / "build" / "windows"
DOWNLOADS = BUILD / "downloads"
EXTRACT = BUILD / "extract"
RUNTIME = BUILD / "runtime"

# PostgreSQL tree: not needed at runtime.
PG_STRIP = ("doc", "include", "StackBuilder", "pgAdmin 4", "symbols", "lib/pgxs", "share/doc")
PG_STRIP_GLOBS = ("bin/wx*.dll", "bin/stackbuilder.exe", "bin/*.pdb", "lib/*.lib", "lib/*.a", "StackBuilder*.txt",
                  # PL/Perl, PL/Python, PL/Tcl need perl/python/tcl DLLs that are not bundled; init.sql never uses them.
                  "lib/*plperl.dll", "lib/*plpython3.dll", "lib/pltcl.dll",
                  "share/extension/*plperl*", "share/extension/*plpython*", "share/extension/*pltcl*")
# PostGIS bundle: only postgis + pgrouting are used (docker/postgis/init.sql).
BUNDLE_COPY = ("bin", "lib", "share/extension", "share/contrib", "gdal-data")
BUNDLE_LICENSES = ("LICENSE", "version.txt", "pgRouting_version.txt")
# Files of the PostgreSQL tree the bundle must not overwrite: the bundle's libcurl.dll needs libnghttp2-14.dll
# and libbrotlidec.dll, which ship in neither archive (the bundle only works where MSYS2/OSGeo4W is on PATH),
# and libproj (used by postgis-3.dll) loads it. EDB's libcurl.dll only needs Windows system DLLs.
BUNDLE_KEEP_PG = ("libcurl.dll",)
BUNDLE_SKIP_DIRS = ("bin/postgisgui",)
BUNDLE_SKIP_PREFIXES = ("h3", "libMobilityDB", "mobilitydb", "ogr_fdw", "pg_sphere", "pointcloud",
                        "address_standardizer")  # applied to lib/ and share/extension/ file names
# Update-only scripts (fresh installs only need <ext>--<version>.sql).
EXT_STRIP_GLOBS = ("*--unpackaged--*.sql", "pgrouting--*--*.sql")
REDIS_KEEP = ("redis-server.exe", "redis-cli.exe")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(name: str, url: str, sha256: str) -> Path:
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    dest = DOWNLOADS / url.rsplit("/", 1)[-1]
    if dest.is_file() and sha256_of(dest) == sha256:
        print(f"[{name}] cached: {dest.name}")
        return dest
    for attempt in range(1, 5):
        print(f"[{name}] downloading {url} (attempt {attempt})")
        part = dest.with_name(dest.name + ".part")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "GhostMap-build/1.0"})
            with urllib.request.urlopen(req, timeout=120) as resp, open(part, "wb") as out:
                shutil.copyfileobj(resp, out, 1 << 20)
            break
        except OSError as exc:
            print(f"[{name}] download failed: {exc}", file=sys.stderr)
            if attempt == 4:
                raise SystemExit(f"[{name}] giving up on {url}")
            time.sleep(5 * attempt)
    actual = sha256_of(part)
    if actual != sha256:
        part.unlink()
        raise SystemExit(f"[{name}] SHA-256 mismatch for {url}\n  expected {sha256}\n  actual   {actual}")
    part.replace(dest)
    return dest


def extract(archive: Path, name: str) -> Path:
    target = EXTRACT / name
    shutil.rmtree(target, ignore_errors=True)
    with zipfile.ZipFile(archive) as z:
        z.extractall(target)
    return target


def rmtree(base: Path, rel: str) -> None:
    shutil.rmtree(base / rel, ignore_errors=True)


def build_pgsql(pg_zip: Path, bundle_zip: Path) -> None:
    pgsql = RUNTIME / "pgsql"
    src = extract(pg_zip, "postgresql") / "pgsql"
    shutil.copytree(src, pgsql)
    for rel in PG_STRIP:
        rmtree(pgsql, rel)
    for pattern in PG_STRIP_GLOBS:
        for f in pgsql.glob(pattern):
            f.unlink()

    top = next(p for p in extract(bundle_zip, "postgis").iterdir() if p.is_dir())
    for rel in BUNDLE_COPY:
        # Same method as the bundle's own installer script: overlay onto the PostgreSQL tree.
        shutil.copytree(top / rel, pgsql / rel, dirs_exist_ok=True, ignore=shutil.ignore_patterns(*BUNDLE_KEEP_PG))
    for rel in BUNDLE_SKIP_DIRS:
        rmtree(pgsql, rel)
    for sub in ("lib", "share/extension"):
        for f in (pgsql / sub).iterdir():
            if f.is_file() and f.name.startswith(BUNDLE_SKIP_PREFIXES):
                f.unlink()
    for pattern in EXT_STRIP_GLOBS:
        for f in (pgsql / "share" / "extension").glob(pattern):
            f.unlink()
    lic = pgsql / "licenses" / "postgis-bundle"
    lic.mkdir(parents=True, exist_ok=True)
    for name in BUNDLE_LICENSES:
        if (top / name).is_file():
            shutil.copy2(top / name, lic / name)

    # Sanity: everything the launcher and init.sql rely on.
    for rel in ("bin/postgres.exe", "bin/pg_ctl.exe", "bin/initdb.exe", "bin/psql.exe",
                "share/extension/postgis.control", "share/extension/pgrouting.control",
                "lib/postgis-3.dll", "share/contrib/postgis-3.7/proj/proj.db", "gdal-data"):
        if not (pgsql / rel).exists():
            raise SystemExit(f"runtime/pgsql is missing {rel}")
    pgr = list((pgsql / "lib").glob("libpgrouting-*.dll"))
    if not pgr:
        raise SystemExit("runtime/pgsql/lib has no libpgrouting-*.dll (pgRouting missing from bundle?)")


def build_redis(redis_zip: Path) -> None:
    src = extract(redis_zip, "redis")
    dst = RUNTIME / "redis"
    dst.mkdir(parents=True)
    for name in REDIS_KEEP:
        shutil.copy2(src / name, dst / name)
    # Redis (BSD-3) license text is not in the zip; see THIRD_PARTY_LICENSES.md.


def main() -> None:
    deps = json.loads((HERE / "deps.json").read_text(encoding="utf-8"))
    files = {name: download(name, d["url"], d["sha256"]) for name, d in deps.items()}
    shutil.rmtree(RUNTIME, ignore_errors=True)
    RUNTIME.mkdir(parents=True)
    build_pgsql(files["postgresql"], files["postgis"])
    build_redis(files["redis"])
    shutil.rmtree(EXTRACT, ignore_errors=True)
    size = sum(f.stat().st_size for f in RUNTIME.rglob("*") if f.is_file())
    print(f"runtime ready: {RUNTIME} ({size / 1048576:.0f} MiB)")


if __name__ == "__main__":
    main()
