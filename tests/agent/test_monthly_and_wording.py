"""Fixes before re-recording the 36 stale explanations (2026-12-23):

1. Monthly pay periods (award cl. 19.1, decision 44). An employer and an
   employee may agree to a monthly pay period. Version 1 doesn't check one:
   a payslip whose dates make a monthly period is "can't check" with its own
   reason, never a C3 failure. A period that is neither weekly, fortnightly
   nor monthly still fails C3.
2. "Or send a clearer photo." becomes "Or send a clearer copy." everywhere.
3. "It may be covered, blurred or cut off." is dropped from the unreadable
   message.
4. Casual Sunday lines use the per-level MAPD percentage: 150% for
   Introductory to Level 2 ("Sunday - Introductory to Level 2"), 175% for
   Levels 3 to 6 ("Sunday - Level 3 to 6")."""

import asyncio
from datetime import date

import pytest
from agent_standins import documents, perfect_models

from award_agent.agent import questions as q
from award_agent.agent.clauses import load_clauses, reason_clauses
from award_agent.agent.explain import Explainer, template_body
from award_agent.agent.flow import run_agent, run_on_inputs
from award_agent.agent.grounding import check_grounding
from award_agent.agent.result import LineKind
from award_agent.evals.simulated_user import MainUser
from award_agent.extraction.checks import monthly_period, run_checks
from award_agent.extraction.models import Got, State
from award_agent.extraction.verdict import Outcome, verdict_from_extracted
from award_agent.rules.models import CantCheckCode, DayKind, EmploymentType, Level
from award_agent.synthetic.load import agent_inputs
from award_agent.synthetic.models import Frequency

MONTHLY = CantCheckCode.MONTHLY_PAY_PERIOD


def _agent(pair, user, rate_book, calendar):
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
    )


@pytest.fixture(scope="module")
def dev_0040(cases_by_id, rendered, rate_book, calendar):
    """DEV-0040: casual Level 5, 7 to 13 December 2026, paid correctly."""
    inputs = agent_inputs(cases_by_id["DEV-0040"])
    return _agent(rendered["DEV-0040"], MainUser(inputs), rate_book, calendar)


def _period(x, start, end, frequency=None):
    """DEV-0040's extracted inputs with other pay period dates."""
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


def _c3(x):
    return next(c for c in run_checks(x) if c.code == "C3")


# --- 1. Monthly pay periods -------------------------------------------------------------


@pytest.mark.parametrize(
    "start,end",
    [
        (date(2026, 12, 1), date(2026, 12, 31)),  # a calendar month
        (date(2026, 11, 20), date(2026, 12, 19)),  # a month from the 20th
    ],
)
def test_a_monthly_period_passes_c3(dev_0040, start, end):
    x = _period(dev_0040.inputs, start, end)
    assert monthly_period(x)
    assert _c3(x).passed


@pytest.mark.parametrize(
    "start,end",
    [
        (date(2026, 12, 7), date(2026, 12, 16)),  # 10 days
        (date(2026, 12, 1), date(2026, 12, 30)),  # 30 days, not a month
        (date(2026, 12, 1), date(2027, 1, 31)),  # two months
    ],
)
def test_a_period_that_is_neither_weekly_fortnightly_nor_monthly_fails_c3(
    dev_0040, start, end
):
    x = _period(dev_0040.inputs, start, end)
    assert not monthly_period(x)
    assert not _c3(x).passed


def test_monthly_dates_with_a_weekly_frequency_still_fail_c3(dev_0040):
    x = _period(
        dev_0040.inputs, date(2026, 12, 1), date(2026, 12, 31), Frequency.WEEKLY
    )
    assert not monthly_period(x)
    assert not _c3(x).passed


@pytest.fixture(scope="module")
def monthly_run(dev_0040, cases_by_id, rate_book, calendar):
    x = _period(dev_0040.inputs, date(2026, 12, 1), date(2026, 12, 31))
    return asyncio.run(
        run_on_inputs(
            x,
            user=MainUser(agent_inputs(cases_by_id["DEV-0040"])),
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(None),
        )
    )


