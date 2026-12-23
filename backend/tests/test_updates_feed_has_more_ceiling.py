"""`/updates/feed` paging: the service's `has_more` wins, the 500-offset ceiling still caps it.

Contract (2026-12-21): for a TICKER scope the news service now fetches OLDER history from
the provider when its cache runs out, so `has_more=True` means "another page may exist" —
a SHORT page can carry it, and a deeper page can come back EMPTY with `has_more=False`
(the end). The endpoint must pass the service's answer through rather than re-deriving it
from the page length, and must still stop at the `offset` query ceiling (le=500) so the
client never chases a page the parameter would reject.

Hermetic: the news and insight services are stubbed at the endpoint's own bindings.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.api.v1.endpoints import updates as updates_endpoint
from app.integrations.fmp import FMPUnavailableException


def _row(i, *, hours_ago=1.0):
    return {
        "id": f"00000000-0000-0000-0000-{i:012d}",
        "headline": f"Joby Aviation update {i}",
        "related_tickers": ["JOBY"],
        "article_url": f"https://x.test/{i}",
        "published_at": (
            datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        ).isoformat(),
    }


class _News:
    def __init__(self, envelope):
        self.envelope = envelope
        self.calls = []

    async def get_ticker_news(self, scope, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.envelope, Exception):
            raise self.envelope
        return self.envelope

    async def get_market_news(self, **kwargs):          # pragma: no cover - not used
        raise AssertionError("a ticker scope must not read the market feed")


class _Insights:
    async def get_cards(self, scopes):
        return {}

    def build_fallback_card(self, scope, corpus):
        return None


def _feed(monkeypatch, envelope, *, offset=0, limit=50):
    news = _News(envelope)
    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", lambda: news)
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _Insights)
    resp = asyncio.run(
        updates_endpoint.get_updates_feed(scope="JOBY", limit=limit, offset=offset)
    )
    return resp, news


def test_a_short_ticker_page_that_says_more_may_exist_keeps_paging(monkeypatch):
    """THE NEW SEMANTICS: 10 rows < limit 50 used to mean "the end". The service now
    fetches older history on demand, so its `has_more=True` must reach the client."""
    rows = [_row(i) for i in range(10)]
    resp, news = _feed(monkeypatch, {"articles": rows, "cached": True, "has_more": True})
    assert len(resp.articles) == 10
    assert resp.has_more is True, "a short page's has_more=True was re-derived to False"
    assert news.calls and news.calls[0]["offset"] == 0


def test_a_full_page_that_the_service_says_is_the_end_stops(monkeypatch):
    rows = [_row(i) for i in range(50)]
    resp, _ = _feed(monkeypatch, {"articles": rows, "cached": True, "has_more": False})
    assert resp.has_more is False, "the service's explicit end was overridden by page length"


def test_an_empty_deeper_page_with_has_more_false_is_the_end_not_an_error(monkeypatch):
    resp, news = _feed(
        monkeypatch, {"articles": [], "cached": True, "has_more": False}, offset=100,
    )
    assert getattr(resp, "status_code", 200) == 200
    assert resp.articles == [] and resp.has_more is False and resp.offset == 100
    assert news.calls[0]["offset"] == 100


@pytest.mark.parametrize(
    "offset,limit,served,expected",
    [
        (450, 50, 50, True),    # 450 + 50 = 500: the next page (offset 500) is still accepted
        (460, 50, 50, False),   # 510 > 500: the next offset would be rejected (le=500)
        (500, 50, 50, False),   # at the ceiling: nothing deeper can be asked for
        (499, 1, 1, True),      # 500 exactly
        # Review round 4 (r4-contract-2): the app's next offset is the number of rows it
        # RECEIVED, so the ceiling counts the rows served, never `offset + limit` — the
        # detail routes' rule (`news_feed_from_payload`).
        (460, 50, 30, True),    # next offset 490: accepted, so the page must say "more"
        (480, 50, 20, True),    # next offset 500 exactly
        (481, 50, 20, False),   # next offset 501 would be rejected
        (100, 50, 0, False),    # an EMPTY page never says "more" (the app would re-ask it)
        (499, 50, 0, False),
    ],
)
def test_the_offset_ceiling_still_caps_the_services_has_more(
    monkeypatch, offset, limit, served, expected,
):
    rows = [_row(i, hours_ago=100 + i) for i in range(served)]
    resp, _ = _feed(
        monkeypatch, {"articles": rows, "cached": True, "has_more": True},
        offset=offset, limit=limit,
    )
    assert len(resp.articles) == served
    assert resp.has_more is expected


def test_an_envelope_without_has_more_keeps_the_page_length_rule(monkeypatch):
    """An older service (or the Market's cold fetch) leaves the key out."""
    full, _ = _feed(monkeypatch, {"articles": [_row(i) for i in range(50)], "cached": True})
    assert full.has_more is True
    short, _ = _feed(monkeypatch, {"articles": [_row(i) for i in range(10)], "cached": True})
    assert short.has_more is False
    at_ceiling, _ = _feed(
        monkeypatch, {"articles": [_row(i) for i in range(50)], "cached": True}, offset=460,
    )
    assert at_ceiling.has_more is False


def test_a_non_bool_has_more_is_ignored_not_trusted(monkeypatch):
    """`isinstance(bool)` gate: a stray truthy value never decides paging."""
    resp, _ = _feed(
        monkeypatch, {"articles": [_row(i) for i in range(10)], "cached": True,
                      "has_more": "yes"},
    )
    assert resp.has_more is False


def test_a_deeper_page_that_cannot_be_read_is_an_error_not_an_empty_end(monkeypatch):
    """A deeper page's provider read can fail (FMP_UNAVAILABLE, FMP_RATE_LIMITED,
    NEWS_UNAVAILABLE). It must surface as an error the client can retry — a 200 with
    no rows and has_more=False would end paging for good."""
    resp, _ = _feed(monkeypatch, FMPUnavailableException("503 from upstream"), offset=50)
    assert getattr(resp, "status_code", 200) >= 500
    assert b"FMP_UNAVAILABLE" in resp.body
