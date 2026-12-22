"""Overview tab final review, 2026-12-22 — cluster index-commodity.

1. backend-assets-1 — the index screen (and the metal-fund commodity screens) merged a
   CACHED session Open / High / Low (completed 5-minute bars, 120 s on the index) beside a
   fresher profile price, so one payload could print the price ABOVE its own Day High
   (590.25 under "Day High 589.40"). A KNOWN end is now widened to the live price, only
   while the range and the price describe today's REGULAR session; pre-market (the previous
   session's range), after-hours and closed do not widen, an unknown end stays "—", and a
   last-close fallback price (failed quote) widens nothing.
2. backend-assets-2 (index part) — the derived bundle was judged by the ET year it was
   WRITTEN in, while its YTD was computed against a clock read a moment earlier: a build
   whose YTD read 23:59:59.9 on Dec 31 (the whole year's return) and whose write was stamped
   just after midnight passed both tiers on Jan 1. The bundle now records the ET year its
   YTD was computed for (`ytd_et_year`); a bundle whose stored year is missing or differs
   from the current ET year is a miss in BOTH tiers.

Hermetic: every FMP / Supabase / Gemini leg is a stub; the session clock is pinned where
`stock_overview_service` reads it, and the derived path's clock on `index_service.time`.
"""
from __future__ import annotations

import asyncio
import logging
import time as _time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.services import commodity_service as C
from app.services import index_service as M
from app.services import stock_overview_service as sos
from app.services.index_service import IndexService
from app.utils import market_hours as mh
from tests._price_fakes import PriceFromFMPFake

ET = ZoneInfo("America/New_York")
DASH = "—"
SESSION_DAY = date(2026, 12, 22)   # a Tuesday


@pytest.fixture(autouse=True)
def _clean_module_state():
    for mod in (M, C):
        mod._cache.clear()
        mod._inflight.clear()
    sos._cache.clear()
    yield
    for mod in (M, C):
        mod._cache.clear()
        mod._inflight.clear()
    sos._cache.clear()


def _freeze_session(monkeypatch, phase: str, day: date = SESSION_DAY):
    """Pin the session clock at the bindings `session_ohl_for`, `ohl_target_session` and
    the widening gate all read."""
    monkeypatch.setattr(sos, "session_trading_date", lambda now=None: day)
    monkeypatch.setattr(sos, "session_phase", lambda now=None: phase)


def _stats(resp) -> dict:
    return {s.label: s.value for g in resp.key_statistics_groups for s in g.statistics}


# ═════════════════════════════════════════════════════════════════════════════
# 1a. backend-assets-1 — the index screen
# ═════════════════════════════════════════════════════════════════════════════

_QUOTE = {"price": 590.25, "change": 2.0, "changePercentage": 0.34, "previousClose": 588.25}
_OHL = {"open": 586.10, "dayHigh": 589.40, "dayLow": 585.00}


def _index_svc(quote, *, ohl, history=None):
    """A real IndexService with only its fan-out stubbed; the assembly under test is live."""
    svc = IndexService.__new__(IndexService)

    async def _quote(symbol): return quote
    async def _hist(symbol): return history or []
    async def _chart(symbol, chart_range, interval): return []
    async def _sector(): return []
    async def _const(symbol, fallback=0): return fallback
    async def _derived(symbol): return {}
    async def _pe(): return 0
    async def _pe_basis(): return {}
    async def _stories(**_kw): return ("", "", [])
    async def _ohl(symbol): return ohl

    svc._get_quote, svc._get_history, svc._get_chart = _quote, _hist, _chart
    svc._get_sector_performance, svc._get_constituent_count = _sector, _const
    svc._get_derived, svc._get_pe, svc._get_pe_basis = _derived, _pe, _pe_basis
    svc._generate_ai_stories = _stories
    svc._get_session_ohl = _ohl
    return svc


def _index_stats(svc, symbol="^GSPC"):
    return _stats(asyncio.run(svc._build_index_detail(symbol, chart_range="3M", interval=None)))


def test_index_price_above_the_cached_day_high_widens_it_in_regular_hours(monkeypatch):
    """The finding's repro: price 590.25 beside a cached Day High of 589.40."""
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    s = _index_stats(_index_svc(dict(_QUOTE), ohl=dict(_OHL)))
    assert s["Day High"] == "590.25"
    assert s["Day Low"] == "585.00" and s["Open"] == "586.10"


