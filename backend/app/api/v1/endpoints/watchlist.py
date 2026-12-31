"""
Watchlist Endpoints
Frontend: GET /watchlist, POST /watchlist, DELETE /watchlist
DB table: watchlist_items (id, user_id, ticker, company_name, logo_url, added_at)
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from supabase import Client
import logging

from app.api.error_response import ErrorCode, make_error_response
from app.config import settings
from app.utils.postgrest_paging import fetch_all_rows
from app.database import get_supabase
from app.dependencies import StandardRateLimit, get_watchlist_identity
from app.integrations.fmp import get_fmp_client
from app.services.tracking_service import invalidate_feed_cache, watchlist_is_full
from app.services._classification_common import classification_from_profile
from app.services.asset_class import (
    WIRE_CLASSES,
    canonical_stored_symbol,
    declared_wire_class,
    profile_is_fund,
    resolve_asset_class,
    uses_coingecko_price,
)
from app.services.crypto_names import crypto_display_name
from app.schemas.watchlist import (
    AddToWatchlistRequest,
    RemoveFromWatchlistRequest,
    WatchlistItemResponse,
)
from app.utils.supabase_async import sb_exec
from app.utils.supabase_errors import is_transient_supabase_error, retry_idempotent_sync
import asyncio

logger = logging.getLogger(__name__)

# The wire vocabulary iOS switches on (`MarketTickerType`, `AssetDetailRouter`). Hoisted to
# `asset_class.WIRE_CLASSES` so the holdings route persists the same vocabulary.
_WIRE_CLASSES = WIRE_CLASSES

router = APIRouter()


@router.get("")
async def get_watchlist(
    user: dict = Depends(get_watchlist_identity),
    supabase: Client = Depends(get_supabase),
):
    """Get current user's watchlist."""
    user_id = user["id"]
    logger.info("[Watchlist] GET watchlist for user=%s", user_id)

    try:
        # PAGED, like the Tracking feed's read of the same table (F15-10): PostgREST clamps
        # a single page at ~1,000 rows, and this is the reader the iOS star state comes
        # from — a >1,000-item user saw their oldest stars unfilled and could re-add them.
        # Ordered on the unique `id` for the walk, then sorted newest-first for the client.
        rows = await asyncio.to_thread(
            lambda: fetch_all_rows(
                lambda: supabase.table("watchlist_items").select("*").eq("user_id", user_id),
                order_by="id", what=f"watchlist for user={user_id}",
            )
        )
        rows.sort(key=lambda r: str(r.get("added_at") or ""), reverse=True)
        logger.info("[Watchlist] Returned %d items", len(rows))
        return rows
    except Exception as exc:
        logger.error("[Watchlist] DB error fetching watchlist: %s", exc)
        raise HTTPException(status_code=500, detail=f"Failed to fetch watchlist: {exc}")


