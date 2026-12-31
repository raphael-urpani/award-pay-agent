"""The live-run command, without the API (docs/design/extraction.md sections
7.3 and 8): the full-run guard, the cost estimate, the key handling, the
cache, the cost log, and a scan of everything written for "sk-ant".

main() is called in-process with temporary folders and a temporary .env,
never the repo's, so no test can reach the API even if a .env exists.
"""

import csv
import json
import os
from decimal import Decimal
from pathlib import Path

import pytest
from extraction_standins import Calls, answering, documents_of, extraction_from_truth

from award_agent.extraction.cache import ResponseCache, cache_key
from award_agent.extraction.costs import PRICES, call_cost, estimate, load_prices, scrub
from award_agent.extraction.run import main
from award_agent.extraction.settings import MissingKeyError, load_api_key

ROOT = Path(__file__).resolve().parents[2]
FAKE_KEY = "sk-ant-api03-" + "FAKE" * 20  # not a real key
CACHE_COLUMNS = (
    "cache_write_5m_usd_per_mtok",
    "cache_write_1h_usd_per_mtok",
    "cache_read_usd_per_mtok",
)


@pytest.fixture
def folders(tmp_path):
    return {
        "env_file": tmp_path / ".env",
        "runs_dir": tmp_path / "runs",
        "cache_dir": tmp_path / "cache",
        "recordings_dir": tmp_path / "recordings",
    }


class Output:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, *parts) -> None:
        self.lines.append(" ".join(str(p) for p in parts))

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def standin_models(rendered, calls):
    def make_model(case_id, kind):
        payslip, roster = rendered[case_id]
        truth = payslip.truth if kind == "payslip" else roster.truth
        return answering(extraction_from_truth(truth), calls)

    return make_model


def run(argv, folders, rendered, *, make_model=None, out=None):
    return main(
        argv,
        documents=lambda case: documents_of(rendered[case.case_id]),
        make_model=make_model,
        out=out or Output(),
        **folders,
    )


# --- The key (design 8) ------------------------------------------------------------


