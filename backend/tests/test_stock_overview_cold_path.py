"""The `/overview` cold path, made shorter (2026-12-03).

Production logs put a cold ORCL overview at 14.8 s, and every tab of the detail screen waited
on it. The changes pinned here:

1. the multi-MB `stock_fundamentals_cache` write runs in the BACKGROUND (it held every caller
   of the build for 2.7-4.2 s);
2. the Tier-2 read filters on freshness IN THE QUERY, so a stale multi-MB row is never
   downloaded just to be thrown away;
3. `_get_volatile` fetches the quote and the chart CONCURRENTLY;
4. related tickers ride the main gather; the IPO-era price is fetched only when the SPY
   history is missing (the one path where it changes a number);
5. concurrent identical overviews share ONE build that a departing caller never cancels;
6. a build missing a section (`incomplete_sections`) is never cached;
7. a short-interest read the bundle lacks is waited on for a bounded time.

Hermetic: every upstream is stubbed (testing.md).
"""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timedelta, timezone

import pytest

import app.services.stock_overview_service as sos
from app.utils.market_hours import ET

from test_stock_overview_event_loop import _service
from test_stock_overview_unknown_symbol import _stub_everything_empty

def _key() -> str:
    # The overview key carries the Open / Day High / Day Low session since the final
    # review of 2026-12-22 (`overview_cache_key`); read at use time, never at import.
    return sos.overview_cache_key("ORCL", "3M", "1day", False)


def _usable_bundle():
    return {
        "profile": {"companyName": "Oracle", "country": "US", "currency": "USD"},
        "stock_historical": [{"date": "2026-12-01", "close": 200.0}],
        # Essential since the deep check of 2026-12-21: a bundle with no SPY history is
        # served but never cached (the Performance "S&P" lines and the benchmark need it).
        "spy_historical": [{"date": "2026-12-01", "close": 600.0}],
        "key_metrics": [{"date": "2026-05-31"}],
        "ratios_ttm": [],
        sos._ANSWERED_LISTS_KEY: {"key_metrics", "ratios_ttm"},
    }


async def _until(pred, *, tries=300):
    for _ in range(tries):
        if pred():
            return True
        await asyncio.sleep(0.01)
    return pred()


def _live(tasks):
    loop = asyncio.get_running_loop()
    return [t for t in tasks if t.get_loop() is loop and not t.done()]


# ── 1. the fundamentals write is off the critical path ────────────────────────

@pytest.mark.asyncio
async def test_the_fundamentals_build_returns_before_its_cache_write_finishes(monkeypatch):
    svc = _service()
    release, wrote = threading.Event(), threading.Event()
    monkeypatch.setattr(svc, "_check_fundamentals_db", lambda t: None)

    async def _fetch(ticker):
        return _usable_bundle()
    monkeypatch.setattr(svc, "_fetch_fundamentals", _fetch)

    def _slow_upsert(ticker, data):
        release.wait(3)
        wrote.set()
    monkeypatch.setattr(svc, "_upsert_fundamentals_db", _slow_upsert)

    data = await asyncio.wait_for(svc._get_fundamentals("ORCL"), timeout=2)
    assert data["profile"]["companyName"] == "Oracle"
    assert not wrote.is_set(), "the build waited for the multi-MB write"
    assert _live(sos._fundamentals_write_tasks), "the write is held strongly"
    # Tier 1 is set before the write, so this process already serves the bundle.
    assert "fundamentals:ORCL" in sos._cache
    release.set()
    assert await _until(lambda: not _live(sos._fundamentals_write_tasks))
    assert wrote.is_set()


@pytest.mark.asyncio
async def test_a_degraded_bundle_starts_no_write(monkeypatch):
    svc = _service()
    monkeypatch.setattr(svc, "_check_fundamentals_db", lambda t: None)
    calls = []

    async def _fetch(ticker):
        b = _usable_bundle()
        b["stock_historical"] = []          # the 429-first leg failed
        return b
    monkeypatch.setattr(svc, "_fetch_fundamentals", _fetch)
    monkeypatch.setattr(svc, "_upsert_fundamentals_db", lambda t, d: calls.append(t))
    await svc._get_fundamentals("ORCL")
    await asyncio.sleep(0.05)
    assert calls == []
    assert not _live(sos._fundamentals_write_tasks)


