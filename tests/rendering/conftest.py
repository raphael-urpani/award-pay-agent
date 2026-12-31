"""Shared fixtures for the rendering tests: the real rate files and processed data and the dev set."""

from pathlib import Path

import pytest

from award_agent.rules.rates import (
    RateBook,
    default_rate_book,
)
from award_agent.synthetic.load import load_cases

ROOT = Path(__file__).resolve().parents[2]
PROCESSED = ROOT / "data" / "processed"
DEV_DIR = ROOT / "data" / "synthetic" / "dev"


@pytest.fixture(scope="session")
def rate_book() -> RateBook:
    return default_rate_book()


@pytest.fixture(scope="session")
def dev_cases():
    return load_cases(DEV_DIR)
