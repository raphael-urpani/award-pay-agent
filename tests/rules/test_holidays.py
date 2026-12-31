"""Tests for the holiday calendar (stage 3b, docs/design/rules-engine.md section 5)."""

import csv
from datetime import date, timedelta
from pathlib import Path

import pytest

from award_agent.rules.holidays import (
    REPLACED_DATES,
    HolidayCalendar,
    HolidayDataError,
    HolidayStatus,
    load_public_holidays,
    parse_ics,
)
from award_agent.rules.models import DayKind

ROOT = Path(__file__).resolve().parents[2]
ICS = ROOT / "data" / "processed" / "victorian_public_holidays_2019_2028.ics"
FIXTURE = ROOT / "tests" / "fixtures" / "hand_worked_shifts.csv"

AFL_FRIDAY = "Friday before the AFL Grand Final"
FRIDAY, SATURDAY, SUNDAY = 4, 5, 6


@pytest.fixture(scope="module")
def calendar() -> HolidayCalendar:
    return load_public_holidays(ICS)


def fixture_dates(ids: set[str]) -> list:
    with FIXTURE.open(newline="", encoding="utf-8") as f:
        return [
            pytest.param(date.fromisoformat(r["date"]), id=r["id"])
            for r in csv.DictReader(f)
            if r["id"] in ids
        ]


# --- Holidays in the fixtures -------------------------------------------------


@pytest.mark.parametrize(
    "on", fixture_dates({"S14", "S15", "S16", "S17", "S18", "S19"})
)
def test_fixture_public_holidays(calendar, on):
    assert calendar.status(on) is HolidayStatus.HOLIDAY


def test_boxing_day_2026_and_additional_monday(calendar):
    # Decision 14: both the Saturday and the additional Monday are holidays.
    assert calendar.status(date(2026, 12, 26)) is HolidayStatus.HOLIDAY
    assert calendar.status(date(2026, 12, 28)) is HolidayStatus.HOLIDAY


# --- Weekend holidays: additional vs replaced (decision 17) -------------------


@pytest.mark.parametrize(
    ("weekend", "monday"),
    [
        (date(2019, 1, 26), date(2019, 1, 28)),
        (date(2020, 1, 26), date(2020, 1, 27)),
        (date(2025, 1, 26), date(2025, 1, 27)),
    ],
)
def test_australia_day_monday_replaces_weekend(calendar, weekend, monday):
    assert calendar.status(weekend) is HolidayStatus.NOT_HOLIDAY
    assert calendar.status(monday) is HolidayStatus.HOLIDAY


def test_replaced_dates_are_exactly_the_weekend_australia_days():
    entries = parse_ics(ICS.read_text(encoding="utf-8"))
    weekend_australia_days = {
        e.date
        for e in entries
        if e.name == "Australia Day" and e.date.weekday() in (SATURDAY, SUNDAY)
    }
    assert weekend_australia_days == REPLACED_DATES


def test_other_weekend_holidays_are_holidays(calendar):
    # Christmas Day, Boxing Day, New Year's Day etc. on a weekend stay holidays;
    # the Monday or Tuesday after is an additional holiday (decision 14).
    entries = parse_ics(ICS.read_text(encoding="utf-8"))
    weekend = [
        e
        for e in entries
        if e.date.weekday() in (SATURDAY, SUNDAY)
        and e.date not in REPLACED_DATES
        and e.name != AFL_FRIDAY
    ]
    assert weekend  # the file does have some
    for e in weekend:
        assert calendar.status(e.date) is HolidayStatus.HOLIDAY, e


# --- AFL Grand Final Friday (decision 7) --------------------------------------


def test_moved_afl_friday_2020(calendar):
    assert calendar.status(date(2020, 10, 23)) is HolidayStatus.HOLIDAY


def test_afl_fridays_fall_on_fridays_except_known_placeholders():
    entries = parse_ics(ICS.read_text(encoding="utf-8"))
    not_friday = {
        e.date for e in entries if e.name == AFL_FRIDAY and e.date.weekday() != FRIDAY
    }
    assert not_friday == {date(2027, 9, 25), date(2028, 9, 30)}


