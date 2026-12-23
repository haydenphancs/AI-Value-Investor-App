"""Deep news pages reach back into FMP's history (2026-12-21, "JOBY shows a few stories and
won't load more").

Root cause: the cache only ever held FMP's NEWEST page (the cold fetch and the sweeper
refresh both ask for the newest 50), the sweeper refresh windowed even that to 96 h, and
`offset > 0` never asked FMP — so a thin ticker's older rows expired, page 0 kept a handful
of stories, `has_more` went false and the timeline could never load more.

Pinned here, against an in-memory cache and a date-paging fake FMP (no network):
  * the refresh asks for the cold fetch's exact page (no `from_date`) for every non-Market
    scope, through ONE routing table (`news_source`);
  * a short deep page reaches back with `to=<oldest row's ET date>`, steps through a busy
    day, remembers the end, and never spends past `_HISTORY_MAX_CALLS`;
  * reach-back rows never outlive the newest page (a stale "latest" page 0);
  * every failure on a deep page is TYPED (FMP outage, unreadable cache, failed write) —
    never an empty page, which a client reads as the end of the feed;
  * page-0 `has_more`, the schema's ceiling, chip types and the cache-age edge.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.integrations.fmp import EmptyAfterFailure, FMPUnavailableException
from app.services import news_cache_service as ncs
from app.services.news_cache_service import (
    INDEX_NEWS_TICKERS,
    MARKET_SCOPE,
    NewsCacheService,
    NewsPageUnavailable,
    has_no_news_feed,
    news_outage,
    news_source,
)
from app.utils.market_hours import ET, to_utc_instant

NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture(autouse=True)
def _fresh_now():
    """`NOW` (the fakes' and expiries' anchor) is read per test, never only at import: a long
    suite run collects this file up to ~40 min before it runs, and `NOW + 30 min` was then
    already past by the service's real clock (2026-12-22, a 46-min alphabetical run failed
    9 tests here that pass alone)."""
    global NOW
    NOW = datetime.now(timezone.utc).replace(microsecond=0)


# ── In-memory `ticker_news_cache` ────────────────────────────────────────────


class _Result:
    def __init__(self, data):
        self.data = data


class _Not:
    def __init__(self, q):
        self._q = q

    def is_(self, col, value):
        assert value == "null"
        self._q._filters.append(lambda r, c=col: r.get(c) is not None)
        return self._q


class _Query:
    def __init__(self, db):
        self._db = db
        self._filters = []
        self._orders = []
        self._range = None
        self._limit = None
        self._mode = "select"
        self._payload = None
        self._ignore = False

    # select chain
    def select(self, *_a, **_k):
        return self

    def eq(self, col, value):
        self._filters.append(lambda r: r.get(col) == value)
        return self

    def gte(self, col, value):
        self._filters.append(lambda r: (r.get(col) or "") >= value)
        return self

    def lte(self, col, value):
        self._filters.append(lambda r: r.get(col) is not None and r[col] <= value)
        return self

    def gt(self, col, value):
        self._filters.append(lambda r: r.get(col) is not None and r[col] > value)
        return self

    def lt(self, col, value):
        self._filters.append(lambda r: r.get(col) is not None and r[col] < value)
        return self

    def in_(self, col, values):
        values = set(values)
        self._filters.append(lambda r: r.get(col) in values)
        return self

    @property
    def not_(self):
        return _Not(self)

    def order(self, col, desc=False, nullsfirst=None):
        self._orders.append((col, desc))
        return self

    def range(self, a, b):
        self._range = (a, b)
        return self

    def limit(self, n):
        self._limit = n
        return self

    # writes
    def upsert(self, rows, on_conflict=None, ignore_duplicates=False, returning=None):
        self._mode = "upsert"
        self._payload = [dict(r) for r in rows]
        self._ignore = ignore_duplicates
        return self

    def update(self, payload, returning=None):
        self._mode = "update"
        self._payload = dict(payload)
        return self

    def delete(self, returning=None):
        self._mode = "delete"
        return self

    def or_(self, expr):
        """The one `or=(…)` the cleanup sends: `col.is.false|null` and `col.lt.value` terms."""
        terms = []
        for term in expr.split(","):
            col, op, value = term.split(".", 2)
            if op == "is" and value == "false":
                terms.append(lambda r, c=col: r.get(c) is False)
            elif op == "is" and value == "null":
                terms.append(lambda r, c=col: r.get(c) is None)
            elif op == "lt":
                terms.append(lambda r, c=col, v=value: r.get(c) is not None
                             and to_utc_instant(r[c]) < to_utc_instant(v))
            else:
                raise AssertionError(f"unexpected or_ term {term!r}")
        self._filters.append(lambda r: any(t(r) for t in terms))
        return self

    def execute(self):
        db = self._db
        if self._mode == "upsert":
            return db.upsert(self._payload, self._ignore)
        if self._mode == "delete":
            gone = [r for r in db.rows if all(f(r) for f in self._filters)]
            db.rows = [r for r in db.rows if r not in gone]
            db.deletes.append(len(gone))
            return _Result([])
        if self._mode == "update":
            if db.fail_updates > 0 and "expires_at" in self._payload:
                db.fail_updates -= 1
                raise RuntimeError("expiry update failed: 520")
            if db.fail_writes:
                raise RuntimeError("write failed: 500")
            hit = [r for r in db.rows if all(f(r) for f in self._filters)]
            for r in hit:
                r.update(self._payload)
            db.updates.append(dict(self._payload, _rows=len(hit)))
            return _Result([])
        if db.fail_reads > 0:
            db.fail_reads -= 1
            raise RuntimeError("read failed: connection reset")
        rows = [r for r in db.rows if all(f(r) for f in self._filters)]
        for col, desc in reversed(self._orders):
            dated = [r for r in rows if r.get(col) is not None]
            undated = [r for r in rows if r.get(col) is None]
            dated.sort(key=lambda r: r[col], reverse=desc)
            rows = dated + undated            # NULLS LAST, as the service asks
        if self._range is not None:
            a, b = self._range
            rows = rows[a:b + 1]
        if self._limit is not None:
            rows = rows[: self._limit]
        db.reads += 1
        return _Result([dict(r) for r in rows])


class _DB:
    def __init__(self, rows=()):
        self.rows = [dict(r) for r in rows]
        self.fail_reads = 0
        self.fail_writes = False
        self.fail_prepass = 0          # create-only (ignore_duplicates) upserts to refuse
        self.fail_updates = 0          # expires_at-only UPDATEs to refuse
        self.before_merge = None       # hook run just before a merge (non-ignore) upsert
        self.reads = 0
        self.updates = []
        self.deletes = []
        self._next = 1000

    def table(self, name):
        assert name == "ticker_news_cache"
        return _Query(self)

    def upsert(self, payload, ignore):
        if self.fail_writes:
            raise RuntimeError("write failed: 500")
        if ignore and self.fail_prepass > 0:
            self.fail_prepass -= 1
            raise RuntimeError("pre-pass failed: 520")
        if not ignore and self.before_merge is not None:
            hook, self.before_merge = self.before_merge, None
            hook()
        out = []
        for row in payload:
            key = (row["ticker"], row["external_id"])
            have = next((r for r in self.rows if (r["ticker"], r["external_id"]) == key), None)
            if have is None:
                # The column defaults, as Postgres applies them to an omitted column
                # (`expires_at` DEFAULT now() + 6 h).
                new = {"id": f"id-{self._next}", "ai_processed": False, "summary_bullets": "[]",
                       "related_tickers": [], "sentiment": None, "sentiment_confidence": 0,
                       "cached_at": NOW.isoformat(),
                       "expires_at": (datetime.now(timezone.utc) + timedelta(hours=6)).isoformat(),
                       **row}
                self._next += 1
                self.rows.append(new)
                out.append(dict(new))
            elif not ignore:
                have.update(row)
                out.append(dict(have))
        return _Result(out)


# ── A date-paging fake FMP ──────────────────────────────────────────────────


def _wall(at: datetime) -> str:
    """FMP's `publishedDate`: a zone-less New York wall clock."""
    return at.astimezone(ET).strftime("%Y-%m-%d %H:%M:%S")


def _article(sym: str, at: datetime, n: int) -> dict:
    return {"symbol": sym, "publishedDate": _wall(at), "title": f"{sym} story {n}",
            "text": "body", "publisher": "Wire", "url": f"https://n/{sym}/{n}", "image": None}


class _FMP:
    def __init__(self, archive=None, *, fail_history=False):
        self.archive = archive or {}          # symbols string -> [article], any order
        self.calls = []
        self.fail_history = fail_history

    def _serve(self, feed, symbols, limit, to_date, page, from_date=None):
        self.calls.append({"feed": feed, "symbols": symbols, "limit": limit,
                           "to_date": to_date, "page": page, "from_date": from_date})
        if self.fail_history and to_date:
            return EmptyAfterFailure("ReadTimeout: history")
        rows = sorted(self.archive.get(symbols, []), key=lambda a: a["publishedDate"],
                      reverse=True)
        if to_date:
            rows = [a for a in rows if a["publishedDate"][:10] <= to_date]
        if from_date:
            rows = [a for a in rows if a["publishedDate"][:10] >= from_date]
        return rows[page * limit:(page + 1) * limit]

    async def get_stock_news(self, ticker=None, limit=10, from_date=None, to_date=None, page=0):
        return self._serve("stock", ticker, limit, to_date, page, from_date)

    async def get_crypto_news(self, ticker=None, limit=10, page=0, from_date=None, to_date=None):
        return self._serve("crypto", ticker, limit, to_date, page, from_date)


def _svc(db=None, fmp=None):
    svc = object.__new__(NewsCacheService)
    svc.supabase = db if db is not None else _DB()
    svc.fmp = fmp if fmp is not None else _FMP()
    svc._inflight = {}
    svc._enrich_inflight = {}
    return svc


def _thin_archive(sym="JOBY", n=120, step_hours=12):
    """`n` stories, one every `step_hours`, newest an hour ago: a thin ticker."""
    return [_article(sym, NOW - timedelta(hours=1 + i * step_hours), i) for i in range(n)]


def _history_calls(fmp):
    return [c for c in fmp.calls if c["to_date"]]


def _run(coro):
    return asyncio.run(coro)


# ── Routing: one table for every writer ─────────────────────────────────────


@pytest.mark.parametrize("scope,is_crypto,expected", [
    ("JOBY", False, ("stock", "JOBY")),
    ("joby ", False, ("stock", "JOBY")),
    ("BTCUSD", False, ("crypto", "BTCUSD")),
    ("BTCUSD", True, ("crypto", "BTCUSD")),
    ("GCUSD", False, ("stock", "GLD,IAU,GOLD,NEM,AEM")),
    ("^GSPC", False, ("stock", INDEX_NEWS_TICKERS["^GSPC"])),
    ("^VIX", False, ("none", None)),        # no constituent map: no feed, never AAPL
    ("KCUSD", False, ("none", None)),       # withdrawn commodity
    (MARKET_SCOPE, False, ("none", None)),  # the Market blend routes itself
    ("", False, ("none", None)),
    (None, False, ("none", None)),
])
def test_news_source_routes_every_scope_kind(scope, is_crypto, expected):
    assert news_source(scope, is_crypto) == expected


def test_a_scope_with_no_feed_is_never_an_outage():
    failed = {"articles": [], "fetch_failed": True}
    assert has_no_news_feed("^VIX") and has_no_news_feed("KCUSD")
    assert news_outage(failed, "^VIX") is None
    assert news_outage(failed, "KCUSD") is None
    assert isinstance(news_outage(failed, "JOBY"), FMPUnavailableException)
    assert not has_no_news_feed(MARKET_SCOPE)


# ── The refresh asks for the cold fetch's page, whatever its age ────────────


def test_refresh_never_windows_a_ticker_scope_by_date():
    fmp = _FMP({"JOBY": _thin_archive()})
    svc = _svc(fmp=fmp)
    written = _run(svc.refresh_scope_news("JOBY"))
    assert written == 50, "the newest page, whatever its age — not only the last 96 h"
    [call] = fmp.calls
    assert call["from_date"] is None and call["to_date"] is None and call["limit"] == 50


@pytest.mark.parametrize("scope,symbols", [
    ("GCUSD", "GLD,IAU,GOLD,NEM,AEM"),
    ("^GSPC", INDEX_NEWS_TICKERS["^GSPC"]),
])
def test_refresh_routes_commodities_and_indices_like_the_detail_route(scope, symbols):
    fmp = _FMP({symbols: _thin_archive("NEM", 5)})
    svc = _svc(fmp=fmp)
    assert _run(svc.refresh_scope_news(scope)) == 5
    assert [c["symbols"] for c in fmp.calls] == [symbols]
    assert fmp.calls[0]["from_date"] is None


@pytest.mark.parametrize("scope", ["^VIX", "KCUSD"])
def test_refresh_of_a_scope_with_no_feed_spends_no_call(scope):
    fmp = _FMP()
    assert _run(_svc(fmp=fmp).refresh_scope_news(scope)) == 0
    assert fmp.calls == []


def test_the_thin_ticker_keeps_its_older_rows_across_refreshes():
    """The JOBY bug, end to end: the cold fetch caches 50 rows over ~25 days; the refresh
    must re-stamp ALL of them, not just the last 4 days, or page 0 shrinks for good."""
    fmp = _FMP({"JOBY": _thin_archive()})
    db = _DB()
    svc = _svc(db, fmp)
    first = _run(svc.get_ticker_news("JOBY", 50))
    assert len(first["articles"]) == 50
    # Age every row to "about to expire", then refresh.
    soon = (NOW + timedelta(minutes=5)).isoformat()
    for r in db.rows:
        r["expires_at"] = soon
    _run(svc.refresh_scope_news("JOBY"))
    later = (NOW + timedelta(hours=5)).isoformat()
    assert all(r["expires_at"] > later for r in db.rows), "a cached row was left to expire"


# ── Deep pages reach back ───────────────────────────────────────────────────


def test_a_thin_ticker_pages_through_its_whole_history_then_ends():
    fmp = _FMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(_DB(), fmp)

    p0 = _run(svc.get_ticker_news("JOBY", 50))
    assert len(p0["articles"]) == 50 and p0["has_more"] is True and p0["offset"] == 0

    p1 = _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert len(p1["articles"]) == 50 and p1["has_more"] is True and p1["offset"] == 50
    [h] = _history_calls(fmp)
    assert h["limit"] == ncs._HISTORY_PAGE_ROWS and h["page"] == 0

    p2 = _run(svc.get_ticker_news("JOBY", 50, offset=100))
    assert len(p2["articles"]) == 20 and p2["has_more"] is False, "the history ended"

    titles = [a["headline"] for p in (p0, p1, p2) for a in p["articles"]]
    assert titles == [f"JOBY story {i}" for i in range(120)], "gap, duplicate or wrong order"

    calls_before = len(fmp.calls)
    p3 = _run(svc.get_ticker_news("JOBY", 50, offset=120))
    assert p3["articles"] == [] and p3["has_more"] is False
    assert len(fmp.calls) == calls_before, "a remembered end must not ask FMP again"


def test_a_short_cold_page_is_the_whole_history():
    fmp = _FMP({"JOBY": _thin_archive(n=7)})
    svc = _svc(_DB(), fmp)
    p0 = _run(svc.get_ticker_news("JOBY", 50))
    assert len(p0["articles"]) == 7 and p0["has_more"] is False
    # A client asking anyway gets the end with no FMP call.
    out = _run(svc.get_ticker_news("JOBY", 50, offset=7))
    assert out["articles"] == [] and out["has_more"] is False
    assert len(fmp.calls) == 1


def test_a_short_page_zero_hit_invites_one_more_page_until_the_end_is_known():
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=60)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))              # caches the newest 50
    svc._history_end.clear()                           # a restart: the memo is gone
    # Most rows expired: a short page-0 hit.
    for r in db.rows[5:]:
        r["expires_at"] = (NOW - timedelta(minutes=1)).isoformat()
    hit = _run(svc.get_ticker_news("JOBY", 50))
    assert len(hit["articles"]) == 5 and hit["has_more"] is True


def test_reach_back_rows_never_outlive_the_newest_page():
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    earliest = (NOW + timedelta(minutes=30)).isoformat()
    for r in db.rows:
        r["expires_at"] = earliest if r["external_id"].endswith("/0") else r["expires_at"]
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    history = [r for r in db.rows if int(r["external_id"].rsplit("/", 1)[1]) >= 50]
    assert history and all(r["expires_at"] <= earliest for r in history), (
        "a history row outlives a newest-page row: page 0 could become last week's news"
    )


def _busy_day_fixture(newer_count, older_count):
    """One cached row (the anchor, three days ago at noon ET) and an FMP listing holding
    ``newer_count`` stories later that same day, then ``older_count`` from the day before."""
    anchor_day = (NOW - timedelta(days=3)).astimezone(ET).replace(hour=12, minute=0, second=0)
    cache_row = {
        "id": "id-1", "ticker": "AAPL", "external_id": "https://n/AAPL/anchor",
        "headline": "anchor", "summary": "",
        "published_at": anchor_day.astimezone(timezone.utc).isoformat(),
        "expires_at": (NOW + timedelta(hours=5)).isoformat(), "ai_processed": False,
        "summary_bullets": "[]", "related_tickers": ["AAPL"], "sentiment": None,
    }
    same_day_newer = [_article("AAPL", anchor_day + timedelta(seconds=10 + i), 1000 + i)
                      for i in range(newer_count)]
    yesterday = [_article("AAPL", anchor_day - timedelta(days=1, minutes=i), 2000 + i)
                 for i in range(older_count)]
    return anchor_day, cache_row, _FMP({"AAPL": same_day_newer + yesterday})


def test_a_busy_day_reads_on_through_its_listing():
    """200 stories on the anchor's day are newer than the cache's oldest row (the cache
    went stale on an earnings day): pages 0 and 1 hold nothing older, so the reach-back
    reads page 2 of the SAME listing — never a day back, which dropped stories 200+ of
    that day (review 2026-12-21, NEWS-HIST-4) — within the call budget."""
    anchor_day, cache_row, fmp = _busy_day_fixture(200, 30)
    svc = _svc(_DB([cache_row]), fmp)
    out = _run(svc.get_ticker_news("AAPL", 50, offset=1))
    hist = _history_calls(fmp)
    day = anchor_day.date().isoformat()
    assert [(c["to_date"], c["page"]) for c in hist] == [(day, 0), (day, 1), (day, 2)]
    assert len(hist) <= ncs._HISTORY_MAX_CALLS
    assert len(out["articles"]) == 30 and out["has_more"] is False


def test_a_reach_back_resumes_its_listing_on_the_next_request():
    """The budget ran out inside a busy day's listing: the next request continues at the
    page where this one stopped, never re-reading pages 0 and 1."""
    anchor_day, cache_row, fmp = _busy_day_fixture(300, 30)
    svc = _svc(_DB([cache_row]), fmp)
    with pytest.raises(NewsPageUnavailable):
        # Three full pages of newer stories: no page reached yet, no end known — a retry
        # row, never an empty page with has_more (which every client reads as the end).
        _run(svc.get_ticker_news("AAPL", 50, offset=1))
    out = _run(svc.get_ticker_news("AAPL", 50, offset=1))
    day = anchor_day.date().isoformat()
    assert [(c["to_date"], c["page"]) for c in _history_calls(fmp)] == [
        (day, 0), (day, 1), (day, 2), (day, 3),
    ]
    assert len(out["articles"]) == 30 and out["has_more"] is False


def test_past_the_page_cap_the_listing_steps_a_day_back(monkeypatch):
    monkeypatch.setattr(ncs, "_HISTORY_MAX_PAGE", 1)
    anchor_day, cache_row, fmp = _busy_day_fixture(200, 30)
    svc = _svc(_DB([cache_row]), fmp)
    out = _run(svc.get_ticker_news("AAPL", 50, offset=1))
    day = anchor_day.date().isoformat()
    day_before = (anchor_day - timedelta(days=1)).date().isoformat()
    assert [(c["to_date"], c["page"]) for c in _history_calls(fmp)] == [
        (day, 0), (day, 1), (day_before, 0),
    ]
    assert len(out["articles"]) == 30


def test_the_reach_back_never_spends_past_its_budget():
    anchor_day = (NOW - timedelta(days=3)).astimezone(ET).replace(hour=12, minute=0, second=0)
    row = {"id": "id-1", "ticker": "AAPL", "external_id": "x", "headline": "anchor",
           "published_at": anchor_day.astimezone(timezone.utc).isoformat(),
           "expires_at": (NOW + timedelta(hours=5)).isoformat()}
    # The listing holds 300 stories newer than the anchor and nothing older.
    newer = [_article("AAPL", anchor_day + timedelta(seconds=10 + i), i) for i in range(300)]
    fmp = _FMP({"AAPL": newer})
    svc = _svc(_DB([row]), fmp)
    with pytest.raises(NewsPageUnavailable):
        _run(svc.get_ticker_news("AAPL", 50, offset=1))
    assert len(_history_calls(fmp)) == ncs._HISTORY_MAX_CALLS
    assert not svc._history_end, "a spent budget is not the end of the history"
    # The retry resumes the listing, finds it ends, and says so.
    out = _run(svc.get_ticker_news("AAPL", 50, offset=1))
    assert out["articles"] == [] and out["has_more"] is False
    assert len(_history_calls(fmp)) == ncs._HISTORY_MAX_CALLS + 1


def test_concurrent_deep_requests_share_one_reach_back():
    fmp = _FMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(_DB(), fmp)
    _run(svc.get_ticker_news("JOBY", 50))

    async def both():
        return await asyncio.gather(
            svc.get_ticker_news("JOBY", 50, offset=50),
            svc.get_ticker_news("JOBY", 50, offset=50),
        )

    a, b = _run(both())
    assert len(_history_calls(fmp)) == 1
    assert [x["id"] for x in a["articles"]] == [x["id"] for x in b["articles"]]


def test_all_rows_expired_between_pages_refills_then_reaches_back():
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    for r in db.rows:
        r["expires_at"] = (NOW - timedelta(minutes=1)).isoformat()
    svc._history_end.clear()
    out = _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert len(out["articles"]) == 50, "the refill re-anchored the reach-back"
    cold = [c for c in fmp.calls if not c["to_date"]]
    assert len(cold) == 2, "one refill of the newest page, then the history"


