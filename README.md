# award-pay-agent

[![CI](https://github.com/raphael-urpani/award-pay-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/raphael-urpani/award-pay-agent/actions/workflows/ci.yml)

A checking aid for Australian hospitality payslips. It reads a payslip and its
roster, and checks the pay against the Restaurant Industry Award 2020
[MA000119]. **The AI reads the documents; code does the pay maths.** No rate,
penalty or total is ever calculated by the model.

It is not legal advice. For an official answer, use the Fair Work Ombudsman's
[Pay and Conditions Tool](https://calculate.fairwork.gov.au).

**Live app:** [award-pay-agent.streamlit.app](https://award-pay-agent.streamlit.app/).
Demo mode is open to anyone and makes no API calls; live mode needs an access
code.

![The demo page](docs/screenshots/01-demo-page.png)

## How it works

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

| An underpaid result | A question round |
|---|---|
| ![Underpaid](docs/screenshots/02-result-underpaid-DEV-0050.png) | ![Question](docs/screenshots/03-question-DEV-0055.png) |

| A phone-photo case | The live page and its notice |
|---|---|
| ![Photo case](docs/screenshots/08-result-photo-case-DEV-0001.png) | ![Live page](docs/screenshots/05-live-page-notice-and-upload.png) |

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

## What it doesn't check

Version 1 covers adult employees under the Restaurant Industry Award 2020, in
Victoria, for shifts from 1 July 2026 to 30 June 2027, paid weekly or
fortnightly. It doesn't check junior, apprentice or trainee rates, overtime,
allowances, monthly pay periods or minimum engagements, and says so when a
case needs one of them.

## Privacy

Uploads are held in memory only and dropped when the check ends (tested with
an audit hook: nothing is written to disk). Logs hold no document content,
values, replies or IP addresses. The documents are sent to Anthropic's API to
be read. The app is hosted on Streamlit Community Cloud in the United States.
Live mode is capped at $1 a day and $10 a month.

## Run it locally

```
uv sync
uv run pytest                                            # no API calls
uv run python scripts/run_agent_eval.py --replay         # the eval, from recordings
uv run python scripts/run_app.py --demo                  # the demo app
```

Live runs need an Anthropic API key in a git-ignored `.env`; every live
command shows its cost estimate first and asks for confirmation.

## Design and decisions

- `docs/design/`: the rules engine, the synthetic data, extraction, the agent
  and the app.
- `docs/decisions.md`: every design decision, with its reasons.

## Data, licences and attribution

The code is under the MIT licence (`LICENSE`). The rates are from the Fair
Work Commission's Modern Awards Pay Database, obtained through the MAPD API
under CC BY 4.0; see `NOTICE` for the full attribution, the changes made and
the other licences, and `data/SOURCES.md` for every source file.
