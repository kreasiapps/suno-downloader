#!/usr/bin/env python3
"""Suno Downloader — Web App (Python standar + ffmpeg).

Jalankan:  python3 server.py   lalu buka http://127.0.0.1:8765

Fitur:
- Unduh lagu Suno dari URL/ID (tunggal atau batch)
- Format MP3 (320k), M4A (AAC 256k), WAV (PCM)
- Metadata tertanam: judul, artist, cover, genre/tags, lirik, tanggal
- Mode publik (metadata saja) & mode Cookie Suno (unduh audio asli)
- Riwayat unduhan (SQLite), pemutaran langsung, unduh .zip untuk batch
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import convert as converter
import cookie_detect
import store as store_mod
import suno

ROOT = Path(__file__).resolve().parent


def _writable_base():
    """Folder data yang bisa ditulis secara persisten.

    Mode biasa: folder proyek. Mode binary PyInstaller (.frozen): folder
    bundle bersifat sementara, jadi data disimpan di folder aplikasi
    per-user (Linux: ~/.local/share/sunodownloader, macOS:
    ~/Library/Application Support/SunoDownloader, Windows:
    %LOCALAPPDATA%/SunoDownloader).
    """
    if not getattr(sys, "frozen", False):
        return ROOT
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SunoDownloader"
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "SunoDownloader"
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "sunodownloader"


WRITABLE_BASE = _writable_base()
STATIC_DIR = ROOT / "static"
DOWNLOADS_DIR = WRITABLE_BASE / "downloads"
TMP_DIR = DOWNLOADS_DIR / ".tmp"
DB_PATH = WRITABLE_BASE / "data" / "history.db"

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8765"))

history_store = store_mod.HistoryStore(DB_PATH)
token_cache = suno.TokenCache()


def ensure_dirs():
    for directory in (DOWNLOADS_DIR, TMP_DIR, STATIC_DIR):
        directory.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------
# Manajemen job
# --------------------------------------------------------------------------

class JobManager:
    def __init__(self):
        self._jobs = {}
        self._lock = threading.Lock()

    def create(self, clip_input, fmt, cookie, embed_metadata, embed_lyrics):
        job_id = uuid.uuid4().hex
        job = {
            "job_id": job_id,
            "input": clip_input,
            "clip_id": None,
            "format": fmt,
            "status": "queued",
            "progress": 0,
            "step": "Menunggu antrean…",
            "title": "",
            "artist": "",
            "cover_url": "",
            "duration": None,
            "tags": "",
            "lyrics_available": False,
            "file_name": None,
            "file_url": None,
            "file_size": None,
            "error": None,
            "source_mode": "cookie" if cookie else "public",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "_cookie": cookie or "",
            "_embed_metadata": bool(embed_metadata),
            "_embed_lyrics": bool(embed_lyrics),
            "_lyrics": "",
        }
        with self._lock:
            self._jobs[job_id] = job
        thread = threading.Thread(
            target=self._run, args=(job_id,), daemon=True, name=f"job-{job_id[:6]}"
        )
        thread.start()
        return job_id

    def get(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            return public_job(job) if job else None

    def list(self):
        with self._lock:
            jobs = sorted(
                self._jobs.values(), key=lambda item: item["created_at"], reverse=True
            )
        return [public_job(job) for job in jobs]

    def get_lyrics(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None
            return {
                "title": job.get("title") or "Tanpa Judul",
                "artist": job.get("artist") or "",
                "lyrics": job.get("_lyrics") or "",
            }

    # -- internal ---------------------------------------------------------

    def _update(self, job_id, **changes):
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.update(changes)

    def _fail(self, job_id, message):
        self._update(job_id, status="error", step="Gagal", error=message, progress=0)

    def _acquire_audio_url(self, job_id, clip, clip_id, fmt, cookie):
        """Prioritas sumber audio: endpoint unduh resmi Suno, lalu fallback.

        Endpoint /api/download/clip/{id} adalah jalur resmi web Suno untuk
        tombol Download. Fallback lama (audio_url/media_urls) dipakai bila
        endpoint menolak tapi audio_url ternyata tersedia untuk akun ini.
        """
        last_error = None
        if cookie:
            jwt, cookies = suno.get_auth_session(cookie, token_cache)
            for candidate_fmt in dict.fromkeys([fmt, "mp3"]):
                if candidate_fmt == "wav":
                    # Endpoint WAV langsung ditolak Suno (403); ambil MP3
                    # dari Suno lalu konversi lokal ke WAV lewat ffmpeg.
                    continue
                try:
                    url = suno.request_download_url(
                        clip_id, candidate_fmt, jwt, cookies,
                        on_processing=lambda: self._update(
                            job_id,
                            step="Suno sedang menyiapkan file unduhan…",
                            progress=15,
                        ),
                    )
                    return url, f"download-{candidate_fmt}"
                except suno.CookieInvalid:
                    raise
                except suno.SunoError as error:
                    last_error = error
        audio_url, source_kind = suno.resolve_audio_source(clip)
        if audio_url and source_kind in ("signed", "media"):
            # 'media' = stream Mango terenkripsi; didekripsi di _run.
            return audio_url, source_kind
        if last_error:
            raise last_error
        if audio_url:
            return audio_url, source_kind
        raise suno.AudioLocked(
            "Audio lagu ini terkunci untuk akses publik. "
            "Aktifkan mode Cookie Suno untuk mengunduhnya."
        )

    def _run(self, job_id):
        with self._lock:
            job = dict(self._jobs[job_id])
        fmt = job["format"]
        cookie = job["_cookie"]
        src_path = TMP_DIR / f"{job_id}.src"
        cover_path = TMP_DIR / f"{job_id}.cover"
        try:
            clip_id = suno.extract_clip_id(job["input"])
            if not clip_id and suno.extract_short_code(job["input"]):
                self._update(job_id, status="fetching",
                             step="Mengubah link pendek Suno…", progress=3)
                clip_id = suno.resolve_short_link(job["input"])
            if not clip_id:
                raise suno.SunoError(
                    "Link/ID tidak valid. Tempel URL lagu Suno "
                    "(https://suno.com/song/…), link pendek "
                    "(https://suno.com/s/…), atau UUID lagunya."
                )
            self._update(job_id, clip_id=clip_id, status="fetching",
                         step="Mengambil info lagu dari Suno…", progress=5)

            raw = suno.fetch_clip_raw(clip_id, cookie_str=cookie or None,
                                      token_cache=token_cache)
            clip = suno.normalize_clip(raw)

            if clip["status"] and clip["status"] not in ("complete", "streaming"):
                raise suno.ClipProcessing(
                    f"Lagu masih dalam proses pembuatan di Suno "
                    f"(status: {clip['status']}). Coba lagi sebentar lagi."
                )

            self._update(
                job_id,
                title=clip["title"],
                artist=clip["artist"],
                cover_url=clip["cover_url"],
                duration=clip["duration"],
                tags=clip["tags"],
                _lyrics=clip["lyrics"],
                lyrics_available=bool(clip["lyrics"]),
            )

            audio_url, source_kind = self._acquire_audio_url(
                job_id, clip, clip_id, fmt, cookie
            )

            self._update(job_id, status="downloading",
                         step="Mengunduh audio dari Suno…", progress=10)

            def _on_progress(done, total):
                if total:
                    pct = 10 + int(60 * done / total)
                else:
                    pct = 30
                self._update(job_id, progress=min(pct, 70))

            if source_kind == "media":
                # Streaming publik Suno terenkripsi (Mango): ambil lisensi
                # anon, unduh, dekripsi, lalu lanjut seperti file biasa.
                rights = suno.fetch_mango_rights(clip_id)
                enc_path = TMP_DIR / f"{job_id}.enc"
                try:
                    suno.download_file(audio_url, enc_path, on_progress=_on_progress)
                    self._update(job_id, step="Dekripsi stream audio Suno…", progress=72)
                    suno.decrypt_mango_stream(enc_path, src_path, clip_id, rights)
                finally:
                    enc_path.unlink(missing_ok=True)
            else:
                suno.download_file(audio_url, src_path, on_progress=_on_progress)

            probe = converter.probe_audio(src_path)
            if not probe["ok"]:
                raise suno.SunoError(
                    "File audio dari Suno tidak dapat dibaca setelah "
                    "diunduh/didekripsi. Coba lagi sebentar lagi."
                )
            if clip.get("duration") is None and probe.get("duration"):
                self._update(job_id, duration=probe["duration"])

            # Cover untuk metadata tertanam (mp3/m4a).
            use_cover = None
            if job["_embed_metadata"] and clip["cover_url"]:
                try:
                    suno.download_file(clip["cover_url"], cover_path, timeout=30)
                    if cover_path.stat().st_size > 0:
                        use_cover = cover_path
                except Exception:
                    use_cover = None

            file_name = unique_output_name(clip["title"], clip["artist"], clip_id, fmt)
            out_path = DOWNLOADS_DIR / file_name

            meta = {}
            if job["_embed_metadata"]:
                year = (clip["created_at"] or "")[:4]
                meta = {
                    "title": clip["title"],
                    "artist": clip["artist"],
                    "album": "Suno",
                    "genre": clip["tags"][:60] if clip["tags"] else "",
                    "date": year if re.fullmatch(r"\d{4}", year or "") else "",
                    "comment": f"Downloaded with Suno Downloader ({clip_id})",
                }
                if job["_embed_lyrics"] and clip["lyrics"]:
                    meta["lyrics"] = clip["lyrics"]

            self._update(job_id, status="converting",
                         step=f"Mengonversi ke {fmt.upper()}…", progress=85)
            converter.convert(src_path, out_path, fmt, meta=meta, cover_path=use_cover)

            out_probe = converter.probe_audio(out_path)
            if not out_probe["ok"]:
                out_path.unlink(missing_ok=True)
                raise RuntimeError("Hasil konversi tidak valid terbaca ffprobe.")

            file_size = out_path.stat().st_size
            self._update(
                job_id,
                status="done",
                step="Selesai",
                progress=100,
                file_name=file_name,
                file_url="/files/" + urllib.parse.quote(file_name),
                file_size=file_size,
            )
            history_store.add(
                {
                    "clip_id": clip_id,
                    "title": clip["title"],
                    "artist": clip["artist"],
                    "format": fmt,
                    "file_name": file_name,
                    "file_path": file_name,
                    "file_size": file_size,
                    "duration": clip["duration"] or out_probe.get("duration"),
                    "cover_url": clip["cover_url"],
                    "lyrics": clip["lyrics"],
                    "tags": clip["tags"],
                    "source": "cookie" if cookie else "public",
                }
            )
        except suno.SunoError as error:
            self._fail(job_id, str(error))
        except RuntimeError as error:
            self._fail(job_id, str(error))
        except Exception as error:  # pengaman: jangan sampai thread mati diam-diam
            self._fail(job_id, f"Terjadi kesalahan tak terduga: {error}")
        finally:
            for path in (src_path, cover_path):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass


def public_job(job):
    """Salinan job aman untuk API (tanpa cookie & lirik penuh)."""
    return {
        key: job.get(key)
        for key in (
            "job_id", "input", "clip_id", "format", "status", "progress", "step",
            "title", "artist", "cover_url", "duration", "tags",
            "lyrics_available", "file_name", "file_url", "file_size", "error",
            "source_mode", "created_at",
        )
    }


def unique_output_name(title, artist, clip_id, fmt):
    base_name = converter.build_output_name(title, artist, clip_id, fmt)
    stem, dot, ext = base_name.rpartition(".")
    candidate = DOWNLOADS_DIR / base_name
    counter = 2
    while candidate.exists():
        candidate = DOWNLOADS_DIR / f"{stem} ({counter}).{ext}"
        counter += 1
    return candidate.name


_detected_lock = threading.Lock()
_detected_cookie = None  # {"cookie": str, "browser": str, "detectedAt": str}; hanya di memori


def _resolve_request_cookie(body):
    """Cookie manual dari form punya prioritas; lalu cookie hasil deteksi otomatis.

    Return (cookie_str, error_message_or_None).
    """
    manual = (body.get("cookie") or "").strip()
    if manual:
        return manual, None
    if body.get("useDetectedCookie"):
        with _detected_lock:
            current = dict(_detected_cookie) if _detected_cookie else None
        if current:
            return current["cookie"], None
        return None, (
            "Cookie otomatis belum terdeteksi. Klik "
            "'Deteksi Otomatis dari Browser' dulu atau tempel cookie manual."
        )
    return "", None


jobs = JobManager()


def make_zip(job_ids):
    """Buat .zip berisi file hasil job yang selesai. Return nama file zip."""
    files = []
    for job_id in job_ids:
        with jobs._lock:
            job = jobs._jobs.get(job_id)
        if job and job.get("status") == "done" and job.get("file_name"):
            path = DOWNLOADS_DIR / job["file_name"]
            if path.exists():
                files.append((job["file_name"], path))
    if not files:
        raise suno.SunoError("Belum ada file selesai yang bisa di-zip.")
    zip_name = f"suno-downloads-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    zip_path = DOWNLOADS_DIR / "zips" / zip_name
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    used = set()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for arcname, path in files:
            name = arcname
            counter = 2
            while name in used:
                stem, dot, ext = arcname.rpartition(".")
                name = f"{stem} ({counter}).{ext}" if dot else f"{arcname} ({counter})"
                counter += 1
            used.add(name)
            archive.write(path, arcname=name)
    return zip_name


# --------------------------------------------------------------------------
# HTTP Handler
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "SunoDownloader/1.0"

    def log_message(self, fmt, *args):  # log ringkas ke stderr
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    # -- helpers ----------------------------------------------------------

    def _send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._add_cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status, message):
        self._send_json({"error": message}, status=status)

    def _cors_allowed_origin(self):
        """Origin yang diizinkan: halaman file:// ("null") & localhost saja.

        Server hanya bind ke 127.0.0.1, jadi ini aman untuk pemakaian lokal
        dan memungkinkan suno-downloader.html dibuka langsung dari file.
        """
        origin = (self.headers.get("Origin") or "").strip()
        if origin == "null":
            return origin
        if re.fullmatch(r"https?://(localhost|127\.0\.0\.1)(:\d+)?", origin):
            return origin
        return None

    def _add_cors_headers(self):
        origin = self._cors_allowed_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return {}

    def _serve_file(self, path, download=False):
        """Kirim file dengan dukungan Range (untuk <audio> preview)."""
        path = Path(path)
        if not path.is_file():
            self._send_error_json(404, "File tidak ditemukan.")
            return
        size = path.stat().st_size
        range_header = self.headers.get("Range") or ""
        start, end, status = 0, size - 1, 200
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if match and size > 0:
            first, last = match.group(1), match.group(2)
            if first and last:
                start, end = int(first), min(int(last), size - 1)
            elif first:
                start, end = int(first), size - 1
            elif last:
                count = int(last)
                start, end = max(size - count, 0), size - 1
            if 0 <= start <= end < size:
                status = 206
            else:
                start, end, status = 0, size - 1, 200

        content_type, _ = __import__("mimetypes").guess_type(str(path))
        self.send_response(status)
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download:
            encoded = urllib.parse.quote(path.name)
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"suno-audio\"; filename*=UTF-8''{encoded}",
            )
        self._add_cors_headers()
        self.end_headers()
        with open(path, "rb") as handle:
            handle.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = handle.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _resolve_download_path(self, relative):
        """Pastikan path yang diminta benar-benar di dalam downloads/."""
        target = (DOWNLOADS_DIR / relative).resolve()
        if DOWNLOADS_DIR.resolve() not in (target, *target.parents):
            return None
        return target

    # -- routing ------------------------------------------------------------

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if path == "/" or path == "/index.html":
                self._serve_file(STATIC_DIR / "index.html")
            elif path.startswith("/static/"):
                target = (STATIC_DIR / path[len("/static/"):]).resolve()
                if STATIC_DIR.resolve() in (target, *target.parents) and target.is_file():
                    self._serve_file(target)
                else:
                    self._send_error_json(404, "File statis tidak ditemukan.")
            elif path == "/api/health":
                self._send_json({"ok": True, "tools": converter.tools_available()})
            elif path == "/api/cookie-status":
                with _detected_lock:
                    current = dict(_detected_cookie) if _detected_cookie else None
                if current:
                    self._send_json({"detected": True, "browser": current["browser"],
                                     "detectedAt": current["detectedAt"]})
                else:
                    self._send_json({"detected": False})
            elif path == "/api/jobs":
                self._send_json({"jobs": jobs.list()})
            elif path == "/api/history":
                rows = history_store.list()
                for row in rows:
                    if row.get("file_name"):
                        row["file_url"] = "/files/" + urllib.parse.quote(row["file_name"])
                        row["file_exists"] = (DOWNLOADS_DIR / row["file_name"]).exists()
                self._send_json({"history": rows})
            elif path.startswith("/api/jobs/") and path.endswith("/lyrics"):
                job_id = path[len("/api/jobs/"):-len("/lyrics")].strip("/")
                info = jobs.get_lyrics(job_id)
                if info is None:
                    self._send_error_json(404, "Job tidak ditemukan.")
                elif not info["lyrics"]:
                    self._send_error_json(404, "Lagu ini tidak memiliki lirik.")
                else:
                    body = (
                        f"{info['title']}"
                        + (f" — {info['artist']}" if info["artist"] else "")
                        + "\n\n"
                        + info["lyrics"]
                        + "\n"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header(
                        "Content-Disposition",
                        'attachment; filename="lyrics.txt"',
                    )
                    self._add_cors_headers()
                    self.end_headers()
                    self.wfile.write(body)
            elif path.startswith("/api/jobs/"):
                job_id = path[len("/api/jobs/"):].strip("/")
                job = jobs.get(job_id)
                if job:
                    self._send_json({"job": job})
                else:
                    self._send_error_json(404, "Job tidak ditemukan.")
            elif path.startswith("/files/"):
                relative = urllib.parse.unquote(path[len("/files/"):])
                target = self._resolve_download_path(relative)
                if target is None:
                    self._send_error_json(403, "Akses ditolak.")
                else:
                    download = query.get("download", [""])[0] == "1"
                    self._serve_file(target, download=download)
            else:
                self._send_error_json(404, "Endpoint tidak ditemukan.")
        except BrokenPipeError:
            pass
        except Exception as error:  # jangan putus koneksi tanpa pesan
            self._send_error_json(500, f"Terjadi kesalahan server: {error}")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/clipinfo":
                self._handle_clipinfo()
            elif path == "/api/detect-cookie":
                self._handle_detect_cookie()
            elif path == "/api/jobs":
                self._handle_create_job()
            elif path == "/api/batch":
                self._handle_batch()
            elif path == "/api/zip":
                self._handle_zip()
            elif path == "/api/history/clear":
                history_store.clear()
                self._send_json({"ok": True})
            else:
                self._send_error_json(404, "Endpoint tidak ditemukan.")
        except BrokenPipeError:
            pass
        except Exception as error:
            self._send_error_json(500, f"Terjadi kesalahan server: {error}")

    def do_OPTIONS(self):
        self.send_response(204)
        self._add_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        match = re.fullmatch(r"/api/history/(\d+)", path)
        if not match:
            self._send_error_json(404, "Endpoint tidak ditemukan.")
            return
        row_id = int(match.group(1))
        row = history_store.get(row_id)
        history_store.delete(row_id)
        if row and row.get("file_name"):
            try:
                (DOWNLOADS_DIR / row["file_name"]).unlink(missing_ok=True)
            except OSError:
                pass
        self._send_json({"ok": True})

    # -- endpoint implementations -------------------------------------------

    def _handle_detect_cookie(self):
        """Cari cookie __client di profil browser lokal & validasi ke Clerk.

        Nilai cookie TIDAK pernah dikembalikan ke frontend — hanya disimpan
        di memori server dan ditandai lewat useDetectedCookie pada request
        unduhan berikutnya.
        """
        global _detected_cookie
        candidates = cookie_detect.find_candidates()
        if not candidates:
            searched = ", ".join(cookie_detect.searched_browsers())
            self._send_json({
                "found": False,
                "valid": False,
                "message": (
                    "Cookie Suno tidak ditemukan di browser lokal "
                    f"({searched}). Login dulu ke suno.com di browser itu, "
                    "atau tempel cookie manual di bawah."
                ),
            })
            return
        errors = []
        for candidate in candidates:
            try:
                token_cache.get_jwt(candidate["cookie"])
            except suno.CookieInvalid as error:
                errors.append(f"{candidate['browser']}: {error}")
                continue
            detected_at = time.strftime("%H:%M:%S")
            with _detected_lock:
                _detected_cookie = {
                    "cookie": candidate["cookie"],
                    "browser": candidate["browser"],
                    "detectedAt": detected_at,
                }
            self._send_json({
                "found": True,
                "valid": True,
                "browser": candidate["browser"],
                "detectedAt": detected_at,
                "message": f"Cookie valid terdeteksi dari {candidate['browser']}.",
            })
            return
        self._send_json({
            "found": True,
            "valid": False,
            "message": (
                "Cookie ditemukan tapi tidak valid/kedaluwarsa. Login ulang "
                "di browser itu lalu deteksi lagi, atau tempel manual. "
                + " ".join(errors[:2])
            ),
        })

    def _handle_clipinfo(self):
        body = self._read_json_body()
        target = body.get("url") or body.get("id") or ""
        clip_id = suno.extract_clip_id(target)
        if not clip_id and suno.extract_short_code(target):
            try:
                clip_id = suno.resolve_short_link(target)
            except suno.SunoError as error:
                self._send_error_json(502, str(error))
                return
        if not clip_id:
            self._send_error_json(400, "Link/ID lagu Suno tidak valid.")
            return
        cookie, cookie_error = _resolve_request_cookie(body)
        if cookie_error:
            self._send_error_json(400, cookie_error)
            return
        try:
            raw = suno.fetch_clip_raw(clip_id, cookie_str=cookie or None,
                                      token_cache=token_cache)
            clip = suno.normalize_clip(raw)
            clip["downloadable"] = None
            clip["download_reason"] = ""
            if cookie:
                jwt, cookies = suno.get_auth_session(cookie, token_cache)
                ok_dl, reason = suno.probe_downloadable(clip_id, jwt, cookies)
                clip["downloadable"] = ok_dl
                clip["download_reason"] = reason
            if not clip["downloadable"] and (clip.get("media_urls") or []):
                # Jalur stream Mango (lisensi anon) untuk lagu publik siapa pun.
                if suno.probe_mango_stream(clip_id):
                    clip["downloadable"] = True
                    clip["download_reason"] = "" 
            self._send_json({"clip": clip})
        except suno.ClipNotFound as error:
            self._send_error_json(404, str(error))
        except suno.CookieInvalid as error:
            self._send_error_json(401, str(error))
        except suno.SunoError as error:
            self._send_error_json(502, str(error))

    def _validate_download_request(self, body):
        fmt = (body.get("format") or "mp3").lower()
        if fmt not in converter.FORMATS:
            return None, "Format harus mp3, m4a, atau wav."
        if not converter.tools_available()["ffmpeg"]:
            return None, "ffmpeg tidak ditemukan di sistem. Pasang ffmpeg dulu."
        return fmt, None

    def _handle_create_job(self):
        body = self._read_json_body()
        target = (body.get("url") or body.get("id") or "").strip()
        if not target:
            self._send_error_json(400, "URL/ID lagu wajib diisi.")
            return
        fmt, error = self._validate_download_request(body)
        if error:
            self._send_error_json(400, error)
            return
        cookie, cookie_error = _resolve_request_cookie(body)
        if cookie_error:
            self._send_error_json(400, cookie_error)
            return
        job_id = jobs.create(
            clip_input=target,
            fmt=fmt,
            cookie=cookie,
            embed_metadata=body.get("embedMetadata", True),
            embed_lyrics=body.get("embedLyrics", True),
        )
        self._send_json({"job_id": job_id}, status=201)

    def _handle_batch(self):
        body = self._read_json_body()
        text = body.get("text") or ""
        # Satu ID per baris; abaikan baris kosong & duplikat.
        seen = set()
        targets = []
        skipped = []
        for line in str(text).splitlines():
            clip_id = suno.extract_clip_id(line)
            if not clip_id and suno.extract_short_code(line):
                # Link pendek suno.com/s/{code}: ubah ke UUID lagu aslinya.
                try:
                    clip_id = suno.resolve_short_link(line)
                except suno.SunoError as error:
                    skipped.append({"input": line.strip()[:80], "error": str(error)})
                    continue
            if clip_id and clip_id not in seen:
                seen.add(clip_id)
                targets.append(clip_id)
        if not targets:
            self._send_error_json(
                400,
                "Tidak ada link/ID Suno yang valid. "
                "Tempel satu link per baris, contoh: https://suno.com/song/…",
            )
            return
        fmt, error = self._validate_download_request(body)
        if error:
            self._send_error_json(400, error)
            return
        cookie, cookie_error = _resolve_request_cookie(body)
        if cookie_error:
            self._send_error_json(400, cookie_error)
            return
        job_ids = [
            jobs.create(
                clip_input=target,
                fmt=fmt,
                cookie=cookie,
                embed_metadata=body.get("embedMetadata", True),
                embed_lyrics=body.get("embedLyrics", True),
            )
            for target in targets
        ]
        self._send_json({"job_ids": job_ids, "count": len(job_ids), "skipped": skipped}, status=201)

    def _handle_zip(self):
        body = self._read_json_body()
        job_ids = body.get("job_ids") or []
        if not job_ids:
            self._send_error_json(400, "Tidak ada job yang dipilih.")
            return
        try:
            zip_name = make_zip(job_ids)
        except suno.SunoError as error:
            self._send_error_json(400, str(error))
            return
        self._send_json(
            {"zip_url": "/files/zips/" + urllib.parse.quote(zip_name),
             "file_name": zip_name}
        )


def _open_browser(url):
    """Buka halaman aplikasi di browser default (launch dari aplikasi desktop)."""
    try:
        if sys.platform.startswith("win"):
            os.startfile(url)  # noqa: S606 - URL lokal aplikasi sendiri
            return
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        if shutil.which(opener):
            subprocess.Popen(
                [opener, url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
    except Exception:
        pass


def main():
    ensure_dirs()
    tools = converter.tools_available()
    if not tools["ffmpeg"] or not tools["ffprobe"]:
        print(
            "PERINGATAN: ffmpeg/ffprobe tidak ditemukan. "
            "Unduhan akan gagal sampai keduanya terpasang "
            "(Ubuntu/Debian: sudo apt install ffmpeg).",
            file=sys.stderr,
        )
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        print(f"Port {PORT} sudah dipakai — kemungkinan Suno Downloader "
              f"sudah jalan di http://127.0.0.1:{PORT}")
        if not os.environ.get("SUNO_NO_OPEN_BROWSER"):
            _open_browser(f"http://127.0.0.1:{PORT}")
        return
    server.daemon_threads = True
    if not os.environ.get("SUNO_NO_OPEN_BROWSER"):
        _display_host = "127.0.0.1" if HOST in ("0.0.0.0", "::", "") else HOST
        _open_browser(f"http://{_display_host}:{PORT}")
    print("=" * 62)
    print("  Suno Downloader berjalan")
    print(f"  Buka di browser:  http://{HOST}:{PORT}")
    print(f"  Folder unduhan:   {DOWNLOADS_DIR}")
    print(f"  Riwayat (SQLite): {DB_PATH}")
    print("  Tekan Ctrl+C untuk berhenti.")
    print("=" * 62)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBerhenti.")
        server.shutdown()


if __name__ == "__main__":
    main()
