"""One budget for a whole run, and shared convention profiles that cannot be edited from another drawing."""
import sys
import threading
import time
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fitz
import openai
from fastapi.testclient import TestClient

from app import legend_store, llm, main, spend
from stubs import DeterministicClient

RealClient = llm.VisionClient


class Quick(RealClient):
    """The real request accounting with a fake provider underneath."""

    def __init__(self, fail_first=0, hold=None):
        self.calls = self.cache_hits = self.input_tokens = self.output_tokens = self.consecutive_failures = 0
        self._lock = threading.Lock()
        self.fail_first, self.hold, self.started = fail_first, hold, 0

    def _complete(self, content, max_tokens, json_mode, system):
        self.started += 1
        if self.hold:
            self.hold.wait(5)
        if self.fail_first > 0:
            self.fail_first -= 1
            raise openai.APIConnectionError(request=types.SimpleNamespace(headers={}, url="http://x", method="POST"))
        return "ok", 1, 1


# keep the test away from the real spend records
spend.add = lambda *a, **k: None
spend.log_call = lambda *a, **k: None
spend.totals = lambda: {"estimated_usd": 0.0, "limit_usd": 15.0, "prices": {}}
spend._average_call_usd = lambda: 0.03
llm.RETRY_DELAYS = (0, 0)
ask = lambda client: client._chat([{"type": "text", "text": "x"}], 10, False)  # noqa: E731

# ---- one counter for the whole run, across clients and including retries ----------------------------------
spend.MAX_MODEL_CALLS = 5
spend.begin_run()
a, b, c3 = Quick(), Quick(), Quick()
for client, n in ((a, 2), (b, 2), (c3, 1)):
    for _ in range(n):
        ask(client)
try:
    ask(c3)
    raise AssertionError("the sixth request of the run must be refused")
except RuntimeError as e:
    assert "run reached" in str(e)
spend.begin_run()
ask(Quick())  # a new run starts from zero
spend.begin_run()
retrying = Quick(fail_first=2)
ask(retrying)
assert retrying.started == 3 and spend._run.calls == 3, "retries are requests too"
print("1 run-wide call limit ok")

# ---- parallel requests cannot all pass the spend check before any of them is recorded ----------------------
spend.MAX_MODEL_CALLS = 1000
spend.MAX_SPEND_USD = 0.10  # three in-flight requests at 0.03 fit; a fourth would not
spend.begin_run()
gate = threading.Event()
client = Quick(hold=gate)
outcomes = []


def worker():
    try:
        ask(client)
        outcomes.append("ok")
    except spend.BudgetExceeded:
        outcomes.append("refused")


threads = [threading.Thread(target=worker) for _ in range(8)]
for t in threads:
    t.start()
time.sleep(0.5)
gate.set()
for t in threads:
    t.join()
assert outcomes.count("ok") == 3 and outcomes.count("refused") == 5, outcomes
assert spend._run.in_flight == 0
spend.MAX_SPEND_USD = 15.0
print("2 concurrent spend reservation ok:", outcomes.count("ok"), "allowed,", outcomes.count("refused"), "refused")


# ---- shared convention profiles ---------------------------------------------------------------------------------
class LegendClient(DeterministicClient):
    def extract_legend(self, png, text_hint=""):
        return {"entries": [
            {"category": "abbreviation", "term": "PIT", "original_text": "PIT - Pressure Indicating Transmitter", "normalized_meaning": "Pressure indicating transmitter"},
            {"category": "note", "original_text": "ALL PRESSURES ARE GAUGE"},
        ]}


def legend_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((40, 60), "LEGEND", fontsize=14)
    for i in range(14):
        page.insert_text((40, 80 + 18 * i), " ".join(f"item{i}w{j}" for j in range(12)), fontsize=8)
    return doc.tobytes()


llm.VisionClient = LegendClient
spend.reserve_request = lambda: None  # the fake legend client makes no provider requests
c = TestClient(main.app)
src = c.post("/api/documents", files={"file": ("legend.pdf", legend_pdf(), "application/pdf")}).json()["id"]
dst = c.post("/api/documents", files={"file": ("plant.pdf", (HERE.parent / "samples" / "sample_pid.pdf").read_bytes(), "application/pdf")}).json()["id"]
assert c.post(f"/api/documents/{src}/legend/discover").json()["status"] == "suggested"
linked = c.post(f"/api/documents/{dst}/legend/link", json={"source_id": src}).json()
assert linked["linked_from"]["id"] == src
entry = linked["profile"]["entries"][0]["id"]
for resp in (
    c.patch(f"/api/documents/{dst}/legend/entries/{entry}", json={"action": "accept"}),
    c.post(f"/api/documents/{dst}/legend/entries", json={"category": "abbreviation", "term": "XV", "original_text": "XV - valve"}),
    c.post(f"/api/documents/{dst}/legend/approve", json={"approved": True}),
):
    assert resp.status_code == 409 and "Copy them" in resp.json()["detail"], resp.text
original = c.get(f"/api/documents/{src}/legend").json()["profile"]
assert all(e["status"] == "suggested" for e in original["entries"]) and original["approval_status"] == "unreviewed"

cloned = c.post(f"/api/documents/{dst}/legend/clone").json()
assert cloned["linked_from"] is None and cloned["profile"]["drawing_id"] == dst
assert cloned["profile"]["profile_id"] != original["profile_id"] and cloned["profile"]["approval_status"] == "unreviewed"
assert c.patch(f"/api/documents/{dst}/legend/entries/{entry}", json={"action": "accept"}).status_code == 200
after = c.get(f"/api/documents/{src}/legend").json()["profile"]
assert all(e["status"] == "suggested" for e in after["entries"]), "editing the copy never changes the shared original"
assert c.post(f"/api/documents/{dst}/legend/clone").status_code == 409, "nothing left to copy"
for d in (src, dst):
    c.delete(f"/api/documents/{d}")
assert legend_store.profile_for(dst) is None
print("3 shared profiles are read-only until copied ok")
print("budget and profile tests passed")
