"""The verdict computed by code (docs/design/extraction.md section 6.4).

V_true comes from agent_inputs(case); V_extracted from layer 2. Both price
the roster with check_shift and build the expected gross as synthetic
design 4.3 does (each payslip line rounded once, half up), then compare it
with the paid gross. The LLM is not involved.

V_extracted is needs_confirmation if a field the engine needs wasn't read,
a blocking check failed, or the times don't make a valid shift.
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import date, time
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import ValidationError

from award_agent.extraction.checks import (
    blocking_failures,
    monthly_period,
    run_checks,
    shift_times,
)
from award_agent.extraction.models import ExtractedInputs, State
from award_agent.rate_change import first_full_from_period
from award_agent.rules.engine import check_shift
from award_agent.rules.holidays import HolidayCalendar
from award_agent.rules.models import (
    CantCheckCode,
    EmploymentType,
    Frozen,
    Level,
    PayResult,
    ResultStatus,
    Shift,
)
from award_agent.rules.rates import RateBook
from award_agent.synthetic.load import AgentInputs
from award_agent.synthetic.payslip import ADDITION_LINE, DAY_KIND_LINE, round_line

ShiftTimes = tuple[date, time, time, time | None, time | None]


class Outcome(StrEnum):
    CORRECT = "correct"
    UNDERPAID = "underpaid"
    CANT_CHECK = "cant_check"
    NEEDS_CONFIRMATION = "needs_confirmation"


class VerdictResult(Frozen):
    outcome: Outcome
    underpayment: Decimal | None = None  # expected gross - paid gross, if checkable
    expected_gross: Decimal | None = None
    reasons: tuple[str, ...] = ()


def make_shift(
    n: int,
    times: ShiftTimes,
    employment_type: EmploymentType,
    level: Level,
    first_full_pay_period_start: date | None,
) -> Shift:
    """The engine's Shift for the n-th roster shift (raises ValidationError
    if the times don't make a valid shift)."""
    on, start, finish, b0, b1 = times
    return Shift(
        id=f"S{n:02d}",
        date=on,
        start=start,
        finish=finish,
        meal_break_start=b0,
        meal_break_end=b1,
        employment_type=employment_type,
        level=level,
        first_full_pay_period_start=first_full_pay_period_start,
    )


def verdict_from_results(
    results: Sequence[PayResult], paid_gross: Decimal
) -> VerdictResult:
    """Expected payslip from the engine's results, each line rounded once,
    compared with the paid gross (synthetic design 4.3)."""
    unrounded: dict = defaultdict(Decimal)
    cant_check: set[str] = set()
    for result in results:
        if result.status is ResultStatus.CANT_CHECK:
            cant_check |= {r.code.value for r in result.reasons}
            continue
        for pl in result.lines:
            unrounded[DAY_KIND_LINE[pl.day_kind]] += pl.amount
        for add in result.additions:
            unrounded[ADDITION_LINE[add.kind]] += add.amount
    if cant_check:
        return VerdictResult(
            outcome=Outcome.CANT_CHECK, reasons=tuple(sorted(cant_check))
        )
    expected = sum((round_line(v) for v in unrounded.values()), Decimal("0.00"))
    short = expected - paid_gross
    return VerdictResult(
        outcome=Outcome.UNDERPAID if short > 0 else Outcome.CORRECT,
        underpayment=max(short, Decimal("0.00")),
        expected_gross=expected,
    )


def compute_verdict(
    employment_type: EmploymentType,
    level: Level,
    first_full_pay_period_start: date | None,
    shifts: Sequence[ShiftTimes],
    paid_gross: Decimal,
    rate_book: RateBook,
    calendar: HolidayCalendar,
) -> VerdictResult:
    results = [
        check_shift(
            make_shift(n, times, employment_type, level, first_full_pay_period_start),
            rate_book,
            calendar,
        )
        for n, times in enumerate(shifts, start=1)
    ]
    return verdict_from_results(results, paid_gross)


def extracted_first_full(x: ExtractedInputs) -> date | None:
    """The first full pay period on or after 1 July: the user's answer if
    given, else from the payslip's own period dates (decision 45)."""
    given = x.first_full_pay_period_start
    if given.present:
        return given.value
    if not (x.period_start.present and x.period_end.present):
        return None
    frequency = x.frequency.value if x.frequency.state is State.VALUE else None
    return first_full_from_period(x.period_start.value, x.period_end.value, frequency)


def inputs_first_full(pay_period) -> date | None:
    """The same for agent_inputs: the case's own value, else from its
    period (decision 45)."""
    if pay_period.first_full_pay_period_start is not None:
        return pay_period.first_full_pay_period_start
    return first_full_from_period(
        pay_period.start, pay_period.end, pay_period.frequency
    )


