"""Overview final review, 2026-12-22 — cluster "stock" (backend-stock-1, backend-stock-2).

1. backend-stock-1: a TRANSIENT failure of the shares-float leg (`SharesFloatAfterFailure`, or a
   raised 429 / 5xx) or of the analyst-estimates leg (a raised 429 / 5xx) is served but kept by
   neither fundamentals tier, and the overview built from it is marked incomplete — it used to
   pin Free Float and P/E (FWD) "—" for the whole close cycle. A genuine empty answer, a
   non-list answer or an unlicensed path is FMP's answer and still caches (retrying those
   would re-run the whole ~15-call fan-out on every view).
2. backend-stock-2: the 120 s full-overview cache and its in-flight slot carry the Open / Day
   High / Day Low session (`overview_cache_key`): an overview built at 09:29:55 (the previous
   session's range) is a miss at 09:30:05, a request after the bell never joins a build started
   before it, and a build the bell rang through is served, never cached.

Hermetic: every upstream is stubbed (testing.md). The clock is frozen through the module's own
`session_phase` / `session_trading_date` bindings, as `test_overview_deepcheck_2026_12_21_b1.py`
does: pre-market on 2026-09-16 is "09:29:55", regular is "09:30:05".
"""
from __future__ import annotations

import asyncio
import functools
from datetime import date

import pytest

import app.services.stock_overview_service as sos
from app.integrations.fmp import (
    FMPClient,
    FMPNotEntitledException,
    FMPRateLimitException,
    FMPUnavailableException,
)
from app.services.stock_overview_service import StockOverviewService

from test_stock_overview_cold_path import _priced
from test_stock_overview_event_loop import _neutralise_upstreams, _service

_T = "AAPL"
_MEM_KEY = f"fundamentals:{_T}"
_FLOAT_ROW = {"symbol": _T, "freeFloat": 99.5, "floatShares": 14_800_000_000.0,
              "outstandingShares": 14_900_000_000.0}
_ANALYST_ROWS = [{"symbol": _T, "date": "2099-09-30", "epsAvg": 8.0, "numAnalystsEps": 30}]
_ROWS = [{"date": "2025-06-02", "close": 200.0}, {"date": "2025-06-03", "close": 201.0}]


def _answer(value):
    if isinstance(value, BaseException):
        raise value
    return value


class _FMP:
    """Every leg `_fetch_fundamentals` calls, answering a usable US-stock bundle. ``float_leg``
    and ``analyst_leg`` are answered as given, or RAISED when they are an exception."""

    def __init__(self, *, float_leg=None, analyst_leg=None):
        self.float_leg = dict(_FLOAT_ROW) if float_leg is None else float_leg
        self.analyst_leg = [dict(r) for r in _ANALYST_ROWS] if analyst_leg is None else analyst_leg
        self.fanouts = 0

    async def get_company_profile(self, t):
        self.fanouts += 1
        return {"symbol": t, "companyName": "Apple", "currency": "USD", "country": "US",
                "sector": "Technology", "industry": "Consumer Electronics",
                "isEtf": False, "isFund": False}

    async def get_key_metrics(self, t, period="annual", limit=5):
        return [{"date": "2025-09-27", "marketCap": 3.0e12}]

    async def get_financial_ratios(self, t, period="annual", limit=5):
        return []

    async def get_income_statement(self, t, period="annual", limit=3):
        dates = (["2025-09-27", "2025-06-28", "2025-03-29", "2024-12-28"]
                 if period == "quarter" else ["2025-09-27"])
        return [{"date": d, "period": "Q" if period == "quarter" else "FY",
                 "reportedCurrency": "USD", "eps": 1.5, "epsDiluted": 1.5} for d in dates]

    async def get_balance_sheet(self, t, period="annual", limit=2):
        return []

    async def get_cash_flow_statement(self, t, period="annual", limit=2):
        return []

    async def get_analyst_estimates(self, t, period="annual", limit=10):
        return _answer(self.analyst_leg)

    async def get_shares_float(self, t):
        return _answer(self.float_leg)

    async def get_institutional_ownership_summary(self, t):
        return {}

    async def get_historical_prices(self, symbol, from_date, to_date):
        return [dict(r) for r in _ROWS]

    async def get_ratios_ttm(self, t):
        return []


