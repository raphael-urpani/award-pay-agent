"""Generate a synthetic set (docs/design/synthetic-data.md sections 5, 6, 11.1).

Every case starts from a plan that fixes its verdict, error types or can't-
check kind, and what its roster must contain. Plans are made so the set hits
the design's mix exactly, then shuffled by the seeded generator. For each
plan the generator draws an employee, a pay period and a roster from the
section 11.1 ranges, prices it with the engine, and plants the errors. A
draw that fails any check is drawn again, never kept.

All randomness comes from one random.Random(seed). Nothing reads the clock.
"""

import argparse
import hashlib
import json
import os
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from random import Random

from award_agent.rules.additions import count_additions
from award_agent.rules.holidays import (
    HolidayCalendar,
    HolidayStatus,
    load_public_holidays,
)
from award_agent.rules.models import (
    CantCheckCode,
    DayKind,
    EmploymentType,
    Level,
    ResultStatus,
)
from award_agent.rules.rates import MAPD_2026_COVERAGE_END, RateBook, load_rate_book
from award_agent.rules.segments import split_shift
from award_agent.synthetic.errors import (
    PLANTERS,
    ErrorNotApplicableError,
    combine_errors,
)
from award_agent.synthetic.models import (
    ADDITION_KINDS,
    GENERATOR_VERSION,
    Answer,
    Case,
    Employee,
    Employer,
    ErrorType,
    Frequency,
    LineKind,
    Meta,
    PayPeriod,
    Payslip,
    Roster,
    RosterShift,
    Verdict,
)
from award_agent.synthetic.payslip import (
    ADDITION_LINE,
    DAY_KIND_LINE,
    LedgerLine,
    build_correct_case,
    payslip_from_ledger,
    price_roster,
    with_planted_errors,
)
from award_agent.synthetic.roster import check_roster

REPO_ROOT = Path(__file__).resolve().parents[3]

DEV_SEED = 20261218  # design section 6; the held-out seed is never in the code
SETS = ("dev", "heldout")
SET_PREFIX = {"dev": "DEV", "heldout": "HO"}
DEFAULT_COUNT = {"dev": 200, "heldout": 50}
DEFAULT_OUT = {"dev": Path("data/synthetic/dev"), "heldout": Path("evals/heldout")}
INPUT_FILES = {
    "rates": Path("data/mapd_api/ma000119_penalty_rates_2026.csv"),  # decision 55
    "additions": Path("data/mapd_api/ma000119_additions_2026.csv"),
    "holidays": Path("data/processed/victorian_public_holidays_2019_2028.ics"),
}

# --- The mix (design section 5) ------------------------------------------------

CORRECT_SHARE = 0.35
CANT_CHECK_SHARE = 0.10
TWO_ERROR_SHARE = 0.15  # of underpaid cases
# Two-error pairs whose payslip lines can't overlap (stage 4a rule).
PAIRS = (
    (ErrorType.WEEKEND_AT_ORDINARY, ErrorType.ADDITION_MISSING),
    (ErrorType.PUBLIC_HOLIDAY_AS_ORDINARY, ErrorType.ADDITION_MISSING),
    (ErrorType.HOURS_UNDERPAID, ErrorType.PUBLIC_HOLIDAY_AS_ORDINARY),
    (ErrorType.HOURS_UNDERPAID, ErrorType.WEEKEND_AT_ORDINARY),
)
CANT_CHECK_KINDS = (
    CantCheckCode.NO_RATES_FOR_DATE,  # decision 16
    CantCheckCode.RATE_CHANGE_PAY_PERIOD,  # decision 20
    CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED,  # decision 19
)

# --- Dates (section 1.1; section 12 question 12) ---------------------------------

CALC_START = date(2026, 8, 3)
CALC_END = date(2027, 6, 30)
JULY_2026_STARTS = (
    date(2026, 7, 6),
    date(2026, 7, 13),
    date(2026, 7, 20),
)  # decision 20
AFTER_RATES_FIRST = MAPD_2026_COVERAGE_END + timedelta(days=5)  # Monday 2027-07-05
AFTER_RATES_LAST = date(2027, 8, 16)  # before September (decision 7 placeholders)

