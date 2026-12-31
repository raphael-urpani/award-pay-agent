"""The Streamlit front end (docs/design/app.md 2.1, 2.3, 2.4, 3.1, 3.3; step 8).

Streamlit's AppTest drives the page against the real FastAPI backend, through
its TestClient (no sockets, no model calls: live extraction is a stand-in that
answers from each document's truth)."""

import base64
import subprocess
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import BinaryContent, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from streamlit.testing.v1 import AppTest

from award_agent.agent.explain import Explainer
from award_agent.app import api, upload
from award_agent.app.backend_client import BackendClient
from award_agent.app.demo import DEMO_CASES, SAMPLE_NOTICE, Demo
from award_agent.app.limits import SYDNEY, Slots, SpendLedger, VisitorLimits
from award_agent.app.notice import ATTRIBUTION, NOTICE
from award_agent.extraction.costs import Price

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extraction"))
from extraction_standins import extraction_from_truth

REPO = Path(__file__).resolve().parents[2]
UI = REPO / "src/award_agent/app/ui.py"
UI_SOURCES = [
    UI,
    REPO / "src/award_agent/app/backend_client.py",
    REPO / "src/award_agent/app/upload.py",
]
CODE = "ui-test-code"
MB = 1024 * 1024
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
TITLES = [c.title for c in DEMO_CASES]


@pytest.fixture(scope="module")
def demo(rate_book):
    return Demo(rate_book=rate_book)


class Reader:
    """Live extraction stand-in: knows documents by their bytes."""

    def __init__(self, truths: dict[bytes, object]) -> None:
        self.truths = truths
        self.calls = 0

    def model(self) -> FunctionModel:
        def respond(messages, info: AgentInfo) -> ModelResponse:
            data = next(
                c.data
                for m in messages
                for p in getattr(m, "parts", ())
                if isinstance(p, UserPromptPart)
                for c in p.content
                if isinstance(c, BinaryContent)
            )
            self.calls += 1
            return ModelResponse(
                parts=[
                    TextPart(extraction_from_truth(self.truths[data]).model_dump_json())
                ]
            )

        return FunctionModel(respond, model_name="standin")


@pytest.fixture
def backend(demo, rate_book, calendar, tmp_path):
    clock = lambda: datetime(2027, 2, 3, 10, 0, tzinfo=SYDNEY)
    documents = {}
    for name in ("correct", "photo"):
        truths = demo.truths(name)
        documents[name] = {k: demo.document(name, k)[1] for k in ("payslip", "roster")}
    truths = {
        demo.document(n, k)[1]: demo.truths(n)[k]
        for n in documents
        for k in ("payslip", "roster")
    }
    big = {
        k: documents["correct"][k] + b"\n%" + b"0" * (9 * MB) + b"\n"
        for k in ("payslip", "roster")
    }
    truths.update({big[k]: demo.truths("correct")[k] for k in big})
    reader = Reader(truths)
    ledger = SpendLedger(tmp_path / "spend.sqlite", clock=clock)
    slots = Slots()
    app = api.create_app(
        extraction_models=lambda: {k: reader.model() for k in ("payslip", "roster")},
        explainer=lambda: Explainer(None),
        rate_book=rate_book,
        calendar=calendar,
        ledger=ledger,
        visitors=VisitorLimits(clock=clock),
        slots=slots,
        access_code=CODE,
        prices=PRICES,
        demo=demo,
    )
    http = TestClient(app, client=("198.51.100.23", 4242))
    return SimpleNamespace(
        client=BackendClient(http=http),
        ledger=ledger,
        slots=slots,
        reader=reader,
        documents=documents,
        big=big,
    )


def page(backend) -> AppTest:
    at = AppTest.from_file(str(UI), default_timeout=60)
    at.session_state["backend"] = backend.client
    return at.run()


def texts(at) -> str:
    parts = []
    for kind in (
        "markdown",
        "caption",
        "info",
        "warning",
        "error",
        "success",
        "subheader",
        "title",
    ):
        parts += [str(e.value) for e in getattr(at, kind)]
    return "\n".join(parts)


def kinds_in_order(at) -> list[str]:
    def walk(block):
        for child in getattr(block, "children", {}).values():
            yield child
            yield from walk(child)

    return [f"{type(e).__name__}:{getattr(e, 'value', '')}" for e in walk(at.main)]


