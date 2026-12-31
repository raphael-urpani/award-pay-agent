"""Costs, computed by code from a committed price table
(docs/design/extraction.md sections 5.3 and 7.3; data/SOURCES.md).

PydanticAI's own cost figure is logged beside ours as a cross-check only.
"""

import csv
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from award_agent.rules.models import Frozen

REPO_ROOT = Path(__file__).resolve().parents[3]
PRICES = REPO_ROOT / "data" / "anthropic_prices.csv"
MTOK = Decimal(1_000_000)

# Design 5.3: per case 10,000-14,000 input and 2,500-6,000 output tokens,
# two calls a case. Replaced by measured tokens after the first live slice.
PER_CALL_LOW = (5_000, 1_250)
PER_CALL_HIGH = (7_000, 3_000)


class Price(Frozen):
    model: str
    input_per_mtok: Decimal  # USD per million tokens
    output_per_mtok: Decimal
    batch_input_per_mtok: Decimal
    batch_output_per_mtok: Decimal
    max_input_tokens: int | None  # above this a different price applies
    source: str
    read_on: date
    # Prompt-cache prices (stage 6c). A batch call pays these times the batch
    # discount (batch input / input): the pricing page says they stack.
    cache_write_5m_per_mtok: Decimal | None = None
    cache_write_1h_per_mtok: Decimal | None = None
    cache_read_per_mtok: Decimal | None = None


def _optional(text: str | None) -> Decimal | None:
    return Decimal(text) if text else None


def load_prices(path: Path = PRICES) -> dict[str, Price]:
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return {
        row["model"]: Price(
            model=row["model"],
            input_per_mtok=Decimal(row["input_usd_per_mtok"]),
            output_per_mtok=Decimal(row["output_usd_per_mtok"]),
            batch_input_per_mtok=Decimal(row["batch_input_usd_per_mtok"]),
            batch_output_per_mtok=Decimal(row["batch_output_usd_per_mtok"]),
            max_input_tokens=int(row["max_input_tokens"])
            if row["max_input_tokens"]
            else None,
            source=row["source"],
            read_on=date.fromisoformat(row["read_on"]),
            cache_write_5m_per_mtok=_optional(row.get("cache_write_5m_usd_per_mtok")),
            cache_write_1h_per_mtok=_optional(row.get("cache_write_1h_usd_per_mtok")),
            cache_read_per_mtok=_optional(row.get("cache_read_usd_per_mtok")),
        )
        for row in rows
    }


def call_cost(
    price: Price,
    input_tokens: int,
    output_tokens: int,
    *,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> Decimal:
    if cache_read_tokens or cache_write_tokens:
        raise ValueError(
            "prompt cache tokens have no price in the table: add one before using them"
        )
    if price.max_input_tokens is not None and input_tokens > price.max_input_tokens:
        raise ValueError(
            f"{input_tokens} input tokens is over {price.max_input_tokens}, where "
            f"{price.model} has a different price: add it to the table"
        )
    return (
        input_tokens * price.input_per_mtok + output_tokens * price.output_per_mtok
    ) / MTOK


class Usage(Frozen):
    """One call's tokens, as Anthropic bills them (stage 6c).

    input_tokens is the uncached input only, as in Anthropic's own usage.
    PydanticAI's input_tokens includes the cache reads and writes: use
    from_run() to split it."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0
    requests: int = 1

    @classmethod
    def from_run(cls, usage) -> "Usage":
        """From PydanticAI's RunUsage or RequestUsage."""
        write = usage.cache_write_tokens
        write_1h = min(getattr(usage, "cache_write_1h_tokens", 0) or 0, write)
        return cls(
            input_tokens=usage.input_tokens - usage.cache_read_tokens - write,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_5m_tokens=write - write_1h,
            cache_write_1h_tokens=write_1h,
            requests=getattr(usage, "requests", 1) or 1,
        )

    @property
    def total_input(self) -> int:
        return (
            self.input_tokens
            + self.cache_read_tokens
            + self.cache_write_5m_tokens
            + self.cache_write_1h_tokens
        )

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            **{
                name: getattr(self, name) + getattr(other, name)
                for name in type(self).model_fields
            }
        )


def _cache_price(price: Price, name: str) -> Decimal:
    value = getattr(price, name)
    if value is None:
        raise ValueError(f"{price.model} has no {name} in the price table: add it")
    return value


def usage_cost(price: Price, usage: Usage, *, batch: bool) -> Decimal:
    """What a call costs, from the price table: normal or batch, with the
    prompt cache. Batch and cache discounts combine (data/SOURCES.md)."""
    if (
        price.max_input_tokens is not None
        and usage.total_input > price.max_input_tokens
    ):
        raise ValueError(
            f"{usage.total_input} input tokens is over {price.max_input_tokens}, where "
            f"{price.model} has a different price: add it to the table"
        )
    if batch:
        input_price, output_price = (
            price.batch_input_per_mtok,
            price.batch_output_per_mtok,
        )
    else:
        input_price, output_price = price.input_per_mtok, price.output_per_mtok
    discount = input_price / price.input_per_mtok
    cost = usage.input_tokens * input_price + usage.output_tokens * output_price
    for tokens, name in (
        (usage.cache_read_tokens, "cache_read_per_mtok"),
        (usage.cache_write_5m_tokens, "cache_write_5m_per_mtok"),
        (usage.cache_write_1h_tokens, "cache_write_1h_per_mtok"),
    ):
        if tokens:
            cost += tokens * _cache_price(price, name) * discount
    return cost / MTOK


def usd_text(amount: Decimal) -> str:
    """A cost as plain text with no trailing zeros and no exponent."""
    text = format(amount, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def batch_equivalent_cost(price: Price, usage: Usage) -> Decimal:
    """What the same tokens would cost as a batch call that reads every cached
    token (decision 39's $0.22 rule judges output size, not the one-off cache
    write a normal call makes)."""
    read = (
        usage.cache_read_tokens
        + usage.cache_write_5m_tokens
        + usage.cache_write_1h_tokens
    )
    return usage_cost(
        price,
        Usage(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=read,
        ),
        batch=True,
    )


def _cents(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def estimate(price: Price, calls: int) -> tuple[Decimal, Decimal]:
    """Low and high cost for `calls` uncached calls."""
    return (
        _cents(calls * call_cost(price, *PER_CALL_LOW)),
        _cents(calls * call_cost(price, *PER_CALL_HIGH)),
    )


def call_cost_high(price: Price) -> Decimal:
    """The most one call is expected to cost (for --max-cost)."""
    return call_cost(price, *PER_CALL_HIGH)


KEY_PATTERN = re.compile(r"sk-ant[\w-]*")


def scrub(text: str) -> str:
    """Anything that looks like an API key, removed (for logs and messages)."""
    return KEY_PATTERN.sub("[redacted]", text)