# --- Section 11.1 ranges, in quarter hours ----------------------------------------

QUARTER = 15
SHIFT_QUARTERS = {
    EmploymentType.FULL_TIME: (24, 38),  # 6 to 9.5 h
    EmploymentType.PART_TIME: (12, 38),  # 3 to 9.5 h
    EmploymentType.CASUAL: (12, 38),
}
WEEK_QUARTERS = {
    EmploymentType.FULL_TIME: (152, 152),  # exactly 38 h
    EmploymentType.PART_TIME: (32, 120),  # 8 to 30 h
    EmploymentType.CASUAL: (24, 140),  # 6 to 35 h
}
PUBLIC_HOLIDAY_QUARTERS = {
    EmploymentType.FULL_TIME: 24,
    EmploymentType.PART_TIME: 16,  # at least 4 h
    EmploymentType.CASUAL: 12,
}
DAYS_A_WEEK = {
    EmploymentType.FULL_TIME: (4, 5),
    EmploymentType.PART_TIME: (2, 5),
    EmploymentType.CASUAL: (1, 5),
}
BREAK_FROM_QUARTERS = 20  # 5 h paid or more: a 30-minute break (option B)
BREAK_MINUTES = 30
MIN_REST = timedelta(hours=10)  # cl. 15.1(e), full-time and part-time

# Shift patterns: (first start, last start, weight). Starts 06:00 to 21:00.
PATTERNS = {
    "morning": (time(6, 0), time(10, 0), 3),
    "day": (time(10, 0), time(13, 0), 3),
    "evening": (time(16, 0), time(19, 0), 2),
    "late": (time(19, 0), time(21, 0), 1),
}
NIGHT_START, NIGHT_END = time(22, 0), time(6, 0)

MAX_ATTEMPTS = 500


# --- Plans ----------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    verdict: Verdict
    errors: tuple[ErrorType, ...] = ()
    cant_check: CantCheckCode | None = None
    # A correct case in a pay period starting 6, 13 or 20 July 2026: the
    # period itself settles the new rates (decision 45). It takes the slot
    # decision 20's can't-check cases had, so the seeded draws don't move.
    july_new_rates: bool = False
    needs_ph: bool = False
    weekend_days: int = 0  # 1: a Saturday or Sunday shift; 2: both
    needs_late: bool = False  # a weekday shift past 22:00
    needs_midnight: bool = False
    employment_type: EmploymentType = EmploymentType.CASUAL
    level: Level = Level.LEVEL_1
    frequency: Frequency = Frequency.WEEKLY


def _needs(errors: Sequence[ErrorType]) -> dict:
    needs: dict = {}
    if ErrorType.WEEKEND_AT_ORDINARY in errors:
        needs["weekend_days"] = 1
    if ErrorType.PUBLIC_HOLIDAY_AS_ORDINARY in errors:
        needs["needs_ph"] = True
    if ErrorType.ADDITION_MISSING in errors:
        needs["needs_late"] = True
    if ErrorType.HOURS_UNDERPAID in errors and len(errors) == 2:
        # The second error must change a different line: a weekend line.
        other = errors[0] if errors[1] is ErrorType.HOURS_UNDERPAID else errors[1]
        needs["weekend_days"] = 2 if other is ErrorType.WEEKEND_AT_ORDINARY else 1
    return needs


def _least_used(rng: Random, counts: Counter, allowed: Sequence):
    low = min(counts[a] for a in allowed)
    choice = rng.choice([a for a in allowed if counts[a] == low])
    counts[choice] += 1
    return choice


