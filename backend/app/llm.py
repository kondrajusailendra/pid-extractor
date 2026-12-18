"""Model client: Anthropic Messages API, or any OpenAI-compatible endpoint (Azure deployment or a gateway)."""
import base64
import json
import os
import re
import threading
import time

import anthropic
import openai
from openai import AzureOpenAI, OpenAI

from . import cache, spend

AZURE_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT")
# On Azure the "model" is the deployment name.
ANTHROPIC_KEY = os.getenv("ANTHROPIC_API_KEY")
PROVIDER = "anthropic" if ANTHROPIC_KEY else ("azure" if AZURE_ENDPOINT else "openai")
if PROVIDER == "anthropic":
    MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
else:
    MODEL = os.getenv("AZURE_OPENAI_DEPLOYMENT") if AZURE_ENDPOINT else os.getenv("OPENAI_MODEL", "gpt-5.4")
PROMPT_VERSION = "v7"
REQUEST_TIMEOUT = float(os.getenv("MODEL_TIMEOUT_SECONDS", "90"))
RETRY_DELAYS = (2, 6)  # seconds before the 2nd and 3rd attempt of a transient failure
BREAKER_LIMIT = 6  # consecutive failed calls before the rest of the run is abandoned
TRANSIENT = (
    openai.APIConnectionError, openai.APITimeoutError, openai.RateLimitError, openai.InternalServerError,
    anthropic.APIConnectionError, anthropic.APITimeoutError, anthropic.RateLimitError, anthropic.InternalServerError,
)
_AUTH = (openai.AuthenticationError, openai.PermissionDeniedError, anthropic.AuthenticationError, anthropic.PermissionDeniedError)
_NOT_FOUND = (openai.NotFoundError, anthropic.NotFoundError)
_RATE = (openai.RateLimitError, anthropic.RateLimitError)
_TIMEOUT = (openai.APITimeoutError, anthropic.APITimeoutError)
_CONN = (openai.APIConnectionError, anthropic.APIConnectionError)


def explain_error(e: Exception) -> str:
    """A message a user can act on, without echoing anything sensitive."""
    if isinstance(e, BudgetExceeded):
        return str(e)
    if isinstance(e, _AUTH):
        return "The model endpoint rejected the credentials. Check the key and endpoint in backend/.env."
    if isinstance(e, _NOT_FOUND):
        return "The model endpoint did not recognise the model or deployment name. Check ANTHROPIC_MODEL (or the Azure deployment settings) in backend/.env."
    if isinstance(e, _RATE):
        return "The model endpoint is rate limiting requests. Wait a minute and try again."
    if isinstance(e, _TIMEOUT):
        return "The model endpoint timed out. Check your network or VPN and try again."
    if isinstance(e, _CONN):
        return "Could not connect to the model endpoint. Check your network or VPN and the endpoint address in backend/.env."
    return f"The model request failed: {str(e)[:150]}"


def _checked(raw, validate):
    """(parsed, None) when the reply is a usable JSON object, otherwise (None, reason)."""
    try:
        parsed = parse_json(raw)
    except (ValueError, TypeError):
        return None, "unparseable model output"
    if validate and not validate(parsed):
        return None, "malformed model output"
    return parsed, None


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _text(v) -> bool:
    return v is None or isinstance(v, (str, int, float))


def valid_symbol(o) -> bool:
    return (isinstance(o, dict) and o.get("is_instrument") in (True, False, None) and _text(o.get("tag"))
            and _text(o.get("function_letters")) and _text(o.get("loop_number")) and (o.get("confidence") is None or _num(o["confidence"])))


def valid_verify(o) -> bool:
    return isinstance(o, dict) and _text(o.get("tag"))


def _list_of(o, key, item=dict) -> bool:
    v = o.get(key)
    return v is None or (isinstance(v, list) and all(isinstance(x, item) for x in v))


def valid_tile(o) -> bool:
    return isinstance(o, dict) and all(_list_of(o, k) for k in ("instruments", "valves", "lines", "equipment", "tables"))


def valid_labels(o) -> bool:
    return isinstance(o, dict) and isinstance(o.get("labels"), list) and all(isinstance(x, dict) for x in o["labels"])


