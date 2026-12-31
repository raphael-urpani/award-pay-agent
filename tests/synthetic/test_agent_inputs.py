"""agent_inputs(case): only what a real user would give the agent.

The agent and the eval runner see this, never the whole case file. Every dev
case is checked: the output carries none of the answer's fields or values.
"""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from award_agent.rules.models import CantCheckCode
from award_agent.synthetic.load import agent_inputs, load_cases
from award_agent.synthetic.models import ErrorType, LineKind, Verdict

ROOT = Path(__file__).resolve().parents[2]
DEV_DIR = ROOT / "data" / "synthetic" / "dev"

ANSWER_FIELDS = {
    "answer",
    "meta",
    "tags",
    "case_id",
    "expected_verdict",
    "expected_payslip",
    "expected_gross",
    "expected_pay",
    "paid_gross",
    "planted_errors",
    "error_type",
    "dollar_effect",
    "payslip_lines",
    "shift_ids",
    "underpayment",
    "reasons",
    "pay_lines",
    "additions",
    "rate_source",
    "status",
    "seed",
    "generator_version",
}
# Words that only the answer uses. Line kinds such as "public_holiday" are
# left out: they are payslip line names too.
ANSWER_WORDS = (
    {v.value for v in Verdict}
    | {e.value for e in ErrorType}
    | {c.value for c in CantCheckCode}
    | {"calculate", "DEV-", "HO-"}
)


@pytest.fixture(scope="session")
def cases():
    return load_cases(DEV_DIR)


def keys_and_leaves(data, keys, leaves):
    if isinstance(data, dict):
        for k, v in data.items():
            keys.add(k)
            keys_and_leaves(v, keys, leaves)
    elif isinstance(data, list):
        for v in data:
            keys_and_leaves(v, keys, leaves)
    else:
        leaves.add(data)
    return keys, leaves


def money(value) -> set[Decimal]:
    return set() if value is None else {Decimal(str(value))}


def answer_amounts(case) -> set[Decimal]:
    """Amounts the answer knows that the payslip doesn't show."""
    a = case.answer
    found = money(a.expected_gross) | money(a.underpayment)
    for e in a.planted_errors:
        found |= money(e.dollar_effect)
    for s in a.shifts:
        found |= money(s.expected_pay)
        for line in s.pay_lines:
            found |= money(line.amount)
        for add in s.additions:
            found |= money(add.amount)
    if a.expected_payslip is not None:
        for line in a.expected_payslip.lines:
            found |= money(line.amount) | money(line.rate)
    shown = money(case.payslip.gross)
    for line in case.payslip.lines:
        shown |= money(line.amount) | money(line.rate)
    return found - shown


def test_agent_inputs_has_only_the_user_facts(cases):
    data = agent_inputs(cases[0]).model_dump(mode="json")
    assert set(data) == {"employment_type", "level", "pay_period", "roster", "payslip"}


def test_no_dev_case_leaks_its_answer(cases):
    for case in cases:
        inputs = agent_inputs(case)
        data = inputs.model_dump(mode="json")
        text = json.dumps(data)
        keys, leaves = keys_and_leaves(data, set(), set())

        assert not keys & ANSWER_FIELDS, (case.case_id, keys & ANSWER_FIELDS)
        for word in ANSWER_WORDS:
            assert word not in text, (case.case_id, word)
        for tag in case.meta.tags:
            assert tag not in leaves, (case.case_id, tag)
        assert case.case_id not in text

        amounts = set()
        for leaf in leaves:
            if isinstance(leaf, str):
                try:
                    amounts.add(Decimal(leaf))
                except ArithmeticError:
                    pass
        assert not amounts & answer_amounts(case), case.case_id


def test_agent_inputs_keeps_what_the_user_gave(cases):
    for case in cases:
        inputs = agent_inputs(case)
        assert inputs.employment_type is case.employee.employment_type
        assert inputs.level is case.employee.level
        assert inputs.pay_period == case.pay_period
        assert inputs.payslip == case.payslip
        assert [s.shift_id for s in inputs.roster] == [
            f"S{n:02d}" for n in range(1, len(case.roster.shifts) + 1)
        ]
        for mine, theirs in zip(inputs.roster, case.roster.shifts, strict=True):
            assert (mine.date, mine.start, mine.finish) == (
                theirs.date,
                theirs.start,
                theirs.finish,
            )
            assert (mine.meal_break_start, mine.meal_break_end) == (
                theirs.meal_break_start,
                theirs.meal_break_end,
            )


def test_payslip_line_kinds_are_not_mistaken_for_answers():
    # The word list must not ban the payslip's own line names.
    assert not {k.value for k in LineKind} & ANSWER_WORDS
