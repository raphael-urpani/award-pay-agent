"""Stand-in models for the agent tests: no API calls.

The extraction stand-in is the perfect reader of stage 5c (it answers with
the rendering truth). The explanation stand-ins answer with a fixed text, or
with the deterministic template for the result they were sent.
"""

import json

from extraction_standins import extraction_from_truth
from pydantic_ai.messages import ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from award_agent.agent.explain import template_body
from award_agent.agent.result import ExplanationInput
from award_agent.extraction.agent import Document


def perfect_models(pair) -> dict:
    """Extraction models that read one case's documents perfectly."""
    payslip, roster = pair
    return {
        "payslip": _answering_json(
            extraction_from_truth(payslip.truth).model_dump_json()
        ),
        "roster": _answering_json(
            extraction_from_truth(roster.truth).model_dump_json()
        ),
    }


def models_answering(payslip_output, roster_output) -> dict:
    return {
        "payslip": _answering_json(payslip_output.model_dump_json()),
        "roster": _answering_json(roster_output.model_dump_json()),
    }


def _answering_json(text: str) -> FunctionModel:
    def respond(messages, info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(text)])

    return FunctionModel(respond, model_name="standin")


def documents(pair) -> tuple[Document, Document]:
    payslip, roster = pair
    return (
        Document("payslip", payslip.pdf, "application/pdf"),
        Document("roster", roster.pdf, "application/pdf"),
    )


def _prompt_result(messages) -> ExplanationInput:
    for message in messages:
        for part in getattr(message, "parts", ()):
            if isinstance(part, UserPromptPart):
                content = part.content
                text = (
                    content
                    if isinstance(content, str)
                    else "".join(c for c in content if isinstance(c, str))
                )
                start = text.index("{")
                return ExplanationInput.model_validate(json.loads(text[start:]))
    raise AssertionError("no result in the prompt")


def template_writer(calls: list | None = None) -> FunctionModel:
    """Writes the template body for whatever result it is sent (passes)."""

    def respond(messages, info: AgentInfo) -> ModelResponse:
        if calls is not None:
            calls.append(messages)
        return ModelResponse(parts=[TextPart(template_body(_prompt_result(messages)))])

    return FunctionModel(respond, model_name="standin")


def fixed_writer(*texts: str, calls: list | None = None) -> FunctionModel:
    """Answers with each text in turn (the last one repeated)."""
    remaining = list(texts)

    def respond(messages, info: AgentInfo) -> ModelResponse:
        if calls is not None:
            calls.append(messages)
        text = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return ModelResponse(parts=[TextPart(text)])

    return FunctionModel(respond, model_name="standin")


def undecided_july(x):
    """A July pay period whose dates don't settle the rate change (10 days,
    no frequency printed): since decision 45 the only way decision 20's
    question about the first full pay period is still reached, once the user
    has confirmed check C3."""
    from datetime import timedelta

    from award_agent.extraction.models import Got, State

    start = x.period_start.value
    return x.model_copy(
        update={
            "period_end": Got(
                state=State.VALUE, value=start + timedelta(days=9), source="x"
            ),
            "roster_period_start": Got(state=State.NOT_SHOWN),
            "roster_period_end": Got(state=State.NOT_SHOWN),
            "frequency": Got(state=State.NOT_SHOWN),
        }
    )


def rate_change_result(x, rate_book, calendar, *, settled=()):
    """evaluate, open questions and result for undecided_july(x), C3 confirmed."""
    from award_agent.agent.flow import build_result, evaluate, open_questions

    x = undecided_july(x)
    ev = evaluate(x, {"C3"}, rate_book, calendar)
    qs = open_questions(ev, x, rate_book, set(settled))
    return ev, qs, build_result(ev, x, qs, [], rate_book)


def agent_inputs_read(case, pair, rate_book, calendar):
    """The agent's layer 2 for a dev case, read perfectly, after its run."""
    import asyncio

    from award_agent.agent.explain import Explainer
    from award_agent.agent.flow import run_agent
    from award_agent.evals.simulated_user import MainUser
    from award_agent.synthetic.load import agent_inputs

    payslip, roster = documents(pair)
    run = asyncio.run(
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
    return run.inputs