@router.post("", status_code=201)
async def add_to_watchlist(
    request: AddToWatchlistRequest,
    user: dict = Depends(get_watchlist_identity),
    supabase: Client = Depends(get_supabase),
    # Per-caller window. Every add costs one FMP profile call and grows the list the
    # Tracking feed fans out over, and this route had no limiter at all — a scripted
    # account could add thousands of rows a minute. 60/min is far above any human.
    _rate: None = StandardRateLimit,
):
    """Add a stock to user's watchlist. Fetches company info from FMP."""
    # Canonicalise BEFORE anything else — the duplicate check, the insert and every
    # later read all key on this string, so normalising later would leave both forms in
    # the table. Coins are stored as the PAIR form so a bare ticker can keep meaning the
    # listed security of the same name (BTC = Grayscale's ETF, BTCUSD = Bitcoin).
    raw = request.stock_id.upper().strip()
    ticker = canonical_stored_symbol(raw, request.asset_type)
    user_id = user["id"]
    if ticker != raw:
        logger.info(
            "[Watchlist] normalised %s -> %s (asset_type=%s) so the row is unambiguous",
            raw, ticker, request.asset_type,
        )
    logger.info("[Watchlist] POST add ticker=%s for user=%s", ticker, user_id)

    if not ticker:
        raise HTTPException(status_code=400, detail="Ticker symbol is required")

    # Check for duplicate
    try:
        existing = (
            (await sb_exec(
                supabase.table("watchlist_items")
                .select("id")
                .eq("user_id", user_id)
                .eq("ticker", ticker)
            ))
        )
        if existing.data:
            # On the watchlist already — but that no longer means "already where the user
            # is looking". Groups are a SUBSET of the watchlist, and Home, Updates and
            # Tracking all render the ACTIVE group now, so a ticker sitting in another
            # group (or in none) is invisible on every screen while still tripping this
            # check. A bare 409 then tells the user a ticker they cannot see anywhere is
            # "already in your watchlist", and no retry can ever fix it.
            #
            # Converge instead: mirror it into the active group and report success. Only a
            # ticker that is ALREADY in the active group is a true no-op duplicate, and it
            # keeps its 409 so the Tracking search still says "you have this one".
            if not (await asyncio.to_thread(_ticker_in_active_group, supabase, user_id, ticker)):
                in_group = await asyncio.to_thread(
                    _write_through_to_active_portfolio, supabase, user_id, ticker)
                invalidate_feed_cache(user_id)
                logger.info(
                    "[Watchlist] %s was on the watchlist but outside the active group for "
                    "user=%s — mirrored in rather than 409-ing (in the group now: %s)",
                    ticker, user_id, in_group,
                )
                return {"ticker": ticker, "message": f"{ticker} added", "already_tracked": True,
                        "in_active_group": in_group}
            logger.warning("[Watchlist] Duplicate: %s already in watchlist for user=%s", ticker, user_id)
            raise HTTPException(status_code=409, detail=f"{ticker} is already in your watchlist")
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("[Watchlist] DB error checking duplicate for %s: %s", ticker, exc)
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")

    # Row cap — AFTER the duplicate/converge check (a re-add of a ticker already on the
    # list must never be refused at the cap) and BEFORE the FMP profile call below (the
    # refusal must not cost the call it exists to bound). `POST /tracking/holdings` runs
    # the same check; a cap on one insert path alone is bypassable through the other.
    if (await asyncio.to_thread(watchlist_is_full, supabase, user_id, ticker)):
        cap = int(settings.WATCHLIST_MAX_ITEMS or 0)
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            status_code=400,
            message=f"watchlist for user {user_id} is at the {cap}-row cap; refused {ticker}",
            user_message=(
                f"Your watchlist is full ({cap} tickers). Remove one to add another."
            ),
            details={"max": cap},
        )

    # Fetch company info from FMP for display AND classification.
    #
    # The profile call below already returns sector/industry/country/marketCap/beta —
    # this used to read only companyName and image off it and throw the rest away, so a
    # ticker added from the watchlist star (or onboarding, or the Updates tab) had
    # `sector` NULL forever. Nothing else fills it in: `POST /tracking/holdings` writes it
    # only for holdings, and `PortfolioInsightsService._enrich_missing` only sees tickers
    # that already carry shares/market_value. The result was `"sector": null` on every
    # watchlist-only row in `GET /tracking/assets`. Keeping these costs zero extra calls.
    company_name = ticker
    logo_url = None
    classification: dict = {}
    # What this row IS, lowercase, in the wire vocabulary iOS's `MarketTickerType` and
    # `AssetDetailRouter` switch on ("stock" | "etf" | "index" | "commodity" | "crypto").
    #
    # 🔴 This column was NEVER written by this endpoint. It kept its 'Stock' default for
    # every row — including every coin/ETF starred from its own screen — and both Home's
    # watchlist strip and the Tracking feed published that default verbatim, so tapping a
    # starred Bitcoin opened the EQUITY screen for "BTCUSD" (an FMP-blocked symbol → error).
    # Migration 160 backfilled `asset_type='crypto'` for rows added BEFORE it shipped; this
    # is the write path it corrected around. `resolve_asset_class` honours the client's
    # declaration and otherwise decides from the symbol.
    declared = (request.asset_type or "").strip().lower()
    # The CLIENT's declaration is authoritative on the write path — it is the one place
    # that knows which of two same-ticker assets the user tapped. `resolve_asset_class`
    # deliberately distrusts a stored "stock" (the column default), which is right on the
    # READ side but would override an explicit "stock" here.
    declared_class = declared_wire_class(declared)   # a declared "fund" is "etf"
    asset_type = declared_class if declared_class is not None else resolve_asset_class(ticker, None)
    is_coin = uses_coingecko_price(ticker)
    if is_coin:
        # A coin has no FMP company profile — `profile?symbol=BTCUSD` is crypto data we do
        # not licence (and answers 402 at the symbol level on some endpoints). The name is
        # the coin's, from the app's own table; sector/industry/market cap stay NULL, which
        # is the honest answer for an asset that has none.
        company_name = crypto_display_name(ticker) or ticker
        asset_type = "crypto"
    try:
        fmp = get_fmp_client()
        profile = None if is_coin else await fmp.get_company_profile(ticker)
        if profile:
            company_name = profile.get("companyName", ticker)
            logo_url = profile.get("image")
            classification = classification_from_profile(profile)
            if declared_class is None and asset_type == "stock" and profile_is_fund(profile):
                # Nothing was declared and the symbol looks like a stock, but FMP's own
                # profile POSITIVELY says it is a fund (`isEtf` / `isFund` exactly True):
                # store what it is, as the app would show it. A declared class is never
                # overridden — it is the one signal that tells same-ticker assets apart.
                asset_type = "etf"
            logger.info(
                "[Watchlist] FMP profile: %s → %s (%s)",
                ticker, company_name,
                ", ".join(f"{k}={v}" for k, v in classification.items()) or "unclassified",
            )
        elif not is_coin:
            # A coin's profile is deliberately skipped (CoinGecko names it), not missing.
            logger.warning("[Watchlist] FMP returned no profile for %s", ticker)
    except Exception as exc:
        logger.warning("[Watchlist] FMP profile fetch failed for %s: %s", ticker, exc)

    # Insert into DB
    data = {
        "user_id": user_id,
        "ticker": ticker,
        "company_name": company_name,
        "logo_url": logo_url,
        "asset_type": asset_type,
    }
    # Only keys that actually resolved — `classification_from_profile` never yields a
    # key mapped to None, so this cannot blank a column on a partial FMP response.
    data.update(classification)

    try:
        result = (await sb_exec(supabase.table("watchlist_items").insert(data)))
        item = result.data[0] if result.data else data
        logger.info("[Watchlist] Added %s to watchlist (id=%s)", ticker, item.get("id", "?"))
        # The Assets tab refreshes right after an add and purges portfolio tickers
        # missing from the feed. A stale cached feed here means the just-added
        # ticker reads as an orphan and gets deleted again — the add undoes itself.
        invalidate_feed_cache(user_id)
        in_group = await asyncio.to_thread(
            _write_through_to_active_portfolio, supabase, user_id, ticker)
        # News-tone chart: queue the ticker's 90-day sentiment backfill (a no-op when it is
        # already covered, off while SENTIMENT_BACKFILL_ENABLED is false). Never raises and
        # is time-boxed, so it can never fail or stall the add.
        from app.services.news_sentiment_backfill_service import nudge_backfill

        await nudge_backfill(supabase, [ticker])
        # The welcome pages take back only what they added (`OnboardingViewModel.remove`), and
        # must not call a pick saved that no screen will show (`in_active_group` False).
        return {**item, "already_tracked": False, "in_active_group": in_group}
    except Exception as exc:
        logger.error("[Watchlist] DB error inserting %s: %s", ticker, exc)
        raise HTTPException(status_code=500, detail=f"Failed to add {ticker} to watchlist: {exc}")