def test_a_calendar_month_period_is_can_t_check_with_its_own_reason(monthly_run):
    assert monthly_run.outcome is Outcome.CANT_CHECK
    assert monthly_run.cant_check_codes == (MONTHLY.value,)
    assert not monthly_run.rounds  # a statement: nothing is asked
    (reason,) = monthly_run.result.reasons
    for words in (
        "monthly",
        "by agreement",
        "cl. 19.1",
        "version 1",
        "weekly and fortnightly",
    ):
        assert words in reason.text, words
    assert "19.1" in monthly_run.result.clauses
    assert monthly_run.result.next_steps


def test_the_monthly_template_passes_grounding(monthly_run):
    r = monthly_run.result
    assert check_grounding(template_body(r), r).passed


def test_the_extraction_verdict_agrees(dev_0040, rate_book, calendar):
    x = _period(dev_0040.inputs, date(2026, 12, 1), date(2026, 12, 31))
    v = verdict_from_extracted(x, rate_book, calendar)
    assert v.outcome is Outcome.CANT_CHECK
    assert v.reasons == (MONTHLY.value,)


def test_clause_19_1_is_in_the_table():
    c = load_clauses()["19.1"]
    assert "monthly pay period" in c.quote and c.page > 0
    assert reason_clauses(MONTHLY) == ("19.1",)


def test_the_monthly_reason_is_decision_44():
    from pathlib import Path

    decisions = (
        Path(__file__).resolve().parents[2] / "docs" / "decisions.md"
    ).read_text(encoding="utf-8")
    assert "## 44. Monthly pay periods" in decisions


# --- 2 and 3. Wording -------------------------------------------------------------------


def test_unreadable_fields_ask_for_a_clearer_copy():
    assert q.CLEARER == " Or send a clearer copy."
    m = q.MissingField(target="gross", document="payslip", state=State.UNREADABLE)
    question = q.field_question(m)
    assert question.text.endswith("Or send a clearer copy.")
    assert question.next_step.endswith("Or send a clearer copy.")
    assert "photo" not in question.text + question.next_step


def test_the_unreadable_message_doesn_t_guess_why():
    m = q.MissingField(target="gross", document="payslip", state=State.UNREADABLE)
    text = q.field_question(m).text
    assert "I couldn't read the gross pay on your payslip." in text
    assert "covered, blurred or cut off" not in text
    assert all("covered" not in t for t in q.STATE_MESSAGES.values())


# --- 4. Casual Sunday by level ----------------------------------------------------------


@pytest.mark.parametrize(
    "case_id,level,percent,mapd_id,description",
    [
        ("DEV-0147", Level.LEVEL_2, 150, "5096", "Sunday - Introductory to Level 2"),
        ("DEV-0040", Level.LEVEL_5, 175, "5097", "Sunday - Level 3 to 6"),
    ],
)
def test_casual_sunday_lines_use_the_per_level_mapd_percentage(
    case_id,
    level,
    percent,
    mapd_id,
    description,
    cases_by_id,
    rendered,
    rate_book,
    calendar,
):
    inputs = agent_inputs(cases_by_id[case_id])
    assert (inputs.employment_type, inputs.level) == (EmploymentType.CASUAL, level)
    run = _agent(rendered[case_id], MainUser(inputs), rate_book, calendar)
    sunday = next(ln for ln in run.result.lines if ln.kind is LineKind.SUNDAY)
    assert sunday.percent == percent
    assert sunday.mapd_id == mapd_id
    assert f"{percent}% of the minimum hourly rate" in sunday.why
    day = next(s.date for s in inputs.roster if s.date.weekday() == 6)
    rate = rate_book.hourly_rate(EmploymentType.CASUAL, level, DayKind.SUNDAY, day)
    assert (rate.percent, rate.penalty_fixed_id, rate.penalty_description) == (
        percent,
        mapd_id,
        description,
    )
