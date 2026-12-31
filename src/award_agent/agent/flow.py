"""The fixed flow (agent design section 1; decision 36).

documents -> 1 extraction (LLM) -> 2 parse -> 3 checks C1-C8 -> 4 questions
to the user -> 5 engine -> 6 verdict -> 7 explanation (LLM, checked by code).

Code decides every step. No LLM has tools or chooses what runs next. At
most MAX_ROUNDS rounds of questions; anything still open afterwards stays in
the result as needs confirmation or can't check, and is explained.
"""

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Protocol

from pydantic import ValidationError
from pydantic_ai.models import Model

from award_agent.agent.answers import Parsed, Supplied, apply_answer, parse_reply
from award_agent.agent.clauses import reason_clauses
from award_agent.agent.explain import Explainer, Explanation
from award_agent.agent.questions import (
    LINE_NAMES,
    AnswerType,
    Item,
    Question,
    cant_check_question,
    check_question,
    field_question,
    ordered,
    quoted,
    reask,
    shift_name,
    show_date,
    show_hours,
    show_money,
    show_time,
)
from award_agent.agent.result import (
    ExplanationInput,
    SuppliedValue,
    build_lines,
    build_shifts,
    cited,
    date_text,
    headline,
    next_steps,
    reason_results,
    show_amount,
    time_text,
    underpaid_statements,
)
from award_agent.extraction.agent import CaseExtraction, Document, extract_case
from award_agent.extraction.checks import (
    CheckResult,
    blocking_failures,
    monthly_period,
    run_checks,
    shift_times,
    worked_minutes,
)
from award_agent.extraction.models import ExtractedInputs, Got
from award_agent.extraction.normalise import normalise
from award_agent.extraction.verdict import (
    MissingField,
    Outcome,
    extracted_first_full,
    make_shift,
    missing_fields,
    verdict_from_results,
)
from award_agent.rules.engine import check_shift
from award_agent.rules.holidays import HolidayCalendar
from award_agent.rules.models import CantCheckCode, Frozen, PayResult, ResultStatus
from award_agent.rules.rates import RateBook
from award_agent.synthetic.models import HOUR_KINDS, LineKind
from award_agent.synthetic.payslip import round_line

MAX_ROUNDS = 3


class Reply(Frozen):
    target: str
    text: str


class User(Protocol):
    def answer(self, questions: Sequence[Question]) -> list[Reply]: ...


class Round(Frozen):
    number: int
    questions: tuple[Question, ...]
    replies: tuple[Reply, ...]


# --- Steps 3, 5 and 6: checks, engine, verdict -------------------------------------


class Evaluation(Frozen):
    outcome: Outcome
    missing: tuple[MissingField, ...] = ()
    failed: tuple[CheckResult, ...] = ()
    invalid: tuple[tuple[str, str], ...] = ()  # (shift id, why)
    results: tuple[PayResult, ...] = ()
    expected_gross: Decimal | None = None
    underpayment: Decimal | None = None
    monthly: bool = False  # a monthly pay period: can't check (decision 44)


def evaluate(
    x: ExtractedInputs,
    confirmed: set[str],
    rate_book: RateBook,
    calendar: HolidayCalendar,
) -> Evaluation:
    missing = missing_fields(x)
    failed = [c for c in blocking_failures(run_checks(x)) if c.code not in confirmed]
    if missing or failed:
        return Evaluation(
            outcome=Outcome.NEEDS_CONFIRMATION,
            missing=tuple(missing),
            failed=tuple(failed),
        )
    if monthly_period(x):
        return Evaluation(outcome=Outcome.CANT_CHECK, monthly=True)
    first_full = extracted_first_full(x)  # decision 45
    shifts, invalid = [], []
    for n, s in enumerate(x.roster, start=1):
        try:
            shifts.append(
                make_shift(
                    n,
                    shift_times(s),
                    x.employment_type.value,
                    x.level.value,
                    first_full,
                )
            )
        except ValidationError as e:
            invalid.append((s.shift_id, e.errors()[0]["msg"]))
    if invalid and "invalid_times" not in confirmed:
        return Evaluation(outcome=Outcome.NEEDS_CONFIRMATION, invalid=tuple(invalid))
    results = [check_shift(s, rate_book, calendar) for s in shifts]
    verdict = verdict_from_results(results, x.gross.value)
    return Evaluation(
        outcome=verdict.outcome,
        results=tuple(results),
        expected_gross=verdict.expected_gross,
        underpayment=verdict.underpayment,
    )


