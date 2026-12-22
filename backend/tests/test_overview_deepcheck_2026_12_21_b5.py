"""Index detail OVERVIEW tab — 2026-12-21 deep check, cluster B5 (`index_service`).

Each block pins one confirmed defect and its outliers. Every network leg is stubbed: the
FMP read behind the session Open / High / Low is `stock_overview_service.session_ohl_for`,
patched on its SOURCE module because `_get_session_ohl` imports it lazily on every call.

1. index-overview-01 — Open / Day High / Day Low read "—" on every index screen, all day:
   the profile-backed quote has no such keys. Now filled from the proxy fund's session.
2. index-overview-02 — "Avg. Volume (30D)" showed the profile's `averageVolume` (the
   stock screen's "(3M)" figure); the measured 30-session mean was a dead fallback.
3. index-overview-03 — the derived bundle (with its build-time `ytd_return`) stayed
   "fresh" across Jan 1, so last year's full return showed as "YTD".
4. index-overview-04 / -07 — a -0.004% return rounded to -0.0 ("+-0.00%" on iOS), and one
   Infinity close made the 200-day average `inf` ("infT").
5. index-overview-08 — "Index Constituents" printed "3000" beside the profile's "3,000".
"""
import asyncio
import logging
import math
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.services import index_service as M
from app.services.index_service import IndexService, _compute_average

ET = ZoneInfo("America/New_York")
DASH = "—"


# ── shared helpers ────────────────────────────────────────────────────────────

def _svc(quote, *, derived=None, ohl=None, history=None, constituents=None):
    """A real IndexService with only its fan-out stubbed — the assembly under test is live.

    `ohl=None` leaves the REAL `_get_session_ohl` in place (no `fmp` attribute, so its
    upstream read fails and must degrade to `{}`).
    """
    M._cache.clear()
    M._inflight.clear()
    svc = IndexService.__new__(IndexService)

    async def _quote(symbol): return quote
    async def _hist(symbol): return history or []
    async def _chart(symbol, chart_range, interval): return []
    async def _sector(): return []
    async def _const(symbol, fallback=0):
        return fallback if constituents is None else constituents
    async def _derived(symbol): return derived or {}
    async def _pe(): return 0
    async def _pe_basis(): return {}
    async def _stories(**_kw): return ("", "", [])   # the only Supabase/Gemini leg left

    svc._get_quote, svc._get_history, svc._get_chart = _quote, _hist, _chart
    svc._get_sector_performance, svc._get_constituent_count = _sector, _const
    svc._get_derived, svc._get_pe, svc._get_pe_basis = _derived, _pe, _pe_basis
    svc._generate_ai_stories = _stories
    if ohl is not None:
        async def _ohl(symbol): return ohl
        svc._get_session_ohl = _ohl
    return svc


def _stats(resp):
    return {s.label: s.value for g in resp.key_statistics_groups for s in g.statistics}


def _build(svc, symbol="^GSPC"):
    return asyncio.run(svc._build_index_detail(symbol, chart_range="3M", interval=None))


_QUOTE = {"price": 770.12, "change": 1.0, "changePercentage": 0.13, "previousClose": 769.12}


@pytest.fixture(autouse=True)
def _clean_module_state():
    M._cache.clear()
    M._inflight.clear()
    yield
    M._cache.clear()
    M._inflight.clear()


# ── 1. index-overview-01: the session Open / Day High / Day Low ──────────────

def test_the_session_ohl_fills_the_three_rows(monkeypatch):
    from app.utils import market_hours as mh

    # Pinned OUTSIDE regular hours: in a regular session the live price (770.12, above
    # this range) widens Day High (2026-12-22, backend-assets-1), so on the wall clock
    # this test failed from 09:30 to 16:00 ET. The widening has its own tests in
    # tests/test_overview_final_2026_12_22_index_commodity.py.
    _freeze_session(monkeypatch, date(2026, 12, 21), mh.SESSION_AFTERHOURS)
    quote = dict(_QUOTE)
    r = _build(_svc(quote, ohl={"open": 700.5, "dayHigh": 705.0, "dayLow": 699.25}))
    s = _stats(r)
    assert (s["Open"], s["Day High"], s["Day Low"]) == ("700.50", "705.00", "699.25")
    # The quote `_get_quote` hands out is the CACHED dict shared by every range pill.
    assert "open" not in quote and "dayHigh" not in quote and "dayLow" not in quote, (
        "the session OHL was merged into the shared cached quote instead of a copy"
    )


