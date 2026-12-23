"""Subscription service — reads the tier catalog, the credit-pack catalog, and a
user's current entitlement.

READ-ONLY. The tier catalog lives in `plan_credits` (migration 100), the consumable
credit-pack catalog in `credit_packs` (migration 117, repriced in 138); a user's
entitlement lives in `subscriptions` (written server-side by receipt validation, never by
the client). A
3-row config read is not "expensive", so there is no cache layer here (per CLAUDE.md
invariant #4).
"""

import logging
import time
from typing import Dict, List, Optional, Tuple

from app.config import settings
from app.database import get_supabase
from app.services.plan_features import features_for_tier, portfolio_digest_cap

logger = logging.getLogger(__name__)

# Fallback catalog if plan_credits is unreadable (mirrors the migration-100 seed).
# Keeps the paywall renderable even if the config table is briefly unavailable.
_FALLBACK_PLANS: List[dict] = [
    {"tier": "free", "monthly_credits": 50, "price_cents": 0, "display_name": "Free"},
    {"tier": "pro", "monthly_credits": 1200, "price_cents": 1499, "display_name": "Pro"},
    {"tier": "premium", "monthly_credits": 4000, "price_cents": 3999, "display_name": "Max"},
]

# Fallback consumable catalog if credit_packs is unreadable (mirrors the migration-138
# seed, which supersedes 117's). Keeps the Buy Credits screen renderable if the config
# table is briefly unavailable. NOTE this is a DISPLAY fallback only — the grant amount is
# always read from the DB row inside the purchase path, never from here, so a stale
# constant can never cause the wrong number of credits to be granted.
_FALLBACK_PACKS: List[dict] = [
    {"product_id": "com.phan.caydex.credits.starter", "credits": 130,
     "price_cents": 299, "display_name": "Starter", "sort_order": 1},
    {"product_id": "com.phan.caydex.credits.plus", "credits": 280,
     "price_cents": 599, "display_name": "Plus", "sort_order": 2},
    {"product_id": "com.phan.caydex.credits.power", "credits": 650,
     "price_cents": 1299, "display_name": "Power", "sort_order": 3},
    {"product_id": "com.phan.caydex.credits.mega", "credits": 1300,
     "price_cents": 2499, "display_name": "Mega", "sort_order": 4},
]

# Tie-break ordering when two tiers share a price (shouldn't happen, but keeps
# the catalog deterministic).
_TIER_ORDER = {"free": 0, "pro": 1, "premium": 2}

# tier enum value -> storefront display name. 'premium' is shown as "Max".
TIER_DISPLAY_NAMES = {"free": "Free", "pro": "Pro", "premium": "Max"}


def display_name_for_tier(tier: str) -> str:
    return TIER_DISPLAY_NAMES.get(tier, tier.capitalize())


def price_label(price_cents: int) -> str:
    """'Free' for $0, else '$14.99'-style label."""
    if price_cents <= 0:
        return "Free"
    return f"${price_cents / 100:.2f}"


