"""Error planters (design section 2).

For each error type: rebuilding the payslip without the error raises gross
by exactly dollar_effect, which is at least $0.05. The dollar effect is also
checked against the design's formula, using rates from the rate book only.
"""

import random
from decimal import Decimal

import pytest
from synth_helpers import sample_case

from award_agent.rules.models import DayKind, EmploymentType, Level
from award_agent.synthetic.errors import (
    MIN_DOLLAR_EFFECT,
    PLANTERS,
    ErrorNotApplicableError,
    combine_errors,
    plant_addition_missing,
    plant_casual_loading_missing,
    plant_hours_underpaid,
    plant_public_holiday_as_ordinary,
    plant_weekend_at_ordinary,
    plant_wrong_level,
)
from award_agent.synthetic.models import ErrorType, LineKind, Verdict
from award_agent.synthetic.payslip import (
    ledger_from_answers,
    payslip_from_ledger,
    with_planted_errors,
)

DESIGN_MIN = Decimal("0.05")  # design section 2: at least $0.05

# (error type, sample that is eligible)
ELIGIBLE = [
    (ErrorType.WEEKEND_AT_ORDINARY, "part_time"),
    (ErrorType.WEEKEND_AT_ORDINARY, "casual"),
    (ErrorType.WRONG_LEVEL, "full_time"),
    (ErrorType.WRONG_LEVEL, "part_time"),
    (ErrorType.CASUAL_LOADING_MISSING, "casual"),
    (ErrorType.PUBLIC_HOLIDAY_AS_ORDINARY, "public_holiday"),
    (ErrorType.ADDITION_MISSING, "part_time"),
    (ErrorType.ADDITION_MISSING, "casual"),
    (ErrorType.HOURS_UNDERPAID, "full_time"),
    (ErrorType.HOURS_UNDERPAID, "casual"),
]
IDS = [f"{e.value}-{s}" for e, s in ELIGIBLE]


def test_every_design_error_type_has_a_planter():
    assert set(PLANTERS) == set(ErrorType)
    assert MIN_DOLLAR_EFFECT == DESIGN_MIN


@pytest.mark.parametrize(("error_type", "name"), ELIGIBLE, ids=IDS)
def test_rebuilding_without_the_error_restores_dollar_effect(
    calendar, rate_book, error_type, name
):
    case = sample_case(name, rate_book, calendar)
    wrong, error = PLANTERS[error_type](case, rate_book, random.Random(1))
    assert error.error_type is error_type
    assert error.dollar_effect >= DESIGN_MIN
    # Rebuild the payslip from the engine's results, without the error.
    rebuilt = payslip_from_ledger(
        case.employee,
        case.employer,
        case.pay_period,
        ledger_from_answers(case.answer.shifts),
    )
    assert rebuilt.gross - wrong.gross == error.dollar_effect
    assert rebuilt == case.payslip


@pytest.mark.parametrize(("error_type", "name"), ELIGIBLE, ids=IDS)
def test_only_the_listed_lines_change(calendar, rate_book, error_type, name):
    case = sample_case(name, rate_book, calendar)
    wrong, error = PLANTERS[error_type](case, rate_book, random.Random(1))
    before = {ln.kind: ln for ln in case.payslip.lines}
    after = {ln.kind: ln for ln in wrong.lines}
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == set(error.payslip_lines)
    assert error.shift_ids


@pytest.mark.parametrize(("error_type", "name"), ELIGIBLE, ids=IDS)
def test_underpaid_case_is_consistent(calendar, rate_book, error_type, name):
    case = sample_case(name, rate_book, calendar)
    wrong, error = PLANTERS[error_type](case, rate_book, random.Random(1))
    bad = with_planted_errors(case, wrong, (error,))
    assert bad.answer.expected_verdict is Verdict.UNDERPAID
    assert bad.answer.underpayment == error.dollar_effect
    assert bad.answer.expected_gross - bad.answer.paid_gross == error.dollar_effect
    # The roster is ground truth and never changes.
    assert bad.roster == case.roster


# --- Dollar effect against the design's formula, from rate-book rates ----------


def rate(rate_book, employment_type, level, day_kind, on):
    return rate_book.hourly_rate(employment_type, level, day_kind, on).hourly


def shift_minutes(case, shift_id, day_kinds):
    answer = next(a for a in case.answer.shifts if a.shift_id == shift_id)
    return sum(pl.minutes for pl in answer.pay_lines if pl.day_kind in day_kinds)


def close(effect, formula, lines):
    # Design section 2: the formula is the size before rounding; each changed
    # line is rounded once, so they differ by at most half a cent per line.
    return abs(effect - formula) <= Decimal("0.005") * lines


