"""The FastAPI backend (docs/design/app.md 2.2, 2.4 uploads, 3.1, 3.4), with
stand-in models: no test makes an API call.

Documents are dev cases rendered in memory. The stand-in extraction model
knows a document only by its bytes, and answers from its truth sidecar."""

import asyncio
import io
import json
import logging
import sys
import tempfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import BinaryContent, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from award_agent.agent.explain import Explainer
from award_agent.app import api
from award_agent.app.limits import SYDNEY, Slots, SpendLedger, VisitorLimits
from award_agent.app.session import SessionStore
from award_agent.evals.simulated_user import MainUser
from award_agent.extraction.costs import Price
from award_agent.extraction.models import Read, ReadStatus
from award_agent.extraction.run import KINDS, TRUTH
from award_agent.rendering.choose import RENDER_SEED, choose
from award_agent.rendering.render import render_case
from award_agent.synthetic.load import agent_inputs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extraction"))
from extraction_standins import extraction_from_truth

CANARY = "CANARY-7f3a91c2"
CODE = "code-CANARY-b81d"  # the access code: never logged
PRICES = {
    "standin": Price(
        model="standin",
        input_per_mtok=Decimal(1),
        output_per_mtok=Decimal(5),
        batch_input_per_mtok=Decimal("0.5"),
        batch_output_per_mtok=Decimal("2.5"),
        max_input_tokens=None,
        source="test",
        read_on=date(2026, 12, 26),
    )
}
KEY = "sk-ant-api03-CANARYKEY-0000"
IPS = ("198.51.100.23", "203.0.113.77")
MB = 1024 * 1024


# --- Documents and stand-ins -------------------------------------------------------


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def sydney(*args) -> datetime:
    return datetime(*args, tzinfo=SYDNEY)


def rendered(case, rate_book) -> dict:
    files = render_case(case.case_id, agent_inputs(case), rate_book).files
    out = {}
    for kind in KINDS:
        (name,) = [n for n in files if n.split(".")[0] == kind and n.count(".") == 1]
        out[kind] = (
            name,
            files[name],
            TRUTH[kind].model_validate_json(files[f"{kind}.truth.json"]),
        )
    return out


class Reader:
    """A perfect extraction stand-in that knows documents by their bytes. It
    plants the canary in the payslip's employer code, so the canary is in
    layer 2 for the whole check."""

    def __init__(self, documents: dict[bytes, object], *, canary: bool = True):
        self.documents = documents
        self.canary = canary
        self.calls: list[str] = []  # the media type of each document read

    def read(self, messages) -> ModelResponse:
        content = next(
            c
            for m in messages
            for part in getattr(m, "parts", ())
            if isinstance(part, UserPromptPart)
            for c in part.content
            if isinstance(c, BinaryContent)
        )
        self.calls.append(content.media_type)
        extraction = extraction_from_truth(self.documents[content.data])
        if self.canary and hasattr(extraction, "employer_code"):
            extraction = extraction.model_copy(
                update={"employer_code": Read(status=ReadStatus.READ, text=CANARY)}
            )
        return ModelResponse(parts=[TextPart(extraction.model_dump_json())])

    def model(self) -> FunctionModel:
        def respond(messages, info: AgentInfo) -> ModelResponse:
            return self.read(messages)

        return FunctionModel(respond, model_name="standin")


class GatedReader(Reader):
    """Holds every extraction call until the gate opens: checks at once."""

    gate: asyncio.Event
    waiting = 0

    def model(self) -> FunctionModel:
        async def respond(messages, info: AgentInfo) -> ModelResponse:
            GatedReader.waiting += 1
            await self.gate.wait()
            return self.read(messages)

        return FunctionModel(respond, model_name="standin")


class CountingExplainer(Explainer):
    def __init__(self, calls: list) -> None:
        super().__init__(None)
        self.calls_made = calls

    async def explain(self, result):
        self.calls_made.append(result.outcome)
        return await super().explain(result)