def test_index_price_below_the_cached_day_low_widens_it_in_regular_hours(monkeypatch):
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    s = _index_stats(_index_svc({**_QUOTE, "price": 580.75}, ohl=dict(_OHL)))
    assert (s["Day High"], s["Day Low"]) == ("589.40", "580.75")


def test_index_price_inside_the_range_changes_nothing(monkeypatch):
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    s = _index_stats(_index_svc({**_QUOTE, "price": 587.00}, ohl=dict(_OHL)))
    assert (s["Open"], s["Day High"], s["Day Low"]) == ("586.10", "589.40", "585.00")


@pytest.mark.parametrize("phase", [mh.SESSION_PREMARKET, mh.SESSION_AFTERHOURS,
                                   mh.SESSION_CLOSED])
def test_index_outside_regular_hours_never_widens(monkeypatch, phase):
    """Pre-market shows the PREVIOUS session's range; an after-hours print is not part of
    the regular session's range. Either way the price is not a print of that range."""
    _freeze_session(monkeypatch, phase)
    for price in (590.25, 580.75):
        s = _index_stats(_index_svc({**_QUOTE, "price": price}, ohl=dict(_OHL)))
        assert (s["Day High"], s["Day Low"]) == ("589.40", "585.00"), (phase, price)


def test_index_a_range_from_another_session_never_widens(monkeypatch):
    """Belt and braces: regular phase, but the range is keyed to another session."""
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    monkeypatch.setattr(sos, "ohl_target_session",
                        lambda: SESSION_DAY - timedelta(days=1))
    s = _index_stats(_index_svc(dict(_QUOTE), ohl=dict(_OHL)))
    assert s["Day High"] == "589.40"


@pytest.mark.parametrize("ohl,expected", [
    ({"dayHigh": 589.40}, ("590.25", DASH)),           # unknown low stays unknown
    ({"dayLow": 585.00}, (DASH, "585.00")),            # unknown high is not invented
    ({"open": 586.10}, (DASH, DASH)),                  # no range at all
    ({}, (DASH, DASH)),                                # no session range
    ({"dayHigh": float("nan"), "dayLow": float("inf")}, (DASH, DASH)),
])
def test_index_an_unknown_end_is_never_invented(monkeypatch, ohl, expected):
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    s = _index_stats(_index_svc(dict(_QUOTE), ohl=ohl))
    assert (s["Day High"], s["Day Low"]) == expected


def test_index_a_zero_or_negative_end_is_never_widened_into_a_price(monkeypatch):
    """A 0 / negative end is not a known range end: it must not become the live price."""
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    s = _index_stats(_index_svc(dict(_QUOTE), ohl={"dayHigh": 0.0, "dayLow": -1.0}))
    assert s["Day High"] != "590.25" and s["Day Low"] != "590.25"


def test_index_a_last_close_fallback_price_widens_nothing(monkeypatch):
    """A failed quote falls back to the last settled close — yesterday's print, not one of
    today's session — so it must never stretch today's range."""
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    history = [{"date": "2026-12-19", "close": 600.0}, {"date": "2026-12-21", "close": 610.0}]
    resp = asyncio.run(_index_svc({}, ohl=dict(_OHL), history=history)
                       ._build_index_detail("^GSPC", chart_range="3M", interval=None))
    assert resp.current_price == pytest.approx(610.0)
    s = _stats(resp)
    assert (s["Day High"], s["Day Low"]) == ("589.40", "585.00")


@pytest.mark.parametrize("junk_price", [float("nan"), float("inf"), -5.0, 0.0])
def test_index_a_junk_quote_price_widens_nothing(monkeypatch, junk_price):
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    history = [{"date": "2026-12-19", "close": 600.0}, {"date": "2026-12-21", "close": 610.0}]
    s = _index_stats(_index_svc({**_QUOTE, "price": junk_price}, ohl=dict(_OHL),
                                history=history))
    assert (s["Day High"], s["Day Low"]) == ("589.40", "585.00")


def test_index_a_failed_session_clock_widens_nothing_and_says_so(monkeypatch, caplog):
    def _boom(now=None):
        raise RuntimeError("clock down")

    monkeypatch.setattr(sos, "session_phase", _boom)
    with caplog.at_level(logging.WARNING, logger=M.logger.name):
        s = _index_stats(_index_svc(dict(_QUOTE), ohl=dict(_OHL)))
    assert s["Day High"] == "589.40"
    msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("[ohl-widen-skipped]" in m and "^GSPC" in m and "RuntimeError" in m
               for m in msgs), msgs


