"""The Assets feed answers within its time budget (`TRACKING_FEED_BUDGET_SECONDS`, 2026-12-21).

Production, 2026-12-21: `GET /tracking/assets` took 11.97 s because ONE after-hours chart read
(JOBY) hung, and 1.0-2.5 s on every poll that re-read per-ticker FMP data. Owner: "showing
something out first", the rest loading behind it. Pinned here, each with the degraded path it
must take (and the wrong one it must not):

  * the quotes are ALWAYS awaited in full — prices are never cut, even past the deadline;
  * a per-ticker read still running at the deadline keeps running (`SharedReadPool`), fills
    its cache, and the row goes out without it — an empty line / no chip, never a guess;
  * a value past its refresh time is served at once and refreshed behind the answer, but only
    within the SAME session tag (never yesterday's line, never another session's print);
  * a section still running at the deadline is left running and its slot takes the user's
    last good answer (`_alerts_with_memo`), else its empty default;
  * an answer that left something out says `complete: false` and is NEVER cached;
  * a build cancelled before the deadline cancels its sections, exactly like the gather did;
  * 0 = off: the feed waits for everything, as before (the rollback switch).

No network: every upstream is a stub; module state is reset around each test.
"""
from __future__ import annotations

import asyncio
import logging
import pathlib
import re
from datetime import date, datetime
from typing import Any, Dict, List

import pytest

import app.services.tracking_service as ts
import app.services._shared_reads as sr
from app.config import Settings, settings
from app.schemas.tracking import AlertResponse, InsiderTransactionItemResponse
from app.services.tracking_service import TrackingService


@pytest.fixture(autouse=True)
def _reset():
    def clear():
        ts._feed_cache.clear()
        ts._feed_inflight.clear()
        ts._sparkline_cache.clear()
        ts._insider_cache.clear()
        ts._extended_cache.clear()
        ts.reset_earnings_calendar_cache()
        ts.reset_feed_budget_state()
        sr._DETACHED.clear()
    clear()
    yield
    clear()


# ── fakes ────────────────────────────────────────────────────────────────────

class _Table:
    def __init__(self, rows): self._rows = rows
    def select(self, *a, **k): return self
    def eq(self, *a, **k): return self
    def gte(self, *a, **k): return self
    def order(self, *a, **k): return self
    def in_(self, *a, **k): return self
    def limit(self, *a, **k): return self
    def range(self, *a, **k): return self
    def execute(self):
        return type("R", (), {"data": [dict(r) for r in self._rows]})()


class _Supabase:
    def __init__(self, watchlist): self._w = watchlist
    def table(self, name):
        return _Table(self._w if name == "watchlist_items" else [])


_WATCHLIST = [
    {"id": 1, "ticker": "AAPL", "company_name": "Apple", "asset_type": "stock",
     "sector": "Technology", "added_at": "2026-12-01T00:00:00+00:00"},
    {"id": 2, "ticker": "JOBY", "company_name": "Joby", "asset_type": "stock",
     "sector": "Industrials", "added_at": "2026-12-02T00:00:00+00:00"},
]

_DAY = "2026-12-21"


def _bars(day: str = _DAY, base: float = 10.0) -> List[Dict[str, Any]]:
    return [
        {"date": f"{day} 10:00:00", "close": base},
        {"date": f"{day} 10:05:00", "close": base + 0.5},
        {"date": f"{day} 10:10:00", "close": base + 1.0},
    ]


def _earnings_alert(ticker: str = "AAPL") -> AlertResponse:
    return AlertResponse(type="earnings", title=f"{ticker} reports earnings",
                         description="Earnings", ticker=ticker, day=22, month="DEC")


def _stub_sections(monkeypatch, **overrides):
    """Stub every section except the ones named in ``overrides`` (name → coroutine fn, or
    None to keep the REAL method)."""
    async def _quotes(self, tickers):
        return {t: {"symbol": t, "price": 10.0, "changePercentage": 1.0} for t in tickers}
    async def _spark(self, tickers, asset_types=None): return {}
    async def _earn(self, tickers): return []
    async def _whale(self, tickers): return []
    async def _analyst(self, tickers): return []
    async def _insider(self, tickers, asset_types=None): return []
    async def _backfill(self, user_id, wl): return None
    async def _ext(self, tickers, asset_types=None): return {}
    async def _recent(self, tickers): return []
    stubs = {
        "_get_batch_quotes": _quotes, "_get_all_sparklines": _spark,
        "_get_earnings_alerts": _earn, "_get_whale_trade_alerts": _whale,
        "_get_analyst_rating_alerts": _analyst, "_get_insider_transaction_alerts": _insider,
        "_backfill_classification": _backfill, "_get_extended_prints": _ext,
        "_get_recent_earnings_alerts": _recent,
    }
    for name, fn in overrides.items():
        stubs[name] = fn
    for name, fn in stubs.items():
        if fn is not None:
            monkeypatch.setattr(TrackingService, name, fn)


def _budget(monkeypatch, seconds: float) -> None:
    monkeypatch.setattr(settings, "TRACKING_FEED_BUDGET_SECONDS", seconds)


class _GatedBars:
    """`fetch_sparkline_bars` stand-in: tickers in ``hang`` wait for ``release``."""

    def __init__(self, hang=(), day: str = _DAY):
        self.hang = set(hang)
        self.release = asyncio.Event()
        self.calls: List[str] = []
        self.day = day

    async def __call__(self, fmp, ticker, *, extended_hours=False):
        self.calls.append(ticker)
        if ticker in self.hang:
            await self.release.wait()
        return _bars(self.day, base=20.0 if ticker == "JOBY" else 10.0)


async def _drain_pools() -> None:
    loop = asyncio.get_running_loop()
    tasks = []
    for pool in (ts._SPARKLINE_READS, ts._EXTENDED_READS, ts._INSIDER_READS, ts._WHALE_READS):
        tasks.extend(pool.tasks_on(loop))
    tasks.extend(t for t in sr._DETACHED if not t.done())
    if tasks:
        await asyncio.wait(tasks, timeout=2.0)


def _today_tag() -> str:
    return ts.last_regular_session(datetime.now(ts.ET)).isoformat()


# ── 1. a hung per-ticker read never holds the feed ───────────────────────────

