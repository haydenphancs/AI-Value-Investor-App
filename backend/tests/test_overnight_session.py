"""The US night session, 21:00-04:00 ET (live since 2026-12-06; built 2026-12-18).

Pinned here:
  * the clock — nights lead into TRADING days only, 21:00 belongs to the next day;
  * `OVERNIGHT_SESSION_ENABLED` off — the same FMP request as before, nothing overnight out;
  * on — one `allSessions=true` read, whose other bars give EXACTLY the after-hours answer
    the `extended=true` read gave (an older client loses nothing), plus the night's;
  * the overnight print stands only while it is the newest trade since the last close;
  * the regular session still costs no call unless the 24-hour chart asks.

No network: fakes and injected clocks.
"""
from __future__ import annotations

import asyncio
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest

import app.services.extended_hours_service as ehs
import app.services.tracking_service as ts
from app.config import Settings, settings
from app.integrations.fmp import FMPClient, FMPUnavailableException
from app.schemas.extended_hours import ExtendedHoursResponse
from app.services.chart_helper import (
    fetch_all_session_bars,
    latest_overnight_print,
    split_night_bars,
)
from app.services.extended_hours_service import ExtendedHoursService
from app.utils.market_hours import (
    ET,
    latest_night_trade_date,
    night_session_trade_date,
    session_phase,
)


def _at(y, m, d, hh, mm=0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=ET)


def _bar(stamp: str, close: Any) -> Dict[str, Any]:
    return {"date": f"{stamp}:00", "open": close, "high": close, "low": close,
            "close": close, "volume": 10}


WED = date(2026, 12, 16)
THU, FRI = date(2026, 12, 17), date(2026, 12, 18)
# Wednesday night → Thursday → Thursday night → Friday's pre-market.
_WEEK: List[Dict[str, Any]] = [
    _bar("2026-12-16 19:55", 98.0),
    _bar("2026-12-16 21:00", 98.5), _bar("2026-12-17 03:55", 99.0),
    _bar("2026-12-17 04:00", 99.1), _bar("2026-12-17 09:30", 99.5),
    _bar("2026-12-17 15:55", 100.0),
    _bar("2026-12-17 16:00", 100.5), _bar("2026-12-17 19:55", 101.0),
    _bar("2026-12-17 21:00", 102.0), _bar("2026-12-17 23:55", 103.0),
    _bar("2026-12-18 00:00", 103.5), _bar("2026-12-18 03:55", 104.0),
    _bar("2026-12-18 04:05", 105.0),
]


class _FMP:
    """Answers like FMP: night bars only for ``all_sessions``, clipped to the window and to
    what has traded by ``now``."""

    def __init__(self, bars=None, now: datetime | None = None, exc: Exception | None = None):
        self.bars = _WEEK if bars is None else bars
        self.now, self.exc, self.calls = now, exc, []

    async def get_intraday_prices(self, symbol, *, interval, from_date, to_date, **kw):
        self.calls.append({"symbol": symbol, "from": from_date, "to": to_date, **kw})
        await asyncio.sleep(0)
        if self.exc:
            raise self.exc
        out = []
        for b in self.bars:
            minute = int(b["date"][11:13]) * 60 + int(b["date"][14:16])
            night = minute >= 1260 or minute < 240
            if night and not kw.get("all_sessions"):
                continue
            if not from_date <= b["date"][:10] <= to_date:
                continue
            if self.now and b["date"] > self.now.strftime("%Y-%m-%d %H:%M:%S"):
                continue
            out.append(dict(b))
        return list(reversed(out))  # FMP answers newest first


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    ehs._cache.clear(); ehs._inflight.clear(); ts._extended_cache.clear()
    ts.reset_feed_budget_state()
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", True)
    yield
    ehs._cache.clear(); ehs._inflight.clear(); ts._extended_cache.clear()


