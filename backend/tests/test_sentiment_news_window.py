"""The Sentiment card's "Last 24H" and "Last 7D" showed the SAME News Sentiment for coins.

Developer (2026-09-21): *"i toggle Last 24H and Last 7D but nothing is change."* Live: the ETH
response carried identical 24h and 7d article counts; `ticker_news_cache` held 58 ETHUSD rows
whose oldest was 16.8 h (BTCUSD 87 rows, 10.8 h) while AAPL held 250 rows over 183 h.

Two halves, both in `sentiment_service`:
1. `_load_from_db` treated the table as a HIT whenever `cached_at` was fresh — and the News
   tab / Updates sweeper keep it fresh with their own 50-row page, pruned after 6 h — so the
   sentiment service never fetched its own 14-day set. "Fresh" was conflated with "covers
   the window".
2. `_fetch_news` for crypto asked FMP for `limit=1000` with NO date window and one page;
   FMP caps a page at 250 rows, so a coin's "7 days" was however far 250 articles reached.

Hermetic: a recording Supabase fake, recording FMP fakes, fixed clocks via monkeypatch.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import app.services.sentiment_service as ss
from app.integrations.fmp import EmptyAfterFailure
from app.services.sentiment_service import (
    _NEWS_MAX_PAGES,
    _NEWS_PAGE_SIZE,
    _NEWS_WINDOW_DAYS,
    _OWN_FETCH_TTL,
    SentimentService,
)

NOW = datetime(2026, 9, 21, 18, 0, tzinfo=timezone.utc)


# ── fakes ────────────────────────────────────────────────────────────────────


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def execute(self):
        return SimpleNamespace(data=self.rows)


class _Supabase:
    def __init__(self, rows):
        self.rows = rows

    def table(self, _name):
        return _Query(self.rows)


def _rows(n, *, oldest_hours, newest_hours=0.5, cached_age_hours=1.0):
    """`n` rows spread evenly from `newest_hours` to `oldest_hours` ago."""
    out = []
    for i in range(n):
        frac = i / (n - 1) if n > 1 else 0.0
        age = newest_hours + (oldest_hours - newest_hours) * frac
        out.append({
            "headline": f"h{i}", "summary": "", "sentiment": None, "sentiment_confidence": None,
            "published_at": (NOW - timedelta(hours=age)).isoformat(),
            "source_name": "x",
            "cached_at": (NOW - timedelta(hours=cached_age_hours)).isoformat(),
        })
    return out


def _svc(rows, *, own_fetch_ago=None, own_store_ago=None):
    """`own_fetch_ago` seconds since this service last pulled its own 14-day window (the
    COVERAGE memo); `own_store_ago` since that window was really STORED (the FRESHNESS
    stamp). None = never."""
    import time as _t
    svc = SentimentService.__new__(SentimentService)
    svc.supabase = _Supabase(rows)
    if own_fetch_ago is not None:
        memo = svc._own_fetch_map()
        memo["ETHUSD"] = _t.monotonic() - own_fetch_ago
        memo["AAPL"] = _t.monotonic() - own_fetch_ago
    if own_store_ago is not None:
        stored = svc.__dict__.setdefault("_own_stored_at", {})
        stored["ETHUSD"] = _t.monotonic() - own_store_ago
        stored["AAPL"] = _t.monotonic() - own_store_ago
    return svc


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch):
    class _DT(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz else NOW.replace(tzinfo=None)
    monkeypatch.setattr(ss, "datetime", _DT)


# ── the coverage rule ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "n,oldest_h,expect_hit,why",
    [
        (58, 16.8, False, "ETH live: a cached owner page, all younger than a day → fetch"),
        (87, 10.8, False, "BTC live"),
        (8, 3.0, False, "the chat tool's 8-row write is a cached page too → fetch"),
        (250, 183.0, True, "AAPL live: reaches past the 7-day window → hit"),
        (12, 5 * 24.0, False, "a thin ticker we have never fetched ourselves → fetch once"),
        (50, 3 * 24.0, False, "an owner page, all inside the window → truncated"),
        (50, 7 * 24.0 + 1, True, "an owner-sized set that DOES reach the window → hit"),
        (300, 2 * 24.0, False, "our own set, but not yet fetched in this process → fetch"),
    ],
)
def test_a_never_fetched_ticker_is_a_hit_only_when_the_set_covers_the_window(
    n, oldest_h, expect_hit, why
):
    got = _svc(_rows(n, oldest_hours=oldest_h))._load_from_db("ETHUSD")
    assert (got is not None) is expect_hit, why
    if expect_hit:
        assert len(got) == n


@pytest.mark.parametrize(
    "n,oldest_h",
    [(300, 2 * 24.0), (500, 2.6 * 24.0), (58, 16.8), (12, 5 * 24.0)],
)
def test_after_our_own_fetch_a_short_set_is_a_hit_until_the_memo_expires(n, oldest_h):
    """⚠️ The refetch loop this prevents: `_fetch_news` is capped at two pages, so a busy
    ticker's own 500-row set spans ~2.6 days and can NEVER reach 7. Judged on coverage
    alone it would be "truncated" forever — two FMP calls and a 500-row upsert on every
    request past the 15-minute result cache."""
    rows = _rows(n, oldest_hours=oldest_h)
    assert _svc(rows, own_fetch_ago=60)._load_from_db("ETHUSD") is not None
    assert _svc(rows, own_fetch_ago=_OWN_FETCH_TTL + 60)._load_from_db("ETHUSD") is None


def test_the_memo_is_bounded():
    """It lives on the process-wide singleton and only `_note_own_fetch` ever writes, so
    without a cap every ticker ever viewed stays for the life of the process."""
    from app.services.sentiment_service import _OWN_FETCH_MAX_ENTRIES

    svc = _svc([])
    for i in range(_OWN_FETCH_MAX_ENTRIES + 50):
        svc._note_own_fetch(f"T{i}")
    memo = svc._own_fetch_map()
    assert len(memo) <= _OWN_FETCH_MAX_ENTRIES
    assert svc._fetched_own_window(f"T{_OWN_FETCH_MAX_ENTRIES + 49}"), "the newest survives"
    assert not svc._fetched_own_window("T0"), "the oldest was evicted"


def test_re_fetching_a_ticker_moves_it_to_the_newest_end():
    """⚠️ Re-assigning an existing key does NOT move it in a dict — the entry keeps its
    original insertion position, so eviction would drop a ticker that is fetched on every
    request while sparing 1,023 one-off lookups. `_note_own_fetch` pops before writing."""
    from app.services.sentiment_service import _OWN_FETCH_MAX_ENTRIES as CAP

    svc = _svc([])
    svc._note_own_fetch("ETHUSD")                       # oldest entry
    for i in range(CAP - 200):
        svc._note_own_fetch(f"T{i}")
    svc._note_own_fetch("ETHUSD")                       # still present → must move
    for i in range(400):                                # pushes the total past the cap
        svc._note_own_fetch(f"U{i}")
    memo = svc._own_fetch_map()
    assert len(memo) <= CAP
    assert svc._fetched_own_window("ETHUSD"), (
        "the re-fetched ticker was evicted while one-off lookups survived")


def test_the_memo_is_per_ticker():
    svc = _svc(_rows(58, oldest_hours=16.8), own_fetch_ago=60)
    assert svc._load_from_db("ETHUSD") is not None
    assert svc._load_from_db("SOLUSD") is None, "another ticker has its own window to pull"


def test_the_window_and_page_constants_are_pinned():
    assert _NEWS_WINDOW_DAYS == 7 and _OWN_FETCH_TTL == 14400
    assert _NEWS_PAGE_SIZE == 250 and _NEWS_MAX_PAGES == 2


@pytest.mark.asyncio
async def test_a_successful_page_zero_stamps_the_memo_and_a_failure_does_not():
    svc = _fetch_svc(_FMP([_page_rows(40, oldest_hours=30)]))
    await svc._fetch_news("ethusd", is_crypto=True)
    assert svc._fetched_own_window("ETHUSD"), "the memo is keyed upper-case"
    failed = _fetch_svc(_FMP([], raise_on_page=0))
    await failed._fetch_news("SOLUSD", is_crypto=True)
    assert not failed._fetched_own_window("SOLUSD"), "a raising fetch must not arm the memo"
    # The other failure shape, and the one an `if True:` would arm: page 0 came back as
    # the EmptyAfterFailure marker (a degraded 503), no exception raised. Arming there
    # would suppress the refetch for four hours on the strength of an outage.
    marker = _fetch_svc(_FMP([EmptyAfterFailure("503")]))
    out = await marker._fetch_news("XRPUSD", is_crypto=True)
    assert getattr(out, "fetch_failed", False) is True
    assert not marker._fetched_own_window("XRPUSD"), "a marker must not arm the memo"


def test_a_stale_set_is_a_miss_unless_we_stored_it_ourselves_within_the_ttl():
    """Freshness = our own STORED stamp first, then max(cached_at).

    `_persist_articles` no longer re-stamps `cached_at` on existing rows (the Updates
    sweeper reads it as a story's arrival), so after our own refetch of a thin ticker
    with no new story the newest `cached_at` stays old. The stored stamp is what says the
    window was just written; without it, the old stamp still means STALE."""
    rows = _rows(250, oldest_hours=183.0, cached_age_hours=5.0)     # > 4 h refresh TTL
    assert _svc(rows)._load_from_db("AAPL") is None, "never fetched here → stale → fetch"
    assert _svc(rows, own_fetch_ago=60, own_store_ago=60)._load_from_db("AAPL") is not None, (
        "our own stored window a minute ago is the freshness proof"
    )
    assert _svc(
        rows, own_fetch_ago=60, own_store_ago=_OWN_FETCH_TTL + 60,
    )._load_from_db("AAPL") is None, (
        "an expired stamp falls back to max(cached_at), which is stale"
    )


def test_the_fetch_memo_alone_never_makes_a_stale_set_fresh():
    """The FETCH memo is stamped on page 0, BEFORE the fire-and-forget persist. A lost
    write, or a second request that reads the table before the write lands, sees exactly
    this state: fetched, not stored. Trusting the fetch memo there served the OLD rows as
    fresh for 4 h and cached a confident "Last 24h: 0 articles" (review F1, 2026-12-21)."""
    rows = _rows(250, oldest_hours=183.0, cached_age_hours=5.0)
    assert _svc(rows, own_fetch_ago=60)._load_from_db("AAPL") is None, (
        "fetched but not stored must stay STALE — the rows are not the fetched window"
    )


def test_the_stored_stamp_is_bounded_and_ordered_by_recency():
    from app.services.sentiment_service import _OWN_FETCH_MAX_ENTRIES as CAP

    svc = _svc([])
    svc._note_own_store("ETHUSD")
    for i in range(CAP - 200):
        svc._note_own_store(f"T{i}")
    svc._note_own_store("ethusd")                       # re-stored → moves to the end
    for i in range(400):
        svc._note_own_store(f"U{i}")
    assert len(svc.__dict__["_own_stored_at"]) <= CAP
    assert svc._stored_own_window("ETHUSD"), "the re-stored ticker was evicted"
    assert not svc._stored_own_window("T0"), "the oldest was evicted"
    assert not _svc([])._stored_own_window("AAPL"), "an __new__-built double reads False"


# ── the sentiment writer never re-stamps `cached_at` on an existing row ──────


class _UpsertDB:
    """`ticker_news_cache` with PostgREST upsert semantics: `ignore_duplicates=True` is
    DO NOTHING on a conflict; a merge is DO UPDATE of exactly the columns sent. A new row
    takes the column default `cached_at = now()`. Reads return the stored rows."""

    def __init__(self, rows=None):
        self.rows = {(r["ticker"], r["external_id"]): dict(r) for r in (rows or [])}
        self.upserts = []          # (payload, ignore_duplicates)

    def table(self, _name):
        return _UpsertTable(self)


class _UpsertTable:
    def __init__(self, db):
        self.db = db
        self._op = None

    def upsert(self, payload, on_conflict=None, ignore_duplicates=False, **_k):
        self.db.upserts.append(([dict(r) for r in payload], ignore_duplicates))
        for r in payload:
            key = (r["ticker"], r["external_id"])
            if key in self.db.rows:
                if not ignore_duplicates:
                    self.db.rows[key].update(r)
            else:
                self.db.rows[key] = {"cached_at": NOW.isoformat(), **r}
        return self

    def __getattr__(self, _name):          # select / eq / gte / order: read everything
        return lambda *a, **k: self

    def execute(self):
        return SimpleNamespace(data=[dict(r) for r in self.db.rows.values()])


def _raw_article(i, *, hours_ago):
    return {
        "url": f"https://x.test/{i}", "title": f"Story {i}", "text": "",
        "publishedDate": (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%d %H:%M:%S"),
        "symbol": "JOBY",
    }


def test_the_merge_rows_carry_no_cached_at_only_the_create_only_prepass_does():
    db = _UpsertDB()
    svc = SentimentService.__new__(SentimentService)
    svc.supabase = db
    svc._persist_articles("JOBY", [_raw_article(0, hours_ago=30), _raw_article(1, hours_ago=50)])
    [(prepass, prepass_ignore), (merge, merge_ignore)] = db.upserts
    assert prepass_ignore is True and merge_ignore is False, "the pass order moved"
    assert all("cached_at" in r for r in prepass), "a new row is stamped on its first write"
    assert all("cached_at" not in r for r in merge), (
        "the merge re-stamps cached_at on rows that already exist — the sweeper reads "
        "that as a brand-new arrival"
    )


def test_a_sentiment_persist_does_not_move_an_existing_rows_arrival():
    """The consumer that broke: `_newest_arrival` = max(published_at, cached_at). A
    sentiment refresh of a week-old story must leave its arrival where it was."""
    from app.services.updates_insight_sweeper import _newest_arrival

    from app.utils.market_hours import to_utc_instant

    raw = _raw_article(0, hours_ago=30)
    # The instant the writer itself stores (FMP's wall clock is New York time).
    published = to_utc_instant(raw["publishedDate"])
    first_cached = (published + timedelta(minutes=20)).isoformat()
    existing = {
        "ticker": "JOBY", "external_id": raw["url"], "headline": raw["title"],
        "published_at": published.isoformat(), "cached_at": first_cached,
    }
    db = _UpsertDB([existing])
    svc = SentimentService.__new__(SentimentService)
    svc.supabase = db
    before = _newest_arrival([dict(existing)])
    svc._persist_articles("JOBY", [raw])
    stored = db.rows[("JOBY", raw["url"])]
    assert stored["cached_at"] == first_cached
    assert _newest_arrival([stored]) == before


class _CountingFMP:
    def __init__(self, articles):
        self.articles = articles
        self.calls = 0

    async def get_stock_news(self, **_k):
        self.calls += 1
        return list(self.articles)


@pytest.mark.asyncio
async def test_a_second_read_inside_the_memo_window_does_not_refetch():
    """The refetch loop the memo prevents. A thin ticker: its rows were first cached 5 h
    ago (stale), our refetch brings back the SAME stories, and — since the merge no longer
    re-stamps `cached_at` — max(cached_at) stays 5 h old. The next read must still be a
    DB HIT, because we pulled the window ourselves a moment ago."""
    raws = [_raw_article(i, hours_ago=24 * (i + 1)) for i in range(10)]      # 1-10 days old
    from app.services.news_cache_service import article_external_id
    stored = [
        {
            "ticker": "JOBY", "external_id": article_external_id(r, i),
            "headline": r["title"], "summary": "", "sentiment": None,
            "sentiment_confidence": None, "source_name": "x",
            "published_at": (NOW - timedelta(hours=24 * (i + 1))).isoformat(),
            "cached_at": (NOW - timedelta(hours=5)).isoformat(),
        }
        for i, r in enumerate(raws)
    ]
    db = _UpsertDB(stored)
    fmp = _CountingFMP(raws)
    svc = SentimentService.__new__(SentimentService)
    svc.supabase = db
    svc.fmp = fmp

    first = await svc._get_articles("JOBY")
    assert fmp.calls == 1, "a stale set with no memo is fetched"
    assert len(first) == 10
    # Let the fire-and-forget persist (an executor thread) land.
    import asyncio as _asyncio
    for _ in range(100):
        if len(db.upserts) >= 2:
            break
        await _asyncio.sleep(0.01)
    assert len(db.upserts) == 2, "the persist never ran"
    assert max(r["cached_at"] for r in db.rows.values()) == (NOW - timedelta(hours=5)).isoformat(), (
        "anti-vacuity: no row was re-stamped, so only the memo can make the next read a hit"
    )

    assert svc._stored_own_window("JOBY"), "a landed merge marks the window stored"

    second = await svc._get_articles("JOBY")
    assert fmp.calls == 1, "a read inside the memo window refetched"
    assert len(second) == 10


# ── F1 (review 2026-12-21): freshness trusts only a window that was really STORED ──


class _FailingWritesDB(_UpsertDB):
    """Reads work; every upsert raises — a transient Supabase write outage."""

    def table(self, _name):
        return _FailingWritesTable(self)


class _FailingWritesTable(_UpsertTable):
    def upsert(self, payload, on_conflict=None, ignore_duplicates=False, **_k):
        self.db.upserts.append(([dict(r) for r in payload], ignore_duplicates))
        raise RuntimeError("503 Service Unavailable")


def _joby_old_rows(n=2):
    """JOBY's table: `n` older stories, first cached 5 h ago (past the 4 h TTL)."""
    return [
        {
            "ticker": "JOBY", "external_id": f"https://x.test/old{i}",
            "headline": f"old {i}", "summary": "", "sentiment": None,
            "sentiment_confidence": None, "source_name": "x",
            "published_at": (NOW - timedelta(days=3 + i)).isoformat(),
            "cached_at": (NOW - timedelta(hours=5)).isoformat(),
        }
        for i in range(n)
    ]


async def _until(predicate, what):
    import asyncio as _asyncio
    for _ in range(300):
        if predicate():
            return
        await _asyncio.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


def _joby_svc(db, fmp):
    svc = SentimentService.__new__(SentimentService)
    svc.supabase = db
    svc.fmp = fmp
    return svc


@pytest.mark.asyncio
async def test_a_lost_write_refetches_instead_of_serving_the_old_rows_as_fresh(caplog):
    """The confirmed failure: FMP brings 12 new stories, BOTH upserts fail, and the next
    read past the result cache returned the 2 OLD rows as a fresh set (1 FMP call in
    total) — a confident "Last 24h: 0 articles" cached for up to 4 h."""
    db = _FailingWritesDB(_joby_old_rows())
    fmp = _CountingFMP([_raw_article(100 + i, hours_ago=i + 1) for i in range(12)])
    svc = _joby_svc(db, fmp)

    with caplog.at_level("WARNING"):
        first = await svc._get_articles("JOBY")
        assert fmp.calls == 1 and len(first) == 12
        await _until(lambda: len(db.upserts) >= 2, "both persist attempts")
        await _until(lambda: "Article persist failed for JOBY" in caplog.text, "the warning")
    assert "RuntimeError" in caplog.text, "the failure names its type"
    assert svc._fetched_own_window("JOBY"), "anti-vacuity: the fetch memo IS armed"
    assert not svc._stored_own_window("JOBY"), "a lost write must not mark the window stored"

    second = await svc._get_articles("JOBY")
    assert fmp.calls == 2, "the old rows were served as fresh after a lost write"
    assert len(second) == 12 and not any(a["title"].startswith("old") for a in second)


@pytest.mark.asyncio
async def test_a_reader_that_lands_before_the_write_refetches():
    """The concurrent-reader window: request A has fetched (fetch memo armed) but its
    fire-and-forget persist has not landed; request B reads the table in between. B must
    not take the pre-persist rows as fresh."""
    import threading

    db = _UpsertDB(_joby_old_rows())
    fmp = _CountingFMP([_raw_article(200 + i, hours_ago=i + 1) for i in range(12)])
    svc = _joby_svc(db, fmp)
    gate = threading.Event()
    real_persist = svc._persist_articles

    def _held(ticker, articles):
        gate.wait(5)                      # bounded: a failing test never hangs a thread
        real_persist(ticker, articles)

    svc._persist_articles = _held
    try:
        await svc._get_articles("JOBY")               # A
        assert fmp.calls == 1
        second = await svc._get_articles("JOBY")      # B, before A's write
        assert fmp.calls == 2, "a read before the write took the old rows as fresh"
        assert len(second) == 12
    finally:
        gate.set()
    await _until(lambda: len(db.upserts) >= 4, "both held persists")
    assert svc._stored_own_window("JOBY")


@pytest.mark.asyncio
async def test_a_quiet_feed_marks_the_stored_rows_current_and_a_failed_one_does_not():
    """A MEASURED empty feed: nothing new, so the stored rows are current — the next read
    is a hit, not a refetch every 15 minutes. A FAILED feed never vouches for them."""
    quiet = _joby_svc(_UpsertDB(_joby_old_rows()), _CountingFMP([]))
    got = await quiet._get_articles("JOBY")
    assert len(got) == 2 and quiet.fmp.calls == 1
    assert quiet._stored_own_window("JOBY")
    await quiet._get_articles("JOBY")
    assert quiet.fmp.calls == 1, "a quiet feed refetched on the next read"

    class _OutageFMP(_CountingFMP):
        async def get_stock_news(self, **_k):
            self.calls += 1
            return EmptyAfterFailure("503")

    down = _joby_svc(_UpsertDB(_joby_old_rows()), _OutageFMP([]))
    got = await down._get_articles("JOBY")
    assert len(got) == 2, "the stale rows still serve during the outage"
    assert not down._stored_own_window("JOBY"), "an outage must not mark the rows current"
    await down._get_articles("JOBY")
    assert down.fmp.calls == 2, "the next read must retry the feed"


def test_stale_ok_returns_whatever_exists_even_when_truncated():
    rows = _rows(58, oldest_hours=16.8, cached_age_hours=9.0)
    got = _svc(rows)._load_from_db("ETHUSD", stale_ok=True)
    assert got is not None and len(got) == 58


def test_rows_with_unreadable_dates_do_not_break_the_rule():
    rows = _rows(250, oldest_hours=183.0)
    rows[0]["published_at"] = "garbage"
    rows[1]["published_at"] = None
    assert _svc(rows)._load_from_db("AAPL") is not None


def test_a_set_with_no_readable_dates_at_all_is_a_miss_then_served():
    rows = _rows(60, oldest_hours=3.0)
    for r in rows:
        r["published_at"] = None
    assert _svc(rows)._load_from_db("ETHUSD") is None, "no dates → no proof of coverage"
    assert _svc(rows, own_fetch_ago=60)._load_from_db("ETHUSD") is not None


def test_a_truncated_set_logs_the_oldest_age(caplog):
    with caplog.at_level("INFO"):
        _svc(_rows(58, oldest_hours=16.8))._load_from_db("ETHUSD")
    assert "TRUNCATED" in caplog.text and "16.8" in caplog.text


# ── the windowed, paged fetch ────────────────────────────────────────────────


def _page_rows(n, *, oldest_hours, newest_hours=0.5):
    out = []
    for i in range(n):
        frac = i / (n - 1) if n > 1 else 0.0
        age = newest_hours + (oldest_hours - newest_hours) * frac
        out.append({"title": f"t{i}", "text": "", "url": f"u{i}",
                    "publishedDate": (NOW - timedelta(hours=age)).strftime("%Y-%m-%d %H:%M:%S")})
    return out


class _FMP:
    def __init__(self, pages, *, crypto=True, raise_on_page=None):
        self.pages, self.calls, self.raise_on_page = pages, [], raise_on_page

    async def get_crypto_news(self, ticker=None, limit=10, page=0, from_date=None, to_date=None):
        self.calls.append(("crypto", ticker, limit, page, from_date, to_date))
        return self._serve(page)

    async def get_stock_news(self, ticker=None, limit=10, page=0, from_date=None, to_date=None):
        self.calls.append(("stock", ticker, limit, page, from_date, to_date))
        return self._serve(page)

    def _serve(self, page):
        if self.raise_on_page == page:
            raise RuntimeError("503")
        if page < len(self.pages):
            return self.pages[page]
        return []


def _fetch_svc(fmp):
    # No `_own_fetch_at`: an `__new__`-built double is exactly the shape a dozen existing
    # suites use, and the memo must survive it (see `_own_fetch_map`).
    svc = SentimentService.__new__(SentimentService)
    svc.fmp = fmp
    return svc


@pytest.mark.asyncio
async def test_crypto_is_fetched_with_the_14_day_window_and_the_page_size():
    fmp = _FMP([_page_rows(40, oldest_hours=30)])
    got = await _fetch_svc(fmp)._fetch_news("ETHUSD", is_crypto=True)
    assert len(got) == 40
    kind, ticker, limit, page, frm, to = fmp.calls[0]
    assert (kind, ticker, limit, page) == ("crypto", "ETHUSD", _NEWS_PAGE_SIZE, 0)
    assert frm == (NOW - timedelta(days=14)).strftime("%Y-%m-%d") and to == NOW.strftime("%Y-%m-%d")


@pytest.mark.asyncio
async def test_a_full_first_page_inside_the_window_fetches_page_one():
    fmp = _FMP([_page_rows(250, oldest_hours=6 * 24), _page_rows(51, oldest_hours=7 * 24)])
    got = await _fetch_svc(fmp)._fetch_news("ETHUSD", is_crypto=True)
    assert len(got) == 301
    assert [c[3] for c in fmp.calls] == [0, 1]


@pytest.mark.asyncio
async def test_a_partial_first_page_never_pages():
    fmp = _FMP([_page_rows(249, oldest_hours=6 * 24), _page_rows(10, oldest_hours=8 * 24)])
    got = await _fetch_svc(fmp)._fetch_news("ETHUSD", is_crypto=True)
    assert len(got) == 249 and [c[3] for c in fmp.calls] == [0]


@pytest.mark.asyncio
async def test_a_full_first_page_that_already_reaches_the_window_never_pages():
    fmp = _FMP([_page_rows(250, oldest_hours=15 * 24), _page_rows(250, oldest_hours=20 * 24)])
    got = await _fetch_svc(fmp)._fetch_news("ETHUSD", is_crypto=True)
    assert len(got) == 250 and [c[3] for c in fmp.calls] == [0]


@pytest.mark.asyncio
async def test_never_more_than_the_page_cap():
    fmp = _FMP([_page_rows(250, oldest_hours=2 * 24), _page_rows(250, oldest_hours=4 * 24),
                _page_rows(250, oldest_hours=6 * 24)])
    got = await _fetch_svc(fmp)._fetch_news("ETHUSD", is_crypto=True)
    assert len(got) == 500 and [c[3] for c in fmp.calls] == [0, 1]


@pytest.mark.asyncio
async def test_a_page_one_failure_keeps_page_zero(caplog):
    fmp = _FMP([_page_rows(250, oldest_hours=2 * 24)], raise_on_page=1)
    with caplog.at_level("WARNING"):
        got = await _fetch_svc(fmp)._fetch_news("ETHUSD", is_crypto=True)
    assert len(got) == 250 and not getattr(got, "fetch_failed", False)
    assert "page 1 failed" in caplog.text


@pytest.mark.asyncio
async def test_a_page_one_marker_keeps_page_zero():
    fmp = _FMP([_page_rows(250, oldest_hours=2 * 24), EmptyAfterFailure("503")])
    got = await _fetch_svc(fmp)._fetch_news("ETHUSD", is_crypto=True)
    assert len(got) == 250 and not getattr(got, "fetch_failed", False)


@pytest.mark.asyncio
async def test_a_page_zero_marker_propagates_and_stops():
    fmp = _FMP([EmptyAfterFailure("503"), _page_rows(250, oldest_hours=2 * 24)])
    got = await _fetch_svc(fmp)._fetch_news("ETHUSD", is_crypto=True)
    assert getattr(got, "fetch_failed", False) is True and [c[3] for c in fmp.calls] == [0]


@pytest.mark.asyncio
async def test_a_page_zero_raise_is_the_marker():
    fmp = _FMP([], raise_on_page=0)
    got = await _fetch_svc(fmp)._fetch_news("ETHUSD", is_crypto=True)
    assert getattr(got, "fetch_failed", False) is True


@pytest.mark.asyncio
async def test_an_empty_feed_is_a_plain_empty_list():
    got = await _fetch_svc(_FMP([[]]))._fetch_news("ZZZUSD", is_crypto=True)
    assert got == [] and not getattr(got, "fetch_failed", False)


@pytest.mark.asyncio
async def test_stocks_take_the_same_window_and_paging():
    fmp = _FMP([_page_rows(250, oldest_hours=3 * 24), _page_rows(120, oldest_hours=9 * 24)])
    got = await _fetch_svc(fmp)._fetch_news("AAPL", is_crypto=False)
    assert len(got) == 370
    assert all(c[0] == "stock" and c[2] == _NEWS_PAGE_SIZE and c[4] and c[5] for c in fmp.calls)


# ── the whole chain: the two windows now differ ───────────────────────────────


def test_a_six_day_set_scores_different_24h_and_7d_windows():
    svc = SentimentService.__new__(SentimentService)
    articles = _page_rows(300, oldest_hours=6 * 24)
    _, cur24, _, _, _, _ = svc._compute_news_score(articles, hours=24)
    _, cur7d, _, _, _, _ = svc._compute_news_score(articles, hours=168)
    assert 0 < cur24 < cur7d == 300


# ── source pin: the client forwards the window ───────────────────────────────


def test_get_crypto_news_forwards_from_and_to():
    from app.integrations.fmp import FMPClient

    src = textwrap.dedent(inspect.getsource(FMPClient.get_crypto_news))
    assert 'params["from"] = from_date' in src and 'params["to"] = to_date' in src
    sig = inspect.signature(FMPClient.get_crypto_news)
    assert {"from_date", "to_date"} <= set(sig.parameters)
