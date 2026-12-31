"""Demo mode (docs/design/app.md 2.3; step 7): five dev cases, one per
outcome, run from the committed recordings. No network (sockets blocked), no
key, no access code; nothing counted against the spend cap or the visitor
limits; the same response shape as live mode; every result marked as
synthetic sample data."""

import socket
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from award_agent.agent.explain import Explainer
from award_agent.app import api
from award_agent.app.demo import DEMO_CASES, SAMPLE_NOTICE, TEMPLATE_NOTE, Demo
from award_agent.app.limits import SYDNEY, Slots, SpendLedger, VisitorLimits
from award_agent.app.session import SessionStore
from award_agent.evals.simulated_user import DONT_KNOW

CODE = "demo-test-code"
IP = "198.51.100.23"


class NoNetwork(AssertionError):
    pass


@pytest.fixture
def no_network(monkeypatch):
    """Any socket connection or name lookup fails the test."""

    def refuse(*args, **kwargs):
        raise NoNetwork("the demo tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture(scope="module")
def demo(rate_book):
    return Demo(rate_book=rate_book)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2027, 2, 3, 10, 0, tzinfo=SYDNEY)

    def __call__(self):
        return self.now


@pytest.fixture
def app_parts(demo, rate_book, calendar, tmp_path, no_network):
    def live_models():
        raise AssertionError("demo mode must not touch the live models")

    clock = Clock()
    parts = {
        "ledger": SpendLedger(tmp_path / "spend.sqlite", clock=clock),
        "visitors": VisitorLimits(clock=clock),
        "slots": Slots(),
        "store": SessionStore(clock=clock),
    }
    app = api.create_app(
        extraction_models=live_models,
        explainer=lambda: Explainer(None),
        rate_book=rate_book,
        calendar=calendar,
        access_code=CODE,
        demo=demo,
        **parts,
    )
    client = TestClient(app, client=(IP, 4242), raise_server_exceptions=False)
    return client, parts


def run_through(client, name, answer=None):
    """Starts a demo check and answers every round with the suggested answer
    (or `answer`); returns every response body."""
    bodies = [client.post(f"/demo/cases/{name}/checks").json()]
    while bodies[-1]["status"] == "questions":
        body = bodies[-1]
        replies = [
            {
                "target": q["target"],
                "text": answer if answer is not None else q["suggested"],
            }
            for q in body["questions"]
        ]
        r = client.post(
            f"/checks/{body['check_id']}/answers",
            json={"round": body["round"], "replies": replies},
        )
        assert r.status_code == 200, r.text
        bodies.append(r.json())
    return bodies


# --- The five cases ----------------------------------------------------------------


def test_six_cases_one_per_outcome_and_a_photo():
    assert [(c.name, c.case_id) for c in DEMO_CASES] == [
        ("correct", "DEV-0002"),
        ("underpaid", "DEV-0016"),
        ("wrong_rate", "DEV-0050"),
        ("needs_confirmation", "DEV-0055"),
        ("cant_check", "DEV-0072"),
        ("photo", "DEV-0001"),
    ]


def test_the_listing_names_each_case_and_its_documents(app_parts):
    client, _ = app_parts
    r = client.get("/demo/cases")
    assert r.status_code == 200
    body = r.json()
    assert body["notice"] == SAMPLE_NOTICE
    assert [c["name"] for c in body["cases"]] == [c.name for c in DEMO_CASES]
    for case in body["cases"]:
        assert case["title"] and "DEV-" not in case["title"]
        assert set(case["documents"]) == {"payslip", "roster"}
    formats = {c["name"]: c["format"] for c in body["cases"]}
    assert formats == {
        "correct": "pdf",
        "underpaid": "pdf",
        "wrong_rate": "pdf",
        "needs_confirmation": "pdf",
        "cant_check": "pdf",
        "photo": "photo",
    }


@pytest.mark.parametrize(
    ("name", "first", "outcome"),
    [
        ("correct", "done", "correct"),
        ("underpaid", "done", "underpaid"),
        ("wrong_rate", "done", "underpaid"),
        ("needs_confirmation", "questions", "correct"),
        ("cant_check", "done", "cant_check"),
        ("photo", "done", "underpaid"),
    ],
)
def test_each_case_gives_its_outcome_from_the_recordings(
    app_parts, name, first, outcome
):
    client, _ = app_parts
    bodies = run_through(client, name)
    assert bodies[0]["status"] == first
    done = bodies[-1]
    assert done["status"] == "done" and done["outcome"] == outcome
    # The recorded explanation, not the template.
    assert done["explanation_source"] == "llm" and done["explanation_note"] is None
    assert done["headline"] in done["explanation"]


def test_the_wrong_rate_case_is_public_holiday_hours_paid_as_ordinary(app_parts):
    client, _ = app_parts
    done = run_through(client, "wrong_rate")[-1]
    assert "public holiday" in done["explanation"].lower()
    assert "as ordinary hours" in done["explanation"]


def test_the_question_case_asks_one_question_with_its_suggested_answer(app_parts):
    client, _ = app_parts
    body = client.post("/demo/cases/needs_confirmation/checks").json()
    assert body["status"] == "questions" and body["round"] == 1
    (q,) = body["questions"]
    assert (
        q["target"] == "gross"
        and q["suggested"] == "$712.71"
        and q["dont_know"] is True
    )


def test_i_dont_know_uses_its_own_recording(app_parts):
    client, _ = app_parts
    done = run_through(client, "needs_confirmation", answer=DONT_KNOW)[-1]
    assert done["outcome"] == "needs_confirmation"
    assert done["explanation_source"] == "llm" and done["explanation_note"] is None


