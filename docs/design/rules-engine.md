# Rules engine design (version 1)

**Status:** Approved 2026-12-17; open questions decided (decisions 16–22). No engine code yet.
**Scope:** Restaurant Industry Award 2020 [MA000119]. One shift at a time. Adult full-time, part-time and casual employees, Introductory Level to Level 6, in Victoria.

The engine is deterministic Python. The LLM never calculates pay (decision 3). It passes a shift to the engine and explains the result the engine returns.

## 1. What version 1 does and does not cover

| In scope | Out of scope (returns "can't check" or a validation error) |
|---|---|
| Ordinary hours, Saturday, Sunday, public holiday rates | Juniors, apprentices (MAPD clauses B.2.x, B.3.x, B.4.x) |
| Late-night and early-morning additions (cl. 24.2) | Overtime (MAPD clauses B.1.2, B.1.4): needs rosters and weekly hours |
| Shifts that cross midnight | Allowances other than cl. 24.2 (split shift, meal, clothing): decision 10 |
| Victorian public holidays from the .ics file | Unpaid breaks: every minute between start and finish is treated as worked |
| Shifts dated 2026-07-01 onwards (decision 9) | Rates before 2026-07-01, and after the data's coverage end (section 3.3) |

## 2. Source data

All rates come from MAPD (CLAUDE.md). The engine reads three things.

### 2.1 Penalty export (`map-penalty-export-2026.xlsx`)
The 887 MA000119 rows. The engine uses only detail rows (`isHeading = 0`) from clauses:
- `B.1.1`: full-time and part-time adults, ordinary and penalty rates
- `B.1.3`: casual adults, ordinary and penalty rates

| Column | Use |
|---|---|
| `awardCode` | Filter to `MA000119` |
| `clauses` | `B.1.1` (FT/PT) or `B.1.3` (casual) |
| `classification` | `Introductory Level`, `Level 1` … `Level 6` |
| `penaltyDescription` | Which day the rate is for (table below) |
| `rate` | Percent of the base rate (kept for explanations only) |
| `penaltyCalculatedValue` | **The hourly rate in dollars. This is the number the engine uses.** Blank means "does not apply" |
| `penaltyText` | `–` on rows that do not apply (the same rows where `penaltyCalculatedValue` is blank) |
| `operativeFrom`, `operativeTo` | Period the rate applies to (`operativeTo` blank = no end date in the data) |
| `penaltyFixedID`, `versionNumber` | Stored with each rate so a result can say exactly which row it used |

Penalty descriptions used in version 1:

| Day kind | FT/PT (`B.1.1`) | Casual (`B.1.3`) |
|---|---|---|
| Weekday | `Ordinary hours` (100%) | `Ordinary hours` (125%) |
| Saturday | `Saturday` (125%) | `Saturday` (150%) |
| Sunday | `Sunday` (150%) | `Sunday - Introductory to Level 2` (150%) for Introductory–Level 2; `Sunday - Level 3 to 6` (175%) for Level 3–6 |
| Public holiday | `Public holiday` (225%) | `Public holiday` (250%) |

`Public holiday - time added to annual leave by agreement` (125%, FT/PT) is ignored in version 1. The engine assumes no such agreement.

**Why the engine uses `penaltyCalculatedValue`, not `rate` × base:** the published dollar figure is what the pay guide prints, already rounded to the cent. Multiplying gives a different answer. For example, casual Level 3 public holiday is 250% × $27.97 = $69.925, but the published rate is $69.93 (fixture S16). Using the published rate means the engine does no rate maths: it only multiplies hours by published rates and adds published amounts.

### 2.2 Wage-allowance export (`map-wage-allowance-export-2026.xlsx`)
The late-night and early-morning additions are here, not in the penalty export:

| `allowance` | `allowanceAmount` | `rate` | `paymentFrequency` | `clauses` |
|---|---|---|---|---|
| `Penalty—Monday to Friday—10.00 pm to midnight` | 2.95 | 10% of Level 4 weekly | per hour or part thereof | 24.2 |
| `Penalty—Monday to Friday—midnight to 6.00 am` | 4.42 | 15% of Level 4 weekly | per hour or part thereof | 24.2 |

Both are operative from 2026-07-01. They are not marked all-purpose (`isAllPurpose = 0`), so they are flat amounts added on top and do not change the hourly rate.

