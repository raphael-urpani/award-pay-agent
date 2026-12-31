"""The held-out run option (--heldout) for the agent eval and baseline B
(decisions 42 and 47; docs/design/app.md section 1), with stand-ins.

The held-out set here is a stand-in: three dev case files copied into a
temporary folder with their own manifest. These tests never open, list or
read evals/heldout/ (CLAUDE.md), and nothing is sent to the API.
"""

import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from agent_standins import template_writer
from extraction_standins import extraction_from_truth
from pydantic_ai.messages import BinaryContent, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from test_commands import GUIDE_BYTES, baseline_standin
from test_spend_limit import failing_on, rate_error

from award_agent.evals import baseline_run, heldout, replay
from award_agent.evals.spend import Ledger

ROOT = Path(__file__).resolve().parents[2]
DEV_DIR = ROOT / "data" / "synthetic" / "dev"
REAL_HELDOUT = ROOT / "evals" / "heldout"
SONNET = "claude-sonnet-5-5"
OPUS = "claude-opus-5-5"
IDS = ("DEV-0002", "DEV-0013", "DEV-0037")  # a PDF, a photo, a PDF with a needed gap
CLEAN = ""
HEAD = "0123456789abcdef0123456789abcdef01234567"


def make_heldout(folder: Path, ids=IDS, *, generator_version=None) -> Path:
    """A stand-in held-out set: dev case files under their own manifest."""
    cases = folder / "cases"
    cases.mkdir(parents=True)
    listed = {}
    for case_id in ids:
        data = (DEV_DIR / "cases" / f"{case_id}.json").read_bytes()
        if generator_version is not None and case_id == ids[0]:
            record = json.loads(data)
            record["meta"]["generator_version"] = generator_version
            data = json.dumps(record, indent=2).encode()
        (cases / f"{case_id}.json").write_bytes(data)
        listed[f"{case_id}.json"] = hashlib.sha256(data).hexdigest()
    manifest = {"set": "heldout", "count": len(ids), "cases": listed}
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2))
    (folder / "RUNS.md").write_text("# Held-out runs\n")
    return folder


def git_standin(status: str = CLEAN, calls: list | None = None):
    def git(args):
        if calls is not None:
            calls.append(args)
        if args[0] == "status":
            return status
        if args[0] == "rev-parse":
            return HEAD + "\n"
        raise AssertionError(f"unexpected git call {args}")

    return git


def by_document(cases, rate_book):
    """Every stand-in case's rendered documents (as sent), by their bytes."""
    render = heldout.rendered_in_memory(rate_book)
    out = {}
    for case in cases:
        for kind, (doc, truth) in render(case).items():
            out[doc.data] = (case.case_id, kind, truth)
    return out


def reader(documents: dict, calls: list | None = None) -> FunctionModel:
    """A perfect extraction stand-in: it knows a document only by its bytes."""

    def respond(messages, info: AgentInfo) -> ModelResponse:
        data = next(
            c.data
            for m in messages
            for part in getattr(m, "parts", ())
            if isinstance(part, UserPromptPart)
            for c in part.content
            if isinstance(c, BinaryContent) and c.data in documents
        )
        if calls is not None:
            calls.append(data)
        _, _, truth = documents[data]
        return ModelResponse(
            parts=[TextPart(extraction_from_truth(truth).model_dump_json())]
        )

    return FunctionModel(respond, model_name="standin")


@pytest.fixture
def held(tmp_path):
    return make_heldout(tmp_path / "heldout")


@pytest.fixture
def run_agent(tmp_path, held, ledger_path, rate_book):
    """replay.main with --heldout against the stand-in set. Returns
    (exit code, printed lines, explanation calls, extraction calls)."""

    def run(
        argv,
        *,
        typed=None,
        status=CLEAN,
        folder=None,
        frozen=None,
        fail_on=None,
    ):
        folder = folder or held
        from award_agent.synthetic.load import load_cases

        documents = by_document(load_cases(folder, heldout=True), rate_book)
        explained: list = []
        extracted: list = []
        out: list[str] = []
        env = tmp_path / ".env"
        env.write_text("ANTHROPIC_API_KEY=test-not-a-key\n")

        def make_model(name, purpose):
            if purpose == "extraction":
                m = reader(documents, extracted)
                if fail_on is not None:
                    m = failing_on(fail_on, rate_error, m)
                return {"payslip": m, "roster": m}
            return template_writer(explained)

        def confirm(prompt):
            if typed is None:
                raise AssertionError("asked for a confirmation it shouldn't need")
            return typed

        code = replay.main(
            argv,
            make_model=make_model,
            confirm=confirm,
            out=out.append,
            env_file=env,
            ledger_path=ledger_path,
            heldout_dir=folder,
            git=git_standin(status),
            frozen=frozen,
        )
        return code, out, explained, extracted

    return run