def _page_through(svc, scope, limit=50, start=0, max_pages=20):
    """Page like both iOS pagers: the next offset = this offset + rows received; stop on
    an empty page or has_more False. Returns every headline in order."""
    titles, offset = [], start
    for _ in range(max_pages):
        out = _run(svc.get_ticker_news(scope, limit, offset=offset))
        assert not (out["articles"] == [] and out["has_more"]), (
            f"offset {offset}: an empty page with has_more — every client reads it as the end"
        )
        titles += [a["headline"] for a in out["articles"]]
        offset += len(out["articles"])
        if not out["articles"] or not out["has_more"]:
            return titles
    raise AssertionError("paging never ended")


def _expire(db, rows=None):
    for r in (db.rows if rows is None else rows):
        r["expires_at"] = (NOW - timedelta(minutes=1)).isoformat()


def test_a_deep_offset_after_a_full_expiry_is_reached_in_one_request():
    """NEWS-HIST-1 (review 2026-12-21): the reader paged JOBY to offset 150, every row
    expired, and the next page used to come back `[]` with has_more True — read as the
    end of the feed by both iOS pagers. The rounds now repeat inside the call budget."""
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=400)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    _run(svc.get_ticker_news("JOBY", 50, offset=100))
    _expire(db)
    svc._history_end.clear()
    before = len(fmp.calls)
    out = _run(svc.get_ticker_news("JOBY", 50, offset=150))
    assert [a["headline"] for a in out["articles"]] == [f"JOBY story {i}" for i in range(150, 200)]
    assert out["has_more"] is True
    assert len(fmp.calls) - before <= ncs._HISTORY_MAX_CALLS


def test_a_deep_offset_past_the_budget_raises_then_the_retry_reaches_it():
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=400)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    _expire(db)
    with pytest.raises(NewsPageUnavailable):
        # Refill (50) + two history calls (200) cannot reach offset 300: a retry row.
        _run(svc.get_ticker_news("JOBY", 50, offset=300))
    assert not svc._history_end
    out = _run(svc.get_ticker_news("JOBY", 50, offset=300))
    assert [a["headline"] for a in out["articles"]] == [f"JOBY story {i}" for i in range(300, 350)]
    assert out["has_more"] is True


def test_history_rows_expiring_alone_are_reached_again():
    """Only the history rows expired (they carry the earliest page-0 expiry, which a
    refresh then re-stamped on page 0): two rounds reach offset 150 again."""
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=400)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    _run(svc.get_ticker_news("JOBY", 50, offset=100))
    _expire(db, [r for r in db.rows if int(r["external_id"].rsplit("/", 1)[1]) >= 50])
    out = _run(svc.get_ticker_news("JOBY", 50, offset=150))
    assert [a["headline"] for a in out["articles"]] == [f"JOBY story {i}" for i in range(150, 200)]


def test_paging_never_answers_an_empty_page_that_says_more():
    fmp = _FMP({"JOBY": _thin_archive(n=330)})
    svc = _svc(_DB(), fmp)
    titles = _page_through(svc, "JOBY")
    assert titles == [f"JOBY story {i}" for i in range(330)]


class _ColdFailFMP(_FMP):
    """The newest page fails (an outage marker), history pages answer."""

    def _serve(self, feed, symbols, limit, to_date, page, from_date=None):
        if not to_date and getattr(self, "fail_cold", False):
            self.calls.append({"feed": feed, "symbols": symbols, "limit": limit,
                               "to_date": None, "page": page, "from_date": from_date})
            return EmptyAfterFailure("ReadTimeout: newest page")
        return super()._serve(feed, symbols, limit, to_date, page, from_date)


def test_a_failed_refill_inside_the_reach_back_is_an_outage_not_the_end():
    """NEWS-HIST-2: every row expired and the refill's FMP read failed. It RETURNS its
    outage marker; ignoring it answered 200 `[]` has_more False — the end of the feed."""
    db = _DB()
    fmp = _ColdFailFMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    _expire(db)
    svc._history_end.clear()
    fmp.fail_cold = True
    with pytest.raises(FMPUnavailableException):
        _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert not svc._history_end, "an outage must never be remembered as the end"
    assert not _history_calls(fmp), "no history call without an anchor"


def test_a_refill_whose_write_stored_nothing_is_typed():
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    _expire(db)
    db.fail_writes = True
    with pytest.raises(NewsPageUnavailable):
        _run(svc.get_ticker_news("JOBY", 50, offset=50))


def test_a_refill_that_raises_unexpectedly_is_typed():
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    _expire(db)

    async def _boom():
        raise ValueError("malformed row")

    with pytest.raises(NewsPageUnavailable):
        _run(svc._extend_history("JOBY", ("stock", "JOBY"), "JOBY", _boom))


def test_a_refill_with_no_news_at_all_ends_without_a_second_call():
    db = _DB()
    fmp = _FMP({"JOBY": []})
    svc = _svc(db, fmp)
    out = _run(svc.get_ticker_news("JOBY", 50, offset=10))
    assert out["articles"] == [] and out["has_more"] is False
    assert len(fmp.calls) == 1, "one refill, then nothing to anchor on"


def test_stories_sharing_the_anchor_second_past_a_page_cut_are_all_served():
    """NEWS-HIST-3: FMP stamps batches to the same second. Stories #46-#53 share one
    instant and the cold page (newest 50) cuts through them; the reach-back used to keep
    only rows STRICTLY older than the anchor, so #50-#53 were lost for good."""
    archive = _thin_archive(n=120)
    tie = archive[46]["publishedDate"]
    for a in archive[46:54]:
        a["publishedDate"] = tie
    fmp = _FMP({"JOBY": archive})
    svc = _svc(_DB(), fmp)
    titles = _page_through(svc, "JOBY")
    assert sorted(titles) == sorted(f"JOBY story {i}" for i in range(120)), (
        "a story was skipped or served twice"
    )
    assert len(titles) == 120


def test_cached_rows_at_the_anchor_are_never_rewritten():
    """The tie rule must not re-upsert the cached anchor rows (that would re-stamp their
    expiry with the history expiry and count them as progress that never moves)."""
    archive = _thin_archive(n=120)
    tie = archive[46]["publishedDate"]
    for a in archive[46:54]:
        a["publishedDate"] = tie
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    before = {r["external_id"]: r["expires_at"] for r in db.rows}
    writes = []
    real = svc._build_and_cache_rows

    def _spy(cache_key, raw, *a, **k):
        writes.extend(r["url"] for r in raw)
        return real(cache_key, raw, *a, **k)

    svc._build_and_cache_rows = _spy
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert not set(writes) & set(before), "a cached anchor row was written again"
    assert all(db_row["expires_at"] == before[db_row["external_id"]]
               for db_row in db.rows if db_row["external_id"] in before)


def test_undated_rows_never_shift_a_clients_offsets():
    """Contract F3 (review 2026-12-21): an undated row sorted last and moved down each time
    the history grew, so a client — which counts every row it got — skipped that many older
    stories at each boundary. Pagers now serve dated rows only, the cold answer included."""
    archive = _thin_archive(n=120)
    for n in (3, 17):
        archive.append({**_article("JOBY", NOW, 900 + n), "publishedDate": "not a date"})
    fmp = _FMP({"JOBY": archive})
    db = _DB()
    svc = _svc(db, fmp)
    titles = _page_through(svc, "JOBY")
    assert titles == [f"JOBY story {i}" for i in range(120)], "a dated story was skipped"
    assert any(r.get("published_at") is None for r in db.rows), (
        "the fixture must really cache undated rows, or this proves nothing"
    )


def test_a_concurrent_deeper_joiner_judges_its_own_offset():
    """Two scrollers share one reach-back: the deeper one must not answer `[]` with
    has_more just because the leader's batch stopped short of its offset."""
    fmp = _FMP({"JOBY": _thin_archive(n=400)})
    svc = _svc(_DB(), fmp)
    _run(svc.get_ticker_news("JOBY", 50))

    async def both():
        return await asyncio.gather(
            svc.get_ticker_news("JOBY", 50, offset=50),
            svc.get_ticker_news("JOBY", 50, offset=150),
            return_exceptions=True,
        )

    a, b = _run(both())
    assert [x["headline"] for x in a["articles"]] == [f"JOBY story {i}" for i in range(50, 100)]
    if isinstance(b, Exception):
        assert isinstance(b, NewsPageUnavailable)
    else:
        assert [x["headline"] for x in b["articles"]] == [
            f"JOBY story {i}" for i in range(150, 200)
        ]


def test_undated_rows_alone_cannot_anchor_and_trigger_a_refill():
    row = {"id": "u1", "ticker": "JOBY", "external_id": "u1", "headline": "undated",
           "published_at": None, "expires_at": (NOW + timedelta(hours=5)).isoformat()}
    fmp = _FMP({"JOBY": _thin_archive(n=3)})
    svc = _svc(_DB([row]), fmp)
    out = _run(svc.get_ticker_news("JOBY", 50, offset=1))
    assert [c for c in fmp.calls if not c["to_date"]], "refilled the newest page"
    assert out["has_more"] is False


# ── Every deep-page failure is typed ────────────────────────────────────────


def test_a_history_outage_raises_instead_of_ending_the_feed():
    fmp = _FMP({"JOBY": _thin_archive(n=120)}, fail_history=True)
    svc = _svc(_DB(), fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    with pytest.raises(FMPUnavailableException):
        _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert not svc._history_end, "an outage must never be remembered as the end"


def test_an_unreadable_deep_page_raises_news_page_unavailable():
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    db.fail_reads = 2                                   # the read AND its retry fail
    with pytest.raises(NewsPageUnavailable):
        _run(svc.get_ticker_news("JOBY", 50, offset=50))


def test_one_failed_deep_read_is_retried():
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    _run(svc.get_ticker_news("JOBY", 50, offset=50))   # fills the history
    db.fail_reads = 1
    out = _run(svc.get_ticker_news("JOBY", 20, offset=60))
    assert len(out["articles"]) == 20


def test_a_history_write_that_stores_nothing_is_typed():
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    db.fail_writes = True
    with pytest.raises(NewsPageUnavailable):
        _run(svc.get_ticker_news("JOBY", 50, offset=50))


def test_a_scope_with_no_feed_ends_at_once_without_fmp():
    fmp = _FMP()
    svc = _svc(_DB(), fmp)
    out = _run(svc.get_ticker_news("^VIX", 50, offset=50))
    assert out["articles"] == [] and out["has_more"] is False
    cold = _run(svc.get_ticker_news("^VIX", 50))
    assert cold["fetch_failed"] is True and cold["has_more"] is False
    assert news_outage(cold, "^VIX") is None
    assert fmp.calls == []


# ── get_index_news (the theme page and the index route) ─────────────────────


def test_index_news_with_no_symbols_never_asks_fmp_for_aapl():
    fmp = _FMP({None: [_article("AAPL", NOW, 1)]})
    svc = _svc(_DB(), fmp)
    out = _run(svc.get_index_news("THEME_X", 50, news_tickers=""))
    assert fmp.calls == [] and out["articles"] == [] and out["fetch_failed"] is True
    assert out["has_more"] is False


def test_index_news_keeps_its_contract_and_pages():
    syms = INDEX_NEWS_TICKERS["^GSPC"]
    fmp = _FMP({syms: _thin_archive("MSFT", 90)})
    svc = _svc(_DB(), fmp)
    p0 = _run(svc.get_index_news("^gspc", 10, news_tickers=syms))
    assert set(p0) >= {"articles", "ticker", "cached", "cache_age_seconds", "has_more"}
    assert p0["ticker"] == "^GSPC" and len(p0["articles"]) == 10 and p0["has_more"] is True
    assert fmp.calls[0]["limit"] == 50, "the cold page is always the full page"
    p5 = _run(svc.get_index_news("^GSPC", 50, news_tickers=syms, offset=50))
    assert len(p5["articles"]) == 40 and p5["has_more"] is False
    assert all("headline" in a and "related_tickers" in a for a in p5["articles"])


# ── Small edges ─────────────────────────────────────────────────────────────


def test_cache_age_of_an_empty_page_is_none_and_silent(caplog):
    assert NewsCacheService._cache_age_seconds([]) is None
    assert "Cache-age computation failed" not in caplog.text


def test_the_degraded_fallback_reads_the_scopes_own_feed():
    fmp = _FMP({"BTCUSD": [_article("BTCUSD", NOW, 1)]})
    svc = _svc(_DB(), fmp)
    out = _run(svc._fallback_raw_news("BTCUSD", 50, is_crypto=True))
    assert [c["feed"] for c in fmp.calls] == ["crypto"]
    assert len(out["articles"]) == 1 and out["has_more"] is False
    empty = _run(_svc(_DB(), _FMP())._fallback_raw_news("JOBY", 50))
    assert empty["fetch_failed"] is True, "an empty degraded answer cannot vouch for no news"


def test_the_history_end_memo_is_bounded():
    svc = _svc()
    for i in range(ncs._HISTORY_END_MAX_KEYS + 10):
        svc._note_history_end(f"T{i}", NOW)
    assert len(svc._history_end) <= ncs._HISTORY_END_MAX_KEYS


def test_an_aged_out_end_is_forgotten(monkeypatch):
    svc = _svc()
    svc._note_history_end("JOBY", NOW)
    assert svc._history_ended("JOBY", NOW)
    real = ncs.time.monotonic
    monkeypatch.setattr(ncs.time, "monotonic", lambda: real() + ncs._HISTORY_END_TTL_SECONDS + 1)
    assert not svc._history_ended("JOBY", NOW)
    # And an end older than the cache's oldest row no longer holds.
    svc._note_history_end("JOBY", NOW - timedelta(days=2))
    monkeypatch.setattr(ncs.time, "monotonic", real)
    assert not svc._history_ended("JOBY", NOW - timedelta(days=1))


# ── Review #3 (2026-12-21): a tie row back from expiry, and the expiry race ──


def _tie_split_by_a_refresh(db, fmp, archive, svc):
    """Stories #45 (A) and #46 (B) share one second and one cold batch. Four new stories
    arrive, the sweeper refresh renews the newest 50 (down to A, not B), then the tail —
    B included — expires: A is the anchor, B comes back at the anchor instant."""
    _run(svc.get_ticker_news("JOBY", 50))
    for i in range(4):
        archive.append(_article("JOBY", NOW - timedelta(minutes=10 + i), 500 + i))
    _run(svc.refresh_scope_news("JOBY", limit=50))
    renewed = {a["url"] for a in sorted(archive, key=lambda a: a["publishedDate"],
                                         reverse=True)[:50]}
    _expire(db, [r for r in db.rows if r["external_id"] not in renewed])
    svc._history_end.clear()


def _assert_every_story_once(titles, want):
    dup = sorted({t for t in titles if titles.count(t) > 1})
    assert not dup, f"served twice: {dup}"
    assert not (want - set(titles)), f"never served: {sorted(want - set(titles))}"


def test_a_tie_row_back_from_expiry_sorts_after_the_held_anchor_row():
    """Review #3: B kept its original cached_at (== A's), so the uuid decided and put B
    before A — A served twice, B never. B is now re-listed just after A first."""
    archive = _thin_archive(n=120)
    archive[46]["publishedDate"] = archive[45]["publishedDate"]
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _tie_split_by_a_refresh(db, fmp, archive, svc)
    a = next(r for r in db.rows if r["external_id"].endswith("/45"))
    b = next(r for r in db.rows if r["external_id"].endswith("/46"))
    assert a["cached_at"] == b["cached_at"] and b["id"] > a["id"]   # the uuid puts B first
    titles = _page_through(svc, "JOBY")
    _assert_every_story_once(
        titles, {f"JOBY story {i}" for i in range(120)} | {f"JOBY story {500 + i}" for i in range(4)},
    )
    assert b["cached_at"] > a["cached_at"]
    assert b["cached_at"] < datetime.now(timezone.utc).isoformat(), "never a new arrival"
    relists = [u for u in db.updates if "cached_at" in u]
    assert relists and all(u["_rows"] == 1 for u in relists)


def test_a_failed_relist_is_typed_and_writes_nothing():
    archive = _thin_archive(n=120)
    archive[46]["publishedDate"] = archive[45]["publishedDate"]
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _tie_split_by_a_refresh(db, fmp, archive, svc)
    b = next(r for r in db.rows if r["external_id"].endswith("/46"))
    expired_before = b["expires_at"]
    real = svc._relist_anchor_rows

    def boom(*a, **k):
        raise RuntimeError("write failed: 500")

    svc._relist_anchor_rows = boom
    with pytest.raises(NewsPageUnavailable):
        _run(svc._extend_history("JOBY", ("stock", "JOBY"), "JOBY", None))
    assert b["expires_at"] == expired_before, "nothing written past a failed re-list"
    svc._relist_anchor_rows = real


def test_brand_new_tie_rows_keep_their_first_write_stamp():
    """A tie row never cached before needs no re-list: its first write already sorts it
    after the held rows. The UPDATE touches no row then."""
    archive = _thin_archive(n=60)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    anchor_wall = archive[49]["publishedDate"]
    archive.append(dict(_article("JOBY", NOW, 900), publishedDate=anchor_wall))
    svc._history_end.clear()
    _run(svc._extend_history("JOBY", ("stock", "JOBY"), "JOBY", None))
    new = next(r for r in db.rows if r["external_id"].endswith("/900"))
    assert new["published_at"] is not None
    # The re-list (a `cached_at` UPDATE) touches nothing; the revival brings the new rows,
    # created hidden, to the batch's life.
    assert all(u["_rows"] == 0 for u in db.updates if "cached_at" in u)
    assert new["expires_at"] == _expires_of(db, 0)


def _race_first_bounds(svc, db, *, times=1, skip=0):
    """Expire every row between `_fresh_bounds`' two reads, `times` times, after letting
    the first `skip` calls through untouched."""
    real = svc._fresh_bounds
    state = {"left": times, "skip": skip, "raced": 0}
    svc._race_state = state

    def racing(key):
        if state["skip"] > 0:
            state["skip"] -= 1
            return real(key)
        if state["left"] <= 0:
            return real(key)
        state["left"] -= 1
        state["raced"] += 1
        orig = db.table
        n = {"i": 0}

        def table(name):
            q = orig(name)
            ex = q.execute

            def execute():
                n["i"] += 1
                if n["i"] == 2:
                    _expire(db)
                return ex()

            q.execute = execute
            return q

        db.table = table
        try:
            return real(key)
        finally:
            db.table = orig

    svc._fresh_bounds = racing


def test_the_newest_page_expiring_mid_reach_back_never_outlives_it():
    """Review #3: the page expired between the oldest-row read and the expiry read, and
    the history rows were stamped now + 6 h: page 0 then served week-old stories as the
    latest, with no cold fetch. The bounds are re-read and the refill runs instead."""
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    svc._history_end.clear()
    # Call 1 is the deep page's end check (`_cached_oldest`); call 2 is the reach-back's.
    _race_first_bounds(svc, db, skip=1)
    out = _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert svc._race_state["raced"] == 1
    assert [a["headline"] for a in out["articles"]] == [f"JOBY story {i}" for i in range(50, 100)]
    now_iso = datetime.now(timezone.utc).isoformat()
    fresh = [r for r in db.rows if r["expires_at"] >= now_iso]
    newest = {r["expires_at"] for r in fresh if r["external_id"].rsplit("/", 1)[1].isdigit()
              and int(r["external_id"].rsplit("/", 1)[1]) < 50}
    assert newest, "the refill brought the newest page back"
    assert max(r["expires_at"] for r in fresh) <= min(newest), (
        "a history row outlives the newest page"
    )
    page0 = _run(svc.get_ticker_news("JOBY", 50))
    assert page0["articles"][0]["headline"] == "JOBY story 0"


def test_bounds_that_stay_inconsistent_raise_instead_of_inventing_a_life():
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    svc._history_end.clear()
    real = svc._fresh_bounds
    svc._fresh_bounds = lambda key: (real(key)[0], None)
    rows_before = len(db.rows)
    with pytest.raises(NewsPageUnavailable):
        _run(svc._extend_history("JOBY", ("stock", "JOBY"), "JOBY", None))
    assert len(db.rows) == rows_before, "no history row written with an invented expiry"


# ── Review #4 (2026-12-21): a same-second group lives and dies as one; the end is judged
#    by what the cache shows ─────────────────────────────────────────────────────────────


def _expires_of(db, n):
    return next(r for r in db.rows if r["external_id"].endswith(f"/{n}"))["expires_at"]


def _lapse(db, stamp):
    """Time passes `stamp`: every row whose expiry is `stamp` (or earlier) lapses."""
    for r in db.rows:
        if r["expires_at"] <= stamp:
            r["expires_at"] = (NOW - timedelta(minutes=1)).isoformat()


def test_a_refresh_cut_inside_a_same_second_group_renews_the_whole_group():
    """Review #4: the sweeper refresh renewed FMP's newest 50, down to A (#45) and not its
    same-second twin B (#46). B lapsed first; the reader who held B at offset 49 then got
    B again and never A (the re-list put B after A), or — with B first by uuid — the
    reader who held A got A twice. The refresh now renews B with A."""
    archive = _thin_archive(n=120)
    archive[46]["publishedDate"] = archive[45]["publishedDate"]
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    cold_expiry = _expires_of(db, 49)
    for i in range(4):
        archive.append(_article("JOBY", NOW - timedelta(minutes=10 + i), 500 + i))
    _run(svc.refresh_scope_news("JOBY", limit=50))
    assert _expires_of(db, 46) == _expires_of(db, 45) > cold_expiry
    a = next(r for r in db.rows if r["external_id"].endswith("/45"))
    b = next(r for r in db.rows if r["external_id"].endswith("/46"))
    assert a["cached_at"] == b["cached_at"] and b["id"] > a["id"]      # the uuid: B first
    first = _run(svc.get_ticker_news("JOBY", 50))
    titles = [x["headline"] for x in first["articles"]]
    assert titles[-1] == "JOBY story 46"                                # the reader holds B
    _lapse(db, cold_expiry)                                             # the cold batch lapses
    svc._history_end.clear()
    titles += _page_through(svc, "JOBY", start=len(titles))
    _assert_every_story_once(
        titles, {f"JOBY story {i}" for i in range(120)} | {f"JOBY story {500 + i}" for i in range(4)},
    )


def test_a_newest_page_write_renews_live_newer_rows_and_never_revives_expired_ones():
    archive = _thin_archive(n=60)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    short = (NOW + timedelta(minutes=30)).isoformat()
    gone = (NOW - timedelta(minutes=5)).isoformat()
    at = (NOW - timedelta(hours=2)).isoformat()
    db.rows.append({"ticker": "JOBY", "external_id": "https://other/live", "id": "id-9001",
                    "published_at": at, "expires_at": short, "cached_at": NOW.isoformat(),
                    "headline": "live elsewhere"})
    db.rows.append({"ticker": "JOBY", "external_id": "https://other/expired", "id": "id-9002",
                    "published_at": at, "expires_at": gone, "cached_at": NOW.isoformat(),
                    "headline": "expired elsewhere"})
    _run(svc.refresh_scope_news("JOBY", limit=50))
    renewed = _expires_of(db, 0)
    assert next(r for r in db.rows if r["id"] == "id-9001")["expires_at"] == renewed
    assert next(r for r in db.rows if r["id"] == "id-9002")["expires_at"] == gone


def test_a_history_write_extends_no_other_rows_life():
    archive = _thin_archive(n=120)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    before = {r["external_id"]: r["expires_at"] for r in db.rows}
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    for r in db.rows:
        if r["external_id"] in before:
            assert r["expires_at"] == before[r["external_id"]]
    history = [r for r in db.rows if r["external_id"] not in before]
    assert history and {r["expires_at"] for r in history} == {min(before.values())}


def test_the_sentiment_writer_renews_the_group_at_its_oldest_instant():
    from app.services.sentiment_service import SentimentService

    archive = _thin_archive(n=60, step_hours=4)
    archive[31]["publishedDate"] = archive[30]["publishedDate"]
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    old = _expires_of(db, 31)
    short = (NOW + timedelta(minutes=30)).isoformat()
    for r in db.rows:
        r["expires_at"] = short
    sent = object.__new__(SentimentService)
    sent.supabase = db
    sent._persist_articles("JOBY", archive[:31])        # down to #30, not its twin #31
    assert _expires_of(db, 31) == _expires_of(db, 30) > short
    assert old  # the twin had a life of its own before


def _slow_history(fmp, db, lapse_at, monkeypatch):
    """FMP's history answer arrives after the newest page has lapsed: the rows expire
    and the service's clock passes their expiry."""
    serve = fmp._serve
    late = datetime.fromisoformat(lapse_at) + timedelta(seconds=1)

    def slow(feed, symbols, limit, to_date, page, from_date=None):
        out = serve(feed, symbols, limit, to_date, page, from_date)
        if to_date:
            _lapse(db, lapse_at)
            monkeypatch.setattr(ncs, "_utc_now", lambda: late)
        return out

    fmp._serve = slow


def test_the_newest_page_lapsing_during_the_fmp_call_is_a_retry_never_the_end(monkeypatch):
    """Review #4: the round-3 expiry check ran before the FMP call; the page lapsed while
    FMP answered, the history rows were written already expired, and a thin ticker's
    short FMP page recorded the end — `[]` with has_more False ended the feed for good."""
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=120)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    svc._history_end.clear()
    _slow_history(fmp, db, _expires_of(db, 0), monkeypatch)
    with pytest.raises(NewsPageUnavailable):
        _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert not svc._history_end, "no end recorded for rows nobody can read"
    assert not [r for r in db.rows if r["external_id"].endswith("/50")], \
        "nothing written with an expiry already past"
    fmp._serve = _FMP._serve.__get__(fmp)
    monkeypatch.setattr(ncs, "_utc_now", lambda: datetime.now(timezone.utc))
    titles = _page_through(svc, "JOBY")
    _assert_every_story_once(titles, {f"JOBY story {i}" for i in range(120)})


