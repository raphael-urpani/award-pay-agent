"""End-to-end metrics, the CI replay with no API calls, and the decision 41
thresholds (agent design sections 6 and 7)."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from award_agent.evals import replay
from award_agent.evals.metrics import (
    metrics_table,
    summarise,
    threshold_failures,
)
from award_agent.extraction.score import Effect

ROOT = Path(__file__).resolve().parents[2]
SOME = ("DEV-0001", "DEV-0002", "DEV-0005", "DEV-0013", "DEV-0121", "DEV-0171")


@pytest.fixture(scope="module")
def replayed(cases_by_id, rate_book, calendar):
    return replay.replay_cases(
        [cases_by_id[c] for c in SOME], rate_book=rate_book, calendar=calendar
    )


def test_replay_uses_the_committed_sonnet_recordings(replayed):
    records, stale = replayed
    assert not stale
    assert [r.case_id for r in records] == list(SOME)
    assert all(r.effect is Effect.MATCH for r in records)
    assert all(r.cost_usd > 0 for r in records)  # from the recorded tokens
    assert all(r.latency_s and r.latency_s > 0 for r in records)
    assert {r.format for r in records} <= {"pdf", "scan", "photo"}
    gap = next(r for r in records if r.case_id == "DEV-0171")
    assert gap.needs_confirmation_first_round and gap.questions >= 1
    # Every dev explanation is recorded (2026-12-23: the full 200-case run,
    # then the 36 re-recorded after the hint and after-midnight fixes).
    # Every dev explanation is recorded (2026-12-24: after decision 45, the 7
    # July cases, DEV-0005 among them, were re-recorded).
    recorded = {r.case_id: r.explanation_recorded for r in records}
    assert recorded == dict.fromkeys(SOME, True)
    assert all(bool(r.words) == recorded[r.case_id] for r in records)  # LLM only


def test_the_metrics_table_has_every_section_6_metric_by_format(replayed):
    summary = summarise(replayed[0])
    assert set(summary["by_format"]) <= {"pdf", "scan", "photo"}
    table = metrics_table(summary)
    for heading in (
        "Verdict accuracy",
        "Missed underpayments",
        "False alarms",
        "Underpayment exact",
        "Can't-check matched",
        "Asked the user (first round)",
        "Still needs confirmation",
        "Questions per case",
        "Grounding: first-attempt rejections",
        "Grounding: rejected after retry",
        "Template fallbacks",
        "Cost",
        "Latency p50",
        "Latency p95",
    ):
        assert heading in table, heading
    assert "| All |" in table.replace("| all |", "| All |")


def broken(records, **update):
    first = records[0].model_copy(update=update)
    return [first, *records[1:]]


def test_a_clean_run_passes_the_thresholds(replayed):
    assert threshold_failures(summarise(replayed[0]), accepted=None, stale=[]) == []


@pytest.mark.parametrize(
    ("update", "words"),
    [
        ({"effect": Effect.MISSED_UNDERPAYMENT}, "missed underpayment"),
        ({"effect": Effect.FALSE_ALARM}, "false alarm"),
        ({"rejected_after_retry": True}, "grounding"),
    ],
)
def test_each_threshold_fails_when_broken(replayed, update, words):
    failures = threshold_failures(
        summarise(broken(replayed[0], **update)), accepted=None, stale=[]
    )
    assert failures and words in " ".join(failures).lower()


def test_a_stale_recording_fails(replayed):
    failures = threshold_failures(
        summarise(replayed[0]), accepted=None, stale=["DEV-0001-payslip.json"]
    )
    assert failures and "stale" in failures[0]


def test_accuracy_below_the_last_accepted_run_fails(replayed):
    summary = summarise(broken(replayed[0], effect=Effect.WRONG_AMOUNT))
    assert threshold_failures(summary, accepted={"verdict_accuracy": 1.0}, stale=[])
    assert not threshold_failures(
        summarise(replayed[0]), accepted={"verdict_accuracy": 1.0}, stale=[]
    )


def test_a_recording_with_another_prompt_version_is_stale(
    tmp_path, cases_by_id, rate_book, calendar
):
    src = ROOT / "tests" / "extraction" / "recordings" / "claude-sonnet-5-5"
    dst = tmp_path / "claude-sonnet-5-5"
    dst.mkdir()
    for kind in ("payslip", "roster"):
        record = json.loads((src / f"DEV-0001-{kind}.json").read_text())
        if kind == "payslip":
            record["prompt_version"] = "000000000000"
        (dst / f"DEV-0001-{kind}.json").write_text(json.dumps(record))
    _, stale = replay.replay_cases(
        [cases_by_id["DEV-0001"]],
        rate_book=rate_book,
        calendar=calendar,
        extraction_dir=dst,
    )
    assert stale == ["DEV-0001-payslip.json"]


def test_the_command_writes_the_job_summary_and_fails_on_a_threshold(tmp_path):
    summary_md = tmp_path / "summary.md"
    out = tmp_path / "ci-latest.json"
    code = replay.main(
        [
            "--replay",
            "--case-ids",
            *SOME[:2],
            "--summary",
            str(summary_md),
            "--out",
            str(out),
        ]
    )
    assert code == 0
    assert "Verdict accuracy" in summary_md.read_text()
    latest = json.loads(out.read_text())
    assert latest["all"]["cases"] == 2
    accepted = tmp_path / "accepted.json"
    accepted.write_text(json.dumps({"verdict_accuracy": 1.01}))
    code = replay.main(
        [
            "--replay",
            "--case-ids",
            *SOME[:2],
            "--accepted",
            str(accepted),
            "--out",
            str(out),
        ]
    )
    assert code == 1


def test_the_command_refuses_a_live_run():
    with pytest.raises(SystemExit):
        replay.main(["--case-ids", "DEV-0001"])  # no --replay: live runs are stage 6c


def test_ci_runs_the_replay_and_writes_the_job_summary():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert "scripts/run_agent_eval.py --replay" in workflow
    assert "GITHUB_STEP_SUMMARY" in workflow


def test_costs_are_in_dollars_from_the_price_table(replayed):
    assert all(isinstance(r.cost_usd, Decimal) for r in replayed[0])
