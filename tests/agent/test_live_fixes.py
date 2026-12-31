"""Fixes from the first live explanation run (2026-12-23, claude-sonnet-5-5,
DEV-0040, 0050, 0007, 0015, 0097): 4 of 5 first attempts were rejected,
mostly by grounding false positives.

The texts are the exact recorded attempts, kept in
tests/agent/data/live_run_20261222_attempts.json (the recordings themselves
are archived under evals/runs/agent/20261222T234825263527Z-agent-claude-
sonnet-5-5/recordings/)."""

import asyncio
import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
from agent_standins import documents, perfect_models

from award_agent.agent.explain import (
    INSTRUCTIONS,
    PROMPT_VERSION,
    Explainer,
    template_body,
)
from award_agent.agent.flow import run_agent
from award_agent.agent.grounding import check_grounding
from award_agent.agent.result import ExplanationInput
from award_agent.evals.judge import role_violations
from award_agent.evals.simulated_user import MainUser
from award_agent.extraction.verdict import Outcome
from award_agent.synthetic.load import agent_inputs

ATTEMPTS = json.loads(
    (Path(__file__).parent / "data" / "live_run_20261222_attempts.json").read_text(
        encoding="utf-8"
    )
)["attempts"]
OLD_PROMPT_VERSION = "135ee57f38ea"  # the prompt the live run used


def attempt(case_id: str, n: int) -> str:
    return next(
        a["text"] for a in ATTEMPTS if a["case_id"] == case_id and a["attempt"] == n
    )


def sentence_with(text: str, needle: str) -> str:
    """The recorded sentence (or line) that contains `needle`, verbatim."""
    for part in re.split(r"(?<=[.!?])\s+|\n+", text):
        if needle in part:
            return part
    raise AssertionError(f"{needle!r} isn't in the recorded text")


@pytest.fixture(scope="module")
def results(cases_by_id, rendered, rate_book, calendar) -> dict[str, ExplanationInput]:
    out = {}
    for case_id in (
        "DEV-0040",
        "DEV-0050",
        "DEV-0007",
        "DEV-0015",
        "DEV-0097",
        "DEV-0031",
        "DEV-0011",
        "DEV-0029",
    ):
        case = cases_by_id[case_id]
        payslip, roster = documents(rendered[case_id])
        run = asyncio.run(
            run_agent(
                payslip,
                roster,
                models=perfect_models(rendered[case_id]),
                user=MainUser(agent_inputs(case)),
                rate_book=rate_book,
                calendar=calendar,
                explainer=Explainer(None),
            )
        )
        out[case_id] = run.result
    return out


# --- Grounding false positives that must now pass ---------------------------------------


@pytest.mark.parametrize(
    ("case_id", "n", "needle"),
    [
        ("DEV-0040", 1, "7 to 13 December 2026"),
        ("DEV-0040", 2, "7 to 13 December 2026"),
        ("DEV-0050", 1, "18 to 31 January 2027"),
        ("DEV-0015", 1, "18 to 31 January 2027"),
    ],
)
def test_a_date_range_within_the_result_is_grounded(results, case_id, n, needle):
    text = sentence_with(attempt(case_id, n), needle)
    assert check_grounding(text, results[case_id]).unknown == ()


@pytest.mark.parametrize(
    ("case_id", "needle"),
    [
        ("DEV-0040", "7, 8, 10 and 11 December"),
        ("DEV-0007", "14, 15, 16 and 17 December"),
    ],
)
def test_a_list_of_shift_days_is_grounded(results, case_id, needle):
    text = sentence_with(attempt(case_id, 1), needle)
    assert check_grounding(text, results[case_id]).unknown == ()


def test_midnight_as_00_00_or_midnight_is_grounded(results):
    recorded = sentence_with(attempt("DEV-0015", 1), "16:00 to 00:00")
    assert check_grounding(recorded, results["DEV-0015"]).unknown == ()
    worded = "The shift ran from 4:00 pm to midnight on 26 January 2027."
    assert check_grounding(worded, results["DEV-0015"]).unknown == ()


