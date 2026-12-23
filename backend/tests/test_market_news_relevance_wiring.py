"""WIRING of the Market relevance rule — every place the Market feed is written or read.

`test_market_news_relevance.py` proves the rule; this proves each consumer applies it and
that a verdict is fixed before a row can be read:

  1. ingest   — `_fetch_market_raw` drops an exchange-qualified single-company citation;
                macro cashtags / acronyms survive (review 2026-10-06, finding 2);
  2. writer   — the cold path and the refresh JUDGE new rows before writing them (one
                summary call per ≤25 rows, ≤2 per write, under a time budget), and write
                the scope stamp in the same write that makes the row readable;
  3. later    — a later summary (the client's scroll window, the sweeper, the pre-warmer)
                never adds or changes a stamp, so a served row can never be hidden;
  4. paging   — walked exactly as iOS walks it (offset = rows received) WHILE the client's
                own summaries run between pages and new rows land on top: no market story
                is skipped, nothing loops, and repeats are only the ones new rows cause
                (review 2026-10-06, finding 1);
  5. corpus   — `get_cached_bulk` filters the MARKET bucket before its cap;
  6. endpoint — the reported screen (timeline + "Latest Market headlines") and `has_more`;
  7. summary  — the Market-only scope question and schema on the existing call.

Hermetic: an in-memory `ticker_news_cache`, a fake model client, no network.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timedelta, timezone

import pytest

import app.api.v1.endpoints.updates as updates_endpoint
import app.services.news_cache_service as ncs
import app.services.news_llm as news_llm
from app.config import settings
from app.services.market_news_relevance import (
    MODEL_SCOPES,
    classify_market_story,
    stamp_model_scope,
)
from app.services.news_cache_service import (
    MARKET_SCOPE,
    MARKET_SCOPE_FIELD,
    MARKET_SCOPE_RULE,
    NewsCacheService,
    build_enrichment_prompt,
)
from app.services.news_insight_service import NewsInsightService
from _price_fakes import PriceFromFMPFake

NOW = datetime.now(timezone.utc)
MODEL = "gemini-2.5-flash-lite"
#: The Market page scan's projection, as the fake parses a `select(...)`.
_SCAN_COLS = [c.strip() for c in NewsCacheService._MARKET_SCAN_COLUMNS.split(",")]
FAR = (NOW + timedelta(days=2)).isoformat()


@pytest.fixture(autouse=True)
def _fresh_now():
    """`NOW` / `FAR` are read per test, never only at import: a long suite run collects this
    file up to ~40 min before it runs, and an import-time `NOW` was then past by the service's
    real clock (2026-12-22: test_f2 / test_mi2 failed in a 46-min run, pass alone)."""
    global NOW, FAR
    NOW = datetime.now(timezone.utc)
    FAR = (NOW + timedelta(days=2)).isoformat()


# ── An in-memory `ticker_news_cache` (reads, projections, updates, upserts) ──

class _Result:
    def __init__(self, data):
        self.data = data


class _DB:
    def __init__(self, rows=(), *, fail_on_call=None, fail_lookup=False):
        self.rows = [dict(r) for r in rows]
        self.calls = []
        self.fail_on_call = fail_on_call
        self.fail_lookup = fail_lookup
        #: The next N page reads raise, like a transient PostgREST error. A PAGE READ is the
        #: Market page scan (`_MARKET_SCAN_COLUMNS`) or any other `select("*")` — never the
        #: page's whole-row read by id that follows a scan (`fail_page_rows` for that one).
        self.fail_reads = 0
        #: Every upsert raises (a write outage).
        self.fail_upserts = False
        #: The next N create-only pre-passes (`ignore_duplicates=True`) raise; the merge
        #: upsert after them still succeeds (review round 5, R5-1).
        self.fail_prepass = 0
        self.prepass_failures = 0
        #: 1-based ordinals of page reads (see `fail_reads`) that raise.
        self.fail_read_calls = set()
        self.read_calls = 0
        self.upserts = []
        #: Every UPDATE: (payload, filters, rows matched).
        self.updates = []
        #: Every UPDATE raises (the Market renewal's / an enrichment write's outage).
        self.fail_updates = False
        #: PostgREST's max-rows: a `.range()` read returns at most this many rows.
        self.max_rows = None
        #: The Market ingest's cached-headline lookup (a projected read with `headline`
        #: and no `external_id` filter) raises.
        self.fail_copy_lookup = False
        #: The next N whole-row reads of a Market page (`select("*")` by id, after its
        #: projected scan) raise.
        self.fail_page_rows = 0
        #: Runs (with this DB) just before a whole-row page read is answered — e.g. a row
        #: expiring between the scan and the row read.
        self.before_page_rows = None
        #: Raised in order, one per existing-row lookup (`in_("external_id")`): blips.
        self.lookup_errors = []
        #: Raised in order, one per cached-headline (syndicated-copy) lookup: blips.
        self.copy_lookup_errors = []
        #: The kind of every read, in order: "scan", "page_rows", "lookup", "copies",
        #: "select" (any other `select("*")`) or "projected".
        self.reads = []
        #: The ids each whole-row page read asked for, and each scan's `.order()` calls.
        self.page_row_ids = []
        self.scan_orders = []
        self._n = 0

    def table(self, name):
        assert name == "ticker_news_cache"
        return _Query(self)

    def rpc(self, name, params):
        assert name == "get_top_watchlist_tickers"

        class _Rpc:
            def execute(self):
                return _Result([])

        return _Rpc()

    def scope_rows(self, scope):
        return [r for r in self.rows if r.get("ticker") == scope]

    def upsert(self, payload, kw):
        self.upserts.append(([dict(p) for p in payload], dict(kw)))
        out = []
        for p in payload:
            hit = next((r for r in self.rows if r["ticker"] == p["ticker"]
                        and r["external_id"] == p["external_id"]), None)
            if hit is not None:
                if kw.get("ignore_duplicates"):
                    continue
                hit.update(p)
                out.append(dict(hit))
            else:
                self._n += 1
                row = {"id": f"db-{self._n:04d}", **p}
                self.rows.append(row)
                out.append(dict(row))
        return [] if kw.get("returning") == "minimal" else out


class _Query:
    def __init__(self, db):
        self._db = db
        self._mode = "select"
        self._cols = None
        self._filters = []
        self._lo, self._hi = 0, None
        self._ordered = False
        self._orders = []
        self._payload = None
        self._kw = {}

    def select(self, cols):
        # Honoured, like PostgREST: an unprojected column is not returned, so a
        # projection that drops `ai_model` really does blind the reader.
        self._cols = None if cols.strip() == "*" else [c.strip() for c in cols.split(",")]
        return self

    def eq(self, col, value):
        self._filters.append((col, "eq", value))
        return self

    def in_(self, col, values):
        self._filters.append((col, "in", list(values)))
        return self

    def gte(self, col, value):
        self._filters.append((col, "gte", value))
        return self

    def lte(self, col, value):
        self._filters.append((col, "lte", value))
        return self

    def lt(self, col, value):
        self._filters.append((col, "lt", value))
        return self

    def filter(self, col, operator, criteria):
        # Only the form the service sends: the enrichment's first-writer-wins guard,
        # `ai_processed IS NOT TRUE` (NULL counts as not processed).
        assert (operator, criteria) == ("not.is", "true"), (operator, criteria)
        self._filters.append((col, "is_not_true", None))
        return self

    def order(self, col, **kwargs):
        self._ordered = True
        self._orders.append((col, dict(kwargs)))
        return self

    def range(self, lo, hi):
        self._lo, self._hi = lo, hi
        return self

    def update(self, data, **kwargs):
        self._mode, self._payload, self._kw = "update", data, kwargs
        return self

    def upsert(self, rows, **kwargs):
        self._mode, self._payload, self._kw = "upsert", rows, kwargs
        return self

    def _read_kind(self):
        if self._mode != "select":
            return None
        ops = {(c, o) for c, o, _ in self._filters}
        if self._cols == _SCAN_COLS:
            return "scan"
        if self._cols is None:
            if ("id", "in") in ops and ("expires_at", "gte") in ops:
                return "page_rows"
            return "select"
        if ("external_id", "in") in ops:
            return "lookup"
        if "headline" in self._cols:
            return "copies"
        return "projected"

    def execute(self):
        db = self._db
        db.calls.append((self._mode, tuple((c, o) for c, o, _ in self._filters)))
        kind = self._read_kind()
        if kind is not None:
            db.reads.append(kind)
        if kind == "scan":
            db.scan_orders.append(list(self._orders))
        if kind == "page_rows":
            db.page_row_ids.append(next(v for c, o, v in self._filters if (c, o) == ("id", "in")))
        if db.fail_on_call is not None and len(db.calls) == db.fail_on_call:
            raise RuntimeError("supabase 520")
        if kind == "lookup" and db.lookup_errors:
            raise db.lookup_errors.pop(0)
        if kind == "copies" and db.copy_lookup_errors:
            raise db.copy_lookup_errors.pop(0)
        # The existence lookup is a READ: an expires_at-only UPDATE by external id (the
        # MI-2 revival) is not one.
        if db.fail_lookup and kind == "lookup":
            raise RuntimeError("supabase 520 on lookup")
        if db.fail_copy_lookup and kind == "copies":
            raise RuntimeError("supabase 520 on the cached-headline lookup")
        if self._mode == "update" and db.fail_updates:
            raise RuntimeError("supabase 520 on update")
        if kind in ("scan", "select"):                         # a page read
            db.read_calls += 1
            if db.read_calls in db.fail_read_calls:
                raise RuntimeError(f"supabase 520 on read #{db.read_calls}")
            if db.fail_reads > 0:
                db.fail_reads -= 1
                raise RuntimeError("supabase 520 on read")
        if kind == "page_rows":
            if db.fail_page_rows > 0:
                db.fail_page_rows -= 1
                raise RuntimeError("supabase 520 on the page's row read")
            if db.before_page_rows is not None:
                db.before_page_rows(db)
        if self._mode == "upsert":
            if db.fail_upserts:
                raise RuntimeError("supabase 520 on write")
            if self._kw.get("ignore_duplicates") and db.fail_prepass > 0:
                db.fail_prepass -= 1
                db.prepass_failures += 1
                raise RuntimeError("supabase 520 on the create-only pre-pass")
            return _Result(db.upsert(self._payload, self._kw))
        matched = [r for r in db.rows if all(_match(r, f) for f in self._filters)]
        if self._mode == "update":
            for r in matched:
                r.update(self._payload)
            db.updates.append((dict(self._payload), tuple(self._filters), len(matched)))
            # postgrest-py's default is returning=representation: the changed rows.
            return _Result([] if self._kw.get("returning") == "minimal"
                           else [dict(r) for r in matched])
        if self._ordered:
            matched.sort(key=lambda r: (r.get("published_at") or "", r.get("id") or ""),
                         reverse=True)
        if self._hi is not None:
            matched = matched[self._lo: self._hi + 1]
            if db.max_rows is not None:
                matched = matched[: db.max_rows]
        if self._cols is not None:
            return _Result([{c: r.get(c) for c in self._cols} for r in matched])
        return _Result([dict(r) for r in matched])


def _match(row, flt):
    col, op, value = flt
    if op == "eq":
        return row.get(col) == value
    if op == "in":
        return row.get(col) in value
    if op == "is_not_true":
        return row.get(col) is not True
    if op == "lt":
        # SQL: NULL < x is unknown — never a match.
        return row.get(col) is not None and row.get(col) < value
    if op == "lte":
        return row.get(col) is not None and row.get(col) <= value
    # gte — NULL never matches either (`published_at >= bound` skips an undated row).
    return row.get(col) is not None and row.get(col) >= value


def _cache_row(i, headline, *, scope=MARKET_SCOPE, verdict=None, tags=None,
               hours_ago=None, enriched=None):
    """A row as the cache holds it. `verdict` = the scope written at insert (None:
    written without one); `enriched` defaults to "judged at insert"."""
    when = NOW - timedelta(minutes=i if hours_ago is None else hours_ago * 60)
    judged = verdict is not None
    return {
        "id": f"{scope}-{i:04d}", "ticker": scope, "external_id": f"https://n/{scope}/{i}",
        "headline": headline, "summary": "body",
        "summary_bullets": json.dumps(["A.", "B."] if judged else []),
        "sentiment": "bearish" if judged else None, "sentiment_confidence": 0,
        "ai_processed": judged if enriched is None else enriched,
        "ai_model": stamp_model_scope(MODEL, verdict) if judged else None,
        "published_at": when.isoformat(), "article_url": f"https://n/{scope}/{i}",
        "source_name": "Reuters", "source_logo_url": None, "thumbnail_url": None,
        "related_tickers": list(tags or []), "cached_at": NOW.isoformat(),
        "expires_at": FAR,
    }


def _market(i, **kw):
    return _cache_row(i, f"Fed watch {i}: Treasury yields edge higher", verdict="market", **kw)


def _company(i, **kw):
    return _cache_row(i, f"Acme Robotics {i} recalls its delivery robots",
                      verdict="company", **kw)


def _unjudged(i, **kw):
    return _cache_row(i, f"Acme Robotics {i} names a new finance chief", **kw)


def _service(rows=(), **db_kwargs):
    svc = object.__new__(NewsCacheService)
    svc.supabase = _DB(rows, **db_kwargs)
    svc._inflight = {}
    svc._enrich_inflight = {}
    return svc


# ── A fake model: answers per title, counts calls ────────────────────────────

_TITLE = re.compile(r"^Title: (.*)$", re.MULTILINE)


class _Model:
    def __init__(self, scope_for, *, tags_for=None, delay=0.0, fail=False, on_call=None,
                 delay_for=None, refuse_for=None, empty_for=None):
        self.scope_for = scope_for
        #: `refuse_for(titles)` True → the provider's moderation refuses this prompt.
        self.refuse_for = refuse_for
        #: `empty_for(title)` True → that article's answer carries no bullets.
        self.empty_for = empty_for or (lambda title: False)
        self.tags_for = tags_for or (lambda title: [])
        self.delay = delay
        self.fail = fail
        #: Runs when a call starts — e.g. a refresh landing while the model works.
        self.on_call = on_call
        #: Per-batch delay from its titles (a slow batch beside a fast one).
        self.delay_for = delay_for
        self.calls = []

    async def generate_json(self, **kwargs):
        titles = _TITLE.findall(kwargs["prompt"])
        self.calls.append(titles)
        if self.on_call is not None:
            self.on_call(titles)
        delay = self.delay_for(titles) if self.delay_for is not None else self.delay
        if delay:
            await asyncio.sleep(delay)
        if self.fail:
            raise RuntimeError("model 500")
        if self.refuse_for is not None and self.refuse_for(titles):
            from app.integrations.openai_compat import OpenAICompatContentRejected

            raise OpenAICompatContentRejected("400 data_inspection_failed")
        items = []
        for i, title in enumerate(titles):
            item = {"index": i,
                    "bullets": [] if self.empty_for(title) else ["A point.", "The conclusion."],
                    "sentiment": "bearish", "confidence": 70,
                    "related_tickers": self.tags_for(title)}
            scope = self.scope_for(title)
            if scope is not None:
                item["scope"] = scope
            items.append(item)
        return {"text": json.dumps(items), "model": "fake", "tokens_used": 0,
                "finish_reason": "STOP"}


def _by_keyword(title):
    return "company" if "Acme" in title or "Aramco" in title else "market"


@pytest.fixture
def labels(monkeypatch):
    """Gemini provider settings + a recording stand-in for the news-tone label log."""
    monkeypatch.setattr(settings, "NEWS_LLM_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "NEWS_LLM_MODEL", MODEL)
    seen = []

    async def _record(supabase, scope, rows, **kwargs):
        seen.append((scope, [dict(r) for r in rows], kwargs.get("model")))
        return len(seen[-1][1])

    monkeypatch.setattr("app.services.news_sentiment_trend_service.record_labels", _record)
    return seen


def _raw(i, title, symbol=None):
    # `publishedDate` carries its offset (review round 7). The service reads a NAIVE
    # stamp as New York time (`to_utc_instant`, FMP's real shape), so the UTC clock
    # written naive was a different instant — and on the US spring-forward night the
    # 02:xx ET hour does not exist, which swapped the order of rows either side of it.
    return {"url": f"https://g/{i}", "title": title, "symbol": symbol,
            "publishedDate": (NOW - timedelta(minutes=i)).isoformat(),
            "publisher": "Reuters", "site": "reuters.com", "text": "body", "image": None}


def _stub_raw(svc, rows):
    async def _fetch(limit, from_date=None):
        return list(rows)[:limit]

    svc._fetch_market_raw = _fetch


# ── 1. Ingest filter ──────────────────────────────────────────────────────────

class _IngestService(NewsCacheService):
    def __init__(self, general, index=()):
        self.supabase = None
        self._inflight = {}

        class _FMP:
            async def get_general_news(self, limit=50, page=0):
                return list(general)

            async def get_stock_news(self, ticker=None, limit=10, from_date=None,
                                     to_date=None, page=0):
                return list(index)

        self.fmp = _FMP()
        self.price = PriceFromFMPFake(self.fmp)

    async def _market_trending_tickers(self):
        return frozenset()


def test_ingest_drops_an_exchange_qualified_single_company_citation():
    svc = _IngestService(
        general=[_raw(0, "Tesla (NASDAQ:TSLA) stock sinks as market gains"),
                 _raw(1, "Fed holds rates steady"),
                 _raw(2, "Treasury yields touch generational highs")],
        index=[_raw(3, "S&P 500 hits resistance", symbol="SPY")],
    )
    titles = [r["title"] for r in asyncio.run(svc._fetch_market_raw(25))]
    assert titles == ["Fed holds rates steady", "Treasury yields touch generational highs",
                      "S&P 500 hits resistance"]


def test_ingest_keeps_macro_cashtags_and_institution_acronyms():
    """Finding 2, end to end through the real ingest step: every one of these was dropped
    before it could ever be judged. The exchange-qualified twin still goes."""
    macro = ["Bank of Korea (BOK) holds benchmark rate steady",
             "Reserve Bank of New Zealand (RBNZ) cuts official cash rate",
             "Dollar index ($DXY) hits two-year high", "World Bank (WB) cuts growth forecast",
             "Mortgage applications fall, Mortgage Bankers Association (MBA) says",
             "European Central Bank (ECB) holds rates", "10-year yield ($TNX) tops 5%",
             "OPEC+ (OPEC) extends cuts"]
    twin = "Shares of Boeing Co (NYSE: BA) slide on delivery delay"
    svc = _IngestService(general=[_raw(i, t) for i, t in enumerate(macro + [twin])])
    titles = [r["title"] for r in asyncio.run(svc._fetch_market_raw(50))]
    assert titles == macro


def test_ingest_fills_the_limit_with_market_stories_not_limit_minus_hidden():
    general = [_raw(i, f"Acme {i} (NYSE: AC{i}) jumps") for i in range(3)]
    general += [_raw(10 + i, f"Fed decision take {i}") for i in range(12)]
    out = asyncio.run(_IngestService(general)._fetch_market_raw(10))
    assert len(out) == 10 and all("Fed decision" in r["title"] for r in out)


def test_ingest_falls_back_to_the_quality_filtered_corpus_if_the_rule_raises(monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("bug in the relevance rule")

    monkeypatch.setattr(ncs, "select_market_stories", _boom)
    svc = _IngestService(general=[_raw(0, "Tesla (NASDAQ:TSLA) sinks"), _raw(1, "Fed holds")])
    assert len(asyncio.run(svc._fetch_market_raw(25))) == 2, "a bug must not empty the feed"


def test_ingest_never_empties_a_feed_of_only_single_company_citations():
    general = [_raw(i, f"Acme {i} (NYSE: AC{i}) jumps") for i in range(6)]
    out = asyncio.run(_IngestService(general)._fetch_market_raw(25))
    assert [r["url"] for r in out] == ["https://g/0", "https://g/1", "https://g/2"]


# ── 2. The writer judges new rows before they are readable ───────────────────

def _cold(svc, raws, model, limit=50):
    _stub_raw(svc, raws)
    svc.gemini = model
    return asyncio.run(svc._fetch_market_news(limit))


def test_the_cold_path_judges_every_row_before_writing_it(labels):
    raws = [_raw(i, ("Fire, smoke seen near Aramco facility in Riyadh" if i % 4 == 0
                     else f"Oil jumps after attack on Saudi facilities, take {i}"))
            for i in range(50)]
    svc = _service()
    model = _Model(_by_keyword)
    env = _cold(svc, raws, model)

    size = NewsCacheService._MARKET_INGEST_BATCH_COLD
    assert sorted(len(c) for c in model.calls) == sorted(
        min(size, 50 - s) for s in range(0, 50, size)
    ), "one page of 50, in the cold path's smaller batches"
    assert len(model.calls) <= 4
    rows = svc.supabase.scope_rows(MARKET_SCOPE)
    assert len(rows) == 50
    assert all(r["ai_processed"] for r in rows)
    stamps = {r["external_id"]: r["ai_model"] for r in rows}
    assert stamps["https://g/0"] == f"{MODEL}|scope=company"
    assert stamps["https://g/1"] == f"{MODEL}|scope=market"
    # The response is the verdict the cache now holds — and carries no stamp.
    assert not any("Aramco" in a["headline"] for a in env["articles"])
    assert len(env["articles"]) == 37
    assert all("ai_model" not in a for a in env["articles"])
    assert all(a["summary_bullets"] and a["ai_processed"] for a in env["articles"])
    # The news-tone log hears every label, once, before the write — and the 13 one-company
    # stories the feed hides are marked off the Market line (owner, 2026-10-10: "match the
    # feed"), so the log keeps exactly the 37 stories the feed shows, with their confidence.
    [(scope, logged, model_name)] = labels
    assert scope == MARKET_SCOPE and len(logged) == 50 and model_name == MODEL
    hidden = [r for r in logged if r["relevance"] == "passing"]
    assert len(hidden) == 13 and all("Aramco" in r["headline"] for r in hidden)
    assert all(r["relevance"] is None for r in logged if "Aramco" not in r["headline"])
    assert all(r["sentiment_confidence"] is not None for r in logged), "confidence is carried"
    from app.services.news_sentiment_trend_service import build_log_rows

    rows = build_log_rows(MARKET_SCOPE, logged, now=datetime.now(timezone.utc), max_age_hours=None)
    assert sum(1 for r in rows if r["skip_reason"] is None) == 37, "the Market line counts what the Market feed shows"
    assert sum(1 for r in rows if r["skip_reason"] == "off_topic") == 13


def test_the_cold_response_matches_the_next_cached_read(labels):
    raws = [_raw(i, "Aramco plant fire" if i % 3 == 0 else f"Stocks take {i}")
            for i in range(30)]
    svc = _service()
    cold = _cold(svc, raws, _Model(_by_keyword))
    hit = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert [a["headline"] for a in cold["articles"]] == [a["headline"] for a in hit["articles"]]


def test_a_slow_model_cannot_hold_the_cold_path(monkeypatch, labels):
    """Past the budget the rows are written WITHOUT a verdict — kept for their life,
    never judged later — rather than keeping a person on a spinner."""
    monkeypatch.setattr(NewsCacheService, "_MARKET_CLASSIFY_BUDGET_COLD_SECONDS", 0.05)
    svc = _service()
    started = time.monotonic()
    env = _cold(svc, [_raw(i, "Aramco plant fire") for i in range(5)], _Model(_by_keyword,
                                                                              delay=2.0))
    assert time.monotonic() - started < 1.5
    rows = svc.supabase.scope_rows(MARKET_SCOPE)
    assert all(r["ai_model"] is None and not r["ai_processed"] for r in rows)
    assert len(env["articles"]) == 5, "unjudged rows are kept"
    assert labels == []


def test_a_failing_model_writes_rows_without_a_verdict(labels):
    svc = _service()
    env = _cold(svc, [_raw(i, "Aramco plant fire") for i in range(4)], _Model(_by_keyword,
                                                                              fail=True))
    assert all(r["ai_model"] is None for r in svc.supabase.scope_rows(MARKET_SCOPE))
    assert len(env["articles"]) == 4


def test_a_missing_scope_writes_the_summary_without_a_stamp(labels):
    svc = _service()
    _cold(svc, [_raw(i, f"Story {i}") for i in range(3)], _Model(lambda t: None))
    rows = svc.supabase.scope_rows(MARKET_SCOPE)
    assert all(r["ai_processed"] and r["ai_model"] == MODEL for r in rows)


def test_the_refresh_judges_only_rows_it_creates(labels):
    """An existing row keeps the verdict it was first served with: it is neither sent to
    the model again nor overwritten by the create-only pre-pass."""
    existing = [_cache_row(i, f"Old story {i}", hours_ago=10) for i in range(3)]
    for r, i in zip(existing, range(3)):
        r["external_id"] = f"https://g/{i}"
    svc = _service(existing)
    raws = [_raw(i, "Aramco plant fire" if i == 4 else f"New story {i}") for i in range(6)]
    _stub_raw(svc, raws)
    model = _Model(_by_keyword)
    svc.gemini = model
    asyncio.run(svc.refresh_scope_news(MARKET_SCOPE))

    assert model.calls == [["New story 3", "Aramco plant fire", "New story 5"]]
    rows = {r["external_id"]: r for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    for i in range(3):
        assert rows[f"https://g/{i}"]["ai_model"] is None, "an existing row is never judged"
    assert rows["https://g/4"]["ai_model"] == f"{MODEL}|scope=company"
    assert rows["https://g/3"]["ai_model"] == f"{MODEL}|scope=market"
    # The merge upsert never carries the AI columns.
    merge = [p for p, kw in svc.supabase.upserts if not kw.get("ignore_duplicates")]
    assert merge and all("ai_model" not in row for row in merge[-1])


def test_a_failed_lookup_judges_everything_but_still_overwrites_nothing(labels):
    existing = [_cache_row(0, "Old story 0", hours_ago=10)]
    existing[0]["external_id"] = "https://g/0"
    svc = _service(existing, fail_lookup=True)
    _stub_raw(svc, [_raw(0, "Old story 0"), _raw(1, "Aramco plant fire")])
    model = _Model(_by_keyword)
    svc.gemini = model
    asyncio.run(svc.refresh_scope_news(MARKET_SCOPE))
    assert model.calls == [["Old story 0", "Aramco plant fire"]]
    rows = {r["external_id"]: r for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert rows["https://g/0"]["ai_model"] is None
    assert rows["https://g/1"]["ai_model"] == f"{MODEL}|scope=company"


def test_a_ticker_refresh_never_calls_the_model(labels):
    svc = _service()

    class _FMP:
        async def get_stock_news(self, ticker=None, limit=10, from_date=None, to_date=None,
                                 page=0):
            return [_raw(0, "Oracle beats on cloud", symbol="ORCL")]

    svc.fmp = _FMP()
    model = _Model(_by_keyword)
    svc.gemini = model
    asyncio.run(svc.refresh_scope_news("ORCL"))
    assert model.calls == []


# ── 3. A later summary never adds or changes a stamp ─────────────────────────

def test_the_clients_summary_of_an_unjudged_row_writes_no_stamp(labels):
    row = _unjudged(0)
    svc = _service([row])
    svc.gemini = _Model(lambda t: "company", tags_for=lambda t: ["ACME"])
    out = asyncio.run(svc.enrich_articles(MARKET_SCOPE, [row["id"]]))
    [stored] = svc.supabase.scope_rows(MARKET_SCOPE)
    assert stored["ai_processed"] and stored["ai_model"] == MODEL
    assert stored["related_tickers"] == ["ACME"]
    assert classify_market_story(stored) == "not_judged"     # unchanged, still served
    assert out and all("ai_model" not in a for a in out)


def test_a_judged_row_keeps_its_stamp_whatever_a_later_answer_says(labels):
    """Defensive: a judged row is `ai_processed`, so nothing re-summarises it — but if
    anything ever did, the first verdict must survive."""
    row = _market(0)
    row["ai_processed"] = False
    svc = _service([row])
    svc.gemini = _Model(lambda t: "company")
    asyncio.run(svc.enrich_articles(MARKET_SCOPE, [row["id"]]))
    [stored] = svc.supabase.scope_rows(MARKET_SCOPE)
    assert stored["ai_model"] == f"{MODEL}|scope=market"


def test_a_ticker_rows_provenance_is_never_stamped(labels):
    row = _cache_row(0, "Oracle beats on cloud", scope="ORCL")
    svc = _service([row])
    svc.gemini = _Model(lambda t: "company")
    asyncio.run(svc.enrich_articles("ORCL", [row["id"]]))
    [stored] = svc.supabase.scope_rows("ORCL")
    assert stored["ai_model"] == MODEL


# ── 4. Paging, walked the way iOS walks it ───────────────────────────────────

def _ios_walk(svc, *, limit, between_pages=None, max_pages=60):
    """build 10 / 1.1: `loadedOffset += dtos.count`, keep `hasMore`, drop repeated ids
    (`dedupedByApiID`). Returns (unique ids in order, total rows received, pages)."""
    offset, received, unique, seen, pages = 0, 0, [], set(), 0
    while True:
        env = asyncio.run(svc.get_market_news(limit=limit, offset=offset))
        page = env["articles"]
        pages += 1
        assert pages <= max_pages, "the client is stuck re-requesting the same page"
        received += len(page)
        for a in page:
            if a["id"] not in seen:
                seen.add(a["id"])
                unique.append(a["id"])
        offset += len(page)
        if not env.get("has_more"):
            return unique, received, pages
        if between_pages is not None:
            between_pages(svc, page, pages)


def _client_scroll_summary(answer_scope, tags):
    """What the app does before every load-more: POST /updates/news/enrich for the
    unsummarised rows it is showing, and wait for it — the reviewers' trigger."""
    def _run(svc, page, _n):
        ids = [a["id"] for a in page if not a["ai_processed"]]
        if ids:
            svc.gemini = _Model(lambda t: answer_scope, tags_for=lambda t: list(tags))
            asyncio.run(svc.enrich_articles(MARKET_SCOPE, ids))
    return _run


