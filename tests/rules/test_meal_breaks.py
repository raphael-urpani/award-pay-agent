"""An unpaid meal break inside a shift (decision 28).

A shift may carry one unpaid meal break. The engine prices the whole
attendance minus the break in one check_shift call, so minimum payments
(decision 25) and "per hour or part" additions (decision 18) apply to the
attendance, not to each paid period separately.
"""

from datetime import date, time

import pytest
from pydantic import ValidationError

from award_agent.rules import engine
from award_agent.rules.additions import count_additions
from award_agent.rules.engine import check_shift
from award_agent.rules.models import (
    CantCheckCode,
    EmploymentType,
    Level,
    ResultStatus,
    Shift,
)
from award_agent.rules.segments import split_shift


def make(
    on: date,
    start: str,
    finish: str,
    break_start: str | None = None,
    break_end: str | None = None,
    employment_type: EmploymentType = EmploymentType.CASUAL,
) -> Shift:
    return Shift(
        date=on,
        start=time.fromisoformat(start),
        finish=time.fromisoformat(finish),
        meal_break_start=time.fromisoformat(break_start) if break_start else None,
        meal_break_end=time.fromisoformat(break_end) if break_end else None,
        employment_type=employment_type,
        level=Level.LEVEL_2,
    )


WED = date(2026, 8, 5)
CUP_DAY = date(2026, 11, 3)  # Melbourne Cup, Tuesday


# --- The model -----------------------------------------------------------------


def test_minutes_exclude_the_break():
    s = make(WED, "10:00", "16:00", "13:00", "13:30")
    assert s.minutes == 330  # 6 h elapsed minus 30 min


def test_no_break_minutes_unchanged():
    assert make(WED, "10:00", "16:00").minutes == 360


def test_break_may_cross_midnight_in_an_overnight_shift():
    s = make(WED, "20:00", "04:00", "23:45", "00:15")
    assert s.minutes == 450


@pytest.mark.parametrize(
    ("break_start", "break_end"),
    [
        ("13:00", None),  # only one end given
        (None, "13:30"),
        ("09:00", "09:30"),  # before the shift
        ("15:45", "16:15"),  # runs past the finish
        ("10:00", "10:30"),  # starts at the shift start
        ("15:30", "16:00"),  # ends at the finish
        ("13:30", "13:00"),  # ends before it starts
        ("13:00", "13:00"),  # zero length
    ],
)
def test_invalid_breaks_are_rejected(break_start, break_end):
    with pytest.raises(ValidationError):
        make(WED, "10:00", "16:00", break_start, break_end)


def test_break_times_must_be_whole_minutes():
    with pytest.raises(ValidationError):
        Shift(
            date=WED,
            start=time(10, 0),
            finish=time(16, 0),
            meal_break_start=time(13, 0, 30),
            meal_break_end=time(13, 30),
            employment_type=EmploymentType.CASUAL,
            level=Level.LEVEL_2,
        )


# --- Segments ----------------------------------------------------------------


def test_split_shift_leaves_out_the_break(calendar):
    s = make(WED, "10:00", "16:00", "13:00", "13:30")
    segments = split_shift(s, calendar)
    assert sum(seg.minutes for seg in segments) == s.minutes
    assert not [
        seg
        for seg in segments
        if seg.start < s.meal_break_end_datetime
        and seg.end > s.meal_break_start_datetime
    ]


# --- Pay ---------------------------------------------------------------------


def test_pay_equals_the_two_paid_periods(calendar, rate_book):
    # Both paid periods are long enough to be priced on their own, so the
    # engine's own results for them must add up to the shift with a break.
    whole = check_shift(
        make(WED, "10:00", "16:00", "13:00", "13:30"), rate_book, calendar
    )
    first = check_shift(make(WED, "10:00", "13:00"), rate_book, calendar)
    second = check_shift(make(WED, "13:30", "16:00"), rate_book, calendar)
    assert whole.status is ResultStatus.CALCULATE
    assert whole.total_unrounded == first.total_unrounded + second.total_unrounded


def test_casual_minimum_counts_the_whole_attendance(calendar, rate_book):
    # 5 h worked with the break after the first hour: the 1 h first period
    # alone is under the casual minimum, but the attendance is not.
    whole = check_shift(
        make(WED, "10:00", "15:30", "11:00", "11:30"), rate_book, calendar
    )
    assert whole.status is ResultStatus.CALCULATE
    alone = check_shift(make(WED, "10:00", "11:00"), rate_book, calendar)
    assert [r.code for r in alone.reasons] == [CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED]


def test_casual_minimum_counts_worked_minutes_not_elapsed(calendar, rate_book):
    # 2 h 15 min elapsed, 1 h 45 min worked.
    result = check_shift(
        make(WED, "10:00", "12:15", "11:00", "11:30"), rate_book, calendar
    )
    assert [r.code for r in result.reasons] == [
        CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED
    ]


def test_public_holiday_minimum_counts_the_whole_attendance(calendar, rate_book):
    # Part-time, 6 h on Melbourne Cup Day split 3 h + 3 h by the break.
    s = make(CUP_DAY, "10:00", "16:30", "13:00", "13:30", EmploymentType.PART_TIME)
    assert check_shift(s, rate_book, calendar).status is ResultStatus.CALCULATE


def test_additions_count_minutes_worked_in_the_window_once(calendar, rate_book):
    # 22:00-22:15 and 22:45-23:30 worked: 60 minutes in the late-night window,
    # so one addition (decision 18), not one per paid period.
    s = make(WED, "21:00", "23:30", "22:15", "22:45")
    lines = count_additions(split_shift(s, calendar), rate_book)
    assert [(line.minutes, line.count) for line in lines] == [(60, 1)]


def test_assumptions_mention_the_meal_break():
    assert any("meal break" in a for a in engine.ASSUMPTIONS)
