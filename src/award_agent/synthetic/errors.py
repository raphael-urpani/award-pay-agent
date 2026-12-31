"""Error planters: one pure function per error type (design section 2).

Each takes a correct case and returns (payslip with that one error, the
PlantedError with its exact dollar_effect). The payslip only changes; the
roster stays the ground truth. dollar_effect is the correct gross minus the
gross with the error, after each line is rounded once (section 4.3), and it
must be at least $0.05.

Rates come from the rate book (never worked out here); the random choices
come from the random.Random passed in.
"""

from collections.abc import Callable, Sequence
from datetime import date
from decimal import Decimal
from random import Random

from award_agent.rules.models import (
    AdditionKind,
    DayKind,
    EmploymentType,
    Level,
    ResultStatus,
)
from award_agent.rules.rates import RateBook
from award_agent.synthetic.models import (
    HOUR_KINDS,
    LINE_ORDER,
    Case,
    ErrorType,
    LineKind,
    Payslip,
    PlantedError,
    ShiftAnswer,
    Verdict,
)
from award_agent.synthetic.payslip import (
    ADDITION_LINE,
    DAY_KIND_LINE,
    LedgerLine,
    ledger_from_answers,
    payslip_from_ledger,
)

MIN_DOLLAR_EFFECT = Decimal("0.05")  # design section 2

HOURS_STEP = 15  # minutes (design section 2, decision 14 in section 12)
HOURS_MAX_REMOVED = 120
HOURS_MIN_LEFT = 60
HOURS_MIN_SHIFT = 75  # "any calculable shift longer than 75 minutes"

LINE_DAY_KIND = {line: kind for kind, line in DAY_KIND_LINE.items()}
LEVELS = tuple(Level)

Planted = tuple[Payslip, PlantedError]
Planter = Callable[..., Planted]


class ErrorNotApplicableError(ValueError):
    """This error can't be planted in this case."""


# --- Helpers ---------------------------------------------------------------------


def _require_correct(case: Case) -> None:
    if case.answer.expected_verdict is not Verdict.CORRECT:
        raise ErrorNotApplicableError("errors are only planted in a correct case")


def _answers(case: Case) -> tuple[ShiftAnswer, ...]:
    return case.answer.shifts


def _shift_date(case: Case, shift_id: str) -> date:
    return next(s.date for s in case.roster.shifts if s.shift_id == shift_id)


def _rate(
    rate_book: RateBook,
    employment_type: EmploymentType,
    level: Level,
    day_kind: DayKind,
    on: date,
) -> Decimal:
    found = rate_book.hourly_rate(employment_type, level, day_kind, on)
    if found is None:
        raise ErrorNotApplicableError(
            f"no rate for {employment_type.value} {level.value} {day_kind.value} on {on}"
        )
    return found.hourly


def _own_rate(case: Case, rate_book: RateBook, kind: LineKind, on: date) -> Decimal:
    """The rate book's rate for this employee and line; checked against the
    payslip, so a planter never works from a rate the payslip doesn't use."""
    emp = case.employee
    found = _rate(rate_book, emp.employment_type, emp.level, LINE_DAY_KIND[kind], on)
    line = case.payslip.line(kind)
    if line is not None and line.rate != found:
        raise ValueError(
            f"{kind.value} rate {line.rate} differs from rate book {found}"
        )
    return found


def _choose(rng: Random, options: Sequence, shift_id: str | None, what: str):
    """One option, chosen by rng, or the one for shift_id."""
    if shift_id is not None:
        options = [o for o in options if o[0] == shift_id]
    if not options:
        raise ErrorNotApplicableError(f"no shift is eligible for {what}")
    return options[rng.randrange(len(options))]


def _finish(
    case: Case,
    error_type: ErrorType,
    ledger: dict[LineKind, LedgerLine],
    shift_ids: Sequence[str],
) -> Planted:
    wrong = payslip_from_ledger(case.employee, case.employer, case.pay_period, ledger)
    before = {ln.kind: ln for ln in case.payslip.lines}
    after = {ln.kind: ln for ln in wrong.lines}
    changed = tuple(k for k in LINE_ORDER if before.get(k) != after.get(k))
    effect = case.payslip.gross - wrong.gross
    if effect < MIN_DOLLAR_EFFECT:
        raise ErrorNotApplicableError(
            f"{error_type.value} would change gross by {effect}, "
            f"less than {MIN_DOLLAR_EFFECT}"
        )
    return wrong, PlantedError(
        error_type=error_type,
        shift_ids=tuple(sorted(shift_ids)),
        payslip_lines=changed,
        dollar_effect=effect,
    )