def _bundle_harness(monkeypatch, fmp):
    """A real service on a cold module cache whose FMP fan-out is ``fmp`` and whose two
    Supabase tiers are stubbed: Tier 2 always misses, and its writes are recorded."""
    svc = _service()
    svc.fmp = fmp
    writes = []
    monkeypatch.setattr(svc, "_check_fundamentals_db", lambda t: None)
    monkeypatch.setattr(svc, "_upsert_fundamentals_db", lambda t, d: writes.append(t))
    _neutralise_upstreams(monkeypatch, svc)

    async def _empty():
        return []
    movers = sos.get_market_movers_service()
    monkeypatch.setattr(movers, "get_sector_performance", _empty)
    monkeypatch.setattr(movers, "get_industry_performance", _empty)
    return svc, writes


async def _settle_tier2_writes():
    loop = asyncio.get_running_loop()
    for _ in range(300):
        if not [t for t in sos._fundamentals_write_tasks if t.get_loop() is loop and not t.done()]:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the Tier-2 write never settled")


def _after_failure(reason="FMPRateLimitException: FMP rate limit hit on shares-float"):
    return FMPClient.SharesFloatAfterFailure(reason)


# ── 1. backend-stock-1: a transient leg failure is never pinned ──────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("float_leg, analyst_leg, missing", [
    # The reviewer's probe: a burst-limiter 429 on BOTH legs during the cold fan-out.
    (_after_failure(), FMPRateLimitException("429"), ["shares_float", "analyst_est"]),
    (_after_failure("FMPUnavailableException: 503"), None, ["shares_float"]),
    (None, FMPRateLimitException("429"), ["analyst_est"]),
    (None, FMPUnavailableException("FMP returned 503 after 3 attempts"), ["analyst_est"]),
    # A client that RAISES instead of marking (a test double, a future refactor): the same.
    (FMPRateLimitException("429"), None, ["shares_float"]),
    (FMPUnavailableException("dropped"), FMPUnavailableException("dropped"),
     ["shares_float", "analyst_est"]),
])
async def test_a_transient_float_or_analyst_failure_is_served_but_never_cached(
        monkeypatch, float_leg, analyst_leg, missing):
    fmp = _FMP(float_leg=float_leg, analyst_leg=analyst_leg)
    svc, writes = _bundle_harness(monkeypatch, fmp)

    bundle = await svc._get_fundamentals(_T)
    await _settle_tier2_writes()

    assert bundle[sos._FUNDAMENTALS_MISSING_KEY] == missing
    assert _MEM_KEY not in sos._cache, "Tier 1 must not keep a bundle with a transient hole"
    assert writes == [], "Tier 2 must not keep a bundle with a transient hole"
    # The internal bookkeeping never reaches the caller.
    assert sos._TRANSIENT_FAILED_KEY not in bundle
    assert sos._ANSWERED_LISTS_KEY not in bundle
    # The failed slices are served EMPTY (degraded "—"), never a wrong number.
    if "analyst_est" in missing:
        assert bundle["analyst_est"] == []
    if "shares_float" in missing:
        assert not bundle["shares_float"]

    # The next view retries the fan-out instead of re-serving the hole …
    fmp.float_leg, fmp.analyst_leg = dict(_FLOAT_ROW), [dict(r) for r in _ANALYST_ROWS]
    healed = await svc._get_fundamentals(_T)
    await _settle_tier2_writes()
    assert fmp.fanouts == 2
    # … and once FMP answers, the bundle is kept by both tiers.
    assert sos._FUNDAMENTALS_MISSING_KEY not in healed
    assert healed["shares_float"]["floatShares"] == _FLOAT_ROW["floatShares"]
    assert healed["analyst_est"][0]["epsAvg"] == 8.0
    assert _MEM_KEY in sos._cache
    assert writes == [_T]
    sos._cache.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("float_leg, analyst_leg", [
    ({}, []),                                        # FMP has no float row and no coverage
    (_FLOAT_ROW, {"Error Message": "no coverage"}),  # a non-list answer is still an answer
    (_FLOAT_ROW, FMPNotEntitledException("analyst-estimates: not on the Order Form")),
    # A row that merely CARRIES a `fetch_failed` field is not the failure marker.
    ({**_FLOAT_ROW, "fetch_failed": True}, None),
])
async def test_a_genuine_answer_or_a_permanent_refusal_still_caches(
        monkeypatch, float_leg, analyst_leg):
    """Control: these are FMP's answers, not outages — re-running the whole fan-out on every
    view to re-ask them would only spend FMP calls."""
    fmp = _FMP(float_leg=dict(float_leg) if isinstance(float_leg, dict) else float_leg,
               analyst_leg=analyst_leg)
    svc, writes = _bundle_harness(monkeypatch, fmp)

    bundle = await svc._get_fundamentals(_T)
    await _settle_tier2_writes()
    assert sos._FUNDAMENTALS_MISSING_KEY not in bundle
    assert _MEM_KEY in sos._cache
    assert writes == [_T]
    if not isinstance(analyst_leg, list) and analyst_leg is not None:
        assert bundle["analyst_est"] == [], "a refused or non-list leg is served empty"

    await svc._get_fundamentals(_T)
    assert fmp.fanouts == 1, "a kept bundle is a Tier-1 hit: no second fan-out"
    sos._cache.clear()