def verdict_from_inputs(
    inputs: AgentInputs, rate_book: RateBook, calendar: HolidayCalendar
) -> VerdictResult:
    """V_true."""
    shifts = [
        (s.date, s.start, s.finish, s.meal_break_start, s.meal_break_end)
        for s in inputs.roster
    ]
    return compute_verdict(
        inputs.employment_type,
        inputs.level,
        inputs_first_full(inputs.pay_period),
        shifts,
        inputs.payslip.gross,
        rate_book,
        calendar,
    )


class MissingField(Frozen):
    """A field the verdict needs that wasn't read, with why (decision 38)."""

    target: str  # "gross", "lines.ordinary.rate", "shifts.S02.finish" ...
    document: Literal["payslip", "roster"]
    state: State  # not_shown, unreadable or unparseable
    source: str | None = None  # the printed text, if it didn't parse


def _absent(got) -> bool:
    return not got.present


def missing_fields(x: ExtractedInputs) -> list[MissingField]:
    """Like missing_needed, but each field with its target and state."""
    out: list[MissingField] = []

    def add(target, document, got):
        out.append(
            MissingField(
                target=target, document=document, state=got.state, source=got.source
            )
        )

    if _absent(x.employment_type) or _absent(x.level):
        add("classification", "payslip", x.employment_type)
    for name in ("period_start", "period_end", "gross"):
        if _absent(getattr(x, name)):
            add(name, "payslip", getattr(x, name))
    if not x.lines:
        out.append(
            MissingField(target="lines", document="payslip", state=State.NOT_SHOWN)
        )
    for ln in x.lines:
        for name in ("quantity", "rate", "amount"):
            if _absent(getattr(ln, name)):
                add(f"lines.{ln.kind.value}.{name}", "payslip", getattr(ln, name))
    if not x.roster:
        out.append(
            MissingField(target="shifts", document="roster", state=State.NOT_SHOWN)
        )
    for s in x.roster:
        for name in ("date", "start", "finish"):
            if _absent(getattr(s, name)):
                add(f"shifts.{s.shift_id}.{name}", "roster", getattr(s, name))
        b0, b1 = s.meal_break_start, s.meal_break_end
        both_shown = b0.present and b1.present
        neither = b0.state is State.NOT_SHOWN and b1.state is State.NOT_SHOWN
        if not (both_shown or neither):
            worse = b0 if not b0.present and b0.state is not State.NOT_SHOWN else b1
            add(f"shifts.{s.shift_id}.meal_break", "roster", worse)
    return out


def missing_needed(x: ExtractedInputs) -> list[str]:
    """Fields the verdict needs that weren't read (or didn't parse)."""
    missing = [
        name
        for name in ("employment_type", "level", "period_start", "period_end", "gross")
        if not getattr(x, name).present
    ]
    if not x.roster:
        missing.append("shifts")
    for s in x.roster:
        if shift_times(s) is None:
            missing.append(f"{s.shift_id} times")
    if not x.lines:
        missing.append("lines")
    for ln in x.lines:
        for name in ("quantity", "rate", "amount"):
            if not getattr(ln, name).present:
                missing.append(f"{ln.kind.value} {name}")
    return missing


def verdict_from_extracted(
    x: ExtractedInputs, rate_book: RateBook, calendar: HolidayCalendar
) -> VerdictResult:
    """V_extracted."""
    if missing := missing_needed(x):
        return VerdictResult(
            outcome=Outcome.NEEDS_CONFIRMATION,
            reasons=tuple(f"not read: {m}" for m in missing),
        )
    if failed := blocking_failures(run_checks(x)):
        return VerdictResult(
            outcome=Outcome.NEEDS_CONFIRMATION,
            reasons=tuple(f"{c.code}: {c.detail}" for c in failed),
        )
    if monthly_period(x):  # cl. 19.1, not checked in version 1 (decision 44)
        return VerdictResult(
            outcome=Outcome.CANT_CHECK,
            reasons=(CantCheckCode.MONTHLY_PAY_PERIOD.value,),
        )
    try:
        return compute_verdict(
            x.employment_type.value,
            x.level.value,
            extracted_first_full(x),
            [shift_times(s) for s in x.roster],
            x.gross.value,
            rate_book,
            calendar,
        )
    except ValidationError as e:
        return VerdictResult(
            outcome=Outcome.NEEDS_CONFIRMATION,
            reasons=(f"times don't make a valid shift: {e.errors()[0]['msg']}",),
        )