def test_weekend_at_ordinary_matches_formula(calendar, rate_book):
    case = sample_case("part_time", rate_book, calendar)
    _, error = plant_weekend_at_ordinary(
        case, rate_book, random.Random(1), shift_id="TST-0002-S02"
    )
    on = case.pay_period.start
    emp = case.employee
    minutes = shift_minutes(case, "TST-0002-S02", {DayKind.SATURDAY})
    formula = (
        Decimal(minutes)
        / 60
        * (
            rate(rate_book, emp.employment_type, emp.level, DayKind.SATURDAY, on)
            - rate(rate_book, emp.employment_type, emp.level, DayKind.WEEKDAY, on)
        )
    )
    assert error.shift_ids == ("TST-0002-S02",)
    assert close(error.dollar_effect, formula, len(error.payslip_lines))


def test_wrong_level_matches_formula(calendar, rate_book):
    case = sample_case("full_time", rate_book, calendar)
    _, error = plant_wrong_level(case, rate_book, random.Random(1))
    on = case.pay_period.start
    minutes = sum(
        shift_minutes(case, a.shift_id, {DayKind.WEEKDAY}) for a in case.answer.shifts
    )
    formula = (
        Decimal(minutes)
        / 60
        * (
            rate(
                rate_book, EmploymentType.FULL_TIME, Level.LEVEL_3, DayKind.WEEKDAY, on
            )
            - rate(
                rate_book, EmploymentType.FULL_TIME, Level.LEVEL_2, DayKind.WEEKDAY, on
            )
        )
    )
    assert close(error.dollar_effect, formula, len(error.payslip_lines))


def test_casual_loading_missing_matches_formula(calendar, rate_book):
    case = sample_case("casual", rate_book, calendar)
    _, error = plant_casual_loading_missing(case, rate_book, random.Random(1))
    on = case.pay_period.start
    formula = Decimal(0)
    for kind in (DayKind.WEEKDAY, DayKind.SATURDAY, DayKind.SUNDAY):
        minutes = sum(
            shift_minutes(case, a.shift_id, {kind}) for a in case.answer.shifts
        )
        formula += (
            Decimal(minutes)
            / 60
            * (
                rate(rate_book, EmploymentType.CASUAL, Level.LEVEL_2, kind, on)
                - rate(rate_book, EmploymentType.FULL_TIME, Level.LEVEL_2, kind, on)
            )
        )
    # Casual Level 2 Sunday rates are the same (design section 2), so the
    # Sunday line is not listed as changed.
    assert LineKind.SUNDAY not in error.payslip_lines
    assert close(error.dollar_effect, formula, len(error.payslip_lines))


def test_public_holiday_as_ordinary_matches_formula(calendar, rate_book):
    case = sample_case("public_holiday", rate_book, calendar)
    _, error = plant_public_holiday_as_ordinary(case, rate_book, random.Random(1))
    on = case.pay_period.start
    minutes = shift_minutes(case, "TST-0005-S01", {DayKind.PUBLIC_HOLIDAY})
    formula = (
        Decimal(minutes)
        / 60
        * (
            rate(
                rate_book,
                EmploymentType.PART_TIME,
                Level.LEVEL_2,
                DayKind.PUBLIC_HOLIDAY,
                on,
            )
            - rate(
                rate_book, EmploymentType.PART_TIME, Level.LEVEL_2, DayKind.WEEKDAY, on
            )
        )
    )
    assert close(error.dollar_effect, formula, len(error.payslip_lines))


def test_addition_missing_matches_formula(calendar, rate_book):
    case = sample_case("part_time", rate_book, calendar)
    _, error = plant_addition_missing(case, rate_book, random.Random(1))
    answer = next(a for a in case.answer.shifts if a.shift_id == error.shift_ids[0])
    kind = error.payslip_lines[0].value
    formula = sum(
        add.count * rate_book.addition(add.kind, add.date)
        for add in answer.additions
        if add.kind.value == kind
    )
    assert error.dollar_effect == formula  # flat amounts: no rounding


def test_hours_underpaid_removes_15_to_120_minutes_and_leaves_60(calendar, rate_book):
    case = sample_case("full_time", rate_book, calendar)
    for seed in range(20):
        wrong, error = plant_hours_underpaid(case, rate_book, random.Random(seed))
        before = case.payslip.line(LineKind.ORDINARY).minutes
        removed = before - wrong.line(LineKind.ORDINARY).minutes
        assert removed in range(15, 121, 15)
        shift_id = error.shift_ids[0]
        assert shift_minutes(case, shift_id, set(DayKind)) - removed >= 60
        formula = (
            Decimal(removed)
            / 60
            * rate(
                rate_book,
                EmploymentType.FULL_TIME,
                Level.LEVEL_3,
                DayKind.WEEKDAY,
                case.pay_period.start,
            )
        )
        assert close(error.dollar_effect, formula, 1)