AGENT = ["--live", "--heldout", "--cases", "3", "--model", SONNET]
AGENT_PHRASE = f"send 3 held-out cases to {SONNET}"


def listing(folder: Path) -> set[str]:
    return {str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()}


def no_case_ids(lines) -> bool:
    text = "\n".join(lines)
    return not any(case_id in text for case_id in IDS)


# --- The options -----------------------------------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        ["--batch"],
        ["--offset", "1"],
        ["--user", "dont-know"],
        ["--case-ids", "DEV-0002", "DEV-0013", "DEV-0037"],
    ],
    ids=["batch", "offset", "user", "case-ids"],
)
def test_heldout_refuses_the_dev_only_agent_options(run_agent, extra):
    with pytest.raises(SystemExit):
        run_agent([*AGENT, *extra])


def test_heldout_needs_live(run_agent):
    with pytest.raises(SystemExit):
        run_agent(["--replay", "--heldout"])


def test_the_injection_run_is_not_a_heldout_run(run_agent):
    with pytest.raises(SystemExit):
        run_agent(
            ["--live", "--heldout", "--injection", "--cases", "1", "--model", SONNET]
        )


def test_heldout_takes_every_case_or_none(run_agent):
    code, out, explained, extracted = run_agent(
        ["--live", "--heldout", "--cases", "2", "--model", SONNET]
    )
    assert code == 2 and not explained and not extracted
    assert any("all 3 held-out cases" in line for line in out), out


# --- Refusals before anything is sent --------------------------------------------


def test_a_dirty_working_tree_is_refused(run_agent, held):
    before = listing(held)
    code, out, explained, extracted = run_agent(
        AGENT, status=" M src/award_agent/x.py\n"
    )
    assert code == 2 and not explained and not extracted
    assert any("uncommitted" in line for line in out), out
    assert listing(held) == before  # no ledger, no recordings


def test_dirty_held_out_files_are_counted_not_named(run_agent):
    status = "?? evals/heldout/cases/DEV-0002.json\n M evals/heldout/manifest.json\n"
    code, out, _, _ = run_agent(AGENT, status=status)
    assert code == 2
    assert any("2 files in evals/heldout/" in line for line in out), out
    assert no_case_ids(out)


def test_the_runs_own_outputs_dont_make_the_tree_dirty(run_agent):
    status = " M evals/heldout/RUNS.md\n?? evals/heldout/live/spend.csv\n"
    code, out, _, _ = run_agent(AGENT, status=status, typed=AGENT_PHRASE)
    assert code == 0, out


def test_another_generator_version_is_refused(run_agent, tmp_path):
    old = make_heldout(tmp_path / "old", generator_version="0.1.0")
    code, out, explained, extracted = run_agent(AGENT, folder=old)
    assert code == 2 and not explained and not extracted
    assert any("generator version" in line for line in out), out
    assert no_case_ids(out)


def stale_copy(source: Path, folder: Path, pattern: str) -> Path:
    """A copy of one committed dev recording with another prompt version."""
    folder.mkdir(parents=True)
    path = min(source.glob(pattern))
    record = json.loads(path.read_text())
    record["prompt_version"] = "000000000000"
    (folder / path.name).write_text(json.dumps(record))
    return folder


@pytest.mark.parametrize("which", ["extraction", "explanation"])
def test_a_prompt_that_differs_from_the_committed_recordings_is_refused(
    run_agent, tmp_path, which
):
    source = {
        "extraction": (replay.EXTRACTION_RECORDINGS, "DEV-*-payslip.json"),
        "explanation": (replay.EXPLANATION_RECORDINGS, "DEV-*-explanation.json"),
    }[which]
    frozen = {which: stale_copy(source[0], tmp_path / which, source[1])}
    code, out, explained, extracted = run_agent(AGENT, frozen=frozen)
    assert code == 2 and not explained and not extracted
    assert any(f"{which} prompt or schema" in line for line in out), out


