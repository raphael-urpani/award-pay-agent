"""Rendered documents (stage 5b): docs/design/extraction.md section 2, decisions 29-31.

The PDFs are built in memory for every dev case, so these tests don't need
data/synthetic/dev/rendered/ (git-ignored, absent in CI). They never touch
evals/heldout/.
"""

import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pypdfium2 as pdfium
import pytest

from award_agent.rendering.choose import RENDER_SEED, Format, choose
from award_agent.rendering.render import (
    build_documents,
    glare,
    page_image,
    render_case,
    render_set,
)
from award_agent.rendering.truth import Component, Reason, Shown
from award_agent.rules.models import CantCheckCode, EmploymentType
from award_agent.synthetic.load import HeldOutRefusedError, agent_inputs
from award_agent.synthetic.models import ADDITION_KINDS, ErrorType, Verdict

ROOT = Path(__file__).resolve().parents[2]
DEV_DIR = ROOT / "data" / "synthetic" / "dev"
HELDOUT = ROOT / "evals" / "heldout"
SCRIPT = ROOT / "scripts" / "render_documents.py"


@pytest.fixture(scope="session")
def documents(dev_cases, rate_book):
    """case -> (choice, payslip document, roster document), built in memory."""
    out = []
    for case in dev_cases:
        inputs = agent_inputs(case)
        choice = choose(case.case_id, inputs.employment_type, RENDER_SEED)
        payslip, roster = build_documents(inputs, choice, rate_book)
        out.append((case, choice, payslip, roster))
    return out


def pdf_text(data: bytes) -> str:
    pdf = pdfium.PdfDocument(data)
    try:
        return "\n".join(page.get_textpage().get_text_range() for page in pdf)
    finally:
        pdf.close()


def fields(truth):
    """Every Printed field in a truth, with a path like 'lines[1].rate'."""
    data = truth.model_dump()
    out = []

    def walk(obj, path):
        if isinstance(obj, dict) and set(obj) == {"status", "text", "reason"}:
            out.append((path, obj))
        elif isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, f"{path}.{k}" if path else k)
        elif isinstance(obj, list | tuple):
            for i, v in enumerate(obj):
                walk(v, f"{path}[{i}]")

    walk(data, "")
    return out


# --- Choices --------------------------------------------------------------------


def test_same_inputs_give_the_same_choices(dev_cases):
    for case in dev_cases:
        kind = case.employee.employment_type
        assert choose(case.case_id, kind, RENDER_SEED) == choose(
            case.case_id, kind, RENDER_SEED
        )
    differ = sum(
        choose(c.case_id, c.employee.employment_type, RENDER_SEED)
        != choose(c.case_id, c.employee.employment_type, RENDER_SEED + 1)
        for c in dev_cases
    )
    assert differ > len(dev_cases) // 2


def test_choices_are_spread_and_layout_c_is_casual_only(documents):
    n = len(documents)
    formats = Counter(choice.format for _, choice, _, _ in documents)
    rosters = Counter(choice.roster_layout for _, choice, _, _ in documents)
    for f in Format:
        assert 0.25 * n <= formats[f] <= 0.42 * n, formats
    for layout in "ABC":
        assert 0.25 * n <= rosters[layout] <= 0.42 * n, rosters
    payslips = Counter(choice.payslip_layout for _, choice, _, _ in documents)
    assert set(payslips) == {"A", "B", "C"}
    for case, choice, _, _ in documents:
        if choice.payslip_layout == "C":
            assert case.employee.employment_type is EmploymentType.CASUAL


def test_gaps_follow_the_design(documents):
    n = len(documents)
    needed = sum(
        any(g.needed for doc in (p, r) for g in doc.truth.gaps)
        for _, _, p, r in documents
    )
    any_gap = sum(bool(p.truth.gaps or r.truth.gaps) for _, _, p, r in documents)
    assert 0.06 * n <= needed <= 0.14 * n, needed  # about 10%
    assert any_gap > needed
    for _, choice, p, r in documents:
        for doc in (p, r):
            paths = {path: f for path, f in fields(doc.truth)}
            for gap in doc.truth.gaps:
                f = paths[gap.field]
                assert f["reason"] is Reason.GAP
                assert f["status"] is gap.shown
                assert f["text"] is not None
                # Photos are obscured; PDFs and scans leave the field out.
                want = (
                    Shown.OBSCURED if choice.format is Format.PHOTO else Shown.MISSING
                )
                assert gap.shown is want
            gap_paths = {g.field for g in doc.truth.gaps}
            for path, f in paths.items():
                if f["reason"] is Reason.GAP:
                    assert path in gap_paths


