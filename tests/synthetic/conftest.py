"""Shared fixtures for the synthetic generator tests: the real rate files and processed data."""

from pathlib import Path

import pytest

from award_agent.rules.holidays import HolidayCalendar, load_public_holidays
from award_agent.rules.rates import (
    RateBook,
    default_rate_book,
)

PROCESSED = Path(__file__).resolve().parents[2] / "data" / "processed"


@pytest.fixture(scope="session")
def calendar() -> HolidayCalendar:
    return load_public_holidays(PROCESSED / "victorian_public_holidays_2019_2028.ics")


@pytest.fixture(scope="session")
def rate_book() -> RateBook:
    return default_rate_book()