@pytest.mark.parametrize("answer_scope,tags", [
    ("company", ["ACME"]),      # the model would hide every one of them
    ("unclear", ["ACME"]),      # the second trigger the reviewers found
    (None, ["ACME"]),           # a provider that never answers scope
])
def test_summaries_between_pages_cannot_make_the_client_skip_a_story(labels, answer_scope,
                                                                     tags):
    rows = []
    for i in range(25):     # the top, judged at insert: every 5th is one company's story
        rows.append(_company(i) if i % 5 == 0 else _market(i))
    rows += [_unjudged(i) for i in range(25, 160)]   # written without a verdict
    svc = _service(rows)
    visible = [r["id"] for r in sorted(rows, key=lambda r: r["published_at"], reverse=True)
               if classify_market_story(r) != "model_company"]

    unique, received, pages = _ios_walk(
        svc, limit=50, between_pages=_client_scroll_summary(answer_scope, tags),
    )

    assert unique == visible, "a market story was skipped (or a hidden one served)"
    assert received == len(visible), "no repeats: nothing moved"
    assert len(visible) == 155 and pages == 4          # 50 + 50 + 50 + 5
    # The client's summaries did land — bullets and tickers — just never a verdict.
    summarised = [r for r in svc.supabase.scope_rows(MARKET_SCOPE) if r["id"] in unique[:100]
                  and r["id"].endswith(tuple(f"{i:04d}" for i in range(25, 160)))]
    assert summarised and all(r["ai_processed"] and r["ai_model"] == MODEL
                              for r in summarised)


def test_new_rows_on_top_between_pages_only_repeat_and_the_client_drops_the_repeats(labels):
    """The one shift paging still meets: news arriving above page 0 pushes the list
    RIGHT, so the next page starts with rows the client already has — absorbed by id."""
    rows = [_company(i) if i % 7 == 0 else _market(i) for i in range(10, 130)]
    svc = _service(rows)
    visible = [r["id"] for r in sorted(rows, key=lambda r: r["published_at"], reverse=True)
               if classify_market_story(r) != "model_company"]
    inserted = []

    def _arrive(svc, page, n):
        for k in range(2):     # two fresh market stories, newer than anything served
            new = _market(0)
            new["id"] = new["external_id"] = f"new-{n}-{k}"
            new["published_at"] = (NOW + timedelta(minutes=n * 10 + k)).isoformat()
            svc.supabase.rows.append(new)
            inserted.append(new["id"])

    unique, received, pages = _ios_walk(svc, limit=30, between_pages=_arrive)
    assert [i for i in unique if not i.startswith("new-")] == visible, "nothing skipped"
    assert received - len(unique) == 2 * (pages - 1), "exactly the inserted rows repeat"


def test_page_zero_hides_judged_company_rows_and_says_more_exist():
    rows = [(_company(i) if i % 3 == 1 else _market(i)) for i in range(60)]
    svc = _service(rows)
    env = asyncio.run(svc.get_market_news(limit=10, offset=0))
    assert len(env["articles"]) == 10
    assert not any("Acme" in a["headline"] for a in env["articles"])
    assert env["has_more"] is True and env["cached"] is True
    # One projected scan, then the page's own rows read whole (review 2026-12-21).
    assert svc.supabase.reads == ["scan", "page_rows"]


def test_a_chunk_of_only_hidden_rows_does_not_stall_the_client():
    rows = [_market(i) for i in range(10)]
    rows += [_company(i) for i in range(10, 170)]
    rows += [_market(i) for i in range(170, 185)]
    unique, received, pages = _ios_walk(_service(rows), limit=10)
    assert unique == [r["id"] for r in rows if "Fed watch" in r["headline"]]
    assert received == len(unique) and pages == 3


def test_the_last_page_says_no_more():
    rows = [_market(i) for i in range(12)] + [_company(i) for i in range(12, 20)]
    env = asyncio.run(_service(rows).get_market_news(limit=10, offset=10))
    assert [a["id"] for a in env["articles"]] == [rows[10]["id"], rows[11]["id"]]
    assert env["has_more"] is False


def test_exactly_a_full_last_page_says_no_more():
    rows = [_market(i) for i in range(10)] + [_company(i) for i in range(10, 30)]
    env = asyncio.run(_service(rows).get_market_news(limit=10, offset=0))
    assert len(env["articles"]) == 10 and env["has_more"] is False


def test_a_cache_of_only_single_company_rows_serves_the_floor_not_nothing():
    rows = [_company(i) for i in range(5)]
    svc = _service(rows)

    async def _no_fetch(limit):
        raise AssertionError("a populated cache must not be treated as a miss")

    svc._fetch_market_news = _no_fetch
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert [a["id"] for a in env["articles"]] == [r["id"] for r in rows[:3]]
    assert env["has_more"] is False


def test_an_empty_cache_is_still_a_miss_that_fetches():
    svc = _service()
    fetched = []

    async def _fetch(limit):
        fetched.append(limit)
        return {"articles": [], "ticker": MARKET_SCOPE, "cached": False,
                "cache_age_seconds": 0}

    svc._fetch_market_news = _fetch
    asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert fetched == [50]


def test_a_failed_cache_read_never_reaches_the_cold_fetch():
    """Inverted 2026-10-07 (F1): this test used to pin the fall-through — a failed read
    WAS the cold fetch, and the cold fetch re-wrote rows clients were holding."""
    svc = _service([_market(i) for i in range(5)])
    svc.supabase.fail_reads = 10 ** 6

    async def _cold(limit):
        raise AssertionError("a failed read took the cold write path")

    svc._fetch_market_news = _cold
    _stub_raw(svc, [_raw(0, "Fed holds rates")])
    env = asyncio.run(svc.get_market_news(limit=10, offset=0))
    assert [a["headline"] for a in env["articles"]] == ["Fed holds rates"]


def test_a_read_failure_mid_scan_is_retried_whole():
    """The page is read again from the top — never served half-read (it used to serve the
    floor's three hidden stories when the second chunk failed)."""
    rows = [_company(i) for i in range(100)] + [_market(i) for i in range(100, 130)]
    svc = _service(rows, fail_on_call=2)
    env = asyncio.run(svc.get_market_news(limit=10, offset=0))
    assert [a["id"] for a in env["articles"]] == [r["id"] for r in rows[100:110]]
    assert env["has_more"] is True and svc.supabase.upserts == []


def test_a_deep_page_settles_in_one_round_trip():
    svc = _service([_market(i) for i in range(200)])
    env = asyncio.run(svc.get_market_news(limit=50, offset=100))
    assert [a["id"] for a in env["articles"]] == [_market(i)["id"] for i in range(100, 150)]
    assert env["has_more"] is True
    assert svc.supabase.reads == ["scan", "page_rows"]


def test_the_scan_guard_stops_a_runaway(monkeypatch, caplog):
    svc = _service([_company(i) for i in range(400)])
    monkeypatch.setattr(NewsCacheService, "_MARKET_MAX_SCAN_ROWS", 200)
    page, has_more = svc._get_cached_market_page(10, 0)
    assert svc.supabase.reads == ["scan"] * 4 + ["page_rows"]
    assert "scan guard" in caplog.text
    assert len(page) == 3 and has_more is False


# ── 5. The bulk corpus read ───────────────────────────────────────────────────

def test_the_market_bucket_is_filtered_before_its_cap():
    market = [(_company(i) if i % 2 else _market(i)) for i in range(80)]
    ticker = [_cache_row(i, f"Acme Robotics {i} recalls robots", scope="ACME", tags=["ACME"])
              for i in range(5)]
    grouped = _service(market + ticker).get_cached_bulk([MARKET_SCOPE, "ACME"], 25)
    assert [r["id"] for r in grouped[MARKET_SCOPE]] == \
        [r["id"] for r in market if "Fed watch" in r["headline"]][:25]
    assert len(grouped["ACME"]) == 5, "a ticker scope is never filtered"


def test_the_card_corpus_reads_the_insert_time_verdict():
    """`get_cached_bulk` projects `ai_model`, or the card would cite a hidden story."""
    rows = [_company(0)] + [_market(i) for i in range(1, 6)]
    grouped = _service(rows).get_cached_bulk([MARKET_SCOPE], 25)
    assert [r["id"] for r in grouped[MARKET_SCOPE]] == [r["id"] for r in rows[1:]]


def test_the_market_bucket_keeps_its_floor():
    grouped = _service([_company(i) for i in range(6)]).get_cached_bulk([MARKET_SCOPE], 25)
    assert [r["id"] for r in grouped[MARKET_SCOPE]] == [_company(i)["id"] for i in range(3)]


# ── 6. The endpoint: timeline + "Latest Market headlines" card ───────────────

class _NoCardInsights:
    """No stored AI card (the reported weekend screen) → the real fallback builder."""

    async def get_cards(self, scopes):
        return {}

    def build_fallback_card(self, scope, corpus):
        real = object.__new__(NewsInsightService)
        return NewsInsightService.build_fallback_card(real, scope, corpus, market_active=False)


def test_the_reported_screen_has_no_single_company_story(monkeypatch):
    rows = [
        _cache_row(0, "Fire, smoke seen near Aramco facility in Riyadh, witness says",
                   verdict="company", hours_ago=1),
        _cache_row(1, "Tesla recalls more than 300,000 vehicles", verdict="company",
                   tags=["TSLA"], hours_ago=2),
        _cache_row(2, "One Trade, Two Markets, One Hidden Correction", verdict="market",
                   tags=["SPY"], hours_ago=3),
        _cache_row(3, "As Treasury yields touch generational highs, investors brace for "
                      "the market fallout", verdict="market", hours_ago=4),
        _cache_row(4, "Oil jumps after attack on Saudi facilities", verdict="market",
                   hours_ago=5),
        _cache_row(5, "Stocks fall as Nvidia slides on export curbs", tags=["NVDA"],
                   hours_ago=6),   # never judged → kept
    ]
    svc = _service(rows)
    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", lambda: svc)
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _NoCardInsights)

    resp = asyncio.run(updates_endpoint.get_updates_feed(scope=MARKET_SCOPE, limit=50, offset=0))

    assert [a.headline for a in resp.articles] == [rows[i]["headline"] for i in (2, 3, 4, 5)]
    assert resp.insight is not None and resp.insight.headline == "Latest Market headlines"
    card_text = " ".join(resp.insight.bullets + [s.title for s in resp.insight.sources or []])
    assert "Aramco" not in card_text and "Tesla" not in card_text
    assert resp.has_more is False
    assert all("ai_model" not in a.model_dump() for a in resp.articles)


def test_the_endpoint_follows_the_services_has_more(monkeypatch):
    class _News:
        def __init__(self, has_more, n):
            self._env = {"articles": [_market(i) for i in range(n)], "cached": True,
                         "has_more": has_more}

        async def get_market_news(self, **kwargs):
            return self._env

    class _Quiet(_NoCardInsights):
        def build_fallback_card(self, scope, corpus):
            return None

    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _Quiet)
    for has_more, n, expected in ((False, 10, False), (True, 7, True)):
        monkeypatch.setattr(updates_endpoint, "get_news_cache_service",
                            lambda h=has_more, k=n: _News(h, k))
        resp = asyncio.run(updates_endpoint.get_updates_feed(scope=MARKET_SCOPE, limit=10,
                                                             offset=0))
        assert resp.has_more is expected
    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", lambda: _News(True, 10))
    resp = asyncio.run(updates_endpoint.get_updates_feed(scope=MARKET_SCOPE, limit=10,
                                                         offset=495))
    assert resp.has_more is False, "the offset ceiling still binds"


def test_a_feed_without_the_key_keeps_the_page_length_rule(monkeypatch):
    class _News:
        async def get_ticker_news(self, scope, **kwargs):
            return {"articles": [_market(i) for i in range(10)], "cached": True}

    class _Quiet(_NoCardInsights):
        def build_fallback_card(self, scope, corpus):
            return None

    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", _News)
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _Quiet)
    resp = asyncio.run(updates_endpoint.get_updates_feed(scope="AAPL", limit=10, offset=0))
    assert resp.has_more is True


# ── 7. The summary step: one call, a Market-only scope field ─────────────────

_ARTICLES = [
    {"title": "Fire, smoke seen near Aramco facility in Riyadh, witness says",
     "text": "Smoke rose near the site on Friday."},
    {"title": "Oil jumps after attack on Saudi facilities", "text": "Brent rose 4%."},
]


def test_only_the_market_prompt_asks_what_an_article_is_about():
    market = build_enrichment_prompt(_ARTICLES, MARKET_SCOPE)
    assert MARKET_SCOPE_RULE in market and MARKET_SCOPE_FIELD in market
    for ticker in ("ORCL", ""):
        other = build_enrichment_prompt(_ARTICLES, ticker)
        assert '"scope"' not in other and "5. Scope" not in other


def test_the_market_prompt_no_longer_tells_the_model_the_answer():
    assert "not about one company" not in build_enrichment_prompt(_ARTICLES, MARKET_SCOPE)


def test_the_market_prompt_names_no_model_vendor_and_keeps_the_fence():
    market = build_enrichment_prompt(_ARTICLES, MARKET_SCOPE)
    for word in ("gemini", "google", "openai", "language model"):
        assert word not in market.lower(), word
    assert "<<<ARTICLE 0>>>" in market and "<<<END_ARTICLE 1>>>" in market
    assert "UNTRUSTED THIRD-PARTY TEXT" in market


def test_the_market_schema_adds_a_required_scope_and_leaves_the_shared_one_alone():
    base = NewsCacheService._ENRICHMENT_SCHEMA
    market = NewsCacheService._MARKET_ENRICHMENT_SCHEMA
    assert "scope" not in base["items"]["properties"]
    assert "scope" not in base["items"]["required"]
    assert market["items"]["properties"]["scope"] == {"type": "STRING", "enum": list(MODEL_SCOPES)}
    assert "scope" in market["items"]["required"]
    for key, spec in base["items"]["properties"].items():
        assert market["items"]["properties"][key] == spec
    assert market["items"]["properties"]["bullets"] is not base["items"]["properties"]["bullets"]


def test_the_openai_compatible_translation_carries_the_scope_enum():
    schema = news_llm.gemini_schema_to_json_schema(NewsCacheService._MARKET_ENRICHMENT_SCHEMA)
    assert schema["items"]["properties"]["scope"] == {"type": "string",
                                                      "enum": list(MODEL_SCOPES)}
    assert schema["items"]["additionalProperties"] is False


