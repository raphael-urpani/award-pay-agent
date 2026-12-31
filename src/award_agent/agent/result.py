"""The structured result an explanation is written from (agent design 3.1).

Built by code from the engine's results and the parsed values only: it holds
no document text (no printed labels, codes or source strings) and nothing
from a case's answer key. Every number in it was worked out by code.

Its JSON, which the explainer copies, uses display text (stage 6c fix 2):
amounts and rates at 2 decimal places ("27.08", never "27.0800"), dates as
"14 December 2026" (never ISO) and times as "4:00 pm" or "midnight" (never
with seconds). The same text reads back as the same values.
"""

from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, PlainSerializer

from award_agent.agent.clauses import line_clauses, load_clauses
from award_agent.agent.questions import (
    LINE_NAMES,
    Question,
    date_text,
    plain,
    show_money,
    time_text,
)
from award_agent.extraction.models import ExtractedInputs
from award_agent.extraction.verdict import Outcome
from award_agent.rules.models import (
    AdditionKind,
    EmploymentType,
    Frozen,
    Level,
    PayResult,
    Rate,
    ResultStatus,
)
from award_agent.synthetic.models import ADDITION_KINDS, HOUR_KINDS, LineKind
from award_agent.synthetic.payslip import ADDITION_LINE, DAY_KIND_LINE, round_line

ASSUMPTIONS = (
    "The workplace is in metropolitan Melbourne.",
    "Only the meal break shown on the roster is unpaid.",
    "Rostering rules and overtime are not checked.",
    "You are an adult employee under the Restaurant Industry Award 2020.",
)


# --- Display text -----------------------------------------------------------------------


def money_text(amount: Decimal) -> str:
    """An amount or rate at 2 places, as the JSON shows it: 27.0800 -> "27.08".
    Every dev-set amount and rate is exact at 2 places; one that isn't is shown
    in full rather than rounded."""
    return f"{amount:.2f}" if amount == round(amount, 2) else str(plain(amount))


def show_amount(amount: Decimal) -> str:
    """With "$" and thousands separators: "$1,543.56", "$27.08"."""
    value = Decimal(money_text(amount))
    return f"${value:,.2f}" if value == round(value, 2) else f"${value:,}"


def dates_text(dates) -> str:
    shown = [date_text(d) for d in sorted(set(dates))]
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]


def _read_date(value):
    if isinstance(value, str) and not value[:4].isdigit():
        return datetime.strptime(value, "%d %B %Y").date()
    return value


def _read_time(value):
    if isinstance(value, str):
        if value == "midnight":
            return time(0, 0)
        if value.endswith(("am", "pm")):
            return datetime.strptime(value.upper(), "%I:%M %p").time()
    return value


Money = Annotated[
    Decimal, PlainSerializer(money_text, return_type=str, when_used="json")
]
Day = Annotated[
    date,
    BeforeValidator(_read_date),
    PlainSerializer(date_text, return_type=str, when_used="json"),
]
Clock = Annotated[
    time,
    BeforeValidator(_read_time),
    PlainSerializer(time_text, return_type=str, when_used="json"),
]


def _hours(minutes: int | None) -> Decimal | None:
    if minutes is None:
        return None
    hours = Decimal(minutes) / 60
    return plain(hours) if hours == round(hours, 2) else None


class LineResult(Frozen):
    """One payslip line: what was paid, what was due, and why."""

    kind: LineKind
    name: str
    unit: Literal["hours", "count"]
    paid_minutes: int | None = None  # hours lines
    paid_hours: Decimal | None = None
    paid_count: int | None = None  # additions
    paid_rate: Money | None = None
    paid_amount: Money | None = None
    correct_minutes: int | None = None
    correct_hours: Decimal | None = None
    correct_count: int | None = None
    correct_rate: Money | None = None
    correct_amount: Money | None = None
    difference: Money  # correct amount - paid amount, by code
    why: str
    percent: Decimal | None = None  # of the minimum hourly rate, from MAPD
    clauses: tuple[str, ...] = ()
    mapd_id: str | None = None  # penalty or wage allowance ID
    # The shifts that make up this line, by date. Empty for an addition
    # whose hours fall after midnight: `why` then names the shifts by their
    # start ("on your shift that started on 9 November 2026").
    shift_dates: tuple[Day, ...] = ()


class ShiftPay(Frozen):
    day_kind: str
    minutes: int
    hours: Decimal | None
    rate: Money


class ShiftAddition(Frozen):
    kind: AdditionKind
    count: int
    amount_each: Money