def make_plans(count: int, rng: Random) -> list[Plan]:
    """Plans for a whole set, hitting the design's mix, in shuffled order."""
    n_cant = round(count * CANT_CHECK_SHARE)
    n_correct = round(count * CORRECT_SHARE)
    n_under = count - n_cant - n_correct
    n_pairs = round(n_under * TWO_ERROR_SHARE)

    plans: list[Plan] = []
    for i in range(n_correct):
        plans.append(
            Plan(
                verdict=Verdict.CORRECT,
                needs_ph=i % 2 == 0,
                needs_midnight=i % 3 == 0,
                needs_late=i % 5 == 0,
            )
        )

    error_counts: Counter = Counter()
    pairs = [PAIRS[i % len(PAIRS)] for i in range(n_pairs)]
    for pair in pairs:
        error_counts.update(pair)
    singles = []
    for _ in range(n_under - n_pairs):
        # The type used least so far (ties in ErrorType order).
        error_type = min(
            ErrorType, key=lambda e: (error_counts[e], list(ErrorType).index(e))
        )
        error_counts[error_type] += 1
        singles.append((error_type,))
    for n, errors in enumerate([*singles, *pairs]):
        needs = _needs(errors)
        if errors == (ErrorType.ADDITION_MISSING,) and n % 2 == 0:
            needs["needs_midnight"] = True  # early-morning additions too
        plans.append(Plan(verdict=Verdict.UNDERPAID, errors=tuple(errors), **needs))

    for i in range(n_cant):
        kind = CANT_CHECK_KINDS[i % len(CANT_CHECK_KINDS)]
        if kind is CantCheckCode.RATE_CHANGE_PAY_PERIOD:
            plans.append(Plan(verdict=Verdict.CORRECT, july_new_rates=True))
            continue
        plans.append(
            Plan(
                verdict=Verdict.CANT_CHECK,
                cant_check=kind,
                needs_ph=kind is CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED,
            )
        )

    types: Counter = Counter()
    levels: Counter = Counter()
    frequencies: Counter = Counter()
    balanced = []
    for plan in plans:
        allowed_types = (
            [EmploymentType.CASUAL]
            if ErrorType.CASUAL_LOADING_MISSING in plan.errors
            else list(EmploymentType)
        )
        allowed_levels = [
            lv
            for lv in Level
            if not (lv is Level.INTRODUCTORY and ErrorType.WRONG_LEVEL in plan.errors)
        ]
        balanced.append(
            replace(
                plan,
                employment_type=_least_used(rng, types, allowed_types),
                level=_least_used(rng, levels, allowed_levels),
                frequency=_least_used(rng, frequencies, list(Frequency)),
            )
        )
    rng.shuffle(balanced)
    return balanced


# --- Pay periods ------------------------------------------------------------------


def _mondays(first: date, last: date) -> list[date]:
    day = first + timedelta(days=(7 - first.weekday()) % 7)
    out = []
    while day <= last:
        out.append(day)
        day += timedelta(days=7)
    return out


def _holidays(calendar: HolidayCalendar, first: date, last: date) -> list[date]:
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    return [d for d in days if calendar.status(d) is HolidayStatus.HOLIDAY]


def _weekday_holidays(calendar: HolidayCalendar, first: date, last: date) -> list[date]:
    return [d for d in _holidays(calendar, first, last) if d.weekday() < 5]


def draw_period(plan: Plan, rng: Random, calendar: HolidayCalendar) -> PayPeriod:
    length = timedelta(days=7 if plan.frequency is Frequency.WEEKLY else 14)
    last_day = length - timedelta(days=1)
    if plan.cant_check is CantCheckCode.NO_RATES_FOR_DATE:
        starts = _mondays(AFTER_RATES_FIRST, AFTER_RATES_LAST)
    elif plan.july_new_rates:
        starts = list(JULY_2026_STARTS)
    else:
        starts = _mondays(CALC_START, CALC_END - last_day)
        if plan.cant_check is CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED:
            starts = [s for s in starts if _weekday_holidays(calendar, s, s + last_day)]
        elif plan.needs_ph:
            starts = [s for s in starts if _holidays(calendar, s, s + last_day)]
    start = rng.choice(starts)
    end = start + last_day
    return PayPeriod(
        start=start, end=end, frequency=plan.frequency, pay_date=end + timedelta(days=3)
    )


# --- Rosters --------------------------------------------------------------------


@dataclass(frozen=True)
class Day:
    on: date
    quarters: int
    late: bool = False  # must work past 22:00, not past midnight
    midnight: bool = False  # must cross midnight
    no_night: bool = False  # must finish by 22:00 (decision 19, or no rates)


