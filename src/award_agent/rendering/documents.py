"""Build each document's truth from agent_inputs(case) (extraction design 2).

The truth is built first, and the PDF is drawn from it, so every string on
the page is a string in the truth. Layout C splits a casual's ordinary line
into a base line and a loading line that add up exactly (decision 31).
"""

from datetime import datetime, timedelta
from decimal import Decimal

from award_agent.rendering import text
from award_agent.rendering.choose import Choice, Format, GapField
from award_agent.rendering.truth import (
    Component,
    Gap,
    PayslipTruth,
    Printed,
    Reason,
    RosterTruth,
    Shown,
    TruthLine,
    TruthShift,
    absent,
    not_in_layout,
    printed,
)
from award_agent.rules.models import DayKind, EmploymentType, Level
from award_agent.rules.rates import RateBook
from award_agent.synthetic.load import AgentInputs
from award_agent.synthetic.models import ADDITION_KINDS, LineKind, PayslipLine
from award_agent.synthetic.payslip import round_line

# --- Payslips --------------------------------------------------------------------

DATE_STYLE = {"A": text.iso_date, "B": text.dmy_date, "C": text.long_date}


def _money(layout: str, amount: Decimal, *, rate: bool = False) -> str:
    if layout == "B":
        return text.money(amount, dollar=False, commas=False, places=4 if rate else 2)
    return text.money(amount)


def _quantity(layout: str, line: PayslipLine) -> str:
    if line.kind in ADDITION_KINDS:
        return f"× {line.count}" if layout == "C" else str(line.count)
    if layout == "B":
        return text.hours_hmm(line.minutes)
    return text.hours_decimal(line.minutes)


def _weekday_rates(
    rate_book: RateBook, kind: EmploymentType, on
) -> dict[Decimal, Level]:
    rates = {}
    for level in Level:
        rate = rate_book.hourly_rate(kind, level, DayKind.WEEKDAY, on)
        if rate is None:
            raise ValueError(f"no weekday rate for {kind.value} {level.value} on {on}")
        rates[rate.hourly] = level
    return rates


def _split_ordinary(
    line: PayslipLine, inputs: AgentInputs, rate_book: RateBook
) -> tuple[TruthLine, ...]:
    """Layout C: the base line, rounded as usual, and a loading line whose rate
    is full rate - base rate and whose amount is full amount - base amount
    (decision 31). Both rates come from the rate book."""
    on = min(inputs.pay_period.start, rate_book.coverage_end)
    casual = _weekday_rates(rate_book, EmploymentType.CASUAL, on)
    base_rates = _weekday_rates(rate_book, EmploymentType.PART_TIME, on)
    if set(casual) & set(base_rates):
        raise ValueError(
            "a casual rate equals a base rate: layout C can't tell them apart"
        )
    qty = printed(_quantity("C", line))
    if line.rate in base_rates:
        # Paid at the base rate with no loading: there is nothing to split.
        return (
            TruthLine(
                kind=line.kind,
                component=Component.BASE,
                label=printed(text.BASE_LABEL),
                quantity=qty,
                rate=printed(_money("C", line.rate, rate=True)),
                amount=printed(_money("C", line.amount)),
            ),
        )
    if line.rate not in casual:
        raise ValueError(f"ordinary rate {line.rate} is not a casual or base rate")
    base_rate = next(r for r, lv in base_rates.items() if lv is casual[line.rate])
    base_amount = round_line(Decimal(line.minutes) * base_rate / 60)
    return (
        TruthLine(
            kind=line.kind,
            component=Component.BASE,
            label=printed(text.BASE_LABEL),
            quantity=qty,
            rate=printed(_money("C", base_rate, rate=True)),
            amount=printed(_money("C", base_amount)),
        ),
        TruthLine(
            kind=line.kind,
            component=Component.LOADING,
            label=printed(text.LOADING_LABEL),
            quantity=qty,
            rate=printed(_money("C", line.rate - base_rate, rate=True)),
            amount=printed(_money("C", line.amount - base_amount)),
        ),
    )


def payslip_truth(
    inputs: AgentInputs, choice: Choice, rate_book: RateBook
) -> PayslipTruth:
    layout = choice.payslip_layout
    if layout == "C" and inputs.employment_type is not EmploymentType.CASUAL:
        raise ValueError("payslip layout C is for casual employees")
    slip = inputs.payslip
    lines: list[TruthLine] = []
    for line in slip.lines:
        if layout == "C" and line.kind is LineKind.ORDINARY:
            lines.extend(_split_ordinary(line, inputs, rate_book))
            continue
        lines.append(
            TruthLine(
                kind=line.kind,
                label=printed(text.PAYSLIP_LABELS[layout][line.kind]),
                quantity=printed(_quantity(layout, line)),
                rate=printed(_money(layout, line.rate, rate=True)),
                amount=printed(_money(layout, line.amount)),
            )
        )
    as_date = DATE_STYLE[layout]
    return PayslipTruth(
        layout=layout,
        format=choice.format,
        employer_code=printed(slip.employer_code),
        employee_code=printed(slip.employee_code),
        classification=printed(
            text.classification(layout, inputs.employment_type, inputs.level)
        ),
        period_start=printed(as_date(slip.period_start)),
        period_end=printed(as_date(slip.period_end)),
        pay_date=printed(as_date(slip.pay_date)),
        frequency=(
            not_in_layout()
            if layout == "B"
            else printed(text.frequency(inputs.pay_period.frequency.value))
        ),
        lines=tuple(lines),
        gross=printed(_money(layout, slip.gross)),
    )


