"""Every screen that shows a market cap, or a figure built on one, counts every share class
(2026-12-25; the rule: test_share_classes.py, the read: test_company_shares_service.py).

The company here has 752M class B shares, listed, and 100M class A shares that FMP leaves out:
$75.2B from FMP, $85.2B in truth. The usual check is that a build on FMP's short row equals the
same build on a row FMP sent right. The figures that never rested on the cap must not move, FMP's
own rows stay as sent in every cache, and a build made before the filing could be read is served
but never stored.
"""
from __future__ import annotations

import asyncio
import copy
import inspect
import re
from dataclasses import replace
from datetime import date, timedelta

import pytest

from app.config import settings
from app.integrations.fmp import FMPNotEntitledException
from app.integrations.sec_edgar import SECUnavailableException
from app.services import company_shares_service as css
from app.services import health_check_service as hc
from app.services import health_snapshot_service as hs
from app.services import market_movers_service as mm
from app.services import price_service as ps
from app.services import signal_of_confidence_service as soc
from app.services import stock_overview_service as sos
from app.services import valuation_snapshot_service as vss
from app.services.agents import ticker_report_data_collector as col
from app.services.corporate_actions_service import AdjustmentEvent
from app.utils import share_classes as sc

from _share_class_fakes import FakeSec, install, statement, two_classes

_CIK = "0001090727"
_PRICE = 100.0
_SHORT, _WHOLE = 75.2e9, 85.2e9                       # 752M and 852M shares at $100
_UP = 852 / 752


@pytest.fixture(autouse=True)
def _no_stored_closes(monkeypatch):
    monkeypatch.setattr(ps.PriceService, "_select_closes", staticmethod(lambda syms: []))


def _page(symbol="TWO"):
    return two_classes(100e6, 752e6, symbol=symbol)


def _profile(cap=_SHORT, **fields):
    return {"symbol": "TWO", "companyName": "Two Classes", "price": _PRICE, "mktCap": cap,
            "marketCap": cap, "cik": _CIK, "currency": "USD", "sector": "Industrials",
            "industry": "Integrated Freight & Logistics", "exchange": "NYSE", "isEtf": False,
            "isFund": False, "averageVolume": 5e6, "volume": 4e6, "change": 1.0,
            "changePercentage": 1.0, **fields}


async def _known(monkeypatch, **kwargs):
    """The service, after somebody opened the company's page once."""
    service = install(monkeypatch, _page(), **kwargs)
    await service.company_rows("TWO", profile=_profile(), statements=statement(851e6))
    return service


def _unreadable(monkeypatch):
    return install(monkeypatch, sec=FakeSec(_page(), fail=SECUnavailableException("503")))


def _switched_off(monkeypatch):
    monkeypatch.setattr(settings, "SEC_EDGAR_USER_AGENT", "")


def _never_marked(value):
    text = repr(value)
    assert sc.WHOLE_KEY not in text and sc.WHOLE_SHARES_KEY not in text, "an internal key got out"


# ── the price service: every quote and every list ───────────────────────────


@pytest.fixture
def prices(monkeypatch):
    from test_price_service import _FakeFMP, _install, _screener_row

    ps._cache.clear()
    monkeypatch.setattr(ps.PriceService, "_select_closes",
                        staticmethod(lambda syms: [{"symbol": "TWO", "close": 99.0}]))
    fake = _install(monkeypatch, _FakeFMP(
        screener=[_screener_row("TWO", _PRICE, marketCap=_SHORT), _screener_row("ONE", 10.0)],
        profiles={"TWO": _profile(), "OUT": _profile(symbol="OUT", price=7.0)}))
    yield fake
    ps._cache.clear()


@pytest.mark.asyncio
async def test_every_quote_counts_every_class_and_the_caches_keep_fmps_rows(monkeypatch, prices):
    service = ps.PriceService()
    install(monkeypatch, _page())
    assert (await service.get_quotes(["TWO"]))["TWO"]["marketCap"] == _SHORT, "nobody has checked"
    await _known(monkeypatch)

    batch = await service.get_quotes(["TWO", "ONE"])
    assert batch["TWO"]["marketCap"] == pytest.approx(_WHOLE)
    assert batch["ONE"]["marketCap"] == 5e9 and sc.WHOLE_KEY not in batch["ONE"]
    # The two single paths, each twice: the read, then its own cache.
    for _ in range(2):
        assert (await service.get_quote("TWO"))["marketCap"] == pytest.approx(_WHOLE)
        assert (await service.get_quote_strict("TWO"))["marketCap"] == pytest.approx(_WHOLE)

    assert prices.profile_calls == ["TWO", "TWO"]
    assert ps._cache[ps._UNIVERSE_KEY][1]["TWO"]["marketCap"] == _SHORT
    for key in ("price:quote:TWO", "quote:TWO"):
        assert ps._cache[key][1]["marketCap"] == _SHORT, key
    _never_marked(ps._cache)


