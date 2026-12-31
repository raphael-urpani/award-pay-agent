# Stage 7 design: version 1 live

Status: **approved 2026-12-25** (decisions 47 and 48), with the user's answers in section 8. No code and no API calls yet. Decisions 23, 34, 36–46 and the CLAUDE.md plan were read first.

Stage 7 has five parts, in this order:

1. the held-out evaluation (section 1);
2. the app: a FastAPI backend and a Streamlit front end (sections 2 and 3);
3. hosting (section 4);
4. licensing and the public repo (section 5);
5. the README and the demo video (section 6).

Tests and the budget are in section 7. Docker and AWS stay in stage 9.

---

## 1. The held-out evaluation (decision 42)

### 1.1 What runs

| Run | Model | Cases | How | Why |
|---|---|---|---|---|
| The agent | Extraction `claude-sonnet-5-5` (decision 34); explanation `claude-sonnet-5-5`, low effort (decision 37) | all 50 | normal calls, one case at a time | It is the product. Normal calls give the held-out latency (p95 under 30 s, design 6) |
| Baseline B | `claude-opus-5-5`, pay guide cached 1 h, prompt `a834c2dd93fc` | all 50 | `--no-batch`: sequential normal calls | The headline comparison. Batched requests missed the shared cache (decision 39, 2026-12-24 update) |
| Baseline A | – | – | not run | Decision 42 names only the agent and B. A's dev result (56.7%) already shows what the documents alone give |

- **Both run in the same session**, from one clean commit with frozen prompts (decision 42).
- **The judge doesn't run** (decision 46).
- **The simulated user is the main user**, the same as on the dev set. The "doesn't know" and injection runs were dev-only checks, and the scripted user is retired (decision 45).

### 1.2 The order

1. **You regenerate the held-out set** with your own seed (`docs/design/synthetic-data.md` section 15). This applies decision 45 to its July slot:
   ```
   uv run python scripts/generate_synthetic.py --set heldout --seed <YOUR SEED> --overwrite
   ```
   Add the regeneration row to `evals/heldout/RUNS.md` yourself, then commit `evals/heldout/` by name. I never open, read or summarise `evals/heldout/`, and that includes its diff.
2. **Stage 7a (code, test-first, stand-ins only):** the `--heldout` option described in 1.3. Committed, with CI green.
3. **The prompts are frozen at that commit.** The run refuses to start on a dirty working tree, or when any prompt or schema version differs from the dev recordings that CI replays.
4. **You run the two commands in 1.4 in one session.** I show the estimate and the budget first.
5. **The run appends one row to `evals/heldout/RUNS.md`.** The row holds: date, commit, prompt and schema versions, models and effort, and the section 6 metrics for both systems. It also holds cost, latency and the case count.
6. **The README takes its held-out row from that file** (section 6).

### 1.3 What `--heldout` adds (stage 7a)

- **The flag:** `scripts/run_agent_eval.py --live --heldout` and `scripts/run_baseline.py --live --heldout`. Without the flag the loader keeps refusing `evals/heldout/` (`load_cases(..., heldout=False)`, as now). The flag is refused together with `--replay`, `--batch`, `--case-ids`, `--offset`, `--user` and `--injection`.
- **Documents are rendered in memory** with `render_case` (`heldout.rendered_in_memory`), in their own format: the PDF, scan or photo bytes that `render_documents.py` would write, never written to disk. Nothing goes to `data/synthetic/.../rendered/`, and `scripts/render_documents.py` keeps refusing the held-out set.
- **Output is aggregate only.** The terminal shows the estimate, the budget, "k of n cases sent and recorded", the metrics table, the cost and the stop lines, with no case IDs, document text or explanation text. Every line goes through a redactor that replaces the loaded case IDs (and any `HO-dddd`) with "a held-out case". Uncommitted files in `evals/heldout/` are counted, not named. Anything shown to me in this session stays aggregate.
- **Per-case records go into `evals/heldout/live/`** (as built in stage 7a): the agent's extraction recordings in `live/agent/extraction/`, its explanations in `live/agent/explanation/`, baseline B's in `live/baseline/claude-opus-5-5/B/`, each run's summary in `live/runs/<run>/summary.json`, and `live/completed.json` once a system's run is complete. A complete run also adds a section to `evals/heldout/RUNS.md` (appended; the commit, versions, spend and the metrics table). They are yours to read. Nothing else reads them: CI never loads the held-out set, pytest only collects `tests/` (`testpaths`), ruff excludes `evals/heldout`, and a test watches the dev replays with an audit hook and finds no open or listing of `evals/heldout/`.
- **The held-out run has its own ledger and budget.** The ledger is `evals/heldout/live/spend.csv`, with the same columns as the stage 6 ledger (`set` is `heldout`), and the budget is $15.00 (`heldout.BUDGET`, section 7.3). The stage 6 ledger and its $25 stay closed.
- **It refuses to start**, before the key is read or anything is sent: on a dirty working tree (the run's own outputs, `evals/heldout/live/` and `evals/heldout/RUNS.md`, don't count, so a stopped run can resume and the baseline can follow the agent); if any held-out case's generator version isn't the code's; if the prompt or schema differs from the committed dev recordings CI replays (extraction and explanation for the agent, baseline B for the baseline); if `--cases` isn't every held-out case; and if that system's held-out run is already in `completed.json`.
- **Resume:** a run that stops (spend or rate limit, the budget) keeps what came back; the next run sends only the cases not yet recorded.
- **The cost guards are unchanged** (decision 39): the estimate and budget shown first, the typed confirmation, `--confirm-full-run`, `--max-cost`, the $0.22 / $0.11 per-case rules, the $0.25 Opus cache-miss stop, and the stop on spend and rate limits.
- **No second run:** a second `--heldout` run of the same system refuses, unless a new decision is recorded (decision 42: "any later held-out run needs a new decision").

