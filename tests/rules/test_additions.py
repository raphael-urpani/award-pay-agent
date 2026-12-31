"""Tests for late-night and early-morning additions (stage 3c, design doc section 6).

Decisions 12 and 18: per hour or part of an hour actually worked in each
window, on each date, Monday to Friday. Decision 19: on a weekday public
holiday, minutes in a window are "can't check".
"""

from datetime import date
from decimal import Decimal

import pytest
from conftest import fixture_rows, fixture_shift, shift

from award_agent.rules.additions import count_additions, holiday_addition_reasons
from award_agent.rules.models import AdditionKind, CantCheckCode
from award_agent.rules.segments import split_shift

LN, EM = AdditionKind.LATE_NIGHT, AdditionKind.EARLY_MORNING
WED = date(2026, 8, 5)


def counts(lines) -> dict[AdditionKind, int]:
    totals = {LN: 0, EM: 0}
    for line in lines:
        totals[line.kind] += line.count
    return totals


def additions_for(s, calendar, rate_book):
    return count_additions(split_shift(s, calendar), rate_book)


# --- Fixtures --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("shift_id", "late_night", "early_morning"),
    [
        ("S09", 1, 0),
        ("S10", 2, 0),
        ("S11", 2, 2),
        ("S12", 0, 0),  # weekend
        ("S13", 0, 1),  # Sunday late night earns nothing; Monday early morning does
        ("S22", 1, 0),  # decision 18: one hour across two clock hours
    ],
)
def test_fixture_addition_counts(
    calendar, rate_book, shift_id, late_night, early_morning
):
    lines = additions_for(fixture_shift(shift_id), calendar, rate_book)
    assert counts(lines) == {LN: late_night, EM: early_morning}


CALCULATE_IDS = sorted(
    i for i, r in fixture_rows().items() if r["expected_result"] == "calculate"
)


@pytest.mark.parametrize("shift_id", CALCULATE_IDS)
def test_fixture_addition_amounts(calendar, rate_book, shift_id):
    expected = fixture_rows()[shift_id]["flat_additions"] or "0"
    lines = additions_for(fixture_shift(shift_id), calendar, rate_book)
    assert sum((line.amount for line in lines), Decimal(0)) == Decimal(expected)


def test_s11_lines_are_per_date(calendar, rate_book):
    lines = additions_for(fixture_shift("S11"), calendar, rate_book)
    assert [(line.kind, line.date, line.minutes, line.count) for line in lines] == [
        (LN, date(2026, 8, 6), 120, 2),
        (EM, date(2026, 8, 7), 120, 2),
    ]
    assert [line.amount_each for line in lines] == [Decimal("2.95"), Decimal("4.42")]
    assert [line.amount for line in lines] == [Decimal("5.90"), Decimal("8.84")]


# --- Edge cases -----------------------------------------------------------------


def test_weekday_shift_crossing_midnight_inside_the_windows(calendar, rate_book):
    # Decisions 11 and 18: each date and window is counted separately, so
    # 30 minutes either side of midnight earns one of each addition.
    lines = additions_for(shift(WED, "23:30", "00:30"), calendar, rate_book)
    assert [(line.kind, line.date, line.minutes, line.count) for line in lines] == [
        (LN, date(2026, 8, 5), 30, 1),
        (EM, date(2026, 8, 6), 30, 1),
    ]


def test_ending_exactly_at_22_00_earns_nothing(calendar, rate_book):
    assert additions_for(shift(WED, "17:00", "22:00"), calendar, rate_book) == []


def test_twenty_minutes_after_22_00_earns_one(calendar, rate_book):
    lines = additions_for(shift(WED, "22:00", "22:20"), calendar, rate_book)
    assert counts(lines) == {LN: 1, EM: 0}


def test_starting_exactly_at_06_00_earns_nothing(calendar, rate_book):
    assert additions_for(shift(WED, "06:00", "10:00"), calendar, rate_book) == []


@pytest.mark.parametrize(
    ("on", "start", "finish", "late_night", "early_morning"),
    [
        (date(2026, 8, 8), "22:00", "23:00", 0, 0),  # Saturday
        (date(2026, 8, 9), "02:00", "05:00", 0, 0),  # Sunday
        (
            date(2026, 8, 7),
            "22:00",
            "02:00",
            2,
            0,
        ),  # Fri night: Sat morning earns nothing
        (date(2026, 8, 9), "23:00", "01:00", 0, 1),  # Sun night: Mon morning earns one
    ],
    ids=["saturday", "sunday", "friday-into-saturday", "sunday-into-monday"],
)
def test_additions_only_monday_to_friday(
    calendar, rate_book, on, start, finish, late_night, early_morning
):
    lines = additions_for(shift(on, start, finish), calendar, rate_book)
    assert counts(lines) == {LN: late_night, EM: early_morning}


# --- Decision 19: weekday public holidays ----------------------------------------

MELBOURNE_CUP = date(2026, 11, 3)  # Tuesday


@pytest.mark.parametrize(
    ("on", "start", "finish"),
    [
        (MELBOURNE_CUP, "20:00", "23:00"),  # late night on the holiday
        (date(2026, 11, 2), "23:00", "01:00"),  # early morning on the holiday
    ],
    ids=["late-night", "early-morning"],
)
def test_weekday_public_holiday_in_a_window_is_cant_check(calendar, on, start, finish):
    reasons = holiday_addition_reasons(split_shift(shift(on, start, finish), calendar))
    assert [r.code for r in reasons] == [CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED]
    assert reasons[0].message


def test_weekday_public_holiday_outside_windows_is_fine(calendar):
    # S14: Melbourne Cup, 10:00 to 16:00.
    assert holiday_addition_reasons(split_shift(fixture_shift("S14"), calendar)) == []


def test_weekend_public_holiday_in_a_window_is_fine(calendar):
    # Boxing Day 2026 is a Saturday: additions never apply on weekends anyway.
    segments = split_shift(shift(date(2026, 12, 26), "21:00", "23:00"), calendar)
    assert holiday_addition_reasons(segments) == []


def test_public_holiday_minutes_earn_no_addition(calendar, rate_book):
    # The previous day's late night still counts; the holiday's early morning doesn't.
    lines = additions_for(
        shift(date(2026, 11, 2), "22:00", "02:00"), calendar, rate_book
    )
    assert counts(lines) == {LN: 2, EM: 0}


# --- Refuses to guess ------------------------------------------------------------


def test_unknown_day_kind_raises(calendar, rate_book):
    # 2027-09-24: unconfirmed AFL Friday. The engine must report "can't check"
    # before counting, so counting here is a programming error.
    segments = split_shift(shift(date(2027, 9, 24), "22:00", "23:00"), calendar)
    with pytest.raises(ValueError, match="day kind"):
        count_additions(segments, rate_book)


def test_no_addition_amount_for_the_date_raises(calendar, rate_book):
    segments = split_shift(shift(date(2026, 6, 24), "22:00", "23:00"), calendar)
    with pytest.raises(ValueError, match="no late_night addition"):
        count_additions(segments, rate_book)
