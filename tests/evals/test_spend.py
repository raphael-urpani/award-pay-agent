"""The spend tracker and the prices (design 6.2; decision 39's $25 budget)."""

from decimal import Decimal

import pytest
from pydantic_ai.usage import RunUsage

from award_agent.evals.spend import (
    BUDGET,
    COLUMNS,
    LEDGER,
    BudgetError,
    BudgetStop,
    Estimate,
    Ledger,
    SpendTracker,
    plan_estimates,
)
from award_agent.extraction.costs import Usage, load_prices, usage_cost

PRICES = load_prices()
OPUS, SONNET = PRICES["claude-opus-5-5"], PRICES["claude-sonnet-5-5"]


# --- Prices: hand-worked from data/anthropic_prices.csv --------------------------
# Opus 5.5: input $4, output $20, batch $2 / $10, 5-minute write $5, 1-hour
# write $8, cache read $0.20 per million tokens. Batch halves the cache prices
# too (batch input / input = 2 / 4), as the pricing page says they stack.


def test_the_cache_and_batch_prices_are_read_from_the_table():
    assert OPUS.cache_write_5m_per_mtok == Decimal(5)
    assert OPUS.cache_write_1h_per_mtok == Decimal(8)
    assert OPUS.cache_read_per_mtok == Decimal("0.20")
    assert SONNET.cache_write_1h_per_mtok == Decimal(4)
    assert SONNET.cache_read_per_mtok == Decimal("0.10")


def test_a_normal_call_without_cache():
    # 10,000 x $4 + 5,000 x $20, per million
    usage = Usage(input_tokens=10_000, output_tokens=5_000)
    assert usage_cost(OPUS, usage, batch=False) == Decimal("0.14")


def test_a_normal_call_that_reads_the_cache():
    # 2,000 x $4 + 86,000 x $0.20 + 3,000 x $20 = 0.008 + 0.0172 + 0.06
    usage = Usage(input_tokens=2_000, cache_read_tokens=86_000, output_tokens=3_000)
    assert usage_cost(OPUS, usage, batch=False) == Decimal("0.0852")


def test_a_normal_call_that_writes_the_one_hour_cache():
    # 2,000 x $4 + 86,000 x $8 + 3,000 x $20 = 0.008 + 0.688 + 0.06
    usage = Usage(input_tokens=2_000, cache_write_1h_tokens=86_000, output_tokens=3_000)
    assert usage_cost(OPUS, usage, batch=False) == Decimal("0.756")


def test_a_batch_call_that_reads_the_cache():
    # 2,000 x $2 + 86,000 x $0.10 + 3,000 x $10 = 0.004 + 0.0086 + 0.03
    usage = Usage(input_tokens=2_000, cache_read_tokens=86_000, output_tokens=3_000)
    assert usage_cost(OPUS, usage, batch=True) == Decimal("0.0426")


def test_a_batch_call_that_writes_the_one_hour_cache():
    # 2,000 x $2 + 86,000 x $4 + 3,000 x $10 = 0.004 + 0.344 + 0.03
    usage = Usage(input_tokens=2_000, cache_write_1h_tokens=86_000, output_tokens=3_000)
    assert usage_cost(OPUS, usage, batch=True) == Decimal("0.378")


def test_a_five_minute_cache_write():
    # Sonnet: 1,000 x $2 + 4,000 x $2.50 + 500 x $10 = 0.002 + 0.01 + 0.005
    usage = Usage(input_tokens=1_000, cache_write_5m_tokens=4_000, output_tokens=500)
    assert usage_cost(SONNET, usage, batch=False) == Decimal("0.017")


def test_pydantic_ai_usage_counts_cache_tokens_inside_input_tokens():
    """PydanticAI's input_tokens is the total; the uncached part is what's left."""
    run = RunUsage(
        input_tokens=1_600,
        cache_read_tokens=1_000,
        cache_write_tokens=500,
        cache_write_1h_tokens=500,
        output_tokens=50,
    )
    assert Usage.from_run(run) == Usage(
        input_tokens=100,
        cache_read_tokens=1_000,
        cache_write_1h_tokens=500,
        output_tokens=50,
    )


# --- The ledger ------------------------------------------------------------------


@pytest.mark.skipif(
    not LEDGER.is_file(), reason="the ledger stays in the private repo (decision 55)"
)
def test_the_committed_ledger_exists_with_its_columns():
    assert LEDGER.read_text(encoding="utf-8").splitlines()[0] == ",".join(COLUMNS)
    assert {"date", "run", "model", "batch", "cost_usd"} <= set(COLUMNS)
    assert {
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_5m_tokens",
        "cache_write_1h_tokens",
    } <= set(COLUMNS)


