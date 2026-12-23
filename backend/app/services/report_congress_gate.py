"""The AI report's Congress gate: a stored report as ONE caller on ONE plan may see it.

Owner decision (2026-12-21, "Gate it like Holders (Recommended)"): "Free accounts get the
report's Congress block withheld, with a 'Pro' lock note in the report and in report chat.
Paid plans unchanged." The same paid floor as the Holders tab's Congress segment, the chat
ownership tool and the Tracking cards (`entitlements.CONGRESS_HOLDERS_UNLOCKED_TIERS`: Pro and
Max). Before it, a report's Hidden Market Signals card carried every disclosure (the member's
name, role, date and STOCK Act range) to every plan, free on a cache hit.

WHERE IT SITS: on the way OUT, per request, on the caller's CURRENT plan (`user["tier"]`),
after every cache. A report is built once and shared: the close-aligned `ticker_report_cache`
and the legacy `research_reports` rows serve it to every user, the per-user single-flight hands
the leader's answer to its joiners, and the stored PDF is rendered once. None of them knows a
plan, so every one of them keeps the FULL report, and a gated copy is never written back into
any of them (a Free read must never strip the block from the next Pro read). The exits:
`GET /stocks/{ticker}/report` (every return), `GET /research/reports/{id}/ticker-report`,
`GET /research/reports/{id}/pdf` (a locked caller's PDF is rendered from the gated report on
request and never stored) and the report chat's grounding (`chat_context_resolver`).

COPY ON READ: nothing here mutates its input or anything nested in it. An unlocked plan, and a
report with no Hidden Market Signals, get the input object itself. A locked plan gets a SHALLOW
copy of the report over a NEW `hidden_market_signals` dict.

WHAT A LOCKED PLAN GETS (the wire contract the iOS lock card decodes):
  * `congress` None — every member name, role, date, range, count and dollar total.
  * `congress_unavailable` None — a lock is not a read failure.
  * `congress_locked` True and `congress_tier_required` "pro".
  * `insight` "" when the stored Congress block had rows: the card's insight is ONE Stage-B
    sentence written from Congress and short selling together and cannot be split. Kept
    otherwise (it was written from short selling alone).
  * `short_interest` as stored: short selling is free on every tier.
Every other key is dropped: the kept keys are an ALLOW-list (fail closed), and the tests pin
it against `HiddenMarketSignalsResponse`, so a field added there later must be classified.

WHAT IT DOES NOT TOUCH: the report's written prose. The executive summary, the core thesis and
the critical factors are written from a module digest whose Congress line carries the head
counts, rounded dollars bought and sold and the net direction (never a member's name:
`narrative_prompts._congress_digest`), so a sentence may cite them on every plan. That is the
owner's call (2026-12-21, on the report's text: "all account, when they run the research, all
data can be show. no need to guard."): this gate withholds the Congress BLOCK, not the AI's
writing. The card's own `insight` is the one Congress-derived sentence it clears (above).

OLD APPS (owner 2026-12-21, "Hide card on old versions (Recommended)"): an app before
`client_app_version.REPORT_CONGRESS_LOCK_MIN_APP_VERSION` (1.06) ignores `congress_locked` and
prints "No congressional trades in the last 12 months." over the withheld block, which is false.
The two doors whose answer the app DRAWS (`GET /stocks/{ticker}/report` and
`GET /research/reports/{id}/ticker-report`) pass ``for_app=True``: for such a caller a locked
plan's copy carries `hidden_market_signals` None instead of the lock, which every shipped
version (1.0 to 1.05) decodes as nil and answers by hiding the whole card, short selling
included. Paid plans and apps at or above 1.06 are unchanged; no `X-App-Version` (or one that
does not parse) is not an old app (`client_is_older_than`) and gets the lock. The PDF and the
report chat are rendered by the server and never pass it.

Every exit holds a plain dict (the direct door validates and re-dumps; the stored rows are
JSONB), so anything else raises ``TypeError``: an unknown shape must fail CLOSED rather than
reach a paid surface ungated.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from app.core.client_app_version import (
    REPORT_CONGRESS_LOCK_MIN_APP_VERSION,
    client_app_version,
    client_is_older_than,
)
from app.services.entitlements import (
    TIER_PRO,
    congress_holders_unlocked,
    required_tier_for_congress_holders,
)

logger = logging.getLogger(__name__)

HMS_KEY = "hidden_market_signals"

# The one sentence a locked caller reads where the Congress block would be (owner 2026-12-21,
# "Pro and Max on report (Recommended)"): the PDF's line, the opening of the report chat's
# note, and the app's report lock card (1.06+), which prints exactly these words; its Swift
# copy is pinned to this constant by a parity test. The Holders tab keeps its own sentence.
CONGRESS_LOCKED_LINE = "Congressional trades are included with Pro and Max."

# The Hidden Market Signals keys a locked plan keeps as stored. `insight` follows the rule
# above. Everything not listed here (and not set below) is withheld.
_KEPT_FOR_LOCKED = ("short_interest", "insight")
# Withheld as None. Set explicitly (not merely dropped) so the payload reads the same on
# every door: the direct door's dump carries both keys, and iOS decodes either way.
_WITHHELD_KEYS = ("congress", "congress_unavailable")
# The lock pair, set only on a locked copy.
LOCK_KEYS = ("congress_locked", "congress_tier_required")


def gate_report_congress(
    report: Dict[str, Any], tier: Optional[str], *, user_id: Optional[str] = None,
    for_app: bool = False,
) -> Dict[str, Any]:
    """``report`` as a caller on ``tier`` may see it.

    Returns ``report`` itself when the plan includes Congress (`congress_holders_unlocked`:
    Pro and Max) or when it carries no Hidden Market Signals (key absent or None); otherwise a
    shallow COPY whose `hidden_market_signals` is a new dict with the Congress block withheld
    and the lock pair raised (module docstring). ``None``, ``""`` and any unrecognised tier
    are locked (`normalize_tier` folds them to Free). A `hidden_market_signals` that is
    neither a dict nor None becomes None on a locked plan (nothing in it can be vouched for).
    A non-dict ``report`` raises ``TypeError`` whatever the plan.

    ``for_app=True`` (the two report doors only) shapes a locked copy for the calling app:
    below `REPORT_CONGRESS_LOCK_MIN_APP_VERSION`, read from this request's `X-App-Version`
    (`capture_client_app_version` must be on the route), it carries `hidden_market_signals`
    None instead of the lock (module docstring, OLD APPS). False by default: a server-rendered
    surface (the PDF, the report chat) never reads a version.
    """
    if not isinstance(report, dict):
        raise TypeError(
            f"report Congress gate expects a report dict, got {type(report).__name__} "
            f"(user={user_id} tier={tier!r})"
        )
    if congress_holders_unlocked(tier):
        return report
    hms = report.get(HMS_KEY)
    if hms is None:
        return report
    if not isinstance(hms, dict):
        logger.warning(
            "[Report] Congress gate: hidden_market_signals is a %s, not a dict — withheld "
            "whole for user=%s symbol=%r tier=%r",
            type(hms).__name__, user_id, report.get("symbol"), tier,
        )
        return {**report, HMS_KEY: None}
    if for_app and client_is_older_than(REPORT_CONGRESS_LOCK_MIN_APP_VERSION):
        logger.info(
            "[Report] Congress gate: no Hidden Market Signals card for an app before the lock "
            "card (version=%s) for user=%s symbol=%r tier=%r",
            client_app_version(), user_id, report.get("symbol"), tier,
        )
        return {**report, HMS_KEY: None}

    had_rows = congress_had_rows(hms.get("congress"))
    gated: Dict[str, Any] = {k: hms[k] for k in _KEPT_FOR_LOCKED if k in hms}
    if had_rows:
        gated["insight"] = ""
    for key in _WITHHELD_KEYS:
        gated[key] = None
    gated["congress_locked"] = True
    gated["congress_tier_required"] = required_tier_for_congress_holders(tier) or TIER_PRO
    logger.debug(
        "[Report] Congress gate: withheld the Congress block (rows=%s) for user=%s "
        "symbol=%r tier=%r",
        had_rows, user_id, report.get("symbol"), tier,
    )
    return {**report, HMS_KEY: gated}


def congress_had_rows(congress: Any) -> bool:
    """Whether a stored Congress block could have fed the card's insight.

    The Stage-B insight reads Congress only when the block shows a buyer or a seller
    (`narrative_prompts._congress_digest`, the same truthiness), and a block with trades is
    counted too. FAIL CLOSED: a truthy value that is not a dict cannot be read, so it is
    assumed to have had rows, and so is any truthy count ("0" as a string, NaN). None, an
    empty dict and a block with no trades and zero counts had none."""
    if congress is None:
        return False
    if not isinstance(congress, dict):
        return bool(congress)
    return any(bool(congress.get(k)) for k in ("trades", "num_buyers", "num_sellers"))


def is_congress_locked(hms: Any) -> bool:
    """Whether a (gated) Hidden Market Signals block says the caller's plan is locked. Exactly
    True only: anything else (absent, None, False, a string) is not a lock."""
    return isinstance(hms, dict) and hms.get("congress_locked") is True
