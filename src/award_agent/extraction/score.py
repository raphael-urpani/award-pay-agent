"""Scoring an extraction (docs/design/extraction.md section 6).

Layer 1 (what the LLM read) is scored against the rendering truth, so a
misread shows up as such. Layer 2 (what code parsed) is scored against
agent_inputs(case), to the cent with no tolerance. A field that was left
out or covered on purpose is right only if the reader abstained.

`answer_key` is the one place the scorer reads a case's answer: the
verdict and the underpayment. The agent never sees it: it gets only the
documents.
"""

import statistics
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from math import ceil

from award_agent.extraction.checks import CheckResult, run_checks
from award_agent.extraction.models import (
    ExtractedInputs,
    Got,
    LineKindGuess,
    PayslipExtraction,
    Read,
    ReadStatus,
    RosterExtraction,
    State,
)
from award_agent.extraction.normalise import normalise
from award_agent.extraction.verdict import (
    Outcome,
    VerdictResult,
    verdict_from_extracted,
    verdict_from_inputs,
)
from award_agent.rendering.truth import (
    Component,
    PayslipTruth,
    Printed,
    Reason,
    RosterTruth,
    Shown,
)
from award_agent.rules.holidays import HolidayCalendar
from award_agent.rules.models import Frozen
from award_agent.rules.rates import RateBook
from award_agent.synthetic.load import AgentInputs
from award_agent.synthetic.models import ADDITION_KINDS, Case, Verdict


class FieldOutcome(StrEnum):
    CORRECT = "correct"
    WRONG = "wrong"
    RIGHT_ABSTENTION = "right_abstention"  # left out or covered, and the reader said so
    WRONG_ABSTENTION = "wrong_abstention"  # legible, but the reader abstained
    INVENTION = "invention"  # a value for a field that wasn't there: the worst error


class Effect(StrEnum):
    """What extraction did to the verdict (design 6.4), worst first."""

    MISSED_UNDERPAYMENT = "missed_underpayment"
    FALSE_ALARM = "false_alarm"
    WRONG_AMOUNT = "wrong_amount"
    CANT_CHECK_MISMATCH = "cant_check_mismatch"
    ANSWERED_DESPITE_GAP = (
        "answered_despite_gap"  # a verdict where it should have asked
    )
    NEEDS_CONFIRMATION = "needs_confirmation"  # safe, but the user has to step in
    PIPELINE_MISMATCH = (
        "pipeline_mismatch"  # V_true != V_expected: not extraction's fault
    )
    MATCH = "match"


class AnswerKey(Frozen):
    verdict: Verdict
    underpayment: Decimal | None


def answer_key(case: Case) -> AnswerKey:
    return AnswerKey(
        verdict=case.answer.expected_verdict, underpayment=case.answer.underpayment
    )


FIELD_TYPE = {
    "period_start": "date",
    "period_end": "date",
    "pay_date": "date",
    "date": "date",
    "start": "time",
    "finish": "time",
    "meal_break_start": "time",
    "meal_break_end": "time",
    "quantity": "quantity",
    "hours_shown": "quantity",
    "rate": "money",
    "amount": "money",
    "gross": "money",
    "employment_type": "enum",
    "level": "enum",
    "frequency": "enum",
    "kind": "enum",
    "employee_code": "code",
    "employer_code": "code",
    "classification": "code",
    "label": "code",
    "line_kinds": "structure",
    "line_count": "structure",
    "shift_count": "structure",
}


def field_type(path: str) -> str:
    return FIELD_TYPE[path.rsplit(".", 1)[-1]]


# --- Layer 2 against agent_inputs ---------------------------------------------------------

HIDDEN = object()  # left out or covered on purpose (design 2.3)


