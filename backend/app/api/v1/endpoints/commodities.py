"""
Commodity Endpoints — Aggregated data for the CommodityDetailView screen.

Frontend:
  GET  /commodities/{symbol}/news?limit=50
  POST /commodities/{symbol}/news/enrich
  GET  /commodities/{symbol}?range=3M&interval=daily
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
from app.services.price_history_service import ASSET_COMMODITY, MAX_PAGE_LIMIT
from typing import Annotated, Optional, Dict, Any
import logging
import re

from app.api.error_response import (
    ErrorCode,
    error_response_from_exception,
    make_error_response,
    news_error_response,
    upstream_error_response,
)
from app.services.commodity_service import etf_ref_for, get_commodity_service
from app.schemas.extended_hours import ExtendedHoursResponse
from app.services.extended_hours_service import empty_extended_hours, get_extended_hours_service
from app.schemas.commodity import (
    CommodityCoreResponse,
    CommodityDetailResponse,
    CommodityQuoteResponse,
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


# ETF/stock proxies for commodity news queries (FMP has no commodity news)
# Single source of truth in the service layer — `news_cache_service` needs the same map
# for the Updates scope path, and an endpoint module is the wrong thing for a service to
# import from. The eight WITHDRAWN roots are absent by construction: their detail screens
# refuse, so a news feed for them routes to a screen that does not exist.
from app.services.commodity_service import COMMODITY_NEWS_TICKERS as _COMMODITY_NEWS_TICKERS


# Futures roots are 1-4 alphanumerics (GC, CL, ZW). Note that normalization can
# empty the string ("USD" → ""), which this also rejects before it becomes a
# "COMMODITY_" cache key matching every commodity at once.
_COMMODITY_SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,6}$")


def _normalize_commodity_symbol(symbol: str) -> str:
    """Strip USD suffix and uppercase: GCUSD → GC, gc → GC."""
    return symbol.upper().replace("USD", "")


def _invalid_news_symbol(raw: str) -> JSONResponse:
    """Structured INVALID_INPUT for a malformed commodity symbol (invariant #3)."""
    return make_error_response(
        ErrorCode.INVALID_INPUT,
        message=f"Invalid commodity symbol for news: {raw[:32]!r}",
        user_message="That symbol isn't valid.",
        details={"symbol": raw[:32]},
    )


def _commodity_news_key(base: str) -> Optional[str]:
    """The cache key of a commodity's news — its pair (`GC` → `GCUSD`), shared with the
    Updates timeline — or None for a root with no news proxies (no feed at all)."""
    from app.services.news_cache_service import _commodity_news_proxies

    pair = f"{base}USD"
    return pair if _commodity_news_proxies(pair) else None


def _uncovered_news_commodity(base: str) -> JSONResponse:
    """A root with no news feed is refused with a typed 404, never answered with another
    feed's news (an empty proxy list used to send `news/stock` with no symbols: AAPL)."""
    return make_error_response(
        ErrorCode.TICKER_NOT_FOUND,
        status_code=404,
        message=f"No news feed for commodity {base[:16]!r}",
        user_message="We don't have news for this commodity.",
        details={"symbol": base[:16], "step": "commodity_news"},
    )


# ── News endpoints MUST come before /{symbol} to avoid route conflict ──


@router.get("/{symbol}/news", response_model=TickerNewsFeedResponse)
async def get_commodity_news(
    symbol: str,
    limit: int = Query(50, ge=1, le=50),
    # Annotated, so a direct call (a test, another handler) gets a real 0, never the
    # `Query(...)` marker object; FastAPI still enforces 0..MAX_NEWS_OFFSET.
    offset: Annotated[int, Query(ge=0, le=MAX_NEWS_OFFSET)] = 0,
    _history: None = NewsHistoryRateLimit,
):
    """
    Get news for a commodity using ETF/stock proxy tickers.

    FMP has no commodity-specific news, so we fetch news for related
    ETFs and mining/energy stocks (e.g., Gold → GLD, IAU, NEM).
    """
    from app.services.news_cache_service import get_news_cache_service, news_outage

    base = _normalize_commodity_symbol(symbol)
    if not _COMMODITY_SYMBOL_RE.match(base):
        return _invalid_news_symbol(symbol)
    # Refuse a withdrawn screen here too. Every other commodity route runs
    # `_raise_if_withdrawn`; this one did not, so `GET /commodities/KC/news` answered 200
    # with real coffee-adjacent equity news (SBUX, JO) for a screen the app refuses to open.
    # Same contractual code, so the client renders the same permanent "not covered" state
    # rather than a retry.
    from app.services.commodity_service import _raise_if_withdrawn

    try:
        _raise_if_withdrawn(base)
    except Exception as e:
        if (resp := upstream_error_response(e, ticker=base, step="commodity_news")) is not None:
            return resp
        raise
    cache_key = _commodity_news_key(base)
    if cache_key is None:
        return _uncovered_news_commodity(base)

    try:
        service = get_news_cache_service()
        # The PAIR key (`GCUSD`), the one the Updates timeline and the insight sweeper write
        # for a starred commodity — through the same proxy map (`news_source`). It used to be
        # `COMMODITY_GC`: the same proxy stories cached, and paid for, twice.
        feed = await service.get_ticker_news(cache_key, limit, offset=offset)
    except Exception as e:
        # Typed body, never a bare 500 (invariant #3); the helper logs.
        return news_error_response(e, ticker=base, step="commodity_news")

    # An outage with nothing stored must not read as "no news" (as on the stock route).
    # A withdrawn commodity never gets here: it was refused above, with no retry to offer.
    outage = news_outage(feed, cache_key)
    if outage is not None:
        logger.warning("Commodity news for %s: %s", base, outage)
        return error_response_from_exception(outage, ticker=base, step="commodity_news")
    return news_feed_from_payload(feed, ticker=cache_key)


@router.post("/{symbol}/news/enrich", response_model=EnrichNewsResponse)
async def enrich_commodity_news(
    symbol: str,
    body: Dict[str, Any],
    # Throttled: an unauthenticated caller could otherwise trigger up to
    # MAX_ENRICH_ARTICLE_IDS paid Gemini enrichments per request, unbounded.
    # Per-install for guests (X-Guest-Id); mirrors updates.py's enrich route.
    _rate: None = NewsEnrichRateLimit,
):
    """
    AI-enrich specific commodity news articles on demand.

    Body: { "article_ids": ["uuid1", "uuid2", ...] }
    """
    from app.services.news_cache_service import get_news_cache_service

    base = _normalize_commodity_symbol(symbol)
    if not _COMMODITY_SYMBOL_RE.match(base):
        return _invalid_news_symbol(symbol)
    cache_key = _commodity_news_key(base)
    if cache_key is None:
        return _uncovered_news_commodity(base)

    raw_ids = body.get("article_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message="article_ids is required (non-empty list)",
            user_message="No articles were requested.",
            details={"symbol": cache_key},
        )

    ids = sanitize_article_ids(raw_ids)
    if not ids:
        # Every id was a client-side placeholder — nothing is enrichable yet.
        return EnrichNewsResponse(ticker=cache_key, articles=[])
    if len(ids) > MAX_ENRICH_ARTICLE_IDS:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message=f"Too many article_ids: {len(ids)} (max {MAX_ENRICH_ARTICLE_IDS})",
            user_message="Too many articles requested at once.",
            details={"symbol": cache_key, "count": len(ids)},
        )

    try:
        service = get_news_cache_service()
        enriched = await service.enrich_articles(cache_key, ids)
    except Exception as e:
        logger.error(
            f"Commodity news enrichment failed for {base} ({len(ids)} ids): "
            f"{type(e).__name__}: {e}",
            exc_info=True,
        )
        return error_response_from_exception(
            e, ticker=base, step="commodity_news_enrich"
        )

    return EnrichNewsResponse(
        ticker=cache_key, articles=news_articles_from_rows(enriched)
    )


