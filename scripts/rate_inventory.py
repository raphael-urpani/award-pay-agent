"""Every tracked file with a rate value from the MAPD CSVs (design 5.1).

uv run python scripts/rate_inventory.py
uv run python scripts/rate_inventory.py --all
"""

from award_agent.inventory import main

if __name__ == "__main__":
    raise SystemExit(main())
