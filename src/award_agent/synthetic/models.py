"""Synthetic case models (docs/design/synthetic-data.md section 1).

A case is one employee, one pay period, the shifts they worked (the roster,
which is ground truth), the payslip they were given, and the known answer.

All models are frozen. Money is always Decimal, and Pydantic writes Decimal
to JSON as a string ("121.58"), never a float.
"""

from datetime import date, time, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from award_agent.rate_change import first_full_from_period
from award_agent.rules.models import (
    AdditionLine,
    CantCheckCode,
    EmploymentType,
    Frozen,
    Level,
    PayLine,
    ResultStatus,
    Shift,
)

GENERATOR_VERSION = "0.2.0"  # 0.2.0: decision 45

CASE_ID = r"^[A-Z]{2,4}-\d{4}$"
CENT = Decimal("0.01")


def _is_cents(amount: Decimal) -> bool:
    return amount == amount.quantize(CENT)


# --- Who and when ------------------------------------------------------------


class Employee(Frozen):
    code: str = Field(pattern=r"^EMP-\d{4}$")  # a code, never a name (section 8)
    employment_type: EmploymentType
    level: Level

    @property
    def classification(self) -> str:
        return f"{self.employment_type.value} {self.level.value}"


class Employer(Frozen):
    code: str = Field(pattern=r"^ER-\d{2}$")
    name: str = Field(pattern=r"^Synthetic Restaurant \d{2}$")  # no real names


class Frequency(StrEnum):
    WEEKLY = "weekly"
    FORTNIGHTLY = "fortnightly"


PERIOD_DAYS = {Frequency.WEEKLY: 7, Frequency.FORTNIGHTLY: 14}


