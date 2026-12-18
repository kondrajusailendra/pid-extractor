"""Legend discovery, extraction and use as separate, traceable context.

Nothing here changes how instruments, valves, lines or equipment are extracted. A legend adds a
`legend` field next to existing records and, once approved, a few informational checks.
"""
import re
import uuid

import fitz

from . import legend_store
from .config import CROP_CONFIG
from .ingest import render_crop
from .legend_models import CATEGORIES, DOCUMENTED, ConventionEntry, ConventionProfile, LegendRegion
from .validate import norm

MAX_PAGES = 8
MAX_REGIONS = 6
HEADINGS = {"LEGEND", "LEGENDS", "SYMBOLS", "ABBREVIATIONS", "KEY"}
LEGEND_FILE_HINT = re.compile(r"legend|symbol|convention|key|abbrev", re.I)
EDITABLE = ("category", "term", "normalized_meaning", "symbol_description", "shape_hint")


def classify_page(page: fitz.Page, symbol_count: int) -> str:
    """Cheap page type from content, no model call: 'legend', 'pid' or 'reference'.

    legend: a legend, symbol or abbreviation heading near the top of a mostly-text page (confirmed later by reading it).
    pid: symbol candidates or heavy drawing content. reference: anything else (notes, schedules, covers).
    """
    try:
        words = page.get_text("words")
        heads = [w for w in words if w[4].upper().strip(":.") in {"LEGEND", "LEGENDS", "SYMBOLS", "ABBREVIATIONS"}]
        if heads and min(h[1] for h in heads) < page.rect.height * 0.2 and len(words) > 150 and symbol_count < 5:
            return "legend"
    except Exception:
        pass
    if symbol_count >= 5 or len(page.get_drawings()) >= 200:
        return "pid"
    return "reference"


def looks_like_legend_file(name: str) -> bool:
    return bool(LEGEND_FILE_HINT.search(name))


def _text_regions(page: fitz.Page) -> list[dict]:
    """Legend regions found from the PDF's own text. No model call."""
    words = page.get_text("words")
    if len(words) < 30:
        return []
    heads = [w for w in words if w[4].upper().strip(":.") in HEADINGS]
    if not heads:
        return []
    blocks = page.get_text("blocks")
    out = []
    for h in heads:
        # A page that is mostly text with the heading near the top is a dedicated legend page.
        if h[1] < page.rect.height * 0.2 and len(words) > 150:
            out.append({"title": h[4], "bbox": [page.rect.x0, page.rect.y0, page.rect.x1, page.rect.y1], "method": "full_page", "confidence": 0.7})
            continue
        region = fitz.Rect(h[0], h[1], h[2], h[3])
        column = sorted((b for b in blocks if b[1] >= h[1] - 2 and b[0] < h[0] + 450 and b[2] > h[0] - 20), key=lambda b: b[1])
        for b in column:
            if b[1] - region.y1 <= 60:
                region |= fitz.Rect(b[:4])
        out.append({"title": h[4], "bbox": [round(v, 2) for v in region], "method": "text_layer", "confidence": 0.6})
    return out


def _vision_regions(page: fitz.Page, client) -> list[dict]:
    """Ask the model where a legend is on a page that has no usable text layer."""
    png = render_crop(page, [page.rect.x0, page.rect.y0, page.rect.x1, page.rect.y1], dpi=120, max_px=1568)
    out = client.locate_legends(png)
    if out.get("parse_error"):
        raise RuntimeError("unreadable model output")
    found = []
    for r in (out.get("regions") or [])[:MAX_REGIONS]:
        b = r.get("bbox")
        if not (isinstance(b, list) and len(b) == 4):
            continue
        try:
            x0, y0, x1, y1 = (float(v) for v in b)
        except (TypeError, ValueError):
            continue
        if not (0 <= x0 < x1 <= 1.001 and 0 <= y0 < y1 <= 1.001) or (x1 - x0) * (y1 - y0) < 0.003:
            continue
        w, h = page.rect.width, page.rect.height
        found.append({
            "title": r.get("title"),
            "bbox": [round(page.rect.x0 + x0 * w, 2), round(page.rect.y0 + y0 * h, 2), round(page.rect.x0 + x1 * w, 2), round(page.rect.y0 + y1 * h, 2)],
            "method": "vision",
            "confidence": r.get("confidence"),
        })
    return found


