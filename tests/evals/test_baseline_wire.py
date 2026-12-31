"""The baseline's requests as the Anthropic API would receive them: the real
AnthropicModel against a mock HTTP transport, so nothing leaves the machine.
Variant B's pay guide is the first block of every request, including the
follow-up round, and it alone is marked for the 1-hour cache (decision 39)."""

import asyncio
import base64
import json

import httpx2
import pytest
from anthropic import AsyncAnthropic
from pydantic_ai import models
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.providers.anthropic import AnthropicProvider

from award_agent.evals.baseline import baseline_documents, run_baseline_case
from award_agent.evals.simulated_user import MainUser
from award_agent.evals.subset import load_subset
from award_agent.synthetic.load import agent_inputs

GUIDE = b"%PDF-1.4 stand-in pay guide"


def _event(name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


def _streamed(text: str) -> bytes:
    """A streamed Messages API reply with one text block."""
    usage = {"input_tokens": 100, "output_tokens": 1}
    message = {
        "id": "msg_standin",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": usage,
    }
    return (
        _event("message_start", {"type": "message_start", "message": message})
        + _event(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        )
        + _event(
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": text},
            },
        )
        + _event("content_block_stop", {"type": "content_block_stop", "index": 0})
        + _event(
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 50},
            },
        )
        + _event("message_stop", {"type": "message_stop"})
    ).encode()


def _answer(verdict: str, missing: list) -> str:
    return json.dumps(
        {
            "verdict": verdict,
            "expected_gross": None,
            "paid_gross": None,
            "underpayment": None,
            "lines": [],
            "cant_check_reasons": [],
            "missing_information": missing,
            "explanation": "A stand-in explanation.",
        }
    )


@pytest.fixture(scope="module")
def bodies(cases_by_id, rate_book, calendar):
    """The request bodies for the first 2 subset cases: the first asks for
    information, so it has a follow-up round; 3 requests in all."""
    sent: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        first = len(sent) == 1
        text = (
            _answer("need_information", [{"field": "gross pay", "reason": "unclear"}])
            if first
            else _answer("correct", [])
        )
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=_streamed(text)
        )

    client = AsyncAnthropic(
        api_key="not-a-key",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    model = AnthropicModel(
        "claude-opus-5-5", provider=AnthropicProvider(anthropic_client=client)
    )
    with models.override_allow_model_requests(True):  # the transport is a mock
        for case_id in load_subset()[:2]:
            case = cases_by_id[case_id]
            payslip, roster, holidays = baseline_documents(case, rate_book, calendar)
            run = asyncio.run(
                run_baseline_case(
                    "B",
                    payslip,
                    roster,
                    holidays,
                    GUIDE,
                    model,
                    user=MainUser(agent_inputs(case)),
                )
            )
            assert not run.unanswered, run.unanswered_reason
    return sent


def test_three_requests_one_a_follow_up(bodies):
    assert [len(b["messages"]) for b in bodies] == [1, 3, 1]


def test_the_guide_is_the_first_block_of_every_request(bodies):
    for b in bodies:
        first = b["messages"][0]["content"][0]
        assert first["type"] == "document"
        assert first["source"]["media_type"] == "application/pdf"
        assert base64.b64decode(first["source"]["data"]) == GUIDE


def test_only_the_guide_is_marked_for_the_1_hour_cache(bodies):
    for b in bodies:
        blocks = [blk for m in b["messages"] for blk in m["content"]]
        assert blocks[0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
        assert not any("cache_control" in blk for blk in blocks[1:])


def test_the_requests_use_opus_high_effort_and_adaptive_thinking(bodies):
    for b in bodies:
        assert b["model"] == "claude-opus-5-5"
        assert b["thinking"] == {"type": "adaptive"}
        assert b["output_config"]["effort"] == "high"
        assert b["system"]  # the instructions, before the guide