def normalize_catalog(
    rows: List[dict],
    *,
    report_cost: Optional[int] = None,
    chat_cost: Optional[int] = None,
    portfolio_digest_enabled: Optional[bool] = None,
    portfolio_digest_max_per_week: Optional[int] = None,
) -> List[dict]:
    """Pure: sort a plan_credits result cheapest → most expensive and stamp each row with
    a `price_label` and its paywall `features`. Tolerant of missing/None `price_cents` and
    `monthly_credits` (treated as 0) and unknown tiers (sorted last, no features). Mutates
    copies, returns a fresh list.

    Features are stamped HERE and not in the endpoint because both the Supabase path and
    the `_FALLBACK_PLANS` path already funnel through this function — that is where
    `price_label` is derived too. So the fallback catalog carries the same feature list
    with no second copy to drift, and `_FALLBACK_PLANS` itself needs no feature data.

    Costs default to `settings` when omitted so existing callers keep working; they are
    parameters at all so the copy builder can stay pure and the tests can vary them.

    ``portfolio_digest_enabled`` is the weekly-digest switch (`PORTFOLIO_DIGEST_ENABLED`),
    defaulting the same way; only ``True`` exactly emits the digest's paywall row
    (`plan_features.features_for_tier`). `get_plan_catalog` reads the switch ONCE and passes
    it, so the rows it memoises and the memo slot it stores them under always agree.

    ``portfolio_digest_max_per_week`` is the per-account weekly cap the digest row states
    (`PORTFOLIO_DIGEST_MAX_PER_USER_WEEK`, the number `claim_portfolio_digest_attempt`
    enforces), defaulting the same way and read once by `get_plan_catalog` for the same reason.
    """
    if report_cost is None:
        report_cost = settings.REPORT_CREDIT_COST
    if chat_cost is None:
        chat_cost = settings.CHAT_CREDIT_COST
    if portfolio_digest_enabled is None:
        portfolio_digest_enabled = settings.PORTFOLIO_DIGEST_ENABLED is True
    digest_on = portfolio_digest_enabled is True
    if portfolio_digest_max_per_week is None:
        portfolio_digest_max_per_week = settings.PORTFOLIO_DIGEST_MAX_PER_USER_WEEK
    if digest_on and portfolio_digest_cap(portfolio_digest_max_per_week) is None:
        logger.warning(
            "PLAN_CATALOG digest row: weekly cap %r is not a positive int — the row states "
            "the limit without a number",
            portfolio_digest_max_per_week,
        )

    out = [dict(r) for r in rows]
    out.sort(
        key=lambda r: (
            int(r.get("price_cents") or 0),
            _TIER_ORDER.get(r.get("tier", ""), 99),
        )
    )
    for r in out:
        r["price_label"] = price_label(int(r.get("price_cents") or 0))
        # Coerced BEFORE the copy builder reads it. A NULL in this column used to 500
        # `PlanResponse` on validation; now it also feeds a division, so an uncoerced
        # value would take down the one screen that must render for every caller.
        credits = max(0, int(r.get("monthly_credits") or 0))
        r["monthly_credits"] = credits
        r["features"] = features_for_tier(
            r.get("tier", ""),
            monthly_credits=credits,
            report_cost=report_cost,
            chat_cost=chat_cost,
            portfolio_digest_enabled=digest_on,
            portfolio_digest_max_per_week=portfolio_digest_max_per_week,
        )
    return out


def normalize_pack_catalog(rows: List[dict]) -> List[dict]:
    """Pure: sort a credit_packs result cheapest → dearest and stamp each row with a
    `price_label`. Tolerant of missing/None `price_cents` / `sort_order` (treated as 0).
    Mutates copies, returns a fresh list.

    Sorted on price first and `sort_order` only as a tie-break, so a bad `sort_order`
    cannot present a more expensive pack as the cheaper one."""
    out = [dict(r) for r in rows]
    out.sort(
        key=lambda r: (
            int(r.get("price_cents") or 0),
            int(r.get("sort_order") or 0),
        )
    )
    for r in out:
        r["price_label"] = price_label(int(r.get("price_cents") or 0))
        r["sort_order"] = int(r.get("sort_order") or 0)
    return out


#: The two storefront catalogues, memoised process-wide.
#:
#: `GET /billing/plans` and `GET /billing/credit-packs` are TWO OF THE TEN `.public` routes
#: (auth.md §1a) — reachable with no credential at all, no rate limiter — and each one used
#: to run its Supabase SELECT per request, synchronously, on the single Railway uvicorn
#: worker. Measured 2026-09-12: 12 requests → 12 `plan_credits` SELECTs, 92-281 ms each,
#: every one of them suspending the whole process. Anyone who knows the path could hold the
#: event loop down with plain GETs.
#:
#: The content changes on a deploy or a DB edit, not per request, so a short TTL removes
#: essentially all of that at no freshness cost. ⚠️ A FALLBACK RESULT IS NEVER CACHED: the
#: seeded catalogue is what we serve when the read FAILED or came back empty, and pinning
#: that for a TTL is the "a cached failure is byte-identical to a real answer" trap this
#: codebase keeps re-learning. Only a successful, non-empty read is memoised.
#:
#: The plan catalogue's rows depend on ONE switch, `PORTFOLIO_DIGEST_ENABLED` (the weekly
#: digest's paywall row is emitted only while it is on), and, while it is on, on the weekly
#: cap that row states (`PORTFOLIO_DIGEST_MAX_PER_USER_WEEK`), so its memo SLOT names both:
#: `_plans_memo_key`. A switch flip or a new cap therefore never reads another slot's memo — in
#: production a flip is a Railway variable change, i.e. a restart and an empty memo anyway;
#: in-process (a test, or any future runtime reload of settings) the very next call reads
#: the other slot. Every slot still expires after `_CATALOG_TTL_SECONDS`, so nothing here
#: can freeze a catalogue for longer than two minutes.
_CATALOG_TTL_SECONDS = 120
_catalog_cache: Dict[str, Tuple[float, List[dict]]] = {}


