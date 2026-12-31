"""Layer 1 to layer 2: parse printed text, merge casual loading lines
(docs/design/extraction.md section 1.4; decisions 29 and 31).

Each parser accepts a fixed list of formats and raises ParseError for
anything else, near misses included. Nothing is guessed, rounded or fixed:
a value either parses exactly or is marked unparseable.
"""

import re
from collections import Counter
from collections.abc import Callable
from datetime import date, time, timedelta
from decimal import Decimal

from award_agent.extraction.models import (
    ExtractedInputs,
    ExtractedLine,
    ExtractedShift,
    Got,
    LineKindGuess,
    OtherLine,
    PayslipExtraction,
    PrintedLine,
    Problem,
    Read,
    ReadStatus,
    RosterExtraction,
    State,
)
from award_agent.rules.models import EmploymentType, Level
from award_agent.synthetic.models import HOUR_KINDS, Frequency, LineKind


class ParseError(ValueError):
    """Text that matches none of the accepted formats."""


def _clean(text: str) -> str:
    return " ".join(text.split())


# --- Dates --------------------------------------------------------------------------

MONTHS = {
    m: n
    for n, m in enumerate(
        [
            "jan",
            "feb",
            "mar",
            "apr",
            "may",
            "jun",
            "jul",
            "aug",
            "sep",
            "oct",
            "nov",
            "dec",
        ],
        1,
    )
}
WEEKDAYS = {
    d: n for n, d in enumerate(["mon", "tue", "wed", "thu", "fri", "sat", "sun"])
}


def _date(year: int, month: int, day: int, text: str) -> date:
    try:
        return date(year, month, day)
    except ValueError as e:
        raise ParseError(f"{text!r} is not a real date") from e


def parse_date(text: str, period: tuple[date, date] | None = None) -> date:
    """`2026-11-03`, `03/11/2026` (day first), `3 Nov 2026`, or `Tue 3 Nov`.
    A date without a year takes it from the pay period, and only if exactly
    one date in the period matches, on the printed weekday."""
    t = _clean(text)
    if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", t):
        return _date(int(m[1]), int(m[2]), int(m[3]), text)
    if m := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", t):
        return _date(int(m[3]), int(m[2]), int(m[1]), text)
    if (m := re.fullmatch(r"(\d{1,2}) ([A-Za-z]{3}) (\d{4})", t)) and m[
        2
    ].lower() in MONTHS:
        return _date(int(m[3]), MONTHS[m[2].lower()], int(m[1]), text)
    m = re.fullmatch(r"([A-Za-z]{3}) (\d{1,2}) ([A-Za-z]{3})", t)
    if m and m[1].lower() in WEEKDAYS and m[3].lower() in MONTHS:
        if period is None:
            raise ParseError(
                f"{text!r} has no year and there is no pay period to take it from"
            )
        first, last = period
        hits = []
        for year in sorted({first.year, last.year}):
            try:
                d = date(year, MONTHS[m[3].lower()], int(m[2]))
            except ValueError:
                continue
            if first <= d <= last:
                hits.append(d)
        if len(hits) != 1:
            raise ParseError(f"{text!r} matches {len(hits)} dates in the pay period")
        if hits[0].weekday() != WEEKDAYS[m[1].lower()]:
            raise ParseError(f"{text!r}: {hits[0]} is not a {m[1]}")
        return hits[0]
    raise ParseError(f"{text!r} is not an accepted date format")


# --- Times, hours, counts ---------------------------------------------------------------


def parse_time(text: str) -> time:
    """`18:30`, `1830`, `6:30 pm` or `6.30pm`."""
    t = _clean(text)
    if m := re.fullmatch(r"(\d{1,2})[:.](\d{2}) ?([ap]m)", t, re.IGNORECASE):
        hour, minute = int(m[1]), int(m[2])
        if not 1 <= hour <= 12 or minute > 59:
            raise ParseError(f"{text!r} is not a 12-hour time")
        return time(hour % 12 + (12 if m[3].lower() == "pm" else 0), minute)
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t) or re.fullmatch(r"(\d{2})(\d{2})", t)
    if m:
        hour, minute = int(m[1]), int(m[2])
        if hour > 23 or minute > 59:
            raise ParseError(f"{text!r} is not a 24-hour time")
        return time(hour, minute)
    raise ParseError(f"{text!r} is not an accepted time format")


