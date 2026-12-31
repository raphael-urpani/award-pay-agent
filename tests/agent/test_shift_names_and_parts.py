"""Two changes after the third live explanation run (2026-12-23):

1. Internal shift IDs ("S02") never reach the explanation input or the
   template. A shift is named by its date, and by its times where the date
   alone doesn't say which shift it is (no date, or two shifts that day).
   DEV-0097's recorded explanation said "(shift S02)", copied from the
   supplied value's label.
2. Every underpaid outcome gets a code-written parts sentence: how the lines'
   differences make up the underpayment, checked by code to add up exactly.
   Where hours were paid on the wrong line, the wrong-line sentence that
   already gives the parts is the parts sentence. The explainer must use it
   as written and never add or total figures itself."""

import asyncio
import re
from datetime import date, time
from decimal import Decimal

import pytest
from agent_standins import documents, perfect_models
from extraction_standins import extraction_from_truth

from award_agent.agent.explain import (
    INSTRUCTIONS,
    PROMPT_VERSION,
    Explainer,
    template_body,
)
from award_agent.agent.flow import run_agent, run_on_inputs
from award_agent.agent.grounding import check_grounding
from award_agent.agent.questions import shift_name
from award_agent.agent.result import LineResult, parts_sentence
from award_agent.evals.judge import role_violations
from award_agent.evals.simulated_user import DontKnowUser, MainUser
from award_agent.extraction.models import Read, ReadStatus
from award_agent.extraction.normalise import normalise
from award_agent.extraction.verdict import Outcome
from award_agent.synthetic.load import agent_inputs
from award_agent.synthetic.models import LineKind

SHIFT_ID = re.compile(r"\bS\d{2}\b")
PROMPT_BEFORE = "c9179a6b00cf"  # the prompt the third live run used


def _run(case, pair, user, rate_book, calendar):
    payslip, roster = documents(pair)
    return asyncio.run(
        run_agent(
            payslip,
            roster,
            models=perfect_models(pair),
            user=user,
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(None),
        )
    )


@pytest.fixture(scope="module")
def runs(dev_cases, rendered, rate_book, calendar):
    """Every dev case, with the main user and with the "don't know" user."""
    out = {}
    for c in dev_cases:
        for name, user in (
            ("main", MainUser(agent_inputs(c))),
            ("dont_know", DontKnowUser()),
        ):
            out[(c.case_id, name)] = _run(
                c, rendered[c.case_id], user, rate_book, calendar
            )
    return out


# --- 1. No internal shift IDs -------------------------------------------------------------


def test_no_shift_id_in_any_explanation_input_or_template(runs):
    found = []
    for key, run in runs.items():
        if SHIFT_ID.search(run.result.model_dump_json()):
            found.append((key, "input"))
        if SHIFT_ID.search(template_body(run.result)):
            found.append((key, "template"))
    assert found == []


def test_a_supplied_shift_time_is_named_by_the_shift_date(runs):
    r = runs[("DEV-0097", "main")].result
    (supplied,) = r.supplied
    assert supplied.field == "finish time of your shift on 1 January 2027"
    assert supplied.value == "9:45 pm"
    assert (
        "You told me that the finish time of your shift on 1 January 2027 was 9:45 pm."
        in template_body(r)
    )
    assert check_grounding(template_body(r), r).passed


def test_the_supplied_value_sentence_reads_for_other_fields(runs):
    body = template_body(runs[("DEV-0001", "main")].result)
    assert "You told me" not in body  # nothing supplied: no sentence
    with_gross = [
        run.result
        for run in runs.values()
        if [s.field for s in run.result.supplied] == ["gross pay"]
    ]
    assert with_gross, "a dev case where the user supplied only the gross"
    for r in with_gross:
        assert (
            f"You told me that the gross pay was {r.supplied[0].value}."
            in template_body(r)
        )