def _plans_memo_key(portfolio_digest_enabled: bool, digest_max_per_week: object = None) -> str:
    """The memo slot for the plan catalogue. Switch off → "plans", today's key byte for byte
    (no digest row, so the cap changes nothing). Switch on → the slot also names the cap the
    digest row states, as that row will state it (`portfolio_digest_cap`)."""
    if portfolio_digest_enabled is not True:
        return "plans"
    return f"plans+portfolio_digest:cap={portfolio_digest_cap(digest_max_per_week)}"


def _catalog_cached(key: str) -> Optional[List[dict]]:
    hit = _catalog_cache.get(key)
    if hit and time.time() - hit[0] < _CATALOG_TTL_SECONDS:
        # Copy out: callers build Pydantic models from these dicts and a future caller
        # mutating one would poison every later request.
        return [dict(r) for r in hit[1]]
    return None


def _catalog_store(key: str, rows: List[dict]) -> None:
    _catalog_cache[key] = (time.time(), [dict(r) for r in rows])


def reset_catalog_cache() -> None:
    """Test seam, and a manual escape hatch after a pricing edit."""
    _catalog_cache.clear()


class SubscriptionUnreadable(Exception):
    """The `subscriptions` read FAILED — as opposed to succeeding with zero rows.

    Both used to come back as `None`, and `GET /users/me/subscription` answered both with the
    hand-set-tier body (`store: null`). The paywall reads `store: null` as "not paid for", so a
    transient PostgREST error showed a store-backed Max subscriber every lower plan and "Choose
    Max" on the plan they already pay for, and the app's fail-closed catch
    (`PaywallViewModel.loadSubscription`) could never fire: the backend never failed. Raised so
    the route answers SYSTEM_BUSY instead.

    `str()` is the failing exception's TYPE name only. The full text is in the ERROR log; raw
    PostgREST text never goes on the wire.
    """


