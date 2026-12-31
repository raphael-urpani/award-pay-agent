"""Award clauses, from data/award_clauses.csv only (agent design 3.3;
decision 37). The LLM never supplies a clause: every clause an explanation
may cite is attached to a line or a reason here, by code."""

import csv
import re
from datetime import date
from functools import cache
from pathlib import Path

from award_agent.rules.models import CantCheckCode, EmploymentType, Frozen, Rate
from award_agent.synthetic.models import ADDITION_KINDS, LineKind

REPO_ROOT = Path(__file__).resolve().parents[3]
CLAUSES_CSV = REPO_ROOT / "data" / "award_clauses.csv"

# Tables named in the award text, and the clause that sets them out.
TABLES = {"3": "18.1", "8": "24.2"}


class Clause(Frozen):
    clause: str
    title: str
    quote: str  # a short quote, checked against the award PDF
    page: int  # page of data/raw/ma000119.pdf
    source: str
    checked_on: date


@cache
def load_clauses(path: Path = CLAUSES_CSV) -> dict[str, Clause]:
    with path.open(newline="", encoding="utf-8") as f:
        return {row["clause"]: Clause.model_validate(row) for row in csv.DictReader(f)}


def cite(clause: str) -> str:
    """One citation style: "cl. 24.2", "cl. 24.4(b)", "Schedule B.1.3"."""
    return f"Schedule {clause}" if clause[0].isalpha() else f"cl. {clause}"


def _known(*clauses: str) -> tuple[str, ...]:
    table = load_clauses()
    for c in clauses:
        if c not in table:
            raise KeyError(f"clause {c} is not in {CLAUSES_CSV.name}")
    return clauses


def line_clauses(
    kind: LineKind, employment_type: EmploymentType, rate: Rate | None
) -> tuple[str, ...]:
    """Clauses for one payslip line: the award clause for what the line pays,
    and the MAPD rate's own clause field (B.1.1 or B.1.3)."""
    if kind in ADDITION_KINDS:
        return _known("24.2")
    mapd = (rate.clause,) if rate is not None else ()
    if kind is LineKind.ORDINARY:
        casual = ("11.1",) if employment_type is EmploymentType.CASUAL else ()
        return _known("18.1", *casual, *mapd)
    return _known("24.2", *mapd)


MINIMUM_CLAUSE = re.compile(r"cl\. (11\.3|24\.4\([ab]\))")


def reason_clauses(code: CantCheckCode, engine_message: str = "") -> tuple[str, ...]:
    """Clauses for a can't-check reason (decisions 19 and 25)."""
    if code is CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED:
        return _known("24.2", "24.3")
    if code is CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED:
        return _known(*dict.fromkeys(MINIMUM_CLAUSE.findall(engine_message)))
    if code is CantCheckCode.MONTHLY_PAY_PERIOD:
        return _known("19.1")
    return ()
