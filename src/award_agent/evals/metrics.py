"""End-to-end metrics, per format, and the CI thresholds (agent design
sections 6 and 7; decision 41)."""

import statistics
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal

from award_agent.extraction.score import Effect, percentile
from award_agent.rules.models import Frozen

FORMATS = ("pdf", "scan", "photo")


class CaseRecord(Frozen):
    case_id: str
    format: str
    payslip_layout: str
    roster_layout: str
    expected_verdict: str
    expected_underpayment: Decimal | None
    outcome: str
    underpayment: Decimal | None
    effect: Effect
    asked_first_round: bool  # any question in round 1
    needs_confirmation_first_round: bool  # a field or check question in round 1
    questions: int
    rounds: int
    explanation_recorded: bool
    explanation_source: str  # "llm" or "template"
    first_attempt_rejected: bool
    rejected_after_retry: bool
    fallback_used: bool
    cost_usd: Decimal
    latency_s: float | None
    # The baseline only (design 5.4 and 5.5):
    unanswered: bool = False  # failed the schema, or its amounts didn't parse
    ungrounded_numbers: int | None = None  # in neither the result nor the documents
    # An LLM-written explanation's length in words (None for the template):
    # reported, not a grounding rule.
    words: int | None = None


def effect_of(
    expected: str, expected_underpayment, outcome: str, underpayment
) -> Effect:
    if outcome == "needs_confirmation":
        return Effect.NEEDS_CONFIRMATION
    if expected == "underpaid" and outcome == "correct":
        return Effect.MISSED_UNDERPAYMENT
    if expected == "correct" and outcome == "underpaid":
        return Effect.FALSE_ALARM
    if expected == outcome == "underpaid" and underpayment != expected_underpayment:
        return Effect.WRONG_AMOUNT
    if expected == outcome:
        return Effect.MATCH
    return Effect.CANT_CHECK_MISMATCH


WORD_LIMIT = 250  # the prompt's limit (agent design 3.2)


def _share(n: int, d: int) -> float | None:
    return n / d if d else None


def _group(records: Sequence[CaseRecord]) -> dict:
    n = len(records)
    underpaid = [r for r in records if r.expected_verdict == "underpaid"]
    cant = [r for r in records if r.expected_verdict == "cant_check"]
    latencies = [r.latency_s for r in records if r.latency_s is not None]
    words = [r.words for r in records if r.words is not None]
    cost = sum((r.cost_usd for r in records), Decimal(0))
    return {
        "cases": n,
        "verdict_accuracy": _share(sum(r.effect is Effect.MATCH for r in records), n),
        "missed_underpayments": sum(
            r.effect is Effect.MISSED_UNDERPAYMENT for r in records
        ),
        "false_alarms": sum(r.effect is Effect.FALSE_ALARM for r in records),
        "underpayment_exact": _share(
            sum(
                r.outcome == "underpaid" and r.underpayment == r.expected_underpayment
                for r in underpaid
            ),
            len(underpaid),
        ),
        "cant_check_matched": _share(
            sum(r.outcome == "cant_check" for r in cant), len(cant)
        ),
        "cant_check_wrongly": sum(
            r.outcome == "cant_check" and r.expected_verdict != "cant_check"
            for r in records
        ),
        "asked_first_round": _share(sum(r.asked_first_round for r in records), n),
        "needs_confirmation_first_round": _share(
            sum(r.needs_confirmation_first_round for r in records), n
        ),
        "still_needs_confirmation": _share(
            sum(r.outcome == "needs_confirmation" for r in records), n
        ),
        "questions_per_case": statistics.fmean([r.questions for r in records])
        if n
        else None,
        "rounds_per_case": statistics.fmean([r.rounds for r in records]) if n else None,
        "grounding_first_attempt_rejections": sum(
            r.first_attempt_rejected for r in records
        ),
        "grounding_rejected_after_retry": sum(r.rejected_after_retry for r in records),
        "template_fallbacks": sum(r.fallback_used for r in records),
        "explanations_not_recorded": sum(not r.explanation_recorded for r in records),
        "cost_usd": str(cost.quantize(Decimal("0.0001"))),
        "cost_per_case_usd": str((cost / n).quantize(Decimal("0.0001"))) if n else None,
        "latency_p50_s": percentile(latencies, 50),
        "latency_p95_s": percentile(latencies, 95),
        "words_median": statistics.median(words) if words else None,
        "words_max": max(words) if words else None,
        "words_over_250": sum(w > WORD_LIMIT for w in words) if words else None,
        "unanswered": sum(r.unanswered for r in records),
        "ungrounded_numbers": sum(r.ungrounded_numbers or 0 for r in records)
        if any(r.ungrounded_numbers is not None for r in records)
        else None,
        "effects": {
            e.value: sum(r.effect is e for r in records)
            for e in Effect
            if any(r.effect is e for r in records)
        },
    }


