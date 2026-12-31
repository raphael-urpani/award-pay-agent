"""The Streamlit front end (docs/design/app.md 2.1 to 2.4, 3.1, 3.3; step 8).

UI only: it talks to the backend on localhost through BackendClient and holds
no key. It imports none of the model, extraction or limit code.

- **Demo first:** the sample cases with their documents, a check run, the
  questions answered (the suggested answer offered), and the result.
- **Live mode:** the notice, the access code, and the upload widget
  (app/upload.py; Streamlit's own uploader writes large files to disk).
- **Refusals** (caps, limits, busy, a wrong code) are the backend's own plain
  messages, shown as they are.
- **The notice** is shown before every upload and with every result.

Run with `uv run python scripts/run_app.py --demo`.
"""

import html
import io
import os
import re
from decimal import Decimal
from pathlib import Path

import streamlit as st

from award_agent.app import upload
from award_agent.app.backend_client import BackendClient
from award_agent.app.notice import ATTRIBUTION, NOTICE

STYLE = Path(__file__).with_name("style.css")  # the one CSS file (decision 53)
MODES = ("Try the demo", "Check my own pay")
OUTCOMES = {
    "correct": "Correct",
    "underpaid": "Underpaid",
    "cant_check": "Can't check",
    "needs_confirmation": "Needs confirmation",
}
MODE_LINES = (
    "Six made-up cases, already set up. No code needed.",
    "Upload a payslip and its roster. Needs an access code.",
)
CASE_LINES = {  # one short line per demo case card
    "correct": "Every line matches the award.",
    "underpaid": "Rostered hours that weren't paid.",
    "wrong_rate": "A public holiday paid as a normal day.",
    "needs_confirmation": "The payslip leaves out the gross pay.",
    "cant_check": "Late-night hours on a public holiday.",
    "photo": "Both documents photographed on a phone.",
}
FORMAT_TAGS = {"pdf": ":gray-badge[PDF]", "photo": ":gray-badge[Phone photo]"}
SHORT_ROW_BG = "#3A2422"  # a short line's row in the table: coral, dimmed
SHORT_ROW_TEXT = "#FFD5CE"
# The sentence code adds to every explanation (agent/explain.py CLOSING); the
# notice already says it, so the page leaves it out. A test checks it matches.
CLOSING = (
    "This is a check against the award's minimum rates, not legal advice. The Fair "
    "Work Ombudsman can help."
)
DONT_KNOW = "I don't know"
KINDS = ("payslip", "roster")


def md(text: str) -> str:
    """Dollar signs as text, not maths."""
    return text.replace("$", "\\$")


@st.cache_data(show_spinner=False, max_entries=24)
def document_images(document: tuple[str, bytes]) -> list[bytes]:
    """A document as pictures: each PDF page as a PNG, an image as it is."""
    media_type, data = document
    if media_type != "application/pdf":
        return [data]
    import io

    import pypdfium2 as pdfium

    pictures = []
    pdf = pdfium.PdfDocument(data)
    try:
        for page in pdf:
            buffer = io.BytesIO()
            page.render(scale=1.5).to_pil().save(buffer, format="PNG")
            pictures.append(buffer.getvalue())
    finally:
        pdf.close()
    return pictures


@st.cache_data(show_spinner=False, max_entries=24)
def preview_image(picture: bytes) -> bytes:
    """The top of a page, cropped to its content: for a rendered PDF page, down
    to the last printed row; for a photo (no white margin), its top half."""
    from PIL import Image

    image = Image.open(io.BytesIO(picture)).convert("RGB")
    width, height = image.size
    grey = image.convert("L")
    if min(grey.getpixel((2, 2)), grey.getpixel((width - 3, 2))) >= 245:
        ink = grey.point(lambda v: 255 if v < 235 else 0).getbbox()
        bottom = min(height, (ink[3] if ink else height) + 40)
    else:
        bottom = int(height * 0.52)
    buffer = io.BytesIO()
    image.crop((0, 0, width, bottom)).save(buffer, format="PNG")
    return buffer.getvalue()