def test_index_the_30s_quote_slice_carries_the_widened_rows(monkeypatch):
    """`/quote` projects the full build; the poll must not repaint the impossible row."""
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    svc = _index_svc(dict(_QUOTE), ohl=dict(_OHL))
    q = asyncio.run(svc.get_index_quote("^GSPC"))
    assert q.current_price == pytest.approx(590.25)
    assert _stats(q)["Day High"] == "590.25"


def test_index_the_shared_cached_session_range_is_not_mutated(monkeypatch):
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    ohl = dict(_OHL)
    _index_stats(_index_svc(dict(_QUOTE), ohl=ohl))
    assert ohl == _OHL, "the widening wrote into the cached session-range dict"


# ═════════════════════════════════════════════════════════════════════════════
# 1b. backend-assets-1 — the metal-fund commodity screens
# ═════════════════════════════════════════════════════════════════════════════

_FUND_PRICE = 382.76
_FUND_OHL = {"open": 380.10, "dayHigh": 381.50, "dayLow": 379.80}


def _daily(n, end=None):
    end = end or (date.today() - timedelta(days=1))
    return [
        {"date": (end - timedelta(days=n - 1 - i)).isoformat(), "open": 99.5 + i,
         "high": 101.0 + i, "low": 99.0 + i, "close": 100.0 + i, "volume": 1000}
        for i in range(n)
    ]


class _FundFMP:
    """Profile-shaped quote (no open/dayHigh/dayLow) plus a daily history."""

    def __init__(self, price=_FUND_PRICE):
        self.price = price

    async def get_stock_price_quote(self, sym):
        if self.price is None:
            return {}
        return {"price": self.price, "change": 1.92, "changePercentage": 0.5,
                "previousClose": 380.84, "volume": 5_800_000,
                "yearHigh": 509.70, "yearLow": 351.40}

    async def get_historical_prices(self, sym, f, t):
        return _daily(400)

    async def get_intraday_prices(self, *a, **k):
        return []


def _fund_svc(monkeypatch, *, ohl, price=_FUND_PRICE):
    store: dict = {}
    monkeypatch.setattr(C.CommodityService, "_tier2_get", staticmethod(store.get))
    monkeypatch.setattr(
        C.CommodityService, "_tier2_put",
        staticmethod(lambda k, sym, cat, payload: store.__setitem__(k, payload)),
    )
    svc = C.CommodityService.__new__(C.CommodityService)
    svc.fmp = _FundFMP(price)
    svc.price = PriceFromFMPFake(svc.fmp)

    async def _ohl(fmp_symbol):
        return ohl

    svc._get_session_ohl = _ohl
    return svc


def _fund_stats(svc, symbol="GCUSD"):
    return _stats(asyncio.run(svc.get_commodity_detail(symbol, chart_range="3M")))


def test_fund_price_above_the_cached_day_high_widens_it_in_regular_hours(monkeypatch):
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    s = _fund_stats(_fund_svc(monkeypatch, ohl=dict(_FUND_OHL)))
    assert s["Day High"] == "$382.76"
    assert s["Day Low"] == "$379.80" and s["Open"] == "$380.10"


def test_fund_price_below_the_cached_day_low_widens_it_in_regular_hours(monkeypatch):
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    s = _fund_stats(_fund_svc(monkeypatch, ohl={"dayHigh": 390.0, "dayLow": 385.25}))
    assert (s["Day High"], s["Day Low"]) == ("$390.00", "$382.76")


@pytest.mark.parametrize("phase", [mh.SESSION_PREMARKET, mh.SESSION_AFTERHOURS,
                                   mh.SESSION_CLOSED])
def test_fund_outside_regular_hours_never_widens(monkeypatch, phase):
    _freeze_session(monkeypatch, phase)
    s = _fund_stats(_fund_svc(monkeypatch, ohl=dict(_FUND_OHL)))
    assert (s["Day High"], s["Day Low"]) == ("$381.50", "$379.80")


@pytest.mark.parametrize("ohl,expected", [
    ({"dayHigh": 381.50}, ("$382.76", DASH)),
    ({"dayLow": 379.80}, (DASH, "$379.80")),
    ({"open": 380.10}, (DASH, DASH)),
    ({}, (DASH, DASH)),
])
def test_fund_an_unknown_end_is_never_invented(monkeypatch, ohl, expected):
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    s = _fund_stats(_fund_svc(monkeypatch, ohl=ohl))
    assert (s["Day High"], s["Day Low"]) == expected