def test_the_key_is_read_from_env_and_never_put_in_os_environ(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text(f"ANTHROPIC_API_KEY={FAKE_KEY}\n", encoding="utf-8")
    key = load_api_key(env)
    assert key.get_secret_value() == FAKE_KEY
    assert FAKE_KEY not in repr(key) and FAKE_KEY not in str(key)
    assert "ANTHROPIC_API_KEY" not in os.environ


def test_a_missing_env_file_or_key_is_a_clear_error(tmp_path):
    with pytest.raises(MissingKeyError, match=r"\.env"):
        load_api_key(tmp_path / ".env")
    env = tmp_path / ".env"
    env.write_text("OTHER=1\nANTHROPIC_API_KEY=\n", encoding="utf-8")
    with pytest.raises(MissingKeyError, match="ANTHROPIC_API_KEY"):
        load_api_key(env)


def test_only_settings_py_reads_the_env_file():
    source = ROOT / "src" / "award_agent"
    readers = [
        p.relative_to(source).as_posix()
        for p in source.rglob("*.py")
        if "dotenv" in p.read_text(encoding="utf-8")
    ]
    assert readers == ["extraction/settings.py"]
    for p in source.rglob("*.py"):
        assert "os.environ[" not in p.read_text(encoding="utf-8"), p


# --- Prices and the estimate (design 5.3 and 7.3) ----------------------------------


def test_the_price_table_is_committed_and_recorded_in_sources():
    prices = load_prices()
    assert set(prices) == {"claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"}
    opus = prices["claude-opus-5-5"]
    assert (opus.input_per_mtok, opus.output_per_mtok) == (Decimal(4), Decimal(20))
    assert opus.source == "https://platform.claude.com/docs/en/about-claude/pricing"
    assert str(opus.read_on) == "2026-12-22"
    # Cache prices, read 2026-12-22 (agent design section 6.2): cache reads on
    # Opus and Sonnet 5.5 are 0.05x input; Haiku 5.5 uses the standard 0.1x.
    rows = {r["model"]: r for r in csv.DictReader(PRICES.open(encoding="utf-8"))}
    assert [rows["claude-opus-5-5"][c] for c in CACHE_COLUMNS] == ["5", "8", "0.20"]
    assert [rows["claude-sonnet-5-5"][c] for c in CACHE_COLUMNS] == [
        "2.50",
        "4",
        "0.10",
    ]
    assert [rows["claude-haiku-5-5"][c] for c in CACHE_COLUMNS] == [
        "0.125",
        "0.20",
        "0.01",
    ]
    sources = (ROOT / "data" / "SOURCES.md").read_text(encoding="utf-8")
    assert PRICES.relative_to(ROOT).as_posix() in sources


def test_call_cost_is_computed_by_code_from_the_table():
    prices = load_prices()
    assert call_cost(prices["claude-opus-5-5"], 1_000_000, 1_000_000) == Decimal(24)
    assert call_cost(prices["claude-sonnet-5-5"], 5_000, 1_000) == Decimal("0.02")
    assert call_cost(prices["claude-haiku-5-5"], 10_000, 2_000) == Decimal("0.002")
    with pytest.raises(ValueError, match="100000"):
        call_cost(prices["claude-haiku-5-5"], 100_001, 10)  # a different price tier
    with pytest.raises(ValueError, match="cache"):
        call_cost(prices["claude-opus-5-5"], 10, 10, cache_read_tokens=5)


def test_the_estimate_counts_cached_documents_as_free():
    opus = load_prices()["claude-opus-5-5"]
    # 20 cases = 40 calls; per call 5,000-7,000 input and 1,250-3,000 output tokens.
    assert estimate(opus, 40) == (Decimal("1.80"), Decimal("3.52"))
    assert estimate(opus, 0) == (Decimal(0), Decimal(0))


# --- The command's guards ------------------------------------------------------------


def test_more_than_20_cases_needs_confirm_full_run(folders, rendered):
    out = Output()
    with pytest.raises(SystemExit) as stop:
        main(
            ["--set", "dev", "--cases", "21", "--model", "claude-opus-5-5"],
            documents=lambda case: pytest.fail("documents read before the guard"),
            out=out,
            **folders,
        )
    assert stop.value.code == 2


def test_a_confirmed_full_run_prints_its_estimate_then_stops_without_a_key(
    folders, rendered
):
    out = Output()
    argv = [
        "--set",
        "dev",
        "--cases",
        "200",
        "--model",
        "claude-opus-5-5",
        "--confirm-full-run",
    ]
    assert run(argv, folders, rendered, out=out) == 2
    assert "Estimated cost: $18.00–$35.20 for 400 calls (0 cached)" in out.text
    assert out.text.index("Estimated cost") < out.text.index(".env")
    assert not folders["runs_dir"].exists()  # nothing written, no call made


def test_a_key_missing_from_env_stops_before_the_first_call(folders, rendered):
    folders["env_file"].write_text("ANTHROPIC_API_KEY=\n", encoding="utf-8")
    out = Output()
    argv = ["--set", "dev", "--cases", "2", "--model", "claude-sonnet-5-5"]
    assert run(argv, folders, rendered, out=out) == 2
    assert "Estimated cost" in out.text and "ANTHROPIC_API_KEY" in out.text
    assert not folders["runs_dir"].exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["--set", "heldout", "--cases", "2", "--model", "claude-opus-5-5"],
        ["--set", "dev", "--cases", "2", "--model", "gpt-5"],
        ["--set", "dev", "--cases", "0", "--model", "claude-opus-5-5"],
        ["--set", "dev", "--model", "claude-opus-5-5"],
    ],
)
def test_bad_options_are_refused(argv, folders):
    with pytest.raises(SystemExit) as stop:
        main(argv, out=Output(), **folders)
    assert stop.value.code == 2


