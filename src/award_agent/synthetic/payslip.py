"""Payslips built the way payroll builds them (design section 4.3).

The expected payslip comes from the engine's unrounded amounts: add them up
per payslip line, round each line once (half up), and take gross as the sum
of the rounded lines. check_shift is called once per roster shift, with its
meal break (decision 28). Nothing here looks up or works out a rate: every
rate and amount comes from the engine's results.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal

from award_agent.rules.engine import check_shift
from award_agent.rules.holidays import HolidayCalendar
from award_agent.rules.models import AdditionKind, DayKind, Frozen, ResultStatus
from award_agent.rules.rates import RateBook
from award_agent.synthetic.models import (
    HOUR_KINDS,
    LINE_ORDER,
    Answer,
    Case,
    Employee,
    Employer,
    LineKind,
    Meta,
    PayPeriod,
    Payslip,
    PayslipLine,
    PlantedError,
    Roster,
    ShiftAnswer,
    Verdict,
)

CENT = Decimal("0.01")

DAY_KIND_LINE = {
    DayKind.WEEKDAY: LineKind.ORDINARY,
    DayKind.SATURDAY: LineKind.SATURDAY,
    DayKind.SUNDAY: LineKind.SUNDAY,
    DayKind.PUBLIC_HOLIDAY: LineKind.PUBLIC_HOLIDAY,
}
ADDITION_LINE = {
    AdditionKind.LATE_NIGHT: LineKind.LATE_NIGHT,
    AdditionKind.EARLY_MORNING: LineKind.EARLY_MORNING,
}


def round_line(amount: Decimal) -> Decimal:
    """Round one payslip line to the cent, half up, once (design section 4.3)."""
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


class LedgerLine(Frozen):
    """One payslip line before rounding: minutes (or a count) at one rate."""

    quantity: int  # minutes for an hours line, count for an addition line
    rate: Decimal  # hourly rate, or amount each

    def amount(self, kind: LineKind) -> Decimal:
        if kind in HOUR_KINDS:
            return self.rate * self.quantity / 60
        return self.rate * self.quantity


Ledger = Mapping[LineKind, LedgerLine]


# --- From roster to engine results ---------------------------------------------


def price_roster(
    employee: Employee,
    pay_period: PayPeriod,
    roster: Roster,
    rate_book: RateBook,
    calendar: HolidayCalendar,
) -> tuple[ShiftAnswer, ...]:
    """check_shift once per roster shift; the results copied as answers."""
    answers = []
    for rs in roster.shifts:
        result = check_shift(rs.to_shift(employee, pay_period), rate_book, calendar)
        answers.append(
            ShiftAnswer(
                shift_id=rs.shift_id,
                status=result.status,
                expected_pay=result.total,
                reasons=tuple(r.code for r in result.reasons),
                pay_lines=result.lines,
                additions=result.additions,
            )
        )
    return tuple(answers)


def _header(employee: Employee, employer: Employer, pay_period: PayPeriod) -> dict:
    return {
        "period_start": pay_period.start,
        "period_end": pay_period.end,
        "pay_date": pay_period.pay_date,
        "employee_code": employee.code,
        "classification": employee.classification,
        "employer_code": employer.code,
    }


def _calculated(answers: Sequence[ShiftAnswer]) -> bool:
    return all(a.status is ResultStatus.CALCULATE for a in answers)


def expected_payslip(
    employee: Employee,
    employer: Employer,
    pay_period: PayPeriod,
    answers: Sequence[ShiftAnswer],
) -> Payslip | None:
    """Design section 4.3, steps 1-4. None if any shift can't be checked."""
    if not _calculated(answers):
        return None
    unrounded: dict[LineKind, Decimal] = defaultdict(Decimal)
    ledger = ledger_from_answers(answers)
    for answer in answers:
        for pl in answer.pay_lines:
            unrounded[DAY_KIND_LINE[pl.day_kind]] += pl.amount
        for add in answer.additions:
            unrounded[ADDITION_LINE[add.kind]] += add.amount
    lines = tuple(
        _line(kind, ledger[kind], round_line(unrounded[kind]))
        for kind in LINE_ORDER
        if kind in ledger
    )
    return Payslip(
        **_header(employee, employer, pay_period),
        lines=lines,
        gross=sum((ln.amount for ln in lines), Decimal("0.00")),
    )


