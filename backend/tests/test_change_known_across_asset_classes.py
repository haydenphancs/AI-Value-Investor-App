"""`change_known` on the crypto, commodity and ETF headers — the index pattern, everywhere.

Only the index core received the three-state flag in the FMP rebuild. The other three
classes still did `change = ... or 0`, so a CoinGecko `price_change_24h: null` (a coin with
<24 h of history, a data gap), a FRED series with one observation, or an ETF profile row
without a change rendered as a green "+$0.00 (+0.00%)" with the dashed baseline drawn on
the live price. The flag is `is not None`, never truthiness: a genuine 0.0 move stays known.
"""
import inspect
import re
from pathlib import Path

import pytest

from app.schemas.commodity import (
    CommodityCoreResponse, CommodityDetailResponse, CommodityQuoteResponse,
)
from app.schemas.crypto import CryptoCoreResponse, CryptoDetailResponse
from app.schemas.etf import ETFCoreResponse, ETFDetailResponse, ETFQuoteResponse
from app.schemas.stock_overview import StockOverviewCoreResponse, StockOverviewResponse
from app.services import commodity_service as cms
from app.services import crypto_service as crs
from app.services import etf_service as ets


@pytest.mark.parametrize("model", [
    CryptoCoreResponse, CryptoDetailResponse, CommodityCoreResponse, CommodityDetailResponse,
    CommodityQuoteResponse, ETFCoreResponse, ETFDetailResponse, ETFQuoteResponse,
    # The equity screen was the FIFTH asset class and the last without the flag (F19-6):
    # a halted/OTC profile row with `change: null` rendered "▲ +0.00 (+0.00%)" in green.
    StockOverviewCoreResponse, StockOverviewResponse,
])
def test_change_known_defaults_true_for_shipped_builds(model):
    assert model.model_fields["change_known"].default is True


# ── crypto core: runtime ────────────────────────────────────────────────────────────


def _crypto_svc(market_data):
    svc = crs.CryptoService.__new__(crs.CryptoService)

    async def _fund(symbol):
        return {"name": "Testcoin", "market_data": market_data}
    svc._get_coin_fundamentals = _fund
    return svc


@pytest.mark.asyncio
@pytest.mark.parametrize("md, known", [
    ({"current_price": {"usd": 10.0}, "price_change_24h": None, "price_change_percentage_24h": None}, False),
    ({"current_price": {"usd": 10.0}}, False),
    ({"current_price": {"usd": 10.0}, "price_change_24h": float("nan"), "price_change_percentage_24h": float("inf")}, False),
    ({"current_price": {"usd": 10.0}, "price_change_24h": 0.0, "price_change_percentage_24h": 0.0}, True),
    ({"current_price": {"usd": 10.0}, "price_change_24h": -0.5, "price_change_percentage_24h": -4.76}, True),
    ({"current_price": {"usd": 10.0}, "price_change_percentage_24h": 1.5}, True),
])
async def test_crypto_core_marks_an_unknown_24h_change(md, known):
    out = await _crypto_svc(md).get_crypto_core("TSTUSD")
    assert out.change_known is known
    if not known:
        assert out.price_change == 0 and out.price_change_percent == 0
    assert out.current_price == 10.0


# ── commodity + ETF core: runtime ───────────────────────────────────────────────────


def _commodity_svc(quote):
    svc = cms.CommodityService.__new__(cms.CommodityService)

    async def _q(sym): return dict(quote)
    async def _c(*a, **k): return []
    svc._get_quote = _q
    svc._get_chart = _c
    return svc


@pytest.mark.asyncio
@pytest.mark.parametrize("quote, known", [
    ({"price": 398.77}, False),                                        # FRED single observation
    ({"price": 398.77, "change": None, "changePercentage": None}, False),
    ({"price": 398.77, "change": 0.0, "changePercentage": 0.0}, True),
    ({"price": 398.77, "change": 2.41, "changesPercentage": 0.61}, True),
    ({"price": 398.77, "changePercentage": 0.0}, True),               # explicit flat pct only
])
async def test_commodity_core_marks_an_unknown_day_change(quote, known):
    out = await _commodity_svc(quote).get_commodity_core("GCUSD")
    assert out.change_known is known
    if not known:
        assert out.price_change == 0 and out.price_change_percent == 0


