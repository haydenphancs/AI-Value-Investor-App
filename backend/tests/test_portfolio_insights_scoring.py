"""
Comprehensive tests for Portfolio Insights diversification scoring.

Model: each dimension earns POINTS out of a budget; the budgets sum to 100, so
the bars add up to the overall score (the additive "old way", but driven by a
weight-responsive normalized-HHI quality so nothing saturates). Geography is
excluded (US-only); there are no nudges and no letter grade.

Three layers:
  1. Pure helpers (HHI, normalized score, effective-N, cap buckets, zone bands).
  2. `score_holdings` — additive points, the score == sum of points invariant,
     the weight-responsiveness regression, allocations, edge cases.
  3. The per-portfolio data path with INLINE fakes for Supabase + FMP.

These are the v1 (evenness) pins. Since 2026-12-10 v2 (fixed-scale breadth + ETF
look-through) is the default; v1 stays the exact answer with
`PORTFOLIO_SCORING_V2_ENABLED` off, so every test here runs with the switch OFF (the
autouse fixture below). v2 is pinned by test_portfolio_breadth.py and
test_portfolio_lookthrough.py.

No live network / Supabase — fakes are injected inline per the suite rules.
"""

from __future__ import annotations

import logging
import math

import pytest

from app.schemas.tracking import PortfolioHoldingResponse
from app.services import portfolio_insights_service as svc
from app.services.portfolio_insights_service import (
    MIN_HOLDINGS,
    _cap_bucket,
    _zone,
    effective_holdings,
    hhi,
    normalized_hhi_score,
    score_holdings,
)
from _price_fakes import PriceFromFMPFake
from app.config import settings


@pytest.fixture(autouse=True)
def _scoring_v1(monkeypatch):
    """Every pin in this file is the v1 answer: run it with the v2 switch off."""
    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", False)


def _h(
    ticker: str,
    value: float,
    sector: str | None = "Technology",
    country: str = "US",
    market_cap: float | None = 300_000_000_000.0,
    asset_type: str = "Stock",
) -> PortfolioHoldingResponse:
    return PortfolioHoldingResponse(
        id=ticker,
        ticker=ticker,
        company_name=ticker,
        market_value=value,
        shares=None,
        sector=sector,
        asset_type=asset_type,
        country=country,
        market_cap=market_cap,
    )


# ════════════════════════════ 1. PURE HELPERS ════════════════════════════


def test_hhi_known_values():
    assert hhi([1.0]) == pytest.approx(1.0)
    assert hhi([0.5, 0.5]) == pytest.approx(0.5)
    assert hhi([0.25] * 4) == pytest.approx(0.25)


@pytest.mark.parametrize(
    "weights,expected",
    [
        ([0.5, 0.5], 2.0),
        ([0.25] * 4, 4.0),
        ([1.0], 1.0),
        ([0.9, 0.1], 1.0 / (0.81 + 0.01)),
    ],
)
def test_effective_holdings_is_inverse_hhi(weights, expected):
    assert effective_holdings(weights) == pytest.approx(expected)
    assert effective_holdings(weights) == pytest.approx(1.0 / hhi(weights))


def test_effective_holdings_zero_safe():
    assert effective_holdings([]) == 0.0
    assert effective_holdings([0.0, 0.0]) == 0.0


def test_normalized_hhi_score_bounds_and_anchors():
    assert normalized_hhi_score([1.0], 1) == 0.0
    assert normalized_hhi_score([], 0) == 0.0
    assert normalized_hhi_score([0.5, 0.5], 2) == pytest.approx(100.0)
    assert normalized_hhi_score([0.25] * 4, 4) == pytest.approx(100.0)
    assert normalized_hhi_score([1.0, 0.0], 2) == pytest.approx(0.0)


def test_normalized_hhi_score_monotonic_in_skew():
    s_equal = normalized_hhi_score([0.5, 0.5], 2)
    s_mild = normalized_hhi_score([0.7, 0.3], 2)
    s_hard = normalized_hhi_score([0.9, 0.1], 2)
    assert s_equal > s_mild > s_hard
    for s in (s_equal, s_mild, s_hard):
        assert 0.0 <= s <= 100.0


@pytest.mark.parametrize(
    "cap,bucket",
    [
        (300e9, "Mega Cap"),
        (200e9, "Mega Cap"),
        (199.9e9, "Large Cap"),
        (10e9, "Large Cap"),
        (9.9e9, "Mid Cap"),
        (2e9, "Mid Cap"),
        (1.99e9, "Small Cap"),
        (0, None),
        (-5, None),
        (None, None),
    ],
)
def test_cap_bucket_boundaries(cap, bucket):
    assert _cap_bucket(cap) == bucket


@pytest.mark.parametrize(
    "ratio,zone",
    [(100, "green"), (70, "green"), (69, "yellow"), (40, "yellow"),
     (39, "red"), (0, "red")],
)
def test_zone_bands(ratio, zone):
    assert _zone(ratio) == zone


# ════════════════════════════ 2. score_holdings ══════════════════════════


def test_returns_none_below_min_holdings():
    assert MIN_HOLDINGS == 2
    assert score_holdings([]) is None
    assert score_holdings([_h("ORCL", 1000)]) is None


def test_returns_none_when_total_value_nonpositive():
    assert score_holdings([_h("A", 0), _h("B", 0)]) is None


def test_score_equals_sum_of_points():
    """The defining property: each bar's points add up to the overall score."""
    res = score_holdings([
        _h("AAPL", 5000, "Technology", "US", 3e12),
        _h("JPM", 5000, "Financial Services", "US", 5e11),
        _h("PFE", 5000, "Healthcare", "US", 2e11),
    ])
    assert res is not None
    assert sum(s.points for s in res.sub_scores) == res.score
    assert 0 <= res.score <= 100


def test_max_points_sum_to_100_with_caps():
    res = score_holdings([_h("A", 5000, "Technology", "US", 4e11),
                          _h("B", 5000, "Healthcare", "US", 1e9)])
    assert res is not None
    assert {s.key for s in res.sub_scores} == {"position", "sector", "marketcap"}
    assert sum(s.max_points for s in res.sub_scores) == 100


def test_max_points_sum_to_100_without_caps():
    res = score_holdings([_h("A", 5000, "Technology", "US", None),
                          _h("B", 5000, "Healthcare", "US", None)])
    assert res is not None
    assert {s.key for s in res.sub_scores} == {"position", "sector"}
    assert sum(s.max_points for s in res.sub_scores) == 100
    assert "marketcap" not in {s.key for s in res.sub_scores}


def test_no_region_grade_or_nudge_fields():
    res = score_holdings([_h("A", 5000, "Technology"), _h("B", 5000, "Healthcare")])
    assert res is not None
    payload = res.model_dump()
    for removed in ("grade", "region_allocations", "nudges"):
        assert removed not in payload
    assert "region" not in {s.key for s in res.sub_scores}


def test_score_responds_to_weight_split():
    """The original bug: 20 vs 100 CRM shares produced the same number."""
    skewed = score_holdings([_h("ORCL", 12_000), _h("CRM", 3_000)])      # ~80/20
    balanced = score_holdings([_h("ORCL", 12_000), _h("CRM", 12_000)])   # 50/50
    assert skewed and balanced
    assert balanced.score > skewed.score
    pos_skew = next(s for s in skewed.sub_scores if s.key == "position")
    pos_bal = next(s for s in balanced.sub_scores if s.key == "position")
    assert pos_bal.points > pos_skew.points


def test_well_diversified_two_holdings_scores_high():
    res = score_holdings([
        _h("ORCL", 10_000, "Technology", "US", 4e11),    # Mega
        _h("NESN", 10_000, "Consumer Defensive", "US", 1e9),  # Small
    ])
    assert res is not None
    assert res.score >= 85
    assert res.zone == "green"


def test_concentrated_single_sector_scores_low():
    res = score_holdings([_h("ORCL", 12_000), _h("CRM", 3_000)])  # both Tech, US, mega
    assert res is not None
    assert res.score < 50


def test_real_sectors_not_collapsed_to_other():
    res = score_holdings([_h("ORCL", 10_000, "Technology"), _h("JNJ", 10_000, "Healthcare")])
    assert res is not None
    names = {a.name for a in res.sector_allocations}
    assert names == {"Technology", "Healthcare"}
    assert res.sector_count == 2


def test_missing_sector_becomes_other_bucket():
    res = score_holdings([_h("A", 10_000, sector=None), _h("B", 10_000, sector=None)])
    assert res is not None
    assert [a.name for a in res.sector_allocations] == ["Other"]


def test_allocations_sum_to_100():
    res = score_holdings([
        _h("ORCL", 6_000, "Technology", "US", 4e11),
        _h("JNJ", 3_000, "Healthcare", "US", 4e11),
        _h("NESN", 1_000, "Consumer Defensive", "US", 2e9),
    ])
    assert res is not None
    for allocs in (res.sector_allocations, res.marketcap_allocations):
        assert sum(a.percentage for a in allocs) == pytest.approx(100.0, abs=0.2)


def test_subscore_points_within_budget_and_zone_consistent():
    res = score_holdings([
        _h("ORCL", 6_000, "Technology", "US", 4e11),
        _h("JNJ", 4_000, "Healthcare", "US", 4e11),
    ])
    assert res is not None
    for s in res.sub_scores:
        assert 0 <= s.points <= s.max_points
        ratio = round(s.points / s.max_points * 100) if s.max_points else 0
        assert s.zone == _zone(ratio)


def test_effective_holdings_reported_rounded():
    res = score_holdings([_h("A", 7_000, "Technology", "US", 4e11),
                          _h("B", 3_000, "Healthcare", "US", 4e11)])
    assert res is not None
    assert res.effective_holdings == pytest.approx(round(1.0 / hhi([0.7, 0.3]), 1))


# ════════════════════════ 3. DATA PATH (inline fakes) ════════════════════


class _FakeResult:
    def __init__(self, data):
        self.data = data


class _FakeTable:
    def __init__(self, store, name):
        self.store = store
        self.name = name

    def select(self, *a, **k):
        return self

    def eq(self, *a, **k):
        return self

    def in_(self, *a, **k):
        return self

    def order(self, *a, **k):
        return self

    def limit(self, *a, **k):
        return self

    def update(self, vals):
        if self.store.raise_on_update:
            raise RuntimeError("column does not exist (simulated pre-migration)")
        self.store.updates.append((self.name, dict(vals)))
        return self

    def execute(self):
        return _FakeResult(list(self.store.data.get(self.name, [])))


class _FakeSupabase:
    def __init__(self, data, raise_on_update=False):
        self.data = data
        self.updates = []
        self.raise_on_update = raise_on_update

    def table(self, name):
        return _FakeTable(self, name)


class _FakeFMP:
    def __init__(self, profiles=None, prices=None):
        self._profiles = profiles or []
        self._prices = prices or {}

    async def get_company_profiles_batch(self, tickers):
        want = {t.upper() for t in tickers}
        return [p for p in self._profiles if str(p.get("symbol", "")).upper() in want]

    async def get_stock_price_quote(self, ticker):
        price = self._prices.get(ticker.upper())
        return {"price": price} if price is not None else {}

    async def get_batch_quotes_bulk(self, symbols):
        """Mirrors the real client: ONE call, one row per resolvable symbol.

        `_fetch_prices` moved off a per-ticker fan-out (an unbounded `asyncio.gather`
        with no semaphore) onto `/stable/batch-quote`. A symbol with no price is simply
        ABSENT from the response rather than returning an empty dict — the caller then
        falls back to the stored `market_value`, which is what keeps ZZZ excluded here.
        """
        out = []
        for sym in symbols:
            price = self._prices.get(str(sym).upper())
            if price is not None:
                out.append({"symbol": str(sym).upper(), "price": price})
        return out


async def _cache_miss(ticker):
    return None


def _every_axis(default, **by_key):
    """A rater / peeker map over EVERY radar axis (`svc.RADAR_AXES`): ``default`` for each
    axis not named. The fan-out asks every axis, so a 3-key fake would KeyError."""
    unknown = set(by_key) - {k for k, _ in svc.RADAR_AXES}
    assert not unknown, f"not a radar axis: {unknown}"
    return {k: by_key.get(k, default) for k, _ in svc.RADAR_AXES}


_ALL_MISS_PEEKERS = _every_axis(_cache_miss)


def _install_fakes(monkeypatch, supabase, fmp):
    # The "FMP has nothing more" memo is process-wide; start each test empty.
    monkeypatch.setattr(svc, "_profile_checked", {})
    # The quality mix's cache reads miss by default (the real ones read the snapshot
    # services' Supabase tier); a test that needs a warm cache installs its own.
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_peekers",
                        staticmethod(lambda: _ALL_MISS_PEEKERS))
    monkeypatch.setattr(svc, "get_supabase", lambda: supabase)
    monkeypatch.setattr(svc, "get_fmp_client", lambda: fmp)
    monkeypatch.setattr(svc, "price_source",
                        lambda owner=None: PriceFromFMPFake(fmp))
    # v2 look-through reads funds through this seam; a fund read must never reach the
    # real ETF service (Supabase + FMP) from a test.
    async def _no_fund(symbol):
        return {"symbol": symbol, "available": False}

    monkeypatch.setattr(svc.PortfolioInsightsService, "_fund_composition_source",
                        staticmethod(lambda: _no_fund))


@pytest.mark.asyncio
async def test_get_portfolio_holdings_join_and_enrichment(monkeypatch):
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "ORCL", "shares": 100, "market_value": None},
            {"ticker": "CRM", "shares": None, "market_value": 3000},
            {"ticker": "ZZZ", "shares": None, "market_value": None},  # not a holding
        ],
        "watchlist_items": [
            {"ticker": "ORCL", "user_id": "u1", "company_name": "Oracle",
             "sector": "Technology", "market_cap": 4e11, "country": "US",
             "asset_type": "Stock", "industry": "Software", "beta": 1.0},
            {"ticker": "CRM", "user_id": "u1", "company_name": "Salesforce",
             "sector": None, "market_cap": None, "country": "US",
             "asset_type": "Stock"},
        ],
    })
    fmp = _FakeFMP(
        profiles=[{"symbol": "CRM", "sector": "Technology", "marketCap": 2.5e11,
                   "country": "US", "industry": "Software", "beta": 1.2}],
        prices={"ORCL": 120.0},
    )
    _install_fakes(monkeypatch, supabase, fmp)

    holdings = await svc.PortfolioInsightsService().get_portfolio_holdings("u1", "p1")

    assert [h.ticker for h in holdings] == ["ORCL", "CRM"]  # ZZZ excluded; value desc
    orcl, crm = holdings
    assert orcl.market_value == pytest.approx(12_000)   # live: 100 * 120
    assert crm.market_value == pytest.approx(3_000)     # stored
    assert crm.sector == "Technology"                   # enriched
    assert crm.market_cap == pytest.approx(2.5e11)
    assert any(name == "watchlist_items" for name, _ in supabase.updates)


@pytest.mark.asyncio
async def test_get_portfolio_holdings_empty_when_no_holdings(monkeypatch):
    supabase = _FakeSupabase({
        "portfolio_items": [{"ticker": "ORCL", "shares": None, "market_value": None}],
        "watchlist_items": [],
    })
    _install_fakes(monkeypatch, supabase, _FakeFMP())
    holdings = await svc.PortfolioInsightsService().get_portfolio_holdings("u1", "p1")
    assert holdings == []


@pytest.mark.asyncio
async def test_enrichment_writeback_failure_degrades(monkeypatch):
    """Pre-migration safety: if writing the new columns raises, scoring still
    proceeds from whatever metadata is present (best-effort enrichment)."""
    supabase = _FakeSupabase(
        {
            "portfolio_items": [
                {"ticker": "ORCL", "shares": None, "market_value": 6000},
                {"ticker": "JNJ", "shares": None, "market_value": 4000},
            ],
            "watchlist_items": [
                {"ticker": "ORCL", "user_id": "u1", "sector": None,
                 "market_cap": None, "country": "US", "asset_type": "Stock"},
                {"ticker": "JNJ", "user_id": "u1", "sector": None,
                 "market_cap": None, "country": "US", "asset_type": "Stock"},
            ],
        },
        raise_on_update=True,
    )
    fmp = _FakeFMP(profiles=[
        {"symbol": "ORCL", "sector": "Technology", "marketCap": 4e11},
        {"symbol": "JNJ", "sector": "Healthcare", "marketCap": 4e11},
    ])
    _install_fakes(monkeypatch, supabase, fmp)

    holdings = await svc.PortfolioInsightsService().get_portfolio_holdings("u1", "p1")
    assert len(holdings) == 2
    assert {h.sector for h in holdings} == {"Technology", "Healthcare"}