# --- The front end holds no key and talks to the backend only -----------------------


def test_the_ui_imports_no_model_or_key_code():
    code = (
        "import sys, award_agent.app.ui\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in ('pydantic_ai', 'anthropic', 'dotenv')"
        " or m.startswith(('award_agent.extraction', 'award_agent.agent', 'award_agent.app.api',"
        " 'award_agent.app.demo', 'award_agent.app.limits'))]\n"
        "print(sorted(bad))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO,
    )
    assert out.stdout.strip() == "[]"


def test_the_ui_reads_no_secret_and_has_no_streamlit_uploader():
    for path in UI_SOURCES:
        source = path.read_text(encoding="utf-8")
        for banned in (
            "ANTHROPIC_API_KEY",
            "APP_ACCESS_CODE",
            "dotenv",
            "os.environ[",
            "file_uploader",
        ):
            assert banned not in source, (path.name, banned)


def test_the_backend_url_defaults_to_localhost():
    assert BackendClient.from_env({}).base_url == "http://127.0.0.1:8000"
    assert BackendClient.from_env(
        {"AWARD_BACKEND_URL": "http://127.0.0.1:9100"}
    ).base_url == ("http://127.0.0.1:9100")


def test_an_unreachable_backend_is_a_plain_message():
    client = BackendClient(base_url="http://127.0.0.1:9")  # nothing listens on port 9
    r = client.demo_cases()
    assert r["status"] == "refused" and r["error"] == "backend_unreachable"
    assert (
        r["message"] == "The checking service isn't reachable. Try again in a minute."
    )


# --- Demo first -------------------------------------------------------------------


def test_the_page_opens_on_the_demo_with_the_six_cases(backend):
    at = page(backend)
    assert not at.exception
    assert at.radio(key="mode").value == "Try the demo"
    assert at.radio(key="demo_case").options == TITLES
    assert SAMPLE_NOTICE.removeprefix("Sample data: ") in texts(at)
    images = [e for e in kinds_in_order(at) if e.startswith("Image:")]
    assert len(images) >= 2  # the payslip and the roster, as images


def test_a_demo_case_shows_its_two_documents(backend, demo):
    from award_agent.app import ui

    for case in DEMO_CASES:
        pictures = ui.document_images(demo.document(case.name, "payslip"))
        assert pictures and all(
            p.startswith((b"\x89PNG", b"\xff\xd8\xff")) for p in pictures
        )


def test_a_demo_check_shows_the_result_breakdown_clauses_and_notes(backend):
    at = page(backend)
    at.radio(key="demo_case").set_value("Fewer hours paid than worked").run()
    at.button(key="run_demo").click().run()
    assert not at.exception
    text = texts(at)
    assert "Underpaid by $20.98" in [s.value for s in at.subheader]
    assert "I checked your pay for 11 to 17 January 2027" in text
    table = at.table[0].value
    assert list(table["Line"]) == ["Ordinary hours"]
    assert list(table["Paid"]) == ["13 hours at $27.97 = $363.61"]
    assert list(table["Due"]) == ["13.75 hours at $27.97 = $384.59"]
    assert list(table["Short by"]) == ["$20.98"]
    assert "cl. 18.1: Adult minimum rates" in text
    assert (
        "If you want to follow up the difference, the Fair Work Ombudsman can help."
        in text
    )
    assert SAMPLE_NOTICE.removeprefix("Sample data: ") in text and not at.warning
    assert NOTICE in text and ATTRIBUTION in text
    assert backend.reader.calls == 0  # demo: no model, live or recorded stand-in


def test_the_question_case_is_answered_with_its_suggestion(backend):
    at = page(backend)
    at.radio(key="demo_case").set_value("The gross pay is missing: one question").run()
    at.button(key="run_demo").click().run()
    assert "What is the gross pay on this payslip" in texts(at)
    (answer,) = at.text_input
    assert answer.value == "$712.71"
    at.button(key="send_answers").click().run()
    assert not at.exception
    assert [s.value for s in at.subheader] == ["Paid at least the award minimum"]
    assert all("template" not in e.value for e in at.info)