@pytest.mark.asyncio
async def test_the_marker_alone_refuses_the_bundle_when_fetch_is_replaced(monkeypatch):
    """The reviewer's probe shape: `_fetch_fundamentals` replaced, its bundle carrying a
    `SharesFloatAfterFailure` and NO transient-leg bookkeeping — the marker is enough."""
    svc, writes = _bundle_harness(monkeypatch, _FMP())

    async def _fetch(ticker):
        return {
            "profile": {"companyName": "Apple", "country": "US", "currency": "USD"},
            "stock_historical": [dict(r) for r in _ROWS],
            "spy_historical": [dict(r) for r in _ROWS],
            "key_metrics": [{"date": "2025-09-27"}],
            "ratios_ttm": {},
            "analyst_est": [],
            "shares_float": _after_failure(),
            sos._ANSWERED_LISTS_KEY: {"key_metrics", "analyst_est"},
        }
    monkeypatch.setattr(svc, "_fetch_fundamentals", _fetch)

    bundle = await svc._get_fundamentals(_T)
    await _settle_tier2_writes()
    assert bundle[sos._FUNDAMENTALS_MISSING_KEY] == ["shares_float"]
    assert _MEM_KEY not in sos._cache
    assert writes == []
    sos._cache.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("transient, missing", [
    (None, None),
    ("analyst_est", None),             # a bare string is not a set of names: ignored
    (42, None),
    ({"analyst_est": True}, None),     # nor is a dict
    (["analyst_est"], ["analyst_est"]),
    (("shares_float", "analyst_est"), ["shares_float", "analyst_est"]),
])
async def test_the_transient_bookkeeping_is_read_only_as_a_set_of_names(
        monkeypatch, transient, missing):
    """`_load_fundamentals` reads the internal key only as a collection of slice names; any
    other value is "no transient failure", never a crash — and the key never leaves."""
    svc, writes = _bundle_harness(monkeypatch, _FMP())

    async def _fetch(ticker):
        return {
            "profile": {"companyName": "Apple", "country": "US", "currency": "USD"},
            "stock_historical": [dict(r) for r in _ROWS],
            "spy_historical": [dict(r) for r in _ROWS],
            "key_metrics": [{"date": "2025-09-27"}],
            "ratios_ttm": {},
            "analyst_est": [],
            "shares_float": {},
            sos._ANSWERED_LISTS_KEY: {"key_metrics", "analyst_est"},
            sos._TRANSIENT_FAILED_KEY: transient,
        }
    monkeypatch.setattr(svc, "_fetch_fundamentals", _fetch)

    bundle = await svc._get_fundamentals(_T)
    await _settle_tier2_writes()
    assert sos._TRANSIENT_FAILED_KEY not in bundle
    assert bundle.get(sos._FUNDAMENTALS_MISSING_KEY) == missing
    assert (writes == [_T]) is (missing is None)
    assert (_MEM_KEY in sos._cache) is (missing is None)
    sos._cache.clear()