@pytest.fixture(scope="module")
def picks(dev_cases, rate_book, calendar):
    """A PDF case that asks nothing, a PDF case that asks, and a photo case."""
    import asyncio

    from award_agent.agent.flow import run_on_inputs
    from award_agent.extraction.agent import Document, extract_case
    from award_agent.extraction.normalise import normalise

    out = {}
    for case in dev_cases:
        fmt = choose(
            case.case_id, agent_inputs(case).employment_type, RENDER_SEED
        ).format.value
        docs = rendered(case, rate_book)
        truths = {data: truth for _, data, truth in docs.values()}
        reader = Reader(truths, canary=False)
        models = {k: reader.model() for k in KINDS}
        ex = asyncio.run(
            extract_case(
                Document("payslip", docs["payslip"][1], "application/pdf"),
                Document("roster", docs["roster"][1], "application/pdf"),
                models,
            )
        )
        x = normalise(ex.payslip.output, ex.roster.output)

        class Stop(Exception):
            pass

        class Asks:
            def answer(self, qs):
                raise Stop

        try:
            asyncio.run(
                run_on_inputs(
                    x,
                    user=Asks(),
                    rate_book=rate_book,
                    calendar=calendar,
                    explainer=Explainer(None),
                )
            )
            asks = False
        except Stop:
            asks = True
        slot = {
            ("pdf", False): "plain",
            ("pdf", True): "asks",
            ("photo", False): "photo",
        }.get((fmt, asks))
        if slot and slot not in out:
            out[slot] = (case, docs)
        if len(out) == 3:
            return out
    raise AssertionError(
        f"dev set lacks a case for {sorted({'plain', 'asks', 'photo'} - set(out))}"
    )


