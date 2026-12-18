"""Multi-page PDFs become one drawing per page, classified from content, with nothing silently dropped."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fitz
from fastapi.testclient import TestClient

from app import llm, main, spend
from stubs import DeterministicClient

SAMPLE = HERE.parent / "samples" / "sample_pid.pdf"
llm.VisionClient = DeterministicClient
main.time.sleep = lambda *_: None
c = TestClient(main.app)


def package() -> bytes:
    doc = fitz.open()
    doc.insert_pdf(fitz.open(SAMPLE))  # page 1: a drawing
    legend = doc.new_page(width=595, height=842)
    legend.insert_text((40, 60), "LEGEND", fontsize=14)
    for i in range(14):
        legend.insert_text((40, 80 + 18 * i), " ".join(f"item{i}w{j}" for j in range(12)), fontsize=8)
    notes = doc.new_page(width=595, height=842)
    notes.insert_text((40, 60), "General cover sheet", fontsize=12)
    return doc.tobytes()


res = c.post("/api/documents", files={"file": ("package.pdf", package(), "application/pdf")}).json()
docs = res["documents"]
assert len(docs) == 3 and docs[0]["id"] == res["id"]
assert [d["page_type"] for d in docs] == ["pid", "legend", "reference"], [d["page_type"] for d in docs]
assert [d["source_page"] for d in docs] == [1, 2, 3] and all(d["page_count"] == 3 for d in docs)
assert docs[1].get("role_hint") == "legend_candidate" and main.DOCS[docs[1]["id"]]["legend_for"] == [docs[0]["id"], docs[2]["id"]]
assert docs[0]["name"] == "package.pdf (page 1 of 3)"
print("per-page split and classification ok:", [d["page_type"] for d in docs])

# each page is an ordinary drawing: the existing pipeline runs on page 1 unchanged
assert c.post(f"/api/documents/{docs[0]['id']}/process").status_code == 200
assert c.get(f"/api/documents/{docs[0]['id']}/records").json()["instruments"]

# pages beyond the cap are reported, not dropped silently
main.MAX_PAGES_PER_PDF = 2
res2 = c.post("/api/documents", files={"file": ("package.pdf", package(), "application/pdf")}).json()
assert len(res2["documents"]) == 2 and res2["skipped"] and "page 3 of 3" in res2["skipped"][0]["name"]
main.MAX_PAGES_PER_PDF = 12

# optional work respects the reserve; mandatory extraction does not
spend.RESERVE_USD = 1e9
assert not spend.can_afford_optional()
v = c.post(f"/api/documents/{docs[0]['id']}/verify")
assert v.status_code == 402, v.text
assert c.post(f"/api/documents/{docs[0]['id']}/process").status_code == 200
spend.RESERVE_USD = 3.0

for d in docs + res2["documents"]:
    c.delete(f"/api/documents/{d['id']}")
print("page tests passed")
