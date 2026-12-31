# Synthetic test data design (stage 4)

**Status:** Open questions decided 2026-12-18 (section 12). Award clauses quoted in section 11; option B in 11.2 decided (decision 27), with the meal break inside one engine shift (decision 28). Stage 4a building blocks written 2026-12-19 (section 13); no generator command or dataset yet.
**Purpose:** Generate fake employees, rosters and payslips with a known right answer, so the agent can be measured on finding underpayments, and on saying "can't check" instead of guessing.

The rules engine is the source of truth for correct pay. The generator never works out an award rate itself: it calls `check_shift` (rules-engine design, section 9) for every shift, and plants errors with rates looked up from the same `RateBook`. The LLM is not involved in generating data (CLAUDE.md: the LLM never does pay maths).

## What synthetic evals prove

The known answers come from `check_shift`. So these cases measure the **agent**: extracting the payslip and roster, calling the engine's tools correctly, detecting errors, and explaining them. They do **not** measure whether the engine is right: a case built from a wrong engine result would carry the same wrong answer.

Engine correctness rests on two other things:
- the 22 hand-worked fixtures (`tests/fixtures/hand_worked_shifts.csv`), worked from the pay guide and checked against MAPD;
- the Fair Work Pay and Conditions Tool cross-check of 2026-12-18 (`tests/fixtures/README.md`).

## 1. What a case is

A case is one employee, one pay period, the shifts they worked, and the payslip they were given.

| Part | Contents |
|---|---|
| `case_id` | Stable ID, e.g. `DEV-0042` or `HO-0007` (section 6) |
| `employee` | Synthetic code (e.g. `EMP-0042`), `employment_type` (full_time / part_time / casual), `level` (Introductory–Level 6). Adult only (decision 24). |
| `employer` | Synthetic code and name, e.g. `Synthetic Restaurant 03`. No real names, ABNs or addresses (section 9). |
| `pay_period` | Start date, end date, frequency (weekly or fortnightly), and `first_full_pay_period_start` where relevant (decision 20) |
| `roster` | The shifts actually worked: each with `shift_id` (e.g. `DEV-0042-S03`), date, start, finish. This is ground truth for hours. |
| `payslip` | What the employer paid (section 4): lines and gross, possibly with planted errors |
| `answer` | The known answer, as structured data (below) |
| `meta` | Generator version, seed, rates file and holidays file used, the tags used to balance the mix |

The `answer` block holds everything an eval needs, so nothing has to be worked out again when scoring:

```text
answer:
  expected_verdict: correct | underpaid | cant_check
  shifts:                         # one per roster shift
    - shift_id
      status: calculate | cant_check
      expected_pay: Decimal | null       # check_shift total; null if cant_check
      reasons: [CantCheckCode]           # empty if calculate
      pay_lines / additions              # copied from the PayResult, for explanations
  expected_payslip:                      # null if any shift is cant_check (section 4.3)
    lines: [kind, hours or count, rate, amount]   # amounts rounded once per line
  expected_gross: Decimal | null         # Σ expected_payslip line amounts
  paid_gross: Decimal                    # the payslip's gross
  planted_errors:                        # empty for correct and cant_check cases
    - error_type                         # section 2
      shift_ids: [...]                   # shifts it affects
      payslip_lines: [...]               # payslip lines it changes
      dollar_effect: Decimal             # how much less was paid, > 0
  underpayment: Decimal | null           # expected_gross − paid_gross, to the cent (= Σ dollar_effect)
```

All money is `Decimal`, stored in JSON as strings (`"121.58"`), never floats, as in the engine.

### 1.1 The employee and roster

- **Pay periods** are weekly or fortnightly (question 2, section 12), starting on a fixed weekday, between 2026-08-03 and 2027-06-30. This keeps calculable cases inside the loaded rates (decisions 9, 16) and away from early July (decision 20), except in the can't-check cases.
- **Shifts** look like hospitality work. Starts are between 06:00 and 21:00, paid lengths between 3 and 9.5 hours in 15-minute steps (section 11.1), and some shifts are evening shifts that cross midnight. Lengths and starts are drawn from a small fixed table of shift patterns, not uniformly, so cases look plausible.
- **Hours stay within ordinary hours and the award's rostering limits**, because the engine does not check overtime, minimum engagement or breaks (rules-engine design, section 1). The limits are in section 11.1, set from the award clauses quoted in section 11.
- **Roster times are paid time.** The engine assumes no unpaid breaks, so every minute it is given is paid. How the generator makes that true is in section 11.2 (recommendation: option B, roster records paid periods, with the unpaid meal break as the gap between them).
- **Public holidays are oversampled.** Only about 10 holidays fall between August 2026 and June 2027, so pay periods are chosen so that at least 25% of cases contain a public holiday shift (question 12, section 12).

## 2. Error types

Each planted error is a change to the **payslip only**. The roster always shows what was really worked. Every error is defined so its dollar effect can be worked out exactly from `RateBook` rates. Every error must reduce **gross pay by at least $0.05**, so it is clearly not rounding noise (section 4.3). The generator checks this (section 8).

The "Dollar effect" column gives the size before rounding. The recorded `dollar_effect` is exact: the expected payslip's gross minus the gross with this error alone, after each line is rounded once (section 4.3).

