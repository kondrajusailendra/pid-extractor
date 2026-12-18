import io
from datetime import datetime, timezone
import json
import os
import re
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fitz
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel

from . import legend, legend_store, spend, store
from .config import CROP_CONFIG
from .checks import run_checks
from .connect import associate
from .export import build_workbook
from .extras import extract_extras, text_layer_words
from .fusion import fuse_instruments, iou
from .ingest import analyze_page, detect_symbols, render_crop
from .raster import detect_symbols_raster
from .validate import EDITABLE, all_records, norm

DATA = Path(__file__).resolve().parent.parent / "data"
DATA.mkdir(exist_ok=True)

app = FastAPI(title="P&ID extraction API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

DOCS: dict[str, dict] = {k: v for k, v in store.load_all().items() if (DATA / f"{k}.pdf").exists()}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _doc(doc_id: str) -> dict:
    if doc_id not in DOCS:
        raise HTTPException(404, "unknown document")
    return DOCS[doc_id]


def _page(doc_id: str) -> fitz.Page:
    return fitz.open(DATA / f"{doc_id}.pdf")[0]


def _save(doc_id: str) -> None:
    store.save(doc_id, DOCS[doc_id])


def _add_usage(d: dict, u: dict) -> None:
    cur = d.get("usage") or {}
    d["usage"] = {
        "model": u["model"],
        "calls": cur.get("calls", 0) + u["calls"],
        "cache_hits": cur.get("cache_hits", 0) + u["cache_hits"],
        "input_tokens": cur.get("input_tokens", 0) + u["input_tokens"],
        "output_tokens": cur.get("output_tokens", 0) + u["output_tokens"],
    }


@app.get("/api/health")
def health():
    from .llm import MODEL, PROVIDER

    return {"ok": True, "provider": PROVIDER, "model": MODEL}


@app.get("/api/spend")
def spend_status():
    """Estimated spend across all runs against the configured limit. Cached answers cost nothing."""
    return spend.totals()


def _register(raw: bytes, name: str, extra: dict | None = None) -> dict:
    if not raw.startswith(b"%PDF"):
        raise HTTPException(400, f"{name}: not a PDF")
    doc_id = uuid.uuid4().hex[:12]
    path = DATA / f"{doc_id}.pdf"
    path.write_bytes(raw)
    try:
        page = _page(doc_id)
        info = analyze_page(page)
        symbols = detect_symbols(page)
        if not symbols and info["kind"] == "raster":
            try:  # scanned page: find symbol candidates from the image instead of vector paths
                symbols = detect_symbols_raster(page)
            except Exception:
                symbols = []
        words = text_layer_words(page) if info["kind"] == "text_vector" else []
        page_type = legend.classify_page(page, len(symbols))
    except Exception:
        path.unlink(missing_ok=True)
        raise HTTPException(400, f"{name}: could not open PDF")
    DOCS[doc_id] = {
        "name": name, "info": info, "symbols": symbols, "reads": {}, "usage": {},
        "reviews": {}, "verify": {}, "fusion": {}, "coverage": None, "extras": None, "text_words": words,
        "page_type": page_type, **(extra or {}),
    }
    _save(doc_id)
    return {"id": doc_id, "name": name, "info": info, "symbol_count": len(symbols), "page_type": page_type, **(extra or {})}


MAX_PAGES_PER_PDF = int(os.getenv("MAX_PAGES_PER_PDF", "12"))


def _register_pdf(raw: bytes, name: str) -> tuple[list[dict], list[dict]]:
    """Register a PDF. A multi-page PDF becomes one drawing per page, so no page is silently ignored.

    Each page is classified from its content (drawing, legend or reference). A legend page is offered as a
    companion to the other pages of the same file; it is used only after an engineer confirms it.
    """
    if not raw.startswith(b"%PDF"):
        raise HTTPException(400, f"{name}: not a PDF")
    try:
        src = fitz.open(stream=raw, filetype="pdf")
    except Exception:
        raise HTTPException(400, f"{name}: could not open PDF")
    n = len(src)
    if n <= 1:
        return [_register(raw, name)], []
    docs, skipped = [], []
    for i in range(min(n, MAX_PAGES_PER_PDF)):
        part = fitz.open()
        part.insert_pdf(src, from_page=i, to_page=i)
        docs.append(_register(part.tobytes(), f"{name} (page {i + 1} of {n})", {"source_file": name, "source_page": i + 1, "page_count": n}))
    for i in range(MAX_PAGES_PER_PDF, n):
        skipped.append({"name": f"{name} (page {i + 1} of {n})", "reason": f"more than {MAX_PAGES_PER_PDF} pages (MAX_PAGES_PER_PDF)"})
    legends = [d for d in docs if d["page_type"] == "legend"]
    others = [d["id"] for d in docs if d["page_type"] != "legend"]
    for d in legends:
        if others:
            DOCS[d["id"]]["role_hint"] = "legend_candidate"
            DOCS[d["id"]]["legend_for"] = others
            d["role_hint"] = "legend_candidate"
            _save(d["id"])
    return docs, skipped


@app.post("/api/documents")
async def upload(file: UploadFile = File(...)):
    docs, skipped = _register_pdf(await file.read(), file.filename or "drawing.pdf")
    return {**docs[0], "documents": docs, "skipped": skipped}


MAX_ZIP_PDFS = 50
MAX_ZIP_BYTES = 300 * 1024 * 1024


@app.post("/api/documents/zip")
async def upload_zip(file: UploadFile = File(...)):
    """Accept a zip of PDFs. Entries are read in memory; archive paths are never written to disk."""
    raw = await file.read()
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise HTTPException(400, "not a valid zip file")
    entries = [
        i for i in zf.infolist()
        if not i.is_dir() and i.filename.lower().endswith(".pdf") and "__MACOSX" not in i.filename
    ]
    if not entries:
        raise HTTPException(400, "no PDF files found in the zip")
    if len(entries) > MAX_ZIP_PDFS:
        raise HTTPException(400, f"too many PDFs (max {MAX_ZIP_PDFS})")
    if sum(i.file_size for i in entries) > MAX_ZIP_BYTES:
        raise HTTPException(400, "zip contents are too large")
    docs, skipped = [], []
    for i in entries:
        name = Path(i.filename).name
        try:
            got, skipped_pages = _register_pdf(zf.read(i), name)
            docs.extend(got)
            skipped.extend(skipped_pages)
        except HTTPException as e:
            skipped.append({"name": name, "reason": e.detail})
    # A filename like "legend" or "symbols" is only a hint. The content is checked later, and a legend
    # is never applied to another drawing until an engineer confirms the project relationship.
    candidates = [d for d in docs if legend.looks_like_legend_file(d["name"])]
    if candidates and len(candidates) < len(docs):
        others = [d["id"] for d in docs if d not in candidates]
        for d in candidates:
            DOCS[d["id"]]["role_hint"] = "legend_candidate"
            DOCS[d["id"]]["legend_for"] = others
            d["role_hint"] = "legend_candidate"
            _save(d["id"])
    return {"documents": docs, "skipped": skipped}


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: str):
    _doc(doc_id)
    DOCS.pop(doc_id, None)
    store.remove(doc_id)
    try:
        legend_store.drop_drawing(doc_id)
    except Exception:  # conventions are optional; never block a delete
        pass
    (DATA / f"{doc_id}.pdf").unlink(missing_ok=True)
    return {"deleted": doc_id}


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: str):
    d = _doc(doc_id)
    return {"id": doc_id, "name": d["name"], "info": d["info"], "usage": d["usage"], "processed": d["extras"] is not None or bool(d["reads"])}