def _split(bbox: list[float], max_side: float = 700.0) -> list[list[float]]:
    """Cut a large region into overlapping halves so small text stays legible in one request."""
    x0, y0, x1, y1 = bbox
    w, h = x1 - x0, y1 - y0
    if max(w, h) <= max_side:
        return [bbox]
    if w >= h:
        mid, ov = (x0 + x1) / 2, w * 0.04
        parts = [[x0, y0, mid + ov, y1], [mid - ov, y0, x1, y1]]
    else:
        mid, ov = (y0 + y1) / 2, h * 0.04
        parts = [[x0, y0, x1, mid + ov], [x0, mid - ov, x1, y1]]
    return [p for part in parts for p in _split(part, max_side)]


def _entry_key(e: dict) -> str:
    return norm(f"{e.get('category')}{e.get('term') or ''}{e.get('original_text') or ''}")


def _clean(e: dict) -> dict | None:
    text = (e.get("original_text") or "").strip()
    cat = e.get("category")
    if not text or cat not in CATEGORIES:
        return None
    conf = e.get("confidence")
    return {
        "category": cat,
        "term": (e.get("term") or None) and str(e["term"]).strip() or None,
        "original_text": text,
        "normalized_meaning": (e.get("normalized_meaning") or None) and str(e["normalized_meaning"]).strip() or None,
        "symbol_description": (e.get("symbol_description") or None) and str(e["symbol_description"]).strip() or None,
        "shape_hint": (e.get("shape_hint") or None) and str(e["shape_hint"]).strip().lower() or None,
        "confidence": float(conf) if isinstance(conf, (int, float)) and 0 <= conf <= 1 else None,
    }


def discover(drawing_id: str, source_doc_id: str, filename: str, pdf_path, client, scope: str) -> dict:
    """Find legend regions in a PDF, read them, and store the result as a profile.

    Never raises: the outcome is reported as a status so extraction is never affected.
    scope is 'drawing' for a legend inside the drawing and 'project' for a separate reference document.
    """
    try:
        pdf = fitz.open(pdf_path)
    except Exception as e:
        return {"status": "failed", "message": f"Could not open the PDF: {str(e)[:80]}"}

    regions: list[dict] = []
    failures: list[str] = []
    for pno in range(min(len(pdf), MAX_PAGES)):
        page = pdf[pno]
        try:
            found = _text_regions(page)
            if not found and len(page.get_text("words")) < 30:
                found = _vision_regions(page, client)
        except Exception as e:
            failures.append(f"page {pno + 1}: {str(e)[:80]}")
            continue
        regions += [{**r, "page": pno} for r in found]
    regions = regions[:MAX_REGIONS]
    if not regions:
        return {"status": "failed" if failures else "not_found", "message": "; ".join(failures) or "No legend was found in this document."}

    kind = "companion_document" if scope == "project" else "drawing_legend"
    cfg = CROP_CONFIG["tables"]
    entries: dict[str, dict] = {}
    region_models: list[LegendRegion] = []
    for i, r in enumerate(regions, 1):
        region_models.append(LegendRegion(
            id=f"R{i:02d}", source_doc_id=source_doc_id, source_filename=filename, source_page=r["page"],
            bbox=r["bbox"], title=r.get("title"), method=r["method"], confidence=r.get("confidence"),
        ))
        page = pdf[r["page"]]
        for part in _split(r["bbox"]):
            try:
                png = render_crop(page, part, pad=6, dpi=cfg["dpi"], max_px=cfg["max_dimension_px"])
                hint = page.get_text("text", clip=fitz.Rect(part)) if r["method"] != "vision" or len(page.get_text("words")) >= 30 else ""
                out = client.extract_legend(png, hint)
            except Exception as e:
                failures.append(f"region R{i:02d}: {str(e)[:80]}")
                continue
            if out.get("parse_error"):
                failures.append(f"region R{i:02d}: unparseable output")
                continue
            for raw in out.get("entries") or []:
                c = _clean(raw)
                if c:
                    entries.setdefault(_entry_key(c), {**c, "source_kind": kind, "bbox": part})
    if not entries:
        return {"status": "failed" if failures else "not_found", "message": "; ".join(failures) or "A legend region was found but no definitions could be read from it."}

    existing = legend_store.profile_for(drawing_id)
    existing = existing if existing and existing.drawing_id == drawing_id else None
    prof = existing or ConventionProfile(
        profile_id=uuid.uuid4().hex[:12], drawing_id=drawing_id, scope=scope, source_doc_id=source_doc_id,
        source_filename=filename, source_page=regions[0]["page"], created_at=legend_store.now(),
    )
    prof.regions = region_models
    prof.region_bbox = regions[0]["bbox"]
    prof.source_page = regions[0]["page"]
    kept = {_entry_key(e.model_dump()): e for e in prof.entries}
    added = 0
    for key, e in entries.items():
        if key in kept:
            continue  # keep the engineer's version of anything already reviewed
        kept[key] = ConventionEntry(id=f"C{len(kept) + 1:03d}", **e)
        added += 1
    prof.entries = list(kept.values())
    confs = [e.confidence for e in prof.entries if e.confidence is not None]
    prof.extraction_confidence = round(sum(confs) / len(confs), 3) if confs else None
    if added and prof.approval_status == "approved":
        prof.approval_status = "unreviewed"  # new definitions have not been reviewed
    legend_store.save_profile(prof)
    legend_store.history(prof.profile_id, "discovered", {"entries": len(prof.entries), "new": added, "regions": len(region_models)})
    return {"status": "found", "message": "; ".join(failures) or None, "profile_id": prof.profile_id}


