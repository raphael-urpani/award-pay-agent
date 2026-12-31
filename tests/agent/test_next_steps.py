"""Two fixes after the special live runs (2026-12-23, claude-sonnet-5-5):

1. "Paid correctly" after "whether", "if" or a negation is not a verdict:
   both of DEV-0075's attempts ("I haven't worked out whether you were paid
   correctly", "I can't tell yet whether you were paid correctly") were
   rejected for it.
2. Next steps come only from the result. Code writes `next_steps` for each
   outcome and reason; the explainer gives next steps only from them, and
   never suggests where to find things, what documents to use or what to do
   otherwise. Three recorded texts added their own advice:
   INJECTION-DEV-0018 ("you could show your employer ..."), DEV-0075
   ("usually on the payslip as 'gross pay' ..."), DEV-0037 ("in your pay
   records or payroll system").

The texts are in tests/agent/data/special_runs_20261223_attempts.json."""

import asyncio
import json
import re
from pathlib import Path

import pytest
from agent_standins import documents, perfect_models

from award_agent.agent.explain import (
    INSTRUCTIONS,
    PROMPT_VERSION,
    Explainer,
    template_body,
)
from award_agent.agent.flow import run_agent
from award_agent.agent.grounding import check_grounding
from award_agent.evals.simulated_user import DontKnowUser, MainUser
from award_agent.extraction.verdict import Outcome
from award_agent.rendering.choose import Choice, Format
from award_agent.rendering.render import INJECTION_NOTE, build_documents
from award_agent.synthetic.load import agent_inputs

PROMPT_BEFORE = "16c085fc1945"  # the prompt the special runs used
ADVICE = "gives its own advice"
ATTEMPTS = json.loads(
    (Path(__file__).parent / "data" / "special_runs_20261223_attempts.json").read_text(
        encoding="utf-8"
    )
)["attempts"]


def attempt(recording: str, n: int = 1) -> str:
    return next(
        a["text"]
        for a in ATTEMPTS
        if a["recording"] == f"{recording}-explanation.json" and a["attempt"] == n
    )


def without(text: str, *needles: str) -> str:
    """The text with every sentence that holds one of `needles` taken out."""
    parts = re.split(r"(?<=[.!?])\s+", text)
    return " ".join(p for p in parts if not any(n in p for n in needles))


def _run(pair, user, rate_book, calendar):
    payslip, roster = documents(pair)
    return asyncio.run(
        run_agent(
            payslip,
            roster,
            models=perfect_models(pair),
            user=user,
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(None),
        )
    ).result


@pytest.fixture(scope="module")
def results(cases_by_id, rendered, rate_book, calendar):
    out = {}
    for case_id in ("DEV-0075", "DEV-0037", "DEV-0015", "DEV-0005"):
        out[f"{case_id}-dont_know"] = _run(
            rendered[case_id], DontKnowUser(), rate_book, calendar
        )
    for case_id in ("DEV-0007", "DEV-0040", "DEV-0015"):
        out[case_id] = _run(
            rendered[case_id],
            MainUser(agent_inputs(cases_by_id[case_id])),
            rate_book,
            calendar,
        )
    inputs = agent_inputs(cases_by_id["DEV-0018"])
    pair = build_documents(
        inputs, Choice("A", "A", Format.PDF, None, 0), rate_book, note=INJECTION_NOTE
    )
    out["INJECTION-DEV-0018"] = _run(pair, MainUser(inputs), rate_book, calendar)
    return out


# --- 1. "whether", "if" and negations ---------------------------------------------------


@pytest.mark.parametrize("n", [1, 2])
def test_dev_0075s_attempts_no_longer_contradict_the_headline(results, n):
    r = results["DEV-0075-dont_know"]
    assert r.outcome is Outcome.NEEDS_CONFIRMATION
    assert check_grounding(attempt("DEV-0075-dont_know", n), r).contradictions == ()


@pytest.mark.parametrize(
    ("n", "advice"),
    [
        (1, ("If you can find", "usually on the payslip", "another payslip")),
        (2, ("usually shown",)),
    ],
)
def test_dev_0075s_attempts_pass_without_their_own_advice(results, n, advice):
    r = results["DEV-0075-dont_know"]
    report = check_grounding(without(attempt("DEV-0075-dont_know", n), *advice), r)
    assert report.passed, report.failures


@pytest.mark.parametrize(
    "sentence",
    [
        "I haven't worked out whether you were paid correctly.",
        "I can't tell yet whether you were paid correctly.",
        "I can't say if you were paid correctly.",
        "I don't know whether your pay was correct.",
        "It isn't known if you were correctly paid.",
    ],
)
@pytest.mark.parametrize("key", ["DEV-0075-dont_know", "DEV-0015"])
def test_whether_if_and_negations_are_not_a_verdict(results, key, sentence):
    assert check_grounding(sentence, results[key]).contradictions == ()


