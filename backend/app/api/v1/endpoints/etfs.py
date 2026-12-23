"""
ETF Endpoints — Aggregated data for the ETFDetailView screen.

Frontend: GET /api/v1/etfs/{symbol}?range=3M&interval=daily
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
from app.services.price_history_service import ASSET_ETF, MAX_PAGE_LIMIT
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
from app.services.etf_service import get_etf_service
from app.schemas.extended_hours import ExtendedHoursResponse
from app.services.extended_hours_service import get_extended_hours_service
from app.schemas.etf import (
    ETFCoreResponse,
    ETFDetailResponse,
    ETFDividendHistoryResponse,
    ETFHoldingsRiskResponse,
    ETFProfileResponse,
    ETFQuoteResponse,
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
# and this file alone has 8 routes — the failure mode is silent (a 200 with real prices)
# and nothing downstream would notice.
router = APIRouter(dependencies=[Depends(get_current_user_id), MarketRateLimit])

# ETF tickers are ordinary NMS symbols (SPY, QQQ, ARKK). Same shape as stocks.
_ETF_SYMBOL_RE = re.compile(r"^[A-Z0-9.\-]{1,15}$")


def _invalid_news_symbol(raw: str) -> JSONResponse:
    """Structured INVALID_INPUT for a malformed news symbol (invariant #3)."""
    return make_error_response(
        ErrorCode.INVALID_INPUT,
        message=f"Invalid ETF symbol for news: {raw[:32]!r}",
        user_message="That symbol isn't valid.",
        details={"symbol": raw[:32]},
    )


@router.get("/{symbol}/chart/history", response_model=ChartHistoryResponse)
async def get_etf_chart_history(
    symbol: str,
    interval: str = Query(..., pattern=FMP_HISTORY_INTERVAL_PATTERN),
    before: str = Query(..., max_length=BEFORE_MAX_LENGTH),
    limit: Optional[int] = Query(None, ge=1, le=MAX_PAGE_LIMIT),
    _fanout: None = MarketFanoutRateLimit,
):
    """Older bars for the chart a user is panning back through — strictly older than
    the EXCLUSIVE ``before`` cursor, oldest first. Regular session only, like the ETF's
    own range charts. Contract: `GET /stocks/{ticker}/chart/history`."""
    symbol = symbol.upper().strip()
    if not _ETF_SYMBOL_RE.match(symbol):
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            status_code=422,
            message=f"Invalid ETF symbol for chart history: {symbol[:32]!r}",
            user_message="That symbol isn't valid.",
            details={"symbol": symbol[:32]},
        )
    return await chart_history_response(
        ASSET_ETF, symbol, interval=interval, before=before, limit=limit
    )


@router.get("/{symbol}/chart", response_model=ChartPricesResponse)
async def get_etf_chart(
    symbol: str,
    chart_range: str = Query("3M", alias="range", pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$"),
    interval: Optional[str] = Query(None, alias="interval", pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$"),
):
    """One range's chart bars alone — what a range tap or a 3M+ first paint needs.

    ``{symbol, prices}``, oldest first, with the indicator warm-up in front of the
    visible window; the SAME builder as `GET /etfs/{symbol}` (`_get_chart`). `/core`
    carries no 3M+ bars and `/quote` is a projection of the full build (2-5 s cold), so
    without this a screen opening on a remembered 3M+ waited for the whole detail.
    """
    symbol = symbol.upper().strip()
    if not _ETF_SYMBOL_RE.match(symbol):
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            status_code=422,
            message=f"Invalid ETF symbol for chart: {symbol[:32]!r}",
            user_message="That symbol isn't valid.",
            details={"symbol": symbol[:32]},
        )
    try:
        return await get_etf_service().get_etf_chart(
            symbol, chart_range=chart_range, interval=interval
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "ETF chart failed for %s %s %s: %s: %s",
            symbol, chart_range, interval, type(e).__name__, e, exc_info=True,
        )
        if (resp := upstream_error_response(e, ticker=symbol, step="etf_chart")) is not None:
            return resp
        return make_error_response(
            ErrorCode.FMP_UNAVAILABLE,
            message=f"{type(e).__name__} building the {chart_range} ETF chart",
            details={"ticker": symbol, "step": "etf_chart", "range": chart_range},
        )


@router.get("/{symbol}/extended-hours", response_model=ExtendedHoursResponse)
async def get_etf_extended_hours(
    symbol: str,
    interval: str = Query("5min", pattern="^(1min|5min|15min|30min|1hour)$"),
):
    """Pre-market / after-hours for the ETF header's second line and 1D gray tail — see
    `GET /stocks/{ticker}/extended-hours`. A failed FMP read is a typed error body."""
    symbol = symbol.upper().strip()
    if not _ETF_SYMBOL_RE.match(symbol):
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            status_code=422,
            message=f"Invalid ETF symbol for extended hours: {symbol[:32]!r}",
            user_message="That symbol isn't valid.",
            details={"symbol": symbol[:32]},
        )
    try:
        return await get_extended_hours_service().get(symbol, interval=interval, stored_type="etf")
    except HTTPException:
        raise
    except Exception as e:
        if (resp := upstream_error_response(e, ticker=symbol, step="etf_extended_hours")) is not None:
            logger.warning(
                "ETF extended hours failed for %s (upstream): %s: %s",
                symbol, type(e).__name__, e,
            )
            return resp
        logger.error(
            "ETF extended hours failed for %s (unexpected): %s: %s",
            symbol, type(e).__name__, e, exc_info=True,
        )
        return error_response_from_exception(e, ticker=symbol, step="etf_extended_hours")


