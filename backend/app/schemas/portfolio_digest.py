"""Weekly AI portfolio digest — the JSON the iOS app decodes.

Routes: ``GET`` and ``POST /api/v1/portfolios/{portfolio_id}/digest`` (endpoints/portfolios.py).
Service: ``app/services/portfolio_digest_service.py``; facts: ``portfolio_digest_facts.py``.

Every content outcome is a **200** body whose ``status`` says what happened (owner 2026-12-10,
decisions2.md "Digest"). An HTTP error is reserved for auth (401), ownership (404) and the
per-account rate limit (429).

``status`` — a plain STRING on purpose. iOS decodes it as ``String`` (never a closed Swift
enum) and HIDES the card for a value it does not know, so a status added later never fails
the decode of the whole response:

  ``ready``             ``digest`` is this week's, for the holdings as entered now.
  ``outdated``          ``digest`` is an earlier one (``stale_reason`` says why); offer Refresh.
  ``none``              nothing generated for this week yet (GET only); offer Generate.
  ``generating``        a generation for these holdings is running; GET again shortly.
  ``degraded``          the write-up failed its checks twice or the AI step failed; nothing
                        was cached (``digest`` is null). It still counts toward the weekly cap.
  ``capped``            the weekly limit is used up (per portfolio or per account);
                        ``week.flips_at`` is when the next week starts.
  ``not_enough_data``   fewer than two holdings with shares or an amount.
  ``locked``            the plan is not Pro or Max; ``required_tier`` names the floor ("pro").
  ``consent_required``  the request's ``X-AI-Consent-Version`` is absent or below
                        ``min_consent_version`` (POST only; GET never sends holdings anywhere).
  ``disabled``          the feature switch is off (``PORTFOLIO_DIGEST_ENABLED``).
  ``unavailable``       a read failed (the cache, the attempts ledger, the holdings or the
                        prices) — never reported as ``none``. Retry later.

Numbers: EVERY figure in a digest is rendered by code into ``rows`` (``value`` / ``detail``).
The AI writes only ``headline`` and each section's ``text``, which a validator has checked to
contain no digits, no number words, no advice and only held tickers
(``portfolio_ai_compliance``). ``disclaimer`` is code-owned, never model text.

Pinned by ``tests/test_portfolio_digest_schema_parity.py``.
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel

# ── Statuses (the wire vocabulary; see the module docstring) ──────────────────────────────
STATUS_READY = "ready"
STATUS_OUTDATED = "outdated"
STATUS_NONE = "none"
STATUS_GENERATING = "generating"
STATUS_DEGRADED = "degraded"
STATUS_CAPPED = "capped"
STATUS_NOT_ENOUGH_DATA = "not_enough_data"
STATUS_LOCKED = "locked"
STATUS_CONSENT_REQUIRED = "consent_required"
STATUS_DISABLED = "disabled"
STATUS_UNAVAILABLE = "unavailable"

DIGEST_STATUSES = frozenset({
    STATUS_READY, STATUS_OUTDATED, STATUS_NONE, STATUS_GENERATING, STATUS_DEGRADED,
    STATUS_CAPPED, STATUS_NOT_ENOUGH_DATA, STATUS_LOCKED, STATUS_CONSENT_REQUIRED,
    STATUS_DISABLED, STATUS_UNAVAILABLE,
})

# ``stale_reason`` values (``outdated`` only).
STALE_HOLDINGS_CHANGED = "holdings_changed"
STALE_NEW_WEEK = "new_week"
STALE_FORMAT_CHANGED = "format_changed"
STALE_REASONS = frozenset({STALE_HOLDINGS_CHANGED, STALE_NEW_WEEK, STALE_FORMAT_CHANGED})

# Section keys and section statuses. iOS skips a section key it does not know.
SECTION_CONCENTRATION = "concentration"
SECTION_MOVERS = "movers"
SECTION_EVENTS = "events"
SECTION_QUALITY = "quality"
SECTION_KEYS = (SECTION_CONCENTRATION, SECTION_MOVERS, SECTION_EVENTS, SECTION_QUALITY)

SECTION_OK = "ok"                    # rows carry data; ``text`` may describe them
SECTION_EMPTY = "empty"              # read fine, nothing to show (e.g. no earnings listed)
SECTION_UNAVAILABLE = "unavailable"  # the read failed: "Not known", never "none"
SECTION_STATUSES = frozenset({SECTION_OK, SECTION_EMPTY, SECTION_UNAVAILABLE})


class DigestWeekResponse(BaseModel):
    """The covered week: the last COMPLETED Monday-Friday week in US Eastern time."""

    label: str        # ISO week of the covered Monday, e.g. "2026-W49"
    start_date: str   # the covered Monday, "YYYY-MM-DD" (ET)
    end_date: str     # the covered Friday, "YYYY-MM-DD" (ET)
    flips_at: str     # ISO-8601 instant the next week becomes the covered one (Saturday 00:00 ET)


class DigestRowResponse(BaseModel):
    """One code-rendered line of a section. Never model text."""

    label: str                          # left side: a ticker, "Largest holding", "Growth" ...
    value: str                          # right side: "+3.2%", "Thu, Dec 17", "31.0%" ...
    detail: Optional[str] = None        # secondary line: "After the close", "CoinGecko daily close"
    ticker: Optional[str] = None        # set when the row is about ONE holding (iOS may link it)
    change_pct: Optional[float] = None  # movers only: the signed weekly % change (for colour)


class DigestSectionResponse(BaseModel):
    """One block of the digest: code-rendered ``rows`` plus the AI's number-free ``text``."""

    key: str                            # one of SECTION_KEYS; iOS skips an unknown key
    title: str                          # code-owned heading
    status: str                         # "ok" | "empty" | "unavailable"
    text: str = ""                      # AI-written, validated; "" when the section has no data
    rows: List[DigestRowResponse] = []
    note: Optional[str] = None          # code-owned footnote (source, "as of", "Not known" ...)


class DigestBodyResponse(BaseModel):
    """A generated digest. ``headline`` and each ``text`` are AI-written and validated; every
    other string is code-owned."""

    headline: str
    sections: List[DigestSectionResponse]
    holdings_count: int                 # holdings the concentration figures count
    generated_at: str                   # ISO-8601 UTC
    disclaimer: str                     # PORTFOLIO_DIGEST_DISCLAIMER, always shown


class PortfolioDigestResponse(BaseModel):
    """The body of both digest routes (every content outcome is a 200; see the docstring)."""

    status: str                                   # see DIGEST_STATUSES; decode as String
    portfolio_id: str
    week: Optional[DigestWeekResponse] = None     # the week ``digest`` covers, else the current one
    digest: Optional[DigestBodyResponse] = None   # ``ready`` / ``outdated`` only
    stale_reason: Optional[str] = None            # ``outdated`` only: see STALE_REASONS
    message: Optional[str] = None                 # code-owned one-liner for the status
    required_tier: Optional[str] = None           # ``locked`` only: "pro"
    min_consent_version: Optional[int] = None     # ``consent_required`` only