### 1.4 The commands (after stage 7a)

```
uv run python scripts/run_agent_eval.py --live --heldout --cases 50 --model claude-sonnet-5-5 --confirm-full-run --max-cost 4.00
uv run python scripts/run_baseline.py --live --heldout --variant B --model claude-opus-5-5 --cases 50 --no-batch --confirm-full-run --max-cost 10.00
```

Stage 7a added `--heldout` (2026-12-25). The agent runs first, so baseline B's ungrounded-number count can use the agent's held-out extraction. The baseline needs the pay guide in `data/raw/`, so it runs on your machine.

### 1.5 The estimated cost

These figures are measured on the dev set. I can't know the held-out mix without opening it, so they assume it is like dev.

| Run | Per case, as measured on dev | Low | Central | High |
|---|---|---|---|---|
| Agent: extraction, 2 Sonnet calls, no cache | $0.032 (200-case Sonnet run: $5.16 for 322 fresh calls) | 1.60 | 1.60 | 2.40 (×1.5 for large photos) |
| Agent: explanation, normal calls | $0.0081 mean, $0.0142 max (71 normal calls) | 0.30 | 0.45 | 0.71 (all at max, plus retries) |
| Baseline B: the first call writes the 1 h cache | $0.95–$0.96 (2 measured writes) | 0.96 | 0.96 | 1.92 (a second write if the run passes an hour) |
| Baseline B: 49 calls reading the cache | $0.048 / $0.088 / $0.149 per case (min / mean / max of 55 cases) | 2.35 | 4.31 | 7.30 |
| **Total** | | **5.21** | **7.32** | **12.33** |

---

## 2. The app

### 2.1 Shape

> **Changed by decision 54 (2026-12-30):** on Streamlit Community Cloud the FastAPI app runs in the page's own process (`app/inprocess.py`, through Starlette's `TestClient`), with the same code behind it. There's one process, not two. The entrypoint is `src/award_agent/app/streamlit_app.py`. The local demo (`scripts/run_app.py`) keeps the two-process shape.

```
browser ──► Streamlit front end (UI only, no key)
                 │  HTTP, server to server, on localhost
                 ▼
            FastAPI backend (holds the API key, the spend cap, the rate limit)
                 │
                 ├─ demo mode: recorded responses, no network
                 └─ live mode: extraction + explanation calls to the Anthropic API
```

- **One container, two processes.** FastAPI listens on `127.0.0.1` only, and only Streamlit's port is public. The backend has no public route, so the cap and the rate limit can't be bypassed.
- **The backend wraps the existing code unchanged:**
  - `extract_case` and `normalise` (steps 1 and 2);
  - `run_on_inputs` (steps 3 to 7: checks, questions, engine, verdict, explanation);
  - the explainer with its grounding check, retry and template fallback.

  The LLM still never does pay maths.
- **New code lives in `src/award_agent/app/`:** `api.py` (FastAPI), `session.py`, `limits.py` (the cap and the rate limit) and `ui.py` (Streamlit).
- **New dependencies:** FastAPI, Uvicorn and Streamlit. They'd be added with `uv add` and recorded as decision 47. Versions get pinned when they're added.

### 2.2 How the question rounds become an exchange