class ShiftResult(Frozen):
    number: int
    date: Day
    start: Clock
    finish: Clock
    break_start: Clock | None = None
    break_end: Clock | None = None
    worked_minutes: int | None = None
    worked_hours: Decimal | None = None
    pay: tuple[ShiftPay, ...] = ()
    additions: tuple[ShiftAddition, ...] = ()
    total: Money | None = None  # the engine's total for the shift, rounded once
    cant_check: bool = False


class ReasonResult(Frozen):
    code: str  # a can't-check code, or a question code
    text: str  # user wording (section 2), never an engine message
    subject: str
    clauses: tuple[str, ...] = ()


class SuppliedValue(Frozen):
    field: str
    value: str


class ExplanationInput(Frozen):
    outcome: Outcome
    headline: str  # written by code: the verdict
    employment_type: EmploymentType | None = None
    level: Level | None = None
    pay_period_start: Day | None = None
    pay_period_end: Day | None = None
    expected_gross: Money | None = None
    paid_gross: Money | None = None
    underpayment: Money | None = None
    lines: tuple[LineResult, ...] = ()
    shifts: tuple[ShiftResult, ...] = ()
    reasons: tuple[ReasonResult, ...] = ()
    supplied: tuple[SuppliedValue, ...] = ()
    # Written by code, to be used as written: hours paid on the wrong line,
    # and how the lines add up to the underpayment (stage 6c fix 3).
    statements: tuple[str, ...] = ()
    # Written by code: the only next steps the explanation may give.
    next_steps: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ASSUMPTIONS
    clauses: dict[str, str] = Field(
        default_factory=dict
    )  # every clause cited here, with its title


# The next step for an outcome that has no reasons; a reason's own next step
# comes from its question, and these stand in for a question without one.
OUTCOME_NEXT_STEPS = {
    Outcome.UNDERPAID: (
        "If you want to follow up the difference, the Fair Work Ombudsman can help."
    ),
    Outcome.CORRECT: "Nothing more is needed for this pay period.",
    Outcome.CANT_CHECK: "The Fair Work Ombudsman can help with this question.",
    Outcome.NEEDS_CONFIRMATION: (
        "If you can confirm or correct the values I read, I can finish the check."
    ),
}


def next_steps(outcome: Outcome, questions) -> tuple[str, ...]:
    """The result's next steps, in order and without repeats: each reason's
    own, or for an outcome with no reasons the outcome's."""
    if not questions:
        return (OUTCOME_NEXT_STEPS[outcome],)
    steps = [q.next_step or OUTCOME_NEXT_STEPS[outcome] for q in questions]
    return tuple(dict.fromkeys(steps))


def headline(outcome: Outcome, underpayment: Decimal | None) -> str:
    if outcome is Outcome.UNDERPAID:
        return f"Underpaid by {show_money(underpayment)}"
    return {
        Outcome.CORRECT: "Paid at least the award minimum",
        Outcome.CANT_CHECK: "Can't check this pay period",
        Outcome.NEEDS_CONFIRMATION: "I need to confirm some details",
    }[outcome]


DAY_WORDS = {
    LineKind.SATURDAY: "Saturday",
    LineKind.SUNDAY: "Sunday",
    LineKind.PUBLIC_HOLIDAY: "Public holiday",
}


def _why(kind: LineKind, casual: bool, percent: Decimal | None) -> str:
    if kind is LineKind.ORDINARY:
        if casual:
            return (
                "Casual ordinary hours are paid at the minimum hourly rate plus the 25% "
                "casual loading."
            )
        return "Ordinary hours are paid at the minimum hourly rate for your classification."
    if kind is LineKind.LATE_NIGHT:
        return (
            "Monday to Friday work between 10 pm and midnight earns an extra amount for "
            "each hour or part of an hour."
        )
    if kind is LineKind.EARLY_MORNING:
        return (
            "Monday to Friday work between midnight and 6 am earns an extra amount for "
            "each hour or part of an hour."
        )
    if percent is None:
        return f"{DAY_WORDS[kind]} work is paid at a penalty rate."
    return f"{DAY_WORDS[kind]} work is paid at {percent}% of the minimum hourly rate."


def _correct_lines(results: list[PayResult]) -> dict[LineKind, dict]:
    """Per payslip line, from the engine: quantity, the one rate, the amount
    rounded once (as the expected payslip is built), its MAPD source and the
    shifts in it."""
    acc: dict[LineKind, dict] = defaultdict(
        lambda: {
            "qty": 0,
            "rates": set(),
            "amount": Decimal(0),
            "source": None,
            "dates": set(),
            "after_midnight": False,  # an addition's hours on a later date
        }
    )
    for r in results:
        for pl in r.lines:
            a = acc[DAY_KIND_LINE[pl.day_kind]]
            a["qty"] += pl.minutes
            a["rates"].add(pl.rate)
            a["amount"] += pl.amount
            a["source"] = pl.rate_source
            a["dates"].add(r.shift.date)
        for add in r.additions:
            a = acc[ADDITION_LINE[add.kind]]
            a["qty"] += add.count
            a["rates"].add(add.amount_each)
            a["amount"] += add.amount
            a["dates"].add(r.shift.date)
            if add.date != r.shift.date:
                a["after_midnight"] = True
    return acc