@pytest.mark.asyncio
async def test_compute_insights_for_portfolio_end_to_end(monkeypatch):
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "ORCL", "shares": None, "market_value": 5000},
            {"ticker": "JNJ", "shares": None, "market_value": 5000},
        ],
        "watchlist_items": [
            {"ticker": "ORCL", "user_id": "u1", "sector": "Technology",
             "market_cap": 4e11, "country": "US", "asset_type": "Stock"},
            {"ticker": "JNJ", "user_id": "u1", "sector": "Healthcare",
             "market_cap": 4e11, "country": "US", "asset_type": "Stock"},
        ],
    })
    _install_fakes(monkeypatch, supabase, _FakeFMP())
    res = await svc.PortfolioInsightsService().compute_insights_for_portfolio("u1", "p1")
    assert res is not None
    assert res.holdings_count == 2
    assert sum(s.points for s in res.sub_scores) == res.score
    assert {a.name for a in res.sector_allocations} == {"Technology", "Healthcare"}
    assert not math.isnan(res.effective_holdings)


@pytest.mark.asyncio
async def test_compute_insights_for_portfolio_none_below_min(monkeypatch):
    supabase = _FakeSupabase({
        "portfolio_items": [{"ticker": "ORCL", "shares": None, "market_value": 5000}],
        "watchlist_items": [
            {"ticker": "ORCL", "user_id": "u1", "sector": "Technology",
             "market_cap": 4e11, "country": "US", "asset_type": "Stock"},
        ],
    })
    _install_fakes(monkeypatch, supabase, _FakeFMP())
    res = await svc.PortfolioInsightsService().compute_insights_for_portfolio("u1", "p1")
    assert res is None


# ═══════════ 4. Zero-value holdings + market-cap gate (regressions) ═══════


def test_zero_value_holding_excluded_from_scoring():
    """A phantom market_value==0 holding (failed price refresh / shares==0) must
    not inflate n or deflate the normalized-HHI denominators."""
    with_phantom = score_holdings([
        _h("A", 0, "Technology", "US", None),
        _h("B", 5000, "Healthcare", "US", None),
        _h("C", 5000, "Energy", "US", None),
    ])
    without = score_holdings([
        _h("B", 5000, "Healthcare", "US", None),
        _h("C", 5000, "Energy", "US", None),
    ])
    assert with_phantom is not None and without is not None
    assert with_phantom.score == without.score
    assert with_phantom.holdings_count == 2            # phantom not counted
    assert with_phantom.effective_holdings == without.effective_holdings


def test_single_funded_holding_returns_none():
    # One real position + one zero-value phantom → below MIN once filtered.
    assert score_holdings([_h("A", 5000), _h("B", 0)]) is None


def test_single_cap_bucket_folds_to_position_sector():
    """An all-mega, multi-sector, equal-weight book is a single cap bucket, which
    is NOT a measurable size-mix signal — its budget folds into position/sector
    rather than scoring 0 and capping the total at 80."""
    res = score_holdings([
        _h("AAPL", 5000, "Technology", "US", 3e12),          # Mega
        _h("JPM", 5000, "Financial Services", "US", 5e11),   # Mega
        _h("PFE", 5000, "Healthcare", "US", 2e11),           # Mega
    ])
    assert res is not None
    assert {s.key for s in res.sub_scores} == {"position", "sector"}
    assert sum(s.max_points for s in res.sub_scores) == 100
    assert res.score == 100                                # not capped at 80


def test_market_cap_gate_is_monotonic():
    """Learning one holding's cap must never LOWER the score (adding
    information can't make a portfolio look less diversified)."""
    no_caps = score_holdings([
        _h("A", 5000, "Technology", "US", None),
        _h("B", 5000, "Healthcare", "US", None),
        _h("C", 5000, "Energy", "US", None),
    ])
    one_cap = score_holdings([
        _h("A", 5000, "Technology", "US", 3e12),
        _h("B", 5000, "Healthcare", "US", None),
        _h("C", 5000, "Energy", "US", None),
    ])
    assert no_caps is not None and one_cap is not None
    assert one_cap.score >= no_caps.score


def test_market_cap_scored_when_two_buckets_and_half_priced():
    """The size dimension still appears when it IS a real signal: ≥2 buckets and
    ≥half the book priced."""
    res = score_holdings([
        _h("MEGA", 5000, "Technology", "US", 3e12),   # Mega
        _h("SMALL", 5000, "Healthcare", "US", 1e9),   # Small
    ])
    assert res is not None
    assert {s.key for s in res.sub_scores} == {"position", "sector", "marketcap"}
    assert sum(s.max_points for s in res.sub_scores) == 100


# ═══════════ 5. PLACEHOLDER SECTORS + THE CRYPTO BUCKET (TestFlight 1.0 (8)) ═══════════
#
# The card showed "Technology 100% / N/A 0% / Industrials 0% / Other 0%" to a user holding
# crypto: the string "N/A" (persisted by the feed backfill from a formatted profile) passed
# the old `if h.sector` test and became a bucket of its own, and a coin — sector NULL,
# market cap NULL after migration 160 — fell into "Other" and "Unknown". Both fixed in
# `_sector_bucket` / `_size_bucket`; the iOS offline mirror (`DiversificationCalculator`)
# applies the same rules and is pinned by `test_ios_diversification_guards.py`.

from app.services._classification_common import PLACEHOLDER_TEXT, is_placeholder_text  # noqa: E402
from app.services.portfolio_insights_service import (  # noqa: E402
    CRYPTO_BUCKET, OTHER_SECTOR, UNKNOWN_CAP, _is_crypto, _sector_bucket, _size_bucket,
)


def _names(allocs):
    return [a.name for a in allocs]


@pytest.mark.parametrize("placeholder", ["N/A", "n/a", " N/A ", "-", "None", "", "null", "nan", "NA", "\u2014"])
def test_a_placeholder_sector_folds_into_other_not_its_own_bucket(placeholder):
    """The over-count the skeptic found: a placeholder row AND a NULL row used to be TWO
    buckets ("N/A" + "Other"), so `sector_count` and the sector HHI's n were one too many."""
    res = score_holdings([_h("A", 5000, sector=placeholder), _h("B", 5000, sector=None)])
    assert _names(res.sector_allocations) == [OTHER_SECTOR]
    assert res.sector_allocations[0].percentage == pytest.approx(100.0)
    assert res.sector_count == 1
    assert not any(is_placeholder_text(a.name) for a in res.sector_allocations)


def test_a_placeholder_sector_still_counts_as_a_holding():
    """Folding is a relabel, never a drop: the money is still in the book."""
    res = score_holdings([_h("A", 6000, sector="N/A"), _h("B", 4000, sector="Technology")])
    assert res.holdings_count == 2
    assert dict((a.name, a.percentage) for a in res.sector_allocations) == {OTHER_SECTOR: 60.0, "Technology": 40.0}


def test_crypto_holding_gets_the_crypto_bucket_in_both_donuts():
    res = score_holdings([
        _h("NVDA", 6000, "Technology", market_cap=4e12),
        _h("DOGEUSD", 4000, sector=None, market_cap=None, asset_type="crypto"),
    ])
    assert set(_names(res.sector_allocations)) == {"Technology", CRYPTO_BUCKET}
    assert set(_names(res.marketcap_allocations)) == {"Mega Cap", CRYPTO_BUCKET}
    assert OTHER_SECTOR not in _names(res.sector_allocations)
    assert UNKNOWN_CAP not in _names(res.marketcap_allocations)
    sector = next(s for s in res.sub_scores if s.key == "sector")
    assert sector.points > 0, "a coin beside one sector is a second bucket — Sector Spread must move"
    # One equity cap bucket → the market-cap gate is closed → 50/50 budgets.
    assert [s.max_points for s in res.sub_scores] == [50, 50]


def test_a_pair_form_ticker_without_a_stored_class_is_crypto():
    """A pre-eaccf8e6 row: ('ETHUSD', 'Stock'). The USD-suffix rule still says coin."""
    res = score_holdings([_h("ETHUSD", 5000, sector=None, market_cap=None, asset_type="Stock"),
                          _h("AAPL", 5000)])
    assert CRYPTO_BUCKET in _names(res.sector_allocations)


def test_an_fx_pair_is_not_a_coin():
    """`resolve_asset_class` calls any long *USD symbol crypto; the same FX exclusion
    `uses_coingecko_price` carries keeps EURUSD out of the Crypto slice."""
    res = score_holdings([_h("EURUSD", 5000, sector=None, market_cap=None, asset_type="Stock"),
                          _h("AAPL", 5000)])
    assert CRYPTO_BUCKET not in _names(res.sector_allocations)
    assert _names(res.sector_allocations) == ["Technology", OTHER_SECTOR] or set(_names(res.sector_allocations)) == {"Technology", OTHER_SECTOR}
    assert UNKNOWN_CAP in _names(res.marketcap_allocations)


def test_a_bare_coin_ticker_stays_an_equity():
    """BTC with a stored 'Stock' is the Grayscale Bitcoin Mini Trust ETF (migration 160:
    bare = the listed security) — never the coin's bucket."""
    res = score_holdings([_h("BTC", 5000, "Financial Services", market_cap=5e9, asset_type="Stock"),
                          _h("AAPL", 5000)])
    assert CRYPTO_BUCKET not in _names(res.sector_allocations)
    assert "Financial Services" in _names(res.sector_allocations)
    assert "Mid Cap" in _names(res.marketcap_allocations)


def test_crypto_never_enters_market_cap_scoring():
    """Even with a cap stored, a coin is not part of the equity size mix: the Market-Cap
    Mix points are identical whether the coin's cap is set or None."""
    equities = [_h("NVDA", 4000, market_cap=4e12), _h("CAT", 3000, "Industrials", market_cap=1.5e11)]
    with_cap = score_holdings(equities + [_h("BTCUSD", 3000, sector=None, market_cap=1.5e12, asset_type="crypto")])
    no_cap = score_holdings(equities + [_h("BTCUSD", 3000, sector=None, market_cap=None, asset_type="crypto")])
    cap_points = lambda r: next(s.points for s in r.sub_scores if s.key == "marketcap")
    assert cap_points(with_cap) == cap_points(no_cap)
    assert "Mega Cap" in _names(with_cap.marketcap_allocations)
    assert CRYPTO_BUCKET in _names(with_cap.marketcap_allocations)


def test_a_crypto_majority_book_folds_the_cap_budget():
    """Coins carry no equity cap, so with 60 % crypto the priced equity weight is under
    half the book → the gate closes and the 20 pts fold into position/sector."""
    res = score_holdings([
        _h("BTCUSD", 6000, sector=None, market_cap=None, asset_type="crypto"),
        _h("NVDA", 2500, market_cap=4e12),
        _h("CAT", 1500, "Industrials", market_cap=1.5e11),
    ])
    assert [s.max_points for s in res.sub_scores] == [50, 50]


@pytest.mark.parametrize("ticker, asset_type, expected", [
    ("DOGEUSD", "crypto", True),
    ("DOGEUSD", "Stock", True),     # suffix rule
    ("DOGE", "crypto", True),       # trusted stored class
    ("DOGE", "Stock", False),       # bare + declared security
    ("BTC", None, False),           # bare = the listed security
    ("EURUSD", None, False),        # FX
    ("AAPL", None, False),
])
def test_is_crypto_table(ticker, asset_type, expected):
    assert _is_crypto(_h(ticker, 1.0, asset_type=asset_type or "Stock")) is expected


def test_the_unknown_cap_label_is_not_a_placeholder():
    """`UNKNOWN_CAP` is a label the service EMITS; `PLACEHOLDER_TEXT` is what it reads.
    If 'unknown' ever joins the sentinel set, the parity test forbidding placeholder
    labels would go red on every capless equity."""
    assert UNKNOWN_CAP.lower() not in PLACEHOLDER_TEXT
    assert _size_bucket(_h("AAPL", 1.0, market_cap=None)) == UNKNOWN_CAP
    assert _sector_bucket(_h("AAPL", 1.0, sector="  Technology ")) == "Technology"


@pytest.mark.asyncio
async def test_get_portfolio_holdings_prices_a_pair_form_coin_and_never_asks_fmp_for_its_profile(monkeypatch):
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "DOGEUSD", "shares": 100, "market_value": None},
            {"ticker": "NVDA", "shares": None, "market_value": 8000},
        ],
        "watchlist_items": [
            {"ticker": "DOGEUSD", "user_id": "u1", "company_name": "Dogecoin",
             "sector": None, "market_cap": None, "country": "US", "asset_type": "crypto"},
            {"ticker": "NVDA", "user_id": "u1", "company_name": "NVIDIA",
             "sector": "Technology", "market_cap": 4e12, "country": "US", "asset_type": "stock"},
        ],
    })
    asked = []

    class _FMP(_FakeFMP):
        async def get_company_profiles_batch(self, tickers):
            asked.extend(tickers)
            return await super().get_company_profiles_batch(tickers)

    fmp = _FMP(profiles=[], prices={"DOGEUSD": 0.2})
    _install_fakes(monkeypatch, supabase, fmp)

    holdings = await svc.PortfolioInsightsService().get_portfolio_holdings("u1", "p1")
    doge = next(h for h in holdings if h.ticker == "DOGEUSD")
    assert doge.market_value == pytest.approx(20.0)      # 100 × 0.2 — priced, not stored 0
    assert doge.asset_type == "crypto"
    assert "DOGEUSD" not in asked, "a coin has no FMP profile — the call is outside the Order Form"

    res = score_holdings(holdings)
    assert CRYPTO_BUCKET in _names(res.sector_allocations)
    assert CRYPTO_BUCKET in _names(res.marketcap_allocations)
    assert res.holdings_count == 2


@pytest.mark.asyncio
async def test_enrich_missing_never_writes_placeholder_strings(monkeypatch):
    """FMP has served "N/A" as a string; the write-back used to store it raw, and because
    both healers test falsiness the row could never be re-healed."""
    supabase = _FakeSupabase({
        "portfolio_items": [{"ticker": "SPY", "shares": None, "market_value": 5000},
                            {"ticker": "NVDA", "shares": None, "market_value": 5000}],
        "watchlist_items": [
            {"ticker": "SPY", "user_id": "u1", "company_name": "SPDR", "sector": None,
             "industry": None, "market_cap": None, "country": None, "asset_type": "etf"},
            {"ticker": "NVDA", "user_id": "u1", "company_name": "NVIDIA", "sector": "Technology",
             "market_cap": 4e12, "country": "US", "asset_type": "stock"},
        ],
    })
    fmp = _FakeFMP(profiles=[{"symbol": "SPY", "sector": "N/A", "industry": "N/A",
                              "country": "N/A", "marketCap": 5e11}])
    _install_fakes(monkeypatch, supabase, fmp)

    holdings = await svc.PortfolioInsightsService().get_portfolio_holdings("u1", "p1")
    spy = next(h for h in holdings if h.ticker == "SPY")
    assert spy.sector is None, "the placeholder must not be adopted in memory either"
    assert spy.market_cap == pytest.approx(5e11)
    writes = [vals for name, vals in supabase.updates if name == "watchlist_items"]
    assert writes == [{"market_cap": 5e11}], writes

    res = score_holdings(holdings)
    assert not any(is_placeholder_text(a.name) for a in res.sector_allocations)
    assert OTHER_SECTOR in _names(res.sector_allocations)


