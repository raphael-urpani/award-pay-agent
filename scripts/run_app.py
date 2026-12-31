"""Runs the app on this machine in demo mode (no key, no API calls).

uv run python scripts/run_app.py --demo
"""

from award_agent.app.run import main

if __name__ == "__main__":
    raise SystemExit(main())
