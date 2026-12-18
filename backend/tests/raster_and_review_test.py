"""Scanned drawings, processing summary, engineer-added rows, answer-key export and call telemetry."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fitz
from fastapi.testclient import TestClient

from app import llm, main, spend
from app.fusion import iou
from app.ingest import detect_symbols
from stubs import DeterministicClient
from evaluate import score_list

SAMPLE = HERE.parent / "samples" / "sample_pid.pdf"

llm.VisionClient = DeterministicClient
main.time.sleep = lambda *_: None
c = TestClient(main.app)


def scanned_copy(dpi: int = 200) -> bytes:
    src = fitz.open(SAMPLE)[0]
    doc = fitz.open()
    pg = doc.new_page(width=src.rect.width, height=src.rect.height)
    pg.insert_image(pg.rect, pixmap=src.get_pixmap(dpi=dpi))
    return doc.tobytes()


# 1. a scanned copy is triaged as raster and still gets symbol candidates from the image
up = c.post("/api/documents", files={"file": ("scan.pdf", scanned_copy(), "application/pdf")}).json()
did = up["id"]
assert up["info"]["kind"] == "raster" and up["symbol_count"] > 40, up
truth = detect_symbols(fitz.open(SAMPLE)[0])
found = main.DOCS[did]["symbols"]
hit = sum(1 for t in truth if any(iou(t["bbox"], f["bbox"]) >= 0.5 for f in found))
print(f"1 raster candidates: {len(found)} found, {hit}/{len(truth)} of the real symbols matched")
assert hit / len(truth) >= 0.5, "raster candidate detection regressed"

assert c.post(f"/api/documents/{did}/process").status_code == 200
rec = c.get(f"/api/documents/{did}/records").json()
d = main.DOCS[did]
rereads = [s for s, f in d["fusion"].items() if f.get("via") == "close_reread"]
assert rereads, "instruments seen only by the tiles should be re-read up close on scanned pages"
assert any("Scanned drawing" in n for n in rec["coverage"]["notes"])
approx = [r for r in rec["instruments"] if r.get("source") == "tile"]
assert approx and all(any("approximate" in i["message"] for i in r["issues"]) for r in approx)
print(f"   {len(rereads)} tile-found instruments re-read up close; locations flagged approximate")

# 2. the summary keeps "did it run" apart from "is it complete"
sm = rec["summary"]
assert sm["processing"]["coverage_pct"] == 100 and sm["processing"]["failed"] == 0
assert "does not guarantee" in sm["caveat"]
assert {"symbol_candidates", "instruments", "valves", "lines", "equipment", "tables"} <= set(sm["observations"])
assert {"candidates_without_a_reading", "tile_only_locations", "reads_in_conflict"} <= set(sm["unresolved"])
assert {"auto_checked", "needs_review", "verify_manually", "confirmed_by_engineer", "reviewed_pct"} <= set(sm["review"])
print("2 summary ok:", sm["processing"], sm["review"])

# 3. an engineer adds a missed row with a location; it is marked and counted
before = len(rec["instruments"])
added = c.post(f"/api/documents/{did}/items", json={"kind": "instrument", "fields": {"tag": "ft 777", "function_letters": "FT", "loop_number": "777"}, "bbox": [100, 100, 130, 130]}).json()
assert added["id"] == "SM001"
assert c.post(f"/api/documents/{did}/items", json={"kind": "line", "fields": {"number": ""}}).status_code == 400
r2 = c.get(f"/api/documents/{did}/records").json()
m = next(r for r in r2["instruments"] if r["id"] == "SM001")
assert len(r2["instruments"]) == before + 1 and m["tag"] == "FT-777" and m["source"] == "manual" and m["status"] == "accepted"
assert m["provenance"]["method"] == "manual" and r2["summary"]["observations"]["added_by_engineer"] == 1
print("3 engineer-added row ok")

# 4. answer key from reviewed results, scored with the evaluation script
c.patch(f"/api/documents/{did}/review/{r2['instruments'][0]['id']}", json={"action": "accept"})
key = json.loads(c.get(f"/api/documents/{did}/answer-key").text)
tags = {x["tag"] for x in key["instruments"]}
assert "FT-777" in tags and len(key["instruments"]) == 2 and "Recall" in key["_note"]
score = score_list(r2["instruments"], key["instruments"], "tag")
assert score["recall"] == 1.0 and score["exact_matches"] == 2
print("4 answer-key export and scoring ok")

# 5. rejecting an added row removes it from the results and the key
c.patch(f"/api/documents/{did}/review/SM001", json={"action": "reject"})
assert "FT-777" not in {x["tag"] for x in json.loads(c.get(f"/api/documents/{did}/answer-key").text)["instruments"]}

# 6. per-call telemetry
n = spend.totals()["requests"]
spend.log_call("test-model", 100, 20, 350)
t = spend.totals()
assert t["requests"] == n + 1 and t["avg_latency_ms"] is not None
c.delete(f"/api/documents/{did}")
print("raster, summary, manual rows and telemetry tests passed")
