"""News + Insights fixes of 2026-12-20 (AI deep check: N1 N2 N5 N6 N7, UPD-1..4).

Hermetic: a small merge-semantics fake stands in for Supabase, FMP is a stub, and the iOS
half is read from the Swift source with comments stripped and each check bound to its own
declaration (testing.md section 3).
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api.v1.endpoints import updates as ep
from app.integrations.fmp import EmptyAfterFailure, FMPUnavailableException
from app.services import news_cache_service as ncs
from app.services import sentiment_service as ss
from app.services.news_cache_service import MARKET_SCOPE, NewsCacheService, news_outage
from app.services.updates_insight_sweeper import InsightSweeper, _read_is_complete
from app.services.updates_materiality import (
    ACTION_GENERATE,
    ACTION_SKIP,
    ACTION_TOUCH,
    UNJUDGED_FAILURE_PREFIX,
    canonical_band,
    classify_move,
    compute_inputset_id,
    corpus_article_ids,
    decide,
)

# ── A fake `ticker_news_cache` with PostgREST's upsert semantics ─────────────

_DEFAULTS = {
    "related_tickers": [], "summary_bullets": [], "sentiment": None,
    "sentiment_confidence": 0, "ai_processed": False, "ai_model": None,
}


class _Table:
    def __init__(self, db):
        self.db, self.op, self.filters = db, "select", {}

    def select(self, *a, **k):
        return self

    def eq(self, col, val):
        self.filters[col] = val
        return self

    def in_(self, *a):
        return self

    def gte(self, *a):
        return self

    @property
    def not_(self):
        # `_get_cached(dated_only=True)` (the ticker / index pagers) reads dated rows only.
        table = self

        class _Not:
            def is_(self, col, value):
                assert value == "null"
                table.filters.setdefault("_not_null", []).append(col)
                return table

        return _Not()

    def order(self, *a, **k):
        return self

    def range(self, start, end):
        self.window = (start, end)
        return self

    def upsert(self, rows, on_conflict=None, ignore_duplicates=False, returning=None):
        self.op, self.rows, self.create_only = "upsert", rows, ignore_duplicates
        return self

    def execute(self):
        db = self.db
        if self.op == "select":
            if db.fail_selects:
                db.fail_selects -= 1
                raise RuntimeError("connection reset")
            rows = [dict(r) for r in db.rows.values() if r["ticker"] == self.filters.get("ticker")]
            for col in self.filters.get("_not_null", []):
                rows = [r for r in rows if r.get(col) is not None]
            rows.sort(key=lambda r: r.get("published_at") or "", reverse=True)
            start, end = getattr(self, "window", (0, len(rows)))
            return SimpleNamespace(data=rows[start:end + 1])
        if self.create_only and db.fail_prepass:
            raise RuntimeError("pre-pass refused")
        out = []
        for row in self.rows:
            key = (row["ticker"], row["external_id"])
            if key in db.rows:
                if not self.create_only:
                    db.rows[key].update(row)
            else:
                db.rows[key] = {"id": f"id-{len(db.rows)}", **_DEFAULTS, **row}
            out.append(dict(db.rows[key]))
        return SimpleNamespace(data=out)


class _DB:
    def __init__(self):
        self.rows, self.fail_selects, self.fail_prepass = {}, 0, False

    def table(self, name):
        assert name == "ticker_news_cache"
        return _Table(self)


class _FMP:
    def __init__(self, n=60, answer=None):
        self.n, self.answer, self.limits = n, answer, []

    async def get_stock_news(self, ticker=None, limit=10, **k):
        self.limits.append(limit)
        await asyncio.sleep(0)
        return self.answer if self.answer is not None else _raw(min(self.n, limit), ticker)

    async def get_crypto_news(self, ticker=None, limit=10, **k):
        return await self.get_stock_news(ticker, limit)

    async def get_general_news(self, limit=10, **k):
        return []


def _raw(n, symbol="AAPL", step=timedelta(minutes=30)):
    now = datetime.now(timezone.utc)
    return [
        {"url": f"https://x.test/{i}", "title": f"Story {i}", "text": "t", "publisher": "Reuters",
         "publishedDate": (now - i * step).isoformat(), "symbol": symbol}
        for i in range(n)
    ]


def _news(db=None, fmp=None):
    svc = object.__new__(NewsCacheService)
    svc.supabase, svc.fmp, svc.gemini = db or _DB(), fmp or _FMP(), None
    svc._inflight, svc._enrich_inflight = {}, {}
    return svc


def _enrich_all(db):
    for row in db.rows.values():
        row.update(summary_bullets=json.dumps(["a", "b"]), sentiment="bullish",
                   sentiment_confidence=80, ai_processed=True, ai_model="m",
                   related_tickers=["AAPL", "MSFT"])


# ── N1: a failed cache read never erases stored enrichment ───────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["ticker", "index"])
async def test_one_failed_cache_read_keeps_and_serves_the_stored_summaries(path):
    db = _DB()
    svc = _news(db, _FMP(n=12))

    async def _open():
        if path == "ticker":
            return await svc.get_ticker_news("AAPL", limit=50)
        return await svc.get_index_news("^GSPC", limit=50, news_tickers="AAPL")

    first = await _open()
    assert first["cached"] is False and not any(a["ai_processed"] for a in first["articles"])
    _enrich_all(db)
    db.fail_selects = 1
    again = await _open()
    assert all(r["ai_processed"] and r["sentiment"] == "bullish" for r in db.rows.values()), (
        "a blip on one SELECT blanked summaries already paid for"
    )
    assert len(again["articles"]) == 12
    for a in again["articles"]:
        assert a["ai_processed"] is True and a["summary_bullets"] == ["a", "b"]
        assert a["sentiment"] == "bullish" and a["related_tickers"] == ["AAPL", "MSFT"]
        assert a["id"].startswith("id-")


@pytest.mark.asyncio
async def test_a_mixed_cold_write_serves_old_summaries_and_new_rows_unenriched():
    db = _DB()
    svc = _news(db, _FMP(n=3))
    await svc.get_ticker_news("AAPL")
    _enrich_all(db)
    svc.fmp = _FMP(n=5)
    db.fail_selects = 1
    out = (await svc.get_ticker_news("AAPL"))["articles"]
    assert [a["ai_processed"] for a in out] == [True] * 3 + [False] * 2
    assert out[4]["sentiment"] is None and out[4]["related_tickers"] == ["AAPL"]


@pytest.mark.asyncio
async def test_a_failed_create_only_pass_still_serves_the_page():
    db = _DB()
    db.fail_prepass = True
    out = await _news(db, _FMP(n=4)).get_ticker_news("AAPL")
    assert len(out["articles"]) == 4 and len(db.rows) == 4


# ── N2: a small caller never sets the size of the cached page ────────────────

@pytest.mark.asyncio
async def test_the_chat_tools_eight_do_not_become_the_news_tab():
    db, fmp = _DB(), _FMP(n=60)
    svc = _news(db, fmp)
    chat, tab = await asyncio.gather(
        svc.get_ticker_news("CROX", limit=8), svc.get_ticker_news("CROX", limit=50))
    later = await svc.get_ticker_news("CROX", limit=50)
    assert fmp.limits == [50], "still exactly one FMP call"
    assert (len(chat["articles"]), len(tab["articles"]), len(later["articles"])) == (8, 50, 50)


@pytest.mark.asyncio
async def test_slicing_keeps_the_outage_marker():
    out = await _news(fmp=_FMP(answer=EmptyAfterFailure("503"))).get_ticker_news("CROX", limit=8)
    assert out["articles"] == [] and out["fetch_failed"] is True


# ── N7: an outage is an error, never an empty feed ───────────────────────────

@pytest.mark.parametrize("payload, scope, typed", [
    ({"articles": [], "fetch_failed": True}, "CROX", True),
    ({"articles": [], "fetch_failed": True}, MARKET_SCOPE, True),
    ({"articles": [], "fetch_failed": True}, "KCUSD", False),       # withdrawn: no feed at all
    ({"articles": [], "fetch_failed": True}, "GCUSD", True),        # covered: its proxies' feed
    ({"articles": [], "fetch_failed": True}, " plusd ", True),
    ({"articles": []}, "GCUSD", False),
    ({"articles": []}, "CROX", False),                              # measured empty
    ({"articles": [{"id": "1"}], "fetch_failed": True}, "CROX", False),
    ({"articles": [], "fetch_failed": "yes"}, "CROX", False),
    (None, "CROX", False),
])
def test_news_outage_names_only_a_real_outage(payload, scope, typed):
    assert isinstance(news_outage(payload, scope), FMPUnavailableException) is typed


class _FeedNews:
    def __init__(self, payload):
        self.payload = payload

    async def get_ticker_news(self, *a, **k):
        return self.payload

    get_market_news = get_ticker_news


class _Cards:
    def __init__(self, cards=None):
        self.cards = cards or {}

    async def get_cards(self, scopes):
        return self.cards

    def build_fallback_card(self, scope, corpus):
        return None


def _feed(monkeypatch, payload, scope="CROX", offset=0, cards=None):
    monkeypatch.setattr(ep, "get_news_cache_service", lambda: _FeedNews(payload))
    monkeypatch.setattr(ep, "get_news_insight_service", lambda: _Cards(cards))
    return asyncio.run(ep.get_updates_feed(scope=scope, limit=50, offset=offset))


_OUT = {"articles": [], "ticker": "CROX", "cached": False, "cache_age_seconds": 0,
        "fetch_failed": True}


@pytest.mark.parametrize("scope", ["CROX", "GCUSD", MARKET_SCOPE])
def test_the_updates_feed_answers_an_outage_with_the_typed_error(monkeypatch, scope):
    resp = _feed(monkeypatch, _OUT, scope=scope)
    assert getattr(resp, "status_code", 200) == 502
    body = json.loads(resp.body)
    assert body["error_code"] == "FMP_UNAVAILABLE" and body["user_message"]


def test_a_quiet_ticker_a_deep_page_and_a_withdrawn_commodity_stay_empty(monkeypatch):
    quiet = {k: v for k, v in _OUT.items() if k != "fetch_failed"}
    for kwargs in ({"payload": quiet}, {"payload": _OUT, "offset": 50},
                   {"payload": _OUT, "scope": "KCUSD"}):
        resp = _feed(monkeypatch, **kwargs)
        assert resp.articles == [] and resp.insight is None


def test_a_web_only_card_is_still_served_over_an_outage(monkeypatch):
    card = {
        "scope": "CROX", "headline": "Crocs jumps on a bid", "bullets": ["a.", "b."],
        "sentiment": "Bullish", "badge": "24h", "article_count": 0, "is_stale": False,
        "generated_at": datetime.now(timezone.utc).isoformat(), "ai_generated": True,
        "web_only": True, "sources": [],
    }
    resp = _feed(monkeypatch, _OUT, cards={"CROX": card})
    assert resp.insight is not None and resp.insight.headline == "Crocs jumps on a bid"


@pytest.mark.asyncio
async def test_a_market_outage_is_marked_and_a_quiet_market_is_not(monkeypatch):
    async def _buzz(self):
        return frozenset()

    monkeypatch.setattr(NewsCacheService, "_market_trending_tickers", _buzz)
    out = await _news(fmp=_FMP(answer=EmptyAfterFailure("503")))._fetch_market_news(50)
    assert out["articles"] == [] and out["fetch_failed"] is True
    ro = await _news(fmp=_FMP(answer=EmptyAfterFailure("503")))._market_read_only_page(50)
    assert ro["articles"] == [] and ro["fetch_failed"] is True
    quiet = await _news(fmp=_FMP(answer=[]))._fetch_market_news(50)
    assert quiet["articles"] == [] and "fetch_failed" not in quiet


# ── N5: a change is measured only where both windows were loaded ─────────────

def _articles(n, days):
    return _raw(n, step=timedelta(days=days) / n)


def test_an_eight_day_page_measures_no_weekly_change():
    """50 evenly spread stories over 8 days used to read +633%."""
    articles = _articles(50, 8)
    svc = ss.SentimentService.__new__(ss.SentimentService)
    _, cur, prev, *_ = svc._compute_news_score(articles, hours=168)
    assert cur > prev > 0
    assert svc._news_change(articles, cur, prev, 168) == (0.0, False)
    _, cur, prev, *_ = svc._compute_news_score(articles, hours=24)
    assert svc._news_change(articles, cur, prev, 24)[1] is True       # 48 h IS covered


def test_coverage_is_judged_by_the_fetch_not_by_the_oldest_story():
    now = datetime.now(timezone.utc)
    change = ss.SentimentService._news_change
    full = ss._CoveredArticles(_articles(6, 8), now - timedelta(days=14))
    assert change(full, 4, 2, 168) == (100.0, True)                   # quiet, complete
    capped = ss._CoveredArticles(_articles(500, 3), now - timedelta(days=3))
    assert change(capped, 500, 0, 168) == (0.0, False)                # used to be +100%
    assert change(full, 3, 0, 168) == (0.0, False)                    # no % over zero
    assert change(full, 0, 0, 168) == (0.0, True)
    assert change(full, 0, 4, 168) == (-100.0, True)
    assert change([], 0, 0, 24) == (0.0, False)
    assert change([{"publishedDate": "garbage"}, None], 0, 0, 24) == (0.0, False)


class _WindowFMP:
    def __init__(self, pages):
        self.pages = pages

    async def get_stock_news(self, ticker=None, limit=250, page=0, **k):
        return self.pages[page]


@pytest.mark.asyncio
@pytest.mark.parametrize("pages, complete", [
    ([_articles(40, 5)], True),
    ([[]], True),
    ([_articles(250, 2), _articles(10, 5)], True),
    ([_articles(250, 2), []], True),
    ([_articles(250, 2), _articles(250, 3)], False),
    ([_articles(250, 2), EmptyAfterFailure("503")], False),
])
async def test_a_capped_or_broken_window_is_not_called_complete(pages, complete):
    svc = ss.SentimentService.__new__(ss.SentimentService)
    svc.fmp = _WindowFMP(pages)
    got = await svc._fetch_news("AAPL")
    age = datetime.now(timezone.utc) - (got.covered_since or datetime.now(timezone.utc))
    assert (age > timedelta(days=13)) is complete


@pytest.mark.asyncio
async def test_the_reading_carries_the_flags_chat_reads(monkeypatch):
    ss._cache.clear()
    svc = ss.SentimentService.__new__(ss.SentimentService)

    async def _arts(*a, **k):
        return _articles(50, 8)

    async def _none(*a, **k):
        return {}

    async def _zero(*a, **k):
        return (0, 0, True)

    monkeypatch.setattr(svc, "_get_articles", _arts)
    monkeypatch.setattr(svc, "_fetch_price_data", _none)
    monkeypatch.setattr(svc, "_fetch_historical_prices", _none)
    monkeypatch.setattr(ss, "get_social_mentions_service", lambda: SimpleNamespace(
        get_mentions_24h=_zero, get_mentions_7d=_zero))
    dump = (await svc.get_sentiment("CROX")).model_dump()
    ss._cache.clear()
    assert dump["news_articles_change_7d"] == 0.0 and dump["news_change_7d_known"] is False
    assert dump["news_change_known"] is True
    assert isinstance(dump["news_articles_change_7d"], float)         # shipped apps decode it


@pytest.mark.asyncio
async def test_stale_rows_after_an_outage_measure_no_change(monkeypatch):
    svc = ss.SentimentService.__new__(ss.SentimentService)

    async def _fail(*a, **k):
        return EmptyAfterFailure("503")

    monkeypatch.setattr(svc, "_fetch_news", _fail)
    old = datetime.now(timezone.utc) - timedelta(days=14)
    monkeypatch.setattr(svc, "_load_from_db", lambda t, stale_ok=False: (
        ss._CoveredArticles(_articles(5, 13), old) if stale_ok else None))
    got = await svc._get_articles("AAPL")
    assert len(got) == 5 and svc._news_change(got, 0, 5, 24) == (0.0, False)


# ── N6: rows first saved by the Analysis tab get their ticker chips ──────────

def _sentiment(db):
    svc = ss.SentimentService.__new__(ss.SentimentService)
    svc.supabase = db
    return svc


def test_the_analysis_tab_writes_related_tickers_on_new_rows_only():
    db = _DB()
    raw = _raw(3, "AAPL, msft")
    raw[2]["symbol"] = None
    raw.insert(1, dict(raw[0]))                    # FMP repeats a link: rows still line up
    _sentiment(db)._persist_articles("AAPL", raw)
    by = {k[1]: r["related_tickers"] for k, r in db.rows.items()}
    assert by == {"https://x.test/0": ["AAPL", "MSFT"], "https://x.test/1": ["AAPL", "MSFT"],
                  "https://x.test/2": ["AAPL"]}
    _enrich_all(db)
    for r in db.rows.values():
        r["related_tickers"] = ["AAPL", "NVDA"]
    _sentiment(db)._persist_articles("AAPL", raw)
    assert all(r["related_tickers"] == ["AAPL", "NVDA"] and r["ai_processed"]
               for r in db.rows.values()), "a refresh stripped the model's tickers"


def test_a_failed_create_only_pass_does_not_block_the_save():
    db = _DB()
    db.fail_prepass = True
    _sentiment(db)._persist_articles("AAPL", _raw(2))
    assert len(db.rows) == 2


# ── UPD-2: yesterday's hidden no-cause card is replaced ──────────────────────

_MODEL = "m"
_TUE = datetime(2026, 12, 15, 20, 0, tzinfo=timezone.utc)
_WED = datetime(2026, 12, 16, 14, 40, tzinfo=timezone.utc)          # 09:40 ET
_CORPUS = [{"id": str(i), "external_id": f"u{i}", "headline": f"h{i}"} for i in range(3)]


def _decide(reason, *, scope="ORCL", now=_WED, gen=_TUE, change=-9.0, corpus=None, **state):
    band = classify_move(-9.0, 0.025, market_cap=None, is_index=False)
    row = {
        "last_inputset_id": compute_inputset_id(
            corpus_article_ids(_CORPUS), canonical_band(band), _MODEL),
        "last_price_band": band, "last_trigger_reason": reason,
        "last_generated_at": gen.isoformat(), "close_cycle": gen.isoformat(), **state,
    }
    return decide(
        scope=scope, corpus=corpus or _CORPUS, quote={"changePercentage": change}, state=row,
        market_change_percent=0.1, close_cycle_start=now - timedelta(hours=18), now=now,
        model=_MODEL, market_active=True, is_market_scope=scope == MARKET_SCOPE,
        sigma_daily=0.025,
    )


def test_an_aged_no_cause_card_is_rewritten_once():
    d = _decide("move:down:none + new_articles (3)")
    assert d.action == ACTION_GENERATE and d.reason == "aged_no_cause"
    # Written: the state no longer carries the tag, so the money-saver is back.
    after = _decide(d.reason, gen=_WED, now=_WED + timedelta(hours=2))
    assert after.action in (ACTION_SKIP, ACTION_TOUCH)


@pytest.mark.parametrize("reason, kwargs", [
    ("move:down:company + new_articles (3)", {}),                   # still shown next day
    ("move:down:market", {}),
    ("new_articles (3)", {}),
    ("web_only + move:down:none", {}),                              # not a leading tag
    (None, {}),
    ("move:down:none", {"scope": "BTCUSD"}),                        # a coin's lasts 24 h
    ("move:down:none", {"now": _TUE + timedelta(hours=2)}),         # same ET day
    ("move:down:none", {"now": datetime(2026, 12, 16, 4, 30, tzinfo=timezone.utc)}),  # 23:30 ET
])
def test_every_other_unchanged_card_still_costs_nothing(reason, kwargs):
    assert _decide(reason, **kwargs).action in (ACTION_SKIP, ACTION_TOUCH)


def test_the_caps_still_bound_the_replacement():
    capped = _decide("move:down:none", regen_day="2026-12-16", regen_count_today=99)
    assert capped.action == ACTION_SKIP and capped.reason == "daily_cap"
    failed = _decide("move:down:none", last_failure_at=(_WED - timedelta(minutes=5)).isoformat(),
                     last_error=f"{UNJUDGED_FAILURE_PREFIX}gemini unavailable")
    assert failed.action == ACTION_SKIP and failed.reason == "failure_cooldown"


def _replay(error, *, until=(10, 0)):
    """The gate every 5 minutes from 04:05 ET on WED, every attempt failing with ``error``:
    ``(attempt times, the state row left behind)``."""
    state = {"regen_day": "2026-12-16", "regen_count_today": 0, "attempts_today": 0}
    at, tries = datetime(2026, 12, 16, 9, 5, tzinfo=timezone.utc), []
    end = datetime(2026, 12, 16, until[0] + 5, until[1], tzinfo=timezone.utc)
    while at < end:
        if _decide("move:down:none", now=at, **state).action == ACTION_GENERATE:
            tries.append(at)
            state["attempts_today"] += 1
            state["last_failure_at"], state["last_error"] = at.isoformat(), error
        at += timedelta(minutes=5)
    return tries, state


@pytest.mark.parametrize("error, tries", [
    ("conclusion_guard: no consequence", 1),                # judged: the same stories again
    ("generation returned no card", 1),
    (None, 1),
    (f"{UNJUDGED_FAILURE_PREFIX}gemini unavailable", 2),    # an outage judged nothing
])
def test_a_failing_rewrite_never_spends_the_days_attempts(error, tries):
    attempts, state = _replay(error)
    assert len(attempts) == tries
    # 10:00 ET: real news. It must still find an attempt.
    story = [{"id": "9", "external_id": "u9", "headline": "Oracle cuts guidance"}]
    d = _decide("move:down:none", now=datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc),
                corpus=story + _CORPUS, **state)
    assert d.action == ACTION_GENERATE and "new_articles" in d.reason


def test_yesterdays_failure_does_not_cost_today_its_try():
    d = _decide("move:down:none", regen_day="2026-12-15", attempts_today=9,
                last_failure_at=(_TUE + timedelta(hours=1)).isoformat(),
                last_error="conclusion_guard: x")
    assert d.action == ACTION_GENERATE and d.reason == "aged_no_cause"


# ── UPD-3: every watcher's row is read ───────────────────────────────────────

class _Names:
    """PostgREST's silent 1,000-row cap, whatever the range asks."""

    def __init__(self, rows, fail_page=None):
        self.rows, self.fail_page, self.page = rows, fail_page, 0
        self.ordered = None

    def table(self, name):
        self.window = (0, 10 ** 9)
        return self

    def select(self, *a):
        return self

    def in_(self, *a):
        return self

    def order(self, col, desc=False):
        self.ordered = col
        return self

    def range(self, start, end):
        self.window = (start, end)
        return self

    def execute(self):
        self.page += 1
        if self.fail_page == self.page:
            raise RuntimeError("reset")
        start, end = self.window
        return SimpleNamespace(data=self.rows[start:min(end + 1, start + 1000)])


