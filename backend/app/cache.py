"""Small on-disk cache for model answers, keyed by model + prompt version + exact input."""
import hashlib
import json
import sqlite3
import threading
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "data" / "cache.db"
_PATH.parent.mkdir(exist_ok=True)
_lock = threading.Lock()
_conn = sqlite3.connect(_PATH, check_same_thread=False)
_conn.execute("CREATE TABLE IF NOT EXISTS answers (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
_conn.commit()


def make_key(*parts) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p if isinstance(p, bytes) else str(p).encode())
        h.update(b"\x00")
    return h.hexdigest()


def get(key: str):
    with _lock:
        row = _conn.execute("SELECT value FROM answers WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def put(key: str, value) -> None:
    with _lock:
        _conn.execute("INSERT OR REPLACE INTO answers (key, value) VALUES (?, ?)", (key, json.dumps(value)))
        _conn.commit()
