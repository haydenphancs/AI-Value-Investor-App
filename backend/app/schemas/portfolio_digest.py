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
  ``outdated``          ``digest`` is an earlier one (``stale_reason`` says why). No button since
                        2026-12-13: the app shows it as is; a ``new_week`` one is rewritten
                        automatically once, the rest wait for Saturday's.
  ``none``              nothing generated for this week yet (GET only); the app writes the first
                        one automatically (once per portfolio-week per app run, consent v5).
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

Two sections (owner 2026-12-12, "only keep those two"): ``movers`` ("Top Movers" since
2026-12-13: this week's largest moves, each row's ``detail`` the reason, ``text`` a short
summary) and ``snapshots`` (the five Snapshot points against the previous summary, ``value``
"Soft → Moderate", ``trend`` up / down / same). iOS draws them in TWO cards under its own titles
(owner 2026-12-18): the movers as "Weekly Top Movers", the snapshots as "Recent changes" inside the
Snapshots card, each with the covered week beside its title. The snapshots ``subtitle`` is set only
when the comparison is with an older week than the one before ("Since the week of Nov 16") and is
drawn instead of that week; the movers have none. iOS draws a moved point from ``value``: its two
level names around " → ".

Words: CODE writes the snapshots section's sentences, and the AI only picks, by id, which make
its ``text``; every one has passed the advice scan (``portfolio_ai_compliance``). Owner
2026-12-13 ("Cay AI writes it", "Summary and rows"): the movers' ``text`` (two or three
sentences on the week's moves, four at most; owner 2026-12-13 "2-3 sentences or even 4") and each mover's reason line are WRITTEN by Cay AI from that
week's sources (the Updates move card, the week's news articles) and the market context, and
shown only after code's checks (``portfolio_digest_writing``: no number, outlet, day, blame,
advice, forecast, rating / insider / valuation talk, or name or fact the sources do not state).
A row with no accepted reason shows code's sector line ("Technology stocks also fell this
week.") when its sector fund moved the same way, else code's fixed "No news found …" line, else
none. A section's ``ai_label`` is the code-owned label iOS draws, with the spark icon, over Cay
AI's part of it: "Insight" (both sections; movers when the summary or any written reason is
shown). ``headline`` is "" since v2 (the app hides an empty one). ``disclaimer`` is
code-owned.

Pinned by ``tests/test_portfolio_digest_schema_parity.py``.
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, StrictBool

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
SECTION_MOVERS = "movers"
SECTION_SNAPSHOTS = "snapshots"
SECTION_KEYS = (SECTION_MOVERS, SECTION_SNAPSHOTS)

# A snapshots row's ``trend`` (a plain string; iOS decodes an unknown value as none).
TREND_UP = "up"
TREND_DOWN = "down"
TREND_SAME = "same"
TRENDS = frozenset({TREND_UP, TREND_DOWN, TREND_SAME})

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
    """One code-rendered line of a section. A mover's ``detail`` is Cay AI's checked reason
    (2026-12-13), code's sector line or code's fixed "No news found …" line."""

    label: str                          # left side: a ticker, or a Snapshot point ("Growth")
    value: str                          # right side: "+3.2%", "Soft → Moderate", "Not known yet"
    detail: Optional[str] = None        # secondary line: a mover's reason; "Up" / "No change"
    ticker: Optional[str] = None        # set when the row is about ONE holding (iOS may link it)
    change_pct: Optional[float] = None  # movers only: the signed weekly % change (for colour)
    trend: Optional[str] = None         # snapshots only: one of TRENDS, when compared


class DigestSectionResponse(BaseModel):
    """One block of the digest: code-rendered ``rows`` plus ``text`` (movers: Cay AI's checked
    summary; snapshots: code's sentences, picked by the AI) and ``ai_label`` (what of it is Cay
    AI's, to mark)."""

    key: str                            # one of SECTION_KEYS; iOS skips an unknown key
    title: str                          # code-owned heading
    subtitle: Optional[str] = None      # code-owned: the older week compared with (snapshots)
    status: str                         # "ok" | "empty" | "unavailable"
    text: str = ""                      # the section's Insight; "" when there is none
    rows: List[DigestRowResponse] = []
    note: Optional[str] = None          # code-owned footnote (source, "as of", "Not known" ...)
    ai_label: Optional[str] = None      # code-owned label over Cay AI's part; None = none to mark


class DigestBodyResponse(BaseModel):
    """A generated digest. Every string is code-owned; the AI only chose among them."""

    headline: str                       # "" since v2 (owner 2026-12-12); iOS hides an empty one
    sections: List[DigestSectionResponse]
    holdings_count: int                 # holdings with a value when it was generated
    generated_at: str                   # ISO-8601 UTC
    disclaimer: str                     # PORTFOLIO_DIGEST_DISCLAIMER; since 2026-12-13 the card
                                        # draws no line of its own: the Data Disclaimer under it
                                        # covers it (+ the AI line while AI-written parts show)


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


class PortfolioDigestScheduleRequest(BaseModel):
    """PUT /portfolios/digest/schedule (owner 2026-12-13: "Yes, keep it on the server"). `enabled`
    true = this account has Portfolio Insights on and gave the Cay AI permission in the request's
    `X-AI-Consent-Version` (at least the digest minimum, 5): the Saturday job writes its
    summaries. false = Insights turned off or the permission withdrawn: the record is deleted.
    A strict bool, so a string or a number is a 422, never read as a choice."""

    enabled: StrictBool