def test_the_heldout_budget_is_15_dollars_and_its_own(run_agent, held, ledger_path):
    live = held / "live"
    Ledger(live / "spend.csv").create()
    Ledger(live / "spend.csv").append_raw(cost_usd="14.99", set="heldout")
    code, out, explained, _ = run_agent(AGENT)
    assert code == 2 and not explained
    assert any(line.startswith("Stopped: not started") for line in out), out
    assert any("$15.00" in line for line in out)
    assert Ledger(ledger_path).rows() == []  # stage 6's ledger is untouched


# --- The run ---------------------------------------------------------------------


def test_the_agent_heldout_run_prints_totals_only_and_records(
    run_agent, held, ledger_path
):
    before = listing(held)
    code, out, explained, extracted = run_agent(AGENT, typed=AGENT_PHRASE)
    assert code == 0, out
    assert len(explained) == 3 and len(extracted) == 6  # live extraction, both docs
    assert no_case_ids(out)
    text = "\n".join(out)
    assert "| Verdict accuracy | 100.0%" in text
    assert "Held-out budget $15.00" in text
    # Its own ledger: two extraction rows and one explanation row a case.
    rows = Ledger(held / "live" / "spend.csv").rows()
    assert sorted(r["kind"] for r in rows) == ["explanation"] * 3 + ["extraction"] * 6
    assert {r["set"] for r in rows} == {"heldout"}
    assert Ledger(ledger_path).rows() == []
    # Only the run's outputs were written: no rendered documents anywhere.
    added = listing(held) - before
    assert added and all(p.startswith("live/") for p in added - {"RUNS.md"})
    assert not any(p.endswith((".pdf", ".jpg")) for p in added)
    assert "Version 1 held-out run: agent" in (held / "RUNS.md").read_text()
    assert HEAD[:12] in (held / "RUNS.md").read_text()


def test_documents_go_in_their_rendered_format(run_agent, held, rate_book):
    """DEV-0013 is a photo: the stand-in is sent the JPEG, as rendered."""
    _, _, _, extracted = run_agent(AGENT, typed=AGENT_PHRASE)
    assert sum(data.startswith(b"%PDF") for data in extracted) == 4
    assert sum(data.startswith(b"\xff\xd8") for data in extracted) == 2


def test_a_second_agent_heldout_run_is_refused(run_agent):
    assert run_agent(AGENT, typed=AGENT_PHRASE)[0] == 0
    code, out, explained, extracted = run_agent(AGENT, typed=AGENT_PHRASE)
    assert code == 2 and not explained and not extracted
    assert any("already recorded" in line for line in out), out


def test_a_stopped_run_resumes_without_resending(run_agent, held):
    # The 3rd extraction call is refused for a rate limit: case 1 is done,
    # case 2 stops. Its other document's call isn't in the ledger.
    code, out, explained, _ = run_agent(AGENT, typed=AGENT_PHRASE, fail_on=3)
    assert code == 1
    assert any(line.startswith("Stopped:") for line in out), out
    assert no_case_ids(out)
    assert not (held / "live" / "completed.json").exists()
    code, out, explained, extracted = run_agent(
        AGENT, typed="send 2 held-out cases to claude-sonnet-5-5"
    )
    assert code == 0, out
    assert len(explained) == 2 and len(extracted) == 4
    assert any("3 of 3 held-out cases recorded" in line for line in out), out


# --- Baseline B ------------------------------------------------------------------


class Calls:
    count = 0


@pytest.fixture
def run_base(tmp_path, held, ledger_path, rate_book, cases_by_id):
    def run(argv, *, typed=None, status=CLEAN, frozen=None, explanation=None):
        from award_agent.synthetic.load import load_cases

        cases = load_cases(held, heldout=True)
        payslips = {
            data: case_id
            for data, (case_id, kind, _) in by_document(cases, rate_book).items()
            if kind == "payslip"
        }
        calls = Calls()
        out: list[str] = []
        env = tmp_path / ".env"
        env.write_text("ANTHROPIC_API_KEY=test-not-a-key\n")
        guide = tmp_path / "guide.pdf"
        guide.write_bytes(GUIDE_BYTES)

        def confirm(prompt):
            if typed is None:
                raise AssertionError("asked for a confirmation it shouldn't need")
            return typed

        code = baseline_run.main(
            argv,
            make_model=lambda name, purpose: baseline_standin(
                cases_by_id,
                calls,
                payslips,
                **({"explanation": explanation} if explanation else {}),
            ),
            confirm=confirm,
            out=out.append,
            env_file=env,
            ledger_path=ledger_path,
            guide_path=guide,
            heldout_dir=held,
            git=git_standin(status),
            frozen=frozen,
        )
        return code, out, calls

    return run


