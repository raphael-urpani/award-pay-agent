"""scripts/run_baseline.py: the baseline's live run and its replay (design
5.2 and 6.2; decision 39).

    uv run python scripts/run_baseline.py --live --variant B --model claude-opus-5-5 --cases 60 --confirm-full-run
    uv run python scripts/run_baseline.py --replay --variant B --model claude-opus-5-5 --cases 60

Cases are the committed 60-case subset (evals/baseline/subset.json), in its
order; variant A takes the first 30 only.

Live, variant B: the first 5 cases go one at a time as normal calls (they
write the pay guide to the 1-hour cache and measure latency); the plan for
the rest is then recomputed from their real tokens; the rest go by batch in
chunks of 5. After each chunk the run stops if fewer than 80% of its
requests read the cached guide, or if any Opus call cost more than $0.22.
Variant A has no guide to cache, so it goes by batch from the first case.

Each case's responses are recorded to tests/evals/recordings/baseline/
<model>/<variant>/<case>.json as soon as they come back, so a stopped run
resumes where it stopped: cases already recorded aren't sent again.

The baseline sees the rendered documents, the holiday line and the guide
only: never agent_inputs, engine output or the answer key. The simulated
user that answers a "need_information" follow-up reads agent_inputs, as it
does for the agent.
"""

import argparse
import asyncio
import json
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from award_agent.agent.explain import Explainer
from award_agent.agent.flow import run_agent
from award_agent.evals.baseline import (
    GUIDE_PATH,
    PROMPT_VERSION,
    RECORDINGS,
    SCHEMA_VERSION,
    GuideMissing,
    _documents_and_truth,
    load_guide,
    run_baseline_case,
    score_baseline,
    ungrounded_numbers,
)
from award_agent.evals.batching import (
    HIT_SHARE,
    MIN_CACHE_HIT,
    CaseCalls,
    gather_or_stop,
    max_call_cost,
    max_sent_after_first,
    run_in_chunks,
)
from award_agent.evals.live import _extraction_models
from award_agent.evals.metrics import BASELINE_ROWS, metrics_table, summarise
from award_agent.evals.simulated_user import MainUser
from award_agent.evals.spend import (
    BASELINE_DOCS,
    EXTRACTION_RECORDINGS,
    GUIDE_READ,
    GUIDE_WRITE,
    LEDGER,
    OPUS,
    BudgetError,
    Estimate,
    Ledger,
    SpendTracker,
    baseline_estimate,
    usd,
)
from award_agent.evals.subset import load_subset
from award_agent.extraction.agent import Document, live_model, replay_model
from award_agent.extraction.costs import (
    Usage,
    batch_equivalent_cost,
    load_prices,
    scrub,
    usage_cost,
)
from award_agent.extraction.settings import ENV_FILE, MissingKeyError, load_api_key
from award_agent.synthetic.load import HELDOUT_DIR, agent_inputs, load_cases

REPO_ROOT = Path(__file__).resolve().parents[3]
DEV_DIR = REPO_ROOT / "data" / "synthetic" / "dev"
RENDERED = DEV_DIR / "rendered"
RUNS_DIR = REPO_ROOT / "evals" / "runs" / "baseline"
NORMAL_FIRST = 5
CHUNK = 5
VARIANT_A_CASES = 30


