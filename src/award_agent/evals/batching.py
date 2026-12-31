"""Live calls in chunks, with decision 39's safeguards (design 5.2 and 6.2).

1. `normal_first` cases go one at a time as normal calls (5 for baseline B:
   they measure latency and write the pay guide to the 1-hour cache). After
   them the plan for the rest is recomputed from their real tokens and
   checked against the budget again.
2. The rest go through the Batch API in chunks of `chunk_size` (5).
3. After each chunk: if fewer than `min_cache_hit` (80%) of its requests
   read the cached guide, the run stops; and if any call costs more than
   `max_call_cost` ($0.22), the run stops. A normal call is judged by what
   its tokens would cost in a batch reading the cache, since its one-off
   cache write isn't what the rule is about.
4. Before every call or chunk the spend tracker checks that the chunk can't
   take the spend past the budget.
5. If the API refuses a call for a spend or credit limit (Anthropic's 400) or
   a rate limit (429), the run stops with one line. Nothing is written for the
   refused call; calls that came back before it stay recorded and in the
   ledger. Any other API error is not caught.

`send(case_ids, batch)` makes the calls; tests pass a stand-in.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from pydantic_ai.exceptions import ModelQuotaExceededError, ModelRateLimitError

from award_agent.evals.spend import (
    BudgetError,
    BudgetStop,
    Estimate,
    SpendTracker,
    usd,
)
from award_agent.extraction.costs import (
    Price,
    Usage,
    batch_equivalent_cost,
    scrub,
    usage_cost,
)
from award_agent.rules.models import Frozen

MIN_CACHE_HIT = 0.8
MAX_CALL_COST = Decimal("0.22")
# Sequential normal calls (--no-batch, 2026-12-24): after the run's first
# call, which may write the cache, a call costing more than this as sent
# missed the cache (a read costs about $0.06 to $0.15; a fresh 1-hour write
# about $0.90).
MAX_SENT_AFTER_FIRST = Decimal("0.25")

# Per model (2026-12-24): Sonnet 5.5's prices are half Opus 5.5's on every
# token kind, so the same token counts trip the rules at half the dollars:
# about 19,000 output tokens a case, and a fresh 1-hour write of the guide
# (Sonnet: a read call about $0.03 to $0.08, a miss about $0.47).
MAX_CALL_COST_BY_MODEL = {
    "claude-opus-5-5": MAX_CALL_COST,
    "claude-sonnet-5-5": Decimal("0.11"),
}
MAX_SENT_AFTER_FIRST_BY_MODEL = {
    "claude-opus-5-5": MAX_SENT_AFTER_FIRST,
    "claude-sonnet-5-5": Decimal("0.125"),
}


def max_call_cost(model: str) -> Decimal | None:
    """The per-case rule (decision 39), judged on batch-equivalent cost."""
    return MAX_CALL_COST_BY_MODEL.get(model)


def max_sent_after_first(model: str) -> Decimal | None:
    """--no-batch: a later call costing more than this as sent missed the cache."""
    return MAX_SENT_AFTER_FIRST_BY_MODEL.get(model)


def limit_text(limit: Decimal) -> str:
    """$0.22, $0.125: every place the rule has, at least two."""
    places = max(2, -limit.normalize().as_tuple().exponent)
    return f"${limit:.{places}f}"


HIT_SHARE = 0.9  # a request "reads the guide" if it reads 90% of the cached prefix


# A spend or credit limit (400, or the 429 tier spend cap) or a rate limit (429).
LIMIT_ERRORS = (ModelQuotaExceededError, ModelRateLimitError)


class ApiRefused(RuntimeError):
    """The API refused a call for a limit: one line, and what came back first."""

    def __init__(self, line: str, done: Sequence = ()) -> None:
        super().__init__(line)
        self.done = list(done)


def refusal_line(error: Exception, what: str) -> str:
    """One line for a refused call: what it was for, the status, the limit and
    the API's own message (no key, no newlines)."""
    body = getattr(error, "body", None)
    detail = body.get("error") if isinstance(body, dict) else None
    message = detail.get("message", "") if isinstance(detail, dict) else ""
    kind = (
        "spend or credit limit"
        if isinstance(error, ModelQuotaExceededError)
        else "rate limit"
    )
    status = getattr(error, "status_code", None)
    message = " ".join(scrub(str(message)).split())[:200]
    return (
        f"the API refused the call for {what} ({status}, {kind}): {message} "
        "Nothing was written for that call."
    )