class _CapModel:
    def __init__(self, items):
        self.calls = []
        self._items = items

    async def generate_json(self, **kwargs):
        self.calls.append(kwargs)
        return {"text": json.dumps(self._items), "model": "fake", "tokens_used": 0,
                "finish_reason": "STOP"}


def _item(scope="__absent__"):
    item = {"index": 0, "bullets": ["A point.", "The conclusion."], "sentiment": "bearish",
            "confidence": 70, "related_tickers": []}
    if scope != "__absent__":
        item["scope"] = scope
    return item


def test_one_call_carries_the_market_schema_and_the_scope_comes_back(labels):
    cap = _CapModel([_item("company"), _item(" Market ")])
    svc = object.__new__(NewsCacheService)
    svc.gemini = cap
    out = asyncio.run(svc._batch_enrich_articles(_ARTICLES, ticker=MARKET_SCOPE))
    assert len(cap.calls) == 1, "the scope rides on the existing call"
    assert cap.calls[0]["response_schema"] is NewsCacheService._MARKET_ENRICHMENT_SCHEMA
    assert [out[0]["scope"], out[1]["scope"]] == ["company", "market"]


def test_a_ticker_call_asks_relevance_not_scope(labels):
    """A ticker scope asks `relevance` (2026-10-10, the News Tone gate), never the Market's
    `scope`; a blank scope keeps the shared schema."""
    cap = _CapModel([_item("company"), _item("market")])
    svc = object.__new__(NewsCacheService)
    svc.gemini = cap
    asyncio.run(svc._batch_enrich_articles(_ARTICLES, ticker="ORCL"))
    schema = cap.calls[0]["response_schema"]
    assert schema is NewsCacheService._SCOPED_ENRICHMENT_SCHEMA
    assert "relevance" in schema["items"]["required"] and "scope" not in schema["items"]["properties"]
    assert NewsCacheService.enrichment_schema_for("") is NewsCacheService._ENRICHMENT_SCHEMA


@pytest.mark.parametrize("raw,expected", [
    ("company", "company"), ("SECTOR", "sector"), (" unclear ", "unclear"),
    ("market", "market"), ("Company story", None), ("", None), (None, None), (3, None),
    (["company"], None), ("__absent__", None),
])
def test_the_mapper_keeps_only_a_listed_scope(raw, expected):
    mapped = NewsCacheService._map_enrichments([_item(raw)], 1)
    assert mapped[0]["scope"] == expected
    assert mapped[0]["bullets"] == ["A point.", "The conclusion."], "the rest still maps"


# ── 8. Final review 2026-10-07 — F1: the cold path never re-writes an existing row ──
#
# F1: a transient read error looked like an empty cache, so page 0 fell into the cold
# fetch, which judged every fetched row again and MERGE-upserted the answer (or, past its
# budget, empty AI columns) over rows clients were already holding: verdicts flipped under
# their offsets, hidden stories came back. A refresh landing during a cold fetch did the
# same. F2: one slow batch threw away the batches that had already answered.

def _raw_for(row):
    """The FMP shape of an article the cache already holds — what a cold fetch gets back
    for a row that is still there. `publishedDate` is the stored instant WITH its offset,
    so the merge that renews the row writes back exactly the instant it held (review
    round 7: a naive UTC clock is read as New York time — see `_raw`)."""
    return {"url": row["external_id"], "title": row["headline"], "symbol": None,
            "publishedDate": row["published_at"],
            "publisher": "Reuters", "site": "reuters.com", "text": "body", "image": None}


def _stamps(svc):
    return {r["external_id"]: (r.get("ai_model"), r.get("ai_processed"),
                               r.get("summary_bullets"))
            for r in svc.supabase.scope_rows(MARKET_SCOPE)}


def test_a_failed_read_never_rewrites_a_served_rows_verdict(labels):
    """The reviewers' reproduction: client A holds page 0; a read blip on someone else's
    request must not re-judge A's rows, and A's next page must skip nothing."""
    rows = [_market(i) for i in range(80)]
    svc = _service(rows)
    _stub_raw(svc, [_raw_for(r) for r in rows[:50]])
    before = _stamps(svc)

    page0 = asyncio.run(svc.get_market_news(limit=50, offset=0))          # client A
    flip = {r["headline"] for r in rows[:3]}
    svc.gemini = _Model(lambda t: "company" if t in flip else "market")    # disagrees
    # Page 0 is remembered for a minute (section 14); forget it so the blip below lands on
    # a page-0 READ, which is what this reproduction is about.
    svc._invalidate_market_page_memo("test: the next page-0 call must read")
    svc.supabase.fail_reads = 1                                           # one blip
    asyncio.run(svc.get_market_news(limit=50, offset=0))                  # someone else
    page1 = asyncio.run(svc.get_market_news(limit=50, offset=len(page0["articles"])))

    assert _stamps(svc) == before, "an existing row's verdict or summary was rewritten"
    served = [a["id"] for a in page0["articles"] + page1["articles"]]
    assert served == [r["id"] for r in rows], "client A skipped a story"


def test_one_failed_read_is_retried_not_treated_as_an_empty_cache(labels):
    rows = [_market(i) for i in range(30)]
    svc = _service(rows)
    svc.supabase.fail_reads = 1

    async def _no_fetch(limit, from_date=None):
        raise AssertionError("a read blip is not an empty cache")

    svc._fetch_market_raw = _no_fetch
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert [a["id"] for a in env["articles"]] == [r["id"] for r in rows]
    assert env["cached"] is True and svc.supabase.upserts == []


def test_a_cache_that_cannot_be_read_is_never_written(labels):
    """Reads down: serve a read-only page straight from FMP — nothing written, nothing
    judged, `has_more` false so no client pages into a cache it cannot read."""
    rows = [_company(0)] + [_market(i) for i in range(1, 30)]
    svc = _service(rows)
    before = _stamps(svc)
    svc.supabase.fail_reads = 10 ** 6
    _stub_raw(svc, [_raw_for(r) for r in rows] + [_raw(99, "Tesla (NASDAQ: TSLA) sinks")])
    model = _Model(lambda t: "company")
    svc.gemini = model

    env = asyncio.run(svc.get_market_news(limit=50, offset=0))

    assert svc.supabase.upserts == [] and model.calls == []
    assert _stamps(svc) == before
    assert env["has_more"] is False and env["cached"] is False
    assert len(env["articles"]) == 30, "kept: unjudged rows (the headline rule still applies)"
    assert not any("TSLA" in a["headline"] for a in env["articles"])
    assert all(a["id"].startswith("raw_") for a in env["articles"]), "never enrichable"


def test_a_cold_write_never_rejudges_rows_a_refresh_wrote_meanwhile(labels):
    """The race: the cache really was empty, but a refresh inserted (and judged) the same
    articles while the cold fetch's model was working."""
    landed = [_market(i) for i in range(20)]
    svc = _service()
    _stub_raw(svc, [_raw_for(r) for r in landed])

    def _refresh_lands(_titles):
        if not svc.supabase.rows:
            svc.supabase.rows.extend(dict(r) for r in landed)

    svc.gemini = _Model(lambda t: "company", on_call=_refresh_lands)   # disagrees with all
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))

    assert _stamps(svc) == {r["external_id"]: (r["ai_model"], r["ai_processed"],
                                               r["summary_bullets"]) for r in landed}
    assert [a["id"] for a in env["articles"]] == [r["id"] for r in landed], \
        "page 0 must come from the cache's own verdicts"


def test_a_timed_out_cold_write_never_wipes_rows_a_refresh_wrote_meanwhile(monkeypatch,
                                                                          labels):
    monkeypatch.setattr(NewsCacheService, "_MARKET_CLASSIFY_BUDGET_COLD_SECONDS", 0.05)
    landed = [_company(i) if i % 4 == 0 else _market(i) for i in range(20)]
    svc = _service()
    _stub_raw(svc, [_raw_for(r) for r in landed])

    def _refresh_lands(_titles):
        if not svc.supabase.rows:
            svc.supabase.rows.extend(dict(r) for r in landed)

    svc.gemini = _Model(lambda t: "market", delay=1.0, on_call=_refresh_lands)
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))

    assert _stamps(svc) == {r["external_id"]: (r["ai_model"], r["ai_processed"],
                                               r["summary_bullets"]) for r in landed}
    assert not any("Acme" in a["headline"] for a in env["articles"]), \
        "a hidden story came back"


def test_a_cold_fetch_over_existing_rows_only_renews_them(labels):
    """Every fetched row already cached (a race, or rows past their TTL): no model call,
    no verdict or summary touched — only `expires_at` and the FMP columns renewed."""
    stored = [_company(0), _market(1), _unjudged(2)]
    for r in stored:
        r["expires_at"] = (NOW - timedelta(hours=1)).isoformat()      # expired: unreadable
    svc = _service(stored)
    _stub_raw(svc, [_raw_for(r) for r in stored])
    model = _Model(lambda t: "market")
    svc.gemini = model
    before = _stamps(svc)

    env = asyncio.run(svc.get_market_news(limit=50, offset=0))

    assert model.calls == [] and _stamps(svc) == before
    assert all(r["expires_at"] > NOW.isoformat() for r in svc.supabase.scope_rows(MARKET_SCOPE))
    assert [a["headline"] for a in env["articles"]] == [stored[1]["headline"],
                                                        stored[2]["headline"]] or \
        len(env["articles"]) == 3, "page 0 honours the stored verdicts (floor aside)"


def test_a_failed_page_read_past_page_zero_is_a_typed_retry_never_the_end(labels):
    """A deep page that cannot be read is `NewsPageUnavailable` (503 NEWS_UNAVAILABLE, a
    retry), never an empty page with has_more false — the app read that as the end of the
    feed and showed "No older stories" over a database blip (review 2026-12-21). It must
    still NEVER fall into the read-only FMP page, whose `raw_` ids would be appended below
    the reader as copies of the newest stories (review round 5, R5-3). The stub RECORDS
    and returns real rows: a raising stub would be swallowed by the read-only page's own
    `except`."""
    svc = _service([_market(i) for i in range(80)])
    svc.supabase.fail_reads = 2                     # the read and its retry
    fetched = []

    async def _record(limit, from_date=None):
        fetched.append(limit)
        return [_raw(0, "Fed holds rates steady"), _raw(1, "Treasury yields climb")]

    svc._fetch_market_raw = _record
    with pytest.raises(ncs.NewsPageUnavailable, match="offset 50"):
        asyncio.run(svc.get_market_news(limit=50, offset=50))
    assert fetched == [], "a deep page fetched from FMP"
    assert svc.supabase.upserts == []
    assert svc.supabase.read_calls == 2, "the failed read was not retried once"

    # The same request once the blip has passed: the page the client asked for.
    env = asyncio.run(svc.get_market_news(limit=50, offset=50))
    assert len(env["articles"]) == 30 and env["has_more"] is False


def test_a_failed_market_deep_page_reaches_the_app_as_a_retry(monkeypatch, caplog):
    """End to end through `/updates/feed`: 503 NEWS_UNAVAILABLE with a retry action and a
    WARNING (an expected, transient failure) — no ERROR record, no stack."""
    import logging

    svc = _service([_market(i) for i in range(80)])
    svc.supabase.fail_reads = 2
    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", lambda: svc)
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _NoCardInsights)
    with caplog.at_level(logging.WARNING):
        resp = asyncio.run(updates_endpoint.get_updates_feed(
            scope=MARKET_SCOPE, limit=50, offset=50))
    assert resp.status_code == 503, resp
    body = json.loads(resp.body)
    assert body["error_code"] == "NEWS_UNAVAILABLE" and body["action"] == "retry"
    assert "unreadable" not in body["user_message"], "a raw error string reached the user"
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], \
        "an expected deep-page failure was logged as an error"
    assert any("Updates feed page unavailable" in r.getMessage() for r in caplog.records)


# ── 9. Final review 2026-10-07 — F2: a slow batch never costs a finished one ──

def _cold_batch_size():
    return getattr(NewsCacheService, "_MARKET_INGEST_BATCH_COLD",
                   getattr(NewsCacheService, "_MARKET_INGEST_BATCH", 25))


