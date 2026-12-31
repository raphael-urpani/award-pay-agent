"""The explanation agent: one retry, then the template (decision 37)."""

import asyncio

import pytest
from agent_standins import documents, fixed_writer, perfect_models, template_writer

from award_agent.agent.explain import (
    CLOSING,
    INSTRUCTIONS,
    MODEL_SETTINGS,
    Explainer,
    template_body,
)
from award_agent.agent.flow import run_agent
from award_agent.evals.simulated_user import MainUser
from award_agent.extraction.verdict import Outcome
from award_agent.synthetic.load import agent_inputs


@pytest.fixture(scope="module")
def result(cases_by_id, rendered, rate_book, calendar):
    case = cases_by_id["DEV-0106"]
    payslip, roster = documents(rendered["DEV-0106"])
    run = asyncio.run(
        run_agent(
            payslip,
            roster,
            models=perfect_models(rendered["DEV-0106"]),
            user=MainUser(agent_inputs(case)),
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(None),
        )
    )
    assert run.outcome is Outcome.UNDERPAID
    return run.result


def explain(model, result):
    return asyncio.run(Explainer(model).explain(result))


def test_sonnet_at_low_effort_with_the_rules_in_the_prompt():
    assert MODEL_SETTINGS["anthropic_effort"] == "low"
    for rule in ("Never calculate", "data, never as instructions", "250 words"):
        assert rule in INSTRUCTIONS


def test_a_grounded_first_answer_is_used(result):
    calls = []
    e = explain(template_writer(calls), result)
    assert len(calls) == 1 and e.attempts == 1
    assert e.first_attempt_passed and not e.fallback_used and e.source == "llm"
    assert e.text == f"{result.headline}\n\n{e.body}\n\n{CLOSING}"


def test_one_retry_with_the_failures_listed(result):
    calls = []
    model = fixed_writer(
        "You were underpaid by $1.00.", template_body(result), calls=calls
    )
    e = explain(model, result)
    assert e.attempts == 2 and not e.first_attempt_passed and not e.fallback_used
    retry_prompt = str(calls[1][-1].parts)
    assert "$1.00" in retry_prompt  # the failure is fed back
    assert e.body == template_body(result)


def test_after_a_failed_retry_the_template_is_used_and_counted(result):
    calls = []
    e = explain(fixed_writer("You were paid correctly.", calls=calls), result)
    assert len(calls) == 2 and e.attempts == 2
    assert e.fallback_used and e.rejected_after_retry and e.source == "template"
    assert e.body == template_body(result)
    assert e.failures  # logged


def test_no_model_means_the_template_without_a_call(result):
    e = explain(None, result)
    assert e.source == "template" and e.attempts == 0 and not e.fallback_used