def _write_through_to_active_portfolio(
    supabase: Client, user_id: str, ticker: str,
) -> Optional[bool]:
    """Mirror a watchlist add into the user's ACTIVE group. True: it is there. False: it could
    not be put there. None: the user has no group yet (`GET /portfolios` seeds the first one FROM
    the watchlist).

    The Tracking/Assets tab renders a GROUP, not the watchlist — `filteredAssets` intersects
    the feed with the active portfolio's tickers. But most add paths (onboarding, the Updates
    tab, the detail-screen star) write ONLY `watchlist_items`; just two, both inside the
    Tracking tab itself, also add to a group. So a ticker added anywhere else appeared in
    Updates and was invisible on the very tab named "Tracking" — with no error and no way to
    tell why.

    This used to be scoped to the ONE-group case (`_write_through_to_lone_portfolio`), because
    with several groups the server had no idea which one the user meant: the selection lived in
    a device-local `UserDefaults` string. Migration 126 put it in the database, so the ambiguity
    is gone and the narrow scope became the bug — a user's second group was exactly the point at
    which adds started silently vanishing from Tracking. Now that Home and Updates ALSO follow
    the active group, a ticker that skipped the write-through would be invisible on all three
    surfaces while sitting in the watchlist, so this is what keeps "everything you add shows up
    where you added it" true by construction.

    Best-effort: the watchlist row is already committed and IS the source of truth. A failure
    here must never fail the add.

    ⚠️ But it is RETRIED, because nothing repairs it afterwards. This docstring used to end
    "which the `GET /portfolios` backfill then repairs", and that was false:
    `_backfill_lone_empty_portfolio` runs only for a user with EXACTLY ONE group holding
    ZERO items that was never edited — one mirrored ticker disarms it for good — and no other
    reconciler of `watchlist_items` → `portfolio_items` exists. Every non-Tracking add path
    (the detail-screen star, Updates → Manage Assets, onboarding) relies solely on this
    mirror, so a single transient Supabase 520 on the upsert used to strand the ticker: on
    the watchlist (star filled, so the star cannot re-add it) but in no group, hence
    invisible on Home, Updates AND Tracking, forever. The sequence below (active read →
    position read → ON CONFLICT DO NOTHING upsert) is idempotent, and this already runs off
    the event loop via `to_thread`, so the sync retry helper's backoff is fine here. If all
    attempts fail, the only recovery is re-adding the ticker from Tracking, and the log
    line says so.
    """
    def _mirror_once() -> Optional[bool]:
        active = (
            supabase.table("portfolios")
            .select("id")
            .eq("user_id", user_id)
            .eq("is_active", True)
            .limit(1)
            .execute()
            .data
            or []
        )
        if not active:
            # Two very different states look identical here, and only one of them repairs
            # itself:
            #
            #   * ZERO groups — `GET /portfolios` has never run for this identity.
            #     `_seed_default_portfolio` builds "Holdings" FROM the watchlist, so this
            #     ticker arrives with it. Genuinely safe to skip.
            #   * groups but NONE ACTIVE — reachable whenever `_ensure_active_portfolio`
            #     fails transiently after a delete (that endpoint logs a warning and still
            #     returns 200, and its `other_count == 0` guard means a group always
            #     survives), or when the claim path's heal fails on sign-up.
            #
            # Skipping the second state loses the ticker PERMANENTLY: no repair path
            # writes `portfolio_items` for it. `ensure_active_portfolio` only flips a
            # boolean, `_seed_default_portfolio` requires zero groups, and
            # `_backfill_lone_empty_portfolio` requires exactly one group with zero items.
            # So the row sits in `watchlist_items` while Home, Updates AND Tracking all
            # read the active group — invisible on every surface at once, which is the
            # exact failure this whole change exists to eliminate.
            #
            # Heal first, then retry. `ensure_active_portfolio` promotes deterministically
            # by (sort_order, created_at, id) — the same group `GET /portfolios` would pick
            # — so this cannot file the ticker anywhere the heal would not have.
            healed_id = _heal_active_group(supabase, user_id)
            if not healed_id:
                logger.info(
                    "[Watchlist] No group for user=%s — %s stays watchlist-only until "
                    "GET /portfolios seeds one",
                    user_id, ticker,
                )
                return None
            logger.warning(
                "[Watchlist] user=%s had groups but none active; promoted %s before "
                "mirroring %s",
                user_id, healed_id, ticker,
            )
            portfolio_id = healed_id
        else:
            portfolio_id = active[0]["id"]

        existing = (
            supabase.table("portfolio_items")
            .select("position")
            .eq("portfolio_id", portfolio_id)
            .execute()
            .data
            or []
        )
        next_position = max((r.get("position") or 0) for r in existing) + 1 if existing else 0

        # ON CONFLICT DO NOTHING against `portfolio_items_portfolio_id_ticker_key` — a re-add of
        # a ticker already in the portfolio must not raise, and must not move its position.
        supabase.table("portfolio_items").upsert(
            {"portfolio_id": portfolio_id, "ticker": ticker, "position": next_position},
            on_conflict="portfolio_id,ticker",
            ignore_duplicates=True,
        ).execute()
        logger.info(
            "[Watchlist] Mirrored %s into the user's active group %s", ticker, portfolio_id
        )
        return True

    try:
        return retry_idempotent_sync(
            _mirror_once,
            what=f"watchlist mirror {ticker} user={user_id}",
            logger=logger,
        )
    except Exception as e:  # noqa: BLE001 — never fail the add for a mirror
        # Retries are exhausted (or the error was never transient). There is NO automatic
        # repair from here — see the docstring — so this is not "will be backfilled", it is
        # a ticker the user can only get back by re-adding it from Tracking. A transient
        # blip that outlived the retries is WARNING; anything else is a bug, with a stack.
        detail = (
            "[Watchlist] Could not mirror %s into a portfolio for user=%s after retries "
            "(%s: %s) — NO automatic repair exists: the ticker stays watchlist-only and "
            "invisible on Home/Updates/Tracking until re-added from Tracking"
        )
        if is_transient_supabase_error(e):
            logger.warning(detail, ticker, user_id, type(e).__name__, e)
        else:
            logger.error(detail, ticker, user_id, type(e).__name__, e, exc_info=True)
        return False


