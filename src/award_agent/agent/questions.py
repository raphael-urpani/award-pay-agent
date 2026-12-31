"""Questions to the user, as fixed templates filled by code (agent design
section 2; decision 38). The LLM never words or chooses a question.

"Not shown", "unreadable" and "unparseable" are different messages: the
reason the user reads must be accurate. Any printed text in a question is
quoted and cut short.
"""

from collections.abc import Sequence
from datetime import date, time
from decimal import Decimal
from enum import StrEnum
from typing import Any

from award_agent.extraction.models import State
from award_agent.extraction.verdict import MissingField
from award_agent.rules.models import CantCheckCode, Frozen
from award_agent.synthetic.models import ADDITION_KINDS, LineKind


class AnswerType(StrEnum):
    DATE = "date"
    TIME = "time"
    MONEY = "money"
    HOURS = "hours"
    COUNT = "count"
    CLASSIFICATION = "classification"
    MEAL_BREAK = "meal_break"  # "no", or two times
    CONFIRM = "confirm"  # "yes", or numbered corrections of the items
    TEXT = "text"  # a code, copied
    DOCUMENT = "document"  # a new document (restarts the run)
    NONE = "none"  # a statement: nothing to answer


class Item(Frozen):
    """One value a check question asks the user to confirm or correct."""

    target: str
    label: str
    shown: str  # as read from the document (quoted, cut short)
    answer_type: AnswerType
    current: Any = None  # the parsed value, for comparing with an answer


class Question(Frozen):
    code: str  # the template: "field.gross", "check.C1", "cant_check.<code>"
    target: str  # what it is about; one open question per target
    text: str
    answer_type: AnswerType
    state: State | None = None  # for a field: not shown, unreadable, unparseable
    items: tuple[Item, ...] = ()
    asks: bool = True  # False: a statement, nothing the user can answer
    subject: str = ""  # short words the explanation must mention
    summary: str = ""  # value-free wording, for the explanation input
    # What would let the check go on, written by code: the explanation gives
    # next steps only from these (after the special live runs).
    next_step: str = ""


# --- Display -----------------------------------------------------------------------


def show_date(d: date) -> str:
    return f"{d:%A} {d.day} {d:%B %Y}"


def show_time(t: time) -> str:
    hour = t.hour % 12 or 12
    return f"{hour}:{t.minute:02d}{'am' if t.hour < 12 else 'pm'}"


def date_text(d: date) -> str:
    """A date as the result shows it: "14 December 2026"."""
    return f"{d.day} {d:%B %Y}"


def time_text(t: time) -> str:
    """A time as the result shows it: "4:00 pm", or "midnight"."""
    if (t.hour, t.minute) == (0, 0):
        return "midnight"
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'am' if t.hour < 12 else 'pm'}"


def _ordinal(n: int) -> str:
    suffix = (
        "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    )
    return f"{n}{suffix}"


def shift_name(
    *,
    on: date | None = None,
    start: time | None = None,
    finish: time | None = None,
    same_day: bool = False,
    position: int | None = None,
    weekday: bool = True,
) -> str:
    """A shift as the user knows it, never by its internal ID ("S02"): by its
    date, and by its times where the date alone doesn't say which shift it is
    (no date, or another shift that day). With neither, its place on the
    roster. `weekday`: questions name the day ("Friday 1 January 2027"); the
    result doesn't ("1 January 2027")."""
    if start is not None and finish is not None:
        times = f"from {time_text(start)} to {time_text(finish)}"
    elif start is not None:
        times = f"starting {time_text(start)}"
    elif finish is not None:
        times = f"finishing {time_text(finish)}"
    else:
        times = ""
    if on is not None:
        name = f"your shift on {show_date(on) if weekday else date_text(on)}"
        return f"{name} {times}" if same_day and times else name
    if times:
        return f"your shift {times}"
    if position is not None:
        return f"the {_ordinal(position)} shift on your roster"
    return "a shift on your roster"


def show_money(amount: Decimal) -> str:
    return f"${amount:,}"


def plain(value: Decimal) -> Decimal:
    """Without trailing zeros or an exponent: 6.50 -> 6.5, 20.00 -> 20."""
    if value == value.to_integral_value():
        return value.quantize(Decimal(1))
    return value.normalize()


def show_hours(minutes: int) -> str:
    hours = Decimal(minutes) / 60
    return f"{plain(hours)}" if hours == round(hours, 2) else f"{minutes} minutes"


def quoted(text: str | None, limit: int = 40) -> str:
    text = " ".join((text or "").split())
    return f'"{text[:limit]}…"' if len(text) > limit else f'"{text}"'


def show_dates(dates: Sequence[date]) -> str:
    shown = [show_date(d) for d in sorted(set(dates))]
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]


