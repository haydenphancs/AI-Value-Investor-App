"""
Stock Endpoints — All data from FMP API (no local stocks table).
Frontend: GET /stocks/search, /stocks/{ticker}, /stocks/{ticker}/quote,
          /stocks/{ticker}/overview, /stocks/{ticker}/fundamentals,
          /stocks/{ticker}/chart, /stocks/{ticker}/financials-full,
          /stocks/{ticker}/news
"""

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import JSONResponse
from typing import Annotated, List, Dict, Any, Optional
from datetime import datetime
import asyncio
import logging
import math
import re

from app.core.client_app_version import (
    HEALTH_CHECK_EMPTY_CARD_GUARD_MIN_APP_VERSION,
    HEALTH_CHECK_PARTIAL_LABEL_MIN_APP_VERSION,
    SOC_EMPTY_CARD_GUARD_MIN_APP_VERSION,
    SOC_UNKNOWN_YIELDS_MIN_APP_VERSION,
    capture_client_app_version,
    client_app_version,
    client_is_at_least,
    client_is_older_than,
)
from app.integrations.coingecko import SYMBOL_TO_COINGECKO_ID
from app.services.crypto_names import CRYPTO_NAMES
from app.integrations.fmp import get_fmp_client, FMPClient, FMPException
from app.integrations.finra_short_interest import get_short_interest
from app.schemas.common import normalize_fmp_response, normalize_fmp_list, sanitize_non_finite
from app.api.error_response import (
    ErrorCode,
    classify_exception,
    error_body_from_exception,
    error_response_from_exception,
    make_error_response,
    upstream_error_response,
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
from app.schemas.stock import StockSearchResult
from app.services import search_name_index, stock_search_service
from app.services.stock_search_service import (  # noqa: F401 — re-exported, see search
    _CORP_ENTITY_RE,
    _dedupe_secondary_listings,
    _normalize_company_name,
    _secondary_base_symbol,
)
from app.schemas.stock_overview import StockOverviewResponse, StockOverviewCoreResponse
from app.schemas.chart_history import ChartHistoryResponse, ChartPricesResponse
from app.schemas.extended_hours import ExtendedHoursResponse
from app.services.extended_hours_service import get_extended_hours_service
from app.api.chart_history_http import (
    BEFORE_MAX_LENGTH,
    FMP_HISTORY_INTERVAL_PATTERN,
    chart_history_response,
)
from app.services.price_history_service import MAX_PAGE_LIMIT
from app.schemas.analyst import AnalystAnalysisResponse
from app.schemas.sentiment import SentimentAnalysisResponse
from app.schemas.technical_analysis import (
    TechnicalAnalysisResponse,
    TechnicalAnalysisDetailResponse,
)
from app.services.stock_overview_service import get_stock_overview_service
from app.services.valuation_snapshot_service import gate_caydex_estimate
from app.services.analyst_service import get_analyst_service
from app.services.company_shares_service import get_company_shares_service
from app.services.free_float import (
    company_count, counts_in_full, filed_count, filed_percentages, float_row_problem, newest_float_row,
    ownership_count, ownership_scale, read_float_row, same_count, short_percent_of_float,
)
from app.services.earnings_service import get_earnings_service
from app.schemas.earnings import EarningsResponse
from app.schemas.growth import GROWTH_CHAT_ONLY_SERIES, GrowthResponse
from app.services.growth_service import get_growth_service
from app.schemas.profit_power import ProfitPowerResponse
from app.services.profit_power_service import get_profit_power_service
from app.services.sentiment_service import get_sentiment_service
from app.services.technical_analysis_service import get_technical_analysis_service
from app.schemas.revenue_breakdown import RevenueBreakdownResponse
from app.services.revenue_breakdown_service import display_revenue_breakdown, get_revenue_breakdown_service
from app.schemas.health_check import HealthCheckResponse
from app.services.health_check_service import get_health_check_service
from app.schemas.signal_of_confidence import SignalOfConfidenceResponse
from app.services.signal_of_confidence_service import get_signal_of_confidence_service
from app.schemas.holders import HoldersResponse
from app.services.holders_service import (
    _institutional_pct_plausible,
    get_holders_service,
)
from app.config import settings
from app.dependencies import (
    get_current_user,
    get_current_user_id,
    get_watchlist_identity,
    StandardRateLimit,
    MarketRateLimit,
    MarketFanoutRateLimit,
    MarketFanoutHeavyRateLimit,
    NewsHistoryRateLimit,
    NewsEnrichRateLimit,
)
from app.services.ticker_data_cache import warm_ticker_collection
from app.services.price_service import (
    get_price_service, price_source, profile_change_is_current,
)
from app.services.listing_status_service import (
    PAID_DOOR_WAIT,
    get_delisted,
    get_delisted_for_symbols,
    peek_delisted,
)
from app.schemas.listing_status import NULL_LISTING_FIELDS
from app.utils.share_classes import shares_beside_cap, without_marks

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
# and this file alone has 23 routes — the failure mode is silent (a 200 with real prices)
# and nothing downstream would notice.
router = APIRouter(dependencies=[Depends(get_current_user_id), MarketRateLimit])

# Ticker validation pattern: 1-10 uppercase letters, digits, dots, or hyphens
_TICKER_RE = re.compile(r"^[A-Za-z0-9.\-]{1,10}$")

# Strong refs to fire-and-forget prewarm tasks so they aren't GC'd mid-flight
# (un-referenced asyncio tasks can be garbage-collected and cancelled).
_PREWARM_TASKS: set = set()


def _validate_ticker(ticker: str) -> str:
    """Validate and normalise a ticker symbol. Raises 422 on bad input."""
    t = ticker.strip().upper()
    if not t or not _TICKER_RE.match(t):
        raise HTTPException(status_code=422, detail="Invalid ticker symbol")
    return t


def _parse_range_band(raw: Any) -> tuple:
    """Split FMP /stable's ``"low-high"`` 52-week band into ``(low, high)`` floats.

    Returns ``(None, None)`` for anything unparseable — a missing band must leave the
    52-week fields absent rather than invent a number.
    """
    if not isinstance(raw, str):
        return (None, None)
    parts = raw.split("-")
    if len(parts) != 2:
        return (None, None)
    try:
        lo, hi = float(parts[0].strip()), float(parts[1].strip())
    except (TypeError, ValueError):
        return (None, None)
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return (None, None)
    return (min(lo, hi), max(lo, hi))


@router.post("/{ticker}/prewarm-report")
async def prewarm_report_collection(
    ticker: str,
    user: dict = Depends(get_current_user),
    _rate_limit=StandardRateLimit,
):
    """Best-effort: warm the persona-neutral ticker_data_cache for `ticker` so a
    later Generate Analysis skips re-collecting it.

    ACCOUNT-ONLY, matching the report endpoints it warms for. This fans out ~20 FMP
    calls per ticker viewed; doing that for a caller who can no longer generate a
    report is pure spend with nothing at the end of it. iOS stops firing it when
    signed out (`APIEndpoint.authPolicy` refuses before the request), so this is
    defence in depth rather than the primary gate.

    iOS fires this fire-and-forget when a user opens the detail view. Returns
    202 immediately; the warm runs in the background — freshness-guarded +
    _INFLIGHT-deduped + _WARM_SEMAPHORE-bounded, and NEVER blocks the caller.

    IMPORTANT: the warm runs the FULL persona-NEUTRAL collection — the ~20-call
    FMP fan-out PLUS the persona-neutral grounded precompute, which for a COLD
    ticker makes some Gemini-grounded calls (moat grounding, big-mover price
    catalyst, a shared market-wide geopolitical scan). It skips only the
    per-persona Stage-A/Stage-B work. So this SHIFTS report work earlier (a
    latency win + bounded Gemini spend), it does NOT raise report throughput.
    Guarded against quota drain by StandardRateLimit + a REPORT_PREWARM_MAX_INFLIGHT
    cap on concurrent background warms.
    """
    t = ticker.strip().upper()
    if not _TICKER_RE.match(t):
        # Soft-skip on a best-effort path — never 422 a fire-and-forget warm.
        return JSONResponse(status_code=202, content={"ticker": t, "status": "skipped"})
    if not settings.REPORT_PREWARM_ON_VIEW_ENABLED:
        return JSONResponse(status_code=202, content={"ticker": t, "status": "disabled"})
    # Shed load past a safe in-flight bound so a distinct-cold-ticker burst
    # can't pile up background warms (each of which can spend Gemini quota).
    if len(_PREWARM_TASKS) >= settings.REPORT_PREWARM_MAX_INFLIGHT:
        return JSONResponse(status_code=202, content={"ticker": t, "status": "busy"})
    # A CONFIRMED delisting gets no warm (Phase 2, owner 2026-11-13): no new report can be
    # generated for it, so ~20 FMP calls per open would buy nothing. `peek_delisted` is sync
    # and free (no I/O, no scheduling); a delisting it does not hold yet is caught by the
    # check at the head of the background warm below.
    if peek_delisted(t) is not None:
        return JSONResponse(status_code=202, content={"ticker": t, "status": "delisted"})

    task = asyncio.create_task(_warm_unless_delisted(t))
    _PREWARM_TASKS.add(task)
    task.add_done_callback(_PREWARM_TASKS.discard)
    return JSONResponse(status_code=202, content={"ticker": t, "status": "warming"})


async def _warm_unless_delisted(ticker: str) -> None:
    """The background half of the on-view pre-warm: skip a CONFIRMED delisting, else warm.

    The check runs HERE, off the request path, so the route still answers at once. It costs
    nothing for a ticker that traded in the latest session; otherwise one memoised quote read
    (the detail screen that fired this usually just made it) — far below the ~20 FMP calls of
    the warm it can save. An undecided check warms, exactly as before. Never raises (a
    fire-and-forget task's exception would only reach the loop's handler).
    """
    try:
        listing = (await get_delisted_for_symbols(
            [ticker], wait=PAID_DOOR_WAIT, purpose="the report pre-warm",
            unknown_level=logging.DEBUG,
        )).get(ticker)
    except Exception as e:  # noqa: BLE001 — get_delisted_for_symbols never raises; belt
        logger.warning("prewarm-report: delisted check for %s failed (%s: %s) — warming anyway",
                       ticker, type(e).__name__, e)
        listing = None
    if listing is not None:
        logger.info(
            "prewarm-report: %s skipped — a confirmed delisting (%s, %s); no new report can be "
            "generated for it", ticker, listing.exchange, listing.delisted_date.isoformat(),
        )
        return
    await warm_ticker_collection(ticker)


# Major US stock exchanges — used to filter search results.
_US_EXCHANGES = {"NYSE", "NASDAQ", "AMEX"}

# Crypto exchanges returned by FMP
_CRYPTO_EXCHANGES = {"CRYPTO", "CCC", "CC", "CRYPTOCURRENCY"}

# Crypto display names: one explicit table, no slug fallback (see services/crypto_names.py).
_CRYPTO_NAMES: Dict[str, str] = dict(CRYPTO_NAMES)



def _get_exchange_short_name(item: Dict[str, Any]) -> Optional[str]:
    """
    Extract the short exchange name (NYSE / NASDAQ / AMEX) from an FMP result.

    FMP APIs return exchange info in varying fields depending on the endpoint
    and API version (stable vs legacy):
      - "exchangeShortName" -> short name  (e.g. "NASDAQ")
      - "exchange"          -> may be short or full
                               (e.g. "NASDAQ" or "NASDAQ Global Select Market")

    This helper normalises both variants.
    """
    # Prefer the explicit short-name field
    short = (item.get("exchangeShortName") or "").strip()
    if short:
        return short

    # Fall back to the generic "exchange" field
    exchange = (item.get("exchange") or "").strip()
    if exchange.upper() in _US_EXCHANGES:
        return exchange

    # Check if the full name contains a known US exchange
    upper = exchange.upper()
    for ex in _US_EXCHANGES:
        if ex in upper:
            return ex

    return exchange or None


def _is_us_listed(item: Dict[str, Any]) -> bool:
    """Return True if the FMP result is listed on a US exchange."""
    symbol = item.get("symbol", "")

    # Skip international suffixes (APC.F, AAPL.MX, etc.)
    if "." in symbol:
        return False

    short = _get_exchange_short_name(item)
    return (short or "").upper() in _US_EXCHANGES


def _is_crypto(item: Dict[str, Any]) -> bool:
    """Return True if the FMP result is a cryptocurrency."""
    short = _get_exchange_short_name(item)
    return (short or "").upper() in _CRYPTO_EXCHANGES


# ── Asset-type classification (name-based) ──────────────────────────────
# "ETF"/"ETN"/"Fund" as WHOLE WORDS (singular OR plural — "ETNs", "Funds"). A
# substring test wrongly matched company names, and a substring "trust" matched
# real REITs/banks (see the corporate-entity override below).
# "ADRhedged" is Toyota's currency-hedged ETF (TMH, "Toyota Motor Corporation
# ADRhedged"): without it the "Corporation" override typed it "stock", a second
# Toyota company row beside TM.
_ETF_NAME_RE = re.compile(r"\b(?:etfs?|etns?|adrhedged)\b", re.IGNORECASE)
_FUND_NAME_RE = re.compile(r"\bfunds?\b", re.IGNORECASE)
# A listed business development company named "… Lending Fund" is an operating company
# (owner call 2026-10-08): MSDL "Morgan Stanley Direct Lending Fund" and BXSL "Blackstone
# Secured Lending Fund" file a 10-K like ARCC / OBDC, and the benchmark universe counts them
# (`scripts/build_benchmark_universe._is_listed_lending_fund`, whose pattern this equals —
# tests/test_benchmark_universe_builder_round2_listings.py pins it). Typed "fund", iOS folds
# them into `.etf` and opens the ETF screen on a company.
_LENDING_FUND_RE = re.compile(r"\blending\s+fund\b", re.IGNORECASE)

# Corporate-entity markers (whole word) — `_CORP_ENTITY_RE`, now defined in
# `stock_search_service` and imported above, which also uses it. Their presence means
# the row is the ISSUER'S OWN OPERATING STOCK, not one of its funds — this is what
# rescues Invesco Ltd. (IVZ), The Charles Schwab Corporation (SCHW), and Northern Trust
# Corporation (NTRS) from being mislabeled "etf"/"fund" (via the issuer-brand /
# "trust" keywords below) and silently dropped from the company picker, which
# filters to type == "stock". This override runs BEFORE the issuer-brand check,
# so a brand keyword can never hide the operating company that owns the brand.

# Fund-family brands. Many fund/ETP names carry NO "ETF"/"Fund" word — e.g.
# "Invesco QQQ Trust, Series 1" (QQQ, the 3rd-largest ETF), "Sprott Physical Gold
# Trust", "SPDR Gold Shares", "ProShares Short QQQ", "BlackRock High Yield K".
# These would otherwise fall through to "stock" and pollute the company picker.
# It is SAFE to list brands that DO have a listed operating company (invesco →
# IVZ, schwab → SCHW, blackrock → BLK, sprott → SII, wisdomtree → WT), because
# the corporate-entity override above fires first for the operating company's
# own name ("Invesco Ltd." → stock) — the brand keyword only catches the funds.
_ETF_ISSUER_KEYWORDS = (
    "proshares", "ishares", "spdr", "direxion", "wisdomtree", "vaneck",
    "invesco", "schwab", "vanguard", "blackrock", "fidelity", "pimco",
    "nuveen", "sprott", "grayscale", "graniteshares", "roundhill", "defiance",
    "abrdn", "global x", "first trust", "franklin templeton", "dimensional",
    "janus henderson", "eaton vance",
)


def _is_listed_lending_fund(item: Dict[str, Any], name: str) -> bool:
    """Is a fund-named search row a listed BDC named "… Lending Fund" (MSDL, BXSL)? The
    builder's exemption, gate for gate (owner call 2026-10-08):

      * the whole-word phrase "Lending Fund" — never a bare "Fund", "Lending Funds",
        "Microlending Fund" or "Lending Risk Premium Fund";
      * no OTHER fund / ETF / ETN word once that phrase is cut out ("… Lending Fund Income
        Fund", "… Lending Fund ETF");
      * FMP's `isFund` / `isEtf`, WHEN the row carries them, are explicitly false. A search
        row usually has neither (the builder's screener rows always do, so it needs an
        explicit false); a present flag that is true, or junk, keeps the row a fund;
      * not NASDAQ's fifth-letter-X mutual-fund symbol: "Cliffwater Corporate Lending Fund"
        (CCLFX) is an interval fund.
    """
    if not _LENDING_FUND_RE.search(name):
        return False
    rest = _LENDING_FUND_RE.sub(" ", name)
    if _FUND_NAME_RE.search(rest) or _ETF_NAME_RE.search(rest):
        return False
    for flag in ("isFund", "isEtf"):
        value = item.get(flag)
        if value is None:
            continue
        if not (value is False or (isinstance(value, str) and value.strip().lower() == "false")):
            return False
    symbol = item.get("symbol")
    symbol = symbol.strip().upper() if isinstance(symbol, str) else ""
    return not (len(symbol) == 5 and symbol.endswith("X"))


def _get_asset_type(item: Dict[str, Any]) -> Optional[str]:
    """Determine the asset type for a search result. Returns None if it should be excluded.

    Order matters: an explicit ETF/Fund word wins, THEN a corporate-entity marker
    forces "stock" (so an asset-manager's own stock isn't hidden by its brand
    keyword), THEN issuer-brand ETFs without an "ETF" word, THEN indices. The one
    exception to the Fund word: a listed BDC named "… Lending Fund" is "stock"
    (`_is_listed_lending_fund`, owner call 2026-10-08).
    """
    if _is_crypto(item):
        return "crypto"
    if not _is_us_listed(item):
        return None  # Skip international listings

    name = str(item.get("name") or "")  # coerce: FMP occasionally sends non-str
    name_lower = name.lower()

    # 1) Unambiguous fund/ETF words win outright.
    if _ETF_NAME_RE.search(name):
        return "etf"
    if _FUND_NAME_RE.search(name):
        if _is_listed_lending_fund(item, name):
            return "stock"
        return "fund"
    # 2) A corporate entity is the operating company's stock — even if a brand
    #    keyword ("invesco", "schwab") or "trust" (banks/REITs) appears in it.
    if _CORP_ENTITY_RE.search(name):
        return "stock"
    # 3) Brand ETFs whose names omit "ETF" (ProShares Short QQQ, SPDR Gold Shares).
    if any(kw in name_lower for kw in _ETF_ISSUER_KEYWORDS):
        return "etf"
    # 4) Bare index products.
    if "index" in name_lower:
        return "fund"
    return "stock"


# ── Which search rows a person sees ─────────────────────────────────────
# The listing rules — preferreds, notes, dead listings, mutual funds, corporate-action
# and same-issuer twins, ranking — live in `app/services/stock_search_service.py`. Its
# `_dedupe_secondary_listings` / `_normalize_company_name` / `_secondary_base_symbol`
# used to be defined here and are imported above, so existing imports of them from this
# module keep working.


@router.get("/search", response_model=List[StockSearchResult])
async def search_stocks(
    q: str = Query(..., min_length=1),
    limit: int = Query(10, ge=1, le=50),
):
    """Search stocks and crypto by ticker or name. Crypto matched from local map (zero API cost).

    FMP's rows, plus the companies `search_name_index` finds in memory under the name people
    type ("coca cola", "google"): one set of listing rules, one order.
    """
    fmp = get_fmp_client()
    try:
        # ── Match crypto from hardcoded map (instant, free) ──
        query_upper = q.upper().strip()
        query_lower = q.lower().strip()
        crypto_results: List[StockSearchResult] = []

        # Whitespace-only query (min_length=1 lets " " through): the empty string
        # is a substring of every symbol/name, so the crypto loop below would
        # match the ENTIRE map and we'd fire a blank FMP query. Return empty.
        if not query_upper:
            return []

        text = search_name_index.read_text(q)

        # A 1-char query would substring-match a huge fraction of the crypto map
        # (e.g. "a" hits ~60 coins), flooding the results. For a 1-char query,
        # only an EXACT symbol match (e.g. "V") is meaningful. (The old
        # `sym.startswith(query_upper)` clause was redundant — a strict subset of
        # the `query_upper in sym` substring test.)
        for sym, name in _CRYPTO_NAMES.items():
            if len(query_upper) >= 2:
                matched = (
                    query_upper in sym
                    or query_lower in name.lower()
                    or search_name_index.coin_matches(text, sym)  # "doge coin", "ripple"
                )
            else:
                matched = sym == query_upper
            if matched:
                crypto_results.append(StockSearchResult(
                    symbol=sym,
                    name=name,
                    currency="USD",
                    exchange_short_name="CRYPTO",
                    exchange_full_name="Cryptocurrency",
                    type="crypto",
                ))

        # Alphabetical within each group `arrange` makes of them below.
        crypto_results.sort(key=lambda r: r.symbol)

        # ── FMP search for stocks/ETFs ──
        # A wide upstream window: the listing rules below drop preferreds, notes and dead
        # listings AFTER the fetch, and FMP ranks them first on name queries — 'bank of
        # america' put six preferreds before BAC, and 'acquisition corp' filled a 30-row
        # window with dead SPACs while live ones sat further down. Measured 2026-09-25:
        # ~0.3 s at 30, 100 and 250 rows alike.
        #
        # `_counts_as_ticker_match`: only a row this handler KEEPS may suppress the
        # name-search fallback. 'sirius' → SIRIUSUSD and 'micro' → MICRO.BK gave zero US
        # rows; 'visa' → the mutual fund VISAX (hidden below) gave zero rows too. One
        # directory snapshot serves this check AND the listing rules, so they agree.
        directory = stock_search_service.current_directory(query_upper)

        def _counts_as_ticker_match(row: Dict[str, Any]) -> bool:
            symbol = row.get("symbol")
            if not isinstance(symbol, str):
                return False
            try:
                if _is_crypto(row):
                    return query_upper in _CRYPTO_NAMES
                asset_type = _get_asset_type(row)
                if asset_type is None:
                    return False  # international — dropped below
                return stock_search_service.would_keep(
                    StockSearchResult(
                        symbol=symbol,
                        name=str(row.get("name") or ""),
                        exchange_short_name=_get_exchange_short_name(row),
                        type=asset_type,
                    ),
                    query_upper,
                    directory,
                )
            except Exception:
                # A malformed row (non-str exchange) is not a ticker hit. The per-row loop
                # below meets the same row and logs it when it skips it.
                return False

        raw = await fmp.search_stocks(
            q,
            limit=min(max(limit * 10, 100), 250),
            counts_as_symbol_match=_counts_as_ticker_match,
        )

        stock_results: List[StockSearchResult] = []
        seen_stock_symbols: set = set()

        # FMP's rows first, so its own spelling wins for a symbol both hold.
        names = search_name_index.current_index()
        for item in [*(raw or []), *search_name_index.find(text, names)]:
            # Per-row resilience: a malformed FMP row (non-dict element, or a
            # non-string name that breaks .lower()) must NOT 502 the whole
            # search and lose every other valid result — skip it and continue.
            try:
                if not isinstance(item, dict):
                    continue
                symbol = item.get("symbol") or ""
                if not symbol or symbol in seen_stock_symbols:
                    continue  # empty / duplicate FMP stock symbol

                asset_type = _get_asset_type(item)
                if asset_type is None or asset_type == "crypto":
                    continue  # international, or prefer our own crypto results
                if asset_type == "stock" and item.get("isEtf") is True:
                    asset_type = "etf"  # the list in memory knows; a search row carries no flag

                short_name = _get_exchange_short_name(item)
                stock_results.append(StockSearchResult(
                    symbol=symbol,
                    name=str(item.get("name") or ""),
                    currency=item.get("currency"),
                    exchange_short_name=short_name,
                    # FMP /stable rows carry the FULL name in exchangeFullName;
                    # "exchange" is the short code. (stockExchange is legacy.)
                    exchange_full_name=(
                        item.get("exchangeFullName")
                        or item.get("stockExchange")
                        or item.get("exchange")
                    ),
                    type=asset_type,
                ))
                seen_stock_symbols.add(symbol)
            except Exception as row_err:
                logger.warning(
                    f"Skipping malformed search row for q={q!r}: "
                    f"{type(row_err).__name__}: {row_err}"
                )
                continue

        # One company, one row: drop preferreds (AVGOP, BAC-PE), notes (TBB), dead or
        # renamed listings (FI beside FISV), NASDAQ mutual funds, and corporate-action /
        # same-issuer twins (SNDKV, AGNCL); rank the exact ticker and its share classes
        # first. The ticker the user typed exactly is never dropped — if they asked for
        # "AVGOP", show it. Fails open to the old twin dedupe; never 502s the search.
        stock_results = stock_search_service.apply_listing_rules(
            stock_results, query_upper, directory
        )

        # A real company must NEVER be shadowed by a crypto sharing its ticker ("STX" is
        # Seagate AND Stacks), and a coin the user is NAMING must never be hidden by a listing
        # that owns its ticker: `_CRYPTO_NAMES` is keyed on the bare ticker, and BTC and ETH
        # are also AMEX ETFs, SOL an NYSE equity. An unconditional filter dropped the coin
        # every time, and the three largest cryptocurrencies were unfindable. So both rows are
        # shown for a coin typed by its symbol or by (the beginning of) its name, and a coin
        # that merely contains the text gives way to the listing.
        return search_name_index.arrange(stock_results, crypto_results, text, names, limit)

    except Exception as e:
        # Honor the iOS APIErrorResponse contract for known upstream failures
        # (FMP rate-limit / unavailable) instead of a bare generic 502 that iOS
        # can only render as "Server error" — mirrors the sibling detail handlers.
        if (resp := upstream_error_response(e, step="stock_search")) is not None:
            return resp
        logger.error(f"Stock search failed for q={q!r}: {e}", exc_info=True)
        raise HTTPException(status_code=502, detail="Stock search service unavailable")


@router.get("/{ticker}")
async def get_stock_details(ticker: str):
    """Get detailed company profile from FMP, enriched with ownership & valuation data."""
    # Imported here, not at module top, so this route's helpers stay beside it.
    from app.services.price_service import _positive_price
    from app.services.stock_overview_service import (
        ANALYST_ESTIMATE_ROWS,
        PE_BASIS_LIVE,
        _finite_multiple,
        _nearest_forward_eps,
        _utc_today_iso,
        key_stats_currencies,
        pe_basis,
    )

    ticker = _validate_ticker(ticker)
    fmp = get_fmp_client()

    async def _income_quarterly() -> Any:
        # Wrapped, so even building the call fails into this one leg (an exception result
        # below → no forward P/E), never the whole profile.
        return await fmp.get_income_statement(ticker, period="quarter", limit=4)

    try:
        # Fetch profile, shares float, analyst estimates, institutional ownership, short
        # interest and the quarterly income statements in parallel. The statements are read
        # for their `reportedCurrency` only (the forward P/E's currency check below); it is
        # the SAME call /quote makes, and the app fires the two routes together, so FMP's
        # in-flight merge usually answers both with one request.
        results = await asyncio.gather(
            fmp.get_company_profile(ticker),
            read_float_row(fmp, ticker),
            fmp.get_analyst_estimates(ticker, period="annual", limit=ANALYST_ESTIMATE_ROWS),
            fmp.get_institutional_ownership_summary(ticker),
            get_short_interest(ticker),
            _income_quarterly(),
            return_exceptions=True,
        )

        profile = results[0] if not isinstance(results[0], Exception) else {}
        shares_float = results[1] if not isinstance(results[1], Exception) else {}
        analyst_est = results[2] if not isinstance(results[2], Exception) else []
        inst_summary = results[3] if not isinstance(results[3], Exception) else []
        short_data = results[4] if not isinstance(results[4], Exception) else {}
        income_q = results[5]

        if not profile:
            raise HTTPException(status_code=404, detail=f"Stock {ticker} not found")

        # No usable price (FMP prices a halted or delisted listing at 0; a NaN is no price
        # either): the price AND its change are unknown — None decodes as nil, so the app's
        # fallback header never paints "$0.00 ▲ +0.00 (+0.00%)" in green (deep check
        # 2026-12-21). The delisting check below still reads the RAW profile.
        raw_profile = profile
        if _positive_price(profile.get("price")) is None:
            logger.warning(
                "[stock-details-no-price] %s: profile price %r is not a positive finite "
                "number — price and day change sent as null", ticker, profile.get("price"),
            )
            profile = {**profile, **{k: None for k in ("price", "change", "changePercentage",
                                                       "changesPercentage") if k in profile}}

        # The rule every quote follows (`price_service.profile_change_is_current`): an
        # inactive listing's change is a PAST session's move. This route is the detail
        # screen's fallback when /overview fails, so it must not bring the stale move back.
        # None decodes as nil and the header shows no change.
        if not profile_change_is_current(profile):
            profile = {**profile, "change": None, "changePercentage": None}
        # The day change is measured from the PLAIN previous close on every surface; the raw
        # profile's is dividend-adjusted on an ex-dividend day.
        profile = await get_price_service().with_plain_change(profile)
        # The whole company's market cap, when FMP's is known to leave a share class out.
        profile = without_marks(get_company_shares_service().quote_row(profile, ticker))

        response = normalize_fmp_response(profile)

        # Ensure iOS-expected field names exist.
        #
        # `StockDetail` (iOS) was written against FMP's /api/v3 profile and keys on
        # spellings /stable no longer emits. Verified live against /stable/profile for
        # AAPL: it returns `change`, `changePercentage`, `lastDividend`,
        # `averageVolume` and `range` — so after `camel_to_snake` the decoder's
        # `changes`, `change_percent`, `year_high` and `year_low` were all ABSENT and
        # decoded as nil on every request. Two of the six aliases already existed here;
        # these are the other four, written in the same additive style (never clobber a
        # key FMP did send).
        if "last_dividend" in response and "last_div" not in response:
            response["last_div"] = response["last_dividend"]
        if "average_volume" in response and "vol_avg" not in response:
            response["vol_avg"] = response["average_volume"]
        if "change" in response and "changes" not in response:
            response["changes"] = response["change"]
        if "change_percentage" in response and "change_percent" not in response:
            response["change_percent"] = response["change_percentage"]

        # /stable folds the 52-week band into a single "low-high" string
        # (e.g. "223.78-344.57") instead of the old yearHigh/yearLow numbers.
        if "year_high" not in response or "year_low" not in response:
            lo, hi = _parse_range_band(response.get("range"))
            if lo is not None and hi is not None:
                response.setdefault("year_low", lo)
                response.setdefault("year_high", hi)

        # FMP sends fullTimeEmployees as a STRING ("166000"). iOS declares
        # `fullTimeEmployees: Int?`, and a Swift optional decodes a type mismatch by
        # THROWING, not by yielding nil — so one string field failed the ENTIRE
        # `StockDetail` decode, silently gutting the /overview-failure fallback that
        # this endpoint exists to serve. Coerce to int here; the iOS decoder is also
        # made tolerant, because either side alone is a single point of failure.
        emp = response.get("full_time_employees")
        if isinstance(emp, str):
            digits = emp.replace(",", "").strip()
            response["full_time_employees"] = int(digits) if digits.isdigit() else None

        # Float, insider % and short % of float: the reading and the rule of every other screen
        # (`free_float`); a row that cannot be right shows none of the three.
        company_shares = company_count(profile)
        float_row = newest_float_row(ticker, shares_float, company_shares)
        float_shares = float_row.get("floatShares")
        problem = float_row_problem(float_row, short_data, company_shares)
        if problem:
            logger.warning(
                "[stock-details-float] %s: float row not used (%s): float=%r of %r, the company has %r",
                ticker, problem, float_shares, float_row.get("outstandingShares"), company_shares)
        else:
            free_float = float_row.get("freeFloat")
            if float_shares is not None:
                response["float_shares"] = float(float_shares)
            if free_float is not None:
                response["percent_insiders"] = round(100 - float(free_float), 4)
        # The newest short count can be from before a split, and this route looks for none: where the
        # float counts other shares than FMP did on the last 13F day, their percentage is left out.
        filed, _ = filed_count(inst_summary)
        if filed and not same_count(float_row.get("outstandingShares"), filed):
            float_shares = None
        short_percent = short_percent_of_float(
            short_data, float_shares, outstanding=float_row.get("outstandingShares"), company=company_shares)
        if short_percent is not None:
            response["short_percent_float"] = short_percent

        # Institutional ownership % from ownership summary — OMITTED (iOS renders "--")
        # when the 13F roll-up is implausible beside the insider block, the same gate the
        # Holders tab applies, so "% Held Inst." can never read 100.0% one tab away from
        # a corrected breakdown.
        own_val = _plausible_percent_institutional(
            filed_percentages(ticker, inst_summary), response.get("percent_insiders"), ticker, company_shares)
        if own_val is not None:
            response["percent_institutional"] = own_val

        # The "Delisted" label — this route is the detail screen's fallback when /overview
        # fails, so it carries the same four fields (all None unless a delisting is confirmed;
        # the profile is the only flag source here). Never raises; bounded wait.
        listing = await get_delisted(ticker, profile=raw_profile)
        response.update(listing.wire() if listing is not None else NULL_LISTING_FIELDS)

        # Forward P/E from analyst estimates (nearest future fiscal year), the Overview's own
        # pick (`_nearest_forward_eps`: null dates skipped, a duplicated year deduped) — and
        # only when the price and the estimate share a currency (deep check 2026-12-21). The
        # estimate is in the REPORTING currency, so a USD ADR price over TWD EPS read TSM
        # "0.84" (TM 0.06, HDB 0.14) where the Overview shows ~24. Two known currencies, an
        # unknown trading currency, or a failed statements read (the currency cannot be
        # checked) → no key; the app shows "--". Best effort: never fails the profile.
        try:
            price = _positive_price(profile.get("price"))
            fwd_eps = _nearest_forward_eps(analyst_est, _utc_today_iso())
            if price is not None and fwd_eps is not None and fwd_eps > 0:
                if not isinstance(income_q, list):
                    logger.warning(
                        "[stock-details-pe-fwd-basis] %s: statements read failed (%s) — "
                        "forward P/E omitted, its currency cannot be checked", ticker,
                        type(income_q).__name__ if isinstance(income_q, BaseException)
                        else "not a list",
                    )
                else:
                    trading, statements = key_stats_currencies(profile, None, income_q)
                    if pe_basis(trading, statements) == PE_BASIS_LIVE:
                        pe_fwd = _finite_multiple(price / fwd_eps)
                        if pe_fwd is not None:
                            response["pe_forward"] = pe_fwd
                    else:
                        logger.info(
                            "[stock-details-pe-fwd-basis] %s: price in %s, estimates in %s — "
                            "forward P/E omitted", ticker, trading, statements,
                        )
        except Exception as e:
            logger.warning("[stock-details-pe-fwd] %s: forward P/E omitted: %s: %s",
                           ticker, type(e).__name__, e, exc_info=True)

        # Sanitise AGAIN, at the exit.
        #
        # `normalize_fmp_response` above sanitised only the ONE dict it was handed. Every
        # field written after it — float_shares, percent_insiders, percent_institutional,
        # eps, pe, shares_outstanding, avg_volume, pe_forward — comes from a DIFFERENT FMP
        # call and goes in raw via `float(...)`, which happily accepts a non-finite.
        #
        # FMP emits bare `NaN` / `Infinity` tokens, `json.loads` parses them, and the
        # value is then truthy (surviving `x or 0`) with every comparison False (surviving
        # `if x <= 0`). It reaches `JSONResponse`, which renders with allow_nan=False, and
        # raises INSIDE the renderer — after this function's try/except has already
        # returned. The result is a bare 500 for the whole screen that nothing can catch
        # and nothing logs usefully. A no-op for well-formed data.
        return sanitize_non_finite(response)
    except HTTPException:
        raise
    except Exception as e:
        # The typed APIErrorResponse for every failure (invariant #3): a known upstream code
        # keeps its own copy, anything else a typed body iOS does not retry blind. The
        # helper logs (an unexpected error with its stack).
        return _detail_error_response(e, ticker=ticker, step="stock_detail")


@router.get("/{ticker}/overview", response_model=StockOverviewResponse)
async def get_stock_overview(
    ticker: str,
    chart_range: str = Query("3M", alias="range", pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$"),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
    extended_hours: bool = Query(False, alias="extended_hours"),
    user: dict = Depends(get_watchlist_identity),
):
    """
    Get comprehensive stock overview data for the Overview tab.

    Returns everything the TickerDetailView Overview tab needs in a single call:
    key stats, performance, snapshots, sector info, company profile,
    related tickers, and benchmark summary.
    Set extended_hours=true to include pre-market and after-hours data (intraday only).

    The Caydex Fair Value Estimate on the Price snapshot (the Analysis tab's Valuation
    card) is Pro/Max (owner decision 2026-10-25): a Free caller receives it withheld with
    ``caydex_estimate_locked=true``, on a per-request COPY — the overview is cached in
    memory per ticker and shared by every caller. `get_watchlist_identity` composes with
    the router-level sign-in guard (as on `/holders`); there is no guest branch.
    """
    ticker = ticker.upper()
    try:
        service = get_stock_overview_service()
        overview = await service.get_overview(ticker, chart_range=chart_range, interval=interval, extended_hours=extended_hours)
        return gate_caydex_estimate(overview, user.get("tier"))
    except HTTPException:
        raise
    except Exception as e:
        return _detail_error_response(e, ticker=ticker, step="overview")


@router.get("/{ticker}/overview/core", response_model=StockOverviewCoreResponse)
async def get_stock_overview_core(
    ticker: str,
    chart_range: str = Query("3M", alias="range", pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$"),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
    extended_hours: bool = Query(False, alias="extended_hours"),
):
    """
    Fast first-paint subset of the Overview tab — price + chart + company name.

    Returns in ~0.5s (reuses only the live quote + intraday chart + profile name),
    so the stock detail screen paints the price header + chart instantly. The
    client fires the full `/overview` in parallel; when it lands it supersedes this
    with every Overview section. Public (no auth). Distinct path depth from
    `/overview`, so there is no route-order conflict.
    """
    ticker = ticker.upper()
    try:
        service = get_stock_overview_service()
        return await service.get_overview_core(ticker, chart_range=chart_range, interval=interval, extended_hours=extended_hours)
    except HTTPException:
        raise
    except Exception as e:
        return _detail_error_response(e, ticker=ticker, step="overview_core")


@router.get("/{ticker}/quote")
async def get_stock_quote(ticker: str):
    """Get real-time stock quote from FMP, enriched with PE/EPS/shares data."""
    ticker = _validate_ticker(ticker)
    fmp = get_fmp_client()
    try:
        results = await asyncio.gather(
            price_source().get_quote(ticker),
            fmp.get_income_statement(ticker, period="quarter", limit=4),
            read_float_row(fmp, ticker),
            fmp.get_company_profile(ticker),
            return_exceptions=True,
        )
        quote = results[0] if not isinstance(results[0], Exception) else {}
        income_q = results[1] if not isinstance(results[1], Exception) else []
        shares_float = results[2] if not isinstance(results[2], Exception) else {}
        profile = results[3] if not isinstance(results[3], Exception) else {}
        failed = [f"{name} ({type(r).__name__}: {r})"
                  for name, r in zip(("quote", "income_quarterly", "shares_float", "profile"), results)
                  if isinstance(r, Exception)]
        if failed:
            logger.warning("Stock quote for %s degraded — failed legs: %s", ticker, "; ".join(failed))

        if not quote:
            raise HTTPException(status_code=404, detail=f"Quote for {ticker} not found")

        response = normalize_fmp_response(without_marks(quote))

        # Ensure iOS-expected field names exist (stable API changed names), same pattern as
        # `get_stock_details` above. FMP `/stable` renamed `changesPercentage` (plural, the
        # dead /api/v3 spelling) to `changePercentage`, which normalizes to
        # `change_percentage` — but the iOS `StockQuote` decoder keys on the OLD
        # `changes_percentage`, so `changePercent` decoded as nil on every response. The
        # visible symptom is a guest watching a ticker: `pollQuotePrice` updates the price and
        # the dollar change every 15s while the PERCENTAGE stays frozen at whatever it was.
        if "change_percentage" in response and "changes_percentage" not in response:
            response["changes_percentage"] = response["change_percentage"]

        # EPS / P/E (TTM): the Overview's helpers, never price ÷ EPS in another currency
        # (TSM read 1.04 for ~29.6: a USD price over TWD EPS). Rules and owner decisions:
        # `stock_overview_service.quote_eps_pe`. Best effort — the price is what this poll
        # is for, so a failure here omits the two keys rather than failing the quote.
        try:
            response.update(await get_stock_overview_service().quote_valuation(
                ticker, price=quote.get("price"), quote=quote, profile=profile,
                income_quarterly=income_q,
            ))
        except Exception as e:
            logger.warning("Stock quote EPS/P/E failed for %s — both omitted: %s: %s",
                           ticker, type(e).__name__, e, exc_info=True)

        if response.get("shares_outstanding") is None and isinstance(shares_float, dict):
            row = counts_in_full(ticker, shares_float, company_count(quote, profile))
            out = shares_beside_cap(quote, row.get("outstandingShares"))
            if out is not None:
                response["shares_outstanding"] = float(out)

        if response.get("avg_volume") is None and isinstance(profile, dict):
            avg_vol = profile.get("averageVolume") or profile.get("volAvg")
            if avg_vol is not None:
                response["avg_volume"] = float(avg_vol)

        # The "Delisted" label for the 15 s poll: the quote's flag (the profile only when the
        # quote carries none). A poll that sees it lets the app stop polling. Bounded, never
        # raises; all four None unless a delisting is confirmed.
        listing = await get_delisted(ticker, quote=quote, profile=profile)
        response.update(listing.wire() if listing is not None else NULL_LISTING_FIELDS)

        # Sanitise AGAIN, at the exit.
        #
        # `normalize_fmp_response` above sanitised only the ONE dict it was handed. Every
        # field written after it — float_shares, percent_insiders, percent_institutional,
        # eps, pe, shares_outstanding, avg_volume, pe_forward — comes from a DIFFERENT FMP
        # call and goes in raw via `float(...)`, which happily accepts a non-finite.
        #
        # FMP emits bare `NaN` / `Infinity` tokens, `json.loads` parses them, and the
        # value is then truthy (surviving `x or 0`) with every comparison False (surviving
        # `if x <= 0`). It reaches `JSONResponse`, which renders with allow_nan=False, and
        # raises INSIDE the renderer — after this function's try/except has already
        # returned. The result is a bare 500 for the whole screen that nothing can catch
        # and nothing logs usefully. A no-op for well-formed data.
        return sanitize_non_finite(response)
    except HTTPException:
        raise
    except Exception as e:
        return _detail_error_response(e, ticker=ticker, step="quote")


@router.get("/{ticker}/extended-hours", response_model=ExtendedHoursResponse)
async def get_stock_extended_hours(
    ticker: str,
    interval: str = Query("5min", pattern="^(1min|5min|15min|30min|1hour)$"),
    overnight: bool = Query(False),
):
    """Pre-market / after-hours for the detail header's second line and the 1D chart's gray
    tail (owner, 2026-12-08). `extended_hours_service` owns the rules: an empty answer (200)
    in the regular session, for a coin and whenever nothing traded after the bell; a failed
    FMP read is a typed error, never an empty answer. ``interval`` is the 1D chart's — the
    tail is folded into it, never finer than 5 minutes. ``overnight`` also asks for the
    night session's bars (the 24-hour chart, stocks only), in the regular session too."""
    ticker = _validate_ticker(ticker)
    try:
        return await get_extended_hours_service().get(
            ticker, interval=interval, overnight=overnight
        )
    except HTTPException:
        raise
    except Exception as e:
        return _detail_error_response(e, ticker=ticker, step="extended_hours")


@router.get("/{ticker}/fundamentals")
async def get_stock_fundamentals(ticker: str, _fanout: None = MarketFanoutRateLimit):
    """Get key financial metrics and ratios from FMP."""
    ticker = _validate_ticker(ticker)
    fmp = get_fmp_client()
    try:
        # return_exceptions=True so ONE failing FMP call degrades that section to
        # [] instead of 502-ing the whole endpoint (metrics + ratios are
        # independent — a caller can still render whichever succeeded).
        metrics, ratios = await asyncio.gather(
            fmp.get_key_metrics(ticker, period="annual", limit=5),
            fmp.get_financial_ratios(ticker, period="annual", limit=5),
            return_exceptions=True,
        )
        if isinstance(metrics, Exception):
            logger.warning(f"Key metrics failed for {ticker}: {type(metrics).__name__}: {metrics}")
            metrics = []
        if isinstance(ratios, Exception):
            logger.warning(f"Financial ratios failed for {ticker}: {type(ratios).__name__}: {ratios}")
            ratios = []
        return {
            "key_metrics": normalize_fmp_list(metrics) if metrics else [],
            "financial_ratios": normalize_fmp_list(ratios) if ratios else [],
        }
    except Exception as e:
        logger.error(f"Fundamentals failed for {ticker}: {type(e).__name__}: {e}")
        raise HTTPException(status_code=502, detail="Fundamentals service unavailable")


# ── Chart endpoints ────────────────────────────────────────────────

@router.get("/{ticker}/chart", response_model=ChartPricesResponse)
async def get_stock_chart(
    ticker: str,
    range: str = Query("3M", pattern="^(1D|1W|3M|6M|1Y|5Y|ALL)$"),
    interval: Optional[str] = Query(
        None,
        alias="interval",
        pattern="^(1min|5min|15min|30min|1hour|4hour|daily|weekly|monthly|quarterly)$",
    ),
    extended_hours: bool = Query(False, alias="extended_hours"),
):
    """
    Get historical price data for charting.

    Supported ranges: 1D, 1W, 3M, 6M, 1Y, 5Y, ALL.
    Optional interval: 1min, 5min, 15min, 30min, 1hour, 4hour, daily, weekly, monthly, quarterly.
    Defaults: 1D→5min, 1W→1hour, others→daily.
    Set extended_hours=true to include pre-market and after-hours data (intraday only).
    Every range carries its indicator warm-up bars in front of the visible window.
    """
    from app.services.chart_helper import fetch_chart_data

    ticker = _validate_ticker(ticker)
    fmp = get_fmp_client()
    try:
        prices = await fetch_chart_data(fmp, ticker, range, interval, extended_hours=extended_hours)
        return {"symbol": ticker.upper(), "prices": prices}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "Chart data failed for %s %s %s: %s: %s",
            ticker, range, interval, type(e).__name__, e, exc_info=True,
        )
        if (resp := upstream_error_response(e, ticker=ticker, step="chart")) is not None:
            return resp
        # Typed (invariant #3), never a bare 502: an unclassified failure here is an
        # upstream data failure, not the REPORT_GENERATION_FAILED fallback.
        return make_error_response(
            ErrorCode.FMP_UNAVAILABLE,
            message=f"{type(e).__name__} building the {range} chart",
            details={"ticker": ticker, "step": "chart", "range": range},
        )


@router.get("/{ticker}/chart/history", response_model=ChartHistoryResponse)
async def get_stock_chart_history(
    ticker: str,
    interval: str = Query(..., pattern=FMP_HISTORY_INTERVAL_PATTERN),
    before: str = Query(..., max_length=BEFORE_MAX_LENGTH),
    limit: Optional[int] = Query(None, ge=1, le=MAX_PAGE_LIMIT),
    extended_hours: bool = Query(False, alias="extended_hours"),
    _fanout: None = MarketFanoutRateLimit,
):
    """Older bars for the chart a user is panning back through.

    Bars strictly older than ``before`` (EXCLUSIVE: ``YYYY-MM-DD`` for daily / weekly /
    monthly, the oldest bar's ``YYYY-MM-DD HH:MM:SS`` for intraday), oldest first, at
    most ``limit``. Daily and coarser come from one settled full history per symbol, so
    pages are contiguous back to the first trading day; ``has_more`` is false only there.
    ``extended_hours`` applies to intraday pages only. A crypto pair is served from
    CoinGecko, as `/chart` does.
    """
    from app.services.asset_class import uses_coingecko_price
    from app.services.price_history_service import ASSET_CRYPTO, ASSET_STOCK

    ticker = _validate_ticker(ticker)
    if uses_coingecko_price(ticker) and str(
        getattr(settings, "CRYPTO_PRICE_SOURCE", "coingecko") or ""
    ).lower() != "fmp":
        # The crypto screen reads `/stocks/{pair}/chart`, so its pages may arrive here:
        # FMP 402s every pair, so route it exactly as `fetch_chart_data` does.
        return await chart_history_response(
            ASSET_CRYPTO, ticker, interval=interval, before=before, limit=limit,
            display_symbol=ticker,
        )
    return await chart_history_response(
        ASSET_STOCK, ticker, interval=interval, before=before, limit=limit,
        extended_hours=extended_hours, fmp=get_fmp_client(),
    )


# ── Full financials endpoint ───────────────────────────────────────

@router.get("/{ticker}/financials-full")
async def get_stock_financials_full(ticker: str, _fanout: None = MarketFanoutRateLimit):
    """
    Get comprehensive financial data for a ticker.

    Returns income statements, balance sheets, cash flow statements (each with
    annual and quarterly periods), plus key metrics, financial ratios, and
    analyst estimates.  All FMP calls are made in parallel for performance.
    """
    ticker = _validate_ticker(ticker)
    fmp = get_fmp_client()

    try:
        # return_exceptions=True so one failing statement (e.g. an FMP 429 on the
        # analyst-estimates call) degrades that section to [] instead of 502-ing
        # the entire financials screen. Each section is independent.
        _raw = await asyncio.gather(
            fmp.get_income_statement(ticker, period="annual", limit=5),
            fmp.get_income_statement(ticker, period="quarter", limit=8),
            fmp.get_balance_sheet(ticker, period="annual", limit=5),
            fmp.get_balance_sheet(ticker, period="quarter", limit=8),
            fmp.get_cash_flow_statement(ticker, period="annual", limit=5),
            fmp.get_cash_flow_statement(ticker, period="quarter", limit=8),
            fmp.get_key_metrics(ticker, period="annual", limit=5),
            fmp.get_financial_ratios(ticker, period="annual", limit=5),
            fmp.get_analyst_estimates(ticker, period="annual", limit=3),
            return_exceptions=True,
        )
        _labels = [
            "income_annual", "income_quarterly", "balance_annual", "balance_quarterly",
            "cashflow_annual", "cashflow_quarterly", "key_metrics", "fin_ratios", "analyst_est",
        ]
        _cleaned = []
        for _lbl, _r in zip(_labels, _raw):
            if isinstance(_r, Exception):
                logger.warning(f"financials-full '{_lbl}' failed for {ticker}: {type(_r).__name__}: {_r}")
                _cleaned.append([])
            else:
                _cleaned.append(_r)
        (
            income_annual, income_quarterly, balance_annual, balance_quarterly,
            cashflow_annual, cashflow_quarterly, key_metrics, fin_ratios, analyst_est,
        ) = _cleaned

        return {
            "symbol": ticker.upper(),
            "income_statement": {
                "annual": normalize_fmp_list(income_annual) if income_annual else [],
                "quarterly": normalize_fmp_list(income_quarterly) if income_quarterly else [],
            },
            "balance_sheet": {
                "annual": normalize_fmp_list(balance_annual) if balance_annual else [],
                "quarterly": normalize_fmp_list(balance_quarterly) if balance_quarterly else [],
            },
            "cash_flow": {
                "annual": normalize_fmp_list(cashflow_annual) if cashflow_annual else [],
                "quarterly": normalize_fmp_list(cashflow_quarterly) if cashflow_quarterly else [],
            },
            "key_metrics": normalize_fmp_list(key_metrics) if key_metrics else [],
            "financial_ratios": normalize_fmp_list(fin_ratios) if fin_ratios else [],
            "analyst_estimates": normalize_fmp_list(analyst_est) if analyst_est else [],
        }

    except Exception as e:
        logger.error(f"Financials-full failed for {ticker}: {e}")
        raise HTTPException(
            status_code=502, detail="Financial data service unavailable"
        )


def _invalid_news_symbol(raw: str) -> JSONResponse:
    """Structured INVALID_INPUT for a malformed news symbol (invariant #3)."""
    return make_error_response(
        ErrorCode.INVALID_INPUT,
        message=f"Invalid ticker for news: {raw[:32]!r}",
        user_message="That symbol isn't valid.",
        details={"ticker": raw[:32]},
    )


@router.get("/{ticker}/news", response_model=TickerNewsFeedResponse)
async def get_stock_news(
    ticker: str,
    limit: int = Query(50, ge=1, le=50),
    # Annotated, so a direct call (a test, another handler) gets a real 0, never the
    # `Query(...)` marker object; FastAPI still enforces 0..MAX_NEWS_OFFSET.
    offset: Annotated[int, Query(ge=0, le=MAX_NEWS_OFFSET)] = 0,
    _history: None = NewsHistoryRateLimit,
):
    """
    Get news for a specific ticker (raw + any previously enriched).

    Page 0 fetches up to 50 articles from FMP and caches them; ``offset > 0`` pages the
    cached history and reaches back into FMP's older history when it runs out
    (``has_more`` says whether another page may follow).
    AI enrichment is NOT automatic — use POST /{ticker}/news/enrich
    to enrich specific articles on demand.
    """
    from app.services.news_cache_service import get_news_cache_service, news_outage

    symbol = ticker.strip().upper()
    if not _TICKER_RE.match(symbol):
        return _invalid_news_symbol(ticker)

    try:
        service = get_news_cache_service()
        feed = await service.get_ticker_news(symbol, limit, offset=offset)
    except Exception as e:
        # A known upstream failure (e.g. FMP_RATE_LIMITED) keeps its code; anything else is a
        # typed body too, never a bare 500 (invariant #3). The helper logs.
        return _detail_error_response(e, ticker=symbol, step="news")

    # An outage with nothing stored must not read as "no news".
    outage = news_outage(feed, symbol)
    if outage is not None:
        return _detail_error_response(outage, ticker=symbol, step="news")
    return news_feed_from_payload(feed, ticker=symbol)


@router.post("/{ticker}/news/enrich", response_model=EnrichNewsResponse)
async def enrich_stock_news(
    ticker: str,
    body: Dict[str, Any],
    # Throttled: an unauthenticated caller could otherwise trigger up to
    # MAX_ENRICH_ARTICLE_IDS paid Gemini enrichments per request, unbounded.
    # Per-install for guests (X-Guest-Id); mirrors updates.py's enrich route.
    _rate: None = NewsEnrichRateLimit,
):
    """
    AI-enrich specific news articles on demand.

    Body: { "article_ids": ["uuid1", "uuid2", ...] }

    Only processes articles that haven't been enriched yet.
    Returns the enriched article data.
    """
    from app.services.news_cache_service import get_news_cache_service

    symbol = ticker.strip().upper()
    if not _TICKER_RE.match(symbol):
        return _invalid_news_symbol(ticker)

    raw_ids = body.get("article_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message="article_ids is required (non-empty list)",
            user_message="No articles were requested.",
            details={"ticker": symbol},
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
            details={"ticker": symbol, "count": len(ids)},
        )

    try:
        service = get_news_cache_service()
        enriched = await service.enrich_articles(symbol, ids)
    except Exception as e:
        logger.error(
            f"News enrichment failed for {symbol} ({len(ids)} ids): "
            f"{type(e).__name__}: {e}",
            exc_info=True,
        )
        return error_response_from_exception(e, ticker=symbol, step="stock_news_enrich")

    return EnrichNewsResponse(ticker=symbol, articles=news_articles_from_rows(enriched))


# ── Analyst analysis endpoint ─────────────────────────────────────

@router.get("/{ticker}/analyst-analysis", response_model=AnalystAnalysisResponse)
async def get_analyst_analysis(ticker: str):
    """
    Get comprehensive analyst analysis data for a ticker.

    Returns analyst consensus rating, price targets, rating distribution,
    momentum trends, and individual analyst actions (upgrades/downgrades).
    """
    ticker = ticker.upper()
    try:
        service = get_analyst_service()
        return await service.get_analysis(ticker)
    except HTTPException:
        raise
    except Exception as e:
        return _detail_error_response(e, ticker=ticker, step="analyst")


# ── Financials tab endpoints (earnings, growth, profit power, health check, ──
# ── revenue breakdown, signal of confidence) ──────────────────────────────

#: The user copy for an UNEXPECTED failure on one Financials card, by step. An unknown
#: exception classifies as REPORT_GENERATION_FAILED, whose registered copy ("The report
#: failed to generate") names a surface this is not. A KNOWN upstream code (FMP rate-limit /
#: outage, not-entitled, ticker-not-found) keeps its own registered copy.
_FINANCIALS_SECTION_NAMES: Dict[str, str] = {
    "earnings": "earnings",
    "growth": "growth",
    "profit_power": "profit power",
    "health_check": "health check",
    "revenue_breakdown": "revenue breakdown",
    "signal_of_confidence": "signal of confidence",
}

#: The prefix every Financials service's `_validate_ticker` raises with. Matched on the
#: MESSAGE, not the class alone: a stray `float("n/a")` inside a build is also a
#: ValueError, and calling that an invalid ticker would send the user to fix a symbol that
#: is fine.
_INVALID_TICKER_PREFIX = "Invalid ticker symbol"


#: The other stock-detail routes that answer with the same typed body (2026-12-03): their
#: bare-string 502s were auto-retried twice by iOS (`APIClient` retries a `.serverError`
#: it cannot decode), so one cold failure of `/overview` cost up to THREE full cold builds
#: while every tab waited on it.
_DETAIL_SECTION_NAMES: Dict[str, str] = {
    "overview": "this stock's overview",
    "overview_core": "this stock's price",
    "quote": "this stock's quote",
    "analyst": "analyst ratings",
    "holders": "holders",
    "sentiment": "market sentiment",
    # Fired at t0 beside /overview since the parallel detail load (2026-12-03): a bare 5xx
    # here cost two blind iOS retries during the cold open, too.
    "stock_detail": "this stock",
    "news": "news for this stock",
    "chart-events": "chart events",
    "technical_analysis": "technical analysis",
    "technical_analysis_detail": "technical analysis",
    "extended_hours": "after-hours prices",
}


#: The first app version that keeps a stale-served detail section only ~60 s
#: (`ServerBuildTime.cacheCap`, which reads `as_of`). 1.03 / 1.04 keep every Holders 200 for
#: 24 h and every Financials 200 for 30 min, so a row served stale (holders up to 72 h old)
#: would sit on their screen for that long while the rebuild landed seconds later (review
#: 2026-12-03). They keep the strict path. FAIL CLOSED (`client_is_at_least`): no header or
#: an unreadable one is strict too. Raise it if the as_of cap ships in a later version.
DETAIL_STALE_MIN_APP_VERSION = "1.05"


def _detail_allow_stale() -> bool:
    """Whether THIS request's caller may be served a stale detail section."""
    return client_is_at_least(DETAIL_STALE_MIN_APP_VERSION)


def _financials_error_response(exc: Exception, *, ticker: str, step: str) -> JSONResponse:
    """The `APIErrorResponse` body for a failed Financials build (invariant #3).

    These six handlers used to raise ``HTTPException(502, "<X> service unavailable")``: a
    bare string iOS cannot decode, so APIClient retried it blind as `.serverError` (each
    retry a full uncached cold FMP fan-out) and the tab could never say why. A typed body is
    not auto-retried; the Financials tab now owns the retry (its failure card / notice).
    """
    return _detail_error_response(exc, ticker=ticker, step=step, log_tag="financials")


def _detail_error_response(
    exc: Exception, *, ticker: str, step: str, log_tag: str = "stock-detail"
) -> JSONResponse:
    """The typed `APIErrorResponse` for any failed stock-detail route (invariant #3).

    Shared by the six Financials handlers (through `_financials_error_response`) and by
    overview, overview core, quote, analyst, holders and sentiment.
    """
    if isinstance(exc, ValueError) and str(exc).startswith(_INVALID_TICKER_PREFIX):
        # Stays a 400 (the route's long-standing status), now with a typed code.
        logger.info("[%s] %s rejected %r: %s", log_tag, step, ticker, exc)
        return make_error_response(
            ErrorCode.TICKER_NOT_FOUND,
            status_code=400,
            message=f"{type(exc).__name__}: {exc}"[:300],
            details={"ticker": ticker, "step": step},
        )

    known = upstream_error_response(exc, ticker=ticker, step=step)
    if known is not None:
        # A classified upstream failure (FMP 429 / outage …): expected, no stack needed.
        logger.warning(
            "[%s] %s failed for %s (upstream): %s: %s",
            log_tag, step, ticker, type(exc).__name__, exc,
        )
        return known

    logger.error(
        "[%s] %s failed for %s (unexpected): %s: %s",
        log_tag, step, ticker, type(exc).__name__, exc,
        exc_info=True,
    )
    _code, status_code = classify_exception(exc)
    # `error_body_from_exception` REDACTS before truncating (an httpx message can carry the
    # FMP key in its URL) — never build `message` / `details.underlying` from `str(exc)` here.
    body = error_body_from_exception(exc, ticker=ticker, step=step)
    section = _FINANCIALS_SECTION_NAMES.get(step) or _DETAIL_SECTION_NAMES.get(step, "this section")
    body["user_message"] = f"We couldn't load {section} right now. Please try again."
    return JSONResponse(status_code=status_code, content=body)


# ── Earnings endpoint ────────────────────────────────────────────

@router.get("/{ticker}/earnings", response_model=EarningsResponse)
async def get_earnings(
    ticker: str, _fanout: None = MarketFanoutHeavyRateLimit,
    _app_version: None = Depends(capture_client_app_version),
):
    """
    Get quarterly earnings data (EPS & Revenue actuals vs estimates),
    price overlay, and next earnings date.
    """
    ticker = ticker.upper()
    try:
        service = get_earnings_service()
        return await service.get_earnings(ticker, allow_stale=_detail_allow_stale())
    except HTTPException:
        raise
    except Exception as e:
        return _financials_error_response(e, ticker=ticker, step="earnings")


# ── Growth endpoint ──────────────────────────────────────────────

# The chat-only series (capex, operating cash flow — 2026-11-14) never go to the app: no chart
# draws them and iOS's DTO ignores them, so sending them was ~25 KB of dead weight per call.
@router.get("/{ticker}/growth", response_model=GrowthResponse,
            response_model_exclude=set(GROWTH_CHAT_ONLY_SERIES))
async def get_growth(
    ticker: str, _fanout: None = MarketFanoutRateLimit,
    _app_version: None = Depends(capture_client_app_version),
):
    """Get growth data (EPS & Revenue YoY growth with sector comparison)."""
    ticker = ticker.upper()
    try:
        service = get_growth_service()
        return await service.get_growth(ticker, allow_stale=_detail_allow_stale())
    except HTTPException:
        raise
    except Exception as e:
        return _financials_error_response(e, ticker=ticker, step="growth")


# ── Profit Power endpoint ────────────────────────────────────────

@router.get("/{ticker}/profit-power", response_model=ProfitPowerResponse)
async def get_profit_power(
    ticker: str, _fanout: None = MarketFanoutRateLimit,
    _app_version: None = Depends(capture_client_app_version),
):
    """Get profit power data (margin metrics with sector average net margin)."""
    ticker = ticker.upper()
    try:
        service = get_profit_power_service()
        return await service.get_profit_power(ticker, allow_stale=_detail_allow_stale())
    except HTTPException:
        raise
    except Exception as e:
        # An invalid symbol (ValueError from `_validate_ticker`) answers a typed 400 inside.
        return _financials_error_response(e, ticker=ticker, step="profit_power")


# ── Health Check endpoint ────────────────────────────────────────

@router.get("/{ticker}/health-check", response_model=HealthCheckResponse)
async def get_health_check(
    ticker: str, _fanout: None = MarketFanoutRateLimit,
    _app_version: None = Depends(capture_client_app_version),
):
    """Get health check data (financial ratio analysis vs sector benchmarks)."""
    ticker = ticker.upper()
    try:
        service = get_health_check_service()
        resp = await service.get_health_check(ticker, allow_stale=_detail_allow_stale())
    except HTTPException:
        raise
    except Exception as e:
        # An invalid symbol (ValueError from `_validate_ticker`) answers a typed 400 inside.
        return _financials_error_response(e, ticker=ticker, step="health_check")
    # Outside the try: a fault in the old-app gate must never pass for a failed data load.
    return _health_check_for_old_app(resp, ticker)


# The `degraded` reasons that leave a Health Check's rating WHOLE, as the app reads them (iOS
# `TickerDetailViewModel.nonDataLegReasons` without "profile"): a failed peer lookup (the rows are
# judged on absolute bands, and every build says "Peer comparison temporarily unavailable."),
# nothing scored, or a statement the company never filed. Any OTHER reason — a failed data leg, or
# "profile" (the industry gate and every peer median are lost) — leaves a rating over the rows
# that survived, which only 1.06 and later label partial (`healthCheckIsDegraded`).
_HC_WHOLE_RATING_REASONS = frozenset({
    "benchmarks", "no_metrics", "cash_flow_row", "cash_flow_statement_missing",
})

# Added to an old app's copy: 1.01 to 1.05 read every reason outside their own five as a failed
# data leg, so a copy that scores nothing reads to them as an OUTAGE (no card, or 1.05's earlier
# card from the phone; the tab's "couldn't load" retry notice) — never as the company's own empty
# answer, which would also clear that earlier card and offer no retry.
HC_OLD_APP_WITHHELD_REASON = "rating_withheld"


def _health_check_for_old_app(resp: Any, ticker: str) -> Any:
    """``resp`` as an app build before `HEALTH_CHECK_PARTIAL_LABEL_MIN_APP_VERSION` may see it (2026-12-24).

    1.01 to 1.05 never read `degraded` for the rating: a build that lost a data leg or its profile
    (served from memory for minutes, never stored) rates only the rows it still has, and they draw
    "[2/2] Excellent" as the company's complete rating — where the whole build reads "[2/7]
    Caution" — and repeat it to Cay AI as the screen's context. No payload lets them keep the card
    and stay honest, so a caller from 1.01 up to (not including) 1.06 whose `degraded` names any
    reason outside `_HC_WHOLE_RATING_REASONS` gets a COPY that scores nothing (no metrics, 0 of 0,
    "mix": what the service answers for nothing scored) and whose `degraded` also names
    `HC_OLD_APP_WITHHELD_REASON`, so those builds show their retry notice and draw no rating (it
    goes by `degraded` alone, as the app on main labels it, even where a failed leg fed no row).
    1.0
    has no empty-card guard (`HEALTH_CHECK_EMPTY_CARD_GUARD_MIN_APP_VERSION`) and is left alone; a
    missing or unreadable header is not an old app. Response time only: the service, its two cache
    tiers, the Financial Health snapshot, the report collector and chat keep the full answer, and
    the Tier-1 instance is never changed (`model_copy`). A non-model answer (a typed error
    response) passes as is.

    Never raises: a fault here logs at ERROR and answers ungated, today's answer."""
    try:
        if not isinstance(resp, HealthCheckResponse):
            return resp
        if not (client_is_older_than(HEALTH_CHECK_PARTIAL_LABEL_MIN_APP_VERSION)
                and client_is_at_least(HEALTH_CHECK_EMPTY_CARD_GUARD_MIN_APP_VERSION)):
            return resp
        reasons = list(resp.degraded or [])
        if all(reason in _HC_WHOLE_RATING_REASONS for reason in reasons):
            return resp
        withheld = resp.model_copy(update={
            "metrics": [], "passed_count": 0, "total_count": 0, "overall_rating": "mix",
            "degraded": reasons + [HC_OLD_APP_WITHHELD_REASON],
        })
    except Exception as e:  # noqa: BLE001 — a display gate never costs the caller the card
        logger.exception(
            "[hc-old-app-gate-failed] ticker=%s: %s: %s — answering ungated",
            ticker.upper(), type(e).__name__, e,
        )
        return resp
    logger.info(
        "[hc-old-app-partial-withheld] ticker=%s app=%s degraded=%s — no Health Check rating "
        "for an app that cannot label a partial one",
        ticker.upper(), client_app_version(), reasons,
    )
    return withheld


# ── Revenue breakdown endpoint ───────────────────────────────────

@router.get("/{ticker}/revenue-breakdown", response_model=RevenueBreakdownResponse)
async def get_revenue_breakdown(
    ticker: str, _fanout: None = MarketFanoutRateLimit,
    _app_version: None = Depends(capture_client_app_version),
):
    """
    Get revenue breakdown showing how the company makes money.

    Returns product-segment revenue sources plus cost of sales,
    operating expenses, and tax — the iOS "How [TICKER] Makes Money" section.
    """
    try:
        service = get_revenue_breakdown_service()
        # Segment names as a reader sees them ("Wafer [member]" → "Wafer"), the report's rule;
        # a copy — the cached response keeps the raw keys the report collector matches on.
        return display_revenue_breakdown(
            await service.get_revenue_breakdown(ticker, allow_stale=_detail_allow_stale())
        )
    except HTTPException:
        raise
    except Exception as e:
        # An invalid symbol (ValueError from `_validate_ticker`) answers a typed 400 inside.
        return _financials_error_response(e, ticker=ticker.upper(), step="revenue_breakdown")


# ── Signal of Confidence endpoint ────────────────────────────────

@router.get("/{ticker}/signal-of-confidence", response_model=SignalOfConfidenceResponse)
async def get_signal_of_confidence(
    ticker: str, _fanout: None = MarketFanoutHeavyRateLimit,
    _app_version: None = Depends(capture_client_app_version),
):
    """
    Get signal of confidence data (dividends, buybacks, shares outstanding).

    Returns per-quarter shareholder yield data plus a trailing-12-month summary
    and optional dividend info — the iOS "Signal of Confidence" section.
    """
    try:
        service = get_signal_of_confidence_service()
        resp = await service.get_signal_of_confidence(ticker, allow_stale=_detail_allow_stale())
    except HTTPException:
        raise
    except Exception as e:
        # An invalid symbol (ValueError from `_validate_ticker`) answers a typed 400 inside.
        return _financials_error_response(e, ticker=ticker.upper(), step="signal_of_confidence")
    # Outside the try: a fault in the old-app gate must never pass for a failed data load.
    return _soc_for_old_app(resp, ticker)


def _soc_for_old_app(resp: Any, ticker: str) -> Any:
    """``resp`` as an app build before `SOC_UNKNOWN_YIELDS_MIN_APP_VERSION` may see it (2026-12-24).

    1.01 to 1.04 never read `summary.yields_known`: for yields that could not be worked out they
    draw "Dividend Status: Fair" and a red "Buyback Status: Low" beside "0.00%" (the server's
    "N/A" verdict maps to those cases; the yields are 0.0 placeholders), and repeat it to Cay AI as
    the screen's context. No payload lets them keep the card and stay honest, so a caller from
    1.01 up to (not including) 1.05 gets a COPY with no data points and no dividend info: those
    builds hide an empty card (and its chat context) and show "Couldn't load" only for a real
    failed leg in `degraded`, which is kept as it is, with `summary`. 1.0 has no empty-card guard
    (`SOC_EMPTY_CARD_GUARD_MIN_APP_VERSION`) and is left alone; a missing or unreadable header is
    not an old app. Response time only: the service, its two cache tiers, the report collector
    and chat keep the full answer, and the Tier-1 instance is never changed (`model_copy`). A
    non-model answer (a typed error response) passes as is.

    Never raises: a fault here logs at ERROR and answers ungated, today's answer."""
    try:
        if not isinstance(resp, SignalOfConfidenceResponse):
            return resp
        if not (client_is_older_than(SOC_UNKNOWN_YIELDS_MIN_APP_VERSION)
                and client_is_at_least(SOC_EMPTY_CARD_GUARD_MIN_APP_VERSION)):
            return resp
        if getattr(resp.summary, "yields_known", None) is not False:
            return resp
        hidden = resp.model_copy(update={"data_points": [], "dividend_info": None})
    except Exception as e:  # noqa: BLE001 — a display gate never costs the caller the card
        logger.exception(
            "[soc-old-app-gate-failed] ticker=%s: %s: %s — answering ungated",
            ticker.upper(), type(e).__name__, e,
        )
        return resp
    logger.info(
        "[soc-old-app-yields-hidden] ticker=%s app=%s degraded=%s — no Signal of Confidence "
        "series for an app that cannot draw unknown yields",
        ticker.upper(), client_app_version(), list(resp.degraded or []),
    )
    return hidden


def _plausible_percent_institutional(
    inst_summary: Any, percent_insiders: Any, ticker: str = "", company_shares: Any = None,
) -> Optional[float]:
    """The detail card's "% Held Inst.", or None when the 13F roll-up is implausible.

    Accepts the summary as FMP returns it (a one-row list) or already unwrapped (a dict).
    None (omitted from the payload → iOS renders "--") is the honest answer for an
    aggregate above 100% beside a near-zero insider block — the same gate the Holders tab
    applies, so the two tabs can never disagree by "100.0%". Also for one that FMP divided by far
    fewer shares than the company has (`ownership_scale`): the Holders tab states it over the
    company's own count, which takes the price history this route does not read.
    """
    inst_row: Dict[str, Any] = {}
    if isinstance(inst_summary, list) and inst_summary:
        inst_row = inst_summary[0] if isinstance(inst_summary[0], dict) else {}
    elif isinstance(inst_summary, dict):
        inst_row = inst_summary
    own_pct = inst_row.get("ownershipPercent") if inst_row else None
    if own_pct is None:
        return None
    try:
        own_val = float(own_pct)
    except (TypeError, ValueError):
        own_val = float("nan")
    insiders_val = float(percent_insiders) if isinstance(percent_insiders, (int, float)) else 0.0
    counted = ownership_count(inst_row.get("numberOf13Fshares"), own_val)
    if (_institutional_pct_plausible(own_val, insiders_val)
            and ownership_scale(counted, company_shares) is None):
        return own_val
    logger.warning(
        "[holders-inst-implausible] %s: percent_institutional=%r omitted (insiders=%.2f%%, "
        "a share of %r shares, the company has %r)",
        ticker, own_pct, insiders_val, counted, company_shares,
    )
    return None


# ── Holders endpoint ─────────────────────────────────────────────

@router.get("/{ticker}/holders", response_model=HoldersResponse)
async def get_holders(
    ticker: str, user: dict = Depends(get_watchlist_identity),
    _app_version: None = Depends(capture_client_app_version),
):
    """
    Get shareholder breakdown, smart money flow, and recent activities.

    Returns ownership distribution (insiders/institutions/public),
    top 10 owners, recent institutional and insider trading activity —
    the iOS "Holders" tab.

    The Congress segment (Smart Money picker + the Congress rows of Recent
    Activities) is Pro/Max: a Free caller receives it EMPTY with
    ``congress_locked=true`` — the same floor `/signals/{kind}/{ticker}` and the
    whale profile apply to the same congressional rows. `get_watchlist_identity`
    composes with the router-level sign-in guard; there is no guest branch.
    """
    try:
        service = get_holders_service()
        return await service.get_holders_for_tier(
            ticker, tier=user.get("tier"), allow_stale=_detail_allow_stale(),
        )
    except HTTPException:
        raise
    except Exception as e:
        # An invalid symbol stays a 400 (typed TICKER_NOT_FOUND); any other ValueError
        # is a build failure, never blamed on the user's symbol.
        return _detail_error_response(e, ticker=ticker.upper(), step="holders")


# ── Sentiment analysis endpoint ──────────────────────────────────

@router.get("/{ticker}/sentiment", response_model=SentimentAnalysisResponse)
async def get_sentiment_analysis(ticker: str):
    """
    Get sentiment analysis / market mood data for a ticker.

    Aggregates AI-analyzed news sentiment and social media sentiment
    to produce a 0-100 mood score with 24H and 7D breakdowns.
    """
    ticker = ticker.upper()
    try:
        service = get_sentiment_service()
        return await service.get_sentiment(ticker)
    except HTTPException:
        raise
    except Exception as e:
        return _detail_error_response(e, ticker=ticker, step="sentiment")


# ── Technical analysis endpoints ──────────────────────────────

@router.get("/{ticker}/technical-analysis", response_model=TechnicalAnalysisResponse)
async def get_technical_analysis(ticker: str):
    """
    Get technical analysis gauge data for a ticker.

    Computes up to 18 technical indicators (10 moving averages + 8 oscillators;
    13 for a coin, whose CoinGecko history has no high/low — the five range oscillators
    are omitted, never fabricated)
    on both daily and weekly timeframes, producing a 0-1 gauge value
    and signal (Strong Sell to Strong Buy).
    """
    ticker = ticker.upper()
    try:
        service = get_technical_analysis_service()
        return await service.get_analysis(ticker)
    except HTTPException:
        raise
    except FMPException as e:
        # Typed upstream failures keep their own code — `FMPNotEntitledException` maps to
        # `FMP_NOT_ENTITLED` (409), which iOS already branches on to render a permanent
        # "not covered" state.
        #
        # 🔴 These used to be swallowed by the bare `except Exception` below and flattened
        # to a generic 502 "service unavailable", so a screen that can NEVER have technical
        # analysis (Crude Oil and Natural Gas are priced from FRED daily series — one value
        # per day, no OHLCV) rendered a retry button that could not succeed.
        logger.info(
            "Technical analysis refused for %s (%s): %s", ticker, type(e).__name__, e,
        )
        return error_response_from_exception(e, ticker=ticker, step="technical_analysis")
    except Exception as e:
        # Typed (invariant #3): a bare-string 502 was retried twice by iOS during the cold
        # open. `_detail_error_response` logs with the stack.
        return _detail_error_response(e, ticker=ticker, step="technical_analysis")


@router.get("/{ticker}/chart-events")
async def get_chart_events(ticker: str):
    """
    Get earnings dates for chart markers.

    Returns list of dates (yyyy-MM-dd) so the frontend can render
    "E" (earnings) markers on the price chart.

    A failed FMP read is a typed error body, never 200 with no dates: the app caches a 200
    for 24 h, so an empty answer from a 429 erased the markers for the day. Served through
    `chart_events_service` (process cache, `_inflight` dedup).
    """
    from app.services.chart_events_service import get_earnings_dates

    ticker = _validate_ticker(ticker)
    fmp = get_fmp_client()
    try:
        earnings_dates = await get_earnings_dates(fmp, ticker)

        logger.info(
            f"Chart events for {ticker}: {len(earnings_dates)} earnings"
        )
        return {
            "earnings_dates": earnings_dates,
            "dividend_dates": [],  # Kept for backward compatibility
        }
    except HTTPException:
        raise
    except Exception as e:
        # Same contract as the sibling `/chart` handler: a typed upstream failure (rate
        # limit, entitlement, timeout) keeps its ErrorCode, and an unexpected one is a typed
        # body too, never a bare 502. The helper logs.
        return _detail_error_response(e, ticker=ticker, step="chart-events")


@router.get(
    "/{ticker}/technical-analysis/detail",
    response_model=TechnicalAnalysisDetailResponse,
)
async def get_technical_analysis_detail(ticker: str):
    """
    Get detailed technical analysis breakdown for a ticker.

    Returns individual indicator values and signals, pivot points,
    volume analysis, Fibonacci retracement, and support/resistance levels.
    """
    ticker = ticker.upper()
    try:
        service = get_technical_analysis_service()
        return await service.get_analysis_detail(ticker)
    except HTTPException:
        raise
    except FMPException as e:
        # Same contract as the gauge route above: a typed refusal keeps its own code
        # (`FMP_NOT_ENTITLED` → 409, permanent, no retry) instead of flattening to a 502
        # that invites a retry loop. This route was the "fixed 1 of 2 copies" sibling.
        logger.info(
            "Technical analysis detail refused for %s (%s): %s", ticker, type(e).__name__, e,
        )
        return error_response_from_exception(
            e, ticker=ticker, step="technical_analysis_detail",
        )
    except Exception as e:
        return _detail_error_response(e, ticker=ticker, step="technical_analysis_detail")