def _addition(rate_book, kind: AdditionKind, on: date):
    """The MAPD addition row in force on a date (for its ID only)."""
    for a in rate_book.additions:
        last = a.operative_to or rate_book.coverage_end
        if a.kind is kind and a.operative_from <= on <= last:
            return a
    return None


def build_lines(
    x: ExtractedInputs, results: list[PayResult], rate_book
) -> tuple[LineResult, ...]:
    casual = x.employment_type.value is EmploymentType.CASUAL
    correct = _correct_lines(results)
    paid = {ln.kind: ln for ln in x.lines}
    out = []
    for kind in LineKind:
        if kind not in correct and kind not in paid:
            continue
        c = correct.get(kind)
        p = paid.get(kind)
        rate: Rate | None = c["source"] if c else None
        mapd_id = None
        if rate is not None:
            mapd_id = rate.penalty_fixed_id
        elif kind in ADDITION_KINDS and c:
            found = _addition(rate_book, AdditionKind(kind.value), min(c["dates"]))
            mapd_id = found.wage_allowance_fixed_id if found else None
        correct_amount = round_line(c["amount"]) if c else None
        paid_amount = p.amount.value if p else None
        hours = kind in HOUR_KINDS
        c_qty = c["qty"] if c else None
        after_midnight = bool(c and c["after_midnight"])
        p_qty = p.quantity.value if p else None
        out.append(
            LineResult(
                kind=kind,
                name=LINE_NAMES[kind],
                unit="hours" if hours else "count",
                paid_minutes=p_qty if hours else None,
                paid_hours=_hours(p_qty) if hours else None,
                paid_count=None if hours else p_qty,
                paid_rate=p.rate.value if p else None,
                paid_amount=paid_amount,
                correct_minutes=c_qty if hours else None,
                correct_hours=_hours(c_qty) if hours else None,
                correct_count=None if hours else c_qty,
                correct_rate=(
                    next(iter(c["rates"])) if c and len(c["rates"]) == 1 else None
                ),
                correct_amount=correct_amount,
                difference=(correct_amount or Decimal("0.00"))
                - (paid_amount or Decimal("0.00")),
                why=_why(kind, casual, rate.percent if rate else None)
                + (_started_on(kind, c["dates"]) if after_midnight else ""),
                percent=rate.percent if rate else None,
                clauses=line_clauses(kind, x.employment_type.value, rate),
                mapd_id=mapd_id,
                shift_dates=tuple(sorted(c["dates"]))
                if c and not after_midnight
                else (),
            )
        )
    return tuple(out)


def _started_on(kind: LineKind, dates) -> str:
    """An addition whose hours fall on the day after its shift started, named
    by the shift's start, never by the date alone."""
    shifts = "shift" if len(dates) == 1 else "shifts"
    return (
        f" These {LINE_NAMES[kind].lower().removesuffix(' addition')} hours were on "
        f"your {shifts} that started on {dates_text(dates)}."
    )


def build_shifts(results: list[PayResult]) -> tuple[ShiftResult, ...]:
    out = []
    for n, r in enumerate(results, start=1):
        s = r.shift
        calculated = r.status is ResultStatus.CALCULATE
        out.append(
            ShiftResult(
                number=n,
                date=s.date,
                start=s.start,
                finish=s.finish,
                break_start=s.meal_break_start,
                break_end=s.meal_break_end,
                worked_minutes=s.minutes,
                worked_hours=_hours(s.minutes),
                pay=tuple(
                    ShiftPay(
                        day_kind=pl.day_kind.value,
                        minutes=pl.minutes,
                        hours=_hours(pl.minutes),
                        rate=pl.rate,
                    )
                    for pl in r.lines
                ),
                additions=tuple(
                    ShiftAddition(kind=a.kind, count=a.count, amount_each=a.amount_each)
                    for a in r.additions
                ),
                total=r.total if calculated else None,
                cant_check=not calculated,
            )
        )
    return tuple(out)


def reason_results(questions: list[Question], clauses_of) -> tuple[ReasonResult, ...]:
    return tuple(
        ReasonResult(
            code=q.code,
            text=q.summary,
            subject=q.subject,
            clauses=clauses_of(q),
        )
        for q in questions
    )


