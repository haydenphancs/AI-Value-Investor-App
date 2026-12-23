"""What Cay AI is told about the screen it was opened from (deep check, 2026-12-20).

F1  ETF / CRYPTO / INDEX: the statistics spent the whole block, so the P/E, sectors, macro card,
    holdings, yields, returns and the "Risks" snapshot never reached the model.
F2  An unknown day change was told as "+0.00%" (F5: the same on the commodity screen, in Swift).
F3  The News headlines / the technical signal on those screens were dropped, and the crypto
    screen never sent its signal.
F4  "vs S&P 500: 0.0%" when the benchmark could not be measured (Swift).
F6  A closed market's price was stamped with the current clock time (pre-market and after-hours
    too: these screens show the regular-session price in every phase).
L1  The S&P 500 screen shows a FUND's share price; it was grounded as the index's level.
L2  A commodity chat with no figures invited an invented trend.
L4  Growth lines with no period (Swift).
N4  A news page scrolled to during a running AI batch never got its summaries (Swift, 5 screens).

The payloads are real response models with the services' own `_build_key_statistics`: small fakes
are what let F1 through. No network: every service is stubbed at the getter the resolver imports.
"""
import asyncio
import re
from datetime import datetime
from pathlib import Path

import pytest

from app.schemas import crypto as cx
from app.schemas import etf as ex
from app.schemas import index as ix
from app.services import chat_context_resolver as ccr
from app.services import commodity_service as cms
from app.services import crypto_service as crs
from app.services import etf_service as ets
from app.services import index_service as ixs

_SECTORS = ["Technology", "Financial Services", "Healthcare", "Consumer Cyclical", "Industrials",
            "Communication Services", "Consumer Defensive", "Energy", "Real Estate",
            "Basic Materials", "Utilities"]
_CLOSED = dict(status="closed", date="2026-12-18T16:00:00-05:00", time="4:00 PM", timezone="EST")
_MACRO = [("GDP Growth", "positive"), ("Inflation & Fed Policy", "neutral"),
          ("Labor Market", "positive"), ("Trade & Geopolitics", "cautious")]


def _periods(cls, *, bench=None, **kw):
    return [cls(label=l, change_percent=c, sp_return_percent=bench, **kw) for l, c in [
        ("1 Month", 1.25), ("YTD", 14.31), ("1 Year", 17.02), ("3 Years", 61.4),
        ("5 Years", 90.2), ("10 Years", 240.55)]]


def _index(symbol="^GSPC", **over):
    meta = ixs._INDEX_PROFILES[symbol]
    stats = ixs.IndexService.__new__(ixs.IndexService)._build_key_statistics(
        open_price=None, prev_close=724.13, day_high=None, day_low=None, year_high=735.2,
        year_low=561.08, avg_50=711.0, avg_200=668.4, volume=71_234_567, avg_volume=80_111_222,
        constituents=503)
    kw = dict(
        symbol=symbol, index_name=meta["name"], current_price=727.39, price_change=3.26,
        price_change_percent=0.45, market_status=ix.MarketStatusResponse(**_CLOSED),
        chart_data=[], key_statistics_groups=stats,
        performance_periods=_periods(ix.PerformancePeriodResponse),
        snapshots_data=ix.IndexSnapshotsDataResponse(
            valuation=ix.ValuationSnapshotResponse(
                pe_ratio=24.3, forward_pe=0, earnings_yield=4.12, historical_avg_pe=20.1,
                historical_period="10-year", historical_avg_pe_known=True,
                story_template="trades at {PE_RATIO} earnings"),
            sector_performance=ix.SectorPerformanceSnapshotResponse(
                sectors=[ix.SectorPerformanceEntryResponse(sector=n, change_percent=1.5 - i * 0.3)
                         for i, n in enumerate(_SECTORS)],
                story_template="{TOP_SECTOR} led"),
            macro_forecast=ix.MacroForecastSnapshotResponse(
                indicators=[ix.MacroForecastItemResponse(
                    title=t, description=f"{t} is holding up while officials watch the data. " * 3,
                    signal=sig) for t, sig in _MACRO],
                story_template="{TOP_INDICATOR}"),
            generated_date="2026-12-18", generated_by="Cay AI"),
        index_profile=ix.IndexProfileResponse(**{k: meta[k] for k in (
            "description", "exchange", "weighting_methodology", "inception_date",
            "index_provider", "website")}, number_of_constituents=503))
    return ix.IndexDetailResponse(**{**kw, **over})


