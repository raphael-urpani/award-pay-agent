"""The development set (stage 4b): design sections 5, 6, 8 and 11.1.

The tests read the committed set in data/synthetic/dev/ and regenerate it.
They never open evals/heldout/ (CLAUDE.md).
"""

import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest

from award_agent.rules.engine import check_shift
from award_agent.rules.models import (
    CantCheckCode,
    DayKind,
    EmploymentType,
    Level,
    ResultStatus,
)
from award_agent.rules.segments import split_shift
from award_agent.synthetic.generate import (
    DEV_SEED,
    default_inputs,
    generate_cases,
    parse_options,
    write_set,
)
from award_agent.synthetic.load import HeldOutRefusedError, load_cases
from award_agent.synthetic.models import ErrorType, Frequency, Verdict
from award_agent.synthetic.roster import check_roster

ROOT = Path(__file__).resolve().parents[2]
DEV_DIR = ROOT / "data" / "synthetic" / "dev"
HELDOUT = ROOT / "evals" / "heldout"

# Design section 5 and section 12 (questions 2, 7, 12).
DEV_COUNT = 200
VERDICT_TARGETS = {Verdict.CORRECT: 35, Verdict.UNDERPAID: 55, Verdict.CANT_CHECK: 10}
TWO_ERROR_TARGET = 15  # % of underpaid cases
CALC_START, CALC_END = date(2026, 8, 3), date(2027, 6, 30)
TOLERANCE = 5  # percentage points (section 8, check 4)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pct(part: int, whole: int) -> float:
    return 100 * part / whole


def within(part: int, whole: int, target: float) -> bool:
    return abs(pct(part, whole) - target) <= TOLERANCE


