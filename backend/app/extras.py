"""Sheet-level extraction: overlapping tiles, geometry text discovery, line labels, tables."""
import math
import os
from concurrent.futures import ThreadPoolExecutor

import fitz

from .config import CROP_CONFIG
from .ingest import render_crop
from .validate import LINE_RE, norm

HALF = 14  # fallback half-size in points when the model gives only a point
MAX_TABLES = int(os.getenv("MAX_TABLES", "4"))


def _starts(length: float, size: float, step: float) -> list[float]:
    if length <= size:
        return [0.0]
    n = math.ceil((length - size) / step) + 1
    gap = (length - size) / (n - 1)  # spread evenly so the last tile ends on the page edge
    return [i * gap for i in range(n)]


def tile_grid(rect: fitz.Rect, size: float | None = None, overlap: float | None = None) -> list[fitz.Rect]:
    cfg = CROP_CONFIG["sheet_tiles"]
    size = size or cfg["size_pt"]
    overlap = cfg["overlap_ratio"] if overlap is None else overlap
    step = size * (1 - overlap)
    return [
        fitz.Rect(rect.x0 + x, rect.y0 + y, min(rect.x1, rect.x0 + x + size), min(rect.y1, rect.y0 + y + size))
        for y in _starts(rect.height, size, step)
        for x in _starts(rect.width, size, step)
    ]


def _f(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if 0 <= f <= 1 else None


def locate(tile: fitz.Rect, item: dict) -> list[float] | None:
    """Convert the model's tile-relative box (or point) into page coordinates."""
    b = item.get("bbox")
    if isinstance(b, (list, tuple)) and len(b) == 4:
        x0, y0, x1, y1 = (_f(v) for v in b)
        if None not in (x0, y0, x1, y1) and x1 > x0 and y1 > y0:
            return [round(tile.x0 + x0 * tile.width, 2), round(tile.y0 + y0 * tile.height, 2),
                    round(tile.x0 + x1 * tile.width, 2), round(tile.y0 + y1 * tile.height, 2)]
    x, y = _f(item.get("x")), _f(item.get("y"))
    if x is None or y is None:
        return None
    px, py = tile.x0 + x * tile.width, tile.y0 + y * tile.height
    return [round(px - HALF, 2), round(py - HALF, 2), round(px + HALF, 2), round(py + HALF, 2)]


def _s(v):
    v = None if v is None else str(v).strip()
    return v or None


def _center(b):
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _near(a: list[float], b: list[float], tol: float) -> bool:
    (ax, ay), (bx, by) = _center(a), _center(b)
    return abs(ax - bx) < tol and abs(ay - by) < tol


def _union(a: list[float], b: list[float]) -> list[float]:
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def _overlaps(a: list[float], b: list[float]) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _inside(point, box, pad: float = 0) -> bool:
    return box[0] - pad <= point[0] <= box[2] + pad and box[1] - pad <= point[1] <= box[3] + pad


def discover_text(page: fitz.Page, symbols: list[dict]) -> list[dict]:
    """Find text strings from the drawing's own geometry, with no model call.

    Outlined text is stored as filled compound paths, one per string. Elongated filled
    paths of text height are candidates; their box and direction come from the vector data.
    """
    cfg = CROP_CONFIG["text_discovery"]
    out = []
    for d in page.get_drawings():
        if d.get("fill") is None or d.get("color") is not None or len(d["items"]) < cfg["min_subpaths"]:
            continue
        r = d["rect"]
        lo, hi = min(r.width, r.height), max(r.width, r.height)
        if not (cfg["min_width_pt"] <= hi <= cfg["max_width_pt"] and 2 <= lo <= cfg["max_height_pt"] and hi / max(lo, 0.1) >= cfg["min_aspect"]):
            continue
        box = [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)]
        if any(_inside(_center(box), s["bbox"]) for s in symbols):
            continue  # text inside an instrument bubble is read by the symbol reader
        out.append({"bbox": box, "orientation": "H" if r.width >= r.height else "V"})
    out.sort(key=lambda c: (round(c["bbox"][1] / 20), c["bbox"][0]))
    return out


