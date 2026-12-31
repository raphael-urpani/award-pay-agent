"""Late-night and early-morning additions (award cl. 24.2).

Design: docs/design/rules-engine.md section 6.

- Paid Monday to Friday only.
- Per hour or part of an hour (decision 12): for each date and window, the
  minutes actually worked are rounded up to whole hours (decision 18).
- The day that counts is the day the minutes are worked (decision 11).
- On a weekday public holiday it is not yet known whether they apply
  (decision 19): holiday_addition_reasons() reports that as "can't check".
"""

from collections import defaultdict
from datetime import date

from award_agent.rules.models import (
    AdditionKind,
    AdditionLine,
    CantCheckCode,
    CantCheckReason,
    DayKind,
    Segment,
)
from award_agent.rules.rates import RateBook


def _ceil_hours(minutes: int) -> int:
    return -(-minutes // 60)


def count_additions(segments: list[Segment], rate_book: RateBook) -> list[AdditionLine]:
    """Additions earned by a shift's segments, one line per date and window.

    Only weekday (non-holiday) segments earn additions. Call this after
    checking for "can't check" reasons: a segment whose day kind is unknown,
    or a date with no addition amount loaded, raises ValueError instead of
    guessing.
    """
    minutes: dict[tuple[AdditionKind, date], int] = defaultdict(int)
    for seg in segments:
        if seg.window is None:
            continue
        if seg.day_kind is None:
            raise ValueError(
                f"Segment on {seg.date} has no day kind: report 'can't check' first"
            )
        if seg.day_kind is DayKind.WEEKDAY:
            minutes[(seg.window, seg.date)] += seg.minutes

    lines = []
    for (kind, on), worked in sorted(minutes.items(), key=lambda kv: kv[0][1]):
        amount_each = rate_book.addition(kind, on)
        if amount_each is None:
            raise ValueError(f"no {kind} addition loaded for {on}")
        count = _ceil_hours(worked)
        lines.append(
            AdditionLine(
                kind=kind,
                date=on,
                minutes=worked,
                count=count,
                amount_each=amount_each,
                amount=amount_each * count,
            )
        )
    return lines


def holiday_addition_reasons(segments: list[Segment]) -> list[CantCheckReason]:
    """Decision 19: minutes in a window on a Monday-Friday public holiday
    can't be checked yet. Returns at most one reason per shift."""
    dates = sorted(
        {
            seg.date
            for seg in segments
            if seg.window is not None
            and seg.day_kind is DayKind.PUBLIC_HOLIDAY
            and seg.date.weekday() < 5
        }
    )
    if not dates:
        return []
    listed = ", ".join(d.isoformat() for d in dates)
    return [
        CantCheckReason(
            code=CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED,
            message=(
                f"Part of this shift is between 10pm and 6am on a weekday public "
                f"holiday ({listed}). It is not yet confirmed whether the late-night "
                f"or early-morning additions apply on top of the public holiday rate "
                f"(award cl. 24.3), so this shift can't be checked yet."
            ),
        )
    ]