@pytest.mark.asyncio
async def test_enrich_missing_keeps_a_namibian_country_code(monkeypatch):
    supabase = _FakeSupabase({
        "portfolio_items": [{"ticker": "PDL", "shares": None, "market_value": 5000},
                            {"ticker": "NVDA", "shares": None, "market_value": 5000}],
        "watchlist_items": [
            {"ticker": "PDL", "user_id": "u1", "company_name": "Paladin", "sector": None,
             "industry": None, "market_cap": None, "country": None, "asset_type": "stock"},
            {"ticker": "NVDA", "user_id": "u1", "company_name": "NVIDIA", "sector": "Technology",
             "market_cap": 4e12, "country": "US", "asset_type": "stock"},
        ],
    })
    fmp = _FakeFMP(profiles=[{"symbol": "PDL", "sector": "Energy", "industry": "Uranium",
                              "country": "NA", "marketCap": 2e9}])
    _install_fakes(monkeypatch, supabase, fmp)
    holdings = await svc.PortfolioInsightsService().get_portfolio_holdings("u1", "p1")
    pdl = next(h for h in holdings if h.ticker == "PDL")
    assert pdl.sector == "Energy" and pdl.country == "NA"
    writes = [vals for name, vals in supabase.updates if name == "watchlist_items"]
    assert writes == [{"sector": "Energy", "industry": "Uranium", "country": "NA", "market_cap": 2e9}], writes



# ════════════════ 4. 2026-12: statuses, outage, concentration, detail ═══════════════
#
# Hardening for the batch-1 additions: every ticker's status, the quote-outage refusal
# (never `200 null`, which iOS shows as "enter shares"), concentration + the per-bar
# detail lines (facts only, never advice), one rounding rule with iOS, the profile memo,
# and the on-demand quality mix ("not rated" on any failure, never "soft").

import asyncio as _asyncio  # noqa: E402

from app.services.portfolio_insights_service import (  # noqa: E402
    PortfolioPricingUnavailableError,
    QUALITY_MAX_HOLDINGS,
    _pct_text,
    _round_half_up,
)

_ADVICE_WORDS = ("should", "consider", "add ", "reduce", "buy", "sell", "rebalance", "trim",
                 "recommend", "too much", "too little", "overweight", "underweight")


class _OutageFMP(_FakeFMP):
    async def get_batch_quotes_bulk(self, symbols):
        raise RuntimeError("batch-quote 503 (simulated outage)")


def _meta(ticker, sector="Technology", mc=4e11, asset_type="Stock", industry=None):
    return {"ticker": ticker, "user_id": "u1", "company_name": ticker, "sector": sector,
            "market_cap": mc, "country": "US", "asset_type": asset_type, "industry": industry}


@pytest.mark.asyncio
async def test_quote_outage_with_share_rows_raises_typed_never_null(monkeypatch):
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "ORCL", "shares": 10, "market_value": None},
            {"ticker": "JNJ", "shares": None, "market_value": 4000},
            {"ticker": "KO", "shares": 5, "market_value": None},
        ],
        "watchlist_items": [_meta("ORCL"), _meta("JNJ", "Healthcare"), _meta("KO", "Consumer Defensive")],
    })
    _install_fakes(monkeypatch, supabase, _OutageFMP())
    with pytest.raises(PortfolioPricingUnavailableError) as exc:
        await svc.PortfolioInsightsService().compute_insights_for_portfolio("u1", "p1")
    assert sorted(exc.value.unpriced) == ["KO", "ORCL"]
    assert exc.value.portfolio_id == "p1"

    from app.api.error_response import ErrorCode, classify_exception
    assert classify_exception(exc.value) == (ErrorCode.FMP_UNAVAILABLE, 502)


@pytest.mark.asyncio
async def test_quote_outage_with_only_amount_rows_still_scores(monkeypatch):
    """No share row → no quote is needed → an outage changes nothing."""
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "ORCL", "shares": None, "market_value": 6000},
            {"ticker": "JNJ", "shares": None, "market_value": 4000},
        ],
        "watchlist_items": [_meta("ORCL"), _meta("JNJ", "Healthcare")],
    })
    _install_fakes(monkeypatch, supabase, _OutageFMP())
    res = await svc.PortfolioInsightsService().compute_insights_for_portfolio("u1", "p1")
    assert res is not None and res.holdings_count == 2


@pytest.mark.asyncio
async def test_unquoted_symbol_is_named_unpriced_and_the_rest_still_score(monkeypatch):
    """Not an outage: one symbol simply has no quote (an index entered as shares)."""
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "ORCL", "shares": 10, "market_value": None},
            {"ticker": "JNJ", "shares": None, "market_value": 3000},
            {"ticker": "^GSPC", "shares": 2, "market_value": None},
            {"ticker": "KO", "shares": 0, "market_value": None},
            {"ticker": "PEP", "shares": None, "market_value": None},
        ],
        "watchlist_items": [_meta("ORCL"), _meta("JNJ", "Healthcare"),
                            _meta("^GSPC", None, None, "index"), _meta("KO"), _meta("PEP")],
    })
    _install_fakes(monkeypatch, supabase, _FakeFMP(prices={"ORCL": 100.0}))
    res = await svc.PortfolioInsightsService().compute_insights_for_portfolio("u1", "p1")
    assert res is not None and res.holdings_count == 2
    by = {r.ticker: r for r in res.holdings}
    assert by["ORCL"].status == "scored" and by["JNJ"].status == "scored"
    assert by["^GSPC"].status == "unpriced"
    assert by["KO"].status == "zero"
    assert by["PEP"].status == "not_entered"
    # Every portfolio ticker is listed exactly once; scored first, largest first.
    # ORCL = 10 x $100 = $1,000 < JNJ $3,000.
    assert [r.ticker for r in res.holdings][:2] == ["JNJ", "ORCL"]
    assert len(res.holdings) == 5
    assert sum(r.weight for r in res.holdings if r.status == "scored") == pytest.approx(100, abs=0.2)
    assert all(r.weight is None for r in res.holdings if r.status != "scored")
    assert res.computed_at and res.computed_at.endswith("+00:00")


@pytest.mark.asyncio
async def test_duplicate_and_blank_ticker_rows_never_double_count_a_status(monkeypatch):
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "ORCL", "shares": None, "market_value": 5000},
            {"ticker": "ORCL", "shares": None, "market_value": None},
            {"ticker": "", "shares": None, "market_value": 100},
            {"ticker": "JNJ", "shares": None, "market_value": 5000},
        ],
        "watchlist_items": [_meta("ORCL"), _meta("JNJ", "Healthcare")],
    })
    _install_fakes(monkeypatch, supabase, _FakeFMP())
    res = await svc.PortfolioInsightsService().compute_insights_for_portfolio("u1", "p1")
    tickers = [r.ticker for r in res.holdings]
    assert sorted(tickers) == ["JNJ", "ORCL"]


def test_concentration_top_n_and_industries():
    hs = [
        _h("NVDA", 4000, "Technology"), _h("AMD", 2000, "Technology"),
        _h("MSFT", 1500, "Technology"), _h("JPM", 1000, "Financial Services"),
        _h("KO", 900, "Consumer Defensive"), _h("XOM", 600, "Energy"),
    ]
    hs[0].industry = "Semiconductors"
    hs[1].industry = "Semiconductors"
    hs[2].industry = "Software - Infrastructure"
    c = score_holdings(hs).concentration
    assert c.largest_ticker == "NVDA" and c.largest_pct == pytest.approx(40.0)
    assert c.top3_pct == pytest.approx(75.0)
    assert c.top5_pct == pytest.approx(94.0)
    assert c.top_sector == "Technology" and c.top_sector_pct == pytest.approx(75.0)
    assert [a.name for a in c.top_sector_industries] == ["Semiconductors", "Software - Infrastructure"]
    assert sum(a.percentage for a in c.top_sector_industries) == pytest.approx(75.0, abs=0.2)


def test_concentration_no_industry_row_for_crypto_other_or_unknown_industries():
    crypto_top = score_holdings([
        _h("BTCUSD", 9000, None, market_cap=None, asset_type="crypto"),
        _h("AAPL", 1000),
    ]).concentration
    assert crypto_top.top_sector == "Crypto" and crypto_top.top_sector_industries == []
    no_industry = score_holdings([_h("AAPL", 6000), _h("MSFT", 4000)]).concentration
    assert no_industry.top_sector_industries == []


def test_concentration_ties_are_stable_by_ticker():
    c = score_holdings([_h("ZZZ", 5000), _h("AAA", 5000)]).concentration
    assert c.largest_ticker == "AAA"


@pytest.mark.parametrize("book", [
    [("NVDA", 9970, "Technology"), ("BTCUSD", 30, None)],
    [("A", 5000, "Technology"), ("B", 5000, "Healthcare")],
    [("A", 5000, None), ("B", 5000, None)],
    [("A", 1, "Technology"), ("B", 1_000_000, "Energy"), ("C", 3, "Utilities")],
])
def test_detail_lines_are_facts_never_advice(book):
    hs = [_h(t, v, s, market_cap=(None if t.endswith("USD") else 3e11),
             asset_type=("crypto" if t.endswith("USD") else "Stock")) for t, v, s in book]
    res = score_holdings(hs)
    assert res is not None
    for sub in res.sub_scores:
        assert sub.detail, sub.key
        low = sub.detail.lower()
        assert not any(w in low for w in _ADVICE_WORDS), sub.detail
        assert "100%" not in sub.detail or len(book) == 1
        assert " 0%" not in sub.detail


def test_detail_one_sector_and_unknown_sector_wording():
    one = score_holdings([_h("A", 5000), _h("B", 5000)])
    sector = next(s for s in one.sub_scores if s.key == "sector")
    assert sector.detail == "All of the value is in Technology"
    unknown = score_holdings([_h("A", 5000, None), _h("B", 5000, None)])
    sector = next(s for s in unknown.sub_scores if s.key == "sector")
    assert sector.detail == "No sector is known for these holdings"


def test_pct_text_never_overstates():
    assert _pct_text(1.0, is_whole=True) == "100%"
    assert _pct_text(0.997, is_whole=False) == ">99%"
    assert _pct_text(0.003, is_whole=False) == "<1%"
    assert _pct_text(0.0, is_whole=False) == "0%"
    assert _pct_text(0.125, is_whole=False) == "13%"   # half-up, not to-even
    # Review round 2: rounded from the 1-decimal percent the app receives (40.5), not the
    # raw 40.46 — or the reason line read "40%" above a legend reading "41%".
    assert _pct_text(0.4046, is_whole=False) == "41%"
    assert _pct_text(0.4044, is_whole=False) == "40%"
    assert _pct_text(0.9949, is_whole=False) == ">99%"    # sent as 99.5: legend ">99%" too
    assert _pct_text(0.00004, is_whole=False) == "<1%"    # sent as 0.0, still a listed sliver
    assert _pct_text(0.0049, is_whole=False) == "1%"      # sent as 0.5, read as "1%"
    assert _pct_text(0.0044, is_whole=False) == "<1%"     # sent as 0.4
    # Review round 3: wholeness is STRUCTURE (one slice), as in the app — never an epsilon.
    assert _pct_text(1.0 - 1e-10, is_whole=False) == ">99%"
    assert _pct_text(1.0, is_whole=False) == ">99%"
    assert _pct_text(0.9999999999999998, is_whole=True) == "100%"


def test_a_sliver_beside_the_whole_book_never_makes_the_reason_line_read_100():
    """NVDA $100k + a coin worth $0.00005: the app lists two slices and prints ">99%"; the
    server's epsilon used to swallow the sliver and print "100%" on the same card."""
    r = score_holdings([_h("NVDA", 100_000, "Technology", market_cap=3e12),
                        _h("DOGEUSD", 0.00005, None, market_cap=None, asset_type="crypto")])
    details = {s.key: s.detail for s in r.sub_scores}
    assert details["position"].startswith("Largest: NVDA >99%"), details["position"]
    assert "holds >99% of value · 2" in details["sector"], details["sector"]
    assert "100%" not in " ".join(d for d in details.values() if d)


def test_round_half_up_matches_ios_and_the_1_3_6_book_scores_41():
    """Python's round(40.5) is 40 (to even); Swift's .rounded() is 41. One rule now."""
    assert _round_half_up(40.5) == 41
    assert _round_half_up(0.5) == 1
    assert _round_half_up(2.4999) == 2
    res = score_holdings([_h("A", 1000), _h("B", 3000), _h("C", 6000)])
    assert res.score == 41
    assert sum(s.points for s in res.sub_scores) == res.score


# ── The "FMP has nothing more" profile memo ──

class _CountingFMP(_FakeFMP):
    def __init__(self, profiles=None, prices=None):
        super().__init__(profiles, prices)
        self.asked = []

    async def get_company_profiles_batch(self, tickers):
        self.asked.append(sorted(tickers))
        return await super().get_company_profiles_batch(tickers)


@pytest.mark.asyncio
async def test_profile_memo_stops_reasking_for_an_etf_with_no_sector(monkeypatch):
    fmp = _CountingFMP(profiles=[{"symbol": "SPY", "sector": "", "marketCap": 5e11}])
    supabase = _FakeSupabase({})
    _install_fakes(monkeypatch, supabase, fmp)
    s = svc.PortfolioInsightsService()
    await s._enrich_missing("u1", [{"ticker": "SPY", "asset_type": "etf", "sector": None, "market_cap": None}])
    # The cap was written back; the next load reads it from the row. Only the sector is
    # still empty, and FMP was seen to have none.
    assert supabase.updates and supabase.updates[0][1].get("market_cap") == 5e11
    await s._enrich_missing("u1", [{"ticker": "SPY", "asset_type": "etf", "sector": None, "market_cap": 5e11}])
    assert fmp.asked == [["SPY"]]
    assert set(svc._profile_checked) == {"SPY|sector"}


@pytest.mark.asyncio
async def test_profile_memo_never_records_a_symbol_fmp_did_not_answer(monkeypatch):
    """The batch swallows per-symbol failures: an absent profile may be transient."""
    fmp = _CountingFMP(profiles=[])
    _install_fakes(monkeypatch, _FakeSupabase({}), fmp)
    s = svc.PortfolioInsightsService()
    row = {"ticker": "AAPL", "asset_type": "Stock", "sector": None, "market_cap": None}
    await s._enrich_missing("u1", [dict(row)])
    await s._enrich_missing("u1", [dict(row)])
    assert fmp.asked == [["AAPL"], ["AAPL"]]


@pytest.mark.asyncio
async def test_profile_memo_skips_a_filled_row_and_expires(monkeypatch):
    fmp = _CountingFMP(profiles=[{"symbol": "SPY", "sector": None, "marketCap": None}])
    _install_fakes(monkeypatch, _FakeSupabase({}), fmp)
    s = svc.PortfolioInsightsService()
    row = {"ticker": "SPY", "asset_type": "etf", "sector": None, "market_cap": None}
    await s._enrich_missing("u1", [dict(row)])
    # Both fields lacked: the next load skips the row entirely.
    await s._enrich_missing("u1", [dict(row)])
    assert fmp.asked == [["SPY"]]
    # A day later the memo has expired: FMP is asked again.
    for key in ("SPY|sector", "SPY|market_cap"):
        svc._profile_checked[key] -= svc._PROFILE_CHECKED_TTL_SECONDS + 1
    await s._enrich_missing("u1", [dict(row)])
    assert fmp.asked == [["SPY"], ["SPY"]]


@pytest.mark.asyncio
async def test_profile_memo_never_blocks_a_field_fmp_has_after_a_failed_write_back(monkeypatch):
    """Review 2026-12-10: the memo was keyed by ticker alone. SPY's profile has a cap but no
    sector; the cap's write-back failed, so the row still lacked it — and SPY was memoised
    for a day, so its size bucket read "Unknown" on every load. Now only the SECTOR is
    memoised (FMP lacked it); the cap is asked for again."""
    fmp = _CountingFMP(profiles=[{"symbol": "SPY", "sector": "", "marketCap": 5e11}])
    _install_fakes(monkeypatch, _FakeSupabase({}, raise_on_update=True), fmp)
    s = svc.PortfolioInsightsService()
    row = {"ticker": "SPY", "asset_type": "etf", "sector": None, "market_cap": None}
    first = dict(row)
    await s._enrich_missing("u1", [first])
    assert first["market_cap"] == 5e11, "the in-memory row is still filled for this load"
    # Next load: the DB row never got its cap.
    second = dict(row)
    await s._enrich_missing("u1", [second])
    assert fmp.asked == [["SPY"], ["SPY"]]
    assert second["market_cap"] == 5e11
    assert set(svc._profile_checked) == {"SPY|sector"}