def test_a_partial_session_ohl_fills_only_what_it_has(monkeypatch):
    """`_ohl_fields` drops an inconsistent open but keeps the range: absent stays "—"."""
    from app.utils import market_hours as mh

    # Pinned outside regular hours, as above (backend-assets-1 widens in a regular session).
    _freeze_session(monkeypatch, date(2026, 12, 21), mh.SESSION_AFTERHOURS)
    s = _stats(_build(_svc(dict(_QUOTE), ohl={"dayHigh": 705.0, "dayLow": 699.25})))
    assert (s["Open"], s["Day High"], s["Day Low"]) == (DASH, "705.00", "699.25")


def test_no_session_ohl_keeps_the_honest_dash():
    s = _stats(_build(_svc(dict(_QUOTE), ohl={})))
    assert (s["Open"], s["Day High"], s["Day Low"]) == (DASH, DASH, DASH)


@pytest.mark.parametrize("junk", [
    {"open": float("nan"), "dayHigh": float("inf"), "dayLow": -1.0},
    {"open": "abc", "dayHigh": None, "dayLow": 0.0},
])
def test_a_poisoned_session_ohl_never_renders_a_wrong_number(junk):
    """Defence in depth: `_q_opt` re-checks finiteness, `_fmt` em-dashes None."""
    s = _stats(_build(_svc(dict(_QUOTE), ohl=junk)))
    assert s["Open"] == DASH and s["Day High"] == DASH
    assert "nan" not in s["Open"].lower() and "inf" not in s["Day High"].lower()


def test_the_real_leg_degrades_when_the_upstream_read_fails():
    """The existing stubs never set `fmp`: the REAL leg must still return `{}`, so the
    gather (no `return_exceptions=True`) cannot take the screen down."""
    s = _stats(_build(_svc(dict(_QUOTE))))   # real `_get_session_ohl`
    assert (s["Open"], s["Day High"], s["Day Low"]) == (DASH, DASH, DASH)


class _OhlSpy:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    async def __call__(self, fmp, ticker, **kw):
        self.calls.append((fmp, ticker))
        r = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(r, BaseException):
            raise r
        return r


def _freeze_session(monkeypatch, day: date, phase: str):
    """Pin the session clock where `session_ohl_for` reads it — `stock_overview_service`'s
    own bindings — which is also where `_get_session_ohl` now builds its cache key, so a
    test can never key one session and fetch another."""
    from app.services import stock_overview_service as sos

    monkeypatch.setattr(sos, "session_trading_date", lambda now=None: day)
    monkeypatch.setattr(sos, "session_phase", lambda now=None: phase)


def _bare():
    svc = IndexService.__new__(IndexService)
    svc.fmp = object()
    return svc


def test_session_ohl_asks_the_proxy_fund_once_per_ttl(monkeypatch):
    from app.services import stock_overview_service as sos
    from app.utils import market_hours as mh

    _freeze_session(monkeypatch, date(2026, 12, 21), mh.SESSION_REGULAR)
    spy = _OhlSpy({"open": 700.5, "dayHigh": 705.0, "dayLow": 699.25})
    monkeypatch.setattr(sos, "session_ohl_for", spy)
    svc = _bare()

    first = asyncio.run(svc._get_session_ohl("^GSPC"))
    second = asyncio.run(svc._get_session_ohl("^GSPC"))
    assert first == second == {"open": 700.5, "dayHigh": 705.0, "dayLow": 699.25}
    assert spy.calls == [(svc.fmp, "SPY")], "asked the index symbol, not its proxy, or twice"
    assert M._OHL_TTL >= 120, "each miss costs up to two FMP reads in the session"


def test_session_ohl_cache_expires_after_its_ttl(monkeypatch):
    from app.services import stock_overview_service as sos
    from app.utils import market_hours as mh

    _freeze_session(monkeypatch, date(2026, 12, 21), mh.SESSION_REGULAR)
    spy = _OhlSpy({"open": 1.0, "dayHigh": 2.0, "dayLow": 0.5})
    monkeypatch.setattr(sos, "session_ohl_for", spy)
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(M, "time", type("T", (), {"time": staticmethod(lambda: clock["t"])}))
    svc = _bare()

    asyncio.run(svc._get_session_ohl("^DJI"))
    clock["t"] += M._OHL_TTL - 1
    asyncio.run(svc._get_session_ohl("^DJI"))
    assert len(spy.calls) == 1
    clock["t"] += 2
    asyncio.run(svc._get_session_ohl("^DJI"))
    assert len(spy.calls) == 2
    assert spy.calls[0][1] == "DIA"


