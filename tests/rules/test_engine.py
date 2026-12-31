"""Tests for check_shift (stage 3d, design doc sections 7, 8 and 9).

The hand-worked fixtures are the answer key: every calculate row must match
to the cent. "Can't check" reasons each have their own test.
"""

from datetime import date, time
from decimal import Decimal

import pytest
from conftest import fixture_rows, fixture_shift, shift
from pydantic import BaseModel, ValidationError

from award_agent.rules import engine
from award_agent.rules.engine import check_shift, find_cant_check_reasons
from award_agent.rules.holidays import AFL_FRIDAY, HolidayCalendar, HolidayEntry
from award_agent.rules.models import (
    CantCheckCode,
    EmploymentType,
    Level,
    PayResult,
    ResultStatus,
    Shift,
)
from award_agent.rules.segments import split_shift

ROWS = fixture_rows()
CALCULATE_IDS = sorted(
    i for i, r in ROWS.items() if r["expected_result"] == "calculate"
)


def codes(result: PayResult) -> list[CantCheckCode]:
    return [r.code for r in result.reasons]


def expected_lines(row: dict[str, str]) -> list[tuple[Decimal, Decimal]]:
    return [
        (Decimal(row[f"hours_{n}"]), Decimal(row[f"rate_{n}"]))
        for n in (1, 2, 3)
        if row[f"hours_{n}"]
    ]


# --- The answer key ------------------------------------------------------------


@pytest.mark.parametrize("shift_id", CALCULATE_IDS)
def test_fixture_expected_pay_to_the_cent(calendar, rate_book, shift_id):
    result = check_shift(fixture_shift(shift_id), rate_book, calendar)
    assert result.status is ResultStatus.CALCULATE, result.reasons
    assert isinstance(result.total, Decimal)
    # Same value *and* exactly two decimal places.
    assert str(result.total) == ROWS[shift_id]["expected_pay"]


@pytest.mark.parametrize("shift_id", CALCULATE_IDS)
def test_fixture_pay_lines_and_additions(calendar, rate_book, shift_id):
    row = ROWS[shift_id]
    result = check_shift(fixture_shift(shift_id), rate_book, calendar)
    assert [(line.hours, line.rate) for line in result.lines] == expected_lines(row)
    additions = sum((a.amount for a in result.additions), Decimal(0))
    assert additions == Decimal(row["flat_additions"] or "0")


def test_s20_june_2026_is_cant_check(calendar, rate_book):
    assert ROWS["S20"]["expected_result"] == "cant_check"
    result = check_shift(fixture_shift("S20"), rate_book, calendar)
    assert result.status is ResultStatus.CANT_CHECK
    assert codes(result) == [CantCheckCode.NO_RATES_FOR_DATE]
    assert "no rates loaded for this date" in result.reasons[0].message.lower()


# --- Rounding (decision 13) ----------------------------------------------------


def test_total_is_rounded_once_half_up_at_the_end(calendar, rate_book):
    result = check_shift(fixture_shift("S10"), rate_book, calendar)
    assert result.total_unrounded == Decimal("121.575")
    assert result.total == Decimal("121.58")
    assert result.total != Decimal("121.57")
    # Pay lines are not rounded on the way.
    assert [line.amount for line in result.lines] == [Decimal("115.675")]


def test_rounding_is_half_up_not_half_even():
    # No fixture total lands exactly on a half cent with an even digit before
    # it, so test the rounding step directly: 0.125 is 0.13 half up but 0.12
    # half even (Python's default for Decimal.quantize and round()).
    assert engine.round_total(Decimal("0.125")) == Decimal("0.13")
    assert engine.round_total(Decimal("121.575")) == Decimal("121.58")


# --- Traceability and types ----------------------------------------------------


@pytest.mark.parametrize("shift_id", CALCULATE_IDS)
def test_every_pay_line_carries_its_mapd_source(calendar, rate_book, shift_id):
    result = check_shift(fixture_shift(shift_id), rate_book, calendar)
    for line in result.lines:
        source = line.rate_source
        assert source.penalty_fixed_id
        assert source.version_number
        assert source.clause in ("B.1.1", "B.1.3")
        assert source.hourly == line.rate


