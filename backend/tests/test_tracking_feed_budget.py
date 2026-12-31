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
  * 0 = off: the feed waits for everything, as before (the rollback switch);
  * an app below 1.06 never re-asks, so it waits longer (`TRACKING_FEED_BUDGET_OLD_APP_SECONDS`,
    2026-12-24) and never shares a build with an app that does.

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
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.core.client_app_version as cav
import app.services.tracking_service as ts
import app.services._shared_reads as sr
from app.api.v1.endpoints import tracking as tracking_ep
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


# ── 5b. may the app say "Nothing scheduled"? (`upcoming_known`, 2026-12-30) ───

class _Calendar:
    """FMP for the REAL `_get_earnings_alerts`: one call per day, each answered by ``day``
    (its number in the window → a list of tickers, or an exception to raise)."""

    def __init__(self, day):
        self.day = day

    async def get_earnings_calendar(self, *, from_date, to_date):
        answer = self.day((date.fromisoformat(from_date) - date(2026, 12, 21)).days)
        if isinstance(answer, BaseException):
            raise answer
        return [{"symbol": t, "date": from_date, "time": "amc"} for t in answer]


async def _feed_of(monkeypatch, day, user: str = "u-k"):
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    monkeypatch.setattr(ts, "_et_today", lambda: date(2026, 12, 21))
    monkeypatch.setattr(settings, "EARNINGS_LIVE_ENABLED", False)
    _stub_sections(monkeypatch, _get_earnings_alerts=None)
    svc = TrackingService()
    svc.fmp = _Calendar(day)
    ts._feed_cache.clear()
    return await asyncio.wait_for(svc.get_tracking_feed(user), 3.0), svc


_DOWN = RuntimeError("503 from upstream")


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [0.8, 0.0], ids=["budget", "no-budget"])
@pytest.mark.parametrize("day, tickers, known", [
    (lambda n: _DOWN, [], False),
    # A whole market with nobody in two weeks is an outage (`_cached_earnings_calendar`).
    (lambda n: [], [], False),
    (lambda n: ["ZZZZ"] if n == 3 else [], [], True),
    (lambda n: ["AAPL", "ZZZZ"] if n == 3 else [], ["AAPL"], True),
], ids=["failed", "nobody-at-all", "others-only", "one-of-mine"])
async def test_an_unread_calendar_is_never_nothing_scheduled(monkeypatch, budget, day, tickers, known):
    """The checker's case: the calendar failed, the feed said `complete: true` with no alert,
    and the app read "Nothing scheduled for what you track"."""
    _budget(monkeypatch, budget)
    feed, _ = await _feed_of(monkeypatch, day)
    assert [a.ticker for a in feed.alerts] == tickers
    assert feed.upcoming_known is known
    assert feed.complete is True, "nothing is still loading: a re-ask in 2.5 s brings nothing"


@pytest.mark.asyncio
async def test_days_read_earlier_still_answer_after_a_failure(monkeypatch):
    _budget(monkeypatch, 0.8)
    feed, svc = await _feed_of(monkeypatch, lambda n: ["ZZZZ"])
    assert feed.upcoming_known is True
    svc.fmp.day = lambda n: _DOWN
    client, held = ts._earnings_calendar_memo
    # Every day due again, and the round for them fails: the held days answer.
    ts._earnings_calendar_memo = (client, {d: (at - 86_400, rows) for d, (at, rows) in held.items()})
    ts._feed_cache.clear()
    assert (await svc.get_tracking_feed("u-k")).upcoming_known is True
    # Only today and tomorrow were ever read (the live loop's round): the later days are unknown.
    ts._earnings_calendar_memo = (client, dict(list(held.items())[:2]))
    ts._feed_cache.clear()
    assert (await svc.get_tracking_feed("u-k")).upcoming_known is False


