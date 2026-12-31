"""The subject filter's two PRODUCTION wiring defects, from TestFlight (2026-08-24).

    "I can see there are news today, but the Insight show updated 2 days ago.
     Improve this feature. Also, on Plug, it doesn't have Insight at all?"

Both symptoms came out of `news_insight_service.article_is_about`, which decides
whether an article belongs in a ticker's insight corpus. It was far stricter in
production than its own unit tests suggested, for two reasons that only appear at
the call sites:

1. **`company_name` was a dead parameter.** `filter_to_subject` and
   `select_recent_corpus` both accept it, `test_news_corpus_subject_filter`
   exercises it — and NO production caller supplied one. So the name branch never
   ran outside the suite, and the only title signal left was the literal SYMBOL.
   Headlines print "Oracle", never "ORCL", so ORCL's corpus collapsed to the
   handful of articles FMP happened to tag with exactly one ticker. An unchanged
   corpus is an unchanged fingerprint, and the materiality gate answers
   `fingerprint_unchanged` → the card froze while the timeline below it filled up
   with today's news. That is symptom one, exactly as reported.

2. **The endpoint gated show/hide on the SUBJECT corpus.** A ticker whose recent
   coverage is all peer/sector wraps filtered to empty and got NO card at all —
   neither AI nor fallback — above a timeline listing the very articles that had
   just been filtered out. That is symptom two.

These tests pin the wiring, not the predicate: the predicate was already covered
and already green while both defects shipped.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone

import pytest

from app.api.v1.endpoints import updates as updates_endpoint
from app.services.news_insight_service import (
    _ROUNDUP_TICKER_COUNT,
    article_is_about,
    company_name_variants,
    select_recent_corpus,
)
from app.services.news_cache_service import MARKET_SCOPE
from app.services.updates_insight_sweeper import InsightSweeper
from _pinned_clock import pin_clock
from _price_fakes import PriceFromFMPFake

NOW = datetime(2026, 8, 24, 18, 0, tzinfo=timezone.utc)


def _row(headline, tickers, *, hours_ago=1.0):
    return {
        "headline": headline,
        "related_tickers": list(tickers),
        "published_at": (NOW - timedelta(hours=hours_ago)).isoformat(),
    }


def _live_row(headline, tickers, *, hours_ago=1.0):
    """Dated against the REAL clock, for the endpoint tests only.

    `get_updates_feed` calls `datetime.now(timezone.utc)` itself, so a row dated
    from the frozen `NOW` above drifts through the 24h/48h bands as real time
    passes. That is not merely brittle — it silently VACATES the assertions: a
    fixture that lands in the 48h band makes `feed_window` and `subject_window`
    both 48, so a badge test cannot tell them apart and passes under a mutation
    that swaps one for the other. (Observed: the aged-out-badge test below passed
    with the guard removed until this helper existed.)
    """
    return {
        "headline": headline,
        "related_tickers": list(tickers),
        "published_at": (
            datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        ).isoformat(),
    }


# ── 1. The reported ORCL corpus starvation ───────────────────────────────────

# Verbatim from the user's screenshot: the card's own bullets cite the Metzler
# stake story, and the timeline beneath it leads with the Oracle/Amazon piece.
ORCL_TODAY = [
    _row("Oracle vs. Amazon: Which Is the Better AI Cloud Stock to Own for the "
         "Next 5 Years?", ["ORCL", "AMZN"]),
    _row("B. Metzler seel. Sohn & Co. AG Boosts Stake in Oracle Corporation",
         ["ORCL", "AMZN"], hours_ago=3),
    _row("Analysts Divided on Oracle's Path to Higher Stock Price",
         ["ORCL", "MSFT"], hours_ago=5),
]


@pytest.mark.parametrize("row", ORCL_TODAY)
def test_an_article_that_leads_with_the_company_is_in_its_own_corpus(row):
    """Every one of these was DROPPED before the fix: "orcl" is not in a headline
    that says "Oracle", no caller passed a name, and none was tagged with exactly
    one ticker."""
    assert article_is_about(row, "ORCL") is True


def test_the_orcl_corpus_is_not_starved_to_empty():
    kept, _ = select_recent_corpus(ORCL_TODAY, NOW, scope="ORCL")
    assert len(kept) == len(ORCL_TODAY), (
        "a starved corpus is an unchanged fingerprint, which is why the card "
        "froze at two days old while today's news showed below it"
    )


def test_enrichment_cannot_evict_an_article_from_its_own_corpus():
    """PATH DEPENDENCE, the nastiest half of defect 1.

    `_batch_enrich_articles` merges Gemini's extracted symbols into
    `related_tickers`, so a story that qualified at ingest as ["ORCL"] stopped
    qualifying once it became ["ORCL","MSFT"] — the corpus SHRANK as the pipeline
    did more work, and the card got staler the more the app enriched.
    """
    headline = "Oracle Stock Jumps On Cloud Backlog"
    at_ingest = _row(headline, ["ORCL"])
    after_enrichment = _row(headline, ["ORCL", "MSFT", "NVDA"])
    assert article_is_about(at_ingest, "ORCL") is True
    assert article_is_about(after_enrichment, "ORCL") is True


# ── anti-vacuity: the guard this filter exists for is still armed ────────────

ROUNDUP = (
    "FuelCell Energy Sinks 8%, Bloom Energy Falls 3%, Plug Power Drops 3%: "
    "What's Behind the Hydrogen Stock Selloff?"
)


def test_a_peer_wrap_is_still_rejected_for_a_trailing_member():
    """Widening the lead-tag rule must not re-open the incident that produced
    "Hydrogen Stocks Face Selloff" as PLUG's card on a day PLUG rose 4.16%."""
    assert article_is_about(_row(ROUNDUP, ["FCEL", "BE", "PLUG"]), "PLUG") is False


