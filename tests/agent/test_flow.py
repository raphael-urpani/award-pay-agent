"""The fixed flow, end to end, on every dev case, with stand-in models
(agent design sections 1 and 2; decisions 36 and 38). No API calls."""

import asyncio
from decimal import Decimal

import pytest
from agent_standins import documents, perfect_models, template_writer
from extraction_standins import extraction_from_truth

from award_agent.agent.explain import Explainer
from award_agent.agent.flow import MAX_ROUNDS, run_agent, run_on_inputs
from award_agent.agent.questions import AnswerType
from award_agent.evals.simulated_user import (
    DontKnowUser,
    MainUser,
    ScriptedUser,
    first_full_pay_period_start,
)
from award_agent.extraction.models import Read, ReadStatus, State
from award_agent.extraction.normalise import normalise
from award_agent.extraction.score import answer_key
from award_agent.extraction.verdict import Outcome, verdict_from_inputs
from award_agent.rules.models import CantCheckCode
from award_agent.synthetic.load import agent_inputs

RATE_CHANGE_CASES = (
    "DEV-0005",
    "DEV-0028",
    "DEV-0049",
    "DEV-0137",
    "DEV-0148",
    "DEV-0173",
    "DEV-0200",
)


def run_case(case, pair, user, rate_book, calendar, explainer=None):
    payslip, roster = documents(pair)
    return asyncio.run(
        run_agent(
            payslip,
            roster,
            models=perfect_models(pair),
            user=user,
            rate_book=rate_book,
            calendar=calendar,
            explainer=explainer or Explainer(template_writer()),
        )
    )


@pytest.fixture(scope="module")
def main_runs(dev_cases, rendered, rate_book, calendar):
    return {
        c.case_id: run_case(
            c, rendered[c.case_id], MainUser(agent_inputs(c)), rate_book, calendar
        )
        for c in dev_cases
    }


def test_there_are_14_needed_gap_cases(needed_gap_ids):
    assert len(needed_gap_ids) == 14


def test_every_dev_case_matches_the_answer_key(dev_cases, main_runs):
    wrong = []
    for case in dev_cases:
        run, key = main_runs[case.case_id], answer_key(case)
        got = (run.outcome.value, run.underpayment)
        if got != (key.verdict.value, key.underpayment):
            wrong.append((case.case_id, got, key))
    assert not wrong


def test_cases_without_a_needed_gap_need_no_field_or_check_question(
    dev_cases, main_runs, needed_gap_ids
):
    for case in dev_cases:
        if case.case_id in needed_gap_ids:
            continue
        asked = [q for r in main_runs[case.case_id].rounds for q in r.questions]
        assert all(q.code.startswith("cant_check.") for q in asked), case.case_id
        assert not main_runs[case.case_id].supplied


def test_needed_gap_cases_are_answered_by_the_user(main_runs, needed_gap_ids):
    for case_id in needed_gap_ids:
        run = main_runs[case_id]
        assert run.rounds, case_id
        assert run.rounds[0].questions[0].code.startswith("field."), case_id
        assert run.first_outcome is Outcome.NEEDS_CONFIRMATION
        assert run.supplied, case_id
        for s in run.supplied:
            assert s.document.state in (State.NOT_SHOWN, State.UNREADABLE), case_id
            assert s.text  # what the user typed


def test_the_wording_follows_the_field_state(main_runs, needed_gap_ids, rendered):
    for case_id in needed_gap_ids:
        first = main_runs[case_id].rounds[0].questions[0]
        gap = (rendered[case_id][0].truth.gaps or rendered[case_id][1].truth.gaps)[0]
        if gap.shown.value == "obscured":
            assert first.state is State.UNREADABLE
            assert first.text.startswith("I couldn't read")
        else:
            assert first.state is State.NOT_SHOWN
            assert "doesn't show" in first.text


def test_with_the_don_t_know_user_needed_gaps_stay_needs_confirmation(
    cases_by_id, rendered, rate_book, calendar, needed_gap_ids
):
    for case_id in needed_gap_ids:
        run = run_case(
            cases_by_id[case_id], rendered[case_id], DontKnowUser(), rate_book, calendar
        )
        assert run.outcome is Outcome.NEEDS_CONFIRMATION, case_id
        assert run.underpayment is None
        assert run.open_questions, case_id
        assert len(run.rounds) == 1  # "don't know" is not asked again


def test_rate_change_cases_are_settled_by_the_period_with_no_question(main_runs):
    # Decision 45: the pay periods start on 6, 13 or 20 July, so the new rates
    # apply; nothing is asked.
    for case_id in RATE_CHANGE_CASES:
        run = main_runs[case_id]
        assert run.rounds == ()
        assert run.outcome is Outcome.CORRECT


def test_the_rate_change_question_is_left_for_dates_that_don_t_settle_it(
    main_runs, rate_book, calendar
):
    from agent_standins import rate_change_result

    ev, qs, _ = rate_change_result(main_runs["DEV-0005"].inputs, rate_book, calendar)
    assert ev.outcome is Outcome.CANT_CHECK
    codes = {r.code for res in ev.results for r in res.reasons}
    assert CantCheckCode.RATE_CHANGE_PAY_PERIOD in codes
    assert [q.target for q in qs if q.asks] == ["first_full_pay_period_start"]


