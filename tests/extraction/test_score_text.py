"""Layer 1 text comparison (decision 35): dash variants are typographic, so
an en dash, an em dash and a hyphen count as the same character. Anything
else must still match exactly, apart from runs of whitespace."""

import pytest

from award_agent.extraction.models import Read, ReadStatus
from award_agent.extraction.score import FieldOutcome, _read_outcome
from award_agent.rendering.truth import Printed, Shown


def printed(text):
    return Printed(status=Shown.PRINTED, text=text)


def read(text):
    return Read(status=ReadStatus.READ, text=text)


@pytest.mark.parametrize(
    ("shown", "returned"),
    [
        ("Full-time – L6", "Full-time - L6"),  # en dash read as a hyphen
        ("Full-time – L6", "Full-time — L6"),  # en dash read as an em dash
        ("Full-time - L6", "Full-time – L6"),  # and the other way round
        ("Part-time — L1", "Part-time - L1"),
        ("Full-time – L6", "Full-time  –  L6"),  # whitespace runs, as before
    ],
)
def test_dash_variants_are_the_same_character(shown, returned):
    assert _read_outcome(printed(shown), read(returned)) is FieldOutcome.CORRECT


@pytest.mark.parametrize(
    ("shown", "returned"),
    [
        ("Full-time – L6", "Full-time L6"),  # a dash dropped is a difference
        ("Full-time – L6", "Full-time – L5"),
        ("Full-time – L6", "Full-time ~ L6"),
        ("$227.24", "$227.24-"),
        ("6:30 pm", "6:30 pm –"),
    ],
)
def test_other_differences_are_still_wrong(shown, returned):
    assert _read_outcome(printed(shown), read(returned)) is FieldOutcome.WRONG
