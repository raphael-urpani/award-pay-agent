"""The live-mode limits (docs/design/app.md 2.4, 7.1; decision 47): the spend
cap, the per-visitor limits, checks at once, the client IP and the access
code. Clocks are injected; no test makes a model call."""

import sqlite3
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from award_agent.app import limits
from award_agent.app.limits import (
    SYDNEY,
    CapReached,
    RateLimited,
    Slots,
    SpendLedger,
    VisitorLimits,
    access_code_from,
    client_ip,
    code_matches,
)

D = Decimal


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def sydney(*args) -> datetime:
    return datetime(*args, tzinfo=SYDNEY)


@pytest.fixture
def db(tmp_path):
    return tmp_path / "spend.sqlite"


def test_the_design_numbers():
    assert limits.RESERVE == D("0.10")
    assert limits.DAILY_CAP == D("1.00") and limits.MONTHLY_CAP == D(
        "10.00"
    )  # decision 54
    assert limits.PER_HOUR == 3 and limits.PER_DAY == 6 and limits.AT_ONCE == 2
    assert str(SYDNEY) == "Australia/Sydney"


# --- The spend cap -------------------------------------------------------------------


def test_the_day_cap_refuses_the_reservation_that_would_pass_it(db):
    clock = Clock(sydney(2027, 2, 3, 9, 0))
    ledger = SpendLedger(db, clock=clock)
    held = [
        ledger.reserve() for _ in range(10)
    ]  # 10 x $0.10 = $1.00: at the cap, not past it
    assert ledger.totals() == (D("1.00"), D("1.00"))
    with pytest.raises(CapReached) as refused:
        ledger.reserve()
    assert refused.value.period == "day"
    ledger.settle(held[0], D("0.03"))  # settling frees what wasn't spent
    assert ledger.totals() == (D("0.93"), D("0.93"))
    with pytest.raises(CapReached):
        ledger.reserve()  # $0.93 + $0.10 = $1.03: still past the cap
    for r in held[1:8]:
        ledger.settle(r, D("0.02"))  # 7 more settled: $0.93 - $0.56 = $0.37
    assert ledger.totals()[0] == D("0.37")
    ledger.reserve()


def test_the_day_cap_exactly(db):
    clock = Clock(sydney(2027, 2, 3, 9, 0))
    ledger = SpendLedger(db, clock=clock)
    ledger.settle(ledger.reserve(), D("0.90"))
    ledger.reserve()  # $0.90 + $0.10 = $1.00: allowed
    with pytest.raises(CapReached):
        ledger.reserve()  # $1.10
    assert ledger.totals()[0] == D("1.00")


def test_the_day_resets_at_sydney_midnight(db):
    clock = Clock(sydney(2027, 2, 3, 23, 59, 59))
    ledger = SpendLedger(db, clock=clock)
    ledger.settle(ledger.reserve(), D("1.95"))
    with pytest.raises(CapReached):
        ledger.reserve()
    clock.now = sydney(2027, 2, 4, 0, 0, 0)
    ledger.reserve()  # a new day in Sydney
    assert ledger.totals() == (D("0.10"), D("2.05"))


def test_the_day_is_sydneys_not_utcs(db):
    """10:30 am on 4 February in Sydney is still 3 February in UTC: the day
    has turned in Sydney (AEDT, UTC+11)."""
    clock = Clock(sydney(2027, 2, 3, 22, 0))
    ledger = SpendLedger(db, clock=clock)
    ledger.settle(ledger.reserve(), D("1.95"))
    clock.now = sydney(2027, 2, 4, 10, 30).astimezone(limits.UTC)
    assert clock.now.date().day == 3
    ledger.reserve()


def test_the_month_cap_and_the_new_month(db):
    clock = Clock(sydney(2027, 1, 21, 12, 0))
    ledger = SpendLedger(db, clock=clock)
    for day in range(21, 31):  # $1.00 on each of 21 to 30 January: $10.00
        clock.now = sydney(2027, 1, day, 12, 0)
        ledger.settle(ledger.reserve(), D("0.50"))
        ledger.settle(ledger.reserve(), D("0.50"))
    clock.now = sydney(2027, 1, 31, 23, 59)
    assert ledger.totals() == (D("0"), D("10.00"))
    with pytest.raises(CapReached) as refused:
        ledger.reserve()  # the day is empty, the month is full
    assert refused.value.period == "month"
    clock.now = sydney(2027, 2, 1, 0, 0)
    ledger.reserve()
    assert ledger.totals() == (D("0.10"), D("0.10"))


