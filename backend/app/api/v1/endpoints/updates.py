"""
Updates screen endpoints — the iOS `UpdatesView` tab.

  GET  /api/v1/updates/tabs                     filter pills (watchlist + Market)
  GET  /api/v1/updates/feed?scope=…             timeline + AI insight, one call
  POST /api/v1/updates/news/enrich              on-demand per-article AI
  GET  /api/v1/updates/sentiment-trend?scope=…  daily news-tone counts (migration 180)

DESIGN NOTE — the read path never calls Gemini.
Insight cards are produced exclusively by the background sweeper
(`services/updates_insight_sweeper.py`). These handlers only read caches, so the
screen's latency is independent of LLM latency. A scope with no card yet gets a
deterministic, LLM-free fallback built from the real headlines, flagged
``ai_generated=false`` + ``refreshing=true`` so the client neither claims AI
authorship nor waits forever.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from pydantic import ValidationError

from fastapi import APIRouter, Depends, Query

from app.api.error_response import (
    ErrorCode,
    error_response_from_exception,
    make_error_response,
)
from app.database import get_supabase
from app.dependencies import (
    NewsEnrichRateLimit,
    NewsHistoryRateLimit,
    StandardRateLimit,
    get_current_user_id,
    get_current_user_or_guest,
    get_watchlist_identity,
)
from app.services.active_group_service import (
    ActiveGroupUnavailable,
    fetch_etf_tickers,
    fetch_ticker_metadata,
    get_active_group,
)
from app.services.entitlements import (
    required_tier_for_more_tickers,
    select_visible_tickers,
    updates_ticker_limit,
)
from app.integrations.fmp import get_fmp_client
from app.schemas.updates import (
    AIInsightCardResponse,
    EnrichUpdatesNewsRequest,
    EnrichUpdatesNewsResponse,
    SentimentTrendResponse,
    UpdatesArticleResponse,
    UpdatesFeedResponse,
    UpdatesTabResponse,
    UpdatesTabsResponse,
)
from app.services.asset_class import resolve_asset_class
from app.utils.iso_dates import iso_utc_millis
from app.services.crypto_names import crypto_display_name
from app.services.news_cache_service import (
    MARKET_SCOPE,
    NewsPageUnavailable,
    get_news_cache_service,
    is_crypto_scope,
    news_outage,
)
from app.services.insight_move import KIND_NONE, MOVE_DIRECTIONS, MOVE_KINDS, MoveTag
from app.services.news_insight_service import (
    CORPUS_WINDOW_HOURS,
    PRIMARY_WINDOW_HOURS,
    WEB_ONLY_BADGE,
    cited_window_floor,
    count_newer_stories,
    move_card_current,
    move_card_today,
    select_recent_corpus,
    get_news_insight_service,
    subject_name_for,
    web_only_card_visible,
    window_for_age,
)
from app.services.news_sentiment_trend_service import (
    TREND_DAYS,
    SentimentTrendUnavailable,
    get_news_sentiment_trend_service,
)
from app.services.price_service import price_source

logger = logging.getLogger(__name__)

# Server-only markers `NewsInsightService._row_to_card` puts on a card: chat's audit skip
# (`web_assisted`), the same-day web-only rule (`web_only`) and the move card's kind and
# direction (`move`, 2026-11-27). Stripped before the response model, so none ever reaches the
# wire: old iOS builds decode the card unchanged (the tag still rides `trigger_reason`, which
# they decode and never render).
_SERVER_ONLY_CARD_KEYS = frozenset({"web_assisted", "web_only", "move"})

# The narrowest badge a move card written today can carry. Its move corpus starts at the
# previous regular close (at least 24 h back), so its own window is "24h" unless a story it
# CITES is older (`cited_window_floor`) — never the subject window recomputed from the feed,
# which reads "72h" on a Monday morning because a thin weekend widens it back to Friday.
_MOVE_CARD_MIN_BADGE_HOURS = 24


def _move_marker_kind(card: Dict[str, Any]) -> Optional[str]:
    """The kind of a card's server-only ``move`` marker whatever day it was written, or None for
    a general card or a marker outside the closed vocabularies (fail toward the ordinary card)."""
    raw = card.get("move")
    if not isinstance(raw, dict):
        return None
    kind, direction = raw.get("kind"), raw.get("direction")
    if kind not in MOVE_KINDS or direction not in MOVE_DIRECTIONS:
        return None
    return kind


def _card_age_hours(card: Dict[str, Any], now: datetime) -> Optional[float]:
    """Hours since a card's ``generated_at`` (negative when dated ahead of ``now``). None when
    unreadable. Logged, and read by `_current_move_card` for a coin."""
    raw = card.get("generated_at")
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (now - dt).total_seconds() / 3600.0


def _current_move_card(card: Dict[str, Any], scope: str, now: datetime) -> Optional[MoveTag]:
    """The move card a served card IS while its move is the current one, else None: the ONE
    shared rule, `news_insight_service.move_card_current` (an equity's on its ET day, a coin's
    for 24 h across ET midnight). Ask Cay AI reads the same function. Pure."""
    return move_card_current(card, scope, now)


# One WARNING per hidden web-only card, keyed (scope, generated_at): the card stays readable
# until its hard expiry (~96 h) and every page-0 load (iOS re-polls included) would otherwise
# re-log it. Bounded like `news_insight_service._price_net_logged`.
_web_only_hide_logged: Set[Tuple[str, str]] = set()
_WEB_ONLY_HIDE_LOG_CAP = 5000
# The same, for a no-cause move card hidden on a later ET day (2026-11-27).
_move_none_hide_logged: Set[Tuple[str, str]] = set()


def _first_hide(logged: Set[Tuple[str, str]], scope: str, card: Dict[str, Any]) -> bool:
    """True the first time this process hides this card (by scope + generated_at)."""
    key = (scope, str(card.get("generated_at")))
    if key in logged:
        return False
    if len(logged) >= _WEB_ONLY_HIDE_LOG_CAP:
        logged.clear()
    logged.add(key)
    return True


def _first_web_only_hide(scope: str, card: Dict[str, Any]) -> bool:
    """True the first time this process hides this web-only card (by scope + generated_at)."""
    return _first_hide(_web_only_hide_logged, scope, card)


def _first_move_none_hide(scope: str, card: Dict[str, Any]) -> bool:
    """True the first time this process hides this no-cause move card."""
    return _first_hide(_move_none_hide_logged, scope, card)


def _insight_failure_detail(e: BaseException) -> str:
    """A log-safe description of an insight read failure: NEVER ``str(e)``.

    A pydantic ``ValidationError`` prints each failing ``input_value`` — the card's headline
    and bullets, which for a web-only card are drawn from third-party pages. So: the class
    name, the error count and the failing field locations, plus where it was raised.
    """
    parts = [type(e).__name__]
    if isinstance(e, ValidationError):
        try:
            locs = sorted({
                ".".join(str(p) for p in err.get("loc", ()))
                for err in e.errors(include_url=False, include_context=False, include_input=False)
            })
            parts.append(f"errors={e.error_count()} fields={locs}")
        except Exception as detail_err:  # never let the log line itself fail the read
            parts.append(f"errors=unreadable ({type(detail_err).__name__})")
    tb = e.__traceback__
    if tb is not None:
        while tb.tb_next is not None:
            tb = tb.tb_next
        code = tb.tb_frame.f_code
        parts.append(f"at {code.co_filename.rsplit('/', 1)[-1]}:{tb.tb_lineno} in {code.co_name}")
    return " ".join(parts)

# 🔒 ACCOUNT-ONLY. Every route on this router requires a real account.
#
# FMP's signed Order Form grants End-User Display Rights — Exhibit A's *Access-Restricted
# External Display* — so their market data may be shown only "through the Licensee's
# authenticated platform". Public External Display was declined (2026-09-04).
#
# Declared on the ROUTER so a route added tomorrow is authenticated by default; the per-route
# form relies on the author remembering, and the failure mode is a silent 200 with real prices.
router = APIRouter(dependencies=[Depends(get_current_user_id)])

# Ticker symbols are short; anything longer is malformed input, not a real scope.
_MAX_SCOPE_LEN = 32
# Watchlist pills shown in the tab bar. More than this and the strip is unusable.
_MAX_TABS = 30


def _valid_scope(scope: str) -> bool:
    # ONE rule with the label log (`is_trend_scope`): a scope this endpoint cannot read is
    # never logged, and one it can is never refused here.
    from app.services.news_sentiment_trend_service import is_trend_scope

    return len(scope or "") <= _MAX_SCOPE_LEN and is_trend_scope(scope)


def _emitted_tickers(all_tickers: List[str], visible: List[str], cap: int) -> List[str]:
    """Pure: the group tickers `/tabs` sends — at most ``cap``, every visible one included,
    in the GROUP's own order.

    The plan gate picks the visible tickers alphabetically over the WHOLE group, so a plain
    position slice (`all_tickers[:cap]`) cut any visible ticker stored past position ``cap``
    — and which ones it cut changed whenever the user reordered the group. Here the visible
    tickers claim their slots first (alphabetically, if a plan ever unlocked more than
    ``cap``); locked tickers fill what is left in group order.

    The result keeps group order because iOS reads the wire order as the Custom sort's
    position (`UpdatesViewModel.openableTabs`).
    """
    if cap <= 0:
        return []
    present = set(all_tickers)
    keep = set([t for t in dict.fromkeys(visible) if t in present][:cap])
    room = cap - len(keep)
    for t in all_tickers:
        if room <= 0:
            break
        if t not in keep:
            keep.add(t)
            room -= 1
    return [t for t in all_tickers if t in keep]


# ── Tabs ──────────────────────────────────────────────────────────────

@router.get("/tabs", response_model=UpdatesTabsResponse)
async def get_updates_tabs(
    # Watchlist identity, not the shared guest sentinel: these pills ARE the user's
    # watchlist, so they must resolve to the same per-install partition the watchlist
    # routes write (migration 108). Reading the shared bucket here would show a guest
    # someone else's tickers — and hide their own.
    user: dict = Depends(get_watchlist_identity),
):
    """Filter pills for the Updates tab bar: 'Market' plus the user's ACTIVE GROUP.

    Deliberately lighter than ``GET /tracking/assets``, which also builds
    sparklines, alerts and portfolio math this strip would discard. One
    ``batch-quote`` call resolves every pill's change % (plus the index) —
    not one call per ticker.

    The pills follow the active group (migration 126) rather than reading
    ``watchlist_items`` directly, so this strip, Home's watchlist section and the
    Tracking tab always show the same tickers under the same name. A user who wants
    only a few tickers here makes a small group and activates it — the control already
    exists on Tracking, so there is no fourth list to maintain.

    HOW MANY pills is the caller's PLAN. See ``entitlements.UPDATES_TICKER_LIMITS``
    for why that ladder is packaging rather than cost recovery.
    """
    user_id = user["id"]
    supabase = get_supabase()

    def _read_watchlist() -> List[Dict[str, Any]]:
        result = (
            supabase.table("watchlist_items")
            .select("ticker, company_name, logo_url, asset_type, added_at")
            .eq("user_id", user_id)
            .order("added_at", desc=True)
            .limit(_MAX_TABS)
            .execute()
        )
        return result.data or []

    group_name: Optional[str] = None
    group = None
    try:
        group = await get_active_group(user_id)
    except ActiveGroupUnavailable as e:
        # Fall through to the master watchlist rather than showing Market-only: the
        # pills are the screen's navigation, and losing them is worse than showing a
        # superset for one request.
        logger.warning(
            "Updates tabs: active group unreadable for user=%s (%s) — "
            "falling back to the master watchlist",
            user_id, e,
        )

    # `rows` supplies the DISPLAY fields (company name, logo). It is populated only for
    # the tickers that survive the plan gate below — resolving it earlier would be both
    # wasteful and, on the group path, WRONG: group membership arrives in the user's own
    # `position` order while the gate selects alphabetically, so a metadata slice taken by
    # position and a visible set chosen alphabetically are different sets, and every
    # ticker in the difference would render with no company name.
    rows: List[Dict[str, Any]] = []
    if group is not None:
        group_name = group.name or None
        all_tickers = [t for t in group.tickers if _valid_scope(t)]
    else:
        logger.info(
            "Updates tabs: no active group for user=%s — falling back to the master watchlist",
            user_id,
        )
        try:
            rows = await asyncio.to_thread(_read_watchlist)
        except Exception as e:
            logger.error(
                "Updates tabs: watchlist read failed for user=%s: %s: %s",
                user_id, type(e).__name__, e, exc_info=True,
            )
            # The Market tab alone is still a usable screen — degrade rather than
            # failing the whole tab bar.
            rows = []
        all_tickers = [
            str(r["ticker"]).upper()
            for r in rows
            if r.get("ticker") and _valid_scope(str(r["ticker"]).upper())
        ]

    all_tickers = list(dict.fromkeys(all_tickers))

    # ── Plan gate ────────────────────────────────────────────────────
    # TRUNCATE, never 402. An over-limit group is not an error the user made: it is the
    # ordinary state after a downgrade, or after adding tickers on Tracking (which is
    # free and must stay free). Refusing the request would take away a working screen.
    limit = updates_ticker_limit(user.get("tier"))
    visible = select_visible_tickers(all_tickers, limit)
    visible_set = set(visible)
    locked_count = max(0, len(all_tickers) - len(visible))
    tier_required = (
        required_tier_for_more_tickers(user.get("tier")) if locked_count else None
    )
    if locked_count:
        logger.info(
            "Updates tabs: user=%s tier=%s sees %d/%d group tickers (%d locked)",
            user_id, user.get("tier"), len(visible), len(all_tickers), locked_count,
        )

    # EVERY ticker is emitted, each flagged with whether the plan hides its feed. The
    # gate decides what the caller can READ, not what they are allowed to see or manage:
    # these are their own watchlist symbols. Sending only the visible ones made the
    # Manage-Assets sheet — which is fed this same list — show 1 of a 20-ticker group,
    # left the other 19 with no swipe-to-remove row anywhere on that screen, and made the
    # client's add-duplicate guard miss them so re-adding one surfaced a bare 409.
    #
    # Cost is unchanged: `/tabs` is ONE chunked batch-quote call and ONE metadata query
    # regardless of how many symbols they cover. `_MAX_TABS` still bounds both.
    #
    # Past `_MAX_TABS` the visible tickers are kept first, then locked ones in group order
    # (`_emitted_tickers`): a position slice dropped any unlocked ticker stored past the cut.
    tickers = _emitted_tickers(all_tickers, visible, _MAX_TABS)

    # ── Three independent reads, overlapped ──────────────────────────
    # Display metadata, quotes and the ETF lookup each need only `tickers`, so they run in
    # ONE gather instead of three serial round trips (each ~100 ms in prod, and a spike on
    # one used to add to the others). Still one bounded query / call per leg.
    #
    # The ETF lookup cannot wait for the final classes (they depend on the metadata leg),
    # so it is asked about a SUPERSET: every ticker that resolves to 'stock' from what is
    # known NOW — the watchlist rows on the fallback path, the bare symbol on the group
    # path. `resolve_asset_class` only answers 'stock' when the stored class is untrusted
    # AND the symbol is stock-shaped, so the final stock set is a subset of this one, and
    # the relabel below intersects with it: a stored index / commodity / crypto / etf is
    # never relabelled. Never the quote's `isEtf` either — a missing flag reads False.
    pre_by_ticker = {str(r["ticker"]).upper(): r for r in rows if r.get("ticker")}
    etf_candidates = [
        t for t in tickers
        if resolve_asset_class(t, (pre_by_ticker.get(t) or {}).get("asset_type")) == "stock"
    ]

    async def _metadata() -> Optional[Dict[str, Dict[str, Any]]]:
        if group is None or not tickers:
            return None          # the fallback path already holds the watchlist rows
        return await fetch_ticker_metadata(user_id, tickers)

    async def _quotes() -> Dict[str, Dict[str, Any]]:
        found: Dict[str, Dict[str, Any]] = {}
        try:
            fmp = get_fmp_client()
            # Watchlist tickers only — the Market pill carries no change %, so
            # MARKET_INDEX_SYMBOL would be a quote nobody reads. `_bulk` returns []
            # for an empty list, so a user with no watchlist skips the call entirely.
            for q in await price_source().get_quotes_list(tickers):
                sym = q.get("symbol")
                if sym:
                    found[str(sym).upper()] = q
        except Exception as e:
            # Non-fatal: pills render without a change %, which iOS handles by
            # hiding the label. A fabricated 0.0% would be worse than none.
            logger.warning(
                "Updates tabs: quote fetch failed (%s: %s) — rendering without change %%",
                type(e).__name__, e,
            )
        return found

    async def _etfs() -> set:
        if not etf_candidates:
            return set()
        return await fetch_etf_tickers(etf_candidates)

    meta_res, quotes_res, etf_res = await asyncio.gather(
        _metadata(), _quotes(), _etfs(), return_exceptions=True,
    )

    def _settled(leg: str, result: Any, degraded: Any) -> Any:
        """A leg's answer, or its degraded value when it raised. A cancellation (or any
        other non-Exception BaseException) is re-raised, never degraded."""
        if not isinstance(result, BaseException):
            return result
        if not isinstance(result, Exception):
            raise result
        # Every leg is best-effort today (each catches its own failure), so this is a
        # defect in one of them — the pills still render, as they would on a failed read.
        logger.warning(
            "Updates tabs: %s leg raised for user=%s (%s: %s) — rendering without it",
            leg, user_id, type(result).__name__, result,
        )
        return degraded

    meta = _settled("metadata", meta_res, None)
    quotes: Dict[str, Dict[str, Any]] = _settled("quote", quotes_res, {})
    etf_hits = _settled("ETF lookup", etf_res, set())

    if group is not None and tickers:
        rows = [{"ticker": t, **((meta or {}).get(t) or {})} for t in tickers]

    def _quote_number(sym: str, field: str) -> Optional[float]:
        raw = (quotes.get(sym) or {}).get(field)
        if isinstance(raw, bool):
            return None
        try:
            f = float(raw)
        except (TypeError, ValueError):
            return None
        # FMP emits NaN/Infinity tokens for thin or just-listed symbols; those
        # serialize to invalid JSON under allow_nan=False and 500 the screen.
        return f if f == f and abs(f) != float("inf") else None

    def _two_dp(value: Optional[float]) -> Optional[float]:
        # The Tracking feed's rule for the price SORT KEY (never drawn on a pill), so both
        # screens sort the same number: 2 dp, and `+ 0.0` collapses the signed zero
        # round(-0.004, 2) leaves. None stays None.
        return round(value, 2) + 0.0 if value is not None else None

    def _change(sym: str) -> Optional[float]:
        # NOT rounded here: the pill DRAWS this at 1 dp, and rounding to 2 dp first would
        # double-round (0.049 → 0.05 → "+0.1%"). iOS rounds its sort key to 2 dp instead
        # (`UpdatesViewModel.openableTabs`), matching Tracking's 2-dp feed. `+ 0.0` collapses
        # a signed zero.
        value = _quote_number(sym, "changePercentage")
        return value + 0.0 if value is not None else None

    def _market_cap(sym: str) -> Optional[float]:
        # Not positive → None, the Tracking feed's rule (`market_cap=… if market_cap_f else
        # None`): the strip and the Holdings list must sort a missing cap the same way.
        cap = _quote_number(sym, "marketCap")
        return cap if cap is not None and cap > 0 else None

    tabs = [
        UpdatesTabResponse(
            scope=MARKET_SCOPE,
            title="Market",
            company_name="S&P 500",
            # No change % on the Market pill. This tab is GENERAL market news —
            # `news/general-latest` plus coverage of SPY/QQQ/DIA/^GSPC/^IXIC —
            # so there is no single instrument whose move it reports. Pinning
            # the S&P's number to it claims a precision the tab does not have,
            # and sits inches from ticker pills where the % means exactly one
            # thing. iOS hides the label when this is null.
            change_percent=None,
            is_market_tab=True,
        )
    ]
    by_ticker = {str(r["ticker"]).upper(): r for r in rows if r.get("ticker")}
    classes = {t: resolve_asset_class(t, (by_ticker.get(t) or {}).get("asset_type")) for t in tickers}
    # A legacy ETF row still reads 'Stock' (the column's default, never rewritten): the
    # cached profile's `isEtf` upgrades it, so "Ask Cay AI" grounds a fund as a fund.
    # Intersected with the FINAL stock set: the lookup was asked about a superset (above).
    for t in etf_hits or ():
        if classes.get(t) == "stock":
            classes[t] = "etf"
    for t in tickers:
        row = by_ticker.get(t, {})
        tabs.append(
            UpdatesTabResponse(
                scope=t,
                title=t,
                company_name=row.get("company_name"),
                change_percent=_change(t),
                logo_url=row.get("logo_url"),
                is_market_tab=False,
                is_locked=t not in visible_set,
                asset_type=classes.get(t) or resolve_asset_class(t, row.get("asset_type")),
                price=_two_dp(_quote_number(t, "price")),
                market_cap=_market_cap(t),
                # The star date: on the group path the row is the metadata read, on the
                # fallback path `_read_watchlist` — both select `added_at`. Never raises.
                added_at=iso_utc_millis(row.get("added_at"), ticker=t),
            )
        )

    logger.info(
        "Updates tabs for user=%s: %d pills (%d quoted)",
        user_id, len(tabs), len(quotes),
    )
    return UpdatesTabsResponse(
        tabs=tabs,
        group_name=group_name,
        locked_count=locked_count,
        tier_required=tier_required,
    )


# ── Feed ──────────────────────────────────────────────────────────────

@router.get("/feed", response_model=UpdatesFeedResponse)
async def get_updates_feed(
    scope: str = Query(MARKET_SCOPE, description="'__MARKET__' or a ticker symbol"),
    limit: int = Query(50, ge=1, le=50),
    # Page-through of history. A ticker scope's deep page reaches back into FMP's own
    # history when the cache runs out (`NewsCacheService._deep_page`, 2026-12-21: a thin
    # ticker such as JOBY used to stop after a handful of stories); the Market feed keeps
    # its rows for 36 h (`MARKET_CACHE_TTL_HOURS`). Bounded so a scripted deep-offset scan
    # cannot make Postgres walk, or FMP serve, an unbounded range.
    offset: int = Query(0, ge=0, le=500),
    # Public, but throttled: a cache MISS costs a live FMP call, and an
    # unrecognised scope never caches, so an unthrottled loop over junk scopes
    # would drain the FMP quota. The sweeper's spend ceilings do not cover this
    # path — they govern Gemini, not FMP.
    _rate_limit=StandardRateLimit,
    # A DEEP page (offset > 0) also spends the account's news-history token — the SAME
    # bucket as the five detail `/news` routes, so paging Updates and a News tab together
    # cannot double the FMP reach-back ceiling (review #4). Page 0 never pays.
    _history: None = NewsHistoryRateLimit,
):
    """One tab's content: the news timeline plus its AI Insights card.

    Bundled into a single request because the client needs both to render a tab,
    and two round-trips on every tab switch is a visible stall on cellular.
    """
    scope = scope.strip().upper() if scope != MARKET_SCOPE else MARKET_SCOPE
    if not _valid_scope(scope):
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message=f"Invalid scope: {scope!r}",
            user_message="That feed isn't available.",
            details={"scope": scope},
        )

    news = get_news_cache_service()
    insights = get_news_insight_service()

    async def _read_feed() -> Dict[str, Any]:
        if scope == MARKET_SCOPE:
            return await news.get_market_news(limit=limit, offset=offset)
        # Crypto symbols go to FMP's `news/crypto`. Measured 2026-09-20: the
        # two routes return the SAME rows for a pair symbol, so this is a
        # contract choice (the crypto feed is the one documented to carry
        # pairs), not a workaround — but the sweeper and the pre-warmer must
        # route the same way, or one writer's rows would differ from the
        # other's under the SAME cache key.
        return await news.get_ticker_news(
            scope, limit=limit, is_crypto=is_crypto_scope(scope),
            offset=offset,
        )

    # Page 0 reads the Insights card BESIDE the timeline, not after it: the card read
    # needs only the scope, and a card that misses its 5-minute memory tier is a Supabase
    # round trip (~75-100 ms) that used to sit in series behind the news read. A gather,
    # not a detached task: nothing outlives the request, and a request that goes away
    # cancels both reads together (as it cancelled whichever one was running before).
    # The cost is one wasted, parallel card read when the feed fails or is empty.
    # Page > 0 never reads the card (see below).
    reads = [_read_feed()]
    if offset == 0:
        reads.append(insights.get_cards([scope]))
    results = await asyncio.gather(*reads, return_exceptions=True)
    for res in results:
        if isinstance(res, BaseException) and not isinstance(res, Exception):
            raise res            # a cancellation is never turned into a response
    feed = results[0]
    cards_res = results[1] if len(results) > 1 else None

    if isinstance(cards_res, Exception):
        # An unavailable insight must never take down the timeline: logged here (whatever
        # happens to the feed), and the card is simply left out below.
        logger.warning(
            "Updates insight read failed for scope=%s: %s: %s",
            scope, type(cards_res).__name__, cards_res,
        )

    if isinstance(feed, NewsPageUnavailable):
        # An expected, retryable failure of a deeper page (a cache read that failed twice):
        # a WARNING without a stack, like the detail /news routes — 503 NEWS_UNAVAILABLE,
        # never an empty page the client would read as the end of the feed.
        logger.warning(
            "Updates feed page unavailable for scope=%s offset=%d: %s",
            scope, offset, feed,
        )
        return error_response_from_exception(feed, ticker=scope, step="updates_feed")
    if isinstance(feed, Exception):
        logger.error(
            "Updates feed failed for scope=%s: %s: %s",
            scope, type(feed).__name__, feed, exc_info=feed,
        )
        return error_response_from_exception(feed, ticker=scope, step="updates_feed")

    raw_articles = feed.get("articles") or []
    articles = [_to_article(a) for a in raw_articles]

    # Insight: cache read only. Never blocks on Gemini.
    #
    # Page 0 ONLY. The card sits above the timeline and the client already has
    # it; re-sending it on every scroll page would cost a Supabase read per page
    # and — worse — a page-2 fallback card would be built from page 2's
    # articles, i.e. a summary of yesterday's news replacing today's.
    insight: Optional[AIInsightCardResponse] = None
    insight_web_only = False
    if offset == 0:
        now = datetime.now(timezone.utc)

        # TWO windows over the SAME in-memory rows (no extra I/O), because they answer
        # two different questions and conflating them is what made a tab show a feed
        # full of today's news above no Insights card at all:
        #
        #   feed_recent — does this scope have ANY news in the badge window? That is
        #     the show/hide question, and it is a property of the FEED the user is
        #     looking at, not of the subject filter.
        #   subject_recent — which of those articles are about THIS ticker? That is a
        #     property of the AI card's corpus, and it only decides the badge here.
        #
        # The subject filter used to gate both. A ticker whose recent coverage is all
        # peer/sector wraps (PLUG's hydrogen round-ups are the canonical case) filtered
        # to empty and got NO card — while the timeline directly beneath it listed the
        # very articles that had just been filtered out. Reported from TestFlight as
        # "on PLUG it doesn't have Insight at all".
        #
        # Both windows leave out holdings filings and law-firm solicitations (the selector
        # drops them, 2026-10-11): a window holding only those has no news to summarise,
        # so it shows no card, and the fallback never lists one as a headline. The
        # timeline (`articles` above) still carries them.
        feed_recent, feed_window = select_recent_corpus(raw_articles, now)
        # Who the card is about: read by its window and by the count of newer stories.
        subject = {
            "scope": None if scope == MARKET_SCOPE else scope,
            # A coin's name is a pure lookup, so it costs this hot path nothing.
            # An equity's is the name the SWEEPER windowed its corpus with
            # (`subject_name_for`, a process-local memo it fills each sweep — never a
            # DB read per feed load): the two callers of `select_recent_corpus` must
            # agree, or this subject set is smaller than the one the card summarised
            # and the badge widens past it ("48h" over a 24h card). None until the
            # first sweep after a restart — symbol + lead tag alone, as before.
            # GATED on is_crypto_scope: LINK / BTC / ATOM / ONE are listed
            # securities whose tickers collide with coin names.
            "company_name": (
                crypto_display_name(scope) if is_crypto_scope(scope)
                else subject_name_for(scope)
            ),
        }
        subject_recent, subject_window = select_recent_corpus(raw_articles, now, **subject)
        # Entered over an EMPTY window too (2026-11-12, "Web search fills it"): a jumper
        # with no FMP news in its window may hold a card written from the jump search's
        # web pages ALONE, and that card is the one thing served over an empty feed.
        if not isinstance(cards_res, Exception):
            try:
                cards = cards_res or {}       # read above, beside the timeline
                card = cards.get(scope)
                if not isinstance(card, dict):
                    card = None
                web_only = card is not None and card.get("web_only") is True
                if web_only and not web_only_card_visible(card, now):
                    # Shown on the ET day it was written ONLY (owner, 2026-11-12): its
                    # pages explain one day's move in one direction. Never a silent hide.
                    # Scope and age only — never the card's text or its pages.
                    age_h = _card_age_hours(card, now)
                    age_txt = f"{age_h:.1f}" if age_h is not None else "unknown"
                    if _first_web_only_hide(scope, card):
                        logger.warning(
                            "Updates insight: hiding web-only card for scope=%s age_h=%s "
                            "(not written on today's ET date)", scope, age_txt,
                        )
                    else:
                        logger.debug(
                            "Updates insight: still hiding web-only card for scope=%s "
                            "age_h=%s", scope, age_txt,
                        )
                    card = None
                    web_only = False
                if (card is not None and _move_marker_kind(card) == KIND_NONE
                        and _current_move_card(card, scope, now) is None):
                    # A no-cause move card ("no news explains the move yet", 2026-11-27) whose
                    # move is no longer the current one — an equity's from an EARLIER ET day, a
                    # coin's 24 h old (`_current_move_card`), or an unreadable / future time:
                    # its "yet" and its move were that day's, so it gives way to the headline
                    # list, as an aged web-only card does. Scope and age only — never the text.
                    age_h = _card_age_hours(card, now)
                    age_txt = f"{age_h:.1f}" if age_h is not None else "unknown"
                    if _first_move_none_hide(scope, card):
                        logger.warning(
                            "Updates insight: hiding no-cause move card for scope=%s age_h=%s "
                            "(%s)", scope, age_txt,
                            f"not written in the last {PRIMARY_WINDOW_HOURS} h"
                            if is_crypto_scope(scope) else "not written on today's ET date",
                        )
                    else:
                        logger.debug(
                            "Updates insight: still hiding no-cause move card for scope=%s "
                            "age_h=%s", scope, age_txt,
                        )
                    card = None
                    web_only = False
                if not feed_recent and not web_only:
                    # An empty window shows no card (as before 2026-11-12) — a plain or
                    # MIXED card included, and no headline fallback (nothing to list).
                    card = None
                elif card is None and feed_recent:
                    # No AI card yet (cold scope, or the sweeper hasn't reached
                    # it). Serve the honest headline list, built ONLY from the
                    # in-window articles so it cannot claim a longer lookback over
                    # old news. The card's `refreshing` flag says whether the
                    # sweeper is actually awake to replace it — outside market
                    # hours it is not, and promising otherwise is what pinned the
                    # UI on "Catching up…" all weekend. It is the sweeper's SCHEDULE,
                    # not a verdict on this scope: `subject_recent` is deliberately not
                    # consulted (a jumper may still get a web-only card over an empty
                    # subject window — see `build_fallback_card`).
                    #
                    # Built from the UNFILTERED window on purpose. The fallback makes
                    # no claim of authorship — its bullets ARE the headlines, verbatim
                    # and unsynthesised — so peer coverage in the list is something the
                    # reader can see and judge. The Hydrogen-selloff incident this
                    # filter exists to prevent was an AI card ASSERTING a peer wrap as
                    # this ticker's story; a literal headline list asserts nothing.
                    card = insights.build_fallback_card(scope, feed_recent)
                if card is not None:
                    # AI card badge reflects the ACTUAL freshness window: "24h" when
                    # the scope has at least MIN_CORPUS_ARTICLES stories in the last
                    # 24h, else the window the corpus had to widen to ("48h", or
                    # 72/96h across a closed market), and never less than the card's
                    # own age. The deterministic fallback keeps its own "Latest
                    # headlines" label.
                    #
                    # Measured over the SUBJECT corpus, because that is what the
                    # sweeper summarised. When that corpus is empty the card's own
                    # inputs have aged out of the window entirely, so "48h" is the
                    # least it can say. Badging it from the FEED window instead would
                    # print "24h" over a brief written days ago, on the strength of
                    # peer articles that were never in it.
                    if web_only:
                        # Its pages were at most ~24 h old when kept, and it is shown on
                        # its ET day only: never the recomputed corpus window (the FMP
                        # corpus is not what it summarised, and may be empty).
                        card = {**card, "badge": WEB_ONLY_BADGE}
                    elif (card.get("ai_generated", True)
                          and _current_move_card(card, scope, now) is not None):
                        # A move card written TODAY (2026-11-27; a coin's, in the last 24 h —
                        # `_current_move_card`) summarised the move corpus — since the previous
                        # close, at least 24 h — so its own window is "24h", floored by any
                        # older story it CITES; never the recomputed subject window (a Monday's
                        # "72h" from Friday's stories it never cited), and stated over an empty
                        # subject window too. Once its move is over it is an ordinary card with
                        # the ordinary badge.
                        cited = cited_window_floor(card.get("sources"), raw_articles, now)
                        window_hours = max(_MOVE_CARD_MIN_BADGE_HOURS, cited or 0)
                        card = {**card, "badge": f"{window_hours}h"}
                    elif card.get("ai_generated", True):
                        # The recompute can under-claim once a thin day fills in:
                        # a brief written over 48h (yesterday's story cited) must
                        # not read "24h" because three fresh articles landed while
                        # the sweeper was capped. The card's own sources are the
                        # floor — see `cited_window_floor`. So is its AGE: nothing
                        # rewrites a card while the market is closed, and Thursday's
                        # was badged "24h" on Monday because none of its sources was
                        # left on the first page (2026-12-28).
                        cited = cited_window_floor(card.get("sources"), raw_articles, now)
                        age_h = _card_age_hours(card, now)
                        window_hours = max(
                            subject_window if subject_recent else CORPUS_WINDOW_HOURS,
                            cited or 0,
                            window_for_age(age_h) if age_h is not None else 0,
                        )
                        card = {**card, "badge": f"{window_hours}h"}
                    # `web_assisted` (a card written with the jump search's web pages),
                    # `web_only` (written from those pages alone) and `move` (a move card's
                    # kind and direction) are server-only markers for chat and the widget:
                    # never on the wire. `is_stale` stays as read.
                    card = {
                        k: v for k, v in card.items()
                        if k not in _SERVER_ONLY_CARD_KEYS
                    }
                    if card.get("ai_generated", True):
                        # The headline list is built from these very stories: nothing to say.
                        card["newer_stories"] = count_newer_stories(
                            raw_articles, card.get("generated_at"), now, **subject,
                        )
                    insight = AIInsightCardResponse(**card)
                    insight_web_only = web_only
            except Exception as e:
                # An unavailable insight must never take down the timeline. Logged without
                # `str(e)` or a traceback: a card's text (web pages, for a web-only card)
                # would ride in either — `_insight_failure_detail` names the class, the
                # failing fields and the raising line instead.
                logger.warning(
                    "Updates insight read failed for scope=%s: %s",
                    scope, _insight_failure_detail(e),
                )

    # An empty page 0 because the feed could not be READ is not "no recent stories": the
    # app shows its retry state on this error. Not while a card (a web-only one) can still
    # be served, and never on a deeper page, whose reader already has stories.
    if offset == 0 and not articles and insight is None:
        outage = news_outage(feed, scope)
        if outage is not None:
            logger.warning("Updates feed for scope=%s: %s", scope, outage)
            return error_response_from_exception(outage, ticker=scope, step="updates_feed")

    # A full page implies there may be another; a short page is provably the
    # end. Also stop at the `offset` ceiling so the client cannot chase a page
    # the query parameter would reject.
    #
    # The Market feed answers this itself: it hides single-company stories after the
    # read, so its page length no longer says whether more exist — it scans until it
    # knows (`NewsCacheService._get_cached_market_page`). Every other feed (and the
    # Market's cold fetch) leaves the key out and keeps the page-length rule.
    #
    # When the feed answers, the ceiling counts the rows SERVED (review round 4,
    # r4-contract-2): the app's next offset is the number of rows it received
    # (`loadedOffset += dtos.count`), the same rule as the detail routes
    # (`news_feed_from_payload`). `offset + limit` ended a short deep page (460 + 30 rows)
    # one page early. An EMPTY page never says "more": the app would re-ask the same
    # offset forever.
    feed_has_more = feed.get("has_more")
    if isinstance(feed_has_more, bool):
        has_more = feed_has_more and bool(articles) and (offset + len(articles)) <= 500
    else:
        has_more = len(articles) >= limit and (offset + limit) <= 500

    logger.info(
        "Updates feed scope=%s articles=%d offset=%d has_more=%s cached=%s insight=%s",
        scope, len(articles), offset, has_more, feed.get("cached"),
        "ai_web_only" if (insight and insight_web_only)
        else "ai" if (insight and insight.ai_generated)
        else "fallback" if insight else "none",
    )
    return UpdatesFeedResponse(
        scope=scope,
        articles=articles,
        insight=insight,
        cached=bool(feed.get("cached")),
        cache_age_seconds=feed.get("cache_age_seconds"),
        offset=offset,
        has_more=has_more,
    )


# ── Enrichment ────────────────────────────────────────────────────────

@router.post("/news/enrich", response_model=EnrichUpdatesNewsResponse)
async def enrich_updates_news(
    body: EnrichUpdatesNewsRequest,
    # Throttled: this is the one public path that can trigger a paid Gemini call.
    _rate_limit=NewsEnrichRateLimit,
):
    """AI-enrich specific timeline articles (bullets + sentiment), on demand.

    Delegates to the existing shared enrichment path — there is deliberately no
    second AI implementation for this screen.
    """
    scope = body.scope.strip().upper() if body.scope != MARKET_SCOPE else MARKET_SCOPE
    if not _valid_scope(scope):
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message=f"Invalid scope: {scope!r}",
            user_message="That feed isn't available.",
            details={"scope": scope},
        )

    # Drop client-side placeholder ids (temp_/raw_) — they are not DB rows, so
    # sending them would just widen the IN () clause for nothing.
    ids = [
        i for i in dict.fromkeys(body.article_ids or [])
        if i and not i.startswith(("temp_", "raw_", "sample_"))
    ]
    if not ids:
        return EnrichUpdatesNewsResponse(scope=scope, articles=[])
    if len(ids) > 50:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message=f"Too many article_ids: {len(ids)} (max 50)",
            user_message="Too many articles requested at once.",
            details={"count": len(ids)},
        )

    try:
        enriched = await get_news_cache_service().enrich_articles(scope, ids)
    except Exception as e:
        logger.error(
            "Updates enrichment failed for scope=%s (%d ids): %s: %s",
            scope, len(ids), type(e).__name__, e, exc_info=True,
        )
        return error_response_from_exception(e, ticker=scope, step="updates_enrich")

    return EnrichUpdatesNewsResponse(
        scope=scope, articles=[_to_article(a) for a in enriched]
    )


# ── News-sentiment timeline ───────────────────────────────────────────

@router.get("/sentiment-trend", response_model=SentimentTrendResponse)
async def get_updates_sentiment_trend(
    scope: str = Query(MARKET_SCOPE, description="'__MARKET__' or a ticker symbol"),
    days: int = Query(30, description="7, 30 or 90"),
    _rate_limit=StandardRateLimit,
):
    """Per-ET-day counts of the headlines Cay AI scored bullish / bearish / neutral.

    Reads the label log only (migration 180) — no model call, no FMP call. The labels
    are the ones the per-article enrichment already produced; see
    ``news_sentiment_trend_service`` for what they cover and what they do not.
    """
    scope = scope.strip().upper() if scope != MARKET_SCOPE else MARKET_SCOPE
    if not _valid_scope(scope):
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message=f"Invalid scope: {scope!r}",
            user_message="That feed isn't available.",
            details={"scope": scope},
        )
    if days not in TREND_DAYS:
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            message=f"Invalid days: {days!r} (expected one of {list(TREND_DAYS)})",
            user_message="That time range isn't available.",
            details={"days": days},
        )

    try:
        trend = await get_news_sentiment_trend_service().get_trend(scope, days)
    except SentimentTrendUnavailable as e:
        # Handled and retryable (a Supabase blip, or migration 180 not yet applied). The
        # app hides the chart; the log line is what tells the two causes apart.
        logger.warning(
            "Updates sentiment trend unavailable for scope=%s days=%d: %s",
            scope, days, e,
        )
        return make_error_response(
            ErrorCode.SENTIMENT_TREND_UNAVAILABLE,
            message=f"Sentiment trend read failed for {scope}: {e}",
            details={"scope": scope, "days": days},
        )

    return SentimentTrendResponse(**trend)


# ── Mapping ───────────────────────────────────────────────────────────

def _opt_str(value: Any) -> Optional[str]:
    """Coerce any non-None value to ``str``; pass None through.

    Every ``Optional[str]`` field below is fed a raw cache value that, on a
    cold FMP miss, may be a non-string (FMP occasionally returns a JSON array
    for ``image`` or a number for a field). Handing that straight to a Pydantic
    v2 ``Optional[str]`` raises ``ValidationError`` — a 500 for the WHOLE feed
    because of one degraded article — and the SAME shared row still renders on
    the ticker-detail News tab, which coerces via the identical helper in
    ``schemas/news.py``. Coerce here so one bad row degrades to a valid string
    instead of taking down the timeline.
    """
    if value is None or isinstance(value, str):
        return value
    return str(value)


def _to_article(row: Dict[str, Any]) -> UpdatesArticleResponse:
    """Map a cache row to the API shape, guarding every field iOS decodes.

    ``sentiment`` stays None when the article has not been AI-enriched: the
    cache stores a normalized 'neutral' for un-analysed rows, and forwarding
    that would render a confident badge no model produced.
    """
    ai_processed = bool(row.get("ai_processed"))
    sentiment = row.get("sentiment")
    if not ai_processed or sentiment in (None, ""):
        sentiment = None
    else:
        sentiment = str(sentiment).strip().lower()

    bullets = row.get("summary_bullets") or []
    if not isinstance(bullets, list):
        bullets = []

    related = row.get("related_tickers") or []
    if not isinstance(related, list):
        related = []

    try:
        confidence = int(row.get("sentiment_confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0

    return UpdatesArticleResponse(
        id=str(row.get("id") or ""),
        headline=str(row.get("headline") or ""),
        summary=_opt_str(row.get("summary")),
        summary_bullets=[str(b) for b in bullets if isinstance(b, str)],
        sentiment=sentiment,
        sentiment_confidence=max(0, min(100, confidence)),
        source_name=_opt_str(row.get("source_name")),
        source_logo_url=_opt_str(row.get("source_logo_url")),
        published_at=_opt_str(row.get("published_at")),
        thumbnail_url=_opt_str(row.get("thumbnail_url")),
        article_url=_opt_str(row.get("article_url")),
        related_tickers=[str(t) for t in related if t],
        ai_processed=ai_processed,
    )
