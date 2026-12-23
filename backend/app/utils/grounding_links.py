"""Google Search grounding redirect links — the ONE test for "is this a grounded Link".

Until 2026-10-02 the report's price catalyst and macro overlay, and the news cards, kept the
sources of a Google Search grounded answer. Every such source is a redirect link on
``vertexaisearch.cloud.google.com`` (``/grounding-api-redirect/…``), never the publisher's own
URL. The Gemini terms bar redisplaying those Links outside the grounded answer, and a link that
prints ``google.com`` breaks the identity rule (CLAUDE.md invariant 7). Migration 188 left the
stored reports untouched, so every reader that can still meet an old row drops these links
on read: the news cards (``news_insight_service``) and the report PDF's citations.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

GROUNDING_REDIRECT_HOST = "vertexaisearch.cloud.google.com"


def is_grounding_redirect(uri: Any) -> bool:
    """True when ``uri`` points at the grounding redirect host or a true subdomain of it.

    Exact host match on the parsed hostname, never a substring: a look-alike such as
    ``vertexaisearch.cloud.google.com.evil.example`` is not one. Case, a port, user info and
    a trailing root dot do not hide the host, and neither does a missing scheme (a stored
    ``vertexaisearch.cloud.google.com/grounding-api-redirect/…`` is still the redirect).
    Anything that is not a string, or that ``urlparse`` refuses (``ValueError``: a malformed
    IPv6 literal), is not a redirect link."""
    if not isinstance(uri, str):
        return False
    text = uri.strip()
    if not text:
        return False
    try:
        parsed = urlparse(text)
        host = parsed.hostname
        if host is None and not parsed.netloc:
            # No scheme: urlparse reads the whole value as a path. Read it as a network
            # location instead, so a scheme-less redirect is still recognised, even one
            # whose query carries a full URL (a "://" later in the string is not a scheme).
            host = urlparse("//" + text).hostname
    except ValueError:
        return False
    host = (host or "").lower().rstrip(".")
    return host == GROUNDING_REDIRECT_HOST or host.endswith("." + GROUNDING_REDIRECT_HOST)
