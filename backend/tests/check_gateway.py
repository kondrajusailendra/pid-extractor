import os
import time
from pathlib import Path

from dotenv import load_dotenv
from anthropic import Anthropic

# Load backend/.env
import os
from pathlib import Path
from dotenv import load_dotenv

# test_gpt.py is inside backend/tests
TEST_DIR = Path(__file__).resolve().parent
BACKEND_DIR = TEST_DIR.parent
PROJECT_DIR = BACKEND_DIR.parent

# Search possible .env locations
ENV_LOCATIONS = [
    BACKEND_DIR / ".env",
    PROJECT_DIR / ".env",
    TEST_DIR / ".env",
]

env_file = next(
    (path for path in ENV_LOCATIONS if path.is_file()),
    None
)

if env_file is None:
    raise FileNotFoundError("Could not find .env file")

load_dotenv(env_file, override=True)

print("Loaded environment:", env_file)

API_KEY = (
    os.getenv("ANTHROPIC_API_KEY")
    or os.getenv("ANTHROPIC_AUTH_TOKEN")
)

BASE_URL = os.getenv("ANTHROPIC_BASE_URL")

if not API_KEY or not BASE_URL:
    raise ValueError(
        "Set ANTHROPIC_BASE_URL and ANTHROPIC_API_KEY in backend/.env"
    )

print("API key loaded:", bool(API_KEY))
print("Endpoint:", BASE_URL)

# Initialize client
client = Anthropic(
    api_key=API_KEY,
    base_url=BASE_URL,
    timeout=60,
    max_retries=1
)

MODELS = [
    "claude-sonnet-5-5",
    "claude-opus-5-5",
    "claude-haiku-5-5",
]

PROMPT = """
You are an AI assistant specializing in engineering drawings.

I am testing your model connectivity.

Please respond with:
1. Model name you are running.
2. Whether you support image understanding.
3. Whether you can analyze P&ID engineering drawings.

Keep your response brief.
"""


def test_model(model):

    print("\n" + "=" * 60)
    print(f"Testing: {model}")
    print("=" * 60)

    start = time.perf_counter()

    try:
        response = client.messages.create(
            model=model,
            max_tokens=120,
            messages=[
                {
                    "role": "user",
                    "content": PROMPT
                }
            ]
        )

        elapsed = time.perf_counter() - start

        answer = "\n".join(
            block.text
            for block in response.content
            if block.type == "text"
        )

        print("STATUS       : SUCCESS")
        print("MODEL        :", response.model)
        print("LATENCY      :", round(elapsed, 2), "seconds")
        print("INPUT TOKENS :", response.usage.input_tokens)
        print("OUTPUT TOKENS:", response.usage.output_tokens)
        print("\nRESPONSE:")
        print(answer)

        return {
            "model": model,
            "status": "SUCCESS",
            "latency": round(elapsed, 2)
        }

    except Exception as error:

        elapsed = time.perf_counter() - start

        print("STATUS  : FAILED")
        print("LATENCY :", round(elapsed, 2), "seconds")
        print("ERROR   :", type(error).__name__, str(error))

        return {
            "model": model,
            "status": "FAILED",
            "latency": round(elapsed, 2)
        }


if __name__ == "__main__":

    print("MODEL CONNECTIVITY CHECK")
    print("Endpoint:", BASE_URL)

    results = []

    for model in MODELS:
        results.append(test_model(model))

    print("\n\nFINAL SUMMARY")
    print("-" * 60)

    for result in results:
        print(
            f"{result['model']:25} "
            f"{result['status']:10} "
            f"{result['latency']} seconds"
        )