"""Rate book: MAPD rates and additions, looked up by date.

Design: docs/design/rules-engine.md section 3.

Load once with load_rate_book() (or default_rate_book()) and pass the RateBook
in. Lookups never read files. Every rate comes from the MAPD API extract in
data/mapd_api/ (decisions 48 and 55), byte-identical to the website-download
copies scripts/extract_rates.py made; nothing here calculates a rate.
"""

import csv
from collections import defaultdict
from datetime import date, time
from decimal import Decimal
from pathlib import Path
from typing import Self

from pydantic import PrivateAttr, model_validator

from award_agent.rules.models import (
    Addition,
    AdditionKind,
    DayKind,
    EmploymentGroup,
    EmploymentType,
    Frozen,
    Level,
    Rate,
    employment_group,
)

# The 2026 MAPD export has no end date for MA000119, but rates change after the
# annual wage review. Decision 16: treat the 2026 rates as covering up to here.
MAPD_2026_COVERAGE_END = date(2027, 6, 30)

REPO_ROOT = Path(__file__).resolve().parents[3]
RATES_DIR = REPO_ROOT / "data" / "mapd_api"  # the one rates folder (decision 55)
PENALTY_RATES = RATES_DIR / "ma000119_penalty_rates_2026.csv"
ADDITIONS = RATES_DIR / "ma000119_additions_2026.csv"

RateKey = tuple[EmploymentGroup, Level, DayKind]


class RateDataError(Exception):
    """The rate data is missing, duplicated or malformed. Fix the data, not the call.

    Deliberately not a ValueError: Pydantic would wrap a ValueError raised in a
    validator into a ValidationError and hide which data problem it was.
    """


def _last_day(operative_to: date | None, coverage_end: date) -> date:
    """Last day a rate or addition applies: its own end date, capped at coverage end."""
    return min(operative_to or coverage_end, coverage_end)


def _applies(
    operative_from: date, operative_to: date | None, coverage_end: date, on: date
) -> bool:
    return operative_from <= on <= _last_day(operative_to, coverage_end)


def _overlap(a: Rate | Addition, b: Rate | Addition, coverage_end: date) -> bool:
    return a.operative_from <= _last_day(
        b.operative_to, coverage_end
    ) and b.operative_from <= _last_day(a.operative_to, coverage_end)


class RateBook(Frozen):
    """All loaded rates and additions. Checked for gaps and duplicates when built."""

    rates: tuple[Rate, ...]
    additions: tuple[Addition, ...]
    coverage_end: date

    _rates_by_key: dict[RateKey, list[Rate]] = PrivateAttr(default_factory=dict)
    _additions_by_kind: dict[AdditionKind, list[Addition]] = PrivateAttr(
        default_factory=dict
    )

    @model_validator(mode="after")
    def _check_and_index(self) -> Self:
        by_key: dict[RateKey, list[Rate]] = defaultdict(list)
        for rate in self.rates:
            by_key[(rate.employment_group, rate.level, rate.day_kind)].append(rate)

        # Duplicates: two rates for the same key whose periods overlap.
        for key, rates in by_key.items():
            for i, a in enumerate(rates):
                for b in rates[i + 1 :]:
                    if _overlap(a, b, self.coverage_end):
                        raise RateDataError(f"more than one rate for {key}: {a}, {b}")

        # Gaps: on every date a rate period starts, every key must have a rate.
        groups: tuple[EmploymentGroup, ...] = ("ft_pt", "casual")
        for start in sorted({r.operative_from for r in self.rates}):
            for group in groups:
                for level in Level:
                    for day_kind in DayKind:
                        key = (group, level, day_kind)
                        if not any(
                            _applies(
                                r.operative_from,
                                r.operative_to,
                                self.coverage_end,
                                start,
                            )
                            for r in by_key.get(key, [])
                        ):
                            raise RateDataError(f"no rate for {key} on {start}")

        by_kind: dict[AdditionKind, list[Addition]] = defaultdict(list)
        for addition in self.additions:
            by_kind[addition.kind].append(addition)
        for kind, additions in by_kind.items():
            for i, a in enumerate(additions):
                for b in additions[i + 1 :]:
                    if _overlap(a, b, self.coverage_end):
                        raise RateDataError(f"more than one {kind} addition: {a}, {b}")
        for kind in AdditionKind:
            if kind not in by_kind:
                raise RateDataError(f"no {kind} addition")

        self._rates_by_key = dict(by_key)
        self._additions_by_kind = dict(by_kind)
        return self

    def hourly_rate(
        self,
        employment_type: EmploymentType,
        level: Level,
        day_kind: DayKind,
        on: date,
    ) -> Rate | None:
        """The rate for this employee and day kind on this date, or None if no
        rate is loaded for the date (before the first operative date or after
        coverage end)."""
        key = (employment_group(employment_type), level, day_kind)
        for rate in self._rates_by_key.get(key, []):
            if _applies(rate.operative_from, rate.operative_to, self.coverage_end, on):
                return rate
        return None

    @property
    def coverage_start(self) -> date:
        """The earliest date any loaded rate applies from."""
        return min(r.operative_from for r in self.rates)

    def covers(self, on: date) -> bool:
        """Are rates loaded for this date? Load-time checks guarantee that if
        any rate applies on a date, every (group, level, day kind) does."""
        return any(
            _applies(r.operative_from, r.operative_to, self.coverage_end, on)
            for r in self.rates
        )

    def addition(self, kind: AdditionKind, on: date) -> Decimal | None:
        """The flat amount for a late-night or early-morning addition on this
        date, or None if none is loaded for the date."""
        for addition in self._additions_by_kind.get(kind, []):
            if _applies(
                addition.operative_from, addition.operative_to, self.coverage_end, on
            ):
                return addition.amount
        return None


