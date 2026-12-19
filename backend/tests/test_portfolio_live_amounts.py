"""A holding entered as a dollar amount follows the price (owner 2026-12-18, "Build both parts").

`portfolio_live_amounts.py` + migration 221. Three layers: the pure value math (splits, spin-offs,
outages, bad data), the table reads / writes (missing table, bounded lookups), and the two callers
(`_read_portfolio`, `PUT /portfolios/{id}/holdings`). No network, no database.
"""
import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.api.v1.endpoints import portfolios as ep
from app.config import settings
from app.services import portfolio_insights_service as pis
from app.services import portfolio_live_amounts as live
from app.services.corporate_actions_service import (
    CorporateActionsService,
    ShareBasisHistory,
    derive_adjustment_events,
)

#: Friday 2026-12-18, 11:00 ET.
NOW = datetime(2026, 12, 18, 16, 0, tzinfo=timezone.utc)


def basis(entered=1000.0, shares=10.0, price=100.0, at=None, **ago):
    return live.AmountBasis(entered, shares, price, at or NOW - timedelta(**(ago or {"days": 1})))


def history(raw, splits=()):
    """A history derived exactly as production does: ``raw`` = {date: traded close}; ``splits`` =
    (first session on the new count, new shares per old share)."""
    def adjusted(day, close):
        for on, ratio in splits:
            if day < on:
                close /= ratio
        return close

    raw_rows = [{"date": d, "adjClose": c} for d, c in raw.items()]
    full_rows = [{"date": d, "close": adjusted(d, c)} for d, c in raw.items()]
    return ShareBasisHistory(derive_adjustment_events(full_rows, raw_rows), dict(raw))


WEEK = ["2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16",
        "2026-12-17"]


def closes(*values, days=WEEK):
    return dict(zip(days, values))


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_LIVE_AMOUNTS_ENABLED", True)
    monkeypatch.setattr(live, "_table_missing_at", None)
    live._history_memo.clear()
    live._history_inflight.clear()
    live._history_failures.clear()
    yield
    live._history_memo.clear()
    live._history_failures.clear()
    live._history_inflight.clear()


# ── The value math ──────────────────────────────────────────────────────────────────────


def test_the_first_read_starts_the_amount_at_todays_price():
    got = live.settle(1000.0, 33.0, None, NOW)
    assert got.value == 1000.0                      # exact, no float dust
    assert got.store == live.AmountBasis(1000.0, 1000.0 / 33.0, 33.0, NOW)


@pytest.mark.parametrize("price, expected", [(110.0, 1100.0), (90.0, 900.0), (100.0, 1000.0)])
def test_the_value_follows_the_price(price, expected):
    got = live.settle(1000.0, price, basis(), NOW)
    assert got.value == pytest.approx(expected)
    assert got.store is None                        # checked a day ago: nothing to write yet


def test_small_moves_add_up_over_many_checks():
    """Each check compares with the LAST one, and the shares never change without a split."""
    held, price, at = basis(), 100.0, NOW
    for _ in range(20):                             # +5 % every 3 days
        price, at = price * 1.05, at + timedelta(days=3)
        got = live.settle(1000.0, price, held, at)
        assert got.store is not None and got.store.shares == 10.0
        held = got.store
    assert got.value == pytest.approx(1000.0 * 1.05 ** 20)


def test_a_different_typed_amount_restarts_and_an_equal_one_does_not():
    assert live.settle(1000.0, 110.0, basis(entered=1000.004), NOW).value == pytest.approx(1100.0)
    got = live.settle(2000.0, 110.0, basis(), NOW)
    assert got.value == 2000.0 and got.store.entered == 2000.0 and got.store.last_price == 110.0


def test_no_price_keeps_the_last_known_value_or_the_typed_amount():
    assert live.settle(1000.0, None, basis(price=120.0), NOW) == live.Settled(1200.0, why="no_price")
    assert live.settle(1000.0, None, None, NOW) == live.Settled(1000.0, why="no_price")
    # The stored row belongs to another amount: what was typed, never the old row's value.
    assert live.settle(500.0, None, basis(), NOW).value == 500.0


@pytest.mark.parametrize("entered, price, held", [
    (1000.0, 1e-300, None),                                   # shares overflow on division
    (1e17, 1e-300, None),
    (1000.0, 100.0, basis(shares=1e308, price=1e10)),         # kept value overflows
    (1000.0, 1e300, basis(shares=1e10, price=1e299)),         # value overflows
])
def test_extreme_numbers_stay_finite_and_positive(entered, price, held):
    got = live.settle(entered, price, held, NOW)
    assert math.isfinite(got.value) and got.value > 0
    if got.store is not None:
        assert math.isfinite(got.store.shares) and got.store.shares > 0


def test_a_value_past_the_float_range_keeps_the_last_one():
    got = live.settle(1000.0, 1.5e304, basis(shares=1e5, price=1e303), NOW, can_split=False)
    assert got == live.Settled(1e308, why="unusable")


# ── Splits ──────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("ratio", [10.0, 4.0, 3.0, 2.0, 1.5, 1 / 8, 1 / 20,
                                   5 / 4, 4 / 3, 5 / 3, 6 / 5, 7 / 4])
