"""
FastAPI Dependencies
Auth, rate limiting, and utility dependencies.
"""

import asyncio
from dataclasses import dataclass
from typing import Annotated, Optional
from datetime import datetime, timezone
import uuid
from fastapi import Depends, HTTPException, status, Header, Query, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from supabase import Client
import logging

from app.database import bind_gotrue_client_ip, get_supabase
from jose import JWTError

from app.core.security import (
    decode_token,
    decode_widget_token,
    rate_limiter,
    trusted_client_ip,
)
from app.api.error_response import ErrorCode, auth_error
from app.config import settings
from app.schemas.news import MAX_NEWS_OFFSET
from app.services import widget_holdings_grant_service as holdings_grants

logger = logging.getLogger(__name__)

# `auto_error=False` is load-bearing, not a style choice.
#
# With the default `auto_error=True`, FastAPI answers a MISSING or malformed Authorization
# header with **403 "Not authenticated"** (fastapi/security/http.py raises HTTP_403_FORBIDDEN
# for both `not credentials` and a non-Bearer scheme). Two things broke because of that:
#
#   1. iOS runs its refresh-and-retry interceptor on 401 ONLY, so a 403 never triggered a
#      recovery attempt — the client just surfaced "Access Denied", or at a silent call site
#      nothing at all. That is the reported bug: tapping Follow while signed out reverted the
#      button with no message.
#   2. The body was FastAPI's `{"detail": ...}`, not the `{error_code, message, user_message,
#      action, details}` contract iOS decodes (CLAUDE.md invariant #3), so even a client that
#      wanted to react had nothing machine-readable to react to.
#
# Turning auto_error off makes every dependency below responsible for its own rejection, which
# is what lets each one pick the RIGHT code — AUTH_REQUIRED (no credential) is a different
# situation from AUTH_TOKEN_INVALID (a credential that failed), and only the latter should ever
# cost the user their stored token.
security = HTTPBearer(auto_error=False)


def _route_of(request: Optional[Request]) -> str:
    """Request path for a log line, tolerating a missing `Request`.

    Every auth dependency takes `request: Request = None`. FastAPI keys injection off the
    ANNOTATION, so it still injects the real object in production; the default exists purely so
    the test suite can keep calling these as plain functions (its standard idiom — there is no
    TestClient anywhere in backend/tests), and so a logging concern can never be the thing that
    breaks an auth check.
    """
    try:
        return request.url.path if request is not None else "<no-request>"
    except Exception:  # noqa: BLE001 — a log label must never raise
        return "<no-request>"


async def forward_client_ip_to_gotrue(request: Request) -> None:
    """Bind the caller's trusted address for every GoTrue call this request makes (SEC-7).

    Attach to a router whose handlers call Supabase Auth (`run_gotrue`):
    `APIRouter(dependencies=[Depends(forward_client_ip_to_gotrue)])`. `run_gotrue` then sends
    it as `Sb-Forwarded-For`, so GoTrue's per-IP limits bucket each user instead of the one
    Railway egress address every user shares (see the block above `run_gotrue` in
    `app/database.py` — including the owner switch that makes Supabase honour it).

    ⚠️ Must stay `async def`. FastAPI runs a SYNC dependency in a threadpool with a COPY of the
    context, so a contextvar set there never reaches the endpoint; an async dependency runs in
    the request's own task, whose context the handler shares. Never `yield` here either.

    The address is `trusted_client_ip` — the rightmost X-Forwarded-For entry, appended by
    Railway's edge — never a value the caller chose. Never raises: a bad address forwards
    nothing (GoTrue falls back to the connection address), it never fails the request.
    """
    try:
        bind_gotrue_client_ip(trusted_client_ip(request))
    except Exception as e:  # noqa: BLE001 — forwarding is best-effort, never a reason to fail sign-in
        logger.warning(
            "auth: could not bind the caller's address for GoTrue (%s: %s) — its per-IP limits "
            "fall back to the backend's egress address for this request",
            type(e).__name__, e,
        )


def _bearer_from_header(authorization: Optional[str]) -> Optional[str]:
    """The token out of an `Authorization` header, or None when there isn't a usable one.

    Tolerates the scheme's case (`bearer` is legal per RFC 7235) and rejects a present-but-empty
    credential — `"Bearer "` must read as "no credential", not as a token of "", which would
    otherwise be handed to the decoders and reported as an INVALID token. That distinction
    decides whether the client keeps its Keychain entry.
    """
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


async def _user_id_from_token(token: str) -> Optional[str]:
    """Resolve a bearer token to a user id. ONLY the app's own access tokens qualify.

    Returns None when the token is not a valid app access token. Callers decide what that
    means — the strict dependencies 401, the identity-only one degrades to guest.

    ⚠️ **No Supabase-token fallback, and none may come back (SOC-01 / SEC-2, 2026-11-26).** This
    used to fall back to `verify_supabase_token`, so every authenticated route also accepted a
    Supabase-issued JWT as a bearer. Three things were wrong with that:
      * an HS256 token signed with the revoked-but-unrotatable legacy `SUPABASE_JWT_SECRET`
        (no `exp`, no `aud` needed) was a permanent bearer for any account;
      * a Supabase JWT fails `_decode_access_token` inside `_reject_if_password_changed_since_issue`,
        which fails OPEN — so password-change eviction never applied to that whole token class;
      * nothing needed it: iOS sends a Supabase token in exactly one place, the BODY of
        `POST /auth/session-exchange` (AuthService.exchangeSupabaseSession), which swaps it for
        app tokens at once, and no shipped version ever sent one as a bearer (session-exchange
        predates 1.0). That route is now the ONLY place a Supabase token is accepted.

    Still `async` so the callers and the event-loop tests keep one shape; there is no I/O left.
    """
    try:
        payload = _decode_access_token(token)
    except JWTError:
        return None  # `decode_token` / `_decode_access_token` already logged why
    except Exception as e:  # noqa: BLE001 — an unverifiable bearer is a 401, never a 500
        logger.warning(
            "auth: bearer token could not be decoded (%s: %s) — treated as unverifiable",
            type(e).__name__, e,
        )
        return None

    user_id = payload.get("sub") if isinstance(payload, dict) else None
    if isinstance(user_id, str) and user_id:
        return user_id
    logger.warning("auth: app access token verified but carries no usable sub — refused")
    return None


def _reject_unverifiable_token(token: str, *, route: str) -> None:
    """Raise 401 AUTH_TOKEN_INVALID for a bearer token that no verifier accepted.

    Always that code. It used to answer 503 AUTH_UNAVAILABLE whenever `SUPABASE_JWT_SECRET` was
    unset — for EVERY unverifiable token, including an ordinary expired app token — which is
    why the owner could not delete that variable: iOS refreshes only on 401, so the 503 would
    have stranded every user whose access token had expired. With the Supabase fallback gone
    from `_user_id_from_token` no bearer depends on Supabase or on that secret at all, so there
    is nothing environmental left to report here. A JWKS outage likewise must never turn an
    expired app token into a 503; it now only affects `/auth/session-exchange`.
    """
    logger.warning("auth: unverifiable bearer token on %s", route)
    raise auth_error(
        ErrorCode.AUTH_TOKEN_INVALID,
        message=f"Bearer token failed verification on {route}",
    )