def _company_names(db):
    sweeper = object.__new__(InsightSweeper)
    sweeper.supabase = db
    return sweeper._company_names(["AAPL", "ORCL"])


def test_a_name_past_the_row_cap_is_found():
    rows = [{"ticker": "AAPL", "company_name": "Apple Inc."}] * 1000
    db = _Names(rows + [{"ticker": "ORCL", "company_name": "Oracle Corporation"}])
    names = _company_names(db)
    assert names == {"AAPL": "Apple Inc.", "ORCL": "Oracle Corporation"}
    assert _read_is_complete(names) is True and db.ordered == "id"


def test_a_lost_second_page_is_incomplete_not_a_short_answer():
    db = _Names([{"ticker": "AAPL", "company_name": "Apple Inc."}] * 1500, fail_page=2)
    names = _company_names(db)
    assert names == {} and _read_is_complete(names) is False


# ── iOS: UPD-1 and UPD-4 (source scans) ──────────────────────────────────────

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"


def _swift(rel):
    src = (_IOS / rel).read_text(encoding="utf-8")
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)(?<!:)//.*$", "", src)


def _body(src, opener):
    assert src.count(opener) == 1, f"{opener!r} x{src.count(opener)}"
    start = src.index("{", src.index(opener) + len(opener) - 1)
    depth = 0
    for k in range(start, len(src)):
        depth += (src[k] == "{") - (src[k] == "}")
        if depth == 0:
            return re.sub(r"\s+", "", src[start:k + 1])
    raise AssertionError("unbalanced")