def _week_quarters(
    kind: EmploymentType, dates: Sequence[date], minimum: dict[date, int], rng: Random
) -> list[int] | None:
    """Paid quarter hours for each date, inside the section 11.1 ranges."""
    low, high = SHIFT_QUARTERS[kind]
    w_low, w_high = WEEK_QUARTERS[kind]
    for _ in range(50):
        quarters = [max(low, minimum.get(d, 0)) for d in dates]
        if kind is EmploymentType.FULL_TIME:
            spare = w_low - sum(quarters)
            room = [high - q for q in quarters]
            if spare < 0 or spare > sum(room):
                return None
            while spare:
                i = rng.randrange(len(quarters))
                if room[i]:
                    quarters[i] += 1
                    room[i] -= 1
                    spare -= 1
            return quarters
        quarters = [rng.randint(q, high) for q in quarters]
        if w_low <= sum(quarters) <= w_high:
            return quarters
    return None


def _plan_days(
    plan: Plan,
    period: PayPeriod,
    kind: EmploymentType,
    rng: Random,
    calendar: HolidayCalendar,
) -> list[Day] | None:
    holidays = set(_holidays(calendar, period.start, period.end))
    weekday_holidays = {d for d in holidays if d.weekday() < 5}
    ph_choices = sorted(
        weekday_holidays
        if plan.cant_check is CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED
        else holidays
    )
    ph_day = rng.choice(ph_choices) if plan.needs_ph and ph_choices else None
    if plan.needs_ph and ph_day is None:
        return None
    feature_week = next(
        (i for i, (a, b) in enumerate(period.weeks) if ph_day and a <= ph_day <= b), 0
    )

    days: list[Day] = []
    for index, (first, last) in enumerate(period.weeks):
        week = [first + timedelta(days=n) for n in range(7)]
        forced: dict[date, dict] = {}
        if index == feature_week:
            if ph_day is not None:
                forced[ph_day] = {
                    "late": plan.cant_check is CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED
                }
            weekend = [d for d in week if d.weekday() >= 5 and d not in holidays]
            if plan.weekend_days:
                if plan.weekend_days == 2 and len(weekend) < 2:
                    return None
                if not weekend:
                    return None
                picked = weekend if plan.weekend_days == 2 else [rng.choice(weekend)]
                for d in picked:
                    forced.setdefault(d, {})
            if plan.needs_late or plan.needs_midnight:
                nights = [
                    d
                    for d in week
                    if d.weekday() < 5
                    and d not in holidays
                    and d + timedelta(days=1) not in holidays
                    and d < period.end
                    and d not in forced
                ]
                if not nights:
                    return None
                night = rng.choice(nights)
                forced[night] = {
                    "late": plan.needs_late and not plan.needs_midnight,
                    "midnight": plan.needs_midnight,
                }
        d_low, d_high = DAYS_A_WEEK[kind]
        n_days = rng.randint(max(d_low, len(forced)), d_high)
        if n_days < len(forced):
            return None
        others = [d for d in week if d not in forced]
        chosen = sorted([*forced, *rng.sample(others, n_days - len(forced))])
        minimum = {d: PUBLIC_HOLIDAY_QUARTERS[kind] for d in chosen if d in holidays}
        quarters = _week_quarters(kind, chosen, minimum, rng)
        if quarters is None:
            return None
        for d, q in zip(chosen, quarters, strict=True):
            flags = forced.get(d, {})
            no_night = plan.cant_check is CantCheckCode.NO_RATES_FOR_DATE or (
                d in weekday_holidays and not flags.get("late")
            )
            days.append(
                Day(
                    on=d,
                    quarters=q,
                    late=flags.get("late", False),
                    midnight=flags.get("midnight", False),
                    no_night=no_night,
                )
            )
    return days


def _starts(names: Sequence[str]) -> list[time]:
    out = []
    for name in names:
        first, last, _ = PATTERNS[name]
        t = datetime.combine(date.min, first)
        while t.time() <= last:
            out.append(t.time())
            t += timedelta(minutes=QUARTER)
    return sorted(set(out))


