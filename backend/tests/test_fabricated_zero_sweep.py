"""Five more "an unknown number is None, never 0.0" sites, found by the 2026-09-11 sweep.

`price_service` (Phase 1) hands consumers PRESENT keys holding `None` when a price or a
day change is genuinely unknown — that is the whole point of invariant 1 there. Four
consumers were still folding that None into a published number, and one twin raised the
wrong exception class:

  * Home Skeptical Money — `price_f = _finite_float(q.get("price")) or 0.0` published a
    `$0.00` row for a halted / just-listed name that cleared the market-cap floor.
  * Legacy `/home/feed` market cards — `float(quote.get("price") or 0)` → a `$0.00 0.00%`
    card. That route was removed on 2026-11-05, so the guard now covers the live Market
    Pulse tiles (a good price with an unknown change: `test_market_pulse_change_known.py`).
  * `market_movers_service.get_universe` — a Supabase blip on the close map was cached
    as an all-None universe for the full TTL (a cached failure byte-identical to "the
    snapshot table is empty"), and `_select_all_closes` paginated with `.range()` and
    no ORDER BY, so a sweep overlapping the hourly upsert could skip or repeat symbols.
  * `commodity_service.get_commodity_core` — a price-less core raised a bare ValueError,
    classified REPORT_GENERATION_FAILED (502, "we broke"), while the index twin had
    already been moved to `FMPUnavailableException`.

Hermetic: every upstream is a stub.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List

import pytest

from app.utils.market_hours import session_trading_date

import app.services.home_dashboard_service as hd
import app.services.market_movers_service as mm
from app.api.error_response import ErrorCode, classify_exception
from app.integrations.fmp import FMPUnavailableException

# A close-map row is a valid denominator only while it is CURRENT (`_snapshot_is_current`),
# so the fixture must carry the live session's date — a literal went stale within a week
# and made the "outage retried" assertion fail on the denominator's age, not the retry.
_LATEST_SESSION = session_trading_date().isoformat()
from app.services.market_movers_service import MarketMoversService


# ── Skeptical Money ──────────────────────────────────────────────────────────

class _PS:
    def __init__(self, rows: List[Dict[str, Any]]):
        self.rows = rows

    async def get_quotes_list(self, symbols):
        return [r for r in self.rows if r["symbol"] in symbols]


class _NoSplits:
    """The corporate-actions seam (`corporate_actions_source`): no split since the settlement.
    Unset, `_without_split_since_settlement` read two real price series per shown name."""

    def __init__(self):
        self.asked: List[str] = []

    async def get_split_rows(self, symbol, from_date=None, to_date=None):
        self.asked.append(symbol)
        return []


def _shorts_service(monkeypatch) -> "hd.HomeDashboardService":
    from app.services import short_interest_basis as sib

    monkeypatch.setattr(sib, "_since_memo", {})       # no answer remembered from another test
    service = hd.HomeDashboardService()
    service.corporate_actions = _NoSplits()
    return service


def _short_universe_of(monkeypatch, symbols: List[str], quotes: List[Dict[str, Any]]):
    monkeypatch.setattr(hd, "_load_short_universe", lambda: list(symbols))

    async def _si(ticker):
        return {"shares_short": 1_000_000, "short_percent_of_float": 60.0,
                "settlement_date": "2026-09-10"}

    monkeypatch.setattr(hd, "get_short_interest", _si)
    monkeypatch.setattr(hd, "_short_data_is_fresh", lambda si: True)
    monkeypatch.setattr(hd, "price_source", lambda owner=None: _PS(quotes))

    async def _no_sparks(self, lists):
        return None

    monkeypatch.setattr(hd.HomeDashboardService, "_attach_rank1_sparks", _no_sparks)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_price", [None, 0, 0.0, -1.0, float("nan")])
async def test_a_heavily_shorted_name_without_a_real_price_is_not_published_at_zero(monkeypatch, bad_price):
    _short_universe_of(monkeypatch, ["WOLF"], [
        {"symbol": "WOLF", "name": "Wolfspeed", "price": bad_price,
         "marketCap": 4e8, "changesPercentage": -2.1},
    ])
    out = await _shorts_service(monkeypatch)._build_shorts()
    assert out is None or all(e.price > 0 for e in out.entries), out


@pytest.mark.asyncio
async def test_a_healthy_shorted_name_is_still_published(monkeypatch):
    """Anti-vacuity control for the test above."""
    _short_universe_of(monkeypatch, ["WOLF"], [
        {"symbol": "WOLF", "name": "Wolfspeed", "price": 7.25,
         "marketCap": 4e8, "changesPercentage": -2.1},
    ])
    service = _shorts_service(monkeypatch)
    out = await service._build_shorts()
    assert out is not None and [e.symbol for e in out.entries] == ["WOLF"]
    assert out.entries[0].price == 7.25
    assert service.corporate_actions.asked == ["WOLF"], "the split check ran on the stub"


# ── Market Pulse tiles ───────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("quote", [
    {"symbol": "SPY", "price": None, "changesPercentage": None},
    {"symbol": "SPY", "price": None, "changesPercentage": 1.0},
    {"symbol": "SPY", "price": 0.0, "changesPercentage": 1.0},
    {"symbol": "SPY", "price": -1.0, "changesPercentage": 1.0},
])
async def test_a_pulse_tile_with_an_unknown_price_is_dropped_not_zeroed(quote):
    # `spark` is passed in, so the builder touches neither service state nor the network.
    svc = hd.HomeDashboardService.__new__(hd.HomeDashboardService)
    cfg = {"name": "S&P 500 ETF", "type": "etf", "symbol": "SPY"}
    assert await svc._fetch_pulse_item(cfg, quote, spark=([], 0.0, 1.0)) is None

    # CONTROL, in the same test so it cannot drift away from it: with a healthy quote the
    # SAME call DOES build the tile. If this stops holding, the drop above proves nothing.
    tile = await svc._fetch_pulse_item(
        cfg, {"symbol": "SPY", "price": 651.2, "changesPercentage": 0.8}, spark=([], 0.0, 1.0),
    )
    assert tile is not None and tile.price == 651.2


# ── market movers: a close-map outage is served once, not cached ─────────────

def _screener(symbol: str, price: float) -> Dict[str, Any]:
    return {"symbol": symbol, "companyName": f"{symbol} Inc.", "price": price,
            "marketCap": 5e9, "volume": 1e6, "avgVolume": 5e5, "sector": "Technology",
            "industry": "Semiconductors", "exchangeShortName": "NASDAQ",
            "isEtf": False, "isFund": False}


@pytest.mark.asyncio
async def test_a_close_map_outage_is_not_cached_for_the_ttl(monkeypatch):
    mm._cache.clear()

    class _PS:
        async def _get_universe(self):
            return {"AAPL": _screener("AAPL", 100.0)}

    monkeypatch.setattr(mm, "price_source", lambda owner=None: _PS())
    calls = {"n": 0}

    def _closes():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("supabase 520")
        return {"AAPL": {"symbol": "AAPL", "close": 95.0, "previous_close": 90.0,
                         "trade_date": _LATEST_SESSION}}

    monkeypatch.setattr(MarketMoversService, "_select_all_closes", staticmethod(_closes))
    svc = MarketMoversService()
    first = await svc.get_universe()
    assert first["AAPL"]["changePercentage"] is None          # degraded once, honestly
    # Inside the short degraded window the failing full-table read is NOT re-run — a
    # herd guard, so an outage costs one paged select per window, not one per request.
    held = await svc.get_universe()
    assert calls["n"] == 1 and held["AAPL"]["changePercentage"] is None
    t0 = time.time()
    monkeypatch.setattr(mm.time, "time", lambda: t0 + mm._DEGRADED_UNIVERSE_TTL + 1)
    second = await svc.get_universe()
    assert calls["n"] == 2, "the outage was cached past its window — the close map was never retried"
    # The stored close IS the current session's (`_LATEST_SESSION`), so no later session
    # exists and the base is the close before it, whatever the price reads.
    assert second["AAPL"]["changePercentage"] == pytest.approx((100.0 / 90.0 - 1) * 100)
    mm._cache.clear()


def test_the_degraded_window_is_much_shorter_than_the_healthy_ttl():
    assert mm._DEGRADED_UNIVERSE_TTL <= mm._UNIVERSE_TTL / 2


@pytest.mark.asyncio
async def test_a_healthy_universe_is_still_memoised(monkeypatch):
    """Anti-vacuity: the fix must not turn every call into a Supabase sweep."""
    mm._cache.clear()

    class _PS:
        async def _get_universe(self):
            return {"AAPL": _screener("AAPL", 100.0)}

    monkeypatch.setattr(mm, "price_source", lambda owner=None: _PS())
    calls = {"n": 0}

    def _closes():
        calls["n"] += 1
        return {"AAPL": {"symbol": "AAPL", "close": 95.0, "previous_close": 90.0,
                         "trade_date": _LATEST_SESSION}}

    monkeypatch.setattr(MarketMoversService, "_select_all_closes", staticmethod(_closes))
    svc = MarketMoversService()
    await svc.get_universe()
    await svc.get_universe()
    assert calls["n"] == 1
    mm._cache.clear()


def test_the_close_sweep_orders_its_pages(monkeypatch):
    seen: List[str] = []

    class _Q:
        def __init__(self):
            self._ordered = False

        def select(self, *_a, **_k):        # `count=` / `head=` for the exact count
            return self

        def order(self, col, **_k):
            seen.append(f"order:{col}")
            return self

        def range(self, a, b):
            seen.append("range")
            return self

        def execute(self):
            return type("R", (), {"data": [], "count": 0})()

    class _SB:
        def table(self, _name):
            return _Q()

    monkeypatch.setattr(mm, "get_supabase", lambda: _SB())
    MarketMoversService._select_all_closes()
    assert seen[:2] == ["order:symbol", "range"], seen


# ── commodity core raises the typed exception like its index twin ────────────

@pytest.mark.asyncio
async def test_a_priceless_commodity_core_raises_the_upstream_exception_not_valueerror(monkeypatch):
    from app.services import commodity_service as cs

    svc = cs.CommodityService()

    async def _quote(self, fmp_symbol):
        return {"symbol": fmp_symbol, "price": None}

    async def _chart(self, *a, **k):
        return []

    monkeypatch.setattr(cs.CommodityService, "_get_quote", _quote)
    monkeypatch.setattr(cs.CommodityService, "_get_chart", _chart)
    with pytest.raises(FMPUnavailableException) as info:
        await svc.get_commodity_core("GC", chart_range="1D")
    assert not isinstance(info.value, ValueError)
    code, _ = classify_exception(info.value)
    assert code is ErrorCode.FMP_UNAVAILABLE
