"""Roster rules check (design section 11.1, option B in 11.2, decisions 25-28).

The engine checks pay, not rostering (decision 26). The generator must only
make rosters where the rules the engine doesn't implement (minimum
engagement, meal breaks, overtime) can't change the pay. This check enforces
the award's own limits; the generator draws from the stricter ranges in
section 11.1.
"""

from collections import defaultdict
from datetime import datetime, time, timedelta
from enum import StrEnum
from itertools import pairwise

from award_agent.rules.engine import check_shift
from award_agent.rules.holidays import HolidayCalendar
from award_agent.rules.models import (
    CantCheckCode,
    DayKind,
    EmploymentType,
    Frozen,
    Shift,
)
from award_agent.rules.rates import RateBook
from award_agent.rules.segments import split_shift
from award_agent.synthetic.models import Employee, PayPeriod, Roster

HOUR = 60

# Shortest paid shift (cl. 11.3, 10.7(b), 15.1(a)).
MIN_SHIFT = {
    EmploymentType.CASUAL: 2 * HOUR,
    EmploymentType.PART_TIME: 3 * HOUR,
    EmploymentType.FULL_TIME: 6 * HOUR,
}
MAX_SHIFT = 9 * HOUR + 30  # option B rules 2 and 3 (section 11.2)

# Option B (section 11.2).
BREAK_FROM = 5 * HOUR  # a shift with 5 h or more paid has a break (Table 2)
BREAK_LENGTH = 30
BREAK_NOT_BEFORE = HOUR  # after the first hour of work
MAX_BEFORE_BREAK = 4 * HOUR + 30  # break ends within the first 5 hours
MAX_AFTER_BREAK = 5 * HOUR  # cl. 16.7
WINDOW_START = time(22, 0)  # cl. 24.2: 22:00 to 06:00
WINDOW_END = time(6, 0)

MIN_REST = 10 * HOUR  # cl. 15.1(e), full-time and part-time
MAX_WORK_DAYS = 5  # 2 days off a week: cl. 10.7(c), section 11.1
WEEK = 38 * HOUR  # cl. 9, 10.13(b), 11.2(b)
PART_TIME_MIN_WEEK = 8 * HOUR  # cl. 10.2(a)
PUBLIC_HOLIDAY_MINIMUM = {  # cl. 24.4(a) and (b)
    EmploymentType.FULL_TIME: 4 * HOUR,
    EmploymentType.PART_TIME: 4 * HOUR,
    EmploymentType.CASUAL: 2 * HOUR,
}


class RuleCode(StrEnum):
    SHIFT_TOO_SHORT = "shift_too_short"
    SHIFT_TOO_LONG = "shift_too_long"
    MEAL_BREAK_MISSING = "meal_break_missing"
    MEAL_BREAK_NOT_NEEDED = "meal_break_not_needed"
    MEAL_BREAK_LENGTH = "meal_break_length"
    MEAL_BREAK_PLACEMENT = "meal_break_placement"
    MEAL_BREAK_IN_WINDOW = "meal_break_in_window"
    SPLIT_SHIFT = "split_shift"
    OVERLAP = "overlap"
    REST_BETWEEN_SHIFTS = "rest_between_shifts"
    DAYS_OFF = "days_off"
    WEEKLY_HOURS = "weekly_hours"
    PUBLIC_HOLIDAY_MINIMUM = "public_holiday_minimum"
    ENGINE_MINIMUM_PAYMENT = "engine_minimum_payment"
    OUTSIDE_PAY_PERIOD = "outside_pay_period"


class RosterViolation(Frozen):
    code: RuleCode
    shift_id: str | None  # None for a rule about a whole week
    message: str


def _minutes(a: datetime, b: datetime) -> int:
    return int((b - a).total_seconds()) // 60


def _in_window(start: datetime, end: datetime) -> bool:
    """Does [start, end) touch 22:00-06:00, or cross midnight?"""
    if start.date() != (end - timedelta(minutes=1)).date():
        return True
    return (
        start.time() < WINDOW_END
        or end.time() > WINDOW_START
        or (end.time() == time(0, 0))
    )


def _break_violations(sid: str, shift: Shift) -> list[RosterViolation]:
    out = []
    paid = shift.minutes
    b_start, b_end = shift.meal_break_start_datetime, shift.meal_break_end_datetime
    if b_start is None or b_end is None:
        if paid >= BREAK_FROM:
            out.append(
                RosterViolation(
                    code=RuleCode.MEAL_BREAK_MISSING,
                    shift_id=sid,
                    message=f"{paid} minutes paid needs a 30-minute unpaid meal break",
                )
            )
        return out
    if paid < BREAK_FROM:
        out.append(
            RosterViolation(
                code=RuleCode.MEAL_BREAK_NOT_NEEDED,
                shift_id=sid,
                message=f"{paid} minutes paid: shifts under 5 hours have no break",
            )
        )
    if shift.meal_break_minutes != BREAK_LENGTH:
        out.append(
            RosterViolation(
                code=RuleCode.MEAL_BREAK_LENGTH,
                shift_id=sid,
                message=f"meal break is {shift.meal_break_minutes} minutes, not 30",
            )
        )
    before = _minutes(shift.start_datetime, b_start)
    after = _minutes(b_end, shift.end_datetime)
    if not (BREAK_NOT_BEFORE <= before <= MAX_BEFORE_BREAK) or after > MAX_AFTER_BREAK:
        out.append(
            RosterViolation(
                code=RuleCode.MEAL_BREAK_PLACEMENT,
                shift_id=sid,
                message=(
                    f"{before} minutes worked before the break and {after} after: "
                    "it must be 60 to 270 before and at most 300 after"
                ),
            )
        )
    if _in_window(b_start, b_end):
        out.append(
            RosterViolation(
                code=RuleCode.MEAL_BREAK_IN_WINDOW,
                shift_id=sid,
                message="meal break must be outside 22:00-06:00 and not cross midnight",
            )
        )
    return out