def fridays_in_sep_oct(year: int) -> list[date]:
    day = date(year, 9, 1)
    days = []
    while day <= date(year, 10, 31):
        if day.weekday() == FRIDAY:
            days.append(day)
        day += timedelta(days=1)
    return days


@pytest.mark.parametrize(
    "on", fridays_in_sep_oct(2027) + fridays_in_sep_oct(2028), ids=str
)
def test_sep_oct_fridays_unconfirmed_when_afl_date_unknown(calendar, on):
    assert calendar.status(on) is HolidayStatus.UNCONFIRMED


def test_unconfirmed_only_applies_to_fridays_and_unknown_years(calendar):
    assert calendar.status(date(2027, 9, 23)) is HolidayStatus.NOT_HOLIDAY  # Thursday
    assert (
        calendar.status(date(2027, 9, 25)) is HolidayStatus.NOT_HOLIDAY
    )  # placeholder Sat
    assert (
        calendar.status(date(2026, 9, 18)) is HolidayStatus.NOT_HOLIDAY
    )  # 2026 is known
    assert calendar.status(date(2026, 9, 25)) is HolidayStatus.HOLIDAY


# --- Coverage ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("on", "expected"),
    [
        (date(2018, 12, 31), HolidayStatus.NO_DATA),
        (date(2019, 1, 1), HolidayStatus.HOLIDAY),
        (date(2028, 12, 31), HolidayStatus.NOT_HOLIDAY),
        (date(2029, 1, 1), HolidayStatus.NO_DATA),
    ],
    ids=str,
)
def test_no_data_outside_file_years(calendar, on, expected):
    assert calendar.status(on) is expected


# --- Day kind (design doc section 4) ------------------------------------------


@pytest.mark.parametrize(
    ("on", "expected"),
    [
        (date(2026, 12, 26), DayKind.PUBLIC_HOLIDAY),  # Saturday holiday
        (date(2027, 3, 28), DayKind.PUBLIC_HOLIDAY),  # Easter Sunday
        (date(2026, 11, 3), DayKind.PUBLIC_HOLIDAY),  # Tuesday holiday
        (date(2026, 8, 9), DayKind.SUNDAY),
        (date(2026, 8, 8), DayKind.SATURDAY),
        (date(2026, 8, 4), DayKind.WEEKDAY),
        (date(2025, 1, 26), DayKind.SUNDAY),  # replaced Australia Day
        (date(2027, 9, 24), None),  # unconfirmed: can't say
        (date(2029, 1, 1), None),  # no data: can't say
    ],
    ids=str,
)
def test_day_kind(calendar, on, expected):
    assert calendar.day_kind(on) is expected


# --- Parser --------------------------------------------------------------------

MINIMAL = (
    "BEGIN:VCALENDAR\r\n"
    "BEGIN:VEVENT\r\n"
    "DTSTART;VALUE=DATE:20260101\r\n"
    "DTEND;VALUE=DATE:20260102\r\n"
    "SUMMARY:New Year's Day\r\n"
    "DESCRIPTION:A long description\\, folded\r\n"
    "  onto two lines\\nwith a newline\r\n"
    "END:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)


def test_parser_reads_date_name_and_unescaped_description():
    [entry] = parse_ics(MINIMAL)
    assert entry.date == date(2026, 1, 1)
    assert entry.name == "New Year's Day"
    assert (
        entry.description == "A long description, folded onto two lines\nwith a newline"
    )


def test_parser_rejects_multi_day_events():
    text = MINIMAL.replace("DTEND;VALUE=DATE:20260102", "DTEND;VALUE=DATE:20260103")
    with pytest.raises(HolidayDataError, match="one day"):
        parse_ics(text)


def test_parser_rejects_event_without_date():
    text = MINIMAL.replace("DTSTART;VALUE=DATE:20260101\r\n", "")
    with pytest.raises(HolidayDataError, match="DTSTART"):
        parse_ics(text)
