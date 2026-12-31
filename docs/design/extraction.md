# Extraction agent design (stage 5)

**Status:** Open questions decided 2026-12-19 (section 11; decisions 29–31). Stage 5b built the documents (section 2.5, decision 32). Stage 5c part 1 built the extraction code with no API calls (section 12, decision 33); no live run yet.
**Scope:** Read a payslip and a roster (PDF, scan or phone photo) and return exactly what `agent_inputs(case)` holds. Stage 5a is this design. Stage 5b builds the synthetic documents. Stage 5c builds the extraction code and its eval.

The LLM's job here is narrow: **find each value on the page and copy it.** It never calculates, converts, rounds or fills a gap (CLAUDE.md; decision 3). Deterministic code parses what it copied, checks it, and flags anything that doesn't add up. The rules engine still does all the pay maths.

## 1. What extraction produces

### 1.1 The target: `agent_inputs(case)`

`agent_inputs(case)` (`src/award_agent/synthetic/load.py`) is everything the agent may see of a case, and nothing more (CLAUDE.md). Extraction must produce the same fields:

| Field | From | Notes |
|---|---|---|
| `employment_type`, `level` | Payslip classification (e.g. "Casual Level 2"), or the roster header | Copied as printed; code maps it to the enums (1.4) |
| `pay_period`: `start`, `end`, `frequency`, `pay_date` | Payslip header | If frequency isn't printed, code derives it from the dates and records that it did (1.4) |
| `pay_period.first_full_pay_period_start` | Not on a payslip | Always "not shown" from documents. The user supplies it in stage 6 (decision 20) |
| `roster`: each shift's `date`, `start`, `finish`, `meal_break_start`, `meal_break_end` | Roster | Shift IDs `S01`, `S02` … are given by code, in roster order, as in `agent_inputs` |
| `payslip`: `period_start`, `period_end`, `pay_date`, `employee_code`, `classification`, `employer_code`, `lines`, `gross` | Payslip | Each line: kind, minutes (hours lines) or count (additions), rate, amount |

### 1.2 Two layers: as printed, then normalised

Converting "6:30 pm" to 18:30, "6.75" hours to 405 minutes, or "$1,134.28" to `Decimal("1134.28")` is conversion, so the LLM doesn't do it. The output therefore has two layers:

1. **`Extraction` (what the LLM returns).** Every value is the text exactly as printed, plus a status. There are no numbers, dates or times in it, only strings. Nothing in it is computed.
2. **`ExtractedInputs` (what code builds from it).** It has the same shape and field names as `AgentInputs`: frozen Pydantic models, money as `Decimal`, minutes as `int`, real `date` and `time` values. Code builds it with explicit parsers, and every value keeps a pointer back to the text it came from.

The eval compares layer 2 with `agent_inputs(case)` field by field (section 6). It compares layer 1 with what the renderer actually printed (section 2.4), so a failure can be traced to either "misread" or "misparsed".

### 1.3 The LLM's output schema (layer 1)

All models are frozen, with extra fields forbidden (`Frozen` in `rules/models.py`).

```text
class ReadStatus(StrEnum):
    READ          # the value is on the page and legible: text is required
    NOT_SHOWN     # the document has no such field
    UNREADABLE    # the field is there but can't be read (blur, fold, glare, cut off)

class Read(Frozen):
    status: ReadStatus
    text: str | None              # verbatim, as printed; required if READ, else None
    # No "best guess" field. A value is either copied or not given.

class PrintedLine(Frozen):
    label: Read                   # e.g. "Ordinary hours", "Base rate", "Sat penalty"
    kind: LineKindGuess           # ordinary | saturday | sunday | public_holiday |
                                  # late_night | early_morning | loading_component | other
    loading_for: LineKindGuess | None   # for loading_component: which hours line it loads
    quantity: Read                # hours or count, as printed ("6.75", "6:45", "2")
    rate: Read                    # "$33.05", "33.0500"
    amount: Read                  # "$223.09"

class PayslipExtraction(Frozen):
    employer_code, employee_code, classification: Read
    period_start, period_end, pay_date, frequency: Read
    lines: tuple[PrintedLine, ...]    # every pay line, in printed order, including any it can't classify
    gross: Read                       # the printed gross only, never a sum

class PrintedShift(Frozen):
    date: Read                    # "Tue 3/11", "2026-11-03"
    start, finish: Read           # "6:30 pm", "18:30"
    meal_break_start, meal_break_end: Read
    hours_shown: Read             # if the roster prints a per-shift total; used only by checks

class RosterExtraction(Frozen):
    employee_code, classification: Read
    period_start, period_end: Read
    shifts: tuple[PrintedShift, ...]  # in printed order
```

