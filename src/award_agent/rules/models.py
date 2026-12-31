"""Data models for the rules engine (docs/design/rules-engine.md section 9.1).

Money is always Decimal. Models are frozen: once built, they cannot change.
Defines the models for the rate book (stage 3a) and for shifts, segments,
additions and "can't check" reasons (stage 3c). Pay results come in stage 3d.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator


class EmploymentType(StrEnum):
    FULL_TIME = "full_time"
    PART_TIME = "part_time"
    CASUAL = "casual"


EmploymentGroup = Literal["ft_pt", "casual"]


def employment_group(employment_type: EmploymentType) -> EmploymentGroup:
    """Full-time and part-time share one MAPD rate table (B.1.1); casual has B.1.3."""
    return "casual" if employment_type is EmploymentType.CASUAL else "ft_pt"


class Level(StrEnum):
    INTRODUCTORY = "Introductory"
    LEVEL_1 = "Level 1"
    LEVEL_2 = "Level 2"
    LEVEL_3 = "Level 3"
    LEVEL_4 = "Level 4"
    LEVEL_5 = "Level 5"
    LEVEL_6 = "Level 6"


class DayKind(StrEnum):
    WEEKDAY = "weekday"
    SATURDAY = "saturday"
    SUNDAY = "sunday"
    PUBLIC_HOLIDAY = "public_holiday"


class AdditionKind(StrEnum):
    LATE_NIGHT = "late_night"
    EARLY_MORNING = "early_morning"


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Rate(Frozen):
    """One hourly rate from MAPD, with everything needed to trace it back."""

    employment_group: EmploymentGroup
    level: Level
    day_kind: DayKind
    hourly: Decimal
    percent: Decimal
    clause: str
    penalty_description: str
    penalty_fixed_id: str
    version_number: str
    operative_from: date
    operative_to: date | None


class Addition(Frozen):
    """A flat late-night or early-morning addition (award cl. 24.2)."""

    kind: AdditionKind
    amount: Decimal
    percent: Decimal
    clause: str
    window_start: time
    window_end: time | None  # None means midnight at the end of the day
    allowance_description: str
    wage_allowance_fixed_id: str
    version_number: str
    operative_from: date
    operative_to: date | None


# --- Shifts, segments and additions (stage 3c) -------------------------------


class Shift(Frozen):
    """One shift as worked: start and finish are wall-clock times.

    A finish earlier than the start means the shift ends the next day. A
    finish equal to the start is rejected (it would be 0 or 24 hours).

    A shift may have one unpaid meal break (decision 28): both ends given,
    strictly inside the shift. Its minutes are not worked and not paid.
    """

    id: str | None = None
    date: date  # the date the shift starts
    start: time
    finish: time
    employment_type: EmploymentType
    level: Level
    first_full_pay_period_start: date | None = None  # decision 20
    meal_break_start: time | None = None  # decision 28
    meal_break_end: time | None = None

    @model_validator(mode="after")
    def _check_times(self) -> Self:
        for t in (self.start, self.finish, self.meal_break_start, self.meal_break_end):
            if t is not None and (t.second or t.microsecond or t.tzinfo):
                raise ValueError("times must be whole minutes, no time zone")
        if self.finish == self.start:
            raise ValueError(
                "finish must differ from start (0 or 24 hours is not a shift)"
            )
        if (self.meal_break_start is None) != (self.meal_break_end is None):
            raise ValueError("a meal break needs both a start and an end")
        if self.meal_break_start is not None:
            b_start = self.meal_break_start_datetime
            b_end = self.meal_break_end_datetime
            if not (self.start_datetime < b_start < b_end < self.end_datetime):
                raise ValueError(
                    "the meal break must start after the shift starts, end after "
                    "it starts, and end before the shift finishes"
                )
        pay_period = self.first_full_pay_period_start
        if pay_period is not None:
            # The first full pay period on or after 1 July starts in July
            # (decision 20), whatever the pay cycle; and it must be the July
            # this shift is worked in (decision 24).
            if pay_period.month != 7:
                raise ValueError("first_full_pay_period_start must be a date in July")
            july_years = {d.year for d in self.work_dates if d.month == 7}
            if july_years and pay_period.year not in july_years:
                raise ValueError(
                    "first_full_pay_period_start must be in July of the same year "
                    "as the shift's July dates"
                )
        return self

    @property
    def start_datetime(self) -> datetime:
        return datetime.combine(self.date, self.start)

    @property
    def end_datetime(self) -> datetime:
        end = datetime.combine(self.date, self.finish)
        return end if self.finish > self.start else end + timedelta(days=1)

    def _in_shift(self, t: time) -> datetime:
        """The first time t on or after the shift's start."""
        at = datetime.combine(self.date, t)
        return at if at >= self.start_datetime else at + timedelta(days=1)

    @property
    def meal_break_start_datetime(self) -> datetime | None:
        if self.meal_break_start is None:
            return None
        return self._in_shift(self.meal_break_start)

    @property
    def meal_break_end_datetime(self) -> datetime | None:
        if self.meal_break_end is None:
            return None
        start = self.meal_break_start_datetime
        end = self._in_shift(self.meal_break_end)
        # A break ending at or before its start ends the next day.
        return end if start is None or end > start else end + timedelta(days=1)

    @property
    def meal_break_minutes(self) -> int:
        start, end = self.meal_break_start_datetime, self.meal_break_end_datetime
        if start is None or end is None:
            return 0
        return int((end - start).total_seconds()) // 60

    @property
    def work_dates(self) -> set[date]:
        """Dates with at least one minute worked (a shift ending at exactly
        midnight works no minutes on the next date)."""
        last_minute = self.end_datetime - timedelta(minutes=1)
        return {self.start_datetime.date(), last_minute.date()}

    @property
    def minutes(self) -> int:
        """Minutes worked: start to finish, less the meal break (decision 28)."""
        elapsed = int((self.end_datetime - self.start_datetime).total_seconds()) // 60
        return elapsed - self.meal_break_minutes