@pytest.mark.asyncio
async def test_profile_memo_is_about_fmp_not_one_users_row(monkeypatch):
    """The memo is process-wide: user 1's SPY row being complete except the sector must not
    stop user 2's SPY row (whose add-time fetch failed) from getting its cap."""
    fmp = _CountingFMP(profiles=[{"symbol": "SPY", "sector": "N/A", "marketCap": 5e11}])
    _install_fakes(monkeypatch, _FakeSupabase({}), fmp)
    s = svc.PortfolioInsightsService()
    await s._enrich_missing("u1", [{"ticker": "SPY", "asset_type": "etf", "sector": None, "market_cap": 5e11}])
    other = {"ticker": "SPY", "asset_type": "etf", "sector": None, "market_cap": None}
    await s._enrich_missing("u2", [other])
    assert fmp.asked == [["SPY"], ["SPY"]]
    assert other["market_cap"] == 5e11
    assert other["sector"] is None, '"N/A" is a placeholder, never a sector'
    # And a third row missing ONLY the sector is now skipped.
    await s._enrich_missing("u3", [{"ticker": "SPY", "asset_type": "etf", "sector": None, "market_cap": 5e11}])
    assert fmp.asked == [["SPY"], ["SPY"]]


@pytest.mark.parametrize("cap", [0, None, "", "abc", -5])
def test_profile_lacks_treats_an_unusable_cap_as_missing(cap):
    assert svc._profile_lacks({"sector": "Technology", "marketCap": cap}) == ["market_cap"]


def test_profile_lacks_reads_mktcap_and_a_real_sector():
    assert svc._profile_lacks({"sector": "Technology", "mktCap": "2.5e12"}) == []
    assert svc._profile_lacks({"sector": "  ", "marketCap": 1e9}) == ["sector"]
    assert svc._profile_lacks({}) == ["sector", "market_cap"]


def test_profile_memo_is_bounded(monkeypatch):
    monkeypatch.setattr(svc, "_profile_checked", {})
    monkeypatch.setattr(svc, "_PROFILE_CHECKED_MAX", 10)
    svc._mark_checked([f"T{i}" for i in range(8)], now=1000.0)
    svc._mark_checked([f"U{i}" for i in range(8)], now=2000.0)
    assert len(svc._profile_checked) <= 10
    assert all(f"U{i}" in svc._profile_checked for i in range(8))


# ── Quality mix (on demand) ──

class _Snap:
    def __init__(self, rating):
        self.rating = rating


def _quality_book(n):
    items = [{"ticker": f"S{i:02d}", "shares": None, "market_value": 1000 * (n - i)} for i in range(n)]
    meta = [_meta(f"S{i:02d}") for i in range(n)]
    return _FakeSupabase({"portfolio_items": items, "watchlist_items": meta})


# ── The quality budget, driven: spent on the loop's own clock, never raced ──
# A budget of a few tenths of a second raced the machine: on a busy process the cache reads
# alone could spend it, so no build started and the assertions saw nothing (2026-12-22: under
# in-process GIL load, ten of these tests failed on every run). A test now parks what must
# still be building, waits until it is parked, then spends the budget at once.

import contextlib as _contextlib  # noqa: E402


@_contextlib.contextmanager
def _loop_clock():
    """Hands the running loop's clock to the test: yields ``advance(seconds)``, which moves
    `loop.time()` forward at once, with no sleep. It is the clock the quality budget's
    deadline and every `asyncio.wait_for` read, so a budget ends where the test says, never
    because a busy machine ran slow."""
    loop = _asyncio.get_running_loop()
    real, skew = loop.time, [0.0]

    def advance(seconds):
        skew[0] += seconds

    loop.time = lambda: real() + skew[0]
    try:
        yield advance
    finally:
        del loop.time


def _scaled_quality_clock(monkeypatch, budget=3600.0):
    """The production per-read / budget ratio, at a budget (an hour) no busy machine spends
    by itself: the test spends it with `_loop_clock`'s ``advance``."""
    ratio = svc.QUALITY_TICKER_TIMEOUT_SECONDS / svc.QUALITY_TOTAL_BUDGET_SECONDS
    monkeypatch.setattr(svc, "QUALITY_TOTAL_BUDGET_SECONDS", budget)
    monkeypatch.setattr(svc, "QUALITY_TICKER_TIMEOUT_SECONDS", budget * ratio)


async def _parked():
    """A build that never ends by itself. It arms no timer, so no clock jump ends it either:
    only the test's cleanup (`_cancel_quality_builds`) does."""
    await _asyncio.get_running_loop().create_future()


async def _loop_passes(n=50):
    """``n`` loop passes: what is already scheduled (a finished build's rating on its way to
    its waiter) runs to its end. Nothing here reads a clock."""
    for _ in range(n):
        await _asyncio.sleep(0)


class _Arrivals:
    """Calls the fake raters report (a build started, a rating asked). A test waits for the
    k-th one on an Event: a few loop passes, never a clock."""

    def __init__(self):
        self.seen = []
        self._at = {}

    def __call__(self, item):
        self.seen.append(item)
        if len(self.seen) in self._at:
            self._at[len(self.seen)].set()

    def at(self, k):
        """The Event set once ``k`` calls were seen."""
        event = self._at.setdefault(k, _asyncio.Event())
        if len(self.seen) >= k:
            event.set()
        return event


async def _quality_past_the_budget(ready):
    """One quality request whose budget ends when the test says. Once ``ready`` is set (each
    build the test parks has started, every other rating has been asked) and the loop has run
    what that left scheduled, the whole budget is spent at once and the answer returned.
    Builds are left as they are: the caller cancels them (`_cancel_quality_builds`)."""
    with _loop_clock() as advance:
        req = _asyncio.create_task(
            svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1"))
        waiting = _asyncio.ensure_future(ready.wait())
        try:
            # Each cap is a hang guard, never a race: each wait is a few loop passes.
            await _asyncio.wait({req, waiting}, timeout=30,
                                return_when=_asyncio.FIRST_COMPLETED)
            if not ready.is_set():
                if req.done():
                    req.result()        # a request that raised fails with its own error
                    raise AssertionError("the request answered before its builds were parked")
                raise AssertionError("the builds the test parks never started (hang guard)")
            await _loop_passes()
            advance(svc.QUALITY_TOTAL_BUDGET_SECONDS + 1)
            return await _asyncio.wait_for(req, 30)
        finally:
            for t in (req, waiting):
                t.cancel()
            await _asyncio.gather(req, waiting, return_exceptions=True)


@pytest.mark.asyncio
async def test_quality_mix_buckets_and_not_rated_on_failure(monkeypatch):
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "AAPL", "shares": None, "market_value": 5000},
            {"ticker": "XOM", "shares": None, "market_value": 3000},
            {"ticker": "SPY", "shares": None, "market_value": 1000},
            {"ticker": "BTCUSD", "shares": None, "market_value": 1000},
        ],
        "watchlist_items": [_meta("AAPL"), _meta("XOM", "Energy"),
                            _meta("SPY", None, 5e11, "etf"), _meta("BTCUSD", None, None, "crypto")],
    })
    _install_fakes(monkeypatch, supabase, _FakeFMP())
    asked = []

    async def health(t):
        asked.append(t)
        return {"AAPL": _Snap(5), "XOM": _Snap(2)}[t]

    async def growth(t):
        raise RuntimeError("growth build failed")

    async def profit(t):
        return _Snap({"AAPL": 3, "XOM": 0}[t])

    raters = _every_axis(profit, health=health, growth=growth)
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: raters))
    q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
    assert sorted(asked) == ["AAPL", "XOM"]   # never an ETF or a coin
    assert q.considered == 4 and q.scored == 4 and q.considered_value_pct == 100.0
    dims = {d.key: {b.key: b for b in d.buckets} for d in q.dimensions}
    assert dims["health"]["strong"].tickers == ["AAPL"] and dims["health"]["strong"].weight_pct == 50.0
    assert dims["health"]["soft"].tickers == ["XOM"]
    assert sorted(dims["health"]["not_rated"].tickers) == ["BTCUSD", "SPY"]
    # A failed rating is "Not rated", never "Soft".
    assert dims["growth"]["soft"].count == 0
    assert dims["growth"]["not_rated"].count == 4
    # A rating of 0 is "unavailable" → not rated.
    assert dims["profitability"]["moderate"].tickers == ["AAPL"]
    assert "XOM" in dims["profitability"]["not_rated"].tickers
    for d in q.dimensions:
        assert sum(b.count for b in d.buckets) == q.considered
        assert sum(b.weight_pct for b in d.buckets) == pytest.approx(100.0, abs=0.3)


@pytest.mark.asyncio
async def test_quality_mix_caps_the_holdings_rated(monkeypatch):
    n = QUALITY_MAX_HOLDINGS + 5
    _install_fakes(monkeypatch, _quality_book(n), _FakeFMP())
    asked = []

    async def rate(t):
        asked.append(t)
        return _Snap(4)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(rate)))
    q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
    assert q.considered == QUALITY_MAX_HOLDINGS and q.scored == n
    assert len(set(asked)) == QUALITY_MAX_HOLDINGS
    assert set(asked) == {f"S{i:02d}" for i in range(QUALITY_MAX_HOLDINGS)}  # the largest
    assert 0 < q.considered_value_pct < 100


@pytest.mark.asyncio
async def test_quality_mix_timeout_is_not_rated(monkeypatch):
    _install_fakes(monkeypatch, _quality_book(2), _FakeFMP())
    _scaled_quality_clock(monkeypatch)
    started = _Arrivals()

    async def slow(t):
        started(t)
        await _parked()                         # still building at the budget
        return _Snap(5)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(slow)))
    try:
        q = await _quality_past_the_budget(started.at(svc.QUALITY_CONCURRENCY))
        for d in q.dimensions:
            assert {b.key: b.count for b in d.buckets}["not_rated"] == 2
            assert d.pending == 2, "not read in time is PENDING, so the app offers Refresh"
        # The builds that hit the budget are left RUNNING (they warm the caches a re-tap
        # reads), never cancelled — and a build holds its slot to the end, so only one wave
        # (`QUALITY_CONCURRENCY`) ever started.
        left = list(svc._QUALITY_BUILDS)
        assert len(left) == svc.QUALITY_CONCURRENCY and not any(t.done() for t in left)
        assert len(started.seen) == svc.QUALITY_CONCURRENCY
    finally:
        await _cancel_quality_builds()      # so they do not outlive the loop


@pytest.mark.asyncio
async def test_quality_mix_none_below_min_and_outage_raises(monkeypatch):
    _install_fakes(monkeypatch, _quality_book(1), _FakeFMP())
    assert await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1") is None

    supabase = _FakeSupabase({
        "portfolio_items": [{"ticker": "ORCL", "shares": 3, "market_value": None},
                            {"ticker": "JNJ", "shares": None, "market_value": 100}],
        "watchlist_items": [_meta("ORCL"), _meta("JNJ")],
    })
    _install_fakes(monkeypatch, supabase, _OutageFMP())
    with pytest.raises(PortfolioPricingUnavailableError):
        await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")


@pytest.mark.asyncio
async def test_insights_route_answers_fmp_unavailable_on_a_quote_outage(monkeypatch):
    """The route turns the typed refusal into the iOS error body — never a bare 500."""
    import json
    from app.api.v1.endpoints import portfolios as route

    monkeypatch.setattr(route, "_get_portfolio_or_404", lambda *a, **k: {"id": "p1"})

    class _Svc:
        async def compute_insights_for_portfolio(self, user_id, portfolio_id):
            raise PortfolioPricingUnavailableError(portfolio_id, ["ORCL"])

        async def compute_quality_for_portfolio(self, user_id, portfolio_id):
            raise PortfolioPricingUnavailableError(portfolio_id, ["ORCL"])

    monkeypatch.setattr(route, "PortfolioInsightsService", _Svc)
    for fn in (route.get_portfolio_insights, route.get_portfolio_quality):
        resp = await fn("p1", user={"id": "u1"}, supabase=object())
        assert resp.status_code == 502
        body = json.loads(resp.body)
        assert body["error_code"] == "FMP_UNAVAILABLE"
        assert body["user_message"]


# ── The outage refusal through the REAL price service (review 2026-12-10) ──────────────
#
# `_OutageFMP` above raises from the price source, which the production `PriceService`
# never does: it folds a dead screener / CoinGecko into "absent". These drive the real
# service so the refusal is proven against what production actually returns.

import app.services.price_service as _ps  # noqa: E402
from _price_fakes import FakeCoinGecko  # noqa: E402


class _ScreenerFMP:
    """The price service's upstream: a screener (up or down) and an empty profile."""

    def __init__(self, prices=None, down=False):
        self.prices = dict(prices or {})
        self.down = down
        self.profile_calls = []

    async def get_company_screener(self, **kw):
        if self.down:
            raise _ps.FMPUnavailableException("screener 503 (simulated outage)")
        if kw.get("page", 0):
            return []
        return [{"symbol": s, "companyName": s, "price": p, "volume": 1_000_000,
                 "avgVolume": 2_000_000, "marketCap": 5_000_000_000,
                 "exchangeShortName": "NYSE", "isEtf": False, "isFund": False}
                for s, p in self.prices.items()]

    async def get_company_profile(self, ticker):
        self.profile_calls.append(ticker)
        return {}


def _install_real_prices(monkeypatch, supabase, upstream, coingecko=None):
    monkeypatch.setattr(svc, "_profile_checked", {})
    monkeypatch.setattr(svc, "get_supabase", lambda: supabase)
    monkeypatch.setattr(svc, "get_fmp_client", lambda: _FakeFMP())
    monkeypatch.setattr(_ps, "_cache", {})
    monkeypatch.setattr(_ps, "_inflight", {})
    monkeypatch.setattr(_ps, "get_fmp_client", lambda: upstream)
    monkeypatch.setattr(_ps.PriceService, "_select_closes", staticmethod(lambda syms: []))
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client",
                        lambda: coingecko or FakeCoinGecko({"BTC": 50_000.0}))
    real = _ps.PriceService()
    monkeypatch.setattr(svc, "price_source", lambda owner=None: real)
    return real


@pytest.mark.asyncio
async def test_real_price_service_screener_outage_refuses_never_null(monkeypatch):
    """The reviewer's repro: ORCL/KO in shares, JNJ in dollars, screener down."""
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "ORCL", "shares": 10, "market_value": None},
            {"ticker": "JNJ", "shares": None, "market_value": 4000},
            {"ticker": "KO", "shares": 5, "market_value": None},
        ],
        "watchlist_items": [_meta("ORCL"), _meta("JNJ", "Healthcare"),
                            _meta("KO", "Consumer Defensive")],
    })
    upstream = _ScreenerFMP(down=True)
    _install_real_prices(monkeypatch, supabase, upstream)
    service = svc.PortfolioInsightsService()
    with pytest.raises(PortfolioPricingUnavailableError) as exc:
        await service.compute_insights_for_portfolio("u1", "p1")
    assert exc.value.unpriced == ["ORCL", "KO"]
    with pytest.raises(PortfolioPricingUnavailableError):
        await service.compute_quality_for_portfolio("u1", "p1")
    assert upstream.profile_calls == [], "the outage must not fan out per holding"


@pytest.mark.asyncio
async def test_real_price_service_outage_never_scores_a_different_portfolio(monkeypatch):
    """Two dollar rows would score on their own — a score that leaves ORCL out silently."""
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "ORCL", "shares": 10, "market_value": None},
            {"ticker": "JNJ", "shares": None, "market_value": 4000},
            {"ticker": "PEP", "shares": None, "market_value": 3000},
        ],
        "watchlist_items": [_meta("ORCL"), _meta("JNJ", "Healthcare"),
                            _meta("PEP", "Consumer Defensive")],
    })
    _install_real_prices(monkeypatch, supabase, _ScreenerFMP(down=True))
    with pytest.raises(PortfolioPricingUnavailableError) as exc:
        await svc.PortfolioInsightsService().compute_insights_for_portfolio("u1", "p1")
    assert exc.value.unpriced == ["ORCL"]


