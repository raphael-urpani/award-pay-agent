"""The version 1 held-out run (decisions 42 and 47; docs/design/app.md 1).

    uv run python scripts/run_agent_eval.py --live --heldout --cases 50 --model claude-sonnet-5-5 --confirm-full-run
    uv run python scripts/run_baseline.py --live --heldout --variant B --model claude-opus-5-5 --cases 50 --no-batch --confirm-full-run

The agent and baseline B run once each on every held-out case, by normal
calls one at a time. Before anything is sent, a run refuses to start:
- on a dirty working tree, so the run belongs to one commit (the run's own
  outputs, evals/heldout/live/ and evals/heldout/RUNS.md, don't count);
- if the held-out set's generator version isn't the code's;
- if the prompt or schema differs from the committed dev recordings that CI
  replays (the prompts are frozen);
- if a held-out run of the same system is already recorded.

Documents are rendered in memory, in their own format (PDF, scan or photo);
nothing is written outside evals/heldout/live/ except the RUNS.md section.
The agent's extraction is live (the dev recordings are for dev cases only).

Only totals are printed: the estimate and the budget, a count of cases done,
the metrics table and the stop line. No case ID or document text is printed:
every line goes through a redactor first. Per-case records stay in
evals/heldout/live/ for the user; nothing else reads them.

The held-out run has its own ledger (evals/heldout/live/spend.csv) and its
own $15 budget (decision 47). Stage 6's ledger and $25 are not touched.

A run that stops (a rate limit, the budget) resumes: cases already recorded
aren't sent again. A completed run is marked in evals/heldout/live/
completed.json and adds a section to evals/heldout/RUNS.md; another run of
that system is then refused (decision 42: it needs a new decision).
"""

import asyncio
import json
import re
import subprocess
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from award_agent.agent.explain import PROMPT_VERSION as EXPLAIN_PROMPT_VERSION
from award_agent.agent.explain import SCHEMA_VERSION as EXPLAIN_SCHEMA_VERSION
from award_agent.agent.explain import Explainer
from award_agent.agent.flow import run_on_inputs
from award_agent.evals.batching import (
    LIMIT_ERRORS,
    CaseCalls,
    gather_or_stop,
    max_call_cost,
    max_sent_after_first,
    refusal_line,
    run_in_chunks,
)
from award_agent.evals.metrics import (
    BASELINE_ROWS,
    metrics_table,
    summarise,
    threshold_failures,
)
from award_agent.evals.simulated_user import MainUser
from award_agent.evals.spend import (
    EXTRACTION_RECORDINGS,
    GUIDE_WRITE,
    BudgetError,
    BudgetStop,
    Ledger,
    SpendTracker,
    explanation_estimate,
    extraction_estimate,
    usd,
)
from award_agent.extraction.agent import (
    PROMPT_VERSION,
    SCHEMA_VERSION,
    Document,
    extract_case,
    live_model,
    replay_model,
)
from award_agent.extraction.costs import Usage, load_prices, scrub, usage_cost
from award_agent.extraction.settings import MissingKeyError, load_api_key
from award_agent.synthetic.load import agent_inputs
from award_agent.synthetic.models import GENERATOR_VERSION

REPO_ROOT = Path(__file__).resolve().parents[3]
BUDGET = Decimal("15.00")
HELDOUT_PREFIX = "evals/heldout/"
OUTPUTS = ("evals/heldout/live/", "evals/heldout/RUNS.md")  # the run's own
EXTRACTION_MODEL = "claude-sonnet-5-5"  # decision 34
OPUS = "claude-opus-5-5"
LABELS = {"agent": "agent", "baseline-B": "baseline B"}


class HeldoutTracker(SpendTracker):
    """The held-out run's own ledger and $15 budget (decision 47)."""

    SET = "heldout"
    LABEL = "Held-out budget {budget} (version 1, decision 47; not stage 6's)"

    def __init__(self, ledger: Ledger, *, run: str, max_cost=None, prices=None):
        if not ledger.path.is_file():
            ledger.create()
        super().__init__(
            ledger,
            run=run,
            set_name="heldout",
            budget=BUDGET,
            max_cost=max_cost,
            prices=prices,
        )


# --- Before anything is sent ------------------------------------------------------


def default_git(args: Sequence[str]) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout


def dirty_paths(git: Callable[[Sequence[str]], str]) -> list[str]:
    """Uncommitted paths, apart from the run's own outputs."""
    paths = []
    for line in git(["status", "--porcelain=v1", "--untracked-files=all"]).splitlines():
        if not line.strip():
            continue
        path = line[3:].split(" -> ")[-1].strip().strip('"')
        if path.startswith(OUTPUTS[0]) or path == OUTPUTS[1]:
            continue
        paths.append(path)
    return paths


def _dirty_text(paths: Sequence[str]) -> str:
    """Names outside evals/heldout/; inside it, a count only (no case IDs)."""
    held = [p for p in paths if p.startswith(HELDOUT_PREFIX)]
    other = [p for p in paths if not p.startswith(HELDOUT_PREFIX)]
    parts = []
    if other:
        more = f" and {len(other) - 5} more" if len(other) > 5 else ""
        parts.append(", ".join(other[:5]) + more)
    if held:
        parts.append(
            f"{len(held)} file{'s' if len(held) != 1 else ''} in evals/heldout/"
        )
    return "; ".join(parts)


def _frozen_folders(frozen: dict | None) -> dict[str, Path]:
    from award_agent.evals.baseline import RECORDINGS
    from award_agent.evals.replay import EXPLANATION_RECORDINGS

    folders = {
        "extraction": EXTRACTION_RECORDINGS,
        "explanation": EXPLANATION_RECORDINGS,
        "baseline": RECORDINGS / OPUS / "B",
    }
    return folders | {k: Path(v) for k, v in (frozen or {}).items()}


def _checks(system: str) -> list[tuple[str, str, tuple[str, str]]]:
    from award_agent.evals.baseline import PROMPT_VERSION as BASELINE_PROMPTS
    from award_agent.evals.baseline import SCHEMA_VERSION as BASELINE_SCHEMA

    if system == "agent":
        return [
            ("extraction", "DEV-*.json", (PROMPT_VERSION, SCHEMA_VERSION)),
            (
                "explanation",
                "DEV-[0-9][0-9][0-9][0-9]-explanation.json",
                (EXPLAIN_PROMPT_VERSION, EXPLAIN_SCHEMA_VERSION),
            ),
        ]
    return [("baseline", "DEV-*.json", (BASELINE_PROMPTS["B"], BASELINE_SCHEMA))]


def frozen_problems(system: str, cases, frozen: dict | None = None) -> list[str]:
    problems = []
    versions = sorted({c.meta.generator_version for c in cases})
    if versions != [GENERATOR_VERSION]:
        problems.append(
            f"the held-out set's generator version ({', '.join(versions)}) isn't the "
            f"code's ({GENERATOR_VERSION}): regenerate it first "
            "(docs/design/synthetic-data.md section 15)"
        )
    folders = _frozen_folders(frozen)
    for name, pattern, want in _checks(system):
        files = sorted(folders[name].glob(pattern))
        if not files:
            problems.append(
                f"no committed dev {name} recordings to check the prompt against"
            )
            continue
        bad = 0
        for path in files:
            record = json.loads(path.read_text(encoding="utf-8"))
            bad += (record.get("prompt_version"), record.get("schema_version")) != want
        if bad:
            problems.append(
                f"the {name} prompt or schema differs from {bad} of the {len(files)} "
                f"committed dev {name} recordings that CI replays: the prompts are "
                "frozen for the held-out run (decision 42)"
            )
    return problems


def completed(live_dir: Path, system: str) -> dict | None:
    path = Path(live_dir) / "completed.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8")).get(system)


def _mark_completed(live_dir: Path, system: str, entry: dict) -> None:
    path = Path(live_dir) / "completed.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data[system] = entry
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def preflight(
    system: str, cases, n: int, *, git, live_dir: Path, frozen: dict | None
) -> list[str]:
    problems = []
    done = completed(live_dir, system)
    if done:
        problems.append(
            f"a held-out run of the {LABELS[system]} is already recorded (run "
            f"{done['run']}, {done['date']}): decision 42 allows one, and another "
            "needs a new decision"
        )
    dirty = dirty_paths(git)
    if dirty:
        problems.append(
            f"the working tree has uncommitted changes ({_dirty_text(dirty)}): commit "
            "them first, so the run belongs to one commit"
        )
    problems += frozen_problems(system, cases, frozen)
    if n != len(cases):
        problems.append(
            f"--cases must be all {len(cases)} held-out cases (decision 42), not {n}"
        )
    return problems


# --- Output: totals only ----------------------------------------------------------