@pytest.fixture
def make(rate_book, calendar, picks, monkeypatch, tmp_path):
    """A TestClient on an app with stand-ins, and what they saw."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)  # planted: must never surface

    def build(
        extra_documents=None, explainer_error=None, reader_class=None, **app_kwargs
    ):
        truths = {
            data: truth
            for _, docs in picks.values()
            for _, data, truth in docs.values()
        }
        truths.update(extra_documents or {})
        reader = (reader_class or Reader)(truths)
        explained: list = []

        def explainer():
            if explainer_error is not None:

                class Failing(Explainer):
                    async def explain(self, result):
                        raise explainer_error

                return Failing(None)
            return CountingExplainer(explained)

        clock = app_kwargs.pop("clock", None) or Clock(sydney(2027, 2, 3, 10, 0))
        store = app_kwargs.pop("store", None) or SessionStore(clock=clock)
        parts = {
            "ledger": SpendLedger(tmp_path / "spend.sqlite", clock=clock),
            "visitors": VisitorLimits(clock=clock),
            "slots": Slots(),
            "access_code": CODE,
            "prices": PRICES,
            **app_kwargs,
        }
        app = api.create_app(
            extraction_models=lambda: {k: reader.model() for k in KINDS},
            explainer=explainer,
            rate_book=rate_book,
            calendar=calendar,
            store=store,
            **parts,
        )
        client = TestClient(
            app,
            client=(IPS[0], 4242),
            raise_server_exceptions=False,
            headers={"X-Access-Code": CODE},
        )
        client.parts = SimpleNamespace(clock=clock, app=app, **parts)
        return client, reader, explained, store

    return build


def upload(docs, *, payslip=None, roster=None, names=None):
    names = names or {}
    files = {}
    for kind, override in (("payslip", payslip), ("roster", roster)):
        name, data, _ = docs[kind]
        files[kind] = (
            names.get(kind, name),
            override if override is not None else data,
            "application/octet-stream",
        )
    return files


def post_check(client, files, **kw):
    return client.post(
        "/checks", files=files, headers={"X-Forwarded-For": IPS[1]}, **kw
    )


# --- Start, answer, result ----------------------------------------------------------


def test_a_case_with_no_questions_is_done_in_one_request(make, picks):
    client, reader, explained, store = make()
    case, docs = picks["plain"]
    r = post_check(client, upload(docs))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "done"
    assert body["outcome"] == case.answer.expected_verdict.value
    assert (
        body["headline"]
        and body["explanation"]
        and body["result"]["outcome"] == body["outcome"]
    )
    assert isinstance(body["next_steps"], list)
    assert len(reader.calls) == 2 and len(explained) == 1
    assert len(store) == 0  # the result was returned: the session is gone


def test_questions_then_answers_then_the_result(make, picks):
    client, reader, explained, store = make()
    case, docs = picks["asks"]
    r = post_check(client, upload(docs))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "questions" and body["round"] == 1
    check_id = body["check_id"]
    q = body["questions"][0]
    assert {"target", "code", "text", "answer_type", "dont_know"} <= set(q)
    assert q["dont_know"] is True
    for item in q.get("items", []):
        assert set(item) == {"target", "label", "shown"}  # never the parsed value
    assert explained == [] and len(store) == 1
    # The open round can be fetched again (a page reload).
    again = client.get(f"/checks/{check_id}")
    assert again.status_code == 200 and again.json()["questions"] == body["questions"]
    # Answer as the main user would.
    from award_agent.agent.questions import Question

    questions = [Question.model_validate(x) for x in _full_questions(store, check_id)]
    replies = [r.model_dump() for r in MainUser(agent_inputs(case)).answer(questions)]
    r = client.post(
        f"/checks/{check_id}/answers", json={"round": 1, "replies": replies}
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "done"
    assert r.json()["outcome"] == case.answer.expected_verdict.value
    assert len(explained) == 1 and len(reader.calls) == 2
    assert client.get(f"/checks/{check_id}").status_code == 404  # gone with its result
    assert len(store) == 0


def _full_questions(store, check_id):
    session = store.get(check_id)
    return [q.model_dump() for q in session.pending.questions]


def test_a_stale_round_is_409_and_bad_replies_are_422(make, picks):
    client, _, explained, store = make()
    _, docs = picks["asks"]
    body = post_check(client, upload(docs)).json()
    check_id, target = body["check_id"], body["questions"][0]["target"]
    r = client.post(f"/checks/{check_id}/answers", json={"round": 2, "replies": []})
    assert r.status_code == 409 and r.json()["error"] == "stale_round"
    r = client.post(
        f"/checks/{check_id}/answers",
        json={"round": 1, "replies": [{"target": "not.asked", "text": "1"}]},
    )
    assert r.status_code == 422 and r.json()["error"] == "bad_replies"
    r = client.post(
        f"/checks/{check_id}/answers",
        json={"round": 1, "replies": [{"target": target, "text": "1"}] * 2},
    )
    assert r.status_code == 422
    assert explained == [] and store.get(check_id) is not None  # still open


def test_unknown_checks_are_404_and_delete_ends_a_check(make, picks):
    client, _, _, store = make()
    assert client.get("/checks/nope").status_code == 404
    r = client.post("/checks/nope/answers", json={"round": 1, "replies": []})
    assert r.status_code == 404
    _, docs = picks["asks"]
    check_id = post_check(client, upload(docs)).json()["check_id"]
    assert client.delete(f"/checks/{check_id}").status_code == 204
    assert client.get(f"/checks/{check_id}").status_code == 404 and len(store) == 0
    assert client.delete(f"/checks/{check_id}").status_code == 404


def test_validation_errors_dont_echo_what_was_sent(make, picks):
    client, _, _, _ = make()
    _, docs = picks["asks"]
    check_id = post_check(client, upload(docs)).json()["check_id"]
    r = client.post(
        f"/checks/{check_id}/answers", json={"round": CANARY, "replies": CANARY}
    )
    assert r.status_code == 422 and CANARY not in r.text
    r = client.post(
        f"/checks/{check_id}/answers",
        json={"round": 1, "replies": [{"target": "x", "text": CANARY * 100}]},
    )
    assert r.status_code == 422 and CANARY not in r.text


# --- Upload checks, before any call -------------------------------------------------


def tiny_pdf(pages: int) -> bytes:
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    for i in range(pages):
        pdf.drawString(72, 720, f"Page {i + 1}")
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


PNG = b"\x89PNG\r\n\x1a\n"


def png_bytes() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("override", "status", "error"),
    [
        ({"payslip": b"Name,Rate\nAlex,32.13\n"}, 415, "unsupported_type"),
        ({"payslip": b"GIF89a" + b"\0" * 64}, 415, "unsupported_type"),
        ({"roster": b""}, 422, "empty_file"),
        ({"payslip": b"%PDF-1.7\nnot really a pdf"}, 422, "unreadable_file"),
        ({"roster": b"\xff\xd8\xff\xe0" + b"junk" * 50}, 422, "unreadable_file"),
        ({"payslip": PNG + b"junk"}, 422, "unreadable_file"),
        ({"payslip": tiny_pdf(6)}, 422, "too_many_pages"),
        ({"payslip": b"%PDF-" + b"0" * (10 * MB)}, 413, "file_too_large"),
    ],
    ids=[
        "csv",
        "gif",
        "empty",
        "bad-pdf",
        "bad-jpeg",
        "bad-png",
        "six-pages",
        "over-10mb",
    ],
)
def test_bad_uploads_are_refused_before_any_call(make, picks, override, status, error):
    client, reader, explained, store = make()
    _, docs = picks["plain"]
    r = post_check(client, upload(docs, **override))
    assert r.status_code == status, r.text
    assert r.json()["error"] == error
    assert reader.calls == [] and explained == [] and len(store) == 0


def test_the_two_documents_and_nothing_else(make, picks):
    client, reader, _, _ = make()
    _, docs = picks["plain"]
    files = upload(docs)
    for bad in (
        {"payslip": files["payslip"]},
        {**files, "extra": ("x.pdf", tiny_pdf(1), "application/pdf")},
        {"payslip": files["payslip"], "other": files["roster"]},
    ):
        r = post_check(client, bad)
        assert r.status_code == 422 and r.json()["error"] == "wrong_parts", r.text
    r = client.post("/checks", data={"payslip": "text, not a file", "roster": "x"})
    assert r.status_code in (415, 422)
    r = client.post(
        "/checks", content=b"{}", headers={"Content-Type": "application/json"}
    )
    assert r.status_code == 415
    assert reader.calls == []


def test_a_body_over_the_cap_is_refused_unread(make, picks):
    """Two files at the cap plus room for the form: anything larger is
    refused by Content-Length, or while streaming when there is none."""
    client, reader, _, _ = make()
    big = b"%PDF-" + b"0" * (api.MAX_BODY + 10)
    r = client.post(
        "/checks",
        content=big,
        headers={"Content-Type": "multipart/form-data; boundary=x"},
    )
    assert r.status_code == 413 and reader.calls == []

    def chunks():
        for _ in range(30):
            yield b"0" * MB

    r = client.post(
        "/checks",
        content=chunks(),
        headers={"Content-Type": "multipart/form-data; boundary=x"},
    )
    assert r.status_code == 413 and reader.calls == []


def test_the_type_comes_from_the_bytes_not_the_name(make, picks):
    client, reader, _, _ = make()
    _, docs = picks["photo"]
    names = {"payslip": "payslip.pdf", "roster": "roster.png"}  # both wrong
    r = post_check(client, upload(docs, names=names))
    assert r.status_code == 200, r.text
    sent = {docs[k][0].rsplit(".", 1)[1] for k in KINDS}
    expected = {"pdf": "application/pdf", "jpg": "image/jpeg"}
    assert sorted(reader.calls) == sorted(
        expected[docs[k][0].rsplit(".", 1)[1]] for k in KINDS
    )
    assert sent  # the photo case has a JPEG payslip


def test_png_is_accepted(make, picks):
    client, reader, _, _ = make()
    _, docs = picks["plain"]
    png = png_bytes()
    truth = docs["roster"][2]
    client, reader, _, _ = make(extra_documents={png: truth})
    r = post_check(client, upload(docs, roster=png))
    assert r.status_code == 200, r.text
    assert "image/png" in reader.calls


# --- No temporary files -------------------------------------------------------------


from diskwatch import WATCH


@pytest.fixture
def disk_watch(monkeypatch):
    for name in ("TemporaryFile", "NamedTemporaryFile", "mkstemp", "mkdtemp"):
        monkeypatch.setattr(tempfile, name, _refuse)
    WATCH.seen.clear()
    WATCH.on = True
    yield WATCH
    WATCH.on = False


def test_a_large_upload_is_never_written_to_disk(make, picks):
    """Two 9 MB documents, far over Starlette's 1 MB spool: still no
    temporary file, and nothing opened for writing."""
    _, docs = picks["plain"]
    padded = {k: docs[k][1] + b"\n%" + b"0" * (9 * MB) + b"\n" for k in KINDS}
    client, reader, _, _ = make(extra_documents={padded[k]: docs[k][2] for k in KINDS})
    files = upload(docs, payslip=padded["payslip"], roster=padded["roster"])
    with pytest.MonkeyPatch.context() as mp:
        for name in ("TemporaryFile", "NamedTemporaryFile", "mkstemp", "mkdtemp"):
            mp.setattr(tempfile, name, _refuse)
        WATCH.seen.clear()
        WATCH.on = True
        try:
            r = post_check(client, files)
        finally:
            WATCH.on = False
    assert r.status_code == 200, r.text
    assert len(reader.calls) == 2
    assert WATCH.seen == []


def _refuse(*args, **kwargs):
    raise AssertionError("a temporary file was made")


def test_the_watch_catches_starlettes_own_spooling(disk_watch):
    """A control: Starlette's default form parsing of a 2 MB file does make a
    temporary file, and the watch sees it."""
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    async def endpoint(request):
        try:
            await request.form()
        except AssertionError:
            return PlainTextResponse("temp file refused", status_code=500)
        return PlainTextResponse("ok")

    app = Starlette(routes=[Route("/", endpoint, methods=["POST"])])
    r = TestClient(app).post(
        "/", files={"f": ("f.bin", b"0" * (2 * MB), "application/octet-stream")}
    )
    assert r.text == "temp file refused"


# --- Logs: no document text, replies, IP addresses or keys -------------------------


@pytest.fixture
def logs(caplog):
    caplog.set_level(logging.DEBUG)  # every logger, every level
    return caplog


def everything_logged(caplog) -> str:
    """Every captured record, except the test client's own request lines
    (httpx logging the URLs it sends to the test server, on the client side)."""
    parts = []
    for record in caplog.records:
        if record.name.startswith("httpx") and "testserver" in record.getMessage():
            continue
        parts += [
            record.getMessage(),
            str(record.args),
            record.exc_text or "",
            record.name,
        ]
        if record.exc_info:
            import traceback

            parts.append("".join(traceback.format_exception(*record.exc_info)))
        parts += [str(v) for k, v in vars(record).items() if k not in ("msg", "args")]
    return "\n".join(parts)


def test_planted_strings_never_reach_a_log_line_or_header(make, picks, logs, rate_book):
    client, _, _, _ = make()
    _, docs = picks["asks"]
    names = {"payslip": f"{CANARY}-payslip.pdf", "roster": f"{CANARY}-roster.pdf"}
    r = post_check(client, upload(docs, names=names))
    headers = [dict(r.headers)]
    check_id = r.json()["check_id"]
    # A reply with the canary (it doesn't parse, so the round is asked again).
    target = r.json()["questions"][0]["target"]
    others = [q["target"] for q in r.json()["questions"]]
    replies = [
        {"target": t, "text": f"{CANARY} 12:00" if t == target else "I don't know"}
        for t in others
    ]
    r = client.post(
        f"/checks/{check_id}/answers", json={"round": 1, "replies": replies}
    )
    headers.append(dict(r.headers))
    while r.json().get("status") == "questions":
        replies = [
            {"target": q["target"], "text": "I don't know"}
            for q in r.json()["questions"]
        ]
        r = client.post(
            f"/checks/{check_id}/answers",
            json={"round": r.json()["round"], "replies": replies},
        )
        headers.append(dict(r.headers))
    assert r.json()["status"] == "done"
    text = everything_logged(logs)
    for planted in (CANARY, KEY, *IPS, check_id):
        assert planted not in text, planted
        assert all(planted not in json.dumps(h) for h in headers), planted
    # Every request still left its one access line, with no path or values.
    lines = [
        json.loads(r.getMessage())
        for r in logs.records
        if r.name == "award_agent.app.access"
    ]
    assert len(lines) == len(headers)
    assert lines[0]["endpoint"] == "POST /checks" and lines[0]["status"] == 200
    assert lines[-1]["outcome"] == r.json()["outcome"] and lines[-1]["rounds"] >= 1
    assert set(lines[0]) <= set(api.LOG_FIELDS)


def test_an_internal_error_says_nothing_and_logs_only_its_class(make, picks, logs):
    client, _, _, store = make(explainer_error=RuntimeError(f"boom {CANARY} {KEY}"))
    _, docs = picks["plain"]
    r = post_check(client, upload(docs))
    assert r.status_code == 500 and r.json() == {
        "error": "internal_error",
        "message": "Something went wrong. Nothing was kept.",
    }
    text = everything_logged(logs)
    assert CANARY not in text and KEY not in text and CANARY not in r.text
    line = json.loads(
        next(r.getMessage() for r in logs.records if r.name == "award_agent.app.access")
    )
    assert line["status"] == 500 and line["error"] == "RuntimeError"
    assert len(store) == 0


def test_a_refused_upload_logs_nothing_from_it(make, picks, logs):
    client, _, _, _ = make()
    _, docs = picks["plain"]
    r = post_check(
        client,
        upload(
            docs,
            payslip=f"{CANARY} plain text".encode(),
            names={"payslip": f"{CANARY}.pdf"},
        ),
    )
    assert r.status_code == 415
    text = everything_logged(logs)
    assert CANARY not in text and not any(ip in text for ip in IPS)


# --- Serving -------------------------------------------------------------------------


def test_serve_binds_localhost_with_no_access_log(monkeypatch):
    seen = {}

    def fake_run(app, **kwargs):
        seen.update(kwargs)

    monkeypatch.setattr(api.uvicorn, "run", fake_run)
    api.serve(object(), port=8123)
    assert seen["host"] == "127.0.0.1" and seen["port"] == 8123
    assert seen["access_log"] is False  # Uvicorn's would log client IPs


# --- Step 6: the access code -------------------------------------------------------


def test_a_wrong_or_missing_access_code_makes_no_model_call(make, picks, logs):
    client, reader, explained, store = make()
    _, docs = picks["plain"]
    ledger = client.parts.ledger
    wrong = f"{CANARY}-wrong-code"
    for headers in (
        {"X-Access-Code": wrong},
        {"X-Access-Code": ""},
        {"X-Access-Code": CODE + " "},
    ):
        r = client.post("/checks", files=upload(docs), headers=headers)
        assert r.status_code == 401 and r.json()["error"] == "access_code", r.text
    assert reader.calls == [] and explained == [] and len(store) == 0
    assert ledger.totals() == (0, 0) and ledger.open_reservations() == 0
    # Each wrong code counted against the visitor's 3 an hour: the right code is now refused too.
    r = post_check(client, upload(docs))
    assert r.status_code == 429 and reader.calls == []
    text = everything_logged(logs)
    assert wrong not in text and CODE not in text


def test_without_a_code_set_live_mode_is_closed(make, picks):
    client, reader, _, _ = make(access_code=None)
    _, docs = picks["plain"]
    r = post_check(client, upload(docs))
    assert r.status_code == 401 and reader.calls == []


def test_without_a_ledger_live_checks_are_refused(make, picks):
    """Live mode needs the spend ledger; without one (a demo-only server)
    POST /checks is refused before any call."""
    client, reader, _, _ = make(ledger=None)
    _, docs = picks["plain"]
    r = post_check(client, upload(docs))
    assert r.status_code == 503 and r.json()["error"] == "live_unavailable"
    assert reader.calls == []


def test_demo_and_live_responses_have_the_same_shape(make, picks, rate_book):
    """Step 7: the front end treats them alike. Live responses carry the
    same keys, with sample, explanation_note and suggested set to None."""
    from award_agent.app.demo import Demo

    client, _, _, _ = make(demo=Demo(rate_book=rate_book))
    _, plain = picks["plain"]
    _, asks = picks["asks"]
    live_done = post_check(client, upload(plain)).json()
    live_questions = post_check(client, upload(asks)).json()
    demo_done = client.post("/demo/cases/correct/checks").json()
    demo_questions = client.post("/demo/cases/needs_confirmation/checks").json()
    assert set(live_done) == set(demo_done)
    assert set(live_questions) == set(demo_questions)
    assert set(live_questions["questions"][0]) == set(demo_questions["questions"][0])
    assert live_done["sample"] is None and live_done["explanation_note"] is None
    assert live_questions["sample"] is None
    assert all(q["suggested"] is None for q in live_questions["questions"])
    assert set(live_done["result"]) == set(demo_done["result"])


# --- Step 6: per-visitor limits -------------------------------------------------------


def test_the_fourth_check_in_an_hour_is_refused_before_any_call(make, picks):
    client, reader, _, _ = make()
    clock = client.parts.clock
    _, docs = picks["plain"]
    for minute in (0, 20, 40):
        clock.now = sydney(2027, 2, 3, 10, minute)
        assert post_check(client, upload(docs)).status_code == 200
    assert len(reader.calls) == 6
    clock.now = sydney(2027, 2, 3, 10, 59)
    r = post_check(client, upload(docs))
    assert r.status_code == 429 and r.json() == {
        "error": "rate_limited",
        "message": "That's 3 checks in the last hour, the most for one visitor. "
        "Try again later, or try the demo.",
    }
    assert len(reader.calls) == 6
    clock.now = sydney(2027, 2, 3, 11, 0, 1)
    assert post_check(client, upload(docs)).status_code == 200


def test_the_seventh_check_in_a_day_is_refused_until_sydney_midnight(make, picks):
    client, reader, _, _ = make()
    clock = client.parts.clock
    _, docs = picks["plain"]
    for hour in (8, 8, 8, 13, 13, 13):
        clock.now = sydney(2027, 2, 3, hour, 0)
        assert post_check(client, upload(docs)).status_code == 200
    clock.now = sydney(2027, 2, 3, 23, 59)
    r = post_check(client, upload(docs))
    assert r.status_code == 429 and "6 checks today" in r.json()["message"]
    assert len(reader.calls) == 12  # the seventh made none
    clock.now = sydney(2027, 2, 4, 0, 0)
    assert post_check(client, upload(docs)).status_code == 200


def test_bad_uploads_dont_count_against_the_visitor(make, picks):
    client, reader, _, _ = make()
    _, docs = picks["plain"]
    for _ in range(4):
        assert (
            post_check(client, upload(docs, payslip=b"not a document")).status_code
            == 415
        )
    assert reader.calls == []
    assert post_check(client, upload(docs)).status_code == 200


def test_a_visitor_cant_escape_the_limit_with_a_forged_header(make, picks):
    """Not behind the platform: Fly-Client-IP and X-Forwarded-For are the
    visitor's own words, and ignored."""
    client, _, _, _ = make()
    _, docs = picks["plain"]
    for n in range(3):
        headers = {"Fly-Client-IP": f"192.0.2.{n}", "X-Forwarded-For": f"192.0.2.{n}"}
        assert (
            client.post("/checks", files=upload(docs), headers=headers).status_code
            == 200
        )
    r = client.post(
        "/checks", files=upload(docs), headers={"Fly-Client-IP": "192.0.2.99"}
    )
    assert r.status_code == 429