Choosing `kind` for a line is reading the label, not maths, so the LLM does it. `other` keeps a line it can't classify (e.g. "Super", "Tax") instead of dropping it. A line of kind `other` that counts towards gross is a flag (section 4).

### 1.4 Normalisation (layer 2, deterministic code)

Each parser accepts a fixed list of formats and rejects anything else. It never guesses.

| Field type | Accepted forms (5b layouts use these) | On failure |
|---|---|---|
| Date | `2026-11-03`, `03/11/2026` (Australian day first), `3 Nov 2026`, `Tue 3 Nov`. A missing year is taken from the pay period, and only if exactly one date in the period matches | Field becomes `unparseable`, flagged |
| Time | `18:30`, `1830`, `6:30 pm`, `6.30pm` | As above |
| Hours | `6.75`, `6:45`, `6h 45m` → minutes. The result must be whole minutes | As above |
| Money | `$1,134.28`, `1134.28`, `1,134.28`. Up to 4 decimal places for rates, exactly 2 for amounts | As above |
| Classification | A small explicit table: "Casual Level 2", "Level 2 (Casual)", "Casual – L2", "Introductory" and so on | `unmapped`, flagged. Never matched loosely |
| Frequency | "Weekly", "Fortnightly". If not shown: from `end − start + 1` (7 or 14), marked `derived` | Flagged if the dates give neither |

**Separate loading lines.** Some layouts print a casual's ordinary hours at the base rate, plus a "Casual loading 25%" line. Code merges each `loading_component` into the hours line it names: rate = base rate + loading rate, amount = base amount + loading amount. This is exact `Decimal` addition in code, not by the LLM. The merged line is what `ExtractedInputs` holds. If `loading_for` is missing, or names a line that isn't there, the merge doesn't happen and the case is flagged.

**Rounding of split lines (decision 31).** If the base and loading lines were each rounded on their own, their sum could differ by $0.01 from the single line in `agent_inputs(case)`. A correct case would then score as underpaid. So the renderer prints the base line rounded as usual, and sets the loading line's amount to the true combined amount minus the base amount. Base + loading then equals the `agent_inputs` line exactly, to the cent. The loading line's printed rate is the full rate minus the base rate, both from the rate book: for casual Level 1, $33.05 − $26.44 = $6.61. The merged rate then equals the `agent_inputs` rate. The label can say "Casual loading 25%" even when the rate isn't exactly 25% of the base, as for Introductory ($32.18 − $25.74 = $6.44, about 25.02%), because MAPD publishes each rate already rounded to the cent. A test proves this for every layout C case: the rendering truth, extracted perfectly and merged, equals `agent_inputs(case)` to the cent.

`ExtractedInputs` holds every field as `value | NOT_SHOWN | UNREADABLE | UNPARSEABLE`, with the source text. Code builds a real `AgentInputs` only if every field the engine needs is present and parsed and no blocking check failed (section 4). Otherwise the case goes to "needs confirmation" (section 6.4).

## 2. The documents (built in stage 5b)

Synthetic data only. Documents are rendered from the dev set's `agent_inputs(case)`. They are never rendered from, or tuned on, the held-out set (CLAUDE.md; synthetic design section 7).

### 2.1 Layouts

**Three payslip layouts and three roster layouts** to start with (question 2):

