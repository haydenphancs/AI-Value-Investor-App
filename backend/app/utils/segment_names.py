"""Display names for revenue segments: the XBRL member suffix FMP leaves on some filers' keys.

FMP's product segmentation keys are the filer's own labels, and for some filers (TSM:
"Wafer [member]", "Other Products [member]") the XBRL member suffix comes with them. The
report's Revenue Engine, its PDF and the Financials tab printed that suffix (2026-12-21).

DISPLAY ONLY. The raw key stays the key everywhere a name is MATCHED: the prior-year lookup
(`ticker_report_data_collector._segment_rows` / `_raw_segment_values`), the breakdown service's
total-like / catch-all / elimination regexes and its exact "Other" merge, and every cache
payload. Clean a name only where it is emitted for a reader.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence

# One or more trailing "[member]" tokens, any case, with any spacing before them.
_BRACKET_MEMBER_RE = re.compile(r"(?:\s*\[member\])+\s*$", re.IGNORECASE)
# An XBRL-style CamelCase member key with no spaces ("WaferMember", "IPhoneMember"). The stem
# must be non-empty and start with a letter; "Member" itself, "Club Member" (a spaced label)
# and "remember" (no capital M) are never touched.
_CAMEL_MEMBER_RE = re.compile(r"([A-Za-z][A-Za-z0-9]*)Member")


def display_segment_name(name: Any) -> Any:
    """``name`` without its XBRL member suffix, for display.

    * a trailing case-insensitive ``[member]`` (with the space before it) is removed:
      "Wafer [member]" → "Wafer";
    * a CamelCase key ending in "Member" loses that word: "WaferMember" → "Wafer";
    * anything else, a non-string, or a name that would be EMPTY after the cut
      ("[member]", "Member") comes back exactly as given.
    A name is never otherwise rewritten (no case or spacing change when nothing is cut)."""
    if not isinstance(name, str):
        return name
    match = _BRACKET_MEMBER_RE.search(name)
    if match:
        cleaned = name[: match.start()].strip()
        return cleaned if cleaned else name
    stripped = name.strip()
    camel = _CAMEL_MEMBER_RE.fullmatch(stripped)
    if camel:
        return camel.group(1)
    return name


def _collision_key(name: str) -> str:
    # Case and spacing apart, two legend lines with the same words read as one segment twice.
    return " ".join(name.split()).casefold()


def display_segment_names(names: Sequence[Any]) -> List[Any]:
    """`display_segment_name` over one breakdown's names, in order, with ONE rule on top: a
    cleaned name that would read the same as another row's name ("Other [member]" beside the
    breakdown's own "Other"; "Wafer [member]" beside "WaferMember") keeps its RAW name, so
    the cleanup never turns two distinct segments into two identical legend lines. Repeated
    until no cleaned name collides (reverting one name can expose another collision). Names
    that already collide in the input are left as they are."""
    raw = list(names)
    shown = [display_segment_name(n) for n in raw]
    while True:
        groups: Dict[str, List[int]] = {}
        for i, name in enumerate(shown):
            if isinstance(name, str):
                groups.setdefault(_collision_key(name), []).append(i)
        reverted = False
        for idxs in groups.values():
            if len(idxs) < 2:
                continue
            for i in idxs:
                if shown[i] != raw[i]:
                    shown[i] = raw[i]
                    reverted = True
        if not reverted:
            return shown
