"""ETF detail OVERVIEW deep check, 2026-12-21 (cluster B3, `etf_service`).

Each block pins the DEGRADED behaviour of one confirmed finding — never a wrong number:

1. `/etfs/{s}/profile` and `/holdings-risk` never cache a build made from a failed or
   thin fundamentals bundle (they used to save it 1 h + 24 h over the detail's copy).
2. A `derived` bundle built without the S&P series is kept in memory 300 s, never persisted.
3. Unknown key statistics (52W band, Avg. Volume, Total Assets) read "—", never "$0.00" / "0";
   `_fmt` keeps its "$" below $1M.
4. Concentration: one-holding grammar, "holdings" not "companies", no verdict on no weights.
5. Volatility label: no label from an unknown (0) or near-zero beta.
6. An unstated asset class is "—" with an all-zero allocation; issuer / domicile never
   fabricated (no "Equity", "United States" or the fund's own name as issuer).
7. Identity score rounds half UP (4.5 → 5, 2.5 → 3).
8. Related ETFs from FMP stock-peers: only rows the price source marks `isEtf`, a 10-long
   de-duplicated prefix cut to 6 after pricing, the default list when none survive.
9. Performance tiles: the S&P is measured over the ETF's OWN dates; signed zero is +0.0;
   the `derived` tiers are year-aware so Jan 1 never shows last year's YTD.

Hermetic: every FMP / Supabase leg is stubbed on the instance.
"""
from __future__ import annotations

import json
import math
import time
from datetime import date, datetime, timedelta, timezone

import pytest

from app.services import etf_service as E
from app.utils.market_hours import ET


@pytest.fixture(autouse=True)
def _clean_caches():
    E._cache.clear()
    E._inflight.clear()
    yield
    E._cache.clear()
    E._inflight.clear()


def _bare():
    return E.ETFService.__new__(E.ETFService)


# ── 1. Side endpoints never cache a degraded build ──────────────────────────────────────

_NINE_NONE = {k: None for k in ("companyName", "beta", "averageVolume", "lastDividend",
                                "lastDiv", "website", "description", "ipoDate", "marketCap")}

_TLT_INFO = {
    "symbol": "TLT", "name": "iShares 20+ Year Treasury Bond ETF", "etfCompany": "BlackRock",
    "assetClass": "Fixed Income", "domicile": "US", "inceptionDate": "2002-07-22",
    "assetsUnderManagement": 6.1e10,
    "sectorsList": [{"industry": "Cash & Others", "exposure": 100}],
}


def _side_svc(bundle, monkeypatch):
    svc = _bare()
    upserts = []

    async def _fund(symbol):
        return bundle

    svc._get_fundamentals = _fund
    monkeypatch.setattr(E.ETFService, "_check_snapshot_cache", lambda self, s, c: None)
    monkeypatch.setattr(E.ETFService, "_upsert_snapshot_cache",
                        lambda self, s, c, d: upserts.append((s, c)))
    return svc, upserts


@pytest.mark.asyncio
async def test_a_failed_profile_and_info_leg_is_served_but_never_cached(monkeypatch):
    bundle = {"profile": dict(_NINE_NONE), "etf_info": {},
              "holders": [{"asset": "X", "weightPercentage": 1}], "sector_weights": [],
              "dividends": [], "failed_legs": ["profile", "etf_info"]}
    svc, upserts = _side_svc(bundle, monkeypatch)

    prof = await svc.get_profile("TLT")
    risk = await svc.get_holdings_risk("TLT")

    assert upserts == [], "a build from a failed leg reached Supabase"
    assert "etf_profile_TLT" not in E._cache and "etf_holdings_risk_TLT" not in E._cache
    # Served honestly: unknown, never the fabricated "Equity" / "United States".
    assert prof.asset_class == "—" and prof.domicile == "—" and prof.etf_company == "—"
    alloc = risk.asset_allocation
    assert (alloc.equities, alloc.bonds, alloc.crypto, alloc.commodities, alloc.cash) == \
        (0.0, 0.0, 0.0, 0.0, 0.0)
    assert alloc.total_assets == "—"


@pytest.mark.asyncio
async def test_a_thin_bundle_is_not_cached_by_holdings_risk(monkeypatch):
    """No holdings AND no sector weightings (both reads fold errors into []): the same
    condition under which `_get_fundamentals` refuses to persist the bundle."""
    bundle = {"profile": {"companyName": "iShares 20+ Year Treasury Bond ETF"},
              "etf_info": dict(_TLT_INFO), "holders": [], "sector_weights": [],
              "dividends": []}
    svc, upserts = _side_svc(bundle, monkeypatch)
    risk = await svc.get_holdings_risk("TLT")
    assert ("TLT", "holdings_risk") not in upserts
    assert "etf_holdings_risk_TLT" not in E._cache
    assert risk.concentration.top_n == 0
    # The profile reads etf/info alone, which answered: that build is sound and cached.
    prof = await svc.get_profile("TLT")
    assert ("TLT", "profile") in upserts and "etf_profile_TLT" in E._cache
    assert prof.asset_class == "Fixed Income" and prof.etf_company == "BlackRock"