@router.delete("")
async def remove_from_watchlist(
    request: RemoveFromWatchlistRequest,
    user: dict = Depends(get_watchlist_identity),
    supabase: Client = Depends(get_supabase),
):
    """Remove a stock from user's watchlist."""
    # RAW first, then the canonical form — never canonical-only.
    #
    # 🔴 Canonicalising unconditionally made a deliberately-BARE row undeletable, and said
    # it had succeeded. `RemoveFromWatchlistRequest` carries no `asset_type` (the shipped
    # client does not send one), so `canonical_stored_symbol('LTC', None)` returns
    # 'LTCUSD' — bare-list membership is decisive with no declaration. The DELETE then
    # matched ZERO rows, logged a warning, and still returned
    # 200 {"message": "LTCUSD removed from watchlist"}. The row stayed on the watchlist
    # and in the group forever while the UI reported success every time.
    #
    # That is exactly the state migration 160's header invites: a user who genuinely
    # tracks LTC Properties (the REIT), Banco de Chile or Atomera re-adds the bare form,
    # and could then never remove it.
    #
    # Trying raw and then canonical is correct in BOTH directions and needs no client
    # change: a user holding the ETF ('BTC') deletes that row, while a stale client that
    # still says 'BTC' for the coin falls through to 'BTCUSD'. Deleting both spellings at
    # once would be wrong — a user can legitimately hold the coin AND the security.
    user_id = user["id"]
    raw_ticker = (request.stock_id or "").strip().upper()
    declared = (request.asset_type or "").strip().lower()
    canonical = canonical_stored_symbol(request.stock_id, request.asset_type)
    # Which spelling to try FIRST. Undeclared: raw, then canonical (the shipped client
    # sends the bare symbol whichever asset it means, and a bare row can only be the
    # security). Declared "crypto": the PAIR first — the crypto screen's star sends the
    # bare symbol for the COIN, and with both rows present the raw-first order deleted
    # the user's ETF/REIT instead, silently, and left the star filled.
    first, second = (canonical, raw_ticker) if declared == "crypto" else (raw_ticker, canonical)
    logger.info("[Watchlist] DELETE ticker=%s (canonical=%s, declared=%s) for user=%s",
                raw_ticker, canonical, declared or "-", user_id)

    # `only_if_unreferenced`: the "remove from this portfolio" paths send it once the client
    # believes no other group holds the ticker. Its store can be stale (another device added
    # the ticker to a group a moment ago), and the delete-through below strips the ticker
    # from EVERY group, shares included — so the server re-checks, on the exact stored
    # ticker the delete below would remove (same raw/canonical order), and keeps the row
    # when any of the caller's groups still holds it. Nothing is deleted on that path.
    if request.only_if_unreferenced:
        try:
            target, referenced = await asyncio.to_thread(
                retry_idempotent_sync,
                lambda: _delete_target_and_reference(supabase, user_id, first, second),
                what=f"watchlist remove reference check {raw_ticker} user={user_id}",
                logger=logger,
            )
        except Exception as exc:
            # FAIL CLOSED: an unknown answer must not delete. A 503 the client reports,
            # never a 200 that either kept or removed the row on a guess.
            level = logging.WARNING if is_transient_supabase_error(exc) else logging.ERROR
            logger.log(
                level,
                "[Watchlist] reference check failed for %s (canonical=%s) user=%s "
                "(%s: %s) — nothing deleted",
                raw_ticker, canonical, user_id, type(exc).__name__, exc, exc_info=True,
            )
            return make_error_response(
                ErrorCode.WATCHLIST_UNAVAILABLE,
                message=(
                    f"only_if_unreferenced remove of {raw_ticker} for user {user_id}: "
                    f"group reference check failed ({type(exc).__name__}: {exc}); "
                    "nothing deleted"
                ),
                # Clipped: `stock_id` has no length bound, and this line is shown verbatim.
                user_message=(
                    f"We couldn't remove {raw_ticker[:24]} right now. Please try again in a "
                    "moment."
                ),
            )
        if referenced:
            logger.info(
                "[Watchlist] kept %s for user=%s: still held by one of their groups "
                "(only_if_unreferenced)",
                target, user_id,
            )
            return {
                # Neutral on purpose: true whether or not a watchlist row exists (an orphan
                # group row with no watchlist row also lands here). Clients read `removed`.
                "message": f"{target} not removed: a portfolio still holds it",
                "removed": False,
            }
        # The check cleared ONLY `target`. Delete nothing else: the raw→canonical fall-through
        # below would otherwise reach the OTHER spelling when `target`'s row vanished (another
        # device) between the check and the delete — a spelling the check never looked at,
        # whose delete-through strips it and its shares from every group.
        first = second = target

    # Bound BEFORE the try: the except arm below names it, and binding it inside the try
    # (after the first .execute()) made a Supabase failure raise UnboundLocalError out of
    # the handler itself — the ERROR log was lost and the client got a bare 500.
    ticker = first
    try:
        result = (
            (await sb_exec(
                supabase.table("watchlist_items")
                .delete()
                .eq("user_id", user_id)
                .eq("ticker", first)
            ))
        )
        if not result.data and second != first:
            logger.info("[Watchlist] no %s row for user=%s — retrying as %s",
                        first, user_id, second)
            result = (
                (await sb_exec(
                    supabase.table("watchlist_items")
                    .delete()
                    .eq("user_id", user_id)
                    .eq("ticker", second)
                ))
            )
            if result.data:
                ticker = second
        if not result.data:
            logger.warning(
                "[Watchlist] Ticker %s (nor %s) found in watchlist for user=%s",
                raw_ticker, canonical, user_id,
            )
        else:
            logger.info("[Watchlist] Removed %s from watchlist", ticker)
            # Keep the feed honest immediately — a stale cache would keep serving the
            # removed ticker for up to FEED_CACHE_TTL after the row is gone. Only when a
            # row actually went: a DELETE of a ticker that was never there changes
            # nothing the feed reads, and dropping the cache on it made a no-op request
            # force a full per-ticker rebuild on the next GET (an invalidation storm).
            invalidate_feed_cache(user_id)
        (await asyncio.to_thread(_delete_through_from_groups, supabase, user_id, ticker))
        # `removed`: whether a watchlist row actually went. The message is unchanged for the
        # shipped builds, which read only the status.
        return {"message": f"{ticker} removed from watchlist", "removed": bool(result.data)}
    except Exception as exc:
        logger.error(
            "[Watchlist] %s deleting %s (canonical=%s) for user=%s: %s",
            type(exc).__name__, raw_ticker, canonical, user_id, exc, exc_info=True,
        )
        raise HTTPException(status_code=500, detail=f"Failed to remove {raw_ticker}: {exc}")


