# Decisions

A log of project decisions. Add new entries at the bottom; don't rewrite old ones.

## 1. Use uv for package management
**Date:** 2026-12-13
**Decision:** Use uv for dependencies, virtual environments and running commands.
**Why:** One fast tool replaces pip, venv and pip-tools; `uv.lock` gives reproducible installs.
**Consequence:** Everything runs via `uv run`; dependencies are added with `uv add`.

## 2. Target Python 3.12
**Date:** 2026-12-13
**Decision:** Require Python 3.12 or newer (pinned in `.python-version`).
**Why:** Current, stable and well supported by pandas, pydantic and openpyxl.
**Consequence:** Code may use 3.12 features; older Pythons are not supported.

## 3. Rules engine without AI
**Date:** 2026-12-13
**Decision:** All pay calculations are done by a deterministic rules engine. The LLM never does pay maths.
**Why:** Pay compliance must be exact, repeatable and auditable. LLMs can produce plausible but wrong numbers.
**Consequence:** The LLM only extracts inputs and explains results; every figure traces back to MAPD rates and tested code.

## 4. No CLI entry point for now
**Date:** 2026-12-13
**Decision:** Remove the `[project.scripts]` entry and the placeholder `main()` that uv generated.
**Why:** There is no command-line interface yet, and a placeholder command that only prints a greeting is misleading.
**Consequence:** The package is used as a library and through tests. Add an entry point back when a real CLI or API server exists.

## 5. CI on GitHub Actions from day one
**Date:** 2026-12-13
**Decision:** Run lint (`ruff check`) and tests (`pytest`) on GitHub Actions for every push and pull request to `main`.
**Why:** CI on GitHub Actions from day one, so every change is checked automatically.
**Consequence:** A change that breaks lint or tests shows a failed check. `uv.lock` must be kept up to date, because CI installs with `uv sync --locked`.

## 6. Verify action and package versions against the official source
**Date:** 2026-12-13
**Decision:** Verify versions of actions and packages against their official source before using them.
**Why:** Claude Code suggested `setup-uv@v10`, which doesn't exist; CI caught it and it was fixed to `v7`. (Releases `v10.x.y` exist, but setup-uv publishes no floating `v10` tag, so `@v10` cannot be resolved. Checking the latest release was not enough; the exact ref used in `uses:` must exist.)
**Consequence:** Before pinning a GitHub Action, confirm that the exact tag exists in the action's repo (`gh api repos/<owner>/<repo>/git/refs/tags/<tag>`). Before adding a package, confirm the version on PyPI or let `uv add` resolve it.

## 7. AFL Grand Final Friday from 2027 onwards is unconfirmed
**Date:** 2026-12-13
**Decision:** The AFL Grand Final Friday holiday for 2027 onwards is treated as unconfirmed. Shifts in late September of those years are flagged as "can't check yet", not guessed.
**Why:** In `Victorian-public-holiday-dates.ics`, the 2027 (2027-09-25) and 2028 (2028-09-30) entries fall on Saturdays, so they are placeholders (see `data/SOURCES.md`, Data quality notes).
**Follow-up:** Add a data-quality test that every "Friday before the AFL Grand Final" falls on a Friday, with these two entries as known exceptions.

## 8. Open question: public holidays that fall on a weekend, and substitute days
**Date:** 2026-12-13
**Question:** When a public holiday falls on a weekend and a substitute day is declared, do the actual day and the substitute day both attract public holiday rates under the Restaurant Industry Award [MA000119]?
**Status:** Open. To be checked against the award text when building the rules engine.

## 9. Version 1 only checks shifts on or after 2026-07-01
**Date:** 2026-12-13
**Decision:** Version 1 only checks shifts worked on or after 2026-07-01, the earliest date for which the downloaded data has MA000119 penalty rates. Shifts before that date are returned as "can't check: no rates loaded for this date", not guessed.
**Why:** The 2026 MAPD penalty export has no earlier MA000119 rows.
**Follow-up:** To support older shifts, download the previous year's MAPD exports, record them in `data/SOURCES.md`, and add tests that check rates switch correctly on 1 July.

## 10. Open question: MA000119 expense-allowance rows from 2024-07-01
**Date:** 2026-12-13
**Question:** 2 of the 4 MA000119 expense-allowance rows are operative from 2024-07-01 with no end date. They may still be current (unchanged amounts) or may be stale.
**Status:** Open, not blocking: allowances are out of scope for version 1. To check against the current Restaurant Award pay guide before allowances are added.

## 11. Interpretation: each hour is paid at the rate for when it is worked
**Date:** 2026-12-14
**Decision:** Each hour is paid at the rate for the day and time it is worked; hours after midnight take the next day's rate.
**Source:** Award cl. 24.2: "during a period, or on a day".
**Fixtures:** S11, S12, S13.

## 12. Interpretation: late-night and early-morning additions are per hour or part of an hour
**Date:** 2026-12-14
**Decision:** The late-night ($2.95, 10pm–midnight) and early-morning ($4.42, midnight–6am) additions are paid "per hour or part of an hour", so 1.5 hours earns two additions.
**Source:** Pay guide, Tables 1 of 3.
**Fixtures:** S10.

## 13. Rounding: round the shift total to the cent at the end, half up
**Date:** 2026-12-14
**Decision:** The shift total is rounded to the cent at the end, half up (S10: $121.575 becomes $121.58).
**Open question:** Confirm against the Fair Work calculator and how payroll rounds in practice.
**Fixtures:** S10.
**Checked 2026-12-18:** the Fair Work tool gives S10 as $121.58. This does not confirm half-up over half-even, because 121.575 rounds the same either way. Still open until a case on an exact half cent is checked.

## 14. Public holidays: Boxing Day on a Saturday and the additional Monday
**Date:** 2026-12-14
**Decision:** When Boxing Day falls on a Saturday, both the Saturday and the additional Monday holiday attract the public holiday rate. Only the higher penalty applies, so the Saturday is paid at the public holiday rate, not the Saturday rate plus the public holiday rate.
**Source:** Business Victoria 2026 public holiday list; award cl. 24.3.
**Fixtures:** S18, S19.
**Note:** This answers the open question in entry 8 for Boxing Day 2026.

## 15. Open question: new rates start from the first full pay period on or after 1 July
**Date:** 2026-12-14
**Question:** New rates apply from the first full pay period on or after 1 July 2026 (pay guide, page 1), not from 1 July itself. Decide how the engine handles shifts in early July.
**Status:** Open. Version 1 test shifts that expect a pay amount are all from August 2026 onwards, to avoid this (S20, in June, is the deliberate "can't check" case). Related to entry 9, which uses 2026-07-01 as the cutoff.
**Status:** answered by entry 20.

## 16. 2026 rates apply up to 2027-06-30
**Date:** 2026-12-17
**Decision:** The 2026 MAPD rates apply up to 2027-06-30. Shifts after that date are "can't check: no rates loaded for this date".
**Why:** The 2026 export has no `operativeTo` for MA000119, but rates change after the annual wage review. Without an end date the engine would silently use 2026 rates for later shifts.
**Follow-up:** Extend the coverage end when the next MAPD export is downloaded and recorded in `data/SOURCES.md`.
**Design:** `docs/design/rules-engine.md` section 3.3.

## 17. Replaced Australia Day weekend dates are not holidays
**Date:** 2026-12-17
**Decision:** When Australia Day falls on a weekend, the Monday replaces it. The weekend dates listed in the .ics file (2019-01-26, 2020-01-26, 2025-01-26) are not holidays. They are kept on an explicit exclusion list, checked by a test.
**Why:** The .ics DESCRIPTION fields say "hence Monday is the public holiday". This differs from Christmas Day, Boxing Day and New Year's Day, where the Monday is an additional holiday (decision 14).
**Design:** `docs/design/rules-engine.md` section 5.1.

## 18. Late-night and early-morning additions count time actually worked
**Date:** 2026-12-17
**Decision:** For each date and each window (22:00–midnight, midnight–06:00), count the minutes actually worked and round up to whole hours. A shift from 22:30 to 23:30 earns one late-night addition, not two.
**Why:** "Per hour or part of an hour" is read as elapsed time, not clock hours touched.
**Fixtures:** S22 (also S10, S11, S13).
**Design:** `docs/design/rules-engine.md` section 6.
**Shifts crossing midnight:** This follows from decisions 11 and 18: each date and window is counted separately. So a weekday shift from Wednesday 2026-08-05 23:30 to Thursday 00:30 earns one late-night addition on 2026-08-05 (30 minutes) and one early-morning addition on 2026-08-06 (30 minutes), not one addition in total. Test: `test_weekday_shift_crossing_midnight_inside_the_windows` in `tests/rules/test_additions.py`.
**Confirmed 2026-12-18** with the Fair Work Pay and Conditions Tool: a weekday shift from 23:30 to 00:30 earns one late-night and one early-morning addition.

## 19. Additions on a weekday public holiday are "can't check"
**Date:** 2026-12-17
**Decision:** A public holiday segment on Monday to Friday that overlaps 22:00–06:00 is "can't check", until checked against award cl. 24.3 with the Fair Work calculator.
**Why:** It is unclear whether the late-night and early-morning additions are paid on top of the public holiday rate, or whether cl. 24.3 ("only the higher penalty") rules them out.
**Design:** `docs/design/rules-engine.md` sections 6 and 8.

## 20. Early July: "can't check" unless the first full pay period start is given
**Date:** 2026-12-17
**Decision:** Shifts from 1 to 31 July are "can't check" unless the caller gives the start date of the first full pay period on or after 1 July. With that date, shifts on or after it are calculated; shifts before it are "can't check: no rates loaded for this date".
**Why:** Answers entry 15. New rates apply from the first full pay period on or after 1 July, which the engine cannot know without being told.
**Design:** `docs/design/rules-engine.md` section 8, option 2.
**Amended 2026-12-24 by decision 45:** this still holds for the engine alone, which sees one shift and no pay period. The agent and the synthetic answer key take the date from the payslip's own pay period instead, and ask the user only when the period dates are missing or unreadable.

## 21. Fixture for the casual Sunday Level 3–6 rate
**Date:** 2026-12-17
**Decision:** Add a casual Level 3–6 Sunday fixture.
**Why:** MAPD has two separate casual Sunday rows by level band: 150% for Introductory–Level 2, and 175% for Level 3–6. The 175% rate had no fixture.
**Fixtures:** S21 (casual Level 3, Sunday, $48.95, matches MAPD).

## 22. Assume metropolitan Melbourne for Melbourne Cup Day
**Date:** 2026-12-17
**Decision:** Version 1 assumes a workplace in metropolitan Melbourne, where Melbourne Cup Day is a public holiday. Every result states this assumption.
**Why:** Some regional councils substitute a local holiday for Melbourne Cup Day (.ics DESCRIPTION). Version 1 has no location input.
**Design:** `docs/design/rules-engine.md` section 5.3.

