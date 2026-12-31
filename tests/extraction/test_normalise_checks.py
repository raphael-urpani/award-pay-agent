"""Layer 1 to layer 2, the loading-line merge, and checks C1-C8
(docs/design/extraction.md sections 1.4 and 4; decision 31)."""

from datetime import date, time
from decimal import Decimal

from award_agent.extraction.checks import run_checks
from award_agent.extraction.models import (
    LineKindGuess,
    PayslipExtraction,
    PrintedLine,
    PrintedShift,
    Read,
    ReadStatus,
    RosterExtraction,
    State,
)
from award_agent.extraction.normalise import normalise
from award_agent.rules.models import EmploymentType, Level
from award_agent.synthetic.models import Frequency, LineKind


def read(text: str) -> Read:
    return Read(status=ReadStatus.READ, text=text)


NOT_SHOWN = Read(status=ReadStatus.NOT_SHOWN)
UNREADABLE = Read(status=ReadStatus.UNREADABLE)


def line(kind, qty, rate, amount, label="x", loading_for=None) -> PrintedLine:
    return PrintedLine(
        label=read(label),
        kind=LineKindGuess(kind),
        loading_for=LineKindGuess(loading_for) if loading_for else None,
        quantity=read(qty) if isinstance(qty, str) else qty,
        rate=read(rate) if isinstance(rate, str) else rate,
        amount=read(amount) if isinstance(amount, str) else amount,
    )


# Casual Level 3, week of Mon 10 Aug 2026. 6.50 h at $34.96 = $227.24; one
# late night addition at $2.95. Worked: 6.00 h on Tue, 0.50 h on Wed.
LINES = (
    line("ordinary", "6.50", "$34.96", "$227.24"),
    line("late_night", "1", "$2.95", "$2.95"),
)


def payslip(**changes) -> PayslipExtraction:
    base = {
        "employer_code": read("ER-01"),
        "employee_code": read("EMP-0001"),
        "classification": read("Casual Level 3"),
        "period_start": read("2026-08-10"),
        "period_end": read("2026-08-16"),
        "pay_date": read("2026-08-19"),
        "frequency": read("Weekly"),
        "lines": LINES,
        "gross": read("$230.19"),
    }
    return PayslipExtraction(**{**base, **changes})


SHIFTS = (
    PrintedShift(
        date=read("2026-08-11"),
        start=read("10:00"),
        finish=read("16:30"),
        meal_break_start=read("13:00"),
        meal_break_end=read("13:30"),
        hours_shown=read("6.00"),
    ),
    PrintedShift(
        date=read("2026-08-12"),
        start=read("09:00"),
        finish=read("09:30"),
        meal_break_start=NOT_SHOWN,
        meal_break_end=NOT_SHOWN,
        hours_shown=read("0.50"),
    ),
)


def roster(**changes) -> RosterExtraction:
    base = {
        "employee_code": read("EMP-0001"),
        "classification": read("Casual Level 3"),
        "period_start": read("2026-08-10"),
        "period_end": read("2026-08-16"),
        "shifts": SHIFTS,
    }
    return RosterExtraction(**{**base, **changes})


def checks(p=None, r=None) -> dict:
    return {c.code: c for c in run_checks(normalise(p or payslip(), r or roster()))}


def failed(p=None, r=None) -> set[str]:
    return {code for code, c in checks(p, r).items() if c.passed is False}


# --- Normalisation ----------------------------------------------------------------


def test_normalise_builds_layer_2():
    x = normalise(payslip(), roster())
    assert x.employment_type.value is EmploymentType.CASUAL
    assert x.level.value is Level.LEVEL_3
    assert x.classification.value == "casual Level 3"  # the AgentInputs spelling
    assert x.period_start.value == date(2026, 8, 10)
    assert x.frequency.value is Frequency.WEEKLY
    assert x.frequency.state is State.VALUE
    assert x.first_full_pay_period_start.state is State.NOT_SHOWN  # never on a document
    assert [ln.kind for ln in x.lines] == [LineKind.ORDINARY, LineKind.LATE_NIGHT]
    assert x.lines[0].quantity.value == 390
    assert x.lines[0].rate.value == Decimal("34.96")
    assert x.lines[1].quantity.value == 1
    assert x.gross.value == Decimal("230.19")
    assert x.roster[0].shift_id == "S01"
    assert x.roster[0].meal_break_end.value == time(13, 30)
    assert x.roster[1].meal_break_start.state is State.NOT_SHOWN
    assert x.roster[1].hours_shown.value == 30
    assert x.problems == ()


def test_every_value_keeps_its_source_text():
    x = normalise(payslip(), roster())
    assert x.gross.source == "$230.19"
    assert x.lines[0].quantity.source == "6.50"
    assert x.roster[0].start.source == "10:00"


def test_a_value_that_does_not_parse_is_unparseable_not_guessed():
    x = normalise(payslip(gross=read("$230.1")), roster())
    assert x.gross.state is State.UNPARSEABLE
    assert x.gross.value is None
    assert x.gross.source == "$230.1"


