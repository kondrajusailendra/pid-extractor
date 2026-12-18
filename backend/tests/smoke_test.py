import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

c = TestClient(app)


def test_pipeline_without_model():
    assert c.get("/api/health").json()["ok"] is True

    with open(ROOT / "samples" / "sample_pid.pdf", "rb") as f:
        r = c.post("/api/documents", files={"file": ("sample.pdf", f, "application/pdf")}).json()
    assert r["info"]["kind"] == "vector_no_text"
    assert r["symbol_count"] > 50

    doc = c.get(f"/api/documents/{r['id']}").json()
    assert c.get(f"/api/documents/{r['id']}/image?dpi=50").status_code == 200
    x0, y0, x1, y1 = doc["symbols"][0]["bbox"]
    k = c.get(f"/api/documents/{r['id']}/crop", params=dict(x0=x0, y0=y0, x1=x1, y1=y1, pad=6))
    assert k.status_code == 200 and k.content[:4] == b"\x89PNG"

    bad = c.post("/api/documents", files={"file": ("x.txt", b"hello", "text/plain")})
    assert bad.status_code == 400


if __name__ == "__main__":
    test_pipeline_without_model()
    print("smoke test passed")