def summarise(records: Sequence[CaseRecord]) -> dict:
    by_format: dict[str, list[CaseRecord]] = defaultdict(list)
    for r in records:
        by_format[r.format].append(r)
    return {
        "all": _group(records),
        "by_format": {f: _group(by_format[f]) for f in FORMATS if f in by_format},
    }


ROWS = [
    ("Cases", "cases", "n"),
    ("Verdict accuracy", "verdict_accuracy", "%"),
    ("Missed underpayments", "missed_underpayments", "n"),
    ("False alarms", "false_alarms", "n"),
    ("Underpayment exact", "underpayment_exact", "%"),
    ("Can't-check matched", "cant_check_matched", "%"),
    ("Can't check given wrongly", "cant_check_wrongly", "n"),
    ("Asked the user (first round)", "asked_first_round", "%"),
    ("Needs confirmation (first round)", "needs_confirmation_first_round", "%"),
    ("Still needs confirmation", "still_needs_confirmation", "%"),
    ("Questions per case", "questions_per_case", "f"),
    ("Rounds per case", "rounds_per_case", "f"),
    ("Grounding: first-attempt rejections", "grounding_first_attempt_rejections", "n"),
    ("Grounding: rejected after retry", "grounding_rejected_after_retry", "n"),
    ("Template fallbacks", "template_fallbacks", "n"),
    ("Explanations not recorded (template used)", "explanations_not_recorded", "n"),
    ("Cost (USD)", "cost_usd", "s"),
    ("Cost per case (USD)", "cost_per_case_usd", "s"),
    ("Latency p50 (s)", "latency_p50_s", "s1"),
    ("Latency p95 (s)", "latency_p95_s", "s1"),
    ("Explanation words: median", "words_median", "s1"),
    ("Explanation words: maximum", "words_max", "n"),
    ("Explanations over 250 words", "words_over_250", "n"),
]


BASELINE_ROWS = [
    row
    for row in ROWS
    if row[1]
    not in (
        "needs_confirmation_first_round",
        "rounds_per_case",
        "grounding_first_attempt_rejections",
        "grounding_rejected_after_retry",
        "template_fallbacks",
        "explanations_not_recorded",
        "words_median",
        "words_max",
        "words_over_250",
    )
] + [
    ("Unanswered (schema or amounts)", "unanswered", "n"),
    ("Numbers not in the result or documents", "ungrounded_numbers", "n"),
]


def _cell(value, how: str) -> str:
    if value is None:
        return "–"
    if how == "%":
        return f"{value:.1%}"
    if how == "f":
        return f"{value:.2f}"
    if how == "s1":
        return f"{value:.1f}"
    return str(value)


def metrics_table(summary: dict, rows=None) -> str:
    groups = [("All", summary["all"])] + [
        (f, g) for f, g in summary["by_format"].items()
    ]
    head = "| Metric | " + " | ".join(name for name, _ in groups) + " |"
    rule = "|---" * (len(groups) + 1) + "|"
    rows = [
        f"| {label} | " + " | ".join(_cell(g[key], how) for _, g in groups) + " |"
        for label, key, how in (rows or ROWS)
    ]
    return "\n".join([head, rule, *rows])


def threshold_failures(
    summary: dict, *, accepted: dict | None, stale: Sequence[str]
) -> list[str]:
    """Decision 41. Nothing judged fails CI."""
    s = summary["all"]
    failures = []
    if stale:
        failures.append(
            f"stale or missing recordings ({len(stale)}): "
            + ", ".join(stale[:10])
            + ". Re-record them with a live run; CI never re-records."
        )
    if s["missed_underpayments"]:
        failures.append(f"{s['missed_underpayments']} missed underpayment(s)")
    if s["false_alarms"]:
        failures.append(f"{s['false_alarms']} false alarm(s)")
    if s["grounding_rejected_after_retry"]:
        failures.append(
            f"{s['grounding_rejected_after_retry']} explanation(s) failed the grounding "
            "check after the retry"
        )
    floor = (accepted or {}).get("verdict_accuracy")
    if floor is not None and (s["verdict_accuracy"] or 0) < floor:
        failures.append(
            f"verdict accuracy {s['verdict_accuracy']:.1%} is below the last accepted run "
            f"({floor:.1%})"
        )
    return failures