## 23. MAPD-derived files stay in a private repo until licensing is resolved
**Date:** 2026-12-17
**Finding:** The Fair Work Commission has not licensed its website material for reuse yet. Its default terms allow reproduction "in unaltered form only (retaining this notice) for your personal, non-commercial use or use within your organisation", and "all other rights are reserved". The MAPD page states no licence. The committed CSVs in `data/processed/` are altered extracts of the MAPD exports, so redistributing them is not covered. Quotes, URLs and dates are in `data/SOURCES.md` (Licences). In contrast, the Victorian public holidays file is CC BY 4.0 and may be redistributed.
**Decision:** Keep the MAPD-derived CSVs committed for now, and keep the repo private. They must not be published.
**Why not download the exports in CI:** Not viable. fwc.gov.au blocks command-line requests for the exports, not only web pages. On 2026-12-13 a command-line request for the MAPD data dictionary web page was blocked. On 2026-12-17 at 12:09 UTC, `curl -sI https://www.fwc.gov.au/documents/awards/pay-database/map-penalty-export-2026.xlsx` (a HEAD request, tested once) returned `HTTP/2 403` from Cloudflare (`server: cloudflare`, `cf-ray: a6b5d2083bca937e-MEL`).
**Updated 2026-12-25: settled by decision 48** (rates fetched once through the MAPD API, published under CC BY 4.0 with attribution, in a fresh public repo, decision 47).
**Follow-up:** Before the repo is made public, either get FWC permission, or fetch rates via the MAPD API in CI. Then remove the derived files from git history, or publish a fresh repo. Resolve before stage 7. The derived files include `data/synthetic/` and `evals/heldout/` (added 2026-12-19): every payslip and expected answer there carries MAPD rates, so both folders must be removed from git history too before the repo goes public. The same applies to `docs/samples/` (added 2026-12-19, stage 5b): its rendered documents print MAPD rates.

## 24. "Can't check" design choices made in stage 3d
**Date:** 2026-12-18
**Decisions:**
- **No `unsupported_employee` reason.** Juniors, apprentices and other classifications cannot be entered: `EmploymentType` and `Level` only accept adult values, so such input is rejected as invalid, not reported as "can't check".
- **The first full pay period start must be in July** (decision 20), and in the same year as the shift's July dates. Anything else is rejected as invalid input.
- **New reason `no_rate_for_employee_day`.** If rates are loaded for a date but the rate for this employment type, level and day kind is missing, the shift is "can't check", naming all four. The engine never crashes or guesses on a missing rate. The rate book's load-time checks should make this impossible with real data, so this is a second line of defence.
**Design:** `docs/design/rules-engine.md` section 8.

## 25. Minimum payments are "can't check" in version 1
**Date:** 2026-12-18
**Decision:** A casual shift under 2 hours (cl. 11.3), or public holiday work under the cl. 24.4 minimum (4 hours full-time or part-time, cl. 24.4(a); 2 hours casual, cl. 24.4(b)), returns "can't check" with the new code `minimum_payment_unresolved`. The message names the clause that applies, says the employee must be paid for at least that minimum, and says the engine does not yet work out the top-up because the award leaves its rate, additions and timing open. When both clauses apply (a casual working under 2 hours on a public holiday), there is one reason naming both. For cl. 24.4, the time that counts is the time worked on public holiday segments, so a shift that runs off a public holiday onto an ordinary day is "can't check" if less than the minimum falls on the holiday. Cl. 24.4(c) counts hours immediately before or after a part-day public holiday, in one continuous shift, toward the minimum. The award says this only for part-day holidays, so for full-day holidays it is open whether adjacent hours count. Version 1 counts only time on the holiday, because the stricter reading can only produce more 'can't check' results, never a wrong 'correct'.
**Tests:** `test_public_holiday_minimum_counts_time_on_the_holiday` in `tests/rules/test_engine.py` was written after the code, so it was never seen failing first. The other decision 25 tests were written first and failed before the code existed.
**Why:** The award requires the minimum to be paid (cl. 11.3: "must be engaged and paid for at least 2 consecutive hours of work"; cl. 24.4: "entitled to be paid for a minimum of … hours' work"), but doesn't say how the unworked time is paid. Open questions (`docs/design/synthetic-data.md` section 11.4):
1. At what rate is the unworked top-up paid (casual loading, penalty rate, or base rate)?
2. Do late-night and early-morning additions apply to the top-up? (Decision 18 counts only time actually worked.)
3. Where in time does the top-up sit, and what if it would cross midnight, 06:00 or 22:00?
4. What is one "occasion" of attendance: does a split shift give two minimums, and does a meal break split an occasion?
5. How does cl. 11.3 interact with the public holiday minimum in cl. 24.4(b), and is the top-up paid at the public holiday rate?
6. Does the top-up count towards overtime thresholds (cl. 11.5: "time worked")?
7. Does cl. 11.3 apply if the employee chooses to leave early?
8. Do the part-time 3-hour (cl. 10.7(b)) and full-time 6-hour (cl. 15.1(a)) daily minimums create a top-up, or are they rostering rules only?
9. How would a top-up appear on a payslip, and how would the agent check it?
**Fixtures:** S22 (casual Level 2, 1 hour) changes from $36.80 to "can't check". The Fair Work Pay and Conditions Tool gave $36.80 for S22 because it priced only the hour entered.
**Design:** `docs/design/rules-engine.md` section 8.

## 26. Version 1 checks pay for the times worked, not rostering compliance
**Date:** 2026-12-18
**Decision:** The engine checks that the times worked were paid correctly. It does not check rostering rules: minimum daily hours (cl. 10.7(b), cl. 15.1(a)), maximum daily hours and other cl. 15.1 conditions, or meal and rest breaks (cl. 16.2). This is stated in every result's assumptions.
**Why:** These clauses are conditions on rosters and give no payment rule for a shorter day (unlike the minimum payments in decision 25). Checking them needs roster and break information a payslip doesn't show.
**Fixtures:** S01 and S09 (5-hour full-time days, below the cl. 15.1(a) minimum of 6) stay as pay fixtures.
**Design:** `docs/design/rules-engine.md` section 8; `ASSUMPTIONS` in `src/award_agent/rules/engine.py`.

## 27. Synthetic meal breaks use option B; no split shifts
**Date:** 2026-12-18
**Decision:** The synthetic data generator uses option B from `docs/design/synthetic-data.md` section 11.2: roster times are paid time only, and a shift of 5 hours or more is stored as two paid periods with a 30-minute unpaid meal break between them, placed so no extra paid break is due and outside 22:00–06:00. The generator makes no split shifts.
**Why:** Option A (only shifts under 5 hours) can't produce full-time cases, because cl. 15.1(a) requires at least 6 ordinary hours on a full-time day. Split shifts would bring in the split shift allowance (cl. 21.3), which the engine doesn't calculate, and would raise question 4 of decision 25.
**Design:** `docs/design/synthetic-data.md` sections 11.1 and 11.2.

## 28. A shift can carry one unpaid meal break
**Date:** 2026-12-19
**Decision:** `Shift` takes an optional `meal_break_start` and `meal_break_end` (both or neither, strictly inside the shift). The break's minutes are not worked and not paid: `split_shift` cuts them out, and `Shift.minutes` is the minutes worked (start to finish, less the break). One `check_shift` call prices the whole attendance. The engine still doesn't check where the break falls or how long it is (decision 26).
**Minimum payments:** Minimum payments (decision 25) are measured on paid minutes; an unpaid meal break doesn't count toward the minimum. Open: cl. 11.3 says '2 consecutive hours', so a short shift split by an unpaid break (for example 1 h + break + 1 h) may not meet it even with 2 paid hours. The generator never makes such a shift (breaks only on shifts of 5 hours or more); a real roster could, and the engine does not yet flag it.
**Why:** Option B (decision 27) first called `check_shift` once per paid period. But decision 25's minimum payments are checked per call, so a paid period shorter than the minimum made a valid shift "can't check": a casual 5-hour shift with its break after the first hour gives a 1-hour period (cl. 11.3); a part-time 6-hour public holiday shift split 3 + 3 gives two periods under 4 hours (cl. 24.4(a)). The real agent would hit the same problem with real rosters that show breaks. With the break inside one shift, minimums apply to the attendance (one "occasion", decision 25 question 4), and "per hour or part" additions (decision 18) count the minutes worked in each window once.
**Tests:** `tests/rules/test_meal_breaks.py`. Shifts without a break are unchanged: all fixtures still match.
**Design:** `docs/design/rules-engine.md` sections 4 and 9; `docs/design/synthetic-data.md` section 11.2.

## 29. Extraction returns text as printed; code parses it
**Date:** 2026-12-19
**Decision:** The extraction LLM returns two documents' fields (payslip, roster) as layer 1: every value is the text exactly as printed, with a status of `read`, `not_shown` or `unreadable`, and no best guess. Deterministic code parses layer 1 into layer 2, `ExtractedInputs`, which has the same fields as `agent_inputs(case)` (frozen models, `Decimal` money, minutes as integers). Parsers accept a fixed list of formats and reject anything else. Checks then compare each document with itself and flag mismatches; they never fix them.
**Why:** Converting "6:30 pm" to 18:30, "6.75" hours to 405 minutes or "$1,134.28" to a `Decimal` is conversion, and the LLM never calculates, converts or rounds (decision 3). Two layers also let the eval tell a misread (layer 1 against the rendering truth) from a misparse (layer 2 against `agent_inputs(case)`).
**Design:** `docs/design/extraction.md` sections 1, 3 and 4.

## 30. Extraction models and how one is chosen
**Date:** 2026-12-19
**Decision:** Develop extraction on `claude-opus-5-5` at low effort, in 20-case dev slices (about $2–4 a slice), not full runs. Run `claude-sonnet-5-5` and `claude-haiku-5-5` on the same 20 cases, and keep the cheapest model with zero invented values and zero missed underpayments. A full 200-case live run needs `--confirm-full-run`, and every live run prints its estimated cost before the first call.
**Why:** A misread rate or amount can hide an underpayment, the costliest failure, so the bar is set on those two counts, not on overall accuracy. Prices from https://platform.claude.com/docs/en/about-claude/pricing (read 2026-12-19): Opus 5.5 $4 / $20, Sonnet 5.5 $2 / $10, Haiku 5.5 $0.10 / $0.50 per million input / output tokens. At the design's estimate, a 200-case run costs $18–35 on Opus, $9–18 on Sonnet and under $1 on Haiku; the first slice replaces the estimate with measured tokens.
**Design:** `docs/design/extraction.md` sections 5.3 and 7.3.

