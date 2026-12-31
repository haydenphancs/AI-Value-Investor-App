"""
Whale Service — Dual-source aggregation engine for the Whales tab.

Routes institutional funds to FMP 13F endpoints and politicians to
FMP Congressional Trading endpoints, then normalizes both into a
unified response model for the Swift frontend.

Design:
- Three-tier caching: in-memory TTL → Supabase snapshots → FMP origin.
- All external calls run concurrently via asyncio.gather.
- Each section degrades gracefully on failure.
- 13F data changes quarterly; congressional data monthly.
"""

import asyncio
import contextlib
import math
import re
import time as _time
import uuid
import weakref
from datetime import date, datetime, timedelta, timezone
from typing import Optional, Iterable, List, Dict, Any, Mapping, Set, Tuple
import logging

from app.integrations.fmp import (
    get_fmp_client,
    FMPClient,
    FMPPartialPageException,
)
from app.database import get_supabase
from app.utils.inflight import fail_shared_future
from app.utils.period_labels import filing_period_display
from app.services.corporate_actions_service import (
    corporate_actions_source,
)
# The 13F split block lives in `thirteen_f_splits` (shared with the Trillion-Dollar Club
# builder). The old private names stay importable from here: `scripts/hydrate_whales.py`
# and the whale tests import `_split_ratio_in_window` / `_suspicious_split_tickers` from
# this module.
from app.services.thirteen_f_splits import (
    SPLIT_RETRY_DAYS,
    split_retries_over,
    resolve_13f_split_adjustments,
    split_ratio_in_window as _split_ratio_in_window,
    suspicious_split_tickers as _shared_suspicious_split_tickers,
)
# The 13F diff, and every sentence said about it: shared with `scripts/hydrate_whales.py`.
from app.services._whale_13f_diff import (
    align_13f_symbols,
    apply_company_names,
    diff_13f_quarters,
    log_unnamed_13f_value,
    no_trade_is_proven,
    rule_based_sentiment,
    readable_13f_book,
    take_flows,
    traded_behavior,
)
from app.services._whale_common import (
    MAX_SPLIT_LOOKUPS as _MAX_SPLIT_LOOKUPS,
    parse_congress_amount_bounds,
    sum_amount_bounds,
    format_amount_range,
    format_amount_short,
    compute_activity,
    Activity,
    ACTIVITY_CURRENT,
    ACTIVITY_LATE,
    ACTIVITY_UNKNOWN,
    DATA_SOURCE_13F,
    complete_name_lines,
    congress_range_from_insights,
    without_name_lines,
    snapshot_db_row,
    thirteen_f_holdings,
    thirteen_f_raw_hash,
    thirteen_f_share_rows,
    full_book_13f_dates,
    select_13f_comparison,
    thirteen_f_dates_row_quarter,
    unconfirmed_sector,
    uncompared_13f_behavior,
    uncompared_13f_sentiment,
    AnnualReturn,
    annual_return_13f,
    thirteen_f_predecessor,
    compute_13f_cagr,
    compute_ticker_cagr,
    return_label_for,
    unavailable_return_label,
    RETURN_OK,
    RETURN_INSUFFICIENT,
    RETURN_UNAVAILABLE,
    CONGRESS_MAX_GROUPS,
    congressional_raw_hash,
    # The sector donut: the SHARE holdings' company-profile sectors (v5, 2026-12-10).
    SECTOR_COLORS,
    DEFAULT_SECTOR_COLOR,
    SECTOR_OTHER,
    SECTOR_UNRESOLVED_MAX_PCT,
    has_fund_flags,
    profile_sector,
    sector_classify_prefix,
    sectors_from_holdings,
    carried_sector_map,
    stamp_holding_sectors,
)

from app.services._whale_congress import (
    MAX_HOLDINGS as CONGRESS_MAX_HOLDINGS,
    CongressBook,
    StoredFiling,
    apply_congress_sync,
    build_congress_book,
    is_crypto_trade_name,
    normalize_congress_ticker,
    pin_to_stored_dates,
    plan_congress_sync,
    read_stored_filings,
)
from app.services._whale_row_rules import collapse_redated_twins, iso_day
from app.services.asset_class import profile_is_fund

# A snapshot persisted WITHOUT `raw_hash` was built while a split lookup was failing
# (see `_process_13f_path`). The in-app path serves it as-is for this long, then
# re-derives; the daily hydrator re-derives regardless (its hash compare never matches
# NULL). Bounds the FMP spend of a prolonged outage to one attempt per hour per whale.
_DEGRADED_SNAPSHOT_RETRY_SECONDS = 3600
from app.services.entitlements import (
    FREE_TIER_WHALE_NAME,
    TIER_FREE,
    TIER_PRO,
    is_free_tier_whale,
    normalize_tier,
    required_tier_for_whales,
    whale_detail_unlocked,
    whale_follow_limit,
)
from app.schemas.whale import (
    TrendingWhaleResponse,
    WhaleProfileResponse,
    WhaleHoldingResponse,
    WhaleTradeGroupResponse,
    WhaleTradeResponse,
    WhaleSectorAllocationResponse,
    WhaleBehaviorSummaryResponse,
    WhaleTradeGroupActivityResponse,
    WhaleAlertBannerResponse,
    FollowResponse,
)
from app.utils.supabase_errors import retry_idempotent_async, retry_idempotent_sync
from app.utils.postgrest_paging import fetch_all_rows
from app.utils.supabase_async import sb_exec

logger = logging.getLogger(__name__)


# ── Constants ────────────────────────────────────────────────────────

# SECTOR_COLORS / DEFAULT_SECTOR_COLOR live in `_whale_common` (imported above) — the
# nightly hydrator and this service draw the same donut from the same table.
# The live path's cap on extra FMP profile calls for the sector donut, per build (the
# profile enrichment already looked up the top 30 holdings).
_LIVE_SECTOR_PROFILE_BUDGET = 30

RISK_PROFILE_LABELS: Dict[str, str] = {
    # Never "Safe": no label may tell a reader that a stock portfolio is safe (migration 187).
    "conservative": "Conservative",
    "moderate": "Moderate",
    "aggressive": "Aggressive",
    "very_aggressive": "High Risk",
}



# Sentinel for "this stored number could not be coerced to a finite float".
# Distinct from 0.0 so `_stat_disclosure` can tell "genuinely flat" from "unusable"
# and degrade to the honest em-dash tile instead of a confident green "+0.0%".
_UNUSABLE_NUMBER = object()

# Explicit row caps. PostgREST silently truncates any un-limited select at 1000 rows,
# so an absent .limit() is not "no limit" — it is an invisible one.
_TRADE_GROUPS_PAGE = 20
#: Trades one CARD carries (profile, group list). The group DETAIL sends every row.
_TRADES_PER_PAGE = 50
#: Trade-group cards on the profile, and how many stored groups are looked at to pick them.
_PROFILE_TRADE_GROUPS = 5
_PROFILE_GROUP_CANDIDATES = 12
#: Rows served to "Recent Trades", picked from a much wider read (`_ACTIVITY_FEED_WINDOW`):
#: the query can only sort by the stored `date`, the feed sorts by when a filing went PUBLIC.
_ACTIVITY_FEED_PAGE = 100
_ACTIVITY_FEED_WINDOW = 1000
_ROSTER_PAGE = 500
#: A quarter's 13F is due this long after the quarter ends (the feed's stand-in for the
#: filing date, which nothing stores).
_13F_DUE_DAYS = 45
#: `recent_trade_count`: a politician's disclosures in this window …
_CONGRESS_COUNT_DAYS = 90
#: … and how far back a 13F filer's newest quarter can end while it still reads as current
#: or one quarter late (45 days' filing lag + two quarters, with slack).
_13F_COUNT_DAYS = 240
#: company_profile_cache symbols per `in_()` read — the list travels in the request URL.
_ASSET_TYPE_CHUNK = 150

# ── Profile-cache shape version ──────────────────────────────────────────────
#
# `whale_profile_cache` stores an ASSEMBLED `WhaleProfileResponse`, so a code change to
# the assembly must invalidate it. That used to be done by DELETING EVERY ROW in the
# `main.py` lifespan — which also fired on an OOM, a health-check flap or an instance
# rotation, leaving all 56 whales Tier-2 cold for reasons that had nothing to do with a
# deploy. The first visitor to each then paid a full rebuild.
#
# The stored JSON carries the version it was built with, and any other version (or none) is
# a miss. Bump it when the assembled shape or a figure in it changes; leave it alone for
# every other deploy. It replaced a timestamp floor on 2026-12-19: a floor must be at or
# before the deploy, and every row the OLD build wrote between the two passed it.
#
# 2: rows built from a truncated trades read (cards with no trades and a midpoint figure),
#    with a range re-summed from capped rows, or with `asset_type` never set.
# 3: "Exited: V, MA, UNH" that did not say how many it leaves out, and a politician's guessed
#    weights, trade types and "New positions" line.
WHALE_PROFILE_SHAPE = 3
_PROFILE_SHAPE_KEY = "_shape"      # ignored by `WhaleProfileResponse`, an older build included

# How far a sector breakdown may sum from 100% before it is corrected. Wide enough to
# absorb per-slice rounding to 1 dp across ~12 slices, narrow enough that a genuinely
# wrong breakdown is caught.
_SECTOR_SUM_TOLERANCE = 1.5

# Fixed namespace for `_snapshot_group_id`. Must never change: it is what makes a
# snapshot-derived group keep one identity across requests and processes.
_SNAPSHOT_GROUP_NS = uuid.UUID("6f9d1c2a-4b7e-5d38-9a10-c7f2e5b41d90")

# ── In-Memory TTL Caches ────────────────────────────────────────────

_whale_list_cache: Dict[str, Tuple[float, Any]] = {}
WHALE_LIST_CACHE_TTL = 300  # 5 minutes

_whale_profile_cache: Dict[str, Tuple[float, Any]] = {}
WHALE_PROFILE_CACHE_TTL = 3600  # 1 hour

_whale_activity_cache: Dict[str, Tuple[float, Any]] = {}
WHALE_ACTIVITY_CACHE_TTL = 600  # 10 minutes

_filing_dates_cache: Dict[str, Tuple[float, Any]] = {}
FILING_DATES_CACHE_TTL = 86400  # 24 hours — filing dates change quarterly

# In-flight profile builds — dedup concurrent cache-miss rebuilds so N
# simultaneous requests for the same whale share ONE expensive FMP build
# (CLAUDE.md invariant #4), instead of a thundering herd of redundant fan-outs.
# The shared build is follow-state-free; each caller overlays its own per-user
# follow state on the result.
_whale_profile_inflight: Dict[str, "asyncio.Future"] = {}

# Moved by `invalidate_whale_profile` / `_invalidate_follow_caches`. A build reads the
# generation BEFORE it reads any data and writes no cache when it moved meanwhile: popping an
# entry does nothing about a build already running on the old rows, which would put them
# straight back for the whole TTL. Bounded by the number of whales.
_whale_profile_generation: Dict[str, int] = {}
_whale_activity_generation: int = 0


def invalidate_whale_profile(whale_id: str) -> None:
    """Forget every in-process copy of this whale's data, after its rows were rewritten.

    The nightly sweep runs in the web process, so deleting the `whale_profile_cache` row
    alone left the old profile in Tier 1 for up to an hour beside a feed that already listed
    the new filing. Also empties the activity feeds: which users follow this whale is not
    known here, and a feed row can name a trade group that was just removed. The caller
    deletes the Supabase row. Call on the event-loop thread; does no I/O and never raises.
    """
    global _whale_activity_generation
    try:
        wid = str(whale_id)
        _whale_profile_generation[wid] = _whale_profile_generation.get(wid, 0) + 1
        _whale_profile_cache.pop(f"profile:{wid}", None)
        _whale_activity_generation += 1
        _whale_activity_cache.clear()
    except Exception as e:  # noqa: BLE001 — called at the end of a successful write
        logger.warning(
            "[whale_profile] invalidate failed for %s: %s: %s", whale_id, type(e).__name__, e,
        )


def _profile_generation(whale_id: Any) -> int:
    return _whale_profile_generation.get(str(whale_id), 0)


def _cache_get(cache: Dict, key: str, ttl: int) -> Optional[Any]:
    entry = cache.get(key)
    if entry is None:
        return None
    ts, value = entry
    if _time.monotonic() - ts > ttl:
        del cache[key]
        return None
    return value


# Hard cap per cache. This module keeps SEVERAL dicts and passes the target in, which is why
# it needs its own bounded setter rather than the module-level one the other services use.
# Unbounded, each grew with the number of distinct whales/tickers ever requested and was
# never pruned — `_cache_get` only drops a key when that same key is read again after expiry.
_CACHE_MAX_ENTRIES = 1024


def _cache_set(cache: Dict, key: str, value: Any) -> None:
    # Move-to-end on write so the head is the least-recently-written, then evict from it.
    cache.pop(key, None)
    cache[key] = (_time.monotonic(), value)
    if len(cache) > _CACHE_MAX_ENTRIES:
        for _old in list(cache.keys())[: len(cache) - _CACHE_MAX_ENTRIES]:
            cache.pop(_old, None)


# ── Tier redaction (Whales are Pro/Max — entitlements.whale_detail_unlocked) ─────────

# Resolved once per process from `whales.name`. A miss is NOT cached as None: the registry
# sync may not have run yet on a cold database, and caching that would make the free whale
# permanently unavailable until the next deploy.
_free_whale_id: Optional[str] = None


def reset_free_whale_cache() -> None:
    """Forget the memoized free-tier whale id.

    `free_tier_whale_id` caches the uuid in a module global for the process lifetime,
    and `is_free_tier_whale` matches on the MUTABLE display name "Bill Gates". A
    registry sync resolves renames by CIK, so renaming that row silently strips every
    Free account of its one followable whale until the next deploy. Called from the
    registry-sync path and available to the app lifespan.
    """
    global _free_whale_id
    _free_whale_id = None


def whale_detail_allowed(tier: Optional[str], whale_id: str, sb) -> bool:
    """May this caller see the position-level detail for THIS whale?

    Paid tiers: always. Free: only for the designated free whale — they get one investor in
    full so the feature demonstrates itself end to end, rather than a feed whose every row
    dead-ends in a paywall.
    """
    if whale_detail_unlocked(tier):
        return True
    free_id = free_tier_whale_id(sb)
    return free_id is not None and str(whale_id) == str(free_id)


def free_tier_whale_id(sb) -> Optional[str]:
    """The uuid of the one whale a Free account may track, or None if unresolvable.

    Kept out of `entitlements.py` on purpose — that module is pure data + pure functions,
    and this needs a Supabase read. Returning None must make the caller fail CLOSED (no
    whale is followable on Free) rather than open.
    """
    global _free_whale_id
    if _free_whale_id is not None:
        return _free_whale_id
    try:
        result = (
            sb.table("whales")
            .select("id,name")
            .ilike("name", FREE_TIER_WHALE_NAME)
            .limit(1)
            .execute()
        )
        rows = result.data or []
        if not rows:
            logger.warning(
                "Free-tier whale %r not found in the whales table — Free accounts can "
                "follow nobody until the registry sync runs",
                FREE_TIER_WHALE_NAME,
            )
            return None
        _free_whale_id = rows[0]["id"]
        return _free_whale_id
    except Exception as e:
        logger.warning(
            "Free-tier whale lookup failed (%s: %s) — treating as unresolved",
            type(e).__name__, e,
        )
        return None


# A neutral behaviour summary for a locked profile. `behavior_summary` is the one
# non-defaulted field on WhaleProfileResponse, so it cannot simply be dropped — and
# blanking it is better than shipping the real one, since the strings it holds
# ("Accumulating", "Technology") ARE the withheld position detail in prose form.
_LOCKED_BEHAVIOR = WhaleBehaviorSummaryResponse(
    action="", primary_focus="", secondary_action="", secondary_focus=""
)


class WhaleFollowLockedException(Exception):
    """The caller's plan does not allow tracking this whale.

    Carries the numbers so the endpoint can put them in `details` — the error copy stays
    number-free so the limit lives in exactly one place (`WHALE_FOLLOW_LIMITS`).
    """

    def __init__(self, tier_required: str, limit: Optional[int], reason: str) -> None:
        super().__init__(reason)
        self.tier_required = tier_required
        self.limit = limit
        self.reason = reason


class WhaleUnknownException(Exception):
    """The whale id in a follow / unfollow names no investor (unknown, or not a uuid)."""


def _names_an_unknown_whale(exc: BaseException) -> bool:
    """Did Postgres refuse this follow because the WHALE does not exist?

    22P02 = the id is not a uuid. 23503 = a foreign key, and `whale_follows` has two: only the
    whale one counts. An account with no `public.users` row is a different failure, and
    "this investor is gone" would be the wrong answer to it."""
    code = str(getattr(exc, "code", "") or "")
    if code == "22P02":
        return True
    text = f"{getattr(exc, 'message', '') or ''} {getattr(exc, 'details', '') or ''}"
    return code == "23503" and "whale_id" in text


def _apply_follow_locks(
    whales: List[TrendingWhaleResponse], tier: Optional[str]
) -> List[TrendingWhaleResponse]:
    """Return the roster with ``is_locked`` and ``is_following_inactive`` set for this tier.

    ``is_locked`` — may this caller START following this whale? Rules, in order:
      • already following  → NEVER locked. A user must always be able to unfollow, and a
        locked button on a whale they already track reads as data loss.
      • Free               → locked unless it is the designated free whale.
      • Pro                → locked only once the caller is AT the limit (so the 10th
        follow is offered and the 11th is not).
      • Max                → never locked.

    ``is_following_inactive`` — is this a follow the plan doesn't surface? It MUST mirror
    `get_whale_activity_feed`'s truncation exactly, including its `> limit` boundary: that
    is the whole point of the flag. A Free account holding exactly ONE follow keeps it even
    if it isn't Bill Gates (`1 > 1` is false, so the feed doesn't truncate), and the avatar
    row has to agree or the inconsistency simply moves.

    Non-mutating for the same reason `redact_whale_profile` is: the argument is the object
    in `_whale_list_cache`, and although that cache is per-user, an in-place write would
    still pin one plan's locks onto that user's next 5 minutes of requests.
    """
    limit = whale_follow_limit(tier)
    if limit is None:
        return whales                      # Max — unlimited, nothing to lock or truncate

    is_free = normalize_tier(tier) == TIER_FREE
    followed = [w for w in whales if w.is_following]
    at_cap = len(followed) >= limit

    # The subset the activity feed will actually serve. Same shape as whale_service
    # .get_whale_activity_feed: only truncate when the count EXCEEDS the limit; Free keeps
    # the designated free whale, Pro keeps a deterministic id-sorted prefix so the feed
    # doesn't reshuffle between requests.
    if len(followed) > limit:
        if is_free:
            active_ids = {w.id for w in followed if is_free_tier_whale(w.name)}
        else:
            active_ids = set(sorted(str(w.id) for w in followed)[:limit])
    else:
        active_ids = {w.id for w in followed}

    out: List[TrendingWhaleResponse] = []
    for w in whales:
        updates = {}
        if w.is_following:
            if w.id not in active_ids:
                updates["is_following_inactive"] = True
        elif is_free:
            if not is_free_tier_whale(w.name):
                updates["is_locked"] = True
        elif at_cap:
            updates["is_locked"] = True
        out.append(w.model_copy(update=updates) if updates else w)
    return out


def redact_whale_profile(
    profile: WhaleProfileResponse, tier_required: str
) -> WhaleProfileResponse:
    """Return a NEW profile with the PAID sections withheld. Never mutates ``profile``.

    Withheld: current_holdings, recent_trade_groups, recent_trades, sentiment_summary,
    behavior_summary. Kept: header, bio, risk profile, both stat tiles, and sector_exposure
    — enough to judge the investor and see the shape of the book, so the profile previews
    the product instead of walling it.

    ⚠️ **Must not mutate.** The argument is routinely the object held in the module-level
    ``_whale_profile_cache`` — one instance shared by every caller for an hour, as
    ``_whale_profile_inflight``'s own comment states ("the shared build is
    follow-state-free; each caller overlays its own per-user follow state"). Stripping it
    in place would empty the holdings for every PAYING user until the next rebuild, long
    after the free request that caused it. `model_copy(update=...)` is what
    `_overlay_follow_state` already uses for the same reason.
    """
    return profile.model_copy(
        update={
            "current_holdings": [],
            "recent_trade_groups": [],
            "recent_trades": [],
            "sentiment_summary": "",
            "behavior_summary": _LOCKED_BEHAVIOR,
            "is_locked": True,
            "tier_required": tier_required,
        }
    )