@pytest.mark.asyncio
async def test_a_bundle_with_no_data_at_all_is_not_cached_by_profile(monkeypatch):
    bundle = {"profile": dict(_NINE_NONE), "etf_info": {}, "holders": [],
              "sector_weights": [], "dividends": []}
    svc, upserts = _side_svc(bundle, monkeypatch)
    await svc.get_profile("ZZZQ")
    await svc.get_holdings_risk("ZZZQ")
    assert upserts == []
    assert not any(k.endswith("_ZZZQ") for k in E._cache)


@pytest.mark.asyncio
async def test_a_failed_profile_leg_alone_does_not_stop_holdings_risk_caching(monkeypatch):
    """Precision control: holdings & risk never reads the profile projection."""
    bundle = {"profile": dict(_NINE_NONE), "etf_info": dict(_TLT_INFO),
              "holders": [{"asset": "T 4.5 2044", "name": "Treasury", "weightPercentage": 5}],
              "sector_weights": [], "dividends": [], "failed_legs": ["profile"]}
    svc, upserts = _side_svc(bundle, monkeypatch)
    await svc.get_holdings_risk("TLT")
    await svc.get_profile("TLT")
    assert upserts == [("TLT", "holdings_risk")], upserts


@pytest.mark.asyncio
async def test_a_good_bundle_is_cached_in_both_tiers(monkeypatch):
    bundle = {"profile": {"companyName": "iShares 20+ Year Treasury Bond ETF",
                          "ipoDate": "2002-07-26"},
              "etf_info": dict(_TLT_INFO),
              "holders": [{"asset": "T 4.5 2044", "name": "Treasury", "weightPercentage": 5}],
              "sector_weights": [{"sector": "Government", "weightPercentage": 100}],
              "dividends": []}
    svc, upserts = _side_svc(bundle, monkeypatch)
    prof = await svc.get_profile("TLT")
    risk = await svc.get_holdings_risk("TLT")
    assert sorted(upserts) == [("TLT", "holdings_risk"), ("TLT", "profile")]
    assert "etf_profile_TLT" in E._cache and "etf_holdings_risk_TLT" in E._cache
    assert prof.asset_class == "Fixed Income" and prof.domicile == "US"
    assert risk.asset_allocation.bonds == 95.0 and risk.asset_allocation.cash == 5.0
    assert risk.asset_allocation.total_assets == "$61.0B"


@pytest.mark.asyncio
async def test_an_empty_etf_info_never_names_the_fund_as_its_own_issuer(monkeypatch):
    """etf/info answered empty (a fund FMP has no info for — lasting): served and cached,
    but every unknown reads "—", never the fund's own name as issuer."""
    bundle = {"profile": {"companyName": "iShares 20+ Year Treasury Bond ETF",
                          "ipoDate": "2002-07-26"},
              "etf_info": {}, "holders": [{"asset": "X", "weightPercentage": 3}],
              "sector_weights": [], "dividends": []}
    svc, upserts = _side_svc(bundle, monkeypatch)
    prof = await svc.get_profile("TLT")
    assert prof.etf_company == "—"
    assert prof.asset_class == "—" and prof.domicile == "—"
    assert prof.inception_date == "Jul 26, 2002"
    assert ("TLT", "profile") in upserts


@pytest.mark.parametrize("bundle,legs,expected", [
    ({"failed_legs": ["etf_info", "profile"]}, ("profile", "etf_info"), ["profile", "etf_info"]),
    ({"failed_legs": ["profile"]}, ("etf_info", "holders"), []),
    ({"failed_legs": "etf_info"}, ("etf_info",), []),      # malformed: not a list
    ({}, ("etf_info",), []),
    (None, ("etf_info",), []),
])
def test_failed_fund_legs_reads_only_a_list(bundle, legs, expected):
    assert E._failed_fund_legs(bundle, legs) == expected


# ── 2. A derived bundle without the S&P is never persisted ──────────────────────────────

def _weekday_rows(end: date, n: int, *, start_price: float = 100.0, step: float = 0.0005,
                  wiggle: float = 0.0):
    rows, d, i = [], end, 0
    while len(rows) < n:
        if d.weekday() < 5:
            rows.append(d)
        d -= timedelta(days=1)
    rows.reverse()
    out = []
    for i, day in enumerate(rows):
        price = start_price * (1 + step) ** i + wiggle * math.sin(i / 7.0)
        out.append({"date": day.isoformat(), "close": round(price, 4)})
    return out