# --- Step 4: which questions are open --------------------------------------------------


def _shift(x: ExtractedInputs, shift_id: str):
    return next(s for s in x.roster if s.shift_id == shift_id)


def _shown(got: Got) -> str:
    return quoted(got.source) if got.source else "(not read)"


def _item(target: str, label: str, got: Got, answer_type: AnswerType) -> Item:
    return Item(
        target=target,
        label=label,
        shown=_shown(got),
        answer_type=answer_type,
        current=got.value,
    )


def _shift_label(
    x: ExtractedInputs, shift_id: str, *, weekday: bool = True, by_date: bool = True
) -> str:
    """The shift as the user knows it: by its date, and by its times where the
    date alone doesn't say which shift it is. Never by its ID."""
    s = _shift(x, shift_id)
    on = s.date.value if s.date.present and by_date else None
    return shift_name(
        on=on,
        start=s.start.value if s.start.present else None,
        finish=s.finish.value if s.finish.present else None,
        same_day=on is not None
        and sum(1 for o in x.roster if o.date.present and o.date.value == on) > 1,
        position=x.roster.index(s) + 1,
        weekday=weekday,
    )


def _shift_items(
    x, shift_id, names=("start", "finish", "meal_break_start", "meal_break_end")
):
    s = _shift(x, shift_id)
    labels = {
        "date": "date",
        "start": "start",
        "finish": "finish",
        "meal_break_start": "break start",
        "meal_break_end": "break end",
    }
    items = []
    for name in names:
        got = getattr(s, name)
        if name.startswith("meal_break") and not got.present:
            continue
        kind = AnswerType.DATE if name == "date" else AnswerType.TIME
        on = _shift_label(x, shift_id)
        items.append(
            _item(
                f"shifts.{shift_id}.{name}",
                f"{on[0].upper()}{on[1:]}, {labels[name]}",
                got,
                kind,
            )
        )
    return items


SHIFT_IN = re.compile(r"\b(S\d{2})\b")


