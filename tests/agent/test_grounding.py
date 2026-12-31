"""The grounding check (agent design 3.4; decision 37)."""

import asyncio

import pytest
from agent_standins import documents, perfect_models, template_writer

from award_agent.agent.explain import Explainer, template_body
from award_agent.agent.flow import run_agent
from award_agent.agent.grounding import check_grounding
from award_agent.evals.simulated_user import DontKnowUser, MainUser
from award_agent.extraction.verdict import Outcome
from award_agent.synthetic.load import agent_inputs


@pytest.fixture(scope="module")
def runs(dev_cases, rendered, rate_book, calendar):
    out = {}
    for user_name, make in (
        ("main", lambda c: MainUser(agent_inputs(c))),
        ("dont_know", lambda c: DontKnowUser()),
    ):
        for case in dev_cases:
            payslip, roster = documents(rendered[case.case_id])
            out[(user_name, case.case_id)] = asyncio.run(
                run_agent(
                    payslip,
                    roster,
                    models=perfect_models(rendered[case.case_id]),
                    user=make(case),
                    rate_book=rate_book,
                    calendar=calendar,
                    explainer=Explainer(template_writer()),
                )
            )
    return out


def underpaid(runs):
    return next(
        r.result
        for (u, _), r in runs.items()
        if u == "main" and r.outcome is Outcome.UNDERPAID
    )


def test_the_template_passes_on_every_dev_case(runs):
    outcomes = set()
    for key, run in runs.items():
        report = check_grounding(template_body(run.result), run.result)
        assert report.passed, (key, report)
        outcomes.add(run.result.outcome)
    assert outcomes == set(Outcome)  # all four kinds of result were checked


def test_a_correct_explanation_passes(runs):
    result = underpaid(runs)
    assert check_grounding(template_body(result), result).passed


def test_one_wrong_number_is_rejected(runs):
    result = underpaid(runs)
    body = template_body(result)
    amount = f"${result.underpayment:,}"
    wrong = f"${result.underpayment + 1:,}"
    report = check_grounding(body.replace(amount, wrong, 1), result)
    assert not report.passed
    assert any(wrong.lstrip("$") in u for u in report.unknown)


def test_an_invented_clause_is_rejected(runs):
    result = underpaid(runs)
    report = check_grounding(template_body(result) + " See also cl. 25.1.", result)
    assert not report.passed and "cl. 25.1" in " ".join(report.unknown)


def test_a_verdict_that_contradicts_the_headline_is_rejected(runs):
    result = underpaid(runs)
    report = check_grounding(
        template_body(result) + " You were paid correctly.", result
    )
    assert not report.passed and report.contradictions


def test_a_missing_required_item_is_rejected(runs):
    result = underpaid(runs)
    report = check_grounding("Some of your shifts were paid at the wrong rate.", result)
    assert not report.passed
    assert f"${result.underpayment:,}" in report.missing


@pytest.mark.parametrize(
    "extra",
    [
        "You worked 99 hours.",
        "That was on 30 February.",
        "Your shift started at 3:17am.",
        "This is 300% of the rate.",
        "That is two hours more.",
    ],
)
def test_every_kind_of_number_is_checked(runs, extra):
    result = underpaid(runs)
    assert not check_grounding(template_body(result) + " " + extra, result).passed


def test_the_award_name_and_its_year_are_allowed(runs):
    result = underpaid(runs)
    body = (
        template_body(result)
        + " This is under the Restaurant Industry Award 2020 [MA000119]."
    )
    assert check_grounding(body, result).passed
