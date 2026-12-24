"""Display names for revenue segments: the XBRL member suffix FMP leaves on some filers' keys.

FMP's product segmentation keys are the filer's own labels, and for some filers (TSM:
"Wafer [member]", "Other Products [member]") the XBRL member suffix comes with them. The
report's Revenue Engine, its PDF and the Financials tab printed that suffix (2026-12-21).

DISPLAY ONLY. The raw key stays the key where a name is MATCHED: the prior-year lookup
(`ticker_report_data_collector._segment_rows` / `_raw_segment_values`), the breakdown service's
elimination regex, and every cache payload. Clean a name only where it is emitted for a reader.
Two exceptions, on purpose: the report's remainder fold (`_fold_unattributed_remainder`, 2026-12-22,
MERGE-1) picks its target by the name SHOWN, as the app's tab does, so both land on the same
"Other"; and the breakdown service's total-line, catch-all and "Other" checks read the name SHOWN
(`revenue_breakdown_service._reads_as_other` and its two siblings, 2026-12-24, OTHER-1, payload v8),
so "Other [member]" merges into the one "Other" and a year of suffixed catch-alls is no breakdown.
The KEY a row keeps is still the raw one.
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

#: The reserved catch-all row name. iOS colours exactly this name grey and folds the
#: reconciliation remainder into the row it receives under it (`StockRepository
#: .toDisplayModel`); the breakdown service renames a bare "other" / "OTHER" to it
#: (`_extract_segments`), and the report's Revenue Engine folds into the row shown under it.
OTHER_SEGMENT_NAME = "Other"


def _shown_after_cut(cleaned: str) -> str:
    """A member key whose stem reads "other" in any case ("OTHER [member]", "otherMember") is
    the filer's catch-all: shown as exactly "Other", as the service renames a bare one. Shown
    as "OTHER", the tab drew it in a palette colour beside a second, grey "Other" for the
    reconciliation remainder, and the report kept its raw XBRL label beside its own "Other"
    (2026-12-22, MERGE-1)."""
    return OTHER_SEGMENT_NAME if cleaned.casefold() == "other" else cleaned


def display_segment_name(name: Any) -> Any:
    """``name`` without its XBRL member suffix, for display.

    * a trailing case-insensitive ``[member]`` (with the space before it) is removed:
      "Wafer [member]" → "Wafer";
    * a CamelCase key ending in "Member" loses that word: "WaferMember" → "Wafer";
    * a cut name that reads "other" in any case is the reserved catch-all, shown as exactly
      "Other" ("OTHER [member]", "otherMember" → "Other"; `_shown_after_cut`);
    * anything else, a non-string, or a name that would be EMPTY after the cut
      ("[member]", "Member") comes back exactly as given.
    A name is never otherwise rewritten (no case or spacing change when nothing is cut)."""
    if not isinstance(name, str):
        return name
    match = _BRACKET_MEMBER_RE.search(name)
    if match:
        cleaned = name[: match.start()].strip()
        return _shown_after_cut(cleaned) if cleaned else name
    stripped = name.strip()
    camel = _CAMEL_MEMBER_RE.fullmatch(stripped)
    if camel:
        return _shown_after_cut(camel.group(1))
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