def test_fund_a_last_close_fallback_price_widens_nothing(monkeypatch):
    """Quote failed: the price is the last settled close (499.00 here, far above the
    range) — not a print of today's session."""
    _freeze_session(monkeypatch, mh.SESSION_REGULAR)
    resp = asyncio.run(_fund_svc(monkeypatch, ohl=dict(_FUND_OHL), price=None)
                       .get_commodity_detail("GCUSD", chart_range="3M"))
    assert resp.current_price == pytest.approx(499.0)
    s = _stats(resp)
    assert (s["Day High"], s["Day Low"]) == ("$381.50", "$379.80")


def test_fund_a_failed_session_clock_widens_nothing_and_says_so(monkeypatch, caplog):
    def _boom(now=None):
        raise RuntimeError("clock down")

    monkeypatch.setattr(sos, "session_phase", _boom)
    with caplog.at_level(logging.WARNING, logger=C.logger.name):
        s = _fund_stats(_fund_svc(monkeypatch, ohl=dict(_FUND_OHL)))
    assert s["Day High"] == "$381.50"
    msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("[ohl-widen-skipped]" in m and "GCUSD" in m for m in msgs), msgs


# ── the pure helper, both services ───────────────────────────────────────────

@pytest.mark.parametrize("mod", [M, C], ids=["index", "commodity"])
@pytest.mark.parametrize("price,high,low,expected", [
    (10.0, 9.0, 8.0, (10.0, 8.0)),
    (7.0, 9.0, 8.0, (9.0, 7.0)),
    (8.5, 9.0, 8.0, (9.0, 8.0)),
    (10.0, None, 8.0, (None, 8.0)),          # unknown stays unknown
    (10.0, 9.0, None, (10.0, None)),
    (10.0, 0, 0, (0, 0)),                    # the commodity "unknown" sentinel
    (10.0, float("nan"), 8.0, (None, 8.0)),  # NaN end untouched (compared below)
    (float("nan"), 9.0, 8.0, (9.0, 8.0)),
    (float("inf"), 9.0, 8.0, (9.0, 8.0)),
    (-1.0, 9.0, 8.0, (9.0, 8.0)),
    (0.0, 9.0, 8.0, (9.0, 8.0)),
    (True, 9.0, 8.0, (9.0, 8.0)),            # a bool is not a price
    ("12", 9.0, 8.0, (9.0, 8.0)),
    (1e308, 9.0, 8.0, (1e308, 8.0)),         # extreme but finite: honest max
])
def test_contain_price_in_day_range(mod, price, high, low, expected):
    got = mod._contain_price_in_day_range(price, high, low)
    if isinstance(high, float) and high != high:   # NaN in → the same NaN out, unwidened
        assert got[0] is high and got[1] == expected[1]
        return
    assert got == expected


# ═════════════════════════════════════════════════════════════════════════════
# 2. backend-assets-2 — the index derived bundle carries its YTD year
# ═════════════════════════════════════════════════════════════════════════════

def _et(*a) -> datetime:
    return datetime(*a, tzinfo=ET).astimezone(timezone.utc)


def _year_end_rows():
    rows, d, close = [], date(2025, 12, 1), 100.0
    while d <= date(2026, 12, 31):
        if d.weekday() < 5:
            rows.append({"date": d.isoformat(), "close": round(close, 4), "volume": 1000})
            close += 0.05
        d += timedelta(days=1)
    return rows


def _full_2026_ytd():
    rows = _year_end_rows()
    base = [r for r in rows if r["date"] < "2026-01-01"][-1]["close"]
    end = rows[-1]["close"]
    return (end - base) / base * 100


def _freeze_derived_clock(monkeypatch, when: datetime) -> dict:
    """The derived path's clocks: `index_service.time` (Tier-1 stamps and the build's one
    `now`) and the close cycle."""
    from app.services.ticker_report_cache import current_close_cycle_start as real_cycle

    clock = {"now": when}
    monkeypatch.setattr(
        M, "time", type("T", (), {"time": staticmethod(lambda: clock["now"].timestamp()),
                                  "monotonic": staticmethod(_time.monotonic)}))
    monkeypatch.setattr(M, "current_close_cycle_start",
                        lambda now=None: real_cycle(now or clock["now"]))
    return clock