# ---- review actions -------------------------------------------------------------------------

def edit_entry(profile: ConventionProfile, entry_id: str, action: str, fields: dict | None = None) -> None:
    e = next((x for x in profile.entries if x.id == entry_id), None)
    if not e:
        raise KeyError(entry_id)
    if action == "accept":
        e.status = "accepted"
    elif action == "reject":
        e.status = "rejected"
    elif action == "reset":
        e.status = "suggested"
        if e.original_values:
            for k, v in e.original_values.items():
                setattr(e, k, v)
            e.original_values = None
        if e.source_kind == "engineer_confirmed":
            e.source_kind = "companion_document" if profile.scope == "project" else "drawing_legend"
    elif action == "edit":
        changes = {k: (v or None) if isinstance(v, str) else v for k, v in (fields or {}).items() if k in EDITABLE}
        if "category" in changes and changes["category"] not in CATEGORIES:
            raise ValueError("unknown category")
        if not changes:
            raise ValueError("no editable fields supplied")
        if e.original_values is None:
            e.original_values = {k: getattr(e, k) for k in changes}
        for k, v in changes.items():
            setattr(e, k, v)
        e.status = "edited"
        e.source_kind = "engineer_confirmed"
    else:
        raise ValueError("unknown action")
    legend_store.save_profile(profile)
    legend_store.history(profile.profile_id, f"entry_{action}", {"entry": entry_id, "fields": fields})


def add_entry(profile: ConventionProfile, fields: dict) -> ConventionEntry:
    cat = fields.get("category")
    if cat not in CATEGORIES:
        raise ValueError("unknown category")
    text = (fields.get("original_text") or fields.get("normalized_meaning") or "").strip()
    if not text:
        raise ValueError("a definition is required")
    n = max((int(e.id[1:]) for e in profile.entries if e.id[1:].isdigit()), default=0) + 1
    e = ConventionEntry(
        id=f"C{n:03d}", category=cat, term=(fields.get("term") or None), original_text=text,
        normalized_meaning=fields.get("normalized_meaning") or None, symbol_description=fields.get("symbol_description") or None,
        shape_hint=(fields.get("shape_hint") or None), source_kind="engineer_confirmed", status="accepted",
    )
    profile.entries.append(e)
    legend_store.save_profile(profile)
    legend_store.history(profile.profile_id, "entry_added", {"entry": e.id})
    return e


def set_approval(profile: ConventionProfile, approved: bool) -> None:
    profile.approval_status = "approved" if approved else "unreviewed"
    profile.approved_at = legend_store.now() if approved else None
    legend_store.save_profile(profile)
    legend_store.history(profile.profile_id, "approved" if approved else "approval_withdrawn")


