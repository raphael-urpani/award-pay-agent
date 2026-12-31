"""The live commands for the baseline, the judge and the hand labels, run
with stand-in models: nothing is sent to the API."""

import csv
import json
from decimal import Decimal

import pytest
from pydantic_ai.messages import BinaryContent, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from test_spend_limit import failing_on

from award_agent.evals import baseline_run, judge_run, labels_run
from award_agent.evals.judge import CRITERIA
from award_agent.evals.labels import JudgeItem
from award_agent.evals.spend import Ledger
from award_agent.evals.subset import load_subset
from award_agent.extraction.score import answer_key

OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"
GUIDE_TOKENS = 86_000
GUIDE_BYTES = b"%PDF stand-in guide"


def baseline_standin(
    cases_by_id,
    calls,
    by_payslip,
    output_tokens=6_000,
    miss_on=None,
    explanation="A stand-in explanation.",
):
    """Answers each case with its answer key's verdict and amount. It knows
    the case only by the payslip in the prompt, as a real model would see
    it. The first call writes the cache; later ones read it, except call
    `miss_on`, which misses the cache and writes it again."""

    def respond(messages, info: AgentInfo) -> ModelResponse:
        payslip = next(
            c.data
            for m in messages
            for part in getattr(m, "parts", ())
            if isinstance(part, UserPromptPart)
            for c in part.content
            if isinstance(c, BinaryContent) and c.data in by_payslip
        )
        key = answer_key(cases_by_id[by_payslip[payslip]])
        calls.count += 1
        first = calls.count in (1, miss_on)
        # Only variant B sends the pay guide, so only it has guide tokens.
        guide = (
            GUIDE_TOKENS
            if any(
                isinstance(c, BinaryContent) and c.data == GUIDE_BYTES
                for m in messages
                for part in getattr(m, "parts", ())
                if isinstance(part, UserPromptPart)
                for c in part.content
            )
            else 0
        )
        usage = RequestUsage(
            input_tokens=8_000 + guide,
            output_tokens=output_tokens,
            cache_read_tokens=0 if first else guide,
            cache_write_tokens=guide if first else 0,
            cache_write_1h_tokens=guide if first else 0,
        )
        body = {
            "verdict": key.verdict.value,
            "expected_gross": None,
            "paid_gross": None,
            "underpayment": str(key.underpayment) if key.underpayment else None,
            "lines": [],
            "cant_check_reasons": [],
            "missing_information": [],
            "explanation": explanation,
        }
        return ModelResponse(parts=[TextPart(json.dumps(body))], usage=usage)

    return FunctionModel(respond, model_name="standin")


class Calls:
    count = 0


@pytest.fixture(scope="module")
def by_payslip(cases_by_id, rate_book, calendar):
    from award_agent.evals.baseline import baseline_documents

    out = {}
    for cid in load_subset():
        payslip, _, _ = baseline_documents(cases_by_id[cid], rate_book, calendar)
        out[payslip.data] = cid
    return out


@pytest.fixture
def run_baseline(tmp_path, ledger_path, cases_by_id, by_payslip):
    def run(
        argv,
        *,
        typed=None,
        guide=True,
        order=(),
        fail_on=None,
        output_tokens=6_000,
        miss_on=None,
    ):
        calls = Calls()
        out: list[str] = []
        env = tmp_path / ".env"
        env.write_text("ANTHROPIC_API_KEY=test-not-a-key\n")
        guide_path = tmp_path / "guide.pdf"
        if guide:
            guide_path.write_bytes(GUIDE_BYTES)

        def confirm(prompt):
            if typed is None:
                raise AssertionError("asked for a confirmation it shouldn't need")
            return typed

        code = baseline_run.main(
            argv,
            make_model=lambda name, purpose: (
                baseline_standin(cases_by_id, calls, by_payslip, output_tokens, miss_on)
                if fail_on is None
                else failing_on(
                    fail_on[0],
                    fail_on[1],
                    baseline_standin(
                        cases_by_id, calls, by_payslip, output_tokens, miss_on
                    ),
                )
            ),
            confirm=confirm,
            out=out.append,
            env_file=env,
            ledger_path=ledger_path,
            recordings_dir=tmp_path / "recordings",
            guide_path=guide_path,
            documents=None,  # draw the PDFs in memory
            batching=lambda size: None,
            runs_dir=tmp_path / "runs",
        )
        return code, out, calls, tmp_path / "recordings"

    return run