def test_the_0930_turn_never_serves_yesterdays_range_as_todays(monkeypatch):
    """Pre-market describes the PREVIOUS session; the key carries that date, so the
    first regular-session read is a miss, not a 120 s replay of yesterday's range."""
    from app.services import stock_overview_service as sos
    from app.utils import market_hours as mh

    yesterday = {"open": 690.0, "dayHigh": 695.0, "dayLow": 688.0}
    today = {"open": 700.5, "dayHigh": 701.0, "dayLow": 699.0}
    spy = _OhlSpy(yesterday, today)
    monkeypatch.setattr(sos, "session_ohl_for", spy)
    svc = _bare()

    _freeze_session(monkeypatch, date(2026, 12, 22), mh.SESSION_PREMARKET)   # Tue 09:29
    assert asyncio.run(svc._get_session_ohl("^GSPC")) == yesterday
    _freeze_session(monkeypatch, date(2026, 12, 22), mh.SESSION_REGULAR)     # Tue 09:30
    assert asyncio.run(svc._get_session_ohl("^GSPC")) == today
    assert len(spy.calls) == 2


def test_an_unprofiled_index_makes_no_call(monkeypatch):
    from app.services import stock_overview_service as sos

    spy = _OhlSpy({"open": 1.0})
    monkeypatch.setattr(sos, "session_ohl_for", spy)
    assert asyncio.run(_bare()._get_session_ohl("^RUT")) == {}
    assert spy.calls == []


def test_a_failure_degrades_loudly_and_is_not_cached(monkeypatch, caplog):
    from app.services import stock_overview_service as sos
    from app.utils import market_hours as mh

    _freeze_session(monkeypatch, date(2026, 12, 21), mh.SESSION_REGULAR)
    good = {"open": 700.5, "dayHigh": 705.0, "dayLow": 699.25}
    spy = _OhlSpy(RuntimeError("fmp down"), good)
    monkeypatch.setattr(sos, "session_ohl_for", spy)
    svc = _bare()

    with caplog.at_level(logging.WARNING, logger=M.logger.name):
        assert asyncio.run(svc._get_session_ohl("^IXIC")) == {}
    msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("[ohl-unavailable]" in m and "^IXIC" in m and "ONEQ" in m
               and "RuntimeError" in m for m in msgs), msgs
    # Not cached: the very next request tries again and gets the real range.
    assert asyncio.run(svc._get_session_ohl("^IXIC")) == good
    assert len(spy.calls) == 2


def test_a_failed_leg_still_builds_the_screen(monkeypatch):
    from app.services import stock_overview_service as sos

    async def _boom(fmp, ticker, **kw):
        raise RuntimeError("fmp down")

    monkeypatch.setattr(sos, "session_ohl_for", _boom)
    svc = _svc(dict(_QUOTE))     # real `_get_session_ohl`
    svc.fmp = object()
    r = _build(svc)
    assert r.current_price == pytest.approx(770.12)
    s = _stats(r)
    assert (s["Open"], s["Day High"], s["Day Low"]) == (DASH, DASH, DASH)


def test_a_non_dict_answer_is_unknown_and_not_cached(monkeypatch):
    from app.services import stock_overview_service as sos
    from app.utils import market_hours as mh

    _freeze_session(monkeypatch, date(2026, 12, 21), mh.SESSION_REGULAR)
    spy = _OhlSpy(["not", "a", "dict"], {"open": 1.0, "dayHigh": 2.0, "dayLow": 0.5})
    monkeypatch.setattr(sos, "session_ohl_for", spy)
    svc = _bare()
    assert asyncio.run(svc._get_session_ohl("^GSPC")) == {}
    assert asyncio.run(svc._get_session_ohl("^GSPC")) == {"open": 1.0, "dayHigh": 2.0,
                                                           "dayLow": 0.5}


def test_a_legitimate_empty_answer_is_cached_like_a_hit(monkeypatch):
    """No bars yet at 09:31 is an answer, not an outage — asked once per TTL."""
    from app.services import stock_overview_service as sos
    from app.utils import market_hours as mh

    _freeze_session(monkeypatch, date(2026, 12, 21), mh.SESSION_REGULAR)
    spy = _OhlSpy({})
    monkeypatch.setattr(sos, "session_ohl_for", spy)
    svc = _bare()
    assert asyncio.run(svc._get_session_ohl("^GSPC")) == {}
    assert asyncio.run(svc._get_session_ohl("^GSPC")) == {}
    assert len(spy.calls) == 1