def test_unshown_and_unreadable_fields_stay_that_way():
    x = normalise(payslip(pay_date=NOT_SHOWN, gross=UNREADABLE), roster())
    assert x.pay_date.state is State.NOT_SHOWN
    assert x.gross.state is State.UNREADABLE


def test_frequency_is_derived_from_the_dates_when_not_printed():
    x = normalise(payslip(frequency=NOT_SHOWN), roster())
    assert x.frequency.value is Frequency.WEEKLY
    assert x.frequency.state is State.DERIVED
    nine_days = normalise(
        payslip(frequency=NOT_SHOWN, period_end=read("2026-08-18")), roster()
    )
    assert nine_days.frequency.state is State.NOT_SHOWN


def test_classification_comes_from_the_roster_if_the_payslip_hides_it():
    x = normalise(payslip(classification=UNREADABLE), roster())
    assert x.level.value is Level.LEVEL_3
    unmapped = normalise(payslip(classification=read("Chef")), roster())
    assert unmapped.employment_type.state is State.UNPARSEABLE


def test_roster_dates_without_a_year_use_the_pay_period():
    shifts = (SHIFTS[0].model_copy(update={"date": read("Tue 11 Aug")}), SHIFTS[1])
    x = normalise(payslip(), roster(shifts=shifts))
    assert x.roster[0].date.value == date(2026, 8, 11)


# --- The loading-line merge (decision 31) ------------------------------------------

# Casual Level 3, 30 minutes: base $27.97 -> $13.99; full $34.96 -> $17.48;
# so the loading line is $17.48 - $13.99 = $3.49 at $34.96 - $27.97 = $6.99.
# On its own, 0.50 h x $6.99 = $3.495 -> $3.50: a cent off its printed amount.
SPLIT = (
    line("ordinary", "0.50", "$27.97", "$13.99", label="Ordinary hours (base rate)"),
    line(
        "loading_component",
        "0.50",
        "$6.99",
        "$3.49",
        label="Casual loading 25%",
        loading_for="ordinary",
    ),
)


def split_payslip(lines=SPLIT, gross="$17.48") -> PayslipExtraction:
    return payslip(lines=lines, gross=read(gross))


ONE_SHIFT = roster(
    shifts=(SHIFTS[1].model_copy(update={"date": read("2026-08-11")}),),
)


def test_the_loading_line_merges_by_exact_addition():
    x = normalise(split_payslip(), ONE_SHIFT)
    assert len(x.lines) == 1
    merged = x.lines[0]
    assert merged.kind is LineKind.ORDINARY
    assert merged.merged
    assert merged.quantity.value == 30
    assert merged.rate.value == Decimal("34.96")
    assert merged.amount.value == Decimal("17.48")
    assert x.problems == ()


def test_c2_checks_the_merged_line_never_the_loading_line_alone():
    assert failed(split_payslip(), ONE_SHIFT) == set()


def test_a_loading_line_that_names_no_line_is_not_merged_and_is_flagged():
    orphan = (SPLIT[0], SPLIT[1].model_copy(update={"loading_for": None}))
    x = normalise(split_payslip(orphan), ONE_SHIFT)
    assert "loading_unmerged" in {p.code for p in x.problems}
    assert "C6" in failed(split_payslip(orphan), ONE_SHIFT)
    elsewhere = (
        SPLIT[0],
        SPLIT[1].model_copy(update={"loading_for": LineKindGuess.SUNDAY}),
    )
    assert "C6" in failed(split_payslip(elsewhere), ONE_SHIFT)


def test_a_loading_line_with_other_hours_is_flagged():
    odd = (SPLIT[0], SPLIT[1].model_copy(update={"quantity": read("0.75")}))
    x = normalise(split_payslip(odd), ONE_SHIFT)
    assert "loading_quantity_mismatch" in {p.code for p in x.problems}


def test_an_unreadable_part_makes_the_merged_value_unreadable():
    hidden = (SPLIT[0].model_copy(update={"rate": UNREADABLE}), SPLIT[1])
    x = normalise(split_payslip(hidden), ONE_SHIFT)
    assert x.lines[0].rate.state is State.UNREADABLE
    assert x.lines[0].amount.value == Decimal("17.48")


# --- Checks C1-C8 ----------------------------------------------------------------


def test_a_consistent_case_passes_every_check():
    results = checks()
    assert list(results) == ["C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8"]
    assert all(c.passed for c in results.values()), results
    assert [c.blocking for c in results.values()] == [True] * 6 + [False, True]


def test_c1_lines_must_add_up_to_the_gross():
    assert failed(payslip(gross=read("$230.20"))) == {"C1"}


def test_c2_each_line_must_be_quantity_times_rate():
    wrong_rate = (line("ordinary", "6.50", "$34.97", "$227.24"), LINES[1])
    assert failed(payslip(lines=wrong_rate)) == {"C2"}
    wrong_count = (LINES[0], line("late_night", "2", "$2.95", "$2.95"))
    assert failed(payslip(lines=wrong_count)) == {"C2"}


def test_c3_the_period_is_7_or_14_days_and_matches_the_frequency():
    assert "C3" in failed(payslip(frequency=read("Fortnightly")))
    eight = payslip(period_end=read("2026-08-17"))
    assert "C3" in failed(eight, roster(period_end=read("2026-08-17")))


