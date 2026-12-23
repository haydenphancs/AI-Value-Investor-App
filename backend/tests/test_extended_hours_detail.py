"""The detail screens' pre-market / after-hours line and 1D gray tail (owner, 2026-12-08).

  * `chart_helper.after_hours_bars` — the LAST regular session's own after-hours bars, real
    rows at their own times, half-day aware, never a later day's pre-market;
  * `chart_helper.latest_extended_bar` — the print with its stamp, the same scan as the
    Assets chip (`latest_extended_print` keeps its shape);
  * `chart_helper.aggregate_intraday` — 5-minute rows folded onto the clock;
  * `ExtendedHoursService.get` — no read in the regular session or for a symbol with no
    extended session, a session-tagged cache, a failure that RAISES and is never cached,
    concurrent callers sharing one read, every interval served by one read;
  * the four routes — the proxy / fund each screen shows, FRED and unprofiled symbols
    answering empty without a read, typed error bodies;
  * the response schema iOS decodes.

No network: every FMP client is an inline fake and every clock is injected.
"""
from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

import app.services.extended_hours_service as ehs
from app.api.v1.endpoints import commodities as commodities_ep
from app.api.v1.endpoints import etfs as etfs_ep
from app.api.v1.endpoints import indices as indices_ep
from app.api.v1.endpoints import stocks as stocks_ep
from app.integrations.fmp import FMPRateLimitException, FMPUnavailableException
from app.schemas.extended_hours import ExtendedHoursResponse
from app.services.chart_helper import (
    INTRADAY_INTERVAL_MINUTES,
    after_hours_bars,
    aggregate_intraday,
    latest_extended_bar,
    latest_extended_print,
)
from app.services.extended_hours_service import ExtendedHoursService
from app.utils.market_hours import ET


def _at(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=ET)


def _bars(day: str, *points: tuple) -> List[Dict[str, Any]]:
    return [{"date": f"{day} {hhmm}:00", "close": close} for hhmm, close in points]


def _ohlc(stamp: str, o, h, l, c, v) -> Dict[str, Any]:
    return {"date": stamp, "open": o, "high": h, "low": l, "close": c, "volume": v}


# ── 1. after_hours_bars ──────────────────────────────────────────────────────


def test_the_tail_is_the_sessions_own_after_hours_rows_at_their_own_times():
    bars = [
        _ohlc("2026-10-29 15:55:00", 100, 101, 99, 100.5, 10),
        _ohlc("2026-10-29 16:00:00", 100.5, 101, 100, 100.8, 5),
        _ohlc("2026-10-29 16:10:00", 100.8, 101.2, 100.7, 101.0, 3),
        _ohlc("2026-10-29 19:55:00", 101, 101.5, 100.9, 101.4, 1),
    ]
    out = after_hours_bars(bars)
    assert out["session_date"] == "2026-10-29"
    # A thin tape stays thin: no forward-filled 16:05 slot (it never traded).
    assert [b["date"][11:16] for b in out["bars"]] == ["16:00", "16:10", "19:55"]
    assert out["bars"][0] == _ohlc("2026-10-29 16:00:00", 100.5, 101, 100, 100.8, 5)


def test_the_tail_ends_before_the_after_hours_close_like_the_print():
    bars = _bars("2026-10-29", ("15:55", 100.0), ("19:55", 101.0), ("20:00", 105.0))
    out = after_hours_bars(bars)
    assert [b["date"][11:16] for b in out["bars"]] == ["19:55"]
    # The chip names the same last bar: never a 20:00 price the tail does not draw.
    assert latest_extended_print(bars) == {"price": 101.0, "session": "after_hours"}


def test_a_half_day_tail_runs_from_13_00_to_17_00():
    # 2026-11-27 (the day after Thanksgiving) closes at 13:00.
    bars = _bars("2026-11-27", ("12:55", 100.0), ("13:00", 100.5), ("16:55", 101.0),
                 ("17:00", 102.0))
    out = after_hours_bars(bars)
    assert [b["date"][11:16] for b in out["bars"]] == ["13:00", "16:55"]


