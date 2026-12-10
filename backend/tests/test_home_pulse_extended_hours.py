"""Home Market Pulse: the pre-market / after-hours chip and gray tail (owner, 2026-12-10).

The ETF tiles carry the Assets rows' six ``extended_*`` fields, read through the Assets
reader (`tracking_service.get_extended_prints`, one shared cache) and measured by its rule
(`tracking_service.extended_fields`) from the tile's regular price. Pinned here:

  * a print reaches its tile — move from the tile's price, session, tail — and no other tile;
  * the crypto tile is never asked; the reader is given the five ETFs and New York's clock;
  * in the regular session the leg makes no FMP call at all;
  * a failed or slow read costs the CHIP, never a tile (the degraded-TTL gate counts tiles);
  * a chip only beside a MEASURED day change; junk sessions / non-finite prints → nothing;
  * nothing non-finite ever reaches the wire (Starlette renders with allow_nan=False).
"""
from __future__ import annotations

import asyncio
import math
import time
from datetime import datetime
from typing import Any, Dict, List

import pytest

from app.schemas.home_dashboard import MarketPulseItemResponse
from app.services import home_dashboard_service as hds
from app.services import tracking_service as ts
from app.utils.market_hours import ET

from test_home_dashboard_schema_parity import _fresh_service

_AFTER_HOURS = datetime(2026, 12, 9, 17, 30, tzinfo=ET)
_PRE_MARKET = datetime(2026, 12, 10, 7, 0, tzinfo=ET)
_REGULAR = datetime(2026, 12, 10, 11, 0, tzinfo=ET)

_EXT_KEYS = (
    "extended_price", "extended_change_percent", "extended_session",
    "extended_sparkline", "extended_regular_share", "extended_span_to",
)
_TAIL = {"closes": [101.5, 101.8, 102.01], "regular_share": 0.619, "span_to": 0.81}


def _assert_no_extended(tile: MarketPulseItemResponse) -> None:
    assert tile.extended_price is None
    assert tile.extended_change_percent is None
    assert tile.extended_session is None
    assert tile.extended_sparkline == []
    assert tile.extended_regular_share is None
    assert tile.extended_span_to is None


def _live_extended_leg(svc: hds.HomeDashboardService) -> None:
    """`_fresh_service` stubs the leg out (its tests pin call counts); put the real one back.

    The Bitcoin tile is stubbed too: `_build_pulse` builds it in the same gather, and its
    real path is CoinGecko (blocked by the hermetic guard). A canned tile keeps the strip
    complete, so "no tile lost" is asserted against all six, and lets us check the crypto
    tile never carries a chip."""
    del svc._pulse_extended_map

    async def _btc_tile() -> MarketPulseItemResponse:
        return MarketPulseItemResponse(symbol="BTCUSD", name="Bitcoin", type="crypto",
                                       price=97_000.0, change_percent=1.2, spark=[])

    svc._get_crypto_pulse_tile = _btc_tile  # type: ignore[method-assign]


# ── 1. A print reaches its own tile, measured from the tile's price ────────────────────

@pytest.mark.asyncio
async def test_an_after_hours_print_reaches_its_tile_with_the_tail(monkeypatch):
    svc, _fake = _fresh_service()
    _live_extended_leg(svc)
    seen: Dict[str, Any] = {}

    async def _prints(fmp, tickers, asset_types=None, *, now=None):
        seen.update(tickers=list(tickers), asset_types=dict(asset_types or {}), now=now)
        # The fake quotes every ETF at 101.0: 102.01 is +1.00%.
        return {"SPY": {"price": 102.01, "session": "after_hours", "after_hours": dict(_TAIL)}}

    monkeypatch.setattr(hds, "get_extended_prints", _prints)
    monkeypatch.setattr(hds, "_pulse_now", lambda: _AFTER_HOURS)
    pulse = await svc._build_pulse()

    by_symbol = {t.symbol: t for t in pulse}
    spy = by_symbol["SPY"]
    assert spy.extended_price == 102.01
    assert spy.extended_change_percent == 1.0
    assert spy.extended_session == "after_hours"
    assert spy.extended_sparkline and all(math.isfinite(v) for v in spy.extended_sparkline)
    assert spy.extended_regular_share == 0.619
    assert spy.extended_span_to == 0.81
    for sym, tile in by_symbol.items():
        if sym != "SPY":
            _assert_no_extended(tile)
    # The five ETFs only — never the 24/7 crypto tile — as ETFs, on New York's clock.
    assert seen["tickers"] == [c["symbol"] for c in hds._PULSE_SYMBOLS]
    assert "BTCUSD" not in seen["tickers"]
    assert set(seen["asset_types"].values()) == {"etf"}
    assert seen["now"] == _AFTER_HOURS
    # Every tile is still there: the chip never changes the strip's completeness.
    assert hds._equity_tile_count(pulse) == len(hds._PULSE_SYMBOLS)