def walk(value):
    if isinstance(value, BaseModel):
        for v in value.__dict__.values():
            yield from walk(v)
    elif isinstance(value, dict):
        for v in value.values():
            yield from walk(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from walk(v)
    else:
        yield value


@pytest.mark.parametrize("shift_id", sorted(ROWS))
def test_no_float_anywhere_in_a_result(calendar, rate_book, shift_id):
    result = check_shift(fixture_shift(shift_id), rate_book, calendar)
    assert not [v for v in walk(result) if isinstance(v, float)]
    assert not [v for v in walk(result.model_dump()) if isinstance(v, float)]


def test_result_states_its_assumptions(calendar, rate_book):
    result = check_shift(fixture_shift("S14"), rate_book, calendar)
    assert any("metropolitan Melbourne" in a for a in result.assumptions)


# --- "Can't check" reasons (section 8) -----------------------------------------


@pytest.mark.parametrize(
    ("on", "start", "finish"),
    [
        (date(2026, 6, 30), "10:00", "15:00"),  # before 2026-07-01
        (date(2027, 7, 5), "10:00", "15:00"),  # after 2027-06-30 (decision 16)
        (date(2027, 6, 30), "23:00", "01:00"),  # last hour is after coverage end
        (date(2026, 6, 30), "23:00", "01:00"),  # first hour is before 2026-07-01
    ],
    ids=["before", "after", "crosses-coverage-end", "crosses-coverage-start"],
)
def test_no_rates_for_date(calendar, rate_book, on, start, finish):
    result = check_shift(shift(on, start, finish), rate_book, calendar)
    assert result.status is ResultStatus.CANT_CHECK
    assert CantCheckCode.NO_RATES_FOR_DATE in codes(result)


def test_last_day_of_coverage_is_calculated(calendar, rate_book):
    result = check_shift(
        shift(date(2027, 6, 30), "10:00", "15:00"), rate_book, calendar
    )
    assert result.status is ResultStatus.CALCULATE


def july_shift(pay_period_start: date | None) -> Shift:
    return Shift(
        date=date(2026, 7, 8),  # Wednesday
        start=time(10, 0),
        finish=time(15, 0),
        employment_type=EmploymentType.CASUAL,
        level=Level.LEVEL_2,
        first_full_pay_period_start=pay_period_start,
    )


def test_early_july_without_pay_period_start(calendar, rate_book):
    result = check_shift(july_shift(None), rate_book, calendar)
    assert codes(result) == [CantCheckCode.RATE_CHANGE_PAY_PERIOD]


def test_early_july_on_or_after_first_full_pay_period_is_calculated(
    calendar, rate_book
):
    result = check_shift(july_shift(date(2026, 7, 6)), rate_book, calendar)
    assert result.status is ResultStatus.CALCULATE
    assert result.total == Decimal("169.25")  # 5 h × $33.85


def test_early_july_before_first_full_pay_period_has_no_rates(calendar, rate_book):
    # Decision 20: before the first full pay period the 2025 rates apply,
    # and none are loaded.
    result = check_shift(july_shift(date(2026, 7, 13)), rate_book, calendar)
    assert codes(result) == [CantCheckCode.NO_RATES_FOR_DATE]


def test_pay_period_start_must_be_in_july():
    with pytest.raises(ValidationError, match="July"):
        july_shift(date(2026, 6, 29))


def test_unconfirmed_holiday_real_data(calendar, rate_book):
    # 2027-09-24: a Friday in a year whose AFL Friday is a placeholder. It is
    # also after the 2026 rates' coverage end, so both reasons are reported.
    result = check_shift(
        shift(date(2027, 9, 24), "10:00", "15:00"), rate_book, calendar
    )
    assert set(codes(result)) == {
        CantCheckCode.HOLIDAY_UNCONFIRMED,
        CantCheckCode.NO_RATES_FOR_DATE,
    }


def small_calendar(*entries: tuple[date, str]) -> HolidayCalendar:
    return HolidayCalendar(
        entries=tuple(HolidayEntry(date=d, name=name) for d, name in entries)
    )


def test_unconfirmed_holiday_alone(rate_book):
    # A calendar whose 2026 AFL Friday is a placeholder Saturday.
    cal = small_calendar((date(2026, 9, 26), AFL_FRIDAY))
    result = check_shift(shift(date(2026, 9, 18), "10:00", "15:00"), rate_book, cal)
    assert codes(result) == [CantCheckCode.HOLIDAY_UNCONFIRMED]


def test_no_holiday_data(rate_book):
    # A calendar that only covers 2025.
    cal = small_calendar((date(2025, 12, 25), "Christmas Day"))
    result = check_shift(shift(date(2026, 8, 5), "10:00", "15:00"), rate_book, cal)
    assert codes(result) == [CantCheckCode.NO_HOLIDAY_DATA]


def test_weekday_public_holiday_in_a_window(calendar, rate_book):
    # Decision 19: Melbourne Cup (Tuesday), 20:00 to 23:00.
    result = check_shift(
        shift(date(2026, 11, 3), "20:00", "23:00"), rate_book, calendar
    )
    assert codes(result) == [CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED]


def test_every_reason_is_collected(calendar, rate_book):
    # Before 2026-07-01 is the only problem with S20; find_cant_check_reasons
    # returns the same list check_shift reports.
    s = fixture_shift("S20")
    reasons = find_cant_check_reasons(s, split_shift(s, calendar), rate_book, calendar)
    assert [r.code for r in reasons] == [CantCheckCode.NO_RATES_FOR_DATE]


# --- Minimum payments (decision 25) -------------------------------------------


def employee_shift(
    employment_type: EmploymentType, on: date, start: str, finish: str
) -> Shift:
    return Shift(
        date=on,
        start=time.fromisoformat(start),
        finish=time.fromisoformat(finish),
        employment_type=employment_type,
        level=Level.LEVEL_2,
    )


def test_s22_is_minimum_payment_unresolved(calendar, rate_book):
    # 1-hour casual shift: under the 2-hour minimum engagement (cl. 11.3).
    assert ROWS["S22"]["expected_result"] == "cant_check"
    result = check_shift(fixture_shift("S22"), rate_book, calendar)
    assert result.status is ResultStatus.CANT_CHECK
    assert codes(result) == [CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED]
    message = result.reasons[0].message
    assert "11.3" in message
    assert "2 hours" in message
    assert result.total is None


@pytest.mark.parametrize(
    ("finish", "expected"),
    [("11:59", ResultStatus.CANT_CHECK), ("12:00", ResultStatus.CALCULATE)],
    ids=["1h59", "2h"],
)
def test_casual_minimum_engagement_boundary(calendar, rate_book, finish, expected):
    s = employee_shift(EmploymentType.CASUAL, date(2026, 8, 5), "10:00", finish)
    result = check_shift(s, rate_book, calendar)
    assert result.status is expected
    if expected is ResultStatus.CANT_CHECK:
        assert codes(result) == [CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED]


@pytest.mark.parametrize(
    "employment_type", [EmploymentType.PART_TIME, EmploymentType.FULL_TIME]
)
@pytest.mark.parametrize(
    ("finish", "expected"),
    [("13:00", ResultStatus.CANT_CHECK), ("14:00", ResultStatus.CALCULATE)],
    ids=["3h", "4h"],
)
def test_public_holiday_minimum_for_full_and_part_time(
    calendar, rate_book, employment_type, finish, expected
):
    # Melbourne Cup Day 2026 (Tuesday): 4-hour minimum (cl. 24.4(a)).
    s = employee_shift(employment_type, date(2026, 11, 3), "10:00", finish)
    result = check_shift(s, rate_book, calendar)
    assert result.status is expected
    if expected is ResultStatus.CANT_CHECK:
        assert codes(result) == [CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED]
        message = result.reasons[0].message
        assert "24.4(a)" in message
        assert "4 hours" in message


@pytest.mark.parametrize(
    ("start", "finish", "expected"),
    [
        ("22:00", "03:00", ResultStatus.CANT_CHECK),
        ("20:00", "01:00", ResultStatus.CALCULATE),
    ],
    ids=["2h-on-holiday", "4h-on-holiday"],
)
def test_public_holiday_minimum_counts_time_on_the_holiday(
    calendar, rate_book, start, finish, expected
):
    # Boxing Day 2026 (Saturday, public holiday) into Sunday 27 December
    # (not a holiday). Only the time worked on the holiday counts (decision 25).
    # Written after the code, so never seen failing first.
    s = employee_shift(EmploymentType.FULL_TIME, date(2026, 12, 26), start, finish)
    result = check_shift(s, rate_book, calendar)
    assert result.status is expected
    if expected is ResultStatus.CANT_CHECK:
        assert codes(result) == [CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED]
        assert "120 of them on a public holiday" in result.reasons[0].message


def test_casual_three_hours_on_public_holiday_is_calculated(calendar, rate_book):
    # Above the casual 2-hour minimum (cl. 11.3 and cl. 24.4(b)).
    s = employee_shift(EmploymentType.CASUAL, date(2026, 11, 3), "10:00", "13:00")
    assert check_shift(s, rate_book, calendar).status is ResultStatus.CALCULATE


def test_casual_one_hour_public_holiday_gives_one_reason(calendar, rate_book):
    # Christmas Day 2026: both cl. 11.3 and cl. 24.4(b) apply, one reason.
    s = employee_shift(EmploymentType.CASUAL, date(2026, 12, 25), "10:00", "11:00")
    result = check_shift(s, rate_book, calendar)
    assert codes(result) == [CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED]
    message = result.reasons[0].message
    assert "11.3" in message
    assert "24.4(b)" in message


def test_minimum_payment_message_says_why_not_calculated(calendar, rate_book):
    result = check_shift(fixture_shift("S22"), rate_book, calendar)
    message = result.reasons[0].message.lower()
    assert "must be paid for at least" in message
    assert "top-up" in message
    assert "decision 25" in message


def test_assumptions_say_rostering_is_not_checked():
    # Decision 26.
    assert any("rostering" in a.lower() for a in engine.ASSUMPTIONS)


# --- "Can't check" never pays --------------------------------------------------

CANT_CHECK_SHIFTS = [
    ("S20", lambda: fixture_shift("S20")),
    ("S22", lambda: fixture_shift("S22")),
    ("after-coverage", lambda: shift(date(2027, 7, 5), "22:00", "02:00")),
    ("july", lambda: july_shift(None)),
    ("holiday-window", lambda: shift(date(2026, 11, 3), "20:00", "23:00")),
]


@pytest.mark.parametrize(
    "make", [m for _, m in CANT_CHECK_SHIFTS], ids=[i for i, _ in CANT_CHECK_SHIFTS]
)
def test_cant_check_never_counts_additions_or_pays(
    calendar, rate_book, monkeypatch, make
):
    def fail(*args, **kwargs):
        raise AssertionError("count_additions called for a can't-check shift")

    monkeypatch.setattr(engine, "count_additions", fail)
    result = check_shift(make(), rate_book, calendar)
    assert result.status is ResultStatus.CANT_CHECK
    assert result.reasons
    assert result.total is None
    assert result.total_unrounded is None
    assert result.lines == ()
    assert result.additions == ()


def test_result_model_refuses_a_cant_check_with_a_total(calendar, rate_book):
    good = check_shift(fixture_shift("S20"), rate_book, calendar)
    with pytest.raises(ValidationError):
        PayResult(**{**good.__dict__, "total": Decimal("1.00")})


# --- Hardening: a missing rate is "can't check", never a crash -----------------


class RateBookMissingOne:
    """A small in-memory stand-in for RateBook with one rate missing.

    The real RateBook refuses to load with a missing rate (stage 3a), so this
    wraps it and hides one (employment type, level, day kind).
    """

    def __init__(self, book, employment_type, level, day_kind):
        self._book = book
        self._missing = (employment_type, level, day_kind)
        self.rates = book.rates
        self.coverage_start = book.coverage_start
        self.coverage_end = book.coverage_end

    def covers(self, on):
        return self._book.covers(on)

    def addition(self, kind, on):
        return self._book.addition(kind, on)

    def hourly_rate(self, employment_type, level, day_kind, on):
        if (employment_type, level, day_kind) == self._missing:
            return None
        return self._book.hourly_rate(employment_type, level, day_kind, on)


def test_missing_rate_is_cant_check(calendar, rate_book):
    from award_agent.rules.models import DayKind

    book = RateBookMissingOne(
        rate_book, EmploymentType.CASUAL, Level.LEVEL_2, DayKind.SUNDAY
    )
    # S12: Saturday 20:00 into Sunday 01:00, casual Level 2.
    result = check_shift(fixture_shift("S12"), book, calendar)
    assert result.status is ResultStatus.CANT_CHECK
    assert codes(result) == [CantCheckCode.NO_RATE_FOR_EMPLOYEE_DAY]
    message = result.reasons[0].message
    for part in ("casual", "Level 2", "sunday", "2026-08-09"):
        assert part in message
    assert result.total is None


def test_pay_lines_raise_value_error_not_assertion(calendar, rate_book):
    # If _pay_lines is ever reached without the reasons check, it must fail
    # with a clear ValueError (asserts can be switched off with python -O).
    from award_agent.rules.models import DayKind

    book = RateBookMissingOne(
        rate_book, EmploymentType.CASUAL, Level.LEVEL_2, DayKind.SUNDAY
    )
    s = fixture_shift("S12")
    with pytest.raises(ValueError, match="no rate"):
        engine._pay_lines(s, split_shift(s, calendar), book)


def test_pay_lines_raise_value_error_for_unknown_day_kind(calendar, rate_book):
    s = shift(date(2027, 9, 24), "10:00", "12:00")  # unconfirmed AFL Friday
    with pytest.raises(ValueError, match="day kind"):
        engine._pay_lines(s, split_shift(s, calendar), rate_book)


# --- Hardening: the pay-period start must be in the shift's July ---------------


def test_pay_period_start_must_be_in_the_same_july_as_the_shift():
    with pytest.raises(ValidationError, match="same year"):
        july_shift(date(2025, 7, 7))  # shift is in July 2026


def test_pay_period_start_checked_against_a_july_segment_after_midnight():
    # Starts 30 June 2026, runs into 1 July 2026: its July segment is 2026.
    with pytest.raises(ValidationError, match="same year"):
        Shift(
            date=date(2026, 6, 30),
            start=time(23, 0),
            finish=time(1, 0),
            employment_type=EmploymentType.CASUAL,
            level=Level.LEVEL_2,
            first_full_pay_period_start=date(2027, 7, 5),
        )
