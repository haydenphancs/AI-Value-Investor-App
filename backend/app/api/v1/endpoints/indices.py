"""
Index Endpoints — Aggregated data for the IndexDetailView screen.

Frontend:
  GET  /indices/{symbol}/news?limit=50
  POST /indices/{symbol}/news/enrich
  GET  /indices/{symbol}?range=3M&interval=daily
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from app.dependencies import (
    MarketFanoutRateLimit,
    NewsEnrichRateLimit,
    NewsHistoryRateLimit,
    MarketRateLimit,
    get_current_user_id,
)
from app.api.chart_history_http import (
    BEFORE_MAX_LENGTH,
    FMP_HISTORY_INTERVAL_PATTERN,
    chart_history_response,
)
from app.schemas.chart_history import ChartHistoryResponse, ChartPricesResponse
from app.services.price_history_service import ASSET_INDEX, MAX_PAGE_LIMIT
from typing import Annotated, Optional, Dict, Any
import logging
import re
import traceback

from app.api.error_response import (
    ErrorCode,
    error_response_from_exception,
    make_error_response,
    news_error_response,
    upstream_error_response,
)
from app.services.index_service import get_index_service, profiled_proxy_symbol
from app.schemas.extended_hours import ExtendedHoursResponse
from app.services.extended_hours_service import empty_extended_hours, get_extended_hours_service
from app.schemas.index import (
    IndexCoreResponse,
    IndexDetailResponse,
    IndexQuoteResponse,
)
from app.schemas.news import (
    MAX_ENRICH_ARTICLE_IDS,
    MAX_NEWS_OFFSET,
    EnrichNewsResponse,
    TickerNewsFeedResponse,
    news_articles_from_rows,
    news_feed_from_payload,
    sanitize_article_ids,
)

logger = logging.getLogger(__name__)

# 🔒 ACCOUNT-ONLY. Every route on this router requires a real account.
#
# FMP's signed Order Form grants End-User Display Rights — Exhibit A's *Access-Restricted
# External Display* — so their market data may be shown only "through the Licensee's
# authenticated platform". Public External Display was declined (2026-09-04), which makes a
# signed-out response on any of these routes a licence breach, not a product choice.
#
# Declared on the ROUTER rather than per-route on purpose: a route added to this file
# tomorrow is authenticated by default. The per-route form relies on the author remembering,
# and this file alone has 5 routes — the failure mode is silent (a 200 with real prices)
# and nothing downstream would notice.
router = APIRouter(dependencies=[Depends(get_current_user_id), MarketRateLimit])


# Top-weighted constituent tickers for news queries. The map lives in the news service
# now: the Updates timeline and the insight sweeper write the same `^GSPC` cache key and
# must fetch the same constituents (`news_cache_service.news_source`).
from app.services.news_cache_service import INDEX_NEWS_TICKERS as _INDEX_NEWS_TICKERS  # noqa: E402


# Normalization always prefixes '^', so a valid index symbol is that caret plus
# a short alphanumeric body. Anything else is malformed input, not a lookup.
_INDEX_SYMBOL_RE = re.compile(r"^\^[A-Z0-9.\-]{1,12}$")


def _normalize_index_symbol(symbol: str) -> str:
    if not symbol.startswith("^") and not symbol.startswith("%5E"):
        symbol = f"^{symbol}"
    return symbol.replace("%5E", "^").upper()


def _invalid_news_symbol(raw: str) -> JSONResponse:
    """Structured INVALID_INPUT for a malformed index symbol (invariant #3)."""
    return make_error_response(
        ErrorCode.INVALID_INPUT,
        message=f"Invalid index symbol for news: {raw[:32]!r}",
        user_message="That symbol isn't valid.",
        details={"symbol": raw[:32]},
    )


# ── News endpoints MUST come before /{symbol} to avoid route conflict ──


@router.get("/{symbol}/news", response_model=TickerNewsFeedResponse)
async def get_index_news(
    symbol: str,
    limit: int = Query(50, ge=1, le=50),
    # Annotated, so a direct call (a test, another handler) gets a real 0, never the
    # `Query(...)` marker object; FastAPI still enforces 0..MAX_NEWS_OFFSET.
    offset: Annotated[int, Query(ge=0, le=MAX_NEWS_OFFSET)] = 0,
    _history: None = NewsHistoryRateLimit,
):
    """
    Get news for an index using its top constituent tickers.

    Fetches from FMP, caches in Supabase (same as stock news).
    AI enrichment is NOT automatic — use POST /{symbol}/news/enrich.
    """
    from app.services.news_cache_service import get_news_cache_service, news_outage

    raw_symbol = symbol
    symbol = _normalize_index_symbol(symbol)
    if not _INDEX_SYMBOL_RE.match(symbol):
        return _invalid_news_symbol(raw_symbol)
    news_tickers = _INDEX_NEWS_TICKERS.get(symbol, "")

    try:
        service = get_news_cache_service()
        # An index with no constituent map (^VIX) has no feed: the service answers an
        # empty page for it and never asks FMP (`news/stock` with no symbols is AAPL's news).
        feed = await service.get_index_news(
            symbol, limit, news_tickers=news_tickers, offset=offset,
        )
    except Exception as e:
        # Typed body, never a bare 500 (invariant #3); the helper logs.
        return news_error_response(e, ticker=symbol, step="index_news")

    # An outage with nothing stored must not read as "no news" (as on the stock route).
    outage = news_outage(feed, symbol)
    if outage is not None:
        logger.warning("Index news for %s: %s", symbol, outage)
        return error_response_from_exception(outage, ticker=symbol, step="index_news")
    return news_feed_from_payload(feed, ticker=symbol)


@router.post("/{symbol}/news/enrich", response_model=EnrichNewsResponse)
async def enrich_index_news(
    symbol: str,
    body: Dict[str, Any],
    # Throttled: an unauthenticated caller could otherwise trigger up to
    # MAX_ENRICH_ARTICLE_IDS paid Gemini enrichments per request, unbounded.
    # Per-install for guests (X-Guest-Id); mirrors updates.py's enrich route.
    _rate: None = NewsEnrichRateLimit,
):
    """
    AI-enrich specific index news articles on demand.

    Body: { "article_ids": ["uuid1", "uuid2", ...] }
    """
    from app.services.news_cache_service import get_news_cache_service

    raw_symbol = symbol
    symbol = _normalize_index_symbol(symbol)
    if not _INDEX_SYMBOL_RE.match(symbol):
        return _invalid_news_symbol(raw_symbol)

    raw_ids = body.get("article_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message="article_ids is required (non-empty list)",
            user_message="No articles were requested.",
            details={"symbol": symbol},
        )

    ids = sanitize_article_ids(raw_ids)
    if not ids:
        # Every id was a client-side placeholder — nothing is enrichable yet.
        return EnrichNewsResponse(ticker=symbol, articles=[])
    if len(ids) > MAX_ENRICH_ARTICLE_IDS:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message=f"Too many article_ids: {len(ids)} (max {MAX_ENRICH_ARTICLE_IDS})",
            user_message="Too many articles requested at once.",
            details={"symbol": symbol, "count": len(ids)},
        )

    try:
        service = get_news_cache_service()
        enriched = await service.enrich_articles(symbol, ids)
    except Exception as e:
        logger.error(
            f"Index news enrichment failed for {symbol} ({len(ids)} ids): "
            f"{type(e).__name__}: {e}",
            exc_info=True,
        )
        return error_response_from_exception(e, ticker=symbol, step="index_news_enrich")

    return EnrichNewsResponse(ticker=symbol, articles=news_articles_from_rows(enriched))