def test_rows_lapsing_after_the_step_are_a_retry_never_the_end():
    """The step ended (FMP holds nothing older) but its rows lapsed before the re-read:
    the end is judged by what the cache shows, and an empty cache proves nothing."""
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=70)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    svc._history_end.clear()
    real = svc._extend_history

    async def then_lapse(*a, **k):
        step = await real(*a, **k)
        _expire(db)
        return step

    svc._extend_history = then_lapse
    with pytest.raises(NewsPageUnavailable):
        _run(svc.get_ticker_news("JOBY", 50, offset=50))


def test_a_scope_with_no_dated_story_still_ends_at_once():
    undated = [dict(_article("JOBY", NOW, i), publishedDate="") for i in range(5)]
    db = _DB()
    fmp = _FMP({"JOBY": undated})
    svc = _svc(db, fmp)
    out = _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert out["articles"] == [] and out["has_more"] is False


def test_the_anchor_relist_refuses_the_market_scope():
    svc = _svc()
    with pytest.raises(ValueError):
        svc._relist_anchor_rows(MARKET_SCOPE, ["x"], NOW.isoformat())


def test_the_newest_page_lapsing_during_the_history_write_is_a_retry_never_the_end(monkeypatch):
    """The lapse lands during the write itself: rows already invisible are never
    recorded as the feed's end, and the cursor does not move past them."""
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=70)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    svc._history_end.clear()
    lapse_at = _expires_of(db, 0)
    late = datetime.fromisoformat(lapse_at) + timedelta(seconds=1)
    real = svc._write_rows_off_loop

    async def write_then_lapse(*a, **k):
        out = await real(*a, **k)
        _lapse(db, lapse_at)
        monkeypatch.setattr(ncs, "_utc_now", lambda: late)
        return out

    svc._write_rows_off_loop = write_then_lapse
    with pytest.raises(NewsPageUnavailable):
        _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert not svc._history_end, "no end recorded for rows nobody can read"


def test_an_expired_twin_at_the_cut_is_never_revived_by_a_refresh():
    """Live rows only: an expired same-second twin revived by the renewal would keep its
    old cached_at, and the uuid could put it before the row a reader holds (that row
    served twice, the twin never). It stays expired; the reach-back re-lists it after."""
    archive = _thin_archive(n=120)
    archive[46]["publishedDate"] = archive[45]["publishedDate"]
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    _expire(db, [r for r in db.rows if r["external_id"].endswith("/46")])
    gone = _expires_of(db, 46)
    for i in range(4):
        archive.append(_article("JOBY", NOW - timedelta(minutes=10 + i), 500 + i))
    _run(svc.refresh_scope_news("JOBY", limit=50))
    assert _expires_of(db, 46) == gone
    assert _expires_of(db, 45) > NOW.isoformat()


def test_the_sentiment_write_never_leaves_a_hole_above_the_rows_it_creates():
    """Review #4 follow-up: the newest page's tail lapsed (cold rows #46-#49), then the
    sentiment card persisted its 14-day window — reviving #46-#49 it fetched and creating
    #50-#83 below them. Had the merge left the expired rows expired, the created rows
    would sit live under a hole every reader skips."""
    from app.services.sentiment_service import SentimentService

    archive = _thin_archive(n=120, step_hours=4)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    cold_expiry = _expires_of(db, 49)
    for i in range(4):
        archive.append(_article("JOBY", NOW - timedelta(minutes=10 + i), 500 + i))
    _run(svc.refresh_scope_news("JOBY", limit=50))
    _lapse(db, cold_expiry)                                   # #46-#49 lapse
    sent = object.__new__(SentimentService)
    sent.supabase = db
    window = [x for x in archive if x["publishedDate"] >= _wall(NOW - timedelta(days=14))]
    sent._persist_articles("JOBY", window)
    svc._history_end.clear()
    titles = _page_through(svc, "JOBY")
    _assert_every_story_once(
        titles, {f"JOBY story {i}" for i in range(120)} | {f"JOBY story {500 + i}" for i in range(4)},
    )


def test_a_same_second_group_split_by_a_refresh_survives_a_sentiment_write():
    """The reviewer's case made real: the refresh's cut fell between #45 and #46 (one
    second), the reader holds the group's first row, then the sentiment card writes. The
    group was renewed together, so it lapses together: every story once."""
    from app.services.sentiment_service import SentimentService

    archive = _thin_archive(n=120, step_hours=4)
    archive[46]["publishedDate"] = archive[45]["publishedDate"]
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    cold_expiry = _expires_of(db, 49)
    for i in range(4):
        archive.append(_article("JOBY", NOW - timedelta(minutes=10 + i), 500 + i))
    _run(svc.refresh_scope_news("JOBY", limit=50))
    first = _run(svc.get_ticker_news("JOBY", 50))
    titles = [x["headline"] for x in first["articles"]]
    _lapse(db, cold_expiry)
    sent = object.__new__(SentimentService)
    sent.supabase = db
    window = [x for x in archive if x["publishedDate"] >= _wall(NOW - timedelta(days=14))]
    sent._persist_articles("JOBY", window)
    svc._history_end.clear()
    titles += _page_through(svc, "JOBY", start=len(titles))
    _assert_every_story_once(
        titles, {f"JOBY story {i}" for i in range(120)} | {f"JOBY story {500 + i}" for i in range(4)},
    )


def test_a_new_sentiment_row_gets_a_life_from_the_create_only_pre_pass():
    from app.services.sentiment_service import SentimentService

    db = _DB()
    sent = object.__new__(SentimentService)
    sent.supabase = db
    sent._persist_articles("JOBY", _thin_archive(n=3, step_hours=4))
    assert len(db.rows) == 3 and all(r["expires_at"] > NOW.isoformat() for r in db.rows)


def test_history_rows_lapsing_after_the_step_never_end_a_feed_that_still_shows_rows():
    """The step reached FMP's end, then its rows lapsed before the page was read: the page
    still shows newer rows, and has_more must not trust the step's word — the end is
    judged by the rows the cache shows (review #4)."""
    db = _DB()
    fmp = _FMP({"JOBY": _thin_archive(n=70)})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    cold = {r["external_id"] for r in db.rows}
    svc._history_end.clear()
    real = svc._extend_history

    async def then_lapse(*a, **k):
        step = await real(*a, **k)
        _expire(db, [r for r in db.rows if r["external_id"] not in cold])
        return step

    svc._extend_history = then_lapse
    out = _run(svc.get_ticker_news("JOBY", 50, offset=40))
    assert [x["headline"] for x in out["articles"]] == [f"JOBY story {i}" for i in range(40, 50)]
    assert out["has_more"] is True
    svc._extend_history = real
    titles = [f"JOBY story {i}" for i in range(50)]
    titles += _page_through(svc, "JOBY", start=50)
    _assert_every_story_once(titles, {f"JOBY story {i}" for i in range(70)})


def test_the_sentiment_renewal_never_revives_a_row_it_did_not_fetch():
    from app.services.sentiment_service import SentimentService

    archive = _thin_archive(n=30, step_hours=4)
    db = _DB()
    sent = object.__new__(SentimentService)
    sent.supabase = db
    at = (NOW - timedelta(hours=2)).isoformat()
    gone = (NOW - timedelta(minutes=5)).isoformat()
    short = (NOW + timedelta(minutes=30)).isoformat()
    db.rows += [
        {"ticker": "JOBY", "external_id": "https://other/expired", "id": "id-9101",
         "published_at": at, "expires_at": gone, "cached_at": NOW.isoformat(), "headline": "x"},
        {"ticker": "JOBY", "external_id": "https://other/live", "id": "id-9102",
         "published_at": at, "expires_at": short, "cached_at": NOW.isoformat(), "headline": "y"},
    ]
    sent._persist_articles("JOBY", archive)
    assert next(r for r in db.rows if r["id"] == "id-9101")["expires_at"] == gone
    assert next(r for r in db.rows if r["id"] == "id-9102")["expires_at"] > short



# ── Review #5 (2026-12-21): a history write never shortens another writer's expiry ──


def _sentiment(db):
    from app.services.sentiment_service import SentimentService

    sent = object.__new__(SentimentService)
    sent.supabase = db
    return sent


def _newest_page_lives_30_minutes(db):
    short = (NOW + timedelta(minutes=30)).isoformat()
    for r in db.rows:
        r["expires_at"] = short
    return short


def _assert_newer_never_expires_first(db):
    def n_of(r):
        return int(r["external_id"].rsplit("/", 1)[1])

    live = sorted(((n_of(r), r["expires_at"]) for r in db.rows), key=lambda x: x[0])
    bad = [(a, ea, b, eb) for (a, ea), (b, eb) in zip(live, live[1:]) if ea < eb]
    assert not bad, f"a newer story expires before an older one: {bad[:2]}"


def test_a_sentiment_write_during_the_history_fmp_call_never_opens_a_hole():
    """Review #5: the reach-back read the newest page's expiry, awaited FMP, and the
    sentiment card persisted its 14-day window meanwhile (now + 6 h, the newest page
    renewed with it). The history merge then re-stamped stories #50-#146 with the stale,
    shorter expiry: when it lapsed, 97 stories vanished from the middle of the feed."""
    archive = _thin_archive(n=400, step_hours=1)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    short = _newest_page_lives_30_minutes(db)
    svc._history_end.clear()
    window = [x for x in archive if x["publishedDate"] >= _wall(NOW - timedelta(days=14))]
    serve, fired = fmp._serve, []

    def racing(feed, symbols, limit, to_date, page, from_date=None):
        out = serve(feed, symbols, limit, to_date, page, from_date)
        if to_date and not fired:
            fired.append(1)
            _sentiment(db)._persist_articles("JOBY", window)
        return out

    fmp._serve = racing
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert fired
    _assert_newer_never_expires_first(db)
    _lapse(db, short)
    svc._history_end.clear()
    _assert_every_story_once(_page_through(svc, "JOBY"),
                             {f"JOBY story {i}" for i in range(len(window))})


def test_a_sentiment_write_between_the_pre_pass_and_the_merge_keeps_its_longer_life():
    archive = _thin_archive(n=400, step_hours=1)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    short = _newest_page_lives_30_minutes(db)
    svc._history_end.clear()
    window = [x for x in archive if x["publishedDate"] >= _wall(NOW - timedelta(days=14))]
    db.before_merge = lambda: _sentiment(db)._persist_articles("JOBY", window)
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert db.before_merge is None, "the hook ran"
    _assert_newer_never_expires_first(db)
    _lapse(db, short)
    svc._history_end.clear()
    _assert_every_story_once(_page_through(svc, "JOBY"),
                             {f"JOBY story {i}" for i in range(len(window))})


def test_a_history_merge_revives_expired_rows_it_fetched_and_shortens_none():
    """An older story already cached but expired comes back with the history's life; a
    story a concurrent writer gave a LATER life between the pre-pass and the merge keeps
    it (the merge carries no expiry, the revival only ever lengthens) — and, review #7, the
    order pass then gives every live row from the batch up that later life, so no NEWER
    row (#60, the newest page) expires before it."""
    archive = _thin_archive(n=120)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    newest = _expires_of(db, 0)
    gone = (NOW - timedelta(hours=1)).isoformat()
    later = (NOW + timedelta(hours=9)).isoformat()
    art = archive[60]
    db.rows.append({"ticker": "JOBY", "external_id": art["url"], "id": "id-8060",
                    "published_at": to_utc_instant(art["publishedDate"]).isoformat(),
                    "expires_at": gone, "cached_at": NOW.isoformat(), "headline": art["title"]})

    def concurrent_writer():
        row = next(r for r in db.rows if r["external_id"].endswith("/61"))
        row["expires_at"] = later

    db.before_merge = concurrent_writer
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert db.before_merge is None, "the hook ran"
    assert _expires_of(db, 61) == later, "a longer life is never shortened"
    assert _expires_of(db, 60) == later, "the expired row it fetched comes back, never below an older one"
    assert _expires_of(db, 0) == later, "the newest page never expires before history"
    assert newest < later
    _assert_newer_never_expires_first(db)


def test_a_failed_history_pre_pass_writes_nothing_with_a_life_of_its_own():
    """Without the create-only pre-pass the merge would create the history rows with the
    column default (now + 6 h): history outliving the newest page. Typed, nothing written."""
    archive = _thin_archive(n=120)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    before = len(db.rows)
    svc._history_end.clear()
    db.fail_prepass = 2
    with pytest.raises(NewsPageUnavailable):
        _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert len(db.rows) == before
    db.fail_prepass = 1                                   # one blip: the retry lands
    out = _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert out["articles"] and out["articles"][0]["headline"] == "JOBY story 50"



@pytest.mark.parametrize("order_pass", ["works", "fails"])
def test_history_rows_a_concurrent_writer_skipped_take_the_current_life_not_the_stale_one(
    monkeypatch, order_pass,
):
    """The sentiment card's relevance filter skips story #70; it renews everything else
    from the newest page down past the history batch. The history write creates #70: with
    the expiry it read BEFORE the FMP call, #70 lapsed first — a hole of one story under
    rows that still lived. It takes the current earliest live expiry instead — on its own,
    without the best-effort order pass (review #7) that would also repair it."""
    if order_pass == "fails":
        real = ncs.retry_idempotent_sync

        def failing(fn, *a, what="", **k):
            if what.startswith("news history order"):
                raise RuntimeError("order read failed: 520")
            return real(fn, *a, what=what, **k)

        monkeypatch.setattr(ncs, "retry_idempotent_sync", failing)
    archive = _thin_archive(n=400, step_hours=1)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    short = _newest_page_lives_30_minutes(db)
    svc._history_end.clear()
    window = [x for x in archive if x["publishedDate"] >= _wall(NOW - timedelta(days=14))
              and not x["url"].endswith("/70")]
    serve, fired = fmp._serve, []

    def racing(feed, symbols, limit, to_date, page, from_date=None):
        out = serve(feed, symbols, limit, to_date, page, from_date)
        if to_date and not fired:
            fired.append(1)
            _sentiment(db)._persist_articles("JOBY", window)
        return out

    fmp._serve = racing
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert fired and _expires_of(db, 70) > short
    _assert_newer_never_expires_first(db)


def test_a_failed_history_revival_is_typed_never_the_end():
    archive = _thin_archive(n=120)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    svc._history_end.clear()
    db.fail_updates = 3                       # the revival's chunk and both of its retries
    with pytest.raises(NewsPageUnavailable):
        _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert not svc._history_end, "no end recorded"



def test_the_anchor_tier_lapsing_during_the_fmp_call_is_a_retry_never_a_hole(monkeypatch):
    """Review #6: two expiry tiers (an earlier history batch B1 on the earlier one, the newest
    page renewed past it). B1 — the anchor's tier — lapses while FMP answers. The re-read
    found the newest page's later expiry, the lapse check passed, and the next batch landed
    live UNDER the expired B1: 98 stories no reader could reach. Now the anchor's lapse is a
    typed retry, the retry re-anchors on the newest page and revives B1."""
    archive = _thin_archive(n=400, step_hours=1)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    page0 = {r["external_id"] for r in db.rows}
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    b1 = [r for r in db.rows if r["external_id"] not in page0]
    assert b1
    short = (NOW + timedelta(minutes=30)).isoformat()
    for r in db.rows:
        r["expires_at"] = (NOW + timedelta(hours=5)).isoformat() if r["external_id"] in page0 else short
    svc._history_end.clear()
    svc._history_cursor.clear()
    held = 50 + len(b1)
    serve, fired = fmp._serve, []
    late = datetime.fromisoformat(short) + timedelta(seconds=1)

    def slow(feed, symbols, limit, to_date, page, from_date=None):
        out = serve(feed, symbols, limit, to_date, page, from_date)
        if to_date and not fired:
            fired.append(1)
            _lapse(db, short)
            monkeypatch.setattr(ncs, "_utc_now", lambda: late)
        return out

    fmp._serve = slow
    with pytest.raises(NewsPageUnavailable):
        _run(svc.get_ticker_news("JOBY", 50, offset=held))
    fmp._serve = serve
    svc._history_end.clear()
    _assert_every_story_once(_page_through(svc, "JOBY"), {f"JOBY story {i}" for i in range(400)})



def _b1_lapsed(keep):
    """Page 0 renewed to +5 h; the first history batch B1 (#50..#147) lapsed; the 2-hourly
    cleanup deleted its un-enriched rows except those `keep(n)` names (kept expired)."""
    archive = _thin_archive(n=400, step_hours=1)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    page0 = {r["external_id"] for r in db.rows}
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    gone = (NOW - timedelta(minutes=1)).isoformat()
    rows = []
    for r in db.rows:
        n = int(r["external_id"].rsplit("/", 1)[1])
        if r["external_id"] in page0:
            r["expires_at"] = (NOW + timedelta(hours=5)).isoformat()
            rows.append(r)
        elif keep(n):
            r["expires_at"] = gone
            rows.append(r)
    db.rows = rows
    svc._history_end.clear()
    svc._history_cursor.clear()
    return svc, db


def test_a_revival_chunk_failing_part_way_leaves_a_newest_prefix_never_a_hole(monkeypatch):
    """Review #6: the pre-pass made the batch's new rows live first, so when a later revival
    chunk failed, kept-but-expired rows (#65, #75, #100 — paid summaries the cleanup keeps)
    sat hidden ABOVE live ones: every reader skipped them. New rows are created hidden now
    and revived newest first, so a failure leaves only a newest prefix visible."""
    from app.utils import supabase_errors

    monkeypatch.setattr(supabase_errors.time, "sleep", lambda s: None)
    svc, db = _b1_lapsed(lambda n: n in (65, 75, 100))
    for r in db.rows:
        if r["external_id"].endswith(("/65", "/75", "/100")):
            r["ai_processed"] = True
    real_update, seen = _Query.update, []

    def update(self, payload, returning=None):
        if "expires_at" in payload:
            seen.append(1)
            if len(seen) == 2:
                self._db.fail_updates = 3            # chunk 2 and both of its retries
        return real_update(self, payload, returning)

    monkeypatch.setattr(_Query, "update", update)
    with pytest.raises(NewsPageUnavailable):
        _run(svc.get_ticker_news("JOBY", 50, offset=50))
    monkeypatch.setattr(_Query, "update", real_update)
    db.fail_updates = 0
    now_iso = datetime.now(timezone.utc).isoformat()
    live = sorted(int(r["external_id"].rsplit("/", 1)[1]) for r in db.rows if r["expires_at"] >= now_iso)
    assert live == list(range(len(live))), f"a hidden row sits above a live one: {live}"
    _assert_every_story_once(_page_through(svc, "JOBY"), {f"JOBY story {i}" for i in range(400)})