async def gather_or_stop(items: Sequence, run_one: Callable, label=str) -> list:
    """Runs `run_one` on each item at once. If any was refused for a limit,
    raises ApiRefused with the results that came back; other errors propagate."""
    results = await asyncio.gather(*(run_one(i) for i in items), return_exceptions=True)
    done, refused = [], None
    for item, r in zip(items, results, strict=True):
        if isinstance(r, LIMIT_ERRORS):
            refused = refused or (item, r)
        elif isinstance(r, BaseException):
            raise r
        else:
            done.append(r)
    if refused is not None:
        raise ApiRefused(refusal_line(refused[1], label(refused[0])), done)
    return done


class CaseCalls(Frozen):
    """One case's calls (a follow-up adds a second) and what they produced."""

    case_id: str
    calls: tuple[Usage, ...]
    payload: Any = None


class ChunkReport(Frozen):
    case_ids: tuple[str, ...]
    batch: bool
    cost: Decimal
    hit_rate: float | None = None


Send = Callable[[list[str], bool], Awaitable[list[CaseCalls]]]


@dataclass
class RunReport:
    done: list[CaseCalls] = field(default_factory=list)
    chunks: list[ChunkReport] = field(default_factory=list)
    normal_calls: list[Usage] = field(default_factory=list)
    stopped: str | None = None
    prefix_tokens: int | None = None  # the cached guide, from the first call