@pytest.mark.asyncio
async def test_a_write_that_raises_is_logged_not_raised(monkeypatch, caplog):
    svc = _service()
    monkeypatch.setattr(svc, "_check_fundamentals_db", lambda t: None)

    async def _fetch(ticker):
        return _usable_bundle()
    monkeypatch.setattr(svc, "_fetch_fundamentals", _fetch)

    def _boom(ticker, data):
        raise RuntimeError("write exploded")
    monkeypatch.setattr(svc, "_upsert_fundamentals_db", _boom)
    with caplog.at_level("WARNING"):
        await svc._get_fundamentals("ORCL")
        assert await _until(lambda: not _live(sos._fundamentals_write_tasks))
    assert any("Fundamentals cache write task failed" in r.getMessage() for r in caplog.records)


# ── 2. the Tier-2 read filters on freshness in the query ──────────────────────

class _RecordingTable:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def table(self, name):
        assert name == "stock_fundamentals_cache"
        return self

    def __getattr__(self, name):
        def _rec(*a, **k):
            self.calls.append((name, a))
            return self
        return _rec

    def execute(self):
        class _R:
            pass
        r = _R()
        r.data = self.rows
        return r


def test_the_tier2_query_carries_the_cycle_and_settled_filters(monkeypatch):
    now = datetime.now(timezone.utc)
    cycle = now - timedelta(hours=1)
    monkeypatch.setattr(sos, "current_close_cycle_start", lambda now=None: cycle)
    stamp = cycle.astimezone(ET).date().isoformat()
    svc = sos.StockOverviewService.__new__(sos.StockOverviewService)
    svc.supabase = _RecordingTable([])
    assert svc._check_fundamentals_db("ORCL") is None
    calls = dict((n, a) for n, a in svc.supabase.calls)
    assert calls["gte"][0] == "cached_at"
    assert datetime.fromisoformat(calls["gte"][1]) >= cycle, "floor = max(cycle, now - 24h)"
    eqs = [a for n, a in svc.supabase.calls if n == "eq"]
    assert (f"response_json->>{sos._SETTLED_THROUGH_KEY}", stamp) in eqs
    assert ("ticker", "ORCL") in eqs


def test_a_row_the_filter_let_through_is_still_checked_in_python(monkeypatch):
    now = datetime.now(timezone.utc)
    cycle = now - timedelta(hours=1)
    monkeypatch.setattr(sos, "current_close_cycle_start", lambda now=None: cycle)
    svc = sos.StockOverviewService.__new__(sos.StockOverviewService)
    # Replaced between filter and read: written before the cycle.
    svc.supabase = _RecordingTable([{
        "response_json": {sos._SETTLED_THROUGH_KEY: "2000-01-03"},
        "cached_at": (now - timedelta(hours=2)).isoformat(),
    }])
    assert svc._check_fundamentals_db("ORCL") is None


# ── 3. quote and chart concurrently ───────────────────────────────────────────

class _Quotes:
    def __init__(self, fn):
        self.get_quote = fn


@pytest.mark.asyncio
async def test_quote_and_chart_are_fetched_concurrently(monkeypatch):
    svc = _service()
    chart_started, quote_started = asyncio.Event(), asyncio.Event()

    async def _quote(ticker):
        quote_started.set()
        await asyncio.wait_for(chart_started.wait(), 2)
        return {"price": 1.0}

    async def _chart(fmp, ticker, chart_range, interval, extended_hours=False):
        chart_started.set()
        await asyncio.wait_for(quote_started.wait(), 2)
        return [{"date": "x"}]

    monkeypatch.setattr(sos, "price_source", lambda *a, **k: _Quotes(_quote))
    monkeypatch.setattr("app.services.chart_helper.fetch_chart_data", _chart)
    out = await svc._get_volatile("ORCL", "1D", None, False)
    assert out == {"quote": {"price": 1.0}, "chart_data": [{"date": "x"}]}


@pytest.mark.asyncio
async def test_a_failed_quote_degrades_and_a_failed_chart_degrades_too(monkeypatch):
    """Renamed 2026-12-21: on the FULL path a failed chart no longer raises (that threw away
    the whole overview for one 429 on the 5-minute bars) — it comes back as no bars, flagged
    `chart_failed` so the overview is marked incomplete and never cached. The core path
    (`fast_only`) still raises: it folds the whole leg itself."""
    svc = _service()

    async def _bad_quote(ticker):
        raise RuntimeError("quote down")

    async def _chart(fmp, ticker, chart_range, interval, extended_hours=False):
        return []

    monkeypatch.setattr(sos, "price_source", lambda *a, **k: _Quotes(_bad_quote))
    monkeypatch.setattr("app.services.chart_helper.fetch_chart_data", _chart)
    out = await svc._get_volatile("ORCL", "1D", None, False)
    assert out["quote"] == {}

    async def _good_quote(ticker):
        return {"price": 1.0}

    async def _bad_chart(fmp, ticker, chart_range, interval, extended_hours=False):
        raise RuntimeError("chart down")

    monkeypatch.setattr(sos, "price_source", lambda *a, **k: _Quotes(_good_quote))
    monkeypatch.setattr("app.services.chart_helper.fetch_chart_data", _bad_chart)
    out = await svc._get_volatile("ORCL", "1D", None, False)
    assert out == {"quote": {"price": 1.0}, "chart_data": [], "chart_failed": True}
    with pytest.raises(RuntimeError, match="chart down"):
        await svc._get_volatile("ORCL", "1D", None, False, fast_only=True)


