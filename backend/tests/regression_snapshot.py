"""Snapshot of the extraction output on the sample sheet, to detect unintended changes.

    python tests/regression_snapshot.py record    # write tests/snapshots/baseline.json
    python tests/regression_snapshot.py compare   # compare a fresh run with the baseline

Only fields that existed when the baseline was recorded are compared, so new additive
fields do not cause failures, but any change to existing values does.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from fastapi.testclient import TestClient

from app import llm, main
from stubs import DeterministicClient

SAMPLE = HERE.parent / "samples" / "sample_pid.pdf"
BASELINE = HERE / "snapshots" / "baseline.json"

KEYS = {
    "instruments": ["id", "tag", "function_letters", "loop_number", "symbol", "status", "bbox", "evidence_decision", "model_confidence"],
    "valves": ["id", "tag", "type", "fail_position", "status", "bbox"],
    "lines": ["id", "number", "size", "service", "spec", "status", "bbox"],
    "equipment": ["id", "tag", "description", "status", "bbox"],
}


def take() -> dict:
    llm.VisionClient = DeterministicClient
    main.time.sleep = lambda *_: None
    c = TestClient(main.app)
    did = c.post("/api/documents", files={"file": ("sample.pdf", SAMPLE.read_bytes(), "application/pdf")}).json()["id"]
    try:
        assert c.post(f"/api/documents/{did}/process").status_code == 200
        rec = c.get(f"/api/documents/{did}/records").json()
        # a review action must keep working and be reflected
        first = rec["instruments"][0]["id"]
        c.patch(f"/api/documents/{did}/review/{first}", json={"action": "edit", "fields": {"tag": "ft 100"}})
        rec2 = c.get(f"/api/documents/{did}/records").json()
        xlsx = c.get(f"/api/export.xlsx?ids={did}")
    finally:
        c.delete(f"/api/documents/{did}")
    snap = {name: [{k: r.get(k) for k in keys} for r in rec[name]] for name, keys in KEYS.items()}
    snap["tables"] = rec["tables"]
    snap["checks"] = [{"severity": x["severity"], "message": x["message"]} for x in rec["checks"]]
    snap["coverage_complete"] = rec["coverage"]["complete"]
    snap["edited_first"] = {k: rec2["instruments"][0].get(k) for k in ("tag", "status", "review")}
    snap["xlsx_ok"] = xlsx.status_code == 200 and xlsx.content[:2] == b"PK"
    return snap


def main_cli() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "compare"
    snap = json.loads(json.dumps(take()))
    if mode == "record":
        BASELINE.parent.mkdir(exist_ok=True)
        BASELINE.write_text(json.dumps(snap, indent=1), encoding="utf-8")
        print("baseline recorded:", {k: len(v) for k, v in snap.items() if isinstance(v, list)})
        return
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    diffs = [k for k in base if base[k] != snap.get(k)]
    if diffs:
        for k in diffs:
            print("CHANGED:", k)
        sys.exit(1)
    print("regression check passed: existing extraction output is identical to the baseline")


if __name__ == "__main__":
    main_cli()
