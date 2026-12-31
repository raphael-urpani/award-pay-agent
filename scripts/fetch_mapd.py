"""The one-time MAPD API fetch (decision 48; docs/design/app.md 5.2).

    uv run python scripts/fetch_mapd.py

Needs FWC_API_KEY in .env. Writes data/mapd_api/ and records the fetch in
data/SOURCES.md; never touches data/processed/.
"""

from award_agent.mapd_api import main

if __name__ == "__main__":
    raise SystemExit(main())