@pytest.mark.asyncio
async def test_a_late_line_takes_nothing_away_from_what_is_known(monkeypatch):
    """`complete` is about every part of the feed. "Nothing scheduled" turned into a spinner
    each time a sparkline was slow, and into a failure when it stayed slow."""
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _budget(monkeypatch, 0.05)
    gate = asyncio.Event()

    async def _spark(self, tickers, asset_types=None):
        await gate.wait()
        return {}
    _stub_sections(monkeypatch, _get_all_sparklines=_spark)
    feed = await asyncio.wait_for(TrackingService().get_tracking_feed("u-l"), 2.0)
    assert (feed.alerts, feed.complete, feed.upcoming_known) == ([], False, True)
    gate.set()
    await _drain_pools()


@pytest.mark.asyncio
async def test_a_cut_calendar_knows_only_what_was_known_before(monkeypatch):
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _budget(monkeypatch, 0.05)
    gate = asyncio.Event()
    answers: List[Any] = []

    async def _earn(self, tickers):
        if answers:
            return answers.pop(0)
        await gate.wait()
        return []
    _stub_sections(monkeypatch, _get_earnings_alerts=_earn)

    async def known() -> bool:
        ts._feed_cache.clear()
        feed = await asyncio.wait_for(TrackingService().get_tracking_feed("u-c"), 2.0)
        assert feed.alerts == []
        return feed.upcoming_known

    assert await known() is False, "cut, and nothing known from before"
    answers.append(ts._HeldAfterFailure())
    assert await known() is False
    assert await known() is False, "a failed read is no last good answer"
    answers.append([])
    assert await known() is True
    assert await known() is True, "cut, but none was scheduled a moment ago"
    answers.append(ts._HeldAfterFailure())
    assert await known() is False
    assert await known() is True, "a failed read does not take the last good answer's place"
    gate.set()
    await _drain_pools()


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [0.8, 0.0])
async def test_a_raised_calendar_and_an_empty_list(monkeypatch, budget):
    _budget(monkeypatch, budget)

    async def _earn(self, tickers):
        raise _DOWN
    _stub_sections(monkeypatch, _get_earnings_alerts=_earn)
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    feed = await TrackingService().get_tracking_feed("u-r")
    assert feed.alerts == [] and feed.upcoming_known is False
    # Nothing tracked: nothing can be scheduled for it.
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase([]))
    assert (await TrackingService().get_tracking_feed("u-0")).upcoming_known is True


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


def test_the_old_app_budget_default_and_bounds():
    field = Settings.model_fields["TRACKING_FEED_BUDGET_OLD_APP_SECONDS"]
    assert field.default == 5.0
    bounds = {type(m).__name__: m for m in field.metadata}
    # The app gives up on a request at 30 s and does not retry it: the wait plus the quotes
    # must end well before that.
    assert bounds["Ge"].ge == 0.0 and bounds["Le"].le == 20.0


# ── 7b. an app that never re-asks waits longer (2026-12-24) ──────────────────
#
# 1.05 ignores `complete: false`: rows left out at 0.8 s stayed without a sparkline and an
# after-hours chip until a pull to refresh (owner's screenshots, 2026-12-24).

@pytest.fixture
def _version():
    """Set this request's `X-App-Version`; always cleared (a ContextVar outlives a test)."""
    yield cav.set_client_app_version
    cav.set_client_app_version(None)


def _old_app_budget(monkeypatch, seconds: float) -> None:
    monkeypatch.setattr(settings, "TRACKING_FEED_BUDGET_OLD_APP_SECONDS", seconds)


@pytest.mark.parametrize("header, seconds", [
    ("1.05", 5.0), ("1.0", 5.0), ("1.5", 5.0), ("1.05.9", 5.0), (" 1.05 ", 5.0), ("0.9", 5.0),
    ("1.06", 0.8), ("1.6", 0.8), ("1.06.1", 0.8), ("1.10", 0.8), ("2.0", 0.8),
    # Not a version we can read → not an old app: the fast answer, never the long wait.
    (None, 0.8), ("", 0.8), ("v1.05", 0.8), ("1.05 (19)", 0.8), ("1.05.0.1", 0.8), ("9" * 64, 0.8),
])
def test_only_an_app_below_1_06_gets_the_longer_wait(monkeypatch, _version, header, seconds):
    _budget(monkeypatch, 0.8)
    _old_app_budget(monkeypatch, 5.0)
    _version(header)
    assert ts._feed_budget_seconds() == seconds
    assert ts._feed_inflight_key("u") == ("u" if seconds == 0.8 else "u#old-app")


