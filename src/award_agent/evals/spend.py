"""Stage 6's spend: a committed ledger of every live call, the $25 budget
for the dev-set runs, and the plan's estimates (docs/design/agent.md 6.2;
decision 39).

Before a live run, the command prints its estimate (low, central, high),
the amount spent so far and what's left of the budget. It refuses to start
if the spent amount plus the high estimate is over $25, and it stops before
any call or chunk that could take the actual spend past it. Every call is
appended to the ledger as soon as it returns, so a run that stops or fails
still leaves its cost behind.

Held-out runs are outside this budget (decision 42) and this tracker
refuses them; they use HeldoutTracker (evals/heldout.py), with their own
ledger and budget (decision 47).

Prices come only from data/anthropic_prices.csv (extraction/costs.py).
"""

import csv
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from award_agent.extraction.costs import Price, Usage, usage_cost, usd_text
from award_agent.rules.models import Frozen

REPO_ROOT = Path(__file__).resolve().parents[3]
LEDGER = REPO_ROOT / "evals" / "spend" / "stage6-ledger.csv"
BUDGET = Decimal("25.00")
COLUMNS = (
    "date",
    "run",
    "set",
    "kind",  # explanation, extraction, baseline, judge
    "model",
    "case_id",
    "batch",
    "requests",
    "input_tokens",  # uncached input, as Anthropic bills it
    "cache_read_tokens",
    "cache_write_5m_tokens",
    "cache_write_1h_tokens",
    "output_tokens",
    "cost_usd",
)


def usd(amount: Decimal) -> str:
    return f"${amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,}"


class Estimate(Frozen):
    low: Decimal
    central: Decimal
    high: Decimal

    @classmethod
    def of(cls, low, central, high) -> "Estimate":
        return cls(low=Decimal(low), central=Decimal(central), high=Decimal(high))

    @classmethod
    def zero(cls) -> "Estimate":
        return cls.of(0, 0, 0)

    def __add__(self, other: "Estimate") -> "Estimate":
        return Estimate(
            low=self.low + other.low,
            central=self.central + other.central,
            high=self.high + other.high,
        )

    def times(self, n) -> "Estimate":
        n = Decimal(n)
        return Estimate(low=self.low * n, central=self.central * n, high=self.high * n)

    def rounded(self) -> "Estimate":
        cents = Decimal("0.01")
        return Estimate(
            **{
                k: getattr(self, k).quantize(cents, rounding=ROUND_HALF_UP)
                for k in ("low", "central", "high")
            }
        )

    def text(self) -> str:
        return (
            f"{usd(self.low)} low, {usd(self.central)} central, {usd(self.high)} high"
        )


class BudgetError(RuntimeError):
    """The run can't start: its high estimate would pass the budget."""


class BudgetStop(RuntimeError):
    """The run stops: the next call or chunk could pass the budget."""