# ── 1. the clock ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("now, expected", [
    (_at(2026, 12, 17, 20, 59), None),                      # the 20:00-21:00 pause
    (_at(2026, 12, 17, 21, 0), FRI),
    (_at(2026, 12, 18, 0, 0), FRI),
    (_at(2026, 12, 18, 3, 59), FRI),
    (_at(2026, 12, 18, 4, 0), None),                        # pre-market
    (_at(2026, 12, 18, 12, 0), None),
    (_at(2026, 12, 18, 21, 0), None),                       # Friday night: no Saturday session
    (_at(2026, 12, 19, 2, 0), None),
    (_at(2026, 12, 20, 2, 0), None),
    (_at(2026, 12, 20, 21, 0), date(2026, 12, 21)),         # Sunday night → Monday
    (_at(2026, 12, 24, 21, 0), None),                       # into Christmas
    (_at(2026, 12, 25, 1, 0), None),
    (_at(2026, 12, 31, 22, 0), None),                       # into New Year's Day
    (_at(2027, 1, 18, 1, 0), None),                         # MLK Day itself is closed …
    (_at(2027, 1, 18, 21, 0), date(2027, 1, 19)),           # … its evening is Tuesday's night
])
def test_a_night_only_leads_into_a_trading_day(now, expected):
    assert night_session_trade_date(now) == expected


def test_the_clock_reads_any_zone_and_a_naive_instant_as_utc():
    eastern = _at(2026, 12, 17, 21, 30)
    utc = eastern.astimezone(timezone.utc)
    assert night_session_trade_date(utc) == FRI
    assert night_session_trade_date(utc.replace(tzinfo=None)) == FRI
    assert night_session_trade_date() in (None, night_session_trade_date(datetime.now(ET)))


def test_the_market_is_still_closed_at_night():
    """The sweeper, the price alerts and the budgets read this phase: it must not move."""
    for hh in (21, 23):
        assert session_phase(_at(2026, 12, 17, hh)) == "closed"
    assert session_phase(_at(2026, 12, 18, 2)) == "closed"


@pytest.mark.parametrize("now, expected", [
    (_at(2026, 12, 17, 17, 0), THU),
    (_at(2026, 12, 17, 20, 30), THU),
    (_at(2026, 12, 17, 21, 0), FRI),
    (_at(2026, 12, 18, 5, 0), FRI),
    (_at(2026, 12, 19, 12, 0), FRI),
    (_at(2026, 12, 20, 21, 0), date(2026, 12, 21)),
])
def test_the_newest_night_that_has_started(now, expected):
    assert latest_night_trade_date(now) == expected


# ── 2. the bars ──────────────────────────────────────────────────────────────


def test_the_split_keeps_every_other_bar_and_only_that_nights():
    others, night = split_night_bars(_WEEK, FRI, since=WED)
    assert [b["date"][5:16] for b in night] == [
        "12-17 21:00", "12-17 23:55", "12-18 00:00", "12-18 03:55"]
    # Wednesday's night is in NEITHER list: an 03:55 bar must never read as pre-market.
    assert [b["date"][5:16] for b in others] == [
        "12-16 19:55", "12-17 04:00", "12-17 09:30", "12-17 15:55", "12-17 16:00",
        "12-17 19:55", "12-18 04:05"]


def test_the_split_survives_malformed_rows():
    bad = [None, "x", {}, {"date": None, "close": 1}, {"date": "2026-12-18 02:00:00"},
           {"date": "2026-12-18 02:05:00", "close": float("nan")},
           {"date": "2026-12-18 02:10:00", "close": -4},
           {"date": "2026-12-18 02:15:00", "close": 5.0, "high": float("inf"), "volume": -1},
           {"date": "2026-12-18 02:15:00", "close": 6.0},     # the same stamp twice: one row
           _bar("2026-12-18 22:00", 7.0)]                     # a Friday-night stray
    others, night = split_night_bars(bad, FRI, since=WED)
    assert [b["close"] for b in night] == [6.0]
    assert all(b.get("date", "")[11:13] != "22" for b in others if b.get("date"))
    assert split_night_bars(None, FRI, since=WED) == ([], []) == split_night_bars([], FRI, since=WED)


def test_the_print_stands_until_pre_market_trades():
    before = [b for b in _WEEK if b["date"] < "2026-12-18 04"]
    others, night = split_night_bars(before, FRI, since=WED)
    assert latest_overnight_print(others, night, FRI) == {
        "price": 104.0, "date": "2026-12-18 03:55:00"}
    others, night = split_night_bars(_WEEK, FRI, since=WED)
    assert latest_overnight_print(others, night, FRI) is None


def test_a_night_before_the_last_session_is_history_not_a_print():
    """Thursday evening: Thursday's own night came BEFORE the close on screen."""
    evening = [b for b in _WEEK if b["date"] < "2026-12-17 21"]
    others, night = split_night_bars(evening, THU, since=WED)
    assert night and latest_overnight_print(others, night, THU) is None