def _etf(**over):
    flat, groups = ets.ETFService.__new__(ets.ETFService)._build_key_statistics(
        nav=727.1, total_assets=6.9e11, expense_ratio=0.0945, avg_volume=80_111_222,
        dividend_yield=1.22, year_high=735.2, year_low=561.08, beta=1.0, price_avg_50=711.0,
        holdings_count=503, turnover=2.0, inception_date="1993-01-22",
        asset_class="Equity", domicile="US", index_tracked="S&P 500 Index")
    names = ["NVIDIA Corp", "Apple Inc", "Microsoft Corp", "Amazon.com Inc", "Meta Platforms Inc",
             "Broadcom Inc", "Alphabet Inc Class A", "Tesla Inc", "Berkshire Hathaway Inc",
             "Alphabet Inc Class C"]
    syms = ["NVDA", "AAPL", "MSFT", "AMZN", "META", "AVGO", "GOOGL", "TSLA", "BRK-B", "GOOG"]
    pay = ex.ETFDividendPaymentResponse(
        dividend_per_share="≈ $1.7742", ex_dividend_date="Sep 18, 2026", pay_date="—")
    kw = dict(
        symbol="SPY", name="SPDR S&P 500 ETF Trust", current_price=727.39, price_change=3.26,
        price_change_percent=0.45, market_status=ex.MarketStatusResponse(**_CLOSED),
        chart_data=[], key_statistics=flat, key_statistics_groups=groups,
        performance_periods=_periods(ex.PerformancePeriodResponse, bench=14.0),
        identity_rating=ex.ETFIdentityRatingResponse(
            score=5, max_score=5, volatility_label="Moderate Volatility"),
        strategy=ex.ETFStrategyResponse(hook="Owns the 500 largest US companies in one fund.",
                                        tags=["Passive", "Large Cap Blend", "Index"]),
        net_yield=ex.ETFNetYieldResponse(
            expense_ratio=0.0945, fee_context="You pay $9 per year on a $10,000 investment.",
            dividend_yield=1.22, pay_frequency="Quarterly",
            yield_context="You earn ~$122 per year on a $10,000 investment.",
            verdict="This fund pays you 13x more in dividends than it charges in fees.",
            last_dividend_payment=pay, dividend_history=[pay]),
        holdings_risk=ex.ETFHoldingsRiskResponse(
            asset_allocation=ex.ETFAssetAllocationResponse(
                equities=99.5, bonds=0, crypto=0, cash=0.5, total_assets="$690B"),
            top_sectors=[ex.ETFSectorWeightResponse(name=n, weight=30.0 / (i + 1))
                         for i, n in enumerate(_SECTORS)],
            top_holdings=[ex.ETFTopHoldingResponse(symbol=s, name=n, weight=7.9 - i * 0.6)
                          for i, (s, n) in enumerate(zip(syms, names))],
            concentration=ex.ETFConcentrationResponse(
                top_n=10, weight=38.4, insight="Over a third of the fund rides on ten companies.")),
        etf_profile=ex.ETFProfileResponse(
            description="The trust seeks to track the S&P 500 Index before expenses. " * 8,
            symbol="SPY", etf_company="State Street", asset_class="Equity",
            inception_date="1993-01-22", domicile="US", index_tracked="S&P 500 Index",
            website="http://spy.example"),
        related_etfs=[ex.RelatedTickerResponse(symbol="VOO", name="Vanguard", price=0, change_percent=0)],
        benchmark_summary=ex.BenchmarkSummaryResponse(
            avg_annual_return=9.1, sp_benchmark=9.4, benchmark_name="S&P 500",
            since_date="Oct 5, 2006", window_label="All-time"))
    return ex.ETFDetailResponse(**{**kw, **over})