BASE = [
    "--live",
    "--heldout",
    "--variant",
    "B",
    "--model",
    OPUS,
    "--cases",
    "3",
    "--no-batch",
]
BASE_PHRASE = f"send 3 held-out cases to {OPUS}"


@pytest.mark.parametrize(
    "argv",
    [
        ["--replay", "--heldout", "--variant", "B", "--model", OPUS, "--cases", "3"],
        ["--live", "--heldout", "--variant", "A", "--model", SONNET, "--cases", "3"],
        [
            "--live",
            "--heldout",
            "--variant",
            "B",
            "--model",
            SONNET,
            "--cases",
            "3",
            "--no-batch",
        ],
        ["--live", "--heldout", "--variant", "B", "--model", OPUS, "--cases", "3"],
    ],
    ids=["replay", "variant-a", "not-opus", "batch"],
)
def test_baseline_heldout_is_variant_b_on_opus_by_normal_calls(run_base, argv):
    with pytest.raises(SystemExit):
        run_base(argv)


def test_baseline_heldout_refuses_a_dirty_tree(run_base):
    code, out, calls = run_base(BASE, status="?? notes.txt\n")
    assert code == 2 and calls.count == 0
    assert any("uncommitted" in line for line in out), out


def test_baseline_heldout_refuses_another_baseline_prompt(run_base, tmp_path):
    folder = baseline_run.RECORDINGS / OPUS / "B"
    frozen = {"baseline": stale_copy(folder, tmp_path / "b", "DEV-*.json")}
    code, out, calls = run_base(BASE, frozen=frozen)
    assert code == 2 and calls.count == 0
    assert any("baseline prompt or schema" in line for line in out), out


def test_the_baseline_heldout_run_prints_totals_only_and_records(
    run_base, run_agent, held, ledger_path
):
    assert run_agent(AGENT, typed=AGENT_PHRASE)[0] == 0  # the agent goes first
    code, out, calls = run_base(BASE, typed=BASE_PHRASE)
    assert code == 0, out
    assert calls.count == 3
    assert no_case_ids(out)
    text = "\n".join(out)
    assert "| Verdict accuracy | 100.0%" in text and "Held-out budget $15.00" in text
    rows = Ledger(held / "live" / "spend.csv").rows()
    assert sorted({r["kind"] for r in rows}) == [
        "baseline",
        "explanation",
        "extraction",
    ]
    assert Ledger(ledger_path).rows() == []
    assert "Version 1 held-out run: baseline B" in (held / "RUNS.md").read_text()
    code, out, calls = run_base(BASE, typed=BASE_PHRASE)
    assert code == 2 and calls.count == 0
    assert any("already recorded" in line for line in out), out


# --- The dev replay and CI never touch evals/heldout/ ----------------------------

_WATCH = {"on": False, "seen": []}


def _audit(event, args):
    if _WATCH["on"] and event in ("open", "os.listdir", "os.scandir") and args:
        path = args[0]
        if isinstance(path, (str, bytes, Path)):
            p = str(Path(path if not isinstance(path, bytes) else path.decode()))
            if p.startswith(str(REAL_HELDOUT)):
                _WATCH["seen"].append((event, p))


sys.addaudithook(_audit)


def test_the_dev_replays_never_open_or_list_the_heldout_folder(tmp_path):
    _WATCH["seen"].clear()
    _WATCH["on"] = True
    try:
        code = replay.main(
            [
                "--replay",
                "--case-ids",
                "DEV-0001",
                "DEV-0013",
                "--out",
                str(tmp_path / "o.json"),
            ]
        )
        base = baseline_run.main(
            ["--replay", "--variant", "A", "--model", SONNET, "--cases", "2"],
            out=lambda line: None,
            documents=None,
        )
    finally:
        _WATCH["on"] = False
    assert code == 0 and base == 0
    assert _WATCH["seen"] == []