def test_the_scripted_set_is_calculated_with_the_supplied_date(
    cases_by_id, rendered, rate_book, calendar
):
    for case_id in RATE_CHANGE_CASES:
        case = cases_by_id[case_id]
        inputs = agent_inputs(case)
        supplied = first_full_pay_period_start(inputs.pay_period)
        run = run_case(
            case, rendered[case_id], ScriptedUser(inputs), rate_book, calendar
        )
        with_date = inputs.model_copy(
            update={
                "pay_period": inputs.pay_period.model_copy(
                    update={"first_full_pay_period_start": supplied}
                )
            }
        )
        expected = verdict_from_inputs(with_date, rate_book, calendar)
        assert expected.outcome in (Outcome.CORRECT, Outcome.UNDERPAID), case_id
        assert (run.outcome, run.underpayment) == (
            expected.outcome,
            expected.underpayment,
        )
        # Decision 45: the period settles it, so the scripted user isn't
        # asked, and the run is the main user's.
        assert run.inputs.first_full_pay_period_start.state is State.NOT_SHOWN
        assert run.supplied == ()


def test_the_first_full_pay_period_comes_from_the_pay_cycle(cases_by_id):
    pp = agent_inputs(cases_by_id["DEV-0173"]).pay_period  # fortnightly from 13 Jul
    assert first_full_pay_period_start(pp).isoformat() == "2026-07-13"


def test_no_rates_for_date_asks_once_to_confirm_the_date(
    dev_cases, main_runs, needed_gap_ids
):
    for case in dev_cases:
        codes = {r.value for s in case.answer.shifts for r in s.reasons}
        if codes != {CantCheckCode.NO_RATES_FOR_DATE.value}:
            continue
        if case.case_id in needed_gap_ids:  # asked about the gap first
            continue
        run = main_runs[case.case_id]
        asked = [q for r in run.rounds for q in r.questions]
        assert asked and all(q.code == "cant_check.no_rates_for_date" for q in asked)
        assert len(run.rounds) == 1
        assert run.outcome is Outcome.CANT_CHECK


def test_the_simulated_user_sees_only_agent_inputs(dev_cases):
    with pytest.raises(TypeError):
        MainUser(dev_cases[0])


# --- Check failures, with an imperfect reading ----------------------------------


def read_case(pair, payslip_update=None):
    payslip, roster = pair
    ps = extraction_from_truth(payslip.truth)
    if payslip_update:
        ps = ps.model_copy(update=payslip_update)
    return normalise(ps, extraction_from_truth(roster.truth))


def test_a_misread_gross_is_caught_by_c1_and_corrected_by_the_user(
    cases_by_id, rendered, rate_book, calendar
):
    case = cases_by_id["DEV-0001"]
    x = read_case(
        rendered["DEV-0001"], {"gross": Read(status=ReadStatus.READ, text="$9.99")}
    )
    run = asyncio.run(
        run_on_inputs(
            x,
            user=MainUser(agent_inputs(case)),
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(template_writer()),
        )
    )
    first = run.rounds[0].questions
    assert [q.code for q in first] == ["check.C1"]
    assert first[0].answer_type is AnswerType.CONFIRM
    assert "$9.99" in first[0].text
    assert run.rounds[0].replies[0].text.startswith("1: $")  # the gross, corrected
    key = answer_key(case)
    assert (run.outcome.value, run.underpayment) == (
        key.verdict.value,
        key.underpayment,
    )
    assert run.inputs.gross.state is State.USER_SUPPLIED


def test_a_confirmed_check_no_longer_blocks(cases_by_id, rendered, rate_book, calendar):
    """The user confirms the document says what was read: the check stops
    blocking, and the verdict compares the engine with the printed gross."""

    class Confirms(DontKnowUser):
        def answer(self, questions):
            return [self.reply(q, "Yes, that's what it says") for q in questions]

    x = read_case(
        rendered["DEV-0001"], {"gross": Read(status=ReadStatus.READ, text="$9.99")}
    )
    run = asyncio.run(
        run_on_inputs(
            x,
            user=Confirms(),
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(template_writer()),
        )
    )
    assert run.confirmed_checks == ("C1",)
    assert run.outcome is Outcome.UNDERPAID
    assert run.expected_gross - Decimal("9.99") == run.underpayment


def test_a_bad_answer_is_asked_again_and_rounds_stop_at_three(
    cases_by_id, rendered, rate_book, calendar
):
    class Mumbles(DontKnowUser):
        def answer(self, questions):
            return [self.reply(q, "umm, about that much") for q in questions]

    case_id = "DEV-0171"  # the gross is covered by glare
    pair = rendered[case_id]
    payslip, roster = documents(pair)
    run = asyncio.run(
        run_agent(
            payslip,
            roster,
            models=perfect_models(pair),
            user=Mumbles(),
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(template_writer()),
        )
    )
    assert len(run.rounds) == MAX_ROUNDS == 3
    assert "For example" in run.rounds[1].questions[0].text
    assert run.outcome is Outcome.NEEDS_CONFIRMATION