def _crypto(**over):
    stats = crs.CryptoService.__new__(crs.CryptoService)._build_key_statistics(
        price=97_000.0, market_cap=1.9e12, volume=4.1e10, avg_volume=3.8e10, day_high=98_000.0,
        day_low=95_500.0, year_high=126_000.0, year_low=74_000.0, circulating_supply=1.99e7,
        total_supply=2.1e7, max_supply=2.1e7, fdv=2.0e12, symbol="BTC", max_supply_known=True)
    kw = dict(
        symbol="BTC", name="Bitcoin", current_price=97_000.0, price_change=-1200.0,
        price_change_percent=-1.22, market_status="24/7 Trading", chart_data=[],
        key_statistics_groups=stats,
        performance_periods=_periods(cx.PerformancePeriodResponse, bench=14.0,
                                     benchmark_label="S&P 500"),
        snapshots=[cx.CryptoSnapshotResponse(
            category=c, paragraphs=[f"{c} paragraph with a long explanation of the matter. " * 5] * 3)
            for c in ("Origin and Technology", "Tokenomics", "Next Big Moves", "Risks")],
        crypto_profile=cx.CryptoProfileResponse(
            description="Bitcoin is a decentralized digital currency. " * 12, symbol="BTC",
            launch_date="2009-01-03", consensus_mechanism="Proof of Work", blockchain="Bitcoin",
            website="http://btc.example"),
        related_cryptos=[])
    return cx.CryptoDetailResponse(**{**kw, **over})


_SCREENS = {
    "INDEX": (ixs, "get_index_service", "get_index_detail", "^GSPC", _index),
    "ETF": (ets, "get_etf_service", "get_etf_detail", "SPY", _etf),
    "CRYPTO": (crs, "get_crypto_service", "get_crypto_detail", "BTC", _crypto),
}


async def _ground(monkeypatch, screen, detail, client=None, meta=None, ref=None):
    module, getter, method, default_ref, _ = _SCREENS[screen]

    async def _get(self, symbol):
        return detail
    monkeypatch.setattr(module, getter, lambda: type("S", (), {method: _get})())
    return await ccr.ChatContextResolver().resolve(screen, ref or default_ref, client, meta=meta)


# ── F1: a healthy, full payload grounds every card ───────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("screen, needles", [
    ("INDEX", ["24.3x", "10-year average 20.1x", "4.12%", "Technology +1.50%", "Utilities -1.50%",
               "Trade & Geopolitics [cautious]", "10 Years +240.55%", "52-Week High: 735.20",
               "Market-Cap Weighted"]),
    ("ETF", ["NVIDIA Corp (NVDA) 7.9%", "Alphabet Inc Class C (GOOG) 2.5%",
             "top 10 holdings are 38.4%", "Expense ratio 0.0945%", "dividend yield 1.22%",
             "≈ $1.7742", "Technology 30%", "10 Years +240.55% (S&P 500 +14.00%)",
             "over the same window +9.40%", "Beta: 1.00", "Turnover: 2", "5/5",
             "Owns the 500 largest"]),
    ("CRYPTO", ["10 Years +240.55% (S&P 500 +14.00%)", "Risks: Risks paragraph",
                "Next Big Moves: Next Big Moves paragraph", "Market Cap: $1.90T",
                "From 52W High: ", "Proof of Work"]),
])
async def test_every_card_of_a_full_screen_reaches_the_model(monkeypatch, screen, needles):
    block = await _ground(monkeypatch, screen, _SCREENS[screen][4]())
    for needle in needles:
        assert needle in block, f"{needle!r} missing from:\n{block}"
    dump = block.split("Screen data the user can see:\n", 1)[1]
    assert len(dump) <= ccr._DUMP_CAP
    for noise in ("is_highlighted", "color_state", "story_template", "{PE_RATIO}", "Open: —",
                  "forward P/E", "http://", "None", " nan"):
        assert noise not in block, noise


@pytest.mark.asyncio
async def test_index_valuation_says_whose_pe_it_is_and_never_prints_a_zero(monkeypatch):
    block = await _ground(monkeypatch, "INDEX", _index())
    assert "not this index's or this fund's own P/E" in block
    detail = _index()
    detail.snapshots_data.valuation = ix.ValuationSnapshotResponse(
        pe_ratio=0, forward_pe=0, earnings_yield=0, historical_avg_pe=0, historical_period="10-year",
        story_template="x", pe_known=False)
    block = await _ground(monkeypatch, "INDEX", detail)
    assert "is not available right now" in block and "0x" not in block
    # The average alone unknown: no comparison, the P/E stays.
    detail.snapshots_data.valuation = ix.ValuationSnapshotResponse(
        pe_ratio=24.3, forward_pe=0, earnings_yield=4.1, historical_avg_pe=0,
        historical_period="10-year", story_template="x")
    block = await _ground(monkeypatch, "INDEX", detail)
    assert "24.3x" in block and "average 0" not in block and "its own" not in block