def _decode_access_token(token: str) -> dict:
    """`decode_token`, but accepts ONLY a token minted as an access credential.

    Every token this app mints is signed with the same `SECRET_KEY` and distinguished solely by a
    `"type"` claim (`create_access_token` stamps `"access"`, `create_refresh_token` stamps
    `"refresh"`, `create_widget_token` stamps `"widget"` — core/security.py). `decode_token`
    verifies signature and expiry and returns the payload for all of them, and nothing downstream
    looked at `type`. So the refresh token — which the client holds precisely because it is meant
    to be exchange-only — worked as a Bearer credential on every authenticated route.

    Two things that made that worse than a curiosity:
      * refresh tokens live `REFRESH_TOKEN_EXPIRE_MINUTES` (7 days) against the access token's
        24 hours, so it silently widens the window of any leaked credential, and
      * `POST /auth/refresh` is the one place that checks `password_changed_at`, so a refresh
        token used directly as an access token skipped the eviction check entirely.

    ⚠️ **This is an ALLOW-LIST, and it must stay one.** It used to deny-list `"refresh"` and accept
    everything else, which is only safe while exactly two token kinds exist. The widget token
    (`type="widget"`, 90-day expiry, issued so the Home Screen extension can authenticate its one
    market-data call) would have been waved through as a full session bearer on every authenticated
    route — the same escalation described above, with a window 90x wider. A new token kind must now
    opt IN here deliberately rather than inherit session rights by omission.

    Tokens with no `type` at all are refused too. `create_access_token` has always stamped the
    claim and access tokens expire in 24 h, so nothing legitimate is stranded; a typeless token is
    either forged or from a mint that forgot to declare itself.

    Supabase-issued tokens never reach the `type` check — they fail the `SECRET_KEY` signature
    inside `decode_token` — and since 2026-11-26 there is no JWKS fallback behind this: a bearer
    that is not an app access token is simply unverifiable (see `_user_id_from_token`).

    Raises `JWTError` (same as `decode_token`) so every existing call site's `except` behaves
    unchanged: the caller answers 401.
    """
    payload = decode_token(token)
    if not isinstance(payload, dict):
        return payload
    kind = payload.get("type")
    if kind != "access":
        logger.warning(
            "token of type %r presented as an access credential (sub=%s) — rejected",
            kind,
            payload.get("sub"),
        )
        raise JWTError(f"token type {kind!r} is not valid as an access credential")
    return payload


async def get_current_user_id(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    request: Request = None,
) -> str:
    """Extract and validate user ID from JWT (custom or Supabase Auth).

    Distinguishes the two failures that used to look identical to the client:
      * no credential at all → **AUTH_REQUIRED**, the "you need an account for this" case. The
        client shows a sign-in prompt and must NOT touch its Keychain.
      * a credential that failed → **AUTH_TOKEN_INVALID**, the "refresh and retry" case.

    Both are 401. `security` no longer auto-errors, so a missing header arrives here as None
    rather than as FastAPI's 403 (see the `HTTPBearer` comment above).
    """
    route = _route_of(request)
    token = credentials.credentials.strip() if credentials else None

    if not token:
        logger.info("auth: no credential presented on %s", route)
        raise auth_error(
            ErrorCode.AUTH_REQUIRED,
            message=f"No authentication credential presented for {route}",
        )

    user_id = await _user_id_from_token(token)
    if user_id:
        return user_id

    _reject_unverifiable_token(token, route=route)
    raise AssertionError("unreachable — _reject_unverifiable_token always raises")


# The header the Home Screen widget authenticates with. Not `Authorization`, deliberately: the
# two credentials are not interchangeable, and giving the widget token its own header means a
# route can never accept it by accident just because it reads a bearer.
WIDGET_TOKEN_HEADER = "X-Caydex-Widget-Token"


async def get_widget_caller(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    x_widget_token: Optional[str] = Header(None, alias=WIDGET_TOKEN_HEADER),
    request: Request = None,
) -> str:
    """Resolve the caller of the widget's market-data route: a session OR a widget token.

    ⚠️ **One of exactly TWO dependencies that accept a non-session credential, and it must stay
    attached to exactly one route** (`/widget/market-mover`). The other is
    `get_holdings_grant_caller` below — a DIFFERENT credential (an opaque, server-revocable
    Holdings grant, migration 216) on a different header and a third router. The market widget
    token must never gain a holdings scope. `tests/test_widget_token_auth.py` pins both
    allow-lists.

    Why it exists: `CaydexWidgets` is a separate process with no credential and no way to refresh
    one, but the route it calls serves FMP data, which End-User Display Rights permit only
    "through the Licensee's authenticated platform" (auth.md §1a). So the widget needs *a*
    credential, and the session token cannot be it — see the WIDGET TOKEN block in
    `core/security.py` for the full argument.

    Order matters. A **bearer is checked first and, if present, is decisive**: the app itself
    calls this route through `APIClient`, and a present-but-invalid bearer must produce
    `AUTH_TOKEN_INVALID` so the client refreshes and retries (auth.md §4). Falling back to the
    widget header there would silently downgrade a signed-in user to the widget's identity — the
    same "never quietly downgrade a failed credential" rule that §4 exists to enforce.

    Returns the user id purely so the rate limiter can bucket per caller; the route itself is
    market-wide and does not read it.
    """
    route = _route_of(request)

    bearer = credentials.credentials.strip() if credentials else None
    if bearer:
        user_id = await _user_id_from_token(bearer)
        if user_id:
            return user_id
        _reject_unverifiable_token(bearer, route=route)

    token = (x_widget_token or "").strip()
    if token:
        user_id = decode_widget_token(token)
        if user_id:
            return user_id
        logger.warning("widget: unverifiable widget token on %s", route)
        raise auth_error(
            ErrorCode.AUTH_TOKEN_INVALID,
            message=f"Widget token failed verification on {route}",
        )

    logger.info("widget: no credential presented on %s", route)
    raise auth_error(
        ErrorCode.AUTH_REQUIRED,
        message=f"No authentication credential presented for {route}",
    )


# ── The Holdings widget grant (migration 216) ──────────────────────────────────────────────
#
# The header the Home Screen extension sends its HOLDINGS key in. Its own header — never
# `Authorization`, never the market widget token's — so no route can accept it by accident just
# because it reads a bearer, and the key can never be mistaken for either other credential.
# `frontend/ios/Shared/WidgetAPIConfig.swift` `holdingsTokenHeader` must equal it.
HOLDINGS_GRANT_HEADER = "X-Caydex-Holdings-Token"

#: Per-source-address bound, BEFORE any database read, on the holdings router. Raised from 120
#: because woken extensions share carrier NAT; the per-grant limiter is the real bound (a 256-bit
#: key cannot be guessed, so this only caps the cost of a garbage-key flood).
HOLDINGS_GRANT_IP_LIMIT = 300
HOLDINGS_GRANT_IP_WINDOW_SECONDS = 60

_HOLDINGS_SESSION_ENDED_COPY = "Open Caydex to load your holdings."


@dataclass(frozen=True)
class HoldingsGrantCaller:
    """Who a Holdings grant belongs to. The user comes from the GRANT ROW, never a header."""
    user_id: str
    grant_id: str


