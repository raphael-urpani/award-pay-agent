"""Live-mode limits (docs/design/app.md 2.4 and 7.1; decisions 47 and 50).

- **The spend cap:** $1.00 a day and $10.00 a month (the day was $2.00 until
  decision 54). Before any model call a
  check reserves RESERVE ($0.10); it is refused if the reservation would take
  the day's or the month's spend (settled and open) past its cap. When the
  check ends it is settled to its real cost, priced from its usage. The totals
  live in SQLite: a file keeps them across a restart, and a reservation still
  open at a restart counts in full, since its calls may have been billed. On
  Community Cloud (no persistent disk) the database is in memory, so a restart
  starts at $0 and the app's own Anthropic workspace limit is the backstop.
  Only dates, dollar amounts and random reservation IDs are stored.
- **Days and months** are Australia/Sydney's (Melbourne keeps the same clock).
- **Per visitor:** 3 checks in any 60 minutes and 6 a Sydney day. A visitor
  is an HMAC-SHA256 of their IP under a random salt made in memory for each
  Sydney day; the raw address is never kept, stored or logged. At midnight the
  salt and the counts go, so the hour starts afresh too.
- **Checks at once:** at most AT_ONCE requests making model calls, across the
  whole app.
- **The client IP:** the hosting platform's own header, only when the app is
  configured as behind it; otherwise the connection's peer address, and any
  forwarding header a visitor sends is ignored.
- **The access code:** from a server secret (APP_ACCESS_CODE), compared in
  constant time, never logged.
"""

import hmac
import secrets
import sqlite3
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo

from award_agent.extraction.costs import Price, Usage, usage_cost

SYDNEY = ZoneInfo("Australia/Sydney")
RESERVE = Decimal("0.10")
DAILY_CAP = Decimal(
    "1.00"
)  # $2 until decision 54: no persistent disk on Community Cloud
MONTHLY_CAP = Decimal("10.00")
PER_HOUR = 3
PER_DAY = 6
AT_ONCE = 2
ACCESS_CODE_NAME = "APP_ACCESS_CODE"

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def sydney_day(now: datetime) -> date:
    return now.astimezone(SYDNEY).date()


# --- The spend cap -----------------------------------------------------------------


class CapReached(Exception):
    def __init__(self, period: str) -> None:
        super().__init__(f"the {period}'s spend cap is reached")
        self.period = period  # "day" or "month"


@dataclass(frozen=True)
class Reservation:
    id: str
    day: str  # the Sydney day it was made, as YYYY-MM-DD


class SpendLedger:
    """The day and month totals, in SQLite. Every reserve is one immediate
    transaction, so two processes on one file can't both take the last place."""

    def __init__(
        self,
        path: Path | str,
        *,
        clock: Clock = utc_now,
        daily_cap: Decimal = DAILY_CAP,
        monthly_cap: Decimal = MONTHLY_CAP,
        reserve: Decimal = RESERVE,
    ) -> None:
        self.clock = clock
        self.daily_cap, self.monthly_cap, self.amount = daily_cap, monthly_cap, reserve
        self.path = path  # a file, or ":memory:" (decision 54)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(
            path, isolation_level=None, check_same_thread=False, timeout=10
        )
        with self._transaction() as db:
            db.execute(
                "create table if not exists days (day text primary key, usd text not null)"
            )
            db.execute(
                "create table if not exists open "
                "(id text primary key, day text not null, usd text not null)"
            )
            # Open at a restart: counted in full (their calls may have been billed).
            for rid, day, usd in db.execute("select id, day, usd from open").fetchall():
                self._add(db, day, Decimal(usd))
                db.execute("delete from open where id = ?", (rid,))

    def _transaction(self):
        ledger = self

        class Transaction:
            def __enter__(self):
                ledger._lock.acquire()
                ledger._db.execute("begin immediate")
                return ledger._db

            def __exit__(self, kind, value, tb):
                try:
                    ledger._db.execute("commit" if kind is None else "rollback")
                finally:
                    ledger._lock.release()

        return Transaction()

    @staticmethod
    def _add(db, day: str, usd: Decimal) -> None:
        row = db.execute("select usd from days where day = ?", (day,)).fetchone()
        total = (Decimal(row[0]) if row else Decimal(0)) + usd
        db.execute(
            "insert into days (day, usd) values (?, ?) "
            "on conflict(day) do update set usd = excluded.usd",
            (day, str(total)),
        )

    @staticmethod
    def _spent(db, day: date) -> tuple[Decimal, Decimal]:
        today, month = day.isoformat(), day.isoformat()[:7] + "-%"
        total = Decimal(0)
        on_day = on_month = total
        for table in ("days", "open"):
            for d, usd in db.execute(
                f"select day, usd from {table} where day like ?", (month,)
            ):
                on_month += Decimal(usd)
                if d == today:
                    on_day += Decimal(usd)
        return on_day, on_month

    def totals(self) -> tuple[Decimal, Decimal]:
        """Today's and this month's spend in Sydney, settled and open."""
        with self._transaction() as db:
            return self._spent(db, sydney_day(self.clock()))

    def open_reservations(self) -> int:
        with self._transaction() as db:
            return db.execute("select count(*) from open").fetchone()[0]

    def reserve(self) -> Reservation:
        day = sydney_day(self.clock())
        with self._transaction() as db:
            on_day, on_month = self._spent(db, day)
            if on_month + self.amount > self.monthly_cap:
                raise CapReached("month")
            if on_day + self.amount > self.daily_cap:
                raise CapReached("day")
            reservation = Reservation(id=secrets.token_hex(16), day=day.isoformat())
            db.execute(
                "insert into open (id, day, usd) values (?, ?, ?)",
                (reservation.id, reservation.day, str(self.amount)),
            )
            return reservation

    def settle(self, reservation: Reservation, cost: Decimal) -> None:
        """Replaces the reservation with what the check cost, on the day it
        was made. A second settle does nothing."""
        with self._transaction() as db:
            gone = db.execute(
                "delete from open where id = ?", (reservation.id,)
            ).rowcount
            if gone:
                self._add(db, reservation.day, cost)

    def close(self) -> None:
        self._db.close()