def clone_to_drawing(shared: ConventionProfile, drawing_id: str, filename: str) -> ConventionProfile:
    """A local, editable copy of a shared profile. The original is left exactly as it was."""
    copy = shared.model_copy(deep=True)
    copy.profile_id = uuid.uuid4().hex[:12]
    copy.drawing_id = drawing_id
    copy.scope = "drawing"
    copy.approval_status = "unreviewed"  # whoever approved the shared version did not approve this copy
    copy.approved_at = None
    copy.version = 1
    copy.created_at = legend_store.now()
    legend_store.save_profile(copy)
    legend_store.unlink(drawing_id, shared.profile_id)
    legend_store.history(copy.profile_id, "copied_from_shared", {"from": shared.profile_id, "source": shared.source_filename})
    return copy


def new_manual_profile(drawing_id: str, doc_id: str, filename: str) -> ConventionProfile:
    """An empty profile an engineer can fill in when no legend could be read from the drawing."""
    prof = ConventionProfile(
        profile_id=uuid.uuid4().hex[:12], drawing_id=drawing_id, scope="drawing", source_doc_id=doc_id,
        source_filename=filename, source_page=0, created_at=legend_store.now(),
    )
    legend_store.save_profile(prof)
    legend_store.history(prof.profile_id, "created_manually")
    return prof


# ---- use as separate context ----------------------------------------------------------------

PROVISIONAL = ("inferred_pattern", "generic_knowledge")

# General P&ID practice, used ONLY to suggest a provisional reading for a shape the drawing package
# itself does not define. These are labelled generic_knowledge everywhere and never presented as documented.
GENERIC_PRACTICE = {
    "circle": "Discrete instrument (commonly field mounted)",
    "square": "Shared display or control function (commonly)",
    "diamond": "Logic or interlock function (commonly)",
    "square+circle": "Shared display or control (commonly a control-system or panel function)",
    "square+diamond": "Logic function in a shared system (commonly)",
}


def _basis(e: ConventionEntry) -> str:
    return "companion_document" if e.source_kind == "project_reference" else e.source_kind


def _is_documented(e: ConventionEntry) -> bool:
    return e.source_kind in DOCUMENTED and e.status != "rejected"


def mode(profile: ConventionProfile | None) -> str:
    """documented: the drawing package states conventions. provisional: only inferred or generic readings exist."""
    if not profile:
        return "none"
    return "documented" if any(_is_documented(e) for e in profile.entries) else "provisional"


def _shape(s: str | None) -> str:
    return (s or "").replace(" ", "").lower()


def _state(profile: ConventionProfile, e: ConventionEntry) -> str:
    if e.source_kind in PROVISIONAL:
        return "provisional"
    return "approved" if profile.approval_status == "approved" and e.status in ("accepted", "edited") else "suggestion"


def _item(profile: ConventionProfile, e: ConventionEntry, kind: str) -> dict:
    return {
        "kind": kind, "entry_id": e.id, "profile_id": profile.profile_id, "text": e.normalized_meaning or e.original_text,
        "original": e.original_text, "state": _state(profile, e), "basis": _basis(e), "entry_status": e.status,
    }


def conventions_for_prompt(profile: ConventionProfile | None, symbol_kind: str) -> str:
    """Documented definitions relevant to one symbol, as extra prompt context. Empty when there are none.

    Only definitions the drawing package itself states are passed; inferred and generic readings never are.
    """
    if not profile:
        return ""
    docs = [e for e in profile.entries if _is_documented(e)]
    symbols = [e for e in docs if e.category == "instrument_symbol" and _shape(e.shape_hint) == _shape(symbol_kind)][:3]
    abbrs = [e for e in docs if e.category == "abbreviation" and e.term][:30]
    if not symbols and not abbrs:
        return ""
    label = lambda e: "approved" if _state(profile, e) == "approved" else "not yet approved by an engineer"  # noqa: E731
    lines = ["", "", "DRAWING-SPECIFIC CONVENTIONS (stated by this drawing package, not taken from any other drawing):"]
    for e in symbols:
        inner_outer = (e.shape_hint or "").split("+", 1)
        drawn = f"{inner_outer[1]} inside {inner_outer[0]}" if len(inner_outer) == 2 else e.shape_hint
        lines.append(f'- [{e.id}] Symbol drawn as {drawn}: {e.normalized_meaning or e.original_text} (legend says: "{e.original_text}") [{label(e)}]')
    for e in abbrs:
        lines.append(f'- [{e.id}] {e.term}: {e.normalized_meaning or e.original_text} [{label(e)}]')
    lines += [
        "Compare the symbol you see with these definitions and use one only when the symbol clearly matches it.",
        "Read the actual tag from the image; never invent characters.",
        'Add two keys to the JSON: "convention_entry_id" (the id of the symbol definition that applies, or null) and '
        '"convention_match" ("match", "mismatch" or "uncertain", or null if no symbol definition applies).',
    ]
    return "\n".join(lines)