def _pattern(rng: Random, day: Day) -> list[str]:
    if day.late or day.midnight:
        return ["evening", "late"]
    names = list(PATTERNS)
    weights = [PATTERNS[n][2] for n in names]
    return [rng.choices(names, weights=weights)[0]]


def _break(
    rng: Random, start: datetime, quarters: int
) -> tuple[datetime, datetime] | None:
    """Option B: after the first hour, ending within 5 h, at most 5 h after,
    outside 22:00-06:00 and not across midnight (section 11.2)."""
    if quarters < BREAK_FROM_QUARTERS:
        return None
    options = []
    for before in range(max(4, quarters - 20), min(18, quarters) + 1):
        b_start = start + timedelta(minutes=QUARTER * before)
        b_end = b_start + timedelta(minutes=BREAK_MINUTES)
        if (
            b_start.date() == b_end.date()
            and b_start.time() >= NIGHT_END
            and b_end.time() <= NIGHT_START
        ):
            options.append((b_start, b_end))
    return rng.choice(options) if options else None


def _fits(day: Day, start: datetime, end: datetime) -> bool:
    crosses = end.date() > start.date() and end.time() != time(0, 0)
    if day.midnight:
        return crosses
    if crosses:
        return False
    if day.late:
        return end.time() > NIGHT_START or end.time() == time(0, 0)
    if day.no_night:
        return end.time() <= NIGHT_START and end.date() == start.date()
    return True


def draw_roster(
    plan: Plan,
    period: PayPeriod,
    employee: Employee,
    case_id: str,
    rng: Random,
    calendar: HolidayCalendar,
) -> Roster | None:
    kind = employee.employment_type
    days = _plan_days(plan, period, kind, rng, calendar)
    if days is None:
        return None
    period_end = datetime.combine(period.end + timedelta(days=1), time(0, 0))
    rest = timedelta(0) if kind is EmploymentType.CASUAL else MIN_REST
    prev_end: datetime | None = None
    shifts = []
    for n, day in enumerate(days, start=1):
        starts = _starts(_pattern(rng, day))
        rng.shuffle(starts)
        placed = None
        for t in starts:
            start = datetime.combine(day.on, t)
            if prev_end is not None and start < prev_end + rest:
                continue
            paid = timedelta(minutes=QUARTER * day.quarters)
            meal = _break(rng, start, day.quarters)
            if day.quarters >= BREAK_FROM_QUARTERS and meal is None:
                continue
            end = (
                start
                + paid
                + (timedelta(minutes=BREAK_MINUTES) if meal else timedelta(0))
            )
            if end > period_end or not _fits(day, start, end):
                continue
            placed = (start, end, meal)
            break
        if placed is None:
            return None
        start, end, meal = placed
        prev_end = end
        shifts.append(
            RosterShift(
                shift_id=f"{case_id}-S{n:02d}",
                date=day.on,
                start=start.time(),
                finish=end.time(),
                meal_break_start=meal[0].time() if meal else None,
                meal_break_end=meal[1].time() if meal else None,
            )
        )
    return Roster(shifts=tuple(shifts))


# --- Cases ------------------------------------------------------------------------


def uncheckable_payslip(
    employee: Employee,
    employer: Employer,
    period: PayPeriod,
    roster: Roster,
    rate_book: RateBook,
    calendar: HolidayCalendar,
) -> Payslip:
    """What the employer paid in a can't-check case.

    The engine gives no answer for these shifts, so the payslip uses the
    loaded MAPD rates; for dates after the rates end, the last loaded rates
    (an employer who hasn't updated). The answer carries no expected pay.
    """
    minutes: Counter = Counter()
    counts: Counter = Counter()
    rates: dict[LineKind, set] = {}
    for rs in roster.shifts:
        segments = split_shift(rs.to_shift(employee, period), calendar)
        for seg in segments:
            if seg.day_kind is None:
                raise ValueError(f"no day kind for {seg.date}")
            on = min(seg.date, rate_book.coverage_end)
            rate = rate_book.hourly_rate(
                employee.employment_type, employee.level, seg.day_kind, on
            )
            if rate is None:
                raise ValueError(f"no rate on {on}")
            kind = DAY_KIND_LINE[seg.day_kind]
            minutes[kind] += seg.minutes
            rates.setdefault(kind, set()).add(rate.hourly)
        for add in count_additions(segments, rate_book):
            kind = ADDITION_LINE[add.kind]
            counts[kind] += add.count
            rates.setdefault(kind, set()).add(add.amount_each)
    ledger = {}
    for kind, values in rates.items():
        if len(values) != 1:
            raise ValueError(f"{kind.value} has more than one rate")
        quantity = counts[kind] if kind in ADDITION_KINDS else minutes[kind]
        ledger[kind] = LedgerLine(quantity=quantity, rate=next(iter(values)))
    return payslip_from_ledger(employee, employer, period, ledger)