def test_the_key_follows_the_clock_session_ohl_for_reads(monkeypatch):
    """The key is built from `stock_overview_service`'s clock bindings — the ones
    `session_ohl_for` itself reads. Moving ONLY those bindings across 09:30 must move the
    key too (a key read from another binding would replay the pre-market range)."""
    from app.services import stock_overview_service as sos
    from app.utils import market_hours as mh

    spy = _OhlSpy({"open": 1.0, "dayHigh": 2.0, "dayLow": 0.5})
    monkeypatch.setattr(sos, "session_ohl_for", spy)
    svc = _bare()
    _freeze_session(monkeypatch, date(2026, 12, 22), mh.SESSION_PREMARKET)
    asyncio.run(svc._get_session_ohl("^GSPC"))
    _freeze_session(monkeypatch, date(2026, 12, 22), mh.SESSION_REGULAR)
    asyncio.run(svc._get_session_ohl("^GSPC"))
    assert len(spy.calls) == 2
    assert sorted(k for k in M._cache if k.startswith("idx:ohl:")) == [
        "idx:ohl:^GSPC:2026-12-21", "idx:ohl:^GSPC:2026-12-22",
    ]


# ── 1b. what the new leg costs, measured on the full build (REAL session_ohl_for) ──

_SESSION = date(2026, 12, 21)   # a Monday, regular hours (pinned below)


def _counting_fmp(eod_last_day: date):
    """An FMP fake that tells the full daily history apart from the session-OHL EOD window
    (≤ 10 days wide) — the distinction the call-budget pins in
    `test_detail_screen_outliers` need. `eod_last_day` is the newest EOD row FMP has
    written: `_SESSION` once its row is in, the day before while it is not."""
    from datetime import timedelta

    calls = {"quote": 0, "hist": 0, "eod_window": 0, "sectors": 0, "constituents": 0,
             "intraday": 0}

    def _rows(last: date, n: int):
        return [
            {"date": (last - timedelta(days=n - 1 - i)).isoformat(),
             "open": 600.0 + i, "high": 610.0 + i, "low": 595.0 + i, "close": 605.0 + i,
             "volume": 1_000_000}
            for i in range(n)
        ]

    class _FMP:
        async def get_stock_price_quote(self, sym):
            calls["quote"] += 1
            return {"price": 770.12, "change": 1.0, "changePercentage": 0.13,
                    "previousClose": 769.12}

        async def get_historical_prices(self, sym, f, t):
            span = (date.fromisoformat(str(t)[:10]) - date.fromisoformat(str(f)[:10])).days
            if span <= 10:
                calls["eod_window"] += 1
                assert sym == "SPY", f"the session OHL asked {sym}, not the proxy fund"
                assert str(t)[:10] == _SESSION.isoformat()
                return list(reversed(_rows(eod_last_day, 6)))   # FMP: newest first
            calls["hist"] += 1
            return _rows(date.today(), 400)

        async def get_sector_performance(self):
            calls["sectors"] += 1
            return [{"sector": "Technology", "changesPercentage": 1.2}]

        async def get_index_constituents(self, sym):
            calls["constituents"] += 1
            return [{"symbol": f"T{i}"} for i in range(503)]

        async def get_intraday_prices(self, *a, **k):
            calls["intraday"] += 1
            day = _SESSION.isoformat()
            return [
                # 08:00 is pre-market: its 900 high is NOT the session's Day High.
                {"date": f"{day} 08:00:00", "open": 650, "high": 900, "low": 640,
                 "close": 655, "volume": 10},
                {"date": f"{day} 09:30:00", "open": 700.5, "high": 702.0, "low": 699.25,
                 "close": 701.0, "volume": 1000},
                {"date": f"{day} 10:00:00", "open": 701.0, "high": 705.0, "low": 700.0,
                 "close": 704.0, "volume": 1000},
            ]

    return _FMP(), calls


async def _browse_seven_ranges(monkeypatch, eod_last_day: date, *, ohl_leg: bool):
    from _price_fakes import MoversFromFMPFake, PriceFromFMPFake
    from app.services import stock_overview_service as sos
    from app.utils import market_hours as mh

    M._cache.clear()
    M._inflight.clear()
    _freeze_session(monkeypatch, _SESSION, mh.SESSION_REGULAR)
    store: dict = {}
    monkeypatch.setattr(IndexService, "_tier2_get",
                        staticmethod(lambda sym, cat: store.get(f"{sym}:{cat}")))
    monkeypatch.setattr(IndexService, "_tier2_put",
                        staticmethod(lambda sym, cat, p: store.__setitem__(f"{sym}:{cat}", p)))
    svc = IndexService.__new__(IndexService)
    svc.fmp, calls = _counting_fmp(eod_last_day)
    svc.price = PriceFromFMPFake(svc.fmp)
    monkeypatch.setattr(M, "get_market_movers_service", lambda: MoversFromFMPFake(svc.fmp))
    monkeypatch.setattr(M, "_compute_index_pe_from_sectors", lambda: 21.0)
    monkeypatch.setattr(M, "_compute_index_pe_basis",
                        lambda: {"sectors": 11, "history": {"avg": 22.1, "years": 10,
                                                            "first_year": 2016,
                                                            "last_year": 2025}})
    monkeypatch.setattr(M, "is_entitled", lambda path: True)

    async def _stories(self, **kw):
        return ("", "", [])

    monkeypatch.setattr(IndexService, "_generate_ai_stories", _stories)
    if not ohl_leg:
        async def _none(symbol):
            return {}
        svc._get_session_ohl = _none
    # `session_ohl_for` itself is the REAL one: only its clock is pinned.
    assert getattr(sos.session_ohl_for, "__module__", "") == sos.__name__
    last = None
    for rng in ["1D", "1W", "3M", "6M", "1Y", "5Y", "ALL"]:
        last = await svc.get_index_detail("^GSPC", chart_range=rng)
    return calls, _stats(last)