LINE_NAMES = {
    LineKind.ORDINARY: "Ordinary hours",
    LineKind.SATURDAY: "Saturday hours",
    LineKind.SUNDAY: "Sunday hours",
    LineKind.PUBLIC_HOLIDAY: "Public holiday hours",
    LineKind.LATE_NIGHT: "Late-night addition",
    LineKind.EARLY_MORNING: "Early-morning addition",
}

# --- Fields that weren't read (2.2) -----------------------------------------------------

STATE_MESSAGES = {
    State.NOT_SHOWN: "Your {document} doesn't show {field}.",
    State.UNREADABLE: ("I couldn't read {field} on your {document}."),
    State.UNPARSEABLE: (
        "I read {field} on your {document} as {printed}, but I can't tell what that means."
    ),
}
SUMMARIES = {
    State.NOT_SHOWN: "Your {document} doesn't show {field}.",
    State.UNREADABLE: "I couldn't read {field} on your {document}.",
    State.UNPARSEABLE: "I couldn't make sense of {field} on your {document}.",
}
CLEARER = " Or send a clearer copy."

FIELD_ASKS = {
    "classification": (
        "your classification",
        (
            'What is your classification? For example "Casual Level 2" or '
            '"Full-time Introductory".'
        ),
        AnswerType.CLASSIFICATION,
    ),
    "period_start": (
        "the start date of the pay period",
        "What date did this pay period start? For example 3/11/2026.",
        AnswerType.DATE,
    ),
    "period_end": (
        "the end date of the pay period",
        "What date did this pay period end? For example 16/11/2026.",
        AnswerType.DATE,
    ),
    "gross": (
        "the gross pay",
        "What is the gross pay on this payslip, before tax? For example $845.20.",
        AnswerType.MONEY,
    ),
}


def _line_ask(kind: LineKind, name: str, merged: bool) -> tuple[str, str, AnswerType]:
    label = LINE_NAMES[kind]
    if name == "quantity":
        if kind in ADDITION_KINDS:
            return (
                f'the count on the "{label}" line',
                f'How many does the "{label}" line show? For example 2.',
                AnswerType.COUNT,
            )
        return (
            f'the hours on the "{label}" line',
            f'How many hours does the "{label}" line show? For example 6.5.',
            AnswerType.HOURS,
        )
    if name == "rate":
        extra = (
            " If the casual loading is on a separate line, give the two rates added "
            "together."
            if merged
            else ""
        )
        return (
            f'the rate on the "{label}" line',
            (
                f'What rate does the "{label}" line show, per hour or each? For example '
                f"$31.23.{extra}"
            ),
            AnswerType.MONEY,
        )
    return (
        f'the amount on the "{label}" line',
        f'What amount does the "{label}" line show? For example $234.25.',
        AnswerType.MONEY,
    )


def _shift_ask(name: str, on: str) -> tuple[str, str, AnswerType]:
    return {
        "date": (
            f"the date of {on}",
            "What date was that shift? For example 3/11/2026.",
            AnswerType.DATE,
        ),
        "start": (
            f"the start time of {on}",
            "What time did that shift start? For example 6:30pm.",
            AnswerType.TIME,
        ),
        "finish": (
            f"the finish time of {on}",
            "What time did that shift finish? For example 6:30pm.",
            AnswerType.TIME,
        ),
        "meal_break": (
            f"the meal break times of {on}",
            (
                "Did that shift have an unpaid meal break? If so, when did it start and "
                "end? For example 12:00pm to 12:30pm, or no."
            ),
            AnswerType.MEAL_BREAK,
        ),
    }[name]


def _subject(field: str) -> str:
    return field.removeprefix("the ").removeprefix("your ").split(" of your shift")[0]