@pytest.mark.asyncio
async def test_a_hung_sparkline_read_does_not_hold_the_feed_and_fills_the_next_one(monkeypatch):
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _stub_sections(monkeypatch, _get_all_sparklines=None)
    _budget(monkeypatch, 0.2)
    bars = _GatedBars(hang={"JOBY"})
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)
    svc = TrackingService()

    loop = asyncio.get_running_loop()
    started = loop.time()
    feed = await asyncio.wait_for(svc.get_tracking_feed("u1"), 2.0)
    elapsed = loop.time() - started

    assert elapsed < 0.2 + ts._SECTION_GRACE_SECONDS + 0.3, elapsed
    rows = {a.ticker: a for a in feed.assets}
    assert set(rows) == {"AAPL", "JOBY"}, "every watchlist row stays in the feed"
    assert rows["AAPL"].sparkline_data, "a read that ended in time is drawn"
    assert rows["JOBY"].sparkline_data == [], "a read still running draws nothing — never a guess"
    assert rows["JOBY"].price == 10.0 and rows["JOBY"].change_percent == 1.0, "prices never wait"
    assert feed.complete is False
    assert ts._feed_cache_get("u1") is None, "a partial answer must never be cached"
    assert ts._SPARKLINE_READS.running_count() == 1, "the hung read keeps running in the pool"

    bars.release.set()
    await _drain_pools()
    assert ts._sparkline_cache_get("JOBY", False) is not None, "the background read filled the cache"

    feed2 = await asyncio.wait_for(svc.get_tracking_feed("u1"), 2.0)
    assert feed2.complete is True
    assert {a.ticker: a for a in feed2.assets}["JOBY"].sparkline_data, "the re-ask draws the line"
    assert ts._feed_cache_get("u1") is feed2, "a complete answer is cached as before"
    assert bars.calls.count("JOBY") == 1, "the re-ask joins nothing new: the cache answered"


@pytest.mark.asyncio
async def test_quotes_are_awaited_in_full_even_past_the_deadline(monkeypatch):
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))

    async def _slow_quotes(self, tickers):
        await asyncio.sleep(0.3)
        return {t: {"symbol": t, "price": 42.0, "changePercentage": 2.5} for t in tickers}

    _stub_sections(monkeypatch, _get_batch_quotes=_slow_quotes)
    _budget(monkeypatch, 0.05)
    feed = await asyncio.wait_for(TrackingService().get_tracking_feed("u-q"), 2.0)
    assert all(a.price == 42.0 and a.price_known for a in feed.assets)
    assert feed.complete is True, "instant sections are not cut just because quotes ran long"
    assert ts._feed_cache_get("u-q") is feed


@pytest.mark.asyncio
async def test_budget_zero_waits_for_everything_as_before(monkeypatch):
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _stub_sections(monkeypatch, _get_all_sparklines=None)
    _budget(monkeypatch, 0)
    bars = _GatedBars(hang={"JOBY"})
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)

    build = asyncio.create_task(TrackingService().get_tracking_feed("u-off"))
    await asyncio.sleep(0.3)
    assert not build.done(), "with the budget off the feed waits for the slow read"
    bars.release.set()
    feed = await asyncio.wait_for(build, 2.0)
    assert feed.complete is True
    assert all(a.sparkline_data for a in feed.assets)
    assert ts._SPARKLINE_READS.running_count() == 0, "the unbudgeted path uses no pool"


# ── 2. stale-while-refresh, same session tag only ────────────────────────────

def _seed_line(ticker: str, age: float, tag) -> str:
    key = ts._sparkline_cache_key(ticker, False)
    stamp = ts._time.monotonic() - age
    ts._sparkline_cache[key] = (stamp, ([1.0, 2.0, 3.0], 0.0, 0.5))
    if tag is not None:
        ts._sparkline_tags[key] = (stamp, tag)
    return key


async def _sparklines_within(svc, tickers, seconds=0.15):
    budget = ts._FeedBudget(deadline=asyncio.get_running_loop().time() + seconds)
    token = ts._feed_budget.set(budget)
    try:
        got = await svc._get_all_sparklines(tickers, {t: "stock" for t in tickers})
    finally:
        ts._feed_budget.reset(token)
    return got, budget


@pytest.mark.asyncio
async def test_a_line_past_its_ttl_waits_for_its_refresh_and_serves_the_fresh_one(monkeypatch):
    """Review 2026-12-21: serving the old value at once, with most of the budget left, put
    the previous read's line (and, at night, the previous overnight price) on every poll."""
    bars = _GatedBars()
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)
    _seed_line("AAPL", age=ts.SPARKLINE_CACHE_TTL + 60, tag=_today_tag())
    got, budget = await _sparklines_within(TrackingService(), ["AAPL"], seconds=5.0)
    assert got["AAPL"][0] == [10.0, 10.5, 11.0], "the refresh that landed in time wins"
    assert budget.complete
    key = ts._sparkline_cache_key("AAPL", False)
    assert ts._sparkline_tags[key] == (ts._sparkline_cache[key][0], _DAY), (
        "the line is stamped with the day its own bars draw"
    )


@pytest.mark.asyncio
async def test_a_same_day_line_is_kept_only_while_its_refresh_is_still_running(monkeypatch):
    bars = _GatedBars(hang={"AAPL"})
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)
    _seed_line("AAPL", age=ts.SPARKLINE_CACHE_TTL + 60, tag=_today_tag())
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    got, budget = await _sparklines_within(TrackingService(), ["AAPL"], seconds=0.2)
    assert loop.time() - t0 >= 0.15, "the refresh is waited for until the deadline"
    assert got["AAPL"][0] == [1.0, 2.0, 3.0]
    assert "sparklines" in budget.behind and not budget.complete, (
        "a value whose refresh had not landed makes the app re-ask"
    )
    assert "sparklines:AAPL" in budget.keys, "the slow symbol reaches the log line"
    assert ts._SPARKLINE_READS.running_count() == 1, "the refresh runs behind the answer"
    bars.release.set()
    await _drain_pools()
    key = ts._sparkline_cache_key("AAPL", False)
    assert ts._sparkline_cache[key][1][0] == [10.0, 10.5, 11.0], "the refresh replaced it"


@pytest.mark.parametrize("tag", ["2000-01-03", None])
@pytest.mark.asyncio
async def test_a_line_from_another_session_day_or_untagged_is_never_served_stale(monkeypatch, tag):
    """Yesterday's line beside today's day % draws a move that is not today's; a line written
    by the unbudgeted path carries no tag, so it cannot prove its day."""
    bars = _GatedBars(hang={"AAPL"})
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)
    _seed_line("AAPL", age=ts.SPARKLINE_CACHE_TTL + 30, tag=tag)
    got, budget = await _sparklines_within(TrackingService(), ["AAPL"], seconds=0.1)
    assert got["AAPL"][0] == [], "no line rather than another day's"
    assert "sparklines" in budget.cut
    bars.release.set()
    await _drain_pools()


@pytest.mark.asyncio
async def test_a_line_older_than_the_stale_bound_is_not_served(monkeypatch):
    bars = _GatedBars(hang={"AAPL"})
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)
    _seed_line("AAPL", age=ts._SPARKLINE_STALE_MAX_SECONDS + 1, tag=_today_tag())
    got, budget = await _sparklines_within(TrackingService(), ["AAPL"], seconds=0.1)
    assert got["AAPL"][0] == [] and "sparklines" in budget.cut
    bars.release.set()
    await _drain_pools()


