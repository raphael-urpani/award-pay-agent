"""The FastAPI backend (docs/design/app.md 2.1, 2.2, 2.4, 3.1, 3.4; decision 49).

    POST   /checks                    the payslip and roster (multipart): starts a check
    POST   /checks/{check_id}/answers {"round": n, "replies": [{"target", "text"}]}
    GET    /checks/{check_id}         the open round again (a page reload)
    DELETE /checks/{check_id}         ends a check early
    GET    /demo/cases                the five demo cases (step 7)
    GET    /demo/cases/{name}/{kind}  a demo case's payslip or roster, rendered in memory
    POST   /demo/cases/{name}/checks  starts a demo check (answers as above)

A check's reply is {"status": "questions", "check_id", "round", "questions"}
or {"status": "done", "outcome", "headline", "explanation", "result",
"next_steps", "rounds", "sample", "explanation_note"}. Live and demo replies have
the same keys: in live mode "sample", "explanation_note" and each question's
"suggested" are None; in demo mode "sample" is the case and its notice (synthetic
sample data, not a real person's pay). The result is given once: the session is dropped as
it is returned (design 3.2), so a GET afterwards is a 404.

Uploads (design 2.4 and 3.1), all checked before any model call:
- exactly two files, "payslip" and "roster", and no other parts;
- each a PDF, JPEG or PNG by its bytes (the name and declared type are
  ignored), at most 10 MB, and a PDF at most 5 pages; a file that doesn't open
  as what its bytes say is refused;
- the body is read into memory up to MAX_BODY and refused beyond it, by its
  Content-Length or while streaming. It's parsed in memory: Starlette's own
  form parser spools any file over 1 MB to a temporary file, so the backend
  parses the buffered body with a subclass whose spool limit is above the
  cap. No upload is ever written to disk (tested with an audit hook).

Logs (design 3.4): one JSON line per request on "award_agent.app.access",
with only LOG_FIELDS: request ID, mode, endpoint (the route, never the path
with its check ID), status, outcome, rounds, token counts, latency and an
error's class. Never document bytes or text, file names, extracted values,
replies, the explanation, the result, client addresses (or their hash), the
access code or a key. Any
unexpected error returns a fixed 500 and is logged by its class alone.
serve() runs Uvicorn on 127.0.0.1 with its access log off (it logs client
addresses).

Live mode (step 6, app/limits.py), all before any model call and in this
order: the visitor (a salted hash of the client IP, from the platform's header
only when behind it) within 3 an hour and 6 a day (429); the access code from
X-Access-Code, compared in constant time, a wrong one counting against the
visitor (401); the uploads; a free place, at most 2 at once (503 "busy"); and
the spend reservation within $2 a day and $10 a month (503). The reservation
is settled to the real cost when the check ends: with its result, deleted,
expired, or failed (then the whole reservation is kept). Without a ledger,
POST /checks is refused (503). Demo checks (app/demo.py) check none of these:
no code, no spend, nothing counted against a visitor or a place.

The models come from the caller (extraction_models, explainer), so tests use
stand-ins. On Streamlit Community Cloud (decision 54, app/inprocess.py) this app
runs in the page's own process, with visitor_limits=False.
"""

import io
import json
import logging
import re
import time
import uuid
import weakref
from collections.abc import Callable, Mapping

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from pydantic_ai.models import Model
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from award_agent.agent.explain import Explainer
from award_agent.agent.flow import AgentRun, Reply
from award_agent.agent.questions import Question
from award_agent.app.demo import SAMPLE_NOTICE, TEMPLATE_NOTE, Demo
from award_agent.app.limits import (
    CapReached,
    RateLimited,
    Reservation,
    Slots,
    SpendLedger,
    VisitorLimits,
    check_cost,
    client_ip,
    code_matches,
    document_usage,
)
from award_agent.app.session import (
    BadReplies,
    CheckSession,
    Done,
    Questions,
    SessionClosed,
    SessionStore,
    StaleRound,
)
from award_agent.extraction.agent import Document, extract_case
from award_agent.extraction.costs import Price, Usage, load_prices
from award_agent.extraction.normalise import normalise
from award_agent.rules.holidays import HolidayCalendar
from award_agent.rules.rates import RateBook

