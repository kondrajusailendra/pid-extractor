"""Score stored extraction results against a hand-checked answer key.

Usage (from the backend folder):
    python tests/evaluate.py eval/answer_key.json [document-id]

Without a document id, the most recently processed document with the key's drawing name is used.
Recall is reported separately from precision: a pipeline can be exact on what it found and still miss half.
Rejected rows are ignored; edited rows are scored with the engineer's corrected values.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import store
from app.fusion import iou
from app.validate import all_records, norm

FIELDS = {"instruments": "tag", "valves": "tag", "lines": "number", "equipment": "tag"}


def score_list(found: list[dict], truth: list[dict], field: str) -> dict:
    live = [r for r in found if r.get("review") != "rejected" and r.get(field)]
    got = {norm(r[field]): r for r in live}
    want = {norm(t[field]): t for t in truth if t.get(field)}
    hit = set(got) & set(want)
    ious = [iou(got[k]["bbox"], want[k]["bbox"]) for k in hit if got[k].get("bbox") and want[k].get("bbox") and any(want[k]["bbox"])]
    return {
        "truth": len(want),
        "found": len(got),
        "exact_matches": len(hit),
        "recall": round(len(hit) / len(want), 3) if want else None,
        "precision": round(len(hit) / len(got), 3) if got else None,
        "missed": sorted(want[k][field] for k in set(want) - set(got))[:15],
        "extra": sorted(got[k][field] for k in set(got) - set(want))[:15],
        "mean_box_iou": round(sum(ious) / len(ious), 3) if ious else None,
    }


def score_table(tables: list[dict], truth: list[dict]) -> dict:
    cells_ok = cells_total = 0
    for t in truth:
        read = next((x for x in tables if norm(x["title"]) == norm(t["title"])), None)
        for row in t.get("rows", []):
            for j, cell in enumerate(row):
                cells_total += 1
                if read and any(j < len(r) and norm(r[j]) == norm(cell) and norm(r[0]) == norm(row[0]) for r in read["rows"]):
                    cells_ok += 1
    return {"cells": cells_total, "correct": cells_ok, "cell_accuracy": round(cells_ok / cells_total, 3) if cells_total else None}


def main() -> None:
    key = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if str(key.get("_note", "")).startswith("Generated from reviewed results"):
        print("WARNING: this key was generated from the application's own results. Recall is only meaningful if it was\n"
              "checked against the original drawing and every missing item was added.\n", file=sys.stderr)
    docs = store.load_all()
    if len(sys.argv) > 2:
        doc = docs[sys.argv[2]]
    else:
        match = [d for d in docs.values() if d["name"] == key.get("drawing") and d.get("extras")]
        if not match:
            sys.exit("No processed document found for this answer key.")
        doc = match[-1]
    rec = all_records(doc)
    report = {name: score_list(rec[name], key.get(name, []), field) for name, field in FIELDS.items() if key.get(name)}
    if key.get("tables"):
        report["tables"] = score_table(rec["tables"], key["tables"])
    cov = doc.get("coverage") or {}
    report["coverage_complete"] = cov.get("complete")
    report["model_calls"] = (doc.get("usage") or {}).get("calls")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