@pytest.mark.asyncio
async def test_unknown_fund_figures_are_said_not_printed_as_zero(monkeypatch):
    detail = _etf()
    detail.net_yield.expense_ratio, detail.net_yield.expense_ratio_known = 0.0, False
    detail.net_yield.dividend_yield, detail.net_yield.dividend_yield_known = 0.0, False
    detail.benchmark_summary.sp_benchmark = 0.0
    detail.benchmark_summary.benchmark_available = False
    block = await _ground(monkeypatch, "ETF", detail)
    assert "Expense ratio not available; dividend yield not available" in block
    assert "All-time, since Oct 5, 2006): +9.10%; the S&P 500 comparison is not available" in block
    assert "dividend yield 0%" not in block and "+0.00%" not in block
    # A genuine non-payer keeps its measured zero.
    detail.net_yield.dividend_yield_known = True
    assert "dividend yield 0%" in await _ground(monkeypatch, "ETF", detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("screen", list(_SCREENS))
async def test_malformed_sections_cost_their_own_line_only(monkeypatch, screen):
    """A service object with wrong-typed sections still grounds the price and never raises."""
    class _Bad:
        def __init__(self, good):
            self.__dict__.update({k: getattr(good, k) for k in type(good).model_fields})

        def model_dump(self):
            return {"key_statistics_groups": [None, {"statistics": "x"}, {"statistics": [
                        {"label": "Beta", "value": "—"}, {"label": 3, "value": 4}, None]}],
                    "performance_periods": [{"label": "1 Year", "change_percent": float("nan")},
                                            {"label": None, "change_percent": 4}, "x"],
                    "snapshots": [{"category": "Risks", "paragraphs": None}, 5],
                    "snapshots_data": {"valuation": [], "sector_performance": {"sectors": "x"},
                                       "macro_forecast": {"indicators": [{"title": None}]}},
                    "net_yield": "x", "holdings_risk": {"top_holdings": [{"weight": "9"}],
                                                        "concentration": None},
                    "benchmark_summary": {"avg_annual_return": None}, "market_status": 7}
    block = await _ground(monkeypatch, screen, _Bad(_SCREENS[screen][4]()))
    assert "$727.39" in block or "$97,000.00" in block
    assert not re.search(r"\bnan\b", block.lower()) and "None" not in block and "Beta" not in block


# ── F2: an unknown day change ────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("screen", list(_SCREENS))
async def test_an_unknown_day_change_is_not_a_flat_day(monkeypatch, screen):
    unknown = _SCREENS[screen][4](price_change=0.0, price_change_percent=0.0, change_known=False)
    block = await _ground(monkeypatch, screen, unknown)
    assert "(day change unknown)" in block
    lead = block.split("\nScreen data", 1)[0]
    assert "+0.00%" not in lead and "price_change" not in block and "change_known" not in block
    flat = _SCREENS[screen][4](price_change=0.0, price_change_percent=0.0)
    block = await _ground(monkeypatch, screen, flat)
    assert "(+0.00%" in block and "unknown" not in block.split("\nScreen data", 1)[0]   # a measured flat day stays one


# ── F6: a closed market's price carries its close ────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("screen", ["INDEX", "ETF"])
async def test_a_closed_market_price_is_stamped_with_its_close(monkeypatch, screen):
    monkeypatch.setattr(ccr, "_as_of_et", lambda: "as of NOW")
    build, status = _SCREENS[screen][4], type(_SCREENS[screen][4]().market_status)
    block = await _ground(monkeypatch, screen, build())
    assert "$727.39 (+0.45%) at the last close, 4:00 PM ET, Fri Dec 18." in block
    assert "as of NOW" not in block
    half_day = status(status="closed", date="2026-11-27T13:00:00-05:00")
    assert "1:00 PM ET, Fri Nov 27" in await _ground(monkeypatch, screen, build(market_status=half_day))
    for other in (status(status="open"), status(status="closed"), status(status="closed", date="junk"),
                  status(status="closed", date="2026-12-18")):
        assert "as of NOW." in await _ground(monkeypatch, screen, build(market_status=other))


def _clock(monkeypatch, *when):
    """The market clock at an ET wall time (the stamp reads it, never the payload)."""
    from app.utils import market_hours as mh
    now, real = datetime(*when, tzinfo=mh.ET), mh.last_completed_close
    monkeypatch.setattr(mh, "last_completed_close", lambda at=None: real(at or now))
    fields = mh.market_status_fields
    monkeypatch.setattr(mh, "market_status_fields", lambda at=None: fields(at or now))
    return mh.market_status_fields()


_PHASES = [
    # Monday before the bell: Friday's move, not Monday morning's.
    ((2026, 12, 21, 8, 0), "pre_market", "4:00 PM ET, Fri Dec 18 (it is pre-market now)"),
    ((2026, 12, 21, 18, 0), "after_hours", "4:00 PM ET, Mon Dec 21 (it is after-hours now)"),
    # The session before was a half day, then a holiday and a weekend.
    ((2026, 12, 28, 4, 0), "pre_market", "1:00 PM ET, Thu Dec 24 (it is pre-market now)"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("when, status, stamp", _PHASES)
@pytest.mark.parametrize("screen", ["INDEX", "ETF"])
async def test_outside_the_session_the_price_is_dated_to_the_regular_close(
        monkeypatch, screen, when, status, stamp):
    monkeypatch.setattr(ccr, "_as_of_et", lambda: "as of NOW")
    fields = _clock(monkeypatch, *when)
    assert fields["status"] == status and fields["date"] is None
    build = _SCREENS[screen][4]
    live = type(build().market_status)(**fields)
    block = await _ground(monkeypatch, screen, build(market_status=live))
    assert f"$727.39 (+0.45%) at the last regular close, {stamp}." in block
    assert "as of NOW" not in block


@pytest.mark.asyncio
@pytest.mark.parametrize("when, status, stamp", _PHASES)
async def test_outside_the_session_a_fund_backed_commodity_is_dated_to_its_close(
        monkeypatch, when, status, stamp):
    monkeypatch.setattr(ccr, "_as_of_et", lambda: "as of NOW")
    _clock(monkeypatch, *when)
    _stub_commodity(monkeypatch, _commodity())
    block = await ccr.ChatContextResolver().resolve("COMMODITY", "GCUSD", None)
    assert f"$402.15 (-0.52%) at the last regular close, {stamp}." in block
    assert "as of NOW" not in block


@pytest.mark.asyncio
async def test_a_coin_never_closes(monkeypatch):
    monkeypatch.setattr(ccr, "_as_of_et", lambda: "as of NOW")
    assert "Price $97,000.00 (-1.22% in 24 h) as of NOW." in await _ground(
        monkeypatch, "CRYPTO", _crypto())


# ── L1: the index screen is a fund's ─────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("symbol, tracked, fund", [
    ("^GSPC", "S&P 500", "SPY"), ("^IXIC", "Nasdaq Composite", "ONEQ"),
    ("^DJI", "Dow Jones Industrial Average", "DIA"),
])
async def test_the_index_block_names_the_fund_and_the_index(monkeypatch, symbol, tracked, fund):
    block = await _ground(monkeypatch, "INDEX", _index(symbol), ref=symbol)
    lead = block.split("\nScreen data", 1)[0]
    assert f"viewing the {tracked} screen" in lead and f"(ticker {fund})" in lead
    assert "Fund share price $727.39" in lead and "Level 727.39" not in block
    assert f"The {tracked}'s own level in points is not shown" in lead
    assert f"Returns of the fund ({fund}):" in block
    assert "index_provider" not in block and "index_profile.fund_sponsor" in block


# ── F3: the open tab's text ──────────────────────────────────────────────────────────

_NEWS = ("INDEX CONTEXT:\nCurrent Price: $1.00\n\nRECENT NEWS:\n- Fed holds rates [Neutral]\n"
         "- Chipmakers rally\n\nUser is viewing the News tab of the index detail screen.")
_TECH = ("INDEX CONTEXT:\nCurrent Price: $1.00\n\nTECHNICAL: Signal=Buy, Gauge=0.7\n\n"
         "User is viewing the Analysis tab of the index detail screen.")


@pytest.mark.asyncio
@pytest.mark.parametrize("screen", list(_SCREENS))
async def test_the_open_tabs_text_ends_the_block_and_is_reported(monkeypatch, screen):
    for client, wanted in ((_NEWS, ["- Fed holds rates [Neutral]", "- Chipmakers rally"]),
                           (_TECH, ["TECHNICAL: Signal=Buy, Gauge=0.7"])):
        meta = {"client_text_appended": False}
        block = await _ground(monkeypatch, screen, _SCREENS[screen][4](), client, meta)
        for text in wanted:
            assert block.index(text) > block.index("Key statistics:")
        assert "take precedence" in block and "$1.00\n" not in block
        assert meta["client_text_appended"] is True
        dump = block.split("Screen data the user can see:\n", 1)[1]
        assert len(dump) <= ccr._DUMP_CAP + 2   # the excerpt is inside the cap, not on top


@pytest.mark.asyncio
async def test_nothing_is_appended_for_a_caller_that_cannot_keep_it_out_of_the_shared_cache(monkeypatch):
    """`chat_service` tells a replaced client string by a whole-substring test, so an excerpt
    would read as server text and enter the 24 h deep-dive cache served to every user."""
    for meta in (None, {}):
        block = await _ground(monkeypatch, "INDEX", _index(), _NEWS, meta)
        assert "Fed holds rates" not in block and not meta
    meta = {"client_text_appended": False}
    for client in (_NEWS.replace("News tab", "Overview tab"), _NEWS.split("\n\nUser")[0], None,
                   "User is viewing the News tab.", "RECENT NEWS:\nnot a headline\nUser is viewing the News tab"):
        block = await _ground(monkeypatch, "INDEX", _index(), client, meta)
        assert "On the user's" not in block and meta == {"client_text_appended": False}


@pytest.mark.asyncio
async def test_a_failed_build_passes_the_app_text_through_and_reports_nothing(monkeypatch):
    meta = {"client_text_appended": False}
    assert await _ground(monkeypatch, "INDEX", None, _NEWS, meta) == _NEWS
    assert meta == {"client_text_appended": False}


@pytest.mark.asyncio
async def test_a_turn_that_carries_tab_text_is_never_shared(monkeypatch):
    """Through the one production caller: seeding the key without its cache bar would write one
    reader's app text into the 24 h deep-dive row everyone is served."""
    from app.services.chat_service import ChatService
    detail = _index()
    monkeypatch.setattr(ixs, "get_index_service", lambda: type(
        "S", (), {"get_index_detail": lambda self, symbol: asyncio.sleep(0, detail)})())
    block, grounded, _, cache_safe, _ = await ChatService.__new__(ChatService)._resolve_grounding(
        "INDEX", "^GSPC", "TECHNICAL: Signal=Buy, Gauge=0.7\nUser is viewing the Analysis tab",
        "u1", False)
    assert grounded and "$727.39" in block
    assert not ("Signal=Buy" in block and cache_safe)


def test_the_excerpt_is_bounded():
    flood = "Recent News:\n" + "\n".join("- " + "word " * 400 for _ in range(50))
    out = ccr._client_tab_excerpt(flood + "\nUser is viewing the News tab of ETF SPY.")
    assert 0 < len(out) <= ccr._TAB_EXCERPT_CAP and out.count("\n- ") <= ccr._TAB_HEADLINES_MAX


# ── L2: a commodity chat with no figures ─────────────────────────────────────────────


def _commodity(**over):
    from app.schemas import commodity as co
    kw = dict(symbol="GCUSD", name="SPDR Gold Shares", current_price=402.15, price_change=-2.1,
              price_change_percent=-0.52, market_status="Market Closed", chart_data=[],
              key_statistics_groups=[co.KeyStatisticsGroupResponse(statistics=[
                  co.KeyStatisticItem(label="52-Week High", value="$430.00"),
                  co.KeyStatisticItem(label="Open", value="—")])],
              performance_periods=[co.PerformancePeriodResponse(label="1M", change_percent=-4.2),
                                   co.PerformancePeriodResponse(label="1Y", change_percent=33.1)])
    return co.CommodityDetailResponse(**{**kw, **over})


def _stub_commodity(monkeypatch, result, calls=None):
    class _Svc:
        async def get_commodity_detail(self, symbol):
            if calls is not None:
                calls.append(symbol)
            if isinstance(result, Exception):
                raise result
            if result == "slow":
                await asyncio.sleep(0.3)
            return result
    monkeypatch.setattr(cms, "get_commodity_service", lambda: _Svc())


@pytest.mark.asyncio
async def test_a_commodity_chat_without_figures_loads_the_screens(monkeypatch):
    _stub_commodity(monkeypatch, _commodity())
    meta = {}
    block = await ccr.ChatContextResolver().resolve("COMMODITY", "GCUSD", None, meta=meta)
    assert "SPDR Gold Shares: fund share price (ticker GLD) $402.15 (-0.52%)" in block
    assert "1M -4.20%; 1Y +33.10%" in block and "52-Week High: $430.00" in block
    assert "Open" not in block.split("Commodity profile")[0] and "NOT LOADED" not in block
    assert "Commodity profile" in block and meta == {}


@pytest.mark.asyncio
async def test_a_daily_spot_series_is_not_called_a_live_quote(monkeypatch):
    _stub_commodity(monkeypatch, _commodity(
        symbol="CLUSD", name="Crude Oil WTI", current_price=58.1, price_change_percent=0.0,
        change_known=False, performance_periods=[]))
    block = await ccr.ChatContextResolver().resolve("COMMODITY", "CLUSD", None)
    assert "latest published daily spot price $58.10 (day change unknown), not a live quote" in block
    assert "Performance: not available" in block and "+0.00%" not in block and "share price (" not in block


@pytest.mark.asyncio
async def test_the_apps_own_commodity_figures_are_kept_and_not_refetched(monkeypatch):
    calls = []
    _stub_commodity(monkeypatch, _commodity(), calls)
    client = "COMMODITY CONTEXT:\nPrice: $402.15\nPERFORMANCE: 1M: -4.20%\nUser is viewing the Overview tab."
    block = await ccr.ChatContextResolver().resolve("COMMODITY", "GCUSD", client)
    assert block.startswith(client + "\n\nAbout the price and change above: they are the share price of the fund GLD")
    assert "Commodity profile" in block and calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [RuntimeError("down"), "slow", None, "priceless"])