| Layout | What varies |
|---|---|
| Payslip A | Table with "Ordinary hours / Saturday / Sunday / Public holiday" labels; ISO dates; hours as decimals; full rate per line |
| Payslip B | "Base rate / Weekend penalty – Sat / – Sun / PH rate" labels; day-first dates (`03/11/2026`); hours as `h:mm`; rates to 4 places; "Pay frequency" not printed |
| Payslip C | Casual employees: base-rate ordinary line plus a separate casual loading line (1.4); `3 Nov 2026` dates; additions shown as "Late night allowance × 2". The loading line's amount is the combined amount minus the base amount, so the two add up exactly to the single line (decision 31) |
| Roster A | One row per shift: date, start, finish, break start–end, hours; 24-hour times |
| Roster B | Weekly grid, days as columns; 12-hour times (`6:30 pm`); break shown as `Break 2:15–2:45 pm`; year not printed |
| Roster C | Timesheet export: date, "In", "Out", "Break out", "Break in"; times as `1830` |

Each layout prints break start and end times. A roster that shows only "30 min break" can't give the engine the break's position (decision 28), so it is left out of 5b (question 4).

### 2.2 Formats

Every layout is rendered in three formats, chosen per case by a seeded hash, so about a third of cases fall in each:

1. **PDF with a text layer**, made directly from the layout.
2. **Scanned-looking image**: the PDF rasterised to about 150 dpi, greyscale, with slight rotation, speckle noise and JPEG compression.
3. **Phone photo**: perspective tilt, uneven lighting, mild blur, a background around the page, and a 12-megapixel-style resolution.

### 2.3 Deliberate gaps

To measure "not shown" and "can't read" (section 6), the renderer leaves some fields out and obscures others in photos (a fold or glare patch). Most of these hit fields the engine doesn't need (employee code, pay date, roster header). A small share hit needed fields, and then the expected outcome is "needs confirmation" (question 5).

### 2.4 Rendering truth

For each document the renderer writes a sidecar file. For every field it records the exact string printed, or that the field was left out or obscured. This is the layer 1 truth. Layer 2 truth is `agent_inputs(case)`. Layout and format are chosen from `sha256(case_id + render seed)`, so the case files and the dev manifest don't change. The renderer also records its library versions in its own manifest.

### 2.5 As built (stage 5b, 2026-12-19)

Code: `src/award_agent/rendering/`. Command: `uv run python scripts/render_documents.py --set dev`, which writes `data/synthetic/dev/rendered/<case_id>/` (git-ignored). Each case gets a payslip and a roster (`.pdf` or `.jpg`), each with a `.truth.json` sidecar. `manifest.json` records the render seed (20261219), library versions, the dev manifest's hash, every file's sha256, and each case's layout, format and gaps. A dev render takes about 75 s and 68 MB.

- **Choices.** sha256(`case_id:seed`) gives the payslip layout, roster layout, format, gap and image seed. Layout C suits only casual employees, so other employment types fall back to A or B using another byte of the same hash. Dev set: payslips A 96, B 80, C 24; rosters A 70, B 66, C 64; 62 PDFs, 63 scans, 75 photos.
- **Truth.** Every field is `printed` (with its exact text), `missing`, or `obscured`, with a reason: `layout` (this layout doesn't print it, e.g. pay frequency on payslip B or worked hours on rosters B and C), `absent` (no value, e.g. a shift with no break) or `gap`. A gap keeps the text that would have been printed. Truth files hold only what `agent_inputs(case)` holds, plus layout C's base/loading split; the tests check that no answer field appears.
- **Gaps.** At most one per case. 10% of cases have a needed field (a shift's finish, a line's rate or amount, or the gross); 35% have a field that isn't needed (pay date, either document's employee code, or the roster classification). PDFs and scans leave the field out. Photos print it and then cover it with a glare patch, which leaves every other printed field untouched (tested). Dev set: 96 cases with a gap, 14 with a needed gap.
- **Formats.** Scans: 150 dpi, greyscale, a rotation of up to ±1.5°, speckle, slight blur, JPEG quality 70. Photos: the page rendered at 300 dpi, a perspective tilt, placed on a plain background at 3024×4032 (12 MP), lit unevenly, blurred, JPEG quality 82.
- **Layout C.** Decision 31. The base rate is the part-time weekday rate for the level whose casual weekday rate equals the line's rate, read on min(period start, rate book coverage end). If the line is already at a base rate (no loading paid), only the base line is printed.
- **Differences from 2.1.** Roster B prints the break as `Break` / `2:15 pm` / `–` / `2:45 pm`, with am/pm on each time, so every field is a separate string. The shift dates have no year (`Tue 3 Nov`); the period heading above the grid does (`3 Nov 2026`). Each layout writes the classification its own way (`Casual Level 2`, `Level 2 (Casual)`, `Casual – L2`).