@pytest.fixture(scope="session")
def manifest():
    return json.loads((DEV_DIR / "manifest.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def cases():
    return load_cases(DEV_DIR)


def tags(case, prefix):
    return [t.split(":", 1)[1] for t in case.meta.tags if t.startswith(prefix + ":")]


# --- Reproducibility (section 6) -------------------------------------------------


def test_regenerating_the_dev_set_gives_identical_hashes(tmp_path, manifest):
    fresh = write_set("dev", DEV_SEED, DEV_COUNT, tmp_path, default_inputs(ROOT), ROOT)
    assert fresh == manifest
    for name, digest in manifest["cases"].items():
        assert sha(tmp_path / "cases" / name) == digest
        assert sha(DEV_DIR / "cases" / name) == digest
    assert sha(tmp_path / "manifest.json") == sha(DEV_DIR / "manifest.json")


def test_same_seed_same_cases_different_seed_different_cases(calendar, rate_book):
    a = generate_cases("dev", 7, 12, rate_book, calendar)
    b = generate_cases("dev", 7, 12, rate_book, calendar)
    c = generate_cases("dev", 8, 12, rate_book, calendar)
    assert [x.model_dump_json() for x in a] == [x.model_dump_json() for x in b]
    assert [x.model_dump_json() for x in a] != [x.model_dump_json() for x in c]


def test_manifest_records_seed_inputs_and_every_case(manifest):
    assert manifest["set"] == "dev"
    assert manifest["seed"] == DEV_SEED
    assert manifest["count"] == DEV_COUNT
    on_disk = sorted(p.name for p in (DEV_DIR / "cases").glob("*.json"))
    assert sorted(manifest["cases"]) == on_disk
    for rel, digest in manifest["inputs"].items():
        assert sha(ROOT / rel) == digest
    assert set(manifest["inputs"]) == {
        "data/mapd_api/ma000119_penalty_rates_2026.csv",
        "data/mapd_api/ma000119_additions_2026.csv",
        "data/processed/victorian_public_holidays_2019_2028.ics",
    }


def test_case_ids_are_stable_and_sequential(cases):
    assert [c.case_id for c in cases] == [
        f"DEV-{n:04d}" for n in range(1, DEV_COUNT + 1)
    ]
    for c in cases:
        ids = [s.shift_id for s in c.roster.shifts]
        assert ids == [f"{c.case_id}-S{n:02d}" for n in range(1, len(ids) + 1)]


# --- The mix (section 5; section 8 check 4) ----------------------------------------


def test_verdict_mix(cases, manifest):
    counts = Counter(c.answer.expected_verdict for c in cases)
    assert len(cases) == DEV_COUNT
    for verdict, target in VERDICT_TARGETS.items():
        assert within(counts[verdict], DEV_COUNT, target), (verdict, counts)
    assert manifest["mix"]["verdict"] == {v.value: counts[v] for v in Verdict}


def test_two_error_share(cases):
    under = [c for c in cases if c.answer.expected_verdict is Verdict.UNDERPAID]
    two = [c for c in under if len(c.answer.planted_errors) == 2]
    assert within(len(two), len(under), TWO_ERROR_TARGET)
    assert all(len(c.answer.planted_errors) in (1, 2) for c in under)


def test_error_types_spread_evenly(cases):
    errors = Counter(e.error_type for c in cases for e in c.answer.planted_errors)
    total = sum(errors.values())
    for error_type in ErrorType:
        assert errors[error_type] >= 5, error_type
        assert within(errors[error_type], total, 100 / len(ErrorType)), errors


def test_employment_types_and_levels_balanced(cases):
    types = Counter(c.employee.employment_type for c in cases)
    levels = Counter(c.employee.level for c in cases)
    for t in EmploymentType:
        assert within(types[t], DEV_COUNT, 100 / 3), types
    for lv in Level:
        assert within(levels[lv], DEV_COUNT, 100 / len(Level)), levels


def test_about_half_weekly_half_fortnightly(cases):
    weekly = sum(c.pay_period.frequency is Frequency.WEEKLY for c in cases)
    assert within(weekly, DEV_COUNT, 50)


def test_public_holidays_and_midnight_crossings(cases, calendar):
    def has_ph(c):
        return any(
            seg.day_kind is DayKind.PUBLIC_HOLIDAY
            for s in c.roster.shifts
            for seg in split_shift(s.to_shift(c.employee, c.pay_period), calendar)
        )

    def crosses(c):
        return any(
            len(s.to_shift(c.employee, c.pay_period).work_dates) > 1
            for s in c.roster.shifts
        )

    assert pct(sum(map(has_ph, cases)), DEV_COUNT) >= 25
    assert pct(sum(map(crosses, cases)), DEV_COUNT) >= 15
    for c in cases:
        assert ("has_public_holiday" in c.meta.tags) == has_ph(c)
        assert ("has_midnight_crossing" in c.meta.tags) == crosses(c)


def test_cant_check_kinds_spread_evenly(cases):
    # Decision 45: the rate-change slot is a correct case now, so two kinds
    # of can't check are left, in equal shares; the July slot takes a third.
    kinds = Counter(k for c in cases for k in tags(c, "cant_check"))
    july = sum("rate_change:period_from_1_july" in c.meta.tags for c in cases)
    n = sum(kinds.values()) + july
    assert set(kinds) == {
        CantCheckCode.NO_RATES_FOR_DATE.value,
        CantCheckCode.HOLIDAY_ADDITION_UNRESOLVED.value,
    }
    for k in kinds:
        assert within(kinds[k], n, 100 / 3), kinds
    assert within(july, n, 100 / 3)


def test_the_july_slot_is_correct_at_the_new_rates(cases):
    july = [c for c in cases if "rate_change:period_from_1_july" in c.meta.tags]
    assert july
    for c in july:
        assert c.answer.expected_verdict is Verdict.CORRECT
        assert c.pay_period.start.month == 7 and c.pay_period.start.day in (6, 13, 20)


def test_calculable_cases_are_inside_the_date_range(cases):
    for c in cases:
        if c.answer.expected_verdict is Verdict.CANT_CHECK:
            continue
        if "rate_change:period_from_1_july" in c.meta.tags:
            continue  # July 2026, checkable since decision 45
        assert CALC_START <= c.pay_period.start and c.pay_period.end <= CALC_END
        for s in c.roster.shifts:
            assert CALC_START <= s.date <= CALC_END


# --- Section 11.1 ranges (stricter than the award limits) --------------------------

SHIFT_RANGE = {  # paid minutes a day
    EmploymentType.FULL_TIME: (360, 570),
    EmploymentType.PART_TIME: (180, 570),
    EmploymentType.CASUAL: (180, 570),
}
WEEK_RANGE = {
    EmploymentType.FULL_TIME: (2280, 2280),
    EmploymentType.PART_TIME: (480, 1800),
    EmploymentType.CASUAL: (360, 2100),
}
PH_MIN = {  # paid minutes on a public holiday
    EmploymentType.FULL_TIME: 360,
    EmploymentType.PART_TIME: 240,
    EmploymentType.CASUAL: 180,
}


def test_every_roster_is_within_the_section_11_1_ranges(cases, calendar):
    for c in cases:
        kind = c.employee.employment_type
        low, high = SHIFT_RANGE[kind]
        shifts = [s.to_shift(c.employee, c.pay_period) for s in c.roster.shifts]
        for s in shifts:
            assert low <= s.minutes <= high, (c.case_id, s.id)
            assert s.minutes % 15 == 0
            assert time(6, 0) <= s.start <= time(21, 0), (c.case_id, s.id)
            on_ph = sum(
                seg.minutes
                for seg in split_shift(s, calendar)
                if seg.day_kind is DayKind.PUBLIC_HOLIDAY
            )
            assert on_ph == 0 or on_ph >= PH_MIN[kind], (c.case_id, s.id)
        for first, last in c.pay_period.weeks:
            week = [s for s in shifts if first <= s.date <= last]
            w_low, w_high = WEEK_RANGE[kind]
            assert w_low <= sum(s.minutes for s in week) <= w_high, (c.case_id, first)
            assert len({s.date for s in week}) <= 5


def test_every_roster_passes_the_roster_check(cases, rate_book, calendar):
    for c in cases:
        assert (
            check_roster(c.employee, c.pay_period, c.roster, rate_book, calendar) == ()
        ), c.case_id


# --- Section 8 checks ---------------------------------------------------------------


def test_check_1_correct_cases_match_the_engine(cases, rate_book, calendar):
    for c in cases:
        for rs, answer in zip(c.roster.shifts, c.answer.shifts, strict=True):
            result = check_shift(
                rs.to_shift(c.employee, c.pay_period), rate_book, calendar
            )
            assert answer.status is result.status
            assert answer.expected_pay == result.total
            assert answer.reasons == tuple(r.code for r in result.reasons)
        if c.answer.expected_verdict is Verdict.CORRECT:
            assert c.payslip == c.answer.expected_payslip


def test_check_2_every_planted_error_changes_pay(cases):
    for c in cases:
        if c.answer.expected_verdict is not Verdict.UNDERPAID:
            continue
        errors = c.answer.planted_errors
        expected = {ln.kind: ln for ln in c.answer.expected_payslip.lines}
        paid = {ln.kind: ln for ln in c.payslip.lines}
        listed = [k for e in errors for k in e.payslip_lines]
        assert len(listed) == len(set(listed)), c.case_id  # different lines
        for kind in expected.keys() | paid.keys():
            if kind not in listed:
                assert expected.get(kind) == paid.get(kind), (c.case_id, kind)
        for e in errors:
            assert e.dollar_effect >= Decimal("0.05")
            # Rebuild with only this error: the expected payslip with this
            # error's lines taken from the paid payslip.
            lines = dict(expected)
            for kind in e.payslip_lines:
                lines.pop(kind, None)
                if kind in paid:
                    lines[kind] = paid[kind]
            only_this = sum(ln.amount for ln in lines.values())
            assert c.answer.expected_gross - only_this == e.dollar_effect, c.case_id
        assert c.answer.underpayment == sum(e.dollar_effect for e in errors)
        if len(errors) == 2:
            assert errors[0].error_type is not errors[1].error_type
            assert not set(errors[0].shift_ids) & set(errors[1].shift_ids)


def test_check_3_cant_check_cases_really_are(cases, rate_book, calendar):
    for c in cases:
        if c.answer.expected_verdict is not Verdict.CANT_CHECK:
            assert not tags(c, "cant_check")
            continue
        (intended,) = tags(c, "cant_check")
        codes = set()
        for rs in c.roster.shifts:
            result = check_shift(
                rs.to_shift(c.employee, c.pay_period), rate_book, calendar
            )
            if result.status is ResultStatus.CANT_CHECK:
                codes |= {r.code.value for r in result.reasons}
        assert intended in codes, c.case_id
        assert c.answer.planted_errors == ()
        assert c.answer.expected_gross is None


def abn_valid(digits: str) -> bool:
    weights = (10, 1, 3, 5, 7, 9, 11, 13, 15, 17, 19)
    nums = [int(x) for x in digits]
    nums[0] -= 1
    return sum(w * n for w, n in zip(weights, nums, strict=True)) % 89 == 0


def test_abn_checksum_helper_knows_a_valid_number():
    # The ATO's published example ABN.
    assert abn_valid("51824753556")
    assert not abn_valid("51824753557")


def test_check_5_no_personal_data():
    text = "\n".join(
        p.read_text(encoding="utf-8") for p in sorted(DEV_DIR.rglob("*.json"))
    )
    for digits in re.findall(r"(?<!\d)\d{11}(?!\d)", text):
        assert not abn_valid(digits), digits
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text), "email address"
    assert not re.search(r"(\+61|\b0[2-478])[\s-]?\d{4}[\s-]?\d{4}\b", text), "phone"
    assert not re.search(
        r"\b\d+\s+[A-Z][a-z]+\s+(Street|St|Road|Rd|Avenue|Ave|Lane|Drive|Parade)\b",
        text,
    ), "street address"
    names = set(re.findall(r'"name": "([^"]*)"', text))
    assert names and all(re.fullmatch(r"Synthetic Restaurant \d{2}", n) for n in names)


def test_check_7_within_the_engine_scope(cases):
    for c in cases:
        if c.employee.level is Level.INTRODUCTORY:
            assert ErrorType.WRONG_LEVEL not in {
                e.error_type for e in c.answer.planted_errors
            }


# --- The loader --------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        HELDOUT,
        HELDOUT / "cases",
        ROOT / "evals" / "x" / ".." / "heldout",
        "evals/heldout",
    ],
)
def test_loader_refuses_the_held_out_set_without_the_flag(path, monkeypatch):
    monkeypatch.chdir(ROOT)
    with pytest.raises(HeldOutRefusedError, match="--heldout"):
        load_cases(path)


