"""The structured result the explanation is written from (agent design 3.1),
and what it must never hold."""

import asyncio
import json

import pytest
from agent_standins import documents, perfect_models, template_writer

from award_agent.agent.explain import Explainer
from award_agent.agent.flow import run_agent
from award_agent.agent.questions import LINE_NAMES
from award_agent.evals.simulated_user import MainUser
from award_agent.extraction.verdict import Outcome
from award_agent.synthetic.load import agent_inputs
from award_agent.synthetic.models import ErrorType

ANSWER_KEY_FIELDS = (
    "expected_verdict",
    "planted_errors",
    "dollar_effect",
    "error_type",
    "tags",
    "meta",
    "case_id",
    "expected_payslip",
)


@pytest.fixture(scope="module")
def results(dev_cases, rendered, rate_book, calendar):
    out = {}
    for case in dev_cases:
        payslip, roster = documents(rendered[case.case_id])
        run = asyncio.run(
            run_agent(
                payslip,
                roster,
                models=perfect_models(rendered[case.case_id]),
                user=MainUser(agent_inputs(case)),
                rate_book=rate_book,
                calendar=calendar,
                explainer=Explainer(template_writer()),
            )
        )
        out[case.case_id] = run.result
    return out


def test_the_explanation_input_holds_nothing_from_the_answer_key(dev_cases, results):
    tags = {t for c in dev_cases for t in c.meta.tags}
    for case in dev_cases:
        text = results[case.case_id].model_dump_json()
        keys = json.dumps(results[case.case_id].model_json_schema())
        for field in ANSWER_KEY_FIELDS:
            assert f'"{field}"' not in text and f'"{field}"' not in keys, field
        assert case.case_id not in text
        for error in ErrorType:
            assert error.value not in text
        for tag in tags:
            assert f'"{tag}"' not in text


def test_it_holds_no_document_text(rendered, results):
    """Only parsed values: no printed labels, codes or source strings."""
    for case_id, result in results.items():
        text = result.model_dump_json()
        payslip, _roster = rendered[case_id]
        for line in payslip.truth.lines:
            if line.label.text and line.label.text not in LINE_NAMES.values():
                assert f'"{line.label.text}"' not in text, (case_id, line.label.text)
        assert payslip.truth.employer_code.text not in text
        assert '"source"' not in text


def test_an_underpaid_result_lists_each_line_with_both_amounts(cases_by_id, results):
    for case_id, result in results.items():
        if result.outcome is not Outcome.UNDERPAID:
            continue
        assert result.underpayment > 0
        short = [ln for ln in result.lines if ln.difference > 0]
        assert short, case_id
        assert sum(ln.difference for ln in result.lines) == result.underpayment
        for line in short:
            assert line.correct_amount is not None
            assert line.clauses, case_id
        assert result.headline == f"Underpaid by ${result.underpayment:,}"


def test_clauses_come_from_the_mapd_fields_and_the_award_table(results):
    casual = next(
        r for r in results.values() if r.lines and r.employment_type == "casual"
    )
    ordinary = next(ln for ln in casual.lines if ln.kind == "ordinary")
    assert set(ordinary.clauses) == {"18.1", "11.1", "B.1.3"}
    full_time = next(
        r for r in results.values() if r.lines and r.employment_type == "full_time"
    )
    ordinary = next(ln for ln in full_time.lines if ln.kind == "ordinary")
    assert set(ordinary.clauses) == {"18.1", "B.1.1"}
    for r in results.values():
        for ln in r.lines:
            if ln.kind in ("saturday", "sunday", "public_holiday"):
                assert "24.2" in ln.clauses
            if ln.kind in ("late_night", "early_morning"):
                assert ln.clauses == ("24.2",)


def test_can_t_check_results_carry_user_wording_not_engine_messages(results):
    found = 0
    for r in results.values():
        if r.outcome is Outcome.CANT_CHECK:
            found += 1
            assert r.reasons and not r.lines
            for reason in r.reasons:
                assert "decision" not in reason.text.lower()
    assert found == 13  # 20 before decision 45 made the 7 July cases correct