def _check_question(c: CheckResult, x: ExtractedInputs) -> Question:
    """Items to confirm or correct, and the check's own figures (by code)."""
    items: list[Item] = []
    figures: dict[str, str] = {}
    if c.code == "C1":
        total = sum((ln.amount.value for ln in x.lines), Decimal("0.00"))
        figures = {"sum": show_money(total), "gross": show_money(x.gross.value)}
        items.append(_item("gross", "Gross pay", x.gross, AnswerType.MONEY))
        for ln in x.lines:
            items.append(
                _item(
                    f"lines.{ln.kind.value}.amount",
                    f"{_name(ln.kind)} amount",
                    ln.amount,
                    AnswerType.MONEY,
                )
            )
    elif c.code == "C2":
        details = []
        for ln in x.lines:
            if not (ln.quantity.present and ln.rate.present and ln.amount.present):
                continue
            if ln.kind in HOUR_KINDS:
                want = round_line(Decimal(ln.quantity.value) * ln.rate.value / 60)
                qty = f"{show_hours(ln.quantity.value)} hours"
            else:
                want = round_line(ln.quantity.value * ln.rate.value)
                qty = str(ln.quantity.value)
            if want == ln.amount.value:
                continue
            details.append(
                f'On the "{_name(ln.kind)}" line I read {qty} at '
                f"{show_money(ln.rate.value)}, and an amount of {show_money(ln.amount.value)}. "
                f"{qty} at {show_money(ln.rate.value)} comes to {show_money(want)}."
            )
            qtype = AnswerType.HOURS if ln.kind in HOUR_KINDS else AnswerType.COUNT
            k = ln.kind.value
            items += [
                _item(
                    f"lines.{k}.quantity",
                    f"{_name(ln.kind)} hours or count",
                    ln.quantity,
                    qtype,
                ),
                _item(
                    f"lines.{k}.rate",
                    f"{_name(ln.kind)} rate",
                    ln.rate,
                    AnswerType.MONEY,
                ),
                _item(
                    f"lines.{k}.amount",
                    f"{_name(ln.kind)} amount",
                    ln.amount,
                    AnswerType.MONEY,
                ),
            ]
        figures = {"details": " ".join(details)}
    elif c.code == "C3":
        days = (x.period_end.value - x.period_start.value).days + 1
        frequency = (
            f", and the frequency as {x.frequency.value.value}"
            if x.frequency.present
            else ""
        )
        figures = {
            "start": show_date(x.period_start.value),
            "end": show_date(x.period_end.value),
            "days": str(days),
            "frequency": frequency,
        }
        items += [
            _item("period_start", "Pay period start", x.period_start, AnswerType.DATE),
            _item("period_end", "Pay period end", x.period_end, AnswerType.DATE),
        ]
    elif c.code in ("C4", "C8"):
        details = []
        for shift_id in dict.fromkeys(SHIFT_IN.findall(c.detail)):
            s = _shift(x, shift_id)
            times = shift_times(s)
            if c.code == "C4":
                worked = worked_minutes(*times)
                details.append(
                    f"The roster shows {show_hours(s.hours_shown.value)} hours for "
                    f"{_shift_label(x, shift_id)}, but {show_time(s.start.value)} to "
                    f"{show_time(s.finish.value)}, less the break, is {show_hours(worked)} hours."
                )
            else:
                details.append(
                    f"I read a meal break of {show_time(s.meal_break_start.value)} to "
                    f"{show_time(s.meal_break_end.value)} for {_shift_label(x, shift_id)}, but "
                    f"that shift was {show_time(s.start.value)} to {show_time(s.finish.value)}."
                )
            items += _shift_items(x, shift_id)
        figures = {"details": " ".join(details)}
    elif c.code == "C5":
        details = []
        for shift_id in dict.fromkeys(SHIFT_IN.findall(c.detail)):
            s = _shift(x, shift_id)
            details.append(
                f"Your shift on {show_date(s.date.value)} is outside the pay period "
                f"{show_date(x.period_start.value)} to {show_date(x.period_end.value)}."
            )
            items += _shift_items(x, shift_id, ("date",))
        pairs = [
            (
                "pay period start dates",
                "period_start",
                "roster_period_start",
                AnswerType.DATE,
            ),
            (
                "pay period end dates",
                "period_end",
                "roster_period_end",
                AnswerType.DATE,
            ),
            (
                "employee codes",
                "employee_code",
                "roster_employee_code",
                AnswerType.TEXT,
            ),
            (
                "classifications",
                "classification",
                "roster_classification",
                AnswerType.CLASSIFICATION,
            ),
        ]
        for what, a, b, kind in pairs:
            ga, gb = getattr(x, a), getattr(x, b)
            if ga.present and gb.present and ga.value != gb.value:
                details.append(
                    f"The payslip and the roster show different {what}: {_shown(ga)} and "
                    f"{_shown(gb)}."
                )
                items += [
                    _item(a, f"Payslip {what[:-1]}", ga, kind),
                    _item(b, f"Roster {what[:-1]}", gb, kind),
                ]
        figures = {"details": " ".join(details)}
    elif c.code == "C6":
        details = [quoted(p.detail, 80) for p in x.problems]
        details += [
            f"a line {quoted(o.label)} of an unknown kind" for o in x.other_lines
        ]
        figures = {
            "details": "I found pay lines I couldn't match: " + "; ".join(details) + "."
        }
    return check_question(c, items=items, figures=figures)


def _invalid_question(x: ExtractedInputs, invalid) -> Question:
    details, items = [], []
    for shift_id, _why in invalid:
        s = _shift(x, shift_id)
        details.append(
            f"Your shift on {show_date(s.date.value)} reads as {show_time(s.start.value)} to "
            f"{show_time(s.finish.value)}, which isn't a valid shift."
        )
        items += _shift_items(x, shift_id)
    result = CheckResult(code="invalid_times", passed=False, blocking=True)
    return check_question(result, items=items, figures={"details": " ".join(details)})


def _name(kind: LineKind) -> str:
    return LINE_NAMES[kind]