def test_max_cost_stops_before_a_call_would_pass_it(folders, rendered):
    calls = Calls()
    out = Output()
    argv = [
        "--set",
        "dev",
        "--cases",
        "2",
        "--model",
        "claude-opus-5-5",
        "--max-cost",
        "0.05",
    ]
    code = run(
        argv, folders, rendered, make_model=standin_models(rendered, calls), out=out
    )
    assert code == 1
    assert calls.count == 0
    assert "--max-cost" in out.text


# --- A run with stand-in models -------------------------------------------------------

ARGV = ["--set", "dev", "--cases", "3", "--model", "claude-opus-5-5", "--record"]


def test_a_run_writes_the_cost_log_summary_and_recordings(folders, rendered):
    calls = Calls()
    assert run(ARGV, folders, rendered, make_model=standin_models(rendered, calls)) == 0
    assert calls.count == 6
    (run_dir,) = folders["runs_dir"].iterdir()
    lines = [json.loads(x) for x in (run_dir / "calls.jsonl").read_text().splitlines()]
    assert len(lines) == 6
    for line in lines:
        assert {
            "case_id",
            "document",
            "model",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "requests",
            "latency_s",
            "cost_usd",
            "pydantic_ai_cost_usd",
            "from_cache",
        } <= set(line)
        assert line["from_cache"] is False
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["run"]["model"] == "claude-opus-5-5"
    assert summary["run"]["cases"] == 3
    assert summary["run"]["prompt_version"] and summary["run"]["schema_version"]
    assert summary["fields"]["layer2"]["all"]["accuracy"] == 1.0
    assert set(summary["latency"]) >= {"p50_s", "p95_s"}
    assert Decimal(summary["cost"]["total_usd"]) > 0
    # one folder per model, so models never overwrite each other's recordings
    model_dir = folders["recordings_dir"] / "claude-opus-5-5"
    assert len(list(model_dir.glob("DEV-*.json"))) == 6
    assert not list(folders["recordings_dir"].glob("*.json"))
    for path in model_dir.glob("*.json"):
        assert json.loads(path.read_text())["model"] == "claude-opus-5-5"


def test_named_cases_run_in_the_order_given(folders, rendered):
    calls = Calls()
    argv = [
        "--set",
        "dev",
        "--case-ids",
        "DEV-0003",
        "DEV-0001",
        "--model",
        "claude-haiku-5-5",
        "--record",
    ]
    assert run(argv, folders, rendered, make_model=standin_models(rendered, calls)) == 0
    assert calls.count == 4
    (run_dir,) = folders["runs_dir"].iterdir()
    lines = [json.loads(x) for x in (run_dir / "calls.jsonl").read_text().splitlines()]
    assert [line["case_id"] for line in lines] == ["DEV-0003"] * 2 + ["DEV-0001"] * 2
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["run"]["case_ids"] == ["DEV-0003", "DEV-0001"]
    assert summary["run"]["cases"] == 2
    assert summary["run"]["offset"] is None
    recorded = folders["recordings_dir"] / "claude-haiku-5-5"
    assert sorted(p.name for p in recorded.iterdir()) == [
        "DEV-0001-payslip.json",
        "DEV-0001-roster.json",
        "DEV-0003-payslip.json",
        "DEV-0003-roster.json",
    ]


@pytest.mark.parametrize(
    "picked",
    [
        ["--case-ids", "DEV-9999"],  # not a dev case
        ["--case-ids", "HELD-0001"],
        ["--case-ids", "DEV-0001", "DEV-0001"],  # the same case twice
        ["--case-ids", "DEV-0001", "--cases", "2"],  # one way to pick, not two
        ["--case-ids", "DEV-0001", "--offset", "3"],
        ["--case-ids"],
        [],  # no way to pick
    ],
)
def test_bad_case_picks_are_refused(picked, folders):
    argv = ["--set", "dev", *picked, "--model", "claude-opus-5-5"]
    with pytest.raises(SystemExit) as stop:
        main(
            argv,
            documents=lambda case: pytest.fail("documents read"),
            out=Output(),
            **folders,
        )
    assert stop.value.code == 2