@pytest.mark.parametrize(
    ("kwargs", "name"),
    [
        (
            {"on": date(2027, 1, 1), "start": time(16), "finish": time(21, 45)},
            "your shift on Friday 1 January 2027",
        ),
        (
            {
                "on": date(2027, 1, 1),
                "start": time(16),
                "finish": time(21, 45),
                "same_day": True,
            },
            "your shift on Friday 1 January 2027 from 4:00 pm to 9:45 pm",
        ),
        (
            {"on": date(2027, 1, 1), "start": time(9), "same_day": True},
            "your shift on Friday 1 January 2027 starting 9:00 am",
        ),
        (
            {"start": time(16), "finish": time(21, 45)},
            "your shift from 4:00 pm to 9:45 pm",
        ),
        ({"start": time(16)}, "your shift starting 4:00 pm"),
        ({"finish": time(0)}, "your shift finishing midnight"),
        ({"position": 2}, "the 2nd shift on your roster"),
        ({"position": 11}, "the 11th shift on your roster"),
        ({"position": 23}, "the 23rd shift on your roster"),
    ],
)
def test_a_shift_is_named_by_its_date_and_times(kwargs, name):
    assert shift_name(**kwargs) == name


def test_the_result_form_of_a_shift_name_has_no_weekday():
    assert (
        shift_name(on=date(2027, 1, 1), weekday=False) == "your shift on 1 January 2027"
    )


def test_a_shift_with_no_date_is_named_by_its_times_in_questions_and_the_input(
    cases_by_id, rendered, rate_book, calendar
):
    # DEV-0001 with the second shift's date unreadable.
    case = cases_by_id["DEV-0001"]
    payslip, roster = rendered["DEV-0001"]
    ro = extraction_from_truth(roster.truth)
    second = ro.shifts[1]
    shifts = list(ro.shifts)
    shifts[1] = second.model_copy(update={"date": Read(status=ReadStatus.UNREADABLE)})
    x = normalise(
        extraction_from_truth(payslip.truth),
        ro.model_copy(update={"shifts": tuple(shifts)}),
    )
    run = asyncio.run(
        run_on_inputs(
            x,
            user=DontKnowUser(),
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(None),
        )
    )
    s = x.roster[1]
    times = f"from {_clock(s.start.value)} to {_clock(s.finish.value)}"
    (q,) = run.rounds[0].questions
    assert q.code == "field.shift_date"
    assert f"the date of your shift {times}" in q.text
    assert not SHIFT_ID.search(q.text)
    assert run.result.outcome is Outcome.NEEDS_CONFIRMATION
    (reason,) = run.result.reasons
    assert f"your shift {times}" in reason.text
    assert not SHIFT_ID.search(run.result.model_dump_json())
    assert not SHIFT_ID.search(template_body(run.result))
    assert case.case_id == "DEV-0001"


def _clock(t: time) -> str:
    from award_agent.agent.result import time_text

    return time_text(t)


# --- 2. A parts sentence for every underpaid outcome -------------------------------------


def _line(kind, name, difference, unit="hours"):
    return LineResult(
        kind=kind, name=name, unit=unit, difference=Decimal(difference), why="."
    )


def test_two_parts_in_the_example_form():
    lines = (
        _line(LineKind.ORDINARY, "Ordinary hours", "184.00"),
        _line(LineKind.SATURDAY, "Saturday hours", "57.12"),
        _line(LineKind.SUNDAY, "Sunday hours", "0.00"),
    )
    assert parts_sentence(lines, Decimal("241.12")) == (
        "The $241.12 is $184.00 short on ordinary hours plus $57.12 short on "
        "Saturday hours."
    )


def test_one_part():
    lines = (_line(LineKind.SATURDAY, "Saturday hours", "57.12"),)
    assert parts_sentence(lines, Decimal("57.12")) == (
        "The whole $57.12 shortfall is on Saturday hours."
    )


def test_three_parts_with_an_addition():
    lines = (
        _line(LineKind.ORDINARY, "Ordinary hours", "10.00"),
        _line(LineKind.PUBLIC_HOLIDAY, "Public holiday hours", "20.50"),
        _line(LineKind.LATE_NIGHT, "Late-night addition", "2.81", unit="count"),
    )
    assert parts_sentence(lines, Decimal("33.31")) == (
        "The $33.31 is $10.00 short on ordinary hours plus $20.50 short on public "
        "holiday hours plus $2.81 short on the late-night addition."
    )


