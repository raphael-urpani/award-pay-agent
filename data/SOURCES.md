# Data sources

Every file downloaded into `data/raw/` must be listed here. All rates come from the
Fair Work Commission Modern Awards Pay Database (MAPD).

| File | URL | Download date | Effective date / coverage |
|------|-----|---------------|---------------------------|
| `map-award-export-2026.xlsx` | https://www.fwc.gov.au/documents/awards/pay-database/map-award-export-2026.xlsx | 2026-12-13 | MAPD 2026 export: list of awards (MA000119 operative from 2010-01-01, no end date) |
| `map-classification-export-2026.xlsx` | https://www.fwc.gov.au/documents/awards/pay-database/map-classification-export-2026.xlsx | 2026-12-13 | MAPD 2026 export: mostly operative from 2026-07-01 |
| `map-penalty-export-2026.xlsx` | https://www.fwc.gov.au/documents/awards/pay-database/map-penalty-export-2026.xlsx | 2026-12-13 | MAPD 2026 export: mostly operative from 2026-07-01 (all MA000119 rows: 2026-07-01) |
| `map-wage-allowance-export-2026.xlsx` | https://www.fwc.gov.au/documents/awards/pay-database/map-wage-allowance-export-2026.xlsx | 2026-12-13 | MAPD 2026 export: mostly operative from 2026-07-01 |
| `map-expense-allowance-export-2026.xlsx` | https://www.fwc.gov.au/documents/awards/pay-database/map-expense-allowance-export-2026.xlsx | 2026-12-13 | MAPD 2026 export: mostly operative from 2026-07-01 |
| `mapd-data-dictionary.html` | https://www.fwc.gov.au/work-conditions/awards/modern-awards-pay-database/data-dictionary-modern-awards-pay-database | 2026-12-13 | MAPD data dictionary (no effective date) |
| `Victorian-public-holiday-dates.ics` | https://www.vic.gov.au/sites/default/files/2026-06/Victorian-public-holiday-dates.ics | 2026-12-13 | 2019–2028 |
| `ma000119.pdf` | https://awards.fairwork.gov.au/MA000119.html (saved as PDF) | 2026-12-18 | Restaurant Industry Award 2020, Fair Work Commission consolidated award incorporating all amendments up to and including 1 July 2026 (PR799280, PR799399 and PR799554). Source of clause wording only, not of rates |
| `payguides_MA000119 - 1 July 2026.pdf` | https://www.fairwork.gov.au/pay-and-wages/minimum-wages/pay-guides (downloaded via the "Restaurant Industry Award [MA000119] Pay Guide (PDF)" link on that page) | 2026-12-14 (file date) | Pay Guide - Restaurant Industry Award [MA000119], published 24 June 2026; applies from the first full pay period starting on or after 1 July 2026. Used to hand-work fixtures S01–S22, not as a rate source |

## Derived files

These are not downloads. They are generated from the raw exports above by a script in this repo, and committed so CI can run without `data/raw/`. Regenerate them whenever a raw export is replaced. A test checks they still match the raw exports when those are present.

| File | Derived from | Script | Generated | Effective date / coverage |
|------|--------------|--------|-----------|---------------------------|
| `data/processed/ma000119_penalty_rates_2026.csv` | `map-penalty-export-2026.xlsx` (MA000119, clauses B.1.1 and B.1.3, rows that apply) | `scripts/extract_rates.py` | 2026-12-17 | Operative from 2026-07-01; used up to 2027-06-30 (decision 16) |
| `data/processed/ma000119_additions_2026.csv` | `map-wage-allowance-export-2026.xlsx` (MA000119 cl. 24.2 late-night and early-morning additions) | `scripts/extract_rates.py` | 2026-12-17 | Operative from 2026-07-01; used up to 2027-06-30 (decision 16) |
| `data/processed/victorian_public_holidays_2019_2028.ics` | `Victorian-public-holiday-dates.ics` (byte-for-byte copy) | none (`cp`) | 2026-12-17 | 2019–2028 |

## API prices (not award rates)

Used only to estimate and log what extraction runs cost (`src/award_agent/extraction/costs.py`; docs/design/extraction.md sections 5.3 and 7.3). Nothing here is a pay rate.

| File | Source | Read on | Notes |
|------|--------|---------|-------|
| `data/award_clauses.csv` | Derived from `data/raw/ma000119.pdf` (the award, already listed above) | 2026-12-22 | Typed in by hand: the award clauses an explanation may cite (agent design 3.3): cl. 11.1, 11.3, 18.1, 19.1 (added 2026-12-23, decision 44), 24.2, 24.3, 24.4(a), 24.4(b), and Schedule B.1.1 and B.1.3. Each row has a short title, a short quote, and its page in the PDF. `tests/agent/test_clauses.py` checks every quote against that page; the test is skipped when `data/raw/` isn't there. The quotes are from the FWC award, so decision 23's caution about publishing applies to this file too |
| `data/anthropic_prices.csv` | https://platform.claude.com/docs/en/about-claude/pricing | 2026-12-19; re-read 2026-12-22 | Typed in by hand from the page (no file downloaded). USD per million tokens. **Standard and Batch API** (read 2026-12-19; unchanged on 2026-12-22): `claude-opus-5-5` $4 / $20 (batch $2 / $10), `claude-sonnet-5-5` $2 / $10 (batch $1 / $5), `claude-haiku-5-5` $0.10 / $0.50 (batch $0.05 / $0.25) for prompts up to 100,000 tokens. Haiku has higher prices above that tier, which aren't in the table: `costs.py` refuses to price such a call. **Prompt caching** (added 2026-12-22, from the "Model pricing" table): 5-minute cache writes, 1-hour cache writes and cache hits. Opus 5.5: $5, $8, $0.20. Sonnet 5.5: $2.50, $4, $0.10. Haiku 5.5: $0.125, $0.20, $0.01. The page's footnote: cache hits on Opus 5.5 and Sonnet 5.5 are "priced at 0.05x the base input price"; other models use 0.1x. Writes are 1.25x (5 minutes) and 2x (1 hour) base input. **Batch and caching combine:** the FAQ says "Batch API and prompt caching discounts can be combined", and the prompt caching section says "Cache multipliers stack with other pricing modifiers, including the Batch API discount". So batched cache prices are the multiplier times the batch input price: Opus batch cache read $0.10, 1-hour write $4. The page gives no guidance on cache hit rates within a batch. Not in the table: US-only inference (`inference_geo`, 1.1x), fast mode, and Haiku's over-100,000-token tier; none is used. `costs.py` still refuses cache tokens until stage 6b teaches it these columns. Check the page again before relying on a cost |

