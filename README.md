# P&ID Extractor

Turns a P&ID (piping and instrumentation diagram) PDF into engineering lists an engineer can check against the
drawing: **instruments** (the main deliverable), plus valves, lines and equipment. Every row records where on the
drawing it came from, can be reviewed, corrected or rejected in the browser, and everything exports to Excel.

## Run it

```
python run.py
```

Needs Python 3.10+ and Node.js 18+. The first run creates a virtual environment, installs the packages, creates
`backend/.env` and starts the API (port 8000) and the web app (port 5173), then opens the browser. Later runs skip
anything already installed. Stop with Ctrl+C.

**Add your key** in `backend/.env` (copied from `backend/.env.example`). The key never goes in the repository.

```
ANTHROPIC_BASE_URL=<gateway address>
ANTHROPIC_API_KEY=<your key>
ANTHROPIC_MODEL=claude-sonnet-5-5
```

Azure OpenAI or any OpenAI-compatible endpoint also work (see the example file). To check the key and gateway first:
`python backend/tests/check_gateway.py` (from the repository folder, using `backend/.venv`).

## Using it

1. **Upload** a PDF, or a ZIP of PDFs, and press **Process**. Multi-page PDFs become one drawing per page.
2. **Review** on the results page. The drawing stays pinned at the top with the tabs, filters and column names;
   rows scroll underneath. Click a row (or a box on the drawing) to see the cropped evidence, how it was located, and
   what the checks found. **Accept**, **Edit** or **Reject** each row, or **Add a missing** row and click the drawing to
   place it. Your original-vs-corrected values and timestamps are kept.
3. **Export Excel**: one sheet each for instruments, valves, lines and equipment, plus tables, checks and conventions.
   Every row has its status, issues, page and box on the page.

Other tabs: **Checks** (cross-checks such as equipment table vs drawing), **Drawing conventions** (the legend, see below)
and **Ask** (questions answered only from the extracted data, with links back to the rows it used).

## How it works

```
PDF -> triage (vector / vector without text / scanned) -> symbol candidates
    -> readers: close crop of each symbol, overlapping sheet tiles, line labels, whole tables
    -> fusion of the two instrument readings -> validation and checks -> review in the browser -> Excel
```

- **Where things are** comes from the drawing's own geometry (vector paths, or image outlines on a scan), so every
  instrument has an exact box. **What things say** is read by the model from crops of that location.
- **Two independent crops** of each instrument (a close crop and a sheet tile) are compared. Agreement raises trust,
  disagreement is flagged. Agreement is consistency between two readings, not proof.
- **Conventions are read per drawing.** If a legend exists it is found and read first, shown for approval, and only
  relevant definitions reach the reader. With no legend, provisional entries are built from repeated symbols and
  labelled as inferred or generic. Nothing is carried over from another drawing.
- **Failures are visible.** Each tile, symbol, table and label batch is tracked. A run with failed parts shows
  "Extraction incomplete" with a **Retry** button, and a failed run never overwrites earlier results.
- **Cost controls.** Answers are cached on disk, requests are capped per run, and a spend limit
  (`MAX_SPEND_USD`, default 15) stops calls before the budget is used up. The spend figure is an estimate from token
  counts at the prices in `.env`, not provider billing.

## Which output not to trust

- The model's confidence figure is its own estimate and is **not calibrated**. Status uses format checks, duplicates,
  agreement between readings and the PDF text layer as well.
- Characters that look alike (0 and O, 1 and I, 5 and S, 8 and B) in tags and line numbers.
- Positions of lines, valves and equipment: they come from the model's estimate inside a tile, so boxes are approximate.
- "Possible line association" is **proximity only**. It is not a confirmed connection.
- Tables that are very large or cut across tiles; check the Tables sheet and the "not read" notes.
- Completed processing does not mean everything was found. Use **Add a missing row** and check the drawing.

## Limits

No pipe connectivity (branches, flow direction), no cross-page linking, scanned symbol detection finds only part of the
symbols on its own (the sheet-tile read and a close re-read cover the rest), and accuracy has not been measured against
an independent answer key. `backend/tests/evaluate.py` scores results against one (recall, precision, exact matches,
box overlap, table cells); `backend/eval/answer_key.template.json` shows the format.

## Tests

The tests use a stand-in for the model, so they cost nothing. From `backend`, with the virtual environment active:

```
python tests/regression_snapshot.py compare
python tests/fixes_test.py
python tests/fusion_test.py
python tests/legend_test.py
python tests/raster_and_review_test.py
python tests/pages_test.py
python tests/budget_and_profiles_test.py
python tests/offline_test.py
```

## Layout

```
run.py                 one-command start
backend/app            FastAPI service: ingest, raster, extras, fusion, validate, checks, legend, export, llm, spend
backend/tests          tests and the model stand-in
frontend/src           React app (plain JavaScript, Tailwind)
```

Configuration lives in `backend/app/config.py` (crop sizes and resolution, caps) and `backend/.env` (provider, key, limits).
