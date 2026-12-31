"""Fixtures for the extraction tests: the real rate files and processed data, the dev set,
and every dev case's documents built in memory (data/synthetic/dev/rendered/
is git-ignored, so CI doesn't have it)."""

from pathlib import Path

import pytest

from award_agent.rendering.choose import RENDER_SEED, choose
from award_agent.rendering.render import build_documents
from award_agent.rules.holidays import HolidayCalendar, load_public_holidays
from award_agent.rules.rates import (
    RateBook,
    default_rate_book,
)
from award_agent.synthetic.load import agent_inputs, load_cases

ROOT = Path(__file__).resolve().parents[2]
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
def rendered(dev_cases, rate_book):
    """case_id -> (payslip Document, roster Document) from the renderer."""
    out = {}
    for case in dev_cases:
        inputs = agent_inputs(case)
        choice = choose(case.case_id, inputs.employment_type, RENDER_SEED)
        out[case.case_id] = build_documents(inputs, choice, rate_book)
    return out
