"""Shared fixtures for rules-engine tests: real rate files and processed data, loaded once."""

import csv
from datetime import date, time
from pathlib import Path

import pytest

from award_agent.rules.holidays import HolidayCalendar, load_public_holidays
from award_agent.rules.models import EmploymentType, Level, Shift
from award_agent.rules.rates import (
    RateBook,
    default_rate_book,
)

ROOT = Path(__file__).resolve().parents[2]
PROCESSED = ROOT / "data" / "processed"
FIXTURE = ROOT / "tests" / "fixtures" / "hand_worked_shifts.csv"


@pytest.fixture(scope="session")
def calendar() -> HolidayCalendar:
    return load_public_holidays(PROCESSED / "victorian_public_holidays_2019_2028.ics")


@pytest.fixture(scope="session")
def rate_book() -> RateBook:
    return default_rate_book()


def fixture_rows() -> dict[str, dict[str, str]]:
    with FIXTURE.open(newline="", encoding="utf-8") as f:
        return {r["id"]: r for r in csv.DictReader(f)}


def fixture_shift(shift_id: str) -> Shift:
    r = fixture_rows()[shift_id]
    return Shift(
        id=r["id"],
        date=date.fromisoformat(r["date"]),
        start=time.fromisoformat(r["start"]),
        finish=time.fromisoformat(r["finish"]),
        employment_type=EmploymentType(r["employment_type"]),
        level=Level(r["level"]),
    )


def shift(on: date, start: str, finish: str) -> Shift:
    """A casual Level 2 shift; employee details don't matter for splitting."""
    return Shift(
        date=on,
        start=time.fromisoformat(start),
        finish=time.fromisoformat(finish),
        employment_type=EmploymentType.CASUAL,
        level=Level.LEVEL_2,
    )