def _etf_svc(quote):
    svc = ets.ETFService.__new__(ets.ETFService)

    async def _q(sym): return dict(quote)
    async def _c(*a, **k): return []
    svc._get_quote = _q
    svc._get_chart = _c
    return svc


@pytest.mark.asyncio
@pytest.mark.parametrize("quote, known", [
    ({"price": 764.29, "name": "SPY"}, False),
    ({"price": 764.29, "change": None, "changePercentage": None}, False),
    ({"price": 764.29, "change": 0.0, "changePercentage": 0.0}, True),
    ({"price": 764.29, "change": 6.46, "changesPercentage": 0.85}, True),
    ({"price": 764.29, "change": float("nan"), "changePercentage": float("nan")}, False),
])
async def test_etf_core_marks_an_unknown_day_change(quote, known):
    out = await _etf_svc(quote).get_etf_core("SPY")
    assert out.change_known is known
    if not known:
        assert out.price_change == 0 and out.price_change_percent == 0


def test_the_detail_and_quote_builders_carry_the_flag():
    """The full detail and the 30 s quote projections must not silently drop back to
    'known' — a refresh would flip an honest '—' into a green +0.00%."""
    code = inspect.getsource(crs.CryptoService.get_crypto_detail)
    assert "change_known=change_known" in code
    code = inspect.getsource(cms.CommodityService)
    assert code.count("change_known=change_known") >= 2 and "change_known=full.change_known" in code
    code = inspect.getsource(ets.ETFService)
    assert code.count("change_known=change_known") >= 2 and "change_known=full.change_known" in code


# ── iOS: DTOs decode it, models gate on it (source-scan, brace-bound, comments stripped) ──

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"


def _strip(src: str) -> str:
    out = []
    for line in src.splitlines():
        if line.strip().startswith("//"):
            continue
        out.append(re.sub(r"\s//.*$", "", line))
    return "\n".join(out)