async def test_commodity_figures_that_do_not_load_are_said(monkeypatch, result):
    monkeypatch.setattr(ccr, "_COMMODITY_DETAIL_TIMEOUT_SECONDS", 0.02)
    _stub_commodity(monkeypatch, _commodity(current_price=0.0) if result == "priceless" else result)
    meta = {}
    block = await ccr.ChatContextResolver().resolve("COMMODITY", "GCUSD", None, meta=meta)
    assert "NOT LOADED: the price, day change and performance of SPDR Gold Shares" in block
    assert "Commodity profile" in block and "$0" not in block
    assert meta == {"grounding_incomplete": True}
    # The app sent a price but no returns: only the returns are missing.
    block = await ccr.ChatContextResolver().resolve("COMMODITY", "GCUSD", "Price: $402.15")
    assert block.startswith("Price: $402.15\n\nNOT LOADED: the recent performance of")


# ── The iOS half: source scans ───────────────────────────────────────────────────────

_VMS = Path(__file__).resolve().parents[2] / "frontend/ios/ios/ViewModels"


def _decl(name: str, head: str) -> str:
    """One declaration's body: comments stripped, then bounded by its own braces."""
    src = re.sub(r"/\*.*?\*/", "", (_VMS / f"{name}DetailViewModel.swift").read_text(), flags=re.S)
    src = re.sub(r"(?m)(^|\s)//.*$", r"\1", src)
    at = src.index(head)
    i = src.index("{", at + len(head) - 1 if head.endswith("{") else at)
    depth = 0
    for j in range(i, len(src)):
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        if depth == 0:
            return src[i:j + 1]
    raise AssertionError(f"unbalanced braces after {head!r}")


