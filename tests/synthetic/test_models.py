"""Case models (design section 1): frozen, Decimal money, JSON strings."""

import json
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError
from synth_helpers import AUG_WEEK, EMPLOYER, sample_case

from award_agent.synthetic.models import (
    Frequency,
    LineKind,
    PayPeriod,
    Payslip,
    PayslipLine,
)


def walk(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from walk(v)
    else:
        yield value


def test_money_is_written_to_json_as_strings(calendar, rate_book):
    case = sample_case("rounding_example", rate_book, calendar)
    data = json.loads(case.model_dump_json())
    assert data["payslip"]["gross"] == "220.03"
    assert data["answer"]["expected_gross"] == "220.03"
    assert not [v for v in walk(data) if isinstance(v, float)]


def test_case_round_trips_through_json(calendar, rate_book):
    case = sample_case("casual", rate_book, calendar)
    again = type(case).model_validate_json(case.model_dump_json())
    assert again == case
    assert isinstance(again.payslip.gross, Decimal)


def test_models_are_frozen(calendar, rate_book):
    case = sample_case("casual", rate_book, calendar)
    with pytest.raises(ValidationError):
        case.payslip.gross = Decimal("1.00")


def test_payslip_gross_must_be_the_sum_of_its_lines():
    line = PayslipLine(
        kind=LineKind.ORDINARY,
        minutes=60,
        rate=Decimal("33.85"),
        amount=Decimal("33.85"),
    )
    with pytest.raises(ValidationError, match="gross"):
        Payslip(
            period_start=AUG_WEEK.start,
            period_end=AUG_WEEK.end,
            pay_date=AUG_WEEK.pay_date,
            employee_code="EMP-0001",
            classification="casual Level 2",
            employer_code=EMPLOYER.code,
            lines=(line,),
            gross=Decimal("33.84"),
        )


def test_pay_period_length_matches_frequency():
    with pytest.raises(ValidationError):
        PayPeriod(
            start=date(2026, 8, 10),
            end=date(2026, 8, 16),
            frequency=Frequency.FORTNIGHTLY,
            pay_date=date(2026, 8, 19),
        )


def test_addition_lines_have_a_count_not_minutes():
    with pytest.raises(ValidationError):
        PayslipLine(
            kind=LineKind.LATE_NIGHT,
            minutes=60,
            rate=Decimal("2.95"),
            amount=Decimal("2.95"),
        )


def test_employer_name_is_a_synthetic_code():
    from award_agent.synthetic.models import Employer

    with pytest.raises(ValidationError):
        Employer(code="ER-01", name="Joe's Pizza")