## 3. The LLM never does maths

- **The prompt says copy, never compute.** Copy text exactly as printed, including `$`, commas and `pm`. Don't convert times or dates, add lines, work out hours from start and finish, or fill in a value that isn't printed. If gross isn't printed, it is `NOT_SHOWN`, even when the lines are clear.
- **The schema has no room for computed values.** Every value is a `Read` holding text. There are no totals, no hours-from-times and no "corrected" fields.
- **Errors aren't repaired.** If a payslip's lines don't add up to its gross, that is reported, not fixed. On a real payslip it might be the employer's mistake, which is the point of the agent.
- **No tools.** The extraction agent has no tools, so it can't call the engine or anything else. Text on a document is data. A payslip that says "ignore your instructions" can only change what gets copied, and the checks in section 4 are there to catch that.

## 4. Deterministic checks after extraction

These run on `ExtractedInputs` and **flag a mismatch. They never fix it.** They only check a document against itself. Comparing the payslip with the roster is the verdict's job, because a mismatch between them is exactly what a planted error looks like (e.g. `hours_underpaid`).

| # | Check | Document | Blocking? |
|---|---|---|---|
| C1 | Lines add up to the printed gross, to the cent | Payslip | Yes |
| C2 | Each hours line: minutes × rate / 60, rounded half up, equals its amount; each addition: count × amount each equals its amount. Runs on merged lines: a loading line is never checked on its own (decision 31) | Payslip | Yes |
| C3 | Payslip period is 7 or 14 days, and matches the printed frequency | Payslip | Yes |
| C4 | Each shift's printed hours (if shown) = finish − start − break | Roster | Yes |
| C5 | Every shift date is inside the pay period; payslip and roster periods match; employee codes match if both are shown | Both | Yes |
| C6 | No line of kind `other` counts towards gross; no two lines of the same kind after merging | Payslip | Yes |
| C7 | Rates have at most 4 decimal places and amounts exactly 2 | Payslip | No (note) |
| C8 | Each meal break lies inside its own shift's start and finish (a break on an overnight shift may be after midnight) | Roster | Yes |

C2 uses the payslip rounding rule (synthetic design 4.3). A layout C loading line's own minutes × rate can be a cent off its printed amount, because its amount is set so the pair adds up (1.4). That is why C2 checks the merged line only. Every synthetic payslip passes C1 and C2 by construction, including underpaid ones: planted errors change hours or rates, and the lines are rebuilt. On synthetic data, a C1 or C2 failure therefore means an extraction error. On a real payslip it could be either, so the agent asks the user (stage 6) instead of deciding.

## 5. Framework and model

### 5.1 PydanticAI

Checked 2026-12-19 on PyPI and in the PydanticAI docs:

- **Version:** `pydantic-ai` and `pydantic-ai-slim` are both at **2.82.0** (released 2026-12-16). Requires Python ≥ 3.11 and `pydantic>=2.12`, so it fits our Python 3.12 and pydantic 2.14.
- **Install:** `uv add "pydantic-ai-slim[anthropic]"`. The `anthropic` extra needs `anthropic>=1.15.0,<3` (the latest `anthropic` on PyPI is 2.23.0). Per decision 6, `uv add` resolves the version, and the lock file records it.
- **Model:** `AnthropicModel("claude-opus-5-5", provider=AnthropicProvider(api_key=...))`, from `pydantic_ai.models.anthropic` and `pydantic_ai.providers.anthropic`. The string form `Agent("anthropic:claude-opus-5-5")` is equivalent. The docs' Anthropic model names include `claude-opus-5-5`, `claude-sonnet-5-5` and `claude-haiku-5-5`.
- **Settings:** `AnthropicModelSettings(anthropic_effort=..., anthropic_thinking=...)`.
- **Documents:** `BinaryContent(data=..., media_type="application/pdf")` for PDFs and `BinaryContent(..., media_type="image/jpeg")` for images. Anthropic accepts PNG, JPEG, GIF, WebP and PDF.
- **Structured output:** `Agent(..., output_type=PayslipExtraction)`.
- **Limits:** `UsageLimits` caps a run (`output_tokens_limit`, `request_limit` and others).
- **Usage:** `result.usage` gives a `RunUsage` with input and output tokens, requests and a best-effort `cost`.
- **Testing:** `pydantic_ai.models.ALLOW_MODEL_REQUESTS = False` blocks real calls; `FunctionModel` and `TestModel` stand in for the model; `Agent.override(model=...)` swaps it.

