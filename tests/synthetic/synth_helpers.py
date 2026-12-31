"""Sample employees, pay periods and rosters for the synthetic tests.

The rosters are inputs only. Every amount the tests compare comes from the
engine (check_shift), the rate book, or the design doc, never from here.
"""

from datetime import date, time

from award_agent.rules.models import EmploymentType, Level
from award_agent.synthetic.models import (
    GENERATOR_VERSION,
    Employee,
    Employer,
    Frequency,
    Meta,
    PayPeriod,
    Roster,
    RosterShift,
)
from award_agent.synthetic.payslip import build_correct_case

EMPLOYER = Employer(code="ER-01", name="Synthetic Restaurant 01")
META = Meta(generator_version=GENERATOR_VERSION, seed=None, tags=("test",))

# Monday 10 August 2026 to Sunday 16 August 2026: no public holidays.
AUG_WEEK = PayPeriod(
    start=date(2026, 8, 10),
    end=date(2026, 8, 16),
    frequency=Frequency.WEEKLY,
    pay_date=date(2026, 8, 19),
)
# Monday 2 November 2026 to Sunday 8 November: Melbourne Cup on Tuesday 3rd.
CUP_WEEK = PayPeriod(
    start=date(2026, 11, 2),
    end=date(2026, 11, 8),
    frequency=Frequency.WEEKLY,
    pay_date=date(2026, 11, 11),
)


def t(text: str | None) -> time | None:
    return time.fromisoformat(text) if text else None


def rs(
    case_id: str,
    n: int,
    on: date,
    start: str,
    finish: str,
    break_start: str | None = None,
    break_end: str | None = None,
) -> RosterShift:
    return RosterShift(
        shift_id=f"{case_id}-S{n:02d}",
        date=on,
        start=t(start),
        finish=t(finish),
        meal_break_start=t(break_start),
        meal_break_end=t(break_end),
    )


def employee(case_id: str, employment_type: EmploymentType, level: Level) -> Employee:
    return Employee(
        code=f"EMP-{case_id[-4:]}", employment_type=employment_type, level=level
    )


def d(day: int, month: int = 8) -> date:
    return date(2026, month, day)


# --- Valid rosters, one per employment type (design section 11.1) ----------


def full_time_roster(case_id: str = "TST-0001") -> Roster:
    # Monday to Friday, 38 paid hours, Saturday and Sunday off.
    return Roster(
        shifts=(
            rs(case_id, 1, d(10), "09:00", "17:00", "12:00", "12:30"),  # 7.5 h
            rs(case_id, 2, d(11), "09:00", "17:00", "12:00", "12:30"),
            rs(case_id, 3, d(12), "09:00", "17:00", "12:00", "12:30"),
            rs(case_id, 4, d(13), "09:00", "17:00", "12:00", "12:30"),
            rs(case_id, 5, d(14), "09:00", "17:30", "12:00", "12:30"),  # 8 h
        )
    )


def part_time_roster(case_id: str = "TST-0002") -> Roster:
    return Roster(
        shifts=(
            # Tuesday evening, into the late-night window.
            rs(case_id, 1, d(11), "17:00", "23:00", "19:00", "19:30"),
            rs(case_id, 2, d(15), "10:00", "16:00", "13:00", "13:30"),  # Saturday
            rs(case_id, 3, d(16), "12:00", "15:00"),  # Sunday, no break
        )
    )


def casual_roster(case_id: str = "TST-0003") -> Roster:
    return Roster(
        shifts=(
            # Wednesday night into Thursday: late-night and early-morning windows.
            rs(case_id, 1, d(12), "18:00", "02:00", "21:00", "21:30"),
            rs(case_id, 2, d(15), "10:00", "13:00"),  # Saturday
            rs(case_id, 3, d(16), "10:00", "14:00"),  # Sunday
        )
    )


def casual_sunday_only_roster(case_id: str = "TST-0004") -> Roster:
    return Roster(shifts=(rs(case_id, 1, d(16), "10:00", "14:00"),))


def public_holiday_roster(case_id: str = "TST-0005") -> Roster:
    # Part-time: 6 h on Melbourne Cup Day split 3 h + 3 h by the break.
    return Roster(
        shifts=(
            rs(case_id, 1, d(3, 11), "10:00", "16:30", "13:00", "13:30"),
            rs(case_id, 2, d(5, 11), "10:00", "14:00"),
        )
    )


def rounding_example_roster(case_id: str = "TST-0006") -> Roster:
    # Design section 4.3: two 3 h 15 min weekday shifts, casual Level 2.
    return Roster(
        shifts=(
            rs(case_id, 1, d(12), "10:00", "13:15"),
            rs(case_id, 2, d(13), "10:00", "13:15"),
        )
    )


def introductory_roster(case_id: str = "TST-0007") -> Roster:
    return Roster(shifts=(rs(case_id, 1, d(12), "10:00", "14:00"),))


SAMPLES = {
    "full_time": (
        "TST-0001",
        EmploymentType.FULL_TIME,
        Level.LEVEL_3,
        AUG_WEEK,
        full_time_roster,
    ),
    "part_time": (
        "TST-0002",
        EmploymentType.PART_TIME,
        Level.LEVEL_2,
        AUG_WEEK,
        part_time_roster,
    ),
    "casual": (
        "TST-0003",
        EmploymentType.CASUAL,
        Level.LEVEL_2,
        AUG_WEEK,
        casual_roster,
    ),
    "casual_sunday_only": (
        "TST-0004",
        EmploymentType.CASUAL,
        Level.LEVEL_2,
        AUG_WEEK,
        casual_sunday_only_roster,
    ),
    "public_holiday": (
        "TST-0005",
        EmploymentType.PART_TIME,
        Level.LEVEL_2,
        CUP_WEEK,
        public_holiday_roster,
    ),
    "rounding_example": (
        "TST-0006",
        EmploymentType.CASUAL,
        Level.LEVEL_2,
        AUG_WEEK,
        rounding_example_roster,
    ),
    "introductory": (
        "TST-0007",
        EmploymentType.CASUAL,
        Level.INTRODUCTORY,
        AUG_WEEK,
        introductory_roster,
    ),
}


def sample(name: str):
    """(employee, pay_period, roster) for a named sample."""
    case_id, employment_type, level, period, make_roster = SAMPLES[name]
    return employee(case_id, employment_type, level), period, make_roster(case_id)


def sample_case(name: str, rate_book, calendar):
    case_id = SAMPLES[name][0]
    emp, period, roster = sample(name)
    return build_correct_case(
        case_id=case_id,
        employee=emp,
        employer=EMPLOYER,
        pay_period=period,
        roster=roster,
        rate_book=rate_book,
        calendar=calendar,
        meta=META,
    )
