"""check_shift: the one function the agent calls.

Design: docs/design/rules-engine.md sections 7, 8 and 9.

Steps:
1. Split the shift into segments (each with its own date and day kind).
2. Collect every "can't check" reason. If there are any, stop: the result
   has the reasons and no pay at all.
3. Look up the MAPD rate for each segment and group consecutive segments at
   the same rate into pay lines.
4. Count the late-night and early-morning additions.
5. Add up the unrounded amounts and round the total once, half up.

The engine does no rate maths: it multiplies published MAPD rates by
minutes worked and adds published addition amounts. The LLM never calls
anything else (decision 3).
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from itertools import groupby

from award_agent.rules.additions import count_additions, holiday_addition_reasons
from award_agent.rules.holidays import HolidayCalendar, HolidayStatus
from award_agent.rules.models import (
    CantCheckCode,
    CantCheckReason,
    DayKind,
    EmploymentType,
    PayLine,
    PayResult,
    ResultStatus,
    Segment,
    Shift,
)
from award_agent.rules.rates import RateBook
from award_agent.rules.segments import pay_for_minutes, split_shift

CENT = Decimal("0.01")

ASSUMPTIONS = (
    (
        "Workplace in metropolitan Melbourne, where Melbourne Cup Day is a public "
        "holiday (decision 22)."
    ),
    (
        "Unpaid time: only the shift's meal break, if one is given, is unpaid; "
        "every other minute between start and finish is paid (decision 28)."
    ),
    "All hours are ordinary hours: overtime is not checked.",
    "Adult employee, Restaurant Industry Award 2020 [MA000119].",
    "No agreement to add public holiday time to annual leave.",
    (
        "Pay is checked for the times worked, not rostering compliance: minimum "
        "daily hours and breaks (cl. 10.7(b), 15.1, 16.2) are not checked "
        "(decision 26)."
    ),
)

# Minimum payments (decision 25), in minutes.
CASUAL_MINIMUM_ENGAGEMENT = 120  # cl. 11.3
PUBLIC_HOLIDAY_MINIMUM = {  # cl. 24.4(a) and (b)
    EmploymentType.FULL_TIME: 240,
    EmploymentType.PART_TIME: 240,
    EmploymentType.CASUAL: 120,
}


def round_total(amount: Decimal) -> Decimal:
    """Round to the cent, half up (decision 13). Used once, on the total."""
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def _dates(dates: set[date]) -> str:
    return ", ".join(d.isoformat() for d in sorted(dates))


def _rate_change_years(rate_book: RateBook) -> set[int]:
    """Years in which a set of loaded rates starts on 1 July."""
    return {
        r.operative_from.year
        for r in rate_book.rates
        if (r.operative_from.month, r.operative_from.day) == (7, 1)
    }


def _hours(minutes: int) -> str:
    return f"{minutes // 60} hours"


def minimum_payment_reason(
    shift: Shift, segments: list[Segment]
) -> CantCheckReason | None:
    """A shift under a minimum payment the engine can't yet price (decision 25).

    Casual shifts under 2 hours (cl. 11.3), and public holiday work under the
    cl. 24.4 minimum. Public holiday work is the time worked on public holiday
    segments. One reason, naming every clause that applies.
    """
    clauses: list[str] = []
    minimum = 0
    if (
        shift.employment_type is EmploymentType.CASUAL
        and shift.minutes < CASUAL_MINIMUM_ENGAGEMENT
    ):
        clauses.append("cl. 11.3 (casual minimum engagement)")
        minimum = CASUAL_MINIMUM_ENGAGEMENT

    holiday_minutes = sum(
        seg.minutes for seg in segments if seg.day_kind is DayKind.PUBLIC_HOLIDAY
    )
    holiday_minimum = PUBLIC_HOLIDAY_MINIMUM[shift.employment_type]
    if 0 < holiday_minutes < holiday_minimum:
        sub = "b" if shift.employment_type is EmploymentType.CASUAL else "a"
        clauses.append(f"cl. 24.4({sub}) (public holiday minimum)")
        minimum = max(minimum, holiday_minimum)

    if not clauses:
        return None
    worked = f"This shift is {shift.minutes} minutes worked"
    if 0 < holiday_minutes < shift.minutes:
        worked += f", {holiday_minutes} of them on a public holiday"
    return CantCheckReason(
        code=CantCheckCode.MINIMUM_PAYMENT_UNRESOLVED,
        message=(
            f"{worked}, under the minimum payment in "
            f"{' and '.join(clauses)}: the employee must be paid for at least "
            f"{_hours(minimum)}. The engine does not yet work out the top-up for "
            f"the unworked time, because the award leaves its rate, additions and "
            f"timing open (decision 25)."
        ),
    )


def find_cant_check_reasons(
    shift: Shift,
    segments: list[Segment],
    rate_book: RateBook,
    calendar: HolidayCalendar,
) -> list[CantCheckReason]:
    """Every reason this shift can't be checked (design doc section 8).

    Empty means it is safe to calculate. One reason per code, listing the
    dates it applies to.
    """
    no_rates: set[date] = set()
    pay_period: set[date] = set()
    unconfirmed: set[date] = set()
    no_holiday_data: set[date] = set()
    missing_rates: set[tuple[DayKind, date]] = set()

    change_years = _rate_change_years(rate_book)
    first_full = shift.first_full_pay_period_start

    for seg in segments:
        on = seg.date
        if not rate_book.covers(on):
            no_rates.add(on)
        elif on.month == 7 and on.year in change_years:
            # Decision 20: new rates start from the first full pay period on
            # or after 1 July, which only the caller knows.
            if first_full is None:
                pay_period.add(on)
            elif on < first_full:
                no_rates.add(on)  # still on last year's rates: none loaded

        status = calendar.status(on)
        if status is HolidayStatus.UNCONFIRMED:
            unconfirmed.add(on)
        elif status is HolidayStatus.NO_DATA:
            no_holiday_data.add(on)

        # Rates are loaded for this date and the day kind is known, but the
        # rate for this employee and day kind is missing.
        if (
            seg.day_kind is not None
            and on not in no_rates
            and rate_book.hourly_rate(
                shift.employment_type, shift.level, seg.day_kind, on
            )
            is None
        ):
            missing_rates.add((seg.day_kind, on))

    reasons: list[CantCheckReason] = []
    if no_rates:
        reasons.append(
            CantCheckReason(
                code=CantCheckCode.NO_RATES_FOR_DATE,
                message=(
                    f"No rates loaded for this date ({_dates(no_rates)}). Rates are "
                    f"loaded from {rate_book.coverage_start.isoformat()} to "
                    f"{rate_book.coverage_end.isoformat()}; in July, only from the "
                    f"first full pay period on or after 1 July."
                ),
            )
        )
    if pay_period:
        reasons.append(
            CantCheckReason(
                code=CantCheckCode.RATE_CHANGE_PAY_PERIOD,
                message=(
                    f"New award rates start from the first full pay period on or "
                    f"after 1 July, not from 1 July itself. This shift is in July "
                    f"({_dates(pay_period)}): give the start date of that pay period "
                    f"to check it."
                ),
            )
        )
    if unconfirmed:
        reasons.append(
            CantCheckReason(
                code=CantCheckCode.HOLIDAY_UNCONFIRMED,
                message=(
                    f"It is not yet known whether {_dates(unconfirmed)} is a public "
                    f"holiday: the Friday before the AFL Grand Final has not been "
                    f"confirmed for that year (decision 7)."
                ),
            )
        )
    if no_holiday_data:
        reasons.append(
            CantCheckReason(
                code=CantCheckCode.NO_HOLIDAY_DATA,
                message=(
                    f"No public holiday data is loaded for {_dates(no_holiday_data)}."
                ),
            )
        )
    if missing_rates:
        listed = ", ".join(
            f"{day_kind.value} {on.isoformat()}"
            for day_kind, on in sorted(missing_rates, key=lambda x: x[1])
        )
        reasons.append(
            CantCheckReason(
                code=CantCheckCode.NO_RATE_FOR_EMPLOYEE_DAY,
                message=(
                    f"No rate is loaded for a {shift.employment_type.value} "
                    f"{shift.level.value} employee on: {listed}."
                ),
            )
        )
    reasons.extend(holiday_addition_reasons(segments))
    minimum = minimum_payment_reason(shift, segments)
    if minimum is not None:
        reasons.append(minimum)
    return reasons


def _pay_lines(
    shift: Shift, segments: list[Segment], rate_book: RateBook
) -> list[PayLine]:
    """One line per run of consecutive segments at the same MAPD rate."""
    rated = []
    for seg in segments:
        # find_cant_check_reasons rules both of these out first; if they still
        # happen, fail loudly rather than guess.
        if seg.day_kind is None:
            raise ValueError(
                f"Segment on {seg.date} has no day kind: report 'can't check' first"
            )
        rate = rate_book.hourly_rate(
            shift.employment_type, shift.level, seg.day_kind, seg.date
        )
        if rate is None:
            raise ValueError(
                f"no rate for {shift.employment_type.value} {shift.level.value} "
                f"{seg.day_kind.value} on {seg.date}: report 'can't check' first"
            )
        rated.append((rate, seg))

    lines = []
    for rate, group in groupby(rated, key=lambda pair: pair[0]):
        minutes = sum(seg.minutes for _, seg in group)
        lines.append(
            PayLine(
                day_kind=rate.day_kind,
                minutes=minutes,
                hours=Decimal(minutes) / 60,
                rate=rate.hourly,
                amount=pay_for_minutes(rate.hourly, minutes),
                rate_source=rate,
            )
        )
    return lines


def check_shift(
    shift: Shift, rate_book: RateBook, calendar: HolidayCalendar
) -> PayResult:
    """Check one shift. Returns CALCULATE with pay, or CANT_CHECK with reasons."""
    segments = split_shift(shift, calendar)

    reasons = find_cant_check_reasons(shift, segments, rate_book, calendar)
    if reasons:
        return PayResult(
            shift=shift,
            status=ResultStatus.CANT_CHECK,
            reasons=tuple(reasons),
            assumptions=ASSUMPTIONS,
        )

    lines = _pay_lines(shift, segments, rate_book)
    additions = count_additions(segments, rate_book)
    total_unrounded = sum((line.amount for line in lines), Decimal(0)) + sum(
        (a.amount for a in additions), Decimal(0)
    )
    return PayResult(
        shift=shift,
        status=ResultStatus.CALCULATE,
        lines=tuple(lines),
        additions=tuple(additions),
        total_unrounded=total_unrounded,
        total=round_total(total_unrounded),
        assumptions=ASSUMPTIONS,
    )
