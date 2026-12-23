"""
Whale Endpoints — Dual-source whale tracking (13F + Congressional).

Routes:
  GET    /whales                              → List trending/popular whales
  GET    /whales/activity                     → Recent trades from followed whales
  GET    /whales/{whale_id}/profile           → Full whale profile
  GET    /whales/{whale_id}/trade-groups      → All trade groups for a whale
  GET    /whales/{whale_id}/trade-groups/{id} → Single trade group detail
  POST   /whales/{whale_id}/follow            → Follow a whale
  DELETE /whales/{whale_id}/follow            → Unfollow a whale
"""

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from typing import Annotated, Optional, List
import asyncio
import logging
import secrets

from app.config import settings
from app.dependencies import get_current_user, get_watchlist_identity
from app.api.error_response import ErrorCode, make_error_body, make_error_response
from app.schemas.whale import (
    TrendingWhaleResponse,
    WhaleProfileResponse,
    WhaleTradeGroupResponse,
    WhaleTradeGroupActivityResponse,
    WhaleAlertBannerResponse,
    FollowResponse,
)
from app.services.whale_service import (
    WhaleService,
    WhaleFollowLockedException,
    WhaleUnknownException,
    looks_like_uuid,
    whale_detail_allowed,
)
from app.services.entitlements import required_tier_for_whales
from app.database import get_supabase

logger = logging.getLogger(__name__)

router = APIRouter()


def _unavailable(exc: Exception, what: str, user_message: str) -> HTTPException:
    """Log an unexpected failure and build the 503 every route here answers it with.

    A STRUCTURED body, not a bare string: a bare `detail` renders as `{"detail": "..."}`,
    which iOS's `APIErrorResponse` cannot decode, so the user got a generic failure with no
    retry (invariant #3). A read left unwrapped was a bare 500 for the same reason. The
    exception's own text stays in the log; only its type and the user copy travel.
    """
    logger.error(
        "[whales] %s failed: %s: %s", what, type(exc).__name__, exc, exc_info=exc,
    )
    return HTTPException(
        status_code=503,
        detail=make_error_body(
            ErrorCode.WHALE_PROFILE_UNAVAILABLE,
            message=f"whale read failed: {type(exc).__name__}",
            user_message=user_message,
            action="retry",
        ),
    )


def _not_found(message: str, user_message: Optional[str] = None) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail=make_error_body(
            ErrorCode.WHALE_NOT_FOUND, message=message, user_message=user_message,
        ),
    )


#: `public.whale_category`. Any other value is a Postgres cast error, not an empty list.
_CATEGORIES = ("investors", "institutions", "politicians", "crypto")


# ── Whale Listing ────────────────────────────────────────────────────


@router.get("", response_model=List[TrendingWhaleResponse])
async def list_whales(
    category: Optional[str] = Query(
        None,
        description="Filter by category: investors, institutions, politicians, crypto",
    ),
    # `get_watchlist_identity`, not `get_optional_user_id`: the latter returns a bare id
    # with NO tier, and the roster needs one to decide which Follow buttons lock. Same
    # dependency home.py and updates.py already read `tier` from; a signed-out caller
    # resolves to a per-install guest hardcoded to "free".
    user: dict = Depends(get_watchlist_identity),
):
    """List all whales, optionally filtered by category.

    Every whale is listed on every tier — the roster is the feature's own demo. Only the
    per-row `is_locked` flag (whose Follow button is a paywall) varies by plan.
    """
    if category is not None and category not in _CATEGORIES:
        raise HTTPException(
            status_code=400,
            detail=make_error_body(
                ErrorCode.INVALID_INPUT,
                message=f"unknown whale category (allowed: {', '.join(_CATEGORIES)})",
            ),
        )
    service = WhaleService()
    try:
        return await service.get_whale_list(
            category=category, user_id=user.get("id"), tier=user.get("tier")
        )
    except Exception as e:
        raise _unavailable(
            e, f"roster category={category} user={user.get('id')}",
            "We couldn't load the investors right now. Please try again shortly.",
        )


# ── Activity Feed ────────────────────────────────────────────────────


@router.get("/activity", response_model=List[WhaleTradeGroupActivityResponse])
async def get_whale_activity(
    user: dict = Depends(get_current_user),
):
    """Get recent trade activity from user's followed whales.

    Honours the plan's follow allowance: a Free caller sees only the designated free
    whale's trades, however many rows `whale_follows` holds for them.
    """
    service = WhaleService()
    try:
        return await service.get_whale_activity_feed(user["id"], tier=user.get("tier"))
    except Exception as e:
        raise _unavailable(
            e, f"activity feed user={user['id']}",
            "We couldn't load recent trades right now. Please try again shortly.",
        )


# ── Alerts ──────────────────────────────────────────────────────────