def check_roster(
    employee: Employee,
    pay_period: PayPeriod,
    roster: Roster,
    rate_book: RateBook,
    calendar: HolidayCalendar,
) -> tuple[RosterViolation, ...]:
    """Every rule the roster breaks; empty means it's within scope."""
    kind = employee.employment_type
    out: list[RosterViolation] = []
    shifts = [(rs.shift_id, rs.to_shift(employee, pay_period)) for rs in roster.shifts]
    period_start = datetime.combine(pay_period.start, time(0, 0))
    period_end = datetime.combine(pay_period.end + timedelta(days=1), time(0, 0))

    def add(code: RuleCode, sid: str | None, message: str) -> None:
        out.append(RosterViolation(code=code, shift_id=sid, message=message))

    for sid, shift in shifts:
        paid = shift.minutes
        if not (
            period_start <= shift.start_datetime and shift.end_datetime <= period_end
        ):
            add(RuleCode.OUTSIDE_PAY_PERIOD, sid, "shift is not inside the pay period")
        if paid < MIN_SHIFT[kind]:
            add(
                RuleCode.SHIFT_TOO_SHORT,
                sid,
                f"{paid} minutes paid, under the {kind.value} minimum of {MIN_SHIFT[kind]}",
            )
        if paid > MAX_SHIFT:
            add(RuleCode.SHIFT_TOO_LONG, sid, f"{paid} minutes paid, over {MAX_SHIFT}")
        out.extend(_break_violations(sid, shift))

        holiday = sum(
            seg.minutes
            for seg in split_shift(shift, calendar)
            if seg.day_kind is DayKind.PUBLIC_HOLIDAY
        )
        if 0 < holiday < PUBLIC_HOLIDAY_MINIMUM[kind]:
            add(
                RuleCode.PUBLIC_HOLIDAY_MINIMUM,
                sid,
                f"{holiday} minutes on a public holiday, under the cl. 24.4 minimum "
                f"of {PUBLIC_HOLIDAY_MINIMUM[kind]}",
            )
        result = check_shift(shift, rate_book, calendar)
        if CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED in {r.code for r in result.reasons}:
            add(
                RuleCode.ENGINE_MINIMUM_PAYMENT,
                sid,
                "the engine returns minimum_payment_unresolved for this shift",
            )

    # Between shifts, in time order.
    ordered = sorted(shifts, key=lambda s: s[1].start_datetime)
    starts: dict = defaultdict(list)
    for sid, shift in ordered:
        starts[shift.date].append(sid)
    for on, sids in sorted(starts.items()):
        if len(sids) > 1:
            add(RuleCode.SPLIT_SHIFT, sids[1], f"more than one shift starts on {on}")
    for (_, a), (sid_b, b) in pairwise(ordered):
        gap = _minutes(a.end_datetime, b.start_datetime)
        if gap < 0:
            add(RuleCode.OVERLAP, sid_b, "shift starts before the previous one ends")
        elif kind is not EmploymentType.CASUAL and gap < MIN_REST:
            add(
                RuleCode.REST_BETWEEN_SHIFTS,
                sid_b,
                f"{gap} minutes since the previous shift, under {MIN_REST}",
            )

    # Each week of the pay period: a shift counts in the week it starts.
    for first, last in pay_period.weeks:
        in_week = [(sid, s) for sid, s in shifts if first <= s.date <= last]
        worked = sum(s.minutes for _, s in in_week)
        days = {
            seg.date
            for _, s in in_week
            for seg in split_shift(s, calendar)
            if first <= seg.date <= last
        }
        label = f"week of {first}"
        if kind is not EmploymentType.CASUAL and len(days) > MAX_WORK_DAYS:
            add(RuleCode.DAYS_OFF, None, f"{label}: {len(days)} days worked, over 5")
        if kind is EmploymentType.FULL_TIME and worked != WEEK:
            add(RuleCode.WEEKLY_HOURS, None, f"{label}: {worked} minutes, not {WEEK}")
        if kind is not EmploymentType.FULL_TIME and worked > WEEK:
            add(RuleCode.WEEKLY_HOURS, None, f"{label}: {worked} minutes, over {WEEK}")
        if kind is EmploymentType.PART_TIME and worked < PART_TIME_MIN_WEEK:
            add(
                RuleCode.WEEKLY_HOURS,
                None,
                f"{label}: {worked} minutes, under {PART_TIME_MIN_WEEK}",
            )
    return tuple(out)