def _derived_svc(histories):
    svc = _bare()
    puts = []

    async def _hist(symbol):
        return list(histories.get(symbol, []))

    svc._get_history = _hist
    svc._tier2_get = lambda s, c: None
    svc._tier2_put = lambda s, c, payload: puts.append((s, c))
    return svc, puts


@pytest.mark.asyncio
async def test_derived_without_the_spy_series_is_memory_only_for_300s(monkeypatch):
    tlt = _weekday_rows(date(2026, 12, 1), 1500)
    svc, puts = _derived_svc({"TLT": tlt, "SPY": []})
    derived = await svc._get_derived("TLT")

    assert puts == [], "a benchmark-less derived bundle reached Tier 2"
    entry = E._cache["etf:derived:TLT"]
    assert entry[2] == E._FUNDAMENTALS_FAILED_LEG_TTL == 300
    assert derived["performance_periods"], "the ETF's own tiles still render"
    assert all(p["sp_return_percent"] is None for p in derived["performance_periods"])

    # The short TTL is honoured (no reader TTL overrides it): 301 s later it is a miss.
    real = time.time
    monkeypatch.setattr(E.time, "time", lambda: real() + 301)
    assert E._cache_get_settled("etf:derived:TLT", same_et_year=True) is None


@pytest.mark.asyncio
async def test_derived_with_the_spy_series_is_persisted_as_before():
    tlt = _weekday_rows(date(2026, 12, 1), 1500)
    spy = _weekday_rows(date(2026, 12, 1), 1500, start_price=400.0)
    svc, puts = _derived_svc({"TLT": tlt, "SPY": spy})
    derived = await svc._get_derived("TLT")
    assert puts == [("TLT", "derived")]
    assert E._cache["etf:derived:TLT"][2] == E._DERIVED_TTL
    assert any(p["sp_return_percent"] is not None for p in derived["performance_periods"])


@pytest.mark.asyncio
async def test_spy_itself_with_its_history_is_persisted():
    spy = _weekday_rows(date(2026, 12, 1), 1500, start_price=400.0)
    svc, puts = _derived_svc({"SPY": spy})
    await svc._get_derived("SPY")
    assert puts == [("SPY", "derived")]


# ── 3. Unknown key statistics read "—" ───────────────────────────────────────────────────

def _detail_svc(quote, history, fund=None):
    """A real ETFService with only its fan-out stubbed (same seam as
    test_etf_priceless_build_outliers.py)."""
    svc = _bare()
    fund = fund if fund is not None else {"profile": {"companyName": "Test ETF"}}

    async def _quote(symbol): return dict(quote)
    async def _fund(symbol): return fund
    async def _chart(symbol, chart_range, interval, fast_only=False, **kw): return []
    async def _related(symbol): return []
    async def _hist(symbol): return list(history)
    async def _derived(symbol, index_tracked=""):
        return {"performance_periods": [], "benchmark_summary": None, "sma_50": None}
    async def _hook(**kw): return kw.get("fallback") or "hook"

    class _NoCorporateActions:
        async def get_ex_dividend_dates(self, *a, **k): return []
        async def get_dividend_events(self, *a, **k): return []

    svc._get_quote, svc._get_fundamentals, svc._get_chart = _quote, _fund, _chart
    svc._get_related, svc._get_history, svc._get_derived = _related, _hist, _derived
    svc._generate_hook_text = _hook
    svc.corporate_actions = _NoCorporateActions()
    return svc


def _row(day, close):
    return {"date": day, "open": close, "high": close, "low": close, "close": close,
            "volume": 100}


GOOD = [_row("2026-09-14", 100.0), _row("2026-09-15", 101.0), _row("2026-09-16", 102.0)]


def _stats(resp):
    flat = {s.label: s.value for s in resp.key_statistics}
    grouped = {s.label: s.value for g in resp.key_statistics_groups for s in g.statistics}
    return flat, grouped


@pytest.mark.asyncio
async def test_a_recovered_price_build_shows_dashes_not_zero_dollars():
    """Quote leg failed → price from the last close, `quote = {}`: no 52W band, no volume,
    no AUM. Every such row is "—"; none is "$0.00" or "0"."""
    resp = await _detail_svc({}, GOOD)._build_etf_detail("TLT", "3M", None)
    flat, grouped = _stats(resp)
    for rows in (flat, grouped):
        for label in ("52W High", "52W Low", "Avg. Volume", "Total Assets"):
            assert rows[label] == "—", (label, rows[label])
        assert "$0.00" not in rows.values() and "0" not in rows.values()
        assert "0.00" not in rows.values()
    # No etf/info NAV → "—". It used to default to the (recovered) market price, "$102.00",
    # re-struck on every 30-s quote tick.
    assert flat["NAV"] == grouped["NAV"] == "—"
    assert resp.holdings_risk.asset_allocation.total_assets == "—"


