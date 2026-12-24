"""
Tracking Endpoints — Assets feed + Portfolio holdings CRUD + Insights.

After the holdings/watchlist merge, all holding data lives on the
``watchlist_items`` table. The Portfolio Insights feature is opt-in: a user's
watchlist row counts toward insights only when ``shares`` or ``market_value``
is set on it.

Routes:
  GET    /tracking/assets               → TrackingFeedResponse
  GET    /tracking/holdings             → List[PortfolioHoldingResponse]
  POST   /tracking/holdings             → PortfolioHoldingResponse
  PUT    /tracking/holdings/{ticker}    → PortfolioHoldingResponse
  DELETE /tracking/holdings/{ticker}    → message
  PUT    /tracking/assets/holdings      → bulk-update {shares, market_value}
                                          across many watchlist rows in one
                                          call (used by the iOS config sheet)
  GET    /tracking/portfolio-insights   → Optional[PortfolioInsightsResponse]
  GET    /tracking/earnings/{ticker}/live → EarningsLiveResponse (the Alerts sheet's
                                          live results; polled as the response's
                                          `poll_seconds` asks)
"""

from fastapi import APIRouter, Depends
from supabase import Client
from typing import List, Optional
from datetime import date
import asyncio
import logging
import re

from app.api.error_response import (
    ErrorCode,
    error_response_from_exception,
    make_error_response,
)
from app.config import settings
from app.core.client_app_version import capture_client_app_version
from app.database import get_supabase
from app.dependencies import StandardRateLimit, get_watchlist_identity
from app.integrations.fmp import get_fmp_client
from app.schemas.tracking import (
    EarningsLiveResponse,
    TrackingFeedResponse,
    AddHoldingRequest,
    UpdateHoldingRequest,
    PortfolioHoldingResponse,
    PortfolioInsightsResponse,
    BulkHoldingUpdateItem,
)
from app.services._classification_common import classification_from_profile
from app.services.asset_class import (
    WIRE_CLASSES,
    canonical_stored_symbol,
    declared_wire_class,
    profile_is_fund,
    stored_asset_type,
    uses_coingecko_price,
)
from app.services.crypto_names import crypto_display_name
from app.services.portfolio_insights_service import PortfolioInsightsService
from app.services.tracking_congress_gate import gate_congress_trades
from app.services.tracking_service import (
    TrackingService,
    _ReportDateOutOfWindow,
    watchlist_is_full,
)
from app.utils.supabase_errors import is_transient_supabase_error
from app.services.price_service import price_source
from app.utils.supabase_async import sb_exec

logger = logging.getLogger(__name__)

router = APIRouter()


# ── Assets Feed ─────────────────────────────────────────────────────


@router.get("/assets", response_model=TrackingFeedResponse)
async def get_tracking_assets(
    user: dict = Depends(get_watchlist_identity),
    # Per-caller window on the most expensive read in the tab: one FMP call per watchlist
    # ticker for the sparkline and another for the insider alert on every cache miss.
    # iOS polls this at 2/min; 60/min is a scripted loop, not a user.
    _rate: None = StandardRateLimit,
    # Records X-App-Version for TRACKING_FEED_REASK_MIN_APP_VERSION: an app that never
    # re-asks for a partial feed gets a longer wait (`tracking_service._feed_budget_seconds`).
    _app_version: None = Depends(capture_client_app_version),
):
    """Get enriched watchlist with real-time prices, sparklines, and alerts.

    An unreadable watchlist surfaces as 503 WATCHLIST_UNAVAILABLE rather than a
    successful empty feed: the iOS Assets tab purges any portfolio ticker missing
    from this response, so "couldn't read" MUST be distinguishable from "you have
    nothing" or a datastore blip permanently deletes the user's portfolios.

    Congress trades on the "Whales Bought / Sold" cards are Pro/Max
    (`entitlements.congress_holders_unlocked`): a locked plan gets the feed without
    them (`tracking_congress_gate`).
    """
    service = TrackingService()
    try:
        feed = await service.get_tracking_feed(user["id"])
        # Per request, AFTER every cache layer the feed came through (the 30 s per-user
        # cache, an in-flight join, the leader's own build): none of them knows the plan,
        # so a gate inside the build would serve an upgrade or downgrade late. Copy on
        # read; the cached feed is shared. Inside the `try`: a gate failure answers an
        # error, never the ungated feed.
        return gate_congress_trades(feed, user.get("tier"), user_id=user["id"])
    except Exception as e:
        # SINGLE Sentry reporter for this route. `tracking_service` deliberately does
        # not log (see its comment): it used to logger.exception the raw postgrest
        # APIError and then this handler re-logged the WatchlistUnavailableError with
        # exc_info, so one Supabase blip opened TWO Sentry issues that always moved
        # together.
        #
        # A transient datastore blip is WARNING — it is handled (already retried in
        # the service) and surfaced to the client as a retryable 503, not an incident.
        # Anything else is a genuine bug: ERROR with a stack.
        # is_transient_supabase_error unwraps __cause__, so it reads the .code off the
        # postgrest APIError underneath the WatchlistUnavailableError wrapper.
        if is_transient_supabase_error(e):
            logger.warning(
                "Tracking feed unavailable for user %s (transient datastore blip): %s: %s",
                user["id"], type(e).__name__, e,
            )
        else:
            logger.error(
                "Tracking feed failed for user %s: %s: %s",
                user["id"], type(e).__name__, e, exc_info=True,
            )
        return error_response_from_exception(e, step="tracking_feed")