@pytest.mark.parametrize(
    ("case_id", "n"),
    [("DEV-0040", 1), ("DEV-0040", 2), ("DEV-0007", 1), ("DEV-0015", 1)],
)
def test_whole_recorded_attempts_rejected_only_by_false_positives_now_pass(
    results, case_id, n
):
    r = results[case_id]
    text = attempt(case_id, n)
    if r.outcome is Outcome.UNDERPAID:
        # These texts predate the code-written breakdown, which grounding has
        # required since the third live run (test_breakdown_required.py).
        assert check_grounding(text, r).failures == (
            "missing the code-written breakdown",
        )
        text += "\n\n" + r.statements[-1]
    report = check_grounding(text, r)
    assert report.passed, report.failures


# --- ...and what must still fail -------------------------------------------------------


def test_a_range_past_the_pay_period_still_fails(results):
    r = results["DEV-0040"]
    assert r.pay_period_end.day == 13
    report = check_grounding("Your pay for 7 to 14 December 2026 was correct.", r)
    assert "14 December 2026" in report.unknown


def test_a_listed_day_that_isnt_a_shift_date_still_fails(results):
    r = results["DEV-0040"]
    assert 9 not in {s.date.day for s in r.shifts}
    report = check_grounding("It covers your shifts on 7, 9, 10 and 11 December.", r)
    assert report.unknown == ("9 December",)


def test_a_time_with_seconds_still_fails(results):
    report = check_grounding("It ran from 16:00:00 to 00:00:00.", results["DEV-0015"])
    assert set(report.unknown) == {"16:00:00", "00:00:00"}


# --- Display text in the structured result -------------------------------------------


def test_the_result_shows_rates_and_amounts_at_2_places_and_dates_and_times_in_words(
    results,
):
    data = json.loads(results["DEV-0007"].model_dump_json())
    ordinary = next(ln for ln in data["lines"] if ln["kind"] == "ordinary")
    assert ordinary["paid_rate"] == "29.45"  # printed as $29.4500 on the payslip
    assert ordinary["correct_rate"] == "36.81"
    assert data["pay_period_start"] == "14 December 2026"
    assert ordinary["shift_dates"][0] == "14 December 2026"
    for r in results.values():
        text = r.model_dump_json()
        assert not re.search(r"\d{4}-\d{2}-\d{2}", text), "an ISO date"
        assert not re.search(r"\d:\d{2}:\d{2}", text), "a time with seconds"
        assert not re.search(r'"-?\d+\.\d{3,}"', text), "more than 2 places"
    shift = next(
        s
        for s in json.loads(results["DEV-0015"].model_dump_json())["shifts"]
        if s["date"] == "26 January 2027"
    )
    assert (shift["start"], shift["finish"]) == ("4:00 pm", "midnight")
    assert shift["break_start"] == "7:15 pm"


def test_the_display_json_reads_back_as_the_same_result(results):
    for r in results.values():
        assert ExplanationInput.model_validate(json.loads(r.model_dump_json())) == r


def test_the_display_forms_are_grounded(results):
    text = (
        "You were paid 25 hours at $29.45 an hour for 14 December 2026 to "
        "20 December 2026."
    )
    assert check_grounding(text, results["DEV-0007"]).unknown == ()


def test_the_supplied_value_is_shown_as_a_display_time(results):
    (supplied,) = results["DEV-0097"].supplied
    assert supplied.value == "9:45 pm"


# --- Hours paid at the wrong rate (DEV-0050) --------------------------------------------


def test_hours_paid_on_the_wrong_line_get_a_code_written_statement(results):
    r = results["DEV-0050"]
    assert r.statements == (
        (
            "9.5 hours worked on the public holiday, 26 January 2027, were paid as "
            "ordinary hours at $27.08 an hour instead of $60.93."
        ),
        (
            "You were due $578.84 for those hours but were paid $257.26 for them as "
            "ordinary hours, so you are $321.58 short ($578.84 − $257.26 = $321.58)."
        ),
    )


def test_a_weekend_at_ordinary_case_gets_the_same_plain_sentence(results):
    r = results["DEV-0011"]
    assert r.statements[-1] == (
        "You were due $296.19 for those hours but were paid $236.95 for them as "
        "ordinary hours, so you are $59.24 short ($296.19 − $236.95 = $59.24)."
    )


def test_a_cent_of_line_rounding_gives_the_exact_differences_wording(results):
    # DEV-0029: 7.25 Sunday hours paid as ordinary. The ordinary line was paid
    # $202.79 over its minimum, but 7.25 hours at $27.97 is $202.78: the lines
    # are rounded whole. So the sentence says only what each difference is.
    r = results["DEV-0029"]
    assert r.statements[-1] == (
        "You were due $304.21 more for Sunday hours, and were paid $202.79 more "
        "than the minimum for ordinary hours, so you are $101.42 short "
        "($304.21 − $202.79 = $101.42)."
    )
    _parts_add_up(r.statements[-1], r.underpayment)