_LIVE_QUOTE = {"symbol": "TLT", "price": 101.0, "change": 1.0, "changePercentage": 1.0,
               "previousClose": 100.0}


@pytest.mark.asyncio
@pytest.mark.parametrize("etf_info", [
    None,                                   # etf/info leg absent / failed
    {},                                     # answered empty
    {"assetClass": "Fixed Income"},         # answered, but carries no NAV
    {"nav": None}, {"nav": 0}, {"nav": -3.0}, {"nav": float("nan")},
    {"nav": float("inf")}, {"nav": "abc"}, {"navPrice": True},
])
async def test_nav_is_never_the_market_price(etf_info):
    """A live $101 quote: with no usable stated NAV the row is "—", never "$101.00"."""
    fund = {"profile": {"companyName": "Test ETF"}}
    if etf_info is not None:
        fund["etf_info"] = etf_info
    resp = await _detail_svc(_LIVE_QUOTE, GOOD, fund)._build_etf_detail("TLT", "3M", None)
    flat, grouped = _stats(resp)
    assert flat["NAV"] == grouped["NAV"] == "—", (flat["NAV"], grouped["NAV"])


@pytest.mark.asyncio
@pytest.mark.parametrize("etf_info,expected", [
    ({"nav": 99.874}, "$99.87"),
    ({"navPrice": 98.5}, "$98.50"),
    ({"navPrice": 98.5, "nav": 97.0}, "$98.50"),   # navPrice wins, as before
    ({"nav": "100.25"}, "$100.25"),                # numeric string is a stated NAV
])
async def test_a_stated_nav_still_renders(etf_info, expected):
    """Control: a stated NAV is shown as stated, not the $101 market price."""
    fund = {"profile": {"companyName": "Test ETF"}, "etf_info": etf_info}
    resp = await _detail_svc(_LIVE_QUOTE, GOOD, fund)._build_etf_detail("TLT", "3M", None)
    flat, grouped = _stats(resp)
    assert flat["NAV"] == grouped["NAV"] == expected


@pytest.mark.asyncio
async def test_the_30s_quote_slice_carries_no_price_as_nav():
    """`get_etf_quote` projects the full build's key statistics into the 30-s slice."""
    svc = _detail_svc(_LIVE_QUOTE, GOOD, {"profile": {"companyName": "Test ETF"}})

    async def _detail(symbol, chart_range="3M", interval=None):
        return await svc._build_etf_detail(symbol, chart_range, interval)

    svc.get_etf_detail = _detail
    slice_ = await svc.get_etf_quote("TLT")
    navs = [s.value for s in slice_.key_statistics if s.label == "NAV"]
    navs += [s.value for g in slice_.key_statistics_groups for s in g.statistics
             if s.label == "NAV"]
    assert navs and set(navs) == {"—"}, navs


@pytest.mark.asyncio
async def test_a_known_band_and_aum_still_render():
    quote = {"symbol": "TLT", "price": 101.0, "change": 1.0, "changePercentage": 1.0,
             "previousClose": 100.0, "yearHigh": 110.0, "yearLow": 90.0,
             "avgVolume": 31_000_000}
    fund = {"profile": {"companyName": "iShares 20+ Year Treasury Bond ETF"},
            "etf_info": {"assetsUnderManagement": 500_000, "assetClass": "Fixed Income"}}
    resp = await _detail_svc(quote, GOOD, fund)._build_etf_detail("TLT", "3M", None)
    flat, grouped = _stats(resp)
    assert flat["52W High"] == grouped["52W High"] == "$110.00"
    assert flat["52W Low"] == grouped["52W Low"] == "$90.00"
    assert flat["Avg. Volume"] == "31.0M"
    # Below $1M the prefix used to be dropped ("500,000.00").
    assert flat["Total Assets"] == grouped["Total Assets"] == "$500,000.00"


@pytest.mark.parametrize("value,expected", [
    (None, "—"), (0, "—"), (0.0, "—"), (-5.0, "—"), (float("nan"), "—"),
    (float("inf"), "—"), ("abc", "—"), (True, "—"),
    (500_000, "$500,000.00"), (2.5e6, "$2.5M"), (6.1e10, "$61.0B"), (1.2e12, "$1.2T"),
])
def test_fmt_sizes(value, expected):
    assert E._fmt(value) == expected


