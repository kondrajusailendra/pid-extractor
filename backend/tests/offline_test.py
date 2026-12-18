"""End-to-end check of the pipeline with a stubbed model, so it costs nothing to run."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

from app import llm, main

SAMPLE = Path(__file__).resolve().parent.parent / "samples" / "sample_pid.pdf"


class FakeClient(llm.VisionClient):
    def __init__(self):
        self.calls = self.cache_hits = self.input_tokens = self.output_tokens = 0
        import threading
        self._lock = threading.Lock()
        self.n = 0

    def read_symbol(self, tight, ctx, hint=""):
        with self._lock:
            self.n += 1
            n = self.n
        if n % 10 == 0:
            return {"is_instrument": False, "tag": None, "confidence": 0.9}
        tag = "PIT-30101" if n % 7 == 0 else f"PIT-{30000 + n}"
        return {"is_instrument": True, "shape": "circle", "tag": tag, "function_letters": "PIT",
                "loop_number": str(30000 + n), "confidence": 0.95 if n % 5 else 0.5, "notes": ""}

    def ping(self):
        pass

    def verify_symbol(self, tight, ctx):
        return {"tag": "PIT-30101"}

    def extract_tile(self, png):
        return {
            "instruments": [
                {"tag": "PIT-30102", "function_letters": "PIT", "loop_number": "30102", "shape": "circle", "confidence": 0.9, "bbox": [0.1, 0.1, 0.14, 0.16]},
            ],
            "lines": [{"number": '28"-PT-20-30101-BC01', "size": '28"', "service": "PT", "spec": "BC01", "bbox": [0.4, 0.5, 0.6, 0.53]}],
            "valves": [{"tag": "PSV-30101", "type": "relief", "bbox": [0.4, 0.4, 0.45, 0.45]}, {"tag": None, "type": "gate", "bbox": [0.2, 0.2, 0.24, 0.24]}],
            "equipment": [{"tag": "20VA301", "description": "HP separator", "bbox": [0.3, 0.3, 0.5, 0.45]}],
            "tables": [{"title": "Equipment list", "bbox": [0.05, 0.05, 0.3, 0.2]}],
        }

    def read_labels(self, crops):
        labels = []
        for i, (cid, _png) in enumerate(crops):
            if i % 3 == 0:
                labels.append({"id": cid, "text": '28"-PT-20-30101-BC01', "is_line_number": True, "number": f'{10 + i}"-PT-20-{30100 + i}-BC01', "size": f"{10 + i}\"", "service": "PT", "spec": "BC01"})
            else:
                labels.append({"id": cid, "text": "NOTE 1", "is_line_number": False, "number": None})
        return {"labels": labels}

    def extract_table(self, png, headers=None):
        return {"title": "Equipment list", "headers": ["Tag", "Description"], "rows": [["20VA301", "HP separator"], ["20VA999", "Other"]]}

    def ask(self, q, data):
        return "stub answer"


llm.VisionClient = FakeClient
c = TestClient(main.app)

doc = c.post("/api/documents", files={"file": ("sample.pdf", SAMPLE.read_bytes(), "application/pdf")}).json()
did = doc["id"]
assert c.post(f"/api/documents/{did}/process").status_code == 200
rec = c.get(f"/api/documents/{did}/records").json()
print("instruments", len(rec["instruments"]), "valves", len(rec["valves"]), "lines", len(rec["lines"]), "equipment", len(rec["equipment"]))
print("statuses", sorted({r["status"] for r in rec["instruments"]}))
print("checks", [x["message"][:70] for x in rec["checks"]][:6])
assert rec["instruments"] and rec["lines"] and rec["valves"] and rec["equipment"]
decisions = {r["evidence_decision"] for r in rec["instruments"]}
print("fusion decisions", sorted(d for d in decisions if d))
assert "tile_only" in decisions or "corroborated" in decisions or "conflict" in decisions
from app.extras import tile_grid
import fitz
tiles = tile_grid(fitz.Rect(0, 0, 2384, 1684))
print("tiles", len(tiles), "max tile", round(max(t.width for t in tiles)), "x", round(max(t.height for t in tiles)))
assert 16 <= len(tiles) <= 60 and tiles[-1].x1 == 2384 and tiles[-1].y1 == 1684 and max(t.width for t in tiles) <= 680.5
print("lines", len(rec["lines"]), "coverage", {k: v for k, v in rec["coverage"]["lines"].items()}, "complete", rec["coverage"]["complete"])
assert rec["lines"] and rec["lines"][0].get("detail_read")
assert rec["coverage"]["lines"]["geometry_candidates"] > 20, "geometry text discovery found too few strings"
assert rec["coverage"]["tiles"] and all(t["status"] == "ok" for t in rec["coverage"]["tiles"])
assoc = [r for r in rec["valves"] + rec["instruments"] if r.get("line_association")]
print("with association info", len(assoc))
assert rec["instruments"][0]["provenance"]["method"] in ("geometry", "tile")
assert rec["tables"] and rec["tables"][0]["rows"] and rec["tables"][0]["bbox"]

first = rec["instruments"][0]["id"]
assert c.patch(f"/api/documents/{did}/review/{first}", json={"action": "edit", "fields": {"tag": "ft 100"}}).status_code == 200
assert c.patch(f"/api/documents/{did}/review/{rec['instruments'][1]['id']}", json={"action": "reject"}).status_code == 200
rec2 = c.get(f"/api/documents/{did}/records").json()
assert rec2["instruments"][0]["tag"] == "FT-100" and rec2["instruments"][0]["status"] == "edited"
assert rec2["instruments"][0]["original"]["tag"] and rec2["instruments"][0]["reviewed_at"]
assert rec2["instruments"][1]["status"] == "rejected"

v = c.post(f"/api/documents/{did}/verify").json()
print("verify", v["checked"], v["agreed"], v["disagreed"])
ask = c.post(f"/api/documents/{did}/ask", json={"question": "how many?"}).json()
assert ask["answer"] == "stub answer" and ask["sources"] == []

x = c.get(f"/api/export.xlsx?ids={did}")
assert x.status_code == 200 and x.content[:2] == b"PK"
c.delete(f"/api/documents/{did}")

# Failure handling: unreachable endpoint fails fast and keeps nothing half-written.
import openai
import time


class DeadClient(FakeClient):
    def ping(self):
        raise openai.APIConnectionError(request=__import__("types").SimpleNamespace(headers={}, url="http://x", method="POST"))


llm.VisionClient = DeadClient
doc2 = c.post("/api/documents", files={"file": ("s.pdf", SAMPLE.read_bytes(), "application/pdf")}).json()["id"]
r = c.post(f"/api/documents/{doc2}/process")
assert r.status_code == 503 and "connect" in r.json()["detail"].lower(), r.text
assert main.DOCS[doc2]["extras"] is None


# One tile fails on the first pass; the automatic second pass completes the sheet.
class FlakyClient(FakeClient):
    instances = 0
    armed = True

    def __init__(self):
        super().__init__()
        FlakyClient.instances += 1
        self.mine = FlakyClient.instances
        self.tile_calls = 0

    def extract_tile(self, png):
        self.tile_calls += 1
        if FlakyClient.armed:  # the very first tile request of the run fails once
            FlakyClient.armed = False
            raise RuntimeError("boom")
        return super().extract_tile(png)


llm.VisionClient = FlakyClient
main.time.sleep = lambda *_: None
ok = c.post(f"/api/documents/{doc2}/process")
assert ok.status_code == 200 and ok.json()["attempts"] >= 2 and ok.json()["complete"], ok.text
c.delete(f"/api/documents/{doc2}")
print("offline test passed")