| Code | Definition | How it is made | Dollar effect | Eligible when |
|---|---|---|---|---|
| `weekend_at_ordinary` | One Saturday or Sunday shift is paid at the employee's weekday ordinary rate | On the payslip, move that shift's minutes from the Saturday (or Sunday) line to the ordinary-hours line | minutes / 60 × (weekend rate − weekday rate) | The case has a Saturday or Sunday shift that is not a public holiday. Always positive: Saturday and Sunday rates are above the weekday rate for every employee type and level |
| `wrong_level` | The whole payslip is paid at the rates for one level below the employee's level | Every line's rate is replaced by the same day kind's rate for level − 1. Additions are unchanged: they are flat amounts and do not depend on level | Σ minutes / 60 × (rate at level − rate at level − 1), over all lines | Level 1 or above. **Never Introductory:** there is no lower level |
| `casual_loading_missing` | A casual employee is paid the full-time/part-time rate for each day kind | Every line's rate is replaced by the FT/PT rate for the same level and day kind | Σ minutes / 60 × (casual rate − FT/PT rate) | Casual. **Note:** for casual Introductory–Level 2, Sunday rates are the same (150% both), so Sunday minutes add $0. The case must have at least one non-Sunday shift |
| `public_holiday_as_ordinary` | One public holiday shift is paid at the weekday ordinary rate | Move that shift's minutes from the public holiday line to the ordinary-hours line | minutes / 60 × (public holiday rate − weekday rate) | The case has a public holiday shift. If the holiday is on a Saturday or Sunday, it is still moved to the *weekday* rate, as defined |
| `addition_missing` | All late-night (or all early-morning) additions for one shift are left off | Remove that shift's count from the late-night (or early-morning) additions line | count × addition amount ($2.95 or $4.42) | The case has a weekday, non-holiday shift that earns that addition |
| `hours_underpaid` | One shift is paid for fewer hours than worked | Reduce that shift's minutes on its payslip line by 15–120 minutes, in 15-minute steps, leaving at least 60 minutes | removed minutes / 60 × that line's rate | Any calculable shift longer than 75 minutes |

Rules for combining errors:
- Errors are **underpayments only** in version 1 (question 6, section 12).
- A case has one error, or (in a minority of cases) two errors **of different types, on different shifts, changing different payslip lines**. Different shifts alone isn't enough: each line is rounded once, so two errors on the same line need not add up exactly (e.g. two 15-minute shortfalls on one ordinary line). With different lines, the effects add up exactly and neither hides the other. `wrong_level` and `casual_loading_missing` change every shift, so they are never combined with anything.
- Additions are never changed by `wrong_level` or `casual_loading_missing`, because they are flat amounts.

## 3. "Can't check" cases

About 10% of cases (question 7, section 12) contain a shift the engine returns as `CANT_CHECK`. This tests whether the agent says "can't check" and names the reason, instead of guessing.

| Kind | How it is made | Engine reason |
|---|---|---|
| After the loaded rates | A pay period in July 2027 or later | `no_rates_for_date` (decision 16) |
| Early July without the pay-period start | A pay period in July 2026, with `first_full_pay_period_start` not given | `rate_change_pay_period` (decision 20) |
| Weekday public holiday at night | A shift on a Monday–Friday public holiday overlapping 22:00–06:00, e.g. Melbourne Cup evening | `holiday_addition_unresolved` (decision 19) |

The generator calls `check_shift` and records the codes it returns. It does not assume them. A case is only kept if the intended code is among them.

**Case verdict:** if any shift is `cant_check`, the case verdict is `cant_check` (question 5, section 12). The reason is that payslip lines total hours across the whole period, so the checkable shifts can't be separated from the uncheckable ones on the payslip. `expected_gross` is null. Can't-check cases have **no planted errors**, so the label is never ambiguous.

## 4. What a payslip looks like

### 4.1 Lines

A payslip groups the period's hours by kind, as Australian hospitality payslips usually do:

| Line | Shown as |
|---|---|
| Ordinary hours | hours, rate, amount |
| Saturday | hours, rate, amount |
| Sunday | hours, rate, amount |
| Public holiday | hours, rate, amount |
| Late-night addition (cl. 24.2) | count, amount each, amount |
| Early-morning addition (cl. 24.2) | count, amount each, amount |
| **Gross** | amount |

Rates are shown as the full hourly rate (e.g. Saturday casual Level 2 at $40.62), not as a base rate plus a separate loading line. Lines with zero hours are left out. Some real payroll systems show "Saturday penalty 25%" as a separate line. That is a rendering-style question for stage 5 (question 11, section 12).

Each payslip also records `period_start`, `period_end`, `pay_date`, employee code and classification, and employer code, because a real payslip must show them.

### 4.2 Tax and super

Not shown in stage 4 (question 4, section 12). The engine checks gross award pay only. PAYG tax and superannuation come from ATO tables that are not part of MAPD, and any made-up numbers would look authoritative without being checked. If stage 5 layouts need them for realism, they can be added as clearly labelled, unchecked fields.

### 4.3 Rounding: payslip vs engine (decided)

The engine rounds **each shift's total** once, half up (decision 13). Payroll systems usually round **each payslip line**. The two can differ by a cent or two. For example, two 3 h 15 min weekday shifts for a casual Level 2 at $33.85 are 110.01 + 110.01 = 220.02 by shift, but 6.5 h × $33.85 = 220.025 → 220.03 as one line.

For synthetic payslips there is **no tolerance**. Instead, the expected payslip is built the way a payslip is, from the engine's unrounded amounts:

1. For each shift, take the engine's unrounded pay-line amounts (`PayLine.amount`, `rate × minutes / 60`) and addition amounts.
2. Add them up per payslip line: ordinary, Saturday, Sunday, public holiday, late-night, early-morning.
3. Round each line **once**, half up, to the cent.
4. Expected gross = the sum of the rounded lines.