def test_behind_the_platform_its_header_names_the_visitor(make, picks):
    client, reader, _, _ = make(trusted_ip_header="Fly-Client-IP")
    _, docs = picks["plain"]
    for _ in range(3):
        r = client.post(
            "/checks", files=upload(docs), headers={"Fly-Client-IP": IPS[0]}
        )
        assert r.status_code == 200
    r = client.post("/checks", files=upload(docs), headers={"Fly-Client-IP": IPS[0]})
    assert r.status_code == 429
    r = client.post("/checks", files=upload(docs), headers={"Fly-Client-IP": IPS[1]})
    assert r.status_code == 200  # another visitor
    calls = len(reader.calls)
    r = client.post("/checks", files=upload(docs))  # the platform's header is missing
    assert r.status_code == 400 and r.json()["error"] == "no_client_ip"
    assert len(reader.calls) == calls


# --- Step 6: the spend cap ---------------------------------------------------------------


def test_the_day_cap_refuses_a_check_before_any_call(make, picks):
    client, reader, _, _ = make()
    ledger, clock = client.parts.ledger, client.parts.clock
    ledger.settle(ledger.reserve(), Decimal("1.95"))
    _, docs = picks["plain"]
    r = post_check(client, upload(docs))
    assert r.status_code == 503 and r.json() == {
        "error": "spend_cap",
        "message": "Live checks are paused until midnight, Melbourne time. Try the demo.",
    }
    assert reader.calls == [] and ledger.open_reservations() == 0
    clock.now = sydney(2027, 2, 4, 0, 0)
    assert post_check(client, upload(docs)).status_code == 200