def document_usage(result) -> Usage:
    """An extraction call's tokens as Anthropic bills them (as in the
    held-out run): its input_tokens include the cache reads and writes."""
    return Usage(
        input_tokens=result.input_tokens
        - result.cache_read_tokens
        - result.cache_write_tokens,
        output_tokens=result.output_tokens,
        cache_read_tokens=result.cache_read_tokens,
        cache_write_5m_tokens=result.cache_write_tokens,
        requests=result.requests,
    )


def check_cost(
    *,
    extraction: Mapping[str, tuple[str, Usage]],
    explanation: tuple[str | None, tuple[Usage, ...]],
    prices: Mapping[str, Price],
) -> Decimal | None:
    """A check's cost from its usage at normal (not batch) prices; None if a
    model that was called isn't in the price table."""
    total = Decimal(0)
    model, calls = explanation
    priced = [*extraction.values(), *((model, u) for u in calls)]
    for name, usage in priced:
        if name not in prices:
            return None
        total += usage_cost(prices[name], usage, batch=False)
    return total


# --- Per-visitor limits ---------------------------------------------------------------


class RateLimited(Exception):
    def __init__(self, period: str) -> None:
        super().__init__(f"the visitor's {period} limit is reached")
        self.period = period  # "hour" or "day"


class VisitorLimits:
    """Counts checks per visitor in memory, keyed by a salted hash."""

    def __init__(
        self,
        *,
        clock: Clock = utc_now,
        per_hour: int = PER_HOUR,
        per_day: int = PER_DAY,
    ):
        self.clock = clock
        self.per_hour, self.per_day = per_hour, per_day
        self._day: date | None = None
        self._salt = b""
        self._seen: dict[str, list[datetime]] = {}

    def _roll(self) -> datetime:
        now = self.clock()
        if sydney_day(now) != self._day:
            self._day = sydney_day(now)
            self._salt = secrets.token_bytes(32)
            self._seen = {}
        return now

    def visitor(self, ip: str) -> str:
        self._roll()
        return hmac.new(self._salt, ip.encode(), sha256).hexdigest()

    def check(self, visitor: str) -> None:
        now = self._roll()
        seen = self._seen.get(visitor, [])
        if len(seen) >= self.per_day:
            raise RateLimited("day")
        if sum(1 for t in seen if now - t < timedelta(hours=1)) >= self.per_hour:
            raise RateLimited("hour")

    def count(self, visitor: str) -> None:
        now = self._roll()
        self._seen.setdefault(visitor, []).append(now)


# --- Checks at once ------------------------------------------------------------------


class Slots:
    def __init__(self, limit: int = AT_ONCE) -> None:
        self.limit = limit
        self.in_use = 0

    def take(self) -> bool:
        if self.in_use >= self.limit:
            return False
        self.in_use += 1
        return True

    def release(self) -> None:
        self.in_use = max(0, self.in_use - 1)


# --- Client IP and the access code -------------------------------------------------------


def client_ip(
    headers: Mapping[str, str], *, peer: str | None, trusted_header: str | None
) -> str | None:
    """The visitor's address: the platform's header when behind it (and None
    if it's missing), else the connection's peer."""
    if trusted_header is None:
        return peer or None
    lowered = {k.lower(): v for k, v in headers.items()}
    value = lowered.get(trusted_header.lower(), "").strip()
    return value or None


def code_matches(given: str | None, expected: str | None) -> bool:
    if not expected:
        return False  # no code set: live mode is closed
    return hmac.compare_digest((given or "").encode(), expected.encode())


def access_code_from(environ: Mapping[str, str]) -> str | None:
    """The server secret, from the process environment (design 2.4)."""
    value = environ.get(ACCESS_CODE_NAME, "").strip()
    return value or None