@pytest.mark.asyncio
async def test_real_price_service_coingecko_outage_refuses_only_for_the_coin(monkeypatch):
    """Screener up, CoinGecko down: the coin held in units is the outage, ORCL is priced."""
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "ORCL", "shares": 10, "market_value": None},
            {"ticker": "BTCUSD", "shares": 0.5, "market_value": None},
            {"ticker": "JNJ", "shares": None, "market_value": 3000},
        ],
        "watchlist_items": [_meta("ORCL"), _meta("BTCUSD", "Crypto", None, "Crypto"),
                            _meta("JNJ", "Healthcare")],
    })
    _install_real_prices(monkeypatch, supabase, _ScreenerFMP({"ORCL": 100.0}),
                         FakeCoinGecko({"BTC": 50_000.0}, fail=True))
    with pytest.raises(PortfolioPricingUnavailableError) as exc:
        await svc.PortfolioInsightsService().compute_insights_for_portfolio("u1", "p1")
    assert exc.value.unpriced == ["BTCUSD"]


@pytest.mark.asyncio
async def test_real_price_service_healthy_feed_unquoted_symbol_is_not_an_outage(monkeypatch):
    """Anti-vacuity twin: with the feed UP, an index entered as shares is 'unpriced' and
    the rest still scores — the refusal is for outages only."""
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "ORCL", "shares": 10, "market_value": None},
            {"ticker": "BTCUSD", "shares": 0.1, "market_value": None},
            {"ticker": "^GSPC", "shares": 2, "market_value": None},
            {"ticker": "JNJ", "shares": None, "market_value": 3000},
        ],
        "watchlist_items": [_meta("ORCL"), _meta("BTCUSD", "Crypto", None, "Crypto"),
                            _meta("^GSPC", None, None, "index"), _meta("JNJ", "Healthcare")],
    })
    _install_real_prices(monkeypatch, supabase, _ScreenerFMP({"ORCL": 100.0}))
    res = await svc.PortfolioInsightsService().compute_insights_for_portfolio("u1", "p1")
    assert res is not None and res.holdings_count == 3
    by = {r.ticker: r.status for r in res.holdings}
    assert by == {"ORCL": "scored", "BTCUSD": "scored", "JNJ": "scored", "^GSPC": "unpriced"}


# ── Quality mix: bounded in total, never cancels a shared build (review 2026-12-10) ────

import re as _re  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

import app.services.growth_snapshot_service as _gs  # noqa: E402
from app.schemas.stock_overview import SnapshotItemResponse  # noqa: E402

# The real cache-read seam, captured before any test replaces it.
_ORIGINAL_QUALITY_PEEKERS = svc.PortfolioInsightsService._quality_peekers
_ORIGINAL_QUALITY_RATERS = svc.PortfolioInsightsService._quality_raters


async def _cancel_quality_builds():
    left = list(svc._QUALITY_BUILDS)
    for t in left:
        t.cancel()
    await _asyncio.gather(*left, return_exceptions=True)


def _letter_book(n):
    """Like `_quality_book`, with tickers the snapshot services accept (no digits): a
    digit ticker fails `_validate_ticker` and reads "Not rated" for the WRONG reason."""
    tickers = ["S" + chr(ord("A") + i) for i in range(n)]
    items = [{"ticker": t, "shares": None, "market_value": 1000 * (n - i)}
             for i, t in enumerate(tickers)]
    return _FakeSupabase({"portfolio_items": items,
                          "watchlist_items": [_meta(t) for t in tickers]})


def _growth_card(rating):
    return SnapshotItemResponse(category="Growth", rating=rating, metrics=[])


def _real_growth_service(monkeypatch, *, delay=0, rating, degraded, hold=None):
    """The REAL GrowthSnapshotService (its tiers, in-flight dedup and cancel handling),
    with only the FMP build and the Supabase tier stubbed. ``hold``: an async callable each
    build awaits instead of sleeping ``delay`` (a build that ends when the test lets it)."""
    monkeypatch.setattr(_gs, "_cache", {})
    monkeypatch.setattr(_gs, "_inflight", {})
    monkeypatch.setattr(_gs, "_degraded_by_key", {})
    inst = _gs.GrowthSnapshotService.__new__(_gs.GrowthSnapshotService)
    inst.supabase = None
    builds = []

    async def compute(ticker):
        builds.append(ticker)
        if hold is not None:
            await hold(ticker)
        else:
            await _asyncio.sleep(delay)
        return _growth_card(rating), list(degraded)

    # The peek reads with raise_errors=True (round-5 review); a one-argument stub would raise
    # TypeError there, which the radar reads as a failed read and builds anyway.
    monkeypatch.setattr(inst, "_check_supabase_cache", lambda t, raise_errors=False: None)
    monkeypatch.setattr(inst, "_compute_with_status", compute)
    # Growth snapshot v9 (2026-12-21): the writer also takes the next-earnings stamp.
    monkeypatch.setattr(inst, "_upsert_supabase_cache", lambda t, r, stamp: None)
    monkeypatch.setattr(_gs, "get_growth_snapshot_service", lambda: inst)
    return inst, builds


def _with_real_growth(monkeypatch, other):
    """`_quality_raters`' (and `_quality_peekers`') real growth reader beside stub health /
    profitability ones."""
    real = svc.PortfolioInsightsService._quality_raters()
    raters = _every_axis(other, growth=real["growth"])
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: raters))
    # `_install_fakes` replaced the cache-read seam; take the real growth reader back.
    peekers = {**_ALL_MISS_PEEKERS, "growth": _REAL_PEEKERS()["growth"]}
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_peekers",
                        staticmethod(lambda: peekers))


async def _rated_four(t):
    return _Snap(4)


class _JoinWatch(dict):
    """`growth_snapshot_service._inflight` that tells the test when a caller JOINS a build:
    only a joiner reads an entry (`_inflight[key]`), in the step that awaits that build."""

    def __init__(self, joined):
        super().__init__()
        self.joined = joined

    def __getitem__(self, key):
        self.joined.set()
        return super().__getitem__(key)


@pytest.mark.asyncio
async def test_quality_timeout_never_fails_the_shared_build_its_joiners_wait_on(monkeypatch):
    """A quality tap that LEADS a cold growth build and times out must not cancel it: the
    stock overview / a report / a chat tool joined on the same build get its answer, not
    `RuntimeError("in-flight fetch was cancelled")`, and a re-tap reads the warm cache.

    Driven, never raced (`_loop_clock`): the joiner joins while both growth builds are held,
    the budget is spent at once, and only then are the builds let end."""
    _install_fakes(monkeypatch, _letter_book(2), _FakeFMP())
    _scaled_quality_clock(monkeypatch)
    release, joined, asked = _asyncio.Event(), _asyncio.Event(), _Arrivals()

    async def hold(t):                          # the two cold growth builds: held
        asked(t)
        await release.wait()

    async def rated_four(t):
        asked(t)
        return _Snap(4)

    inst, builds = _real_growth_service(monkeypatch, rating=4, degraded=[], hold=hold)
    monkeypatch.setattr(_gs, "_inflight", _JoinWatch(joined))
    _with_real_growth(monkeypatch, rated_four)
    joiner = None
    with _loop_clock() as advance:
        req = _asyncio.create_task(
            svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1"))
        try:
            # Each cap is a hang guard, never a race. Every rating of both holdings asked:
            # the 2 held growth builds and the other axes' 2 x 4.
            await _asyncio.wait_for(asked.at(2 * len(svc.RADAR_AXES)).wait(), 30)
            await _loop_passes()
            assert "growth_snapshot:SA" in _gs._inflight, "the quality call never led the build"
            joiner = _asyncio.create_task(inst.get_growth_snapshot("SA"))
            await _asyncio.wait_for(joined.wait(), 30)        # it waits on the tap's build
            advance(svc.QUALITY_TOTAL_BUDGET_SECONDS + 1)
            q = await _asyncio.wait_for(req, 30)
            growth = {d.key: {b.key: b for b in d.buckets} for d in q.dimensions}["growth"]
            assert growth["not_rated"].count == 2, "the quality call itself gave up in time"
            assert next(d for d in q.dimensions if d.key == "growth").pending == 2
            assert not joiner.done(), "the joiner stopped waiting before the build ended"

            release.set()
            card = await _asyncio.wait_for(joiner, 30)
            assert card.rating == 4, "the joiner got the build's answer, not a cancelled build"
            await _asyncio.gather(*list(svc._QUALITY_BUILDS), return_exceptions=True)
        finally:
            release.set()
            left = [t for t in (req, joiner) if t is not None]
            for t in left:
                t.cancel()
            await _asyncio.gather(*left, return_exceptions=True)
            await _cancel_quality_builds()

    q2 = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
    growth2 = {d.key: {b.key: b for b in d.buckets} for d in q2.dimensions}["growth"]
    assert growth2["strong"].count == 2, "a re-tap reads the cache the build filled"
    assert next(d for d in q2.dimensions if d.key == "growth").pending == 0
    assert sorted(builds) == ["SA", "SB"], "each ticker was built once, not per tap"


@pytest.mark.asyncio
async def test_growth_with_no_values_is_not_rated_never_moderate(monkeypatch):
    """Growth answers a build with no metric value with the neutral 3 + "no_values"."""
    _install_fakes(monkeypatch, _letter_book(2), _FakeFMP())
    _real_growth_service(monkeypatch, delay=0, rating=3, degraded=["no_values"])
    _with_real_growth(monkeypatch, _rated_four)

    q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
    growth = {d.key: {b.key: b for b in d.buckets} for d in q.dimensions}["growth"]
    assert growth["moderate"].count == 0
    assert growth["not_rated"].count == 2
    # The radar reads the same ratings: its growth axis is unrated, never a neutral 3, while
    # the other axes (rated 4) still are.
    axes = {a.key: a for a in q.axes}
    assert axes["growth"].level == 0 and axes["growth"].score is None
    assert axes["growth"].rated_value_pct == 0
    assert [h.rating for h in axes["growth"].holdings] == [0, 0]
    assert axes["profitability"].level == 4 and axes["profitability"].score == 4.0


@pytest.mark.asyncio
async def test_growth_three_from_real_values_stays_moderate(monkeypatch):
    """Anti-vacuity twin: a clean build rated 3 (or degraded for another reason) is a
    real rating — only the no-values mark makes it "Not rated"."""
    for degraded in ([], ["annual_cashflow"], ["status_unknown"]):
        _install_fakes(monkeypatch, _letter_book(2), _FakeFMP())
        _real_growth_service(monkeypatch, delay=0, rating=3, degraded=degraded)
        _with_real_growth(monkeypatch, _rated_four)
        q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
        growth = {d.key: {b.key: b for b in d.buckets} for d in q.dimensions}["growth"]
        assert growth["moderate"].count == 2, degraded


@pytest.mark.asyncio
async def test_quality_fan_out_is_bounded_in_total_not_per_wave(monkeypatch):
    """10 holdings x 3 dimensions behind 3 slots used to queue ~10 waves x 20 s on a
    stalled FMP. The whole fan-out now ends at the budget; the rest is "Not rated".

    Driven on the loop's own clock: ONE jump past ONE budget answers the request. A budget
    per wave would start a second wave, which waits for a jump that never comes (the hang
    guard fails it)."""
    n = QUALITY_MAX_HOLDINGS
    _install_fakes(monkeypatch, _quality_book(n), _FakeFMP())
    _scaled_quality_clock(monkeypatch)
    started = _Arrivals()

    async def stalled(t):
        started(t)
        await _parked()
        return _Snap(5)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(stalled)))
    try:
        q = await _quality_past_the_budget(started.at(svc.QUALITY_CONCURRENCY))
        for d in q.dimensions:
            assert {b.key: b.count for b in d.buckets}["not_rated"] == n
        # Only the first wave ever started a build: the rest were skipped, not queued.
        assert len(started.seen) == svc.QUALITY_CONCURRENCY
    finally:
        await _cancel_quality_builds()


def _swift_timeout_arm(case):
    src = (_Path(__file__).resolve().parents[2]
           / "frontend/ios/ios/Core/Services/APIEndpoint.swift").read_text()
    src = _re.sub(r"/\*.*?\*/", "", src, flags=_re.S)
    src = _re.sub(r"//[^\n]*", "", src)
    head = src.index("nonisolated var timeout: TimeInterval {")
    depth, i = 0, src.index("{", head)
    for j in range(i, len(src)):
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        if depth == 0:
            block = src[i:j]
            break
    assert block.count(case) == 1, f"{case} shares or lacks a timeout arm"
    m = _re.search(_re.escape(case) + r":\s*return (\d+)\b", block)
    assert m, f"no `{case}` timeout arm — the app cuts the request at the 30 s default"
    return int(m.group(1))


def test_quality_server_budget_fits_inside_the_app_timeout():
    """The server's whole quality fan-out + the reads before it must answer before the
    app gives up, or "Not rated" rows arrive as "Couldn't load the quality mix"."""
    app_timeout = _swift_timeout_arm(".getPortfolioQuality")
    # One wave of slow builds may use at most a quarter of the budget, or cold builds at
    # the head of the queue starve every warm rating behind them (review round 2).
    assert svc.QUALITY_TICKER_TIMEOUT_SECONDS * 4 <= svc.QUALITY_TOTAL_BUDGET_SECONDS
    assert svc.QUALITY_MAX_ORPHAN_BUILDS >= svc.QUALITY_CONCURRENCY
    # 15 s of headroom for the portfolio read, the enrichment and the price read.
    assert svc.QUALITY_TOTAL_BUDGET_SECONDS + 15 <= app_timeout, (
        f"server budget {svc.QUALITY_TOTAL_BUDGET_SECONDS}s does not fit the app's "
        f"{app_timeout}s timeout"
    )


class _ProfileRaisesScreenerFMP(_ScreenerFMP):
    async def get_company_profile(self, ticker):
        self.profile_calls.append(ticker)
        raise _ps.FMPRateLimitException("profile 429 (simulated)")


@pytest.mark.asyncio
async def test_real_price_service_off_universe_profile_outage_refuses_never_scores(monkeypatch):
    """Review round 2: the screener universe is up (cached), the profile endpoint answers
    429. FXAIX (a mutual fund, never in the universe) is priced only through the profile,
    so the old code scored ORCL + JNJ and called FXAIX "unpriced" — a 200 describing a
    different portfolio, and the sheet asked the user to re-enter a correct holding."""
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "ORCL", "shares": 10, "market_value": None},
            {"ticker": "FXAIX", "shares": 500, "market_value": None},
            {"ticker": "JNJ", "shares": None, "market_value": 3000},
        ],
        "watchlist_items": [_meta("ORCL"), _meta("FXAIX", None, None, "Mutual Fund"),
                            _meta("JNJ", "Healthcare")],
    })
    upstream = _ProfileRaisesScreenerFMP({"ORCL": 100.0})
    _install_real_prices(monkeypatch, supabase, upstream)
    s = svc.PortfolioInsightsService()

    with pytest.raises(PortfolioPricingUnavailableError) as exc:
        await s.compute_insights_for_portfolio("u1", "p1")
    assert exc.value.unpriced == ["FXAIX"]
    with pytest.raises(PortfolioPricingUnavailableError):
        await s.compute_quality_for_portfolio("u1", "p1")


# ── Review round 2: warm ratings never starve behind cold builds; orphans are bounded ──

@pytest.mark.asyncio
async def test_warm_ratings_are_never_starved_by_cold_builds_at_the_queue_head(monkeypatch):
    """Three cold health builds for the three LARGEST holdings stall; the other 27 ratings
    are warm cache hits. With the per-job wait equal to the budget, the three stalled jobs
    held every slot to the deadline and all 30 read "Not rated"."""
    n = QUALITY_MAX_HOLDINGS
    _install_fakes(monkeypatch, _quality_book(n), _FakeFMP())
    _scaled_quality_clock(monkeypatch)
    cold = {"S00", "S01", "S02"}
    stalled = _Arrivals()

    async def health(t):
        if t in cold:
            stalled(t)
            await _parked()
        return _Snap(4)

    async def warm(t):
        return _Snap(4)

    async def health_cached(t):
        return None if t in cold else _Snap(4)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(warm, health=health)))
    # Warm = what the snapshot caches already hold (the cache read, phase 1).
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_peekers",
                        staticmethod(lambda: _every_axis(warm, health=health_cached)))
    try:
        q = await _quality_past_the_budget(stalled.at(len(cold)))
        counts = {d.key: {b.key: b.count for b in d.buckets} for d in q.dimensions}
        assert counts["health"]["not_rated"] == 3 and counts["health"]["strong"] == n - 3
        assert next(d for d in q.dimensions if d.key == "health").pending == 3
        assert counts["growth"]["strong"] == n and counts["profitability"]["strong"] == n
        health = {b.key: b for b in next(d for d in q.dimensions if d.key == "health").buckets}
        assert sorted(health["not_rated"].tickers) == sorted(cold)
    finally:
        await _cancel_quality_builds()