def test_a_two_tag_peer_story_is_still_rejected():
    """The widening is LEAD-tag, not ANY-tag. A story about Bloom that merely
    tags us stays out."""
    row = _row("Bloom Energy lands data-centre deal", ["BE", "PLUG"])
    assert article_is_about(row, "PLUG") is False


def test_a_short_ticker_is_not_a_substring_wildcard():
    """`symbol.lower() in haystack` made every short ticker match on a letter:
    "BE" (Bloom Energy) matched "Beyond Meat", "F" (Ford) matched the f inside
    any word. Whole-token matching, with a real hit as the anti-vacuity control."""
    assert article_is_about(_row("Beyond Meat Slumps On Guidance", ["APRN"]), "BE") is False
    assert article_is_about(_row("Ford Recalls 200,000 Trucks", ["GM"]), "F") is False
    assert article_is_about(_row("F Q3 Deliveries Beat", ["GM", "F"]), "F") is True


def test_the_widening_is_confined_to_two_tag_articles():
    """THE BLAST-RADIUS FENCE.

    Extending the lead-tag rule from "round-ups only" to "any tag count" reads like
    it could neuter the filter, so the exact reach is pinned here. It cannot:

      * 1 tag  — the old code already admitted `tags == [symbol]`, which for a lone
                 tag is the same predicate.
      * >=3    — the old code already ran the lead-tag check first.

    So ONLY the two-tag case moves, which is the gap that dropped "Oracle vs.
    Amazon" from Oracle's own corpus. Measured against 608 live production articles
    across 14 tickers: 32 verdicts changed, all of them two-tag, none at 1 or >=3.
    The Hydrogen-selloff shape is a THREE-tag wrap and is bit-for-bit unaffected.
    """
    def old_predicate(tags, title, symbol):
        """The rule exactly as it shipped, minus the never-supplied name."""
        hay = title.lower()
        if len(tags) >= _ROUNDUP_TICKER_COUNT:
            if tags and tags[0] == symbol:
                return True
            hay = re.split(r"[,:—–-]", hay, maxsplit=1)[0]
        if symbol.lower() in hay:
            return True
        return tags == [symbol]

    titles = [
        "Acme Corp Beats Estimates",
        "PLUG Jumps 9% After Order",
        "Rival Sinks 8%, Acme Falls 3%: Sector Selloff",
        "Nothing Relevant Here",
    ]
    tagsets = [
        [], ["PLUG"], ["BE"],
        ["PLUG", "BE"], ["BE", "PLUG"],
        ["PLUG", "BE", "FCEL"], ["BE", "FCEL", "PLUG"], ["BE", "PLUG", "FCEL", "ACME"],
    ]
    changed_at = set()
    for title in titles:
        for tags in tagsets:
            row = {"headline": title, "related_tickers": tags}
            if article_is_about(row, "PLUG") != old_predicate(tags, title, "PLUG"):
                changed_at.add(len(tags))

    assert changed_at <= {2}, (
        f"the lead-tag widening leaked outside the two-tag case: tag counts {sorted(changed_at)}"
    )
    assert changed_at == {2}, "anti-vacuity: the two-tag case must actually have moved"


def test_a_symbol_with_punctuation_still_matches():
    """Lookarounds rather than `\\b`: a symbol starting or ending with a non-word
    character (`^GSPC`, `BRK.B`) asserts `\\b` against the wrong side and would
    silently never match."""
    assert article_is_about(_row("BRK.B Tops Estimates", ["BRK.B"]), "BRK.B") is True


# ── 2. company_name is actually supplied now ─────────────────────────────────

def test_company_name_variants_reach_a_bare_surname_headline():
    """The old matcher tried the full name then its first TWO words, so its own
    documented example did not work: "Archer Aviation Inc." yielded "archer
    aviation", which is absent from a headline reading "Archer Jumps 9%"."""
    assert "archer" in company_name_variants("Archer Aviation Inc.")
    assert "oracle" in company_name_variants("Oracle Corporation")
    assert "kroger" in company_name_variants("The Kroger Co.")
    assert company_name_variants(None) == []
    assert company_name_variants("   ") == []


def test_the_name_admits_an_article_the_tag_order_does_not():
    """The name path's whole job: FMP led with the peer, but the headline is ours."""
    row = _row("Amazon and Oracle sign multi-year cloud pact", ["AMZN", "ORCL"])
    assert article_is_about(row, "ORCL") is False
    assert article_is_about(row, "ORCL", "Oracle Corporation") is True


class _Table:
    def __init__(self, rows):
        self._rows = rows
        self.selected = None
        self.filtered = None

    def select(self, cols):
        self.selected = cols
        return self

    def in_(self, col, values):
        self.filtered = (col, list(values))
        return self

    def order(self, col, desc=False):
        return self

    def range(self, start, end):
        self._rows = self._rows[start:end + 1]
        return self

    def execute(self):
        class _R:
            data = self._rows
        return _R()


class _Supabase:
    def __init__(self, rows):
        self.rows = rows
        self.table_calls = []
        self.last_table = None

    def table(self, name):
        self.table_calls.append(name)
        self.last_table = _Table(self.rows)
        return self.last_table


class _StubSweeper(InsightSweeper):
    """InsightSweeper with no network clients (see .claude/rules/testing.md)."""

    def __init__(self, supabase):
        self.supabase = supabase
        self.fmp = None
        self.price = PriceFromFMPFake(self.fmp)
        self.news = None
        self.insights = None
        self.vol = None


