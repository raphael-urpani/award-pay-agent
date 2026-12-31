"""Layer 2 parsers (docs/design/extraction.md section 1.4).

Each parser accepts a fixed list of formats and rejects everything else,
including near misses. It never guesses.
"""

from datetime import date, time
from decimal import Decimal

import pytest

from award_agent.extraction.normalise import (
    ParseError,
    parse_classification,
    parse_count,
    parse_date,
    parse_frequency,
    parse_minutes,
    parse_money,
    parse_time,
)
from award_agent.rules.models import EmploymentType, Level
from award_agent.synthetic.models import Frequency

PERIOD = (date(2026, 11, 2), date(2026, 11, 15))  # Mon 2 Nov - Sun 15 Nov 2026
NEW_YEAR = (date(2026, 12, 28), date(2027, 1, 10))


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("2026-11-03", date(2026, 11, 3)),
        ("03/11/2026", date(2026, 11, 3)),
        ("3/11/2026", date(2026, 11, 3)),
        ("3 Nov 2026", date(2026, 11, 3)),
        ("03 Nov 2026", date(2026, 11, 3)),
        ("Tue 3 Nov", date(2026, 11, 3)),
        ("  Tue 3 Nov ", date(2026, 11, 3)),
    ],
)
def test_dates(text, want):
    assert parse_date(text, PERIOD) == want


def test_a_date_without_a_year_takes_it_from_the_pay_period():
    assert parse_date("Thu 31 Dec", NEW_YEAR) == date(2026, 12, 31)
    assert parse_date("Fri 1 Jan", NEW_YEAR) == date(2027, 1, 1)


@pytest.mark.parametrize(
    "text",
    [
        "31/02/2026",  # no 31 February
        "2026-02-31",
        "2026-13-01",
        "11/03/2026x",
        "2026/11/03",
        "11-03-2026",
        "3 November 2026",
        "3 Nov 26",
        "Wed 3 Nov",  # 3 Nov 2026 is a Tuesday
        "Tue 3/11",  # not an accepted form
        "",
    ],
)
def test_dates_rejected(text):
    with pytest.raises(ParseError):
        parse_date(text, PERIOD)


def test_a_date_without_a_year_must_fall_in_the_period():
    with pytest.raises(ParseError):
        parse_date("Tue 1 Dec", PERIOD)  # inside no pay period year
    with pytest.raises(ParseError):
        parse_date("Tue 3 Nov", None)  # no period to take the year from


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("18:30", time(18, 30)),
        ("09:45", time(9, 45)),
        ("9:45", time(9, 45)),
        ("00:00", time(0, 0)),
        ("1830", time(18, 30)),
        ("0630", time(6, 30)),
        ("6:30 pm", time(18, 30)),
        ("6:30 am", time(6, 30)),
        ("12:00 pm", time(12, 0)),
        ("12:15 am", time(0, 15)),
        ("6.30pm", time(18, 30)),
        ("6:30PM", time(18, 30)),
    ],
)
def test_times(text, want):
    assert parse_time(text) == want


@pytest.mark.parametrize(
    "text",
    [
        "13:60",
        "24:00",
        "2400",
        "1860",
        "13:00 pm",
        "0:30 am",
        "6:30 p.m.",
        "630",
        "18.30",
        "6:3 pm",
        "",
    ],
)
def test_times_rejected(text):
    with pytest.raises(ParseError):
        parse_time(text)


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("6.75", 405),
        ("6.00", 360),
        ("0.50", 30),
        ("6.1", 366),
        ("6:45", 405),
        ("14:45", 885),
        ("0:30", 30),
        ("6h 45m", 405),
        ("6h", 360),
    ],
)
def test_hours(text, want):
    assert parse_minutes(text) == want


@pytest.mark.parametrize(
    "text", ["6.33", "6:60", "6:5", "-1.00", "6,75", "6.75 hrs", "", "0.00"]
)
def test_hours_rejected(text):
    with pytest.raises(ParseError):
        parse_minutes(text)


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("$1,134.28", Decimal("1134.28")),
        ("1134.28", Decimal("1134.28")),
        ("1,134.28", Decimal("1134.28")),
        ("$33.05", Decimal("33.05")),
        ("27.0800", Decimal("27.0800")),
        ("$0.95", Decimal("0.95")),
        ("$12,345,678.90", Decimal("12345678.90")),
    ],
)
def test_money(text, want):
    got = parse_money(text)
    assert got == want
    assert got.as_tuple().exponent == want.as_tuple().exponent  # places kept for C7


@pytest.mark.parametrize(
    "text",
    [
        "$1,13.28",
        "1134,28",
        "12.3",
        "12",
        "12.34567",
        "$-5.00",
        "-5.00",
        "$ 5.00",
        "5.00$",
        "",
        "1,1134.28",
    ],
)
def test_money_rejected(text):
    with pytest.raises(ParseError):
        parse_money(text)


@pytest.mark.parametrize(
    ("text", "want"), [("2", 2), ("× 2", 2), ("×2", 2), ("12", 12)]
)
def test_counts(text, want):
    assert parse_count(text) == want


@pytest.mark.parametrize("text", ["0", "2.0", "x 2", "-1", "two", ""])
def test_counts_rejected(text):
    with pytest.raises(ParseError):
        parse_count(text)


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("Casual Level 2", (EmploymentType.CASUAL, Level.LEVEL_2)),
        ("Level 2 (Casual)", (EmploymentType.CASUAL, Level.LEVEL_2)),
        ("Casual – L2", (EmploymentType.CASUAL, Level.LEVEL_2)),
        ("Casual - L2", (EmploymentType.CASUAL, Level.LEVEL_2)),
        ("Part-time Introductory", (EmploymentType.PART_TIME, Level.INTRODUCTORY)),
        ("Introductory (Full-time)", (EmploymentType.FULL_TIME, Level.INTRODUCTORY)),
        ("Full-time – Introductory", (EmploymentType.FULL_TIME, Level.INTRODUCTORY)),
        ("full-time level 6", (EmploymentType.FULL_TIME, Level.LEVEL_6)),
    ],
)
def test_classifications(text, want):
    assert parse_classification(text) == want


@pytest.mark.parametrize(
    "text",
    [
        "Casual Level 7",
        "Casual Lvl 2",
        "Casual L2",
        "Level 2",
        "Casual",
        "Casual Level 2 cook",
        "Fulltime Level 1",
    ],
)
def test_classifications_never_matched_loosely(text):
    with pytest.raises(ParseError):
        parse_classification(text)


def test_frequencies():
    assert parse_frequency("Weekly") is Frequency.WEEKLY
    assert parse_frequency("fortnightly") is Frequency.FORTNIGHTLY
    for text in ("Monthly", "Fortnight", "2 weeks", ""):
        with pytest.raises(ParseError):
            parse_frequency(text)