def test_a_missing_pay_guide_stops_the_baseline(run_baseline):
    code, out, calls, _ = run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", "2"], guide=False
    )
    assert code == 2 and calls.count == 0
    assert any("data/raw/" in line for line in out)


def test_the_baseline_sends_nothing_without_the_typed_confirmation(
    run_baseline, ledger_path
):
    code, out, calls, recordings = run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", "7"], typed="no"
    )
    assert code == 2 and calls.count == 0 and not recordings.exists()
    assert any("Estimated cost" in line for line in out)


def test_baseline_b_sends_five_normal_calls_then_batches_and_records(
    run_baseline, ledger_path
):
    ids = load_subset()[:7]
    code, out, _, recordings = run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", "7"],
        typed=f"send 7 cases to {OPUS}",
        order=ids,
    )
    assert code == 0, out
    rows = Ledger(ledger_path).rows()
    assert [r["batch"] for r in rows] == ["false"] * 5 + ["true"] * 2
    assert all(r["kind"] == "baseline" for r in rows)
    folder = recordings / OPUS / "B"
    assert sorted(p.stem for p in folder.iterdir()) == sorted(ids)
    record = json.loads((folder / f"{ids[0]}.json").read_text())
    assert record["variant"] == "B" and record["batch"] is False
    assert {"prompt_version", "schema_version", "responses", "calls"} <= set(record)
    assert any("recomputed" in line.lower() for line in out)


def test_the_baseline_replays_from_its_recordings(run_baseline, tmp_path):
    ids = load_subset()[:7]
    run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", "7"],
        typed=f"send 7 cases to {OPUS}",
        order=ids,
    )
    code, out, calls, _ = run_baseline(
        ["--replay", "--variant", "B", "--model", OPUS, "--cases", "7"]
    )
    assert code == 0 and calls.count == 0
    text = "\n".join(out)
    assert "| Verdict accuracy | 100.0%" in text
    assert "Numbers not in the result or documents" in text


def test_a_rerun_skips_the_cases_already_recorded(run_baseline, ledger_path):
    ids = load_subset()[:7]
    run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", "7"],
        typed=f"send 7 cases to {OPUS}",
        order=ids,
    )
    code, out, calls, _ = run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", "7"]
    )
    assert code == 0 and calls.count == 0
    assert any("Nothing to send" in line for line in out)


def test_variant_a_goes_by_batch_from_the_first_case(run_baseline, ledger_path):
    ids = load_subset()[:6]
    code, out, _, _ = run_baseline(
        ["--live", "--variant", "A", "--model", SONNET, "--cases", "6"],
        typed=f"send 6 cases to {SONNET}",
        order=ids,
    )
    assert code == 0, out
    assert [r["batch"] for r in Ledger(ledger_path).rows()] == ["true"] * 6


def test_variant_a_is_limited_to_the_first_30(run_baseline):
    with pytest.raises(SystemExit):
        run_baseline(
            [
                "--live",
                "--variant",
                "A",
                "--model",
                SONNET,
                "--cases",
                "31",
                "--confirm-full-run",
            ]
        )


# --- The judge and the labels ----------------------------------------------------------


def _items_and_results():
    """Six stand-in explanations (3 cases, both writers) and their results."""
    from award_agent.agent.result import ExplanationInput
    from award_agent.extraction.verdict import Outcome

    result = ExplanationInput(
        outcome=Outcome.CORRECT,
        headline="Paid at least the award minimum",
        expected_gross=Decimal("100.00"),
        paid_gross=Decimal("100.00"),
    )
    items, results = [], {}
    for n in range(1, 4):
        cid = f"DEV-{n:04d}"
        results[cid] = result
        for writer in ("agent", "baseline"):
            items.append(
                JudgeItem(
                    case_id=cid,
                    writer=writer,
                    outcome="correct",
                    format="pdf",
                    text=f"The minimum is $100.00 and you were paid $100.00 ({writer}).",
                )
            )
    return items, results