# ── 4-7. the overview build ──────────────────────────────────────────────────

def _priced(monkeypatch, svc, *, fundamentals=None):
    _stub_everything_empty(monkeypatch, svc)

    async def _vol(ticker, chart_range, interval, extended_hours, **kwargs):
        return {"quote": {"price": 300.0}, "chart_data": []}

    async def _fund(ticker):
        return dict(fundamentals or {"profile": {"companyName": "Oracle"}})
    monkeypatch.setattr(svc, "_get_volatile", _vol)
    monkeypatch.setattr(svc, "_get_fundamentals", _fund)


@pytest.mark.asyncio
async def test_the_ipo_price_is_fetched_only_without_spy_history(monkeypatch):
    svc = _service()
    calls = []

    async def _hist(*a, **k):
        calls.append(a)
        return []
    monkeypatch.setattr(svc.fmp, "get_historical_prices", _hist)

    _priced(monkeypatch, svc, fundamentals={
        "profile": {"companyName": "Oracle", "ipoDate": "1986-03-12"},
        "spy_historical": [{"date": "2026-12-01", "close": 600.0}],
    })
    await svc.get_overview("ORCL", "3M", "1day", False)
    assert calls == [], "SPY history in hand: the IPO-era price changes no number"

    sos._cache.clear()
    _priced(monkeypatch, svc, fundamentals={
        "profile": {"companyName": "Oracle", "ipoDate": "1986-03-12"},
    })
    await svc.get_overview("ORCL", "3M", "1day", False)
    assert len(calls) == 1, "the degraded path (no SPY history) still fetches it"


@pytest.mark.asyncio
async def test_related_tickers_run_alongside_fundamentals(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc)
    fund_started, related_started = asyncio.Event(), asyncio.Event()

    async def _fund(ticker):
        fund_started.set()
        await asyncio.wait_for(related_started.wait(), 2)
        return {"profile": {"companyName": "Oracle"}}

    async def _related(ticker):
        related_started.set()
        await asyncio.wait_for(fund_started.wait(), 2)
        return []
    monkeypatch.setattr(svc, "_get_fundamentals", _fund)
    monkeypatch.setattr(svc, "_build_related_tickers", _related)
    resp = await asyncio.wait_for(svc.get_overview("ORCL", "3M", "1day", False), 5)
    assert resp.related_tickers == []


@pytest.mark.asyncio
async def test_a_raising_related_leg_degrades_to_none(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc)

    async def _related(ticker):
        raise RuntimeError("peers down")
    monkeypatch.setattr(svc, "_build_related_tickers", _related)
    resp = await svc.get_overview("ORCL", "3M", "1day", False)
    assert resp.related_tickers == []


@pytest.mark.asyncio
async def test_concurrent_identical_overviews_share_one_build(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc)
    builds = []
    release = asyncio.Event()
    real_build = svc._build_overview

    async def _counting(*a, **k):
        builds.append(a[0])
        await release.wait()
        return await real_build(*a, **k)
    monkeypatch.setattr(svc, "_build_overview", _counting)

    a = asyncio.ensure_future(svc.get_overview("ORCL", "3M", "1day", False))
    b = asyncio.ensure_future(svc.get_overview("ORCL", "3M", "1day", False))
    other = asyncio.ensure_future(svc.get_overview("ORCL", "1Y", "1day", False))
    await asyncio.sleep(0.05)
    release.set()
    ra, rb, _ = await asyncio.gather(a, b, other)
    assert ra is rb
    assert builds == ["ORCL", "ORCL"], "one build per key (3M shared, 1Y its own)"
    assert _key() not in sos._overview_inflight