# ── Main detail endpoint (catch-all /{symbol} MUST be last) ──


@router.get("/{symbol}/chart/history", response_model=ChartHistoryResponse)
async def get_commodity_chart_history(
    symbol: str,
    interval: str = Query(..., pattern=FMP_HISTORY_INTERVAL_PATTERN),
    before: str = Query(..., max_length=BEFORE_MAX_LENGTH),
    limit: Optional[int] = Query(None, ge=1, le=MAX_PAGE_LIMIT),
    _fanout: None = MarketFanoutRateLimit,
):
    """Older bars for the commodity chart: the ETF ref (regular session) or, for CL/NG,
    FRED's daily spot — which has no intraday, so an intraday page answers
    ``bars: [], has_more: false``. Contract: `GET /stocks/{ticker}/chart/history`."""
    root = symbol.upper().strip()
    if len(root) > 3 and root.endswith("USD"):
        root = root[:-3]
    if not _COMMODITY_SYMBOL_RE.match(root):
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            status_code=422,
            message=f"Invalid commodity symbol for chart history: {symbol[:32]!r}",
            user_message="That symbol isn't valid.",
            details={"symbol": symbol[:32]},
        )
    return await chart_history_response(
        ASSET_COMMODITY, root, interval=interval, before=before, limit=limit
    )