def test_i_dont_know_is_offered_and_sent(backend):
    at = page(backend)
    at.radio(key="demo_case").set_value("The gross pay is missing: one question").run()
    at.button(key="run_demo").click().run()
    (dont_know,) = at.checkbox
    assert dont_know.label == "I don't know"
    dont_know.check()  # in a form: sent with the submit, not on its own
    at.button(key="send_answers").click().run()
    assert not at.exception
    assert [s.value for s in at.subheader] == ["I need to confirm some details"]


def test_another_answer_shows_the_template_label(backend):
    at = page(backend)
    at.radio(key="demo_case").set_value("The gross pay is missing: one question").run()
    at.button(key="run_demo").click().run()
    rounds = 0
    while at.text_input or at.text_area:  # $700.00 doesn't add up: a confirm round
        rounds += 1
        for answer in at.text_input:
            answer.set_value("$700.00")
        for answer in at.text_area:
            answer.set_value("yes")
        at.button(key="send_answers").click().run()
        assert not at.exception and rounds <= 3
    assert "demo: template explanation, because no live call was made" in [
        e.value for e in at.info
    ]


def test_start_again_goes_back_to_the_cases(backend):
    at = page(backend)
    at.button(key="run_demo").click().run()
    assert at.subheader
    at.button(key="start_again").click().run()
    assert at.radio(key="demo_case").options == TITLES and not at.subheader


# --- Live mode ------------------------------------------------------------------------


def submitted(documents) -> dict:
    return {k: base64.b64encode(v).decode() for k, v in documents.items()}


def live_page(backend, code=CODE):
    at = page(backend)
    at.radio(key="mode").set_value("Check my own pay").run()
    at.text_input(key="access_code").set_value(code).run()
    return at


def test_the_notice_is_shown_before_the_upload(backend, uploads):
    at = live_page(backend)
    order = kinds_in_order(at)
    notice_at = next(i for i, e in enumerate(order) if NOTICE.splitlines()[0] in e)
    upload_at = next(i for i, e in enumerate(order) if "UPLOAD COMPONENT" in e)
    assert notice_at < upload_at


def test_a_live_check_shows_its_result_with_the_notice_and_no_sample_note(
    backend, uploads
):
    at = live_page(backend)
    uploads.append(submitted(backend.documents["correct"]))
    at.run()
    assert not at.exception
    assert at.subheader and backend.reader.calls == 2
    text = texts(at)
    assert NOTICE in text and SAMPLE_NOTICE not in text
    assert backend.ledger.open_reservations() == 0


def test_a_photo_upload_is_sent_as_its_bytes(backend, uploads):
    at = live_page(backend)
    uploads.append(submitted(backend.documents["photo"]))
    at.run()
    assert not at.exception and at.subheader and backend.reader.calls == 2


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        ("wrong_code", "Live checks need the access code. The demo needs none."),
        ("cap", "Live checks are paused until midnight, Melbourne time. Try the demo."),
        ("busy", "Two checks are already running. Try again in a minute."),
        (
            "rate",
            (
                "That's 3 checks in the last hour, the most for one visitor. "
                "Try again later, or try the demo."
            ),
        ),
    ],
)
def test_refusals_are_shown_plainly(backend, uploads, setup, message):
    if setup == "cap":
        backend.ledger.settle(backend.ledger.reserve(), Decimal("1.95"))
    if setup == "busy":
        backend.slots.take()
        backend.slots.take()
    if setup == "rate":
        for _ in range(3):
            assert (
                backend.client.start_live(CODE, backend.documents["correct"])["status"]
                == "done"
            )
    at = live_page(backend, code="wrong" if setup == "wrong_code" else CODE)
    uploads.append(submitted(backend.documents["correct"]))
    at.run()
    assert [e.value for e in at.error] == [message]


def test_a_live_upload_is_never_written_to_disk(backend, uploads):
    """Two 9 MB documents from the page to the backend: no temporary file
    and nothing opened for writing, in either process's code path."""
    import tempfile

    from diskwatch import WATCH

    at = live_page(backend)
    uploads.append(submitted(backend.big))
    with pytest.MonkeyPatch.context() as mp:
        for name in (
            "TemporaryFile",
            "NamedTemporaryFile",
            "mkstemp",
            "mkdtemp",
            "SpooledTemporaryFile",
        ):
            mp.setattr(tempfile, name, _no_temp)
        WATCH.seen.clear()
        WATCH.on = True
        try:
            at.run()
        finally:
            WATCH.on = False
    assert not at.exception and at.subheader
    assert WATCH.seen == []