# ── Main detail endpoint (catch-all /{symbol} MUST be last) ──


def _normalize_index_symbol(symbol: str) -> str:
    """`GSPC` / `%5EGSPC` / `^gspc` -> `^GSPC`."""
    if not symbol.startswith("^") and not symbol.startswith("%5E"):
        symbol = f"^{symbol}"
    return symbol.replace("%5E", "^").upper()


@router.get("/{symbol}/chart/history", response_model=ChartHistoryResponse)
async def get_index_chart_history(
    symbol: str,
    interval: str = Query(..., pattern=FMP_HISTORY_INTERVAL_PATTERN),
    before: str = Query(..., max_length=BEFORE_MAX_LENGTH),
    limit: Optional[int] = Query(None, ge=1, le=MAX_PAGE_LIMIT),
    _fanout: None = MarketFanoutRateLimit,
):
    """Older bars for the index chart — the PROXY ETF's own history (`_proxy_for`), as
    every index chart is, regular session only. Contract:
    `GET /stocks/{ticker}/chart/history`."""
    raw_symbol = symbol
    symbol = _normalize_index_symbol(symbol)
    if not _INDEX_SYMBOL_RE.match(symbol):
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            status_code=422,
            message=f"Invalid index symbol for chart history: {raw_symbol[:32]!r}",
            user_message="That symbol isn't valid.",
            details={"symbol": raw_symbol[:32]},
        )
    return await chart_history_response(
        ASSET_INDEX, symbol, interval=interval, before=before, limit=limit
    )


