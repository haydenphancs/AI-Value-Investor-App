"""The AI consent the caller ACCEPTED (`X-AI-Consent-Version`), outside the chat web-search module.

iOS sends the consent version the user accepted (`AIConsentStore.acceptedVersionForRequests`) and
omits the header while no consent is held. Until 2026-12-10 the only reader was
`chat_web_search_service` (consent v3 = the screen that discloses web search). The portfolio AI
surfaces (the PORTFOLIO chat context and the weekly digest) need the same header, but nothing
outside `chat_tools.py`, `chat_service.py` and `endpoints/chat.py` may import that module
(`tests/test_brave_search_boundary.py`: it is the door to the Brave client). So this is the
NEUTRAL home of the parser, with the SAME semantics, pinned equal over many header values by
`tests/test_portfolio_ai_compliance.py::test_the_neutral_parser_equals_the_chat_parser`.

The function names match `chat_web_search_service`'s on purpose: a later change may make that
module re-export these (one ContextVar for both), and nothing here changes when it does. Until
then the two ContextVars are filled from the same header by their own router dependencies — a
route that reads `client_ai_consent_version()` from HERE must carry
`Depends(capture_client_ai_consent_version)` from HERE (or `read_client_ai_consent_version`).

It FAILS CLOSED, unlike the app version (`app.core.client_app_version`): a missing, unreadable or
older header is not consent.

Owner 2026-12-10, "Re-ask the AI consent once, v4 (Recommended)": a portfolio's holdings reach the
AI provider only for a caller whose accepted consent is at least
`settings.PORTFOLIO_AI_MIN_CONSENT_VERSION` (4, never below — Settings enforces ge=4 at boot, and
a patched or garbage value reads as 4 here). General chat keeps its own minimum.

Owner 2026-12-13, "New wording, ask once more (Recommended)": the weekly summary is written each
Saturday while Portfolio Insights is on, which the v4 screen ("if you … ask for its weekly
summary") did not say. The DIGEST therefore needs `settings.PORTFOLIO_DIGEST_MIN_CONSENT_VERSION`
(5, never below 5 and never below the portfolio minimum above); the portfolio chat stays at 4.
"""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar
from typing import Optional

from fastapi import Header

from app.config import settings

logger = logging.getLogger(__name__)

AI_CONSENT_HEADER = "X-AI-Consent-Version"

# The first consent version whose screen discloses that a portfolio's holdings (tickers, % weights,
# sectors — never dollar amounts, share counts or its name) are sent to the AI provider.
PORTFOLIO_AI_CONSENT_FLOOR = 4
# The first consent version whose screen says the weekly summary is written each Saturday.
PORTFOLIO_DIGEST_CONSENT_FLOOR = 5

_CONSENT_HEADER_MAX = 32
_CONSENT_DIGITS_RE = re.compile(r"[0-9]{1,3}")
_client_ai_consent: ContextVar[Optional[str]] = ContextVar(
    "portfolio_ai_client_consent_version", default=None
)


def parse_ai_consent_version(raw: object) -> Optional[int]:
    """`"4"` → 4. STRICT: ASCII digits only, at most 3 of them, nothing else (no sign, no space,
    no decimal, no unicode digit). Anything else — a non-string, "", " 4", "4.0", "v4", "1000",
    "⁴" — is None, i.e. no consent. Byte-for-byte the chat parser's semantics."""
    if not isinstance(raw, str) or not _CONSENT_DIGITS_RE.fullmatch(raw):
        return None
    return int(raw)


def set_client_ai_consent_version(raw: Optional[str]) -> None:
    """Record this request's raw header (an over-long value is dropped, i.e. treated as absent)."""
    _client_ai_consent.set(raw if isinstance(raw, str) and len(raw) <= _CONSENT_HEADER_MAX else None)


def client_ai_consent_version() -> Optional[int]:
    """The caller's accepted AI consent version for this request, or None."""
    return parse_ai_consent_version(_client_ai_consent.get())


async def capture_client_ai_consent_version(
    x_ai_consent_version: Optional[str] = Header(None, alias=AI_CONSENT_HEADER),
) -> None:
    """Route- or router-level dependency: records the caller's `X-AI-Consent-Version` in this
    module's ContextVar. An async dependency runs in the request's own context, so the endpoint
    reads it, and so does any task the endpoint starts (a task copies the context at creation)."""
    set_client_ai_consent_version(x_ai_consent_version)