@pytest.mark.asyncio
async def test_a_failed_refresh_keeps_the_same_day_line_and_never_retags_it(monkeypatch):
    async def _boom(fmp, ticker, *, extended_hours=False):
        raise RuntimeError("upstream 502")
    monkeypatch.setattr(ts, "fetch_sparkline_bars", _boom)
    key = _seed_line("AAPL", age=ts.SPARKLINE_CACHE_TTL + 10, tag=_today_tag())
    before = ts._sparkline_cache[key]
    got, budget = await _sparklines_within(TrackingService(), ["AAPL"], seconds=5.0)
    assert got["AAPL"][0] == [1.0, 2.0, 3.0]
    assert "sparklines" in budget.behind, "kept past a failed refresh: the app re-asks"
    assert ts._sparkline_cache[key] is before, "a failed read never overwrites a good line"

    # A failed read never stamps an OLDER line with a newer day (review 2026-12-21 (a)).
    ts._sparkline_cache.clear()
    ts._sparkline_tags.clear()
    key = _seed_line("AAPL", age=ts.SPARKLINE_CACHE_TTL + 10, tag="2000-01-03")
    stamp = ts._sparkline_cache[key][0]
    got, budget = await _sparklines_within(TrackingService(), ["AAPL"], seconds=5.0)
    assert got["AAPL"][0] == [], "another day's line is not kept"
    assert ts._sparkline_tags[key] == (stamp, "2000-01-03")
    assert budget.complete, "a FAILED read is today's degraded answer, not a cut"


@pytest.mark.asyncio
async def test_a_prior_day_line_read_after_the_bell_is_never_kept_as_today(monkeypatch):
    """Review 2026-12-21: at Monday 09:31 FMP has no Monday bar yet, so the read returns
    Friday's line. Stamped with the READ's session (Monday) it was later kept beside
    Monday's day %; stamped with its OWN last bar day it never qualifies."""
    monkeypatch.setattr(ts, "last_regular_session", lambda now: date(2026, 12, 21))
    bars = _GatedBars(day="2026-12-18")
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)
    got, _ = await _sparklines_within(TrackingService(), ["AAPL"], seconds=5.0)
    assert got["AAPL"][0], "a fresh read is served whatever day it draws"
    key = ts._sparkline_cache_key("AAPL", False)
    stamp, value = ts._sparkline_cache[key]
    assert ts._sparkline_tags[key] == (stamp, "2026-12-18")

    # Past its TTL, the refresh fails: Friday's line must not be kept for Monday.
    aged = stamp - (ts.SPARKLINE_CACHE_TTL + 60)
    ts._sparkline_cache[key] = (aged, value)
    ts._sparkline_tags[key] = (aged, "2026-12-18")

    async def _boom(fmp, ticker, *, extended_hours=False):
        raise RuntimeError("upstream 502")
    monkeypatch.setattr(ts, "fetch_sparkline_bars", _boom)
    got, budget = await _sparklines_within(TrackingService(), ["AAPL"], seconds=5.0)
    assert got["AAPL"][0] == [] and "sparklines" not in budget.behind


@pytest.mark.parametrize("held_day, kept", [("today", True), ("yesterday", False)])
@pytest.mark.asyncio
async def test_a_round_the_clock_line_is_kept_only_for_todays_new_york_date(monkeypatch, held_day, kept):
    """A coin's line changes day at midnight New York time, not at the 09:30 bell."""
    monkeypatch.setattr(ts, "uses_coingecko_price", lambda t: False)
    # The equity session day is far away, so only the New York date can decide.
    monkeypatch.setattr(ts, "last_regular_session", lambda now: date(2000, 1, 3))
    bars = _GatedBars(hang={"BTCUSD"})
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)
    today = datetime.now(ts.ET).date()
    day = today if held_day == "today" else date.fromordinal(today.toordinal() - 1)
    key = ts._sparkline_cache_key("BTCUSD", True)
    stamp = ts._time.monotonic() - (ts.SPARKLINE_CACHE_TTL + 30)
    ts._sparkline_cache[key] = (stamp, ([1.0, 2.0], 0.0, 1.0))
    ts._sparkline_tags[key] = (stamp, day.isoformat())
    budget = ts._FeedBudget(deadline=asyncio.get_running_loop().time() + 0.1)
    token = ts._feed_budget.set(budget)
    try:
        got = await TrackingService()._get_all_sparklines(["BTCUSD"], {"BTCUSD": "crypto"})
    finally:
        ts._feed_budget.reset(token)
    assert (got["BTCUSD"][0] == [1.0, 2.0]) is kept
    assert ("sparklines" in budget.behind) is kept
    assert ("sparklines" in budget.cut) is (not kept)
    bars.release.set()
    await _drain_pools()


@pytest.mark.asyncio
async def test_two_builds_share_one_read_per_ticker(monkeypatch):
    bars = _GatedBars(hang={"AAPL"})
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)
    svc = TrackingService()
    a = asyncio.create_task(_sparklines_within(svc, ["AAPL"], seconds=5.0))
    b = asyncio.create_task(_sparklines_within(svc, ["AAPL"], seconds=5.0))
    await asyncio.sleep(0.05)
    bars.release.set()
    (ga, _), (gb, _) = await asyncio.gather(a, b)
    assert bars.calls == ["AAPL"], "one upstream read for both answers"
    assert ga["AAPL"][0] and ga["AAPL"] == gb["AAPL"]


@pytest.mark.asyncio
async def test_past_the_running_cap_a_new_read_is_not_started(monkeypatch, caplog):
    bars = _GatedBars(hang={"AAPL", "MSFT"})
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)
    monkeypatch.setattr(ts._SPARKLINE_READS, "max_running", 1)
    with caplog.at_level(logging.WARNING, logger="app.services._shared_reads"):
        got, budget = await _sparklines_within(TrackingService(), ["AAPL", "MSFT"], seconds=0.1)
    assert bars.calls == ["AAPL"] or bars.calls == ["MSFT"], bars.calls
    assert got["AAPL"][0] == [] and got["MSFT"][0] == []
    assert "sparklines" in budget.cut
    assert any("not started" in r.getMessage() for r in caplog.records)
    bars.release.set()
    await _drain_pools()