def _ticker_in_active_group(supabase: Client, user_id: str, ticker: str) -> bool:
    """Is this ticker already in the user's active group?

    The precise test for "a duplicate the user can actually SEE". Distinguishing it from
    "on the watchlist somewhere" is what stops `POST /watchlist` from 409-ing on a ticker
    that is invisible on all three surfaces.

    Errs toward TRUE on a read failure: a spurious 409 is a confusing message, whereas a
    spurious success would run the write-through against unknown state and report an add
    that may not have happened.
    """
    try:
        active = (
            supabase.table("portfolios")
            .select("id")
            .eq("user_id", user_id)
            .eq("is_active", True)
            .limit(1)
            .execute()
            .data
            or []
        )
        if not active:
            return False
        rows = (
            supabase.table("portfolio_items")
            .select("ticker")
            .eq("portfolio_id", active[0]["id"])
            .eq("ticker", ticker)
            .limit(1)
            .execute()
            .data
            or []
        )
        return bool(rows)
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "[Watchlist] Active-group membership check failed for %s user=%s (%s: %s) — "
            "treating as a duplicate",
            ticker, user_id, type(e).__name__, e,
        )
        return True


def _heal_active_group(supabase: Client, user_id: str) -> Optional[str]:
    """Promote a group to active when the user has some but none is flagged: its id, or None when
    the user genuinely owns no groups.

    Thin wrapper over the `ensure_active_portfolio` RPC (migration 126) so the write-through
    does not have to duplicate the promotion rule. Its error is the caller's: swallowed here, one
    dropped connection read as "no groups yet" and the ticker reached no screen (2026-12-31).
    """
    result = supabase.rpc("ensure_active_portfolio", {"p_user_id": user_id}).execute()
    return str(result.data) if result.data else None