@app.get("/api/documents/{doc_id}/image")
def page_image(doc_id: str, dpi: int = 100):
    _doc(doc_id)
    png = _page(doc_id).get_pixmap(dpi=max(30, min(dpi, 200))).tobytes("png")
    return Response(png, media_type="image/png")


@app.get("/api/documents/{doc_id}/crop")
def crop(doc_id: str, x0: float, y0: float, x1: float, y1: float, pad: float = 0, dpi: int = 200, page: int = 0):
    _doc(doc_id)
    pdf = fitz.open(DATA / f"{doc_id}.pdf")
    png = render_crop(pdf[min(max(page, 0), len(pdf) - 1)], [x0, y0, x1, y1], pad=pad, dpi=min(dpi, 400))
    return Response(png, media_type="image/png")


def _read_instruments(d: dict, doc_id: str, client, limit: int = 0, profile=None) -> int:
    cap = int(os.getenv("MAX_READ_CALLS", "150"))
    todo = [s for s in d["symbols"] if s["id"] not in d["reads"] or d["reads"][s["id"]].get("error")][: (limit or cap)]
    page = _page(doc_id)

    def work(s: dict):
        close, wide = CROP_CONFIG["symbol_close"], CROP_CONFIG["symbol_context"]
        try:  # rendering and the request are one operation: one bad symbol must not stop the rest
            tight = render_crop(page, s["bbox"], pad=close["padding_pt"], dpi=close["dpi"])
            ctx = render_crop(page, s["bbox"], pad=wide["padding_pt"], dpi=wide["dpi"])
            hint = s["kind"].replace("+", " > ") if "+" in s["kind"] else ""
            conv = legend.conventions_for_prompt(profile, s["kind"]) if profile else ""
            if conv:  # extra context only when the drawing package defines something relevant
                return s["id"], client.read_symbol(tight, ctx, hint=hint, conventions=conv)
            return s["id"], client.read_symbol(tight, ctx, hint=hint)
        except Exception as e:  # keep one failure from losing the whole run
            return s["id"], {"error": str(e)[:200], "tag": None, "confidence": 0.0}

    with ThreadPoolExecutor(max_workers=4) as pool:
        for sid, result in pool.map(work, todo):
            d["reads"][sid] = result
    return len(todo)