@router.get("/{symbol}/core", response_model=ETFCoreResponse)
async def get_etf_core(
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
    symbol = symbol.upper().strip()
    try:
        service = get_etf_service()
        return await service.get_etf_core(
            symbol, chart_range=chart_range, interval=interval
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "ETF core failed for %s: %s: %s", symbol, type(e).__name__, e, exc_info=True
        )
        return error_response_from_exception(e, ticker=symbol, step="etf_core")


@router.get("/{symbol}/quote", response_model=ETFQuoteResponse)
async def get_etf_quote(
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
    """Light refresh slice — price, market status, key stats, related, optional chart.

    Exists because the iOS 30-second loop and every range-pill tap were re-requesting the
    ~10 KB monolith to move a price and a chart. Same fast-core pattern as
    `GET /commodities/{symbol}/quote` and `GET /stocks/{ticker}/overview/core`.

    Declared ABOVE the catch-all `/{symbol}` to match the commodity router, so the two
    files read the same way — the sub-path routes here are unambiguous either way, since a
    path parameter never spans a `/`.

    Omit `range` to skip chart work entirely: on a daily chart a 30-second refresh cannot
    move a bar, so the loop asks for bars only when the chart is intraday.
    """
    symbol = symbol.upper().strip()
    try:
        service = get_etf_service()
        return await service.get_etf_quote(
            symbol, chart_range=chart_range, interval=interval
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "ETF quote failed for %s: %s: %s", symbol, type(e).__name__, e, exc_info=True
        )
        return error_response_from_exception(e, ticker=symbol, step="etf_quote")


@router.get("/{symbol}", response_model=ETFDetailResponse)
async def get_etf_detail(
    symbol: str,
    chart_range: str = Query(
        "3M", alias="range", pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$"
    ),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
):
    """
    Get comprehensive ETF detail data.
    """
    symbol = symbol.upper()

    try:
        service = get_etf_service()
        result = await service.get_etf_detail(
            symbol, chart_range=chart_range, interval=interval
        )
        return result

    except HTTPException:
        raise
    except Exception as e:
        # Structured typed error (invariant #3) so an FMP rate-limit surfaces as
        # FMP_RATE_LIMITED with an actionable user_message + retry, not a generic
        # "Server error". iOS APIClient decodes the 5xx structured body into
        # businessError(code, message).
        logger.error(f"ETF detail failed for {symbol}: {type(e).__name__}: {e}", exc_info=True)
        return error_response_from_exception(e, ticker=symbol, step="etf_detail")


@router.get("/{symbol}/dividends", response_model=ETFDividendHistoryResponse)
async def get_etf_dividends(symbol: str):
    """
    Get full dividend payment history for an ETF.
    Returns up to 100 historical dividend payments.
    """
    symbol = symbol.upper()

    try:
        service = get_etf_service()
        result = await service.get_dividend_history(symbol)
        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"ETF dividend history failed for {symbol}: {e}", exc_info=True)
        raise HTTPException(
            status_code=502,
            detail=f"Dividend history unavailable for {symbol}",
        )


@router.get("/{symbol}/holdings-risk", response_model=ETFHoldingsRiskResponse)
async def get_etf_holdings_risk(symbol: str):
    """
    Get holdings & risk breakdown for an ETF.
    Returns asset allocation, top sectors, top holdings, and concentration analysis.
    """
    symbol = symbol.upper()

    try:
        service = get_etf_service()
        result = await service.get_holdings_risk(symbol)
        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"ETF holdings risk failed for {symbol}: {e}", exc_info=True)
        raise HTTPException(
            status_code=502,
            detail=f"Holdings & risk data unavailable for {symbol}",
        )


