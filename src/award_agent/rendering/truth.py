"""The rendering truth: exactly what each document shows (extraction design 2.4).

Every field records the string printed, or that it was left out or covered.
A deliberate gap keeps the string that would have been printed, so the eval
knows what a perfect reader should have reported (or abstained on).
"""

from enum import StrEnum
from typing import Literal, Self

from pydantic import model_validator

from award_agent.rendering.choose import Format
from award_agent.rules.models import Frozen
from award_agent.synthetic.models import LineKind


class Shown(StrEnum):
    PRINTED = "printed"
    MISSING = "missing"  # not on the document
    OBSCURED = "obscured"  # printed, then covered (photos only)


class Reason(StrEnum):
    LAYOUT = "layout"  # this layout doesn't print the field
    ABSENT = "absent"  # there is no such value (e.g. a shift with no break)
    GAP = "gap"  # left out or covered on purpose (design 2.3)


class Printed(Frozen):
    status: Shown
    text: str | None = None
    reason: Reason | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.status is Shown.PRINTED and (
            self.text is None or self.reason is not None
        ):
            raise ValueError("a printed field has text and no reason")
        if self.status is not Shown.PRINTED and self.reason is None:
            raise ValueError("a field that isn't printed needs a reason")
        if self.reason is Reason.GAP and self.text is None:
            raise ValueError("a gap keeps the text that would have been printed")
        if self.reason in (Reason.LAYOUT, Reason.ABSENT) and (
            self.text is not None or self.status is not Shown.MISSING
        ):
            raise ValueError("a field the layout doesn't print has no text")
        return self


def printed(text: str) -> Printed:
    return Printed(status=Shown.PRINTED, text=text)


def not_in_layout() -> Printed:
    return Printed(status=Shown.MISSING, reason=Reason.LAYOUT)


def absent() -> Printed:
    return Printed(status=Shown.MISSING, reason=Reason.ABSENT)


class Component(StrEnum):
    FULL = "full"  # the line at its full rate
    BASE = "base"  # layout C: ordinary hours at the base rate
    LOADING = "loading"  # layout C: the casual loading on the base line


class TruthLine(Frozen):
    kind: LineKind
    component: Component = Component.FULL
    label: Printed
    quantity: Printed
    rate: Printed
    amount: Printed


class Gap(Frozen):
    field: str  # a path such as "lines[1].rate" or "shifts[0].finish"
    needed: bool
    shown: Shown


class PayslipTruth(Frozen):
    document: Literal["payslip"] = "payslip"
    layout: Literal["A", "B", "C"]
    format: Format
    employer_code: Printed
    employee_code: Printed
    classification: Printed
    period_start: Printed
    period_end: Printed
    pay_date: Printed
    frequency: Printed
    lines: tuple[TruthLine, ...]
    gross: Printed
    gaps: tuple[Gap, ...] = ()


class TruthShift(Frozen):
    date: Printed
    start: Printed
    finish: Printed
    meal_break_start: Printed
    meal_break_end: Printed
    hours_shown: Printed


class RosterTruth(Frozen):
    document: Literal["roster"] = "roster"
    layout: Literal["A", "B", "C"]
    format: Format
    employee_code: Printed
    classification: Printed
    period_start: Printed
    period_end: Printed
    shifts: tuple[TruthShift, ...]
    gaps: tuple[Gap, ...] = ()
