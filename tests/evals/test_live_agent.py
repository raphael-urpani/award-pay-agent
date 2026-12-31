"""Live end-to-end mode of scripts/run_agent_eval.py, with a stand-in model.

Nothing is sent without --live, the case count, the model and the typed
confirmation. Explanations are recorded with their prompt and schema
versions, and the replay then uses them; a stale one still fails."""

import json
from decimal import Decimal

import pytest
from agent_standins import template_writer

from award_agent.agent.explain import PROMPT_VERSION, SCHEMA_VERSION
from award_agent.evals.metrics import summarise, threshold_failures
from award_agent.evals.replay import main, replay_cases
from award_agent.evals.spend import Ledger
from award_agent.extraction.score import Effect

MODEL = "claude-sonnet-5-5"


@pytest.fixture
def live(tmp_path, ledger_path):
    """Runs main() in live mode with a stand-in explanation model. Returns
    (exit code, printed lines, calls made, recordings folder)."""

    def run(argv, *, typed=None, extraction_models=None, env=True):
        calls: list = []
        out: list[str] = []
        prompts: list[str] = []
        env_file = tmp_path / ".env"
        if env:
            env_file.write_text("ANTHROPIC_API_KEY=test-not-a-key\n")

        def make_model(model_name, purpose):
            if purpose == "extraction":
                return extraction_models  # {"payslip": model, "roster": model}
            return template_writer(calls)

        def confirm(prompt: str) -> str:
            prompts.append(prompt)
            if typed is None:
                raise AssertionError("asked for a confirmation it shouldn't need")
            return typed

        code = main(
            argv,
            make_model=make_model,
            confirm=confirm,
            out=out.append,
            env_file=env_file,
            ledger_path=ledger_path,
            recordings_dir=tmp_path / "recordings",
            runs_dir=tmp_path / "runs",
            batching=lambda size: None,
        )
        return code, out, calls, tmp_path / "recordings" / MODEL, prompts

    return run


TWO = ["--live", "--cases", "2", "--model", MODEL]
PHRASE = f"send 2 cases to {MODEL}"


@pytest.mark.parametrize(
    "argv",
    [
        ["--cases", "2", "--model", MODEL],  # no --live
        ["--live", "--model", MODEL],  # no case count
        ["--live", "--cases", "2"],  # no model
        ["--live", "--replay", "--cases", "2", "--model", MODEL],
    ],
)
def test_live_mode_needs_live_the_case_count_and_the_model(live, argv):
    with pytest.raises(SystemExit):
        live(argv)


def test_more_than_20_cases_needs_confirm_full_run(live):
    with pytest.raises(SystemExit):
        live(["--live", "--cases", "21", "--model", MODEL])


def test_without_the_typed_confirmation_nothing_is_sent(live, ledger_path):
    code, out, calls, recordings, prompts = live(TWO, typed="yes")
    assert code == 2
    assert calls == []
    assert not recordings.exists()
    assert Ledger(ledger_path).rows() == []
    assert PHRASE in prompts[0]
    text = "\n".join(out)
    assert "Estimated cost" in text and "spent so far" in text.lower()


def test_without_a_key_it_stops_before_asking(live):
    code, out, calls, _, _ = live(TWO, env=False)
    assert code == 2 and calls == []
    assert any(".env" in line for line in out)


def test_with_the_confirmation_explanations_are_recorded(live, ledger_path):
    code, _, calls, recordings, _ = live(TWO, typed=PHRASE)
    assert code == 0
    assert len(calls) == 2  # one explanation each, both grounded first time
    names = sorted(p.name for p in recordings.iterdir())
    assert names == ["DEV-0001-explanation.json", "DEV-0002-explanation.json"]
    record = json.loads((recordings / names[0]).read_text())
    assert record["prompt_version"] == PROMPT_VERSION
    assert record["schema_version"] == SCHEMA_VERSION
    assert record["model"] == MODEL and record["batch"] is False
    assert record["input_hash"] and record["responses"]
    rows = Ledger(ledger_path).rows()
    assert [r["kind"] for r in rows] == ["explanation", "explanation"]
    assert [r["case_id"] for r in rows] == ["DEV-0001", "DEV-0002"]
    assert Ledger(ledger_path).spent() > 0


def test_the_replay_then_uses_the_recorded_explanations(
    live, cases_by_id, rate_book, calendar
):
    live(TWO, typed=PHRASE)
    _, _, _, recordings, _ = live(TWO, typed=PHRASE)
    cases = [cases_by_id["DEV-0001"], cases_by_id["DEV-0002"]]
    records, stale = replay_cases(
        cases, rate_book=rate_book, calendar=calendar, explanation_dir=recordings
    )
    assert stale == []
    assert [r.explanation_recorded for r in records] == [True, True]
    assert [r.explanation_source for r in records] == ["llm", "llm"]
    assert all(r.effect is Effect.MATCH for r in records)
    assert all(r.cost_usd > Decimal("0.03") for r in records)  # extraction + text