# --- Rosters ---------------------------------------------------------------------

ROSTER_DATE = {"A": text.iso_date, "B": text.short_date, "C": text.dmy_date}
ROSTER_PERIOD = {"A": text.iso_date, "B": text.long_date, "C": text.dmy_date}
ROSTER_TIME = {"A": text.time_24, "B": text.time_12, "C": text.time_hhmm}


def _worked_minutes(shift) -> int:
    start = datetime.combine(shift.date, shift.start)
    finish = datetime.combine(shift.date, shift.finish)
    if finish <= start:
        finish += timedelta(days=1)
    minutes = int((finish - start).total_seconds() // 60)
    if shift.meal_break_start is not None:
        b0 = datetime.combine(shift.date, shift.meal_break_start)
        b1 = datetime.combine(shift.date, shift.meal_break_end)
        if b0 < start:
            b0, b1 = b0 + timedelta(days=1), b1 + timedelta(days=1)
        if b1 <= b0:
            b1 += timedelta(days=1)
        minutes -= int((b1 - b0).total_seconds() // 60)
    return minutes


def roster_truth(inputs: AgentInputs, choice: Choice) -> RosterTruth:
    layout = choice.roster_layout
    as_time = ROSTER_TIME[layout]
    shifts = []
    for s in inputs.roster:
        has_break = s.meal_break_start is not None
        shifts.append(
            TruthShift(
                date=printed(ROSTER_DATE[layout](s.date)),
                start=printed(as_time(s.start)),
                finish=printed(as_time(s.finish)),
                meal_break_start=printed(as_time(s.meal_break_start))
                if has_break
                else absent(),
                meal_break_end=printed(as_time(s.meal_break_end))
                if has_break
                else absent(),
                hours_shown=(
                    printed(text.hours_decimal(_worked_minutes(s)))
                    if layout == "A"
                    else not_in_layout()
                ),
            )
        )
    return RosterTruth(
        layout=layout,
        format=choice.format,
        employee_code=printed(inputs.payslip.employee_code),
        classification=printed(
            text.classification(layout, inputs.employment_type, inputs.level)
        ),
        period_start=printed(ROSTER_PERIOD[layout](inputs.pay_period.start)),
        period_end=printed(ROSTER_PERIOD[layout](inputs.pay_period.end)),
        shifts=tuple(shifts),
    )


# --- Deliberate gaps (design 2.3) -----------------------------------------------


def _hide(field: Printed, how: Shown) -> Printed:
    return Printed(status=how, text=field.text, reason=Reason.GAP)


def apply_gap(
    payslip: PayslipTruth, roster: RosterTruth, choice: Choice
) -> tuple[PayslipTruth, RosterTruth]:
    """Leave out (PDF, scan) or cover (photo) the field the choice names."""
    pick = choice.gap
    if pick is None:
        return payslip, roster
    how = Shown.OBSCURED if choice.format is Format.PHOTO else Shown.MISSING
    gap_of = {"needed": pick.needed, "shown": how}
    if pick.field is GapField.SHIFT_FINISH:
        i = pick.index % len(roster.shifts)
        shifts = list(roster.shifts)
        shifts[i] = shifts[i].model_copy(
            update={"finish": _hide(shifts[i].finish, how)}
        )
        gap = Gap(field=f"shifts[{i}].finish", **gap_of)
        return payslip, roster.model_copy(
            update={"shifts": tuple(shifts), "gaps": (gap,)}
        )
    if pick.field in (GapField.LINE_RATE, GapField.LINE_AMOUNT):
        i = pick.index % len(payslip.lines)
        name = "rate" if pick.field is GapField.LINE_RATE else "amount"
        lines = list(payslip.lines)
        lines[i] = lines[i].model_copy(
            update={name: _hide(getattr(lines[i], name), how)}
        )
        gap = Gap(field=f"lines[{i}].{name}", **gap_of)
        return payslip.model_copy(
            update={"lines": tuple(lines), "gaps": (gap,)}
        ), roster
    target, name = {
        GapField.GROSS: ("payslip", "gross"),
        GapField.PAY_DATE: ("payslip", "pay_date"),
        GapField.PAYSLIP_EMPLOYEE_CODE: ("payslip", "employee_code"),
        GapField.ROSTER_EMPLOYEE_CODE: ("roster", "employee_code"),
        GapField.ROSTER_CLASSIFICATION: ("roster", "classification"),
    }[pick.field]
    doc = payslip if target == "payslip" else roster
    doc = doc.model_copy(
        update={
            name: _hide(getattr(doc, name), how),
            "gaps": (Gap(field=name, **gap_of),),
        }
    )
    return (doc, roster) if target == "payslip" else (payslip, doc)