def judge_standin(calls):
    def respond(messages, info: AgentInfo) -> ModelResponse:
        calls.append(1)
        body = {c: {"passed": True, "reason": "fine"} for c in CRITERIA}
        return ModelResponse(parts=[TextPart(json.dumps(body))])

    return FunctionModel(respond, model_name="standin")


@pytest.fixture
def run_judge(tmp_path, ledger_path):
    def run(argv, *, typed=None, items=True):
        calls: list = []
        out: list[str] = []
        env = tmp_path / ".env"
        env.write_text("ANTHROPIC_API_KEY=test-not-a-key\n")
        found = (
            _items_and_results() if items else "DEV-0001-explanation.json is missing"
        )
        code = judge_run.main(
            argv,
            make_model=lambda name, purpose: judge_standin(calls),
            confirm=lambda prompt: typed or "",
            out=out.append,
            env_file=env,
            ledger_path=ledger_path,
            recordings_dir=tmp_path / "recordings",
            scores_path=tmp_path / "scores.jsonl",
            items=lambda: found,
        )
        return code, out, calls, tmp_path

    return run


def test_the_judge_needs_the_recorded_explanations(run_judge):
    code, out, calls, _ = run_judge(
        ["--live", "--model", SONNET, "--cases", "3"], items=False
    )
    assert code == 2 and calls == []
    assert any("missing" in line for line in out)


def test_the_judge_sends_nothing_without_the_confirmation(run_judge, ledger_path):
    code, _, calls, _ = run_judge(["--live", "--model", SONNET, "--cases", "3"])
    assert code == 2 and calls == [] and Ledger(ledger_path).rows() == []


def test_the_judge_scores_records_and_replays(run_judge, ledger_path):
    code, out, calls, tmp = run_judge(
        ["--live", "--model", SONNET, "--cases", "3"], typed=f"send 3 cases to {SONNET}"
    )
    assert code == 0, out
    assert len(calls) == 6  # 3 cases, both writers
    scores = [
        json.loads(line) for line in (tmp / "scores.jsonl").read_text().splitlines()
    ]
    assert len(scores) == 6
    assert set(scores[0]["scores"]) == set(CRITERIA)
    assert all(r["kind"] == "judge" for r in Ledger(ledger_path).rows())
    (tmp / "scores.jsonl").unlink()
    code, out, calls2, _ = run_judge(["--replay", "--model", SONNET, "--cases", "3"])
    assert code == 0 and calls2 == []
    assert len((tmp / "scores.jsonl").read_text().splitlines()) == 6


def test_labels_pick_writes_the_csv_and_agreement_reports(tmp_path):
    items, results = _items_and_results()
    labels, key = tmp_path / "explanations.csv", tmp_path / "key.csv"
    out: list[str] = []
    assert (
        labels_run.main(
            ["pick"],
            items=lambda: (items, results),
            labels_path=labels,
            key_path=key,
            out=out.append,
        )
        == 0
    )
    with labels.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 6 and all(row["complete"] == "" for row in rows)
    for row in rows:
        for c in CRITERIA:
            row[c] = "pass"
        row["clear"] = "fail"  # the judge says pass: 0% on "clear"
    with labels.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    scores = tmp_path / "scores.jsonl"
    with scores.open("w") as f:
        for item in items:
            f.write(
                json.dumps(
                    {
                        "case_id": item.case_id,
                        "writer": item.writer,
                        "scores": {
                            c: {"passed": True, "reason": "x"} for c in CRITERIA
                        },
                    }
                )
                + "\n"
            )
    out.clear()
    code = labels_run.main(
        ["agreement", "--scores", str(scores)],
        items=lambda: (items, results),
        labels_path=labels,
        key_path=key,
        out=out.append,
    )
    text = "\n".join(out)
    assert code == 0
    assert "- clear: 0 of 6 agree (0%), not valid" in text
    assert "- complete: 6 of 6 agree (100%), valid" in text


def test_a_spend_limit_stops_the_baseline_with_one_line(run_baseline, ledger_path):
    from test_spend_limit import credit_error

    ids = load_subset()[:3]
    code, out, _, recordings = run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", "3"],
        typed=f"send 3 cases to {OPUS}",
        order=ids,
        fail_on=(2, credit_error),
    )
    assert code == 1
    stops = [line for line in out if line.startswith("Stopped")]
    assert len(stops) == 1 and "credit balance is too low" in stops[0]
    assert ids[1] in stops[0]
    assert sorted(p.stem for p in (recordings / OPUS / "B").iterdir()) == [ids[0]]
    assert [r["case_id"] for r in Ledger(ledger_path).rows()] == [ids[0]]