def money(amount) -> str:
    """$ with thousands separators; the digits after the point are kept as given
    (formatting only, no rounding)."""
    text = str(amount)
    sign = "-" if text.startswith("-") else ""
    whole, point, fraction = text.lstrip("-").partition(".")
    return f"{sign}${int(whole):,}{point}{fraction}"


def sample_note(notice: str) -> None:
    text = html.escape(notice.removeprefix("Sample data: "), quote=False)
    st.markdown(
        f'<span class="badge badge-sample">Sample data</span> {text}',
        unsafe_allow_html=True,
    )


def backend() -> BackendClient:
    if "backend" not in st.session_state:
        st.session_state["backend"] = BackendClient.from_env(os.environ)
    return st.session_state["backend"]


def respond(response: dict) -> None:
    """Keeps a check's step for the next run, or its refusal to show."""
    if response.get("status") in ("questions", "done"):
        st.session_state["view"] = response
    else:
        st.session_state["refusal"] = response.get("message", "")
    st.rerun()


# --- Pages ----------------------------------------------------------------------------


def demo_page(client: BackendClient) -> None:
    listing = client.demo_cases()
    if listing.get("status") == "refused":
        st.error(listing["message"])
        return
    sample_note(listing["notice"])
    cases = listing["cases"]
    titles = [c["title"] for c in cases]
    captions = [
        f"{CASE_LINES.get(c['name'], '')} {FORMAT_TAGS[c.get('format', 'pdf')]}"
        for c in cases
    ]
    title = st.radio("Pick a sample case", titles, key="demo_case", captions=captions)
    case = cases[titles.index(title)]
    if st.button("Run this check", key="run_demo", type="primary"):
        respond(client.start_demo(case["name"]))
    for column, kind in zip(st.columns(2), KINDS, strict=True):
        with column, st.container(border=True, key=f"card-doc-{kind}"):
            st.markdown(f"**{kind.title()}**")
            document = client.demo_document(case["name"], kind)
            if isinstance(document, dict):
                st.error(document["message"])
                continue
            pictures = document_images(document)
            st.image(preview_image(pictures[0]))
            with st.expander("View full page"):
                for picture in pictures:
                    st.image(picture)


def notice_card() -> None:
    with st.container(border=True, key="card-notice"):
        st.markdown(NOTICE)


def live_page(client: BackendClient) -> None:
    """Shows the notice (so the page has no footer copy of the attribution)."""
    notice_card()
    code = st.text_input("Access code", type="password", key="access_code")
    st.caption("Your payslip and roster: PDF, JPEG or PNG, up to 10 MB each.")
    result = upload.mount(key="live_upload")
    if not result.submitted:
        return
    try:
        documents = upload.decode(result.submitted)
    except upload.UploadRefused as refused:
        st.error(str(refused))
        return
    response = client.start_live(code or "", documents)
    del documents  # the bytes go with this run
    respond(response)


# --- A check in progress ----------------------------------------------------------------


def questions_form(client: BackendClient, view: dict) -> None:
    if view.get("sample"):
        sample_note(view["sample"]["notice"])
    st.markdown("### A few questions before I can finish")
    round_ = view["round"]
    with st.form(f"round-{round_}"):
        for i, q in enumerate(view["questions"]):
            st.markdown(md(q["text"]))
            for n, item in enumerate(q.get("items") or [], start=1):
                st.markdown(md(f"{n}. {item['label']}: {item['shown']}"))
            widget = st.text_area if q["answer_type"] == "confirm" else st.text_input
            widget(
                "Your answer",
                value=q.get("suggested") or "",
                key=f"answer-{round_}-{i}",
            )
            if q.get("dont_know"):
                st.checkbox(DONT_KNOW, key=f"dont-know-{round_}-{i}")
        sent = st.form_submit_button(
            "Send my answers", key="send_answers", type="primary"
        )
    if sent:
        replies = [
            {
                "target": q["target"],
                "text": DONT_KNOW
                if st.session_state.get(f"dont-know-{round_}-{i}")
                else st.session_state.get(f"answer-{round_}-{i}", ""),
            }
            for i, q in enumerate(view["questions"])
        ]
        respond(client.answer(view["check_id"], round_, replies))


