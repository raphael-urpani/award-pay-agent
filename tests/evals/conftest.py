"""Fixtures for the stage 6c tests: the live-run tools, built with stand-ins.
No test calls a model API (tests/conftest.py sets ALLOW_MODEL_REQUESTS=False)."""

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "extraction"))
sys.path.insert(0, str(TESTS / "agent"))

from award_agent.rules.holidays import HolidayCalendar, load_public_holidays
from award_agent.rules.rates import (
    RateBook,
    default_rate_book,
)
from award_agent.synthetic.load import load_cases

ROOT = TESTS.parent
PROCESSED = ROOT / "data" / "processed"
DEV_DIR = ROOT / "data" / "synthetic" / "dev"


@pytest.fixture(scope="session")
def rate_book() -> RateBook:
    return default_rate_book()


@pytest.fixture(scope="session")
def calendar() -> HolidayCalendar:
    return load_public_holidays(PROCESSED / "victorian_public_holidays_2019_2028.ics")


@pytest.fixture(scope="session")
def dev_cases():
    return load_cases(DEV_DIR)


@pytest.fixture(scope="session")
def cases_by_id(dev_cases):
    return {c.case_id: c for c in dev_cases}


@pytest.fixture
def ledger_path(tmp_path) -> Path:
    """An empty ledger in a temporary folder: tests never write the real one."""
    from award_agent.evals.spend import Ledger

    path = tmp_path / "ledger.csv"
    Ledger(path).create()
    return path