def test_c4_printed_hours_must_match_the_times():
    shifts = (SHIFTS[0].model_copy(update={"hours_shown": read("6.50")}), SHIFTS[1])
    assert failed(r=roster(shifts=shifts)) == {"C4"}


def test_c5_dates_periods_and_codes_must_agree():
    outside = (SHIFTS[0].model_copy(update={"date": read("2026-08-17")}), SHIFTS[1])
    assert failed(r=roster(shifts=outside)) == {"C5"}
    assert failed(r=roster(period_start=read("2026-08-03"))) == {"C5"}
    assert failed(r=roster(employee_code=read("EMP-0002"))) == {"C5"}
    assert failed(r=roster(classification=read("Casual Level 4"))) == {"C5"}
    # A code that isn't shown can't disagree.
    assert failed(r=roster(employee_code=NOT_SHOWN)) == set()


def test_c6_no_other_line_in_gross_and_no_duplicate_kinds():
    super_line = line("other", "1", "$21.00", "$21.00", label="Super")
    outside_gross = payslip(lines=(*LINES, super_line))
    assert failed(outside_gross) == set()
    inside_gross = payslip(lines=(*LINES, super_line), gross=read("$251.19"))
    assert "C6" in failed(inside_gross)
    twice = (
        line("ordinary", "6.00", "$34.96", "$209.76"),
        line("ordinary", "0.50", "$34.96", "$17.48"),
        LINES[1],
    )
    assert "C6" in failed(payslip(lines=twice))


def test_c7_is_a_note_never_a_block():
    three_places = (line("ordinary", "6.50", "$34.96", "$227.240"), LINES[1])
    results = checks(payslip(lines=three_places))
    assert results["C7"].passed is False
    assert results["C7"].blocking is False


def test_a_check_that_cannot_run_says_so():
    results = checks(payslip(gross=UNREADABLE))
    assert results["C1"].passed is None


# --- C8: each meal break lies inside its own shift ----------------------------------


def with_break(start, finish, b0, b1, hours=NOT_SHOWN):
    """Shift 0 of the fixture with other times; hours not shown, so C4 is out
    of the way and only C8 can see a misplaced break."""
    return SHIFTS[0].model_copy(
        update={
            "start": read(start),
            "finish": read(finish),
            "meal_break_start": b0 if isinstance(b0, Read) else read(b0),
            "meal_break_end": b1 if isinstance(b1, Read) else read(b1),
            "hours_shown": hours,
        }
    )


def c8(*shifts):
    return checks(r=roster(shifts=shifts))["C8"]


def test_c8_a_break_inside_its_shift_passes():
    assert c8(with_break("10:00", "16:30", "13:00", "13:30")).passed is True
    assert (
        c8(with_break("10:00", "16:30", "10:00", "10:30")).passed is True
    )  # ends touch
    assert c8(with_break("10:00", "16:30", "16:00", "16:30")).passed is True
    # an overnight shift, with its break before and after midnight
    assert c8(with_break("20:15", "02:45", "21:30", "22:00")).passed is True
    assert c8(with_break("20:15", "02:45", "23:45", "00:15")).passed is True
    assert c8(with_break("20:15", "02:45", "00:30", "01:00")).passed is True
    assert c8(with_break("10:00", "16:30", NOT_SHOWN, NOT_SHOWN)).passed is True


def test_c8_a_break_outside_its_shift_fails_and_blocks():
    result = c8(with_break("20:15", "02:45", "12:00", "12:30"))
    assert result.passed is False and result.blocking is True
    assert "S01" in result.detail and "12:00" in result.detail
    assert c8(with_break("10:00", "16:30", "17:00", "17:30")).passed is False
    assert c8(with_break("10:00", "16:30", "09:30", "10:00")).passed is False
    assert (
        c8(with_break("10:00", "16:30", "16:15", "16:45")).passed is False
    )  # overhangs
    assert c8(with_break("20:15", "02:45", "02:30", "03:00")).passed is False
    # an end before its start would be a break of more than 23 hours
    assert c8(with_break("10:00", "16:30", "13:30", "13:00")).passed is False


def test_c8_alone_catches_breaks_moved_to_the_wrong_rows():
    """The DEV-0194 pattern: each break copied onto the shift above it. Hours
    aren't shown (roster layouts B and C), so C4 can't see it; C8 can."""
    slipped = (
        with_break("19:00", "23:15", "21:30", "22:00"),  # belongs to the next shift
        with_break("20:15", "02:45", "12:00", "12:30"),
        with_break("08:00", "15:00", "20:15", "20:45"),
    )
    assert failed(r=roster(shifts=slipped)) == {"C8"}
    result = c8(*slipped)
    assert (
        "S02" in result.detail and "S03" in result.detail and "S01" not in result.detail
    )


def test_c8_is_skipped_when_a_break_or_shift_time_is_not_read():
    assert c8(with_break("10:00", "16:30", UNREADABLE, "13:30")).passed is None
    assert c8(with_break("10:00", "16:30", "13:00", NOT_SHOWN)).passed is None