def _has_public_holiday(
    employee: Employee, period: PayPeriod, roster: Roster, calendar: HolidayCalendar
) -> bool:
    return any(
        seg.day_kind is DayKind.PUBLIC_HOLIDAY
        for rs in roster.shifts
        for seg in split_shift(rs.to_shift(employee, period), calendar)
    )


def _crosses_midnight(employee: Employee, period: PayPeriod, roster: Roster) -> bool:
    return any(
        len(rs.to_shift(employee, period).work_dates) > 1 for rs in roster.shifts
    )


def _tags(case: Case, plan: Plan, calendar: HolidayCalendar) -> tuple[str, ...]:
    tags = {
        f"verdict:{case.answer.expected_verdict.value}",
        f"employment_type:{case.employee.employment_type.value}",
        f"level:{case.employee.level.value}",
        f"frequency:{case.pay_period.frequency.value}",
    }
    tags |= {f"error:{e.error_type.value}" for e in case.answer.planted_errors}
    if len(case.answer.planted_errors) == 2:
        tags.add("two_errors")
    if plan.cant_check is not None:
        tags.add(f"cant_check:{plan.cant_check.value}")
    if plan.july_new_rates:
        tags.add("rate_change:period_from_1_july")
    if _has_public_holiday(case.employee, case.pay_period, case.roster, calendar):
        tags.add("has_public_holiday")
    if _crosses_midnight(case.employee, case.pay_period, case.roster):
        tags.add("has_midnight_crossing")
    shown = case.answer.expected_payslip or case.payslip
    if any(shown.line(k) for k in ADDITION_KINDS):
        tags.add("has_additions")
    return tuple(sorted(tags))


def _meets_needs(plan: Plan, case: Case, calendar: HolidayCalendar) -> bool:
    who = (case.employee, case.pay_period, case.roster)
    if plan.needs_ph and not _has_public_holiday(*who, calendar):
        return False
    return not (plan.needs_midnight and not _crosses_midnight(*who))


def _plant(case: Case, plan: Plan, rate_book: RateBook, rng: Random) -> Case:
    if len(plan.errors) == 1:
        wrong, error = PLANTERS[plan.errors[0]](case, rate_book, rng)
        return with_planted_errors(case, wrong, (error,))
    first, second = plan.errors
    a = PLANTERS[first](case, rate_book, rng)
    for _ in range(20):
        try:
            b = PLANTERS[second](case, rate_book, rng)
            wrong, errors = combine_errors(case, (a, b))
        except ErrorNotApplicableError:
            continue
        return with_planted_errors(case, wrong, errors)
    raise ErrorNotApplicableError(f"no compatible {second.value} for {first.value}")