def test_a_settled_split_keeps_the_value(ratio):
    after = 100.0 / ratio
    h = history(closes(100, 101, 100, after, after, after, after), [("2026-12-14", ratio)])
    got = live.settle(1000.0, after, basis(days=7), NOW, history=h)
    assert got.why == "checked"
    assert got.value == pytest.approx(1000.0)
    assert got.store.shares == pytest.approx(10.0 * ratio)


def test_two_splits_since_the_last_check_compound():
    h = history(closes(100, 100, 50, 50, 5, 5, 5), [("2026-12-11", 2.0), ("2026-12-15", 10.0)])
    got = live.settle(1000.0, 5.0, basis(days=20), NOW, history=h)
    assert got.store.shares == pytest.approx(200.0) and got.value == pytest.approx(1000.0)


def test_a_split_before_the_last_check_is_not_applied_again():
    h = history(closes(100, 10, 10, 10, 10, 10, 10), [("2026-12-10", 10.0)])
    # Checked the day after the split, at the new price.
    held = basis(shares=100.0, price=10.0, at=datetime(2026, 12, 11, 15, tzinfo=timezone.utc))
    got = live.settle(1000.0, 8.0, held, NOW, history=history(
        closes(100, 10, 10, 8, 8, 8, 8), [("2026-12-10", 10.0)]))
    assert got.store.shares == 100.0 and got.value == pytest.approx(800.0)
    assert live.split_factor(h, held) == 1.0
    later = basis(shares=100.0, price=10.0, at=datetime(2026, 12, 16, 15, tzinfo=timezone.utc))
    assert live.split_factor(h, later) == 1.0


@pytest.mark.parametrize("seen_price, factor", [(100.0, 10.0), (10.2, 1.0)])
def test_the_price_decides_a_split_on_the_day_of_the_last_check(seen_price, factor):
    """Checked on the split day: the quote carried either the old price or already the new one."""
    h = history(closes(100, 100, 100, 10, 10, 10, 10), [("2026-12-14", 10.0)])
    held = basis(price=seen_price, at=datetime(2026, 12, 14, 12, tzinfo=timezone.utc))
    assert live.split_factor(h, held) == pytest.approx(factor)


def test_a_stale_quote_the_day_after_a_split_still_gets_the_split():
    """The quote still showed Monday's old price when the row was checked on Tuesday."""
    h = history(closes(100, 100, 100, 10, 10, 10, 10), [("2026-12-14", 10.0)])
    held = basis(price=100.0, at=datetime(2026, 12, 15, 15, tzinfo=timezone.utc))
    assert live.split_factor(h, held) == pytest.approx(10.0)


def test_a_split_this_morning_is_not_a_crash():
    """The bars end yesterday, so nothing names the split yet: the value holds, nothing is stored;
    two days later the series has it and the shares are multiplied."""
    today = live.settle(1000.0, 10.1, basis(), NOW, history=history(closes(*[100.0] * 7)))
    assert today.why == "held" and today.store is None
    assert today.value == pytest.approx(1000.0)

    days = WEEK + ["2026-12-18", "2026-12-21"]
    later = NOW + timedelta(days=5)
    h = history(closes(*[100.0] * 7, 10.1, 10.2, days=days), [("2026-12-18", 10.0)])
    got = live.settle(1000.0, 10.2, basis(), later, history=h)
    assert got.why == "checked" and got.value == pytest.approx(1020.0)


def test_a_split_yesterday_already_in_the_series_is_applied_today():
    h = history(closes(100, 100, 100, 100, 100, 100, 10), [("2026-12-17", 10.0)])
    got = live.settle(1000.0, 10.3, basis(days=4), NOW, history=h)
    assert got.why == "checked" and got.value == pytest.approx(1030.0)


def test_a_split_the_vendor_has_not_restated_yet_is_not_stored():
    """Both series already show the new price but the adjusted one is not restated: no event, and
    the raw close equals the live price. Only closes two days old count as final."""
    h = history(closes(100, 100, 100, 100, 100, 100, 10))
    got = live.settle(1000.0, 10.0, basis(days=4), NOW, history=h)
    assert got.why == "held" and got.store is None and got.value == pytest.approx(1000.0)


def test_a_3_for_2_split_not_in_the_series_yet_is_never_stored():
    """x0.667 is inside the believable band, so it is shown, but the row must not move forward
    (that would lose the split for good)."""
    got = live.settle(1000.0, 66.7, basis(), NOW, history=history(closes(*[100.0] * 7)))
    assert got.why == "unsettled" and got.store is None


def test_a_real_crash_is_believed_once_the_closes_are_final():
    h = history(closes(100, 100, 100, 20, 20, 21, 20))
    got = live.settle(1000.0, 20.0, basis(days=7), NOW, history=h)
    assert got.why == "checked" and got.value == pytest.approx(200.0)
    assert got.store.shares == 10.0


THURSDAY = datetime(2026, 12, 17, 19, 0, tzinfo=timezone.utc)          # 14:00 ET