def field_question(
    missing: MissingField,
    *,
    shift_date: date | None = None,
    shift: str | None = None,
    merged: bool = False,
) -> Question:
    """The question for one needed field that wasn't read."""
    target = missing.target
    if target in ("lines", "shifts"):
        what = (
            "pay lines on the payslip" if target == "lines" else "shifts on the roster"
        )
        send = (
            "a clearer copy"
            if target == "lines"
            else "the roster or timesheet for this pay period"
        )
        return Question(
            code=f"field.no_{target}",
            target=target,
            text=f"I couldn't find any {what}. Could you send {send}?",
            answer_type=AnswerType.DOCUMENT,
            state=missing.state,
            subject=what.split(" on ")[0],
            summary=f"I couldn't find any {what}.",
            next_step=f"If you can send {send}, I can check your pay.",
        )
    parts = target.split(".")
    if parts[0] == "lines":
        field, ask, answer_type = _line_ask(LineKind(parts[1]), parts[2], merged)
        code = f"field.line_{parts[2]}"
    elif parts[0] == "shifts":
        # Named by the caller from the roster (shift_name), never by its ID.
        on = shift or shift_name(on=shift_date)
        field, ask, answer_type = _shift_ask(parts[2], on)
        code = f"field.shift_{parts[2]}"
    else:
        field, ask, answer_type = FIELD_ASKS[target]
        code = f"field.{target}"
    words = {
        "document": missing.document,
        "field": field,
        "printed": quoted(missing.source),
    }
    text = STATE_MESSAGES[missing.state].format(**words) + " " + ask
    step = f"If you can tell me {NEXT_STEP_FIELDS.get(target, field)}, I can finish the check."
    if missing.state is State.UNREADABLE:
        text += CLEARER
        step += CLEARER
    return Question(
        code=code,
        target=target,
        text=text,
        answer_type=answer_type,
        state=missing.state,
        subject=_subject(field),
        summary=SUMMARIES[missing.state].format(**words),
        next_step=step,
    )


# The field as a next step names it (what to look for), where that differs.
NEXT_STEP_FIELDS = {"gross": "the gross pay on this payslip, before tax"}


# --- Checks that failed (2.3) ------------------------------------------------------------

CONFIRM_HOW = (
    " Tell me any I've read wrongly, as its number and the right value (for example "
    '"2: $520.00"), or say they\'re all right.'
)
CHECK_TEMPLATES = {
    "C1": (
        "The pay lines I read add up to {sum}, but the gross pay I read is {gross}. "
        "Could you check them against your payslip?"
    ),
    "C2": "{details} One of those may be misread. Could you check them?",
    "C3": "I read the pay period as {start} to {end}, which is {days} days{frequency}. "
    "Could you check those dates?",
    "C4": "{details} Could you check that shift's times and break?",
    "C5": "{details} Are they for the same person and pay period? Could you check them?",
    "C6": "{details} Could you check what each line is for? Say they're all right if "
    "the payslip shows them that way.",
    "C8": "{details} Which shift does that break belong to? Correct the times, or say "
    "they're right.",
    "invalid_times": "{details} Could you check its times?",
}
CHECK_SUMMARIES = {
    "C1": "The pay lines and the gross pay I read don't add up.",
    "C2": "On at least one pay line, the hours, rate and amount I read don't agree.",
    "C3": "The pay period dates I read don't make a weekly or fortnightly period.",
    "C4": "The hours printed for a shift don't match its start and finish times.",
    "C5": "The payslip and the roster I read don't agree with each other.",
    "C6": "There are pay lines on the payslip I couldn't match.",
    "C8": "A meal break I read is outside its shift.",
    "invalid_times": "A shift's times I read don't make a valid shift.",
}
CHECK_SUBJECTS = {
    "C1": "gross pay",
    "C2": "pay line",
    "C3": "pay period",
    "C4": "shift",
    "C5": "roster",
    "C6": "pay lines",
    "C8": "meal break",
    "invalid_times": "shift",
}


class _Blank(dict):
    def __missing__(self, key: str) -> str:
        return ""


