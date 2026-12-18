"""Dynamic drawing conventions: discovery, bases, prompt context, isolation, approval and fallbacks."""
import io
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fitz
from fastapi.testclient import TestClient

from app import legend_store, llm, main
from stubs import DeterministicClient

SAMPLE = HERE.parent / "samples" / "sample_pid.pdf"
LEGEND_ENTRIES = [
    {"category": "abbreviation", "term": "PIT", "original_text": "PIT - Pressure Indicating Transmitter", "normalized_meaning": "Pressure indicating transmitter", "confidence": 0.9},
    {"category": "abbreviation", "term": "SDV", "original_text": "SDV - Shutdown Valve", "normalized_meaning": "Shutdown valve", "confidence": 0.9},
    {"category": "instrument_symbol", "term": "Circle", "original_text": "Plain circle: panel mounted instrument", "normalized_meaning": "Panel mounted instrument", "shape_hint": "circle", "confidence": 0.8},
    {"category": "instrument_symbol", "term": "Shared display", "original_text": "Circle in square: shared display / control", "normalized_meaning": "Shared display or control", "shape_hint": "square+circle", "confidence": 0.8},
    {"category": "line_style", "term": "Dashed", "original_text": "Dashed line: electrical signal", "symbol_description": "dashed line", "confidence": 0.8},
    {"category": "note", "original_text": "ALL PRESSURES ARE GAUGE UNLESS NOTED", "confidence": 0.7},
]


class LegendClient(DeterministicClient):
    locate = {"regions": []}
    fail = False
    seen: list[tuple[str, str]] = []  # (symbol hint, convention text) for reads that received conventions

    def locate_legends(self, png):
        if LegendClient.fail:
            raise RuntimeError("boom")
        return LegendClient.locate

    def extract_legend(self, png, text_hint=""):
        return {"entries": [dict(e) for e in LEGEND_ENTRIES]}

    def read_symbol(self, tight, ctx, hint="", conventions=""):
        if conventions:
            LegendClient.seen.append((hint, conventions))
        return super().read_symbol(tight, ctx, hint)


def text_pdf(words_per_line: int, lines: int, title: str = "LEGEND", at=(40, 60)) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text(at, title, fontsize=14)
    for i in range(lines):
        page.insert_text((at[0], at[1] + 18 * (i + 1)), " ".join(f"item{i}w{j}" for j in range(words_per_line)), fontsize=8)
    return doc.tobytes()


llm.VisionClient = LegendClient
main.time.sleep = lambda *_: None
c = TestClient(main.app)


def upload(raw: bytes, name: str = "d.pdf") -> str:
    return c.post("/api/documents", files={"file": (name, raw, "application/pdf")}).json()["id"]


def process(doc_id: str) -> dict:
    assert c.post(f"/api/documents/{doc_id}/process").status_code == 200
    return c.get(f"/api/documents/{doc_id}/records").json()


# 1. text-layer discovery; wording preserved; documented basis; nothing approved
d1 = upload(text_pdf(12, 14))
r = c.post(f"/api/documents/{d1}/legend/discover").json()
prof = r["profile"]
assert r["status"] == "suggested" and r["mode"] == "documented", r
assert prof["scope"] == "drawing" and prof["approval_status"] == "unreviewed" and prof["version"] >= 1
assert prof["regions"][0]["method"] == "full_page"
assert all(e["status"] == "suggested" and e["source_kind"] == "drawing_legend" for e in prof["entries"])
assert prof["entries"][0]["original_text"] == "PIT - Pressure Indicating Transmitter"
d1b = upload(text_pdf(5, 8))
r = c.post(f"/api/documents/{d1b}/legend/discover").json()
assert r["profile"]["regions"][0]["method"] == "text_layer"
print("1 discovery from text layer ok")

# 2. no legend at all: extraction unchanged, provisional conventions are labelled as such
LegendClient.locate = {"regions": []}
d2 = upload(SAMPLE.read_bytes(), "sample.pdf")
LegendClient.seen.clear()
rec_plain = process(d2)
assert LegendClient.seen == [], "no documented conventions, so the reader prompt must be unchanged"
lg = c.get(f"/api/documents/{d2}/legend").json()
assert lg["mode"] == "provisional" and lg["status"] == "suggested"
bases = {e["source_kind"] for e in lg["profile"]["entries"]}
assert bases <= {"inferred_pattern", "generic_knowledge"} and "generic_knowledge" in bases, bases
assert all(e["normalized_meaning"] is None for e in lg["profile"]["entries"] if e["source_kind"] == "inferred_pattern")
inst = next(x for x in rec_plain["instruments"] if x.get("convention"))
assert inst["convention"]["convention_basis"] in ("generic_knowledge", "unknown") and inst["convention"]["state"] in ("provisional", "unknown")
assert inst["convention"]["review_status"] == "needs_review"
print("2 no-legend provisional mode ok")

# 3. a failing legend lookup never breaks extraction
LegendClient.fail = True
r = c.post(f"/api/documents/{d2}/legend/discover")
assert r.status_code == 200 and r.json()["status"] in ("failed", "not_found", "suggested")
LegendClient.fail = False
assert c.get(f"/api/documents/{d2}/records").status_code == 200
print("3 failure isolation ok")

# 4. a documented legend found before extraction reaches the reader prompt, only where relevant
d3 = upload(SAMPLE.read_bytes(), "plantB.pdf")
LegendClient.locate = {"regions": [{"title": "LEGEND", "bbox": [0.7, 0.05, 0.95, 0.3], "confidence": 0.8}]}
LegendClient.seen.clear()
rec_b = process(d3)
assert LegendClient.seen, "documented conventions should reach the symbol reader"
for hint, text in LegendClient.seen:
    assert "DRAWING-SPECIFIC CONVENTIONS" in text and "convention_match" in text
    assert "Dashed" not in text and "ALL PRESSURES" not in text  # only relevant categories