def test_the_month_cap_refuses_until_the_first(make, picks):
    client, reader, _, _ = make()
    ledger, clock = client.parts.ledger, client.parts.clock
    for day in range(1, 6):
        clock.now = sydney(2027, 2, day, 9, 0)
        ledger.settle(ledger.reserve(), Decimal("2.00"))
    clock.now = sydney(2027, 2, 28, 23, 59)
    _, docs = picks["plain"]
    r = post_check(client, upload(docs))
    assert r.status_code == 503 and r.json()["message"] == (
        "Live checks are paused until the 1st of next month, Melbourne time. Try the demo."
    )
    assert reader.calls == []
    clock.now = sydney(2027, 3, 1, 0, 0)
    assert post_check(client, upload(docs)).status_code == 200


def logged_tokens(logs) -> list[dict]:
    return [
        json.loads(r.getMessage())
        for r in logs.records
        if r.name == "award_agent.app.access"
    ]


def test_a_check_settles_its_reservation_to_the_real_cost(make, picks, logs):
    client, _, _, _ = make()
    ledger = client.parts.ledger
    _, docs = picks["plain"]
    assert post_check(client, upload(docs)).status_code == 200
    (line,) = logged_tokens(logs)
    # The stand-in's price: $1 in and $5 out per million; the template explainer is free.
    expected = (
        Decimal(line["input_tokens"]) * 1 + Decimal(line["output_tokens"]) * 5
    ) / 10**6
    assert line["input_tokens"] > 0 and ledger.open_reservations() == 0
    assert ledger.totals() == (expected, expected) and expected != Decimal("0.10")