def _holdings_refusal(code: ErrorCode, *, route: str, why: str, key: str = "") -> HTTPException:
    """Log (WARNING, never the key) and build one holdings-grant refusal (auth.md §3)."""
    logger.warning(
        "widget holdings: refused on %s — %s (%s)%s",
        route, code.value, why, f" key={key}" if key else "",
    )
    return auth_error(
        code,
        message=f"Holdings grant refused on {route}: {why}",
        user_message=_HOLDINGS_SESSION_ENDED_COPY if code != ErrorCode.AUTH_REQUIRED else None,
    )


async def get_holdings_grant_caller(
    request: Request = None,
    x_holdings_token: Optional[str] = Header(None, alias=HOLDINGS_GRANT_HEADER),
    supabase: Client = Depends(get_supabase),
) -> HoldingsGrantCaller:
    """Resolve the caller of the Holdings widget routes from the device's grant key.

    The router dependency of `widget.widget_holdings_router` — exactly two routes,
    `GET /widget/holdings-mover` and `POST /widget/holdings-grant/revoke`. It takes NO
    `HTTPBearer` and never reads `Authorization`: a session bearer alongside changes nothing, and
    the grant row alone decides the user. It also NEVER reads `WIDGET_HOLDINGS_GRANTS_ENABLED`
    (that switch sits on the data route only), so a device can always revoke its key — and it
    never calls `_decode_access_token` / `_reject_if_password_changed_since_issue`: liveness and
    eviction are decided by migration 216's ONE SQL predicate, never by the fail-open Python
    helper (`tests/test_widget_holdings_grant_auth.py` scans this body for all three).

      1. no header (or blank)       → 401 AUTH_REQUIRED (first: the licence gate's contract)
      2. not `cwh1_` + 43 base64url → 401 AUTH_TOKEN_INVALID, no database read
      3. per-IP bound               → 429, before any database read
      4. `check_widget_holdings_grant`:
           unknown                           → 401 AUTH_TOKEN_INVALID
           revoked / expired / evicted       → 401 AUTH_SESSION_EXPIRED
           account_missing                   → 401 AUTH_ACCOUNT_NOT_FOUND
           a store error, schema missing, an
           unusable answer                   → 503 AUTH_UNAVAILABLE (ERROR, with the stack)

    The client's "key refused" allow-list is exactly {AUTH_TOKEN_INVALID, AUTH_SESSION_EXPIRED,
    AUTH_ACCOUNT_NOT_FOUND}; anything else keeps the tile's last snapshot.
    """
    route = _route_of(request)
    presented_token = (x_holdings_token or "").strip()
    if not presented_token:
        raise _holdings_refusal(ErrorCode.AUTH_REQUIRED, route=route, why="no holdings key")

    if not holdings_grants.is_well_formed(presented_token):
        raise _holdings_refusal(ErrorCode.AUTH_TOKEN_INVALID, route=route, why="malformed key")

    if not rate_limiter.is_allowed(
        f"widget_holdings_ip:{trusted_client_ip(request)}",
        HOLDINGS_GRANT_IP_LIMIT, HOLDINGS_GRANT_IP_WINDOW_SECONDS,
    ):
        logger.warning("widget holdings: per-IP limit reached on %s", route)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded. Please try again later.",
            headers={"Retry-After": str(HOLDINGS_GRANT_IP_WINDOW_SECONDS)},
        )

    hashed = holdings_grants.key_hash(presented_token)
    label = holdings_grants.hash_label(hashed)
    try:
        result = await asyncio.to_thread(holdings_grants.check, supabase, hashed)
    except Exception as e:  # noqa: BLE001 — every store failure is a 503, never "allowed"
        logger.error(
            "widget holdings: grant check failed on %s key=%s (%s: %s) — 503",
            route, label, type(e).__name__, e, exc_info=True,
        )
        raise auth_error(
            ErrorCode.AUTH_UNAVAILABLE,
            message=f"Holdings grant check unavailable on {route}: {type(e).__name__}",
        )

    if result.status == "live" and result.user_id and result.grant_id:
        return HoldingsGrantCaller(user_id=result.user_id, grant_id=result.grant_id)
    if result.status == "unknown":
        raise _holdings_refusal(
            ErrorCode.AUTH_TOKEN_INVALID, route=route, why="unknown key", key=label,
        )
    if result.status in ("revoked", "expired", "evicted"):
        raise _holdings_refusal(
            ErrorCode.AUTH_SESSION_EXPIRED, route=route, why=f"grant {result.status}", key=label,
        )
    if result.status == "account_missing":
        raise _holdings_refusal(
            ErrorCode.AUTH_ACCOUNT_NOT_FOUND, route=route, why="account missing", key=label,
        )
    logger.error(
        "widget holdings: grant check answered %r on %s key=%s — 503",
        result.status, route, label,
    )
    raise auth_error(
        ErrorCode.AUTH_UNAVAILABLE,
        message=f"Holdings grant check answered {result.status!r} on {route}",
    )


async def require_holdings_grants_enabled() -> None:
    """503 AUTH_UNAVAILABLE while `WIDGET_HOLDINGS_GRANTS_ENABLED` is off.

    On the DATA route only (`GET /widget/holdings-mover`), never on the holdings router: a
    router-level dependency runs for every route, so the switch there would 503 the revoke and
    leave an offline sign-out's grant alive. Read at call time (a restart applies a change).
    """
    if not settings.WIDGET_HOLDINGS_GRANTS_ENABLED:
        logger.info("widget holdings: the grants switch is off — 503")
        raise auth_error(
            ErrorCode.AUTH_UNAVAILABLE,
            message="Holdings widget grants are switched off (WIDGET_HOLDINGS_GRANTS_ENABLED)",
        )


