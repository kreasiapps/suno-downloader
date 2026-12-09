"""Klien API Suno (tidak resmi) — hanya memakai pustaka standar Python.

Ada dua jalur:

1. Publik (tanpa login)
   GET https://studio-api.prod.suno.com/api/clip/{id}
   Mengembalikan metadata lengkap lagu publik (judul, artist, cover, lirik,
   tags, durasi). `audio_url` untuk request anonim adalah
   ".../api/forbidden", tetapi file streaming publik .m4a dapat
   didekripsi lewat lisensi Mango (POST /api/mango/rights, tanpa login)
   — lihat fetch_mango_rights/decrypt_mango_stream di bawah.

2. Dengan Cookie (disarankan untuk mengunduh)
   Cookie browser pengguna (wajib berisi __client) ditukar menjadi JWT sesi
   Clerk lewat https://auth.suno.com, persis seperti yang dilakukan web
   Suno sendiri (pola yang sama dengan proyek gcui-art/suno-api).
   Dengan Bearer token tersebut, API mengembalikan `audio_url` MP3
   bertanda tangan (signed CloudFront URL) yang bisa diunduh & dikonversi.

Cookie tidak pernah ditulis ke disk oleh modul ini.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

API_BASE = "https://studio-api.prod.suno.com"
AUTH_BASE = "https://auth.suno.com"
CLERK_API_VERSION = "2025-11-10"
CLERK_JS_VERSION = "5.117.0"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


class SunoError(Exception):
    """Kesalahan umum saat berkomunikasi dengan Suno."""


class ClipNotFound(SunoError):
    pass


class CookieInvalid(SunoError):
    pass


class AudioLocked(SunoError):
    pass


class ClipProcessing(SunoError):
    pass


def extract_clip_id(text):
    """Ambil UUID clip dari URL Suno / teks bebas. None jika tidak ada."""
    if not text:
        return None
    match = UUID_RE.search(str(text))
    return match.group(0).lower() if match else None


def parse_cookie_string(raw):
    """Ubah string cookie menjadi dict {nama: nilai}.

    Menerima format lengkap ("a=1; __client=xyz; b=2") maupun nilai
    __client saja (tanpa "nama=").
    """
    cookies = {}
    if not raw:
        return cookies
    text = str(raw).strip()
    for part in text.replace("\n", " ").split(";"):
        part = part.strip()
        if "=" in part:
            name, value = part.split("=", 1)
            cookies[name.strip()] = value.strip()
    if not cookies and text and "=" not in text:
        cookies["__client"] = text
    return cookies


def _request(url, method="GET", headers=None, data=None, timeout=30):
    request = urllib.request.Request(
        url, method=method, headers=headers or {}, data=data
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, response.headers, response.read()


def _get_json(url, headers=None):
    """Return (status, parsed_json_or_None). HTTPError ditangkap, bukan dilempar."""
    try:
        _, _, body = _request(url, headers=headers)
    except urllib.error.HTTPError as error:
        return error.code, None
    except Exception:
        return 0, None
    try:
        return 200, json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return 200, None


class TokenCache:
    """Cache JWT Clerk per cookie. Token Clerk berumur pendek, jadi TTL kecil."""

    TTL_SECONDS = 40

    def __init__(self):
        self._cache = {}

    def get_jwt(self, cookie_str):
        """Return (jwt, cookies_dict). Lempar CookieInvalid bila gagal."""
        cookies = parse_cookie_string(cookie_str)
        client_token = cookies.get("__client")
        if not client_token:
            raise CookieInvalid(
                "Cookie harus berisi __client. Salin ulang dari DevTools "
                "browser (lihat petunjuk di halaman)."
            )
        key = hashlib.sha256(str(cookie_str).encode("utf-8")).hexdigest()
        cached = self._cache.get(key)
        if cached and cached[1] > time.time():
            return cached[0], cookies
        jwt = self._exchange(client_token, cookies)
        self._cache[key] = (jwt, time.time() + self.TTL_SECONDS)
        return jwt, cookies

    def _exchange(self, client_token, cookies):
        device_id = cookies.get("ajs_anonymous_id") or str(uuid.uuid4())
        query = urllib.parse.urlencode(
            {
                "__clerk_api_version": CLERK_API_VERSION,
                "_clerk_js_version": CLERK_JS_VERSION,
            }
        )
        base_headers = {
            "Authorization": client_token,
            "User-Agent": USER_AGENT,
            "Device-Id": f'"{device_id}"',
            "Accept": "application/json",
            # Clerk mewajibkan __client juga dikirim sebagai Cookie header
            # (bukan hanya Authorization) — sama seperti web Suno sendiri.
            "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()),
        }
        # 1) Cari session id aktif dari cookie __client.
        try:
            _, _, body = _request(
                f"{AUTH_BASE}/v1/client?{query}", headers=base_headers
            )
            data = json.loads(body.decode("utf-8", "replace"))
        except Exception as error:
            raise CookieInvalid(
                "Cookie Suno tidak valid atau sudah kedaluwarsa. "
                "Ambil ulang cookie __client dari browser."
            ) from error
        session_id = ((data.get("response") or {}).get("last_active_session_id"))
        if not session_id:
            raise CookieInvalid(
                "Cookie Suno tidak valid atau sudah kedaluwarsa. "
                "Pastikan kamu sudah login di suno.com, lalu salin ulang __client."
            )
        # 2) Tukarkan session id menjadi JWT.
        try:
            _, _, body = _request(
                f"{AUTH_BASE}/v1/client/sessions/{urllib.parse.quote(str(session_id))}/tokens?{query}",
                method="POST",
                headers={**base_headers, "Content-Type": "application/json"},
                data=json.dumps({}).encode("utf-8"),
            )
            data = json.loads(body.decode("utf-8", "replace"))
        except Exception as error:
            raise CookieInvalid(
                "Gagal membuat token sesi Suno dari cookie. "
                "Coba salin ulang cookie __client dari browser."
            ) from error
        jwt = data.get("jwt")
        if not jwt:
            raise CookieInvalid(
                "Gagal membuat token sesi Suno dari cookie (respons kosong)."
            )
        return jwt


def _check_clip_response(status, data):
    if status in (401, 403):
        raise CookieInvalid(
            "Sesi Suno ditolak server. Cookie kemungkinan kedaluwarsa — "
            "salin ulang __client dari browser."
        )
    if (
        status == 404
        or data is None
        or (isinstance(data, dict) and data.get("detail"))
    ):
        raise ClipNotFound(
            "Lagu tidak ditemukan atau bersifat pribadi. "
            "Jika ini lagumu, aktifkan mode Cookie."
        )
    return data


def get_clip_public(clip_id):
    """Metadata clip publik tanpa login."""
    status, data = _get_json(
        f"{API_BASE}/api/clip/{clip_id}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    return _check_clip_response(status, data)


def get_clip_auth(clip_id, jwt, cookies):
    """Metadata + audio_url bertanda tangan, memakai JWT sesi."""
    device_id = cookies.get("ajs_anonymous_id") or str(uuid.uuid4())
    cookie_header = "; ".join(f"{k}={v}" for k, v in cookies.items())
    headers = {
        "Authorization": f"Bearer {jwt}",
        "Cookie": cookie_header,
        "User-Agent": USER_AGENT,
        "Device-Id": f'"{device_id}"',
        "x-suno-client": "Android prerelease-4nt180t 1.0.42",
        "X-Requested-With": "com.suno.android",
        "Accept": "application/json",
    }
    status, data = _get_json(f"{API_BASE}/api/clip/{clip_id}", headers=headers)
    return _check_clip_response(status, data)


def fetch_clip_raw(clip_id, cookie_str=None, token_cache=None):
    """Ambil JSON clip mentah. Dengan cookie bila diberikan, else publik."""
    if cookie_str:
        cache = token_cache or TokenCache()
        jwt, cookies = cache.get_jwt(cookie_str)
        return get_clip_auth(clip_id, jwt, cookies)
    return get_clip_public(clip_id)


def normalize_clip(raw):
    """Bentuk JSON clip Suno menjadi dict ringkas untuk aplikasi."""
    metadata = raw.get("metadata") or {}
    lyrics = ""
    prompt = (metadata.get("prompt") or "").strip()
    # Untuk mode instrumental, prompt berisi deskripsi, bukan lirik.
    if prompt and not metadata.get("make_instrumental"):
        lyrics = prompt
    audio_url = raw.get("audio_url") or ""
    audio_locked = (not audio_url) or ("/api/forbidden" in audio_url)
    duration = metadata.get("duration")
    return {
        "id": raw.get("id"),
        "title": raw.get("title") or "Tanpa Judul",
        "artist": raw.get("display_name") or "",
        "handle": raw.get("handle") or "",
        "cover_url": raw.get("image_large_url") or raw.get("image_url") or "",
        "audio_url": audio_url,
        "audio_locked": audio_locked,
        "video_url": raw.get("video_url") or "",
        "media_urls": raw.get("media_urls") or [],
        "status": raw.get("status") or "",
        "is_public": bool(raw.get("is_public")),
        "model": raw.get("model_name") or raw.get("major_model_version") or "",
        "created_at": raw.get("created_at") or "",
        "duration": float(duration) if isinstance(duration, (int, float)) else None,
        "tags": (metadata.get("tags") or "").strip(),
        "lyrics": lyrics,
        "gpt_description_prompt": (metadata.get("gpt_description_prompt") or "").strip(),
        "make_instrumental": bool(metadata.get("make_instrumental")),
        "explicit": bool(raw.get("explicit")),
        "play_count": raw.get("play_count"),
    }


def resolve_audio_source(clip):
    """Pilih URL audio terbaik dari clip yang sudah dinormalisasi.

    Return (url, kind) dengan kind: 'signed' | 'media' | 'video',
    atau (None, None) bila tidak ada sumber sama sekali.
    """
    audio_url = clip.get("audio_url") or ""
    if audio_url and "/api/forbidden" not in audio_url:
        return audio_url, "signed"
    for media in clip.get("media_urls") or []:
        url = media.get("url")
        if url:
            return url, "media"
    if clip.get("video_url"):
        return clip["video_url"], "video"
    return None, None


def _download_headers(jwt, cookies):
    device_id = cookies.get("ajs_anonymous_id") or str(uuid.uuid4())
    return {
        "Authorization": f"Bearer {jwt}",
        "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()),
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Device-Id": f'"{device_id}"',
        "Affiliate-Id": "undefined",
        "x-suno-client": "Android prerelease-4nt180t 1.0.42",
        "X-Requested-With": "com.suno.android",
    }


def get_auth_session(cookie_str, token_cache=None):
    """Return (jwt, cookies_dict) untuk cookie Suno yang diberikan."""
    cache = token_cache or TokenCache()
    return cache.get_jwt(cookie_str)


def _download_rejection(data):
    """Terjemahkan penolakan unduhan Suno menjadi pesan yang jelas."""
    reason = str(data.get("reason") or "")
    message = str(data.get("message") or "")
    if reason == "no_permission":
        return (
            "Kamu tidak punya izin mengunduh lagu ini di Studio. "
            "Suno hanya mengizinkan unduhan audio untuk lagu milikmu sendiri."
        )
    detail = message or reason or "ditolak Suno"
    suffix = f" ({reason})" if reason and reason not in message else ""
    return f"Suno menolak unduhan lagu ini: {detail}{suffix}"


def request_download_url(clip_id, fmt, jwt, cookies, timeout=240, on_processing=None):
    """Minta URL unduh resmi: GET /api/download/clip/{id}?format=...

    Suno menyiapkan file di servernya (status 'processing' -> 'ready'),
    jadi fungsi ini polling sampai URL siap atau timeout.
    """
    headers = _download_headers(jwt, cookies)
    url = f"{API_BASE}/api/download/clip/{clip_id}?format={urllib.parse.quote(fmt)}"
    deadline = time.time() + timeout
    notified = False
    while True:
        status, data = _get_json(url, headers=headers)
        if status == 401:
            raise CookieInvalid(
                "Sesi Suno ditolak endpoint unduhan. Cookie kemungkinan "
                "kedaluwarsa — deteksi ulang atau salin ulang __client."
            )
        if status == 403:
            raise AudioLocked(
                f"Suno menolak pembuatan file {fmt.upper()} untuk lagu ini "
                "(HTTP 403, biasanya fitur langganan/Studio)."
            )
        if not isinstance(data, dict):
            raise SunoError(
                f"Endpoint unduhan Suno tidak merespons normal (HTTP {status})."
            )
        if data.get("ok") is False:
            if str(data.get("reason") or "") == "rate_limited" and time.time() < deadline:
                # Suno membatasi unduhan paralel/batch — tunggu lalu coba lagi.
                if not notified:
                    notified = True
                    if on_processing:
                        on_processing()
                time.sleep(10)
                continue
            raise AudioLocked(_download_rejection(data))
        if data.get("detail") and status >= 400:
            raise SunoError(f"Suno menolak unduhan: {data['detail']}")
        download_url = data.get("download_url") or ""
        if download_url and data.get("status") in (None, "ready"):
            return download_url
        if data.get("status") == "processing":
            if not notified:
                notified = True
                if on_processing:
                    on_processing()
            if time.time() >= deadline:
                raise SunoError(
                    "Suno terlalu lama menyiapkan file unduhan. Coba lagi sebentar lagi."
                )
            time.sleep(4)
            continue
        if time.time() >= deadline:
            raise SunoError(
                "Suno tidak kunjung menyiapkan file unduhan. Coba lagi sebentar lagi."
            )
        time.sleep(4)


def probe_downloadable(clip_id, jwt, cookies):
    """Satu kali cek izin unduh (format mp3). Return (bool, reason_id)."""
    headers = _download_headers(jwt, cookies)
    url = f"{API_BASE}/api/download/clip/{clip_id}?format=mp3"
    status, data = _get_json(url, headers=headers)
    if status == 401:
        return False, "Sesi Suno ditolak (cookie kedaluwarsa?)."
    if status == 403:
        return False, "Endpoint unduhan menolak akses (403)."
    if not isinstance(data, dict):
        return False, f"Endpoint unduhan tidak merespons (HTTP {status})."
    if data.get("ok") is False:
        return False, _download_rejection(data)
    if data.get("status") in ("ready", "processing") or data.get("download_url"):
        return True, ""
    return False, "Status unduhan tidak dikenal dari Suno."


def _mango_headers():
    return {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }


def fetch_mango_rights(clip_id, content_type="clip"):
    """Ambil lisensi stream Mango: POST /api/mango/rights (tanpa login).

    Return dict {key, iv, glt}. Key & IV adalah kunci AES-CTR stream
    yang terbungkus AES-GCM (kunci GCM = SHA-256(glt), AAD = clip id) —
    skema yang sama persis dengan web player Suno.
    """
    url = f"{API_BASE}/api/mango/rights"
    payload = json.dumps(
        {"content_params": {"content_id": clip_id, "content_type": content_type}}
    ).encode("utf-8")
    try:
        _, _, body = _request(url, method="POST", headers=_mango_headers(), data=payload)
    except urllib.error.HTTPError as error:
        raise SunoError(
            f"Server lisensi Suno (Mango) menolak permintaan (HTTP {error.code})."
        ) from error
    except Exception as error:
        raise SunoError(f"Gagal menghubungi server lisensi Suno: {error}") from error
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except Exception as error:
        raise SunoError("Respons server lisensi Suno tidak valid.") from error
    if not all(data.get(k) for k in ("key", "iv", "glt")):
        raise SunoError("Respons lisensi Suno tidak lengkap (key/iv/glt kosong).")
    return data


def _unwrap_mango_blob(blob_b64, gcm_key, clip_id):
    """Buka satu blob AES-GCM (format: IV12 || ciphertext+tag), AAD=clip_id."""
    import base64

    blob = base64.b64decode(blob_b64)
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        return _unwrap_mango_blob_via_node(blob, gcm_key, clip_id)
    return AESGCM(gcm_key).decrypt(blob[:12], blob[12:], clip_id.encode("utf-8"))


def _unwrap_mango_blob_via_node(blob, gcm_key, clip_id):
    """Fallback unwrap AES-GCM lewat `node` (crypto.createDecipheriv)."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        raise SunoError(
            "Dekripsi stream Suno butuh library Python 'cryptography' "
            "(atau node terpasang). Pasang: pip install cryptography"
        )
    script = (
        "const c=require('crypto');"
        "const iv=Buffer.from(process.argv[1],'hex');"
        "const tag=Buffer.from(process.argv[2],'hex');"
        "const data=Buffer.from(process.argv[3],'hex');"
        "const key=Buffer.from(process.argv[4],'hex');"
        "const aad=Buffer.from(process.argv[5],'utf8');"
        "const d=c.createDecipheriv('aes-256-gcm',key,iv);"
        "d.setAAD(aad);d.setAuthTag(tag);"
        "const out=Buffer.concat([d.update(data),d.final()]);"
        "process.stdout.write(out.toString('hex'));"
    )
    proc = subprocess.run(
        [node, "-e", script, blob[:12].hex(), blob[-16:].hex(),
         blob[12:-16].hex(), gcm_key.hex(), clip_id],
        capture_output=True, text=True, timeout=30,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise SunoError("Dekripsi kunci stream Suno gagal (node fallback).")
    return bytes.fromhex(proc.stdout.strip())


def decrypt_mango_stream(src_path, dst_path, clip_id, rights):
    """Dekripsi file streaming Mango (AES-CTR) menjadi mp4/opus biasa."""
    gcm_key = hashlib.sha256(str(rights["glt"]).encode("utf-8")).digest()
    ctr_key = _unwrap_mango_blob(rights["key"], gcm_key, clip_id)
    ctr_iv = _unwrap_mango_blob(rights["iv"], gcm_key, clip_id)
    if len(ctr_iv) != 16:
        raise SunoError("IV stream Suno hasil dekripsi tidak valid.")
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError:
        Cipher = None
    if Cipher is not None:
        decryptor = Cipher(algorithms.AES(ctr_key), modes.CTR(ctr_iv)).decryptor()
        with open(src_path, "rb") as fin, open(dst_path, "wb") as fout:
            while True:
                chunk = fin.read(1024 * 1024)
                if not chunk:
                    break
                fout.write(decryptor.update(chunk))
            fout.write(decryptor.finalize())
        return dst_path
    import shutil
    import subprocess

    openssl = shutil.which("openssl")
    if not openssl:
        raise SunoError(
            "Dekripsi stream Suno butuh library Python 'cryptography' "
            "atau openssl. Pasang: pip install cryptography (disarankan)"
        )
    bits = {16: "128", 24: "192", 32: "256"}.get(len(ctr_key))
    if not bits:
        raise SunoError("Kunci stream Suno hasil dekripsi berukuran tidak valid.")
    proc = subprocess.run(
        [openssl, "enc", f"-aes-{bits}-ctr", "-d",
         "-K", ctr_key.hex(), "-iv", ctr_iv.hex(),
         "-in", str(src_path), "-out", str(dst_path)],
        capture_output=True, text=True, timeout=600,
    )
    if proc.returncode != 0:
        raise SunoError("Dekripsi stream Suno via openssl gagal.")
    return dst_path


def probe_mango_stream(clip_id):
    """True bila lisensi stream Mango anon tersedia untuk clip ini."""
    try:
        rights = fetch_mango_rights(clip_id)
        return bool(rights.get("key") and rights.get("iv") and rights.get("glt"))
    except Exception:
        return False


SHORT_LINK_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:suno\.com|app\.suno\.ai)/s/([A-Za-z0-9_-]{4,})"
)