@router.get("/{symbol}/profile", response_model=ETFProfileResponse)
async def get_etf_profile(symbol: str):
    """
    Get ETF profile data: description, issuer, asset class, inception, domicile, index, website.
    """
    symbol = symbol.upper()

    try:
        service = get_etf_service()
        result = await service.get_profile(symbol)
        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"ETF profile failed for {symbol}: {e}", exc_info=True)
        raise HTTPException(
            status_code=502,
            detail=f"ETF profile unavailable for {symbol}",
        )


# ── ETF News (shared cache-aside + on-demand enrichment) ──────────
# ETFs use the SAME shared `ticker_news_cache` as stocks/indices/commodities
# (via news_cache_service), so an ETF's News tab and its Updates tab show the
# same articles + AI summaries, cross-user. This replaced the old path where
# ETF news was a direct FMP fetch baked into the detail payload — uncached and
# never AI-enriched. `news/stock` serves ETF tickers (SPY, QQQ) fine.


@router.get("/{symbol}/news", response_model=TickerNewsFeedResponse)
async def get_etf_news(
    symbol: str,
    limit: int = Query(50, ge=1, le=50),
    # Annotated, so a direct call (a test, another handler) gets a real 0, never the
    # `Query(...)` marker object; FastAPI still enforces 0..MAX_NEWS_OFFSET.
    offset: Annotated[int, Query(ge=0, le=MAX_NEWS_OFFSET)] = 0,
    _history: None = NewsHistoryRateLimit,
):
    """
    Get news for an ETF (raw + any previously enriched), from the shared cache.

    AI enrichment is NOT automatic — use POST /{symbol}/news/enrich.
    """
    from app.services.news_cache_service import get_news_cache_service, news_outage

    symbol = symbol.strip().upper()
    if not _ETF_SYMBOL_RE.match(symbol):
        return _invalid_news_symbol(symbol)

    try:
        service = get_news_cache_service()
        feed = await service.get_ticker_news(symbol, limit, offset=offset)
    except Exception as e:
        # Typed body, never a bare 500 (invariant #3); the helper logs.
        return news_error_response(e, ticker=symbol, step="etf_news")

    # An outage with nothing stored must not read as "no news" (as on the stock route).
    outage = news_outage(feed, symbol)
    if outage is not None:
        logger.warning("ETF news for %s: %s", symbol, outage)
        return error_response_from_exception(outage, ticker=symbol, step="etf_news")
    return news_feed_from_payload(feed, ticker=symbol)


@router.post("/{symbol}/news/enrich", response_model=EnrichNewsResponse)
async def enrich_etf_news(
    symbol: str,
    body: Dict[str, Any],
    # Throttled: an unauthenticated caller could otherwise trigger up to
    # MAX_ENRICH_ARTICLE_IDS paid Gemini enrichments per request, unbounded.
    # Per-install for guests (X-Guest-Id); mirrors updates.py's enrich route.
    _rate: None = NewsEnrichRateLimit,
):
    """
    AI-enrich specific ETF news articles on demand.

    Body: { "article_ids": ["uuid1", "uuid2", ...] }
    """
    from app.services.news_cache_service import get_news_cache_service

    symbol = symbol.strip().upper()
    if not _ETF_SYMBOL_RE.match(symbol):
        return _invalid_news_symbol(symbol)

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
            f"ETF news enrichment failed for {symbol} ({len(ids)} ids): "
            f"{type(e).__name__}: {e}",
            exc_info=True,
        )
        return error_response_from_exception(e, ticker=symbol, step="etf_news_enrich")

    return EnrichNewsResponse(ticker=symbol, articles=news_articles_from_rows(enriched))