def _move_to_ordinary(
    case: Case,
    rate_book: RateBook,
    rng: Random,
    shift_id: str | None,
    day_kinds: set[DayKind],
    error_type: ErrorType,
) -> Planted:
    """Move one shift's minutes on the given day kinds to the ordinary line."""
    _require_correct(case)
    options = [
        (a.shift_id, sum(pl.minutes for pl in a.pay_lines if pl.day_kind in day_kinds))
        for a in _answers(case)
    ]
    options = [o for o in options if o[1] > 0]
    chosen, _ = _choose(rng, options, shift_id, error_type.value)

    on = _shift_date(case, chosen)
    ledger = dict(ledger_from_answers(_answers(case)))
    weekday = _own_rate(case, rate_book, LineKind.ORDINARY, on)
    answer = next(a for a in _answers(case) if a.shift_id == chosen)
    for pl in answer.pay_lines:
        if pl.day_kind not in day_kinds:
            continue
        kind = DAY_KIND_LINE[pl.day_kind]
        ledger[kind] = ledger[kind].model_copy(
            update={"quantity": ledger[kind].quantity - pl.minutes}
        )
        ordinary = ledger.get(LineKind.ORDINARY, LedgerLine(quantity=0, rate=weekday))
        ledger[LineKind.ORDINARY] = ordinary.model_copy(
            update={"quantity": ordinary.quantity + pl.minutes}
        )
    return _finish(case, error_type, ledger, [chosen])


def _replace_rates(
    case: Case,
    rate_book: RateBook,
    employment_type: EmploymentType,
    level: Level,
    error_type: ErrorType,
) -> Planted:
    """Every hours line paid at another employee type's or level's rate.
    Additions are flat amounts and don't change (design section 2)."""
    on = case.pay_period.start
    ledger = dict(ledger_from_answers(_answers(case)))
    changed_kinds = set()
    for kind in HOUR_KINDS:
        if kind not in ledger:
            continue
        _own_rate(case, rate_book, kind, on)
        new = _rate(rate_book, employment_type, level, LINE_DAY_KIND[kind], on)
        if new != ledger[kind].rate:
            changed_kinds.add(LINE_DAY_KIND[kind])
            ledger[kind] = ledger[kind].model_copy(update={"rate": new})
    shift_ids = [
        a.shift_id
        for a in _answers(case)
        if any(pl.day_kind in changed_kinds for pl in a.pay_lines)
    ]
    if not shift_ids:
        raise ErrorNotApplicableError(f"{error_type.value} changes no line")
    return _finish(case, error_type, ledger, shift_ids)


# --- The six planters ----------------------------------------------------------------


def plant_weekend_at_ordinary(
    case: Case, rate_book: RateBook, rng: Random, shift_id: str | None = None
) -> Planted:
    """One Saturday or Sunday shift paid at the weekday ordinary rate."""
    return _move_to_ordinary(
        case,
        rate_book,
        rng,
        shift_id,
        {DayKind.SATURDAY, DayKind.SUNDAY},
        ErrorType.WEEKEND_AT_ORDINARY,
    )


def plant_wrong_level(
    case: Case, rate_book: RateBook, rng: Random, shift_id: str | None = None
) -> Planted:
    """The whole payslip at the rates for one level below. Never Introductory."""
    _require_correct(case)
    level = case.employee.level
    if level is Level.INTRODUCTORY:
        raise ErrorNotApplicableError(
            "wrong_level never applies to Introductory: there is no lower level"
        )
    lower = LEVELS[LEVELS.index(level) - 1]
    return _replace_rates(
        case, rate_book, case.employee.employment_type, lower, ErrorType.WRONG_LEVEL
    )


def plant_casual_loading_missing(
    case: Case, rate_book: RateBook, rng: Random, shift_id: str | None = None
) -> Planted:
    """A casual paid the full-time/part-time rate for each day kind."""
    _require_correct(case)
    if case.employee.employment_type is not EmploymentType.CASUAL:
        raise ErrorNotApplicableError("casual_loading_missing needs a casual employee")
    try:
        return _replace_rates(
            case,
            rate_book,
            EmploymentType.FULL_TIME,
            case.employee.level,
            ErrorType.CASUAL_LOADING_MISSING,
        )
    except ErrorNotApplicableError as err:
        if "changes no line" not in str(err):
            raise
        raise ErrorNotApplicableError(
            "casual_loading_missing changes nothing here: casual and full-time/"
            "part-time Sunday rates are the same for Introductory to Level 2, and "
            "this case only has such Sunday work"
        ) from err


def plant_public_holiday_as_ordinary(
    case: Case, rate_book: RateBook, rng: Random, shift_id: str | None = None
) -> Planted:
    """One public holiday shift paid at the weekday ordinary rate."""
    return _move_to_ordinary(
        case,
        rate_book,
        rng,
        shift_id,
        {DayKind.PUBLIC_HOLIDAY},
        ErrorType.PUBLIC_HOLIDAY_AS_ORDINARY,
    )