def test_an_open_check_holds_its_reservation_until_it_ends(make, picks, logs):
    from award_agent.agent.questions import Question

    client, _, _, store = make()
    ledger, clock = client.parts.ledger, client.parts.clock
    case, docs = picks["asks"]
    # Answered to the end.
    body = post_check(client, upload(docs)).json()
    assert ledger.open_reservations() == 1 and ledger.totals()[0] == Decimal("0.10")
    questions = [
        Question.model_validate(q) for q in _full_questions(store, body["check_id"])
    ]
    replies = [r.model_dump() for r in MainUser(agent_inputs(case)).answer(questions)]
    r = client.post(
        f"/checks/{body['check_id']}/answers", json={"round": 1, "replies": replies}
    )
    assert r.json()["status"] == "done" and ledger.open_reservations() == 0
    first = ledger.totals()[0]
    assert 0 < first < Decimal("0.10")
    # Deleted, then expired: each settles to what its extraction cost.
    check_id = post_check(client, upload(docs)).json()["check_id"]
    assert client.delete(f"/checks/{check_id}").status_code == 204
    assert ledger.open_reservations() == 0 and ledger.totals()[0] < 2 * first + Decimal(
        "0.01"
    )
    post_check(client, upload(docs))
    assert ledger.open_reservations() == 1
    clock.now += timedelta(minutes=16)
    assert len(store) == 0 and ledger.open_reservations() == 0


