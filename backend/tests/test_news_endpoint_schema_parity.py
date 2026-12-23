"""Schema-parity + degradation guards for the four asset news feeds.

`GET /{symbol}/news` and `POST /{symbol}/news/enrich` on stocks, crypto,
indices and commodities now declare `response_model`s, which means a row the
model rejects becomes a 500 for the WHOLE feed instead of one odd article.
Every column these rows come from (`summary_bullets`, `related_tickers`,
`sentiment_confidence`, `ai_processed`) is NULLable, and FMP can return an
article with no title — so the mapping in `app/schemas/news.py` has to absorb
all of that. These tests pin that, plus the exact key set the iOS
`StockNewsArticle` decoder expects.
"""

import pytest

from app.schemas.news import (
    MAX_ENRICH_ARTICLE_IDS,
    EnrichNewsResponse,
    SentimentValue,
    TickerNewsFeedResponse,
    news_article_from_row,
    news_articles_from_rows,
    news_feed_from_payload,
    sanitize_article_ids,
)


# Keys the iOS decoders read (StockRepository.swift: StockNewsArticle
# CodingKeys + TickerNewsFeedResponse + EnrichStockNewsResponse). A silent
# rename here ships as a decode crash.
_IOS_ARTICLE_KEYS = {
    "id",
    "headline",
    "summary",
    "summary_bullets",
    "sentiment",
    "sentiment_confidence",
    "source_name",
    "source_logo_url",
    "published_at",
    "thumbnail_url",
    "article_url",
    "related_tickers",
    # 2026-12-21: `{SYMBOL: class}` for non-stock chips; iOS `StockNewsArticle` decodes it
    # as an OPTIONAL dictionary (an older app ignores it).
    "related_ticker_types",
    "ai_processed",
}


def _cache_row(**overrides):
    """A well-formed `ticker_news_cache` row as `_format_single_row` emits it."""
    row = {
        "id": "6f1c9d64-0000-4000-8000-000000000001",
        "headline": "Chipmaker beats on revenue",
        "summary": "Full article text.",
        "summary_bullets": ["Revenue up 12%", "Guidance raised"],
        "sentiment": "bullish",
        "sentiment_confidence": 82,
        "source_name": "Reuters",
        "source_logo_url": None,
        "published_at": "2026-07-19T12:00:00+00:00",
        "thumbnail_url": "https://img.example/1.png",
        "article_url": "https://example.com/1",
        "related_tickers": ["NVDA", "AMD"],
        "ai_processed": True,
    }
    row.update(overrides)
    return row


# ── Contract shape ────────────────────────────────────────────────────


def test_article_exposes_exactly_the_keys_ios_decodes():
    article = news_article_from_row(_cache_row())
    assert set(article.model_dump().keys()) == _IOS_ARTICLE_KEYS


def test_feed_envelope_keys_match_ios():
    feed = news_feed_from_payload(
        {"articles": [_cache_row()], "ticker": "NVDA", "cached": True,
         "cache_age_seconds": 42},
        ticker="NVDA",
    )
    assert set(feed.model_dump().keys()) == {
        # `offset` / `has_more` (2026-12-21): iOS `TickerNewsFeedResponse` decodes both as
        # OPTIONAL (an older backend omits them; a missing has_more reads as false).
        "articles", "ticker", "cached", "cache_age_seconds", "offset", "has_more",
    }
    assert feed.ticker == "NVDA"
    assert feed.cached is True
    assert feed.cache_age_seconds == 42
    assert feed.offset == 0 and feed.has_more is False, "an envelope without them pages nothing"


@pytest.mark.parametrize("has_more,offset,n,expected", [
    (True, 0, 1, True),
    (True, 450, 50, True),        # next offset 500: still a valid request
    (True, 451, 50, False),       # next offset 501 would be refused by the route
    ("true", 0, 1, False),        # only an explicit bool True
    (1, 0, 1, False),
    (None, 0, 1, False),
    (False, 0, 1, False),
])
def test_feed_has_more_is_explicit_and_capped(has_more, offset, n, expected):
    feed = news_feed_from_payload(
        {"articles": [_cache_row(id=f"id-{i}") for i in range(n)], "has_more": has_more,
         "offset": offset},
        ticker="NVDA",
    )
    assert feed.has_more is expected