# ── Portfolio Holdings CRUD ─────────────────────────────────────────


@router.get("/holdings", response_model=List[PortfolioHoldingResponse])
async def get_holdings(
    user: dict = Depends(get_watchlist_identity),
):
    """Get current user's portfolio holdings.

    For rows with ``shares`` set, ``market_value`` is recomputed from the
    current FMP price so the diversification score stays accurate as the
    market moves. Static rows (shares NULL) keep their stored value.
    """
    service = PortfolioInsightsService()
    return await service.get_holdings(user["id"])


@router.post("/holdings", response_model=PortfolioHoldingResponse)
async def add_holding(
    request: AddHoldingRequest,
    user: dict = Depends(get_watchlist_identity),
    supabase: Client = Depends(get_supabase),
):
    """Add or upsert a portfolio holding on the user's watchlist.

    Creates the watchlist row if it doesn't exist yet (so this works as a
    one-shot "add to portfolio + watchlist") and stamps it with shares /
    market_value. Sector / country / company_name are auto-enriched from the
    FMP company profile when available.
    """
    if request.shares is None and request.market_value is None:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message="Provide either `shares` or `market_value`.",
            user_message="Enter a share count or a dollar amount for this holding.",
        )
    if request.shares is not None and request.shares <= 0:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message="`shares` must be positive.",
            user_message="Shares must be a positive number.",
        )
    if request.market_value is not None and request.market_value < 0:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message="`market_value` cannot be negative.",
            user_message="Amount can't be negative.",
        )

    # Canonicalise, exactly as `POST /watchlist` and the price-alert create do. Without
    # this, "BTC" + asset_type="crypto" writes a BARE row alongside the pair-form row —
    # re-creating the ambiguity migration 160 removed, through ordinary use. A bare coin
    # ticker is also a real listed security for seven of the sixteen (BTC is the Grayscale
    # ETF, SOL is Emeren Group), so the two spellings must stay distinct.
    ticker = canonical_stored_symbol(request.ticker, request.asset_type)
    if ticker != request.ticker.upper():
        logger.info(
            "[Tracking] normalised %s -> %s (asset_type=%s) so the row is unambiguous",
            request.ticker, ticker, request.asset_type,
        )

    # Row cap, the same check `POST /watchlist` runs: this upserts the SAME table, so a
    # cap on that route alone is bypassable here. Counted excluding this ticker, so
    # editing a holding that already exists is never refused. Before the FMP calls.
    if (await asyncio.to_thread(watchlist_is_full, supabase, user["id"], ticker)):
        cap = int(settings.WATCHLIST_MAX_ITEMS or 0)
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message=f"watchlist for user {user['id']} is at the {cap}-row cap; refused {ticker}",
            user_message=(
                f"Your watchlist is full ({cap} tickers). Remove one to add another."
            ),
            details={"max": cap},
        )

    # Enrich with FMP profile + current price. The profile also seeds the
    # diversification signals (industry / market_cap / beta) so Portfolio
    # Insights has them without a second lazy fetch. Everything here starts
    # unset so that ONLY values we actually resolve get written to the row —
    # a failed/partial FMP fetch during a re-add must not overwrite good
    # enrichment already stored (the "$0.00 / Other-sector after re-add" bug).
    resolved_company_name: Optional[str] = request.company_name or None
    classification: dict = {}
    current_price: Optional[float] = None
    # FMP's profile POSITIVELY says the symbol is a fund (see `POST /watchlist`).
    profile_says_fund = False
    try:
        # A coin is priced by CoinGecko and has no FMP company profile — `profile?symbol=
        # DOGEUSD` is crypto data outside the Order Form and never carries a sector. Same
        # gate as `POST /watchlist`; before it, a pair-form coin still hit FMP's profile
        # before its quote.
        if uses_coingecko_price(ticker):
            # `company_name` is NOT NULL on the row, and a coin has no profile to name it
            # from — the same display-name map `POST /watchlist` uses.
            if not resolved_company_name:
                resolved_company_name = crypto_display_name(ticker) or ticker
        else:
            fmp = get_fmp_client()
            profile = await fmp.get_company_profile(ticker)
            if profile:
                if not resolved_company_name:
                    resolved_company_name = profile.get("companyName") or None
                classification = classification_from_profile(profile)
                profile_says_fund = profile_is_fund(profile)
        if request.shares is not None and request.market_value is None:
            quote = await price_source().get_quote(ticker)
            if quote and quote.get("price"):
                current_price = float(quote["price"])
    except Exception as e:
        logger.warning("Could not enrich holding for %s from FMP: %s", ticker, e)

    data: dict = {
        "user_id": user["id"],
        "ticker": ticker,
        "shares": request.shares,
    }
    # Persist only resolved enrichment — an omitted key leaves the existing
    # column untouched on upsert (vs. clobbering it with None/'US').
    #
    # `asset_type` follows the same rule: a declared wire class, else a SPECIFIC derived
    # class, else nothing. This used to write `request.asset_type or "Stock"`, so an
    # undeclared holdings post for an existing ('DOGEUSD', 'crypto') row upserted the
    # capitalised column default over the migrated value — the one writer that undid
    # migration 160's backfill (routing survived only via the symbol-suffix rule).
    asset_type = stored_asset_type(ticker, request.asset_type)
    if asset_type is None and profile_says_fund:
        # Nothing declared, a stock-looking symbol, a profile that says fund: store "etf"
        # (never over a DECLARED class, which tells same-ticker assets apart). Otherwise
        # the portfolio quality mix rated the fund as a company on every tap.
        asset_type = "etf"
    if asset_type is not None:
        data["asset_type"] = asset_type
    if resolved_company_name is not None:
        data["company_name"] = resolved_company_name
    data.update(classification)
    # market_value: the user's explicit amount, or shares×live price when both
    # are known. When shares is set but the price couldn't be fetched, OMIT it
    # rather than persisting a misleading 0.0 (which would show $0.00 and count
    # as a zero-weight position) or clobbering a previously stored value.
    if request.market_value is not None:
        data["market_value"] = request.market_value
    elif request.shares is not None and current_price is not None:
        data["market_value"] = request.shares * current_price

    result = (
        (await sb_exec(
            supabase.table("watchlist_items")
            .upsert(data, on_conflict="user_id,ticker")
        ))
    )
    row = result.data[0] if result.data else data
    # News-tone chart: queue the ticker's 90-day sentiment backfill. Never raises, time-boxed,
    # a no-op when already covered or while SENTIMENT_BACKFILL_ENABLED is false.
    from app.services.news_sentiment_backfill_service import nudge_backfill

    await nudge_backfill(supabase, [data.get("ticker")])
    return _row_to_holding(row)


