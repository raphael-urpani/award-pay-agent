"""The baseline (design section 5; decision 39), with stand-in models.

The baseline sees the rendered documents, the fixed prompt, the public
holidays and (variant B) the pay guide: never agent_inputs, the engine's
output or the answer key."""

import json
from collections import Counter
from datetime import timedelta
from decimal import Decimal

import pytest
from pydantic_ai.messages import (
    BinaryContent,
    CachePoint,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from award_agent.evals.baseline import (
    GUIDE_PATH,
    INSTRUCTIONS,
    MODEL_SETTINGS,
    PROMPT_VERSION,
    GuideMissing,
    baseline_documents,
    baseline_prompt,
    holiday_line,
    load_guide,
    run_baseline_case,
    score_baseline,
    ungrounded_numbers,
)
from award_agent.evals.simulated_user import MainUser
from award_agent.evals.subset import SUBSET_FILE, load_subset, pick_subset
from award_agent.extraction.agent import replay_model
from award_agent.extraction.score import Effect, answer_key
from award_agent.rendering.choose import RENDER_SEED, choose
from award_agent.synthetic.load import agent_inputs

GUIDE = b"%PDF-1.4 stand-in pay guide"


@pytest.fixture(scope="module")
def subset():
    return load_subset()


@pytest.fixture(scope="module")
def docs(cases_by_id, subset, rate_book, calendar):
    """case_id -> (payslip, roster, holidays) for the 60 subset cases."""
    return {
        cid: baseline_documents(cases_by_id[cid], rate_book, calendar) for cid in subset
    }


def answering(*answers, calls=None):
    """A stand-in baseline answering each JSON text in turn."""
    remaining = list(answers)

    def respond(messages, info: AgentInfo) -> ModelResponse:
        if calls is not None:
            calls.append(messages)
        text = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return ModelResponse(parts=[TextPart(text)])

    return FunctionModel(respond, model_name="standin")


def answer(verdict, *, underpayment=None, missing=(), expected="1.00", paid="1.00"):
    return json.dumps(
        {
            "verdict": verdict,
            "expected_gross": expected,
            "paid_gross": paid,
            "underpayment": underpayment,
            "lines": [],
            "cant_check_reasons": [],
            "missing_information": [
                {"field": f, "reason": "not shown"} for f in missing
            ],
            "explanation": "An explanation.",
        }
    )


# --- The 60-case subset (design 5.2) ------------------------------------------------


def test_the_subset_is_committed_and_reproducible(dev_cases, subset):
    assert SUBSET_FILE.is_file()
    assert subset == pick_subset(dev_cases)
    assert len(subset) == 60 and len(set(subset)) == 60


def test_the_subset_is_stratified_as_the_design_says(cases_by_id, subset):
    cases = [cases_by_id[c] for c in subset]
    # As picked (generator 0.1.0); since decision 45, DEV-0049 and DEV-0173
    # are correct, not can't check.
    verdicts = Counter(c.answer.expected_verdict.value for c in cases)
    assert verdicts == {"correct": 23, "underpaid": 33, "cant_check": 4}
    july = [c.case_id for c in cases if "rate_change:period_from_1_july" in c.meta.tags]
    assert july == ["DEV-0049", "DEV-0173"]
    errors = {e.error_type for c in cases for e in c.answer.planted_errors}
    assert len(errors) == 6
    formats = Counter(
        choose(c.case_id, c.employee.employment_type, RENDER_SEED).format for c in cases
    )
    assert all(18 <= n <= 22 for n in formats.values()) and len(formats) == 3
    gaps = [
        c
        for c in cases
        if (g := choose(c.case_id, c.employee.employment_type, RENDER_SEED).gap)
        and g.needed
    ]
    assert len(gaps) == 6


def test_the_first_half_is_stratified_the_same_way(cases_by_id, subset):
    half = [cases_by_id[c] for c in subset[:30]]
    verdicts = Counter(c.answer.expected_verdict.value for c in half)
    assert verdicts == {"correct": 11, "underpaid": 17, "cant_check": 2}  # DEV-0049
    formats = Counter(
        choose(c.case_id, c.employee.employment_type, RENDER_SEED).format for c in half
    )
    assert all(9 <= n <= 11 for n in formats.values())


# --- The pay guide ------------------------------------------------------------------


def test_the_pay_guide_is_the_file_the_design_names():
    assert GUIDE_PATH.parts[-3:] == (
        "data",
        "raw",
        "payguides_MA000119 - 1 July 2026.pdf",
    )


def test_a_missing_pay_guide_stops_with_a_message(tmp_path):
    with pytest.raises(GuideMissing) as e:
        load_guide(tmp_path / "payguides_MA000119 - 1 July 2026.pdf")
    message = str(e.value)
    assert "data/raw/" in message and "payguides_MA000119 - 1 July 2026.pdf" in message


# --- The prompt (design 5.3) --------------------------------------------------------


def test_the_instructions_are_the_design_prompt():
    for variant in ("A", "B"):
        text = INSTRUCTIONS[variant]
        assert text.startswith(
            "You are checking whether an employee in Victoria, Australia was paid"
        )
        assert "Compare to the cent, with no\n  tolerance." in text
        assert '"need_information": a value you need' in text
    assert "Fair Work Ombudsman pay guide" in INSTRUCTIONS["B"]
    assert "pay guide" not in INSTRUCTIONS["A"]
    assert PROMPT_VERSION["A"] != PROMPT_VERSION["B"]


def test_high_effort_with_adaptive_thinking_and_no_tools():
    assert MODEL_SETTINGS["anthropic_effort"] == "high"
    assert MODEL_SETTINGS["anthropic_thinking"] == {"type": "adaptive"}


def test_variant_b_puts_the_guide_first_and_caches_it_for_an_hour(docs):
    payslip, roster, holidays = next(iter(docs.values()))
    prompt = baseline_prompt("B", payslip, roster, holidays, GUIDE)
    assert isinstance(prompt[0], BinaryContent) and prompt[0].data == GUIDE
    assert prompt[0].media_type == "application/pdf"
    assert isinstance(prompt[1], CachePoint) and prompt[1].ttl == "1h"


def test_variant_a_has_no_guide(docs):
    payslip, roster, holidays = next(iter(docs.values()))
    prompt = baseline_prompt("A", payslip, roster, holidays, None)
    assert not any(isinstance(p, CachePoint) for p in prompt)
    assert [p.data for p in prompt if isinstance(p, BinaryContent)] == [
        payslip.data,
        roster.data,
    ]


def test_the_only_text_that_varies_by_case_is_the_holiday_line(docs):
    fixed = None
    for payslip, roster, holidays in docs.values():
        prompt = baseline_prompt("B", payslip, roster, holidays, GUIDE)
        texts = [p for p in prompt if isinstance(p, str)]
        assert texts[-1] == holidays
        assert holidays.startswith("Public holidays in this pay period: ")
        fixed = fixed or texts[:-1]
        assert texts[:-1] == fixed
        binaries = [p.data for p in prompt if isinstance(p, BinaryContent)]
        assert binaries == [GUIDE, payslip.data, roster.data]


def test_the_input_holds_nothing_from_the_answer_key_or_the_engine(cases_by_id, docs):
    for cid, (payslip, roster, holidays) in docs.items():
        case = cases_by_id[cid]
        prompt = baseline_prompt("B", payslip, roster, holidays, GUIDE)
        text = "\n".join(p for p in prompt if isinstance(p, str)) + INSTRUCTIONS["B"]
        a = case.answer
        forbidden = [
            cid,
            *case.meta.tags,
            *(e.error_type.value for e in a.planted_errors),
        ]
        forbidden += [
            str(v)
            for v in (a.expected_gross, a.underpayment, a.paid_gross)
            if v is not None
        ]
        forbidden += [str(s.expected_pay) for s in a.shifts if s.expected_pay]
        for word in forbidden:
            assert word not in text, (cid, word)
        # No agent_inputs: the employee's type and level aren't given either.
        inputs = agent_inputs(case)
        assert f"Level {inputs.level.value[-1]}" not in text


def test_the_documents_are_the_agents_documents(cases_by_id, docs, rate_book):
    from award_agent.rendering.render import build_documents

    for cid, (payslip, roster, _) in list(docs.items())[:5]:
        inputs = agent_inputs(cases_by_id[cid])
        choice = choose(cid, inputs.employment_type, RENDER_SEED)
        p, r = build_documents(inputs, choice, rate_book)
        assert (payslip.data, roster.data) == (p.pdf, r.pdf)


def test_holidays_come_from_the_printed_pay_period(cases_by_id, rate_book, calendar):
    _, _, line = baseline_documents(cases_by_id["DEV-0010"], rate_book, calendar)
    assert "Monday 29 March 2027" in line and "Easter Monday" in line
    found_none = False
    for case in list(cases_by_id.values())[:40]:
        pp = agent_inputs(case).pay_period
        days = [pp.start + timedelta(n) for n in range((pp.end - pp.start).days + 1)]
        if all(calendar.status(d).value != "holiday" for d in days):
            _, _, line = baseline_documents(case, rate_book, calendar)
            assert line == "Public holidays in this pay period: none."
            found_none = True
            break
    assert found_none


def test_the_holiday_line_needs_only_the_documents(cases_by_id, rate_book, calendar):
    """It is read from the printed pay period, so a case's line is the same
    whether or not anything else about the case is known."""
    from award_agent.rendering.render import build_documents

    case = cases_by_id["DEV-0010"]
    inputs = agent_inputs(case)
    choice = choose(case.case_id, inputs.employment_type, RENDER_SEED)
    payslip, roster = build_documents(inputs, choice, rate_book)
    line = holiday_line(payslip.truth, roster.truth, calendar)
    assert line == baseline_documents(case, rate_book, calendar)[2]


# --- Running and scoring ---------------------------------------------------------------


def _run(case, docs, model, *, user=True, variant="B"):
    import asyncio

    payslip, roster, holidays = docs
    return asyncio.run(
        run_baseline_case(
            variant,
            payslip,
            roster,
            holidays,
            GUIDE if variant == "B" else None,
            model,
            user=MainUser(agent_inputs(case)) if user else None,
        )
    )


def test_a_right_answer_scores_as_a_match(cases_by_id, docs, subset):
    cid = next(c for c in subset if cases_by_id[c].answer.underpayment)
    case = cases_by_id[cid]
    key = answer_key(case)
    run = _run(
        case,
        docs[cid],
        answering(answer("underpaid", underpayment=str(key.underpayment))),
    )
    record = score_baseline(case, run)
    assert record.effect is Effect.MATCH
    assert record.underpayment == key.underpayment
    assert record.unanswered is False


def test_a_wrong_amount_and_a_missed_underpayment(cases_by_id, docs, subset):
    cid = next(c for c in subset if cases_by_id[c].answer.underpayment)
    case = cases_by_id[cid]
    wrong = _run(case, docs[cid], answering(answer("underpaid", underpayment="0.01")))
    assert score_baseline(case, wrong).effect is Effect.WRONG_AMOUNT
    missed = _run(case, docs[cid], answering(answer("correct")))
    assert score_baseline(case, missed).effect is Effect.MISSED_UNDERPAYMENT


def test_need_information_gets_one_follow_up_with_the_users_answers(
    cases_by_id, docs, subset
):
    cid = next(c for c in subset if cases_by_id[c].answer.underpayment)
    case = cases_by_id[cid]
    key = answer_key(case)
    calls = []
    model = answering(
        answer("need_information", missing=["gross pay"]),
        answer("underpaid", underpayment=str(key.underpayment)),
        calls=calls,
    )
    run = _run(case, docs[cid], model)
    assert len(calls) == 2 and run.followed_up
    last = calls[1][-1]
    texts = [p.content for p in last.parts if isinstance(p, UserPromptPart)]
    gross = agent_inputs(case).payslip.gross
    assert any(f"${gross:,}" in str(t) for t in texts)
    assert score_baseline(case, run).effect is Effect.MATCH
    assert run.first.verdict == "need_information"


def test_still_needing_information_after_the_follow_up_scores_as_needs_confirmation(
    cases_by_id, docs, subset
):
    cid = subset[0]
    case = cases_by_id[cid]
    run = _run(case, docs[cid], answering(answer("need_information", missing=["x"])))
    assert score_baseline(case, run).effect is Effect.NEEDS_CONFIRMATION


def test_an_answer_that_fails_the_schema_twice_is_unanswered(cases_by_id, docs, subset):
    cid = subset[0]
    case = cases_by_id[cid]
    run = _run(case, docs[cid], answering("not json"))
    record = score_baseline(case, run)
    assert record.unanswered is True
    assert record.effect is not Effect.MATCH


def test_an_amount_that_doesnt_parse_is_unanswered(cases_by_id, docs, subset):
    cid = next(c for c in subset if cases_by_id[c].answer.underpayment)
    case = cases_by_id[cid]
    run = _run(
        case, docs[cid], answering(answer("underpaid", underpayment="about $20"))
    )
    record = score_baseline(case, run)
    assert record.unanswered is True and record.effect is not Effect.MATCH


def test_recorded_responses_replay_to_the_same_answer(cases_by_id, docs, subset):
    cid = next(c for c in subset if cases_by_id[c].answer.underpayment)
    case = cases_by_id[cid]
    key = answer_key(case)
    live = _run(
        case,
        docs[cid],
        answering(
            answer("need_information", missing=["gross pay"]),
            answer("underpaid", underpayment=str(key.underpayment)),
        ),
    )
    again = _run(case, docs[cid], replay_model(live.recording))
    assert again.answer == live.answer and again.followed_up


def test_ungrounded_numbers_are_counted(cases_by_id, rate_book):
    """Amounts, hours, rates and clauses in neither the structured result nor
    the documents (design 5.5)."""
    from award_agent.agent.result import ExplanationInput
    from award_agent.extraction.verdict import Outcome
    from award_agent.rendering.render import build_documents

    case = cases_by_id["DEV-0001"]
    inputs = agent_inputs(case)
    choice = choose(case.case_id, inputs.employment_type, RENDER_SEED)
    payslip, roster = build_documents(inputs, choice, rate_book)
    result = ExplanationInput(
        outcome=Outcome.CORRECT,
        headline="Paid at least the award minimum",
        expected_gross=Decimal("100.00"),
        paid_gross=inputs.payslip.gross,
        clauses={"18.1": "Ordinary hours"},
    )
    text = (
        f"Your gross was ${inputs.payslip.gross:,}; the minimum was $100.00 "
        "(cl. 18.1). Sunday is paid at $77.77 under cl. 99.9."
    )
    found = ungrounded_numbers(text, result, payslip.truth, roster.truth)
    assert set(found) == {"$77.77", "cl. 99.9"}


# --- The simulated user answers a finish-time question with the finish time --------
# (2026-12-24.) `_target` used to see "public holiday" and "hours" in the
# question's reason and answer the paid public holiday hours ("5", "4.75"):
# DEV-0097 and DEV-0199 in the first baseline B run on Opus. These are the
# two questions word for word.

FINISH_QUESTIONS = {
    "DEV-0097": (
        (
            "Finish time of the shift on Friday 1 January 2027 (New Year's Day public "
            "holiday)"
        ),
        (
            "The roster shows the shift starting at 4:15 pm with a break from 7:45 pm "
            "to 8:15 pm, but no finish time is written after 'to'. Without it the "
            "hours worked on the public holiday can't be worked out. The finish time "
            "also matters because if any work on this Friday public holiday ran past "
            "10 pm, the check falls outside what this tool can assess."
        ),
        "9:45pm",
    ),
    "DEV-0199": (
        "Finish (OUT) time for the shift on Monday 29/03/2027",
        (
            "The timesheet shows a start time of 10:45 on Easter Monday but no finish "
            "time or break, so the hours worked on the public holiday cannot be "
            "calculated. That also stops me checking the casual minimum engagement and "
            "whether any of that work fell between 10pm and 6am on a weekday public "
            "holiday."
        ),
        "3:30pm",
    ),
}


@pytest.mark.parametrize("case_id", sorted(FINISH_QUESTIONS))
def test_a_finish_time_question_gets_the_finish_time(cases_by_id, case_id):
    from award_agent.evals.baseline import MissingItem, answer_missing

    field, reason, finish = FINISH_QUESTIONS[case_id]
    user = MainUser(agent_inputs(cases_by_id[case_id]))
    text = answer_missing(user, [MissingItem(field=field, reason=reason)])
    assert text == f"The employee's answers:\n- {field}: {finish}"


@pytest.mark.parametrize(
    "field,target",
    [
        ("Hours worked on the public holiday line", "lines.public_holiday.quantity"),
        ("Public holiday rate on the payslip", "lines.public_holiday.rate"),
        ("Start time of the shift on 1 January 2027", "shifts.{0}.start"),
        ("Finish time of the shift on 2027-01-01", "shifts.{0}.finish"),
        ("Finish time on 1/1/2027", "shifts.{0}.finish"),
    ],
)
def test_line_questions_still_get_line_values(cases_by_id, field, target):
    from award_agent.evals.baseline import _target

    user = MainUser(agent_inputs(cases_by_id["DEV-0097"]))
    shift = next(s for s in user.inputs.roster if s.date.isoformat() == "2027-01-01")
    found = _target(field, user, reason="")
    assert found is not None and found[0] == target.format(shift.shift_id)