ENGINE_WORKED = re.compile(r"This shift is (\d+) minutes worked")
ENGINE_MINIMUM = re.compile(r"at least (\d+) hours")


def _cant_check_questions(
    ev: Evaluation, x: ExtractedInputs, rate_book: RateBook, settled: set[str]
) -> list[Question]:
    """One question or statement per can't-check reason (section 2.4)."""
    by_code: dict[CantCheckCode, list[tuple[PayResult, str]]] = defaultdict(list)
    for r in ev.results:
        if r.status is ResultStatus.CANT_CHECK:
            for reason in r.reasons:
                by_code[reason.code].append((r, reason.message))
    out = []
    if ev.monthly:
        out.append(
            cant_check_question(
                CantCheckCode.MONTHLY_PAY_PERIOD,
                dates=(x.period_start.value,),
                start=show_date(x.period_start.value),
                end=show_date(x.period_end.value),
            )
        )
    for code, hits in by_code.items():
        dates = [r.shift.date for r, _ in hits]
        if code is CantCheckCode.NO_RATES_FOR_DATE:
            words = {
                "first": show_date(rate_book.coverage_start),
                "last": show_date(rate_book.coverage_end),
            }
            for r, _ in hits:
                shift_id = x.roster[int(r.shift.id[1:]) - 1].shift_id
                target = f"shifts.{shift_id}.date"
                out.append(
                    cant_check_question(
                        code,
                        dates=[r.shift.date],
                        target=target,
                        items=_shift_items(x, shift_id, ("date",)),
                        asks=target not in settled,
                        **words,
                    )
                )
            continue
        words = {}
        if code is CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED:
            message = hits[0][1]
            worked = ENGINE_WORKED.search(message)
            minimum = ENGINE_MINIMUM.search(message)
            clauses = reason_clauses(code, message)
            words = {
                "worked": f"{show_hours(int(worked[1]))} hours" if worked else "short",
                "minimum": f"{minimum[1]} hours" if minimum else "a minimum",
                "clauses": " and ".join(f"cl. {c}" for c in clauses),
            }
        if code is CantCheckCode.NO_RATE_FOR_EMPLOYEE_DAY:
            words = {"classification": x.classification.value or "your classification"}
        target = (
            "first_full_pay_period_start"
            if code is CantCheckCode.RATE_CHANGE_PAY_PERIOD
            else None
        )
        asks = target not in settled if target else True
        out.append(
            cant_check_question(code, dates=dates, target=target, asks=asks, **words)
        )
    return out


def open_questions(
    ev: Evaluation, x: ExtractedInputs, rate_book: RateBook, settled: set[str]
) -> list[Question]:
    """Every open reason, in order. `settled`: targets the user has already
    answered "don't know" to, or confirmed, so they aren't asked again."""
    qs: list[Question] = []
    for m in ev.missing:
        shift = None
        merged = False
        parts = m.target.split(".")
        if parts[0] == "shifts" and len(parts) == 3:
            shift = _shift_label(x, parts[1])
        if parts[0] == "lines" and len(parts) == 3:
            merged = next(ln.merged for ln in x.lines if ln.kind.value == parts[1])
        qs.append(field_question(m, shift=shift, merged=merged))
    qs += [_check_question(c, x) for c in ev.failed]
    if ev.invalid:
        qs.append(_invalid_question(x, ev.invalid))
    if ev.outcome is Outcome.CANT_CHECK:
        qs += _cant_check_questions(ev, x, rate_book, settled)
    return ordered(qs)


# --- The run ------------------------------------------------------------------------------


@dataclass
class AgentRun:
    outcome: Outcome
    first_outcome: Outcome
    underpayment: Decimal | None
    expected_gross: Decimal | None
    inputs: ExtractedInputs  # layer 2, with the user's values
    rounds: tuple[Round, ...]
    supplied: tuple[Supplied, ...]
    confirmed_checks: tuple[str, ...]
    open_questions: tuple[Question, ...]  # what is still open at the end
    cant_check_codes: tuple[str, ...]
    result: ExplanationInput
    explanation: Explanation
    extraction: CaseExtraction | None = None
    log: list[dict] = field(default_factory=list)


