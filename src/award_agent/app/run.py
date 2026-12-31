"""Runs the app locally: the backend on 127.0.0.1 in this process, and the
Streamlit front end as a child process that talks only to it.

    uv run python scripts/run_app.py --demo

Demo mode only for now: the backend has no ledger, so live checks are refused
(503) and no key is read. Streamlit runs headless (no first-run prompt), on
127.0.0.1, with its usage statistics off, and without the backend's secrets
in its environment."""

import argparse
import os
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from collections.abc import Mapping
from pathlib import Path

import uvicorn

from award_agent.agent.explain import Explainer
from award_agent.app import api
from award_agent.app.demo import Demo
from award_agent.app.inprocess import app_rate_book
from award_agent.rules.holidays import load_public_holidays

REPO = Path(__file__).resolve().parents[3]
PROCESSED = REPO / "data" / "processed"
UI = Path(__file__).with_name("ui.py")
STREAMLIT_CWD = REPO  # Streamlit reads .streamlit/config.toml (the theme) from here
SECRETS = ("ANTHROPIC_API_KEY", "APP_ACCESS_CODE", "FWC_API_KEY")


def _no_live_models():
    raise RuntimeError("the local demo has no live models")


def demo_backend():
    rate_book = app_rate_book()  # data/mapd_api/ (decision 48), as on Cloud
    calendar = load_public_holidays(
        PROCESSED / "victorian_public_holidays_2019_2028.ics"
    )
    return api.create_app(
        extraction_models=_no_live_models,
        explainer=lambda: Explainer(None),
        rate_book=rate_book,
        calendar=calendar,
        demo=Demo(rate_book=rate_book),
    )


def streamlit_args(*, ui_port: int, backend_url: str) -> list[str]:
    return [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(UI),
        "--server.address",
        "127.0.0.1",
        "--server.port",
        str(ui_port),
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
        "--server.fileWatcherType",
        "none",
    ]


def streamlit_env(environ: Mapping[str, str], backend_url: str) -> dict[str, str]:
    """The front end's environment: no key or code, and the backend's URL."""
    env = {k: v for k, v in environ.items() if k not in SECRETS}
    env["AWARD_BACKEND_URL"] = backend_url
    return env


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--demo",
        action="store_true",
        required=True,
        help="demo mode (the only mode for now)",
    )
    parser.add_argument("--port", type=int, default=8000, help="the backend's port")
    parser.add_argument(
        "--ui-port", type=int, default=8501, help="the front end's port"
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="don't open a browser tab"
    )
    args = parser.parse_args(argv)

    config = uvicorn.Config(
        demo_backend(),
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            print("The backend didn't start (is the port in use?).", file=sys.stderr)
            return 1
        time.sleep(0.05)

    backend_url = f"http://127.0.0.1:{args.port}"
    ui_url = f"http://127.0.0.1:{args.ui_port}"
    print(f"Demo running at {ui_url} (backend on {backend_url}). Press Ctrl+C to stop.")
    ui = subprocess.Popen(
        streamlit_args(ui_port=args.ui_port, backend_url=backend_url),
        env=streamlit_env(os.environ, backend_url),
        cwd=STREAMLIT_CWD,
    )
    if not args.no_browser:
        threading.Timer(2.0, webbrowser.open, args=(ui_url,)).start()
    # A stop signal ends this process through the finally below, so the
    # front end never outlives it.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        return ui.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        if ui.poll() is None:
            ui.terminate()
            ui.wait(timeout=10)
        server.should_exit = True
        thread.join(timeout=5)