def test_before_the_open_the_tail_is_still_yesterdays_after_hours():
    bars = (_bars("2026-10-29", ("15:55", 100.0), ("17:00", 101.0))
            + _bars("2026-10-30", ("04:00", 103.0), ("08:00", 104.0)))
    out = after_hours_bars(bars)
    assert out["session_date"] == "2026-10-29"
    assert [b["date"] for b in out["bars"]] == ["2026-10-29 17:00:00"]
    # …while the print is today's pre-market, named by its own stamp.
    assert latest_extended_bar(bars) == {
        "price": 104.0, "session": "pre_market", "date": "2026-10-30 08:00:00",
    }


def test_a_halted_stock_draws_nothing_gray_over_market_hours():
    """Last regular bar 14:30 (halted): the tail starts at the BELL, never at 14:35."""
    bars = _bars("2026-10-29", ("14:30", 100.0), ("16:30", 99.0))
    assert [b["date"][11:16] for b in after_hours_bars(bars)["bars"]] == ["16:30"]


@pytest.mark.parametrize(
    "bars",
    [
        None,
        "nope",
        [],
        _bars("2026-10-29", ("17:00", 101.0)),                    # nothing regular to hang it on
        _bars("2026-10-29", ("09:30", 100.0), ("15:55", 101.0)),  # nothing traded after the bell
        _bars("2026-10-29", ("15:55", 101.0)) + _bars("2026-10-30", ("05:00", 102.0)),  # only pre-market
    ],
)
def test_no_tail(bars):
    assert after_hours_bars(bars) is None


def test_unusable_rows_are_skipped_and_bad_numbers_never_reach_the_wire():
    bars = [
        {"date": "2026-10-29 15:55:00", "close": 100.0},
        "junk",
        {"date": None, "close": 9.0},
        {"date": "2026-10-29 16:05:00", "close": float("nan")},
        {"date": "2026-10-29 16:10:00", "close": -3.0},
        {"date": "2026-10-29 16:15:00", "close": 101.0, "open": float("inf"),
         "high": 0, "low": float("nan"), "volume": -5},
        {"date": "2026-10-29 16:15:00", "close": 101.5},   # a duplicate stamp: one row, the later
    ]
    out = after_hours_bars(bars)
    assert out["bars"] == [{"date": "2026-10-29 16:15:00", "open": None, "high": None,
                            "low": None, "close": 101.5, "volume": None}]
    json.dumps(out, allow_nan=False)


def test_latest_extended_print_keeps_its_shape():
    bars = _bars("2026-10-29", ("15:55", 100.0), ("17:00", 101.0))
    assert latest_extended_print(bars) == {"price": 101.0, "session": "after_hours"}
    assert latest_extended_bar(bars)["date"] == "2026-10-29 17:00:00"
    assert latest_extended_bar([]) is None


# ── 2. aggregate_intraday ────────────────────────────────────────────────────


def test_buckets_sit_on_the_clock_and_start_at_the_bell():
    rows = [
        _ohlc("2026-10-29 16:00:00", 10, 11, 9.5, 10.5, 100),
        _ohlc("2026-10-29 16:05:00", 10.5, 12, 10.4, 11.0, 50),
        _ohlc("2026-10-29 16:10:00", 11.0, 11.2, 8.0, 9.0, None),
        _ohlc("2026-10-29 16:15:00", 9.0, 9.5, 8.8, 9.2, 7),
    ]
    out = aggregate_intraday(rows, 15)
    assert out == [
        _ohlc("2026-10-29 16:00:00", 10, 12, 8.0, 9.0, 150),
        _ohlc("2026-10-29 16:15:00", 9.0, 9.5, 8.8, 9.2, 7),
    ]
    hour = aggregate_intraday(rows, 60)
    assert hour == [_ohlc("2026-10-29 16:00:00", 10, 12, 8.0, 9.2, 157)]


def test_a_half_day_bell_is_a_bucket_start_too():
    rows = _bars("2026-11-27", ("13:00", 1.0), ("13:25", 2.0), ("13:30", 3.0))
    assert [r["date"][11:16] for r in aggregate_intraday(rows, 30)] == ["13:00", "13:30"]