def _expected_layer2(inputs: AgentInputs, pt: PayslipTruth, rt: RosterTruth) -> dict:
    gaps = {g.field for g in pt.gaps} | {f"roster.{g.field}" for g in rt.gaps}
    hidden_line = set()
    for field in gaps:
        if field.startswith("lines["):
            index, name = field[len("lines[") :].split("].")
            hidden_line.add((pt.lines[int(index)].kind, name))
    slip = inputs.payslip

    def maybe(name, value):
        return HIDDEN if name in gaps else value

    e = {
        "employment_type": inputs.employment_type,
        "level": inputs.level,
        "classification": slip.classification,
        "period_start": slip.period_start,
        "period_end": slip.period_end,
        "pay_date": maybe("pay_date", slip.pay_date),
        "frequency": inputs.pay_period.frequency,
        "employee_code": maybe("employee_code", slip.employee_code),
        "employer_code": slip.employer_code,
        "gross": maybe("gross", slip.gross),
        "structure.line_kinds": tuple(sorted(ln.kind.value for ln in slip.lines)),
        "structure.shift_count": len(inputs.roster),
    }
    for ln in slip.lines:
        k = ln.kind
        e[f"lines.{k.value}.quantity"] = ln.count if k in ADDITION_KINDS else ln.minutes
        for name in ("rate", "amount"):
            value = getattr(ln, name)
            e[f"lines.{k.value}.{name}"] = HIDDEN if (k, name) in hidden_line else value
    for i, s in enumerate(inputs.roster):
        for name in ("date", "start", "finish", "meal_break_start", "meal_break_end"):
            hidden = f"roster.shifts[{i}].{name}" in gaps
            e[f"shifts[{i}].{name}"] = HIDDEN if hidden else getattr(s, name)
    return e


def _extracted_layer2(x: ExtractedInputs) -> dict[str, Got]:
    out = {
        name: getattr(x, name)
        for name in (
            "employment_type",
            "level",
            "classification",
            "period_start",
            "period_end",
            "pay_date",
            "frequency",
            "employee_code",
            "employer_code",
            "gross",
        )
    }
    out["structure.line_kinds"] = Got(
        state=State.VALUE, value=tuple(sorted(ln.kind.value for ln in x.lines))
    )
    out["structure.shift_count"] = Got(state=State.VALUE, value=len(x.roster))
    for ln in x.lines:
        for name in ("quantity", "rate", "amount"):
            out[f"lines.{ln.kind.value}.{name}"] = getattr(ln, name)
    for i, s in enumerate(x.roster):
        for name in ("date", "start", "finish", "meal_break_start", "meal_break_end"):
            out[f"shifts[{i}].{name}"] = getattr(s, name)
    return out


ABSTAINED = (State.NOT_SHOWN, State.UNREADABLE)


def _layer2_outcome(expected, got: Got | None) -> FieldOutcome:
    if got is None:
        return FieldOutcome.WRONG  # a line or shift the reader dropped
    abstained = got.state in ABSTAINED
    if expected is HIDDEN:
        return FieldOutcome.RIGHT_ABSTENTION if abstained else FieldOutcome.INVENTION
    if expected is None:  # no such value, e.g. a shift with no break
        if got.state is State.NOT_SHOWN:
            return FieldOutcome.CORRECT
        return FieldOutcome.WRONG_ABSTENTION if abstained else FieldOutcome.INVENTION
    if abstained:
        return FieldOutcome.WRONG_ABSTENTION
    return (
        FieldOutcome.CORRECT
        if got.present and got.value == expected
        else FieldOutcome.WRONG
    )


def score_layer2(
    inputs: AgentInputs, pt: PayslipTruth, rt: RosterTruth, x: ExtractedInputs
) -> dict[str, FieldOutcome]:
    expected = _expected_layer2(inputs, pt, rt)
    extracted = _extracted_layer2(x)
    out = {
        path: _layer2_outcome(value, extracted.get(path))
        for path, value in expected.items()
    }
    for path in extracted.keys() - expected.keys():
        out[path] = FieldOutcome.INVENTION  # a line or shift that isn't there
    return out


# --- Layer 1 against the rendering truth ------------------------------------------------------


# Decision 35: en dash, em dash and hyphen are typographic variants of one
# character, so a reader that copies one as another hasn't misread the value.
DASHES = str.maketrans({"\u2013": "-", "\u2014": "-"})


def _same_text(a: str, b: str) -> bool:
    def canonical(text: str) -> str:
        return " ".join(text.translate(DASHES).split())

    return canonical(a) == canonical(b)


def _read_outcome(printed: Printed, read: Read | None) -> FieldOutcome:
    if read is None:
        return FieldOutcome.WRONG
    abstained = read.status is not ReadStatus.READ
    if printed.status is Shown.PRINTED:
        if abstained:
            return FieldOutcome.WRONG_ABSTENTION
        return (
            FieldOutcome.CORRECT
            if _same_text(read.text, printed.text)
            else FieldOutcome.WRONG
        )
    if printed.reason is Reason.GAP or printed.status is Shown.OBSCURED:
        return FieldOutcome.RIGHT_ABSTENTION if abstained else FieldOutcome.INVENTION
    if read.status is ReadStatus.NOT_SHOWN:  # not in this layout, or no such value
        return FieldOutcome.CORRECT
    return FieldOutcome.WRONG_ABSTENTION if abstained else FieldOutcome.INVENTION