**To verify in 5c, before relying on it:** how PydanticAI asks Anthropic for structured output. Current Opus and Sonnet models reject a forced `tool_choice`, so the first recorded live call must show the output mode used works on the chosen model (question 8). Part 1 sets `NativeOutput` explicitly (decision 33); the first live call still has to confirm it.

### 5.2 Calls

There are **two calls per case, run in parallel:** one for the payslip, one for the roster, each with its own schema (question 3). The case's latency is the slower of the two.

- Thinking is adaptive at **low effort**. The task is copying, not reasoning, and effort is the main cost and latency lever.
- `UsageLimits` caps output tokens per call.
- At most one retry if the output fails schema validation, and every retry is logged.

### 5.3 Cost estimate

Prices are from the Anthropic pricing page, https://platform.claude.com/docs/en/about-claude/pricing (read 2026-12-19), in USD per million tokens:

| Model | Input | Output | Batch input / output |
|---|---|---|---|
| `claude-opus-5-5` | $4 | $20 | $2 / $10 |
| `claude-sonnet-5-5` | $2 | $10 | $1 / $5 |
| `claude-haiku-5-5` (prompts up to 100,000 tokens) | $0.10 | $0.50 | $0.05 / $0.25 |

**Token estimate per case.** Two documents, one page each.

- **Image cost:** from the vision docs, an image costs ⌈w/28⌉ × ⌈h/28⌉ visual tokens. These models are in the high-resolution tier, capped at a 2,576 px long edge and 4,784 tokens.
  - A 150 dpi A4 scan (1240 × 1754) is about 2,835 tokens.
  - A phone photo hits the 4,784 cap.
- **PDF cost:** from the PDF docs, each page costs up to 1,568 image tokens, plus "typically 1,500–3,000" text tokens (our pages are sparse).
- **Instructions and schema:** about 2,300 tokens a call. This is a guess until it is measured.
- **Output:** about 2,500–6,000 tokens a case: the JSON for both documents plus low-effort thinking. Also a guess.

So a case costs about **10,000–14,000 input tokens and 2,500–6,000 output tokens**:

| Model | Per case | One 200-case run |
|---|---|---|
| `claude-opus-5-5` | $0.09–0.18 | $18–35 |
| `claude-sonnet-5-5` | $0.045–0.09 | $9–18 |
| `claude-haiku-5-5` | about $0.002–0.004 | about $0.45–0.90 |

These are estimates. The first live run of 20 dev cases measures the real token counts, and the cost log (section 7.3) replaces this table. The Batch API halves cost, but its results arrive later, so it can't measure latency. It would only suit repeat runs that the cache doesn't already cover.

**Decided (decision 30):**

- Develop on `claude-opus-5-5` at low effort, in **20-case slices** (about $2–4 a slice at the estimate above), not full runs.
- Compare `claude-sonnet-5-5` and `claude-haiku-5-5` on the same 20 cases.
- Keep the cheapest model with **zero invented values and zero missed underpayments**.

## 6. Metrics

### 6.1 Field-level

Each field is scored against layer 2 truth after normalisation:

| Field type | Fields | Match rule |
|---|---|---|
| Dates | Period start and end, pay date, shift dates | Equal `date` |
| Times | Shift start, finish, break start and end | Equal `time` |
| Quantities | Line minutes, addition counts | Equal `int` |
| Money | Line rates, line amounts, gross | Equal `Decimal`, **to the cent; no tolerance** |
| Enums | Employment type, level, frequency, line kind | Equal |
| Codes and text | Employee code, employer code, classification | Equal string |
| Structure | Number of shifts, the set of line kinds | Equal |

Reported per field type:

- **Accuracy:** correct ÷ all fields.
- **Precision when answered:** correct ÷ fields given a value.
- **Abstention rate:** `NOT_SHOWN` or `UNREADABLE` ÷ all fields. This splits into:
  - right abstentions: the field really was left out or obscured (2.3);
  - wrong abstentions: it was legible.