@pytest.mark.parametrize("name", ["Ticker", "ETF"])
def test_ios_the_benchmark_placeholder_is_never_grounded(name):
    body = _decl(name, "private var overviewContext: String?")
    assert body.count("bench.spBenchmark") == 1
    guard = re.search(r"if bench\.benchmarkAvailable \{(.*?)\} else \{(.*?)\}", body, re.S)
    assert guard and "bench.spBenchmark" in guard.group(1)
    assert "not available" in guard.group(2)


def test_ios_the_commodity_day_change_reads_its_flag():
    body = _decl("Commodity", "var contextForCurrentTab: String?")
    assert re.search(r"data\.changeKnown\s*\?\s*String\(format: \"%\+\.2f%%\", data\.priceChangePercent\)"
                     r"\s*:\s*\"not available\"", body)
    assert body.count("data.priceChangePercent") == 1
    line = next(l for l in body.splitlines() if '"Change: ' in l)
    assert not line.rstrip().endswith('%")'), "the format already prints the percent sign"


def test_ios_the_crypto_analysis_tab_sends_its_signal():
    body = _decl("Crypto", "var contextForCurrentTab: String?")
    arm = body.split("case .analysis:", 1)[1]
    assert "analysisContext" in arm.split("sections.append(\"User is viewing", 1)[0]
    tech = _decl("Crypto", "private var analysisContext: String?")
    assert "guard let tech = technicalAnalysisData" in tech and '"TECHNICAL: Signal=' in tech