def test_fmt_without_prefix_and_fmt_dollar():
    assert E._fmt(500, 0, prefix="") == "500"
    assert E._fmt(0, 0, prefix="") == "—"
    assert E._fmt_dollar(0) == "—" and E._fmt_dollar(None) == "—"
    assert E._fmt_dollar(float("nan")) == "—" and E._fmt_dollar(-1) == "—"
    assert E._fmt_dollar(102.0) == "$102.00"


# ── 4. Concentration sentence ────────────────────────────────────────────────────────────

def _holdings(*weights):
    return [E.ETFTopHoldingResponse(symbol=f"H{i}", name=f"Holding {i}", weight=w)
            for i, w in enumerate(weights)]


@pytest.mark.parametrize("weights,top_n,fragment", [
    ((100.0,), 1, "single position"),
    ((40.0,), 1, "in a single holding"),
    ((25.0,), 1, "The top holding makes up 25%"),
    ((10.0,), 1, "Only 10% in the top holding"),
    ((5.0,) * 10, 10, "just 10 holdings"),
    ((2.5,) * 10, 10, "The top 10 holdings make up 25%"),
    ((1.0,) * 10, 10, "well diversified across many holdings"),
])
def test_concentration_sentence_grammar(weights, top_n, fragment):
    c = _bare()._build_concentration(_holdings(*weights))
    assert c.top_n == top_n
    assert fragment in c.insight, c.insight
    assert "companies" not in c.insight and "1 holdings" not in c.insight


@pytest.mark.parametrize("weights", [(), (0.0, 0.0, 0.0), (0.0,)])
def test_no_weights_is_no_verdict(weights):
    """Rows whose weights are all unknown (written as 0) are no data — never "Only 0% in the
    top 3 holdings — well diversified"."""
    c = _bare()._build_concentration(_holdings(*weights))
    assert c.top_n == 0 and c.weight == 0.0
    assert "diversified" not in c.insight
    assert "isn't available" in c.insight


# ── 5. Volatility label ──────────────────────────────────────────────────────────────────

def _rating(**over):
    args = dict(total_assets=2e9, beta=1.0, expense_ratio=0.1,
                inception_date="2010-01-01", holdings_count=100)
    args.update(over)
    return _bare()._build_identity_rating(**args)


@pytest.mark.parametrize("beta,label", [
    (0.0, "Volatility unknown"),        # how an UNKNOWN beta arrives
    (None, "Volatility unknown"),
    (float("nan"), "Volatility unknown"),
    (-0.002, "Volatility unknown"),     # a T-bill fund: used to read "High Volatility"
    (0.03, "Volatility unknown"),
    (0.05, "Low Volatility"),           # the floor itself is a measured beta
    (-0.3, "Low Volatility"),
    (0.5, "Low Volatility"),
    (1.0, "Moderate Volatility"),
    (1.5, "High Volatility"),
    (-0.5, "High Volatility"),          # a clearly inverse fund
    (-1.0, "High Volatility"),
])
def test_volatility_label(beta, label):
    assert _rating(beta=beta).volatility_label == label


# ── 7. Identity score rounds half up ─────────────────────────────────────────────────────

def _years_ago(years):
    return (datetime.now() - timedelta(days=365.25 * years)).strftime("%Y-%m-%d")


@pytest.mark.parametrize("over,score", [
    # 2.0 (AUM > $50B) + 1.0 (> 15 y) + 0.8 (fee 0.06) + 0.7 (104 holdings) == 4.5
    (dict(total_assets=6e10, inception_date=_years_ago(20), expense_ratio=0.06,
          holdings_count=104), 5),
    # 1.0 + 1.0 + 0.8 + 0.7 == 3.5
    (dict(total_assets=5e9, inception_date=_years_ago(20), expense_ratio=0.06,
          holdings_count=104), 4),
    # 1.0 + 0.4 (5 y) + 1.0 (fee 0.03) + 0.1 (10 holdings) == 2.5
    (dict(total_assets=5e9, inception_date=_years_ago(5), expense_ratio=0.03,
          holdings_count=10), 3),
    # 0.0 + 0.1 + 0.0 (fee 1.0) + 0.1 == 0.2 → floored at 1
    (dict(total_assets=1e6, inception_date=_years_ago(1), expense_ratio=1.0,
          holdings_count=5), 1),
    # 2.0 + 1.0 + 1.0 + 1.0 == 5.0
    (dict(total_assets=6e10, inception_date=_years_ago(20), expense_ratio=0.03,
          holdings_count=600), 5),
])
def test_identity_score_rounds_half_up(over, score):
    assert _rating(**over).score == score


