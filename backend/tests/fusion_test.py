"""Fusion of the close-crop reading with the sheet-tile reading."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from app.fusion import POSSIBLE, STRONG, associate, fuse_instruments, spatial_score


def box(x, y, size=38):
    return [x, y, x + size, y + size]


def sym(i, x, y, kind="circle"):
    return {"id": f"S{i:03d}", "kind": kind, "bbox": box(x, y), "size": 38}


def read(tag):
    return {"is_instrument": True, "tag": tag, "shape": "circle"}


def tile(tag, x, y, size=38, shape="circle"):
    return {"tag": tag, "bbox": box(x, y, size), "shape": shape, "seen": 1}


def run(symbols, tiles):
    reads = {s["id"]: read(t) for s, t in symbols}
    syms, rds, fu = fuse_instruments([s for s, _ in symbols], reads, tiles)
    return syms, rds, fu


# same tag, same place: a strong association; the tile observation is consumed
syms, _, fu = run([(sym(1, 100, 100), "PIT-30101")], [tile("PIT-30101", 101, 101)])
f = fu["S001"]
assert f["decision"] == "corroborated" and f["strength"] == "strong" and not f["ambiguous"] and len(syms) == 1
assert f["parts"] and f["score"] >= STRONG, "scores and parts are kept on the record"

# different tags at the same place: two readings of one object disagree
syms, _, fu = run([(sym(1, 100, 100), "PIT-30101")], [tile("PIT-30107", 102, 100)])
assert fu["S001"]["decision"] == "conflict" and fu["S001"]["tile_tag"] == "PIT-30107" and len(syms) == 1

# same tag at distant places: not the same object, nothing is consumed
syms, rds, fu = run([(sym(1, 100, 100), "PIT-30101")], [tile("PIT-30101", 600, 400)])
assert fu["S001"]["decision"] == "geometry_only" and len(syms) == 2
assert syms[1]["source"] == "tile" and fu[syms[1]["id"]]["decision"] == "tile_only"

# neighbouring instruments with different tags stay as separate rows
syms, _, fu = run([(sym(1, 100, 100), "PIT-30101")], [tile("PIT-30102", 150, 100)])
assert fu["S001"]["decision"] == "geometry_only" and len(syms) == 2, "45 pt apart is a different instrument, not a conflict"

# the strength of a same-tag match follows the score: strong, possible (flagged) or weak (not associated)
seen = set()
for shift, size, shape in [(0, 38, "circle"), (6, 34, "circle"), (14, 28, "circle"), (22, 22, "circle"), (36, 12, "circle"), (50, 12, "other")]:
    s0, t0 = sym(1, 100, 100), tile("PIT-30101", 100 + shift, 100, size, shape)
    score = associate(s0, read("PIT-30101"), t0)["score"]
    syms, _, fu = run([(s0, "PIT-30101")], [t0])
    d = fu["S001"]
    if score >= STRONG:
        assert d["decision"] == "corroborated" and not d["ambiguous"], (shift, score, d)
        seen.add("strong")
    elif score >= POSSIBLE:
        assert d["decision"] == "corroborated" and d["ambiguous"] and d["strength"] == "possible", (shift, score, d)
        seen.add("possible")
    else:
        assert d["decision"] == "geometry_only" and len(syms) == 2, (shift, score, d)
        seen.add("weak")
assert seen == {"strong", "possible", "weak"}, f"the cases should cover all three bands, got {seen}"

# two tile observations compete for one symbol: the same-tag one wins and the match is flagged ambiguous
syms, _, fu = run([(sym(1, 100, 100), "PIT-30101")], [tile("PIT-30107", 101, 100), tile("PIT-30101", 102, 101)])
f = fu["S001"]
assert f["decision"] == "corroborated" and f["tile_tag"] == "PIT-30101"
assert f["ambiguous"] and f["competing_candidates"] >= 1, "a rival observation makes the match worth checking"
assert len(syms) == 2 and fu[syms[1]["id"]]["decision"] == "tile_only", "the loser is kept as its own candidate"

# two symbols compete for one tile observation: one gets it, the other stays geometry-only
syms, _, fu = run([(sym(1, 100, 100), "PIT-30101"), (sym(2, 120, 100), "PIT-30101")], [tile("PIT-30101", 110, 100)])
decisions = sorted(fu[s]["decision"] for s in ("S001", "S002"))
assert decisions == ["corroborated", "geometry_only"], decisions
assert spatial_score(box(100, 100), box(101, 101)) > 0.9
print("fusion tests passed")