def ledger_from_answers(answers: Sequence[ShiftAnswer]) -> dict[LineKind, LedgerLine]:
    """Minutes (or counts) per payslip line, at the engine's rates.

    Every line has one rate: the engine's rate for the same employee and day
    kind within one pay period. Two rates on one line raise ValueError.
    """
    quantity: dict[LineKind, int] = defaultdict(int)
    rates: dict[LineKind, set[Decimal]] = defaultdict(set)
    for answer in answers:
        if answer.status is not ResultStatus.CALCULATE:
            raise ValueError(
                f"shift {answer.shift_id} can't be checked: no payslip line"
            )
        for pl in answer.pay_lines:
            kind = DAY_KIND_LINE[pl.day_kind]
            quantity[kind] += pl.minutes
            rates[kind].add(pl.rate)
        for add in answer.additions:
            kind = ADDITION_LINE[add.kind]
            quantity[kind] += add.count
            rates[kind].add(add.amount_each)
    ledger = {}
    for kind in LINE_ORDER:
        if quantity[kind] == 0:
            continue
        if len(rates[kind]) != 1:
            raise ValueError(f"{kind.value} line has more than one rate: {rates[kind]}")
        ledger[kind] = LedgerLine(quantity=quantity[kind], rate=rates[kind].pop())
    return ledger


def _line(kind: LineKind, entry: LedgerLine, amount: Decimal) -> PayslipLine:
    if kind in HOUR_KINDS:
        return PayslipLine(
            kind=kind, minutes=entry.quantity, rate=entry.rate, amount=amount
        )
    return PayslipLine(kind=kind, count=entry.quantity, rate=entry.rate, amount=amount)


def payslip_from_ledger(
    employee: Employee,
    employer: Employer,
    pay_period: PayPeriod,
    ledger: Ledger,
) -> Payslip:
    """A payroll-style payslip: each line is quantity x rate, rounded once.

    Lines with zero minutes or count are left out (design section 4.1).
    """
    lines = tuple(
        _line(kind, ledger[kind], round_line(ledger[kind].amount(kind)))
        for kind in LINE_ORDER
        if kind in ledger and ledger[kind].quantity > 0
    )
    return Payslip(
        **_header(employee, employer, pay_period),
        lines=lines,
        gross=sum((ln.amount for ln in lines), Decimal("0.00")),
    )


# --- Cases ---------------------------------------------------------------------


def build_correct_case(
    *,
    case_id: str,
    employee: Employee,
    employer: Employer,
    pay_period: PayPeriod,
    roster: Roster,
    rate_book: RateBook,
    calendar: HolidayCalendar,
    meta: Meta,
) -> Case:
    """A case whose payslip is correct.

    The payslip is built payroll-style from the ledger (minutes x rate per
    line); the expected payslip from the engine's unrounded amounts. The Case
    is only made if the two agree to the cent.
    """
    answers = price_roster(employee, pay_period, roster, rate_book, calendar)
    expected = expected_payslip(employee, employer, pay_period, answers)
    if expected is None:
        raise ValueError(f"case {case_id} has a shift that can't check")
    paid = payslip_from_ledger(
        employee, employer, pay_period, ledger_from_answers(answers)
    )
    if paid != expected:
        raise ValueError(
            f"case {case_id}: payroll payslip differs from expected payslip"
        )
    return Case(
        case_id=case_id,
        employee=employee,
        employer=employer,
        pay_period=pay_period,
        roster=roster,
        payslip=paid,
        answer=Answer(
            expected_verdict=Verdict.CORRECT,
            shifts=answers,
            expected_payslip=expected,
            expected_gross=expected.gross,
            paid_gross=paid.gross,
            underpayment=expected.gross - paid.gross,
        ),
        meta=meta,
    )


def with_planted_errors(
    case: Case, payslip: Payslip, errors: Sequence[PlantedError]
) -> Case:
    """The same case with a wrong payslip; the Answer validator checks that
    the underpayment equals the sum of the dollar effects to the cent."""
    if not errors:
        raise ValueError("an underpaid case needs at least one planted error")
    expected_gross = case.answer.expected_gross
    if expected_gross is None:
        raise ValueError("a can't-check case can't have planted errors")
    answer = case.answer.model_copy(
        update={
            "expected_verdict": Verdict.UNDERPAID,
            "paid_gross": payslip.gross,
            "planted_errors": tuple(errors),
            "underpayment": expected_gross - payslip.gross,
        }
    )
    return Case.model_validate(
        {
            **case.model_dump(),
            "payslip": payslip.model_dump(),
            "answer": answer.model_dump(),
        }
    )