def test_unknown_ohlc_stays_unknown_and_a_close_bounds_the_bar():
    rows = [
        {"date": "2026-10-29 16:00:00", "close": 10.0},
        {"date": "2026-10-29 16:05:00", "close": 12.0, "high": 11.0, "low": 9.0},
    ]
    (bucket,) = aggregate_intraday(rows, 15)
    assert bucket["open"] is None, "never borrowed from a later row"
    assert bucket["volume"] is None
    # A known high of 11 but a close of 12: the bar reached at least 12.
    assert bucket["high"] == 12.0 and bucket["low"] == 9.0
    (no_hl,) = aggregate_intraday([{"date": "2026-10-29 16:00:00", "close": 5.0}], 30)
    assert no_hl["high"] is None and no_hl["low"] is None


def test_unsorted_input_is_sorted_and_junk_is_skipped():
    rows = [
        {"date": "2026-10-29 16:20:00", "close": 3.0},
        {"date": "2026-10-29 16:00:00", "close": 1.0},
        {"date": "2026-10-29", "close": 99.0},        # a daily stamp has no minute
        {"date": None, "close": 1.0},
        "junk",
        {"date": "2026-10-29 16:05:00", "close": float("nan")},
    ]
    out = aggregate_intraday(rows, 15)
    assert [(r["date"][11:16], r["close"]) for r in out] == [("16:00", 1.0), ("16:15", 3.0)]


@pytest.mark.parametrize("minutes", [1, 5])
def test_five_minutes_or_finer_is_passed_through_as_copies(minutes):
    rows = [{"date": "2026-10-29 16:05:00", "close": 2.0},
            {"date": "2026-10-29 16:00:00", "close": 1.0}]
    out = aggregate_intraday(rows, minutes)
    assert [r["date"] for r in out] == ["2026-10-29 16:00:00", "2026-10-29 16:05:00"]
    out[0]["close"] = 99.0
    assert rows[1]["close"] == 1.0


@pytest.mark.parametrize("minutes", [0, -15])
def test_a_non_positive_bucket_is_a_loud_error(minutes):
    with pytest.raises(ValueError):
        aggregate_intraday([], minutes)


def test_aggregate_of_nothing_is_nothing():
    assert aggregate_intraday([], 15) == []


# ── 3. the service ───────────────────────────────────────────────────────────


class _RecordingFMP:
    """Records each `get_intraday_prices` call; answers ``rows`` (newest first, like FMP)."""

    def __init__(self, rows: Any = None, exc: Exception | None = None, gate: asyncio.Event | None = None):
        self.rows = rows if rows is not None else []
        self.exc = exc
        self.gate = gate
        self.calls: List[tuple] = []

    async def get_intraday_prices(self, ticker, **kwargs):
        self.calls.append((ticker, dict(kwargs)))
        if self.gate is not None:
            await self.gate.wait()
        if self.exc is not None:
            raise self.exc
        return list(reversed(self.rows))


_AFTER_HOURS = _at(2026, 10, 29, 17, 30)
_CLOSED = _at(2026, 10, 29, 20, 5)
_PRE_MARKET = _at(2026, 10, 30, 5, 0)
_REGULAR = _at(2026, 10, 29, 12, 0)

_SESSION = (
    _bars("2026-10-29", ("09:30", 100.0), ("15:55", 101.0))
    + [_ohlc("2026-10-29 16:00:00", 101.0, 101.4, 100.9, 101.2, 10),
       _ohlc("2026-10-29 16:05:00", 101.2, 101.3, 100.5, 100.6, 20),
       _ohlc("2026-10-29 17:00:00", 100.6, 102.6, 100.6, 102.5, 5)]
)


@pytest.fixture(autouse=True)
def _clean():
    ehs._cache.clear()
    ehs._inflight.clear()
    yield
    ehs._cache.clear()
    ehs._inflight.clear()


@pytest.fixture
def clock(monkeypatch):
    """The cache's monotonic clock only — patching `time.monotonic` would move the loop's."""
    value = [1_000.0]
    monkeypatch.setattr(ehs, "_time", SimpleNamespace(monotonic=lambda: value[0]))
    return value