@app.post("/api/documents/{doc_id}/read")
def read_symbols(doc_id: str, limit: int = 0):
    """Instrument symbols only. `limit` caps calls (0 = default cap). Used for cheap testing."""
    from .llm import VisionClient

    d = _doc(doc_id)
    spend.begin_run()
    client = VisionClient()
    n = _read_instruments(d, doc_id, client, limit)
    _add_usage(d, client.usage())
    _save(doc_id)
    return {"read": n, "usage": d["usage"]}


@app.post("/api/documents/{doc_id}/process")
def process(doc_id: str):
    """Full extraction: instruments, then lines, valves, equipment and tables.

    Fails fast when the model endpoint is unreachable. A run that ends with failed parts is
    repeated once automatically (answers already obtained come from the cache, so only the
    failures are re-asked). A run where nothing succeeded never replaces earlier results.
    """
    from .llm import VisionClient, explain_error

    d = _doc(doc_id)
    has_vector = d["info"]["kind"] in ("text_vector", "vector_no_text")
    spend.begin_run()
    try:
        VisionClient().ping()
    except Exception as e:
        raise HTTPException(503, explain_error(e))

    profile = _discover_conventions(doc_id, d)  # before extraction, so documented definitions can inform it

    keys = ("symbols", "reads", "fusion", "extras", "coverage", "assoc", "verify")
    before = {k: json.loads(json.dumps(d.get(k))) for k in keys}
    base_symbols = [s for s in d["symbols"] if s.get("source") != "tile"]
    attempts = 0
    for attempt in range(2):
        attempts += 1
        client = VisionClient()  # fresh failure counters for each pass
        d["symbols"] = list(base_symbols)
        if has_vector or base_symbols:
            _read_instruments(d, doc_id, client, profile=profile)
        extras = extract_extras(_page(doc_id), client, [dict(s) for s in base_symbols])
        tile_obs = extras.pop("instruments", [])
        d["symbols"], d["reads"], d["fusion"] = fuse_instruments(list(base_symbols), d["reads"], tile_obs)
        if not has_vector:
            _reread_tile_only(d, doc_id, client)
        d["extras"] = extras
        d["coverage"] = _coverage(d, has_vector)
        _add_usage(d, client.usage())
        if d["coverage"]["complete"] or attempt == 1:
            break
        if not spend.can_afford_optional():  # keep the reserve instead of spending it on a repeat pass
            d["coverage"]["notes"].append("A second pass was skipped to keep the budget reserve. Use Retry when budget allows.")
            break
        time.sleep(3)

    cov = d["coverage"]
    nothing_worked = all(t["status"] == "failed" for t in cov["tiles"]) and cov["symbols"]["read"] == 0
    if nothing_worked:
        for k in keys:
            d[k] = before[k]
        _save(doc_id)
        sample = (extras["tile_errors"] or ["no detail"])[0]
        raise HTTPException(502, f"Every model request failed, so nothing was extracted and earlier results were kept. First error: {sample}")

    cov["attempts"] = attempts
    kept_aside = _remap_reviews(d, before)
    if kept_aside:
        cov["notes"].append(f"{kept_aside} of your corrections could not be matched to the new results and were kept aside, not applied.")
    try:  # provisional conventions from the drawing itself; never affects the extraction
        legend.infer(doc_id, doc_id, d["name"], d)
    except Exception as e:
        cov["notes"].append(f"Provisional conventions skipped: {str(e)[:80]}")
    geo_ids = {x["id"] for x in d["symbols"] if x.get("source") != "tile"}
    d["verify"] = {k: v for k, v in d["verify"].items() if k in geo_ids}
    try:
        comps = [x for x in d["symbols"] if d["reads"].get(x["id"], {}).get("is_instrument") is not False]
        d["assoc"] = associate(_page(doc_id), extras["lines"], extras["valves"], comps)
    except Exception as e:  # association is a bonus; never fail the extraction because of it
        d["assoc"] = {}
        cov["notes"].append(f"Line association skipped: {str(e)[:80]}")
    _save(doc_id)
    return {"usage": d["usage"], "complete": cov["complete"], "attempts": attempts}