@router.get("/alerts", response_model=Optional[WhaleAlertBannerResponse])
async def get_whale_alerts(
    user: dict = Depends(get_watchlist_identity),
):
    """Get the most recent active whale alert banner.

    The banner itself is ungated, but WHO it is about goes only to a plan that may open that
    investor's positions: beside the ticker and the amount, the name is what
    `redact_whale_profile` withholds.
    """
    service = WhaleService()
    banner = await service.get_whale_alerts(user_id=user.get("id"))
    if banner is not None and banner.whale_id and not await asyncio.to_thread(
        whale_detail_allowed, user.get("tier"), banner.whale_id, get_supabase()
    ):
        banner = banner.model_copy(update={"whale_id": None, "whale_name": None})
    return banner


# ── Whale Profile ────────────────────────────────────────────────────


def _is_operator(user: Optional[dict], x_admin_token: Optional[str]) -> bool:
    """True only for an operator: `users.is_admin is True`, or an `X-Admin-Token` header
    equal to `settings.ADMIN_TOKEN`.

    The same two tests as `admin._authorize_admin`, as a predicate instead of a raise,
    because a non-operator's `?force_refresh=true` is ignored here, not refused.
    `tests/test_whale_force_refresh_operator_only.py` pins the two to agree on every input.

    - `is True`, never truthiness: a NULL column or the string "false" is not permission.
    - The token is compared as BYTES: `secrets.compare_digest` raises TypeError on a
      non-ASCII `str`, and Starlette decodes headers as latin-1, so a junk byte would be a
      500. An unset or empty ADMIN_TOKEN never matches.
    - Never an email allow-list (`tests/test_users_endpoint_guards.py`).
    """
    token = settings.ADMIN_TOKEN
    if (
        isinstance(token, str) and token
        and isinstance(x_admin_token, str) and x_admin_token
        and secrets.compare_digest(
            x_admin_token.encode("utf-8", "ignore"), token.encode("utf-8", "ignore")
        )
    ):
        return True
    return bool(user) and user.get("is_admin") is True


@router.get("/{whale_id}/profile", response_model=WhaleProfileResponse)
async def get_whale_profile(
    whale_id: str,
    user: dict = Depends(get_watchlist_identity),
    force_refresh: bool = False,
    # `Annotated`, so a direct call (the tests) gets None, not the `Header` marker.
    x_admin_token: Annotated[Optional[str], Header(alias="X-Admin-Token")] = None,
):
    """Get full whale profile with holdings, trades, and summaries.

    Uses 3-tier cache-aside: in-memory (1h) → Supabase (24h) → FMP live.
    Follow state is always fresh (not cached).

    Every tier gets the header, bio, risk profile, both stat tiles and sector exposure.
    Free has the POSITION-LEVEL detail withheld server-side (holdings / trade groups /
    sentiment) — see `redact_whale_profile`.

    ?force_refresh=true bypasses all caches and rebuilds from FMP, for an OPERATOR only
    (`users.is_admin`, or the `X-Admin-Token` header). Anyone else's flag is ignored: they
    get the normal cached path, not a 403. iOS never sends it.
    """
    user_id = user.get("id")
    service = WhaleService()
    try:
        profile = await service.get_whale_profile(
            whale_id=whale_id, user_id=user_id,
            force_refresh=force_refresh,
            tier=user.get("tier"),
            # `is_guest`, not `user_id is None`: this dependency ALWAYS yields an id
            # (the shared guest sentinel, or a per-install uuid5 when the client sends
            # X-Guest-Id), so the service's old `user_id is None` check for the
            # destructive force_refresh lever could never fire. Defaults to True in the
            # service, so a forgotten argument denies rather than allows.
            is_guest=bool(user.get("is_guest", True)),
            # Not a guest is not enough: since the account wall EVERY signed-in account,
            # Free included, is `is_guest: False`. force_refresh deletes the whale's stored
            # snapshots and runs an un-deduped FMP rebuild, so only an operator may pull it.
            # Defaults to False in the service. Checked only when the flag is set.
            is_operator=bool(force_refresh) and _is_operator(user, x_admin_token),
        )
    except HTTPException:
        raise
    except Exception as e:
        raise _unavailable(
            e, f"profile whale_id={whale_id} user={user_id}",
            "We couldn't load this investor right now. Please try again shortly.",
        )
    if not profile:
        # Also structured — "no such whale" is a distinct, actionable state, and the
        # previous bare-string 404 was indistinguishable from the 503 above on iOS.
        raise _not_found(f"no whale row for id={whale_id}")
    return profile


# ── Trade Groups ─────────────────────────────────────────────────────


