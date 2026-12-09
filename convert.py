"""Konversi audio memakai ffmpeg + ffprobe (sistem), dengan metadata tertanam."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

FORMATS = ("mp3", "m4a", "wav")


def _find_tool(name):
    """Cari binary ffmpeg/ffprobe: bawaan bundle PyInstaller dulu, lalu PATH."""
    exe_names = [name]
    if sys.platform.startswith("win"):
        exe_names.append(name + ".exe")
    roots = []
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            roots.append(Path(meipass))
    roots.append(Path(__file__).resolve().parent)
    for root in roots:
        for exe in exe_names:
            for candidate in (root / exe, root / "ffmpeg-bin" / exe):
                if candidate.is_file():
                    return str(candidate)
    return shutil.which(name)


def tools_available():
    return {
        "ffmpeg": _find_tool("ffmpeg") is not None,
        "ffprobe": _find_tool("ffprobe") is not None,
    }


def probe_audio(path):
    """Periksa apakah file bisa dibaca sebagai audio oleh ffprobe.

    Return dict: {ok, duration, codec, sample_rate, channels}
    """
    result = {"ok": False, "duration": None, "codec": None,
              "sample_rate": None, "channels": None}
    ffprobe = _find_tool("ffprobe")
    if not ffprobe:
        return result
    try:
        proc = subprocess.run(
            [
                ffprobe, "-v", "quiet", "-print_format", "json",
                "-show_format", "-show_streams", str(path),
            ],
            capture_output=True, text=True, timeout=30,
        )
        data = json.loads(proc.stdout or "{}")
    except Exception:
        return result
    for stream in data.get("streams", []):
        if stream.get("codec_type") == "audio":
            result["ok"] = True
            result["codec"] = stream.get("codec_name")
            try:
                result["sample_rate"] = int(stream.get("sample_rate") or 0) or None
            except (TypeError, ValueError):
                pass
            result["channels"] = stream.get("channels")
            break
    duration = (data.get("format") or {}).get("duration")
    try:
        result["duration"] = float(duration) if duration else None
    except (TypeError, ValueError):
        pass
    return result


def sanitize_filename(name, max_length=120):
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", str(name or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip(".")
    return cleaned[:max_length].strip()


def build_output_name(title, artist, clip_id, ext):
    """Nama file akhir, misalnya 'Judul Lagu - Nama Artist.mp3'."""
    title = sanitize_filename(title)
    artist = sanitize_filename(artist)
    if title and artist:
        base = f"{title} - {artist}"
    elif title:
        base = title
    elif artist:
        base = artist
    else:
        base = f"suno-{(clip_id or 'unknown')[:8]}"
    base = sanitize_filename(base) or f"suno-{(clip_id or 'unknown')[:8]}"
    return f"{base}.{ext}"


def convert(src_path, dst_path, fmt, meta=None, cover_path=None):
    """Konversi src_path menjadi dst_path dalam format fmt.

    fmt: 'mp3' (320 kbps) | 'm4a' (AAC 256 kbps) | 'wav' (PCM 16-bit)
    meta: dict opsional berisi title, artist, album, genre, lyrics, date, comment.
    cover_path: file gambar yang ditempel sebagai cover (mp3/m4a saja).
    """
    if fmt not in FORMATS:
        raise ValueError(f"Format tidak didukung: {fmt}")
    meta = meta or {}
    has_cover = bool(cover_path) and fmt in ("mp3", "m4a")

    cmd = [_find_tool("ffmpeg") or "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src_path)]
    if has_cover:
        cmd += ["-i", str(cover_path)]
    cmd += ["-map", "0:a"]
    if has_cover:
        cmd += ["-map", "1:v", "-c:v", "mjpeg", "-disposition:v", "attached_pic"]
    else:
        cmd += ["-vn"]

    if fmt == "mp3":
        cmd += ["-c:a", "libmp3lame", "-b:a", "320k", "-id3v2_version", "3"]
    elif fmt == "m4a":
        cmd += ["-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart"]
    else:  # wav
        cmd += ["-c:a", "pcm_s16le"]

    # WAV hanya mendukung INFO dasar; lirik tidak ditulis ke WAV.
    field_map = [
        ("title", "title"),
        ("artist", "artist"),
        ("album", "album"),
        ("genre", "genre"),
        ("date", "date"),
        ("comment", "comment"),
    ]
    if fmt in ("mp3", "m4a"):
        field_map.append(("lyrics", "lyrics"))
    for meta_key, field in field_map:
        value = meta.get(meta_key)
        if value:
            cmd += ["-metadata", f"{field}={value}"]

    cmd += [str(dst_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        message = detail[-1] if detail else "ffmpeg gagal tanpa pesan."
        raise RuntimeError(f"Konversi {fmt.upper()} gagal: {message}")
    return str(dst_path)