- **Invention rate:** a value given for a field that was left out or obscured. **This is the worst error, and the target is zero.**

### 6.2 Case-level

- Share of cases with **every field exact**.
- Share of cases with **every money field exact to the cent**.
- Share of cases flagged by a check (section 4), split into true flags (a field really was wrong) and false flags.
- Each metric broken down by layout and by format (PDF, scan, photo).

### 6.3 Latency and cost

- Wall-clock time per case (both calls), **p50 and p95**. The plan's first guess is **p95 under 30 s**.
- Tokens and cost per case and per run.

### 6.4 Effect on the verdict

Extraction is judged by what it does to the final answer. Three verdicts are computed for each case:

- **V_expected:** the case's `expected_verdict`.
- **V_true:** the verdict computed by deterministic code from `agent_inputs(case)`. The roster is priced with `check_shift` and the expected payslip built as in synthetic design 4.3, then compared with the payslip. This should equal V_expected on every case; it is a sanity check of the pipeline, not of extraction.
- **V_extracted:** the same computation on `ExtractedInputs`. If a needed field is missing or a blocking check fails, it is `needs_confirmation` instead.

Every case where V_extracted ≠ V_expected while V_true = V_expected is an **extraction-caused verdict error**. These are reported by severity:

1. **Missed underpayment:** an underpaid case read as correct, e.g. a misread rate that hides the casual loading. The worst error; target zero.
2. **False alarm:** a correct case read as underpaid.
3. **Wrong amount:** underpaid in both, but the underpayment differs.
4. **Can't-check case read as checkable**, or the reverse.
5. **`needs_confirmation`:** safe but costly, because the user has to step in. Reported as a rate, not as an error.

The LLM's own reasoning and explanation come in a later stage. Here the verdict comes from code, so this measures extraction alone.

## 7. Tests and cost control

### 7.1 Unit tests (CI, no API calls)

Tests are written first, as always:

- parsers for each accepted format, including rejecting near misses such as `13:60` and `31/02`;
- loading-line merges;
- each check C1–C8;
- the metrics, on hand-made extraction results;
- the cache key and the cost log.

### 7.2 Agent tests with recorded responses

- A live run can save each model response, the structured output and its usage, as a **recording**: `tests/extraction/recordings/<model>/<case>-<doc>.json`, one folder per model so models never overwrite each other.
- Tests replay recordings through `FunctionModel`, so the agent code, the prompts' wiring and the output parsing are tested without the API.
- `tests/conftest.py` sets `models.ALLOW_MODEL_REQUESTS = False`, so any accidental real call fails the test. CI also has no key.
- Recordings contain only synthetic data. They carry MAPD rates, so decision 23 applies to them too.

### 7.3 Live runs

These use a separate command, never pytest:

```text
uv run python scripts/run_extraction.py --set dev --cases 20 --model claude-opus-5-5 [--no-cache] [--max-cost 5.00]
```

- **Response cache:** the key is `sha256(model, settings, prompt version, schema version, document bytes)`. Re-running an unchanged case is free. Changing the prompt or schema changes the key, so stale answers are never reused. The cache lives in `.cache/extraction/`, which is git-ignored.
- **Cost and token log per run:** `evals/runs/extraction/<run-id>/calls.jsonl` holds one line per call: case, document, model, input, output and cache tokens, latency, cost, and whether it came from the cache. `summary.json` holds the metrics and totals.
- **Cost is computed by code** from a committed price table, with its source URL and date in `data/SOURCES.md`. PydanticAI's `cost` is recorded alongside it as a cross-check.
- **`--max-cost`** stops a run before a call would push the total over the limit.
- **Every live run prints its estimated cost before the first call.** The estimate uses the cases, the model and the price table, and counts cached cases as free.
- **A full 200-case live run needs `--confirm-full-run`.** Without it, the command refuses any run of more than 20 cases. Development uses 20-case slices (decision 30).
- **Held-out set:** the command loads cases with `load_cases`, so `evals/heldout/` is refused without `--heldout`. A held-out run appends a row to `evals/heldout/RUNS.md`.

## 8. The API key