def test_the_sparkline_cache_is_bounded_and_drops_tags_with_its_entries(monkeypatch):
    monkeypatch.setattr(ts, "_SPARKLINE_CACHE_SWEEP_AT", 10)
    for i in range(25):
        ts._sparkline_cache_set(f"T{i}", [1.0, 2.0])
        key = ts._sparkline_cache_key(f"T{i}", False)
        ts._sparkline_tag_set(key, ts._sparkline_cache[key][0], "d")
    assert len(ts._sparkline_cache) <= 10
    assert len(ts._sparkline_tags) <= 10
    assert ts._sparkline_cache_key("T24", False) in ts._sparkline_cache, "newest write kept"
    assert ts._sparkline_cache_key("T0", False) not in ts._sparkline_cache, "oldest evicted"


# ── 3. extended-hours prints: a price chip, bounded and never past a failed read ──

_AFTER_HOURS = datetime(2026, 12, 18, 17, 0, tzinfo=ts.ET)      # Friday after-hours
_CLOSED = datetime(2026, 12, 19, 12, 0, tzinfo=ts.ET)           # Saturday
_NIGHT = datetime(2026, 12, 21, 22, 30, tzinfo=ts.ET)           # Monday, night session


class _GatedExtended:
    def __init__(self, hang: bool = True, fail: bool = False):
        self.release = asyncio.Event()
        self.calls: List[str] = []
        self.hang = hang
        self.fail = fail

    async def __call__(self, fmp, ticker, *, now=None):
        self.calls.append(ticker)
        if self.hang:
            await self.release.wait()
        if self.fail:
            raise RuntimeError("upstream 502")
        return []


async def _prints_within(now, seconds=0.1):
    budget = ts._FeedBudget(deadline=asyncio.get_running_loop().time() + seconds)
    got = await ts.get_extended_prints(object(), ["JOBY"], {"JOBY": "stock"}, now=now,
                                       budget=budget)
    return got, budget


def _seed_print(now, age_past_ttl: float) -> Dict[str, Any]:
    tag, ttl = ts.session_cache_tag(now)
    held = {"price": 5.0, "session": "after_hours"}
    ts._extended_cache["JOBY"] = (ts._time.monotonic() - (ttl + age_past_ttl), tag, held)
    return held


@pytest.mark.asyncio
async def test_a_print_past_its_ttl_waits_for_its_refresh_and_shows_the_fresh_answer(monkeypatch):
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", False)
    fetch = _GatedExtended(hang=False)          # answers at once: nothing traded since
    monkeypatch.setattr(ts, "fetch_extended_bars", fetch)
    _seed_print(_AFTER_HOURS, 30)
    got, budget = await _prints_within(_AFTER_HOURS, seconds=5.0)
    assert got == {}, "the fresh read's answer wins over the print it refreshed"
    assert budget.complete and fetch.calls == ["JOBY"]


@pytest.mark.asyncio
async def test_a_night_poll_shows_the_fresh_overnight_read_and_stays_complete(monkeypatch):
    """Review 2026-12-21: OVERNIGHT_TTL, the app's night cadence and the old 'behind' bar
    were all 300 s, so EVERY night build served the previous read and said partial."""
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", True)
    calls: List[str] = []

    async def _all_bars(fmp, ticker, *, now=None):
        calls.append(ticker)
        return []
    monkeypatch.setattr(ts, "fetch_all_session_bars", _all_bars)
    tag, ttl = ts.session_cache_tag(_NIGHT)
    assert ttl == 300
    ts._extended_cache["JOBY"] = (ts._time.monotonic() - 302, tag,
                                  {"price": 5.0, "session": "after_hours", "overnight": 5.1})
    got, budget = await _prints_within(_NIGHT, seconds=5.0)
    assert calls == ["JOBY"] and got == {}, "the 5-minute-old overnight price is not reused"
    assert budget.complete


@pytest.mark.asyncio
async def test_a_print_is_kept_only_while_its_refresh_is_still_running(monkeypatch):
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", False)
    fetch = _GatedExtended()
    monkeypatch.setattr(ts, "fetch_extended_bars", fetch)
    held = _seed_print(_AFTER_HOURS, 30)
    got, budget = await _prints_within(_AFTER_HOURS)
    assert got == {"JOBY": held}
    assert "extended_prints" in budget.behind and not budget.complete
    assert "extended_prints:JOBY" in budget.keys
    fetch.release.set()
    await _drain_pools()


@pytest.mark.parametrize("when", [_AFTER_HOURS, _CLOSED])
@pytest.mark.asyncio
async def test_a_failed_refresh_never_keeps_a_price_chip(monkeypatch, when):
    """Review 2026-12-21: a print kept after its refresh FAILED is a stale price shown as
    current — and a half-day's 13:00-17:00 after-hours reads CLOSED while prints still move.
    Without a budget a failed read cost the row its chip; it still does."""
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", False)
    fetch = _GatedExtended(hang=False, fail=True)
    monkeypatch.setattr(ts, "fetch_extended_bars", fetch)
    _seed_print(when, 30)
    got, budget = await _prints_within(when, seconds=5.0)
    assert got == {} and budget.complete, "no chip, and the next poll simply retries"
    assert "JOBY" not in ts._extended_cache, "the failed read withdrew the print it could not confirm"

    # Re-review 2026-12-21: the NEXT build's read hangs — the withdrawn print must not return.
    _seed_print(when, 30)
    fail = _GatedExtended(hang=False, fail=True)
    monkeypatch.setattr(ts, "fetch_extended_bars", fail)
    await _prints_within(when, seconds=5.0)
    hang = _GatedExtended()
    monkeypatch.setattr(ts, "fetch_extended_bars", hang)
    got, budget = await _prints_within(when)
    assert got == {}, "a price nobody could confirm never comes back while the next read runs"
    assert "extended_prints" in budget.cut
    hang.release.set()
    await _drain_pools()


@pytest.mark.asyncio
async def test_a_failed_read_never_withdraws_a_newer_print(monkeypatch):
    """Only the entry the read was sent to confirm: one written meanwhile (Home's read of the
    same symbol) stays."""
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", False)
    tag, ttl = ts.session_cache_tag(_AFTER_HOURS)
    ts._extended_cache["JOBY"] = (ts._time.monotonic() - (ttl + 30), tag, {"price": 5.0})
    newer = (ts._time.monotonic(), tag, {"price": 6.0, "session": "after_hours"})

    async def _fail_after_a_newer_write(fmp, ticker, *, now=None):
        ts._extended_cache["JOBY"] = newer
        raise RuntimeError("upstream 502")
    monkeypatch.setattr(ts, "fetch_extended_bars", _fail_after_a_newer_write)
    await _prints_within(_AFTER_HOURS, seconds=5.0)
    assert ts._extended_cache["JOBY"] is newer