def test_rows_the_cleanup_deletes_during_a_history_write_are_created_again(monkeypatch):
    """Review #6: the cleanup (expired, un-enriched rows) ran between the merge and the
    revival: the revival matched nothing, the write said "written", and the deleted stories
    were skipped by every reader — the enriched #100 the cleanup kept was revived BELOW them.
    The last create-only pass re-creates them at E."""
    svc, db = _b1_lapsed(lambda n: 60 <= n <= 69 or n == 100)
    next(r for r in db.rows if r["external_id"].endswith("/100"))["ai_processed"] = True
    real_update, fired = _Query.update, []

    def update(self, payload, returning=None):
        if "expires_at" in payload and not fired:
            fired.append(1)
            now_iso = datetime.now(timezone.utc).isoformat()
            db.rows = [r for r in db.rows
                       if not (r["expires_at"] < now_iso and not r.get("ai_processed"))]
        return real_update(self, payload, returning)

    monkeypatch.setattr(_Query, "update", update)
    out = _run(svc.get_ticker_news("JOBY", 50, offset=50))
    monkeypatch.setattr(_Query, "update", real_update)
    assert fired and out["articles"][0]["headline"] == "JOBY story 50"
    _assert_newer_never_expires_first(db)
    _assert_every_story_once(_page_through(svc, "JOBY"), {f"JOBY story {i}" for i in range(400)})


def test_a_failed_history_merge_leaves_nothing_visible(monkeypatch):
    """The merge failing after the pre-pass: its new rows were created hidden, so nothing
    new is visible above the expired rows it never revived; the retry writes it all."""
    from app.utils import supabase_errors

    monkeypatch.setattr(supabase_errors.time, "sleep", lambda s: None)
    svc, db = _b1_lapsed(lambda n: n in (65, 75, 100))
    real_upsert = _DB.upsert
    calls = []

    def upsert(self, payload, ignore):
        if not ignore:
            calls.append(1)
            raise RuntimeError("merge failed: 520")
        return real_upsert(self, payload, ignore)

    monkeypatch.setattr(_DB, "upsert", upsert)
    with pytest.raises(NewsPageUnavailable):
        _run(svc.get_ticker_news("JOBY", 50, offset=50))
    monkeypatch.setattr(_DB, "upsert", real_upsert)
    assert calls
    now_iso = datetime.now(timezone.utc).isoformat()
    assert sorted(int(r["external_id"].rsplit("/", 1)[1]) for r in db.rows
                  if r["expires_at"] >= now_iso) == list(range(50))
    _assert_every_story_once(_page_through(svc, "JOBY"), {f"JOBY story {i}" for i in range(400)})



# ── Review #7: the cleanup and a concurrent sentiment write during a history write ───


def test_the_cleanup_never_runs_beside_a_history_write():
    """Review #7: the history write's new rows sit EXPIRED between its pre-pass and its
    revival, and its merge carries no expiry. The 2-hourly cleanup landing between the
    pre-pass and the merge deleted them; the merge then INSERTed them with the column's
    6 h default and no ticker chips — history outliving the newest page, a days-old story
    served as the latest once it lapsed. The cleanup now waits for the write."""
    import threading

    archive = _thin_archive(n=400, step_hours=1)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    e = (NOW + timedelta(hours=5)).isoformat()
    for r in db.rows:
        r["expires_at"] = e
    svc._history_end.clear()
    started = {}

    def cleanup_during_the_write():
        t = threading.Thread(target=lambda: _run(svc.cleanup_expired_cache()), daemon=True)
        t.start()
        t.join(0.3)
        started["thread"], started["waited"] = t, t.is_alive()
        started["deleted_meanwhile"] = list(db.deletes)

    db.before_merge = cleanup_during_the_write
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    started["thread"].join(5)
    assert started["waited"] and started["deleted_meanwhile"] == [], "the cleanup ran beside the write"
    assert db.deletes, "the cleanup ran once the write was done"
    assert _expires_of(db, 60) == e, "history takes the newest page's life, never the 6 h default"
    row60 = next(r for r in db.rows if r["external_id"].endswith("/60"))
    assert row60["related_tickers"] == ["JOBY"]
    _assert_newer_never_expires_first(db)
    _lapse(db, e)
    out0 = _run(svc.get_ticker_news("JOBY", 50))
    assert out0["articles"][0]["headline"] == "JOBY story 0", "page 0 is fetched again, never old history"


def test_the_history_write_gate_orders_writers_and_the_cleanup(monkeypatch):
    """The gate's three rules: the cleanup waits for writers in flight; a writer arriving
    while the cleanup waits queues behind it (a busy feed cannot starve the cleanup); and
    neither waits forever — the cleanup skips its cycle, a writer raises the typed retry."""
    import threading
    import time as _time

    gate = ncs._HistoryWriteGate()
    order = []
    writer_in = threading.Event()
    release_writer = threading.Event()

    def writer(name, hold=None):
        with gate.history_write("JOBY"):
            order.append(f"{name} in")
            if hold is not None:
                writer_in.set()
                release_writer.wait(5)
            order.append(f"{name} out")

    def cleaner():
        with gate.cleanup() as clear:
            order.append(f"cleanup {clear}")

    w1 = threading.Thread(target=writer, args=("w1", True))
    w1.start()
    assert writer_in.wait(5)
    c = threading.Thread(target=cleaner)
    c.start()
    _time.sleep(0.1)
    w2 = threading.Thread(target=writer, args=("w2",))
    w2.start()
    _time.sleep(0.1)
    assert order == ["w1 in"], "the cleanup and the late writer both wait for w1"
    release_writer.set()
    for t in (w1, c, w2):
        t.join(5)
    assert order == ["w1 in", "w1 out", "cleanup True", "w2 in", "w2 out"]

    monkeypatch.setattr(ncs._HistoryWriteGate, "CLEANUP_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(ncs._HistoryWriteGate, "WRITER_WAIT_SECONDS", 0.1)
    with gate.history_write("JOBY"):
        with gate.cleanup() as clear:
            assert clear is False, "writers in flight past the wait: the cycle is skipped"
    with gate.cleanup() as clear:
        assert clear is True
        with pytest.raises(NewsPageUnavailable):
            with gate.history_write("JOBY"):
                pass
    with gate.history_write("JOBY"):
        pass                                     # both released: the gate is open again


def test_the_cleanup_skips_its_cycle_while_a_history_write_stays_in_flight(monkeypatch, caplog):
    """The real cleanup through the gate: a writer that holds past the wait leaves the
    expired rows for the next cycle, logged, never deleted beside the write. A skipped cycle
    logs its warning and NO success line (review #8: both were logged, so a stuck writer that
    skipped every cycle still read as a healthy cleanup)."""
    import logging
    import threading

    caplog.set_level(logging.INFO, logger=ncs.logger.name)

    monkeypatch.setattr(ncs._HistoryWriteGate, "CLEANUP_WAIT_SECONDS", 0.1)
    db = _DB([{"ticker": "JOBY", "external_id": "https://n/JOBY/1", "id": "x1",
               "published_at": NOW.isoformat(), "ai_processed": False,
               "expires_at": (NOW - timedelta(hours=1)).isoformat()}])
    svc = _svc(db)
    held, release = threading.Event(), threading.Event()

    def writer():
        with ncs._HISTORY_WRITE_GATE.history_write("JOBY"):
            held.set()
            release.wait(5)

    t = threading.Thread(target=writer)
    t.start()
    assert held.wait(5)
    try:
        _run(svc.cleanup_expired_cache())
        assert db.deletes == [] and len(db.rows) == 1
        skipped = [r.getMessage() for r in caplog.records if r.name == ncs.logger.name]
        assert any("skipped this cycle" in m for m in skipped), skipped
        assert not any("Cleaned up expired news cache entries" in m for m in skipped), (
            "a skipped cleanup cycle also logged success"
        )
    finally:
        release.set()
        t.join(5)
    caplog.clear()
    _run(svc.cleanup_expired_cache())
    assert db.deletes == [1] and db.rows == []
    ran = [r.getMessage() for r in caplog.records if r.name == ncs.logger.name]
    assert any("Cleaned up expired news cache entries" in m for m in ran), ran


def _sentiment_window_without(archive, n):
    return [x for x in archive if x["publishedDate"] >= _wall(NOW - timedelta(days=14))
            and not x["url"].endswith(f"/{n}")]


@pytest.mark.parametrize("when", ["before_merge", "before_revival"])
def test_a_sentiment_write_that_skips_a_hidden_history_row_never_opens_a_hole(monkeypatch, when):
    """Review #7: the history batch's new rows are hidden from the pre-pass to the revival.
    A sentiment write landing then (its relevance filter skipping story #70) renews LIVE
    rows only, so #70 missed it; the revival gave #70 the short life while #69 and #71 got
    the sentiment's 6 h — #70 lapsed alone and a reader paging past offset 100 skipped a
    story. The order pass gives #70 its neighbours' life."""
    archive = _thin_archive(n=400, step_hours=1)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    short = _newest_page_lives_30_minutes(db)
    svc._history_end.clear()
    window = _sentiment_window_without(archive, 70)
    fired = []

    def sentiment():
        fired.append(1)
        _sentiment(db)._persist_articles("JOBY", window)

    if when == "before_merge":
        db.before_merge = sentiment
    else:
        real_update = _Query.update

        def update(self, payload, returning=None):
            if "expires_at" in payload and not fired and set(payload) == {"expires_at"}:
                sentiment()
            return real_update(self, payload, returning)

        monkeypatch.setattr(_Query, "update", update)
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert fired
    _assert_newer_never_expires_first(db)
    assert _expires_of(db, 70) == _expires_of(db, 71) > short
    _lapse(db, short)
    svc._history_end.clear()
    nxt = _run(svc.get_ticker_news("JOBY", 50, offset=100))["articles"]
    assert nxt[0]["headline"] == "JOBY story 100"


def test_the_order_pass_never_revives_an_expired_row_it_did_not_fetch():
    """The order pass is live-only: an expired row inside the batch's range that FMP no
    longer lists (a kept, summarised story) stays hidden — revived, it would land mid-list
    at a place a reader had already counted past."""
    archive = _thin_archive(n=400, step_hours=1)
    db = _DB()
    fmp = _FMP({"JOBY": archive})
    svc = _svc(db, fmp)
    _run(svc.get_ticker_news("JOBY", 50))
    _newest_page_lives_30_minutes(db)
    svc._history_end.clear()
    between = to_utc_instant(archive[60]["publishedDate"]) - timedelta(minutes=30)
    gone = (NOW - timedelta(hours=1)).isoformat()
    db.rows.append({"ticker": "JOBY", "external_id": "https://n/JOBY/ghost", "id": "id-ghost",
                    "published_at": between.isoformat(), "expires_at": gone,
                    "ai_processed": True, "cached_at": NOW.isoformat(), "headline": "ghost"})
    window = _sentiment_window_without(archive, 70)
    db.before_merge = lambda: _sentiment(db)._persist_articles("JOBY", window)
    _run(svc.get_ticker_news("JOBY", 50, offset=50))
    assert db.before_merge is None
    assert _expires_of(db, 70) == _expires_of(db, 71), "the order pass ran"
    ghost = next(r for r in db.rows if r["external_id"].endswith("/ghost"))
    assert ghost["expires_at"] == gone, "an expired row the batch did not fetch came back mid-list"


# ── The gated cleanup is the ONLY thing that deletes cached news (review #8 research) ──
#
# `_HistoryWriteGate` keeps the expired-row cleanup from landing between the steps of a
# history write, and it can only do that for deletes that go through it. Today nothing else
# deletes `ticker_news_cache`: the SQL twin `cleanup_expired_news_cache()` is called by no
# code and pg_cron is not installed (migration 153; no `CREATE EXTENSION pg_cron` in
# schema_snapshot.sql). This pins that across every deployable, so a new script, worker or
# service that deletes the table — or calls the SQL function — fails here and must go
# through the gate (or the owner must accept the hole it opens).

import ast as _ast
import re as _re
from pathlib import Path as _Path

_BACKEND = _Path(__file__).resolve().parents[1]
_DEPLOYABLES = ("app", "scripts", "marketing", "learn_narrator")
_NEWS_TABLE = "ticker_news_cache"
_UNKNOWN = object()  # an expression the scan cannot trace: fail closed
_RAW_DELETE = _re.compile(
    r"(?i)\b(delete\s+from|truncate(\s+table)?)\s+(only\s+)?([\w.\"]+\s*,\s*)*"
    r"(\"?public\"?\.)?\"?ticker_news_cache\b"
)
_CONTAINER_CALLS = frozenset({"frozenset", "set", "tuple", "list", "sorted", "reversed"})
_FUNCS = (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.Lambda)
_SCOPES = _FUNCS + (_ast.ClassDef,)
_MUTATORS = frozenset({"append", "extend", "insert", "add", "update", "setdefault", "__setitem__",
                       "__iadd__", "__ior__"})
_MAX_DEPTH = 16


def _docstring_nodes(tree):
    """The real docstrings (first string statement of a module, class or function)."""
    out = set()
    for node in _ast.walk(tree):
        if isinstance(node, (_ast.Module, _ast.ClassDef, _ast.FunctionDef, _ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], _ast.Expr) and isinstance(body[0].value, _ast.Constant) \
                    and isinstance(body[0].value.value, str):
                out.add(id(body[0].value))
    return out


def _union(parts):
    out = set()
    for part in parts:
        if part is _UNKNOWN:
            return _UNKNOWN
        out |= part
    return out


class _Scope:
    """The bindings one scope (module, class body or function) makes, nested scopes excluded:
    name -> [value node | ("for", iter, index) | ("import", stmt, name) | _UNKNOWN], plus its
    `global` / `nonlocal` names."""

    def __init__(self, node):
        self.names = {}
        self.globals = set()
        self.nonlocals = set()
        if isinstance(node, _FUNCS):
            args = node.args
            for a in args.posonlyargs + args.args + args.kwonlyargs + [a for a in (args.vararg, args.kwarg) if a]:
                self._add(a.arg, _UNKNOWN)
        stack = [node.body] if isinstance(node, _ast.Lambda) else list(node.body)
        while stack:
            n = stack.pop()
            if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
                self._add(n.name, _UNKNOWN)
                continue
            if isinstance(n, _ast.Lambda):
                continue
            if isinstance(n, _ast.Assign):
                for t in n.targets:
                    self._bind(t, n.value)
            elif isinstance(n, _ast.AnnAssign) and n.value is not None:
                self._bind(n.target, n.value)
            elif isinstance(n, _ast.AugAssign):
                self._bind(n.target, None)
            elif isinstance(n, _ast.NamedExpr):
                self._add(n.target.id, _UNKNOWN)
            elif isinstance(n, (_ast.For, _ast.AsyncFor, _ast.comprehension)):
                self._bind_loop(n.target, n.iter)
            elif isinstance(n, (_ast.With, _ast.AsyncWith)):
                for item in n.items:
                    if item.optional_vars is not None:
                        self._bind(item.optional_vars, None)
            elif isinstance(n, _ast.ExceptHandler) and n.name:
                self._add(n.name, _UNKNOWN)
            elif isinstance(n, _ast.Import):
                for alias in n.names:
                    if alias.asname:
                        self._add(alias.asname, ("module", alias.name))
                    else:
                        self._add(alias.name.split(".")[0], _UNKNOWN)
            elif isinstance(n, _ast.ImportFrom):
                for alias in n.names:
                    self._add(alias.asname or alias.name, ("import", n, alias.name))
            elif isinstance(n, _ast.Global):
                self.globals.update(n.names)
            elif isinstance(n, _ast.Nonlocal):
                self.nonlocals.update(n.names)
            elif isinstance(n, (_ast.MatchAs, _ast.MatchStar)) and n.name:
                self._add(n.name, _UNKNOWN)
            elif isinstance(n, _ast.MatchMapping) and n.rest:
                self._add(n.rest, _UNKNOWN)
            stack.extend(_ast.iter_child_nodes(n))

    def _add(self, name, binding):
        self.names.setdefault(name, []).append(binding)

    def _bind(self, target, value):
        if isinstance(target, _ast.Name):
            self._add(target.id, value if value is not None else _UNKNOWN)
        elif isinstance(target, (_ast.Tuple, _ast.List, _ast.Starred)):
            for e in _ast.walk(target):
                if isinstance(e, _ast.Name):
                    self._add(e.id, _UNKNOWN)

    def _bind_loop(self, target, it):
        if isinstance(target, _ast.Name):
            self._add(target.id, ("for", it, None))
        elif isinstance(target, _ast.Tuple) and all(isinstance(e, _ast.Name) for e in target.elts):
            for i, e in enumerate(target.elts):
                self._add(e.id, ("for", it, i))
        else:  # nested, list or starred targets: not traced (review #11)
            self._bind(target, None)


def _mutates(root, matches):
    """True when `root` calls a mutator on, or stores through a subscript of, an expression
    `matches` accepts (`x.append(…)`, `x[k] = …`, `x.update(…)`)."""
    for n in _ast.walk(root):
        if isinstance(n, _ast.Call) and isinstance(n.func, _ast.Attribute) and n.func.attr in _MUTATORS \
                and matches(n.func.value):
            return True
        targets = n.targets if isinstance(n, _ast.Assign) else [n.target] if isinstance(n, _ast.AugAssign) else []
        if any(isinstance(t, _ast.Subscript) and matches(t.value) for t in targets):
            return True
        # `self.BASE += [...]` / `cls.S |= {...}` extends the list in place (review #14).
        if isinstance(n, _ast.AugAssign) and matches(n.target):
            return True
        # `del X` / `del self.X` hands the read to the outer scope or the class — anywhere in the
        # walked body, `except` and `case` included (review #14/#15). (`del T[0]` only removes a
        # table, and a container is read as the union of its elements, never by index.)
        if isinstance(n, _ast.Delete) and any(matches(e) for t in n.targets for e in _del_targets(t)):
            return True
    return False


def _del_targets(target):
    """The names a `del` target removes: `del (a, X)` and `del [a, X]` remove each."""
    if isinstance(target, (_ast.Tuple, _ast.List)):
        for elt in target.elts:
            yield from _del_targets(elt)
    else:
        yield target


def _mutates_body(cls, name):
    """`_mutates` for a bare name over a class BODY only (its methods' bare names are their own)."""
    stack = list(cls.body)
    while stack:
        n = stack.pop()
        if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef, _ast.Lambda)):
            continue
        if _mutates(n, lambda e: isinstance(e, _ast.Name) and e.id == name) and not isinstance(n, _ast.expr):
            return True
        stack.extend(c for c in _ast.iter_child_nodes(n) if isinstance(c, _ast.stmt))
    return False


_FIELD_CLASS_BASES = frozenset({"BaseModel", "NamedTuple", "TypedDict", "BaseSettings"})
#: Decorators that turn annotations into constructor fields (`@dataclass`, attrs' `@define` /
#: `@frozen` / `@mutable`, under any import alias), and the modules spelling them `@attr.s`.
_FIELD_DECORATORS = frozenset({"dataclass", "define", "frozen", "mutable", "attrs"})
_FIELD_DECORATOR_MODULES = frozenset({"dataclasses", "attr", "attrs"})


def _class_level(ann):
    """True for a `ClassVar[...]` / `InitVar[...]` annotation (also `typing.` or a string):
    a class constant, never a constructor field (review #14)."""
    if isinstance(ann, _ast.Constant) and isinstance(ann.value, str):
        return ann.value.split("[")[0].strip().rsplit(".", 1)[-1] in ("ClassVar", "InitVar")
    node = ann.value if isinstance(ann, _ast.Subscript) else ann
    return (node.attr if isinstance(node, _ast.Attribute) else getattr(node, "id", None)) in ("ClassVar", "InitVar")


def _field_annotated(cls, attr):
    """True when the class body annotates `attr` as an instance field (value or not)."""
    return any(isinstance(b, _ast.AnnAssign) and isinstance(b.target, _ast.Name) and b.target.id == attr
               and not _class_level(b.annotation) for b in cls.body)