def plant_addition_missing(
    case: Case, rate_book: RateBook, rng: Random, shift_id: str | None = None
) -> Planted:
    """All late-night (or all early-morning) additions for one shift left off."""
    _require_correct(case)
    options = []
    for a in _answers(case):
        for kind in (AdditionKind.LATE_NIGHT, AdditionKind.EARLY_MORNING):
            count = sum(add.count for add in a.additions if add.kind is kind)
            if count:
                options.append((a.shift_id, ADDITION_LINE[kind], count))
    chosen, kind, count = _choose(rng, options, shift_id, "addition_missing")
    ledger = dict(ledger_from_answers(_answers(case)))
    ledger[kind] = ledger[kind].model_copy(
        update={"quantity": ledger[kind].quantity - count}
    )
    return _finish(case, ErrorType.ADDITION_MISSING, ledger, [chosen])


def plant_hours_underpaid(
    case: Case, rate_book: RateBook, rng: Random, shift_id: str | None = None
) -> Planted:
    """One shift paid for 15 to 120 fewer minutes (15-minute steps) on one of
    its payslip lines, leaving it at least 60 minutes."""
    _require_correct(case)
    options = []
    for a in _answers(case):
        if a.status is not ResultStatus.CALCULATE:
            continue
        total = sum(pl.minutes for pl in a.pay_lines)
        if total <= HOURS_MIN_SHIFT:
            continue
        per_kind: dict[LineKind, int] = {}
        for pl in a.pay_lines:
            kind = DAY_KIND_LINE[pl.day_kind]
            per_kind[kind] = per_kind.get(kind, 0) + pl.minutes
        for kind in LINE_ORDER:
            if kind not in per_kind:
                continue
            most = min(HOURS_MAX_REMOVED, per_kind[kind], total - HOURS_MIN_LEFT)
            steps = most // HOURS_STEP
            if steps >= 1:
                options.append((a.shift_id, kind, steps))
    chosen, kind, steps = _choose(rng, options, shift_id, "hours_underpaid")
    removed = HOURS_STEP * (1 + rng.randrange(steps))
    ledger = dict(ledger_from_answers(_answers(case)))
    ledger[kind] = ledger[kind].model_copy(
        update={"quantity": ledger[kind].quantity - removed}
    )
    return _finish(case, ErrorType.HOURS_UNDERPAID, ledger, [chosen])


PLANTERS: dict[ErrorType, Planter] = {
    ErrorType.WEEKEND_AT_ORDINARY: plant_weekend_at_ordinary,
    ErrorType.WRONG_LEVEL: plant_wrong_level,
    ErrorType.CASUAL_LOADING_MISSING: plant_casual_loading_missing,
    ErrorType.PUBLIC_HOLIDAY_AS_ORDINARY: plant_public_holiday_as_ordinary,
    ErrorType.ADDITION_MISSING: plant_addition_missing,
    ErrorType.HOURS_UNDERPAID: plant_hours_underpaid,
}


# --- Two errors ------------------------------------------------------------------


def combine_errors(
    case: Case, planted: Sequence[Planted]
) -> tuple[Payslip, tuple[PlantedError, ...]]:
    """Two errors in one payslip (design section 2).

    They must be of different types, on different shifts, and change
    different payslip lines. Each line is then rounded independently, so the
    effects add up exactly.
    """
    _require_correct(case)
    if len(planted) != 2:
        raise ErrorNotApplicableError("combine exactly two errors")
    (_, a), (_, b) = planted
    if a.error_type is b.error_type:
        raise ErrorNotApplicableError("two errors must be of different types")
    if set(a.shift_ids) & set(b.shift_ids):
        raise ErrorNotApplicableError("two errors must be on different shifts")
    if set(a.payslip_lines) & set(b.payslip_lines):
        raise ErrorNotApplicableError(
            "two errors must change different payslip lines, so line rounding "
            "can't stop their effects adding up exactly"
        )
    lines = {ln.kind: ln for ln in case.payslip.lines}
    for wrong, error in planted:
        for kind in error.payslip_lines:
            line = wrong.line(kind)
            if line is None:
                lines.pop(kind, None)
            else:
                lines[kind] = line
    ordered = tuple(lines[k] for k in LINE_ORDER if k in lines)
    payslip = case.payslip.model_copy(
        update={
            "lines": ordered,
            "gross": sum((ln.amount for ln in ordered), Decimal("0.00")),
        }
    )
    payslip = Payslip.model_validate(payslip.model_dump())
    return payslip, (a, b)
