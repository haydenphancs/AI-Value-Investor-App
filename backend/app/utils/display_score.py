"""The whole number a 0-100 score is shown as.

iOS shows ``Int(score.rounded())`` (``ReportQualityRating.displayScore``), which sends a half
AWAY from zero. Python's ``round()`` and ``:.0f`` send it to the even neighbour, so a stored
88.5 read 88 in the PDF and report chat under an 89 in the app, and 64.5 read "Fair" under
"Strong" (2026-12-20). Every backend surface that prints the score goes through here.

Pure; no I/O.
"""

from __future__ import annotations

import math
from typing import Any, Optional

__all__ = ["display_score"]


def display_score(score: Any) -> Optional[int]:
    """``score`` rounded half away from zero, as iOS does; None for anything that is not a
    finite number (None, a bool, a string, NaN, ±inf)."""
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score):
        return None
    magnitude = abs(score)
    whole = math.floor(magnitude)
    # The fraction is compared, not `floor(x + 0.5)`: 0.49999999999999994 + 0.5 is 1.0.
    if magnitude - whole >= 0.5:
        whole += 1
    return -whole if score < 0 else whole
