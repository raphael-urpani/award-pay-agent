"""Extract MA000119 adult rates from the raw MAPD exports into small CSVs.

Reads (git-ignored, see data/SOURCES.md):
    data/raw/map-penalty-export-2026.xlsx
    data/raw/map-wage-allowance-export-2026.xlsx
Writes (committed, so CI can run without the raw files):
    data/processed/ma000119_penalty_rates_2026.csv
    data/processed/ma000119_additions_2026.csv

Only rows the engine uses are kept: adult full-time/part-time (B.1.1) and
casual (B.1.3) ordinary and penalty rates that apply (rows marked "–" are
skipped), and the cl. 24.2 late-night and early-morning additions. Values are
copied, never recalculated. Source IDs and operative dates are kept so every
rate can be traced back to its MAPD row. Anything unexpected raises an error.

Design: docs/design/rules-engine.md, sections 2 and 3.1.
Run with: uv run python scripts/extract_rates.py
"""

import csv
import sys
from decimal import Decimal
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
PROCESSED = ROOT / "data" / "processed"

PENALTY_SOURCE = RAW / "map-penalty-export-2026.xlsx"
ALLOWANCE_SOURCE = RAW / "map-wage-allowance-export-2026.xlsx"
PENALTY_TARGET = PROCESSED / "ma000119_penalty_rates_2026.csv"
ADDITIONS_TARGET = PROCESSED / "ma000119_additions_2026.csv"

AWARD_CODE = "MA000119"

EMPLOYMENT_GROUPS = {
    "B.1.1": "ft_pt",
    "B.1.3": "casual",
}

LEVELS = {
    "Introductory Level": "Introductory",
    "Level 1": "Level 1",
    "Level 2": "Level 2",
    "Level 3": "Level 3",
    "Level 4": "Level 4",
    "Level 5": "Level 5",
    "Level 6": "Level 6",
}

DAY_KINDS = {
    "Ordinary hours": "weekday",
    "Saturday": "saturday",
    "Sunday": "sunday",
    "Sunday - Introductory to Level 2": "sunday",
    "Sunday - Level 3 to 6": "sunday",
    "Public holiday": "public_holiday",
}

# Present in MAPD but deliberately not used in version 1 (design doc 2.1):
# the engine assumes no agreement to add public holiday time to annual leave.
IGNORED_DESCRIPTIONS = {
    "Public holiday - time added to annual leave by agreement",
}

ADDITIONS = {
    "Penalty—Monday to Friday—10.00 pm to midnight": ("late_night", "22:00", "24:00"),
    "Penalty—Monday to Friday—midnight to 6.00 am": ("early_morning", "00:00", "06:00"),
}

PENALTY_COLUMNS = [
    "award_code",
    "clause",
    "employment_group",
    "level",
    "day_kind",
    "hourly_rate",
    "percent",
    "mapd_classification",
    "mapd_penalty_description",
    "penalty_fixed_id",
    "version_number",
    "operative_from",
    "operative_to",
]

ADDITION_COLUMNS = [
    "award_code",
    "clause",
    "kind",
    "amount",
    "percent",
    "days",
    "window_start",
    "window_end",
    "payment_frequency",
    "mapd_allowance",
    "wage_allowance_fixed_id",
    "version_number",
    "operative_from",
    "operative_to",
]


def money(text: str) -> str:
    """'67.7' -> '67.70'. Refuses anything that is not exactly a whole cent."""
    value = Decimal(text)
    cents = value.quantize(Decimal("0.01"))
    if cents != value:
        raise ValueError(f"Not a whole number of cents: {text!r}")
    return str(cents)


def number(text: str) -> str:
    """'125.0' -> '125', '0.5' -> '0.5'. Drops trailing zeros, never the value."""
    return format(Decimal(text).normalize(), "f")


def iso_date(text: str | None) -> str:
    """'2026-07-01 00:00:00' -> '2026-07-01'; blank -> ''."""
    if text is None or pd.isna(text) or not str(text).strip():
        return ""
    return pd.Timestamp(text).date().isoformat()