def parse_options(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="scripts/run_baseline.py",
        description="The one-call baseline on the 60-case dev subset (design 5).",
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="calls the API")
    mode.add_argument("--replay", action="store_true", help="from the recordings")
    p.add_argument("--variant", choices=["A", "B"], required=True)
    p.add_argument("--model", choices=sorted(load_prices()), required=True)
    p.add_argument("--cases", type=int, required=True, help="the first N of the subset")
    p.add_argument("--max-cost", type=Decimal, default=None, help="USD")
    p.add_argument("--confirm-full-run", action="store_true")
    p.add_argument(
        "--no-batch",
        action="store_true",
        help="the cases not yet recorded as normal calls, one at a time (variant B)",
    )
    p.add_argument(
        "--heldout",
        action="store_true",
        help="the version 1 held-out run (decision 42): every held-out case, once",
    )
    args = p.parse_args(argv)
    if args.no_batch and args.variant != "B":
        p.error("--no-batch is for variant B (the cached pay guide)")
    if args.heldout:
        if not args.live:
            p.error("--heldout is a live run: use it with --live")
        if args.variant != "B" or args.model != OPUS or not args.no_batch:
            p.error(
                f"--heldout is baseline B on {OPUS} by normal calls (decision 47): "
                f"--variant B --model {OPUS} --no-batch"
            )
    else:
        limit = VARIANT_A_CASES if args.variant == "A" else len(load_subset())
        if not 1 <= args.cases <= limit:
            p.error(f"variant {args.variant} runs on 1 to {limit} cases of the subset")
    if args.live and args.cases > 20 and not args.confirm_full_run:
        p.error("a run of more than 20 cases needs --confirm-full-run")
    return args


def _rules():
    from award_agent.evals.replay import _rules as rules

    return rules()


def recording_path(folder: Path, model: str, variant: str, case_id: str) -> Path:
    return Path(folder) / model / variant / f"{case_id}.json"


def _current(record: dict, variant: str) -> bool:
    return (record.get("prompt_version"), record.get("schema_version")) == (
        PROMPT_VERSION[variant],
        SCHEMA_VERSION,
    )


def write_record(path: Path, *, case_id, variant, model, run, batch: bool) -> None:
    total = sum(run.calls, Usage(requests=0))
    record = {
        "case_id": case_id,
        "variant": variant,
        "model": model,
        "prompt_version": PROMPT_VERSION[variant],
        "schema_version": SCHEMA_VERSION,
        "batch": batch,
        "followed_up": run.followed_up,
        "unanswered": run.unanswered,
        "unanswered_reason": run.unanswered_reason,
        "latency_s": round(run.latency_s, 3),
        "usage": total.model_dump(),
        "calls": [c.model_dump() for c in run.calls],
        "recorded_on": date.today().isoformat(),
        "responses": json.loads(run.recording),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        scrub(json.dumps(record, indent=2, sort_keys=True)) + "\n", encoding="utf-8"
    )


def recompute_from(price, variant: str) -> Callable[[list[Usage], int], Estimate]:
    """The rest of the run from the normal calls' real tokens: each by batch,
    reading the cache. Low, central, high: the cheapest, mean and dearest."""

    def recompute(calls: list[Usage], rest: int) -> Estimate:
        costs = sorted(batch_equivalent_cost(price, u) for u in calls)
        return Estimate(
            low=costs[0], central=sum(costs) / len(costs), high=costs[-1]
        ).times(rest)

    return recompute


def main(
    argv: Sequence[str] | None = None,
    *,
    make_model=None,
    confirm=input,
    out=print,
    env_file: Path = ENV_FILE,
    ledger_path: Path = LEDGER,
    recordings_dir: Path = RECORDINGS,
    guide_path: Path = GUIDE_PATH,
    documents="rendered",
    batching=None,
    runs_dir: Path = RUNS_DIR,
    heldout_dir: Path = HELDOUT_DIR,
    git=None,
    frozen: dict | None = None,
) -> int:
    args = parse_options(argv)
    rate_book, calendar = _rules()
    if args.heldout:
        from award_agent.evals.heldout import default_git, run_baseline_heldout

        try:
            guide = load_guide(guide_path)
        except GuideMissing as e:
            out(f"Stopped: {e}")
            return 2
        return run_baseline_heldout(
            args,
            load_cases(heldout_dir, heldout=True),
            guide=guide,
            rate_book=rate_book,
            calendar=calendar,
            make_model=make_model,
            confirm=confirm,
            out=out,
            env_file=env_file,
            heldout_dir=heldout_dir,
            git=git or default_git,
            stage6_ledger=ledger_path,
            frozen=frozen,
        )
    cases = {c.case_id: c for c in load_cases(DEV_DIR)}  # the dev set only
    ids = load_subset()[: args.cases]
    guide = None
    if args.variant == "B":
        try:
            guide = load_guide(guide_path)
        except GuideMissing as e:
            out(f"Stopped: {e}")
            return 2
    if documents == "rendered":
        from award_agent.extraction.run import rendered_documents

        documents = rendered_documents(RENDERED)

    def docs(case):
        return _documents_and_truth(case, rate_book, calendar, documents)

    if args.replay:
        return _replay(
            args, ids, cases, docs, guide, recordings_dir, out, rate_book, calendar
        )
    return _live(
        args,
        ids,
        cases,
        docs,
        guide,
        recordings_dir,
        out,
        make_model,
        confirm,
        env_file,
        ledger_path,
        batching,
        runs_dir,
    )


