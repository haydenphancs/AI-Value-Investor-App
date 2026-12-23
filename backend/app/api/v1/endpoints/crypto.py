"""
Crypto Endpoints — Aggregated data for the CryptoDetailView screen.

Frontend: GET /crypto/fear-greed
          GET /crypto/{symbol}?range=3M&interval=daily
          GET /crypto/{symbol}/news?limit=50
          POST /crypto/{symbol}/news/enrich
          GET /crypto/{symbol}/sentiment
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
    CRYPTO_HISTORY_INTERVAL_PATTERN,
    chart_history_response,
)
from app.schemas.chart_history import ChartHistoryResponse, ChartPricesResponse
from app.services.price_history_service import ASSET_CRYPTO, MAX_PAGE_LIMIT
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
from app.services.crypto_service import get_crypto_service
from app.schemas.crypto import CryptoCoreResponse, CryptoDetailResponse
from app.schemas.news import (
    MAX_ENRICH_ARTICLE_IDS,
    MAX_NEWS_OFFSET,
    EnrichNewsResponse,
    TickerNewsFeedResponse,
    news_articles_from_rows,
    news_feed_from_payload,
    sanitize_article_ids,
)
from app.schemas.technical_analysis import (
    TechnicalAnalysisResponse,
    TechnicalAnalysisDetailResponse,
)
from app.services.technical_analysis_service import get_technical_analysis_service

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


# Crypto bases are short alphanumerics (BTC, ETH, 1INCH, USDT). Anything else
# is malformed input — reject it here rather than building a `{symbol}USD` pair
# out of it and asking FMP.
_CRYPTO_SYMBOL_RE = re.compile(r"^[A-Z0-9.\-]{1,15}$")


def _normalize_crypto_symbol(symbol: str) -> str:
    """Uppercase and strip a TRAILING 'USD' pair suffix (BTCUSD -> BTC).

    A global ``.replace("USD", "")`` corrupts stablecoin tickers that merely CONTAIN
    'USD' — USDT -> 'T', USDC -> 'C', USDP -> 'P' — then the ``{symbol}USD`` pair
    rebuild fetches an entirely different coin (USDT -> TUSD/TrueUSD), shipping
    wrong-asset price/stats on the Overview. Only the trailing pair suffix is a
    quote-currency marker, so strip just that and leave 'USD'-containing bases intact.
    """
    s = symbol.upper()
    if s.endswith("USD") and len(s) > 3:
        s = s[:-3]
    return s


# ── Fear & Greed Index (must be before /{symbol} to avoid route conflict) ──


@router.get("/fear-greed")
async def get_crypto_fear_greed():
    """
    Get Crypto Fear & Greed Index from Alternative.me.

    Returns current value, 7D/30D averages, and 30-day history.
    """
    from app.integrations.alternative_me import (
        FearGreedUnavailableException,
        get_fear_greed_index,
        compute_fear_greed_summary,
    )

    try:
        entries = await get_fear_greed_index(limit=30)
        return compute_fear_greed_summary(entries)
    except FearGreedUnavailableException as e:
        # No reading — 502 so iOS hides the gauge. Never a fabricated 50 / "Neutral".
        logger.warning("Fear & Greed Index unavailable: %s", e)
        raise HTTPException(status_code=502, detail="Fear & Greed Index unavailable")
    except Exception as e:
        logger.error(f"Fear & Greed Index failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=502, detail="Fear & Greed Index unavailable"
        )


# ── Crypto Detail ────────────────────────────────────────────────


def _invalid_chart_symbol(raw: str) -> JSONResponse:
    """Structured 422 INVALID_INPUT for a malformed crypto symbol on a chart route."""
    return make_error_response(
        ErrorCode.INVALID_INPUT,
        status_code=422,
        message=f"Invalid crypto symbol for chart: {raw[:32]!r}",
        user_message="That symbol isn't valid.",
        details={"symbol": raw[:32]},
    )


@router.get("/{symbol}/chart", response_model=ChartPricesResponse)
async def get_crypto_chart(
    symbol: str,
    chart_range: str = Query("3M", alias="range", pattern="^(1D|1W|3M|6M|1Y|2Y|5Y|ALL)$"),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
):
    """One range's chart bars alone — what a range tap needs, without the whole detail.

    ``{symbol, prices}``, oldest first, with the indicator warm-up in front of the visible
    window; the SAME builder and series as `GET /crypto/{symbol}` (`crypto_chart_rows`).
    Accepts 2Y (CoinGecko Basic's 2-year cap), which `/stocks/{ticker}/chart` refuses.
    """
    raw_symbol = symbol
    symbol = _normalize_crypto_symbol(symbol)
    if not _CRYPTO_SYMBOL_RE.match(symbol):
        return _invalid_chart_symbol(raw_symbol)
    try:
        return await get_crypto_service().get_crypto_chart(
            symbol, chart_range=chart_range, interval=interval
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Crypto chart failed for %s %s %s: %s: %s",
            symbol, chart_range, interval, type(e).__name__, e, exc_info=True,
        )
        if (resp := upstream_error_response(e, ticker=symbol, step="crypto_chart")) is not None:
            return resp
        return make_error_response(
            ErrorCode.COINGECKO_UNAVAILABLE,
            message=f"{type(e).__name__} building the {chart_range} crypto chart",
            details={"ticker": symbol, "step": "crypto_chart", "range": chart_range},
        )


@router.get("/{symbol}/chart/history", response_model=ChartHistoryResponse)
async def get_crypto_chart_history(
    symbol: str,
    interval: str = Query(..., pattern=CRYPTO_HISTORY_INTERVAL_PATTERN),
    before: str = Query(..., max_length=BEFORE_MAX_LENGTH),
    limit: Optional[int] = Query(None, ge=1, le=MAX_PAGE_LIMIT),
    _fanout: None = MarketFanoutRateLimit,
):
    """Older bars for the crypto chart, from CoinGecko: daily / weekly / monthly back to
    the plan's history cap, hourly back to CoinGecko's 90-day hourly ceiling. Contract:
    `GET /stocks/{ticker}/chart/history`."""
    raw_symbol = symbol
    symbol = _normalize_crypto_symbol(symbol)
    if not _CRYPTO_SYMBOL_RE.match(symbol):
        return _invalid_chart_symbol(raw_symbol)
    return await chart_history_response(
        ASSET_CRYPTO, symbol, interval=interval, before=before, limit=limit
    )


@router.get("/{symbol}/core", response_model=CryptoCoreResponse)
async def get_crypto_core(
    symbol: str,
    chart_range: str = Query("3M", alias="range", pattern="^(1D|1W|3M|6M|1Y|2Y|5Y|ALL)$"),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
):
    """FIRST-PAINT slice — the price header. `chart_data` is always empty here: crypto has no cached chart section to
    serve bars from, and pulling its 15-year history is what core exists to skip.

    Additive and zero blast radius: `/{{symbol}}` and the full detail response are
    untouched. The client fires this in PARALLEL with the full detail and paints whichever
    lands first, so the screen stops shimmering in ~0.3s. Same shape as
    `GET /stocks/{{ticker}}/overview/core`.

    NOT the same thing as `/quote`: that one is a PROJECTION of the full build and is
    therefore exactly as slow on a cold cache. This one is assembled from the cheap
    sections only and never pulls the daily history.
    """
    symbol = _normalize_crypto_symbol(symbol)
    try:
        service = get_crypto_service()
        return await service.get_crypto_core(
            symbol, chart_range=chart_range, interval=interval
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Crypto core failed for %s: %s: %s", symbol, type(e).__name__, e,
            exc_info=True,
        )
        return error_response_from_exception(e, ticker=symbol, step="crypto_core")


@router.get("/{symbol}", response_model=CryptoDetailResponse)
async def get_crypto_detail(
    symbol: str,
    chart_range: str = Query(
        "3M",
        alias="range",
        pattern="^(1D|1W|3M|6M|1Y|2Y|5Y|ALL)$",
    ),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
):
    """
    Get comprehensive crypto detail data.

    Returns everything the CryptoDetailView needs:
    - Real-time quote (price, change, %)
    - Chart data for the selected range
    - Key statistics (3 groups)
    - Performance periods (7D to 3Y)
    - AI-enhanced snapshots (origin, tokenomics, catalysts, risks)
    - Static crypto profile
    - Related cryptocurrencies with prices
    - News articles
    """
    symbol = _normalize_crypto_symbol(symbol)

    try:
        service = get_crypto_service()
        result = await service.get_crypto_detail(
            symbol, chart_range=chart_range, interval=interval
        )
        return result

    except HTTPException:
        raise
    except Exception as e:
        # Typed structured error (invariant #3) — surfaces FMP/CoinGecko rate-limits
        # as an actionable message + retry instead of a generic "Server error".
        logger.error(f"Crypto detail failed for {symbol}: {type(e).__name__}: {e}", exc_info=True)
        return error_response_from_exception(e, ticker=symbol, step="crypto_detail")


# ── Crypto News (cache-aside + lazy enrichment) ──────────────────


def _invalid_news_symbol(raw: str) -> JSONResponse:
    """Structured INVALID_INPUT for a malformed crypto symbol (invariant #3)."""
    return make_error_response(
        ErrorCode.INVALID_INPUT,
        message=f"Invalid crypto symbol for news: {raw[:32]!r}",
        user_message="That symbol isn't valid.",
        details={"symbol": raw[:32]},
    )


@router.get("/{symbol}/news", response_model=TickerNewsFeedResponse)
async def get_crypto_news(
    symbol: str,
    limit: int = Query(50, ge=1, le=50),
    # Annotated, so a direct call (a test, another handler) gets a real 0, never the
    # `Query(...)` marker object; FastAPI still enforces 0..MAX_NEWS_OFFSET.
    offset: Annotated[int, Query(ge=0, le=MAX_NEWS_OFFSET)] = 0,
    _history: None = NewsHistoryRateLimit,
):
    """
    Get news for a crypto symbol (raw + any previously enriched).

    Reuses NewsCacheService with FMP symbol format (e.g. BTCUSD).
    AI enrichment is NOT automatic — use POST /{symbol}/news/enrich.
    """
    from app.services.news_cache_service import get_news_cache_service, news_outage

    raw_symbol = symbol
    symbol = _normalize_crypto_symbol(symbol)
    if not _CRYPTO_SYMBOL_RE.match(symbol):
        return _invalid_news_symbol(raw_symbol)
    fmp_symbol = f"{symbol}USD"

    try:
        service = get_news_cache_service()
        feed = await service.get_ticker_news(fmp_symbol, limit, is_crypto=True, offset=offset)
    except Exception as e:
        # Typed body, never a bare 500 (invariant #3); the helper logs.
        return news_error_response(e, ticker=symbol, step="crypto_news")

    # An outage with nothing stored must not read as "no news" (as on the stock route).
    # The BARE coin: a pair can spell a withdrawn futures code (CC + USD), which `news_outage` skips.
    outage = news_outage(feed, symbol)
    if outage is not None:
        logger.warning("Crypto news for %s: %s", symbol, outage)
        return error_response_from_exception(outage, ticker=symbol, step="crypto_news")
    return news_feed_from_payload(feed, ticker=fmp_symbol)


@router.post("/{symbol}/news/enrich", response_model=EnrichNewsResponse)
async def enrich_crypto_news(
    symbol: str,
    body: Dict[str, Any],
    # Throttled: an unauthenticated caller could otherwise trigger up to
    # MAX_ENRICH_ARTICLE_IDS paid Gemini enrichments per request, unbounded.
    # Per-install for guests (X-Guest-Id); mirrors updates.py's enrich route.
    _rate: None = NewsEnrichRateLimit,
):
    """
    AI-enrich specific crypto news articles on demand.

    Body: { "article_ids": ["uuid1", "uuid2", ...] }
    """
    from app.services.news_cache_service import get_news_cache_service

    raw_symbol = symbol
    symbol = _normalize_crypto_symbol(symbol)
    if not _CRYPTO_SYMBOL_RE.match(symbol):
        return _invalid_news_symbol(raw_symbol)
    fmp_symbol = f"{symbol}USD"

    raw_ids = body.get("article_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message="article_ids is required (non-empty list)",
            user_message="No articles were requested.",
            details={"symbol": fmp_symbol},
        )

    ids = sanitize_article_ids(raw_ids)
    if not ids:
        # Every id was a client-side placeholder — nothing is enrichable yet.
        return EnrichNewsResponse(ticker=fmp_symbol, articles=[])
    if len(ids) > MAX_ENRICH_ARTICLE_IDS:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message=f"Too many article_ids: {len(ids)} (max {MAX_ENRICH_ARTICLE_IDS})",
            user_message="Too many articles requested at once.",
            details={"symbol": fmp_symbol, "count": len(ids)},
        )

    try:
        service = get_news_cache_service()
        enriched = await service.enrich_articles(fmp_symbol, ids)
    except Exception as e:
        logger.error(
            f"Crypto news enrichment failed for {fmp_symbol} ({len(ids)} ids): "
            f"{type(e).__name__}: {e}",
            exc_info=True,
        )
        return error_response_from_exception(
            e, ticker=fmp_symbol, step="crypto_news_enrich"
        )

    return EnrichNewsResponse(
        ticker=fmp_symbol, articles=news_articles_from_rows(enriched)
    )


# ── Crypto Sentiment (reuses stock sentiment service) ────────────


@router.get("/{symbol}/sentiment")
async def get_crypto_sentiment(symbol: str):
    """
    Get sentiment analysis for a crypto symbol.

    Reuses the stock sentiment service which aggregates:
    - News sentiment (keyword classifier on FMP news)
    - Social mentions (ApeWisdom Reddit tracking)
    - Price momentum (FMP quote)

    Uses BTCUSD format for FMP (news + price). ApeWisdom social data
    may not be available (service auto-handles with adaptive weighting).
    """
    from app.services.sentiment_service import get_sentiment_service

    symbol = _normalize_crypto_symbol(symbol)
    fmp_symbol = f"{symbol}USD"

    try:
        service = get_sentiment_service()
        return await service.get_sentiment(fmp_symbol, social_ticker=symbol, is_crypto=True)
    except Exception as e:
        logger.error(f"Crypto sentiment failed for {symbol}: {e}", exc_info=True)
        raise HTTPException(
            status_code=500, detail="Crypto sentiment service unavailable"
        )


# ── Crypto Technical Analysis ──────────────────────────────────────


@router.get(
    "/{symbol}/technical-analysis",
    response_model=TechnicalAnalysisResponse,
)
async def get_crypto_technical_analysis(symbol: str):
    """
    Get technical analysis gauge data for a crypto symbol.

    Computes the indicators the price source can actually support on daily and
    weekly timeframes, producing a 0-1 gauge value and overall signal, and reports
    how many were computed in `total_indicators`. CoinGecko's crypto history has no
    intraday high/low, so five of the eight oscillators are omitted rather than
    fabricated — see technical_analysis_service._compute_timeframe_signal.
    Uses W-SUN weekly resampling (crypto trades 24/7).
    """
    symbol = _normalize_crypto_symbol(symbol)
    fmp_symbol = f"{symbol}USD"

    try:
        service = get_technical_analysis_service()
        return await service.get_analysis(fmp_symbol)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Crypto technical analysis failed for %s: %s: %s", symbol,
            type(e).__name__, e, exc_info=True,
        )
        # Was a bare HTTPException(500) — a generic "Something went wrong" that
        # discarded the typed exception. Crypto history now comes from CoinGecko, so
        # a rate limit or outage arrives as CoinGeckoRateLimitException /
        # CoinGeckoUnavailableException; only this mapper turns those into the
        # COINGECKO_* error codes with a retry_later action that iOS can act on.
        return error_response_from_exception(e, ticker=symbol, step="crypto_technical_analysis")


@router.get(
    "/{symbol}/technical-analysis/detail",
    response_model=TechnicalAnalysisDetailResponse,
)
async def get_crypto_technical_analysis_detail(symbol: str):
    """
    Get detailed technical analysis breakdown for a crypto symbol.

    Returns individual indicator values and signals, pivot points,
    volume analysis, Fibonacci retracement, and support/resistance levels.
    """
    symbol = _normalize_crypto_symbol(symbol)
    fmp_symbol = f"{symbol}USD"

    try:
        service = get_technical_analysis_service()
        return await service.get_analysis_detail(fmp_symbol)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Crypto TA detail failed for %s: %s: %s", symbol,
            type(e).__name__, e, exc_info=True,
        )
        # Same reasoning as the gauge route above: preserve the typed CoinGecko
        # failure instead of collapsing it to a bare 500.
        return error_response_from_exception(e, ticker=symbol, step="crypto_technical_detail")
