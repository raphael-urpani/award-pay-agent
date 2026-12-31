"""Fixtures for the app's tests (stage 7, docs/design/app.md section 2).
No test calls a model API (tests/conftest.py sets ALLOW_MODEL_REQUESTS=False)."""

import asyncio
import json
from pathlib import Path

import pytest

from award_agent.extraction.agent import Document, extract_case, replay_model
from award_agent.extraction.normalise import normalise
from award_agent.rules.holidays import HolidayCalendar, load_public_holidays
from award_agent.rules.rates import (
    RateBook,
    default_rate_book,
)
from award_agent.synthetic.load import load_cases

ROOT = Path(__file__).resolve().parents[2]
PROCESSED = ROOT / "data" / "processed"
DEV_DIR = ROOT / "data" / "synthetic" / "dev"
RECORDINGS = ROOT / "tests" / "extraction" / "recordings" / "claude-sonnet-5-5"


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
def extracted(dev_cases):
    """Each dev case's layer 1 and layer 2, from its committed Sonnet
    extraction recordings (replay_model ignores the documents)."""

    def one(case):
        models = {
            kind: replay_model(
                json.dumps(
                    json.loads(
                        (RECORDINGS / f"{case.case_id}-{kind}.json").read_text()
                    )["responses"]
                )
            )
            for kind in ("payslip", "roster")
        }
        empty = {k: Document(k, b"", "application/pdf") for k in models}
        extraction = asyncio.run(
            extract_case(empty["payslip"], empty["roster"], models)
        )
        return extraction, normalise(
            extraction.payslip.output, extraction.roster.output
        )

    return {case.case_id: one(case) for case in dev_cases}


@pytest.fixture
def uploads(monkeypatch):
    """Stands in for the browser side of the upload component: the next run
    sees `queue[0]` as submitted, once."""
    queue: list = []

    from types import SimpleNamespace

    from award_agent.app import upload

    def mount(key):
        import streamlit as st

        st.caption("UPLOAD COMPONENT")
        return SimpleNamespace(submitted=queue.pop(0) if queue else None)

    monkeypatch.setattr(upload, "mount", mount)
    return queue
