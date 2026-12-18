"""Turn raw model output into engineering records: validate, deduplicate, score, apply reviews."""
import re
from collections import Counter

TAG_RE = re.compile(r"^[A-Z]{1,5}-?\d{2,6}[A-Z]?$")
EQUIP_RE = re.compile(r"^\d{0,3}[A-Z]{1,3}-?\d{2,5}[A-Z]?$")
LINE_RE = re.compile(r"\d+(\.\d+)?\s*[\"”']?\s*-?\s*[A-Z0-9]{1,8}\s*-\s*\d+", re.I)

EDITABLE = {
    "instrument": ["tag", "function_letters", "loop_number"],
    "valve": ["tag", "type", "fail_position"],
    "line": ["number", "size", "service", "spec"],
    "equipment": ["tag", "description"],
}


def norm(s) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def clean_tag(s):
    if not s:
        return None
    s = re.sub(r"\s+", "-", str(s).strip().upper())
    return s or None


def issue(severity: str, message: str, category: str = "consistency") -> dict:
    """category: structural (malformed or missing), consistency (sources or rows disagree), screening (engineering rule)."""
    return {"severity": severity, "message": message, "category": category}


def _status(conf, issues, agree) -> str:
    major = any(i["severity"] == "major" for i in issues)
    if major or (conf is not None and conf < 0.6):
        return "manual"
    if issues:
        return "review"
    if agree:
        return "auto"
    if conf is None or conf < 0.9:
        return "review"
    return "auto"


def _apply_review(rec: dict, kind: str, review: dict | None) -> dict:
    rec["review"] = None
    if not review:
        return rec
    action = review.get("action")
    rec["reviewed_at"] = review.get("at")
    if action == "edit":
        rec["original"] = {k: rec.get(k) for k in (review.get("fields") or {}) if k in EDITABLE[kind]}
        for k, v in (review.get("fields") or {}).items():
            if k in EDITABLE[kind]:
                rec[k] = (v or None) if isinstance(v, str) else v
        if kind == "instrument":
            rec["tag"] = clean_tag(rec.get("tag"))
        rec["review"] = "edited"
    elif action == "accept":
        rec["review"] = "accepted"
    elif action == "reject":
        rec["review"] = "rejected"
    if rec["review"]:
        rec["status"] = rec["review"]
    return rec