async def _stalled_orphans(k):
    """`k` running builds nobody waits on (earlier taps' builds on a stalled upstream)."""
    tasks = [svc._spawn_quality_build(_parked(), "health", f"OLD{i}") for i in range(k)]
    for t in tasks:
        svc._orphan_quality_build(t)
    await _asyncio.sleep(0)
    return tasks


@pytest.mark.asyncio
async def test_no_new_build_starts_while_too_many_orphans_run(monkeypatch):
    """A stalled upstream: earlier taps' builds keep calling FMP with nobody waiting. Past
    `QUALITY_MAX_ORPHAN_BUILDS` no further build is started at all — but what the caches
    already hold is still rated (review round 3: the cap used to block warm hits too)."""
    n = QUALITY_MAX_HOLDINGS
    _install_fakes(monkeypatch, _quality_book(n), _FakeFMP())
    _scaled_quality_clock(monkeypatch)
    started = []
    warm = {"S00", "S03", "S07"}

    async def build(t):
        started.append(t)
        return _Snap(5)

    async def cached(t):
        return _Snap(4) if t in warm else None

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(build)))
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_peekers",
                        staticmethod(lambda: _every_axis(cached)))
    await _stalled_orphans(svc.QUALITY_MAX_ORPHAN_BUILDS)
    try:
        q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
        assert started == [], f"{len(started)} builds started past the orphan cap"
        for d in q.dimensions:
            b = {x.key: x for x in d.buckets}
            assert sorted(b["strong"].tickers) == sorted(warm), d.key
            assert b["not_rated"].count == n - len(warm) and d.pending == n - len(warm)
    finally:
        await _cancel_quality_builds()
    assert not svc._QUALITY_ORPHANS and not svc._QUALITY_BUILDS

    # Anti-vacuity twin: one orphan under the cap, and the same request builds.
    _install_fakes(monkeypatch, _quality_book(n), _FakeFMP())
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(build)))
    await _stalled_orphans(svc.QUALITY_MAX_ORPHAN_BUILDS - 1)
    try:
        q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
        assert len(started) == len(svc.RADAR_AXES) * n
        assert all(d.pending == 0 for d in q.dimensions)
        assert all(a.pending == 0 for a in q.axes)
    finally:
        await _cancel_quality_builds()


@pytest.mark.asyncio
async def test_one_tap_never_runs_more_builds_at_once_than_its_slots(monkeypatch):
    """Review round 3: the slot used to be freed when a build's WAIT timed out while the
    build kept running, so a slow FMP let one tap run 12 builds at once. A build now holds
    its slot to its end (or the budget's).

    Driven on the loop's own clock (`_loop_clock`): the first wave outlives a whole per-read
    timeout, two waves are let end one after the other, and the budget ends with the third
    still building."""
    n = QUALITY_MAX_HOLDINGS
    _install_fakes(monkeypatch, _quality_book(n), _FakeFMP())
    _scaled_quality_clock(monkeypatch)
    w = svc.QUALITY_CONCURRENCY
    running = {"now": 0, "peak": 0}
    started, gates = _Arrivals(), []

    async def slowish(t):
        running["now"] += 1
        running["peak"] = max(running["peak"], running["now"])
        gate = _asyncio.get_running_loop().create_future()
        gates.append(gate)
        started(t)
        try:
            await gate                          # ends when the test lets it
            return _Snap(4)
        finally:
            running["now"] -= 1

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(slowish)))
    with _loop_clock() as advance:
        req = _asyncio.create_task(
            svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1"))
        try:
            # Each cap is a hang guard, never a race: each wait is a few loop passes.
            await _asyncio.wait_for(started.at(w).wait(), 30)
            # A whole per-read timeout passes with the first wave still building: a wait
            # bounded per read would free its slot here and start the next wave.
            advance(svc.QUALITY_TICKER_TIMEOUT_SECONDS + 1)
            await _loop_passes()
            assert len(started.seen) == w, "a slot was freed while its build still ran"
            for k in (2 * w, 3 * w):            # a wave ends; its slots start the next one
                for gate in gates[:k - w]:
                    if not gate.done():
                        gate.set_result(None)
                await _asyncio.wait_for(started.at(k).wait(), 30)
                await _loop_passes()
                assert len(started.seen) == k, "more builds started than slots were freed"
            advance(svc.QUALITY_TOTAL_BUDGET_SECONDS)       # the third wave is still building
            q = await _asyncio.wait_for(req, 30)
        finally:
            req.cancel()
            await _asyncio.gather(req, return_exceptions=True)
            await _cancel_quality_builds()
    assert running["peak"] == w, running
    rated = sum(next(b.count for b in d.buckets if b.key == "strong") for d in q.dimensions)
    assert sum(d.pending for d in q.dimensions) == 3 * n - rated
    # The radar reads the same job set: each of its 5 x n ratings was read or is pending.
    rated_axes = sum(1 for a in q.axes for h in a.holdings if h.rating == 4)
    assert rated_axes == 2 * w, "exactly the builds that ended in time were rated"
    assert sum(a.pending for a in q.axes) == len(svc.RADAR_AXES) * n - rated_axes
    assert all(h.pending == (h.rating == 0) for a in q.axes for h in a.holdings)


@pytest.mark.asyncio
async def test_pending_counts_only_ratings_not_read_in_time(monkeypatch):
    """`pending` = not read in time. A failed build, a rating of 0 and an ETF are "Not
    rated" but NOT pending: asking again would not change them."""
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "AAPL", "shares": None, "market_value": 5000},
            {"ticker": "XOM", "shares": None, "market_value": 3000},
            {"ticker": "SPY", "shares": None, "market_value": 1000},
        ],
        "watchlist_items": [_meta("AAPL"), _meta("XOM", "Energy"),
                            _meta("SPY", None, 5e11, "etf")],
    })
    _install_fakes(monkeypatch, supabase, _FakeFMP())
    _scaled_quality_clock(monkeypatch)
    asked = _Arrivals()

    async def health(t):
        asked(t)
        if t == "AAPL":
            await _parked()                 # still building at the budget → pending
        raise RuntimeError("XOM build failed")

    async def growth(t):
        asked(t)
        return _Snap(0)                     # no rating → not rated, not pending

    async def profit(t):
        asked(t)
        return _Snap(4)

    raters = _every_axis(profit, health=health, growth=growth)
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: raters))
    try:
        # Every axis of AAPL and XOM asked (SPY, an ETF, never is); then the budget ends.
        q = await _quality_past_the_budget(asked.at(2 * len(svc.RADAR_AXES)))
        dims = {d.key: d for d in q.dimensions}
        assert dims["health"].pending == 1
        assert {b.key: b.count for b in dims["health"].buckets}["not_rated"] == 3
        assert dims["growth"].pending == 0 and dims["profitability"].pending == 0
        axes = {a.key: a for a in q.axes}
        assert axes["health"].pending == 1 and axes["growth"].pending == 0
        assert [h.ticker for h in axes["health"].holdings if h.pending] == ["AAPL"]
    finally:
        await _cancel_quality_builds()


def _REAL_PEEKERS():
    """The class's own `_quality_peekers` (before any test replaced the seam)."""
    return _ORIGINAL_QUALITY_PEEKERS()


@pytest.mark.asyncio
async def test_real_peekers_read_both_cache_tiers_and_never_build(monkeypatch):
    """The real cache reads: the memory tier, then the Supabase tier (promoted to memory
    and noted clean), growth's "no_values" mark read — and a miss NEVER builds."""
    import app.services.health_snapshot_service as _hs
    import app.services.profitability_snapshot_service as _prs

    built = []
    for mod, cls_name, getter in (
        (_hs, "HealthSnapshotService", "get_health_snapshot_service"),
        (_prs, "ProfitabilitySnapshotService", "get_profitability_snapshot_service"),
        (_gs, "GrowthSnapshotService", "get_growth_snapshot_service"),
    ):
        monkeypatch.setattr(mod, "_cache", {})
        monkeypatch.setattr(mod, "_inflight", {})
        monkeypatch.setattr(mod, "_degraded_by_key", {})
        inst = getattr(mod, cls_name).__new__(getattr(mod, cls_name))
        inst.supabase = None
        db = {"SB": SnapshotItemResponse(category="x", rating=2, metrics=[])}
        monkeypatch.setattr(inst, "_check_supabase_cache",
                            lambda t, raise_errors=False, _db=db: _db.get(t))

        async def _never(ticker, _m=mod.__name__):
            built.append((_m, ticker))
            raise AssertionError("a cache read must never build")

        monkeypatch.setattr(inst, "_compute_with_status", _never)
        monkeypatch.setattr(mod, getter, lambda _i=inst: _i)

    # Memory tier: health / profitability as is; growth with "no_values" → rating 0.
    _hs._cache_set("health_snapshot:SA", _growth_card(5))
    _hs._note_degraded("health_snapshot:SA", _hs._cache_get("health_snapshot:SA"), [])
    _prs._cache_set("prof_snapshot:SA", _growth_card(4))
    _gs._cache_set("growth_snapshot:SA", _growth_card(3))
    _gs._note_degraded("growth_snapshot:SA", _gs._cache_get("growth_snapshot:SA"), ["no_values"])

    peek = _REAL_PEEKERS()
    assert (await peek["health"]("SA")).rating == 5
    assert (await peek["profitability"]("SA")).rating == 4
    assert (await peek["growth"]("SA")).rating == 0, "no metric value is not a rating"
    # Supabase tier: promoted to memory and noted clean.
    assert (await peek["growth"]("SB")).rating == 2
    assert _gs._cache_get("growth_snapshot:SB") is not None
    assert _gs._degraded_of("growth_snapshot:SB", _gs._cache_get("growth_snapshot:SB")) == []
    # A miss is None, never a build.
    for key in ("health", "growth", "profitability"):
        assert await peek[key]("SC") is None
    assert built == []


@pytest.mark.asyncio
async def test_an_orphan_build_that_fails_later_is_logged_with_its_stack(monkeypatch, caplog):
    """A build still running when its wait gives up at the budget keeps running, orphaned;
    when it then fails, that failure is logged once, at WARNING, with the build's own stack.
    A failure its waiter saw is the waiter's to report, once.

    Driven, never raced: a 20 ms budget once ran out on a loaded Mac before any build had
    started, so nothing was orphaned (full suite, 2026-12-22). The budget is now an hour of
    the loop's own clock, spent by hand once the builds that matter have started, and the
    orphans fail only after the request has answered."""
    _install_fakes(monkeypatch, _quality_book(2), _FakeFMP())
    monkeypatch.setattr(svc, "QUALITY_TOTAL_BUDGET_SECONDS", 3600.0)
    parked, failed_early = [], []
    started, release = _asyncio.Event(), _asyncio.Event()

    def _note(seen, item):
        seen.append(item)
        if len(parked) == len(failed_early) == 2:
            started.set()

    async def late_bug(t):
        _note(parked, _asyncio.current_task())
        await release.wait()                    # outlives its wait at the budget
        raise KeyError("a bug in the build")

    async def early_bug(t):
        _note(failed_early, t)
        raise TypeError("fails while waited on")

    async def fine(t):
        return _Snap(4)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(fine, health=late_bug,
                                                         growth=early_bug)))
    req = None
    with _loop_clock() as advance, caplog.at_level(
            "INFO", logger="app.services.portfolio_insights_service"):
        try:
            req = _asyncio.create_task(
                svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1"))
            # Every cap below is a hang guard, never a race: each wait is a few loop passes.
            await _asyncio.wait_for(started.wait(), 30)
            advance(svc.QUALITY_TOTAL_BUDGET_SECONDS + 1)      # the budget is spent, now
            q = await _asyncio.wait_for(req, 30)
            health = next(d for d in q.dimensions if d.key == "health")
            assert health.pending == 2, "both health waits gave up at the budget"
            assert not any(t.done() for t in parked) and set(parked) <= svc._QUALITY_ORPHANS
            assert not [r for r in caplog.records
                        if "failed after its wait gave up" in r.getMessage()]
            release.set()                                       # the orphans fail now
            await _asyncio.wait_for(_asyncio.gather(*parked, return_exceptions=True), 30)
            assert not svc._QUALITY_BUILDS and not svc._QUALITY_ORPHANS, "all drained"
        finally:
            release.set()
            if req is not None:
                req.cancel()
                await _asyncio.gather(req, return_exceptions=True)
            await _cancel_quality_builds()
    late = [r for r in caplog.records if "failed after its wait gave up" in r.getMessage()]
    assert len(late) == 2 and all(r.levelname == "WARNING" and r.exc_info for r in late)
    assert all("dimension=health" in r.getMessage() for r in late)
    # Once per failing build, each with that build's OWN stack (never the wait's timeout).
    assert sorted(_re.search(r"ticker=(\w+)", r.getMessage()).group(1)
                  for r in late) == ["S00", "S01"]
    assert all(r.exc_info[0] is KeyError and r.exc_info[2] is not None for r in late)
    # A failure its waiter saw is reported ONCE, by the waiter, with the stack.
    early = [r for r in caplog.records if "dimension=growth" in r.getMessage()]
    assert len(early) == 2 and all("quality rating unavailable" in r.getMessage()
                                   and r.exc_info for r in early)
    assert all(r.exc_info[0] is TypeError for r in early)
    assert not svc._QUALITY_ORPHANS


@pytest.mark.asyncio
async def test_the_quality_mix_never_runs_the_profile_backfill(monkeypatch):
    """It reads none of the enriched fields, and the backfill ran before the budget with
    no time limit (an FMP stall could push the request past the app's 45 s)."""
    _install_fakes(monkeypatch, _quality_book(3), _FakeFMP())
    calls = []

    async def _enrich(self, user_id, rows):
        calls.append(user_id)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_enrich_missing", _enrich)

    async def fine(t):
        return _Snap(4)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(fine)))
    s = svc.PortfolioInsightsService()
    await s.compute_quality_for_portfolio("u1", "p1")
    assert calls == []
    await s.compute_insights_for_portfolio("u1", "p1")
    assert calls == ["u1"], "the score itself still backfills sector / market cap"


@pytest.mark.asyncio
async def test_builds_run_largest_holding_first(monkeypatch):
    """When the budget ends part-way, what was rated is the value that matters most: every
    dimension of the largest holding is built before the next holding's."""
    _install_fakes(monkeypatch, _quality_book(4), _FakeFMP())
    order = []

    async def rec(t):
        order.append(t)
        return _Snap(4)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(rec)))
    await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
    assert order == [t for t in ("S00", "S01", "S02", "S03") for _ in svc.RADAR_AXES]


@pytest.mark.asyncio
async def test_a_failed_cache_read_falls_back_to_a_build(monkeypatch, caplog):
    _install_fakes(monkeypatch, _quality_book(2), _FakeFMP())

    async def broken(t):
        raise RuntimeError("cache read bug")

    async def build(t):
        return _Snap(4)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(build)))
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_peekers",
                        staticmethod(lambda: _every_axis(_cache_miss, health=broken)))
    with caplog.at_level("WARNING", logger="app.services.portfolio_insights_service"):
        q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
    health = {b.key: b.count for b in next(d for d in q.dimensions if d.key == "health").buckets}
    assert health["strong"] == 2
    failed = [r for r in caplog.records if "quality cache read failed" in r.getMessage()]
    # Every failure is logged; only the first carries its traceback (round-6 review: one
    # outage meant up to 50 tracebacks per card open).
    assert len(failed) == 2 and all("RuntimeError: cache read bug" in r.getMessage() for r in failed)
    assert sum(1 for r in failed if r.exc_info) == 1