def test_the_reask_minimum_is_a_tuple_the_version_check_can_compare():
    """`client_is_older_than` compares tuples: a string here would raise for every app."""
    assert cav.TRACKING_FEED_REASK_MIN_APP_VERSION == (1, 6, 0)


@pytest.mark.parametrize("base, old_app, expected", [
    (0, 5.0, 0),       # 0 is off for EVERYBODY (the rollback switch), old apps included
    (0.8, 0, 0.8),     # the old-app wait is never SHORTER than the standard one
    (0.8, 0.3, 0.8),
    (0.8, 0.8, 0.8),   # equal = the feature turned off
    (8.0, 5.0, 8.0),
])
def test_the_old_app_wait_never_undercuts_the_standard_budget(
    monkeypatch, _version, base, old_app, expected
):
    _budget(monkeypatch, base)
    _old_app_budget(monkeypatch, old_app)
    _version("1.05")
    assert ts._feed_budget_seconds() == expected
    assert ts._feed_inflight_key("u") == "u", "the same wait shares the same build"


@pytest.mark.asyncio
async def test_an_old_app_gets_the_slow_line_a_new_app_is_sent_without(monkeypatch, _version):
    """The reported screen, both ways: a read slower than the standard budget and quicker than
    the longer one. 1.05 waits and is sent the line; 1.06 is answered at once and re-asks."""
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _stub_sections(monkeypatch, _get_all_sparklines=None)
    _budget(monkeypatch, 0.05)
    _old_app_budget(monkeypatch, 3.0)
    bars = _GatedBars(hang={"JOBY"})
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)
    svc = TrackingService()

    _version("1.06")
    new_app = await asyncio.wait_for(svc.get_tracking_feed("u1"), 2.0)
    assert new_app.complete is False
    assert {a.ticker: a for a in new_app.assets}["JOBY"].sparkline_data == []

    _version("1.05")
    build = asyncio.create_task(svc.get_tracking_feed("u1"))
    await asyncio.sleep(0.05 + ts._SECTION_GRACE_SECONDS + 0.2)
    assert not build.done(), "1.05 waits past the standard budget"
    bars.release.set()
    old_app = await asyncio.wait_for(build, 2.0)
    assert old_app.complete is True
    assert {a.ticker: a for a in old_app.assets}["JOBY"].sparkline_data
    assert bars.calls.count("JOBY") == 1, "the longer wait joins the read already running"
    assert ts._feed_cache_get("u1") is old_app, "a complete answer is shared by every version"
    assert not ts._feed_inflight and not ts._feed_inflight_generation


@pytest.mark.asyncio
async def test_the_longer_wait_still_ends_when_a_read_never_does(monkeypatch, _version, caplog):
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _stub_sections(monkeypatch, _get_all_sparklines=None)
    _budget(monkeypatch, 0.05)
    _old_app_budget(monkeypatch, 0.3)
    monkeypatch.setattr(ts, "fetch_sparkline_bars", _GatedBars(hang={"JOBY"}))
    _version("1.05")
    with caplog.at_level(logging.INFO, logger=ts.logger.name):
        feed = await asyncio.wait_for(TrackingService().get_tracking_feed("u1"), 2.0)
    rows = {a.ticker: a for a in feed.assets}
    assert rows["JOBY"].sparkline_data == [] and rows["JOBY"].price == 10.0
    assert rows["AAPL"].sparkline_data and feed.complete is False
    assert ts._feed_cache_get("u1") is None
    assert "answered at its 0.30s budget" in caplog.text, "the log names the wait really used"


