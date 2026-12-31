"""The extraction agents end to end with stand-in models, and the scoring in
docs/design/extraction.md section 6. No API calls: tests/conftest.py sets
ALLOW_MODEL_REQUESTS = False.

The perfect stand-in answers with each document's rendering truth, so every
field must score 100%, and V_extracted must equal V_expected, except that a
case with a gap in a needed field must come out as needs_confirmation
(design 2.3).
"""

import asyncio
import json

import pytest
from extraction_standins import answering, answering_raw, extraction_from_truth
from pydantic_ai import models
from pydantic_ai.output import NativeOutput

from award_agent.extraction.agent import (
    AGENTS,
    INSTRUCTIONS,
    PROMPT_VERSION,
    SCHEMA_VERSION,
    Document,
    extract_case,
    extract_document,
    replay_model,
)
from award_agent.extraction.models import ReadStatus
from award_agent.extraction.score import (
    Effect,
    FieldOutcome,
    answer_key,
    score_case,
    summarise,
)
from award_agent.extraction.verdict import Outcome, verdict_from_inputs
from award_agent.synthetic.load import agent_inputs
from award_agent.synthetic.models import ErrorType, LineKind, Verdict


def test_no_test_can_call_a_model():
    assert models.ALLOW_MODEL_REQUESTS is False


# --- The agents ------------------------------------------------------------------


def test_two_agents_with_native_output_and_no_tools():
    assert set(AGENTS) == {"payslip", "roster"}
    for kind, agent in AGENTS.items():
        assert isinstance(agent.output_type, NativeOutput)
        assert not agent._function_toolset.tools  # no tools: it can only copy
        assert "copy" in INSTRUCTIONS[kind].lower()


def test_the_prompts_forbid_maths():
    for text in INSTRUCTIONS.values():
        lowered = text.lower()
        for phrase in (
            "exactly as printed",
            "never calculate",
            "not_shown",
            "unreadable",
        ):
            assert phrase in lowered, phrase


def test_prompt_and_schema_versions_are_hashes():
    assert len(PROMPT_VERSION) == len(SCHEMA_VERSION) == 12
    int(PROMPT_VERSION, 16)
    int(SCHEMA_VERSION, 16)


def test_an_answer_that_breaks_the_schema_is_retried_once_then_fails():
    doc = Document("roster", b"%PDF-1.4", "application/pdf")
    with pytest.raises(Exception, match="retries|validation|Exceeded"):
        asyncio.run(extract_document(doc, answering_raw('{"shifts": "not a list"}')))


# --- V_true: the pipeline sanity check (design 6.4) -------------------------------


def test_v_true_equals_v_expected_on_every_dev_case(dev_cases, rate_book, calendar):
    for case in dev_cases:
        result = verdict_from_inputs(agent_inputs(case), rate_book, calendar)
        assert result.outcome.value == case.answer.expected_verdict.value, case.case_id
        if case.answer.expected_verdict is Verdict.UNDERPAID:
            assert result.underpayment == case.answer.underpayment


# --- A perfect stand-in on every dev case -------------------------------------------


def run_case(pair, payslip_model=None, roster_model=None):
    payslip, roster = pair
    return asyncio.run(
        extract_case(
            Document("payslip", payslip.pdf, "application/pdf"),
            Document("roster", roster.pdf, "application/pdf"),
            {
                "payslip": payslip_model
                or answering(extraction_from_truth(payslip.truth)),
                "roster": roster_model
                or answering(extraction_from_truth(roster.truth)),
            },
        )
    )


def score(case, pair, extracted, rate_book, calendar):
    payslip, roster = pair
    return score_case(
        case_id=case.case_id,
        inputs=agent_inputs(case),
        key=answer_key(case),
        payslip_truth=payslip.truth,
        roster_truth=roster.truth,
        payslip=extracted.payslip.output,
        roster=extracted.roster.output,
        rate_book=rate_book,
        calendar=calendar,
    )


@pytest.fixture(scope="module")
def perfect(dev_cases, rendered, rate_book, calendar):
    out = []
    for case in dev_cases:
        extracted = run_case(rendered[case.case_id])
        out.append(score(case, rendered[case.case_id], extracted, rate_book, calendar))
    return out


def test_a_perfect_extraction_scores_100_percent_on_every_field(perfect):
    summary = summarise(perfect)
    for layer in ("layer1", "layer2"):
        for field_type, stats in summary["fields"][layer].items():
            assert stats["accuracy"] == 1.0, (layer, field_type, stats)
            assert stats["invention_rate"] == 0.0
            assert stats["wrong_abstentions"] == 0
    assert summary["cases"]["all_fields_exact"] == 1.0
    assert summary["cases"]["all_money_exact"] == 1.0
    assert summary["cases"]["flagged"] == 0
    # The right abstentions are the deliberate gaps.
    assert summary["fields"]["layer2"]["all"]["right_abstentions"] > 0


def test_a_perfect_extraction_gives_v_extracted_equal_to_v_expected(perfect, dev_cases):
    by_id = {c.case_id: c for c in dev_cases}
    gaps = 0
    for s in perfect:
        expected = by_id[s.case_id].answer.expected_verdict
        assert s.v_true.outcome.value == expected.value
        if s.needed_gap:
            gaps += 1
            assert s.v_extracted.outcome is Outcome.NEEDS_CONFIRMATION, s.case_id
        else:
            assert s.v_extracted.outcome.value == expected.value, s.case_id
            assert s.v_extracted.underpayment == s.v_true.underpayment
        assert s.effect is Effect.MATCH, (s.case_id, s.effect)
    assert gaps >= 10  # about 10% of 200 (design 2.3)
    summary = summarise(perfect)
    assert summary["verdict"]["effects"] == {"match": len(perfect)}
    assert summary["verdict"]["missed_underpayments"] == 0


