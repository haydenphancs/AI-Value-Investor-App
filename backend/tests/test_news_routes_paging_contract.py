"""The five detail `/news` routes page from the server (2026-12-21).

Before: every detail News tab fetched ONE page of 50 and paged on the device, so a ticker
whose cache held a few rows could never show more, and an index/commodity/ETF route
answered a bare 500 (no `user_message`) on any failure. Pinned here, with the service
stubbed (no network):
  * every route takes `offset` (0..MAX_NEWS_OFFSET) and hands it to the service;
  * the envelope carries `offset` / `has_more` through;
  * every failure is a TYPED body (an unreadable deep page → 503 NEWS_UNAVAILABLE);
  * a commodity reads its PAIR key (the Updates timeline's key), and a root with no
    news proxies is refused with a 404, never answered with another feed's news.
"""

from __future__ import annotations

import json

import pytest
from fastapi.responses import JSONResponse

from app.api.error_response import ErrorCode, classify_exception
from app.api.v1.endpoints import commodities, crypto, etfs, indices, stocks
from app.schemas.news import MAX_NEWS_OFFSET, TickerNewsFeedResponse
from app.services import news_cache_service as ncs
from app.services.news_cache_service import NewsPageUnavailable


_ROW = {
    "id": "6f1c9d64-0000-4000-8000-000000000001", "headline": "Story", "summary": "",
    "summary_bullets": [], "sentiment": None, "sentiment_confidence": None,
    "source_name": "Wire", "source_logo_url": None,
    "published_at": "2026-12-21T14:00:00+00:00", "thumbnail_url": None,
    "article_url": "https://n/1", "related_tickers": ["JOBY"], "ai_processed": False,
}


class _Stub:
    def __init__(self, *, raise_exc=None, has_more=True):
        self.calls = []
        self.raise_exc = raise_exc
        self.has_more = has_more

    def _answer(self, key, limit, offset):
        if self.raise_exc is not None:
            raise self.raise_exc
        return {"articles": [dict(_ROW)], "ticker": key, "cached": True,
                "cache_age_seconds": 5, "offset": offset, "has_more": self.has_more}

    async def get_ticker_news(self, ticker, limit=50, is_crypto=False, offset=0):
        self.calls.append(("ticker", ticker, limit, is_crypto, offset))
        return self._answer(ticker, limit, offset)

    async def get_index_news(self, symbol, limit=50, news_tickers="", offset=0):
        self.calls.append(("index", symbol, limit, news_tickers, offset))
        return self._answer(symbol, limit, offset)


def _install(monkeypatch, stub):
    monkeypatch.setattr(ncs, "get_news_cache_service", lambda: stub)


_ROUTES = [
    (stocks.get_stock_news, "JOBY"),
    (etfs.get_etf_news, "SPY"),
    (crypto.get_crypto_news, "BTC"),
    (indices.get_index_news, "^GSPC"),
    (commodities.get_commodity_news, "GC"),
]


def _route(module, fn):
    for r in module.router.routes:
        if getattr(r, "endpoint", None) is fn:
            return r
    raise AssertionError(f"{fn.__name__} is not registered on its router")


@pytest.mark.parametrize("module,fn", [
    (stocks, stocks.get_stock_news), (etfs, etfs.get_etf_news),
    (crypto, crypto.get_crypto_news), (indices, indices.get_index_news),
    (commodities, commodities.get_commodity_news),
])
def test_every_news_route_takes_a_bounded_offset(module, fn):
    route = _route(module, fn)
    assert route.response_model is TickerNewsFeedResponse
    [offset] = [q for q in route.dependant.query_params if q.name == "offset"]
    bounds = {type(m).__name__: m for m in offset.field_info.metadata}
    assert offset.field_info.default == 0
    assert bounds["Ge"].ge == 0 and bounds["Le"].le == MAX_NEWS_OFFSET


@pytest.mark.asyncio
@pytest.mark.parametrize("fn,symbol", _ROUTES)
async def test_offset_and_has_more_pass_through(monkeypatch, fn, symbol):
    stub = _Stub()
    _install(monkeypatch, stub)
    feed = await fn(symbol, limit=50, offset=50)
    assert isinstance(feed, TickerNewsFeedResponse), feed
    assert feed.offset == 50 and feed.has_more is True and len(feed.articles) == 1
    assert stub.calls[0][-1] == 50, "the offset never reached the service"


@pytest.mark.asyncio
@pytest.mark.parametrize("fn,symbol", _ROUTES)
async def test_an_unreadable_deep_page_is_a_typed_retry(monkeypatch, fn, symbol):
    _install(monkeypatch, _Stub(raise_exc=NewsPageUnavailable("cache read failed twice")))
    resp = await fn(symbol, limit=50, offset=50)
    assert isinstance(resp, JSONResponse) and resp.status_code == 503
    body = json.loads(resp.body)
    assert body["error_code"] == "NEWS_UNAVAILABLE" and body["action"] == "retry"
    assert "cache read failed" not in body["user_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fn,symbol", _ROUTES)
async def test_an_unexpected_failure_is_never_a_bare_500(monkeypatch, fn, symbol, caplog):
    _install(monkeypatch, _Stub(raise_exc=KeyError("published_at")))
    resp = await fn(symbol, limit=50, offset=0)
    assert isinstance(resp, JSONResponse)
    body = json.loads(resp.body)
    assert {"error_code", "message", "user_message"} <= set(body)
    assert "published_at" not in body["user_message"], "a raw error string reached the user"