MB = 1024 * 1024
MAX_FILE = 10 * MB
MAX_PDF_PAGES = 5
MAX_BODY = 2 * MAX_FILE + 256 * 1024  # two files at the cap, and the form around them
KINDS = ("payslip", "roster")
LOG = logging.getLogger("award_agent.app.access")
LOG_FIELDS = (
    "request_id",
    "mode",
    "endpoint",
    "status",
    "outcome",
    "rounds",
    "input_tokens",
    "output_tokens",
    "latency_s",
    "error",
)
INTERNAL = {
    "error": "internal_error",
    "message": "Something went wrong. Nothing was kept.",
}
ROUTES = (
    (re.compile(r"^/checks$"), "/checks"),
    (re.compile(r"^/checks/[^/]+$"), "/checks/{check_id}"),
    (re.compile(r"^/checks/[^/]+/answers$"), "/checks/{check_id}/answers"),
    (re.compile(r"^/demo/cases$"), "/demo/cases"),
    (re.compile(r"^/demo/cases/[^/]+/checks$"), "/demo/cases/{name}/checks"),
    (re.compile(r"^/demo/cases/[^/]+/[^/]+$"), "/demo/cases/{name}/{kind}"),
)


class Refused(Exception):
    """A request refused with a fixed message (no part of what was sent)."""

    def __init__(self, status: int, error: str, message: str) -> None:
        super().__init__(error)
        self.status, self.error, self.message = status, error, message

    def response(self) -> JSONResponse:
        return JSONResponse({"error": self.error, "message": self.message}, self.status)


# --- Uploads --------------------------------------------------------------------------


class InMemoryMultiPartParser(MultiPartParser):
    """Starlette's parser, with its spool limit above the body cap: every
    file stays in memory."""

    spool_max_size = MAX_BODY + 1


def sniff(data: bytes) -> str | None:
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None


def check_document(kind: str, data: bytes) -> Document:
    if not data:
        raise Refused(422, "empty_file", f"The {kind} file is empty.")
    if len(data) > MAX_FILE:
        raise Refused(413, "file_too_large", f"The {kind} is over 10 MB.")
    media = sniff(data)
    if media is None:
        raise Refused(
            415, "unsupported_type", f"The {kind} must be a PDF, JPEG or PNG."
        )
    if media == "application/pdf":
        import pypdfium2 as pdfium

        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError:
            raise Refused(
                422, "unreadable_file", f"The {kind} PDF can't be opened."
            ) from None
        try:
            pages = len(pdf)
        finally:
            pdf.close()
        if pages > MAX_PDF_PAGES:
            raise Refused(422, "too_many_pages", f"The {kind} PDF is over 5 pages.")
    else:
        from PIL import Image

        try:
            with Image.open(io.BytesIO(data)) as image:
                image.verify()
        except (OSError, SyntaxError, ValueError):  # Pillow's errors for a bad image
            raise Refused(
                422, "unreadable_file", f"The {kind} image can't be opened."
            ) from None
    return Document(kind, data, media)


async def read_body(request: Request) -> bytes:
    too_large = Refused(413, "body_too_large", "The upload is over the size limit.")
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_BODY:
        raise too_large
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            raise too_large
    return bytes(body)


async def read_uploads(request: Request) -> dict[str, Document]:
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise Refused(
            415, "unsupported_type", "Send the payslip and roster as a form upload."
        )
    body = await read_body(request)

    async def stream():
        yield body

    wrong = Refused(422, "wrong_parts", "Send exactly two files: payslip and roster.")
    parser = InMemoryMultiPartParser(
        request.headers, stream(), max_files=2, max_fields=0, max_part_size=1024
    )
    try:
        form = await parser.parse()
    except MultiPartException:
        raise wrong from None
    try:
        names = [name for name, _ in form.multi_items()]
        if sorted(names) != sorted(KINDS):
            raise wrong
        documents = {}
        for kind in KINDS:
            upload = form[kind]
            if not isinstance(upload, UploadFile):
                raise wrong
            documents[kind] = check_document(kind, await upload.read())
        return documents
    finally:
        await form.close()


# --- Replies ----------------------------------------------------------------------


class ReplyIn(BaseModel):
    target: str = Field(max_length=200)
    text: str = Field(max_length=1000)


class AnswersIn(BaseModel):
    round: int
    replies: list[ReplyIn] = Field(max_length=50)


def question_view(q: Question, suggested: Mapping[str, str] | None = None) -> dict:
    return {
        "target": q.target,
        "code": q.code,
        "text": q.text,
        "answer_type": q.answer_type.value,
        "state": q.state.value if q.state else None,
        "items": [
            {"target": i.target, "label": i.label, "shown": i.shown} for i in q.items
        ],
        "dont_know": True,  # "I don't know" is offered on every question (design 2.2)
        "suggested": (suggested or {}).get(q.target),  # demo only: offered first
    }


