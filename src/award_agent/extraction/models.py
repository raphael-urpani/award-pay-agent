"""The two layers of an extraction (docs/design/extraction.md section 1; decision 29).

Layer 1 is what the LLM returns: every value is the text exactly as printed,
with a status, and nothing in it is computed. Layer 2 is what code builds from
it: the same fields as agent_inputs(case), each with its state and the text it
came from.
"""

from datetime import date, time
from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import model_validator

from award_agent.rules.models import EmploymentType, Frozen, Level
from award_agent.synthetic.models import Frequency, LineKind

# --- Layer 1: as printed -------------------------------------------------------------


class ReadStatus(StrEnum):
    READ = "read"  # on the page and legible: text is required
    NOT_SHOWN = "not_shown"  # the document has no such field
    UNREADABLE = "unreadable"  # there, but can't be read (blur, fold, glare, cut off)


class Read(Frozen):
    """One field as printed. There is no best-guess field: a value is either
    copied or not given."""

    status: ReadStatus
    text: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.status is ReadStatus.READ and not (self.text and self.text.strip()):
            raise ValueError("a field that was read needs its text")
        if self.status is not ReadStatus.READ and self.text is not None:
            raise ValueError("a field that wasn't read has no text")
        return self


class LineKindGuess(StrEnum):
    """What a payslip line is, read from its label (reading, not maths)."""

    ORDINARY = "ordinary"
    SATURDAY = "saturday"
    SUNDAY = "sunday"
    PUBLIC_HOLIDAY = "public_holiday"
    LATE_NIGHT = "late_night"
    EARLY_MORNING = "early_morning"
    LOADING_COMPONENT = "loading_component"  # a separate casual loading line
    OTHER = "other"  # anything else (super, tax ...): kept, never dropped


class PrintedLine(Frozen):
    label: Read
    kind: LineKindGuess
    loading_for: LineKindGuess | None = None  # for a loading line: the line it loads
    quantity: Read  # hours or count, as printed ("6.75", "6:45", "× 2")
    rate: Read
    amount: Read


class PayslipExtraction(Frozen):
    """Every field of a payslip, copied exactly as printed."""

    employer_code: Read
    employee_code: Read
    classification: Read
    period_start: Read
    period_end: Read
    pay_date: Read
    frequency: Read
    lines: tuple[PrintedLine, ...]  # every pay line, in printed order
    gross: Read  # the printed gross only, never a sum


class PrintedShift(Frozen):
    date: Read
    start: Read
    finish: Read
    meal_break_start: Read
    meal_break_end: Read
    hours_shown: Read  # a printed per-shift total, if any; used only by checks


class RosterExtraction(Frozen):
    """Every field of a roster, copied exactly as printed."""

    employee_code: Read
    classification: Read
    period_start: Read
    period_end: Read
    shifts: tuple[PrintedShift, ...]  # in printed order


# --- Layer 2: parsed by code -------------------------------------------------------------


class State(StrEnum):
    VALUE = "value"  # parsed from printed text
    DERIVED = "derived"  # worked out by code (only frequency, from the dates)
    NOT_SHOWN = "not_shown"
    UNREADABLE = "unreadable"
    UNPARSEABLE = "unparseable"  # printed text that no accepted format matches
    # The user's answer to a question (agent design 2.5).
    USER_SUPPLIED = "user_supplied"


class Got[T](Frozen):
    """One layer 2 field: its state, its value if any, and its source text."""

    state: State
    value: T | None = None
    source: str | None = None

    @property
    def present(self) -> bool:
        return self.state in (State.VALUE, State.DERIVED, State.USER_SUPPLIED)


class ExtractedLine(Frozen):
    kind: LineKind
    quantity: Got[int]  # minutes for an hours line, count for an addition
    rate: Got[Decimal]
    amount: Got[Decimal]
    merged: bool = False  # a base line and its casual loading line, added up


class OtherLine(Frozen):
    """A line of kind `other`, kept for check C6."""

    label: str | None
    amount: Got[Decimal]


class ExtractedShift(Frozen):
    shift_id: str  # S01, S02 ... in roster order, as in agent_inputs
    date: Got[date]
    start: Got[time]
    finish: Got[time]
    meal_break_start: Got[time]
    meal_break_end: Got[time]
    hours_shown: Got[int]  # minutes


class Problem(Frozen):
    """Something normalisation couldn't do; check C6 blocks on it."""

    code: str
    detail: str


class ExtractedInputs(Frozen):
    """The fields of agent_inputs(case), as read from the two documents."""

    employment_type: Got[EmploymentType]
    level: Got[Level]
    classification: Got[str]  # spelled as in agent_inputs, e.g. "casual Level 2"
    period_start: Got[date]
    period_end: Got[date]
    pay_date: Got[date]
    frequency: Got[Frequency]
    first_full_pay_period_start: Got[date]  # never on a document (decision 20)
    employee_code: Got[str]
    employer_code: Got[str]
    lines: tuple[ExtractedLine, ...]
    other_lines: tuple[OtherLine, ...] = ()
    gross: Got[Decimal]
    roster: tuple[ExtractedShift, ...]
    roster_employee_code: Got[str]
    roster_classification: Got[str]
    roster_period_start: Got[date]
    roster_period_end: Got[date]
    problems: tuple[Problem, ...] = ()

    def line(self, kind: LineKind) -> ExtractedLine | None:
        return next((ln for ln in self.lines if ln.kind is kind), None)