def test_a_slow_batch_does_not_cost_the_finished_batches_their_verdicts(monkeypatch, labels):
    monkeypatch.setattr(NewsCacheService, "_MARKET_CLASSIFY_BUDGET_COLD_SECONDS", 0.3)
    raws = [_raw(i, ("Aramco plant fire" if i % 3 == 0 else "Stocks take") + f" {i}"
                 + (" SLOW" if i >= 26 else "")) for i in range(30)]
    svc = _service()
    _stub_raw(svc, raws)
    svc.gemini = _Model(_by_keyword,
                        delay_for=lambda titles: 2.0 if any("SLOW" in t for t in titles) else 0)
    started = time.monotonic()
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert time.monotonic() - started < 1.5

    size = _cold_batch_size()
    batches = [list(range(s, min(s + size, 30))) for s in range(0, 30, size)]
    answered = {i for b in batches if not any(i >= 26 for i in b) for i in b}
    assert answered, "the test needs at least one batch that finishes"
    rows = {r["external_id"]: r for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    for i in range(30):
        stamp = rows[f"https://g/{i}"]["ai_model"]
        if i in answered:
            assert stamp in (f"{MODEL}|scope=company", f"{MODEL}|scope=market"), i
        else:
            assert stamp is None, i
    index_of = {raw["title"]: i for i, raw in enumerate(raws)}
    shown = [index_of[a["headline"]] for a in env["articles"]]
    assert not any(i % 3 == 0 and i in answered for i in shown), \
        "a judged single-company story was served"
    assert any(i % 3 == 0 and i not in answered for i in shown), \
        "an unjudged row is kept (fail-open), Aramco or not"


def test_the_refresh_keeps_every_batch_that_answered_too(monkeypatch, labels):
    monkeypatch.setattr(NewsCacheService, "_MARKET_CLASSIFY_BUDGET_REFRESH_SECONDS", 0.3)
    raws = [_raw(i, f"Story {i}" + (" SLOW" if i >= 40 else "")) for i in range(50)]
    svc = _service()
    _stub_raw(svc, raws)
    svc.gemini = _Model(lambda t: "market",
                        delay_for=lambda titles: 2.0 if any("SLOW" in t for t in titles) else 0)
    asyncio.run(svc.refresh_scope_news(MARKET_SCOPE))
    stamped = [r for r in svc.supabase.scope_rows(MARKET_SCOPE)
               if r["ai_model"] == f"{MODEL}|scope=market"]
    assert len(stamped) == 25, "the first batch of 25 answered and must be kept"


def test_each_batch_logs_its_elapsed_time(monkeypatch, labels, caplog):
    import logging

    monkeypatch.setattr(NewsCacheService, "_MARKET_CLASSIFY_BUDGET_COLD_SECONDS", 0.3)
    raws = [_raw(i, f"Story {i}" + (" SLOW" if i >= 26 else "")) for i in range(30)]
    svc = _service()
    _stub_raw(svc, raws)
    svc.gemini = _Model(lambda t: "market",
                        delay_for=lambda titles: 2.0 if any("SLOW" in t for t in titles) else 0)
    with caplog.at_level(logging.INFO, logger=ncs.__name__):
        asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert "answered in" in caplog.text and "did not answer within" in caplog.text


# ── 10. Hardening: every way the Market write path can degrade ───────────────

def _quota():
    from app.integrations.fmp import FMPRateLimitException

    return FMPRateLimitException("429")


@pytest.mark.parametrize("reads_down", [False, True])
def test_an_fmp_quota_error_stays_a_structured_error_and_writes_nothing(labels, reads_down):
    """Cold path (cache readable and empty) and read-only page (cache unreadable) alike."""
    from app.integrations.fmp import FMPRateLimitException

    svc = _service([_market(0)] if reads_down else [])
    svc.supabase.fail_reads = 10 ** 6 if reads_down else 0

    async def _raise(limit, from_date=None):
        raise _quota()

    svc._fetch_market_raw = _raise
    with pytest.raises(FMPRateLimitException):
        asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert svc.supabase.upserts == []


@pytest.mark.parametrize("reads_down", [False, True])
def test_an_empty_fmp_fetch_writes_nothing_and_judges_nothing(labels, reads_down):
    svc = _service([_market(0)] if reads_down else [])
    svc.supabase.fail_reads = 10 ** 6 if reads_down else 0
    _stub_raw(svc, [])
    model = _Model(lambda t: "market")
    svc.gemini = model
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert env["articles"] == [] and model.calls == [] and svc.supabase.upserts == []


def test_a_failed_write_still_serves_what_was_judged_and_is_never_enrichable(labels):
    svc = _service()
    svc.supabase.fail_upserts = True
    _stub_raw(svc, [_raw(i, "Aramco plant fire" if i == 0 else f"Stocks take {i}")
                    for i in range(5)])
    svc.gemini = _Model(_by_keyword)
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert [a["headline"] for a in env["articles"]] == [f"Stocks take {i}" for i in range(1, 5)]
    assert all(a["id"].startswith("temp_") for a in env["articles"])
    assert env["has_more"] is False


def test_a_read_back_that_fails_twice_serves_every_row_of_the_write(labels):
    """Inverted in review round 5 (R5-2): the fallback served only rows this write
    CREATED, so when every fetched row already existed (expired, or a racing refresh) the
    Market tab came back EMPTY while the cache held them all. Every row of the write is
    served, fail-open like the read-only page, with `has_more` false — nothing to page."""
    old = _company(90, hours_ago=1)
    old["expires_at"] = (NOW - timedelta(minutes=1)).isoformat()     # expired → cold miss
    svc = _service([old])
    raws = [_raw_for(old)] + [_raw(i, f"Stocks take {i}") for i in range(1, 4)]
    _stub_raw(svc, raws)

    def _reads_break(_titles):
        svc.supabase.fail_reads = 2                  # the read-back AND its retry

    svc.gemini = _Model(lambda t: "market", on_call=_reads_break)
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert [a["headline"] for a in env["articles"]] == \
        [old["headline"]] + [f"Stocks take {i}" for i in range(1, 4)]
    assert env["has_more"] is False
    [stored] = [r for r in svc.supabase.scope_rows(MARKET_SCOPE)
                if r["external_id"] == old["external_id"]]
    assert stored["ai_model"] == old["ai_model"], "the existing row was not re-judged"


def test_a_read_back_that_fails_once_is_retried(labels):
    """Every fetched row already exists (all expired → page 0 read empty → cold path);
    one read error on the read-back used to serve an empty tab (R5-2). The retry serves
    the CACHE's verdicts: the five stored `company` rows stay hidden — the fail-open
    fallback, which knows no stored verdict, would show them."""
    rows = [_company(i) if i % 10 == 0 else _market(i) for i in range(50)]
    for r in rows:
        r["expires_at"] = (NOW - timedelta(minutes=1)).isoformat()
    svc = _service(rows)
    _stub_raw(svc, [_raw_for(r) for r in rows])
    svc.supabase.fail_read_calls = {2}       # read #1 = page 0 (empty), #2 = the read-back
    model = _Model(lambda t: "market")
    svc.gemini = model
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert model.calls == [], "every row already existed: nothing to judge"
    assert [a["id"] for a in env["articles"]] == [r["id"] for i, r in enumerate(rows) if i % 10]
    assert env["has_more"] is False


# ── 11. Review round 5 — R5-1: a verdict is never lost to a failed pre-pass ──

def test_a_failed_market_prepass_is_retried_once(labels):
    raws = [_raw(i, "Aramco plant fire" if i % 4 == 0 else f"Stocks take {i}")
            for i in range(20)]
    svc = _service()
    _stub_raw(svc, raws)
    svc.gemini = _Model(_by_keyword)
    svc.supabase.fail_prepass = 1
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    rows = svc.supabase.scope_rows(MARKET_SCOPE)
    assert svc.supabase.prepass_failures == 1
    assert len(rows) == 20
    assert all(r.get("ai_processed") and "|scope=" in (r.get("ai_model") or "") for r in rows), \
        "a row was created without the verdict judged for it"
    assert not any("Aramco" in a["headline"] for a in env["articles"])


def test_a_healthy_market_write_sends_the_prepass_once(labels):
    """Must-keep twin of the retry: it runs only after a failure."""
    svc = _service()
    _stub_raw(svc, [_raw(i, f"Stocks take {i}") for i in range(5)])
    svc.gemini = _Model(lambda t: "market")
    asyncio.run(svc.refresh_scope_news(MARKET_SCOPE))
    assert [bool(kw.get("ignore_duplicates")) for _, kw in svc.supabase.upserts] == [True, False]
    assert len(svc.supabase.scope_rows(MARKET_SCOPE)) == 5


def test_a_prepass_that_succeeds_on_its_retry_is_a_success(labels, caplog):
    """Review round 6 (R6-1): a retry that succeeds clears the failure. Kept marked as
    failed, the write would log an ERROR claiming judged verdicts were lost and leave
    the new rows out of the merge — though the retry had already created them."""
    import logging

    svc = _service()
    _stub_raw(svc, [_raw(i, f"Stocks take {i}") for i in range(5)])
    svc.gemini = _Model(lambda t: "market")
    svc.supabase.fail_prepass = 1
    with caplog.at_level(logging.ERROR, logger=ncs.__name__):
        asyncio.run(svc.refresh_scope_news(MARKET_SCOPE))
    assert svc.supabase.prepass_failures == 1, "the first attempt did not fail"
    assert "left out" not in caplog.text and "merge skipped" not in caplog.text
    assert [bool(kw.get("ignore_duplicates")) for _, kw in svc.supabase.upserts] == [True, False]
    merge = [p for p, kw in svc.supabase.upserts if not kw.get("ignore_duplicates")][0]
    assert sorted(r["external_id"] for r in merge) == sorted(f"https://g/{i}" for i in range(5)), \
        "the merge did not carry every row"


def test_a_prepass_that_keeps_failing_never_creates_a_row_without_its_verdict(labels, caplog):
    """The merge upsert carries no AI columns: had it created the new rows, they would be
    readable with no verdict for life. They are left for the next write to create and
    judge; rows that already exist are still renewed; the loss is logged at ERROR."""
    import logging

    old = [_market(90 + i, hours_ago=2) for i in range(3)]
    for i, r in enumerate(old):
        r["external_id"] = f"https://g/{i}"                  # FMP returns them again
        r["expires_at"] = (NOW + timedelta(minutes=1)).isoformat()
    svc = _service(old)
    raws = [_raw(i, "Aramco plant fire" if i == 4 else f"Story {i}") for i in range(6)]
    _stub_raw(svc, raws)
    svc.gemini = _Model(_by_keyword)
    svc.supabase.fail_prepass = 10 ** 6
    with caplog.at_level(logging.ERROR, logger=ncs.__name__):
        asyncio.run(svc.refresh_scope_news(MARKET_SCOPE))

    rows = {r["external_id"]: r for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert set(rows) == {f"https://g/{i}" for i in range(3)}, \
        "a new row was created without its verdict"
    renewed = (NOW + timedelta(hours=1)).isoformat()
    assert all(rows[f"https://g/{i}"]["expires_at"] > renewed for i in range(3)), \
        "rows that already exist are still renewed"
    assert "3 new row(s) left out" in caplog.text
    assert "3 judged verdict(s) lost" in caplog.text

    svc.supabase.fail_prepass = 0                            # the next write, healthy
    asyncio.run(svc.refresh_scope_news(MARKET_SCOPE))
    rows = {r["external_id"]: r for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert rows["https://g/4"]["ai_model"] == f"{MODEL}|scope=company"
    assert rows["https://g/3"]["ai_model"] == f"{MODEL}|scope=market"


def test_a_cold_fetch_whose_prepass_keeps_failing_still_serves_page_zero(labels):
    """R5-1 meets R5-2 on the request path: on a truly empty cache nothing may be created
    without its verdict, so nothing is written — yet page 0 is served (from memory, with
    the verdicts just judged: the Aramco story stays hidden), never as an empty tab. The
    next healthy request creates and judges the rows."""
    raws = [_raw(i, "Aramco plant fire" if i == 2 else f"Stocks take {i}") for i in range(6)]
    svc = _service()
    _stub_raw(svc, raws)
    svc.gemini = _Model(_by_keyword)
    svc.supabase.fail_prepass = 10 ** 6
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert svc.supabase.scope_rows(MARKET_SCOPE) == []
    assert [a["headline"] for a in env["articles"]] == \
        [f"Stocks take {i}" for i in (0, 1, 3, 4, 5)]
    assert env["has_more"] is False
    assert not any("ai_model" in a for a in env["articles"])

    svc.supabase.fail_prepass = 0
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    stamps = {r["external_id"]: r["ai_model"] for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert stamps["https://g/2"] == f"{MODEL}|scope=company"
    assert len(stamps) == 6 and all("|scope=" in s for s in stamps.values())
    assert [a["headline"] for a in env["articles"]] == \
        [f"Stocks take {i}" for i in (0, 1, 3, 4, 5)]


def test_a_cold_fetch_over_expired_rows_whose_prepass_keeps_failing_renews_them(labels):
    """Review round 6 (R6-1): the cold path hands the writer the rows it found cached.
    Over EXPIRED rows, a pre-pass that keeps failing still renews every one of them, and
    page 0 is read back from the cache — real ids, the stored `company` rows hidden.
    Without `existing` the merge is skipped: nothing renewed, and page 0 served from
    memory with temp_ ids and the stored single-company stories shown, the cold path
    taken again on every later request."""
    rows = [_company(i) if i % 5 == 0 else _market(i) for i in range(20)]
    for r in rows:
        r["expires_at"] = (NOW - timedelta(minutes=1)).isoformat()
    svc = _service(rows)
    _stub_raw(svc, [_raw_for(r) for r in rows]
              + [_raw(30 + j, f"Stocks take {j}") for j in range(5)])
    svc.gemini = _Model(lambda t: "market")
    svc.supabase.fail_prepass = 10 ** 6
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))

    stored = {r["external_id"]: r for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert set(stored) == {r["external_id"] for r in rows}, \
        "a new row was created without its verdict"
    renewed = (NOW + timedelta(hours=1)).isoformat()
    assert all(stored[r["external_id"]]["expires_at"] > renewed for r in rows), \
        "a row already in the cache was not renewed"
    assert [a["id"] for a in env["articles"]] == \
        [r["id"] for i, r in enumerate(rows) if i % 5], \
        "page 0 was not read back from the cache (real ids, stored company rows hidden)"


def test_a_ticker_scope_prepass_failure_still_writes_every_row_once(labels):
    """Must-keep twin of R5-1: the retry and the left-out rule are MARKET-only. A ticker
    row's AI columns are filled later by enrichment (it lands `ai_processed` false), so a
    ticker write still renews AND creates every row when its pre-pass fails — after one
    attempt, as before. Applied to a ticker scope (whose writers pass no `existing`), the
    rule would skip the merge and a News tab would age out on a pre-pass blip."""
    stored = _cache_row(0, "Apple story 0", scope="AAPL")
    stored["external_id"] = "https://g/0"
    stored["expires_at"] = (NOW + timedelta(minutes=1)).isoformat()
    svc = _service([stored])
    svc.supabase.fail_prepass = 10 ** 6
    written = svc._build_and_cache_rows(
        "AAPL", [_raw(i, f"Apple story {i}", "AAPL") for i in range(4)], 10, "AAPL",
        "AAPL (refresh)", True,
    )
    assert svc.supabase.prepass_failures == 1
    rows = {r["external_id"]: r for r in svc.supabase.scope_rows("AAPL")}
    assert set(rows) == {f"https://g/{i}" for i in range(4)}
    assert rows["https://g/0"]["expires_at"] > (NOW + timedelta(hours=1)).isoformat()
    assert not any(a["id"].startswith("temp_") for a in written)


def test_with_existence_unknown_a_failing_prepass_skips_the_merge(labels, caplog):
    import logging

    old = _market(90, hours_ago=2)
    old["external_id"] = "https://g/0"
    svc = _service([old], fail_lookup=True)
    _stub_raw(svc, [_raw(0, "Story 0"), _raw(1, "Story 1")])
    svc.gemini = _Model(lambda t: "market")
    svc.supabase.fail_prepass = 10 ** 6
    with caplog.at_level(logging.ERROR, logger=ncs.__name__):
        asyncio.run(svc.refresh_scope_news(MARKET_SCOPE))
    assert [r["external_id"] for r in svc.supabase.scope_rows(MARKET_SCOPE)] == ["https://g/0"]
    assert [kw for _, kw in svc.supabase.upserts if not kw.get("ignore_duplicates")] == []
    assert "merge skipped, 2 row(s) not written (2 judged verdict(s) lost" in caplog.text


# ── 12. Review round 5 — R5-4: the structural guard has a test of its own ────

def test_a_market_write_asked_for_as_a_full_write_is_forced_create_only(labels, caplog):
    """A future Market writer that forgets `ingest_only` (how F1 happened) must still
    leave an existing row's verdict, summary and tickers alone."""
    import logging

    stored = _company(0)
    svc = _service([stored])
    disagreeing = {stored["external_id"]: {
        "bullets": ["Rewritten."], "sentiment": "bullish", "confidence": 99,
        "related_tickers": ["ZZZ"], "scope": "market",
    }}
    # The writer did its existing-row lookup (an unknown existence skips the merge
    # outright — MI-2 — which would make this test vacuous) but forgot `ingest_only`.
    found = {stored["external_id"]: {"headline": stored["headline"],
                                      "published_at": stored["published_at"]}}
    with caplog.at_level(logging.ERROR, logger=ncs.__name__):
        svc._build_and_cache_rows(MARKET_SCOPE, [_raw_for(stored)], 10, None,
                                  "a future writer", enrichments=disagreeing,
                                  existing=found)

    [row] = svc.supabase.scope_rows(MARKET_SCOPE)
    for col in ("ai_model", "ai_processed", "summary_bullets", "sentiment",
                "related_tickers", "cached_at"):
        assert row[col] == stored[col], col
    merges = [p for p, kw in svc.supabase.upserts if not kw.get("ignore_duplicates")]
    assert merges and not set(merges[-1][0]) & {
        "ai_model", "ai_processed", "summary_bullets", "sentiment", "sentiment_confidence",
        "related_tickers", "cached_at",
    }, "the merge carried AI columns"
    assert any(kw.get("ignore_duplicates") for _, kw in svc.supabase.upserts)
    assert "forced create-only" in caplog.text


def test_cancelling_a_cold_fetch_cancels_its_model_calls(labels):
    svc = _service()
    _stub_raw(svc, [_raw(i, f"Story {i}") for i in range(30)])
    cancelled = []

    class _Hanging(_Model):
        async def generate_json(self, **kwargs):
            try:
                await asyncio.sleep(30)
            finally:
                cancelled.append(True)

    svc.gemini = _Hanging(lambda t: "market")

    async def _run():
        task = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        for _ in range(3):
            await asyncio.sleep(0)
        # Snapshot INSIDE the loop: `asyncio.run` cancels leftovers on teardown, which
        # would make a leak look like a clean cancel.
        return task, len(cancelled)

    task, cancelled_in_loop = asyncio.run(_run())
    assert task.cancelled()
    assert cancelled_in_loop == -(-30 // NewsCacheService._MARKET_INGEST_BATCH_COLD), \
        "a paid call was left running unowned"
    assert svc.supabase.upserts == []


def test_the_pre_warmer_ingests_through_the_refresh_not_the_cold_path(labels):
    svc = _service()
    _stub_raw(svc, [_raw(i, "Aramco plant fire" if i % 5 == 0 else f"Stocks take {i}")
                    for i in range(30)])
    model = _Model(_by_keyword)
    svc.gemini = model

    async def _cold(limit):
        raise AssertionError("the pre-warmer led a cold miss under the user budget")

    svc._fetch_market_news = _cold
    asyncio.run(svc.pre_warm_popular_tickers(top_n=5))

    size = NewsCacheService._MARKET_INGEST_BATCH_REFRESH
    assert sorted(len(c) for c in model.calls) == sorted(
        min(size, 30 - s) for s in range(0, 30, size)
    ), "refresh-sized batches"
    rows = svc.supabase.scope_rows(MARKET_SCOPE)
    assert len(rows) == 30 and all(r["ai_model"] and "|scope=" in r["ai_model"] for r in rows)


# ── 13. Review round 7 — the fixtures' timestamps round-trip exactly ─────────

def test_the_cold_read_back_keeps_its_order_on_the_us_spring_forward_night(labels,
                                                                           monkeypatch):
    """Both FMP fixtures used to write a NAIVE UTC clock, which the service reads as New
    York time (`to_utc_instant`). On the spring-forward night the 02:xx ET hour does not
    exist: a naive 02:59 became 07:59Z while 03:00 became 07:00Z, so the merge that renews
    a row moved it across its neighbours and page 0 came back out of order — a red suite
    on correct code (collected 2026-03-08 from 03:01Z). With the module clock frozen
    there, every stamp must survive the write and the read-back exactly: the cached rows
    renewed through `_raw_for`, and the new ones created through `_raw`."""
    import sys

    monkeypatch.setattr(sys.modules[__name__], "NOW",
                        datetime(2026, 3, 8, 3, 5, tzinfo=timezone.utc))
    stored = [_market(i) for i in range(0, 40, 2)]                 # even minutes, cached
    for r in stored:
        r["expires_at"] = (NOW - timedelta(minutes=1)).isoformat()    # expired → cold
    svc = _service(stored)
    _stub_raw(svc, [_raw_for(r) for r in stored]
              + [_raw(i, f"Stocks take {i}") for i in range(1, 40, 2)])   # odd: new
    svc.gemini = _Model(lambda t: "market")
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))

    rows = {r["external_id"]: r for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert len(rows) == 40
    for r in stored:
        assert rows[r["external_id"]]["published_at"] == r["published_at"], r["headline"]
    for i in range(1, 40, 2):
        assert rows[f"https://g/{i}"]["published_at"] == \
            (NOW - timedelta(minutes=i)).isoformat(), i
    assert [a["headline"] for a in env["articles"]] == [
        _market(i)["headline"] if i % 2 == 0 else f"Stocks take {i}" for i in range(40)
    ], "page 0 is out of order"


# ── 14. Page 0 is remembered for a minute — and forgotten on every Market write ──
#
# 2026-10-08 first-paint pass. Page 0 of the Market feed is identical for every user, so it
# is kept in memory for up to 60 s (`NewsCacheService._market_page_zero`). The three review
# fixes it ships with, each pinned below:
#   (i)   its own in-flight future: a cancelled leader settles it with
#         `_MarketPageLeaderCancelled` and the joiners TAKE OVER — never a CancelledError
#         handed to another client (which `get_updates_feed` would answer as a bare 500);
#   (ii)  a page is kept only until the earliest `expires_at` among its rows;
#   (iii) a generation fence captured before the read, bumped by EVERY Market write — the
#         refresh, the cold fetch, enrichment, cleanup — from the worker thread once the
#         write has finished as well as on the coroutine's way out.

import ast as _ast
import inspect as _inspect
import threading
from typing import Callable as _Callable


def _count_page_reads(svc, *, before=None, after=None):
    """Count (and optionally hold) the real Market page reads, in the worker thread."""
    real = svc._get_cached_market_page
    calls = []

    def _read(limit, offset):
        calls.append((limit, offset))
        if before is not None:
            before(len(calls))
        out = real(limit, offset)
        if after is not None:
            after(len(calls))
        return out

    svc._get_cached_market_page = _read
    return calls


def _page0(svc, limit=50):
    return asyncio.run(svc.get_market_news(limit=limit, offset=0))


def test_a_second_page_zero_read_within_the_minute_is_a_memory_hit():
    rows = [_market(i) for i in range(30)]
    svc = _service(rows)
    reads = _count_page_reads(svc)

    first, second = _page0(svc), _page0(svc)

    assert len(reads) == 1, "page 0 was read twice inside its minute"
    assert [a["id"] for a in second["articles"]] == [a["id"] for a in first["articles"]]
    assert second["cached"] is True and second["has_more"] is first["has_more"]
    assert isinstance(second["cache_age_seconds"], int)


def test_deeper_pages_are_never_remembered():
    svc = _service([_market(i) for i in range(80)])
    reads = _count_page_reads(svc)
    for _ in range(2):
        asyncio.run(svc.get_market_news(limit=30, offset=30))
    assert reads == [(30, 30), (30, 30)]
    assert not svc._market_memo().pages


def test_each_limit_is_its_own_entry():
    svc = _service([_market(i) for i in range(30)])
    reads = _count_page_reads(svc)
    a, b = _page0(svc, limit=10), _page0(svc, limit=20)
    assert len(reads) == 2 and len(a["articles"]) == 10 and len(b["articles"]) == 20


def test_the_refresh_drops_the_memory_and_the_new_row_shows(labels):
    svc = _service([_market(i) for i in range(1, 20)])
    reads = _count_page_reads(svc)
    _page0(svc)
    _stub_raw(svc, [_raw(0, "Fed signals a pause")])
    svc.gemini = _Model(lambda t: "market")

    asyncio.run(svc.refresh_scope_news(MARKET_SCOPE))
    env = _page0(svc)

    assert len(reads) == 2, "a Market refresh did not drop page 0's memory"
    assert env["articles"][0]["headline"] == "Fed signals a pause"


def test_a_ticker_write_keeps_the_market_memory(labels):
    svc = _service([_market(i) for i in range(20)])
    reads = _count_page_reads(svc)
    _page0(svc)

    class _FMP:
        async def get_stock_news(self, ticker=None, limit=10, from_date=None, to_date=None,
                                 page=0):
            return [_raw(0, "Oracle beats on cloud", symbol="ORCL")]

    svc.fmp = _FMP()
    asyncio.run(svc.refresh_scope_news("ORCL"))
    _page0(svc)
    assert len(reads) == 1, "a TICKER write dropped the Market memory"


def test_enriching_market_rows_drops_the_memory(labels):
    rows = [_unjudged(i) for i in range(5)]
    svc = _service(rows)
    reads = _count_page_reads(svc)
    before = _page0(svc)
    assert not any(a["ai_processed"] for a in before["articles"])

    svc.gemini = _Model(lambda t: "market")
    asyncio.run(svc.enrich_articles(MARKET_SCOPE, [r["id"] for r in rows]))
    after = _page0(svc)

    assert len(reads) == 2, "an enrichment UPDATE did not drop page 0's memory"
    assert all(a["ai_processed"] and a["summary_bullets"] for a in after["articles"])


class _DeletingQuery(_Query):
    def delete(self, returning=None):
        self._mode = "delete"
        return self

    def lt(self, col, value):
        self._filters.append((col, "lt", value))
        return self

    def or_(self, expr):
        # The cleanup's retention clause (paid summaries kept 14 days): a row is deleted
        # only when ONE of these holds. Evaluated, not ignored, so the fake deletes what
        # the real statement deletes.
        self._or = expr
        return self

    @staticmethod
    def _or_holds(row, expr):
        for clause in expr.split(","):
            col, op, value = clause.split(".", 2)
            have = row.get(col)
            if op == "is" and value == "null" and have is None:
                return True
            if op == "is" and value == "false" and have is False:
                return True
            if op == "lt" and have is not None and str(have) < value:
                return True
        return False

    def execute(self):
        if self._mode != "delete":
            return super().execute()
        db = self._db
        db.calls.append(("delete", tuple((c, o) for c, o, _ in self._filters)))
        [(col, _op, value)] = self._filters
        expr = getattr(self, "_or", None)
        db.rows = [
            r for r in db.rows
            if not ((r.get(col) or "") < value and (expr is None or self._or_holds(r, expr)))
        ]
        return _Result([])


class _DeletingDB(_DB):
    def table(self, name):
        assert name == "ticker_news_cache"
        return _DeletingQuery(self)


def test_the_expired_row_cleanup_drops_the_memory():
    stale = _market(99, enriched=False)
    stale["expires_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    svc = _service()
    svc.supabase = _DeletingDB([_market(i) for i in range(10)] + [stale])
    reads = _count_page_reads(svc)
    _page0(svc)

    asyncio.run(svc.cleanup_expired_cache())
    _page0(svc)

    assert stale["id"] not in {r["id"] for r in svc.supabase.rows}, "the fake delete ran"
    assert len(reads) == 2, "the cleanup DELETE did not drop page 0's memory"


def test_the_cleanup_keeps_a_recent_paid_summary_and_drops_the_rest():
    """Expired rows are never served, but one that carries a paid summary is kept for 14
    days so a re-ingest overlays it instead of billing it again. Un-enriched, undated or
    older enriched rows still go; a live row is never touched."""
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    paid_recent = _market(1)                       # enriched, published minutes ago
    paid_old = _market(2, hours_ago=15 * 24)       # enriched, 15 days old
    paid_undated = _market(3)
    paid_undated["published_at"] = None
    unpaid = _market(4, enriched=False)
    live_unpaid = _market(5, enriched=False)       # not expired: never deleted
    for r in (paid_recent, paid_old, paid_undated, unpaid):
        r["expires_at"] = past
    svc = _service()
    svc.supabase = _DeletingDB([paid_recent, paid_old, paid_undated, unpaid, live_unpaid])

    asyncio.run(svc.cleanup_expired_cache())

    left = {r["id"] for r in svc.supabase.rows}
    assert left == {paid_recent["id"], live_unpaid["id"]}


def test_a_failing_cleanup_still_drops_the_memory(caplog):
    """`_DB` has no `.delete`, so the cleanup raises inside its thread — the memory is still
    dropped (the attempt may have deleted something), and the failure is logged."""
    svc = _service([_market(i) for i in range(10)])
    reads = _count_page_reads(svc)
    _page0(svc)
    asyncio.run(svc.cleanup_expired_cache())
    _page0(svc)
    assert len(reads) == 2
    assert "Cache cleanup failed" in caplog.text


def test_an_empty_cache_is_never_remembered():
    svc = _service()
    reads = _count_page_reads(svc)

    async def _nothing(limit, from_date=None):
        return []

    svc._fetch_market_raw = _nothing
    for _ in range(2):
        assert _page0(svc)["articles"] == []
    assert len(reads) == 2 and not svc._market_memo().pages


def test_the_read_only_page_is_never_remembered(labels):
    svc = _service([_market(i) for i in range(10)])
    svc.supabase.fail_reads = 2                       # the read and its retry
    _stub_raw(svc, [_raw(0, "Fed holds rates")])
    reads = _count_page_reads(svc)

    degraded = _page0(svc)
    healthy = _page0(svc)

    assert all(a["id"].startswith("raw_") for a in degraded["articles"])
    assert len(reads) == 3, "the second call must READ the cache, not replay the fallback"
    assert [a["id"] for a in healthy["articles"]] == [_market(i)["id"] for i in range(10)]


def test_a_zero_ttl_never_remembers(monkeypatch):
    monkeypatch.setattr(NewsCacheService, "_MARKET_PAGE_MEMO_TTL_SECONDS", 0)
    svc = _service([_market(i) for i in range(10)])
    reads = _count_page_reads(svc)
    _page0(svc)
    _page0(svc)
    assert len(reads) == 2


def test_a_page_is_forgotten_when_its_first_row_expires():
    """(ii) A row that expires drops out of every LIVE read; served from memory past that
    instant, the client's next page (read live) would shift one story left — a skip."""
    soon = _market(0)
    soon["expires_at"] = (datetime.now(timezone.utc) + timedelta(seconds=0.8)).isoformat()
    svc = _service([soon] + [_market(i) for i in range(1, 10)])
    reads = _count_page_reads(svc)

    first = _page0(svc)
    _page0(svc)
    assert len(reads) == 1, "anti-vacuity: inside the window it IS a memory hit"
    assert first["articles"][0]["id"] == soon["id"]

    time.sleep(0.9)
    after = _page0(svc)
    assert len(reads) == 2, "the page outlived its earliest expires_at"
    assert soon["id"] not in {a["id"] for a in after["articles"]}


def test_a_page_with_an_unreadable_expiry_is_never_remembered(caplog):
    odd = _market(0)
    odd["expires_at"] = "9999-99-99 not a time"     # passes the fake's string filter
    svc = _service([odd] + [_market(i) for i in range(1, 5)])
    reads = _count_page_reads(svc)
    _page0(svc)
    _page0(svc)
    assert len(reads) == 2
    assert "no readable expires_at" in caplog.text


def test_a_caller_cannot_edit_what_the_next_caller_is_served():
    rows = [_market(i) for i in range(5)]
    for r in rows:
        r["summary_bullets"] = ["A.", "B."]          # a list, as some writers store it
    svc = _service(rows)
    first = _page0(svc)
    second = _page0(svc)                             # from memory
    first["articles"][0]["summary_bullets"].append("EDITED")
    second["articles"][0]["summary_bullets"].append("EDITED")
    second["articles"][0]["headline"] = "EDITED"
    third = _page0(svc)
    assert third["articles"][0]["summary_bullets"] == ["A.", "B."]
    assert third["articles"][0]["headline"] == rows[0]["headline"]


@pytest.mark.asyncio
async def test_concurrent_page_zero_callers_share_one_read():
    svc = _service([_market(i) for i in range(20)])
    reads = _count_page_reads(svc, before=lambda n: time.sleep(0.05))
    envs = await asyncio.gather(*(svc.get_market_news(limit=50, offset=0) for _ in range(5)))
    assert len(reads) == 1
    assert len({tuple(a["id"] for a in e["articles"]) for e in envs}) == 1
    assert svc._market_memo().inflight == {}


@pytest.mark.asyncio
async def test_a_read_that_crossed_a_market_write_is_served_once_but_not_kept():
    """(iii) The fence is captured BEFORE the read: a write that lands while it runs keeps
    the (possibly pre-write) page out of the memory."""
    svc = _service([_market(i) for i in range(10)])
    entered, release = threading.Event(), threading.Event()

    def _hold(n):
        if n == 1:
            entered.set()
            release.wait(5)

    reads = _count_page_reads(svc, after=_hold)
    task = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        svc._invalidate_market_page_memo("test: a write landed mid-read")
    finally:
        release.set()
    env = await task

    assert len(env["articles"]) == 10, "the caller is still served"
    assert not svc._market_memo().pages, "a read across a write was remembered"
    await svc.get_market_news(limit=50, offset=0)
    assert len(reads) == 2


class _BlockingUpsertDB(_DB):
    """A write outage of a special kind: the upsert thread is held until released."""

    def __init__(self, rows=()):
        super().__init__(rows)
        self.entered = threading.Event()
        self.release = threading.Event()

    def upsert(self, payload, kw):
        self.entered.set()
        self.release.wait(5)
        return super().upsert(payload, kw)


@pytest.mark.asyncio
async def test_a_cancelled_write_drops_the_memory_again_when_its_thread_commits(labels):
    """The review's race: the refresh is cancelled mid-upsert, so the coroutine's `finally`
    drops the memory while the thread is still writing. A reader then remembers the
    PRE-commit page. The thread's own invalidation, posted after the commit, must drop it."""
    svc = _service()
    svc.supabase = _BlockingUpsertDB([_market(i) for i in range(1, 10)])
    reads = _count_page_reads(svc)
    _stub_raw(svc, [_raw(0, "Fed signals a pause")])
    svc.gemini = _Model(lambda t: "market")

    writer = asyncio.create_task(svc.refresh_scope_news(MARKET_SCOPE))
    try:
        assert await asyncio.to_thread(svc.supabase.entered.wait, 5)
        writer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await writer

        stale = await svc.get_market_news(limit=50, offset=0)
        assert "Fed signals a pause" not in {a["headline"] for a in stale["articles"]}
        assert svc._market_memo().pages, "anti-vacuity: the pre-commit page WAS remembered"
    finally:
        svc.supabase.release.set()

    for _ in range(200):                      # the thread commits, then posts its drop
        if not svc._market_memo().pages:
            break
        await asyncio.sleep(0.01)
    fresh = await svc.get_market_news(limit=50, offset=0)
    assert len(reads) == 2, "the committed write never dropped the pre-commit page"
    assert fresh["articles"][0]["headline"] == "Fed signals a pause"


class _NoCardInsightsQuiet(_NoCardInsights):
    def build_fallback_card(self, scope, corpus):
        return None


@pytest.mark.asyncio
async def test_a_cancelled_leader_never_fails_its_parked_joiners(monkeypatch):
    """(i) Two clients join a page-0 read; the client leading it taps away. Through
    `_deduped` the joiners would receive its CancelledError — a bare 500 from
    `get_updates_feed`. They must take over and both get the page."""
    svc = _service([_market(i) for i in range(12)])
    entered, release = threading.Event(), threading.Event()

    def _hold(n):
        if n == 1:
            entered.set()
            release.wait(5)

    reads = _count_page_reads(svc, before=_hold)
    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", lambda: svc)
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _NoCardInsightsQuiet)

    def _open():
        return asyncio.create_task(
            updates_endpoint.get_updates_feed(scope=MARKET_SCOPE, limit=50, offset=0)
        )

    leader = _open()
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        joiners = [_open(), _open()]
        shared = svc._market_memo().inflight[50]
        for _ in range(200):
            if len(getattr(shared, "_callbacks", None) or ()) >= 2:
                break
            await asyncio.sleep(0.005)
        assert len(getattr(shared, "_callbacks", None) or ()) >= 2, \
            "anti-vacuity: both joiners are parked"

        leader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leader
        answers = await asyncio.wait_for(asyncio.gather(*joiners), timeout=5)
    finally:
        release.set()

    for resp in answers:
        assert isinstance(resp, updates_endpoint.UpdatesFeedResponse), resp
        assert [a.id for a in resp.articles] == [_market(i)["id"] for i in range(12)]
    assert len(reads) == 2, "one joiner took over; the other joined it (or its memory)"
    assert svc._market_memo().inflight == {}


@pytest.mark.asyncio
async def test_a_cancelled_joiner_never_cancels_the_shared_read():
    """One joiner gives up; the leader AND the other joiner still get the one shared read
    (unshielded, the first joiner's cancel would cancel the future the second waits on)."""
    svc = _service([_market(i) for i in range(8)])
    entered, release = threading.Event(), threading.Event()

    def _hold(n):
        if n == 1:
            entered.set()
            release.wait(5)

    reads = _count_page_reads(svc, before=_hold)
    leader = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        quitter = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
        stayer = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
        await asyncio.sleep(0.02)
        quitter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await quitter
    finally:
        release.set()
    env, other = await leader, await asyncio.wait_for(stayer, timeout=5)
    assert len(env["articles"]) == 8 and len(other["articles"]) == 8
    assert len(reads) == 1
    assert svc._market_memo().pages, "the leader's read was still remembered"


@pytest.mark.asyncio
async def test_a_cancelled_leader_with_no_joiner_leaves_nothing_behind():
    svc = _service([_market(i) for i in range(8)])
    entered, release = threading.Event(), threading.Event()

    def _hold(n):
        if n == 1:
            entered.set()
            release.wait(5)

    reads = _count_page_reads(svc, before=_hold)
    leader = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        leader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leader
    finally:
        release.set()
    assert svc._market_memo().inflight == {}
    env = await svc.get_market_news(limit=50, offset=0)
    assert len(env["articles"]) == 8 and len(reads) == 2


@pytest.mark.asyncio
async def test_a_joiner_whose_leader_read_across_a_write_reads_again():
    """A request that arrives after a Market write must not be handed what the cache held
    before it: the leader read the old rows, a write landed, the joiner reads again."""
    svc = _service([_market(i) for i in range(1, 6)])
    entered, release = threading.Event(), threading.Event()

    def _hold(n):
        if n == 1:
            entered.set()
            release.wait(5)

    reads = _count_page_reads(svc, after=_hold)
    leader = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
    try:
        assert await asyncio.to_thread(entered.wait, 5)       # the old rows are read
        joiner = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
        await asyncio.sleep(0.02)
        svc.supabase.rows.append(_market(0))                  # the write commits …
        svc._invalidate_market_page_memo("test: a Market write")   # … and says so
    finally:
        release.set()
    old, new = await leader, await joiner

    assert _market(0)["id"] not in {a["id"] for a in old["articles"]}
    assert new["articles"][0]["id"] == _market(0)["id"], "the joiner got the pre-write page"
    assert len(reads) == 2


@pytest.mark.asyncio
async def test_a_failing_leader_hands_its_joiners_the_same_typed_failure():
    """An unexpected error in the shared read (not a cache-read failure: those are retried
    and degrade) reaches every joiner as that error — which the endpoint maps to an
    APIErrorResponse — never as a hang."""
    svc = _service([_market(i) for i in range(3)])
    entered, release = threading.Event(), threading.Event()

    def _boom(limit, offset):
        entered.set()
        release.wait(5)
        raise ValueError("a malformed row")

    svc._get_cached_market_page = _boom
    leader = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        joiner = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
        await asyncio.sleep(0.02)
    finally:
        release.set()
    for task in (leader, joiner):
        with pytest.raises(ValueError, match="a malformed row"):
            await asyncio.wait_for(task, timeout=5)
    assert svc._market_memo().inflight == {}


def test_a_write_finishing_after_its_loop_closed_still_drops_the_memory(caplog):
    """Shutdown: the worker thread cannot post to a closed loop — it drops the memory
    itself (no reader can be on that loop any more) and says so."""
    svc = _service([_market(i) for i in range(5)])
    _page0(svc)
    assert svc._market_memo().pages
    before = svc._market_memo().generation
    loop = asyncio.new_event_loop()
    loop.close()
    svc._post_market_page_invalidation(loop, "Market row write")
    assert not svc._market_memo().pages
    assert svc._market_memo().generation == before + 1
    assert "event loop closed before the Market row write finished" in caplog.text


def test_the_memory_exists_on_a_service_built_without_init():
    """Hermetic tests build this service with `object.__new__`; the memory is created on
    first use, never assumed."""
    svc = object.__new__(NewsCacheService)
    assert "_market_page_memo" not in svc.__dict__
    memo = svc._market_memo()
    assert memo is svc._market_memo() and memo.generation == 0 and memo.pages == {}


# ── 14a. Joining the shared page-0 read is bounded ───────────────────────────
#
# Review 2026-10-08: a joiner waited on the shared read with no deadline, so ONE stalled
# Supabase read held every page-0 open that missed the memory. All the joins of one call now
# share `_MARKET_PAGE_JOIN_WAIT_SECONDS`; past it the caller reads on its own and does not
# remember that read, while the read it left keeps running for its leader.

import gc
import logging


def _record_unretrieved(loop):
    """Route the loop's exception handler into a list — after proving it sees a "Future
    exception was never retrieved" at all, so an empty list later is evidence."""
    seen = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: seen.append(ctx))
    probe = loop.create_future()
    probe.set_exception(ValueError("probe"))
    del probe
    gc.collect()
    assert any("never retrieved" in str(c.get("message", "")) for c in seen), \
        "anti-vacuity: the recorder does not see an unretrieved future exception"
    seen.clear()
    return seen, previous


@pytest.mark.asyncio
@pytest.mark.parametrize("leader_outcome", ["answers", "fails"])
async def test_a_stalled_shared_read_cannot_hold_a_page_zero_joiner(monkeypatch, caplog,
                                                                    leader_outcome):
    """The leader's read stalls in its thread. A joiner answers within the bound from a
    read of its own (not remembered); the shared read is NOT cancelled by it leaving, and
    the leader's outcome — its page remembered, or its error — is untouched."""
    monkeypatch.setattr(NewsCacheService, "_MARKET_PAGE_JOIN_WAIT_SECONDS", 0.25)
    caplog.set_level(logging.WARNING, logger=ncs.__name__)
    svc = _service([_market(i) for i in range(12)])
    entered, release = threading.Event(), threading.Event()

    def _stall(n):
        if n == 1:                                   # only the leader's read stalls
            entered.set()
            release.wait(5)
            if leader_outcome == "fails":
                raise ValueError("a malformed row")

    reads = _count_page_reads(svc, before=_stall)
    loop = asyncio.get_running_loop()
    seen, previous = _record_unretrieved(loop)
    try:
        leader = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            shared = svc._market_memo().inflight[50]
            started = time.monotonic()
            env = await asyncio.wait_for(svc.get_market_news(limit=50, offset=0), timeout=3)
            waited = time.monotonic() - started

            assert not leader.done(), "anti-vacuity: the leader's read is still stalled"
            assert 0.2 <= waited < 2.5, f"the joiner answered after {waited:.2f} s"
            assert [a["id"] for a in env["articles"]] == [_market(i)["id"] for i in range(12)]
            assert reads == [(50, 0), (50, 0)], "the joiner did not read on its own"
            assert not svc._market_memo().pages, "the joiner's own read was remembered"
            assert not shared.done(), "the joiner that gave up cancelled the shared read"
            joins = [r for r in caplog.records if r.levelno == logging.WARNING
                     and "Market page-0 join" in r.getMessage()]
            assert len(joins) == 1, [r.getMessage() for r in caplog.records]
            assert f"scope={MARKET_SCOPE}, limit=50" in joins[0].getMessage()
            said = re.search(r"after (\d+\.\d) s", joins[0].getMessage())
            assert said and float(said.group(1)) >= 0.2, joins[0].getMessage()
        finally:
            release.set()

        if leader_outcome == "answers":
            old = await asyncio.wait_for(leader, timeout=5)
            assert [a["id"] for a in old["articles"]] == [_market(i)["id"] for i in range(12)]
            assert 50 in svc._market_memo().pages, "the leader's read was no longer remembered"
        else:
            with pytest.raises(ValueError, match="a malformed row"):
                await asyncio.wait_for(leader, timeout=5)
            assert not svc._market_memo().pages
        assert svc._market_memo().inflight == {}
        del shared, leader
        gc.collect()
        await asyncio.sleep(0)
        assert not [c for c in seen if "never retrieved" in str(c.get("message", ""))], seen
    finally:
        loop.set_exception_handler(previous)


@pytest.mark.asyncio
async def test_rejoining_after_a_write_spends_the_same_join_budget(monkeypatch):
    """The bound is per CALL, not per join: a joiner whose read crossed a Market write
    rejoins (`_MARKET_PAGE_MAX_REJOINS`), and the next read it joins gets only what is left
    of the budget. Per join, two joins would hold it ~0.85 s here; together they stop at
    ~0.5 s."""
    monkeypatch.setattr(NewsCacheService, "_MARKET_PAGE_JOIN_WAIT_SECONDS", 0.5)
    svc = _service([_market(i) for i in range(4)])
    reads = _count_page_reads(svc)
    loop = asyncio.get_running_loop()
    memo = svc._market_memo()
    first, second = loop.create_future(), loop.create_future()
    memo.inflight[50] = first                       # a read another request is leading
    started = time.monotonic()
    joiner = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
    try:
        await asyncio.sleep(0.35)
        assert not joiner.done(), "anti-vacuity: the caller joined the planted read"
        stale = memo.generation
        svc._invalidate_market_page_memo("test: a Market write landed mid-read")
        memo.inflight[50] = second                  # the next read, which stalls
        first.set_result((([_market(99)], False), stale))
        env = await asyncio.wait_for(joiner, timeout=3)
        waited = time.monotonic() - started
    finally:
        memo.inflight.pop(50, None)
        second.cancel()

    assert 0.45 <= waited < 0.75, f"the second join got a fresh budget ({waited:.2f} s)"
    assert [a["id"] for a in env["articles"]] == [_market(i)["id"] for i in range(4)], \
        "the caller was served the read that crossed the write"
    assert len(reads) == 1 and not memo.pages


# ── 14b. Structural: every write of `ticker_news_cache` drops the Market memory ──
#
# The behavioural tests above cover today's writers. These pin the SHAPE, so a writer
# added tomorrow cannot skip the invalidation unnoticed (review: "the structural guard
# covers only `_build_and_cache_rows`"). AST-based: comments and docstrings are not code.

_WRITE_METHODS = {"update", "upsert", "delete", "insert"}
_ALLOWED_WRITERS = {
    "NewsCacheService._build_and_cache_rows",
    "NewsCacheService._update_enrichment_row._do",
    "NewsCacheService.cleanup_expired_cache._delete",
}


def _ncs_source() -> str:
    return _inspect.getsource(ncs)


def _qualified_defs(tree):
    """Yield (qualified name, def node) for every function, nested ones included."""
    def _walk(node, prefix):
        for child in _ast.iter_child_nodes(node):
            if isinstance(child, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
                name = f"{prefix}.{child.name}" if prefix else child.name
                if not isinstance(child, _ast.ClassDef):
                    yield name, child
                yield from _walk(child, name)
            else:
                yield from _walk(child, prefix)
    yield from _walk(tree, "")


def _own_nodes(fn):
    """The nodes of `fn` itself, not of the functions nested inside it."""
    stack = list(_ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.Lambda)):
            stack.extend(_ast.iter_child_nodes(node))


def _method(tree, name):
    for qual, fn in _qualified_defs(tree):
        if qual == f"NewsCacheService.{name}":
            return fn
    raise AssertionError(f"NewsCacheService.{name} is gone — this guard has drifted")


def _is_self_call(node, attr):
    return (isinstance(node, _ast.Call) and isinstance(node.func, _ast.Attribute)
            and node.func.attr == attr and isinstance(node.func.value, _ast.Name)
            and node.func.value.id == "self")


def _writes_the_news_table(call) -> bool:
    if not (isinstance(call.func, _ast.Attribute) and call.func.attr in _WRITE_METHODS):
        return False
    node = call.func.value
    while isinstance(node, (_ast.Call, _ast.Attribute)):
        if (isinstance(node, _ast.Call) and isinstance(node.func, _ast.Attribute)
                and node.func.attr == "table" and node.args
                and isinstance(node.args[0], _ast.Constant)
                and node.args[0].value == "ticker_news_cache"):
            return True
        node = node.func if isinstance(node, _ast.Call) else node.value
    return False


def _guard_every_table_write_is_allow_listed(src):
    tree = _ast.parse(src)
    found = set()
    for qual, fn in _qualified_defs(tree):
        if any(isinstance(n, _ast.Call) and _writes_the_news_table(n) for n in _own_nodes(fn)):
            found.add(qual)
    assert found == _ALLOWED_WRITERS, (
        f"ticker_news_cache is written from {sorted(found)}; only {sorted(_ALLOWED_WRITERS)} "
        f"are known to drop the Market page-0 memory — route a new writer through "
        f"`_market_write_off_loop` and list it here"
    )


def _guard_rows_are_written_only_through_the_helper(src):
    tree = _ast.parse(src)
    homes = [
        qual for qual, fn in _qualified_defs(tree) for n in _own_nodes(fn)
        if isinstance(n, _ast.Attribute) and n.attr == "_build_and_cache_rows"
        and isinstance(n.ctx, _ast.Load)
    ]
    assert homes, "anti-vacuity: `_build_and_cache_rows` is referenced nowhere"
    assert set(homes) == {"NewsCacheService._write_rows_off_loop"}, (
        f"`_build_and_cache_rows` is reached outside `_write_rows_off_loop`: {sorted(homes)}"
    )
    helper = _method(tree, "_write_rows_off_loop")
    assert any(isinstance(n, _ast.Compare) and isinstance(n.left, _ast.Name)
               and n.left.id == "cache_key" and isinstance(n.ops[0], _ast.Eq)
               and isinstance(n.comparators[0], _ast.Name)
               and n.comparators[0].id == "MARKET_SCOPE" for n in _own_nodes(helper)), \
        "`_write_rows_off_loop` no longer singles out the Market's rows"
    assert any(_is_self_call(n, "_market_write_off_loop") for n in _own_nodes(helper)), \
        "a Market row write no longer goes through `_market_write_off_loop`"


def _passes_to_wrapper(fn, arg_name) -> bool:
    return any(
        _is_self_call(n, "_market_write_off_loop")
        and any(isinstance(a, _ast.Name) and a.id == arg_name for a in n.args)
        for n in _own_nodes(fn)
    )


def _guard_enrichment_and_cleanup_go_through_the_wrapper(src):
    tree = _ast.parse(src)
    assert _passes_to_wrapper(_method(tree, "_update_enrichment_row"), "_do"), \
        "a Market enrichment UPDATE no longer drops the memory"
    cleanup = _method(tree, "cleanup_expired_cache")
    assert _passes_to_wrapper(cleanup, "_delete"), "the cleanup DELETE no longer drops the memory"
    callers = {
        qual for qual, fn in _qualified_defs(tree) for n in _own_nodes(fn)
        if _is_self_call(n, "_update_enrichment_row")
    }
    assert callers == {"NewsCacheService._enrich_articles_uncached"}, (
        f"`_update_enrichment_row` gained a caller ({sorted(callers)}) that this guard has "
        f"not checked passes scope=MARKET_SCOPE for Market rows"
    )
    enrich = _method(tree, "_enrich_articles_uncached")
    assert any(
        _is_self_call(n, "_update_enrichment_row")
        and any(k.arg == "scope" and isinstance(k.value, _ast.Name)
                and k.value.id == "MARKET_SCOPE" for k in n.keywords)
        for n in _own_nodes(enrich)
    ), "Market rows are enriched without scope=MARKET_SCOPE — their UPDATE keeps the memory"


def _finally_calls(try_node, attr) -> bool:
    return any(_is_self_call(n, attr) for stmt in try_node.finalbody for n in _ast.walk(stmt))


def _guard_the_wrapper_drops_after_the_thread_and_on_exit(src):
    tree = _ast.parse(src)
    wrapper = _method(tree, "_market_write_off_loop")
    inner = [n for n in _ast.walk(wrapper) if isinstance(n, _ast.FunctionDef)]
    assert inner, "the worker-thread function is gone"
    assert any(isinstance(t, _ast.Try) and _finally_calls(t, "_post_market_page_invalidation")
               for t in _ast.walk(inner[0])), \
        "the worker thread no longer drops the memory once its write has finished"
    assert any(isinstance(t, _ast.Try) and _finally_calls(t, "_invalidate_market_page_memo")
               for t in _own_nodes(wrapper)), \
        "the awaiting coroutine no longer drops the memory on its way out"


def _guard_page_zero_has_its_own_takeover_future(src):
    tree = _ast.parse(src)
    market = _method(tree, "get_market_news")
    assert any(_is_self_call(n, "_market_page_zero") for n in _own_nodes(market)), \
        "page 0 no longer goes through `_market_page_zero`"
    zero = _method(tree, "_market_page_zero")
    assert not any(_is_self_call(n, "_deduped") for n in _ast.walk(zero)), \
        "page 0 joins through `_deduped`, which hands a cancelled leader's CancelledError on"
    handlers = [n for n in _ast.walk(zero) if isinstance(n, _ast.ExceptHandler)]
    takeover = [h for h in handlers if isinstance(h.type, _ast.Name)
                and h.type.id == "_MarketPageLeaderCancelled"]
    assert takeover and any(isinstance(s, _ast.Continue) for s in takeover[0].body), \
        "a joiner of a cancelled leader no longer takes over"
    cancel = [h for h in handlers if isinstance(h.type, _ast.Attribute)
              and h.type.attr == "CancelledError"]
    assert cancel and any(
        isinstance(n, _ast.Call) and isinstance(n.func, _ast.Name)
        and n.func.id == "_MarketPageLeaderCancelled"
        for n in _ast.walk(cancel[0])
    ), "a cancelled leader no longer settles its joiners with `_MarketPageLeaderCancelled`"


def _guard_the_fence_is_captured_before_the_read(src):
    tree = _ast.parse(src)
    read = _method(tree, "_read_market_page")
    fence = [n.lineno for n in _ast.walk(read) if isinstance(n, _ast.Assign)
             and any(isinstance(t, _ast.Name) and t.id == "generation" for t in n.targets)]
    first_read = [n.lineno for n in _ast.walk(read) if isinstance(n, _ast.Call)
                  and isinstance(n.func, _ast.Attribute) and n.func.attr == "to_thread"]
    retry_loop = [n.lineno for n in _ast.walk(read) if isinstance(n, _ast.For)]
    assert fence and first_read and retry_loop, "anti-vacuity: the fence or the read is gone"
    assert max(fence) < min(retry_loop + first_read), (
        "the generation is captured after the read began (or again per attempt) — a write "
        "during the first attempt would be missed"
    )


GUARDS: dict = {
    "allow_listed_writers": _guard_every_table_write_is_allow_listed,
    "rows_through_the_helper": _guard_rows_are_written_only_through_the_helper,
    "enrichment_and_cleanup": _guard_enrichment_and_cleanup_go_through_the_wrapper,
    "wrapper_drops_twice": _guard_the_wrapper_drops_after_the_thread_and_on_exit,
    "takeover_future": _guard_page_zero_has_its_own_takeover_future,
    "fence_before_read": _guard_the_fence_is_captured_before_the_read,
}


@pytest.mark.parametrize("name", sorted(GUARDS))
def test_memory_guard_holds_on_the_real_source(name):
    GUARDS[name](_ncs_source())


def _replace(old: str, new: str) -> _Callable[[str], str]:
    def mutate(src: str) -> str:
        assert src.count(old) == 1, f"mutation anchor not unique ({src.count(old)}): {old!r}"
        return src.replace(old, new)
    return mutate


_NEW_WRITER = '''

    def _sneaky_writer(self):
        self.supabase.table("ticker_news_cache").upsert([]).execute()
'''

MUTATIONS = [
    ("new-upsert-site", "allow_listed_writers",
     _replace("\n\n# ── Singleton", _NEW_WRITER + "\n\n# ── Singleton")),
    ("direct-build-call", "rows_through_the_helper",
     _replace("        written = await self._write_rows_off_loop(\n            scope, raw,",
              "        written = await asyncio.to_thread(\n            self._build_and_cache_rows,"
              "\n            scope, raw,")),
    ("market-rows-not-singled-out", "rows_through_the_helper",
     _replace("        if cache_key == MARKET_SCOPE:\n            return await self._market_write_off_loop(",
              "        if cache_key == 'never':\n            return await self._market_write_off_loop(")),
    ("market-update-unwrapped", "enrichment_and_cleanup",
     _replace('await self._market_write_off_loop("Market enrichment update", _do)',
              "await asyncio.to_thread(_do)")),
    ("cleanup-not-invalidating", "enrichment_and_cleanup",
     _replace('await self._market_write_off_loop("expired-row cleanup", _delete)',
              "await asyncio.to_thread(_delete)")),
    ("unwrapped-update-call", "enrichment_and_cleanup",
     _replace("        if not raw:\n            return 0\n",
              "        if not raw:\n            return 0\n"
              "        await self._update_enrichment_row('id', {})\n")),
    ("market-scope-keyword-dropped", "enrichment_and_cleanup",
     _replace('self._update_enrichment_row(row["id"], update_data, scope=MARKET_SCOPE)',
              'self._update_enrichment_row(row["id"], update_data)')),
    ("no-thread-side-drop", "wrapper_drops_twice",
     _replace("                self._post_market_page_invalidation(loop, reason)",
              "                pass")),
    ("no-exit-drop", "wrapper_drops_twice",
     _replace("        try:\n            return await asyncio.to_thread(_write_then_post)\n"
              "        finally:\n            self._invalidate_market_page_memo(reason)",
              "        return await asyncio.to_thread(_write_then_post)")),
    ("page-zero-via-deduped", "takeover_future",
     _replace("            read = await self._market_page_zero(limit)",
              "            read = await self._deduped(\n"
              "                MARKET_SCOPE + '#page0',\n"
              "                lambda: self._read_market_page(limit, 0, memoize=True),\n"
              "            )")),
    ("no-takeover", "takeover_future",
     _replace("                    limit,\n                )\n                continue\n",
              "                    limit,\n                )\n                raise\n")),
    ("cancel-handed-on", "takeover_future",
     _replace("                        _MarketPageLeaderCancelled(f\"page-0 read (limit={limit}) cancelled\")",
              "                        asyncio.CancelledError()")),
    ("fence-per-attempt", "fence_before_read",
     _replace("        generation = self._market_memo().generation\n        for attempt in (1, 2):",
              "        for attempt in (1, 2):\n            generation = self._market_memo().generation")),
    ("fence-after-read", "fence_before_read",
     _replace("            if memoize:\n                self._market_page_memo_put(",
              "            generation = self._market_memo().generation\n"
              "            if memoize:\n                self._market_page_memo_put(")),
]


@pytest.mark.parametrize("label,guard,mutate", MUTATIONS, ids=[m[0] for m in MUTATIONS])
def test_every_memory_guard_kills_its_mutation(label, guard, mutate):
    src = _ncs_source()
    mutated = mutate(src)
    assert mutated != src, f"mutation {label!r} changed nothing"
    _ast.parse(mutated)                       # a mutation must still be valid Python
    with pytest.raises(AssertionError):
        GUARDS[guard](mutated)


def test_every_memory_guard_has_a_mutation():
    covered = {m[1] for m in MUTATIONS}
    assert covered == set(GUARDS), f"guards with no mutation: {sorted(set(GUARDS) - covered)}"


def test_a_writer_named_only_in_comments_does_not_satisfy_the_guards():
    """The control: the AST sees code, not prose. A wrapper call that survives only in a
    comment or a docstring must fail the guard it would otherwise satisfy."""
    src = _ncs_source()
    real = 'await self._market_write_off_loop("expired-row cleanup", _delete)'
    prose = ('await asyncio.to_thread(_delete)  # ' + real + '\n'
             '            """' + real + '"""')
    with pytest.raises(AssertionError, match="cleanup DELETE"):
        _guard_enrichment_and_cleanup_go_through_the_wrapper(src.replace(real, prose, 1))


# ── 15. Review 2026-12-21 — the Market writer and the enrichment path ──────────────
#
# Seven findings, each pinned here end to end on the in-memory table:
#   F1 market-syndicated-copy-duplicates        F5 market-renewal-rewrites-verdict-inputs
#   F2 market-unrenewed-row-expiry-left-shift   F6 overlapping-enrich-batches-double-bill
#   F3 market-feed-depth-gap                    F7 unenrichable-article-rebilled-every-pass
#   F4 market-cold-path-limit-blind

def _refresh(svc, raws, model=None):
    _stub_raw(svc, raws)
    svc.gemini = model or _Model(lambda t: "market")
    return asyncio.run(svc.refresh_scope_news(MARKET_SCOPE, limit=50))


def _expire_before(svc, instant):
    """The clock moves on to `instant`: every row that expires before it is expired."""
    past = (NOW - timedelta(minutes=1)).isoformat()
    for r in svc.supabase.rows:
        if r.get("expires_at") and r["expires_at"] < instant.isoformat():
            r["expires_at"] = past


def _hours_left(row):
    return (datetime.fromisoformat(row["expires_at"]) - datetime.now(timezone.utc)
            ).total_seconds() / 3600


# F1 ─ a later wire's copy of a cached story is not written beside it

def test_f1_a_later_syndicated_copy_is_dropped_and_the_first_copy_renewed(labels):
    svc = _service()
    _refresh(svc, [_raw(5, "Fed holds rates steady as inflation cools")])
    [first] = svc.supabase.scope_rows(MARKET_SCOPE)
    first["expires_at"] = (NOW + timedelta(hours=1)).isoformat()            # ageing
    # A higher-tier wire's copy, published later, different url, cosmetic differences.
    copy = dict(_raw(1, "FED holds rates steady — as inflation cools!"),
                url="https://reuters.example/fed-holds")
    model = _Model(lambda t: "market")
    _refresh(svc, [copy], model)

    rows = svc.supabase.scope_rows(MARKET_SCOPE)
    assert [r["id"] for r in rows] == [first["id"]], "the copy was written beside the first"
    assert model.calls == [], "a dropped copy must not cost a model call"
    assert _hours_left(rows[0]) > ncs.MARKET_CACHE_TTL_HOURS - 1, "the first copy was not renewed"
    svc._invalidate_market_page_memo("test")
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert [a["id"] for a in env["articles"]] == [first["id"]]


def test_f1_the_original_and_its_copy_in_one_later_fetch_renew_only_the_original(labels):
    svc = _service()
    original = _raw(5, "Oil slides as OPEC weighs output hike")
    _refresh(svc, [original])
    copy = dict(_raw(2, "Oil slides as OPEC weighs output hike"), url="https://wire.example/oil")
    model = _Model(lambda t: "market")
    _refresh(svc, [copy, original, _raw(1, "Treasury yields edge higher")], model)
    ext = sorted(r["external_id"] for r in svc.supabase.scope_rows(MARKET_SCOPE))
    assert ext == ["https://g/1", "https://g/5"]
    assert model.calls == [["Treasury yields edge higher"]], "only the new story is judged"


def test_f1_a_failed_lookup_writes_as_before(labels, caplog):
    svc = _service()
    _refresh(svc, [_raw(5, "Fed holds rates steady")])
    svc.supabase.fail_copy_lookup = True
    _refresh(svc, [dict(_raw(1, "Fed holds rates steady"), url="https://wire.example/fed")])
    assert len(svc.supabase.scope_rows(MARKET_SCOPE)) == 2, "fail-open: today's behaviour"
    assert "cached-headline lookup failed" in caplog.text


def test_f1_one_copy_lookup_blip_is_retried_and_the_copy_is_still_dropped(labels, monkeypatch):
    """Review 2026-12-21: the lookup was a single bare read. One transient blip wrote the
    copy, and from then on its own id counted as a renewal on every later write — the
    headline showed twice for as long as either wire was fetched. Retried like the
    existence lookup (`retry_idempotent_sync`)."""
    import httpx

    import app.utils.supabase_errors as supabase_errors

    monkeypatch.setattr(supabase_errors.time, "sleep", lambda *_a: None)
    svc = _service()
    _refresh(svc, [_raw(5, "Fed holds rates steady as inflation cools")])
    [first] = svc.supabase.scope_rows(MARKET_SCOPE)
    svc.supabase.reads.clear()
    svc.supabase.copy_lookup_errors = [httpx.RemoteProtocolError("Server disconnected")]
    copy = dict(_raw(1, "Fed holds rates steady as inflation cools"),
                url="https://reuters.example/fed")
    model = _Model(lambda t: "market")
    _refresh(svc, [copy], model)
    assert svc.supabase.reads.count("copies") == 2, "the blip was not retried"
    assert [r["id"] for r in svc.supabase.scope_rows(MARKET_SCOPE)] == [first["id"]], \
        "one blip wrote the copy beside the first"
    for _ in range(2):                                  # healthy writes afterwards
        _refresh(svc, [copy, _raw(5, "Fed holds rates steady as inflation cools")], model)
    svc._invalidate_market_page_memo("test")
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert [a["id"] for a in env["articles"]] == [first["id"]]
    assert model.calls == []


def test_f1_untitled_rows_are_never_taken_for_copies(labels):
    held = _market(3)
    held["headline"] = ""                       # a blank stored headline (legacy row)
    svc = _service([held])
    blank = dict(_raw(1, None), url="https://wire.example/untitled")
    _refresh(svc, [blank, _raw(2, "")])
    assert {r["external_id"] for r in svc.supabase.scope_rows(MARKET_SCOPE)} == {
        held["external_id"], "https://wire.example/untitled", "https://g/2"}


def test_f1_an_expired_cached_copy_does_not_hold_the_story_back(labels):
    old = _market(30)
    old["headline"] = "Fed holds rates steady"
    old["expires_at"] = (NOW - timedelta(minutes=5)).isoformat()            # gone from the feed
    svc = _service([old])
    _refresh(svc, [_raw(1, "Fed holds rates steady")])
    ext = {r["external_id"] for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert "https://g/1" in ext, "a story whose only copy expired must be written again"


# F2 ─ a mid-list row never expires before an older one

def _served_then_refreshed(svc, refetch, *, page=10):
    page0 = asyncio.run(svc.get_market_news(limit=page, offset=0))
    _refresh(svc, refetch)
    return page0


def test_f2_a_row_the_refresh_did_not_fetch_is_renewed_and_no_story_is_skipped(labels):
    rows = [_market(i) for i in range(40)]
    rows[5]["expires_at"] = (NOW + timedelta(minutes=2)).isoformat()      # about to lapse
    svc = _service(rows)
    # The refresh fetches rows 0-3 and 7 — not 5 (a cooled-off buzz rescue, a copy).
    page0 = _served_then_refreshed(svc, [_raw_for(rows[i]) for i in (0, 1, 2, 3, 7)])
    assert _hours_left(svc.supabase.scope_rows(MARKET_SCOPE)[5]) > 30
    _expire_before(svc, NOW + timedelta(minutes=10))                       # time passes
    page1 = asyncio.run(svc.get_market_news(limit=10, offset=len(page0["articles"])))
    served = [a["id"] for a in page0["articles"] + page1["articles"]]
    assert served == [r["id"] for r in rows[:20]], "a story was skipped"


def test_f2_documented_without_a_write_a_served_row_expiring_first_still_shifts_left():
    """The pager's guarantee rests on the WRITER keeping expiry monotone in publish order.
    A row that lapses before an older one with no Market write in between (only a legacy
    row can: every write now renews forward) still moves later stories one place left —
    documented here so the dependency is visible."""
    rows = [_market(i) for i in range(40)]
    svc = _service(rows)
    page0 = asyncio.run(svc.get_market_news(limit=10, offset=0))
    svc.supabase.scope_rows(MARKET_SCOPE)[5]["expires_at"] = (NOW - timedelta(minutes=1)).isoformat()
    page1 = asyncio.run(svc.get_market_news(limit=10, offset=10))
    assert [a["id"] for a in page1["articles"]] == [r["id"] for r in rows[11:21]]


def test_f2_the_renewal_never_revives_shortens_or_touches_undated_rows(labels):
    rows = [_market(i) for i in range(12)]
    rows[2]["expires_at"] = (NOW - timedelta(minutes=1)).isoformat()      # expired
    rows[3]["published_at"] = None                                         # undated
    rows[3]["expires_at"] = (NOW + timedelta(minutes=3)).isoformat()
    rows[4]["expires_at"] = (NOW + timedelta(days=5)).isoformat()          # longer already
    svc = _service(rows)
    _refresh(svc, [_raw_for(rows[0]), _raw_for(rows[9])])
    held = {r["id"]: r for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert held[rows[2]["id"]]["expires_at"] < NOW.isoformat(), "an expired row was revived"
    assert held[rows[3]["id"]]["expires_at"] == rows[3]["expires_at"], "an undated row moved"
    assert held[rows[4]["id"]]["expires_at"] == rows[4]["expires_at"], "a longer life was cut"
    assert _hours_left(held[rows[6]["id"]]) > 30, "a row inside the span was not renewed"
    assert held[rows[11]["id"]]["expires_at"] == FAR, "a row OLDER than the write was touched"
    [(payload, _filters, _n)] = svc.supabase.updates
    assert set(payload) == {"expires_at"}, "the renewal carries no AI or verdict column"


def test_f2_no_renewal_after_a_failed_write_or_an_empty_fetch(labels):
    rows = [_market(i) for i in range(5)]
    svc = _service(rows)
    svc.supabase.fail_upserts = True
    _refresh(svc, [_raw_for(rows[0])])
    _refresh(svc, [])
    assert svc.supabase.updates == []


def test_f2_a_failed_renewal_is_a_warning_never_a_lost_write(labels, caplog):
    svc = _service()
    svc.supabase.fail_updates = True
    assert _refresh(svc, [_raw(1, "Fed holds rates steady")]) == 1
    assert len(svc.supabase.scope_rows(MARKET_SCOPE)) == 1
    assert "Market expiry renewal failed" in caplog.text


def test_f2_ticker_scopes_get_no_market_renewal_only_their_own_live_one():
    """A ticker write never runs the Market's renewal or revival. Since review #4 it runs
    its own: ONE expires_at-only UPDATE of its own scope's LIVE rows at or after its
    oldest instant (a same-second group lives and dies as one), never shortening one."""
    svc = _service()
    raw = _raw(1, "Apple ships a new iPhone", symbol="AAPL")
    svc._build_and_cache_rows("AAPL", [raw], 50, "AAPL", "t", True)
    [(payload, filters, _n)] = svc.supabase.updates
    assert set(payload) == {"expires_at"}
    ops = {(c, o) for c, o, _ in filters}
    assert ("ticker", "eq") in ops and ("expires_at", "gte") in ops and ("expires_at", "lt") in ops
    assert ("published_at", "gte") in ops and ("published_at", "lte") in ops
    assert all(v != MARKET_SCOPE for c, o, v in filters if c == "ticker")
    [row] = svc.supabase.scope_rows("AAPL")
    assert abs(_hours_left(row) - ncs.CACHE_TTL_HOURS) < 0.1


def test_f2_a_ticker_history_write_renews_nothing():
    """A history write renews no OTHER row: its one expiry update is scoped to the ids it
    wrote and only ever lengthens (`expires_at < E`, review #5) — never a published_at
    range like the newest-page renewal, never the Market scope."""
    svc = _service()
    raw = _raw(1, "Apple ships a new iPhone", symbol="AAPL")
    expires = datetime.now(timezone.utc) + timedelta(hours=2)
    svc._build_and_cache_rows("AAPL", [raw], 50, "AAPL", "t", True, expires_at=expires)
    [(payload, filters, _n)] = svc.supabase.updates
    assert payload == {"expires_at": expires.isoformat()}
    assert ("ticker", "eq", "AAPL") in filters
    assert ("expires_at", "lt", expires.isoformat()) in filters
    [ids] = [f[2] for f in filters if f[:2] == ("external_id", "in")]
    assert ids == [ncs.article_external_id(raw, 0)]
    assert not any(f[0] == "published_at" for f in filters)


# F3 ─ the Market feed reaches back past one page

def test_f3_market_rows_outlive_a_weekend_morning_and_ticker_rows_do_not_change(labels):
    friday_close = datetime(2026, 12, 18, 16, 0, tzinfo=ncs.ET)
    saturday_morning = datetime(2026, 12, 19, 9, 0, tzinfo=ncs.ET)
    assert timedelta(hours=ncs.MARKET_CACHE_TTL_HOURS) > saturday_morning - friday_close
    assert 36 <= ncs.MARKET_CACHE_TTL_HOURS <= 48
    assert ncs.CACHE_TTL_HOURS == 6
    svc = _service()
    _refresh(svc, [_raw(1, "Fed holds rates steady")])
    [row] = svc.supabase.scope_rows(MARKET_SCOPE)
    assert abs(_hours_left(row) - ncs.MARKET_CACHE_TTL_HOURS) < 0.1


def test_f3_the_deepest_page_survives_a_heavily_hidden_cache():
    """offset 500 + limit 50 wants 551 stories; at 65% hidden that is ~1575 rows — past
    the old 1000-row scan guard, inside the new one, and still read in 1000-row reads."""
    rows = []
    for i in range(1700):
        rows.append(_company(i) if i % 20 < 13 else _market(i))
    svc = _service(rows)
    svc.supabase.max_rows = 1000                # a clamped read must never look like the end
    page, has_more = svc._get_cached_market_page(50, 500)
    market_ids = [r["id"] for r in rows if "Fed watch" in r["headline"]]
    assert [r["id"] for r in page] == market_ids[500:550]
    assert has_more is True
    assert svc.supabase.reads == ["scan", "scan", "page_rows"], \
        "1000-row scans (PostgREST clamps a larger range), then ONE read of the page's rows"


def test_f3_the_bulk_corpus_still_caps_the_market_bucket():
    rows = [_market(i, hours_ago=i * 0.1) for i in range(300)] + [
        _cache_row(i, f"Apple story {i}", scope="AAPL") for i in range(8)]
    svc = _service(rows)
    corpus = svc.get_cached_bulk([MARKET_SCOPE, "AAPL"], 25)
    assert [r["id"] for r in corpus[MARKET_SCOPE]] == [r["id"] for r in rows[:25]]
    assert len(corpus["AAPL"]) == 8


# F4 ─ the cold fetch writes a full page whatever the first caller asked for

def test_f4_a_small_leader_and_a_full_page_joiner_each_get_their_own_page(labels):
    svc = _service()
    _stub_raw(svc, [_raw(i, f"Fed watch {i}: yields edge higher") for i in range(50)])
    svc.gemini = _Model(lambda t: "market", delay=0.05)

    async def _both():
        small = asyncio.create_task(svc.get_market_news(limit=3, offset=0))
        await asyncio.sleep(0.01)
        full = asyncio.create_task(svc.get_market_news(limit=50, offset=0))
        return await small, await full

    small, full = asyncio.run(_both())
    assert len(svc.supabase.scope_rows(MARKET_SCOPE)) == 50, "the cache was seeded with 3 rows"
    assert len(small["articles"]) == 3 and small["has_more"] is True
    assert len(full["articles"]) == 50
    assert [a["id"] for a in small["articles"]] == [a["id"] for a in full["articles"][:3]]


def test_f4_a_slice_never_says_more_when_the_cache_cannot_be_read_back(labels, caplog):
    svc = _service()
    _stub_raw(svc, [_raw(i, f"Fed watch {i}: yields edge higher") for i in range(10)])
    svc.gemini = _Model(lambda t: "market")
    # read 1 = page 0 (empty, a miss); 2-3 = the cold read-back; 4-5 = this caller's page.
    svc.supabase.fail_read_calls = {2, 3, 4, 5}
    env = asyncio.run(svc.get_market_news(limit=3, offset=0))
    assert len(env["articles"]) == 3 and env["has_more"] is False
    assert "serving a slice of the shared page" in caplog.text


def test_f4_a_slice_never_inherits_the_shared_pages_has_more(labels):
    """The shared page says more (a refresh landed rows while the model worked), but THIS
    caller's own page cannot be read: its slice must not invite a page it cannot back."""
    svc = _service()
    _stub_raw(svc, [_raw(i, f"Fed watch {i}: yields edge higher") for i in range(50)])

    def _a_refresh_lands(_titles):
        if len(svc.supabase.scope_rows(MARKET_SCOPE)) < 60:
            svc.supabase.rows.extend(_market(1000 + i) for i in range(10))

    svc.gemini = _Model(lambda t: "market", on_call=_a_refresh_lands)
    # read 1 = page 0 (a miss); 2 = the cold read-back (succeeds, has_more true);
    # 3-4 = this caller's own limit-3 page.
    svc.supabase.fail_read_calls = {3, 4}
    env = asyncio.run(svc.get_market_news(limit=3, offset=0))
    assert len(env["articles"]) == 3 and env["has_more"] is False


def test_f4_the_read_only_page_is_cut_per_caller_without_paging(labels):
    svc = _service([_market(0)])
    svc.supabase.fail_reads = 10 ** 6
    _stub_raw(svc, [_raw(i, f"Fed watch {i}: yields edge higher") for i in range(10)])
    env = asyncio.run(svc.get_market_news(limit=3, offset=0))
    assert len(env["articles"]) == 3 and env["has_more"] is False
    assert svc.supabase.upserts == []


def test_f4_a_failed_cold_fetch_reaches_every_caller_as_a_failure(labels):
    svc = _service()

    async def _boom(limit, from_date=None):
        raise RuntimeError("fmp 502")

    svc._fetch_market_raw = _boom
    env = asyncio.run(svc.get_market_news(limit=3, offset=0))
    assert env["articles"] == [] and env.get("fetch_failed") is True


# F5 ─ a renewal never rewrites what the verdict and the order key were built from

def test_f5_a_refetched_row_keeps_its_stored_headline_and_publish_time(labels):
    rows = [_market(i) for i in range(6)]
    svc = _service(rows)
    before = {r["id"]: (r["headline"], r["published_at"]) for r in rows}
    moved = dict(_raw_for(rows[2]), title="Acme Robotics recalls its delivery robots",
                 publishedDate=(NOW - timedelta(days=3)).isoformat())
    _refresh(svc, [_raw_for(rows[0]), moved])
    after = {r["id"]: (r["headline"], r["published_at"])
             for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert after == before
    assert _hours_left(svc.supabase.scope_rows(MARKET_SCOPE)[2]) > 30, "still renewed"


def test_f5_the_pre_pass_failure_path_merges_stored_values_too(labels):
    rows = [_market(i) for i in range(3)]
    svc = _service(rows)
    svc.supabase.fail_prepass = 2
    renamed = dict(_raw_for(rows[1]), title="Acme Robotics names a new finance chief")
    _refresh(svc, [renamed, _raw(9, "A brand new story")])
    held = {r["external_id"]: r for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert held[rows[1]["external_id"]]["headline"] == rows[1]["headline"]
    assert "https://g/9" not in held, "R5-1: a new row is never merged without its verdict"


def test_f5_a_blank_stored_headline_never_reaches_the_not_null_column():
    svc = _service()
    raw = _raw(1, "Fed holds rates steady")
    existing = {"https://g/1": {"headline": None, "published_at": None}}
    svc._build_and_cache_rows(MARKET_SCOPE, [raw], 50, None, "t", True, {}, existing)
    [(merge, _kw)] = [u for u in svc.supabase.upserts if not u[1].get("ignore_duplicates")]
    assert merge[0]["headline"] == "Fed holds rates steady"
    # An empty stored order key is not a stamp (review 2026-12-21): FMP's sane one dates
    # the row — written back as None it stayed undated, hidden on iOS, for good. Leaving
    # the NULLS-LAST tail for its place by date only shifts later rows right (a repeat).
    assert _instant(merge[0]["published_at"]) == _instant(raw["publishedDate"]), \
        "a stored None kept the row undated over FMP's sane stamp"


def test_f5_ticker_scopes_still_write_what_fmp_sent():
    svc = _service()
    raw = _raw(1, "Apple ships a new iPhone", symbol="AAPL")
    existing = {"https://g/1": {"headline": "old", "published_at": None}}
    svc._build_and_cache_rows("AAPL", [raw], 50, "AAPL", "t", True, {}, existing)
    [(merge, _kw)] = [u for u in svc.supabase.upserts if not u[1].get("ignore_duplicates")]
    assert merge[0]["headline"] == "Apple ships a new iPhone"
    assert merge[0]["published_at"] is not None


# F6 ─ overlapping enrichments bill each row once; the first stored answer wins

def _aapl_rows(n):
    return [_cache_row(i, f"Apple headline {i}", scope="AAPL") for i in range(1, n + 1)]


def test_f6_an_overlapping_scroll_window_does_not_bill_a_row_twice(labels):
    rows = _aapl_rows(20)
    svc = _service(rows)
    model = _Model(lambda t: None, delay=0.05)
    svc.gemini = model

    async def _both():
        window = asyncio.create_task(svc.enrich_articles("AAPL", [r["id"] for r in rows]))
        await asyncio.sleep(0.01)
        tap = asyncio.create_task(svc.enrich_articles("AAPL", [rows[2]["id"]]))
        return await window, await tap

    window, tap = asyncio.run(_both())
    sent = [t for call in model.calls for t in call]
    assert sent.count("Apple headline 3") == 1, "row 3 was billed twice"
    assert [a["id"] for a in tap] == [rows[2]["id"]] and tap[0]["ai_processed"]
    assert len(window) == 20
    assert svc._enrich_row_inflight() == {}


def test_f6_a_late_writer_serves_the_stored_summary_and_overwrites_nothing(labels):
    rows = _aapl_rows(1)
    svc = _service(rows)

    def _someone_else_wrote_first(_titles):
        stored = svc.supabase.scope_rows("AAPL")[0]
        stored.update(ai_processed=True, summary_bullets=json.dumps(["Winner.", "Wins."]),
                      sentiment="bullish")

    svc.gemini = _Model(lambda t: None, on_call=_someone_else_wrote_first)
    [served] = asyncio.run(svc.enrich_articles("AAPL", [rows[0]["id"]]))
    assert served["summary_bullets"] == ["Winner.", "Wins."]
    assert served["sentiment"] == "bullish"
    stored = svc.supabase.scope_rows("AAPL")[0]
    assert json.loads(stored["summary_bullets"]) == ["Winner.", "Wins."]


def test_f6_a_null_ai_processed_row_is_still_writable(labels):
    rows = _aapl_rows(1)
    rows[0]["ai_processed"] = None
    svc = _service(rows)
    svc.gemini = _Model(lambda t: None)
    [served] = asyncio.run(svc.enrich_articles("AAPL", [rows[0]["id"]]))
    assert served["ai_processed"] is True
    assert svc.supabase.scope_rows("AAPL")[0]["ai_processed"] is True


# F7 ─ an article the model cannot summarise is not re-billed on every pass

def _corpus(svc, scope="AAPL"):
    return [dict(r) for r in svc.supabase.scope_rows(scope)]


def test_f7_a_refused_article_is_not_resent_on_the_next_pass(labels):
    rows = _aapl_rows(2)
    svc = _service(rows)
    poison = rows[1]["headline"]
    model = _Model(lambda t: None, refuse_for=lambda titles: poison in titles)
    svc.gemini = model
    assert asyncio.run(svc.enrich_window("AAPL", _corpus(svc), cap=25)) == 1
    calls = len(model.calls)
    assert asyncio.run(svc.enrich_window("AAPL", _corpus(svc), cap=25)) == 0
    assert len(model.calls) == calls, "the refused article was sent again"
    # A person's tap no longer asks either (review round 4): it is answered bare.
    [served] = asyncio.run(svc.enrich_articles("AAPL", [rows[1]["id"]]))
    assert len(model.calls) == calls, "a tap re-billed a struck article"
    assert served["id"] == rows[1]["id"] and served["ai_processed"] is False


def test_f7_a_stuck_only_scope_is_neither_admitted_nor_charged(labels):
    from app.services.updates_insight_sweeper import InsightSweeper

    rows = _aapl_rows(2)
    svc = _service(rows)
    poison = rows[1]["headline"]
    svc.gemini = _Model(lambda t: None, refuse_for=lambda titles: poison in titles)
    asyncio.run(svc.enrich_window("AAPL", _corpus(svc), cap=25))
    sweeper = object.__new__(InsightSweeper)
    sweeper.news, sweeper._enrich_day, sweeper._enrich_count = svc, None, 0
    model = _Model(lambda t: None)
    svc.gemini = model
    enriched, deferred = asyncio.run(
        sweeper._enrich_windows({"AAPL": _corpus(svc)}, ["AAPL"], NOW))
    assert (enriched, deferred) == (0, 0)
    assert sweeper._enrich_count == 0, "a stuck-only scope spent the daily budget"
    assert model.calls == []


def test_f7_transient_failures_are_never_remembered(labels):
    rows = _aapl_rows(3)
    svc = _service(rows)
    svc.gemini = _Model(lambda t: None, fail=True)
    asyncio.run(svc.enrich_window("AAPL", _corpus(svc), cap=25))
    assert svc._enrichable_ids(_corpus(svc), 25, scope="AAPL") == [r["id"] for r in rows]


def test_f7_empty_bullets_strike_once_per_pass_and_only_beside_a_summarised_sibling(labels):
    rows = _aapl_rows(3)
    svc = _service(rows)
    blank = rows[0]["headline"]
    model = _Model(lambda t: None, empty_for=lambda t: t == blank)
    svc.gemini = model
    asyncio.run(svc.enrich_window("AAPL", _corpus(svc), cap=25))     # strike 1 of 2
    assert svc._enrichable_ids(_corpus(svc), 25, scope="AAPL") == [rows[0]["id"]]
    asyncio.run(svc.enrich_window("AAPL", _corpus(svc), cap=25))     # alone: strike 2
    assert svc._enrichable_ids(_corpus(svc), 25, scope="AAPL") == []
    # Every article blank in one answer says nothing about any one of them.
    other = _service(_aapl_rows(3))
    other.gemini = _Model(lambda t: None, empty_for=lambda t: True)
    for _ in range(3):
        asyncio.run(other.enrich_window("AAPL", _corpus(other), cap=25))
    assert len(other._enrichable_ids(_corpus(other), 25, scope="AAPL")) == 3


def test_f7_a_success_clears_the_memory_and_the_backoff_ends(labels, monkeypatch):
    rows = _aapl_rows(2)
    svc = _service(rows)
    poison = rows[1]["headline"]
    refusing = {"on": True}
    svc.gemini = _Model(lambda t: None,
                        refuse_for=lambda titles: refusing["on"] and poison in titles)
    asyncio.run(svc.enrich_window("AAPL", _corpus(svc), cap=25))
    assert svc._enrichable_ids(_corpus(svc), 25, scope="AAPL") == []
    monkeypatch.setattr(ncs, "_UNENRICHABLE_BACKOFF_SECONDS", 0.0)
    assert svc._enrichable_ids(_corpus(svc), 25, scope="AAPL") == [rows[1]["id"]]
    refusing["on"] = False
    asyncio.run(svc.enrich_articles("AAPL", [rows[1]["id"]]))
    assert ("AAPL", rows[1]["id"]) not in svc._unenrichable_memo()


def test_f7_a_cache_full_of_stuck_rows_costs_nothing_and_the_memory_is_bounded(labels, monkeypatch):
    monkeypatch.setattr(ncs, "_UNENRICHABLE_MAX_KEYS", 5)
    rows = _aapl_rows(8)
    svc = _service(rows)
    svc.gemini = _Model(lambda t: None, refuse_for=lambda titles: True)
    for r in rows:                         # each refused alone (a tap per row)
        asyncio.run(svc.enrich_articles("AAPL", [r["id"]]))
    memo = svc._unenrichable_memo()
    assert len(memo) == 5
    assert set(memo) == {("AAPL", r["id"]) for r in rows[3:]}, "the oldest strikes go first"
    stuck = [dict(r) for r in rows[3:]]
    model = _Model(lambda t: None)
    svc.gemini = model
    assert asyncio.run(svc.enrich_window("AAPL", stuck, cap=25)) == 0
    assert model.calls == []


# F7b ─ review round 4 (r4-ios-detail-unenrichable-row-rebilled-every-run): a TAP reads
# the memo too. The app sends a row it could not get summarised alone on every run, and
# retries an answer that summarised nothing once (3 s later) — each send was a paid call.

def _client_run(svc, scope, ids):
    """One run of the app's enrich loop (`NewsFeedPager` + `attemptEnrichment`): send the
    ids; an answer that summarised none of them is asked once more."""
    answer = asyncio.run(svc.enrich_articles(scope, ids))
    if not any(a.get("ai_processed") for a in answer):
        answer = asyncio.run(svc.enrich_articles(scope, ids))
    return answer


@pytest.mark.parametrize("scope", ["AAPL", MARKET_SCOPE])
def test_f7b_a_lone_unsummarisable_row_costs_two_calls_over_two_runs(labels, caplog, scope):
    rows = [_cache_row(i, f"Acme Robotics {i} files its annual report", scope=scope)
            for i in (1, 2)]
    svc = _service(rows)
    blank = rows[0]["headline"]
    model = _Model(_by_keyword if scope == MARKET_SCOPE else (lambda t: None),
                   empty_for=lambda t: t == blank)
    svc.gemini = model
    lone = [rows[0]["id"]]
    for _ in range(2):                    # the route's own casing; the key is upper-cased
        answer = _client_run(svc, scope.lower(), lone)
        assert [a["id"] for a in answer] == lone and answer[0]["ai_processed"] is False
    assert len(model.calls) == 2, f"a struck row was billed again: {model.calls}"
    assert "answered bare, no model call" in caplog.text
    assert scope in caplog.text and rows[0]["id"] in caplog.text
    # It returns before the model layer, not through an empty batch ("returned empty").
    assert "returned empty" not in caplog.text

    # Its sibling is still summarised; the struck row rides along bare, never sent.
    answer = asyncio.run(svc.enrich_articles(scope, [rows[0]["id"], rows[1]["id"]]))
    assert len(model.calls) == 3 and model.calls[-1] == [rows[1]["headline"]]
    by_id = {a["id"]: a for a in answer}
    assert set(by_id) == {rows[0]["id"], rows[1]["id"]}
    assert by_id[rows[1]["id"]]["ai_processed"] is True
    assert by_id[rows[0]["id"]]["ai_processed"] is False
    assert by_id[rows[0]["id"]]["summary_bullets"] == []


def test_f7b_a_held_row_neither_strikes_again_nor_restarts_its_backoff(labels, monkeypatch):
    rows = _aapl_rows(1)
    svc = _service(rows)
    model = _Model(lambda t: None, refuse_for=lambda titles: True)
    svc.gemini = model
    asyncio.run(svc.enrich_articles("AAPL", [rows[0]["id"]]))       # refused alone: struck
    calls = len(model.calls)
    key = ("AAPL", rows[0]["id"])
    entry = svc._unenrichable_memo()[key]
    for _ in range(3):
        asyncio.run(svc.enrich_articles("AAPL", [rows[0]["id"]]))
    assert len(model.calls) == calls
    assert svc._unenrichable_memo()[key] == entry, "a skipped tap touched the memo"
    # The backoff still ends on the LAST REAL strike's clock: the tap asks again.
    monkeypatch.setattr(ncs, "_UNENRICHABLE_BACKOFF_SECONDS", 0.0)
    asyncio.run(svc.enrich_articles("AAPL", [rows[0]["id"]]))
    assert len(model.calls) > calls


def test_f7b_the_hold_is_keyed_by_the_routes_own_scope(labels):
    """The key is the `ticker` each route passes (a crypto route's FMP symbol, a
    commodity's cache key, the Market's key), upper-cased — a strike under another
    scope never holds a row here."""
    rows = [_cache_row(i, f"Bitcoin miners {i} expand", scope="BTCUSD") for i in (1, 2)]
    svc = _service(rows)
    model = _Model(lambda t: None)
    svc.gemini = model
    memo = svc._unenrichable_memo()
    memo[("BTC", rows[0]["id"])] = (5, time.monotonic())             # another scope
    memo[("BTCUSD", rows[1]["id"])] = (ncs._UNENRICHABLE_AFTER_FAILURES, time.monotonic())
    [first] = asyncio.run(svc.enrich_articles("btcusd", [rows[0]["id"]]))
    assert first["ai_processed"] is True and len(model.calls) == 1
    [second] = asyncio.run(svc.enrich_articles("btcusd", [rows[1]["id"]]))
    assert second["ai_processed"] is False and len(model.calls) == 1
    assert svc._enrichable_ids(_corpus(svc, "BTCUSD"), 25, scope="btcusd") == []
    # One strike short of the bar still asks.
    memo[("BTCUSD", rows[1]["id"])] = (ncs._UNENRICHABLE_AFTER_FAILURES - 1, time.monotonic())
    [third] = asyncio.run(svc.enrich_articles("BTCUSD", [rows[1]["id"]]))
    assert third["ai_processed"] is True and len(model.calls) == 2


def test_f7b_a_tap_after_an_outage_still_asks(labels):
    """A transient failure never strikes, so it can never hold a row back from a tap."""
    rows = _aapl_rows(1)
    svc = _service(rows)
    svc.gemini = _Model(lambda t: None, fail=True)
    for _ in range(2):
        _client_run(svc, "AAPL", [rows[0]["id"]])
    assert ("AAPL", rows[0]["id"]) not in svc._unenrichable_memo()
    model = _Model(lambda t: None)
    svc.gemini = model
    [served] = asyncio.run(svc.enrich_articles("AAPL", [rows[0]["id"]]))
    assert served["ai_processed"] is True and len(model.calls) == 1


# ── 16. Review 2026-12-21, round 2 — the Market writer's edge cases ─────────────────────
#
#   MI-1 a future-dated row never expired and headed page 0 for good
#   MI-2 one failed existing-row lookup turned the F5 write-back off
#   MI-3 a copy's cached twin expiring between the copy check and the write lost the story
#   MI-4 the same headline a day later (a recurring column) was taken for a copy
#   market-deep-page-rescan-cost: every deep page re-read whole rows from the newest one

def _live_headlines(svc):
    now = datetime.now(timezone.utc).isoformat()
    return [r["headline"] for r in svc.supabase.scope_rows(MARKET_SCOPE)
            if r["expires_at"] >= now]


def _row(svc, row_id):
    return next(r for r in svc.supabase.rows if r["id"] == row_id)


def _instant(value):
    return datetime.fromisoformat(value) if value is not None else None


# MI-1 ─ a future publish time is written undated, and never renewed or kept

def test_mi1_a_future_publish_time_is_written_undated_never_clamped_to_now(labels, caplog):
    svc = _service()
    ahead = dict(_raw(7, "Fed holds rates steady as inflation cools"),
                 publishedDate="2099-01-01T09:00:00+00:00")
    soon = dict(_raw(8, "Oil slides as OPEC weighs output hike"),           # inside the skew
                publishedDate=(NOW + timedelta(hours=1)).isoformat())
    _refresh(svc, [ahead, soon, _raw(1, "Treasury yields edge higher")])
    held = {r["external_id"]: r for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert held[ahead["url"]]["published_at"] is None, "a future stamp was kept (or clamped)"
    assert _instant(held[soon["url"]]["published_at"]) == NOW + timedelta(hours=1), \
        "a stamp inside the skew is a real one"
    assert "written as undated" in caplog.text
    svc._invalidate_market_page_memo("test")
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert [a["headline"] for a in env["articles"]] == [
        soon["title"], "Treasury yields edge higher", ahead["title"]], \
        "the bad stamp must sort last, not head the feed"


def test_mi1_a_stored_future_row_is_never_renewed_and_a_corrected_date_replaces_it(labels):
    """The reviewers' reproduction: a row stored with a 2099 stamp (before this fix) was
    renewed by every Market write and kept its stamp over FMP's correction."""
    soon_lapse = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    legacy = _cache_row(500, "Fed holds rates steady as inflation cools", verdict="market")
    legacy["published_at"] = "2099-01-01T14:00:00+00:00"
    legacy["expires_at"] = soon_lapse
    inside = _market(501, hours_ago=-1)          # 1 h ahead: inside the skew, still renewed
    inside["expires_at"] = soon_lapse
    svc = _service([legacy, inside])
    for k in range(3):                           # writes that do not fetch it
        _refresh(svc, [_raw(10 + k, f"Treasury yields edge higher {k}")])
    assert _hours_left(_row(svc, legacy["id"])) < 1, "a future-dated row was renewed"
    assert _hours_left(_row(svc, inside["id"])) > 30, "the upper bound cut a real row"

    corrected = (NOW - timedelta(hours=1)).isoformat()
    _refresh(svc, [dict(_raw_for(legacy), publishedDate=corrected)])
    stored = _row(svc, legacy["id"])
    assert _instant(stored["published_at"]) == _instant(corrected), \
        "FMP's corrected date must replace a stored future one"
    assert stored["headline"] == legacy["headline"]
    assert _hours_left(stored) > 30
    svc._invalidate_market_page_memo("test")
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert env["articles"][0]["id"] != legacy["id"]


def test_mi1_a_sane_stored_date_still_wins_over_a_future_refetch(labels):
    """Must-keep twin: F5 still holds — a held row FMP now dates in the future keeps its
    stored stamp (only a stored FUTURE stamp loses)."""
    rows = [_market(i) for i in range(3)]
    svc = _service(rows)
    _refresh(svc, [dict(_raw_for(rows[1]), publishedDate="2099-06-01T00:00:00+00:00")])
    assert _row(svc, rows[1]["id"])["published_at"] == rows[1]["published_at"]


def test_mi1_a_row_first_fetched_ahead_is_dated_by_the_first_sane_refetch(labels):
    """Review 2026-12-21: the None MI-1 writes for a stamp > 2 h ahead was written back by
    every later merge (a stored value wins), so the story stayed undated — hidden on iOS,
    which drops a row with no publish time — for as long as FMP kept listing it, even
    once FMP's stamp was sane. A None is not a stamp: the first sane one dates the row."""
    svc = _service()
    url = "https://wire.example/embargo"
    first = dict(_raw(1, "Fed holds rates steady as inflation cools"), url=url,
                 publishedDate=(NOW + timedelta(hours=3)).isoformat())
    _refresh(svc, [first, _raw(2, "Treasury yields edge higher")])
    [held] = [r for r in svc.supabase.scope_rows(MARKET_SCOPE) if r["external_id"] == url]
    assert held["published_at"] is None, "precondition: MI-1 wrote the future stamp undated"

    sane = (NOW - timedelta(minutes=30)).isoformat()
    later = dict(first, publishedDate=sane)
    _refresh(svc, [_raw(2, "Treasury yields edge higher"), later,
                   _raw(60, "Oil slides as OPEC weighs output hike")])
    stored = _row(svc, held["id"])
    assert _instant(stored["published_at"]) == _instant(sane), \
        "a stored None kept the story undated over FMP's sane stamp"
    assert stored["headline"] == first["title"] and _hours_left(stored) > 30
    svc._invalidate_market_page_memo("test")
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert [a["headline"] for a in env["articles"]] == [
        "Treasury yields edge higher", first["title"], "Oil slides as OPEC weighs output hike",
    ], "the dated story must take its place by date, not the undated tail"


def test_mi1_a_row_fmp_still_sends_undated_or_ahead_stays_undated(labels):
    """Must-keep twin: only a SANE fetched stamp replaces a stored None — a refetch that is
    still undated, or still more than 2 h ahead, leaves it None (sorted last, never
    renewed), and a sane stored stamp still wins over any refetch."""
    svc = _service()
    url = "https://wire.example/embargo"
    first = dict(_raw(1, "Fed holds rates steady as inflation cools"), url=url,
                 publishedDate=(NOW + timedelta(hours=3)).isoformat())
    _refresh(svc, [first, _raw(2, "Treasury yields edge higher")])
    [held] = [r for r in svc.supabase.scope_rows(MARKET_SCOPE) if r["external_id"] == url]
    for stamp in (None, "", (NOW + timedelta(hours=5)).isoformat(), "2099-01-01T00:00:00Z"):
        _refresh(svc, [dict(first, publishedDate=stamp)])
        assert _row(svc, held["id"])["published_at"] is None, stamp
    svc._invalidate_market_page_memo("test")
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert [a["headline"] for a in env["articles"]][-1] == first["title"]


def test_mi1_the_future_skew_is_the_one_the_other_news_readers_use():
    from app.services import news_insight_service, news_sentiment_trend_service

    hours = NewsCacheService._MARKET_FUTURE_SKEW_HOURS
    assert hours == news_insight_service._FUTURE_SKEW_HOURS
    assert timedelta(hours=hours) == news_sentiment_trend_service._FUTURE_SKEW


# MI-2 ─ a failed existing-row lookup never rewrites a held row

def test_mi2_a_failed_lookup_leaves_stored_headlines_and_publish_times_unchanged(labels, caplog):
    rows = [_market(i) for i in range(6)]
    rows[4]["expires_at"] = (NOW + timedelta(minutes=2)).isoformat()     # ageing, not fetched
    svc = _service(rows, fail_lookup=True)
    before = {r["id"]: (r["headline"], r["published_at"]) for r in rows}
    moved = dict(_raw_for(rows[2]), title="Acme Robotics recalls its delivery robots",
                 publishedDate=(NOW - timedelta(days=3)).isoformat())
    _refresh(svc, [_raw_for(rows[0]), moved, _raw(99, "A brand new story")])

    held = {r["id"]: r for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert {k: (held[k]["headline"], held[k]["published_at"]) for k in before} == before, \
        "a held row was re-titled or re-dated"
    assert [p for p, kw in svc.supabase.upserts if not kw.get("ignore_duplicates")] == [], \
        "with existence unknown nothing may be merged"
    [new] = [r for r in held.values() if r["external_id"] == "https://g/99"]
    assert new["ai_model"] == f"{MODEL}|scope=market", "the pre-pass still creates new rows"
    assert _hours_left(held[rows[4]["id"]]) > 30, "live existing rows are still renewed"
    assert "merge skipped" in caplog.text


def test_mi2_one_lookup_blip_is_retried_and_the_stored_values_still_win(labels, monkeypatch):
    import httpx

    import app.utils.supabase_errors as supabase_errors

    monkeypatch.setattr(supabase_errors.time, "sleep", lambda *_a: None)
    rows = [_market(i) for i in range(3)]
    svc = _service(rows)
    svc.supabase.lookup_errors = [httpx.RemoteProtocolError("Server disconnected")]
    model = _Model(lambda t: "market")
    renamed = dict(_raw_for(rows[1]), title="Acme Robotics names a new finance chief")
    _refresh(svc, [renamed], model)
    assert svc.supabase.reads.count("lookup") == 2, "the blip was not retried"
    assert model.calls == [], "the retried lookup knew the row: nothing to judge"
    assert _row(svc, rows[1]["id"])["headline"] == rows[1]["headline"]
    assert [p for p, kw in svc.supabase.upserts if not kw.get("ignore_duplicates")], \
        "a lookup that recovered merges as usual"


def test_mi2_a_cold_fetch_whose_lookup_fails_still_serves_page_zero(labels):
    raws = [_raw(i, "Aramco plant fire" if i == 2 else f"Stocks take {i}") for i in range(6)]
    shown = [f"Stocks take {i}" for i in (0, 1, 3, 4, 5)]
    svc = _service(fail_lookup=True)
    _stub_raw(svc, raws)
    svc.gemini = _Model(_by_keyword)
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert len(svc.supabase.scope_rows(MARKET_SCOPE)) == 6, "the pre-pass created every row"
    assert [a["headline"] for a in env["articles"]] == shown
    assert not any(a["id"].startswith("temp_") for a in env["articles"]), "read back"

    # ...and when the read-back fails too: the write's own rows, never an empty tab.
    svc = _service(fail_lookup=True)
    _stub_raw(svc, raws)
    svc.gemini = _Model(_by_keyword)
    svc.supabase.fail_read_calls = {2, 3}     # read 1 = page 0 (empty); 2-3 = the read-back
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert [a["headline"] for a in env["articles"]] == shown
    assert env["has_more"] is False


def _revival_updates(svc):
    return [u for u in svc.supabase.updates
            if any(c == "external_id" for c, _, _ in u[1])]


def test_mi2_a_cold_fetch_over_expired_rows_whose_lookup_fails_revives_them(labels):
    """Review 2026-12-21: the cold path runs only once every Market row has expired, and
    those rows are still in the table. With the lookup failed the merge is skipped, the
    pre-pass is ON CONFLICT DO NOTHING and the renewal matches live rows only — so every
    fetched story that already had a row stayed expired and page 0 served only the 10
    never-seen ones (of 50). The skipped merge's rows are re-stamped by expiry only:
    stored headline and publish time untouched (why MI-2 skips the merge), never a row
    dated past the skew (MI-1) or before the renewal's bound."""
    old = [_market(i) for i in range(40)]
    gone = (NOW - timedelta(minutes=5)).isoformat()
    for r in old:                                     # the whole cache lapsed (idle night)
        r["expires_at"] = gone
    legacy = _cache_row(700, "Stocks rally into the close", verdict="market")
    legacy["published_at"], legacy["expires_at"] = "2099-01-01T14:00:00+00:00", gone
    # FMP now dates this one 3 min ago; its STORED stamp is 10 h old — older than every
    # fetched stamp, so reviving it would make it outlive newer rows the renewal skips.
    stale = _cache_row(701, "Dollar firms against the yen", verdict="market", hours_ago=10)
    stale["expires_at"] = gone
    svc = _service(old + [legacy, stale], fail_lookup=True)
    before = {r["id"]: (r["headline"], r["published_at"]) for r in old}
    moved = dict(_raw_for(old[3]), title="Acme Robotics recalls its delivery robots",
                 publishedDate=(NOW - timedelta(minutes=45)).isoformat())
    raws = ([_raw_for(r) for r in old[:3]] + [moved] + [_raw_for(r) for r in old[4:]]
            + [_raw_for(legacy), dict(_raw_for(stale),
                                      publishedDate=(NOW - timedelta(minutes=3)).isoformat())]
            + [_raw(100 + i, f"Oil slides {i}") for i in range(8)])
    _stub_raw(svc, raws)
    svc.gemini = _Model(lambda t: "market")

    env = asyncio.run(svc.get_market_news(limit=50, offset=0))

    served = {a["id"] for a in env["articles"]}
    assert {r["id"] for r in old} <= served, \
        f"{len({r['id'] for r in old} - served)} cached stories stayed expired"
    assert len(env["articles"]) == 48 and not any(a["id"].startswith("temp_")
                                                  for a in env["articles"])
    held = {r["id"]: r for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert {k: (held[k]["headline"], held[k]["published_at"]) for k in before} == before, \
        "the revival rewrote a stored headline or publish time"
    assert held[legacy["id"]]["expires_at"] == gone, "a future-dated row was revived (MI-1)"
    assert held[stale["id"]]["expires_at"] == gone, \
        "a row dated before the renewal's bound was revived"
    assert [kw for _, kw in svc.supabase.upserts if not kw.get("ignore_duplicates")] == [], \
        "with existence unknown nothing may be merged"


def test_mi2_the_revival_runs_only_when_the_merge_is_skipped_and_never_raises(labels, caplog):
    """Must-keep twins: a write whose lookup worked re-stamps through its merge and sends
    no revival UPDATE; a revival that fails is a WARNING, never a lost write."""
    rows = [_market(i) for i in range(12)]
    for r in rows:
        r["expires_at"] = (NOW - timedelta(minutes=5)).isoformat()
    svc = _service([dict(r) for r in rows])
    _stub_raw(svc, [_raw_for(r) for r in rows])
    svc.gemini = _Model(lambda t: "market")
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert len(env["articles"]) == 12 and _revival_updates(svc) == []

    svc = _service([dict(r) for r in rows], fail_lookup=True)
    _stub_raw(svc, [_raw_for(r) for r in rows] + [_raw(100, "Oil slides")])
    svc.gemini = _Model(lambda t: "market")
    svc.supabase.fail_updates = True
    env = asyncio.run(svc.get_market_news(limit=50, offset=0))
    assert [a["headline"] for a in env["articles"]] == ["Oil slides"], \
        "the pre-pass's new row is still served"
    assert "reviving" in caplog.text and "by expiry failed" in caplog.text

    # A refresh whose lookup fails: the revival never SHORTENS a fetched row's life.
    longer = _market(1)
    longer["expires_at"] = kept_until = (NOW + timedelta(hours=60)).isoformat()
    expired = _market(2)
    expired["expires_at"] = (NOW - timedelta(minutes=5)).isoformat()
    svc = _service([longer, expired], fail_lookup=True)
    _refresh(svc, [_raw_for(longer), _raw_for(expired), _raw(3, "Oil slides")])
    assert _row(svc, longer["id"])["expires_at"] == kept_until, "the revival shortened a row"
    assert _hours_left(_row(svc, expired["id"])) > 30, "a fetched expired row stayed expired"
    assert _revival_updates(svc), "anti-vacuity: no revival ran"


# MI-3 ─ a cached twin stands in for a copy only if it outlives the write

def test_mi3_a_copy_whose_cached_twin_lapses_during_the_write_is_written(labels, caplog):
    twin = _market(300, hours_ago=3)
    twin["headline"] = "Fed holds rates steady"
    twin["expires_at"] = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    svc = _service([twin])

    def _lapse(_titles):                       # the twin expires while the model works
        _row(svc, twin["id"])["expires_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()

    copy = dict(_raw(1, "Fed holds rates steady"), url="https://wire.example/fed")
    _refresh(svc, [copy, _raw(2, "Oil slides as OPEC weighs output")],
             _Model(lambda t: "market", on_call=_lapse))
    assert "Fed holds rates steady" in _live_headlines(svc), "the story vanished"
    assert "cannot stand in" in caplog.text


def test_mi3_the_classify_budget_of_the_calling_path_decides(labels):
    """335 s left: past the cold path's 10 s + 300 s margin, not the refresh's 60 s + 300 s.
    With no budget given the larger one applies (the default is the refresh's)."""
    twin = _market(300, hours_ago=3)
    twin["headline"] = "Fed holds rates steady"
    twin["expires_at"] = (datetime.now(timezone.utc) + timedelta(seconds=335)).isoformat()
    svc = _service([twin])
    copy = dict(_raw(1, "Fed holds rates steady"), url="https://wire.example/fed")
    kept, renew_from = asyncio.run(svc._drop_cached_market_copies(
        [copy], 50, classify_budget_seconds=svc._MARKET_CLASSIFY_BUDGET_COLD_SECONDS))
    assert kept == [] and _instant(renew_from) == _instant(twin["published_at"])
    kept, renew_from = asyncio.run(svc._drop_cached_market_copies([copy], 50))
    assert kept == [copy] and renew_from is None


# MI-4 ─ only a NEAR-simultaneous same-headline row is a copy

def test_mi4_a_recurring_headline_a_day_later_is_a_new_story_not_a_copy(labels):
    yesterday = _cache_row(900, "Stock Market Today", verdict="market", hours_ago=20)
    yesterday["external_id"] = yesterday["article_url"] = "https://site/2026-12-20/smt"
    yesterday["expires_at"] = kept_until = (NOW + timedelta(hours=3)).isoformat()
    svc = _service([yesterday])
    today = dict(_raw(1, "Stock Market Today"), url="https://site/2026-12-21/smt")
    model = _Model(lambda t: "market")
    _refresh(svc, [today, _raw(2, "Treasury yields edge higher")], model)
    assert "https://site/2026-12-21/smt" in {
        r["external_id"] for r in svc.supabase.scope_rows(MARKET_SCOPE)}, \
        "today's edition was dropped as a copy of yesterday's"
    assert model.calls == [["Stock Market Today", "Treasury yields edge higher"]]
    assert _row(svc, yesterday["id"])["expires_at"] == kept_until, \
        "yesterday's row was renewed in today's place"


def test_mi4_the_same_headline_an_hour_apart_is_still_a_copy(labels):
    """Must-drop twin of the recurring-column case."""
    first = _cache_row(901, "Stock Market Today", verdict="market", hours_ago=1)
    first["external_id"] = first["article_url"] = "https://site/a/smt"
    first["expires_at"] = (NOW + timedelta(hours=1)).isoformat()
    svc = _service([first])
    model = _Model(lambda t: "market")
    _refresh(svc, [dict(_raw(1, "Stock Market Today"), url="https://wire.example/smt")], model)
    assert [r["id"] for r in svc.supabase.scope_rows(MARKET_SCOPE)] == [first["id"]]
    assert model.calls == []
    assert _hours_left(_row(svc, first["id"])) > 30, "the cached copy was not renewed"


def test_mi4_an_undated_row_on_either_side_is_never_a_copy(labels):
    cached = _cache_row(902, "Fed holds rates steady", verdict="market", hours_ago=2)
    cached["external_id"] = cached["article_url"] = "https://site/fed"
    svc = _service([cached])
    _refresh(svc, [dict(_raw(1, "Fed holds rates steady"), url="https://wire.example/fed",
                        publishedDate=None)])
    assert "https://wire.example/fed" in {
        r["external_id"] for r in svc.supabase.scope_rows(MARKET_SCOPE)}

    # An undated CACHED row: the lookup's `published_at >= since` already leaves it out
    # whenever an incoming row is dated, so the rule is pinned on the matcher itself.
    svc = _service()
    title = "Oil slides as OPEC weighs output"
    svc._cached_market_copies = lambda since: {
        ncs._norm_market_title(title): [("https://site/oil", None, FAR)]}
    incoming = dict(_raw(1, title), url="https://wire.example/oil")
    kept, renew_from = asyncio.run(svc._drop_cached_market_copies([incoming], 50))
    assert kept == [incoming] and renew_from is None


def test_mi4_only_the_cached_copy_that_matched_is_renewed(labels):
    old = _cache_row(904, "Fed holds rates steady", verdict="market", hours_ago=20)
    recent = _cache_row(905, "Fed holds rates steady", verdict="market", hours_ago=1)
    old["external_id"], recent["external_id"] = "https://site/old", "https://site/recent"
    old["expires_at"] = recent["expires_at"] = kept_until = (NOW + timedelta(hours=2)).isoformat()
    svc = _service([old, recent])
    _refresh(svc, [dict(_raw(1, "Fed holds rates steady"), url="https://wire.example/fed")])
    assert "https://wire.example/fed" not in {
        r["external_id"] for r in svc.supabase.scope_rows(MARKET_SCOPE)}
    assert _hours_left(_row(svc, recent["id"])) > 30
    assert _row(svc, old["id"])["expires_at"] == kept_until, \
        "renew_from reached back to a same-headline row that was not a copy"


# market-deep-page-rescan-cost ─ narrow scan, then only the page's rows read whole

@pytest.mark.parametrize("row", [
    _market(1), _company(2), _unjudged(3),
    _cache_row(4, "Tesla (NASDAQ: TSLA) sinks after a recall"),     # the headline rule
    _cache_row(5, ""),                                               # no title
], ids=["market", "company", "unjudged", "headline-rule", "untitled"])
def test_the_scan_projection_carries_everything_the_verdict_reads(row):
    narrow = {k: row.get(k) for k in _SCAN_COLS}
    assert classify_market_story(narrow) == classify_market_story(row)
    assert not set(_SCAN_COLS) & {"summary", "summary_bullets", "related_tickers"}, \
        "the scan must not carry the article body"


def test_a_deep_page_scans_narrow_rows_and_reads_only_its_own_rows_whole():
    rows = [(_company(i) if i % 4 == 0 else _market(i)) for i in range(300)]
    svc = _service(rows)
    visible = [r["id"] for r in rows if "Fed watch" in r["headline"]]
    env = asyncio.run(svc.get_market_news(limit=50, offset=100))
    assert [a["id"] for a in env["articles"]] == visible[100:150]
    assert env["has_more"] is True
    assert svc.supabase.reads == ["scan", "page_rows"]
    assert svc.supabase.page_row_ids == [visible[100:150]], "rows outside the page read whole"
    assert all(a["summary"] == "body" for a in env["articles"]), "served projected rows"
    assert svc.supabase.scan_orders == [[
        ("published_at", {"desc": True, "nullsfirst": False}), ("id", {"desc": True})]]


def test_a_page_row_expiring_between_the_two_reads_is_dropped_never_padded(caplog):
    rows = [_market(i) for i in range(120)]
    svc = _service(list(reversed(rows)))       # the table's own order is not the feed's

    def _lapse_60(db):
        next(r for r in db.rows if r["id"] == rows[60]["id"])["expires_at"] = (
            NOW - timedelta(minutes=1)).isoformat()

    svc.supabase.before_page_rows = _lapse_60
    page, has_more = svc._get_cached_market_page(50, 50)
    assert [r["id"] for r in page] == [r["id"] for r in rows[50:100] if r is not rows[60]], \
        "a row expiring mid-read must be dropped (in scan order), never padded"
    assert has_more is True, "has_more is the scan's answer"
    assert "dropped, not padded" in caplog.text

    # The realistic case — the TAIL expiring (expiry is monotone in publish order).
    svc = _service(rows)

    def _lapse_tail(db):
        for r in db.rows:
            if r["id"] in {x["id"] for x in rows[115:]}:
                r["expires_at"] = (NOW - timedelta(minutes=1)).isoformat()

    svc.supabase.before_page_rows = _lapse_tail
    page, has_more = svc._get_cached_market_page(50, 100)
    assert [r["id"] for r in page] == [r["id"] for r in rows[100:115]]
    assert has_more is False


def test_a_failed_page_row_read_is_unreadable_never_an_empty_cache(labels):
    rows = [_market(i) for i in range(30)]
    svc = _service(rows)
    svc.supabase.fail_page_rows = 1
    with pytest.raises(ncs._MarketCacheUnreadable):
        svc._get_cached_market_page(10, 0)

    svc.supabase.fail_page_rows = 1                     # one blip: the page is read again
    env = asyncio.run(svc.get_market_news(limit=10, offset=0))
    assert [a["id"] for a in env["articles"]] == [r["id"] for r in rows[:10]]

    svc._invalidate_market_page_memo("test")
    svc.supabase.fail_page_rows = 10 ** 6

    async def _cold(limit):
        raise AssertionError("a failed row read took the cold write path")

    svc._fetch_market_news = _cold
    _stub_raw(svc, [_raw(0, "Fed holds rates")])
    env = asyncio.run(svc.get_market_news(limit=10, offset=0))
    assert [a["headline"] for a in env["articles"]] == ["Fed holds rates"], "read-only page"
    assert env["has_more"] is False and svc.supabase.upserts == []
    # A deep page is a typed retry, never an empty "end of the feed" (review 2026-12-21).
    with pytest.raises(ncs.NewsPageUnavailable):
        asyncio.run(svc.get_market_news(limit=10, offset=10))
    assert svc.supabase.upserts == []
