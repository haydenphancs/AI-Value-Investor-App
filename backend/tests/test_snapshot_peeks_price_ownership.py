"""The two snapshot reads the portfolio Snapshots radar added (2026-12-11), and the rules that
decide whether a Price or Insiders & Ownership card counts as a RATING there.

1. `valuation_snapshot_service.judged_multiple_count` over cards built by
   `build_price_snapshot` itself (a healthy card, a bank with excluded rows, a loss-maker with
   no P/E, thin peers, a fiscal-year P/FCF) and over the same cards read back through the
   Supabase tier — the count comes from the CACHED object, with no payload-version bump.
2. `portfolio_insights_service._price_rated` / `_ownership_rated`: a degraded / unknown build,
   fewer than two judged multiples, or an insider-fetch outage is unrated (0), never the
   neutral 3 the card itself shows.
3. The cache-only peeks (`peek_price_snapshot_with_status`, `peek_ownership_snapshot_with_status`)
   read both tiers and never build, never call FMP, never attach the Caydex estimate, and the
   ownership peek never reads the stale-served key.
4. The radar's Price rater never attaches the Pro-only Caydex estimate, even with
   `DCF_ENABLED` on; the stock screen's getter still does. The ownership rater is strict.

Hermetic: every Supabase / FMP / holders read is a stub on the instance or the module binding
the caller uses.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from app.config import settings
from app.schemas.holders import HoldersResponse
from app.schemas.stock_overview import SnapshotItemResponse, SnapshotMetricResponse
from app.services import ownership_snapshot_service as oss
from app.services import portfolio_insights_service as pis
from app.services import valuation_snapshot_service as vss
from app.services.financials_metric_gate import score_excluded_rows

_BENCH = {"pe_ratio": 20.0, "pb_ratio": 3.0, "ps_ratio": 4.0, "pfcf_ratio": 22.0,
          "ev_ebitda": 14.0}
_ALL_FIVE = {"priceToEarningsRatioTTM": 15.0, "priceToBookRatioTTM": 2.0,
             "priceToSalesRatioTTM": 3.0, "priceToFreeCashFlowRatioTTM": 18.0,
             "enterpriseValueMultipleTTM": 11.0}
_BANK = {"priceToEarningsRatioTTM": 11.0, "priceToBookRatioTTM": 1.2,
         "priceToSalesRatioTTM": 3.0, "priceToFreeCashFlowRatioTTM": 9.0,
         "enterpriseValueMultipleTTM": 7.0}
_LOSS = {"priceToEarningsRatioTTM": -18.75, "priceToBookRatioTTM": 2.0,
         "priceToSalesRatioTTM": 3.0, "enterpriseValueMultipleTTM": -4.0}


def _card(fr, *, bench=None, km=None, cf=None, excluded=frozenset()):
    return vss.build_price_snapshot(
        fr=fr, km=km or {}, cf=cf or {}, inc={}, bs={}, profile={},
        bench=_BENCH if bench is None else bench, ticker="TEST", excluded_rows=excluded,
    )


def _healthy():
    return _card(_ALL_FIVE)


def _bank_with_peers():
    return _card(_BANK, bench={"pe_ratio": 12.0, "pb_ratio": 1.4},
                 excluded=score_excluded_rows("Banks - Regional"))


def _bank_thin():
    return _card(_BANK, bench={}, excluded=score_excluded_rows("Banks - Regional"))


def _loss_maker_thin_peers():
    return _card(_LOSS, km={"freeCashFlowYieldTTM": -0.05}, bench={})


def _loss_maker_with_peers():
    return _card(_LOSS, km={"freeCashFlowYieldTTM": -0.05})


def _pe_only_thin_peers():
    return _card(_ALL_FIVE, bench={})


def _fiscal_year_pfcf():
    return _card({"priceToEarningsRatioTTM": 15.0}, km={"marketCap": 1e11},
                 cf={"freeCashFlow": 5e9, "fiscalYear": "2025", "date": "2025-12-31"},
                 bench={"pfcf_ratio": 22.0})


# ═══════════════════ 1. judged multiples, read from the card itself ═══════════════════


@pytest.mark.parametrize("build, judged, card_rating", [
    (_healthy, 5, 4),
    # A bank: P/S, P/FCF and EV/EBITDA read "N/M" and never vote; P/E + P/B carry it.
    (_bank_with_peers, 2, 3),
    # A bank with no peer median for P/B: one judged — the card itself is already unrated.
    (_bank_thin, 1, 0),
    # THE TRAP: a loss-maker (P/E "Neg.") with no peer medians judged NOTHING, yet the card
    # reads 3 "Moderate" — four neutral votes and a neutral P/E.
    (_loss_maker_thin_peers, 0, 3),
    # The same loss-maker beside peers: P/B and P/S judged; P/E "Neg." and EV/EBITDA "Neg."
    # carry a neutral 3 on the row, which is NOT a judgement.
    (_loss_maker_with_peers, 2, 3),
    # Thin peers: P/E on its own bands is the only judgement; four neutral 3s fill the rest.
    (_pe_only_thin_peers, 1, 3),
    # A P/FCF shown on a FISCAL-YEAR basis has no `numeric_value` but was judged.
    (_fiscal_year_pfcf, 2, 3),
], ids=["healthy", "bank", "bank-thin", "loss-thin", "loss-peers", "pe-only", "fy-pfcf"])
def test_judged_multiples_over_real_cards(build, judged, card_rating):
    card = build()
    assert card.rating == card_rating, "the card's own rating moved — re-read this suite"
    assert vss.judged_multiple_count(card) == judged


def test_a_judged_count_never_reads_the_earnings_yield_or_a_duplicate_row():
    card = _healthy()
    dup = card.model_copy(update={"metrics": list(card.metrics) + [card.metrics[0]]})
    assert vss.judged_multiple_count(dup) == 5
    # Earnings Yield prints a number but is informational (score None, not weighed).
    only_yield = card.model_copy(update={
        "metrics": [m for m in card.metrics if m.metric_key == "earnings_yield"]})
    assert vss.judged_multiple_count(only_yield) == 0


@pytest.mark.parametrize("value, score, judged", [
    ("12.50", 4, True),
    ("0.00", 5, True),       # a tiny positive multiple prints "0.00" — still a number
    ("—", 3, False),         # absent / zero
    ("Neg.", 3, False),      # negative: a neutral 3 on the row, not a judgement
    ("N/M", None, False),    # left out for this business
    ("12.50", None, False),  # a positive multiple with no usable peer median
    ("nan", 4, False),
    ("inf", 4, False),
    ("12.50", True, False),  # a bool is not a score
    ("12.50", 0, False),
    ("12.50", 6, False),
])
def test_one_row_is_judged_only_with_a_score_and_a_printed_number(value, score, judged):
    row = SimpleNamespace(metric_key="pb", value=value, score=score)
    assert vss.judged_multiple_count(SimpleNamespace(metrics=[row])) == int(judged)


@pytest.mark.parametrize("snap", [None, object(), SimpleNamespace(metrics=None),
                                  SimpleNamespace(metrics="pe")])
def test_anything_that_is_not_a_card_judged_nothing(snap):
    assert vss.judged_multiple_count(snap) == 0


class _SnapshotTable:
    """`snapshot_cache` for one (ticker, category) row: the upsert stores it, the read
    returns it — the exact payload the current build writes."""

    def __init__(self):
        self.rows: List[Dict[str, Any]] = []
        self.reads = 0

    def table(self, name):
        assert name == "snapshot_cache"
        return self

    def upsert(self, row, on_conflict=None):
        self.rows = [row]
        return self

    def select(self, *_a):
        self.reads += 1
        return self

    def eq(self, *_a):
        return self

    def limit(self, *_a):
        return self

    def execute(self):
        return SimpleNamespace(data=[dict(r) for r in self.rows])


def _valuation_service(table=None):
    svc = object.__new__(vss.ValuationSnapshotService)
    svc.supabase = table if table is not None else _SnapshotTable()
    svc.fmp = _NoFMP()
    return svc


class _NoFMP:
    def __getattr__(self, name):
        raise AssertionError(f"a cache read called FMP ({name})")


@pytest.mark.parametrize("dcf_on", [False, True])
@pytest.mark.parametrize("build, judged", [
    (_healthy, 5), (_bank_with_peers, 2), (_loss_maker_thin_peers, 0),
    (_pe_only_thin_peers, 1), (_fiscal_year_pfcf, 2),
])
def test_the_count_survives_the_supabase_tier_without_a_version_bump(
    monkeypatch, dcf_on, build, judged,
):
    """Rows written by the CURRENT payload version carry everything the count reads: the
    same number comes back from Supabase. A version bump (every row rebuilt — FMP cost) was
    never needed."""
    monkeypatch.setattr(settings, "DCF_ENABLED", dcf_on)
    table = _SnapshotTable()
    svc = _valuation_service(table)
    card = build()
    svc._upsert_supabase_cache("TEST", card, None)
    assert table.rows[0]["response_json"][vss._VERSION_KEY] == vss._SNAPSHOT_PAYLOAD_VERSION
    back = svc._check_supabase_cache("TEST")
    assert back is not None, "the current version's row must read back"
    assert back.rating == card.rating
    assert vss.judged_multiple_count(back) == judged
    # 13 (2026-12-20): the earnings stamp; the judged count reads the same.
    # 14 (2026-12-22): stars round a half UP (`star_rating`); the judged count reads the same.
    # 15 (2026-12-25): the multiples rest on a market cap that counts every share class; the
    # judged count reads the same. 16 (2027-01-01): so do those of a foreign company whose US shares
    # FMP counts wrong; the judged count reads the same.
    assert vss._SNAPSHOT_PAYLOAD_VERSION == 16, (
        "the payload version moved — the radar must still read the judged count from rows "
        "of the new version; re-run this suite's cards against it"
    )


# ═══════════════════ 2. what counts as a rating on the radar ═══════════════════


@pytest.mark.parametrize("build, degraded, expect_rated", [
    (_healthy, [], True),
    (_bank_with_peers, [], True),
    (_fiscal_year_pfcf, [], True),
    (_healthy, ["ratios"], False),             # a degraded build
    (_healthy, ["status_unknown"], False),     # unknown provenance: fail closed
    (_healthy, None, False),
    (_loss_maker_thin_peers, [], False),       # 3 "Moderate" from nothing
    (_pe_only_thin_peers, [], False),          # one judged multiple
    (_bank_thin, [], False),
])
def test_price_counts_only_when_clean_and_judged_twice(build, degraded, expect_rated):
    card = build()
    got = pis._price_rated(card, degraded)
    assert pis._rating_of(got) == (card.rating if expect_rated else 0)
    assert card.rating == build().rating, "the card itself is never changed (a copy is)"


def _ownership_card(*, insider_unavailable=False, institutions_unknown=False):
    holders = HoldersResponse(symbol="NYAX")
    breakdown = holders.shareholder_breakdown.model_copy(update={
        "insiders_percent": 5.0, "institutions_percent": 60.0, "public_other_percent": 35.0,
        "institutions_unknown": institutions_unknown,
    })
    summary = holders.insider_data.summary.model_copy(update={
        "total_net_flow": 0.4, "is_positive": True, "net_flow_usd_millions": 3.0,
    })
    insider = holders.insider_data.model_copy(update={
        "summary": summary, "unavailable": True if insider_unavailable else None,
    })
    holders = holders.model_copy(update={"shareholder_breakdown": breakdown,
                                         "insider_data": insider})
    return object.__new__(oss.OwnershipSnapshotService)._compute_from_holders(holders)


def test_an_insider_outage_card_is_rated_by_the_card_but_never_by_the_radar():
    """Today the card scores a FAILED insider fetch as "no activity" (a neutral 3 on its
    heaviest factor) and still reads 1-5. The radar never averages that in."""
    healthy = _ownership_card()
    outage = _ownership_card(insider_unavailable=True)
    assert 1 <= outage.rating <= 5, "the card still rates an insider outage"
    insider_row = next(m for m in outage.metrics if m.name == pis._OWNERSHIP_INSIDER_ROW)
    assert insider_row.value == pis._OWNERSHIP_NO_VALUE
    # The holders build reports the outage in its status: unrated on the radar.
    assert pis._rating_of(pis._ownership_rated(outage, ["Insider trading"])) == 0
    # Even if a status said clean, the "—" row alone keeps it unrated (second check).
    assert pis._rating_of(pis._ownership_rated(outage, [])) == 0
    # Anti-vacuity twin: a complete build counts.
    assert pis._rating_of(pis._ownership_rated(healthy, [])) == healthy.rating >= 1


@pytest.mark.parametrize("status", [["Insider trading"], ["Institutional holders"],
                                    ["stale_row"], ["status_unknown"], None])
def test_any_ownership_status_but_clean_is_unrated(status):
    card = _ownership_card()
    assert pis._rating_of(pis._ownership_rated(card, status)) == 0


def test_unrated_works_on_a_value_that_is_not_a_model():
    assert pis._rating_of(pis._unrated(SimpleNamespace(rating=4))) == 0


# ═══════════════════ 3. the cache-only peeks ═══════════════════


@pytest.fixture
def fresh_valuation(monkeypatch):
    monkeypatch.setattr(vss, "_cache", {})
    monkeypatch.setattr(vss, "_inflight", {})
    monkeypatch.setattr(vss, "_degraded_by_key", {})
    table = _SnapshotTable()
    svc = _valuation_service(table)
    monkeypatch.setattr(vss, "get_valuation_snapshot_service", lambda: svc)

    async def _never_build(*a, **k):
        raise AssertionError("a cache read must never build")

    async def _never_estimate(*a, **k):
        raise AssertionError("the radar never attaches the Caydex estimate")

    monkeypatch.setattr(svc, "_compute_with_status", _never_build)
    monkeypatch.setattr(svc, "_attach_serve_time_estimate", _never_estimate)
    monkeypatch.setattr(vss, "caydex_estimate_with_status", _never_estimate)
    return svc, table


@pytest.mark.asyncio
async def test_price_peek_reads_memory_then_supabase_and_never_builds(fresh_valuation):
    svc, table = fresh_valuation
    # Miss on both tiers: None (a miss), never a build.
    assert await svc.peek_price_snapshot_with_status("aapl") is None
    assert table.reads == 1

    # Supabase tier: promoted to memory and noted clean.
    card = _healthy()
    svc._upsert_supabase_cache("AAPL", card, None)
    got = await svc.peek_price_snapshot_with_status("AAPL")
    assert got is not None and got[1] == [] and got[0].rating == card.rating
    assert vss._cache_get("val_snapshot:AAPL") is got[0]
    assert vss._degraded_of("val_snapshot:AAPL", got[0]) == []

    # Memory tier: no second Supabase read; its own noted status comes back.
    reads = table.reads
    again = await svc.peek_price_snapshot_with_status("AAPL")
    assert again[0] is got[0] and again[1] == [] and table.reads == reads

    # A degraded build held in memory reports its legs; one with no note fails closed.
    degraded = _healthy()
    vss._cache_set("val_snapshot:MSFT", degraded)
    vss._note_degraded("val_snapshot:MSFT", degraded, ["ratios"])
    assert (await svc.peek_price_snapshot_with_status("MSFT"))[1] == ["ratios"]
    vss._cache_set("val_snapshot:NVDA", _healthy())
    assert (await svc.peek_price_snapshot_with_status("NVDA"))[1] == ["status_unknown"]


@pytest.mark.asyncio
async def test_price_peek_never_joins_an_in_flight_build(fresh_valuation):
    svc, _ = fresh_valuation
    vss._inflight["val_snapshot:AAPL"] = asyncio.get_running_loop().create_future()
    try:
        assert await asyncio.wait_for(svc.peek_price_snapshot_with_status("AAPL"), 1) is None
    finally:
        vss._inflight.clear()


@pytest.fixture
def fresh_ownership(monkeypatch):
    monkeypatch.setattr(oss, "_cache", {})
    monkeypatch.setattr(oss, "_short_ttl", {})
    monkeypatch.setattr(oss, "_inflight", {})
    monkeypatch.setattr(oss, "_status_by_key", {})
    table = _SnapshotTable()
    svc = object.__new__(oss.OwnershipSnapshotService)
    svc.supabase = table
    monkeypatch.setattr(oss, "get_ownership_snapshot_service", lambda: svc)
    asked: List[dict] = []

    async def _never_build(ticker, **kw):
        asked.append(kw)
        raise AssertionError("a cache read must never build")

    monkeypatch.setattr(svc, "_compute_with_status", _never_build)
    return svc, table, asked


@pytest.mark.asyncio
async def test_ownership_peek_reads_the_strict_key_then_supabase_and_never_builds(fresh_ownership):
    svc, table, asked = fresh_ownership
    assert await svc.peek_ownership_snapshot_with_status("nyax") is None

    # A snapshot computed from a STALE-served holders row lives under its own key for the
    # overview's opt-in only: the peek never reads it.
    stale = _ownership_card()
    oss._cache_set(oss._stale_key("NYAX"), stale, ttl=60)
    oss._note_status(oss._stale_key("NYAX"), stale, ["stale_row"])
    assert await svc.peek_ownership_snapshot_with_status("NYAX") is None

    # Supabase tier: promoted to the strict key and noted clean.
    card = _ownership_card()
    svc._upsert_supabase_cache("NYAX", card)
    got = await svc.peek_ownership_snapshot_with_status("NYAX")
    assert got is not None and got[1] == [] and got[0] is not stale
    assert oss._cache_get("ownership_snapshot:NYAX") is got[0]
    assert oss._status_of("ownership_snapshot:NYAX", got[0]) == []

    # Memory tier: a degraded build reports its sources; no record fails closed.
    reads = table.reads
    deg = _ownership_card(insider_unavailable=True)
    oss._cache_set("ownership_snapshot:KO", deg)
    oss._note_status("ownership_snapshot:KO", deg, ["Insider trading"])
    assert (await svc.peek_ownership_snapshot_with_status("KO"))[1] == ["Insider trading"]
    oss._cache_set("ownership_snapshot:PEP", _ownership_card())
    assert (await svc.peek_ownership_snapshot_with_status("PEP"))[1] == ["status_unknown"]
    assert table.reads == reads, "a memory hit never reads Supabase"
    assert asked == []


@pytest.mark.asyncio
async def test_the_radar_peekers_apply_the_rating_rules(fresh_valuation, fresh_ownership):
    """The seam the radar reads (`_quality_peekers`): a cached Price card with one judged
    multiple and a cached ownership card from a degraded build both read 0; clean, judged
    cards keep their rating; a miss stays None (phase 2 builds it)."""
    vsvc, _ = fresh_valuation
    osvc, _, _ = fresh_ownership
    thin = _pe_only_thin_peers()
    vss._cache_set("val_snapshot:THIN", thin)
    vss._note_degraded("val_snapshot:THIN", thin, [])
    good = _healthy()
    vss._cache_set("val_snapshot:GOOD", good)
    vss._note_degraded("val_snapshot:GOOD", good, [])
    deg = _ownership_card(insider_unavailable=True)
    oss._cache_set("ownership_snapshot:DEG", deg)
    oss._note_status("ownership_snapshot:DEG", deg, ["Insider trading"])
    ok = _ownership_card()
    oss._cache_set("ownership_snapshot:GOOD", ok)
    oss._note_status("ownership_snapshot:GOOD", ok, [])

    peek = pis.PortfolioInsightsService._quality_peekers()
    assert pis._rating_of(await peek["price"]("THIN")) == 0
    assert pis._rating_of(await peek["price"]("GOOD")) == good.rating == 4
    assert pis._rating_of(await peek["ownership"]("DEG")) == 0
    assert pis._rating_of(await peek["ownership"]("GOOD")) == ok.rating >= 1
    assert await peek["price"]("MISS") is None
    assert await peek["ownership"]("MISS") is None


# ═══════════════════ 4. the raters: no Caydex estimate, strict ownership ═══════════════════


@pytest.mark.asyncio
async def test_the_radar_price_rater_never_attaches_the_caydex_estimate(monkeypatch):
    """`get_valuation_snapshot*` attach the Pro/Max estimate on EVERY serve while
    DCF_ENABLED. The radar's rater reads the multiples snapshot only — the estimate is never
    computed or held for a radar read, whatever the plan."""
    monkeypatch.setattr(settings, "DCF_ENABLED", True)
    monkeypatch.setattr(vss, "_cache", {})
    monkeypatch.setattr(vss, "_inflight", {})
    monkeypatch.setattr(vss, "_degraded_by_key", {})
    svc = _valuation_service()
    monkeypatch.setattr(vss, "get_valuation_snapshot_service", lambda: svc)
    calls = {"attach": 0, "estimate": 0, "build": 0}
    real_attach = svc._attach_serve_time_estimate

    async def attach_spy(ticker, snapshot):
        calls["attach"] += 1
        return await real_attach(ticker, snapshot)

    async def estimate_spy(ticker):
        calls["estimate"] += 1
        return SimpleNamespace(status="ok"), False

    async def build(ticker):
        calls["build"] += 1
        return _healthy(), []

    monkeypatch.setattr(svc, "_attach_serve_time_estimate", attach_spy)
    monkeypatch.setattr(vss, "caydex_estimate_with_status", estimate_spy)
    monkeypatch.setattr(svc, "_compute_with_status", build)
    monkeypatch.setattr(svc, "_upsert_supabase_cache", lambda t, r: None)

    rate = pis.PortfolioInsightsService._quality_raters()["price"]
    got = await rate("AAPL")
    assert pis._rating_of(got) == 4 and calls["build"] == 1
    assert calls == {"attach": 0, "estimate": 0, "build": 1}
    assert getattr(got, "caydex_estimate", None) is None
    # A second read is a Tier-1 hit: still no estimate.
    await rate("AAPL")
    assert calls["attach"] == 0 and calls["estimate"] == 0

    # Anti-vacuity: the stock screen's getter on the same instance DOES attach it.
    shown, degraded = await svc.get_valuation_snapshot_with_status("AAPL")
    assert calls["attach"] == 1 and calls["estimate"] == 1 and degraded == []
    assert shown.caydex_estimate is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("degraded, expect", [([], 4), (["ratios"], 0)])
async def test_the_price_rater_reads_the_build_status(monkeypatch, degraded, expect):
    monkeypatch.setattr(vss, "_cache", {})
    monkeypatch.setattr(vss, "_inflight", {})
    monkeypatch.setattr(vss, "_degraded_by_key", {})
    svc = _valuation_service()
    monkeypatch.setattr(vss, "get_valuation_snapshot_service", lambda: svc)

    async def build(ticker):
        return _healthy(), list(degraded)

    monkeypatch.setattr(svc, "_compute_with_status", build)
    monkeypatch.setattr(svc, "_upsert_supabase_cache", lambda t, r: None)
    got = await pis.PortfolioInsightsService._quality_raters()["price"]("AAPL")
    assert pis._rating_of(got) == expect


@pytest.mark.asyncio
async def test_the_radar_ownership_rater_is_strict(monkeypatch):
    """Never `allow_stale`: a snapshot built from a stale-served holders row (up to 72 h old)
    must not be rated, and the holders read is the strict one."""
    from app.services import holders_service as hs

    asked: List[dict] = []
    outcome = {"status": []}

    class _Holders:
        async def get_holders_with_status(self, ticker, **kw):
            asked.append(kw)
            return HoldersResponse(symbol=ticker), list(outcome["status"])

    monkeypatch.setattr(hs, "get_holders_service", lambda: _Holders())
    monkeypatch.setattr(oss, "_cache", {})
    monkeypatch.setattr(oss, "_short_ttl", {})
    monkeypatch.setattr(oss, "_inflight", {})
    monkeypatch.setattr(oss, "_status_by_key", {})
    svc = object.__new__(oss.OwnershipSnapshotService)
    svc.supabase = _SnapshotTable()
    monkeypatch.setattr(oss, "get_ownership_snapshot_service", lambda: svc)
    monkeypatch.setattr(svc, "_upsert_supabase_cache", lambda t, r: None)
    # A stale-served value waiting under the stale key: never the radar's answer.
    oss._cache_set(oss._stale_key("NYAX"), SnapshotItemResponse(
        category="Insiders & Ownership", rating=5, metrics=[]), ttl=60)

    rate = pis.PortfolioInsightsService._quality_raters()["ownership"]
    got = await rate("NYAX")
    assert asked == [{}], f"the holders read must be strict: {asked}"
    assert pis._rating_of(got) == 2   # the default holders card, clean
    # A degraded holders build (an insider outage) is unrated.
    oss._cache.clear()
    outcome["status"] = ["Insider trading"]
    assert pis._rating_of(await rate("KO")) == 0


def test_the_seams_cover_every_radar_axis_and_the_ai_list_stays_three():
    raters = pis.PortfolioInsightsService._quality_raters()
    peekers = pis.PortfolioInsightsService._quality_peekers()
    radar = [k for k, _ in pis.RADAR_AXES]
    assert sorted(raters) == sorted(peekers) == sorted(radar)
    assert [k for k, _ in pis.QUALITY_DIMENSIONS] == ["health", "growth", "profitability"]
    assert {k for k, _ in pis.QUALITY_DIMENSIONS} < set(radar)


def test_an_unrated_radar_card_says_why_with_its_ticker(caplog):
    with caplog.at_level("INFO", logger="app.services.portfolio_insights_service"):
        pis._price_rated(_pe_only_thin_peers(), [], "THIN")
        pis._price_rated(_healthy(), ["ratios"], "DEG")
        pis._ownership_rated(_ownership_card(), ["Insider trading"], "OUT")
        pis._ownership_rated(_ownership_card(insider_unavailable=True), [], "DASH")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "1 of 5 multiples judged" in text and "ticker=THIN" in text
    assert "build status ['ratios'] — ticker=DEG" in text
    assert "ticker=OUT" in text
    dash = [r for r in caplog.records if "ticker=DASH" in r.getMessage()]
    assert dash and dash[0].levelname == "WARNING", "a clean status with no insider value is odd"
    # A card that is already unrated says nothing more (no log noise per tap).
    caplog.clear()
    with caplog.at_level("INFO", logger="app.services.portfolio_insights_service"):
        assert pis._rating_of(pis._price_rated(_bank_thin(), ["ratios"], "BANK")) == 0
    assert not caplog.records