def check_question(
    result, *, items: Sequence[Item], figures: dict[str, str]
) -> Question:
    """The question for one blocking check that failed, with the check's own
    figures (worked out by code) and the values to confirm or correct."""
    code = result.code
    text = CHECK_TEMPLATES[code].format_map(_Blank(figures))
    if items:
        text += CONFIRM_HOW + "".join(
            f"\n{n}. {item.label}: {item.shown}"
            for n, item in enumerate(items, start=1)
        )
    return Question(
        code=f"check.{code}",
        target=f"check.{code}",
        text=text,
        answer_type=AnswerType.CONFIRM,
        items=tuple(items),
        subject=CHECK_SUBJECTS[code],
        summary=CHECK_SUMMARIES[code],
        next_step=CONFIRM_STEP,
    )


CONFIRM_STEP = (
    "If you can confirm or correct the values I read, I can finish the check."
)


# --- Can't check (2.4) ------------------------------------------------------------------

CANT_CHECK_TEMPLATES = {
    CantCheckCode.RATE_CHANGE_PAY_PERIOD: (
        "New award rates start from the first full pay period on or after 1 July, not "
        "from 1 July itself. When did your first full pay period on or after 1 July "
        "{year} start? It's the start date of the first pay period that begins on or "
        "after 1 July. If you don't know, I can't check your July shifts."
    ),
    CantCheckCode.NO_RATES_FOR_DATE: (
        "I only have award rates from {first} to {last}, and your shift on {dates} is "
        "outside that. Is that date right?"
    ),
    CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED: (
        "Part of your shift on {dates} was between 10 pm and 6 am on a public holiday. "
        "It isn't settled whether the late-night or early-morning additions are paid on "
        "top of the public holiday rate (award cl. 24.3), so I can't check this pay "
        "period. The Fair Work Ombudsman can help."
    ),
    CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED: (
        "Your shift on {dates} was {worked}, which is under the minimum payment in "
        "{clauses}: you must be paid for at least {minimum}. I can't yet work out what "
        "that extra payment should be, so I can't check this pay period."
    ),
    CantCheckCode.HOLIDAY_UNCONFIRMED: (
        "It isn't yet confirmed whether {dates} is a public holiday (the Friday before "
        "the AFL Grand Final), so I can't check your shift on that date."
    ),
    CantCheckCode.NO_HOLIDAY_DATA: (
        "I don't have the public holiday list for {dates}, so I can't check your shift "
        "on that date."
    ),
    CantCheckCode.NO_RATE_FOR_EMPLOYEE_DAY: (
        "I don't have a rate for a {classification} employee on {dates}, so I can't "
        "check that shift."
    ),
    CantCheckCode.MONTHLY_PAY_PERIOD: (
        "Your pay period, {start} to {end}, is monthly. The award allows a monthly "
        "pay period by agreement between you and your employer (award cl. 19.1), but "
        "version 1 of this check doesn't cover monthly pay periods: it checks weekly "
        "and fortnightly pay periods only. So I can't check this pay period."
    ),
}
# The reason as the explanation gives it, once nothing more can be asked.
CANT_CHECK_SUMMARIES = {
    CantCheckCode.RATE_CHANGE_PAY_PERIOD: (
        "New award rates start from the first full pay period on or after 1 July, not "
        "from 1 July itself. Without the start date of that pay period, I can't check "
        "your July shifts."
    ),
    CantCheckCode.NO_RATES_FOR_DATE: (
        "I only have award rates from {first} to {last}, and your shift on {dates} is "
        "outside that."
    ),
    # The Ombudsman sentence is the reason's next step in the explanation.
    CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED: (
        "Part of your shift on {dates} was between 10 pm and 6 am on a public holiday. "
        "It isn't settled whether the late-night or early-morning additions are paid on "
        "top of the public holiday rate (award cl. 24.3), so I can't check this pay "
        "period."
    ),
}
# What would let each can't-check reason be checked, or who can help: the
# explanation's next steps (after the special live runs).
CANT_CHECK_NEXT_STEPS = {
    CantCheckCode.RATE_CHANGE_PAY_PERIOD: (
        "If you can tell me the start date of your first full pay period on or after "
        "1 July, I can check your July shifts. It's the start date of the first pay "
        "period that begins on or after 1 July."
    ),
    CantCheckCode.NO_RATES_FOR_DATE: (
        "I can check that shift once I have award rates for its date."
    ),
    CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED: (
        "The Fair Work Ombudsman can help with this question."
    ),
    CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED: (
        "The Fair Work Ombudsman can help with the minimum payment for that shift."
    ),
    CantCheckCode.HOLIDAY_UNCONFIRMED: (
        "I can check that shift once the public holiday is confirmed."
    ),
    CantCheckCode.NO_HOLIDAY_DATA: (
        "I can check that shift once I have the public holiday list for its date."
    ),
    CantCheckCode.NO_RATE_FOR_EMPLOYEE_DAY: (
        "The Fair Work Ombudsman can help with the rate for that shift."
    ),
    CantCheckCode.MONTHLY_PAY_PERIOD: (
        "The Fair Work Ombudsman can help with a monthly pay period."
    ),
}
ASKS = {
    CantCheckCode.RATE_CHANGE_PAY_PERIOD: AnswerType.DATE,
    CantCheckCode.NO_RATES_FOR_DATE: AnswerType.CONFIRM,
}