A correct synthetic payslip is exactly this payslip. The eval compares to the cent: `paid_gross == expected_gross` is correct, and anything less is underpaid. Each line's amount also equals its shown hours × rate rounded once, because all minutes on a line share one rate.

Planted errors must change gross pay by **at least $0.05**, so they are clearly not rounding noise.

The per-shift `expected_pay` (each shift's `check_shift` total, rounded per shift) is still stored in the answer, so the agent's explanations can be checked shift by shift. It is not used for the gross comparison.

A rounding **tolerance** is only for **real** payslips in stage 5, whose payroll systems round in ways we don't control.

## 5. The error and case mix

The development set (question 7, section 12):

| Share | Kind |
|---|---|
| 35% | Correct payslip |
| 55% | Underpaid: about 85% of these with one error and 15% with two, spread evenly across the six error types where the case is eligible |
| 10% | Can't check, spread evenly across the three kinds in section 3 |

Within those groups, employees are balanced across full-time, part-time and casual, and across levels (Introductory–Level 6). The generator tags each case (employment type, level, error types, has public holiday, has midnight crossing, has additions) so the mix can be checked (section 8).

## 6. Reproducibility

- **One seeded random generator per set**, created from a fixed seed: `random.Random(seed)`. Never the module-level `random` functions, and never `numpy`'s global state.
- **Fixed seeds, written in the manifest:** development set `20261218`, held-out set a different seed chosen once (section 7).
- **Stable IDs.** `case_id` is the set prefix plus the case's index (`DEV-0001` …). `shift_id` is the case ID plus the shift's index (`DEV-0001-S01`). The same seed and generator version always give the same IDs.
- **Same output every run.** There is no iteration over sets or dicts without sorting, no `datetime.now()`, and no environment-dependent values. JSON is written with sorted keys, fixed indentation and `\n` line endings, and `Decimal` as strings.
- **Manifest.** Each set has a `manifest.json` with the seed, generator version, number of cases, the mix actually produced, the SHA-256 hashes of the rates CSVs and holidays file used, and a SHA-256 hash of every case file (stage 4b: one JSON file per case).
- **Golden test.** A test regenerates the development set in a temporary folder and checks that every case file's hash, and the manifest itself, equal the committed ones. If the engine or the rates data change, the test fails. The set is then regenerated on purpose and the diff reviewed.

## 7. Held-out set

- About **50 cases**, generated with a **separate seed**, by the same generator and the same mix rules.
- Stored separately in `evals/heldout/`, never in `data/synthetic/`.
- **Never used while tuning** prompts, tools or the agent. Development and tuning only load `data/synthetic/dev/`. The eval loader refuses to read `evals/heldout/` unless it is called with an explicit `--heldout` flag, and each held-out run is logged in `evals/heldout/RUNS.md` (date, agent version, score).
- Generated once and committed. Regenerating it (a new seed, or a generator change) is recorded as a decision, because it resets the held-out baseline.

## 8. The generator's own checks

These are tests, written before the generator code (CLAUDE.md):

1. **Correct cases match the engine.** Each shift's `expected_pay` equals `check_shift(...).total` to the cent. Every correct case's payslip is identical to its expected payslip (section 4.3), line by line and gross, to the cent.
2. **Every planted error changes pay.** For each error, rebuild the payslip with only that error. Gross must go down by exactly its `dollar_effect`, and by at least $0.05. For two-error cases, `expected_gross − paid_gross` must equal the sum of the two effects.
3. **Can't-check cases really are.** `check_shift` returns `CANT_CHECK` with the intended reason code. Those cases have no planted errors.
4. **The mix is right.** Counts by verdict, error type, employment type and level are within ±5 percentage points of the targets in section 5. Every error type appears at least 5 times in the development set. At least 25% of cases contain a public holiday shift, and at least 15% contain a midnight crossing.
5. **No personal data.**
   - Employee and employer names are generated codes.
   - No addresses.
   - Any ABN-like 11-digit number must *fail* the ABN checksum, so it can never be a real ABN.
   - A test scans all output for 11-digit numbers that pass the ABN checksum, for email addresses, and for phone and street-address patterns, and fails if it finds any.
6. **Reproducible.** Two runs with the same seed produce byte-identical files. The manifest hash matches.
7. **Within the engine's scope.** No shift or week breaks the award's ordinary-hours, minimum-engagement or meal-break rules (section 11), and no employee is a junior or apprentice. `wrong_level` is never applied to an Introductory employee.

## 9. Where files live

| Path | Contents | In git? |
|---|---|---|
| `src/award_agent/synthetic/` | Generator: `models.py` (case, payslip, answer), `roster.py` (the roster rules check; later also employees, pay periods, shifts), `payslip.py` (payroll-style payslip with per-line rounding), `errors.py` (the six error types), `generate.py` (builds a set from a seed), `load.py` (loads a set, checks hashes, refuses the held-out set without `--heldout`) | Yes |
| `scripts/generate_synthetic.py` | Command-line entry: `uv run python scripts/generate_synthetic.py --set dev` | Yes |
| `data/synthetic/dev/cases/DEV-0001.json` …, `manifest.json` | Development set: one JSON file per case (stage 4b) | Yes (small, deterministic, and diffs are worth reviewing) |
| `evals/heldout/cases/HO-0001.json` …, `manifest.json`, `README.md`, `RUNS.md` | Held-out set and its run log | Yes |
| `evals/` (later) | Eval harness and scoring | Yes |
| `tests/synthetic/` | The section 8 checks | Yes |

**Licensing (decision 23).** Payslips show MAPD rates, so these files are MAPD-derived. That's fine in the private repo, but the files fall under decision 23's warning: they must not be published until FWC licensing is resolved.

## 10. Rendering: now or in stage 5?

| | Structured data only now, render in stage 5 | Render PDFs and images now, in several layouts |
|---|---|---|
| Stage 4 effort | Small: models, generator, checks | Larger: layout templates, a PDF/image library, fonts, visual review |
| What it lets us test | The agent's *reasoning* (comparing payslip to roster and engine), separately from extraction | Extraction and reasoning together |
| Failure analysis | Clear: an error is a reasoning error | Mixed: was it misread, or misjudged? |
| Dependencies | None new | New packages (a PDF library, possibly an image library), each needing a decision |
| Risk | Stage 5 may find the schema misses something a layout needs | Layouts get built before the extraction stage shows what they need to look like |

Recommendation: **structured data only in stage 4**, with the payslip schema complete enough that stage 5 can render it in several layouts without changing the cases. Each case can also carry a `layout_hint` chosen by the seeded generator now, so stage 5's renders are reproducible from the same cases.

## 11. Award clauses the generator must respect (question 8)

**Source:** `data/raw/ma000119.pdf`, Restaurant Industry Award 2020, consolidated with all amendments up to and including 1 July 2026 (PR799280, PR799399 and PR799554), saved 2026-12-18 (`data/SOURCES.md`). Wording is quoted as printed, with line breaks joined. Bracketed editorial notes (e.g. "[11.4 renumbered as 11.3 by PR733861 from 27Sep21]") are left out.

### Clause 9: full-time employees

> **9.** An employee who is engaged to work an average of 38 ordinary hours per week over a period of no more than 4 weeks is a full-time employee.

### Clause 10: part-time employees (extracts)

> **10.2** A part-time employee is an employee who:
> (a) is engaged to work at least 8 and fewer than 38 ordinary hours per week (or, if the employer operates a roster, an average of at least 8 and fewer than 38 hours per week over the roster cycle); and
> (b) has reasonably predictable hours of work.

> **10.7** However, a part-time employee:
> (a) must not be rostered to work any hours outside the employee’s availability; and
> (b) the employee must not be rostered to work in excess of 11.5 hours or fewer than 3 hours in a day; and
> (c) must have 2 days off each week.

> **10.13 Payment rates**
> (a) An employer must pay a part-time employee for ordinary hours worked in accordance with clause 18—Minimum rates.
> (b) An employer must pay a part-time employee at the rates prescribed in clause 23.4—Overtime rate for all time worked in excess of:
> (i) 38 hours per week (or, if the employee works in accordance with a roster, an average of 38 hours per week over the roster cycle); or
> (ii) the maximum daily hours limitations specified in clause 15.1 (Ordinary hours of work); or
> (iii) the employee’s rostered hours.

### Clause 11: casual employees (extracts)

> **11.2** A casual employee may be engaged to work:
> (a) a maximum of 12 hours per day or per shift;
> (b) a maximum of 38 hours per week or, if the casual employee works in accordance with a roster, an average of 38 hours per week over the roster cycle (which may not exceed 4 weeks).

> **11.3** A casual employee must be engaged and paid for at least 2 consecutive hours of work on each occasion they are required to attend work.

> **11.5** An employer must pay a casual employee at the rates prescribed in clause 23.4—Overtime rate for all time worked in excess of the hours prescribed in clause 11.2.

### Clause 15: ordinary hours (extract)

> NOTE: A full-time employee must work an average of 38 ordinary hours per week in a period of no more than 4 weeks. See clause 9—Full-time employees.
>
> **15.1** An arrangement for working ordinary hours must satisfy all of the following conditions:
> (a) the minimum number of ordinary hours that may be worked by a full-time employee on any day is 6 (excluding meal breaks); and
> (b) the maximum number of ordinary hours that may be worked on any day is 11.5 (excluding meal breaks); and
> (c) an employee who is rostered to work more than 10 ordinary hours on more than 3 consecutive days is entitled to a break of at least 48 hours after the last consecutive day on which the employee works more than 10 ordinary hours; and
> (d) the maximum number of days on which an employee may work more than 10 ordinary hours in a 4 week cycle is 8; and
> (e) an employee (other than a casual employee) must have a minimum break of 10 hours between when the employee finishes ordinary hours on one day and starts ordinary hours on the next and a minimum break of 8 hours for a changeover of rosters; and
> (f) an employee must have a minimum of 8 full days off work in a 4 week period; and
> (g) the maximum spread of hours for an employee who works split shifts is 12.
> NOTE: An employee under the age of 18 years must not be required to work more than 10 hours in a shift. See clause 13.3 (Junior employees).

### Clause 16: breaks (extract)

> **16.2 Frequency of breaks**
> An employee who works the number of hours in any one shift specified in column 1 of Table 2—Entitlements to meal and rest break(s) is entitled to a break or breaks as specified in column 2.

Table 2—Entitlements to meal and rest break(s):

| Column 1: Hours worked per day | Column 2: Breaks |
|---|---|
| 5 hours or more and up to 10 hours | An unpaid meal break of at least 30 minutes (to be taken after the first hour of work and within the first 6 hours of work or in accordance with clause 16.4). If the employee is rostered to take an unpaid meal break later than 5 hours after starting work, one additional 20 minute paid meal break (to be taken after the first 2 hours of work and within the first 5 hours of work). |
| More than 10 hours | An unpaid meal break of at least 30 minutes (to be taken after the first hour of work and within the first 6 hours of work or in accordance with clause 16.4). If the employee is rostered to take an unpaid meal break later than 5 hours after starting work, one additional 20 minute paid meal break (to be taken after the first 2 hours of work and within the first 5 hours of work). 2 additional 20 minute paid rest breaks. |

> **16.4 Agreement as to time of unpaid meal break**
> (a) An employer and an employee may agree that an unpaid meal break is to be taken after the first hour of work and within the first 6.5 hours of work (a ‘facilitation agreement’).

> **16.5 Employer to pay higher rate if break not allowed at rostered time**
> If the employer does not allow the employee to take an unpaid meal break at the rostered time (or at the time agreed under clause 16.4), then the employer must pay the employee 50% of the employee’s ordinary hourly rate extra:
> (a) from when the meal break was due to be taken;
> (b) until either the employee is allowed to take the break or the shift ends.

> **16.6 Employer to pay higher rate if break not allowed and no rostered time**
> If the employer does not allow the employee to take an unpaid meal break and there is no rostered time for the break, then the employer must pay the employee 50% of the employee’s ordinary hourly rate extra:
> (a) unless an agreement under clause 16.4 applies, from the end of 6 hours after starting work until either the employee is allowed to take the break or the shift ends; or
> (b) if an agreement under clause 16.4 applies, from the end of 6.5 hours after starting work until either the employee is allowed to take the break or the shift ends.

> **16.7 Additional rest break**
> An employer must give an employee an additional paid rest break of 20 minutes if the employer requires the employee to work more than 5 continuous hours after an unpaid meal break.

### Clause 23: overtime (extract)

> **23.1 Requirement to pay overtime rates**
> (a) An employer must pay a full-time employee at overtime rates for any work done outside of the spread of hours or rostered hours set out in clause 15—Ordinary hours of work and rostering arrangements.
> (b) An employer must pay a part-time employee at overtime rates in the circumstances specified in clause 10.13—Payment rates.
> (c) An employer must pay a casual employee at overtime rates in the circumstances specified in clause 11.5 (Casual employment).
> (d) An employer must pay an employee at the overtime rate for any time that the employee is required to work on a rostered day off.
> (e) The employee is entitled to be paid for a minimum of 4 hours’ work on a rostered day off even if the employee is only required to work for a shorter time. However, this entitlement does not apply if the work is part of, or continuous on, a normal roster that started the day before.

> **23.3** In calculating overtime payments, overtime worked on any day stands alone from overtime worked on any other day.

### Clause 24.4: minimum payment on public holidays (not asked for, but it is a minimum-engagement rule)

> **24.4 Additional provisions for work on public holidays**
> (a) A full-time or part-time employee who works on a public holiday is entitled to be paid for a minimum of 4 hours’ work even if the employee works for a shorter time.
> (b) A casual employee who works on a public holiday is entitled to be paid for a minimum of 2 hours’ work even if the employee works for a shorter time.
> (c) Hours of work performed immediately before or after a part-day public holiday, that form part of one continuous shift, are counted as part of the minimum payment/engagement period in clauses 24.4(a) and 24.4(b).

### 11.1 Limits for the generator

The engine implements none of these rules: no minimum engagement, no meal breaks, no overtime. So the generator only makes rosters where none of them changes the pay:

| Rule | Full-time | Part-time | Casual | From |
|---|---|---|---|---|
| Paid hours per working day | 6 to 9.5 | 3 to 9.5 | 3 to 9.5 | 15.1(a), 10.7(b), 11.3 (2 h minimum; 3 h used, to keep clear of it). The 9.5 h cap comes from the meal-break rules in 11.2; it is below 11.5 and 12 (15.1(b), 10.7(b), 11.2(a)), and avoids 15.1(c)–(d) and the two extra paid rest breaks for more than 10 hours (Table 2) |
| Paid hours per week | Exactly 38 in every week (no averaging) | 8 to 30 | 6 to 35 | 9, 10.2(a), 11.2(b) |
| Days off | At least 2 a week | At least 2 a week | — | 10.7(c), 15.1(f) |
| Break between days | At least 10 hours | At least 10 hours | — | 15.1(e) |
| On a public holiday | At least 6 h (already the daily minimum) | **At least 4 h** | At least 3 h | 24.4(a), 24.4(b) |
| Rostered hours | Paid hours equal rostered hours, so no work is outside rostered hours | same | — | 23.1(a), 10.13(b)(iii) |
| Shifts per day | One attendance a day, so no split shifts | same | same | 15.1(g), 11.3 "each occasion" |

No rostered-day-off work (23.1(d)–(e)) and no juniors (15.1 note). These limits replace the provisional ones in the first version of section 1.1.

**Check vs generator (decided 2026-12-19).** The roster check (`check_roster`) enforces the award's own limits: casual shifts of at least 2 hours, part-time at least 3, full-time days at least 6; at most 9.5 paid hours; casual and part-time at most 38 hours a week, part-time at least 8 (cl. 10.2(a)); public holiday work at or above the cl. 24.4 minimums; and no shift the engine returns as `minimum_payment_unresolved`. The generator (stage 4b) draws from the stricter ranges in the table above, so its rosters pass the check with room to spare.

### 11.2 Roster times are paid time: option A or B

- **A. Only make shifts that need no unpaid break.** Under Table 2 that means fewer than 5 hours worked.
- **B. Roster times are paid time only.** A shift of 5 hours or more is stored as two paid periods with the unpaid meal break between them.

**Decided: B** (decision 27, which also rules out split shifts). Option A can't produce full-time cases at all: 15.1(a) requires at least 6 ordinary hours on any day a full-time employee works, and Table 2 requires an unpaid break from 5 hours. It would also cap every part-time and casual shift at 4 h 45 min, which doesn't look like hospitality rosters.

Option B, made precise so the engine needs no change:
1. A shift with **5 hours or more** of paid time has exactly one unpaid meal break of **30 minutes**. Shorter shifts have none.
2. The break starts after the first hour of work, and ends within the first 5 hours of work. So it's within the first 6 hours (Table 2), and the extra 20-minute paid meal break is never due (Table 2: only if the break is rostered later than 5 hours after starting).
3. At most 5 hours of work after the break, so the 16.7 extra paid rest break is never due. With rule 2 (at most 4.5 hours of work before the break), this caps a shift with a break at 9.5 paid hours.
4. The break is taken (never "not allowed"), so 16.5 and 16.6 never apply.
5. The break lies **outside 22:00–06:00 and does not cross midnight**. Both paid periods then fall in the same day kind as each other around the break, and no late-night or early-morning window is split between them.
6. The case's roster records `start`, `meal_break_start`, `meal_break_end` and `finish`. The generator calls `check_shift` once per shift, passing the break (decision 28), so minimum payments and additions apply to the whole attendance. (The first version of this rule called `check_shift` once per paid period; that made a short paid period "can't check" under decision 25.)
7. The payslip pays only paid time.

Minimum payments are applied per attendance, because one `check_shift` call covers a shift and its break (decision 28). This reads a meal break as not splitting an "occasion they are required to attend work"; the award doesn't say (decision 25, question 4).

### 11.3 Effect on the hand-worked fixtures

Recorded here only. The fixtures, the engine and the tests are unchanged.

| Fixture | Clause | Effect |
|---|---|---|
| **S22** (casual Level 2, Wed 2026-08-05 22:30–23:30, 1 hour, $36.80) | 11.3 | One hour is less than the 2-hour minimum. $36.80 is the pay for the hour worked, but not the minimum the award requires for that attendance. **Changed 2026-12-18 to "can't check" (decision 25).** |
| S01 (full-time, 5 h), S09 (full-time, 5 h) | 15.1(a) | Fewer than 6 ordinary hours on a day a full-time employee works. 15.1(a) is a condition on rostering arrangements and states no payment consequence, so the amounts aren't shown wrong by its text. But the shifts aren't an arrangement the award allows. They stay as pay fixtures (decision 26). |
| All fixtures of 5 h or more: S01–S09, S12, S14–S21 | 16.2 | Each is long enough to require a 30-minute unpaid meal break, and the fixtures pay every minute from start to finish. They are right if the times shown are paid time (engine assumption: no unpaid breaks). If a break was due but not given and none was rostered, 16.6 adds 50% only from the end of 6 hours after starting. No fixture is longer than 6 hours, so 16.6 adds nothing. 16.5 depends on a rostered break time the fixtures don't give. |
| Public holiday fixtures S14–S19 | 24.4 | Not affected: each is at least 5 hours, above the 4-hour (full-time, part-time) and 2-hour (casual) minimums. |
| Part-time fixtures S03, S07, S13, S17 | 10.7(b) | Not affected: 4 to 5 hours, within 3 to 11.5. |
| Casual fixtures | 11.2 | Not affected: none is over 12 hours. |

### 11.4 Questions a minimum-engagement rule raises

For each: what the award text says, and what it leaves open. None is decided here.

1. **At what rate is the unworked top-up paid?**
   *Says:* 11.3: "engaged and paid for at least 2 consecutive hours of work". 24.4(b): "entitled to be paid for a minimum of 2 hours' work". Neither names a rate.
   *Open:* The casual loading (11.1) and penalty rates (24.2) are both stated "for each hour worked" / "for hours worked", and the top-up isn't worked. The text doesn't say whether the top-up gets the loading, the day's penalty rate, or the base rate.
2. **Do late-night and early-morning additions apply to the top-up?**
   *Says:* 24.2 adds the amounts "for hours worked between 10.00 pm and 6.00 am on a Monday to Friday", "per hour or part of an hour". Decision 18 counts only time actually worked.
   *Open:* Whether "paid for … 2 consecutive hours of work" means the top-up is treated as if worked. The words "hours worked" point against additions on it, consistent with decision 18, but the award doesn't say so directly.
3. **Where in time does the top-up sit, and what if it crosses midnight, 06:00 or 22:00?**
   *Says:* Nothing. 11.3 says "consecutive hours" but not whether they start at the shift's start.
   *Open:* For S22 (22:30–23:30, Wednesday), placing the top-up after the finish gives 23:30–00:30, which crosses midnight into Thursday and from the late-night window (22:00–midnight) into the early-morning window (midnight–06:00). Placing it before the start gives 21:30–22:30, which crosses 22:00. A Friday night top-up could cross into Saturday (a higher rate), or into a public holiday. The award gives no rule for choosing, and decision 11 (each hour paid at the rate for when it is worked) doesn't apply to time not worked.
4. **What is one "occasion"?**
   *Says:* "on each occasion they are required to attend work".
   *Open:* Whether two attendances on one day (a split shift, 15.1(g)) are two occasions, each with its own 2 hours. The text suggests yes. Whether an unpaid meal break splits an occasion: it isn't a new attendance, so probably not, but the text doesn't say.
5. **How does 11.3 interact with the public holiday minimum in 24.4(b)?**
   *Says:* Both give a casual 2 hours. 24.4(c) counts hours "immediately before or after a part-day public holiday, that form part of one continuous shift" towards the minimum.
   *Open:* Whether a casual working 1 hour on a public holiday gets the top-up at the public holiday rate (250%), and how to split a top-up across a part-day holiday boundary. (Victoria's holiday file has no part-day holidays, so this matters less here.)
6. **Does the top-up count towards overtime thresholds?**
   *Says:* 11.5 pays overtime "for all time worked in excess of the hours prescribed in clause 11.2" (12 a day, 38 a week).
   *Open:* Whether paid-but-unworked top-up hours count towards the 38. "Time worked" suggests not.
7. **Does 11.3 apply if the employee chooses to leave early?**
   *Says:* "on each occasion they are required to attend work". The obligation is on the employer ("must be engaged and paid").
   *Open:* Whether an employee who asks to go home after 1 hour is still owed 2 hours. A payslip and roster can't show who decided, so the agent can't know either.
8. **Do the part-time and full-time daily minimums create a top-up?**
   *Says:* 10.7(b): a part-time employee "must not be rostered to work … fewer than 3 hours in a day". 15.1(a): a full-time employee's minimum is 6 ordinary hours on any day. Both are rostering conditions.
   *Open:* Neither says the employee must be *paid* for the minimum, unlike 11.3 and 24.4. So it's unclear whether a part-time employee rostered for 2 hours is owed pay for 3, or the roster is simply in breach. (23.1(e) is different again: a minimum of 4 hours on a rostered day off, at overtime rates.)
9. **How would a top-up appear on a payslip, and how would the agent check it?**
   *Says:* Nothing; payslip format isn't in the award.
   *Open:* Whether employers show it as a separate line, add it to ordinary hours, or leave it out. This matters for stage 5 extraction, and for whether a short shift paid only for time worked can be flagged as underpaid with confidence.

## 12. Decisions on the open questions (2026-12-18)

| # | Question | Decision |
|---|---|---|
| 1 | Render in stage 4? | Accepted: structured data only; render in stage 5 (section 10) |
| 2 | Pay period length | Accepted: about half weekly, half fortnightly |
| 3 | Rounding comparison | **Changed:** no tolerance for synthetic payslips. Expected payslip built from the engine's unrounded amounts, summed per line, each line rounded once half up; compared to the cent. Planted errors change gross by at least $0.05. Tolerance only for real payslips in stage 5 (section 4.3) |
| 4 | Tax and super | Accepted: left out in stage 4 |
| 5 | Verdict with an uncheckable shift | Accepted: whole case `cant_check`, no planted errors |
| 6 | Overpayments | Accepted: underpayments only in version 1 |
| 7 | Development set size and mix | Accepted: 200 cases; 35% correct, 55% underpaid, 10% can't check |
| 8 | Ordinary hours, engagement, breaks, overtime | **Changed:** find and quote the award clauses before any code. Done: section 11 quotes them from `data/raw/ma000119.pdf`. Option B in 11.2 (decision 27) |
| 9 | Names and identifiers | Accepted: codes only, no addresses, ABN-like numbers fail the checksum |
| 10 | Protecting the held-out set | Accepted: committed in `evals/heldout/`, loader needs `--heldout`, every run logged. Claude Code never opens it unless asked for the final evaluation run (CLAUDE.md) |
| 11 | Payslip line style | Accepted: full rate per line in stage 4 |
| 12 | Date range and public holidays | Accepted: 2026-08-03 to 2027-06-30; at least 25% of cases with a public holiday |
| 13 | Development set in git | Accepted: committed, with the golden hash test |
| 14 | Size of `hours_underpaid` | Accepted: 15 to 120 minutes, in 15-minute steps |

## 13. Stage 4a: choices made in the code (2026-12-19)

Points this design didn't settle, decided while writing the building blocks:

1. **Payslip lines store minutes, not hours.** Hours lines carry `minutes` and an hourly `rate`; addition lines carry a `count` and an amount each. `hours` is a property (minutes / 60), not written to JSON, so no hours figure is ever rounded. Stage 5 renders hours.
2. **A correct case is built two ways and must agree.** The payslip is built payroll-style (each line's minutes × rate, rounded once); the expected payslip from the engine's unrounded amounts (section 4.3). `build_correct_case` refuses to make a case if they differ by a cent. Each line has exactly one rate, or the build fails.
3. **`weekend_at_ordinary` moves all of the chosen shift's Saturday and Sunday minutes**, so a Saturday-into-Sunday shift is moved whole. **`public_holiday_as_ordinary`** moves all of its public holiday minutes.
4. **`hours_underpaid` cuts one of the chosen shift's payslip lines**, picked at random if the shift spans two. "Leaving at least 60 minutes" applies to the shift's total.
5. **`wrong_level` and `casual_loading_missing` look rates up at the pay period's start**, and first check the rate book's rate for the employee's own level against the payslip, so they never work from a rate the payslip doesn't use. Lines whose rate doesn't change (casual Introductory–Level 2 Sundays) are not listed as changed. `casual_loading_missing` refuses a case where no line changes, which covers "only Introductory–Level 2 Sundays".
6. **Planters can be aimed.** Each takes an optional `shift_id`; without one, the `random.Random` passed in chooses. A planter refuses (`ErrorNotApplicableError`) a case that isn't correct, an ineligible case, or an effect under $0.05.
7. **Roster check details.** It returns every violation (an empty tuple means the roster is in scope), each with a rule code and the shift it concerns.
   - **Weeks:** a shift counts in the week it starts; weeks are 7-day blocks from the pay period's start.
   - **Days off:** a day worked is any date with a minute worked.
   - **Split shifts:** two shifts starting on the same date.
   - **Pay period:** a shift must start and finish inside it.
   - **Meal break timing:** the break must avoid 22:00–06:00 and not cross midnight (rule 5). Decision 28 no longer needs this for correct pay, but it is kept.
8. **IDs.** Case IDs are 2 to 4 capital letters plus 4 digits (`DEV-0001`, `HO-0001`; tests use `TST-`). Employer codes are `ER-01` style, with the name `Synthetic Restaurant 01`.
9. **`Meta`** holds the generator version, seed, tags, and the names of the rates and holidays files. File hashes come with the manifest in stage 4b.

## 14. Stage 4b: choices made in the generator (2026-12-19)

1. **One JSON file per case**, `cases/<case_id>.json`, plus `manifest.json` beside the `cases/` folder (the stage 4b request; replaces `cases.jsonl`). The manifest holds the set, seed, generator version, count, the mix actually produced, a SHA-256 hash of every case file and of each input file.
2. **The mix is planned, not hoped for.** The generator first makes one plan per case that fixes its verdict, error types or can't-check kind: for 200 cases, 70 correct, 110 underpaid (94 with one error, 16 with two) and 20 can't check (7, 7 and 6). Single errors go to the type used least, so each type appears 21 times. Employment type, level and frequency go to the option used least so far among those the plan allows (casual for `casual_loading_missing`; not Introductory for `wrong_level`). The plans are then shuffled with the seeded generator.
3. **Two-error pairs** are chosen so the two errors change different payslip lines (section 2): weekend + addition, public holiday + addition, hours + public holiday, hours + weekend (the hours cut then lands on another line).
4. **Each plan says what the roster must contain** (a public holiday, a Saturday or Sunday, a weekday shift past 22:00, a midnight crossing), so the planter has something to change. Half the correct cases include a public holiday and a third a midnight crossing, which carries the set past the 25% and 15% floors.
5. **Drawing a roster** (section 11.1): days a week from a range per type (full-time 4–5, part-time 2–5, casual 1–5); paid hours per day in quarter hours inside the ranges, with the weekly total inside its range (full-time exactly 38 h); starts from four patterns (morning 06:00–10:00, day 10:00–13:00, evening 16:00–19:00, late 19:00–21:00); a 30-minute break on shifts of 5 h or more, placed per option B; at least 10 h between shifts for full-time and part-time. Shifts on a weekday public holiday finish by 22:00, unless that is the point of the case (decision 19).
6. **Draw again, never keep.** A draw is rejected if the roster check finds any violation, if a correct or underpaid case has a can't-check shift, if a can't-check case lacks its intended code, if a planter refuses, or if the roster lacks what the plan needs. After 500 rejections the generator stops with an error rather than relax a rule.
7. **Can't-check cases.**
   - Decision 16: pay periods starting 2027-07-05 to 2027-08-16 (after the loaded rates, before the September placeholders).
   - Decision 20: pay periods starting 6, 13 or 20 July 2026, with no `first_full_pay_period_start`. (Since generator 0.2.0, decision 45: these are correct cases, because the period itself settles the new rates; see section 15.)
   - Decision 19: a pay period with a weekday public holiday and a shift on it that works past 22:00.
   - Their payslip uses the loaded MAPD rates for each segment; for dates after the rates end, the last loaded rates (an employer who hasn't updated). The answer records each shift's `check_shift` result, including the codes it actually returns, and no expected payslip.
8. **The held-out seed is never in the code.** `--set heldout` without `--seed`, or with the dev seed, is refused. An existing held-out set is not replaced without `--overwrite`. The dev set can't be written into `evals/heldout/`.
9. **The loader** (`load_cases`) refuses any path inside `evals/heldout/` unless `heldout=True` (the eval's `--heldout` flag). The check is on the path alone, before any file is opened. It also checks every case file against the manifest's hash.

## 15. Generator 0.2.0: the rate-change date from the pay period (decision 45, 2026-12-24)

- **What changed:** the generator prices a roster with the first full pay period on or after 1 July that the pay period's own dates settle (`first_full_from_period`). The slot decision 20's can't-check cases had (pay periods starting 6, 13 or 20 July 2026) is now a correct case, tagged `rate_change:period_from_1_july`, in the same place in the plan, so the seeded draws don't move.
- **The dev set:** regenerated with seed 20261218. Only the answer key of the 7 cases in that slot changed (can't check to correct); every payslip, roster and pay period is byte for byte the same, so no document changes, and the other 193 case files changed only in `generator_version`. Mix: 77 correct, 110 underpaid, 13 can't check (6 holiday additions, 7 no rates).
- **The held-out set must be regenerated by the user, with their own seed, before the version 1 run.** Claude Code doesn't open or regenerate it. With the same seed as before, the same cases are drawn and only that slot's answers change. The command:

  ```
  uv run python scripts/generate_synthetic.py --set heldout --seed <YOUR SEED> --overwrite
  ```

  Record the regeneration in `evals/heldout/RUNS.md` (section 7: a generator change resets the held-out baseline).
