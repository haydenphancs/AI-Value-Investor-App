"""Whether a report's macro threat level was measured at all (2026-12-20).

`overall_threat_level` is a required string on the wire with no "unknown" value, so a report
built while the economic indicators could not be read carries "low" beside a headline that says
no assessment was made. The headline is the only stored trace of that state: the collector writes
it from this prefix, and the PDF and the chat leave the level out when they see it. (Shipped iOS
builds still draw the level; the headline is their disclosure.)
"""

from __future__ import annotations

from typing import Any

#: How the collector's `_fallback_macro_headline` opens when nothing was read.
MACRO_UNAVAILABLE_PREFIX = "Macro data unavailable"


def macro_level_unmeasured(macro: Any) -> bool:
    """True when ``macro`` (a report's `macro_data`) carries a threat level nobody measured:
    no risk factor, and the collector's own "unavailable" headline."""
    if not isinstance(macro, dict) or macro.get("risk_factors"):
        return False
    headline = macro.get("headline")
    return isinstance(headline, str) and headline.startswith(MACRO_UNAVAILABLE_PREFIX)