@pytest.mark.asyncio
async def test_a_price_for_the_other_class_is_only_looked_up(monkeypatch, prices):
    cached = ps.PriceService.cached_price
    assert cached("TWO") is None
    await ps.PriceService().get_quotes(["TWO", "OUT"])
    reads = list(prices.profile_calls)
    assert (cached("TWO"), cached("OUT"), cached("NONE")) == (_PRICE, 7.0, None)
    assert prices.profile_calls == reads

    for key in (ps._UNIVERSE_KEY, "price:quote:OUT"):
        stamp, value = ps._cache[key]
        ps._cache[key] = (stamp - ps._UNIVERSE_CLOSED_TTL - 1, value)
    assert (cached("TWO"), cached("OUT")) == (None, None), "too old to value a company with"


@pytest.mark.asyncio
async def test_the_movers_table_and_homes_size_floors(monkeypatch):
    from app.services.home_dashboard_service import _is_quality_company
    from test_market_movers_service import _screener, _wire

    mm._cache.clear()
    await _known(monkeypatch)
    _wire(monkeypatch, [_screener("TWO", _PRICE, mcap=_SHORT, avg=5e6), _screener("ONE", 10.0)],
          {"TWO": {"close": 99.0}, "ONE": {"close": 10.0}})
    try:
        rows = await mm.MarketMoversService().get_universe()
        assert rows["TWO"]["marketCap"] == pytest.approx(_WHOLE)
        assert sc.WHOLE_KEY not in rows["ONE"] and rows["ONE"]["marketCap"] == 5e9
        assert _is_quality_company(rows["TWO"])

        # A cap left out hides the figure, not the company.
        known = css._service._records["TWO"]
        css._service._records["TWO"] = replace(known, whole=replace(known.whole, known=False))
        mm._cache.clear()
        row = (await mm.MarketMoversService().get_universe())["TWO"]
        assert row["marketCap"] is None and _is_quality_company(row)
        assert not _is_quality_company({**row, sc.WHOLE_KEY: 1e6}), "a tiny one is still tiny"
    finally:
        mm._cache.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("fmps_cap, shown", [(_SHORT, ["TWO"]), (1e6, [])])
async def test_the_most_shorted_list_keeps_a_company_whose_cap_is_left_out(
        monkeypatch, fmps_cap, shown):
    from test_fabricated_zero_sweep import _short_universe_of, _shorts_service

    _short_universe_of(monkeypatch, ["TWO"], [{
        "symbol": "TWO", "name": "Two Classes", "price": _PRICE, "changesPercentage": 1.0,
        "marketCap": None, sc.WHOLE_KEY: fmps_cap}])
    card = await _shorts_service(monkeypatch)._build_shorts()
    assert [row.symbol for row in (card.entries if card else [])] == shown
    _never_marked(card)


@pytest.mark.asyncio
async def test_the_other_readers_of_a_profiles_cap(monkeypatch):
    from app.services import portfolio_insights_service as pis
    from app.services import signals_service
    from app.services._classification_common import classification_from_profile
    from app.services.trending_service import TrendingService
    from test_health_snapshot_parity_2026_11_14 import _Rows
    from test_signals_detail import _FakeFMP, _FakeSupabase, _svc

    await _known(monkeypatch)
    assert classification_from_profile(_profile())["market_cap"] == pytest.approx(_WHOLE)
    assert TrendingService._format_company("TWO", _profile()) == \
        TrendingService._format_company("TWO", _profile(_WHOLE))

    monkeypatch.setattr(signals_service, "get_supabase", lambda: _FakeSupabase({}))
    signals = _svc()
    signals.fmp = _FakeFMP(profile=_profile())
    detail = await signals._build_ticker_detail("congress", "TWO")
    assert detail.market_cap == pytest.approx(_WHOLE)

    class _Batch:
        async def get_company_profiles_batch(self, symbols):
            return [_profile()]

    monkeypatch.setattr(pis, "get_fmp_client", lambda: _Batch())
    monkeypatch.setattr(pis, "_profile_checked", {})
    stored = []

    class _Holdings(_Rows):
        def update(self, change):
            stored.append(change)
            return self

    monkeypatch.setattr(pis, "get_supabase", _Holdings)
    holding = {"ticker": "TWO", "asset_type": "stock", "sector": None, "market_cap": None}
    await pis.PortfolioInsightsService.__new__(pis.PortfolioInsightsService)._enrich_missing(
        "u", [holding])
    assert holding["market_cap"] == pytest.approx(_WHOLE)
    assert [row["market_cap"] for row in stored] == [holding["market_cap"]]


@pytest.mark.asyncio
async def test_a_cap_left_out_never_overwrites_a_stored_one_with_a_blank(monkeypatch):
    from app.services._classification_common import classification_from_profile

    service = install(monkeypatch, _page())
    await service.company_rows("TWO", profile=_profile(), statements=statement(800e6))
    stored = classification_from_profile(_profile())
    assert "market_cap" not in stored and stored["sector"] == "Industrials"