### 2.3 Classification export (`map-classification-export-2026.xlsx`)
Not needed to calculate pay, because the penalty export already has the hourly rate for every day kind. Used only to check that data is consistent: `calculatedRate` for clause 18.1 (adult hourly rate, weekly ÷ 38) must equal the `Ordinary hours` rate for FT/PT in the penalty export.

### 2.4 Victorian public holidays (`Victorian-public-holiday-dates.ics`)
144 all-day events, 2019–2028. See section 5.

## 3. Loading and looking up rates

### 3.1 Build step: raw → processed
`data/raw/` is git-ignored, so CI cannot read the xlsx files. A script (`scripts/build_rates.py`) extracts only what the engine needs into small committed CSVs:

- `data/processed/ma000119_rates.csv`: employment group, level, day kind, hourly rate, percent, clause, penalty description, penalty ID, version, operative from, operative to
- `data/processed/ma000119_additions.csv`: addition kind, amount, window, days, clause, operative from, operative to

The engine loads only these CSVs. A test checks the processed files against `data/raw/` when the raw files are present, and is skipped when they are not (for example in CI). This is the same pattern as `scripts/clean_fixtures.py`.

### 3.2 Lookup by shift date
Rates are stored as a list of periods, not one value per key, so that later downloads (for example 2025 or 2027 exports) can be added without code changes.

`RateBook.hourly_rate(employment_type, level, day_kind, on=date)` returns the single rate whose period contains `on`:
- `operative_from <= on`, and
- `on <= operative_to`, or `operative_to` is blank and `on <= coverage_end` (3.3).

The lookup uses the date of each segment (section 4), not the date the shift started. Exactly one match is a rate. No match means "can't check: no rates loaded for this date". More than one match is a data error: the loader refuses to load, so this is caught by a test, not at run time.

When loading, the engine also checks that every (employment group, level, day kind) has exactly one rate in each period. A missing or duplicate rate fails the load.

### 3.3 Coverage end (decision 16)
The 2026 export has no `operativeTo` for MA000119, but the rates will change after the next annual wage review, normally from 1 July 2027. Without an end date, the engine would quietly use 2026 rates for a shift in August 2027.

Each loaded export has an explicit `coverage_end`. For the 2026 export that is **2027-06-30**. Segments after it return "can't check: no rates loaded for this date". The date is extended when the next export is downloaded and recorded in `data/SOURCES.md`.

## 4. Splitting a shift into segments

Input times are local wall-clock times on the shift's start date. If `finish <= start`, the shift ends the next day. A shift may carry one unpaid meal break (decision 28): it is cut out, so no segment covers it, and its minutes are not paid.

Every hour is paid at the rate for the day and time it is worked; hours after midnight take the next day's rate (decision 11). The engine cuts the shift at every boundary where either the rate or an addition can change:

- **midnight:** the day kind can change (weekday/Saturday/Sunday/public holiday)
- **06:00:** the end of the early-morning window
- **22:00:** the start of the late-night window

Each segment has a start and end `datetime`, a calendar date, a day kind, an addition window (`late_night`, `early_morning` or none), and a length in whole minutes.

Example, S13 (Sunday 21:00 → Monday 01:00, part-time Level 4):

| Segment | Date | Day kind | Window | Minutes | Rate |
|---|---|---|---|---|---|
| 21:00–22:00 | Sun 9 Aug | Sunday | – | 60 | 44.18 |
| 22:00–00:00 | Sun 9 Aug | Sunday | (late night, but not paid: weekend) | 120 | 44.18 |
| 00:00–01:00 | Mon 10 Aug | Weekday | early morning | 60 | 29.45 |

Pay lines are then grouped by rate for the result: 3 h × 44.18 and 1 h × 29.45, matching the fixture.

**Money from minutes:** a line's amount is `rate × minutes / 60`, computed in `Decimal` without rounding. It is not `rate × rounded hours`, because 20 minutes is not exactly 0.33 hours. Only the shift total is rounded (section 7).

### Day kind
For each segment's date, in this order:
1. Public holiday (from the holiday calendar) → `public_holiday`
2. Saturday → `saturday`
3. Sunday → `sunday`
4. Otherwise → `weekday`

Public holiday comes first because only the higher penalty applies (award cl. 24.3, decision 14). A public holiday on a Saturday is paid at the public holiday rate, not the Saturday rate (S18).

## 5. Public holidays

`load_public_holidays(ics_path)` reads each `VEVENT`'s `DTSTART` (all-day date) and `SUMMARY` into a `HolidayCalendar`.