## Licences

- **Victorian public holidays (.ics).** vic.gov.au states: "All material provided on this website is provided under a Creative Commons Attribution 4.0 International licence", except "any images or branding, including the Victorian Coat of Arms and the Victorian Government logo" and "content supplied by third parties" (https://www.vic.gov.au/copyright, page updated 24 October 2025, checked 2026-12-17). The .ics file is neither, so redistributing it in this repo is allowed with the required attribution: **© Copyright State Government of Victoria**. The file is unmodified.
- **MAPD-derived files** (`data/processed/ma000119_penalty_rates_2026.csv`, `data/processed/ma000119_additions_2026.csv`). The Fair Work Commission has not licensed its website material for reuse yet: "The Commission is progressively reviewing its website material to license it for public reuse under a Creative Commons (CC) licence." Until then: "You may download, display, print and reproduce this material in unaltered form only (retaining this notice) for your personal, non-commercial use or use within your organisation." Apart from uses permitted by the Copyright Act 1968, "all other rights are reserved". Copyright notice: © Commonwealth of Australia 2026 (https://www.fwc.gov.au/about-us/legal-and-freedom-information/about-website/copyright, last updated 02 Jan 2026, checked 2026-12-17). The MAPD page (https://www.fwc.gov.au/work-conditions/awards/modern-awards-pay-database, last updated 16 Dec 2026, checked 2026-12-17) states no licence; it says the data is "freely accessible" and to "refer to the footer of each extract for additional information". The extracts' page headers and footers (checked 2026-12-17) contain no copyright or licence text, only update notes. For example, the penalty export header says "Data updated 24 November 2026 … Data are regularly updated and subject to change.", and its footer says "Data in MA03 and MA04 updated to reflect [2026] FWCFB 222 (01Dec26)". None of the five exports has any other sheet, and the workbook properties have no rights statement. The derived CSVs are altered extracts, so they fall outside these terms (decision 23).

  > **Warning:** MAPD-derived files must not be published. Keep this repo private until FWC permission is confirmed or rates are fetched via the MAPD API in CI. Before making the repo public, remove these files from git history (or publish a fresh repo).

## Data quality notes

- In the Victorian public holidays .ics file, the 'Friday before the AFL Grand Final' entries for 2027 (2027-09-25) and 2028 (2028-09-30) fall on Saturdays, so they are placeholders, not confirmed dates. The 2025 and 2026 entries fall on Fridays and look correct. Some holidays have two entries when they fall on a weekend, and the two cases are different. For Christmas Day, Boxing Day and New Year's Day, the weekend date and the additional Monday (or Tuesday) are all holidays. For Australia Day, the Monday replaces the weekend date, so the listed weekend dates (2019-01-26, 2020-01-26, 2025-01-26) are not holidays (decision 17).
- The 2020 'Friday before the AFL Grand Final' entry is 23 October, because the Grand Final was moved to October that year. This is correct and is a useful edge-case test.
- The classification, penalty and allowance files also contain older rates with earlier operative dates. The rules engine must look up rates by the shift date, not just use the latest rate. Note: all MA000119 penalty rows start on 2026-07-01, so these files cannot check Restaurant Award shifts worked before that date.
- The Victorian public holidays file was published in June 2026 (per its URL path), so the 2027 and 2028 AFL Grand Final Friday dates were not yet known. Re-download it once those dates are announced.

## MAPD API fetch (decision 48)

Fetched once through the Fair Work Commission's Modern Awards Pay Database API by `scripts/fetch_mapd.py`, 11 requests. Information provided by the MAPD API is licensed under CC BY 4.0 (Terms of Use clause 2, https://developer.fwc.gov.au/terms-of-use, last updated 13 February 2023). Changes: only the rows the rules engine uses are kept, under the engine's column names; no value is changed. Each response's sha256 is in `data/mapd_api/fetch.json`. The modern award prevails over this data (Terms of Use clause 5.2).

| File | Endpoint | Fetched | Effective date | sha256 |
|------|----------|---------|----------------|--------|
| `data/mapd_api/ma000119_penalty_rates_2026.csv` | https://api.fwc.gov.au/api/v1/awards/MA000119/penalties (penalty_fixed_id 5083, 5084, 5085, 5086, 5094, 5095, 5096, 5097, 5098; employee_rate_type_code AD) | 2026-12-25 | In force on 2026-07-01 | 913efa6956d1103ab62da6cd23ac716a3b6ab253a1ac5a2effbbd1f24b389d91 |
| `data/mapd_api/ma000119_additions_2026.csv` | https://api.fwc.gov.au/api/v1/awards/MA000119/wage-allowances/{id} (11948, 11947) | 2026-12-25 | In force on 2026-07-01 | 1882253f9e9f63c575a4de97c639ce599c6c56afe888ad3b6a93dc2a0be4646a |
