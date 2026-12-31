"""Question templates (agent design section 2; decision 38)."""

from datetime import date

import pytest

from award_agent.agent import questions as q
from award_agent.extraction.checks import CheckResult
from award_agent.extraction.models import State
from award_agent.extraction.verdict import MissingField
from award_agent.rules.models import CantCheckCode

FIELD_TARGETS = [
    "classification",
    "period_start",
    "period_end",
    "gross",
    "lines.ordinary.quantity",
    "lines.late_night.quantity",
    "lines.saturday.rate",
    "lines.sunday.amount",
    "shifts.S02.date",
    "shifts.S02.start",
    "shifts.S02.finish",
    "shifts.S02.meal_break",
]
ABSENT = (State.NOT_SHOWN, State.UNREADABLE, State.UNPARSEABLE)


def missing(target: str, state: State, source: str | None = None) -> MissingField:
    document = "roster" if target.startswith("shifts") else "payslip"
    return MissingField(target=target, document=document, state=state, source=source)


def test_every_can_t_check_code_has_user_wording():
    assert set(q.CANT_CHECK_TEMPLATES) == set(CantCheckCode)
    for code, template in q.CANT_CHECK_TEMPLATES.items():
        assert template.strip(), code
        assert "decision" not in template.lower(), code  # no project decision numbers


def test_every_blocking_check_and_invalid_times_has_a_template():
    assert set(q.CHECK_TEMPLATES) >= {"C1", "C2", "C3", "C4", "C5", "C6", "C8"}
    assert "invalid_times" in q.CHECK_TEMPLATES
    assert "C7" not in q.CHECK_TEMPLATES  # C7 never blocks, so it never asks


def test_every_field_state_has_its_own_message():
    assert set(q.STATE_MESSAGES) == set(ABSENT)
    texts = set(q.STATE_MESSAGES.values())
    assert len(texts) == 3


@pytest.mark.parametrize("target", FIELD_TARGETS)
def test_not_shown_unreadable_and_unparseable_read_differently(target):
    texts = {
        state: q.field_question(
            missing(target, state, "12x.5" if state is State.UNPARSEABLE else None),
            shift_date=date(2026, 11, 3),
        ).text
        for state in ABSENT
    }
    assert len(set(texts.values())) == 3, texts
    assert "doesn't show" in texts[State.NOT_SHOWN]
    assert "couldn't read" in texts[State.UNREADABLE]
    # No guess at why (2026-12-23): it may be glare, a fold, or a crop.
    assert "covered, blurred or cut off" not in texts[State.UNREADABLE]
    assert '"12x.5"' in texts[State.UNPARSEABLE]  # the printed text, quoted
    assert "couldn't read" not in texts[State.NOT_SHOWN]
    assert "doesn't show" not in texts[State.UNREADABLE]


def test_a_field_question_says_what_to_answer_and_names_its_target():
    gross = q.field_question(missing("gross", State.UNREADABLE))
    assert gross.target == "gross"
    assert gross.answer_type is q.AnswerType.MONEY
    assert gross.text == (
        "I couldn't read the gross pay on your payslip. What is the gross pay on this "
        "payslip, before tax? For example $845.20. Or send a clearer copy."
    )
    finish = q.field_question(
        missing("shifts.S02.finish", State.NOT_SHOWN), shift_date=date(2026, 11, 3)
    )
    assert finish.answer_type is q.AnswerType.TIME
    assert finish.text == (
        "Your roster doesn't show the finish time of your shift on Tuesday 3 "
        "November 2026. What time did that shift finish? For example 6:30pm."
    )


def test_unparseable_printed_text_is_quoted_and_cut_short():
    long = "x" * 200
    text = q.field_question(missing("gross", State.UNPARSEABLE, long)).text
    assert '"' + "x" * 40 + '…"' in text
    assert "x" * 41 not in text


def test_the_can_t_check_wording_matches_section_2_4():
    rate_change = q.cant_check_question(
        CantCheckCode.RATE_CHANGE_PAY_PERIOD, dates=(date(2026, 7, 6),)
    )
    assert rate_change.asks and rate_change.target == "first_full_pay_period_start"
    assert rate_change.answer_type is q.AnswerType.DATE
    assert "When did your first full pay period on or after 1 July 2026 start?" in (
        rate_change.text
    )
    holiday = q.cant_check_question(
        CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED, dates=(date(2026, 12, 25),)
    )
    assert not holiday.asks  # a statement: nothing the user can answer
    assert "cl. 24.3" in holiday.text and "Fair Work Ombudsman" in holiday.text


def test_check_questions_carry_the_check_s_own_figures():
    result = CheckResult(
        code="C1",
        passed=False,
        blocking=True,
        detail="lines add up to 800.00, gross is 845.20",
    )
    question = q.check_question(
        result,
        items=(
            q.Item(
                target="gross",
                label="Gross pay",
                shown="$845.20",
                answer_type=q.AnswerType.MONEY,
            ),
        ),
        figures={"sum": "$800.00", "gross": "$845.20"},
    )
    assert question.answer_type is q.AnswerType.CONFIRM
    assert "add up to $800.00" in question.text and "$845.20" in question.text
    assert "1. Gross pay: $845.20" in question.text
