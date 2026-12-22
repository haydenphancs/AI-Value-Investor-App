"""The 1-5 star level of a snapshot card's weighted mean.

Every Overview snapshot card (Growth, Profitability, Price, Financial Health, Insiders &
Ownership) turns its weighted mean of 1-5 row scores into a star level. They all used
``max(1, min(5, round(weighted)))`` — and Python's ``round`` sends an exact half to the EVEN
neighbour (2.5 → 2, 3.5 → 4, 4.5 → 4), while the float sum behind the half carries noise
(scores (2,5,1,1) at 0.3/0.3/0.2/0.2 sum to 2.5000000000000004, (1,2,3,5) to exactly 2.5).
Two Growth cards with the same stored ``weighted_score`` 2.5 then showed 3★ "Moderate" and
2★ "Soft", and a 4.5 could never reach "High" (2026-12-21 Overview deep check).

Here a half always goes UP, and float noise just under a half (2.4999999999999996) is read as
the half it stands for: the same rule as the portfolio radar's
``portfolio_insights_service._axis_level`` (``floor(mean + 0.5 + 1e-9)``), pinned equal to it
by ``tests/test_overview_deepcheck_2026_12_21_b2.py``.

Pure; no I/O.
"""

from __future__ import annotations

import math
from typing import Any

__all__ = ["star_rating", "STAR_HALF_EPSILON"]

#: Float noise tolerated under a half (the radar's `_LEVEL_HALF_EPSILON`).
STAR_HALF_EPSILON = 1e-9


def star_rating(weighted: Any) -> int:
    """``weighted`` (a weighted mean of 1-5 scores) as a 1-5 star level, a half rounded UP.

    Anything that is not a finite number (None, a bool, a string, NaN, ±inf) is 0, the
    "unavailable" level every iOS build renders as "--" — never a made-up 1-5 verdict. The
    callers decide "unrated" themselves before they get here (fewer than N scored rows →
    0); this is only the backstop for a value that should never reach it."""
    if (
        isinstance(weighted, bool)
        or not isinstance(weighted, (int, float))
        or not math.isfinite(weighted)
    ):
        return 0
    return max(1, min(5, math.floor(weighted + 0.5 + STAR_HALF_EPSILON)))
