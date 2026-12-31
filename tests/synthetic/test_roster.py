"""Roster rules check (design section 11.1, option B in 11.2, decisions 25-27).

The check enforces the award's own limits; the generator (stage 4b) will
draw from the stricter ranges in section 11.1.
"""

import pytest
from synth_helpers import AUG_WEEK, CUP_WEEK, SAMPLES, d, employee, rs, sample

from award_agent.rules.models import EmploymentType, Level
from award_agent.synthetic.models import Roster
from award_agent.synthetic.roster import RuleCode, check_roster

VALID = [
    "full_time",
    "part_time",
    "casual",
    "casual_sunday_only",
    "public_holiday",
    "rounding_example",
    "introductory",
]


@pytest.mark.parametrize("name", VALID)
def test_valid_rosters_are_accepted(calendar, rate_book, name):
    emp, period, roster = sample(name)
    assert check_roster(emp, period, roster, rate_book, calendar) == ()


def codes(emp, period, shifts, rate_book, calendar):
    return {
        v.code
        for v in check_roster(
            emp, period, Roster(shifts=tuple(shifts)), rate_book, calendar
        )
    }


CASUAL = employee("TST-0100", EmploymentType.CASUAL, Level.LEVEL_2)
PART_TIME = employee("TST-0100", EmploymentType.PART_TIME, Level.LEVEL_2)
FULL_TIME = employee("TST-0100", EmploymentType.FULL_TIME, Level.LEVEL_2)
ID = "TST-0100"


def ft_week(*changed):
    """A valid full-time week (38 h), with some shifts replaced."""
    shifts = {
        1: rs(ID, 1, d(10), "09:00", "17:00", "12:00", "12:30"),
        2: rs(ID, 2, d(11), "09:00", "17:00", "12:00", "12:30"),
        3: rs(ID, 3, d(12), "09:00", "17:00", "12:00", "12:30"),
        4: rs(ID, 4, d(13), "09:00", "17:00", "12:00", "12:30"),
        5: rs(ID, 5, d(14), "09:00", "17:30", "12:00", "12:30"),
    }
    for s in changed:
        shifts[int(s.shift_id[-2:])] = s
    return [shifts[k] for k in sorted(shifts)]


# One example per rule. Each must be reported with its own code.
VIOLATIONS = [
    (
        "casual-under-2h",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(12), "10:00", "11:45")],
        RuleCode.SHIFT_TOO_SHORT,
    ),
    (
        "part-time-under-3h",
        PART_TIME,
        AUG_WEEK,
        [
            rs(ID, 1, d(12), "10:00", "12:45"),
            rs(ID, 2, d(13), "10:00", "16:00", "13:00", "13:30"),
        ],
        RuleCode.SHIFT_TOO_SHORT,
    ),
    (
        "full-time-day-under-6h",
        FULL_TIME,
        AUG_WEEK,
        ft_week(rs(ID, 1, d(10), "09:00", "14:45", "12:00", "12:30")),
        RuleCode.SHIFT_TOO_SHORT,
    ),
    (
        "over-9.5h-paid",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(12), "09:00", "19:30", "12:00", "12:30")],
        RuleCode.SHIFT_TOO_LONG,
    ),
    (
        "5h-without-break",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(12), "10:00", "15:00")],
        RuleCode.MEAL_BREAK_MISSING,
    ),
    (
        "break-on-short-shift",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(12), "10:00", "14:30", "12:00", "12:30")],
        RuleCode.MEAL_BREAK_NOT_NEEDED,
    ),
    (
        "break-not-30-min",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(12), "10:00", "16:45", "13:00", "13:45")],
        RuleCode.MEAL_BREAK_LENGTH,
    ),
    (
        "break-in-first-hour",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(12), "10:00", "16:00", "10:30", "11:00")],
        RuleCode.MEAL_BREAK_PLACEMENT,
    ),
    (
        "break-ends-after-5h",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(12), "10:00", "17:00", "14:45", "15:15")],
        RuleCode.MEAL_BREAK_PLACEMENT,
    ),
    (
        "over-5h-after-break",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(12), "10:00", "18:30", "11:30", "12:00")],
        RuleCode.MEAL_BREAK_PLACEMENT,
    ),
    (
        "break-in-late-night",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(12), "19:00", "02:00", "22:15", "22:45")],
        RuleCode.MEAL_BREAK_IN_WINDOW,
    ),
    (
        "split-shift",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(12), "08:00", "11:00"), rs(ID, 2, d(12), "17:00", "20:00")],
        RuleCode.SPLIT_SHIFT,
    ),
    (
        "overlap",
        CASUAL,
        AUG_WEEK,
        [
            rs(ID, 1, d(12), "18:00", "01:00", "21:00", "21:30"),
            rs(ID, 2, d(13), "00:30", "04:00"),
        ],
        RuleCode.OVERLAP,
    ),
    (
        "under-10h-rest",
        PART_TIME,
        AUG_WEEK,
        [
            rs(ID, 1, d(11), "17:00", "23:00", "19:00", "19:30"),
            rs(ID, 2, d(12), "08:00", "11:00"),
        ],
        RuleCode.REST_BETWEEN_SHIFTS,
    ),
    (
        "fewer-than-2-days-off",
        PART_TIME,
        AUG_WEEK,
        [rs(ID, n, d(9 + n), "10:00", "13:00") for n in range(1, 7)],
        RuleCode.DAYS_OFF,
    ),
    (
        "full-time-not-38h",
        FULL_TIME,
        AUG_WEEK,
        ft_week(rs(ID, 5, d(14), "09:00", "17:00", "12:00", "12:30")),
        RuleCode.WEEKLY_HOURS,
    ),
    (
        "casual-over-38h",
        CASUAL,
        AUG_WEEK,
        [rs(ID, n, d(9 + n), "09:00", "17:30", "12:00", "12:30") for n in range(1, 6)],
        RuleCode.WEEKLY_HOURS,
    ),
    (
        "part-time-over-38h",
        PART_TIME,
        AUG_WEEK,
        [rs(ID, n, d(9 + n), "09:00", "17:30", "12:00", "12:30") for n in range(1, 6)],
        RuleCode.WEEKLY_HOURS,
    ),
    (
        "part-time-under-8h",
        PART_TIME,
        AUG_WEEK,
        [rs(ID, 1, d(12), "10:00", "14:00")],
        RuleCode.WEEKLY_HOURS,
    ),
    (
        "part-time-public-holiday-under-4h",
        PART_TIME,
        CUP_WEEK,
        [
            rs(ID, 1, d(3, 11), "10:00", "13:30"),
            rs(ID, 2, d(5, 11), "10:00", "16:00", "13:00", "13:30"),
        ],
        RuleCode.PUBLIC_HOLIDAY_MINIMUM,
    ),
    (
        "engine-minimum-payment",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(12), "10:00", "11:00")],
        RuleCode.ENGINE_MINIMUM_PAYMENT,
    ),
    (
        "outside-pay-period",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(17), "10:00", "14:00")],
        RuleCode.OUTSIDE_PAY_PERIOD,
    ),
    (
        "runs-past-pay-period",
        CASUAL,
        AUG_WEEK,
        [rs(ID, 1, d(16), "21:00", "01:00")],
        RuleCode.OUTSIDE_PAY_PERIOD,
    ),
]