def _latest_eviction_stamp(user_row: dict) -> tuple[Optional[str], Optional[str]]:
    """(the stamp to compare against, which column it came from) — the LATER of
    `password_changed_at` (105) and `sessions_revoked_at` (214), or (None, None) when neither is
    set. Unparsable values are returned as they are; the caller's parse decides."""
    stamps = [
        (user_row.get("sessions_revoked_at"), "sessions_revoked_at"),
        (user_row.get("password_changed_at"), "password_changed_at"),
    ]
    present = [(v, k) for v, k in stamps if v]
    if not present:
        return None, None
    if len(present) == 1:
        return present[0]

    def _key(item):
        dt = datetime.fromisoformat(str(item[0]).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    try:
        return max(present, key=_key)
    except (TypeError, ValueError):
        # One of the two is unreadable. Prefer the readable one so the eviction still applies.
        for value, column in present:
            try:
                _key((value, column))
                return value, column
            except (TypeError, ValueError):
                continue
        return present[0]


def _reject_if_password_changed_since_issue(token: str, user_row: dict) -> None:
    """401 when `token` predates `password_changed_at` OR `sessions_revoked_at`.

    The app mints its own JWTs and validates them on signature + expiry alone, so without
    this a password reset (migration 105) or a "sign out of all devices" (214) would leave a
    thief's tokens working. The `iat` claim already present in every token is the comparison
    point; the later of the two stamps is the boundary. Kept under its 105-era name.

    Fails OPEN on anything unexpected — a parse quirk must not lock out a legitimate user.
    (The REFRESH path fails closed instead; there a quirk would mint, here it only reads.)
    """
    changed_at, column = _latest_eviction_stamp(user_row)
    if not changed_at:
        return
    try:
        payload = _decode_access_token(token)
        issued_at = payload.get("iat") if payload else None
        if issued_at is None:
            # Unreachable for a token that got this far: `create_access_token` always stamps
            # `iat`, and no Supabase token is accepted as a bearer any more.
            logger.warning(
                "access token for user=%s carries no iat — eviction check skipped",
                user_row.get("id"),
            )
            return
        changed_dt = datetime.fromisoformat(str(changed_at).replace("Z", "+00:00"))
        if changed_dt.tzinfo is None:
            changed_dt = changed_dt.replace(tzinfo=timezone.utc)
        issued_dt = datetime.fromtimestamp(float(issued_at), tz=timezone.utc)
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(
            "%s comparison failed (%s: %s) — allowing the token",
            column, type(e).__name__, e,
        )
        return

    # Compare at WHOLE-SECOND granularity, because that is all `iat` has.
    #
    # JWTs carry `iat` as an integer POSIX timestamp, while `password_changed_at` is written
    # with microsecond precision. A token minted immediately after the stamp therefore floors
    # BELOW it — e.g. stamp 12:00:00.604382, iat 12:00:00 — and a naive `<` rejects a
    # credential that is genuinely newer than the change. That defeated the replacement tokens
    # `POST /auth/change-password` hands back (they are minted in the same second as the stamp,
    # so they were rejected ~100% of the time), and it could also 401 a legitimate user who
    # signed in again within the same second as their own reset.
    #
    # Flooring the stamp costs at most a one-second window: a token issued during the same
    # wall-clock second as the change survives. Anything from any earlier second is still
    # evicted, which is the property this control exists to provide.
    if issued_dt < changed_dt.replace(microsecond=0):
        logger.info(
            "Rejecting token for user=%s: issued %s, %s %s",
            user_row.get("id"), issued_dt.isoformat(), column, changed_dt.isoformat(),
        )
        signed_out_everywhere = column == "sessions_revoked_at"
        raise auth_error(
            ErrorCode.AUTH_SESSION_EXPIRED,
            message=(
                f"Token issued {issued_dt.isoformat()} predates "
                f"{'the sign-out-all' if signed_out_everywhere else 'the password change'} at "
                f"{changed_dt.isoformat()} for user={user_row.get('id')}"
            ),
            user_message=(
                "You were signed out on all devices. Please sign in again."
                if signed_out_everywhere else None
            ),
        )


async def get_access_token_claims(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> dict:
    """The caller's verified access-token claims (`sid`, `auth_time`, …), or {}.

    For a route that ALSO depends on a strict dependency (which is what rejects a bad token);
    this one never raises, so it can only ever add information. Used by account deletion to read
    `auth_time` (SEC-11).
    """
    token = credentials.credentials.strip() if isinstance(credentials, HTTPAuthorizationCredentials) else None
    if not token:
        return {}
    try:
        payload = _decode_access_token(token)
    except Exception:  # noqa: BLE001 — the strict dependency on the route already answered
        return {}
    return payload if isinstance(payload, dict) else {}


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    user_id: str = Depends(get_current_user_id),
    supabase: Client = Depends(get_supabase),
    request: Request = None,
) -> dict:
    """Get current user record from DB.

    Also enforces password-change token invalidation: a token minted before the account's
    last password change is rejected here. Free to check — the `select("*")` below already
    returns `password_changed_at` (migration 105), so there is no extra round-trip.
    """
    try:
        # limit(1), NOT single(). PostgREST answers `single()` on zero rows with a 406 /
        # PGRST116, which postgrest-py raises as APIError — an ordinary exception that the
        # `except Exception` below turns into a **500 "Error fetching user data"**. The
        # intended 404 was therefore unreachable, and more importantly a 500 is not an auth
        # error: iOS `AppError.isAuthError` covers only unauthorized/tokenExpired/forbidden,
        # so the client keeps a token that can never resolve and retries forever instead of
        # signing the user out. Same idiom already used by get_current_user_or_guest below.
        # OFF THE LOOP. `supabase.Client` is the SYNC SDK, so this is a blocking HTTP
        # round trip — and this dependency backs every `.signInRequired` route (136 of
        # 147 per auth.md), on a single uvicorn worker. A launch fan-out of ~14
        # authenticated requests therefore serialised ~14 Railway→Supabase RTTs of dead
        # loop before any handler even started, and a Supabase edge stall (the 520/525
        # pages in `project_supabase_transient_520`) froze the whole instance behind
        # whichever request hit it first. The module already moved the JWKS fetch off the
        # loop for exactly this reason; the DB read was left behind.
        result = await asyncio.to_thread(
            lambda: supabase.table("users").select("*").eq("id", user_id).limit(1).execute()
        )
        rows = result.data or []
        if not rows:
            # 401, not 404: the token is valid but names an account that no longer exists
            # (deleted, or a signup whose trigger never seeded public.users). The client must
            # drop the credential, and only an auth error makes it do that.
            logger.warning(
                "auth: valid token for user=%s but no public.users row on %s — "
                "treating as unauthenticated",
                user_id, _route_of(request),
            )
            raise auth_error(
                ErrorCode.AUTH_ACCOUNT_NOT_FOUND,
                message=f"Token names user={user_id} with no public.users row",
            )

        # `credentials` cannot be None here: get_current_user_id already raised AUTH_REQUIRED
        # when no credential was presented, and this dependency only runs after it resolves.
        #
        # ⚠️ `.strip()` is load-bearing, not tidiness. `get_current_user_id` strips before it
        # verifies, so a padded bearer authenticates fine — but this call used to receive the
        # RAW value, fail to decode it, hit the fail-open `except Exception` inside, and
        # return the user anyway. Net effect: `Authorization: Bearer  <token>` (two spaces —
        # FastAPI splits on the FIRST space only, so the credential keeps a leading one)
        # authenticated AND skipped password-change eviction, so a stolen token survived the
        # victim's password reset. Both call sites must normalise identically.
        _reject_if_password_changed_since_issue(credentials.credentials.strip(), rows[0])
        return rows[0]
    except HTTPException:
        raise
    except Exception as e:
        # 503, not 500. A read failure here is transient and RETRYABLE, and the difference is
        # load-bearing on the client: iOS does not classify a 500 as an auth error, so it kept a
        # perfectly good token bound to a request that could never resolve and retried forever.
        # It also has to match `get_current_user_or_guest`, which already answered 503 for this
        # exact condition — one failure mode must not have two contracts.
        logger.error(
            "auth: users read failed for user=%s on %s: %s: %s",
            user_id, _route_of(request), type(e).__name__, e, exc_info=True,
        )
        raise auth_error(
            ErrorCode.AUTH_UNAVAILABLE,
            message=f"users read failed: {type(e).__name__}: {str(e)[:200]}",
        )


async def get_optional_user_id(
    authorization: Optional[str] = Header(None),
    request: Request = None,
) -> Optional[str]:
    """Optional auth: the caller's user id, or None when they presented no credential.

    "No credential" and "a credential that failed" are NOT the same thing, and conflating them
    is the defect this rewrite exists to remove. Previously ANY unverifiable token returned
    None, so a signed-in user whose access token had expired was silently served as an
    anonymous caller with a 200 — the client had no way to learn its session had died, so it
    never refreshed, and the user spent the rest of the run as a guest holding a good token.

    Now: no header → None (guest, unchanged). Header present but unverifiable → 401
    AUTH_TOKEN_INVALID, which is what makes the client refresh and heal.
    """
    token = _bearer_from_header(authorization)
    if token is None:
        return None

    user_id = await _user_id_from_token(token)
    if user_id:
        return user_id

    _reject_unverifiable_token(token, route=_route_of(request))
    return None  # unreachable — _reject_unverifiable_token always raises


# TEMP: shared guest user used by research/credits endpoints while the
# iOS login UI is not yet built. Backed by a real auth.users row +
# public.users row + user_credits row (50 credits seeded). Switch back
# to strict get_current_user once SignInView is wired into RootView.
GUEST_USER_ID = "00000000-0000-4000-8000-00000000dead"


async def get_current_user_or_guest(
    authorization: Optional[str] = Header(None),
    supabase: Client = Depends(get_supabase),
    request: Request = None,
) -> dict:
    """The authenticated user, or the shared guest when NO credential was presented.

    The middle case is the one that changed. A bearer token that fails verification (expired,
    bad signature, or a refresh token used as an access token) used to fall through to the guest
    sentinel and return **200 with the guest's data** — the single largest source of "auth is
    unreliable app-wide". This dependency (directly or via the three `*_identity` wrappers)
    backs ~100 routes, so a signed-in user whose token quietly died was served the guest
    watchlist, the guest reports, and the guest credit balance, indistinguishably from being
    signed out. Nothing on the wire told the client to refresh, so nothing ever did.

    It now raises AUTH_TOKEN_INVALID for that case. Callers who legitimately have no account —
    every real guest — send no `Authorization` header at all and are completely unaffected;
    that path still returns the sentinel. `X-Guest-Id` continues to partition them per install.
    """
    token = _bearer_from_header(authorization)
    if token is not None:
        user_id = await _user_id_from_token(token)
        if not user_id:
            _reject_unverifiable_token(token, route=_route_of(request))

        if user_id:
            # A VALID token resolved to a real user_id. A transient users-table read
            # failure here must NOT silently fall through to the shared guest — that
            # would serve the guest's balance to a signed-in user and skip their
            # monthly reset. Surface a retryable error instead. (limit(1), not
            # single(), so "no row" is an empty list, not an exception.)
            try:
                result = await asyncio.to_thread(   # same reason as get_current_user above
                    lambda: supabase.table("users").select("*").eq("id", user_id).limit(1).execute()
                )
            except Exception as e:
                logger.error(
                    "auth: users read failed for authenticated user=%s on %s: %s: %s",
                    user_id, _route_of(request), type(e).__name__, e, exc_info=True,
                )
                raise auth_error(
                    ErrorCode.AUTH_UNAVAILABLE,
                    message=f"users read failed: {type(e).__name__}: {str(e)[:200]}",
                )
            rows = result.data or []
            if rows:
                # Same password-change eviction `get_current_user` applies (migration 105).
                # It was missing here, and THIS is the dependency most authenticated routes
                # actually use — directly (chat, reports, research, analytics) and indirectly
                # via get_watchlist_identity / get_learn_identity. So a stolen access token kept
                # reading and writing the victim's data for the rest of its 24-hour life after
                # the victim reset their password; only POST /auth/refresh turned the thief away.
                # Free to check: the select("*") above already returned password_changed_at.
                _reject_if_password_changed_since_issue(token, rows[0])
                return rows[0]
            # Valid token but no public.users row (rare — the signup trigger seeds it).
            # Fall through to guest as before rather than 500 a first-launch edge.
            #
            # LOG IT. This is a silent privilege DEMOTION: the caller proved a valid token and
            # is nonetheless served the shared guest sentinel — guest credits, guest watchlist,
            # someone else's data — with a 200. Undiagnosable from logs without this line, and
            # CLAUDE.md requires an intentionally non-fatal degradation to say so.
            logger.warning(
                "Valid token for user=%s resolved NO public.users row — serving the shared "
                "guest identity instead (check the signup trigger for this account)",
                user_id,
            )

    return {"id": GUEST_USER_ID, "email": "guest@local", "tier": "free"}


# Fixed namespace for deriving a per-install guest id. Random once, constant
# forever — changing it orphans every guest's Learn progress.
_GUEST_NAMESPACE = uuid.UUID("6f9d3c2a-1e57-4a2b-9c84-5b1d0e7a3f6c")


def guest_user_id_for(install_id: Optional[str]) -> str:
    """Stable pseudo-user id for one app INSTALL.

    Every install currently authenticates as the same ``GUEST_USER_ID`` (the iOS
    login UI is not built yet and no request carries a Bearer token). Because the
    Learn stores union-merge the server's set into the local one, that meant one
    user's completed lessons and bookmarks were merged into EVERY other user's
    app. This derives a distinct id per install instead.

    UUID5 over a fixed namespace, so:
      * the id is deterministic — the same install always resolves to the same
        row set, across app restarts and backend deploys;
      * a client cannot impersonate a real account by sending someone's uuid,
        because the value it sends is HASHED, never used directly.

    Returns the shared ``GUEST_USER_ID`` when no install id is supplied, which is
    what already-shipped app versions do — their behaviour is unchanged.
    """
    if not install_id:
        return GUEST_USER_ID
    cleaned = install_id.strip()[:200]
    if not cleaned:
        return GUEST_USER_ID
    return str(uuid.uuid5(_GUEST_NAMESPACE, cleaned))


async def get_identity_only_user(
    authorization: Optional[str] = Header(None),
) -> dict:
    """Caller identity from the TOKEN ALONE — no database read, cannot raise.

    For fire-and-forget instrumentation. `get_current_user_or_guest` reads `public.users` and
    deliberately raises 503 when that read fails, so a signed-in user's request is never
    silently served the guest's data. Correct for data endpoints — and wrong for analytics,
    which promises in its own module docstring that it "can never break the app": the iOS
    `Analytics` actor removes events from its buffer BEFORE the request and does not re-queue
    on failure, so a 503 here silently destroys the batch. A Supabase blip would blind the
    telemetry that exists to detect Supabase blips.

    Only `identity_key()` is needed downstream, and for an authenticated caller that is just
    the token's `sub` — which is already in hand without touching the database.

    ⚠️ DELIBERATE CARVE-OUT — do not "fix" this to match the others. Every sibling dependency
    now raises AUTH_TOKEN_INVALID for an unverifiable bearer, so that a dead session announces
    itself instead of being silently served guest data. This one must NOT, for the reason above:
    it backs analytics, whose whole contract is that instrumentation can never break the
    product, and whose client discards the batch on any error. A bad token here costs one
    mis-bucketed telemetry row; raising would cost the batch. It is logged so the degradation is
    visible, per CLAUDE.md's no-silent-degradation rule. `tests/test_auth_dependency_matrix.py`
    pins the non-raising behaviour.
    """
    token = _bearer_from_header(authorization)
    if token is not None:
        user_id = await _user_id_from_token(token)
        if user_id:
            return {"id": user_id, "email": "", "tier": "free"}
        logger.warning(
            "auth: unverifiable bearer on the identity-only path — bucketing as guest rather "
            "than raising (analytics must never break the app); telemetry for this caller is "
            "attributed to their install, not their account",
        )
    return {"id": GUEST_USER_ID, "email": "guest@local", "tier": "free"}


# ─────────────────────────────────────────────────────────────────────────────────────
# The five *_identity dependencies — STRICT since the account-only redesign.
#
# WHAT CHANGED AND WHY. These used to resolve a signed-out caller to a PER-INSTALL guest
# (a uuid5 of the client-chosen `X-Guest-Id`), which is what made watchlists, portfolios,
# chat and Learn progress work without an account. FMP's signed Order Form grants
# End-User Display Rights only — Exhibit A's *Access-Restricted External Display*, i.e.
# their market data may be shown solely "through the Licensee's authenticated platform."
# Public External Display was declined. Serving market data to a signed-out caller is
# therefore outside the licence, so every one of these now requires a real account.
#
# THREE THINGS DELIBERATELY KEPT, each of which would be a real defect to "clean up":
#
#   1. `is_guest: False` is still stamped, and must be. Call sites read it with a
#      FAIL-SAFE default — the whale profile route (`whales.get_whale_profile`) passes
#      `is_guest=bool(user.get("is_guest", True))`, i.e. absent means DENY. Whale
#      force-refresh is OPERATOR-ONLY: the route also passes `is_operator`
#      (`whales._is_operator`: `users.is_admin` strictly True, or an `X-Admin-Token`
#      matching `settings.ADMIN_TOKEN`), a plain account's flag is ignored, and
#      `WhaleService._get_whale_profile_ungated` honours the flag only for a non-guest
#      operator. Returning a bare `get_current_user` row here would silently classify every
#      signed-in user as a guest and disable force-refresh for the operators too, with
#      nothing failing loudly. The key must be present and explicitly False.
#
#   2. They delegate to `get_current_user`, not to a hand-rolled check. That is what
#      preserves the whole credential grid: AUTH_REQUIRED (no credential — client must NOT
#      clear its Keychain) vs AUTH_TOKEN_INVALID vs AUTH_ACCOUNT_NOT_FOUND vs
#      AUTH_SESSION_EXPIRED vs AUTH_UNAVAILABLE (503, retryable). Collapsing those into one
#      401 is how "you tapped something needing an account" becomes "your session expired".
#      See `.claude/rules/auth.md` §2 and §3.
#
#   3. They stay FIVE separate functions rather than one alias. The point was never the
#      body — it is that a change to one table's identity semantics cannot silently
#      re-partition another. That property is worth more than the duplication costs.
#
# `guest_user_id_for()` is NOT dead and must not be deleted: `RateLimitChecker` and
# `identity_key` below still use it as the rate-limit bucket key for unauthenticated
# callers, and after the wall `/auth/login` and `/auth/register` are the only
# unauthenticated surface in the app — precisely the one that most needs bucketing.
# ─────────────────────────────────────────────────────────────────────────────────────


async def get_learn_identity(user: dict = Depends(get_current_user)) -> dict:
    """Identity for the LEARN routes. Strict: a real account, or 401.

    Was per-install guest-partitioned (migrations 066/067 dropped
    `user_learn_progress`'s FK so a synthetic uuid could own rows). Those rows still
    exist and are still claimable via `POST /users/me/claim-guest-data`, which is why
    that endpoint outlives the guest product.
    """
    return {**user, "is_guest": False}


async def get_profile_identity(user: dict = Depends(get_current_user)) -> dict:
    """Identity for the INVESTOR PROFILE routes. Strict: a real account, or 401.

    ⚠️ Onboarding captures this profile, and it used to run BEFORE an account existed.
    The iOS gate order is now disclaimer → sign-in → onboarding precisely so this
    dependency can be strict; reverse it and every onboarding answer is silently dropped
    on a 401 the client never surfaces.
    """
    return {**user, "is_guest": False}


async def get_research_identity(user: dict = Depends(get_current_user)) -> dict:
    """⚠️ NOT WIRED TO ANY ROUTE, and must stay that way.

    Kept only so the name resolves for the two source-scan tests that fail the build if
    `Depends(get_research_identity)` ever reappears in `research.py`. AI generation is
    account-only because it costs real money per run (~17 Gemini + ~20 FMP calls); the
    predecessor metered guests against a rotatable client-chosen header, i.e. not at all.
    """
    return {**user, "is_guest": False}


async def get_chat_identity(user: dict = Depends(get_current_user)) -> dict:
    """Identity for the CHAT routes. Strict: a real account, or 401.

    Note for readers of `chat.py`: its `user.get("is_guest")` branches (the guest daily
    free-turn quota) are now unreachable, because this always returns False. They are
    left in place rather than excised — they fail SAFE (a guest would be charged nothing
    and is impossible to construct), and removing them touches the credit path, which is
    the one place in the app where a mistake mints or destroys money.
    """
    return {**user, "is_guest": False}


async def get_watchlist_identity(user: dict = Depends(get_current_user)) -> dict:
    """Identity for WATCHLIST / TRACKING / PORTFOLIOS / WHALES / HOME / UPDATES / WIDGET.

    The widest surface of the five — ~28 routes. Before migration 108 every signed-out
    user wrote `watchlist_items` under the shared `GUEST_USER_ID`, so one guest adding a
    ticker put it on every other guest's Tracking tab. 108 fixed that by dropping the FK
    and partitioning per install; the wall now removes the guest case entirely.

    ⚠️ The dropped FK does NOT come back. `watchlist_items` and `portfolios` still have no
    `ON DELETE CASCADE`, so account deletion still depends on the explicit
    `_UNLINKED_USER_TABLES` sweep in the users endpoint. Do not remove that list.
    """
    return {**user, "is_guest": False}


class RateLimitChecker:
    def __init__(self, max_requests: int = 60, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds

    async def __call__(
        self,
        user_id: Optional[str] = Depends(get_optional_user_id),  # TEMP: guest fallback
        x_guest_id: Optional[str] = Header(None, alias="X-Guest-Id"),
    ):
        # While research/credits endpoints accept the GUEST_USER_ID, the rate
        # limit must not 401 on missing auth. Unauthenticated callers bucket
        # PER-INSTALL off the X-Guest-Id header (same derivation chat uses), not
        # under one shared "guest" key — a single key gives zero per-attacker
        # protection AND makes real guests 429 each other. Clients that send no
        # header still land on the shared GUEST_USER_ID, so already-shipped app
        # versions are unaffected.
        #
        # The key space is now caller-influenced, which is safe: `rate_limiter`
        # self-bounds at _MAX_TRACKED with idle-drop + FIFO eviction
        # (core/security.py, pinned by tests/test_rate_limiter_bound.py).
        key = user_id or f"guest:{guest_user_id_for(x_guest_id)}"
        if not rate_limiter.is_allowed(key, self.max_requests, self.window_seconds):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded. Please try again later.",
                headers={"Retry-After": str(self.window_seconds)}
            )


StandardRateLimit = Depends(RateLimitChecker(60, 60))


# ── Chat abuse / cost bucketing (OWASP LLM10 — denial-of-wallet) ─────────────

def identity_key(user: dict, x_guest_id: Optional[str]) -> str:
    """The rate-limit + daily-budget bucket key for a caller.

    A real signed-in account keys off its own user id. An unauthenticated caller
    (the shared ``GUEST_USER_ID``) keys off a PER-INSTALL id derived from the
    ``X-Guest-Id`` header (:func:`guest_user_id_for`), so one guest install can't
    exhaust another's rate limit or daily budget.

    IMPORTANT: this is ONLY an abuse/cost bucket — it is NEVER written as
    ``chat_sessions.user_id``. That column is now written from :func:`get_chat_identity`
    instead — migration 111 dropped its FK so each guest install owns its own chat history
    (it used to be one shared bucket that any guest could read, rename and delete).
    """
    uid = user.get("id")
    if uid and uid != GUEST_USER_ID:
        return uid
    return guest_user_id_for(x_guest_id)


# Historical name — chat was the first caller. Kept so existing imports and the
# docs that reference it keep working.
chat_identity_key = identity_key


class IdentityRateLimitChecker:
    """Per-user (per-install for guests) sliding-window rate limit.

    ``bucket`` namespaces the counter so unrelated surfaces don't share a
    window — but every endpoint using the SAME bucket does share one, which is
    deliberate: the two chat endpoints must not let a caller dodge the limit by
    alternating between them.
    """

    def __init__(self, bucket: str, max_requests: int, window_seconds: int = 60):
        self.bucket = bucket
        self.max_requests = max_requests
        self.window_seconds = window_seconds

    async def __call__(
        self,
        user: dict = Depends(get_current_user_or_guest),
        x_guest_id: Optional[str] = Header(None, alias="X-Guest-Id"),
    ) -> None:
        key = f"{self.bucket}:{identity_key(user, x_guest_id)}"
        if not rate_limiter.is_allowed(key, self.max_requests, self.window_seconds):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded. Please slow down and try again shortly.",
                headers={"Retry-After": str(self.window_seconds)},
            )


