"""Tests for the rate book (stage 3a, docs/design/rules-engine.md section 3)."""

import csv
import shutil
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from award_agent.rules.holidays import HolidayCalendar, load_public_holidays
from award_agent.rules.models import AdditionKind, DayKind, EmploymentType, Level
from award_agent.rules.rates import (
    ADDITIONS,
    MAPD_2026_COVERAGE_END,
    PENALTY_RATES,
    RateBook,
    RateDataError,
    load_rate_book,
)

ROOT = Path(__file__).resolve().parents[2]
PROCESSED = ROOT / "data" / "processed"
RATES_CSV = PENALTY_RATES  # data/mapd_api/ (decision 55)
ADDITIONS_CSV = ADDITIONS
FIXTURE = ROOT / "tests" / "fixtures" / "hand_worked_shifts.csv"
ICS = PROCESSED / "victorian_public_holidays_2019_2028.ics"


def fixture_rate_cases():
    # Day kinds come from the holiday calendar (stage 3b). It is loaded here,
    # not in a pytest fixture, because parametrize runs when tests are collected.
    calendar = load_public_holidays(ICS)
    for row in calculate_rows():
        kinds = calendar_day_kinds(row, calendar)
        for n, (offset, day_kind) in enumerate(kinds, start=1):
            yield pytest.param(
                date.fromisoformat(row["date"]) + timedelta(days=offset),
                EmploymentType(row["employment_type"]),
                Level(row["level"]),
                day_kind,
                Decimal(row[f"rate_{n}"]),
                id=f"{row['id']}-rate_{n}",
            )


def calculate_rows() -> list[dict[str, str]]:
    with FIXTURE.open(newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r["expected_result"] == "calculate"]


def calendar_day_kinds(
    row: dict[str, str], calendar: HolidayCalendar
) -> list[tuple[int, DayKind]]:
    """Day kinds for a fixture row, worked out by the calendar.

    One entry per run of consecutive days with the same day kind, matching how
    the fixture lists rates: S11 (Thu into Fri) has one rate, S12 (Sat into
    Sun) has two.
    """
    start = date.fromisoformat(row["date"])
    days = [0]
    # A shift that finishes after midnight also works on the next day.
    if row["finish"] <= row["start"] and row["finish"] != "00:00":
        days.append(1)
    kinds: list[tuple[int, DayKind]] = []
    for offset in days:
        kind = calendar.day_kind(start + timedelta(days=offset))
        assert kind is not None, f"{row['id']}: calendar can't say"
        if not kinds or kinds[-1][1] is not kind:
            kinds.append((offset, kind))
    return kinds


@pytest.fixture(scope="module")
def book() -> RateBook:
    return load_rate_book(RATES_CSV, ADDITIONS_CSV, MAPD_2026_COVERAGE_END)


@pytest.mark.parametrize(
    ("on", "employment_type", "level", "day_kind", "expected"),
    list(fixture_rate_cases()),
)
def test_fixture_rates_are_returned(
    book, on, employment_type, level, day_kind, expected
):
    rate = book.hourly_rate(employment_type, level, day_kind, on)
    assert rate is not None
    assert rate.hourly == expected


@pytest.mark.parametrize(
    ("level", "expected"),
    [(Level.LEVEL_3, Decimal("48.95")), (Level.LEVEL_2, Decimal("40.62"))],
)
def test_casual_sunday_rate_depends_on_level(book, level, expected):
    rate = book.hourly_rate(
        EmploymentType.CASUAL, level, DayKind.SUNDAY, date(2026, 8, 9)
    )
    assert rate is not None
    assert rate.hourly == expected


def test_rate_keeps_its_source(book):
    rate = book.hourly_rate(
        EmploymentType.CASUAL, Level.LEVEL_3, DayKind.SUNDAY, date(2026, 8, 9)
    )
    assert rate is not None
    assert rate.clause == "B.1.3"
    assert rate.percent == Decimal(175)
    assert rate.penalty_description == "Sunday - Level 3 to 6"
    assert rate.penalty_fixed_id
    assert rate.version_number
    assert rate.operative_from == date(2026, 7, 1)


@pytest.mark.parametrize(
    ("on", "has_rate"),
    [
        (date(2026, 6, 30), False),  # before the first operative date (decision 9)
        (date(2026, 7, 1), True),
        (date(2027, 6, 30), True),
        (date(2027, 7, 1), False),  # after coverage end (decision 16)
    ],
)
def test_no_rate_outside_coverage(book, on, has_rate):
    rate = book.hourly_rate(EmploymentType.CASUAL, Level.LEVEL_2, DayKind.WEEKDAY, on)
    assert (rate is not None) == has_rate


def test_additions(book):
    on = date(2026, 8, 5)
    assert book.addition(AdditionKind.LATE_NIGHT, on) == Decimal("2.95")
    assert book.addition(AdditionKind.EARLY_MORNING, on) == Decimal("4.42")


def test_no_addition_outside_coverage(book):
    assert book.addition(AdditionKind.LATE_NIGHT, date(2026, 6, 30)) is None
    assert book.addition(AdditionKind.LATE_NIGHT, date(2027, 7, 1)) is None


def test_duplicate_rate_fails_to_load(tmp_path):
    rates = tmp_path / "rates.csv"
    shutil.copy(RATES_CSV, rates)
    with rates.open(encoding="utf-8") as f:
        first_rate = f.readlines()[1]
    with rates.open("a", encoding="utf-8") as f:
        f.write(first_rate)
    with pytest.raises(RateDataError, match="more than one rate"):
        load_rate_book(rates, ADDITIONS_CSV, MAPD_2026_COVERAGE_END)


def test_missing_rate_fails_to_load(tmp_path):
    rates = tmp_path / "rates.csv"
    with RATES_CSV.open(encoding="utf-8") as f:
        lines = f.readlines()
    rates.write_text("".join(lines[:-1]), encoding="utf-8")
    with pytest.raises(RateDataError, match="no rate"):
        load_rate_book(rates, ADDITIONS_CSV, MAPD_2026_COVERAGE_END)


def test_duplicate_addition_fails_to_load(tmp_path):
    additions = tmp_path / "additions.csv"
    with ADDITIONS_CSV.open(encoding="utf-8") as f:
        lines = f.readlines()
    additions.write_text("".join(lines + lines[1:2]), encoding="utf-8")
    with pytest.raises(RateDataError, match="more than one"):
        load_rate_book(RATES_CSV, additions, MAPD_2026_COVERAGE_END)


RAW = ROOT / "data" / "raw"


@pytest.mark.skipif(
    not (RAW / "map-penalty-export-2026.xlsx").exists(),
    reason="raw MAPD exports not present (git-ignored; e.g. in CI)",
)
def test_processed_files_match_raw_exports(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "extract_rates", ROOT / "scripts" / "extract_rates.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rates, additions = tmp_path / "rates.csv", tmp_path / "additions.csv"
    module.extract(penalty_target=rates, additions_target=additions)
    assert rates.read_text(encoding="utf-8") == RATES_CSV.read_text(encoding="utf-8")
    assert additions.read_text(encoding="utf-8") == ADDITIONS_CSV.read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize(
    ("on", "covered"),
    [
        (date(2026, 6, 30), False),
        (date(2026, 7, 1), True),
        (date(2027, 6, 30), True),
        (date(2027, 7, 1), False),
    ],
    ids=str,
)
def test_covers(book, on, covered):
    # "Are any rates loaded for this date?", without knowing the day kind.
    assert book.covers(on) is covered