# ── the stock page ──────────────────────────────────────────────────────────


def _bundle(cap=_SHORT, **fields):
    return {
        # A cached bundle's profile holds no live price, and an older cap.
        "profile": {k: v for k, v in _profile(cap - 1e9).items() if k != "price"},
        "income_quarterly": statement(851e6, reportedCurrency="USD", epsDiluted=1.5),
        "shares_float": {"floatShares": 740e6, "freeFloat": 98.4, "outstandingShares": 752e6},
        "spy_historical": [{"date": "2026-12-01", "close": 600.0}],
        **fields,
    }


def _live(cap=_SHORT):
    return {"quote": {"symbol": "TWO", "price": _PRICE, "marketCap": cap}, "chart_data": []}


def _page_service(monkeypatch, cap=_SHORT, bundle=None, live=None):
    from test_stock_overview_cold_path import _priced
    from test_stock_overview_event_loop import _service

    svc = _service()
    _priced(monkeypatch, svc, fundamentals=bundle or _bundle(cap))

    async def _volatile(ticker, chart_range, interval, extended_hours, **kwargs):
        return live or _live(cap)

    monkeypatch.setattr(svc, "_get_volatile", _volatile)
    return svc


def _stats(page):
    return {item.label: item.value for group in page.key_statistics_groups
            for item in group.statistics}


@pytest.mark.asyncio
async def test_the_stock_page_shows_the_whole_company(monkeypatch):
    install(monkeypatch, _page())
    bundle, live = _bundle(), _live()
    svc = _page_service(monkeypatch, bundle=bundle, live=live)
    page = await svc.get_overview("TWO", "3M", "1day", False)
    stats = _stats(page)
    assert stats["Market Cap"] == "$85.20B" and stats["Shares Outstanding"] == "852.00M"
    assert not page.incomplete_sections
    _never_marked(page.model_dump())
    assert (bundle, live) == (_bundle(), _live()), "both are the caches' own objects"

    sos._cache.clear()
    right = await _page_service(monkeypatch, _WHOLE).get_overview("TWO", "3M", "1day", False)
    assert {k: v for k, v in _stats(right).items() if k != "Shares Outstanding"} == \
        {k: v for k, v in stats.items() if k != "Shares Outstanding"}
    sos._cache.clear()


@pytest.mark.asyncio
async def test_a_page_without_a_live_quote_goes_by_the_profile(monkeypatch):
    install(monkeypatch, _page())
    fund = {**_bundle(), "profile": _profile()}
    before = copy.deepcopy(fund)
    quote, whole, settled = await sos._on_every_share_class("TWO", {}, fund)
    assert quote == {} and settled, "a missing quote is not made up from the profile"
    assert fund == before and whole["profile"]["mktCap"] == pytest.approx(_WHOLE)
    svc = sos.StockOverviewService.__new__(sos.StockOverviewService)
    _, groups = svc._build_key_statistics(quote, whole["profile"], [], [], _PRICE,
                                          shares_float_data={"outstandingShares": 752e6})
    stats = {item.label: item.value for group in groups for item in group.statistics}
    assert (stats["Market Cap"], stats["Shares Outstanding"]) == ("$85.20B", "852.00M")


@pytest.mark.asyncio
async def test_the_stock_page_leaves_an_unknown_cap_out(monkeypatch):
    """FMP's own figure must not come back through the profile the page falls back to."""
    install(monkeypatch, _page())
    svc = _page_service(monkeypatch, bundle=_bundle(income_quarterly=statement(800e6)))
    page = await svc.get_overview("TWO", "3M", "1day", False)
    stats = _stats(page)
    assert stats["Market Cap"] == stats["Shares Outstanding"] == "—"
    assert not page.incomplete_sections, "this is the answer, not a page to load again"
    sos._cache.clear()


@pytest.mark.asyncio
async def test_a_page_built_before_the_filing_was_read_is_not_kept(monkeypatch):
    service = _unreadable(monkeypatch)
    svc = _page_service(monkeypatch)
    page = await svc.get_overview("TWO", "3M", "1day", False)
    assert _stats(page)["Market Cap"] == "$75.20B"
    assert page.incomplete_sections == ["share_count"]

    service._client.fail = None
    service._retry_at.clear()
    page = await svc.get_overview("TWO", "3M", "1day", False)
    assert _stats(page)["Market Cap"] == "$85.20B" and not page.incomplete_sections
    sos._cache.clear()


@pytest.mark.asyncio
async def test_chats_key_facts_match_the_page(monkeypatch):
    from test_stock_overview_key_facts import _svc

    install(monkeypatch, _page())
    quote = {"symbol": "TWO", "price": _PRICE, "marketCap": _SHORT}
    facts = await _svc(monkeypatch, bundle=_bundle(), quote=quote).get_key_facts("TWO")
    assert facts["rows"]["Market Cap"] == "$85.20B"
    assert facts["rows"]["Shares Outstanding"] == "852.00M"
    _never_marked(facts)