def test_no_print_without_a_regular_bar_to_measure_from():
    _o, night = split_night_bars(_WEEK, FRI, since=WED)
    assert latest_overnight_print([], night, FRI) is None
    assert latest_overnight_print(_WEEK[:1], [], FRI) is None


# ── 3. the request ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("kw, sent", [
    ({}, {}), ({"extended": True}, {"extended": "true"}),
    ({"all_sessions": True}, {"allSessions": "true"}),
    ({"all_sessions": True, "extended": True}, {"allSessions": "true"}),
])
async def test_the_fmp_parameters(monkeypatch, kw, sent):
    seen = {}

    async def _request(self, path, params=None, **_):
        seen.update(params); return []

    monkeypatch.setattr(FMPClient, "_make_request", _request)
    await FMPClient.get_intraday_prices(FMPClient.__new__(FMPClient), "nvda", **kw)
    assert {k: v for k, v in seen.items() if k != "symbol"} == sent


@pytest.mark.asyncio
@pytest.mark.parametrize("now, start, end", [
    (_at(2026, 12, 17, 22, 0), "2026-12-17", "2026-12-17"),
    (_at(2026, 12, 18, 2, 0), "2026-12-17", "2026-12-18"),
    (_at(2026, 12, 17, 17, 0), "2026-12-16", "2026-12-17"),   # reaches back to its own night
    (_at(2026, 12, 18, 11, 0), "2026-12-17", "2026-12-18"),
    (_at(2026, 12, 20, 22, 0), "2026-12-18", "2026-12-20"),   # Sunday night: Friday's close
    (_at(2026, 12, 21, 11, 0), "2026-12-20", "2026-12-21"),
])
async def test_the_window_holds_the_last_close_and_one_whole_night(now, start, end):
    fmp = _FMP()
    await fetch_all_session_bars(fmp, "NVDA", now=now)
    assert fmp.calls == [{"symbol": "NVDA", "from": start, "to": end, "all_sessions": True,
                          "strict": True}]


# ── 4. the detail service ────────────────────────────────────────────────────


def test_the_switch_ships_off():
    assert Settings.model_fields["OVERNIGHT_SESSION_ENABLED"].default is False


_OLD_KEYS = ("symbol", "session", "price", "as_of", "session_date", "after_hours_bars")


@pytest.mark.asyncio
@pytest.mark.parametrize("now", [
    _at(2026, 12, 17, 17, 0), _at(2026, 12, 17, 20, 30), _at(2026, 12, 17, 21, 30),
    _at(2026, 12, 18, 2, 0), _at(2026, 12, 18, 4, 2), _at(2026, 12, 18, 5, 0),
])
async def test_the_after_hours_answer_is_identical_with_the_switch_on(monkeypatch, now):
    on = await ExtendedHoursService(_FMP(now=now)).get("NVDA", overnight=True, now=now)
    ehs._cache.clear()
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", False)
    fmp = _FMP(now=now)
    off = await ExtendedHoursService(fmp).get("NVDA", overnight=True, now=now)
    assert {k: on[k] for k in _OLD_KEYS} == {k: off[k] for k in _OLD_KEYS}
    assert fmp.calls[0].get("extended") is True and "all_sessions" not in fmp.calls[0]
    assert (off["overnight_enabled"], off["overnight_price"], off["overnight_bars"]) == (False, None, [])


@pytest.mark.asyncio
async def test_at_night_the_answer_carries_both_prints():
    now = _at(2026, 12, 18, 0, 3)
    out = await ExtendedHoursService(_FMP(now=now)).get("NVDA", overnight=True, now=now)
    ExtendedHoursResponse.model_validate(out)
    assert (out["session"], out["price"]) == ("after_hours", 101.0)
    assert (out["overnight_price"], out["overnight_as_of"]) == (103.5, "2026-12-18 00:00:00")
    assert out["overnight_date"] == "2026-12-18"
    assert [b["close"] for b in out["overnight_bars"]] == [102.0, 103.0, 103.5]


@pytest.mark.asyncio
async def test_the_bars_ride_only_for_a_caller_that_asks():
    now = _at(2026, 12, 18, 2, 0)
    svc = ExtendedHoursService(_FMP(now=now))
    plain = await svc.get("NVDA", now=now)
    assert plain["overnight_price"] == 103.5 and plain["overnight_enabled"] is True
    assert (plain["overnight_bars"], plain["overnight_date"]) == ([], None)
    assert (await svc.get("NVDA", overnight=True, now=now))["overnight_bars"]
    assert len(svc.fmp.calls) == 1          # one read serves both