`HolidayCalendar.status(date)` returns one of:
- `holiday`
- `not_holiday`
- `unconfirmed`: the date might be a holiday but the data cannot say (see below)
- `no_data`: the date is outside the years the file covers (before 2019 or after 2028)

### 5.1 Substitute days vs additional days
**Correction to the data-quality note in `SOURCES.md`.** Not every weekend entry in the file is a holiday. The DESCRIPTION fields show two different cases:

- **Additional holiday** (both days are holidays): Christmas Day, Boxing Day and New Year's Day. For example, 2026-12-28: "As Boxing Day falls on a Saturday, an additional public holiday is given on the following Monday." This matches decision 14 (S18, S19).
- **Substitute holiday** (only the Monday is a holiday): Australia Day. For example, 2019-01-28: "26 Jan is a Saturday, hence Monday is the public holiday". 2025-01-27: "the public holiday is on the following Monday". The file still has entries for 2019-01-26 (Sat), 2020-01-26 (Sun) and 2025-01-26 (Sun).

Decision 17: the calendar treats every entry as a holiday, except a short, explicit list of replaced dates in code (`REPLACED_DATES`: 2019-01-26, 2020-01-26, 2025-01-26), each with a comment citing its DESCRIPTION. A data-quality test checks that each DESCRIPTION saying "hence Monday is the public holiday" or "the public holiday is on the following Monday" has its weekend date on that list. The engine does not parse the free text at run time.

None of these dates are in version 1's date range (2026-07-01 to 2027-06-30; Australia Day 2027 is a Tuesday), so this does not block version 1. It does matter as soon as older rates are loaded (decision 9 follow-up), and it partly answers decision 8.

### 5.2 Unconfirmed AFL Grand Final Friday (decision 7)
If a year's "Friday before the AFL Grand Final" entry is not on a Friday (2027, 2028), that year's date is unconfirmed. Then every Friday in September and October of that year has status `unconfirmed`. October is included because the 2020 entry (23 October) shows the date can move (fixture-worthy edge case, `SOURCES.md`). A shift with any segment on an `unconfirmed` date is "can't check".

Data-quality test (decision 7 follow-up): every "Friday before the AFL Grand Final" entry falls on a Friday, except the known exceptions 2027-09-25 and 2028-09-30. If the file is re-downloaded and those are fixed, the test fails and the exceptions list must be updated.

### 5.3 Location
Melbourne Cup Day is a holiday "across all of Victoria unless alternate local holiday has been arranged by a non-metro council" (DESCRIPTION). Version 1 assumes a workplace in metropolitan Melbourne, and every result states this assumption.

## 6. Late-night and early-morning additions

From cl. 24.2 and the wage-allowance export (decision 12):
- **Late night:** $2.95 per hour or part of an hour worked between 22:00 and midnight, Monday to Friday.
- **Early morning:** $4.42 per hour or part of an hour worked between midnight and 06:00, Monday to Friday.

The day that counts is the day the minutes are worked, not the shift's start date (decision 11). So in S11, Thursday 22:00–24:00 earns late-night additions and Friday 00:00–02:00 earns early-morning additions. In S13, Sunday 22:00–24:00 earns nothing, and Monday 00:00–01:00 earns one early-morning addition.

**Counting:** for each calendar date and each window, take the total minutes worked in that window and round up to whole hours: `count = ceil(minutes / 60)`. Then `amount = count × published amount`.

| Fixture | Late night | Early morning | Total |
|---|---|---|---|
| S09 Fri 18:00–23:00 | 60 min → 1 × 2.95 | – | 2.95 |
| S10 Wed 20:00–23:30 | 90 min → 2 × 2.95 | – | 5.90 |
| S11 Thu 22:00–Fri 02:00 | 120 min → 2 × 2.95 | 120 min → 2 × 4.42 | 14.74 |
| S12 Sat 20:00–Sun 01:00 | weekend | weekend | 0 |
| S13 Sun 21:00–Mon 01:00 | weekend | 60 min → 1 × 4.42 | 4.42 |

**Decision 18:** "part of an hour" counts time actually worked, not clock hours touched. A shift from 22:30 to 23:30 is one hour, so it earns 1 late-night addition, not 2 (fixture S22). S22 as a whole is now "can't check" (under the casual minimum, decision 25), but its addition count is still tested directly on `count_additions`.

**Decision 19:** it is not yet known whether the additions apply on a Monday–Friday public holiday, or whether cl. 24.3 ("only the higher penalty") means the public holiday rate replaces them. Until this is checked against cl. 24.3 with the Fair Work calculator, a public holiday segment that falls in either window is "can't check".

