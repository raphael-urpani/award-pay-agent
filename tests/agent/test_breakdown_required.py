"""Grounding requires the code-written breakdown (after the third live run).

In an underpaid outcome the last statement says how the underpayment is made
up. The explanation must contain it word for word; whitespace, line breaks
and markdown such as ** don't count. Without it the text fails grounding
("missing the code-written breakdown"), so the usual retry and then the
template apply.

The texts are the third live run's recorded attempts (prompt c9179a6b00cf,
before the breakdown existed), kept in
tests/agent/data/live_run_20261223_third_attempts.json."""

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import pytest
from agent_standins import documents, fixed_writer, perfect_models

from award_agent.agent.explain import Explainer, template_body
from award_agent.agent.flow import run_agent
from award_agent.agent.grounding import check_grounding
from award_agent.agent.result import LineResult, parts_sentence
from award_agent.evals.simulated_user import MainUser
from award_agent.extraction.verdict import Outcome
from award_agent.synthetic.load import agent_inputs
from award_agent.synthetic.models import LineKind

MISSING = "missing the code-written breakdown"
ATTEMPTS = json.loads(
    (
        Path(__file__).parent / "data" / "live_run_20261223_third_attempts.json"
    ).read_text(encoding="utf-8")
)["attempts"]


def attempt(case_id: str, n: int = 1) -> str:
    return next(
        a["text"] for a in ATTEMPTS if a["case_id"] == case_id and a["attempt"] == n
    )


@pytest.fixture(scope="module")
def results(cases_by_id, rendered, rate_book, calendar):
    out = {}
    for case_id in ("DEV-0006", "DEV-0007", "DEV-0040", "DEV-0050"):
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


def test_the_recorded_text_without_the_breakdown_fails(results):
    r = results["DEV-0007"]
    report = check_grounding(attempt("DEV-0007"), r)
    assert not report.passed
    assert MISSING in report.failures


def test_the_same_text_with_the_breakdown_passes(results):
    r = results["DEV-0007"]
    text = attempt("DEV-0007") + "\n\n" + r.statements[-1]
    assert check_grounding(text, r).passed


def test_markdown_and_line_breaks_inside_the_breakdown_are_ignored(results):
    r = results["DEV-0007"]
    assert r.statements[-1] == (
        "The $241.12 is $184.00 short on ordinary hours plus $57.12 short on "
        "Saturday hours."
    )
    text = attempt("DEV-0007") + (
        "\n\n**The $241.12 is $184.00 short on ordinary hours**\n"
        "plus   $57.12 short on *Saturday hours*."
    )
    assert check_grounding(text, r).passed


@pytest.mark.parametrize(
    "reworded",
    [
        (
            "The $241.12 is made up of $184.00 short on ordinary hours plus $57.12 "
            "short on Saturday hours."
        ),
        (
            "The $241.12 is $184.00 short on ordinary hours and $57.12 short on "
            "Saturday hours."
        ),
        (
            "The $241.12 is $57.12 short on Saturday hours plus $184.00 short on "
            "ordinary hours."
        ),
    ],
)
def test_a_reworded_breakdown_fails(results, reworded):
    r = results["DEV-0007"]
    report = check_grounding(attempt("DEV-0007") + "\n\n" + reworded, r)
    assert not report.passed
    assert MISSING in report.failures


def test_the_template_passes_and_fails_with_the_breakdown_removed(results):
    r = results["DEV-0007"]
    body = template_body(r)
    assert check_grounding(body, r).passed
    removed = body.replace(r.statements[-1], "")
    report = check_grounding(removed, r)
    assert report.failures == (MISSING,)


def test_a_wrong_line_case_needs_its_own_breakdown(results):
    r = results["DEV-0050"]
    body = template_body(r)
    assert check_grounding(body, r).passed
    report = check_grounding(body.replace(r.statements[-1], ""), r)
    assert report.failures == (MISSING,)


def test_other_outcomes_need_no_breakdown(results):
    r = results["DEV-0040"]
    assert r.outcome is Outcome.CORRECT
    assert check_grounding(attempt("DEV-0040"), r).passed


def test_a_missing_breakdown_is_retried_then_the_template_is_used(results):
    r = results["DEV-0007"]
    text = attempt("DEV-0007")
    explanation = asyncio.run(Explainer(fixed_writer(text, text)).explain(r))
    assert explanation.attempts == 2
    assert explanation.fallback_used
    assert explanation.source == "template"
    assert MISSING in explanation.failures


def test_a_missing_breakdown_put_right_on_the_retry_passes(results):
    r = results["DEV-0007"]
    text = attempt("DEV-0007")
    fixed = text + "\n\n" + r.statements[-1]
    explanation = asyncio.run(Explainer(fixed_writer(text, fixed)).explain(r))
    assert explanation.attempts == 2
    assert not explanation.fallback_used
    assert explanation.source == "llm"
    assert explanation.failures == (MISSING,)


# --- The single-line wording ---------------------------------------------------------------


def test_one_line_short_says_the_whole_shortfall_is_on_it(results):
    r = results["DEV-0006"]
    assert r.statements == ("The whole $5.90 shortfall is on the late-night addition.",)
    line = LineResult(
        kind=LineKind.SATURDAY,
        name="Saturday hours",
        unit="hours",
        difference=Decimal("57.12"),
        why=".",
    )
    assert parts_sentence((line,), Decimal("57.12")) == (
        "The whole $57.12 shortfall is on Saturday hours."
    )


# --- The first letter's case (after the fourth live run) ----------------------------------

FOURTH = json.loads(
    (
        Path(__file__).parent / "data" / "live_run_20261223_fourth_attempts.json"
    ).read_text(encoding="utf-8")
)["attempts"]


def fourth(case_id: str, n: int = 1) -> str:
    return next(
        a["text"] for a in FOURTH if a["case_id"] == case_id and a["attempt"] == n
    )


def test_dev_0050s_rejected_first_attempt_now_passes(results):
    # It wrote "To break it down: you were due $578.84 ..." with a small "y".
    r = results["DEV-0050"]
    text = fourth("DEV-0050", 1)
    assert "To break it down: you were due $578.84" in text
    assert check_grounding(text, r).passed


def test_only_the_first_letters_case_is_ignored(results):
    r = results["DEV-0007"]
    base = attempt("DEV-0007") + "\n\n"
    assert check_grounding(
        base + "So: the $241.12 is $184.00 short on ordinary hours plus $57.12 "
        "short on Saturday hours.",
        r,
    ).passed
    for wrong_case in (
        (
            "The $241.12 is $184.00 short on Ordinary hours plus $57.12 short on "
            "Saturday hours."
        ),
        (
            "The $241.12 is $184.00 short on ordinary hours plus $57.12 short on "
            "saturday hours."
        ),
        (
            "THE $241.12 is $184.00 short on ordinary hours plus $57.12 short on "
            "Saturday hours."
        ),
    ):
        report = check_grounding(base + wrong_case, r)
        assert MISSING in report.failures, wrong_case


def test_the_fourth_runs_texts_all_pass_now(results):
    for case_id in ("DEV-0007", "DEV-0040", "DEV-0050"):
        n = 2 if case_id == "DEV-0050" else 1
        assert check_grounding(fourth(case_id, n), results[case_id]).passed