def _class_statements(body):
    """A class body's statements, through `if` / `try` / `with` / loops (an `if TYPE_CHECKING:`
    annotation is still a declaration), never into a nested function or class (review #18)."""
    for b in body:
        yield b
        if not isinstance(b, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
            for field in ("body", "orelse", "finalbody"):
                yield from _class_statements(getattr(b, field, None) or [])
            for h in getattr(b, "handlers", None) or []:
                yield from _class_statements(h.body)


def _declares(cls, name):
    """True when the class body annotates `name` (`X: str`) or lists it in a literal `__slots__`
    (a tuple / list / set / str, a dict's keys, plain or annotated — review #18)."""
    for b in _class_statements(cls.body):
        target = b.target if isinstance(b, _ast.AnnAssign) else None
        if isinstance(target, _ast.Name) and target.id == name:
            return True
        slot_target = (isinstance(target, _ast.Name) and target.id == "__slots__") or (
            isinstance(b, _ast.Assign) and any(isinstance(t, _ast.Name) and t.id == "__slots__" for t in b.targets))
        if slot_target and getattr(b, "value", None) is not None:
            v = b.value
            slots = (v.elts if isinstance(v, (_ast.Tuple, _ast.List, _ast.Set))
                     else v.keys if isinstance(v, _ast.Dict) else [v])
            if any(isinstance(e, _ast.Constant) and e.value == name for e in slots):
                return True
    return False


def _is_handle(binding):
    """A PostgREST builder handle (`tbl = sb.table("x")`): its `.insert` / `.update` are verbs,
    not container mutations (review #12)."""
    return isinstance(binding, _ast.AST) and _table_in_chain(binding)[0] is not None


def _base_name(base):
    """The class name a base expression names (`Base`, `mod.Base`), else None."""
    if isinstance(base, _ast.Name):
        return base.id
    if isinstance(base, _ast.Attribute):
        return base.attr
    if isinstance(base, _ast.Subscript):  # `Base[T]`
        return _base_name(base.value)
    return None


_COMPS = (_ast.ListComp, _ast.SetComp, _ast.DictComp, _ast.GeneratorExp)


class _Corpus:
    """Every scanned module's bindings, so a table named through `TABLE = "…"`, `self._TABLE`,
    `svc.CACHE_TABLE`, an imported (or relatively imported) constant, a loop over a constant
    tuple / frozenset / dict, a closure's outer local or a handle variable resolves to the
    table it really is (reviews #9-#11: the house style is a module constant). Every binding
    of a name counts — a name bound twice is both tables, a container mutated anywhere in its
    scope is untraceable — and anything it cannot trace is `_UNKNOWN`, which the scan reports
    (fail closed). `self.X` resolves in its own class (then its bases), `mod.X` in its own
    module; only a receiver the scan cannot type falls back to every module or class binding
    of that name (review #11: a global union made unrelated files trip each other). `self.X`
    also counts every corpus subclass's own `X` (a base janitor's delete pointed at another
    table by a subclass), and a name read in a class body resolves in that body first
    (review #12)."""

    def __init__(self, sources):
        self.files = {}      # rel -> (src, tree, parents)
        self.classes = {}    # class name -> [(rel, ClassDef)]
        self._scope_cache = {}
        self._memo = {}
        self.fallback = {}   # attribute name -> [(rel, binding, from_self)]
        self.subclasses = {}  # base class name -> [(rel, ClassDef)]
        self._class_memo = {}
        self._family_memo = {}
        for rel, src in sources:
            tree = _ast.parse(src)
            parents = {}
            for node in _ast.walk(tree):
                for child in _ast.iter_child_nodes(node):
                    parents[id(child)] = node
                if isinstance(node, _ast.ClassDef):
                    self.classes.setdefault(node.name, []).append((rel, node))
            self.files[rel] = (src, tree, parents)
        # Every file's subclasses first: the fallback pass below asks whether a subclass in a
        # LATER file declares a field (review #20).
        for rel, (_, tree, _) in self.files.items():
            for node in (n for n in _ast.walk(tree) if isinstance(n, _ast.ClassDef)):
                for base in node.bases:
                    for name in self._base_names(rel, base):
                        self.subclasses.setdefault(name, []).append((rel, node))
        for rel, (_, tree, _) in self.files.items():
            for name, bindings in self._scope(tree).names.items():
                self.fallback.setdefault(name, []).extend((rel, b, False) for b in bindings)
            for cls in (n for n in _ast.walk(tree) if isinstance(n, _ast.ClassDef)):
                for name, bindings in self._scope(cls).names.items():
                    self.fallback.setdefault(name, []).extend((rel, b, False) for b in bindings)
                for name, value in self._self_assigns(cls):
                    # A class-level default beside `self.X = <param>` makes the class value only a
                    # default — exactly a dataclass field written by hand — so an untraceable
                    # parameter counts for every receiver (review #16), wherever the default
                    # sits: the class, a base, or a subclass (and that subclass's MRO, a mixin
                    # sibling — review #20).
                    self.fallback.setdefault(name, []).append(
                        (rel, value, not self._family_declares(rel, cls, name)))
                # A dataclass / model instance read through ANY receiver (`job.table_name`) holds
                # what its constructor got, not the class default (review #15).
                if self._is_field_class(rel, cls, set()):
                    for b in cls.body:
                        if isinstance(b, _ast.AnnAssign) and isinstance(b.target, _ast.Name) \
                                and not _class_level(b.annotation):
                            self.fallback.setdefault(b.target.id, []).append((rel, _UNKNOWN, False))

    def _base_names(self, rel, base, depth=0):
        """The class names a base expression may name: its spelling, plus what the module binds
        that spelling to — the original of a `from … import X as alias` (review #13), the
        right side of `_Base = Sweeper`, and a renamed re-export a few modules away (review #14)."""
        name = _base_name(base)
        if name is None:
            return set()
        out = {name}
        if isinstance(base, (_ast.Name, _ast.Subscript)) and depth < 4:
            for b in self._scope(self.files[rel][1]).names.get(name, []):
                if isinstance(b, tuple) and b[0] == "import":
                    out.add(b[2])
                    src = self._module_file(rel, b[1])
                    if src is not None and src != rel:
                        out |= self._base_names(src, _ast.Name(id=b[2]), depth + 1)
                elif isinstance(b, (_ast.Name, _ast.Attribute, _ast.Subscript)):
                    out |= self._base_names(rel, b, depth + 1)
        elif isinstance(base, _ast.Attribute) and isinstance(base.value, _ast.Name) and depth < 4:
            # `sweepers.Janitor`: what that module binds `Janitor` to (review #15).
            for b in self._scope(self.files[rel][1]).names.get(base.value.id, []):
                target = None
                if isinstance(b, tuple) and b[0] == "module":
                    target = self._module_file(rel, b[1])
                elif isinstance(b, tuple) and b[0] == "import":
                    target = self._module_file(rel, b[1], submodule=b[2])
                if target is not None and target != rel:
                    out |= self._base_names(target, _ast.Name(id=base.attr), depth + 1)
        return out

    def _scope(self, node):
        got = self._scope_cache.get(id(node))
        if got is None:
            got = self._scope_cache[id(node)] = _Scope(node)
        return got

    @staticmethod
    def _self_assigns(cls):
        """(attr, value) for every `self.X = …` / `cls.X = …` in the class's methods, including
        each element of a tuple / list target (`self.t, self.c = t, c` — review #21); None = a
        value the scan cannot pair (read as _UNKNOWN)."""
        for n in _ast.walk(cls):
            if isinstance(n, (_ast.Assign, _ast.AnnAssign)) and getattr(n, "value", None) is not None:
                for t in (n.targets if isinstance(n, _ast.Assign) else [n.target]):
                    yield from _Corpus._self_targets(t, n.value)
            elif isinstance(n, _ast.AugAssign) and isinstance(n.target, _ast.Attribute) \
                    and isinstance(n.target.value, _ast.Name) and n.target.value.id in ("self", "cls"):
                yield n.target.attr, None

    @staticmethod
    def _self_targets(target, value):
        """(attr, value) for each `self.X` / `cls.X` in one assignment target: a tuple / list
        target pairs element by element with a same-length literal tuple / list value holding no
        `*`, and anything else gives each attribute an unknown value (None)."""
        if isinstance(target, _ast.Attribute) and isinstance(target.value, _ast.Name) \
                and target.value.id in ("self", "cls"):
            yield target.attr, value
        elif isinstance(target, _ast.Starred):
            yield from _Corpus._self_targets(target.value, None)
        elif isinstance(target, (_ast.Tuple, _ast.List)):
            paired = (isinstance(value, (_ast.Tuple, _ast.List)) and len(value.elts) == len(target.elts)
                      and not any(isinstance(e, _ast.Starred) for e in value.elts + target.elts))
            for i, elt in enumerate(target.elts):
                yield from _Corpus._self_targets(elt, value.elts[i] if paired else None)

    def _family_declares(self, rel, cls, name):
        """True when any class of `cls`'s corpus family declares `name` at class level: itself, an
        ancestor, or any subclass of either — a child or grandchild (review #20), a sibling under
        a shared base, a mixin's peer (review #21). Each member is read in its OWN file."""
        key = id(cls)
        if key not in self._family_memo:
            roots, seen, todo = [], set(), [(rel, cls)]
            while todo:
                r, c = todo.pop()
                if id(c) in seen:
                    continue
                seen.add(id(c))
                roots.append((r, c))
                for base in c.bases:
                    for bname in self._base_names(r, base):
                        todo.extend(self.classes.get(bname, []))
            self._family_memo[key] = roots + [m for _, c in roots for m in self._subclasses_of(c)]
        return any(self._class_level_binds(r, c, name, set()) for r, c in self._family_memo[key])

    def _module_file(self, rel, stmt, submodule=None):
        """The scanned file an `ImportFrom` (or `import x.y`) names, or None."""
        if isinstance(stmt, str):
            parts = stmt.split(".")
        elif stmt.level:
            base = _Path(rel).parent
            for _ in range(stmt.level - 1):
                base = base.parent
            parts = list(base.parts) + (stmt.module.split(".") if stmt.module else [])
        else:
            parts = (stmt.module or "").split(".")
        if submodule:
            parts = parts + [submodule]
        for cand in ("/".join(parts) + ".py", "/".join(parts) + "/__init__.py"):
            if cand in self.files:
                return cand
        return None

    def _scopes(self, rel, node):
        """The functions enclosing `node`, innermost first (class bodies are not enclosing
        scopes for a function, as in Python)."""
        _, _, parents = self.files[rel]
        out, cur = [], parents.get(id(node))
        while cur is not None:
            if isinstance(cur, _FUNCS):
                out.append(cur)
            cur = parents.get(id(cur))
        return out

    def _enclosing_class(self, rel, node):
        _, _, parents = self.files[rel]
        cur = parents.get(id(node))
        while cur is not None and not isinstance(cur, _ast.ClassDef):
            cur = parents.get(id(cur))
        return cur

    def _body_class(self, rel, node):
        """(class, crossed a comprehension) when `node` sits in a class BODY (no function or
        lambda between them), else (None, False)."""
        _, _, parents = self.files[rel]
        cur, via_comp = parents.get(id(node)), False
        while cur is not None:
            if isinstance(cur, _FUNCS):
                return None, False
            if isinstance(cur, _COMPS):
                via_comp = True
            if isinstance(cur, _ast.ClassDef):
                return cur, via_comp
            cur = parents.get(id(cur))
        return None, False

    def _class_binding_settled(self, rel, cls, name, at):
        """True when an unconditional top-level statement of the class body binds `name` and
        ends before the class-body statement holding the read `at`."""
        _, _, parents = self.files[rel]
        stmt = at
        while stmt is not None and parents.get(id(stmt)) is not cls:
            stmt = parents.get(id(stmt))
        if stmt is None or not hasattr(stmt, "lineno"):
            return False
        for b in cls.body:
            # `X: str` alone binds nothing (review #14).
            targets = b.targets if isinstance(b, _ast.Assign) else \
                [b.target] if isinstance(b, _ast.AugAssign) or (isinstance(b, _ast.AnnAssign)
                                                               and b.value is not None) else []
            if any(isinstance(t, _ast.Name) and t.id == name for t in targets) \
                    and (b.end_lineno, b.end_col_offset) <= (stmt.lineno, stmt.col_offset):
                return True
        return False

    def _bindings(self, rel, name, at):
        """[(rel, binding)] for `name` as seen at node `at` (None = the module's own)."""
        if at is not None:
            cls, via_comp = self._body_class(rel, at)
            found = self._scope(cls).names.get(name) if cls is not None else None
            if found:
                out = [(rel, b) for b in found]
                if not all(_is_handle(b) for b in found) and (
                        _mutates_body(cls, name)
                        or _mutates(cls, lambda e: isinstance(e, _ast.Attribute) and e.attr == name)):
                    out.append((rel, _UNKNOWN))
                # A comprehension in a class body does not see the class's names (bar its first
                # iterable), and a read before (or beside only a conditional) class binding sees
                # the outer one: count it too (review #13).
                # An outer scope that binds nothing adds nothing (review #14: a class constant
                # bound on every branch of an if / else is its own value, or a NameError).
                if (via_comp or not self._class_binding_settled(rel, cls, name, at)) \
                        and self._outer_binds(rel, name, cls):
                    return out + self._outer_bindings(rel, name, cls)
                return out
            if cls is not None:
                return self._outer_bindings(rel, name, cls)
        return self._outer_bindings(rel, name, at)

    def _outer_binds(self, rel, name, at):
        """True when a function enclosing `at`, or the module (a star import counts), binds `name`."""
        for fn in self._scopes(rel, at):
            scope = self._scope(fn)
            if name in scope.globals:
                break
            if name in scope.nonlocals:
                continue
            if name in scope.names:
                return True
        tree = self.files[rel][1]
        names = self._scope(tree).names
        # A `global X` assignment in a function binds the module name too (review #15).
        return name in names or "*" in names or any(
            isinstance(fn, (_ast.FunctionDef, _ast.AsyncFunctionDef)) and name in self._scope(fn).globals
            for fn in _ast.walk(tree))

    def _outer_bindings(self, rel, name, at):
        for fn in self._scopes(rel, at) if at is not None else ():
            scope = self._scope(fn)
            if name in scope.globals:
                break
            if name in scope.nonlocals:
                continue
            found = scope.names.get(name)
            if found:
                out = list(found)
                rebinding = any(isinstance(inner, (_ast.FunctionDef, _ast.AsyncFunctionDef)) and inner is not fn
                                and name in self._scope(inner).nonlocals and name in self._scope(inner).names
                                for inner in _ast.walk(fn))
                if rebinding or (not all(_is_handle(b) for b in found)
                                 and _mutates(fn, lambda e: isinstance(e, _ast.Name) and e.id == name)):
                    out.append(_UNKNOWN)
                return [(rel, b) for b in out]
        key = ("module", rel, name)
        if key not in self._memo:
            _, tree, _ = self.files[rel]
            found = list(self._scope(tree).names.get(name, []))
            if found:
                global_rebind = any(isinstance(fn, (_ast.FunctionDef, _ast.AsyncFunctionDef))
                                    and name in self._scope(fn).globals and name in self._scope(fn).names
                                    for fn in _ast.walk(tree))
                if global_rebind or (not all(_is_handle(b) for b in found)
                                     and _mutates(tree, lambda e: isinstance(e, _ast.Name) and e.id == name)):
                    found.append(_UNKNOWN)
            self._memo[key] = [(rel, b) for b in found] or [(rel, _UNKNOWN)]
        return self._memo[key]

    def _own_class_bindings(self, rel, cls, attr):
        """`attr` as class `cls` itself binds it: its body, then its methods' `self.X = …`."""
        found = [(rel, b) for b in self._scope(cls).names.get(attr, [])]
        found += [(rel, v if v is not None else _UNKNOWN) for a, v in self._self_assigns(cls) if a == attr]
        # A constructor field's class value is only a default — or there is none (review #13/#14).
        field = self._is_field(rel, cls, attr, set())
        if field and not found:
            return [(rel, _UNKNOWN)]
        if found and (_mutates(cls, lambda e: isinstance(e, _ast.Attribute) and e.attr == attr)
                      or _mutates_body(cls, attr) or field):
            found.append((rel, _UNKNOWN))
        return found

    def _class_level_binds(self, rel, cls, name, seen):
        """True when `cls` or a corpus base declares `name` in its class body: a binding, a bare
        annotation (`table_name: str`) or a `__slots__` entry (review #17) — a declared field."""
        if id(cls) in seen:
            return False
        seen.add(id(cls))
        if self._scope(cls).names.get(name) or _declares(cls, name):
            return True
        return any(self._class_level_binds(brel, bcls, name, seen) for base in cls.bases
                   for bname in self._base_names(rel, base) for brel, bcls in self.classes.get(bname, []))

    def _is_field(self, rel, cls, attr, seen):
        """True when `attr` is a constructor field of `cls`: annotated on it or on a corpus base
        (a subclass re-binding an inherited field without an annotation keeps it a field —
        review #15), in a class whose annotations are fields."""
        if id(cls) in seen:
            return False
        seen.add(id(cls))
        if _field_annotated(cls, attr) and self._is_field_class(rel, cls, set()):
            return True
        return any(self._is_field(brel, bcls, attr, seen) for base in cls.bases
                   for name in self._base_names(rel, base) for brel, bcls in self.classes.get(name, []))

    def _is_field_class(self, rel, cls, seen):
        """True when `cls`'s annotations are constructor fields: a field decorator (any alias),
        or a field-class base anywhere up its corpus MRO (review #14)."""
        if id(cls) in seen:
            return False
        seen.add(id(cls))
        for d in cls.decorator_list:
            d = d.func if isinstance(d, _ast.Call) else d
            if isinstance(d, _ast.Attribute) and isinstance(d.value, _ast.Name) \
                    and d.value.id in _FIELD_DECORATOR_MODULES:
                return True
            if self._base_names(rel, d) & _FIELD_DECORATORS:
                return True
        for base in cls.bases:
            names = self._base_names(rel, base)
            if names & _FIELD_CLASS_BASES:
                return True
            if any(self._is_field_class(brel, bcls, seen) for name in names
                   for brel, bcls in self.classes.get(name, [])):
                return True
        return False

    def _mro_bindings(self, rel, cls, attr, seen):
        """The nearest of `cls` and its corpus bases that binds `attr` (`class X(X)` and base
        cycles stop at `seen`)."""
        if id(cls) in seen:
            return []
        seen.add(id(cls))
        found = self._own_class_bindings(rel, cls, attr)
        if found:
            return found
        for base in cls.bases:
            for name in self._base_names(rel, base):
                for brel, bcls in self.classes.get(name, []):
                    found += self._mro_bindings(brel, bcls, attr, seen)
        return found

    def _subclasses_of(self, cls):
        """Every corpus class deriving from `cls` by name, directly or transitively."""
        out, seen, todo = [], {id(cls)}, [cls.name]
        while todo:
            for srel, sub in self.subclasses.get(todo.pop(), []):
                if id(sub) not in seen:
                    seen.add(id(sub))
                    out.append((srel, sub))
                    todo.append(sub.name)
        return out

    def _class_bindings(self, rel, cls, attr, depth):
        """[(rel, binding)] for `self.attr` read in class `cls`: what `cls` or its nearest
        corpus base binds, plus every corpus subclass's own binding (review #12: the instance
        may be a subclass that points the base's delete elsewhere); [] when none binds it."""
        key = (id(cls), attr)
        if key not in self._class_memo:
            found = self._mro_bindings(rel, cls, attr, set())
            for srel, sub in self._subclasses_of(cls):
                # The subclass's own MRO: a mixin listed before the janitor can set it (review #13).
                found = found + self._mro_bindings(srel, sub, attr, set())
            self._class_memo[key] = found
        return self._class_memo[key]

    def _attr_bindings(self, rel, node, at, depth):
        """[(rel, binding, from_fallback_self)] for an attribute read `recv.X`."""
        recv, attr = node.value, node.attr
        if isinstance(recv, _ast.Name) and recv.id in ("self", "cls"):
            cls = self._enclosing_class(rel, at)
            if cls is not None:
                found = self._class_bindings(rel, cls, attr, depth)
                if found:
                    return [(r, b, False) for r, b in found]
        if isinstance(recv, _ast.Name):
            mods = []
            for r, b in self._bindings(rel, recv.id, at):
                target = None
                if isinstance(b, tuple) and b[0] == "module":
                    target = self._module_file(r, b[1])
                elif isinstance(b, tuple) and b[0] == "import":
                    target = self._module_file(r, b[1], submodule=b[2])
                if target is None:
                    mods = None
                    break
                mods.append(target)
            if mods:
                return [(m, b, False) for m in mods for _, b in self._bindings(m, attr, None)]
        found = self.fallback.get(attr)
        return list(found) if found else [(rel, _UNKNOWN, False)]

    def _binding_strings(self, rel, binding, depth):
        if depth > _MAX_DEPTH or binding is _UNKNOWN:
            return _UNKNOWN
        if isinstance(binding, tuple):
            if binding[0] == "for":
                return self.elements(rel, binding[1], binding[2], binding[1], depth + 1)
            if binding[0] == "import":
                src_rel = self._module_file(rel, binding[1])
                if src_rel is None:
                    return _UNKNOWN
                return _union(self._binding_strings(r, b, depth + 1)
                              for r, b in self._bindings(src_rel, binding[2], None))
            return _UNKNOWN  # a module object
        return self.strings(rel, binding, binding, depth + 1)

    def _iter_binding(self, rel, binding, idx, depth):
        if depth > _MAX_DEPTH or binding is _UNKNOWN:
            return _UNKNOWN
        if isinstance(binding, tuple):
            if binding[0] == "import":
                src_rel = self._module_file(rel, binding[1])
                if src_rel is None:
                    return _UNKNOWN
                return _union(self._iter_binding(r, b, idx, depth + 1)
                              for r, b in self._bindings(src_rel, binding[2], None))
            return _UNKNOWN
        return self.elements(rel, binding, idx, binding, depth + 1)

    def _attr_union(self, rel, node, at, depth, resolve):
        parts = []
        for r, b, from_self in self._attr_bindings(rel, node, at, depth):
            got = resolve(r, b)
            if got is _UNKNOWN and from_self:
                continue  # an untyped receiver: an instance attribute set from a parameter is not it
            parts.append(got)
        return _union(parts) if parts else _UNKNOWN

    def strings(self, rel, node, at=None, depth=0):
        """The strings `node` (used as a table name) can hold, or _UNKNOWN."""
        if depth > _MAX_DEPTH:
            return _UNKNOWN
        at = node if at is None else at
        if isinstance(node, _ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, _ast.IfExp):
            return _union([self.strings(rel, node.body, at, depth + 1),
                           self.strings(rel, node.orelse, at, depth + 1)])
        if isinstance(node, _ast.Name):
            return _union(self._binding_strings(r, b, depth + 1) for r, b in self._bindings(rel, node.id, at))
        if isinstance(node, _ast.Attribute):
            return self._attr_union(rel, node, at, depth,
                                    lambda r, b: self._binding_strings(r, b, depth + 1))
        return _UNKNOWN

    def elements(self, rel, it, idx, at=None, depth=0):
        """The strings a loop over `it` binds: each element (idx None) or each element's
        `idx`-th part (`for table, column in …`)."""
        if depth > _MAX_DEPTH:
            return _UNKNOWN
        at = it if at is None else at
        if isinstance(it, _ast.BinOp) and isinstance(it.op, (_ast.Add, _ast.BitOr)):
            return _union([self.elements(rel, it.left, idx, at, depth + 1),
                           self.elements(rel, it.right, idx, at, depth + 1)])
        if isinstance(it, (_ast.Tuple, _ast.List, _ast.Set)):
            parts = []
            for elt in it.elts:
                if isinstance(elt, _ast.Starred):  # `(*BASE, "extra")`
                    parts.append(self.elements(rel, elt.value, idx, at, depth + 1))
                elif idx is None:
                    parts.append(self.strings(rel, elt, at, depth + 1))
                elif isinstance(elt, (_ast.Tuple, _ast.List)) and len(elt.elts) > idx \
                        and not any(isinstance(e, _ast.Starred) for e in elt.elts):
                    parts.append(self.strings(rel, elt.elts[idx], at, depth + 1))
                else:
                    return _UNKNOWN
            return _union(parts)
        if isinstance(it, _ast.Dict):
            if idx is not None or any(k is None for k in it.keys):
                return _UNKNOWN
            return _union(self.strings(rel, k, at, depth + 1) for k in it.keys)
        if isinstance(it, _ast.Call):
            fn = it.func
            if isinstance(fn, _ast.Name) and fn.id in _CONTAINER_CALLS and len(it.args) == 1 and not it.keywords:
                return self.elements(rel, it.args[0], idx, at, depth + 1)
            if isinstance(fn, _ast.Attribute) and fn.attr in ("items", "keys", "values") and not it.args:
                return self._dict_parts(rel, fn.value, fn.attr, idx, at, depth + 1)
            return _UNKNOWN
        if isinstance(it, (_ast.ListComp, _ast.SetComp, _ast.GeneratorExp)) and len(it.generators) == 1:
            gen, elt = it.generators[0], it.elt
            part = elt
            if idx is not None:
                if not (isinstance(elt, (_ast.Tuple, _ast.List)) and len(elt.elts) > idx):
                    return _UNKNOWN
                part = elt.elts[idx]
            if isinstance(part, _ast.Name):
                if isinstance(gen.target, _ast.Name) and gen.target.id == part.id:
                    return self.elements(rel, gen.iter, None, at, depth + 1)
                if isinstance(gen.target, _ast.Tuple) and all(isinstance(e, _ast.Name) for e in gen.target.elts):
                    for j, e in enumerate(gen.target.elts):
                        if e.id == part.id:
                            return self.elements(rel, gen.iter, j, at, depth + 1)
                if any(isinstance(e, _ast.Name) and e.id == part.id for e in _ast.walk(gen.target)):
                    return _UNKNOWN
            # The element is read INSIDE the comprehension (class-body names are invisible there).
            return self.strings(rel, part, elt, depth + 1)
        if isinstance(it, _ast.Name):
            return _union(self._iter_binding(r, b, idx, depth + 1) for r, b in self._bindings(rel, it.id, at))
        if isinstance(it, _ast.Attribute):
            return self._attr_union(rel, it, at, depth,
                                    lambda r, b: self._iter_binding(r, b, idx, depth + 1))
        return _UNKNOWN

    def _dict_parts(self, rel, node, attr, idx, at, depth):
        """keys / values / items of a dict literal (or a name bound only to dict literals)."""
        if depth > _MAX_DEPTH:
            return _UNKNOWN
        if isinstance(node, _ast.Dict):
            dicts = [(rel, node)]
        elif isinstance(node, _ast.Name):
            dicts = []
            for r, b in self._bindings(rel, node.id, at):
                if isinstance(b, tuple) and b[0] == "import":
                    src_rel = self._module_file(r, b[1])
                    if src_rel is None:
                        return _UNKNOWN
                    dicts.extend(self._bindings(src_rel, b[2], None))
                else:
                    dicts.append((r, b))
        else:
            return _UNKNOWN
        parts = []
        for r, d in dicts:
            if not isinstance(d, _ast.Dict) or any(k is None for k in d.keys):
                return _UNKNOWN
            if attr == "keys" or (attr == "items" and idx == 0):
                parts.extend(self.strings(r, k, d, depth + 1) for k in d.keys)
            elif attr == "values" or (attr == "items" and idx == 1):
                parts.extend(self.strings(r, v, d, depth + 1) for v in d.values)
            else:
                return _UNKNOWN
        return _union(parts)


def _table_in_chain(node):
    """(table argument, chain base): the first `.table(…)` / `.from_(…)` positional argument
    walking down from `node`; else None and the expression the chain starts from."""
    while isinstance(node, (_ast.Call, _ast.Attribute)):
        if (isinstance(node, _ast.Call) and isinstance(node.func, _ast.Attribute)
                and node.func.attr in ("table", "from_") and node.args):
            return node.args[0], None
        if isinstance(node, _ast.Call) and not isinstance(node.func, _ast.Attribute):
            return None, node  # a helper's builder: `_q().delete()`
        node = node.func if isinstance(node, _ast.Call) else node.value
    return None, node


def _is_builder_delete(call):
    """A PostgREST-builder `.delete()`: no positional argument (an HTTP client's
    `client.delete(url)` takes one) and only the builder's own keywords."""
    return (isinstance(call.func, _ast.Attribute) and call.func.attr == "delete" and not call.args
            and all(k.arg in ("count", "returning") for k in call.keywords))


def _delete_tables(corpus, rel, call):
    """The table names a builder `.delete()` may hit, or _UNKNOWN. A handle variable
    (`q = sb.table(…)`, then `q.delete()`) counts EVERY assignment of the handle; a builder
    from a helper, a parameter or an attribute is untraceable (fail closed, review #10)."""
    table, base = _table_in_chain(call.func.value)
    if table is not None:
        return corpus.strings(rel, table, call)
    if not isinstance(base, _ast.Name):
        return _UNKNOWN
    parts = []
    for r, b in corpus._bindings(rel, base.id, call):
        if b is _UNKNOWN or isinstance(b, tuple):
            return _UNKNOWN
        found, _ = _table_in_chain(b)
        if found is None:
            return _UNKNOWN
        parts.append(corpus.strings(r, found, b))
    return _union(parts)


def _news_deleters(sources):
    """(file, line, what) for every builder delete that may hit the news table (`unresolved`
    when the scan cannot name its table), every raw `DELETE FROM` / `TRUNCATE` of it, and
    every string naming the SQL twin (docstrings and comments excluded)."""
    corpus = _Corpus(list(sources))
    hits = []
    for rel, (src, tree, _) in corpus.files.items():
        docs = _docstring_nodes(tree)
        for node in _ast.walk(tree):
            if isinstance(node, _ast.Call) and _is_builder_delete(node):
                names = _delete_tables(corpus, rel, node)
                if names is _UNKNOWN:
                    hits.append((rel, node.lineno, "unresolved"))
                elif _NEWS_TABLE in names:
                    hits.append((rel, node.lineno, "delete"))
            if (isinstance(node, _ast.Constant) and isinstance(node.value, str)
                    and id(node) not in docs):
                if "cleanup_expired_news_cache" in node.value:
                    hits.append((rel, node.lineno, "sql"))
                elif _RAW_DELETE.search(node.value):
                    hits.append((rel, node.lineno, "raw-sql"))
    return hits


def _backend_sources():
    for top in _DEPLOYABLES:
        for path in sorted((_BACKEND / top).rglob("*.py")):
            yield str(path.relative_to(_BACKEND)), path.read_text(encoding="utf-8")


_TWIN_HOUSEKEEPING = _re.compile(
    r"(?is)^(grant|revoke|alter\s+function|comment\s+on\s+function|drop\s+function)\b"
)
_DYNAMIC_DELETE = _re.compile(r"(?is)\bexecute\b[^;]*?\b(delete\s+from|truncate)\b[^;]*?(%I|%s|\|\|)")


def _sql_deleters(texts):
    """(file, what) for a migration that calls the SQL twin anywhere but its own grants (a
    `SELECT`, a `PERFORM` in another function, a cron job), deletes the table itself, or runs
    a dynamic `EXECUTE` delete (review #10)."""
    hits = []
    for rel, sql in texts:
        code = "\n".join(line.split("--", 1)[0] for line in sql.splitlines())
        for m in _re.finditer(r"(?i)cleanup_expired_news_cache", code):
            statement = code[code.rfind(";", 0, m.start()) + 1:m.start()].strip()
            if not _TWIN_HOUSEKEEPING.match(statement):
                hits.append((rel, "calls-twin"))
                break
        if _re.search(r"(?i)cron\.schedule", code) and _re.search(r"(?i)ticker_news_cache", code):
            hits.append((rel, "cron"))
        if _RAW_DELETE.search(code):
            hits.append((rel, "raw-sql"))
        if _DYNAMIC_DELETE.search(code):
            hits.append((rel, "dynamic-delete"))
    return hits


def _gated_news_delete(src, rel="app/services/news_cache_service.py"):
    """True when `cleanup_expired_cache._delete` deletes the news table inside
    `with _HISTORY_WRITE_GATE.cleanup()` — the table named however the service names it
    (a literal or a constant, review #10)."""
    corpus = _Corpus([(rel, src)])
    _, tree, _ = corpus.files[rel]
    cleanup = next((n for n in _ast.walk(tree)
                    if isinstance(n, _ast.AsyncFunctionDef) and n.name == "cleanup_expired_cache"), None)
    inner = next((n for n in _ast.walk(cleanup) if isinstance(n, _ast.FunctionDef) and n.name == "_delete"),
                 None) if cleanup else None
    if inner is None:
        return False
    gated = [w for w in _ast.walk(inner) if isinstance(w, _ast.With)
             and any("_HISTORY_WRITE_GATE.cleanup" in _ast.unparse(i.context_expr) for i in w.items)]
    for w in gated:
        for n in _ast.walk(w):
            if isinstance(n, _ast.Call) and _is_builder_delete(n):
                names = _delete_tables(corpus, rel, n)
                if names is not _UNKNOWN and _NEWS_TABLE in names:
                    return True
    return False


def test_only_the_gated_cleanup_deletes_cached_news():
    hits = _news_deleters(_backend_sources())
    assert [(f, w) for f, _, w in hits] == [("app/services/news_cache_service.py", "delete")], (
        f"cached news may be deleted outside the gated cleanup: {hits}. The gate is process-local: "
        f"a delete must run in the web process under `_HISTORY_WRITE_GATE.cleanup()` (a script or "
        f"worker must not delete the table at all) — a delete between a history write's steps "
        f"re-creates its hidden rows with the column's 6 h default and opens a hole in the deep "
        f"pages. An 'unresolved' hit is a delete whose table this scan cannot trace (a parameter, "
        f"a builder from a helper, a computed value or an unsupported container): bind the table "
        f"to a str constant or a literal tuple"
    )
    migrations = sorted((_BACKEND / "database" / "migrations").glob("*.sql"))
    assert migrations, "no migrations found — this scan has drifted"
    sql_hits = _sql_deleters((m.name, m.read_text(encoding="utf-8")) for m in migrations)
    assert sql_hits == [], (
        f"a migration calls the SQL twin, schedules or performs a delete of cached news outside "
        f"the gate: {sql_hits}"
    )
    # …and that one delete is the gated cleanup's own.
    assert _gated_news_delete((_BACKEND / "app/services/news_cache_service.py").read_text(encoding="utf-8")), (
        "the cleanup's delete no longer runs inside `_HISTORY_WRITE_GATE.cleanup()`"
    )


def test_the_deleter_scan_sees_a_script_delete_and_an_rpc_call():
    """Anti-vacuity: every way around the gate reviews #9 and #10 found is caught, the house
    style first; a delete of another table, a non-builder delete and prose stay quiet."""
    cases = {
        "literal": 'sb.table("ticker_news_cache").delete().lt("expires_at", now).execute()\n',
        "module-constant": 'TABLE = "ticker_news_cache"\ndef f(sb):\n    sb.table(TABLE).delete().execute()\n',
        "class-attribute": ('class S:\n    _TABLE = "ticker_news_cache"\n'
                            '    def f(self):\n        self.supabase.table(self._TABLE).delete().execute()\n'),
        "instance-attribute": ('class S:\n    def __init__(self):\n        self._T = "ticker_news_cache"\n'
                               '    def f(self):\n        self.sb.table(self._T).delete().execute()\n'),
        # Review #21: a tuple target is a self-assign too — paired, starred and unpaired.
        "tuple-self-attribute": ('class Purge:\n    table_name = "price_alerts"\n    def __init__(self, news=False):\n'
                                 '        if news:\n            self.table_name, self.column = "ticker_news_cache", "expires_at"\n'
                                 '    def run(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "tuple-self-starred": ('class Purge:\n    table_name = "price_alerts"\n    def __init__(self, *args):\n'
                               '        self.table_name, *self.rest = args\n'
                               '    def run(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "tuple-self-starred-container": ('class Purge:\n    tables = ("price_alerts",)\n    def __init__(self, *args):\n'
                                         '        self.column, *self.tables = args\n    def run(self, sb):\n'
                                         '        for t in self.tables:\n            sb.table(t).delete().execute()\n'),
        "tuple-self-starred-shift": ('class Purge:\n    table_name = "price_alerts"\n    def __init__(self):\n'
                                     '        *self.prefix, self.table_name = "a", "b", "ticker_news_cache"\n'
                                     '    def run(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        # Review #22: a classmethod repointing the class constant, plain and as a tuple target.
        "classmethod-cls-assign": ('class Janitor:\n    TABLE = "price_alerts"\n    @classmethod\n    def use_news(cls):\n'
                                   '        cls.TABLE = "ticker_news_cache"\n'
                                   '    def sweep(self, sb):\n        sb.table(self.TABLE).delete().execute()\n'),
        "classmethod-cls-tuple": ('class Janitor:\n    TABLE = "price_alerts"\n    @classmethod\n    def use_news(cls):\n'
                                  '        cls.TABLE, cls.COLUMN = "ticker_news_cache", "expires_at"\n'
                                  '    def sweep(self, sb):\n        sb.table(self.TABLE).delete().execute()\n'),
        # Review #23: an annotated, a chained, an index-1 and a nested self target; an augmented
        # class constant read through an untyped receiver (self and cls).
        "annotated-self-attribute": ('class Purge:\n    table_name = "price_alerts"\n    def __init__(self, news=False):\n'
                                     '        if news:\n            self.table_name: str = "ticker_news_cache"\n'
                                     '    def run(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "chained-self-attribute": ('class Purge:\n    table_name = "price_alerts"\n    def __init__(self, news=False):\n'
                                   '        if news:\n            self._a = self.table_name = self._b = "ticker_news_cache"\n'
                                   '    def run(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "tuple-second-self": ('class Purge:\n    table_name = "price_alerts"\n    def __init__(self, news=False):\n'
                              '        if news:\n            self.column, self.table_name = "expires_at", "ticker_news_cache"\n'
                              '    def run(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "tuple-second-list-untyped": ('class Alerts:\n    table_name = "price_alerts"\nclass NewsPurge:\n    def __init__(self):\n'
                                      '        self.column, self.table_name = ["expires_at", "ticker_news_cache"]\n'
                                      'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n'),
        "nested-tuple-self": ('class Purge:\n    table_name = "price_alerts"\n    def __init__(self, news=False):\n'
                              '        if news:\n            (self.table_name, self.column), self.batch = ("ticker_news_cache", "expires_at"), 500\n'
                              '    def run(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "augassign-self-untyped": ('class Retention:\n    TABLES = ["push_send_log"]\n    def include_news(self):\n'
                                   '        self.TABLES += ["ticker_news_cache"]\n'
                                   'def run(sb, job):\n    for t in job.TABLES:\n        sb.table(t).delete().execute()\n'),
        "augassign-cls-untyped": ('class Retention:\n    TABLES = ["push_send_log"]\n    @classmethod\n    def include_news(cls):\n'
                                  '        cls.TABLES += ["ticker_news_cache"]\n'
                                  'def run(sb, job):\n    for t in job.TABLES:\n        sb.table(t).delete().execute()\n'),
        "augassign-str-untyped": ('class NewsPurge:\n    table_name = "ticker_news"\n    def use_cache(self):\n'
                                  '        self.table_name += "_cache"\n'
                                  'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n'),
        # Review #25: an async method and an async classmethod repoint the table; a method defined
        # under a class-body `if`.
        "async-method-self": ('class NewsJanitor:\n    table_name = "price_alerts"\n    async def setup(self, news):\n'
                              '        if news:\n            self.table_name = "ticker_news_cache"\n'
                              '    def run(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "async-classmethod-cls": ('class Janitor:\n    TABLE = "price_alerts"\n    @classmethod\n    async def use_news(cls):\n'
                                  '        cls.TABLE = "ticker_news_cache"\n'
                                  '    def sweep(self, sb):\n        sb.table(self.TABLE).delete().execute()\n'),
        "method-under-class-if": ('import sys\nclass Purge:\n    table_name = "price_alerts"\n    if sys.version_info >= (3, 11):\n'
                                  '        def __init__(self, news=False):\n            if news:\n'
                                  '                self.table_name = "ticker_news_cache"\n'
                                  '    def run(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "list-self-unpaired": ('class Purge:\n    table_name = "price_alerts"\n    def __init__(self, pair):\n'
                               '        [self.table_name, self.column] = pair\n'
                               '    def run(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "from-alias": 'def f(sb):\n    sb.from_("ticker_news_cache").delete().execute()\n',
        "handle-variable": 'def f(sb):\n    q = sb.table("ticker_news_cache")\n    q.delete().execute()\n',
        "module-handle": 'q = sb.table("ticker_news_cache")\nq.delete().execute()\n',
        "handle-reassigned": ('def f(sb):\n    q = sb.table("price_alerts")\n    q.select("*").execute()\n'
                              '    q = sb.table("ticker_news_cache")\n    q.delete().execute()\n'),
        "reassigned-local": ('def f(sb, news):\n    table = "price_alerts"\n    if news:\n'
                             '        table = "ticker_news_cache"\n    sb.table(table).delete().execute()\n'),
        "two-loops-same-var": ('def f(sb):\n    for table in ("a", "b"):\n        sb.table(table).select("*").execute()\n'
                               '    for table in ("ticker_news_cache",):\n        sb.table(table).delete().execute()\n'),
        "loop-over-tables": ('def f(sb):\n    for t in ("push_send_log", "ticker_news_cache"):\n'
                             '        sb.table(t).delete().execute()\n'),
        "loop-pairs": ('def f(sb):\n    for table, col in (("push_send_log", "a"), ("ticker_news_cache", "b")):\n'
                       '        sb.table(table).delete().lt(col, 1).execute()\n'),
        "loop-comprehension": ('T = ("a", "ticker_news_cache")\ndef f(sb):\n'
                               '    for table, col in [(t, "user_id") for t in T] + [("b", "k")]:\n'
                               '        sb.table(table).delete().eq(col, 1).execute()\n'),
        "frozenset-loop": ('T = frozenset({"a", "ticker_news_cache"})\ndef f(sb):\n'
                           '    for t in sorted(T):\n        sb.table(t).delete().execute()\n'),
        "dict-items-loop": ('R = {"ticker_news_cache": "expires_at"}\ndef f(sb):\n'
                            '    for t, c in R.items():\n        sb.table(t).delete().lt(c, 1).execute()\n'),
        "closure-outer-local": ('async def f(sb):\n    table = "ticker_news_cache"\n'
                                '    def _run():\n        return sb.table(table).delete().execute()\n'
                                '    await asyncio.to_thread(_run)\n'),
        "local-import-shadow": ('TABLE = "price_alerts"\ndef f(sb):\n'
                                '    from app.services.news_consts import NEWS as TABLE\n'
                                '    sb.table(TABLE).delete().execute()\n'),
        "helper-builder": 'def f(sb):\n    _q(sb).delete().lt("expires_at", 1).execute()\n',
        "builder-parameter": 'def _purge(q):\n    return q.delete().lt("expires_at", 1).execute()\n',
        "rpc": 'get_supabase().rpc("cleanup_expired_news_cache").execute()\n',
        "raw-delete": 'SQL = "DELETE FROM public.ticker_news_cache WHERE expires_at < now()"\n',
        "long-sql": 'SQL = "' + "x " * 300 + 'select cleanup_expired_news_cache()"\n',
        "unresolved": 'def f(sb, name):\n    sb.table(name).delete().execute()\n',
        # Review #11: a container mutated after its literal, rebindings the first scan missed.
        "local-list-append": ('def f(sb, news):\n    tables = ["push_send_log"]\n    if news:\n'
                              '        tables.append("ticker_news_cache")\n    for t in tables:\n'
                              '        sb.table(t).delete().execute()\n'),
        "module-dict-setitem": ('R = {"push_send_log": "sent_at"}\nR["ticker_news_cache"] = "expires_at"\n'
                                'def f(sb):\n    for t, c in R.items():\n        sb.table(t).delete().lt(c, 1).execute()\n'),
        "module-dict-update": ('R = {"push_send_log": "sent_at"}\ndef setup():\n    R.update({"ticker_news_cache": "x"})\n'
                               'def f(sb):\n    for t, c in R.items():\n        sb.table(t).delete().lt(c, 1).execute()\n'),
        "module-augassign": ('S = (("push_send_log", "a"),)\nS += (("ticker_news_cache", "b"),)\n'
                             'def f(sb):\n    for t, c in S:\n        sb.table(t).delete().lt(c, 1).execute()\n'),
        "module-if-rebind": ('import os\nTABLE = "price_alerts"\nif os.environ.get("NEWS"):\n'
                             '    TABLE = "ticker_news_cache"\ndef f(sb):\n    sb.table(TABLE).delete().execute()\n'),
        "global-rebind": ('import sys\nTABLE = "price_alerts"\ndef main():\n    global TABLE\n'
                          '    TABLE = sys.argv[1]\ndef purge(sb):\n    sb.table(TABLE).delete().execute()\n'),
        "nested-loop-target": ('P = ((1, ("ticker_news_cache", "x")),)\ndef f(sb):\n    table = "a"\n'
                               '    sb.table(table).delete().execute()\n    for i, (table, col) in P:\n'
                               '        sb.table(table).delete().execute()\n'),
        "starred-loop-target": ('def f(sb):\n    for *_, table in (("a", "b", "ticker_news_cache"),):\n'
                                '        sb.table(table).delete().execute()\n'),
        "nonlocal-rebind": ('def f(sb):\n    table = "a"\n    def pick():\n        nonlocal table\n'
                            '        table = "ticker_news_cache"\n    pick()\n    sb.table(table).delete().execute()\n'),
        "match-capture": ('def f(sb, job):\n    table = "a"\n    match job:\n        case {"t": table}:\n'
                          '            pass\n    sb.table(table).delete().execute()\n'),
        "multi-truncate": 'SQL = "TRUNCATE public.ai_insight_cache, public.ticker_news_cache"\n',
        # Review #12: a subclass points a base's delete elsewhere; a class body's own names.
        "subclass-override": ('class Sweeper:\n    table_name = "ai_insight_cache"\n    def sweep(self, sb):\n'
                              '        sb.table(self.table_name).delete().execute()\n'
                              'class NewsSweeper(Sweeper):\n    table_name = "ticker_news_cache"\n'),
        "subclass-init": ('class Sweeper:\n    table_name = "ai_insight_cache"\n    def sweep(self, sb):\n'
                          '        sb.table(self.table_name).delete().execute()\n'
                          'class NewsSweeper(Sweeper):\n    def __init__(self):\n'
                          '        self.table_name = "ticker_news_cache"\n'),
        "classmethod-subclass": ('class Sweeper:\n    TABLE = "ai_insight_cache"\n    @classmethod\n'
                                 '    def sweep(cls, sb):\n        sb.table(cls.TABLE).delete().execute()\n'
                                 'class Mid(Sweeper):\n    pass\nclass NewsSweeper(Mid):\n    TABLE = "ticker_news_cache"\n'),
        "class-body-shadow": ('_TABLE = "push_send_log"\nclass Retention:\n    _TABLE = "ticker_news_cache"\n'
                              '    _TARGETS = ((_TABLE, "expires_at"),)\n    def sweep(self, sb):\n'
                              '        for table, col in self._TARGETS:\n            sb.table(table).delete().lt(col, 1).execute()\n'),
        "class-body-alias": ('TABLE = "push_send_log"\nclass Retention:\n    TABLE = "ticker_news_cache"\n'
                             '    PURGE = TABLE\n    def sweep(self, sb):\n        sb.table(self.PURGE).delete().execute()\n'),
        "class-body-append": ('class R:\n    TABLES = ["push_send_log"]\n    TABLES.append("ticker_news_cache")\n'
                              '    def sweep(self, sb):\n        for t in self.TABLES:\n            sb.table(t).delete().execute()\n'),
        "class-body-derived": ('class R:\n    BASE = ["push_send_log"]\n    BASE.append("ticker_news_cache")\n'
                               '    ALL = tuple(BASE)\n    def sweep(self, sb):\n        for t in self.ALL:\n'
                               '            sb.table(t).delete().execute()\n'),
        # Review #13: Python reads the OUTER name in a class body before the class binds it, in a
        # comprehension element, or beside only a conditional binding; a mixin sets a subclass's table.
        "class-comp-element": ('_TABLE = "ticker_news_cache"\nclass Retention:\n    _TABLE = "push_send_log"\n'
                               '    _COLS = ("a",)\n    _TARGETS = [(_TABLE, c) for c in _COLS]\n    def sweep(self, sb):\n'
                               '        for t, c in self._TARGETS:\n            sb.table(t).delete().lt(c, 1).execute()\n'),
        "class-use-before-bind": ('_TABLE = "ticker_news_cache"\nclass Retention:\n    _TARGETS = ((_TABLE, "s"),)\n'
                                  '    _TABLE = "push_send_log"\n    def sweep(self, sb):\n        for t, c in self._TARGETS:\n'
                                  '            sb.table(t).delete().lt(c, 1).execute()\n'),
        "class-conditional-bind": ('import os\nTABLE = "ticker_news_cache"\nclass R:\n    if os.environ.get("X"):\n'
                                   '        TABLE = "push_send_log"\n    PURGE = TABLE\n    def sweep(self, sb):\n'
                                   '        sb.table(self.PURGE).delete().execute()\n'),
        "class-alias-self-append": ('class R:\n    BASE = ["push_send_log"]\n    TARGETS = BASE\n    def register(self):\n'
                                    '        self.BASE.append("ticker_news_cache")\n    def sweep(self, sb):\n'
                                    '        for t in self.TARGETS:\n            sb.table(t).delete().execute()\n'),
        "mixin-override": ('class Sweeper:\n    table_name = "ai_insight_cache"\n    def sweep(self, sb):\n'
                           '        sb.table(self.table_name).delete().execute()\nclass NewsTable:\n'
                           '    table_name = "ticker_news_cache"\nclass NewsSweeper(NewsTable, Sweeper):\n    pass\n'),
        "generic-base-override": ('from typing import Generic, TypeVar\nRow = TypeVar("Row")\nclass Sweeper(Generic[Row]):\n'
                                  '    table_name = "ai_insight_cache"\n    def sweep(self, sb):\n'
                                  '        sb.table(self.table_name).delete().execute()\n'
                                  'class NewsSweeper(Sweeper[dict]):\n    table_name = "ticker_news_cache"\n'),
        "dataclass-field": ('from dataclasses import dataclass\n@dataclass\nclass Sweeper:\n'
                            '    table_name: str = "ai_insight_cache"\n    def sweep(self, sb):\n'
                            '        sb.table(self.table_name).delete().execute()\n'
                            'def run(sb):\n    Sweeper("ticker_news_cache").sweep(sb)\n'),
        # Review #14: an in-place `+=` through self, a bare annotation before the use, a `del`
        # that hands the read to the base, a field with no default, an intermediate model base,
        # attrs' `@define`, and an aliased `dataclass`.
        "class-alias-self-iadd": ('class R:\n    BASE = ["push_send_log"]\n    TARGETS = BASE\n    def register(self):\n'
                                  '        self.BASE += ["ticker_news_cache"]\n    def sweep(self, sb):\n'
                                  '        for t in self.TARGETS:\n            sb.table(t).delete().execute()\n'),
        "class-set-self-ior": ('class R:\n    S = {"push_send_log"}\n    @classmethod\n    def register(cls):\n'
                               '        cls.S |= {"ticker_news_cache"}\n    def sweep(self, sb):\n'
                               '        for t in self.S:\n            sb.table(t).delete().execute()\n'),
        "class-annotated-use-before-bind": ('_TABLE = "ticker_news_cache"\nclass Retention:\n    _TABLE: str\n'
                                            '    _TARGETS = ((_TABLE, "s"),)\n    _TABLE = "push_send_log"\n'
                                            '    def sweep(self, sb):\n        for t, c in self._TARGETS:\n'
                                            '            sb.table(t).delete().lt(c, 1).execute()\n'),
        "class-del-to-base": ('class Sweeper:\n    table_name = "ticker_news_cache"\nclass Safe(Sweeper):\n'
                              '    table_name = "push_send_log"\n    del table_name\n    def sweep(self, sb):\n'
                              '        sb.table(self.table_name).delete().execute()\n'),
        "class-del-then-read": ('TABLE = "ticker_news_cache"\nclass R:\n    TABLE = "push_send_log"\n    del TABLE\n'
                                '    PURGE = TABLE\n    def sweep(self, sb):\n        sb.table(self.PURGE).delete().execute()\n'),
        # Review #15: a field read through a plain receiver, a model setting, a star import read
        # before the class binds the name, a nested class's comprehension over the function's
        # local, attrs' bare `@define`, a NamedTuple field, a conditional `del`, a `global`-only
        # module name, `del` in an except body, `del self.X`, an unannotated dataclass override.
        "dataclass-field-via-local": ('from dataclasses import dataclass\n@dataclass(frozen=True)\nclass PurgeJob:\n'
                                      '    table_name: str = "push_send_log"\nJOBS = [PurgeJob(), PurgeJob("ticker_news_cache")]\n'
                                      'def run(sb):\n    for job in JOBS:\n        sb.table(job.table_name).delete().execute()\n'),
        "settings-field": ('from pydantic_settings import BaseSettings\nclass Cfg(BaseSettings):\n'
                           '    purge_table: str = "push_send_log"\ndef run(sb, cfg: Cfg):\n'
                           '    sb.table(cfg.purge_table).delete().execute()\n'),
        "star-import-read-before-bind": ('from app.services.news_consts import *\nclass R:\n    PURGE = NEWS\n'
                                         '    NEWS = "push_send_log"\n    def sweep(self, sb):\n'
                                         '        sb.table(self.PURGE).delete().execute()\n'),
        "nested-class-comp-over-local": ('def make(cols):\n    TABLE = "ticker_news_cache"\n    class R:\n'
                                         '        TABLE = "push_send_log"\n        TARGETS = [(TABLE, c) for c in cols]\n'
                                         '        def sweep(self, sb):\n            for t, c in self.TARGETS:\n'
                                         '                sb.table(t).delete().lt(c, 1).execute()\n    return R\n'),
        "attrs-bare-define": ('from attrs import define\n@define\nclass Sweeper:\n    table_name: str = "ai_insight_cache"\n'
                              '    def sweep(self, sb):\n        sb.table(self.table_name).delete().execute()\n'
                              'def run(sb):\n    Sweeper("ticker_news_cache").sweep(sb)\n'),
        "namedtuple-field": ('from typing import NamedTuple\nclass Job(NamedTuple):\n    table_name: str = "push_send_log"\n'
                             '    def sweep(self, sb):\n        sb.table(self.table_name).delete().execute()\n'
                             'def run(sb):\n    Job("ticker_news_cache").sweep(sb)\n'),
        "class-conditional-del": ('import os\nclass Sweeper:\n    table_name = "ticker_news_cache"\nclass Safe(Sweeper):\n'
                                  '    table_name = "push_send_log"\n    if os.environ.get("X"):\n        del table_name\n'
                                  '    def sweep(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "class-except-del": ('class Sweeper:\n    table_name = "ticker_news_cache"\nclass Safe(Sweeper):\n'
                             '    table_name = "push_send_log"\n    try:\n        import missing_mod\n    except ImportError:\n'
                             '        del table_name\n    def sweep(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "class-tuple-del": ('class Sweeper:\n    table_name = "ticker_news_cache"\nclass Safe(Sweeper):\n'
                            '    table_name = "push_send_log"\n    _tmp = _x = 1\n    del (_tmp, (_x, table_name))\n'
                            '    def sweep(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "method-del-self-attr": ('class Base:\n    TABLE = "ticker_news_cache"\nclass R(Base):\n    def __init__(self):\n'
                                 '        self.TABLE = "push_send_log"\n    def reset(self):\n        del self.TABLE\n'
                                 '    def sweep(self, sb):\n        sb.table(self.TABLE).delete().execute()\n'),
        "global-only-module-name": ('def configure():\n    global TABLE\n    TABLE = "ticker_news_cache"\nclass R:\n'
                                    '    PURGE = TABLE\n    TABLE = "push_send_log"\n    def sweep(self, sb):\n'
                                    '        sb.table(self.PURGE).delete().execute()\n'),
        "global-only-module-name-async": ('async def configure():\n    global TABLE\n    TABLE = "ticker_news_cache"\nclass R:\n'
                                    '    PURGE = TABLE\n    TABLE = "push_send_log"\n    def sweep(self, sb):\n'
                                    '        sb.table(self.PURGE).delete().execute()\n'),
        "dataclass-unannotated-override": ('from dataclasses import dataclass\n@dataclass\nclass Base:\n'
                                           '    table_name: str = "push_send_log"\n@dataclass\nclass Sub(Base):\n'
                                           '    table_name = "analytics_events"\n    def sweep(self, sb):\n'
                                           '        sb.table(self.table_name).delete().execute()\n'
                                           'def run(sb):\n    Sub("ticker_news_cache").sweep(sb)\n'),
        # Review #16: the hand-written twin of a field (a class default and an `__init__`
        # parameter) through a plain receiver, and a field declared on a second base.
        "plain-class-default-via-local": ('class PurgeJob:\n    table_name = "push_send_log"\n'
                                          '    def __init__(self, table_name=None):\n        if table_name:\n'
                                          '            self.table_name = table_name\n'
                                          'JOBS = (PurgeJob(), PurgeJob("ticker_news_cache"))\n'
                                          'def run(sb):\n    for job in JOBS:\n'
                                          '        sb.table(job.table_name).delete().execute()\n'),
        "plain-base-default-via-local": ('class Job:\n    table_name = "push_send_log"\nclass PurgeJob(Job):\n'
                                         '    def __init__(self, t):\n        self.table_name = t\n'
                                         'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n'),
        "dataclass-field-on-second-base": ('from dataclasses import dataclass\nclass Mixin:\n    pass\n@dataclass\n'
                                           'class Base:\n    table_name: str = "push_send_log"\n@dataclass\n'
                                           'class Sub(Mixin, Base):\n    table_name = "analytics_events"\n'
                                           '    def sweep(self, sb):\n        sb.table(self.table_name).delete().execute()\n'
                                           'def run(sb):\n    Sub("ticker_news_cache").sweep(sb)\n'),
        "dataclass-field-no-default": ('from dataclasses import dataclass\nTABLE = "push_send_log"\n@dataclass\n'
                                       'class Sweeper:\n    TABLE: str\n    def sweep(self, sb):\n'
                                       '        sb.table(self.TABLE).delete().execute()\n'
                                       'def run(sb):\n    Sweeper("ticker_news_cache").sweep(sb)\n'),
        "model-via-intermediate-base": ('from pydantic import BaseModel\nclass Base(BaseModel):\n    pass\n'
                                        'class Sweeper(Base):\n    table_name: str = "ai_insight_cache"\n'
                                        '    def sweep(self, sb):\n        sb.table(self.table_name).delete().execute()\n'
                                        'def run(sb):\n    Sweeper(table_name="ticker_news_cache").sweep(sb)\n'),
        "attrs-define-field": ('import attrs\n@attrs.define\nclass Sweeper:\n    table_name: str = "ai_insight_cache"\n'
                               '    def sweep(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "attr-s-field": ('import attr\n@attr.s(auto_attribs=True)\nclass Sweeper:\n    table_name: str = "ai_insight_cache"\n'
                         '    def sweep(self, sb):\n        sb.table(self.table_name).delete().execute()\n'),
        "aliased-dataclass-field": ('from dataclasses import dataclass as dc\n@dc(frozen=True)\nclass Sweeper:\n'
                                    '    table_name: str = "ai_insight_cache"\n    def sweep(self, sb):\n'
                                    '        sb.table(self.table_name).delete().execute()\n'),
        "handle-list-mutated": ('def f(sb, news):\n    tables = ["push_send_log"]\n    tables.insert(0, "ticker_news_cache")\n'
                                '    for t in tables:\n        sb.table(t).delete().execute()\n'),
    }
    consts = ("app/services/news_consts.py", 'NEWS = "ticker_news_cache"\n')
    # Review #24: a self / cls target holding the news literal resolves to it ("delete", never only
    # "unresolved"), and an augmented one stays untraceable — the kind is pinned, not just a hit.
    kinds = {label: "delete" for label in (
        "instance-attribute", "subclass-init", "annotated-self-attribute", "chained-self-attribute",
        "nested-tuple-self", "tuple-self-attribute", "tuple-second-self", "classmethod-cls-assign",
        "classmethod-cls-tuple", "async-method-self", "async-classmethod-cls", "method-under-class-if")}
    kinds.update({label: "unresolved" for label in (
        "augassign-self-untyped", "augassign-cls-untyped", "augassign-str-untyped")})
    for label, src in cases.items():
        hits = _news_deleters([consts, (f"scripts/{label}.py", src)])
        assert hits, f"{label} slipped past the scan"
        if label in kinds:
            assert [h[-1] for h in hits] == [kinds[label]], f"{label}: {hits}"
    quiet = {
        "other-table": 'TABLE = "price_alerts"\ndef f(sb):\n    sb.table(TABLE).delete().execute()\n',
        "comment": '# get_supabase().rpc("cleanup_expired_news_cache")\n',
        "docstring": 'def f():\n    """Calls nothing; cleanup_expired_news_cache() is its SQL twin."""\n',
        "storage": 'def f(sb):\n    sb.storage.from_("bucket").remove(["a"])\n',
        "http-delete": 'async def f(client, url):\n    await client.delete(url)\n',
        "loop-other-tables": ('T = ("a", "b")\ndef f(sb):\n'
                              '    for table, col in [(t, "user_id") for t in T] + [("c", "k")]:\n'
                              '        sb.table(table).delete().eq(col, 1).execute()\n'),
        "pairs-const": ('P = (("push_send_log", "a"), ("analytics_events", "b"))\ndef f(sb):\n'
                        '    for table, col in P:\n        sb.table(table).delete().lt(col, 1).execute()\n'),
        "frozenset-const": ('T = frozenset({"a", "b"})\ndef f(sb):\n    for t in T:\n'
                            '        sb.table(t).delete().execute()\n'),
        "dict-items": ('R = {"push_send_log": "created_at"}\ndef f(sb):\n'
                       '    for t, c in R.items():\n        sb.table(t).delete().lt(c, 1).execute()\n'),
        "tuple-from-other-const": ('A = ("a",)\nB = A + ("b",)\ndef f(sb):\n    for t in B:\n'
                                   '        sb.table(t).delete().execute()\n'),
        "closure-outer-loop": ('async def f(sb):\n    for table in ("a", "b"):\n'
                               '        def _run():\n            sb.table(table).delete().execute()\n'
                               '        await asyncio.to_thread(_run)\n'),
        "annassign-local": 'def f(sb):\n    table: str = "a"\n    sb.table(table).delete().execute()\n',
        "relative-import": 'from .other_consts import OTHER\ndef f(sb):\n    sb.table(OTHER).delete().execute()\n',
        "set-union": ('A = frozenset({"a"})\nB = frozenset({"b"})\ndef f(sb):\n    for t in sorted(A | B):\n'
                      '        sb.table(t).delete().execute()\n'),
        "starred-tuple": 'A = ("a",)\nALL = (*A, "b")\ndef f(sb):\n    for t in ALL:\n        sb.table(t).delete().execute()\n',
        # Review #12: a builder handle reused for another verb; a class constant built from another.
        "handle-reused": ('def f(sb, uid, rows):\n    facts = sb.table("user_memory_facts")\n'
                          '    facts.delete().eq("user_id", uid).execute()\n    facts.insert(rows).execute()\n'
                          '    facts.update({"a": 1}).eq("user_id", uid).execute()\n'),
        "class-constant-ref": ('class Retention:\n    _TABLE = "push_send_log"\n    _TARGETS = ((_TABLE, "sent_at"),)\n'
                               '    def sweep(self, sb, cutoff):\n        for table, col in self._TARGETS:\n'
                               '            sb.table(table).delete().lt(col, cutoff).execute()\n'),
        "dataclass-classvar": ('from dataclasses import dataclass\n@dataclass\nclass Sweeper:\n'
                               '    limit: int = 10\n    TABLE = "ai_insight_cache"\n    def sweep(self, sb):\n'
                               '        sb.table(self.TABLE).delete().execute()\n'),
        # Review #14: a ClassVar on a dataclass / model is a class constant, not a field; a class
        # constant bound on both branches of an if / else is its own (no outer name to read).
        "dataclass-classvar-annotated": ('from dataclasses import dataclass\nfrom typing import ClassVar\n@dataclass\n'
                                         'class Sweeper:\n    limit: int = 10\n    TABLE: ClassVar[str] = "ai_insight_cache"\n'
                                         '    def sweep(self, sb):\n        sb.table(self.TABLE).delete().execute()\n'),
        "model-classvar": ('import typing\nfrom pydantic import BaseModel\nclass Sweeper(BaseModel):\n'
                           '    TABLE: typing.ClassVar[str] = "ai_insight_cache"\n    def sweep(self, sb):\n'
                           '        sb.table(self.TABLE).delete().execute()\n'),
        "dataclass-string-classvar": ('from dataclasses import dataclass\n@dataclass\nclass Sweeper:\n'
                                      '    TABLE: "ClassVar[str]" = "ai_insight_cache"\n    def sweep(self, sb):\n'
                                      '        sb.table(self.TABLE).delete().execute()\n'),
        "class-if-else-bind": ('import os\nclass R:\n    if os.environ.get("X"):\n        TABLE = "push_send_log"\n'
                               '    else:\n        TABLE = "analytics_events"\n    PURGE = TABLE\n    def sweep(self, sb):\n'
                               '        sb.table(self.PURGE).delete().execute()\n'),
        "class-shadow-after": ('_T = "ticker_news_cache"\nclass Retention:\n    _T = "push_send_log"\n'
                               '    _TARGETS = ((_T, "x"),)\n    def sweep(self, sb):\n        for t, c in self._TARGETS:\n'
                               '            sb.table(t).delete().lt(c, 1).execute()\n'),
        "class-comp-iterable": ('_A = ("ticker_news_cache",)\nclass Retention:\n    _A = ("push_send_log",)\n'
                                '    _TARGETS = [t for t in _A]\n    def sweep(self, sb):\n        for t in self._TARGETS:\n'
                                '            sb.table(t).delete().execute()\n'),
        "subclass-same-table": ('class Sweeper:\n    TABLE = "ai_insight_cache"\n    def sweep(self, sb):\n'
                                '        sb.table(self.TABLE).delete().execute()\nclass Fast(Sweeper):\n    BATCH = 10\n'),
        # Review #11: a `self.X` resolves in its own class, not through a same-named news constant
        # elsewhere; an untyped receiver ignores a generic class's `self.X = <parameter>`.
        "own-class-attribute": ('class AlertsJanitor:\n    _TABLE = "price_alerts"\n    def sweep(self):\n'
                                '        self.supabase.table(self._TABLE).delete().execute()\n'),
        "untyped-receiver": ('class GenericCache:\n    def __init__(self, table):\n        self.CACHE_TABLE = table\n'
                             'def f(sb, svc):\n    sb.table(svc.CACHE_TABLE).delete().execute()\n'),
    }
    other = ("app/services/other_consts.py", 'OTHER = "price_alerts"\nCACHE_TABLE = "portfolio_digest_cache"\n')
    news_reader = ("app/services/news_reader.py", '_TABLE = "ticker_news_cache"\ndef read(sb):\n'
                   '    return sb.table(_TABLE).select("*").execute()\n')
    for label, src in quiet.items():
        rel = "app/services/quiet.py" if label == "relative-import" else f"scripts/{label}.py"
        assert _news_deleters([other, news_reader, (rel, src)]) == [], f"{label} was flagged"
    # An import cycle ends in 'unresolved', never a RecursionError (review #11).
    cycle = [("app/services/cyc_a.py", 'from app.services.cyc_b import T\ndef f(sb):\n    sb.table(T).delete().execute()\n'),
             ("app/services/cyc_b.py", 'from app.services.cyc_a import T\n')]
    assert _news_deleters(cycle) == [("app/services/cyc_a.py", 3, "unresolved")]
    # `class Client(Client)` wrapping an imported class stops at itself (review #12).
    wrapper = [("app/services/client_base.py", 'class Client:\n    T = "price_alerts"\n'),
               ("app/services/client_wrap.py", 'from app.services.client_base import Client\nclass Client(Client):\n'
                '    def purge(self, sb):\n        sb.table(self.T).delete().execute()\n')]
    assert _news_deleters(wrapper) == []
    # A janitor imported under an alias still sees its subclasses (review #13).
    aliased = [("app/services/sweeper.py", 'class Sweeper:\n    table_name = "ai_insight_cache"\n    def sweep(self, sb):\n'
                '        sb.table(self.table_name).delete().execute()\n'),
               ("app/services/news_sweeper.py", 'from app.services.sweeper import Sweeper as _Base\n'
                'class NewsSweeper(_Base):\n    table_name = "ticker_news_cache"\n')]
    assert _news_deleters(aliased) == [("app/services/sweeper.py", 4, "delete")], (
        "a subclass of an aliased import slipped past the scan")
    # ...and so does one named through an assignment alias or a renamed package re-export (review #14).
    sweeper = ("app/services/sweeper.py", 'class Sweeper:\n    table_name = "ai_insight_cache"\n    def sweep(self, sb):\n'
               '        sb.table(self.table_name).delete().execute()\n')
    assign_alias = [sweeper, ("app/services/news_sweeper.py", 'from app.services.sweeper import Sweeper\n_Base = Sweeper\n'
                              'class NewsSweeper(_Base):\n    table_name = "ticker_news_cache"\n')]
    reexport = [sweeper, ("app/services/sweepers/__init__.py", 'from app.services.sweeper import Sweeper as Janitor\n'),
                ("app/services/news_sweeper.py", 'from app.services.sweepers import Janitor\n'
                 'class NewsSweeper(Janitor):\n    table_name = "ticker_news_cache"\n')]
    module_attr = [sweeper, ("app/services/sweepers/__init__.py", 'from app.services.sweeper import Sweeper as Janitor\n'),
                   ("app/services/news_sweeper.py", 'from app.services import sweepers\n'
                    'class NewsSweeper(sweepers.Janitor):\n    table_name = "ticker_news_cache"\n')]
    janitor = ("app/services/sweepers/__init__.py", 'from app.services.sweeper import Sweeper as Janitor\n')
    module_alias = [sweeper, janitor, ("app/services/news_sweeper.py", 'import app.services.sweepers as sw\n'
                                       'class NewsSweeper(sw.Janitor):\n    table_name = "ticker_news_cache"\n')]
    attr_assign = [sweeper, janitor, ("app/services/news_sweeper.py", 'from app.services import sweepers\n'
                                      '_B = sweepers.Janitor\nclass NewsSweeper(_B):\n    table_name = "ticker_news_cache"\n')]
    # Review #17: a hand-written field — a class default or declaration beside `self.X = <param>` —
    # on a second base, a base imported under an alias (one or two hops away), as an annotated
    # default, as a bare annotation or a `__slots__` entry; read through a plain receiver.
    run = '    def __init__(self, t):\n        self.table_name = t\ndef run(sb, job):\n    sb.table(job.table_name).delete().execute()\n'
    other_default = ("app/services/other_tables.py", 'table_name = "push_send_log"\n')
    field_corpora = {
        "plain-default-on-second-base": [("scripts/x.py", 'class Mixin:\n    pass\nclass Job:\n    table_name = "push_send_log"\n'
                                          'class PurgeJob(Mixin, Job):\n' + run)],
        "plain-default-on-aliased-base": [("app/services/jobs.py", 'class Job:\n    table_name = "push_send_log"\n'),
                                          ("scripts/x.py", 'from app.services.jobs import Job as _Base\nclass PurgeJob(_Base):\n' + run)],
        "plain-default-two-hops-alias": [("app/services/basejob.py", 'class BaseJob:\n    table_name = "push_send_log"\n'),
                                         ("app/services/jobs.py", 'from app.services.basejob import BaseJob as _B\nclass Job(_B):\n    pass\n'),
                                         ("scripts/x.py", 'from app.services.jobs import Job\nclass PurgeJob(Job):\n' + run)],
        "plain-annotated-default": [("scripts/x.py", 'class PurgeJob:\n    table_name: str = "push_send_log"\n' + run)],
        "plain-annotation-via-local": [other_default, ("scripts/x.py", 'class PurgeJob:\n    table_name: str\n' + run)],
        "plain-slots-via-local": [other_default, ("scripts/x.py", 'class PurgeJob:\n    __slots__ = ("table_name",)\n' + run)],
        # Review #18: the declaration on a BASE (an abstract `Job`), directly or imported under an
        # alias, and the other literal `__slots__` spellings.
        "plain-annotation-on-base": [other_default, ("scripts/x.py", 'class Job:\n    table_name: str\n'
                                                     'class PurgeJob(Job):\n' + run)],
        "plain-slots-on-base": [other_default, ("scripts/x.py", 'class Job:\n    __slots__ = ("table_name",)\n'
                                                'class PurgeJob(Job):\n    __slots__ = ()\n' + run)],
        "plain-annotation-on-aliased-base": [other_default, ("app/services/jobs.py", 'class Job:\n    table_name: str\n'),
                                             ("scripts/x.py", 'from app.services.jobs import Job as _Base\n'
                                              'class PurgeJob(_Base):\n' + run)],
        "plain-list-slots": [other_default, ("scripts/x.py", 'class PurgeJob:\n    __slots__ = ["table_name"]\n' + run)],
        "plain-str-slots": [other_default, ("scripts/x.py", 'class PurgeJob:\n    __slots__ = "table_name"\n' + run)],
        "plain-annotated-slots": [other_default, ("scripts/x.py", 'class PurgeJob:\n'
                                                  '    __slots__: tuple = ("table_name",)\n' + run)],
        "plain-dict-slots": [other_default, ("scripts/x.py", 'class PurgeJob:\n    __slots__ = {"table_name": "the table"}\n' + run)],
        "plain-type-checking-annotation": [other_default, ("scripts/x.py", 'from typing import TYPE_CHECKING\nclass PurgeJob:\n'
                                                           '    if TYPE_CHECKING:\n        table_name: str\n' + run)],
        # Review #20: the default on a SUBCLASS of the class that sets it from a parameter (a base
        # constructor that may override it), as a binding, an annotation, or via a mixin sibling;
        # the subclass in a later file than the base.
        "plain-default-on-subclass": [("scripts/x.py", 'class RetentionJob:\n    def __init__(self, table=None):\n'
                                       '        if table is not None:\n            self.table_name = table\n'
                                       'class AlertRetention(RetentionJob):\n    table_name = "price_alerts"\n'
                                       'JOBS = (AlertRetention(), RetentionJob(table="ticker_news_cache"))\n'
                                       'def run(sb):\n    for job in JOBS:\n        sb.table(job.table_name).delete().execute()\n')],
        "plain-annotation-on-subclass": [other_default, ("scripts/x.py", 'class RetentionJob:\n'
                                         '    def __init__(self, t):\n        self.table_name = t\n'
                                         'class AlertRetention(RetentionJob):\n    table_name: str\n'
                                         'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        "plain-default-on-subclass-mixin": [("app/services/retention.py", 'class RetentionJob:\n'
                                             '    def __init__(self, t=None):\n        if t:\n            self.table_name = t\n'),
                                            ("scripts/x.py", 'from app.services.retention import RetentionJob\n'
                                             'class Defaults:\n    table_name = "price_alerts"\n'
                                             'class Mixed(Defaults, RetentionJob):\n    pass\n'
                                             'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        # Review #21: the default two levels down, on a sibling under a shared base, on a mixin
        # imported under an alias in another file; and a tuple target beside a subclass default.
        "plain-default-on-grandchild": [("scripts/x.py", 'class RetentionJob:\n    def __init__(self, t=None):\n'
                                         '        if t:\n            self.table_name = t\n'
                                         'class Mid(RetentionJob):\n    pass\n'
                                         'class AlertRetention(Mid):\n    table_name = "price_alerts"\n'
                                         'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        "plain-default-on-sibling-subclass": [("scripts/x.py", 'class RetentionJob:\n    def run(self, sb):\n        pass\n'
                                               'class AlertRetention(RetentionJob):\n    table_name = "price_alerts"\n'
                                               'class TableRetention(RetentionJob):\n    def __init__(self, table):\n'
                                               '        self.table_name = table\n'
                                               'JOBS = (AlertRetention(), TableRetention("ticker_news_cache"))\n'
                                               'def run(sb):\n    for job in JOBS:\n        sb.table(job.table_name).delete().execute()\n')],
        "plain-default-on-aliased-subclass-mixin": [
            ("app/services/retention_defaults.py", 'class AlertDefaults:\n    table_name = "price_alerts"\n'),
            ("app/services/retention.py", 'class RetentionJob:\n    def __init__(self, t=None):\n        if t:\n'
                                          '            self.table_name = t\n'),
            ("scripts/x.py", 'from app.services.retention import RetentionJob\n'
                             'from app.services.retention_defaults import AlertDefaults as _Defaults\n'
                             'class Mixed(_Defaults, RetentionJob):\n    pass\n'
                             'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        # Review #22: the default on an UNCLE (a sibling of the setter's parent), in one file and
        # with the ancestor's alias bound only in the middle class's own file; and two same-named
        # classes in different files, the earlier undeclared (the family memo is per class).
        "plain-default-on-cousin": [("scripts/x.py", 'class RetentionJob:\n    pass\nclass Mid(RetentionJob):\n    pass\n'
                                     'class TableRetention(Mid):\n    def __init__(self, t):\n        self.table_name = t\n'
                                     'class AlertRetention(RetentionJob):\n    table_name = "price_alerts"\n'
                                     'JOBS = (AlertRetention(), TableRetention("ticker_news_cache"))\n'
                                     'def run(sb):\n    for job in JOBS:\n        sb.table(job.table_name).delete().execute()\n')],
        "plain-default-on-sibling-under-aliased-ancestor": [
            ("app/services/rbase.py", 'class RetentionJob:\n    pass\n'),
            ("app/services/rmid.py", 'from app.services.rbase import RetentionJob as _B\nclass Mid(_B):\n    pass\n'
                                     'class AlertRetention(_B):\n    table_name = "price_alerts"\n'),
            ("scripts/x.py", 'from app.services.rmid import Mid\nclass TableRetention(Mid):\n'
                             '    def __init__(self, t):\n        self.table_name = t\n'
                             'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        "same-named-classes-two-files": [
            ("app/services/a_jobs.py", 'class Job:\n    def __init__(self, t):\n        self.table_name = t\n'),
            ("app/services/b_jobs.py", 'class Base:\n    table_name = "price_alerts"\nclass Job(Base):\n'
                                       '    def __init__(self, t):\n        self.table_name = t\n'),
            ("scripts/x.py", 'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        # Review #23: the memo holds the FAMILY (an undeclared attribute assigned first must not
        # decide table_name), a diamond of mixins after the primary base, and a same-named wrapper
        # (`class TableJob(TableJob)`) whose wrapped base leads to the declaring sibling.
        "self-assign-before-default": [("scripts/x.py", 'class RetentionJob:\n    def __init__(self, sb, table):\n'
                                        '        self.sb = sb\n        self.table_name = table\n'
                                        'class AlertRetention(RetentionJob):\n    table_name = "price_alerts"\n'
                                        '    def __init__(self, sb):\n        self.sb = sb\n'
                                        'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        "plain-default-diamond-mixins": [("scripts/x.py", 'class RetentionJob:\n    pass\n'
                                          'class AlertRetention(RetentionJob):\n    table_name = "price_alerts"\n'
                                          'class MixinBase:\n    pass\nclass LogMixin(MixinBase):\n    pass\n'
                                          'class MetricsMixin(MixinBase):\n    pass\n'
                                          'class TableRetention(RetentionJob, LogMixin, MetricsMixin):\n'
                                          '    def __init__(self, t):\n        self.table_name = t\n'
                                          'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        "plain-default-same-named-wrapper": [
            ("app/services/jobs_base.py", 'class Root:\n    pass\nclass AlertRetention(Root):\n    table_name = "price_alerts"\n'
                                          'class TableJob(Root):\n    pass\n'),
            ("app/services/jobs.py", 'from app.services.jobs_base import TableJob\nclass TableJob(TableJob):\n'
                                     '    def __init__(self, t):\n        self.table_name = t\n'),
            ("scripts/x.py", 'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        # Review #24: the declaring sibling under the SECOND base (mixin first), the same-named
        # wrapper in the scan's sorted file order, two same-named classes in ONE file (if/else),
        # and two same-named subclasses of one base in two scripts.
        "plain-default-on-sibling-under-second-base": [("scripts/x.py", 'class LogMixin:\n    pass\nclass RetentionJob:\n    pass\n'
                                                        'class AlertRetention(RetentionJob):\n    table_name = "price_alerts"\n'
                                                        'class TableRetention(LogMixin, RetentionJob):\n'
                                                        '    def __init__(self, t):\n        self.table_name = t\n'
                                                        'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        "plain-default-same-named-wrapper-sorted": [
            ("app/services/jobs.py", 'from app.services.jobs_base import TableJob\nclass TableJob(TableJob):\n'
                                     '    def __init__(self, t):\n        self.table_name = t\n'),
            ("app/services/jobs_base.py", 'class Root:\n    pass\nclass AlertRetention(Root):\n    table_name = "price_alerts"\n'
                                          'class TableJob(Root):\n    pass\n'),
            ("scripts/x.py", 'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        "same-named-classes-one-file": [("scripts/x.py", 'import os\nclass AlertDefaults:\n    table_name = "price_alerts"\n'
                                         'if os.environ.get("V2"):\n    class Purge:\n        def __init__(self, t):\n'
                                         '            self.table_name = t\nelse:\n    class Purge(AlertDefaults):\n'
                                         '        def __init__(self, t=None):\n            if t:\n                self.table_name = t\n'
                                         'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        "same-named-subclasses-two-scripts": [
            ("app/services/retention.py", 'class RetentionJob:\n    def __init__(self, table):\n        self.table_name = table\n'),
            ("scripts/purge_a.py", 'from app.services.retention import RetentionJob\nclass Purge(RetentionJob):\n    pass\n'),
            ("scripts/purge_b.py", 'from app.services.retention import RetentionJob\nclass Purge(RetentionJob):\n'
                                   '    table_name = "price_alerts"\n'
                                   'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')],
        # Review #25: the declaring same-named subclass FIRST (any name-keyed dedupe, whichever
        # wins, is caught), and same-named classes in one file (if/else) both ways round — as the
        # base on the path to the declaring sibling, and as the setter's subclass.
        "same-named-subclasses-two-scripts-declarer-first": [
            ("app/services/retention.py", 'class RetentionJob:\n    def __init__(self, table):\n        self.table_name = table\n'),
            ("scripts/purge_a.py", 'from app.services.retention import RetentionJob\nclass Purge(RetentionJob):\n'
                                   '    table_name = "price_alerts"\n'
                                   'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n'),
            ("scripts/purge_b.py", 'from app.services.retention import RetentionJob\nclass Purge(RetentionJob):\n    pass\n')],
        **{f"same-named-base-one-file-{tag}": [("scripts/x.py", 'import os\nclass RetentionJob:\n    pass\n'
                                                'class AlertRetention(RetentionJob):\n    table_name = "price_alerts"\n'
                                                'if os.environ.get("V2"):\n    class Base' + first + ':\n        pass\n'
                                                'else:\n    class Base' + second + ':\n        pass\n'
                                                'class TableRetention(Base):\n    def __init__(self, t):\n        self.table_name = t\n'
                                                'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')]
           for tag, first, second in (("if", "(RetentionJob)", ""), ("else", "", "(RetentionJob)"))},
        **{f"same-named-subclass-one-file-{tag}": [
            ("app/services/retention.py", 'class RetentionJob:\n    def __init__(self, table=None):\n        if table:\n'
                                          '            self.table_name = table\n'),
            ("scripts/x.py", 'import os\nfrom app.services.retention import RetentionJob\n'
                             'if os.environ.get("LEGACY"):\n    class Purge(RetentionJob):\n' + first +
                             'else:\n    class Purge(RetentionJob):\n' + second +
                             'def run(sb, job):\n    sb.table(job.table_name).delete().execute()\n')]
           for tag, first, second in (("if", '        table_name = "price_alerts"\n', "        pass\n"),
                                      ("else", "        pass\n", '        table_name = "price_alerts"\n'))},
        "tuple-self-assign-subclass-default": [("scripts/x.py", 'class RetentionJob:\n    def __init__(self, table, column):\n'
                                                '        self.table_name, self.column = table, column\n'
                                                'class AlertRetention(RetentionJob):\n    table_name = "price_alerts"\n'
                                                '    def __init__(self):\n        pass\n'
                                                'JOBS = (AlertRetention(), RetentionJob("ticker_news_cache", "expires_at"))\n'
                                                'def run(sb):\n    for job in JOBS:\n        sb.table(job.table_name).delete().execute()\n')],
        # Review #19: every branch the class-body walk promises, and a set-literal / nested slot.
        "plain-else-annotation": [other_default, ("scripts/x.py", 'from typing import TYPE_CHECKING\nclass PurgeJob:\n'
                                                  '    if TYPE_CHECKING:\n        pass\n    else:\n        table_name: str\n' + run)],
        "plain-except-annotation": [other_default, ("scripts/x.py", 'class PurgeJob:\n    try:\n        import yaml\n'
                                                    '    except ImportError:\n        table_name: str\n' + run)],
        "plain-finally-annotation": [other_default, ("scripts/x.py", 'class PurgeJob:\n    try:\n        pass\n'
                                                     '    finally:\n        table_name: str\n' + run)],
        "plain-nested-slots": [other_default, ("scripts/x.py", 'class PurgeJob:\n    if True:\n'
                                               '        __slots__ = ("table_name",)\n' + run)],
        "plain-set-slots": [other_default, ("scripts/x.py", 'class PurgeJob:\n    __slots__ = {"table_name"}\n' + run)],
    }
    for label, corpus in field_corpora.items():
        assert _news_deleters(corpus), f"{label}: a hand-written field slipped past the scan"
    # ...while a plain class with no declaration of it stays quiet, and so does a wrapper with an
    # `__init__` (the cycle guard: `class Client(Client)`).
    assert _news_deleters([other_default, ("scripts/x.py", 'class PurgeJob:\n' + run)]) == []
    # ...a tuple target pairs element by element: a paired non-news literal stays quiet...
    assert _news_deleters([("scripts/x.py", 'class Purge:\n    table_name = "price_alerts"\n    def __init__(self):\n'
                                            '        self.table_name, self.column = "push_send_log", "sent_at"\n'
                                            '    def run(self, sb):\n        sb.table(self.table_name).delete().execute()\n')]) == []
    # ...and an unrelated class family's default never makes this class's parameter count.
    assert _news_deleters([other_default, ("scripts/x.py", 'class Unrelated:\n    table_name = "price_alerts"\n'
                                           'class PurgeJob:\n' + run)]) == []
    # ...and so does one that declares only OTHER names (an unrelated annotation or slot), or
    # annotates the name only inside a method.
    assert _news_deleters([other_default, ("scripts/x.py", 'class PurgeJob:\n    limit: int = 10\n'
                                           '    __slots__ = ("limit", "table_name_old")\n' + run)]) == []
    for inner in ('    def setup(self):\n        table_name: str = "x"\n',
                  '    async def setup(self):\n        table_name: str = "x"\n',
                  '    class Meta:\n        table_name: str\n'):
        assert _news_deleters([other_default, ("scripts/x.py", 'class PurgeJob:\n' + inner + run)]) == [], inner
    assert _news_deleters([wrapper[0], (wrapper[1][0], wrapper[1][1].replace(
        "class Client(Client):\n", "class Client(Client):\n    def __init__(self, c):\n        self.c = c\n"))]) == []
    for label, corpus in (("assign-alias", assign_alias), ("renamed-reexport", reexport),
                          ("module-attribute-reexport", module_attr), ("module-alias-attribute", module_alias),
                          ("module-attribute-assign-alias", attr_assign)):
        assert _news_deleters(corpus) == [("app/services/sweeper.py", 4, "delete")], (
            f"{label}: a subclass named through an alias slipped past the scan")
    # Migrations: any call of the twin, a scheduled one, a raw or dynamic delete is caught; the
    # twin's own grants are not.
    for sql in ("SELECT cron.schedule('n', '0 * * * *', 'SELECT public.cleanup_expired_news_cache()');",
                "CREATE FUNCTION f() RETURNS void AS $$ DELETE FROM ticker_news_cache; $$ LANGUAGE sql;",
                "CREATE FUNCTION f() RETURNS void AS $$ BEGIN PERFORM public.cleanup_expired_news_cache(); "
                "END $$ LANGUAGE plpgsql;",
                "SELECT public.cleanup_expired_news_cache();",
                "DO $$ BEGIN EXECUTE format('DELETE FROM %I WHERE expires_at < now()', t); END $$;"):
        assert _sql_deleters([("x.sql", sql)]), f"a migration slipped past the scan: {sql}"
    assert _sql_deleters([("z.sql", "ALTER FUNCTION public.cleanup_expired_news_cache() SET search_path = public;\n"
                                    "REVOKE EXECUTE ON FUNCTION public.cleanup_expired_news_cache() FROM PUBLIC;\n"
                                    "GRANT EXECUTE ON FUNCTION public.cleanup_expired_news_cache() "
                                    "TO service_role; -- DELETE FROM ticker_news_cache")]) == []
    # The gate check names the table however the service does, and still requires the gate.
    gated = ('_T = "ticker_news_cache"\nclass S:\n    async def cleanup_expired_cache(self):\n'
             '        def _delete():\n            with _HISTORY_WRITE_GATE.cleanup() as clear:\n'
             '                self.supabase.table(_T).delete().lt("expires_at", 1).execute()\n')
    assert _gated_news_delete(gated)
    assert not _gated_news_delete(gated.replace("with _HISTORY_WRITE_GATE.cleanup() as clear:", "if True:"))