## 7. Totals and rounding

```
total = Σ(rate × minutes / 60 for each segment) + Σ(addition count × amount)
total = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
```

Everything is `Decimal`, and nothing is rounded before the end (decision 13; S10: 121.575 → 121.58). Pay lines in the result show unrounded amounts and are labelled as such, so a reader can see the rounding happen once.

## 8. "Can't check" detection

`check_shift` collects every reason before calculating anything. If there is at least one reason, it returns `cant_check` with all of them and no pay amounts. It never returns a partial or guessed total.

| Reason code | When | Decision |
|---|---|---|
| `no_rates_for_date` | A segment is before the earliest operative date (2026-07-01) or after `coverage_end` (2027-06-30) | 9, 16 |
| `rate_change_pay_period` | A segment falls in the window where new rates start "from the first full pay period on or after 1 July" | 15, 20 |
| `holiday_unconfirmed` | A segment is on an `unconfirmed` date | 7 |
| `no_holiday_data` | A segment is on a date outside the .ics coverage | – |
| `holiday_addition_unresolved` | A public holiday segment overlaps 22:00–06:00 on Mon–Fri | 19 |
| `no_rate_for_employee_day` | Rates are loaded for the date, but not for this employment type, level and day kind | 24 |
| `minimum_payment_unresolved` | A casual shift under 2 hours (cl. 11.3), or time worked on a public holiday under the cl. 24.4 minimum (4 hours full-time or part-time, 2 hours casual). One reason even if both clauses apply | 25 |

S20 (2026-06-28) returns `no_rates_for_date`. S22 (casual, 1 hour) returns `minimum_payment_unresolved`.

The award requires these minimums to be paid, but leaves the rate, additions and timing of the unworked top-up open (decision 25), so the engine reports them rather than guessing. Rostering rules (minimum daily hours, maximum daily hours, breaks: cl. 10.7(b), 15.1, 16.2) are not "can't check" reasons: version 1 checks pay for the times worked, and says so in its assumptions (decision 26).

**Decision 15 options** (decided: option 2, decision 20):
1. Treat 1 July as the start date. Simplest, but wrong for many employees in early July.
2. Any shift from 1 to 31 July returns `rate_change_pay_period`, unless the caller passes the start date of the first full pay period on or after 1 July. With that date, shifts on or after it are calculated, and shifts before it are `no_rates_for_date` (no 2025 rates are loaded).
3. Same as 2, but only for the first 14 days of July. This assumes fortnightly or weekly pay, which the engine cannot know.

Chosen: option 2 (decision 20). It never guesses, and it costs one optional input.

Juniors, apprentices and classifications other than Introductory–Level 6 cannot be entered: `EmploymentType` and `Level` only accept adult values, so such input is rejected by validation. The planned `unsupported_employee` reason is therefore not needed in version 1.