def _remap_reviews(d: dict, before: dict) -> int:
    """After results are rebuilt, move each correction to the item it was made on. Never drops one silently.

    Ids such as V003 are numbered per run, so a retry that finds one more valve can renumber the rest. A
    correction is matched by what the item was (its original tag or line number, or its position), and is
    kept aside, not applied to a guess, when no match is found. Engineer-added rows keep their ids.
    """
    reviews = d.get("reviews") or {}
    if not reviews:
        return 0
    old_x, new_x = before.get("extras") or {}, d.get("extras") or {}
    old_sym = {s["id"]: s for s in before.get("symbols") or []}
    moved: dict[str, dict] = {}
    aside: dict[str, dict] = {}

    def centre(b):
        return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2

    for rid, rv in reviews.items():
        if len(rid) > 1 and rid[1] == "M":
            moved[rid] = rv
            continue
        new_id = None
        if rid[0] == "S":
            old = old_sym.get(rid)
            best = max(((iou(old["bbox"], s["bbox"]), s["id"]) for s in d.get("symbols") or []), default=(0, None)) if old else (0, None)
            new_id = best[1] if best[0] >= 0.3 else None
        else:
            lst, key = {"V": ("valves", "tag"), "L": ("lines", "number"), "E": ("equipment", "tag")}[rid[0]]
            old = next((x for x in old_x.get(lst, []) if x["id"] == rid), None)
            if old:
                if old.get(key):
                    cands = [x for x in new_x.get(lst, []) if norm(x.get(key)) == norm(old[key])]
                else:  # an untagged valve: same type and nearly the same place
                    ox, oy = centre(old["bbox"])
                    cands = [x for x in new_x.get(lst, []) if not x.get(key) and x.get("type") == old.get("type")
                             and abs(centre(x["bbox"])[0] - ox) < 30 and abs(centre(x["bbox"])[1] - oy) < 30]
                if cands:
                    ox, oy = centre(old["bbox"])
                    new_id = min(cands, key=lambda x: (centre(x["bbox"])[0] - ox) ** 2 + (centre(x["bbox"])[1] - oy) ** 2)["id"]
        if new_id and new_id not in moved:
            moved[new_id] = rv
        else:
            aside[rid] = rv
    d["reviews"] = moved
    if aside:
        d["orphaned_reviews"] = {**(d.get("orphaned_reviews") or {}), **aside}
    return len(aside)


def _reread_tile_only(d: dict, doc_id: str, client) -> None:
    """Scanned drawings: read each instrument the sheet tiles found but image analysis did not, up close.

    The tile read gives an approximate location. A crop around it, read at the same resolution as any other
    symbol, gives a much better reading. The tile's own reading is kept as the second source, so the usual
    agree / conflict decision applies. The location stays approximate and is flagged as such.
    """
    cap = int(os.getenv("MAX_READ_CALLS", "150"))
    todo = [s for s in d["symbols"] if s.get("source") == "tile" and not d["reads"].get(s["id"], {}).get("detail_read")][:cap]
    if not todo:
        return
    page = _page(doc_id)
    close, wide = CROP_CONFIG["symbol_close"], CROP_CONFIG["symbol_context"]

    def work(s: dict):
        cx, cy = (s["bbox"][0] + s["bbox"][2]) / 2, (s["bbox"][1] + s["bbox"][3]) / 2
        win = [cx - 26, cy - 26, cx + 26, cy + 26]
        try:
            return s, client.read_symbol(render_crop(page, win, pad=close["padding_pt"], dpi=close["dpi"]), render_crop(page, win, pad=wide["padding_pt"], dpi=wide["dpi"]))
        except Exception as e:
            return s, {"error": str(e)[:200]}

    with ThreadPoolExecutor(max_workers=4) as pool:
        for s, r in pool.map(work, todo):
            tile = d["reads"][s["id"]]
            if r.get("error") or r.get("tag") is None and r.get("is_instrument") is None:
                continue  # keep the tile reading as it was; the row stays flagged as tile-only
            same = norm(r.get("tag")) == norm(tile.get("tag"))
            d["reads"][s["id"]] = {**r, "detail_read": True, "tile_read": {"tag": tile.get("tag"), "confidence": tile.get("confidence")},
                                   "notes": (r.get("notes") or "") + " Re-read up close from the sheet-tile location."}
            d["fusion"][s["id"]] = {"decision": "corroborated" if same else "conflict", "score": None, "tile_tag": tile.get("tag"),
                                    "tile_bbox": s["bbox"], "via": "close_reread"}


def _discover_conventions(doc_id: str, d: dict):
    """Best-effort legend search before extraction. Returns the drawing's profile, or None. Never raises.

    Runs only when the drawing has no documented conventions yet, and can be switched off with AUTO_CONVENTIONS=0.
    """
    from .llm import VisionClient

    try:
        prof = legend_store.profile_for(doc_id)
        if prof and legend.mode(prof) == "documented":
            return prof
        if os.getenv("AUTO_CONVENTIONS", "1") != "0" and d.get("role") != "legend" and spend.can_afford_optional():
            client = VisionClient()
            res = legend.discover(doc_id, doc_id, d["name"], DATA / f"{doc_id}.pdf", client, "drawing")
            _add_usage(d, client.usage())
            if res.get("status") == "found":
                prof = legend_store.profile_for(doc_id)
        return prof if prof and legend.mode(prof) == "documented" else None
    except Exception:
        return None