class Redactor:
    """Every printed line, with case IDs taken out."""

    def __init__(self, case_ids: Iterable[str], out: Callable[[str], None]) -> None:
        ids = sorted(set(case_ids), key=len, reverse=True)
        names = "|".join(re.escape(i) for i in ids)
        self.pattern = re.compile(rf"\b(?:{names + '|' if names else ''}HO-\d{{4}})\b")
        self.out = out

    def __call__(self, line: str) -> None:
        self.out(self.pattern.sub("a held-out case", line))


# --- Documents, in memory ---------------------------------------------------------


def rendered_in_memory(rate_book) -> Callable:
    """Each case's documents as render_documents.py would write them (PDF,
    scan or photo), and their truth, built in memory and never written. The
    same shape as extraction.run.rendered_documents' loader."""
    from award_agent.extraction.run import KINDS, MEDIA, TRUTH
    from award_agent.rendering.render import render_case

    cache: dict[str, dict] = {}

    def load(case) -> dict:
        if case.case_id not in cache:
            files = render_case(case.case_id, agent_inputs(case), rate_book).files
            docs = {}
            for kind in KINDS:
                (name,) = [
                    n for n in files if n.split(".")[0] == kind and n.count(".") == 1
                ]
                truth = TRUTH[kind].model_validate_json(files[f"{kind}.truth.json"])
                ext = name[len(kind) :]
                docs[kind] = (Document(kind, files[name], MEDIA[ext]), truth)
            cache[case.case_id] = docs
        return cache[case.case_id]

    return load


# --- Shared ending ----------------------------------------------------------------


def _run_id(system: str, model: str) -> str:
    return f"{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}-heldout-{system}-{model}"


def _confirm(tracker, estimate, what, n, model, env_file, confirm, say):
    """The header, the budget, the key and the typed confirmation. Returns
    the key, or None if the run doesn't start."""
    for line in tracker.header(estimate, what):
        say(line)
    try:
        tracker.check_start(estimate)
    except BudgetError as e:
        say(f"Stopped: {e}")
        return None
    try:
        key = load_api_key(env_file)
    except MissingKeyError as e:
        say(f"Stopped before the first call: {scrub(str(e))}")
        return None
    phrase = f"send {n} held-out case{'s' if n != 1 else ''} to {model}"
    if (
        confirm(f'Type "{phrase}" to send, or anything else to stop: ').strip()
        != phrase
    ):
        say("Not confirmed: nothing was sent.")
        return None
    return key


def _finish(
    *,
    system,
    cases,
    recorded,
    table,
    failures,
    stopped,
    stale,
    say,
    live_dir,
    heldout_dir,
    run_id,
    git,
    details,
    records,
) -> int:
    ledger = Ledger(Path(live_dir) / "spend.csv")
    total = ledger.spent() if ledger.path.is_file() else Decimal(0)
    spent_run = (
        sum(
            (Decimal(r["cost_usd"]) for r in ledger.rows() if r["run"] == run_id),
            Decimal(0),
        )
        if ledger.path.is_file()
        else Decimal(0)
    )
    say(f"## Held-out run: the {LABELS[system]} (totals only, no case IDs)")
    say(table)
    say(
        "\n".join(f"- FAIL: {f}" for f in failures)
        if failures
        else "All thresholds passed."
    )
    say(
        f"{len(recorded)} of {len(cases)} held-out cases recorded. This run spent "
        f"{usd(spent_run)}; held-out total {usd(total)} of {usd(BUDGET)}"
    )
    if stopped:
        say(f"Stopped: {stopped}")
    run_dir = Path(live_dir) / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "summary.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "system": system,
                "stopped": stopped,
                "stale": list(stale),
                "failures": failures,
                "details": details,
                "cases": [r.model_dump(mode="json") for r in records],
            },
            indent=2,
            default=str,
        )
        + "\n",
        encoding="utf-8",
    )
    if stopped or stale or len(recorded) != len(cases):
        return 1
    commit = git(["rev-parse", "HEAD"]).strip()
    today = date.today().isoformat()
    _mark_completed(
        live_dir,
        system,
        {"run": run_id, "date": today, "commit": commit, **details},
    )
    with (Path(heldout_dir) / "RUNS.md").open("a", encoding="utf-8") as f:
        f.write(
            f"\n## Version 1 held-out run: {LABELS[system]}, {today}\n\n"
            f"- Run `{run_id}`, commit `{commit[:12]}`, {len(cases)} cases, "
            f"generator version {GENERATOR_VERSION}.\n"
            + "".join(f"- {k}: {v}\n" for k, v in details.items())
            + f"- Held-out spend after this run: {usd(total)} of {usd(BUDGET)}.\n\n"
            + table
            + "\n\n"
            + (
                "\n".join(f"- FAIL: {x}" for x in failures)
                if failures
                else "All thresholds passed."
            )
            + "\n"
        )
    say(f"Recorded as the version 1 held-out run of the {LABELS[system]} in RUNS.md")
    return 0