# Both routes below took NO auth dependency at all until the tier gate landed. That made
# the profile's Recent Trades redaction bypassable by anyone who knew a whale id — the
# withheld trade groups were served in full from here. They are the same paid data, so they
# take the same gate.


def _trade_groups_locked(user: dict, whale_id: str):
    """The shared Pro/Max check for the trade-group routes, or None when allowed.

    Per-whale, not per-tier alone: the designated free whale is open on Free, so its trade
    cards in the Recent Trades feed tap through instead of dead-ending.
    """
    tier = user.get("tier")
    if whale_detail_allowed(tier, whale_id, get_supabase()):
        return None
    return make_error_response(
        ErrorCode.WHALE_FOLLOW_LOCKED,
        message="Whale trade detail requires a paid plan",
        details={"tier_required": required_tier_for_whales(tier) or ""},
    )


@router.get(
    "/{whale_id}/trade-groups", response_model=List[WhaleTradeGroupResponse]
)
async def get_trade_groups(
    whale_id: str,
    user: dict = Depends(get_watchlist_identity),
):
    """Get all trade groups for a whale. Paid — same data the profile withholds."""
    if not looks_like_uuid(whale_id):
        raise _not_found(f"malformed whale id {whale_id!r}")
    if (locked := _trade_groups_locked(user, whale_id)) is not None:
        return locked
    service = WhaleService()
    try:
        return await service.get_trade_groups(whale_id=whale_id)
    except Exception as e:
        raise _unavailable(
            e, f"trade groups whale_id={whale_id}",
            "We couldn't load these trades right now. Please try again shortly.",
        )


@router.get(
    "/{whale_id}/trade-groups/{group_id}",
    response_model=WhaleTradeGroupResponse,
)
async def get_trade_group_detail(
    whale_id: str,
    group_id: str,
    user: dict = Depends(get_watchlist_identity),
):
    """Get a single trade group with all individual trades. Paid."""
    if not looks_like_uuid(whale_id):
        raise _not_found(f"malformed whale id {whale_id!r}")
    if (locked := _trade_groups_locked(user, whale_id)) is not None:
        return locked
    service = WhaleService()
    try:
        group = await service.get_trade_group_detail(
            whale_id=whale_id, group_id=group_id
        )
    except Exception as e:
        raise _unavailable(
            e, f"trade group {group_id} whale_id={whale_id}",
            "We couldn't load these trades right now. Please try again shortly.",
        )
    if not group:
        # Structured, like the profile 404 above. A bare-string `detail` renders as
        # `{"detail": "..."}`, which iOS `APIErrorResponse` cannot decode — so a real
        # "this filing is gone" arrived as a generic failure with no user copy
        # (invariant #3). Reuses WHALE_NOT_FOUND: from the client's side "no such
        # investor" and "no such filing" both mean the thing you tapped is gone.
        raise _not_found(
            f"no trade group {group_id} for whale {whale_id}",
            "These trades are no longer available.",
        )
    return group


# ── Follow / Unfollow ────────────────────────────────────────────────


@router.post("/{whale_id}/follow", response_model=FollowResponse)
async def follow_whale(
    whale_id: str,
    user: dict = Depends(get_current_user),
):
    """Follow a whale. Refused with WHALE_FOLLOW_LOCKED when the plan doesn't allow it."""
    service = WhaleService()
    try:
        return await service.toggle_follow(
            user["id"], whale_id, follow=True, tier=user.get("tier")
        )
    except WhaleFollowLockedException as e:
        logger.info(
            "Follow refused for user=%s whale=%s: %s", user["id"], whale_id, e.reason
        )
        # Flat scalars only — iOS `AnyCodable` decodes String/Int/Double/Bool and silently
        # yields "" for anything else, so a nested dict here would arrive as garbage.
        return make_error_response(
            ErrorCode.WHALE_FOLLOW_LOCKED,
            message=e.reason,
            details={
                "tier_required": e.tier_required,
                "limit": e.limit if e.limit is not None else -1,
            },
        )
    except WhaleUnknownException as e:
        raise _not_found(str(e))
    except Exception as e:
        raise _unavailable(
            e, f"follow whale_id={whale_id} user={user['id']}",
            "We couldn't follow this investor right now. Please try again.",
        )


@router.delete("/{whale_id}/follow", response_model=FollowResponse)
async def unfollow_whale(
    whale_id: str,
    user: dict = Depends(get_current_user),
):
    """Unfollow a whale. NEVER gated — see toggle_follow."""
    service = WhaleService()
    try:
        return await service.toggle_follow(user["id"], whale_id, follow=False)
    except WhaleUnknownException as e:
        raise _not_found(str(e))
    except Exception as e:
        raise _unavailable(
            e, f"unfollow whale_id={whale_id} user={user['id']}",
            "We couldn't unfollow this investor right now. Please try again.",
        )