def test_the_sweeper_resolves_company_names_for_the_universe():
    """THE WIRING TEST. `company_name` was accepted, documented and unit-tested
    while no caller passed one; only a test at this level can catch that."""
    supabase = _Supabase([
        {"ticker": "orcl", "company_name": "Oracle Corporation"},
        {"ticker": "ORCL", "company_name": "Oracle Corporation"},   # another watcher
        {"ticker": "PLUG", "company_name": "Plug Power Inc."},
        {"ticker": "NONAME", "company_name": None},
    ])
    names = _StubSweeper(supabase)._company_names([MARKET_SCOPE, "ORCL", "PLUG", "NONAME"])

    assert names == {"ORCL": "Oracle Corporation", "PLUG": "Plug Power Inc."}
    assert supabase.table_calls == ["watchlist_items"]
    # MARKET_SCOPE has no company and must never reach the IN () clause.
    assert supabase.last_table.filtered == ("ticker", ["ORCL", "PLUG", "NONAME"])


def test_company_name_lookup_failure_degrades_instead_of_failing_the_sweep():
    class _Boom:
        def table(self, name):
            raise RuntimeError("supabase down")

    assert _StubSweeper(_Boom())._company_names(["ORCL"]) == {}


def test_market_scope_alone_skips_the_query_entirely():
    supabase = _Supabase([])
    assert _StubSweeper(supabase)._company_names([MARKET_SCOPE]) == {}
    assert supabase.table_calls == []


# ── 2b. …and the SWEEP actually passes them to the filter ────────────────────

@pytest.fixture(autouse=True)
def _fresh_earnings_singleton():
    """`run_sweep` reaches the REAL earnings-window service through a stub client
    that lacks `get_earnings_calendar`; it degrades correctly but stamps a 15-min
    negative TTL on the process singleton with the real clock. Reset so no other
    test inherits that clock."""
    from app.services.earnings_window_service import get_earnings_window_service

    get_earnings_window_service().reset()
    yield
    get_earnings_window_service().reset()


class _SweepStub(InsightSweeper):
    """Enough of a sweeper to reach the corpus-windowing call and stop.

    Every corpus is empty, so the materiality gate answers `no_corpus` for all
    scopes and nothing is claimed, generated or billed.
    """

    def __init__(self):
        self.supabase = None
        self.fmp = self
        self.price = PriceFromFMPFake(self.fmp)
        self.vol = self
        self.news = self
        self.insights = self
        self._catalyst_day = self._enrich_day = None
        self._catalyst_count = self._enrich_count = 0
        self._catalyst_scopes = set()

    async def _universe(self):
        return [MARKET_SCOPE, "ORCL"]

    def _company_names(self, scopes):
        return {"ORCL": "Oracle Corporation"}

    def _load_state(self, scopes):
        return {}

    def _record_skips(self, skips, now):
        pass

    async def get_batch_quotes_bulk(self, symbols):
        return []

    async def get_sigmas_bulk(self, symbols):
        return {}

    def get_cached_bulk(self, scopes, limit):
        return {"__MARKET__": [], "ORCL": []}

    async def mark_verified_current(self, scopes, market_active):
        return None


def test_the_sweep_passes_the_resolved_company_name_into_the_subject_filter(monkeypatch):
    """THE CALL-SITE TEST, and the reason it exists.

    `test_the_sweeper_resolves_company_names_for_the_universe` above proves the
    LOOKUP works — and a mutation that deletes `company_name=` from the sweep's
    `select_recent_corpus(...)` call leaves it green, because the lookup still
    runs and its result is simply dropped on the floor. That is bit-for-bit the
    original defect: a parameter that was accepted, documented and unit-tested
    while no caller supplied it. Only an assertion on the ARGUMENTS the sweep
    actually passes can catch it.
    """
    import app.services.updates_insight_sweeper as sweeper_mod

    calls = []
    real = sweeper_mod.select_recent_corpus

    def _recording(rows, now, **kwargs):
        calls.append(kwargs)
        return real(rows, now, **kwargs)

    monkeypatch.setattr(sweeper_mod, "select_recent_corpus", _recording)
    monkeypatch.setattr(sweeper_mod, "is_market_active", lambda: True)

    asyncio.run(_SweepStub().run_sweep(refresh_news=False))

    by_scope = {c.get("scope"): c for c in calls}
    assert by_scope["ORCL"]["company_name"] == "Oracle Corporation", (
        "the sweep resolved the name and then failed to pass it to the filter"
    )
    # MARKET opts out of the subject filter entirely and has no company.
    assert by_scope[None]["company_name"] is None


# ── 3. The endpoint shows a card whenever the FEED has news ──────────────────

def _written(hours_ago):
    """A card's `generated_at`, against the REAL clock like `_live_row`: the badge covers the
    card's own age (2026-12-28), so a fixed date reads "96h" once it is four days old."""
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class _NewsStub:
    def __init__(self, articles):
        self._articles = articles

    async def get_ticker_news(self, scope, **kwargs):
        return {"articles": self._articles, "cached": True}

    async def get_market_news(self, **kwargs):
        return {"articles": self._articles, "cached": True}


class _InsightsStub:
    """No stored AI card — the cold-scope / all-peer-coverage case."""

    def __init__(self):
        self.fallback_corpus = None

    async def get_cards(self, scopes):
        return {}

    def build_fallback_card(self, scope, corpus):
        self.fallback_corpus = corpus
        return {
            "scope": scope,
            "headline": f"Latest {scope} headlines",
            "bullets": [r["headline"] for r in corpus][:3] or ["a", "b"],
            "sentiment": "Neutral",
            "badge": "Latest headlines",
            "article_count": len(corpus),
            "generated_at": "2026-08-24T18:00:00Z",
            "is_stale": False,
            "refreshing": False,
            "ai_generated": False,
            "trigger_reason": None,
            "sources": [],
        }


