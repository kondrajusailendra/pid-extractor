"""Crop and rendering settings. Starting values: tune them against a hand-checked answer key."""
import os

from dotenv import load_dotenv

load_dotenv()

# The Anthropic API shrinks images longer than about 1568 px, so sheet tiles are cut smaller there
# instead of being rendered larger than the model can see.
ANTHROPIC = bool(os.getenv("ANTHROPIC_API_KEY"))

CROP_CONFIG = {
    "symbol_close": {"dpi": 300, "padding_pt": 10},
    "symbol_context": {"dpi": 200, "padding_pt": 80},
    "second_reading": {"close_dpi": 450, "close_padding_pt": 8, "context_dpi": 250, "context_padding_pt": 90},
    "sheet_tiles": (
        {"size_pt": 450, "dpi": 250, "overlap_ratio": 0.28, "max_dimension_px": 1568}
        if ANTHROPIC
        else {"size_pt": 680, "dpi": 250, "overlap_ratio": 0.28, "max_dimension_px": 2400}
    ),
    "line_detail": {
        "dpi": 400,
        "padding_pt": 30,
        "max_dimension_px": 3000,
        "orientation_correction": True,
        # Text strings found in the drawing geometry are read in small batches of crops, one call per batch.
        "batch_size": 4,
        # Caps the strings read per sheet, so a dense drawing cannot run away with the budget.
        "max_candidates": int(os.getenv("MAX_LINE_CANDIDATES", "160")),
    },
    "text_discovery": {"min_width_pt": 40, "max_width_pt": 230, "max_height_pt": 16, "min_aspect": 2.0, "min_subpaths": 8},
    "tables": {"dpi": 350, "padding_pt": 12, "max_dimension_px": 1568 if ANTHROPIC else 3000},
    "evidence_thumbnail": {"dpi": 220},
}

# Hard stop on model requests per processing run (all passes together).
MAX_MODEL_CALLS = int(os.getenv("MAX_MODEL_CALLS", "600"))

# Estimated price per million tokens, used only for the spend meter and the spend limit.
# Set the real figures for your model in .env; the defaults are an assumption.
PRICE_INPUT_PER_MTOK = float(os.getenv("PRICE_INPUT_PER_MTOK", "3"))
PRICE_OUTPUT_PER_MTOK = float(os.getenv("PRICE_OUTPUT_PER_MTOK", "15"))