SHIFT_FIELDS = {
    "date": "date",
    "start": "start time",
    "finish": "finish time",
    "meal_break": "meal break",
    "meal_break_start": "meal break start",
    "meal_break_end": "meal break end",
}


def _supplied_value(s: Supplied, x: ExtractedInputs) -> SuppliedValue:
    names = {
        "classification": "classification",
        "period_start": "pay period start",
        "period_end": "pay period end",
        "gross": "gross pay",
        "first_full_pay_period_start": "first full pay period from",
    }
    if s.target.startswith("shifts."):
        _, shift_id, name = s.target.split(".")
        field_name = (
            f"{SHIFT_FIELDS[name]} of "
            # a supplied date names its shift by its times, not by itself
            f"{_shift_label(x, shift_id, weekday=False, by_date=name != 'date')}"
        )
    else:
        field_name = names.get(
            s.target, s.target.replace("lines.", "").replace(".", " ").replace("_", " ")
        )
    value = _value_of(x, s.target)
    return SuppliedValue(field=field_name, value=value)


def _value_of(x: ExtractedInputs, target: str) -> str:
    """The parsed value the user gave, shown by code (never their raw text)."""
    if target == "classification":
        return str(x.classification.value)
    if target.startswith("lines."):
        _, kind, name = target.split(".")
        got = getattr(next(ln for ln in x.lines if ln.kind.value == kind), name)
    elif target.startswith("shifts."):
        _, shift_id, name = target.split(".")
        s = _shift(x, shift_id)
        if name == "meal_break":
            if not s.meal_break_start.present:
                return "no meal break"
            return (
                f"{time_text(s.meal_break_start.value)} to "
                f"{time_text(s.meal_break_end.value)}"
            )
        got = getattr(s, name)
    else:
        got = getattr(x, target)
    v = got.value
    # In the result's display forms (stage 6c fix 2).
    if isinstance(v, Decimal):
        return show_amount(v)
    if isinstance(v, date):
        return date_text(v)
    if hasattr(v, "hour"):
        return time_text(v)
    if isinstance(v, int) and target.endswith("quantity"):
        kind = LineKind(target.split(".")[1])
        return f"{show_hours(v)} hours" if kind in HOUR_KINDS else str(v)
    return str(v)


def build_result(
    ev: Evaluation,
    x: ExtractedInputs,
    open_qs: list[Question],
    supplied: list[Supplied],
    rate_book: RateBook,
) -> ExplanationInput:
    calculated = ev.outcome in (Outcome.CORRECT, Outcome.UNDERPAID)
    lines = build_lines(x, list(ev.results), rate_book) if calculated else ()
    if ev.outcome is Outcome.CANT_CHECK:
        reasons_from = [q for q in open_qs if q.code.startswith("cant_check.")]
    elif ev.outcome is Outcome.NEEDS_CONFIRMATION:
        reasons_from = open_qs
    else:
        reasons_from = []

    def clauses_of(q: Question):
        if not q.code.startswith("cant_check."):
            return ()
        code = CantCheckCode(q.code.removeprefix("cant_check."))
        message = next(
            (
                reason.message
                for r in ev.results
                for reason in r.reasons
                if reason.code is code
            ),
            "",
        )
        return reason_clauses(code, message)

    reasons = reason_results(reasons_from, clauses_of)
    present = x.employment_type.present and x.level.present
    return ExplanationInput(
        outcome=ev.outcome,
        headline=headline(ev.outcome, ev.underpayment),
        employment_type=x.employment_type.value if present else None,
        level=x.level.value if present else None,
        pay_period_start=x.period_start.value if x.period_start.present else None,
        pay_period_end=x.period_end.value if x.period_end.present else None,
        expected_gross=ev.expected_gross,
        paid_gross=x.gross.value if x.gross.present else None,
        underpayment=ev.underpayment if ev.outcome is Outcome.UNDERPAID else None,
        lines=lines,
        shifts=build_shifts(list(ev.results)) if ev.results else (),
        reasons=reasons,
        supplied=tuple(_supplied_value(s, x) for s in supplied),
        statements=(
            underpaid_statements(lines, ev.underpayment)
            if ev.outcome is Outcome.UNDERPAID
            else ()
        ),
        next_steps=next_steps(ev.outcome, reasons_from),
        clauses=cited(lines, reasons),
    )