def _feed(monkeypatch, articles):
    insights = _InsightsStub()
    monkeypatch.setattr(
        updates_endpoint, "get_news_cache_service", lambda: _NewsStub(articles)
    )
    monkeypatch.setattr(
        updates_endpoint, "get_news_insight_service", lambda: insights
    )
    resp = asyncio.run(updates_endpoint.get_updates_feed(scope="PLUG", limit=50, offset=0))
    return resp, insights


def test_a_scope_whose_recent_news_is_all_peer_coverage_still_gets_a_card(monkeypatch):
    """THE REPORTED PLUG BUG. Every article here is filtered out of PLUG's SUBJECT
    corpus — and that is correct, none of them is about PLUG. But they are real,
    in-window articles that the timeline renders, so answering "no Insights card
    at all" left a visible hole above a populated feed."""
    articles = [_live_row(ROUNDUP, ["FCEL", "BE", "PLUG"]),
                _live_row("Bloom Energy lands data-centre deal", ["BE", "PLUG"], hours_ago=4)]
    assert select_recent_corpus(articles, datetime.now(timezone.utc), scope="PLUG")[0] == [], (
        "precondition: the subject corpus really is empty"
    )

    resp, insights = _feed(monkeypatch, articles)

    assert resp.insight is not None, "a populated feed must not show an empty header"
    assert resp.insight.ai_generated is False
    assert resp.insight.badge == "Latest headlines"
    # The fallback is built from the FEED window, not the (empty) subject window.
    assert len(insights.fallback_corpus) == 2


def test_an_ai_card_whose_own_corpus_aged_out_does_not_claim_a_24h_window(monkeypatch):
    """The badge is a claim about the brief's SPAN, not about the feed's.

    Once show/hide moved to the feed window, an AI card can outlive the articles it
    was written from: peer coverage keeps the feed populated while nothing about the
    ticker has landed in 48h. Badging that card from the FEED window would print
    "24h" over a brief written days ago, citing articles that were never in it.
    """
    articles = [_live_row(ROUNDUP, ["FCEL", "BE", "PLUG"])]     # 1h old, not about PLUG
    assert select_recent_corpus(articles, datetime.now(timezone.utc), scope="PLUG")[0] == []
    assert select_recent_corpus(articles, datetime.now(timezone.utc))[1] == 24, (
        "anti-vacuity: the FEED window must be 24h here, so borrowing it would "
        "produce a visibly different badge from the 48h default"
    )

    class _HasStaleCard(_InsightsStub):
        async def get_cards(self, scopes):
            return {"PLUG": {
                "scope": "PLUG", "headline": "Plug Power margin progress",
                "bullets": ["a", "b"], "sentiment": "Neutral",
                "article_count": 4, "generated_at": _written(2),
                "is_stale": False, "refreshing": False, "ai_generated": True,
                "trigger_reason": None, "sources": [],
            }}

    monkeypatch.setattr(
        updates_endpoint, "get_news_cache_service", lambda: _NewsStub(articles)
    )
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _HasStaleCard)
    resp = asyncio.run(updates_endpoint.get_updates_feed(scope="PLUG", limit=50, offset=0))

    assert resp.insight is not None and resp.insight.ai_generated is True
    assert resp.insight.badge == "48h", (
        "an aged-out card must fall back to the widest span, not borrow the feed's"
    )


def test_a_scope_with_no_news_in_the_window_still_shows_no_card(monkeypatch):
    """Anti-vacuity for the change above: the show/hide gate must still be a gate.
    Nothing in 48h means nothing to summarise, and an empty card is worse than none."""
    articles = [_live_row("Plug Power wins hydrogen contract", ["PLUG"], hours_ago=200)]
    resp, _ = _feed(monkeypatch, articles)
    assert resp.insight is None


def test_page_two_never_carries_an_insight_card(monkeypatch):
    """Unchanged contract: a page-2 fallback would summarise yesterday's news and
    replace today's."""
    monkeypatch.setattr(
        updates_endpoint, "get_news_cache_service",
        lambda: _NewsStub([_live_row("Plug Power wins hydrogen contract", ["PLUG"])]),
    )
    monkeypatch.setattr(
        updates_endpoint, "get_news_insight_service", lambda: _InsightsStub()
    )
    resp = asyncio.run(
        updates_endpoint.get_updates_feed(scope="PLUG", limit=50, offset=50)
    )
    assert resp.insight is None


# ── 4. A symbol is not a name (the crypto echo) ──────────────────────────────
#
# Rows starred between the canonical-symbol change (2026-09-09) and the coin-name
# fix (2026-09-11) persisted the ticker itself as `company_name` ("ETHUSD"). Live on
# 2026-09-20 the ETHUSD watchers were split 'ETHUSD' ×1 / 'Ethereum' ×2, and
# `setdefault` took whichever row Supabase returned first. With the echo as the
# "name", `company_name_variants` was ["ethusd"], nothing in any headline matched,
# and the coin's subject corpus filtered to EMPTY → `no_corpus` → no AI card.

def test_a_symbol_echo_is_not_a_name_for_a_coin():
    supabase = _Supabase([{"ticker": "ETHUSD", "company_name": "ETHUSD"}])
    names = _StubSweeper(supabase)._company_names(["ETHUSD"])
    assert names == {"ETHUSD": "Ethereum"}


def test_a_bare_coin_echo_is_replaced_too():
    supabase = _Supabase([{"ticker": "ETHUSD", "company_name": "ETH"}])
    assert _StubSweeper(supabase)._company_names(["ETHUSD"]) == {"ETHUSD": "Ethereum"}


def test_the_echo_row_does_not_win_the_setdefault_lottery():
    """The echo comes FIRST from the database; the real name must still win."""
    supabase = _Supabase([
        {"ticker": "ETHUSD", "company_name": "ETHUSD"},
        {"ticker": "ETHUSD", "company_name": "Ethereum"},
    ])
    assert _StubSweeper(supabase)._company_names(["ETHUSD"]) == {"ETHUSD": "Ethereum"}