ChatRateLimit = Depends(
    IdentityRateLimitChecker("chat", settings.CHAT_RATE_LIMIT_PER_MINUTE, 60)
)


class UserIdRateLimitChecker(IdentityRateLimitChecker):
    """`IdentityRateLimitChecker` keyed on the TOKEN's user id — no database read.

    The base class resolves the caller through `get_current_user_or_guest` (a `users` read
    per request). The market-data routers already run the token-only `get_current_user_id`
    at router level, so a limiter there must not add a second round trip to every one of the
    ~15 requests a detail screen fires; it keys on the same token-derived id instead.
    Account-only routes never see a guest, so no per-install fallback is needed.
    """

    async def __call__(  # type: ignore[override]
        self,
        user_id: str = Depends(get_current_user_id),
    ) -> None:
        key = f"{self.bucket}:{user_id}"
        if not rate_limiter.is_allowed(key, self.max_requests, self.window_seconds):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded. Please slow down and try again shortly.",
                headers={"Retry-After": str(self.window_seconds)},
            )


#: Router-level ceiling on every market-data route — see `MARKET_RATE_LIMIT_PER_MINUTE`.
MarketRateLimit = Depends(
    UserIdRateLimitChecker("market", settings.MARKET_RATE_LIMIT_PER_MINUTE, 60)
)
#: The tighter bound on handlers that cost ~5 FMP calls on a cache miss (growth,
#: profit-power, health-check, financials-full, revenue-breakdown, fundamentals).
MarketFanoutRateLimit = Depends(
    UserIdRateLimitChecker("market_fanout", settings.MARKET_FANOUT_RATE_LIMIT_PER_MINUTE, 60)
)
#: The handlers that cost more again on a miss — Earnings (~4 FMP calls) and Signal of
#: Confidence (~9) — share their own, tighter bucket (2026-12-21, FIN-X-2): under the router
#: ceiling alone one account could spend ~2,700 FMP calls a minute through Signal of
#: Confidence. A separate bucket, so a tab open never spends the fan-out routes' headroom.
MarketFanoutHeavyRateLimit = Depends(
    UserIdRateLimitChecker(
        "market_fanout_heavy", settings.MARKET_FANOUT_HEAVY_RATE_LIMIT_PER_MINUTE, 60,
    )
)


