"""Targeted correctness fixes: candidate filtering, parse failures, citations, pages, duplicates, render errors."""
import io
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fitz
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import cache, extras, llm, main
from app.ingest import detect_symbols
from stubs import DeterministicClient

SAMPLE = HERE.parent / "samples" / "sample_pid.pdf"
RealClient = llm.VisionClient  # the real reader code, for testing parsing
llm.VisionClient = DeterministicClient
main.time.sleep = lambda *_: None
c = TestClient(main.app)


def upload(raw: bytes, name: str = "d.pdf") -> dict:
    return c.post("/api/documents", files={"file": (name, raw, "application/pdf")}).json()


def process(doc_id: str) -> dict:
    assert c.post(f"/api/documents/{doc_id}/process").status_code == 200
    return c.get(f"/api/documents/{doc_id}/records").json()


# ---- 1. candidate filtering --------------------------------------------------------------------
def sheet(groups: list[tuple[float, int]]) -> fitz.Page:
    """A page with outlined circles: [(diameter, how many), ...]. Circles are polygons, as in real drawings."""
    doc = fitz.open()
    page = doc.new_page(width=1200, height=900)
    x, y = 60.0, 60.0
    for diameter, n in groups:
        for _ in range(n):
            pts = [(x + diameter / 2 + diameter / 2 * math.cos(a * math.pi / 16), y + diameter / 2 + diameter / 2 * math.sin(a * math.pi / 16)) for a in range(32)]
            page.draw_polyline(pts + [pts[0]], color=(0, 0, 0), width=1)
            x += diameter + 30
            if x > 1050:
                x, y = 60.0, y + 140
    return page


def count(groups):
    return len(detect_symbols(sheet(groups)))


assert count([(38, 1)]) == 1, "a sheet with one instrument must not return nothing"
assert count([(38, 2)]) == 2
assert count([(38, 3)]) == 3
assert count([(38, 20)]) == 20
assert count([(38, 1), (30, 1)]) == 2, "two sizes on a tiny sheet: keep both"
# many at one size, a lone different size inside the range is kept, small frequent fittings and giants are not
assert count([(38, 30), (30, 2)]) == 32
assert count([(38, 30), (14, 4)]) == 30, "frequent small circles stay excluded"
assert count([(38, 30), (100, 1)]) == 30, "an outsized outline is not an instrument"
print("1 candidate filtering ok")

# ---- 2. malformed model output is a failure, never an empty success ----------------------------
class Scripted(RealClient):
    def __init__(self, replies):
        self.replies, self.calls, self.cache_hits = list(replies), 0, 0
        self.input_tokens = self.output_tokens = self.consecutive_failures = 0
        import threading
        self._lock = threading.Lock()

    def _chat(self, content, max_tokens, json_mode, system=None):
        return self.replies.pop(0)


good = '{"is_instrument": true, "tag": "PIT-30101", "confidence": 0.9}'
png = b"\x89PNG-test-%d" % id(object())
bad = Scripted(["this is not json at all", "still prose, sorry"]).read_symbol(png, png, hint="a")
assert bad.get("error") and bad["tag"] is None, bad
wrong = Scripted(['{"is_instrument": "maybe", "tag": ["x"]}'] * 2).read_symbol(png, png, hint="b")
assert wrong.get("error"), "wrong types must be rejected"
fenced = Scripted(["```json\n" + good + "\n```"]).read_symbol(png, png, hint="c")
assert fenced["tag"] == "PIT-30101" and not fenced.get("error")
# a failed answer is not cached: asking again with a good answer must return the good one
Scripted(["nope", "nope"]).read_symbol(png, png, hint="d")
assert Scripted([good]).read_symbol(png, png, hint="d")["tag"] == "PIT-30101"
# a prose answer gets one repair request that names the problem; a usable second answer is accepted
prose = Scripted(["This does not look like an instrument; it is a valve fitting.", good])
fixed = prose.read_symbol(png, png, hint="e")
assert fixed["tag"] == "PIT-30101" and not fixed.get("error") and prose.replies == [], "the repair request must have been used"
snip = Scripted(["Sorry, I cannot read this.", "Still cannot."]).read_symbol(png, png, hint="f")
assert "Still cannot" in snip["error"], "the failure carries a snippet of the reply so it can be diagnosed"
assert not llm.valid_tile({"lines": "abc"}) and llm.valid_tile({"lines": [], "valves": None})
assert not llm.valid_labels({"labels": "x"}) and not llm.valid_table({"rows": ["a"]}) and llm.valid_table({"rows": [["a"]], "headers": ["h"]})
print("2a parse validation ok")


