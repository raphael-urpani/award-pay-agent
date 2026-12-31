"""Render the synthetic dev set as payslip and roster documents.

    uv run python scripts/render_documents.py --set dev

Writes data/synthetic/dev/rendered/ (git-ignored). Design:
docs/design/extraction.md section 2; decisions 29-32.
"""

from award_agent.rendering.render import main

if __name__ == "__main__":
    raise SystemExit(main())