@pytest.mark.parametrize("before, typed_at, price, worth, why", [
    (5.0, 20.0, 15.0, 750.0, "unsettled"),       # jumped x4, typed, then faded
    (5.0, 20.0, 24.0, 1200.0, "unsettled"),
    (5.0, 20.0, 16.0, 800.0, "unsettled"),
    (100.0, 30.0, 36.0, 1200.0, "unsettled"),    # crashed, typed, then bounced
    (100.0, 30.0, 90.0, 1000.0, "held"),         # a second jump holds the TYPED value
    (5.0, 20.0, 2.0, 1000.0, "held"),            # a 10:1 split the next morning
])
def test_an_amount_typed_after_a_big_move_is_measured_from_the_price_it_was_typed_at(
        before, typed_at, price, worth, why):
    """The newest final close is Wednesday's, from BEFORE the move the user typed the amount at.
    Measured against it, $1,000 typed at 20 read $250 the next day (review, 2026-12-18)."""
    h = history(closes(*[before] * 6, typed_at))
    held = basis(shares=1000.0 / typed_at, price=typed_at, at=THURSDAY)
    got = live.settle(1000.0, price, held, NOW, history=h)
    assert got.value == pytest.approx(worth) and got.why == why and got.store is None


@pytest.mark.parametrize("at", [
    datetime(2026, 12, 16, 22, tzinfo=timezone.utc),      # the evening before
    datetime(2026, 12, 17, 10, tzinfo=timezone.utc),      # before the open, still the old price
])
def test_a_split_after_the_last_check_is_found_even_when_the_final_close_is_older(at):
    h = history(closes(*[100.0] * 6, 10.0), [("2026-12-17", 10.0)])
    held = basis(price=100.0, at=at)
    got = live.settle(1000.0, 10.4, held, NOW, history=h)
    assert got.why == "checked" and got.value == pytest.approx(1040.0)


@pytest.mark.parametrize("seen, close, price, worth", [
    (100.0, 30.0, 31.0, 310.0),       # checked in the morning, crashed that afternoon
    (20.0, 5.0, 24.0, 1200.0),        # typed after the close, on an after-hours jump
])
def test_on_the_day_of_the_last_check_the_nearer_price_decides(seen, close, price, worth):
    h = history(closes(close, close, close, close, close, close, price))
    held = basis(shares=1000.0 / seen, price=seen, at=datetime(2026, 12, 16, 15, tzinfo=timezone.utc))
    assert live.settle(1000.0, price, held, NOW, history=h).value == pytest.approx(worth)


def test_a_spin_off_does_not_change_the_share_count():
    h = history(closes(100, 100, 100, 78, 78, 78, 78), [("2026-12-14", 1.280866)])
    assert h.events and not h.events[0].is_split
    got = live.settle(1000.0, 78.0, basis(days=7), NOW, history=h)
    assert got.store.shares == 10.0 and got.value == pytest.approx(780.0)


@pytest.mark.parametrize("factor", [1.252967, 1.323820, 1.717958, 1.128001, 1.2478, 1.0])
def test_a_spin_off_near_a_small_split_is_still_a_spin_off(factor):
    """GE Vernova, WarnerMedia, GXO, Veralto: the holder's share count did not change."""
    assert live._share_multiplier(SimpleNamespace(ratio=None, observed=factor)) == 1.0


def test_a_small_split_is_read_through_cent_rounding():
    """FMP rounds the adjusted close to a cent, so a 5:4 split of a $20 stock reads 1.2500 +- 3e-4."""
    raw = closes(20.01, 20.03, 19.98, 16.02, 16.01, 15.99, 16.0)
    full = [{"date": d, "close": round(c / 1.25, 2) if d < "2026-12-14" else c} for d, c in raw.items()]
    h = ShareBasisHistory(derive_adjustment_events(
        full, [{"date": d, "adjClose": c} for d, c in raw.items()]), raw)
    got = live.settle(1000.0, 16.0, basis(shares=50.0, price=20.0, days=7), NOW, history=h)
    assert got.why == "checked" and got.store.shares == pytest.approx(62.5)


def test_a_reverse_split_past_the_classifiers_range_is_still_a_split():
    h = history(closes(1, 1, 1, 150, 150, 150, 150), [("2026-12-14", 1 / 150)])
    assert h.events and not h.events[0].is_split
    got = live.settle(1000.0, 150.0, basis(shares=1000.0, price=1.0, days=7), NOW, history=h)
    assert got.value == pytest.approx(1000.0, rel=1e-3)


def test_an_unreadable_history_follows_a_move_and_holds_a_jump():
    move = live.settle(1000.0, 80.0, basis(), NOW, history=None)
    assert move.value == pytest.approx(800.0) and move.store is None and move.why == "unchecked"
    jump = live.settle(1000.0, 10.0, basis(), NOW, history=None)
    assert jump == live.Settled(1000.0, why="held_unread")
    # A history with no final close is the same as none.
    assert live.settle(1000.0, 10.0, basis(), NOW,
                       history=ShareBasisHistory([], {"2026-12-18": 10.0})).why == "held_unread"


def test_a_long_gap_always_asks_and_coins_never_do():
    assert live.needs_history(basis(days=11), 100.0, NOW)
    assert not live.needs_history(basis(days=9), 100.0, NOW)
    got = live.settle(1000.0, 10.0, basis(days=30), NOW, can_split=False)
    assert got.value == pytest.approx(100.0) and got.store is not None


def test_a_bad_event_date_is_skipped():
    h = history(closes(100, 100, 100, 10, 10, 10, 10), [("2026-12-14", 10.0)])
    bad = ShareBasisHistory(
        [type(h.events[0])(date="not-a-date", observed=10.0, numerator=10, denominator=1),
         *h.events], h.closes)
    assert live.split_factor(bad, basis(days=7)) == pytest.approx(10.0)


