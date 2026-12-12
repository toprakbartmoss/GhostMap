#!/usr/bin/env python3
"""Check that every DLL imported by the bundled Windows runtime is bundled or a Windows system DLL.

Usage: check_dlls.py <runtime-root>      (e.g. build/windows/runtime)

Stdlib only, runs on any OS: it reads the PE import and delay-import tables (nothing is executed),
resolves each imported name against the module's own directory, pgsql/bin (postgres.exe's directory
is on the DLL search path of every extension in pgsql/lib) and an allowlist of Windows system DLLs,
and recurses through the bundled DLLs it finds. The Visual C++ runtime is deliberately not allowlisted:
clean Windows installs do not have it, so it has to be shipped app-locally.
Exits 1 and lists the missing DLLs (with the modules that need them) if anything is unresolved.
"""

import struct
import sys
from pathlib import Path

SYSTEM_DLLS = {
    f"{name}.dll" for name in (
        "kernel32", "user32", "gdi32", "advapi32", "shell32", "ole32", "oleaut32", "ws2_32", "wsock32",
        "mswsock", "secur32", "crypt32", "bcrypt", "ncrypt", "rpcrt4", "shlwapi", "version", "userenv",
        "wldap32", "normaliz", "iphlpapi", "dnsapi", "netapi32", "psapi", "dbghelp", "comdlg32", "comctl32",
        "winmm", "setupapi", "ntdll", "ucrtbase", "msvcrt", "imm32", "wintrust", "cfgmgr32", "powrprof", "mpr",
        "odbc32", "odbccp32", "pdh",  # also always in System32 (GDAL's ODBC driver, system_stats)
    )
} | {"winspool.drv"}
SYSTEM_PREFIXES = ("api-ms-win-", "ext-ms-")


def _rva_to_offset(sections: list[tuple[int, int, int]], rva: int) -> int | None:
    for va, size, raw in sections:
        if va <= rva < va + size:
            return raw + rva - va
    return None


def _cstring(data: bytes, offset: int) -> str:
    return data[offset:data.index(b"\0", offset)].decode("ascii", "replace")


def pe_imports(path: Path) -> set[str]:
    """Return the lower-cased DLL names in the import and delay-import tables ('' set if not a PE)."""
    data = path.read_bytes()
    if data[:2] != b"MZ" or len(data) < 0x40:
        return set()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        return set()
    n_sections, = struct.unpack_from("<H", data, pe + 6)
    opt_size, = struct.unpack_from("<H", data, pe + 20)
    opt = pe + 24
    magic, = struct.unpack_from("<H", data, opt)
    if magic == 0x20B:  # PE32+
        image_base, = struct.unpack_from("<Q", data, opt + 24)
        dirs = opt + 112
    elif magic == 0x10B:  # PE32
        image_base, = struct.unpack_from("<I", data, opt + 28)
        dirs = opt + 96
    else:
        return set()
    n_dirs, = struct.unpack_from("<I", data, dirs - 4)

    sections = []
    for i in range(n_sections):
        _, vsize, va, rawsize, raw = struct.unpack_from("<8sIIII", data, opt + opt_size + 40 * i)
        sections.append((va, max(vsize, rawsize), raw))

    def directory(index: int) -> int | None:
        if index >= n_dirs:
            return None
        rva, size = struct.unpack_from("<II", data, dirs + 8 * index)
        return _rva_to_offset(sections, rva) if rva and size else None

    names: set[str] = set()
    pos = directory(1)  # import table: 20-byte descriptors, zero-terminated; Name RVA at +12
    while pos is not None and pos + 20 <= len(data):
        name_rva = struct.unpack_from("<I", data, pos + 12)[0]
        if name_rva == 0:
            break
        off = _rva_to_offset(sections, name_rva)
        if off is not None:
            names.add(_cstring(data, off).lower())
        pos += 20
    pos = directory(13)  # delay-import table: 32-byte descriptors; Attributes +0, DllNameRVA +4
    while pos is not None and pos + 32 <= len(data):
        attrs, name_ref = struct.unpack_from("<II", data, pos)
        if name_ref == 0:
            break
        off = _rva_to_offset(sections, name_ref if attrs & 1 else name_ref - image_base)
        if off is not None:
            names.add(_cstring(data, off).lower())
        pos += 32
    return names


def is_system(name: str) -> bool:
    return name in SYSTEM_DLLS or name.startswith(SYSTEM_PREFIXES)


def find_modules(root: Path) -> list[Path]:
    dirs = [(root / "pgsql" / "bin", False), (root / "pgsql" / "lib", True), (root / "redis", False)]
    found = []
    for base, recursive in dirs:
        files = base.rglob("*") if recursive else base.glob("*")
        found += [f for f in files if f.is_file() and f.suffix.lower() in (".exe", ".dll")]
    return sorted(found)


def check(root: Path) -> dict[str, set[str]]:
    """Return {missing dll name: {modules (relative to root) that import it}}."""
    pg_bin = root / "pgsql" / "bin"
    # Case-insensitive file index per directory.
    index: dict[Path, dict[str, Path]] = {}

    def lookup(directory: Path, name: str) -> Path | None:
        if directory not in index:
            index[directory] = {f.name.lower(): f for f in directory.iterdir() if f.is_file()} \
                if directory.is_dir() else {}
        return index[directory].get(name)

    missing: dict[str, set[str]] = {}
    seen: set[Path] = set()
    todo = find_modules(root)
    while todo:
        module = todo.pop()
        if module in seen:
            continue
        seen.add(module)
        search = [module.parent]
        if (root / "pgsql") in module.parents and module.parent != pg_bin:
            search.append(pg_bin)
        for name in sorted(pe_imports(module)):
            hit = next((h for d in search if (h := lookup(d, name))), None)
            if hit is not None:
                todo.append(hit)
            elif not is_system(name):
                missing.setdefault(name, set()).add(module.relative_to(root).as_posix())
    return missing


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    root = Path(argv[0])
    if not (root / "pgsql" / "bin").is_dir():
        print(f"{root}: no pgsql/bin found", file=sys.stderr)
        return 2
    missing = check(root)
    if not missing:
        print("check_dlls: all imported DLLs are bundled or Windows system DLLs")
        return 0
    print(f"check_dlls: {len(missing)} missing DLL(s):")
    for name in sorted(missing):
        users = sorted(missing[name])
        shown = ", ".join(users[:6]) + (f", ... (+{len(users) - 6})" if len(users) > 6 else "")
        print(f"  {name}  <- {shown}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