@pytest.mark.asyncio
@pytest.mark.parametrize("first, second", [("1.06", "1.05"), ("1.05", "1.06")])
async def test_two_versions_of_one_account_never_join_each_others_build(
    monkeypatch, _version, first, second
):
    """A 1.05 phone joining a 1.06 iPad's build would be handed the partial rows; the other
    way round the iPad would sit through the long wait."""
    gate = asyncio.Event()
    entered: List[Any] = []

    async def _build(user_id, **kwargs):
        entered.append(ts._feed_budget_seconds())
        await gate.wait()
        return ts.TrackingFeedResponse(complete=False)

    monkeypatch.setattr(TrackingService, "_build_tracking_feed", staticmethod(_build))
    _budget(monkeypatch, 0.8)
    _old_app_budget(monkeypatch, 5.0)
    svc = TrackingService()
    tasks = []
    # A task copies the context when it is created, exactly as each request has its own.
    for header in (first, second, first, second):
        _version(header)
        tasks.append(asyncio.create_task(svc.get_tracking_feed("u")))
    await asyncio.sleep(0)
    assert sorted(entered) == pytest.approx([0.8, 5.0], abs=0.2), (
        "one build per wait; the same wait still joins")
    assert set(ts._feed_inflight) == {"u", "u#old-app"}
    gate.set()
    await asyncio.gather(*tasks)
    assert not ts._feed_inflight and not ts._feed_inflight_generation


@pytest.mark.asyncio
async def test_a_write_during_an_old_apps_build_still_makes_its_joiner_rebuild(
    monkeypatch, _version
):
    """The write-generation rule holds on the second key too: a joiner must not adopt a list
    read before the user's own edit."""
    gate = asyncio.Event()
    generations: List[Any] = []
    built: List[ts.TrackingFeedResponse] = []

    async def _build(user_id, *, generation=None):
        generations.append(generation)
        feed = ts.TrackingFeedResponse()
        built.append(feed)
        await gate.wait()
        await asyncio.sleep(0.01)   # a real build always yields to its reads
        return feed

    monkeypatch.setattr(TrackingService, "_build_tracking_feed", staticmethod(_build))
    _budget(monkeypatch, 0.8)
    _old_app_budget(monkeypatch, 5.0)
    _version("1.05")
    svc = TrackingService()
    leader = asyncio.create_task(svc.get_tracking_feed("u-gen"))
    joiner = asyncio.create_task(svc.get_tracking_feed("u-gen"))
    await asyncio.sleep(0)
    ts.invalidate_feed_cache("u-gen")
    gate.set()
    answers = await asyncio.wait_for(asyncio.gather(leader, joiner), 2.0)
    assert len(generations) == 2 and generations[1] == generations[0] + 1
    # The leader rebuilds by itself, so two builds prove nothing about the joiner.
    assert answers[0] is built[1] and answers[1] is built[1], "someone got the outdated list"


@pytest.mark.asyncio
async def test_joining_a_build_about_to_give_up_does_not_cost_an_old_app_its_own_wait(
    monkeypatch, _version, caplog
):
    """Review 2026-12-24. 1.05 stars a ticker while its poll's build is near the deadline: the
    poll rebuilds with the short rest of its wait, the reload the star triggered joins THAT,
    and the new row went out blank to an app that never asks again."""
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _stub_sections(monkeypatch, _get_all_sparklines=None)
    _budget(monkeypatch, 0.05)
    _old_app_budget(monkeypatch, 0.6)
    bars = _GatedBars(hang={"JOBY"})
    monkeypatch.setattr(ts, "fetch_sparkline_bars", bars)
    _version("1.05")
    svc = TrackingService()
    caplog.set_level(logging.INFO, logger=ts.logger.name)

    poll = asyncio.create_task(svc.get_tracking_feed("u1"))
    await asyncio.sleep(0.4)
    reload_ = asyncio.create_task(svc.get_tracking_feed("u1"))   # joins, 0.2 s before the end
    first = await asyncio.wait_for(poll, 2.0)
    assert first.complete is False, "the poll's own wait is over"
    await asyncio.sleep(0.05)
    assert not reload_.done(), "the reload has most of its own wait left"
    bars.release.set()
    second = await asyncio.wait_for(reload_, 2.0)
    assert second.complete is True
    assert {a.ticker: a for a in second.assets}["JOBY"].sparkline_data
    assert bars.calls.count("JOBY") == 1, "the read already running is joined, not repeated"
    assert "joined a partial build" in caplog.text
    assert not ts._feed_inflight and not ts._feed_inflight_generation