def _reply_for(replies: Sequence[Reply], q: Question) -> str:
    return next((r.text for r in replies if r.target == q.target), "")


async def run_on_inputs(
    x: ExtractedInputs,
    *,
    user: User,
    rate_book: RateBook,
    calendar: HolidayCalendar,
    explainer: Explainer,
    extraction: CaseExtraction | None = None,
) -> AgentRun:
    """Steps 3-7, from layer 2."""
    confirmed: set[str] = set()
    settled: set[str] = set()  # "don't know", or a date confirmed
    supplied: list[Supplied] = []
    rounds: list[Round] = []
    bad: set[str] = set()
    log: list[dict] = []
    first_outcome = None
    for number in range(1, MAX_ROUNDS + 1):
        ev = evaluate(x, confirmed, rate_book, calendar)
        first_outcome = first_outcome or ev.outcome
        qs = [q for q in open_questions(ev, x, rate_book, settled) if q.asks]
        qs = [q for q in qs if q.target not in settled]
        if not qs:
            break
        qs = [reask(q) if q.target in bad else q for q in qs]
        replies = user.answer(qs)
        bad = set()
        for q in qs:
            text = _reply_for(replies, q)
            parsed = parse_reply(q, text)
            log.append(
                {
                    "round": number,
                    "question": q.code,
                    "target": q.target,
                    "reply": text,
                    "parsed": parsed.kind,
                }
            )
            if parsed.kind == "dont_know":
                settled.add(q.target)
            elif parsed.kind == "bad":
                bad.add(q.target)
            elif parsed.kind == "confirm":
                if q.target.startswith("check."):
                    confirmed.add(q.target.removeprefix("check."))
                else:
                    settled.add(q.target)  # e.g. a no_rates_for_date date is right
            elif parsed.kind == "corrections":
                for target, value in parsed.corrections.items():
                    x, s = apply_answer(
                        x, target, Parsed(kind="value", value=value), text, q.code
                    )
                    supplied.append(s)
            else:
                if q.answer_type is AnswerType.DOCUMENT:
                    bad.add(q.target)
                    continue
                x, s = apply_answer(x, q.target, parsed, text, q.code)
                supplied.append(s)
        rounds.append(Round(number=number, questions=tuple(qs), replies=tuple(replies)))
    ev = evaluate(x, confirmed, rate_book, calendar)
    first_outcome = first_outcome or ev.outcome
    still_open = open_questions(ev, x, rate_book, settled)
    result = build_result(ev, x, still_open, supplied, rate_book)
    explanation = await explainer.explain(result)
    codes = sorted(
        {reason.code.value for r in ev.results for reason in r.reasons}
        | ({CantCheckCode.MONTHLY_PAY_PERIOD.value} if ev.monthly else set())
        if ev.outcome is Outcome.CANT_CHECK
        else set()
    )
    return AgentRun(
        outcome=ev.outcome,
        first_outcome=first_outcome,
        underpayment=ev.underpayment
        if ev.outcome in (Outcome.CORRECT, Outcome.UNDERPAID)
        else None,
        expected_gross=ev.expected_gross,
        inputs=x,
        rounds=tuple(rounds),
        supplied=tuple(supplied),
        confirmed_checks=tuple(sorted(confirmed)),
        open_questions=tuple(still_open),
        cant_check_codes=tuple(codes),
        result=result,
        explanation=explanation,
        extraction=extraction,
        log=log,
    )


async def run_agent(
    payslip: Document,
    roster: Document,
    *,
    models: Mapping[str, Model],
    user: User,
    rate_book: RateBook,
    calendar: HolidayCalendar,
    explainer: Explainer,
    model_settings=None,
) -> AgentRun:
    """The whole flow, from the two documents."""
    extraction = await extract_case(payslip, roster, models, model_settings)
    x = normalise(extraction.payslip.output, extraction.roster.output)
    return await run_on_inputs(
        x,
        user=user,
        rate_book=rate_book,
        calendar=calendar,
        explainer=explainer,
        extraction=extraction,
    )
