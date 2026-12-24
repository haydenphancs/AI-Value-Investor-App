"""Response-time patches of a stored ticker report for an app build that cannot draw part of it
honestly (2026-12-24).

A report is frozen when it is built, and an installed app is frozen when it is archived. Where an
old build would print something false from a TRUE stored field, the two app report doors
(`research.get_research_ticker_report`, `ticker_report._for_caller`) send that caller a copy
without the part it cannot draw. Never the PDF and never report chat: both are server-rendered
and already read the field correctly. Never stored: the row and every cache tier keep the full
report.

* ``insider_data.capital_allocation`` — when the stored block says `yields_known: False` (the
  dividend and buyback yields could not be put in one currency, 2026-12-20), builds before
  `SOC_UNKNOWN_YIELDS_MIN_APP_VERSION` (1.05) print its 0.0 placeholder yields as measured
  values and its "N/A" verdicts as "Fair" / "Low" (a company that pays a dividend reads
  "Dividend Yield: None"). Every shipped build decodes the block as optional and hides it when
  it is null, so such a caller gets it as None.

Kept apart from `report_display_patches` on purpose: that module's code is part of the PDF
fingerprint (`pdf_report_service._FINGERPRINT_FILES`) and applies to the PDF too.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.client_app_version import (
    SOC_UNKNOWN_YIELDS_MIN_APP_VERSION,
    client_app_version,
    client_is_older_than,
)

logger = logging.getLogger(__name__)


def hide_unknown_yield_capital_allocation(report: Any) -> Any:
    """``report`` with ``insider_data.capital_allocation`` set to None for a caller BELOW
    `SOC_UNKNOWN_YIELDS_MIN_APP_VERSION` when that block says `yields_known` is exactly False.

    A shallow copy only when it changes something (the report and its `insider_data` are new
    dicts; nothing else is copied or touched); otherwise ``report`` ITSELF — a cached report, or
    the answer a single-flight leader shares with its joiners, is never changed. Reads the
    request's `X-App-Version` (`capture_client_app_version` must be on the route); a missing or
    unreadable header is not an old app. Any other shape passes as is, and it never raises: a
    display patch, not a licence gate (a fault logs at ERROR and answers the report unchanged)."""
    try:
        if not isinstance(report, dict) or not client_is_older_than(
            SOC_UNKNOWN_YIELDS_MIN_APP_VERSION
        ):
            return report
        insider = report.get("insider_data")
        if not isinstance(insider, dict):
            return report
        capital = insider.get("capital_allocation")
        if not isinstance(capital, dict) or capital.get("yields_known") is not False:
            return report
        patched = {**report, "insider_data": {**insider, "capital_allocation": None}}
    except Exception as e:  # noqa: BLE001 — never cost the caller the report
        logger.exception(
            "[report-old-app-patch-failed] %s: %s — report answered unchanged",
            type(e).__name__, e,
        )
        return report
    logger.info(
        "[report-old-app-yields-hidden] symbol=%r app=%s — no capital-allocation block for an "
        "app that cannot draw unknown yields",
        report.get("symbol"), client_app_version(),
    )
    return patched