@pytest.mark.asyncio
async def test_after_hours_answer(clock):
    fmp = _RecordingFMP(_SESSION)
    out = await ExtendedHoursService(fmp).get("crm", now=_AFTER_HOURS)
    assert out["symbol"] == "CRM"
    assert out["session"] == "after_hours"
    assert out["price"] == 102.5
    assert out["as_of"] == "2026-10-29 17:00:00"
    assert out["session_date"] == "2026-10-29"
    assert [b["date"][11:16] for b in out["after_hours_bars"]] == ["16:00", "16:05", "17:00"]
    (ticker, kwargs), = fmp.calls
    assert ticker == "CRM" and kwargs["extended"] is True and kwargs["interval"] == "5min"
    ExtendedHoursResponse.model_validate(out)
    json.dumps(out, allow_nan=False)


@pytest.mark.asyncio
async def test_pre_market_prints_today_and_keeps_yesterdays_tail(clock):
    rows = _SESSION + _bars("2026-10-30", ("04:00", 103.0), ("04:55", 103.5))
    out = await ExtendedHoursService(_RecordingFMP(rows)).get("CRM", now=_PRE_MARKET)
    assert (out["session"], out["price"]) == ("pre_market", 103.5)
    assert out["session_date"] == "2026-10-29"
    assert all(b["date"].startswith("2026-10-29") for b in out["after_hours_bars"])


@pytest.mark.asyncio
async def test_no_read_in_the_regular_session(clock):
    fmp = _RecordingFMP(_SESSION)
    out = await ExtendedHoursService(fmp).get("CRM", now=_REGULAR)
    assert out == ehs.empty_extended_hours("CRM", "5min")
    assert out["bar_interval"] == "5min"
    assert fmp.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("symbol,stored", [
    ("BTCUSD", None),       # a coin trades round the clock
    ("^GSPC", None),        # an index has no licensed bars (its screen reads the proxy)
    ("GCUSD", None),        # a commodity code is licence-blocked
    ("EURUSD", None),       # FX
    ("SOMETHING", "crypto"),
])
async def test_no_read_for_a_symbol_without_an_extended_session(clock, symbol, stored):
    fmp = _RecordingFMP(_SESSION)
    out = await ExtendedHoursService(fmp).get(symbol, stored_type=stored, now=_AFTER_HOURS)
    assert out["session"] is None and out["after_hours_bars"] == []
    assert fmp.calls == []


@pytest.mark.asyncio
async def test_the_cache_holds_within_a_phase_and_flips_at_each_boundary(clock):
    fmp = _RecordingFMP(_SESSION)
    svc = ExtendedHoursService(fmp)
    await svc.get("CRM", now=_AFTER_HOURS)
    await svc.get("CRM", now=_at(2026, 10, 29, 17, 45))
    assert len(fmp.calls) == 1
    await svc.get("CRM", now=_CLOSED)          # 20:00: closed phase, same session
    assert len(fmp.calls) == 2
    await svc.get("CRM", now=_PRE_MARKET)      # 04:00: pre-market
    assert len(fmp.calls) == 3


@pytest.mark.asyncio
async def test_the_ttl_is_60_s_live_and_15_min_closed(clock):
    fmp = _RecordingFMP(_SESSION)
    svc = ExtendedHoursService(fmp)
    await svc.get("CRM", now=_AFTER_HOURS)
    clock[0] += ehs.EXTENDED_HOURS_TTL + 1
    await svc.get("CRM", now=_AFTER_HOURS)
    assert len(fmp.calls) == 2
    await svc.get("CRM", now=_CLOSED)
    clock[0] += ehs.EXTENDED_HOURS_TTL + 1
    await svc.get("CRM", now=_CLOSED)
    assert len(fmp.calls) == 3
    clock[0] += ehs.EXTENDED_HOURS_CLOSED_TTL
    await svc.get("CRM", now=_CLOSED)
    assert len(fmp.calls) == 4


@pytest.mark.asyncio
async def test_the_tag_reads_new_yorks_clock_across_the_dst_switch(clock):
    """14:00 UTC on Mon 2026-11-02 is 09:00 EST — pre-market, not the regular session."""
    from datetime import timezone
    fmp = _RecordingFMP(_bars("2026-10-30", ("15:55", 1.0), ("16:30", 1.1)))
    out = await ExtendedHoursService(fmp).get(
        "CRM", now=datetime(2026, 11, 2, 14, 0, tzinfo=timezone.utc))
    assert len(fmp.calls) == 1
    assert out["session"] == "after_hours"   # Friday's print until Monday trades
    assert fmp.calls[0][1]["from_date"] == "2026-10-30"


