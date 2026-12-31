"""Streamlit Community Cloud (decision 54): one process, the backend in it.

The Cloud entrypoint runs the same FastAPI app in-process, through Starlette's
TestClient (the transport the UI tests already use), with the same session and
limit code. The key and the access code come from Streamlit's secrets. No test
calls a model API: live extraction is a stand-in that answers from each
document's truth."""

import logging
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest
from test_ui import CODE, MB, Reader, submitted, texts

from award_agent.app import inprocess, limits
from award_agent.app.notice import DOCUMENTS, HOST, NOTICE
from award_agent.evals import replay

REPO = Path(__file__).resolve().parents[2]
ENTRY = REPO / "src/award_agent/app/streamlit_app.py"
REQUIREMENTS = ENTRY.with_name("requirements.txt")
CANARY_KEY = "sk-ant-canary-6f1d2e0b9a"


@pytest.fixture
def reader(demo):
    truths = {
        demo.document(n, k)[1]: demo.truths(n)[k]
        for n in ("correct", "photo")
        for k in ("payslip", "roster")
    }
    big = {
        k: demo.document("correct", k)[1] + b"\n%" + b"0" * (9 * MB) + b"\n"
        for k in ("payslip", "roster")
    }
    truths.update({big[k]: demo.truths("correct")[k] for k in big})
    r = Reader(truths)
    r.big = big
    r.correct = {k: demo.document("correct", k)[1] for k in ("payslip", "roster")}
    return r


@pytest.fixture
def demo(rate_book):
    from award_agent.app.demo import Demo

    return Demo(rate_book=rate_book)


@pytest.fixture
def standin_models(monkeypatch, reader):
    """Every model the in-process backend makes is the stand-in; the key it
    was given is noted, never used."""
    given = []

    def make(name, key):
        given.append((name, key))
        return reader.model()

    def explanation(name, key):
        given.append((name, key))
        # the template writes the explanation

    monkeypatch.setattr(inprocess, "make_model", make)
    monkeypatch.setattr(inprocess, "make_explanation_model", explanation)
    return given


@pytest.fixture
def fresh_cache():
    st.cache_resource.clear()
    yield
    st.cache_resource.clear()


def backend(secrets, **kwargs):
    return inprocess.build_backend(secrets, **kwargs)


# --- The files Community Cloud reads ------------------------------------------------


def test_the_entrypoint_has_its_requirements_and_fonts_beside_it():
    """Cloud reads the dependency file in the entrypoint's folder before the
    repo root's (where uv.lock is), and serves static/ from beside the
    entrypoint; config.toml must stay at the repo root."""
    assert ENTRY.is_file() and REQUIREMENTS.is_file()
    assert (ENTRY.parent / "static" / "fonts").is_dir()
    assert (REPO / ".streamlit" / "config.toml").is_file()
    assert not (ENTRY.parent / ".streamlit").exists()
    for other in ("uv.lock", "Pipfile", "environment.yml", "pyproject.toml"):
        assert not (ENTRY.parent / other).exists()


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv")
def test_the_requirements_are_the_lock_file_exported():
    out = subprocess.run(
        ["uv", "export", *inprocess.EXPORT_ARGS],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO,
    )
    assert REQUIREMENTS.read_text(encoding="utf-8") == out.stdout


def test_the_requirements_pin_every_package_with_hashes_and_no_dev_tools():
    text = REQUIREMENTS.read_text(encoding="utf-8")
    pins = [line for line in text.splitlines() if "==" in line]
    assert pins and all(not line.startswith(" ") for line in pins)
    assert "--hash=sha256:" in text
    names = {line.split("==")[0] for line in pins}
    assert {"streamlit", "fastapi", "pydantic-ai-slim", "httpx"} <= names
    assert not names & {"pytest", "ruff"}
    assert "-e " not in text  # the project itself comes from the repo (sys.path)


# --- One process: the backend in-process, with the same limits ---------------------


def test_the_cloud_app_uses_the_extraction_model_the_runs_measured():
    assert inprocess.MODEL == replay.EXTRACTION_MODEL == "claude-sonnet-5-5"


