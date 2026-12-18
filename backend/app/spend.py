"""Running token and cost estimate across all processing runs, persisted so a restart cannot reset it."""
import os
import sqlite3
import threading
from pathlib import Path

from .config import MAX_MODEL_CALLS, PRICE_INPUT_PER_MTOK, PRICE_OUTPUT_PER_MTOK

_PATH = Path(__file__).resolve().parent.parent / "data" / "cache.db"
_PATH.parent.mkdir(exist_ok=True)
_lock = threading.Lock()
_conn = sqlite3.connect(_PATH, check_same_thread=False)
_conn.execute("CREATE TABLE IF NOT EXISTS spend (id INTEGER PRIMARY KEY CHECK (id = 1), input_tokens INTEGER, output_tokens INTEGER)")
_conn.execute("INSERT OR IGNORE INTO spend VALUES (1, 0, 0)")
_conn.execute(
    "CREATE TABLE IF NOT EXISTS call_log (n INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER, latency_ms INTEGER, est_usd REAL)"
)
_conn.commit()

MAX_SPEND_USD = float(os.getenv("MAX_SPEND_USD", "15"))


def add(input_tokens: int, output_tokens: int) -> None:
    with _lock:
        _conn.execute(
            "UPDATE spend SET input_tokens = input_tokens + ?, output_tokens = output_tokens + ?",
            (input_tokens, output_tokens),
        )
        _conn.commit()


def log_call(model: str, input_tokens: int, output_tokens: int, latency_ms: int) -> None:
    """One row per successful request: model, tokens, latency and estimated cost."""
    cost = input_tokens / 1e6 * PRICE_INPUT_PER_MTOK + output_tokens / 1e6 * PRICE_OUTPUT_PER_MTOK
    with _lock:
        _conn.execute(
            "INSERT INTO call_log (at, model, input_tokens, output_tokens, latency_ms, est_usd) VALUES (datetime('now'), ?, ?, ?, ?, ?)",
            (model, input_tokens, output_tokens, latency_ms, round(cost, 6)),
        )
        _conn.commit()


def totals() -> dict:
    with _lock:
        i, o = _conn.execute("SELECT input_tokens, output_tokens FROM spend").fetchone()
    cost = i / 1e6 * PRICE_INPUT_PER_MTOK + o / 1e6 * PRICE_OUTPUT_PER_MTOK
    with _lock:
        n, avg = _conn.execute("SELECT COUNT(*), AVG(latency_ms) FROM call_log").fetchone()
    return {
        "requests": n,
        "avg_latency_ms": round(avg) if avg else None,
        "input_tokens": i,
        "output_tokens": o,
        "estimated_usd": round(cost, 4),
        "limit_usd": MAX_SPEND_USD,
        "prices": {"input_per_mtok": PRICE_INPUT_PER_MTOK, "output_per_mtok": PRICE_OUTPUT_PER_MTOK},
    }


class BudgetExceeded(RuntimeError):
    pass


AVG_CALL_USD_FALLBACK = 0.03  # used for in-flight requests until real calls have been logged


class _Run:
    """The request counter for one processing run, shared by every client and worker thread in it."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls = 0
        self.in_flight = 0


_run = _Run()


def begin_run() -> None:
    """Start a new run: the call limit applies to the whole run, however many clients it creates."""
    with _run.lock:
        _run.calls = 0


def _average_call_usd() -> float:
    with _lock:
        row = _conn.execute("SELECT AVG(est_usd) FROM (SELECT est_usd FROM call_log ORDER BY n DESC LIMIT 50)").fetchone()
    return row[0] if row and row[0] else AVG_CALL_USD_FALLBACK


def reserve_request() -> None:
    """Take one provider request from the run budget, or raise. Retries count too; cache hits never get here.

    Requests already in flight are charged at the recent average cost, so a burst of parallel requests
    cannot all pass the spend check before any of them has recorded its usage. The spend figure is an
    estimate from token counts, not provider billing.
    """
    avg = _average_call_usd()
    spent = totals()["estimated_usd"]
    with _run.lock:
        if _run.calls >= MAX_MODEL_CALLS:
            raise RuntimeError("model call budget for this run reached (MAX_MODEL_CALLS)")
        if spent + (_run.in_flight + 1) * avg >= MAX_SPEND_USD:
            raise BudgetExceeded(f"Spend limit reached: about ${spent:.2f} of ${MAX_SPEND_USD:.2f} (MAX_SPEND_USD in backend/.env). Cached answers still work.")
        _run.calls += 1
        _run.in_flight += 1


def release_request() -> None:
    with _run.lock:
        _run.in_flight = max(0, _run.in_flight - 1)


RESERVE_USD = float(os.getenv("RESERVE_USD", "3"))


def remaining() -> float:
    return MAX_SPEND_USD - totals()["estimated_usd"]


def can_afford_optional() -> bool:
    """Optional work (legend search, second passes, second readings) must leave the reserve for mandatory extraction."""
    return remaining() > RESERVE_USD


def exceeded() -> bool:
    return totals()["estimated_usd"] >= MAX_SPEND_USD