def test_any_other_answer_gets_the_labelled_template(app_parts):
    client, _ = app_parts
    done = run_through(client, "needs_confirmation", answer="$700.00")[-1]
    assert done["status"] == "done"
    assert done["explanation_source"] == "template"
    assert done["explanation_note"] == TEMPLATE_NOTE
    assert TEMPLATE_NOTE == "demo: template explanation, because no live call was made"


def test_unknown_cases_are_404(app_parts):
    client, _ = app_parts
    assert client.post("/demo/cases/nope/checks").status_code == 404
    assert client.get("/demo/cases/nope/payslip").status_code == 404
    assert client.get("/demo/cases/correct/contract").status_code == 404


# --- The documents -------------------------------------------------------------------


def test_each_documents_bytes_are_served_as_rendered(app_parts, demo):
    client, _ = app_parts
    for case in DEMO_CASES:
        for kind in ("payslip", "roster"):
            r = client.get(f"/demo/cases/{case.name}/{kind}")
            assert r.status_code == 200
            if case.name == "photo":
                assert r.headers["content-type"] == "image/jpeg"
                assert r.content.startswith(b"\xff\xd8\xff")
            else:
                assert r.headers["content-type"] == "application/pdf"
                assert r.content.startswith(b"%PDF-")
            assert r.content == demo.document(case.name, kind)[1]


# --- No network, no code, nothing counted --------------------------------------------


def test_the_whole_demo_runs_with_sockets_blocked(app_parts):
    """The no_network fixture is on: any connection or lookup would fail."""
    client, _ = app_parts
    for case in DEMO_CASES:
        client.get(f"/demo/cases/{case.name}/payslip")
        assert run_through(client, case.name)[-1]["status"] == "done"
    with pytest.raises(NoNetwork):
        socket.create_connection(("api.anthropic.com", 443))  # the block is real


def test_no_access_code_and_nothing_counted(app_parts):
    client, parts = app_parts
    ledger, slots = parts["ledger"], parts["slots"]
    assert slots.take() and slots.take()  # live mode is full
    for _ in range(4):  # 20 checks: past every visitor limit if they counted
        for case in DEMO_CASES:
            assert run_through(client, case.name)[-1]["status"] == "done"
    assert ledger.totals() == (0, 0) and ledger.open_reservations() == 0
    assert slots.in_use == 2
    # Live mode still counts this visitor normally: none of the demo checks did.
    slots.release()
    r = client.post("/checks", files={}, headers={"X-Access-Code": "wrong"})
    assert r.status_code == 401


def test_every_demo_response_is_marked_as_synthetic_sample_data(app_parts):
    client, _ = app_parts
    assert "synthetic" in SAMPLE_NOTICE and "not a real person's pay" in SAMPLE_NOTICE
    for case in DEMO_CASES:
        for body in run_through(client, case.name):
            assert body["sample"] == {
                "case": case.name,
                "title": next(c.title for c in DEMO_CASES if c is case),
                "notice": SAMPLE_NOTICE,
            }


def test_demo_lines_in_the_access_log_say_demo(app_parts, caplog):
    import json
    import logging

    caplog.set_level(logging.INFO, logger="award_agent.app.access")
    client, _ = app_parts
    run_through(client, "correct")
    (line,) = [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "award_agent.app.access"
    ]
    assert (
        line["mode"] == "demo" and line["endpoint"] == "POST /demo/cases/{name}/checks"
    )


def test_without_a_demo_the_demo_routes_are_404(rate_book, calendar, tmp_path):
    app = api.create_app(
        extraction_models=dict,
        explainer=lambda: Explainer(None),
        rate_book=rate_book,
        calendar=calendar,
    )
    client = TestClient(app)
    assert client.get("/demo/cases").status_code == 404
    assert client.post("/demo/cases/correct/checks").status_code == 404


# --- The photo case ------------------------------------------------------------------


def test_the_photo_case_is_phone_photos_of_both_documents(demo):
    for kind in ("payslip", "roster"):
        media_type, data = demo.document("photo", kind)
        assert media_type == "image/jpeg" and data.startswith(b"\xff\xd8\xff")


def test_the_photo_recording_reads_the_photo_rendered_in_memory(demo, no_network):
    """The recorded extraction agrees, field by field, with the truth of the
    photo rendered here: every field read correctly, or rightly left out."""
    import asyncio

    from award_agent.extraction.score import FieldOutcome, score_layer1

    truths = demo.truths("photo")
    ex = asyncio.run(demo.extraction("photo"))
    outcomes = score_layer1(
        truths["payslip"], truths["roster"], ex.payslip.output, ex.roster.output
    )
    assert len(outcomes) > 50
    assert set(outcomes.values()) <= {
        FieldOutcome.CORRECT,
        FieldOutcome.RIGHT_ABSTENTION,
    }


def test_the_in_memory_photo_is_the_one_that_was_read(demo):
    """The rendered dev documents are git-ignored, so this runs where they
    exist: the in-memory render is byte for byte the file that was sent."""
    from pathlib import Path

    folder = (
        Path(__file__).resolve().parents[2] / "data/synthetic/dev/rendered/DEV-0001"
    )
    if not folder.exists():
        pytest.skip("rendered dev documents not on this machine")
    for kind in ("payslip", "roster"):
        assert demo.document("photo", kind)[1] == (folder / f"{kind}.jpg").read_bytes()