def test_an_equity_echo_is_skipped_and_a_later_watcher_wins():
    supabase = _Supabase([
        {"ticker": "AAPL", "company_name": "AAPL"},
        {"ticker": "AAPL", "company_name": "Apple Inc."},
    ])
    assert _StubSweeper(supabase)._company_names(["AAPL"]) == {"AAPL": "Apple Inc."}
    # Alone, an equity echo yields NO name — the filter degrades to symbol + tag
    # order, exactly the pre-existing behaviour, rather than to a dead variant.
    assert _StubSweeper(_Supabase([{"ticker": "AAPL", "company_name": "AAPL"}]))._company_names(["AAPL"]) == {}


def test_a_real_stored_coin_name_is_trusted_as_is():
    supabase = _Supabase([{"ticker": "ETHUSD", "company_name": "Ether"}])
    assert _StubSweeper(supabase)._company_names(["ETHUSD"]) == {"ETHUSD": "Ether"}


def test_an_unknown_coin_echo_yields_no_name():
    supabase = _Supabase([{"ticker": "FOOUSD", "company_name": "FOOUSD"}])
    assert _StubSweeper(supabase)._company_names(["FOOUSD"]) == {}


def test_whitespace_and_case_do_not_disguise_an_echo():
    supabase = _Supabase([{"ticker": "ethusd", "company_name": "  ethusd "}])
    assert _StubSweeper(supabase)._company_names(["ETHUSD"]) == {"ETHUSD": "Ethereum"}


# ── 5. The endpoint names a coin for its badge, and only a coin ──────────────

def _record_endpoint_corpus_calls(monkeypatch, scope):
    calls = []

    def _recording(rows, now, **kwargs):
        calls.append(kwargs)
        return select_recent_corpus(rows, now, **kwargs)

    monkeypatch.setattr(updates_endpoint, "select_recent_corpus", _recording)
    monkeypatch.setattr(
        updates_endpoint, "get_news_cache_service",
        lambda: _NewsStub([_live_row("Ethereum ETF inflows top $1B", ["BTCUSD"])]),
    )
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", lambda: _InsightsStub())
    asyncio.run(updates_endpoint.get_updates_feed(scope=scope, limit=50, offset=0))
    # The feed window (no kwargs) and the subject window (scope=...).
    subject = [c for c in calls if c.get("scope") is not None]
    return calls, subject


def test_the_endpoint_passes_the_coin_name_into_the_subject_filter(monkeypatch):
    calls, subject = _record_endpoint_corpus_calls(monkeypatch, "ETHUSD")
    assert len(calls) == 2 and len(subject) == 1
    assert subject[0] == {"scope": "ETHUSD", "company_name": "Ethereum"}


def test_the_endpoint_names_no_equity(monkeypatch):
    """A DB read per feed load was rejected for the hot path; equities stay None."""
    _, subject = _record_endpoint_corpus_calls(monkeypatch, "AAPL")
    assert subject == [{"scope": "AAPL", "company_name": None}]


def test_a_listed_security_sharing_a_coin_ticker_is_not_named_after_the_coin(monkeypatch):
    """LINK / BTC / ATOM are equities; `crypto_display_name("LINK")` is "Chainlink"."""
    _, subject = _record_endpoint_corpus_calls(monkeypatch, "LINK")
    assert subject == [{"scope": "LINK", "company_name": None}]


def test_the_market_scope_is_never_subject_filtered(monkeypatch):
    calls, subject = _record_endpoint_corpus_calls(monkeypatch, MARKET_SCOPE)
    assert subject == []
    assert all(c.get("scope") is None for c in calls)


def test_a_crypto_ai_card_is_badged_from_articles_the_coin_name_admits(monkeypatch):
    """End to end: three fresh rows that only the NAME admits (tagged BTCUSD, titled
    'Ethereum …') make a well-covered 24h window for ETHUSD → badge "24h". Without
    the name the subject corpus is empty and the badge would fall back to "48h"."""
    articles = [
        _live_row("Ethereum ETF inflows top $1B", ["BTCUSD"], hours_ago=1),
        _live_row("Ethereum staking yield climbs", ["BTCUSD"], hours_ago=2),
        _live_row("Ethereum gas fees hit a yearly low", ["BTCUSD"], hours_ago=3),
    ]
    now = datetime.now(timezone.utc)
    assert select_recent_corpus(articles, now, scope="ETHUSD")[0] == [], "precondition"
    assert len(select_recent_corpus(articles, now, scope="ETHUSD", company_name="Ethereum")[0]) == 3

    class _HasCard(_InsightsStub):
        async def get_cards(self, scopes):
            return {"ETHUSD": {
                "scope": "ETHUSD", "headline": "Ethereum rallies", "bullets": ["a", "b"],
                "sentiment": "Bullish", "article_count": 3,
                "generated_at": _written(1), "is_stale": False,
                "refreshing": False, "ai_generated": True, "trigger_reason": None,
                "sources": [],
            }}

    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", lambda: _NewsStub(articles))
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _HasCard)
    resp = asyncio.run(updates_endpoint.get_updates_feed(scope="ETHUSD", limit=50, offset=0))
    assert resp.insight is not None and resp.insight.badge == "24h"


# ── 6. The badge never under-claims what the card cites ──────────────────────

