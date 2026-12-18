"""SQLite persistence for documents, so work survives a server restart."""
import json
import sqlite3
import threading
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "data" / "documents.db"
_PATH.parent.mkdir(exist_ok=True)
_lock = threading.Lock()
_conn = sqlite3.connect(_PATH, check_same_thread=False)
_conn.execute("CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
_conn.commit()


def save(doc_id: str, doc: dict) -> None:
    with _lock:
        _conn.execute("INSERT OR REPLACE INTO documents (id, data) VALUES (?, ?)", (doc_id, json.dumps(doc)))
        _conn.commit()


def remove(doc_id: str) -> None:
    with _lock:
        _conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        _conn.commit()


def load_all() -> dict[str, dict]:
    with _lock:
        rows = _conn.execute("SELECT id, data FROM documents").fetchall()
    return {i: json.loads(d) for i, d in rows}