# --- The agent --------------------------------------------------------------------


def _extraction_usage(result) -> Usage:
    return Usage(
        input_tokens=result.input_tokens
        - result.cache_read_tokens
        - result.cache_write_tokens,
        output_tokens=result.output_tokens,
        cache_read_tokens=result.cache_read_tokens,
        cache_write_5m_tokens=result.cache_write_tokens,
        requests=result.requests,
    )


def run_agent_heldout(
    args,
    cases,
    *,
    rate_book,
    calendar,
    make_model,
    confirm,
    out,
    env_file: Path,
    heldout_dir: Path,
    git,
    frozen: dict | None = None,
) -> int:
    from award_agent.evals.live import (
        _extraction_models,
        _write_extraction,
        write_explanation,
    )
    from award_agent.evals.replay import replay_cases
    from award_agent.extraction.normalise import normalise

    say = Redactor((c.case_id for c in cases), out)
    live_dir = Path(heldout_dir) / "live"
    ext_dir = live_dir / "agent" / "extraction"
    exp_dir = live_dir / "agent" / "explanation"
    problems = preflight(
        "agent", cases, args.cases, git=git, live_dir=live_dir, frozen=frozen
    )
    if problems:
        for p in problems:
            say(f"Refused: {p}")
        say("Nothing was sent.")
        return 2

    def extraction_of(case):
        return _extraction_models(case.case_id, ext_dir)

    def explained(case) -> bool:
        path = exp_dir / f"{case.case_id}-explanation.json"
        if not path.is_file():
            return False
        record = json.loads(path.read_text(encoding="utf-8"))
        return (record["prompt_version"], record["schema_version"]) == (
            EXPLAIN_PROMPT_VERSION,
            EXPLAIN_SCHEMA_VERSION,
        )

    def done(case) -> bool:
        return not isinstance(extraction_of(case), str) and explained(case)

    todo = [c for c in cases if not done(c)]
    run_id = _run_id("agent", args.model)
    stopped = None
    if todo:
        if len(todo) < len(cases):
            say(
                f"{len(cases) - len(todo)} of {len(cases)} held-out cases are recorded already: sending the other {len(todo)}"
            )
        prices = load_prices()
        price = prices[args.model]
        fresh = [c for c in todo if isinstance(extraction_of(c), str)]
        per_extraction = extraction_estimate(
            prices[EXTRACTION_MODEL], EXTRACTION_RECORDINGS
        )
        estimate = per_extraction.times(len(fresh)) + explanation_estimate(
            price, len(todo), batch=False
        )
        tracker = HeldoutTracker(
            Ledger(live_dir / "spend.csv"), run=run_id, max_cost=args.max_cost
        )
        n = len(todo)
        what = (
            f"the agent on {n} held-out case{'s' if n != 1 else ''} ({len(fresh)} "
            f"extraction{'s' if len(fresh) != 1 else ''} and {n} explanation"
            f"{'s' if n != 1 else ''}, normal calls, one case at a time)"
        )
        key = _confirm(tracker, estimate, what, n, args.model, env_file, confirm, say)
        if key is None:
            return 2
        explain_model = (
            make_model(args.model, "explanation")
            if make_model
            else live_model(args.model, key)
        )
        if make_model:
            extractors = make_model(EXTRACTION_MODEL, "extraction")
        else:
            m = live_model(EXTRACTION_MODEL, key)
            extractors = {"payslip": m, "roster": m}
        bound = (
            per_extraction.high + explanation_estimate(price, 1, batch=False).high * 2
        )
        render = rendered_in_memory(rate_book)

        async def one(case) -> None:
            docs = render(case)
            payslip, roster = docs["payslip"][0], docs["roster"][0]
            recorded = extraction_of(case)
            if isinstance(recorded, str):
                extraction = await extract_case(payslip, roster, extractors)
                for kind in ("payslip", "roster"):
                    result = getattr(extraction, kind)
                    tracker.record(
                        model=EXTRACTION_MODEL,
                        kind="extraction",
                        case_id=case.case_id,
                        usage=_extraction_usage(result),
                        batch=False,
                    )
                for kind in ("payslip", "roster"):
                    _write_extraction(
                        ext_dir,
                        f"{case.case_id}-{kind}.json",
                        case.case_id,
                        kind,
                        EXTRACTION_MODEL,
                        getattr(extraction, kind),
                    )
            else:
                extraction = await extract_case(payslip, roster, recorded)
            x = normalise(extraction.payslip.output, extraction.roster.output)
            run = await run_on_inputs(
                x,
                user=MainUser(agent_inputs(case)),
                rate_book=rate_book,
                calendar=calendar,
                explainer=Explainer(explain_model),
                extraction=extraction,
            )
            for usage in run.explanation.calls:
                tracker.record(
                    model=args.model,
                    kind="explanation",
                    case_id=case.case_id,
                    usage=usage,
                    batch=False,
                )
            write_explanation(
                exp_dir / f"{case.case_id}-explanation.json",
                case_id=case.case_id,
                user="main",
                model=args.model,
                run=run,
                batch=False,
            )

        for count, case in enumerate(todo, start=1):
            try:
                tracker.guard(bound, "the next held-out case")
            except BudgetStop as e:
                stopped = str(e)
                break
            try:
                asyncio.run(one(case))
            except LIMIT_ERRORS as e:
                stopped = refusal_line(e, case.case_id)
                break
            say(f"{count} of {n} cases sent and recorded")
    else:
        say(f"All {len(cases)} held-out cases are recorded already: scoring them")

    recorded = [c for c in cases if done(c)]
    records, stale = replay_cases(
        recorded,
        rate_book=rate_book,
        calendar=calendar,
        extraction_dir=ext_dir,
        explanation_dir=exp_dir,
    )
    summary = summarise(records) if records else None
    table = metrics_table(summary) if summary else "(no cases recorded)"
    failures = (
        threshold_failures(summary, accepted=None, stale=stale) if summary else []
    )
    return _finish(
        system="agent",
        cases=cases,
        recorded=recorded,
        table=table,
        failures=failures,
        stopped=stopped,
        stale=stale,
        say=say,
        live_dir=live_dir,
        heldout_dir=heldout_dir,
        run_id=run_id,
        git=git,
        details={
            "extraction": f"{EXTRACTION_MODEL}, low effort, prompt {PROMPT_VERSION}, schema {SCHEMA_VERSION}",
            "explanation": f"{args.model}, low effort, prompt {EXPLAIN_PROMPT_VERSION}, schema {EXPLAIN_SCHEMA_VERSION}",
            "user": "the main simulated user",
        },
        records=records,
    )