@pytest.mark.parametrize("offset,expected", [(50, 50), (-3, 0), ("50", 0), (True, 0), (None, 0)])
def test_feed_offset_is_sanitised(offset, expected):
    feed = news_feed_from_payload({"articles": [], "offset": offset}, ticker="NVDA")
    assert feed.offset == expected


def test_chip_types_list_only_known_non_stock_symbols():
    row = _cache_row(related_tickers=["NVDA", "GLD", "BTCUSD", "^GSPC", "GCUSD", "DOW", "", None, 7])
    [article] = news_articles_from_rows([row])
    assert article.related_ticker_types == {
        "GLD": "etf", "BTCUSD": "crypto", "^GSPC": "index", "GCUSD": "commodity",
    }, "DOW is Dow Inc. (a stock); an unknown symbol is left out, never guessed"
    plain = news_article_from_row(_cache_row(related_tickers=["NVDA"]))
    assert plain.related_ticker_types is None


def test_a_failing_chip_classifier_never_fails_the_feed(monkeypatch):
    import app.services.asset_class as ac

    def boom(_symbols):
        raise RuntimeError("classifier broke")

    monkeypatch.setattr(ac, "news_ticker_types", boom)
    feed = news_feed_from_payload({"articles": [_cache_row()]}, ticker="NVDA")
    assert len(feed.articles) == 1 and feed.articles[0].related_ticker_types is None


def test_enrich_response_keys_match_ios():
    body = EnrichNewsResponse(
        ticker="NVDA", articles=news_articles_from_rows([_cache_row()])
    ).model_dump()
    assert set(body.keys()) == {"ticker", "articles"}
    assert set(body["articles"][0].keys()) == _IOS_ARTICLE_KEYS


# ── Happy path is untouched ───────────────────────────────────────────


def test_happy_row_round_trips_unchanged():
    row = _cache_row()
    article = news_article_from_row(row)
    assert article.id == row["id"]
    assert article.headline == row["headline"]
    assert article.summary == row["summary"]
    assert article.summary_bullets == row["summary_bullets"]
    assert article.sentiment_confidence == 82
    assert article.related_tickers == ["NVDA", "AMD"]
    assert article.ai_processed is True
    assert article.published_at == row["published_at"]


@pytest.mark.parametrize(
    "stored,expected",
    [
        ("bullish", SentimentValue.POSITIVE),
        ("bearish", SentimentValue.NEGATIVE),
        ("neutral", SentimentValue.NEUTRAL),
        # Empty / missing sentiment is HIDDEN (None) even on an enriched row — no
        # badge without a real classification. Byte-identical to `_to_article`.
        ("", None),
        (None, None),
        # A non-empty but off-schema value on an enriched row still coerces to
        # Neutral (the validator's fallback) rather than dropping the badge.
        ("wildly off-schema", SentimentValue.NEUTRAL),
    ],
)
def test_sentiment_coercion(stored, expected):
    assert news_article_from_row(_cache_row(sentiment=stored)).sentiment == expected


@pytest.mark.parametrize("stored", ["neutral", "bullish", "bearish", "", None])
def test_unenriched_sentiment_is_hidden(stored):
    """Un-enriched rows expose sentiment=None so NO badge renders until a model
    has actually classified the article — the same contract `_to_article`
    enforces for Updates. Forwarding the cache's normalized 'neutral' rendered a
    confident badge no model produced, and made the SAME shared row show a badge
    on the detail tab but none on Updates (the cross-screen invariant break)."""
    article = news_article_from_row(_cache_row(ai_processed=False, sentiment=stored))
    assert article.sentiment is None
    assert article.ai_processed is False


# ── Degraded rows must NOT 500 the feed ───────────────────────────────