@pytest.mark.asyncio
async def test_a_fund_added_as_fund_is_never_rated_as_a_company(monkeypatch):
    """Review round 3: the search route's "fund" was stored as "stock", so FXAIX passed the
    "companies only" filter — three company-rating builds per fund per tap."""
    from app.services.asset_class import stored_asset_type

    stored = stored_asset_type("FXAIX", "fund")
    supabase = _FakeSupabase({
        "portfolio_items": [{"ticker": "FXAIX", "shares": None, "market_value": 9000},
                            {"ticker": "AAPL", "shares": None, "market_value": 1000}],
        "watchlist_items": [_meta("FXAIX", None, None, stored), _meta("AAPL")],
    })
    _install_fakes(monkeypatch, supabase, _FakeFMP())
    asked = []

    async def rate(t):
        asked.append(t)
        return _Snap(4)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(rate)))
    q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
    assert set(asked) == {"AAPL"}
    assert all("FXAIX" in next(b for b in d.buckets if b.key == "not_rated").tickers
               and d.pending == 0 for d in q.dimensions)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["rated", "failed"])
async def test_a_build_ending_in_the_deadline_pass_keeps_its_own_outcome(monkeypatch, caplog, outcome):
    """Review round 4: a build whose last wakeup lands in the SAME loop pass as the deadline
    finishes before the shield's outer future does, so `wait_for` raises TimeoutError on a
    finished build. That read as a failed build: a company it had just rated showed "Not
    rated" (not pending), and a real failure was logged as a TimeoutError.

    Made deterministic by moving the loop's own clock (`_loop_clock`) past both timers IN
    THE SAME STEP that arms the build's wake-up (a separate step could let that timer fire a
    pass early): the build's wake-up and the deadline then fire in one pass. A blocking
    `time.sleep` past a 50 ms budget did that until 2026-12-22, but a busy machine spent the
    budget before the build even began."""
    supabase = _FakeSupabase({
        "portfolio_items": [{"ticker": "AAPL", "shares": None, "market_value": 5000},
                            {"ticker": "XOM", "shares": None, "market_value": 3000}],
        "watchlist_items": [_meta("AAPL"), _meta("XOM", "Energy")],
    })
    _install_fakes(monkeypatch, supabase, _FakeFMP())
    _scaled_quality_clock(monkeypatch)
    clock = {}

    async def health(t):
        if t != "AAPL":
            return _Snap(3)
        loop = _asyncio.get_running_loop()
        woke = loop.create_future()
        loop.call_later(1.0, woke.set_result, None)                 # the build's wake-up...
        clock["advance"](svc.QUALITY_TOTAL_BUDGET_SECONDS + 2)     # ...and the deadline: past
        await woke
        if outcome == "failed":
            raise RuntimeError("health build failed (simulated)")
        return _Snap(4)

    async def other(t):
        return _Snap(3)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(other, health=health)))
    caplog.set_level("WARNING")
    with _loop_clock() as advance:
        clock["advance"] = advance
        try:
            q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
        finally:
            await _cancel_quality_builds()
    # XOM's builds start after the clock passed the budget: pending, by design.
    health = {b.key: b.tickers for b in next(d for d in q.dimensions if d.key == "health").buckets}
    unavailable = [r.getMessage() for r in caplog.records
                   if "quality rating unavailable" in r.getMessage() and "ticker=AAPL" in r.getMessage()]
    if outcome == "rated":
        assert "AAPL" in health["strong"], f"a rating the build read shows elsewhere: {health}"
        assert not unavailable, "a finished build was logged as unavailable"
    else:
        assert "AAPL" in health["not_rated"]
        assert len(unavailable) == 1 and "RuntimeError" in unavailable[0], (
            f"the build's own failure is not the one logged: {unavailable}"
        )



@pytest.mark.asyncio
async def test_a_build_failing_in_the_cancel_pass_is_still_logged(monkeypatch, caplog):
    """Fix check (round 4): the request goes away in the same loop pass as its build fails.
    The build is done before `_build` sees the CancelledError, so it is never orphaned — and
    `_spawn_quality_build`'s callback logs only orphaned builds: the failure vanished.

    Both timers are made due in ONE step by moving the loop's own clock (`_loop_clock`),
    never by blocking the loop on the wall clock."""
    supabase = _FakeSupabase({
        "portfolio_items": [{"ticker": "AAPL", "shares": None, "market_value": 5000},
                            {"ticker": "XOM", "shares": None, "market_value": 3000}],
        "watchlist_items": [_meta("AAPL"), _meta("XOM", "Energy")],
    })
    _install_fakes(monkeypatch, supabase, _FakeFMP())
    _scaled_quality_clock(monkeypatch)
    request = {}

    async def health(t):
        if t != "AAPL":
            return _Snap(3)
        loop = _asyncio.get_running_loop()
        woke = loop.create_future()
        loop.call_later(0.001, request["task"].cancel)    # the request goes away...
        loop.call_later(0.002, woke.set_result, None)     # ...as the build fails: one pass
        request["advance"](0.05)                          # both due now
        await woke
        raise RuntimeError("health build failed (simulated)")

    async def other(t):
        return _Snap(3)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(other, health=health)))
    caplog.set_level("WARNING")
    with _loop_clock() as advance:
        request["advance"] = advance
        task = _asyncio.ensure_future(
            svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1"))
        request["task"] = task
        try:
            with pytest.raises(_asyncio.CancelledError):
                await task
        finally:
            await _cancel_quality_builds()
    logged = [r.getMessage() for r in caplog.records
              if "ticker=AAPL" in r.getMessage() and "RuntimeError" in r.getMessage()]
    assert logged, "a build that failed as its request went away was never logged"


# ══════════════ Portfolio Snapshots radar (2026-12-11): five axes, value-weighted ══════════════

import json as _json  # noqa: E402
import random as _random  # noqa: E402
from fractions import Fraction as _Fraction  # noqa: E402


def _radar_book():
    """Seven holdings: five companies, an ETF and a coin (never rated), a value tie
    (BTCUSD / JNJ, ordered by ticker)."""
    return _FakeSupabase({
        "portfolio_items": [
            {"ticker": "AAPL", "shares": None, "market_value": 4000},
            {"ticker": "MSFT", "shares": None, "market_value": 2500},
            {"ticker": "XOM", "shares": None, "market_value": 1500},
            {"ticker": "SPY", "shares": None, "market_value": 1000},
            {"ticker": "JNJ", "shares": None, "market_value": 500},
            {"ticker": "BTCUSD", "shares": None, "market_value": 500},
            {"ticker": "KO", "shares": None, "market_value": 300},
        ],
        "watchlist_items": [_meta("AAPL"), _meta("MSFT"), _meta("XOM", "Energy"),
                            _meta("SPY", None, 5e11, "etf"), _meta("JNJ", "Healthcare"),
                            _meta("BTCUSD", None, None, "crypto"), _meta("KO", "Consumer")],
    })


_RADAR_RATINGS = {
    "health": {"AAPL": 5, "MSFT": 4, "XOM": 2, "JNJ": 3},              # KO: still building
    "growth": {"AAPL": 3, "XOM": 1, "JNJ": 0, "KO": 4},                # MSFT: build fails
    "profitability": {"AAPL": 4, "MSFT": 5, "XOM": 3, "JNJ": 2, "KO": 1},
    "price": {"AAPL": 2, "MSFT": 3, "XOM": 4, "KO": 0},                # JNJ: build fails
    "ownership": {"AAPL": 4, "MSFT": 1, "JNJ": 5, "KO": 3},            # XOM: still building
}

# `dimensions` for `_radar_book` + `_install_radar_raters`, captured from the PRE-radar
# service (3 dimensions, 30-job fan-out) on 2026-12-11. The radar must leave it byte for
# byte: the digest, chat and a build archived from today's main read it.
_PRE_RADAR_QUALITY = {
    "considered": 7, "considered_value_pct": 100.0, "scored": 7,
    "dimensions": [
        {"key": "health", "label": "Financial Health", "pending": 1, "buckets": [
            {"key": "strong", "label": "Solid or High", "count": 2, "weight_pct": 63.1,
             "tickers": ["AAPL", "MSFT"]},
            {"key": "moderate", "label": "Moderate", "count": 1, "weight_pct": 4.9,
             "tickers": ["JNJ"]},
            {"key": "soft", "label": "Soft or Low", "count": 1, "weight_pct": 14.6,
             "tickers": ["XOM"]},
            {"key": "not_rated", "label": "Not rated", "count": 3, "weight_pct": 17.5,
             "tickers": ["SPY", "BTCUSD", "KO"]},
        ]},
        {"key": "growth", "label": "Growth", "pending": 0, "buckets": [
            {"key": "strong", "label": "Solid or High", "count": 1, "weight_pct": 2.9,
             "tickers": ["KO"]},
            {"key": "moderate", "label": "Moderate", "count": 1, "weight_pct": 38.8,
             "tickers": ["AAPL"]},
            {"key": "soft", "label": "Soft or Low", "count": 1, "weight_pct": 14.6,
             "tickers": ["XOM"]},
            {"key": "not_rated", "label": "Not rated", "count": 4, "weight_pct": 43.7,
             "tickers": ["MSFT", "SPY", "BTCUSD", "JNJ"]},
        ]},
        {"key": "profitability", "label": "Profitability", "pending": 0, "buckets": [
            {"key": "strong", "label": "Solid or High", "count": 2, "weight_pct": 63.1,
             "tickers": ["AAPL", "MSFT"]},
            {"key": "moderate", "label": "Moderate", "count": 1, "weight_pct": 14.6,
             "tickers": ["XOM"]},
            {"key": "soft", "label": "Soft or Low", "count": 2, "weight_pct": 7.8,
             "tickers": ["JNJ", "KO"]},
            {"key": "not_rated", "label": "Not rated", "count": 2, "weight_pct": 14.6,
             "tickers": ["SPY", "BTCUSD"]},
        ]},
    ],
}


def _install_radar_raters(monkeypatch):
    """Returns the `_Arrivals` every rater reports to: `_RADAR_BUILDS` of them once each
    build `_radar_book` asks for has been asked."""
    stalled = {("health", "KO"), ("ownership", "XOM")}
    failing = {("growth", "MSFT"), ("price", "JNJ")}
    asked = _Arrivals()

    def rater(key):
        async def rate(t):
            asked((key, t))
            if (key, t) in stalled:
                await _parked()
            if (key, t) in failing:
                raise RuntimeError(f"{key} build failed (simulated)")
            return _Snap(_RADAR_RATINGS[key][t])
        return rate

    async def peek_health(t):
        return _Snap(5) if t == "AAPL" else None

    async def peek_growth(t):
        return _Snap(1) if t == "XOM" else None

    raters = {k: rater(k) for k, _ in svc.RADAR_AXES}
    peekers = _every_axis(_cache_miss, health=peek_health, growth=peek_growth)
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: raters))
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_peekers",
                        staticmethod(lambda: peekers))
    _scaled_quality_clock(monkeypatch)
    return asked


# Every build `_radar_book` asks for: its five companies (never SPY or BTCUSD) on every
# axis, less the two ratings the caches hold (AAPL's health, XOM's growth).
_RADAR_BUILDS = 5 * len(svc.RADAR_AXES) - 2


async def _radar_quality(monkeypatch):
    """`_radar_book`'s quality answer: the budget ends once every build has been asked (KO's
    health and XOM's ownership still building)."""
    _install_fakes(monkeypatch, _radar_book(), _FakeFMP())
    asked = _install_radar_raters(monkeypatch)
    try:
        return await _quality_past_the_budget(asked.at(_RADAR_BUILDS))
    finally:
        await _cancel_quality_builds()


@pytest.mark.asyncio
async def test_the_dimensions_are_byte_for_byte_the_pre_radar_answer(monkeypatch):
    q = await _radar_quality(monkeypatch)
    got = q.model_dump(include={"considered", "considered_value_pct", "scored", "dimensions"})
    assert got == _PRE_RADAR_QUALITY
    assert _json.dumps(got, sort_keys=True) == _json.dumps(_PRE_RADAR_QUALITY, sort_keys=True)


@pytest.mark.asyncio
async def test_the_radar_averages_the_rated_holdings_by_value(monkeypatch):
    q = await _radar_quality(monkeypatch)
    axes = {a.key: a for a in q.axes}
    assert [(a.key, a.label) for a in q.axes] == svc.RADAR_AXES
    # (score, level, rated_value_pct, pending) — values over 10,300 of considered value.
    expect = {
        # 34,500 / 8,500 = 4.0588; KO pending and SPY / BTCUSD unrated are left out.
        "health": (4.06, 4, 82.5, 1),
        # 14,700 / 5,800 = 2.5345 → 3 (a failed MSFT and JNJ's 0 are left out).
        "growth": (2.53, 3, 56.3, 0),
        # 34,300 / 8,800 = 3.8977.
        "profitability": (3.9, 4, 85.4, 0),
        # 21,500 / 8,000 = 2.6875; JNJ failed, KO's 0 (unjudged) left out.
        "price": (2.69, 3, 77.7, 0),
        # 21,900 / 7,300 = 3.0; XOM still building.
        "ownership": (3.0, 3, 70.9, 1),
    }
    for key, (score, level, rated_pct, pending) in expect.items():
        a = axes[key]
        assert (a.score, a.level, a.rated_value_pct, a.pending) == (score, level, rated_pct,
                                                                      pending), key
        assert [h.ticker for h in a.holdings] == ["AAPL", "MSFT", "XOM", "SPY", "BTCUSD",
                                                  "JNJ", "KO"], key
        assert [h.weight_pct for h in a.holdings] == [38.8, 24.3, 14.6, 9.7, 4.9, 4.9, 2.9]
        for h in a.holdings:
            want = _RADAR_RATINGS[key].get(h.ticker, 0)
            assert h.rating == (0 if h.pending else want), (key, h)
    assert [h.ticker for h in axes["health"].holdings if h.pending] == ["KO"]
    assert [h.ticker for h in axes["ownership"].holdings if h.pending] == ["XOM"]
    assert not any(h.pending for h in axes["growth"].holdings), "a failed build is not pending"
    # Rated on at least one axis: every company; the ETF and the coin never.
    assert q.radar_rated_value_pct == 85.4
    # The answer is JSON the app can decode (no NaN, no infinity).
    _json.dumps(q.model_dump(), allow_nan=False)


@pytest.mark.asyncio
async def test_a_portfolio_with_nothing_rateable_has_level_zero_everywhere(monkeypatch):
    supabase = _FakeSupabase({
        "portfolio_items": [{"ticker": "SPY", "shares": None, "market_value": 3000},
                            {"ticker": "BTCUSD", "shares": None, "market_value": 1000}],
        "watchlist_items": [_meta("SPY", None, 5e11, "etf"),
                            _meta("BTCUSD", None, None, "crypto")],
    })
    _install_fakes(monkeypatch, supabase, _FakeFMP())

    async def never(t):
        raise AssertionError("a fund or a coin is never rated")

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(never)))
    q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
    assert q.radar_rated_value_pct == 0.0
    for a in q.axes:
        assert (a.score, a.level, a.rated_value_pct, a.pending) == (None, 0, 0.0, 0), a.key
        assert [(h.ticker, h.weight_pct, h.rating, h.pending) for h in a.holdings] == [
            ("SPY", 75.0, 0, False), ("BTCUSD", 25.0, 0, False)]
    assert _json.loads(q.model_dump_json())["axes"][0]["score"] is None


@pytest.mark.asyncio
async def test_one_rated_holding_is_the_axis(monkeypatch):
    _install_fakes(monkeypatch, _quality_book(3), _FakeFMP())

    async def only_s01(t):
        return _Snap(2 if t == "S01" else 0)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(only_s01)))
    q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
    for a in q.axes:
        assert (a.score, a.level) == (2.0, 2), a.key
        assert a.rated_value_pct == round(2000 / 6000 * 100, 1)
    assert q.radar_rated_value_pct == 33.3


# ── `_radar_axes` (pure) ──


def _axes_of(holdings, ratings_by_axis):
    ratings = {(k, t): r for k, by_t in ratings_by_axis.items() for t, r in by_t.items()}
    axes, radar_pct = svc._radar_axes(holdings, ratings)
    return {a.key: a for a in axes}, radar_pct


