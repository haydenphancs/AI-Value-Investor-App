"""Alert readers when today's signals land in a topic or feed they follow.

ZERO LLM AND ZERO NEW UPSTREAM CALLS. The signal rows come from the same global
signals payload (`_SIGNALS_CACHE_KEY`) the Home card already serves, and the sectors come from caches other
features already populated (`watchlist_items`, `company_profile_cache`). The matching
itself is a pure set intersection in `services/profile_match.py`.

That is a deliberate design choice, not a shortcut — see that module's header for the
correctness and regulatory reasons. Copy is templated for the same reason: §11.7 of
SYSTEM_DESIGN_GUIDELINES requires push copy to be *informational, never directive*, and
a template is auditable in one place where generated prose is not.

⚠️ THE TIER GATE HERE IS LEAK PREVENTION, NOT PACKAGING.
`signals_service.redact_signals` masks the ticker symbols on the Home card for Free
users, because the tickers ARE the paid product. A notification naming those tickers
would hand a Free user exactly what the paywall hides — so the audience is filtered by
`signals_unlocked` before anything is sent. It lives in this sender rather than in the
dispatch ladder because that ladder is a single-responsibility
who/whether/how-many/when/once chain, and a tier check belongs to the sender that knows
why it matters.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set

from app.database import get_supabase
from app.utils.postgrest_paging import fetch_all_rows
from app.services.entitlements import signals_unlocked
from app.services.notification_jobs import JOB_PROFILE_MATCH, claimed_job
from app.services.notification_kinds import KIND_PROFILE_MATCH, ticker_route
from app.services.profile_match import Match, match_profile, sectors_from_rows

logger = logging.getLogger(__name__)

# One notification per reader per run, and the category cap is 1/day on top. This is a
# derived alert; a digest of one is the honest size.
_MAX_MATCHES = 3

# How long a ticker already sent as a reader's lead stays out of their alerts. The cards are
# slow (the whale card is each fund's latest 13F, unchanged for weeks), so the same leader
# otherwise sent the same sentence every evening.
_LEAD_REPEAT_DAYS = 14

# Ceiling on the audience scanned in a single pass. A backstop against a runaway table,
# not a product limit — logged when it bites, per the "no silent caps" rule.
_MAX_PROFILES = 5000

_FAMILY_LABEL = {
    "whale": "institutional buying",
    "congress": "congressional filings",
    "earnings": "earnings surprises",
}

_TOPIC_LABEL = {
    "technology": "Technology",
    "energy": "Energy",
    "healthcare": "Healthcare",
}


def _title(match: Match) -> str:
    """Informational. Names WHAT happened and WHERE, never what to do about it."""
    if match.topic:
        return f"{_TOPIC_LABEL.get(match.topic, match.topic.title())} activity"
    return _FAMILY_LABEL.get(match.family, "New signal").capitalize()


def _body(matches: Sequence[Match]) -> str:
    """Describes the feed, never the merit of owning anything.

    Deliberately avoids "for you", "matches", "fits" and "pick": those are the phrases
    `chat_guardrails._SUITABILITY_PATTERNS` exists to catch on the chat surface, and a
    notification is a worse place to say them — there is no room for the qualification
    that would make them accurate.
    """
    lead = matches[0]
    label = _FAMILY_LABEL.get(lead.family, "activity")
    if lead.topic:
        topic = _TOPIC_LABEL.get(lead.topic, lead.topic.title())
        head = f"{lead.symbol} is seeing {label} in {topic}, a topic you follow."
    else:
        head = f"{lead.symbol} is seeing {label}, which you follow."
    if len(matches) > 1:
        others = ", ".join(m.symbol for m in matches[1:])
        return f"{head} Also active: {others}."
    return head


def _load_profiles() -> List[Dict[str, Any]]:
    """Readers who CONSENTED and stated something to match on. Never raises → [].

    ⚠️ `consented_at` is not optional here. This function's docstring said "opted in" while
    the query selected only `user_id, topics, follow_signals` — consent was never fetched, so
    a profile captured during onboarding (which never grants consent: `OnboardingViewModel`
    leaves `accepted_personalization_terms` nil) drove a personalized push saying "…a topic
    you follow" to someone who had not accepted the personalization terms.

    Every other consumer of this table already refuses such a row — `may_apply_profile`
    returns False on a null `consented_at`, and `_profile_response` reports `applied=False`.
    Migration 131 states the invariant flatly: "NULL until they do; the feature must not
    apply a profile captured before the disclosure existed." Push is the surface where
    getting it wrong is least recoverable, because the notification is already delivered.

    Filtered in SQL rather than in Python so the row cap and the tier read below are spent
    on candidates that can actually be notified.
    """
    # PAGED. `.limit(_MAX_PROFILES)` was inert: PostgREST clamps every response to its
    # server-side `max-rows` (~1,000 here) whatever the client asks for, so this read
    # returned 1,000 rows and `len(rows) >= _MAX_PROFILES` — the ceiling warning three
    # lines below — could never be true. Consented reader number 1,001 onward simply never
    # received a profile-match notification, on every daily run, with nothing in the log.
    # The `.order("user_id")` made that stable, i.e. it was always the SAME readers.
    try:
        rows = fetch_all_rows(
            lambda: get_supabase().table("user_investor_profile")
            .select("user_id, topics, follow_signals, consented_at")
            .not_.is_("consented_at", "null"),
            # `user_id` is this table's PRIMARY KEY, so it is a total order — required for
            # OFFSET paging, which can otherwise skip or duplicate rows at a page boundary.
            order_by="user_id",
            what="profile match: consented readers",
            max_pages=max(1, _MAX_PROFILES // 1000),
        )
    except Exception as e:
        # RAISE, not `return []`: an empty list reads as "nobody consented", the run then
        # recorded SUCCESS and the whole day's profile matches were lost to one Supabase
        # blip. Propagating fails the claimed run, which the next hourly wake retries; the
        # per-user-per-day dedup key makes that retry safe.
        logger.warning(
            "profile match: profile read failed (%s: %s) — failing this pass so the next "
            "wake retries it", type(e).__name__, e,
        )
        raise
    if len(rows) >= _MAX_PROFILES:
        logger.warning(
            "profile match: hit the %d-profile scan ceiling — some readers were not "
            "considered this pass", _MAX_PROFILES,
        )
    # Belt and braces on the SQL filter: a row whose consent was revoked between the read
    # and the send is still refused, and the check cannot be lost by a future query edit.
    return [
        r for r in rows
        if r.get("consented_at") and (r.get("topics") or r.get("follow_signals"))
    ]


# One `IN (...)` list per request: the URL has a hard length limit (~200 ids is what
# push_dispatch_service uses for the same reason) and PostgREST clamps every answer to
# ~1,000 rows regardless of how many ids were asked for.
_TIER_BATCH = 200


def _tiers_for(user_ids: Sequence[str], failures: Optional[List[int]] = None) -> Dict[str, str]:
    """user_id → tier, in CHUNKED batched reads. Missing → "free" (falls closed).

    `failures`, when given, receives the size of every chunk whose read FAILED, so the
    caller can tell "these readers are free" from "we could not read their tier" — the
    second must leave the day open for a retry, not be recorded as a completed run.

    `_load_profiles` now pages to completion (up to 5,000 consented readers), and handing
    all of them to a single `.in_("id", …)` did two things at once: past ~1,000 rows
    PostgREST clamped the answer so readers 1,001+ read as "free" and were skipped, and
    past the URL limit the whole request 414'd and NOBODY was notified while the job
    recorded success.
    """
    if not user_ids:
        return {}
    ids = [u for u in dict.fromkeys(user_ids) if u]
    out: Dict[str, str] = {}
    for start in range(0, len(ids), _TIER_BATCH):
        chunk = ids[start:start + _TIER_BATCH]
        try:
            res = (
                get_supabase().table("users")
                .select("id, tier").in_("id", chunk).execute()
            )
            out.update({r["id"]: (r.get("tier") or "free")
                        for r in (res.data or []) if r.get("id")})
        except Exception as e:
            logger.warning(
                "profile match: tier read failed for %d user(s) (%s: %s) — treating "
                "them as free, so nothing is sent rather than risking a paid-ticker leak",
                len(chunk), type(e).__name__, e,
            )
            if failures is not None:
                failures.append(len(chunk))
    return out


def _recent_leads(
    user_ids: Sequence[str], now: datetime, failures: Set[str],
) -> Dict[str, Set[str]]:
    """user_id → tickers this alert already led with in the last `_LEAD_REPEAT_DAYS`, from
    the inbox ledger. `failures` receives every reader of a chunk whose read FAILED: they
    are skipped and the day stays open, because "nothing sent yet" would repeat the alert."""
    ids = [u for u in dict.fromkeys(user_ids) if u]
    since = (now - timedelta(days=_LEAD_REPEAT_DAYS)).isoformat()
    out: Dict[str, Set[str]] = {}
    for start in range(0, len(ids), _TIER_BATCH):
        chunk = ids[start:start + _TIER_BATCH]
        try:
            rows = fetch_all_rows(
                lambda: get_supabase().table("notification_events")
                .select("id, user_id, route")
                .eq("kind", KIND_PROFILE_MATCH)
                .in_("user_id", chunk)
                .gte("claimed_at", since),
                order_by="id",
                what="profile match: recent leads",
            )
        except Exception as e:
            logger.warning(
                "profile match: recent-lead read failed for %d reader(s) (%s: %s) — not "
                "sent this pass", len(chunk), type(e).__name__, e,
            )
            failures.update(chunk)
            continue
        for row in rows:
            route = row.get("route") if isinstance(row.get("route"), dict) else {}
            ticker = str(route.get("ticker") or "").strip().upper()
            if row.get("user_id") and ticker:
                out.setdefault(row["user_id"], set()).add(ticker)
    return out


def _sector_map(symbols: Sequence[str]) -> Dict[str, Optional[str]]:
    """ticker → sector from EXISTING caches only. Never raises → {}.

    Two sources, both already populated by other features, so this costs no FMP call:
    `company_profile_cache` (written whenever anyone opens a stock) and `watchlist_items`
    (written when anyone tracks one). A ticker in neither simply has no sector, and
    `topics_for_signal` then claims no topic for it — an honest miss beats a guess.
    """
    if not symbols:
        return {}
    rows: List[Mapping[str, Any]] = []
    sb = get_supabase()
    for table, columns in (
        ("company_profile_cache", "ticker, profile_json"),
        ("watchlist_items", "ticker, sector"),
    ):
        try:
            res = sb.table(table).select(columns).in_("ticker", list(symbols)).execute()
            rows.extend(res.data or [])
        except Exception as e:
            logger.warning(
                "profile match: sector lookup on %s failed (%s: %s) — continuing with "
                "fewer sectors", table, type(e).__name__, e,
            )
    return sectors_from_rows(rows)


def _all_symbols(signals: Any) -> List[str]:
    out: List[str] = []
    for family in ("congress", "whale", "earnings"):
        group = getattr(signals, family, None)
        if group is None and isinstance(signals, Mapping):
            group = signals.get(family)
        entries = getattr(group, "entries", None) if group is not None else None
        if entries is None and isinstance(group, Mapping):
            entries = group.get("entries")
        for row in entries or ():
            symbol = row.get("symbol") if isinstance(row, Mapping) else getattr(row, "symbol", None)
            if isinstance(symbol, str) and symbol.strip():
                out.append(symbol.strip().upper())
    return sorted(set(out))


async def run_profile_match_notifications(now: Optional[datetime] = None) -> int:
    """One claimed pass. Returns how many notifications were delivered."""
    now = now or datetime.now(timezone.utc)

    async with claimed_job(JOB_PROFILE_MATCH) as run:
        if run is None:
            logger.debug("profile match: not claimed (already run today, or held)")
            return 0

        from app.services.signals_service import get_signals_service

        # The SHARED cached payload every Home card is served from. Read-only —
        # `redact_signals` is deliberately NOT called: it exists to mask tickers for
        # Free users, and this audience is already tier-filtered, so applying it would
        # blank the very symbols the notification is about.
        signals = await get_signals_service().get_signals()
        symbols = _all_symbols(signals)
        if not symbols:
            logger.info("profile match: no signal rows today — nothing to match")
            run.success = True
            return 0

        profiles = await asyncio.to_thread(_load_profiles)
        if not profiles:
            run.success = True
            return 0

        tier_failures: List[int] = []
        tiers = await asyncio.to_thread(
            _tiers_for, [p["user_id"] for p in profiles if p.get("user_id")], tier_failures,
        )
        sectors = await asyncio.to_thread(_sector_map, symbols)

        # Imported here, not at module scope: push_dispatch_service pulls in the
        # notification stack and importing it at load time risks a cycle.
        from app.services.push_dispatch_service import (
            claim_failures,
            get_push_dispatch_service,
            trading_date_et,
        )

        dispatcher = get_push_dispatch_service()
        # One market-wide bucket per ET trading day: the signals payload is the same for
        # everyone, so two readers matching the same day share the dedup date even in
        # different timezones (the "three clocks" rule — dedup is a property of the
        # market, caps are a property of the user).
        day = trading_date_et()
        sent = 0
        unread: Set[str] = set()
        outcomes: Dict[str, str] = {}
        led = await asyncio.to_thread(
            _recent_leads,
            [p["user_id"] for p in profiles
             if p.get("user_id") and signals_unlocked(tiers.get(p["user_id"], "free"))],
            now, unread,
        )

        for profile in profiles:
            user_id = profile.get("user_id")
            if not user_id:
                continue
            # Leak prevention, not packaging — see the module header.
            if not signals_unlocked(tiers.get(user_id, "free")):
                continue
            if user_id in unread:
                continue
            # Dropped AFTER the limit: past it, a static card would feed a new name from
            # further down its list every evening.
            matches = [
                m for m in match_profile(profile, signals, sectors, limit=_MAX_MATCHES)
                if m.symbol not in led.get(user_id, ())
            ]
            if not matches:
                continue
            lead = matches[0]
            sent += await dispatcher.notify_users(
                [user_id],
                kind=KIND_PROFILE_MATCH,
                title=_title(lead),
                body=_body(matches),
                # Per user per day: the matched set is derived from their own profile,
                # so a shared key would let the first reader's send suppress everyone's.
                dedup_key=f"{KIND_PROFILE_MATCH}:{day}:{user_id}",
                route=ticker_route(KIND_PROFILE_MATCH, lead.symbol),
                now=now,
                outcomes=outcomes,
            )

        run.notified = sent
        # A failed tier (or recent-lead) chunk skipped readers who may be owed one: leave the day OPEN so the
        # next hourly wake retries them. Readers already notified are protected by the
        # per-user-per-day dedup key, so the retry cannot double-send.
        unclaimed = claim_failures(outcomes)
        run.success = not tier_failures and not unread and not unclaimed
        if unclaimed:
            logger.warning(
                "profile match: %d claim(s) failed, nothing sent to them — the day stays open "
                "for a retry", unclaimed,
            )
        if unread:
            logger.warning(
                "profile match: %d reader(s) skipped on a failed recent-lead read — the day "
                "stays open for a retry", len(unread),
            )
        if tier_failures:
            logger.warning(
                "profile match: %d reader(s) skipped on a failed tier read — the day stays "
                "open for a retry", sum(tier_failures),
            )

    logger.info("profile match notifications: %d send(s)", sent)
    return sent
