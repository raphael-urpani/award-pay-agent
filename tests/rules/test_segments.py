"""Tests for splitting a shift into segments (stage 3c, design doc section 4)."""

from datetime import date, datetime, time
from decimal import Decimal
from itertools import pairwise

import pytest
from conftest import fixture_rows, fixture_shift, shift
from pydantic import ValidationError

from award_agent.rules.models import AdditionKind, DayKind, EmploymentType, Level, Shift
from award_agent.rules.segments import (
    EARLY_MORNING_END,
    LATE_NIGHT_START,
    pay_for_minutes,
    split_shift,
)

WED = date(2026, 8, 5)
LN, EM = AdditionKind.LATE_NIGHT, AdditionKind.EARLY_MORNING


def spans(segments):
    """Segments as (date, 'HH:MM-HH:MM', window, minutes) for easy comparison."""
    return [
        (s.date, f"{s.start:%H:%M}-{s.end:%H:%M}", s.window, s.minutes)
        for s in segments
    ]


# --- Cut points ------------------------------------------------------------------


def test_cut_at_06_00_and_22_00(calendar):
    segments = split_shift(shift(WED, "05:00", "23:00"), calendar)
    assert spans(segments) == [
        (WED, "05:00-06:00", EM, 60),
        (WED, "06:00-22:00", None, 960),
        (WED, "22:00-23:00", LN, 60),
    ]


def test_cut_at_midnight_and_finish_before_start_means_next_day(calendar):
    thu = date(2026, 8, 6)
    segments = split_shift(shift(thu, "21:00", "07:00"), calendar)
    fri = date(2026, 8, 7)
    assert spans(segments) == [
        (thu, "21:00-22:00", None, 60),
        (thu, "22:00-00:00", LN, 120),
        (fri, "00:00-06:00", EM, 360),
        (fri, "06:00-07:00", None, 60),
    ]
    assert segments[-1].end == datetime(2026, 8, 7, 7, 0)


def test_shift_ending_exactly_at_midnight_stays_on_one_day(calendar):
    segments = split_shift(shift(WED, "20:00", "00:00"), calendar)
    assert spans(segments) == [
        (WED, "20:00-22:00", None, 120),
        (WED, "22:00-00:00", LN, 120),
    ]
    assert segments[-1].end == datetime(2026, 8, 6, 0, 0)


def test_shift_starting_at_midnight(calendar):
    segments = split_shift(shift(WED, "00:00", "03:00"), calendar)
    assert spans(segments) == [(WED, "00:00-03:00", EM, 180)]


def test_cut_points_match_the_rate_book_additions(rate_book):
    # The cut points are fixed in code; the additions data must agree.
    windows = {a.kind: (a.window_start, a.window_end) for a in rate_book.additions}
    assert windows[LN] == (LATE_NIGHT_START, None)  # None = midnight
    assert windows[EM] == (time(0, 0), EARLY_MORNING_END)


# --- Dates and day kinds come from the calendar ----------------------------------


def test_each_segment_has_its_own_date_and_day_kind(calendar):
    # Christmas Eve (Thursday) into Christmas Day (Friday, public holiday).
    segments = split_shift(shift(date(2026, 12, 24), "20:00", "02:00"), calendar)
    assert [(s.date, s.day_kind) for s in segments] == [
        (date(2026, 12, 24), DayKind.WEEKDAY),
        (date(2026, 12, 24), DayKind.WEEKDAY),
        (date(2026, 12, 25), DayKind.PUBLIC_HOLIDAY),
    ]


def test_day_kind_is_none_when_the_calendar_cant_say(calendar):
    # 2027-09-24 is a Friday in a year whose AFL Friday is unconfirmed (decision 7).
    segments = split_shift(shift(date(2027, 9, 24), "10:00", "12:00"), calendar)
    assert [s.day_kind for s in segments] == [None]


def test_fixture_s11_thursday_into_friday(calendar):
    segments = split_shift(fixture_shift("S11"), calendar)
    thu, fri = date(2026, 8, 6), date(2026, 8, 7)
    assert spans(segments) == [
        (thu, "22:00-00:00", LN, 120),
        (fri, "00:00-02:00", EM, 120),
    ]
    assert [s.day_kind for s in segments] == [DayKind.WEEKDAY, DayKind.WEEKDAY]


def test_fixture_s12_saturday_into_sunday(calendar):
    segments = split_shift(fixture_shift("S12"), calendar)
    sat, sun = date(2026, 8, 8), date(2026, 8, 9)
    assert [(s.date, s.day_kind, s.minutes) for s in segments] == [
        (sat, DayKind.SATURDAY, 120),
        (sat, DayKind.SATURDAY, 120),
        (sun, DayKind.SUNDAY, 60),
    ]


def test_fixture_s13_sunday_into_monday(calendar):
    segments = split_shift(fixture_shift("S13"), calendar)
    sun, mon = date(2026, 8, 9), date(2026, 8, 10)
    assert [(s.date, s.day_kind, s.minutes) for s in segments] == [
        (sun, DayKind.SUNDAY, 60),
        (sun, DayKind.SUNDAY, 120),
        (mon, DayKind.WEEKDAY, 60),
    ]


@pytest.mark.parametrize("shift_id", sorted(fixture_rows()))
def test_segments_are_contiguous_and_cover_the_shift(calendar, shift_id):
    s = fixture_shift(shift_id)
    segments = split_shift(s, calendar)
    assert segments[0].start == s.start_datetime
    assert segments[-1].end == s.end_datetime
    for a, b in pairwise(segments):
        assert a.end == b.start
    for seg in segments:
        assert seg.minutes > 0
        assert seg.minutes == (seg.end - seg.start).total_seconds() / 60
        assert seg.date == seg.start.date()
    assert sum(seg.minutes for seg in segments) == s.minutes


# --- Invalid shifts ----------------------------------------------------------------


def test_zero_length_shift_is_rejected():
    # finish == start would be either 0 or 24 hours: neither is a valid shift.
    with pytest.raises(ValidationError, match="finish must differ from start"):
        shift(WED, "09:00", "09:00")


def test_longest_shift_is_under_24_hours():
    # With a date, a start time and a finish time, a shift can't be 24 hours
    # or longer: the longest possible is 23 h 59 min.
    assert shift(WED, "09:00", "08:59").minutes == 24 * 60 - 1


def test_times_must_be_whole_minutes():
    with pytest.raises(ValidationError, match="whole minutes"):
        Shift(
            date=WED,
            start=time(9, 0, 30),
            finish=time(10, 0),
            employment_type=EmploymentType.CASUAL,
            level=Level.LEVEL_2,
        )


# --- Pay from minutes, not rounded hours -------------------------------------------


def test_pay_is_worked_out_from_minutes():
    # 20 minutes at $33.85: 33.85 × 20 / 60 = 11.28333…, which rounds to 11.28.
    # Rounding the hours first (0.33 h) would give 11.17.
    pay = pay_for_minutes(Decimal("33.85"), 20)
    assert pay.quantize(Decimal("0.01")) == Decimal("11.28")
    assert pay != Decimal("33.85") * Decimal("0.33")


def test_pay_for_minutes_is_exact_when_it_can_be():
    # S10: 210 minutes at $33.05 = 115.675 exactly, not rounded on the way.
    assert pay_for_minutes(Decimal("33.05"), 210) == Decimal("115.675")
