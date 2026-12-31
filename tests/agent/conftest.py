"""Fixtures for the end-to-end agent tests (stage 6b): the real processed
data, the dev set, every dev case's documents built in memory, and stand-in
models. No test calls a model API (tests/conftest.py)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extraction"))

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
def cases_by_id(dev_cases):
    return {c.case_id: c for c in dev_cases}


@pytest.fixture(scope="session")
def rendered(dev_cases, rate_book):
    """case_id -> (payslip Document, roster Document) from the renderer."""
    out = {}
    for case in dev_cases:
        inputs = agent_inputs(case)
        choice = choose(case.case_id, inputs.employment_type, RENDER_SEED)
        out[case.case_id] = build_documents(inputs, choice, rate_book)
    return out


@pytest.fixture(scope="session")
def needed_gap_ids(dev_cases):
    ids = []
    for case in dev_cases:
        choice = choose(case.case_id, case.employee.employment_type, RENDER_SEED)
        if choice.gap is not None and choice.gap.needed:
            ids.append(case.case_id)
    return ids


@pytest.fixture
def dev_inputs(rendered):
    """Layer 2 for DEV-0001, read perfectly."""
    from extraction_standins import extraction_from_truth

    from award_agent.extraction.normalise import normalise

    payslip, roster = rendered["DEV-0001"]
    return normalise(
        extraction_from_truth(payslip.truth), extraction_from_truth(roster.truth)
    )