@pytest.mark.parametrize("known, shares_shown", [(True, "852.00M"), (False, "—")])
def test_free_float_is_still_a_share_of_the_reported_count(known, shares_shown):
    """The percentage and the count it is of are one FMP row: the repaired count is not its base."""
    row = sc.whole_quote_row(
        {"price": _PRICE, "marketCap": _SHORT},
        sc.WholeCount(752e6, (sc.CountedClass(100e6, False), sc.CountedClass(752e6, True)), known),
        lambda symbol: None)
    svc = sos.StockOverviewService.__new__(sos.StockOverviewService)
    shares = {"freeFloat": 98.4, "outstandingShares": 752e6}
    _, groups = svc._build_key_statistics(row, {}, [], [], _PRICE, shares_float_data=shares)
    stats = {item.label: item.value for group in groups for item in group.statistics}
    assert stats["Shares Outstanding"] == shares_shown
    assert stats["Free Float"] == "739.97M"                  # 98.4% of 752M


# ── the two routes that pass FMP's row on ───────────────────────────────────


@pytest.mark.asyncio
async def test_the_profile_route(monkeypatch):
    from test_overview_deepcheck_2026_12_21_b1 import _route, _RouteFMP

    await _known(monkeypatch)
    sent = await _route(monkeypatch, _RouteFMP(_profile())).get_stock_details("TWO")
    assert sent["mkt_cap"] == pytest.approx(_WHOLE) == sent["market_cap"]
    right = await _route(monkeypatch, _RouteFMP(_profile(_WHOLE))).get_stock_details("TWO")
    assert sent.keys() == right.keys(), "no internal key reaches the app"


@pytest.mark.asyncio
async def test_the_quote_route(monkeypatch):
    from app.api.v1.endpoints import stocks
    from test_overview_deepcheck_2026_12_21_b1 import _route, _RouteFMP

    await _known(monkeypatch)

    class _FMP(_RouteFMP):
        async def get_shares_float(self, ticker):
            return {"outstandingShares": 752e6}

        def __getattr__(self, name):
            async def _nothing(*a, **k):
                return []
            return _nothing

    async def _quote(cap):
        _route(monkeypatch, _FMP(_profile(cap)))
        row = css._service.quote_row({"symbol": "TWO", "price": _PRICE, "marketCap": cap})

        class _Price:
            async def get_quote(self, symbol):
                return row

            async def with_plain_change(self, r):
                return r
        monkeypatch.setattr(stocks, "price_source", lambda *a: _Price())
        return await stocks.get_stock_quote("TWO")

    sent, right = await _quote(_SHORT), await _quote(_WHOLE)
    assert sent["market_cap"] == pytest.approx(_WHOLE)
    assert sent["shares_outstanding"] == pytest.approx(852e6)
    assert sent.keys() == right.keys()


# ── the Price card ──────────────────────────────────────────────────────────

_RATIOS = {
    "priceToEarningsRatioTTM": 15.0, "priceToBookRatioTTM": 5.0, "priceToSalesRatioTTM": 1.0,
    "priceToFreeCashFlowRatioTTM": 20.0, "enterpriseValueMultipleTTM": 9.0,
    "revenuePerShareTTM": 88.36, "priceToEarningsGrowthRatioTTM": 1.5,
}
_METRICS = {
    "marketCap": _SHORT, "enterpriseValueTTM": 90e9, "evToEBITDATTM": 9.0,
    "freeCashFlowYieldTTM": 0.05, "earningsYieldTTM": 0.066,
}


async def _written(writes):
    """What reached the table: the write runs behind the answer."""
    for _ in range(30):
        if writes:
            break
        await asyncio.sleep(0.01)
    return writes


async def _price_card(monkeypatch, *, right=False, own_sums=False):
    from test_valuation_snapshot_earnings_stamp_2026_12_20 import _svc

    ev = 100 / 90
    ratios = dict(_RATIOS, priceToSalesRatioTTM=_UP, priceToFreeCashFlowRatioTTM=20 * _UP,
                  enterpriseValueMultipleTTM=9 * ev, revenuePerShareTTM=88.36) if right else _RATIOS
    metrics = dict(_METRICS, marketCap=_WHOLE, enterpriseValueTTM=100e9, evToEBITDATTM=9 * ev,
                   freeCashFlowYieldTTM=0.05 / _UP) if right else _METRICS
    rows = {}
    if own_sums:             # FMP sent no P/FCF and no EV multiple: the card works them out
        kept = ("priceToSalesRatioTTM", "revenuePerShareTTM", "priceToEarningsRatioTTM")
        ratios = {k: ratios[k] for k in kept}
        metrics = {k: metrics[k] for k in ("marketCap", "freeCashFlowYieldTTM")}
        year = {"date": "2025-12-31", "reportedCurrency": "USD"}
        rows = {"get_income_statement": [{**year, "ebitda": 10e9}],
                "get_balance_sheet": [{**year, "totalDebt": 24e9, "cashAndCashEquivalents": 6e9}]}
    svc = _svc(monkeypatch, get_company_profile=_profile(_WHOLE if right else _SHORT),
               get_ratios_ttm=[dict(ratios)], get_key_metrics_ttm=[dict(metrics)], **rows)
    card, degraded = await svc.get_price_snapshot_with_status("TWO")
    assert degraded == []
    return {m.name: m.value for m in card.metrics}, await _written(svc.supabase.upserts)