def _optional_date(text: str) -> date | None:
    return date.fromisoformat(text) if text else None


def _read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _rate_from_row(row: dict[str, str]) -> Rate:
    return Rate(
        employment_group=row["employment_group"],
        level=Level(row["level"]),
        day_kind=DayKind(row["day_kind"]),
        hourly=Decimal(row["hourly_rate"]),
        percent=Decimal(row["percent"]),
        clause=row["clause"],
        penalty_description=row["mapd_penalty_description"],
        penalty_fixed_id=row["penalty_fixed_id"],
        version_number=row["version_number"],
        operative_from=date.fromisoformat(row["operative_from"]),
        operative_to=_optional_date(row["operative_to"]),
    )


def _addition_from_row(row: dict[str, str]) -> Addition:
    if row["days"] != "mon-fri":
        raise RateDataError(f"Unexpected days for addition: {row['days']!r}")
    return Addition(
        kind=AdditionKind(row["kind"]),
        amount=Decimal(row["amount"]),
        percent=Decimal(row["percent"]),
        clause=row["clause"],
        window_start=time.fromisoformat(row["window_start"]),
        window_end=None
        if row["window_end"] == "24:00"
        else time.fromisoformat(row["window_end"]),
        allowance_description=row["mapd_allowance"],
        wage_allowance_fixed_id=row["wage_allowance_fixed_id"],
        version_number=row["version_number"],
        operative_from=date.fromisoformat(row["operative_from"]),
        operative_to=_optional_date(row["operative_to"]),
    )


def load_rate_book(
    rates_csv: Path, additions_csv: Path, coverage_end: date
) -> RateBook:
    """Read the processed CSVs into a checked RateBook.

    Raises RateDataError if any rate or addition is missing or duplicated.
    """
    try:
        rates = tuple(_rate_from_row(row) for row in _read_rows(rates_csv))
        additions = tuple(_addition_from_row(row) for row in _read_rows(additions_csv))
    except (KeyError, ValueError) as e:
        raise RateDataError(f"Malformed rate data: {e}") from e
    return RateBook(rates=rates, additions=additions, coverage_end=coverage_end)


def default_rate_book() -> RateBook:
    """The rate book from data/mapd_api/ (decision 55)."""
    return load_rate_book(PENALTY_RATES, ADDITIONS, MAPD_2026_COVERAGE_END)