## 31. Split casual loading lines add up exactly to the combined line
**Date:** 2026-12-19
**Decision:** In payslip layout C (a base-rate line plus a separate casual loading line), the renderer rounds the base line as usual and sets the loading line's amount to the combined line's amount minus the base amount. The loading line's printed rate is the full rate minus the base rate, both from the rate book (casual Level 1: $33.05 − $26.44 = $6.61), so the merged rate equals the `agent_inputs(case)` rate. Its label may say "Casual loading 25%" even when the rate isn't exactly 25% of the base, as for Introductory ($32.18 − $25.74 = $6.44). Extraction code merges the two by exact `Decimal` addition. Check C2 (hours × rate = amount) runs on the merged line, never on a loading line alone. A test proves that every layout C case, extracted perfectly and merged, equals `agent_inputs(case)` to the cent.
**Why:** If the two lines were rounded separately, their sum could differ by $0.01 from the single line in `agent_inputs(case)`, and a correct case would score as underpaid (synthetic design 4.3: no tolerance). The loading line's own hours × rate may then be a cent off its amount, which is why C2 skips it.
**Design:** `docs/design/extraction.md` sections 1.4, 2.1 and 4.

## 32. Rendering libraries: reportlab, pypdfium2 and Pillow
**Date:** 2026-12-19
**Decision:** Stage 5b draws PDFs with reportlab 5.1.3, turns them into page images with pypdfium2 5.15.2 (PDFium 159.0.8149.0), and makes the scan and photo effects with Pillow 13.0.0. All three were checked on PyPI on 2026-12-19 and added with `uv add`. The render manifest records the versions, because image bytes can change when a library changes.
**Why each:**
- **reportlab** (BSD): pure Python. Its `invariant` mode leaves out creation dates and random IDs, so the same truth always gives the same PDF bytes. It writes a real text layer from the built-in Helvetica and Courier fonts (no font files to ship), and its string widths give each field's box, which photos need for covering a field. Not chosen: fpdf2 2.9.0 (LGPL-3.0-only, and no documented byte-for-byte reproducible mode).
- **pypdfium2** (BSD-3-Clause / Apache-2.0): ships PDFium as binary wheels, so it needs no system install (unlike Poppler for pdf2image), has no Python dependencies, and its rendering is deterministic. The tests also use it to read the PDFs' text layers. Not chosen: PyMuPDF 2.3 (AGPL-3.0 or commercial; heavy dependencies).
- **Pillow** (MIT-CMU): greyscale, rotation, speckle, blur, the perspective transform and JPEG. It was already needed by reportlab.
**Randomness:** All image effects come from `random.Random` seeded from sha256(case_id + render seed). Two dev renders gave identical file hashes.
**Design:** `docs/design/extraction.md` sections 2 and 10.

