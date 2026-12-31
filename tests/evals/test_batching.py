"""The chunked runner and decision 39's safeguards: 5 normal Opus calls first,
then batches of 5, each chunk checked for cache hits (80%) and for a call
over $0.22. The sender is a stand-in: nothing is sent."""

import asyncio
from decimal import Decimal

from award_agent.evals.batching import CaseCalls, run_in_chunks
from award_agent.evals.spend import Estimate, Ledger, SpendTracker
from award_agent.extraction.costs import Usage, load_prices

OPUS = load_prices()["claude-opus-5-5"]
GUIDE = 86_000
WRITE = Usage(input_tokens=8_000, cache_write_1h_tokens=GUIDE, output_tokens=8_000)
READ = Usage(input_tokens=8_000, cache_read_tokens=GUIDE, output_tokens=8_000)
# A miss: the guide sent uncached ($0.208 in a batch, under the $0.22 rule).
MISS = Usage(input_tokens=8_000 + GUIDE, output_tokens=2_000)


class Sender:
    """Answers each case with the usage `usage_for(case_id, batch)` gives."""

    def __init__(self, usage_for):
        self.usage_for = usage_for
        self.sent: list[tuple[tuple[str, ...], bool]] = []

    async def __call__(self, case_ids, batch):
        self.sent.append((tuple(case_ids), batch))
        return [
            CaseCalls(case_id=c, calls=(self.usage_for(c, batch),)) for c in case_ids
        ]


def _ids(n):
    return [f"DEV-{i:04d}" for i in range(1, n + 1)]


def _run(ledger_path, ids, sender, **kw):
    tracker = kw.pop("tracker", None) or SpendTracker(Ledger(ledger_path), run="t")
    out: list[str] = []
    report = asyncio.run(
        run_in_chunks(
            ids,
            sender,
            tracker=tracker,
            price=OPUS,
            model="claude-opus-5-5",
            kind="baseline",
            case_bound=Decimal("0.40"),
            out=out.append,
            **kw,
        )
    )
    return report, out, tracker


def _usual(case_id, batch):
    return WRITE if case_id == "DEV-0001" else READ


def test_five_normal_calls_then_batches_of_five(ledger_path):
    sender = Sender(_usual)
    report, _, _ = _run(ledger_path, _ids(15), sender)
    assert report.stopped is None
    assert [len(c) for c, _ in sender.sent] == [1, 1, 1, 1, 1, 5, 5]
    assert [b for _, b in sender.sent] == [False] * 5 + [True, True]
    assert len(report.done) == 15


def test_every_call_goes_in_the_ledger_with_its_batch_flag(ledger_path):
    _run(ledger_path, _ids(10), Sender(_usual))
    rows = Ledger(ledger_path).rows()
    assert len(rows) == 10
    assert [r["batch"] for r in rows] == ["false"] * 5 + ["true"] * 5


def test_a_low_cache_hit_rate_stops_the_run(ledger_path):
    def usage(case_id, batch):
        if case_id == "DEV-0001":
            return WRITE
        if batch and case_id in ("DEV-0006", "DEV-0007"):
            return MISS  # 3 of the 5 in the first chunk read the guide: 60%
        return READ

    sender = Sender(usage)
    report, _, _ = _run(ledger_path, _ids(20), sender)
    assert report.stopped is not None and "cache" in report.stopped
    assert "60%" in report.stopped
    assert len(sender.sent) == 6  # 5 normal calls and one chunk, no more
    assert report.chunks[-1].hit_rate == 0.6


def test_eighty_percent_is_enough(ledger_path):
    def usage(case_id, batch):
        if case_id == "DEV-0001":
            return WRITE
        return MISS if case_id == "DEV-0006" else READ  # 4 of 5: 80%

    report, _, _ = _run(ledger_path, _ids(10), Sender(usage))
    assert report.stopped is None