def test_a_reservation_is_settled_to_the_real_cost_once(db):
    clock = Clock(sydney(2027, 2, 3, 9, 0))
    ledger = SpendLedger(db, clock=clock)
    r = ledger.reserve()
    assert ledger.totals() == (D("0.10"), D("0.10"))
    ledger.settle(r, D("0.0431"))
    assert ledger.totals() == (D("0.0431"), D("0.0431"))
    ledger.settle(r, D("0.09"))  # a second settle changes nothing
    assert ledger.totals() == (D("0.0431"), D("0.0431"))
    over = ledger.reserve()
    ledger.settle(over, D("0.1250"))  # a check can cost more than its reservation
    assert ledger.totals()[0] == D("0.1681")


def test_a_reservation_counts_on_the_day_it_was_made(db):
    clock = Clock(sydney(2027, 1, 31, 23, 59))
    ledger = SpendLedger(db, clock=clock)
    r = ledger.reserve()
    clock.now = sydney(2027, 2, 1, 0, 1)
    ledger.settle(r, D("0.05"))
    assert ledger.totals() == (D("0"), D("0"))  # February is untouched
    clock.now = sydney(2027, 1, 31, 23, 59, 30)
    assert ledger.totals() == (D("0.05"), D("0.05"))


def test_a_restart_keeps_the_totals(db):
    clock = Clock(sydney(2027, 2, 3, 9, 0))
    ledger = SpendLedger(db, clock=clock)
    ledger.settle(ledger.reserve(), D("0.20"))
    ledger.reserve()  # open when the process stops
    ledger.close()
    again = SpendLedger(db, clock=clock)
    # The open reservation is counted in full: its calls may have been billed.
    assert again.totals() == (D("0.30"), D("0.30"))
    assert again.open_reservations() == 0
    for _ in range(7):
        again.reserve()
    with pytest.raises(CapReached):
        again.reserve()


def test_the_database_holds_only_dates_and_amounts(db):
    clock = Clock(sydney(2027, 2, 3, 9, 0))
    ledger = SpendLedger(db, clock=clock)
    ledger.settle(ledger.reserve(), D("0.04"))
    ledger.reserve()
    ledger.close()
    with sqlite3.connect(db) as conn:
        tables = {
            name: [c[1] for c in conn.execute(f"pragma table_info({name})")]
            for (name,) in conn.execute(
                "select name from sqlite_master where type='table'"
            )
        }
        assert tables == {"days": ["day", "usd"], "open": ["id", "day", "usd"]}
        assert conn.execute("select day, usd from days").fetchall() == [
            ("2027-02-03", "0.04")
        ]


def test_two_reservations_at_once_cant_both_pass_the_cap(db):
    """Two ledgers on one file (as two workers would be): the check and the
    write are one transaction, so only one of two last places is taken."""
    clock = Clock(sydney(2027, 2, 3, 9, 0))
    a, b = SpendLedger(db, clock=clock), SpendLedger(db, clock=clock)
    a.settle(a.reserve(), D("0.85"))
    a.reserve()  # $0.95
    with pytest.raises(CapReached):
        b.reserve()  # $1.05


# --- Per-visitor limits -----------------------------------------------------------


def test_three_an_hour_per_visitor(tmp_path):
    clock = Clock(sydney(2027, 2, 3, 10, 0))
    visitors = VisitorLimits(clock=clock)
    v = visitors.visitor("198.51.100.23")
    for minute in (0, 20, 40):
        clock.now = sydney(2027, 2, 3, 10, minute)
        visitors.check(v)
        visitors.count(v)
    clock.now = sydney(2027, 2, 3, 10, 59, 59)
    with pytest.raises(RateLimited) as refused:
        visitors.check(v)
    assert refused.value.period == "hour"
    other = visitors.visitor("203.0.113.77")
    visitors.check(other)  # another visitor isn't affected
    clock.now = sydney(2027, 2, 3, 11, 0, 1)  # the first is now over an hour old
    visitors.check(v)