def _coverage(d: dict, has_vector: bool) -> dict:
    """What was actually processed. A sheet with failed parts must never look complete."""
    cov = dict(d["extras"]["coverage"])
    geo = [s for s in d["symbols"] if s.get("source") != "tile"]
    failed_syms = [s["id"] for s in geo if d["reads"].get(s["id"], {}).get("error") or s["id"] not in d["reads"]]
    cov["symbols"] = {"total": len(geo), "read": len(geo) - len(failed_syms), "failed": len(failed_syms), "failed_ids": failed_syms[:50]}
    failed_tiles = [t for t in cov["tiles"] if t["status"] == "failed"]
    notes = []
    if not has_vector:
        if any(s.get("source") == "raster" for s in d["symbols"]):
            notes.append("Scanned drawing: symbol candidates come from image analysis, which can miss symbols that touch a pipe. "
                         "Instruments the sheet tiles found beyond those were re-read up close; their locations are approximate.")
        else:
            notes.append("No vector geometry and no symbols found in the image: instruments come from the sheet-tile read, re-read up close.")
    if cov["lines"]["geometry_candidates"] == 0:
        notes.append("No text strings were found in the drawing geometry, so line labels rely on the tile read.")
    if cov["tables"].get("skipped"):
        notes.append(f"{cov['tables']['skipped']} table regions were not read (more than {os.getenv('MAX_TABLES', '4')} on this sheet). Raise MAX_TABLES to read them.")
    if cov["lines"]["skipped_over_cap"]:
        notes.append(f"{cov['lines']['skipped_over_cap']} text strings were not read (candidate cap).")
    cov["notes"] = notes
    cov["complete"] = not (failed_tiles or failed_syms or cov["tables"]["failed"] or cov["tables"].get("skipped") or cov["lines"]["failed"] or cov["lines"]["skipped_over_cap"])
    return cov


def _doc_id(d: dict) -> str | None:
    return next((k for k, v in DOCS.items() if v is d), None)


SUMMARY_CAVEAT = (
    "Processing complete does not guarantee that every engineering object was detected. "
    "Coverage measures which operations ran, not how many real objects the drawing contains."
)


def _summary(d: dict, rec: dict) -> dict | None:
    """Two different questions kept apart: did every operation run, and what is the state of the results."""
    cov = d.get("coverage")
    if not cov:
        return None
    t_failed = sum(1 for t in cov["tiles"] if t["status"] == "failed")
    failed = t_failed + cov["symbols"]["failed"] + cov["tables"]["failed"] + cov["lines"]["failed"]
    skipped = cov["lines"].get("skipped_over_cap", 0) + cov["tables"].get("skipped", 0)
    completed = (len(cov["tiles"]) - t_failed) + cov["symbols"]["read"] + cov["tables"]["read"] + cov["tables"].get("not_tables", 0) + cov["lines"]["read"]
    expected = completed + failed + skipped
    rows = [r for k in ("instruments", "valves", "lines", "equipment") for r in rec[k]]
    live = [r for r in rows if r["status"] != "rejected"]
    count = lambda *names: sum(1 for r in live if r["status"] in names)  # noqa: E731
    inst = [r for r in rec["instruments"] if r["status"] != "rejected"]
    unread = [s for s in d.get("symbols", []) if s.get("source") != "tile" and (s["id"] not in d["reads"] or d["reads"][s["id"]].get("is_instrument") is None)]
    return {
        "processing": {"expected": expected, "completed": completed, "failed": failed, "not_run": skipped,
                       "coverage_pct": round(100 * completed / expected) if expected else None},
        "observations": {"symbol_candidates": cov["symbols"]["total"], "instruments": len(inst), "valves": sum(1 for r in rec["valves"] if r["status"] != "rejected"),
                         "lines": sum(1 for r in rec["lines"] if r["status"] != "rejected"), "equipment": sum(1 for r in rec["equipment"] if r["status"] != "rejected"),
                         "tables": len(rec["tables"]), "added_by_engineer": sum(1 for r in live if r.get("source") == "manual")},
        "unresolved": {"candidates_without_a_reading": len(unread),
                       "low_confidence_instruments": sum(1 for r in inst if r.get("model_confidence") is not None and r["model_confidence"] < 0.6),
                       "tile_only_locations": sum(1 for r in inst if r.get("source") == "tile"),
                       "reads_in_conflict": sum(1 for r in inst if r.get("evidence_decision") == "conflict")},
        "review": {"auto_checked": count("auto"), "needs_review": count("review"), "verify_manually": count("manual"),
                   "confirmed_by_engineer": count("accepted", "edited"), "rejected": len(rows) - len(live),
                   "reviewed_pct": round(100 * count("accepted", "edited") / len(live)) if live else None},
        "caveat": SUMMARY_CAVEAT,
    }


def _records(d: dict) -> dict:
    rec = all_records(d)
    rec["checks"] = run_checks(d, rec)
    try:
        rec["summary"] = _summary(d, rec)
    except Exception:
        rec["summary"] = None
    try:  # conventions are additional context; a failure here must never affect extraction
        rec["legend_state"] = legend.overlay(rec, legend_store.profile_for(_doc_id(d)), d)
    except Exception as e:
        rec["legend_state"] = {"status": "error", "message": str(e)[:80]}
    return rec


@app.get("/api/documents/{doc_id}/records")
def records(doc_id: str):
    d = _doc(doc_id)
    rec = _records(d)
    return {"id": doc_id, "name": d["name"], "info": d["info"], "usage": d["usage"], "coverage": d.get("coverage"), **rec}


