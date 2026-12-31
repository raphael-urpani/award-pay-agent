"""Decision 45: the rate-change date from the payslip's own pay period.

The pay guide says new rates apply from "The first full pay period starting
on or after 01 July 2026". The engine alone can't know when that is
(decision 20), so it takes the date as an input. The agent and the answer
key have the pay period's own dates, which settle it for any weekly or
fortnightly period that has July days:

- it starts on or after 1 July: it is itself a full pay period starting on
  or after 1 July, so the first one is this period or an earlier one in the
  same cycle. Every shift in it is at the new rates;
- it starts before 1 July: the first full pay period is the next one, which
  starts the day after this one ends. Its July shifts are on last year's
  rates, which aren't loaded: can't check (no rates loaded for the date).

The cycle is taken as regular (each period follows the last with no gap);
for the engine only the side of the period start it falls on matters.
"""

from datetime import date, timedelta

PERIOD_LENGTH = {"weekly": 7, "fortnightly": 14}


def first_full_from_period(start: date, end: date, frequency) -> date | None:
    """The start of the first full pay period on or after 1 July, from a
    weekly or fortnightly period with July days; None if the period has no
    July day, or its length isn't 7 or 14 days, or doesn't match the printed
    frequency (then the dates themselves are in doubt: check C3)."""
    days = (end - start).days + 1
    if days not in (7, 14):
        return None
    if frequency is not None and PERIOD_LENGTH[str(frequency)] != days:
        return None
    july_days = [
        start + timedelta(days=n)
        for n in range(days)
        if (start + timedelta(days=n)).month == 7
    ]
    if not july_days:
        return None
    july = date(july_days[0].year, 7, 1)
    step = timedelta(days=days)
    if start < july:
        return start + step  # the next period: the day after this one ends
    first = start
    while first - step >= july:
        first -= step
    return first
