# Test fixtures

- `raw/Hand-worked shifts Restaurant Award test cases - Shifts.csv`: the hand-worked answer key, exported from the spreadsheet. Do not edit by hand except to add rows.
- `hand_worked_shifts.csv`: the cleaned version used by the tests. Regenerate it with `uv run python scripts/clean_fixtures.py`; never edit it directly.

All rates were worked out from the Restaurant Industry Award [MA000119] pay guide operative from 1 July 2026, and checked against MAPD (`data/processed/`).

## External cross-check

On 2026-12-18, fixtures S10, S11, S13, S18, S19, S21 and S22 were checked against the Fair Work Pay and Conditions Tool, and all matched to the cent. S22 has since changed (below).

Decision 19 (late-night and early-morning additions on a weekday public holiday) was not checked.

## Changes

- **S22 (2026-12-18):** changed from "calculate, $36.80" to "can't check". S22 is a 1-hour casual shift, and the award requires a casual to be paid for at least 2 hours (cl. 11.3). The engine doesn't yet work out the top-up for the unworked hour, because the award leaves its rate, additions and timing open (decision 25). The Fair Work Pay and Conditions Tool gave $36.80 because it priced only the hour entered. S22 still tests decision 18 (one late-night addition for 22:30–23:30) through `count_additions` in `tests/rules/test_additions.py`.