# ── 6. Unknown asset class ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("info", [{}, {"assetClass": ""}, {"assetClass": "   "},
                                  {"assetClass": 7}, {"assetClass": None}])
async def test_an_unstated_asset_class_is_a_dash_with_no_allocation(info):
    fund = {"profile": {"companyName": "iShares 20+ Year Treasury Bond ETF"},
            "etf_info": dict(info)}
    resp = await _detail_svc({"price": 90.0}, GOOD, fund)._build_etf_detail("TLT", "3M", None)
    flat, grouped = _stats(resp)
    assert grouped["Asset Class"] == "—" and grouped["Domicile"] == "—"
    assert resp.etf_profile.asset_class == "—" and resp.etf_profile.domicile == "—"
    assert resp.etf_profile.etf_company == "—", "the fund's own name is not its issuer"
    a = resp.holdings_risk.asset_allocation
    assert (a.equities, a.bonds, a.crypto, a.commodities, a.cash) == (0.0, 0.0, 0.0, 0.0, 0.0)
    json.dumps(resp.model_dump(), allow_nan=False)


@pytest.mark.asyncio
async def test_a_stated_asset_class_keeps_its_allocation_and_names():
    fund = {"profile": {"companyName": "iShares 20+ Year Treasury Bond ETF"},
            "etf_info": {"assetClass": "Fixed Income", "domicile": "US",
                         "etfCompany": "BlackRock"}}
    resp = await _detail_svc({"price": 90.0}, GOOD, fund)._build_etf_detail("TLT", "3M", None)
    _, grouped = _stats(resp)
    assert grouped["Asset Class"] == "Fixed Income" and grouped["Domicile"] == "US"
    assert resp.etf_profile.etf_company == "BlackRock"
    assert resp.holdings_risk.asset_allocation.bonds == 95.0


@pytest.mark.parametrize("asset_class", ["", "   ", None])
def test_both_allocation_builders_make_nothing_from_no_class(asset_class):
    svc = _bare()
    for alloc in (
        svc._infer_asset_allocation(asset_class=asset_class, total_assets=1e9),
        svc._build_asset_allocation(
            sectors_list=[{"industry": "Technology", "exposure": 60},
                          {"industry": "Cash & Others", "exposure": 3}],
            asset_class=asset_class, total_assets=1e9),
    ):
        assert (alloc.equities, alloc.bonds, alloc.crypto, alloc.commodities, alloc.cash) == \
            (0.0, 0.0, 0.0, 0.0, 0.0)
        assert alloc.total_assets == "$1.0B"


@pytest.mark.asyncio
async def test_fund_facts_state_no_allocation_for_an_unstated_class():
    svc = _bare()
    bundle = {"profile": {"companyName": "Mystery Fund"},
              "etf_info": {"name": "Mystery Fund", "etfCompany": "Acme",
                           "sectorsList": [{"industry": "Technology", "exposure": 60},
                                           {"industry": "Cash & Others", "exposure": 3}]},
              "holders": [], "sector_weights": [], "dividends": []}

    async def _fund(symbol):
        return bundle

    svc._get_fundamentals = _fund
    out = await svc.get_fund_facts("MYST")
    assert "asset_allocation_percent" not in out and "cash_and_other_percent" not in out
    assert "asset allocation" in out["unavailable"]
    assert any("does not state this fund's asset class" in n for n in out["notes"])


# ── 8. Related ETFs from FMP stock-peers ─────────────────────────────────────────────────

class _Price:
    def __init__(self, rows):
        self.rows = {r["symbol"]: r for r in rows}
        self.asked = []

    async def get_quotes_list(self, symbols):
        self.asked.append(list(symbols))
        return [self.rows[s] for s in symbols if s in self.rows]


def _quote_row(sym, *, etf=True, change=0.5, price=50.0):
    return {"symbol": sym, "name": sym, "price": price, "changePercentage": change,
            "isEtf": etf}


def _related_svc(peers, rows):
    svc = _bare()
    svc.price = _Price(rows)

    class _FMP:
        async def get_stock_peers(self, ticker):
            return list(peers)

    svc.fmp = _FMP()
    return svc


@pytest.mark.asyncio
async def test_a_stock_peer_is_never_shown_as_an_etf():
    svc = _related_svc(["BLK", "IVV"], [_quote_row("BLK", etf=False), _quote_row("IVV")])
    out = await svc._build_related_etfs("XYZQ")
    assert [r.symbol for r in out] == ["IVV"]


