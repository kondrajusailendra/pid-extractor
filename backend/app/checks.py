"""Cross-checks between the extracted lists and the drawing's own tables."""
import re
from collections import defaultdict

from .validate import EQUIP_RE, norm


def _check(severity: str, category: str, message: str, refs: list[str] | None = None, kind: str = "consistency") -> dict:
    """kind: coverage (parts not processed), consistency (sources disagree) or screening (engineering rule, not a confirmed error)."""
    return {"severity": severity, "category": category, "message": message, "refs": refs or [], "kind": kind}


def _table_tags(tables: list[dict], words: tuple[str, ...]) -> set[str]:
    tags = set()
    for t in tables:
        label = " ".join([t.get("title") or ""] + [str(h) for h in t.get("headers") or []]).lower()
        if not any(w in label for w in words):
            continue
        for row in t.get("rows") or []:
            for cell in row:
                c = str(cell).strip().upper()
                if EQUIP_RE.match(c):
                    tags.add(norm(c))
    return tags


def run_checks(doc: dict, rec: dict) -> list[dict]:
    live = {k: [r for r in rec[k] if r.get("review") != "rejected"] for k in ("instruments", "valves", "lines", "equipment")}
    out: list[dict] = []

    errors = [s for s, r in doc.get("reads", {}).items() if r.get("error")]
    if errors:
        out.append(_check("warning", "coverage", f"{len(errors)} symbols could not be read (model errors).", errors[:20], "coverage"))
    tile_errors = (doc.get("extras") or {}).get("tile_errors") or []
    if tile_errors:
        out.append(_check("warning", "coverage", f"{len(tile_errors)} sheet tiles failed; lines, valves and equipment may be incomplete.", kind="coverage"))
    if not rec["tables"] and doc.get("extras"):
        out.append(_check("info", "tables", "No equipment or nozzle table was read from the sheet, so table cross-checks were skipped."))

    # Equipment table versus equipment found on the drawing.
    drawing = {norm(e["tag"]): e for e in live["equipment"] if e.get("tag")}
    table = _table_tags(rec["tables"], ("equipment", "item"))
    if table:
        for t in sorted(table - set(drawing)):
            out.append(_check("warning", "equipment", f"{t} is in the equipment table but was not found on the drawing."))
        for t, e in drawing.items():
            if t not in table:
                out.append(_check("warning", "equipment", f"{e['tag']} is on the drawing but missing from the equipment table.", [e["id"]]))
    nozzle = _table_tags(rec["tables"], ("nozzle",))
    for t in sorted(nozzle - set(drawing)):
        out.append(_check("info", "nozzles", f"Nozzle table refers to {t}, which was not found on the drawing."))

    # Control valves should have an instrument in the same loop.
    loops = {re.sub(r"\D", "", i.get("loop_number") or i.get("tag") or "") for i in live["instruments"]}
    for v in live["valves"]:
        if v.get("type") in ("control", "shutdown") and v.get("tag"):
            digits = re.sub(r"\D", "", v["tag"])
            if digits and digits not in loops:
                out.append(_check("warning", "valves", f"{v['tag']} has no instrument with loop number {digits} on this sheet. It may be on another drawing.", [v["id"]], "screening"))

    # Vessels should be protected by a relief device somewhere on the sheet.
    vessels = [e for e in live["equipment"] if re.search(r"separator|vessel|drum|column|tower|scrubber", e.get("description") or "", re.I)]
    reliefs = [v for v in live["valves"] if v.get("type") == "relief" or re.match(r"P?S?V", (v.get("tag") or "").upper())]
    if vessels and live["valves"] and not reliefs:
        out.append(_check("warning", "safety", "Vessels are present but no relief valve was detected on this sheet. Protection may be shown on another drawing; this is a screening note, not a confirmed error.", [e["id"] for e in vessels], "screening"))

    # One line number carrying different sizes.
    sizes = defaultdict(set)
    for ln in live["lines"]:
        if ln.get("size"):
            sizes[norm(ln["number"])].add(ln["size"])
    for n, s in sizes.items():
        if len(s) > 1:
            out.append(_check("warning", "lines", f"Line {n} is read with different sizes: {', '.join(sorted(s))}. This may be a legitimate size change."))

    dup = [i for i in live["instruments"] if any("appears" in x["message"] for x in i["issues"])]
    if dup:
        out.append(_check("warning", "instruments", f"{len(dup)} instrument rows share a tag with another row.", [i["id"] for i in dup]))
    for kind, noun in (("valves", "valve"), ("lines", "line"), ("equipment", "equipment")):
        dup = [r for r in live[kind] if any("appears" in x["message"] for x in r["issues"])]
        if dup:
            out.append(_check("warning", kind, f"{len(dup)} {noun} rows share a value with another row.", [r["id"] for r in dup]))
    conflicts = [i for i in live["instruments"] if i.get("evidence_decision") == "conflict"]
    if conflicts:
        out.append(_check("warning", "instruments", f"{len(conflicts)} instruments are read differently by the close crop and the sheet tile.", [i["id"] for i in conflicts]))
    tile_only = [i for i in live["instruments"] if i.get("evidence_decision") == "tile_only"]
    if tile_only:
        out.append(_check("info", "instruments", f"{len(tile_only)} instruments were found only by the sheet-tile read (no matching geometry symbol).", [i["id"] for i in tile_only]))
    manual = [i for i in live["instruments"] if i.get("status") == "manual"]
    if manual:
        out.append(_check("info", "instruments", f"{len(manual)} instruments need manual verification.", [i["id"] for i in manual]))
    return out
