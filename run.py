#!/usr/bin/env python3
"""Start the P&ID extractor with one command:  python run.py

First run: creates a virtual environment, installs the Python and Node dependencies, creates backend/.env
from the example, then starts the API (port 8000) and the web app (port 5173) and opens the browser.
Later runs skip anything already installed.

    python run.py --setup-only   install everything but do not start the servers
    python run.py --no-browser   do not open a browser tab
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND, FRONTEND = ROOT / "backend", ROOT / "frontend"
VENV = BACKEND / ".venv"
API_PORT, WEB_PORT = 8000, 5173


def say(msg: str) -> None:
    print(f"[run] {msg}", flush=True)


def fail(msg: str) -> None:
    print(f"\n[run] {msg}\n", file=sys.stderr)
    sys.exit(1)


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_prerequisites() -> str:
    if sys.version_info < (3, 10):
        fail(f"Python 3.10 or newer is required (this is {sys.version.split()[0]}).")
    npm = shutil.which("npm")
    if not npm:
        fail("Node.js 18 or newer is required for the web app (npm was not found). Install it from https://nodejs.org")
    return npm


def setup_backend() -> None:
    if not venv_python().exists():
        say("creating the Python environment (backend/.venv)")
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
    stamp = VENV / ".requirements.sha256"
    wanted = digest(BACKEND / "requirements.txt")
    if not stamp.exists() or stamp.read_text().strip() != wanted:
        say("installing Python packages (this takes a minute the first time)")
        subprocess.run([str(venv_python()), "-m", "pip", "install", "--quiet", "--upgrade", "pip"], check=True)
        subprocess.run([str(venv_python()), "-m", "pip", "install", "--quiet", "-r", str(BACKEND / "requirements.txt")], check=True)
        stamp.write_text(wanted)
    env_file = BACKEND / ".env"
    if not env_file.exists():
        shutil.copy(BACKEND / ".env.example", env_file)
        say("created backend/.env from the example")
    text = env_file.read_text(encoding="utf-8", errors="ignore")
    has_key = any(line.split("=", 1)[0].strip() in {"ANTHROPIC_API_KEY", "AZURE_OPENAI_API_KEY", "OPENAI_API_KEY"} and line.split("=", 1)[1].strip()
                  for line in text.splitlines() if "=" in line and not line.lstrip().startswith("#"))
    if not has_key:
        say("NOTE: no API key is set. Put the gateway address and key in backend/.env (see backend/.env.example).")
        say("      The app starts without it, but processing a drawing needs it.")


def setup_frontend(npm: str) -> None:
    stamp = FRONTEND / "node_modules" / ".install.sha256"
    lock = FRONTEND / "package-lock.json"
    wanted = digest(lock if lock.exists() else FRONTEND / "package.json")
    if not stamp.exists() or stamp.read_text().strip() != wanted:
        say("installing web app packages")
        subprocess.run([npm, "install", "--no-audit", "--no-fund"], cwd=FRONTEND, check=True)
        stamp.write_text(wanted)


def wait_for_api(proc: subprocess.Popen, timeout: float = 60) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            fail("The API stopped while starting. Check the messages above.")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{API_PORT}/api/health", timeout=2) as r:
                if json.load(r).get("ok"):
                    return
        except Exception:
            time.sleep(0.5)
    fail("The API did not start in time.")


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        proc.terminate()


def main() -> None:
    npm = check_prerequisites()
    setup_backend()
    setup_frontend(npm)
    if "--setup-only" in sys.argv:
        say("setup complete")
        return

    say(f"starting the API on http://127.0.0.1:{API_PORT}")
    api = subprocess.Popen([str(venv_python()), "-m", "uvicorn", "app.main:app", "--port", str(API_PORT)], cwd=BACKEND)
    try:
        wait_for_api(api)
        say(f"starting the web app on http://localhost:{WEB_PORT}")
        web = subprocess.Popen([npm, "run", "dev", "--", "--port", str(WEB_PORT), "--strictPort"], cwd=FRONTEND)
    except BaseException:
        stop(api)
        raise
    time.sleep(2)
    if "--no-browser" not in sys.argv:
        webbrowser.open(f"http://localhost:{WEB_PORT}")
    say("running. Press Ctrl+C to stop.")
    try:
        while api.poll() is None and web.poll() is None:
            time.sleep(1)
        say("a server stopped; shutting down")
    except KeyboardInterrupt:
        say("stopping")
    finally:
        stop(web)
        stop(api)


if __name__ == "__main__":
    main()
