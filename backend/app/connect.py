"""Basic component-to-line association from pipe geometry. Proximity evidence only, never confirmed.

Level 1: each line label is tied to the nearest straight pipe segment running the same way as the text.
Level 2: each valve or instrument is tied to the nearest pipe segment, and takes the line labels found
on the same connected run. Runs are joined where segment ends meet, and across valve bodies.
Diagonal pipes and branch topology are not handled.
"""
import fitz

MIN_LENGTH = 20.0
MIN_WIDTH = 0.9
END_TOL = 1.5
LABEL_REACH = 30.0
COMPONENT_REACH = 22.0
VALVE_BRIDGE_PAD = 10.0


def pipe_segments(page: fitz.Page) -> list[dict]:
    segs = []
    for d in page.get_drawings():
        if d.get("color") is None or d.get("fill") is not None or (d.get("width") or 0) < MIN_WIDTH:
            continue
        for it in d["items"]:
            if it[0] != "l":
                continue
            a, b = it[1], it[2]
            if abs(a.y - b.y) < 0.5 and abs(a.x - b.x) >= MIN_LENGTH:
                segs.append({"axis": "H", "p": (min(a.x, b.x), a.y), "q": (max(a.x, b.x), a.y)})
            elif abs(a.x - b.x) < 0.5 and abs(a.y - b.y) >= MIN_LENGTH:
                segs.append({"axis": "V", "p": (a.x, min(a.y, b.y)), "q": (a.x, max(a.y, b.y))})
    return segs


def _dist(pt, seg) -> float:
    (x0, y0), (x1, y1) = seg["p"], seg["q"]
    cx = min(max(pt[0], x0), x1)
    cy = min(max(pt[1], y0), y1)
    return ((pt[0] - cx) ** 2 + (pt[1] - cy) ** 2) ** 0.5


def _runs(segs: list[dict], bridge_boxes: list[list[float]]) -> list[int]:
    parent = list(range(len(segs)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        parent[find(a)] = find(b)

    ends = [(i, e) for i, s in enumerate(segs) for e in (s["p"], s["q"])]
    for n, (i, e) in enumerate(ends):
        for j, f in ends[n + 1:]:
            if i != j and abs(e[0] - f[0]) <= END_TOL and abs(e[1] - f[1]) <= END_TOL:
                union(i, j)
    for box in bridge_boxes:
        pad = VALVE_BRIDGE_PAD
        inside = {i for i, e in ends if box[0] - pad <= e[0] <= box[2] + pad and box[1] - pad <= e[1] <= box[3] + pad}
        inside = sorted(inside)
        for i in inside[1:]:
            union(inside[0], i)
    return [find(i) for i in range(len(segs))]


def _center(b):
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def associate(page: fitz.Page, lines: list[dict], valves: list[dict], instruments: list[dict]) -> dict[str, dict]:
    segs = pipe_segments(page)
    if not segs:
        return {}
    run_of = _runs(segs, [v["bbox"] for v in valves])

    # Level 1: label -> nearest same-direction segment -> run
    run_labels: dict[int, set[str]] = {}
    label_run: dict[str, dict] = {}
    for ln in lines:
        c = _center(ln["bbox"])
        vertical = (ln["bbox"][3] - ln["bbox"][1]) > (ln["bbox"][2] - ln["bbox"][0])
        best = min(
            ((i, _dist(c, s)) for i, s in enumerate(segs) if s["axis"] == ("V" if vertical else "H")),
            key=lambda t: t[1], default=None,
        )
        if best and best[1] <= LABEL_REACH:
            run_labels.setdefault(run_of[best[0]], set()).add(ln["number"])
            label_run[ln["id"]] = {"run": run_of[best[0]], "distance_pt": round(best[1], 1)}

    out: dict[str, dict] = {}
    for lid, info in label_run.items():
        out[lid] = {"run": info["run"], "distance_pt": info["distance_pt"], "level": 1}

    # Level 2: component -> nearest segment -> labels on the run
    for comp in [*valves, *instruments]:
        c = _center(comp["bbox"])
        best = min(((i, _dist(c, s)) for i, s in enumerate(segs)), key=lambda t: t[1])
        if best[1] > COMPONENT_REACH:
            out[comp["id"]] = {"line_number": None, "candidates": [], "note": "no pipe within reach", "level": 2, "association_type": "proximity"}
            continue
        run = run_of[best[0]]
        cands = sorted(run_labels.get(run, set()))
        out[comp["id"]] = {
            "line_number": cands[0] if len(cands) == 1 else None,
            "candidates": cands,
            "run": run,
            "distance_pt": round(best[1], 1),
            "note": "ambiguous: several line labels on this run" if len(cands) > 1 else ("no line label on this run" if not cands else "nearest pipe run, proximity only"),
            "level": 2,
            "association_type": "proximity",  # not geometry-supported or engineer-confirmed
        }
    return out
