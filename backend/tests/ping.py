"""One tiny request to confirm the configured model endpoint is reachable (costs a fraction of a cent)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import llm, spend

c = llm.VisionClient()
try:
    c.ping()
    print(f"OK: {llm.PROVIDER} / {llm.MODEL} reachable. Tokens used: {c.input_tokens} in, {c.output_tokens} out.")
except Exception as e:
    print("FAILED:", type(e).__name__, "-", llm.explain_error(e))
print("Spend so far (estimate):", spend.totals()["estimated_usd"], "USD of", spend.MAX_SPEND_USD)
