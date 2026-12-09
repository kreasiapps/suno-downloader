# -*- mode: python ; coding: utf-8 -*-
"""Spec PyInstaller — satu executable native per OS.

Build lokal:  pyinstaller suno-downloader.spec --noconfirm
(CI GitHub Actions memakai spec yang sama di Linux, Windows, macOS.)

Syarat: folder ffmpeg-bin/ berisi binary ffmpeg + ffprobe untuk OS tujuan
(lihat .github/workflows/build.yml untuk cara CI mengunduhnya).
"""
import os

sep = os.pathsep
datas = [("static", "static"), ("suno-downloader.html", ".")]
binaries = []
for _name in ("ffmpeg", "ffprobe", "ffmpeg.exe", "ffprobe.exe"):
    _p = os.path.join("ffmpeg-bin", _name)
    if os.path.exists(_p):
        binaries.append((_p, "ffmpeg-bin"))

a = Analysis(
    ["server.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="suno-downloader",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