@pytest.mark.asyncio
async def test_the_leg_costs_one_short_eod_read_per_ttl_when_the_row_is_written(monkeypatch):
    """FMP delta of the fix, per index per `_OHL_TTL`: ONE 7-day EOD-window read, never a
    second full-history fetch, and no 5-minute read once the session's EOD row exists."""
    base, base_stats = await _browse_seven_ranges(monkeypatch, _SESSION, ohl_leg=False)
    real, stats = await _browse_seven_ranges(monkeypatch, _SESSION, ohl_leg=True)

    assert base["eod_window"] == 0 and base_stats["Open"] == DASH
    delta = {k: real[k] - base[k] for k in real}
    assert delta == {"quote": 0, "hist": 0, "eod_window": 1, "sectors": 0,
                     "constituents": 0, "intraday": 0}, delta
    assert real["hist"] == 1, "the full history was fetched twice"
    # The fake's last EOD row (i = 5 of 6): open 605, high 615, low 600. The live price
    # (770.12) sits above that high in a pinned REGULAR session, so Day High is widened to
    # the price (2026-12-22, backend-assets-1); Open and Day Low still pin the EOD row.
    assert (stats["Open"], stats["Day High"], stats["Day Low"]) == \
        ("605.00", "770.12", "600.00")
    # The widening masks the high `session_ohl_for` derived, so pin that high where it is
    # cached: a wrong high below the live price (e.g. a leaked bar) would show the same
    # "770.12" above, but not here.
    ohl = M._cache[f"idx:ohl:^GSPC:{_SESSION.isoformat()}"][1]
    assert ohl == {"open": 605.0, "dayHigh": 615.0, "dayLow": 600.0}, ohl


@pytest.mark.asyncio
async def test_the_leg_adds_one_5min_read_while_the_eod_row_is_not_written(monkeypatch):
    """Mid-session the session's EOD row does not exist yet: one single-day 5-minute
    read, regular hours only (the 08:00 pre-market 900 high is not the Day High)."""
    base, _ = await _browse_seven_ranges(monkeypatch, date(2026, 12, 18), ohl_leg=False)
    real, stats = await _browse_seven_ranges(monkeypatch, date(2026, 12, 18), ohl_leg=True)

    delta = {k: real[k] - base[k] for k in real}
    assert delta == {"quote": 0, "hist": 0, "eod_window": 1, "sectors": 0,
                     "constituents": 0, "intraday": 1}, delta
    # Bars high 705 (the 08:00 pre-market 900 is excluded — it would show as "900.00");
    # the live 770.12 sits above it in a pinned REGULAR session, so Day High is widened
    # to the price (2026-12-22, backend-assets-1). Open and Day Low pin the 5-minute bars.
    assert (stats["Open"], stats["Day High"], stats["Day Low"]) == \
        ("700.50", "770.12", "699.25")
    # The widening masks the bars' own high, so pin it where it is cached: a leaked
    # pre-market bar between 705 and 770.12 would still show "770.12" above, not here.
    ohl = M._cache[f"idx:ohl:^GSPC:{_SESSION.isoformat()}"][1]
    assert ohl == {"open": 700.5, "dayHigh": 705.0, "dayLow": 699.25}, ohl


# ── 2. index-overview-02: Avg. Volume (30D) is the measured mean first ────────

def test_the_measured_30_day_mean_wins_over_the_profile_figure():
    s = _stats(_build(_svc({**_QUOTE, "avgVolume": 80_000_000},
                           derived={"avg_volume_30d": 60_000_000})))
    assert s["Avg. Volume (30D)"] == "60.0M"
    assert "Avg. Volume" not in s