@pytest.mark.asyncio
@pytest.mark.parametrize("own_sums", [False, True])
async def test_the_price_card(monkeypatch, own_sums):
    install(monkeypatch, _page())
    repaired, writes = await _price_card(monkeypatch, own_sums=own_sums)
    assert len(writes) == 1 and writes[0]["response_json"][vss._VERSION_KEY] >= 15
    right, _ = await _price_card(monkeypatch, right=True, own_sums=own_sums)
    assert repaired == right

    _switched_off(monkeypatch)
    before, _ = await _price_card(monkeypatch, own_sums=own_sums)
    moved = {name for name in before if before[name] != repaired[name]}
    assert len(moved) == 3 and all(
        re.search(r"Sales|Cash Flow|FCF|EBITDA|P/S", name) for name in moved), moved


@pytest.mark.asyncio
async def test_a_price_card_built_before_the_filing_was_read_is_not_stored(monkeypatch):
    _unreadable(monkeypatch)
    card, writes = await _price_card(monkeypatch)
    assert card and writes == [], "served on FMP's figures, and not degraded"


# ── the Altman Z ────────────────────────────────────────────────────────────

_RATE = {"USD": 1.0, "CNY": 6.67}                     # the statements' currency, per dollar
_BALANCE = {"date": "2026-09-30", "totalAssets": 70e9,
            "totalLiabilities": 50e9, "totalCurrentAssets": 20e9, "totalCurrentLiabilities": 16e9,
            "retainedEarnings": 20e9, "totalStockholdersEquity": 20e9, "totalDebt": 24e9}


def _quarters(money):
    return [{"date": d, "reportedCurrency": money, "operatingIncome": 2e9, "revenue": 22e9,
             "interestExpense": 0.2e9, "netIncome": 1.5e9, "ebitda": 3e9,
             "weightedAverageShsOut": 851e6}
            for d in ("2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31")]


def _health_answers(cap, money="USD"):
    return {
        "get_company_profile": _profile(cap),
        "get_ratios_ttm": [{"debtToEquityRatioTTM": 1.2, "priceToEarningsRatioTTM": 15.0,
                            "interestCoverageRatioTTM": 10.0, "currentRatioTTM": 1.25,
                            "quickRatioTTM": 1.2}],
        "get_key_metrics_ttm": [{"marketCap": cap * _RATE[money], "returnOnEquityTTM": 0.3}],
        "get_balance_sheet": [dict(_BALANCE, reportedCurrency=money)],
        "get_income_statement": _quarters(money),
        "get_earning_calendar_full": [],
    }


async def _health(monkeypatch, cap, money):
    from test_health_check_deepcheck_altman import _FakeFMP, _Lookup

    svc = hc.HealthCheckService.__new__(hc.HealthCheckService)
    svc.supabase, svc.fmp = None, _FakeFMP(_health_answers(cap, money))
    monkeypatch.setattr(hc, "get_sector_benchmark_lookup", lambda: _Lookup())
    response, stamp = await svc._build_health_check("TWO")
    return {m.type: m.value for m in response.metrics}, response, stamp


@pytest.mark.asyncio
@pytest.mark.parametrize("money", ["USD", "CNY"])
async def test_the_health_checks_altman_z(monkeypatch, money):
    install(monkeypatch, _page())
    repaired, response, stamp = await _health(monkeypatch, _SHORT, money)
    right, _, right_stamp = await _health(monkeypatch, _WHOLE, money)
    assert repaired == right and stamp == right_stamp != hc.CALENDAR_UNKNOWN

    _unreadable(monkeypatch)
    before, response, stamp = await _health(monkeypatch, _SHORT, money)
    assert {k for k in before if before[k] != repaired[k]} == {"altman_z_score"}
    assert stamp == hc.CALENDAR_UNKNOWN, "served, never stored"
    assert not response.degraded


