"""Split a shift into segments by date and addition window.

Design: docs/design/rules-engine.md section 4.

Each hour is paid at the rate for the day and time it is worked; hours after
midnight take the next day's rate (decision 11). So a shift is cut wherever
the rate or an addition can change: at midnight, 06:00 and 22:00.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal
from itertools import pairwise

from award_agent.rules.holidays import HolidayCalendar
from award_agent.rules.models import AdditionKind, Segment, Shift

# Award cl. 24.2 windows. A test checks these against the additions data.
LATE_NIGHT_START = time(22, 0)  # late night: 22:00 to midnight
EARLY_MORNING_END = time(6, 0)  # early morning: midnight to 06:00

_CUT_TIMES = (time(0, 0), EARLY_MORNING_END, LATE_NIGHT_START)


def _window(start: time) -> AdditionKind | None:
    """The window a segment is in, from its start (segments never cross a cut)."""
    if start >= LATE_NIGHT_START:
        return AdditionKind.LATE_NIGHT
    if start < EARLY_MORNING_END:
        return AdditionKind.EARLY_MORNING
    return None


def split_shift(shift: Shift, calendar: HolidayCalendar) -> list[Segment]:
    """Cut a shift at midnight, 06:00 and 22:00.

    Each segment gets its own date and its day kind from the calendar
    (None if the calendar can't say: the engine turns that into "can't check").
    The meal break, if any, is cut out: no segment covers it (decision 28).
    """
    start, end = shift.start_datetime, shift.end_datetime
    b_start, b_end = shift.meal_break_start_datetime, shift.meal_break_end_datetime
    cuts = {start, end}
    if b_start is not None and b_end is not None:
        cuts |= {b_start, b_end}
    day = start.date()
    while day <= end.date():
        for t in _CUT_TIMES:
            cut = datetime.combine(day, t)
            if start < cut < end:
                cuts.add(cut)
        day += timedelta(days=1)

    points = sorted(cuts)
    return [
        Segment(
            start=a,
            end=b,
            date=a.date(),
            day_kind=calendar.day_kind(a.date()),
            window=_window(a.time()),
            minutes=int((b - a).total_seconds()) // 60,
        )
        for a, b in pairwise(points)
        if b_start is None or b_end is None or not (b_start <= a and b <= b_end)
    ]


def pay_for_minutes(rate: Decimal, minutes: int) -> Decimal:
    """Pay for minutes worked at an hourly rate, unrounded.

    Works from minutes, never from rounded hours: 20 minutes is not 0.33 hours.
    Only the shift total is rounded, once (decision 13).
    """
    return rate * minutes / 60