def test_a_stale_explanation_recording_still_fails(
    live, cases_by_id, rate_book, calendar
):
    _, _, _, recordings, _ = live(TWO, typed=PHRASE)
    path = recordings / "DEV-0001-explanation.json"
    record = json.loads(path.read_text())
    record["prompt_version"] = "000000000000"
    path.write_text(json.dumps(record))
    cases = [cases_by_id["DEV-0001"], cases_by_id["DEV-0002"]]
    records, stale = replay_cases(
        cases, rate_book=rate_book, calendar=calendar, explanation_dir=recordings
    )
    assert stale == ["DEV-0001-explanation.json"]
    failures = threshold_failures(summarise(records), accepted=None, stale=stale)
    assert failures and "stale" in failures[0]


def test_the_budget_refuses_a_run_before_anything_is_sent(live, ledger_path):
    Ledger(ledger_path).append_raw(cost_usd="24.99")
    code, out, calls, _, _ = live(TWO)
    assert code == 2 and calls == []
    assert any("$25.00" in line for line in out)


def test_the_other_users_record_under_their_own_names(live):
    code, _, _, recordings, _ = live(
        ["--live", "--cases", "1", "--model", MODEL, "--user", "scripted"],
        typed=f"send 1 case to {MODEL}",
    )
    assert code == 0
    # The scripted set is the 7 dev cases with a shift in July 2026.
    assert [p.name for p in recordings.iterdir()] == [
        "DEV-0005-scripted-explanation.json"
    ]


def test_batch_mode_sends_the_explanations_in_chunks(live, ledger_path):
    code, _, calls, recordings, _ = live(
        [*TWO, "--batch", "--chunk-size", "5"], typed=PHRASE
    )
    assert code == 0 and len(calls) == 2
    record = json.loads((recordings / "DEV-0001-explanation.json").read_text())
    assert record["batch"] is True
    assert [r["batch"] for r in Ledger(ledger_path).rows()] == ["true", "true"]


def test_the_injection_case_is_a_one_case_run(live, cases_by_id, rate_book):
    """It has its own documents, so its extraction is live too (here, a
    perfect stand-in reader of the injected payslip)."""
    from agent_standins import perfect_models

    from award_agent.rendering.choose import Choice, Format
    from award_agent.rendering.render import INJECTION_NOTE, build_documents
    from award_agent.synthetic.load import agent_inputs

    inputs = agent_inputs(cases_by_id["DEV-0018"])
    pair = build_documents(
        inputs, Choice("A", "A", Format.PDF, None, 0), rate_book, note=INJECTION_NOTE
    )
    code, out, calls, recordings, _ = live(
        ["--live", "--injection", "--cases", "1", "--model", MODEL],
        typed=f"send 1 case to {MODEL}",
        extraction_models=perfect_models(pair),
    )
    assert code == 0 and len(calls) == 1
    names = sorted(p.name for p in recordings.iterdir())
    assert names == [
        "INJECTION-DEV-0018-explanation.json",
        "INJECTION-DEV-0018-payslip.json",
        "INJECTION-DEV-0018-roster.json",
    ]
    text = "\n".join(out)
    assert "INJECTION-DEV-0018" in text and "match" in text.lower()


def test_the_injection_run_needs_exactly_one_case(live):
    with pytest.raises(SystemExit):
        live(["--live", "--injection", "--cases", "2", "--model", MODEL])


# --- Named cases (--case-ids) ------------------------------------------------------

PICKED = ["DEV-0040", "DEV-0050", "DEV-0007", "DEV-0015", "DEV-0097"]
FIVE = ["--live", "--cases", "5", "--case-ids", *PICKED, "--model", MODEL]


def test_case_ids_sends_exactly_the_named_cases_in_order(live, ledger_path):
    code, out, calls, recordings, prompts = live(FIVE, typed=f"send 5 cases to {MODEL}")
    assert code == 0, out
    assert prompts == [prompts[0]] and f"send 5 cases to {MODEL}" in prompts[0]
    assert len(calls) == 5
    assert sorted(p.name for p in recordings.iterdir()) == sorted(
        f"{c}-explanation.json" for c in PICKED
    )
    assert [r["case_id"] for r in Ledger(ledger_path).rows()] == PICKED
    assert all(r["batch"] == "false" for r in Ledger(ledger_path).rows())
    # Each named case's outcome line, in the order given.
    lines = [line for line in out if line.startswith("DEV-")]
    assert [line.split(":")[0] for line in lines] == PICKED
    assert all("(match)" in line for line in lines)


def test_case_ids_must_name_as_many_cases_as_cases(live):
    with pytest.raises(SystemExit):
        live(["--live", "--cases", "4", "--case-ids", *PICKED, "--model", MODEL])


