"""Generate a synthetic case set: one JSON file per case, plus manifest.json.

    uv run python scripts/generate_synthetic.py --set dev
    uv run python scripts/generate_synthetic.py --set heldout --seed <your seed>

Design: docs/design/synthetic-data.md sections 6 and 7.
"""

from award_agent.synthetic.generate import main

if __name__ == "__main__":
    raise SystemExit(main())