def infer(drawing_id: str, doc_id: str, filename: str, d: dict) -> ConventionProfile | None:
    """Provisional conventions from the drawing itself. No model call.

    Groups symbols that look alike and records what was observed about each family. It does not claim a
    meaning. For a shape the package does not define, it adds a clearly labelled generic suggestion.
    """
    from collections import Counter, defaultdict

    fam: dict[str, dict] = defaultdict(lambda: {"n": 0, "letters": Counter()})
    for s in d.get("symbols", []):
        r = d.get("reads", {}).get(s["id"])
        if s.get("source") == "tile" or not r or r.get("is_instrument") is False:
            continue
        fam[s["kind"]]["n"] += 1
        if r.get("function_letters"):
            fam[s["kind"]]["letters"][str(r["function_letters"]).upper()] += 1
    if not fam:
        return None

    prof = legend_store.profile_for(drawing_id)
    if prof and prof.drawing_id != drawing_id:
        prof = None  # a profile linked from another document is never modified by inference
    if not prof:
        prof = ConventionProfile(
            profile_id=uuid.uuid4().hex[:12], drawing_id=drawing_id, scope="drawing", source_doc_id=doc_id,
            source_filename=filename, source_page=0, created_at=legend_store.now(),
        )
    # Refresh provisional entries nobody has reviewed; keep anything an engineer touched.
    prof.entries = [e for e in prof.entries if not (e.source_kind in PROVISIONAL and e.status == "suggested")]
    have = {(e.source_kind, _shape(e.shape_hint)) for e in prof.entries}
    documented = {_shape(e.shape_hint) for e in prof.entries if _is_documented(e) and e.category == "instrument_symbol"}
    n = max((int(e.id[1:]) for e in prof.entries if e.id[1:].isdigit()), default=0)
    for kind, f in sorted(fam.items(), key=lambda kv: -kv[1]["n"]):
        key = _shape(kind)
        if f["n"] >= 2 and ("inferred_pattern", key) not in have:
            seen = ", ".join(f"{k} ({v})" for k, v in f["letters"].most_common(6)) or "none read"
            n += 1
            prof.entries.append(ConventionEntry(
                id=f"C{n:03d}", category="instrument_symbol", term=kind,
                original_text=f"Observed {f['n']} symbols drawn as {kind}. Function letters seen: {seen}.",
                symbol_description=f"Repeated symbol family: {kind}", shape_hint=kind, source_kind="inferred_pattern",
                confidence=round(min(0.9, f["n"] / 10), 2),
            ))
        if key in GENERIC_PRACTICE and key not in documented and ("generic_knowledge", key) not in have:
            n += 1
            prof.entries.append(ConventionEntry(
                id=f"C{n:03d}", category="instrument_symbol", term=kind,
                original_text="General P&ID practice. This drawing does not state a definition for this symbol.",
                normalized_meaning=GENERIC_PRACTICE[key], shape_hint=kind, source_kind="generic_knowledge",
            ))
    legend_store.save_profile(prof)
    legend_store.history(prof.profile_id, "provisional_conventions_updated", {"families": len(fam)})
    return prof