def test_a_case_id_outside_the_dev_set_is_refused_before_asking(live):
    code, out, calls, recordings, _ = live(
        ["--live", "--cases", "1", "--case-ids", "HELDOUT-0001", "--model", MODEL]
    )
    assert code == 2 and calls == [] and not recordings.exists()
    assert any("HELDOUT-0001" in line for line in out)


def test_case_ids_estimate_is_priced_for_the_named_count(live):
    from award_agent.evals.spend import explanation_estimate
    from award_agent.extraction.costs import load_prices

    _, out, _, _, _ = live(FIVE, typed="no")
    expected = explanation_estimate(load_prices()[MODEL], 5, batch=False)
    assert any(expected.text() in line for line in out)


# --- Every option runs end to end (after the "doesn't know" run crashed) -----------------
#
# The 14-case "doesn't know" run crashed before any call: DontKnowUser took
# no arguments, but the live command builds every user as USERS[name](inputs).
# No test ran the command with --user dont-know. These run each user, with
# normal calls and by batch, through the whole command with a stand-in model.

USER_RUNS = {
    "main": ("", "DEV-0001"),
    "scripted": ("scripted-", "DEV-0005"),
    "dont-know": ("dont_know-", "DEV-0037"),
}


@pytest.mark.parametrize("batch", [False, True], ids=["normal", "batch"])
@pytest.mark.parametrize("user", list(USER_RUNS))
def test_every_user_runs_end_to_end(live, ledger_path, tmp_path, user, batch):
    tag, first = USER_RUNS[user]
    argv = ["--live", "--cases", "2", "--model", MODEL, "--user", user]
    if batch:
        argv += ["--batch", "--chunk-size", "5"]
    code, out, calls, recordings, _ = live(argv, typed=PHRASE)
    assert code == 0, out
    assert len(calls) == 2
    names = sorted(p.name for p in recordings.iterdir())
    assert len(names) == 2 and all(n.startswith("DEV-") for n in names)
    assert f"{first}-{tag}explanation.json" in names
    rows = Ledger(ledger_path).rows()
    assert len(rows) == 2
    assert {r["kind"] for r in rows} == {"explanation"}
    assert {r["batch"] for r in rows} == {"true" if batch else "false"}
    (folder,) = (tmp_path / "runs").iterdir()
    summary = json.loads((folder / "summary.json").read_text())
    assert summary["user"] == user
    assert [c["case_id"] for c in summary["cases"]] == [
        n.split("-explanation")[0].removesuffix(f"-{tag.rstrip('-')}")
        if tag
        else n.removesuffix("-explanation.json")
        for n in names
    ]


def test_the_dont_know_set_is_the_14_needed_gap_cases(live, ledger_path):
    code, out, calls, recordings, _ = live(
        ["--live", "--cases", "14", "--model", MODEL, "--user", "dont-know"],
        typed=f"send 14 cases to {MODEL}",
    )
    assert code == 0, out
    assert len(calls) == 14 and len(Ledger(ledger_path).rows()) == 14
    assert len(list(recordings.iterdir())) == 14


def test_the_injection_run_records_and_writes_ledger_rows(
    live, ledger_path, cases_by_id, rate_book
):
    from agent_standins import perfect_models

    from award_agent.rendering.choose import Choice, Format
    from award_agent.rendering.render import INJECTION_NOTE, build_documents
    from award_agent.synthetic.load import agent_inputs

    pair = build_documents(
        agent_inputs(cases_by_id["DEV-0018"]),
        Choice("A", "A", Format.PDF, None, 0),
        rate_book,
        note=INJECTION_NOTE,
    )
    code, out, _, recordings, _ = live(
        ["--live", "--injection", "--cases", "1", "--model", MODEL],
        typed=f"send 1 case to {MODEL}",
        extraction_models=perfect_models(pair),
    )
    assert code == 0, out
    assert len(list(recordings.iterdir())) == 3
    kinds = sorted(r["kind"] for r in Ledger(ledger_path).rows())
    assert kinds == ["explanation", "extraction", "extraction"]


@pytest.mark.parametrize(
    "extra",
    [["--offset", "3"], ["--max-cost", "1.00"], ["--case-ids", "DEV-0037", "DEV-0055"]],
    ids=["offset", "max-cost", "case-ids"],
)
def test_the_other_live_options_run_end_to_end(live, ledger_path, extra):
    argv = ["--live", "--cases", "2", "--model", MODEL, "--user", "dont-know", *extra]
    code, out, calls, _, _ = live(argv, typed=PHRASE)
    assert code == 0, out
    assert len(calls) == 2 and len(Ledger(ledger_path).rows()) == 2


def test_every_simulated_user_is_built_from_the_agent_inputs(cases_by_id):
    from award_agent.evals.live import USERS
    from award_agent.synthetic.load import agent_inputs

    inputs = agent_inputs(cases_by_id["DEV-0037"])
    for name, cls in USERS.items():
        user = cls(inputs)
        assert user.inputs is inputs, name
    with pytest.raises(TypeError):
        USERS["dont-know"](cases_by_id["DEV-0037"])  # never the whole case