def read_award_rows(path: Path) -> pd.DataFrame:
    # Read everything as text so Excel floats are never rounded on the way in.
    df = pd.read_excel(path, dtype=str)
    return df[(df["awardCode"] == AWARD_CODE) & (df["isHeading"] == "0")]


def penalty_rows(path: Path) -> list[dict[str, str]]:
    df = read_award_rows(path)
    df = df[df["clauses"].isin(EMPLOYMENT_GROUPS)]
    rows = []
    for _, r in df.iterrows():
        description = r["penaltyDescription"]
        if description in IGNORED_DESCRIPTIONS:
            continue
        if pd.isna(r["penaltyCalculatedValue"]):
            # MAPD marks rows that do not apply with "–" and no value.
            if r["penaltyText"] != "–":
                raise ValueError(f"Blank rate not marked '–': {r.to_dict()}")
            continue
        if description not in DAY_KINDS:
            raise ValueError(f"Unknown penalty description: {description!r}")
        if r["classification"] not in LEVELS:
            raise ValueError(f"Unknown classification: {r['classification']!r}")
        rows.append(
            {
                "award_code": AWARD_CODE,
                "clause": r["clauses"],
                "employment_group": EMPLOYMENT_GROUPS[r["clauses"]],
                "level": LEVELS[r["classification"]],
                "day_kind": DAY_KINDS[description],
                "hourly_rate": money(r["penaltyCalculatedValue"]),
                "percent": number(r["rate"]),
                "mapd_classification": r["classification"],
                "mapd_penalty_description": description,
                "penalty_fixed_id": r["penaltyFixedID"],
                "version_number": r["versionNumber"],
                "operative_from": iso_date(r["operativeFrom"]),
                "operative_to": iso_date(r["operativeTo"]),
            }
        )
    rows.sort(key=lambda x: (x["clause"], x["level"], x["day_kind"]))
    return rows


def addition_rows(path: Path) -> list[dict[str, str]]:
    df = read_award_rows(path)
    df = df[df["allowance"].isin(ADDITIONS)]
    rows = []
    for _, r in df.iterrows():
        kind, start, end = ADDITIONS[r["allowance"]]
        rows.append(
            {
                "award_code": AWARD_CODE,
                "clause": r["clauses"],
                "kind": kind,
                "amount": money(r["allowanceAmount"]),
                "percent": number(r["rate"]),
                "days": "mon-fri",
                "window_start": start,
                "window_end": end,
                "payment_frequency": r["paymentFrequency"],
                "mapd_allowance": r["allowance"],
                "wage_allowance_fixed_id": r["wageAllowanceFixedID"],
                "version_number": r["versionNumber"],
                "operative_from": iso_date(r["operativeFrom"]),
                "operative_to": iso_date(r["operativeTo"]),
            }
        )
    if sorted(x["kind"] for x in rows) != ["early_morning", "late_night"]:
        raise ValueError(f"Expected one row per addition, got {len(rows)}")
    rows.sort(key=lambda x: x["kind"])
    return rows


def write_csv(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def extract(
    penalty_source: Path = PENALTY_SOURCE,
    allowance_source: Path = ALLOWANCE_SOURCE,
    penalty_target: Path = PENALTY_TARGET,
    additions_target: Path = ADDITIONS_TARGET,
) -> tuple[int, int]:
    penalties = penalty_rows(penalty_source)
    additions = addition_rows(allowance_source)
    write_csv(penalty_target, PENALTY_COLUMNS, penalties)
    write_csv(additions_target, ADDITION_COLUMNS, additions)
    return len(penalties), len(additions)


def main() -> int:
    n_penalties, n_additions = extract()
    print(f"Wrote {n_penalties} rates to {PENALTY_TARGET.relative_to(ROOT)}")
    print(f"Wrote {n_additions} additions to {ADDITIONS_TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