circle_reads = [t for h, t in LegendClient.seen if h == ""]
assert any("Panel mounted instrument" in t and "not yet approved" in t for t in circle_reads)
mode_b = c.get(f"/api/documents/{d3}/legend").json()
assert mode_b["mode"] == "documented"
sym = next(x for x in rec_b["instruments"] if x["convention"]["convention_basis"] == "drawing_legend")
assert sym["convention"]["state"] == "suggestion" and sym["convention"]["convention_entry_id"] and sym["convention"]["profile_id"]
# extraction values are identical to the run without a legend (same stub, same inputs)
for a, b in zip(rec_plain["instruments"], rec_b["instruments"]):
    assert (a["tag"], a["bbox"]) == (b["tag"], b["bbox"])
print("4 conventions reach the reader and stay traceable ok")

# 5. isolation: plant B's profile is not applied to the other drawing
lg2 = c.get(f"/api/documents/{d2}/legend").json()
assert lg2["profile"]["profile_id"] != mode_b["profile"]["profile_id"] and lg2["mode"] == "provisional"
print("5 profile isolation ok")

# 6. engineer review: accept, edit (wording kept), reject, add, approve
entries = {e["term"]: e for e in mode_b["profile"]["entries"] if e["source_kind"] == "drawing_legend"}
c.patch(f"/api/documents/{d3}/legend/entries/{entries['PIT']['id']}", json={"action": "accept"})
ed = c.patch(f"/api/documents/{d3}/legend/entries/{entries['Circle']['id']}", json={"action": "edit", "fields": {"normalized_meaning": "Field mounted instrument"}}).json()
circ = next(e for e in ed["profile"]["entries"] if e["id"] == entries["Circle"]["id"])
assert circ["status"] == "edited" and circ["source_kind"] == "engineer_confirmed"
assert circ["original_text"] == "Plain circle: panel mounted instrument" and circ["original_values"]["normalized_meaning"] == "Panel mounted instrument"
added = c.post(f"/api/documents/{d3}/legend/entries", json={"category": "abbreviation", "term": "XV", "original_text": "XV - On/off valve"}).json()
assert any(e["term"] == "XV" and e["source_kind"] == "engineer_confirmed" for e in added["profile"]["entries"])
v_before = added["profile"]["version"]
ap = c.post(f"/api/documents/{d3}/legend/approve", json={"approved": True}).json()
assert ap["status"] == "approved" and ap["profile"]["version"] > v_before
rec_app = c.get(f"/api/documents/{d3}/records").json()
approved_sym = next(x for x in rec_app["instruments"] if x["convention"]["state"] == "approved")
assert approved_sym["convention"]["interpreted_meaning"] == "Field mounted instrument" and approved_sym["convention"]["review_status"] == "confirmed"
print("6 review and approval ok")

# 7. Excel: Conventions sheet carries the basis
from openpyxl import load_workbook
wb = load_workbook(io.BytesIO(c.get(f"/api/export.xlsx?ids={d3}").content))
assert "Conventions" in wb.sheetnames
print("7 export ok")

# 8. a filename is only a hint, and association needs confirmation
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("plant_pid.pdf", SAMPLE.read_bytes())
    z.writestr("project_symbols_legend.pdf", text_pdf(12, 14, "SYMBOL LEGEND"))
    z.writestr("legend_notes_pid.pdf", SAMPLE.read_bytes())  # named like a legend, but it is a drawing
res = c.post("/api/documents/zip", files={"file": ("batch.zip", buf.getvalue(), "application/zip")}).json()
ids = {d["name"]: d["id"] for d in res["documents"]}
assert {d["name"]: d.get("role_hint") for d in res["documents"]} == {
    "plant_pid.pdf": None, "project_symbols_legend.pdf": "legend_candidate", "legend_notes_pid.pdf": "legend_candidate"}
LegendClient.locate = {"regions": []}
fake = c.post(f"/api/documents/{ids['legend_notes_pid.pdf']}/legend/discover").json()
assert fake["status"] == "not_found" and main.DOCS[ids["legend_notes_pid.pdf"]].get("role") is None
real = c.post(f"/api/documents/{ids['project_symbols_legend.pdf']}/legend/discover").json()
assert real["status"] == "suggested" and main.DOCS[ids["project_symbols_legend.pdf"]]["role"] == "legend"
before = c.get(f"/api/documents/{ids['plant_pid.pdf']}/legend").json()
assert before["profile"] is None and before["candidates"][0]["name"] == "project_symbols_legend.pdf"  # offered, not applied
conf = c.post(f"/api/documents/{ids['plant_pid.pdf']}/legend/link", json={"source_id": ids["project_symbols_legend.pdf"]}).json()
assert conf["status"] == "suggested" and conf["linked_from"]["name"] == "project_symbols_legend.pdf" and not conf["candidates"]
assert all(e["source_kind"] == "companion_document" for e in conf["profile"]["entries"])
c.delete(f"/api/documents/{ids['plant_pid.pdf']}/legend/link/{ids['project_symbols_legend.pdf']}")
assert c.get(f"/api/documents/{ids['plant_pid.pdf']}/legend").json()["profile"] is None
print("8 filename hint and confirmed association ok")

# 9. deleting a drawing removes its own conventions
c.delete(f"/api/documents/{d3}")
assert legend_store.profile_for(d3) is None
for i in (d1, d1b, d2, *ids.values()):
    c.delete(f"/api/documents/{i}")
print("legend tests passed")