@pytest.mark.asyncio
async def test_a_failed_build_reaches_every_waiter_and_frees_the_slot(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc)
    release = asyncio.Event()

    async def _fails(*a, **k):
        await release.wait()
        raise RuntimeError("build failed")
    monkeypatch.setattr(svc, "_build_overview", _fails)
    a = asyncio.ensure_future(svc.get_overview("ORCL", "3M", "1day", False))
    b = asyncio.ensure_future(svc.get_overview("ORCL", "3M", "1day", False))
    await asyncio.sleep(0.02)
    release.set()
    results = await asyncio.gather(a, b, return_exceptions=True)
    assert all(isinstance(r, RuntimeError) for r in results)
    assert _key() not in sos._overview_inflight
    assert sos._cache_get(_key(), ttl=sos._VOLATILE_TTL) is None


@pytest.mark.asyncio
async def test_a_slot_left_by_another_loop_is_not_joined(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc)
    other_loop = asyncio.new_event_loop()
    try:
        stale = other_loop.create_future()
        monkeypatch.setitem(sos._overview_inflight, _key(), stale)
        resp = await asyncio.wait_for(svc.get_overview("ORCL", "3M", "1day", False), 3)
        assert resp.current_price == 300.0
    finally:
        other_loop.close()


@pytest.mark.asyncio
async def test_a_raising_snapshot_leg_is_reported_and_never_cached(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc)

    class _Boom:
        async def get_health_snapshot(self, ticker):
            raise RuntimeError("health down")
    monkeypatch.setattr(
        "app.services.health_snapshot_service.get_health_snapshot_service", lambda: _Boom()
    )
    resp = await svc.get_overview("ORCL", "3M", "1day", False)
    assert resp.incomplete_sections == ["health"]
    assert sos._cache_get(_key(), ttl=sos._VOLATILE_TTL) is None


@pytest.mark.asyncio
async def test_a_clean_build_is_cached_with_no_incomplete_sections(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc)
    resp = await svc.get_overview("ORCL", "3M", "1day", False)
    assert resp.incomplete_sections is None
    assert sos._cache_get(_key(), ttl=sos._VOLATILE_TTL) is resp


@pytest.mark.asyncio
async def test_an_unavailable_estimate_is_reported_and_never_cached(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc)
    real = svc._build_full_response

    def _with_unavailable(*a, **k):
        resp = real(*a, **k)

        class _Snap:
            caydex_estimate_unavailable = True
            caydex_estimate = None
        resp.snapshots = list(resp.snapshots or [])
        object.__setattr__(resp, "snapshots", resp.snapshots)
        resp.__dict__["snapshots"] = resp.snapshots + [_Snap()]
        return resp
    monkeypatch.setattr(svc, "_build_full_response", _with_unavailable)
    resp = await svc.get_overview("ORCL", "3M", "1day", False)
    assert resp.incomplete_sections == ["fair_value_estimate"]
    assert sos._cache_get(_key(), ttl=sos._VOLATILE_TTL) is None


@pytest.mark.asyncio
async def test_a_slow_short_interest_read_is_bounded(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc)
    monkeypatch.setattr(sos, "_OVERVIEW_SHORT_WAIT", 0.05)
    release = asyncio.Event()

    async def _slow(ticker):
        await release.wait()
        return {"shortInterest": 1}
    monkeypatch.setattr("app.integrations.finra_short_interest.get_short_interest", _slow)
    resp = await asyncio.wait_for(svc.get_overview("ORCL", "3M", "1day", False), 2)
    assert resp.incomplete_sections == ["short_interest"]
    assert sos._cache_get(_key(), ttl=sos._VOLATILE_TTL) is None
    release.set()
    await asyncio.sleep(0.02)


# ── Review fixes (2026-12-03): a card its own service refused to persist ──────
# Findings 4/9/7: the overview read only "did the leg raise", so a degraded snapshot, a
# stale-served ownership card or an uncached fundamentals bundle came back with
# `incomplete_sections` None — kept 120 s on the server and persisted on the device.

_SNAPSHOT_LEGS = [
    ("profitability", "profitability_snapshot_service", "get_profitability_snapshot_service",
     "get_profitability_snapshot"),
    ("growth", "growth_snapshot_service", "get_growth_snapshot_service", "get_growth_snapshot"),
    ("valuation", "valuation_snapshot_service", "get_valuation_snapshot_service",
     "get_valuation_snapshot"),
    ("health", "health_snapshot_service", "get_health_snapshot_service", "get_health_snapshot"),
    ("ownership", "ownership_snapshot_service", "get_ownership_snapshot_service",
     "get_ownership_snapshot"),
]


