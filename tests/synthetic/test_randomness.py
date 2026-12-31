"""Randomness is always a random.Random passed in (design section 6)."""

import random
import re
from pathlib import Path

import pytest
from synth_helpers import sample_case

from award_agent.synthetic.errors import PLANTERS, ErrorNotApplicableError
from award_agent.synthetic.models import ErrorType

SOURCE = Path(__file__).resolve().parents[2] / "src" / "award_agent" / "synthetic"


def plant(case, rate_book, seed):
    wrong, error = PLANTERS[ErrorType.HOURS_UNDERPAID](
        case, rate_book, random.Random(seed)
    )
    return wrong.model_dump_json(), error.model_dump_json()


def test_same_seed_same_output(calendar, rate_book):
    case = sample_case("full_time", rate_book, calendar)
    assert plant(case, rate_book, 20261218) == plant(case, rate_book, 20261218)


def test_different_seed_different_output(calendar, rate_book):
    case = sample_case("full_time", rate_book, calendar)
    outputs = {plant(case, rate_book, seed) for seed in range(10)}
    assert len(outputs) > 1
    assert plant(case, rate_book, 1) != plant(case, rate_book, 2)


@pytest.mark.parametrize("error_type", list(ErrorType))
def test_no_global_random_state(calendar, rate_book, monkeypatch, error_type):
    def fail(*args, **kwargs):
        raise AssertionError("module-level random function used")

    for name in (
        "random",
        "choice",
        "choices",
        "randint",
        "randrange",
        "shuffle",
        "sample",
        "uniform",
        "seed",
    ):
        monkeypatch.setattr(random, name, fail)
    for name in ("part_time", "casual", "public_holiday", "full_time"):
        case = sample_case(name, rate_book, calendar)
        try:
            PLANTERS[error_type](case, rate_book, random.Random(3))
        except ErrorNotApplicableError:
            pass


def test_source_has_no_clock_or_global_random():
    for path in sorted(SOURCE.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for bad in (
            "datetime.now",
            "date.today",
            "datetime.today",
            "time.time(",
            "numpy",
        ):
            assert bad not in text, f"{bad} in {path.name}"
        # random may only be used as the random.Random type.
        assert not re.search(r"\brandom\.(?!Random\b)\w+", text), path.name