def _no_temp(*args, **kwargs):
    raise AssertionError("a temporary file was made")


def test_no_document_bytes_stay_in_the_page_state(backend, uploads):
    at = live_page(backend)
    uploads.append(submitted(backend.documents["correct"]))
    at.run()
    state = {k: at.session_state[k] for k in at.session_state}
    assert not any(isinstance(v, bytes | bytearray) for v in state.values())
    assert not any(isinstance(v, str) and len(v) > 100_000 for v in state.values())


# --- The upload component --------------------------------------------------------------


def test_the_component_reads_files_in_the_browser_and_calls_nothing():
    js = upload.JS
    assert "FileReader" in js or "arrayBuffer" in js
    for banned in (
        "fetch(",
        "XMLHttpRequest",
        "WebSocket",
        "http://",
        "https://",
        "sendBeacon",
        ".name",
    ):
        assert banned not in js, banned
    assert 'accept=".pdf,.jpg,.jpeg,.png' in upload.HTML


def test_decoding_checks_the_size_and_the_encoding():
    docs = upload.decode(
        {
            "payslip": base64.b64encode(b"%PDF-1").decode(),
            "roster": base64.b64encode(b"\xff\xd8\xff").decode(),
        }
    )
    assert docs == {"payslip": b"%PDF-1", "roster": b"\xff\xd8\xff"}
    with pytest.raises(upload.UploadRefused, match="over 10 MB"):
        upload.decode(
            {
                "payslip": base64.b64encode(b"0" * (10 * MB + 1)).decode(),
                "roster": "AA==",
            }
        )
    with pytest.raises(upload.UploadRefused, match="both"):
        upload.decode({"payslip": "AA=="})
    with pytest.raises(upload.UploadRefused, match="couldn't be read"):
        upload.decode({"payslip": "not base64!", "roster": "AA=="})


# --- Running it locally ------------------------------------------------------------------


def test_the_local_demo_command():
    from award_agent.app import run

    args = run.streamlit_args(ui_port=8501, backend_url="http://127.0.0.1:8000")
    assert args[:3] == [sys.executable, "-m", "streamlit"] and "run" in args
    for flag, value in (
        ("--server.address", "127.0.0.1"),
        ("--server.headless", "true"),
        ("--browser.gatherUsageStats", "false"),
        ("--server.port", "8501"),
    ):
        assert args[args.index(flag) + 1] == value


def test_the_local_demo_backend_has_no_live_mode(rate_book):
    from award_agent.app import run

    client = TestClient(run.demo_backend())
    assert client.get("/demo/cases").status_code == 200
    r = client.post(
        "/checks",
        files={"payslip": ("p", b"%PDF-1", "x"), "roster": ("r", b"%PDF-1", "x")},
    )
    assert r.status_code == 503 and r.json()["error"] == "live_unavailable"


def test_the_front_end_gets_no_secret_in_its_environment():
    from award_agent.app import run

    env = run.streamlit_env(
        {
            "ANTHROPIC_API_KEY": "k",
            "APP_ACCESS_CODE": "c",
            "FWC_API_KEY": "f",
            "PATH": "/bin",
        },
        "http://127.0.0.1:8000",
    )
    assert env == {"PATH": "/bin", "AWARD_BACKEND_URL": "http://127.0.0.1:8000"}


def test_the_notice_is_the_approved_text():
    """Approved 2026-12-26 (design 3.3): the draft, plus the adults-only
    sentence and the AI paragraph."""
    paragraphs = NOTICE.split("\n\n")
    assert len(paragraphs) == 5
    assert paragraphs[0].startswith(
        "**This is a checking aid, not legal advice.** Version 1 covers adult "
        "employees only. It doesn't check junior, apprentice or trainee rates, "
        "overtime or allowances, so don't rely on it for those. It checks pay under "
        "the Restaurant Industry Award 2020 [MA000119]"
    )
    assert paragraphs[1] == (
        "An AI model reads your documents; the pay calculations are done by code, "
        "not the AI. Check the figures before you act on them."
    )
    assert paragraphs[2].startswith("**Your documents.**")
    assert paragraphs[3].startswith("**Get an official answer.**")
    assert paragraphs[4] == ATTRIBUTION


