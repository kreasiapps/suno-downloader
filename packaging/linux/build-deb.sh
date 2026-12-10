#!/usr/bin/env bash
# Build paket .deb Suno Downloader (amd64) dari binary PyInstaller onefile.
#
# Pakai:  packaging/linux/build-deb.sh <path-binary> [versi] [output.deb]
# Contoh: packaging/linux/build-deb.sh dist/suno-downloader 1.0.0
set -euo pipefail

BIN="${1:?path ke binary suno-downloader (hasil PyInstaller) wajib diberikan}"
VERSION="${2:-1.0.0}"
OUT="${3:-suno-downloader_${VERSION}_amd64.deb}"

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

mkdir -p "$STAGE/DEBIAN" \
         "$STAGE/usr/bin" \
         "$STAGE/usr/share/applications" \
         "$STAGE/usr/share/icons/hicolor/512x512/apps" \
         "$STAGE/usr/share/doc/suno-downloader"

install -m 0755 "$BIN" "$STAGE/usr/bin/suno-downloader"
install -m 0644 "$ROOT_DIR/packaging/linux/suno-downloader.desktop" \
        "$STAGE/usr/share/applications/"
install -m 0644 "$ROOT_DIR/packaging/linux/suno-downloader.png" \
        "$STAGE/usr/share/icons/hicolor/512x512/apps/"
install -m 0644 "$ROOT_DIR/README.md" \
        "$STAGE/usr/share/doc/suno-downloader/"

INSTALLED_SIZE="$(du -sk "$STAGE" | cut -f1)"
cat > "$STAGE/DEBIAN/control" <<EOF
Package: suno-downloader
Version: $VERSION
Section: sound
Priority: optional
Architecture: amd64
Maintainer: kreasiapps
Installed-Size: $INSTALLED_SIZE
Depends: libc6 (>= 2.31)
Description: Suno Downloader
 Web app lokal untuk mengunduh lagu Suno dalam format MP3, M4A, dan WAV.
 Fitur: batch, metadata & lirik tertanam, deteksi cookie otomatis dari
 browser, dekripsi stream Mango untuk lagu publik, dan riwayat unduhan.
 Homepage: https://github.com/kreasiapps/suno-downloader
EOF

dpkg-deb --build --root-owner-group "$STAGE" "$OUT"
echo "OK: $OUT"