def test_a_widened_card_keeps_its_48h_badge_after_the_day_fills_in(monkeypatch):
    """The card was written over 48h (it cites yesterday's Invezz piece). Three fresh
    articles then landed while the sweeper was capped. The recompute alone says
    "24h"; the cited floor keeps the badge honest at "48h"."""
    articles = [
        _live_row("Plug Power lands a 5MW order", ["PLUG"], hours_ago=1),
        _live_row("Plug Power stock forms a risky pattern", ["PLUG"], hours_ago=2),
        _live_row("Plug Power hydrogen plant reaches nameplate", ["PLUG"], hours_ago=3),
        _live_row("Plug Power cuts guidance", ["PLUG"], hours_ago=30),
    ]
    for i, a in enumerate(articles):
        a["article_url"] = f"https://x/{i}"
    now = datetime.now(timezone.utc)
    assert select_recent_corpus(articles, now, scope="PLUG")[1] == 24, "precondition"

    class _HasCard(_InsightsStub):
        async def get_cards(self, scopes):
            return {"PLUG": {
                "scope": "PLUG", "headline": "Plug Power sees mixed demand",
                "bullets": ["a", "b"], "sentiment": "Neutral", "article_count": 2,
                "generated_at": _written(2.5), "is_stale": False,
                "refreshing": False, "ai_generated": True, "trigger_reason": None,
                "sources": [{"title": "t", "url": "https://x/3"}, {"title": "t", "url": "https://x/2"}],
            }}

    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", lambda: _NewsStub(articles))
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _HasCard)
    resp = asyncio.run(updates_endpoint.get_updates_feed(scope="PLUG", limit=50, offset=0))
    assert resp.insight is not None and resp.insight.badge == "48h"


def test_a_fresh_card_is_still_badged_24h(monkeypatch):
    """Anti-vacuity for the floor: cited rows all inside 24h → the recompute stands."""
    articles = [
        _live_row("Plug Power lands a 5MW order", ["PLUG"], hours_ago=1),
        _live_row("Plug Power stock forms a risky pattern", ["PLUG"], hours_ago=2),
        _live_row("Plug Power hydrogen plant reaches nameplate", ["PLUG"], hours_ago=3),
    ]
    for i, a in enumerate(articles):
        a["article_url"] = f"https://x/{i}"

    class _HasCard(_InsightsStub):
        async def get_cards(self, scopes):
            return {"PLUG": {
                "scope": "PLUG", "headline": "h", "bullets": ["a", "b"], "sentiment": "Neutral",
                "article_count": 3, "generated_at": _written(0.5), "is_stale": False,
                "refreshing": False, "ai_generated": True, "trigger_reason": None,
                "sources": [{"title": "t", "url": "https://x/0"}, {"title": "t", "url": "https://x/2"}],
            }}

    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", lambda: _NewsStub(articles))
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _HasCard)
    resp = asyncio.run(updates_endpoint.get_updates_feed(scope="PLUG", limit=50, offset=0))
    assert resp.insight is not None and resp.insight.badge == "24h"


# ── 7. The fallback card's `refreshing` knows the crypto pass exists ─────────

def _real_fallback_feed(monkeypatch, scope, market_active):
    import app.services.news_insight_service as nis
    from app.services.news_insight_service import NewsInsightService

    class _RealFallback(NewsInsightService):
        def __init__(self):
            pass

        async def get_cards(self, scopes):
            return {}

    monkeypatch.setattr(nis, "is_market_active", lambda: market_active)
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _RealFallback)
    monkeypatch.setattr(
        updates_endpoint, "get_news_cache_service",
        lambda: _NewsStub([_live_row("Ethereum ETF inflows top $1B", ["ETHUSD"])]),
    )
    return asyncio.run(updates_endpoint.get_updates_feed(scope=scope, limit=50, offset=0))


def test_a_cold_coin_fallback_promises_the_off_hours_pass(monkeypatch):
    """Overnight, a coin with no AI card yet WILL get one from the crypto pass within
    30 minutes, so the fallback may tell iOS to re-poll; an equity's promise cannot be
    kept until the next session and stays False."""
    coin = _real_fallback_feed(monkeypatch, "ETHUSD", market_active=False)
    assert coin.insight is not None and coin.insight.ai_generated is False
    assert coin.insight.refreshing is True
    equity = _real_fallback_feed(monkeypatch, "AAPL", market_active=False)
    assert equity.insight is not None and equity.insight.refreshing is False


def test_the_fallback_still_promises_during_the_session(monkeypatch):
    """`refreshing` follows the sweeper's SCHEDULE, not this scope's subject window —
    a deliberate choice (review F3, 2026-12-21). The feed here holds only a story about
    ANOTHER asset, so AAPL's subject window is empty and the gate would answer
    `no_corpus` for an article card; but the endpoint cannot see the jump band, and a
    live jumper in exactly this state can still get a web-only card. Changing this to
    consult `subject_recent` must be a decision that handles jumpers, not a drive-by."""
    now = datetime.now(timezone.utc)
    feed = [_live_row("Ethereum ETF inflows top $1B", ["ETHUSD"])]
    assert select_recent_corpus(feed, now, scope="AAPL")[0] == [], (
        "anti-vacuity: the subject window must be empty, or this pins nothing"
    )
    equity = _real_fallback_feed(monkeypatch, "AAPL", market_active=True)
    assert equity.insight is not None and equity.insight.refreshing is True
    assert equity.insight.bullets[-1].endswith("the AI summary is still being prepared."), (
        "the pad line and the flag must make the same promise"
    )


# ── 8. The endpoint windows an equity with the name the SWEEPER used ─────────
#
# `select_recent_corpus` has two callers that must agree. The sweeper windows ORCL's
# corpus with "Oracle Corporation"; the endpoint used to pass `company_name=None` for
# every non-crypto scope, so its subject set (an OR of tag / symbol / NAME) could only be
# smaller — the badge widened to "48h" over a card the sweeper wrote from the last 24 h.
# The fix: the sweeper records its names in a process-local memo the endpoint reads.