@pytest.mark.asyncio
async def test_peers_without_an_isetf_flag_are_not_trusted():
    row = _quote_row("ABCD")
    del row["isEtf"]
    svc = _related_svc(["ABCD"], [row] + [_quote_row(s) for s in E._DEFAULT_RELATED])
    out = await svc._build_related_etfs("XYZQ")
    assert [r.symbol for r in out] == E._DEFAULT_RELATED, "fell back to the default rail"


@pytest.mark.asyncio
async def test_no_etf_peer_falls_back_to_the_default_list():
    rows = [_quote_row("BLK", etf=False), _quote_row("TROW", etf=False)]
    rows += [_quote_row(s) for s in E._DEFAULT_RELATED]
    svc = _related_svc(["BLK", "TROW"], rows)
    out = await svc._build_related_etfs("XYZQ")
    assert [r.symbol for r in out] == E._DEFAULT_RELATED
    assert svc.price.asked[0] == ["BLK", "TROW"]
    assert svc.price.asked[1] == E._DEFAULT_RELATED


@pytest.mark.asyncio
async def test_dropped_peers_are_backfilled_in_fmp_order_from_a_10_prefix():
    peers = [f"P{c}" for c in "ABCDEFGHIJKL"]          # 12 shaped peers
    unpriced = {peers[3], peers[4], peers[5]}           # 4th-6th: no day change
    rows = [_quote_row(p, change=None if p in unpriced else 0.5) for p in peers]
    svc = _related_svc(peers + [peers[0], "xyzq", None, 7, "XYZQ"], rows)
    out = await svc._build_related_etfs("XYZQ")
    assert [r.symbol for r in out] == [peers[i] for i in (0, 1, 2, 6, 7, 8)]
    asked = svc.price.asked[0]
    assert len(asked) <= E._RELATED_PEER_PREFIX == 10
    assert len(asked) == len(set(asked)) and "XYZQ" not in asked


@pytest.mark.asyncio
async def test_a_full_peer_list_still_returns_exactly_six():
    peers = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH"]
    svc = _related_svc(peers, [_quote_row(p) for p in peers])
    out = await svc._build_related_etfs("XYZQ")
    assert [r.symbol for r in out] == peers[:6]


@pytest.mark.asyncio
async def test_the_curated_list_is_unchanged_and_needs_no_isetf_flag():
    rows = [{"symbol": s, "name": s, "price": 10.0, "changePercentage": 0.1}
            for s in E._RELATED_ETFS["SPY"]]
    svc = _related_svc([], rows)
    out = await svc._build_related_etfs("SPY")
    assert [r.symbol for r in out] == E._RELATED_ETFS["SPY"]
    assert svc.price.asked == [E._RELATED_ETFS["SPY"]]


# ── 9. S&P on the ETF's own window; signed zero; year-aware derived ──────────────────────

_NOW = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)


def _path(n=2700, end=date(2026, 12, 18)):
    return _weekday_rows(end, n, start_price=50.0, step=0.0004, wiggle=4.0)


def test_a_gap_in_the_etf_rows_measures_the_sp_on_the_same_dates():
    """SPY and the ETF follow the IDENTICAL price path; the ETF is missing 15 sessions in
    its last month (a halt). Every tile's S&P figure must equal the ETF's."""
    spy = _path()
    etf = spy[:-30] + spy[-15:]
    out = _bare()._build_performance_periods(etf, spy, now=_NOW)
    assert out
    for p in out:
        assert p.sp_return_percent == p.change_percent, p
        assert p.vs_market_percent == 0.0


def test_an_etf_that_stopped_pricing_compares_the_same_months():
    spy = _path()
    cut = date(2026, 6, 30).isoformat()
    etf = [r for r in spy if r["date"] <= cut]
    out = {p.label: p for p in _bare()._build_performance_periods(etf, spy, now=_NOW)}
    for label in ("1 Month", "YTD", "1 Year", "3 Years", "5 Years"):
        assert out[label].sp_return_percent == out[label].change_percent, label
        assert out[label].vs_market_percent == 0.0


def test_spy_without_a_close_near_the_window_edge_refuses_the_sp_side():
    """SPY has a 3-week hole around the ETF's 1-Month start: no S&P line, never a figure
    from a different window. The ETF's own return still shows."""
    etf = _path()
    start_day = date.fromisoformat(etf[-22]["date"])
    spy = [r for r in etf
           if not (start_day - timedelta(days=20) <= date.fromisoformat(r["date"]) <= start_day)]
    out = {p.label: p for p in _bare()._build_performance_periods(etf, spy, now=_NOW)}
    assert out["1 Month"].change_percent is not None
    assert out["1 Month"].sp_return_percent is None and out["1 Month"].vs_market_percent is None
    # Windows SPY does cover still compare.
    assert out["1 Year"].sp_return_percent == out["1 Year"].change_percent