def cant_check_question(
    code: CantCheckCode,
    *,
    dates: Sequence[date],
    target: str | None = None,
    items: Sequence[Item] = (),
    asks: bool = True,
    **words: str,
) -> Question:
    """The statement, or question, for one can't-check reason (section 2.4).
    `asks=False` turns an answerable reason into a statement once it has been
    asked (the user didn't know, or confirmed the date)."""
    fill = _Blank(words, dates=show_dates(dates), year=str(min(dates).year))
    answer_type = ASKS.get(code, AnswerType.NONE)
    summary = CANT_CHECK_SUMMARIES.get(code, CANT_CHECK_TEMPLATES[code]).format_map(
        fill
    )
    can_ask = asks and answer_type is not AnswerType.NONE
    return Question(
        code=f"cant_check.{code.value}",
        target=target
        or (
            "first_full_pay_period_start"
            if code is CantCheckCode.RATE_CHANGE_PAY_PERIOD
            else f"cant_check.{code.value}"
        ),
        # A statement the user is shown keeps its full wording (section 2.4).
        text=CANT_CHECK_TEMPLATES[code].format_map(fill)
        if can_ask or code not in ASKS
        else summary,
        answer_type=answer_type if can_ask else AnswerType.NONE,
        items=tuple(items) if can_ask else (),
        asks=can_ask,
        subject=code.value,
        summary=summary,
        next_step=CANT_CHECK_NEXT_STEPS[code],
    )


# --- Order (2.1) -------------------------------------------------------------------------


def _rank(q: Question) -> tuple:
    t = q.target
    order = ["classification", "period_start", "period_end", "gross", "lines"]
    if t in order:
        return (order.index(t), t)
    if t.startswith("lines."):
        kind = LineKind(t.split(".")[1])
        return (5, list(LineKind).index(kind), t)
    if t.startswith("shifts"):
        return (6, t)
    if t.startswith("check."):
        return (7, t)
    return (8, t)


def ordered(questions: Sequence[Question]) -> list[Question]:
    return sorted(questions, key=_rank)


def reask(q: Question) -> Question:
    """The same question again, after an answer that didn't parse."""
    examples = {
        AnswerType.DATE: "a date, for example 3/11/2026",
        AnswerType.TIME: "a time, for example 6:30pm",
        AnswerType.MONEY: "an amount, for example $845.20",
        AnswerType.HOURS: "hours, for example 6.5",
        AnswerType.COUNT: "a whole number, for example 2",
        AnswerType.CLASSIFICATION: 'a classification, for example "Casual Level 2"',
        AnswerType.MEAL_BREAK: "two times, for example 12:00pm to 12:30pm, or no",
        AnswerType.CONFIRM: 'yes, or numbered corrections, for example "2: $520.00"',
        AnswerType.TEXT: "the code as printed",
    }
    hint = examples.get(q.answer_type)
    if hint is None or "Please answer with" in q.text:
        return q
    return q.model_copy(
        update={
            "text": f"{q.text}\nSorry, I couldn't use that answer. Please answer with "
            f'{hint}, or say "I don\'t know".'
        }
    )
