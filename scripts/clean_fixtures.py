"""Convert the hand-worked shifts export into a clean test fixture.

Reads the spreadsheet export in tests/fixtures/raw/ and writes
tests/fixtures/hand_worked_shifts.csv. Only formats change (dates, times,
money, labels); values are never altered. Unknown formats raise an error.

Run with: uv run python scripts/clean_fixtures.py
"""

import csv
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = (
    ROOT
    / "tests/fixtures/raw/Hand-worked shifts Restaurant Award test cases - Shifts.csv"
)
TARGET = ROOT / "tests/fixtures/hand_worked_shifts.csv"

COLUMNS = [
    "id",
    "date",
    "start",
    "finish",
    "employment_type",
    "level",
    "expected_result",
    "hours_1",
    "rate_1",
    "hours_2",
    "rate_2",
    "hours_3",
    "rate_3",
    "flat_additions",
    "expected_pay",
]

EMPLOYMENT_TYPES = {
    "full-time": "full_time",
    "part-time": "part_time",
    "casual": "casual",
}

EXPECTED_RESULTS = {
    "calculate pay": "calculate",
    "can't check": "cant_check",
}

# Source column for each numeric output column.
NUMBER_COLUMNS = {
    "hours_1": "Hours at rate 1",
    "rate_1": "Rate 1 ($/hr)",
    "hours_2": "Hours at rate 2",
    "rate_2": "Rate 2 ($/hr)",
    "hours_3": "Hours at rate 3",
    "rate_3": "Rate 3 ($/hr)",
    "flat_additions": "Flat additions ($): late night / early morning",
    "expected_pay": "Expected pay ($)",
}


def clean_date(text: str, day_name: str) -> str:
    """'4 Aug 2026', '25 Sept 2026' or '28 June 2026' -> '2026-08-04'."""
    text = text.strip().replace("Sept ", "Sep ")
    for fmt in ("%d %b %Y", "%d %B %Y"):
        try:
            parsed = datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        if parsed.strftime("%A") != day_name.strip():
            raise ValueError(
                f"{text!r} is a {parsed:%A}, but the export says {day_name!r}"
            )
        return parsed.isoformat()
    raise ValueError(f"Unrecognised date: {text!r}")


def clean_time(text: str) -> str:
    """'9:00' or '09:00' -> '09:00'."""
    return datetime.strptime(text.strip(), "%H:%M").strftime("%H:%M")


def clean_number(text: str) -> str:
    """'$27.08' -> '27.08'; blank -> ''. The digits are kept exactly as written."""
    text = text.strip().replace("$", "").replace(",", "")
    if not text:
        return ""
    try:
        Decimal(text)
    except InvalidOperation:
        raise ValueError(f"Not a number: {text!r}") from None
    return text


def clean_label(text: str, mapping: dict[str, str]) -> str:
    key = text.strip().lower().replace("’", "'")
    if key not in mapping:
        raise ValueError(f"Unexpected value {text!r}; expected one of {list(mapping)}")
    return mapping[key]


def clean_row(row: dict[str, str]) -> dict[str, str]:
    out = {
        "id": row["ID"].strip(),
        "date": clean_date(row["Date"], row["Day"]),
        "start": clean_time(row["Start"]),
        "finish": clean_time(row["Finish"]),
        "employment_type": clean_label(row["Employment type"], EMPLOYMENT_TYPES),
        "level": row["Level"].strip(),
        "expected_result": clean_label(row["Expected result"], EXPECTED_RESULTS),
    }
    for column, source in NUMBER_COLUMNS.items():
        out[column] = clean_number(row[source])
    return out


def main() -> int:
    # utf-8-sig drops the byte-order mark that spreadsheet exports add.
    with SOURCE.open(newline="", encoding="utf-8-sig") as f:
        rows = [clean_row(row) for row in csv.DictReader(f)]
    with TARGET.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {len(rows)} rows to {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
