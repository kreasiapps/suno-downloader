"""Riwayat unduhan memakai SQLite (pustaka standar)."""
from __future__ import annotations

import os
import sqlite3
import threading

_SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    clip_id TEXT,
    title TEXT,
    artist TEXT,
    format TEXT,
    file_name TEXT,
    file_path TEXT,
    file_size INTEGER,
    duration REAL,
    cover_url TEXT,
    lyrics TEXT,
    tags TEXT,
    source TEXT,
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
"""


class HistoryStore:
    def __init__(self, db_path):
        self.db_path = str(db_path)
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        with self._connect() as conn:
            conn.execute(_SCHEMA)

    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def add(self, record):
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO downloads
                    (clip_id, title, artist, format, file_name, file_path,
                     file_size, duration, cover_url, lyrics, tags, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.get("clip_id"),
                    record.get("title"),
                    record.get("artist"),
                    record.get("format"),
                    record.get("file_name"),
                    record.get("file_path"),
                    record.get("file_size"),
                    record.get("duration"),
                    record.get("cover_url"),
                    record.get("lyrics"),
                    record.get("tags"),
                    record.get("source"),
                ),
            )
            return cursor.lastrowid

    def list(self, limit=200):
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM downloads ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(row) for row in rows]

    def get(self, row_id):
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM downloads WHERE id = ?", (row_id,)
            ).fetchone()
            return dict(row) if row else None

    def delete(self, row_id):
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM downloads WHERE id = ?", (row_id,))

    def clear(self):
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM downloads")
