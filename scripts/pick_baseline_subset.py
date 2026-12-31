"""Pick the baseline's fixed 60-case dev subset and write evals/baseline/subset.json.

    uv run python scripts/pick_baseline_subset.py

Seeded and reproducible (tests check the committed file against it).
Design: docs/design/agent.md section 5.2; src/award_agent/evals/subset.py.
"""

from collections import Counter

from award_agent.evals.replay import DEV_DIR
from award_agent.evals.subset import SUBSET_FILE, write_subset
from award_agent.synthetic.load import load_cases

if __name__ == "__main__":
    cases = load_cases(DEV_DIR)  # the dev set only
    picked = write_subset(cases)
    by_id = {c.case_id: c for c in cases}
    for name, ids in (("all 60", picked), ("first 30", picked[:30])):
        verdicts = Counter(by_id[c].answer.expected_verdict.value for c in ids)
        print(f"{name}: {dict(verdicts)}")
    print(f"Wrote {SUBSET_FILE}")