def draw_case(
    plan: Plan,
    case_id: str,
    rng: Random,
    rate_book: RateBook,
    calendar: HolidayCalendar,
    meta: Meta,
) -> Case:
    """One case for a plan. Anything that fails a check is drawn again."""
    number = int(case_id[-4:])
    employee = Employee(
        code=f"EMP-{number:04d}", employment_type=plan.employment_type, level=plan.level
    )
    k = 1 + rng.randrange(12)
    employer = Employer(code=f"ER-{k:02d}", name=f"Synthetic Restaurant {k:02d}")
    for _ in range(MAX_ATTEMPTS):
        period = draw_period(plan, rng, calendar)
        roster = draw_roster(plan, period, employee, case_id, rng, calendar)
        if roster is None:
            continue
        if check_roster(employee, period, roster, rate_book, calendar):
            continue
        answers = price_roster(employee, period, roster, rate_book, calendar)
        uncheckable = [a for a in answers if a.status is ResultStatus.CANT_CHECK]
        try:
            if plan.cant_check is not None:
                codes = {code for a in uncheckable for code in a.reasons}
                if plan.cant_check not in codes:
                    continue
                payslip = uncheckable_payslip(
                    employee, employer, period, roster, rate_book, calendar
                )
                case = Case(
                    case_id=case_id,
                    employee=employee,
                    employer=employer,
                    pay_period=period,
                    roster=roster,
                    payslip=payslip,
                    answer=Answer(
                        expected_verdict=Verdict.CANT_CHECK,
                        shifts=answers,
                        expected_payslip=None,
                        expected_gross=None,
                        paid_gross=payslip.gross,
                        underpayment=None,
                    ),
                    meta=meta,
                )
            else:
                if uncheckable:
                    continue
                case = build_correct_case(
                    case_id=case_id,
                    employee=employee,
                    employer=employer,
                    pay_period=period,
                    roster=roster,
                    rate_book=rate_book,
                    calendar=calendar,
                    meta=meta,
                )
                if plan.errors:
                    case = _plant(case, plan, rate_book, rng)
        except ErrorNotApplicableError:
            continue
        if not _meets_needs(plan, case, calendar):
            continue
        return case.model_copy(
            update={
                "meta": meta.model_copy(update={"tags": _tags(case, plan, calendar)})
            }
        )
    raise RuntimeError(
        f"{case_id}: no valid case after {MAX_ATTEMPTS} attempts ({plan})"
    )


def generate_cases(
    set_name: str,
    seed: int,
    count: int,
    rate_book: RateBook,
    calendar: HolidayCalendar,
    input_names: dict[str, str] | None = None,
) -> list[Case]:
    if set_name not in SETS:
        raise ValueError(f"unknown set {set_name}")
    names = input_names or {k: v.as_posix() for k, v in INPUT_FILES.items()}
    meta = Meta(
        generator_version=GENERATOR_VERSION,
        seed=seed,
        rates_files=(names["rates"], names["additions"]),
        holidays_file=names["holidays"],
    )
    rng = Random(seed)
    plans = make_plans(count, rng)
    prefix = SET_PREFIX[set_name]
    return [
        draw_case(plan, f"{prefix}-{n:04d}", rng, rate_book, calendar, meta)
        for n, plan in enumerate(plans, start=1)
    ]


# --- Writing a set ----------------------------------------------------------------