class ReviewBody(BaseModel):
    action: str  # accept | reject | edit | reset
    fields: dict[str, str | None] | None = None


@app.patch("/api/documents/{doc_id}/review/{item_id}")
def review(doc_id: str, item_id: str, body: ReviewBody):
    d = _doc(doc_id)
    kind = {"S": "instrument", "V": "valve", "L": "line", "E": "equipment"}.get(item_id[:1])
    if not kind:
        raise HTTPException(404, "unknown item")
    known = {r["id"] for rows in all_records(d).values() if rows and "id" in rows[0] for r in rows}
    if item_id not in known:
        raise HTTPException(404, "unknown item")
    if body.action == "reset":
        d["reviews"].pop(item_id, None)
    elif body.action in ("accept", "reject"):
        d["reviews"][item_id] = {"action": body.action, "at": _now()}
    elif body.action == "edit":
        fields = {k: v for k, v in (body.fields or {}).items() if k in EDITABLE[kind]}
        if not fields:
            raise HTTPException(400, "no editable fields supplied")
        d["reviews"][item_id] = {"action": "edit", "fields": fields, "at": _now()}
    else:
        raise HTTPException(400, "unknown action")
    _save(doc_id)
    return {"ok": True}


@app.post("/api/documents/{doc_id}/verify")
def verify(doc_id: str, limit: int = 40):
    """Second, independent high-resolution reading of instruments that are not yet trustworthy."""
    from .llm import VisionClient

    d = _doc(doc_id)
    if not spend.can_afford_optional():
        raise HTTPException(402, "Second readings are optional and would use the budget reserved for extraction. Raise MAX_SPEND_USD or lower RESERVE_USD in backend/.env.")
    todo = [r for r in _records(d)["instruments"] if r["status"] in ("review", "manual") and r["id"] not in d["verify"]][:limit]
    page = _page(doc_id)
    spend.begin_run()
    client = VisionClient()
    boxes = {s["id"]: s["bbox"] for s in d["symbols"]}

    def work(r: dict):
        bbox = boxes[r["id"]]
        try:
            sr = CROP_CONFIG["second_reading"]
            out = client.verify_symbol(
                render_crop(page, bbox, pad=sr["close_padding_pt"], dpi=sr["close_dpi"]),
                render_crop(page, bbox, pad=sr["context_padding_pt"], dpi=sr["context_dpi"]),
            )
            if out.get("parse_error"):
                return r, {"error": "unreadable model output"}  # not a disagreement: nothing was read
            return r, out
        except Exception as e:
            return r, {"error": str(e)[:200]}

    agreed = disagreed = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for r, out in pool.map(work, todo):
            if out.get("error"):
                continue
            tag2 = re.sub(r"\s+", "-", (out.get("tag") or "").strip().upper()) or None
            agree = bool(tag2 and norm(tag2) == norm(r["tag"]))
            d["verify"][r["id"]] = {"tag": tag2, "agree": agree}
            agreed += agree
            disagreed += not agree
    _add_usage(d, client.usage())
    _save(doc_id)
    return {"checked": len(todo), "agreed": agreed, "disagreed": disagreed, "usage": d["usage"]}


class AskBody(BaseModel):
    question: str


@app.post("/api/documents/{doc_id}/ask")
def ask(doc_id: str, body: AskBody):
    from .llm import VisionClient

    d = _doc(doc_id)
    rec = _records(d)

    def slim(items, keys):
        return [
            {**{k: r.get(k) for k in keys}, "id": r["id"], "status": r["status"], "human_reviewed": r.get("review") in ("accepted", "edited")}
            for r in items if r.get("review") != "rejected"
        ]

    data = {
        "drawing": d["name"],
        "note": "Rows marked human_reviewed were confirmed by an engineer; all others are machine extracted and unverified.",
        "instruments": slim(rec["instruments"], ("tag", "function_letters", "loop_number", "symbol", "location_hint")),
        "valves": slim(rec["valves"], ("tag", "type", "fail_position")),
        "lines": slim(rec["lines"], ("number", "size", "service", "spec")),
        "equipment": slim(rec["equipment"], ("tag", "description")),
        "tables": [{"id": f"TBL{i + 1}", "title": t["title"], "headers": t["headers"], "rows": t["rows"]} for i, t in enumerate(rec["tables"])],
        "checks": [{"message": c["message"], "kind": c.get("kind")} for c in rec["checks"]],
    }
    try:
        conventions = legend.summary_for_ask(legend_store.profile_for(doc_id))
    except Exception:
        conventions = None
    if conventions:
        data["drawing_conventions"] = conventions
    spend.begin_run()
    client = VisionClient()
    answer = client.ask(body.question[:1000], json.dumps(data))
    _add_usage(d, client.usage())
    _save(doc_id)

    by_id = {r["id"]: (kind, r) for kind, items in rec.items() if kind in ("instruments", "valves", "lines", "equipment") for r in items}
    sources = []
    for ref in dict.fromkeys(re.findall(r"\b[SVLE]\d{3}\b", answer)):
        if ref in by_id:
            kind, r = by_id[ref]
            sources.append({"id": ref, "tab": kind, "label": r.get("tag") or r.get("number") or ref, "bbox": r.get("bbox"), "reviewed": r.get("review")})
    for ref in dict.fromkeys(re.findall(r"\bTBL(\d+)\b", answer)):
        i = int(ref) - 1
        if 0 <= i < len(rec["tables"]):
            sources.append({"id": f"TBL{ref}", "tab": None, "label": rec["tables"][i]["title"], "bbox": rec["tables"][i].get("bbox"), "reviewed": None})
    return {"answer": answer, "sources": sources}