def overlay(rec: dict, profile: ConventionProfile | None, doc: dict | None = None) -> dict:
    """Attach a structured `convention` reference to records. Existing fields are never changed.

    For each instrument it states which definition (if any) explains the symbol, where that definition
    comes from, and whether an engineer has approved it.
    """
    if not profile:
        return {"status": "none", "mode": "none"}
    live = [e for e in profile.entries if e.status != "rejected"]
    abbr = {norm(e.term): e for e in live if e.category == "abbreviation" and e.term}
    approved = profile.approval_status == "approved"
    reads = (doc or {}).get("reads", {})
    uncovered: list[str] = []
    rank = {"engineer_confirmed": 0, "drawing_legend": 1, "companion_document": 1, "project_reference": 1, "inferred_pattern": 2, "generic_knowledge": 3, "unknown": 4}

    def func_items(letters: str | None) -> list[dict]:
        if not letters:
            return []
        whole = abbr.get(norm(letters))
        if whole:
            return [_item(profile, whole, "function")]
        return [_item(profile, abbr[c], "function") for c in norm(letters) if c in abbr]

    def symbol_entry(symbol: str | None) -> ConventionEntry | None:
        options = [e for e in live if e.category == "instrument_symbol" and symbol and _shape(e.shape_hint) == _shape(symbol) and (e.normalized_meaning or e.source_kind in DOCUMENTED)]
        return min(options, key=lambda e: rank.get(e.source_kind, 9), default=None)

    for r in rec.get("instruments", []):
        e = symbol_entry(r.get("symbol"))
        flags: list[str] = []
        read = reads.get(r["id"], {})
        if read.get("convention_match") == "mismatch":
            flags.append(f"The reader reports that this symbol does not match legend entry {read.get('convention_entry_id')}")
        elif read.get("convention_match") == "uncertain":
            flags.append("The reader is unsure whether this symbol matches the legend definition")
        fn = func_items(r.get("function_letters"))
        if approved and abbr and r.get("function_letters") and not fn:
            flags.append(f"Function letters {r['function_letters']} are not defined in the approved legend")
            uncovered.append(r["id"])
        item = _item(profile, e, "symbol") if e else None
        r["convention"] = {
            "symbol": r.get("symbol"),
            "interpreted_meaning": item["text"] if item else None,
            "convention_basis": item["basis"] if item else "unknown",
            "profile_id": profile.profile_id,
            "convention_entry_id": item["entry_id"] if item else None,
            "state": item["state"] if item else "unknown",
            "review_status": "confirmed" if item and item["state"] == "approved" else "needs_review",
            "function": fn,
            "flags": flags,
        }
    for r in rec.get("valves", []):
        prefix = re.match(r"[A-Za-z]+", r.get("tag") or "")
        items = func_items(prefix.group(0) if prefix else None)
        for e in live:
            if e.category == "valve_symbol" and r.get("type") and r["type"].lower() in f"{e.term or ''} {e.original_text}".lower():
                items.append(_item(profile, e, "symbol"))
        if items:
            r["convention"] = {"profile_id": profile.profile_id, "function": items, "flags": [], "convention_basis": items[0]["basis"], "state": items[0]["state"], "review_status": "needs_review"}
    if uncovered:
        rec["checks"].append({
            "severity": "info", "category": "legend", "kind": "screening", "refs": uncovered[:50],
            "message": f"{len(uncovered)} instruments use function letters that the approved legend does not define. "
                       "The legend may be incomplete, or the letters may follow a standard the legend does not repeat.",
        })
    return {"status": "approved" if approved else "suggested", "mode": mode(profile), "profile_id": profile.profile_id}


def summary_for_ask(profile: ConventionProfile | None) -> list[dict] | None:
    if not profile:
        return None
    labels = {"drawing_legend": "stated in the drawing legend", "companion_document": "stated in a companion document",
              "project_reference": "stated in a companion document", "engineer_confirmed": "confirmed by an engineer",
              "inferred_pattern": "inferred from repeated symbols, no meaning established",
              "generic_knowledge": "general practice, not stated on this drawing", "unknown": "unknown"}
    return [
        {"category": e.category, "term": e.term, "text": e.original_text, "meaning": e.normalized_meaning,
         "basis": labels.get(e.source_kind), "engineer_approved": profile.approval_status == "approved" and e.status in ("accepted", "edited")}
        for e in profile.entries if e.status != "rejected"
    ][:120]