# --- Refusals ------------------------------------------------------------------


def test_wrong_level_refuses_introductory(calendar, rate_book):
    case = sample_case("introductory", rate_book, calendar)
    with pytest.raises(ErrorNotApplicableError, match="Introductory"):
        plant_wrong_level(case, rate_book, random.Random(1))


def test_casual_loading_missing_refuses_only_low_level_sundays(calendar, rate_book):
    case = sample_case("casual_sunday_only", rate_book, calendar)
    with pytest.raises(ErrorNotApplicableError, match="Sunday"):
        plant_casual_loading_missing(case, rate_book, random.Random(1))


def test_casual_loading_missing_refuses_non_casual(calendar, rate_book):
    case = sample_case("part_time", rate_book, calendar)
    with pytest.raises(ErrorNotApplicableError, match="casual"):
        plant_casual_loading_missing(case, rate_book, random.Random(1))


@pytest.mark.parametrize(
    ("planter", "name"),
    [
        (plant_weekend_at_ordinary, "full_time"),  # weekdays only
        (plant_public_holiday_as_ordinary, "full_time"),  # no public holiday
        (plant_addition_missing, "full_time"),  # no additions
    ],
)
def test_planters_refuse_ineligible_cases(calendar, rate_book, planter, name):
    case = sample_case(name, rate_book, calendar)
    with pytest.raises(ErrorNotApplicableError):
        planter(case, rate_book, random.Random(1))


def test_planters_refuse_a_case_that_is_not_correct(calendar, rate_book):
    case = sample_case("part_time", rate_book, calendar)
    wrong, error = plant_wrong_level(case, rate_book, random.Random(1))
    bad = with_planted_errors(case, wrong, (error,))
    with pytest.raises(ErrorNotApplicableError, match="correct"):
        plant_hours_underpaid(bad, rate_book, random.Random(1))


# --- Two errors ------------------------------------------------------------------


def test_two_errors_on_different_shifts_add_up_exactly(calendar, rate_book):
    case = sample_case("part_time", rate_book, calendar)
    first = plant_weekend_at_ordinary(
        case, rate_book, random.Random(1), shift_id="TST-0002-S02"
    )
    second = plant_addition_missing(
        case, rate_book, random.Random(1), shift_id="TST-0002-S01"
    )
    wrong, errors = combine_errors(case, (first, second))
    effects = sum(e.dollar_effect for e in errors)
    assert case.payslip.gross - wrong.gross == effects
    bad = with_planted_errors(case, wrong, errors)
    assert bad.answer.underpayment == effects
    assert [e.error_type for e in bad.answer.planted_errors] == [
        ErrorType.WEEKEND_AT_ORDINARY,
        ErrorType.ADDITION_MISSING,
    ]


def test_two_errors_on_the_same_payslip_line_are_refused(calendar, rate_book):
    # Both change the ordinary-hours line, so line rounding could stop their
    # effects adding up exactly.
    case = sample_case("part_time", rate_book, calendar)
    first = plant_weekend_at_ordinary(
        case, rate_book, random.Random(1), shift_id="TST-0002-S02"
    )
    second = plant_hours_underpaid(
        case, rate_book, random.Random(1), shift_id="TST-0002-S01"
    )
    with pytest.raises(ErrorNotApplicableError, match="line"):
        combine_errors(case, (first, second))


def test_two_errors_of_the_same_type_are_refused(calendar, rate_book):
    case = sample_case("casual", rate_book, calendar)
    first = plant_hours_underpaid(
        case, rate_book, random.Random(1), shift_id="TST-0003-S02"
    )
    second = plant_hours_underpaid(
        case, rate_book, random.Random(1), shift_id="TST-0003-S03"
    )
    with pytest.raises(ErrorNotApplicableError, match="type"):
        combine_errors(case, (first, second))


def test_wrong_level_never_combines(calendar, rate_book):
    # It changes every shift, so no second error can be on a different shift.
    case = sample_case("part_time", rate_book, calendar)
    first = plant_wrong_level(case, rate_book, random.Random(1))
    second = plant_addition_missing(case, rate_book, random.Random(1))
    with pytest.raises(ErrorNotApplicableError, match="shift"):
        combine_errors(case, (first, second))
