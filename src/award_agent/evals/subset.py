"""The fixed 60-case dev subset for the baseline (design 5.2; decision 39).

Picked once by this seeded code and committed in evals/baseline/subset.json,
so every baseline run uses the same cases:
- 21 correct, 33 underpaid, 6 can't check (the dev set's 35/55/10%);
- each verdict split equally over PDF, scan and photo (20 of each format);
- all six error types (5 or 6 underpaid cases each);
- 2 cases for each can't-check reason (rate change, no rates, holiday addition);
- 6 of the 14 needed-gap cases.

The first 30 are a stratified half (10 correct, 17 underpaid, 3 can't check,
3 needed gaps): variant A runs on them, and the judge's 30 cases are them.

Picking reads each case's answer key (verdict, planted errors, reasons):
this is the eval's design, not the agent or the baseline, which never see it.
"""

import json
import random
from collections import Counter
from pathlib import Path

from award_agent.rendering.choose import RENDER_SEED, choose

REPO_ROOT = Path(__file__).resolve().parents[3]
SUBSET_FILE = REPO_ROOT / "evals" / "baseline" / "subset.json"
SUBSET_SEED = 20261222
VERDICTS = {"correct": 21, "underpaid": 33, "cant_check": 6}
HALF = {"correct": 10, "underpaid": 17, "cant_check": 3}
FORMATS = ("pdf", "scan", "photo")
GAPS, HALF_GAPS = 6, 3
PER_ERROR = (5, 6)  # each error type, among the 33 underpaid
PER_REASON = 2  # each can't-check reason, among the 6


# The subset was picked (2026-12-22) under generator 0.1.0's answer key, when
# the July slot's cases were can't check for the rate change (decision 20).
# Decision 45 made them correct; the pick keeps their old verdict, so the
# committed subset, and every run on it, stays reproducible.
JULY_SLOT_TAG = "rate_change:period_from_1_july"


def _facts(case) -> dict:
    choice = choose(case.case_id, case.employee.employment_type, RENDER_SEED)
    reasons = sorted({r.value for s in case.answer.shifts for r in s.reasons})
    verdict = case.answer.expected_verdict.value
    if JULY_SLOT_TAG in case.meta.tags:
        verdict, reasons = "cant_check", ["rate_change_pay_period"]
    return {
        "id": case.case_id,
        "verdict": verdict,
        "format": choice.format.value,
        "gap": bool(choice.gap and choice.gap.needed),
        "errors": sorted({e.error_type.value for e in case.answer.planted_errors}),
        "reason": reasons[0] if len(reasons) == 1 else "+".join(reasons),
    }


def _quotas(total: dict[str, int]) -> dict[tuple[str, str], int]:
    """Each verdict's count split over the formats, the remainder first."""
    out = {}
    for verdict, n in total.items():
        base, extra = divmod(n, len(FORMATS))
        for i, fmt in enumerate(FORMATS):
            out[(verdict, fmt)] = base + (i < extra)
    return out


def _attempt(facts: list[dict], rng: random.Random) -> list[str] | None:
    order = facts[:]
    rng.shuffle(order)
    room = _quotas(VERDICTS)
    errors: Counter = Counter()
    reasons: Counter = Counter()
    chosen: list[dict] = []

    def fits(f) -> bool:
        if room[(f["verdict"], f["format"])] <= 0:
            return False
        if f["verdict"] == "underpaid" and any(
            errors[e] >= PER_ERROR[1] for e in f["errors"]
        ):
            return False
        return not (f["verdict"] == "cant_check" and reasons[f["reason"]] >= PER_REASON)

    def take(f) -> None:
        chosen.append(f)
        room[(f["verdict"], f["format"])] -= 1
        errors.update(f["errors"])
        if f["verdict"] == "cant_check":
            reasons[f["reason"]] += 1

    for f in order:  # the needed-gap cases first
        if f["gap"] and sum(c["gap"] for c in chosen) < GAPS and fits(f):
            take(f)
    for f in order:
        if not f["gap"] and f not in chosen and fits(f):
            take(f)
    if len(chosen) != sum(VERDICTS.values()) or sum(c["gap"] for c in chosen) != GAPS:
        return None
    if any(errors[e] < PER_ERROR[0] for e in {e for f in facts for e in f["errors"]}):
        return None
    if len(reasons) != 3 or any(n != PER_REASON for n in reasons.values()):
        return None
    return _halves(chosen)


def _halves(chosen: list[dict]) -> list[str] | None:
    """The first 30 a stratified half: per verdict and format, then gaps."""
    room = _quotas(HALF)
    first: list[dict] = []
    for want_gap in (True, False):
        for f in sorted(chosen, key=lambda c: c["id"]):
            if f in first or f["gap"] is not want_gap:
                continue
            if want_gap and sum(c["gap"] for c in first) >= HALF_GAPS:
                continue
            if room[(f["verdict"], f["format"])] > 0:
                first.append(f)
                room[(f["verdict"], f["format"])] -= 1
    if len(first) != sum(HALF.values()):
        return None
    second = [f for f in chosen if f not in first]
    key = lambda f: (list(VERDICTS).index(f["verdict"]), f["id"])
    return [f["id"] for f in sorted(first, key=key) + sorted(second, key=key)]


def pick_subset(cases, seed: int = SUBSET_SEED) -> list[str]:
    facts = [_facts(c) for c in cases]
    for attempt in range(1_000):
        picked = _attempt(facts, random.Random(seed + attempt))
        if picked is not None:
            return picked
    raise RuntimeError("no subset met every rule")


def write_subset(cases, path: Path = SUBSET_FILE) -> list[str]:
    picked = pick_subset(cases)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "seed": SUBSET_SEED,
                "rule": "docs/design/agent.md 5.2; src/award_agent/evals/subset.py",
                "first_half": 30,
                "cases": picked,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return picked


def load_subset(path: Path = SUBSET_FILE) -> list[str]:
    return json.loads(path.read_text(encoding="utf-8"))["cases"]