def test_the_swift_tab_text_is_what_the_resolver_reads():
    """The excerpt is parsed from these literals: a reworded header would silently drop it."""
    for name, news in (("Index", '"RECENT NEWS:'), ("ETF", '"Recent News:'), ("Crypto", '"Recent Headlines:')):
        assert news in _decl(name, "private var newsContext: String?"), name
        head = news.strip('"')
        assert ccr._TAB_NEWS_HEAD.match(head)
        assert "User is viewing the \\(selectedTab.rawValue) tab" in _decl(
            name, "var contextForCurrentTab: String?")


def test_ios_the_index_context_says_it_is_a_fund():
    body = _decl("Index", "private var baseIndexContext: String?")
    assert "Current Price:" not in body and "share price" in body.lower()
    assert "trackedIndexName" in body and "not shown" in body


def test_ios_growth_lines_name_their_period():
    body = _decl("Ticker", "private var financialsContext: String?")
    for name in ("Revenue", "EPS", "FCF"):
        assert f'"{name} Growth (YoY): ' not in body
    for series in ("revenueAnnual", "revenueQuarterly", "epsAnnual", "epsQuarterly",
                   "freeCashFlowAnnual", "freeCashFlowQuarterly"):
        assert f"gd.{series}" in body, series
    line = _decl("Ticker", "private static func growthContextLine(")
    assert "fiscalPeriodLabel(point.period)" in line and "isFinite" in line