def test_the_rates_come_from_the_mapd_api_files():
    assert inprocess.RATES == REPO / "data" / "mapd_api"
    assert inprocess.PENALTIES.parent == inprocess.ADDITIONS.parent == inprocess.RATES
    assert inprocess.app_rate_book() is not None
    from award_agent.app import run

    assert "app_rate_book()" in Path(run.__file__).read_text(encoding="utf-8")


def test_without_secrets_the_demo_runs_and_live_is_refused(standin_models):
    app = backend({})
    assert len(app.client.demo_cases()["cases"]) == 6
    r = app.client.start_live("anything", {"payslip": b"x", "roster": b"y"})
    assert r["error"] == "live_unavailable"
    assert standin_models == []


def test_a_key_without_an_access_code_keeps_live_closed(standin_models, reader):
    app = backend({"ANTHROPIC_API_KEY": CANARY_KEY})
    r = app.client.start_live("", reader.correct)
    assert r["error"] == "access_code" and reader.calls == 0


def test_a_live_check_runs_in_process(standin_models, reader):
    app = backend({"ANTHROPIC_API_KEY": CANARY_KEY, "APP_ACCESS_CODE": CODE})
    r = app.client.start_live(CODE, reader.correct)
    assert r["status"] == "done" and reader.calls == 2
    assert {name for name, _ in standin_models} == {inprocess.MODEL}
    assert all(key.get_secret_value() == CANARY_KEY for _, key in standin_models)
    assert app.ledger.open_reservations() == 0


def test_the_caps_are_one_dollar_a_day_ten_a_month_two_at_once(standin_models, reader):
    assert limits.DAILY_CAP == Decimal("1.00")
    app = backend({"ANTHROPIC_API_KEY": CANARY_KEY, "APP_ACCESS_CODE": CODE})
    assert (app.ledger.daily_cap, app.ledger.monthly_cap) == (
        Decimal("1.00"),
        Decimal("10.00"),
    )
    assert app.slots.limit == 2
    app.ledger.settle(app.ledger.reserve(), Decimal("0.95"))
    r = app.client.start_live(CODE, reader.correct)
    assert r["error"] == "spend_cap" and reader.calls == 0


def test_the_totals_are_kept_in_memory_only(standin_models):
    """No persistent disk: the ledger is SQLite in memory, so a restart
    starts at $0 (the workspace's $10 limit is the backstop)."""
    app = backend({"ANTHROPIC_API_KEY": CANARY_KEY, "APP_ACCESS_CODE": CODE})
    assert app.ledger.path == ":memory:"
    app.ledger.settle(app.ledger.reserve(), Decimal("0.50"))
    assert backend({"ANTHROPIC_API_KEY": CANARY_KEY}).ledger.totals() == (
        Decimal(0),
        Decimal(0),
    )


def test_no_per_visitor_limit_since_the_visitor_ip_isnt_known(standin_models, reader):
    """Community Cloud documents no client-IP header, and Streamlit's own
    ip_address is the connection's peer (the platform's proxy), so the
    per-visitor limit is off: seven checks in a row, all done."""
    assert inprocess.VISITOR_LIMITS is False
    app = backend({"ANTHROPIC_API_KEY": CANARY_KEY, "APP_ACCESS_CODE": CODE})
    for _ in range(7):
        assert app.client.start_live(CODE, reader.correct)["status"] == "done"


def test_one_backend_is_shared_by_every_session(standin_models, fresh_cache):
    first = AppTest.from_file(str(ENTRY), default_timeout=60)
    first.secrets["ANTHROPIC_API_KEY"] = CANARY_KEY
    first.run()
    second = AppTest.from_file(str(ENTRY), default_timeout=60)
    second.secrets["ANTHROPIC_API_KEY"] = CANARY_KEY
    second.run()
    assert not first.exception and not second.exception
    assert first.session_state["backend"] is second.session_state["backend"]


# --- The page, the key and the disk on this setup ---------------------------------


def cloud_page(secrets) -> AppTest:
    at = AppTest.from_file(str(ENTRY), default_timeout=60)
    for k, v in secrets.items():
        at.secrets[k] = v
    return at.run()