def test_a_call_over_22_cents_stops_the_run(ledger_path):
    """A normal call is judged by what the same tokens would cost in a batch
    with the guide read from the cache: 25,000 output tokens is $0.2746."""
    big = Usage(input_tokens=8_000, cache_read_tokens=GUIDE, output_tokens=25_000)

    def usage(case_id, batch):
        if case_id == "DEV-0001":
            return WRITE
        return big if case_id == "DEV-0003" else READ

    sender = Sender(usage)
    report, _, _ = _run(ledger_path, _ids(15), sender)
    assert report.stopped is not None and "$0.22" in report.stopped
    assert "DEV-0003" in report.stopped
    assert len(sender.sent) == 3  # stopped at once, before any batch


def test_the_cache_write_on_the_first_call_doesnt_trip_the_cost_rule(ledger_path):
    """The first call costs $0.88 because it writes the guide, but the same
    tokens in a batch reading the cache cost $0.1046: the run goes on."""
    report, _, _ = _run(ledger_path, _ids(6), Sender(_usual))
    assert report.stopped is None


def test_a_batch_call_over_22_cents_stops_the_run(ledger_path):
    huge = Usage(input_tokens=8_000, cache_read_tokens=GUIDE, output_tokens=24_000)

    def usage(case_id, batch):
        if case_id == "DEV-0001":
            return WRITE
        return huge if case_id == "DEV-0008" else READ  # batch: $0.2646

    report, _, _ = _run(ledger_path, _ids(15), Sender(usage))
    assert report.stopped is not None and "DEV-0008" in report.stopped


def test_the_plan_is_recomputed_after_the_normal_calls(ledger_path):
    seen = []

    def recompute(normal_calls, remaining):
        seen.append((len(normal_calls), remaining))
        return Estimate.of("1.00", "2.00", "3.00")

    _, out, _ = _run(ledger_path, _ids(12), Sender(_usual), recompute=recompute)
    assert seen == [(5, 7)]
    assert any("recomputed" in line.lower() and "$3.00" in line for line in out)


def test_a_recomputed_plan_over_budget_stops_before_any_batch(ledger_path):
    ledger = Ledger(ledger_path)
    ledger.append_raw(cost_usd="20.00")
    sender = Sender(_usual)
    report, _, _ = _run(
        ledger_path,
        _ids(12),
        sender,
        tracker=SpendTracker(ledger, run="t"),
        recompute=lambda calls, remaining: Estimate.of("3", "4", "6"),
    )
    assert report.stopped is not None and "$25.00" in report.stopped
    assert all(not batch for _, batch in sender.sent)


def test_the_budget_stops_a_run_mid_way(ledger_path):
    ledger = Ledger(ledger_path)
    ledger.append_raw(cost_usd="23.50")
    sender = Sender(_usual)
    report, _, _ = _run(
        ledger_path, _ids(15), sender, tracker=SpendTracker(ledger, run="t")
    )
    # Each case may cost up to $0.40 (case_bound). 23.50: case 1 writes the
    # guide ($0.88) -> 24.38; case 2 ($0.2092) -> 24.5892, and 24.9892 still
    # fits; case 3 -> 24.7984, and 25.1984 doesn't: the run stops.
    assert report.stopped is not None and "$25.00" in report.stopped
    assert len(report.done) == 3
    assert Ledger(ledger_path).spent() <= Decimal("25.00")


def test_with_no_cache_rule_and_no_normal_calls_everything_goes_by_batch(ledger_path):
    """Variant A and the agent's explanations: no guide to cache."""
    sender = Sender(lambda c, b: Usage(input_tokens=5_000, output_tokens=800))
    report, _, _ = _run(
        ledger_path,
        _ids(12),
        sender,
        normal_first=0,
        min_cache_hit=None,
        max_call_cost=None,
    )
    assert report.stopped is None
    assert [len(c) for c, _ in sender.sent] == [5, 5, 2]
    assert all(batch for _, batch in sender.sent)