class FailOnce(DeterministicClient):
    seen: set = set()

    def read_symbol(self, tight, ctx, hint="", conventions=""):
        if tight not in FailOnce.seen:
            FailOnce.seen.add(tight)
            return {"is_instrument": None, "tag": None, "confidence": 0.0, "error": "malformed model output"}
        return super().read_symbol(tight, ctx, hint)


llm.VisionClient = FailOnce
did = upload(SAMPLE.read_bytes(), "s.pdf")["id"]
assert c.post(f"/api/documents/{did}/process").status_code == 200
d = main.DOCS[did]
assert not [s for s, r in d["reads"].items() if r.get("error")], "failed reads must have been retried"
assert d["coverage"]["symbols"]["failed"] == 0 and d["coverage"]["complete"]
print("2b failed symbol reads are retried ok")
c.delete(f"/api/documents/{did}")


class AlwaysFail(DeterministicClient):
    def read_symbol(self, tight, ctx, hint="", conventions=""):
        return {"is_instrument": None, "tag": None, "confidence": 0.0, "error": "malformed model output"}


llm.VisionClient = AlwaysFail
did = upload(SAMPLE.read_bytes(), "s.pdf")["id"]
process(did)
cov = main.DOCS[did]["coverage"]
assert cov["symbols"]["failed"] > 50 and not cov["complete"], "unreadable answers must show as failures in coverage"
c.delete(f"/api/documents/{did}")
llm.VisionClient = DeterministicClient
print("2c coverage reports unreadable reads ok")

# ---- 3. Ask citations ---------------------------------------------------------------------------
class AskClient(DeterministicClient):
    answer = ""

    def ask(self, q, data):
        return AskClient.answer


llm.VisionClient = AskClient
did = upload(SAMPLE.read_bytes(), "s.pdf")["id"]
rec = process(did)
i, v, l, e = (rec[k][0]["id"] for k in ("instruments", "valves", "lines", "equipment"))
AskClient.answer = f"{i} and {i} again, {v}, {l}, {e}, TBL1, but not X{i}, S999 or TBL9."
got = c.post(f"/api/documents/{did}/ask", json={"question": "x"}).json()["sources"]
ids = [s["id"] for s in got]
assert ids == [i, v, l, e, "TBL1"], ids
assert all(s["bbox"] for s in got), "each source carries its box"
AskClient.answer = "Nothing found."
assert c.post(f"/api/documents/{did}/ask", json={"question": "x"}).json()["sources"] == []
c.delete(f"/api/documents/{did}")
print("3 ask citations ok")
llm.VisionClient = DeterministicClient

# ---- 4. source page numbers -------------------------------------------------------------------------
pkg = fitz.open()
pkg.insert_pdf(fitz.open(SAMPLE))
note = pkg.new_page(width=595, height=842)
note.insert_text((40, 60), "General notes", fontsize=12)
pkg.insert_pdf(fitz.open(SAMPLE))
res = upload(pkg.tobytes(), "pkg.pdf")
third = res["documents"][2]
assert third["source_page"] == 3
rec3 = process(third["id"])
rows = rec3["instruments"] + rec3["valves"] + rec3["lines"] + rec3["equipment"]
assert rows and {r["page"] for r in rows} == {3}, {r["page"] for r in rows}
assert {t["page"] for t in rec3["tables"]} == {3}
wb = load_workbook(io.BytesIO(c.get(f"/api/export.xlsx?ids={third['id']}").content))
ws = wb["Instruments"]
header = [x.value for x in ws[1]]
assert {ws.cell(row=r, column=header.index("Page") + 1).value for r in range(2, ws.max_row + 1)} == {3}
for dd in res["documents"]:
    c.delete(f"/api/documents/{dd['id']}")
print("4 source page numbers ok")