The flow asks through a synchronous `User.answer(questions)` inside `run_on_inputs`, for up to 3 rounds. A web request can't wait inside that loop. The app instead **re-runs the deterministic part** each time the visitor answers:

- **`PausingUser(replies_so_far)`** answers round *n* from the stored replies if it has them. Otherwise it raises `NeedAnswers(round=n, questions=...)`.
- **`POST /checks`** takes the two documents and runs extraction once (2 LLM calls). It keeps layer 2 (`ExtractedInputs`) in the session, drops the document bytes, and calls `run_on_inputs` with a `PausingUser` holding no replies. The reply is either:
  - `{"status": "questions", "round": 1, "questions": [...]}`, where each question carries its code-written text, hint, answer type and "don't know" option (design 2); or
  - `{"status": "done", ...}`, with the structured result, the explanation, next steps and the notice.
- **`POST /checks/{id}/answers`** takes `{"round": n, "replies": [...]}`. It appends the replies and re-runs `run_on_inputs` from the stored layer 2 with all replies so far.
  - Steps 3 to 6 are deterministic code with no API calls, so re-running them is cheap and gives the same earlier rounds.
  - The explainer is called only after the last round, so there is one explanation call per check.
- **Stale rounds are refused:** a reply for a round other than the next one is refused (409).
- **`DELETE /checks/{id}`** ends a check early, and the session is dropped.
- **No change to the flow's logic.** One test runs the 200 dev cases with the main simulated user two ways, continuously and through `PausingUser` round by round, and requires identical rounds, outcome and result.

On screen, each round is a short form. A date, time, money or hours field shows the hint and its parsing errors, and "I don't know" is offered on every question. A reply that doesn't parse is asked again, as in the flow (`reask`). After the last round the page shows:

- the verdict headline;
- the explanation;
- the line table from the structured result;
- the clauses and next steps;
- the notice (3.3).

### 2.3 Demo mode (no API calls)

- **What it is:** five dev cases with committed recordings, one for each outcome:
  - correct;
  - underpaid on a rate;
  - hours paid on the wrong line;
  - needs confirmation (one question);
  - can't check.

  The visitor picks one and sees its payslip and roster. The documents are rendered in memory from the case, as the replay does.
- **How it runs:** extraction comes from `tests/extraction/recordings/claude-sonnet-5-5/` and the explanation from `tests/agent/recordings/claude-sonnet-5-5/`, through `replay_model` and `RecordedExplainer`. No network, no key and no spend.
- **The question case:** the visitor can answer it. The main user's recorded answer is offered first.
  - With that answer the recorded explanation is used.
  - Any other answer changes the explanation input, so the template explanation is shown, labelled "demo: template explanation, because no live call was made".
- **A test** runs every demo case with the network transport blocked.
- **The six files in `docs/samples/` aren't used:** each payslip and roster there comes from a different case. The demo is public under decision 48, with its attribution in the footer.

### 2.4 Live mode

> **Changed by decision 54 (2026-12-30), on Community Cloud:**
> - The daily cap is $1.00, and the totals are held in memory (no persistent disk), so a restart resets them. The workspace's $10 limit is the backstop.
> - There's no per-visitor limit, because the visitor's IP isn't reliably known there.
> - The key and the access code come from Streamlit's secrets (`st.secrets`).

- **Uploads:** one payslip and one roster, each PDF, JPEG or PNG.
  - The type is checked by sniffing the bytes, not by trusting the extension.
  - Up to 10 MB each, and a PDF up to 5 pages.
  - Anything else is refused before any API call.
- **The hard daily spend cap**, enforced in the backend:
  - **Reserve first:** before the extraction calls, the backend reserves the check's high estimate ($0.10: two Sonnet extraction calls on large photos, plus an explanation with its retry). It settles to the measured usage (`usage_cost`) when the calls return.
  - **Full cap:** if the day's spend plus open reservations would pass the cap, the request is refused (503: "Live checks are paused until midnight, Melbourne time. Try the demo."). The cap is **$2.00 a day and $10.00 a month** (decision 47); the monthly total is checked the same way.
  - **Survives a restart:** the day's total lives in a one-row SQLite file on a small persistent volume, so a restart doesn't reset it. Only dates and dollar amounts are stored.
  - **A backstop outside the code:** a separate Anthropic workspace and API key for the app, which you create with a **$10 spend limit** (decision 47).
- **The per-visitor rate limit**, also in the backend:
  - 3 checks an hour and 6 a day per visitor, and at most 2 live checks at once overall.
  - The visitor is identified by the client IP that the host's proxy puts in its forwarding header, passed on by Streamlit. Only the host's own header is trusted.
  - The IP is kept only as an HMAC with a salt that changes daily, held in memory. It is never logged or written.