def questions_view(
    check_id: str, step: Questions, sample: dict | None = None, suggested=None
) -> dict:
    """sample is None in live mode, and the demo case's notice in demo mode:
    the two have the same shape (step 7)."""
    return {
        "status": "questions",
        "check_id": check_id,
        "round": step.round,
        "questions": [question_view(q, suggested) for q in step.questions],
        "sample": sample,
    }


def done_view(run: AgentRun, sample: dict | None = None) -> dict:
    demo_template = sample is not None and run.explanation.source != "llm"
    return {
        "status": "done",
        "outcome": run.outcome.value,
        "headline": run.result.headline,
        "explanation": run.explanation.text,
        "explanation_source": run.explanation.source,
        "result": run.result.model_dump(mode="json"),
        "next_steps": list(run.result.next_steps),
        "rounds": len(run.rounds),
        "sample": sample,
        "explanation_note": TEMPLATE_NOTE if demo_template else None,
    }


def _note_run(request: Request, run: AgentRun, extraction_tokens=(0, 0)) -> None:
    request.state.log.update(
        outcome=run.outcome.value,
        rounds=len(run.rounds),
        input_tokens=extraction_tokens[0] + run.explanation.input_tokens,
        output_tokens=extraction_tokens[1] + run.explanation.output_tokens,
    )


# --- Logging and errors -----------------------------------------------------------


def _endpoint(method: str, path: str) -> str:
    for pattern, name in ROUTES:
        if pattern.match(path):
            return f"{method} {name}"
    return f"{method} other"


class AccessLog:
    """One log line per request (LOG_FIELDS only), and a fixed 500 for any
    unexpected error, logged by its class alone."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        state = scope.setdefault("state", {})
        state["log"] = {}
        sent = {"status": None}

        async def send_and_note(message) -> None:
            if message["type"] == "http.response.start":
                sent["status"] = message["status"]
            await send(message)

        error = None
        try:
            await self.app(scope, receive, send_and_note)
        except Exception as e:  # noqa: BLE001  (on purpose: only its class is kept)
            error = type(e).__name__
            if sent["status"] is None:
                await JSONResponse(INTERNAL, 500)(scope, receive, send_and_note)
        line = {
            "request_id": uuid.uuid4().hex,
            "mode": state["log"].get("mode"),
            "endpoint": _endpoint(scope["method"], scope["path"]),
            "status": sent["status"] or 500,
            **{k: v for k, v in state["log"].items() if k in LOG_FIELDS},
            "latency_s": round(time.perf_counter() - started, 3),
        }
        if error or state["log"].get("error"):
            line["error"] = error or state["log"]["error"]
        LOG.info(json.dumps(line, sort_keys=True))


# --- The app --------------------------------------------------------------------------


class Charge:
    """A live check's spend: its reservation, settled once when the check
    ends, to its real cost; to the whole reservation if it failed or a model
    isn't priced (design 2.4)."""

    def __init__(self, ledger: SpendLedger, reservation: Reservation, prices) -> None:
        self.ledger, self.reservation, self.prices = ledger, reservation, prices
        self.extraction: dict[str, tuple[str, Usage]] = {}
        self.explainer_model: str | None = None
        self.failed = False

    def settle(self, run: AgentRun | None) -> None:
        cost = None
        if not self.failed:
            calls = run.explanation.calls if run is not None else ()
            cost = check_cost(
                extraction=self.extraction,
                explanation=(self.explainer_model, calls),
                prices=self.prices,
            )
        self.ledger.settle(
            self.reservation, self.ledger.amount if cost is None else cost
        )


def _refuse(request: Request, status: int, error: str, message: str) -> JSONResponse:
    request.state.log["error"] = error
    return JSONResponse({"error": error, "message": message}, status)