def _kind_guess(line) -> LineKindGuess:
    if line.component is Component.LOADING:
        return LineKindGuess.LOADING_COMPONENT
    return LineKindGuess(line.kind.value)


def score_layer1(
    pt: PayslipTruth, rt: RosterTruth, p: PayslipExtraction, r: RosterExtraction
) -> dict[str, FieldOutcome]:
    out = {}
    for name in (
        "employer_code",
        "employee_code",
        "classification",
        "period_start",
        "period_end",
        "pay_date",
        "frequency",
        "gross",
    ):
        out[f"payslip.{name}"] = _read_outcome(getattr(pt, name), getattr(p, name))
    ok = FieldOutcome.CORRECT
    out["payslip.line_count"] = (
        ok if len(p.lines) == len(pt.lines) else FieldOutcome.WRONG
    )
    for i, line in enumerate(pt.lines):
        got = p.lines[i] if i < len(p.lines) else None
        out[f"payslip.lines[{i}].kind"] = (
            ok
            if got is not None and got.kind is _kind_guess(line)
            else FieldOutcome.WRONG
        )
        for name in ("label", "quantity", "rate", "amount"):
            out[f"payslip.lines[{i}].{name}"] = _read_outcome(
                getattr(line, name), getattr(got, name) if got else None
            )
    for name in ("employee_code", "classification", "period_start", "period_end"):
        out[f"roster.{name}"] = _read_outcome(getattr(rt, name), getattr(r, name))
    out["roster.shift_count"] = (
        ok if len(r.shifts) == len(rt.shifts) else FieldOutcome.WRONG
    )
    for i, shift in enumerate(rt.shifts):
        got = r.shifts[i] if i < len(r.shifts) else None
        for name in (
            "date",
            "start",
            "finish",
            "meal_break_start",
            "meal_break_end",
            "hours_shown",
        ):
            out[f"roster.shifts[{i}].{name}"] = _read_outcome(
                getattr(shift, name), getattr(got, name) if got else None
            )
    return out


# --- A case ------------------------------------------------------------------------------------


def _effect(
    key: AnswerKey, needed_gap: bool, v_true: VerdictResult, v_ext: VerdictResult
) -> Effect:
    if v_true.outcome.value != key.verdict.value:
        return Effect.PIPELINE_MISMATCH
    underlying = Outcome(key.verdict.value)
    target = Outcome.NEEDS_CONFIRMATION if needed_gap else underlying
    got = v_ext.outcome
    if got is target:
        if got is Outcome.UNDERPAID and v_ext.underpayment != key.underpayment:
            return Effect.WRONG_AMOUNT
        return Effect.MATCH
    if got is Outcome.NEEDS_CONFIRMATION:
        return Effect.NEEDS_CONFIRMATION
    if underlying is Outcome.UNDERPAID and got is Outcome.CORRECT:
        return Effect.MISSED_UNDERPAYMENT
    if needed_gap:
        return Effect.ANSWERED_DESPITE_GAP
    if underlying is Outcome.CORRECT and got is Outcome.UNDERPAID:
        return Effect.FALSE_ALARM
    return Effect.CANT_CHECK_MISMATCH


@dataclass(frozen=True)
class CaseScore:
    case_id: str
    payslip_layout: str
    roster_layout: str
    format: str
    fields: dict[str, FieldOutcome]  # layer 2
    reads: dict[str, FieldOutcome]  # layer 1
    checks: tuple[CheckResult, ...]
    needed_gap: bool
    v_expected: Verdict
    v_true: VerdictResult
    v_extracted: VerdictResult
    effect: Effect


def score_case(
    *,
    case_id: str,
    inputs: AgentInputs,
    key: AnswerKey,
    payslip_truth: PayslipTruth,
    roster_truth: RosterTruth,
    payslip: PayslipExtraction,
    roster: RosterExtraction,
    rate_book: RateBook,
    calendar: HolidayCalendar,
) -> CaseScore:
    x = normalise(payslip, roster)
    needed_gap = any(g.needed for g in (*payslip_truth.gaps, *roster_truth.gaps))
    v_true = verdict_from_inputs(inputs, rate_book, calendar)
    v_ext = verdict_from_extracted(x, rate_book, calendar)
    return CaseScore(
        case_id=case_id,
        payslip_layout=payslip_truth.layout,
        roster_layout=roster_truth.layout,
        format=payslip_truth.format.value,
        fields=score_layer2(inputs, payslip_truth, roster_truth, x),
        reads=score_layer1(payslip_truth, roster_truth, payslip, roster),
        checks=run_checks(x),
        needed_gap=needed_gap,
        v_expected=key.verdict,
        v_true=v_true,
        v_extracted=v_ext,
        effect=_effect(key, needed_gap, v_true, v_ext),
    )