- **A shared access code** you hand out sits in front of live mode at first (decision 47). The backend checks it with a constant-time comparison, and a wrong code counts against the visitor's rate limit. Demo mode needs no code.
- **The API key:**
  - It lives only in the host's secret store, as `ANTHROPIC_API_KEY` in the backend process.
  - Streamlit's process doesn't get it, and it is never in a response, a log or an error message.
  - Today's key loader reads `.env` with `dotenv_values` (decision 33). The server mode reads the environment instead; local runs keep `.env`.
  - Tests check that the key's value never appears in any response body or log line.

---

## 3. Privacy

### 3.1 Uploads stay in memory

- **No temp files:** FastAPI's multipart parser (Starlette) spools uploads over its 1 MB default to a temporary file on disk. The backend raises the spool limit to the upload cap, so a file is never written. A test patches `tempfile` and fails if any temporary file is opened during a check.
- **No disk:** the documents go from memory to the extraction calls and are never written: no upload folder, no cache, no recording. The extraction response cache (stage 5) is off in server mode.
- **Streamlit:** its uploader is expected to keep the bytes in the session's memory, and the UI posts them to the backend and then clears the widget. Whether it ever writes them to disk is checked against Streamlit's docs and code when the UI is built. **If it does, it is replaced** by a plain HTML upload form that posts straight to the backend (decision 47).

### 3.2 What happens to an upload when the request ends

| When | What is dropped |
|---|---|
| Extraction returns | The document bytes. Only layer 2 and the round state stay, in the session |
| The explanation is returned (status `done`) | The session: layer 2, the replies and the result. The page keeps its own copy for the visitor |
| The visitor leaves, cancels or deletes | The same, on `DELETE` or when the session expires 15 minutes after its last request |
| The process restarts | Everything; sessions aren't persisted |

- **Sessions** are held in an in-memory dict keyed by a random 128-bit ID. Nothing is shared between visitors.
- **What "dropped" means:** Python frees the objects. It doesn't wipe memory, and a host can swap it. The notice says "not stored", not "erased".

### 3.3 The notice (shown before upload, and with every result)

**Approved 2026-12-26**, with two additions to the draft: the adults-only sentence and the AI paragraph. The hosting sentence in "Your documents" was added with decision 54 and approved by the user on 2026-12-30; the usage-statistics sentence after it on 2026-12-31 (Community Cloud forces `browser.gatherUsageStats` on). The text lives in `src/award_agent/app/notice.py`, and a test pins it.

