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

TERMS_VERSIONS: tuple[str, ...] = (
    "2026-12-08",
    # §2/§3: what a Cay AI chat about a portfolio and a portfolio's weekly summary may do (describe
    # the figures entered, never recommend or assess suitability). Both features ship switched off
    # (PORTFOLIO_CHAT_ENABLED / PORTFOLIO_DIGEST_ENABLED) until counsel approves. Recording an
    # acceptance of this version needs no re-accept screen: the app records LegalVersions.terms
    # only at an explicit sign-in, and builds still sending "2026-12-08" stay accepted.
    "2026-12-10",
)
TERMS_VERSION: str = TERMS_VERSIONS[-1]
