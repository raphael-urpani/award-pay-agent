"""Fixes from the second live explanation run (2026-12-23, claude-sonnet-5-5,
prompt e9f0496a7793): 4 of 5 passed first time.

- Both DEV-0050 attempts were rejected for "paid correctly", but they said a
  named line was paid correctly, which is true in an underpaid case. Only a
  claim about the whole pay contradicts an underpaid outcome.
- DEV-0015 (can't check) said the other shifts "looked fine", but nothing
  is compared shift by shift when the pay can't be checked.

The texts are the exact recorded attempts, kept in
tests/agent/data/live_run_20261223_attempts.json (the recordings are archived
under evals/runs/agent/20261223T001245320013Z-agent-claude-sonnet-5-5/)."""

import asyncio
import json
from pathlib import Path

import pytest
from agent_standins import documents, perfect_models

from award_agent.agent.explain import INSTRUCTIONS, PROMPT_VERSION, Explainer
from award_agent.agent.flow import run_agent
from award_agent.agent.grounding import check_grounding
from award_agent.evals.simulated_user import MainUser
from award_agent.extraction.verdict import Outcome
from award_agent.synthetic.load import agent_inputs

ATTEMPTS = json.loads(
    (Path(__file__).parent / "data" / "live_run_20261223_attempts.json").read_text(
        encoding="utf-8"
    )
)["attempts"]
LAST_PROMPT_VERSION = "e9f0496a7793"  # the prompt the second run used


def attempt(case_id: str, n: int) -> str:
    return next(
        a["text"] for a in ATTEMPTS if a["case_id"] == case_id and a["attempt"] == n
    )


@pytest.fixture(scope="module")
def results(cases_by_id, rendered, rate_book, calendar):
    out = {}
    for case_id in ("DEV-0050", "DEV-0015"):
        payslip, roster = documents(rendered[case_id])
        out[case_id] = asyncio.run(
            run_agent(
                payslip,
                roster,
                models=perfect_models(rendered[case_id]),
                user=MainUser(agent_inputs(cases_by_id[case_id])),
                rate_book=rate_book,
                calendar=calendar,
                explainer=Explainer(None),
            )
        ).result
    return out


# --- "Paid correctly" about named lines, in an underpaid case ----------------------------


@pytest.mark.parametrize("n", [1, 2])
def test_both_recorded_dev_0050_attempts_now_pass(results, n):
    r = results["DEV-0050"]
    assert r.outcome is Outcome.UNDERPAID
    report = check_grounding(attempt("DEV-0050", n), r)
    assert report.passed, report.failures


@pytest.mark.parametrize(
    "text",
    [
        (
            "Your Saturday hours, Sunday hours and the late-night addition were all "
            "paid correctly."
        ),
        "Your Sunday hours were paid correctly.",
        "You were paid correctly for your Saturday hours.",
    ],
)
def test_a_named_line_paid_correctly_is_allowed_when_underpaid(results, text):
    assert check_grounding(text, results["DEV-0050"]).contradictions == ()


@pytest.mark.parametrize(
    "text",
    [
        "You were paid correctly.",
        "Your pay for this period was correct.",
        "Your pay was correct.",
        "The pay is correct.",
        "You were correctly paid.",
    ],
)
def test_the_whole_pay_paid_correctly_still_contradicts_underpaid(results, text):
    report = check_grounding(text, results["DEV-0050"])
    assert report.contradictions, text
    assert not report.passed


# --- Can't check: priced shifts are only what was due -------------------------------


def test_the_recorded_looked_fine_attempt_now_fails(results):
    r = results["DEV-0015"]
    assert r.outcome is Outcome.CANT_CHECK
    report = check_grounding(attempt("DEV-0015", 1), r)
    assert not report.passed
    assert report.contradictions == ("looked fine",)


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("The other four shifts looked fine.", "looked fine"),
        ("The other shifts were fine.", "were fine"),
        ("The other shifts were paid correctly.", "paid correctly"),
    ],
)
def test_fine_or_paid_correctly_contradicts_cant_check(results, text, found):
    report = check_grounding(text, results["DEV-0015"])
    assert found in report.contradictions


def test_what_was_due_for_the_other_shifts_is_allowed_when_cant_check(results):
    text = (
        "I worked out what was due for the other shifts: $32.18 an hour on "
        "20 January 2027, 6.5 hours, $209.17."
    )
    assert check_grounding(text, results["DEV-0015"]).contradictions == ()


# --- The prompt ------------------------------------------------------------------------


def test_the_prompt_says_how_to_describe_priced_shifts_when_cant_check():
    assert PROMPT_VERSION != LAST_PROMPT_VERSION
    assert "I worked out what was due for the other shifts" in INSTRUCTIONS
    for phrase in ("paid correctly", "looked fine", "matched"):
        assert phrase in INSTRUCTIONS
