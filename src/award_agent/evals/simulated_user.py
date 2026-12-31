"""Simulated users for the evals (agent design 2.6; decision 38).

A simulated user sees only agent_inputs(case), never the case file or its
answer key, and types answers the way a person might ("$845.20", "6:30pm",
"3/11/2026"). The answers go through the same parsers as a real user's.

- MainUser: gives each value it is asked for, confirms what matches its
  documents and corrects what doesn't. It doesn't know the first full pay
  period start (agent_inputs never has it), so those cases stay can't check.
- DontKnowUser: answers "I don't know" to everything.
- ScriptedUser: a MainUser that also gives the first full pay period start,
  worked out from the pay cycle (the decision 20 scripted set).
"""

from collections.abc import Sequence
from datetime import date, time, timedelta
from decimal import Decimal

from award_agent.agent.flow import Reply
from award_agent.agent.questions import AnswerType, Question, plain
from award_agent.extraction.normalise import TYPE_NAMES, canonical_classification
from award_agent.synthetic.load import AgentInputs
from award_agent.synthetic.models import PERIOD_DAYS, LineKind, PayPeriod

DONT_KNOW = "I don't know"
YES = "Yes, that's right"


class SimulatedUser:
    """Every simulated user is built the same way, from agent_inputs(case)
    only (the live command builds each one as USERS[name](inputs))."""

    def __init__(self, inputs: AgentInputs | None = None) -> None:
        if inputs is not None and not isinstance(inputs, AgentInputs):
            raise TypeError("a simulated user sees only agent_inputs(case)")
        self.inputs = inputs

    def reply(self, q: Question, text: str) -> Reply:
        return Reply(target=q.target, text=text)


class DontKnowUser(SimulatedUser):
    """Answers "I don't know" to everything; it takes the inputs like the
    other users, and ignores them."""

    def answer(self, questions: Sequence[Question]) -> list[Reply]:
        return [self.reply(q, DONT_KNOW) for q in questions]


def first_full_pay_period_start(pay_period: PayPeriod) -> date:
    """The first pay period starting on or after 1 July, from the pay cycle
    (decision 20): step the period start back or forward by whole periods."""
    july = date(pay_period.end.year, 7, 1)
    if july > pay_period.end:
        july = date(pay_period.end.year - 1, 7, 1)
    step = timedelta(days=PERIOD_DAYS[pay_period.frequency])
    d = pay_period.start
    while d - step >= july:
        d -= step
    while d < july:
        d += step
    return d


def typed(value, answer_type: AnswerType) -> str:
    """A value as a person might type it."""
    if answer_type is AnswerType.MONEY:
        return f"${value:,}"
    if answer_type is AnswerType.TIME:
        hour = value.hour % 12 or 12
        return f"{hour}:{value.minute:02d}{'am' if value.hour < 12 else 'pm'}"
    if answer_type is AnswerType.DATE:
        return f"{value.day}/{value.month}/{value.year}"
    if answer_type is AnswerType.HOURS:
        hours = Decimal(value) / 60
        if hours == round(hours, 2):
            return str(plain(hours))
        return f"{value // 60}h {value % 60}m"
    if answer_type is AnswerType.CLASSIFICATION:
        kind, level = value
        return f"{TYPE_NAMES[kind]} {level.value}"
    if answer_type is AnswerType.MEAL_BREAK:
        if value is None:
            return "No"
        return (
            f"{typed(value[0], AnswerType.TIME)} to {typed(value[1], AnswerType.TIME)}"
        )
    return str(value)


class MainUser(SimulatedUser):
    def __init__(self, inputs: AgentInputs) -> None:
        if not isinstance(inputs, AgentInputs):
            raise TypeError("a simulated user sees only agent_inputs(case)")
        super().__init__(inputs)

    def first_full(self) -> date | None:
        return self.inputs.pay_period.first_full_pay_period_start

    def truth(self, target: str):
        """The value at `target`, from agent_inputs only; None if unknown."""
        i = self.inputs
        pp, slip = i.pay_period, i.payslip
        if target in ("classification", "roster_classification"):
            return (i.employment_type, i.level)
        simple = {
            "period_start": pp.start,
            "period_end": pp.end,
            "roster_period_start": pp.start,
            "roster_period_end": pp.end,
            "gross": slip.gross,
            "employee_code": slip.employee_code,
            "roster_employee_code": slip.employee_code,
            "first_full_pay_period_start": self.first_full(),
        }
        if target in simple:
            return simple[target]
        parts = target.split(".")
        if parts[0] == "lines":
            line = slip.line(LineKind(parts[1]))
            if line is None:
                return None
            if parts[2] == "quantity":
                return line.minutes if line.minutes is not None else line.count
            return getattr(line, parts[2])
        if parts[0] == "shifts":
            shift = next((s for s in i.roster if s.shift_id == parts[1]), None)
            if shift is None:
                return None
            if parts[2] == "meal_break":
                if shift.meal_break_start is None:
                    return "none"
                return (shift.meal_break_start, shift.meal_break_end)
            return getattr(shift, parts[2])
        return None

    def _same(self, target: str, current, truth) -> bool:
        if target in ("classification", "roster_classification"):
            return current == canonical_classification(*truth)
        return current == truth

    def text_for(self, q: Question) -> str:
        if q.answer_type is AnswerType.CONFIRM:
            corrections = []
            for n, item in enumerate(q.items, start=1):
                truth = self.truth(item.target)
                if truth is None or self._same(item.target, item.current, truth):
                    continue
                corrections.append(f"{n}: {typed(truth, item.answer_type)}")
            return "\n".join(corrections) if corrections else YES
        if q.answer_type in (AnswerType.DOCUMENT, AnswerType.NONE):
            return DONT_KNOW
        truth = self.truth(q.target)
        if truth is None:
            return DONT_KNOW
        if truth == "none":
            truth = None
        if isinstance(truth, time | date | Decimal | int | tuple) or truth is None:
            return typed(truth, q.answer_type)
        return str(truth)

    def answer(self, questions: Sequence[Question]) -> list[Reply]:
        return [self.reply(q, self.text_for(q)) for q in questions]


class ScriptedUser(MainUser):
    """Knows the first full pay period start: worked out from the pay cycle."""

    def first_full(self) -> date | None:
        return first_full_pay_period_start(self.inputs.pay_period)