@router.put("/holdings/{ticker}", response_model=PortfolioHoldingResponse)
async def update_holding(
    ticker: str,
    request: UpdateHoldingRequest,
    user: dict = Depends(get_watchlist_identity),
    supabase: Client = Depends(get_supabase),
):
    """Update shares / market_value / asset_type on an existing watchlist row."""
    updates: dict = {}
    if request.shares is not None:
        if request.shares <= 0:
            return make_error_response(
                ErrorCode.INVALID_INPUT,
                message="`shares` must be positive.",
                user_message="Shares must be a positive number.",
            )
        updates["shares"] = request.shares
    if request.market_value is not None:
        if request.market_value < 0:
            return make_error_response(
                ErrorCode.INVALID_INPUT,
                message="`market_value` cannot be negative.",
                user_message="Amount can't be negative.",
            )
        updates["market_value"] = request.market_value
    if request.asset_type is not None:
        # Same vocabulary as the insert: a client cannot persist "Crypto"/"Stock" verbatim.
        # A declared value OUTSIDE the vocabulary is refused rather than dropped — dropping
        # it answered "Nothing to update." to a request that did send a field.
        # A declared "fund" is "etf" (what the app opens it as); anything else unknown is
        # refused, never dropped.
        declared = declared_wire_class(request.asset_type)
        if declared is None:
            return make_error_response(
                ErrorCode.INVALID_INPUT,
                message=f"`asset_type` must be one of {sorted(WIRE_CLASSES)}; got {request.asset_type!r}.",
                user_message="That asset type isn't recognised.",
                details={"accepted": ", ".join(sorted(WIRE_CLASSES))},
            )
        updates["asset_type"] = declared

    if not updates:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message="No fields to update.",
            user_message="Nothing to update.",
        )

    # Resolve RAW first, then the canonical form — never canonical-only.
    #
    # This is a LOOKUP, not a create, and after migration 160 the two spellings name
    # DIFFERENT assets: "BTC" is the Grayscale Bitcoin Mini Trust ETF, "BTCUSD" is Bitcoin.
    # Canonicalising unconditionally would make a holder of the ETF unable to edit their own
    # row (404), while raw-only leaves a client that still says "BTC" for the coin unable to
    # edit theirs. Trying raw and then canonical is correct for both, because only one of the
    # two rows can exist per user per spelling.
    raw_ticker = ticker.upper()
    canonical = canonical_stored_symbol(raw_ticker, request.asset_type)
    result = (
        (await sb_exec(
            supabase.table("watchlist_items")
            .update(updates)
            .eq("user_id", user["id"])
            .eq("ticker", raw_ticker)
        ))
    )
    if not result.data and canonical != raw_ticker:
        logger.info(
            "[Tracking] no %s row for user=%s — retrying as %s",
            raw_ticker, user["id"], canonical,
        )
        result = (
            (await sb_exec(
                supabase.table("watchlist_items")
                .update(updates)
                .eq("user_id", user["id"])
                .eq("ticker", canonical)
            ))
        )

    if not result.data:
        return make_error_response(
            ErrorCode.TICKER_NOT_FOUND,
            status_code=404,
            message=f"Holding not found for {ticker.upper()}",
            user_message="That holding is no longer in your portfolio.",
        )

    return _row_to_holding(result.data[0])