@pytest.mark.asyncio
async def test_nothing_after_the_bell_is_a_cached_answer(clock):
    fmp = _RecordingFMP(_bars("2026-10-29", ("15:55", 101.0)))
    svc = ExtendedHoursService(fmp)
    assert (await svc.get("CRM", now=_AFTER_HOURS))["session"] is None
    assert (await svc.get("CRM", now=_AFTER_HOURS))["session"] is None
    assert len(fmp.calls) == 1


@pytest.mark.asyncio
async def test_a_failure_raises_and_is_never_cached(clock, caplog):
    fmp = _RecordingFMP(exc=FMPUnavailableException("FMP down"))
    svc = ExtendedHoursService(fmp)
    for _ in range(2):
        with pytest.raises(FMPUnavailableException):
            await svc.get("CRM", now=_AFTER_HOURS)
    assert len(fmp.calls) == 2
    assert ehs._cache == {} and ehs._inflight == {}
    assert any("read for CRM" in r.getMessage() and "not cached" in r.getMessage()
               for r in caplog.records)


@pytest.mark.asyncio
async def test_concurrent_callers_share_one_read_per_bar_size(clock, monkeypatch):
    # 5 minutes and every coarser interval share ONE 5-minute read; a 1-minute chart has its
    # own 1-minute read (2026-12-22: it used to get the 5-minute bars, which the app hid).
    monkeypatch.setattr(ehs.settings, "OVERNIGHT_SESSION_ENABLED", False)
    gate = asyncio.Event()
    fmp = _RecordingFMP(_SESSION, gate=gate)
    svc = ExtendedHoursService(fmp)
    tasks = [asyncio.create_task(svc.get("CRM", interval=iv, now=_AFTER_HOURS))
             for iv in ("1min", "5min", "15min", "30min", "1hour", "1min", "15min")]
    await asyncio.sleep(0)
    gate.set()
    results = await asyncio.gather(*tasks)
    assert sorted(c[1]["interval"] for c in fmp.calls) == ["1min", "5min"]
    assert [r["bar_interval"] for r in results] == [
        "1min", "5min", "15min", "30min", "1hour", "1min", "15min"]
    assert [len(r["after_hours_bars"]) for r in results[:5]] == [3, 3, 2, 2, 2]  # 16:00+16:05 | 17:00 on every coarser grid
    fifteen = results[2]["after_hours_bars"]
    assert fifteen[0] == _ohlc("2026-10-29 16:00:00", 101.0, 101.4, 100.5, 100.6, 30)
    assert {r["price"] for r in results} == {102.5}


@pytest.mark.asyncio
async def test_a_failed_leader_fails_its_joiners_without_hanging(clock):
    gate = asyncio.Event()
    fmp = _RecordingFMP(exc=FMPRateLimitException("429"), gate=gate)
    svc = ExtendedHoursService(fmp)
    tasks = [asyncio.create_task(svc.get("CRM", now=_AFTER_HOURS)) for _ in range(3)]
    await asyncio.sleep(0)
    gate.set()
    results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)
    assert all(isinstance(r, FMPRateLimitException) for r in results)
    assert len(fmp.calls) == 1


@pytest.mark.asyncio
async def test_a_cached_read_is_not_mutated_by_a_caller(clock):
    svc = ExtendedHoursService(_RecordingFMP(_SESSION))
    first = await svc.get("CRM", now=_AFTER_HOURS)
    first["after_hours_bars"][0]["close"] = -1
    second = await svc.get("CRM", now=_AFTER_HOURS)
    assert second["after_hours_bars"][0]["close"] == 101.2


@pytest.mark.asyncio
async def test_bad_arguments_are_loud(clock):
    svc = ExtendedHoursService(_RecordingFMP(_SESSION))
    with pytest.raises(ValueError):
        await svc.get("CRM", interval="4hour", now=_AFTER_HOURS)
    with pytest.raises(ValueError):
        await svc.get("  ", now=_AFTER_HOURS)
    assert set(INTRADAY_INTERVAL_MINUTES) == {"1min", "5min", "15min", "30min", "1hour"}