@pytest.mark.asyncio
async def test_a_pre_market_print_keeps_the_last_sessions_tail(monkeypatch):
    svc, _fake = _fresh_service()
    _live_extended_leg(svc)

    async def _prints(fmp, tickers, asset_types=None, *, now=None):
        return {"DIA": {"price": 100.0, "session": "pre_market", "after_hours": dict(_TAIL)}}

    monkeypatch.setattr(hds, "get_extended_prints", _prints)
    monkeypatch.setattr(hds, "_pulse_now", lambda: _PRE_MARKET)
    dia = next(t for t in await svc._build_pulse() if t.symbol == "DIA")
    assert dia.extended_session == "pre_market"
    assert dia.extended_change_percent == pytest.approx(-0.99, abs=1e-9)
    assert dia.extended_sparkline and dia.extended_span_to == 0.81


# ── 2. The regular session costs nothing ──────────────────────────────────────────────

class _CountingFMP:
    def __init__(self) -> None:
        self.calls = 0

    async def get_intraday_prices(self, *args: Any, **kwargs: Any) -> List[Dict[str, Any]]:
        self.calls += 1
        return []


@pytest.mark.asyncio
async def test_the_regular_session_makes_no_extended_call(monkeypatch):
    svc, _fake = _fresh_service()
    _live_extended_leg(svc)
    counting = _CountingFMP()
    svc.fmp = counting  # type: ignore[assignment]
    ts._extended_cache.clear()
    monkeypatch.setattr(hds, "_pulse_now", lambda: _REGULAR)
    assert await svc._pulse_extended_map() == {}
    assert counting.calls == 0


@pytest.mark.asyncio
async def test_the_pulse_shares_the_assets_cache(monkeypatch):
    """A print the Assets tab already read for this session is a cache hit here: no call."""
    svc, _fake = _fresh_service()
    _live_extended_leg(svc)
    counting = _CountingFMP()
    svc.fmp = counting  # type: ignore[assignment]
    ts._extended_cache.clear()
    tag = f"{ts.last_regular_session(_AFTER_HOURS).isoformat()}:{ts.session_phase(_AFTER_HOURS)}"
    for cfg in hds._PULSE_SYMBOLS:
        ts._extended_cache_set(cfg["symbol"], tag, None)
    ts._extended_cache_set("SPY", tag, {"price": 102.01, "session": "after_hours"})
    monkeypatch.setattr(hds, "_pulse_now", lambda: _AFTER_HOURS)
    try:
        out = await svc._pulse_extended_map()
    finally:
        ts._extended_cache.clear()
    assert counting.calls == 0
    assert set(out) == {"SPY"}


# ── 3. A failed or slow read costs the chip, never a tile ─────────────────────────────

@pytest.mark.asyncio
async def test_a_failed_read_ships_every_tile_without_a_chip(monkeypatch, caplog):
    svc, _fake = _fresh_service()
    _live_extended_leg(svc)

    async def _boom(*args: Any, **kwargs: Any):
        raise RuntimeError("fmp down")

    monkeypatch.setattr(hds, "get_extended_prints", _boom)
    monkeypatch.setattr(hds, "_pulse_now", lambda: _AFTER_HOURS)
    pulse = await svc._build_pulse()
    assert len(pulse) == hds._EXPECTED_PULSE_TILES
    for tile in pulse:
        _assert_no_extended(tile)
    assert "[HomePulse] extended-hours read failed" in caplog.text