@pytest.mark.asyncio
async def test_a_stock_that_only_traded_at_night_still_has_its_print():
    now = _at(2026, 12, 17, 23, 0)
    bars = [_bar("2026-12-17 15:55", 100.0), _bar("2026-12-17 22:00", 90.0)]
    out = await ExtendedHoursService(_FMP(bars, now)).get("NVDA", now=now)
    assert (out["session"], out["price"], out["overnight_price"]) == (None, None, 90.0)


@pytest.mark.asyncio
async def test_a_quiet_stock_keeps_its_after_hours_line():
    now = _at(2026, 12, 18, 2, 0)
    bars = [b for b in _WEEK if b["date"] <= "2026-12-17 19:55:00"]
    out = await ExtendedHoursService(_FMP(bars, now)).get("NVDA", overnight=True, now=now)
    assert (out["session"], out["price"], out["overnight_price"]) == ("after_hours", 101.0, None)
    assert (out["overnight_date"], out["overnight_bars"]) == (None, [])


@pytest.mark.asyncio
async def test_the_regular_session_costs_a_call_only_for_the_24_hour_chart():
    now = _at(2026, 12, 18, 11, 0)
    svc = ExtendedHoursService(_FMP(now=now))
    plain = await svc.get("NVDA", now=now)
    assert svc.fmp.calls == [] and plain["overnight_enabled"] is True
    for minutes in (0, 5):
        out = await svc.get("NVDA", overnight=True, now=now + timedelta(minutes=minutes))
        assert len(out["overnight_bars"]) == 4
        assert (out["session"], out["price"], out["overnight_price"]) == (None, None, None)
        assert out["after_hours_bars"] == []
    assert len(svc.fmp.calls) == 1


