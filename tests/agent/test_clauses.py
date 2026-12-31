"""data/award_clauses.csv: the only source of clauses (agent design 3.3)."""

from pathlib import Path

import pytest

from award_agent.agent.clauses import CLAUSES_CSV, cite, load_clauses

ROOT = Path(__file__).resolve().parents[2]
AWARD_PDF = ROOT / "data" / "raw" / "ma000119.pdf"
EXPECTED = {
    "11.1",
    "11.3",
    "18.1",
    "19.1",
    "24.2",
    "24.3",
    "24.4(a)",
    "24.4(b)",
    "B.1.1",
    "B.1.3",
}


def test_the_table_has_the_section_3_3_clauses():
    clauses = load_clauses()
    assert set(clauses) == EXPECTED
    for c in clauses.values():
        assert c.title and c.quote and c.page > 0
        assert str(c.checked_on) == (
            "2026-12-23" if c.clause == "19.1" else "2026-12-22"
        )


def test_clauses_are_cited_in_one_style():
    assert cite("24.2") == "cl. 24.2"
    assert cite("24.4(b)") == "cl. 24.4(b)"
    assert cite("B.1.3") == "Schedule B.1.3"


def test_the_table_is_recorded_in_sources():
    sources = (ROOT / "data" / "SOURCES.md").read_text(encoding="utf-8")
    assert f"`{CLAUSES_CSV.relative_to(ROOT).as_posix()}`" in sources


def _page_text(page: int) -> str:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(AWARD_PDF)
    return " ".join(doc[page - 1].get_textpage().get_text_range().split())


@pytest.mark.skipif(
    not AWARD_PDF.exists(), reason="data/raw/ is not here (git-ignored)"
)
@pytest.mark.parametrize("clause", sorted(EXPECTED))
def test_each_quote_is_in_the_award_on_its_page(clause):
    c = load_clauses()[clause]
    assert " ".join(c.quote.split()) in _page_text(c.page), clause
