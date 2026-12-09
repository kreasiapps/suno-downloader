"""Deteksi otomatis cookie Suno (__client) dari profil browser lokal.

Halaman web tidak bisa membaca cookie domain lain (same-origin policy),
jadi deteksi dilakukan server lokal dengan membaca cookie store browser
di komputer yang sama:

- Firefox: cookies.sqlite (plaintext) — semua OS.
- Chrome / Chromium / Brave / Edge di Linux: file Cookies terenkripsi
  format v10, didekripsi dengan kata sandi Safe Storage ("peanuts" untuk
  basic password store, atau dari keyring via secretstorage bila ada).

Hasil modul ini hanya dipakai server (validasi Clerk & download).
Nilai cookie tidak pernah dikembalikan ke frontend.
"""
from __future__ import annotations

import glob
import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

SUNO_COOKIE = "__client"
ANON_COOKIE = "ajs_anonymous_id"

_CHROME_BASES = [
    ("Google Chrome", ".config/google-chrome", "chrome"),
    ("Chromium", ".config/chromium", "chromium"),
    ("Brave", ".config/BraveSoftware/Brave-Browser", "brave"),
    ("Microsoft Edge", ".config/microsoft-edge", "microsoft-edge"),
]


def _home():
    return os.path.expanduser("~")


def searched_browsers():
    labels = []
    if sys.platform.startswith("linux"):
        labels += [name for name, _, _ in _CHROME_BASES]
    labels.append("Firefox")
    return labels


def _copy_db(path):
    """Salin DB browser (sering terkunci saat browser jalan) ke file temp."""
    tmp = tempfile.NamedTemporaryFile(
        prefix="sunodl-cookies-", suffix=".db", delete=False
    )
    tmp.close()
    try:
        shutil.copyfile(path, tmp.name)
        return tmp.name
    except Exception:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
        return None


def _read_rows(db_path, query):
    copied = _copy_db(db_path)
    if not copied:
        return []
    try:
        conn = sqlite3.connect(f"file:{copied}?mode=ro", uri=True)
        try:
            return conn.execute(query).fetchall()
        finally:
            conn.close()
    except Exception:
        return []
    finally:
        try:
            os.unlink(copied)
        except OSError:
            pass


def _build_cookie_str(client_value, anon_value):
    parts = [f"__client={client_value}"]
    if anon_value:
        parts.append(f"ajs_anonymous_id={anon_value}")
    return "; ".join(parts)


def _not_expired(expiry_unix):
    return not expiry_unix or expiry_unix > time.time()


# ---------------------------------------------------------------------------
# Firefox
# ---------------------------------------------------------------------------

def _firefox_profiles():
    roots = []
    if sys.platform.startswith("linux"):
        roots += [
            os.path.join(_home(), ".mozilla/firefox"),
            os.path.join(_home(), "snap/firefox/common/.mozilla/firefox"),
        ]
    elif sys.platform == "darwin":
        roots += [os.path.join(_home(), "Library/Application Support/Firefox/Profiles")]
    elif sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            roots += [os.path.join(appdata, "Mozilla/Firefox/Profiles")]
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            roots += [os.path.join(local, "Mozilla/Firefox/Profiles")]
    profiles = []
    for root in roots:
        profiles += glob.glob(os.path.join(root, "*.default*"))
        profiles += glob.glob(os.path.join(root, "*"))
    seen = set()
    result = []
    for profile in profiles:
        if profile not in seen and os.path.isdir(profile):
            seen.add(profile)
            result.append(profile)
    return result


def _firefox_candidates():
    out = []
    for profile in _firefox_profiles():
        db = os.path.join(profile, "cookies.sqlite")
        if not os.path.exists(db):
            continue
        rows = _read_rows(
            db,
            "SELECT name, value, expiry FROM moz_cookies "
            "WHERE host LIKE '%suno.com' "
            "AND name IN ('__client', 'ajs_anonymous_id')",
        )
        client = anon = None
        for name, value, expiry in rows:
            if not value or not _not_expired(expiry):
                continue
            if name == SUNO_COOKIE:
                client = value
            elif name == ANON_COOKIE:
                anon = value
        if client:
            out.append(
                {"browser": "Firefox", "cookie": _build_cookie_str(client, anon)}
            )
    return out


# ---------------------------------------------------------------------------
# Chrome family (Linux, format v10)
# ---------------------------------------------------------------------------