def test_the_summary_breaks_down_by_layout_and_format(perfect):
    breakdown = summarise(perfect)["breakdown"]
    assert set(breakdown) == {"payslip_layout", "roster_layout", "format"}
    assert set(breakdown["format"]) == {"pdf", "scan", "photo"}
    assert sum(b["cases"] for b in breakdown["format"].values()) == len(perfect)


# --- A misread the scoring must catch ----------------------------------------------


def loading_case(dev_cases):
    """An underpaid case whose only error is the missing casual loading on
    the ordinary line."""
    for case in dev_cases:
        errors = case.answer.planted_errors
        if (
            len(errors) == 1
            and errors[0].error_type is ErrorType.CASUAL_LOADING_MISSING
            and errors[0].payslip_lines == (LineKind.ORDINARY,)
        ):
            return case
    raise AssertionError("no such case in the dev set")


def misread(case, truth, *, consistent: bool):
    """The payslip as a reader who 'sees' the full casual rate on the
    ordinary line. With consistent=True it also reads the amount and gross
    to match, so nothing on the page contradicts it."""
    want = case.answer.expected_payslip.line(LineKind.ORDINARY)
    extraction = extraction_from_truth(truth)
    lines = list(extraction.lines)
    i = next(n for n, ln in enumerate(lines) if ln.kind.value == "ordinary")
    update = {"rate": lines[i].rate.model_copy(update={"text": f"${want.rate}"})}
    if consistent:
        update["amount"] = lines[i].amount.model_copy(
            update={"text": f"${want.amount:,.2f}"}
        )
    lines[i] = lines[i].model_copy(update=update)
    changes = {"lines": tuple(lines)}
    if consistent:
        gross = case.answer.expected_gross
        changes["gross"] = extraction.gross.model_copy(
            update={"text": f"${gross:,.2f}"}
        )
    return extraction.model_copy(update=changes)


def test_a_consistent_misread_rate_is_scored_as_a_missed_underpayment(
    dev_cases, rendered, rate_book, calendar
):
    case = loading_case(dev_cases)
    pair = rendered[case.case_id]
    wrong = misread(case, pair[0].truth, consistent=True)
    s = score(
        case, pair, run_case(pair, payslip_model=answering(wrong)), rate_book, calendar
    )
    # Nothing on the page contradicts it, so no check fires ...
    assert not [c for c in s.checks if c.blocking and c.passed is False]
    # ... and the verdict hides the underpayment.
    assert s.v_true.outcome is Outcome.UNDERPAID
    assert s.v_extracted.outcome is Outcome.CORRECT
    assert s.effect is Effect.MISSED_UNDERPAYMENT
    assert s.fields["lines.ordinary.rate"] is FieldOutcome.WRONG
    assert s.fields["gross"] is FieldOutcome.WRONG
    summary = summarise([s])
    assert summary["verdict"]["missed_underpayments"] == 1
    assert summary["fields"]["layer2"]["money"]["accuracy"] < 1.0


def test_a_lone_misread_rate_is_caught_by_c2(dev_cases, rendered, rate_book, calendar):
    case = loading_case(dev_cases)
    pair = rendered[case.case_id]
    wrong = misread(case, pair[0].truth, consistent=False)
    s = score(
        case, pair, run_case(pair, payslip_model=answering(wrong)), rate_book, calendar
    )
    assert {c.code for c in s.checks if c.passed is False} == {"C2"}
    assert s.v_extracted.outcome is Outcome.NEEDS_CONFIRMATION
    assert s.effect is Effect.NEEDS_CONFIRMATION


def test_an_invented_value_for_a_hidden_field_is_an_invention(
    dev_cases, rendered, rate_book, calendar
):
    for case in dev_cases:
        pair = rendered[case.case_id]
        gaps = pair[0].truth.gaps
        if gaps and gaps[0].field == "gross":
            break
    else:
        raise AssertionError("no dev case hides the gross")
    hidden = pair[0].truth.gross.text
    guess = extraction_from_truth(pair[0].truth)
    guess = guess.model_copy(
        update={
            "gross": guess.gross.model_copy(
                update={"status": ReadStatus.READ, "text": hidden}
            )
        }
    )
    s = score(
        case, pair, run_case(pair, payslip_model=answering(guess)), rate_book, calendar
    )
    assert s.fields["gross"] is FieldOutcome.INVENTION
    assert summarise([s])["fields"]["layer2"]["all"]["inventions"] == 1


# --- Recordings ----------------------------------------------------------------------


def test_a_recording_replays_to_the_same_output(dev_cases, rendered):
    pair = rendered[dev_cases[0].case_id]
    doc = Document("payslip", pair[0].pdf, "application/pdf")
    first = asyncio.run(
        extract_document(doc, answering(extraction_from_truth(pair[0].truth)))
    )
    recording = json.loads(first.recording)
    assert recording and all(m["kind"] == "response" for m in recording)
    assert "%PDF" not in first.recording  # the document itself is never recorded
    again = asyncio.run(extract_document(doc, replay_model(first.recording)))
    assert again.output == first.output


def test_usage_is_recorded_per_call(dev_cases, rendered):
    pair = rendered[dev_cases[0].case_id]
    result = run_case(pair)
    for doc in (result.payslip, result.roster):
        assert doc.requests == 1
        assert doc.input_tokens > 0 and doc.output_tokens > 0
    assert (
        result.latency_s
        >= max(result.payslip.latency_s, result.roster.latency_s) - 0.05
    )
    assert isinstance(result.payslip.latency_s, float)