_VM = "ViewModels/UpdatesViewModel.swift"
_LOAD = "private func loadFeed(for tab: NewsFilterTab, force: Bool, fresh: Bool = false) async {"


def test_only_the_load_that_set_the_paging_flag_clears_it():
    body = _body(_swift(_VM), "private func loadMoreIfNeeded(scope: String, token: UUID) async {")
    assert "defer{ifloadToken==token{isLoadingMore=false}}" in body
    assert "defer{isLoadingMore=false}" not in body
    assert "offset:requestedOffset" in body
    # The drop exit marks the run so the footer gets a new identity (review UPD-1, 2026-12-21).
    assert body.index("guardloadedOffset==requestedOffsetelse{listRestarted=truereturn}") < body.index("loadedOffset+=")


def test_an_aged_feed_is_checked_again_on_every_return():
    vm = _swift(_VM)
    gate = _body(vm, "func refreshFeedIfAged() {")
    for token in ("isTabActive", "!isLoading", "agedRefreshTask==nil", "snapshotSavedAt==nil",
                  "shownFeedScope==scope", "!feedIsFromEarlierETDay",
                  "Date().timeIntervalSince(fetchedAt)>feedMaxAge"):
        assert token in gate, token
    assert gate.index("feedCheckIsDue=true") < gate.index("agedRefreshTask=Task")
    active = _body(vm, "func setTabActive(_ active: Bool) {")
    assert active.index("reloadFeedIfDayRolledOver()") < active.index("refreshFeedIfAged()")
    load = _body(vm, _LOAD)
    cached = load[load.index("if!force,letcached=feedCache[scope]{"):load.index("letkeepsShownRows")]
    assert "refreshFeedIfAged()return}" in cached, "a chip tap paints an old card and stops"
    view = re.sub(r"\s+", "", _swift("Views/Screens/UpdatesView.swift"))
    assert "viewModel.reloadFeedIfDayRolledOver()viewModel.refreshFeedIfAged()" in view


