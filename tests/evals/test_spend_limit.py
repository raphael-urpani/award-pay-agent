"""A live run that hits an API spend limit or rate limit stops cleanly.

Anthropic reports an exhausted credit balance or a spend limit the user set
as a 400, and a rate limit or the tier spend cap as a 429. PydanticAI raises
these as ModelQuotaExceededError and ModelRateLimitError. Each live command
then stops with one line, and writes nothing for the failed call: no
recording and no ledger row. Calls that came back before it stay recorded
and in the ledger. Any other error is not swallowed."""

import json

import pytest
from agent_standins import template_writer
from pydantic_ai.exceptions import (
    ModelHTTPError,
    ModelQuotaExceededError,
    ModelRateLimitError,
)
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from award_agent.evals import judge_run
from award_agent.evals.judge import CRITERIA
from award_agent.evals.replay import main
from award_agent.evals.spend import Ledger

MODEL = "claude-sonnet-5-5"
CREDIT = "Your credit balance is too low to access the Anthropic API."


def credit_error() -> ModelHTTPError:
    return ModelHTTPError.for_category(
        ModelQuotaExceededError,
        status_code=400,
        model_name=MODEL,
        body={
            "type": "error",
            "error": {"type": "invalid_request_error", "message": CREDIT},
        },
    )


def rate_error() -> ModelHTTPError:
    return ModelHTTPError.for_category(
        ModelRateLimitError,
        status_code=429,
        model_name=MODEL,
        body={
            "type": "error",
            "error": {
                "type": "rate_limit_error",
                "message": "Number of requests has exceeded your rate limit.",
            },
        },
    )


def server_error() -> ModelHTTPError:
    return ModelHTTPError(
        status_code=500, model_name=MODEL, body={"error": {"type": "api_error"}}
    )


def failing_on(n: int, error, inner) -> FunctionModel:
    """Answers as `inner` does, but raises `error()` on the nth call."""
    count = {"n": 0}

    async def respond(messages, info: AgentInfo) -> ModelResponse:
        count["n"] += 1
        if count["n"] == n:
            raise error()
        return (
            await inner.function(messages, info)
            if _is_async(inner)
            else inner.function(messages, info)
        )

    return FunctionModel(respond, model_name="standin")


def _is_async(model) -> bool:
    import inspect

    return inspect.iscoroutinefunction(model.function)


@pytest.fixture
def live(tmp_path, ledger_path):
    def run(argv, model):
        out: list[str] = []
        env = tmp_path / ".env"
        env.write_text("ANTHROPIC_API_KEY=test-not-a-key\n")
        n = int(argv[argv.index("--cases") + 1])
        code = main(
            argv,
            make_model=lambda name, purpose: model,
            confirm=lambda prompt: f"send {n} case{'s' if n != 1 else ''} to {MODEL}",
            out=out.append,
            env_file=env,
            ledger_path=ledger_path,
            recordings_dir=tmp_path / "recordings",
            runs_dir=tmp_path / "runs",
            batching=lambda size: None,
        )
        return code, out, tmp_path / "recordings" / MODEL

    return run


THREE = [
    "--live",
    "--cases",
    "3",
    "--case-ids",
    "DEV-0001",
    "DEV-0002",
    "DEV-0003",
    "--model",
    MODEL,
]


@pytest.mark.parametrize(
    ("error", "said"),
    [(credit_error, "credit balance is too low"), (rate_error, "rate limit")],
)
def test_a_spend_or_rate_limit_stops_the_agent_run_with_one_line(
    live, ledger_path, error, said
):
    code, out, recordings = live(THREE, failing_on(2, error, template_writer()))
    assert code == 1
    stops = [line for line in out if line.startswith("Stopped")]
    assert len(stops) == 1 and "\n" not in stops[0]
    assert "DEV-0002" in stops[0] and said in stops[0]
    assert "Traceback" not in "\n".join(out)
    # Nothing for the failed call; the one before it stays.
    assert sorted(p.name for p in recordings.iterdir()) == ["DEV-0001-explanation.json"]
    assert [r["case_id"] for r in Ledger(ledger_path).rows()] == ["DEV-0001"]


def test_a_limit_on_the_first_call_writes_nothing_at_all(live, ledger_path):
    code, out, recordings = live(THREE, failing_on(1, credit_error, template_writer()))
    assert code == 1
    assert not recordings.exists()
    assert Ledger(ledger_path).rows() == []
    assert sum(line.startswith("Stopped") for line in out) == 1


def test_a_limit_in_a_batch_chunk_keeps_the_calls_that_came_back(live, ledger_path):
    argv = [*THREE[:-2], "--model", MODEL, "--batch", "--chunk-size", "3"]
    code, out, recordings = live(argv, failing_on(2, credit_error, template_writer()))
    assert code == 1
    names = sorted(p.name for p in recordings.iterdir())
    assert len(names) == 2 and len(Ledger(ledger_path).rows()) == 2
    assert {r["case_id"] for r in Ledger(ledger_path).rows()} == {
        n.removesuffix("-explanation.json") for n in names
    }
    assert sum(line.startswith("Stopped") for line in out) == 1


def test_any_other_api_error_is_not_swallowed(live):
    with pytest.raises(ModelHTTPError):
        live(THREE, failing_on(2, server_error, template_writer()))


# --- The judge ------------------------------------------------------------------------


def _judge_items():
    from decimal import Decimal

    from award_agent.agent.result import ExplanationInput
    from award_agent.evals.labels import JudgeItem
    from award_agent.extraction.verdict import Outcome

    result = ExplanationInput(
        outcome=Outcome.CORRECT,
        headline="Paid at least the award minimum",
        expected_gross=Decimal("100.00"),
        paid_gross=Decimal("100.00"),
    )
    items = [
        JudgeItem(
            case_id=f"DEV-{n:04d}",
            writer=w,
            outcome="correct",
            format="pdf",
            text="Fine: $100.00.",
        )
        for n in (1, 2)
        for w in ("agent", "baseline")
    ]
    return items, {"DEV-0001": result, "DEV-0002": result}


def _passing_judge():
    def respond(messages, info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[
                TextPart(
                    json.dumps({c: {"passed": True, "reason": "ok"} for c in CRITERIA})
                )
            ]
        )

    return FunctionModel(respond, model_name="standin")


def test_a_spend_limit_stops_the_judge_with_one_line(tmp_path, ledger_path):
    out: list[str] = []
    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_API_KEY=test-not-a-key\n")
    code = judge_run.main(
        ["--live", "--model", MODEL, "--cases", "2"],
        make_model=lambda name, purpose: failing_on(2, credit_error, _passing_judge()),
        confirm=lambda prompt: f"send 2 cases to {MODEL}",
        out=out.append,
        env_file=env,
        ledger_path=ledger_path,
        recordings_dir=tmp_path / "recordings",
        scores_path=tmp_path / "scores.jsonl",
        items=_judge_items,
    )
    assert code == 1
    stops = [line for line in out if line.startswith("Stopped")]
    assert len(stops) == 1 and "credit balance is too low" in stops[0]
    assert len(list((tmp_path / "recordings" / MODEL).iterdir())) == 1
    assert len(Ledger(ledger_path).rows()) == 1
    assert len((tmp_path / "scores.jsonl").read_text().splitlines()) == 1