@pytest.mark.asyncio
async def test_a_failed_read_never_withdraws_a_print_that_is_still_fresh(monkeypatch):
    """The read captures the entry when it STARTS (after the pool's gate). A print another
    reader wrote fresh before that is not the one it was sent to confirm: it stays."""
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", False)
    tag, _ttl = ts.session_cache_tag(_AFTER_HOURS)
    fresh = (ts._time.monotonic(), tag, {"price": 6.0, "session": "after_hours"})
    ts._extended_cache["JOBY"] = fresh
    # The caller looked while the entry was stale; by the time the read starts it is fresh.
    monkeypatch.setattr(ts, "_extended_cache_get", lambda ticker, tag, ttl: (False, None))
    monkeypatch.setattr(ts, "fetch_extended_bars", _GatedExtended(hang=False, fail=True))
    await ts.get_extended_prints(object(), ["JOBY"], {"JOBY": "stock"}, now=_AFTER_HOURS)
    assert ts._extended_cache.get("JOBY") is fresh


@pytest.mark.parametrize("when", [_AFTER_HOURS, _CLOSED])
@pytest.mark.asyncio
async def test_a_print_past_its_stale_bound_is_not_kept_in_any_phase(monkeypatch, when):
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", False)
    fetch = _GatedExtended()
    monkeypatch.setattr(ts, "fetch_extended_bars", fetch)
    _seed_print(when, ts._EXTENDED_STALE_EXTRA_SECONDS + 1)
    got, budget = await _prints_within(when)
    assert got == {} and "extended_prints" in budget.cut
    fetch.release.set()
    await _drain_pools()


@pytest.mark.asyncio
async def test_a_print_from_another_session_is_never_served(monkeypatch):
    """A pre-market print shown in after-hours would state the wrong session's move."""
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", False)
    fetch = _GatedExtended()
    monkeypatch.setattr(ts, "fetch_extended_bars", fetch)
    ts._extended_cache["JOBY"] = (ts._time.monotonic() - 30, "1999-01-01:premarket",
                                  {"price": 5.0, "session": "pre_market"})
    got, budget = await _prints_within(_AFTER_HOURS)
    assert got == {}, "no chip rather than another session's"
    assert "extended_prints" in budget.cut
    fetch.release.set()
    await _drain_pools()


@pytest.mark.asyncio
async def test_home_pulse_path_without_a_budget_is_unchanged(monkeypatch):
    """Home's Market Pulse calls `get_extended_prints` with no budget: a stale entry is a miss
    and the read is awaited in the foreground, as before."""
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", False)
    calls: List[str] = []

    async def _fetch(fmp, ticker, *, now=None):
        calls.append(ticker)
        return []
    monkeypatch.setattr(ts, "fetch_extended_bars", _fetch)
    tag, ttl = ts.session_cache_tag(_AFTER_HOURS)
    ts._extended_cache["JOBY"] = (ts._time.monotonic() - (ttl + 30), tag, {"price": 5.0})
    got = await ts.get_extended_prints(object(), ["JOBY"], {"JOBY": "stock"}, now=_AFTER_HOURS)
    assert calls == ["JOBY"] and got == {}
    assert ts._EXTENDED_READS.running_count() == 0


# ── 4. insider roll-ups and whale rows ───────────────────────────────────────

class _GatedInsiderFMP:
    def __init__(self):
        self.release = asyncio.Event()
        self.calls: List[str] = []

    async def get_insider_trading(self, ticker, limit=30):
        self.calls.append(ticker)
        await self.release.wait()
        return []


def _insider_value(ticker: str):
    item = InsiderTransactionItemResponse(
        ticker=ticker, insider_name="A. Person", insider_title="CEO", amount="$1.2M",
        raw_amount=1_200_000.0, day=10, month="DEC",
    )
    return ("bought", item, 1_200_000.0)


@pytest.mark.asyncio
async def test_insider_roll_up_past_its_ttl_is_served_and_a_cold_one_is_cut(monkeypatch):
    svc = TrackingService()
    fmp = _GatedInsiderFMP()
    svc.fmp = fmp
    ts._insider_cache["AAPL"] = (ts._time.monotonic() - (ts.INSIDER_CACHE_TTL + 60),
                                 _insider_value("AAPL"))
    budget = ts._FeedBudget(deadline=asyncio.get_running_loop().time() + 0.1)
    token = ts._feed_budget.set(budget)
    try:
        alerts = await svc._get_insider_transaction_alerts(
            ["AAPL", "MSFT"], {"AAPL": "stock", "MSFT": "stock"},
        )
    finally:
        ts._feed_budget.reset(token)
    tickers = [i.ticker for a in alerts for i in (a.insider_transaction_items or [])]
    assert tickers == ["AAPL"], "the stale roll-up is kept; the cold one is not guessed"
    assert "insider_transaction_alerts" in budget.cut
    assert "insider_transaction_alerts" in budget.behind
    assert {"insider_transaction_alerts:AAPL", "insider_transaction_alerts:MSFT"} <= set(budget.keys)
    assert sorted(fmp.calls) == ["AAPL", "MSFT"], "both refresh behind the answer"
    fmp.release.set()
    await _drain_pools()
    assert ts._insider_cache_get("MSFT") == (True, None), "a measured 'nothing' is cached"


@pytest.mark.parametrize("outcome", ["measured_nothing", "failed"])
@pytest.mark.asyncio
async def test_an_insider_refresh_that_ends_in_time_decides_the_row(monkeypatch, outcome):
    """A refresh that MEASURED wins (even "nothing"); one that FAILED keeps the roll-up."""
    class _FMP:
        async def get_insider_trading(self, ticker, limit=30):
            if outcome == "failed":
                raise RuntimeError("upstream 429")
            return []
    svc = TrackingService()
    svc.fmp = _FMP()
    ts._insider_cache["AAPL"] = (ts._time.monotonic() - (ts.INSIDER_CACHE_TTL + 60),
                                 _insider_value("AAPL"))
    budget = ts._FeedBudget(deadline=asyncio.get_running_loop().time() + 5.0)
    token = ts._feed_budget.set(budget)
    try:
        alerts = await svc._get_insider_transaction_alerts(["AAPL"], {"AAPL": "stock"})
    finally:
        ts._feed_budget.reset(token)
    tickers = [i.ticker for a in alerts for i in (a.insider_transaction_items or [])]
    if outcome == "measured_nothing":
        assert tickers == [] and budget.complete
        assert ts._insider_cache_get("AAPL") == (True, None)
    else:
        assert tickers == ["AAPL"] and "insider_transaction_alerts" in budget.behind
        # W2 regress-C-3 on the budgeted path: a failure is never cached as "no activity".
        assert ts._insider_cache["AAPL"][1] == _insider_value("AAPL")
        assert ts._insider_cache_get("AAPL")[0] is False


