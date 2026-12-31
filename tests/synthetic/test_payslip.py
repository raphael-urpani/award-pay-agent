"""Expected payslip builder (design section 4.3) and correct cases.

Amounts come from the engine (check_shift) or the design doc only.
"""

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

import pytest
from synth_helpers import EMPLOYER, META, SAMPLES, sample, sample_case

from award_agent.rules.engine import check_shift
from award_agent.rules.models import ResultStatus
from award_agent.synthetic import payslip as payslip_module
from award_agent.synthetic.models import LineKind, Verdict
from award_agent.synthetic.payslip import (
    build_correct_case,
    expected_payslip,
    price_roster,
)

CORRECT_SAMPLES = sorted(SAMPLES)


def engine_results(name, rate_book, calendar):
    emp, period, roster = sample(name)
    return [
        check_shift(s.to_shift(emp, period), rate_book, calendar) for s in roster.shifts
    ]


# --- The design's rounding example (section 4.3) -------------------------------


def test_rounding_example_from_the_design(calendar, rate_book):
    # "two 3 h 15 min weekday shifts for a casual Level 2 at $33.85 are
    # 110.01 + 110.01 = 220.02 by shift, but 6.5 h x $33.85 = 220.025 -> 220.03
    # as one line."
    results = engine_results("rounding_example", rate_book, calendar)
    assert sum(r.total for r in results) == Decimal("220.02")

    case = sample_case("rounding_example", rate_book, calendar)
    ordinary = case.answer.expected_payslip.line(LineKind.ORDINARY)
    assert ordinary.rate == Decimal("33.85")
    assert ordinary.amount == Decimal("220.03")
    assert case.answer.expected_gross == Decimal("220.03")
    assert case.payslip.gross == Decimal("220.03")


# --- Correct cases -----------------------------------------------------------


@pytest.mark.parametrize("name", CORRECT_SAMPLES)
def test_correct_case_payslip_equals_expected_payslip(calendar, rate_book, name):
    case = sample_case(name, rate_book, calendar)
    expected = case.answer.expected_payslip
    assert case.answer.expected_verdict is Verdict.CORRECT
    assert [(ln.kind, ln.amount) for ln in case.payslip.lines] == [
        (ln.kind, ln.amount) for ln in expected.lines
    ]
    assert case.payslip == expected
    assert case.payslip.gross == case.answer.expected_gross == case.answer.paid_gross
    assert case.answer.planted_errors == ()
    assert case.answer.underpayment == Decimal("0.00")


@pytest.mark.parametrize("name", CORRECT_SAMPLES)
def test_expected_pay_per_shift_is_the_engine_total(calendar, rate_book, name):
    case = sample_case(name, rate_book, calendar)
    results = engine_results(name, rate_book, calendar)
    assert [a.expected_pay for a in case.answer.shifts] == [r.total for r in results]
    assert [a.pay_lines for a in case.answer.shifts] == [r.lines for r in results]
    assert [a.additions for a in case.answer.shifts] == [r.additions for r in results]


@pytest.mark.parametrize("name", CORRECT_SAMPLES)
def test_lines_are_engine_unrounded_amounts_rounded_once(calendar, rate_book, name):
    # Design 4.3 steps 1-4, using only the engine's unrounded amounts.
    kinds = {
        "weekday": LineKind.ORDINARY,
        "saturday": LineKind.SATURDAY,
        "sunday": LineKind.SUNDAY,
        "public_holiday": LineKind.PUBLIC_HOLIDAY,
        "late_night": LineKind.LATE_NIGHT,
        "early_morning": LineKind.EARLY_MORNING,
    }
    sums: dict[LineKind, Decimal] = defaultdict(Decimal)
    for r in engine_results(name, rate_book, calendar):
        for line in r.lines:
            sums[kinds[line.day_kind.value]] += line.amount
        for add in r.additions:
            sums[kinds[add.kind.value]] += add.amount
    rounded = {
        k: v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) for k, v in sums.items()
    }
    case = sample_case(name, rate_book, calendar)
    assert {ln.kind: ln.amount for ln in case.answer.expected_payslip.lines} == rounded
    assert case.answer.expected_gross == sum(rounded.values())


def test_check_shift_called_once_per_roster_shift(calendar, rate_book, monkeypatch):
    calls = []
    real = payslip_module.check_shift

    def counting(shift, *args, **kwargs):
        calls.append(shift)
        return real(shift, *args, **kwargs)

    monkeypatch.setattr(payslip_module, "check_shift", counting)
    emp, period, roster = sample("casual")
    price_roster(emp, period, roster, rate_book, calendar)
    assert len(calls) == len(roster.shifts)
    # The meal break goes to the engine with the shift (decision 28).
    assert calls[0].meal_break_start == roster.shifts[0].meal_break_start


def test_cant_check_shift_gives_no_expected_payslip(calendar, rate_book):
    # Melbourne Cup evening, 20:00-23:00: decision 19.
    from synth_helpers import CUP_WEEK, employee, rs

    from award_agent.rules.models import EmploymentType, Level
    from award_agent.synthetic.models import Roster

    roster = Roster(
        shifts=(rs("TST-0009", 1, CUP_WEEK.start.replace(day=3), "20:00", "23:00"),)
    )
    emp = employee("TST-0009", EmploymentType.CASUAL, Level.LEVEL_2)
    answers = price_roster(emp, CUP_WEEK, roster, rate_book, calendar)
    assert answers[0].status is ResultStatus.CANT_CHECK
    assert expected_payslip(emp, EMPLOYER, CUP_WEEK, answers) is None
    with pytest.raises(ValueError, match="can't check"):
        build_correct_case(
            case_id="TST-0009",
            employee=emp,
            employer=EMPLOYER,
            pay_period=CUP_WEEK,
            roster=roster,
            rate_book=rate_book,
            calendar=calendar,
            meta=META,
        )
