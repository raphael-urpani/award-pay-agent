"""Hand labels for the judge (design 6.1; decision 40): pick 40 of the 60
judged explanations, write them to a CSV with blank label columns, and
compute judge-versus-human agreement per criterion and overall. The judge is
trusted on a criterion only at 85% agreement or more."""

import csv

import pytest

from award_agent.evals.judge import CRITERIA
from award_agent.evals.labels import (
    THRESHOLD,
    JudgeItem,
    agreement,
    pick_for_labels,
    read_labels,
    write_label_csv,
)


def _items():
    """30 cases, an agent and a baseline explanation each, across verdicts and
    formats; two agent explanations used the template fallback."""
    out = []
    outcomes = ["correct"] * 10 + ["underpaid"] * 17 + ["cant_check"] * 3
    formats = ["pdf", "scan", "photo"]
    for n, outcome in enumerate(outcomes):
        cid = f"DEV-{n + 1:04d}"
        for writer in ("agent", "baseline"):
            out.append(
                JudgeItem(
                    case_id=cid,
                    writer=writer,
                    outcome=outcome,
                    format=formats[n % 3],
                    fallback_used=writer == "agent" and n in (25, 28),
                    text=f"{writer} explanation of {cid}",
                )
            )
    return out


def test_forty_are_picked_twenty_of_each_writer_for_the_same_cases():
    picked = pick_for_labels(_items())
    assert len(picked) == 40
    agent = [i for i in picked if i.writer == "agent"]
    baseline = [i for i in picked if i.writer == "baseline"]
    assert len(agent) == len(baseline) == 20
    assert {i.case_id for i in agent} == {i.case_id for i in baseline}


def test_the_pick_includes_every_template_fallback():
    picked = pick_for_labels(_items())
    assert {"DEV-0026", "DEV-0029"} <= {i.case_id for i in picked}


def test_the_pick_covers_every_verdict_and_format_and_is_repeatable():
    picked = pick_for_labels(_items())
    assert {i.outcome for i in picked} == {"correct", "underpaid", "cant_check"}
    assert {i.format for i in picked} == {"pdf", "scan", "photo"}
    assert picked == pick_for_labels(list(reversed(_items())))


def test_the_csv_has_blank_label_columns_and_hides_the_writer(tmp_path):
    path = tmp_path / "explanations.csv"
    key = tmp_path / "explanations-key.csv"
    picked = pick_for_labels(_items())
    write_label_csv(path, key, picked, results={})
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 40
    assert all(row[c] == "" for row in rows for c in CRITERIA)
    assert "writer" not in rows[0] and "notes" in rows[0]
    assert all(row["explanation"] for row in rows)
    with key.open(newline="", encoding="utf-8") as f:
        keyed = list(csv.DictReader(f))
    assert {(r["case_id"], r["writer"]) for r in keyed} == {
        (i.case_id, i.writer) for i in picked
    }


def test_a_csv_with_labels_is_never_overwritten(tmp_path):
    path = tmp_path / "explanations.csv"
    key = tmp_path / "explanations-key.csv"
    picked = pick_for_labels(_items())
    write_label_csv(path, key, picked, results={})
    _fill(path, rows=1)
    with pytest.raises(FileExistsError):
        write_label_csv(path, key, picked, results={})


def _fill(path, *, rows: int, first_clear: str = "pass") -> None:
    """Label the first `rows` explanations "pass" on every criterion."""
    with path.open(newline="", encoding="utf-8") as f:
        table = list(csv.DictReader(f))
    for row in table[:rows]:
        for c in CRITERIA:
            row[c] = "pass"
    table[0]["clear"] = first_clear
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(table[0]))
        writer.writeheader()
        writer.writerows(table)


def _labels(rows):
    """{(case_id, writer): {criterion: bool}} from a compact table."""
    return {
        (cid, writer): dict(zip(CRITERIA, values, strict=True))
        for cid, writer, values in rows
    }


T, F = True, False
HUMAN = _labels(
    [
        ("DEV-0001", "agent", (T, T, T, T, T, T)),
        ("DEV-0001", "baseline", (T, F, T, F, T, F)),
        ("DEV-0002", "agent", (T, T, T, T, T, T)),
        ("DEV-0002", "baseline", (F, F, T, T, T, F)),
    ]
)
JUDGE = _labels(
    [
        ("DEV-0001", "agent", (T, T, T, T, T, T)),
        ("DEV-0001", "baseline", (T, T, T, F, T, F)),  # correct: disagrees
        ("DEV-0002", "agent", (T, T, F, T, T, T)),  # clear: disagrees
        ("DEV-0002", "baseline", (F, T, T, T, T, T)),  # correct, right_place
    ]
)


def test_agreement_per_criterion_and_overall():
    report = agreement(HUMAN, JUDGE)
    shares = {c.criterion: c.share for c in report.criteria}
    assert shares == {
        "complete": 1.0,
        "correct": 0.5,
        "clear": 0.75,
        "cites": 1.0,
        "no_extra_claims": 1.0,
        "right_place": 0.75,
    }
    assert report.labelled == 4
    assert report.overall == pytest.approx(20 / 24)  # 20 of 24 labels agree


def test_below_85_percent_the_judges_scores_are_not_valid():
    assert THRESHOLD == 0.85
    report = agreement(HUMAN, JUDGE)
    valid = {c.criterion: c.valid for c in report.criteria}
    assert valid == {
        "complete": True,
        "correct": False,
        "clear": False,
        "cites": True,
        "no_extra_claims": True,
        "right_place": False,
    }
    assert report.overall_valid is False
    lines = report.text().splitlines()
    for criterion in CRITERIA:
        (line,) = [ln for ln in lines if ln.startswith(f"- {criterion}:")]
        assert ("not valid" in line) is (not valid[criterion]), line
    assert any("overall" in ln.lower() and "not valid" in ln for ln in lines)


def test_at_full_agreement_everything_is_valid():
    report = agreement(HUMAN, HUMAN)
    assert all(c.valid for c in report.criteria) and report.overall_valid
    assert "not valid" not in report.text()


def test_blank_labels_are_left_out_and_reported(tmp_path):
    path = tmp_path / "explanations.csv"
    key = tmp_path / "explanations-key.csv"
    items = pick_for_labels(_items())
    write_label_csv(path, key, items, results={})
    _fill(path, rows=3, first_clear="fail")
    labels = read_labels(path, key)
    assert len(labels) == 3
    assert next(iter(labels.values()))["clear"] is False
    judge = {k: {c: True for c in CRITERIA} for k in labels}
    report = agreement(labels, judge)
    assert report.labelled == 3
    assert "3 of 40" in report.text(expected=40)