def _orcl_by_name_articles():
    """Three fresh stories about Oracle that only the NAME can attribute (another
    company's lead tag, no "ORCL" token), plus one 30h-old story led by ORCL."""
    rows = [
        _live_row("Oracle signs a multibillion cloud deal", ["MSFT", "ORCL"], hours_ago=2),
        _live_row("Oracle expands its data-centre footprint", ["AMZN", "ORCL"], hours_ago=5),
        _live_row("Oracle names a new cloud chief", ["GOOGL", "ORCL"], hours_ago=9),
        _live_row("Database backlog update", ["ORCL"], hours_ago=30),
    ]
    for i, r in enumerate(rows, 1):
        r["article_url"] = f"https://x.test/u{i}"
    return rows


def _orcl_ai_card():
    """An AI card that cites exactly the three fresh, name-attributed stories."""
    return {
        "scope": "ORCL", "headline": "Oracle cloud momentum", "bullets": ["a", "b"],
        "sentiment": "Neutral", "article_count": 3,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "is_stale": False, "refreshing": False, "ai_generated": True,
        "trigger_reason": None,
        "sources": [{"title": f"s{i}", "url": f"https://x.test/u{i}"} for i in (1, 2, 3)],
    }


def _orcl_feed(monkeypatch, articles):
    class _HasCard(_InsightsStub):
        async def get_cards(self, scopes):
            return {"ORCL": _orcl_ai_card()}

    monkeypatch.setattr(
        updates_endpoint, "get_news_cache_service", lambda: _NewsStub(articles)
    )
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _HasCard)
    return asyncio.run(updates_endpoint.get_updates_feed(scope="ORCL", limit=50, offset=0))


@pytest.fixture
def _fresh_name_memo(monkeypatch):
    import app.services.news_insight_service as nis
    monkeypatch.setattr(nis, "_SUBJECT_NAMES", {})
    return nis


def test_the_badge_matches_the_sweepers_window_once_the_name_is_known(
    monkeypatch, _fresh_name_memo,
):
    nis = _fresh_name_memo
    articles = _orcl_by_name_articles()
    now = datetime.now(timezone.utc)
    # Preconditions — what each caller's window really is on these rows.
    assert select_recent_corpus(articles, now, scope="ORCL",
                                company_name="Oracle Corporation")[1] == 24
    assert select_recent_corpus(articles, now, scope="ORCL")[1] == 48, (
        "anti-vacuity: without the name the subject window must widen, or this test "
        "cannot tell the two callers apart"
    )

    # Before any sweep: no name, today's behaviour (the drift this fix closes).
    assert _orcl_feed(monkeypatch, articles).insight.badge == "48h"

    # The sweeper windowed ORCL with the watchlist name and recorded it.
    nis.remember_subject_names(["ORCL"], {"ORCL": "Oracle Corporation"}, complete=True)
    resp = _orcl_feed(monkeypatch, articles)
    assert resp.insight is not None and resp.insight.ai_generated is True
    assert resp.insight.badge == "24h", (
        "the endpoint windowed without the sweeper's company name — the badge widened "
        "past the 24 h the card summarised"
    )


def test_a_coin_keeps_its_own_display_name_not_the_memo(monkeypatch, _fresh_name_memo):
    """Crypto stays on `crypto_display_name`: a stale or odd memo entry for a coin must
    not change which name its subject window uses."""
    nis = _fresh_name_memo
    nis.remember_subject_names(["ETHUSD"], {"ETHUSD": "Totally Different"}, complete=True)
    calls = []
    real = updates_endpoint.select_recent_corpus

    def _recording(rows, now, **kwargs):
        calls.append(kwargs)
        return real(rows, now, **kwargs)

    monkeypatch.setattr(updates_endpoint, "select_recent_corpus", _recording)
    monkeypatch.setattr(
        updates_endpoint, "get_news_cache_service",
        lambda: _NewsStub([_live_row("Ethereum ETF inflows top $1B", ["ETHUSD"])]),
    )
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", _InsightsStub)
    asyncio.run(updates_endpoint.get_updates_feed(scope="ETHUSD", limit=50, offset=0))
    subject_calls = [c for c in calls if c.get("scope") == "ETHUSD"]
    assert subject_calls and subject_calls[0]["company_name"] != "Totally Different"
    assert subject_calls[0]["company_name"]          # the coin's real display name


def test_the_name_memo_forgets_only_on_a_complete_read_and_is_bounded(_fresh_name_memo):
    nis = _fresh_name_memo
    nis.remember_subject_names(
        ["__MARKET__", "orcl", "PLUG"], {"ORCL": "Oracle Corporation"}, complete=True,
    )
    assert nis.subject_name_for("ORCL") == "Oracle Corporation"
    assert nis.subject_name_for("orcl") == "Oracle Corporation", "keyed upper-case"
    assert nis.subject_name_for("PLUG") is None
    assert nis.subject_name_for("__MARKET__") is None, "the market has no company name"
    assert nis.subject_name_for(None) is None

    # A FAILED names read keeps the last names (the cards on screen were written with them).
    nis.remember_subject_names(["ORCL"], {}, complete=False)
    assert nis.subject_name_for("ORCL") == "Oracle Corporation"
    # A complete read that has no name for it: the sweep windowed by symbol + tag alone.
    nis.remember_subject_names(["ORCL"], {}, complete=True)
    assert nis.subject_name_for("ORCL") is None

    # Junk never raises.
    nis.remember_subject_names(None, None, complete=True)
    nis.remember_subject_names(["X"], {"X": 42}, complete=False)
    assert nis.subject_name_for("X") is None

    # Bounded: the oldest entries go first, the newest survive.
    cap = nis._SUBJECT_NAMES_MAX_ENTRIES
    nis.remember_subject_names(
        [f"T{i}" for i in range(cap + 10)],
        {f"T{i}": f"Name {i}" for i in range(cap + 10)}, complete=True,
    )
    assert len(nis._SUBJECT_NAMES) == cap
    assert nis.subject_name_for("T0") is None
    assert nis.subject_name_for(f"T{cap + 9}") == f"Name {cap + 9}"


