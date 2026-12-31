"""Decision 45 (2026-12-24): the payslip's own pay period decides July cases.

The pay guide: new rates apply from "The first full pay period starting on or
after 01 July 2026". The engine alone can't know when that is (decision 20),
but the agent and the answer key have the payslip's period dates:

- a period that starts on or after 1 July, and whose length matches the
  frequency (7 or 14 days), is itself a full pay period on or after 1 July,
  so the new rates apply to every shift in it, with no question asked;
- a period that starts before 1 July is on last year's rates, so its July
  shifts are can't check (no rates loaded for the date).

The user is asked only when the period dates are missing or unreadable."""

import asyncio
from datetime import date

import pytest
from agent_standins import documents, perfect_models

from award_agent.agent.explain import Explainer
from award_agent.agent.flow import evaluate, run_agent, run_on_inputs
from award_agent.evals.simulated_user import MainUser
from award_agent.extraction.models import Got, State
from award_agent.extraction.verdict import (
    Outcome,
    verdict_from_extracted,
    verdict_from_inputs,
)
from award_agent.rate_change import first_full_from_period
from award_agent.rules.models import CantCheckCode
from award_agent.synthetic.load import agent_inputs
from award_agent.synthetic.models import Frequency

JULY_CASES = (
    "DEV-0005",
    "DEV-0028",
    "DEV-0049",
    "DEV-0137",
    "DEV-0148",
    "DEV-0173",
    "DEV-0200",
)
W, F = Frequency.WEEKLY, Frequency.FORTNIGHTLY


# --- The rule ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "start,end,frequency,first_full",
    [
        # Starts on or after 1 July: the first full period is this one or an
        # earlier one in the same cycle, never later.
        (date(2026, 7, 6), date(2026, 7, 12), W, date(2026, 7, 6)),
        (date(2026, 7, 13), date(2026, 7, 19), W, date(2026, 7, 6)),
        (date(2026, 7, 13), date(2026, 7, 26), F, date(2026, 7, 13)),
        (date(2026, 7, 20), date(2026, 8, 2), F, date(2026, 7, 6)),
        (date(2026, 7, 1), date(2026, 7, 7), W, date(2026, 7, 1)),
        # Starts before 1 July with July days: the next period is the first
        # full one, so this one is on last year's rates.
        (date(2026, 6, 29), date(2026, 7, 5), W, date(2026, 7, 6)),
        (date(2026, 6, 22), date(2026, 7, 5), F, date(2026, 7, 6)),
        (date(2026, 6, 24), date(2026, 7, 7), F, date(2026, 7, 8)),
        # The frequency isn't printed: the length alone (7 or 14 days).
        (date(2026, 7, 6), date(2026, 7, 12), None, date(2026, 7, 6)),
    ],
)
def test_the_first_full_pay_period_comes_from_the_period(
    start, end, frequency, first_full
):
    assert first_full_from_period(start, end, frequency) == first_full


@pytest.mark.parametrize(
    "start,end,frequency",
    [
        (date(2026, 12, 7), date(2026, 12, 13), W),  # no July day: not needed
        (date(2026, 6, 1), date(2026, 6, 14), F),
        (date(2026, 7, 6), date(2026, 7, 15), None),  # 10 days
        (date(2026, 7, 6), date(2026, 7, 12), F),  # 7 days, printed fortnightly
        (date(2026, 7, 1), date(2026, 7, 31), None),  # monthly (decision 44)
    ],
)
def test_no_first_full_pay_period_without_a_weekly_or_fortnightly_july_period(
    start, end, frequency
):
    assert first_full_from_period(start, end, frequency) is None


# --- The agent ------------------------------------------------------------------------


def _agent(case, rendered, rate_book, calendar):
    pair = rendered[case.case_id]
    payslip, roster = documents(pair)
    return asyncio.run(
        run_agent(
            payslip,
            roster,
            models=perfect_models(pair),
            user=MainUser(agent_inputs(case)),
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(None),
        )
    )


@pytest.fixture(scope="module")
def july_runs(cases_by_id, rendered, rate_book, calendar):
    return {
        c: _agent(cases_by_id[c], rendered, rate_book, calendar) for c in JULY_CASES
    }