@pytest.mark.parametrize(
    "overrides",
    [
        # Every NULLable column at once (fresh DB row, nothing enriched yet).
        {"summary_bullets": None, "related_tickers": None,
         "sentiment_confidence": None, "ai_processed": None, "sentiment": None,
         "summary": None},
        # FMP article with no title — `headline` is REQUIRED on the wire.
        {"headline": None},
        {},  # baseline
        # jsonb columns holding the wrong type entirely.
        {"summary_bullets": {"oops": 1}, "related_tickers": "NVDA"},
        # Non-string members inside the jsonb arrays.
        {"summary_bullets": ["ok", 5, None], "related_tickers": ["NVDA", 7, ""]},
        # Confidence arriving as a float / string / garbage.
        {"sentiment_confidence": 82.7},
        {"sentiment_confidence": "82"},
        {"sentiment_confidence": "n/a"},
        # Out-of-range confidence from a mis-behaving model.
        {"sentiment_confidence": 400},
        {"sentiment_confidence": -5},
        # Non-string url/id values.
        {"id": 123, "thumbnail_url": 42},
        # Missing keys entirely.
        {"id": None, "headline": None, "summary_bullets": None},
    ],
)
def test_degraded_rows_still_validate(overrides):
    article = news_article_from_row(_cache_row(**overrides))
    assert isinstance(article.id, str)
    assert isinstance(article.headline, str)
    assert all(isinstance(b, str) for b in article.summary_bullets)
    assert all(isinstance(t, str) and t for t in article.related_tickers)
    assert 0 <= article.sentiment_confidence <= 100
    assert isinstance(article.ai_processed, bool)


def test_empty_row_validates():
    article = news_article_from_row({})
    assert article.id == ""
    assert article.headline == ""
    assert article.summary_bullets == []
    assert article.ai_processed is False


def test_non_dict_rows_are_skipped_not_fatal():
    rows = [_cache_row(), None, "junk", 7, {"headline": "bare"}]
    assert len(news_articles_from_rows(rows)) == 2
    assert news_articles_from_rows(None) == []
    assert news_articles_from_rows("nope") == []


# ── Service envelope guards ───────────────────────────────────────────


def test_malformed_envelope_falls_back_to_endpoint_key():
    feed = news_feed_from_payload(None, ticker="COMMODITY_GC")
    assert isinstance(feed, TickerNewsFeedResponse)
    assert feed.ticker == "COMMODITY_GC"
    assert feed.articles == []
    assert feed.cached is False
    assert feed.cache_age_seconds is None


def test_envelope_cache_age_coercion():
    assert news_feed_from_payload(
        {"cache_age_seconds": "300"}, ticker="X"
    ).cache_age_seconds == 300
    assert news_feed_from_payload(
        {"cache_age_seconds": "soon"}, ticker="X"
    ).cache_age_seconds is None
    # The fallback path legitimately reports an unknown age.
    assert news_feed_from_payload(
        {"cache_age_seconds": None}, ticker="X"
    ).cache_age_seconds is None


def test_envelope_articles_wrong_type_degrades_to_empty():
    feed = news_feed_from_payload({"articles": {"a": 1}, "ticker": "X"}, ticker="X")
    assert feed.articles == []


# ── Enrichment id sanitation ──────────────────────────────────────────


def test_placeholder_ids_are_dropped():
    # temp_/raw_ are handed out by the cache service itself when no DB id
    # exists; sample_ comes from iOS mock data. None is a row key.
    assert sanitize_article_ids(["temp_0", "raw_3", "sample_1"]) == []


def test_ids_dedup_and_drop_non_strings():
    assert sanitize_article_ids(["a", "a", "b", "", None, 7, {"id": "c"}]) == ["a", "b"]


def test_ids_non_list_is_empty():
    assert sanitize_article_ids("abc") == []
    assert sanitize_article_ids(None) == []


def test_id_cap_is_a_real_bound():
    # The endpoints reject anything above this; keep the constant honest so a
    # single request can't fan out into an unbounded Gemini batch.
    assert MAX_ENRICH_ARTICLE_IDS == 50
    assert len(sanitize_article_ids([f"id-{i}" for i in range(80)])) == 80