def test_each_call_is_written_to_the_ledger_at_once(ledger_path):
    tracker = SpendTracker(Ledger(ledger_path), run="test-run")
    cost = tracker.record(
        model="claude-opus-5-5",
        kind="baseline",
        case_id="DEV-0001",
        usage=Usage(input_tokens=2_000, cache_read_tokens=86_000, output_tokens=3_000),
        batch=True,
    )
    assert cost == Decimal("0.0426")
    rows = Ledger(ledger_path).rows()
    assert len(rows) == 1
    row = rows[0]
    assert row["run"] == "test-run" and row["model"] == "claude-opus-5-5"
    assert row["batch"] == "true" and row["cost_usd"] == "0.0426"
    assert row["cache_read_tokens"] == "86000" and row["set"] == "dev"
    assert Ledger(ledger_path).spent() == Decimal("0.0426")


# --- The budget -------------------------------------------------------------------


def _spend(ledger_path, amount: str) -> Ledger:
    """A ledger that has already spent `amount` (one Opus row priced to it)."""
    ledger = Ledger(ledger_path)
    ledger.append_raw(cost_usd=amount)
    return ledger


def test_the_budget_is_25_dollars():
    assert BUDGET == Decimal("25.00")


def test_the_header_shows_the_estimate_the_spend_and_what_is_left(ledger_path):
    tracker = SpendTracker(_spend(ledger_path, "3.50"), run="r")
    text = "\n".join(
        tracker.header(Estimate.of("1.10", "1.87", "2.64"), "the agent, 200 cases")
    )
    assert "$1.10" in text and "$1.87" in text and "$2.64" in text
    assert "spent so far: $3.50" in text.lower()
    assert "$21.50" in text  # left of $25
    assert "$25.00" in text


def test_a_run_whose_high_estimate_would_pass_25_dollars_is_refused(ledger_path):
    tracker = SpendTracker(_spend(ledger_path, "20.00"), run="r")
    with pytest.raises(BudgetError) as e:
        tracker.check_start(Estimate.of("1.00", "3.00", "5.01"))
    assert "$25.00" in str(e.value) and "$20.00" in str(e.value)


def test_a_run_that_exactly_fits_is_allowed(ledger_path):
    tracker = SpendTracker(_spend(ledger_path, "20.00"), run="r")
    tracker.check_start(Estimate.of("1.00", "3.00", "5.00"))


def test_a_run_stops_before_a_call_that_could_pass_the_budget(ledger_path):
    tracker = SpendTracker(_spend(ledger_path, "24.80"), run="r")
    tracker.guard(Decimal("0.20"), "the next case")  # exactly $25: allowed
    tracker.record(
        model="claude-opus-5-5",
        kind="baseline",
        case_id="DEV-0001",
        usage=Usage(input_tokens=10_000, output_tokens=5_000),  # $0.14
        batch=False,
    )
    with pytest.raises(BudgetStop) as e:
        tracker.guard(Decimal("0.07"), "the next case")  # 24.94 + 0.07 > 25
    assert "$25.00" in str(e.value)


def test_max_cost_stops_a_run_below_the_budget(ledger_path):
    tracker = SpendTracker(Ledger(ledger_path), run="r", max_cost=Decimal("0.10"))
    tracker.guard(Decimal("0.10"), "the first case")
    with pytest.raises(BudgetStop):
        tracker.guard(Decimal("0.11"), "the first case")


def test_held_out_runs_are_refused(ledger_path):
    with pytest.raises(ValueError, match="held-out"):
        SpendTracker(Ledger(ledger_path), run="r", set_name="heldout")


# --- The plan (design 6.2) ---------------------------------------------------------


def test_the_plan_estimates_match_the_design_table():
    """Rows 1, 2, 4, 5 and 7 of section 6.2, to the cent, from the CSV."""
    plan = plan_estimates(PRICES)
    assert plan["agent-batch-200"].rounded() == Estimate.of("1.10", "1.87", "2.64")
    assert plan["agent-prompt-dev-40"].rounded() == Estimate.of("0.44", "0.75", "1.06")
    assert plan["judge-60"].rounded() == Estimate.of("0.96", "1.44", "1.98")
    assert plan["baseline-b-normal-5"].rounded() == Estimate.of("1.16", "1.72", "2.50")
    assert plan["baseline-a-batch-30"].rounded() == Estimate.of("0.66", "1.58", "2.87")


def test_the_baseline_batch_row_prices_every_call_with_the_guide_read():
    """Row 6: 55 batch calls and 6 follow-ups, each reading the cached guide.
    Per call 0.0486 / 0.1046 / 0.1826 (section 6.2), times 61."""
    plan = plan_estimates(PRICES)
    assert plan["baseline-b-batch-55"].rounded() == Estimate.of("2.96", "6.38", "11.14")


def test_the_whole_plan_fits_the_budget_at_its_high_estimate():
    total = sum(plan_estimates(PRICES).values(), Estimate.zero())
    assert total.high <= BUDGET