def test_the_cache_stays_bounded(monkeypatch):
    monkeypatch.setattr(ehs, "_CACHE_SWEEP_AT", 3)
    for sym in ("A", "B", "C", "D", "E"):
        ehs._cache_set(sym, "tag", None)
    assert len(ehs._cache) <= 3
    assert "E" in ehs._cache


# ── 4. the routes ────────────────────────────────────────────────────────────


class _FakeService:
    def __init__(self, exc: Exception | None = None):
        self.calls: List[tuple] = []
        self.exc = exc

    async def get(self, symbol, *, interval="5min", stored_type=None, overnight=False, now=None):
        self.calls.append((symbol, interval, stored_type))
        if self.exc is not None:
            raise self.exc
        out = ehs.empty_extended_hours(symbol)
        out.update(session="after_hours", price=10.0, as_of="2026-10-29 17:00:00",
                   session_date="2026-10-29",
                   after_hours_bars=[{"date": "2026-10-29 16:00:00", "close": 10.0,
                                      "open": None, "high": None, "low": None, "volume": None}])
        return out


def _patch(monkeypatch, module, fake):
    monkeypatch.setattr(module, "get_extended_hours_service", lambda: fake)


def _body(resp) -> Dict[str, Any]:
    return json.loads(resp.body)


@pytest.mark.asyncio
async def test_the_stock_route_reads_the_ticker(monkeypatch):
    fake = _FakeService()
    _patch(monkeypatch, stocks_ep, fake)
    out = await stocks_ep.get_stock_extended_hours(" crm ", interval="15min")
    assert fake.calls == [("CRM", "15min", None)]
    ExtendedHoursResponse.model_validate(out)


@pytest.mark.asyncio
async def test_the_etf_route_reads_the_fund_as_an_etf(monkeypatch):
    fake = _FakeService()
    _patch(monkeypatch, etfs_ep, fake)
    await etfs_ep.get_etf_extended_hours("spy", interval="5min")
    assert fake.calls == [("SPY", "5min", "etf")]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw,proxy", [("^GSPC", "SPY"), ("IXIC", "ONEQ"), ("%5EDJI", "DIA")])
async def test_an_index_reads_the_proxy_it_shows(monkeypatch, raw, proxy):
    fake = _FakeService()
    _patch(monkeypatch, indices_ep, fake)
    out = await indices_ep.get_index_extended_hours(raw, interval="5min")
    assert fake.calls == [(proxy, "5min", "etf")]
    assert out["symbol"] == proxy


@pytest.mark.asyncio
async def test_an_unprofiled_index_answers_empty_without_a_read(monkeypatch):
    fake = _FakeService()
    _patch(monkeypatch, indices_ep, fake)
    out = await indices_ep.get_index_extended_hours("^RUT", interval="1min")
    assert fake.calls == []
    assert out == ehs.empty_extended_hours("^RUT", "1min")


@pytest.mark.asyncio
@pytest.mark.parametrize("raw,fund", [("GC", "GLD"), ("GCUSD", "GLD"), ("si", "SLV"),
                                      ("PL", "PPLT"), ("PA", "PALL")])
async def test_a_metal_reads_the_fund_it_shows(monkeypatch, raw, fund):
    fake = _FakeService()
    _patch(monkeypatch, commodities_ep, fake)
    await commodities_ep.get_commodity_extended_hours(raw, interval="5min")
    assert fake.calls == [(fund, "5min", "etf")]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["CL", "NG", "KC", "ZZ"])   # FRED daily, withdrawn, unknown
async def test_fred_withdrawn_and_unknown_commodities_answer_empty_without_a_read(monkeypatch, raw):
    fake = _FakeService()
    _patch(monkeypatch, commodities_ep, fake)
    out = await commodities_ep.get_commodity_extended_hours(raw, interval="1min")
    assert fake.calls == []
    assert out["session"] is None and out["after_hours_bars"] == []
    assert out["bar_interval"] == "1min"


