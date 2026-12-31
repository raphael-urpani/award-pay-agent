"""The grounding check, in code (agent design 3.4; decision 37).

Every amount, number, percentage, time, date, duration and clause in an
explanation must be in the structured result it was written from. Every
required item must be there, and nothing may contradict the headline. The
check compares values, not spellings: "$1,234.50", "1234.5" and "1234.50"
are the same amount, and "3 Nov" and "2026-11-03" the same date.

Days sharing one month are read as dates too (stage 6c fix 1): each day in
"7 to 13 December 2026" or "7, 8, 10 and 11 December" must be a date in the
result. A time with seconds ("16:00:00") is never grounded. The text must not
talk about the explainer's own inputs ("the figures I was given").
"""

import re
from dataclasses import dataclass, field
from datetime import date, time
from decimal import Decimal, InvalidOperation

from award_agent.agent.clauses import TABLES, cite
from award_agent.agent.questions import show_money
from award_agent.agent.result import ExplanationInput
from award_agent.extraction.verdict import Outcome
from award_agent.rules.models import CantCheckCode, Frozen

MONTHS = {
    name: n
    for n, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ],
        start=1,
    )
    for name in names
}
WEEKDAYS = [
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
]
NUMBER_WORDS = {
    w: n
    for n, w in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
        ]
    )
}
UNITS = r"(?:hours?|shifts?|minutes?|additions?|lines?|days?|weeks?|times?)"

# Fixed names that contain digits and are always allowed.
CONSTANTS = re.compile(r"Restaurant Industry Award 2020|\[?MA000119\]?")

_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
_REF = r"(?:Schedule\s+)?[A-Z]?\d+(?:\.\d+)*(?:\([a-z]\))*"
PATTERNS = [
    (
        "clause",
        re.compile(
            rf"\b(?:cl|cls|clauses?)\.?\s*({_REF}(?:\s*(?:,|and|or|&)\s*{_REF})*)",
            re.IGNORECASE,
        ),
    ),
    ("schedule", re.compile(r"\bSchedule\s+([A-Z](?:\.\d+)+)\b")),
    ("table", re.compile(r"\bTable\s+(\d+)\b")),
    ("bare_schedule", re.compile(r"\b([A-Z]\.\d+\.\d+)\b")),
    ("iso_date", re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")),
    ("dmy_date", re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")),
    (
        # "7 to 13 December 2026", "7–13 Dec"
        "day_range",
        re.compile(
            rf"(?<![\w.$:,])(\d{{1,2}})(?:st|nd|rd|th)?\s*(?:to|until|–|—|-)\s*"
            rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH})\.?(?:,?\s+(\d{{4}}))?\b",
            re.IGNORECASE,
        ),
    ),
    (
        # "7, 8, 10 and 11 December", "14 and 15 Dec 2026"
        "day_list",
        re.compile(
            rf"(?<![\w.$:,])(\d{{1,2}}(?:(?:st|nd|rd|th)?\s*,\s*\d{{1,2}})*)"
            rf"(?:st|nd|rd|th)?\s*,?\s*(?:and|&)\s*(\d{{1,2}})(?:st|nd|rd|th)?\s+"
            rf"({_MONTH})\.?(?:,?\s+(\d{{4}}))?\b",
            re.IGNORECASE,
        ),
    ),
    (
        "named_date",
        re.compile(
            rf"\b(?:({'|'.join(WEEKDAYS)}),?\s+)?(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH})\.?"
            rf"(?:,?\s+(\d{{4}}))?\b",
            re.IGNORECASE,
        ),
    ),
    (
        "money",
        re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"),
    ),
    (
        "time12",
        re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s?([ap])\.?m\b\.?", re.IGNORECASE),
    ),
    ("time_seconds", re.compile(r"\b\d{1,2}:\d{2}:\d{2}\b")),
    ("time24", re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")),
    ("percent", re.compile(r"(\d+(?:\.\d+)?)\s?(?:%|per ?cent)", re.IGNORECASE)),
    (
        "duration",
        re.compile(
            r"\b(\d+)\s*(?:hours?|hrs?|h)\s*(?:and\s*)?(\d+)\s*(?:minutes?|mins?)\b",
            re.IGNORECASE,
        ),
    ),
    ("minutes", re.compile(r"\b(\d+)\s*(?:minutes?|mins?)\b", re.IGNORECASE)),
    (
        "number_word",
        re.compile(rf"\b({'|'.join(NUMBER_WORDS)})\s+({UNITS})\b", re.IGNORECASE),
    ),
    (
        "number",
        re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w])"),
    ),
]