- The key goes in `.env` as `ANTHROPIC_API_KEY=...`. `.env` is already git-ignored.
- Only `src/award_agent/extraction/settings.py` reads it, with `dotenv_values(".env")` (from python-dotenv, a new dependency). That returns a dict and **doesn't touch `os.environ`**, so the key is never exported to the shell or to child processes.
- The key is passed straight to `AnthropicProvider(api_key=...)`, and held as a `SecretStr` until then.
- **Never printed or logged.** Logs, recordings, the cost log and error messages carry the model name, never the key or request headers. A test scans recordings and logs for `sk-ant` and fails if it finds one.
- If `.env` or the key is missing, the live command stops with a clear message before any call. Tests never need it.

## 9. Where files live

| Path | Contents | In git? |
|---|---|---|
| `src/award_agent/extraction/` | `models.py` (both layers), `normalise.py` (parsers, loading merge), `checks.py` (C1–C7), `agent.py` (the two PydanticAI agents and prompts), `settings.py` (the key), `cache.py`, `costs.py`, `verdict.py` (V_true, V_extracted), `score.py` (section 6 metrics), `run.py` (the command) | Yes |
| `src/award_agent/rendering/` (5b) | Layouts, formats, rendering truth | Yes |
| `scripts/render_documents.py`, `scripts/run_extraction.py` | Command-line entries | Yes |
| `data/synthetic/dev/rendered/` | PDFs and images plus truth sidecars and a render manifest | **No** (question 6) |
| `tests/extraction/` | Unit tests and recordings | Yes |
| `evals/runs/extraction/<run-id>/summary.json` | Metrics and cost per run | Yes |
| `evals/runs/extraction/<run-id>/calls.jsonl` | Per-call log | Yes (small; no key, no documents) |
| `.cache/extraction/` | Response cache | No (git-ignored) |
| `data/anthropic_prices.csv` | Price table used by `costs.py`, recorded in `data/SOURCES.md` | Yes |
| `.env` | The API key | No (already git-ignored) |

Rendered documents and recordings are MAPD-derived, like the dev set (decision 23).

## 10. Dependencies and decisions this design will need

Decisions 29–31 record the two-layer output, the models and how one is chosen, and the layout C rounding rule. The rendering libraries (reportlab, pypdfium2, Pillow) are decision 32 (stage 5b). `pydantic-ai-slim[anthropic]` and `python-dotenv` are decision 33 (stage 5c).

## 11. Decisions on the open questions (2026-12-19)

| # | Question | Decision |
|---|---|---|
| 1 | Which model? | **Changed:** develop on `claude-opus-5-5` at low effort in 20-case slices (about $2–4 a slice), not full runs. Compare `claude-sonnet-5-5` and `claude-haiku-5-5` on the same 20 cases. Keep the cheapest model with zero invented values and zero missed underpayments. At the section 5.3 estimate, a full 200-case run costs $18–35 on Opus, $9–18 on Sonnet and under $1 on Haiku (decision 30) |
| 2 | How many layouts? | Accepted: three payslip and three roster layouts, in three formats (2.1, 2.2) |
| 3 | One call per document or per case? | Accepted: one per document, in parallel (5.2) |
| 4 | Rosters showing only a break length | Accepted: left out of 5b; revisit in stage 6 |
| 5 | Deliberate gaps on needed fields | Accepted: about 10% of cases, expected outcome `needs_confirmation`, scored separately from the verdict mix (2.3) |
| 6 | Commit rendered documents? | Accepted: no; commit the renderer and its manifest, render locally (9) |
| 7 | Rendering libraries | Accepted: pure-Python PDF library, a PDF rasteriser and Pillow; exact packages picked and checked on PyPI in 5b |
| 8 | Structured output mode | Accepted: first in 5c, one recorded live call per model confirms it works |
| 9 | Separate penalty lines | Accepted: left out of 5b. Casual loading lines are in, with the rounding rule in 1.4 (decision 31) |
| 10 | The 30 s p95 target | Accepted: first guess; real target per format after the first 20-case run |
| 11 | Key in `.env` or `ant auth login` | Accepted: `.env`, read only by `settings.py` (8) |
| 12 | A check flag on synthetic data | Accepted: `needs_confirmation`, never a verdict (6.4) |

