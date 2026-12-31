"""Parsing the user's answers and recording them (agent design 2.5)."""

from datetime import date, time
from decimal import Decimal

import pytest

from award_agent.agent.answers import Parsed, apply_answer, parse_reply
from award_agent.agent.questions import AnswerType, Item, Question
from award_agent.extraction.models import Got, State
from award_agent.rules.models import EmploymentType, Level


def question(answer_type: AnswerType, target: str = "gross", items=()) -> Question:
    return Question(
        code="test", target=target, text="?", answer_type=answer_type, items=items
    )


@pytest.mark.parametrize(
    ("answer_type", "text", "value"),
    [
        (AnswerType.MONEY, "$845.20", Decimal("845.20")),
        (AnswerType.MONEY, "1,134.28", Decimal("1134.28")),
        (AnswerType.TIME, "6:30pm", time(18, 30)),
        (AnswerType.TIME, "18:30", time(18, 30)),
        (AnswerType.DATE, "3/11/2026", date(2026, 11, 3)),
        (AnswerType.HOURS, "6.5", 390),
        (AnswerType.HOURS, "6", 360),
        (AnswerType.HOURS, "6 hours", 360),
        (AnswerType.COUNT, "2", 2),
        (
            AnswerType.CLASSIFICATION,
            "Casual Level 2",
            (EmploymentType.CASUAL, Level.LEVEL_2),
        ),
    ],
)
def test_answers_are_parsed_by_the_layer_2_parsers(answer_type, text, value):
    parsed = parse_reply(question(answer_type), text)
    assert parsed.kind == "value" and parsed.value == value


@pytest.mark.parametrize("text", ["I don't know", "dont know", "Not sure", "no idea"])
def test_don_t_know(text):
    assert parse_reply(question(AnswerType.MONEY), text).kind == "dont_know"


@pytest.mark.parametrize("text", ["about six and a half", "845", "$8x5.20", ""])
def test_an_answer_that_doesn_t_parse_is_never_guessed(text):
    assert parse_reply(question(AnswerType.MONEY), text).kind == "bad"


def test_a_meal_break_answer():
    q = question(AnswerType.MEAL_BREAK, "shifts.S01.meal_break")
    assert parse_reply(q, "No").value is None
    assert parse_reply(q, "12:00pm to 12:30pm").value == (time(12), time(12, 30))
    assert parse_reply(q, "12:00 - 12:30").value == (time(12), time(12, 30))


def test_confirm_or_correct_items():
    items = (
        Item(
            target="gross",
            label="Gross pay",
            shown="$845.20",
            answer_type=AnswerType.MONEY,
        ),
        Item(
            target="lines.ordinary.amount",
            label="Ordinary hours amount",
            shown="$500.00",
            answer_type=AnswerType.MONEY,
        ),
    )
    q = question(AnswerType.CONFIRM, "check.C1", items)
    assert parse_reply(q, "Yes, they're all right").kind == "confirm"
    parsed = parse_reply(q, "2: $520.00")
    assert parsed.kind == "corrections"
    assert parsed.corrections == {"lines.ordinary.amount": Decimal("520.00")}
    assert parse_reply(q, "3: $1.00").kind == "bad"  # no item 3
    assert parse_reply(q, "2: lots").kind == "bad"


def test_an_answer_is_recorded_as_user_supplied_beside_the_document_value(dev_inputs):
    x = dev_inputs
    before = x.gross
    after, supplied = apply_answer(
        x,
        "gross",
        Parsed(kind="value", value=Decimal("845.20")),
        "$845.20",
        "field.gross",
    )
    assert after.gross == Got(
        state=State.USER_SUPPLIED, value=Decimal("845.20"), source="user: $845.20"
    )
    assert after.gross.present
    assert supplied.document == before  # the document's value, kept
    assert supplied.target == "gross" and supplied.text == "$845.20"


def test_classification_and_shift_answers(dev_inputs):
    x, _ = apply_answer(
        dev_inputs,
        "classification",
        Parsed(kind="value", value=(EmploymentType.CASUAL, Level.LEVEL_2)),
        "Casual Level 2",
        "field.classification",
    )
    assert x.employment_type.value is EmploymentType.CASUAL
    assert x.level.value is Level.LEVEL_2
    assert x.classification.value == "casual Level 2"
    assert x.classification.state is State.USER_SUPPLIED
    x, _ = apply_answer(
        x, "shifts.S01.finish", Parsed(kind="value", value=time(23, 15)), "11:15pm", "f"
    )
    assert x.roster[0].finish.value == time(23, 15)
    x, _ = apply_answer(
        x, "shifts.S01.meal_break", Parsed(kind="value", value=None), "no", "f"
    )
    assert x.roster[0].meal_break_start.state is State.NOT_SHOWN
    x, _ = apply_answer(
        x,
        "lines.ordinary.rate",
        Parsed(kind="value", value=Decimal("31.23")),
        "$31.23",
        "f",
    )
    assert (
        x.line(x.lines[0].kind).rate.value == Decimal("31.23")
        or x.lines[0].kind.value != "ordinary"
    )