def _status_double(getter, status, asked=None):
    class _Svc:
        async def _plain(self, ticker, **kw):
            raise AssertionError("the overview must ask for the status")

        async def _with_status(self, ticker, **kw):
            if asked is not None:
                asked.append(kw)
            return None, status
    setattr(_Svc, getter, _Svc._plain)
    setattr(_Svc, f"{getter}_with_status", _Svc._with_status)
    return _Svc()


@pytest.mark.asyncio
@pytest.mark.parametrize("leg,module,factory,getter", _SNAPSHOT_LEGS)
async def test_a_degraded_snapshot_card_marks_the_overview_incomplete(
    monkeypatch, leg, module, factory, getter
):
    svc = _service()
    _priced(monkeypatch, svc)
    monkeypatch.setattr(f"app.services.{module}.{factory}",
                        lambda: _status_double(getter, ["income"]))
    resp = await svc.get_overview("ORCL", "3M", "1day", False)
    assert resp.incomplete_sections == [leg]
    assert sos._cache_get(_key(), ttl=sos._VOLATILE_TTL) is None


@pytest.mark.asyncio
async def test_a_stale_ownership_card_marks_the_overview_incomplete(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc)
    asked = []
    monkeypatch.setattr(
        "app.services.ownership_snapshot_service.get_ownership_snapshot_service",
        lambda: _status_double("get_ownership_snapshot", ["stale_row"], asked),
    )
    resp = await svc.get_overview("ORCL", "3M", "1day", False)
    assert asked == [{"allow_stale": True}]
    assert resp.incomplete_sections == ["ownership"]
    assert sos._cache_get(_key(), ttl=sos._VOLATILE_TTL) is None


@pytest.mark.asyncio
async def test_a_funds_permanent_no_values_card_keeps_the_overview_cacheable(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc)
    monkeypatch.setattr(
        "app.services.profitability_snapshot_service.get_profitability_snapshot_service",
        lambda: _status_double("get_profitability_snapshot", ["no_values"]),
    )
    resp = await svc.get_overview("ORCL", "3M", "1day", False)
    assert resp.incomplete_sections is None
    assert sos._cache_get(_key(), ttl=sos._VOLATILE_TTL) is resp


@pytest.mark.asyncio
async def test_an_unreadable_snapshot_status_fails_closed(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc)
    monkeypatch.setattr(
        "app.services.health_snapshot_service.get_health_snapshot_service",
        lambda: _status_double("get_health_snapshot", None),
    )
    resp = await svc.get_overview("ORCL", "3M", "1day", False)
    assert resp.incomplete_sections == ["health"]


@pytest.mark.asyncio
async def test_an_uncached_fundamentals_bundle_marks_the_overview_incomplete(monkeypatch):
    svc = _service()
    _priced(monkeypatch, svc, fundamentals={
        "profile": {"companyName": "Oracle"}, sos._FUNDAMENTALS_MISSING_KEY: ["key_metrics"],
    })
    resp = await svc.get_overview("ORCL", "3M", "1day", False)
    assert resp.incomplete_sections == ["fundamentals"]
    assert sos._cache_get(_key(), ttl=sos._VOLATILE_TTL) is None


@pytest.mark.asyncio
async def test_only_the_uncached_bundle_carries_the_missing_marker(monkeypatch):
    svc = _service()
    monkeypatch.setattr(svc, "_check_fundamentals_db", lambda t: None)
    monkeypatch.setattr(svc, "_upsert_fundamentals_db", lambda t, d: None)
    bundles = {"bad": None}

    async def _fetch(ticker):
        b = _usable_bundle()
        if bundles["bad"]:
            b["stock_historical"] = []
        return b
    monkeypatch.setattr(svc, "_fetch_fundamentals", _fetch)
    good = await svc._get_fundamentals("ORCL")
    assert sos._FUNDAMENTALS_MISSING_KEY not in good
    sos._cache.clear()
    bundles["bad"] = True
    bad = await svc._get_fundamentals("MSFT")
    assert bad[sos._FUNDAMENTALS_MISSING_KEY] == ["stock_historical"]
    await asyncio.sleep(0.05)


def test_the_five_snapshot_services_report_a_status():
    """`_snapshot_with_status` falls back to ``[]`` for a double without the entry point; the
    real five must have it, or a degraded card would read as clean again."""
    import importlib

    for _leg, module, _factory, getter in _SNAPSHOT_LEGS:
        m = importlib.import_module(f"app.services.{module}")
        cls = next(v for k, v in vars(m).items()
                   if isinstance(v, type) and k.endswith("SnapshotService"))
        assert callable(getattr(cls, f"{getter}_with_status", None)), (module, getter)
