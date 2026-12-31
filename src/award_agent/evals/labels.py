"""Hand labels for the judge (design 6.1; decision 40).

`pick` takes 40 of the 60 judged explanations: the agent's and the
baseline's for the same 20 cases. Every case whose agent explanation used
the template fallback comes first; the rest are filled round-robin over
(outcome, format) cells in a seeded order, so the 20 cover the verdicts and
formats. They go to a CSV with blank label columns, one per criterion, and
a notes column. The CSV doesn't say which writer wrote an explanation (that
is in a separate key file), so the labels aren't swayed by knowing it.

`agreement` compares the labels with the judge's scores, per criterion and
overall. The judge is trusted on a criterion only where it agrees with the
labels on at least 85% of explanations; below that, the report says the
judge's scores for it are not valid and that criterion is reported from the
labels only.
"""

import csv
import random
from collections import defaultdict
from pathlib import Path
from typing import Literal

from award_agent.evals.judge import CRITERIA
from award_agent.rules.models import Frozen

REPO_ROOT = Path(__file__).resolve().parents[3]
LABELS = REPO_ROOT / "evals" / "labels" / "explanations.csv"
KEY = REPO_ROOT / "evals" / "labels" / "explanations-key.csv"
LABEL_SEED = 20261222
PER_WRITER = 20
THRESHOLD = 0.85
PASS = {"pass", "p", "yes", "y", "1", "true", "t"}
FAIL = {"fail", "f", "no", "n", "0", "false"}


class JudgeItem(Frozen):
    case_id: str
    writer: Literal["agent", "baseline"]
    outcome: str
    format: str
    fallback_used: bool = False
    text: str


def pick_for_labels(
    items, per_writer: int = PER_WRITER, seed: int = LABEL_SEED
) -> list[JudgeItem]:
    by_case: dict[str, dict[str, JudgeItem]] = defaultdict(dict)
    for item in items:
        by_case[item.case_id][item.writer] = item
    paired = sorted(c for c, w in by_case.items() if set(w) == {"agent", "baseline"})
    first = [c for c in paired if by_case[c]["agent"].fallback_used][:per_writer]
    cells: dict[tuple[str, str], list[str]] = defaultdict(list)
    for c in paired:
        if c not in first:
            a = by_case[c]["agent"]
            cells[(a.outcome, a.format)].append(c)
    rng = random.Random(seed)
    order = sorted(cells)
    rng.shuffle(order)
    for cell in order:
        rng.shuffle(cells[cell])
    chosen = list(first)
    while len(chosen) < per_writer and any(cells.values()):
        for cell in order:
            if cells[cell] and len(chosen) < per_writer:
                chosen.append(cells[cell].pop(0))
    return [by_case[c][w] for c in sorted(chosen) for w in ("agent", "baseline")]


FIELDS = (
    "item",
    "case_id",
    "outcome",
    "format",
    "explanation",
    "result",
    *CRITERIA,
    "notes",
)


def _has_labels(path: Path) -> bool:
    if not path.is_file():
        return False
    with path.open(newline="", encoding="utf-8") as f:
        return any(
            row.get(c, "").strip() for row in csv.DictReader(f) for c in CRITERIA
        )


def write_label_csv(path: Path, key: Path, items, *, results: dict) -> None:
    """`results`: case_id -> the structured result, shown to the labeller."""
    if _has_labels(path):
        raise FileExistsError(f"{path} already has labels: it is never overwritten")
    rng = random.Random(LABEL_SEED)
    shuffled = list(items)
    rng.shuffle(shuffled)  # the writer can't be guessed from the order either
    path.parent.mkdir(parents=True, exist_ok=True)
    with (
        path.open("w", newline="", encoding="utf-8") as f,
        key.open("w", newline="", encoding="utf-8") as k,
    ):
        rows = csv.DictWriter(f, fieldnames=FIELDS)
        keys = csv.DictWriter(k, fieldnames=("item", "case_id", "writer"))
        rows.writeheader()
        keys.writeheader()
        for n, item in enumerate(shuffled, start=1):
            result = results.get(item.case_id)
            rows.writerow(
                {
                    "item": n,
                    "case_id": item.case_id,
                    "outcome": item.outcome,
                    "format": item.format,
                    "explanation": item.text,
                    "result": result.model_dump_json() if result is not None else "",
                    **{c: "" for c in CRITERIA},
                    "notes": "",
                }
            )
            keys.writerow({"item": n, "case_id": item.case_id, "writer": item.writer})


def _label(text: str, where: str) -> bool | None:
    t = text.strip().lower()
    if not t:
        return None
    if t in PASS:
        return True
    if t in FAIL:
        return False
    raise ValueError(f"{where}: {text!r} isn't a label (use pass or fail)")


def read_labels(path: Path, key: Path) -> dict[tuple[str, str], dict[str, bool]]:
    """The explanations with every criterion labelled, by (case_id, writer).
    A row with any blank label is left out (reported as not labelled)."""
    with key.open(newline="", encoding="utf-8") as k:
        writers = {r["item"]: (r["case_id"], r["writer"]) for r in csv.DictReader(k)}
    out = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            labels = {c: _label(row[c], f"item {row['item']}, {c}") for c in CRITERIA}
            if all(v is not None for v in labels.values()):
                out[writers[row["item"]]] = labels
    return out


class CriterionAgreement(Frozen):
    criterion: str
    agree: int
    labelled: int
    share: float | None
    valid: bool


class AgreementReport(Frozen):
    criteria: tuple[CriterionAgreement, ...]
    labelled: int
    overall: float | None
    overall_valid: bool
    threshold: float = THRESHOLD

    def text(self, expected: int | None = None) -> str:
        lines = ["Judge against hand labels (decision 40: trusted at 85% or more)"]
        if expected is not None:
            lines.append(f"Labelled: {self.labelled} of {expected} explanations")
        for c in self.criteria:
            share = f"{c.share:.0%}" if c.share is not None else "–"
            verdict = (
                "valid"
                if c.valid
                else "not valid: report this criterion from the hand labels only"
            )
            lines.append(
                f"- {c.criterion}: {c.agree} of {c.labelled} agree ({share}), {verdict}"
            )
        overall = f"{self.overall:.0%}" if self.overall is not None else "–"
        lines.append(
            f"Overall: {overall} of all labels agree, "
            + ("valid" if self.overall_valid else "not valid")
        )
        return "\n".join(lines)


def agreement(labels, judged, threshold: float = THRESHOLD) -> AgreementReport:
    """`labels` and `judged`: {(case_id, writer): {criterion: passed}}."""
    shared = [k for k in labels if k in judged]
    rows = []
    agree_all = 0
    for c in CRITERIA:
        agree = sum(labels[k][c] == judged[k][c] for k in shared)
        agree_all += agree
        share = agree / len(shared) if shared else None
        rows.append(
            CriterionAgreement(
                criterion=c,
                agree=agree,
                labelled=len(shared),
                share=share,
                valid=share is not None and share >= threshold,
            )
        )
    total = len(shared) * len(CRITERIA)
    overall = agree_all / total if total else None
    return AgreementReport(
        criteria=tuple(rows),
        labelled=len(shared),
        overall=overall,
        overall_valid=overall is not None and overall >= threshold,
        threshold=threshold,
    )