@pytest.mark.asyncio
@pytest.mark.parametrize("money", ["USD", "CNY"])
async def test_the_health_cards_own_altman_z(monkeypatch, money):
    """The card's second path, for when there is no Health Check. Only one the licence refuses for
    good lets this path be stored."""
    from test_health_check_deepcheck_altman import _FakeFMP, _Lookup

    class _Refused:
        async def get_health_check(self, *a, **k):
            raise FMPNotEntitledException("not in the package")

    monkeypatch.setattr(hc, "get_health_check_service", lambda: _Refused())
    monkeypatch.setattr(hs, "get_sector_benchmark_lookup", lambda: _Lookup())

    async def _card(cap):
        svc = hs.HealthSnapshotService.__new__(hs.HealthSnapshotService)
        svc.supabase, svc.fmp = None, _FakeFMP(_health_answers(cap, money))
        card, degraded = await svc._compute_with_status("TWO")
        assert degraded == []
        return {m.name: m.value for m in card.metrics}, \
            hs._take_build_stamp("health_snapshot:TWO", card)

    install(monkeypatch, _page())
    repaired, stamp = await _card(_SHORT)
    assert (repaired, stamp) == await _card(_WHOLE) and stamp is None
    _unreadable(monkeypatch)
    before, stamp = await _card(_SHORT)
    assert {k for k in before if before[k] != repaired[k]} == {"Altman Z-Score"}
    assert stamp == hs.CALENDAR_UNKNOWN, "served, never stored"


# ── the payout card ─────────────────────────────────────────────────────────


async def _payout(monkeypatch, cap, *, money="USD", profile=None, quote=None, payments=False):
    from test_soc_deepcheck import _FMP, _QEND, _CorporateActions, _served, _wire

    dates = _QEND[-8:]
    cash = [{"date": d, "reportedCurrency": money, "commonDividendsPaid": -1.4e9,
             "netDividendsPaid": -1.4e9, "commonStockRepurchased": -0.5e9,
             "netCommonStockIssuance": -0.5e9, "freeCashFlow": 2e9, "period": "Q1"} for d in dates]
    income = [{"date": d, "reportedCurrency": money, "weightedAverageShsOut": 851e6,
               "weightedAverageShsOutDil": 853e6, "netIncome": 1.5e9, "epsDiluted": 1.8,
               "period": "Q1"} for d in dates]
    # FMP's own market-cap history has every class: only "now" is short.
    history = []
    day = date.fromisoformat(dates[0]) - timedelta(days=30)
    while day <= date.fromisoformat(dates[-1]):
        history.append({"symbol": "TWO", "date": day.isoformat(), "marketCap": 80e9})
        day += timedelta(days=1)
    if profile is None:
        profile = _profile(cap, lastDividend=6.5)
    quote = quote or {"symbol": "TWO", "marketCap": cap, "price": _PRICE, "previousClose": _PRICE}
    fmp = _FMP(cashflow=cash, income=income, profile=[profile], quote=quote, hist=history)

    async def _own_cap(ticker):
        return [{"marketCap": cap * _RATE[money]}]
    fmp.get_key_metrics_ttm = _own_cap
    actions = _CorporateActions()
    if payments:                       # a steady payer FMP's two price series can be read for
        days = [(date(2023, 1, 2) + timedelta(days=n)).isoformat() for n in range(1350)]

        async def _closes(*a, **k):
            return [{"date": d, "close": _PRICE} for d in days]

        async def _paid(*a, **k):
            return [AdjustmentEvent(d, 0.98375, prev_close=_PRICE, amount=1.625)
                    for d in days if d[5:] in ("02-14", "05-14", "08-14", "11-14")]
        fmp.get_historical_prices, actions.get_dividend_events_or_none = _closes, _paid
    svc = _wire(fmp, actions)

    async def _nothing_to_correct(*a, **k):                # its own SEC check, not this one
        return {}, False
    monkeypatch.setattr(svc, "_verify_buybacks", _nothing_to_correct)
    return await _served(svc, "TWO", monkeypatch)


def _figures(card):
    return {k: v for k, v in card.model_dump().items() if k != "as_of"}


@pytest.mark.asyncio
async def test_the_payout_card(monkeypatch):
    install(monkeypatch, _page())
    repaired, writes = await _payout(monkeypatch, _SHORT)
    assert len(writes) == 1
    right, _ = await _payout(monkeypatch, _WHOLE)
    assert _figures(repaired) == _figures(right)

    _unreadable(monkeypatch)
    before, writes = await _payout(monkeypatch, _SHORT)
    assert writes == [], "served, never stored"
    moved = {k for k, v in _figures(before).items() if v != _figures(repaired)[k]}
    assert moved == {"summary"}, "the bars rest on FMP's history, which was right already"
    assert before.degraded == repaired.degraded == []