def _amount(hours, count, rate, amount) -> str:
    if amount is None:
        return "not paid"
    if hours is not None:
        unit = "hour" if str(hours) == "1" else "hours"
        return f"{hours} {unit} at {money(rate)} = {money(amount)}"
    if count is not None:
        return f"{count} at {money(rate)} = {money(amount)}"
    return money(amount)


def _short_by(difference) -> str:
    """The engine's difference is due minus paid; below zero, more was paid on
    that line (hours paid on another line), so nothing is short there."""
    if not difference:
        return ""
    text = str(difference)
    if text.startswith("-"):
        return f"none ({money(text[1:])} more on this line)"
    return money(text)


def breakdown(lines: list[dict]) -> list[dict]:
    return [
        {
            "Line": line["name"],
            "Paid": _amount(
                line.get("paid_hours"),
                line.get("paid_count"),
                line.get("paid_rate"),
                line.get("paid_amount"),
            ),
            "Due": _amount(
                line.get("correct_hours"),
                line.get("correct_count"),
                line.get("correct_rate"),
                line.get("correct_amount"),
            ),
            "Short by": _short_by(line.get("difference")),
        }
        for line in lines
    ]


def short_rows(lines: list[dict]) -> list[int]:
    """The rows of lines that are short (due more than paid)."""
    return [
        i
        for i, line in enumerate(lines)
        if line.get("difference")
        and not str(line["difference"]).startswith("-")
        and Decimal(str(line["difference"])) != 0
    ]


def row_styles(lines: list[dict]) -> list[list[str]]:
    short = set(short_rows(lines))
    style = (
        f"background-color: {SHORT_ROW_BG}; color: {SHORT_ROW_TEXT}; font-weight: 600"
    )
    return [[style if i in short else ""] * 4 for i in range(len(lines))]


def line_table(lines: list[dict]):
    import pandas as pd

    styles = row_styles(lines)
    frame = pd.DataFrame(breakdown(lines))
    return frame.style.apply(lambda row: styles[row.name], axis=1)


def lists_assumptions(explanation: str) -> bool:
    return "assum" in explanation.lower()


def _without(text: str, sentence: str) -> str:
    """text with every copy of sentence taken out: matched as grounding matches
    it (any whitespace, the first letter in either case)."""
    words = sentence.strip().split()
    if not words:
        return text
    first, rest = words[0], words[1:]
    head = f"[{re.escape(first[0].upper())}{re.escape(first[0].lower())}]"
    pattern = head + re.escape(first[1:])
    pattern += "".join(r"\s+" + re.escape(w) for w in rest)
    return re.sub(r"[ \t]*" + pattern + r"[ \t]*", " ", text).strip()


def explanation_body(
    explanation: str, headline: str, next_steps: list[str], breakdown: str = ""
) -> str:
    """The explanation as shown: without its headline line, the code-added
    closing sentence (the notice says it), paragraphs that only repeat a
    code-written next step (shown under Next steps), and the code-written
    breakdown sentence (shown above the table). Nothing else is changed."""
    repeats = {CLOSING.lower()}
    for step in next_steps:
        repeats |= {
            step.lower(),
            f"next step: {step}".lower(),
            f"next steps: {step}".lower(),
        }
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", explanation.strip())]
    if paragraphs and paragraphs[0] == headline:
        paragraphs = paragraphs[1:]
    if paragraphs and paragraphs[0].startswith(headline + "\n"):
        paragraphs[0] = paragraphs[0].removeprefix(headline + "\n").strip()
    if breakdown:
        paragraphs = [_without(p, breakdown) for p in paragraphs]
    return "\n\n".join(p for p in paragraphs if p and p.lower() not in repeats)