class NewsHistoryRateLimitChecker(UserIdRateLimitChecker):
    """`UserIdRateLimitChecker` that spends a token only on a DEEP news page (``offset > 0``).

    Review round 4 (r4-contract-1): a deep page on a cold scope reaches back into FMP's
    history — up to `news_cache_service._HISTORY_MAX_CALLS` (3) FMP calls and ~200 cache
    rows per request, and the per-scope dedup does not help a loop over distinct tickers.
    Under the router's 300/min market ceiling alone one account could spend ~900 FMP
    calls/min, over the plan's window. Page 0 (every detail screen's first read) stays on
    the market ceiling only; it never touches this bucket.

    ``offset`` is the SAME query parameter the five ``GET /{symbol}/news`` handlers declare,
    with EXACTLY their bounds (0..`MAX_NEWS_OFFSET`): an out-of-range offset fails this
    dependency's validation too, so it is a 422 that spends no token, never a pass here and
    a different refusal there.
    """

    async def __call__(  # type: ignore[override]
        self,
        user_id: str = Depends(get_current_user_id),
        offset: Annotated[int, Query(ge=0, le=MAX_NEWS_OFFSET)] = 0,
    ) -> None:
        if offset > 0:
            await super().__call__(user_id=user_id)


#: The deep-page bound on the five detail news routes (`GET /{symbol}/news` on stocks, ETFs,
#: crypto, indices, commodities). Its OWN bucket, not `market_fanout`: that one is shared
#: with the ~5 fan-out routes every detail screen open fires, and a reader paging a News tab
#: must not lose those. 60 deep pages/min ≈ 180 FMP calls/min worst case per account (the
#: same order as the fan-out bound); a person paging makes a few a minute.
NewsHistoryRateLimit = Depends(NewsHistoryRateLimitChecker("news_history", 60, 60))
#: The six ``POST …/news/enrich`` routes (Updates + the five detail News tabs). Their own
#: bucket (review round 5, r5-contract-enrich-1): a row the server holds as unsummarisable
#: is answered bare at once, and an app build that re-sends it on every scroll pass would
#: otherwise spend the account's shared `StandardRateLimit` window — turning the next feed
#: read, pull-to-refresh or report request into a 429. Same 60/min as before: enrich is
#: still the gate in front of paid model calls.
NewsEnrichRateLimit = Depends(UserIdRateLimitChecker("news_enrich", 60, 60))
#: The search-screen chips (`GET /search/trending`). Their own bucket: opening a search sheet
#: must never spend the account's market-data allowance. The answer is cached for an hour,
#: so 20/min is only ever reached by a loop.
SearchTrendingRateLimit = Depends(UserIdRateLimitChecker("search_trending", 20, 60))
#: Search picks (`POST /search/picks`) — a tap on a search result. One of the three limits on
#: how far one account can push "Trending searches" (with the per-ticker de-dup and the
#: per-day cap in `search_pick_service`).
SearchPickRateLimit = Depends(UserIdRateLimitChecker("search_pick", 30, 60))
#: Terms of Use acceptance records (`POST /users/me/terms-acceptance`, migration 218). One call
#: per explicit sign-in tap plus a queued retry, so 10/min is only reached by a loop that would
#: otherwise fill the table.
TermsAcceptanceRateLimit = Depends(UserIdRateLimitChecker("terms_acceptance", 10, 60))