@pytest.mark.parametrize("case_id", JULY_CASES)
def test_a_july_period_is_checked_at_the_new_rates_with_no_question(july_runs, case_id):
    run = july_runs[case_id]
    assert run.outcome is Outcome.CORRECT
    assert run.rounds == ()  # nothing asked
    assert run.result.expected_gross == run.result.paid_gross


def _period(x, start, end, frequency=None):
    return x.model_copy(
        update={
            "period_start": Got(state=State.VALUE, value=start, source=str(start)),
            "period_end": Got(state=State.VALUE, value=end, source=str(end)),
            "roster_period_start": Got(state=State.NOT_SHOWN),
            "roster_period_end": Got(state=State.NOT_SHOWN),
            "frequency": Got(state=State.VALUE, value=frequency, source="x")
            if frequency
            else Got(state=State.NOT_SHOWN),
        }
    )


def test_a_period_starting_before_1_july_is_can_t_check_no_rates(
    july_runs, rate_book, calendar
):
    # DEV-0049's shifts are 7 to 9 July 2026; put them in a fortnight that
    # began on 29 June, before the new rates.
    x = july_runs["DEV-0049"].inputs
    x = _period(x, date(2026, 6, 29), date(2026, 7, 12), F)
    ev = evaluate(x, set(), rate_book, calendar)
    assert ev.outcome is Outcome.CANT_CHECK
    codes = {r.code for res in ev.results for r in res.reasons}
    assert codes == {CantCheckCode.NO_RATES_FOR_DATE}
    v = verdict_from_extracted(x, rate_book, calendar)
    assert v.outcome is Outcome.CANT_CHECK
    assert v.reasons == (CantCheckCode.NO_RATES_FOR_DATE.value,)


@pytest.mark.parametrize("state", [State.NOT_SHOWN, State.UNREADABLE])
def test_missing_period_dates_are_asked_for_not_the_first_full_period(
    july_runs, cases_by_id, rate_book, calendar, state
):
    x = july_runs["DEV-0049"].inputs.model_copy(
        update={"period_start": Got(state=state)}
    )
    run = asyncio.run(
        run_on_inputs(
            x,
            user=MainUser(agent_inputs(cases_by_id["DEV-0049"])),
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(None),
        )
    )
    first = run.rounds[0].questions
    targets = {q.target for q in first} | {i.target for q in first for i in q.items}
    assert "period_start" in targets
    assert "first_full_pay_period_start" not in targets
    # The user gives the date, and the period then decides the rates.
    assert run.outcome is Outcome.CORRECT


def test_the_extraction_verdict_agrees(july_runs, rate_book, calendar):
    for run in july_runs.values():
        assert verdict_from_extracted(run.inputs, rate_book, calendar).outcome is (
            Outcome.CORRECT
        )


# --- The answer key -------------------------------------------------------------------


@pytest.mark.parametrize("case_id", JULY_CASES)
def test_the_answer_key_applies_the_new_rates(
    cases_by_id, rate_book, calendar, case_id
):
    case = cases_by_id[case_id]
    pp = case.pay_period
    assert case.answer.expected_verdict.value == "correct"
    assert case.answer.underpayment == 0
    # The case data is unchanged: the period itself decides (decision 45).
    assert pp.first_full_pay_period_start is None
    assert first_full_from_period(pp.start, pp.end, pp.frequency) is not None
    assert "cant_check:rate_change_pay_period" not in case.meta.tags
    assert "rate_change:period_from_1_july" in case.meta.tags
    v = verdict_from_inputs(agent_inputs(case), rate_book, calendar)
    assert v.outcome is Outcome.CORRECT


def test_no_dev_case_is_can_t_check_for_the_rate_change(dev_cases):
    for case in dev_cases:
        for shift in case.answer.shifts:
            assert CantCheckCode.RATE_CHANGE_PAY_PERIOD not in shift.reasons, (
                case.case_id
            )


def test_decision_45_is_recorded_and_20_points_to_it():
    from pathlib import Path

    text = (Path(__file__).parents[2] / "docs" / "decisions.md").read_text()
    assert "## 45." in text
    d45 = text[text.index("## 45.") :]
    assert "The first full pay period starting on or after 01 July 2026" in d45
    d20 = text[text.index("## 20.") : text.index("## 21.")]
    assert "decision 45" in d20.lower()