def test_an_empty_or_junk_spy_series_gives_no_sp_line():
    etf = _path(400)
    for spy in ([], [None, "x", {"date": None, "close": 5}, {"date": "2026-12-01"}]):
        for p in _bare()._build_performance_periods(etf, spy, now=_NOW):
            assert p.sp_return_percent is None and p.vs_market_percent is None


def test_signed_zero_is_positive_zero():
    """250.00 → 249.99 is -0.004%: `round` gave -0.0, which the app printed "+-0.00%"."""
    etf = _weekday_rows(date(2026, 12, 18), 30, start_price=250.0, step=0.0)
    etf[-1] = dict(etf[-1], close=249.99)
    spy = _weekday_rows(date(2026, 12, 18), 30, start_price=680.03, step=0.0)
    spy[-1] = dict(spy[-1], close=680.00)
    out = {p.label: p for p in _bare()._build_performance_periods(etf, spy, now=_NOW)}
    m = out["1 Month"]
    assert m.change_percent == 0.0 and math.copysign(1, m.change_percent) == 1
    assert m.sp_return_percent == 0.0 and math.copysign(1, m.sp_return_percent) == 1
    assert m.vs_market_percent == 0.0 and math.copysign(1, m.vs_market_percent) == 1
    wire = json.dumps(m.model_dump())
    assert "-0.0" not in wire, wire


def _et(*args):
    return datetime(*args, tzinfo=ET)


@pytest.mark.parametrize("cached_at,now,fresh", [
    (_et(2026, 12, 31, 19), _et(2027, 1, 1, 10), False),   # Jan 1 2027 is a Friday
    (_et(2027, 12, 31, 19), _et(2028, 1, 3, 11), False),   # Jan 1 2028 is a Saturday
    (_et(2026, 12, 15, 19), _et(2026, 12, 16, 10), True),  # same year: unchanged
    (_et(2026, 12, 31, 19), _et(2026, 12, 31, 23, 59), True),
])
def test_tier2_derived_is_year_aware_on_the_et_clock(cached_at, now, fresh):
    utc = timezone.utc
    assert E.ETFService._tier2_is_fresh(
        "derived", cached_at.astimezone(utc), now.astimezone(utc)) is fresh


def test_tier2_charts_keep_close_cycle_freshness_only():
    utc = timezone.utc
    assert E.ETFService._tier2_is_fresh(
        "chart:5Y:1day", _et(2026, 12, 31, 19).astimezone(utc),
        _et(2027, 1, 1, 10).astimezone(utc)) is True


def _freeze(monkeypatch, at: datetime):
    real_cycle = E.current_close_cycle_start
    monkeypatch.setattr(E.time, "time", lambda: at.timestamp())
    monkeypatch.setattr(E, "current_close_cycle_start", lambda now=None: real_cycle(now or at))


@pytest.mark.asyncio
async def test_a_tier1_derived_bundle_from_last_year_is_rebuilt_on_jan_1(monkeypatch):
    """Written Thu Dec 31 19:00 ET (after the close cycle turned), read Fri Jan 1 00:30 ET:
    the same close cycle and inside the 12 h TTL, but a different ET year."""
    key = "etf:derived:QQQ"
    stale = {"marker": "built Dec 31", "sma_50": 1.0}
    _freeze(monkeypatch, _et(2026, 12, 31, 19))
    E._cache_set(key, dict(stale), E._DERIVED_TTL)
    _freeze(monkeypatch, _et(2027, 1, 1, 0, 30))
    # A caller without the year rule (the history key: no YTD in it) still gets it.
    assert E._cache_get_settled(key) == stale
    assert E._cache_get_settled(key, same_et_year=True) is None

    _freeze(monkeypatch, _et(2026, 12, 31, 19))
    E._cache_set(key, dict(stale), E._DERIVED_TTL)
    _freeze(monkeypatch, _et(2027, 1, 1, 0, 30))
    rows = _weekday_rows(date(2026, 12, 31), 600)
    svc, puts = _derived_svc({"QQQ": rows, "SPY": rows})
    derived = await svc._get_derived("QQQ")
    assert "marker" not in derived, "served last year's bundle on Jan 1"
    assert puts == [("QQQ", "derived")]


def test_a_same_year_tier1_derived_bundle_is_kept(monkeypatch):
    key = "etf:derived:QQQ"
    _freeze(monkeypatch, _et(2026, 12, 15, 19))
    E._cache_set(key, {"sma_50": 1.0}, E._DERIVED_TTL)
    _freeze(monkeypatch, _et(2026, 12, 16, 1))     # same cycle, inside the 12 h TTL
    assert E._cache_get_settled(key, same_et_year=True) == {"sma_50": 1.0}