def _stat(resp, label):
    """A Key Stats row's value, from the flat list or the four groups (the screen's source)."""
    items = list(resp.key_statistics or [])
    for group in resp.key_statistics_groups or []:
        items.extend(group.statistics)
    values = {i.value for i in items if i.label == label}
    assert len(values) == 1, f"{label!r}: {values or 'no such row'}"
    return values.pop()


@pytest.mark.asyncio
async def test_the_overview_built_from_a_transient_hole_is_incomplete_and_rebuilt(monkeypatch):
    """End to end: the screen shows "—" for this one serve, keeps it in no tier (the 120 s
    response cache, the device), and the next view recovers both rows."""
    svc = _service()
    _priced(monkeypatch, svc)
    fmp = _FMP(float_leg=_after_failure(), analyst_leg=FMPRateLimitException("429"))
    svc.fmp = fmp
    writes = []
    monkeypatch.setattr(svc, "_check_fundamentals_db", lambda t: None)
    monkeypatch.setattr(svc, "_upsert_fundamentals_db", lambda t, d: writes.append(t))
    monkeypatch.setattr(svc, "_get_fundamentals",
                        functools.partial(StockOverviewService._get_fundamentals, svc))

    first = await svc.get_overview(_T, "3M", "1day", False)
    await _settle_tier2_writes()
    assert "fundamentals" in (first.incomplete_sections or [])
    assert _stat(first, "Free Float") == "—"
    assert _stat(first, "P/E (FWD)") == "—"
    assert sos._cache_get(sos.overview_cache_key(_T, "3M", "1day", False),
                          ttl=sos._VOLATILE_TTL) is None
    assert writes == []

    fmp.float_leg, fmp.analyst_leg = dict(_FLOAT_ROW), [dict(r) for r in _ANALYST_ROWS]
    second = await svc.get_overview(_T, "3M", "1day", False)
    await _settle_tier2_writes()
    assert fmp.fanouts == 2, "the second view re-ran the fan-out"
    assert second.incomplete_sections is None
    assert _stat(second, "Free Float") != "—"
    assert _stat(second, "P/E (FWD)") not in ("—", "N/A")
    assert sos._cache_get(sos.overview_cache_key(_T, "3M", "1day", False),
                          ttl=sos._VOLATILE_TTL) is second
    assert writes == [_T]
    sos._cache.clear()


# ── 2. backend-stock-2: the overview cache carries the OHL session ───────────────────────

_SESSION = date(2026, 9, 16)          # a Wednesday
_YESTERDAY = date(2026, 9, 15)
_OHL = {
    _YESTERDAY: {"open": 101.0, "dayHigh": 102.0, "dayLow": 100.0},
    _SESSION: {"open": 201.0, "dayHigh": 202.0, "dayLow": 200.0},
}


def _clock(monkeypatch, state):
    monkeypatch.setattr(sos, "session_phase", lambda now=None: state["phase"])
    monkeypatch.setattr(sos, "session_trading_date", lambda now=None: state["session"])


def _premarket():
    """09:29:55 ET on 2026-09-16."""
    return {"phase": sos.SESSION_PREMARKET, "session": _SESSION}


def _ohl_harness(monkeypatch, state, *, on_read=None):
    """A priced overview whose Open / Day High / Day Low leg answers the session
    `ohl_target_session` names when it starts (what `_get_session_ohl` does), and whose
    builds are counted."""
    svc = _service()
    _priced(monkeypatch, svc)
    _clock(monkeypatch, state)

    async def _ohl(ticker, volatile=None, **kwargs):
        target = sos.ohl_target_session()
        if on_read is not None:
            await on_read()
        return dict(_OHL[target])
    monkeypatch.setattr(svc, "_get_session_ohl", _ohl)

    builds = []
    real_build = svc._build_overview

    async def _counting(*a, **k):
        builds.append(sos.ohl_target_session())
        return await real_build(*a, **k)
    monkeypatch.setattr(svc, "_build_overview", _counting)
    return svc, builds


def _key(session):
    return sos.overview_cache_key("ORCL", "3M", "1day", False, session.isoformat())