# --- Baseline B -------------------------------------------------------------------


def run_baseline_heldout(
    args,
    cases,
    *,
    guide: bytes,
    rate_book,
    calendar,
    make_model,
    confirm,
    out,
    env_file: Path,
    heldout_dir: Path,
    git,
    stage6_ledger: Path,
    frozen: dict | None = None,
) -> int:
    from award_agent.evals.baseline import (
        PROMPT_VERSION as BASELINE_PROMPTS,
    )
    from award_agent.evals.baseline import (
        SCHEMA_VERSION as BASELINE_SCHEMA,
    )
    from award_agent.evals.baseline import (
        _documents_and_truth,
        run_baseline_case,
        score_baseline,
        ungrounded_numbers,
    )
    from award_agent.evals.baseline_run import (
        CHUNK,
        _current,
        engine_result,
        estimate_no_batch,
        recording_path,
        write_record,
    )

    say = Redactor((c.case_id for c in cases), out)
    live_dir = Path(heldout_dir) / "live"
    rec_dir = live_dir / "baseline"
    problems = preflight(
        "baseline-B", cases, args.cases, git=git, live_dir=live_dir, frozen=frozen
    )
    if problems:
        for p in problems:
            say(f"Refused: {p}")
        say("Nothing was sent.")
        return 2
    by_id = {c.case_id: c for c in cases}
    render = rendered_in_memory(rate_book)

    def docs(case):
        return _documents_and_truth(case, rate_book, calendar, render)

    def path_of(case_id):
        return recording_path(rec_dir, args.model, "B", case_id)

    def done(case_id) -> bool:
        p = path_of(case_id)
        return p.is_file() and _current(json.loads(p.read_text(encoding="utf-8")), "B")

    todo = [c.case_id for c in cases if not done(c.case_id)]
    run_id = _run_id("baseline-B", args.model)
    stopped = None
    prices = load_prices()
    price = prices[args.model]
    if todo:
        if len(todo) < len(cases):
            say(
                f"{len(cases) - len(todo)} of {len(cases)} held-out cases are recorded already: sending the other {len(todo)}"
            )
        n = len(todo)
        estimate = estimate_no_batch(
            price, Ledger(stage6_ledger).rows(), args.model, "B", n
        )
        tracker = HeldoutTracker(
            Ledger(live_dir / "spend.csv"), run=run_id, max_cost=args.max_cost
        )
        what = (
            f"baseline B on {args.model}, {n} held-out case{'s' if n != 1 else ''}, normal "
            "calls one at a time (from stage 6's measured calls)"
        )
        key = _confirm(tracker, estimate, what, n, args.model, env_file, confirm, say)
        if key is None:
            return 2
        model = (
            make_model(args.model, "baseline")
            if make_model
            else live_model(args.model, key)
        )
        sent = {"n": 0}

        async def one(case_id) -> CaseCalls:
            case = by_id[case_id]
            payslip, roster, holidays, _, _ = docs(case)
            run = await run_baseline_case(
                "B",
                payslip,
                roster,
                holidays,
                guide,
                model,
                user=MainUser(agent_inputs(case)),
            )
            write_record(
                path_of(case_id),
                case_id=case_id,
                variant="B",
                model=args.model,
                run=run,
                batch=False,
            )
            sent["n"] += 1
            say(f"{sent['n']} of {n} cases sent and recorded")
            return CaseCalls(case_id=case_id, calls=run.calls)

        async def send(case_ids, batch):
            return await gather_or_stop(case_ids, one)

        report = asyncio.run(
            run_in_chunks(
                todo,
                send,
                tracker=tracker,
                price=price,
                model=args.model,
                kind="baseline",
                case_bound=GUIDE_WRITE.cost(price, batch=False).high * 2,
                normal_first=n,
                chunk_size=CHUNK,
                min_cache_hit=None,
                max_call_cost=max_call_cost(args.model),
                out=lambda line: None,  # per-call lines name cases: not printed
                max_sent_after_first=max_sent_after_first(args.model),
            )
        )
        stopped = report.stopped
    else:
        say(f"All {len(cases)} held-out cases are recorded already: scoring them")

    records, missing_result = [], 0
    agent_extraction = live_dir / "agent" / "extraction"
    recorded = [c for c in cases if done(c.case_id)]
    for case in recorded:
        record = json.loads(path_of(case.case_id).read_text(encoding="utf-8"))
        payslip, roster, holidays, p_truth, r_truth = docs(case)
        run = asyncio.run(
            run_baseline_case(
                "B",
                payslip,
                roster,
                holidays,
                guide,
                replay_model(json.dumps(record["responses"])),
                user=MainUser(agent_inputs(case)),
            )
        )
        cost = sum(
            (
                usage_cost(
                    prices[record["model"]], Usage(**u), batch=bool(record["batch"])
                )
                for u in record["calls"]
            ),
            Decimal(0),
        )
        ungrounded = None
        if run.answer is not None:
            try:
                result = engine_result(case, rate_book, calendar, agent_extraction)
                ungrounded = len(
                    ungrounded_numbers(run.answer.explanation, result, p_truth, r_truth)
                )
            except FileNotFoundError:
                missing_result += 1
        records.append(
            score_baseline(
                case,
                run,
                cost=cost,
                latency_s=record["latency_s"],
                ungrounded=ungrounded,
            )
        )
    if missing_result:
        say(
            f"Ungrounded numbers not counted for {missing_result} case"
            f"{'s' if missing_result != 1 else ''}: run the agent's held-out run first"
        )
    summary = summarise(records) if records else None
    table = (
        metrics_table(summary, rows=BASELINE_ROWS) if summary else "(no cases recorded)"
    )
    failures = threshold_failures(summary, accepted=None, stale=()) if summary else []
    return _finish(
        system="baseline-B",
        cases=cases,
        recorded=recorded,
        table=table,
        failures=failures,
        stopped=stopped,
        stale=(),
        say=say,
        live_dir=live_dir,
        heldout_dir=heldout_dir,
        run_id=run_id,
        git=git,
        details={
            "baseline": f"variant B, {args.model}, high effort, adaptive thinking, the pay guide cached 1 h, prompt {BASELINE_PROMPTS['B']}, schema {BASELINE_SCHEMA}",
            "user": "the main simulated user (one follow-up round)",
        },
        records=records,
    )