def instrument_records(doc: dict) -> list[dict]:
    reads = doc.get("reads", {})
    reviews = doc.get("reviews", {})
    verify = doc.get("verify", {})
    fusion = doc.get("fusion", {})
    words = set(doc.get("text_words") or [])
    recs = []
    for s in doc.get("symbols", []):
        r = reads.get(s["id"])
        if not r or r.get("is_instrument") is False:
            continue
        func = (r.get("function_letters") or "").strip().upper() or None
        loop = (r.get("loop_number") or "").strip() or None
        tag = clean_tag(r.get("tag")) or (f"{func}-{loop}" if func and loop else None)
        recs.append(
            {
                "id": s["id"],
                "kind": "instrument",
                "tag": tag,
                "function_letters": func,
                "loop_number": loop,
                "shape": r.get("shape") or s["kind"],
                "symbol": s["kind"],
                "location_hint": r.get("location_hint"),
                "model_confidence": r.get("confidence"),
                "notes": r.get("error") or r.get("notes") or "",
                "bbox": s["bbox"],
                "page": doc.get("source_page") or 1,
                "verify": verify.get(s["id"]),
                "text_layer": None,
                "source": s.get("source", "geometry"),
                "provenance": s.get("provenance") or {"method": "geometry", "symbol_bbox": s["bbox"]},
                "line_association": doc.get("assoc", {}).get(s["id"]),
                "evidence": {
                    "geometry_tag": clean_tag(r.get("tag")),
                    "geometry_confidence": r.get("confidence"),
                    "fusion": fusion.get(s["id"]),
                },
            }
        )

    for rec in recs:
        rec_pre = dict(rec)
        _apply_review(rec, "instrument", reviews.get(rec["id"]))
        issues = []
        tag = rec["tag"]
        if not tag:
            issues.append(issue("major", "No tag could be read", "structural"))
        else:
            if not TAG_RE.match(tag.replace("-", "")) and not TAG_RE.match(tag):
                issues.append(issue("minor", "Tag format is unusual", "structural"))
            func = rec["function_letters"]
            if func and not norm(tag).startswith(norm(func)):
                issues.append(issue("minor", "Function letters do not match the tag prefix"))
            if func and not rec["loop_number"]:
                issues.append(issue("minor", "Loop number missing", "structural"))
            if "-" in tag:
                head, tail = tag.split("-", 1)
                if re.search(r"[A-Z]", head) and re.search(r"[01]", head):
                    issues.append(issue("minor", "Letters part contains 0 or 1 (possible O or I)"))
                body = tail[:-1] if tail[-1:].isalpha() else tail
                if re.search(r"\d", tail) and re.search(r"[OISBZ]", body):
                    issues.append(issue("minor", "Number part contains a letter-like character"))
        fu = (rec["evidence"] or {}).get("fusion") or {}
        ambiguous = fu.get("decision") == "corroborated" and bool(fu.get("ambiguous"))
        rec["evidence_decision"] = "possible_match" if ambiguous else fu.get("decision")
        if ambiguous:
            issues.append(issue("minor", "The match between the close reading and the sheet-tile reading is ambiguous; check it"))
        if fu.get("decision") == "conflict":
            issues.append(issue("major", f"Sheet-tile reading disagrees: {fu.get('tile_tag')}"))
        elif fu.get("decision") == "tile_only":
            issues.append(issue("minor", "Found by the sheet-tile read only; location is approximate"))
        if rec.get("source") == "tile" and fu.get("decision") in ("corroborated", "conflict"):
            issues.append(issue("minor", "Location is approximate: it comes from the sheet-tile read"))
        if rec_pre["symbol"] and rec_pre["symbol"] != "tile" and "+" not in rec_pre["symbol"] and rec["shape"] in ("circle", "square", "diamond") and rec["shape"] != rec_pre["symbol"]:
            issues.append(issue("minor", f"Model says {rec['shape']}, geometry says {rec_pre['symbol']}"))
        if re.search(r"0.*O|O.*0|could be|ambiguous|unclear|unsure|blurry", rec["notes"], re.I):
            issues.append(issue("minor", "Model flagged ambiguity"))
        if words and tag:
            func, loop = rec["function_letters"], rec["loop_number"]
            hit = norm(tag) in {norm(w) for w in words} or (func and loop and func in words and loop in words)
            rec["text_layer"] = bool(hit)
            if not hit:
                issues.append(issue("major", "Tag not found in the PDF text layer"))
        v = rec["verify"]
        agree = bool(v and v.get("agree")) or (fu.get("decision") == "corroborated" and not ambiguous)
        if v and not v.get("agree"):
            issues.append(issue("major", f"Second reading disagrees: {v.get('tag') or 'unreadable'}"))
        rec["issues"] = issues
        if rec["review"] is None:
            rec["status"] = _status(rec["model_confidence"], issues, agree or rec["text_layer"])
    return recs