@router.get("/{symbol}/chart", response_model=ChartPricesResponse)
async def get_commodity_chart(
    symbol: str,
    chart_range: str = Query("3M", alias="range", pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$"),
    interval: Optional[str] = Query(None, alias="interval", pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$"),
):
    """One range's chart bars alone (see `GET /etfs/{symbol}/chart`) — the SAME symbol
    mapping and builder as `GET /commodities/{symbol}` (the ETF ref's regular session, or
    FRED's daily spot, which has no intraday and answers ``prices: []`` on 1D/1W)."""
    symbol = symbol.upper().strip()
    if len(symbol) > 3 and symbol.endswith("USD"):
        symbol = symbol[:-3]
    if not _COMMODITY_SYMBOL_RE.match(symbol):
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            status_code=422,
            message=f"Invalid commodity symbol for chart: {symbol[:32]!r}",
            user_message="That symbol isn't valid.",
            details={"symbol": symbol[:32]},
        )
    try:
        return await get_commodity_service().get_commodity_chart(
            symbol, chart_range=chart_range, interval=interval
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Commodity chart failed for %s %s %s: %s: %s",
            symbol, chart_range, interval, type(e).__name__, e, exc_info=True,
        )
        if (resp := upstream_error_response(e, ticker=symbol, step="commodity_chart")) is not None:
            return resp
        return make_error_response(
            ErrorCode.FMP_UNAVAILABLE,
            message=f"{type(e).__name__} building the {chart_range} commodity chart",
            details={"ticker": symbol, "step": "commodity_chart", "range": chart_range},
        )


@router.get("/{symbol}/extended-hours", response_model=ExtendedHoursResponse)
async def get_commodity_extended_hours(
    symbol: str,
    interval: str = Query("5min", pattern="^(1min|5min|15min|30min|1hour)$"),
):
    """Pre-market / after-hours of the listed fund a metal screen shows (GC → GLD, SI →
    SLV, PL → PPLT, PA → PALL). A FRED daily series (CL, NG), a withdrawn root and an
    unprofiled symbol answer empty without a read. ``symbol`` in the answer is the fund."""
    symbol = symbol.upper().strip()
    if len(symbol) > 3 and symbol.endswith("USD"):
        symbol = symbol[:-3]
    if not _COMMODITY_SYMBOL_RE.match(symbol):
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            status_code=422,
            message=f"Invalid commodity symbol for extended hours: {symbol[:32]!r}",
            user_message="That symbol isn't valid.",
            details={"symbol": symbol[:32]},
        )
    fund = etf_ref_for(symbol)
    if fund is None:
        return empty_extended_hours(symbol, interval)
    try:
        return await get_extended_hours_service().get(fund, interval=interval, stored_type="etf")
    except HTTPException:
        raise
    except Exception as e:
        if (resp := upstream_error_response(e, ticker=symbol, step="commodity_extended_hours")) is not None:
            logger.warning(
                "Commodity extended hours failed for %s (fund %s, upstream): %s: %s",
                symbol, fund, type(e).__name__, e,
            )
            return resp
        logger.error(
            "Commodity extended hours failed for %s (fund %s, unexpected): %s: %s",
            symbol, fund, type(e).__name__, e, exc_info=True,
        )
        return error_response_from_exception(e, ticker=symbol, step="commodity_extended_hours")