@pytest.mark.asyncio
async def test_whale_rows_cached_fresh_then_served_stale_and_failures_never_kept():
    budget = ts._FeedBudget(deadline=asyncio.get_running_loop().time() + 0.1)
    reads: List[int] = []
    rows = [{"id": 1, "ticker": "AAPL"}]

    async def _ok():
        reads.append(1)
        return rows
    got = await TrackingService._whale_rows_within_budget(["AAPL"], _ok, budget)
    assert got == rows and len(reads) == 1
    got = await TrackingService._whale_rows_within_budget(["AAPL"], _ok, budget)
    assert got == rows and len(reads) == 1, "fresh for a minute: no second query"

    key = "AAPL"
    stamp, held = ts._whale_rows_cache[key]
    ts._whale_rows_cache[key] = (stamp - (ts._WHALE_ROWS_TTL_SECONDS + 5), held)
    gate = asyncio.Event()

    async def _slow():
        await gate.wait()
        return None          # the refresh FAILS
    got = await TrackingService._whale_rows_within_budget(["AAPL"], _slow, budget)
    assert got == rows, "stale rows are kept while the refresh runs"
    assert "whale_trade_alerts" in budget.behind
    gate.set()
    await _drain_pools()
    assert ts._whale_rows_cache[key][1] == rows, "a failed refresh never replaces good rows"

    newer = [{"id": 2, "ticker": "AAPL"}]

    async def _fresh():
        return newer
    stamp, held = ts._whale_rows_cache[key]
    ts._whale_rows_cache[key] = (stamp - (ts._WHALE_ROWS_TTL_SECONDS + 5), held)
    budget_fresh = ts._FeedBudget(deadline=asyncio.get_running_loop().time() + 5.0)
    got = await TrackingService._whale_rows_within_budget(["AAPL"], _fresh, budget_fresh)
    assert got == newer and budget_fresh.complete, "a refresh that lands in time wins"

    async def _fail():
        return None
    ts._whale_rows_cache.clear()
    budget2 = ts._FeedBudget(deadline=asyncio.get_running_loop().time() + 0.1)
    got = await TrackingService._whale_rows_within_budget(["MSFT"], _fail, budget2)
    assert got is None and "MSFT" not in ts._whale_rows_cache
    assert budget2.complete, "a FAILED read is today's degraded answer, not a cut"


@pytest.mark.asyncio
async def test_a_hung_whale_read_is_cut_at_the_deadline():
    budget = ts._FeedBudget(deadline=asyncio.get_running_loop().time() + 0.05)
    gate = asyncio.Event()

    async def _hang():
        await gate.wait()
        return [{"id": 1}]
    got = await TrackingService._whale_rows_within_budget(["AAPL"], _hang, budget)
    assert got is None and "whale_trade_alerts" in budget.cut
    gate.set()
    await _drain_pools()
    assert ts._whale_rows_cache["AAPL"][1] == [{"id": 1}], "the read still fills the cache"


# ── 5. whole sections at the deadline, the alert memo ────────────────────────

@pytest.mark.asyncio
async def test_a_section_running_at_the_deadline_serves_the_last_good_answer(monkeypatch, caplog):
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _budget(monkeypatch, 0.1)
    gate = asyncio.Event()
    mode = {"hang": False}

    async def _earn(self, tickers):
        if mode["hang"]:
            await gate.wait()
        return [_earnings_alert()]
    _stub_sections(monkeypatch, _get_earnings_alerts=_earn)
    svc = TrackingService()

    first = await svc.get_tracking_feed("u-e")
    assert first.complete and [a.ticker for a in first.alerts] == ["AAPL"]
    ts._feed_cache.clear()

    mode["hang"] = True
    with caplog.at_level(logging.INFO):
        second = await asyncio.wait_for(svc.get_tracking_feed("u-e"), 2.0)
        assert second.complete is False
        assert [a.ticker for a in second.alerts] == ["AAPL"], (
            "a cut section keeps the user's cards (an empty list reads 'Nothing scheduled')"
        )
        assert ts._feed_cache_get("u-e") is None
        gate.set()
        await _drain_pools()
    assert any("earnings_alerts" in r.getMessage() and "finished after" in r.getMessage()
               for r in caplog.records), "the detached section logs how it ended"


@pytest.mark.asyncio
async def test_a_cut_section_with_no_memo_goes_out_empty_and_partial(monkeypatch):
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _budget(monkeypatch, 0.05)
    gate = asyncio.Event()

    async def _earn(self, tickers):
        await gate.wait()
        return [_earnings_alert()]
    _stub_sections(monkeypatch, _get_earnings_alerts=_earn)
    feed = await asyncio.wait_for(TrackingService().get_tracking_feed("u-n"), 2.0)
    assert feed.alerts == [] and feed.complete is False
    assert len(feed.assets) == 2
    gate.set()
    await _drain_pools()


@pytest.mark.asyncio
async def test_a_detached_section_that_fails_later_is_logged_with_its_stack(monkeypatch, caplog):
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _budget(monkeypatch, 0.05)
    gate = asyncio.Event()

    async def _whale(self, tickers):
        await gate.wait()
        raise RuntimeError("whale read exploded")
    _stub_sections(monkeypatch, _get_whale_trade_alerts=_whale)
    with caplog.at_level(logging.ERROR, logger="app.services._shared_reads"):
        await asyncio.wait_for(TrackingService().get_tracking_feed("u-w"), 2.0)
        gate.set()
        await _drain_pools()
        await asyncio.sleep(0)
    errs = [r for r in caplog.records if "whale_trade_alerts" in r.getMessage()]
    assert errs and errs[0].exc_info is not None, "never silent, and with the stack"


def test_the_memo_respects_generation_age_and_raised_sections(monkeypatch):
    budget_ok = ts._FeedBudget(deadline=0.0)
    good = {"earnings_alerts": [_earnings_alert()], "whale_trade_alerts": []}
    ts._alerts_with_memo("u", 0, budget_ok, good, set())

    cut = ts._FeedBudget(deadline=0.0, cut={"earnings_alerts"})
    out = ts._alerts_with_memo("u", 0, cut, {"earnings_alerts": [], "whale_trade_alerts": []},
                               set())
    assert [a.ticker for a in out["earnings_alerts"]] == ["AAPL"]

    out = ts._alerts_with_memo("u", 1, cut, {"earnings_alerts": [], "whale_trade_alerts": []},
                               set())
    assert out["earnings_alerts"] == [], "a watchlist write since then voids the memo"

    ts._alerts_with_memo("u", 1, budget_ok, good, set())
    ts._alerts_with_memo("u", 1, budget_ok, {"earnings_alerts": [], "whale_trade_alerts": []},
                         {"earnings_alerts"})
    out = ts._alerts_with_memo("u", 1, cut, {"earnings_alerts": [], "whale_trade_alerts": []},
                               set())
    assert [a.ticker for a in out["earnings_alerts"]] == ["AAPL"], (
        "a section that RAISED never overwrites the last good answer"
    )

    gen, held = ts._alert_sections_memo["u"]
    ts._alert_sections_memo["u"] = (gen, {
        name: (stamp - ts._ALERT_MEMO_MAX_AGE_SECONDS - 1, value)
        for name, (stamp, value) in held.items()
    })
    out = ts._alerts_with_memo("u", 1, cut, {"earnings_alerts": [], "whale_trade_alerts": []},
                               set())
    assert out["earnings_alerts"] == [], "an old memo is not served"