# --- Every option runs end to end (after the "doesn't know" run crashed) -----------------

MODELS = (OPUS, SONNET, "claude-haiku-5-5")


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("variant", ["A", "B"])
def test_every_baseline_variant_runs_live_then_replays(
    run_baseline, ledger_path, variant, model
):
    ids = load_subset()[:3]
    code, out, calls, recordings = run_baseline(
        ["--live", "--variant", variant, "--model", model, "--cases", "3"],
        typed=f"send 3 cases to {model}",
        order=ids,
    )
    assert code == 0, out
    assert calls.count == 3
    assert sorted(p.stem for p in (recordings / model / variant).iterdir()) == sorted(
        ids
    )
    rows = Ledger(ledger_path).rows()
    assert len(rows) == 3 and {r["kind"] for r in rows} == {"baseline"}
    code, out, calls, _ = run_baseline(
        ["--replay", "--variant", variant, "--model", model, "--cases", "3"]
    )
    assert code == 0, out
    assert calls.count == 0
    assert any("| Verdict accuracy | 100.0%" in line for line in out)


@pytest.mark.parametrize(
    ("extra", "n"),
    [(["--max-cost", "5.00"], 3), (["--confirm-full-run"], 21)],
    ids=["max-cost", "confirm-full-run"],
)
def test_the_other_baseline_options_run_end_to_end(run_baseline, ledger_path, extra, n):
    code, out, calls, _ = run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", str(n), *extra],
        typed=f"send {n} cases to {OPUS}",
        order=load_subset()[:n],
    )
    assert code == 0, out
    assert calls.count == n and len(Ledger(ledger_path).rows()) == n


@pytest.mark.parametrize(
    "extra", [["--max-cost", "1.00"], ["--confirm-full-run"]], ids=["max-cost", "full"]
)
def test_the_other_judge_options_run_end_to_end(run_judge, ledger_path, extra):
    code, out, calls, _ = run_judge(
        ["--live", "--model", SONNET, "--cases", "3", *extra],
        typed=f"send 3 cases to {SONNET}",
    )
    assert code == 0, out
    assert len(calls) == 6 and len(Ledger(ledger_path).rows()) == 6


def test_agent_then_baseline_then_the_judge_with_its_own_item_loader(
    tmp_path, ledger_path, run_baseline, monkeypatch
):
    """The judge's real item loader (judge_items), not a stand-in list: it
    reads the agent's recorded explanations and baseline B's recordings."""
    from agent_standins import template_writer

    from award_agent.evals.replay import main as agent_main

    ids = load_subset()[:3]
    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_API_KEY=test-not-a-key\n")
    out: list[str] = []
    code = agent_main(
        ["--live", "--cases", "3", "--case-ids", *ids, "--model", SONNET],
        make_model=lambda name, purpose: template_writer([]),
        confirm=lambda prompt: f"send 3 cases to {SONNET}",
        out=out.append,
        env_file=env,
        ledger_path=ledger_path,
        recordings_dir=tmp_path / "agent",
        runs_dir=tmp_path / "agent-runs",
        batching=lambda size: None,
    )
    assert code == 0, out
    code, out, _, baseline_dir = run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", "3"],
        typed=f"send 3 cases to {OPUS}",
        order=ids,
    )
    assert code == 0, out
    monkeypatch.setattr(
        judge_run, "EXPLANATION_RECORDINGS", tmp_path / "agent" / SONNET
    )
    monkeypatch.setattr(judge_run, "BASELINE_RECORDINGS", baseline_dir)
    calls: list = []
    for mode, typed in (("--live", f"send 3 cases to {SONNET}"), ("--replay", "")):
        out = []
        code = judge_run.main(
            [mode, "--model", SONNET, "--cases", "3"],
            make_model=lambda name, purpose: judge_standin(calls),
            confirm=lambda prompt, typed=typed: typed,
            out=out.append,
            env_file=env,
            ledger_path=ledger_path,
            recordings_dir=tmp_path / "judge",
            scores_path=tmp_path / f"scores{mode}.jsonl",
        )
        assert code == 0, (mode, out)
    assert len(calls) == 6  # live only: 3 cases, both writers
    kinds = [r["kind"] for r in Ledger(ledger_path).rows()]
    assert kinds.count("explanation") == 3
    assert kinds.count("baseline") == 3
    assert kinds.count("judge") == 6


