"""Read-time display patches for a STORED ticker report (2026-12-21).

A report is frozen when it is built, so a display fix made at build time reaches only reports
built after it. The app's report routes and the report PDF both render the stored
``ticker_report_data``; applying the SAME patches on both read paths keeps the two surfaces
identical for every stored report (the owner's rule: the PDF must match the in-app report).
So ``apply_display_patches`` is wired into ALL THREE at once (2026-12-21), never one: the app's
two stored-report routes (`research.get_research_ticker_report`, `ticker_report._for_caller`)
and the PDF (`pdf_report_service.build_context`) — pinned by
tests/test_report_pdf_lifecycle_2026_12_21.py.

What is patched — display only, never a figure, never a stored row:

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
from typing import Any, Dict, List

from app.utils.segment_names import display_segment_names

logger = logging.getLogger(__name__)

# iOS `CriticalFactor.CriticalSeverity`: the two named levels; every other string is `.low`.
_IOS_NAMED_SEVERITIES = frozenset({"high", "medium"})
_IOS_DEFAULT_SEVERITY = "low"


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
    ``revenue_engine`` / ``segments`` / ``critical_factors`` is left exactly as stored."""
    if not isinstance(report, dict):
        return report
    out: Dict[str, Any] = dict(report)
    patched: List[str] = []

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