@router.get("/{symbol}/chart", response_model=ChartPricesResponse)
async def get_index_chart(
    symbol: str,
    chart_range: str = Query("3M", alias="range", pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$"),
    interval: Optional[str] = Query(None, alias="interval", pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$"),
):
    """One range's chart bars alone (see `GET /etfs/{symbol}/chart`) — the SAME builder
    as `GET /indices/{symbol}` (`_get_chart`, the proxy ETF's own series)."""
    raw_symbol = symbol
    symbol = _normalize_index_symbol(symbol)
    if not _INDEX_SYMBOL_RE.match(symbol):
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            status_code=422,
            message=f"Invalid index symbol for chart: {raw_symbol[:32]!r}",
            user_message="That symbol isn't valid.",
            details={"symbol": raw_symbol[:32]},
        )
    try:
        return await get_index_service().get_index_chart(
            symbol, chart_range=chart_range, interval=interval
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Index chart failed for %s %s %s: %s: %s",
            symbol, chart_range, interval, type(e).__name__, e, exc_info=True,
        )
        if (resp := upstream_error_response(e, ticker=symbol, step="index_chart")) is not None:
            return resp
        return make_error_response(
            ErrorCode.FMP_UNAVAILABLE,
            message=f"{type(e).__name__} building the {chart_range} index chart",
            details={"ticker": symbol, "step": "index_chart", "range": chart_range},
        )


@router.get("/{symbol}/extended-hours", response_model=ExtendedHoursResponse)
async def get_index_extended_hours(
    symbol: str,
    interval: str = Query("5min", pattern="^(1min|5min|15min|30min|1hour)$"),
):
    """Pre-market / after-hours of the PROXY ETF this screen shows (^GSPC → SPY, ^IXIC →
    ONEQ, ^DJI → DIA): the header's big number is that fund's price, so its after-hours
    trades are the honest second line. An unprofiled index answers empty without a read.
    ``symbol`` in the answer is the proxy actually read."""
    raw_symbol = symbol
    symbol = _normalize_index_symbol(symbol)
    if not _INDEX_SYMBOL_RE.match(symbol):
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            status_code=422,
            message=f"Invalid index symbol for extended hours: {raw_symbol[:32]!r}",
            user_message="That symbol isn't valid.",
            details={"symbol": raw_symbol[:32]},
        )
    proxy = profiled_proxy_symbol(symbol)
    if proxy is None:
        return empty_extended_hours(symbol, interval)
    try:
        return await get_extended_hours_service().get(proxy, interval=interval, stored_type="etf")
    except HTTPException:
        raise
    except Exception as e:
        if (resp := upstream_error_response(e, ticker=symbol, step="index_extended_hours")) is not None:
            logger.warning(
                "Index extended hours failed for %s (proxy %s, upstream): %s: %s",
                symbol, proxy, type(e).__name__, e,
            )
            return resp
        logger.error(
            "Index extended hours failed for %s (proxy %s, unexpected): %s: %s",
            symbol, proxy, type(e).__name__, e, exc_info=True,
        )
        return error_response_from_exception(e, ticker=symbol, step="index_extended_hours")