class Ledger:
    """The committed CSV of every stage 6 live call."""

    def __init__(self, path: Path = LEDGER) -> None:
        self.path = Path(path)

    def create(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(COLUMNS)

    def rows(self) -> list[dict[str, str]]:
        if not self.path.is_file():
            raise FileNotFoundError(
                f"no spend ledger at {self.path}: it is committed with the repo"
            )
        with self.path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            if tuple(reader.fieldnames or ()) != COLUMNS:
                raise ValueError(f"{self.path} doesn't have the ledger's columns")
            return list(reader)

    def spent(self) -> Decimal:
        return sum((Decimal(r["cost_usd"]) for r in self.rows()), Decimal(0))

    def append(self, row: Mapping[str, object]) -> None:
        self.rows()  # the file and its header must be right first
        with self.path.open("a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=COLUMNS).writerow(
                {c: _cell(row.get(c, "")) for c in COLUMNS}
            )

    def append_raw(self, *, cost_usd: str, run: str = "manual", **fields) -> None:
        """A row known only by its cost (a test, or spend recorded by hand)."""
        self.append(
            {"date": date.today().isoformat(), "run": run, "set": "dev", **fields}
            | {"cost_usd": cost_usd}
        )


def _cell(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return usd_text(value)
    return str(value)


class SpendTracker:
    """The budget for one live run, against the ledger."""

    SET = "dev"
    LABEL = "Stage 6 budget {budget} (dev-set runs)"

    def __init__(
        self,
        ledger: Ledger,
        *,
        run: str,
        set_name: str = "dev",
        budget: Decimal = BUDGET,
        max_cost: Decimal | None = None,
        prices: Mapping[str, Price] | None = None,
    ) -> None:
        if set_name != self.SET:
            raise ValueError(
                "held-out runs are outside stage 6's budget and can't run in this "
                "stage (decision 42)"
            )
        self.set_name = set_name
        self.ledger = ledger
        self.run = run
        self.budget = budget
        self.max_cost = max_cost
        self.spent_before = ledger.spent()
        self.spent_run = Decimal(0)
        if prices is None:
            from award_agent.extraction.costs import load_prices

            prices = load_prices()
        self.prices = prices

    @property
    def spent(self) -> Decimal:
        return self.spent_before + self.spent_run

    @property
    def left(self) -> Decimal:
        return self.budget - self.spent

    def header(self, estimate: Estimate, what: str) -> list[str]:
        return [
            f"Estimated cost of {what}: {estimate.text()}",
            (
                f"{self.LABEL.format(budget=usd(self.budget))}. Spent so far: "
                f"{usd(self.spent)}. Left: {usd(self.left)}; after this run at its "
                f"high estimate: {usd(self.left - estimate.high)}"
            ),
        ]

    def check_start(self, estimate: Estimate) -> None:
        if self.spent + estimate.high > self.budget:
            raise BudgetError(
                f"not started: {usd(self.spent)} spent so far plus this run's high "
                f"estimate {usd(estimate.high)} is over the {usd(self.budget)} budget"
            )

    def guard(self, bound: Decimal, what: str) -> None:
        """Stop before `what`, which may cost up to `bound`, if it could pass
        the budget or --max-cost."""
        if self.spent + bound > self.budget:
            raise BudgetStop(
                f"stopped before {what}: {usd(self.spent)} spent plus up to "
                f"{usd(bound)} could pass the {usd(self.budget)} budget"
            )
        if self.max_cost is not None and self.spent_run + bound > self.max_cost:
            raise BudgetStop(
                f"stopped before {what}: this run has spent {usd(self.spent_run)}, "
                f"and up to {usd(bound)} more could pass --max-cost {usd(self.max_cost)}"
            )

    def record(
        self, *, model: str, kind: str, case_id: str, usage: Usage, batch: bool
    ) -> Decimal:
        cost = usage_cost(self.prices[model], usage, batch=batch)
        self.ledger.append(
            {
                "date": date.today().isoformat(),
                "run": self.run,
                "set": self.set_name,
                "kind": kind,
                "model": model,
                "case_id": case_id,
                "batch": batch,
                "requests": usage.requests,
                "input_tokens": usage.input_tokens,
                "cache_read_tokens": usage.cache_read_tokens,
                "cache_write_5m_tokens": usage.cache_write_5m_tokens,
                "cache_write_1h_tokens": usage.cache_write_1h_tokens,
                "output_tokens": usage.output_tokens,
                "cost_usd": cost,
            }
        )
        self.spent_run += cost
        return cost


# --- The plan's token assumptions (design 6.2) -----------------------------------


@dataclass(frozen=True)
class PerCall:
    """Low, central and high token counts for one call."""

    low: Usage
    central: Usage
    high: Usage

    def cost(self, price: Price, *, batch: bool) -> Estimate:
        return Estimate(
            low=usage_cost(price, self.low, batch=batch),
            central=usage_cost(price, self.central, batch=batch),
            high=usage_cost(price, self.high, batch=batch),
        )


def _u(input_tokens, output_tokens, **cache) -> Usage:
    return Usage(input_tokens=input_tokens, output_tokens=output_tokens, **cache)


GUIDE_TOKENS = 86_000  # 40 pages of the pay guide (design 6.2)
RETRIES = Decimal("1.1")  # explanations: plus 10% for grounding retries
EXPLANATION = PerCall(_u(3_000, 400), _u(4_500, 800), _u(6_000, 1_200))
JUDGE = PerCall(_u(4_000, 800), _u(4_000, 1_600), _u(4_000, 2_500))
BASELINE_DOCS = PerCall(_u(5_000, 3_000), _u(8_000, 8_000), _u(12_000, 15_000))


def with_guide(per: PerCall, **cache) -> PerCall:
    """The baseline's tokens with the pay guide added as cache tokens."""

    def add(u: Usage) -> Usage:
        return u.model_copy(update={k: v for k, v in cache.items()})

    return PerCall(add(per.low), add(per.central), add(per.high))


GUIDE_READ = with_guide(BASELINE_DOCS, cache_read_tokens=GUIDE_TOKENS)
GUIDE_WRITE = with_guide(BASELINE_DOCS, cache_write_1h_tokens=GUIDE_TOKENS)

AGENT_MODEL = "claude-sonnet-5-5"
OPUS = "claude-opus-5-5"


def explanation_estimate(price: Price, calls: int, *, batch: bool) -> Estimate:
    return EXPLANATION.cost(price, batch=batch).times(calls).times(RETRIES)


def judge_estimate(price: Price, calls: int) -> Estimate:
    return JUDGE.cost(price, batch=False).times(calls)


def baseline_estimate(
    price: Price, *, variant: str, normal: int, batch: int, follow_ups: int = 0
) -> Estimate:
    """`normal` calls first (the first writes the guide to the cache), then
    `batch` calls and `follow_ups`, which read it."""
    if variant == "A":
        return BASELINE_DOCS.cost(price, batch=bool(batch)).times(
            normal + batch + follow_ups
        )
    total = Estimate.zero()
    if normal:
        total += GUIDE_WRITE.cost(price, batch=False)
        total += GUIDE_READ.cost(price, batch=False).times(normal - 1)
    return total + GUIDE_READ.cost(price, batch=True).times(batch + follow_ups)


def extraction_estimate(price: Price, recordings: Path) -> Estimate:
    """One case's two extraction calls, from the recorded runs on this model:
    the cheapest, the mean and the dearest case."""
    per_case: dict[str, Decimal] = {}
    for path in sorted(Path(recordings).glob("DEV-*-*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        u = record["usage"]
        usage = Usage(input_tokens=u["input_tokens"], output_tokens=u["output_tokens"])
        case_id = record["case_id"]
        per_case[case_id] = per_case.get(case_id, Decimal(0)) + usage_cost(
            price, usage, batch=False
        )
    if not per_case:
        raise FileNotFoundError(f"no extraction recordings in {recordings}")
    costs = sorted(per_case.values())
    return Estimate(low=costs[0], central=sum(costs) / len(costs), high=costs[-1])


EXTRACTION_RECORDINGS = REPO_ROOT / "tests" / "extraction" / "recordings" / AGENT_MODEL

PLAN_NAMES = {
    "agent-batch-200": "1. Agent, 200 dev cases, explanations by batch",
    "agent-prompt-dev-40": "2. Agent, explanation prompt development, 40 normal calls",
    "agent-scripted-7": "3a. Agent, 7 scripted first-full-pay-period cases",
    "agent-dont-know-14": '3b. Agent, 14 "doesn\'t know" cases',
    "agent-injection-1": "3c. Agent, the injection case (fresh extraction)",
    "judge-60": "4. Judge, 60 explanations",
    "baseline-b-normal-5": "5. Baseline B, Opus, 5 normal calls",
    "baseline-b-batch-55": "6. Baseline B, Opus, 55 by batch and 6 follow-ups",
    "baseline-a-batch-30": "7. Baseline A, Sonnet, 30 by batch and 3 follow-ups",
}


def plan_estimates(prices: Mapping[str, Price]) -> dict[str, Estimate]:
    sonnet, opus = prices[AGENT_MODEL], prices[OPUS]
    return {
        "agent-batch-200": explanation_estimate(sonnet, 200, batch=True),
        "agent-prompt-dev-40": explanation_estimate(sonnet, 40, batch=False),
        "agent-scripted-7": explanation_estimate(sonnet, 7, batch=False),
        "agent-dont-know-14": explanation_estimate(sonnet, 14, batch=False),
        "agent-injection-1": explanation_estimate(sonnet, 1, batch=False)
        + extraction_estimate(sonnet, EXTRACTION_RECORDINGS),
        "judge-60": judge_estimate(sonnet, 60),
        "baseline-b-normal-5": baseline_estimate(opus, variant="B", normal=5, batch=0),
        "baseline-b-batch-55": baseline_estimate(
            opus, variant="B", normal=0, batch=55, follow_ups=6
        ),
        "baseline-a-batch-30": baseline_estimate(
            sonnet, variant="A", normal=0, batch=30, follow_ups=3
        ),
    }


def plan_table(prices: Mapping[str, Price], spent: Decimal = Decimal(0)) -> str:
    plan = plan_estimates(prices)
    lines = ["| Run | Low | Central | High |", "|---|---|---|---|"]
    for key, est in plan.items():
        e = est.rounded()
        lines.append(
            f"| {PLAN_NAMES[key]} | {usd(e.low)} | {usd(e.central)} | {usd(e.high)} |"
        )
    total = sum(plan.values(), Estimate.zero()).rounded()
    lines.append(
        f"| **Total** | {usd(total.low)} | {usd(total.central)} | {usd(total.high)} |"
    )
    left = BUDGET - spent
    lines.append(
        f"| Left of {usd(BUDGET)} after {usd(spent)} spent | {usd(left - total.low)} | "
        f"{usd(left - total.central)} | {usd(left - total.high)} |"
    )
    return "\n".join(lines)