@pytest.mark.asyncio
async def test_each_boundary_forces_a_fresh_read_and_nights_refresh_every_five_minutes(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(ehs._time, "monotonic", lambda: clock[0])
    svc = ExtendedHoursService(_FMP())
    for now in (_at(2026, 12, 17, 20, 59), _at(2026, 12, 17, 21, 0), _at(2026, 12, 18, 4, 0)):
        await svc.get("NVDA", now=now)
    assert len(svc.fmp.calls) == 3
    ehs._cache.clear(); svc.fmp.calls.clear()
    for step in (0, 299, 2):                      # 0 s, 299 s, 301 s
        clock[0] += step
        await svc.get("NVDA", now=_at(2026, 12, 18, 2, 0))
    assert len(svc.fmp.calls) == 2


@pytest.mark.asyncio
async def test_midnight_does_not_split_one_night_into_two_reads():
    svc = ExtendedHoursService(_FMP())
    await svc.get("NVDA", now=_at(2026, 12, 17, 23, 59))
    await svc.get("NVDA", now=_at(2026, 12, 18, 0, 1))
    assert len(svc.fmp.calls) == 1


@pytest.mark.asyncio
async def test_a_failed_night_read_raises_and_is_not_cached():
    svc = ExtendedHoursService(_FMP(exc=FMPUnavailableException("down")))
    for _ in range(2):
        with pytest.raises(FMPUnavailableException):
            await svc.get("NVDA", overnight=True, now=_at(2026, 12, 18, 2, 0))
    assert len(svc.fmp.calls) == 2 and not ehs._inflight


@pytest.mark.asyncio
async def test_night_bars_fold_to_the_charts_interval_across_midnight():
    now = _at(2026, 12, 18, 3, 59)
    out = await ExtendedHoursService(_FMP(now=now)).get(
        "NVDA", interval="1hour", overnight=True, now=now)
    assert [b["date"] for b in out["overnight_bars"]] == [
        "2026-12-17 21:00:00", "2026-12-17 23:00:00", "2026-12-18 00:00:00", "2026-12-18 03:00:00"]


@pytest.mark.asyncio
async def test_crypto_never_reaches_a_night_read():
    svc = ExtendedHoursService(_FMP())
    await svc.get("BTCUSD", overnight=True, now=_at(2026, 12, 18, 2, 0))
    assert svc.fmp.calls == []


# ── 5. the Assets rows and Home tiles ────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_assets_print_gains_the_night_and_keeps_the_rest(monkeypatch):
    now = _at(2026, 12, 18, 2, 0)
    on = (await ts.get_extended_prints(_FMP(now=now), ["NVDA"], now=now))["NVDA"]
    ts._extended_cache.clear()
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", False)
    off = (await ts.get_extended_prints(_FMP(now=now), ["NVDA"], now=now))["NVDA"]
    assert on == {**off, "overnight": 103.5}
    assert "overnight" not in off


@pytest.mark.asyncio
async def test_a_night_only_row_has_no_after_hours_chip_but_an_overnight_move():
    now = _at(2026, 12, 17, 23, 0)
    fmp = _FMP([_bar("2026-12-17 15:55", 100.0), _bar("2026-12-17 22:00", 90.0)], now)
    ext = (await ts.get_extended_prints(fmp, ["NVDA"], now=now))["NVDA"]
    assert ts.extended_fields(ext, 100.0, [])["extended_session"] is None
    assert ts.overnight_fields(ext, 100.0) == {
        "overnight_price": 90.0, "overnight_change_percent": -10.0}


@pytest.mark.parametrize("ext, price", [
    (None, 100.0), ({}, 100.0), ("x", 100.0), ({"overnight": None}, 100.0),
    ({"overnight": float("nan")}, 100.0), ({"overnight": -1.0}, 100.0),
    ({"overnight": 10.0}, None), ({"overnight": 10.0}, 0.0), ({"overnight": 10.0}, float("inf")),
    ({"overnight": 1e308}, 1e-308),
])
def test_both_overnight_fields_or_neither(ext, price):
    assert ts.overnight_fields(ext, price) == {
        "overnight_price": None, "overnight_change_percent": None}


def test_an_unchanged_night_is_never_a_signed_zero():
    out = ts.overnight_fields({"overnight": 99.9999}, 100.0)
    assert math.copysign(1, out["overnight_change_percent"]) == 1


def test_the_switch_is_declared_once_and_both_readers_share_one_tag():
    now = _at(2026, 12, 18, 2, 0)
    tag, ttl = ehs.session_cache_tag(now)
    assert tag.endswith(":night:2026-12-18") and ttl == 300
    assert ts.session_cache_tag is ehs.session_cache_tag


# ── 7. the 2026-12-18 review ─────────────────────────────────────────────────

_HALTED = [  # traded on Wednesday only; halted all of Thursday
    _bar("2026-12-16 15:55", 100.0), _bar("2026-12-16 16:05", 104.0), _bar("2026-12-16 22:00", 106.0)]


@pytest.mark.asyncio
@pytest.mark.parametrize("extra, now", [
    ([], _at(2026, 12, 17, 17, 0)),
    ([_bar("2026-12-17 07:00", 90.0)], _at(2026, 12, 17, 17, 0)),
    ([], _at(2026, 12, 17, 22, 0)),
    ([_bar("2026-12-17 22:00", 95.0)], _at(2026, 12, 17, 23, 0)),
])
async def test_a_stock_halted_all_day_never_shows_yesterdays_prints(monkeypatch, extra, now):
    """The window reaches back a day for the night's 21:00 start; nothing else may ride along."""
    bars = _HALTED + extra
    out = await ExtendedHoursService(_FMP(bars, now)).get("NVDA", overnight=True, now=now)
    chips = await ts.get_extended_prints(_FMP(bars, now), ["NVDA"], now=now)
    assert out["overnight_price"] is None
    ehs._cache.clear(); ts._extended_cache.clear()
    monkeypatch.setattr(settings, "OVERNIGHT_SESSION_ENABLED", False)
    off = await ExtendedHoursService(_FMP(bars, now)).get("NVDA", now=now)
    assert {k: out[k] for k in _OLD_KEYS} == {k: off[k] for k in _OLD_KEYS}
    assert chips == await ts.get_extended_prints(_FMP(bars, now), ["NVDA"], now=now)


@pytest.mark.asyncio
async def test_an_error_body_is_a_failure_not_an_empty_night(monkeypatch):
    """Held for an hour in the session, an FMP error object read as [] would hide the night."""
    async def _request(self, path, params=None, **_):
        return {"Error Message": "limit"}

    monkeypatch.setattr(FMPClient, "_make_request", _request)
    svc = ExtendedHoursService(FMPClient.__new__(FMPClient))
    with pytest.raises(FMPUnavailableException):
        await svc.get("NVDA", overnight=True, now=_at(2026, 12, 18, 11, 0))
    assert not ehs._cache


def test_the_feed_names_the_switch():
    from app.schemas.tracking import TrackingFeedResponse
    assert TrackingFeedResponse().overnight_enabled is False
