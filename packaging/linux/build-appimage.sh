#!/usr/bin/env bash
# Build AppImage Suno Downloader (x86_64) dari binary PyInstaller onefile.
#
# Pakai:  packaging/linux/build-appimage.sh <path-binary> [output.AppImage]
# Contoh: packaging/linux/build-appimage.sh dist/suno-downloader
set -euo pipefail

BIN="${1:?path ke binary suno-downloader (hasil PyInstaller) wajib diberikan}"
OUT="${2:-SunoDownloader-x86_64.AppImage}"

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
APPDIR="$(mktemp -d)"
trap 'rm -rf "$APPDIR"' EXIT

cp "$BIN" "$APPDIR/suno-downloader"
chmod +x "$APPDIR/suno-downloader"
cp "$ROOT_DIR/packaging/linux/AppRun" "$APPDIR/AppRun"
chmod +x "$APPDIR/AppRun"
cp "$ROOT_DIR/packaging/linux/suno-downloader.desktop" "$APPDIR/"
cp "$ROOT_DIR/packaging/linux/suno-downloader.png" "$APPDIR/suno-downloader.png"
ln -sf suno-downloader.png "$APPDIR/.DirIcon"
chmod -R a+rX "$APPDIR"
chmod a+rx "$APPDIR/AppRun" "$APPDIR/suno-downloader"

TOOL="${APPIMAGETOOL:-./appimagetool-x86_64.AppImage}"
if [ ! -x "$TOOL" ]; then
  echo "Mengunduh appimagetool..."
  curl -L -o "$TOOL" \
    https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
  chmod +x "$TOOL"
fi

# APPIMAGE_EXTRACT_AND_RUN=1 agar jalan tanpa FUSE (CI/headless).
APPIMAGE_EXTRACT_AND_RUN=1 "$TOOL" --no-check-permissions "$APPDIR" "$OUT"
echo "OK: $OUT"