def test_the_fetch_time_moves_only_with_a_network_page_zero():
    vm = _swift(_VM)
    assert re.findall(r"feedFetchedAt\[scope\] = (\S+)", vm) == ["fetchedAt", "Date()"]
    assert "feedFetchedAt[scope]=fetchedAt" in _body(vm, _LOAD)
    aged = _body(vm, "private func refreshAgedFeed(scope: String, token: UUID) async {")
    assert "feedFetchedAt[scope]=Date()" in aged
    assert aged.index("guardloadToken==token,selectedTab?.scope==scope") < aged.index("mergeNewestPage(response)")
    failure = aged[aged.index("}catch{"):]
    assert "feedCheckIsDue" not in failure and "self.error" not in failure, (
        "a failed background check must stay quiet AND keep the footer from claiming 'up to date'"
    )
    ended = _body(vm, "func handleIdentityChange(isActiveTab: Bool) async {")
    assert "feedFetchedAt.removeAll()" in ended and "agedRefreshTask?.cancel()" in ended


def test_an_unchecked_card_claims_nothing_but_its_age():
    card = _swift("Views/Organisms/InsightsSummaryCard.swift")
    footer = _body(card, "private var footerText: String {")
    assert footer.startswith("{ifcheckIsDue{returnsummary.timeAgo}")
    assert "checkIsDue:viewModel.feedCheckIsDue" in re.sub(
        r"\s+", "", _swift("Views/Screens/UpdatesView.swift"))