# ---- 5. duplicates are judged on final values ----------------------------------------------------------
did = upload(SAMPLE.read_bytes(), "s.pdf")["id"]
rec = process(did)
a, b = rec["instruments"][0], rec["instruments"][1]
assert a["tag"] != b["tag"]
dup_msgs = lambda r: [x["message"] for x in r["issues"] if "appears" in x["message"]]  # noqa: E731
c.patch(f"/api/documents/{did}/review/{b['id']}", json={"action": "edit", "fields": {"tag": a["tag"]}})
r2 = {r["id"]: r for r in c.get(f"/api/documents/{did}/records").json()["instruments"]}
assert dup_msgs(r2[a["id"]]) and dup_msgs(r2[b["id"]]), "an edit that creates a duplicate flags both rows"
assert r2[b["id"]]["status"] == "edited", "the engineer's edit keeps its status; the issue is shown"
c.patch(f"/api/documents/{did}/review/{b['id']}", json={"action": "reject"})
r3 = {r["id"]: r for r in c.get(f"/api/documents/{did}/records").json()["instruments"]}
assert not dup_msgs(r3[a["id"]]), "a rejected row no longer counts"
c.patch(f"/api/documents/{did}/review/{b['id']}", json={"action": "reset"})
r4 = {r["id"]: r for r in c.get(f"/api/documents/{did}/records").json()["instruments"]}
assert not dup_msgs(r4[a["id"]]) and r4[b["id"]]["tag"] == b["tag"], "reset restores the original value"
valve = rec["valves"][0]
c.post(f"/api/documents/{did}/items", json={"kind": "valve", "fields": {"tag": valve["tag"].lower()}})
rv = c.get(f"/api/documents/{did}/records").json()["valves"]
assert sum(1 for r in rv if dup_msgs(r)) == 2, "a manual valve duplicating an extracted one is flagged on both"
assert any("valve rows share" in x["message"] for x in c.get(f"/api/documents/{did}/records").json()["checks"])
c.delete(f"/api/documents/{did}")
print("5 duplicate checks ok")

# ---- 6. one rendering failure does not stop the rest ------------------------------------------------------
did = upload(SAMPLE.read_bytes(), "s.pdf")["id"]
target = list(main.DOCS[did]["symbols"][0]["bbox"])
real_render = main.render_crop


def flaky_render(page, bbox, **kw):
    if list(bbox) == target:
        raise RuntimeError("render failed")
    return real_render(page, bbox, **kw)


main.render_crop = flaky_render
rec = process(did)
main.render_crop = real_render
cov = main.DOCS[did]["coverage"]
assert cov["symbols"]["failed"] == 1 and cov["symbols"]["read"] == cov["symbols"]["total"] - 1
assert rec["instruments"], "other symbols were still read"

real_extras_render = extras.render_crop


def no_label_crops(page, bbox, **kw):
    if kw.get("dpi") == 400:
        raise RuntimeError("render failed")
    return real_extras_render(page, bbox, **kw)


extras.render_crop = no_label_crops
did2 = upload(SAMPLE.read_bytes(), "s2.pdf")["id"]
process(did2)
extras.render_crop = real_extras_render
cov2 = main.DOCS[did2]["coverage"]
assert cov2["lines"]["failed"] > 0 and not cov2["complete"]
assert all(t["status"] == "ok" for t in cov2["coverage"]["tiles"]) if "coverage" in cov2 else all(t["status"] == "ok" for t in cov2["tiles"])
c.delete(f"/api/documents/{did}")
c.delete(f"/api/documents/{did2}")
print("6 render errors stay local ok")

# ---- 7. tables: every region is accounted for, tall tables are read in row groups ----------------------------
import threading


class ManyTables(DeterministicClient):
    assigned: dict = {}
    lock = threading.Lock()

    def extract_tile(self, png):
        out = super().extract_tile(png)
        with ManyTables.lock:  # a tile keeps its table on the automatic second pass, as a cached answer would
            k = ManyTables.assigned.setdefault(png, len(ManyTables.assigned) + 1)
        out["tables"] = [{"title": f"Table {k}", "bbox": [0.1, 0.1, 0.4, 0.3]}] if k <= 6 else []
        return out


llm.VisionClient = ManyTables
did = upload(SAMPLE.read_bytes(), "s.pdf")["id"]
rec = process(did)
tcov = main.DOCS[did]["coverage"]["tables"]
assert tcov["found"] == 6 and tcov["read"] == 4 and tcov["skipped"] == 2, tcov
assert {r["status"] for r in tcov["regions"]} == {"read", "skipped_over_cap"}
assert not main.DOCS[did]["coverage"]["complete"] and any("not read" in n for n in main.DOCS[did]["coverage"]["notes"])
wb = load_workbook(io.BytesIO(c.get(f"/api/export.xlsx?ids={did}").content))
cells = [str(cell.value) for row in wb["Tables"].iter_rows() for cell in row if cell.value is not None]
assert sum(1 for x in cells if x == "Table region NOT READ") == 2, "skipped regions are listed in Excel"
assert "20VA301" in cells and "Page" in cells and "HP separator" in cells
c.delete(f"/api/documents/{did}")
llm.VisionClient = DeterministicClient