# --- The fair ungrounded-number split (totals only) -------------------------------

WRITERS = ("Baseline B (Opus)", "Agent")
CLAUSE = re.compile(r"clauses?\s", re.IGNORECASE)


def explanation_text(path: Path) -> str | None:
    """The explanation in a recorded explanation call, or None."""
    if not path.is_file():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    for part in record["responses"][-1]["parts"]:
        content = part.get("content")
        if isinstance(content, str):
            try:
                return json.loads(content).get("explanation", content)
            except (ValueError, AttributeError):
                return content
    return None


def ungrounded_table(
    heldout_dir: Path, *, sources, guide: bytes, rate_book, calendar
) -> list[str]:
    """The ungrounded-number split over the held-out set, for baseline B and
    the agent: counts only, never the numbers themselves or a case ID (they
    could carry held-out values). "Wrong clause numbers" are the clause
    numbers found nowhere. Ungrounded numbers are checked against the engine's
    result from the agent's held-out extraction, as on the dev set."""
    from collections import Counter
    from datetime import timedelta

    from award_agent.evals.baseline import (
        _documents_and_truth,
        run_baseline_case,
        ungrounded_numbers,
    )
    from award_agent.evals.baseline_run import engine_result, recording_path
    from award_agent.evals.ungrounded_split import split_ungrounded
    from award_agent.synthetic.load import load_cases

    live = Path(heldout_dir) / "live"
    render = rendered_in_memory(rate_book)
    totals = {w: Counter() for w in WRITERS}
    for case in load_cases(heldout_dir, heldout=True):
        payslip, roster, holidays, p_truth, r_truth = _documents_and_truth(
            case, rate_book, calendar, render
        )
        texts = {
            "Agent": explanation_text(
                live / "agent" / "explanation" / f"{case.case_id}-explanation.json"
            )
        }
        path = recording_path(live / "baseline", OPUS, "B", case.case_id)
        texts["Baseline B (Opus)"] = None
        if path.is_file():
            record = json.loads(path.read_text(encoding="utf-8"))
            run = asyncio.run(
                run_baseline_case(
                    "B",
                    payslip,
                    roster,
                    holidays,
                    guide,
                    replay_model(json.dumps(record["responses"])),
                    user=MainUser(agent_inputs(case)),
                )
            )
            texts["Baseline B (Opus)"] = run.answer.explanation if run.answer else None
        try:
            result = engine_result(
                case, rate_book, calendar, live / "agent" / "extraction"
            )
        except FileNotFoundError:
            result = None
        pp = agent_inputs(case).pay_period
        dates = {
            pp.start + timedelta(days=d) for d in range((pp.end - pp.start).days + 2)
        }
        for who, text in texts.items():
            if text is None or result is None:
                totals[who]["not recorded"] += 1
                continue
            totals[who]["cases"] += 1
            found = ungrounded_numbers(text, result, p_truth, r_truth)
            s = split_ungrounded(text, found, sources, dates)
            totals[who]["sources"] += len(s.in_sources)
            totals[who]["invented"] += len(s.invented)
            totals[who]["clauses"] += sum(bool(CLAUSE.match(i)) for i in s.invented)
            totals[who]["case_dates"] += len(s.case_dates)
    rows = (
        ("Cases", ("cases",)),
        (
            "Not in the result or documents, as counted",
            ("sources", "invented", "case_dates"),
        ),
        ("in the pay guide or award (true, not ours)", ("sources",)),
        ("found nowhere (own working or invented)", ("invented",)),
        ("of which wrong clause numbers", ("clauses",)),
        ("a date of the case after all (taken out)", ("case_dates",)),
        ("Not recorded", ("not recorded",)),
    )
    lines = ["| | " + " | ".join(WRITERS) + " |", "|---" * (len(WRITERS) + 1) + "|"]
    for label, keys in rows:
        vals = [sum(totals[w][k] for k in keys) for w in WRITERS]
        lines.append(f"| {label} | " + " | ".join(str(v) for v in vals) + " |")
    return lines