def test_a_line_paid_above_the_minimum_is_taken_off():
    lines = (
        _line(LineKind.SUNDAY, "Sunday hours", "60.00"),
        _line(LineKind.ORDINARY, "Ordinary hours", "-5.00"),
    )
    assert parts_sentence(lines, Decimal("55.00")) == (
        "The $55.00 is $60.00 short on Sunday hours less $5.00 paid above the "
        "minimum on ordinary hours."
    )


@pytest.mark.parametrize("total", ["241.11", "241.13", "0.00"])
def test_no_sentence_if_the_parts_do_not_add_up_exactly(total):
    lines = (
        _line(LineKind.ORDINARY, "Ordinary hours", "184.00"),
        _line(LineKind.SATURDAY, "Saturday hours", "57.12"),
    )
    assert parts_sentence(lines, Decimal(total)) is None


def _parts_of(r) -> list[str]:
    return [
        s
        for s in r.statements
        if re.match(r"The (whole )?\$[\d,.]+ (is|shortfall is on) ", s)
        or re.search(r" short \(.* = \$", s)
    ]


def _check_adds_up(sentence: str, total: Decimal) -> None:
    whole = re.match(r"The whole \$([\d,.]+) shortfall is on ", sentence)
    if whole:  # one line short
        assert Decimal(whole[1].replace(",", "")) == total
        return
    head = re.match(r"The \$([\d,.]+) is (.*)\.$", sentence)
    if head:  # the general form
        assert Decimal(head[1].replace(",", "")) == total
        value = Decimal(0)
        for word, amount in re.findall(r"(^|plus |less )\$([\d,.]+)", head[2]):
            amount = Decimal(amount.replace(",", ""))
            value += -amount if word == "less " else amount
        assert value == total, sentence
        return
    sums = re.search(r"\((.*) = \$([\d,.]+)\)\.$", sentence)  # the wrong-line form
    value = Decimal(0)
    for sign, amount in re.findall(r"(^|[+−])\s*\$([\d,.]+)", sums[1]):
        value += -Decimal(amount) if sign == "−" else Decimal(amount)
    assert value == Decimal(sums[2]) == total, sentence


def test_every_underpaid_outcome_has_exactly_one_parts_sentence(runs):
    underpaid = [
        (key, run.result)
        for key, run in runs.items()
        if run.result.outcome is Outcome.UNDERPAID
    ]
    assert len([k for k, _ in underpaid if k[1] == "main"]) == 110
    for key, r in underpaid:
        parts = _parts_of(r)
        assert len(parts) == 1, (key, r.statements)
        assert r.statements[-1] == parts[0], key  # last, after any wrong-line ones
        _check_adds_up(parts[0], r.underpayment)


def test_no_parts_sentence_unless_underpaid(runs):
    for key, run in runs.items():
        if run.result.outcome is not Outcome.UNDERPAID:
            assert run.result.statements == (), key


def test_a_case_without_wrong_line_hours_gets_the_general_form(runs):
    r = runs[("DEV-0007", "main")].result  # the casual loading was left off
    assert r.statements == (parts_sentence(r.lines, r.underpayment),)
    assert r.statements[0].startswith(f"The ${r.underpayment} is ")


def test_a_wrong_line_case_keeps_its_own_parts_sentence(runs):
    r = runs[("DEV-0050", "main")].result
    assert r.statements[-1] == (
        "You were due $578.84 for those hours but were paid $257.26 for them as "
        "ordinary hours, so you are $321.58 short ($578.84 − $257.26 = $321.58)."
    )
    assert len(r.statements) == 2


def test_the_parts_sentence_is_in_the_template_and_passes_the_checks(runs):
    for key, run in runs.items():
        r = run.result
        if r.outcome is not Outcome.UNDERPAID:
            continue
        body = template_body(r)
        assert r.statements[-1] in body, key
        assert check_grounding(body, r).passed, key
        assert role_violations(body, r) == (), key


def test_the_prompt_says_to_use_the_parts_sentence_and_never_total_figures():
    assert "how the underpayment is made up" in INSTRUCTIONS
    assert "never add, total or split figures yourself" in INSTRUCTIONS
    assert PROMPT_VERSION != PROMPT_BEFORE