# A report generation is ~20x the cost of a chat turn (~17 Gemini + ~20 FMP calls
# on a cache miss), so its window is far tighter than chat's. This is the ONLY
# per-caller control on GET /stocks/{ticker}/report — it was previously
# completely ungated.
ReportRateLimit = Depends(
    IdentityRateLimitChecker("report", settings.REPORT_RATE_LIMIT_PER_MINUTE, 60)
)


class WidgetRateLimitChecker:
    """Per-caller sliding window for the widget's market-data route.

    ⚠️ It cannot use `StandardRateLimit`, and that is not a tuning preference. `StandardRateLimit`
    keys off `get_optional_user_id`, which sees no `Authorization` header on a widget call and
    therefore buckets on `guest:{guest_user_id_for(None)}` — the shared `GUEST_USER_ID`, since the
    extension sends no `X-Guest-Id` either. Every widget on every device in the world would share
    ONE 60-requests-per-minute window: a few hundred installs would 429 each other permanently,
    and the tile has no error state in which to say so.

    Keying on what `get_widget_caller` resolved gives each account its own window whichever
    credential it presented. FastAPI caches the sub-dependency within a request, so the token is
    verified once, not twice.
    """

    def __init__(self, max_requests: int = 60, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds

    async def __call__(self, caller_id: str = Depends(get_widget_caller)) -> None:
        if not rate_limiter.is_allowed(
            f"widget:{caller_id}", self.max_requests, self.window_seconds
        ):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded. Please try again later.",
                headers={"Retry-After": str(self.window_seconds)},
            )