def extract_extras(page: fitz.Page, client, symbols: list[dict] | None = None, workers: int = 4) -> dict:
    tiles = tile_grid(page.rect)
    cfg = CROP_CONFIG["sheet_tiles"]
    ids = [f"T{i:02d}" for i in range(1, len(tiles) + 1)]

    def work(arg):
        tid, t = arg
        try:
            png = render_crop(page, [t.x0, t.y0, t.x1, t.y1], dpi=cfg["dpi"], max_px=cfg["max_dimension_px"])
            return tid, t, client.extract_tile(png), None
        except Exception as e:  # one failed tile must not lose the rest
            return tid, t, None, str(e)[:200]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(work, zip(ids, tiles)))

    valves: dict = {}
    equipment: dict[str, dict] = {}
    instruments: list[dict] = []
    tile_lines: list[dict] = []
    regions: list[dict] = []
    tile_cov = []
    errors: list[str] = []

    def merge(store: dict, key, rec: dict):
        if key in store:
            old = store[key]
            old["seen"] += 1
            for k, v in rec.items():
                if old.get(k) is None and v is not None:
                    old[k] = v
        else:
            store[key] = {**rec, "seen": 1}

    for tid, tile, out, err in results:
        failed = err or not out or out.get("parse_error")
        tile_cov.append({"id": tid, "bbox": [round(v, 1) for v in (tile.x0, tile.y0, tile.x1, tile.y1)],
                         "status": "failed" if failed else "ok", "error": err if failed else None})
        if failed:
            errors.append(f"tile {tid}: {err or 'unparseable output'}")
            continue

        def prov(item):
            return {"method": "tile", "tile_id": tid, "tile_bbox": [round(v, 1) for v in (tile.x0, tile.y0, tile.x1, tile.y1)], "tile_fraction_bbox": item.get("bbox")}

        for it in out.get("lines") or []:
            num, box = _s(it.get("number")), locate(tile, it)
            if num and box:
                tile_lines.append({"number": num, "bbox": box, "rotation": it.get("rotation") if it.get("rotation") in (90, 180, 270) else 0, "tile_id": tid})
        for it in out.get("valves") or []:
            box = locate(tile, it)
            if not box:
                continue
            tag = _s(it.get("tag"))
            key = norm(tag) if tag else ("pos", _s(it.get("type")), round((box[0] + box[2]) / 48), round((box[1] + box[3]) / 48))
            merge(valves, key, {"tag": tag, "type": _s(it.get("type")), "fail_position": _s(it.get("fail_position")), "bbox": box, "provenance": prov(it)})
        for it in out.get("equipment") or []:
            tag, box = _s(it.get("tag")), locate(tile, it)
            if tag and box:
                merge(equipment, norm(tag), {"tag": tag, "description": _s(it.get("description")), "bbox": box, "provenance": prov(it)})
        for it in out.get("instruments") or []:
            box, tag = locate(tile, it), _s(it.get("tag"))
            if not (box and tag):
                continue
            twin = next((i for i in instruments if norm(i["tag"]) == norm(tag) and _near(i["bbox"], box, 20)), None)
            if twin:
                twin["seen"] += 1
            else:
                instruments.append({
                    "tag": tag, "function_letters": _s(it.get("function_letters")), "loop_number": _s(it.get("loop_number")),
                    "shape": _s(it.get("shape")), "confidence": it.get("confidence"), "bbox": box, "seen": 1, "provenance": prov(it),
                })
        for t in out.get("tables") or []:
            box = locate(tile, t)
            if not box:
                continue
            title = _s(t.get("title")) or "Table"
            same = next((r for r in regions if r["title"].lower() == title.lower() or (_overlaps(r["bbox"], box) and _near(r["bbox"], box, 120))), None)
            if same:
                same["bbox"] = _union(same["bbox"], box)
            else:
                regions.append({"title": title, "bbox": box})

    to_read, over_cap = regions[:MAX_TABLES], regions[MAX_TABLES:]
    tables, table_status = read_tables(page, client, to_read)
    table_status += [
        {"title": r["title"], "bbox": [round(v, 2) for v in r["bbox"]], "status": "skipped_over_cap",
         "message": f"more than {MAX_TABLES} table regions on this sheet; this one was not read"}
        for r in over_cap
    ]
    errors += [f"table '{t['title']}': {t['message']}" for t in table_status if t["status"] == "failed"]
    n_status = lambda name: sum(1 for t in table_status if t["status"] == name)  # noqa: E731

    lines, line_stats, line_errors = read_line_labels(page, client, symbols or [], tile_lines, [t["bbox"] for t in tables], workers)
    errors += line_errors

    def numbered(prefix: str, items):
        out = []
        for i, rec in enumerate(sorted(items, key=lambda r: (round(r["bbox"][1] / 40), r["bbox"][0])), 1):
            out.append({"id": f"{prefix}{i:03d}", **rec})
        return out

    return {
        "lines": numbered("L", lines),
        "valves": numbered("V", valves.values()),
        "equipment": numbered("E", equipment.values()),
        "instruments": instruments,
        "tables": tables,
        "tiles": len(tiles),
        "tile_errors": errors,
        "coverage": {
            "tiles": tile_cov,
            "tables": {"found": len(regions), "read": len(tables), "failed": n_status("failed"), "not_tables": n_status("not_a_table"), "skipped": n_status("skipped_over_cap"), "regions": table_status},
            "lines": line_stats,
        },
    }


