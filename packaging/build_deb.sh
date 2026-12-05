#!/usr/bin/env bash
# Build dist/ghostmap_<version>_amd64.deb (Ubuntu 26.04, system python3 = 3.14).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

SYS_PY=/usr/bin/python3
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' app/__init__.py)"
[[ -n "$VERSION" ]] || { echo "Surum app/__init__.py icinde bulunamadi" >&2; exit 1; }

# pip: GHOSTMAP_BUILD_PYTHON, else the project venv (system pip is externally managed), else python3.
# It must match the system python minor version.
if [[ -n "${GHOSTMAP_BUILD_PYTHON:-}" ]]; then
    PIP_PY="$GHOSTMAP_BUILD_PYTHON"
elif [[ -x "$ROOT/.venv/bin/python" ]]; then
    PIP_PY="$ROOT/.venv/bin/python"
else
    PIP_PY=python3
fi
SYS_MINOR="$("$SYS_PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
PIP_MINOR="$("$PIP_PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
[[ "$SYS_MINOR" == "$PIP_MINOR" ]] || { echo "Build python $PIP_MINOR, sistem python $SYS_MINOR ile eslesmiyor" >&2; exit 1; }

BUILD="$ROOT/build/deb"
PKG="$BUILD/pkg"
OPT="$PKG/opt/ghostmap"
OUT="$ROOT/dist/ghostmap_${VERSION}_amd64.deb"

rm -rf "$BUILD"
mkdir -p "$OPT"/{bin,lib,share,vendor} "$PKG"/DEBIAN "$PKG"/usr/bin "$PKG"/usr/share/applications \
    "$PKG"/usr/share/icons/hicolor/scalable/apps "$PKG"/usr/share/pixmaps "$ROOT/dist"

echo "==> Uygulama dosyalari"
tar --exclude='__pycache__' -cf - app | tar -C "$OPT/lib" -xf -
cp packaging/ghostmap_launcher.py "$OPT/lib/"
"$SYS_PY" -m compileall -q -b "$OPT/lib"
find "$OPT/lib" -name '*.py' -delete
cp docker/postgis/init.sql "$OPT/share/init.sql"

echo "==> Bagimliliklar (vendor) - python $SYS_MINOR"
"$PIP_PY" -m pip install --disable-pip-version-check --quiet --only-binary=:all: --target "$OPT/vendor" --no-compile \
    -r packaging/requirements-runtime.txt
rm -rf "$OPT/vendor/bin"
find "$OPT/vendor" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$OPT/vendor" -type d -name tests -prune -exec rm -rf {} +
# Precompile: /opt is read-only for users, so without this every start would recompile in memory.
"$SYS_PY" -m compileall -q --invalidation-mode unchecked-hash "$OPT/vendor"

echo "==> Baslatici, masaustu girdisi, ikonlar"
cat > "$OPT/bin/ghostmap" <<'SHIM'
#!/bin/bash
export PYTHONPATH=/opt/ghostmap/lib:/opt/ghostmap/vendor GHOSTMAP_PREFIX=/opt/ghostmap
exec /usr/bin/python3 -s -m ghostmap_launcher "$@"
SHIM
ln -s /opt/ghostmap/bin/ghostmap "$PKG/usr/bin/ghostmap"

cat > "$PKG/usr/share/applications/ghostmap.desktop" <<'DESKTOP'
[Desktop Entry]
Version=1.0
Type=Application
Name=GhostMap
GenericName=Surveillance blind-spot map
GenericName[tr]=Gözetim kör noktası haritası
Comment=Spatial activity and surveillance blind-spot engine
Comment[tr]=Mekânsal aktiflik ve gözetim kör noktası motoru
Exec=ghostmap
Icon=ghostmap
Terminal=false
Categories=Science;Geography;
Keywords=map;gis;surveillance;route;h3;harita;gözetim;rota;
StartupNotify=true
StartupWMClass=ghostmap
DESKTOP
if command -v desktop-file-validate >/dev/null; then
    desktop-file-validate "$PKG/usr/share/applications/ghostmap.desktop"
fi

cp packaging/icons/ghostmap.svg "$PKG/usr/share/icons/hicolor/scalable/apps/ghostmap.svg"
cp -r packaging/icons/hicolor/. "$PKG/usr/share/icons/hicolor/"
cp packaging/icons/hicolor/256x256/apps/ghostmap.png "$PKG/usr/share/pixmaps/ghostmap.png"

echo "==> Izinler"
find "$PKG" -type d -exec chmod 755 {} +
find "$PKG" -type f -exec chmod 644 {} +
chmod 755 "$OPT/bin/ghostmap"

echo "==> DEBIAN/control"
MAINTAINER="${GHOSTMAP_MAINTAINER:-toprakbartmoss <toprakbartmoss@users.noreply.github.com>}"
INSTALLED_SIZE="$(du -sk --apparent-size --exclude=DEBIAN "$PKG" | cut -f1)"
cat > "$PKG/DEBIAN/control" <<CONTROL
Package: ghostmap
Version: $VERSION
Architecture: amd64
Section: science
Priority: optional
Maintainer: $MAINTAINER
Installed-Size: $INSTALLED_SIZE
Depends: python3 (>= 3.14), python3 (<< 3.15), python3-gi, gir1.2-gtk-3.0, gir1.2-webkit2-4.1, postgresql-18, postgresql-18-postgis-3, postgresql-18-pgrouting, redis-server
Description: GhostMap - spatial activity and surveillance blind-spot map
 GhostMap, mekansal aktiflik ve gözetim kör noktası motorudur. OpenStreetMap
 verisinden sokak segmentlerini puanlar ve gözetimi en az olan "hayalet rota"yı
 hesaplar. Uygulama kendi PostgreSQL ve Redis örneklerini kullanıcı
 dizininde, yalnızca 127.0.0.1 üzerinde çalıştırır.
 .
 GhostMap is a spatial activity and surveillance blind-spot engine. It scores
 street segments from OpenStreetMap data and computes the lowest-surveillance
 "ghost route". It runs its own private PostgreSQL and Redis instances in the
 user's home directory, bound to 127.0.0.1 only. Computer-vision libraries
 (opencv, onnxruntime, ultralytics) are not bundled.
CONTROL
chmod 644 "$PKG/DEBIAN/control"

echo "==> dpkg-deb"
dpkg-deb --root-owner-group --build "$PKG" "$OUT" >/dev/null
echo
echo "Paket: $OUT"
echo "Boyut: $(du -h "$OUT" | cut -f1)"
dpkg-deb -I "$OUT"
