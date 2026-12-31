"""Run the extraction agents on rendered dev documents. This calls the API.

    uv run python scripts/run_extraction.py --set dev --cases 20 --model claude-opus-5-5

Run it only when asked, naming the number of cases and the model (CLAUDE.md).
Prints the estimated cost first; stops if .env or the key is missing.
Design: docs/design/extraction.md section 7.3; decisions 29-33.
"""

from award_agent.extraction.run import main

if __name__ == "__main__":
    raise SystemExit(main())