# --- The first baseline step: variant B on Opus, the 5 normal calls only ----------
# (decision 39: they write the cache, measure latency and the real tokens, and the
# remaining 55 cases' batch estimate is recomputed from them before any batch.)


def test_the_first_step_sends_5_normal_calls_reports_and_stops(
    run_baseline, ledger_path
):
    from award_agent.evals.baseline_run import recompute_from
    from award_agent.evals.spend import Usage
    from award_agent.extraction.costs import load_prices

    code, out, calls, _ = run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", "5"],
        typed=f"send 5 cases to {OPUS}",
    )
    assert code == 0, out
    assert calls.count == 5
    rows = Ledger(ledger_path).rows()
    assert [r["batch"] for r in rows] == ["false"] * 5  # no batch at all
    assert not any(line.startswith("Chunk") for line in out)
    text = "\n".join(out)
    # Measured cost per call: as sent, and as a batch call reading the cache.
    for n, row in enumerate(rows, start=1):
        assert (
            f"Call {n} ({row['case_id']}): ${Decimal(row['cost_usd']):.4f} as sent"
            in (text)
        ), text
    # The cache-read share on calls 2 to 5 (the stand-in reads the whole guide).
    assert "Calls 2 to 5 read 100% of the cached pay guide (4 of 4 cache hits)" in text
    # The other 55 of the subset, by batch, recomputed from the real tokens.
    usages = [
        Usage(
            input_tokens=int(r["input_tokens"]),
            cache_read_tokens=int(r["cache_read_tokens"]),
            cache_write_5m_tokens=int(r["cache_write_5m_tokens"]),
            cache_write_1h_tokens=int(r["cache_write_1h_tokens"]),
            output_tokens=int(r["output_tokens"]),
        )
        for r in rows
    ]
    expected = recompute_from(load_prices()[OPUS], "B")(usages, 55)
    assert (
        "The other 55 cases of the subset by batch, recomputed from these 5 calls: "
        + expected.text()
    ) in text


def test_the_first_step_stops_on_the_0_22_rule(run_baseline, ledger_path):
    # 25,000 output tokens: about $0.25 as a batch call, over $0.22 a case.
    code, out, calls, _ = run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", "5"],
        typed=f"send 5 cases to {OPUS}",
        output_tokens=25_000,
    )
    assert code == 1
    assert calls.count == 1  # stopped after the first call
    assert len(Ledger(ledger_path).rows()) == 1
    assert any("over the $0.22 a case" in line for line in out), out


def test_a_normal_first_call_with_the_cache_write_doesn_t_trip_the_rule(
    run_baseline,
):
    # 6,000 output tokens: the 1-hour write makes the call itself dear, but the
    # rule judges its batch-equivalent cost (decision 39), so the run goes on.
    code, out, calls, _ = run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", "5"],
        typed=f"send 5 cases to {OPUS}",
    )
    assert code == 0 and calls.count == 5
    assert not any("over the $0.22" in line for line in out)


def test_the_first_step_refuses_to_start_past_the_budget(run_baseline, ledger_path):
    ledger = Ledger(ledger_path)
    ledger.append(
        {
            "date": "2026-12-23",
            "run": "earlier",
            "set": "dev",
            "kind": "explanation",
            "model": SONNET,
            "case_id": "DEV-0001",
            "batch": "false",
            "requests": 1,
            "input_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_5m_tokens": 0,
            "cache_write_1h_tokens": 0,
            "output_tokens": 0,
            "cost_usd": "24.90",
        }
    )
    code, out, calls, _ = run_baseline(
        ["--live", "--variant", "B", "--model", OPUS, "--cases", "5"],
        typed=f"send 5 cases to {OPUS}",
    )
    assert code == 2 and calls.count == 0
    assert any(line.startswith("Stopped: not started") for line in out), out


# --- --no-batch: the rest of baseline B as sequential normal calls -----------------
# (2026-12-24: a batched request missed the shared cache, DEV-0004, $0.47.)

