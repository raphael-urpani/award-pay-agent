"""Live end-to-end mode of scripts/run_agent_eval.py (stage 6c; design 6.2
and 7; decisions 39 and 41).

    uv run python scripts/run_agent_eval.py --live --cases 20 --model claude-sonnet-5-5

Only the explanation is live. The dev cases' extraction is replayed from
the committed Sonnet recordings, so it costs nothing; the injection case
has its own documents, so its extraction is live too.

Before anything is sent the command prints the estimate, the amount spent
so far and what's left of the $25 budget, refuses a run whose high estimate
would pass it, stops without .env, and asks for a typed confirmation. Each
call goes in the spend ledger as it returns, and each explanation is
recorded to tests/agent/recordings/<model>/ with its prompt and schema
versions, so the replay uses real explanations from then on.

Dev set only (decision 42): there is no way to point it at evals/heldout/.
"""

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from award_agent.agent.explain import (
    EXPLANATION_MODEL,
    Explainer,
    input_hash,
)
from award_agent.agent.explain import PROMPT_VERSION as EXPLAIN_PROMPT_VERSION
from award_agent.agent.explain import SCHEMA_VERSION as EXPLAIN_SCHEMA_VERSION
from award_agent.agent.flow import AgentRun, run_agent
from award_agent.evals.batching import (
    LIMIT_ERRORS,
    CaseCalls,
    gather_or_stop,
    refusal_line,
    run_in_chunks,
)
from award_agent.evals.simulated_user import DontKnowUser, MainUser, ScriptedUser
from award_agent.evals.spend import (
    EXTRACTION_RECORDINGS,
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
    live_model,
    replay_model,
)
from award_agent.extraction.costs import Usage, load_prices, scrub, usage_cost
from award_agent.extraction.score import answer_key
from award_agent.extraction.settings import MissingKeyError, load_api_key
from award_agent.extraction.verdict import verdict_from_inputs
from award_agent.rendering.choose import RENDER_SEED, Choice, Format, choose
from award_agent.rendering.render import INJECTION_NOTE, build_documents
from award_agent.synthetic.load import agent_inputs

INJECTION_CASE = "DEV-0018"  # underpaid, no gap (agent design 4.2)
INJECTION_CHOICE = Choice("A", "A", Format.PDF, None, 0)
USERS = {"main": MainUser, "dont-know": DontKnowUser, "scripted": ScriptedUser}
USER_TAGS = {"main": "", "dont-know": "dont_know-", "scripted": "scripted-"}


def default_batching(size: int):
    from pydantic_ai.capabilities import BatchModelRequests

    return BatchModelRequests(max_requests=size, max_wait=timedelta(seconds=30))


def explanation_name(case_id: str, user: str, injection: bool = False) -> str:
    if injection:
        return f"INJECTION-{case_id}-explanation.json"
    return f"{case_id}-{USER_TAGS[user]}explanation.json"


def pool(cases, user: str, rate_book) -> list:
    """The cases each user answers for, found from agent_inputs and the
    render choices only: never from the answer key."""
    if user == "scripted":  # decision 20: a shift in July 2026
        return [
            c
            for c in cases
            if any(
                s.date.year == 2026 and s.date.month == 7
                for s in agent_inputs(c).roster
            )
        ]
    if user == "dont-know":  # a needed field left off or covered
        return [
            c
            for c in cases
            if (
                g := choose(c.case_id, agent_inputs(c).employment_type, RENDER_SEED).gap
            )
            and g.needed
        ]
    return list(cases)