@pytest.mark.parametrize(
    ("emp", "period", "shifts", "code"),
    [v[1:] for v in VIOLATIONS],
    ids=[v[0] for v in VIOLATIONS],
)
def test_each_rule_is_enforced(calendar, rate_book, emp, period, shifts, code):
    assert code in codes(emp, period, shifts, rate_book, calendar)


def test_every_rule_has_an_example():
    assert {v[-1] for v in VIOLATIONS} == set(RuleCode)


def test_boundaries_are_accepted(calendar, rate_book):
    # Exactly 2 h casual, exactly 3 h part-time (plus a second shift to reach
    # 8 h a week), exactly 4 h part-time on a public holiday, exactly 9.5 h
    # paid with the break placed at both limits.
    assert (
        codes(
            CASUAL, AUG_WEEK, [rs(ID, 1, d(12), "10:00", "12:00")], rate_book, calendar
        )
        == set()
    )
    assert (
        codes(
            PART_TIME,
            AUG_WEEK,
            [
                rs(ID, 1, d(12), "10:00", "13:00"),
                rs(ID, 2, d(13), "10:00", "15:30", "13:00", "13:30"),
            ],
            rate_book,
            calendar,
        )
        == set()
    )
    assert (
        codes(
            PART_TIME,
            CUP_WEEK,
            [
                rs(ID, 1, d(3, 11), "10:00", "14:00"),
                rs(ID, 2, d(5, 11), "10:00", "14:00"),
            ],
            rate_book,
            calendar,
        )
        == set()
    )
    # 4.5 h before the break, 5 h after: 9.5 h paid.
    assert (
        codes(
            CASUAL,
            AUG_WEEK,
            [rs(ID, 1, d(12), "08:00", "18:00", "12:30", "13:00")],
            rate_book,
            calendar,
        )
        == set()
    )


def test_violations_name_the_shift(calendar, rate_book):
    result = check_roster(
        CASUAL,
        AUG_WEEK,
        Roster(shifts=(rs(ID, 1, d(12), "10:00", "11:45"),)),
        rate_book,
        calendar,
    )
    assert any(v.shift_id == "TST-0100-S01" and v.message for v in result)


def test_samples_cover_every_employment_type():
    assert {SAMPLES[n][1] for n in VALID} == set(EmploymentType)
