"""Layout, format and gap choices for a case (extraction design 2.1-2.3).

Every choice comes from sha256(case_id + render seed), so the case files and
the dev manifest don't change and the same inputs always give the same
documents. Payslip layout C (a separate casual loading line) only suits
casual employees; others fall back to A or B, chosen from the same hash.
"""

import hashlib
from dataclasses import dataclass
from enum import StrEnum

from award_agent.rules.models import EmploymentType

RENDER_SEED = 20261219

NEEDED_GAP_PERCENT = 10  # a gap in a field the verdict needs (design 2.3)
MINOR_GAP_PERCENT = 35  # a gap in a field it doesn't need


class Format(StrEnum):
    PDF = "pdf"  # PDF with a text layer
    SCAN = "scan"  # scanned-looking image
    PHOTO = "photo"  # phone photo


class GapField(StrEnum):
    # Needed: the verdict can't be worked out without them.
    SHIFT_FINISH = "shift_finish"
    LINE_RATE = "line_rate"
    LINE_AMOUNT = "line_amount"
    GROSS = "gross"
    # Not needed.
    PAY_DATE = "pay_date"
    PAYSLIP_EMPLOYEE_CODE = "payslip_employee_code"
    ROSTER_EMPLOYEE_CODE = "roster_employee_code"
    ROSTER_CLASSIFICATION = "roster_classification"


NEEDED_FIELDS = (
    GapField.SHIFT_FINISH,
    GapField.LINE_RATE,
    GapField.LINE_AMOUNT,
    GapField.GROSS,
)
MINOR_FIELDS = (
    GapField.PAY_DATE,
    GapField.PAYSLIP_EMPLOYEE_CODE,
    GapField.ROSTER_EMPLOYEE_CODE,
    GapField.ROSTER_CLASSIFICATION,
)


@dataclass(frozen=True)
class GapPick:
    field: GapField
    index: int  # which shift or line, taken modulo how many there are

    @property
    def needed(self) -> bool:
        return self.field in NEEDED_FIELDS


@dataclass(frozen=True)
class Choice:
    payslip_layout: str  # "A", "B" or "C"
    roster_layout: str
    format: Format
    gap: GapPick | None
    image_seed: int


def choose(case_id: str, employment_type: EmploymentType, seed: int) -> Choice:
    h = hashlib.sha256(f"{case_id}:{seed}".encode()).digest()
    payslip = "ABC"[h[0] % 3]
    if payslip == "C" and employment_type is not EmploymentType.CASUAL:
        payslip = "AB"[h[3] % 2]
    roll = int.from_bytes(h[4:6], "big") % 100
    gap = None
    if roll < NEEDED_GAP_PERCENT:
        gap = GapPick(NEEDED_FIELDS[h[6] % len(NEEDED_FIELDS)], h[7])
    elif roll < NEEDED_GAP_PERCENT + MINOR_GAP_PERCENT:
        gap = GapPick(MINOR_FIELDS[h[6] % len(MINOR_FIELDS)], h[7])
    return Choice(
        payslip_layout=payslip,
        roster_layout="ABC"[h[1] % 3],
        format=list(Format)[h[2] % 3],
        gap=gap,
        image_seed=int.from_bytes(h[8:16], "big"),
    )