Inputs that are simply invalid (finish equal to start, a first full pay period start outside the shift's July, a level that does not exist, a malformed date) are rejected by Pydantic validation before `check_shift` runs. They are not "can't check" results.

## 9. Models and functions

All in `src/award_agent/rules/`. Money is always `Decimal`. Pydantic models are frozen (immutable).

Sections 9.1 and 9.2 match the code as of decision 28 (2026-12-19).

### 9.1 Models (`models.py`)

```text
class EmploymentType(StrEnum): FULL_TIME, PART_TIME, CASUAL
class Level(StrEnum): INTRODUCTORY, LEVEL_1, ..., LEVEL_6
class DayKind(StrEnum): WEEKDAY, SATURDAY, SUNDAY, PUBLIC_HOLIDAY
class AdditionKind(StrEnum): LATE_NIGHT, EARLY_MORNING
class ResultStatus(StrEnum): CALCULATE, CANT_CHECK

class Shift(BaseModel):
    id: str | None
    date: date                    # date the shift starts
    start: time
    finish: time                  # finish <= start means it ends the next day
    employment_type: EmploymentType
    level: Level
    first_full_pay_period_start: date | None = None   # decision 20
    meal_break_start: time | None = None              # decision 28
    meal_break_end: time | None = None
    # Rejected: finish == start (0 or 24 hours), times with seconds, a
    # first_full_pay_period_start outside the July the shift is worked in
    # (decisions 20, 24), and a meal break with only one end or not strictly
    # inside the shift (decision 28).
    # Properties: start_datetime, end_datetime, meal_break_start_datetime,
    # meal_break_end_datetime, meal_break_minutes, work_dates, minutes
    # (minutes worked: start to finish less the meal break).

class Rate(BaseModel):
    employment_group: Literal["ft_pt", "casual"]
    level: Level
    day_kind: DayKind
    hourly: Decimal
    percent: Decimal
    clause: str                   # e.g. "B.1.3"
    penalty_description: str
    penalty_fixed_id: str         # MAPD source row
    version_number: str
    operative_from: date
    operative_to: date | None

class Addition(BaseModel):        # a cl. 24.2 addition, as loaded from MAPD
    kind: AdditionKind
    amount: Decimal
    percent: Decimal
    clause: str                   # "24.2"
    window_start: time
    window_end: time | None       # None means midnight at the end of the day
    allowance_description: str
    wage_allowance_fixed_id: str  # MAPD source row
    version_number: str
    operative_from: date
    operative_to: date | None

class Segment(BaseModel):
    start: datetime
    end: datetime
    date: date                    # the date this piece is worked on (decision 11)
    day_kind: DayKind | None      # None: the calendar can't say (unconfirmed or no data)
    window: AdditionKind | None
    minutes: int

class PayLine(BaseModel):         # consecutive segments at the same MAPD rate
    day_kind: DayKind
    minutes: int
    hours: Decimal                # minutes / 60, for display
    rate: Decimal
    amount: Decimal               # unrounded
    rate_source: Rate

class AdditionLine(BaseModel):
    kind: AdditionKind
    date: date
    minutes: int
    count: int                    # ceil(minutes / 60)
    amount_each: Decimal
    amount: Decimal

class CantCheckCode(StrEnum):
    NO_RATES_FOR_DATE             # decisions 9, 16, 20
    RATE_CHANGE_PAY_PERIOD        # decision 20
    HOLIDAY_UNCONFIRMED           # decision 7
    NO_HOLIDAY_DATA
    HOLIDAY_ADDITION_UNRESOLVED   # decision 19
    NO_RATE_FOR_EMPLOYEE_DAY      # decision 24
    MINIMUM_PAYMENT_UNRESOLVED    # decision 25

class CantCheckReason(BaseModel):
    code: CantCheckCode
    message: str                  # plain English, for the agent to relay

class PayResult(BaseModel):       # CANT_CHECK: reasons, no pay. CALCULATE: lines and total, no reasons.
    shift: Shift
    status: ResultStatus
    lines: tuple[PayLine, ...] = ()
    additions: tuple[AdditionLine, ...] = ()
    total_unrounded: Decimal | None = None
    total: Decimal | None = None  # None when status is CANT_CHECK
    reasons: tuple[CantCheckReason, ...] = ()
    assumptions: tuple[str, ...] = ()  # e.g. "Workplace in metropolitan Melbourne", "only the meal break is unpaid" (decision 28), "rostering not checked" (decision 26)
```

### 9.2 Functions

| Function | Module | Input | Output |
|---|---|---|---|
| `load_rate_book(rates_csv, additions_csv, coverage_end)` | `rates.py` | Paths to processed CSVs; coverage end date | `RateBook`; raises on missing or duplicate rates |
| `RateBook.hourly_rate(employment_type, level, day_kind, on)` | `rates.py` | Employee, day kind, date | `Rate`, or `None` if no rate covers the date |
| `RateBook.addition(kind, on)` | `rates.py` | Addition kind, date | `Decimal` amount, or `None` |
| `RateBook.covers(on)` / `RateBook.coverage_start` | `rates.py` | Date | Whether any rates are loaded for the date / the earliest date they apply from |
| `load_public_holidays(ics_path)` | `holidays.py` | Path to .ics | `HolidayCalendar` |
| `HolidayCalendar.status(on)` | `holidays.py` | Date | `holiday` / `not_holiday` / `unconfirmed` / `no_data` |
| `HolidayCalendar.day_kind(on)` | `holidays.py` | Date | `DayKind`, or `None` if the status is `unconfirmed` or `no_data` |
| `split_shift(shift, calendar)` | `segments.py` | `Shift`, calendar | `list[Segment]`, cut at midnight, 06:00, 22:00 and the meal break's ends; the break itself is left out (decision 28); each segment has its own date and day kind |
| `pay_for_minutes(rate, minutes)` | `segments.py` | Hourly rate, minutes | Unrounded `Decimal` (`rate × minutes / 60`) |
| `count_additions(segments, rate_book)` | `additions.py` | Segments, rate book | `list[AdditionLine]`, one per date and window. Only weekday segments earn additions, so public-holiday segments are skipped. **Raises `ValueError` rather than guessing** if a segment's `day_kind` is `None` or no addition amount is loaded for the date |
| `holiday_addition_reasons(segments)` | `additions.py` | Segments | `list[CantCheckReason]`: one `HOLIDAY_ADDITION_UNRESOLVED` reason if any minutes fall in a window on a Monday–Friday public holiday (decision 19), else empty |
| `minimum_payment_reason(shift, segments)` | `engine.py` | Shift, segments | One `MINIMUM_PAYMENT_UNRESOLVED` reason if a casual shift is under 2 hours (cl. 11.3) or time on a public holiday is under the cl. 24.4 minimum, naming every clause that applies; else `None` (decision 25) |
| `find_cant_check_reasons(shift, segments, rate_book, calendar)` | `engine.py` | As named | `list[CantCheckReason]` (empty = OK to calculate). One reason per code, listing the dates. Calls `holiday_addition_reasons()` and `minimum_payment_reason()` |
| `round_total(amount)` | `engine.py` | Unrounded total | Rounded to the cent, half up (decision 13) |
| `check_shift(shift, rate_book, calendar)` | `engine.py` | `Shift` plus loaded data | `PayResult`. **This is the only function the agent calls.** |

`check_shift` steps:
1. `split_shift`
2. `find_cant_check_reasons`. If there are any, return `CANT_CHECK`. This must come before step 4: `count_additions` raises on a segment whose day kind is unknown, and does not report decision 19 itself.
3. Look up a `Rate` for each segment, and group consecutive segments at the same rate into `PayLine`s (S11, Thursday into Friday, is one line; S12, Saturday into Sunday, is two).
4. `count_additions`
5. Sum, round once, and return `CALCULATE`.

Data is loaded once, when the app starts, and passed in. The engine functions do no file I/O, so tests can build small rate books and calendars in memory.

## 10. Tests (written before the code)

1. **Fixture test:** run all 20 rows of `tests/fixtures/hand_worked_shifts.csv` through `check_shift`. Check the status, each pay line (hours and rate) against `hours_n` / `rate_n`, additions against `flat_additions`, and the total against `expected_pay`.
2. **Rate data:** every (group, level, day kind) has exactly one rate for 2026-07-01. The processed CSV matches the raw xlsx (skipped without raw data). The FT/PT ordinary rate equals the classification export's `calculatedRate`.
3. **Splitting:** boundaries at midnight, 06:00 and 22:00. A shift ending exactly at midnight. A shift starting at midnight. A shift of exactly 24 hours is rejected.
4. **Additions:** 22:30–23:30 (decision 18, S22), a weekday shift fully inside 00:00–06:00, and weekend shifts that earn nothing.
5. **Holidays:** AFL Friday is always a Friday, except 2027 and 2028 (decision 7). 2020-10-23 is a holiday. 2026-12-26 and 2026-12-28 are holidays (decision 14). Australia Day replaced dates are not holidays (5.1).
6. **Can't check:** one test per reason code.

Already confirmed by hand (2026-12-17): every rate in the fixture (21 rates across S01–S19) matches `penaltyCalculatedValue` in MAPD exactly, and the additions in S09–S13 match the counting rule in section 6.

## 11. Decisions on the open questions

All decided on 2026-12-17. See `docs/decisions.md`.

| # | Question | Decision | Entry |
|---|---|---|---|
| A | Coverage end for the 2026 data | 2026 rates apply up to 2027-06-30; later shifts are "can't check" (3.3) | 16 |
| B | Australia Day on a weekend: the .ics lists the replaced weekend date | Not a holiday: explicit exclusion list plus a test (5.1). `SOURCES.md` note corrected. | 17 |
| C | "Part of an hour": elapsed time or clock hours? | Time actually worked in each window, rounded up to whole hours (6). Fixture S22. | 18 |
| D | Additions on a Mon–Fri public holiday | "Can't check" until verified against cl. 24.3 with the Fair Work calculator (6) | 19 |
| E | Decision 15, early July | Option 2: July shifts are "can't check" unless the first-full-pay-period start date is given (8) | 20 |
| F | Fixture gap: no casual Sunday at Level 3–6 (175%) | Added fixture S21 (casual Level 3, Sunday, $48.95) | 21 |
| G | Location (Melbourne Cup) | Assume metropolitan Melbourne; some regional councils substitute a local holiday (5.3) | 22 |