def test_more_than_20_named_cases_needs_confirm_full_run(folders):
    ids = [f"DEV-{n:04d}" for n in range(1, 22)]
    argv = ["--set", "dev", "--case-ids", *ids, "--model", "claude-opus-5-5"]
    with pytest.raises(SystemExit) as stop:
        main(
            argv,
            documents=lambda case: pytest.fail("documents read"),
            out=Output(),
            **folders,
        )
    assert stop.value.code == 2


def test_an_unchanged_case_comes_from_the_cache(folders, rendered):
    calls = Calls()
    make_model = standin_models(rendered, calls)
    assert run(ARGV, folders, rendered, make_model=make_model) == 0
    out = Output()
    assert run(ARGV, folders, rendered, make_model=make_model, out=out) == 0
    assert calls.count == 6  # the second run made no calls
    assert "Estimated cost: $0.00–$0.00 for 0 calls (6 cached)" in out.text
    assert run([*ARGV, "--no-cache"], folders, rendered, make_model=make_model) == 0
    assert calls.count == 12


def test_the_cache_key_changes_with_every_input():
    base = {
        "model": "claude-opus-5-5",
        "settings": {"anthropic_effort": "low"},
        "prompt_version": "a" * 12,
        "schema_version": "b" * 12,
        "document": "payslip",
        "data": b"%PDF-1.4 one",
    }
    key = cache_key(**base)
    for name, other in [
        ("model", "claude-sonnet-5-5"),
        ("settings", {"anthropic_effort": "medium"}),
        ("prompt_version", "c" * 12),
        ("schema_version", "d" * 12),
        ("document", "roster"),
        ("data", b"%PDF-1.4 two"),
    ]:
        assert cache_key(**{**base, name: other}) != key, name
    assert cache_key(**base) == key


def test_the_cache_is_off_with_no_cache(tmp_path):
    on, off = ResponseCache(tmp_path), ResponseCache(tmp_path, enabled=False)
    on.put("k", {"output": {}})
    assert on.get("k") == {"output": {}}
    assert off.get("k") is None


# --- No key anywhere (design 8) -----------------------------------------------------------


def test_scrub_removes_anything_that_looks_like_a_key():
    assert "sk-ant" not in scrub(f"failed with {FAKE_KEY}!")


def test_a_live_run_with_a_key_leaks_it_nowhere(folders, rendered):
    """The live path, with a fake key. ALLOW_MODEL_REQUESTS is False, so the
    first call fails before anything is sent; the run stops and logs it."""
    folders["env_file"].write_text(f"ANTHROPIC_API_KEY={FAKE_KEY}\n", encoding="utf-8")
    out = Output()
    assert run(ARGV, folders, rendered, out=out) == 1
    assert "Stopped" in out.text
    written = [
        p
        for d in ("runs_dir", "cache_dir", "recordings_dir")
        for p in folders[d].rglob("*")
        if p.is_file()
    ]
    assert written  # the call log was written
    for path in written:
        assert "sk-ant" not in path.read_text(encoding="utf-8", errors="replace"), path
    assert "sk-ant" not in out.text
    (run_dir,) = folders["runs_dir"].iterdir()
    lines = [json.loads(x) for x in (run_dir / "calls.jsonl").read_text().splitlines()]
    assert [line["document"] for line in lines] == [
        "payslip",
        "roster",
    ]  # both calls refused
    assert all("not allowed" in line["error"] for line in lines)


def test_committed_recordings_sit_in_their_model_folder():
    folder = ROOT / "tests" / "extraction" / "recordings"
    models = set(load_prices())
    for path in folder.rglob("*.json") if folder.exists() else ():
        assert path.parent.parent == folder, path  # recordings/<model>/<file>
        assert path.parent.name in models, path
        assert json.loads(path.read_text(encoding="utf-8"))["model"] == path.parent.name


def test_no_committed_log_or_recording_holds_a_key():
    for folder in (
        ROOT / "tests" / "extraction" / "recordings",
        ROOT / "evals" / "runs",
    ):
        for path in folder.rglob("*") if folder.exists() else ():
            if path.is_file():
                assert "sk-ant" not in path.read_text(
                    encoding="utf-8", errors="replace"
                ), path