def badge(outcome: str) -> str:
    label = OUTCOMES.get(outcome, outcome)
    return f'<span class="badge badge-{outcome.replace("_", "-")}">{label}</span>'


def summary_line(result: dict) -> str:
    parts = []
    if result.get("expected_gross") is not None:
        parts.append(f"Due {money(result['expected_gross'])}")
    if result.get("paid_gross") is not None:
        parts.append(f"Paid {money(result['paid_gross'])}")
    return " · ".join(parts)


def result_view(view: dict) -> None:
    """Badge and headline, the summary line, the code-written breakdown
    sentence, the line table, then the explanation, clauses and next steps."""
    result = view["result"]
    next_steps = view.get("next_steps") or []
    explanation = view["explanation"]
    breakdown_sentence = (
        result["statements"][-1]
        if view["outcome"] == "underpaid" and result.get("statements")
        else ""
    )
    top = badge(view["outcome"])
    if view.get("sample"):
        line = html.escape(
            view["sample"]["notice"].removeprefix("Sample data: "), quote=False
        )
        top += (
            ' <span class="badge badge-sample">Sample data</span> '
            f'<span class="sample-line">{line}</span>'
        )
    with st.container(border=True, key="card-result"):
        st.markdown(top, unsafe_allow_html=True)
        st.subheader(view["headline"])
        if summary_line(result):
            st.markdown(md(summary_line(result)))
        if breakdown_sentence:
            st.markdown(md(breakdown_sentence))
        if result.get("lines"):
            st.table(line_table(result["lines"]), hide_index=True)
        st.markdown("**Explanation**")
        if view.get("explanation_note"):
            st.info(view["explanation_note"])
        st.markdown(
            md(
                explanation_body(
                    explanation, view["headline"], next_steps, breakdown_sentence
                )
            )
        )
        if result.get("clauses"):
            st.markdown(
                "**Award clauses**\n\n"
                + "\n".join(f"- cl. {k}: {v}" for k, v in result["clauses"].items())
            )
        if next_steps:
            st.markdown(
                "**Next steps**\n\n" + "\n".join(f"- {md(s)}" for s in next_steps)
            )
        if result.get("assumptions") and not lists_assumptions(explanation):
            with st.expander("What the check assumed"):
                st.markdown("\n".join(f"- {md(a)}" for a in result["assumptions"]))
    notice_card()


def check_view(client: BackendClient, view: dict) -> None:
    """A result shows the notice (so the page has no footer attribution)."""
    if view["status"] == "questions":
        questions_form(client, view)
    else:
        result_view(view)
    if st.button("Start again", key="start_again"):
        if view["status"] == "questions":
            client.end(view["check_id"])
        st.session_state.pop("view", None)
        st.rerun()


def main() -> None:
    st.set_page_config(page_title="Award pay check", layout="wide")
    st.html(STYLE)
    st.markdown(
        '<h1 class="hero">Check your <span class="wavy">pay</span></h1>',
        unsafe_allow_html=True,
    )
    st.markdown(
        '<p class="scribble">the AI reads it, the code does the maths</p>',
        unsafe_allow_html=True,
    )
    st.caption(
        "Checks a hospitality payslip against its roster, under the Restaurant "
        "Industry Award 2020."
    )
    client = backend()
    refusal = st.session_state.pop("refusal", None)
    if refusal:
        st.error(refusal)
    view = st.session_state.get("view")
    if view is not None:
        check_view(client, view)
        notice_shown = view["status"] == "done"
    elif (
        st.radio(
            "What would you like to do?",
            MODES,
            key="mode",
            horizontal=True,
            captions=MODE_LINES,
        )
        == MODES[0]
    ):
        demo_page(client)
        notice_shown = False
    else:
        live_page(client)
        notice_shown = True
    if not notice_shown:  # the attribution once a page: in the notice, or here
        st.divider()
        st.caption(ATTRIBUTION)


if __name__ == "__main__":
    main()