def _derived_svc(clock, *, tier2=None, on_history=None):
    """An IndexService whose history and Tier 2 are local; Tier 2 judges freshness by the
    WRITE stamp exactly as `_tier2_get` does in production."""
    svc = IndexService.__new__(IndexService)
    store = tier2 if tier2 is not None else {}
    calls = {"history": 0, "puts": []}

    def _tier2_get(symbol, category):
        row = store.get((symbol, category))
        if row is None:
            return None
        written, payload = row
        return payload if IndexService._tier2_is_fresh(category, written, clock["now"]) else None

    def _tier2_put(symbol, category, payload):
        calls["puts"].append(payload)
        store[(symbol, category)] = (clock["now"], payload)

    async def _hist(symbol):
        calls["history"] += 1
        if on_history:
            on_history()
        return _year_end_rows()

    svc._tier2_get, svc._tier2_put, svc._get_history = _tier2_get, _tier2_put, _hist
    return svc, store, calls


def test_a_bundle_computed_dec31_and_stamped_jan1_is_a_miss_on_jan1(monkeypatch):
    """The finding's race: the build's clock read is 23:59:59.9 on Dec 31 (the whole
    year's return), the history await lands past midnight, so both writes are stamped
    Jan 1. The write-time checks alone accept it on Jan 1; the stored year does not."""
    clock = _freeze_derived_clock(monkeypatch, _et(2026, 12, 31, 23, 59, 59, 900_000))

    def _slow_history():
        clock["now"] = _et(2027, 1, 1, 0, 0, 0, 100_000)

    svc, store, calls = _derived_svc(clock, on_history=_slow_history)
    first = asyncio.run(svc._get_derived("^GSPC"))
    # One clock read for the build: the YTD and its recorded year agree with each other.
    assert first["ytd_et_year"] == 2026
    assert first["ytd_return"] == pytest.approx(_full_2026_ytd())
    written = store[("^GSPC", "derived")][0]
    assert written.astimezone(ET).year == 2027, "the harness must stamp the write on Jan 1"

    clock["now"] = _et(2027, 1, 1, 10, 0)
    # The residual hole, documented: by the write stamp alone the row is still fresh.
    assert M._cache_get_settled("idx:derived:^GSPC", year_aware=True) is not None
    assert IndexService._tier2_is_fresh("derived", written, clock["now"]) is True

    second = asyncio.run(svc._get_derived("^GSPC"))
    assert second["ytd_return"] == 0.0, "served last year's full return under 'YTD'"
    assert second["ytd_et_year"] == 2027
    assert calls["history"] == 2
    assert calls["puts"][-1]["ytd_et_year"] == 2027


def test_a_cold_process_refuses_the_same_bundle_from_tier2(monkeypatch):
    """Tier 1 empty (another process, a redeploy): the Jan-1-stamped Tier-2 row whose YTD
    is 2026's must be rebuilt, never copied into Tier 1."""
    clock = _freeze_derived_clock(monkeypatch, _et(2027, 1, 1, 10, 0))
    stale = {"ytd_return": 18.2, "avg_50": 1.0, "ytd_et_year": 2026}
    tier2 = {("^GSPC", "derived"): (_et(2027, 1, 1, 0, 0, 0, 100_000), stale)}
    svc, _, calls = _derived_svc(clock, tier2=tier2)
    out = asyncio.run(svc._get_derived("^GSPC"))
    assert out["ytd_return"] == 0.0 and out["ytd_et_year"] == 2027
    assert calls["history"] == 1
    assert M._cache_get("idx:derived:^GSPC")["ytd_et_year"] == 2027


@pytest.mark.parametrize("tier", ["tier1", "tier2"])
def test_an_old_bundle_without_the_year_is_a_one_time_rebuild(monkeypatch, tier):
    clock = _freeze_derived_clock(monkeypatch, _et(2026, 12, 22, 19, 0))
    old = {"ytd_return": 18.2, "avg_50": 1.0}
    tier2 = {}
    if tier == "tier1":
        M._cache_set("idx:derived:^GSPC", old, M._DERIVED_TTL)
    else:
        tier2[("^GSPC", "derived")] = (clock["now"], old)
    svc, _, calls = _derived_svc(clock, tier2=tier2)
    out = asyncio.run(svc._get_derived("^GSPC"))
    assert out["ytd_et_year"] == 2026 and out["ytd_return"] != 18.2
    again = asyncio.run(svc._get_derived("^GSPC"))
    assert again == out
    assert calls["history"] == 1, "the rebuilt bundle was not served on the next request"