@pytest.mark.asyncio
@pytest.mark.parametrize("version, old_app, builds", [
    ("1.05", 0.4, "again"), ("1.06", 0.4, "once"), (None, 0.4, "once"), ("1.05", 0.0, "once"),
])
async def test_only_an_app_that_never_re_asks_builds_again_after_a_partial_join(
    monkeypatch, _version, version, old_app, builds
):
    """And it ends: every request answers within its own wait, however many join each other."""
    count: List[float] = []

    async def _build(user_id, *, generation=None):
        count.append(ts._feed_budget_seconds())
        await asyncio.sleep(count[-1])
        return ts.TrackingFeedResponse(complete=False)

    monkeypatch.setattr(TrackingService, "_build_tracking_feed", staticmethod(_build))
    _budget(monkeypatch, 0.05)
    _old_app_budget(monkeypatch, old_app)
    if version:
        _version(version)
    svc = TrackingService()
    tasks = [asyncio.create_task(svc.get_tracking_feed("u"))]
    await asyncio.sleep(0.25 if builds == "again" else 0.01)
    began = ts._time.monotonic()
    tasks += [asyncio.create_task(svc.get_tracking_feed("u")) for _ in range(5)]
    await asyncio.wait_for(asyncio.gather(*tasks), 3.0)
    waited = ts._time.monotonic() - began
    if builds == "once":
        assert len(count) == 1, count
    else:
        assert 1 < len(count) <= 6, count
        assert waited < old_app + 0.05 * 6 + 0.2, waited
    assert not ts._feed_inflight and not ts._feed_inflight_generation


@pytest.mark.asyncio
async def test_an_outdated_build_never_makes_its_caller_sit_out_a_second_whole_wait(
    monkeypatch, _version
):
    """Review 2026-12-24: the poll sat out 5 s, found the reload's newer build running, joined
    it, and answered after 9.7 s. It builds with what it has left instead."""
    waits: List[float] = []

    async def _build(user_id, *, generation=None):
        waits.append(ts._feed_budget_seconds())
        await asyncio.sleep(waits[-1])
        return ts.TrackingFeedResponse(complete=False)

    monkeypatch.setattr(TrackingService, "_build_tracking_feed", staticmethod(_build))
    _budget(monkeypatch, 0.05)
    _old_app_budget(monkeypatch, 1.0)
    _version("1.05")
    svc = TrackingService()
    began = ts._time.monotonic()
    took: Dict[str, float] = {}

    async def _ask(name):
        at = ts._time.monotonic()
        await svc.get_tracking_feed("u")
        took[name] = ts._time.monotonic() - at

    poll = asyncio.create_task(_ask("poll"))
    await asyncio.sleep(0.8)
    ts.invalidate_feed_cache("u")
    reload_ = asyncio.create_task(_ask("reload"))
    await asyncio.wait_for(asyncio.gather(poll, reload_), 4.0)
    assert took["poll"] < 1.4, took
    assert 0.9 < took["reload"] < 1.4, f"the reload keeps its own whole wait: {took}"
    assert len(waits) == 3 and waits[2] == pytest.approx(0.05, abs=0.02), waits
    assert not (ts._feed_inflight or ts._feed_inflight_generation or ts._feed_inflight_ends)


@pytest.mark.asyncio
async def test_a_build_that_waits_for_everything_is_always_joined(monkeypatch, _version):
    """Budget 0 (the kill switch): no end to compare, even one left by an earlier build."""
    count: List[int] = []

    async def _build(user_id, *, generation=None):
        count.append(1)
        await asyncio.sleep(0.05)
        return ts.TrackingFeedResponse()

    monkeypatch.setattr(TrackingService, "_build_tracking_feed", staticmethod(_build))
    _budget(monkeypatch, 0)
    _version("1.05")
    ts._feed_inflight_ends["u"] = ts._time.monotonic() + 999
    svc = TrackingService()
    await asyncio.wait_for(asyncio.gather(*(svc.get_tracking_feed("u") for _ in range(4))), 2.0)
    assert len(count) == 1 and not ts._feed_inflight_ends