def test_radar_axes_follow_the_radar_order_and_labels():
    axes, _ = _axes_of([("A", 1.0)], {})
    assert [(a.key, a.label) for a in axes.values()] == svc.RADAR_AXES


def test_radar_weighting_is_by_value():
    axes, pct = _axes_of([("A", 0.6), ("B", 0.4)], {"price": {"A": 5, "B": 2}})
    price = axes["price"]
    assert price.score == 3.8 and price.level == 4 and price.rated_value_pct == 100.0
    # An equal-weight mean would say 3.5 → the weights matter.
    flipped, _ = _axes_of([("A", 0.4), ("B", 0.6)], {"price": {"A": 5, "B": 2}})
    assert flipped["price"].score == 3.2 and flipped["price"].level == 3
    assert pct == 100.0


@pytest.mark.parametrize("ratings, mean, level", [
    ((1, 2), 1.5, 2),
    ((2, 3), 2.5, 3),
    ((3, 4), 3.5, 4),
    ((4, 5), 4.5, 5),
])
def test_the_level_rounds_an_exact_half_up_never_to_even(ratings, mean, level):
    axes, _ = _axes_of([("A", 0.5), ("B", 0.5)], {"growth": dict(zip("AB", ratings))})
    assert axes["growth"].score == mean
    assert axes["growth"].level == level
    if mean in (2.5, 4.5):
        assert round(mean) != level, "Python's round would send this half to the even number"


def test_a_half_that_float_arithmetic_lands_just_below_still_rounds_up():
    """Value shares 7:3:3:7 with ratings 4, 5, 2, 3 average EXACTLY 3.5, but the float sum
    lands at 3.4999999999999996 — `floor(x + 0.5)` alone would say 3."""
    mvs, rs = [7, 3, 3, 7], [4, 5, 2, 3]
    tot = sum(mvs)
    holdings = [(f"T{i}", mv / tot) for i, mv in enumerate(mvs)]
    axes, _ = _axes_of(holdings, {"health": {f"T{i}": r for i, r in enumerate(rs)}})
    exact = _Fraction(sum(m * r for m, r in zip(mvs, rs)), sum(mvs))
    assert exact == _Fraction(7, 2)
    assert axes["health"].level == 4 and axes["health"].score == 3.5


def test_the_level_matches_exact_arithmetic_on_random_portfolios():
    """Property check against Fractions: level = floor(exact mean + 1/2), score = the exact
    mean to 2 dp, rated share = the exact rated share — over 3,000 seeded portfolios with
    pending, unrated and rated holdings mixed."""
    rnd = _random.Random(20261211)
    values = [100, 300, 700, 1000, 1100, 1300, 3, 7, 0.1, 0.3, 0.7, 1234.56, 25_000_000]
    for _ in range(3000):
        n = rnd.randint(1, 10)
        mvs = [rnd.choice(values) for _ in range(n)]
        raw = [rnd.choice([1, 2, 3, 4, 5, 0, svc._QUALITY_PENDING]) for _ in range(n)]
        tot = sum(mvs)
        holdings = [(f"T{i}", mv / tot) for i, mv in enumerate(mvs)]
        axes, _ = _axes_of(holdings, {"price": {f"T{i}": r for i, r in enumerate(raw)}})
        price = axes["price"]
        rated = [(_Fraction(m), r) for m, r in zip(mvs, raw) if 1 <= r <= 5]
        assert price.pending == raw.count(svc._QUALITY_PENDING)
        if not rated:
            assert (price.score, price.level, price.rated_value_pct) == (None, 0, 0.0)
            continue
        exact = sum(m * r for m, r in rated) / sum(m for m, _ in rated)
        assert price.level == math.floor(exact + _Fraction(1, 2)), (mvs, raw)
        assert abs(price.score - float(exact)) <= 0.005 + 1e-9, (mvs, raw)
        share = sum(m for m, _ in rated) / sum(_Fraction(m) for m in mvs) * 100
        assert abs(price.rated_value_pct - float(share)) <= 0.05 + 1e-9, (mvs, raw)


def test_pending_and_unrated_holdings_are_left_out_of_the_mean():
    axes, pct = _axes_of(
        [("A", 0.5), ("B", 0.3), ("C", 0.2)],
        {"ownership": {"A": svc._QUALITY_PENDING, "B": 4, "C": 0}},
    )
    own = axes["ownership"]
    assert (own.score, own.level, own.rated_value_pct, own.pending) == (4.0, 4, 30.0, 1)
    assert [(h.ticker, h.rating, h.pending) for h in own.holdings] == [
        ("A", 0, True), ("B", 4, False), ("C", 0, False)]
    assert pct == 30.0


def test_nothing_rated_is_level_zero_and_no_score():
    axes, pct = _axes_of([("A", 0.7), ("B", 0.3)],
                         {"health": {"A": 0, "B": svc._QUALITY_PENDING}})
    for a in axes.values():
        assert (a.score, a.level, a.rated_value_pct) == (None, 0, 0.0)
    assert axes["health"].pending == 1 and pct == 0.0


@pytest.mark.parametrize("bad", [0.0, -0.2, float("nan"), float("inf"), float("-inf")])
def test_a_weight_that_is_not_a_finite_positive_share_is_skipped(bad):
    axes, pct = _axes_of([("A", 0.6), ("B", bad)], {"profitability": {"A": 3, "B": 5}})
    prof = axes["profitability"]
    assert (prof.score, prof.level, prof.rated_value_pct) == (3.0, 3, 60.0)
    b = next(h for h in prof.holdings if h.ticker == "B")
    assert b.weight_pct == 0.0 and b.rating == 5, "still listed with its own rating"
    assert pct == 60.0
    _json.dumps([a.model_dump() for a in axes.values()], allow_nan=False)


def test_radar_holdings_are_sorted_by_weight_then_ticker():
    axes, _ = _axes_of([("ZZ", 0.2), ("AA", 0.2), ("MM", 0.6)], {"growth": {"AA": 3}})
    assert [h.ticker for h in axes["growth"].holdings] == ["MM", "AA", "ZZ"]


def test_the_radar_share_counts_a_holding_rated_on_any_axis_once():
    axes, pct = _axes_of(
        [("A", 0.5), ("B", 0.3), ("C", 0.2)],
        {"health": {"A": 4}, "price": {"A": 2, "B": 3}, "growth": {"C": 0}},
    )
    assert pct == 80.0
    assert axes["health"].rated_value_pct == 50.0 and axes["price"].rated_value_pct == 80.0


@pytest.mark.parametrize("bad_rating", [6, -3, 99])
def test_an_out_of_range_rating_is_no_rating(bad_rating):
    axes, _ = _axes_of([("A", 0.5), ("B", 0.5)], {"price": {"A": bad_rating, "B": 4}})
    assert axes["price"].score == 4.0 and axes["price"].rated_value_pct == 50.0
    assert axes["price"].holdings[0].rating == 0 and not axes["price"].holdings[0].pending


# ── 2026-12-12: ONE stock rule for the Snapshots card and the weekly digest ──

@pytest.mark.parametrize("ticker, stored, want", [
    ("AAPL", "Stock", True), ("AAPL", None, True),
    ("SPY", "ETF", False), ("SPY", "etf", False),
    ("BTCUSD", "crypto", False), ("ETHUSD", None, False),
    ("ETHUSD", "Stock", False),      # the column's "Stock" default never makes a pair a company
    ("EURUSD", None, False), ("GCUSD", None, False), ("^GSPC", None, False),
    ("", "Stock", False), (None, None, False),
])
def test_snapshot_rateable_is_companies_only(ticker, stored, want):
    assert svc.snapshot_rateable(ticker, stored) is want


@pytest.mark.asyncio
async def test_the_snapshots_card_rates_through_the_shared_stock_rule(monkeypatch):
    """Swap `snapshot_rateable` and the card follows it: the digest's ratings section calls the
    same function (`test_the_digest_uses_the_snapshots_cards_stock_rule`), so the two surfaces
    never count different holdings."""
    supabase = _FakeSupabase({
        "portfolio_items": [
            {"ticker": "AAPL", "shares": None, "market_value": 5000},
            {"ticker": "XOM", "shares": None, "market_value": 3000},
        ],
        "watchlist_items": [_meta("AAPL"), _meta("XOM", "Energy")],
    })
    _install_fakes(monkeypatch, supabase, _FakeFMP())
    asked = []

    async def rate(t):
        asked.append(t)
        return _Snap(4)

    raters = _every_axis(rate)
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: raters))
    monkeypatch.setattr(svc, "snapshot_rateable", lambda t, a: str(t) == "XOM")
    q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
    assert q is not None and set(asked) == {"XOM"}, asked


@pytest.mark.asyncio
async def test_a_tier2_outage_logs_one_traceback_per_radar_call_not_one_per_peek(monkeypatch, caplog):
    """Round-6 review: since a failed snapshot cache read RAISES from the peek (round 5, so the
    digest tells "could not read" from "not computed"), one Supabase outage reached the radar's
    peek once per (holding, axis) — 30 to 50 WARNINGs each carrying a full traceback per card
    open. Every failure is still logged (with its type and message); only the FIRST carries the
    traceback. The card still answers (phase 2 builds)."""
    _install_fakes(monkeypatch, _quality_book(6), _FakeFMP())

    async def broken_peek(t):
        raise RuntimeError(f"PostgREST 503 for {t}")

    async def rate(t):
        return _Snap(3)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_peekers",
                        staticmethod(lambda: _every_axis(broken_peek)))
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(rate)))
    caplog.set_level(logging.WARNING)
    q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
    assert q is not None and q.scored == 6
    failed = [r for r in caplog.records if "quality cache read failed" in r.getMessage()]
    assert len(failed) == 6 * len(svc.RADAR_AXES), len(failed)
    assert all("RuntimeError: PostgREST 503" in r.getMessage() for r in failed)
    assert sum(1 for r in failed if r.exc_info) == 1


@pytest.mark.asyncio
async def test_the_one_traceback_is_per_call_never_a_timeout_and_names_its_holding(monkeypatch, caplog):
    """Round-7 review (test gaps): a peek TIMEOUT is logged without a traceback and never takes
    the one traceback slot; the slot is per CALL (a second card open gets its own); every line
    names the axis, the holding and the portfolio."""
    _install_fakes(monkeypatch, _quality_book(3), _FakeFMP())

    async def peek(t):
        if t == "S00":
            raise _asyncio.TimeoutError()         # first to fail, and no traceback for it
        await _asyncio.sleep(0.01)
        raise RuntimeError(f"PostgREST 503 for {t}")

    async def rate(t):
        return _Snap(3)

    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_peekers",
                        staticmethod(lambda: _every_axis(peek)))
    monkeypatch.setattr(svc.PortfolioInsightsService, "_quality_raters",
                        staticmethod(lambda: _every_axis(rate)))
    caplog.set_level(logging.WARNING)
    for _ in range(2):
        q = await svc.PortfolioInsightsService().compute_quality_for_portfolio("u1", "p1")
        assert q is not None and q.scored == 3
    failed = [r for r in caplog.records if "quality cache read failed" in r.getMessage()]
    assert len(failed) == 2 * 3 * len(svc.RADAR_AXES), len(failed)
    traced = [r for r in failed if r.exc_info]
    assert len(traced) == 2, [r.getMessage() for r in traced]          # one per call
    assert all(r.exc_info[0] is RuntimeError for r in traced)
    assert not any(r.exc_info for r in failed if "TimeoutError" in r.getMessage())
    for r in failed:
        msg = r.getMessage()
        assert "portfolio=p1" in msg and "ticker=S0" in msg, msg
        assert any(f"dimension={k} " in msg for k, _label in svc.RADAR_AXES), msg


# ── 2026-12-12 review: a degraded rating build is never compared by the weekly digest ────


@pytest.mark.asyncio
@pytest.mark.parametrize("degraded, unread, bucket", [
    ([], False, "moderate"),                    # a clean build: compared
    (["no_values"], False, "not_rated"),        # the company has no value: stable, compared
    (["annual_cashflow"], True, "moderate"),    # a failed leg: the card as before, not compared
    (["status_unknown"], True, "moderate"),     # unknown status: fail closed
])
async def test_a_degraded_build_is_unread_for_the_digest_and_unchanged_on_the_card(
        monkeypatch, degraded, unread, bucket):
    _install_fakes(monkeypatch, _letter_book(2), _FakeFMP())
    _real_growth_service(monkeypatch, delay=0, rating=3, degraded=degraded)
    _with_real_growth(monkeypatch, _rated_four)
    for attempt in ("build", "memory peek"):
        out: set = set()
        q = await svc.PortfolioInsightsService().compute_quality_for_portfolio(
            "u1", "p1", unread_out=out)
        growth = {d.key: {b.key: b for b in d.buckets} for d in q.dimensions}["growth"]
        assert growth[bucket].count == 2, (degraded, attempt)
        assert out == ({("growth", "SA"), ("growth", "SB")} if unread else set()), (degraded, attempt)


def test_status_marked_wraps_only_an_outage_or_an_unknown_status():
    snap = _Snap(4)
    assert svc._status_marked(snap, []) is snap
    assert svc._status_marked(snap, ["no_values"]) is snap
    for status in (None, ["benchmarks"], ["status_unknown"], ["no_values", "ratios"]):
        marked = svc._status_marked(snap, status)
        assert isinstance(marked, svc._DegradedRead) and svc._rating_of(marked) == 4, status
    assert svc._rating_of(svc._status_marked(_Snap(0), ["ratios"])) == 0


@pytest.mark.asyncio
async def test_health_and_profitability_raters_read_the_build_status(monkeypatch):
    """They used the status-less getters, so a degraded build read as a clean one."""
    import app.services.health_snapshot_service as hs
    import app.services.profitability_snapshot_service as ps

    class _Health:
        async def get_health_snapshot_with_status(self, t):
            return _Snap(4), ["health_check:ratios"]

    class _Profit:
        async def get_profitability_snapshot_with_status(self, t):
            return _Snap(3), []

    monkeypatch.setattr(hs, "get_health_snapshot_service", lambda: _Health())
    monkeypatch.setattr(ps, "get_profitability_snapshot_service", lambda: _Profit())
    raters = _ORIGINAL_QUALITY_RATERS()
    assert isinstance(await raters["health"]("AAPL"), svc._DegradedRead)
    got = await raters["profitability"]("AAPL")
    assert not isinstance(got, svc._DegradedRead) and svc._rating_of(got) == 3


# ── 2026-12-12 re-review: a Health Check with no metric is the company, not an outage ────


def test_the_stable_marks_are_the_report_collectors_company_states():
    """One rule for "this company has nothing to score": the report collector's. A drift here
    reads a stable company as a failed build every week (its Health point "Not known yet")."""
    from app.services.agents import ticker_report_data_collector as col

    assert svc._STABLE_STATUS_MARKS == col._SNAPSHOT_COMPANY_STATE_REASONS


def test_a_health_check_with_no_metric_is_stable_unless_a_leg_failed():
    snap = _Snap(0)
    stable = ["health_check:no_metrics", "no_values"]
    assert svc._status_marked(snap, stable) is snap
    assert svc._status_marked(snap, ["health_check:no_metrics"]) is snap
    marked = svc._status_marked(snap, ["health_check:ratios", "health_check:no_metrics", "no_values"])
    assert isinstance(marked, svc._DegradedRead)


@pytest.mark.asyncio
@pytest.mark.parametrize("status, degraded", [
    (["health_check:no_metrics", "no_values"], False),
    (["health_check:ratios", "health_check:no_metrics", "no_values"], True),
])
async def test_the_health_rater_reads_no_metrics_as_the_company(monkeypatch, status, degraded):
    import app.services.health_snapshot_service as hs

    class _Health:
        async def get_health_snapshot_with_status(self, t):
            return _Snap(0), list(status)

    monkeypatch.setattr(hs, "get_health_snapshot_service", lambda: _Health())
    got = await _ORIGINAL_QUALITY_RATERS()["health"]("AAPL")
    assert isinstance(got, svc._DegradedRead) is degraded
    assert svc._rating_of(got) == 0