def cited(lines, reasons) -> dict[str, str]:
    table = load_clauses()
    keys = {c for ln in lines for c in ln.clauses} | {
        c for r in reasons for c in r.clauses
    }
    return {c: table[c].title for c in sorted(keys)}


# --- Hours paid on the wrong line (stage 6c fix 3) ---------------------------------------

DAY_PHRASES = {
    LineKind.SATURDAY: ("Saturday", "Saturdays"),
    LineKind.SUNDAY: ("Sunday", "Sundays"),
    LineKind.PUBLIC_HOLIDAY: ("the public holiday", "public holidays"),
}


def _paid_minutes(line: LineResult) -> int:
    return line.paid_minutes or 0


def moved_hours(lines: tuple[LineResult, ...]) -> list[tuple[LineResult, LineResult]]:
    """(paid on, due on) pairs: hours paid on one line at a lower rate when
    the engine has them due on another. A line paid over by exactly the
    minutes another line is short of is the line they were paid on."""
    over = [
        ln
        for ln in lines
        if ln.unit == "hours"
        and ln.difference < 0
        and ln.paid_rate is not None
        and _paid_minutes(ln) > (ln.correct_minutes or 0)
    ]
    short = [
        ln
        for ln in lines
        if ln.kind in DAY_PHRASES
        and ln.difference > 0
        and ln.correct_rate is not None
        and (ln.correct_minutes or 0) > _paid_minutes(ln)
    ]
    pairs = []
    for a in over:
        extra = _paid_minutes(a) - (a.correct_minutes or 0)
        for b in short:
            missing = (b.correct_minutes or 0) - _paid_minutes(b)
            if (
                missing == extra
                and a.paid_rate < b.correct_rate
                and b not in (p[1] for p in pairs)
            ):
                pairs.append((a, b))
                break
    return pairs


def _line_word(line: LineResult) -> str:
    """The line's name inside a sentence: "ordinary hours", "Sunday hours"."""
    if line.kind in (LineKind.SATURDAY, LineKind.SUNDAY):
        return line.name
    return line.name[0].lower() + line.name[1:]


def _hours_text(minutes: int) -> str:
    """Hours at no more than 2 places ("9.5 hours", "8.75 hours"); a count of
    minutes that isn't exact in hours at 2 places is given in minutes."""
    hours = Decimal(minutes) / 60
    if hours != round(hours, 2):
        return f"{minutes} minutes"
    return f"{plain(hours)} hours"


def _priced_at(minutes: int, rate: Decimal) -> Decimal:
    """What `minutes` at an hourly `rate` come to, rounded once as a payslip
    line is (code, for checking a statement's parts)."""
    return round_line(Decimal(minutes) / 60 * rate)


def _differences_sentence(pairs, extra, underpayment: Decimal) -> str:
    """The parts as the lines' differences only: each is exact as stated."""
    due = [b for _, b in pairs] + list(extra)
    over = [a for a, _ in pairs]
    sentence = (
        "You were due "
        + " and ".join(
            f"{show_amount(ln.difference)} more for {_line_word(ln)}" for ln in due
        )
        + ", and were paid "
        + " and ".join(
            f"{show_amount(-ln.difference)} more than the minimum for {_line_word(ln)}"
            for ln in over
        )
    )
    sums = " + ".join(show_amount(ln.difference) for ln in due) + "".join(
        f" − {show_amount(-ln.difference)}" for ln in over
    )
    return (
        f"{sentence}, so you are {show_amount(underpayment)} short "
        f"({sums} = {show_amount(underpayment)})."
    )


