"""The rate inventory (docs/design/app.md 5.1, decision 48): every tracked
file that contains a rate value from the two MAPD CSVs, so the list of files
derived from MAPD is complete rather than remembered."""

from pathlib import Path

import pytest

from award_agent import inventory
from award_agent.rules import rates

ROOT = Path(__file__).resolve().parents[1]
PENALTIES = rates.PENALTY_RATES
ADDITIONS = rates.ADDITIONS


@pytest.fixture(scope="module")
def values():
    return inventory.rate_values(PENALTIES, ADDITIONS)


def test_the_rate_values_are_every_amount_in_both_csvs(values):
    assert len(values) == 41  # 39 hourly rates and 2 additions
    assert {"32.13", "57.92", "4.42", "2.95"} <= set(values)
    assert "Introductory saturday (B.1.1)" in values["32.18"]
    assert "late_night (24.2)" in values["2.95"]
    assert "125" not in values  # percentages are too common to search for


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("You were paid $32.13 an hour.", {"32.13"}),
        ('{"rate": 32.13, "addition": "4.42"}', {"32.13", "4.42"}),
        ("at 32.13.", {"32.13"}),
        ("132.13 and 32.135 and 32.130", set()),
        ("version 4.42.0 and v2.95", set()),
        ("no rates here", set()),
    ],
)
def test_values_are_found_as_whole_amounts(values, text, found):
    assert inventory.find_values(text, values) == found


def make_tree(tmp_path: Path) -> list[str]:
    from reportlab.pdfgen import canvas

    (tmp_path / "docs" / "samples").mkdir(parents=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "tests" / "fixtures").mkdir(parents=True)
    (tmp_path / "src" / "plain.py").write_text("RATE = 1.5\n")
    (tmp_path / "src" / "rates.py").write_text('BASE = "32.13"\n')
    (tmp_path / "tests" / "fixtures" / "S01.json").write_text('{"rate": 32.18}')
    pdf = canvas.Canvas(str(tmp_path / "docs" / "samples" / "payslip.pdf"))
    pdf.drawString(72, 720, "Ordinary hours 8.00 at $57.92")
    pdf.save()
    (tmp_path / "docs" / "samples" / "photo.jpg").write_bytes(
        b"\xff\xd8\xff\xe0 not text"
    )
    # Tracked but never created: opening it would fail the test.
    return [
        "src/plain.py",
        "src/rates.py",
        "tests/fixtures/S01.json",
        "docs/samples/payslip.pdf",
        "docs/samples/photo.jpg",
        "evals/heldout/cases/HO-0001.json",
        "evals/heldout/manifest.json",
    ]


def test_the_scan_reads_text_and_pdfs_and_never_opens_the_heldout_set(
    tmp_path, values, monkeypatch
):
    paths = make_tree(tmp_path)
    opened = []
    real_open = Path.open

    def watch(self, *a, **k):
        opened.append(str(self))
        return real_open(self, *a, **k)

    monkeypatch.setattr(Path, "open", watch)
    found = inventory.scan(tmp_path, paths, values)
    assert found.hits == {
        "src/rates.py": {"32.13"},
        "tests/fixtures/S01.json": {"32.18"},
        "docs/samples/payslip.pdf": {"57.92"},
    }
    assert found.not_scanned == ["docs/samples/photo.jpg"]
    assert found.heldout == 2
    assert not any("heldout" in p for p in opened)


def test_the_report_groups_by_the_design_list_and_names_the_rest(tmp_path, values):
    found = inventory.scan(tmp_path, make_tree(tmp_path), values)
    lines = inventory.report(found, tracked=7)
    text = "\n".join(lines)
    assert "Tracked files: 7; with a rate value: 3" in text
    # A file outside the folders design 5.1 already lists is named.
    assert "- src/rates.py: 32.13" in text
    # One inside them is counted under its group, not named (without --all).
    assert "| tests/fixtures/ | 1 |" in text
    assert "tests/fixtures/S01.json" not in text
    assert "| docs/samples/ | 1 |" in text
    assert "Not scanned (images): 1, all in docs/samples/" in text
    assert (
        "evals/heldout/: 2 tracked files, derived by design (decision 23), not opened"
        in text
    )
    assert "HO-0001" not in text


def test_all_names_every_file(tmp_path, values):
    found = inventory.scan(tmp_path, make_tree(tmp_path), values)
    text = "\n".join(inventory.report(found, tracked=7, every_file=True))
    assert "- tests/fixtures/S01.json: 32.18" in text
    assert "- docs/samples/payslip.pdf: 57.92" in text
    assert "HO-0001" not in text


def test_the_command_lists_tracked_files_through_git(tmp_path):
    paths = make_tree(tmp_path)
    out = []
    code = inventory.main(
        [],
        root=tmp_path,
        git=lambda args: "\n".join(paths) + "\n",
        penalties=PENALTIES,
        additions=ADDITIONS,
        out=out.append,
    )
    assert code == 0
    assert any("with a rate value: 3" in line for line in out)