@pytest.mark.asyncio
@pytest.mark.parametrize("route,module,bad", [
    ("get_etf_extended_hours", etfs_ep, "S P Y"),
    ("get_index_extended_hours", indices_ep, "^GS/PC"),
    ("get_commodity_extended_hours", commodities_ep, "G-C"),
])
async def test_a_malformed_symbol_is_a_typed_422(monkeypatch, route, module, bad):
    fake = _FakeService()
    _patch(monkeypatch, module, fake)
    resp = await getattr(module, route)(bad, interval="5min")
    assert resp.status_code == 422
    body = _body(resp)
    assert body["error_code"] == "INVALID_INPUT" and body["user_message"]
    assert fake.calls == []


@pytest.mark.asyncio
async def test_a_malformed_ticker_is_refused_before_a_read(monkeypatch):
    from fastapi import HTTPException
    fake = _FakeService()
    _patch(monkeypatch, stocks_ep, fake)
    with pytest.raises(HTTPException) as err:
        await stocks_ep.get_stock_extended_hours("BAD TICKER!", interval="5min")
    assert err.value.status_code == 422
    assert fake.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("route,module,symbol", [
    ("get_stock_extended_hours", stocks_ep, "CRM"),
    ("get_etf_extended_hours", etfs_ep, "SPY"),
    ("get_index_extended_hours", indices_ep, "^GSPC"),
    ("get_commodity_extended_hours", commodities_ep, "GC"),
])
@pytest.mark.parametrize("exc,code", [
    (FMPUnavailableException("FMP 503"), "FMP_UNAVAILABLE"),
    (FMPRateLimitException("429", retry_after="30"), "FMP_RATE_LIMITED"),
])
async def test_a_failed_read_is_a_typed_error_body_never_an_empty_answer(
    monkeypatch, route, module, symbol, exc, code
):
    _patch(monkeypatch, module, _FakeService(exc=exc))
    resp = await getattr(module, route)(symbol, interval="5min")
    body = _body(resp)
    assert resp.status_code >= 400
    assert body["error_code"] == code
    for key in ("message", "user_message"):
        assert isinstance(body[key], str) and body[key]


@pytest.mark.asyncio
async def test_an_unexpected_failure_is_typed_and_logged_with_its_stack(monkeypatch, caplog):
    _patch(monkeypatch, etfs_ep, _FakeService(exc=KeyError("boom")))
    resp = await etfs_ep.get_etf_extended_hours("SPY", interval="5min")
    assert resp.status_code >= 500
    assert set(_body(resp)) >= {"error_code", "message", "user_message"}
    assert any(r.exc_info for r in caplog.records if "extended hours failed" in r.getMessage())


def test_every_route_is_declared_on_its_guarded_router():
    """The routers carry `get_current_user_id` (auth.md §1a): the new path must live on them."""
    for module in (stocks_ep, etfs_ep, indices_ep, commodities_ep):
        paths = {getattr(r, "path", "") for r in module.router.routes}
        assert any(p.endswith("/extended-hours") for p in paths), module.__name__


# ── 5. the wire shape iOS decodes ────────────────────────────────────────────


@pytest.mark.parametrize("payload", [
    ehs.empty_extended_hours("CRM"),
    {"symbol": "CRM", "session": "pre_market", "price": 1.5, "as_of": "2026-10-30 04:00:00",
     "session_date": None, "after_hours_bars": []},
    {"symbol": "CRM", "session": "after_hours", "price": 1.5, "as_of": "2026-10-29 17:00:00",
     "session_date": "2026-10-29",
     "after_hours_bars": [{"date": "2026-10-29 16:00:00", "open": None, "high": None,
                           "low": None, "close": 1.5, "volume": None}]},
])
def test_the_response_validates_and_keeps_every_key(payload):
    dumped = ExtendedHoursResponse.model_validate(payload).model_dump()
    assert set(dumped) == {"symbol", "bar_interval", "session", "price", "as_of",
                           "session_date", "after_hours_bars", "overnight_enabled",
                           "overnight_price", "overnight_as_of", "overnight_date",
                           "overnight_bars"}
    assert all(math.isfinite(b["close"]) for b in dumped["after_hours_bars"])


def test_an_unknown_session_is_refused_by_the_schema():
    with pytest.raises(Exception):
        ExtendedHoursResponse.model_validate({"symbol": "X", "session": "overnight"})