def _json(data) -> bytes:
    return (
        json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def default_inputs(root: Path = REPO_ROOT) -> dict[str, Path]:
    return {k: root / v for k, v in INPUT_FILES.items()}


def mix(cases: Sequence[Case]) -> dict:
    """The mix actually produced, as counts (design section 5)."""

    def count(values, keys):
        c = Counter(values)
        return {k: c[k] for k in keys}

    return {
        "verdict": count(
            (c.answer.expected_verdict.value for c in cases), [v.value for v in Verdict]
        ),
        "error_type": count(
            (e.error_type.value for c in cases for e in c.answer.planted_errors),
            [e.value for e in ErrorType],
        ),
        "two_error_cases": sum(len(c.answer.planted_errors) == 2 for c in cases),
        "cant_check": count(
            (
                t.split(":", 1)[1]
                for c in cases
                for t in c.meta.tags
                if t.startswith("cant_check:")
            ),
            [k.value for k in CANT_CHECK_KINDS],
        ),
        "employment_type": count(
            (c.employee.employment_type.value for c in cases),
            [t.value for t in EmploymentType],
        ),
        "level": count(
            (c.employee.level.value for c in cases), [lv.value for lv in Level]
        ),
        "frequency": count(
            (c.pay_period.frequency.value for c in cases), [f.value for f in Frequency]
        ),
        "has_public_holiday": sum("has_public_holiday" in c.meta.tags for c in cases),
        "has_midnight_crossing": sum(
            "has_midnight_crossing" in c.meta.tags for c in cases
        ),
        "has_additions": sum("has_additions" in c.meta.tags for c in cases),
    }


def write_set(
    set_name: str,
    seed: int,
    count: int,
    out: Path,
    inputs: dict[str, Path],
    root: Path = REPO_ROOT,
) -> dict:
    """Write out/cases/<case_id>.json and out/manifest.json; return the manifest."""
    rate_book = load_rate_book(
        inputs["rates"], inputs["additions"], MAPD_2026_COVERAGE_END
    )
    calendar = load_public_holidays(inputs["holidays"])
    names = {
        k: Path(p).resolve().relative_to(root.resolve()).as_posix()
        for k, p in inputs.items()
    }
    cases = generate_cases(set_name, seed, count, rate_book, calendar, names)

    folder = Path(out) / "cases"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.json"):
        old.unlink()
    hashes = {}
    for case in cases:
        data = _json(case.model_dump(mode="json"))
        (folder / f"{case.case_id}.json").write_bytes(data)
        hashes[f"{case.case_id}.json"] = _sha(data)
    manifest = {
        "set": set_name,
        "seed": seed,
        "generator_version": GENERATOR_VERSION,
        "count": len(cases),
        "mix": mix(cases),
        "cases": hashes,
        "inputs": {
            names[k]: _sha(Path(p).read_bytes()) for k, p in sorted(inputs.items())
        },
    }
    (Path(out) / "manifest.json").write_bytes(_json(manifest))
    return json.loads(_json(manifest))


# --- Command line -----------------------------------------------------------------


@dataclass(frozen=True)
class Options:
    set_name: str
    seed: int
    count: int
    out: Path
    overwrite: bool


def _inside(path: Path, folder: Path) -> bool:
    """Pure path check: no file is opened or even looked up."""
    p = Path(os.path.normpath(os.path.abspath(path)))
    f = Path(os.path.normpath(os.path.abspath(folder)))
    return p == f or f in p.parents


def parse_options(argv: Sequence[str] | None = None) -> Options:
    parser = argparse.ArgumentParser(
        prog="generate_synthetic.py", description="Generate a synthetic case set."
    )
    parser.add_argument("--set", dest="set_name", choices=SETS, required=True)
    parser.add_argument("--seed", type=int, help="required for --set heldout")
    parser.add_argument("--count", type=int)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--overwrite", action="store_true", help="replace an existing held-out set"
    )
    args = parser.parse_args(argv)
    heldout_dir = REPO_ROOT / DEFAULT_OUT["heldout"]
    if args.set_name == "heldout":
        if args.seed is None:
            parser.error(
                "--set heldout needs --seed: the held-out seed is never in the code"
            )
        if args.seed == DEV_SEED:
            parser.error("--seed must differ from the dev seed")
    seed = DEV_SEED if args.seed is None else args.seed
    out = args.out if args.out is not None else REPO_ROOT / DEFAULT_OUT[args.set_name]
    if args.set_name == "dev" and _inside(out, heldout_dir):
        parser.error("the dev set can't be written into evals/heldout/")
    count = args.count if args.count is not None else DEFAULT_COUNT[args.set_name]
    if count < 1:
        parser.error("--count must be at least 1")
    return Options(args.set_name, seed, count, Path(out), args.overwrite)


def main(argv: Sequence[str] | None = None) -> int:
    options = parse_options(argv)
    if (
        options.set_name == "heldout"
        and (options.out / "manifest.json").exists()
        and not options.overwrite
    ):
        raise SystemExit(
            f"{options.out} already has a held-out set. Regenerating it resets the "
            "held-out baseline and needs a decision; pass --overwrite to replace it."
        )
    manifest = write_set(
        options.set_name, options.seed, options.count, options.out, default_inputs()
    )
    print(f"Wrote {manifest['count']} cases to {options.out}")
    print(json.dumps(manifest["mix"], indent=2))
    return 0
