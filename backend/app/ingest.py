"""PDF triage and vector symbol detection."""
from collections import Counter

import fitz  # PyMuPDF


def analyze_page(page: fitz.Page) -> dict:
    """Describe what a page contains so the pipeline can pick an extraction path."""
    words = len(page.get_text("words"))
    drawings = len(page.get_drawings())
    images = len(page.get_images())
    has_text = words >= 30
    has_vector = drawings >= 50
    has_image = images > 0

    if has_text and has_vector:
        kind = "text_vector"
    elif has_vector:
        kind = "vector_no_text"
    elif has_image:
        kind = "raster"
    else:
        kind = "unknown"
    return {
        "kind": kind,
        "words": words,
        "drawings": drawings,
        "images": images,
        "width": round(page.rect.width, 1),
        "height": round(page.rect.height, 1),
    }


def _points(d: dict) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for it in d["items"]:
        op = it[0]
        if op == "l":
            pts += [(it[1].x, it[1].y), (it[2].x, it[2].y)]
        elif op == "c":
            pts += [(it[1].x, it[1].y), (it[4].x, it[4].y)]
        elif op == "re":
            r = it[1]
            pts += [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)]
        elif op == "qu":
            q = it[1]
            pts += [(q.ul.x, q.ul.y), (q.ur.x, q.ur.y), (q.lr.x, q.lr.y), (q.ll.x, q.ll.y)]
    return pts


def _poly_area(pts: list[tuple[float, float]]) -> float:
    # Drop consecutive duplicates, then shoelace.
    clean = [p for i, p in enumerate(pts) if i == 0 or p != pts[i - 1]]
    if len(clean) < 3:
        return 0.0
    s = 0.0
    for i, (x1, y1) in enumerate(clean):
        x2, y2 = clean[(i + 1) % len(clean)]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2


def _classify_shape(fill_ratio: float) -> str | None:
    # polygon area / bounding-box area: circle ~0.785, diamond ~0.5, square ~1.0
    if 0.68 <= fill_ratio <= 0.86:
        return "circle"
    if 0.40 <= fill_ratio <= 0.60:
        return "diamond"
    if fill_ratio >= 0.90:
        return "square"
    return None


def _iou(a: list[float], b: list[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union else 0.0


def _merge_nested(shapes: list[dict]) -> list[dict]:
    """Merge shapes that occupy the same box (e.g. a circle drawn inside a square).

    Such composites are one symbol, and the combination itself carries meaning,
    so the merged symbol keeps every shape type, outermost first.
    """
    order = {"square": 0, "circle": 1, "diamond": 2}
    groups: list[dict] = []
    for s in sorted(shapes, key=lambda s: (order[s["kind"]], s["bbox"][1], s["bbox"][0])):
        for g in groups:
            if _iou(g["bbox"], s["bbox"]) > 0.8:
                if s["kind"] not in g["parts"]:
                    g["parts"].append(s["kind"])
                break
        else:
            groups.append({**s, "parts": [s["kind"]]})
    for g in groups:
        g["kind"] = "+".join(g.pop("parts"))
    return groups


RARE_GROUP_MAX = 3  # a size group this small is "rare": kept when it fits the range of the dominant sizes


def select_size_groups(raw: list[dict]) -> list[dict]:
    """Choose which recognised outlines stay as symbol candidates, using the sizes found on the sheet.

    Sizes that occur often enough (at least 3 and 15% of the commonest size) define the dominant classes.
    A sheet too small to have such a class (one or two symbols) keeps every recognised outline.
    On larger sheets, a rare size (up to 3 outlines) is also kept when it lies within the range spanned by the
    dominant sizes, so a lone differently-sized instrument is not lost. Frequent-but-small groups, such as the
    many small circles of a fitting, stay excluded.
    """
    counts = Counter(round(s["size"]) for s in raw)
    top = max(counts.values())
    keep = [sz for sz, c in counts.items() if c >= max(3, 0.15 * top)]
    if not keep:
        return list(raw)
    lo, hi = 0.5 * min(keep), 1.6 * max(keep)
    rare = {sz for sz, c in counts.items() if c <= RARE_GROUP_MAX}

    def kept(s: dict) -> bool:
        if any(abs(s["size"] - k) <= 0.12 * k for k in keep):
            return True
        return round(s["size"]) in rare and lo <= s["size"] <= hi

    return [s for s in raw if kept(s)]


def detect_symbols(page: fitz.Page, min_size: float = 12, max_size: float = 120) -> list[dict]:
    """Find instrument-bubble candidates from vector geometry.

    The dominant size class is learned from the sheet itself, not hard-coded.
    """
    raw = []
    for d in page.get_drawings():
        r = d["rect"]
        w, h = r.width, r.height
        if not (min_size <= w <= max_size and min_size <= h <= max_size):
            continue
        if abs(w - h) > 0.12 * max(w, h):
            continue
        pts = _points(d)
        if len(pts) < 4:
            continue
        ratio = _poly_area(pts) / (w * h)
        kind = _classify_shape(ratio)
        if kind is None:
            continue
        raw.append({"kind": kind, "bbox": [r.x0, r.y0, r.x1, r.y1], "size": (w + h) / 2})
    if not raw:
        return []

    out = _merge_nested(select_size_groups(raw))

    out.sort(key=lambda s: (round(s["bbox"][1] / 20), s["bbox"][0]))
    for i, s in enumerate(out, 1):
        s["id"] = f"S{i:03d}"
        s["bbox"] = [round(v, 2) for v in s["bbox"]]
        s["size"] = round(s["size"], 1)
    return out


def render_crop(
    page: fitz.Page,
    bbox: list[float],
    pad: float = 0,
    dpi: int = 300,
    max_px: int | None = None,
    rotate: int = 0,
) -> bytes:
    """Render a region. `max_px` lowers the dpi so the longest side never exceeds it.

    `rotate` turns the image counter-clockwise by 0, 90, 180 or 270 degrees, which
    puts vertical text upright when the text itself is rotated that way on the sheet.
    """
    x0, y0, x1, y1 = bbox
    clip = fitz.Rect(x0 - pad, y0 - pad, x1 + pad, y1 + pad) & page.rect
    if max_px:
        longest = max(clip.width, clip.height, 1.0)
        dpi = min(dpi, int(max_px / longest * 72))
    zoom = max(dpi, 30) / 72
    matrix = fitz.Matrix(zoom, zoom).prerotate(rotate % 360 if rotate in (90, 180, 270) else 0)
    return page.get_pixmap(matrix=matrix, clip=clip).tobytes("png")