def _keyring_passwords(app_key):
    """Ambil kata sandi Safe Storage dari keyring (GNOME/KDE), maks 3 detik."""
    result = []

    def _work():
        try:
            import secretstorage  # opsional, tidak selalu terpasang

            bus = secretstorage.get_user_secret_service()
            for item in bus.search_items({"application": app_key}):
                try:
                    password = item.get_secret().decode("utf-8", "replace")
                    if password:
                        result.append(password)
                except Exception:
                    continue
            if not result:
                for item in bus.get_all_items():
                    try:
                        if "Safe Storage" in (item.get_label() or ""):
                            password = item.get_secret().decode("utf-8", "replace")
                            if password:
                                result.append(password)
                                break
                    except Exception:
                        continue
        except Exception:
            pass

    thread = threading.Thread(target=_work, daemon=True)
    thread.start()
    thread.join(timeout=3)
    if not result and shutil.which("secret-tool"):
        try:
            proc = subprocess.run(
                ["secret-tool", "search", "--all", "application", app_key],
                capture_output=True, text=True, timeout=10,
            )
            for line in (proc.stdout or "").splitlines():
                if line.startswith("secret ="):
                    password = line.split("=", 1)[1].strip()
                    if password:
                        result.append(password)
        except Exception:
            pass
    return result


def _aes128_cbc_decrypt(key, iv, data):
    if not data or len(data) % 16:
        return None
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        return decryptor.update(data) + decryptor.finalize()
    except ImportError:
        pass
    except Exception:
        return None
    try:
        proc = subprocess.run(
            [
                "openssl", "enc", "-d", "-aes-128-cbc",
                "-K", key.hex(), "-iv", iv.hex(), "-nopad",
            ],
            input=data,
            capture_output=True,
            timeout=15,
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
    except Exception:
        pass
    return None


def _decrypt_chrome_value(encrypted, passwords):
    if not encrypted:
        return None
    payload = encrypted[3:] if encrypted[:3] in (b"v10", b"v11") else encrypted
    for password in passwords:
        key = hashlib.pbkdf2_hmac(
            "sha1", password.encode("utf-8"), b"saltysalt", 1, 16
        )
        plain = _aes128_cbc_decrypt(key, b" " * 16, payload)
        if not plain:
            continue
        pad = plain[-1]
        if 1 <= pad <= 16 and plain[-pad:] == bytes([pad]) * pad:
            plain = plain[:-pad]
        try:
            text = plain.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if len(text) >= 20 and all(32 <= ord(ch) <= 126 for ch in text):
            return text
    return None


def _chrome_candidates():
    if not sys.platform.startswith("linux"):
        return []
    out = []
    for label, rel_path, app_key in _CHROME_BASES:
        base = os.path.join(_home(), rel_path)
        if not os.path.isdir(base):
            continue
        passwords = ["peanuts"]
        passwords += [pw for pw in _keyring_passwords(app_key) if pw not in passwords]
        profile_dirs = [os.path.join(base, "Default")]
        profile_dirs += sorted(glob.glob(os.path.join(base, "Profile *")))
        for profile in profile_dirs:
            found_here = False
            for db_rel in ("Cookies", os.path.join("Network", "Cookies")):
                db = os.path.join(profile, db_rel)
                if not os.path.exists(db):
                    continue
                rows = _read_rows(
                    db,
                    "SELECT name, encrypted_value, value, expires_utc FROM cookies "
                    "WHERE host_key LIKE '%suno.com' "
                    "AND name IN ('__client', 'ajs_anonymous_id') "
                    "ORDER BY expires_utc DESC",
                )
                client = anon = None
                for name, encrypted, plain, expires_utc in rows:
                    if expires_utc and expires_utc > 0:
                        unix_expiry = expires_utc / 1_000_000 - 11644473600
                        if unix_expiry < time.time():
                            continue
                    value = None
                    if plain:
                        value = plain.decode("utf-8", "replace") if isinstance(plain, bytes) else str(plain)
                    elif encrypted:
                        value = _decrypt_chrome_value(encrypted, passwords)
                    if not value:
                        continue
                    if name == SUNO_COOKIE and not client:
                        client = value
                    elif name == ANON_COOKIE and not anon:
                        anon = value
                if client:
                    out.append(
                        {
                            "browser": label,
                            "cookie": _build_cookie_str(client, anon),
                        }
                    )
                    found_here = True
                    break
            if found_here:
                break
    return out


# ---------------------------------------------------------------------------

def find_candidates():
    """Semua kandidat cookie Suno dari browser lokal (belum divalidasi).

    Return list dict {browser, cookie} — cookie dalam format header.
    Duplikat (cookie sama dari beberapa profil) dibuang.
    """
    candidates = _chrome_candidates() + _firefox_candidates()
    seen = set()
    unique = []
    for candidate in candidates:
        if candidate["cookie"] not in seen:
            seen.add(candidate["cookie"])
            unique.append(candidate)
    return unique