async def read_client_ai_consent_version(
    x_ai_consent_version: Optional[str] = Header(None, alias=AI_CONSENT_HEADER),
) -> Optional[int]:
    """Like `capture_client_ai_consent_version`, and also RETURNS the parsed version, for a route
    that prefers `consent: Optional[int] = Depends(read_client_ai_consent_version)`."""
    set_client_ai_consent_version(x_ai_consent_version)
    return client_ai_consent_version()


def portfolio_ai_min_consent_version() -> int:
    """`PORTFOLIO_AI_MIN_CONSENT_VERSION`, never below 4 and never above 999 (Settings enforces
    both at boot; a patched or garbage value reads as 4 — fail closed towards the newer screen)."""
    raw = getattr(settings, "PORTFOLIO_AI_MIN_CONSENT_VERSION", PORTFOLIO_AI_CONSENT_FLOOR)
    if isinstance(raw, int) and not isinstance(raw, bool) and PORTFOLIO_AI_CONSENT_FLOOR <= raw <= 999:
        return raw
    logger.warning(
        "[ai_consent] PORTFOLIO_AI_MIN_CONSENT_VERSION unreadable (%s) — using %d",
        type(raw).__name__, PORTFOLIO_AI_CONSENT_FLOOR,
    )
    return PORTFOLIO_AI_CONSENT_FLOOR


_FROM_REQUEST = object()


def _as_version(version: object) -> Optional[int]:
    if version is _FROM_REQUEST:
        return client_ai_consent_version()
    if isinstance(version, bool):
        return None
    if isinstance(version, int):
        return version if 0 <= version <= 999 else None
    return parse_ai_consent_version(version)


def portfolio_ai_consent_ok(version: object = _FROM_REQUEST) -> bool:
    """True only when the caller's accepted consent is at least the portfolio minimum.

    With no argument it reads THIS module's request ContextVar (fill it with
    `capture_client_ai_consent_version`). A caller holding the value may pass it: an int (a bool is
    refused), or the raw header string (parsed strictly). None, garbage or an older version is
    False — never a TypeError."""
    v = _as_version(version)
    return v is not None and v >= portfolio_ai_min_consent_version()


def portfolio_digest_min_consent_version() -> int:
    """`PORTFOLIO_DIGEST_MIN_CONSENT_VERSION`, never below 5, never below the portfolio minimum and
    never above 999. A patched or garbage value reads as the floor — fail closed towards the newer
    screen, as `portfolio_ai_min_consent_version` does."""
    raw = getattr(settings, "PORTFOLIO_DIGEST_MIN_CONSENT_VERSION", PORTFOLIO_DIGEST_CONSENT_FLOOR)
    if not (isinstance(raw, int) and not isinstance(raw, bool)
            and PORTFOLIO_DIGEST_CONSENT_FLOOR <= raw <= 999):
        logger.warning(
            "[ai_consent] PORTFOLIO_DIGEST_MIN_CONSENT_VERSION unreadable (%s) — using %d",
            type(raw).__name__, PORTFOLIO_DIGEST_CONSENT_FLOOR,
        )
        raw = PORTFOLIO_DIGEST_CONSENT_FLOOR
    return max(raw, portfolio_ai_min_consent_version())


def portfolio_digest_consent_ok(version: object = _FROM_REQUEST) -> bool:
    """Like `portfolio_ai_consent_ok`, against the DIGEST minimum (the Saturday wording, v5)."""
    v = _as_version(version)
    return v is not None and v >= portfolio_digest_min_consent_version()


def portfolio_digest_consent_refusal() -> Optional[str]:
    """`portfolio_ai_consent_refusal` against the DIGEST minimum."""
    return _refusal(portfolio_digest_min_consent_version())


def portfolio_ai_consent_refusal() -> Optional[str]:
    """Why THIS request may not send holdings to the AI, for a counts-only log line: None (it
    may), "absent" (no header), "unreadable" (a header that does not parse) or "below_minimum".
    Never echoes the header."""
    return _refusal(portfolio_ai_min_consent_version())


def _refusal(minimum: int) -> Optional[str]:
    raw = _client_ai_consent.get()
    if raw is None:
        return "absent"
    version = parse_ai_consent_version(raw)
    if version is None:
        return "unreadable"
    if version < minimum:
        return "below_minimum"
    return None