def parse_minutes(text: str) -> int:
    """Hours as `6.75`, `6:45` or `6h 45m`, in whole minutes."""
    t = _clean(text)
    if re.fullmatch(r"\d+\.\d{1,2}", t):
        minutes = Decimal(t) * 60
        if minutes != minutes.to_integral_value():
            raise ParseError(f"{text!r} hours is not a whole number of minutes")
        result = int(minutes)
    elif m := re.fullmatch(r"(\d+):(\d{2})", t):
        if int(m[2]) > 59:
            raise ParseError(f"{text!r} has more than 59 minutes")
        result = int(m[1]) * 60 + int(m[2])
    elif m := re.fullmatch(r"(\d+)h(?: (\d{1,2})m)?", t):
        extra = int(m[2] or 0)
        if extra > 59:
            raise ParseError(f"{text!r} has more than 59 minutes")
        result = int(m[1]) * 60 + extra
    else:
        raise ParseError(f"{text!r} is not an accepted hours format")
    if result <= 0:
        raise ParseError(f"{text!r} is no time at all")
    return result


def parse_count(text: str) -> int:
    """An addition's count: `2` or `× 2`."""
    if m := re.fullmatch(r"(?:× ?)?([1-9]\d*)", _clean(text)):
        return int(m[1])
    raise ParseError(f"{text!r} is not an accepted count")


# --- Money --------------------------------------------------------------------------------


def parse_money(text: str) -> Decimal:
    """`$1,134.28`, `1134.28` or `1,134.28`, with 2 to 4 decimal places. The
    places are kept, so check C7 can see them."""
    m = re.fullmatch(r"\$?(\d{1,3}(?:,\d{3})+|\d+)\.(\d{2,4})", _clean(text))
    if not m:
        raise ParseError(f"{text!r} is not an accepted amount")
    return Decimal(f"{m[1].replace(',', '')}.{m[2]}")


# --- Classification and frequency -----------------------------------------------------------

TYPE_NAMES = {
    EmploymentType.FULL_TIME: "Full-time",
    EmploymentType.PART_TIME: "Part-time",
    EmploymentType.CASUAL: "Casual",
}


def _short(level: Level) -> str:
    return (
        "Introductory"
        if level is Level.INTRODUCTORY
        else level.value.replace("Level ", "L")
    )


def _classification_table() -> dict[str, tuple[EmploymentType, Level]]:
    table = {}
    for kind, name in TYPE_NAMES.items():
        for level in Level:
            for form in (
                f"{name} {level.value}",  # Casual Level 2
                f"{level.value} ({name})",  # Level 2 (Casual)
                f"{name} – {_short(level)}",  # Casual – L2
                f"{name} - {_short(level)}",
            ):
                table[form.lower()] = (kind, level)
    return table


CLASSIFICATIONS = _classification_table()


def parse_classification(text: str) -> tuple[EmploymentType, Level]:
    """An explicit table, matched exactly (ignoring case and spacing)."""
    try:
        return CLASSIFICATIONS[_clean(text).lower()]
    except KeyError:
        raise ParseError(f"{text!r} is not a known classification") from None


def canonical_classification(kind: EmploymentType, level: Level) -> str:
    """The spelling agent_inputs uses, e.g. "casual Level 2"."""
    return f"{kind.value} {level.value}"


def parse_frequency(text: str) -> Frequency:
    try:
        return {"weekly": Frequency.WEEKLY, "fortnightly": Frequency.FORTNIGHTLY}[
            _clean(text).lower()
        ]
    except KeyError:
        raise ParseError(f"{text!r} is not a pay frequency") from None


# --- From layer 1 to layer 2 ----------------------------------------------------------------

ABSENT = {
    ReadStatus.NOT_SHOWN: State.NOT_SHOWN,
    ReadStatus.UNREADABLE: State.UNREADABLE,
}


def got(read: Read, parser: Callable, *args) -> Got:
    if read.status is not ReadStatus.READ:
        return Got(state=ABSENT[read.status])
    try:
        return Got(state=State.VALUE, value=parser(read.text, *args), source=read.text)
    except ParseError:
        return Got(state=State.UNPARSEABLE, source=read.text)


def _added(a: Got, b: Got) -> Got:
    """Two parts of a split line, added exactly; or the worse of their states."""
    if a.present and b.present:
        return Got(
            state=State.VALUE,
            value=a.value + b.value,
            source=f"{a.source} + {b.source}",
        )
    for state in (State.UNPARSEABLE, State.UNREADABLE, State.NOT_SHOWN):
        if state in (a.state, b.state):
            return Got(state=state)
    raise AssertionError("unreachable")


def _quantity(kind: LineKind) -> Callable:
    return parse_minutes if kind in HOUR_KINDS else parse_count


