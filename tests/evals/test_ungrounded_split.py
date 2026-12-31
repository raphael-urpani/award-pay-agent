"""Ungrounded numbers, split fairly (2026-12-24).

A number in an explanation that is in neither our structured result nor the
documents is either:
- in the pay guide or the award text: true, but not from our result (a rate
  read from the guide, "10 pm", "1 July 2026"); a clause number counts only if
  the award has it and the sentence citing it is about what that clause is
  about (the pay guide cites no clauses, so a clause the model cites came from
  its own memory);
- found nowhere: the model's own working, or invented ("47.5" hours, a clause
  that is about something else);
- or, for a date with no year, a date of the case after all: the strict count
  misses those, so they are taken back out.
"""

from datetime import date

from award_agent.evals.ungrounded_split import Sources, split_ungrounded

GUIDE = """When do the rates in the pay guide apply from? The first full pay period
starting on or after 01 July 2026.
Table 3 Casual
Ordinary hourly $40.16 Saturday $48.20 Public holiday $80.33
Monday to Friday - 10pm to midnight $2.95 per hour or part
minimum engagement of 2 hours
"""
AWARD = """18. Minimum rates
18.1 An employer must pay an adult employee the minimum rates of pay
24. Penalty rates
24.2 Employees must be paid the penalty rates for work between 10.00 pm and
midnight, and midnight and 6.00 am, at 225% on a public holiday.
29. Family and domestic violence leave
11.3 A casual employee must be engaged and paid for at least 2 consecutive hours
"""
SOURCES = Sources.from_texts(GUIDE, AWARD)
CASE_DATES = {date(2027, 3, 27), date(2027, 3, 29)}


def _split(text, items):
    return split_ungrounded(text, items, SOURCES, CASE_DATES)


def test_numbers_in_the_guide_or_award_are_true_but_not_ours():
    text = (
        "Your Saturday rate is $48.20. After 10 pm there is an addition, and "
        "public holidays are paid at 225%. The rates apply from 1 July 2026 "
        "(Table 3), with a minimum of two hours."
    )
    items = ("$48.20", "10 pm", "225%", "1 July 2026", "Table 3", "two hours")
    s = _split(text, items)
    assert s.in_sources == items
    assert s.invented == () and s.case_dates == ()


def test_times_match_however_the_source_writes_them():
    for item in ("10 pm", "10pm", "10:00 pm", "22:00", "6 am", "6:00 am.", "00:00"):
        assert _split(f"from {item}", (item,)).in_sources == (item,), item


def test_a_clause_counts_only_if_the_sentence_is_about_it():
    text = (
        "The ordinary rate is $32.13 (clause 18, minimum rates). Work on a public "
        "holiday is paid at 225% (clause 29). Weekend work attracts penalty rates "
        "(clause 24). This is above the casual minimum engagement (clause 11.3)."
    )
    s = _split(text, ("clause 18", "clause 29", "clause 24", "clause 11.3"))
    assert s.in_sources == ("clause 18", "clause 24", "clause 11.3")
    assert s.invented == ("clause 29",)  # cl. 29 is family and domestic violence


def test_a_clause_the_award_doesnt_have_is_invented():
    s = _split("Pay is due under clause 34.", ("clause 34",))
    assert s.invented == ("clause 34",)


def test_the_model_s_own_working_is_found_nowhere():
    s = _split("Six weekday shifts (47.5 hours).", ("47.5", "1 hour 45 minutes"))
    assert s.invented == ("47.5", "1 hour 45 minutes")


def test_a_date_with_no_year_that_is_the_case_s_own_is_taken_out():
    s = _split("On Saturday 27 March you worked.", ("Saturday 27 March", "3 Nov"))
    assert s.case_dates == ("Saturday 27 March",)
    assert s.invented == ("3 Nov",)


def test_nothing_ungrounded_splits_into_nothing():
    s = _split("You were paid correctly.", ())
    assert s.in_sources == s.invented == s.case_dates == ()


def test_a_case_date_counts_with_or_without_a_year_and_after_midnight():
    # Case dates are every day of the pay period and the day after it: the
    # shifts, the morning after a shift that crossed midnight, and the
    # public holidays the baseline was given.
    dates = {date(2026, 12, 28), date(2026, 12, 29), date(2026, 12, 30)}
    s = split_ungrounded(
        "Midnight to 2:45am on Wednesday 30 Dec, and Monday 28 December 2026.",
        ("Wednesday 30 Dec", "28 December 2026"),
        SOURCES,
        dates,
    )
    assert s.case_dates == ("Wednesday 30 Dec", "28 December 2026")
