"""Excel export. Every row carries its source location on the drawing."""
import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HEAD_FILL = PatternFill("solid", fgColor="1D4ED8")
STATUS_LABEL = {
    "auto": "Auto-checked",
    "review": "Needs review",
    "manual": "Manual verification",
    "accepted": "Accepted",
    "edited": "Edited",
}

SHEETS = [
    ("Instruments", "instruments", [("Ref", "id"), ("Tag", "tag"), ("Function", "function_letters"), ("Loop", "loop_number"), ("Symbol", "symbol"), ("Location", "location_hint"), ("AI confidence (not calibrated)", "model_confidence"), ("Evidence agreement", "evidence_decision")]),
    ("Valves", "valves", [("Ref", "id"), ("Tag", "tag"), ("Type", "type"), ("Fail position", "fail_position")]),
    ("Lines", "lines", [("Ref", "id"), ("Line number", "number"), ("Size", "size"), ("Service", "service"), ("Spec", "spec")]),
    ("Equipment", "equipment", [("Ref", "id"), ("Tag", "tag"), ("Description", "description")]),
]


EVIDENCE_LABEL = {
    "corroborated": "Both reads agree", "possible_match": "Possible match (check)", "conflict": "Conflicting reads",
    "geometry_only": "Close crop only", "tile_only": "Tile only",
}


def symbol_label(s) -> str | None:
    """Nested symbols are stored outer shape first ("square+diamond"); say it the way an engineer reads it."""
    if not s or "+" not in s:
        return s
    outer, inner = s.split("+", 1)
    return f"{inner} in {outer}"


def _assoc(a) -> str:
    if not a or a.get("level") != 2:
        return ""
    if a.get("line_number"):
        return a["line_number"]
    return ("one of: " + ", ".join(a["candidates"])) if a.get("candidates") else ""


def _bbox(b) -> str:
    return ", ".join(f"{v:.1f}" for v in b) if b else ""


def build_workbook(items: list[tuple[dict, dict, list[dict]]], profiles: dict | None = None) -> bytes:
    """items: [(document, records, checks)] for each drawing to export."""
    wb = Workbook()
    wb.remove(wb.active)

    for title, key, cols in SHEETS:
        ws = wb.create_sheet(title)
        # A possible line association only makes sense for instruments and valves, and is proximity only.
        with_line = key in ("instruments", "valves")
        headers = (
            ["Drawing"] + [c[0] for c in cols] + ["Status", "Issues", "Original before edit"]
            + (["Possible line association (proximity, unverified)"] if with_line else [])
            + ["Found by", "Page", "Box on page (x0, y0, x1, y1 in pt)"]
        )
        ws.append(headers)
        for doc, rec, _ in items:
            for r in rec[key]:
                if r.get("review") == "rejected":
                    continue
                row = [doc["name"]] + [("Manual entry" if c[1] == "evidence_decision" and r.get("source") == "manual" else EVIDENCE_LABEL.get(r.get(c[1]), r.get(c[1])) if c[1] == "evidence_decision" else symbol_label(r.get(c[1])) if c[1] == "symbol" else r.get(c[1])) for c in cols]
                row += [
                    STATUS_LABEL.get(r.get("status"), r.get("status")),
                    "; ".join(i["message"] for i in r.get("issues", [])),
                    ", ".join(f"{k}={v}" for k, v in (r.get("original") or {}).items()),
                ]
                if with_line:
                    row.append(_assoc(r.get("line_association")))
                row += [(r.get("provenance") or {}).get("method", ""), r.get("page", 1), _bbox(r.get("bbox"))]
                ws.append(row)
        _style(ws)

    ws = wb.create_sheet("Tables")
    bold = Font(bold=True)
    for doc, rec, _ in items:
        for t in rec["tables"]:
            ws.append(["Drawing", doc["name"], "Table", t["title"], "Page", t.get("page", 1), "Box on page (pt)", _bbox(t.get("bbox")),
                       "Status", "INCOMPLETE: only part of this table was read" if t.get("incomplete") else "Read"])
            for c in ws[ws.max_row]:
                c.font = bold
                c.fill = PatternFill("solid", fgColor="DBEAFE")
            if t.get("headers"):
                ws.append(t["headers"])
                for c in ws[ws.max_row]:
                    c.font = bold
            for row in t["rows"]:
                ws.append(row)  # cell values exactly as transcribed; nothing filled in
            ws.append([])
        for reg in ((doc.get("coverage") or {}).get("tables") or {}).get("regions", []):
            if reg["status"] in ("failed", "skipped_over_cap") and not any(t["bbox"] == reg["bbox"] for t in rec["tables"]):
                ws.append(["Drawing", doc["name"], "Table region NOT READ", reg["title"], "Page", doc.get("source_page") or 1,
                           "Box on page (pt)", _bbox(reg["bbox"]), "Reason", f"{reg['status']}: {reg['message']}"])
                for c in ws[ws.max_row]:
                    c.font = Font(bold=True, color="B91C1C")
                ws.append([])
    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 28
    for col in "CDEFGHIJ":
        ws.column_dimensions[col].width = 26

    ws = wb.create_sheet("Checks")
    ws.append(["Drawing", "Severity", "Category", "Message", "Refs"])
    for doc, _, checks in items:
        for c in checks:
            ws.append([doc["name"], c["severity"], c["category"], c["message"], ", ".join(c["refs"])])
    _style(ws)

    if profiles:
        ws = wb.create_sheet("Conventions")
        ws.append(["Drawing", "Category", "Term", "Original legend wording", "Normalised meaning", "Symbol description", "Source", "Entry status", "Profile status", "Source file", "Page"])
        for name, prof in profiles.items():
            for e in prof.entries:
                if e.status == "rejected":
                    continue
                ws.append([name, e.category, e.term, e.original_text, e.normalized_meaning, e.symbol_description,
                           e.source_kind.replace("_", " "), e.status, prof.approval_status, prof.source_filename, prof.source_page + 1])
        _style(ws)

    ws = wb.create_sheet("Notes")
    for line in [
        "Machine-extracted data. Rows marked 'Needs review' or 'Manual verification' have not been confirmed.",
        "Model confidence is the model's own estimate and is not calibrated against ground truth.",
        "Status combines model confidence, format checks, duplicate checks, a second reading and, where present, the PDF text layer.",
        "Rejected rows are excluded from this export. Edited and accepted rows were confirmed by an engineer.",
    ]:
        ws.append([line])
    ws.column_dimensions["A"].width = 120

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _style(ws) -> None:
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = HEAD_FILL
        c.alignment = Alignment(vertical="center")
    ws.freeze_panes = "A2"
    for i, col in enumerate(ws.columns, 1):
        width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
        ws.column_dimensions[get_column_letter(i)].width = min(60, max(10, width + 2))