@router.get("/{symbol}/core", response_model=IndexCoreResponse)
async def get_index_core(
    symbol: str,
    chart_range: str = Query("3M", alias="range", pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$"),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
):
    """FIRST-PAINT slice — the price header, plus the chart when it is already cached.

    Additive and zero blast radius: `/{symbol}` and `IndexDetailResponse` are untouched.
    The client fires this in PARALLEL with the full detail and paints whichever lands
    first, so the screen stops shimmering in ~0.3s instead of the 5.6s a cold `^GSPC`
    build measured. Same shape as `GET /stocks/{ticker}/overview/core`.

    NOT the same thing as `/quote`: that one is a PROJECTION of the full build and is
    therefore exactly as slow on a cold cache. This one is assembled from the two cheap
    sections and never pulls the daily history.

    Declared ABOVE the catch-all `/{symbol}`, which the comment above requires.
    """
    symbol = _normalize_index_symbol(symbol)
    try:
        service = get_index_service()
        return await service.get_index_core(
            symbol, chart_range=chart_range, interval=interval
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Index core failed for %s: %s: %s", symbol, type(e).__name__, e, exc_info=True
        )
        return error_response_from_exception(e, ticker=symbol, step="index_core")


@router.get("/{symbol}/quote", response_model=IndexQuoteResponse)
async def get_index_quote(
    symbol: str,
    chart_range: Optional[str] = Query(
        None, alias="range", pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$"
    ),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
):
    """Light refresh slice — level, market status, key stats, optional chart.

    Exists because the iOS 30-second loop and every range-pill tap were re-requesting the
    whole detail payload — including `snapshots_data`, a deep required object graph of
    AI-written stories — to move one number. Same fast-core pattern as
    `GET /commodities/{symbol}/quote` and `GET /etfs/{symbol}/quote`.

    Declared ABOVE the catch-all `/{symbol}`, which the comment above requires.

    Omit `range` to skip chart work entirely: on a daily chart a 30-second refresh cannot
    move a bar, so the loop asks for bars only when the chart is intraday.
    """
    symbol = _normalize_index_symbol(symbol)
    try:
        service = get_index_service()
        return await service.get_index_quote(
            symbol, chart_range=chart_range, interval=interval
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Index quote failed for %s: %s: %s", symbol, type(e).__name__, e, exc_info=True
        )
        return error_response_from_exception(e, ticker=symbol, step="index_quote")


@router.get("/{symbol}", response_model=IndexDetailResponse)
async def get_index_detail(
    symbol: str,
    chart_range: str = Query("3M", alias="range", pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$"),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
):
    """
    Get comprehensive index detail data.

    Cache-aside: Returns Supabase-cached data if fresh (< 24h),
    otherwise fetches live from FMP + Gemini and caches.
    """
    symbol = _normalize_index_symbol(symbol)

    try:
        service = get_index_service()
        result = await service.get_index_detail(
            symbol, chart_range=chart_range, interval=interval
        )
        return result

    except HTTPException:
        raise
    except Exception as e:
        # Typed structured error (invariant #3) — surfaces FMP rate-limits as an
        # actionable message + retry instead of a generic "Server error".
        logger.error(
            f"Index detail failed for {symbol} "
            f"(range={chart_range}, interval={interval}): {type(e).__name__}: {e}",
            exc_info=True,
        )
        return error_response_from_exception(e, ticker=symbol, step="index_detail")