def _live(
    args,
    ids,
    cases,
    docs,
    guide,
    recordings_dir,
    out,
    make_model,
    confirm,
    env_file,
    ledger_path,
    batching,
    runs_dir,
) -> int:
    prices = load_prices()
    price = prices[args.model]
    todo = [
        c
        for c in ids
        if not (
            (p := recording_path(recordings_dir, args.model, args.variant, c)).exists()
            and _current(json.loads(p.read_text(encoding="utf-8")), args.variant)
        )
    ]
    if not todo:
        out(
            f"Nothing to send: all {len(ids)} cases are recorded. Replay them with --replay."
        )
        return 0
    if len(todo) < len(ids):
        out(
            f"{len(ids) - len(todo)} of {len(ids)} cases are recorded already: sending the other {len(todo)}"
        )
    n = len(todo)
    b = args.variant == "B"
    if args.no_batch:
        normal = n
        estimate = estimate_no_batch(
            price, Ledger(ledger_path).rows(), args.model, args.variant, n
        )
    else:
        normal = min(NORMAL_FIRST, n) if b else 0
        estimate = baseline_estimate(
            price, variant=args.variant, normal=normal, batch=n - normal
        )
    run_id = (
        f"{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}-baseline-{args.variant}-{args.model}"
    )
    tracker = SpendTracker(Ledger(ledger_path), run=run_id, max_cost=args.max_cost)
    what = (
        f"baseline {args.variant} on {args.model}, {n} case{'s' if n != 1 else ''}"
        + (
            ", normal calls one at a time, from the measured calls"
            if args.no_batch
            else f" ({normal} normal, {n - normal} by batch)"
            if b
            else " by batch"
        )
    )
    for line in tracker.header(estimate, what):
        out(line)
    try:
        tracker.check_start(estimate)
    except BudgetError as e:
        out(f"Stopped: {e}")
        return 2
    try:
        key = load_api_key(env_file)
    except MissingKeyError as e:
        out(f"Stopped before the first call: {scrub(str(e))}")
        return 2
    phrase = f"send {n} case{'s' if n != 1 else ''} to {args.model}"
    if (
        confirm(f'Type "{phrase}" to send, or anything else to stop: ').strip()
        != phrase
    ):
        out("Not confirmed: nothing was sent.")
        return 2
    model = (
        make_model(args.model, "baseline")
        if make_model
        else live_model(args.model, key)
    )
    if batching is None:
        from award_agent.evals.live import default_batching as batching

    async def one(case_id, capability, batch) -> CaseCalls:
        case = cases[case_id]
        payslip, roster, holidays, _, _ = docs(case)
        run = await run_baseline_case(
            args.variant,
            payslip,
            roster,
            holidays,
            guide,
            model,
            user=MainUser(agent_inputs(case)),
            capabilities=[capability] if capability else None,
        )
        write_record(
            recording_path(recordings_dir, args.model, args.variant, case_id),
            case_id=case_id,
            variant=args.variant,
            model=args.model,
            run=run,
            batch=batch,
        )
        return CaseCalls(case_id=case_id, calls=run.calls)

    async def send(case_ids, batch):
        capability = batching(len(case_ids)) if batch else None
        return await gather_or_stop(case_ids, lambda c: one(c, capability, batch))

    # Two calls a case at most (a follow-up), at the high token counts.
    normal_bound = (GUIDE_WRITE if b else BASELINE_DOCS).cost(
        price, batch=False
    ).high * 2
    batch_bound = (GUIDE_READ if b else BASELINE_DOCS).cost(price, batch=True).high * 2
    report = asyncio.run(
        run_in_chunks(
            todo,
            send,
            tracker=tracker,
            price=price,
            model=args.model,
            kind="baseline",
            case_bound=normal_bound,
            batch_case_bound=batch_bound,
            normal_first=normal,
            chunk_size=CHUNK,
            min_cache_hit=MIN_CACHE_HIT if b else None,
            max_call_cost=max_call_cost(args.model),
            recompute=recompute_from(price, args.variant) if b else None,
            out=out,
            max_sent_after_first=(
                max_sent_after_first(args.model) if args.no_batch else None
            ),
            progress=args.no_batch,
        )
    )
    done = (
        len(report.done) if report.done else sum(len(c.case_ids) for c in report.chunks)
    )
    if (
        b
        and report.normal_calls
        and normal == n
        and not report.stopped
        and not (args.no_batch)
    ):
        # The first step (decision 39): only the normal calls were sent. Report
        # what they measured, and the rest of the subset by batch from them.
        rest = len(load_subset()) - len(ids)
        for line in first_step_report(
            report, price, args.variant, rest, tracker.spent, tracker.budget
        ):
            out(line)
    out(
        f"{done} of {n} cases sent and recorded. Spent {usd(tracker.spent_run)}; "
        f"stage 6 total {usd(tracker.spent)} of {usd(tracker.budget)}"
    )
    run_dir = Path(runs_dir) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "summary.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "variant": args.variant,
                "model": args.model,
                "cases": todo[:done],
                "stopped": report.stopped,
                "spent_usd": str(tracker.spent_run),
                "chunks": [
                    {
                        "cases": list(c.case_ids),
                        "batch": c.batch,
                        "cost_usd": str(c.cost),
                        "cache_hit": c.hit_rate,
                    }
                    for c in report.chunks
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    if report.stopped:
        out(f"Stopped: {report.stopped}")
        return 1
    return 0


def estimate_no_batch(price, rows, model: str, variant: str, n: int) -> Estimate:
    """`n` cases as sequential normal calls, from this model and variant's
    measured normal calls in the ledger: the first may write the cache (the
    measured write cases), the other n - 1 read it (the measured read cases).
    Low, central, high: the cheapest, mean and dearest of each. A case's
    follow-up call counts with it."""
    per_case: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        if (
            r["kind"] == "baseline"
            and r["model"] == model
            and r["batch"] == "false"
            and f"-baseline-{variant}-{model}" in r["run"]
        ):
            per_case.setdefault((r["run"], r["case_id"]), []).append(r)
    writes, reads = [], []
    for calls in per_case.values():
        cost = sum((Decimal(c["cost_usd"]) for c in calls), Decimal(0))
        first = calls[0]
        wrote = int(first["cache_write_5m_tokens"]) + int(
            first["cache_write_1h_tokens"]
        )
        (writes if wrote else reads).append(cost)
    if not reads:
        return baseline_estimate(price, variant=variant, normal=n, batch=0)
    write = (
        Estimate(low=min(writes), central=sum(writes) / len(writes), high=max(writes))
        if writes
        else GUIDE_WRITE.cost(price, batch=False)
    )
    read = Estimate(low=min(reads), central=sum(reads) / len(reads), high=max(reads))
    return write + read.times(n - 1)


def first_step_report(
    report, price, variant: str, rest: int, spent: Decimal, budget: Decimal
) -> list[str]:
    """After the normal calls only: each call's measured cost, the share of
    the cached guide that calls 2 onward read, and the other `rest` cases of
    the subset by batch, recomputed from the real tokens (decision 39)."""
    calls = [(case.case_id, u) for case in report.done for u in case.calls]
    lines = [
        f"Call {n} ({case_id}): ${usage_cost(price, u, batch=False):.4f} as sent, "
        f"${batch_equivalent_cost(price, u):.4f} as a batch call reading the cache "
        f"({u.output_tokens:,} output tokens)"
        for n, (case_id, u) in enumerate(calls, start=1)
    ]
    later = [u for _, u in calls[1:]]
    prefix = report.prefix_tokens
    if later and prefix:
        share = sum(u.cache_read_tokens for u in later) / (prefix * len(later))
        hits = sum(u.cache_read_tokens >= prefix * HIT_SHARE for u in later)
        lines.append(
            f"Calls 2 to {len(calls)} read {share:.0%} of the cached pay guide "
            f"({hits} of {len(later)} cache hits)"
        )
    elif later:
        lines.append("The first call wrote no cache: calls 2 onward read nothing")
    if rest > 0:
        estimate = recompute_from(price, variant)([u for _, u in calls], rest)
        lines.append(
            f"The other {rest} cases of the subset by batch, recomputed from these "
            f"{len(calls)} calls: {estimate.text()}"
        )
        lines.append(
            f"Stage 6 spent {usd(spent)} of {usd(budget)}; after the {rest} at their "
            f"high estimate: {usd(spent + estimate.high)}"
        )
    return lines


def engine_result(case, rate_book, calendar, extraction_dir=EXTRACTION_RECORDINGS):
    """The structured result the engine gives for the case, from the agent's
    replayed Sonnet extraction and the template explainer (no API call)."""
    inputs = agent_inputs(case)
    payslip, roster, _, _, _ = _documents_and_truth(case, rate_book, calendar, None)
    models = _extraction_models(case.case_id, extraction_dir)
    if isinstance(models, str):
        raise FileNotFoundError(models)
    run = asyncio.run(
        run_agent(
            payslip,
            roster,
            models=models,
            user=MainUser(inputs),
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(None),
        )
    )
    return run.result


def _replay(
    args, ids, cases, docs, guide, recordings_dir, out, rate_book, calendar
) -> int:
    prices = load_prices()
    records, stale = [], []
    for case_id in ids:
        path = recording_path(recordings_dir, args.model, args.variant, case_id)
        if not path.exists():
            stale.append(f"{case_id} (missing)")
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        if not _current(record, args.variant):
            stale.append(f"{case_id} (stale)")
            continue
        case = cases[case_id]
        payslip, roster, holidays, p_truth, r_truth = docs(case)
        run = asyncio.run(
            run_baseline_case(
                args.variant,
                payslip,
                roster,
                holidays,
                guide,
                replay_model(json.dumps(record["responses"])),
                user=MainUser(agent_inputs(case)),
            )
        )
        batch = bool(record["batch"])
        cost = sum(
            (
                usage_cost(prices[record["model"]], Usage(**u), batch=batch)
                for u in record["calls"]
            ),
            Decimal(0),
        )
        ungrounded = None
        if run.answer is not None:
            result = engine_result(case, rate_book, calendar)
            ungrounded = len(
                ungrounded_numbers(run.answer.explanation, result, p_truth, r_truth)
            )
        records.append(
            score_baseline(
                case,
                run,
                cost=cost,
                latency_s=None if batch else record["latency_s"],
                ungrounded=ungrounded,
            )
        )
    if stale:
        out(f"Not replayed ({len(stale)}): " + ", ".join(stale[:10]))
    if not records:
        return 2
    out(f"Baseline {args.variant} on {args.model}, {len(records)} dev cases (replay)")
    out(metrics_table(summarise(records), rows=BASELINE_ROWS))
    return 1 if stale else 0


__all__ = ["Document", "main", "parse_options"]