def valid_table(o) -> bool:
    return isinstance(o, dict) and _list_of(o, "rows", list) and (o.get("headers") is None or isinstance(o["headers"], list))


def valid_regions(o) -> bool:
    return isinstance(o, dict) and _list_of(o, "regions")


def valid_legend(o) -> bool:
    return isinstance(o, dict) and _list_of(o, "entries")


BudgetExceeded = spend.BudgetExceeded


def parse_json(text):
    """Parse a JSON object from model text, tolerating code fences and surrounding prose."""
    if not text:
        raise ValueError("empty")
    t = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", t, re.S)
    if fence:
        t = fence.group(1)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        start, end = t.find("{"), t.rfind("}")
        if start == -1 or end <= start:
            raise
        return json.loads(t[start:end + 1])

SYMBOL_PROMPT = """You are reading one symbol from a piping and instrumentation diagram (P&ID).
Image 1 is a tight crop of the symbol. Image 2 is a wider crop around it for context.

Return JSON only, with exactly these keys:
{
  "is_instrument": true/false,          // an instrument bubble, not a valve, pipe fitting or arrow
  "shape": "circle" | "square" | "diamond" | "other",
  "line_1": "text on the upper line inside the symbol, or null",
  "line_2": "text on the lower line inside the symbol, or null",
  "tag": "line_1 and line_2 joined as FUNCTION-NUMBER, or null if unreadable",
  "function_letters": "letters only, e.g. PIT, or null",
  "loop_number": "digits only, or null",
  "location_hint": "field | panel | dcs | logic | unknown",
  "confidence": 0.0-1.0,
  "notes": "anything ambiguous, e.g. a character that could be 0 or O"
}
Rules: never guess a character you cannot read; use null and lower the confidence.
Do not infer a tag from neighbouring symbols."""

VERIFY_PROMPT = """Independent second reading of one P&ID instrument symbol.
Image 1 is a high-resolution crop of the symbol, image 2 is wider context.
Read the characters from scratch, character by character. Pay particular attention to
0 versus O, 1 versus I, 5 versus S and 8 versus B. Do not assume a tag from neighbouring symbols.

Return JSON only: {"line_1": str|null, "line_2": str|null, "tag": str|null, "confidence": 0.0-1.0, "notes": str}"""

TILE_PROMPT = """This image is one rectangular tile cut from a large P&ID sheet. Neighbouring tiles overlap.
List what is clearly legible in THIS tile. Never guess characters you cannot read; omit the item instead.
Skip items that are cut by the tile edge.

Every box is [x0, y0, x1, y1] as fractions of this tile's width and height (0,0 = top-left, 1,1 = bottom-right),
drawn tightly around the symbol or label itself.

Return JSON only:
{
  "instruments": [{"tag": "e.g. PIT-30101", "function_letters": "letters or null", "loop_number": "digits or null", "shape": "circle|square|diamond|other", "confidence": 0.0-1.0, "bbox": [x0,y0,x1,y1]}],
  "valves": [{"tag": "valve tag or null", "type": "gate|globe|ball|check|control|shutdown|relief|butterfly|other", "fail_position": "FO|FC|FL or null", "bbox": [x0,y0,x1,y1]}],
  "lines": [{"number": "full line number exactly as written, e.g. 28\\"-PT-20-30101-BC01", "size": "nominal size or null", "service": "service/fluid code or null", "spec": "piping class or null", "rotation": 0 or 90 or 270, "bbox": [x0,y0,x1,y1]}],
  "equipment": [{"tag": "equipment tag", "description": "what it is or null", "bbox": [x0,y0,x1,y1]}],
  "tables": [{"title": "table title", "bbox": [x0,y0,x1,y1]}],
  "notes": "anything ambiguous"
}
For tables only report the title and the box around the whole table, even if it is cut by the tile edge. Do not list rows."""

LINE_PROMPT = """This image is a close crop around one piping line-number label from a P&ID.
Read the complete line identifier exactly as written, character by character. Never guess an unreadable character.
Other labels may be partly visible at the edges; read only the label in the centre.

Return JSON only:
{"number": "complete line identifier or null", "size": "nominal size or null", "service": "service/fluid code or null", "spec": "piping class or null", "confidence": 0.0-1.0, "notes": "anything ambiguous"}
For a line number like 28"-PT-20-30101-BC01 the size is 28", the service is PT and the spec is BC01."""