@pytest.mark.parametrize("field, value", [
    ("entered_amount", None), ("entered_amount", 0), ("implied_shares", "x"),
    ("implied_shares", float("nan")), ("last_price", -1), ("last_price", float("inf")),
    ("last_price", True), ("last_price_at", None), ("last_price_at", "soon"),
])
def test_an_unusable_stored_row_is_rebuilt(field, value):
    row = {"ticker": "INTC", "entered_amount": 1000, "implied_shares": 10.0, "last_price": 100.0,
           "last_price_at": "2026-12-17T16:00:00+00:00"}
    assert live.parse_basis(row) is not None
    assert live.parse_basis({**row, field: value}) is None
    assert live.parse_basis("row") is None


def test_a_stored_time_without_a_zone_reads_as_utc():
    got = live.parse_basis({"entered_amount": "1000.00", "implied_shares": 10, "last_price": 100,
                            "last_price_at": "2026-12-17T16:00:00"})
    assert got.last_price_at == datetime(2026, 12, 17, 16, tzinfo=timezone.utc)


# ── The table and the split lookups ─────────────────────────────────────────────────────


class FakeTable:
    def __init__(self, sb, name):
        self.sb, self.name, self.op, self.payload, self.filters = sb, name, "select", None, {}

    def select(self, *_a, **_k): return self
    def limit(self, *_a): return self
    def order(self, *_a, **_k): return self
    def range(self, *_a): return self

    def eq(self, col, value):
        self.filters[col] = value
        return self

    def in_(self, col, values):
        self.filters[col] = list(values)
        return self

    def upsert(self, rows, **_k):
        self.op, self.payload = "upsert", rows
        return self

    def update(self, values):
        self.op, self.payload = "update", values
        return self

    def delete(self):
        self.op = "delete"
        return self

    def execute(self):
        self.sb.calls.append((self.name, self.op, self.payload, self.filters))
        error = self.sb.errors.get((self.name, self.op))
        if error is not None:
            raise error
        rows = self.sb.data.setdefault(self.name, [])
        if self.name == live.TABLE:
            if self.op == "upsert":
                keys = {r["ticker"] for r in self.payload}
                rows[:] = [r for r in rows if r["ticker"] not in keys] + [dict(r) for r in self.payload]
            elif self.op == "delete":
                rows[:] = [r for r in rows if r["ticker"] not in self.filters["ticker"]]
        elif self.op == "update":
            hit = [r for r in rows if all(r.get(k) == v for k, v in self.filters.items())]
            for r in hit:
                r.update(self.payload)
            return SimpleNamespace(data=hit)
        return SimpleNamespace(data=[dict(r) for r in rows])


class FakeSB:
    def __init__(self, **data):
        self.data, self.errors, self.calls = data, {}, []

    def table(self, name):
        return FakeTable(self, name)

    def ops(self, op):
        return [c for c in self.calls if c[0] == live.TABLE and c[1] == op]


def stored(ticker="INTC", entered=1000.0, shares=10.0, price=100.0, at=None):
    return {"portfolio_id": "p1", "ticker": ticker, "entered_amount": entered,
            "implied_shares": shares, "last_price": price,
            "last_price_at": (at or datetime.now(timezone.utc)).isoformat()}


class Missing(Exception):
    code = "PGRST205"


@pytest.mark.asyncio
async def test_a_missing_table_is_asked_again_only_later(caplog, monkeypatch):
    sb = FakeSB()
    sb.errors[(live.TABLE, "select")] = Missing("Could not find the table")
    with caplog.at_level(logging.WARNING):
        assert await live.read_bases(sb, "p1") is None
        assert await live.read_bases(sb, "p1") is None
        await live.restart(sb, "p1", {"INTC": 5.0}, [])
    assert len(sb.calls) == 1
    assert [r.message for r in caplog.records if "migration 221 not applied" in r.message]
    monkeypatch.setattr(live, "_table_missing_at", live.time.monotonic() - 301)
    await live.read_bases(sb, "p1")
    assert len(sb.calls) == 2


@pytest.mark.asyncio
async def test_a_failed_read_is_logged_and_asked_again_at_once(caplog):
    sb = FakeSB()
    sb.errors[(live.TABLE, "select")] = RuntimeError("boom")
    with caplog.at_level(logging.WARNING):
        assert await live.read_bases(sb, "p1") is None
        assert await live.read_bases(sb, "p1") is None
    assert len(sb.calls) == 2
    assert "portfolio=p1" in caplog.text and "RuntimeError: boom" in caplog.text


class Blip(Exception):
    code = 520


@pytest.mark.asyncio
async def test_a_brief_database_failure_never_puts_the_typed_amount_back(monkeypatch):
    """A holding worth $1,800 must not read $1,000 because one read failed: asked again, and when
    the database stays away the whole answer fails, so the app keeps the one it has."""
    sb = FakeSB(portfolio_items=items(INTC=1000), watchlist_items=[],
                portfolio_amount_basis=[stored("INTC", price=180.0)])
    failures = [Blip("520")]
    real = FakeTable.execute

    def flaky(table):
        if table.name == live.TABLE and failures:
            raise failures.pop()
        return real(table)

    monkeypatch.setattr(FakeTable, "execute", flaky)
    svc, _ = service(monkeypatch, sb, {"INTC": 180.0})
    read = await svc._read_portfolio("u", "p1", enrich=False)
    assert read.holdings[0].market_value == pytest.approx(1800.0) and failures == []

    failures += [Blip("520")] * 9
    with pytest.raises(Blip):
        await svc._read_portfolio("u", "p1", enrich=False)
    assert len(failures) == 6                       # three tries, then it gives up