class Segment(Frozen):
    """A piece of a shift on one date, inside one addition window (or none)."""

    start: datetime
    end: datetime
    date: date
    day_kind: DayKind | None  # None: the calendar can't say (unconfirmed or no data)
    window: AdditionKind | None  # the addition window this piece falls in, if any
    minutes: int


class AdditionLine(Frozen):
    """Late-night or early-morning additions earned on one date."""

    kind: AdditionKind
    date: date
    minutes: int  # minutes actually worked in the window (decision 18)
    count: int  # ceil(minutes / 60): per hour or part of an hour (decision 12)
    amount_each: Decimal
    amount: Decimal


class CantCheckCode(StrEnum):
    """Why a shift can't be checked (design doc section 8)."""

    NO_RATES_FOR_DATE = "no_rates_for_date"
    RATE_CHANGE_PAY_PERIOD = "rate_change_pay_period"
    HOLIDAY_UNCONFIRMED = "holiday_unconfirmed"
    NO_HOLIDAY_DATA = "no_holiday_data"
    NO_RATE_FOR_EMPLOYEE_DAY = "no_rate_for_employee_day"  # decision 24
    HOLIDAY_ADDITION_UNRESOLVED = "holiday_addition_unresolved"  # decision 19
    MINIMUM_PAYMENT_UNRESOLVED = "minimum_payment_unresolved"  # decision 25
    # The whole pay period, not one shift: set by the agent from the payslip's
    # dates, never by check_shift (decision 44).
    MONTHLY_PAY_PERIOD = "monthly_pay_period"


class CantCheckReason(Frozen):
    code: CantCheckCode
    message: str  # plain English, for the agent to relay


# --- Results (stage 3d) ------------------------------------------------------


class ResultStatus(StrEnum):
    CALCULATE = "calculate"
    CANT_CHECK = "cant_check"


class PayLine(Frozen):
    """Consecutive segments paid at the same MAPD rate."""

    day_kind: DayKind
    minutes: int
    hours: Decimal  # minutes / 60, for display
    rate: Decimal
    amount: Decimal  # unrounded: rate × minutes / 60
    rate_source: Rate  # the MAPD row this rate came from


class PayResult(Frozen):
    """What check_shift returns. A CANT_CHECK result never carries pay."""

    shift: Shift
    status: ResultStatus
    lines: tuple[PayLine, ...] = ()
    additions: tuple[AdditionLine, ...] = ()
    total_unrounded: Decimal | None = None
    total: Decimal | None = None  # rounded once, half up (decision 13)
    reasons: tuple[CantCheckReason, ...] = ()
    assumptions: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.status is ResultStatus.CANT_CHECK:
            if not self.reasons:
                raise ValueError("a can't-check result needs at least one reason")
            if self.lines or self.additions or self.total is not None:
                raise ValueError("a can't-check result must not carry any pay")
            if self.total_unrounded is not None:
                raise ValueError("a can't-check result must not carry any pay")
        else:
            if self.reasons:
                raise ValueError("a calculated result must not have reasons")
            if self.total is None or self.total_unrounded is None or not self.lines:
                raise ValueError("a calculated result needs pay lines and a total")
        return self