@pytest.mark.parametrize("phase, session, want", [
    (sos.SESSION_PREMARKET, date(2026, 9, 16), "2026-09-15"),
    (sos.SESSION_REGULAR, date(2026, 9, 16), "2026-09-16"),
    (sos.SESSION_AFTERHOURS, date(2026, 9, 16), "2026-09-16"),
    (sos.SESSION_PREMARKET, date(2026, 9, 21), "2026-09-18"),     # Monday → Friday
])
def test_the_overview_key_names_the_ohl_session(monkeypatch, phase, session, want):
    _clock(monkeypatch, {"phase": phase, "session": session})
    assert sos.overview_cache_key("ORCL", "3M", "1day", False) == (
        f"stock_overview:ORCL:3M:1day:False:{want}")
    assert sos.overview_cache_key("ORCL", "3M", None, True).endswith(f":default:True:{want}")
    # An explicit session wins over the clock (the build compares against the one it keyed).
    assert sos.overview_cache_key("ORCL", "3M", "1day", False, "2001-01-02").endswith(
        ":2001-01-02")


@pytest.mark.asyncio
async def test_a_premarket_overview_is_a_miss_after_the_bell(monkeypatch):
    state = _premarket()
    svc, builds = _ohl_harness(monkeypatch, state)

    pre = await svc.get_overview("ORCL", "3M", "1day", False)            # 09:29:55
    assert (_stat(pre, "Open"), _stat(pre, "Day High"), _stat(pre, "Day Low")) == (
        "101.00", "102.00", "100.00")
    assert sos._cache_get(_key(_YESTERDAY), ttl=sos._VOLATILE_TTL) is pre
    # Control: still pre-market → the 120 s cache serves it (the fix keeps the cache).
    assert await svc.get_overview("ORCL", "3M", "1day", False) is pre
    assert len(builds) == 1

    state["phase"] = sos.SESSION_REGULAR                                  # 09:30:05
    live = await svc.get_overview("ORCL", "3M", "1day", False)
    assert live is not pre
    assert len(builds) == 2, "the pre-market build must not be served after the bell"
    assert (_stat(live, "Open"), _stat(live, "Day High"), _stat(live, "Day Low")) == (
        "201.00", "202.00", "200.00")
    assert sos._cache_get(_key(_SESSION), ttl=sos._VOLATILE_TTL) is live
    sos._cache.clear()


@pytest.mark.asyncio
async def test_a_build_the_bell_rang_through_is_served_but_never_cached(monkeypatch):
    state = _premarket()

    async def _bell():
        state["phase"] = sos.SESSION_REGULAR      # the bell rings mid-build

    svc, builds = _ohl_harness(monkeypatch, state, on_read=_bell)
    straddled = await svc.get_overview("ORCL", "3M", "1day", False)
    # Served to its caller as read (the request was made before the bell) …
    assert _stat(straddled, "Open") == "101.00"
    assert straddled.incomplete_sections is None
    # … but kept under NEITHER key.
    assert sos._cache_get(_key(_YESTERDAY), ttl=sos._VOLATILE_TTL) is None
    assert sos._cache_get(_key(_SESSION), ttl=sos._VOLATILE_TTL) is None
    assert not [k for k in sos._cache if str(k).startswith("stock_overview:ORCL:")]

    after = await svc.get_overview("ORCL", "3M", "1day", False)
    assert len(builds) == 2
    assert _stat(after, "Open") == "201.00"
    sos._cache.clear()


@pytest.mark.asyncio
async def test_a_request_after_the_bell_never_joins_a_premarket_build(monkeypatch):
    state = _premarket()
    release = asyncio.Event()

    async def _park():
        await release.wait()

    svc, builds = _ohl_harness(monkeypatch, state, on_read=_park)
    early = asyncio.ensure_future(svc.get_overview("ORCL", "3M", "1day", False))   # 09:29:59
    await asyncio.sleep(0.02)
    assert _key(_YESTERDAY) in sos._overview_inflight

    state["phase"] = sos.SESSION_REGULAR                                              # 09:30:01
    late = asyncio.ensure_future(svc.get_overview("ORCL", "3M", "1day", False))
    await asyncio.sleep(0.02)
    assert len(builds) == 2, "the post-bell request must start its own build"
    release.set()
    r_early, r_late = await asyncio.wait_for(asyncio.gather(early, late), 3)

    assert _stat(r_early, "Open") == "101.00"
    assert _stat(r_late, "Open") == "201.00"
    # The pre-market build finished after the bell: never cached. The post-bell one is.
    assert sos._cache_get(_key(_YESTERDAY), ttl=sos._VOLATILE_TTL) is None
    assert sos._cache_get(_key(_SESSION), ttl=sos._VOLATILE_TTL) is r_late
    assert _key(_YESTERDAY) not in sos._overview_inflight
    assert _key(_SESSION) not in sos._overview_inflight
    sos._cache.clear()


