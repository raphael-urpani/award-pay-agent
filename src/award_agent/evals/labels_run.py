"""scripts/label_explanations.py: hand labels for the judge (decision 40).

    uv run python scripts/label_explanations.py pick
    uv run python scripts/label_explanations.py agreement

`pick` writes evals/labels/explanations.csv (40 explanations, blank label
columns: fill each with pass or fail) and the key file that says which
writer wrote each. It never overwrites a CSV that has labels in it.
`agreement` compares the labels with evals/runs/judge/scores.jsonl, per
criterion and overall; below 85% the report says the judge's scores are not
valid.
"""

import argparse
import csv
import json
from collections.abc import Callable, Sequence
from pathlib import Path

from award_agent.evals.judge import CRITERIA
from award_agent.evals.labels import (
    KEY,
    LABELS,
    agreement,
    pick_for_labels,
    read_labels,
    write_label_csv,
)


def main(
    argv: Sequence[str] | None = None,
    *,
    items: Callable | None = None,
    labels_path: Path = LABELS,
    key_path: Path = KEY,
    out=print,
) -> int:
    from award_agent.evals.judge_run import SCORES

    p = argparse.ArgumentParser(prog="scripts/label_explanations.py")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("pick", help="write the CSV of 40 explanations to label")
    a = sub.add_parser("agreement", help="judge against the labels")
    a.add_argument("--scores", type=Path, default=SCORES)
    args = p.parse_args(argv)

    if args.command == "pick":
        if items is None:
            from award_agent.evals.judge_run import judge_items

            items = judge_items
        found = items()
        if isinstance(found, str):
            out(f"Stopped: {found}")
            return 2
        all_items, results = found
        picked = pick_for_labels(all_items)
        try:
            write_label_csv(labels_path, key_path, picked, results=results)
        except FileExistsError as e:
            out(f"Stopped: {e}")
            return 2
        out(
            f"Wrote {len(picked)} explanations to {labels_path} (the writer is in "
            f"{key_path.name}, not in the CSV). Fill each of {', '.join(CRITERIA)} "
            "with pass or fail."
        )
        return 0

    if not args.scores.is_file():
        out(
            f"Stopped: no judge scores at {args.scores}: run scripts/run_judge.py first"
        )
        return 2
    labels = read_labels(labels_path, key_path)
    with labels_path.open(newline="", encoding="utf-8") as f:
        expected = sum(1 for _ in csv.DictReader(f))
    judged = {}
    for line in args.scores.read_text(encoding="utf-8").splitlines():
        x = json.loads(line)
        judged[(x["case_id"], x["writer"])] = {
            c: x["scores"][c]["passed"] for c in CRITERIA
        }
    report = agreement(labels, judged)
    out(report.text(expected=expected))
    return 0