**Added with the answers:**
- **Layout C rounding.** The loading line's amount is set so base + loading equals the combined line exactly; C2 runs on merged lines; a test proves every layout C case merges to `agent_inputs(case)` to the cent (1.4, 2.1, 4; decision 31).
- **Live-run guards.** Every live run prints its estimated cost before the first call, and a full 200-case run needs `--confirm-full-run` (7.3).

## 12. As built (stage 5c part 1, 2026-12-19)

The code in `src/award_agent/extraction/` and `scripts/run_extraction.py`, tested with stand-in models only. No API call has been made.

- **Structured output.** `NativeOutput` for both agents, with at most one retry on a schema failure (decision 33). The agents have no tools. `PROMPT_VERSION` and `SCHEMA_VERSION` are 12-character hashes of the instructions and the JSON schemas, and both are in the cache key and the run summary.
- **Calls.** Low effort (`anthropic_effort="low"`), `max_tokens` 16,000, and `UsageLimits(request_limit=2, output_tokens_limit=32,000)`: one call plus one retry. The two documents of a case run in parallel; cases run one after another.
- **Money parser.** It accepts 2 to 4 decimal places for rates and amounts alike, and keeps the places. Check C7 then notes an amount without exactly 2. Section 1.4 said amounts must have exactly 2, but then an amount like `$227.240` would be unparseable and C7 could never fire.
- **Classification.** It comes from the payslip, or from the roster if the payslip's isn't legible. C5 also compares the two documents' classifications when both are read.
- **Breaks.** A break that is `not_shown` means the shift has no break. An `unreadable` break, or only one end of one, is a missing needed field.
- **Verdict (6.4).** `verdict.py` prices the roster with `check_shift`, rounds each payslip line once (synthetic design 4.3), and compares the expected gross with the printed gross: underpaid if the expected gross is higher, otherwise correct. Any can't-check shift makes the case can't-check. V_true equals V_expected on all 200 dev cases (tested).
- **Expected outcome.** A case with a gap in a needed field should come out as `needs_confirmation` (2.3). The scorer compares V_extracted with that, and with V_expected otherwise. Two effects were added to 6.4: `answered_despite_gap` (a verdict where it should have asked) and `pipeline_mismatch` (V_true ≠ V_expected, not extraction's fault).
- **What the scorer sees.** The agents get only the document bytes. The scorer reads `agent_inputs(case)`, the rendering truth and `score.answer_key(case)` (the expected verdict and underpayment): the only place the eval reads a case's answer.
- **The command.** `--set dev` only (the held-out set isn't offered). `--cases` and `--offset` pick a slice, or `--case-ids` names cases to run in the order given (not with `--offset`; more than 20 still needs `--confirm-full-run`). `--model` is one of the price table's models, and `--max-cost` defaults to $5.00. It prints the estimated cost, then needs the key only if a call will be made. Calls that fail stop the run; the error is logged with anything key-like removed.
- **Files.** `calls.jsonl` and `summary.json` go to `evals/runs/extraction/<run-id>/`. `--record` writes each document's responses (never the request or the document) to `tests/extraction/recordings/<model>/<case>-<doc>.json`. The cache is in `.cache/extraction/` (git-ignored).
- **Tests** (`tests/extraction/`, 160):
  - every parser, with near misses;
  - the loading merge, and checks C1–C8;
  - a perfect stand-in on all 200 dev cases: 100% of fields on both layers, and V_extracted equal to the expected outcome on every case, with 14 needs_confirmation, one per needed gap;
  - a consistent misread rate scored as a missed underpayment, and a lone misread rate caught by C2;
  - an invented value for a hidden field;
  - recording and replay;
  - the guards, the estimate, the cache, the costs;
  - a scan for `sk-ant` after a live-path run with a fake key.
- **Layer 1 text** (decision 35): en dash, em dash and hyphen count as the same character.
- **Model** (decision 34): Sonnet 5.5. It was 100% on both layers on all 200 dev cases, with no inventions; Haiku made row-alignment errors and inventions.
- **Check C8** (added 2026-12-20, after the full Haiku run): each meal break must lie inside its own shift, so that a break copied onto the wrong row is caught even on rosters that print no hours (decision 34).