def create_app(
    *,
    extraction_models: Callable[[], Mapping[str, Model]],
    explainer: Callable[[], Explainer],
    rate_book: RateBook,
    calendar: HolidayCalendar,
    store: SessionStore | None = None,
    ledger: SpendLedger | None = None,
    visitors: VisitorLimits | None = None,
    slots: Slots | None = None,
    access_code: str | None = None,
    trusted_ip_header: str | None = None,
    visitor_limits: bool = True,
    prices: Mapping[str, Price] | None = None,
    demo: Demo | None = None,
):
    """POST /checks is live mode: it checks the visitor, the access code, the
    places free and the spend cap before any model call, and is refused
    without a ledger. The /demo routes (when a Demo is given) run recorded
    cases and check none of them: no code, no spend, nothing counted.
    With visitor_limits=False there is no per-visitor limit and no client IP
    is read: the access code, the places and the caps still apply."""
    store = store if store is not None else SessionStore()
    if not visitor_limits:  # no reliable client IP (Community Cloud, decision 54)
        visitors = None
    elif visitors is None:
        visitors = VisitorLimits()
    slots = slots if slots is not None else Slots()
    prices = prices if prices is not None else load_prices()
    charges: weakref.WeakKeyDictionary[CheckSession, Charge] = (
        weakref.WeakKeyDictionary()
    )  # live checks
    demos: weakref.WeakKeyDictionary[CheckSession, str] = (
        weakref.WeakKeyDictionary()
    )  # demo checks, to their case name
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RequestValidationError)
    async def _invalid(
        request, exc
    ) -> JSONResponse:  # FastAPI's own would echo the input
        return JSONResponse(
            {
                "error": "bad_request",
                "message": "The request isn't in the expected shape.",
            },
            422,
        )

    @app.exception_handler(Exception)
    async def _internal(request, exc) -> JSONResponse:
        # Starlette's error middleware sends this, then re-raises to AccessLog,
        # which logs the class alone; the message is never used.
        request.state.log["error"] = type(exc).__name__
        return JSONResponse(INTERNAL, 500)

    def busy(request: Request) -> JSONResponse:
        return _refuse(
            request,
            503,
            "busy",
            "Two checks are already running. Try again in a minute.",
        )

    @app.post("/checks")
    async def start(request: Request):
        request.state.log["mode"] = "live"
        if ledger is None:
            return _refuse(
                request,
                503,
                "live_unavailable",
                "Live checks aren't available here. Try the demo.",
            )
        live = True
        visitor = None
        if live and visitors is not None:
            peer = request.client.host if request.client else None
            ip = client_ip(request.headers, peer=peer, trusted_header=trusted_ip_header)
            if ip is None:
                return _refuse(
                    request,
                    400,
                    "no_client_ip",
                    "The request didn't come the expected way.",
                )
            visitor, ip, peer = (
                visitors.visitor(ip),
                None,
                None,
            )  # only the hash is kept
            try:
                visitors.check(visitor)
            except RateLimited as limited:
                return _refuse(
                    request, 429, "rate_limited", _rate_message(limited, visitors)
                )
        if live and not code_matches(request.headers.get("x-access-code"), access_code):
            if visitor is not None:
                visitors.count(visitor)  # a wrong code counts against the visitor
            return _refuse(
                request,
                401,
                "access_code",
                "Live checks need the access code. The demo needs none.",
            )
        try:
            documents = await read_uploads(request)
        except Refused as refused:
            request.state.log["error"] = refused.error
            return refused.response()
        if live and not slots.take():
            return busy(request)
        try:
            charge = None
            if live:
                try:
                    reservation = ledger.reserve()
                except CapReached as cap:
                    return _refuse(request, 503, "spend_cap", CAP_MESSAGES[cap.period])
                if visitor is not None:
                    visitors.count(visitor)
                charge = Charge(ledger, reservation, prices)
            return await _start(request, documents, charge)
        finally:
            documents = None  # the bytes go: only layer 2 stays (design 3.2)
            if live:
                slots.release()

    async def _start(request: Request, documents, charge: Charge | None):
        models = extraction_models()
        try:
            extraction = await extract_case(
                documents["payslip"], documents["roster"], models
            )
            x = normalise(extraction.payslip.output, extraction.roster.output)
        except Exception as e:  # noqa: BLE001  (any failure: a fixed reply, its class logged)
            if charge is not None:
                charge.failed = True
                charge.settle(None)
            request.state.log["error"] = type(e).__name__
            return JSONResponse(
                {
                    "error": "could_not_read",
                    "message": "The documents couldn't be read. Nothing was kept.",
                },
                502,
            )
        writer = explainer()
        if charge is not None:
            charge.extraction = {
                kind: (
                    models[kind].model_name,
                    document_usage(getattr(extraction, kind)),
                )
                for kind in KINDS
            }
            charge.explainer_model = writer.model.model_name if writer.model else None
        return await _begin(request, extraction, x, writer, charge=charge)

    async def _begin(
        request: Request,
        extraction,
        x,
        writer: Explainer,
        *,
        charge: Charge | None = None,
        demo_name: str | None = None,
    ):
        """Starts the check's session: shared by live and demo checks."""
        session = CheckSession(
            x,
            rate_book=rate_book,
            calendar=calendar,
            explainer=writer,
            extraction=extraction,
        )
        if charge is not None:
            charges[session] = charge
            session.on_end = charge.settle
        if demo_name is not None:
            demos[session] = demo_name
        tokens = (
            extraction.payslip.input_tokens + extraction.roster.input_tokens,
            extraction.payslip.output_tokens + extraction.roster.output_tokens,
        )
        try:
            step = await session.start()
        except Exception:
            if charge is not None:
                charge.failed = True
            session.end()
            raise
        if isinstance(step, Done):
            _note_run(request, step.run, tokens)
            return done_view(step.run, _sample(demo_name))
        request.state.log.update(
            input_tokens=tokens[0], output_tokens=tokens[1], rounds=0
        )
        return _questions(store.add(session), session, step)

    def _sample(demo_name: str | None) -> dict | None:
        return demo.sample(demo_name) if demo_name is not None else None

    def _questions(check_id: str, session: CheckSession, step: Questions) -> dict:
        name = demos.get(session)
        suggested = demo.suggested(name, step.questions) if name is not None else None
        return questions_view(check_id, step, _sample(name), suggested)

    @app.post("/checks/{check_id}/answers")
    async def answer(check_id: str, body: AnswersIn, request: Request):
        session = store.get(check_id)
        if session is None:
            return _not_found()
        live = session in charges
        request.state.log["mode"] = "live" if live else "demo"
        if live and not slots.take():
            return busy(request)
        try:
            return await _answer(request, check_id, session, body)
        finally:
            if live:
                slots.release()

    async def _answer(
        request: Request, check_id: str, session: CheckSession, body: AnswersIn
    ):
        replies = [Reply(target=r.target, text=r.text) for r in body.replies]
        try:
            step = await session.answer(body.round, replies)
        except StaleRound:
            return _refuse(
                request, 409, "stale_round", "That round isn't the open one."
            )
        except BadReplies:
            return _refuse(
                request,
                422,
                "bad_replies",
                "Answer the round's own questions, once each.",
            )
        except SessionClosed:
            return _not_found()
        except Exception:
            charge = charges.get(session)
            if charge is not None:
                charge.failed = True
            store.drop(check_id)  # nothing kept after a failure
            raise
        name = demos.get(session)
        if isinstance(step, Done):
            _note_run(request, step.run)
            return done_view(step.run, _sample(name))
        request.state.log["rounds"] = step.round - 1
        return _questions(check_id, session, step)

    @app.get("/checks/{check_id}")
    async def current(check_id: str):
        session = store.get(check_id)
        if session is None or session.pending is None:
            return _not_found()
        return _questions(check_id, session, session.pending)

    # --- Demo mode (step 7): no code, no spend, nothing counted ---------------

    @app.get("/demo/cases")
    async def demo_cases(request: Request):
        request.state.log["mode"] = "demo"
        if demo is None:
            return _not_found()
        return {"cases": demo.listing(), "notice": SAMPLE_NOTICE}

    @app.get("/demo/cases/{name}/{kind}")
    async def demo_document(name: str, kind: str, request: Request):
        request.state.log["mode"] = "demo"
        if demo is None or demo.get(name) is None or kind not in KINDS:
            return _not_found()
        media_type, data = demo.document(name, kind)
        return Response(content=data, media_type=media_type)

    @app.post("/demo/cases/{name}/checks")
    async def demo_start(name: str, request: Request):
        request.state.log["mode"] = "demo"
        if demo is None or demo.get(name) is None:
            return _not_found()
        extraction = await demo.extraction(name)
        x = normalise(extraction.payslip.output, extraction.roster.output)
        return await _begin(
            request, extraction, x, demo.explainer(name), demo_name=name
        )

    @app.delete("/checks/{check_id}")
    async def end(check_id: str):
        if store.get(check_id) is None:
            return _not_found()
        store.drop(check_id)
        return Response(status_code=204)

    return AccessLog(app)


CAP_MESSAGES = {
    "day": "Live checks are paused until midnight, Melbourne time. Try the demo.",
    "month": "Live checks are paused until the 1st of next month, Melbourne time. Try the demo.",
}


def _rate_message(limited: RateLimited, visitors: VisitorLimits) -> str:
    if limited.period == "hour":
        return (
            f"That's {visitors.per_hour} checks in the last hour, the most for one visitor. "
            "Try again later, or try the demo."
        )
    return (
        f"That's {visitors.per_day} checks today, the most for one visitor. "
        "Try again tomorrow, or try the demo."
    )


def _not_found() -> JSONResponse:
    return JSONResponse(
        {
            "error": "not_found",
            "message": "That check isn't open: it ended or expired.",
        },
        404,
    )


def serve(app, port: int = 8000) -> None:
    """Uvicorn on localhost only, with its access log (client addresses) off."""
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)