def test_a_failed_check_keeps_its_whole_reservation(make, picks):
    client, _, _, _ = make(explainer_error=RuntimeError("boom"))
    ledger = client.parts.ledger
    _, docs = picks["plain"]
    assert post_check(client, upload(docs)).status_code == 500
    assert ledger.open_reservations() == 0 and ledger.totals()[0] == Decimal("0.10")


def test_an_unpriced_model_keeps_its_whole_reservation(make, picks):
    client, _, _, _ = make(prices={})
    ledger = client.parts.ledger
    _, docs = picks["plain"]
    assert post_check(client, upload(docs)).status_code == 200
    assert ledger.totals()[0] == Decimal("0.10")


def test_the_cap_survives_a_restart(make, picks, tmp_path):
    client, _, _, _ = make()
    ledger, clock = client.parts.ledger, client.parts.clock
    ledger.settle(ledger.reserve(), Decimal("1.95"))
    ledger.close()
    again, _, _, _ = make(
        ledger=SpendLedger(tmp_path / "spend.sqlite", clock=clock), clock=clock
    )
    _, docs = picks["plain"]
    assert post_check(again, upload(docs)).status_code == 503


# --- Step 6: checks at once ---------------------------------------------------------------


def test_two_checks_at_once_and_a_third_refused(make, picks):
    import httpx

    client, reader, _, _ = make(reader_class=GatedReader)
    app = client.parts.app
    _, docs = picks["plain"]
    files = upload(docs)

    async def scenario():
        reader.gate = asyncio.Event()
        GatedReader.waiting = 0
        transport = httpx.ASGITransport(app=app, client=(IPS[0], 4242))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test", headers={"X-Access-Code": CODE}
        ) as http:
            first = asyncio.create_task(http.post("/checks", files=files))
            second = asyncio.create_task(http.post("/checks", files=files))
            while GatedReader.waiting < 2:
                await asyncio.sleep(0.01)
            third = await http.post("/checks", files=files)
            assert client.parts.slots.in_use == 2
            reader.gate.set()
            return await first, await second, third

    first, second, third = asyncio.run(scenario())
    assert first.status_code == 200 and second.status_code == 200
    assert third.status_code == 503 and third.json()["error"] == "busy"
    assert len(reader.calls) == 4  # the third made none
    assert client.parts.slots.in_use == 0
    assert client.parts.ledger.open_reservations() == 0


