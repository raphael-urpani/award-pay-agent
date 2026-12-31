"""Checks C1-C8 on layer 2 (docs/design/extraction.md section 4).

Each check compares a document with itself and flags a mismatch. None of
them fixes anything. Comparing the payslip with the roster is the verdict's
job, since that mismatch is exactly what an underpayment looks like.

`passed` is True, False, or None when the values it needs weren't read.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from award_agent.extraction.models import ExtractedInputs, ExtractedShift, Got, State
from award_agent.rules.models import Frozen
from award_agent.synthetic.models import HOUR_KINDS, PERIOD_DAYS
from award_agent.synthetic.payslip import round_line


class CheckResult(Frozen):
    code: str
    passed: bool | None
    blocking: bool
    detail: str = ""


def _result(
    code: str, failures: list[str], skipped: bool, *, blocking: bool = True
) -> CheckResult:
    if failures:
        return CheckResult(
            code=code, passed=False, blocking=blocking, detail="; ".join(failures)
        )
    if skipped:
        return CheckResult(
            code=code, passed=None, blocking=blocking, detail="values not read"
        )
    return CheckResult(code=code, passed=True, blocking=blocking)


def _span(
    on: date,
    start: time,
    finish: time,
    break_start: time | None,
    break_end: time | None,
):
    """The shift and its break as datetimes. A finish at or before the start
    is the next day (as rules.models.Shift); a break that starts before the
    shift does is taken to be after midnight, and an end at or before its
    start is the next day."""
    begin = datetime.combine(on, start)
    end = datetime.combine(on, finish)
    if end <= begin:
        end += timedelta(days=1)
    if break_start is None or break_end is None:
        return begin, end, None, None
    b0 = datetime.combine(on, break_start)
    if b0 < begin:
        b0 += timedelta(days=1)
    b1 = datetime.combine(b0.date(), break_end)
    if b1 <= b0:
        b1 += timedelta(days=1)
    return begin, end, b0, b1


def worked_minutes(
    on: date,
    start: time,
    finish: time,
    break_start: time | None,
    break_end: time | None,
) -> int:
    """Start to finish, less the break; a finish at or before the start is
    the next day (as rules.models.Shift)."""
    begin, end, b0, b1 = _span(on, start, finish, break_start, break_end)
    minutes = int((end - begin).total_seconds()) // 60
    if b0 is not None:
        minutes -= int((b1 - b0).total_seconds()) // 60
    return minutes


def shift_times(shift: ExtractedShift):
    """(date, start, finish, break start, break end), or None if any needed
    value wasn't read. A break that isn't shown means there is no break."""
    if not (shift.date.present and shift.start.present and shift.finish.present):
        return None
    b0, b1 = shift.meal_break_start, shift.meal_break_end
    if b0.present and b1.present:
        breaks = (b0.value, b1.value)
    elif b0.state is State.NOT_SHOWN and b1.state is State.NOT_SHOWN:
        breaks = (None, None)
    else:
        return None
    return (shift.date.value, shift.start.value, shift.finish.value, *breaks)


def _c1(x: ExtractedInputs) -> CheckResult:
    amounts = [ln.amount for ln in x.lines]
    if not x.gross.present or not all(a.present for a in amounts):
        return _result("C1", [], True)
    total = sum((a.value for a in amounts), Decimal("0.00"))
    failures = (
        []
        if total == x.gross.value
        else [f"lines add up to {total}, gross is {x.gross.value}"]
    )
    return _result("C1", failures, False)


def _c2(x: ExtractedInputs) -> CheckResult:
    failures, skipped = [], False
    for ln in x.lines:  # merged lines only: a loading line is never checked alone
        if not (ln.quantity.present and ln.rate.present and ln.amount.present):
            skipped = True
            continue
        if ln.kind in HOUR_KINDS:
            want = round_line(Decimal(ln.quantity.value) * ln.rate.value / 60)
        else:
            want = round_line(ln.quantity.value * ln.rate.value)
        if want != ln.amount.value:
            failures.append(
                f"{ln.kind.value}: {ln.quantity.source} x {ln.rate.source} is {want}, "
                f"printed {ln.amount.source}"
            )
    return _result("C2", failures, skipped)


def _is_month(start: date, end: date) -> bool:
    """A month from `start`: a calendar month (1 to 31 December), or from a
    day to the day before it in the next month (20 November to 19 December)."""
    after = end + timedelta(days=1)
    months = (after.year - start.year) * 12 + after.month - start.month
    return months == 1 and after.day == start.day


def monthly_period(x: ExtractedInputs) -> bool:
    """The payslip's dates make a monthly pay period, which cl. 19.1 allows by
    agreement and version 1 doesn't check (decision 44). Not if a weekly or
    fortnightly frequency is printed: then the dates and frequency disagree."""
    if not (x.period_start.present and x.period_end.present):
        return False
    if x.frequency.state is State.VALUE:
        return False
    return _is_month(x.period_start.value, x.period_end.value)


def _c3(x: ExtractedInputs) -> CheckResult:
    if not (x.period_start.present and x.period_end.present):
        return _result("C3", [], True)
    days = (x.period_end.value - x.period_start.value).days + 1
    failures = []
    if monthly_period(x):
        pass  # not wrong dates: can't check (decision 44)
    elif days not in (7, 14):
        failures.append(f"the pay period is {days} days")
    elif x.frequency.state is State.VALUE and PERIOD_DAYS[x.frequency.value] != days:
        failures.append(f"a {x.frequency.value.value} period of {days} days")
    return _result("C3", failures, False)


def _c4(x: ExtractedInputs) -> CheckResult:
    failures, skipped = [], False
    for s in x.roster:
        if s.hours_shown.state is State.NOT_SHOWN:
            continue
        times = shift_times(s)
        if times is None or not s.hours_shown.present:
            skipped = True
            continue
        worked = worked_minutes(*times)
        if worked != s.hours_shown.value:
            failures.append(
                f"{s.shift_id}: printed {s.hours_shown.source} h, times give {worked} min"
            )
    return _result("C4", failures, skipped)


def _same(a: Got, b: Got, what: str, failures: list[str]) -> None:
    if a.present and b.present and a.value != b.value:
        failures.append(f"{what}: payslip {a.source}, roster {b.source}")


def _c5(x: ExtractedInputs) -> CheckResult:
    failures, skipped = [], False
    if x.period_start.present and x.period_end.present:
        for s in x.roster:
            if not s.date.present:
                skipped = True
            elif not x.period_start.value <= s.date.value <= x.period_end.value:
                failures.append(
                    f"{s.shift_id} on {s.date.value} is outside the pay period"
                )
    else:
        skipped = True
    _same(x.period_start, x.roster_period_start, "period start", failures)
    _same(x.period_end, x.roster_period_end, "period end", failures)
    _same(x.employee_code, x.roster_employee_code, "employee code", failures)
    _same(x.classification, x.roster_classification, "classification", failures)
    return _result("C5", failures, skipped)


def _c6(x: ExtractedInputs) -> CheckResult:
    failures = [p.detail for p in x.problems]
    skipped = False
    if x.other_lines:
        amounts = [ln.amount for ln in x.lines]
        if x.gross.present and all(a.present for a in amounts):
            total = sum((a.value for a in amounts), Decimal("0.00"))
            if total != x.gross.value:
                labels = ", ".join(repr(o.label) for o in x.other_lines)
                failures.append(f"gross may include lines of an unknown kind: {labels}")
        else:
            skipped = True
    return _result("C6", failures, skipped)


def _places(value: Decimal) -> int:
    return max(0, -value.as_tuple().exponent)


def _c7(x: ExtractedInputs) -> CheckResult:
    failures = []
    for ln in x.lines:
        if ln.rate.present and _places(ln.rate.value) > 4:
            failures.append(f"{ln.kind.value} rate {ln.rate.source}")
        if ln.amount.present and _places(ln.amount.value) != 2:
            failures.append(f"{ln.kind.value} amount {ln.amount.source}")
    if x.gross.present and _places(x.gross.value) != 2:
        failures.append(f"gross {x.gross.source}")
    return _result("C7", failures, False, blocking=False)


def _c8(x: ExtractedInputs) -> CheckResult:
    """Each meal break lies inside its own shift. A break copied onto the
    wrong row usually lands outside its new shift; unlike C4, this works on
    rosters that print no per-shift hours."""
    failures, skipped = [], False
    for s in x.roster:
        times = shift_times(s)
        if times is None:
            skipped = True
            continue
        begin, end, b0, b1 = _span(*times)
        if b0 is not None and not (begin <= b0 and b1 <= end):
            failures.append(
                f"{s.shift_id}: break {s.meal_break_start.source}–"
                f"{s.meal_break_end.source} is outside {s.start.source}–{s.finish.source}"
            )
    return _result("C8", failures, skipped)


def run_checks(x: ExtractedInputs) -> tuple[CheckResult, ...]:
    return tuple(check(x) for check in (_c1, _c2, _c3, _c4, _c5, _c6, _c7, _c8))


def blocking_failures(results: tuple[CheckResult, ...]) -> list[CheckResult]:
    return [r for r in results if r.blocking and r.passed is False]