def test_a_section_cut_build_after_build_does_not_keep_an_old_answer_alive(monkeypatch):
    budget_ok = ts._FeedBudget(deadline=0.0)
    cut = ts._FeedBudget(deadline=0.0, cut={"earnings_alerts"})
    clock = {"t": 1000.0}
    monkeypatch.setattr(ts, "_time", type("T", (), {"monotonic": staticmethod(lambda: clock["t"])}))
    ts._alerts_with_memo("u", 0, budget_ok, {"earnings_alerts": [_earnings_alert()]}, set())
    for _ in range(5):
        clock["t"] += ts._ALERT_MEMO_MAX_AGE_SECONDS / 4
        out = ts._alerts_with_memo("u", 0, cut, {"earnings_alerts": []}, set())
    assert out["earnings_alerts"] == [], "the memo ages from when the section was MEASURED"


# ── 6. cancellation, shutdown ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_build_cancelled_before_the_deadline_cancels_its_sections(monkeypatch):
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _budget(monkeypatch, 5.0)
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def _earn(self, tickers):
        entered.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return []
    _stub_sections(monkeypatch, _get_earnings_alerts=_earn)
    build = asyncio.create_task(TrackingService().get_tracking_feed("u-c"))
    await asyncio.wait_for(entered.wait(), 2.0)
    build.cancel()
    with pytest.raises(asyncio.CancelledError):
        await build
    await asyncio.wait_for(cancelled.wait(), 1.0)
    assert not sr._DETACHED, "nothing is left running for a build the client abandoned"


@pytest.mark.asyncio
async def test_shutdown_cancels_shared_reads_and_detached_sections():
    gate = asyncio.Event()

    async def _hang():
        await gate.wait()
    task = ts._SPARKLINE_READS.start("X:reg|d", _hang)
    loose = asyncio.get_running_loop().create_task(gate.wait())
    sr.detach(loose, "test section")
    await asyncio.sleep(0)
    await sr.shutdown_shared_reads(timeout=1.0)
    assert task.cancelled() and loose.cancelled()


@pytest.mark.asyncio
async def test_a_pool_read_that_raises_is_logged_loudly(caplog):
    async def _boom():
        raise ValueError("bug in a factory")
    budget = ts._FeedBudget(deadline=asyncio.get_running_loop().time() + 5.0)
    with caplog.at_level(logging.ERROR, logger="app.services._shared_reads"):
        state, got = await ts._refresh_within_budget(ts._WHALE_READS, "k", _boom, budget)
        await asyncio.sleep(0)
    errs = [r for r in caplog.records if "read raised" in r.getMessage()]
    assert errs and errs[0].exc_info is not None
    assert state == ts._READ_FAILED and got is None


@pytest.mark.asyncio
async def test_a_slow_shared_read_is_logged_with_its_key(monkeypatch, caplog):
    """The 2026-12-21 incident: a 10 s chart read nobody waits for any more must still
    name its symbol in the logs."""
    monkeypatch.setattr(sr, "SLOW_READ_SECONDS", 0.05)

    async def _slow():
        await asyncio.sleep(0.1)
        return "ok"
    with caplog.at_level(logging.WARNING, logger="app.services._shared_reads"):
        task = ts._EXTENDED_READS.start("JOBY|tag", _slow)
        await asyncio.wait([task])
    assert any("JOBY|tag" in r.getMessage() and "took" in r.getMessage()
               for r in caplog.records)


@pytest.mark.asyncio
async def test_the_whale_pool_never_logs_a_users_holdings(monkeypatch, caplog):
    """Re-review 2026-12-21: its key IS the watchlist; the logs carry its size and a hash."""
    monkeypatch.setattr(sr, "SLOW_READ_SECONDS", 0.0)

    async def _boom():
        raise ValueError("bug in a factory")
    key = "AAPL,MSFT,NVDA"
    with caplog.at_level(logging.DEBUG, logger="app.services._shared_reads"):
        task = ts._WHALE_READS.start(key, _boom)
        await asyncio.wait([task])
        await asyncio.sleep(0)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "took" in text and "read raised" in text and "3 tickers #" in text
    assert "MSFT" not in text and "NVDA" not in text


@pytest.mark.asyncio
async def test_a_cancelled_answer_leaves_its_shared_read_running_for_the_other(monkeypatch):
    bars = _GatedBars(hang={"AAPL"})
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)
    svc = TrackingService()
    a = asyncio.create_task(_sparklines_within(svc, ["AAPL"], seconds=5.0))
    b = asyncio.create_task(_sparklines_within(svc, ["AAPL"], seconds=5.0))
    await asyncio.sleep(0.05)
    (read,) = ts._SPARKLINE_READS.tasks_on(asyncio.get_running_loop())
    a.cancel()
    with pytest.raises(asyncio.CancelledError):
        await a
    assert not read.cancelled() and not read.done(), "the read is not the answer's to cancel"
    bars.release.set()
    gb, _ = await b
    assert gb["AAPL"][0] == [10.0, 10.5, 11.0] and bars.calls == ["AAPL"]


def test_only_sections_that_fill_a_cache_may_be_cut():
    """Review 2026-12-21: a section with no cache (the analyst cards, once licensed) cut at
    the deadline would lose its work and restart on every re-ask — never complete."""
    assert ts._CUTTABLE_SECTIONS == set(ts._SECTION_NAMES) - {
        "batch_quotes", "analyst_rating_alerts",
    }


@pytest.mark.asyncio
async def test_a_section_that_may_not_be_cut_is_waited_for(monkeypatch):
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _budget(monkeypatch, 0.05)
    alert = AlertResponse(type="analyst", title="AAPL upgraded", description="x",
                          ticker="AAPL", day=21, month="DEC")

    async def _analyst(self, tickers):
        await asyncio.sleep(0.4)
        return [alert]
    _stub_sections(monkeypatch, _get_analyst_rating_alerts=_analyst)
    feed = await asyncio.wait_for(TrackingService().get_tracking_feed("u-an"), 3.0)
    assert [a.title for a in feed.alerts] == ["AAPL upgraded"] and feed.complete