## 33. Extraction libraries: PydanticAI (slim, Anthropic) and python-dotenv
**Date:** 2026-12-19
**Decision:** Stage 5c uses `pydantic-ai-slim[anthropic]` 2.82.0 for the two extraction agents, and `python-dotenv` 1.2.4 to read the API key. Both were checked on PyPI on 2026-12-19 and added with `uv add`. `pydantic-ai-slim` 2.82.0 (released 2026-12-16, MIT, Python ≥ 3.11) brings the `anthropic` SDK 2.23.0 (Apache-2.0); `python-dotenv` 1.2.4 (released 2026-10-01, BSD-3-Clause) has no dependencies.
**Why each:**
- **PydanticAI:** the layer 1 schemas are Pydantic models we already use, and PydanticAI validates the answer against them and retries once on failure. `FunctionModel` and `ALLOW_MODEL_REQUESTS = False` let every test run the real agent code with no API call. It reports tokens per run. The slim package with only the `anthropic` extra avoids every other provider's SDK.
- **python-dotenv:** `dotenv_values(".env")` returns a dict and leaves `os.environ` alone, so the key is never exported (design section 8). Only `extraction/settings.py` imports it (tested).
**Output mode:** `NativeOutput` (the API's JSON-schema structured output), set explicitly. Claude Opus 5.5 and Sonnet 5.5 reject the forced `tool_choice` that PydanticAI's tool output mode relies on (PydanticAI's Anthropic profile records this), and its profile lists all three models as supporting JSON-schema output. Still to confirm with one recorded live call per model before relying on it (design question 8).
**Side effects turned off:** PydanticAI prints a start-up banner and checks for updates over the network once a day. `award_agent.extraction` and `tests/conftest.py` set `PYDANTIC_AI_NO_BANNER` and `PYDANTIC_AI_NO_VERSION_CHECK` before importing it. These are flags, not secrets.
**Key handling:** `AnthropicProvider` falls back to an `ANTHROPIC_API_KEY` environment variable when no key is given. The code always passes the key from `.env`, so a key in the shell is never used.
**Design:** `docs/design/extraction.md` sections 5, 8 and 12.

## 34. Sonnet 5.5 is the extraction model
**Date:** 2026-12-20. Earlier on 2026-12-19, Haiku 5.5 was provisional after the offset-35 slice, confirmed after the hard slice, and set back to provisional after its full 200-case run.
**Decision:** Use `claude-sonnet-5-5` for extraction. Keep check C8 whatever the model.
**Why:** Decision 30 keeps the cheapest model with zero invented values and zero missed underpayments. On the full dev set only Sonnet met that bar:
- **Haiku** made row-alignment errors and invented values, and the checks can't be relied on to catch them. On DEV-0194 it moved the meal breaks onto the wrong shifts. C8 and C4 caught the case, but 2 of its 7 slipped breaks fit inside their wrong shifts, so no check sees those on their own. A roster with only such slips would give a wrong verdict.
- **Sonnet** had none of these errors.

| Full dev set, 200 cases | Sonnet 5.5 | Haiku 5.5 |
|---|---|---|
| Layer 1 accuracy (12,524 fields) | 100% | 99.83% |
| Layer 2 accuracy (9,718 fields) | 100% | 99.75% |
| Inventions, layer 1 / layer 2 | 0 / 0 | 6 / 4 |
| Wrong abstentions, layer 1 / layer 2 | 0 / 0 | 4 / 7 |
| Right abstentions on the 96 gaps (layer 1) | 96 | 94 |
| Covered fields marked `not_shown`, not `unreadable` | 1 of 32 (DEV-0121) | 7 of 32 |
| Check flags | 0 | 2, both true (DEV-0013 C6; DEV-0194 C4 and C8) |
| Verdicts matched | 200 of 200 | 198 of 200 (2 needs_confirmation from caught misreads) |
| Missed underpayments, false alarms, wrong amounts | 0, 0, 0 | 0, 0, 0 |
| Cost a case (fresh calls) | $0.032 | $0.0017 |
| Latency per case p50 / p95 | 5.3 s / 8.2 s | 4.6 s / 7.6 s |

Sonnet costs about 19 times as much as Haiku, about $6.40 for the full dev set against $0.35, and is about 0.7 s slower at p50. That is the price of no inventions.
**C8 stays:** it catches a break moved onto the wrong row even when the roster prints no hours. A stronger model makes that rarer, but doesn't make it impossible.
**Limit of this evidence:** Sonnet was perfect on all 200 synthetic cases, so the synthetic documents can't show where it fails. Harder documents belong to the Break-it phase, which should test this choice again.

**History:**
**The two slices:** on these, Haiku tied with Sonnet and Opus. Decision 30 keeps the cheapest model with zero invented values and zero missed underpayments, and all three models met that bar on both slices:
- **Offset 35** (20 cases, DEV-0036 to DEV-0055; 9 PDFs, 6 photos, 5 scans; 12 gaps, 2 in needed fields, both left off the page):
  - all three models at 100% of layer 2;
  - all three at 100% of layer 1, once dash variants count as the same character (decision 35);
  - all 12 gaps abstained correctly, with no inventions;
  - 20 of 20 verdicts.
- **Hard slice** (15 cases picked with `--case-ids`; 8 photos and 7 scans):
  - 12 cases on payslip layout C, 9 of them with a split loading line, all merged correctly;
  - all 3 dev cases with glare over a needed field (DEV-0117, DEV-0171, DEV-0177);
  - all three models at 100% of both layers, with all 10 gaps abstained correctly and no inventions;
  - 15 of 15 verdicts, including needs_confirmation for each covered needed field.
- **Both slices:** zero inventions, zero missed underpayments and zero false alarms for every model.

| Model | Cost a case (hard slice) | Cost a case (offset 35) | Latency p50 / p95 (hard slice) |
|---|---|---|---|
| Haiku 5.5 | $0.0018 | $0.0017 | 4.3 s / 6.5 s |
| Sonnet 5.5 | $0.033 | $0.031 | 4.7 s / 8.6 s |
| Opus 5.5 | $0.067 | $0.063 | 5.8 s / 10.9 s |

Haiku is about 37 times cheaper than Opus per case, and the fastest.
**One weakness:** on DEV-0171 Haiku marked the glare-covered gross `not_shown` ("not on the page") where Sonnet and Opus said `unreadable`. Both count as abstaining, so the outcome is the same, needs_confirmation. But the reason the user would see is wrong: "no gross printed" instead of "gross unreadable".
**Limit of this evidence:** the synthetic documents don't separate the models: all three were perfect on both slices. The dev set has only 3 covered needed fields, too few to measure a rate. Harder documents belong to the Break-it phase, which should test this choice again.
**The full dev run** (200 cases, Haiku only; 330 calls, the other 70 from the cache; $0.29; p50 4.6 s, p95 7.6 s):
- **Scores:** layer 1 99.83%, layer 2 99.75%.
- **Verdicts:** 198 matched; 0 missed underpayments, 0 false alarms, 0 wrong amounts.
- **DEV-0194 (photo):** the meal breaks were put on the wrong rows, each one shifted up a shift. That gave **4 layer 2 inventions**, breaks on shifts that had none. C4 caught it only because roster layout A prints per-shift hours.
- **DEV-0013 (photo):** the pay-line labels slid one row down, and a fourth line was added; C6 caught it.
- **Outcome of both:** needs_confirmation, so the checks caught both row-shift misreads, but only C4 and C6 did. On roster layouts B and C, which print no hours, the DEV-0194 misread would have passed every check, and the verdict would have been computed from the wrong worked time.
- **DEV-0015 and DEV-0160 (scans):** a roster classification left off on purpose was returned as "Staff". These are layer 1 inventions with no effect.
- **Covered fields:** 7 of 32 were marked `not_shown` instead of `unreadable`, all on photos. The outcome is the same but the reason is wrong (as on DEV-0171).

**Follow-up (2026-12-20):**
- **Sonnet and Opus on the same four cases** (DEV-0013, DEV-0015, DEV-0160, DEV-0194): both got every field on both layers right, with no inventions. They read the labels and breaks on the right rows and marked the missing classifications `not_shown`. So the errors are Haiku's. Cost: Sonnet $0.13, Opus $0.28.
- **Check C8** (each meal break lies inside its own shift; blocking) was added. On the saved Haiku recordings, rescored offline, C8 on its own catches DEV-0194 (3 of its 7 breaks fall outside their shift) and flags nothing else. So the DEV-0194 misread no longer depends on the roster printing hours. Breaks that slip onto a shift and still fit inside it (2 of the 7 on DEV-0194) are still invisible to every check.

**Runs:**
- **full dev set:** `evals/runs/extraction/20261219T131215336199Z-claude-sonnet-5-5` (Sonnet) and `…124520935269Z-claude-haiku-5-5` (Haiku);
- **the four Haiku error cases:** `…130258546809Z-claude-sonnet-5-5` and `…130321571652Z-claude-opus-5-5`;
- **offset 35:** `evals/runs/extraction/20261219T121735040589Z-claude-opus-5-5`, `…122557459794Z-claude-sonnet-5-5`, `…122757368337Z-claude-haiku-5-5`;
- **hard slice:** `…123701610099Z-claude-haiku-5-5`, `…123809189265Z-claude-sonnet-5-5`, `…123925254535Z-claude-opus-5-5`.

## 35. Layer 1 scoring treats dash variants as the same character
**Date:** 2026-12-19
**Decision:** When layer 1 compares what the model read with the printed text, an en dash (–), an em dash (—) and a hyphen (-) count as the same character. Everything else must still match exactly, apart from runs of whitespace (as before).
**Why:** Dashes are typographic, not a different value. In the model comparison every layer 1 miss (Opus 2, Sonnet 3, Haiku 4) was a roster classification like `Full-time – L6` copied as `Full-time - L6`. The two parse to the same employment type and level, so they never changed layer 2 or a verdict; counting them as misreads only hid real errors among them. Rescored under this rule, all three models get 100% of layer 1 on that slice.
**Not changed:** the prompt still asks for exact copies, and layer 2 still parses what the model returned. A dropped or added dash is still a difference.
**Code:** `score._same_text`; tests in `tests/extraction/test_score_text.py`. The committed run summaries keep the scores they were written with.


## 36. Version 1 is a fixed workflow, not a free agent
**Date:** 2026-12-22
**Decision:** The end-to-end agent is a fixed pipeline run by code: documents → extraction → parse → checks C1–C8 → questions to the user → engine → verdict → explanation (`docs/design/agent.md` section 1).
- The LLM only extracts (step 1) and explains (step 7).
- No LLM has tools. None chooses what runs next, when to ask the user, or when to stop.
- The LLM never does pay maths, never supplies a rate, and never decides or changes a verdict.
- Document text is data: the extraction agent has no tools, and the explanation LLM sees no document text except quoted line labels.
- One prompt-injection test shows this: a test-only case outside the dev set, recorded once live on Sonnet and replayed in CI (section 4).
**Why:** A pay check must be predictable and testable. The same inputs must give the same verdict, each step must be testable on its own and replayable from recordings, and no model choice may skip a check or change a rate. This follows the principle of using the simplest pattern that works.
**Later:** A more autonomous agent loop is a version 2 experiment (stage 11), measured on the same evals. It replaces the pipeline only if it is at least as good on missed underpayments, false alarms and exact amounts.

## 37. Explanations are grounded in the engine result, with a template fallback
**Date:** 2026-12-22
**Decision:**
- **What the LLM writes from:** the explanation body is written by `claude-sonnet-5-5` at low effort, from a structured result built by code (`docs/design/agent.md` section 3). Code writes the headline that states the verdict.
- **The grounding check (code):** every amount, hour figure, count, percentage, date, time and clause in the text must be in that result. Every required item must be present, such as the underpayment and each underpaid line's amounts. Nothing may contradict the headline.
- **When it fails:** the text is rejected and retried once with the failures listed. If the retry fails too, a deterministic template explanation is used, and the fallback is logged and counted.
- **Clause references** come only from a committed `data/award_clauses.csv`: the MAPD clause fields, plus the award clauses in decisions 19, 20 and 25. Each short quote is checked against the award PDF in a test that skips without raw data. Decision 23's caution about publishing applies to that file.
**Why:** The LLM must never be the source of a number or a clause. A check in code makes that testable, and the template means the user never sees an unchecked text.

## 38. Questions to the user are code templates; answers are parsed by code
**Date:** 2026-12-22
**Decision:**
- **Every reason gets fixed wording.** Each needs-confirmation reason (a needed field not read, a blocking check failed) and each can't-check reason has a fixed question or statement, filled by code (`docs/design/agent.md` section 2). The LLM doesn't phrase questions in version 1.
- **"Not shown", "unreadable" and "unparseable" are different messages.** `verdict.missing_needed` must return each field's state.
- **Engine reasons:** the user sees agent wording keyed by the reason code; the engine's own messages, which cite decision numbers, stay in the logs.
  - `rate_change_pay_period` asks for the first full pay period start.
  - `no_rates_for_date` asks the user to confirm the date once.
  - The other engine reasons are explained, not asked.
- **Answers:** code parses each answer with the layer 2 parsers and re-asks with an example if it doesn't parse. The value is stored as `user_supplied` beside the value that was read, and the whole run is repeated, with at most 3 rounds.
- **In evals, a simulated user answers.** It sees only `agent_inputs(case)` and answers the first full pay period question with "I don't know". A small scripted set covers the answer path, and a second persona answers "don't know" to everything.
**Why:** The wording must be exactly accurate (DEV-0121 showed a covered field reported as "not shown"), templates can be tested to the character, and an LLM reading a free-text answer as a value would be converting, which decision 29 rules out.

## 39. The baseline: a fair one-prompt test, a lean run matrix, and a $25 budget
**Date:** 2026-12-22
**Decision:**
- **The baseline** is one LLM call per case, with no tools and high effort with adaptive thinking (`docs/design/agent.md` section 5).
  - It gets the same rendered documents as the agent, and the same scope rules and public holidays.
  - It can answer `cant_check` or `need_information`, and gets one follow-up round with the simulated user's answers.
  - It is scored on the same metrics from the same answer key.
- **Variants:**
  - **A:** the documents only.
  - **B:** the documents plus the Fair Work Ombudsman pay guide for MA000119 from 1 July 2026. The guide is a source for the baseline only, never for the engine.
- **The lean matrix:**
  - **Headline:** variant B on `claude-opus-5-5`, on a fixed 60-case stratified dev subset. The pay guide is prompt-cached (1 hour), and the calls go through the Batch API. Anthropic's pricing page, read 2026-12-22, confirms that batch and caching discounts combine.
  - **Variant A** on `claude-sonnet-5-5`, on 30 of those 60, by batch.
  - **No Sonnet variant B.**
  - **Baseline latency** is measured on 5 normal calls, which also write the cache.
  - **Batches go in chunks, the first of 5 cases.** If fewer than 80% of a chunk's requests read the guide from the cache, the run stops.
  - **The agent** runs on all 200 dev cases, with extraction cached.
- **Budget:** stage 6's live runs on the dev set must together cost under **$25**. Before each live run, the estimated cost and the running total spent are shown against the budget.
  - **Held-out runs aren't covered.** They happen once, at version 1, under a separate budget the user sets then.
  - **Cuts agreed 2026-12-22:** (a) the agent's 200-case dev run goes through the Batch API, with agent latency taken from the 40 normal calls of prompt development; (b) the judge isn't re-run unless its prompt, rubric or model changes.
  - **Cut c declined:** the headline subset stays at 60 cases.
  - **Estimates with cuts a and b** (`docs/design/agent.md` section 6.2): low $7.49, central $14.02, high $22.50. All three fit, the high one with $2.50 to spare.
  - **Safeguards:** the 5 normal Opus calls run first, and the plan is recomputed from their real token counts. Then the batch goes in chunks of 5 cases, and the run stops if fewer than 80% of a chunk's requests read the pay guide from the cache.
  - **Stop rule:** if the measured Opus batch cost is above about $0.22 a case (about 19,000 output tokens), the run stops after the 5 normal calls and asks.
  - **Two rules settled in the stage 6c build (2026-12-22):**
    - **The $0.22 rule** applies to every Opus call. A batch call is judged by its actual cost. A normal call is judged by its batch-equivalent cost: its tokens priced as a batch call, with all cache tokens priced as batch cache reads. Otherwise the first normal call's one-off 1-hour cache write (about $0.69 for the guide) would always trip the rule, and that write isn't what the rule is about.
    - **A cache hit** is a request that reads at least 90% of the cached prefix, as measured on the first normal call's cache tokens. The 80% rule counts the share of a chunk's requests that are hits.
    - Both are in `src/award_agent/evals/batching.py` (`batch_equivalent_cost`, `HIT_SHARE`).
  - **Update 2026-12-24: the per-case rules are scaled to each model's prices.** Sonnet 5.5's prices are half Opus 5.5's on every token kind (`data/anthropic_prices.csv`), so the same token counts trip the rules at half the dollars: the $0.22 rule (batch-equivalent cost) is $0.11 on Sonnet, and the `--no-batch` cache-miss stop ($0.25 as sent on Opus) is $0.125 on Sonnet, where a call reading the guide costs about $0.03 to $0.08 and a miss about $0.47. Before this the $0.22 rule applied to Opus only, so variant A on Sonnet had no per-case rule. `max_call_cost` and `max_sent_after_first` in `src/award_agent/evals/batching.py`.
  - **Update 2026-12-24: the rest of variant B goes by sequential normal calls.**
    - **What happened:** the first step (run `20261223T024735457492Z`) sent 5 normal calls: the first wrote the guide to the 1-hour cache ($0.96), the other 4 read it ($0.06 to $0.10 each). The second run (`20261223T025034649232Z`) sent 5 more normal calls, all reading the cache ($0.07 to $0.15 a case), then batch chunk 1 of 5. In that chunk 1 of 5 batched requests (DEV-0004) missed the shared cache and paid a fresh 1-hour write of 109,896 tokens: $0.47 at batch prices, against $0.03 to $0.05 for the 4 that read it. That tripped the $0.22 rule, which stopped the run as designed. Batched requests aren't guaranteed to land where the cache was written, so a miss can happen on any request, and at about $0.46 a time it costs more than the batch discount saves.
    - **Decision:** the remaining 45 cases of the 60 go as normal calls, one at a time (`scripts/run_baseline.py --no-batch`, variant B only), still skipping recorded cases. Safeguards: the run's first call may write the cache; any later call costing more than $0.25 as sent stops the run (it missed the cache: a read costs $0.06 to $0.15, a fresh write about $0.90); the $0.22 rule stays on batch-equivalent cost; the budget check stays; the cache-hit share is printed after every call. Its estimate is worked out from the measured normal calls (the write case plus 44 read cases).
    - **Latency:** these are normal calls, so their latency is recorded and counted, as for the agent.
    - **How each case was sent, for the write-up:** normal calls: DEV-0014, DEV-0032, DEV-0036, DEV-0040, DEV-0057 (first step), DEV-0091, DEV-0097 (with a follow-up), DEV-0105, DEV-0110, DEV-0132, and the remaining 45. By batch: DEV-0004 (missed the cache), DEV-0007, DEV-0011, DEV-0013, DEV-0016. All 15 sent so far are recorded and in the ledger (16 rows, $2.38). The same prompt and model in both modes, so the answers are comparable; only cost and latency differ, and batch latency is left out of the metrics (design 5.2).
  - **Update 2026-12-24: the judge is dropped (decision 46).** Plan row 4 (the judge, 60 explanations) is not run. The baseline's explanations are compared with the agent's by the ungrounded-number count and its split only (`scripts/split_ungrounded.py`).
  - **Variant A ran 2026-12-24** (run `20261224T031444226831Z`, by batch, 6 chunks of 5, 36 calls, $0.75; estimate from baseline B's tokens $0.20 / $0.45 / $0.70, the run header's $0.60 / $1.44 / $2.61). It went over the first estimate's high because Sonnet wrote 1.7 times Opus's output tokens on the same 30 cases (89,625 against 52,512) and asked 6 follow-ups to Opus's 1. No call came near the $0.11 rule (the dearest $0.033). Stage 6's dev-set runs are finished: $10.13 of $25 (426 ledger rows).
**Prices:** the cache prices were added to `data/anthropic_prices.csv`, with their source in `data/SOURCES.md`.
**Why:** The comparison must be fair, not a strawman: the same inputs and rules, and the same official rates a careful person would use. The lean matrix keeps the headline on the strongest model within a small budget.

## 40. Explanation quality is judged by Sonnet and checked against human labels
**Date:** 2026-12-22
**Superseded for version 1 by decision 46 (2026-12-24):** the judge and the 40 hand labels aren't used in version 1; they are future work. The code and tests below stay.
**Decision:**
- **The judge:** `claude-sonnet-5-5` at medium effort scores explanations pass or fail on five criteria: complete, correct, clear, cites, no extra claims (`docs/design/agent.md` section 6.1).
- **The sample:** 60 explanations, the agent's and the headline baseline's for the same 30 dev cases.
- **Checked against people:** the user labels 40 of the 60 by hand (20 of each) in `evals/labels/explanations.jsonl`.
  - The judge is trusted on a criterion only where it agrees with the human labels on at least 85% of explanations. Otherwise that criterion is reported from the human labels only.
  - The check is repeated whenever the judge prompt, rubric or model changes.
- **Not in CI:** the judge doesn't run there.
**Why:** A judge scales the quality check, but only if it agrees with a person. It is the same model as the writer, so it may favour that model's style; the human check guards against that.
**Updated 2026-12-22 (stage 6c build):**
- **Six criteria, not five.** The sixth is **right place**: every number and clause is used for the right thing. For example, an amount paid must not be described as the amount owed, and a cited clause must be about the claim it is attached to.
  - It covers what the grounding check can't see: that check only knows a number appears somewhere in the result.
  - It fails if the judge fails it, or if a code check (`role_violations` in `src/award_agent/evals/judge.py`) finds an amount next to a paid, minimum or owed cue that the result gives no such value for.
- **The labels are a CSV, not jsonl:** `evals/labels/explanations.csv`, with one blank pass/fail column per criterion and a notes column.
  - The writer (agent or baseline) is in a separate key file, `evals/labels/explanations-key.csv`, and the rows are shuffled, so the labels aren't swayed by knowing the writer.
  - The judge doesn't see the writer either.
  - A CSV that already has labels is never overwritten.
- **The 40:** the agent's and the baseline's explanations for the same 20 cases. Cases whose agent explanation used the template fallback come first. The rest are taken round-robin over (outcome, format), in a seeded order.

## 41. CI replays the evals and fails on these thresholds
**Date:** 2026-12-22
**Decision:** CI makes no API calls (`docs/design/agent.md` section 7).
- **Replay:** it renders the dev documents and replays the recorded extraction, explanation and baseline responses. It runs the simulated user, the engine, the verdict and the grounding check for real, and reports the metrics table.
- **CI fails on:**
  - any missed underpayment;
  - any false alarm;
  - any grounding failure after the retry;
  - any recording whose prompt or schema version doesn't match the code;
  - verdict accuracy below the last recorded run.
- **Nothing judged fails CI.**
- **Live runs** use separate commands (`scripts/run_agent_eval.py`, `scripts/run_baseline.py`), never pytest. They follow the CLAUDE.md rule and have the same cost guards as `scripts/run_extraction.py`.
**Why:** The thresholds that matter most to a worker (never miss an underpayment, never raise a false alarm, never show an unchecked number) are checked on every push at no cost. A stale recording fails, rather than being re-recorded silently.

## 42. The held-out set is used once, at version 1
**Date:** 2026-12-22
**Decision:**
- **When:** the held-out set (50 cases) is run once, at version 1, after the dev metrics are final and the prompts frozen.
- **What runs:** the agent on all 50 and the headline baseline, variant B on `claude-opus-5-5`, on all 50, in the same session, with `--heldout`.
- **Budget:** separate from stage 6's $25 (decision 39). The user sets it at version 1.
- **The log:** the run adds one row to `evals/heldout/RUNS.md`. The row holds: date, git commit, prompt and schema versions, models and effort, the section 6 metrics for both, cost, latency and case count.
- **Afterwards:** any later held-out run needs a new decision.
**Why:** A held-out set measures unseen data only once. Each further run leaks it into tuning.

## 43. Batch calls go through PydanticAI's BatchModelRequests
**Date:** 2026-12-22
**Decision:**
- **What:** live batch calls (the baseline, and the agent's explanations with `--batch`) use PydanticAI's `BatchModelRequests` capability (`pydantic_ai.capabilities`, pydantic-ai-slim 2.82.0). Each chunk's requests are passed to `Agent.run(..., capabilities=[...])`, and PydanticAI sends them through the Anthropic Message Batches API.
- **Not chosen:** calling the Anthropic SDK's batch endpoint directly.
**Why:**
- **One code path:** normal and batch calls use the same agent, prompt, `NativeOutput` schema, retry and recording. A batch result is the same as a normal one, so the replay, the scoring and the spend tracker need no batch-only code.
- **Usage includes the cache tokens:** PydanticAI's usage reports cache reads and the 1-hour writes, so the 80% cache rule and the ledger work the same way for both.
- **No new dependency:** decision 33's libraries are enough.
- **The cost:** batch timing measures the queue, not the model, so batch calls' latency is left out of the metrics (design 5.2).

## 44. Monthly pay periods are "can't check" in version 1
**Date:** 2026-12-23
**Decision:**
- **What:** a payslip whose dates make a monthly pay period is "can't check" with its own reason, `monthly_pay_period`, never a C3 failure. A month is a calendar month (1 to 31 December) or a day to the day before it in the next month (20 November to 19 December). C3 still fails a period that is neither weekly, fortnightly nor monthly, and monthly dates with a printed weekly or fortnightly frequency (the two disagree).
- **The reason's text:** monthly pay periods are allowed by agreement under award cl. 19.1, version 1 doesn't check them, and it checks weekly and fortnightly periods. Nothing is asked. Its next step: "The Fair Work Ombudsman can help with a monthly pay period."
- **Where:** `monthly_period` in `extraction/checks.py`, used by C3, by `verdict_from_extracted` (V_extracted) and by the agent's `evaluate`, after the needed fields and blocking checks. The code is in `CantCheckCode` but is set for the whole pay period, never by `check_shift`.
- **Clause:** cl. 19.1 added to `data/award_clauses.csv` (page 29, checked against the PDF on 2026-12-23).
- **Not done:** a printed "Monthly" frequency doesn't parse (frequency is weekly or fortnightly), so it is unparseable; frequency is not a needed field, so it asks nothing.
**Why:** cl. 19.1: "The employer may determine the pay period of an employee as being either weekly or fortnightly. However, the employer and an individual employee may agree to a monthly pay period." Before this, C3 told the user a valid monthly payslip had wrong dates. No dev case has a monthly period (all are weekly or fortnightly), so no verdict changes.

## 45. The rate-change date comes from the payslip's own pay period
**Date:** 2026-12-24
**Decision:**
- **The rule:** for a weekly or fortnightly pay period with July days, the payslip's period dates settle when the new rates start:
  - it starts on or after 1 July and its length matches the frequency (7 or 14 days; the length alone if no frequency is printed): new rates apply to every shift in it, and nothing is asked;
  - it starts before 1 July and has July shifts: those shifts are can't check, "no rates loaded for this date" (last year's rates aren't loaded, decision 16).
- **Asked only** when the period dates are missing or unreadable: the user is asked for them (as for any needed field), and the rule then applies to the dates given. The question about the first full pay period (decision 20) is left only for dates that don't make a weekly or fortnightly period, which check C3 flags first.
- **Where:** `first_full_from_period` in `src/award_agent/rate_change.py`; used by the agent's `evaluate` and by V_extracted (`extracted_first_full`), by V_true (`inputs_first_full`) and by the generator when it prices a roster (`RosterShift.to_shift`). A date the user gave is used first. The engine is unchanged.
- **The generator** (version 0.2.0): decision 20's can't-check slot (pay periods starting 6, 13 or 20 July 2026) is now a correct case with the tag `rate_change:period_from_1_july`, in the same place, so the seeded draws don't move. Regenerating the dev set (seed 20261218) changed only the answer key of the 7 cases in that slot (DEV-0005, 0028, 0049, 0137, 0148, 0173, 0200: can't check to correct); their payslips, rosters and pay periods are unchanged, and the other 193 files changed only in `generator_version`. The dev mix is now 77 correct, 110 underpaid, 13 can't check.
- **The held-out set** must be regenerated by the user, with their own seed, before the version 1 run (`docs/design/synthetic-data.md` section 15).
**Why:** the pay guide (MA000119, 1 July 2026, page 1): "When do the rates in the pay guide apply from? The first full pay period starting on or after 01 July 2026." A pay period that itself starts on or after 1 July is a full pay period starting on or after 1 July, so the first one can't be later than it; one that starts before 1 July isn't, so the first one is a later period. Decision 20 is right for the engine alone, which is given one shift and no pay period, so it can't know which side of the rate change a July shift falls on. The agent and the answer key have the pay period, so asking the user was a question the payslip had already answered. The Opus baseline (decision 39) reasoned this way on DEV-0049 and DEV-0173 and was scored wrong for it.
**Not covered:** an irregular cycle (a period that doesn't follow the last one with no gap) doesn't change the result, because only the side of the period start that a July shift falls on matters.
**Tested by unit tests only:** the "period starts before 1 July" path (its July shifts can't check, no rates loaded) has no dev case: the dev set's July pay periods all start on 6, 13 or 20 July. It is covered by `tests/agent/test_rate_change_from_period.py` (the helper, the agent's `evaluate` and V_extracted).
**The scripted simulated user is retired (2026-12-24):** decision 45 means it is never asked anything (the period dates settle the rate change), so its runs are the main user's. Its 7 recordings are archived in `evals/runs/agent/20261223T015717461430Z-agent-claude-sonnet-5-5/recordings/` and weren't re-recorded.

## 46. Version 1 reports explanation quality through the code checks only
**Date:** 2026-12-24
**Decision:**
- **What version 1 reports:** explanation quality through the code checks that every explanation must pass before it is shown (`check_grounding` in `src/award_agent/agent/grounding.py`):
  - grounding: every number, date and clause is in the result;
  - the required items;
  - contradictions with the outcome;
  - the code-written parts sentence, word for word;
  - next steps only from the result (no advice of its own).
- **The result on the dev set:** all 200 dev explanations pass, 198 on the first attempt and 2 on the retry (DEV-0031, DEV-0035), with 0 template fallbacks.
- **Dropped:** the LLM judge (decision 40) and the 40 hand labels. An LLM judge can't be relied on without human validation, and the labels were never picked or done (`evals/labels/` doesn't exist; the judge never ran, so no ledger row). Both are listed as future work.
- **The role check is not among them.** `role_violations` (`src/award_agent/evals/judge.py`) was built as the code half of the judge's "right place" criterion, and it never gated an explanation. Run over the 200 recorded explanations on 2026-12-24, it flags 50 of them (88 sentences).
  - On reading them, they are the check's own misses, not misstated amounts. The pattern is a sentence with two cues, such as "I worked out $1,032.19 was due, and $996.01 was paid": "was paid" and "paid gross" aren't paid cues, and "no difference" marks every amount in its clause as owed.
  - It goes to future work with the judge, to be fixed and validated against hand labels before it is reported.
- **Kept:** the judge and labelling code and tests (`judge.py`, `judge_run.py`, `labels.py`, `labels_run.py`, `scripts/run_judge.py`, `scripts/label_explanations.py`), marked in `docs/design/agent.md` as not used in version 1.
- **Amends** decisions 39 (plan row 4 isn't run) and 40 (superseded for version 1).
**Why:** a judge only measures quality once it has been shown to agree with a person, and the agreement check (decision 40) needs the hand labels. Without them, a judged score would be a number nobody has validated. The code checks are deterministic, run in CI on every replay, and are the ones that decide what a user would see.

## 47. Version 1's app, held-out run and stage 7 budget
**Date:** 2026-12-25
**Decision:** the stage 7 design (`docs/design/app.md`) is approved, with these answers:
- **The held-out run:** the agent and baseline B (`claude-opus-5-5`, `--no-batch`) on all 50 cases, in one session, from one clean commit. Baseline A and the judge don't run. It needs a `--heldout` option built first (stage 7a). The user regenerates `evals/heldout/` with their own seed before it (decision 45).
- **The app:** a FastAPI backend wrapping the existing flow, and a Streamlit front end.
  - The backend listens on `127.0.0.1` only and holds the API key, the caps and the rate limit.
  - Question rounds go through `PausingUser`: the backend re-runs the deterministic steps 3 to 6 from layer 2 with the replies so far, and makes one explanation call after the last round.
- **Demo mode** is open to anyone: five dev cases replayed from the committed recordings, with no API calls.
- **Live mode** sits behind a shared access code at first. The backend enforces:
  - **the caps:** $2.00 a day (reserve $0.10 before the calls, settle to measured usage), and $10.00 a month in total, both kept on a persistent volume;
  - **the rate limit:** 3 checks an hour and 6 a day per visitor, and 2 at once overall.
  - A separate Anthropic workspace and key, created by the user with a $10 spend limit, is the backstop outside the code.
- **Privacy:**
  - Uploads are held in memory only, and their bytes are dropped once extraction returns.
  - Sessions end when the result is returned, or 15 minutes after their last request.
  - Logs carry no document content, values, replies, explanation or IP.
  - Streamlit's uploader is replaced by a plain upload form posting straight to the backend if it writes to disk.
  - The notice quotes Anthropic's API retention terms with a link (design 3.3). Its wording is shown to the user before it is final.
  - The Pay and Conditions Tool link is https://calculate.fairwork.gov.au (short link fairwork.gov.au/pact), as given by the user.
- **Hosting:** Fly.io in Sydney (`syd`), one 1 GB machine scaling to zero, plus a 1 GB volume.
  - **Subject to the Sydney price.** Fly's pages don't publish it (checked 2026-12-25: the regional table lists iad, lhr, fra, sjc, sin and nrt only), so it is read from the Fly dashboard or CLI before deploying.
  - If it's well above the dearest listed multiplier (Tokyo, 1.308, about $8.76 a month for 1 GB), the choice comes back to the user.
- **Publishing:** a fresh public repo; this private repo stays as the record. The held-out set may be published after its one run.
- **The stage 7 budget:** $17.00 for API calls, separate from stage 6's closed $25: $15.00 for the held-out run (estimate $5.21 / $7.32 / $12.33) and $2.00 for live smoke tests. Public live-mode spend is outside it, under the $10 monthly ceiling.
- **New dependencies** (FastAPI, Uvicorn, Streamlit) are added with `uv add` when their step is built, and their versions recorded here then.
**Why:** the backend is the only place the key and the caps can't be bypassed. Re-running the deterministic steps keeps the flow's logic unchanged and testable against the 200 dev cases. Sydney is the only Australian region among the three hosts checked.

## 48. Rates for the public repo come from the MAPD API, published under CC BY 4.0 with attribution
**Date:** 2026-12-25
**Background:** decision 23 kept everything derived from the MAPD website downloads private, because the Commission's copyright page allows reuse "in unaltered form only" for personal, non-commercial or internal use. The Commission replied to a query on 2026-12-25 but gave no legal interpretation; our reading of the Terms of Use follows.
**What the Terms of Use say** (https://developer.fwc.gov.au/terms-of-use, last updated 13 February 2023):
- Clause 2: "The information and materials we make available via the MAPD API are licensed under a Creative Commons Attribution 4.0 International License", and an express term of the agreement prevails over an inconsistent term of that licence.
- Clause 1.2: "You may not: (i) modify, reverse engineer, disassemble, decompile or otherwise attempt to access or determine the source code of the MAPD API", and it goes on to bar copying, redistributing, linking to, framing or mirroring the API itself.
- Clause 3.3: "You must not use any information or materials made available via the MAPD API in any way that implies endorsement" by the Commission.
- Clause 5.2: "Data made available via the MAPD API must be read in conjunction with the provisions in the modern award." The award prevails if they are inconsistent.
- Clause 6: "If you re-supply (including by republishing, reproducing, redistributing or sharing, in whole or in part)" the information, you indemnify the Commission against a third party's claim arising from it.
**Our reading (not legal advice):**
- The rates obtained through the API are CC BY 4.0 under clause 2.
- Clause 1.2 is about the API itself (its code, copying, mirroring), not the information.
- Clause 6 is an indemnity if a resupply leads to a third-party claim, not a bar on resupply.
- The Terms don't cover the website downloads (`data/raw/`), so those stay under decision 23.
**Decision:**
- **One fetch through the API.** Before publishing, the user registers for API access, and the public repo's rates are fetched once through the API for MA000119 (the rates from 1 July 2026). The fetch (endpoint, date, award, effective date, and a hash of the response) is recorded in `data/SOURCES.md`. The credentials stay out of every repo.
- **The extract is the minimum.** The published extract holds only the MA000119 rows the engine uses: the classifications, penalties and additions that `src/award_agent/rules/` reads.
- **A gate on equality.** A test requires the API-built CSVs to equal the current ones in every value the engine uses.
  - If they are equal, the derived files (`data/synthetic/`, the recordings, the fixtures, `docs/samples/`) carry the same values and may be published as adaptations of CC BY material.
  - If any value differs, the engine's inputs are rebuilt from the API data, and everything derived from them is regenerated and re-recorded under a new decision before publishing.
- **Every published place that shows rates carries:**
  - **Attribution:** "Rates: Fair Work Commission, Modern Awards Pay Database (MAPD), obtained through the MAPD API, licensed under CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)."
  - **A link** to the MAPD (https://www.fwc.gov.au/work-conditions/awards/modern-awards-pay-database).
  - **A changes note** (CC BY asks for one): the rows used were selected and reformatted, and the synthetic documents were priced from them.
  - **The award prevails (clause 5.2):** "The Restaurant Industry Award 2020 [MA000119] prevails over this data if they differ."
  - **The Commission's disclaimer:** the information provided via the MAPD API is not guaranteed to be accurate, reliable, current or complete, and must be read in conjunction with the relevant modern award.
  - **Nothing implying endorsement** by the Commission (clause 3.3): no logo, and no "approved" or "official" wording.

  That means the README, `data/SOURCES.md`, a `NOTICE` file in the public repo, the app's footer and the notice.
- **Not published:** the website downloads (`data/raw/`), the API credentials, and the Commission's email.
- **Amends** decision 23: the private repo keeps its files. The public repo is a fresh repo (decision 47) built under this decision. Decision 23's route of "permission or the API" is settled by the API.
**Why:** the API's information is licensed for reuse with attribution, and the website downloads aren't. Fetching once through the API puts the published rates on the licensed footing. The equality test keeps the existing evidence (dev set, recordings, CI replay) valid without re-running anything. The Commission declined to interpret its terms, so this records our reading and the safeguards taken, not a ruling.


## 49. The app's backend libraries: FastAPI, Uvicorn and python-multipart
**Date:** 2026-12-26
**Decision:** Stage 7 step 5 adds `fastapi` 0.168.4 (MIT, bringing `starlette` 1.11.2, BSD-3-Clause), `uvicorn` 0.58.0 (BSD-3-Clause) and `python-multipart` 0.0.37 (Apache-2.0) as runtime dependencies, and `httpx` 0.29.0 (BSD-3-Clause) as a dev dependency only, for FastAPI's `TestClient`. All were added with `uv add` (`uv add --dev` for httpx); `uv.lock` pins them. Licences were read from the installed packages' metadata.
**Why each:**
- **FastAPI:** the backend in design 2.1. Request bodies are validated by Pydantic models, as the rest of the code is, and its own validation error reply (which echoes the input) is replaced by a fixed one.
- **Uvicorn:** serves it on 127.0.0.1 only, with its access log off (it logs client addresses; design 3.4).
- **python-multipart:** Starlette's multipart parsing needs it. Starlette's own form parser spools any file over 1 MB to a temporary file, so the backend never calls it on a request: it reads the body itself up to a cap and parses that buffer with a subclass whose spool limit is above the cap (design 3.1). A test with an audit hook shows no temporary file and no file opened for writing, and a control test shows the hook catches Starlette's default spooling.
- **httpx (dev only):** `TestClient` needs it. The backend doesn't import it directly.
**Not added:** Streamlit, until the UI step, when its uploader is checked against design 3.1.
**Design:** `docs/design/app.md` sections 2.1, 2.4, 3.1 and 3.4.

## 50. How the live-mode limits count
**Date:** 2026-12-26
**Decision:** Stage 7 step 6 (`src/award_agent/app/limits.py`, wired into `app/api.py`) applies decision 47's limits as follows. No new dependency: `sqlite3` and `zoneinfo` are in the standard library.
- **Order, all before any model call:** the visitor's limits (429), the access code (401), the uploads (413/415/422), a free place (503 "busy"), then the spend reservation (503 "spend_cap"). A visitor at their limit is refused before their code is even compared.
- **What counts against a visitor:** a wrong or missing access code (design 2.4), and every check that gets its reservation. Refused uploads, "busy" and the spend cap don't count: they cost nothing.
- **The hour** is any 60 minutes; **the day** is the Sydney calendar day. At Sydney midnight the salt changes, so the counts go with it, the hour included.
- **The spend cap:** a reservation of $0.10 is refused if it would take the day or the month past its cap (reaching the cap exactly is allowed). It is settled once, to the real cost at normal prices, when the check ends: with its result, deleted, expired, or ended by a failure. It is settled to the whole $0.10 if the check failed or a model isn't in `data/anthropic_prices.csv`. A check can cost more than $0.10; it is then settled to what it cost. The cost counts on the day the reservation was made. A reservation still open at a restart counts in full.
- **The database** has two tables, `days (day, usd)` and `open (id, day, usd)`: dates, dollar amounts as text, and random reservation IDs. Nothing about visitors is written.
- **Checks at once:** at most 2 requests making model calls (a start, or an answer that may call the explainer). A check waiting for its visitor's answer doesn't hold a place, so an open question page can't block the app for 15 minutes. An answer that finds no free place gets 503 "busy", and its round stays open.
- **The client IP:** `trusted_ip_header` (Fly's `Fly-Client-IP` when deployed) is read only when the app is configured as behind the platform; otherwise the connection's peer address is used, and any forwarding header a visitor sends is ignored. Behind the platform, a request without the header is refused (400), so visitors are never pooled under one address.
- **The access code** comes from the `APP_ACCESS_CODE` server secret, in the `X-Access-Code` header of `POST /checks`. It's compared with `hmac.compare_digest`; no code set means live mode is closed. Answers don't send it: the unguessable check ID stands for it.
- **Time:** days and months are `Australia/Sydney`'s. The messages say "Melbourne time", since that's where the users are and Melbourne keeps the same clock.
- **The cap can overshoot:** the $0.10 reservation can be exceeded by a check that costs more, so the daily cap can overshoot by a few cents. The hard backstop is the app's own Anthropic workspace with a $10 monthly limit, which the user will create before deploying.
**Still to settle at the hosting step:** that Fly's proxy overwrites a `Fly-Client-IP` sent by the visitor; how Streamlit passes the visitor's address to the backend (only Streamlit can reach the backend on 127.0.0.1); and that the container has the time-zone database (or `tzdata` is added then).
**Design:** `docs/design/app.md` sections 2.4 and 7.1.

## 51. Demo mode: the five cases and how they run
**Date:** 2026-12-26
**Decision:** Stage 7 step 7 (`src/award_agent/app/demo.py`, routes under `/demo` in `app/api.py`) runs five dev cases from the committed Sonnet 5.5 recordings, through `replay_model` and the real extraction, session and explanation code:

| Name | Case | What it shows |
|---|---|---|
| `correct` | DEV-0002 | paid correctly |
| `underpaid` | DEV-0016 | 0.75 of an hour fewer paid than worked ($20.98 short) |
| `wrong_rate` | DEV-0050 | public holiday hours paid at the ordinary rate (design 2.3's "hours paid on the wrong line") |
| `needs_confirmation` | DEV-0055 | the gross pay isn't shown: one question |
| `cant_check` | DEV-0072 | late-night hours on a public holiday (decision 19) |
| `photo` | DEV-0001 | phone photos of both documents; paid at a lower level's rate ($40.18 short). Added 2026-12-26 at the user's request: photo reading is a key feature, and the demo video shows it |

- **The photo case:** both photos are rendered in memory with no network. A test shows the recorded extraction agrees, field by field, with the truth of the photo rendered in memory (57 fields correct, 1 rightly left out). Where the git-ignored rendered files exist, another shows the in-memory photo is byte for byte the one that was read.
- **Why these:** each of the first five is a PDF, asks nothing (except DEV-0055, which asks once), and has a current recorded explanation. For `underpaid`, hours paid short was chosen over a wrong classification level, so that the "underpaid" and "wrong rate" cases don't both turn on a rate. DEV-0055 also has a recorded explanation for "I don't know".
- **The question case:** each question carries `suggested`, the main simulated user's answer, offered first. With it, or with "I don't know", the matching recorded explanation is used. With any other answer the template is used, marked `explanation_note` "demo: template explanation, because no live call was made".
- **Same shape as live:** every reply has `sample` and `explanation_note`, and every question has `suggested`. In live mode they are None. In demo mode `sample` is the case's name, title and the notice "Sample data: a synthetic payslip and roster made up for this demo, not a real person's pay."
- **Nothing counted:** demo routes need no access code and take no reservation, no visitor count and no place among the 2 at once. Tests block every socket connection and name lookup, and remove `ANTHROPIC_API_KEY`.
- **Step 6 changed:** `create_app`'s `mode` argument is gone. One app serves both: `POST /checks` is live and is refused with 503 "live_unavailable" when no ledger is given (a demo-only server), and the `/demo` routes exist when a `Demo` is given.
- **The documents** are served at `/demo/cases/{name}/payslip` and `/roster`, rendered in memory with `render_case` from `agent_inputs(case)` only.
**Design:** `docs/design/app.md` section 2.3.

## 52. The front end: Streamlit, with its own uploader replaced
**Date:** 2026-12-26
**Decision:** Stage 7 step 8 adds `streamlit` 1.69.0 (Apache-2.0; it brings pyarrow 26.0.1, pandas 3.1.2, altair 6.4.0, protobuf 7.37.1, pydeck 0.9.4, watchdog 7.1.1 and requests 2.34.2, all Apache-2.0 or BSD-3-Clause) with `uv add`. `httpx` 0.29.0 moves from dev to runtime: the front end's `BackendClient` uses it to reach the backend on 127.0.0.1. Licences were read from the installed packages' metadata.
- **Streamlit's own uploader writes large files to disk, so it isn't used** (design 3.1's check). Streamlit 1.69 serves only through Starlette. Its upload route (`streamlit/web/server/starlette/starlette_routes.py`, `_upload_put`) parses each file with `request.form()` at Starlette's default 1 MB spool, so a file over 1 MB is written to a temporary file.
- **The replacement (`app/upload.py`):** an inline `st.components.v2` widget, chosen over design 3.1's plain HTML form, which would need the backend to be public. Two file inputs read in the browser; the bytes go to the page's Python as one base64 trigger value over Streamlit's websocket. There is no HTTP upload and no file name, and the inputs are cleared once sent. The page decodes the bytes (10 MB each), posts them to the backend in memory and lets them go. The JavaScript makes no network call and reads no file name (tested on its source).
- **Holds no key:** the front end imports no model, extraction, limit or key code (tested in a fresh interpreter), reads no secret, and `scripts/run_app.py` starts it without `ANTHROPIC_API_KEY`, `APP_ACCESS_CODE` or `FWC_API_KEY` in its environment. Streamlit runs headless on 127.0.0.1 with its usage statistics off.
- **Tested with AppTest against the real backend** (its TestClient, stand-in models): the six demo cases with their documents, a check, a question round (suggested answer, "I don't know", another answer with the template label), the result with its line table, clauses, next steps, sample note and notice; live mode's notice before the upload; the refusals (wrong code, day cap, busy, the hour limit) shown as the backend words them; two 9 MB documents from the page to the backend with no temporary file and nothing opened for writing; no document bytes left in the page's state.
- **Not tested here:** the widget's JavaScript in a real browser (AppTest can't run components). The local demo has no upload, so the first live run at the hosting step checks it.
**Design:** `docs/design/app.md` sections 2.1, 2.3, 2.4, 3.1 and 3.3.

## 53. The visual design: theme, self-hosted OFL fonts, one CSS file
**Date:** 2026-12-26
**Decision:** Step 8b gives the front end a dark look: a near-black page with a subtle grain; white text with grey secondary text; one lime-yellow accent (`#E5F26B`) for the main button, the wavy underline under the heading's key word and the one handwritten line; soft lavender (`#C9B8FF`) for selected and focus outlines and links; rounded cards with thin borders; pill buttons, the main one with a round arrow.
- **Where it lives.** Colours, fonts, corner radius and pill buttons are in Streamlit's `[theme]` in `.streamlit/config.toml`, which also turns on static serving, turns off usage statistics and hides the "Deploy" toolbar. Everything else (the grain, the heading accent, the result card, the badges, the arrow, the radio pills) is in one file, `src/award_agent/app/style.css`, about 130 lines, loaded with `st.html`. The upload widget keeps its own few lines in `upload.py`, because it renders in isolation and the page's CSS can't reach it. `scripts/run_app.py` starts Streamlit from the repo root so the config is read.
- **The fonts.** Three fonts from the Google Fonts catalogue, all under the SIL Open Font License 1.1, downloaded once from the `google/fonts` repository (`ofl/<name>/`). They are served by the app from `src/award_agent/app/static/fonts/`, each with its `OFL.txt` beside it, and are never loaded from Google or another CDN, which would send visitors' IP addresses to a third party:
  - **Unbounded** (headings; wide and heavy), variable weight 200–900, © 2022 The Unbounded Project Authors; `Unbounded-Variable.ttf`, sha256 `323b511b…c3f`.
  - **Inter** (body text), variable weight 100–900, © 2020 The Inter Project Authors; `Inter-Variable.ttf`, sha256 `29160a80…031`.
  - **Caveat** (the one handwritten line), variable weight 400–700, © 2014 The Caveat Project Authors; `Caveat-Variable.ttf`, sha256 `0bdb6b66…988`.

  The OFL allows bundling and redistributing the fonts with software, if the licence goes with them and the fonts aren't sold on their own.
- **Outcome badges, each its own colour, none of them lime:** correct mint `#7DDCB4`, underpaid coral `#FF8F80`, can't check grey `#B9B9C2`, needs confirmation blue `#9CC9FF`, all with near-black text. Lime never means "good" or an underpayment (tested).
- **Contrast (WCAG 2.x AA, tested):** body text 17.83:1 on the page and 16.38:1 on a card; grey text 8.13:1 and 7.47:1; text on lime 16.16:1; lime and links on the page 16.16:1 and 11.04:1; badge text 8.89:1 to 11.96:1; the lavender outline 11.04:1 and 10.14:1 (the 3:1 rule for non-text). Streamlit's own yellow sample note measured 10.12:1 from a screenshot. The card borders (1.42:1) are decoration; the cards are also set off by their fill.
- **A trap found in the browser:** `st.html` cleans its input with DOMPurify, which drops a `<style>` element whose text holds a raw `<`. The grain's inline SVG did, and the whole stylesheet was lost, which AppTest can't see. The SVG is now percent-encoded, and a test bans angle brackets in the CSS.
- **Checked in headless Chrome against the local demo:** all three fonts load from 127.0.0.1, and none of the page's 73 requests left localhost.
- **Review changes (2026-12-26, display only; no prompt, explanation input or recording changed):**
  - "Try the demo / Check my own pay" and the six sample cases are cards: still Streamlit radios (Tab, then the arrow keys, checked in headless Chrome), styled through Streamlit 1.69's radio markup (`stRadioOption`, `data-selected`), with a caption line and a format tag ("PDF" or "Phone photo", from a new `format` field in the demo listing). "Run this check" sits under the picker.
  - Document previews are cropped to their content (a PDF page down to its last printed row; a photo to its top half), with the whole page under "View full page".
  - The result card's order: badge and headline, "Due $X · Paid $Y", the code-written breakdown sentence (underpaid only), the line table with short rows in dimmed coral (`#3A2422`, text `#FFD5CE`), then the explanation, clauses and next steps.
  - No repeats: the page leaves out the code-added closing sentence (`explain.py` `CLOSING`; the notice says it) and any explanation paragraph that only repeats a code-written next step. The assumptions expander is shown only if the explanation doesn't list them. The attribution is shown once a page: the footer copy is left out where the notice is shown.
  - The sample note is a small amber pill (`#F2C879`) and one line. The table's amounts have thousands separators (formatting only, digits as given). The result card has a soft lime glow at its foot (decoration).
  - Approved with three more display changes (2026-12-30): the breakdown sentence is taken out of the shown explanation, where it repeats (matched as grounding matches it); the "Sample data" pill and its line sit at the top of the result card, next to the outcome badge; a small "Explanation" heading comes before the explanation. Known wording limit added to `docs/design/agent.md` 3.5: recorded explanations have no thousands separators.
  - Contrast added: case tags 10.15:1 (theme `grayTextColor` / `grayBackgroundColor`), sample pill 12.47:1, short-row text 10.76:1.

## 54. Hosting: Streamlit Community Cloud (free), one process, no paid hosting
**Date:** 2026-12-30
**Background:** decision 47 chose Fly.io Sydney. On 2026-12-30 Fly listed Sydney (`syd`) among "Regions scheduled to close in 2027" (https://docs.fly.io/reference/regions; announcement https://community.fly.io/t/2027-region-consolidation/29308). The user then chose no paid hosting. The Fly.io work is paused: no Fly file was added to the repo and no `fly` command was run (the Dockerfile, `fly.toml` and `.dockerignore` were only proposed).
**Decision:** the app is deployed to Streamlit Community Cloud, with demo and live mode.
- **One process.** Community Cloud runs only `streamlit run`. The FastAPI app (`api.py`) runs in-process (`app/inprocess.py`): `BackendClient` reaches it through Starlette's `TestClient`, an httpx transport that calls the app directly, on one event loop kept for the process. There's no socket and no second server. Upload checks, sessions, the ledger, the places and the access code are the same code. The backend is built once per process (`st.cache_resource`) and shared by every visitor's session.
  - **What changes against decision 47:** the key and the caps now sit in the same process as the page code, not in a separate backend. Visitors still can't reach them: the page code is server-side Python and the browser only gets Streamlit's widgets. Design section 4 had ruled Community Cloud out for having no separate backend process; this is the trade-off accepted for free hosting.
- **Entrypoint:** `src/award_agent/app/streamlit_app.py`. It sits beside `static/` (the self-hosted fonts, decision 53) and its own `requirements.txt`. Cloud doesn't install the project, so the entrypoint puts `src/` on `sys.path`.
- **Dependencies:** `requirements.txt` beside the entrypoint is `uv export --frozen --no-dev --no-emit-project --format requirements-txt`: every package pinned to `uv.lock`, with hashes. A test checks it equals a fresh export. A requirements file is used, not `uv.lock`, because Cloud doesn't say how it processes `uv.lock`, and the file in the entrypoint's folder wins over the root's `uv.lock`. Python 3.12, Cloud's default.
- **Secrets:** `ANTHROPIC_API_KEY` and `APP_ACCESS_CODE` are entered in the app's settings on Cloud and read with `st.secrets` once, when the backend is built.
  - The key becomes a `SecretStr` (`settings.api_key_from`) for the provider. The page never shows it.
  - Tests check that a canary key never reaches the page, the session state or the logs.
  - Without a key the demo runs and live checks are refused. Without a code live stays closed.
  - Streamlit also copies root-level secrets into `os.environ` (`streamlit/runtime/secrets.py`, `_maybe_set_environment_variable`). Nothing in the app reads them there, and it starts no child process.
- **Caps:**
  - $1.00 a day (`limits.DAILY_CAP`, lowered from $2.00), $10.00 a month, and at most 2 checks at once; the $0.10 reservation is unchanged.
  - Cloud has no persistent disk, so the ledger is SQLite in memory. A restart (reboot, redeploy, waking from sleep) starts again at $0.
  - **The hard backstop is the app's own Anthropic workspace, with a $10 monthly spend limit,** set by the user.
- **No per-visitor limit.**
  - Cloud's docs say nothing about the visitor's IP or a forwarding header.
  - Streamlit's `st.context.ip_address` is the websocket connection's peer address (`starlette_websocket.py`: `client.host`), which on Cloud would be the platform's proxy. Its docstring says it "should not be used for security measures because it can easily be spoofed".
  - So `create_app(visitor_limits=False)`: no IP is read, and the access code and the caps bound the spend. A wrong code is refused but no longer counted. A brute-force guess isn't practical against a `token_urlsafe(12)` code.
- **Rates:** from `data/mapd_api/` (decision 48), in the Cloud app and the local demo, with the attribution in the notice. They are byte-identical to `data/processed/`, as CI checks.
- **The notice** gains one sentence in "Your documents" (`notice.HOST`), approved by the user on 2026-12-30: "The app runs on Streamlit Community Cloud, in the United States, so your documents pass through servers there." On 2026-12-31 the user added a second sentence after it (`notice.USAGE_STATS`), because Cloud forces usage statistics on: "Streamlit, which hosts the app, also collects its own usage statistics about visits."
- **Which repo:** the public repo made in step 10. The app isn't deployed from this private repo, which holds the held-out set and `docs/licensing/`. That also means Cloud needs no access to private repos.
**What Cloud's docs say (read 2026-12-30):**
- Dependencies (https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/app-dependencies):
  - The order is `uv.lock`, `Pipfile`, `environment.yml`, `requirements.txt`, `pyproject.toml` (poetry).
  - "Community Cloud will search the directory where your entrypoint file is, then it will search the root of your repository."
  - "You should only use one dependency file for your app."
  - It "will attempt to process `requirements.txt` with `uv`, but will fall back to `pip` if needed."
- Config (https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/file-organization):
  - "your config file must be located at `.streamlit/config.toml` within your repository"
  - "When your entrypoint file is in a subdirectory, the configuration file must stay at the root."
- Overrides (https://docs.streamlit.io/deploy/streamlit-community-cloud/status): Cloud sets `client.showErrorDetails = false`, `runner.fastReruns = true`, `server.runOnSave = true`, `server.enableXsrfProtection = false` and **`browser.gatherUsageStats = true`**, overriding `config.toml`.
- Secrets (https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/secrets-management and …/deploy-your-app/deploy):
  - "Community Cloud lets you save your secrets within your app's settings"
  - At deploy, "in the "Secrets" field, paste the contents of your `secrets.toml` file."
  - Size limits and whether viewers can see secrets aren't stated.
- Resource limits (https://docs.streamlit.io/deploy/streamlit-community-cloud/manage-your-app, "as of February 2024"):
  - CPU "0.078 cores minimum, 2 cores maximum"; memory "690MB minimum, 2.7GBs maximum"; storage "No minimum, 50GB maximum".
  - "All apps without traffic for 12 hours go to sleep."
  - Measured locally: the app's process uses 288 MB after four demo checks.
- Hosting (…/status): "Community Cloud hosts all apps in the United States. This is currently not configurable."
- Python (…/deploy-your-app/deploy): "Streamlit Community Cloud defaults to version 3.12."
- Private repos (…/get-started/connect-your-github-account, …/status, …/share-your-app):
  - private repos need the extra `repo` OAuth scope;
  - "You are only allowed one private app at a time."
- Not stated anywhere read: whether the filesystem persists, the visitor's IP behaviour on Cloud, and the cloud provider.
**Why:** it's free, and it runs everything the app needs in one process. The spend stays bounded by the access code, the in-memory caps and, above all, the workspace's $10 limit, which survives any restart.

## 55. The public repo: what goes in, one rates folder, and its name
**Date:** 2026-12-31
**Decision:** the public repo is built from this one by `scripts/build_public_tree.py` (`src/award_agent/publish.py`), as one clean first commit (decision 47). The user's choices:
- **A. One rates folder.** All code reads the rates from `data/mapd_api/` (`rules.rates.RATES_DIR`, `PENALTY_RATES`, `ADDITIONS`, `default_rate_book()`), the files fetched through the MAPD API (decision 48). They are byte-identical to the website-download copies in `data/processed/`, which stay in this repo only, read only by `scripts/extract_rates.py` and the equality gate. The gate is skipped where those copies don't exist.
  - The generator's input names moved to `data/mapd_api/`, so the dev set was regenerated (seed 20261218, generator 0.2.0). Only the recorded paths changed: two lines in each of the 200 cases, and the manifest's case hashes and input names. Every value, verdict and recording is unchanged.
  - The held-out set keeps its old recorded paths; it isn't regenerated.
- **What stays private:** `evals/heldout/` (the README says the cases are available on request), `docs/licensing/`, `evals/spend/` (the ledger), `data/raw/`, `.env`, `CLAUDE.md` (B), the two website-download rate CSVs and `.streamlit/secrets.toml`. The builder never copies them, and its check fails if one appears.
- **C.** In the public copies of decision 48 and design 5.2, the paraphrase of the Commission's email is replaced: "The Commission replied to a query on 2026-12-25 but gave no legal interpretation; our reading of the Terms of Use follows." Then come short quotes from the Terms of Use itself (clauses 2, 1.2, 3.3, 5.2 and 6; https://developer.fwc.gov.au/terms-of-use, last updated 13 February 2023).
- **D.** The public `pyproject.toml` and the first commit use the GitHub noreply address.
- **E.** The code is under the MIT licence. `NOTICE` covers the rates (decision 48 attribution and changes note), the Victorian holidays (CC BY 4.0) and the fonts (OFL 1.1).
- **F.** The public repo is `award-pay-agent`. This private repo is renamed `award-pay-agent-dev` first, by the user, and the local remote is updated before the public repo is created.
- **Public-only files** live in `public/` (`README.md`, `NOTICE`, `LICENSE`) and replace or join the root's. The README screenshots come from `docs/screenshots/stage7-8b/`, published as `docs/screenshots/`.
**Why:** a builder with a fixed private list and tests makes the public tree reproducible, and keeps it from leaking a private file. The edits fail on drift, so a changed doc can't publish stale wording. One rates folder means the public code reads only the licensed extract.