def wrong_line_statements(
    lines: tuple[LineResult, ...], underpayment: Decimal | None
) -> tuple[str, ...]:
    """Code-written sentences for hours paid on the wrong line, and the
    shortfall as parts that add up to the underpayment. None if the parts
    don't add up exactly (then the lines speak for themselves)."""
    pairs = moved_hours(lines)
    if not pairs or underpayment is None:
        return ()
    out = []
    for a, b in pairs:
        missing = (b.correct_minutes or 0) - _paid_minutes(b)
        one, many = DAY_PHRASES[b.kind]
        dates = b.shift_dates
        day = one if len(dates) <= 1 else many
        rates = (
            f"were paid as {_line_word(a)} at {show_amount(a.paid_rate)} an hour "
            f"instead of {show_amount(b.correct_rate)}."
        )
        if missing == (b.correct_minutes or 0):
            where = (
                f"worked on {day}, {dates_text(dates)},"
                if dates
                else f"worked on {day}"
            )
            out.append(f"{_hours_text(missing)} {where} {rates}")
        else:
            out.append(
                f"{_hours_text(missing)} of the {_hours_text(b.correct_minutes)} worked "
                f"on {day} ({dates_text(dates)}) {rates}"
            )
    # The shortfall as parts, in plain words. The parts are the lines'
    # differences, which add up to the underpayment exactly (checked by code;
    # otherwise no sentence). Where each moved pair's two parts are also
    # exactly those hours at the due rate and at the rate paid, the sentence
    # says so ("for those hours ... for them"). Where line rounding makes one
    # a cent off that, it says only what each difference is.
    moved_on = {a.kind for a, _ in pairs}
    moved_to = [b for _, b in pairs]
    others = [ln for ln in lines if ln.difference != 0]
    if any(ln.difference < 0 and ln.kind not in moved_on for ln in others):
        return tuple(out)  # another line paid over
    extra = [ln for ln in others if ln.difference > 0 and ln not in moved_to]
    if sum((ln.difference for ln in others), Decimal(0)) != underpayment:
        return tuple(out)
    exact = all(
        b.difference
        == _priced_at((b.correct_minutes or 0) - _paid_minutes(b), b.correct_rate)
        and -a.difference
        == _priced_at((b.correct_minutes or 0) - _paid_minutes(b), a.paid_rate)
        for a, b in pairs
    )
    if not exact:
        out.append(_differences_sentence(pairs, extra, underpayment))
        return tuple(out)
    one = len(pairs) == 1
    clauses = [
        f"due {show_amount(b.difference)} for "
        f"{'those hours' if one else 'the ' + _line_word(b)} but were paid "
        f"{show_amount(-a.difference)} for them as {_line_word(a)}"
        for a, b in pairs
    ]
    sentence = "You were " + ", and you were ".join(clauses)
    if extra:
        sentence += ", and you were also " + " and ".join(
            f"due {show_amount(ln.difference)} more for {_line_word(ln)}"
            for ln in extra
        )
    sums = " + ".join(
        f"{show_amount(b.difference)} − {show_amount(-a.difference)}" for a, b in pairs
    ) + "".join(f" + {show_amount(ln.difference)}" for ln in extra)
    out.append(
        f"{sentence}, so you are {show_amount(underpayment)} short "
        f"({sums} = {show_amount(underpayment)})."
    )
    return tuple(out)


# --- How the underpayment is made up (after the third live run) ---------------------------


def _short_on(line: LineResult) -> str:
    """Where a part lies: "ordinary hours", "the late-night addition"."""
    word = _line_word(line)
    return f"the {word}" if line.unit == "count" else word


def parts_sentence(
    lines: tuple[LineResult, ...], underpayment: Decimal | None
) -> str | None:
    """The underpayment as the lines' differences, in one code-written sentence:
    "The $241.12 is $184.00 short on ordinary hours plus $57.12 short on
    Saturday hours.", or with one line short "The whole $5.90 shortfall is on
    the late-night addition." None unless the parts add up to the underpayment exactly
    (checked here, in code), so a sentence is never wrong."""
    parts = [ln for ln in lines if ln.difference != 0]
    if not parts or underpayment is None:
        return None
    if sum((ln.difference for ln in parts), Decimal(0)) != underpayment:
        return None
    short = [ln for ln in parts if ln.difference > 0]
    over = [ln for ln in parts if ln.difference < 0]
    if not short:
        return None
    total = show_amount(underpayment)
    if len(parts) == 1:
        return f"The whole {total} shortfall is on {_short_on(short[0])}."
    pieces = [f"{show_amount(ln.difference)} short on {_short_on(ln)}" for ln in short]
    text = f"The {total} is " + " plus ".join(pieces)
    text += "".join(
        f" less {show_amount(-ln.difference)} paid above the minimum on {_short_on(ln)}"
        for ln in over
    )
    return text + "."


def underpaid_statements(
    lines: tuple[LineResult, ...], underpayment: Decimal | None
) -> tuple[str, ...]:
    """Every underpaid result's statements: any wrong-line ones, then exactly one
    parts sentence. Where the wrong-line statements already give the parts
    ("... so you are $321.58 short ($578.84 − $257.26 = $321.58)."), that is
    the parts sentence; otherwise the general one is added."""
    wrong = wrong_line_statements(lines, underpayment)
    if (
        underpayment is not None
        and wrong
        and wrong[-1].endswith(f" = {show_amount(underpayment)}).")
    ):
        return wrong
    parts = parts_sentence(lines, underpayment)
    return wrong + ((parts,) if parts else ())
