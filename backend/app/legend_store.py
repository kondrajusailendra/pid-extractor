"""SQLite persistence for legend regions, convention profiles, entries, approval history and links.

Uses the same database file as the documents. The tables are new, so older databases keep working.
"""
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from .legend_models import ConventionEntry, ConventionProfile, LegendRegion

_PATH = Path(__file__).resolve().parent.parent / "data" / "documents.db"
_PATH.parent.mkdir(exist_ok=True)
_lock = threading.Lock()
_conn = sqlite3.connect(_PATH, check_same_thread=False, timeout=30)
_conn.executescript(
    """
    CREATE TABLE IF NOT EXISTS legend_profiles (
        profile_id TEXT PRIMARY KEY, drawing_id TEXT NOT NULL, scope TEXT NOT NULL, source_doc_id TEXT NOT NULL,
        source_filename TEXT, source_page INTEGER, region_bbox TEXT, extraction_confidence REAL,
        approval_status TEXT NOT NULL, created_at TEXT NOT NULL, approved_at TEXT
    );
    CREATE TABLE IF NOT EXISTS legend_regions (
        id TEXT NOT NULL, profile_id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (profile_id, id)
    );
    CREATE TABLE IF NOT EXISTS legend_entries (
        id TEXT NOT NULL, profile_id TEXT NOT NULL, position INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY (profile_id, id)
    );
    CREATE TABLE IF NOT EXISTS legend_history (
        n INTEGER PRIMARY KEY AUTOINCREMENT, profile_id TEXT NOT NULL, at TEXT NOT NULL, action TEXT NOT NULL, detail TEXT
    );
    CREATE TABLE IF NOT EXISTS legend_links (
        drawing_id TEXT NOT NULL, profile_id TEXT NOT NULL, PRIMARY KEY (drawing_id, profile_id)
    );
    """
)
try:  # databases created before profiles had versions
    _conn.execute("ALTER TABLE legend_profiles ADD COLUMN version INTEGER DEFAULT 1")
except sqlite3.OperationalError:
    pass
_conn.commit()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def save_profile(p: ConventionProfile) -> None:
    with _lock:
        prior = _conn.execute("SELECT version FROM legend_profiles WHERE profile_id = ?", (p.profile_id,)).fetchone()
        if prior:
            p.version = (prior[0] or 1) + 1  # every stored change is a new version
        _conn.execute(
            "INSERT OR REPLACE INTO legend_profiles (profile_id, drawing_id, scope, source_doc_id, source_filename, source_page, "
            "region_bbox, extraction_confidence, approval_status, created_at, approved_at, version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (p.profile_id, p.drawing_id, p.scope, p.source_doc_id, p.source_filename, p.source_page,
             json.dumps(p.region_bbox), p.extraction_confidence, p.approval_status, p.created_at, p.approved_at, p.version),
        )
        _conn.execute("DELETE FROM legend_regions WHERE profile_id = ?", (p.profile_id,))
        _conn.execute("DELETE FROM legend_entries WHERE profile_id = ?", (p.profile_id,))
        _conn.executemany(
            "INSERT INTO legend_regions VALUES (?,?,?)", [(r.id, p.profile_id, r.model_dump_json()) for r in p.regions]
        )
        _conn.executemany(
            "INSERT INTO legend_entries VALUES (?,?,?,?)", [(e.id, p.profile_id, i, e.model_dump_json()) for i, e in enumerate(p.entries)]
        )
        _conn.execute("INSERT OR IGNORE INTO legend_links VALUES (?,?)", (p.drawing_id, p.profile_id))
        _conn.commit()


def load_profile(profile_id: str) -> ConventionProfile | None:
    with _lock:
        row = _conn.execute(
            "SELECT profile_id, drawing_id, scope, source_doc_id, source_filename, source_page, region_bbox, extraction_confidence, "
            "approval_status, created_at, approved_at, version FROM legend_profiles WHERE profile_id = ?", (profile_id,)
        ).fetchone()
        if not row:
            return None
        regions = [r[0] for r in _conn.execute("SELECT data FROM legend_regions WHERE profile_id = ?", (profile_id,))]
        entries = [r[0] for r in _conn.execute("SELECT data FROM legend_entries WHERE profile_id = ? ORDER BY position", (profile_id,))]
    return ConventionProfile(
        profile_id=row[0], drawing_id=row[1], scope=row[2], source_doc_id=row[3], source_filename=row[4] or "",
        source_page=row[5] or 0, region_bbox=json.loads(row[6]) if row[6] else None, extraction_confidence=row[7],
        approval_status=row[8], created_at=row[9], approved_at=row[10], version=row[11] or 1,
        regions=[LegendRegion.model_validate_json(x) for x in regions],
        entries=[ConventionEntry.model_validate_json(x) for x in entries],
    )


def profile_for(drawing_id: str) -> ConventionProfile | None:
    """The drawing's own profile, otherwise the most recent profile linked to it."""
    with _lock:
        rows = _conn.execute(
            "SELECT p.profile_id FROM legend_links l JOIN legend_profiles p ON p.profile_id = l.profile_id "
            "WHERE l.drawing_id = ? ORDER BY (p.drawing_id = l.drawing_id) DESC, p.created_at DESC",
            (drawing_id,),
        ).fetchall()
    return load_profile(rows[0][0]) if rows else None


def link(drawing_id: str, profile_id: str) -> None:
    with _lock:
        _conn.execute("INSERT OR IGNORE INTO legend_links VALUES (?,?)", (drawing_id, profile_id))
        _conn.commit()


def is_linked(drawing_id: str, profile_id: str) -> bool:
    with _lock:
        return _conn.execute("SELECT 1 FROM legend_links WHERE drawing_id = ? AND profile_id = ?", (drawing_id, profile_id)).fetchone() is not None


def unlink(drawing_id: str, profile_id: str) -> None:
    with _lock:
        _conn.execute("DELETE FROM legend_links WHERE drawing_id = ? AND profile_id = ?", (drawing_id, profile_id))
        _conn.commit()


def history(profile_id: str, action: str, detail: dict | None = None) -> None:
    with _lock:
        _conn.execute("INSERT INTO legend_history (profile_id, at, action, detail) VALUES (?,?,?,?)",
                      (profile_id, now(), action, json.dumps(detail or {})))
        _conn.commit()


def get_history(profile_id: str) -> list[dict]:
    with _lock:
        rows = _conn.execute("SELECT at, action, detail FROM legend_history WHERE profile_id = ? ORDER BY n", (profile_id,)).fetchall()
    return [{"at": a, "action": b, "detail": json.loads(c or "{}")} for a, b, c in rows]


def drop_drawing(drawing_id: str) -> None:
    """Remove a drawing's own profiles and its links. Profiles other drawings link to are removed with them."""
    with _lock:
        ids = [r[0] for r in _conn.execute("SELECT profile_id FROM legend_profiles WHERE drawing_id = ?", (drawing_id,))]
        for pid in ids:
            for table in ("legend_regions", "legend_entries", "legend_history", "legend_links"):
                _conn.execute(f"DELETE FROM {table} WHERE profile_id = ?", (pid,))
            _conn.execute("DELETE FROM legend_profiles WHERE profile_id = ?", (pid,))
        _conn.execute("DELETE FROM legend_links WHERE drawing_id = ?", (drawing_id,))
        _conn.commit()