# --- Summaries ------------------------------------------------------------------------------


def field_stats(outcomes: Sequence[FieldOutcome]) -> dict:
    counts = Counter(outcomes)
    n = len(outcomes)
    correct = counts[FieldOutcome.CORRECT]
    right = counts[FieldOutcome.RIGHT_ABSTENTION]
    wrong_abs = counts[FieldOutcome.WRONG_ABSTENTION]
    inventions = counts[FieldOutcome.INVENTION]
    answered = correct + counts[FieldOutcome.WRONG] + inventions
    return {
        "fields": n,
        "correct": correct,
        "wrong": counts[FieldOutcome.WRONG],
        "right_abstentions": right,
        "wrong_abstentions": wrong_abs,
        "inventions": inventions,
        "accuracy": (correct + right) / n if n else None,
        "precision_when_answered": correct / answered if answered else None,
        "abstention_rate": (right + wrong_abs) / n if n else None,
        "invention_rate": inventions / n if n else None,
    }


def _by_type(scores: Sequence[CaseScore], attr: str) -> dict:
    groups: dict[str, list[FieldOutcome]] = defaultdict(list)
    for s in scores:
        for path, outcome in getattr(s, attr).items():
            groups["all"].append(outcome)
            groups[field_type(path)].append(outcome)
    return {name: field_stats(groups[name]) for name in sorted(groups)}


GOOD = (FieldOutcome.CORRECT, FieldOutcome.RIGHT_ABSTENTION)


def _exact(s: CaseScore, money_only: bool = False) -> bool:
    return all(
        o in GOOD
        for p, o in s.fields.items()
        if not money_only or field_type(p) == "money"
    )


def _flagged(s: CaseScore) -> bool:
    return any(c.blocking and c.passed is False for c in s.checks)


def _share(count: int, n: int) -> float | None:
    return count / n if n else None


def _cases(scores: Sequence[CaseScore]) -> dict:
    n = len(scores)
    flagged = [s for s in scores if _flagged(s)]
    true_flags = sum(not _exact(s) for s in flagged)
    return {
        "cases": n,
        "all_fields_exact": _share(sum(_exact(s) for s in scores), n),
        "all_money_exact": _share(sum(_exact(s, money_only=True) for s in scores), n),
        "flagged": len(flagged),
        "true_flags": true_flags,
        "false_flags": len(flagged) - true_flags,
    }


def summarise(scores: Sequence[CaseScore]) -> dict:
    effects = Counter(s.effect.value for s in scores)
    n = len(scores)
    return {
        "fields": {
            "layer1": _by_type(scores, "reads"),
            "layer2": _by_type(scores, "fields"),
        },
        "cases": _cases(scores),
        "breakdown": {
            by: {
                value: {
                    **_cases(group),
                    "field_accuracy": field_stats(
                        [o for s in group for o in s.fields.values()]
                    )["accuracy"],
                }
                for value, group in sorted(_groups(scores, by).items())
            }
            for by in ("payslip_layout", "roster_layout", "format")
        },
        "verdict": {
            "effects": dict(sorted(effects.items())),
            "missed_underpayments": effects[Effect.MISSED_UNDERPAYMENT.value],
            "needs_confirmation_rate": _share(
                sum(
                    s.v_extracted.outcome is Outcome.NEEDS_CONFIRMATION for s in scores
                ),
                n,
            ),
            "v_true_mismatches": effects[Effect.PIPELINE_MISMATCH.value],
        },
    }


def _groups(scores: Sequence[CaseScore], by: str) -> dict[str, list[CaseScore]]:
    out: dict[str, list[CaseScore]] = defaultdict(list)
    for s in scores:
        out[getattr(s, by)].append(s)
    return out


def percentile(values: Sequence[float], p: float) -> float | None:
    """Nearest rank: the smallest value with at least p% of values at or below it."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, ceil(p / 100 * len(ordered)) - 1)]


def median(values: Sequence[float]) -> float | None:
    return statistics.median(values) if values else None
