"""Whole-app check of 2026-12-27, point S6: the app now explains a price alert whose line the price
has already passed. No server code changed; these tests hold the server to what the app says.

  "This alert waits until the price drops below that, then rises to it again."
  "Already at or above. Waits for a drop below, then a rise."  (and the same two for a fall)
  "Between 4 AM and 8 PM ET on a trading day, if today's move is already this big, the alert can
  come right away."

If one of them fails, the sentences in `PriceAlertsSheet.swift` and `NotificationModels.swift` are
no longer true. The Swift side is read in `test_ios_app_check_2026_12_28_alerts_ios.py`.
"""
from __future__ import annotations

from typing import List, Optional

import pytest

from app.config import settings
from app.services.price_alert_engine import (
    KIND_ABOVE,
    KIND_BELOW,
    KIND_PERCENT,
    REPEAT_DAILY,
    REPEAT_ONCE,
    evaluate_alert,
)


def _fires(kind: str, line: float, saved_at: Optional[float], prices: List[float],
           repeat_mode: str = REPEAT_ONCE) -> List[int]:
    """Which checks fire, from a rule just saved at `saved_at`, as the alert loop walks them."""
    last, armed, fired = saved_at, True, []
    for i, price in enumerate(prices):
        decision = evaluate_alert(
            kind=kind, threshold=line, repeat_mode=repeat_mode, armed=armed, last_price=last,
            price=price, rearm_pct=settings.PRICE_ALERT_REARM_PCT,
        )
        last, armed = decision.new_last_price, decision.new_armed
        if decision.fire:
            fired.append(i)
        if decision.deactivate:
            break
    return fired


@pytest.mark.parametrize("repeat_mode", [REPEAT_ONCE, REPEAT_DAILY])
@pytest.mark.parametrize("kind, line, waits, returns, fires_at", [
    # Rises above $300 on a stock at $345.67: silent however high it goes, and back at the line.
    (KIND_ABOVE, 300.0, [346.0, 9_999.0, 300.01, 300.0], [299.99, 250.0], 300.0),
    # Falls below $400 on the same stock.
    (KIND_BELOW, 400.0, [345.0, 0.01, 399.99, 400.0], [400.01, 450.0], 400.0),
], ids=["above", "below"])
def test_a_rule_past_its_line_waits_for_the_way_back_and_then_fires(
    kind, line, waits, returns, fires_at, repeat_mode
):
    saved_at = 345.67
    assert _fires(kind, line, saved_at, waits, repeat_mode) == []
    # The way back over the line is silent too; reaching the line again is what fires.
    walk = waits + returns + [fires_at]
    assert _fires(kind, line, saved_at, walk, repeat_mode) == [len(walk) - 1]


@pytest.mark.parametrize("kind, further, back", [(KIND_ABOVE, 301.0, 299.0), (KIND_BELOW, 299.0, 301.0)],
                         ids=["above", "below"])
def test_a_price_standing_on_the_line_counts_as_past_it(kind, further, back):
    """The app says "already" at the line itself, not only beyond it."""
    assert _fires(kind, 300.0, 300.0, [300.0, further]) == []
    assert _fires(kind, 300.0, 300.0, [back, 300.0]) == [1]


@pytest.mark.parametrize("kind, line, first", [(KIND_ABOVE, 300.0, 345.67), (KIND_BELOW, 400.0, 345.67)],
                         ids=["above", "below"])
def test_with_no_price_saved_the_first_check_only_looks(kind, line, first):
    """The quote behind the form can fail. The rule then behaves as if saved at its first look."""
    assert _fires(kind, line, None, [first, first]) == []


@pytest.mark.parametrize("change", [5.0, 7.5, -5.0, -7.5])
@pytest.mark.parametrize("last_price", [None, 345.67])
def test_a_percent_rule_can_fire_at_the_very_next_check(last_price, change):
    decision = evaluate_alert(kind=KIND_PERCENT, threshold=5, repeat_mode=REPEAT_ONCE, armed=True,
                              last_price=last_price, price=345.67, change_percent=change)
    assert decision.fire


@pytest.mark.parametrize("change", [None, float("nan"), 0.0, 4.99, -4.99])
def test_and_only_when_the_move_is_that_big(change):
    """"CAN come right away": a smaller move, or one that cannot be read, brings nothing."""
    decision = evaluate_alert(kind=KIND_PERCENT, threshold=5, repeat_mode=REPEAT_ONCE, armed=True,
                              last_price=345.67, price=345.67, change_percent=change)
    assert not decision.fire