class SubscriptionService:
    def __init__(self):
        self.supabase = get_supabase()

    def get_plan_catalog(self) -> List[dict]:
        """Tier catalog ordered cheapest → most expensive, each row carrying a
        precomputed `price_label`. Falls back to the seeded values on any error.

        Memoised for `_CATALOG_TTL_SECONDS` on SUCCESS only — see the note above the cache.

        The weekly digest's switch and its per-account weekly cap are read ONCE here and drive
        both the rows (`normalize_catalog`) and the memo slot (`_plans_memo_key`), so a slot
        never holds another switch position's or another cap's rows. The route, not this method, withholds the digest
        row from an app too old to draw it (`billing.get_plans`).
        """
        digest_on = settings.PORTFOLIO_DIGEST_ENABLED is True
        digest_max = settings.PORTFOLIO_DIGEST_MAX_PER_USER_WEEK
        memo_key = _plans_memo_key(digest_on, digest_max)
        cached = _catalog_cached(memo_key)
        if cached is not None:
            return cached
        served_fallback = False
        try:
            result = (
                self.supabase.table("plan_credits")
                .select("tier, monthly_credits, price_cents, display_name")
                .execute()
            )
            rows = list(result.data or [])
            if not rows:
                logger.warning("plan_credits empty — serving fallback catalog")
                rows = [dict(r) for r in _FALLBACK_PLANS]
                served_fallback = True
        except Exception as e:
            logger.error(
                "plan_credits read failed (%s: %s) — serving fallback catalog",
                type(e).__name__, e,
            )
            rows = [dict(r) for r in _FALLBACK_PLANS]
            served_fallback = True

        out = normalize_catalog(
            rows, portfolio_digest_enabled=digest_on, portfolio_digest_max_per_week=digest_max,
        )
        if not served_fallback:
            _catalog_store(memo_key, out)
        return out

    def get_credit_pack_catalog(self) -> List[dict]:
        """Active consumable credit packs, cheapest → dearest, each carrying a
        precomputed `price_label`. Falls back to the seeded values on any error.

        Mirrors `get_plan_catalog`. Inactive packs are filtered out so retiring one is a
        DB flag rather than a deploy — but a retired pack must ALSO be removed from App
        Store Connect, or a client that still has it cached can buy something this
        catalog no longer lists (the purchase path resolves credits independently, so it
        would still be honoured — see `credit_pack_for_product`).

        Memoised for `_CATALOG_TTL_SECONDS` on SUCCESS only — see the note above the cache.
        """
        cached = _catalog_cached("packs")
        if cached is not None:
            return cached
        served_fallback = False
        try:
            result = (
                self.supabase.table("credit_packs")
                .select("product_id, credits, price_cents, display_name, sort_order")
                .eq("is_active", True)
                .execute()
            )
            rows = list(result.data or [])
            if not rows:
                logger.warning("credit_packs empty — serving fallback catalog")
                rows = [dict(r) for r in _FALLBACK_PACKS]
                served_fallback = True
        except Exception as e:
            logger.error(
                "credit_packs read failed (%s: %s) — serving fallback catalog",
                type(e).__name__, e,
            )
            rows = [dict(r) for r in _FALLBACK_PACKS]
            served_fallback = True

        out = normalize_pack_catalog(rows)
        if not served_fallback:
            _catalog_store("packs", out)
        return out

    def get_user_subscription(self, user_id: str) -> Optional[dict]:
        """The user's subscription row, or None when the read SUCCEEDED and found no row (the
        caller then falls back to the tier on the users row — App Review's hand-set tier).

        Raises `SubscriptionUnreadable` when the read itself fails: a failure is never
        reported as "no row" (see the exception's docstring).

        Since migration 198 an account holds one row per Apple subscription lineage (a second
        Apple ID adds a row), so this returns the one `winning_tier` would pick —
        `iap_service.pick_display_subscription` — never whichever row came back first. One row:
        that row, as before.

        THE DOWNGRADE HOLD (migration 225): while a Max-to-Pro downgrade's early renewal waits for
        the Max period to end, users.tier stays Max (`IAPService._downgrade_hold`) but the
        lineage's row already says Pro. The paywall treats a plan as paid for only when this row's
        tier equals users.tier (`PaywallViewModel.isPayingFor`), so the Pro row offered a Max
        payer a buy button on their own plan. The picked row is therefore shown with the held tier
        and the held period's end. The hold is read only for a row below the top tier whose status
        still entitles: no hold outranks the top one, and a hold needs an entitling renewal row,
        which the picker would have picked over any lapsed one. So a Max row, a lapsed row (a
        once-paying Free account opening the paywall) or no row costs no extra read; a renewal
        written between the two reads shows on the next open. A FAILED hold read
        (`IAPError`) is logged at WARNING and the row is shown as stored — never a 5xx, never
        "no row"; any other exception stays loud."""
        from app.services.iap_service import (
            _ENTITLING_STATUSES,
            _TIER_RANK,
            IAPError,
            get_iap_service,
            pick_display_subscription,
        )

        try:
            result = (
                self.supabase.table("subscriptions")
                .select("tier, status, store, current_period_end, updated_at")
                .eq("user_id", user_id)
                .execute()
            )
            rows = list(result.data or [])
        except Exception as e:
            logger.error(
                "subscriptions read failed for user=%s (%s: %s)",
                user_id, type(e).__name__, e,
            )
            raise SubscriptionUnreadable(type(e).__name__) from e
        # Outside the `try` on purpose: the picker is total, so only the READ can fail, and a
        # bug in the picker must stay a loud 500 rather than pass as a retryable outage.
        picked = pick_display_subscription(rows)
        if (picked is None
                or str(picked.get("status") or "").lower() not in _ENTITLING_STATUSES
                or _TIER_RANK.get(str(picked.get("tier") or "free").lower(), 0)
                >= max(_TIER_RANK.values())):
            return picked
        try:
            hold = get_iap_service().downgrade_hold(user_id)
        except IAPError as e:
            # The failed read itself is already logged at ERROR by iap_service. The row as stored
            # is today's answer, and the right one for every account that holds nothing: a 5xx
            # would fail this display for all of them over an extra read, and "no row" would say
            # no store stands behind a plan someone pays for.
            logger.warning(
                "subscription display: downgrade hold unreadable for user=%s (%s: %s) — showing "
                "the stored tier=%s row, which may disagree with users.tier until the next read",
                user_id, type(e).__name__, e, picked.get("tier"),
            )
            return picked
        return pick_display_subscription(rows, hold=hold)
