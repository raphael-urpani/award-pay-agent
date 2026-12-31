"""The user's answers: parsed by code with the layer 2 parsers, and recorded
as user-supplied beside the value read from the document (agent design 2.5;
decision 38). Nothing is guessed: an answer that doesn't parse is asked
again. The LLM never reads an answer.
"""

import re
from typing import Any, Literal

from pydantic import Field

from award_agent.agent.questions import AnswerType, Question
from award_agent.extraction.models import ExtractedInputs, Got, State
from award_agent.extraction.normalise import (
    ParseError,
    canonical_classification,
    parse_classification,
    parse_count,
    parse_date,
    parse_minutes,
    parse_money,
    parse_time,
)
from award_agent.rules.models import Frozen
from award_agent.synthetic.models import LineKind


class Parsed(Frozen):
    kind: Literal["value", "dont_know", "confirm", "corrections", "bad"]
    value: Any = None
    corrections: dict[str, Any] = Field(default_factory=dict)


class Supplied(Frozen):
    """One value the user gave, and what the document had there."""

    target: str
    question_code: str
    text: str  # what the user typed
    document: Got  # the value read from the document, kept beside it


def _clean(text: str) -> str:
    return " ".join(text.replace("’", "'").split()).strip()


DONT_KNOW = re.compile(
    r"^(?:i )?(?:don'?t|do not) know\b|^not sure\b|^no idea\b|^unknown\b|^i'?m not sure\b",
    re.IGNORECASE,
)
CONFIRM = re.compile(
    r"^(?:yes|yep|yeah|correct|right|all right|that'?s (?:right|correct|what it says)"
    r"|they'?re (?:all )?(?:right|correct))\b",
    re.IGNORECASE,
)
NO_BREAK = re.compile(r"^(?:no|none|no break|no meal break)\.?$", re.IGNORECASE)
CORRECTION = re.compile(r"^\s*(\d+)\s*[:.)]\s*(.+?)\s*$")


def _hours(text: str) -> int:
    t = re.sub(r"\s*(?:hours?|hrs?|h)\.?$", "", text, flags=re.IGNORECASE)
    if re.fullmatch(r"\d+", t):
        return parse_minutes(f"{t}h")
    return parse_minutes(t)


def _meal_break(text: str):
    if NO_BREAK.match(text):
        return None
    parts = re.split(r"\s*(?:\bto\b|\buntil\b|–|-)\s*", text, flags=re.IGNORECASE)
    if len(parts) != 2:
        raise ParseError(f"{text!r} is not two times")
    return (parse_time(parts[0]), parse_time(parts[1]))


def _text(text: str) -> str:
    if not text:
        raise ParseError("empty")
    return text


PARSERS = {
    AnswerType.DATE: parse_date,
    AnswerType.TIME: parse_time,
    AnswerType.MONEY: parse_money,
    AnswerType.HOURS: _hours,
    AnswerType.COUNT: parse_count,
    AnswerType.CLASSIFICATION: parse_classification,
    AnswerType.MEAL_BREAK: _meal_break,
    AnswerType.TEXT: _text,
}


def parse_value(answer_type: AnswerType, text: str):
    return PARSERS[answer_type](_clean(text))


def parse_reply(question: Question, text: str) -> Parsed:
    t = _clean(text)
    if DONT_KNOW.match(t):
        return Parsed(kind="dont_know")
    if question.answer_type is AnswerType.CONFIRM:
        if CONFIRM.match(t):
            return Parsed(kind="confirm")
        corrections = {}
        for line in text.splitlines():
            if not line.strip():
                continue
            m = CORRECTION.match(line)
            if not m or not 1 <= int(m[1]) <= len(question.items):
                return Parsed(kind="bad")
            item = question.items[int(m[1]) - 1]
            try:
                corrections[item.target] = parse_value(item.answer_type, m[2])
            except ParseError:
                return Parsed(kind="bad")
        return (
            Parsed(kind="corrections", corrections=corrections)
            if corrections
            else Parsed(kind="bad")
        )
    if question.answer_type not in PARSERS:
        return Parsed(kind="bad")  # a document can't be typed in
    try:
        return Parsed(kind="value", value=parse_value(question.answer_type, t))
    except ParseError:
        return Parsed(kind="bad")


# --- Putting an answer back into layer 2 -------------------------------------------

TOP_LEVEL = {
    "period_start",
    "period_end",
    "gross",
    "first_full_pay_period_start",
    "employee_code",
    "roster_employee_code",
    "roster_period_start",
    "roster_period_end",
}


def _user(value, text: str) -> Got:
    return Got(state=State.USER_SUPPLIED, value=value, source=f"user: {_clean(text)}")


def apply_answer(
    x: ExtractedInputs, target: str, parsed: Parsed, text: str, question_code: str
) -> tuple[ExtractedInputs, Supplied]:
    """x with the user's value at `target`, and the record of it."""
    value = parsed.value
    if target == "classification":
        kind, level = value
        document = x.classification
        x = x.model_copy(
            update={
                "employment_type": _user(kind, text),
                "level": _user(level, text),
                "classification": _user(canonical_classification(kind, level), text),
            }
        )
    elif target == "roster_classification":
        kind, level = value
        document = x.roster_classification
        x = x.model_copy(
            update={target: _user(canonical_classification(kind, level), text)}
        )
    elif target in TOP_LEVEL:
        document = getattr(x, target)
        x = x.model_copy(update={target: _user(value, text)})
    elif target.startswith("lines."):
        _, kind, name = target.split(".")
        n = next(i for i, ln in enumerate(x.lines) if ln.kind is LineKind(kind))
        line = x.lines[n]
        document = getattr(line, name)
        lines = list(x.lines)
        lines[n] = line.model_copy(update={name: _user(value, text)})
        x = x.model_copy(update={"lines": tuple(lines)})
    elif target.startswith("shifts."):
        _, shift_id, name = target.split(".")
        n = next(i for i, s in enumerate(x.roster) if s.shift_id == shift_id)
        shift = x.roster[n]
        if name == "meal_break":
            document = shift.meal_break_start
            if value is None:
                none = Got(state=State.NOT_SHOWN, source=f"user: {_clean(text)}")
                update = {"meal_break_start": none, "meal_break_end": none}
            else:
                update = {
                    "meal_break_start": _user(value[0], text),
                    "meal_break_end": _user(value[1], text),
                }
        else:
            document = getattr(shift, name)
            update = {name: _user(value, text)}
        roster = list(x.roster)
        roster[n] = shift.model_copy(update=update)
        x = x.model_copy(update={"roster": tuple(roster)})
    else:
        raise KeyError(f"no field {target!r} to put an answer in")
    return x, Supplied(
        target=target, question_code=question_code, text=_clean(text), document=document
    )