def _delete_target_and_reference(
    supabase: Client, user_id: str, first: str, second: str
) -> tuple[str, bool]:
    """(the stored ticker `DELETE /watchlist` would remove, whether a group holds it).

    The target follows the handler's order exactly: ``first`` when the user has that row,
    else ``second`` when they have that one, else ``first`` — with no row at all the
    handler still runs the delete-through on ``first``, so that is the ticker whose group
    rows are at stake.

    "Held" means any `portfolio_items` row for that exact ticker in ANY of the caller's
    groups — the set `_delete_through_from_groups` would delete from. The group list is
    PAGED: a truncated read would miss a group and answer "unreferenced", the direction
    that deletes. Raises on any read failure; the caller fails closed. Pure reads, so
    `retry_idempotent_sync` may replay it.
    """
    target = first
    for candidate in dict.fromkeys((first, second)):
        hit = (
            supabase.table("watchlist_items")
            .select("ticker")
            .eq("user_id", user_id)
            .eq("ticker", candidate)
            .limit(1)
            .execute()
            .data
            or []
        )
        if hit:
            target = candidate
            break
    group_rows = fetch_all_rows(
        lambda: supabase.table("portfolios").select("id").eq("user_id", user_id),
        order_by="id",
        what=f"groups for the watchlist reference check user={user_id}",
    )
    group_ids = [r["id"] for r in group_rows if r.get("id")]
    if not group_ids:
        return target, False
    held = (
        supabase.table("portfolio_items")
        .select("portfolio_id")
        .in_("portfolio_id", group_ids)
        .eq("ticker", target)
        .limit(1)
        .execute()
        .data
        or []
    )
    return target, bool(held)