def test_the_background_merge_never_drops_the_pages_already_read():
    merge = _body(_swift(_VM), "private func mergeNewestPage(_ response: UpdatesFeedResponse) -> Bool {")
    kept = merge[merge.index("ifoverlaps{"):merge.index("}else{")]
    assert "letmerged:[NewsArticle]=fresh+allNewsArticles" in kept
    # Read (the offset-bound gate, review UPD-2 2026-12-21), never written.
    assert not re.search(r"loadedOffset[+\-]?=(?!=)", kept), "moving the offset by the new rows can skip a story"
    assert "isEnrichable" in merge, "placeholder ids (raw_0) would match unrelated stories"


def test_the_background_merge_pages_on_and_keeps_the_newest_first():
    """A thin ticker's 20 rows (has_more false) gain a back-filled fortnight: the rest must be
    reachable, and the older rows must not take the top of the list (paid enrichment starts
    there)."""
    merge = _body(_swift(_VM), "private func mergeNewestPage(_ response: UpdatesFeedResponse) -> Bool {")
    kept = merge[merge.index("ifoverlaps{"):merge.index("}else{")]
    # Through the offset-bound gate (review UPD-2 2026-12-21): never re-armed past offset 500.
    more = "ifresponse.hasMore==true{hasMorePages=pageMayFollow(response.hasMore,after:loadedOffset)}"
    assert more in kept and kept.index(more) < kept.index("guard!fresh.isEmptyelse{returnfalse}"), (
        "has_more must be taken even when the page holds no new story")
    assert "hasMorePages=false" not in kept, "page 0 cannot say that the pages below it ended"
    assert "allNewsArticles=merged.sorted{$0.publishedAt>$1.publishedAt}" in kept
    assert "at:0" not in kept