def test_ci_pytest_and_ruff_leave_the_heldout_folder_alone():
    import tomllib

    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert "heldout" not in ci and "--live" not in ci
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert config["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]
    assert "evals/heldout" in config["tool"]["ruff"]["extend-exclude"]


def test_no_test_names_the_real_heldout_folder_except_to_refuse_it():
    """Every test that names evals/heldout/ does so to check a refusal."""
    allowed = {
        "test_heldout.py",  # this file: REAL_HELDOUT is only watched for
        "test_generate.py",
        "test_inventory.py",  # checks the scan never opens it
        "test_render.py",
        "test_run.py",
        "test_spend.py",
        "test_publish.py",  # checks the public tree leaves it out (decision 55)
    }
    named = {
        p.name
        for p in (ROOT / "tests").rglob("test_*.py")
        if "heldout" in p.read_text(encoding="utf-8")
    }
    assert named <= allowed, named - allowed


def test_the_heldout_budget_constant():
    assert heldout.BUDGET == Decimal("15.00")


def test_the_watch_itself_catches_an_open_and_a_listing(tmp_path, monkeypatch):
    """The audit hook above would see the dev replays touch the folder."""
    import award_agent  # noqa: F401  (the hook is installed at import of this file)

    watched = tmp_path / "watched"
    watched.mkdir()
    (watched / "x.json").write_text("{}")
    monkeypatch.setattr(sys.modules[__name__], "REAL_HELDOUT", watched)
    _WATCH["seen"].clear()
    _WATCH["on"] = True
    try:
        (watched / "x.json").read_text()
        list(watched.iterdir())
    finally:
        _WATCH["on"] = False
    assert {event for event, _ in _WATCH["seen"]} >= {"open", "os.listdir"} or {
        event for event, _ in _WATCH["seen"]
    } >= {"open", "os.scandir"}


@pytest.mark.parametrize("command", ["agent", "baseline"])
def test_a_full_heldout_run_needs_confirm_full_run(command):
    argv = {
        "agent": ["--live", "--heldout", "--cases", "50", "--model", SONNET],
        "baseline": [*BASE[:-2], "50", "--no-batch"],
    }[command]
    parse = replay.parse_options if command == "agent" else baseline_run.parse_options
    with pytest.raises(SystemExit):
        parse(argv)
    assert parse([*argv, "--confirm-full-run"]).heldout


# --- The fair ungrounded-number split, totals only --------------------------------

PLANTED = (
    "You were short $999.99. Penalty rates are in clause 29.2. "
    "The uniform allowance is in clause 88.8."
)


def test_the_heldout_split_counts_totals_and_wrong_clauses_only(
    run_agent, run_base, held, rate_book, calendar
):
    from award_agent.evals.ungrounded_split import Sources

    assert run_agent(AGENT, typed=AGENT_PHRASE)[0] == 0
    assert run_base(BASE, typed=BASE_PHRASE, explanation=PLANTED)[0] == 0
    sources = Sources.from_texts(
        "Pay guide text.", "88.8 Uniform allowance\n29 Superannuation\n"
    )
    lines = heldout.ungrounded_table(
        held, sources=sources, guide=GUIDE_BYTES, rate_book=rate_book, calendar=calendar
    )
    text = "\n".join(lines)
    rows = {
        cells[1].strip(): [c.strip() for c in cells[2:-1]]
        for cells in (line.split("|") for line in lines[2:])
    }
    assert lines[0] == "| | Baseline B (Opus) | Agent |"
    assert rows["Cases"] == ["3", "3"]
    # Per case: $999.99 and clause 29.2 found nowhere; clause 88.8 is in the
    # stand-in award and not in the engine's result.
    assert rows["found nowhere (own working or invented)"] == ["6", "0"]
    assert rows["of which wrong clause numbers"] == ["3", "0"]
    assert rows["in the pay guide or award (true, not ours)"] == ["3", "0"]
    assert rows["Not recorded"] == ["0", "0"]
    # Totals only: no item, no case ID.
    assert "999.99" not in text and "29.2" not in text and "88.8" not in text
    assert no_case_ids(lines)


def test_the_heldout_split_counts_what_isnt_recorded(held, rate_book, calendar):
    from award_agent.evals.ungrounded_split import Sources

    lines = heldout.ungrounded_table(
        held,
        sources=Sources.from_texts("", ""),
        guide=GUIDE_BYTES,
        rate_book=rate_book,
        calendar=calendar,
    )
    assert "| Not recorded | 3 | 3 |" in lines
