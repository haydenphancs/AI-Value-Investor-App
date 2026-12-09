"""Published versions of the legal documents users accept.

A Terms version is the Terms' "Last updated" date as YYYY-MM-DD. `TERMS_VERSIONS` lists every
version that ever shipped WITH the acceptance record (migration 218), oldest first; the last is
the current one. `tests/test_terms_acceptance.py` pins the current one to the "Last updated"
line of `documents/legal/terms.html` and to `LegalVersions.terms` in the iOS app.

Why a list and not one value: the in-app Terms screen is bundled in each build. A user on an
older build accepts the Terms that build shows, so recording that older version is the truth;
only a version we never published is refused (TERMS_VERSION_UNKNOWN). When the Terms change,
APPEND the new date — never remove one an app in the field may still send.
"""

from __future__ import annotations

TERMS_VERSIONS: tuple[str, ...] = ("2026-12-08",)
TERMS_VERSION: str = TERMS_VERSIONS[-1]
