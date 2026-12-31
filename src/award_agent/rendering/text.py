"""How each layout writes dates, times, hours, money and classifications
(extraction design 2.1). Formatting only: every number comes from
agent_inputs(case) or the rate book, never from the answer.
"""

from datetime import date, time
from decimal import Decimal

from award_agent.rules.models import EmploymentType, Level
from award_agent.synthetic.models import LineKind

TYPE_NAME = {
    EmploymentType.FULL_TIME: "Full-time",
    EmploymentType.PART_TIME: "Part-time",
    EmploymentType.CASUAL: "Casual",
}

PAYSLIP_LABELS = {
    "A": {
        LineKind.ORDINARY: "Ordinary hours",
        LineKind.SATURDAY: "Saturday",
        LineKind.SUNDAY: "Sunday",
        LineKind.PUBLIC_HOLIDAY: "Public holiday",
        LineKind.LATE_NIGHT: "Late night addition",
        LineKind.EARLY_MORNING: "Early morning addition",
    },
    "B": {
        LineKind.ORDINARY: "Base rate",
        LineKind.SATURDAY: "Weekend penalty – Sat",
        LineKind.SUNDAY: "Weekend penalty – Sun",
        LineKind.PUBLIC_HOLIDAY: "PH rate",
        LineKind.LATE_NIGHT: "Late night penalty",
        LineKind.EARLY_MORNING: "Early morning penalty",
    },
    "C": {
        LineKind.ORDINARY: "Ordinary hours",
        LineKind.SATURDAY: "Saturday",
        LineKind.SUNDAY: "Sunday",
        LineKind.PUBLIC_HOLIDAY: "Public holiday",
        LineKind.LATE_NIGHT: "Late night allowance",
        LineKind.EARLY_MORNING: "Early morning allowance",
    },
}
BASE_LABEL = "Ordinary hours (base rate)"
LOADING_LABEL = "Casual loading 25%"  # decision 31: the label, not the exact percentage

MONTH = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]
DAY = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def iso_date(d: date) -> str:
    return d.isoformat()  # 2026-11-03


def dmy_date(d: date) -> str:
    return f"{d.day:02d}/{d.month:02d}/{d.year}"  # 03/11/2026


def long_date(d: date) -> str:
    return f"{d.day} {MONTH[d.month - 1]} {d.year}"  # 3 Nov 2026


def short_date(d: date) -> str:
    return f"{DAY[d.weekday()]} {d.day} {MONTH[d.month - 1]}"  # Tue 3 Nov (no year)


def time_24(t: time) -> str:
    return f"{t.hour:02d}:{t.minute:02d}"  # 18:30


def time_12(t: time) -> str:
    hour = t.hour % 12 or 12
    return f"{hour}:{t.minute:02d} {'am' if t.hour < 12 else 'pm'}"  # 6:30 pm


def time_hhmm(t: time) -> str:
    return f"{t.hour:02d}{t.minute:02d}"  # 1830


def hours_decimal(minutes: int) -> str:
    if minutes % 15:
        raise ValueError(f"{minutes} minutes is not a whole quarter hour")
    return f"{Decimal(minutes) / 60:.2f}"  # 6.75


def hours_hmm(minutes: int) -> str:
    return f"{minutes // 60}:{minutes % 60:02d}"  # 6:45


def money(
    amount: Decimal, *, dollar: bool = True, commas: bool = True, places: int = 2
) -> str:
    text = f"{amount:,.{places}f}" if commas else f"{amount:.{places}f}"
    return f"${text}" if dollar else text


def classification(style: str, kind: EmploymentType, level: Level) -> str:
    name = TYPE_NAME[kind]
    if style == "A":
        return f"{name} {level.value}"  # Casual Level 2
    if style == "B":
        return f"{level.value} ({name})"  # Level 2 (Casual)
    short = (
        "Introductory"
        if level is Level.INTRODUCTORY
        else level.value.replace("Level ", "L")
    )
    return f"{name} – {short}"  # Casual – L2


def frequency(value: str) -> str:
    return value.capitalize()  # Weekly, Fortnightly