def _delete_through_from_groups(supabase: Client, user_id: str, ticker: str) -> None:
    """Remove the ticker from every one of the user's groups.

    The mirror image of `_write_through_to_active_portfolio`, and it has to exist for the
    same reason that one does. `portfolio_items.ticker` is bare TEXT with no foreign key
    to `watchlist_items` (the only FK is `portfolio_id → portfolios.id`), so deleting the
    watchlist row leaves the group row behind.

    That orphan used to be invisible: Home and the Updates chips both read
    `watchlist_items` directly, so a removal took effect everywhere at once and only the
    Tracking tab consulted groups. Now BOTH read `portfolio_items` through
    `active_group_service.get_active_group`, and neither intersects the result back
    against `watchlist_items` — so the orphan renders, with a live quote and no company
    name (the metadata lookup misses the row that was just deleted). The user removes a
    ticker, watches it disappear from Tracking, and finds it still sitting on Home and in
    the Updates strip.

    ALL groups, not just the active one: the ticker is gone from the master watchlist, so
    it cannot legitimately remain in any subset of it — and `set_portfolio_tickers`
    enforces exactly that invariant (`portfolio_items ⊆ watchlist_items`) on its own path.

    Best-effort, like the add-side mirror: the watchlist row is already deleted and IS the
    source of truth. Failing the request here would report a removal that did happen as an
    error. Logged, never silent.
    """
    try:
        group_rows = (
            supabase.table("portfolios")
            .select("id")
            .eq("user_id", user_id)
            .execute()
            .data
            or []
        )
        group_ids = [r["id"] for r in group_rows if r.get("id")]
        if not group_ids:
            return
        removed = (
            supabase.table("portfolio_items")
            .delete()
            .in_("portfolio_id", group_ids)
            .eq("ticker", ticker)
            .execute()
            .data
            or []
        )
        if removed:
            logger.info(
                "[Watchlist] Delete-through removed %s from %d group(s) for user=%s",
                ticker, len(removed), user_id,
            )
    except Exception as e:  # noqa: BLE001 — never fail a completed delete for the mirror
        logger.warning(
            "[Watchlist] Could not delete-through %s from groups for user=%s (%s: %s) — "
            "it will keep rendering on Home and Updates until the row is cleaned up",
            ticker, user_id, type(e).__name__, e,
        )