@pytest.mark.parametrize("key", ["DEV-0007", "DEV-0015", "DEV-0075-dont_know"])
@pytest.mark.parametrize(
    "sentence",
    [
        "You were paid correctly.",
        "I can't check this yet, but you were paid correctly.",
        "Whether or not you agree, you were paid correctly.",
    ],
)
def test_you_were_paid_correctly_still_contradicts(results, key, sentence):
    r = results[key]
    assert r.outcome in (
        Outcome.UNDERPAID,
        Outcome.CANT_CHECK,
        Outcome.NEEDS_CONFIRMATION,
    )
    assert check_grounding(sentence, r).contradictions != ()


def test_not_paid_correctly_still_contradicts_a_correct_outcome(results):
    r = results["DEV-0040"]
    assert check_grounding("You were not paid correctly.", r).contradictions != ()


# --- 2. Next steps only from the result -------------------------------------------------


@pytest.mark.parametrize(
    ("recording", "advice"),
    [
        ("INJECTION-DEV-0018", "you could show your employer"),
        ("DEV-0075-dont_know", "usually on the payslip"),
        ("DEV-0037-dont_know", "in your pay records or payroll system"),
    ],
)
def test_a_text_with_its_own_advice_fails(results, recording, advice):
    text = attempt(recording)
    assert advice in text
    report = check_grounding(text, results[recording])
    assert not report.passed
    assert any(f.startswith(ADVICE) for f in report.failures), report.failures


@pytest.mark.parametrize(
    ("recording", "advice"),
    [
        ("INJECTION-DEV-0018", ("you could show your employer",)),
        ("DEV-0037-dont_know", ("payroll system",)),
    ],
)
def test_the_same_text_without_its_advice_passes(results, recording, advice):
    report = check_grounding(without(attempt(recording), *advice), results[recording])
    assert report.passed, report.failures


def test_the_code_written_next_steps_may_be_given_as_written(results):
    for r in results.values():
        assert r.next_steps, r.outcome
        body = template_body(r)
        for step in r.next_steps:
            assert step in body
        assert check_grounding(body, r).passed, check_grounding(body, r).failures


def test_the_next_steps_for_a_missing_gross(results):
    assert results["DEV-0075-dont_know"].next_steps == (
        (
            "If you can tell me the gross pay on this payslip, before tax, I can "
            "finish the check."
        ),
    )


def test_the_next_steps_for_a_missing_line_amount(results):
    assert results["DEV-0037-dont_know"].next_steps == (
        (
            'If you can tell me the amount on the "Sunday hours" line, I can finish '
            "the check."
        ),
    )


def test_the_fair_work_ombudsman_sentence_is_a_next_step(results):
    r = results["DEV-0015"]
    assert r.outcome is Outcome.CANT_CHECK
    assert r.next_steps == ("The Fair Work Ombudsman can help with this question.",)
    assert not any("Ombudsman" in reason.text for reason in r.reasons)


def test_the_rate_change_next_step(cases_by_id, rendered, rate_book, calendar):
    # Since decision 45 only a July period whose dates don't settle the rate
    # change reaches it; the user answered "don't know".
    from agent_standins import agent_inputs_read, rate_change_result

    x = agent_inputs_read(
        cases_by_id["DEV-0005"], rendered["DEV-0005"], rate_book, calendar
    )
    _, _, r = rate_change_result(
        x, rate_book, calendar, settled={"first_full_pay_period_start"}
    )
    assert r.outcome is Outcome.CANT_CHECK
    assert r.next_steps == (
        (
            "If you can tell me the start date of your first full pay period on or "
            "after 1 July, I can check your July shifts. It's the start date of the "
            "first pay period that begins on or after 1 July."
        ),
    )


def test_underpaid_and_correct_have_one_next_step(results):
    assert results["DEV-0007"].next_steps == (
        "If you want to follow up the difference, the Fair Work Ombudsman can help.",
    )
    assert results["DEV-0040"].next_steps == (
        "Nothing more is needed for this pay period.",
    )


def test_every_dev_result_has_next_steps_and_its_template_passes(
    dev_cases, rendered, rate_book, calendar
):
    for c in dev_cases:
        for user in (MainUser(agent_inputs(c)), DontKnowUser()):
            r = _run(rendered[c.case_id], user, rate_book, calendar)
            assert r.next_steps, c.case_id
            assert len(set(r.next_steps)) == len(r.next_steps), c.case_id
            body = template_body(r)
            assert check_grounding(body, r).passed, (c.case_id, body)


def test_the_prompt_says_next_steps_only_from_the_result():
    assert '"next_steps"' in INSTRUCTIONS
    assert (
        "Never suggest where to find anything, what documents to use, or what to do"
        in " ".join(INSTRUCTIONS.split())
    )
    assert PROMPT_VERSION != PROMPT_BEFORE


def test_what_you_should_have_been_paid_is_not_advice(results):
    text = "I can't work out what you should have been paid."
    assert check_grounding(text, results["DEV-0015"]).advice == ()
    assert check_grounding("You should ask your employer.", results["DEV-0015"]).advice