# WidgetKit asks on `WidgetRefreshSchedule`'s cadence (~31/day measured), so 60/min is far above
# anything the extension can legitimately produce; the window exists to bound a stolen token, not
# to shape normal traffic.
WidgetRateLimit = Depends(WidgetRateLimitChecker(60, 60))


class WidgetHoldingsRateLimitChecker:
    """Per-GRANT sliding window for `GET /widget/holdings-mover` (migration 216).

    ⚠️ Never a `UserIdRateLimitChecker`: that one depends on `get_current_user_id`, which would
    401 every extension call (the extension holds no session) — the trap recorded for the market
    route in `tests/test_widget_token_auth.py`. It depends on `get_holdings_grant_caller` instead,
    which FastAPI resolves once per request, and keys on the server's grant id, so two tiles on
    one device share one window and a stolen key cannot spend its owner's other devices' budget.
    The bucket `widget_holdings` is distinct from every other limiter's key space.
    """

    bucket = "widget_holdings"

    def __init__(self, max_requests: int = 30, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds

    async def __call__(
        self, caller: HoldingsGrantCaller = Depends(get_holdings_grant_caller),
    ) -> None:
        if not rate_limiter.is_allowed(
            f"{self.bucket}:{caller.grant_id}", self.max_requests, self.window_seconds
        ):
            logger.warning(
                "widget holdings: per-grant limit reached grant=%s user=%s",
                caller.grant_id, caller.user_id,
            )
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded. Please try again later.",
                headers={"Retry-After": str(self.window_seconds)},
            )


# WidgetKit refreshes a tile ~35 times on a weekday plus ≤ 12 pushes; 30/min per grant is far
# above that and bounds a stolen key.
WidgetHoldingsRateLimit = Depends(WidgetHoldingsRateLimitChecker(30, 60))

# Analytics gets its OWN bucket. Sharing StandardRateLimit's window would let a burst
# of telemetry flushes 429 the user's REAL requests — instrumentation degrading the
# product is precisely what the analytics module forbids. Generous, because a batch is
# one cheap insert, and lossy by design if it's ever hit.
class IdentityOnlyRateLimitChecker(IdentityRateLimitChecker):
    """`IdentityRateLimitChecker` that resolves identity WITHOUT a database read.

    The base class depends on `get_current_user_or_guest`, which raises 503 when the
    `public.users` read fails — so a limiter attached to a fire-and-forget endpoint could
    itself break the very "always 200" promise that endpoint makes, before the handler ever
    ran. Analytics uses this variant; the data endpoints keep the strict one.
    """

    #: Anti-rotation ceiling per source address. The identity bucket is keyed on the
    #: client-chosen `X-Guest-Id`, so a caller who rotates that header per request mints a
    #: fresh bucket every time and the per-identity limit never fires — `POST /events` has
    #: no credential to fall back on. Keyed on `trusted_client_ip` (the one value a caller
    #: cannot forge), set far above the identity figure so a shared network (office, campus,
    #: CGNAT) is never throttled in normal use — the same reasoning as
    #: `CHAT_DAILY_TURN_LIMIT_PER_IP`. Non-protected pool: this is fair-use bounding, not
    #: the credential-guessing tier.
    ip_multiplier: int = 20

    async def __call__(  # type: ignore[override]
        self,
        request: Request,
        user: dict = Depends(get_identity_only_user),
        x_guest_id: Optional[str] = Header(None, alias="X-Guest-Id"),
    ) -> None:
        key = f"{self.bucket}:{identity_key(user, x_guest_id)}"
        if not rate_limiter.is_allowed(key, self.max_requests, self.window_seconds):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please slow down.",
                headers={"Retry-After": str(self.window_seconds)},
            )
        ip_key = f"{self.bucket}:ip:{trusted_client_ip(request)}"
        if not rate_limiter.is_allowed(
            ip_key, self.max_requests * self.ip_multiplier, self.window_seconds,
        ):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please slow down.",
                headers={"Retry-After": str(self.window_seconds)},
            )


AnalyticsRateLimit = Depends(IdentityOnlyRateLimitChecker("analytics", 30, 60))

#: The investor-profile routes. Guest-allowed and row-writing, which is the combination
#: `create_chat_session` already got a limiter for: `user_id` is a uuid5 of the
#: client-chosen `X-Guest-Id`, so rotating that header mints a fresh identity and an
#: unthrottled caller could insert unbounded rows that nothing purges (the per-install
#: bucket is unreachable from account deletion, and `claim-guest-data` can never reclaim a
#: bucket it does not know about). Identity-ONLY, matching analytics: this must not be able
#: to 503 a first-run onboarding save because a `public.users` read blipped.
#: 20/min is far above the UI's ceiling — onboarding writes once, the editor once per Save.
ProfileRateLimit = Depends(IdentityOnlyRateLimitChecker("investor_profile", 20, 60))

#: Profile-picture upload. The one route in the app that accepts a payload measured in
#: hundreds of KB and writes an object to Storage, so it is the one place an authenticated
#: caller can consume real bandwidth and disk on repeat.
#:
#: 6/hour is generous against the UI (a user changes their picture rarely) and tight against
#: a loop. Identity-ONLY because the route's own `get_current_user` has already done the
#: strict `public.users` read — a second one here would only add a way to 503.
#:
#: ⚠️ The bucket string must stay unique across limiters or two features share a counter.
AvatarRateLimit = Depends(IdentityOnlyRateLimitChecker("avatar", 6, 3600))