# --- The text layer ----------------------------------------------------------------


def test_every_pdf_text_layer_has_every_printed_string(documents):
    for case, _, p, r in documents:
        for doc in (p, r):
            text = pdf_text(doc.pdf)
            for path, f in fields(doc.truth):
                if f["status"] is Shown.PRINTED:
                    assert f["text"] in text, (case.case_id, doc.truth.document, path)


def test_obscured_fields_are_printed_then_covered(documents):
    photo = [
        (case, doc)
        for case, choice, p, r in documents
        if choice.format is Format.PHOTO
        for doc in (p, r)
        if doc.truth.gaps
    ]
    assert photo
    for case, doc in photo[:6]:
        text = pdf_text(doc.pdf)
        page = glare(page_image(doc.pdf, dpi=100), doc, dpi=100)
        grey = page.convert("L")
        for gap in doc.truth.gaps:
            f = dict(fields(doc.truth))[gap.field]
            assert f["text"] in text  # printed in the source PDF ...
            x0, y0, x1, y1 = doc.box_pixels(gap.field, dpi=100, height=page.height)
            region = grey.crop((x0, y0, x1, y1))
            assert region.getextrema()[0] >= 200, (
                case.case_id,
                gap.field,
            )  # ... covered


def test_glare_leaves_every_printed_field_untouched(documents):
    """The patch covers its field only: neighbours recorded as printed stay
    exactly as they were, at the dpi photos are made at."""
    from award_agent.rendering.images import PHOTO_DPI

    photo = [
        doc
        for _, choice, p, r in documents
        if choice.format is Format.PHOTO
        for doc in (p, r)
        if doc.truth.gaps
    ]
    for doc in photo:
        plain = page_image(doc.pdf, dpi=PHOTO_DPI).convert("L")
        covered = glare(page_image(doc.pdf, dpi=PHOTO_DPI), doc, dpi=PHOTO_DPI).convert(
            "L"
        )
        for path, f in fields(doc.truth):
            if f["status"] is Shown.PRINTED and path in doc.boxes:
                box = doc.box_pixels(path, dpi=PHOTO_DPI, height=plain.height)
                assert plain.crop(box).tobytes() == covered.crop(box).tobytes(), (
                    doc.truth.document,
                    path,
                )


# --- Truth reads back to agent_inputs ----------------------------------------------

MONTHS = {
    m: i
    for i, m in enumerate(
        [
            "Jan",
            "Feb",
            "Mar",
            "Apr",
            "May",
            "Jun",
            "Jul",
            "Aug",
            "Sep",
            "Oct",
            "Nov",
            "Dec",
        ],
        1,
    )
}


def read_date(text: str, period: tuple[date, date]) -> date:
    if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text):
        return date(*map(int, m.groups()))
    if m := re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", text):
        d, mo, y = map(int, m.groups())
        return date(y, mo, d)
    if m := re.fullmatch(r"(\d{1,2}) (\w{3}) (\d{4})", text):
        return date(int(m[3]), MONTHS[m[2]], int(m[1]))
    if m := re.fullmatch(r"\w{3} (\d{1,2}) (\w{3})", text):
        hits = [
            date(y, MONTHS[m[2]], int(m[1]))
            for y in {period[0].year, period[1].year}
            if period[0] <= date(y, MONTHS[m[2]], int(m[1])) <= period[1]
        ]
        assert len(hits) == 1, text
        return hits[0]
    raise AssertionError(f"unknown date {text!r}")


def read_time(text: str) -> time:
    if m := re.fullmatch(r"(\d{2}):(\d{2})", text):
        return time(int(m[1]), int(m[2]))
    if m := re.fullmatch(r"(\d{2})(\d{2})", text):
        return time(int(m[1]), int(m[2]))
    if m := re.fullmatch(r"(\d{1,2}):(\d{2}) (am|pm)", text):
        h = int(m[1]) % 12 + (12 if m[3] == "pm" else 0)
        return time(h, int(m[2]))
    raise AssertionError(f"unknown time {text!r}")