@pytest.mark.asyncio
async def test_an_old_app_takes_a_complete_joined_answer_as_it_is(monkeypatch, _version):
    count: List[int] = []

    async def _build(user_id, *, generation=None):
        count.append(1)
        await asyncio.sleep(0.05)
        return ts.TrackingFeedResponse()

    monkeypatch.setattr(TrackingService, "_build_tracking_feed", staticmethod(_build))
    _budget(monkeypatch, 0.8)
    _old_app_budget(monkeypatch, 5.0)
    _version("1.05")
    svc = TrackingService()
    await asyncio.wait_for(asyncio.gather(*(svc.get_tracking_feed("u") for _ in range(4))), 2.0)
    assert len(count) == 1


@pytest.mark.asyncio
async def test_the_longer_wait_belongs_to_the_request_not_to_each_of_its_builds(
    monkeypatch, _version
):
    """A write during a 1.05 app's 5 s build makes it build again: with a full wait each time
    that request took 10 s."""
    waits: List[float] = []

    async def _build(user_id, *, generation=None):
        waits.append(ts._feed_budget_seconds())
        if len(waits) == 1:
            await asyncio.sleep(0.4)
            ts.invalidate_feed_cache(user_id)
        return ts.TrackingFeedResponse()

    monkeypatch.setattr(TrackingService, "_build_tracking_feed", staticmethod(_build))
    _budget(monkeypatch, 0.1)
    _old_app_budget(monkeypatch, 0.6)
    _version("1.05")
    svc = TrackingService()
    await svc.get_tracking_feed("u")
    assert waits[0] == pytest.approx(0.6, abs=0.05)
    assert 0.1 <= waits[1] <= 0.21, waits
    # The next request starts with a whole wait again, and outside a request there is none spent.
    assert ts._feed_budget_seconds() == 0.6
    waits.clear()
    await svc.get_tracking_feed("u")
    assert waits[0] == pytest.approx(0.6, abs=0.05)


def test_an_older_build_never_replaces_a_newer_alert_memo():
    """Two builds of one account may run side by side; the one from before a watchlist write
    can end last."""
    ts._alert_sections_memo.clear()
    now = ts._time.monotonic()
    ts._alert_sections_memo["u"] = (2, {"earnings_alerts": (now, ["new"])})
    budget = ts._FeedBudget(deadline=0)
    out = ts._alerts_with_memo("u", 1, budget, {"earnings_alerts": ["old"]}, set())
    assert out == {"earnings_alerts": ["old"]}, "its own answer is still its own"
    assert ts._alert_sections_memo["u"][0] == 2
    assert ts._alert_sections_memo["u"][1]["earnings_alerts"][1] == ["new"]
    ts._alerts_with_memo("u", 3, budget, {"earnings_alerts": ["newest"]}, set())
    assert ts._alert_sections_memo["u"][0] == 3, "control: a newer build still replaces it"


def test_an_evicted_write_count_takes_its_alert_memo_with_it(monkeypatch):
    """The count restarts at 0, so a memo from count 5 would look newer than every build."""
    ts._alert_sections_memo.clear()
    monkeypatch.setattr(ts, "_FEED_GENERATION_MAX_ENTRIES", 1)
    monkeypatch.setattr(ts, "_feed_generation", {"idle": 5})
    ts._alert_sections_memo["idle"] = (5, {})
    ts.invalidate_feed_cache("writer")
    assert "idle" not in ts._feed_generation and "idle" not in ts._alert_sections_memo


@pytest.mark.asyncio
async def test_a_row_names_the_day_its_line_draws(monkeypatch):
    """`spark_day`: what lets the app keep a line it is showing, and only while it is still
    that day's. A line read before a stock's first trade is YESTERDAY's, and says so."""
    monkeypatch.setattr(ts, "get_supabase", lambda: _Supabase(_WATCHLIST))
    _stub_sections(monkeypatch, _get_all_sparklines=None)
    _budget(monkeypatch, 0.05)
    monkeypatch.setattr(ts, "fetch_sparkline_bars", _GatedBars(hang={"JOBY"}))
    feed = await TrackingService().get_tracking_feed("u1")
    rows = {a.ticker: a for a in feed.assets}
    assert rows["AAPL"].sparkline_data and rows["AAPL"].spark_day == _DAY
    assert rows["JOBY"].sparkline_data == [] and rows["JOBY"].spark_day is None


