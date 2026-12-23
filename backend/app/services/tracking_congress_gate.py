"""The Tracking feed's Congress gate: `GET /tracking/assets` as ONE caller on ONE plan may see it.

Owner decision (2026-09-17, `entitlements.CONGRESS_HOLDERS_UNLOCKED_TIERS`): "Congress is for
the paid plan only (Pro and Max)". The Holders tab, `/home/signals` and the chat ownership tool
withheld congressional trades from a locked plan; the Tracking tab's "Whales Bought" / "Whales
Sold" cards did not. Their `whale_trade_items` carried every Congress bucket on a Free watchlist
(the member as `lead_whale_name` / `lead_whale_id`, the STOCK Act range as `amount`), and the
card's `description` / `total_amount` summed that range in (ENT-1, 2026-12-21).

WHERE IT SITS: on the way OUT of the route, after every cache layer. The feed is cached per USER
for `FEED_CACHE_TTL` and shared by in-flight joiners, the alert sections are memoised per user
and the whale rows are shared across users; none of them knows a plan. A gate inside any of them
would serve a plan change late (or one caller's plan to the next), so the builder stays ungated
(`tests/test_tracking_alert_rollups.py` pins its separate 13F / Congress buckets) and this runs
on every request.

COPY ON READ: the cached `TrackingFeedResponse`, its alerts and their items are shared, so
nothing here is mutated. A redacted alert is a `model_copy` over a NEW item list and the feed a
`model_copy` over new alert lists, the rule `holders_service.redact_congress` follows.

WHAT IS WITHHELD: exactly the `is_congress` items. The 13F (institutional) items stay, free on
every tier. An alert that loses an item has its `total_amount` and `description` recomputed from
the items left, in the builder's own wording (both would otherwise still name a Congress-only
ticker and sum its range in). An alert left with no item is dropped. Order is kept: items stay
largest first, alerts stay as built. No wire field is added, so a shipped build just decodes
fewer items.
"""

from __future__ import annotations

import logging
import math
from typing import List, Optional, Tuple

from app.schemas.tracking import AlertResponse, TrackingFeedResponse, WhaleTradeItemResponse
from app.services.entitlements import congress_holders_unlocked
from app.services.tracking_service import _format_amount_or_range, _join_tickers

logger = logging.getLogger(__name__)

# The only alert type whose sentence this module knows how to rewrite (`_get_whale_trade_alerts`).
_WHALE_TRADE_TYPE = "whale_trade"
# The builder's window wording, used only when an alert carries no label of its own.
_DEFAULT_WINDOW = "this week"


def gate_congress_trades(
    feed: TrackingFeedResponse, tier: Optional[str], *, user_id: Optional[str] = None,
) -> TrackingFeedResponse:
    """``feed`` as a caller on ``tier`` may see it.

    Returns ``feed`` itself when the plan includes Congress (`congress_holders_unlocked`:
    Pro and Max) or when no alert carries a Congress item; otherwise a COPY without those
    items. ``None``, ``""`` and any unrecognised tier are locked (`normalize_tier` folds them
    to Free). Anything but a `TrackingFeedResponse` raises ``TypeError``: letting an unknown
    shape through would fail OPEN onto a paid surface.
    """
    if not isinstance(feed, TrackingFeedResponse):
        raise TypeError(
            f"Congress gate expects a TrackingFeedResponse, got {type(feed).__name__}"
        )
    if congress_holders_unlocked(tier):
        return feed
    alerts, items_out, alerts_out = _without_congress(feed.alerts, user_id)
    recent, recent_items_out, recent_alerts_out = _without_congress(
        feed.recent_earnings_alerts, user_id,
    )
    if not (items_out or recent_items_out):
        return feed
    logger.debug(
        "[Tracking] Congress gate: withheld %d Congress item(s), dropped %d alert(s) for "
        "user=%s tier=%r",
        items_out + recent_items_out, alerts_out + recent_alerts_out, user_id, tier,
    )
    return feed.model_copy(update={"alerts": alerts, "recent_earnings_alerts": recent})


def _without_congress(
    alerts: List[AlertResponse], user_id: Optional[str],
) -> Tuple[List[AlertResponse], int, int]:
    """``alerts`` with every Congress item withheld, plus (items withheld, alerts dropped).

    The input list itself when nothing in it is withheld."""
    out: List[AlertResponse] = []
    items_out = alerts_out = 0
    for alert in alerts:
        items = alert.whale_trade_items or []
        kept = [it for it in items if not it.is_congress]
        if len(kept) == len(items):
            out.append(alert)
            continue
        items_out += len(items) - len(kept)
        if alert.type != _WHALE_TRADE_TYPE:
            # No builder puts whale items on another alert type today, so its sentence
            # cannot be restated here: drop the whole alert rather than serve a description
            # that may still name the Congress ticker or its range.
            logger.warning(
                "[Tracking] Congress gate: alert type %r carries Congress items — dropped "
                "whole for user=%s", alert.type, user_id,
            )
            alerts_out += 1
            continue
        if not kept:
            alerts_out += 1
            continue
        out.append(_restated(alert, kept))
    if not items_out:
        return alerts, 0, 0
    return out, items_out, alerts_out


def _restated(alert: AlertResponse, kept: List[WhaleTradeItemResponse]) -> AlertResponse:
    """A copy of ``alert`` over ``kept`` (13F items only), with the total and the sentence
    `_get_whale_trade_alerts` writes for a card holding exactly those items."""
    # A 13F item is an exact point (low == high == raw_amount), and `is_congress=False`
    # renders the single exact figure: never a range dash. `fsum` keeps the total
    # independent of the items' order.
    total = math.fsum(it.raw_amount for it in kept)
    total_label = _format_amount_or_range(
        [(it.raw_amount, it.raw_amount) for it in kept], total, False,
    )
    # Deduped like the builder's sentence (one ticker can hold two items).
    tickers = list(dict.fromkeys(it.ticker for it in kept))
    window = alert.time_window_label or _DEFAULT_WINDOW
    return alert.model_copy(update={
        "whale_trade_items": kept,
        "total_amount": total_label,
        "description": f"{_join_tickers(tickers)} {window} — totaling {total_label}.",
    })