def read_money(text: str) -> Decimal:
    assert re.fullmatch(r"\$?\d{1,3}(,\d{3})*\.\d{2,4}|\$?\d+\.\d{2,4}", text), text
    return Decimal(text.replace("$", "").replace(",", ""))


def read_minutes(text: str) -> int:
    if m := re.fullmatch(r"(\d+):(\d{2})", text):
        return int(m[1]) * 60 + int(m[2])
    minutes = Decimal(text) * 60
    assert minutes == minutes.to_integral_value(), text
    return int(minutes)


def read_count(text: str) -> int:
    return int(text.removeprefix("× "))


def value(f):
    """A field as a perfect reader would have it: the printed or hidden text."""
    return f.text if f.reason is Reason.GAP or f.status is Shown.PRINTED else None


def read_payslip(truth, period):
    """Payslip lines read perfectly from the truth, loading lines merged."""
    lines = {}
    for line in truth.lines:
        qty = value(line.quantity)
        rate = read_money(value(line.rate))
        amount = read_money(value(line.amount))
        if line.component is Component.LOADING:
            base = lines[line.kind]
            lines[line.kind] = (base[0], base[1] + rate, base[2] + amount)
            continue
        q = read_count(qty) if line.kind in ADDITION_KINDS else read_minutes(qty)
        lines[line.kind] = (q, rate, amount)
    return lines, read_money(value(truth.gross))


def expected_lines(inputs):
    return {
        ln.kind: (
            ln.count if ln.kind in ADDITION_KINDS else ln.minutes,
            ln.rate,
            ln.amount,
        )
        for ln in inputs.payslip.lines
    }


def test_layout_c_extracted_perfectly_and_merged_equals_agent_inputs(documents):
    c_cases = [
        (case, p) for case, choice, p, _ in documents if choice.payslip_layout == "C"
    ]
    assert len(c_cases) >= 10
    split = 0
    for case, p in c_cases:
        inputs = agent_inputs(case)
        period = (inputs.pay_period.start, inputs.pay_period.end)
        lines, gross = read_payslip(p.truth, period)
        assert lines == expected_lines(inputs), case.case_id
        assert gross == inputs.payslip.gross
        split += any(ln.component is Component.LOADING for ln in p.truth.lines)
    assert split >= 5  # the rule is actually exercised


def test_every_truth_reads_back_to_agent_inputs(documents):
    for case, _, p, r in documents:
        inputs = agent_inputs(case)
        period = (inputs.pay_period.start, inputs.pay_period.end)
        lines, gross = read_payslip(p.truth, period)
        assert lines == expected_lines(inputs), case.case_id
        assert gross == inputs.payslip.gross
        assert read_date(value(p.truth.period_start), period) == inputs.pay_period.start
        assert read_date(value(p.truth.period_end), period) == inputs.pay_period.end
        assert len(r.truth.shifts) == len(inputs.roster)
        for printed, shift in zip(r.truth.shifts, inputs.roster, strict=True):
            assert read_date(value(printed.date), period) == shift.date
            assert read_time(value(printed.start)) == shift.start
            assert read_time(value(printed.finish)) == shift.finish
            for field, want in (
                (printed.meal_break_start, shift.meal_break_start),
                (printed.meal_break_end, shift.meal_break_end),
            ):
                got = value(field)
                assert (read_time(got) if got else None) == want
            if printed.hours_shown.status is Shown.PRINTED:
                start = datetime.combine(shift.date, shift.start)
                finish = datetime.combine(shift.date, shift.finish)
                worked = (finish - start).seconds // 60
                if shift.meal_break_start:
                    b0 = datetime.combine(shift.date, shift.meal_break_start)
                    b1 = datetime.combine(shift.date, shift.meal_break_end)
                    worked -= (b1 - b0).seconds // 60
                assert read_minutes(printed.hours_shown.text) == worked