def test_a_lines_day_is_only_ever_its_own(monkeypatch):
    ts._sparkline_cache.clear(); ts._sparkline_tags.clear()
    key = ts._sparkline_cache_key("AAPL", False)
    assert ts._sparkline_day("AAPL", False, [1.0, 2.0]) is None, "nothing cached"
    ts._sparkline_cache[key] = (7.0, ([1.0, 2.0], 0.0, 0.5))
    assert ts._sparkline_day("AAPL", False, [1.0, 2.0]) is None, "no tag: the day is not known"
    ts._sparkline_tags[key] = (7.0, "2026-12-21")
    assert ts._sparkline_day("AAPL", False, [1.0, 2.0]) == "2026-12-21"
    assert ts._sparkline_day("AAPL", True, [1.0, 2.0]) is None, "another session window"
    assert ts._sparkline_day("AAPL", False, []) is None
    assert ts._sparkline_day("AAPL", False, [1.0, 2.5]) is None, "the entry was replaced since"
    ts._sparkline_tags[key] = (8.0, "2026-12-22")
    assert ts._sparkline_day("AAPL", False, [1.0, 2.0]) is None, "a tag of another entry"
    ts._sparkline_cache.clear(); ts._sparkline_tags.clear()


def test_evicting_write_generations_spares_a_user_whose_old_app_build_is_running(monkeypatch):
    monkeypatch.setattr(ts, "_FEED_GENERATION_MAX_ENTRIES", 2)
    monkeypatch.setattr(ts, "_feed_generation", {"busy": 3, "idle": 1, "idle-2": 1})
    ts._feed_inflight["busy#old-app"] = object()
    ts.invalidate_feed_cache("writer")
    assert ts._feed_generation.get("busy") == 3, "its running build would then re-cache a stale list"
    assert "idle" not in ts._feed_generation