@router.delete("/holdings/{ticker}")
async def delete_holding(
    ticker: str,
    user: dict = Depends(get_watchlist_identity),
    supabase: Client = Depends(get_supabase),
):
    """Clear holding values on a watchlist row.

    The row stays on the user's watchlist (price feed + alerts continue) but
    is excluded from Portfolio Insights until they re-enter shares or value.
    To remove the ticker from the watchlist entirely, call
    ``DELETE /api/v1/watchlist`` instead.
    """
    # Raw first, then the canonical spelling — same rule as the PUT above. This used to
    # match one spelling and answer "Holding cleared" on zero rows: a coin's row is
    # "BTCUSD", so clearing "BTC" was a silent no-op.
    raw_ticker = ticker.upper()
    canonical = canonical_stored_symbol(raw_ticker, None)
    result = (
        (await sb_exec(
            supabase.table("watchlist_items")
            .update({"shares": None, "market_value": None})
            .eq("user_id", user["id"])
            .eq("ticker", raw_ticker)
        ))
    )
    if not result.data and canonical != raw_ticker:
        result = (
            (await sb_exec(
                supabase.table("watchlist_items")
                .update({"shares": None, "market_value": None})
                .eq("user_id", user["id"])
                .eq("ticker", canonical)
            ))
        )
    if not result.data:
        logger.warning(
            "[Tracking] delete_holding matched no row for %s (nor %s) user=%s",
            raw_ticker, canonical, user["id"],
        )
        return make_error_response(
            ErrorCode.TICKER_NOT_FOUND,
            status_code=404,
            message=f"Holding not found for {raw_ticker}",
            user_message="That holding is no longer in your portfolio.",
        )

    return {"message": "Holding cleared"}


# ── Bulk holdings update (Portfolio Insights config sheet) ──────────