def test_a_line_paid_more_isnt_shown_as_a_negative_shortfall():
    """DEV-0050: hours paid on the ordinary line instead of the public holiday
    line; that line's difference is -257.26 (more paid there, nothing owed)."""
    from award_agent.app.ui import breakdown

    rows = breakdown(
        [
            {
                "name": "Ordinary hours",
                "paid_amount": "1543.56",
                "correct_amount": "1286.30",
                "difference": "-257.26",
            },
            {
                "name": "Public holiday hours",
                "paid_amount": None,
                "correct_amount": "578.84",
                "difference": "578.84",
            },
            {
                "name": "Saturday hours",
                "paid_amount": "321.58",
                "correct_amount": "321.58",
                "difference": "0.00",
            },
        ]
    )
    assert [r["Short by"] for r in rows] == [
        "none ($257.26 more on this line)",
        "$578.84",
        "$0.00",
    ]


# --- Step 8b display (2026-12-26 review) ---------------------------------------------


def run_demo_case(backend, title):
    at = page(backend)
    at.radio(key="demo_case").set_value(title).run()
    at.button(key="run_demo").click().run()
    assert not at.exception
    return at


def test_the_choices_are_cards_with_a_line_and_a_tag(backend):
    """Still radios underneath (keyboard: tab, then the arrow keys), shown as cards."""
    at = page(backend)
    mode = at.radio(key="mode").proto
    assert list(mode.options) == ["Try the demo", "Check my own pay"]
    assert all(mode.captions)
    cases = at.radio(key="demo_case").proto
    assert list(cases.options) == TITLES
    captions = list(cases.captions)
    assert len(captions) == 6 and all(captions)
    assert all(c.endswith(":gray-badge[PDF]") for c in captions[:5])
    assert captions[5].endswith(":gray-badge[Phone photo]")


def test_run_this_check_sits_under_the_picker_before_the_documents(backend):
    at = page(backend)
    order = kinds_in_order(at)
    run = next(i for i, e in enumerate(order) if e.startswith("Button:"))
    first_image = next(i for i, e in enumerate(order) if e.startswith("Image:"))
    radio = max(i for i, e in enumerate(order) if e.startswith("Radio:"))
    assert radio < run < first_image


def test_previews_are_cropped_with_the_full_page_behind_an_expander(backend, demo):
    import io

    from PIL import Image as PILImage

    from award_agent.app import ui

    for name in ("correct", "photo"):
        full = ui.document_images(demo.document(name, "payslip"))[0]
        preview = ui.preview_image(full)
        h_full = PILImage.open(io.BytesIO(full)).height
        h_preview = PILImage.open(io.BytesIO(preview)).height
        assert h_preview < 0.7 * h_full, name
    at = page(backend)
    assert [e.label for e in at.expander] == ["View full page", "View full page"]


def test_the_result_reads_in_the_reviewed_order(backend):
    at = run_demo_case(backend, "Public holiday hours paid at the ordinary rate")
    order = [e for e in kinds_in_order(at) if not e.startswith(("Block:", "Column:"))]

    def at_(prefix):
        return next(i for i, e in enumerate(order) if e.startswith(prefix))

    badge = at_(
        'Markdown:<span class="badge badge-underpaid">Underpaid</span> '
        '<span class="badge badge-sample">Sample data</span>'
    )
    headline = at_("Subheader:Underpaid by $321.58")
    summary = at_("Markdown:Due \\$2,575.56 · Paid \\$2,253.98")
    parts = at_("Markdown:You were due \\$578.84 for those hours")
    table = next(i for i, e in enumerate(order) if e.startswith("Table:"))
    heading = at_("Markdown:**Explanation**")
    explanation = at_("Markdown:I checked your pay for 18 to 31 January 2027")
    clauses = at_("Markdown:**Award clauses**")
    steps = at_("Markdown:**Next steps**")
    assert badge < headline < summary < parts < table < heading < explanation
    assert explanation < clauses < steps
    assert not [
        e for e in order if e.startswith('Markdown:<span class="badge badge-sample')
    ]