@pytest.mark.parametrize("headers, seconds", [
    ({"X-App-Version": "1.05"}, 5.0), ({"X-App-Version": "1.06"}, 0.8), ({}, 0.8),
])
def test_the_real_route_records_the_apps_version(monkeypatch, headers, seconds):
    """Through the ROUTE: without `Depends(capture_client_app_version)` the version is never
    recorded, 1.05 quietly keeps the short wait, and nothing else fails."""
    seen: List[float] = []

    async def _feed(self, user_id):
        seen.append(ts._feed_budget_seconds())
        return ts.TrackingFeedResponse()

    monkeypatch.setattr(TrackingService, "get_tracking_feed", _feed)
    _budget(monkeypatch, 0.8)
    _old_app_budget(monkeypatch, 5.0)
    app = FastAPI()
    app.include_router(tracking_ep.router, prefix="/tracking")
    app.dependency_overrides[tracking_ep.get_watchlist_identity] = (
        lambda: {"id": "u-route", "tier": "free"}
    )
    limiter = tracking_ep.StandardRateLimit.dependency
    app.dependency_overrides[limiter] = lambda: None
    with TestClient(app) as client:
        res = client.get("/tracking/assets", headers=headers)
    assert res.status_code == 200, res.text
    assert seen == [seconds]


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
            "self.isTrackingTabActive else { self.feedCatchUpTask = nil return } "
            "self.feedCatchUpsInARow += 1 "
            "let answered: Bool = await self.loadTrackingFeed()") in body
    # The task is STORED: every cancel below (tab-away, sign-out, deinit) works through the slot.
    assert "feedCatchUpTask = Task { [weak self] in" in body
    # A re-ask that FAILED asks again, inside the same count (2026-12-24): outside price hours
    # nothing else would. Never after an answer (it scheduled its own), a cancel, another
    # answer in between, a tab-away or a sign-in refusal.
    # A task that ends with nothing scheduled empties its slot, or `loadIfNeeded` takes the
    # finished one for a re-ask still waiting.
    assert body.rstrip().endswith(
        "guard !answered, !Task.isCancelled else { return } "
        "guard generation == self.loadGeneration, revision == self.alertsRevision, "
        "self.isTrackingTabActive, !self.assetsRequiresSignIn, !self.assetsIsReconnecting else { "
        "self.feedCatchUpTask = nil return } "
        "self.scheduleFeedCatchUp(complete: false) } }"
    )
    # Four re-asks, further apart each time: they reach past the 13 s reads measured that day.
    assert "let delay: UInt64 = Self.feedCatchUpDelaysNanos[feedCatchUpsInARow]" in body
    assert "try? await Task.sleep(nanoseconds: delay)" in body
    delays = re.search(r"static let feedCatchUpDelaysNanos: \[UInt64\] = \[([^\]]*)\]", vm)
    assert delays, "the re-ask delays moved"
    seconds = [int(d.replace("_", "")) / 1e9 for d in re.findall(r"[\d_]+", delays.group(1))]
    assert seconds == sorted(seconds) and seconds[0] <= 3, seconds
    assert 13.5 < sum(seconds) <= 30 and len(seconds) <= 4, seconds
    assert "static let maxFeedCatchUpsInARow = feedCatchUpDelaysNanos.count" in vm
    # A pull is a new visit: spent re-asks must not leave its partial answer with none.
    refresh = _flat(_block(vm, "func refresh() async"))
    assert "feedCatchUpsInARow = 0" in refresh, "a pull no longer resets the re-asks"
    assert refresh.index("feedCatchUpsInARow = 0") < refresh.index("await loadData()")
    # So is a ticker starred elsewhere: its new row has no line yet.
    star = _flat(_block(vm, "func handleWatchlistChange(_ change: WatchlistChange)"))
    assert "self.feedCatchUpsInARow = 0 await self.loadData()" in star
    # And NOWHERE else: a reset between two re-asks takes the limit away, and a server that
    # stays partial (or down) is asked every 2.5 s for as long as the tab is open. The six:
    # the declaration, a complete answer, a pull, a star, an identity change, a tab-away.
    assert len(re.findall(r"feedCatchUpsInARow\s*=\s*0", vm)) == 6
    assert body.count("feedCatchUpsInARow = 0") == 1
    assert "feedCatchUpsInARow" not in _block(vm, "private func loadTrackingFeed() async -> Bool")
    assert body.count("feedCatchUpsInARow += 1") == 1
    assert "alertsRevision &+=" not in body, "the re-ask reads the revision, never bumps it"
    feed = _flat(_block(vm, "private func loadTrackingFeed() async -> Bool"))
    assert "let feedComplete: Bool = feed.complete ?? true" in feed
    assert ("self.scheduleFeedCatchUp(complete: feedComplete) self.saveHeldSnapshotOnceWhole() "
            "return true } catch {") in feed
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
    ("self.scheduleFeedCatchUp(complete: feedComplete)\n", ""),
    ("!answered, !Task.isCancelled else", "!Task.isCancelled else"),
    ("feedCatchUpTask = Task { [weak self] in", "_ = Task { [weak self] in"),
    ("        let delay: UInt64 = Self", "        feedCatchUpsInARow = 0\n        let delay: UInt64 = Self"),
    ("            self.saveHeldSnapshotOnceWhole()\n            return true\n",
     "            self.saveHeldSnapshotOnceWhole()\n            feedCatchUpsInARow = 0\n            return true\n"),
    ("            self.feedCatchUpsInARow = 0\n            await self.loadData()\n", "            await self.loadData()\n"),
    ("                  self.isTrackingTabActive else {\n                self.feedCatchUpTask = nil\n",
     "                  self.isTrackingTabActive else {\n"),
    ("            self.scheduleFeedCatchUp(complete: false)\n        }\n", "        }\n"),
    ("5_000_000_000, 10_000_000_000,", ""),
    ("        feedCatchUpsInARow = 0\n        isRefreshing = true\n", "        isRefreshing = true\n"),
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