def test_the_statements_never_say_line(results):
    for case_id in ("DEV-0050", "DEV-0031", "DEV-0011", "DEV-0029"):
        for statement in results[case_id].statements:
            assert not re.search(r"\blines?\b", statement, re.IGNORECASE), statement


def _parts_add_up(statement: str, total: Decimal) -> None:
    sums = re.search(r"\((.*) = \$([\d,.]+)\)", statement)
    assert sums, statement
    value = Decimal(0)
    for sign, amount in re.findall(r"(^|[+−])\s*\$([\d,.]+)", sums[1]):
        value += -Decimal(amount) if sign == "−" else Decimal(amount)
    assert value == Decimal(sums[2]) == total


def test_the_shortfall_parts_add_up_to_the_underpayment(results):
    for case_id in ("DEV-0050", "DEV-0031"):
        r = results[case_id]
        _parts_add_up(r.statements[-1], r.underpayment)
    # DEV-0031: public holiday hours moved to ordinary, and Sunday hours short.
    assert results["DEV-0031"].statements[-1] == (
        "You were due $487.96 for those hours but were paid $216.88 for them as "
        "ordinary hours, and you were also due $60.25 more for Sunday hours, so you "
        "are $331.33 short ($487.96 − $216.88 + $60.25 = $331.33)."
    )


def test_hours_text_never_prints_more_than_2_decimal_places():
    from award_agent.agent.result import _hours_text

    for minutes in range(24 * 60 + 1):  # every minute count in a day
        text = _hours_text(minutes)
        assert re.fullmatch(r"\d+(\.\d{1,2})? hours|\d+ minutes", text), text
    assert _hours_text(570) == "9.5 hours"
    assert _hours_text(525) == "8.75 hours"
    assert _hours_text(7) == "7 minutes"


def test_no_wrong_line_statement_without_hours_on_the_wrong_line(results):
    # DEV-0007: the casual loading was left off, so no hours were moved. Since
    # the third live run every underpaid result has a parts sentence, so its
    # only statement is that one (tests/agent/test_shift_names_and_parts.py).
    (only,) = results["DEV-0007"].statements
    assert only.startswith("The $") and " short on " in only
    assert results["DEV-0040"].statements == ()  # correct: no statements


def test_the_statements_pass_grounding_and_the_role_check(results):
    r = results["DEV-0050"]
    body = template_body(r)
    for statement in r.statements:
        assert statement in body
    assert check_grounding(body, r).passed
    assert role_violations(body, r) == ()


def test_overpayment_in_an_underpaid_outcome_is_a_contradiction(results):
    r = results["DEV-0050"]
    assert r.outcome is Outcome.UNDERPAID
    report = check_grounding(attempt("DEV-0050", 1), r)
    assert not report.passed
    assert "overpayment" in report.contradictions
    assert (
        "overpaid"
        in check_grounding("You were overpaid on one line.", r).contradictions
    )


@pytest.mark.parametrize(
    "text",
    [
        "the figures I was given state the total underpayment as $321.58.",
        "I was given a total of $321.58.",
        "Based on the data provided, you were underpaid by $321.58.",
    ],
)
def test_a_reference_to_the_explainers_own_inputs_is_rejected(results, text):
    report = check_grounding(text, results["DEV-0050"])
    assert not report.passed
    assert report.self_references
    assert any("its own inputs" in f for f in report.failures)


def test_the_recorded_self_reference_is_rejected(results):
    report = check_grounding(attempt("DEV-0050", 2), results["DEV-0050"])
    assert "the figures I was given" in report.self_references


# --- The prompt -----------------------------------------------------------------------


def test_the_prompt_asks_for_the_display_forms_the_voice_and_no_overpayment():
    assert PROMPT_VERSION != OLD_PROMPT_VERSION
    assert '"I"' in INSTRUCTIONS and 'never "we"' in INSTRUCTIONS
    for form in ("$27.08", "14 December 2026", "4:00 pm", "midnight"):
        assert form in INSTRUCTIONS
    assert "never call a line an overpayment" in INSTRUCTIONS.lower()
    assert '"statements"' in INSTRUCTIONS
    assert "the figures I was given" in INSTRUCTIONS