@router.put("/assets/holdings")
async def bulk_update_holdings(
    items: List[BulkHoldingUpdateItem],
    user: dict = Depends(get_watchlist_identity),
    supabase: Client = Depends(get_supabase),
):
    """Update shares / market_value across many watchlist rows in a single call.

    Used by the iOS Portfolio Insights config sheet, which lets the user fill
    in (or clear) values for every ticker on their watchlist at once.

    A row with both ``shares`` and ``market_value`` set to ``null`` is treated
    as a clear — those values are wiped on the matching watchlist row, and the
    ticker stops counting toward insights. Tickers not present in the user's
    watchlist are silently ignored (the config sheet should never send those).
    """
    if not items:
        return {"message": "No items provided", "updated": 0}

    updated = 0
    errors: List[str] = []
    for item in items:
        ticker = item.ticker.upper()
        if item.shares is not None and item.shares <= 0:
            errors.append(f"{ticker}: `shares` must be positive")
            continue
        if item.market_value is not None and item.market_value < 0:
            errors.append(f"{ticker}: `market_value` cannot be negative")
            continue

        updates = {
            "shares": item.shares,
            "market_value": item.market_value,
        }
        # Raw first, then the canonical spelling (a coin's row is "BTCUSD").
        raw_ticker = ticker
        canonical = canonical_stored_symbol(raw_ticker, None)
        result = (
            (await sb_exec(
                supabase.table("watchlist_items")
                .update(updates)
                .eq("user_id", user["id"])
                .eq("ticker", raw_ticker)
            ))
        )
        if not result.data and canonical != raw_ticker:
            result = (
                (await sb_exec(
                    supabase.table("watchlist_items")
                    .update(updates)
                    .eq("user_id", user["id"])
                    .eq("ticker", canonical)
                ))
            )
        if result.data:
            updated += 1

    if errors:
        # Surface validation problems but keep partial success — better than
        # rejecting the whole save because one row had a typo.
        return {
            "message": "Bulk update completed with errors",
            "updated": updated,
            "errors": errors,
        }
    return {"message": "Bulk update completed", "updated": updated}


def _row_to_holding(row: dict) -> PortfolioHoldingResponse:
    return PortfolioHoldingResponse(
        id=str(row.get("id", "")),
        ticker=row["ticker"],
        company_name=row.get("company_name") or row["ticker"],
        market_value=float(row.get("market_value") or 0),
        shares=float(row["shares"]) if row.get("shares") is not None else None,
        sector=row.get("sector"),
        asset_type=row.get("asset_type") or "Stock",
        country=row.get("country") or "US",
    )


# ── Portfolio Insights ──────────────────────────────────────────────


@router.get(
    "/portfolio-insights",
    response_model=Optional[PortfolioInsightsResponse],
)
async def get_portfolio_insights(
    user: dict = Depends(get_watchlist_identity),
):
    """Server-computed Portfolio Insights — diversification score, sector
    breakdown, and sub-scores. Returns ``null`` when the user has fewer than
    the minimum holdings required for a meaningful score.
    """
    service = PortfolioInsightsService()
    return await service.compute_insights(user["id"])


# ── Live earnings results ───────────────────────────────────────────

# A listed equity symbol as the calendar spells it (BRK.B, BF-B): letters, digits, "." and
# "-", at most 12. Anything else is refused before any read.
_LIVE_TICKER_RE = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,11}")


@router.get("/earnings/{ticker}/live", response_model=EarningsLiveResponse)
async def get_earnings_live(
    ticker: str,
    report_date: Optional[str] = None,
    history: bool = True,
    user: dict = Depends(get_watchlist_identity),
    # The sheet polls every 30 s at most, while a report is LIVE or its day has not been read
    # yet — 2/min, like the feed.
    _rate: None = StandardRateLimit,
):
    """One report's live results: estimate vs actual for EPS and revenue (each as soon as it
    lands), the company's own release while FMP has not confirmed it, the year-ago quarter
    and the last four quarters. Signed-in only: FMP's Order Form licenses display on the
    authenticated app alone (the same wall `/tracking/assets` is behind).

    It never makes the live loop's fetches itself, so a poll costs a memo read. `history=false`
    leaves out the year-ago quarter and the last four quarters, and never builds them: the
    Tracking card's own ask, which draws neither (`TrackingService.get_earnings_live`).
    """
    sym = (ticker or "").strip().upper()
    if not _LIVE_TICKER_RE.fullmatch(sym):
        return make_error_response(
            ErrorCode.INVALID_INPUT, message=f"not a ticker: {ticker[:20]!r}",
        )
    requested: Optional[date] = None
    if report_date:
        try:
            requested = date.fromisoformat(report_date[:10])
        except ValueError:
            return make_error_response(
                ErrorCode.INVALID_INPUT, message=f"report_date is not YYYY-MM-DD: {report_date[:20]!r}",
            )
    try:
        # A calendar outage is not an error here: the service answers it as a report not in yet,
        # which the sheet asks about again, so it never reaches the branches below.
        return await TrackingService().get_earnings_live(sym, requested, history=history)
    except _ReportDateOutOfWindow as e:
        return make_error_response(ErrorCode.INVALID_INPUT, message=str(e))
    except Exception as e:
        logger.error("Earnings live for %s (report_date=%s) failed: %s: %s", sym, requested,
                     type(e).__name__, e, exc_info=True)
        return error_response_from_exception(e, step="earnings_live")