def test_a_matching_bundle_is_served_from_tier1_without_a_history_read(monkeypatch):
    clock = _freeze_derived_clock(monkeypatch, _et(2026, 12, 22, 19, 0))
    good = {"ytd_return": 17.5, "avg_50": 1.0, "ytd_et_year": 2026}
    M._cache_set("idx:derived:^GSPC", good, M._DERIVED_TTL)
    svc, _, calls = _derived_svc(clock)
    assert asyncio.run(svc._get_derived("^GSPC")) == good
    assert calls["history"] == 0


def test_a_matching_tier2_bundle_is_served_and_warms_tier1(monkeypatch):
    clock = _freeze_derived_clock(monkeypatch, _et(2026, 12, 22, 19, 0))
    good = {"ytd_return": 17.5, "avg_50": 1.0, "ytd_et_year": 2026}
    svc, _, calls = _derived_svc(
        clock, tier2={("^GSPC", "derived"): (_et(2026, 12, 22, 18, 30), good)})
    assert asyncio.run(svc._get_derived("^GSPC")) == good
    assert calls["history"] == 0
    assert M._cache_get("idx:derived:^GSPC") == good


@pytest.mark.parametrize("junk", [True, "2026", 2026.0, None, -1, 2025, 2027])
@pytest.mark.parametrize("tier", ["tier1", "tier2"])
def test_a_junk_or_wrong_year_is_a_miss(monkeypatch, junk, tier):
    clock = _freeze_derived_clock(monkeypatch, _et(2026, 12, 22, 19, 0))
    bad = {"ytd_return": 18.2, "avg_50": 1.0, "ytd_et_year": junk}
    tier2 = {}
    if tier == "tier1":
        M._cache_set("idx:derived:^GSPC", bad, M._DERIVED_TTL)
    else:
        tier2[("^GSPC", "derived")] = (clock["now"], bad)
    svc, _, calls = _derived_svc(clock, tier2=tier2)
    out = asyncio.run(svc._get_derived("^GSPC"))
    assert out["ytd_et_year"] == 2026 and out is not bad
    assert calls["history"] == 1


def test_a_year_miss_is_logged_with_the_symbol(monkeypatch, caplog):
    clock = _freeze_derived_clock(monkeypatch, _et(2027, 1, 1, 10, 0))
    M._cache_set("idx:derived:^DJI", {"ytd_return": 3.0, "ytd_et_year": 2026},
                 M._DERIVED_TTL)
    svc, _, _ = _derived_svc(clock)
    with caplog.at_level(logging.INFO, logger=M.logger.name):
        asyncio.run(svc._get_derived("^DJI"))
    assert any("[derived-ytd-year]" in r.getMessage() and "^DJI" in r.getMessage()
               for r in caplog.records)


@pytest.mark.parametrize("now,year", [
    (_et(2026, 12, 31, 23, 59, 59, 900_000), 2026),
    (_et(2027, 1, 1, 0, 0, 0, 100_000), 2027),
    # 03:00 UTC on Jan 1 is still Dec 31 in New York: the ET year, never the UTC year.
    (datetime(2027, 1, 1, 3, 0, tzinfo=timezone.utc), 2026),
    # A naive value is UTC.
    (datetime(2027, 1, 1, 3, 0), 2026),
    (datetime(2027, 1, 1, 6, 0), 2027),
])
def test_derive_from_history_records_the_et_year_of_its_own_clock(now, year):
    out = IndexService._derive_from_history(_year_end_rows(), now=now)
    assert out["ytd_et_year"] == year
    expected = _full_2026_ytd() if year == 2026 else 0.0
    assert out["ytd_return"] == pytest.approx(expected)


def test_derive_from_history_without_a_clock_reads_the_module_clock(monkeypatch):
    _freeze_derived_clock(monkeypatch, _et(2027, 1, 1, 9, 0))
    out = IndexService._derive_from_history(_year_end_rows())
    assert out["ytd_et_year"] == 2027 and out["ytd_return"] == 0.0


def test_an_empty_history_still_names_its_year_and_is_not_persisted(monkeypatch):
    clock = _freeze_derived_clock(monkeypatch, _et(2026, 12, 22, 19, 0))
    svc = IndexService.__new__(IndexService)
    puts = []
    svc._tier2_get = lambda *a: None
    svc._tier2_put = lambda *a: puts.append(a)

    async def _empty(symbol):
        return []

    svc._get_history = _empty
    out = asyncio.run(svc._get_derived("^GSPC"))
    assert out["ytd_return"] is None and out["ytd_et_year"] == 2026
    assert puts == [] and M._cache_get("idx:derived:^GSPC") is None
    assert clock["now"].year == 2026