NO_BATCH = ["--live", "--variant", "B", "--model", OPUS, "--no-batch"]


def _earlier_row(ledger, cost: str):
    ledger.append(
        {
            "date": "2026-12-23",
            "run": "earlier",
            "set": "dev",
            "kind": "explanation",
            "model": SONNET,
            "case_id": "DEV-0001",
            "batch": "false",
            "requests": 1,
            "input_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_5m_tokens": 0,
            "cache_write_1h_tokens": 0,
            "output_tokens": 0,
            "cost_usd": cost,
        }
    )


def test_no_batch_is_for_variant_b_only():
    with pytest.raises(SystemExit):
        baseline_run.parse_options(
            [
                "--live",
                "--variant",
                "A",
                "--model",
                SONNET,
                "--cases",
                "3",
                "--no-batch",
            ]
        )


def test_no_batch_sends_the_rest_one_at_a_time_and_skips_recorded(
    run_baseline, ledger_path
):
    ids = load_subset()[:7]
    code, out, calls, recordings = run_baseline(
        [*NO_BATCH, "--cases", "3"], typed=f"send 3 cases to {OPUS}"
    )
    assert code == 0, out
    code, out, calls, recordings = run_baseline(
        [*NO_BATCH, "--cases", "7"], typed=f"send 4 cases to {OPUS}"
    )
    assert code == 0, out
    assert calls.count == 4  # the 3 recorded cases are skipped
    assert any("3 of 7 cases are recorded already" in line for line in out)
    rows = Ledger(ledger_path).rows()
    assert [r["case_id"] for r in rows] == ids  # in order, one at a time
    assert all(r["batch"] == "false" for r in rows)
    assert not any(line.startswith("Chunk") for line in out)
    for case_id in ids:
        record = json.loads((recordings / OPUS / "B" / f"{case_id}.json").read_text())
        assert record["batch"] is False
        assert record["latency_s"] > 0  # latency recorded, as for the agent


def test_no_batch_lets_the_first_call_write_the_cache(run_baseline, ledger_path):
    code, out, _, _ = run_baseline(
        [*NO_BATCH, "--cases", "3"], typed=f"send 3 cases to {OPUS}"
    )
    assert code == 0, out
    first = Ledger(ledger_path).rows()[0]
    assert int(first["cache_write_1h_tokens"]) > 0
    assert Decimal(first["cost_usd"]) > Decimal("0.25")  # allowed: the first call
    assert any("wrote the cached pay guide" in line for line in out), out


def test_no_batch_reports_the_cache_hit_share_as_it_goes(run_baseline):
    code, out, _, _ = run_baseline(
        [*NO_BATCH, "--cases", "4"], typed=f"send 4 cases to {OPUS}"
    )
    assert code == 0, out
    progress = [line for line in out if line.startswith("Call ")]
    assert len(progress) == 4
    assert "cache hits so far 1 of 1 (100%)" in progress[1]
    assert "cache hits so far 3 of 3 (100%)" in progress[3]


def test_no_batch_stops_when_a_later_call_misses_the_cache(run_baseline, ledger_path):
    code, out, calls, _ = run_baseline(
        [*NO_BATCH, "--cases", "5"], typed=f"send 5 cases to {OPUS}", miss_on=3
    )
    assert code == 1
    assert calls.count == 3  # stopped after the call that missed
    assert len(Ledger(ledger_path).rows()) == 3  # the dear call is still recorded
    stop = next(line for line in out if line.startswith("Stopped:"))
    assert "over the $0.25" in stop and "missed the cache" in stop


def test_no_batch_keeps_the_0_22_rule(run_baseline, ledger_path):
    # The first call may write the cache, but its batch-equivalent cost with
    # 25,000 output tokens is over $0.22: the rule still stops the run.
    code, out, calls, _ = run_baseline(
        [*NO_BATCH, "--cases", "5"],
        typed=f"send 5 cases to {OPUS}",
        output_tokens=25_000,
    )
    assert code == 1 and calls.count == 1
    assert any("over the $0.22 a case" in line for line in out), out