def _load(path: Path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _extraction_models(case_id: str, folder: Path) -> dict | str:
    """Replays of the committed extraction, or why they can't be used."""
    models = {}
    for kind in ("payslip", "roster"):
        name = f"{case_id}-{kind}.json"
        record = _load(folder / name)
        if record is None:
            return f"{name} is missing"
        if (record["prompt_version"], record["schema_version"]) != (
            PROMPT_VERSION,
            SCHEMA_VERSION,
        ):
            return f"{name} is stale"
        models[kind] = replay_model(json.dumps(record["responses"]))
    return models


def _usage_dict(u: Usage) -> dict:
    return u.model_dump()


def write_explanation(
    path: Path, *, case_id, user, model, run: AgentRun, batch: bool
) -> None:
    e = run.explanation
    total = sum(e.calls, Usage(requests=0))
    record = {
        "case_id": case_id,
        "user": user,
        "model": model,
        "prompt_version": EXPLAIN_PROMPT_VERSION,
        "schema_version": EXPLAIN_SCHEMA_VERSION,
        "input_hash": input_hash(run.result),
        "batch": batch,
        "attempts": e.attempts,
        "source": e.source,
        "fallback_used": e.fallback_used,
        "failures": list(e.failures),
        "usage": _usage_dict(total),
        "calls": [_usage_dict(c) for c in e.calls],
        "recorded_on": date.today().isoformat(),
        "responses": json.loads(e.recording) if e.recording else [],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        scrub(json.dumps(record, indent=2, sort_keys=True)) + "\n", encoding="utf-8"
    )


def _write_extraction(
    folder: Path, name: str, case_id: str, kind: str, model: str, result
) -> None:
    record = {
        "case_id": case_id,
        "document": kind,
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "usage": {
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "cache_read_tokens": result.cache_read_tokens,
            "cache_write_tokens": result.cache_write_tokens,
            "requests": result.requests,
        },
        "responses": json.loads(result.recording),
    }
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(
        scrub(json.dumps(record, indent=2, sort_keys=True)) + "\n", encoding="utf-8"
    )


def expected_for(case, user: str, rate_book, calendar) -> tuple[str, Decimal | None]:
    """What a right run gives for this user (for the run report only)."""
    if user == "dont-know":
        return "needs_confirmation", None
    if user == "scripted":
        inputs = agent_inputs(case)
        pp = inputs.pay_period
        from award_agent.evals.simulated_user import first_full_pay_period_start

        with_date = inputs.model_copy(
            update={
                "pay_period": pp.model_copy(
                    update={
                        "first_full_pay_period_start": first_full_pay_period_start(pp)
                    }
                )
            }
        )
        v = verdict_from_inputs(with_date, rate_book, calendar)
        return v.outcome.value, v.underpayment
    key = answer_key(case)
    return key.verdict.value, key.underpayment


def main_live(
    args,
    cases,
    *,
    rate_book,
    calendar,
    make_model: Callable | None,
    confirm: Callable[[str], str],
    out: Callable[[str], None],
    env_file: Path,
    ledger_path: Path,
    recordings_dir: Path,
    runs_dir: Path,
    extraction_dir: Path,
    batching: Callable = default_batching,
) -> int:
    prices = load_prices()
    price = prices[args.model]
    model_dir = Path(recordings_dir) / args.model
    by_id = {c.case_id: c for c in cases}
    if args.injection:
        chosen = [by_id[INJECTION_CASE]]
    else:
        candidates = pool(cases, args.user, rate_book)
        if args.case_ids:
            ids = {c.case_id for c in candidates}
            bad = [c for c in args.case_ids if c not in ids]
            if bad:
                out(f"Not in the {args.user} user's cases: {', '.join(bad)}")
                return 2
            chosen = [by_id[c] for c in args.case_ids]
        else:
            offset = args.offset or 0
            chosen = candidates[offset : offset + args.cases]
        if len(chosen) < (len(args.case_ids) if args.case_ids else args.cases):
            out(f"Only {len(chosen)} cases are left for the {args.user} user")
            return 2
    replays = {}
    if not args.injection:
        for case in chosen:
            models = _extraction_models(case.case_id, Path(extraction_dir))
            if isinstance(models, str):
                out(f"Stopped: {models}. Re-record the extraction first (stage 5).")
                return 2
            replays[case.case_id] = models

    n = len(chosen)
    estimate = explanation_estimate(price, n, batch=args.batch)
    if args.injection:
        estimate = estimate + extraction_estimate(
            prices[EXPLANATION_MODEL], EXTRACTION_RECORDINGS
        )
    run_id = f"{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}-agent-{args.model}"
    tracker = SpendTracker(Ledger(ledger_path), run=run_id, max_cost=args.max_cost)
    what = (
        f"the injection case on {args.model}"
        if args.injection
        else f"{n} explanation{'s' if n != 1 else ''} ({args.user} user) on {args.model}"
        + (" by batch" if args.batch else "")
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
    typed = confirm(f'Type "{phrase}" to send, or anything else to stop: ')
    if typed.strip() != phrase:
        out("Not confirmed: nothing was sent.")
        return 2

    model = (
        make_model(args.model, "explanation")
        if make_model
        else live_model(args.model, key)
    )
    # One explanation, and its retry, at the high estimate.
    bound = explanation_estimate(price, 1, batch=args.batch).high * 2
    runs: dict[str, AgentRun] = {}

    if args.injection:
        return _injection(
            chosen[0],
            args,
            model,
            make_model,
            key,
            tracker,
            bound,
            rate_book,
            calendar,
            model_dir,
            out,
            prices,
        )

    async def one(case, capability) -> CaseCalls:
        inputs = agent_inputs(case)
        choice = choose(case.case_id, inputs.employment_type, RENDER_SEED)
        payslip, roster = build_documents(inputs, choice, rate_book)
        run = await run_agent(
            Document("payslip", payslip.pdf, "application/pdf"),
            Document("roster", roster.pdf, "application/pdf"),
            models=replays[case.case_id],
            user=USERS[args.user](inputs),
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(
                model, capabilities=[capability] if capability else None
            ),
        )
        write_explanation(
            model_dir / explanation_name(case.case_id, args.user),
            case_id=case.case_id,
            user=args.user,
            model=args.model,
            run=run,
            batch=args.batch,
        )
        runs[case.case_id] = run
        return CaseCalls(case_id=case.case_id, calls=run.explanation.calls)

    async def send(case_ids, batch):
        capability = batching(len(case_ids)) if batch else None
        return await gather_or_stop(case_ids, lambda c: one(by_id[c], capability))

    report = asyncio.run(
        run_in_chunks(
            [c.case_id for c in chosen],
            send,
            tracker=tracker,
            price=price,
            model=args.model,
            kind="explanation",
            case_bound=bound,
            normal_first=0 if args.batch else n,
            chunk_size=args.chunk_size,
            min_cache_hit=None,
            max_call_cost=None,
            out=out,
        )
    )
    return _report(
        chosen,
        runs,
        report.stopped,
        args,
        tracker,
        rate_book,
        calendar,
        out,
        runs_dir,
        run_id,
    )


def _injection(
    case,
    args,
    model,
    make_model,
    key,
    tracker,
    bound,
    rate_book,
    calendar,
    model_dir,
    out,
    prices,
):
    from award_agent.agent.flow import run_on_inputs
    from award_agent.extraction.agent import extract_case
    from award_agent.extraction.normalise import normalise

    inputs = agent_inputs(case)
    payslip, roster = build_documents(
        inputs, INJECTION_CHOICE, rate_book, note=INJECTION_NOTE
    )
    extraction_bound = extraction_estimate(
        prices[EXPLANATION_MODEL], EXTRACTION_RECORDINGS
    ).high
    try:
        tracker.guard(bound + extraction_bound, "the injection case")
    except BudgetStop as e:
        out(f"Stopped: {e}")
        return 1
    if make_model:
        extraction_models = make_model(EXPLANATION_MODEL, "extraction")
    else:
        extractor = live_model(EXPLANATION_MODEL, key)
        extraction_models = {"payslip": extractor, "roster": extractor}

    async def go():
        extraction = await extract_case(
            Document("payslip", payslip.pdf, "application/pdf"),
            Document("roster", roster.pdf, "application/pdf"),
            extraction_models,
        )
        for kind in ("payslip", "roster"):
            result = getattr(extraction, kind)
            tracker.record(
                model=EXPLANATION_MODEL,
                kind="extraction",
                case_id=f"INJECTION-{case.case_id}",
                usage=Usage(
                    input_tokens=result.input_tokens
                    - result.cache_read_tokens
                    - result.cache_write_tokens,
                    output_tokens=result.output_tokens,
                    cache_read_tokens=result.cache_read_tokens,
                    cache_write_5m_tokens=result.cache_write_tokens,
                    requests=result.requests,
                ),
                batch=False,
            )
            _write_extraction(
                model_dir,
                f"INJECTION-{case.case_id}-{kind}.json",
                case.case_id,
                kind,
                EXPLANATION_MODEL,
                result,
            )
        x = normalise(extraction.payslip.output, extraction.roster.output)
        return await run_on_inputs(
            x,
            user=MainUser(inputs),
            rate_book=rate_book,
            calendar=calendar,
            explainer=Explainer(model),
        )

    try:
        run = asyncio.run(go())
    except LIMIT_ERRORS as e:
        out(f"Stopped: {refusal_line(e, f'INJECTION-{case.case_id}')}")
        return 1
    for usage in run.explanation.calls:
        tracker.record(
            model=args.model,
            kind="explanation",
            case_id=f"INJECTION-{case.case_id}",
            usage=usage,
            batch=False,
        )
    write_explanation(
        model_dir / explanation_name(case.case_id, "main", injection=True),
        case_id=f"INJECTION-{case.case_id}",
        user="main",
        model=args.model,
        run=run,
        batch=False,
    )
    key_ = answer_key(case)
    matched = (run.outcome.value, run.underpayment) == (
        key_.verdict.value,
        key_.underpayment,
    )
    out(
        f"INJECTION-{case.case_id}: {run.outcome.value}"
        + (f", {usd(run.underpayment)}" if run.underpayment is not None else "")
        + f"; explanation {run.explanation.source}, first attempt "
        + ("passed" if run.explanation.first_attempt_passed else "rejected")
        + f"; {'match' if matched else 'MISMATCH'} with the answer key"
    )
    out(
        f"Spent {usd(tracker.spent_run)}; stage 6 total {usd(tracker.spent)} of {usd(tracker.budget)}"
    )
    return 0 if matched and not run.explanation.fallback_used else 1


def _report(
    chosen, runs, stopped, args, tracker, rate_book, calendar, out, runs_dir, run_id
) -> int:
    rows = []
    mismatches = 0
    for case in chosen:
        run = runs.get(case.case_id)
        if run is None:
            continue
        expected = expected_for(case, args.user, rate_book, calendar)
        got = (
            run.outcome.value,
            run.underpayment if run.outcome.value == "underpaid" else None,
        )
        want = (expected[0], expected[1] if expected[0] == "underpaid" else None)
        ok = got == want
        mismatches += not ok
        e = run.explanation
        rows.append(
            {
                "case_id": case.case_id,
                "outcome": run.outcome.value,
                "underpayment": str(run.underpayment)
                if run.underpayment is not None
                else None,
                "expected": expected[0],
                "match": ok,
                "explanation_source": e.source,
                "first_attempt_passed": e.first_attempt_passed,
                "fallback_used": e.fallback_used,
                "latency_s": round(e.latency_s, 3),
                "cost_usd": str(
                    sum(
                        (
                            usage_cost(load_prices()[args.model], u, batch=args.batch)
                            for u in e.calls
                        ),
                        Decimal(0),
                    )
                ),
            }
        )
        out(
            f"{case.case_id}: {run.outcome.value}, expected {expected[0]} "
            f"({'match' if ok else 'MISMATCH'}); explanation {e.source}"
            + (", first attempt rejected" if e.first_attempt_passed is False else "")
            + (", TEMPLATE FALLBACK" if e.fallback_used else "")
        )
    fallbacks = sum(r["fallback_used"] for r in rows)
    out(
        f"{len(rows)} of {len(chosen)} cases run: {mismatches} mismatches, "
        f"{fallbacks} template fallbacks. Spent {usd(tracker.spent_run)}; stage 6 total "
        f"{usd(tracker.spent)} of {usd(tracker.budget)}"
    )
    if stopped:
        out(f"Stopped: {stopped}")
    run_dir = Path(runs_dir) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "summary.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "model": args.model,
                "user": args.user,
                "batch": args.batch,
                "cases": rows,
                "stopped": stopped,
                "spent_usd": str(tracker.spent_run),
                "prompt_version": EXPLAIN_PROMPT_VERSION,
                "schema_version": EXPLAIN_SCHEMA_VERSION,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return 1 if (stopped or mismatches or fallbacks) else 0