@dataclass
class Token:
    kind: str
    value: object
    text: str
    weekday: int | None = None


def _decimal(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None


def _refs(text: str) -> list[str]:
    return [
        r.removeprefix("Schedule").strip()
        for r in re.split(r"\s*(?:,|and|or|&)\s*", text)
        if r.strip()
    ]


def tokens(text: str) -> list[Token]:
    """Every number-like thing in a text, each read once, most specific first."""
    text = CONSTANTS.sub(" ", text)
    out: list[Token] = []
    for kind, pattern in PATTERNS:

        def take(m: re.Match, kind=kind) -> str:
            out.extend(_read(kind, m))
            return " " * len(m[0])

        text = pattern.sub(take, text)
    return out


def _read(kind: str, m: re.Match) -> list[Token]:
    t = m[0]
    if kind == "clause":
        return [Token("clause", r, t) for r in _refs(m[1])]
    if kind in ("schedule", "bare_schedule"):
        return [Token("clause", m[1], t)]
    if kind == "table":
        return [Token("table", m[1], t)]
    if kind == "iso_date":
        return [Token("date", (int(m[3]), int(m[2]), int(m[1])), t)]
    if kind == "dmy_date":
        return [Token("date", (int(m[1]), int(m[2]), int(m[3])), t)]
    if kind in ("day_range", "day_list"):
        month = MONTHS[m[3].lower()]
        year = int(m[4]) if m[4] else None
        days = (
            [m[1], m[2]] if kind == "day_range" else [*re.findall(r"\d+", m[1]), m[2]]
        )
        name = m[3]
        return [
            Token(
                "date",
                (int(d), month, year),
                f"{int(d)} {name}" + (f" {year}" if year else ""),
            )
            for d in days
        ]
    if kind == "time_seconds":
        return [Token("time", None, t)]
    if kind == "named_date":
        weekday = WEEKDAYS.index(m[1].lower()) if m[1] else None
        year = int(m[4]) if m[4] else None
        return [Token("date", (int(m[2]), MONTHS[m[3].lower()], year), t, weekday)]
    if kind == "money":
        return [Token("money", _decimal(m[1]), t)]
    if kind == "time12":
        hour, minute = int(m[1]), int(m[2] or 0)
        if not 1 <= hour <= 12:
            return [Token("time", None, t)]
        return [
            Token("time", (hour % 12 + (12 if m[3].lower() == "p" else 0), minute), t)
        ]
    if kind == "time24":
        return [Token("time", (int(m[1]), int(m[2])), t)]
    if kind == "percent":
        return [Token("percent", _decimal(m[1]), t)]
    if kind == "duration":
        return [Token("minutes", int(m[1]) * 60 + int(m[2]), t)]
    if kind == "minutes":
        return [Token("minutes", int(m[1]), t)]
    if kind == "number_word":
        n = NUMBER_WORDS[m[1].lower()]
        if m[2].lower().startswith("hour"):
            return [Token("minutes", n * 60, t)]
        if m[2].lower().startswith("minute"):
            return [Token("minutes", n, t)]
        return [Token("number", Decimal(n), t)]
    return [Token("number", _decimal(m[1]), t)]


# --- What the result allows --------------------------------------------------------------


@dataclass
class Allowed:
    numbers: set = field(default_factory=set)
    amounts: set = field(default_factory=set)  # money: never a count or an ID
    percents: set = field(default_factory=set)
    minutes: set = field(default_factory=set)
    times: set = field(default_factory=set)
    dates: set = field(default_factory=set)
    day_months: set = field(default_factory=set)  # "1 July", with no year
    clauses: set = field(default_factory=set)

    def add_text(self, text: str) -> None:
        for tok in tokens(text):
            self.add_token(tok)

    def add_token(self, tok: Token) -> None:
        if tok.value is None:
            return
        if tok.kind == "money":
            self.amounts.add(tok.value)
            self.numbers.add(tok.value)
        elif tok.kind == "number":
            self.numbers.add(tok.value)
        elif tok.kind == "percent":
            self.percents.add(tok.value)
            self.numbers.add(tok.value)
        elif tok.kind == "minutes":
            self.minutes.add(tok.value)
        elif tok.kind == "time":
            self.times.add(tok.value)
        elif tok.kind == "date":
            day, month, year = tok.value
            if year is None:
                self.day_months.add((day, month))
            else:
                try:
                    self.dates.add(date(year, month, day))
                except ValueError:
                    pass
        elif tok.kind == "clause":
            self.clauses.add(tok.value)
        elif tok.kind == "table" and tok.value in TABLES:
            self.clauses.add(TABLES[tok.value])


def allowed_values(result: ExplanationInput) -> Allowed:
    """Every value in the structured result, and every value in its
    code-written strings (reasons, headline, assumptions, titles)."""
    allowed = Allowed()

    def walk(name: str, value) -> None:
        if isinstance(value, bool) or value is None:
            return
        if isinstance(value, dict):
            for k, v in value.items():
                if name == "clauses":  # the result's clause table: keys are clauses
                    allowed.clauses.add(k)
                else:
                    walk(k, k)
                walk(k, v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                walk(name, v)
        elif isinstance(value, Frozen):
            for k in type(value).model_fields:
                walk(k, getattr(value, k))
        elif isinstance(value, Decimal):
            allowed.numbers.add(abs(value))
            if name.endswith(
                (
                    "amount",
                    "rate",
                    "gross",
                    "underpayment",
                    "difference",
                    "each",
                    "total",
                )
            ):
                allowed.amounts.add(abs(value))
            if name == "percent":
                allowed.percents.add(value)
            if name.endswith("hours"):
                allowed.minutes.add(int(value * 60))
        elif isinstance(value, int):
            allowed.numbers.add(Decimal(value))
            if name.endswith("minutes"):
                allowed.minutes.add(value)
                allowed.numbers.add(Decimal(value) / 60)
        elif isinstance(value, date):
            allowed.dates.add(value)
            allowed.numbers.add(Decimal(value.year))
        elif isinstance(value, time):
            allowed.times.add((value.hour, value.minute))
        elif isinstance(value, str):
            if name == "clauses":
                allowed.clauses.add(value)
            elif name not in ("code", "kind", "outcome", "unit", "day_kind", "mapd_id"):
                allowed.add_text(value)

    walk("result", result)
    if result.level is not None and result.level.value[-1].isdigit():
        allowed.numbers.add(Decimal(result.level.value[-1]))
    allowed.numbers.add(Decimal(len(result.shifts)))
    return allowed


# --- The check ---------------------------------------------------------------------------


class GroundingReport(Frozen):
    passed: bool
    unknown: tuple[str, ...] = ()  # numbers or clauses not in the result
    missing: tuple[str, ...] = ()  # required items not in the text
    contradictions: tuple[str, ...] = ()
    self_references: tuple[str, ...] = ()  # about the explainer's own inputs
    breakdown_missing: bool = False  # underpaid: the last statement isn't in the text
    advice: tuple[str, ...] = ()  # next steps of its own, not from "next_steps"

    @property
    def failures(self) -> tuple[str, ...]:
        return (
            *(f"not in the result: {u}" for u in self.unknown),
            *(f"missing: {m}" for m in self.missing),
            *(f"contradicts the headline: {c}" for c in self.contradictions),
            *(f"talks about its own inputs: {s}" for s in self.self_references),
            *(
                ("missing the code-written breakdown",)
                if self.breakdown_missing
                else ()
            ),
            *(f"gives its own advice: {a}" for a in self.advice),
        )


MARKDOWN = re.compile(r"[*_`]")


def _bare(text: str) -> str:
    """Text without markdown emphasis (**, *, _, `) and with every run of
    whitespace, line breaks included, as one space."""
    return " ".join(MARKDOWN.sub("", text).split())


def breakdown_missing(text: str, result: ExplanationInput) -> bool:
    """In an underpaid outcome the last statement, written and checked by code,
    says how the underpayment is made up. The text must contain it word for
    word, ignoring whitespace, line breaks and markdown, and the case of its
    first letter only ("To break it down: you were due ...")."""
    if result.outcome is not Outcome.UNDERPAID or not result.statements:
        return False
    sentence, bare = _bare(result.statements[-1]), _bare(text)
    rest = sentence[1:]
    return all(
        first + rest not in bare
        for first in {sentence[:1].upper(), sentence[:1].lower()}
    )


def _clause_ok(ref: str, clauses: set[str]) -> bool:
    return any(c == ref or c.startswith((ref + ".", ref + "(")) for c in clauses)


def _date_ok(tok: Token, dates: set[date], day_months: set) -> bool:
    day, month, year = tok.value
    if year is None and tok.weekday is None and (day, month) in day_months:
        return True
    hits = [
        d for d in dates if d.day == day and d.month == month and year in (None, d.year)
    ]
    if not hits:
        return False
    return tok.weekday is None or any(d.weekday() == tok.weekday for d in hits)


def _unknown(tok: Token, a: Allowed) -> bool:
    if tok.value is None:
        return True
    if tok.kind == "money":
        return tok.value not in a.amounts
    if tok.kind == "number":
        return tok.value not in a.numbers
    if tok.kind == "percent":
        return tok.value not in a.percents
    if tok.kind == "minutes":
        return tok.value not in a.minutes
    if tok.kind == "time":
        return tok.value not in a.times
    if tok.kind == "date":
        return not _date_ok(tok, a.dates, a.day_months)
    if tok.kind == "clause":
        return not _clause_ok(tok.value, a.clauses)
    if tok.kind == "table":
        return TABLES.get(tok.value) not in a.clauses
    return True


# "Paid correctly" about the whole pay (stage 6c, second live run). A named
# line or lines paid correctly ("your Sunday hours were paid correctly", "you
# were paid correctly for your Saturday hours") is true in an underpaid case.
WHOLE_PAY_CORRECT = (
    r"\byou (?:were|have been|are|got) (?:paid correctly|correctly paid)\b(?!\s+for\b)"
    r"|\byour (?:gross )?(?:pay|wages)(?: for [^.;:]{0,40}?)? (?:was|is|has been) "
    r"(?:correct|right|paid correctly)\b"
    r"|\bthe (?:gross )?pay (?:is|was) correct\b"
)
# In a can't-check outcome nothing was compared, shift by shift or at all.
NOT_COMPARED = r"\b(?:looked|looks|look|seemed|seems|were|was|are|is) fine\b"
CONTRADICTIONS = {
    Outcome.CORRECT: r"\bunderpaid\b|\bunderpayment\b|can'?t (?:be )?check|cannot (?:be )?check"
    r"|not (?:been )?paid correctly|\bpaid less\b",
    Outcome.UNDERPAID: WHOLE_PAY_CORRECT + r"|not underpaid|no underpayment"
    r"|can'?t (?:be )?check|cannot (?:be )?check|paid at least the"
    r"|\boverpaid\b|\boverpayments?\b",
    Outcome.CANT_CHECK: r"underpaid by|paid correctly|correctly paid|no underpayment|"
    + NOT_COMPARED,
    Outcome.NEEDS_CONFIRMATION: r"underpaid by|paid correctly|correctly paid|no underpayment",
}
# "Paid correctly" after "whether", "if" or a negation in the same clause
# ("I haven't worked out whether you were paid correctly") is not a verdict.
OPEN_QUESTION = re.compile(r"\b(?:whether|if|not|never|no|cannot)\b|n't\b")
CLAUSE_END = re.compile(r"[.!?;:,\n]")
# Next steps the explainer made up: where to look, what to use or do. The
# code-written strings (next steps, reasons, statements) are taken out first.
ADVICE = re.compile(
    r"\busually\b|\byou (?:could|might|may want to|should) (?:ask|show|tell|contact"
    r"|raise|check|look|find|get|keep|talk|speak|request|try|use|send|bring|call"
    r"|email|lodge|follow)\b"
    r"|\bif you can find\b|\btry (?:to|asking|checking)\b"
    r"|\b(?:ask|show|tell|contact|raise (?:it|this) with) your "
    r"(?:employer|manager|boss|payroll)\b"
    r"|\bpay records\b|\bpayroll (?:system|team|office)\b|\bpay summary\b"
    r"|\banother payslip\b|\bbank statements?\b",
    re.IGNORECASE,
)


def _contradictions(outcome: Outcome, clean: str) -> tuple[str, ...]:
    found = []
    for m in re.finditer(CONTRADICTIONS[outcome], clean):
        start = m.start()
        ends = [e.end() for e in CLAUSE_END.finditer(clean, 0, start)]
        before = clean[ends[-1] if ends else 0 : start]
        if not m.group(0).startswith("not ") and OPEN_QUESTION.search(before):
            continue
        found.append(m.group(0))
    return tuple(found)


def _own_advice(text: str, result: ExplanationInput) -> tuple[str, ...]:
    rest = _bare(text)
    written = (
        *result.next_steps,
        *result.statements,
        *(reason.text for reason in result.reasons),
    )
    for s in written:
        s = _bare(s)
        for first in {s[:1].upper(), s[:1].lower()}:
            rest = rest.replace(first + s[1:], " ")
    return tuple(dict.fromkeys(m.group(0) for m in ADVICE.finditer(rest)))


# The explainer writes about the pay, never about what it was given.
SELF_REFERENCES = re.compile(
    r"\bthe (?:figures|numbers|data|information|values|details|json|result) "
    r"(?:that )?I (?:was|were|have been|'ve been|had been) given\b"
    r"|\bI (?:was|have been|'ve been|had been) given\b"
    r"|\bthe (?:data|figures|numbers|information|values|json) (?:you )?provided\b"
    r"|\bthe json\b",
    re.IGNORECASE,
)
LINE_WORDS = {
    "ordinary": r"ordinary",
    "saturday": r"saturday",
    "sunday": r"sunday",
    "public_holiday": r"public holiday",
    "late_night": r"late[- ]night",
    "early_morning": r"early[- ]morning",
}
REASON_MARKERS = {
    CantCheckCode.RATE_CHANGE_PAY_PERIOD.value: "first full pay period",
    CantCheckCode.NO_RATES_FOR_DATE.value: "award rates",
    CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED.value: "public holiday",
    CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED.value: "minimum",
    CantCheckCode.HOLIDAY_UNCONFIRMED.value: "public holiday",
    CantCheckCode.NO_HOLIDAY_DATA.value: "public holiday",
    CantCheckCode.NO_RATE_FOR_EMPLOYEE_DAY.value: "rate",
    CantCheckCode.MONTHLY_PAY_PERIOD.value: "monthly",
}


def _required(result: ExplanationInput, text: str, money: set) -> list[str]:
    missing: list[str] = []
    low = text.lower().replace("’", "'")

    def need_amount(amount):
        if amount is not None and amount not in money:
            missing.append(show_money(amount))

    if result.outcome is Outcome.UNDERPAID:
        need_amount(result.underpayment)
        for line in result.lines:
            if line.difference == 0:
                continue
            if not re.search(LINE_WORDS[line.kind.value], low):
                missing.append(line.name)
            need_amount(line.paid_amount)
            need_amount(line.correct_amount)
    elif result.outcome is Outcome.CORRECT:
        need_amount(result.expected_gross)
        need_amount(result.paid_gross)
    else:
        for reason in result.reasons:
            code = reason.code.removeprefix("cant_check.")
            marker = REASON_MARKERS.get(code, reason.subject).lower()
            if marker and marker not in low:
                missing.append(marker)
    return missing


def check_grounding(text: str, result: ExplanationInput) -> GroundingReport:
    allowed = allowed_values(result)
    found = tokens(text)
    unknown = tuple(
        dict.fromkeys(t.text.strip() for t in found if _unknown(t, allowed))
    )
    money = {
        t.value for t in found if t.kind in ("money", "number") and t.value is not None
    }
    missing = tuple(_required(result, text, money))
    clean = text.lower().replace("’", "'")
    contradictions = _contradictions(result.outcome, clean)
    advice = _own_advice(text, result)
    self_references = tuple(
        dict.fromkeys(
            m.group(0) for m in SELF_REFERENCES.finditer(text.replace("’", "'"))
        )
    )
    no_breakdown = breakdown_missing(text, result)
    return GroundingReport(
        passed=not (
            unknown
            or missing
            or contradictions
            or self_references
            or no_breakdown
            or advice
        ),
        advice=advice,
        breakdown_missing=no_breakdown,
        unknown=unknown,
        missing=missing,
        contradictions=contradictions,
        self_references=self_references,
    )


__all__ = ["GroundingReport", "check_grounding", "cite", "tokens"]