TABLE_SPLIT_PT = float(os.getenv("TABLE_SPLIT_PT", "480"))


def _bands(bbox: list[float]) -> list[list[float]]:
    """Cut a tall table into row groups, overlapping slightly so no row is cut in half."""
    x0, y0, x1, y1 = bbox
    h = y1 - y0
    if h <= TABLE_SPLIT_PT:
        return [list(bbox)]
    n = math.ceil(h / TABLE_SPLIT_PT)
    step, overlap = h / n, h / n * 0.06
    return [[x0, max(y0, y0 + i * step - overlap), x1, min(y1, y0 + (i + 1) * step + overlap)] for i in range(n)]


def _join_rows(rows: list, new: list) -> list:
    """Append a band's rows, dropping rows repeated only because the bands overlap."""
    for k in range(min(3, len(rows), len(new)), 0, -1):
        if rows[-k:] == new[:k]:
            return rows + new[k:]
    return rows + new


def read_tables(page: fitz.Page, client, regions: list[dict]) -> tuple[list[dict], list[dict]]:
    """Read each table region, in row groups when it is tall, repeating the headers for every group.

    Returns the tables and one status per region: read, failed (including a table read only in part),
    or not_a_table. Nothing is dropped silently.
    """
    cfg = CROP_CONFIG["tables"]
    tables, status = [], []
    for r in regions:
        bands = _bands(r["bbox"])
        headers, rows, title, notes, problems, any_rows = None, [], None, [], [], False
        for i, band in enumerate(bands):
            label = f"part {i + 1} of {len(bands)}" if len(bands) > 1 else "table"
            try:
                png = render_crop(page, band, pad=cfg["padding_pt"], dpi=cfg["dpi"], max_px=cfg["max_dimension_px"])
                out = client.extract_table(png, headers) if headers else client.extract_table(png)
            except Exception as e:
                problems.append(f"{label}: {str(e)[:100]}")
                continue
            if out.get("parse_error"):
                problems.append(f"{label}: unreadable model output")
                continue
            part = out.get("rows") or []
            if headers is None and part:
                title, headers = _s(out.get("title")), out.get("headers") or []
            any_rows = any_rows or bool(part)
            rows = _join_rows(rows, part)
            if _s(out.get("notes")):
                notes.append(_s(out.get("notes")))
        box = [round(v, 2) for v in r["bbox"]]
        if not any_rows and not problems:
            status.append({"title": r["title"], "bbox": box, "status": "not_a_table", "message": "no rows found (a watermark or title block, not a table)"})
            continue
        if not any_rows:
            status.append({"title": r["title"], "bbox": box, "status": "failed", "message": "; ".join(problems)})
            continue
        tables.append({
            "title": title or r["title"], "headers": headers or [], "rows": rows, "notes": " ".join(notes) or None,
            "bbox": box, "parts": len(bands), "incomplete": bool(problems),
        })
        if problems:
            status.append({"title": r["title"], "bbox": box, "status": "failed", "message": "read only in part: " + "; ".join(problems)})
        else:
            status.append({"title": r["title"], "bbox": box, "status": "read", "message": None})
    return tables, status