# ---- engineer-added rows and answer key --------------------------------------------------------

class ManualItemBody(BaseModel):
    kind: str  # instrument | valve | line | equipment
    fields: dict[str, str | None]
    bbox: list[float] | None = None


@app.post("/api/documents/{doc_id}/items")
def add_item(doc_id: str, body: ManualItemBody):
    """Add something the extraction missed. The row is marked as added by an engineer."""
    from .validate import MANUAL_MAIN, MANUAL_PREFIX

    d = _doc(doc_id)
    if body.kind not in MANUAL_PREFIX:
        raise HTTPException(400, "unknown kind")
    fields = {k: (v or "").strip() or None for k, v in body.fields.items() if k in EDITABLE[body.kind]}
    if not fields.get(MANUAL_MAIN[body.kind]):
        raise HTTPException(400, f"{MANUAL_MAIN[body.kind]} is required")
    if body.bbox and not (len(body.bbox) == 4 and body.bbox[2] > body.bbox[0] and body.bbox[3] > body.bbox[1]):
        raise HTTPException(400, "invalid box")
    manual = d.setdefault("manual", [])
    item_id = f"{MANUAL_PREFIX[body.kind]}{sum(1 for m in manual if m['kind'] == body.kind) + 1:03d}"
    manual.append({"id": item_id, "kind": body.kind, "fields": fields, "bbox": body.bbox, "at": _now()})
    _save(doc_id)
    return {"id": item_id}