@pytest.mark.asyncio
async def test_a_slow_read_is_cut_off_and_never_holds_the_strip(monkeypatch):
    svc, _fake = _fresh_service()
    _live_extended_leg(svc)

    async def _slow(*args: Any, **kwargs: Any):
        await asyncio.sleep(5)
        return {"SPY": {"price": 102.01, "session": "after_hours"}}

    monkeypatch.setattr(hds, "get_extended_prints", _slow)
    monkeypatch.setattr(hds, "_PULSE_EXTENDED_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(hds, "_pulse_now", lambda: _AFTER_HOURS)
    started = time.monotonic()
    pulse = await svc._build_pulse()
    assert time.monotonic() - started < 2
    assert len(pulse) == hds._EXPECTED_PULSE_TILES
    for tile in pulse:
        _assert_no_extended(tile)


def test_the_extended_ceiling_sits_inside_the_pulse_guard():
    assert 0 < hds._PULSE_EXTENDED_TIMEOUT_SECONDS < hds._PULSE_BUILD_TIMEOUT_SECONDS


# ── 4. One tile: when a chip may ship ──────────────────────────────────────────────────

_CFG = {"symbol": "SPY", "name": "S&P 500 ETF", "type": "etf"}
_SPARK = ([100.0, 100.5, 101.0], 0.0, 1.0)


async def _tile(quote: Dict[str, Any], extended: Any) -> MarketPulseItemResponse:
    svc, _fake = _fresh_service()
    tile = await svc._fetch_pulse_item(dict(_CFG), quote, spark=_SPARK, extended=extended)
    assert tile is not None
    # Never a NaN / Infinity on the wire.
    tile.model_dump_json()
    for key in _EXT_KEYS:
        value = getattr(tile, key)
        values = value if isinstance(value, list) else [value]
        assert all(v is None or not isinstance(v, float) or math.isfinite(v) for v in values)
    return tile


_QUOTE = {"price": 101.0, "changesPercentage": 0.45, "previousClose": 100.55}


@pytest.mark.asyncio
async def test_no_chip_beside_an_unknown_day_change():
    quote = {"price": 101.0, "previousClose": 100.55}   # no change field at all
    tile = await _tile(quote, {"price": 102.0, "session": "after_hours", "after_hours": dict(_TAIL)})
    assert tile.change_known is False
    _assert_no_extended(tile)


@pytest.mark.asyncio
@pytest.mark.parametrize("extended", [
    None,
    {},
    "not a dict",
    {"price": float("nan"), "session": "after_hours"},
    {"price": float("inf"), "session": "after_hours"},
    {"price": 0, "session": "after_hours"},
    {"price": -3.0, "session": "after_hours"},
    {"price": 102.0, "session": None},
    {"price": 102.0, "session": "regular"},
    {"session": "after_hours"},
], ids=["none", "empty", "wrong-type", "nan", "inf", "zero", "negative",
        "no-session", "junk-session", "no-price"])
async def test_a_malformed_print_ships_no_chip(extended):
    _assert_no_extended(await _tile(dict(_QUOTE), extended))


@pytest.mark.asyncio
async def test_a_flat_print_is_a_positive_zero():
    tile = await _tile(dict(_QUOTE), {"price": 101.0, "session": "after_hours"})
    assert tile.extended_change_percent == 0.0
    assert math.copysign(1.0, tile.extended_change_percent) == 1.0


@pytest.mark.asyncio
async def test_a_chip_without_a_drawable_tail_ships_the_chip_alone():
    bad_tail = {"closes": [101.0], "regular_share": 0.9, "span_to": 0.5}   # share >= span_to
    tile = await _tile(dict(_QUOTE), {"price": 102.0, "session": "after_hours",
                                      "after_hours": bad_tail})
    assert tile.extended_session == "after_hours"
    assert tile.extended_change_percent == pytest.approx(0.99, abs=1e-9)
    assert tile.extended_sparkline == []
    assert tile.extended_regular_share is None and tile.extended_span_to is None


@pytest.mark.asyncio
async def test_a_tail_needs_a_session_line_to_hang_off():
    svc, _fake = _fresh_service()
    tile = await svc._fetch_pulse_item(
        dict(_CFG), dict(_QUOTE), spark=([], 0.0, 1.0),
        extended={"price": 102.0, "session": "after_hours", "after_hours": dict(_TAIL)},
    )
    assert tile is not None
    assert tile.extended_session == "after_hours"       # the chip still ships
    assert tile.extended_sparkline == []                 # but no tail with no line


def test_the_six_fields_default_to_nothing():
    item = MarketPulseItemResponse(symbol="SPY", name="S&P 500 ETF", type="etf",
                                   price=1.0, change_percent=0.0, spark=[])
    _assert_no_extended(item)
    dumped = item.model_dump()
    assert dumped["extended_sparkline"] == []
    # The four listing keys stay LAST (test_listing_status_fields_parity).
    assert list(dumped)[-4:] == ["listing_status", "delisted_date", "delisted_exchange",
                                 "last_trade_date"]