@pytest.mark.asyncio
async def test_a_key_only_ever_holds_a_build_of_its_own_session(monkeypatch):
    """The bell rings between `get_overview` naming the key and the build starting: the
    build checks the session the KEY names (passed in), so today's range is never filed
    under yesterday's key — the key and what it holds always describe one session."""
    state = _premarket()
    svc, builds = _ohl_harness(monkeypatch, state)
    real_key = sos.overview_cache_key

    def _key_then_bell(*a, **k):
        key = real_key(*a, **k)
        state["phase"] = sos.SESSION_REGULAR
        return key
    monkeypatch.setattr(sos, "overview_cache_key", _key_then_bell)

    resp = await svc.get_overview("ORCL", "3M", "1day", False)
    assert _stat(resp, "Open") == "201.00", "the build itself ran after the bell"
    assert sos._cache_get(_key(_YESTERDAY), ttl=sos._VOLATILE_TTL) is None
    sos._cache.clear()


@pytest.mark.asyncio
async def test_a_direct_build_reads_its_own_session(monkeypatch):
    """`_build_overview` called without ``ohl_session`` (a caller that bypasses
    `get_overview`) reads the session itself, so the bell check still applies."""
    state = _premarket()

    async def _bell():
        state["phase"] = sos.SESSION_REGULAR

    svc, _builds = _ohl_harness(monkeypatch, state, on_read=_bell)
    key = _key(_YESTERDAY)
    resp = await StockOverviewService._build_overview(svc, "ORCL", "3M", "1day", False, key)
    assert _stat(resp, "Open") == "101.00"
    assert sos._cache_get(key, ttl=sos._VOLATILE_TTL) is None
    sos._cache.clear()


# ── 3. Collateral of the final review: a SPY-less bundle is kept by neither tier ─────────

class _FMPSpyDown(_FMP):
    """The fan-out above, with SPY's daily history failing transiently until healed."""

    def __init__(self):
        super().__init__()
        self.spy_down = True

    async def get_historical_prices(self, symbol, from_date, to_date):
        if symbol == "SPY" and self.spy_down:
            raise FMPRateLimitException("FMP rate limit hit on historical-price-eod/full")
        return await super().get_historical_prices(symbol, from_date, to_date)


@pytest.mark.asyncio
async def test_a_bundle_without_spy_history_is_kept_by_neither_tier(monkeypatch):
    """`test_overview_deepcheck_2026_12_21_b1.py::test_a_bundle_without_spy_history_is_served_
    but_never_kept` checks Tier 1 for a key starting with "stock_fund", which never exists
    (Tier 1 is `fundamentals:<T>`), so that line cannot fail. This pins the same rule on the
    REAL key, through the real fan-out: a failed SPY leg is served (benchmark "unavailable"),
    memoised nowhere, and the next view retries it."""
    fmp = _FMPSpyDown()
    svc, writes = _bundle_harness(monkeypatch, fmp)

    bundle = await svc._get_fundamentals(_T)
    await _settle_tier2_writes()
    assert bundle[sos._FUNDAMENTALS_MISSING_KEY] == ["spy_historical"]
    assert bundle["spy_historical"] == []
    assert _MEM_KEY not in sos._cache, "Tier 1 must not keep a bundle without SPY history"
    assert not [k for k in sos._cache if str(k).startswith(sos._SP_HIST_KEY_PREFIX)], (
        "a failed SPY read must not be memoised for the cycle")
    assert writes == [], "Tier 2 must not keep a bundle without SPY history"

    fmp.spy_down = False
    healed = await svc._get_fundamentals(_T)
    await _settle_tier2_writes()
    assert fmp.fanouts == 2, "the next view re-ran the fan-out"
    assert sos._FUNDAMENTALS_MISSING_KEY not in healed
    assert healed["spy_historical"]
    assert _MEM_KEY in sos._cache
    assert writes == [_T]
    sos._cache.clear()