@app.get("/api/documents/{doc_id}/answer-key")
def answer_key(doc_id: str, scope: str = "reviewed"):
    """Export the current results as an answer key for tests/evaluate.py.

    scope=reviewed keeps only rows an engineer accepted, edited or added. That is a fair ground truth only if
    every candidate was reviewed and the missing items were added; recall is meaningless otherwise.
    """
    d = _doc(doc_id)
    rec = _records(d)

    def keep(r):
        if r["status"] == "rejected":
            return False
        return scope == "all" or r.get("review") in ("accepted", "edited")

    def rows(kind, field):
        return [{field: r[field], **({"bbox": r["bbox"]} if r.get("bbox") else {})} for r in rec[kind] if keep(r) and r.get(field)]

    key = {
        "drawing": d["name"],
        "_note": "Generated from reviewed results. Recall is only meaningful if every candidate was reviewed and missing items were added.",
        "instruments": rows("instruments", "tag"), "valves": rows("valves", "tag"),
        "lines": rows("lines", "number"), "equipment": rows("equipment", "tag"),
        "tables": [{"title": t["title"], "rows": t["rows"]} for t in rec["tables"]],
    }
    return Response(json.dumps(key, indent=1), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="answer_key.json"'})


# ---- drawing conventions (legend) -------------------------------------------------------------

def _legend_payload(doc_id: str, extra: dict | None = None) -> dict:
    prof = legend_store.profile_for(doc_id)
    out = {"status": "none", "profile": None, "history": [], "linked_from": None, **(extra or {})}
    if prof:
        out["status"] = "approved" if prof.approval_status == "approved" else "suggested"
        out["profile"] = prof.model_dump()
        out["history"] = legend_store.get_history(prof.profile_id)
        if prof.drawing_id != doc_id:
            out["linked_from"] = {"id": prof.source_doc_id, "name": prof.source_filename}
    if extra and extra.get("status") in ("not_found", "failed") and not prof:
        out["status"] = extra["status"]
    out["mode"] = legend.mode(prof)
    # Legend documents uploaded alongside this drawing that have not been confirmed as belonging to it.
    out["candidates"] = []
    for sid, sd in DOCS.items():
        if sd.get("role") == "legend" and doc_id in sd.get("legend_for", []):
            sp = legend_store.profile_for(sid)
            if sp and not legend_store.is_linked(doc_id, sp.profile_id):
                out["candidates"].append({"source_id": sid, "name": sd["name"], "profile_id": sp.profile_id, "entries": len(sp.entries)})
    return out


@app.get("/api/documents/{doc_id}/legend")
def get_legend(doc_id: str):
    _doc(doc_id)
    return _legend_payload(doc_id)


@app.post("/api/documents/{doc_id}/legend/discover")
def discover_legend(doc_id: str):
    """Look for a legend in this document. Optional and separate from extraction; never raises."""
    from .llm import VisionClient, explain_error

    d = _doc(doc_id)
    spend.begin_run()
    try:
        client = VisionClient()
        candidate = d.get("role_hint") == "legend_candidate"
        res = legend.discover(
            drawing_id=doc_id, source_doc_id=doc_id, filename=d["name"], pdf_path=DATA / f"{doc_id}.pdf",
            client=client, scope="project" if candidate else "drawing",
        )
        _add_usage(d, client.usage())
        _save(doc_id)
    except Exception as e:
        res = {"status": "failed", "message": explain_error(e)}
    if res.get("status") == "found" and d.get("role_hint") == "legend_candidate":
        d["role"] = "legend"  # confirmed by its content; association with other drawings still needs confirmation
        _save(doc_id)
    return _legend_payload(doc_id, {"status": res["status"], "message": res.get("message")})


def _own_profile(doc_id: str):
    _doc(doc_id)
    prof = legend_store.profile_for(doc_id)
    if not prof:
        raise HTTPException(404, "no convention profile for this drawing")
    if prof.drawing_id != doc_id:
        raise HTTPException(409, "These conventions belong to another document and are shared. Copy them to this drawing before editing.")
    return prof


class LegendEntryBody(BaseModel):
    action: str  # accept | reject | edit | reset
    fields: dict[str, str | None] | None = None


@app.patch("/api/documents/{doc_id}/legend/entries/{entry_id}")
def legend_entry(doc_id: str, entry_id: str, body: LegendEntryBody):
    prof = _own_profile(doc_id)
    try:
        legend.edit_entry(prof, entry_id, body.action, body.fields)
    except KeyError:
        raise HTTPException(404, "unknown entry")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _legend_payload(doc_id)


class NewEntryBody(BaseModel):
    category: str
    term: str | None = None
    original_text: str | None = None
    normalized_meaning: str | None = None
    symbol_description: str | None = None
    shape_hint: str | None = None


@app.post("/api/documents/{doc_id}/legend/entries")
def legend_add(doc_id: str, body: NewEntryBody):
    _doc(doc_id)
    prof = legend_store.profile_for(doc_id)
    if prof and prof.drawing_id != doc_id:
        raise HTTPException(409, "These conventions belong to another document and are shared. Copy them to this drawing before editing.")
    prof = prof or legend.new_manual_profile(doc_id, doc_id, DOCS[doc_id]["name"])
    try:
        legend.add_entry(prof, body.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _legend_payload(doc_id)


class ApproveBody(BaseModel):
    approved: bool = True


@app.post("/api/documents/{doc_id}/legend/approve")
def legend_approve(doc_id: str, body: ApproveBody):
    legend.set_approval(_own_profile(doc_id), body.approved)
    return _legend_payload(doc_id)


@app.post("/api/documents/{doc_id}/legend/clone")
def legend_clone(doc_id: str):
    """Copy a shared (linked) profile into this drawing so it can be edited without changing any other drawing."""
    _doc(doc_id)
    shared = legend_store.profile_for(doc_id)
    if not shared or shared.drawing_id == doc_id:
        raise HTTPException(409, "there is no shared profile to copy")
    legend.clone_to_drawing(shared, doc_id, DOCS[doc_id]["name"])
    return _legend_payload(doc_id)


class LinkBody(BaseModel):
    source_id: str


@app.post("/api/documents/{doc_id}/legend/link")
def legend_link(doc_id: str, body: LinkBody):
    """Use the conventions found in another uploaded document (for example a separate legend PDF)."""
    _doc(doc_id)
    _doc(body.source_id)
    prof = legend_store.profile_for(body.source_id)
    if not prof:
        raise HTTPException(404, "the source document has no convention profile yet")
    legend_store.link(doc_id, prof.profile_id)
    legend_store.history(prof.profile_id, "linked", {"drawing": doc_id})
    return _legend_payload(doc_id)


@app.delete("/api/documents/{doc_id}/legend/link/{source_id}")
def legend_unlink(doc_id: str, source_id: str):
    _doc(doc_id)
    prof = legend_store.profile_for(source_id)
    if prof:
        legend_store.unlink(doc_id, prof.profile_id)
        legend_store.history(prof.profile_id, "unlinked", {"drawing": doc_id})
    return _legend_payload(doc_id)


@app.get("/api/export.xlsx")
def export(ids: str = ""):
    wanted = [i for i in ids.split(",") if i] or list(DOCS)
    items = []
    profiles = {}
    for i in wanted:
        d = _doc(i)
        rec = _records(d)
        items.append((d, rec, rec["checks"]))
        try:
            prof = legend_store.profile_for(i)
            if prof and prof.entries:
                profiles[d["name"]] = prof
        except Exception:
            pass
    if not items:
        raise HTTPException(400, "nothing to export")
    return Response(
        build_workbook(items, profiles or None),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="pid-extraction.xlsx"'},
    )