> **This is a checking aid, not legal advice.** Version 1 covers adult employees only. It doesn't check junior, apprentice or trainee rates, overtime or allowances, so don't rely on it for those. It checks pay under the Restaurant Industry Award 2020 [MA000119] for shifts from 1 July 2026 to 30 June 2027, in Victoria, for weekly and fortnightly pay periods. Some things it can't check, and it will say so.
>
> An AI model reads your documents; the pay calculations are done by code, not the AI. Check the figures before you act on them.
>
> **Your documents.** This app doesn't store your payslip or roster. They are held in memory while your check runs and dropped when it ends, or 15 minutes after your last step. The app runs on Streamlit Community Cloud, in the United States, so your documents pass through servers there. Streamlit, which hosts the app, also collects its own usage statistics about visits. To read them, the app sends them to Anthropic's Claude API. Anthropic says: "For Anthropic API users, we automatically delete inputs and outputs on our backend within 30 days of receipt or generation", except where it needs to keep them longer to enforce its Usage Policy or by law; and "By default, we will not use your inputs or outputs from our commercial products … to train our models." ([How long Anthropic stores data](https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data), [Is my data used for training](https://privacy.claude.com/en/articles/7996868-is-my-data-used-for-model-training).) Please don't upload documents you aren't comfortable sending.
>
> **Get an official answer.** Use the Fair Work Ombudsman's [Pay and Conditions Tool](https://calculate.fairwork.gov.au) and [pay guides](https://www.fairwork.gov.au/pay-and-wages/minimum-wages/pay-guides), or contact the Fair Work Ombudsman.
>
> **Rates:** Fair Work Commission, [Modern Awards Pay Database](https://www.fwc.gov.au/work-conditions/awards/modern-awards-pay-database), through the MAPD API, CC BY 4.0. The award prevails over this data if they differ. The Commission says the data is not guaranteed to be accurate, reliable, current or complete, and must be read with the award. The Commission doesn't endorse this app.

- **Where the quotes come from:**
  - Retention: https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data (last updated 1 July 2026). It lists four exceptions to the 30-day deletion: "When you use a service with longer retention under your control (e.g. Files API)", "When you and we have agreed otherwise (e.g. zero data retention agreement)", "If we need to retain them for longer to enforce our Usage Policy (UP)" and "In compliance with the law". For flagged content: "We retain inputs and outputs for up to 2 years and trust and safety classification scores for up to 7 years".
  - Training: https://privacy.claude.com/en/articles/7996868-is-my-data-used-for-model-training (last updated 18 August 2026).
  - The Commercial Terms (https://www.anthropic.com/legal/commercial-terms, effective 17 June 2025, section B): "Anthropic may not train models on Customer Content from Services."
  - All read 2026-12-25.
- **Which exceptions apply to the app:** it uses neither the Files API nor a zero-data-retention agreement, so only the Usage Policy and legal exceptions can apply. The notice names those two.
- **The two Fair Work links:** the tool's URL is as you gave it (Fair Work's pages refuse automated fetches). The pay guides URL is the one already in `data/SOURCES.md`.
- **The last paragraph** is the decision 48 attribution, and also goes in the app's footer.

### 3.4 Logs and traces

- **What a log line may hold:**
  - request ID, mode, endpoint and HTTP status;
  - outcome category (correct, underpaid, can't check, needs confirmation) and the number of rounds;
  - token counts, cost and latency;
  - the error class.
- **What it never holds:** document bytes or text, extracted values, replies, the explanation, the result, IP addresses, or the key.
- **No tracing:** PydanticAI instrumentation and Logfire stay off. Uvicorn's access log is replaced by the line above, because the default logs client IPs.
- **Tests plant a canary:** a unique string goes into a stand-in document's extracted fields and a reply. The test fails if it appears in any captured log record or response header. A separate test checks that no IP appears.

---

## 4. Hosting

> **Superseded by decision 54 (2026-12-30):** Fly.io is closing Sydney in 2027, and the user chose no paid hosting. The app goes on Streamlit Community Cloud, deployed from the public repo, with the backend in-process. The comparison below is kept as the record.

These facts were read on the providers' own pages on 2026-12-25. Prices are USD.

| | **Fly.io** | **Render** | **Railway** |
|---|---|---|---|
| Smallest fit (1 GB, both processes) | `shared-cpu-1x` 1 GB: **$6.70/month** running all month; 512 MB $3.69 ("our lowest-priced regions", Ashburn and Secaucus; "Machine prices vary by region") | Starter: 512 MB, "less than 1 CPU", **$7/month**; next, 2 GB and 1 CPU, $25/month. Hobby workspace "$0/month + compute" | Hobby **$5/month including $5 of usage**; RAM $10/GB-month, CPU $20/vCPU-month, billed per second |
| Free or idle | Scale to zero (`auto_stop_machines`), cold start "about 2 seconds or more"; a stopped machine costs $0.15/GB-month of rootfs; Free plan "$5 of usage every month" with a card | Free web service: 512 MB, 0.1 CPU, sleeps after 15 min idle, "about one minute" to wake, 750 free hours/month, ephemeral disk, no persistent disks | Trial: one-time $5 for 30 days; Free plan sleeps after 5–10 min without outbound traffic |
| Region near Melbourne | **Sydney (`syd`)** | Singapore (nearest; no Australian region) | Singapore (nearest; no Australian region) |
| Persistent volume for the spend counter | $0.15/GB-month | Paid instances only (Free "cannot" attach disks) | $0.15/GB-month |
| Egress | $0.04/GB in Asia Pacific and Oceania | 5 GB/month included on Hobby, then $0.15/GB | $0.05/GB |

Sources:
- Fly.io: https://docs.fly.io/about/pricing, https://docs.fly.io/launch/autostop-autostart, https://docs.fly.io/about/free-plan, https://docs.fly.io/reference/regions
- Render: https://render.com/pricing, https://render.com/docs/free, https://render.com/docs/regions
- Railway: https://railway.com/pricing, https://docs.railway.com/reference/pricing/plans, https://docs.railway.com/reference/deployment-regions

**Ruled out: Streamlit Community Cloud.**
- It hosts "all apps in the United States".
- A private repo gives a private app, with "only one private app at a time".
- It has no backend process to keep the key and the cap away from the UI.
- Its resource limits are dated February 2024.

(https://docs.streamlit.io/deploy/streamlit-community-cloud/status, …/share-your-app, …/manage-your-app.)

**Chosen (decision 47): Fly.io, one 1 GB machine in Sydney, scaling to zero, with a 1 GB volume.**
- **Latency:** Sydney is the only Australian region of the three, and Melbourne visitors are the users.
- **Cost:** scale to zero suits a portfolio demo: it costs close to nothing when idle, with about a 2-second cold start, against Render Free's minute. Even always on, it is about $6.70/month plus $0.15 for the volume, which the Free plan's $5/month usage partly covers.
- **The Sydney price isn't published.** Checked again on 2026-12-25 on https://docs.fly.io/about/pricing (and its `.md` copy), https://fly.io/pricing.md, https://fly.io/calculator and https://docs.fly.io/about/billing.md:
  - The regional table is rendered by script and came back empty.
  - The Markdown pricing page lists multipliers only for iad 1.000, lhr 1.135, fra 1.154, sjc 1.192, sin 1.269 and nrt 1.308.
  - The calculator lists `syd` without a price.

  Decision 47 therefore keeps Fly.io Sydney **subject to the price read from the Fly dashboard or CLI before deploying**. For reference, 1 GB at the dearest listed multiplier (Tokyo) is about $8.76 a month. If Sydney is well above that, the choice comes back to you.
- **Why 1 GB:** demo mode renders PDFs and images (reportlab, pypdfium2, Pillow), which is why I'm sizing at 1 GB, not 512 MB. I'll measure the real need in stage 7.

---

## 5. Licensing and history cleanup (decision 23)

### 5.1 What is derived from MAPD

Decision 23 lists:
- `data/processed/ma000119_*.csv`;
- `data/synthetic/`;
- `evals/heldout/`;
- `docs/samples/`.

The same reasoning also covers:
- every recording (`tests/extraction/recordings/`, `tests/agent/recordings/`, `tests/evals/recordings/`, and the archived ones in `evals/runs/`);
- the attempt texts in `tests/agent/data/`;
- the hand-worked fixtures (`tests/fixtures/`, all rates "match MAPD");
- test files that assert rates inline, such as "$32.13".

Stage 7 starts with a script that lists every tracked file containing any rate value from the two CSVs, so the list is complete rather than remembered. `data/processed/victorian_public_holidays_2019_2028.ics` is CC BY 4.0 and stays.

### 5.2 The route taken (decision 48)

- **Fair Work's reply:** the Commission replied to a query on 2026-12-25 but gave no legal interpretation, so decision 48 records our reading of the Terms of Use (https://developer.fwc.gov.au/terms-of-use), not a ruling:
  - clause 2 licenses "The information and materials we make available via the MAPD API" under CC BY 4.0;
  - clause 1.2 is about the API itself: its source code, copying and mirroring.
- **The steps:**
  1. You register at https://developer.fwc.gov.au/ for API access. The credentials stay on your machine, never in either repo.
  2. **A one-time fetch** (`scripts/fetch_mapd.py`, test-first with a stand-in transport) gets MA000119's rates from 1 July 2026 through the API. It records the endpoint, the date, the effective date and a hash of the response in `data/SOURCES.md`.
  3. **The minimal extract:** it writes only the rows the engine reads (the classifications, penalties and additions `src/award_agent/rules/` uses) in the shape the rate book loads.
  4. **The equality gate:** a test requires every value the engine uses to equal today's CSVs.
     - If they are equal, the dev set, recordings, fixtures and samples keep their values and are published as adaptations of CC BY data.
     - If not, the engine's inputs are rebuilt from the API data, and the derived files are regenerated and re-recorded under a new decision, priced first.
  5. **Attribution everywhere rates appear:** `NOTICE`, the README, `data/SOURCES.md`, the app's footer and the notice (3.3). The wording is in decision 48: the source and CC BY 4.0, a link to the MAPD, a changes note, the award prevails (clause 5.2), the Commission's accuracy disclaimer, and no endorsement (clause 3.3).
- **What isn't published:** the website downloads (`data/raw/`, decision 23), the API credentials and the Commission's email.
- **CI needs no secret.** The public repo carries the API-built extract, so the CI replay runs as it does now.

### 5.3 Route B as first designed (not taken)

Fetching the rates in every CI run and moving the recordings to private storage isn't needed: the API's information is licensed for republishing with attribution (decision 48).

### 5.4 Before the repo goes public

- **The held-out set is published after its one run** (decision 47), never before.
- **Decided: a fresh public repo** (decision 47). Its first commit is the cleaned tree. It leaves out:
  - `.env`;
  - `data/raw/`;
  - `docs/licensing/`;
  - the website-download CSVs (replaced by the API extract);
  - any file the 5.1 script finds that the API extract doesn't cover.
- **Two ways to publish:**

  | | Fresh public repo (chosen) | Rewrite this repo's history |
  |---|---|---|
  | How | Copy the cleaned tree into a new repo as one first commit; this private repo stays as the record | `git filter-repo` (`uvx git-filter-repo`) with `--invert-paths` over the 5.1 list, then force-push `main` |
  | Commit hashes | Old hashes keep their meaning, in the private repo | **Every commit from the first one touching those files gets a new hash.** About all of the 39 so far, since the CSVs came early |
  | References in the docs | Still valid (they name the private repo's commits) | CLAUDE.md, `docs/decisions.md` and `evals/heldout/RUNS.md` quote hashes (9550d6a, 9706042, 8a9fc50 …). They need rewriting from filter-repo's `commit-map` |
  | CI | The new repo's CI starts fresh | Old Actions runs stay attached to the old SHAs. Their logs can hold test output with rates, so delete them (`gh run delete`) |
  | Leftovers | None | GitHub keeps cached views and pull-request refs of old commits; removing them needs a GitHub Support request. Every clone must be re-cloned |

  The fresh repo needs no force-push, keeps the private history intact, and leaves nothing for GitHub to purge.

---

## 6. The README and the demo video

### 6.1 What the README shows

1. **A one-paragraph pitch and the scope** (the 3.3 notice wording), plus a link to the live demo.
2. **An architecture picture:** the fixed workflow (documents → extraction → checks → questions → engine → verdict → explanation → grounding), with "the LLM never does pay maths" on the engine box. It's drawn as a static SVG committed to `docs/`.
3. **The headline table: the agent against the baselines,** on the same cases:

   | | Agent | Baseline B (Opus 5.5 + pay guide) | Baseline A (Sonnet 5.5, documents only) |
   |---|---|---|---|
   | Dev, 60 / 30 cases: verdicts | 100% | 98.3% (59/60) | 56.7% (17/30) |
   | Missed underpayments | 0 | 0 | 2 |
   | Amounts exact | 100% | 32/33 | 8/17 |
   | Numbers not in the result or documents (found nowhere) | 0 | 83 | 93 (29 cases) |
   | Cost per check | ~$0.04 | ~$0.12 | ~$0.025 |
   | Latency p95 | 8.2 s | 36.1 s | – |
   | **Held-out, 50 cases** | from RUNS.md | from RUNS.md | not run |

   With it, three honest notes:
   - the data is synthetic;
   - baseline B was given the official pay guide;
   - the 13 baseline-A differences are explained in one line each (decision 39's update).
4. **A chart:** verdict accuracy and missed underpayments by system, as a bar chart PNG built by a script from the replay output, so it can be regenerated.
5. **Two screenshots:** a question round, and an underpaid result with its line table.
6. **What isn't checked** (can't-check reasons) and the future work (decision 46: the judge, the labels, the role check).
7. **How to run:** demo mode locally with no key; tests; the replay.

A sample payslip next to its result can go in too, with the decision 48 attribution under it.

### 6.2 Shot list for a 2-minute video

| # | Time | Shot | Voice-over |
|---|---|---|---|
| 1 | 0:00–0:10 | A phone photo of a payslip and a roster on a table | "Hospitality workers are often underpaid. Checking a payslip against the award by hand is hard." |
| 2 | 0:10–0:25 | The app's home page: the notice, then the demo or upload choice | "This checks a payslip under the Restaurant Industry Award. It's a checking aid, not legal advice." |
| 3 | 0:25–0:45 | Upload the two documents (demo case: hours paid on the wrong line); the progress state | "Claude reads the documents, and code checks what it read." |
| 4 | 0:45–1:00 | The question round: one field unreadable, the hint, the answer typed | "When something can't be read, it asks instead of guessing." |
| 5 | 1:00–1:20 | The result: headline, line table, parts sentence, clause and next steps | "The amounts come from a rules engine priced from the Fair Work database. The LLM only explains them, and every number is checked." |
| 6 | 1:20–1:40 | The README table and chart: agent against both baselines | "On the same cases, a frontier model with the pay guide got 59 of 60. With the documents alone, 17 of 30." |
| 7 | 1:40–1:52 | The CI summary: replay, thresholds passed | "Every push replays 200 cases with no API calls, and fails on any missed underpayment." |
| 8 | 1:52–2:00 | The repo link and the Fair Work links | "Code, evals and design notes are on GitHub." |

It's recorded in demo mode, so it costs nothing and shows no real data.

---

## 7. Tests and the stage 7 budget

### 7.1 What gets tested, and how (test-first, stand-ins, no API calls)

- **The flow through the API:** FastAPI's `TestClient`, with `FunctionModel` stand-ins for extraction and explanation. It covers:
  - upload → questions → answers → done;
  - a parse error re-asked;
  - "don't know";
  - 3 rounds, then the end;
  - cancel, expiry, and stale or replayed rounds (409);
  - can't check.
- **`PausingUser` matches the continuous run** on all 200 dev cases (2.2).
- **Demo mode:** every demo case runs with the network transport blocked, and the recorded explanations are used for the recorded answers.
- **The spend cap:** clock and ledger injected. It covers reserve and settle, refusal at the cap, the reset at Melbourne midnight, surviving a restart (SQLite), and two checks at once not both passing the cap.
- **The rate limit:** per visitor per hour and per day, the global limit of 2 at once, an untrusted forwarding header ignored, and the IP never stored in clear.
- **Uploads:**
  - type sniffing;
  - size and page caps, checked before any call;
  - no temporary file (`tempfile` patched);
  - document bytes gone from the session after extraction.
- **Privacy:**
  - the canary string never appears in logs or headers;
  - no IP in logs;
  - the key's value never appears in responses or logs;
  - the backend bound to `127.0.0.1`.
- **The UI:** Streamlit's `AppTest` drives the pages: notice shown, demo pick, question form, result, and the cap-reached message.
- **The held-out option (stage 7a):**
  - refused without `--heldout`, and with any refused option;
  - aggregate-only output;
  - its own ledger and budget;
  - refusal on a dirty tree or mismatched versions;
  - refusal of a second run.

  All on a stand-in held-out folder in `tmp_path`, never `evals/heldout/`.
- **Licensing (decision 48):** the fetch script against a stand-in transport, and the equality gate (API-built values equal the committed CSVs). The gate runs on your machine after the one real fetch.
- **CI:** unchanged (decision 41), plus the new unit tests. No API calls.

### 7.2 Live testing

- **What:** after deploy, a smoke test of live mode on dev documents only, rendered locally and uploaded (synthetic, so no personal data). It covers 10 checks over the five outcomes, one cap-reached check with the cap set to $0.05, and a rate-limit check. About 10 × $0.04 = **$0.40**, under $1.00 with retries.
- **Where it counts:** in a third ledger, `evals/spend/stage7-ledger.csv`.
- **The rule doesn't change:** I don't start live calls; you ask for them in the session, naming the cases and the model.

### 7.3 Budget

| Item | Low | Central | High | Cap |
|---|---|---|---|---|
| Held-out run (1.5) | 5.21 | 7.32 | 12.33 | **$15.00** |
| Live smoke tests (7.2) | 0.40 | 0.60 | 1.00 | **$2.00** |
| **Stage 7 API total** | **5.61** | **7.92** | **13.33** | **$17.00** (decision 47) |
| Public live mode (behind the access code) | – | – | $2.00/day | **$10.00 a month**, enforced in the backend and by the workspace's $10 limit |
| Hosting (Fly.io, 4) | ~$0.15/month idle | | ~$6.85/month always on at the Ashburn price; Sydney to be read before deploying | before the $5 Free-plan usage |

---

## 8. The questions, decided (2026-12-25)

1. **Held-out run:** the agent and baseline B only (decision 47).
2. **Licensing:** settled by Fair Work's reply of 2026-12-25 and decision 48. The rates for the public repo are fetched once through the MAPD API, under CC BY 4.0 with attribution.
3. **The API terms:** our reading, recorded as such in decision 48 (not legal advice). Clause 1.2 covers the API itself, and clause 6 is an indemnity on resupply.
4. **Publishing:** a fresh public repo. The held-out set may be published after its one run.
5. **Access:** live mode behind a shared access code at first; demo mode open.
6. **Caps:** $2 a day and $10 a month; 3 checks an hour and 6 a day per visitor.
7. **Backstop:** you create a separate Anthropic workspace and key with a $10 limit.
8. **Anthropic's terms:** checked and quoted with links in the notice (3.3).
9. **The uploader:** replaced by a plain form if it writes to disk.
10. **The notice:** shown to you before it's final (the draft is in 3.3). The Pay and Conditions Tool is https://calculate.fairwork.gov.au (fairwork.gov.au/pact).
11. **Hosting:** Fly.io in Sydney, subject to the Sydney price, which Fly's pages don't publish (section 4).
12. **Decisions:** 47 (the app, the held-out run, the budget) and 48 (licensing).
13. **Budget:** $17 for stage 7: $15 for the held-out run and $2 for smoke tests.
