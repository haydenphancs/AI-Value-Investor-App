"""The minimum app version: "update Caydex to keep using it" (owner, 2026-12-19).

`MIN_SUPPORTED_APP_VERSION` (Railway, e.g. "1.05"; "" = off) names the oldest App Store version the
API still serves. For a caller whose `X-App-Version` parses BELOW it:

* EVERY response carries `X-Caydex-Min-App-Version`. Apps from 1.05 (19) read it, compare it with
  their own version, and cover the whole app with the "Update Caydex" screen (`AppUpdateGate.swift`).
  They also probe `/health/live` at launch and on each foreground, so the screen shows before sign-in.
* `/api/v1` answers 403 `APP_UPDATE_REQUIRED`, except `_EXEMPT`. This half is for 1.0-1.04, which
  have no update screen: they render `user_message` wherever a load fails.

403, not 426: 1.04's streaming chat decodes a typed body from a 403 and drops a 426's. And never a
401, which those versions read as a dead session and answer by signing the user out.

FAILS OPEN everywhere. No header or an unreadable one (the marketing worker, Apple's webhook, a
script) is never "old"; an unreadable setting is the gate off plus one ERROR. Versions compare part
by part, as Apple compares them: "1.05" is (1, 5), so it is NEWER than "1.1".

Never raise the minimum before that version can be downloaded: there would be nothing to install.

Pure ASGI, not `@app.middleware`: it only reads one header, so it must not wrap SSE streams.
"""

from __future__ import annotations

import logging
from typing import Optional

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import settings
from app.core.client_app_version import AppVersion, parse_app_version

logger = logging.getLogger(__name__)

MIN_VERSION_HEADER = "X-Caydex-Min-App-Version"

_API_PREFIX = "/api/v1/"

# What an outdated app may still do: keep its session, finish a purchase Apple already charged for,
# leave (sign out, delete the account: App Review 5.1.1(v)), and be counted and reached.
# (method, path below /api/v1), exact; only `_EXEMPT_PREFIXES` matches by prefix.
_EXEMPT = frozenset({
    ("POST", "auth/refresh"),
    ("POST", "auth/logout"),
    ("POST", "auth/sign-out-all"),
    ("POST", "auth/reauthenticate"),
    ("POST", "billing/verify"),
    ("POST", "billing/app-store-notifications"),
    # The profile read arms the session at launch. Refused, the app drops to "restoring" with no
    # token, and then sign-out, deletion and the purchase above could not be sent at all.
    ("GET", "users/me"),
    ("DELETE", "users/me"),
    # Sent at every signed-in launch. Refused, 1.0-1.04 say "We couldn't move your saved tickers",
    # a false data-loss warning that tells people to sign in again, which they then cannot do.
    ("POST", "users/me/claim-guest-data"),
    ("GET", "users/me/subscription"),
    ("POST", "users/me/devices"),
    ("DELETE", "users/me/devices"),
    ("POST", "events"),
})
# The Home Screen tiles are not the app: they keep updating, and key revocation must work.
_EXEMPT_PREFIXES = ("widget/",)

_reported_bad_value: Optional[str] = None


def minimum_app_version() -> Optional[AppVersion]:
    """The configured minimum, or None when the gate is off (blank, or unreadable + one ERROR)."""
    global _reported_bad_value
    raw = (settings.MIN_SUPPORTED_APP_VERSION or "").strip()
    if not raw:
        return None
    parsed = parse_app_version(raw)
    if parsed is None and raw != _reported_bad_value:
        _reported_bad_value = raw
        logger.error(
            "MIN_SUPPORTED_APP_VERSION %r is not a version like 1.05 — the update gate is OFF",
            raw[:40],
        )
    return parsed


def log_gate_at_startup() -> None:
    """Say at boot which versions are locked out: the only place a wrong value is seen early."""
    minimum = minimum_app_version()
    if minimum is not None:
        logger.warning(
            "[app-version-gate] ON: app versions below %s must update",
            settings.MIN_SUPPORTED_APP_VERSION.strip(),
        )


def is_exempt(method: str, path: str) -> bool:
    """True when an outdated app may still make this call."""
    if not path.startswith(_API_PREFIX):
        return True
    route = path[len(_API_PREFIX):].rstrip("/")
    return (method.upper(), route) in _EXEMPT or route.startswith(_EXEMPT_PREFIXES)


class AppVersionGateMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        minimum = minimum_app_version()
        if minimum is None:
            await self.app(scope, receive, send)
            return
        raw_version = Headers(scope=scope).get("x-app-version")
        version = parse_app_version(raw_version)
        if version is None or version >= minimum:
            await self.app(scope, receive, send)
            return

        minimum_text = settings.MIN_SUPPORTED_APP_VERSION.strip()

        async def send_flagged(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[MIN_VERSION_HEADER] = minimum_text
            await send(message)

        if is_exempt(scope["method"], scope["path"]):
            await self.app(scope, receive, send_flagged)
            return

        # Local import: app.api.error_response imports from app.*, as main.py's handlers note.
        from app.api.error_response import ErrorCode, make_error_response

        logger.info(
            "[app-version-gate] refused %s %s: app %s is below %s",
            scope["method"], scope["path"], raw_version, minimum_text,
        )
        response = make_error_response(
            ErrorCode.APP_UPDATE_REQUIRED,
            message=f"app version {raw_version} is below the minimum {minimum_text}",
            details={"minimum_version": minimum_text},
        )
        await response(scope, receive, send_flagged)