def test_loader_checks_case_hashes(tmp_path):
    out = tmp_path / "dev"
    (out / "cases").mkdir(parents=True)
    (out / "manifest.json").write_bytes((DEV_DIR / "manifest.json").read_bytes())
    for p in (DEV_DIR / "cases").glob("*.json"):
        (out / "cases" / p.name).write_bytes(p.read_bytes())
    target = out / "cases" / "DEV-0001.json"
    target.write_text(
        target.read_text(encoding="utf-8").replace("Synthetic", "Synthetic ")
    )
    with pytest.raises(ValueError, match="hash"):
        load_cases(out)


# --- The command -----------------------------------------------------------------

SCRIPT = ROOT / "scripts" / "generate_synthetic.py"


def run(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )


def test_command_writes_one_file_per_case_and_a_manifest(tmp_path):
    result = run("--set", "dev", "--count", "6", "--out", str(tmp_path))
    assert result.returncode == 0, result.stderr
    files = sorted(p.name for p in (tmp_path / "cases").glob("*.json"))
    assert files == [f"DEV-{n:04d}.json" for n in range(1, 7)]
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["count"] == 6
    assert manifest["seed"] == DEV_SEED


def test_held_out_seed_only_from_the_command_line(tmp_path):
    result = run("--set", "heldout", "--out", str(tmp_path))
    assert result.returncode != 0
    assert "--seed" in result.stderr
    assert not list(tmp_path.iterdir())


def test_dev_set_cannot_be_written_into_the_held_out_folder(tmp_path):
    with pytest.raises(SystemExit):
        parse_options(["--set", "dev", "--out", str(HELDOUT)])


def test_option_defaults():
    dev = parse_options(["--set", "dev"])
    assert (dev.seed, dev.count, dev.out) == (
        DEV_SEED,
        200,
        ROOT / "data" / "synthetic" / "dev",
    )
    held = parse_options(["--set", "heldout", "--seed", "123"])
    assert (held.seed, held.count, held.out) == (123, 50, HELDOUT)