def test_no_measured_mean_falls_back_under_an_honest_label():
    """`_derive_from_history` emits 0 for "no volumes": 0 is unknown, and the profile's
    figure (the stock screen's "(3M)") must not claim a 30-day window."""
    s = _stats(_build(_svc({**_QUOTE, "avgVolume": 80_000_000},
                           derived={"avg_volume_30d": 0})))
    assert s.get("Avg. Volume") == "80.0M"
    assert "Avg. Volume (30D)" not in s


@pytest.mark.parametrize("derived_vol", [0, None, -5, float("nan"), float("inf"), "junk"])
@pytest.mark.parametrize("quote_vol", [None, 0, -1, float("nan")])
def test_no_usable_volume_anywhere_is_a_dash_never_zero(derived_vol, quote_vol):
    quote = dict(_QUOTE)
    if quote_vol is not None:
        quote["avgVolume"] = quote_vol
    s = _stats(_build(_svc(quote, derived={"avg_volume_30d": derived_vol})))
    assert s["Avg. Volume (30D)"] == DASH


@pytest.mark.parametrize("derived_vol", [0, None, float("nan"), -5])
def test_a_junk_measured_mean_falls_back_to_the_profile(derived_vol):
    s = _stats(_build(_svc({**_QUOTE, "avgVolume": 80_000_000},
                           derived={"avg_volume_30d": derived_vol})))
    assert s["Avg. Volume"] == "80.0M"


def _vol_rows(vols):
    return [{"date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}", "close": 100.0, "volume": v}
            for i, v in enumerate(vols)]


def test_a_full_30_session_window_is_the_measured_mean():
    assert IndexService._derive_from_history(_vol_rows([2_000_000] * 30))[
        "avg_volume_30d"] == 2_000_000


def test_the_window_is_the_last_30_rows_only():
    rows = _vol_rows([9_000_000_000] * 10 + [1_000_000] * 30)
    assert IndexService._derive_from_history(rows)["avg_volume_30d"] == 1_000_000


def test_a_thin_window_is_unknown_not_a_30_day_mean():
    """Promoted to the row's first source, the measured mean must really be ~30 sessions:
    19 usable volumes (the rest NaN / 0 / junk) is unknown (0), and the build then shows
    the profile figure under a plain label — never a "30-day" mean of a few sessions."""
    floor = M._AVG_VOLUME_MIN_SESSIONS
    junk = [float("nan"), 0, None, "x", -1, float("inf")]
    thin = [5_000_000] * (floor - 1) + [junk[i % len(junk)] for i in range(30 - floor + 1)]
    assert len(thin) == 30
    assert IndexService._derive_from_history(_vol_rows(thin))["avg_volume_30d"] == 0
    ok = [5_000_000] * floor + [float("nan")] * (30 - floor)
    assert IndexService._derive_from_history(_vol_rows(ok))["avg_volume_30d"] == 5_000_000
    # A short history (a handful of sessions) is thin too.
    assert IndexService._derive_from_history(_vol_rows([5_000_000] * 5))["avg_volume_30d"] == 0


def test_a_thin_window_reaches_the_screen_as_the_profile_figure():
    derived = IndexService._derive_from_history(_vol_rows([5_000_000] * 5))
    s = _stats(_build(_svc({**_QUOTE, "avgVolume": 80_000_000}, derived=derived)))
    assert s.get("Avg. Volume") == "80.0M" and "Avg. Volume (30D)" not in s


# ── 3. index-overview-03: YTD is year-aware, in the ET year ───────────────────

def _et(*a):
    return datetime(*a, tzinfo=ET).astimezone(timezone.utc)


def test_a_derived_row_from_last_year_is_stale_on_new_years_day():
    # Thu Dec 31 2026 19:00 ET (already Jan 1 in UTC) → Fri Jan 1 2027 10:00 ET (holiday):
    # the same close cycle (Dec 31 18:00 ET), but a different YTD year.
    assert IndexService._tier2_is_fresh(
        "derived", _et(2026, 12, 31, 19, 0), _et(2027, 1, 1, 10, 0)) is False


def test_the_weekend_new_year_boundary_is_stale_through_monday():
    # Fri Dec 31 2027 19:00 ET → Mon Jan 3 2028 11:00 ET: the cycle started Fri 18:00
    # holds until Mon 18:00, so the old rule served last year's YTD through Monday.
    assert IndexService._tier2_is_fresh(
        "derived", _et(2027, 12, 31, 19, 0), _et(2028, 1, 3, 11, 0)) is False