LABELS_PROMPT = """You are given %d small crops cut from a P&ID sheet. Each is preceded by a line "Crop <id>".
Each crop is centred on one text string. For every crop transcribe the string exactly, character by character.
Never guess an unreadable character. If the text is upside down, mirrored or unreadable, set "text" to null.

Return JSON only:
{"labels": [{"id": "<crop id>", "text": "string as written or null", "is_line_number": true/false, "number": "complete line identifier or null", "size": "nominal size or null", "service": "service/fluid code or null", "spec": "piping class or null", "confidence": 0.0-1.0}]}
A line number looks like 28"-PT-20-30101-BC01: size, service code, area or sequence, then piping class.
Notes, titles, equipment tags and table text are not line numbers: set is_line_number false and number null."""

TABLE_PROMPT = """This image is a crop of one table from a P&ID sheet (for example an equipment data table or a nozzle schedule).
Transcribe it exactly. Keep every cell value as written, including TBA, TBC, units and symbols.
Never fill in a missing value and never guess an unreadable character: use null for an unreadable cell.

Return JSON only:
{"title": "table title", "headers": ["column header", ...], "rows": [["cell", ...], ...], "notes": "anything ambiguous or cut off"}
Every row must have one entry per header."""

LEGEND_LOCATE_PROMPT = """This image is a whole P&ID page, shrunk to fit. Find any LEGEND areas: boxes or blocks that explain symbols,
line styles, abbreviations, tag conventions or drawing notes (often titled Legend, Symbols, Key, Abbreviations, General Notes).
Do not report process equipment, title blocks, revision tables, or equipment/nozzle data tables.
If the whole page is a legend or symbol sheet, report one region covering it.

Return JSON only:
{"regions": [{"title": "title as written or null", "bbox": [x0, y0, x1, y1], "confidence": 0.0-1.0}]}
bbox values are fractions of the page width and height (0,0 = top-left). Return an empty list if there is no legend."""

LEGEND_EXTRACT_PROMPT = """This image is a crop of a legend region from a P&ID. Extract every definition it contains.
Copy the legend's own wording exactly in "original_text". Never invent a definition, never fill in a meaning the legend does not give,
and never add generic engineering knowledge. If a symbol is drawn but not explained, set normalized_meaning to null.

Return JSON only:
{"entries": [{
  "category": "instrument_symbol" | "valve_symbol" | "line_style" | "equipment_symbol" | "abbreviation" | "tag_convention" | "note",
  "term": "abbreviation, tag pattern or symbol name as written, or null",
  "original_text": "the exact legend wording for this item",
  "normalized_meaning": "a short plain restatement of the original, or null",
  "symbol_description": "what the symbol or line looks like (shape, nested shapes, dash pattern), or null",
  "shape_hint": "circle | square | diamond | square+circle | square+diamond | other | null",  // nested: OUTER shape first, so square+diamond is a diamond drawn inside a square and square+circle is a circle inside a square
  "confidence": 0.0-1.0
}], "notes": "anything unclear or cut off"}%s"""

ASK_SYSTEM = """You answer questions about one P&ID using only the extracted data provided as JSON.
Rules:
- Cite the item ids (like S012, V003, L004, E002) or table ids (TBL1) that support each statement.
- Quote values exactly as they appear in the data. Never convert, estimate or infer a value that is not there.
- If the data does not contain the answer, say you could not identify it. If a value is present but its row is not human_reviewed, call it unverified.
- Do not add engineering knowledge that is not in the data."""