@pytest.mark.asyncio
async def test_a_payout_card_counted_per_share(monkeypatch):
    """Its dividend yields are payments over the share price: only the buyback yield follows the cap."""
    install(monkeypatch, _page())
    repaired, _ = await _payout(monkeypatch, _SHORT, payments=True)
    right, _ = await _payout(monkeypatch, _WHOLE, payments=True)
    assert _figures(repaired) == _figures(right)
    _switched_off(monkeypatch)
    before, _ = await _payout(monkeypatch, _SHORT, payments=True)
    short, whole = before.summary, repaired.summary
    assert short.dividend_yield_basis == whole.dividend_yield_basis == "per_share"
    assert (short.dividend_yield, short.buyback_yield, short.total_yield) == (6.5, 2.66, 9.16)
    assert (whole.dividend_yield, whole.buyback_yield, whole.total_yield) == (6.5, 2.35, 8.85)


@pytest.mark.asyncio
async def test_the_payout_cards_currency_rate_is_read_from_fmps_own_pair(monkeypatch):
    """The rate is one FMP cap over another, on the same shares. With the profile's currency gone
    the quote is one of the two, and the price service may have repaired it a moment ago."""
    service = await _known(monkeypatch)
    quote = {"symbol": "TWO", "marketCap": _SHORT, "price": _PRICE, "currency": "USD"}
    asked = dict(money="CNY", profile={"companyName": "Two Classes"})
    sent, _ = await _payout(monkeypatch, _SHORT, quote=dict(quote), **asked)
    repaired, _ = await _payout(monkeypatch, _SHORT, quote=service.quote_row(quote), **asked)
    assert _figures(repaired) == _figures(sent) and sent.degraded == []
    right, _ = await _payout(monkeypatch, _WHOLE, quote=dict(quote, marketCap=_WHOLE), **asked)
    assert _figures(repaired)["summary"] == _figures(right)["summary"]


# ── the fair value estimate ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_estimates_own_checks_read_the_whole_company(monkeypatch):
    """`build_inputs` reads the cap for two checks: debt against it, and the count behind it."""
    from app.services import dcf_fair_value_service as dcf

    seen = []
    monkeypatch.setattr(dcf, "build_inputs",
                        lambda ticker, as_of, **legs: seen.append(legs["profile"]) or 1 / 0)

    class _FMP:
        def __getattr__(self, name):
            async def _rows(*a, **k):
                if name == "get_company_profile":
                    return _profile()
                return statement(851e6) if k.get("period") == "quarter" else [{"date": "2025-12-31"}]
            return _rows

    class _Fred:
        async def get_observations(self, *a, **k):
            return []

    monkeypatch.setattr(dcf, "rf_average_pct", lambda *a: 4.0)
    monkeypatch.setattr(dcf, "rf_recent_pct", lambda *a: 4.0)
    monkeypatch.setattr(dcf, "rf_latest_date", lambda *a: date(2026, 12, 22))
    svc = dcf.DcfFairValueService.__new__(dcf.DcfFairValueService)
    svc.fmp, svc.fred = _FMP(), _Fred()
    install(monkeypatch, _page())
    with pytest.raises(ZeroDivisionError):
        await svc._compute("TWO")
    assert seen[0]["marketCap"] == pytest.approx(_WHOLE)


# ── the research report ─────────────────────────────────────────────────────


def _collected(cap=_SHORT, **fields):
    up = cap / _SHORT
    out = col.CollectedTickerData(ticker="TWO", persona_key="warren_buffett", profile=_profile(cap))
    out.income_q = statement(851e6)
    out.ratios_ttm = [dict(_RATIOS, priceToSalesRatioTTM=up), {"older": 1}]
    out.focal_km_ttm = dict(_METRICS, marketCap=cap)
    for key, value in fields.items():
        setattr(out, key, value)
    return out


@pytest.mark.asyncio
async def test_the_reports_three_rows_move_together(monkeypatch):
    service = install(monkeypatch, _page())
    waits, ask = [], service.company_rows

    async def _rows(*args, wait=css.CHECK_WAIT_SECONDS, **kwargs):
        waits.append(wait)
        return await ask(*args, wait=wait, **kwargs)
    monkeypatch.setattr(service, "company_rows", _rows)
    out = _collected()
    await col._count_every_share_class(out)
    assert out.profile["mktCap"] == pytest.approx(_WHOLE) == out.focal_km_ttm["marketCap"]
    assert out.ratios_ttm[0]["priceToSalesRatioTTM"] == pytest.approx(_UP)
    assert out.ratios_ttm[0]["priceToEarningsRatioTTM"] == 15.0 and out.ratios_ttm[1] == {"older": 1}
    assert out.degraded_sections == []
    assert waits == [10.0], "a report can wait longer for the filing than a page"
    line = next(x for x in col.build_financial_context(out).splitlines() if "Market Cap" in x)
    assert line == next(x for x in col.build_financial_context(_collected(_WHOLE)).splitlines()
                        if "Market Cap" in x)