def _lines(printed: tuple[PrintedLine, ...]):
    lines: list[ExtractedLine] = []
    others: list[OtherLine] = []
    loadings: list[PrintedLine] = []
    problems: list[Problem] = []
    for pl in printed:
        if pl.kind is LineKindGuess.OTHER:
            others.append(
                OtherLine(label=pl.label.text, amount=got(pl.amount, parse_money))
            )
        elif pl.kind is LineKindGuess.LOADING_COMPONENT:
            loadings.append(pl)
        else:
            kind = LineKind(pl.kind.value)
            lines.append(
                ExtractedLine(
                    kind=kind,
                    quantity=got(pl.quantity, _quantity(kind)),
                    rate=got(pl.rate, parse_money),
                    amount=got(pl.amount, parse_money),
                )
            )
    for ld in loadings:
        target = None
        if ld.loading_for is not None and ld.loading_for.value in LineKind:
            target = next(
                (
                    n
                    for n, ln in enumerate(lines)
                    if ln.kind.value == ld.loading_for.value and not ln.merged
                ),
                None,
            )
        if target is None:
            problems.append(
                Problem(
                    code="loading_unmerged",
                    detail=f"loading line {ld.label.text!r} names no line it loads "
                    f"({ld.loading_for})",
                )
            )
            continue
        base = lines[target]
        qty = got(ld.quantity, _quantity(base.kind))
        if qty.present and base.quantity.present and qty.value != base.quantity.value:
            problems.append(
                Problem(
                    code="loading_quantity_mismatch",
                    detail=f"{base.kind.value}: base {base.quantity.source}, loading {qty.source}",
                )
            )
        lines[target] = base.model_copy(
            update={
                "rate": _added(base.rate, got(ld.rate, parse_money)),
                "amount": _added(base.amount, got(ld.amount, parse_money)),
                "merged": True,
            }
        )
    for kind, n in Counter(ln.kind for ln in lines).items():
        if n > 1:
            problems.append(
                Problem(code="duplicate_kind", detail=f"{n} {kind.value} lines")
            )
    return tuple(lines), tuple(others), problems


def _classification(read: Read) -> tuple[Got, Got, Got]:
    """employment type, level and the canonical classification string."""
    parsed = got(read, parse_classification)
    if not parsed.present:
        same = Got(state=parsed.state, source=parsed.source)
        return same, same, same
    kind, level = parsed.value
    return (
        Got(state=State.VALUE, value=kind, source=read.text),
        Got(state=State.VALUE, value=level, source=read.text),
        Got(
            state=State.VALUE,
            value=canonical_classification(kind, level),
            source=read.text,
        ),
    )


def _period(start: Got, end: Got) -> tuple[date, date] | None:
    return (start.value, end.value) if start.present and end.present else None


def normalise(payslip: PayslipExtraction, roster: RosterExtraction) -> ExtractedInputs:
    kind, level, classification = _classification(payslip.classification)
    roster_kind, roster_level, roster_classification = _classification(
        roster.classification
    )
    if payslip.classification.status is not ReadStatus.READ and roster_kind.present:
        kind, level, classification = roster_kind, roster_level, roster_classification

    period_start = got(payslip.period_start, parse_date)
    period_end = got(payslip.period_end, parse_date)
    roster_start = got(roster.period_start, parse_date)
    roster_end = got(roster.period_end, parse_date)
    period = _period(period_start, period_end) or _period(roster_start, roster_end)

    frequency = got(payslip.frequency, parse_frequency)
    if payslip.frequency.status is not ReadStatus.READ and period is not None:
        days = (period[1] - period[0]) + timedelta(days=1)
        derived = {7: Frequency.WEEKLY, 14: Frequency.FORTNIGHTLY}.get(days.days)
        if derived is not None:
            frequency = Got(state=State.DERIVED, value=derived)

    lines, others, problems = _lines(payslip.lines)
    shifts = tuple(
        ExtractedShift(
            shift_id=f"S{n:02d}",
            date=got(s.date, parse_date, period),
            start=got(s.start, parse_time),
            finish=got(s.finish, parse_time),
            meal_break_start=got(s.meal_break_start, parse_time),
            meal_break_end=got(s.meal_break_end, parse_time),
            hours_shown=got(s.hours_shown, parse_minutes),
        )
        for n, s in enumerate(roster.shifts, start=1)
    )
    return ExtractedInputs(
        employment_type=kind,
        level=level,
        classification=classification,
        period_start=period_start,
        period_end=period_end,
        pay_date=got(payslip.pay_date, parse_date),
        frequency=frequency,
        first_full_pay_period_start=Got(state=State.NOT_SHOWN),
        employee_code=got(payslip.employee_code, _clean),
        employer_code=got(payslip.employer_code, _clean),
        lines=lines,
        other_lines=others,
        gross=got(payslip.gross, parse_money),
        roster=shifts,
        roster_employee_code=got(roster.employee_code, _clean),
        roster_classification=roster_classification,
        roster_period_start=roster_start,
        roster_period_end=roster_end,
        problems=tuple(problems),
    )