def test_amounts_in_the_table_have_thousands_separators(backend):
    at = run_demo_case(backend, "Public holiday hours paid at the ordinary rate")
    table = at.table[0].value
    assert table["Paid"].iloc[0] == "57 hours at $27.08 = $1,543.56"
    assert table["Due"].iloc[0] == "47.5 hours at $27.08 = $1,286.30"


def test_short_rows_are_highlighted_in_coral():
    from award_agent.app import ui

    lines = [
        {"difference": "-257.26"},
        {"difference": "0.00"},
        {"difference": "578.84"},
    ]
    assert ui.short_rows(lines) == [2]
    styles = ui.row_styles(lines)
    assert styles[2] and all(ui.SHORT_ROW_BG in c for c in styles[2])
    assert styles[0] == styles[1] == ["", "", "", ""]


def _count(at, phrase):
    return texts(at).count(phrase)


@pytest.mark.parametrize(
    "title",
    [
        "Paid correctly",
        "Fewer hours paid than worked",
        "Public holiday hours paid at the ordinary rate",
        "A public holiday the check can't price",
        "A phone photo: paid at a lower level's rate",
    ],
)
def test_nothing_is_said_twice_on_a_result(backend, title):
    from award_agent.agent.explain import CLOSING

    at = run_demo_case(backend, title)
    assert _count(at, "Fair Work Ombudsman can help") <= 1
    assert CLOSING not in texts(at)
    assert _count(at, ATTRIBUTION) == 1  # in the notice; no footer copy
    for step in at.session_state["view"]["next_steps"]:
        assert _count(at, step) == 1
    assert not at.expander  # every recorded explanation lists the assumptions


def test_the_assumptions_expander_stays_when_the_explanation_omits_them():
    from award_agent.app import ui

    assert ui.lists_assumptions("I assumed: the workplace is in Melbourne.")
    assert ui.lists_assumptions("I made these assumptions:")
    assert not ui.lists_assumptions("You were paid $10 short.")


def test_the_explanation_body_drops_only_repeats_of_code_text():
    from award_agent.agent.explain import CLOSING
    from award_agent.app import ui

    step = "If you want to follow up the difference, the Fair Work Ombudsman can help."
    text = f"Underpaid by $5\n\nFirst.\n\n{step}\n\nNext step: {step}\n\nLast.\n\n{CLOSING}"
    assert ui.explanation_body(text, "Underpaid by $5", [step]) == "First.\n\nLast."


@pytest.mark.parametrize("mode", ["demo", "live"])
def test_the_rates_attribution_appears_once_on_each_page(backend, uploads, mode):
    at = page(backend)
    if mode == "live":
        at.radio(key="mode").set_value("Check my own pay").run()
    assert _count(at, ATTRIBUTION) == 1


@pytest.mark.parametrize(
    "title",
    [
        "Fewer hours paid than worked",
        "Public holiday hours paid at the ordinary rate",
        "A phone photo: paid at a lower level's rate",
    ],
)
def test_the_breakdown_sentence_is_shown_once_above_the_table(backend, title):
    at = run_demo_case(backend, title)
    sentence = at.session_state["view"]["result"]["statements"][-1]
    assert texts(at).count(md_escaped(sentence)) == 1


def md_escaped(text):
    return text.replace("$", "\\$")


def test_the_breakdown_sentence_is_taken_out_of_the_explanation_text():
    from award_agent.app import ui

    sentence = "The $5.90 is $5.90 short on the late-night addition."
    text = (
        "Underpaid by $5.90\n\nYou were underpaid. the $5.90 is $5.90 short\non the "
        "late-night addition. More text.\n\nThe $5.90 is $5.90 short on the "
        "late-night addition."
    )
    body = ui.explanation_body(text, "Underpaid by $5.90", [], sentence)
    assert body == "You were underpaid. More text."


def test_the_sample_note_is_a_pill_and_one_line(backend):
    at = page(backend)
    notes = [m.value for m in at.markdown if "badge-sample" in m.value]
    assert notes == [
        (
            '<span class="badge badge-sample">Sample data</span> '
            "a synthetic payslip and roster made up for this demo, not a real person's pay."
        )
    ]


def test_the_pages_closing_sentence_matches_the_code():
    from award_agent.agent.explain import CLOSING
    from award_agent.app import ui

    assert ui.CLOSING == CLOSING