def _simple_records(items: list[dict], kind: str, doc: dict, key: str, pattern, label: str) -> list[dict]:
    reviews = doc.get("reviews", {})
    out = []
    for it in items:
        rec = {**it, "kind": kind, "page": doc.get("source_page") or 1, "line_association": doc.get("assoc", {}).get(it["id"])}
        _apply_review(rec, kind, reviews.get(it["id"]))
        issues = []
        val = rec.get(key)
        if not val:
            issues.append(issue("major" if kind != "valve" else "minor", f"No {label} read", "structural"))
        elif pattern and not pattern.search(str(val).upper() if kind != "line" else str(val)):
            issues.append(issue("minor", f"{label.capitalize()} format is unusual", "structural"))
        agree = False
        if kind == "line" and rec.get("detail_read") and rec.get("tile_number"):
            if norm(rec["tile_number"]) == norm(val):
                agree = True
            else:
                issues.append(issue("minor", f"Close-up read differs from the sheet-tile read: {rec['tile_number']}"))
        if kind == "valve" and rec.get("type") == "control" and not rec.get("fail_position"):
            issues.append(issue("minor", "Control valve without fail position", "screening"))
        rec["issues"] = issues
        if rec["review"] is None:
            if issues:
                rec["status"] = "manual" if any(i["severity"] == "major" for i in issues) else "review"
            else:
                # Seeing an item in two overlapping tiles is not independent proof of a correct read;
                # two reads from differently cropped images that agree are.
                rec["status"] = "auto" if agree else "review"
        out.append(rec)
    return out


MANUAL_PREFIX = {"instrument": "SM", "valve": "VM", "line": "LM", "equipment": "EM"}
MANUAL_MAIN = {"instrument": "tag", "valve": "tag", "line": "number", "equipment": "tag"}


def manual_records(doc: dict, kind: str) -> list[dict]:
    """Rows an engineer added because the extraction missed them. They carry no model reading."""
    reviews = doc.get("reviews", {})
    out = []
    for m in doc.get("manual", []):
        if m["kind"] != kind:
            continue
        rec = {
            "id": m["id"], "kind": kind, **{k: v for k, v in m["fields"].items() if k in EDITABLE[kind]},
            "bbox": m.get("bbox"), "page": doc.get("source_page") or 1, "source": "manual", "issues": [], "line_association": None,
            "provenance": {"method": "manual", "note": "added by an engineer" + ("" if m.get("bbox") else "; no location given"), "at": m.get("at")},
            "model_confidence": None, "symbol": None, "location_hint": None, "text_layer": None, "verify": None,
            "evidence": None, "evidence_decision": None,
        }
        _apply_review(rec, kind, reviews.get(m["id"]))
        if kind == "instrument":
            rec["tag"] = clean_tag(rec.get("tag"))
        if rec["review"] is None:
            rec["review"], rec["status"] = "accepted", "accepted"  # an engineer put it there
        out.append(rec)
    return out


DUP_LABEL = {"instrument": "Tag", "valve": "Tag", "line": "Line number", "equipment": "Tag"}


def flag_duplicates(rows: list[dict], kind: str) -> None:
    """Flag rows that now share a value. Uses the final values (after edits and added rows), skips rejected rows,
    and never deletes anything: the engineer decides which row is right."""
    key = MANUAL_MAIN[kind]
    live = [r for r in rows if r.get("status") != "rejected" and r.get(key)]
    counts = Counter(norm(r[key]) for r in live)
    for r in live:
        n = counts[norm(r[key])]
        if n > 1:
            r["issues"].append(issue("major", f"{DUP_LABEL[kind]} appears {n} times on this sheet"))
            if r.get("review") is None:
                r["status"] = "manual"


def all_records(doc: dict) -> dict:
    ex = doc.get("extras") or {}
    out = {
        "instruments": instrument_records(doc) + manual_records(doc, "instrument"),
        "valves": _simple_records(ex.get("valves", []), "valve", doc, "tag", TAG_RE, "tag") + manual_records(doc, "valve"),
        "lines": _simple_records(ex.get("lines", []), "line", doc, "number", LINE_RE, "line number") + manual_records(doc, "line"),
        "equipment": _simple_records(ex.get("equipment", []), "equipment", doc, "tag", EQUIP_RE, "tag") + manual_records(doc, "equipment"),
    }
    for name, kind in (("instruments", "instrument"), ("valves", "valve"), ("lines", "line"), ("equipment", "equipment")):
        flag_duplicates(out[name], kind)
    page = doc.get("source_page") or 1
    out["tables"] = [{**t, "page": page} for t in ex.get("tables", [])]
    return out