def cloud_live_page(code=CODE) -> AppTest:
    at = cloud_page({"ANTHROPIC_API_KEY": CANARY_KEY, "APP_ACCESS_CODE": CODE})
    at.radio(key="mode").set_value("Check my own pay").run()
    at.text_input(key="access_code").set_value(code).run()
    return at


def test_the_cloud_page_opens_on_the_demo(standin_models, fresh_cache):
    at = cloud_page({})
    assert not at.exception
    assert len(at.radio(key="demo_case").options) == 6


def test_a_live_check_on_the_cloud_page_never_shows_or_logs_the_key(
    standin_models, reader, fresh_cache, uploads, caplog
):
    caplog.set_level(logging.DEBUG)
    at = cloud_live_page()
    uploads.append(submitted(reader.correct))
    at.run()
    assert not at.exception and at.subheader and reader.calls == 2
    assert NOTICE in texts(at)
    shown = texts(at) + repr([at.session_state[k] for k in at.session_state])
    assert CANARY_KEY not in shown
    assert CANARY_KEY not in caplog.text
    assert CANARY_KEY not in repr(at.session_state["backend"].__dict__)


def test_a_wrong_code_on_the_cloud_page_is_refused(
    standin_models, reader, fresh_cache, uploads
):
    at = cloud_live_page(code="wrong")
    uploads.append(submitted(reader.correct))
    at.run()
    assert [e.value for e in at.error] == [
        "Live checks need the access code. The demo needs none."
    ]
    assert reader.calls == 0


def test_a_live_upload_on_the_cloud_page_is_never_written_to_disk(
    standin_models, reader, fresh_cache, uploads
):
    """Two 9 MB documents through the upload component and the in-process
    backend: no temporary file, nothing opened for writing."""
    import tempfile

    from diskwatch import WATCH

    at = cloud_live_page()
    uploads.append(submitted(reader.big))

    def no_temp(*args, **kwargs):
        raise AssertionError("a temporary file was made")

    with pytest.MonkeyPatch.context() as mp:
        for name in (
            "TemporaryFile",
            "NamedTemporaryFile",
            "mkstemp",
            "mkdtemp",
            "SpooledTemporaryFile",
        ):
            mp.setattr(tempfile, name, no_temp)
        WATCH.seen.clear()
        WATCH.on = True
        try:
            at.run()
        finally:
            WATCH.on = False
    assert not at.exception and at.subheader and reader.calls == 2
    assert WATCH.seen == []


def test_the_entrypoint_hands_the_secrets_only_to_the_backend():
    """The page code: the secrets go to build_backend and nowhere else."""
    source = ENTRY.read_text(encoding="utf-8")
    assert source.count("st.secrets") == 2  # `k in st.secrets` and `st.secrets[k]`
    for banned in ("ANTHROPIC_API_KEY", "APP_ACCESS_CODE", "os.environ", "print("):
        assert banned not in source
    for shown in ("st.write", "st.markdown", "st.text", "st.code", "st.json"):
        assert shown not in source


def test_the_key_is_read_from_the_secrets_as_a_secret():
    from award_agent.extraction.settings import MissingKeyError, api_key_from

    key = api_key_from({"ANTHROPIC_API_KEY": f"  {CANARY_KEY}\n"})
    assert key.get_secret_value() == CANARY_KEY and CANARY_KEY not in repr(key)
    for bad in ({}, {"ANTHROPIC_API_KEY": "  "}):
        with pytest.raises(MissingKeyError) as e:
            api_key_from(bad)
        assert CANARY_KEY not in str(e.value)


# --- The notice -----------------------------------------------------------------------


def test_the_notice_names_the_host_and_its_country():
    assert HOST in DOCUMENTS
    assert HOST == (
        "The app runs on Streamlit Community Cloud, in the United States, so "
        "your documents pass through servers there."
    )


def test_the_notice_says_the_host_collects_usage_statistics():
    """Community Cloud forces browser.gatherUsageStats on (decision 54)."""
    from award_agent.app.notice import USAGE_STATS

    assert USAGE_STATS == (
        "Streamlit, which hosts the app, also collects its own usage statistics "
        "about visits."
    )
    assert f"{HOST} {USAGE_STATS} To read them," in DOCUMENTS
