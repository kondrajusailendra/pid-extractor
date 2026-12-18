"""Deterministic stand-in for the model client, shared by the regression and legend tests."""
import hashlib
import threading

from app import llm


def _h(*parts: bytes) -> int:
    return int(hashlib.sha256(b"".join(parts)).hexdigest()[:8], 16)


class DeterministicClient(llm.VisionClient):
    """Answers depend only on the input bytes, so results do not vary with thread timing."""

    def __init__(self):
        self.calls = self.cache_hits = self.input_tokens = self.output_tokens = 0
        self.consecutive_failures = 0
        self._lock = threading.Lock()

    def ping(self):
        pass

    def read_symbol(self, tight, ctx, hint="", conventions=""):
        n = _h(tight)
        if n % 10 == 0:
            return {"is_instrument": False, "tag": None, "confidence": 0.9}
        return {"is_instrument": True, "shape": "circle", "tag": f"PIT-{30000 + n % 500}", "function_letters": "PIT",
                "loop_number": str(30000 + n % 500), "confidence": 0.95 if n % 5 else 0.5, "notes": ""}

    def locate_legends(self, png):
        return {"regions": []}

    def extract_legend(self, png, text_hint=""):
        return {"entries": []}

    def verify_symbol(self, tight, ctx):
        return {"tag": "PIT-30101"}

    def extract_tile(self, png):
        k = _h(png) % 7
        return {
            "instruments": [{"tag": f"PIT-{30100 + k}", "function_letters": "PIT", "loop_number": str(30100 + k), "shape": "circle", "confidence": 0.9, "bbox": [0.1, 0.1, 0.14, 0.16]}],
            "lines": [{"number": '28"-PT-20-30101-BC01', "size": '28"', "service": "PT", "spec": "BC01", "bbox": [0.4, 0.5, 0.6, 0.53]}],
            "valves": [{"tag": "PSV-30101", "type": "relief", "bbox": [0.4, 0.4, 0.45, 0.45]}, {"tag": "SDV-30101", "type": "shutdown", "fail_position": "FC", "bbox": [0.2, 0.2, 0.24, 0.24]}],
            "equipment": [{"tag": "20VA301", "description": "HP separator", "bbox": [0.3, 0.3, 0.5, 0.45]}],
            "tables": [{"title": "Equipment list", "bbox": [0.05, 0.05, 0.3, 0.2]}],
        }

    def extract_table(self, png, headers=None):
        return {"title": "Equipment list", "headers": ["Tag", "Description"], "rows": [["20VA301", "HP separator"], ["20VA999", "Other"]]}

    def read_labels(self, crops):
        labels = []
        for cid, png in crops:
            if _h(png) % 3 == 0:
                labels.append({"id": cid, "text": "L", "is_line_number": True, "number": f'{10 + _h(png) % 20}"-PT-20-{30100 + _h(png) % 9}-BC01', "size": "10\"", "service": "PT", "spec": "BC01"})
            else:
                labels.append({"id": cid, "text": "NOTE", "is_line_number": False, "number": None})
        return {"labels": labels}

    def ask(self, q, data):
        return "stub answer"
