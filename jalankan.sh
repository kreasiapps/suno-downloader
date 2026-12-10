#!/bin/sh
# Jalankan Suno Downloader dari AppImage tanpa FUSE (mount tidak selalu
# diizinkan di semua sistem). Browser akan terbuka otomatis.
cd "$(dirname "$0")" || exit 1
chmod +x SunoDownloader-x86_64.AppImage
exec ./SunoDownloader-x86_64.AppImage --appimage-extract-and-run "$@"