def test_the_year_is_the_et_year_not_utc():
    # Both instants are Jan 1 2027 in UTC; in ET the row is from Dec 31. A UTC year check
    # would call this fresh.
    assert IndexService._tier2_is_fresh(
        "derived", _et(2026, 12, 31, 19, 30), _et(2027, 1, 1, 0, 30)) is False
    # Both on Dec 31 ET, same cycle (one of them already Jan 1 in UTC): still fresh.
    assert IndexService._tier2_is_fresh(
        "derived", _et(2026, 12, 31, 18, 30), _et(2026, 12, 31, 21, 0)) is True


def test_same_year_freshness_is_unchanged():
    assert IndexService._tier2_is_fresh(
        "derived", _et(2026, 12, 15, 19, 0), _et(2026, 12, 16, 10, 0)) is True
    assert IndexService._tier2_is_fresh(   # previous cycle → stale, as before
        "derived", _et(2026, 12, 15, 17, 0), _et(2026, 12, 16, 10, 0)) is False


def test_charts_are_not_year_bound():
    """Only `derived` carries a YTD; a 1Y chart built Dec 31 is still right on Jan 1."""
    assert IndexService._tier2_is_fresh(
        "chart:1Y:daily", _et(2026, 12, 31, 19, 0), _et(2027, 1, 1, 10, 0)) is True


def _freeze_index_clock(monkeypatch, when_utc: datetime):
    """Freeze the three clocks the derived path reads: Tier-1 write/read time, the close
    cycle, and the YTD helper's `now`."""
    import time as _time
    from app.services.ticker_report_cache import current_close_cycle_start as real_cycle

    clock = {"now": when_utc}
    monkeypatch.setattr(
        M, "time", type("T", (), {"time": staticmethod(lambda: clock["now"].timestamp()),
                                  "monotonic": staticmethod(_time.monotonic)}))
    monkeypatch.setattr(M, "current_close_cycle_start",
                        lambda now=None: real_cycle(now or clock["now"]))
    real_ytd = M._compute_ytd_return
    monkeypatch.setattr(M, "_compute_ytd_return",
                        lambda prices, now=None: real_ytd(prices, now or clock["now"]))
    return clock


def test_a_tier1_derived_bundle_from_last_year_is_a_miss(monkeypatch):
    clock = _freeze_index_clock(monkeypatch, _et(2026, 12, 31, 19, 0))
    key = "idx:derived:^GSPC"
    M._cache_set(key, {"ytd_return": 18.2}, M._DERIVED_TTL)
    M._cache_set("idx:hist:^GSPC", [{"date": "2026-12-31", "close": 1.0}], M._HISTORY_TTL)
    clock["now"] = _et(2026, 12, 31, 23, 0)            # same ET year: still served
    assert M._cache_get_settled(key, year_aware=True) == {"ytd_return": 18.2}
    clock["now"] = _et(2027, 1, 1, 0, 30)              # same cycle, within the 12 h TTL
    assert M._cache_get_settled(key, year_aware=True) is None
    # The history is NOT year-bound: last year's settled bars are still this cycle's.
    assert M._cache_get_settled("idx:hist:^GSPC") is not None


def _year_end_rows():
    rows, d, close = [], date(2025, 12, 1), 100.0
    while d <= date(2026, 12, 31):
        if d.weekday() < 5:
            rows.append({"date": d.isoformat(), "close": close, "volume": 1000})
            close += 0.05
        d = date.fromordinal(d.toordinal() + 1)
    return rows


def test_get_derived_rebuilds_instead_of_serving_last_years_ytd(monkeypatch):
    """End to end: Tier 1 holds the Dec 31 19:00 bundle, Tier 2 holds the same row. On
    Jan 1 10:00 ET both are refused and the rebuild says YTD 0.00 — no session yet."""
    clock = _freeze_index_clock(monkeypatch, _et(2026, 12, 31, 19, 0))
    stale = {"ytd_return": 18.2, "avg_50": 1.0}
    M._cache_set("idx:derived:^GSPC", stale, M._DERIVED_TTL)
    clock["now"] = _et(2027, 1, 1, 6, 0)

    svc = IndexService.__new__(IndexService)
    written = _et(2026, 12, 31, 19, 0)

    def _tier2_get(symbol, category):
        return stale if IndexService._tier2_is_fresh(category, written, clock["now"]) else None

    puts = []
    svc._tier2_get = _tier2_get
    svc._tier2_put = lambda *a: puts.append(a)

    async def _hist(symbol):
        return _year_end_rows()

    svc._get_history = _hist
    out = asyncio.run(svc._get_derived("^GSPC"))
    assert out["ytd_return"] == 0.0, "served last year's full-year return under 'YTD'"
    assert puts and puts[0][1] == "derived" and puts[0][2]["ytd_return"] == 0.0


# ── 4. index-overview-04 / -07: signed zero and the finite average ───────────