@pytest.mark.parametrize("name", ["Ticker", "ETF", "Index", "Crypto", "Commodity"])
def test_ios_a_news_page_added_during_a_running_batch_is_enriched_next(name):
    run = _decl(name, "private func enrichVisibleArticles() async")
    loop = run[run.index("while !Task.isCancelled"):]
    # Each pass re-reads the visible rows and skips what this run already asked for (a row the
    # model cannot enrich must not loop on paid calls). Since 2026-12-21 through the pager's
    # capped batch rule (`NewsFeedPager.nextEnrichBatch`: the routes refuse more than 50 ids;
    # pinned in test_ios_detail_news_paging_guards.py §3b), which keeps the visible-rows read
    # and the `attempted` skip.
    assert "newsPager.nextEnrichBatch(excluding: attempted)" in loop
    assert loop.index("attempted.formUnion(batch)") < loop.index("await attemptEnrichment(")
    assert "guard !batch.isEmpty else { break }" in loop
    # The re-entrancy guard still returns, but records the trigger first (review #7): a failed
    # batch then goes on to the rows that trigger revealed (pinned in
    # test_ios_detail_news_paging_guards.py).
    assert re.search(r"guard !isEnrichingNews else \{\s*enrichAskedDuringRun = true\s*return\s*\}", run)
    attempt = _decl(name, "private func attemptEnrichment(")
    count = attempt[attempt.index("let enrichedCount"):attempt.index("if enrichedCount > 0")]
    # Only the rows sent, counted from THIS answer (review 2026-12-21, round 3: rows a first-page
    # merge marked in between hid a batch that returned nothing). The helper's own filter on
    # `sent` is pinned in test_ios_detail_news_paging_guards.py §3b.
    assert "NewsFeedPager.summarisedIds(in: enrichResponse.articles, sent: sent)" in count
    assert "newsDisplayCount" not in count
    assert "let sent = Set(articleIds)" in attempt


@pytest.mark.parametrize("name", ["Ticker", "ETF", "Index", "Crypto", "Commodity"])
def test_ios_the_next_news_page_does_not_wait_for_the_ai_batch(name):
    more = _decl(name, "func loadMoreNews()")
    tasks = re.findall(r"Task \{(.*?)\}", more, re.S)
    release = [t for t in tasks if "isLoadingMoreNews = false" in t]
    # Nothing re-fires a refused load: held for the batch, the list looked finished. Released
    # with no wait, the sentinel reveals every page in one tick.
    assert len(release) == 1 and "enrichVisibleArticles" not in release[0]
    assert release[0].index("await Task.sleep(nanoseconds: 300_000_000)") < release[0].index(
        "isLoadingMoreNews = false")
    assert more.count("isLoadingMoreNews = false") == 1
    assert any("await enrichVisibleArticles()" in t for t in tasks)
    assert "isLoadingMoreNews" not in _decl(name, "private func enrichVisibleArticles() async")
