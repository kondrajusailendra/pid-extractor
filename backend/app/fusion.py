"""Spatial-semantic fusion of two independent views of the instruments.

Source A: geometry candidates, each read from a close crop.
Source B: the whole-sheet tile read.

Each observation of B is associated with at most one observation of A using
spatial overlap, tag similarity, shape compatibility and size compatibility.
The weights are starting heuristics, not statistically fitted values.
"""
from difflib import SequenceMatcher

from .validate import norm

WEIGHTS = {"spatial": 0.35, "semantic": 0.35, "category": 0.15, "context": 0.15}
STRONG, POSSIBLE = 0.85, 0.60


def _area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = _area(a) + _area(b) - inter
    return inter / union if union else 0.0


def spatial_score(a, b) -> float:
    ca = ((a[0] + a[2]) / 2, (a[1] + a[3]) / 2)
    cb = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    dist = ((ca[0] - cb[0]) ** 2 + (ca[1] - cb[1]) ** 2) ** 0.5
    size = max(a[2] - a[0], a[3] - a[1], 1.0)
    return max(iou(a, b), max(0.0, 1.0 - dist / (1.5 * size)))


def semantic_score(tag_a, tag_b) -> float:
    a, b = norm(tag_a), norm(tag_b)
    if not a or not b:
        return 0.0
    return 1.0 if a == b else SequenceMatcher(None, a, b).ratio() * 0.8


def category_score(symbol_kind: str, shape) -> float:
    if not shape or shape == "other":
        return 0.7
    return 1.0 if shape in (symbol_kind or "") else 0.5


def context_score(a, b) -> float:
    aa, ab = _area(a), _area(b)
    return min(aa, ab) / max(aa, ab) if aa and ab else 0.0


def associate(symbol: dict, read: dict, tile: dict) -> dict:
    parts = {
        "spatial": spatial_score(symbol["bbox"], tile["bbox"]),
        "semantic": semantic_score(read.get("tag"), tile.get("tag")),
        "category": category_score(symbol["kind"], tile.get("shape")),
        "context": context_score(symbol["bbox"], tile["bbox"]),
    }
    return {"score": round(sum(WEIGHTS[k] * v for k, v in parts.items()), 3), "parts": {k: round(v, 3) for k, v in parts.items()}}


SAME_PLACE = 0.60  # spatial score at which two boxes describe the same place on the sheet


def fuse_instruments(symbols: list[dict], reads: dict, tile_obs: list[dict]) -> tuple[list[dict], dict, dict]:
    """Returns (symbols, reads, fusion). Unmatched tile observations are added as new, separate candidates.

    A pair is associated only when the evidence supports it:
      - same tag and a combined score of at least POSSIBLE: an association (strong, or possible and flagged);
      - different tags but boxes on the same place: a conflict between two readings of one object;
      - anything else is weak. A weak pair consumes neither observation, so nearby but different instruments
        stay separate rows.
    Agreement between the two readings is evidence that they are consistent, not proof that either is right.
    """
    live = [s for s in symbols if s.get("source") != "tile" and reads.get(s["id"]) and reads[s["id"]].get("is_instrument") is not False]
    pairs = []
    for s in live:
        for j, t in enumerate(tile_obs):
            sp = spatial_score(s["bbox"], t["bbox"])
            if sp < 0.25:
                continue
            a = associate(s, reads[s["id"]], t)
            same = bool(norm(reads[s["id"]].get("tag"))) and norm(reads[s["id"]].get("tag")) == norm(t.get("tag"))
            if same and a["score"] >= POSSIBLE:
                kind = "match"
            elif not same and sp >= SAME_PLACE:
                kind = "conflict"
            else:
                continue  # weak: keeps both observations available
            pairs.append((0 if kind == "match" else 1, -a["score"], s["id"], j, kind, a))
    pairs.sort(key=lambda p: (p[0], p[1]))

    fusion: dict[str, dict] = {}
    used_tiles: set[int] = set()
    for _, _, sid, j, kind, a in pairs:
        if sid in fusion or j in used_tiles:
            continue
        t = tile_obs[j]
        rivals = sum(1 for p in pairs if (p[2] == sid) != (p[3] == j) and (p[2] == sid or p[3] == j))
        strength = "strong" if a["score"] >= STRONG else "possible" if a["score"] >= POSSIBLE else "weak"
        fusion[sid] = {
            "decision": "corroborated" if kind == "match" else "conflict",
            "score": a["score"],
            "strength": strength,
            "ambiguous": kind == "match" and (strength != "strong" or rivals > 0),
            "competing_candidates": rivals,
            "parts": a["parts"],
            "tile_tag": t.get("tag"),
            "tile_bbox": t["bbox"],
            "tile_seen": t.get("seen", 1),
        }
        used_tiles.add(j)
    for s in live:
        fusion.setdefault(s["id"], {"decision": "geometry_only", "score": None})

    symbols = [s for s in symbols if s.get("source") != "tile"]
    reads = {k: v for k, v in reads.items() if k in {s["id"] for s in symbols}}
    next_id = len(symbols) + 1
    for j, t in enumerate(tile_obs):
        if j in used_tiles:
            continue
        sid = f"S{next_id:03d}"
        next_id += 1
        symbols.append({"id": sid, "kind": "tile", "bbox": t["bbox"], "size": 0, "source": "tile", "provenance": t.get("provenance")})
        reads[sid] = {
            "is_instrument": True, "tag": t.get("tag"), "function_letters": t.get("function_letters"),
            "loop_number": t.get("loop_number"), "shape": t.get("shape"), "confidence": t.get("confidence"),
            "notes": "Read from the sheet tile only; location is approximate",
        }
        fusion[sid] = {"decision": "tile_only", "score": None}
    return symbols, reads, fusion