class VisionClient:
    def __init__(self) -> None:
        if PROVIDER == "anthropic":
            self.client = anthropic.Anthropic(
                api_key=ANTHROPIC_KEY,
                base_url=os.getenv("ANTHROPIC_BASE_URL") or None,
                max_retries=0,
                timeout=REQUEST_TIMEOUT,
            )
        elif PROVIDER == "azure":
            key = os.getenv("AZURE_OPENAI_API_KEY")
            if not key:
                raise RuntimeError("AZURE_OPENAI_API_KEY is not set. Copy .env.example to .env and fill it in.")
            self.client = AzureOpenAI(
                azure_endpoint=AZURE_ENDPOINT,
                api_key=key,
                api_version=os.getenv("AZURE_OPENAI_API_VERSION", "2025-04-01-preview"),
                max_retries=0,  # retries are handled in _chat so they can be counted and limited
                timeout=REQUEST_TIMEOUT,
            )
        else:
            key = os.getenv("OPENAI_API_KEY")
            if not key:
                raise RuntimeError("OPENAI_API_KEY is not set. Copy .env.example to .env and fill it in.")
            self.client = OpenAI(api_key=key, base_url=os.getenv("OPENAI_BASE_URL") or None, max_retries=0, timeout=REQUEST_TIMEOUT)
        self.calls = 0
        self.cache_hits = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.consecutive_failures = 0
        self._lock = threading.Lock()

    @staticmethod
    def _img(png: bytes) -> dict:
        b64 = base64.b64encode(png).decode()
        return {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}

    def _complete(self, content: list, max_tokens: int, json_mode: bool, system):
        """One request to the configured provider. Returns (text, input_tokens, output_tokens)."""
        if PROVIDER == "anthropic":
            blocks = []
            for b in content:
                if b["type"] == "image_url":
                    media, data = b["image_url"]["url"].split(";base64,", 1)
                    blocks.append({"type": "image", "source": {"type": "base64", "media_type": media.removeprefix("data:"), "data": data}})
                else:
                    blocks.append(b)
            kwargs = {"model": MODEL, "max_tokens": max_tokens, "messages": [{"role": "user", "content": blocks}]}
            if system:
                kwargs["system"] = system
            resp = self.client.messages.create(**kwargs)
            text = "".join(p.text for p in resp.content if getattr(p, "type", "") == "text")
            return text, resp.usage.input_tokens, resp.usage.output_tokens
        kwargs = {"model": MODEL, "max_completion_tokens": max_tokens}
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": content}]
        resp = self.client.chat.completions.create(messages=messages, **kwargs)
        u = resp.usage
        return resp.choices[0].message.content, (u.prompt_tokens if u else 0), (u.completion_tokens if u else 0)

    def _chat(self, content: list, max_tokens: int, json_mode: bool, system=None):
        if self.consecutive_failures >= BREAKER_LIMIT:
            raise RuntimeError("model endpoint unreachable: stopped after repeated failures")
        result = None
        started = time.monotonic()
        for attempt in range(len(RETRY_DELAYS) + 1):
            spend.reserve_request()  # one shared budget for the whole run; retries are requests too
            try:
                result = self._complete(content, max_tokens, json_mode, system)
                break
            except TRANSIENT:
                if attempt == len(RETRY_DELAYS):
                    self._failed()
                    raise
                time.sleep(RETRY_DELAYS[attempt])
            except Exception:
                self._failed()
                raise
            finally:
                spend.release_request()
        text, tin, tout = result
        spend.add(tin, tout)
        spend.log_call(MODEL, tin, tout, int((time.monotonic() - started) * 1000))
        with self._lock:
            self.calls += 1
            self.consecutive_failures = 0
            self.input_tokens += tin
            self.output_tokens += tout
        return text

    def _failed(self) -> None:
        with self._lock:
            self.consecutive_failures += 1

    def ping(self) -> None:
        """Cheap reachability check, run before a long job so a dead connection fails fast."""
        self._chat([{"type": "text", "text": "Reply with the word OK."}], 50, json_mode=False)

    def _json_call(self, text: str, images: list[bytes], max_tokens: int, validate=None) -> dict:
        key = cache.make_key(MODEL, PROMPT_VERSION, text, *images)
        hit = cache.get(key)
        if hit is not None:
            with self._lock:
                self.cache_hits += 1
            return hit
        content = [{"type": "text", "text": text}] + [self._img(i) for i in images]
        return self._ask_json(key, content, max_tokens, validate)

    def _ask_json(self, key: str, content: list, max_tokens: int, validate=None) -> dict:
        """Ask for a JSON object. Models without a forced JSON mode sometimes answer in prose, for example
        when a crop is not what the prompt describes, so an unusable reply gets one repair request that says
        what was wrong. If that fails too, the failure is returned (and never cached), with a snippet of the reply."""
        raw = self._chat(content, max_tokens, json_mode=True)
        parsed, why = _checked(raw, validate)
        if parsed is None:
            repair = content + [{"type": "text", "text": (
                f"Your previous reply could not be used ({why}); it began: {(raw or '')[:200]!r}. "
                "Reply again with ONLY the JSON object described above and no other text. "
                "If the image is not what the task describes, still return the JSON object, with is_instrument false "
                "or the empty equivalent of each list."
            )}]
            raw = self._chat(repair, max_tokens, json_mode=True)
            parsed, why = _checked(raw, validate)
        if parsed is None:
            return {"parse_error": True, "notes": f"{why}: {(raw or '')[:80]!r}"}
        cache.put(key, parsed)
        return parsed

    def read_symbol(self, tight_png: bytes, context_png: bytes, hint: str = "", conventions: str = "") -> dict:
        extra = (
            f"\nGeometry analysis found these nested shapes in the symbol, outermost first: {hint}. "
            "A square with a circle inside, or a square with a diamond inside, is ONE symbol: "
            "report it once and set location_hint accordingly (shared display/control vs logic)."
            if hint
            else ""
        )
        out = self._json_call(SYMBOL_PROMPT + extra + conventions, [tight_png, context_png], 600, valid_symbol)
        if out.get("parse_error"):
            # A failed operation, not an empty reading: it is retried and counted as failed in coverage.
            return {"is_instrument": None, "tag": None, "confidence": 0.0, "error": out["notes"]}
        return out

    def verify_symbol(self, tight_png: bytes, context_png: bytes) -> dict:
        return self._json_call(VERIFY_PROMPT, [tight_png, context_png], 500, valid_verify)

    def extract_tile(self, tile_png: bytes) -> dict:
        return self._json_call(TILE_PROMPT, [tile_png], 8000, valid_tile)

    def read_line(self, label_png: bytes) -> dict:
        return self._json_call(LINE_PROMPT, [label_png], 600)

    def read_labels(self, crops: list[tuple[str, bytes]]) -> dict:
        content_text = LABELS_PROMPT % len(crops)
        key = cache.make_key(MODEL, PROMPT_VERSION, content_text, *[c[0] for c in crops], *[c[1] for c in crops])
        hit = cache.get(key)
        if hit is not None:
            with self._lock:
                self.cache_hits += 1
            return hit
        content = [{"type": "text", "text": content_text}]
        for cid, png in crops:
            content += [{"type": "text", "text": f"Crop {cid}"}, self._img(png)]
        return self._ask_json(key, content, 300 * len(crops) + 400, valid_labels)

    def locate_legends(self, page_png: bytes) -> dict:
        return self._json_call(LEGEND_LOCATE_PROMPT, [page_png], 1000, valid_regions)

    def extract_legend(self, region_png: bytes, text_hint: str = "") -> dict:
        extra = f"\n\nThe PDF text layer for this region reads (use it to copy wording exactly):\n{text_hint[:3000]}" if text_hint else ""
        return self._json_call(LEGEND_EXTRACT_PROMPT % extra, [region_png], 6000, valid_legend)

    def extract_table(self, table_png: bytes, headers: list | None = None) -> dict:
        extra = (
            "\n\nThis crop is one part of a longer table and may not include the header row. The table's column headers are "
            f"{json.dumps(headers)}. Return rows with one entry per header, and return these headers unchanged."
            if headers else ""
        )
        return self._json_call(TABLE_PROMPT + extra, [table_png], 8000, valid_table)

    def ask(self, question: str, data_json: str) -> str:
        content = [{"type": "text", "text": f"Extracted data:\n{data_json}\n\nQuestion: {question}"}]
        return (self._chat(content, 1200, json_mode=False, system=ASK_SYSTEM) or "").strip()

    def usage(self) -> dict:
        return {
            "model": MODEL,
            "calls": self.calls,
            "cache_hits": self.cache_hits,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }
