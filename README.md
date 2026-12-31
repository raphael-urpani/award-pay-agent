![Check your pay: the AI reads it, the code does the maths](docs/assets/banner.png)

<h3 align="center"><a href="https://award-pay-agent.streamlit.app/">Try the live demo →</a></h3>

<p align="center">
<a href="https://github.com/raphael-urpani/award-pay-agent/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/raphael-urpani/award-pay-agent/actions/workflows/ci.yml/badge.svg"></a>
<img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-3776AB">
<a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-6a8d00"></a>
</p>

An AI agent that checks Australian hospitality payslips: Claude reads the
payslip and roster (PDF, scan or phone photo), and a deterministic rules engine
checks the pay against the Restaurant Industry Award 2020, line by line.

<table>
<tr>
<td align="center" width="33%"><h2>50/50</h2>held-out verdicts right,<br>every underpayment amount exact</td>
<td align="center" width="33%"><h2>0 vs 79</h2>numbers with no source:<br>this agent vs baseline B</td>
<td align="center" width="33%"><h2>~$0.04</h2>a check, end to end<br>($0.043 on the held-out set)</td>
</tr>
</table>

## Why it matters

[In August 2026, Fair Work Ombudsman surprise inspections found 22 of 28
Hobart fast food, restaurant and café businesses non-compliant, most often for
underpaying base rates (20 businesses) and penalty rates (18); the Ombudsman
recovered more than $129,000 for 180 workers.](https://www.fairwork.gov.au/newsroom/media-releases/2026-media-releases/august-2026/20260804-hobart-fast-food-restaurants-and-cafes-inspections-results-media-release)
The Ombudsman says it has ['consistently found fast food, restaurant and café
employers across the nation to be at high risk of
non-compliance'](https://www.fairwork.gov.au/newsroom/media-releases/2026-media-releases/november-2026/20261113-operation-resonance-melbourne-inspections-fwo-ato-media-release).
Penalty rates and base rates are exactly what this app checks.

Not legal advice: for an official answer, use the Fair Work Ombudsman's
[Pay and Conditions Tool](https://calculate.fairwork.gov.au). Demo mode is
open to anyone and makes no API calls; live mode needs an access code.

## Architecture

![The pipeline in two rows. 1. Read: payslip and roster, extraction (AI), checks C1–C8, with questions to the user on a gap or mismatch. 2. Check and explain: rules engine, verdict, explanation (AI), grounding check, then the result, or the template if rejected twice.](docs/assets/architecture.png)

**Lime: the AI** (it reads and it explains). **Dark: code** (it checks,
asks, calculates and decides). The model never calculates a rate or a total
and never chooses the verdict; it has no tools and chooses no step.

## Engineering highlights

- **1,400+ tests, written test-first.** CI runs them and replays the whole
  evaluation from recorded model responses on every push, with no API calls.
- **Evaluation-driven development.** 200 synthetic cases with known answers,
  rendered as PDFs, scans and phone photos; every prompt and check change was
  measured on them. The extraction model was chosen on measured accuracy and
  cost across three models, and check C8 was added after a misread on a full
  run.
- **A held-out set, run once.** 50 cases from a private seed, never seen
  during development, run once at a frozen commit.
- **Prompt-injection test.** A payslip printed with an instruction to ignore
  your instructions: the extraction model has no tools, the explanation sees
  no document text beyond line labels, and the recorded run is replayed in CI.
- **Grounding check.** Every number, date and clause in an explanation must
  come from the engine's result, with no made-up advice; one retry, then a
  template (held-out: 0 rejections, 0 fallbacks).
- **Privacy tested, not promised.** An audit hook fails the tests if an upload
  touches the disk; logs carry fixed fields only, checked with canary values.
- **Spend caps.** Live mode reserves the cost before any call: $1 a day, $10
  a month and 2 checks at once, behind an access code, with a $10 limit on the
  API workspace as the backstop.
- **Licensing checked.** The rates were fetched through the Fair Work
  Commission's MAPD API under CC BY 4.0, read against its Terms of Use
  (decision 48), with the attribution in `NOTICE`; a test checks that the code
  reads rates from that one folder only.

| An underpaid result | A phone-photo case |
|---|---|
| ![Underpaid](docs/screenshots/02-result-underpaid-DEV-0050.png) | ![Photo case](docs/screenshots/08-result-photo-case-DEV-0001.png) |

## Results

All cases are synthetic, generated with known answers
(`docs/design/synthetic-data.md`), and rendered as PDFs, scans and phone
photos.

**Dev set, 200 cases** (`data/synthetic/dev/`):
- Extraction (Sonnet 5.5): 100% of fields on both layers, 0 inventions, all 96
  deliberate gaps correctly left blank.
- End to end: 200/200 verdicts, 0 missed underpayments, 0 false alarms.
- Explanations: all 200 pass the code checks; 2 needed the retry, 0 fell back
  to the template.

**Against baselines** (the same documents, one model call, no engine):

| | Cases | Verdicts | Amounts exact | Missed underpayments | Numbers not grounded in the result |
|---|---|---|---|---|---|
| This agent | 60 | 60/60 | 33/33 | 0 | 0 |
| Baseline B: Opus 5.5 with the pay guide | 60 | 59/60 | 32/33 | 0 | 253 (83 found nowhere) |
| Baseline A: Sonnet 5.5, documents only | 30 | 17/30 | 8/17 | 2 | 192 |

Baseline B's one error under-reported a worker's underpayment by $244.53 (it
used 47.5 hours instead of 57); across all 110 cases where it had the pay
guide, that was its only wrong verdict or amount.

**Held-out set, 50 cases, one run** (generated with a private seed, never seen
during development):

| | Verdicts | Missed | False alarms | Cost a case | Median time |
|---|---|---|---|---|---|
| This agent | 50/50 | 0 | 0 | $0.043 | 11.1 s |
| Baseline B | 50/50 | 0 | 0 | $0.102 | 22.6 s |

Every underpayment amount was exact for both. Baseline B's explanations held
204 numbers not grounded in the result, 79 found nowhere (54 of them wrong
clause numbers); the agent's held 0. The agent asked the user a question in
12% of held-out cases (baseline B: 2%), because it asks rather than guesses
when it can't read a value. **The held-out cases are available on
request.**

All API spend: $10.13 for the dev-set runs and $7.24 for the held-out run.

## What the evaluation caught

- The baseline was right on two July cases where our own answer key was
  wrong. New rates apply from the first full pay period starting on or after
  1 July, and a payslip's own period settles that, so we fixed the rule
  (decision 45) and regenerated the dev answers.
- Baseline B cited clause numbers that don't exist for what it described (54
  wrong clause numbers on the held-out set), while every clause the agent
  cites comes from a checked table.

<details>
<summary><b>How it works</b></summary>

1. **Extraction.** Claude Sonnet 5.5 reads the payslip and the roster (PDF,
   scan or phone photo) into a fixed schema. It may say a field isn't shown or
   can't be read; it is never asked to guess.
2. **Checks C1 to C8** test the extracted values against each other (dates,
   totals, meal breaks inside their shifts, and so on).
3. **Questions.** Anything missing or inconsistent becomes a plain question
   for the user, for up to three rounds.
4. **The rules engine** (`src/award_agent/rules/`) prices every shift from the
   award's rates: ordinary hours, weekend and public holiday penalties,
   late-night and early-morning additions. It is deterministic: 20 hand-worked
   shifts match to the cent, and 2 more are correctly "can't check".
5. **The verdict:** correct, underpaid (by how much, line by line), can't
   check (and why), or needs confirmation.
6. **The explanation.** Sonnet writes it from the engine's result only. A
   grounding check rejects any number, date or clause that isn't in the
   result, any made-up advice and any contradiction of the verdict. One retry,
   then a template.

</details>

<details>
<summary><b>More screenshots</b></summary>

| The demo page | A question round | The live page and its notice |
|---|---|---|
| ![The demo page](docs/screenshots/01-demo-page.png) | ![Question](docs/screenshots/03-question-DEV-0055.png) | ![Live page](docs/screenshots/05-live-page-notice-and-upload.png) |

</details>

<details>
<summary><b>What it doesn't check</b></summary>

Version 1 covers adult employees under the Restaurant Industry Award 2020, in
Victoria, for shifts from 1 July 2026 to 30 June 2027, paid weekly or
fortnightly. It doesn't check junior, apprentice or trainee rates, overtime,
allowances, monthly pay periods or minimum engagements, and says so when a
case needs one of them.

</details>

<details>
<summary><b>Privacy</b></summary>

Uploads are held in memory only and dropped when the check ends (tested with
an audit hook: nothing is written to disk). Logs hold no document content,
values, replies or IP addresses. The documents are sent to Anthropic's API to
be read. The app is hosted on Streamlit Community Cloud in the United States.
Live mode is capped at $1 a day and $10 a month.

</details>

<details>
<summary><b>Run it locally</b></summary>

```
uv sync
uv run pytest                                            # no API calls
uv run python scripts/run_agent_eval.py --replay         # the eval, from recordings
uv run python scripts/run_app.py --demo                  # the demo app
```

Live runs need an Anthropic API key in a git-ignored `.env`; every live
command shows its cost estimate first and asks for confirmation.

</details>

## Design and decisions

- `docs/design/`: the rules engine, the synthetic data, extraction, the agent
  and the app.
- `docs/decisions.md`: every design decision, with its reasons.

## Data, licences and attribution

The code is under the MIT licence (`LICENSE`). The rates are from the Fair
Work Commission's Modern Awards Pay Database, obtained through the MAPD API
under CC BY 4.0; see `NOTICE` for the full attribution, the changes made and
the other licences, and `data/SOURCES.md` for every source file.