_short_link_cache = {}


def extract_short_code(text):
    """Kode dari link pendek suno.com/s/{code} (atau None)."""
    if not text:
        return None
    match = SHORT_LINK_RE.search(str(text))
    return match.group(1) if match else None


def resolve_short_link(code_or_text):
    """Ubah link pendek suno.com/s/{code} menjadi UUID clip asli.

    Link pendek Suno melakukan satu redirect HTTP ke /song/{uuid};
    UUID diambil dari URL tujuan akhir (body halaman tidak diunduh).
    Hasil disimpan di cache memori per kode.
    """
    code = extract_short_code(code_or_text)
    if not code and code_or_text and "/" not in str(code_or_text):
        code = str(code_or_text).strip()
    if not code:
        raise SunoError("Kode link pendek Suno tidak ditemukan.")
    if code in _short_link_cache:
        return _short_link_cache[code]
    url = f"https://suno.com/s/{urllib.parse.quote(code)}"
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            final_url = response.geturl()
    except urllib.error.HTTPError as error:
        raise SunoError(
            f"Link pendek Suno tidak valid atau sudah tidak berlaku (HTTP {error.code})."
        ) from error
    except Exception as error:
        raise SunoError(f"Gagal membuka link pendek Suno: {error}") from error
    clip_id = extract_clip_id(final_url)
    if not clip_id:
        raise SunoError("Link pendek Suno tidak mengarah ke lagu yang valid.")
    _short_link_cache[code] = clip_id
    return clip_id


def download_file(url, dest_path, on_progress=None, timeout=120):
    """Unduh file ke dest_path dengan stream. on_progress(done, total|None)."""
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://suno.com/",
        "Accept": "*/*",
    }
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            total_header = response.headers.get("Content-Length")
            total = int(total_header) if total_header and total_header.isdigit() else None
            done = 0
            with open(dest_path, "wb") as out:
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if on_progress:
                        on_progress(done, total)
    except urllib.error.HTTPError as error:
        raise SunoError(f"Gagal mengunduh audio dari Suno (HTTP {error.code}).") from error
    except Exception as error:
        raise SunoError(f"Gagal mengunduh audio dari Suno: {error}") from error
    return done