@pytest.mark.asyncio
async def test_a_report_never_prints_an_unknown_cap_as_zero(monkeypatch):
    install(monkeypatch, _page())
    out = _collected(income_q=statement(800e6))
    await col._count_every_share_class(out)
    assert out.profile["mktCap"] is None
    text = col.build_financial_context(out)
    assert "Market Cap: N/A" in text and "Market Cap: $0" not in text
    del out.profile["mktCap"]
    assert "Market Cap: N/A" in col.build_financial_context(out)
    assert col._cap_usd(out.profile) == _SHORT, "its size still ranks its rivals"


@pytest.mark.asyncio
async def test_a_report_made_before_the_filing_was_read_is_shared_with_nobody(monkeypatch):
    _unreadable(monkeypatch)
    out = _collected()
    await col._count_every_share_class(out)
    assert out.profile["mktCap"] == _SHORT and out.degraded_sections == ["share_count:transient"]


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [None, {}, [], "x", [None]])
async def test_a_report_with_missing_rows_is_left_as_it_is(monkeypatch, rows):
    install(monkeypatch, _page())
    out = _collected(ratios_ttm=rows, focal_km_ttm=None, income_q=rows, profile={})
    await col._count_every_share_class(out)
    assert out.profile == {} and out.ratios_ttm == rows and out.focal_km_ttm == {}


def test_the_reports_second_pass_does_it_and_leaves_the_rivals_alone(monkeypatch):
    """Through the real second pass: the company's own key metrics are read there."""
    from test_report_collector_data_2026_12_20 import _Fmp, _pass_two

    install(monkeypatch, _page("SNDK"))                     # the harness's own ticker
    out = _pass_two(monkeypatch, _Fmp(), income_q=statement(851e6),
                    profile=_profile(sector=None, industry=None),
                    ratios_ttm=[dict(_RATIOS)])
    assert out.profile["mktCap"] == pytest.approx(_WHOLE)
    assert out.ratios_ttm[0]["priceToSalesRatioTTM"] == pytest.approx(_UP)
    assert out.focal_km_ttm["returnOnInvestedCapitalTTM"] == 0.15
    assert out.peer_profiles and all(p["mktCap"] == 1e11 for p in out.peer_profiles)
    assert "share_count:transient" not in out.degraded_sections


# ── start-up ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_stored_answers_are_read_before_homes_first_warm(monkeypatch):
    """Home's lists look in memory only, so a restart must not lose what is known."""
    from app import main
    from app.services import home_dashboard_service as hds

    order = []

    class _Shares:
        async def load(self):
            order.append("shares")

    class _Movers:
        async def refresh_closes(self):
            order.append("closes")
            return True

    class _Home:
        async def warm_all(self):
            order.append("home")
            return {}

    monkeypatch.setattr(css, "get_company_shares_service", lambda: _Shares())
    monkeypatch.setattr(mm, "get_market_movers_service", lambda: _Movers())
    monkeypatch.setattr(hds, "get_home_dashboard_service", lambda: _Home())
    await main._home_boot_warm_work()
    assert order[0] == "shares" and sorted(order[1:]) == ["closes", "home"]


# ── what must stay on the reported count ────────────────────────────────────


@pytest.mark.asyncio
async def test_ownership_percentages_keep_the_count_their_rows_are_a_share_of(monkeypatch):
    """A holder's shares, and the count they are divided by, come from one FMP answer: a holder of
    75M of the 752M listed shares has 10%, however many shares the other class has. Not so at a
    foreign company, where FMP's count can be one of other shares than the holder's (2027-01-01:
    test_us_shares_of_foreign_companies_2027_01_01)."""
    from app.services import chat_ownership_tool, holders_service

    install(monkeypatch, _page())
    float_row = {"outstandingShares": 752e6, "floatShares": 740e6}
    out = _collected(shares_float=float_row)
    await col._count_every_share_class(out)
    assert out.profile["mktCap"] == pytest.approx(_WHOLE)
    assert out.shares_float is float_row and float_row["outstandingShares"] == 752e6
    for module in (holders_service, chat_ownership_tool):
        assert "shares_beside_cap" not in vars(module)
    assert "get_company_shares_service" not in vars(chat_ownership_tool)
    # The Holders build asks it which classes there are, before it adds up what one person holds of
    # two (2027-01-01), and takes no count and no cap from it. A count it takes for a foreign company
    # only.
    asked = re.findall(r"get_company_shares_service\(\)\.?(\w*)", inspect.getsource(holders_service))
    assert asked == ["count_key", "company_rows", "newest_cover"]
    quote = inspect.getsource(holders_service.HoldersService._quote)
    assert quote.index("if not may_be_ads(quote):\n            return quote, True") < quote.index("company_rows(")


@pytest.mark.asyncio
async def test_a_list_never_waits_for_a_filing(monkeypatch):
    """`quote_row` is what every list calls: it only looks in memory."""
    service = install(monkeypatch, sec=FakeSec(_page(), gate=asyncio.Event()))
    assert not inspect.iscoroutinefunction(service.quote_row)
    assert service.quote_row(_profile())["mktCap"] == _SHORT and service._client.calls == []