def test_news_page_unavailable_is_classified_by_its_own_name():
    assert classify_exception(NewsPageUnavailable("x")) == (ErrorCode.NEWS_UNAVAILABLE, 503)

    class SomeNewsPageUnavailableWrapper(Exception):
        pass

    code, _status = classify_exception(SomeNewsPageUnavailableWrapper("x"))
    assert code != ErrorCode.NEWS_UNAVAILABLE, "an exact class-name match, not a substring"


@pytest.mark.asyncio
async def test_a_commodity_reads_its_pair_key(monkeypatch):
    stub = _Stub()
    _install(monkeypatch, stub)
    feed = await commodities.get_commodity_news("gc", limit=20, offset=0)
    assert isinstance(feed, TickerNewsFeedResponse)
    assert stub.calls == [("ticker", "GCUSD", 20, False, 0)], (
        "the Updates timeline caches a starred commodity under GCUSD; any other key pays twice"
    )


@pytest.mark.asyncio
async def test_a_commodity_with_no_news_proxies_is_refused(monkeypatch):
    stub = _Stub()
    _install(monkeypatch, stub)
    monkeypatch.setattr(ncs, "_commodity_news_proxies", lambda _pair: [])
    resp = await commodities.get_commodity_news("GC", limit=50, offset=0)
    assert isinstance(resp, JSONResponse) and resp.status_code == 404
    assert json.loads(resp.body)["error_code"] == "TICKER_NOT_FOUND"
    assert stub.calls == [], "never another feed's news"


@pytest.mark.asyncio
async def test_commodity_enrich_uses_the_same_pair_key(monkeypatch):
    seen = []

    class _Enrich:
        async def enrich_articles(self, key, ids):
            seen.append((key, list(ids)))
            return []

    _install(monkeypatch, _Enrich())
    await commodities.enrich_commodity_news("GC", {"article_ids": [_ROW["id"]]})
    assert seen == [("GCUSD", [_ROW["id"]])]


@pytest.mark.asyncio
async def test_crypto_reads_the_pair_with_the_crypto_feed(monkeypatch):
    stub = _Stub()
    _install(monkeypatch, stub)
    await crypto.get_crypto_news("btc", limit=50, offset=100)
    assert stub.calls == [("ticker", "BTCUSD", 50, True, 100)]


@pytest.mark.asyncio
async def test_an_unmapped_index_passes_no_symbols_and_reads_as_no_feed(monkeypatch):
    stub = _Stub()
    _install(monkeypatch, stub)
    await indices.get_index_news("^VIX", limit=50, offset=0)
    assert stub.calls == [("index", "^VIX", 50, "", 0)]
    assert ncs.has_no_news_feed("^VIX")


def test_the_index_route_and_the_service_read_one_constituent_map():
    assert indices._INDEX_NEWS_TICKERS is ncs.INDEX_NEWS_TICKERS


@pytest.mark.asyncio
@pytest.mark.parametrize("fn,symbol", _ROUTES)
async def test_a_direct_call_without_offset_reads_page_zero(monkeypatch, fn, symbol):
    """`offset: int = Query(0, ...)` handed a direct caller the `Query` marker object, and
    `offset > 0` raised TypeError inside the service — 52 existing tests caught it."""
    stub = _Stub(has_more=False)
    _install(monkeypatch, stub)
    feed = await fn(symbol, limit=50)
    assert isinstance(feed, TickerNewsFeedResponse), feed
    assert stub.calls[0][-1] == 0 and type(stub.calls[0][-1]) is int


# ── `/updates/feed` (the Updates timeline) keeps the same deep-page contract ──────────

class _FeedStub:
    """The Updates timeline's two service reads, both raising like an unreadable deep page."""

    def __init__(self, exc):
        self.exc = exc
        self.calls = []

    async def get_market_news(self, limit=50, offset=0):
        self.calls.append(("market", limit, offset))
        raise self.exc

    async def get_ticker_news(self, ticker, limit=50, is_crypto=False, offset=0):
        self.calls.append(("ticker", ticker, limit, offset))
        raise self.exc


class _NoInsights:
    async def get_cards(self, scopes):          # pragma: no cover - page 0 only
        return {}


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", [ncs.MARKET_SCOPE, "JOBY"])
async def test_an_unreadable_updates_feed_deep_page_is_a_typed_retry_and_a_warning(
    monkeypatch, caplog, scope,
):
    """Review 2026-12-21: the Market deep page answered 200 [] has_more=false on a failed
    read, which the app turned into "No older stories" with no Retry. Both scopes now
    raise `NewsPageUnavailable` → 503 NEWS_UNAVAILABLE, logged as a WARNING without a
    stack (an expected, transient failure), never as an ERROR."""
    import logging

    from app.api.v1.endpoints import updates as updates_endpoint

    stub = _FeedStub(NewsPageUnavailable("Market feed page at offset 50 unreadable"))
    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", lambda: stub)
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _NoInsights)
    with caplog.at_level(logging.WARNING, logger=updates_endpoint.__name__):
        resp = await updates_endpoint.get_updates_feed(scope=scope, limit=50, offset=50)
    assert isinstance(resp, JSONResponse) and resp.status_code == 503
    body = json.loads(resp.body)
    assert body["error_code"] == "NEWS_UNAVAILABLE" and body["action"] == "retry"
    assert "unreadable" not in body["user_message"]
    assert stub.calls and stub.calls[0][-1] == 50
    mine = [r for r in caplog.records if r.name == updates_endpoint.__name__]
    assert [r.levelno for r in mine] == [logging.WARNING], [r.getMessage() for r in mine]
    assert mine[0].exc_info is None, "an expected deep-page failure logged its stack"