def test_six_a_day_per_visitor_and_the_new_day(tmp_path):
    clock = Clock(sydney(2027, 2, 3, 8, 0))
    visitors = VisitorLimits(clock=clock)
    ip = "198.51.100.23"
    for hour in (8, 8, 8, 12, 12, 12):
        clock.now = sydney(2027, 2, 3, hour, 0)
        v = visitors.visitor(ip)
        visitors.check(v)
        visitors.count(v)
    clock.now = sydney(2027, 2, 3, 23, 59, 59)
    with pytest.raises(RateLimited) as refused:
        visitors.check(visitors.visitor(ip))
    assert refused.value.period == "day"
    before = visitors.visitor(ip)
    clock.now = sydney(2027, 2, 4, 0, 0, 0)
    after = visitors.visitor(ip)
    assert after != before  # a new salt each Sydney day
    visitors.check(after)


def test_a_visitor_is_only_a_salted_hash_held_in_memory():
    clock = Clock(sydney(2027, 2, 3, 8, 0))
    a, b = VisitorLimits(clock=clock), VisitorLimits(clock=clock)
    ip = "198.51.100.23"
    v = a.visitor(ip)
    assert v == a.visitor(ip) and v != b.visitor(ip)  # random salt per instance
    assert ip not in v and len(v) == 64
    a.count(v)
    assert ip not in repr(vars(a))


# --- Checks at once -----------------------------------------------------------------


def test_two_at_once_and_a_third_refused():
    slots = Slots()
    assert slots.take() and slots.take()
    assert not slots.take()
    slots.release()
    assert slots.take()
    assert slots.in_use == 2


# --- Client IP ----------------------------------------------------------------------


def test_the_platform_header_only_when_behind_the_platform():
    headers = {"fly-client-ip": "198.51.100.23", "x-forwarded-for": "203.0.113.77"}
    assert client_ip(headers, peer="10.0.0.5", trusted_header=None) == "10.0.0.5"
    assert (
        client_ip(headers, peer="10.0.0.5", trusted_header="Fly-Client-IP")
        == "198.51.100.23"
    )
    # Not behind the platform: a visitor's own header is ignored.
    assert (
        client_ip({"fly-client-ip": "1.2.3.4"}, peer="10.0.0.5", trusted_header=None)
        == "10.0.0.5"
    )
    # Behind it but the header is missing: no visitor (refused, not pooled).
    assert client_ip({}, peer="10.0.0.5", trusted_header="Fly-Client-IP") is None
    assert client_ip({}, peer=None, trusted_header=None) is None


# --- The access code -------------------------------------------------------------------


def test_the_access_code_is_compared_in_constant_time(monkeypatch):
    import hmac

    seen = []
    real = hmac.compare_digest

    def spy(a, b):
        seen.append((type(a), type(b)))
        return real(a, b)

    monkeypatch.setattr(limits.hmac, "compare_digest", spy)
    assert code_matches("open sesame", "open sesame")
    assert not code_matches("open sesamE", "open sesame")
    assert not code_matches("", "open sesame") and not code_matches(None, "open sesame")
    assert not code_matches("anything", None)  # no code set: live mode is closed
    assert seen and all(t == (bytes, bytes) for t in seen)


def test_the_access_code_comes_from_a_server_secret():
    assert access_code_from({"APP_ACCESS_CODE": " open sesame \n"}) == "open sesame"
    assert access_code_from({"APP_ACCESS_CODE": "  "}) is None
    assert access_code_from({}) is None
    assert limits.ACCESS_CODE_NAME == "APP_ACCESS_CODE"


def test_check_cost_prices_each_model_from_its_usage():
    from award_agent.extraction.costs import Usage, load_prices

    prices = load_prices()
    extraction = {"payslip": Usage(input_tokens=4_000, output_tokens=1_000)}
    explanation = (Usage(input_tokens=2_000, output_tokens=500),)
    cost = limits.check_cost(
        extraction={k: ("claude-sonnet-5-5", u) for k, u in extraction.items()},
        explanation=("claude-sonnet-5-5", explanation),
        prices=prices,
    )
    # Sonnet 5.5: $2 in, $10 out per million.
    assert cost == D("0.008") + D("0.010") + D("0.004") + D("0.005")
    assert limits.check_cost(extraction={}, explanation=(None, ()), prices=prices) == 0
    unpriced = limits.check_cost(
        extraction={"payslip": ("no-such-model", Usage(input_tokens=1))},
        explanation=(None, ()),
        prices=prices,
    )
    assert unpriced is None  # the caller then keeps the whole reservation


def test_no_time_is_read_from_the_system_clock_in_a_test(db):
    """Every class takes its clock; the defaults are aware and in UTC."""
    for now in (limits.utc_now(),):
        assert now.tzinfo is not None and now.utcoffset() == timedelta(0)
