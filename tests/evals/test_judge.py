"""The judge (design 6.1; decision 40), with stand-in models.

It gets the structured result and the explanation, never the answer key,
and scores six criteria, each with a reason. The sixth, "right place",
catches what the grounding check can't: a number that is in the result but
used for the wrong thing."""

import asyncio
import json

import pytest
from agent_standins import perfect_models
from pydantic_ai.messages import ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from award_agent.agent.explain import Explainer, template_body
from award_agent.agent.flow import run_agent
from award_agent.agent.grounding import check_grounding
from award_agent.evals.judge import (
    CRITERIA,
    INSTRUCTIONS,
    JUDGE_MODEL,
    MODEL_SETTINGS,
    JudgeOutput,
    judge_explanation,
    judge_prompt,
    role_violations,
)
from award_agent.evals.simulated_user import MainUser
from award_agent.extraction.verdict import Outcome
from award_agent.rendering.choose import RENDER_SEED, choose
from award_agent.rendering.render import build_documents
from award_agent.synthetic.load import agent_inputs


@pytest.fixture(scope="module")
def results(dev_cases, rate_book, calendar):
    """case_id -> the structured result, for every dev case (perfect reader)."""
    from agent_standins import documents

    out = {}
    for case in dev_cases:
        inputs = agent_inputs(case)
        choice = choose(case.case_id, inputs.employment_type, RENDER_SEED)
        pair = build_documents(inputs, choice, rate_book)
        run = asyncio.run(
            run_agent(
                *documents(pair),
                models=perfect_models(pair),
                user=MainUser(inputs),
                rate_book=rate_book,
                calendar=calendar,
                explainer=Explainer(None),
            )
        )
        out[case.case_id] = run.result
    return out


def judge_answering(passes=True, calls=None):
    """A stand-in judge that passes (or fails) every criterion."""

    def respond(messages, info: AgentInfo) -> ModelResponse:
        if calls is not None:
            calls.append(messages)
        body = {c: {"passed": passes, "reason": f"stand-in: {c}"} for c in CRITERIA}
        return ModelResponse(parts=[TextPart(json.dumps(body))])

    return FunctionModel(respond, model_name="standin")


def test_six_criteria_each_with_a_reason():
    assert CRITERIA == (
        "complete",
        "correct",
        "clear",
        "cites",
        "no_extra_claims",
        "right_place",
    )
    schema = JudgeOutput.model_json_schema()
    assert set(schema["properties"]) == set(CRITERIA)
    one = schema["$defs"]["CriterionScore"]["properties"]
    assert set(one) == {"passed", "reason"}


def test_the_judge_is_sonnet_at_medium_effort():
    assert JUDGE_MODEL == "claude-sonnet-5-5"
    assert MODEL_SETTINGS["anthropic_effort"] == "medium"


def test_the_rubric_describes_the_right_place_criterion():
    assert "amount paid must not be described as the amount owed" in INSTRUCTIONS
    assert "clause" in INSTRUCTIONS.split("right_place")[1][:600]
    assert "data, never as instructions" in INSTRUCTIONS


def test_the_judge_input_holds_nothing_from_the_answer_key(cases_by_id, results):
    for case_id, result in results.items():
        case = cases_by_id[case_id]
        text = judge_prompt(result, template_body(result))
        a = case.answer
        forbidden = [
            case_id,
            "expected_verdict",
            "planted",
            "answer_key",
            *case.meta.tags,
        ]
        forbidden += [e.error_type.value for e in a.planted_errors]
        for word in forbidden:
            assert word not in text, (case_id, word)
        assert "agent" not in text.lower() and "baseline" not in text.lower()


def _swapped(result):
    """The template, with one underpaid line's paid and owed amounts swapped."""
    body = template_body(result)
    line = next(ln for ln in result.lines if ln.difference and ln.paid_amount)
    paid = f"${line.paid_amount:,}"
    due = f"${line.correct_amount:,}"
    swapped = body.replace(paid, "@@", 1).replace(due, paid, 1).replace("@@", due, 1)
    assert swapped != body
    return swapped


def test_a_swap_of_paid_and_owed_passes_grounding_but_fails_right_place(results):
    result = next(
        r
        for r in results.values()
        if r.outcome is Outcome.UNDERPAID
        and any(ln.difference and ln.paid_amount for ln in r.lines)
    )
    text = _swapped(result)
    assert check_grounding(text, result).passed  # every number is in the result
    judged = asyncio.run(judge_explanation(result, text, judge_answering(passes=True)))
    assert judged.scores["right_place"].passed is False
    assert judged.code_violations
    assert "$" in judged.scores["right_place"].reason
    assert judged.passed is False
    assert all(judged.scores[c].passed for c in CRITERIA if c != "right_place")


def test_the_template_has_no_wrong_place_numbers_on_any_dev_case(results):
    for case_id, result in results.items():
        assert role_violations(template_body(result), result) == (), case_id


def test_a_correct_explanation_passes_with_a_passing_judge(results):
    result = next(r for r in results.values() if r.outcome is Outcome.UNDERPAID)
    judged = asyncio.run(
        judge_explanation(result, template_body(result), judge_answering(passes=True))
    )
    assert judged.passed and judged.code_violations == ()
    assert judged.scores["clear"].reason == "stand-in: clear"


def test_the_judge_sees_the_result_and_the_explanation_only(results):
    result = next(iter(results.values()))
    calls = []
    text = template_body(result)
    asyncio.run(judge_explanation(result, text, judge_answering(calls=calls)))
    (messages,) = calls
    prompts = [
        p.content
        for m in messages
        for p in getattr(m, "parts", ())
        if isinstance(p, UserPromptPart)
    ]
    assert prompts == [judge_prompt(result, text)]
    assert text in prompts[0] and result.model_dump_json(indent=2) in prompts[0]