def test_a_tiny_negative_return_is_not_minus_zero():
    p = IndexService.__new__(IndexService)._build_performance_periods(
        one_month=-0.004, ytd=None, one_year=None, three_year=None, five_year=None,
        ten_year=None)
    assert math.copysign(1.0, p[0].change_percent) == 1.0
    assert "-0.0" not in p[0].model_dump_json()


def test_a_real_negative_return_keeps_its_sign():
    p = IndexService.__new__(IndexService)._build_performance_periods(
        one_month=-0.006, ytd=None, one_year=None, three_year=None, five_year=None,
        ten_year=None)
    assert p[0].change_percent == -0.01


@pytest.mark.parametrize("junk", [float("nan"), float("inf"), float("-inf"), "abc"])
def test_a_non_finite_period_is_omitted_not_shipped(junk):
    p = IndexService.__new__(IndexService)._build_performance_periods(
        one_month=junk, ytd=1.234, one_year=None, three_year=None, five_year=None,
        ten_year=None)
    assert [x.label for x in p] == ["YTD"]
    assert p[0].change_percent == 1.23


def test_a_tiny_negative_sector_is_not_minus_zero():
    svc = IndexService.__new__(IndexService)

    async def _stories(**_kw): return ("", "", [])
    svc._generate_ai_stories = _stories
    snap = asyncio.run(svc._build_snapshots(
        symbol="^GSPC", pe=0, forward_pe=0, earnings_yield=0,
        sector_raw=[{"sector": "Utilities", "changesPercentage": -0.0041},
                    {"sector": "Energy", "changesPercentage": -0.0061}],
        index_name="S&P 500"))
    by = {s.sector: s.change_percent for s in snap.sector_performance.sectors}
    assert math.copysign(1.0, by["Utilities"]) == 1.0
    assert by["Energy"] == -0.01


def _flat_rows(n=250, close=100.0):
    return [{"date": f"r{i:04d}", "close": close} for i in range(n)]


def test_one_infinity_close_does_not_poison_the_200_day_average():
    rows = _flat_rows()
    rows[-5]["close"] = float("inf")
    avg = _compute_average(rows, 200)
    assert avg is not None and math.isfinite(avg) and avg == pytest.approx(100.0)
    assert IndexService._derive_from_history(rows)["avg_200"] == pytest.approx(100.0)


def test_a_nan_close_is_dropped():
    rows = _flat_rows()
    rows[-1]["close"] = float("nan")
    assert _compute_average(rows, 50) == pytest.approx(100.0)


@pytest.mark.parametrize("bad", [float("inf"), float("nan"), 0.0, -3.0, None, "junk"])
def test_an_all_junk_window_is_none_not_a_number(bad):
    rows = [{"date": f"r{i}", "close": bad} for i in range(200)]
    assert _compute_average(rows, 200) is None
    out = IndexService._derive_from_history(rows)
    assert out["avg_200"] is None and out["avg_50"] is None


def test_an_overflowing_sum_is_none_not_inf():
    rows = [{"date": f"r{i}", "close": 1e308} for i in range(200)]
    assert _compute_average(rows, 200) is None


def test_numeric_strings_and_malformed_rows_do_not_crash_the_average():
    rows = [{"close": "100"}, None, "x", 7, {"close": 200.0}, {"adjClose": 300.0}]
    assert _compute_average(rows, 200) == pytest.approx(200.0)


# ── 5. index-overview-08: constituents are grouped like the profile row ──────

def _constituents_value(n):
    groups = IndexService.__new__(IndexService)._build_key_statistics(
        open_price=None, prev_close=None, day_high=None, day_low=None, year_high=None,
        year_low=None, avg_50=None, avg_200=None, volume=None, avg_volume=None,
        constituents=n)
    return {s.label: s.value for g in groups for s in g.statistics}["Index Constituents"]


@pytest.mark.parametrize("n,expected", [
    (3000, "3,000"), (503, "503"), (30, "30"), (3000.0, "3,000"), (12345678, "12,345,678"),
])
def test_constituents_are_grouped(n, expected):
    assert _constituents_value(n) == expected


@pytest.mark.parametrize("n", [0, -5, None, True, False, float("nan"), 3000.5, "3000"])
def test_no_usable_constituent_count_is_a_dash_never_zero(n):
    assert _constituents_value(n) == DASH


def test_the_nasdaq_screen_shows_the_grouped_count():
    """^IXIC's licence-forced fallback (3000) is the steady state on that screen."""
    s = _stats(_build(_svc(dict(_QUOTE), ohl={}), symbol="^IXIC"))
    assert s["Index Constituents"] == "3,000"