async def run_in_chunks(
    case_ids: Sequence[str],
    send: Send,
    *,
    tracker: SpendTracker,
    price: Price,
    model: str,
    kind: str,
    case_bound: Decimal,
    batch_case_bound: Decimal | None = None,
    normal_first: int = 5,
    chunk_size: int = 5,
    min_cache_hit: float | None = MIN_CACHE_HIT,
    max_call_cost: Decimal | None = MAX_CALL_COST,
    recompute: Callable[[list[Usage], int], Estimate] | None = None,
    out: Callable[[str], None] = print,
    max_sent_after_first: Decimal | None = None,
    progress: bool = False,
) -> RunReport:
    report = RunReport()
    calls_seen = 0
    hits = 0
    ids = list(case_ids)
    normal, rest = ids[:normal_first], ids[normal_first:]
    try:
        for case_id in normal:
            tracker.guard(case_bound, f"case {case_id}")
            try:
                results = await send([case_id], False)
            except ApiRefused as e:
                _record(e.done, report, tracker, model, kind, batch=False)
                report.stopped = str(e)
                return report
            _record(results, report, tracker, model, kind, batch=False)
            report.chunks.append(_chunk(results, price, batch=False))
            if report.prefix_tokens is None:
                first = results[0].calls[0]
                prefix = (
                    first.cache_read_tokens
                    + first.cache_write_5m_tokens
                    + first.cache_write_1h_tokens
                )
                report.prefix_tokens = prefix or None
            for case in results:
                for u in case.calls:
                    calls_seen += 1
                    sent = usage_cost(price, u, batch=False)
                    wrote = u.cache_write_5m_tokens + u.cache_write_1h_tokens
                    prefix = report.prefix_tokens or 0
                    hit = bool(prefix) and u.cache_read_tokens >= prefix * HIT_SHARE
                    if calls_seen > 1:
                        hits += hit
                    if progress:
                        if calls_seen == 1:
                            what = (
                                "wrote the cached pay guide"
                                if wrote
                                else "read the cached pay guide"
                            )
                            so_far = ""
                        else:
                            what = (
                                f"read {u.cache_read_tokens / prefix:.0%} of the "
                                "cached pay guide"
                                if prefix
                                else "no cached pay guide"
                            )
                            n = calls_seen - 1
                            so_far = (
                                f"; cache hits so far {hits} of {n} ({hits / n:.0%})"
                            )
                        out(
                            f"Call {calls_seen} ({case.case_id}): ${sent:.4f} as sent, "
                            f"${batch_equivalent_cost(price, u):.4f} batch-equivalent; "
                            f"{what}{so_far}"
                        )
                    if (
                        max_sent_after_first is not None
                        and calls_seen > 1
                        and sent > max_sent_after_first
                    ):
                        report.stopped = (
                            f"{case.case_id} cost {usd(sent)} as sent, over the "
                            f"{limit_text(max_sent_after_first)} a call after the first may "
                            f"cost: it missed the cache (wrote {wrote:,} cache tokens, "
                            f"read {u.cache_read_tokens:,}). Stopped before spending more"
                        )
                        return report
            if reason := _too_dear(results, price, max_call_cost, batch=False):
                report.stopped = reason
                return report
        if recompute is not None and normal and rest:
            estimate = recompute(report.normal_calls, len(rest))
            out(
                f"Recomputed from the {len(report.normal_calls)} normal calls: the other "
                f"{len(rest)} cases, {estimate.text()}"
            )
            tracker.check_start(estimate)
        for start in range(0, len(rest), chunk_size):
            chunk = rest[start : start + chunk_size]
            per_case = batch_case_bound if batch_case_bound is not None else case_bound
            tracker.guard(per_case * len(chunk), f"a chunk of {len(chunk)} cases")
            try:
                results = await send(chunk, True)
            except ApiRefused as e:
                _record(e.done, report, tracker, model, kind, batch=True)
                report.stopped = str(e)
                return report
            _record(results, report, tracker, model, kind, batch=True)
            hit = _hit_rate(results, report.prefix_tokens) if min_cache_hit else None
            report.chunks.append(_chunk(results, price, batch=True, hit_rate=hit))
            out(
                f"Chunk {start // chunk_size + 1}: {len(chunk)} cases, "
                f"{usd(report.chunks[-1].cost)}"
                + (f", {hit:.0%} read the cached guide" if hit is not None else "")
                + f"; spent so far {usd(tracker.spent)}"
            )
            if hit is not None and hit < min_cache_hit:
                report.stopped = (
                    f"only {hit:.0%} of the chunk's requests read the cached pay guide "
                    f"(the rule is {min_cache_hit:.0%}): stopped before spending more"
                )
                return report
            if reason := _too_dear(results, price, max_call_cost, batch=True):
                report.stopped = reason
                return report
    except (BudgetError, BudgetStop) as e:
        report.stopped = str(e)
    return report


def _record(results, report, tracker, model, kind, *, batch) -> None:
    for case in results:
        for usage in case.calls:
            tracker.record(
                model=model, kind=kind, case_id=case.case_id, usage=usage, batch=batch
            )
            if not batch:
                report.normal_calls.append(usage)
        report.done.append(case)


def _chunk(results, price, *, batch, hit_rate=None) -> ChunkReport:
    cost = sum(
        (usage_cost(price, u, batch=batch) for case in results for u in case.calls),
        Decimal(0),
    )
    return ChunkReport(
        case_ids=tuple(c.case_id for c in results),
        batch=batch,
        cost=cost,
        hit_rate=hit_rate,
    )


def _hit_rate(results, prefix_tokens: int | None) -> float:
    calls = [u for case in results for u in case.calls]
    if not calls:
        return 1.0
    need = (prefix_tokens or 1) * HIT_SHARE
    return sum(u.cache_read_tokens >= need for u in calls) / len(calls)


def _too_dear(results, price, limit: Decimal | None, *, batch: bool) -> str | None:
    if limit is None:
        return None
    for case in results:
        for u in case.calls:
            cost = (
                usage_cost(price, u, batch=True)
                if batch
                else batch_equivalent_cost(price, u)
            )
            if cost > limit:
                how = "in the batch" if batch else "as a batch call reading the cache"
                return (
                    f"{case.case_id} costs {usd(cost)} {how} ({u.output_tokens:,} output "
                    f"tokens), over the {limit_text(limit)} a case the plan allows: stopped "
                    "to ask"
                )
    return None