def test_no_batch_keeps_the_budget_check(run_baseline, ledger_path):
    _earlier_row(Ledger(ledger_path), "24.90")
    code, out, calls, _ = run_baseline(
        [*NO_BATCH, "--cases", "5"], typed=f"send 5 cases to {OPUS}"
    )
    assert code == 2 and calls.count == 0
    assert any(line.startswith("Stopped: not started") for line in out), out


def test_the_no_batch_estimate_comes_from_the_measured_normal_calls(
    run_baseline, ledger_path
):
    from award_agent.evals.baseline_run import estimate_no_batch
    from award_agent.extraction.costs import load_prices

    run_baseline([*NO_BATCH, "--cases", "4"], typed=f"send 4 cases to {OPUS}")
    rows = Ledger(ledger_path).rows()
    write = Decimal(rows[0]["cost_usd"])  # the call that wrote the cache
    reads = sorted(Decimal(r["cost_usd"]) for r in rows[1:])
    est = estimate_no_batch(load_prices()[OPUS], rows, OPUS, "B", 6)
    assert est.low == write + 5 * reads[0]
    assert est.high == write + 5 * reads[-1]
    assert est.central == write + 5 * sum(reads) / len(reads)
    _, out, calls, _ = run_baseline([*NO_BATCH, "--cases", "10"], typed="no")
    assert calls.count == 0
    header = next(line for line in out if line.startswith("Estimated cost"))
    assert "6 cases, normal calls one at a time, from the measured calls" in header
    assert est.text() in header


# --- Variant A on Sonnet: the same safeguards, at Sonnet's prices -------------------
# (2026-12-24.) Sonnet 5.5's prices are half Opus 5.5's on every token kind, so
# the per-case rule is $0.11 on Sonnet (the same ~19,000 output tokens as $0.22
# on Opus), and the --no-batch cache-miss stop is $0.125.

A_ARGS = ["--live", "--variant", "A", "--model", SONNET]


def test_the_per_case_rule_is_scaled_to_each_model():
    from award_agent.evals.batching import max_call_cost, max_sent_after_first

    assert max_call_cost(OPUS) == Decimal("0.22")
    assert max_call_cost(SONNET) == Decimal("0.11")
    assert max_sent_after_first(OPUS) == Decimal("0.25")
    assert max_sent_after_first(SONNET) == Decimal("0.125")


def test_variant_a_keeps_the_budget_check(run_baseline, ledger_path):
    _earlier_row(Ledger(ledger_path), "24.99")
    code, out, calls, _ = run_baseline(
        [*A_ARGS, "--cases", "5"], typed=f"send 5 cases to {SONNET}"
    )
    assert code == 2 and calls.count == 0
    assert any(line.startswith("Stopped: not started") for line in out), out


def test_variant_a_stops_on_the_sonnet_per_case_rule(run_baseline, ledger_path):
    # 25,000 output tokens: $0.133 a case in a Sonnet batch, over $0.11 but
    # under Opus's $0.22, so this is the Sonnet rule at work.
    code, out, calls, _ = run_baseline(
        [*A_ARGS, "--cases", "10"],
        typed=f"send 10 cases to {SONNET}",
        output_tokens=25_000,
    )
    assert code == 1
    assert calls.count == 5  # stopped after the first chunk
    assert len(Ledger(ledger_path).rows()) == 5  # and all of it recorded
    assert any("over the $0.11 a case" in line for line in out), out


def test_variant_a_runs_through_under_the_rule(run_baseline, ledger_path):
    code, out, calls, _ = run_baseline(
        [*A_ARGS, "--cases", "10"], typed=f"send 10 cases to {SONNET}"
    )
    assert code == 0, out
    assert calls.count == 10
    assert all(r["batch"] == "true" for r in Ledger(ledger_path).rows())


def test_no_batch_on_sonnet_stops_a_cache_miss_at_0_125(run_baseline, ledger_path):
    # Not in the plan (no Sonnet variant B), but if it ran, a Sonnet read call
    # costs about $0.09 here and a miss $0.43: $0.25 would let the miss through.
    code, out, calls, _ = run_baseline(
        ["--live", "--variant", "B", "--model", SONNET, "--no-batch", "--cases", "5"],
        typed=f"send 5 cases to {SONNET}",
        miss_on=3,
    )
    assert code == 1 and calls.count == 3
    stop = next(line for line in out if line.startswith("Stopped:"))
    assert "over the $0.125" in stop and "missed the cache" in stop
