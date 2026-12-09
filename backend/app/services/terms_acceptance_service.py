"""Records that a user accepted a version of the Terms of Use (migration 218).

One append-only row per explicit acceptance act (sign-in, sign-up, Apple, Google). The server
stamps the time; the client's clock is never trusted. Synchronous (the Supabase SDK is): call it
through `asyncio.to_thread`.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from app.database import get_supabase

logger = logging.getLogger(__name__)

_MAX_APP_VERSION = 32
_MAX_PLATFORM = 16


class TermsAcceptanceUnavailable(Exception):
    """The acceptance could not be written (table missing, Supabase down). Retryable."""


def _clip(value: Optional[str], limit: int) -> Optional[str]:
    """A header value fit for the column's CHECK, or None. Never raises."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    return value[:limit]


def record_acceptance(
    user_id: str,
    terms_version: str,
    surface: str,
    app_version: Optional[str] = None,
    platform: Optional[str] = None,
) -> str:
    """Insert one acceptance row and return its server timestamp (ISO-8601).

    Raises `TermsAcceptanceUnavailable` on any write failure, after logging it with the user id.
    """
    accepted_at = datetime.now(timezone.utc).isoformat()
    row = {
        "user_id": user_id,
        "terms_version": terms_version,
        "surface": surface,
        "app_version": _clip(app_version, _MAX_APP_VERSION),
        "platform": _clip(platform, _MAX_PLATFORM),
        "accepted_at": accepted_at,
    }
    try:
        get_supabase().table("terms_acceptances").insert(row).execute()
    except Exception as e:
        logger.exception(
            "[terms-acceptance] write failed user_id=%s version=%s surface=%s: %s: %s "
            "(is migration 218 applied?)",
            user_id, terms_version, surface, type(e).__name__, e,
        )
        raise TermsAcceptanceUnavailable(f"{type(e).__name__}: {e}") from e
    logger.info(
        "[terms-acceptance] recorded user_id=%s version=%s surface=%s",
        user_id, terms_version, surface,
    )
    return accepted_at