bands = extras._bands([0, 0, 300, 1000])
assert len(bands) == 3 and bands[0][1] == 0 and bands[-1][3] == 1000 and bands[1][1] < bands[0][3], "bands overlap so no row is cut"
assert extras._bands([0, 0, 300, 400]) == [[0, 0, 300, 400]]


class TallTable:
    def __init__(self, fail_part=None):
        self.calls, self.fail_part = [], fail_part

    def extract_table(self, png, headers=None):
        i = len(self.calls)
        self.calls.append(headers)
        if i == self.fail_part:
            raise RuntimeError("timeout")
        rows = [[f"r{n}", "x"] for n in range(i * 3, i * 3 + 4)]  # each part repeats the last row of the previous one
        return {"title": "Big table" if i == 0 else None, "headers": ["Tag", "Desc"] if i == 0 else headers, "rows": rows}


page = fitz.open(SAMPLE)[0]
tall = TallTable()
tables, status = extras.read_tables(page, tall, [{"title": "Big", "bbox": [0, 0, 300, 1000]}])
assert tall.calls[0] is None and tall.calls[1] == ["Tag", "Desc"] and tall.calls[2] == ["Tag", "Desc"], "headers repeat for every part"
assert [r[0] for r in tables[0]["rows"]] == [f"r{n}" for n in range(0, 10)], tables[0]["rows"]
assert tables[0]["parts"] == 3 and not tables[0]["incomplete"] and status[0]["status"] == "read"
partial, status = extras.read_tables(page, TallTable(fail_part=2), [{"title": "Big", "bbox": [0, 0, 300, 1000]}])
assert partial[0]["incomplete"] and status[0]["status"] == "failed" and "only in part" in status[0]["message"]
print("7 tables ok")

# ---- 8. corrections survive a retry that renumbers the results; unknown ids are refused -------------------------
class Shifting(DeterministicClient):
    add_valve = False

    def extract_tile(self, png):
        out = super().extract_tile(png)
        if Shifting.add_valve:
            out["valves"] = out["valves"] + [{"tag": "XV-1", "type": "gate", "bbox": [0.0, 0.0, 0.05, 0.05]}]
        return out


llm.VisionClient = Shifting
did = upload(SAMPLE.read_bytes(), "s.pdf")["id"]
rec = process(did)
psv = next(v for v in rec["valves"] if v["tag"] == "PSV-30101")
inst = rec["instruments"][3]
line = rec["lines"][0]
assert c.patch(f"/api/documents/{did}/review/{psv['id']}", json={"action": "edit", "fields": {"type": "globe"}}).status_code == 200
assert c.patch(f"/api/documents/{did}/review/{inst['id']}", json={"action": "reject"}).status_code == 200
assert c.patch(f"/api/documents/{did}/review/{line['id']}", json={"action": "accept"}).status_code == 200
for bad in ("S999", "V999", "L999", "E999", "Z001"):
    assert c.patch(f"/api/documents/{did}/review/{bad}", json={"action": "accept"}).status_code == 404, bad

Shifting.add_valve = True
rec2 = process(did)
valves = {v["tag"]: v for v in rec2["valves"]}
assert valves["XV-1"]["id"] != psv["id"] or valves["PSV-30101"]["id"] != psv["id"], "the test needs the ids to shift"
assert valves["PSV-30101"]["review"] == "edited" and valves["PSV-30101"]["type"] == "globe", "the correction followed its valve"
assert valves["XV-1"]["review"] is None and valves["SDV-30101"]["review"] is None
assert next(r for r in rec2["instruments"] if r["bbox"] == inst["bbox"])["status"] == "rejected"
assert next(r for r in rec2["lines"] if r["number"] == line["number"])["review"] == "accepted"
assert not main.DOCS[did].get("orphaned_reviews")
c.delete(f"/api/documents/{did}")
llm.VisionClient = DeterministicClient
print("8 corrections survive a retry ok")
print("fixes tests passed")