def test_loading_rate_is_full_rate_minus_base_rate(documents, rate_book):
    for case, _, p, _ in documents:
        base = [ln for ln in p.truth.lines if ln.component is Component.BASE]
        loading = [ln for ln in p.truth.lines if ln.component is Component.LOADING]
        for b, ld in zip(base, loading, strict=False):
            full = next(
                ln for ln in agent_inputs(case).payslip.lines if ln.kind is b.kind
            )
            assert read_money(value(b.rate)) + read_money(value(ld.rate)) == full.rate
            minutes = full.minutes
            base_amount = (Decimal(minutes) * read_money(value(b.rate)) / 60).quantize(
                Decimal("0.01"), ROUND_HALF_UP
            )
            assert read_money(value(b.amount)) == base_amount
            assert ld.label.text == "Casual loading 25%"


# --- No answer anywhere ----------------------------------------------------------

ANSWER_WORDS = (
    {v.value for v in Verdict}
    | {e.value for e in ErrorType}
    | {c.value for c in CantCheckCode}
    | {"expected", "underpayment", "dollar_effect", "planted", "DEV-", "HO-"}
)


def answer_amounts(case) -> set[Decimal]:
    a = case.answer
    found = set()
    for value_ in (a.expected_gross, a.underpayment):
        if value_ is not None:
            found.add(value_)
    for e in a.planted_errors:
        found.add(e.dollar_effect)
    for s in a.shifts:
        if s.expected_pay is not None:
            found.add(s.expected_pay)
    if a.expected_payslip is not None:
        for ln in a.expected_payslip.lines:
            found |= {ln.amount, ln.rate}
    shown = {case.payslip.gross} | {
        x for ln in case.payslip.lines for x in (ln.amount, ln.rate)
    }
    return found - shown


def test_no_answer_field_in_any_sidecar_or_pdf(documents):
    for case, _, p, r in documents:
        hidden = answer_amounts(case)
        for doc in (p, r):
            sidecar = doc.truth.model_dump_json()
            text = pdf_text(doc.pdf)
            for blob in (sidecar, text):
                for word in ANSWER_WORDS:
                    assert word not in blob, (case.case_id, doc.truth.document, word)
                for tag in case.meta.tags:
                    assert tag not in blob, (case.case_id, tag)
            for path, f in fields(doc.truth):
                if f["text"] and re.search(r"rate|amount|gross", path):
                    assert read_money(f["text"]) not in hidden, (case.case_id, path)


# --- Images and the command ------------------------------------------------------


def test_images_are_reproducible(documents, rate_book, dev_cases):
    by_format = {}
    for case, choice, _, _ in documents:
        by_format.setdefault(choice.format, case)
    for fmt in (Format.SCAN, Format.PHOTO):
        case = by_format[fmt]
        inputs = agent_inputs(case)
        a = render_case(case.case_id, inputs, rate_book, RENDER_SEED)
        b = render_case(case.case_id, inputs, rate_book, RENDER_SEED)
        assert a.files == b.files
        assert set(a.files) == {
            "payslip.jpg",
            "payslip.truth.json",
            "roster.jpg",
            "roster.truth.json",
        }


def run(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )


def test_command_writes_documents_truth_and_manifest(tmp_path):
    result = run("--set", "dev", "--limit", "6", "--out", str(tmp_path))
    assert result.returncode == 0, result.stderr
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["render_seed"] == RENDER_SEED
    assert set(manifest["libraries"]) == {"reportlab", "pypdfium2", "pdfium", "pillow"}
    assert (
        manifest["source_manifest"]
        == hashlib.sha256((DEV_DIR / "manifest.json").read_bytes()).hexdigest()
    )
    assert len({name.split("/")[0] for name in manifest["files"]}) == 6
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == digest
    for case_id, entry in manifest["cases"].items():
        assert set(entry) == {"payslip_layout", "roster_layout", "format", "gaps"}
        assert case_id.startswith("DEV-")


def test_renderer_refuses_the_held_out_set(tmp_path, rate_book):
    with pytest.raises(HeldOutRefusedError):
        render_set(HELDOUT, tmp_path, RENDER_SEED, rate_book)
    with pytest.raises(HeldOutRefusedError):
        render_set(DEV_DIR, HELDOUT / "rendered", RENDER_SEED, rate_book)
    assert run("--set", "heldout").returncode != 0
    assert run("--set", "dev", "--out", str(HELDOUT / "rendered")).returncode != 0


def test_rendered_folder_is_git_ignored():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "data/synthetic/dev/rendered/" in lines
