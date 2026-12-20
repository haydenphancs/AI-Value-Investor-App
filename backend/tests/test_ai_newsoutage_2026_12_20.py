"""A news feed that could not be READ is an error on every detail screen, never "no news".

The stock route already answered a typed 502 FMP_UNAVAILABLE for an outage with nothing stored.
The ETF, crypto, index and commodity routes still answered a 200 with an empty list, and four of
the five iOS screens swallowed a failed news load into "No News Available".

Shipped builds (traced 2026-12-20): every version's news `catch` prints and keeps the list it
has, so the error reads like the empty list did, and a failed refresh no longer WIPES stories.
Builds from a4c6f417 on show the stock tab's failure card. `APIClient` retries only a body-less
5xx, so the TYPED body is also what keeps one open from becoming three requests.

Swift is read from source (no XCTest target): comments stripped, every scan brace-bound.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.responses import JSONResponse

from app.api.v1.endpoints import commodities, crypto, etfs, indices, stocks
from app.integrations.fmp import EmptyAfterFailure, FMPRateLimitException
from app.schemas.news import TickerNewsFeedResponse
from app.services import news_cache_service as ncs
from app.services.news_cache_service import NewsCacheService

_ROUTES = {
    "stock": (stocks.get_stock_news, "CROX"),
    # A covered commodity on the stock route (a tracked gold row): its proxies' feed can fail.
    "stock-commodity-pair": (stocks.get_stock_news, "GCUSD"),
    "etf": (etfs.get_etf_news, "SPY"),
    "crypto": (crypto.get_crypto_news, "BTC"),
    "crypto-pair": (crypto.get_crypto_news, "BTCUSD"),
    # A coin whose PAIR spells a withdrawn futures code must not be read as a withdrawn commodity.
    "crypto-futures-lookalike": (crypto.get_crypto_news, "CC"),
    "index": (indices.get_index_news, "^GSPC"),
    "index-encoded": (indices.get_index_news, "%5EGSPC"),
    "commodity": (commodities.get_commodity_news, "GC"),
    "commodity-pair": (commodities.get_commodity_news, "GCUSD"),
}
_all_routes = pytest.mark.parametrize("route", list(_ROUTES))

_STORY = {
    "id": "1", "headline": "Stored story", "summary": None, "summary_bullets": [],
    "sentiment": None, "sentiment_confidence": 0, "source_name": "Wire",
    "source_logo_url": None, "published_at": "2026-12-18T15:00:00+00:00",
    "thumbnail_url": None, "article_url": None, "related_tickers": [], "ai_processed": False,
}


class _FMP:
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    async def get_stock_news(self, symbols=None, limit=10, **_):
        self.asked.append(symbols)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer

    async def get_crypto_news(self, symbol=None, limit=10, **_):
        return await self.get_stock_news(symbol, limit)


def _use(monkeypatch, answer, stored=()):
    """The REAL cache service over a fake feed and a fake store: no network, no Supabase."""
    svc = NewsCacheService.__new__(NewsCacheService)
    svc.fmp, svc._inflight = _FMP(answer), {}
    svc._get_cached = lambda *a, **k: list(stored)
    svc._cache_age_seconds = lambda rows: 60
    monkeypatch.setattr(ncs, "get_news_cache_service", lambda: svc)
    return svc


async def _get(route):
    fn, symbol = _ROUTES[route]
    return await fn(symbol, limit=50)


# ── backend: the five routes ─────────────────────────────────────────────────

@_all_routes
@pytest.mark.asyncio
async def test_an_outage_with_nothing_stored_is_the_typed_error(monkeypatch, route):
    _use(monkeypatch, EmptyAfterFailure("HTTPStatusError: 503"))
    resp = await _get(route)
    assert isinstance(resp, JSONResponse) and resp.status_code == 502
    body = json.loads(resp.body)
    assert body["error_code"] == "FMP_UNAVAILABLE"
    assert body["message"] and body["user_message"] and body["action"] == "retry_later"
    assert "FMP" not in body["user_message"]


@_all_routes
@pytest.mark.asyncio
async def test_an_unexpected_failure_under_the_feed_is_the_typed_error(monkeypatch, route):
    """A raised fetch degrades to a flagged empty payload inside the service."""
    _use(monkeypatch, RuntimeError("db exploded"))
    resp = await _get(route)
    assert isinstance(resp, JSONResponse)
    assert json.loads(resp.body)["error_code"] == "FMP_UNAVAILABLE"


@_all_routes
@pytest.mark.asyncio
async def test_a_quiet_feed_is_still_an_empty_200(monkeypatch, route):
    _use(monkeypatch, [])
    resp = await _get(route)
    assert isinstance(resp, TickerNewsFeedResponse) and resp.articles == []


@_all_routes
@pytest.mark.asyncio
async def test_stored_stories_are_served_through_an_outage(monkeypatch, route):
    svc = _use(monkeypatch, EmptyAfterFailure("503"), stored=[_STORY])
    resp = await _get(route)
    assert [a.headline for a in resp.articles] == ["Stored story"]
    assert svc.fmp.asked == [], "a cache hit asked the feed"


@_all_routes
@pytest.mark.asyncio
async def test_a_quota_error_keeps_its_own_code(monkeypatch, route):
    _use(monkeypatch, FMPRateLimitException("429"))
    resp = await _get(route)
    assert json.loads(resp.body)["error_code"] == "FMP_RATE_LIMITED"


@pytest.mark.parametrize("symbol", ["KC", "KCUSD", "HG", "ZWUSD"])
@pytest.mark.asyncio
async def test_a_withdrawn_commodity_never_offers_a_retry(monkeypatch, symbol):
    """Its own screen is refused for good; a reader on the stock route keeps the empty feed."""
    svc = _use(monkeypatch, EmptyAfterFailure("503"))
    body = json.loads((await commodities.get_commodity_news(symbol, limit=50)).body)
    assert body["error_code"] == "FMP_NOT_ENTITLED" and svc.fmp.asked == []
    if symbol.endswith("USD"):
        feed = await stocks.get_stock_news(symbol, limit=50)
        assert isinstance(feed, TickerNewsFeedResponse) and feed.articles == []


# ── iOS ──────────────────────────────────────────────────────────────────────

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_FETCH = {"Ticker": "fetchStockNews(_ ticker: String)", "ETF": "fetchETFNews()",
          "Crypto": "fetchCryptoNews()", "Index": "fetchIndexNews()",
          "Commodity": "fetchCommodityNews()"}
_screens = pytest.mark.parametrize("screen", list(_FETCH))


def _code(path: str) -> str:
    """The file without comments; string literals are kept (and never cut at a `//`)."""
    src = (_IOS / path).read_text(encoding="utf-8")
    return re.sub(r'("(?:[^"\\\n]|\\.)*")|/\*.*?\*/|//[^\n]*',
                  lambda m: m.group(1) or "", src, flags=re.S)


def _bound(src: str, header: str, pair: str = "{}") -> str:
    """The balanced block opened by the first `pair[0]` at or after `header`."""
    at = src.find(header)
    assert at != -1, f"{header!r} not found: this scan has drifted"
    start = src.index(pair[0], at + len(header) - 1)
    depth = 0
    for i in range(start, len(src)):
        depth += (src[i] == pair[0]) - (src[i] == pair[1])
        if depth == 0:
            return src[start:i + 1]
    pytest.fail(f"unbalanced after {header!r}")


def _vm(screen: str) -> str:
    return _bound(_code(f"ViewModels/{screen}DetailViewModel.swift"),
                  f"class {screen}DetailViewModel: ObservableObject {{")


def _fetch_parts(screen: str) -> tuple[str, str]:
    fetch = _bound(_vm(screen), f"private func {_FETCH[screen]} async {{")
    catch = _bound(fetch, "} catch {")
    return fetch[:fetch.index("} catch {")], catch


@_screens
def test_a_failed_load_is_kept_as_a_user_facing_reason(screen):
    assert "@Published private(set) var newsError: String?" in _vm(screen)
    _, catch = _fetch_parts(screen)
    assert "AppError.from(error)" in catch
    assert re.search(r"self\.newsError = (failure|AppError\.from\(error\))\.message", catch)
    assert "localizedDescription" not in catch


@_screens
def test_a_cancelled_load_shows_nothing(screen):
    """Both forms leave before the reason is written: this task cancelled, and a wrapped
    cancellation, whose message is empty (a card with no words on it)."""
    _, catch = _fetch_parts(screen)
    write = re.search(r"self\.newsError = \S+\.message", catch).start()
    for check in ("!Task.isCancelled", ".isCancellation"):
        at = catch.find(check)
        assert -1 < at < write, f"{check} must come before the write"
    for guard in re.finditer(r"guard [^{]*?else ", catch[:write]):
        body = _bound(catch[guard.start():], "else {")
        assert "return" in body and "newsError" not in body
        assert "self.isNewsLoading = false" in body, "a cancelled load would shimmer forever"


@_screens
def test_an_answer_clears_the_reason_and_a_failure_keeps_the_stories(screen):
    ok, catch = _fetch_parts(screen)
    assert ok.index("try await") < ok.index("self.newsError = nil") < ok.index(
        "enrichVisibleArticles()")
    assert not re.search(r"(newsArticles|allNewsArticles|hasMoreNews)\s*=", catch)


@_screens
def test_try_again_runs_the_news_load_once(screen):
    retry = _bound(_vm(screen), "func retryNews() async {")
    guard = retry.find("guard !isNewsLoading else")
    call = retry.find("await " + _FETCH[screen].split("(")[0] + "(")
    assert -1 < guard < call


@_screens
def test_every_detail_screen_hands_the_reason_and_the_retry_to_the_news_tab(screen):
    view = _code(f"Views/Screens/{screen}DetailView.swift")
    call = re.sub(r"\s+", " ", _bound(view, "TickerNewsContent(", "()"))
    assert "loadFailureMessage: viewModel.newsError" in call
    assert "onRetry: { Task { await viewModel.retryNews() } }" in call


def test_a_commodity_with_no_feed_at_all_is_not_offered_a_retry():
    _, catch = _fetch_parts("Commodity")
    gone = _bound(catch, "if case .featureUnavailable = failure {")
    assert "self.newsError = nil" in gone and ".message" not in gone


@pytest.mark.parametrize("screen", ["ETF", "Crypto", "Index", "Commodity"])
def test_a_pull_to_refresh_loads_the_news_again(screen):
    """The index screen never did, so a pull could not clear its failure card."""
    assert f"await {_FETCH[screen]}" in _bound(_vm(screen), "func refresh() async {")


def test_the_news_tab_draws_the_failure_only_with_no_story_on_screen():
    body = _bound(_bound(_code("Views/Organisms/TickerNewsContent.swift"),
                         "struct TickerNewsContent: View {"), "var body: some View {")
    order = [body.find(s) for s in (
        "if isLoading && articles.isEmpty {",
        "else if articles.isEmpty, let loadFailureMessage {",
        "else if articles.isEmpty {")]
    assert -1 not in order and order == sorted(order)
    card = _bound(body[order[1]:], "DetailLoadFailureCard(", "()")
    assert "message: loadFailureMessage" in card and "onRetry: onRetry" in card