@pytest.mark.asyncio
async def test_a_section_that_raised_before_a_cancel_is_logged_not_lost(monkeypatch, caplog):
    """Review 2026-12-21: the gather retrieved a failed member's exception even when it was
    cancelled; the budgeted path must too, with the section's name."""
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _budget(monkeypatch, 5.0)
    unretrieved: List[str] = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda lp, ctx: unretrieved.append(ctx.get("message", "")))
    quotes_started = asyncio.Event()

    async def _quotes(self, tickers):
        quotes_started.set()
        await asyncio.sleep(10)
        return {}

    async def _earn(self, tickers):
        raise ValueError("calendar shape changed")
    _stub_sections(monkeypatch, _get_batch_quotes=_quotes, _get_earnings_alerts=_earn)
    try:
        with caplog.at_level(logging.ERROR, logger="app.services.tracking_service"):
            build = asyncio.create_task(TrackingService().get_tracking_feed("u-x"))
            await asyncio.wait_for(quotes_started.wait(), 2.0)
            await asyncio.sleep(0.05)
            build.cancel()
            with pytest.raises(asyncio.CancelledError):
                await build
            import gc
            gc.collect()
            await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(None)
    logged = [r for r in caplog.records
              if "earnings_alerts failed for user u-x (build cancelled)" in r.getMessage()]
    assert logged and logged[0].exc_info is not None
    assert not [m for m in unretrieved if "never retrieved" in m], unretrieved


def test_the_shutdown_hook_runs_before_the_fmp_client_closes():
    main = (pathlib.Path(__file__).resolve().parents[1] / "app" / "main.py").read_text()
    code = "\n".join(line.split("#", 1)[0] for line in main.splitlines())
    assert "await shutdown_shared_reads(" in code
    assert code.index("await shutdown_shared_reads(") < code.index("await close_fmp_client()")


# ── 7. the setting ───────────────────────────────────────────────────────────

def test_the_budget_setting_default_and_bounds():
    field = Settings.model_fields["TRACKING_FEED_BUDGET_SECONDS"]
    assert field.default == 0.8
    bounds = {type(m).__name__: m for m in field.metadata}
    assert bounds["Ge"].ge == 0.0 and bounds["Le"].le == 30.0


# ── 8. iOS: the early re-ask (source scan, comment-stripped, brace-bounded) ──

_IOS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"


def _strip(src: str) -> str:
    return "\n".join(re.sub(r"//.*$", "", line) for line in src.splitlines())


def _block(src: str, header: str) -> str:
    i = src.find(header)
    assert i != -1, f"guard is stale: {header!r} not found"
    start = src.index("{", i)
    depth = 0
    for j in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        if depth == 0:
            return src[i: j + 1]
    raise AssertionError("unbalanced")


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


def _vm() -> str:
    return _strip((_IOS / "ViewModels/TrackingViewModel.swift").read_text(encoding="utf-8"))


def _check_catch_up(vm: str) -> None:
    body = _flat(_block(vm, "private func scheduleFeedCatchUp(complete: Bool)"))
    assert ("feedCatchUpTask?.cancel() feedCatchUpTask = nil lastFeedComplete = complete "
            "if complete { feedCatchUpsInARow = 0 return }") in body
    assert "guard feedCatchUpsInARow < Self.maxFeedCatchUpsInARow else {" in body
    assert "let generation = loadGeneration let revision = alertsRevision" in body
    # Counted only once its guards pass, right before the build (review 2026-12-21).
    assert ("guard generation == self.loadGeneration, revision == self.alertsRevision, "
            "self.isTrackingTabActive else { return } self.feedCatchUpsInARow += 1 "
            "_ = await self.loadTrackingFeed()") in body
    assert body.count("feedCatchUpsInARow += 1") == 1
    assert "alertsRevision &+=" not in body, "the re-ask reads the revision, never bumps it"
    feed = _flat(_block(vm, "private func loadTrackingFeed() async -> Bool"))
    assert "self.scheduleFeedCatchUp(complete: feed.complete ?? true) return true } catch {" in feed
    for header in ("func stopPriceRefreshTimer()", "func handleIdentityChange(isActiveTab: Bool) async",
                   "deinit {"):
        assert "feedCatchUpTask?.cancel()" in _block(vm, header), header
    # A stopped poll and a new identity start with a full allowance (review 2026-12-21).
    assert "feedCatchUpsInARow = 0" in _block(vm, "func stopPriceRefreshTimer()")
    identity = _flat(_block(vm, "func handleIdentityChange(isActiveTab: Bool) async"))
    assert "feedCatchUpsInARow = 0 lastFeedComplete = true" in identity
    # Back on the tab after a partial answer: re-ask (the tab-away dropped the pending one).
    reactivate = _flat(_block(vm, "func loadIfNeeded() async"))
    assert ("startPriceRefreshTimer() if !lastFeedComplete { scheduleFeedCatchUp(complete: false) }"
            in reactivate)
    # …and when it came back while the FIRST load was still running (re-review 2026-12-21).
    assert reactivate.rstrip().endswith(
        "startPriceRefreshTimer() if !lastFeedComplete && feedCatchUpTask == nil { "
        "scheduleFeedCatchUp(complete: false) } }"
    )
    # Never a poll build outside price hours for it (owner's cost rule, 2026-11-11; the
    # timer body itself is pinned whole by test_ios_earnings_live_guards.py).
    assert "lastFeedComplete" not in _block(vm, "func startPriceRefreshTimer()")


def test_ios_re_asks_a_partial_feed_once_its_reads_land():
    _check_catch_up(_vm())
    models = _strip((_IOS / "Models/TrackingModels.swift").read_text(encoding="utf-8"))
    dto = _flat(_block(models, "struct TrackingFeedResponse"))
    assert "let complete: Bool?" in dto and "case complete" in dto


@pytest.mark.parametrize("mutation", [
    ("revision == self.alertsRevision,", ""),
    ("self.isTrackingTabActive else", "true else"),
    ("guard feedCatchUpsInARow < Self.maxFeedCatchUpsInARow", "guard true"),
    ("self.scheduleFeedCatchUp(complete: feed.complete ?? true)\n", ""),
    ("            self.feedCatchUpsInARow += 1\n", ""),
    ("        feedCatchUpsInARow = 0\n    }\n", "    }\n"),   # the stop's reset (comment-stripped)
    ("            if !lastFeedComplete {\n                scheduleFeedCatchUp(complete: false)\n            }\n", ""),
    ("        lastFeedComplete = complete\n", ""),
    ("        if !lastFeedComplete && feedCatchUpTask == nil {", "        if false {"),
])
def test_the_ios_guard_is_not_vacuous(mutation):
    old, new = mutation
    vm = _vm()
    assert old in vm, f"mutation target vanished: {old!r}"
    with pytest.raises(AssertionError):
        _check_catch_up(vm.replace(old, new, 1))
