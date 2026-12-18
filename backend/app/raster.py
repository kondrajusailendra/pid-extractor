"""Symbol candidate detection for scanned (image-only) pages.

The same idea as the vector detector: find closed outlines of roughly square extent, classify them by how
much of their bounding box they fill (circle ~0.785, diamond ~0.5, square ~1.0), learn the dominant size
class from the sheet, and merge nested shapes. Here the outlines come from the rendered image.
Measured on a scanned copy of the sample sheet, about 90% of plain circles and about 40% of the composite
and diamond symbols are found: symbols that touch a pipe or a signal line merge with it and are missed.
(Removing long lines first, and rejecting mostly-solid blobs, were tried and did not help.) The sheet-tile
read is therefore a second source, and its extra instruments are re-read up close by the pipeline.
"""
from collections import Counter

import cv2
import fitz
import numpy as np

from .ingest import _classify_shape, _merge_nested, select_size_groups

RENDER_DPI = 200
MIN_SIZE, MAX_SIZE = 12.0, 120.0


def detect_symbols_raster(page: fitz.Page, dpi: int = RENDER_DPI) -> list[dict]:
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    _, bw = cv2.threshold(img, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    contours, _ = cv2.findContours(bw, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    scale = 72.0 / dpi
    ox, oy = page.rect.x0, page.rect.y0

    raw = []
    for cnt in contours:
        x, y, w, h = cv2.boundingRect(cnt)
        wp, hp = w * scale, h * scale
        if not (MIN_SIZE <= wp <= MAX_SIZE and MIN_SIZE <= hp <= MAX_SIZE) or abs(wp - hp) > 0.12 * max(wp, hp):
            continue
        kind = _classify_shape(cv2.contourArea(cnt) / (w * h))
        if kind is None:
            continue
        raw.append({"kind": kind, "bbox": [ox + x * scale, oy + y * scale, ox + (x + w) * scale, oy + (y + h) * scale], "size": (wp + hp) / 2})
    if not raw:
        return []

    out = _merge_nested(select_size_groups(raw))
    out.sort(key=lambda s: (round(s["bbox"][1] / 20), s["bbox"][0]))
    for i, s in enumerate(out, 1):
        s["id"] = f"S{i:03d}"
        s["bbox"] = [round(v, 2) for v in s["bbox"]]
        s["size"] = round(s["size"], 1)
        s["source"] = "raster"
    return out