class PayPeriod(Frozen):
    start: date
    end: date  # inclusive
    frequency: Frequency
    pay_date: date
    first_full_pay_period_start: date | None = None  # decision 20

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.end - self.start).days + 1 != PERIOD_DAYS[self.frequency]:
            raise ValueError(
                f"a {self.frequency.value} pay period has the wrong length"
            )
        if self.pay_date < self.end:
            raise ValueError("pay_date must be on or after the end of the pay period")
        return self

    @property
    def weeks(self) -> tuple[tuple[date, date], ...]:
        """Seven-day blocks from the period start, (first day, last day)."""
        return tuple(
            (self.start + timedelta(days=7 * n), self.start + timedelta(days=7 * n + 6))
            for n in range(PERIOD_DAYS[self.frequency] // 7)
        )


class RosterShift(Frozen):
    """One shift actually worked, with its unpaid meal break if any (option B)."""

    shift_id: str = Field(pattern=r"^[A-Z]{2,4}-\d{4}-S\d{2}$")
    date: date
    start: time
    finish: time
    meal_break_start: time | None = None
    meal_break_end: time | None = None

    def to_shift(self, employee: Employee, pay_period: PayPeriod) -> Shift:
        """The engine's Shift for this roster shift (validates the times)."""
        return Shift(
            id=self.shift_id,
            date=self.date,
            start=self.start,
            finish=self.finish,
            meal_break_start=self.meal_break_start,
            meal_break_end=self.meal_break_end,
            employment_type=employee.employment_type,
            level=employee.level,
            first_full_pay_period_start=_first_full(pay_period),
        )


def _first_full(pay_period: PayPeriod) -> date | None:
    """The case's own first full pay period start, else the one its period
    dates settle (decision 45)."""
    if pay_period.first_full_pay_period_start is not None:
        return pay_period.first_full_pay_period_start
    return first_full_from_period(
        pay_period.start, pay_period.end, pay_period.frequency
    )


class Roster(Frozen):
    shifts: tuple[RosterShift, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        ids = [s.shift_id for s in self.shifts]
        if len(set(ids)) != len(ids):
            raise ValueError("shift ids must be unique")
        if ids != sorted(ids):
            raise ValueError("shifts must be in shift id order")
        return self


# --- The payslip (section 4) ---------------------------------------------------


class LineKind(StrEnum):
    ORDINARY = "ordinary"
    SATURDAY = "saturday"
    SUNDAY = "sunday"
    PUBLIC_HOLIDAY = "public_holiday"
    LATE_NIGHT = "late_night"
    EARLY_MORNING = "early_morning"


LINE_ORDER = tuple(LineKind)
HOUR_KINDS = (
    LineKind.ORDINARY,
    LineKind.SATURDAY,
    LineKind.SUNDAY,
    LineKind.PUBLIC_HOLIDAY,
)
ADDITION_KINDS = (LineKind.LATE_NIGHT, LineKind.EARLY_MORNING)


class PayslipLine(Frozen):
    """Hours lines carry minutes and an hourly rate; addition lines carry a
    count and an amount each. The amount is rounded once, to the cent."""

    kind: LineKind
    minutes: int | None = Field(default=None, gt=0)
    count: int | None = Field(default=None, gt=0)
    rate: Decimal  # hourly rate, or amount each for an addition
    amount: Decimal

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.kind in HOUR_KINDS and (self.minutes is None or self.count is not None):
            raise ValueError(f"a {self.kind.value} line has minutes, not a count")
        if self.kind in ADDITION_KINDS and (
            self.count is None or self.minutes is not None
        ):
            raise ValueError(f"a {self.kind.value} line has a count, not minutes")
        if not _is_cents(self.amount):
            raise ValueError("a line amount must be whole cents")
        return self

    @property
    def hours(self) -> Decimal:
        if self.minutes is None:
            raise ValueError("an addition line has no hours")
        return Decimal(self.minutes) / 60


class Payslip(Frozen):
    period_start: date
    period_end: date
    pay_date: date
    employee_code: str
    classification: str
    employer_code: str
    lines: tuple[PayslipLine, ...]
    gross: Decimal

    @model_validator(mode="after")
    def _check(self) -> Self:
        kinds = [ln.kind for ln in self.lines]
        if kinds != sorted(set(kinds), key=LINE_ORDER.index):
            raise ValueError("payslip lines must be unique and in the standard order")
        if self.gross != sum((ln.amount for ln in self.lines), Decimal("0.00")):
            raise ValueError("gross must equal the sum of the line amounts")
        return self

    def line(self, kind: LineKind) -> PayslipLine | None:
        return next((ln for ln in self.lines if ln.kind is kind), None)


# --- Errors and the answer (sections 1 and 2) ------------------------------------


class ErrorType(StrEnum):
    WEEKEND_AT_ORDINARY = "weekend_at_ordinary"
    WRONG_LEVEL = "wrong_level"
    CASUAL_LOADING_MISSING = "casual_loading_missing"
    PUBLIC_HOLIDAY_AS_ORDINARY = "public_holiday_as_ordinary"
    ADDITION_MISSING = "addition_missing"
    HOURS_UNDERPAID = "hours_underpaid"


class PlantedError(Frozen):
    error_type: ErrorType
    shift_ids: tuple[str, ...] = Field(min_length=1)
    payslip_lines: tuple[LineKind, ...] = Field(min_length=1)
    dollar_effect: Decimal = Field(gt=0)  # how much less was paid

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not _is_cents(self.dollar_effect):
            raise ValueError("dollar_effect must be whole cents")
        return self


class Verdict(StrEnum):
    CORRECT = "correct"
    UNDERPAID = "underpaid"
    CANT_CHECK = "cant_check"


class ShiftAnswer(Frozen):
    """The engine's result for one roster shift, copied for explanations."""

    shift_id: str
    status: ResultStatus
    expected_pay: Decimal | None  # check_shift total; None if can't check
    reasons: tuple[CantCheckCode, ...] = ()
    pay_lines: tuple[PayLine, ...] = ()
    additions: tuple[AdditionLine, ...] = ()


class Answer(Frozen):
    expected_verdict: Verdict
    shifts: tuple[ShiftAnswer, ...]
    expected_payslip: Payslip | None  # None if any shift can't be checked
    expected_gross: Decimal | None
    paid_gross: Decimal
    planted_errors: tuple[PlantedError, ...] = ()
    underpayment: Decimal | None

    @model_validator(mode="after")
    def _check(self) -> Self:
        cant_check = any(s.status is ResultStatus.CANT_CHECK for s in self.shifts)
        if cant_check:
            if self.expected_verdict is not Verdict.CANT_CHECK:
                raise ValueError("a case with a can't-check shift is cant_check")
            if self.expected_payslip or self.expected_gross or self.underpayment:
                raise ValueError("a cant_check case has no expected payslip or gross")
            if self.planted_errors:
                raise ValueError("a cant_check case has no planted errors")
            return self

        if self.expected_payslip is None:
            raise ValueError("a checkable case needs an expected payslip")
        if self.expected_gross != self.expected_payslip.gross:
            raise ValueError("expected_gross must be the expected payslip's gross")
        if self.underpayment != self.expected_gross - self.paid_gross:
            raise ValueError("underpayment must be expected_gross - paid_gross")
        effects = sum((e.dollar_effect for e in self.planted_errors), Decimal("0.00"))
        if self.underpayment != effects:
            raise ValueError("underpayment must equal the sum of the dollar effects")
        expected = Verdict.UNDERPAID if self.planted_errors else Verdict.CORRECT
        if self.expected_verdict is not expected:
            raise ValueError(f"verdict must be {expected.value}")
        return self


class Meta(Frozen):
    generator_version: str
    seed: int | None
    rates_files: tuple[str, ...] = ()
    holidays_file: str | None = None
    tags: tuple[str, ...] = ()


class Case(Frozen):
    case_id: str = Field(pattern=CASE_ID)
    employee: Employee
    employer: Employer
    pay_period: PayPeriod
    roster: Roster
    payslip: Payslip
    answer: Answer
    meta: Meta

    @model_validator(mode="after")
    def _check(self) -> Self:
        for s in self.roster.shifts:
            if not s.shift_id.startswith(f"{self.case_id}-S"):
                raise ValueError(f"shift id {s.shift_id} is not in case {self.case_id}")
        if [a.shift_id for a in self.answer.shifts] != [
            s.shift_id for s in self.roster.shifts
        ]:
            raise ValueError("the answer needs one shift result per roster shift")
        if self.answer.paid_gross != self.payslip.gross:
            raise ValueError("paid_gross must be the payslip's gross")
        if self.payslip.employee_code != self.employee.code:
            raise ValueError("the payslip is for a different employee")
        return self
