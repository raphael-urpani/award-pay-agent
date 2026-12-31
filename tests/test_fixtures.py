"""Data-integrity checks for the hand-worked shifts answer key.

These check the fixture itself, not the rules engine: if one fails, the
answer key has a mistake. Money uses Decimal, never float.
"""

import csv
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

FIXTURE = Path(__file__).parent / "fixtures" / "hand_worked_shifts.csv"
CENT = Decimal("0.01")


def load_rows() -> list[dict[str, str]]:
    with FIXTURE.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


ROWS = load_rows()
CALCULATE_ROWS = [r for r in ROWS if r["expected_result"] == "calculate"]
CANT_CHECK_ROWS = [r for r in ROWS if r["expected_result"] == "cant_check"]


def money(text: str) -> Decimal:
    """Blank means zero."""
    return Decimal(text) if text else Decimal(0)


def row_id(row: dict[str, str]) -> str:
    return row["id"]


def test_twenty_two_rows_with_unique_ids():
    ids = [r["id"] for r in ROWS]
    assert len(ids) == 22
    assert len(set(ids)) == len(ids)


def test_expected_result_values():
    assert {r["expected_result"] for r in ROWS} <= {"calculate", "cant_check"}
    # S20: before the loaded rates. S22: under the casual minimum (decision 25).
    assert [r["id"] for r in CANT_CHECK_ROWS] == ["S20", "S22"]


@pytest.mark.parametrize("row", ROWS, ids=row_id)
def test_date_and_times_are_valid(row):
    date.fromisoformat(row["date"])
    datetime.strptime(row["start"], "%H:%M")
    datetime.strptime(row["finish"], "%H:%M")


@pytest.mark.parametrize("row", CALCULATE_ROWS, ids=row_id)
def test_hours_add_up_to_shift_length(row):
    start = datetime.strptime(row["start"], "%H:%M")
    finish = datetime.strptime(row["finish"], "%H:%M")
    if finish <= start:  # shift crosses midnight
        finish += timedelta(days=1)
    shift_hours = Decimal((finish - start).seconds) / 3600
    paid_hours = sum(money(row[f"hours_{i}"]) for i in (1, 2, 3))
    assert paid_hours == shift_hours


@pytest.mark.parametrize("row", CALCULATE_ROWS, ids=row_id)
def test_expected_pay_matches_breakdown(row):
    total = sum(money(row[f"hours_{i}"]) * money(row[f"rate_{i}"]) for i in (1, 2, 3))
    total += money(row["flat_additions"])
    # Round half up at the end (docs/decisions.md: rounding entry).
    assert total.quantize(CENT, rounding=ROUND_HALF_UP) == Decimal(row["expected_pay"])


@pytest.mark.parametrize("row", CANT_CHECK_ROWS, ids=row_id)
def test_cant_check_row_has_no_expected_pay(row):
    assert row["expected_pay"] == ""