# ── Service ──────────────────────────────────────────────────────────


class WhaleService:
    """Builds aggregated whale data from FMP 13F + Congressional sources."""

    def __init__(self) -> None:
        self.fmp: FMPClient = get_fmp_client()

    # ── Public API ───────────────────────────────────────────────────

    async def get_whale_list(
        self,
        category: Optional[str] = None,
        user_id: Optional[str] = None,
        tier: Optional[str] = None,
    ) -> List[TrendingWhaleResponse]:
        """List whales, optionally filtered by category.

        Every whale is always LISTED — the roster is the feature's own demo and stays free
        on all tiers. ``tier`` only decides which rows come back with ``is_locked``, i.e.
        whose Follow button is a paywall.
        """
        cache_key = f"whales:{category or 'all'}:{user_id or 'anon'}"
        cached = _cache_get(_whale_list_cache, cache_key, WHALE_LIST_CACHE_TTL)
        if cached is not None:
            return _apply_follow_locks(cached, tier)

        # Read BEFORE the follows: a follow confirmed while this runs drops the cache entry,
        # and storing the older answer afterwards would serve it (and iOS persist it) for 5 min.
        generation = _whale_activity_generation
        sb = get_supabase()

        # Fetch whales
        query = sb.table("whales").select("*")
        if category:
            query = query.eq("category", category)
        query = query.order("followers_count", desc=True).limit(_ROSTER_PAGE)
        result = (await sb_exec(query))
        whales = result.data or []

        # Fetch followed whale IDs for this user
        followed_ids: set = set()
        if user_id:
            follows = (
                (await sb_exec(
                    sb.table("whale_follows")
                    .select("whale_id")
                    .eq("user_id", user_id)
                ))
            )
            followed_ids = {f["whale_id"] for f in (follows.data or [])}

        # Recent trade counts. Paged: PostgREST clamps a response at 1,000 rows whatever
        # `.limit()` asks for, and a truncated aggregate under-reports with no signal.
        trade_counts: Dict[str, int] = {}
        counts_failed = False
        now = datetime.now(timezone.utc)
        try:
            floor = (now - timedelta(days=_13F_COUNT_DAYS)).strftime("%Y-%m-%d")
            group_rows = await asyncio.to_thread(
                lambda: fetch_all_rows(
                    lambda: sb.table("whale_trade_groups")
                    .select("id, whale_id, date, trade_count")
                    .gte("date", floor),
                    order_by="id",
                    what="whale roster: recent trade groups",
                )
            )
            trade_counts = _recent_trade_counts(whales, group_rows, now=now)
        except Exception as e:
            counts_failed = True
            logger.warning(
                "[whale_list] Recent trade counts failed (%s: %s) — serving 0 for every "
                "investor and NOT caching the roster", type(e).__name__, e,
            )

        # `x or ""` (NOT .get(k, "")) throughout: a NULL column arrives as an
        # EXISTING key with value None, so .get's default never applies and an
        # explicit None fails pydantic's `str` fields with a 500 (this exact
        # trap broke /whales/activity for NULL avatar_url rows).
        response = [
            TrendingWhaleResponse(
                id=str(w["id"]),
                name=w["name"],
                category=w.get("category") or "investors",
                avatar_url=w.get("avatar_url"),
                followers_count=w.get("followers_count") or 0,
                is_following=str(w["id"]) in followed_ids,
                title=w.get("title") or "",
                description=w.get("description") or "",
                recent_trade_count=trade_counts.get(str(w["id"]), 0),
                **_activity_fields(w),
                # Blank/whitespace firm (bad row edit) → None so iOS
                # `!firm.isEmpty` guards keep the firm line hidden, not blank.
                firm_name=(w.get("firm_name") or "").strip() or None,
            )
            for w in whales
        ]

        # Cached WITHOUT locks, then locked per request on the way out — so a user who
        # upgrades sees every Follow button unlock immediately instead of waiting out the
        # 5-minute TTL on a list that was cached under their old plan.
        if not counts_failed and _whale_activity_generation == generation:
            _cache_set(_whale_list_cache, cache_key, response)
        return _apply_follow_locks(response, tier)

    # ── Cache-Aside Constants ───────────────────────────────────────
    PROFILE_CACHE_TTL_HOURS = 24

    async def get_whale_profile(
        self,
        whale_id: str,
        user_id: Optional[str] = None,
        force_refresh: bool = False,
        tier: Optional[str] = None,
        is_guest: bool = True,
        is_operator: bool = False,
    ) -> Optional[WhaleProfileResponse]:
        """Get a whale profile, gated for this caller's plan.

        ``is_guest`` DEFAULTS TO TRUE and ``is_operator`` TO FALSE on purpose: either one
        disarms the destructive ``force_refresh`` lever below, so a call site that forgets
        to pass them fails closed rather than handing a caller a delete. Only an operator
        (decided by the route: ``users.is_admin`` or the ``X-Admin-Token`` header) may
        force a rebuild; anyone else's flag is ignored.

        A THIN wrapper over `_get_whale_profile_ungated`, and the split is deliberate: the
        builder underneath has FOUR separate success returns (Tier-1 hit, Tier-2 hit,
        in-flight join, fresh build), and gating them individually meant three of them
        silently served the paid sections. The Tier-1 hit is the common path, so that miss
        would have made the gate a no-op within an hour of any profile being opened once.
        One exit point makes a missed branch impossible rather than merely unlikely.
        """
        profile = await self._get_whale_profile_ungated(
            whale_id=whale_id, user_id=user_id,
            force_refresh=force_refresh, is_guest=is_guest, is_operator=is_operator,
        )
        if profile is None:
            return None
        # The designated free whale is exempt: Free gets ONE investor in full, which is the
        # entire point of designating one. Without this, a Free user could follow Gates and
        # see his trades in the Recent Trades feed but hit a paywall on every tap into them
        # — a feed that leads nowhere, and a worked example that never works.
        if whale_detail_unlocked(tier) or is_free_tier_whale(profile.name):
            return profile
        # Copy-on-read, AFTER every cache layer: both tiers store the unredacted build,
        # which is shared by every caller regardless of plan. See redact_whale_profile.
        return redact_whale_profile(profile, required_tier_for_whales(tier) or TIER_PRO)

    async def _get_whale_profile_ungated(
        self,
        whale_id: str,
        user_id: Optional[str] = None,
        force_refresh: bool = False,
        is_guest: bool = True,
        is_operator: bool = False,
    ) -> Optional[WhaleProfileResponse]:
        """Build/fetch the FULL profile — no tier gate. Callers must go through
        `get_whale_profile`; this is the cache machinery only.

        3-tier cache-aside pattern.

        Tier 1: In-memory dict (1 hr TTL, lost on restart)
        Tier 2: Supabase whale_profile_cache (24 hr TTL, survives restart)
        Tier 3: Live FMP processing → cache result in both tiers

        Follow state is ALWAYS read fresh (not cached) since it's per-user.
        force_refresh=True bypasses all caches and rebuilds from FMP, but only with
        is_operator=True and is_guest=False; otherwise it is ignored.
        """
        sb = get_supabase()
        mem_key = f"profile:{whale_id}"
        # Read BEFORE any stored row: see `invalidate_whale_profile`.
        generation = _profile_generation(whale_id)

        # force_refresh DESTRUCTIVELY deletes the durable Tier-2 snapshot store
        # (whale_filing_snapshots) and triggers an unbounded FMP rebuild. It is
        # an OPERATOR/debug lever — iOS never sends it.
        #
        # ⚠️ OPERATOR ONLY. "Not a guest" stopped meaning anything at the account wall:
        # every identity wrapper now stamps `is_guest: False` on EVERY signed-in account,
        # Free included, so the old `force_refresh and is_guest` guard let any account
        # loop `?force_refresh=true` over every whale id, deleting each whale's stored
        # snapshots and driving an un-deduped FMP rebuild each time (force_refresh is
        # excluded from the `_whale_profile_inflight` coalescing on purpose; a politician
        # rebuild is ~30 FMP page calls). That drained the shared FMP quota, and with the
        # stored rows gone the fallback had nothing to serve, so every user, paying ones
        # included, got empty profiles. `is_operator` is decided by the route
        # (`users.is_admin is True`, or the X-Admin-Token header) and defaults to False.
        #
        # A non-operator's flag is IGNORED, not refused: it falls through to the normal
        # Tier-1 / Tier-2 / in-flight path below. `is_guest` is still checked, and still
        # keyed on `is_guest`, NOT `user_id is None` (a dead predicate: this route never
        # yields a None id) and NOT `user_id == GUEST_USER_ID` (a per-install uuid5 never
        # equals the sentinel; the documented trap in .claude/rules/auth.md §1a).
        if force_refresh and (is_guest or not is_operator):
            logger.warning(
                "Ignoring force_refresh for whale %s from user=%s (is_guest=%s, "
                "is_operator=%s) — operators only; serving the cached path",
                whale_id, user_id, is_guest, is_operator,
            )
            force_refresh = False

        if force_refresh:
            logger.info(
                "Force refresh requested for whale %s by operator user=%s — busting all caches",
                whale_id, user_id,
            )
            _whale_profile_cache.pop(mem_key, None)
            try:
                (await sb_exec(sb.table("whale_profile_cache").delete().eq("whale_id", whale_id)))
                (await sb_exec(sb.table("whale_filing_snapshots").delete().eq("whale_id", whale_id)))
            except Exception as e:
                logger.warning("Cache bust failed for %s: %s", whale_id, e)
        else:
            # ── Tier 1: In-memory cache (fast, per-process) ────────────
            cached = _cache_get(_whale_profile_cache, mem_key, WHALE_PROFILE_CACHE_TTL)
            if cached is not None:
                # Overlay fresh follow state
                return (await asyncio.to_thread(self._overlay_follow_state, cached, user_id, sb))

            # ── Tier 2: Supabase profile cache (24h TTL) ───────────────
            try:
                cache_row = (
                    (await sb_exec(
                        sb.table("whale_profile_cache")
                        .select("profile_json, cached_at")
                        .eq("whale_id", whale_id)
                    ))
                )
                if cache_row.data:
                    row = cache_row.data[0]
                    cached_at = _as_aware(row.get("cached_at"))
                    if cached_at is None:
                        raise ValueError(
                            f"unparseable cached_at {row.get('cached_at')!r}"
                        )
                    stored = row["profile_json"]
                    if stored.get(_PROFILE_SHAPE_KEY) != WHALE_PROFILE_SHAPE:
                        # Written by an older profile shape — treat as a miss and rebuild
                        # rather than replaying JSON the current model may not accept.
                        logger.info(
                            "Whale profile %s has shape %r, not %d — rebuilding",
                            whale_id, stored.get(_PROFILE_SHAPE_KEY), WHALE_PROFILE_SHAPE,
                        )
                        raise _ProfileShapeMiss
                    age_hours = (
                        datetime.now(timezone.utc) - cached_at
                    ).total_seconds() / 3600
                    if age_hours < self.PROFILE_CACHE_TTL_HOURS:
                        profile = WhaleProfileResponse(
                            **{k: v for k, v in stored.items() if k != _PROFILE_SHAPE_KEY}
                        )
                        if _profile_generation(whale_id) == generation:
                            _cache_set(_whale_profile_cache, mem_key, profile)
                        logger.info(
                            "Whale profile %s served from Supabase cache (%.1fh old)",
                            whale_id, age_hours,
                        )
                        return (await asyncio.to_thread(self._overlay_follow_state, profile, user_id, sb))
                    else:
                        logger.info(
                            "Whale profile cache expired for %s (%.1fh old)",
                            whale_id, age_hours,
                        )
            except _ProfileShapeMiss:
                # A normal, expected miss — not a read failure. Caught before the
                # handler below so it does not log as one.
                pass
            except Exception as e:
                logger.warning(
                    "whale_profile_cache read failed for %s: %s", whale_id, e
                )

        # ── Tier 3: Build from FMP + DB (slow, authoritative) ──────
        # Dedup concurrent same-whale misses (invariant #4): the first caller
        # builds; others await its follow-state-free result and overlay their
        # own follow state. force_refresh always rebuilds (it owns the
        # destructive delete above), so it is excluded from the dedup.
        if not force_refresh:
            inflight = _whale_profile_inflight.get(whale_id)
            if inflight is not None:
                shared = await asyncio.shield(inflight)
                if shared is None:
                    return None
                return (await asyncio.to_thread(self._overlay_follow_state, shared, user_id, sb))

        fut: "asyncio.Future" = asyncio.get_running_loop().create_future()
        if not force_refresh:
            _whale_profile_inflight[whale_id] = fut
        # Consume the future's exception so a SOLO build failure (no concurrent
        # awaiter) doesn't emit a spurious "Future exception was never retrieved"
        # asyncio traceback. Real awaiters still get it via `await inflight`.
        fut.add_done_callback(lambda f: f.cancelled() or f.exception())
        try:
            # Build follow-state-free (user_id=None); each caller overlays its
            # own follow state below, so the shared result is user-agnostic.
            profile_no_follow = await self._build_whale_profile(whale_id, None)
            # Never cache a DEGRADED build. `_build_whale_profile` returns a valid,
            # fully-shaped object even when the snapshot read failed — the sections are
            # simply empty — so "not None" is not evidence that it has data. Caching one
            # pins an empty book for 24 hours; measured, it survives a restart and is
            # served verbatim with no rebuild attempted. Serve it to THIS caller (better
            # than an error), but let the next request try again.
            _degraded = getattr(self, "_last_build_degraded", False)
            # Nor one whose rows were rewritten while it was being built.
            _superseded = _profile_generation(whale_id) != generation
            if _superseded:
                logger.info(
                    "[whale_profile] %s was rewritten during its build — serving this copy, "
                    "caching nothing", whale_id,
                )
            if profile_no_follow is not None and not _degraded and not _superseded:
                _cache_set(_whale_profile_cache, mem_key, profile_no_follow)
                try:
                    (await sb_exec(
                        sb.table("whale_profile_cache").upsert(
                        {
                        "whale_id": whale_id,
                        "profile_json": {
                            **profile_no_follow.model_dump(),
                            _PROFILE_SHAPE_KEY: WHALE_PROFILE_SHAPE,
                        },
                        # UTC-AWARE. A naive local stamp written into a `timestamptz`
                        # is interpreted as UTC by Postgres, so on any non-UTC host
                        # the row reads back in the future, `age_hours` goes negative
                        # and the 24h TTL never expires.
                        "cached_at": datetime.now(timezone.utc).isoformat(),
                        },
                        on_conflict="whale_id",
                        )
                    ))
                    if _profile_generation(whale_id) != generation:
                        # Rewritten while this upsert was in flight, so it may have landed
                        # AFTER the writer's delete: take the old profile back out.
                        (await sb_exec(
                            sb.table("whale_profile_cache").delete().eq("whale_id", whale_id)
                        ))
                except Exception as e:
                    logger.warning(
                        "whale_profile_cache write failed for %s: %s", whale_id, e
                    )
            if not fut.done():
                fut.set_result(profile_no_follow)
        except Exception as e:
            fail_shared_future(fut, e)
            raise
        finally:
            # SETTLE ON CANCELLATION. CancelledError is a BaseException and skips the
            # `except Exception` above, so a cancelled build left this future PENDING forever
            # while the pop below stopped only new joiners. Every caller already parked on
            # `shared = await inflight` (line ~478) hung for the process lifetime — and that
            # joiner has no try/except at all, so it cannot even fail out.
            #
            # A normal exception rather than `fut.cancel()`, so the joiner fails through the
            # endpoint's own error path instead of having its task cancelled.
            if not fut.done():
                fut.set_exception(
                    RuntimeError(f"whale profile build for {whale_id} was cancelled")
                )
                fut.exception()   # mark retrieved; silences the GC warning when unjoined
            if not force_refresh:
                _whale_profile_inflight.pop(whale_id, None)

        if profile_no_follow is None:
            return None
        return (await asyncio.to_thread(self._overlay_follow_state, profile_no_follow, user_id, sb))

    def _overlay_follow_state(
        self,
        profile: WhaleProfileResponse,
        user_id: Optional[str],
        sb,
    ) -> WhaleProfileResponse:
        """Merge fresh follow state onto a cached profile."""
        if not user_id:
            return profile
        try:
            follow_result = (
                sb.table("whale_follows")
                .select("id")
                .eq("user_id", user_id)
                .eq("whale_id", profile.id)
                .execute()
            )
            is_following = bool(follow_result.data)
            if is_following != profile.is_following:
                return profile.model_copy(update={"is_following": is_following})
        except Exception as e:
            logger.warning("Follow state check failed: %s", e)
        return profile

    async def _build_whale_profile(
        self,
        whale_id: str,
        user_id: Optional[str] = None,
    ) -> Optional[WhaleProfileResponse]:
        """Build a complete WhaleProfileResponse from FMP + DB data.

        This is the expensive path — called only on cache miss.
        """
        sb = get_supabase()

        # Step 1: Fetch whale record
        try:
            result = await retry_idempotent_async(
                lambda: sb.table("whales").select("*").eq("id", whale_id).execute(),
                what=f"whale row {whale_id}",
                logger=logger,
            )
        except Exception as e:
            if not looks_like_uuid(whale_id):
                logger.info("[whale_profile] Malformed whale_id=%r", whale_id)
                return None
            # RAISE. "The read failed" was returned as None, which the endpoint answers as
            # 404 "this investor may no longer be tracked" — terminal in the app.
            logger.error(
                "[whale_profile] DB read failed for whale_id=%s: %s: %s",
                whale_id, type(e).__name__, e,
            )
            raise
        if not result.data:
            logger.warning("[whale_profile] Whale not found: %s", whale_id)
            return None
        whale = result.data[0]

        # Step 2: Route to data source → get snapshot
        snapshot: Optional[Dict[str, Any]] = None
        # Did the routing actually run a sync that could have rewritten the `whales` row?
        # Serving a stored snapshot does not, and that is the COMMON path (55 of 56).
        # Used ONLY for the degraded-build test below: a whale the nightly job has
        # hydrated is KNOWN to have a snapshot, so failing to read one means we lost it,
        # not that the filer has no data. It is deliberately NOT used to decide whether
        # to re-read the whales row — see `served_from_storage` for that.
        _hydrated_before = whale.get("last_hydrated_at")
        # Tracks whether this build was backed by real data. A whale that HAS been
        # hydrated but whose snapshot could not be read is DEGRADED — see the guard on
        # the cache write in `_get_whale_profile_ungated`.
        self._last_build_degraded = False
        served_from_storage = False
        try:
            snapshot, served_from_storage = await self._get_or_process_latest(
                whale_id, whale
            )
        except Exception as e:
            # Also for a whale never hydrated (the guard below covers only the others): an
            # empty profile caused by an outage is not "this investor has no data".
            self._last_build_degraded = True
            logger.error(
                "[whale_profile] All data sources failed for %s (%s): %s: %s",
                whale["name"], whale.get("data_source"), type(e).__name__, e,
            )

        # Re-read the whale record ONLY when a BUILD ran, because only a build calls
        # `_sync_to_whale_tables` (which rewrites portfolio_value, the return columns and
        # the activity signals).
        #
        # ⚠️ Keyed on `served_from_storage`, NOT on `last_hydrated_at`. That column is
        # written only by the nightly job, so it answers "has hydration ever run", not
        # "did a sync just run" — and it was wrong for exactly the case this guard exists
        # for: a hydrated whale whose snapshot read fails, rebuilds, syncs, and then had
        # its fresh values discarded. Reachable today via `?force_refresh=true`, which
        # deletes the snapshot rows first.
        if not served_from_storage:
            try:
                refreshed = (await sb_exec(sb.table("whales").select("*").eq("id", whale_id)))
                if refreshed.data:
                    whale = refreshed.data[0]
            except Exception as e:
                logger.warning(
                    "[whale_profile] Whale re-read failed for %s (%s: %s) — using the "
                    "pre-sync row",
                    whale_id, type(e).__name__, e,
                )

        # Step 3: Fetch follow state
        is_following = False
        if user_id:
            try:
                follow_result = (
                    (await sb_exec(
                        sb.table("whale_follows")
                        .select("id")
                        .eq("user_id", user_id)
                        .eq("whale_id", whale_id)
                    ))
                )
                is_following = bool(follow_result.data)
            except Exception as e:
                logger.warning("[whale_profile] Follow state failed: %s", e)

        # Step 4: Build response from snapshot + whale record
        risk_label = RISK_PROFILE_LABELS.get(
            whale.get("risk_profile") or "", whale.get("risk_profile") or ""
        )

        # Sectors — filter out 0% and roll them into "Other"
        sectors: List[WhaleSectorAllocationResponse] = []
        other_pct = 0.0
        if snapshot and snapshot.get("sector_data"):
            for s in snapshot["sector_data"]:
                # `or`-form + `_finite_float`, never `.get(k, default)`: this is
                # untyped JSONB, so a key present with a JSON `null` returns None and
                # the default never applies — `float(None)` is a TypeError that the
                # endpoint turns into a 503 for the whole profile.
                pct = _finite_float(s.get("allocation"))
                name = s.get("name") or "Other"
                if pct < 0.5 or name == "Other":
                    other_pct += pct
                else:
                    sectors.append(
                        WhaleSectorAllocationResponse(
                            id=str(uuid.uuid4()),
                            name=name,
                            percentage=round(pct, 1),
                            color_hex=s.get("color_hex")
                            or SECTOR_COLORS.get(name, DEFAULT_SECTOR_COLOR),
                        )
                    )
            sectors = _normalize_sector_exposure(sectors, other_pct)

        # Holdings
        holdings: List[WhaleHoldingResponse] = []
        if snapshot and snapshot.get("holdings_data"):
            for h in snapshot["holdings_data"][:30]:
                holdings.append(
                    WhaleHoldingResponse(
                        id=str(uuid.uuid4()),
                        ticker=h.get("ticker") or "",
                        company_name=h.get("company_name") or "",
                        logo_url=h.get("logo_url"),
                        allocation=_finite_float(h.get("allocation")),
                        change_percent=_finite_float(h.get("change_percent")),
                    )
                )

        # Trade groups — snapshot (per-filing list) + historical DB rows.
        trade_groups: List[WhaleTradeGroupResponse] = []
        all_trades: List[WhaleTradeResponse] = []

        snap_groups = (snapshot or {}).get("trade_groups")
        if not snap_groups:
            # Backward-compat: older snapshots stored a single group.
            single = (snapshot or {}).get("trade_group")
            snap_groups = [single] if single else []

        for tg in snap_groups:
            if not tg:
                continue
            # A STABLE id, not `uuid.uuid4()`. These groups come from the snapshot
            # rather than from `whale_trade_groups` — and a fresh random id every request
            # re-keyed SwiftUI's `Identifiable` list on every refresh, tearing down and
            # rebuilding every card. Derived from (whale, filing date) so it is
            # reproducible across requests and processes; replaced below by the stored
            # group's own id when there is one, so the card can open the full filing.
            trade_groups.append(
                self._assemble_group_response(
                    _snapshot_group_id(whale_id, tg.get("date")), tg,
                    self._build_trade_responses(tg.get("trades") or []),
                    card=True,
                )
            )

        # Historical trade groups from DB (dedup by date)
        try:
            db_groups = await retry_idempotent_async(
                lambda: sb.table("whale_trade_groups")
                .select("*")
                .eq("whale_id", whale_id)
                .order("date", desc=True)
                .limit(_PROFILE_GROUP_CANDIDATES)
                .execute(),
                what=f"trade groups of whale {whale_id}",
                logger=logger,
            )
            stored_by_date = {
                str(tg.get("date") or ""): tg for tg in (db_groups.data or []) if tg.get("id")
            }
            for group in trade_groups:
                stored = stored_by_date.pop(group.date, None)
                if stored is not None:
                    group.id = str(stored["id"])
            # Trades are read only for the groups the profile SHOWS. A busy politician's
            # twelve newest filings hold 1,500 rows; the five shown are picked first.
            shown = sorted(
                [g.date for g in trade_groups] + list(stored_by_date), reverse=True
            )[:_PROFILE_TRADE_GROUPS]
            fresh_rows = [tg for day, tg in stored_by_date.items() if day in shown]
            if fresh_rows:
                trade_groups.extend(await asyncio.to_thread(
                    self._assemble_groups_with_trades, sb, fresh_rows
                ))
        except Exception as e:
            # The snapshot's own group still renders, but history is missing and nothing on
            # the screen says so: served to THIS caller, never cached.
            self._last_build_degraded = True
            logger.warning(
                "[whale_profile] DEGRADED build for %s: stored trade groups unreadable "
                "(%s: %s) — NOT caching", whale_id, type(e).__name__, e,
            )

        # ⚠️ A whale with `last_hydrated_at` set is KNOWN to have a snapshot. Reaching
        # here with `snapshot is None` therefore means we failed to read it — an FMP 429,
        # a Supabase blip — not that the filer has no data. The profile below is still
        # assembled and still VALID (empty holdings/sectors/trades), which is exactly why
        # it must never be cached: it would pin an empty book for 24h and, as measured,
        # does not self-heal across a restart.
        #
        # A whale that was never hydrated (Mark Kelly) is NOT degraded — an empty profile
        # is the truth for him, and caching it is correct.
        if snapshot is None and _hydrated_before:
            self._last_build_degraded = True
            logger.warning(
                "[whale_profile] DEGRADED build for %s (%s): hydrated at %s but no "
                "snapshot could be read — serving empty sections and NOT caching",
                whale.get("name"), whale_id, _hydrated_before,
            )

        # Combined timeline, most-recent filing first.
        trade_groups.sort(key=lambda g: g.date or "", reverse=True)
        trade_groups = trade_groups[:_PROFILE_TRADE_GROUPS]
        for group in trade_groups:
            all_trades.extend(group.trades)
        if not await asyncio.to_thread(
            self._stamp_asset_types, sb, [*holdings, *all_trades]
        ):
            self._last_build_degraded = True
        # `all_trades` accumulated in BUILD order (snapshot groups, then DB groups), so
        # `all_trades[:20]` below was "the trades of whichever groups happened to be
        # built first" — not the twenty most recent. When the snapshot group was older
        # than the newest DB group, the profile's Recent Trades listed the wrong twenty.
        # Sorted by trade date desc, then by size, so the tie-break is stable.
        all_trades.sort(key=lambda t: ((t.date or ""), t.amount), reverse=True)

        # Behavior summary
        behavior_raw = (
            (snapshot or {}).get("behavior_summary")
            or whale.get("behavior_summary")
            or {}
        )
        behavior = WhaleBehaviorSummaryResponse(
            action=behavior_raw.get("action", "Holding"),
            primary_focus=behavior_raw.get("primaryFocus", "existing positions"),
            secondary_action=behavior_raw.get("secondaryAction", "Maintaining"),
            secondary_focus=behavior_raw.get(
                "secondaryFocus", "portfolio allocation"
            ),
        )

        sentiment = (
            (snapshot or {}).get("sentiment_text")
            or whale.get("sentiment_summary")
            or ""
        )

        # Classified from PERSISTED columns only — never from a live FMP probe, whose
        # empty result is indistinguishable from a 429 or a plan downgrade.
        activity = _activity_for(whale)

        disclosure = self._stat_disclosure(whale, snapshot)
        portfolio_value = disclosure["portfolio_value"]
        ytd_return = disclosure["ytd_return"]

        # `x or ""` not .get(k, ""): NULL columns arrive as existing keys with
        # None — .get defaults never apply, and None fails the str fields.
        profile = WhaleProfileResponse(
            id=str(whale["id"]),
            name=whale["name"],
            title=whale.get("title") or "",
            description=whale.get("description") or "",
            firm_name=(whale.get("firm_name") or "").strip() or None,
            avatar_url=whale.get("avatar_url"),
            risk_profile=risk_label,
            portfolio_value=portfolio_value,
            ytd_return=ytd_return,
            sector_exposure=sectors,
            current_holdings=holdings,
            recent_trade_groups=trade_groups,
            recent_trades=all_trades[:20],
            behavior_summary=behavior,
            sentiment_summary=sentiment,
            is_following=is_following,
            data_source=whale.get("data_source") or "",
            return_source=whale.get("return_source") or "",
            return_label=disclosure["return_label"],
            return_status=disclosure["return_status"],
            return_window_years=disclosure["return_window_years"],
            portfolio_status=disclosure["portfolio_status"],
            portfolio_as_of=disclosure["portfolio_as_of"],
            filing_date=disclosure["filing_date"],
            activity_status=activity.status if activity.needs_disclosure else ACTIVITY_UNKNOWN,
            activity_label=activity.label if activity.needs_disclosure else "",
            last_activity_date=whale.get("last_activity_date") or None,
            lifecycle_note=(whale.get("lifecycle_note") or "").strip() or None,
        )

        return profile

    async def get_whale_activity_feed(
        self, user_id: str, tier: Optional[str] = None
    ) -> List[WhaleTradeGroupActivityResponse]:
        """Get recent trade activity from user's followed whales.

        ``tier`` decides how many of those follows are honoured. Omitting it defaults to
        Free, so a call site that forgets it withholds rather than over-serves.
        """
        # Tier is part of the key: the same user's feed differs by plan, and a shared entry
        # would serve one plan's feed to the other for up to 10 minutes across an upgrade.
        cache_key = f"activity:{user_id}:{normalize_tier(tier)}"
        cached = _cache_get(
            _whale_activity_cache, cache_key, WHALE_ACTIVITY_CACHE_TTL
        )
        if cached is not None:
            return cached

        sb = get_supabase()

        try:
            return await self._build_activity_feed(sb, cache_key, user_id, tier)
        except Exception as e:
            # This method had NO error boundary at all, so a transient Supabase 520
            # (a documented failure mode here) surfaced as an unhandled 500 on the
            # Whales tab. Re-raised deliberately — the tab must not silently render an
            # empty feed, which reads as "none of the investors you follow have traded".
            logger.error(
                "[whale_activity] Feed build failed for user=%s tier=%s: %s: %s",
                user_id, normalize_tier(tier), type(e).__name__, e, exc_info=True,
            )
            raise

    async def _build_activity_feed(
        self, sb, cache_key: str, user_id: str, tier: Optional[str]
    ) -> List[WhaleTradeGroupActivityResponse]:
        """The uncached body of `get_whale_activity_feed`. See its docstring."""
        generation = _whale_activity_generation

        # Get followed whale IDs
        follows = (
            (await sb_exec(
                sb.table("whale_follows")
                .select("whale_id")
                .eq("user_id", user_id)
                .limit(_ROSTER_PAGE)
            ))
        )
        whale_ids = [f["whale_id"] for f in (follows.data or [])]

        # Free is one whale, wherever the count is shown — not just on the Follow button.
        # TRUNCATE, never destroy: rows the plan doesn't cover (from before this gate, or
        # after a downgrade) stay in `whale_follows` and come straight back on upgrade.
        # Same rule Updates applies to watchlist tickers.
        limit = whale_follow_limit(tier)
        if limit is not None and len(whale_ids) > limit:
            free_id = (await asyncio.to_thread(free_tier_whale_id, sb))
            if normalize_tier(tier) == TIER_FREE:
                whale_ids = [w for w in whale_ids if str(w) == str(free_id)]
            else:
                # Pro over its cap (a downgrade from Max): keep a DETERMINISTIC subset so
                # the feed doesn't reshuffle between requests.
                whale_ids = sorted(str(w) for w in whale_ids)[:limit]

        if not whale_ids:
            # Cached like any other answer. Without this a user who follows nobody
            # re-queried `whale_follows` on EVERY request — the cheapest possible
            # response was the only uncached one.
            if _whale_activity_generation == generation:
                _cache_set(_whale_activity_cache, cache_key, [])
            return []

        # Trade groups of the followed whales: a WIDE read, newest stored `date` first
        # (`id` breaks ties, so the cut is the same on every request). Never `created_at`,
        # which a re-hydration reshuffles. The rows served are picked below, by the day each
        # filing became public: 20 rows by `date` alone let a few busy politicians push every
        # fund's newest quarter off the feed.
        trade_groups = (
            (await sb_exec(
                sb.table("whale_trade_groups")
                .select("*")
                .in_("whale_id", [str(w) for w in whale_ids])
                .order("date", desc=True)
                .order("id", desc=True)
                .limit(_ACTIVITY_FEED_WINDOW)
            ))
        )

        # Fetch whale names
        whales = (
            (await sb_exec(
                sb.table("whales")
                .select("id, name, avatar_url, category, firm_name, data_source")
                .in_("id", [str(w) for w in whale_ids])
                .limit(_ROSTER_PAGE)
            ))
        )
        whale_map = {
            str(w["id"]): w for w in (whales.data or [])
        }

        today = _now_iso()[:10]

        def _newest_public_first(tg: Dict[str, Any]) -> Tuple[str, bool, str, str, str]:
            wid = str(tg.get("whale_id") or "")
            is_13f = _is_13f_source(whale_map.get(wid, {}).get("data_source"))
            # The middle keys keep one quarter's 13F rows in one run: iOS starts a new date
            # section whenever the date changes from one row to the next.
            return (
                _public_date(tg.get("date"), is_13f=is_13f, today=today),
                is_13f, str(tg.get("date") or ""), wid, str(tg.get("id") or ""),
            )

        shown = sorted(
            trade_groups.data or [], key=_newest_public_first, reverse=True
        )[:_ACTIVITY_FEED_PAGE]

        response = []
        for tg in shown:
            whale = whale_map.get(str(tg["whale_id"]), {})
            action = tg.get("net_action") or "BOUGHT"
            if whale.get("category") == "politicians":
                # Never the bucket midpoint: the disclosed range, or nothing.
                # "$0" (a range was disclosed, and buys and sells cancel out) is what iOS reads
                # as BALANCED; "" is an amount nobody disclosed.
                amount = congress_range_from_insights(tg.get("insights"), action) or ""
                if amount and abs(_finite_float(tg.get("net_amount"))) < 0.01:
                    amount = "$0"
            else:
                amount = _format_amount(_finite_float(tg.get("net_amount")), action)
            response.append(
                WhaleTradeGroupActivityResponse(
                    id=str(tg["id"]),
                    whale_id=str(tg["whale_id"]),
                    # `or`-form, NOT .get defaults: avatar_url is NULL for most
                    # whales (sync/hydration never write it) — the key EXISTS
                    # with None, .get's "" default is dead code, and None fails
                    # the `str` field → one followed avatar-less whale 500'd
                    # the ENTIRE activity feed.
                    entity_name=whale.get("name") or "Unknown",
                    entity_avatar_name=whale.get("avatar_url") or "",
                    entity_firm_name=(whale.get("firm_name") or "").strip() or None,
                    category=whale.get("category"),
                    # `or`-form for these three too. They are NOT NULL today, but the
                    # comment above exists because exactly this shape 500'd the feed
                    # once already; leaving three `.get(k, default)` calls beside it is
                    # leaving the trap armed.
                    action=action,
                    trade_count=tg.get("trade_count") or 0,
                    total_amount=amount,
                    summary=tg.get("summary"),
                    date=tg.get("date") or "",
                )
            )

        # Not when a filing was rewritten or a follow changed while this was being built.
        if _whale_activity_generation == generation:
            _cache_set(_whale_activity_cache, cache_key, response)
        return response

    async def get_trade_groups(
        self, whale_id: str
    ) -> List[WhaleTradeGroupResponse]:
        """Get all trade groups for a whale, newest FILING first.

        Ordered by ``date``, matching `_build_whale_profile` and
        `get_whale_activity_feed`. It used to order by ``created_at`` — the row's
        INGESTION time — so a backfill or a re-hydration reshuffled this list relative
        to the very same groups on the profile screen: the same whale, two orders.

        The trades are fetched in ONE query for all groups rather than one per group.
        The old shape issued up to 21 SEQUENTIAL calls through the SYNCHRONOUS Supabase
        client from inside an ``async def``, blocking the event loop for every one of
        them (CLAUDE.md: never block the loop with sync I/O).
        """
        sb = get_supabase()
        try:
            result = (
                (await sb_exec(
                    sb.table("whale_trade_groups")
                    .select("*")
                    .eq("whale_id", whale_id)
                    .order("date", desc=True)
                    .limit(_TRADE_GROUPS_PAGE)
                ))
            )
            rows = result.data or []
            if not rows:
                return []
            groups = await asyncio.to_thread(self._assemble_groups_with_trades, sb, rows)
            await asyncio.to_thread(
                self._stamp_asset_types, sb, [t for g in groups for t in g.trades]
            )
            return groups
        except Exception as e:
            logger.error(
                "[whale_trade_groups] Failed for whale_id=%s: %s: %s",
                whale_id, type(e).__name__, e, exc_info=True,
            )
            raise

    @staticmethod
    def _read_group_trades(sb, group_ids: List[str]) -> Dict[str, List[Dict[str, Any]]]:
        """Every stored trade of ``group_ids``, per group, largest first. SYNC; raises.

        PAGED to completion. This was one unordered query with ``LIMIT 50 × groups``: a busy
        politician's groups hold more rows than that (and more than PostgREST's 1,000-row
        clamp), so whole groups came back empty and their cards read "Top 0 of 271 trades".
        A failure raises: an empty list is indistinguishable from a filing with no trades.

        Rows FMP re-dated by a day and stored twice are collapsed, but only in a group that
        holds more rows than the filing had trades (``trade_count``, checked by the caller
        through :meth:`_group_rows`)."""
        by_group: Dict[str, List[Dict[str, Any]]] = {gid: [] for gid in group_ids}
        if not group_ids:
            return by_group
        rows = retry_idempotent_sync(
            lambda: fetch_all_rows(
                lambda: sb.table("whale_trades")
                .select("*")
                .in_("trade_group_id", group_ids),
                order_by="trade_group_id",
                then_by="id",
                what=f"trades of {len(group_ids)} whale trade group(s)",
            ),
            what=f"trades of {len(group_ids)} whale trade group(s)",
            logger=logger,
        )
        for t in rows:
            bucket = by_group.get(str(t.get("trade_group_id")))
            if bucket is not None:
                bucket.append(t)
        for bucket in by_group.values():
            bucket.sort(key=lambda t: _finite_float(t.get("amount")), reverse=True)
        return by_group

    @staticmethod
    def _group_rows(
        group: Dict[str, Any], rows: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """``rows`` without re-dated twins, when there are more rows than trades filed."""
        surplus = len(rows) - int(_finite_float(group.get("trade_count")))
        if surplus <= 0:
            return rows
        return list(collapse_redated_twins(rows, at_most=surplus))

    def _assemble_groups_with_trades(
        self, sb, group_rows: List[Dict[str, Any]]
    ) -> List[WhaleTradeGroupResponse]:
        """The CARDS for ``group_rows``, in order: each with its largest ``_TRADES_PER_PAGE``
        trades, and a range and dates taken from all of them. SYNC (call it off the loop).

        Shared by `get_trade_groups` and `_build_whale_profile`, with one paged read for all
        the groups, so the N+1 cannot creep back into one of them."""
        by_group = self._read_group_trades(sb, [str(g["id"]) for g in group_rows])
        return [
            self._assemble_group_response(
                str(g["id"]), g,
                self._build_trade_responses_from_db(
                    self._group_rows(g, by_group.get(str(g["id"]), []))
                ),
                card=True,
            )
            for g in group_rows
        ]

    @staticmethod
    def _stamp_asset_types(sb, items: List[Any]) -> bool:
        """Set ``asset_type`` on holdings / trades in place, so a tap opens the right screen.

        ``crypto`` for a disclosed cryptocurrency (its stored name says so), ``etf`` when
        the symbol's cached company profile says it is a fund, else ``stock``. A row cached
        before the fund flags were stored (SPY) or never cached is judged by the word "ETF"
        in its name. One chunked read, no FMP call. SYNC. Returns False when the read
        failed: everything stays ``stock`` and the caller must not cache that."""
        names: Dict[str, str] = {}
        for item in items:
            if is_crypto_trade_name(item.company_name):
                item.asset_type = "crypto"
            elif item.ticker:
                names.setdefault(item.ticker, item.company_name or "")
        if not names:
            return True

        funds: Set[str] = {t for t, n in names.items() if _ETF_WORD_RE.search(n)}
        tickers = sorted(names)
        try:
            for i in range(0, len(tickers), _ASSET_TYPE_CHUNK):
                chunk = tickers[i:i + _ASSET_TYPE_CHUNK]
                rows = retry_idempotent_sync(
                    sb.table("company_profile_cache")
                    .select(
                        "ticker, is_etf:profile_json->isEtf, is_fund:profile_json->isFund, "
                        "profile_name:profile_json->>companyName"
                    )
                    .in_("ticker", chunk)
                    .execute,
                    what="company_profile_cache fund flags",
                    logger=logger,
                ).data or []
                for row in rows:
                    ticker = row.get("ticker")
                    if ticker not in names:
                        continue
                    is_etf, is_fund = row.get("is_etf"), row.get("is_fund")
                    if profile_is_fund({"isEtf": is_etf, "isFund": is_fund}):
                        funds.add(ticker)
                    elif is_etf is False or is_fund is False:
                        funds.discard(ticker)        # the profile says: a company
                    elif _ETF_WORD_RE.search(str(row.get("profile_name") or "")):
                        funds.add(ticker)
        except Exception as e:
            logger.warning(
                "whale: fund flags unreadable for %d symbol(s) (%s: %s) — every row opens "
                "the stock screen", len(tickers), type(e).__name__, e,
            )
            return False
        for item in items:
            if item.ticker in funds and item.asset_type != "crypto":
                item.asset_type = "etf"
        return True

    async def get_trade_group_detail(
        self, whale_id: str, group_id: str
    ) -> Optional[WhaleTradeGroupResponse]:
        """Get a single trade group with all trades.

        Scoped by BOTH ``id`` and ``whale_id`` so a group id cannot be read against a
        whale it does not belong to.

        A non-uuid ``group_id`` makes PostgREST raise ``22P02``; that used to escape as
        an unhandled 500. It is a bad path parameter, so it answers 404 like any other
        unknown group.
        """
        sb = get_supabase()
        if not looks_like_uuid(group_id) or not looks_like_uuid(whale_id):
            logger.info(
                "[whale_trade_group] Malformed group_id=%r for whale=%s", group_id, whale_id
            )
            return None
        try:
            result = (
                (await sb_exec(
                    sb.table("whale_trade_groups")
                    .select("*")
                    .eq("id", group_id)
                    .eq("whale_id", whale_id)
                ))
            )
            if not result.data:
                return None
            tg = result.data[0]

            gid = str(tg["id"])
            by_group = await asyncio.to_thread(self._read_group_trades, sb, [gid])
            # EVERY row of the filing: a 300-trade disclosure used to stop at 50.
            group = self._assemble_group_response(
                gid, tg,
                self._build_trade_responses_from_db(self._group_rows(tg, by_group[gid])),
            )
            await asyncio.to_thread(self._stamp_asset_types, sb, group.trades)
            return group
        except Exception as e:
            logger.error(
                "[whale_trade_group] Failed for whale_id=%s group_id=%s: %s: %s",
                whale_id, group_id, type(e).__name__, e, exc_info=True,
            )
            raise

    async def toggle_follow(
        self, user_id: str, whale_id: str, follow: bool, tier: Optional[str] = None
    ) -> FollowResponse:
        """Follow or unfollow a whale.

        ``tier`` gates FOLLOWING only. Unfollowing is never blocked at any tier — a user
        who is over a limit (after a downgrade, or from before this gate existed) must
        always be able to get back under it, and a locked unfollow button would strand them.
        """
        sb = get_supabase()

        try:
            if follow:
                already_followed = (await asyncio.to_thread(self._assert_may_follow, sb, user_id, whale_id, tier))
                (await sb_exec(
                    sb.table("whale_follows").upsert(
                    {"user_id": user_id, "whale_id": whale_id},
                    on_conflict="user_id,whale_id",
                    )
                ))
                if not already_followed:
                    # `_assert_may_follow` is SELECT-then-count-then-INSERT — a textbook
                    # TOCTOU. Two taps racing at 9/10 both read 9, both pass, and the user
                    # ends at 11 follows on a 10-follow plan. There is no DB-level count
                    # constraint to lean on, so the write is confirmed AFTER the fact and
                    # compensated: whoever loses the race has their own row removed and
                    # gets the same paywall they would have got serially.
                    (await asyncio.to_thread(self._compensate_if_over_limit, sb, user_id, whale_id, tier))
            else:
                (await sb_exec(
                    sb.table("whale_follows").delete().eq(
                    "user_id", user_id
                    ).eq("whale_id", whale_id)
                ))
        except WhaleFollowLockedException:
            raise                                  # the endpoint maps this to a paywall
        except Exception as e:
            if _names_an_unknown_whale(e):
                logger.info(
                    "[whale_follow] %s refused for user=%s: no whale %r",
                    "follow" if follow else "unfollow", user_id, whale_id,
                )
                raise WhaleUnknownException(f"no whale row for id={whale_id}") from e
            # Had no boundary at all, so a transient Supabase failure reached the client
            # as a bare 500 and iOS reverted the pill with a generic message.
            logger.error(
                "[whale_follow] %s failed for user=%s whale=%s: %s: %s",
                "follow" if follow else "unfollow",
                user_id, whale_id, type(e).__name__, e, exc_info=True,
            )
            raise

        # OBSERVE the resulting state rather than asserting the intent. `is_following`
        # used to echo the `follow` argument, so a write that RLS filtered out — or one
        # the DB rejected without raising — told the client it had succeeded, and the
        # client persisted that lie to disk.
        is_following = follow
        count = 0
        try:
            confirm = (
                (await sb_exec(
                    sb.table("whale_follows")
                    .select("whale_id")
                    .eq("user_id", user_id)
                    .eq("whale_id", whale_id)
                    .limit(1)
                ))
            )
            is_following = bool(confirm.data)
            whale = (
                (await sb_exec(
                    sb.table("whales")
                    .select("followers_count")
                    .eq("id", whale_id)
                    .limit(1)
                ))
            )
            count = (whale.data[0].get("followers_count") or 0) if whale.data else 0
        except Exception as e:
            # Non-fatal: the write above already landed. Report the intent rather than
            # failing the whole mutation, but say so loudly — a silent degradation here
            # is how a wrong follower count becomes unexplainable later.
            logger.warning(
                "[whale_follow] Post-write read-back failed for user=%s whale=%s "
                "(%s: %s) — reporting intent",
                user_id, whale_id, type(e).__name__, e,
            )

        _invalidate_follow_caches(user_id, whale_id)

        return FollowResponse(is_following=is_following, followers_count=count)

    def _assert_may_follow(
        self, sb, user_id: str, whale_id: str, tier: Optional[str]
    ) -> bool:
        """Raise WhaleFollowLockedException unless this tier may track this whale.

        Returns True when the caller ALREADY follows this whale, which is always allowed
        — the upsert is idempotent, so refusing it would turn a double-tap into a
        paywall. The caller uses the return value to skip the post-write limit check,
        since an idempotent re-follow cannot push anyone over a cap.
        """
        limit = whale_follow_limit(tier)
        if limit is None:
            return False                            # Max — unlimited

        required = required_tier_for_whales(tier) or TIER_PRO

        # Free: one designated whale, not one of the caller's choosing.
        if normalize_tier(tier) == TIER_FREE:
            free_id = free_tier_whale_id(sb)
            # Unresolvable free whale → fail CLOSED. An open failure here would hand every
            # free account unlimited follows the moment a registry sync lagged.
            if free_id is None or str(whale_id) != str(free_id):
                raise WhaleFollowLockedException(
                    required, limit,
                    f"Free tier may only follow {FREE_TIER_WHALE_NAME}",
                )
            # Free's allowance is one SPECIFIC whale, so identity is the whole check and
            # a count cannot be exceeded. Report whether the row already exists purely so
            # the caller can skip a pointless post-write count.
            return self._is_following(sb, user_id, whale_id)

        existing = (
            sb.table("whale_follows")
            .select("whale_id")
            .eq("user_id", user_id)
            .limit(_ROSTER_PAGE)
            .execute()
        )
        followed = {str(row["whale_id"]) for row in (existing.data or [])}
        if str(whale_id) in followed:
            return True                             # idempotent re-follow
        if len(followed) >= limit:
            raise WhaleFollowLockedException(
                required, limit,
                f"Follow limit reached ({len(followed)}/{limit})",
            )
        return False

    @staticmethod
    def _is_following(sb, user_id: str, whale_id: str) -> bool:
        """Does this row already exist? Read-only; never raises for a missing row."""
        try:
            existing = (
                sb.table("whale_follows")
                .select("whale_id")
                .eq("user_id", user_id)
                .eq("whale_id", whale_id)
                .limit(1)
                .execute()
            )
            return bool(existing.data)
        except Exception as e:
            logger.warning(
                "[whale_follow] Existence check failed for user=%s whale=%s: %s: %s",
                user_id, whale_id, type(e).__name__, e,
            )
            return False

    def _compensate_if_over_limit(
        self, sb, user_id: str, whale_id: str, tier: Optional[str]
    ) -> None:
        """Undo THIS follow if the post-write count exceeds the plan's allowance.

        The compensation is deliberately scoped to the row we just wrote: it is the only
        one this request is responsible for, and deleting somebody's older follow to make
        room would destroy state the user never asked to lose ("truncate, never destroy").
        """
        limit = whale_follow_limit(tier)
        if limit is None or normalize_tier(tier) == TIER_FREE:
            return
        try:
            after = (
                sb.table("whale_follows")
                .select("whale_id")
                .eq("user_id", user_id)
                .limit(_ROSTER_PAGE)
                .execute()
            )
            total = len(after.data or [])
        except Exception as e:
            logger.warning(
                "[whale_follow] Post-write count failed for user=%s: %s: %s — "
                "leaving the follow in place",
                user_id, type(e).__name__, e,
            )
            return
        if total <= limit:
            return
        logger.info(
            "[whale_follow] Concurrent follow raced past the cap for user=%s "
            "(%d/%d) — rolling back whale=%s",
            user_id, total, limit, whale_id,
        )
        try:
            sb.table("whale_follows").delete().eq(
                "user_id", user_id
            ).eq("whale_id", whale_id).execute()
        except Exception as e:
            logger.error(
                "[whale_follow] Rollback FAILED for user=%s whale=%s: %s: %s — "
                "the account is over its follow limit",
                user_id, whale_id, type(e).__name__, e, exc_info=True,
            )
        raise WhaleFollowLockedException(
            required_tier_for_whales(tier) or TIER_PRO, limit,
            f"Follow limit reached ({limit}/{limit})",
        )

    async def get_whale_alerts(
        self, user_id: Optional[str] = None
    ) -> Optional[WhaleAlertBannerResponse]:
        """Get the most recent active, UNEXPIRED whale alert, optionally scoped
        to followed whales.

        BOTH the followed-whale and global paths apply the same expiry check.
        Previously the followed path returned an alert with NO expiry check (so
        an is_active row whose expires_at had passed was shown) AND, by
        returning early, suppressed the valid global fallback. Each path now
        scans a small window and returns the first non-expired alert.
        """
        sb = get_supabase()

        def _to_banner(alert: Dict) -> WhaleAlertBannerResponse:
            whale = alert.get("whales")
            return WhaleAlertBannerResponse(
                id=str(alert["id"]),
                title=alert["title"],
                description=alert["description"],
                ticker=alert.get("ticker"),
                action_title=alert.get("action_title") or "View Full Alert",
                whale_id=str(alert["whale_id"]) if alert.get("whale_id") else None,
                whale_name=whale.get("name") if isinstance(whale, dict) else None,
            )

        try:
            # Prefer a valid alert from a followed whale.
            if user_id:
                follows = (
                    (await sb_exec(
                        sb.table("whale_follows")
                        .select("whale_id")
                        .eq("user_id", user_id)
                    ))
                )
                whale_ids = [f["whale_id"] for f in (follows.data or [])]
                if whale_ids:
                    followed_result = (
                        (await sb_exec(
                            sb.table("whale_alerts")
                            .select("*, whales(name)")
                            # Expiry filtered IN THE QUERY. Taking the newest 5 and then
                            # filtering in Python meant that if all 5 happened to be expired,
                            # a perfectly valid 6th was invisible — a hard 5-row window
                            # masquerading as an expiry check. `expires_at IS NULL` means
                            # "never expires" and must still qualify.
                            .or_(f"expires_at.is.null,expires_at.gt.{_now_iso()}")
                            .eq("is_active", True)
                            .in_("whale_id", whale_ids)
                            .order("created_at", desc=True)
                            .limit(5)
                        ))
                    )
                    for alert in followed_result.data or []:
                        if not _alert_is_expired(alert):
                            return _to_banner(alert)
                    # All followed alerts expired → fall through to global.

            # Fallback: the most recent active, unexpired global alert. Scanning a
            # small window (not limit(1)) means a stale expired latest no longer
            # suppresses a still-valid older one.
            result = (
                (await sb_exec(
                    sb.table("whale_alerts")
                    .select("*, whales(name)")
                    .or_(f"expires_at.is.null,expires_at.gt.{_now_iso()}")
                    .eq("is_active", True)
                    .order("created_at", desc=True)
                    .limit(5)
                ))
            )
            for alert in result.data or []:
                if not _alert_is_expired(alert):
                    return _to_banner(alert)
        except Exception as e:
            logger.warning("Failed to fetch whale alerts: %s", e)

        return None

    # ── Dual-Source Router ───────────────────────────────────────────

    async def _get_or_process_latest(
        self, whale_id: str, whale: Dict[str, Any]
    ) -> Tuple[Optional[Dict[str, Any]], bool]:
        """Route to correct FMP source based on data_source column.

        Prefers pre-hydrated snapshots when available (set by
        scripts/hydrate_whales.py). Falls through to live FMP
        processing only if no snapshot exists.

        Returns ``(snapshot, served_from_storage)``. The flag is what tells the caller
        whether a BUILD ran — and therefore whether `_sync_to_whale_tables` may have
        rewritten the `whales` row underneath it.

        ⚠️ The caller cannot infer this from `last_hydrated_at`: that column is written
        ONLY by `scripts/hydrate_whales.py`, never by `_sync_to_whale_tables`, so it
        answers "has the nightly job ever run for this whale", not "did a sync just run".
        Nor can it infer it from `snapshot is not None`, which is true on the
        served-from-storage path too and would re-instate the round-trip on the common
        55-of-56 route.
        """
        # Prefer pre-hydrated snapshot if the hydration engine has run
        if whale.get("last_hydrated_at"):
            snapshot = await self._read_from_supabase(whale_id)
            if snapshot:
                return snapshot, True

        data_source = whale.get("data_source", "manual")

        try:
            if data_source == "13f":
                return (
                    await self._process_13f_path(whale_id, whale["cik"], whale=whale),
                    False,
                )
            elif data_source in ("congressional_house", "congressional_senate"):
                chamber = "house" if "house" in data_source else "senate"
                return (
                    await self._process_congressional_path(
                        whale_id, whale["fmp_name"], chamber
                    ),
                    False,
                )
            else:
                # No build ran — this is a plain storage read.
                return await self._read_from_supabase(whale_id), True
        except Exception as e:
            logger.error(
                "Failed to process whale %s (source=%s): %s",
                whale_id,
                data_source,
                e,
            )
            try:
                # A build was ATTEMPTED and may have partially synced before failing, so
                # this is not "served from storage" for the caller's purposes.
                stored = await self._read_from_supabase(whale_id)
                # Nothing stored and the build failed: an outage, not an investor without
                # data. The caller reset this flag just before the call and caches nothing
                # while it is up.
                if stored is None:
                    self._last_build_degraded = True
                return stored, False
            except Exception as fallback_err:
                self._last_build_degraded = True
                logger.error(
                    "Supabase fallback also failed for whale %s: %s",
                    whale_id,
                    fallback_err,
                )
                return None, False

    # ── 13F Processing Path ──────────────────────────────────────────

    @staticmethod
    def _degraded_snapshot_is_due(row: Dict[str, Any]) -> bool:
        """True when a hash-less (degraded) snapshot is old enough to retry."""
        raw = row.get("processed_at")
        if not raw:
            return True
        try:
            processed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return True
        if processed.tzinfo is None:
            processed = processed.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - processed).total_seconds() >= _DEGRADED_SNAPSHOT_RETRY_SECONDS

    async def _process_13f_path(
        self, whale_id: str, cik: str, whale: Optional[Dict] = None
    ) -> Optional[Dict[str, Any]]:
        """Fetch and aggregate 13F institutional data."""
        sb = get_supabase()

        # Step 1: Get available filing dates (cached 24h — changes quarterly)
        fd_key = f"filing_dates:{cik}"
        filing_dates = _cache_get(
            _filing_dates_cache, fd_key, FILING_DATES_CACHE_TTL
        )
        if filing_dates is None:
            filing_dates = await self.fmp.get_institutional_filing_dates(cik)
            if filing_dates:
                _cache_set(_filing_dates_cache, fd_key, filing_dates)
        if not filing_dates:
            logger.warning("No 13F filing dates for CIK %s", cik)
            return await self._read_from_supabase(whale_id)

        # The latest filing and what it is compared WITH — the ADJACENT previous quarter
        # only, decided by `select_13f_comparison` (the nightly hydrator's rule too). The
        # most recent EARLIER filing used to stand in for it, so a quarter FMP does not list
        # (Norges Bank's confidential Q1 2026) booked six months of changes as Q2 trades.
        selection = select_13f_comparison(full_book_13f_dates(cik, filing_dates))
        if selection is None:
            logger.warning(
                "13F filing dates for CIK %s name no usable quarter (%d row(s)) — serving "
                "the stored snapshot", cik, len(filing_dates),
            )
            return await self._read_from_supabase(whale_id)
        if selection.skipped_rows:
            logger.warning(
                "13F filing dates for CIK %s: skipped %d row(s) with no usable quarter",
                cik, selection.skipped_rows,
            )
        year, quarter = selection.latest
        period = selection.period
        filing_date = selection.latest_date

        # Step 2: Check Supabase cache
        existing = (
            (await sb_exec(
                sb.table("whale_filing_snapshots")
                .select("*")
                .eq("whale_id", whale_id)
                .eq("filing_period", period)
            ))
        )
        if existing.data:
            row = existing.data[0]
            if row.get("raw_hash") is not None or not self._degraded_snapshot_is_due(row):
                return row
            logger.warning(
                "whale: existing snapshot for whale_id=%s period=%s is DEGRADED (no "
                "raw_hash) and older than %ds — re-deriving",
                whale_id, period, _DEGRADED_SNAPSHOT_RETRY_SECONDS,
            )

        # Step 3: Fetch current + previous quarter concurrently. `prev` is the ADJACENT
        # quarter, or None: a gap or a first filing is NOT COMPARED (owner decision
        # 2026-10-09) — holdings only, no trades, no change_percent, and the summaries say
        # why, exactly as the Trillion-Dollar Club reads a `gap` / `first_filing`.
        prev = selection.previous
        if not selection.compared:
            logger.info(
                "whale: whale_id=%s cik=%s period=%s has no adjacent previous quarter on "
                "file (%s; newest older: %s) — holdings only: no trades, change_percent "
                "not compared",
                whale_id, cik, period, selection.comparison,
                f"{selection.older[0]}-Q{selection.older[1]}" if selection.older else "none",
            )

        current_task = self.fmp.get_institutional_holdings(cik, year, quarter)
        prev_task = (
            self.fmp.get_institutional_holdings(cik, prev[0], prev[1])
            if prev
            else _noop_list()
        )
        perf_task = self.fmp.get_institutional_performance(cik)

        results = await asyncio.gather(
            current_task, prev_task, perf_task,
            return_exceptions=True,
        )

        current_raw = results[0] if not isinstance(results[0], BaseException) else []
        prev_raw = results[1] if not isinstance(results[1], BaseException) else []
        perf_data_list = results[2] if not isinstance(results[2], BaseException) else []
        perf_data_list = full_book_13f_dates(cik, perf_data_list)     # same rows, by quarter

        # ⚠️ Distinguish "there IS no prior quarter" from "the prior-quarter fetch
        # FAILED". Both leave `prev_raw == []`, and an empty prior book makes
        # `_diff_quarters` book EVERY position as New/BOUGHT — a single 429 or 5xx on
        # this one call reports a whale as having bought its entire AUM this quarter.
        # `hydrate_whales` has aborted on this for a while; this path, which is the
        # USER-FACING one, did not. Raising hands the caller its existing
        # fall-back-to-stored-snapshot handler, which is the honest degradation: serve
        # what we already have rather than build a fabricated book.
        if prev and not prev_raw:
            raise RuntimeError(
                f"13F previous-quarter fetch returned empty for cik={cik} while a prior "
                f"filing exists — refusing to book the whole book as new positions"
            )

        for idx, r in enumerate(results):
            if isinstance(r, BaseException):
                logger.error("13F fetch section %d failed: %s", idx, r)

        if not current_raw:
            # FMP lists this filing, so no rows is a failed read, never an empty book. Raised
            # like the one above: the caller serves the stored snapshot, and a whale with none
            # is not cached as an investor without data.
            raise RuntimeError(
                f"13F fetch returned no rows for cik={cik} period={period}, a filing FMP lists"
            )

        # One symbol per security across the two quarters, before anything reads them. The
        # hash below stays on the rows as FMP served them.
        log_ctx = f"whale_id={whale_id} cik={cik} period={period}"
        filed_current, filed_previous = current_raw, prev_raw
        current_raw, prev_raw = align_13f_symbols(current_raw, prev_raw, log_ctx=log_ctx)
        if not (readable_13f_book(current_raw) and readable_13f_book(prev_raw)):
            raise RuntimeError(
                f"13F extract unreadable for cik={cik} period={period}: share rows without a "
                f"symbol or a share count — refusing to read them as an empty book"
            )
        log_unnamed_13f_value(current_raw, log_ctx=log_ctx)

        # Step 4: Build aggregated data
        holdings_data = self._build_holdings(current_raw)
        total_value = sum(h["value"] for h in holdings_data)

        # Compute change_percent from previous quarter
        if prev_raw:
            holdings_data = self._apply_change_percent(holdings_data, prev_raw)

        # Single enrichment pass: logos + names (company_profile_cache, 7-day TTL).
        holdings_data, profile_map = await self._enrich_from_profiles(holdings_data)

        # Sectors from these SHARE holdings — never FMP's holder-industry-breakdown, which
        # weights put/call rows at their underlying's notional (Scion's PLTR / NVDA puts
        # drew "Technology 79.5%" over a stock book of MOH / LULU / SLM). Same sources and
        # the same degraded rule as the nightly hydrator: a missing donut, never a wrong one.
        carried = carried_sector_map(existing.data[0].get("holdings_data")) if existing.data else {}
        sector_map, prefix = await self._resolve_live_sector_map(
            holdings_data, carried, profile_map,
        )
        sector_data, unresolved_pct = sectors_from_holdings(holdings_data, sector_map, prefix)
        stamp_holding_sectors(holdings_data, sector_map)
        sectors_degraded = unresolved_pct > SECTOR_UNRESOLVED_MAX_PCT
        if sectors_degraded:
            logger.warning(
                "whale: sector lookups unresolved for %.1f%% of whale_id=%s period=%s "
                "(> %.1f%%) — publishing NO sector donut and NO raw_hash",
                unresolved_pct, whale_id, period, SECTOR_UNRESOLVED_MAX_PCT,
            )
            sector_data = []

        # Split restatement inputs — the shared 13F split block (`thirteen_f_splits`,
        # extracted verbatim; `tests/test_thirteen_f_splits_characterisation.py` pins this
        # path's outputs). FMP's 13F share counts are RAW, so a held-through 10:1 split
        # would otherwise fabricate a huge BOUGHT in the diff below. Splits are derived
        # from the entitled price series via the `corporate_actions` seam, never from the
        # 402 `/splits` endpoint. It never raises for a lookup problem: a failed lookup
        # arms the magnitude backstop (`unclassified_tickers`) AND lands in
        # `lookup_failed_tickers`, which keeps `raw_hash` off the snapshot below.
        # Only a COMPARED quarter is diffed — and so only it needs the split block.
        trade_group: Optional[Dict[str, Any]] = None
        lookup_failed_tickers: Set[str] = set()
        withheld: List[str] = []
        unreadable: List[str] = []
        card_unread = False
        if prev:
            prev_end = _quarter_end_date(prev[0], prev[1])
            curr_end = _quarter_end_date(year, quarter)
            (
                split_ratios, unclassified_tickers, lookup_failed_tickers,
            ) = await resolve_13f_split_adjustments(
                # Split suspects from the SAME share positions the diff reads.
                thirteen_f_share_rows(current_raw), thirteen_f_share_rows(prev_raw), prev_end, curr_end,
                actions=corporate_actions_source(self),
                log_ctx=f"whale_id={whale_id} cik={cik} period={year}-Q{quarter}",
                by_dollars=True,
            )

            trade_group = self._diff_quarters(
                current_raw, prev_raw, filing_date, total_value, split_ratios,
                unclassified_tickers, withheld=withheld, lookup_failed=lookup_failed_tickers,
                unreadable=unreadable,
            )
            if trade_group and unreadable:
                # A card rewritten without them would show their trades under totals that no
                # longer count them: it stays whole until FMP serves the positions.
                named = await stored_13f_card_names(
                    sb, whale_id, filing_date, unreadable, log_ctx=log_ctx)
                card_unread = named is None
                if named is not False:
                    trade_group = None
            # A stored row that got this far had no `raw_hash`: an earlier run left it open.
            if lookup_failed_tickers and existing.data and split_retries_over(curr_end):
                logger.warning(
                    "13F splits (%s): %d lookup(s) failed again after %d days (%s) — final: their "
                    "changes stay withheld and the filing is closed",
                    log_ctx, len(lookup_failed_tickers), SPLIT_RETRY_DAYS,
                    ", ".join(sorted(lookup_failed_tickers)[:10]),
                )
                lookup_failed_tickers = set()
        # Not known YET: their stored trades stay until a lookup answers (`_prune_…`), or until
        # FMP serves the position whole (a corrected row changes the hash).
        unchecked = lookup_failed_tickers.intersection(withheld).union(unreadable)
        unproven = bool(prev) and not trade_group and not no_trade_is_proven(
            current_raw, prev_raw)
        # A dates row that could not be read may be the quarter before: no group is cleared.
        dates_unread = not selection.compared and bool(selection.unread_rows)
        keep_stored = bool(unchecked) or unproven or dates_unread
        trade_flows = take_flows(trade_group)
        if trade_group:
            apply_company_names(
                trade_group["trades"],
                {t: p.get("companyName") for t, p in profile_map.items() if isinstance(p, dict)},
            )
        if selection.compared:
            # No group because every change was withheld is not "nothing changed".
            unconfirmed = not trade_group and (bool(withheld) or unproven)
            behavior = (
                uncompared_13f_behavior(sector_data) if unconfirmed
                else traded_behavior(trade_group, sector_map, flows=trade_flows)
            )
            sentiment = rule_based_sentiment(
                holdings_data, trade_group, sector_data, unconfirmed=unconfirmed)
        else:
            # The no-trades texts say "stable positioning with no significant changes" — a
            # claim about a comparison that was never made. Shared with the hydrator.
            behavior = uncompared_13f_behavior(sector_data)
            sentiment = uncompared_13f_sentiment(holdings_data, sector_data, selection)

        # Raw filing + `THIRTEEN_F_DIFF_VERSION` + what it was compared with: a diff fix, or
        # FMP listing the adjacent quarter later, re-derives already-stored quarters in the
        # next sweep (the hydrator skips only on an EQUAL hash).
        raw_hash: Optional[str] = thirteen_f_raw_hash(
            filed_current, basis=selection.basis, previous_raw=filed_previous,
        )
        if lookup_failed_tickers:
            # DEGRADED, not final. The backstop withheld rows because a lookup FAILED,
            # so this snapshot must not be hashed as "the answer for this raw filing":
            # the hydrator skips on an equal hash and `_process_13f_path` serves an
            # existing row as-is, which made a one-off 429 a permanent hole in the
            # whale's trades (only `--force` healed it). A NULL hash is "re-derive me".
            logger.warning(
                "whale: snapshot for whale_id=%s cik=%s period=%s is DEGRADED — split "
                "lookups failed for %d ticker(s) (%s); persisting WITHOUT raw_hash so the "
                "next sweep re-derives",
                whale_id, cik, period, len(lookup_failed_tickers),
                ", ".join(sorted(lookup_failed_tickers)[:10]),
            )
            raw_hash = None
        if sectors_degraded or dates_unread or card_unread:
            raw_hash = None

        # Step 5: Persist
        snapshot = {
            "whale_id": whale_id,
            "filing_period": period,
            "filing_date": filing_date,
            "total_value": total_value,
            "holdings_data": holdings_data,
            "sector_data": sector_data,
            "trade_group": trade_group,
            "behavior_summary": behavior,
            "sentiment_text": sentiment,
            "raw_hash": raw_hash,
            "processed_at": datetime.now(timezone.utc).isoformat(),
        }

        try:
            (await sb_exec(
                # The hash goes in last, once every table landed (`_sync_to_whale_tables`).
                sb.table("whale_filing_snapshots").upsert(
                snapshot_db_row({**snapshot, "raw_hash": None, "keep_stored_group": keep_stored}),
                on_conflict="whale_id,filing_period",
                )
            ))
        except Exception as e:
            logger.error(
                "Failed to persist filing snapshot whale_id=%s period=%s: %s: %s",
                whale_id, period, type(e).__name__, e,
            )
            raw_hash = None          # else the stamp below marks the OLD stored row as final

        # Sync to denormalized tables
        await self._sync_to_whale_tables(
            whale_id, holdings_data, sector_data,
            [trade_group] if trade_group else [],
            behavior, sentiment, total_value, perf_data_list,
            whale=whale,
            filing_period=period, raw_hash=raw_hash,
            prune_stale_trades=True,
            # A quarter whose derivation wrote no trade group keeps none: a group stored
            # for it is an older derivation's (before 2026-10-09, one diffed across a gap).
            clear_13f_group_date=None if trade_group or keep_stored else filing_date,
            unchecked_tickers=unchecked,
        )

        return snapshot

    # ── Congressional Processing Path ────────────────────────────────

    async def _process_congressional_path(
        self, whale_id: str, fmp_name: str, chamber: str
    ) -> Optional[Dict[str, Any]]:
        """Fetch and aggregate congressional trading data."""
        sb = get_supabase()

        # Use monthly periods for congressional data
        now = datetime.now(timezone.utc)
        period = now.strftime("%Y-%m")

        # Check cache
        existing = (
            (await sb_exec(
                sb.table("whale_filing_snapshots")
                .select("*")
                .eq("whale_id", whale_id)
                .eq("filing_period", period)
            ))
        )
        if existing.data:
            return existing.data[0]

        # Fetch trades from FMP
        try:
            if chamber == "senate":
                raw_trades = await self.fmp.get_senate_trades_by_name(fmp_name)
            else:
                raw_trades = await self.fmp.get_house_trades_by_name(fmp_name)
        except FMPPartialPageException as e:
            # A lost page means the set is truncated, and everything below this
            # point WRITES: the aggregate is persisted as this month's
            # `whale_filing_snapshots` row. Serve what we already hold instead —
            # stale-but-whole beats fresh-but-holed, and the next run re-fetches.
            logger.warning(
                "Incomplete congressional feed for %s (whale_id=%s chamber=%s) — "
                "%d/%d pages failed on %s, %d row(s) arrived. NOT persisting a "
                "truncated snapshot; falling back to stored data. %s",
                fmp_name, whale_id, chamber,
                e.pages_failed, e.pages_total, e.endpoint, len(e.partial), e,
            )
            stored = await self._read_from_supabase(whale_id)
            if stored is None:
                self._last_build_degraded = True       # not "this politician has no trades"
            return stored

        if not raw_trades:
            return await self._read_from_supabase(whale_id)

        # ONE derivation, shared with the sweep (`_whale_congress`), on the dates each filing
        # is already stored under. A failed read of the stored filings leaves them alone:
        # planning from it as "nothing stored" would insert every re-dated filing again.
        book = build_congress_book(
            raw_trades, now.isoformat()[:10],
            feed_floor=getattr(self.fmp, "congress_feed_floor", {}).get(chamber),
        )
        stored_filings: Optional[List[StoredFiling]] = None
        try:
            stored_filings = await asyncio.to_thread(read_stored_filings, sb, whale_id)
            book = pin_to_stored_dates(book, stored_filings)
        except Exception as e:
            logger.warning(
                "whale: stored trades unreadable for whale_id=%s — serving the derivation, "
                "NOT writing trade groups, no raw_hash: %s: %s",
                whale_id, type(e).__name__, e,
            )
        trade_groups = book.trade_groups[:CONGRESS_MAX_GROUPS]
        primary_group = trade_groups[0] if trade_groups else None
        total_value = book.total_value

        # Single enrichment pass: logos + names of the rows shown. The sectors cover the
        # WHOLE derived book, by the 13F rules (a missing donut, never a wrong one).
        holdings_data, profile_map = await self._enrich_from_profiles(
            book.holdings[:CONGRESS_MAX_HOLDINGS]
        )
        sector_map, prefix = await self._resolve_live_sector_map(
            book.holdings, {}, profile_map,
        )
        sector_data, unresolved_pct = sectors_from_holdings(book.holdings, sector_map, prefix)
        sectors_degraded = unresolved_pct > SECTOR_UNRESOLVED_MAX_PCT
        if sectors_degraded:
            logger.warning(
                "whale: sector lookups unresolved for %.1f%% of whale_id=%s period=%s "
                "(> %.1f%%) — publishing NO sector donut and NO raw_hash",
                unresolved_pct, whale_id, period, SECTOR_UNRESOLVED_MAX_PCT,
            )
            sector_data = []

        behavior = traded_behavior(primary_group)
        sentiment = rule_based_sentiment(
            holdings_data, primary_group, sector_data, is_congress=True
        )

        # ONE hash, shared with the hydration path. This used to be the old
        # `raw_trades[:50]` form while `hydrate_whales` had already moved to the
        # sorted/deduped one — and both write the SAME `whale_filing_snapshots.raw_hash`
        # column, so whenever this path wrote a snapshot the next sweep saw a mismatch
        # and re-ran the full write path, silently re-arming the bug that was fixed.
        raw_hash: Optional[str] = congressional_raw_hash(raw_trades)
        if sectors_degraded or stored_filings is None:
            raw_hash = None

        snapshot = {
            "whale_id": whale_id,
            "filing_period": period,
            "filing_date": now.isoformat()[:10],
            "total_value": total_value,
            "holdings_data": holdings_data,
            "sector_data": sector_data,
            "trade_group": primary_group,   # backward-compat (most recent)
            "trade_groups": trade_groups,   # full per-filing timeline (in-memory only)
            "congress_book": book,          # in-memory only, like trade_groups
            "behavior_summary": behavior,
            "sentiment_text": sentiment,
            "raw_hash": raw_hash,
        }

        try:
            # `trade_groups` is NOT a column on whale_filing_snapshots — it lives
            # only in-memory (used by _build_whale_profile for the immediate live
            # render and synced to the whale_trade_groups table below). Sending it
            # in the upsert would make PostgREST reject the whole row (PGRST204),
            # silently killing the snapshot cache tier. Strip it for the DB write.
            (await sb_exec(
                # The hash goes in last, once every table landed (`_sync_to_whale_tables`).
                sb.table("whale_filing_snapshots").upsert(
                {**snapshot_db_row(snapshot), "raw_hash": None},
                on_conflict="whale_id,filing_period",
                )
            ))
        except Exception as e:
            logger.exception(
                "Failed to persist congressional snapshot whale_id=%s period=%s: %s: %s",
                whale_id, period, type(e).__name__, e,
            )
            raw_hash = None

        await self._sync_to_whale_tables(
            whale_id, holdings_data, sector_data, trade_groups,
            behavior, sentiment, total_value, {},
            congress=(book, stored_filings), filing_period=period, raw_hash=raw_hash,
        )

        return snapshot

    # ── Fallback: Read from Supabase ─────────────────────────────────

    async def _read_from_supabase(
        self, whale_id: str
    ) -> Optional[Dict[str, Any]]:
        """Read the most recent snapshot from Supabase, or return None."""
        try:
            sb = get_supabase()
            result = (
                (await sb_exec(
                    sb.table("whale_filing_snapshots")
                    .select("*")
                    .eq("whale_id", whale_id)
                    .order("processed_at", desc=True)
                    .limit(1)
                ))
            )
            return result.data[0] if result.data else None
        except Exception as e:
            logger.error(
                "Failed to read snapshot from Supabase for whale %s: %s",
                whale_id,
                e,
            )
            return None

    # ── Quarter Diffing (13F) ────────────────────────────────────────

    @staticmethod
    def _suspicious_split_tickers(
        current_raw: List[Dict], previous_raw: List[Dict]
    ) -> List[str]:
        """Tickers whose share count jumped like a split — see
        ``thirteen_f_splits.suspicious_split_tickers``, the single implementation.

        Kept as a staticmethod because ``scripts/hydrate_whales.py`` binds it by this name
        and the whale tests call it here.
        """
        return _shared_suspicious_split_tickers(current_raw, previous_raw)

    def _diff_quarters(
        self,
        current_raw: List[Dict],
        previous_raw: List[Dict],
        filing_date: str,
        total_current_value: float,
        split_ratios: Optional[Dict[str, float]] = None,
        unclassified_tickers: Optional[Set[str]] = None,
        withheld: Optional[List[str]] = None,
        lookup_failed: Optional[Iterable[str]] = None,
        unreadable: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """One quarter's trades — `_whale_13f_diff.diff_13f_quarters`, the implementation
        `hydrate_whales._diff_quarters` returns too."""
        return diff_13f_quarters(
            current_raw, previous_raw, filing_date, total_current_value,
            split_ratios, unclassified_tickers, log_ctx=f"live {filing_date}",
            withheld=withheld, lookup_failed=lookup_failed, unreadable=unreadable,
        )

    def _aggregate_congressional_trades(
        self,
        raw_trades: List[Dict],
        as_of_date: str,
    ) -> Tuple[List[Dict], List[Dict], List[Dict]]:
        """``(holdings, trade groups, [])`` of one member's raw feed rows.

        The derivation is `_whale_congress.build_congress_book`, the one
        `hydrate_whales._aggregate_congressional` returns too. The sectors are resolved by
        the caller over the whole book."""
        book = build_congress_book(raw_trades, as_of_date)
        return (
            book.holdings[:CONGRESS_MAX_HOLDINGS], book.trade_groups[:CONGRESS_MAX_GROUPS], [],
        )

    # ── Build Helpers ────────────────────────────────────────────────

    def _build_holdings(
        self, raw_holdings: List[Dict]
    ) -> List[Dict[str, Any]]:
        """Transform raw FMP 13F holdings into UI shape — SHARE positions only.

        `_whale_common.thirteen_f_holdings`, the one implementation both writers share
        (`hydrate_whales._build_13f_holdings` returns the same). Put/call rows and principal
        (PRN) lines are out: a 13F reports an option at the value of its UNDERLYING shares,
        so summing every row made a put (a bet against the stock) a large long "holding" and
        inflated the portfolio figure and every allocation (owner decision 2026-10-09). Rows
        still merge per RESOLVED ticker (several CUSIPs, one symbol), so the
        ``whale_holdings`` UNIQUE(whale_id, ticker) insert cannot abort the sync, and the
        denominator counts positive positions only, so allocation stays inside its
        CHECK(0..100). NaN / Inf coerce to 0.
        """
        return thirteen_f_holdings(raw_holdings)

    def _apply_change_percent(
        self,
        holdings: List[Dict],
        prev_raw: List[Dict],
    ) -> List[Dict]:
        """Compute change_percent by comparing current vs previous quarter allocations.

        The previous quarter is read as HOLDINGS (`thirteen_f_holdings`), exactly as the
        nightly writer reads it (`hydrate_whales._build_13f_holdings`), so both writers store
        the same figure. This used to take the LAST previous-quarter row per symbol — a
        call row or one manager's slice stood in for the whole position — over a
        denominator that also counted symbol-less rows; whichever writer derived a quarter
        first was kept, so the stored change_percent depended on who got there first.

        ⚠️ Every arithmetic input here goes through ``_finite_float``, NOT bare
        ``float(x or 0)``. This was the one site in the 13F pipeline that did not, and
        the omission was load-bearing: ``float("nan") or 0`` yields ``nan`` (NaN is
        truthy), so the previous total became NaN, its ``<= 0`` guard evaluated **False**
        (every NaN comparison does), and every ``change_percent`` became NaN, reached
        ``WhaleHoldingResponse`` — whose ``JSONResponse`` renders with ``allow_nan=False``
        — and 500'd the entire whale profile from inside the renderer, where the
        endpoint's own try/except cannot reach it. Same failure shape as the holders-tab
        NaN outage. A previous quarter with no positive share position is no comparison
        at all: the holdings are returned unchanged.
        """
        prev_alloc: Dict[str, float] = {
            h["ticker"]: h["allocation"] for h in thirteen_f_holdings(prev_raw)
        }
        if not prev_alloc:
            return holdings

        for h in holdings:
            prev_pct = _finite_float(prev_alloc.get(h.get("ticker")))
            curr_pct = _finite_float(h.get("allocation"))
            h["change_percent"] = round(curr_pct - prev_pct, 2)

        return holdings

    async def _enrich_from_profiles(
        self,
        holdings: List[Dict],
    ) -> Tuple[List[Dict], Dict[str, Dict]]:
        """One-stop enrichment: logos and company names for the top 30 holdings.

        Uses the existing company_profile_cache table (7-day TTL) to avoid
        redundant FMP API calls. Only fetches from FMP for tickers not
        in the Supabase cache.

        Returns: (enriched_holdings, profile_map) — the profiles it read, keyed by ticker,
        which the sector donut reuses instead of looking them up again.
        """
        sb = get_supabase()
        tickers = [h["ticker"] for h in holdings[:30] if h.get("ticker")]
        if not tickers:
            return holdings, {}

        # ── Step 1: Batch-read from company_profile_cache ──────────
        profile_map: Dict[str, Dict] = {}
        uncached_tickers: List[str] = []
        try:
            cache_result = (
                (await sb_exec(
                    sb.table("company_profile_cache")
                    .select("ticker, profile_json, cached_at")
                    .in_("ticker", tickers)
                ))
            )
            now = datetime.now(timezone.utc)
            for row in cache_result.data or []:
                cached_at = _as_aware(row.get("cached_at"))
                if cached_at is None:
                    continue          # unusable stamp → treat as a miss, refetch this one
                age_hours = (now - cached_at).total_seconds() / 3600
                if age_hours < 168:  # 7 days for static data like logos/names
                    profile_map[row["ticker"]] = row["profile_json"]

            uncached_tickers = [t for t in tickers if t not in profile_map]
        except Exception as e:
            logger.warning("company_profile_cache batch read failed: %s", e)
            uncached_tickers = tickers

        # ── Step 2: Fetch only missing profiles from FMP ───────────
        if uncached_tickers:
            logger.info(
                "Fetching %d/%d company profiles from FMP (rest from cache)",
                len(uncached_tickers), len(tickers),
            )
            try:
                fmp_profiles = await self.fmp.get_company_profiles_batch(
                    uncached_tickers[:30]
                )
                # ONE bulk upsert, not one per ticker. The postgrest client is
                # SYNCHRONOUS, so each `.execute()` blocks the event loop — and this loop
                # ran up to 30 of them back to back, ~30 x 150-250ms of serialized
                # Railway->Supabase latency that also stalled every other in-flight
                # request on the same loop.
                now_iso = _now_iso()
                rows = []
                for p in fmp_profiles:
                    sym = (p.get("symbol") or "").upper()
                    if not sym:
                        continue
                    profile_map[sym] = p
                    rows.append(
                        {"ticker": sym, "profile_json": p, "cached_at": now_iso}
                    )
                if rows:
                    # Best-effort: the cache write is an optimization, and failing it must
                    # not lose the profiles we just fetched and already applied above.
                    try:
                        (await sb_exec(
                            sb.table("company_profile_cache").upsert(
                            rows, on_conflict="ticker"
                            )
                        ))
                    except Exception as e:
                        logger.warning(
                            "company_profile_cache bulk upsert failed for %d ticker(s): "
                            "%s: %s",
                            len(rows), type(e).__name__, e,
                        )
            except Exception as e:
                logger.warning("FMP batch profiles failed: %s", e)

        # ── Step 3: Apply logos + company names to holdings ─────────
        for h in holdings:
            p = profile_map.get(h["ticker"])
            if not p:
                continue
            if not h.get("logo_url") and p.get("image"):
                h["logo_url"] = p["image"]
            if p.get("companyName") and (
                h.get("company_name", "") == h.get("ticker", "")
                or h.get("company_name", "").isupper()
            ):
                h["company_name"] = p["companyName"]

        return holdings, profile_map

    async def _resolve_live_sector_map(
        self,
        holdings: List[Dict],
        carried: Mapping[str, str],
        profile_map: Mapping[str, Dict],
    ) -> Tuple[Dict[str, Optional[str]], List[str]]:
        """The live path's twin of `hydrate_whales._resolve_13f_sector_map`: the donut sector
        of every PREFIX ticker (`sector_classify_prefix`), ``None`` when its lookup FAILED.
        Sources: carried sectors → the enrichment's profiles → `company_profile_cache` (read
        only, any age) → at most ``_LIVE_SECTOR_PROFILE_BUDGET`` FMP profiles; past that
        budget a ticker is unresolved (a big unhydrated book shows no donut until the nightly
        sweep, rather than a request making hundreds of calls). A stored profile that does not
        say whether it is a fund (`has_fund_flags`) calls SPY "Financial Services", so it
        answers only for a ticker FMP did not, and never with that label (`unconfirmed_sector`).

        ⚠️ ``self.fmp`` is the process-wide client, so another request's failure can move
        ``request_failures`` during the batch. That only ever marks tickers UNRESOLVED (no
        donut, retried in an hour) — never a wrong slice."""
        prefix = sector_classify_prefix(holdings)
        out: Dict[str, Optional[str]] = {}
        unflagged: Dict[str, str] = {}
        missing: List[str] = []
        for t in prefix:
            if t in carried:
                out[t] = carried[t]
                continue
            sector = profile_sector(profile_map.get(t))
            if sector is not None and has_fund_flags(profile_map.get(t)):
                out[t] = sector
                continue
            if sector is not None:
                unflagged[t] = sector
            missing.append(t)

        if missing:
            sb = get_supabase()
            for i in range(0, len(missing), 100):
                chunk = missing[i: i + 100]
                try:
                    res = await sb_exec(
                        sb.table("company_profile_cache")
                        .select("ticker, profile_json")
                        .in_("ticker", chunk)
                    )
                except Exception as e:
                    logger.warning(
                        "whale: company_profile_cache sector read failed for %d ticker(s): "
                        "%s: %s", len(chunk), type(e).__name__, e,
                    )
                    continue
                for row in res.data or []:
                    t = row.get("ticker")
                    sector = profile_sector(row.get("profile_json"))
                    if t not in chunk or sector is None or t in out:
                        continue
                    if has_fund_flags(row.get("profile_json")):
                        out[t] = sector
                    else:
                        unflagged[t] = sector

        still = [t for t in missing if t not in out]
        batch = still[:_LIVE_SECTOR_PROFILE_BUDGET]
        for t in still[_LIVE_SECTOR_PROFILE_BUDGET:]:
            out[t] = unconfirmed_sector(unflagged.get(t))
        if batch:
            before = getattr(self.fmp, "request_failures", 0)
            profiles: List[Dict[str, Any]] = []
            failed = False
            try:
                profiles = await self.fmp.get_company_profiles_batch(batch)
            except Exception as e:
                failed = True
                logger.warning(
                    "whale: sector profile batch failed (%d ticker(s)): %s: %s",
                    len(batch), type(e).__name__, e,
                )
            failed = failed or getattr(self.fmp, "request_failures", 0) != before
            got = {
                str(p.get("symbol") or "").upper(): p
                for p in profiles or [] if isinstance(p, dict) and p.get("symbol")
            }
            for t in batch:
                profile = got.get(t.upper())
                if profile is not None:
                    out[t] = profile_sector(profile) or SECTOR_OTHER
                else:
                    out[t] = unconfirmed_sector(unflagged.get(t)) or (
                        None if failed else SECTOR_OTHER)
        return out, prefix

    def _build_trade_responses(
        self, trades: List[Dict]
    ) -> List[WhaleTradeResponse]:
        """Convert raw trade dicts to Pydantic response objects."""
        return [
            WhaleTradeResponse(
                id=str(uuid.uuid4()),
                ticker=_trade_symbol(t),
                company_name=t.get("company_name") or "",
                action=t.get("action") or "BOUGHT",
                trade_type=t.get("trade_type") or "Increased",
                amount=_finite_float(t.get("amount")),
                amount_range=t.get("amount_range"),
                previous_allocation=_finite_float(t.get("previous_allocation")),
                new_allocation=_finite_float(t.get("new_allocation")),
                date=t.get("date") or "",
                disclosure_date=t.get("disclosure_date"),
            )
            for t in trades
        ]

    def _build_trade_responses_from_db(
        self, db_trades: List[Dict]
    ) -> List[WhaleTradeResponse]:
        """Convert DB trade records to Pydantic response objects."""
        return [
            WhaleTradeResponse(
                id=str(t["id"]),
                ticker=_trade_symbol(t),
                company_name=t.get("company_name") or "",
                action=t.get("action") or "BOUGHT",
                trade_type=t.get("trade_type") or "Increased",
                amount=_finite_float(t.get("amount")),
                amount_range=t.get("amount_range"),
                previous_allocation=_finite_float(t.get("previous_allocation")),
                new_allocation=_finite_float(t.get("new_allocation")),
                date=t.get("date") or "",
                disclosure_date=t.get("disclosure_date"),
            )
            for t in db_trades
        ]

    def _assemble_group_response(
        self,
        group_id: str,
        tg: Dict[str, Any],
        trades: List[WhaleTradeResponse],
        *,
        card: bool = False,
    ) -> WhaleTradeGroupResponse:
        """Build a WhaleTradeGroupResponse from a snapshot group dict OR a DB row.

        ``trades`` is every trade there is; ``card=True`` sends only the largest
        ``_TRADES_PER_PAGE`` of them, AFTER the range and dates were taken from all.

        Congressional groups get the honest summed STOCK Act range (``net_amount_range``)
        plus split transaction/disclosure dates. The range is, in order: the one on the
        group dict (snapshot path); the one in the group's own insight line (the stored row
        has no range column); the sum of the trades, only when none is missing — summing
        capped or doubled rows showed a different figure from the line beside it. A filing
        whose buys and sells balance has NO range. 13F groups leave all three ``None`` and
        keep the precise ``net_amount``.

        A politician's trades go out without weights: what a member holds is not disclosed, so
        "0.10% → 0.00%" was a guess from the trades we happen to have. 0.0 on both sides, never
        null: every version of the app hides the line then, and an old one cannot decode a null.
        Their type only tells a purchase from a sale, never "New" or "Closed", whatever is stored:
        older apps fill tabs of that name from it, and what a member held before is not known.
        """
        # `or`-form: `net_action` is NOT NULL in the schema today, but this method also
        # receives untyped SNAPSHOT dicts where it can genuinely be absent or null, and
        # `.get(k, default)` does not defend against a present null.
        net_action = tg.get("net_action") or "BOUGHT"
        disclosure_date = tg.get("disclosure_date")
        transaction_date = tg.get("transaction_date")
        trade_count = int(_finite_float(tg.get("trade_count")))
        balanced = (
            tg.get("net_amount") is not None
            and abs(_finite_float(tg.get("net_amount"))) < 0.01
        )
        net_amount_range = None if balanced else (
            tg.get("net_amount_range")
            or congress_range_from_insights(tg.get("insights"), net_action)
        )
        if net_amount_range and not disclosure_date:
            # Only a politician's group has a disclosed range, and its `date` IS the
            # disclosure date — known even when no trade row carries one.
            disclosure_date = tg.get("date") or None

        # Congress trades carry a STOCK Act bucket string; 13F trades do not.
        if any(t.amount_range for t in trades):
            if not disclosure_date:
                disclosure_date = max(
                    (t.disclosure_date or "" for t in trades), default=""
                ) or None
            if not transaction_date:
                transaction_date = max(
                    (t.date or "" for t in trades), default=""
                ) or None
            if not net_amount_range and not balanced and len(trades) >= trade_count:
                bounds = [
                    parse_congress_amount_bounds(t.amount_range)
                    for t in trades
                    if t.action == net_action and t.amount_range
                ]
                if bounds:
                    low, high = sum_amount_bounds(bounds)
                    if low > 0 or (high is not None and high > 0):
                        net_amount_range = format_amount_range(low, high)

        if _is_politician_filing(tg, trades):
            insights = without_name_lines(tg.get("insights"))
            for t in trades:
                t.previous_allocation = t.new_allocation = 0.0
                t.trade_type = "Increased" if t.action == "BOUGHT" else "Decreased"
        else:
            insights = complete_name_lines(tg.get("insights"), trades, trade_count)

        return WhaleTradeGroupResponse(
            id=group_id,
            date=tg.get("date") or "",
            trade_count=trade_count,
            net_action=net_action,
            net_amount=_finite_float(tg.get("net_amount")),
            net_amount_range=net_amount_range,
            disclosure_date=disclosure_date,
            transaction_date=transaction_date,
            summary=tg.get("summary"),
            insights=insights,
            trades=_largest_trades(trades) if card else trades,
        )

    # ── Sync to Denormalized Tables ──────────────────────────────────

    async def _compute_ticker_cagr(self, ticker: str) -> AnnualReturn:
        """FMP I/O only — the annualization itself lives in `_whale_common`.

        This is the associated public vehicle's SHARE PRICE since inception
        (BRK-A, PSH.L, ARKK, IEP, MKL), not a 13F figure. The caller labels it
        with the ticker so the screen never implies it describes the 13F sleeve
        in the tile beside it.
        """
        try:
            price_change = await self.fmp.get_stock_price_change(ticker)
            max_return = (price_change or {}).get("max")

            profiles = await self.fmp.get_company_profiles_batch([ticker])
            ipo_date_str = (profiles[0].get("ipoDate") if profiles else None)
            if not ipo_date_str:
                return AnnualReturn(None, None, "", RETURN_UNAVAILABLE)

            # `.replace(tzinfo=utc)`: strptime yields a NAIVE datetime, and subtracting
            # it from an aware `now` raises TypeError — which the broad `except` below
            # would swallow into "return data unavailable" for every proxy-ticker whale.
            ipo_date = datetime.strptime(ipo_date_str, "%Y-%m-%d").replace(
                tzinfo=timezone.utc
            )
            years = (datetime.now(timezone.utc) - ipo_date).days / 365.25
            if years < 1:
                # Less than a full year of trading — annualizing it would
                # extrapolate a partial year into a "per year" claim.
                return AnnualReturn(None, None, "", RETURN_INSUFFICIENT)

            return compute_ticker_cagr(max_return, years)
        except Exception as e:
            logger.warning("Ticker CAGR failed for %s: %s", ticker, e)
            return AnnualReturn(None, None, "", RETURN_UNAVAILABLE)

    async def _compute_best_annual_return(
        self,
        whale: Dict,
        perf_list: List[Dict],
    ) -> AnnualReturn:
        """Tiered annual return: associated-ticker CAGR → 13F CAGR → none.

        Returns an `AnnualReturn` rather than a bare float so the caller can
        tell "no usable history" (which may clear a stored value) apart from
        "could not read" (which must not), and so the window travels with the
        number instead of being discarded.
        """
        ticker = whale.get("associated_ticker")
        if ticker:
            result = await self._compute_ticker_cagr(ticker)
            if result.is_ok:
                return result

        return await annual_return_13f(
            whale.get("cik"), perf_list, self.fmp.get_institutional_performance)

    @staticmethod
    def _compute_avg_annual_return(perf_list: List[Dict]) -> AnnualReturn:
        """Delegate to the shared helper — see `_whale_common.compute_13f_cagr`.

        Kept as a named method because the call sites read better with it, but
        it must stay a one-liner: this function having its OWN copy of the
        formula is precisely how it drifted from `hydrate_whales` (different
        outlier floor, different caption) in the first place.
        """
        return compute_13f_cagr(perf_list)


    @staticmethod
    def _stat_disclosure(
        whale: Dict[str, Any], snapshot: Optional[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Both stat tiles' values AND whether they can be believed.

        A static method rather than inline arithmetic because the old inline
        version — two `or 0` coercions — was untestable without Supabase, and it
        hid a real defect: a NULL `ytd_return` became `0.0`, which iOS rendered
        as a confident GREEN "+0.0%". "We have no data" and "this whale was
        flat" were the same pixels.

        ⚠️ `is None`, NOT falsy. A genuine 0.0% year is real data and must stay
        `ok`; `or 0` cannot tell it apart from a missing column.

        `ytd_return` / `portfolio_value` still go out as plain numbers even when
        unbelievable, and that is deliberate: the shipped iOS DTO declares them
        non-Optional `Double`, so a JSON null would fail the WHOLE profile
        decode on every installed build. The sibling `*_status` fields carry the
        truth for clients new enough to read them.
        """
        raw_value = (snapshot or {}).get("total_value")
        if raw_value is None:
            raw_value = whale.get("portfolio_value")
        # `_finite_float`, not bare `float()`: `float("NaN")` SUCCEEDS, so a
        # `try/except (TypeError, ValueError)` never fires for it. Postgres `numeric`
        # accepts the value 'NaN' and the `portfolio_value >= 0` CHECK passes for it
        # (Postgres orders NaN above every numeric), so a NaN can genuinely be stored
        # and read back — and it 500s the whole profile at serialization time.
        portfolio_value = (
            _finite_float(raw_value) if raw_value is not None else 0.0
        )
        portfolio_status = (
            RETURN_OK if portfolio_value > 0 else RETURN_UNAVAILABLE
        )

        raw_return = whale.get("ytd_return")
        stored_status = (whale.get("return_status") or "").strip()
        if stored_status:
            return_status = stored_status
        else:
            # Row predates migration 127. Trust the legacy value if there is
            # one, so nothing blanks during the rollout window.
            return_status = RETURN_OK if raw_return is not None else RETURN_INSUFFICIENT
        # Same NaN reasoning as `portfolio_value` above. A sentinel is used rather
        # than a silent 0.0 so an unusable stored value degrades to the honest
        # "not enough history" tile instead of a confident flat "+0.0%".
        _coerced = (
            _finite_float(raw_return, default=_UNUSABLE_NUMBER)
            if raw_return is not None
            else 0.0
        )
        if _coerced is _UNUSABLE_NUMBER:
            ytd_return, return_status = 0.0, RETURN_INSUFFICIENT
        else:
            ytd_return = _coerced

        # A legacy row can be `ok` with no window; the client then omits the
        # "· N-yr" suffix rather than blanking an otherwise good number.
        window = whale.get("return_window_years")
        try:
            return_window_years = int(window) if window is not None else None
        except (TypeError, ValueError):
            return_window_years = None

        stored_label = (whale.get("return_label") or "").strip()
        return_label = (
            stored_label
            if return_status == RETURN_OK
            else unavailable_return_label(return_status)
        )

        return {
            "portfolio_value": portfolio_value,
            "portfolio_status": portfolio_status,
            "portfolio_as_of": filing_period_display(
                (snapshot or {}).get("filing_period") or ""
            )
            or None,
            # ⚠️ 13F ONLY. The congressional path writes `filing_date` as
            # `now.strftime("%Y-%m-%d")` at hydration time, so a retired member's profile
            # showed a "filing date" that advanced every month forever — a hydration
            # timestamp wearing a filing date's name. Same reasoning that already makes
            # `portfolio_as_of` return None for them: a politician files no 13F, so there
            # is no filing date to show.
            "filing_date": (
                (snapshot or {}).get("filing_date") or None
                if (whale.get("data_source") or "").strip().lower() == "13f"
                else None
            ),
            "ytd_return": ytd_return,
            "return_status": return_status,
            "return_window_years": return_window_years,
            "return_label": return_label,
        }

    async def _sync_to_whale_tables(
        self,
        whale_id: str,
        holdings: List[Dict],
        sectors: List[Dict],
        trade_groups: List[Dict],
        behavior: Dict,
        sentiment: str,
        total_value: float,
        perf_data: Any,
        whale: Optional[Dict] = None,
        *,
        prune_stale_trades: bool = False,
        clear_13f_group_date: Optional[str] = None,
        congress: Optional[Tuple[CongressBook, Optional[List[StoredFiling]]]] = None,
        filing_period: Optional[str] = None,
        raw_hash: Optional[str] = None,
        unchecked_tickers: Iterable[str] = (),
    ) -> None:
        """One writer per whale at a time (`whale_write_lock`, shared with the sweep): two
        delete-then-insert passes over the same holdings and sector rows collide or double.
        See `_sync_to_whale_tables_locked`.

        ``raw_hash`` is stamped on the ``filing_period`` snapshot only when everything landed.
        The nightly sweep skips a whale whose hash matches, so a hash beside half-written rows
        (a failed write, or a deploy in the middle) would never be repaired."""
        async with whale_write_lock(whale_id):
            ok = await self._sync_to_whale_tables_locked(
                whale_id, holdings, sectors, trade_groups, behavior, sentiment,
                total_value, perf_data, whale, prune_stale_trades=prune_stale_trades,
                clear_13f_group_date=clear_13f_group_date, congress=congress,
                unchecked_tickers=unchecked_tickers,
            )
            if not (ok and raw_hash and filing_period):
                return
            try:
                await sb_exec(
                    get_supabase().table("whale_filing_snapshots").update({"raw_hash": raw_hash})
                    .eq("whale_id", whale_id).eq("filing_period", filing_period)
                )
            except Exception as e:
                logger.warning(
                    "[sync] raw_hash not stamped for whale_id=%s period=%s — the next sweep "
                    "derives this whale again: %s: %s",
                    whale_id, filing_period, type(e).__name__, e,
                )

    async def _sync_to_whale_tables_locked(
        self,
        whale_id: str,
        holdings: List[Dict],
        sectors: List[Dict],
        trade_groups: List[Dict],
        behavior: Dict,
        sentiment: str,
        total_value: float,
        perf_data: Any,
        whale: Optional[Dict] = None,
        *,
        prune_stale_trades: bool = False,
        clear_13f_group_date: Optional[str] = None,
        congress: Optional[Tuple[CongressBook, Optional[List[StoredFiling]]]] = None,
        unchecked_tickers: Iterable[str] = (),
    ) -> bool:
        """Write aggregated data into the existing whale_* tables. True when every section
        landed.

        ``congress``: the politician's pinned book and the stored filings it was pinned to
        (None = unreadable, so the trade groups are left alone); their groups and trades go
        through `_whale_congress.plan_congress_sync` instead of the loop below.

        ``trade_groups`` is a list — one entry per 13F quarter or per
        congressional disclosure filing. Each is upserted keyed by
        ``(whale_id, date)`` so re-running hydration on unchanged upstream data
        does NOT accumulate duplicate rows (the old daily-``now``-stamp bug).

        ``prune_stale_trades`` (the 13F path only): after a group's upsert, delete its
        trades that this derivation no longer contains (`_prune_stale_13f_trades`). A 13F
        diff is ONE group per quarter holding the complete trade list. ``unchecked_tickers``
        keep theirs: their split lookup failed this time, or FMP served the position without
        a share count or a value.

        ``clear_13f_group_date`` (the 13F path only, when the quarter's derivation wrote NO
        group): the group stored for that date, its trades and the whale's active banner
        are removed (`_clear_13f_trade_group`) — delete only, nothing re-created.
        """
        sb = get_supabase()
        ok = True

        # Each denormalized write is isolated in its OWN try/except (mirroring
        # scripts/hydrate_whales.py). Previously all four shared one try, so a
        # single failing insert — e.g. a duplicate-ticker whale_holdings
        # UNIQUE(whale_id, ticker) violation, which fires AFTER the delete —
        # aborted the block and silently skipped the sector + trade-group syncs
        # that the activity feed, tracking alerts, home signals, and trade-group
        # detail all read from. Now one failure degrades only its own section.

        # 1. Update whale record (portfolio value + tiered annual return)
        try:
            whale_update: Dict[str, Any] = {
                "portfolio_value": total_value,
                "behavior_summary": behavior,
                "sentiment_summary": sentiment,
            }

            # Annual return. ONE branch, not a fork on `associated_ticker` —
            # the fork is why two different captions existed for the same
            # computation inside a single file (see `return_label_for`).
            # `_compute_best_annual_return` already tiers, and that helper is
            # the only thing allowed to name the result.
            perf_list = perf_data if isinstance(perf_data, list) else []
            result = await self._compute_best_annual_return(whale or {}, perf_list)

            # WRITE THE JUDGEMENT, INCLUDING A NEGATIVE ONE. The old code wrote
            # `if ret_val is not None`, so a bogus value — e.g. one the deleted
            # 1-year fallback produced — could never be cleared: recomputing it
            # as None simply skipped the write and left the bad number in place
            # forever. Now anything except an upstream MISS overwrites.
            #
            # `unavailable` is the one status that must not: it means we could
            # not read FMP, and an outage must never blank a good stored value.
            if result.status == RETURN_UNAVAILABLE and thirteen_f_predecessor(
                    (whale or {}).get("cik")):
                ok = False             # the old filer's record is still to be read: not finished
            if result.status != RETURN_UNAVAILABLE:
                whale_update["ytd_return"] = result.value
                whale_update["return_source"] = result.source
                whale_update["return_window_years"] = result.window_years
                whale_update["return_status"] = result.status
                whale_update["return_label"] = (
                    return_label_for(
                        result.source, (whale or {}).get("associated_ticker")
                    )
                    if result.is_ok
                    # Sent so ALREADY-SHIPPED clients, which render this string
                    # verbatim under a green "+0.0%" and cannot be taught the
                    # em-dash, at least stop captioning that zero as a CAGR.
                    else unavailable_return_label(result.status)
                )
            (await sb_exec(sb.table("whales").update(whale_update).eq("id", whale_id)))
        except Exception as e:
            ok = False
            logger.error(
                "[sync] whale record update failed for %s: %s: %s",
                whale_id, type(e).__name__, e, exc_info=True,
            )

        # 2. Replace holdings — DELETE + INSERT as ONE REPLAYABLE UNIT.
        #
        # The comment below said "a partial failure must replay from the DELETE" and
        # nothing replayed: the error was logged and the function moved on with the rows
        # already gone, leaving the whale with ZERO holdings until the next nightly
        # hydration. This runs on the LIVE profile-build path (reachable from
        # `GET /whales/{id}/profile` on a Tier-2 miss, and from `?force_refresh=true`,
        # which has already deleted the profile cache by then), so a transient Supabase
        # blip emptied a whale's holdings on a user-facing request. `retry_idempotent_async`
        # re-runs the WHOLE block including its leading DELETE, which is why the rows are
        # rebuilt inside the callable rather than captured outside it.
        holding_rows = [
            {
                "whale_id": whale_id,
                "ticker": h["ticker"],
                "company_name": h.get("company_name", h["ticker"]),
                "logo_url": h.get("logo_url"),
                "allocation": h.get("allocation", 0),
                "change_percent": h.get("change_percent", 0),
            }
            for h in holdings[:30]
        ]

        def _replace_holdings() -> None:
            # ONE insert for all 30 rows. Re-running from the DELETE never resumes
            # mid-loop, so it cannot collide with `whale_holdings_whale_id_ticker_key`.
            sb.table("whale_holdings").delete().eq("whale_id", whale_id).execute()
            if holding_rows:
                sb.table("whale_holdings").insert(holding_rows).execute()

        try:
            await retry_idempotent_async(
                _replace_holdings,
                what=f"whale_holdings replace whale={whale_id}",
                logger=logger,
            )
        except Exception as e:
            ok = False
            logger.error(
                "[sync] holdings sync failed for %s after retries (%s: %s) — the whale "
                "may now have ZERO holdings until the next hydration",
                whale_id, type(e).__name__, e, exc_info=True,
            )

        # 3. Replace sector allocations — same replayable shape as step 2.
        sector_rows = [
            {
                "whale_id": whale_id,
                "sector": sec["name"],
                "allocation": sec["allocation"],
            }
            for sec in sectors
        ]

        def _replace_sectors() -> None:
            sb.table("whale_sector_allocations").delete().eq("whale_id", whale_id).execute()
            if sector_rows:
                sb.table("whale_sector_allocations").insert(sector_rows).execute()

        try:
            await retry_idempotent_async(
                _replace_sectors,
                what=f"whale_sector_allocations replace whale={whale_id}",
                logger=logger,
            )
        except Exception as e:
            ok = False
            logger.error(
                "[sync] sector sync failed for %s after retries (%s: %s) — the whale's "
                "sector breakdown may now be EMPTY until the next hydration",
                whale_id, type(e).__name__, e, exc_info=True,
            )

        # 4. Insert trade groups + trades (one row per filing, deduped by date).
        # The SELECT-then-INSERT is best-effort; the UNIQUE(whale_id, date)
        # index (migration 077) is the authoritative guard. A concurrent
        # writer that wins the race raises a unique violation here — we treat
        # that as "already inserted" and skip its children (they belong to
        # the other writer's group row), so no duplicate rows are created.
        # Each group is isolated so one bad filing doesn't skip the others.
        if congress is not None:
            book, stored = congress
            try:
                if stored is None:
                    raise RuntimeError("stored trades were unreadable")
                def _sync_filings() -> Any:
                    # Read again under the lock: the sweep may have stored this filing, on
                    # another date, since the book was pinned.
                    current = read_stored_filings(sb, whale_id)
                    plan = plan_congress_sync(pin_to_stored_dates(book, current), current)
                    return apply_congress_sync(sb, whale_id, plan, _whale_trade_row)

                done = await asyncio.to_thread(_sync_filings)
                logger.info(
                    "[sync] politician trades whale_id=%s: %d group(s), %d trade row(s) "
                    "written; %d stale trade(s), %d stale group(s) removed",
                    whale_id, done["groups"], done["trades"],
                    done["deleted_trades"], done["deleted_groups"],
                )
            except Exception as e:
                ok = False
                logger.warning(
                    "[sync] politician trades failed for whale_id=%s: %s: %s",
                    whale_id, type(e).__name__, e,
                )
            trade_groups = []
        for trade_group in trade_groups or []:
            if not trade_group or not trade_group.get("date"):
                continue
            try:
                # UPSERT against `uq_whale_trade_groups_whale_date` (migration 077),
                # matching `hydrate_whales._persist`. The old select-then-insert was
                # check-then-act: a concurrent writer winning the race made this one
                # `continue` AFTER its group row existed, stranding that filing's trades
                # under nobody. It also cost an extra round-trip per group.
                tg_result = (await sb_exec(
                                sb.table("whale_trade_groups").upsert({
                                "whale_id": whale_id,
                                "date": trade_group["date"],
                                "trade_count": trade_group["trade_count"],
                                "net_action": trade_group["net_action"],
                                "net_amount": trade_group["net_amount"],
                                "summary": trade_group.get("summary"),
                                "insights": trade_group.get("insights", []),
                                }, on_conflict="whale_id,date")
                            ))

                if tg_result.data:
                    tg_id = tg_result.data[0]["id"]
                else:
                    # Some PostgREST configs return no representation for an upsert that
                    # changed nothing. Read the id back rather than `continue`-ing —
                    # that is exactly how trades used to be stranded.
                    lookup = (
                        (await sb_exec(
                            sb.table("whale_trade_groups")
                            .select("id")
                            .eq("whale_id", whale_id)
                            .eq("date", trade_group["date"])
                            .limit(1)
                        ))
                    )
                    if not lookup.data:
                        logger.warning(
                            "[sync] Trade group upsert returned no id for whale=%s "
                            "date=%s — skipping its trades this run",
                            whale_id, trade_group["date"],
                        )
                        continue
                    tg_id = lookup.data[0]["id"]
                # ONE write for up to 50 trades. This loop was the single largest
                # contributor to a cold build: 50 sequential blocking round-trips PER
                # trade group, each one also stalling the shared event loop.
                trade_rows = [
                    _whale_trade_row(whale_id, tg_id, trade)
                    for trade in trade_group.get("trades", [])[:50]
                ]
                if trade_rows:
                    (await asyncio.to_thread(_bulk_write_trades, sb, trade_rows))
                    if prune_stale_trades:
                        try:
                            pruned = await asyncio.to_thread(
                                _prune_stale_13f_trades, sb, tg_id, trade_rows,
                                unchecked_tickers,
                            )
                            if pruned:
                                logger.info(
                                    "[sync] pruned %d stale 13F trade(s) whale_id=%s date=%s",
                                    pruned, whale_id, trade_group["date"],
                                )
                        except Exception as prune_err:
                            ok = False
                            # Non-fatal: the upsert above already landed, so the group
                            # is complete; only rows this derivation dropped survive, and
                            # the Home card skips a contradictory BOUGHT/SOLD pair.
                            logger.warning(
                                "[sync] stale 13F trade prune failed whale_id=%s date=%s: "
                                "%s: %s — rows the new derivation dropped stay until the "
                                "next one", whale_id, trade_group["date"],
                                type(prune_err).__name__, prune_err,
                            )
            except Exception as tg_err:
                ok = False
                logger.warning(
                    "whale_trade_group sync skipped (likely concurrent "
                    "duplicate) whale_id=%s date=%s: %s: %s",
                    whale_id, trade_group.get("date"),
                    type(tg_err).__name__, tg_err,
                )
                continue

        # 5. A 13F quarter with no trade group keeps none (see `_clear_13f_trade_group`).
        if clear_13f_group_date:
            try:
                cleared, cleared_trades = await asyncio.to_thread(
                    _clear_13f_trade_group, sb, whale_id, clear_13f_group_date
                )
                if cleared:
                    logger.info(
                        "[sync] removed %d stale 13F trade group(s) and %d trade(s) "
                        "whale_id=%s date=%s — this quarter has no trades",
                        cleared, cleared_trades, whale_id, clear_13f_group_date,
                    )
            except Exception as clear_err:
                ok = False
                # Non-fatal, like the prune: the snapshot already landed; the hash is reset
                # so the next sweep derives this quarter again.
                logger.warning(
                    "[sync] stale 13F trade group clear failed whale_id=%s date=%s: %s: %s "
                    "— its rows stay until the next derivation",
                    whale_id, clear_13f_group_date, type(clear_err).__name__, clear_err,
                )
        return ok


# ── Module-Level Helpers ─────────────────────────────────────────────


# The roster chip for a filer marked inactive BY HAND whose filings still look current.
# Short by contract: `activity_label` is rendered in a capsule badge, not a paragraph.
_CURATED_INACTIVE_LABEL = "Inactive"


def _activity_for(row: Dict[str, Any]) -> Activity:
    """Classify one `whales` row. Curated status wins over the derived one."""
    derived = compute_activity(
        data_source=row.get("data_source"),
        last_filing_period=row.get("last_filing_period"),
        last_activity_date=row.get("last_activity_date"),
    )
    # A human-written note is a STATED reason; the derived label is an inferred one.
    # "Nancy Pelosi retired" can never be derived — she still shows recent trades — so
    # when somebody has written it down, the STATUS it implies wins.
    #
    # ⚠️ The note itself must NOT become `label`. `label` is the roster CHIP
    # (`WhaleResponse.activity_label`, documented as e.g. "Last filed Q3 2025") and iOS
    # renders it in a `TintedTagBadge` capsule. A curated note is PROSE — Burry's is 172
    # characters — and it wrapped that capsule into a near-square block, which `Capsule()`
    # then drew as a CIRCLE with the sentence clipped inside it. Captured on device.
    #
    # The prose already has its own channel: `WhaleProfileResponse.lifecycle_note`, which
    # the profile prefers verbatim (iOS `activityNotice`) and renders in the multi-line
    # `WhaleActivityNotice`. Nothing is lost here — only the chip stays a chip.
    status = str(row.get("lifecycle_status") or "").strip().lower()
    if status and status != "active":
        # `derived.label` is "" when the filer is still on cadence, which is exactly the
        # curated-retirement case (Pelosi keeps filing). An empty label makes the client
        # render NO chip at all — iOS requires both `activityStatus` and `activityLabel` to
        # be non-empty — so the disclosure would silently vanish. Hence the short fallback.
        return Activity(
            status="inactive",
            label=derived.label or _CURATED_INACTIVE_LABEL,
            as_of=derived.as_of,
        )
    return derived


def _activity_fields(row: Dict[str, Any]) -> Dict[str, str]:
    """The two roster-facing activity keys for a `whales` row.

    Returns `""` for both when the filer is current, so an active whale carries no chip
    and the client needs no knowledge of the status vocabulary to stay quiet.
    """
    a = _activity_for(row)
    if not a.needs_disclosure:
        return {"activity_status": ACTIVITY_UNKNOWN, "activity_label": ""}
    return {"activity_status": a.status, "activity_label": a.label}


def _recent_trade_counts(
    whales: List[Dict[str, Any]], groups: List[Dict[str, Any]], *, now: datetime
) -> Dict[str, int]:
    """``whale_id → recent_trade_count`` for the roster.

    ``whale_trade_groups.date`` means two things. For a politician it is the DISCLOSURE date,
    so the count sums the last ``_CONGRESS_COUNT_DAYS`` days. For a 13F filer it is the
    QUARTER END the filing describes, and the filing arrives about 45 days later: the same
    90-day window read "0 trades" for every fund from day 91 of a quarter until the next
    filings landed, six weeks out of every thirteen. So a 13F filer counts the ONE group of
    the latest quarter it filed, while it is current or one quarter late; a filer that has
    stopped reads 0, and so does a latest quarter with no trade group (nothing to compare it
    with). Two quarters are never summed."""
    by_whale: Dict[str, List[Tuple[str, int]]] = {}
    for g in groups:
        wid, day = str(g.get("whale_id") or ""), iso_day(g.get("date"))
        if wid and day is not None:
            count = int(_finite_float(g.get("trade_count")))
            by_whale.setdefault(wid, []).append((day.isoformat(), max(count, 0)))

    cutoff = (now - timedelta(days=_CONGRESS_COUNT_DAYS)).strftime("%Y-%m-%d")
    out: Dict[str, int] = {}
    for w in whales:
        wid = str(w.get("id") or "")
        rows = by_whale.get(wid)
        if not rows:
            continue
        if not _is_13f_source(w.get("data_source")):
            out[wid] = sum(n for day, n in rows if day >= cutoff)
            continue
        activity = compute_activity(
            data_source=w.get("data_source"),
            last_filing_period=w.get("last_filing_period"),
            last_activity_date=w.get("last_activity_date"),
            now=now,
        )
        if activity.status not in (ACTIVITY_CURRENT, ACTIVITY_LATE):
            continue
        day, count = max(rows)
        filed = str(w.get("last_filing_period") or "").strip()
        if filed > _quarter_label(day):
            continue
        out[wid] = count
    return out


def _is_13f_source(data_source: Any) -> bool:
    return str(data_source or "").strip().lower() == DATA_SOURCE_13F


def _quarter_label(day: str) -> str:
    """``"2026-09-30"`` → ``"2026-Q3"``, read from the month (the hydrators' fallback quarter
    ends 03-30 / 12-30 land in the right quarter)."""
    return f"{day[:4]}-Q{(int(day[5:7]) - 1) // 3 + 1}"


def _public_date(group_date: Any, *, is_13f: bool, today: str) -> str:
    """The day a trade group became public, for ordering only (``""`` when unreadable).

    A politician's group is dated by its disclosure. A 13F group is dated by its QUARTER END,
    so sorting the feed on that date put a fund's filing, on the day it arrived, under six
    weeks of older disclosures. No filing date is stored, so the due date stands in for it,
    never later than today. One quarter gets one date, which keeps its section in one piece."""
    day = iso_day(group_date)
    if day is None:
        return ""
    if not is_13f:
        return day.isoformat()
    quarter_end = date.fromisoformat(_quarter_end_date(day.year, (day.month - 1) // 3 + 1))
    return min((quarter_end + timedelta(days=_13F_DUE_DAYS)).isoformat(), today)


def _invalidate_follow_caches(user_id: str, whale_id: str) -> None:
    """Drop only the cache entries a follow toggle actually invalidates.

    This used to be three unconditional ``.clear()`` calls, so ONE user tapping Follow
    wiped every other user's roster, activity feed and whale profile. On a busy instance
    that made the 1-hour profile cache effectively inoperative and pushed the load onto
    the expensive Tier-3 FMP rebuild.

    What each cache actually depends on:
      • ``_whale_activity_cache`` — keyed ``activity:{user_id}:{tier}``. Only THIS user's
        entries change. Dropped across every tier key, because the caller's tier is not
        known here and there are only a handful.
      • ``_whale_list_cache`` — keyed ``whales:{category}:{user_id}``. Only THIS user's
        entries carry the changed ``is_following``. Other users' rosters hold a
        ``followers_count`` that is now off by one; that is a soft counter with a 5-minute
        TTL, and staleness there is worth far less than a global stampede.
      • ``_whale_profile_cache`` — deliberately NOT dropped. Profiles are built
        follow-state-free and the per-user ``is_following`` is overlaid on read
        (``_overlay_follow_state``), and the shape carries no follower count. Clearing it
        on a follow was pure waste.
    """
    global _whale_activity_generation
    _whale_activity_generation += 1      # a feed being built right now has the old follows
    for key in [k for k in _whale_activity_cache if k.startswith(f"activity:{user_id}:")]:
        _whale_activity_cache.pop(key, None)
    for key in [k for k in _whale_list_cache if k.endswith(f":{user_id}")]:
        _whale_list_cache.pop(key, None)


def _snapshot_group_id(whale_id: str, filing_date: Any) -> str:
    """A stable, reproducible id for a trade group that exists only in the snapshot.

    Deterministic (uuid5 over whale + filing date) so the same group keeps the same id
    across requests and across processes. A random id per request re-keyed the iOS
    `Identifiable` list on every profile refresh.
    """
    return str(uuid.uuid5(_SNAPSHOT_GROUP_NS, f"{whale_id}:{filing_date or ''}"))


def _normalize_sector_exposure(
    sectors: List[WhaleSectorAllocationResponse], other_pct: float
) -> List[WhaleSectorAllocationResponse]:
    """Make the sector donut sum to 100% — honestly, in whichever direction it is off.

    ⚠️ These percentages were previously passed through untouched, and 20 of the 54
    whales in production rendered a pie chart that did not sum to 100: from 47.7%
    (Ray Dalio) to 123.4%. Seth Klarman's read 115.4%. A donut whose slices exceed the
    circle is not a rounding artefact, it is a wrong statement about a portfolio.

    Two DIFFERENT causes, so two different corrections:

    * **Over 100%** — the upstream industry weights are over-counted (a filer's holdings
      can be attributed to more than one industry line). Relative shape is still
      meaningful, so scale proportionally. Scaling is the only correction that does not
      invent or destroy a preference between sectors.

    * **Under 100%** — the breakdown genuinely does not cover the whole book: it is
      capped at 11 named sectors and any position FMP could not classify simply is not
      there. The remainder is REAL and unclassified, so it goes into "Other". Scaling up
      to 100 here would be a lie — it would claim coverage that was never reported.

    `other_pct` arrives separately because the caller has already rolled sub-0.5% slices
    and any explicit "Other" row into it.
    """
    named_total = sum(s.percentage for s in sectors)
    total = named_total + max(0.0, other_pct)
    if total <= 0:
        return []

    out = list(sectors)
    if total > 100.0 + _SECTOR_SUM_TOLERANCE:
        # Over-counted: scale everything, "Other" included, back onto the circle.
        scale = 100.0 / total
        out = [
            s.model_copy(update={"percentage": round(s.percentage * scale, 1)})
            for s in out
        ]
        other_pct = other_pct * scale
    elif total < 100.0 - _SECTOR_SUM_TOLERANCE:
        # Under-reported: the shortfall is unclassified book, not empty space.
        other_pct += 100.0 - total

    if other_pct > 0:
        out.append(
            WhaleSectorAllocationResponse(
                id=str(uuid.uuid4()),
                name="Other",
                percentage=round(other_pct, 1),
                color_hex=SECTOR_COLORS.get("Other", DEFAULT_SECTOR_COLOR),
            )
        )
    return out


# One lock per whale while anyone holds or waits for it (a WeakValueDictionary, so an idle
# whale costs nothing and no lock outlives the event loop that used it).
_whale_write_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


@contextlib.asynccontextmanager
async def whale_write_lock(whale_id: str):
    """Serialise the writers of one whale's denormalised rows within this process."""
    lock = _whale_write_locks.get(whale_id)
    if lock is None:
        lock = asyncio.Lock()
        _whale_write_locks[whale_id] = lock
    async with lock:
        yield


def _whale_trade_row(whale_id: str, trade_group_id: str, trade: Dict[str, Any]) -> Dict[str, Any]:
    """One `whale_trades` payload. Never carries `created_at`, the push cursor."""
    return {
        "whale_id": whale_id,
        "trade_group_id": trade_group_id,
        "ticker": trade["ticker"],
        "company_name": trade.get("company_name", trade["ticker"]),
        "action": trade["action"],
        "trade_type": trade["trade_type"],
        "amount": trade["amount"],
        # STOCK Act range + disclosure date (None for 13F).
        "amount_range": trade.get("amount_range"),
        "disclosure_date": trade.get("disclosure_date"),
        "previous_allocation": trade.get("previous_allocation"),
        "new_allocation": trade.get("new_allocation"),
        "date": trade.get("date", ""),
    }


def _trade_key(row: Dict[str, Any]) -> Tuple[str, str, str]:
    """The `whale_trades` upsert conflict key minus the group: (ticker, action, date)."""
    return (str(row.get("ticker") or ""), str(row.get("action") or ""), str(row.get("date") or ""))


async def stored_13f_card_names(
    sb, whale_id: str, date: str, tickers: Iterable[str], *, log_ctx: str = "",
) -> Optional[bool]:
    """Whether this whale's stored 13F card of ``date`` holds a trade in one of ``tickers``;
    ``None`` when that could not be read."""
    def _read() -> List[Dict[str, Any]]:
        groups = (
            sb.table("whale_trade_groups").select("id")
            .eq("whale_id", whale_id).eq("date", date).limit(1).execute()
        ).data or []
        if not groups:
            return []
        return (
            sb.table("whale_trades").select("ticker").eq("trade_group_id", groups[0]["id"]).execute()
        ).data or []

    try:
        rows = await asyncio.to_thread(_read)
    except Exception as e:
        logger.warning(
            "13F (%s): could not read whether the stored card of %s names a position FMP did not "
            "serve whole: %s: %s — the card is left", log_ctx, date, type(e).__name__, e)
        return None
    named = {str(r.get("ticker") or "") for r in rows}.intersection(tickers)
    if named:
        logger.warning(
            "13F (%s): the stored card of %s is left as it is — it holds a trade in %s, which FMP "
            "now serves without a share count or a value", log_ctx, date, ", ".join(sorted(named)[:10]))
    return bool(named)


def _prune_stale_13f_trades(
    sb, trade_group_id: str, rows: List[Dict[str, Any]], unchecked: Iterable[str] = (),
) -> int:
    """Delete the 13F group's trades that the derivation just written no longer contains.

    The writers UPSERT on `(trade_group_id, ticker, action, date)` and never deleted, so a
    re-derivation of a quarter (a 13F-HR/A, a degraded retry, a diff fix) left every trade
    it no longer produced in place — including a BOUGHT next to the new SOLD for the same
    stock. Runs AFTER the upsert: a failure between the two leaves stale rows, never a hole.

    Deliberately NOT delete-then-insert: a row whose key survives is updated in place by the
    upsert and kept here, so its `id` and `created_at` stay — `smart_money_sender` reads
    `whale_trades` by `created_at > cursor`, and re-created rows would re-notify every
    follower of a quarter it already announced. Returns how many rows were deleted; raises
    on a Supabase error (the caller decides how loud that is). 13F groups ONLY — see
    `_sync_to_whale_tables(prune_stale_trades=...)`.

    ``unchecked``: tickers this derivation withheld because their split lookup FAILED, or
    because FMP served the position without a share count or a value. Their
    stored trades stay: deleted on a bad night, they came back on the next good one as new
    rows, and were announced again.
    """
    if not trade_group_id:
        return 0
    keep, unchecked = {_trade_key(r) for r in rows}, set(unchecked)
    existing = fetch_all_rows(
        lambda: sb.table("whale_trades")
        .select("id, ticker, action, date")
        .eq("trade_group_id", trade_group_id),
        order_by="id",
        what=f"stale 13F trades of group {trade_group_id}",
    )
    stale = [
        e["id"] for e in existing
        if e.get("id") and _trade_key(e) not in keep and e.get("ticker") not in unchecked
    ]
    for i in range(0, len(stale), 100):
        sb.table("whale_trades").delete().in_("id", stale[i:i + 100]).execute()
    return len(stale)


def _clear_13f_trade_group(sb, whale_id: str, date: str) -> Tuple[int, int]:
    """Remove the 13F trade group stored for ``(whale_id, date)``: its trades, then the group
    row, then the whale's active "Large whale move" banner. Returns ``(groups, trades)``
    deleted.

    For a 13F quarter whose derivation produced NO trade group — no adjacent previous
    quarter on file (`_whale_common.select_13f_comparison`), or no change worth a row —
    whatever group is stored for it came from an older derivation (before 2026-10-09, one
    diffed across a gap: six months of changes booked as one quarter) and would keep feeding
    the profile cards, the activity feed and the Home card's adds. DELETE only: nothing is
    re-created, so no `created_at` moves and `smart_money_sender` cannot re-announce.
    Trades first, so a failure in between leaves an empty group (cleared again on the next
    derivation), never orphaned trades. The banner — written only by
    `hydrate_whales._maybe_generate_alert`, one active per whale, about the latest group —
    goes with the group it described. 13F ONLY: two congressional disclosures share a
    `(whale_id, date)` group. Raises on a Supabase error (the caller decides how loud).
    """
    if not whale_id or not date:
        return 0, 0
    rows = (
        sb.table("whale_trade_groups")
        .select("id")
        .eq("whale_id", whale_id)
        .eq("date", date)
        .execute()
    ).data or []
    groups = trades = 0
    for row in rows:
        group_id = row.get("id") if isinstance(row, dict) else None
        if not group_id:
            continue
        trades += _prune_stale_13f_trades(sb, str(group_id), [])   # keep nothing
        sb.table("whale_trade_groups").delete().eq("id", group_id).eq("whale_id", whale_id).execute()
        groups += 1
    if groups:
        sb.table("whale_alerts").update({"is_active": False}).eq(
            "whale_id", whale_id
        ).eq("is_active", True).execute()
    return groups, trades


def _bulk_write_trades(sb, rows: List[Dict[str, Any]]) -> None:
    """Write trades in ONE statement, repairing rather than duplicating on a replay.

    Upserts against `uq_whale_trades_group_ticker_action_date` (migration 143) so a
    partial replay tops the group up instead of duplicating it. If that index is not
    present yet PostgREST answers 42P10, and we fall back to a plain bulk insert — the
    same tolerance `hydrate_whales._upsert_trades` carries, so the two writers behave
    identically and deploy order does not matter.
    """
    if not rows:
        return
    # ⚠️ DEDUPE ON THE CONFLICT KEY FIRST — see the long note in
    # `hydrate_whales._upsert_trades`.
    #
    # Postgres refuses a multi-row `ON CONFLICT DO UPDATE` whose payload touches the same
    # row twice (SQLSTATE 21000). A single congressional filing routinely discloses the
    # same symbol/direction/transaction-date more than once — spouse + self, two amount
    # buckets, or an FMP page overlap; measured at 16-45% of live filings.
    #
    # This is the LIVE profile-build path, and the fallback below is a BULK insert that
    # cannot degrade per-row, so without this a duplicate strands a whole filing's trades
    # while its group row still advertises `trade_count = N`.
    #
    # Last-wins, exactly what the per-row upsert this replaced produced.
    deduped: Dict[tuple, Dict[str, Any]] = {}
    for r in rows:
        deduped[
            (r.get("trade_group_id"), r.get("ticker"), r.get("action"), r.get("date"))
        ] = r
    rows = list(deduped.values())
    try:
        sb.table("whale_trades").upsert(
            rows, on_conflict="trade_group_id,ticker,action,date"
        ).execute()
    except Exception as e:
        msg = str(e).lower()
        if "42p10" in msg or "no unique or exclusion constraint" in msg:
            # Same wording rule as the hydrator twin: 42P10 also fires when the index
            # EXISTS but is PARTIAL, so never assert that the migration is unapplied.
            logger.warning(
                "whale_trades upsert could not infer a conflict target (42P10) — index "
                "missing, or present but PARTIAL. Falling back to insert for %d trade(s)",
                len(rows),
            )
            sb.table("whale_trades").insert(rows).execute()
        else:
            raise


# Distinct-whale concurrency cap.
#
# ⚠️ MEASURED TO BE INERT FOR LOOP-BLOCKING, and kept only as a guard against a future
# caller that DOES await inside the critical section. The snapshot-served build path has
# no genuine suspension point — its only `await` is on a coroutine that never yields, and
# every Supabase call under it is synchronous — so this semaphore is acquired and
# released within a single task step and never suspends. A heartbeat measurement showed
# an identical 18.2s contiguous stall at concurrency 1, 3 and 56.
#
# What actually bounds the stall is the pre-warmer running whales SEQUENTIALLY with an
# explicit `await asyncio.sleep(0)` between them (see `_run_whale_profile_pre_warmer`).
# Do not "simplify" that back into an asyncio.gather.
#
# Mirrors `ticker_data_cache._WARM_SEMAPHORE`; lazily built so it binds to the running loop.
_WHALE_WARM_SEMAPHORE: Optional["asyncio.Semaphore"] = None


def _get_whale_warm_semaphore() -> "asyncio.Semaphore":
    global _WHALE_WARM_SEMAPHORE
    if _WHALE_WARM_SEMAPHORE is None:
        from app.config import settings
        _WHALE_WARM_SEMAPHORE = asyncio.Semaphore(
            max(1, getattr(settings, "WHALE_PREWARM_CONCURRENCY", 3))
        )
    return _WHALE_WARM_SEMAPHORE


async def warm_whale_profile(whale_id: str) -> None:
    """Best-effort warm of `whale_profile_cache` for one whale. NEVER raises.

    Modelled on `ticker_data_cache.warm_ticker_collection`, and deliberately keeps its
    three load-bearing properties:

      1. **Freshness pre-check BEFORE taking a slot**, so steady state costs nothing.
      2. **Bounded across distinct whales** by `_WHALE_WARM_SEMAPHORE`.
      3. **Never raises** — a failed warm just means the next real request rebuilds.
         A lifespan task that dies takes the warmer with it for the process lifetime.

    Built with `user_id=None` so the cached artifact is follow-state-free, exactly as the
    request path caches it; each caller overlays its own follow state on read.
    """
    try:
        if not whale_id:
            return
        mem_key = f"profile:{whale_id}"
        if _cache_get(_whale_profile_cache, mem_key, WHALE_PROFILE_CACHE_TTL) is not None:
            return

        async with _get_whale_warm_semaphore():
            svc = WhaleService()
            # The ungated builder: the tier gate is applied per-request on read, so the
            # cached artifact must stay UNREDACTED or a warm performed "as Free" would
            # poison the cache for paying users.
            await svc._get_whale_profile_ungated(whale_id=whale_id, user_id=None)
        logger.info("whale_profile_cache WARMED for %s", whale_id)
    except Exception as e:
        logger.warning(
            "whale profile warm failed for %s: %s: %s — will build on demand",
            whale_id, type(e).__name__, e,
        )


class _ProfileShapeMiss(Exception):
    """Internal sentinel: the cached row was built with another `WHALE_PROFILE_SHAPE`."""


def _now_iso() -> str:
    """Current UTC instant as an ISO-8601 string, for PostgREST filter literals."""
    return datetime.now(timezone.utc).isoformat()


def _as_aware(value: Any) -> Optional[datetime]:
    """Parse a Postgres timestamp into a UTC-AWARE datetime, or None.

    Rows written before the UTC fix carry a NAIVE local stamp. Subtracting a naive from
    an aware datetime raises ``TypeError`` — which, at the one call site that catches
    broadly, silently degraded into "refetch every ticker from FMP" on every build.
    A naive value is therefore ASSUMED UTC, which is what Postgres did with it on the
    way in.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


#: "ETF"/"ETN" as a whole word — unambiguous in a security's name.
_ETF_WORD_RE = re.compile(r"\b(?:ETFs?|ETNs?)\b", re.IGNORECASE)


def _trade_symbol(trade: Mapping[str, Any]) -> str:
    """The ticker a trade row opens. A politician's older rows hold class shares as filed
    ("BRK/B", "BF.B"), which no route or profile knows; they are read as "BRK-B". Never on a
    13F row (no ``amount_range``), whose one-letter suffix is an exchange ("KKS.F")."""
    ticker = str(trade.get("ticker") or "")
    if not trade.get("amount_range"):
        return ticker
    return normalize_congress_ticker(ticker) or ticker


def _is_politician_filing(group: Mapping[str, Any], trades: List[WhaleTradeResponse]) -> bool:
    """Whether a trade group is a member of Congress's. Only theirs has a disclosure date or a
    disclosed range: on the group, on a trade, or in its own line, which is all that is left of
    a filing whose trades were never stored."""
    return bool(
        group.get("disclosure_date") or group.get("net_amount_range")
        or any(t.amount_range or t.disclosure_date for t in trades)
        or any(congress_range_from_insights(group.get("insights"), side)
               for side in ("BOUGHT", "SOLD"))
    )


def _largest_trades(trades: List[WhaleTradeResponse]) -> List[WhaleTradeResponse]:
    return sorted(trades, key=lambda t: t.amount, reverse=True)[:_TRADES_PER_PAGE]


def looks_like_uuid(value: Any) -> bool:
    """True when ``value`` can be parsed as a uuid.

    Used to reject a malformed path parameter BEFORE it reaches PostgREST, which
    answers a bad uuid literal with ``22P02`` — an error that read as an unhandled 500
    rather than as "no such group".
    """
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _finite_float(value: Any, default: float = 0.0) -> float:
    """Coerce to a FINITE float; NaN / Inf / None / garbage → ``default``.

    FMP occasionally emits ``NaN`` / ``Infinity`` tokens. An unguarded
    non-finite float propagates into a response float field and — because
    Starlette's ``JSONResponse`` renders with ``allow_nan=False`` — raises at
    serialization, 500-ing the WHOLE whale-profile screen. It can also violate
    the ``numeric``/CHECK columns on the denormalized whale tables. Mirrors
    ``holders_service._safe_float``.
    """
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _alert_is_expired(alert: Dict) -> bool:
    """True if the alert's ``expires_at`` has passed. A missing or unparseable
    ``expires_at`` is treated as non-expiring (never blocks a live alert)."""
    expires = alert.get("expires_at")
    if not expires:
        return False
    try:
        exp_dt = datetime.fromisoformat(str(expires).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return False
    return exp_dt < datetime.now(timezone.utc)


_QUARTER_END = {1: "-03-31", 2: "-06-30", 3: "-09-30", 4: "-12-31"}


def _quarter_end_date(year: int, quarter: int) -> str:
    """Calendar quarter-end ISO date, e.g. (2024, 2) → ``"2024-06-30"``."""
    return f"{year}{_QUARTER_END.get(quarter, '-12-31')}"


# `_split_ratio_in_window` is imported from `thirteen_f_splits` (top of module).


def _find_previous_quarter(
    filing_dates: List[Dict], year: int, quarter: int
) -> Optional[Dict]:
    """The dates entry for the ADJACENT quarter before (year, quarter), or None.

    ⚠️ ADJACENT only. This returned the most recent EARLIER entry, so when FMP listed no
    filing for the quarter before (Norges Bank's confidential 2026-Q1), 2026-Q2 was diffed
    with 2025-Q4 and six months of changes were booked as Q2 trades (2026-10-09). The two
    13F writers now decide with `_whale_common.select_13f_comparison`; this stays for the
    read-only measurement scripts, so they pick what the writers diff. The returned entry
    carries ``year`` / ``quarter`` as ints even when FMP's row named only a ``date``.
    """
    adjacent = (year - 1, 4) if quarter == 1 else (year, quarter - 1)
    for fd in filing_dates if isinstance(filing_dates, (list, tuple)) else ():
        parsed = thirteen_f_dates_row_quarter(fd)
        if parsed is not None and parsed[0] == adjacent:
            return {**fd, "year": adjacent[0], "quarter": adjacent[1]}
    return None


async def _noop_list() -> List:
    return []


def _format_amount(value: float, action: str) -> str:
    """Signed, human-scaled dollar string for the activity feed. iOS renders it VERBATIM.

    Delegates the magnitude to ``_whale_common.format_amount_short`` so the roll-up
    rule lives in exactly one place. It used to have its own ladder with no roll-up at
    the unit boundaries, which made $999,999,999 render "+$1000.0M" here while the very
    same trade group rendered "$1.00B" on the whale profile card — the same figure,
    two screens, two answers. ``format_amount_short`` also takes ``abs()``, so the sign
    is ours to add.

    The sign is derived from an explicit SOLD test rather than ``== "BOUGHT"``: the old
    form stamped a minus on ANY value that was not exactly "BOUGHT", so a blank or
    lower-cased ``net_action`` turned a buy into a loss on the timeline.
    """
    amount = _finite_float(value)
    # An exactly-zero group is a perfect wash, not a sale — "-$0" states a direction
    # the data does not have.
    if amount == 0:
        return format_amount_short(0.0)
    prefix = "-" if str(action).strip().upper() == "SOLD" else "+"
    return f"{prefix}{format_amount_short(amount)}"