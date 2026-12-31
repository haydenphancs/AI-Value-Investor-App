"""Read-time display patches for a STORED ticker report (2026-12-21).

A report is frozen when it is built, so a display fix made at build time reaches only reports
built after it. The app's report routes and the report PDF both render the stored
``ticker_report_data``; applying the SAME patches on both read paths keeps the two surfaces
identical for every stored report (the owner's rule: the PDF must match the in-app report).
So ``apply_display_patches`` is wired into ALL THREE at once (2026-12-21), never one: the app's
two stored-report routes (`research.get_research_ticker_report`, `ticker_report._for_caller`)
and the PDF (`pdf_report_service.build_context`) — pinned by
tests/test_report_pdf_lifecycle_2026_12_21.py.

What is patched — display only, never a stored row, and one figure only (the price range):

* ``price_action.expected_band_pct`` — halved when it is the TWO-sigma range stored before
  2026-12-28. The card prints it as "Normal range" beside a size word that turns from Typical
  to Notable at ONE sigma, so a 12.7% rise read "larger than this stock usually moves" next to
  "Normal range: ±21.8%". Reports built since store one sigma
  (`ticker_report_data_collector._build_price_action`). A stored band says itself which kind it
  is (its ratio to one sigma of the same window), so a new or a corrected report is a no-op.
* ``revenue_engine.segments[].name`` — the XBRL member suffix is removed
  (`app.utils.segment_names.display_segment_names`, with its rule that a cleaned name never
  duplicates another row's name). Reports built from 2026-12-21 are already clean at the
  source (`ticker_report_data_collector._build_revenue_engine`), so this is a no-op on them.
* ``critical_factors[].severity`` — mapped exactly as iOS maps it
  (`TickerReportResponse.swift`, ``toTickerReportData``: ``severity.lowercased()`` — no
  trimming — "high" → high, "medium" → medium, anything else → low). The app already shows
  that mapping; the PDF matched severities case-sensitively, so a stored "High" printed as the
  lowest priority and "critical" as an alarm the app never shows.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List

from app.utils.segment_names import display_segment_names

logger = logging.getLogger(__name__)

# iOS `CriticalFactor.CriticalSeverity`: the two named levels; every other string is `.low`.
_IOS_NAMED_SEVERITIES = frozenset({"high", "medium"})
_IOS_DEFAULT_SEVERITY = "low"

# A band over one sigma of its own window: 2.0 on an old report, 1.0 on a new one. The room is
# for the rounding of the stored figures.
_TWO_SIGMA_RATIO = (1.75, 2.25)
# Below this, a z-score rounded to two decimals is too coarse to give one sigma back.
_MIN_Z_FOR_ONE_SIGMA = 0.1


def _finite(value: Any) -> float | None:
    """``value`` as a finite float; None for anything else (a bool or a string is no figure)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:  # an int no float can hold
        return None
    return number if math.isfinite(number) else None


def _one_sigma_pct(price: Dict[str, Any]) -> float | None:
    """One sigma over the stored window, in percent: the daily sigma over the window's sessions,
    else (no session count on an older report) the move divided by its own z-score."""
    daily, sessions = _finite(price.get("sigma_daily_pct")), _finite(price.get("_change_days"))
    if daily is not None and daily > 0 and sessions is not None and sessions > 0:
        return daily * math.sqrt(sessions)
    change, z = _finite(price.get("change_pct")), _finite(price.get("z_score"))
    if change and z is not None and z >= _MIN_Z_FOR_ONE_SIGMA:
        return abs(change) / z
    return None


def _patched_band(price: Dict[str, Any]) -> float | None:
    """The one-sigma "Normal range" of a card stored with two, or None when there is nothing to
    correct: no band, a band that is one sigma already, or no figure to tell."""
    band, sigma = _finite(price.get("expected_band_pct")), _one_sigma_pct(price)
    if band is None or band <= 0 or not sigma:
        return None
    low, high = _TWO_SIGMA_RATIO
    return round(band / 2, 2) if low < band / sigma < high else None


def ios_factor_severity(severity: str) -> str:
    """One stored factor severity as the app reads it: Swift ``lowercased()`` (Python
    ``str.lower()`` agrees on every string that can lower-case to "high" or "medium"), NO
    trimming (" high" is `.low` on iOS too), "high" / "medium" kept, anything else "low"."""
    lowered = severity.lower()
    return lowered if lowered in _IOS_NAMED_SEVERITIES else _IOS_DEFAULT_SEVERITY


def _patched_segments(segments: List[Any]) -> List[Any] | None:
    """A new segment list with display names, or None when no name changes. Only dict rows
    are named rows; any other row is kept as it is and takes no part in the duplicate rule."""
    idxs = [i for i, seg in enumerate(segments) if isinstance(seg, dict)]
    names = [segments[i].get("name") for i in idxs]
    shown = display_segment_names(names)
    if all(new == old for new, old in zip(shown, names)):
        return None
    out = list(segments)
    for i, old, new in zip(idxs, names, shown):
        if new != old:
            out[i] = {**segments[i], "name": new}
    return out


def _patched_factors(factors: List[Any]) -> List[Any] | None:
    """A new factor list with iOS-mapped severities, or None when none changes. A row that is
    not a dict, or whose severity is not a string, is passed through untouched."""
    out = list(factors)
    changed = False
    for i, factor in enumerate(factors):
        if not isinstance(factor, dict):
            continue
        severity = factor.get("severity")
        if not isinstance(severity, str):
            continue
        mapped = ios_factor_severity(severity)
        if mapped != severity:
            out[i] = {**factor, "severity": mapped}
            changed = True
    return out if changed else None


def apply_display_patches(report: Any) -> Any:
    """``report`` with the display patches applied: a NEW top-level dict when a patch changed
    something, the input ITSELF when none did (as `gate_report_congress` returns a paid plan's
    report itself), so a read path that serves the stored object keeps serving that object.

    Never mutates ``report`` or anything inside it: every container on a patched path is
    copied before it changes, and untouched branches are SHARED with the input (a shallow
    copy). A non-dict ``report`` is returned as given; a missing or malformed
    ``price_action`` / ``revenue_engine`` / ``segments`` / ``critical_factors`` is left exactly
    as stored."""
    if not isinstance(report, dict):
        return report
    out: Dict[str, Any] = dict(report)
    patched: List[str] = []

    price = report.get("price_action")
    if isinstance(price, dict):
        band = _patched_band(price)
        if band is not None:
            out["price_action"] = {**price, "expected_band_pct": band}
            patched.append("price_band")

    engine = report.get("revenue_engine")
    if isinstance(engine, dict) and isinstance(engine.get("segments"), list):
        segments = _patched_segments(engine["segments"])
        if segments is not None:
            out["revenue_engine"] = {**engine, "segments": segments}
            patched.append("segment_names")

    factors = report.get("critical_factors")
    if isinstance(factors, list):
        new_factors = _patched_factors(factors)
        if new_factors is not None:
            out["critical_factors"] = new_factors
            patched.append("factor_severity")

    if not patched:
        return report
    logger.debug(
        "[report-display-patch] %s: applied %s", report.get("symbol") or "?", ", ".join(patched),
    )
    return out