def read_line_labels(page, client, symbols, tile_lines, table_boxes, workers=4):
    """Discover label candidates from geometry and from the tile read, then read them up close.

    Geometry discovery does not depend on the model, so a label the tile read missed can still
    be found. Candidates from both sources that land on the same text are read once.
    """
    cfg = CROP_CONFIG["line_detail"]
    geo = [c for c in discover_text(page, symbols) if not any(_inside(_center(c["bbox"]), t, 4) for t in table_boxes)]
    cands = [{"bbox": g["bbox"], "orientation": g["orientation"], "tile_number": None, "sources": ["geometry"], "exact": True} for g in geo]
    for tl in tile_lines:
        hit = next((c for c in cands if _inside(_center(tl["bbox"]), c["bbox"], 10)), None)
        if hit:
            hit["tile_number"] = hit["tile_number"] or tl["number"]
            if "tile" not in hit["sources"]:
                hit["sources"].append("tile")
        elif not any(_inside(_center(tl["bbox"]), t, 4) for t in table_boxes):
            cands.append({"bbox": tl["bbox"], "orientation": "V" if tl["rotation"] in (90, 270) else "H", "tile_number": tl["number"],
                          "sources": ["tile"], "exact": False, "hint_rotation": tl["rotation"]})
    stats = {"geometry_candidates": len(geo), "tile_candidates": len(tile_lines), "merged_candidates": len(cands),
             "read": 0, "failed": 0, "skipped_over_cap": 0}
    if len(cands) > cfg["max_candidates"]:
        stats["skipped_over_cap"] = len(cands) - cfg["max_candidates"]
        cands = cands[: cfg["max_candidates"]]

    for i, c in enumerate(cands):
        c["cid"] = f"c{i:03d}"
        c["rotation"] = 0 if c["orientation"] == "H" else (c.get("hint_rotation") or 90)

    def read_batch(batch: list[dict]):
        try:  # rendering and the request are one operation: a failure here must not stop other batches
            crops = []
            for c in batch:
                pad = 8 if c["exact"] else cfg["padding_pt"]
                rot = c["rotation"] if cfg["orientation_correction"] else 0
                crops.append((c["cid"], render_crop(page, c["bbox"], pad=pad, dpi=cfg["dpi"], max_px=cfg["max_dimension_px"], rotate=rot)))
            out = client.read_labels(crops)
        except Exception as e:
            return batch, None, str(e)[:120]
        if not out or out.get("parse_error"):
            return batch, None, "unparseable output"
        return batch, {str(x.get("id")): x for x in out.get("labels") or []}, None

    def run(pending: list[dict]):
        size = cfg["batch_size"]
        batches = [pending[i:i + size] for i in range(0, len(pending), size)]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(read_batch, batches))

    labels: dict[str, dict] = {}
    failed_ids: set[str] = set()
    errors: list[str] = []

    def absorb(results):
        for batch, got, err in results:
            if err:
                errors.append(f"line labels: {err}")
                failed_ids.update(c["cid"] for c in batch)
                continue
            for c in batch:
                failed_ids.discard(c["cid"])
                labels[c["cid"]] = got.get(c["cid"]) or {}

    absorb(run(cands))
    # Vertical text can be rotated either way: if the first guess is unreadable, try the other direction.
    again = [c for c in cands if c["cid"] in labels and c["orientation"] == "V" and not labels[c["cid"]].get("text")]
    for c in again:
        c["rotation"] = 270 if c["rotation"] == 90 else 90
    if again:
        absorb(run(again))

    merged: dict[str, dict] = {}
    for c in cands:
        if c["cid"] in failed_ids:
            stats["failed"] += 1
            if c["tile_number"]:  # keep what the tile read saw, but it has no close-up confirmation
                merged.setdefault(norm(c["tile_number"]), _line_rec(c, None))
            continue
        lab = labels.get(c["cid"], {})
        stats["read"] += 1
        number = _s(lab.get("number"))
        if not (lab.get("is_line_number") and number) and not (number and LINE_RE.search(number)):
            continue
        rec = _line_rec(c, lab)
        key = norm(number)
        if key in merged:
            merged[key]["seen"] += 1
            for s in c["sources"]:
                if s not in merged[key]["discovered_by"]:
                    merged[key]["discovered_by"].append(s)
        else:
            merged[key] = rec
    return list(merged.values()), stats, errors


def _line_rec(c: dict, lab: dict | None) -> dict:
    lab = lab or {}
    number = _s(lab.get("number")) or c["tile_number"]
    return {
        "number": number,
        "size": _s(lab.get("size")),
        "service": _s(lab.get("service")),
        "spec": _s(lab.get("spec")),
        "bbox": c["bbox"],
        "seen": 1,
        "tile_number": c["tile_number"],
        "detail_read": bool(lab.get("number")),
        "discovered_by": list(c["sources"]),
        "provenance": {"method": "detail", "crop_bbox": c["bbox"], "rotation": c["rotation"], "box_source": "geometry" if c["exact"] else "tile"},
    }


def text_layer_words(page: fitz.Page) -> list[str]:
    return sorted({w[4].strip().upper() for w in page.get_text("words") if w[4].strip()})
