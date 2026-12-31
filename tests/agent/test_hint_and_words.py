"""Three fixes after the full 200-case live explanation run (2026-12-23):

1. The rate-change hint was wrong. New rates apply from the first full pay
   period starting on or after 1 July (pay guide, page 1), and the first
   payslip issued after 1 July can cover a period that began in June.
2. Additions after midnight: where an addition's hours fall on the day after
   the shift started, the result names the shift by its start ("on your shift
   that started on 9 November 2026"), not the date alone (DEV-0136: 8:15 pm
   on 9 November to 1:45 am).
3. Word count is a reported metric in the replay table (median, maximum and
   the number over 250), not a grounding rule."""

import asyncio
from datetime import date
from decimal import Decimal

import pytest
from agent_standins import documents, perfect_models

from award_agent.agent import questions as q
from award_agent.agent.explain import Explainer, template_body
from award_agent.agent.flow import run_agent
from award_agent.agent.grounding import check_grounding
from award_agent.agent.result import LineKind
from award_agent.evals.metrics import CaseRecord, metrics_table, summarise
from award_agent.evals.simulated_user import MainUser
from award_agent.extraction.score import Effect
from award_agent.rules.models import CantCheckCode
from award_agent.synthetic.load import agent_inputs

HINT = "It's the start date of the first pay period that begins on or after 1 July."
WRONG = "first payslip after 1 July"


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


# --- 1. The rate-change hint ------------------------------------------------------------


def test_the_rate_change_question_gives_the_right_hint():
    question = q.cant_check_question(
        CantCheckCode.RATE_CHANGE_PAY_PERIOD, dates=(date(2026, 7, 6),)
    )
    assert HINT in question.text
    assert HINT in question.next_step
    assert WRONG not in question.text and WRONG not in question.next_step
    assert "usually" not in question.text + question.next_step


def test_the_rate_change_next_step_in_the_result(
    cases_by_id, rendered, rate_book, calendar
):
    # Since decision 45: a July period whose dates don't settle the rate change.
    from agent_standins import agent_inputs_read, rate_change_result

    x = agent_inputs_read(
        cases_by_id["DEV-0005"], rendered["DEV-0005"], rate_book, calendar
    )
    _, _, r = rate_change_result(
        x, rate_book, calendar, settled={"first_full_pay_period_start"}
    )
    assert r.next_steps == (
        "If you can tell me the start date of your first full pay period on or after "
        "1 July, I can check your July shifts. " + HINT,
    )
    assert check_grounding(template_body(r), r).passed


def test_no_code_written_text_says_the_first_payslip_after_1_july():
    texts = [
        *q.CANT_CHECK_TEMPLATES.values(),
        *q.CANT_CHECK_SUMMARIES.values(),
        *q.CANT_CHECK_NEXT_STEPS.values(),
    ]
    assert not [t for t in texts if WRONG in t]


# --- 2. Additions after midnight --------------------------------------------------------


@pytest.fixture(scope="module")
def dev_0136(cases_by_id, rendered, rate_book, calendar):
    inputs = agent_inputs(cases_by_id["DEV-0136"])
    return _run(rendered["DEV-0136"], MainUser(inputs), rate_book, calendar)


def _line(result, kind):
    return next(line for line in result.lines if line.kind is kind)


def test_an_addition_after_midnight_names_the_shift_by_its_start(dev_0136):
    early = _line(dev_0136, LineKind.EARLY_MORNING)
    assert "on your shift that started on 9 November 2026" in early.why
    # Not the date alone: the hours were on 10 November.
    assert early.shift_dates == ()


def test_an_addition_on_the_shift_s_own_date_keeps_the_date(dev_0136):
    late = _line(dev_0136, LineKind.LATE_NIGHT)  # 10 pm to midnight, 9 November
    assert late.shift_dates == (date(2026, 11, 9),)
    assert "started on" not in late.why


def test_the_template_for_dev_0136_still_passes_grounding(dev_0136):
    assert check_grounding(template_body(dev_0136), dev_0136).passed


# --- 3. Word count as a metric ----------------------------------------------------------


def _record(case_id: str, words: int | None) -> CaseRecord:
    return CaseRecord(
        case_id=case_id,
        format="pdf",
        payslip_layout="A",
        roster_layout="A",
        expected_verdict="correct",
        expected_underpayment=None,
        outcome="correct",
        underpayment=None,
        effect=Effect.MATCH,
        asked_first_round=False,
        needs_confirmation_first_round=False,
        questions=0,
        rounds=0,
        explanation_recorded=True,
        explanation_source="llm",
        first_attempt_rejected=False,
        rejected_after_retry=False,
        fallback_used=False,
        cost_usd=Decimal("0.01"),
        latency_s=1.0,
        words=words,
    )


def test_the_replay_table_reports_explanation_words():
    records = [_record(f"DEV-{n:04d}", w) for n, w in enumerate((120, 196, 251, 299))]
    summary = summarise(records)["all"]
    assert summary["words_median"] == 223.5
    assert summary["words_max"] == 299
    assert summary["words_over_250"] == 2
    table = metrics_table(summarise(records))
    assert "| Explanation words: median | 223.5 |" in table
    assert "| Explanation words: maximum | 299 |" in table
    assert "| Explanations over 250 words | 2 |" in table


def test_a_long_explanation_is_not_a_grounding_failure(dev_0136):
    text = template_body(dev_0136)
    long = text + (" " + text) * 3
    assert len(long.split()) > 250
    assert check_grounding(long, dev_0136).passed


def test_template_explanations_are_not_counted():
    records = [_record("DEV-0001", 180), _record("DEV-0002", None)]
    summary = summarise(records)["all"]
    assert (summary["words_median"], summary["words_max"]) == (180, 180)
    assert summary["words_over_250"] == 0