def _block(path: Path, header: str) -> str:
    src = _strip(path.read_text())
    start = src.find(header)
    assert start != -1, f"{header!r} not found in {path.name}"
    open_brace = src.index("{", start)
    depth = 0
    for i in range(open_brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
    raise AssertionError("unbalanced braces")


@pytest.mark.parametrize("file, dto", [
    ("Models/CryptoAPIModels.swift", "struct CryptoDetailResponse: nonisolated Decodable"),
    ("Models/CryptoAPIModels.swift", "struct CryptoCoreResponseDTO: nonisolated Decodable"),
    ("Models/CommodityDetailResponseModels.swift", "struct CommodityDetailResponseDTO: nonisolated Decodable"),
    ("Models/CommodityDetailResponseModels.swift", "struct CommodityCoreResponseDTO: nonisolated Decodable"),
    ("Models/CommodityDetailResponseModels.swift", "struct CommodityQuoteResponseDTO: nonisolated Decodable"),
    ("Models/ETFDetailResponseModels.swift", "struct ETFQuoteResponseDTO: nonisolated Decodable"),
    ("Models/ETFDetailResponseModels.swift", "struct ETFCoreResponseDTO: nonisolated Decodable"),
])
def test_ios_dtos_decode_change_known_as_optional(file, dto):
    block = _block(_IOS / file, dto)
    assert "let changeKnown: Bool?" in block, dto
    assert 'case changeKnown = "change_known"' in block, dto


@pytest.mark.parametrize("file, model", [
    ("Models/CryptoAPIModels.swift", "struct CryptoCoreData"),
    ("Models/CryptoDetailModels.swift", "struct CryptoDetailData"),
    ("Models/CommodityDetailResponseModels.swift", "struct CommodityCoreData"),
    ("Models/CommodityDetailModels.swift", "struct CommodityDetailData"),
    ("Models/ETFDetailResponseModels.swift", "struct ETFCoreData"),
    ("Models/ETFDetailModels.swift", "struct ETFDetailData"),
])
def test_ios_models_gate_sign_and_change_on_the_flag(file, model):
    block = _block(_IOS / file, model)
    assert "var changeKnown: Bool = true" in block, model
    assert "changeKnown && priceChange >= 0" in block, model
    assert re.search(r'changeKnown \? CryptoHeaderFormat\.change\(priceChange\) : "—"'
                     r'|changeKnown \? (?:ETF|Commodity)HeaderFormat\.change\(priceChange, price: currentPrice\) : "—"',
                     block), model


@pytest.mark.parametrize("file, proto", [
    ("Models/CryptoAPIModels.swift", "extension CryptoHeaderRenderable"),
    ("Models/CommodityDetailResponseModels.swift", "extension CommodityHeaderRenderable"),
    ("Models/ETFDetailResponseModels.swift", "extension ETFHeaderRenderable"),
])
def test_ios_chart_baseline_is_hidden_when_unknown(file, proto):
    block = _block(_IOS / file, proto)
    assert "changeKnown ? previousClose : nil" in block


@pytest.mark.parametrize("screen, model_var", [
    ("Views/Screens/CryptoDetailView.swift", "cryptoData"),
    ("Views/Screens/CommodityDetailView.swift", "commodityData"),
    ("Views/Screens/ETFDetailView.swift", "etfData"),
])
def test_ios_screens_hand_the_flag_to_the_header_and_the_chart(screen, model_var):
    src = _strip((_IOS / screen).read_text())
    assert f"changeKnown: {model_var}.changeKnown" in src
    assert f"isPositive: {model_var}.chartIsPositive" in src
    assert f"previousClose: {model_var}.chartPreviousClose" in src
    assert f"previousClose: {model_var}.previousClose" not in src


@pytest.mark.parametrize("header", [
    "Views/Molecules/CryptoPriceHeader.swift", "Views/Molecules/CommodityPriceHeader.swift",
])
def test_ios_headers_render_neutral_with_no_arrow_when_unknown(header):
    src = _strip((_IOS / header).read_text())
    assert "guard changeKnown else { return AppColors.textSecondary }" in src
    assert re.search(r"if changeKnown \{\s*Image\(systemName: arrowIcon\)", src)


# ── the equity screen, the fifth asset class ──────────────────────────────────


def test_ios_equity_dtos_and_models_carry_the_flag():
    dto_file = _IOS / "Models/StockOverviewResponseModels.swift"
    for dto in ("struct StockOverviewResponseDTO: nonisolated Decodable", "struct StockOverviewCoreResponseDTO: nonisolated Decodable"):
        block = _block(dto_file, dto)
        assert "let changeKnown: Bool?" in block, dto
        assert 'case changeKnown = "change_known"' in block, dto
    core = _block(dto_file, "struct TickerCoreData")
    assert "var changeKnown: Bool = true" in core
    assert "changeKnown && priceChange >= 0" in core
    assert 'guard changeKnown else { return "—" }' in core
    assert "var chartIsPositive: Bool" in core
    detail = _block(_IOS / "Models/TickerDetailModels.swift", "struct TickerDetailData")
    assert "var changeKnown: Bool = true" in detail
    assert "changeKnown && priceChange >= 0" in detail
    assert 'guard changeKnown else { return "—" }' in detail
    assert "var chartIsPositive: Bool" in detail
    # Both builders thread the wire flag through (default true for an older backend).
    src = _strip(dto_file.read_text())
    assert src.count("changeKnown: changeKnown ?? true") >= 2


def _call_args(src: str, opener: str) -> list[str]:
    """Every `opener(` … `)` call in `src`, paren-balanced (the arguments, parens included)."""
    calls = []
    start = src.find(opener)
    while start != -1:
        open_paren = start + len(opener) - 1
        assert src[open_paren] == "(", opener
        depth = 0
        for i in range(open_paren, len(src)):
            if src[i] == "(":
                depth += 1
            elif src[i] == ")":
                depth -= 1
                if depth == 0:
                    calls.append(src[open_paren:i + 1])
                    break
        else:
            raise AssertionError(f"unbalanced parens after {opener!r}")
        start = src.find(opener, start + 1)
    return calls


def test_ios_equity_screen_hands_the_flag_to_both_headers_and_charts():
    screen = _IOS / "Views/Screens/TickerDetailView.swift"
    src = _strip(screen.read_text())
    # Each header takes the flag from ITS model: the full overview's header and the fast
    # core's header are separate branches, and the core can land with change unknown.
    headers = _call_args(src, "TickerPriceHeader(")
    assert len(headers) == 2, f"expected the full and the core header, found {len(headers)}"
    for model_var in ("tickerData", "core"):
        mine = [h for h in headers if f"changeKnown: {model_var}.changeKnown" in h]
        assert len(mine) == 1, f"no header takes changeKnown from {model_var}"
        assert f"isPositive: {model_var}.isPositive" in mine[0], model_var
    # ONE chart draws both models (two call sites rebuilt the chart on the core→full swap and
    # threw the user's pan and paged-in history away), so its tint comes from a helper that
    # reads the model the header shows: the full overview first, else the fast core. Each
    # model's `chartIsPositive` is what falls back to the series when the change is unknown.
    charts = _call_args(src, "TickerChartView(")
    assert len(charts) == 1, f"expected ONE chart for both models, found {len(charts)}"
    assert re.search(r"\bisPositive: chartIsPositive,", charts[0]), charts[0]
    tint = _block(screen, "private var chartIsPositive: Bool")
    full_at = tint.find("if let tickerData = viewModel.tickerData { return tickerData.chartIsPositive }")
    core_at = tint.find("if let core = viewModel.coreData { return core.chartIsPositive }")
    assert full_at != -1, "the chart tint no longer reads the full model's chartIsPositive"
    assert core_at != -1, "the chart tint no longer falls back to the core's chartIsPositive"
    assert full_at < core_at, "the core would tint the chart over the full model the header shows"
    assert ".isPositive" not in tint, "the chart tint must use chartIsPositive, never the day-change sign"
    # And a live tick that carries a change clears the placeholder state.
    vm = _strip((_IOS / "ViewModels/TickerDetailViewModel.swift").read_text())
    poll = _block(_IOS / "ViewModels/TickerDetailViewModel.swift", "private func pollQuotePrice()")
    assert "data.changeKnown = true" in poll
    builder = _block(_IOS / "ViewModels/TickerDetailViewModel.swift", "private func buildTickerDetailData()")
    assert "let changeKnown = rawChange != nil || rawChangePercent != nil" in builder
    assert "changeKnown: changeKnown" in builder


def test_ios_detail_screens_rearm_the_live_poll_unconditionally_on_foreground():
    """F16-8 / F19-3: gating the re-arm on the model's LAST-FETCHED `marketStatus` latched
    a screen opened while closed shut for the whole next session; the poll loops gate every
    tick on the wall clock, so the arm must be unconditional."""
    for screen in ("Views/Screens/TickerDetailView.swift", "Views/Screens/IndexDetailView.swift",
                   "Views/Screens/ETFDetailView.swift"):
        src = _strip((_IOS / screen).read_text())
        i = src.index("didBecomeActiveNotification")
        arm = src[i:i + 400]
        assert "shouldStreamLivePrice" not in arm, screen
        assert "startLivePriceUpdates()" in arm or "maybeStartStreaming()" in arm or "resumeLive" in arm, screen
    vm = _strip((_IOS / "ViewModels/TickerDetailViewModel.swift").read_text())
    assert "shouldStreamLivePrice" not in vm
    start = _block(_IOS / "ViewModels/TickerDetailViewModel.swift", "func startLivePriceUpdates()")
    assert "startChartRefreshTimer()" in start, "start must be symmetric with stop (both timers)"
    poll = _block(_IOS / "ViewModels/TickerDetailViewModel.swift", "private func pollQuotePrice()")
    assert "MarketHoursUtil.liveSessionStatus()" in poll, "a live tick must heal a stale badge"