@router.get("/{symbol}/core", response_model=CommodityCoreResponse)
async def get_commodity_core(
    symbol: str,
    chart_range: str = Query("3M", alias="range", pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$"),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
):
    """FIRST-PAINT slice — the price header, plus the chart when it is already cached.

    Additive and zero blast radius: `/{{symbol}}` and the full detail response are
    untouched. The client fires this in PARALLEL with the full detail and paints whichever
    lands first, so the screen stops shimmering in ~0.3s. Same shape as
    `GET /stocks/{{ticker}}/overview/core`.

    NOT the same thing as `/quote`: that one is a PROJECTION of the full build and is
    therefore exactly as slow on a cold cache. This one is assembled from the cheap
    sections only and never pulls the daily history.
    """
    try:
        service = get_commodity_service()
        return await service.get_commodity_core(
            symbol, chart_range=chart_range, interval=interval
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Commodity core failed for %s: %s: %s", symbol, type(e).__name__, e,
            exc_info=True,
        )
        return error_response_from_exception(e, ticker=symbol, step="commodity_core")


@router.get("/{symbol}/quote", response_model=CommodityQuoteResponse)
async def get_commodity_quote(
    symbol: str,
    chart_range: Optional[str] = Query(
        None,
        alias="range",
        pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$",
    ),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
):
    """Light refresh slice — price, market status, key stats, related, optional chart.

    Exists because the iOS 30-second loop and every range-pill tap were re-requesting the
    ~10 KB monolith to move a price and a chart. Same fast-core pattern as
    `GET /stocks/{ticker}/overview/core`.

    Declared ABOVE the catch-all `/{symbol}` — FastAPI matches in declaration order, so
    below it this would be swallowed as `symbol="{sym}/quote"`. Same reason the two news
    routes sit above it.

    Omit `range` to skip chart work entirely: on a daily chart a 30s refresh cannot move
    a bar, so the loop asks for bars only when the chart is intraday.
    """
    symbol = symbol.upper().strip()
    if len(symbol) > 3 and symbol.endswith("USD"):
        symbol = symbol[:-3]

    try:
        service = get_commodity_service()
        return await service.get_commodity_quote(
            symbol, chart_range=chart_range, interval=interval
        )
    except Exception as e:
        logger.error(
            "Commodity quote failed for %s: %s: %s", symbol, type(e).__name__, e,
            exc_info=True,
        )
        # `error_response_from_exception` RETURNS a JSONResponse and takes no
        # `resource=` kwarg — so this raised TypeError from inside the handler and
        # every failure on this route became an untyped 500 with no error body.
        # The two sibling routes in this file already do it correctly.
        return error_response_from_exception(e, ticker=symbol, step="commodity_quote")


@router.get("/{symbol}", response_model=CommodityDetailResponse)
async def get_commodity_detail(
    symbol: str,
    chart_range: str = Query(
        "3M",
        alias="range",
        pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$",
    ),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
):
    """
    Get comprehensive commodity detail data.

    Returns price, chart data, key statistics, performance, and news.
    Supports symbols like GC (Gold), SI (Silver), CL (Crude Oil), NG (Natural Gas).
    """
    # Trailing-only strip. A GLOBAL replace is the bug the crypto endpoint was already
    # fixed for — it turns USDT into T and USDC into C. Harmless for today's two-letter
    # futures roots, but this ran BEFORE commodity_service's own careful trailing-only
    # version, so that guard was operating on already-mangled input and could never fire.
    symbol = symbol.upper().strip()
    if len(symbol) > 3 and symbol.endswith("USD"):
        symbol = symbol[:-3]

    try:
        service = get_commodity_service()
        result = await service.get_commodity_detail(
            symbol, chart_range=chart_range, interval=interval
        )
        return result

    except HTTPException:
        raise
    except Exception as e:
        # Typed structured error (invariant #3) — surfaces FMP rate-limits as an
        # actionable message + retry instead of a generic "Server error".
        logger.error(f"Commodity detail failed for {symbol}: {type(e).__name__}: {e}", exc_info=True)
        return error_response_from_exception(e, ticker=symbol, step="commodity_detail")