@pytest.mark.asyncio
async def test_the_switch_off_touches_nothing(monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_LIVE_AMOUNTS_ENABLED", False)
    sb = FakeSB()
    assert await live.read_bases(sb, "p1") is None
    await live.restart(sb, "p1", {"INTC": 5.0}, ["AAPL"])
    assert sb.calls == []


class FakeActions:
    def __init__(self, answer=None, delay=0.0, error=None):
        self.answer, self.delay, self.error, self.asked = answer, delay, error, []

    async def get_share_basis_or_none(self, symbol, from_date, to_date):
        self.asked.append((symbol, from_date, to_date))
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.answer


def use_actions(monkeypatch, fake):
    monkeypatch.setattr(live, "corporate_actions_source", lambda: fake)
    return fake


@pytest.mark.asyncio
async def test_a_quiet_day_reads_no_split_history(monkeypatch):
    fake = use_actions(monkeypatch, FakeActions())
    sb = FakeSB()
    got = await live.live_amounts(
        sb, "p1", {"INTC": 1000.0, "ETHUSD": 1000.0}, {"INTC": 104.0, "ETHUSD": 50.0},
        {"INTC": basis(), "ETHUSD": basis()}, now=NOW)
    assert got == {"INTC": pytest.approx(1040.0), "ETHUSD": pytest.approx(500.0)}
    assert fake.asked == [] and sb.calls == []      # a coin's halving is a real move, not a split


@pytest.mark.asyncio
async def test_a_jump_reads_one_history_shared_and_remembered(monkeypatch):
    split = history(closes(100, 100, 100, 10, 10, 10, 10), [("2026-12-14", 10.0)])
    fake = use_actions(monkeypatch, FakeActions(split, delay=0.01))
    sb = FakeSB()
    ask = lambda: live.live_amounts(  # noqa: E731
        sb, "p1", {"INTC": 1000.0}, {"INTC": 10.0}, {"INTC": basis(days=7)}, now=NOW)
    both = await asyncio.gather(ask(), ask())
    again = await ask()
    assert [*both, again] == [{"INTC": pytest.approx(1000.0)}] * 3
    assert fake.asked == [("INTC", "2026-12-01", "2026-12-18")]
    row = sb.data[live.TABLE][0]
    assert row["implied_shares"] == pytest.approx(100.0) and row["last_price"] == 10.0
    assert row["entered_amount"] == 1000.0 and live._history_inflight == {}


@pytest.mark.parametrize("seen, start", [
    (datetime(2026, 12, 18, 16, tzinfo=timezone.utc), "2026-12-01"),
    (datetime(2026, 12, 3, 16, tzinfo=timezone.utc), "2026-11-01"),     # a bar before the split
    (datetime(2027, 1, 1, 2, tzinfo=timezone.utc), "2026-12-01"),       # still Dec 31 in New York
])
def test_the_history_window_is_shared_by_month(seen, start):
    assert live._history_key("INTC", seen, seen)[1] == start


@pytest.mark.asyncio
async def test_a_slow_or_failing_history_never_holds_the_score(monkeypatch, caplog):
    monkeypatch.setattr(live, "_SPLIT_BUDGET_SECONDS", 0.01)
    crash = history(closes(100, 100, 100, 10, 10, 10, 10))
    fake = use_actions(monkeypatch, FakeActions(crash, delay=0.05))
    args = ({"INTC": 1000.0}, {"INTC": 10.0}, {"INTC": basis(days=7)})
    assert await live.live_amounts(FakeSB(), "p1", *args, now=NOW) == {"INTC": pytest.approx(1000.0)}
    await asyncio.sleep(0.08)                       # the read carried on and is remembered
    assert await live.live_amounts(FakeSB(), "p1", *args, now=NOW) == {"INTC": pytest.approx(100.0)}
    assert len(fake.asked) == 1
    live._history_memo.clear()
    use_actions(monkeypatch, FakeActions(error=RuntimeError("feed down")))
    with caplog.at_level(logging.WARNING):
        got = await live.live_amounts(FakeSB(), "p1", *args, now=NOW)
    assert got == {"INTC": pytest.approx(1000.0)} and "feed down" in caplog.text


@pytest.mark.asyncio
async def test_a_symbol_that_keeps_failing_is_asked_less_and_less(monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(live.time, "monotonic", lambda: clock["t"])
    fake = use_actions(monkeypatch, FakeActions(None))
    gate, asked = asyncio.Semaphore(1), []
    for minute in range(0, 24 * 60, 5):             # the card asks every 5 minutes, all day
        clock["t"] = minute * 60.0
        key = ("INTC", "2026-12-01", "a")
        if not live._memo_get(key)[0]:
            await live._read_history(key, gate)
            asked.append(minute)
    assert asked == [0, 10, 30, 70, 150, 310, 630, 950, 1270]
    fake.answer = history(closes(*[100.0] * 7))     # one good read starts the count again
    await live._read_history(("INTC", "2026-12-01", "b"), gate)
    assert live._history_failures == {}


@pytest.mark.asyncio
async def test_the_number_of_lookups_per_read_is_capped(monkeypatch, caplog):
    fake = use_actions(monkeypatch, FakeActions(history(closes(*[100.0] * 7))))
    names = [f"AA{i:02d}" for i in range(30)]
    with caplog.at_level(logging.WARNING):
        await live.live_amounts(FakeSB(), "p1", {n: 1000.0 for n in names},
                                {n: 80.0 for n in names}, {n: basis() for n in names}, now=NOW)
    assert len(fake.asked) == live._MAX_SPLIT_LOOKUPS
    assert "18 split lookups past the cap" in caplog.text


@pytest.mark.asyncio
async def test_the_history_memo_is_bounded(monkeypatch):
    use_actions(monkeypatch, FakeActions(None))
    monkeypatch.setattr(live, "_HISTORY_MEMO_MAX", 8)
    gate = asyncio.Semaphore(1)
    for i in range(40):
        await live._read_history((f"T{i}", "a", "b"), gate)
    assert len(live._history_memo) <= 8 and ("T39", "a", "b") in live._history_memo


@pytest.mark.asyncio
async def test_a_failed_write_or_a_bug_never_costs_the_answer(monkeypatch, caplog):
    sb = FakeSB()
    sb.errors[(live.TABLE, "upsert")] = RuntimeError("write refused")
    with caplog.at_level(logging.WARNING):
        got = await live.live_amounts(sb, "p1", {"INTC": 1000.0}, {"INTC": 50.0}, {}, now=NOW)
        assert got == {"INTC": 1000.0} and "write refused" in caplog.text
        monkeypatch.setattr(live, "settle", lambda *a, **k: 1 / 0)
        got = await live.live_amounts(sb, "p1", {"INTC": 1000.0}, {"INTC": 50.0}, {}, now=NOW)
    assert got == {"INTC": 1000.0} and "ZeroDivisionError" in caplog.text


# ── The split read itself ───────────────────────────────────────────────────────────────


class FakePrices:
    def __init__(self, full, raw):
        self.full, self.raw = full, raw

    async def get_historical_prices(self, *_a):
        if isinstance(self.full, Exception):
            raise self.full
        return self.full

    async def get_historical_prices_non_split_adjusted(self, *_a):
        return self.raw


@pytest.mark.asyncio
async def test_the_share_basis_read_returns_events_and_raw_closes(monkeypatch):
    from app.services import corporate_actions_service as cas
    raw = [{"symbol": "NVDA", "date": d, "adjClose": c} for d, c in closes(100, 100, 10).items()]
    full = [{"symbol": "NVDA", "date": d, "close": 10.0} for d in WEEK[:3]]
    monkeypatch.setattr(cas, "get_fmp_client", lambda: FakePrices(full, raw))
    got = await CorporateActionsService().get_share_basis_or_none("nvda", "2026-12-01", "2026-12-18")
    assert [(e.date, e.ratio) for e in got.events] == [("2026-12-11", 10.0)]
    assert got.closes == {"2026-12-09": 100.0, "2026-12-10": 100.0, "2026-12-11": 10.0}
    for full_leg, raw_leg in ((RuntimeError("429"), raw), (full, []), (full[:1], raw)):
        monkeypatch.setattr(cas, "get_fmp_client", lambda f=full_leg, r=raw_leg: FakePrices(f, r))
        assert await CorporateActionsService().get_share_basis_or_none("NVDA", "a", "b") is None
    monkeypatch.setattr(cas, "get_fmp_client", lambda: 1 / 0)    # never reached for a coin
    assert await CorporateActionsService().get_share_basis_or_none("BTCUSD", "a", "b") \
        == ShareBasisHistory([], {})


# ── The score's read ────────────────────────────────────────────────────────────────────


def service(monkeypatch, sb, prices, failed=()):
    asked = []

    class Source:
        async def get_quotes_checked(self, symbols):
            asked.append(list(symbols))
            return ({s.upper(): {"symbol": s.upper(), "price": prices[s.upper()]}
                     for s in symbols if s.upper() in prices}, frozenset(failed))

    monkeypatch.setattr(pis, "get_supabase", lambda: sb)
    monkeypatch.setattr(pis, "price_source", lambda _svc: Source())
    return pis.PortfolioInsightsService(), asked


def items(**amounts):
    return [{"ticker": t, "shares": None, "market_value": v} for t, v in amounts.items()]


@pytest.mark.asyncio
async def test_the_weights_move_with_the_price(monkeypatch):
    sb = FakeSB(portfolio_items=items(INTC=1000, ORCL=1000), watchlist_items=[],
                portfolio_amount_basis=[stored("INTC"), stored("ORCL")])
    svc, asked = service(monkeypatch, sb, {"INTC": 114.0, "ORCL": 100.0})
    read = await svc._read_portfolio("u", "p1", enrich=False)
    assert asked == [["INTC", "ORCL"]]
    assert {h.ticker: h.market_value for h in read.holdings} == {
        "INTC": pytest.approx(1140.0), "ORCL": pytest.approx(1000.0)}
    assert read.live_amounts == {"INTC": (1000.0, pytest.approx(1140.0)),
                                 "ORCL": (1000.0, pytest.approx(1000.0))}
    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", False)
    answer = await svc.compute_insights_for_portfolio("u", "p1")
    rows = {r.ticker: r for r in answer.holdings}
    assert rows["INTC"].weight == 53.3 and rows["INTC"].value_now == 1140.0
    assert rows["INTC"].entered_amount == 1000.0
    assert answer.total_value == pytest.approx(2140.0)


@pytest.mark.asyncio
async def test_share_rows_are_unchanged_and_carry_no_amount(monkeypatch):
    sb = FakeSB(portfolio_items=[{"ticker": "AAPL", "shares": 2, "market_value": None},
                                 *items(FXAIX=500)], watchlist_items=[])
    svc, asked = service(monkeypatch, sb, {"AAPL": 200.0})
    read = await svc._read_portfolio("u", "p1", enrich=False)
    assert {h.ticker: h.market_value for h in read.holdings} == {"AAPL": 400.0, "FXAIX": 500.0}
    assert read.live_amounts == {"FXAIX": (500.0, 500.0)}     # no price: as typed, still counted
    assert set(read.statuses.values()) == {pis.STATUS_SCORED}
    assert sb.ops("upsert") == []


@pytest.mark.asyncio
async def test_a_row_with_shares_and_an_old_amount_stays_a_share_row(monkeypatch):
    both = {"ticker": "AAPL", "shares": 2, "market_value": 300}
    sb = FakeSB(portfolio_items=[both, *items(INTC=1000)], watchlist_items=[],
                portfolio_amount_basis=[stored("INTC")])
    svc, _ = service(monkeypatch, sb, {"INTC": 100.0})
    read = await svc._read_portfolio("u", "p1", enrich=False)
    assert {h.ticker: h.market_value for h in read.holdings} == {"AAPL": 300.0, "INTC": 1000.0}
    assert set(read.live_amounts) == {"INTC"}


@pytest.mark.asyncio
async def test_a_quote_outage_never_refuses_an_amount_only_portfolio(monkeypatch):
    sb = FakeSB(portfolio_items=items(INTC=1000, ORCL=1000), watchlist_items=[],
                portfolio_amount_basis=[stored("INTC", price=120.0)])
    svc, _ = service(monkeypatch, sb, {}, failed=("INTC", "ORCL"))
    read = await svc._read_portfolio("u", "p1", enrich=False)
    assert read.outage_unpriced() == []
    assert {h.ticker: h.market_value for h in read.holdings} == {"INTC": 1200.0, "ORCL": 1000.0}


@pytest.mark.asyncio
async def test_a_hanging_quote_feed_never_holds_a_portfolio_of_amounts(monkeypatch, caplog):
    """It never asked the feed before amounts followed the price, so it must not hang on it now.
    The read carries on (it fills the shared quote caches); a shares row still waits for its price."""
    monkeypatch.setattr(pis, "_AMOUNT_PRICE_SECONDS", 0.02)
    finished = []

    class Slow:
        async def get_quotes_checked(self, symbols):
            await asyncio.sleep(0.1)
            finished.append(list(symbols))
            return {s: {"symbol": s, "price": 130.0} for s in symbols}, frozenset()

    sb = FakeSB(portfolio_items=items(INTC=1000), watchlist_items=[],
                portfolio_amount_basis=[stored("INTC", price=120.0)])
    svc, _ = service(monkeypatch, sb, {})
    monkeypatch.setattr(pis, "price_source", lambda _svc: Slow())
    with caplog.at_level(logging.WARNING):
        read = await svc._read_portfolio("u", "p1", enrich=False)
    assert read.holdings[0].market_value == 1200.0 and finished == []
    assert "last known values" in caplog.text
    await asyncio.sleep(0.12)
    assert finished == [["INTC"]] and pis._price_reads == set()

    sb.data["portfolio_items"].append({"ticker": "AAPL", "shares": 2, "market_value": None})
    read = await svc._read_portfolio("u", "p1", enrich=False)
    assert {h.ticker: h.market_value for h in read.holdings}["AAPL"] == 260.0


@pytest.mark.parametrize("break_it", ["switch", "table"])
@pytest.mark.asyncio
async def test_off_or_not_migrated_is_exactly_as_before(monkeypatch, break_it):
    sb = FakeSB(portfolio_items=items(INTC=1000, ORCL=1000), watchlist_items=[])
    if break_it == "switch":
        monkeypatch.setattr(settings, "PORTFOLIO_LIVE_AMOUNTS_ENABLED", False)
    else:
        sb.errors[(live.TABLE, "select")] = Missing("no table")
    svc, asked = service(monkeypatch, sb, {"INTC": 500.0, "ORCL": 1.0})
    read = await svc._read_portfolio("u", "p1", enrich=False)
    assert asked == []                                         # not one quote more than today
    assert [h.market_value for h in read.holdings] == [1000.0, 1000.0]
    assert read.live_amounts == {} and sb.ops("upsert") == []


# ── The save ────────────────────────────────────────────────────────────────────────────


def holding(ticker, amount=None, shares=None, now=False):
    return ep.HoldingItem(ticker=ticker, shares=shares, market_value=amount, entered_now=now)


def test_only_amounts_the_user_changed_start_again():
    before = {"INTC": 1000.0, "ORCL": 500.0, "AAPL": None, "ETHUSD": 70.0, "CRM": 9.0, "PLUG": 5.0,
              "JOBY": None}
    typed, cleared = ep._retyped_amounts([
        holding("INTC", 1000.0),                 # re-sent as it was (what every older app does)
        holding("ORCL", 500.0, now=True),        # typed again: it is worth $500 today
        holding("AAPL", 300.0),                  # was shares
        holding("eth", 80.0),                    # an older app's spelling of the stored coin
        holding("CRM", shares=3.0),              # dollars → shares
        holding("PLUG"),                         # cleared
        holding("JOBY"),                         # still empty
        holding("GONE", 10.0),                   # not in this portfolio: nothing was written
    ], before)
    assert typed == {"ORCL": 500.0, "AAPL": 300.0, "ETHUSD": 80.0}
    assert cleared == ["CRM", "PLUG"]


@pytest.mark.asyncio
async def test_the_stored_amounts_are_read_as_the_score_reads_them(caplog):
    rows = [{"id": 1, "ticker": "aapl", "position": 0, "shares": 2, "market_value": 300},
            {"id": 2, "ticker": "INTC", "position": 1, "shares": None, "market_value": 10.5}]
    assert await ep._amounts_before(FakeSB(portfolio_items=rows), "p1") == {"AAPL": None, "INTC": 10.5}
    broken = FakeSB()
    broken.errors[("portfolio_items", "select")] = RuntimeError("down")
    with caplog.at_level(logging.WARNING):
        assert await ep._amounts_before(broken, "p1") == {}
    assert "stored amounts not read for portfolio=p1" in caplog.text


def test_an_older_app_never_sends_the_flag():
    assert ep.HoldingItem(ticker="INTC", market_value=5).entered_now is False


@pytest.mark.asyncio
async def test_a_typed_amount_is_priced_right_after_the_save(monkeypatch):
    sb = FakeSB(portfolio_amount_basis=[stored("INTC"), stored("CRM"), stored("ORCL")])

    class Source:
        async def get_quotes_checked(self, symbols):
            return {"INTC": {"symbol": "INTC", "price": 50.0}}, frozenset()

    monkeypatch.setattr(live, "price_source", lambda: Source())
    await live.restart(sb, "p1", {"intc": 1000.0, "NOPRICE": 5.0}, ["CRM"])
    await asyncio.gather(*live._start_tasks)
    rows = {r["ticker"]: r for r in sb.data[live.TABLE]}
    assert set(rows) == {"INTC", "ORCL"}                       # the untouched row is kept
    assert rows["INTC"]["implied_shares"] == 20.0 and rows["INTC"]["last_price"] == 50.0
    assert live._start_tasks == set()


@pytest.mark.asyncio
async def test_a_save_survives_a_failing_table_and_feed(monkeypatch, caplog):
    sb = FakeSB()
    sb.errors[(live.TABLE, "delete")] = RuntimeError("down")
    with caplog.at_level(logging.WARNING):
        await live.restart(sb, "p1", {"INTC": 5.0}, [])
    assert "down" in caplog.text and not live._start_tasks

    class Broken:
        async def get_quotes_checked(self, _symbols):
            raise RuntimeError("feed")

    monkeypatch.setattr(live, "price_source", lambda: Broken())
    with caplog.at_level(logging.WARNING):
        await live.restart(FakeSB(), "p1", {"INTC": 5.0}, [])
        await asyncio.gather(*live._start_tasks)
    assert "start failed portfolio=p1" in caplog.text


@pytest.mark.asyncio
async def test_the_save_route_restarts_only_what_was_typed(monkeypatch):
    sb = FakeSB(portfolio_items=[
        {"id": i, "portfolio_id": "p1", "ticker": t, "position": i, "shares": None, "market_value": v}
        for i, (t, v) in enumerate({"INTC": 1000.0, "ORCL": 500.0}.items())],
        portfolios=[{"id": "p1", "name": "Main", "sort_order": 0, "created_at": NOW.isoformat(),
                     "updated_at": NOW.isoformat(), "is_active": True}])
    calls = []

    async def restart(_sb, portfolio_id, typed, cleared):
        calls.append((portfolio_id, typed, cleared, [r["market_value"] for r in _sb.data["portfolio_items"]]))

    monkeypatch.setattr(live, "restart", restart)
    monkeypatch.setattr(ep, "_get_portfolio_or_404", lambda *a: None)
    await ep.set_portfolio_holdings(
        "p1", ep.SetPortfolioHoldingsRequest(items=[holding("INTC", 1000.0), holding("ORCL", 700.0)]),
        user={"id": "u"}, supabase=sb)
    assert calls == [("p1", {"ORCL": 700.0}, [], [1000.0, 700.0])]   # after the write


# ── The migration ───────────────────────────────────────────────────────────────────────


def test_the_migration_matches_the_code():
    from pathlib import Path
    sql = (Path(__file__).parent.parent / "database/migrations/221_portfolio_amount_basis.sql").read_text()
    body = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    table = body.split("CREATE TABLE IF NOT EXISTS public.portfolio_amount_basis (", 1)[1].split("\n);", 1)[0]
    for column in ("portfolio_id", *live._COLUMNS.split(",")):
        assert f"\n    {column} " in table, column
    assert "PRIMARY KEY (portfolio_id, ticker)" in table
    assert "REFERENCES public.portfolios(id) ON DELETE CASCADE" in table
    assert "REVOKE ALL ON public.portfolio_amount_basis FROM anon, authenticated" in body
    assert "GRANT ALL ON public.portfolio_amount_basis TO service_role" in body
    assert "ENABLE ROW LEVEL SECURITY" in body