def test_the_sweep_records_the_names_it_windowed_with(monkeypatch, _fresh_name_memo):
    """The CALL-SITE half: deleting the sweeper's `remember_subject_names(...)` call
    leaves the memo empty and the endpoint silently back on `company_name=None`."""
    import app.services.updates_insight_sweeper as sweeper_mod
    from app.services.updates_insight_sweeper import _MarkedRead

    nis = _fresh_name_memo

    class _CompleteNames(_SweepStub):
        def _company_names(self, scopes):
            return _MarkedRead({"ORCL": "Oracle Corporation"}, complete=True)

    monkeypatch.setattr(sweeper_mod, "is_market_active", lambda: True)
    asyncio.run(_CompleteNames().run_sweep(refresh_news=False))
    assert nis.subject_name_for("ORCL") == "Oracle Corporation"


# ── 9. An off-hours restart: the crypto pass seeds the EQUITIES' names once ──
#
# Review F2 (2026-12-21): only the market pass windowed equities, so a restart at 20:00 ET
# or over a weekend left `subject_name_for("ORCL")` None until 04:00 ET on the next
# trading day (~54 h) — and the badge drift section 8 fixes came back for that long.

class _OffHoursStub(_SweepStub):
    """Universe MARKET + ORCL + ETHUSD; records every names read it is asked for."""

    def __init__(self, *, names_complete=True, universe=None):
        super().__init__()
        self.name_reads = []
        self.names_complete = names_complete
        self.universe = universe or [MARKET_SCOPE, "ORCL", "ETHUSD"]

    async def _universe(self):
        return list(self.universe)

    def _company_names(self, scopes):
        from app.services.updates_insight_sweeper import _MarkedRead

        self.name_reads.append(list(scopes))
        if not self.names_complete:
            return _MarkedRead(complete=False)
        known = {"ORCL": "Oracle Corporation", "ETHUSD": "Ethereum"}
        return _MarkedRead({s: known[s] for s in scopes if s in known}, complete=True)

    def get_cached_bulk(self, scopes, limit):
        return {s: [] for s in scopes}


def _equity_reads(stub):
    return [r for r in stub.name_reads if "ORCL" in r]


def test_an_off_hours_restart_seeds_the_equity_names_once(monkeypatch, _fresh_name_memo):
    import app.services.updates_insight_sweeper as sweeper_mod

    nis = _fresh_name_memo
    monkeypatch.setattr(sweeper_mod, "is_market_active", lambda: False)
    stub = _OffHoursStub()
    asyncio.run(stub.run_sweep(refresh_news=False, crypto_only=True))
    assert nis.subject_name_for("ORCL") == "Oracle Corporation", (
        "the off-hours pass left the equity without the name its card was written with"
    )
    assert nis.subject_name_for("ETHUSD") == "Ethereum", "the coin pass still records coins"
    assert _equity_reads(stub) == [["ORCL"]], (
        "the seed reads the equities only — never MARKET, never the coins twice"
    )

    asyncio.run(stub.run_sweep(refresh_news=False, crypto_only=True))
    assert len(_equity_reads(stub)) == 1, "a complete seed is read once per process"


def test_the_seed_runs_even_when_the_universe_holds_no_coin(monkeypatch, _fresh_name_memo):
    """The crypto pass returns early on a coin-free universe — the seed comes first."""
    import app.services.updates_insight_sweeper as sweeper_mod

    nis = _fresh_name_memo
    monkeypatch.setattr(sweeper_mod, "is_market_active", lambda: False)
    # A Saturday: on an early-close afternoon the market card rides on this pass (2026-12-30).
    pin_clock(monkeypatch, datetime(2026, 12, 26, 19, 0, tzinfo=timezone.utc), sweeper_mod)
    stub = _OffHoursStub(universe=[MARKET_SCOPE, "ORCL"])
    assert asyncio.run(stub.run_sweep(refresh_news=False, crypto_only=True)) == {}
    assert nis.subject_name_for("ORCL") == "Oracle Corporation"


def test_a_failed_seed_keeps_the_old_names_and_retries(monkeypatch, _fresh_name_memo):
    import app.services.updates_insight_sweeper as sweeper_mod

    nis = _fresh_name_memo
    nis.remember_subject_names(["ORCL"], {"ORCL": "Oracle Corporation"}, complete=True)
    monkeypatch.setattr(sweeper_mod, "is_market_active", lambda: False)
    stub = _OffHoursStub(names_complete=False)
    asyncio.run(stub.run_sweep(refresh_news=False, crypto_only=True))
    assert nis.subject_name_for("ORCL") == "Oracle Corporation", (
        "a FAILED read must not forget the name the card on screen was written with"
    )
    asyncio.run(stub.run_sweep(refresh_news=False, crypto_only=True))
    assert len(_equity_reads(stub)) == 2, "a failed seed must be retried on the next pass"


def test_a_market_pass_makes_the_seed_unnecessary(monkeypatch, _fresh_name_memo):
    import app.services.updates_insight_sweeper as sweeper_mod

    nis = _fresh_name_memo
    stub = _OffHoursStub()
    monkeypatch.setattr(sweeper_mod, "is_market_active", lambda: True)
    asyncio.run(stub.run_sweep(refresh_news=False))
    assert nis.subject_name_for("ORCL") == "Oracle Corporation"
    reads_after_market = len(_equity_reads(stub))
    monkeypatch.setattr(sweeper_mod, "is_market_active", lambda: False)
    asyncio.run(stub.run_sweep(refresh_news=False, crypto_only=True))
    assert len(_equity_reads(stub)) == reads_after_market, (
        "the market pass already recorded every equity's name"
    )