def test_an_answer_waits_for_a_free_place_and_keeps_its_check(make, picks):
    from award_agent.agent.questions import Question

    client, _, _, store = make()
    slots = client.parts.slots
    case, docs = picks["asks"]
    body = post_check(client, upload(docs)).json()
    questions = [
        Question.model_validate(q) for q in _full_questions(store, body["check_id"])
    ]
    replies = [r.model_dump() for r in MainUser(agent_inputs(case)).answer(questions)]
    assert slots.take() and slots.take()
    url = f"/checks/{body['check_id']}/answers"
    r = client.post(url, json={"round": 1, "replies": replies})
    assert r.status_code == 503 and r.json()["error"] == "busy"
    assert store.get(body["check_id"]) is not None  # the round is still open
    slots.release()
    r = client.post(url, json={"round": 1, "replies": replies})
    assert r.status_code == 200 and r.json()["status"] == "done"


# --- Step 6: no raw IP in the database or the logs -----------------------------------------


def test_no_raw_ip_or_access_code_in_the_database_memory_or_logs(
    make, picks, logs, tmp_path
):
    client, _, _, _ = make(trusted_ip_header="Fly-Client-IP")
    _, docs = picks["plain"]
    for ip in IPS:
        headers = {"Fly-Client-IP": ip, "X-Forwarded-For": ip}
        assert (
            client.post("/checks", files=upload(docs), headers=headers).status_code
            == 200
        )
    wrong = {"Fly-Client-IP": IPS[0], "X-Access-Code": f"{CANARY}-wrong"}
    assert client.post("/checks", files=upload(docs), headers=wrong).status_code == 401
    client.parts.ledger.close()
    stored = b"".join(
        p.read_bytes() for p in tmp_path.iterdir() if p.name.startswith("spend")
    )
    text = everything_logged(logs)
    memory = repr(vars(client.parts.visitors))
    for planted in IPS:
        assert planted.encode() not in stored, planted
        assert planted not in memory, planted
    for planted in (*IPS, CODE, f"{CANARY}-wrong"):
        assert planted not in text, planted
