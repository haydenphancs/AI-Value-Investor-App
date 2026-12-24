"""
Unit tests for the deterministic math in TickerReportDataCollector.

These pin the edge-case behavior that the cross-view audit found
weakest: Earnings Yield with negative/zero PE, CAGR direction
regardless of FMP order, unit-aware forecast scaling, valuation vital
fallback when DCF is missing.

No network, no Supabase. Each test exercises a single helper in
isolation.
"""

from __future__ import annotations

import asyncio
import math

import pytest

from datetime import date, datetime, timedelta, timezone

from app.services.agents.ticker_report_data_collector import (
    _INDUSTRY_PEERS_CACHE,
    _absolute_peer_score,
    _absolute_threshold_fallback,
    _apply_tam_source,
    _normalize_ai_tam_billions,
    _build_annual_timeline,
    _build_timeline_prices,
    _build_competitors,
    _directness_from_rank,
    _moat_multiplier,
    _relative_peer_score,
    _build_insider_sections,
    _build_macro_risk_factors_from_fred,
    _build_macro_risk_factors_from_indicators,
    _build_market_dynamics,
    _classify_concentration,
    _classify_lifecycle,
    _build_price_action,
    _build_revenue_forecast_partial,
    _build_valuation_vital,
    _build_wall_street_sections,
    _classify_news_catalyst,
    _derive_macro_vital,
    _extract_tam_relevant_excerpt,
    _index_for_date,
    _industry_universe_peers,
    _merge_macro_risk_factors,
    _overlay_ai_guidance,
    _safe_cagr,
    GUIDANCE_UNKNOWN,
    compute_earnings_yield,
)
from app.services.sector_aggregates_service import (
    SectorAggregates,
    compute_hhi,
    compute_revenue_cagr_5y,
    compute_top_n_share,
)
from app.schemas.stock_overview import (
    SnapshotItemResponse,
    SnapshotMetricResponse,
)


# ── Earnings Yield ────────────────────────────────────────────────────


def test_earnings_yield_negative_pe():
    """Negative PE (negative earnings) → None, never a negative percent."""
    c = {"pe_ratio": -12.5}
    assert compute_earnings_yield(c) is None


def test_earnings_yield_zero_pe():
    """Zero PE → None (would otherwise divide by zero)."""
    c = {"pe_ratio": 0}
    assert compute_earnings_yield(c) is None


def test_earnings_yield_missing_pe():
    """Missing PE → None."""
    c = {}
    assert compute_earnings_yield(c) is None
    assert compute_earnings_yield({"pe_ratio": None}) is None


def test_earnings_yield_positive_pe():
    """PE 25 → 4.0% earnings yield."""
    c = {"pe_ratio": 25.0}
    assert compute_earnings_yield(c) == 4.0


def test_earnings_yield_high_pe():
    """High PE (low yield) — 100 PE → 1.0%."""
    c = {"pe_ratio": 100.0}
    assert compute_earnings_yield(c) == 1.0


# ── CAGR direction safety ─────────────────────────────────────────────


def test_cagr_negative_endpoints_returns_none():
    """Negative start or end → None (CAGR undefined for sign flips)."""
    assert _safe_cagr(-10.0, 100.0, 3) is None
    assert _safe_cagr(100.0, -10.0, 3) is None


def test_cagr_zero_endpoint_returns_none():
    assert _safe_cagr(0.0, 100.0, 3) is None
    assert _safe_cagr(100.0, 0.0, 3) is None


def test_cagr_correct_direction():
    """100 → 200 over 3 periods (2 years of growth) → ~41.4% CAGR."""
    result = _safe_cagr(100.0, 200.0, 3)
    assert result is not None
    assert 41.0 < result < 42.0


# ── Forecast scaling ──────────────────────────────────────────────────


def test_forecast_picks_billions_for_large_revenue():
    """A $100B forecast should plot in Billions, not collapse to 0.0."""
    estimates = [
        {"date": "2024-12-31", "estimatedRevenueAvg": 100_000_000_000, "estimatedEpsAvg": 5.0},
        {"date": "2025-12-31", "estimatedRevenueAvg": 110_000_000_000, "estimatedEpsAvg": 5.5},
        {"date": "2026-12-31", "estimatedRevenueAvg": 121_000_000_000, "estimatedEpsAvg": 6.0},
    ]
    result = _build_revenue_forecast_partial(estimates, 10.0, 9.5)
    revs = [p["revenue"] for p in result["projections"]]
    assert revs == [100.0, 110.0, 121.0]


def test_forecast_picks_millions_for_small_revenue():
    """A $500M forecast should plot in Millions (not 0.5 in billions)."""
    estimates = [
        {"date": "2024-12-31", "estimatedRevenueAvg": 500_000_000, "estimatedEpsAvg": 1.0},
        {"date": "2025-12-31", "estimatedRevenueAvg": 600_000_000, "estimatedEpsAvg": 1.2},
        {"date": "2026-12-31", "estimatedRevenueAvg": 720_000_000, "estimatedEpsAvg": 1.5},
    ]
    result = _build_revenue_forecast_partial(estimates, 20.0, 22.0)
    revs = [p["revenue"] for p in result["projections"]]
    assert revs == [500.0, 600.0, 720.0]


def test_forecast_sorted_oldest_to_newest():
    """Even when FMP returns newest-first, the chart reads left→right by year."""
    estimates = [
        {"date": "2026-12-31", "estimatedRevenueAvg": 121_000_000_000, "estimatedEpsAvg": 6.0},
        {"date": "2024-12-31", "estimatedRevenueAvg": 100_000_000_000, "estimatedEpsAvg": 5.0},
        {"date": "2025-12-31", "estimatedRevenueAvg": 110_000_000_000, "estimatedEpsAvg": 5.5},
    ]
    result = _build_revenue_forecast_partial(estimates, 10.0, 9.5)
    periods = [p["period"] for p in result["projections"]]
    assert periods == ["2024", "2025", "2026"]


def test_forecast_annual_timeline_continuity():
    """annual_timeline is ONE GAPLESS yearly series: historical actuals
    (is_forecast=False) then ALL forward estimates after the last reported year
    (is_forecast=True) — including the 2026 the curated `projections` window
    skips. Sorted oldest→newest, scaled by one shared divisor."""
    estimates = [  # forward incl. 2026 (which the curated projections may skip)
        {"date": "2026-12-31", "estimatedRevenueAvg": 65_000_000_000, "estimatedEpsAvg": 5.0,
         "numAnalystsRevenue": 12, "numAnalystsEps": 10},
        {"date": "2027-12-31", "estimatedRevenueAvg": 88_000_000_000, "estimatedEpsAvg": 6.0},
        {"date": "2028-12-31", "estimatedRevenueAvg": 130_000_000_000, "estimatedEpsAvg": 8.0},
    ]
    income = [  # newest-first like FMP; reported through 2025
        {"date": "2025-12-31", "revenue": 57_000_000_000, "epsDiluted": 4.3},
        {"date": "2024-12-31", "revenue": 53_000_000_000, "epsDiluted": 3.7},
        {"date": "2023-12-31", "revenue": 50_000_000_000, "epsDiluted": 3.0},
    ]
    result = _build_revenue_forecast_partial(estimates, 10.0, 9.5, income)
    tl = result["annual_timeline"]
    # Gapless 2023..2028 — actuals then forecast, NO missing 2026.
    assert [t["period"] for t in tl] == ["2023", "2024", "2025", "2026", "2027", "2028"]
    assert [t["is_forecast"] for t in tl] == [False, False, False, True, True, True]
    # One shared 1e9 divisor across actuals + forecast → comparable billions.
    assert [t["revenue"] for t in tl] == [50.0, 53.0, 57.0, 65.0, 88.0, 130.0]
    assert tl[0]["revenue_yoy_pct"] is None     # oldest, no prior
    # 2026 vs 2025: (65-57)/57*100 = 14.035 (3 dp on the wire since 2026-11-14)
    assert tl[3]["revenue_yoy_pct"] == pytest.approx(14.035, abs=0.001)
    # Per-year analyst coverage rides each FORECAST row (FMP numAnalysts*);
    # actuals carry None, and forecast years without counts stay None.
    assert tl[2]["revenue_analyst_count"] is None and tl[2]["eps_analyst_count"] is None  # 2025 actual
    assert tl[3]["revenue_analyst_count"] == 12 and tl[3]["eps_analyst_count"] == 10      # 2026 forecast
    assert tl[4]["revenue_analyst_count"] is None and tl[4]["eps_analyst_count"] is None  # 2027, no counts
    # The curated module `projections` are independent + unchanged (all forecast).
    assert all(p["is_forecast"] is True for p in result["projections"])
    # Forecast attribution: nearest forecast year's analyst count (max rev/eps).
    assert result["forecast_analyst_count"] == 12


def test_forecast_annual_timeline_edge_cases():
    """Estimates-only → all-forecast timeline; nothing → empty."""
    estimates = [
        {"date": "2026-12-31", "estimatedRevenueAvg": 65_000_000_000, "estimatedEpsAvg": 5.0},
        {"date": "2027-12-31", "estimatedRevenueAvg": 88_000_000_000, "estimatedEpsAvg": 6.0},
    ]
    res1 = _build_revenue_forecast_partial(estimates, 10.0, 9.5)  # no income
    assert [t["is_forecast"] for t in res1["annual_timeline"]] == [True, True]
    res2 = _build_revenue_forecast_partial([], 10.0, 9.5)  # nothing
    assert res2["annual_timeline"] == []


def test_annual_timeline_trims_to_5_actuals_and_5_forecasts():
    """The Future Forecast window is the last 5 reported years + up to 5 forward
    estimate years (industry standard), regardless of how deep FMP goes — a
    company's whole history would swamp the forward view."""
    income = [  # 8 reported years (2017..2024), newest-first like FMP
        {"date": f"{y}-12-31", "revenue": (y - 2000) * 1_000_000_000,
         "epsDiluted": float(y - 2015)}
        for y in range(2024, 2016, -1)
    ]
    estimates = [  # 7 forward years (2025..2031)
        {"date": f"{y}-12-31", "revenueAvg": (y - 2000) * 1_000_000_000,
         "epsAvg": float(y - 2015), "numAnalystsRevenue": 9, "numAnalystsEps": 8}
        for y in range(2025, 2032)
    ]
    tl = _build_annual_timeline(income, estimates)
    actual_years = [t["period"] for t in tl if not t["is_forecast"]]
    forecast_years = [t["period"] for t in tl if t["is_forecast"]]
    # Last 5 actuals + first 5 forecasts; nothing older, nothing beyond 5 forward.
    assert actual_years == ["2020", "2021", "2022", "2023", "2024"]
    assert forecast_years == ["2025", "2026", "2027", "2028", "2029"]
    # The leftmost DISPLAYED actual still gets a YoY chip from the off-screen
    # (2019) anchor — the anchor itself is not emitted.
    assert tl[0]["period"] == "2020"
    assert tl[0]["revenue_yoy_pct"] is not None


def test_annual_timeline_missing_values_show_na():
    """A forecast year FMP only partly covered surfaces 'N/A' labels + None analyst
    counts (never a misleading $0 or a hidden blank), while keeping the numeric 0 so
    the chart math stays finite. The fully-covered year is untouched."""
    income = [{"date": "2024-12-31", "revenue": 10_000_000_000, "epsDiluted": 2.0}]
    estimates = [
        {"date": "2025-12-31", "revenueAvg": 11_000_000_000, "epsAvg": 2.2,
         "numAnalystsRevenue": 7, "numAnalystsEps": 6},
        # Far-out year: revenue estimate only — no EPS, no analyst counts.
        {"date": "2026-12-31", "revenueAvg": 12_000_000_000},
    ]
    tl = _build_annual_timeline(income, estimates)
    far = next(t for t in tl if t["period"] == "2026")
    assert far["eps_label"] == "N/A"
    assert far["eps"] == 0.0                       # numeric stays finite
    assert far["eps_yoy_pct"] is None
    assert far["eps_analyst_count"] is None
    assert far["revenue_analyst_count"] is None
    assert far["revenue_label"] != "N/A"           # revenue present that year
    near = next(t for t in tl if t["period"] == "2025")
    assert near["eps_label"] == "$2.20" and near["eps_analyst_count"] == 6


def test_annual_timeline_new_company_shows_only_what_exists():
    """A young company (2 reported years + 1 forecast) shows exactly those rows —
    no left-padding to 5, no crash; the leftmost actual has no YoY (no anchor)."""
    income = [
        {"date": "2023-12-31", "revenue": 2_000_000_000, "epsDiluted": 0.5},
        {"date": "2024-12-31", "revenue": 3_000_000_000, "epsDiluted": 0.8},
    ]
    estimates = [
        {"date": "2025-12-31", "revenueAvg": 4_000_000_000, "epsAvg": 1.1,
         "numAnalystsRevenue": 5, "numAnalystsEps": 4},
    ]
    tl = _build_annual_timeline(income, estimates)
    assert [t["period"] for t in tl] == ["2023", "2024", "2025"]
    assert [t["is_forecast"] for t in tl] == [False, False, True]
    assert tl[0]["revenue_yoy_pct"] is None


def test_annual_timeline_negative_eps_yoy_is_signed():
    """Loss companies (PLUG) must still get an EPS YoY %: abs(prior) keeps the sign
    tracking, so a NARROWING loss reads positive and a WIDENING loss negative — not
    the old null that hid the % entirely."""
    income = [
        {"date": "2023-12-31", "revenue": 600_000_000, "epsDiluted": -2.00},
        {"date": "2024-12-31", "revenue": 710_000_000, "epsDiluted": -1.41},  # loss narrowed
        {"date": "2025-12-31", "revenue": 800_000_000, "epsDiluted": -1.80},  # loss widened
    ]
    tl = _build_annual_timeline(income, [])
    by_year = {t["period"]: t for t in tl}
    # 2024: (-1.41 - (-2.00)) / |−2.00| * 100 = +29.5 (loss narrowed → positive)
    assert by_year["2024"]["eps_yoy_pct"] == pytest.approx(29.5, abs=0.05)
    # 2025: (-1.80 - (-1.41)) / |−1.41| * 100 ≈ -27.7 (loss widened → negative)
    assert by_year["2025"]["eps_yoy_pct"] == pytest.approx(-27.7, abs=0.1)


# ── Valuation vital with snapshot fallback ────────────────────────────


def _snap(rating: int) -> SnapshotItemResponse:
    """Build a minimal valuation snapshot at the given rating."""
    return SnapshotItemResponse(
        category="Price",
        rating=rating,
        metrics=[SnapshotMetricResponse(name="P/E", value="22.0")],
        full_report_available=True,
    )


def test_valuation_vital_no_dcf_uses_snapshot():
    """When DCF is missing, snapshot rating drives status."""
    result = _build_valuation_vital(
        current_price=100.0,
        fair_value=None,
        upside=None,
        valuation_snapshot=_snap(rating=5),
    )
    assert result["status"] == "underpriced"
    assert result["upside_potential"] == 10.0


def test_valuation_vital_no_dcf_no_snapshot_neutral():
    """No DCF + no snapshot → unmeasured, and NO fair value."""
    result = _build_valuation_vital(
        current_price=100.0, fair_value=None, upside=None, valuation_snapshot=None,
    )
    assert result["status"] == "fair_value"
    assert result["upside_potential"] == 0.0
    assert result["fair_value"] is None


@pytest.mark.parametrize("snapshot", [None, "snap5", "snap1"])
def test_valuation_vital_without_a_dcf_never_fabricates_the_price_as_fair_value(snapshot):
    """Both no-DCF branches used to write `fair_value = round(current_price, 2)`. Once
    `/stable/profile` stopped carrying `dcf` that "default" became EVERY report's
    `fair_value_estimate` (a live AAPL report on 2026-09-12 had fair value 332.27 == price
    332.27 and a PDF hero of "Margin of Safety +0.0% Fairly Valued" beside a bear case
    saying "no margin of safety"). A missing model is None, whatever the snapshot says."""
    snap = None if snapshot is None else _snap(rating=int(snapshot[-1]))
    result = _build_valuation_vital(
        current_price=332.27, fair_value=None, upside=None, valuation_snapshot=snap,
    )
    assert result["fair_value"] is None
    assert result["current_price"] == 332.27


def test_valuation_vital_with_a_dcf_reports_the_dcf():
    result = _build_valuation_vital(
        current_price=100.0, fair_value=150.25, upside=50.25, valuation_snapshot=None,
    )
    assert result["fair_value"] == 150.25
    assert result["status"] == "deep_undervalued"


def test_valuation_vital_dcf_overrides_when_snapshot_agrees():
    """DCF + agreeing snapshot → status uses DCF, full upside preserved."""
    result = _build_valuation_vital(
        current_price=100.0,
        fair_value=140.0,
        upside=40.0,                      # +40% → deep_undervalued
        valuation_snapshot=_snap(rating=5),
    )
    assert result["status"] == "deep_undervalued"
    assert result["upside_potential"] == 40.0


def test_valuation_vital_snapshot_disagreement_softens_dcf():
    """DCF says deep_undervalued but multi-metric snapshot says overpriced
    → status downgrades one level milder rather than trusting stale DCF."""
    result = _build_valuation_vital(
        current_price=100.0,
        fair_value=140.0,
        upside=40.0,                      # DCF: deep_undervalued (level 4)
        valuation_snapshot=_snap(rating=2),  # Snapshot: overpriced (level 1) → diff 3
    )
    # diff 3 ≥ 2 → downgrade one level toward snapshot → underpriced (level 3)
    assert result["status"] == "underpriced"
    # Upside numeric stays as-is so the user sees the DCF-implied number.
    assert result["upside_potential"] == 40.0


# ── Forecast: every projection is a forecast ──────────────────────────


def test_forecast_all_entries_are_forecasts():
    """FMP `analyst-estimates` is forward-looking only. Every entry must be
    flagged is_forecast=True — the iOS chart relies on this for styling
    and the prior `i > 0` rule miscategorized the oldest bar as 'actual'.
    """
    estimates = [
        {"date": "2026-12-31", "estimatedRevenueAvg": 120e9, "estimatedEpsAvg": 4.5},
        {"date": "2027-12-31", "estimatedRevenueAvg": 132e9, "estimatedEpsAvg": 5.1},
        {"date": "2028-12-31", "estimatedRevenueAvg": 145e9, "estimatedEpsAvg": 6.2},
    ]
    result = _build_revenue_forecast_partial(estimates, 15.0, 18.0)
    assert all(p["is_forecast"] is True for p in result["projections"])


# ── Price action: empty-state honesty ─────────────────────────────────


def test_price_action_no_history_returns_empty_array():
    """Without real history, prices must be [] — never a synthetic flat
    line at current_price. The iOS chart skips render on empty input."""
    result = _build_price_action(
        recent_prices=[], current_price=142.0, earnings_dates=[],
    )
    assert result["prices"] == []
    assert result["event"] is None


# ── Wall Street: last chart point pinned to current_price ─────────────


def test_wall_street_last_chart_point_equals_current_price():
    """The blue line in the Wall Street chart must terminate exactly at
    `current_price`. Otherwise the line ends at the prior month's close
    while the iOS `$<currentPrice>` badge sits at currentPrice.y, leaving
    a visible gap."""
    monthly_prices = [
        {"month": "06/2025", "price": 130.5},
        {"month": "07/2025", "price": 133.1},
        {"month": "08/2025", "price": 135.0},
        {"month": "09/2025", "price": 138.2},
        {"month": "10/2025", "price": 140.0},
        {"month": "11/2025", "price": 141.5},
        {"month": "12/2025", "price": 139.8},
        {"month": "01/2026", "price": 140.6},
        {"month": "02/2026", "price": 141.0},
        {"month": "03/2026", "price": 141.7},
        {"month": "04/2026", "price": 140.2},
        {"month": "05/2026", "price": 138.9},  # last full month close
    ]
    _, consensus = _build_wall_street_sections(
        analyst=None,
        holders=None,
        current_price=142.82,
        fair_value=None,
        monthly_prices=monthly_prices,
    )

    # `hedge_fund_price_data` = FMP 13F institutional data (UI label "Institutions")
    points = consensus["hedge_fund_price_data"]
    assert len(points) == 12
    # Last point's price must equal current_price (rounded to 2dp), not the
    # prior month's close (138.9). All other months remain untouched.
    assert points[-1]["price"] == 142.82
    assert points[-1]["month"] == "05/2026"
    assert points[0]["price"] == 130.5
    # Cents preserved — was rounded to whole dollars before Fix C.
    assert consensus["current_price"] == 142.82


def test_wall_street_empty_monthly_prices_is_safe():
    """No monthly history → empty hf_price_data; pin should no-op."""
    _, consensus = _build_wall_street_sections(
        analyst=None,
        holders=None,
        current_price=142.0,
        fair_value=None,
        monthly_prices=[],
    )
    assert consensus["hedge_fund_price_data"] == []


# ── Insider: Informative-only filter (parity with Holders tab) ────────


def _trade(
    *,
    transaction_type: str,
    days_ago: int = 30,
    securities: float = 1000,
    price: float = 100.0,
    security_name: str = "Common Stock",
    acq_disp: str = "",
) -> dict:
    """Build a minimal FMP insider-trade row for the Form-4 fields the
    classifier and aggregator look at."""
    when = (
        datetime.now(timezone.utc) - timedelta(days=days_ago)
    ).strftime("%Y-%m-%d")
    return {
        "transactionType": transaction_type,
        "transactionDate": when,
        "securitiesTransacted": securities,
        "price": price,
        "securityName": security_name,
        "acquisitionOrDisposition": acq_disp,
    }


def test_insider_filter_drops_uninformative_award():
    """A-Award rows are uninformative (compensation grant, not a
    sentiment signal). Must NOT count as a buy."""
    trades = [_trade(transaction_type="A-Award")]
    insider, _ = _build_insider_sections(trades)
    counts = {t["type"]: t["count"] for t in insider["transactions"]}
    assert counts["Buys"] == 0
    assert counts["Sells"] == 0


def test_insider_filter_drops_uninformative_option_exercise_sale():
    """S-Sale+OE is a sale paired with an option exercise — mechanical
    compensation cash-out, not informative selling sentiment."""
    trades = [_trade(transaction_type="S-Sale+OE")]
    insider, _ = _build_insider_sections(trades)
    counts = {t["type"]: t["count"] for t in insider["transactions"]}
    assert counts["Sells"] == 0


def test_insider_filter_keeps_informative_purchase():
    """P-Purchase is an open-market buy — keep it."""
    trades = [_trade(transaction_type="P-Purchase", securities=5000, price=100.0)]
    insider, vital = _build_insider_sections(trades)
    counts = {t["type"]: t["count"] for t in insider["transactions"]}
    assert counts["Buys"] == 1
    assert insider["sentiment"] == "positive"
    assert vital["buy_count"] == 1


def test_insider_filter_keeps_informative_pure_sale():
    """S-Sale (no +OE/+DIS) is a pure open-market sale — keep it."""
    trades = [_trade(transaction_type="S-Sale", securities=5000, price=100.0)]
    insider, vital = _build_insider_sections(trades)
    counts = {t["type"]: t["count"] for t in insider["transactions"]}
    assert counts["Sells"] == 1
    assert insider["sentiment"] == "negative"
    assert vital["sell_count"] == 1


@pytest.mark.parametrize("security_name,counted", [
    # Labels that NAME the stock but are not it. The old guard (a "common stock" substring
    # test) KEPT every one of these, and its test fed only "RSU"/"Stock Option", which never
    # contained the substring — so it could not fail (testing.md §3).
    ("Warrants to purchase Common Stock", False),
    ("Common Stock Purchase Warrant", False),
    ("Stock Option (right to buy Common Stock)", False),
    ("Common Stock (RSU)", False),
    ("RSU", False), ("Stock Option", False),
    # Anti-vacuity: the issuer's stock under every live label is counted — including the
    # "Ordinary Shares" the old guard dropped (NYAX read Buys 0 beside a Home CEO buy).
    ("Common Stock", True), ("Ordinary Shares", True), ("Common Shares", True),
    ("Class C Capital Stock", True), ("", True),
])
def test_insider_filter_counts_only_the_issuers_stock(security_name, counted):
    trades = [
        _trade(transaction_type="P-Purchase", security_name=security_name),
        _trade(transaction_type="S-Sale", security_name=security_name),
    ]
    insider, _ = _build_insider_sections(trades)
    counts = {t["type"]: t["count"] for t in insider["transactions"]}
    assert counts == ({"Buys": 1, "Sells": 1} if counted else {"Buys": 0, "Sells": 0})


def test_insider_filter_mixed_set():
    """Mixed informative + uninformative — only the informative subset
    survives, and the buy/sell counts match the Holders tab convention."""
    trades = [
        _trade(transaction_type="P-Purchase", securities=2000, price=100),  # Inf Buy
        _trade(transaction_type="S-Sale", securities=1000, price=100),      # Inf Sell
        _trade(transaction_type="A-Award", securities=10000),               # Uninf
        _trade(transaction_type="M-Exempt", securities=5000),               # Uninf
        _trade(transaction_type="S-Sale+OE", securities=3000, price=100),   # Uninf
        _trade(transaction_type="F-Tax", securities=500, price=100),        # Uninf
    ]
    insider, vital = _build_insider_sections(trades)
    counts = {t["type"]: t["count"] for t in insider["transactions"]}
    assert counts["Buys"] == 1
    assert counts["Sells"] == 1
    assert vital["buy_count"] == 1
    assert vital["sell_count"] == 1


def test_insider_window_excludes_old_trades():
    """The 12-month window must drop trades older than the cutoff even when
    they pass the informative filter."""
    trades = [_trade(transaction_type="P-Purchase", days_ago=400)]
    insider, _ = _build_insider_sections(trades)
    counts = {t["type"]: t["count"] for t in insider["transactions"]}
    assert counts["Buys"] == 0


# ── Price Movement: news catalyst classifier ──────────────────────────


@pytest.mark.parametrize("title,expected_tag", [
    ("Pfizer announces FDA approval for new cancer drug", "FDA Approval"),
    ("Biotech receives complete response letter from FDA", "FDA Rejection"),
    ("Company agreed to be acquired by private equity firm",  "M&A"),
    ("Morgan Stanley raises price target on AAPL to $250", "Analyst Upgrade"),
    ("Goldman cuts price target citing slowing growth", "Analyst Downgrade"),
    ("Q3 results: company raises full-year guidance", "Guidance Raised"),
    ("Management lowers forecast as China demand slows", "Guidance Cut"),
    ("Company discloses SEC investigation into its accounting", "Legal/Regulatory"),
    # Routine plaintiff-firm litigation PR is noise (and lagging) — NOT tagged.
    ("Class action lawsuit filed over alleged disclosure failures", None),
    ("Board authorizes $10B share buyback program", "Buyback"),
    ("Special dividend of $2/share declared", "Dividend"),
    ("Tech giant announces 15,000 layoffs", "Layoffs"),
    ("Company reports Q3 earnings and reaffirms targets", None),  # no match
    ("", None),
])
def test_news_catalyst_classifier_keyword_matches(title, expected_tag):
    """Each catalyst tag has at least one keyword that triggers it; non-
    matching headlines return None so the price-action builder skips
    them rather than picking up noise."""
    assert _classify_news_catalyst(title, "") == expected_tag


def test_news_catalyst_classifier_uses_text_when_title_misses():
    """Some FMP feeds have stub titles with the catalyst phrase only in
    the body — make sure body matching still triggers."""
    assert _classify_news_catalyst(
        "Press release", "The board has authorized a $5B stock repurchase",
    ) == "Buyback"


# ── Price Movement: news-vs-earnings priority rule ────────────────────


def _today() -> "datetime.date":
    return datetime.now(timezone.utc).date()


def _days_ago(n: int) -> str:
    return (datetime.now(timezone.utc).date() - timedelta(days=n)).strftime("%Y-%m-%d")


def test_news_catalyst_dominates_when_move_is_larger():
    """Earnings move 1%, FDA-approval move 5% → catalyst wins."""
    # Build a 20-point chart where the FDA-approval day has a sharp jump
    # and the earnings day is flat.
    prices = [100.0] * 20
    # Earnings happened ~10 days ago — flat ±0.2% around that index.
    prices[8] = 100.0
    prices[9] = 100.2
    prices[10] = 100.1  # earnings index
    prices[11] = 100.3
    # FDA approval ~3 days ago — sharp 5% jump.
    prices[15] = 100.0
    prices[16] = 100.1
    prices[17] = 100.5  # catalyst index
    prices[18] = 105.5  # +5% next day
    prices[19] = 106.0

    news = [{
        "title": "Company receives FDA approval for lead drug",
        "text": "",
        "publishedDate": _days_ago(3),
        "site": "Reuters",
        "url": "http://x",
    }]
    earnings_dates = [_days_ago(10)]

    result = _build_price_action(prices, 106.0, earnings_dates, news)
    assert result["event"]["tag"] == "FDA Approval"


def test_earnings_dominates_when_tied_with_catalyst():
    """When both moves are equal magnitude, earnings wins (the date is
    higher-confidence than headline keyword matching)."""
    prices = [100.0] * 20
    # Earnings ~10 days ago: +5% jump.
    prices[8] = 100.0
    prices[9] = 100.0
    prices[10] = 100.0
    prices[11] = 105.0
    # M&A headline ~3 days ago: also +5% jump.
    prices[15] = 100.0
    prices[16] = 100.0
    prices[17] = 100.0
    prices[18] = 105.0
    prices[19] = 106.0

    news = [{
        "title": "Company agreed to be acquired by rival",
        "text": "",
        "publishedDate": _days_ago(3),
    }]
    earnings_dates = [_days_ago(10)]

    result = _build_price_action(prices, 106.0, earnings_dates, news)
    assert result["event"]["tag"] in ("Earnings Beat", "Earnings Miss", "Earnings Reaction")


def test_news_window_excludes_old_headlines():
    """Headlines older than 30 days must be ignored even if their
    keywords match — otherwise stale catalysts pollute today's chart."""
    prices = [100.0 + i * 0.1 for i in range(20)]
    news = [{
        "title": "Big FDA approval announced",
        "text": "",
        "publishedDate": _days_ago(60),  # outside window
    }]
    result = _build_price_action(prices, 102.0, [], news)
    assert result["event"] is None


def test_no_news_no_earnings_yields_no_event():
    """When neither source matches, event=None — iOS hides the marker."""
    prices = [100.0 + i * 0.1 for i in range(20)]
    result = _build_price_action(prices, 102.0, [], [])
    assert result["event"] is None
    assert result["_news_headlines"] == []


def test_existing_earnings_path_still_works_without_news():
    """Backward compatibility: when news=None, the earnings-only path
    behaves identically to before."""
    # Earnings 8 days ago → idx 11. Change is computed as
    # (prices[idx+1] - prices[idx-1]) / prices[idx-1], so we set
    # prices[10] (before) low and prices[12] (after) high to land a beat.
    prices = [100.0] * 20
    prices[10] = 100.0  # before
    prices[12] = 106.0  # after (+6% → Earnings Beat)

    earnings_dates = [_days_ago(8)]
    result = _build_price_action(prices, 106.0, earnings_dates, news=None)
    assert result["event"] is not None
    assert result["event"]["tag"] == "Earnings Beat"


def test_news_headlines_emitted_for_narrative_grounding():
    """The builder must surface matched headlines in `_news_headlines`
    so Stage B can ground the narrative — top 5 most recent."""
    prices = [100.0 + i * 0.1 for i in range(20)]
    news = [
        {
            "title": "Company raises full-year guidance",
            "text": "",
            "publishedDate": _days_ago(2),
            "site": "Reuters",
        },
        {
            "title": "Analyst upgrade on improving margins",
            "text": "",
            "publishedDate": _days_ago(7),
            "site": "Bloomberg",
        },
    ]
    result = _build_price_action(prices, 102.0, [], news)
    assert len(result["_news_headlines"]) == 2
    # Sorted most recent first.
    assert result["_news_headlines"][0]["tag"] == "Guidance Raised"
    assert result["_news_headlines"][1]["tag"] == "Analyst Upgrade"


def test_news_headlines_pydantic_silently_dropped():
    """`_news_headlines` is internal — Pydantic must not include it in
    the iOS-facing payload. Confirm by validating the partial through
    PriceActionResponse and asserting the field is gone."""
    from app.schemas.ticker_report import PriceActionResponse
    prices = [100.0] * 20
    news = [{
        "title": "Company raises full-year guidance",
        "text": "",
        "publishedDate": _days_ago(2),
    }]
    partial = _build_price_action(prices, 100.0, [], news)
    # Sanity: the partial dict carries the internal field.
    assert "_news_headlines" in partial
    # `narrative` is filled by Stage B in production; supply a value here
    # so we can validate the Pydantic round-trip in isolation.
    partial["narrative"] = "Test narrative."
    # The validated Pydantic model strips `_news_headlines` (extra='ignore'
    # is the v2 default).
    validated = PriceActionResponse(**partial).model_dump()
    assert "_news_headlines" not in validated


# ── Price Movement: catalyst significance gate (≥1σ to anchor) ────────


def test_normal_move_skips_reason_hunt_even_with_catalyst():
    """Significance is decided FIRST: when the move is within ±1σ
    ("Typical"), the section must NOT hunt for a reason at all — even with a
    real catalyst headline sitting in the window. event=None, NO headlines
    are surfaced (the scan never ran), and the chart shows the adaptive
    window + tier badge. Encodes the rule "detect a big move first, only
    THEN find the reason — not the opposite".

    60-day flat zig-zag → daily σ ≈ 1% (>=30 closes, so σ is computed).
    Current price is only +0.5% over the 30-day window → z ≈ 0.1 → not a
    big move → reason hunt skipped, even though an SEC-probe headline is
    present in the window.

    Since 2026-10-31 the hunt ALSO opens for a move the absolute-size floor lifts
    (20%+ window, 10%+ session) and whenever an earnings report falls in or after the
    window — a report is a reason to look whatever the size. Neither applies here
    (+0.5%, no report), so the rule this test pins still holds."""
    prices = [100.0 if i % 2 == 0 else 101.0 for i in range(60)]
    news = [{
        "title": "Company discloses SEC investigation into its accounting",
        "text": "",
        "publishedDate": _days_ago(2),
        "site": "Reuters",
        "url": "http://x",
    }]
    result = _build_price_action(prices, 101.5, [], news)

    assert result["event"] is None
    assert result["window_label"].startswith("Last")
    assert result["tag"] == result["tier"]          # window path: tag = tier
    # The catalyst was never even scanned — the significance gate stayed shut.
    assert result["_news_headlines"] == []


def test_routine_lawsuit_pr_is_not_a_catalyst():
    """Plaintiff-firm litigation PR ("class action filed") is noise and a
    lagging symptom — it must NOT classify as a catalyst even when a real
    move coincides, so the section never blames a routine suit for a drop.
    Material legal events (SEC/DOJ/indictment/verdict) still do — see the
    classifier parametrize test."""
    prices = [100.0 if i % 2 == 0 else 101.0 for i in range(60)]
    news = [{
        "title": "Rosen Law Firm announces class action lawsuit against ACME",
        "text": "Investors who lost money may be entitled to compensation.",
        "publishedDate": _days_ago(1),
    }]
    # Even with a clear -8% move, no catalyst is attributed to the suit.
    result = _build_price_action(prices, 92.0, [], news)
    assert result["event"] is None
    assert result["_news_headlines"] == []


def test_significant_catalyst_keeps_badge():
    """A catalyst whose since-event move clears ±1σ keeps its badge and the
    "Since <date>" anchor — the section is in explain mode. Same flat σ ≈ 1%
    baseline, but the stock is +8% since the FDA-approval day (z ≈ 8)."""
    prices = [100.0 if i % 2 == 0 else 101.0 for i in range(60)]
    news = [{
        "title": "Company receives FDA approval for lead drug",
        "text": "",
        "publishedDate": _days_ago(1),
        "site": "Reuters",
        "url": "http://x",
    }]
    # idx for "1 day ago" = 58 (even → 100.0); current price 108 = +8%.
    result = _build_price_action(prices, 108.0, [], news)

    assert result["event"] is not None
    assert result["window_label"].startswith("Since")
    assert result["event"]["tag"] == "FDA Approval"
    assert result["tag"] == result["event"]["tag"]


# ── Price Movement: chart minimum span (no flat line) ─────────────────


def test_chart_widens_short_move_to_min_span():
    """A big move over a SHORT window must still render ~1 month of closes
    (not a flat ~5-point line), while the %/label keep reflecting the short
    detection window. Guards the chart-span ↔ detection-window decoupling."""
    # 87 flat days (tiny noise so σ > 0) + a sharp +10% jump over the last 3.
    prices = [100.0 + (0.1 if i % 2 else -0.1) for i in range(87)]
    prices += [108.0, 109.0, 110.0]
    result = _build_price_action(prices, 110.0, [], [])

    assert len(result["prices"]) >= 25                       # chart widened to ~1 month
    assert result["window_label"] in ("Last 7 Days", "Last 15 Days")  # short detection
    assert result["change_pct"] > 5                          # the real short-window move


def test_60day_window_now_selectable():
    """A move that's been building over ~2 months is now detectable as a
    60-day window (eval set extended 45 → 60) and charted at that span."""
    prices = [100.0] * 30
    prices += [100.0 + (i + 1) * (20.0 / 60.0) for i in range(60)]  # steady +20% over 60d
    result = _build_price_action(prices, prices[-1], [], [])

    assert result["window_label"] == "Last 60 Days"
    assert len(result["prices"]) >= 60                       # full 2-month span shown


# ── Price Movement: intraday (hourly) chart for short windows ─────────


def test_intraday_closes_reverses_to_chronological():
    from app.services.agents.ticker_report_data_collector import _intraday_closes
    # FMP returns newest-first; a None close is skipped.
    rows = [{"close": 3.0}, {"close": 2.0}, {"close": None}, {"close": 1.0}]
    assert _intraday_closes(rows) == [1.0, 2.0, 3.0]


class _FakeIntradayFMP:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    async def get_intraday_prices(self, ticker, interval="5min", from_date=None, to_date=None, extended=False):
        self.calls += 1
        return self.rows


def _collector_with(rows):
    from app.services.agents.ticker_report_data_collector import TickerReportDataCollector
    return TickerReportDataCollector(fmp=_FakeIntradayFMP(rows))


def _pa_out(tier, change_days, prices, event=None):
    from app.services.agents.ticker_report_data_collector import CollectedTickerData
    out = CollectedTickerData(ticker="AAPL", persona_key="warren_buffett")
    out.price_action_partial = {
        "tier": tier, "_change_days": change_days, "prices": prices, "event": event,
    }
    return out


@pytest.mark.asyncio
async def test_intraday_chart_swaps_short_window():
    """A short-window big move swaps the daily sparkline for HOURLY closes
    (intraday texture) and drops the daily-indexed event marker."""
    rows = [{"date": f"2026-06-{d:02d} {h}:00:00", "close": float(100 + d + h)}
            for d in range(1, 5) for h in (10, 11, 12, 13, 14)]  # 20 hourly bars
    collector = _collector_with(rows)
    out = _pa_out("Unusual", 5, [10.0, 11.0, 12.0],
                  event={"tag": "x", "date": "Jun 1", "index": 2})
    await collector._apply_intraday_chart(out)
    assert collector.fmp.calls == 1
    assert len(out.price_action_partial["prices"]) == len(rows)  # now hourly
    assert out.price_action_partial["event"] is None             # marker dropped


@pytest.mark.asyncio
async def test_intraday_chart_keeps_daily_when_sparse():
    """Too few hourly bars (e.g. FMP intraday history too short) → keep daily."""
    collector = _collector_with([{"close": 100.0}, {"close": 101.0}])  # < min points
    out = _pa_out("Unusual", 5, [10.0, 11.0, 12.0])
    await collector._apply_intraday_chart(out)
    assert out.price_action_partial["prices"] == [10.0, 11.0, 12.0]   # unchanged


@pytest.mark.asyncio
async def test_intraday_chart_skipped_for_long_window():
    """Long windows (>15d) stay daily — no intraday fetch at all."""
    collector = _collector_with([{"close": 1.0}] * 40)
    out = _pa_out("Unusual", 30, [10.0, 11.0])
    await collector._apply_intraday_chart(out)
    assert collector.fmp.calls == 0
    assert out.price_action_partial["prices"] == [10.0, 11.0]


@pytest.mark.asyncio
async def test_intraday_chart_skipped_for_typical_move():
    """Quiet (Typical) moves never fetch intraday."""
    collector = _collector_with([{"close": 1.0}] * 40)
    out = _pa_out("Typical", 5, [10.0, 11.0])
    await collector._apply_intraday_chart(out)
    assert collector.fmp.calls == 0


# ── Macro snapshot: shared cross-ticker cache ─────────────────────────


def _macro_rows(n: int = 400, *, start: float = 100.0, step: float = 0.05):
    """`n` daily rows ending today, NEWEST-first like the raw FMP response."""
    from datetime import date as _date, timedelta as _td

    today = _date.today()
    return [
        {"date": (today - _td(days=i)).isoformat(), "close": start + (n - i) * step}
        for i in range(n)
    ]


class _FakeMacroFMP:
    """FMP stand-in that counts calls, so we can prove the macro snapshot is fetched
    once and reused — never per-ticker.

    ⚠️ This used to stub `get_stock_price_change` and `get_stock_price_quote`. Neither
    is called by production any more — and `get_stock_price_quote` never was: the
    collector called the module-level `price_source().get_quote`, so `quote_calls` was
    incremented by nothing and asserted by nothing. A fake that answers for a method the
    code does not call is how a dead path stays green, which is exactly what happened to
    this module for the whole of the enforcement window.
    """

    def __init__(self) -> None:
        self.history_calls = 0

    async def get_historical_prices(self, symbol: str, from_date=None, to_date=None):
        self.history_calls += 1
        return _macro_rows()


class _FakeFREDClient:
    """Stubs the FRED leg. `_fetch_macro_indicators_uncached` does a FUNCTION-SCOPED
    `from app.integrations.fred import get_fred_client`, so that name resolves from the
    SOURCE module on every call — patch `app.integrations.fred.get_fred_client`, not a
    binding on the collector (see `.claude/rules/testing.md` §hermeticity)."""

    is_configured = True

    def __init__(self) -> None:
        self.observation_calls = 0

    async def get_observations(self, series_id: str, *, limit: int = 13):
        self.observation_calls += 1
        return [
            type("_Obs", (), {"date": r["date"], "value": r["close"]})()
            for r in _macro_rows()
        ]


@pytest.fixture
def macro_fakes(monkeypatch):
    """Both legs stubbed, both counters exposed. Also clears the module caches so the
    tests do not inherit each other's snapshot."""
    import app.integrations.fred as fred_mod
    from app.services.agents.ticker_report_data_collector import (
        _macro_snapshot_cache, _macro_snapshot_inflight, _market_series_cache,
    )

    _macro_snapshot_cache.clear()
    _macro_snapshot_inflight.clear()
    _market_series_cache.clear()
    fmp, fred = _FakeMacroFMP(), _FakeFREDClient()
    monkeypatch.setattr(fred_mod, "get_fred_client", lambda: fred)
    yield fmp, fred
    _macro_snapshot_cache.clear()
    _macro_snapshot_inflight.clear()
    _market_series_cache.clear()


@pytest.mark.asyncio
async def test_macro_snapshot_shared_across_tickers(macro_fakes):
    """The market-wide macro snapshot is fetched ONCE and reused — a second
    ticker's report hits the shared cache with zero new FMP calls. Guards
    the cross-ticker efficiency optimization (FMP calls + latency)."""
    from app.services.agents.ticker_report_data_collector import TickerReportDataCollector

    fmp, fred = macro_fakes
    collector = TickerReportDataCollector(fmp=fmp)

    first = await collector._fetch_macro_indicators()
    # Assert on the IDENTIFIERS, not `len(_MACRO_SYMBOLS)`. The old assertion was
    # self-relative: it stayed green if the tuple shrank to a single series, which is
    # precisely the failure this module actually suffered.
    assert {r["symbol"] for r in first} == {"WTI", "GOLD", "VOL", "UST10Y", "USD"}
    cold_fmp, cold_fred = fmp.history_calls, fred.observation_calls
    assert cold_fmp == 2, "GOLD + VOL are the two entitled ETF-backed series"
    assert cold_fred == 3, "WTI + UST10Y + USD come from FRED"

    # A different ticker's report — must reuse the snapshot, not re-fetch.
    second = await collector._fetch_macro_indicators()
    assert second == first
    assert (fmp.history_calls, fred.observation_calls) == (cold_fmp, cold_fred)


@pytest.mark.asyncio
async def test_macro_snapshot_dedups_concurrent_fetches(macro_fakes):
    """A burst of concurrent reports must trigger ONE underlying fetch via
    the `_inflight` dedup, not one per caller (thundering-herd guard)."""
    from app.services.agents.ticker_report_data_collector import TickerReportDataCollector

    fmp, fred = macro_fakes

    class _SlowFMP(type(fmp)):
        async def get_historical_prices(self, symbol, from_date=None, to_date=None):
            # A real suspension point, so the callers genuinely overlap before the
            # first one writes the cache. Without it the gather runs each coroutine to
            # completion in turn and the dedup is never exercised.
            await asyncio.sleep(0)
            return await super().get_historical_prices(symbol, from_date, to_date)

    slow = _SlowFMP()
    collector = TickerReportDataCollector(fmp=slow)

    results = await asyncio.gather(
        *[collector._fetch_macro_indicators() for _ in range(5)]
    )
    # Five concurrent callers → exactly one full fetch, not five.
    assert slow.history_calls == 2 and fred.observation_calls == 3
    assert all(r == results[0] for r in results)
    assert {r["symbol"] for r in results[0]} == {"WTI", "GOLD", "VOL", "UST10Y", "USD"}


# ── Sector aggregates: HHI math ───────────────────────────────────────


def test_hhi_perfect_monopoly_is_10000():
    """A single firm holding the entire market scores HHI=10000 — the
    upper bound. Used by the concentration enum mapping in PR 2."""
    assert compute_hhi([1_000_000.0]) == 10000.0


def test_hhi_equal_duopoly_is_5000():
    """Two firms with 50/50 share each score HHI = 50² + 50² = 5000."""
    assert compute_hhi([500.0, 500.0]) == 5000.0


def test_hhi_perfectly_competitive_is_low():
    """100 equally-sized firms → HHI = 100 × 1² = 100 (highly fragmented)."""
    caps = [10.0] * 100
    assert compute_hhi(caps) == 100.0


def test_hhi_skipped_zeros():
    """Zero-cap entries are skipped — they shouldn't dilute the index."""
    assert compute_hhi([100.0, 100.0, 0.0, 0.0]) == 5000.0


def test_hhi_empty_returns_zero():
    """No data → 0.0 (caller treats this as 'unknown', not 'fragmented')."""
    assert compute_hhi([]) == 0.0
    assert compute_hhi([0.0, 0.0]) == 0.0


# ── Sector aggregates: top-N share ────────────────────────────────────


def test_top_n_share_picks_largest():
    """Top-1 of [10, 90, 5] is 90 / 105 ≈ 85.7%."""
    assert compute_top_n_share([10.0, 90.0, 5.0], n=1) == 85.7


def test_top_2_combined_share():
    """Top-2 of [10, 90, 5] is (90 + 10) / 105 ≈ 95.2%."""
    assert compute_top_n_share([10.0, 90.0, 5.0], n=2) == 95.2


def test_top_n_share_empty_returns_zero():
    assert compute_top_n_share([], n=1) == 0.0


# ── Sector aggregates: revenue CAGR ───────────────────────────────────


def test_revenue_cagr_simple_growth():
    """100 → 200 over 4 years (5 data points spanning 2020-2024) → ~18.9% CAGR."""
    history = [
        {"ticker": "X", "revenues": [
            (2020, 100.0), (2021, 120.0), (2022, 140.0),
            (2023, 170.0), (2024, 200.0),
        ]},
    ]
    cagr = compute_revenue_cagr_5y(history)
    assert cagr is not None
    assert 18.0 < cagr < 20.0


def test_revenue_cagr_aggregates_across_constituents():
    """CAGR is on summed sector revenue, not per-ticker. Two tickers
    each going 100→200 in the same period should still yield the same
    CAGR as one ticker doing the same."""
    history = [
        {"ticker": "A", "revenues": [(2020, 100.0), (2024, 200.0)]},
        {"ticker": "B", "revenues": [(2020, 100.0), (2024, 200.0)]},
    ]
    cagr = compute_revenue_cagr_5y(history)
    assert cagr is not None
    assert 18.0 < cagr < 20.0


def test_revenue_cagr_handles_empty():
    assert compute_revenue_cagr_5y([]) is None
    assert compute_revenue_cagr_5y([{"ticker": "X", "revenues": []}]) is None


def test_revenue_cagr_negative_for_shrinking_sector():
    """Sectors in secular decline → negative CAGR. Don't clamp it; the
    `lifecycle_phase` mapping needs the real sign."""
    history = [
        {"ticker": "X", "revenues": [(2020, 200.0), (2024, 100.0)]},
    ]
    cagr = compute_revenue_cagr_5y(history)
    assert cagr is not None
    assert cagr < 0


# ── _build_market_dynamics: revenue-share peer concentration / lifecycle mapping ───────


def test_market_dynamics_falls_back_to_unknown_when_no_peer_set_is_measured():
    """No measurable peer set → honest placeholders. CAGR is None (not 0) so iOS renders
    "—"; concentration is the sentinel "unknown" (2026-10-22), never a fabricated
    "fragmented" — and never null (old builds decode it non-optionally)."""
    md = _build_market_dynamics({"industry": "Software"})
    assert md["concentration"] == "unknown"
    assert md["concentration_basis"] is None
    assert md["lifecycle_phase"] == "mature"
    assert md["cagr_5yr"] is None
    assert md["industry"] == "Software"


def _listing(sym, cap, currency="USD"):
    return {"symbol": sym, "mktCap": cap, "currency": currency}


def test_market_dynamics_derives_concentration_from_peer_revenues():
    """Concentration from the in-hand peers' REVENUE (cap ÷ P/S), from the ratios-ttm
    answers the collector already holds — labelled a PEER set, never the industry."""
    focal = {"industry": "Software", "mktCap": 800e9, "currency": "USD"}
    peers = [_listing("BIG", 3000e9)] + [_listing(f"S{i}", (100 + i) * 1e9) for i in range(6)]
    peer_ratios = {"BIG": {"priceToSalesRatio": 1.0}}
    peer_ratios.update({f"S{i}": {"priceToSalesRatio": 2.0} for i in range(6)})
    md = _build_market_dynamics(focal, peers, peer_ratios, [{"priceToSalesRatioTTM": 8.0}])
    # Revenues 3000 vs ~50 each → BIG holds ~89% of revenue → oligopoly.
    assert md["concentration"] == "oligopoly"
    assert md["concentration_basis"] == "peer_revenue_share"
    assert md["cagr_5yr"] is None


@pytest.mark.parametrize("n", [3, 4, 5, 6])
def test_a_peer_set_of_six_or_fewer_is_unmeasured(n):
    """With n firms HHI >= 10000/n, so 6 or fewer could only ever read 'oligopoly' — the
    label would describe the peer list. Equal shares make the point (2026-10-22)."""
    focal = {"industry": "X", "mktCap": 100e9, "currency": "USD"}
    peers = [_listing(f"P{i}", (100 + i) * 1e9) for i in range(n - 1)]
    ratios = {f"P{i}": {"priceToSalesRatio": 2.0} for i in range(n - 1)}
    md = _build_market_dynamics(focal, peers, ratios, [{"priceToSalesRatioTTM": 2.0}])
    assert md["concentration"] == "unknown" and md["concentration_basis"] is None


def test_a_cap_dominant_high_ps_peer_does_not_make_it_oligopoly():
    """One richly valued listing (SpaceX: a $1.9T cap at P/S 61) dominates on cap but not
    on revenue — the 2026-10-22 decision in one case. Ten similar firms plus that outlier:
    on cap the outlier holds ~65% (oligopoly), on revenue ~6% (fragmented)."""
    focal = {"industry": "Aerospace & Defense", "mktCap": 100e9, "currency": "USD"}
    # Distinct caps: identical (cap, P/S) pairs would be read as share-class twins.
    peers = [_listing(f"P{i}", 100e9 + i * 1e9) for i in range(9)] + [_listing("SPCX", 1906.8e9)]
    ratios = {f"P{i}": {"priceToSalesRatio": 2.0} for i in range(9)}
    ratios["SPCX"] = {"priceToSalesRatio": 61.2}
    md = _build_market_dynamics(focal, peers, ratios, [{"priceToSalesRatioTTM": 2.0}])
    assert md["concentration"] == "fragmented"
    caps = [100e9] * 10 + [1906.8e9]
    cap_top1 = max(caps) / sum(caps) * 100
    assert _classify_concentration(cap_top1, cap_top1, compute_hhi(caps)) == "oligopoly"


def test_peer_revenue_drops_twins_and_non_usd_listings():
    """A share-class pair (same cap and P/S) counts once; a listing priced in another
    currency is dropped (its cap is local, so cap ÷ P/S would mix currencies)."""
    from app.services.agents.ticker_report_data_collector import _aggregates_from_peers

    focal = {"symbol": "GOOGL", "mktCap": 2100e9, "currency": "USD"}
    others = [_listing(f"O{i}", (500 + i) * 1e9) for i in range(6)]
    peers = [_listing("GOOG", 2100e9)] + others + [_listing("7974.T", 9_000_000e9, currency="JPY")]
    ratios = {"GOOG": {"priceToSalesRatio": 6.0}, "7974.T": {"priceToSalesRatio": 5.0}}
    ratios.update({f"O{i}": {"priceToSalesRatio": 8.0} for i in range(6)})
    agg = _aggregates_from_peers(focal, peers, ratios, [{"priceToSalesRatioTTM": 6.0}])
    assert agg["num_constituents"] == 7          # GOOGL+GOOG once, six others; no JPY listing
    assert agg["basis"] == "peer_revenue_share"
    # Drop one "other" and the twin no longer gets the set to 7 → unmeasured.
    assert _aggregates_from_peers(focal, peers[:-2], ratios, [{"priceToSalesRatioTTM": 6.0}]) is None


def test_peer_revenue_without_ps_is_unmeasured_and_a_corrupt_leader_too():
    from app.services.agents.ticker_report_data_collector import _aggregates_from_peers

    focal = {"mktCap": 800e9, "currency": "USD"}
    peers = [_listing("A", 100e9), _listing("B", 100e9), _listing("C", 100e9)]
    assert _aggregates_from_peers(focal, peers, {}, []) is None      # no P/S anywhere
    corrupt = {"A": {"priceToSalesRatio": 0.001}, "B": {"priceToSalesRatio": 2.0},
               "C": {"priceToSalesRatio": 3.0}}
    assert _aggregates_from_peers(focal, peers, corrupt, [{"priceToSalesRatioTTM": 4.0}]) is None


def test_a_corrupt_peer_leader_is_unmeasured_with_a_warning(caplog):
    import logging
    from app.services.agents.ticker_report_data_collector import _aggregates_from_peers

    focal = {"symbol": "FOC", "industry": "X", "mktCap": 100e9, "currency": "USD"}
    peers = [_listing("BAD", 100e9)] + [_listing(f"P{i}", (100 + i) * 1e9) for i in range(6)]
    ratios = {"BAD": {"priceToSalesRatio": 0.001}}
    ratios.update({f"P{i}": {"priceToSalesRatio": 2.0} for i in range(6)})
    with caplog.at_level(logging.WARNING):
        assert _aggregates_from_peers(focal, peers, ratios, [{"priceToSalesRatioTTM": 2.0}]) is None
    assert "BAD" in caplog.text and "FOC" in caplog.text and "corrupt" in caplog.text


@pytest.mark.parametrize("top1,top2,hhi,label", [
    (55.0, 60.0, 3500.0, "oligopoly"),     # a single dominant firm caps at oligopoly
    (40.0, 75.0, 2900.0, "oligopoly"),     # two firms over 70% → oligopoly, not duopoly
    (25.0, 45.0, 1800.0, "oligopoly"),     # HHI in the concentrated band
    (5.0, 10.0, 400.0, "fragmented"),
])
def test_concentration_thresholds(top1, top2, hhi, label):
    assert _classify_concentration(top1, top2, hhi) == label


@pytest.mark.parametrize("cagr,phase", [
    (18.0, "secular_growth"), (-3.0, "declining"), (-1.0, "declining"), (-0.2, "mature"),
    (5.0, "mature"), (20.0, "secular_growth"), (None, "mature"),
])
def test_lifecycle_from_growth_alone(cagr, phase):
    assert _classify_lifecycle(cagr) == phase
    assert _classify_lifecycle(cagr, 3) == phase     # a constituent count changes nothing


def test_market_dynamics_tam_stays_zero_until_the_overlay():
    """current_tam / future_tam stay 0.0 here; `_apply_tam_source` overlays the
    industry dossier or an earnings-call quote."""
    md = _build_market_dynamics({})
    assert md["current_tam"] == 0.0
    assert md["future_tam"] == 0.0


# ── _build_competitors: peer scoring + threat-level deltas ────────────


def _peer(symbol: str, name: str, mkt_cap: float, change: float = 0.0) -> dict:
    return {
        "symbol": symbol,
        "companyName": name,
        "mktCap": mkt_cap,
        "changes": change,
    }


def _default_ratios_for(peers: list) -> dict:
    """Minimal ratios for a list of peer profiles.

    Tests that exercise non-scoring behavior (floor, cap, sort, threat)
    use this so each peer ends up rankable (score_raw is not None).
    Each metric is set just above the sector-relative midpoint for the
    default test sector — that way peers land near a score of 5–6
    without any specific sector benchmarks supplied (falls back to
    absolute-threshold bands).
    """
    return {
        p["symbol"]: {
            "operatingProfitMargin": 0.20,
            "returnOnEquity": 0.15,
            "revenueGrowth": 0.10,
        }
        for p in peers
    }


def test_build_competitors_empty_when_no_peers():
    """No peers → empty list (don't fabricate competitors)."""
    out = _build_competitors(
        my_ticker="AAPL", my_profile={}, my_ratios=[],
        my_revenue_growth=None, peer_profiles=[],
    )
    assert out == []


def test_build_competitors_excludes_focal_ticker():
    """If the peer list mistakenly includes the focal ticker (FMP
    sometimes does), it must be filtered out — otherwise the company
    would compete with itself."""
    peers = [
        _peer("AAPL", "Apple", 3_500_000_000_000),  # focal — should be dropped
        _peer("MSFT", "Microsoft", 3_000_000_000_000),
    ]
    out = _build_competitors(
        my_ticker="AAPL", my_profile={}, my_ratios=[],
        my_revenue_growth=None, peer_profiles=peers,
        peer_ratios=_default_ratios_for(peers),
    )
    assert all(c["ticker"] != "AAPL" for c in out)
    assert len(out) == 1


def test_industry_universe_peers_sorts_by_mcap_and_excludes():
    """`_industry_universe_peers` returns same-industry tickers from
    the cached universe sorted by market cap desc, minus tickers in
    `exclude`. Stub the cache so the test doesn't depend on the live
    industry_universe.json file."""
    industry = "Test-Industry"
    # Pre-populate the cache as if the loader already ran. Order in
    # the cache reflects what `_load_industry_peers_from_universe`
    # would have produced (already mkt-cap sorted).
    _INDUSTRY_PEERS_CACHE[industry] = [
        "MSFT",  # largest
        "ORCL",
        "CRM",
        "NOW",
        "ADBE",
    ]
    try:
        # Caller passes focal ticker + already-known FMP peers in `exclude`.
        out = _industry_universe_peers(
            industry, exclude={"ORCL", "MSFT"}
        )
        # Returns the rest, in original (mkt-cap) order, capped at 20.
        assert out == ["CRM", "NOW", "ADBE"]

        # Empty industry → empty list, doesn't touch cache.
        assert _industry_universe_peers("", exclude=set()) == []

        # Unknown industry → empty list (loader would return []).
        # Stub to mimic the cached-miss-then-empty path.
        _INDUSTRY_PEERS_CACHE["No-Such-Industry"] = []
        assert _industry_universe_peers(
            "No-Such-Industry", exclude=set()
        ) == []
    finally:
        _INDUSTRY_PEERS_CACHE.pop(industry, None)
        _INDUSTRY_PEERS_CACHE.pop("No-Such-Industry", None)


def test_build_competitors_drops_micro_cap_misclassifications():
    """FMP's `stock-peers` endpoint sometimes returns obvious
    misclassifications (e.g., Helport AI listed as ORCL peer). The
    mkt-cap floor (max focal × 5%, $5B) drops them so the UI only shows
    real competitors."""
    peers = [
        _peer("MSFT", "Microsoft", 3_000_000_000_000),
        _peer("HPAI", "Helport AI", 30_000_000),  # micro-cap — should be dropped
    ]
    out = _build_competitors(
        my_ticker="ORCL",
        my_profile={"mktCap": 700_000_000_000},
        my_ratios=[], my_revenue_growth=None, peer_profiles=peers,
        peer_ratios=_default_ratios_for(peers),
    )
    tickers = [c["ticker"] for c in out]
    assert "HPAI" not in tickers
    assert "MSFT" in tickers


def test_build_competitors_caps_at_max_n():
    """When many peers pass the floor, the list is bounded at
    `_COMPETITOR_MAX_N` (5) — enough to surface real competitive depth
    without flooding the iOS card list. With absolute sector-relative
    scoring there's no min-max pathology forcing one peer to 10 or 0,
    so the cap is just a UI-list limit."""
    peers = [
        _peer(f"P{i}", f"Peer {i}", (10 - i) * 50_000_000_000)
        for i in range(10)  # 10 candidates all above $50B → all pass floor
    ]
    out = _build_competitors(
        my_ticker="AAPL", my_profile={}, my_ratios=[],
        my_revenue_growth=None, peer_profiles=peers,
        peer_ratios=_default_ratios_for(peers),
    )
    assert len(out) == 5


def test_build_competitors_returns_all_survivors_when_below_cap():
    """Variable count: when only e.g. 3 peers survive the floor, return
    all 3 — don't pad, don't truncate. This is the "dynamic" behavior
    so niche tickers show fewer competitors than mega-caps."""
    peers = [
        _peer("BIG1", "Big 1", 100_000_000_000),
        _peer("BIG2", "Big 2", 80_000_000_000),
        _peer("BIG3", "Big 3", 60_000_000_000),
        _peer("TINY", "Tiny", 100_000_000),  # below $5B floor → dropped
    ]
    out = _build_competitors(
        my_ticker="AAPL",
        my_profile={"mktCap": 500_000_000_000},
        my_ratios=[], my_revenue_growth=None, peer_profiles=peers,
        peer_ratios=_default_ratios_for(peers),
    )
    assert len(out) == 3
    assert {c["ticker"] for c in out} == {"BIG1", "BIG2", "BIG3"}


def test_build_competitors_threat_level_assigned():
    """Each competitor gets a threat_level enum value. With default
    ratios (all peers tied), threat_level lands as "moderate" — still
    a valid Swift enum member."""
    peers = [
        _peer("STRONG", "Strong Co", 100_000_000_000, change=10.0),
        _peer("AVG", "Average Co", 100_000_000_000, change=0.0),
        _peer("WEAK", "Weak Co", 100_000_000_000, change=-10.0),
    ]
    out = _build_competitors(
        my_ticker="AAPL", my_profile={}, my_ratios=[],
        my_revenue_growth=None, peer_profiles=peers,
        peer_ratios=_default_ratios_for(peers),
    )
    assert len(out) == 3
    assert all(c["threat_level"] in ("low", "moderate", "high") for c in out)


def test_build_competitors_competitive_scores_in_0_10_range():
    """Competitive scores must always land in [0, 10] (clamped by the
    iOS rendering layer otherwise)."""
    peers = [
        _peer("A", "A", 100_000_000_000, change=50.0),
        _peer("B", "B", 100_000_000_000, change=-50.0),
        _peer("C", "C", 100_000_000_000, change=0.0),
    ]
    out = _build_competitors(
        my_ticker="AAPL", my_profile={}, my_ratios=[],
        my_revenue_growth=None, peer_profiles=peers,
        peer_ratios=_default_ratios_for(peers),
    )
    for c in out:
        assert 0.0 <= c["competitive_score"] <= 10.0


def test_build_competitors_uses_peer_ratios_for_scoring():
    """When peer_ratios are provided, scoring uses real ratios — a peer
    with much higher margins/ROE earns a higher absolute competitive
    score than one with low margins/ROE, regardless of peer-set
    composition. Inputs deliberately omit ROIC so the absolute-path
    fallback (op_margin + ROE) is the codepath under test."""
    peers = [
        _peer("HIGHMARGIN", "High Margin Co", 100_000_000_000),
        _peer("LOWMARGIN", "Low Margin Co", 100_000_000_000),
    ]
    ratios = {
        "HIGHMARGIN": {"operatingProfitMargin": 0.40, "returnOnEquity": 0.35},
        "LOWMARGIN": {"operatingProfitMargin": 0.05, "returnOnEquity": 0.03},
    }
    out = _build_competitors(
        my_ticker="AAPL", my_profile={}, my_ratios=[],
        my_revenue_growth=None, peer_profiles=peers, peer_ratios=ratios,
    )
    scores = {c["ticker"]: c["competitive_score"] for c in out}
    assert scores["HIGHMARGIN"] > scores["LOWMARGIN"]


def test_build_competitors_drops_peer_with_all_none_ratios():
    """The Workday-style bug: a peer with no rankable ratio data
    (operatingProfitMargin/returnOnEquity/revenueGrowth all missing)
    must be dropped before min-max scaling. Otherwise it gets pinned
    to 0.0 and ships to iOS as "this real company is worthless" —
    a UX failure the user explicitly called out."""
    peers = [
        _peer("MSFT", "Microsoft", 3_000_000_000_000),
        _peer("WDAY", "Workday", 50_000_000_000),
    ]
    # MSFT has real ratios. WDAY has nothing — simulates FMP's
    # intermittent empty-ratios response.
    ratios = {
        "MSFT": {
            "operatingProfitMargin": 0.35,
            "returnOnEquity": 0.30,
            "revenueGrowth": 0.12,
            "revenue_ttm": 250_000_000_000,
        },
        # WDAY missing entirely
    }
    out = _build_competitors(
        my_ticker="ORCL",
        my_profile={"mktCap": 800_000_000_000},
        my_ratios=[], my_revenue_growth=None,
        peer_profiles=peers, peer_ratios=ratios,
    )
    tickers = [c["ticker"] for c in out]
    assert "WDAY" not in tickers
    assert "MSFT" in tickers
    # MSFT alone should not be pinned to 0.0 — single survivor → 5.0 neutral.
    assert out[0]["competitive_score"] > 0.0


# ── Absolute (sector-relative) competitive scoring ────────────────────


def test_absolute_peer_score_at_sector_median_returns_5():
    """A peer whose metrics match the sector medians exactly should
    land at the midpoint score (5.0). Sector medians are in raw
    fractional form for `operating_margin`/`roe` (the `is_fraction`
    convention); peer values are in percent form."""
    medians = {
        "operating_margin": 0.20,  # 20% as a fraction
        "roe":              0.15,  # 15%
        "revenue_yoy":      10.0,  # already a percent
    }
    score = _absolute_peer_score(20.0, 15.0, 10.0, medians)
    assert score == 5.0


def test_absolute_peer_score_at_2x_median_returns_10():
    """A peer at 2× sector median caps at the top of the 0-10 range."""
    medians = {
        "operating_margin": 0.20,
        "roe":              0.15,
        "revenue_yoy":      10.0,
    }
    score = _absolute_peer_score(40.0, 30.0, 20.0, medians)
    assert score == 10.0


def test_absolute_peer_score_at_zero_with_positive_median_returns_0():
    """A peer with zero on every metric while the sector median is
    positive should bottom at 0.0."""
    medians = {
        "operating_margin": 0.20,
        "roe":              0.15,
        "revenue_yoy":      10.0,
    }
    score = _absolute_peer_score(0.0, 0.0, 0.0, medians)
    assert score == 0.0


def test_absolute_peer_score_falls_back_to_threshold_bands_when_medians_missing():
    """When sector benchmarks are unavailable (empty dict), the score
    falls back to the absolute-threshold bands. A peer at
    op_margin=20%, roe=15%, growth=10% — landing at the "5" anchor of
    each band — should still come back near 5.0."""
    score = _absolute_peer_score(20.0, 15.0, 10.0, {})
    assert score is not None
    assert 4.5 <= score <= 5.5


def test_absolute_threshold_fallback_clamps_outside_bands():
    """Values above the top band map to 10, below the bottom band map
    to 0 — the iOS UI never sees out-of-range numbers."""
    assert _absolute_threshold_fallback("operating_margin", 100.0) == 10.0
    assert _absolute_threshold_fallback("operating_margin", -50.0) == 0.0
    assert _absolute_threshold_fallback("revenue_yoy", 100.0) == 10.0


# ── Relative (ROIC-delta + moat-multiplier) competitive scoring ───────


def test_moat_multiplier_neutral_when_unknown():
    """Cache miss on peer moat → 1.0× multiplier, neither boost nor
    penalty. Guarantees that peers without a cached moat score don't
    silently get dragged toward zero."""
    assert _moat_multiplier(None) == 1.0


def test_moat_multiplier_endpoints():
    """0 moat → 0.7×, 10 moat → 1.3×, 5 moat → 1.0× (neutral anchor)."""
    assert _moat_multiplier(0.0) == pytest.approx(0.7)
    assert _moat_multiplier(5.0) == pytest.approx(1.0)
    assert _moat_multiplier(10.0) == pytest.approx(1.3)


def test_relative_peer_score_equal_roic_neutral_moat_is_5():
    """Peer matches focal on ROIC and has neutral moat (5.0) → 5.0
    score, the "equal threat" anchor."""
    score = _relative_peer_score(
        peer_roic=0.15, focal_roic=0.15, peer_moat_avg=5.0,
    )
    assert score == pytest.approx(5.0)


def test_relative_peer_score_plus_10pp_roic_neutral_rank_lands_in_high_band():
    """Peer beats focal by +10pp ROIC, high moat (8.0), no Gemini rank
    passed (so directness defaults to 5.0 neutral).

    Math (new 15pp scale + 60/40 directness blend):
      financial = 5 + (10/15)×5 = 8.33
      directness = 5.0 (neutral)
      blended = 0.6×5.0 + 0.4×8.33 = 6.33
      moat_mult = 0.7 + 0.8×0.6 = 1.18
      score = 6.33 × 1.18 ≈ 7.47 → above 7.0 High threshold.
    """
    score = _relative_peer_score(
        peer_roic=0.25, focal_roic=0.15, peer_moat_avg=8.0,
    )
    assert score is not None
    assert score == pytest.approx(7.47, abs=0.05)
    assert score >= 7.0


def test_relative_peer_score_top_rank_plus_high_roic_high_moat_caps_at_10():
    """Worst-case threat: Gemini ranks peer #1, peer's ROIC is +10pp,
    and peer has a wide moat. All three signals point to maximum threat;
    the blended math overshoots 10 and the final clamp catches it.

    Math:
      financial = 5 + (10/15)×5 = 8.33
      directness = 10.0 (rank 1 of n)
      blended = 0.6×10.0 + 0.4×8.33 = 9.33
      moat_mult = 1.18
      product = 11.0 → clamped to 10.0
    """
    score = _relative_peer_score(
        peer_roic=0.25, focal_roic=0.15, peer_moat_avg=8.0,
        gemini_rank=1, n_peers=5,
    )
    assert score == pytest.approx(10.0)


def test_relative_peer_score_last_rank_minus_5pp_roic_low_moat_is_low_threat():
    """Peer trails focal by 5pp ROIC, weak moat (2.0), AND is Gemini's
    last pick — all three signals point to low threat.

    Math:
      financial = 5 + (-5/15)×5 = 3.33
      directness = 10×(5−5+1)/5 = 2.0 (rank 5 of 5)
      blended = 0.6×2.0 + 0.4×3.33 = 2.53
      moat_mult = 0.7 + 0.2×0.6 = 0.82
      score ≈ 2.07 — well under the 3.0 Low threshold.
    """
    score = _relative_peer_score(
        peer_roic=0.10, focal_roic=0.15, peer_moat_avg=2.0,
        gemini_rank=5, n_peers=5,
    )
    assert score is not None
    assert score == pytest.approx(2.07, abs=0.05)
    assert score <= 3.0  # threat-label cutoff


def test_relative_peer_score_returns_none_when_either_roic_missing():
    """A missing ROIC on either side disables the relative path so
    `_build_competitors` can fall back to the absolute composite
    rather than fabricate a 5.0 anchor for a coverage gap."""
    assert _relative_peer_score(None, 0.15, 5.0) is None
    assert _relative_peer_score(0.15, None, 5.0) is None
    assert _relative_peer_score(None, None, 5.0) is None


def test_relative_peer_score_extreme_negative_delta_clamped_above_zero():
    """A 50pp ROIC trail (peer 5% vs focal 55%) drives the financial
    component to its 0.0 floor. With neutral directness (no rank) the
    blended math still lands above zero because directness contributes
    60% of the pre-multiplier score — but the high-moat multiplier
    can't lift the result above the moderate band.

    Math:
      financial = clamp(5 + (-50/15)×5, 0, 10) = 0.0 (clamped)
      directness = 5.0 (neutral, no rank)
      blended = 0.6×5.0 + 0.4×0.0 = 3.0
      moat_mult = 0.7 + 1.0×0.6 = 1.3
      score = 3.0 × 1.3 = 3.9
    Demonstrates the floor still works (financial=0 doesn't make the
    whole score 0 because of directness) and that the formula is
    stable under extreme inputs.
    """
    score = _relative_peer_score(
        peer_roic=0.05, focal_roic=0.55, peer_moat_avg=10.0,
    )
    assert score == pytest.approx(3.9, abs=0.05)


def test_directness_from_rank_top_pick_is_10():
    """Rank 1 (Gemini's top pick) maps to 10.0 directness — the most
    central competitor per grounded research."""
    assert _directness_from_rank(1, 5) == pytest.approx(10.0)
    assert _directness_from_rank(1, 7) == pytest.approx(10.0)


def test_directness_from_rank_last_pick_is_10_over_n():
    """Rank n (Gemini's last pick) maps to 10/n — non-zero but minimal."""
    assert _directness_from_rank(5, 5) == pytest.approx(2.0)
    assert _directness_from_rank(7, 7) == pytest.approx(10 / 7, abs=0.01)


def test_directness_from_rank_neutral_when_missing():
    """Missing rank or zero n_peers (Phase 1 fallback, or peers we can't
    position in Gemini's list) → 5.0 neutral anchor, not a silent
    penalty."""
    assert _directness_from_rank(None, 5) == 5.0
    assert _directness_from_rank(3, 0) == 5.0
    assert _directness_from_rank(None, 0) == 5.0


def test_directness_from_rank_clamps_out_of_range():
    """Rank > n or rank < 1 gets clamped — defensive against caller
    bugs without silently producing weird values."""
    assert _directness_from_rank(0, 5) == pytest.approx(10.0)   # clamps to rank 1
    assert _directness_from_rank(10, 5) == pytest.approx(2.0)   # clamps to rank 5
    assert _directness_from_rank(-3, 5) == pytest.approx(10.0)  # negatives → rank 1


def test_relative_peer_score_rank_outweighs_higher_roic_at_60pct_blend():
    """The key end-to-end claim of the blend: a peer Gemini ranks #1
    with neutral ROIC should outscore a peer Gemini ranks last with
    much higher ROIC. Captures the user-facing intent ("MSFT is the
    bigger competitor even though GOOGL has higher ROIC").

    Peer A (Gemini #1, equal ROIC, neutral moat):
      financial = 5.0, directness = 10.0
      blended = 0.6×10 + 0.4×5 = 8.0
      score = 8.0 × 1.0 = 8.0  → High
    Peer B (Gemini last, +10pp ROIC, neutral moat):
      financial = 8.33, directness = 2.0
      blended = 0.6×2 + 0.4×8.33 = 4.53
      score = 4.53 × 1.0 = 4.53  → Moderate
    """
    score_top = _relative_peer_score(
        peer_roic=0.15, focal_roic=0.15, peer_moat_avg=5.0,
        gemini_rank=1, n_peers=5,
    )
    score_last = _relative_peer_score(
        peer_roic=0.25, focal_roic=0.15, peer_moat_avg=5.0,
        gemini_rank=5, n_peers=5,
    )
    assert score_top is not None and score_last is not None
    assert score_top > score_last
    assert score_top == pytest.approx(8.0, abs=0.05)
    assert score_last == pytest.approx(4.53, abs=0.05)
    assert score_top >= 7.0    # High threat
    assert score_last < 7.0    # Moderate


def test_build_competitors_uses_relative_path_when_roic_present():
    """End-to-end: when both focal and peer have ROIC, _build_competitors
    uses the ROIC-relative path with moat-as-multiplier. Peer matches
    focal on ROIC with neutral moat → ~5.0 score → "moderate" threat,
    even when the peer's sector-relative absolute composite would have
    produced a much higher number."""
    peers = [
        {**_peer("PEER", "Peer Co", 100_000_000_000), "sector": "Technology"},
    ]
    # Peer crushes sector medians on op_margin/ROE/growth — would score
    # ~10 on the absolute path. But ROIC matches focal, so the relative
    # path should anchor at 5.0 with neutral moat.
    ratios = {
        "PEER": {
            "operatingProfitMargin": 0.40,
            "returnOnEquity": 0.35,
            "revenueGrowth": 0.20,
            "returnOnCapitalEmployed": 0.15,
        },
    }
    medians = {
        "Technology": {"operating_margin": 0.10, "roe": 0.10, "revenue_yoy": 5.0},
    }
    out = _build_competitors(
        my_ticker="FOCAL",
        my_profile={"sector": "Technology"},
        my_ratios=[{
            "operatingProfitMargin": 0.10, "returnOnEquity": 0.10,
            "returnOnCapitalEmployed": 0.15,
        }],
        my_revenue_growth=5.0,
        peer_profiles=peers, peer_ratios=ratios,
        sector_medians_by_sector=medians,
        peer_moats={},  # cache miss → neutral
    )
    assert len(out) == 1
    assert out[0]["competitive_score"] == pytest.approx(5.0, abs=0.1)
    assert out[0]["threat_level"] == "moderate"


def test_build_competitors_falls_back_to_absolute_when_focal_roic_missing():
    """If focal lacks ROIC, every peer scores via the absolute composite
    regardless of whether the peer has ROIC. Peer is dropped only if
    both paths come back None."""
    peers = [_peer("MSFT", "Microsoft", 3_000_000_000_000)]
    ratios = {
        "MSFT": {
            "operatingProfitMargin": 0.35,
            "returnOnEquity": 0.30,
            "revenueGrowth": 0.12,
            "returnOnCapitalEmployed": 0.20,  # peer has ROIC
        },
    }
    # Focal has op_margin/ROE/growth but NO ROIC → relative path returns
    # None for every peer, absolute path takes over.
    out = _build_competitors(
        my_ticker="ORCL",
        my_profile={"mktCap": 800_000_000_000},
        my_ratios=[{"operatingProfitMargin": 0.30, "returnOnEquity": 0.25}],
        my_revenue_growth=10.0,
        peer_profiles=peers, peer_ratios=ratios,
    )
    assert len(out) == 1
    # MSFT scores high on the absolute path against generic bands.
    assert out[0]["competitive_score"] > 0.0


def test_build_competitors_peer_moats_amplify_threat_score():
    """End-to-end: two peers with identical ROIC delta vs focal and
    identical neutral directness (no Gemini ranks passed). The one with
    higher cached moat should score higher because the durability
    multiplier scales up its threat score.

    Math (new 15pp scale, 60/40 blend, neutral directness):
      financial   = 5 + (5/15)×5 = 6.67
      directness  = 5.0 (neutral, no rank)
      blended     = 0.6×5.0 + 0.4×6.67 = 5.67
      MOATY moat=9.0  → mult 1.24 → score ≈ 7.03 (just above 7.0 High)
      NOMOAT moat=2.0 → mult 0.82 → score ≈ 4.65 (Moderate)
    """
    peers = [
        _peer("MOATY",   "Moaty Co",   100_000_000_000),
        _peer("NOMOAT",  "No Moat Co", 100_000_000_000),
    ]
    # Both peers beat focal by +5pp ROIC.
    ratios = {
        "MOATY":  {"returnOnCapitalEmployed": 0.20},
        "NOMOAT": {"returnOnCapitalEmployed": 0.20},
    }
    out = _build_competitors(
        my_ticker="FOCAL", my_profile={"mktCap": 800_000_000_000},
        my_ratios=[{"returnOnCapitalEmployed": 0.15}],
        my_revenue_growth=None,
        peer_profiles=peers, peer_ratios=ratios,
        peer_moats={"MOATY": 9.0, "NOMOAT": 2.0},
    )
    scores = {c["ticker"]: c["competitive_score"] for c in out}
    assert scores["MOATY"] > scores["NOMOAT"]
    assert scores["MOATY"] >= 7.0  # high threat under new threshold
    assert scores["NOMOAT"] < 7.0  # not high


def test_build_competitors_gemini_rank_shifts_order():
    """End-to-end: two peers identical on ROIC, moat, mkt cap. The one
    Gemini ranks #1 should score higher than the one ranked last —
    captures the user-facing fix where MSFT (Gemini's #1 for ORCL)
    must lead even when GOOGL has higher ROIC.
    """
    peers = [
        _peer("TOP",  "Top Pick",  100_000_000_000),
        _peer("LAST", "Last Pick", 100_000_000_000),
    ]
    # Identical ROIC vs focal (equal financial score = 5.0).
    ratios = {
        "TOP":  {"returnOnCapitalEmployed": 0.15},
        "LAST": {"returnOnCapitalEmployed": 0.15},
    }
    out = _build_competitors(
        my_ticker="FOCAL", my_profile={"mktCap": 800_000_000_000},
        my_ratios=[{"returnOnCapitalEmployed": 0.15}],
        my_revenue_growth=None,
        peer_profiles=peers, peer_ratios=ratios,
        peer_moats={"TOP": 5.0, "LAST": 5.0},
        peer_ranks={"TOP": 1, "LAST": 5},
        n_total_peers=5,
    )
    scores = {c["ticker"]: c["competitive_score"] for c in out}
    # TOP: directness=10, financial=5, blended=7, moat=1.0 → 7.0 High
    # LAST: directness=2, financial=5, blended=3.2, moat=1.0 → 3.2 Mod
    assert scores["TOP"] > scores["LAST"]
    assert scores["TOP"] >= 7.0
    assert scores["LAST"] < 7.0
    # Output sorts by score desc, so TOP renders first on iOS.
    assert out[0]["ticker"] == "TOP"


def test_build_competitors_sector_relative_scoring_uses_passed_medians():
    """When `sector_medians_by_sector` is supplied, each peer is scored
    against ITS OWN sector's medians (not the focal's). A peer in a
    weak sector that beats its sector by a lot can outscore a peer in
    a strong sector that's average for theirs."""
    peers = [
        # Strong peer in Technology (median op_margin 25%, roe 20%)
        {**_peer("STRONG_TECH", "Strong Tech", 100_000_000_000), "sector": "Technology"},
        # Average peer in Consumer (median op_margin 8%, roe 12%) —
        # peer is at sector median = score ~5
        {**_peer("AVG_CONSUMER", "Avg Consumer", 100_000_000_000), "sector": "Consumer Cyclical"},
    ]
    ratios = {
        "STRONG_TECH":  {"operatingProfitMargin": 0.45, "returnOnEquity": 0.40, "revenueGrowth": 0.20},
        "AVG_CONSUMER": {"operatingProfitMargin": 0.08, "returnOnEquity": 0.12, "revenueGrowth": 0.10},
    }
    medians = {
        "Technology":        {"operating_margin": 0.25, "roe": 0.20, "revenue_yoy": 10.0},
        "Consumer Cyclical": {"operating_margin": 0.08, "roe": 0.12, "revenue_yoy": 10.0},
    }
    # Focal has no mktCap → floor falls back to the $5B absolute, so
    # the $100B peers easily survive.
    out = _build_competitors(
        my_ticker="AAPL", my_profile={},
        my_ratios=[], my_revenue_growth=None,
        peer_profiles=peers, peer_ratios=ratios,
        sector_medians_by_sector=medians,
    )
    scores = {c["ticker"]: c["competitive_score"] for c in out}
    # STRONG_TECH beats its sector median substantially → high score
    assert scores["STRONG_TECH"] >= 8.0
    # AVG_CONSUMER sits AT its sector medians → near 5.0
    assert 4.5 <= scores["AVG_CONSUMER"] <= 5.5


def test_build_competitors_focal_growth_does_not_clamp_at_50():
    """The previous bug: `my_revenue_growth` (already in percent form)
    was multiplied by 100 again inside `_build_competitors`, pushing
    the focal's growth contribution to the clamp ceiling and inflating
    its raw score — which then forced every peer to "Low" threat. The
    fix removes that ×100; growth of 15% should pass through unchanged
    and result in at least one peer earning a non-"Low" threat."""
    peers = [
        _peer("STRONG", "Strong Co", 100_000_000_000),
    ]
    ratios = {
        # Strong peer easily exceeds sector medians on all three metrics
        "STRONG": {"operatingProfitMargin": 0.40, "returnOnEquity": 0.35, "revenueGrowth": 0.20},
    }
    medians = {
        "Technology": {"operating_margin": 0.20, "roe": 0.15, "revenue_yoy": 10.0},
    }
    # Focal at sector median (would score 5.0). If the old bug were
    # back, focal_score would inflate to ~10 and the peer at ~8 would
    # show "low" threat (delta = 8 - 10 = -2). No mktCap on focal so
    # the floor falls to the $5B absolute and the peer survives.
    out = _build_competitors(
        my_ticker="AAPL",
        my_profile={"sector": "Technology"},
        my_ratios=[{"operatingProfitMargin": 0.20, "returnOnEquity": 0.15}],
        my_revenue_growth=10.0,   # already percent
        peer_profiles=[{**peers[0], "sector": "Technology"}],
        peer_ratios=ratios,
        sector_medians_by_sector=medians,
    )
    # Single strong peer should be "high" threat, not "low".
    assert out[0]["threat_level"] == "high"


def test_build_competitors_sorted_by_competitive_score_desc():
    """The output list is sorted by competitive_score desc — the
    strongest threat renders first, matching the visual hierarchy on
    iOS."""
    peers = [
        _peer("WEAK",   "Weak Co",   100_000_000_000),
        _peer("MID",    "Mid Co",    100_000_000_000),
        _peer("STRONG", "Strong Co", 100_000_000_000),
    ]
    ratios = {
        "STRONG": {"operatingProfitMargin": 0.40, "returnOnEquity": 0.35, "revenueGrowth": 0.20},
        "MID":    {"operatingProfitMargin": 0.20, "returnOnEquity": 0.15, "revenueGrowth": 0.10},
        "WEAK":   {"operatingProfitMargin": 0.05, "returnOnEquity": 0.03, "revenueGrowth": 0.02},
    }
    out = _build_competitors(
        my_ticker="AAPL", my_profile={},
        my_ratios=[], my_revenue_growth=None,
        peer_profiles=peers, peer_ratios=ratios,
    )
    tickers_in_order = [c["ticker"] for c in out]
    assert tickers_in_order == ["STRONG", "MID", "WEAK"]


def test_build_competitors_emits_zero_market_share_for_schema_compat():
    """Market Share is no longer rendered on iOS, but the DTO field is
    kept in the schema for backwards compatibility with cached
    reports. Backend always emits 0.0."""
    peers = [_peer("MSFT", "Microsoft", 3_000_000_000_000)]
    out = _build_competitors(
        my_ticker="AAPL", my_profile={}, my_ratios=[],
        my_revenue_growth=None, peer_profiles=peers,
        peer_ratios=_default_ratios_for(peers),
    )
    assert all(c["market_share_percent"] == 0.0 for c in out)


# ── PR 3: TAM overlay (AI extraction → market_dynamics) ───────────────


def _md_with_zero_tam() -> dict:
    """Fresh market_dynamics dict in the deterministic-default state
    (TAM=0, no source quote, no source label) — the input shape
    `_apply_tam_source` operates on."""
    return {
        "industry": "Software",
        "concentration": "oligopoly",
        "cagr_5yr": 12.5,
        "current_tam": 0.0,
        "future_tam": 0.0,
        "current_year": "2026",
        "future_year": "2031",
        "lifecycle_phase": "secular_growth",
        "tam_source_quote": None,
        "tam_source_label": None,
        "source_grain": None,
        "tam_scope": None,
    }


def test_apply_tam_ai_quote_wins_when_provided():
    """The happy path: AI returns a positive TAM AND a verbatim source
    quote → both numbers and the "Earnings call quote" label land on
    market_dynamics. AI quote is highest priority — beats any FRED
    proxy that was passed in."""
    md = _md_with_zero_tam()
    _apply_tam_source(md, {
        "current_tam": 150_000_000_000,
        "future_tam": 300_000_000_000,
        "future_year": "2030",
        "tam_source_quote": "We see a $150B addressable market today expanding to $300B by 2030.",
    }, None)
    # Normalized to BILLIONS (raw USD ÷ 1e9) — the unit the schema + iOS expect.
    # (Storing raw dollars is what produced "$100000000000.0T" on iOS.)
    assert md["current_tam"] == 150.0
    assert md["future_tam"] == 300.0
    assert md["future_year"] == "2030"
    assert "150B addressable market" in md["tam_source_quote"]
    assert md["tam_source_label"] == "Earnings call quote"


def test_apply_tam_partial_ai_quote_falls_back_to_dossier():
    """The reported Moat bug: AI extracts a future TAM ("$3T by 2030") but NO
    current figure. Applied alone that renders "$0B → $3T" and the CAGR cell
    goes "—" (the old early `return` skipped the dossier). A one-sided AI quote
    must now fall through to the industry dossier, which supplies a COMPLETE
    current+future pair AND the CAGR."""
    from app.services.industry_dossier_service import IndustryDossier

    md = _md_with_zero_tam()
    md["cagr_5yr"] = None        # sector_aggregates produced nothing
    md["current_tam"] = 0.0
    # Industry grain: only an industry-specific dossier is shown (a sector-grain
    # one is hidden — test_apply_tam_hides_broad_dossier_tam_and_cagr).
    dossier = IndustryDossier(
        current_tam=1700.0, future_tam=2100.0,
        current_year="2024", future_year="2029",
        source_label="BEA Information Sector GDP (via FRED)",
        cagr_5y_pct=4.3,
        industry="Software - Infrastructure", sector="Technology",
        concentration_label="oligopoly", source_grain="industry",
    )
    _apply_tam_source(md, {
        # Only a future figure + a quote — no current_tam (the bug input).
        "future_tam": 3_000_000_000_000,
        "future_year": "2030",
        "tam_source_quote": "We see a $3 trillion TAM by 2030.",
    }, dossier)
    # The half AI quote is rejected; the dossier's complete pair wins.
    assert md["current_tam"] == 1700.0      # not $0B
    assert md["future_tam"] == 2100.0       # not the AI's lone $3T
    assert md["cagr_5yr"] == 4.3            # not "—"
    assert md["tam_source_label"] == "BEA Information Sector GDP (via FRED)"
    assert md["tam_source_quote"] is None   # the one-sided AI quote was NOT used


def test_apply_tam_dossier_cagr_applies_even_when_ai_tam_wins():
    """A COMPLETE AI TAM quote wins the TAM PAIR, but the dossier's CAGR must
    STILL fill the cagr cell — previously the AI path returned early and the
    CAGR rendered "—" whenever AI quoted a TAM."""
    from app.services.industry_dossier_service import IndustryDossier

    md = _md_with_zero_tam()
    md["cagr_5yr"] = None        # sector_aggregates produced nothing
    dossier = IndustryDossier(
        current_tam=1700.0, future_tam=2100.0,
        current_year="2024", future_year="2029",
        source_label="BEA Information Sector GDP (via FRED)",
        cagr_5y_pct=6.5,
        industry="Software - Infrastructure", sector="Technology",
        source_grain="industry",
    )
    _apply_tam_source(md, {
        "current_tam": 150_000_000_000,
        "future_tam": 300_000_000_000,
        "tam_source_quote": "We see a $150B market today expanding to $300B.",
    }, dossier)
    assert md["current_tam"] == 150.0                       # AI pair won the TAM
    assert md["future_tam"] == 300.0
    assert md["tam_source_label"] == "Earnings call quote"
    assert md["cagr_5yr"] == 6.5                            # dossier CAGR still applied


def test_apply_tam_scope_from_dossier_us_and_global():
    """The report labels a MEASURED industry TAM with its scope (Census/FRED dossiers
    are 'us'). A complete AI earnings-call quote carries no scope (2026-10-22)."""
    from app.services.industry_dossier_service import IndustryDossier

    def _dossier(scope: str) -> IndustryDossier:
        return IndustryDossier(
            current_tam=1700.0, future_tam=2100.0,
            current_year="2024", future_year="2029",
            source_label="src", cagr_5y_pct=4.3,
            # A MAPPED industry: a stored row of an unmapped one is hidden (2026-12-10).
            industry="Software - Application", sector="Technology", tam_scope=scope,
        )

    # US dossier (proxy wins the pair) → "us".
    md = _md_with_zero_tam()
    _apply_tam_source(md, {"tam_source_quote": ""}, _dossier("us"))
    assert md["tam_scope"] == "us"

    # Global dossier (proxy wins) → "global".
    md = _md_with_zero_tam()
    _apply_tam_source(md, {"tam_source_quote": ""}, _dossier("global"))
    assert md["tam_scope"] == "global"

    # A complete AI quote wins the PAIR — and gets NO scope (2026-10-22): a company's
    # quote is usually a global addressable market, and with Phase B retired every
    # dossier is 'us', so inheriting it put a false "US" over the company's figure.
    md = _md_with_zero_tam()
    _apply_tam_source(md, {
        "current_tam": 150_000_000_000,
        "future_tam": 300_000_000_000,
        "tam_source_quote": "$150B today to $300B.",
    }, _dossier("us"))
    assert md["current_tam"] == 150.0          # AI pair won
    assert md.get("tam_scope") is None         # ...and carries no "US" prefix

    # No dossier → scope stays unset (iOS shows no pill).
    md = _md_with_zero_tam()
    _apply_tam_source(md, {
        "current_tam": 150_000_000_000,
        "future_tam": 300_000_000_000,
        "tam_source_quote": "$150B to $300B.",
    }, None)
    assert md.get("tam_scope") is None


def test_normalize_ai_tam_billions_converts_and_clamps():
    """The AI returns TAM as raw USD (per the Stage-A prompt); the schema +
    iOS expect BILLIONS. Convert, tolerate an AI that already answered in
    billions, and drop implausible magnitudes so a hallucinated $100T never
    renders as "$100000000000.0T"."""
    # Raw USD → billions.
    assert _normalize_ai_tam_billions(150_000_000_000) == 150.0      # $150B
    assert _normalize_ai_tam_billions(1_500_000_000_000) == 1500.0   # $1.5T
    assert _normalize_ai_tam_billions("75000000000") == 75.0         # string coerced
    # Already in billions (AI deviating from the raw-USD contract) → kept as-is.
    assert _normalize_ai_tam_billions(150) == 150.0
    # Implausible: a hallucinated $100T (the real ORCL Moat bug) → dropped.
    assert _normalize_ai_tam_billions(100_000_000_000_000) is None
    # Non-positive / non-numeric → dropped.
    assert _normalize_ai_tam_billions(0) is None
    assert _normalize_ai_tam_billions(-5) is None
    assert _normalize_ai_tam_billions("abc") is None
    assert _normalize_ai_tam_billions(None) is None


def test_apply_tam_drops_implausible_ai_value():
    """The ORCL Moat bug: a hallucinated $100T future_tam (with a quote) must
    NOT overlay an absurd number — it's dropped so iOS hides the TAM cell
    rather than showing "$100000000000.0T"."""
    md = _md_with_zero_tam()
    _apply_tam_source(md, {
        "current_tam": 0,
        "future_tam": 100_000_000_000_000,   # $100T — implausible
        "tam_source_quote": "A hundred-trillion-dollar opportunity.",
    }, None)
    assert md["current_tam"] == 0.0
    assert md["future_tam"] == 0.0            # dropped, not 100000.0
    assert md["tam_source_label"] is None     # no overlay happened


def test_build_timeline_prices_weekly_frozen_series():
    """The Earnings Timeline price overlay is EMBEDDED (frozen) at generation —
    a WEEKLY close series (last trading day per ISO week) over the timeline's
    ACTUAL years, built from the `historical` the collector already has. Weekly
    (~52 pts/yr) is finer than the earlier monthly downsample for a smoother line.
    (The iOS panel previously fetched /earnings live, leaking today's prices.)"""
    annual_timeline = [
        {"period": "2024", "is_forecast": False},
        {"period": "2025", "is_forecast": False},
        {"period": "2026", "is_forecast": True},   # forecast year — no price
    ]
    historical = {"historical": [
        {"date": "2023-12-29", "close": 100.0},   # before first actual year → dropped
        # ISO week 2 of 2024 (Mon 2024-01-08 … Sun 2024-01-14): latest kept.
        {"date": "2024-01-09", "close": 108.0},   # same ISO week, earlier → not kept
        {"date": "2024-01-12", "close": 110.0},   # latest in its ISO week → kept
        {"date": "2024-01-19", "close": 115.0},   # ISO week 3 → its own point
        {"date": "2025-06-30", "close": 200.0},
    ]}
    pts = _build_timeline_prices(historical, annual_timeline)
    # Oldest-first; pre-2024 dropped; one (latest) close per ISO week.
    assert [p["date"] for p in pts] == ["2024-01-12", "2024-01-19", "2025-06-30"]
    assert [p["price"] for p in pts] == [110.0, 115.0, 200.0]
    # No actual years (forecast-only) or no history → empty.
    assert _build_timeline_prices(historical, [{"period": "2026", "is_forecast": True}]) == []
    assert _build_timeline_prices({}, annual_timeline) == []


def test_build_timeline_prices_spans_to_year_min_when_history_reaches():
    """When the (now ~6y) historical fetch reaches the leftmost actual bar, the
    weekly price line starts in that year — no more gap between the first bar and
    the price line's start."""
    annual_timeline = [
        {"period": "2020", "is_forecast": False},
        {"period": "2021", "is_forecast": False},
        {"period": "2022", "is_forecast": False},
        {"period": "2023", "is_forecast": True},
    ]
    historical = {"historical": [
        {"date": "2019-11-01", "close": 90.0},    # before year_min (2020) → dropped
        {"date": "2020-01-06", "close": 100.0},   # first ISO week of year_min → kept
        {"date": "2021-07-01", "close": 150.0},
        {"date": "2022-07-01", "close": 175.0},
    ]}
    pts = _build_timeline_prices(historical, annual_timeline)
    assert pts, "expected a price series"
    assert int(pts[0]["date"][:4]) == 2020        # line begins at the leftmost bar
    assert all(int(p["date"][:4]) >= 2020 for p in pts)   # nothing before year_min
    assert all(int(p["date"][:4]) <= 2022 for p in pts)   # no forecast-year price leak


def test_build_timeline_prices_new_company_starts_at_first_price():
    """A young/IPO'd name whose price history begins AFTER the earliest declared
    bar year is NOT padded left — the line starts at the first available price."""
    annual_timeline = [
        {"period": "2020", "is_forecast": False},   # year_min, but no price this early
        {"period": "2021", "is_forecast": False},
        {"period": "2022", "is_forecast": False},
    ]
    historical = {"historical": [
        {"date": "2022-03-10", "close": 30.0},      # IPO'd 2022 — nothing before
        {"date": "2022-09-15", "close": 42.0},
    ]}
    pts = _build_timeline_prices(historical, annual_timeline)
    assert pts, "expected a price series"
    assert int(pts[0]["date"][:4]) == 2022          # starts at first trade, not padded to 2020


def test_apply_tam_rejects_number_without_source_quote():
    """No quote → reject the AI-provided number. Primary anti-fabrication
    guard. With no FRED fallback, TAM stays at 0 and label stays None."""
    md = _md_with_zero_tam()
    _apply_tam_source(md, {
        "current_tam": 999_000_000_000,
        "future_tam": 0,
        "tam_source_quote": "",
    }, None)
    assert md["current_tam"] == 0.0
    assert md["future_tam"] == 0.0
    assert md["tam_source_quote"] is None
    assert md["tam_source_label"] is None


def test_apply_tam_rejects_zero_or_negative_numbers():
    """Zero/negative TAM with a quote → no overlay (no meaningful value
    to apply). FRED fallback is also None so labels stay None."""
    md = _md_with_zero_tam()
    _apply_tam_source(md, {
        "current_tam": 0,
        "future_tam": -1,
        "tam_source_quote": "We have a market.",
    }, None)
    assert md["current_tam"] == 0.0
    assert md["future_tam"] == 0.0
    assert md["tam_source_label"] is None


def test_apply_tam_handles_string_numbers():
    """Some AI runs return numbers as strings; coerce rather than drop."""
    md = _md_with_zero_tam()
    _apply_tam_source(md, {
        "current_tam": "75000000000",
        "future_tam": "120000000000",
        "tam_source_quote": "$75B today, growing to $120B.",
    }, None)
    # Coerced from string AND normalized to billions: "$75B" / "$120B".
    assert md["current_tam"] == 75.0
    assert md["future_tam"] == 120.0


def test_apply_tam_ignores_invalid_future_year():
    """`future_year` only updates when AI returned a 4-digit numeric
    string; garbage values don't break the iOS chart's x-axis. (TAM pair is
    complete so the AI path activates — a one-sided pair is rejected.)"""
    md = _md_with_zero_tam()
    _apply_tam_source(md, {
        "current_tam": 50_000_000_000,
        "future_tam": 90_000_000_000,
        "future_year": "soonish",
        "tam_source_quote": "Our market is $50B today, $90B ahead.",
    }, None)
    assert md["current_tam"] == 50.0    # AI pair applied...
    assert md["future_year"] == "2031"  # ...but the garbage future_year is ignored


def test_apply_tam_truncates_long_quotes():
    """Source quotes are capped at 200 chars so the iOS attribution
    bubble doesn't become a wall of text."""
    md = _md_with_zero_tam()
    long_quote = "x" * 500
    _apply_tam_source(md, {
        "current_tam": 10_000_000_000,
        "future_tam": 20_000_000_000,
        "tam_source_quote": long_quote,
    }, None)
    assert len(md["tam_source_quote"]) == 200


def test_apply_tam_no_op_when_both_sources_missing():
    """No AI input + no FRED fallback → no mutations. Defensive against
    the AI returning null `market_dynamics` (valid per Stage A prompt
    when the transcript was unavailable)."""
    md = _md_with_zero_tam()
    snapshot = dict(md)
    _apply_tam_source(md, None, None)
    assert md == snapshot
    _apply_tam_source(md, {}, None)
    assert md == snapshot
    _apply_tam_source(md, "not a dict", None)  # type: ignore[arg-type]
    assert md == snapshot


def test_apply_tam_falls_back_to_industry_proxy_when_ai_has_no_quote():
    """When AI didn't extract a transcript quote, the industry proxy
    fills in — TAM numbers come from the source's data, label attributes
    it so users know it's a proxy, not company TAM."""
    from app.services.industry_tam_service import IndustryTAM

    md = _md_with_zero_tam()
    md["cagr_5yr"] = None     # simulate empty sector_aggregates
    proxy = IndustryTAM(
        current_tam=1700.0,
        future_tam=2100.0,
        current_year="2024",
        future_year="2029",
        source_label="BEA Information Sector GDP (via FRED)",
        cagr_5y_pct=4.3,
    )
    _apply_tam_source(md, {"tam_source_quote": ""}, proxy)
    assert md["current_tam"] == 1700.0
    assert md["future_tam"] == 2100.0
    assert md["current_year"] == "2024"
    assert md["future_year"] == "2029"
    assert "BEA Information Sector" in md["tam_source_label"]
    assert md["cagr_5yr"] == 4.3


def test_apply_tam_preserves_sector_cagr_over_industry_proxy_cagr():
    """When sector_aggregates already produced a CAGR (highest trust —
    S&P 500-derived), the industry proxy's CAGR must NOT overwrite it."""
    from app.services.industry_tam_service import IndustryTAM

    md = _md_with_zero_tam()
    md["cagr_5yr"] = 12.5     # sector_aggregates already set this
    proxy = IndustryTAM(
        current_tam=1700.0,
        future_tam=2100.0,
        current_year="2024",
        future_year="2029",
        source_label="BEA Information Sector GDP (via FRED)",
        cagr_5y_pct=4.3,      # would lose to sector value
    )
    _apply_tam_source(md, {"tam_source_quote": ""}, proxy)
    assert md["cagr_5yr"] == 12.5    # untouched


def test_apply_tam_promotes_lifecycle_to_secular_growth_on_high_industry_cagr():
    """When industry proxy CAGR > 15% and lifecycle was the "mature"
    default, promote to "secular_growth" so the UI reflects the tailwind."""
    from app.services.industry_tam_service import IndustryTAM

    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    md["lifecycle_phase"] = "mature"
    proxy = IndustryTAM(
        current_tam=1156.0,
        future_tam=2267.0,
        current_year="2023",
        future_year="2028",
        source_label="US Census AIES — Electronic shopping (NAICS 4541)",
        cagr_5y_pct=14.4,   # below 15% threshold → stays mature
    )
    _apply_tam_source(md, {"tam_source_quote": ""}, proxy)
    assert md["lifecycle_phase"] == "mature"   # 14.4% < 15% cutoff

    md["lifecycle_phase"] = "mature"
    md["cagr_5yr"] = None
    proxy_fast = IndustryTAM(
        current_tam=100.0,
        future_tam=200.0,
        current_year="2023",
        future_year="2028",
        source_label="test",
        cagr_5y_pct=18.0,   # clears the 15% threshold
    )
    _apply_tam_source(md, {"tam_source_quote": ""}, proxy_fast)
    assert md["lifecycle_phase"] == "secular_growth"


def test_apply_tam_promotes_lifecycle_to_declining_on_negative_industry_cagr():
    """Negative industry CAGR + default 'mature' lifecycle → 'declining'."""
    from app.services.industry_tam_service import IndustryTAM

    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    md["lifecycle_phase"] = "mature"
    shrinking = IndustryTAM(
        current_tam=50.0,
        future_tam=40.0,
        current_year="2023",
        future_year="2028",
        source_label="test",
        cagr_5y_pct=-4.0,
    )
    _apply_tam_source(md, {"tam_source_quote": ""}, shrinking)
    assert md["lifecycle_phase"] == "declining"


def test_apply_tam_does_not_override_emerging_lifecycle():
    """`emerging` (set by low-constituent-count signal) outranks the
    CAGR-based promotion. A new niche with 3 public players stays
    'emerging' even if its CAGR is rocketing."""
    from app.services.industry_tam_service import IndustryTAM

    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    md["lifecycle_phase"] = "emerging"
    rocket = IndustryTAM(
        current_tam=10.0, future_tam=25.0,
        current_year="2023", future_year="2028",
        source_label="test", cagr_5y_pct=20.0,
    )
    _apply_tam_source(md, {"tam_source_quote": ""}, rocket)
    assert md["lifecycle_phase"] == "emerging"


# ── Industry dossier overlay (replaces FRED/Census live path) ─────────


def test_apply_tam_writes_source_grain_from_dossier():
    """The dossier carries `source_grain` ('industry' | 'sector' |
    'all_industry'). An industry-grain dossier is shown and its grain surfaced;
    a sector-grain one is HIDDEN entirely (owner decision 2026-10-01 — no TAM,
    no grain, no label). Plain `IndustryTAM` (no dossier) → grain unset."""
    from app.services.industry_dossier_service import IndustryDossier
    from app.services.industry_tam_service import IndustryTAM

    # Industry-grain dossier → 'industry' (no chip on iOS).
    md = _md_with_zero_tam()
    dossier = IndustryDossier(
        current_tam=526.0, future_tam=820.0,
        current_year="2023", future_year="2028",
        source_label="US Census AIES — Software publishers (NAICS 5112)",
        cagr_5y_pct=9.2,
        industry="Software - Infrastructure",
        sector="Technology",
        source_grain="industry",
    )
    _apply_tam_source(md, {"tam_source_quote": ""}, dossier)
    assert md["source_grain"] == "industry"

    # Sector-grain (fallback) → 'sector' (iOS shows chip).
    md2 = _md_with_zero_tam()
    sector_dossier = IndustryDossier(
        current_tam=1700.0, future_tam=2100.0,
        current_year="2023", future_year="2028",
        source_label="BEA Information sector GDP — broader than X",
        cagr_5y_pct=4.3,
        industry="Some Niche Industry",
        sector="Technology",
        source_grain="sector",
    )
    _apply_tam_source(md2, {"tam_source_quote": ""}, sector_dossier)
    assert md2["source_grain"] is None
    assert md2["current_tam"] == 0.0
    assert md2["tam_source_label"] is None

    # Plain IndustryTAM (live-path fallback) → leaves source_grain unset.
    md3 = _md_with_zero_tam()
    plain = IndustryTAM(
        current_tam=1700.0, future_tam=2100.0,
        current_year="2024", future_year="2029",
        source_label="FRED", cagr_5y_pct=4.3,
    )
    _apply_tam_source(md3, {"tam_source_quote": ""}, plain)
    assert md3.get("source_grain") is None  # unset → iOS treats as no warning


def test_apply_tam_dossier_concentration_overrides_peer_derived():
    """When the dossier carries `concentration_label` (computed weekly
    from ALL constituents in the industry), it must override whatever
    `_build_market_dynamics` set from the focal ticker's top-5 peers —
    the industry-wide number is more authoritative."""
    from app.services.industry_dossier_service import IndustryDossier

    md = _md_with_zero_tam()
    md["concentration"] = "oligopoly"     # set by peer-derived earlier
    dossier = IndustryDossier(
        current_tam=100.0, future_tam=120.0,
        current_year="2023", future_year="2028",
        source_label="test", cagr_5y_pct=5.0,
        industry="Foo", sector="Technology",
        concentration_label="fragmented",
        source_grain="industry",
    )
    _apply_tam_source(md, {"tam_source_quote": ""}, dossier)
    assert md["concentration"] == "fragmented"


def test_apply_tam_dossier_lifecycle_overrides_default_mature():
    """Same idea for lifecycle — the dossier's classification (which
    factors industry-wide CAGR + constituent count) wins over the
    `_build_market_dynamics` default. Only non-default ('mature')
    classifications override."""
    from app.services.industry_dossier_service import IndustryDossier

    md = _md_with_zero_tam()
    md["lifecycle_phase"] = "mature"
    dossier = IndustryDossier(
        current_tam=100.0, future_tam=200.0,
        current_year="2023", future_year="2028",
        source_label="test", cagr_5y_pct=18.0,
        industry="Software - Application", sector="Technology",   # mapped (2026-12-10 check)
        lifecycle_phase="secular_growth",
        source_grain="industry",
    )
    _apply_tam_source(md, {"tam_source_quote": ""}, dossier)
    assert md["lifecycle_phase"] == "secular_growth"


# ── Broad stand-ins are hidden (owner decision 2026-10-01, TestFlight PLUG) ──


def _broad_dossier(grain: str, **over):
    from app.services.industry_dossier_service import IndustryDossier

    kw = dict(
        current_tam=2930.1, future_tam=3980.7,
        current_year="2025", future_year="2030",
        source_label="BEA Manufacturing GDP (via FRED) — broader than Airlines",
        cagr_5y_pct=6.3,
        industry="Airlines, Airports & Air Services", sector="Industrials",
        concentration_label="oligopoly", lifecycle_phase="secular_growth",
        source_grain=grain,
    )
    kw.update(over)
    return IndustryDossier(**kw)


@pytest.mark.parametrize("grain", ["sector", "all_industry"])
def test_apply_tam_hides_broad_dossier_tam_and_cagr(grain):
    """A whole-sector GDP stand-in ("Airlines → $2.9T of US manufacturing")
    is not an industry's market size: no TAM, no CAGR, no scope prefix, no
    label — but the dossier's industry-wide CONCENTRATION (from constituents,
    not FRED) still applies."""
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    md["concentration"] = "fragmented"
    md["lifecycle_phase"] = "mature"
    _apply_tam_source(md, {"tam_source_quote": ""}, _broad_dossier(grain))
    assert md["current_tam"] == 0.0
    assert md["future_tam"] == 0.0
    assert md["cagr_5yr"] is None
    assert md["tam_scope"] is None          # no "US - Market Size (TAM) —"
    assert md["tam_source_label"] is None
    assert md["source_grain"] is None
    assert md["lifecycle_phase"] == "mature"  # broad CAGR-derived phase ignored
    assert md["concentration"] == "oligopoly"


def test_apply_tam_broad_dossier_lifecycle_is_never_trusted():
    """A BROAD dossier's phase came from the sector-wide CAGR; the constituent-count
    'emerging' it used to carry is retired (2026-10-09), so no broad phase is applied —
    not even a stored 'emerging'. Mutation: keeping the old 'emerging' exemption."""
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    md["lifecycle_phase"] = "mature"
    _apply_tam_source(md, {"tam_source_quote": ""}, _broad_dossier("sector", lifecycle_phase="emerging"))
    assert md["lifecycle_phase"] == "mature"
    assert md["cagr_5yr"] is None


@pytest.mark.parametrize("tam", [0.0, -5.0, float("nan"), float("inf")])
def test_apply_tam_placeholder_industry_dossier_shows_nothing(tam):
    """The July zero placeholder (or any non-finite TAM) — even labelled
    'industry' — must not set a scope over an empty TAM: that was the tester's
    exact "US - Market Size (TAM) —"."""
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    md["concentration"] = "fragmented"          # so the row's "oligopoly" must be applied
    _apply_tam_source(md, {"tam_source_quote": ""}, _broad_dossier(
        "industry", current_tam=tam, future_tam=0.0, cagr_5y_pct=None,
        source_label="No public data available — FRED/Census unreachable at compute time",
    ))
    assert md["current_tam"] == 0.0
    assert md["cagr_5yr"] is None
    assert md["tam_scope"] is None
    assert md["tam_source_label"] is None
    assert md["concentration"] == "oligopoly"   # still from the row


def test_apply_tam_ai_quote_with_broad_dossier_gets_no_broad_cagr():
    """A complete earnings-call quote still wins the TAM pair, but a broad
    dossier contributes neither CAGR nor scope — it is not about this industry,
    so its "US" says nothing about the quoted figure."""
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    _apply_tam_source(md, {
        "current_tam": 150_000_000_000,
        "future_tam": 300_000_000_000,
        "tam_source_quote": "We see a $150B market today expanding to $300B.",
    }, _broad_dossier("sector"))
    assert md["current_tam"] == 150.0
    assert md["tam_source_label"] == "Earnings call quote"
    assert md["cagr_5yr"] is None
    assert md["tam_scope"] is None


def test_apply_tam_ai_quote_over_placeholder_dossier_gets_no_scope():
    """The July placeholder (TAM 0) under a complete quote: the quote shows, but
    no scope is borrowed from a row that carries no figure."""
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    _apply_tam_source(md, {
        "current_tam": 2_500_000_000_000,
        "future_tam": 5_000_000_000_000,
        "tam_source_quote": "a $2.5 trillion global hydrogen market",
    }, _broad_dossier("all_industry", current_tam=0.0, future_tam=0.0, cagr_5y_pct=None))
    assert md["current_tam"] == 2500.0
    assert md["tam_scope"] is None


def test_apply_tam_industry_census_dossier_shows_tam_cagr_and_scope():
    """PLUG after the fix: Census NAICS 335, industry grain → everything shows."""
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    md["lifecycle_phase"] = "mature"
    _apply_tam_source(md, {"tam_source_quote": ""}, _broad_dossier(
        "industry", current_tam=195.0, future_tam=270.9,
        current_year="2024", future_year="2029", cagr_5y_pct=6.8,
        source_label="US Census AIES — Electrical equipment, appliance, and component manufacturing (NAICS 335)",
        industry="Electrical Equipment & Parts", lifecycle_phase="mature",
    ))
    assert md["current_tam"] == 195.0
    assert md["future_tam"] == 270.9
    assert md["cagr_5yr"] == 6.8
    assert md["tam_scope"] == "us"
    assert md["source_grain"] == "industry"
    assert md["tam_source_label"].startswith("US Census AIES")
    assert md["concentration"] == "oligopoly"


def test_apply_tam_nan_cagr_on_industry_dossier_is_not_surfaced():
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    _apply_tam_source(md, {"tam_source_quote": ""}, _broad_dossier(
        "industry", current_tam=195.0, future_tam=270.9, cagr_5y_pct=float("nan"),
    ))
    assert md["current_tam"] == 195.0
    assert md["cagr_5yr"] is None


def test_dossier_classification_helpers_match_collector_thresholds():
    """`industry_dossier_service.classify_concentration` /
    `classify_lifecycle` are local mirrors of the collector helpers — pin
    parity so the two paths can't silently diverge."""
    from app.services.industry_dossier_service import (
        classify_concentration as ds_concentration,
        classify_lifecycle as ds_lifecycle,
    )
    from app.services.agents.ticker_report_data_collector import (
        _classify_concentration as collector_concentration,
        _classify_lifecycle as collector_lifecycle,
    )

    # Concentration is MARKET-CAP based, so high concentration caps at
    # oligopoly (monopoly/duopoly are reserved for real share data). Parity is
    # what this test pins: both mirrors must agree on every case.
    cases = [
        (55.0, 80.0, 2200.0),   # high cap conc → oligopoly (capped, not monopoly)
        (35.0, 75.0, 1800.0),   # high cap conc → oligopoly (capped, not duopoly)
        (20.0, 35.0, 1600.0),   # oligopoly (HHI >= 1500)
        (10.0, 18.0, 800.0),    # fragmented
    ]
    for top1, top2, hhi in cases:
        assert ds_concentration(top1, top2, hhi) == collector_concentration(top1, top2, hhi)

    # Lifecycle: secular_growth / declining / mature, from growth alone — a constituent
    # count (still accepted for old callers) changes nothing (2026-10-09).
    for cagr, n in [(None, 3), (None, 10), (20.0, 10), (-2.0, 10), (8.0, 10), (20.0, 1),
                    (15.0, 2), (0.0, 4)]:
        assert ds_lifecycle(cagr, n) == collector_lifecycle(cagr, n) == ds_lifecycle(cagr)
    assert ds_lifecycle(None, 3) == "mature" and ds_lifecycle(20.0, 1) == "secular_growth"
    assert "emerging" not in {ds_lifecycle(c, n) for c in (None, -5.0, 3.0, 40.0)
                              for n in (0, 1, 2, 3, 4, 5, 100)}

    # ±1%/yr dead band (owner decision 2026-10-22): |CAGR| < 1 is flat → mature; -1.0
    # itself is declining. Both mirrors must give the banded label on every boundary.
    banded = [
        (-0.2, "mature"), (-0.99, "mature"), (-0.96, "mature"), (-0.0, "mature"),
        (0.0, "mature"), (0.99, "mature"), (-1.0, "declining"), (-1.04, "declining"),
        (-4.0, "declining"), (14.99, "mature"), (15.0, "mature"), (15.01, "secular_growth"),
        (float("nan"), "mature"), (float("inf"), "mature"), (float("-inf"), "mature"),
        (None, "mature"),
    ]
    for cagr, want in banded:
        assert ds_lifecycle(cagr) == collector_lifecycle(cagr) == want, (cagr, want)


def test_apply_tam_legacy_promotion_uses_the_dead_band():
    """The third lifecycle copy — `_apply_tam_source`'s promotion for a plain IndustryTAM
    (no published lifecycle) — goes through `_classify_lifecycle`, so a flat -0.2% stays
    'mature' while -1.0 and -4.0 still promote to 'declining' (owner decision 2026-10-22)."""
    from app.services.industry_tam_service import IndustryTAM

    def _run(cagr):
        md = _md_with_zero_tam()
        md["cagr_5yr"] = None
        md["lifecycle_phase"] = "mature"
        tam = IndustryTAM(
            current_tam=247.0, future_tam=245.0, current_year="2024",
            future_year="2029", source_label="US Census AIES (NAICS 3364)",
            cagr_5y_pct=cagr,
        )
        _apply_tam_source(md, None, tam)
        return md["lifecycle_phase"]

    assert _run(-0.2) == "mature"
    assert _run(-0.99) == "mature"
    assert _run(-1.0) == "declining"
    assert _run(-4.0) == "declining"
    assert _run(16.0) == "secular_growth"


# ── PR 3: transcript excerpt builder ───────────────────────────────


def test_excerpt_returns_empty_for_empty_transcript():
    assert _extract_tam_relevant_excerpt("") == ""


def test_excerpt_includes_head_chars():
    """First 2K chars are always included — that's where prepared
    remarks live and where TAM is most often quoted."""
    head = "Prepared remarks. " * 200
    tail = "\n\nUnrelated Q&A content. " * 100
    transcript = head + tail
    out = _extract_tam_relevant_excerpt(transcript)
    assert out.startswith("Prepared remarks.")


def test_excerpt_grabs_tam_paragraphs_from_qa():
    """TAM mentions in the Q&A section are pulled into a separate
    block so AI extraction doesn't miss them when the head cap excludes
    that part of the call."""
    head = "Filler. " * 300  # ~2400 chars — exceeds head_chars
    tam_para = (
        "We continue to see our total addressable market growing to "
        "$200B by 2030, up from $80B today."
    )
    transcript = head + "\n\n" + tam_para
    out = _extract_tam_relevant_excerpt(transcript)
    assert "TAM-mention paragraphs" in out
    assert "$200B" in out


def test_excerpt_caps_at_5k_chars():
    """Excerpt must stay below 5K chars total so the Stage A prompt
    budget isn't blown by a long earnings call."""
    transcript = "long content with addressable market mentions. " * 1000
    out = _extract_tam_relevant_excerpt(transcript)
    assert len(out) <= 5000


# ── PR 4: Macro risk factor derivation ────────────────────────────────


def _ind(
    symbol: str,
    change_1m_pct: float | None = None,
    *,
    level: float | None = None,
    change_3m_pct: float | None = None,
) -> dict:
    """Minimal indicator row mirroring `_fetch_macro_indicators` output.

    Post-threat-level-rework: `level` (current price) and
    `change_3m_pct` (3-month window) are the primary signals for VIX
    and oil/gold/DXY respectively. The 1M change remains as a
    fallback for back-compat with older callers.
    """
    return {
        "symbol": symbol,
        "level": level,
        "change_1m_pct": change_1m_pct,
        "change_3m_pct": change_3m_pct,
        "change_1y_pct": None,
        "change_5d_pct": None,
    }


def test_macro_no_indicators_returns_empty():
    """Empty indicator list → empty risk factor list (no fabrication)."""
    assert _build_macro_risk_factors_from_indicators([]) == []


def test_macro_oil_spike_emits_high_severity_energy():
    """Oil up 25% over 3 months → HIGH-severity energy risk (bands
    10/20/35/50 → 25 lands in HIGH)."""
    factors = _build_macro_risk_factors_from_indicators([
        _ind("WTI", change_3m_pct=25.0),
    ])
    assert len(factors) == 1
    f = factors[0]
    assert f["category"] == "energy"
    assert f["severity"] == "high"
    assert f["trend"] == "worsening"
    # Description must include the actual % so iOS users see the source number.
    assert "25.0%" in f["description"] or "25.0" in f["description"]


def test_macro_oil_drop_emits_under_magnitude_band():
    """Oil DOWN 25% is itself a regime event — the magnitude-based
    bands surface it as a risk factor (downside oil shocks signal
    demand collapse / disinflation surprise, both market-moving)."""
    factors = _build_macro_risk_factors_from_indicators([
        _ind("WTI", change_3m_pct=-25.0),
    ])
    assert len(factors) == 1
    assert factors[0]["severity"] == "high"
    assert factors[0]["trend"] == "improving"


def test_macro_oil_small_move_low_severity():
    """3% oil move is normal noise — no card emitted (dead-band)."""
    factors = _build_macro_risk_factors_from_indicators([
        _ind("WTI", change_3m_pct=3.0),
    ])
    assert factors == []


def test_macro_gold_rally_signals_flight_to_safety():
    """Gold up 5% over 3 months → flight-to-safety, currency category."""
    factors = _build_macro_risk_factors_from_indicators([
        _ind("GOLD", change_3m_pct=5.0),
    ])
    assert any(f["category"] == "currency" for f in factors)


def test_macro_gold_quiet_does_not_emit():
    """Sub-3% 3M gold move is too quiet to justify a card."""
    factors = _build_macro_risk_factors_from_indicators([
        _ind("GOLD", change_3m_pct=1.0),
    ])
    assert factors == []


def test_macro_copper_factor_is_gone_and_stays_gone():
    """"Industrial Demand Weakness" was REMOVED, not re-pointed.

    FMP 402s `HGUSD` and copper's only entitled proxies are futures-based, whose roll
    drag makes them a different asset (measured: CPER +11pp vs copper over 5.5 years;
    the same structure gives USO +202pp vs WTI and UNG −70pp vs Henry Hub). FRED's
    copper series is monthly, IMF-copyrighted and ~2 months stale.

    This asserts the DROP rather than deleting the tests, so re-adding a copper card on
    a lying proxy fails the build instead of passing silently."""
    for row in (_ind("HGUSD", change_1m_pct=-10.0), _ind("CPER", change_1m_pct=-10.0)):
        assert _build_macro_risk_factors_from_indicators([row]) == []

    import inspect
    from app.services.agents import ticker_report_data_collector as M

    src = "\n".join(
        l for l in inspect.getsource(M._build_macro_risk_factors_from_indicators).splitlines()
        if not l.strip().startswith("#")
    )
    assert "supply_chain" not in src, "the copper/industrial-demand factor is back"


def test_macro_volatility_level_emits_volatility_card():
    """SPY REALIZED volatility at 30 → HIGH-stress regime (bands 11/18.5/28/50).

    The bands moved with the quantity: this used to read the Cboe VIX (implied) at
    16/22/30/40. Realized and implied are not interchangeable — measured correlation on
    levels is only +0.35 — so the bands were percentile-matched against VIXCLS over
    2016→2026 rather than carried across. A VIX-era 32 would now be only 'elevated'."""
    factors = _build_macro_risk_factors_from_indicators([
        _ind("VOL", level=30.0, change_1m_pct=10.0),
    ])
    assert len(factors) == 1
    assert factors[0]["severity"] in ("high", "severe")
    assert factors[0]["category"] == "volatility"


def test_the_volatility_card_never_calls_itself_the_vix():
    """Printing a Cboe index level is display of licensed IP; FRED's VIXCLS reprint
    permission runs to FRED, not to us. The card must name what it actually measured."""
    factors = _build_macro_risk_factors_from_indicators([
        _ind("VOL", level=30.0, change_1m_pct=10.0),
    ])
    desc = factors[0]["description"]
    assert "VIX" not in desc, f"the card still claims to be the VIX: {desc!r}"
    assert "realized" in desc.lower() and "30.0%" in desc


def test_a_calm_realized_reading_emits_nothing():
    """8% realized (the reading on the day this shipped) is below the 11 floor."""
    assert _build_macro_risk_factors_from_indicators([
        _ind("VOL", level=8.0, change_1m_pct=-40.0),
    ]) == []


def test_macro_treasury_yield_jump_emits_rate_risk():
    """10Y Treasury 3-mo move ≥8% trips the FMP-side rate factor."""
    factors = _build_macro_risk_factors_from_indicators([
        _ind("UST10Y", change_3m_pct=10.0),
    ])
    assert any(f["category"] == "interest_rates" for f in factors)


def test_macro_dollar_strength_signals_translation_drag():
    """Broad dollar up 4% over 3 months → multinational FX risk.

    Bands were re-derived for the BROAD trade-weighted index (26 currencies), which is
    less volatile than DXY (6): the old 2/5/8/12 land at the 56.7/93.6/99.8/100.0th
    percentiles here, i.e. the top two tiers become unreachable."""
    factors = _build_macro_risk_factors_from_indicators([
        _ind("USD", change_3m_pct=4.0),
    ])
    assert any(f["category"] == "currency" for f in factors)


def test_macro_indicator_with_missing_change_skipped():
    """Indicator without any change/level fields is silently skipped —
    better than emitting a fake risk."""
    factors = _build_macro_risk_factors_from_indicators([
        {"symbol": "WTI", "level": None, "change_1m_pct": None,
         "change_3m_pct": None, "change_1y_pct": None, "change_5d_pct": None},
    ])
    assert factors == []


def test_macro_full_basket_realistic_scenario():
    """End-to-end: a realistic macro environment produces multiple
    risk factors covering energy, rates, vol — confirming the basket
    fans out across categories rather than collapsing to one."""
    factors = _build_macro_risk_factors_from_indicators([
        _ind("WTI", change_3m_pct=22.0),         # oil bid → HIGH
        _ind("GOLD", change_3m_pct=10.0),        # gold flight → HIGH
        _ind("VOL", level=28.0,                  # realized vol → HIGH band floor
             change_1m_pct=20.0),
        _ind("UST10Y", change_3m_pct=18.0),      # rates higher → HIGH
        _ind("USD", change_3m_pct=6.0),          # dollar stronger → HIGH
        _ind("HGUSD", change_1m_pct=-12.0),      # copper — factor REMOVED, must be inert
        _ind("SIUSD", change_1m_pct=5.0),        # silver — never had a rule
    ])
    # Five live series, and the two retired ones must contribute nothing.
    assert len(factors) == 5, [f["title"] for f in factors]
    assert "supply_chain" not in {f["category"] for f in factors}
    categories = {f["category"] for f in factors}
    assert "energy" in categories
    assert "interest_rates" in categories
    assert "currency" in categories


# ── PR 4: macro factor merge (deterministic wins) ────────────────────


def test_merge_deterministic_factors_kept_first():
    deterministic = [
        {"category": "energy", "title": "Oil Price Pressure", "severity": "high"},
    ]
    ai_factors = [
        {"category": "geopolitical", "title": "Mideast Tensions", "severity": "elevated"},
    ]
    merged = _merge_macro_risk_factors(deterministic, ai_factors)
    assert merged[0]["title"] == "Oil Price Pressure"
    assert any(f["category"] == "geopolitical" for f in merged)


def test_merge_ai_factor_dropped_when_category_overlaps():
    """If the AI returns an `energy` factor and we already have a real
    one, the AI's gets dropped — real numbers win on category collision."""
    deterministic = [
        {"category": "energy", "title": "Oil Price Pressure", "severity": "high"},
    ]
    ai_factors = [
        {"category": "energy", "title": "AI's vague energy take", "severity": "low"},
        {"category": "regulation", "title": "New SEC rules", "severity": "elevated"},
    ]
    merged = _merge_macro_risk_factors(deterministic, ai_factors)
    titles = [f["title"] for f in merged]
    assert "Oil Price Pressure" in titles
    assert "AI's vague energy take" not in titles
    assert "New SEC rules" in titles


def test_merge_caps_at_six_factors():
    """iOS shows up to 6 — the merge must not return more."""
    deterministic = [
        {"category": f"cat_{i}", "title": f"D{i}", "severity": "low"}
        for i in range(4)
    ]
    ai_factors = [
        {"category": f"ai_cat_{i}", "title": f"A{i}", "severity": "low"}
        for i in range(10)
    ]
    merged = _merge_macro_risk_factors(deterministic, ai_factors)
    assert len(merged) == 6


def test_merge_handles_invalid_ai_entries():
    """AI sometimes returns null / non-dict items; those must be skipped
    rather than crashing the merge."""
    deterministic = [
        {"category": "energy", "title": "Oil", "severity": "high"},
    ]
    ai_factors = [
        None,
        "not a dict",
        {"category": "regulation", "title": "OK entry", "severity": "low"},
    ]
    merged = _merge_macro_risk_factors(deterministic, ai_factors)
    titles = [f["title"] for f in merged]
    assert "Oil" in titles
    assert "OK entry" in titles
    assert len(merged) == 2


# ── PR 5: FRED-derived macro risk factors ─────────────────────────────


def _fred(series_id: str, *, latest=None, yoy_pct=None,
          change_6mo_pct=None, change_6mo_relative_pct=None,
          as_of: str = "2026-04-01") -> dict:
    return {
        "series_id": series_id,
        "latest": latest,
        "as_of": as_of,
        "yoy_pct": yoy_pct,
        "change_6mo_pct": change_6mo_pct,
        "change_6mo_relative_pct": change_6mo_relative_pct,
    }


def test_fred_no_indicators_returns_empty():
    """No FRED data → no factors. The macro module then renders only
    FMP-derived and AI factors."""
    assert _build_macro_risk_factors_from_fred([]) == []


def test_fred_cpi_high_emits_severe_inflation():
    """CPI YoY at 5.5% → SEVERE severity under bands (2,3,5,8)."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("CPIAUCSL", latest=315.0, yoy_pct=5.5),
    ])
    assert len(factors) == 1
    f = factors[0]
    assert f["category"] == "inflation"
    assert f["severity"] == "severe"
    assert "5.5%" in f["description"]


def test_fred_cpi_above_target_reads_high():
    """CPI YoY at 3.0% → HIGH under tighter post-rework bands."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("CPIAUCSL", latest=305.0, yoy_pct=3.0),
    ])
    assert factors[0]["severity"] == "high"


def test_fred_cpi_at_target_no_factor():
    """CPI YoY below 2% → no factor (LOW silenced)."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("CPIAUCSL", latest=300.0, yoy_pct=1.8),
    ])
    assert factors == []


def test_fred_fed_funds_rapid_tightening_emits_factor():
    """Fed Funds up 1.5pp in 6 months → HIGH tightening pace factor.
    Note: post-rework also emits a separate level factor when the
    level is itself ≥2%, so we check for any interest_rates with
    worsening trend (the Δ factor)."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("FEDFUNDS", latest=5.25, change_6mo_pct=1.5),
    ])
    rate_factors = [f for f in factors if f["category"] == "interest_rates"]
    assert rate_factors
    assert any(f["trend"] == "worsening" for f in rate_factors)


def test_fred_fed_funds_easing_signals_improving():
    """Fed Funds down 1.5pp in 6mo → Δ factor trend=improving.
    Level factor (4.0% level) also emits at HIGH but with stable
    trend; we look up the Δ-specific factor by title."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("FEDFUNDS", latest=4.0, change_6mo_pct=-1.5),
    ])
    easing = next(f for f in factors if "Easing" in f["title"])
    assert easing["trend"] == "improving"


def test_fred_fed_funds_steady_level_emits_only_level():
    """Sub-0.5pp 6mo move = steady policy → Δ factor silenced; only
    the level-based factor remains (5.25% is in the ELEVATED band)."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("FEDFUNDS", latest=5.25, change_6mo_pct=0.3),
    ])
    # No 'Tightening' / 'Easing' Δ factor; level factor present.
    titles = [f["title"] for f in factors]
    assert not any("Tightening" in t or "Easing" in t for t in titles)
    assert any("Restrictive Policy Rate" in t for t in titles)


def test_fred_yield_curve_inversion_severe():
    """T10Y2Y at -0.45 → SEVERE under reverse bands (1,0.3,-0.3,-1)."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("T10Y2Y", latest=-0.45),
    ])
    assert len(factors) == 1
    assert factors[0]["severity"] == "severe"
    assert factors[0]["category"] == "interest_rates"
    assert "Inverted" in factors[0]["title"]


def test_fred_yield_curve_flattening_high():
    """T10Y2Y at 0.30 → HIGH under reverse bands (≤0.3 trips HIGH)."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("T10Y2Y", latest=0.30),
    ])
    assert factors[0]["severity"] == "high"


def test_fred_yield_curve_normal_no_factor():
    """T10Y2Y > 1.0 → LOW skipped (>1 is the new normal-curve band)."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("T10Y2Y", latest=1.50),
    ])
    assert factors == []


def test_fred_high_10y_yield_emits_factor():
    """10Y at 5.5% → SEVERE long-rate pressure (bands 3/4.5/5.5/7)."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("DGS10", latest=5.50),
    ])
    assert any(f["title"] == "Elevated Long-Term Rates" for f in factors)


def test_fred_low_10y_yield_no_factor():
    """10Y below 3% → no factor (LOW band)."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("DGS10", latest=2.50),
    ])
    assert factors == []


def test_fred_full_macro_environment():
    """End-to-end: simulated stagflation environment produces multiple
    factors covering inflation + rates."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("CPIAUCSL", latest=320.0, yoy_pct=4.5),
        _fred("FEDFUNDS", latest=5.50, change_6mo_pct=1.25),
        _fred("DGS10", latest=5.10),
        _fred("T10Y2Y", latest=-0.30),
    ])
    categories = [f["category"] for f in factors]
    assert "inflation" in categories
    # interest_rates should appear at least once (multiple sources contribute)
    assert categories.count("interest_rates") >= 1
    severities = {f["severity"] for f in factors}
    # yield-curve inversion at -0.3 → SEVERE under reverse bands
    assert "severe" in severities


def test_fred_indicator_with_missing_value_skipped():
    """An indicator with no `latest` and no `yoy_pct` is skipped — better
    than emitting a fake factor with zero values."""
    factors = _build_macro_risk_factors_from_fred([
        _fred("CPIAUCSL"),  # all None
    ])
    assert factors == []


# ── PR 5: FRED + FMP merge under the deterministic-wins rule ──────────


def test_fred_blocks_fmp_yield_curve_when_both_emit():
    """When both FRED (T10Y2Y) and FMP (^TNX) emit interest_rates risks,
    the merge keeps FRED's because it ran through the merge first."""
    fred = _build_macro_risk_factors_from_fred([
        _fred("T10Y2Y", latest=-0.45),
    ])
    fmp = _build_macro_risk_factors_from_indicators([
        _ind("UST10Y", 8.0),
    ])
    merged = _merge_macro_risk_factors(fred, fmp)
    titles = [f["title"] for f in merged]
    assert "Inverted Yield Curve" in titles
    assert "Yield Curve Move" not in titles  # FMP one was de-duped


# ── PR 6: Forecast guidance overlay (anti-fabrication) ────────────────


def _rf_with_defaults() -> dict:
    """Fresh revenue_forecast partial in collector-default state (the
    input shape `_overlay_ai_guidance` operates on)."""
    return {
        "cagr": 12.0,
        "eps_growth": 15.0,
        "management_guidance": "maintained",
        "projections": [],
        "guidance_quote": None,
        "guidance_speaker": None,
        "guidance_period": None,
    }


def test_guidance_overlay_happy_path():
    """AI returned all 4 fields with a real quote → all land verbatim."""
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, {
        "management_guidance": "raised",
        "guidance_quote": "We are raising our full-year revenue outlook to $58-60B.",
        "guidance_speaker": "CFO",
        "guidance_period": "FY 2026",
    })
    assert rf["management_guidance"] == "raised"
    assert "raising our full-year" in rf["guidance_quote"]
    assert rf["guidance_speaker"] == "CFO"
    assert rf["guidance_period"] == "FY 2026"


def test_guidance_overlay_rejects_raised_without_quote():
    """`raised` without a quote is a hallucination — coerce to `maintained`
    and null the attribution. This is the strongest anti-fabrication guard."""
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, {
        "management_guidance": "raised",
        "guidance_quote": None,
        "guidance_speaker": "CFO",
        "guidance_period": "Q3 2026",
    })
    assert rf["management_guidance"] == "maintained"
    assert rf["guidance_quote"] is None
    assert rf["guidance_speaker"] is None
    assert rf["guidance_period"] is None


def test_guidance_overlay_rejects_lowered_with_empty_quote_string():
    """Empty-string quote is treated the same as missing — the iOS
    'lowered' chip would be misleading without a source citation."""
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, {
        "management_guidance": "lowered",
        "guidance_quote": "   ",
        "guidance_speaker": "CEO",
        "guidance_period": "Q4 2025",
    })
    assert rf["management_guidance"] == "maintained"
    assert rf["guidance_quote"] is None
    assert rf["guidance_speaker"] is None


def test_guidance_overlay_rejects_string_null_quote():
    """Some AI runs return the literal string 'null' / 'None' / 'N/A'.
    Treat those as missing rather than letting them flow into the iOS
    quote bubble."""
    for sentinel in ("null", "None", "n/a", "NULL"):
        rf = _rf_with_defaults()
        _overlay_ai_guidance(rf, {
            "management_guidance": "raised",
            "guidance_quote": sentinel,
            "guidance_speaker": "CFO",
        })
        assert rf["management_guidance"] == "maintained"
        assert rf["guidance_quote"] is None


def test_guidance_overlay_truncates_long_quote():
    """Quotes are capped at 280 chars so the iOS bubble doesn't overflow."""
    rf = _rf_with_defaults()
    long_quote = "Something we said. " * 100
    _overlay_ai_guidance(rf, {
        "management_guidance": "raised",
        "guidance_quote": long_quote,
        "guidance_speaker": "CFO",
    })
    assert rf["guidance_quote"] is not None
    assert len(rf["guidance_quote"]) == 280


def test_guidance_overlay_invalid_status_is_not_a_read():
    """AI sometimes invents enum values like 'mixed' / 'cautious'. Those used to
    coerce to "maintained"; an unrecognised answer is no read at all, so it is
    "unknown" — the iOS enum has only 3 valid cases and hides the block on it."""
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, {
        "management_guidance": "cautiously optimistic",
        "guidance_quote": "We are cautiously optimistic about the second half.",
        "guidance_speaker": "CEO",
    })
    assert rf["management_guidance"] == GUIDANCE_UNKNOWN
    assert rf["guidance_quote"] is None
    assert rf["guidance_speaker"] is None


def test_guidance_overlay_normalizes_speaker():
    """Lowercase / whitespace AI output is normalized to the iOS-supported
    speaker labels."""
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, {
        "management_guidance": "raised",
        "guidance_quote": "We are raising our outlook.",
        "guidance_speaker": "  cfo  ",
    })
    assert rf["guidance_speaker"] == "CFO"


def test_guidance_overlay_rejects_unknown_speaker():
    """Speakers outside CFO/CEO/IR are dropped to null. Quote stays;
    the iOS view just hides the speaker line."""
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, {
        "management_guidance": "raised",
        "guidance_quote": "We are raising guidance.",
        "guidance_speaker": "Treasurer",
    })
    assert rf["guidance_quote"] == "We are raising guidance."
    assert rf["guidance_speaker"] is None


@pytest.mark.parametrize("ai_rf", [None, {}, {"guidance_quote": "x"}, "garbage", 7])
def test_guidance_overlay_unknown_when_stage_a_gave_no_stance(ai_rf):
    """Stage A may return a null / empty / keyless `revenue_forecast` even WITH a
    transcript on file (a parse failure, a skipped key). Nothing read it, so the
    stance is "unknown" — never the "maintained" the collector once seeded and the
    old `return` here silently kept (review finding, 2026-09-19)."""
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, ai_rf, transcript_available=True)
    assert rf["management_guidance"] == GUIDANCE_UNKNOWN
    assert rf["guidance_quote"] is None
    assert rf["guidance_speaker"] is None
    assert rf["guidance_period"] is None


def test_an_explicit_maintained_with_a_transcript_is_still_a_read():
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, {"management_guidance": "Maintained"}, transcript_available=True)
    assert rf["management_guidance"] == "maintained"


def test_assemble_report_does_not_coerce_a_missing_stage_a_block():
    """The call site used to pass `ai.get("revenue_forecast") or {}`, turning
    "Stage A never answered" into "Stage A said nothing special" = maintained."""
    import inspect
    from app.services.agents import ticker_report_data_collector as mod
    src = inspect.getsource(mod.TickerReportDataCollector.assemble_report)
    call = src[src.index("_overlay_ai_guidance("):]
    call = call[:call.index(")\n") + 1]
    assert 'ai.get("revenue_forecast")' in call
    assert 'or {}' not in call


def test_stage_a_fallback_seeds_unknown_not_maintained():
    from app.services.agents.narrative_prompts import stage_a_fallback
    assert stage_a_fallback()["revenue_forecast"]["management_guidance"] == GUIDANCE_UNKNOWN


def test_guidance_overlay_period_truncated_at_30_chars():
    """Period strings are capped at 30 chars to keep the iOS attribution
    line a single row."""
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, {
        "management_guidance": "raised",
        "guidance_quote": "We see strength.",
        "guidance_speaker": "CFO",
        "guidance_period": "Fiscal Year 2026 ending December 31, 2026 inclusive",
    })
    assert len(rf["guidance_period"]) == 30


# ── E1 (TestFlight 2026-09-16): no transcript → no stance, ever ─────────────
#
# "Earnings Call Transcripts" is off the Order Form, so `out.transcript` is ""
# on every report. Stage A's "maintained otherwise" default then wrote a
# confident MAINTAINED badge on every report — a constant, not a measurement.


def _ai_raised() -> dict:
    return {
        "management_guidance": "raised",
        "guidance_quote": "We are raising our full-year revenue outlook to $58-60B.",
        "guidance_speaker": "CFO",
        "guidance_period": "FY 2026",
    }


@pytest.mark.parametrize("ai_rf", [
    _ai_raised(),                                   # a full, quoted "raised"
    {"management_guidance": "lowered", "guidance_quote": "We are cutting guidance."},
    {"management_guidance": "maintained"},          # the old default itself
    {},                                             # empty AI dict
    None,                                           # Stage A gave nothing
    "garbage",                                      # wrong type
])
def test_no_transcript_means_unknown_whatever_the_ai_said(ai_rf):
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, ai_rf, transcript_available=False)
    assert rf["management_guidance"] == GUIDANCE_UNKNOWN == "unknown"
    assert rf["guidance_quote"] is None
    assert rf["guidance_speaker"] is None
    assert rf["guidance_period"] is None


def test_with_a_transcript_a_quoted_raise_still_lands():
    """The gate is about the transcript, not the AI: same payload, transcript
    present → the pre-existing behaviour is untouched."""
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, _ai_raised(), transcript_available=True)
    assert rf["management_guidance"] == "raised"
    assert rf["guidance_speaker"] == "CFO"


def test_transcript_available_defaults_to_true_for_existing_callers():
    """Keyword-only with a True default so every existing call keeps its meaning."""
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, _ai_raised())
    assert rf["management_guidance"] == "raised"


def test_the_collector_default_is_unknown_not_maintained():
    """`_build_revenue_forecast_partial` used to seed "maintained" — a stance
    the Stage A fallback path then shipped unread."""
    result = _build_revenue_forecast_partial([], 10.0, 9.5)
    assert result["management_guidance"] == GUIDANCE_UNKNOWN
    assert result["guidance_quote"] is None


def test_assemble_report_passes_the_transcript_gate():
    """The call site must derive the gate from `out.transcript`, and a
    whitespace-only transcript is no transcript."""
    import inspect
    from app.services.agents import ticker_report_data_collector as mod
    src = inspect.getsource(mod.TickerReportDataCollector.assemble_report)
    assert "_overlay_ai_guidance(" in src
    call = src[src.index("_overlay_ai_guidance("):]
    call = call[:call.index(")\n") + 1]
    assert 'transcript_available=bool((out.transcript or "").strip())' in call, call


def test_guidance_overlay_maintained_status_clears_attribution():
    """When AI returns 'maintained' we don't need a quote — but the
    overlay must still null speaker / period so the iOS view doesn't
    show "— CFO, FY 2026" with no actual quote text."""
    rf = _rf_with_defaults()
    _overlay_ai_guidance(rf, {
        "management_guidance": "maintained",
        "guidance_quote": None,
        "guidance_speaker": "CFO",
        "guidance_period": "FY 2026",
    })
    assert rf["management_guidance"] == "maintained"
    assert rf["guidance_quote"] is None
    assert rf["guidance_speaker"] is None
    assert rf["guidance_period"] is None


# ── Persona isolation: collect() must not alias the shared neutral base ──


@pytest.mark.asyncio
async def test_collect_deepcopies_shared_base_across_personas(monkeypatch):
    """Concurrent same-ticker callers share ONE persona-neutral base via the
    ticker-keyed _INFLIGHT dedup. collect() must hand each persona its OWN deep
    copy so an in-place mutation in one persona's assemble_report can never bleed
    into a concurrent persona's report — guards the shallow-`dataclasses.replace`
    aliasing footgun.
    """
    from app.services.agents.ticker_report_data_collector import (
        CollectedTickerData,
        TickerReportDataCollector,
        _AGENT_MAP,
    )

    # One base instance, exactly as the _INFLIGHT future hands to every
    # concurrent first-caller for the same ticker.
    shared_base = CollectedTickerData(
        ticker="AAPL",
        persona_key="warren_buffett",
        profile={"symbol": "AAPL"},
        computed={"roe": 0.5},
        peer_ratios={"MRVL": {"returnOnCapitalEmployed": 0.1}},
        meta={"symbol": "AAPL"},
    )

    async def _fake_get_or_collect(ticker, fetch_fresh, *, paid=False):
        return shared_base

    monkeypatch.setattr(
        "app.services.ticker_data_cache.get_or_collect", _fake_get_or_collect
    )

    collector = TickerReportDataCollector(fmp=object())
    a = await collector.collect("AAPL", "warren_buffett")
    b = await collector.collect("AAPL", "cathie_wood")

    # Persona correctly stamped on each independent copy.
    assert a.persona_key == "warren_buffett"
    assert b.persona_key == "cathie_wood"
    assert a.meta["agent"] == _AGENT_MAP.get("warren_buffett", "buffett")
    assert b.meta["agent"] == _AGENT_MAP.get("cathie_wood", "buffett")

    # Each persona owns its object graph — no aliasing to the base or each other.
    assert a is not shared_base and b is not shared_base
    assert a.peer_ratios is not shared_base.peer_ratios
    assert a.peer_ratios is not b.peer_ratios
    assert a.peer_ratios["MRVL"] is not b.peer_ratios["MRVL"]
    assert a.computed is not b.computed

    # Concrete proof: an in-place write on a nested dict must NOT leak to the shared
    # base or the other persona.
    a.peer_ratios["MRVL"]["source"] = "mutated"
    assert "source" not in shared_base.peer_ratios["MRVL"]
    assert "source" not in b.peer_ratios["MRVL"]


# ── Price-action event index: trading days, not calendar days ────────────────
# `recent_prices` is an EOD series, so it has no weekend/holiday bars. Stepping
# back by calendar days lands ~30% too far into the past, and that index is the
# reference price behind the "% since <event>" headline.


def _trading_days(end: date, n: int) -> list[date]:
    """`n` weekdays ending at `end` (inclusive), oldest-first — the shape
    `_compute_metrics` builds for `recent_price_dates`."""
    out: list[date] = []
    d = end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    out.reverse()
    return out


def test_index_for_date_uses_the_trading_day_series_not_calendar_arithmetic():
    """An event 42 calendar days back is ~30 sessions back — not 42 bars back."""
    end = date(2026, 8, 14)              # a Friday
    dates = _trading_days(end, 60)
    prices = [100.0 + i for i in range(60)]
    target = date(2026, 7, 6)            # 39 calendar days before `end`

    idx = _index_for_date(target, end, prices, dates)

    assert dates[idx] <= target, "must land at or before the event date"
    assert idx + 1 >= len(dates) or dates[idx + 1] > target, "must be the LAST such bar"
    # The calendar fallback would have said 60 - 39 - 1 = 20; the true session is later.
    assert idx > 20


def test_index_for_date_lands_on_the_last_close_at_or_before_a_weekend_event():
    """News published on a Saturday resolves to Friday's bar, not Monday's."""
    end = date(2026, 8, 14)
    dates = _trading_days(end, 30)
    prices = [10.0] * 30
    saturday = date(2026, 8, 8)

    idx = _index_for_date(saturday, end, prices, dates)

    assert dates[idx] == date(2026, 8, 7)   # the Friday before


def test_index_for_date_clamps_below_the_first_bar():
    """An event older than the whole series clamps to index 0, never negative."""
    end = date(2026, 8, 14)
    dates = _trading_days(end, 10)
    prices = [1.0] * 10

    assert _index_for_date(date(2020, 1, 1), end, prices, dates) == 0


def test_index_for_date_on_todays_bar_is_the_last_index():
    end = date(2026, 8, 14)
    dates = _trading_days(end, 10)
    prices = [1.0] * 10

    assert _index_for_date(end, end, prices, dates) == 9


def test_index_for_date_falls_back_to_calendar_math_without_dates():
    """No date series (legacy callers / older cached collections) → prior behaviour."""
    prices = [1.0] * 30
    end = date(2026, 8, 14)

    assert _index_for_date(end - timedelta(days=5), end, prices, None) == 24
    assert _index_for_date(end - timedelta(days=5), end, prices, []) == 24


def test_index_for_date_ignores_a_misaligned_date_series():
    """A dates array that does not match `recent_prices` 1:1 must NOT be indexed
    into — a mismatch means one of them was rebuilt and the pairing is unknown."""
    prices = [1.0] * 30
    dates = _trading_days(date(2026, 8, 14), 12)   # wrong length on purpose

    idx = _index_for_date(date(2026, 8, 10), date(2026, 8, 14), prices, dates)

    assert idx == 25            # calendar fallback, and still in range
    assert 0 <= idx < len(prices)


# ── An unread macro tier must not vote a good score ──────────────────────────
# With FRED_API_KEY unset and the FMP snapshot empty, `risk_factors` is [] and the
# composite bottoms out at its BENIGN end — so the old unconditional formula scored
# "nothing was measured" as 8.0/10 "good" and fed that into every persona's weighted
# rating, while the Macro module directly above it rendered "data unavailable".


def test_unmeasured_macro_emits_no_score_rather_than_a_benign_one():
    v = _derive_macro_vital([], "low", 1.0, measured=False)
    assert v["score"]["value"] is None
    assert v["score"]["status"] == "unmeasured"


def test_measured_benign_macro_still_scores():
    """The positive control — the fix must not mute a real reading."""
    v = _derive_macro_vital([], "low", 1.0, measured=True)
    assert v["score"]["value"] == 8.0
    assert v["score"]["status"] == "good"


def test_an_absent_macro_reading_never_outscores_a_real_one():
    """The property that actually matters: missing data must not be rewarded."""
    from app.services.agents.persona_scoring import compute_quality_score

    base = {
        "valuation": {"score": {"value": 5.0}},
        "financial_health": {"score": {"value": 5.0}},
    }
    unmeasured = compute_quality_score("warren_buffett", {"_scoring_inputs": dict(
        base, macro=_derive_macro_vital([], "low", 1.0, measured=False))})
    measured = compute_quality_score("warren_buffett", {"_scoring_inputs": dict(
        base, macro=_derive_macro_vital([], "low", 1.0, measured=True))})
    assert unmeasured <= measured


# ── Stage-A moat pillars are free-form Gemini JSON ───────────────────────────
# `score` and `name` reach iOS verbatim on the deep path, which never validates
# against TickerReportResponse. Swift declares both non-optionally, and its decode is
# all-or-nothing — one null score failed the ENTIRE 20-credit report screen, forever.


def test_moat_dimensions_with_unusable_scores_are_dropped_not_shipped():
    from app.services.agents.ticker_report_data_collector import _apply_peer_score_baseline

    out = _apply_peer_score_baseline([
        {"name": "Brand Power", "score": None, "peer_score": 0.0},
        {"name": "Network Effects", "score": "7", "peer_score": 4.0},
        {"name": "Cost Advantage", "peer_score": 3.0},          # no score key
        {"name": "Switching Costs", "score": float("nan"), "peer_score": 2.0},
        {"name": "  ", "score": 5.0, "peer_score": 5.0},        # blank name
        {"name": "Scale", "score": 8.5, "peer_score": 6.0},
    ])
    names = [d["name"] for d in out]
    assert names == ["Network Effects", "Scale"], (
        "a pillar with no usable score must be DROPPED — shipping it as 0.0 fabricates "
        "a rating, and shipping it as null/NaN/str breaks the whole iOS decode"
    )
    for d in out:
        assert isinstance(d["score"], float) and 0.0 <= d["score"] <= 10.0
        assert isinstance(d["peer_score"], float) and 0.0 < d["peer_score"] <= 10.0
        assert isinstance(d["name"], str) and d["name"].strip()


def test_moat_dimension_scores_are_clamped_to_the_declared_range():
    from app.services.agents.ticker_report_data_collector import _apply_peer_score_baseline

    out = _apply_peer_score_baseline([
        {"name": "A", "score": 42.0, "peer_score": 99.0},
        {"name": "B", "score": -3.0, "peer_score": -1.0},
    ])
    assert [d["score"] for d in out] == [10.0, 0.0]
    assert [d["peer_score"] for d in out] == [10.0, 5.0]   # <=0 falls to the 5.0 baseline


def test_moat_dimension_normalizer_survives_malformed_rows():
    from app.services.agents.ticker_report_data_collector import _apply_peer_score_baseline

    assert _apply_peer_score_baseline([]) == []
    assert _apply_peer_score_baseline([None, "x", 7]) == []   # type: ignore[list-item]


def test_a_failed_news_feed_is_flagged_rather_than_read_as_no_catalyst():
    """`fmp.get_stock_news` degrades an outage to an `EmptyAfterFailure` — an empty list
    that remembers it failed. The price-action payload used to treat it like a quiet
    window, and Stage B narrated a Notable+ move as "no catalyst" (a finding the
    collector never established)."""
    from app.integrations.fmp import EmptyAfterFailure
    from app.services.agents import narrative_prompts as npr
    from app.services.agents.persona_config import get_persona_config

    prices = [100.0] * 19 + [112.0]           # a big move with nothing to explain it
    failed = EmptyAfterFailure("503 after retries")
    result = _build_price_action(prices, 112.0, [], failed)
    assert result["_news_unavailable"] is True
    assert result["_news_headlines"] == []
    quiet = _build_price_action(prices, 112.0, [], [])
    assert quiet["_news_unavailable"] is False

    persona = get_persona_config("warren_buffett")
    prompt = npr._price_action_narrative_prompt(persona, "EVIDENCE", {"price_action": result})
    assert "could not be checked" in prompt and "news feed unavailable" in prompt
    assert "none in window" not in prompt
    quiet_prompt = npr._price_action_narrative_prompt(persona, "EVIDENCE", {"price_action": quiet})
    assert "none in window" in quiet_prompt and "could not be checked" not in quiet_prompt


def test_the_collector_keeps_the_failed_marker_when_the_news_fetch_raises():
    """A RAISED news fetch fell to the plain `[]` default in the gather loop and the
    marker was lost. BEHAVIOURAL, through the arm the loop calls (W2 vacuity-2-2: the
    source pin this replaced asserted two substrings and could not see the `continue`)."""
    from types import SimpleNamespace
    from app.integrations.fmp import EmptyAfterFailure
    from app.services.agents.ticker_report_data_collector import _settle_pass1_result

    out = SimpleNamespace()
    _settle_pass1_result(out, "news", RuntimeError("503 from FMP"), [], "AAPL")
    assert isinstance(out.news, EmptyAfterFailure) and out.news.fetch_failed
    assert "RuntimeError" in out.news.reason and out.news == []
    # A measured empty feed is the plain default — the two must stay distinguishable.
    _settle_pass1_result(out, "news", [], [], "AAPL")
    assert out.news == [] and not getattr(out.news, "fetch_failed", False)
    # Every other arm falls to its default with the failure logged…
    _settle_pass1_result(out, "peer_tickers", RuntimeError("x"), [], "AAPL")
    assert out.peer_tickers == [] and not getattr(out.peer_tickers, "fetch_failed", False)
    # …a value lands as is (None → default)…
    _settle_pass1_result(out, "transcript", "text", "", "AAPL")
    assert out.transcript == "text"
    _settle_pass1_result(out, "transcript", None, "", "AAPL")
    assert out.transcript == ""
    # …and a failed profile re-raises the REAL exception for the endpoint's classifier.
    with pytest.raises(RuntimeError, match="auth"):
        _settle_pass1_result(out, "profile", RuntimeError("auth"), {}, "AAPL")


def test_the_gather_loop_lands_every_result_through_the_settle_arm():
    """The behavioural test above proves the arm; this pins that the loop USES it (a
    loop body re-inlined with the marker dropped would pass the arm's test)."""
    import inspect, re
    from app.services.agents import ticker_report_data_collector as C
    src = inspect.getsource(C.TickerReportDataCollector._fetch_all)
    src = "\n".join(ln.split("#", 1)[0] for ln in src.splitlines())
    loop = re.search(r"for \(attr, _coro, default\), result in zip\(tasks, results\):\n(\s+)(.*)\n", src)
    assert loop, "the pass-1 landing loop changed shape — re-read this test"
    assert loop.group(2).strip() == "_settle_pass1_result(out, attr, result, default, ticker)", loop.group(2)


# ═══════════════════════════════════════════════════════════════════════════
# Competitor selection (FMP `/stock-peers` + industry universe)
#
# One path since 2026-10-02: drop peers below max(focal × 5%, $5B), keep the 5 largest,
# score, drop the unscorable, display highest threat score first. The research ("intel")
# list that was selected and displayed by directness rank (TestFlight #57, AVGO) came from
# Google Search grounding and was retired with it.
# ═══════════════════════════════════════════════════════════════════════════

from app.services.agents.ticker_report_data_collector import (  # noqa: E402
    _COMPETITOR_MAX_N,
    _resolve_focal_roic_ttm,
)

# FMP list order for AVGO's peers — a scoring input (directness), not a display order.
_AVGO_RANKS = {"MRVL": 1, "QCOM": 2, "INTC": 3, "NVDA": 4, "MSFT": 5, "IBM": 6, "GOOGL": 7}
_AVGO_NAMES = {
    "MRVL": "Marvell Technology, Inc.", "QCOM": "QUALCOMM Incorporated",
    "INTC": "Intel Corp.", "NVDA": "NVIDIA Corporation", "MSFT": "Microsoft Corporation",
    "IBM": "International Business Machines Corporation", "GOOGL": "Alphabet Inc.",
}
# Caps shaped like two production reports a week apart: IBM (09-17) vs MRVL (09-23) take
# the fifth slot on a ~2% move; QCOM never makes the market-cap top 5.
_CAPS_0917 = {"NVDA": 4.3e12, "MSFT": 3.7e12, "GOOGL": 3.0e12, "INTC": 1.2e11,
              "IBM": 1.01e11, "MRVL": 0.99e11, "QCOM": 0.97e11}
_CAPS_0923 = {**_CAPS_0917, "IBM": 0.99e11, "MRVL": 1.02e11}
# TTM ROIC as fractions; the focal (AVGO) sits at 20%. MRVL −7pp, NVDA +60pp.
_AVGO_FOCAL_ROIC = 0.20
_AVGO_PEER_ROIC = {"MRVL": 0.13, "QCOM": 0.25, "INTC": -0.02, "NVDA": 0.80,
                   "MSFT": 0.30, "IBM": 0.10, "GOOGL": 0.30}


def _avgo_build(caps, *, ranks=None, ratios=None, moats=None, focal_profile=None,
                focal_roic_ttm=_AVGO_FOCAL_ROIC):
    ranks = dict(_AVGO_RANKS if ranks is None else ranks)
    profiles = [
        {"symbol": sym, "companyName": _AVGO_NAMES.get(sym, sym), "mktCap": caps[sym]}
        for sym in ranks if sym in caps
    ]
    if ratios is None:
        ratios = {s: {"returnOnCapitalEmployed": r} for s, r in _AVGO_PEER_ROIC.items()}
    return _build_competitors(
        my_ticker="AVGO",
        my_profile=focal_profile or {"mktCap": 1.6e12, "sector": "Technology"},
        my_ratios=[], my_revenue_growth=None,
        peer_profiles=profiles, peer_ratios=ratios,
        peer_moats={"NVDA": 8.5} if moats is None else moats,
        peer_ranks=ranks, n_total_peers=len(ranks),
        focal_roic_ttm=focal_roic_ttm,
    )


def test_selection_is_the_five_largest_above_the_floor():
    """Market cap picks the rows, so a ~2% move can swap the fifth one (IBM ↔ MRVL)."""
    rows_0917 = {c["ticker"] for c in _avgo_build(_CAPS_0917)}
    rows_0923 = {c["ticker"] for c in _avgo_build(_CAPS_0923)}
    assert rows_0917 == {"NVDA", "MSFT", "GOOGL", "INTC", "IBM"}
    assert rows_0923 == {"NVDA", "MSFT", "GOOGL", "INTC", "MRVL"}
    assert len(rows_0917) == len(rows_0923) == _COMPETITOR_MAX_N


@pytest.mark.parametrize("caps", [_CAPS_0917, _CAPS_0923], ids=["09-17", "09-23"])
def test_rows_display_highest_threat_first_and_never_carry_a_segment(caps):
    """The list order is not a most-direct-first ranking, so the strongest threat leads;
    a "competes in" segment came only from the retired research list."""
    rows = _avgo_build(caps)
    scores = [c["competitive_score"] for c in rows]
    assert scores == sorted(scores, reverse=True)
    assert rows[0]["ticker"] == "NVDA"
    assert all("segment" not in c for c in rows)
    assert all(c["score_basis"] == "relative" for c in rows)


def test_avgo_shaped_scoring():
    """Rank 1 at −7pp ROIC (neutral moat) vs rank 4 at +60pp with moat 8.5:
    MRVL = (0.6×10 + 0.4×2.667)×1.0 = 7.07 → 7.1 High;
    NVDA = (0.6×5.714 + 0.4×10)×1.21 = 8.99 → 9.0 High."""
    by = {c["ticker"]: c for c in _avgo_build(_CAPS_0923)}
    assert by["MRVL"]["competitive_score"] == pytest.approx(7.1)
    assert by["NVDA"]["competitive_score"] == pytest.approx(9.0)
    assert by["MRVL"]["threat_level"] == by["NVDA"]["threat_level"] == "high"


def test_an_unscorable_peer_is_dropped_not_backfilled():
    """The cap is applied BEFORE the unscorable drop: fewer confident rows, never a
    sixth-largest peer pulled in and never a fabricated score."""
    ratios = {s: {"returnOnCapitalEmployed": r} for s, r in _AVGO_PEER_ROIC.items()}
    ratios["NVDA"] = {}                                   # no ROIC, no margins at all
    rows = _avgo_build(_CAPS_0917, ratios=ratios)
    assert [c["ticker"] for c in rows if c["ticker"] == "NVDA"] == []
    assert {c["ticker"] for c in rows} == {"MSFT", "GOOGL", "INTC", "IBM"}
    assert all(math.isfinite(c["competitive_score"]) for c in rows)


def test_a_small_cap_focals_sub_floor_peers_are_dropped():
    """The $5B absolute floor applies whatever the focal's size."""
    peers = {"AAA": 1.2e9, "BBB": 1.8e9}
    ranks = {"AAA": 1, "BBB": 2}
    ratios = {"AAA": {"returnOnCapitalEmployed": 0.10}, "BBB": {"returnOnCapitalEmployed": 0.12}}
    rows = _avgo_build(peers, ranks=ranks, ratios=ratios, moats={},
                       focal_profile={"mktCap": 3.0e9}, focal_roic_ttm=0.10)
    assert rows == []


@pytest.mark.parametrize("bad_cap", [0, None, -5e9, float("nan"), float("inf"), "n/a", True])
def test_a_peer_with_no_usable_market_cap_is_dropped(bad_cap):
    caps = {"AAA": 6e9, "BBB": bad_cap}
    ranks = {"AAA": 1, "BBB": 2}
    ratios = {"AAA": {"returnOnCapitalEmployed": 0.1}, "BBB": {"returnOnCapitalEmployed": 0.1}}
    rows = _avgo_build(caps, ranks=ranks, ratios=ratios, moats={},
                       focal_profile={"mktCap": 3.0e9}, focal_roic_ttm=0.1)
    assert [c["ticker"] for c in rows] == ["AAA"]


def test_selection_tolerates_malformed_profiles_and_duplicates():
    profiles = [
        "not-a-dict", None, {"symbol": None, "mktCap": 1e11}, {"symbol": "avgo", "mktCap": 1e11},
        {"symbol": " mrvl ", "companyName": "Marvell", "mktCap": 1e11},
        {"symbol": "MRVL", "companyName": "Marvell (dup)", "mktCap": 1e11},
        {"symbol": "QCOM", "companyName": 42, "mktCap": 1e11},
    ]
    rows = _build_competitors(
        my_ticker="AVGO", my_profile={"mktCap": 1.6e12}, my_ratios=[], my_revenue_growth=None,
        peer_profiles=profiles,
        peer_ratios={"MRVL": {"returnOnCapitalEmployed": 0.1}, "QCOM": "garbage"},
        peer_ranks={"MRVL": 1, "QCOM": 2}, n_total_peers=2,
        focal_roic_ttm=0.1,
    )
    # QCOM's ratios row is not a dict → nothing to score → dropped; MRVL once, focal never.
    assert [(c["ticker"], c["name"]) for c in rows] == [("MRVL", "Marvell")]


def test_selection_floor_market_cap_cap_and_score_order():
    """Floor, then the 5 largest, displayed highest score first — whatever the ranks say."""
    caps = {f"P{i}": (10 - i) * 5e10 for i in range(7)}      # P0 largest … P6 smallest
    caps["TINY"] = 1e8                                        # below the $5B floor
    roic = {f"P{i}": 0.05 + 0.03 * i for i in range(7)}       # smaller cap → higher ROIC
    rows = _build_competitors(
        my_ticker="FOC", my_profile={"mktCap": 4e11}, my_ratios=[], my_revenue_growth=None,
        peer_profiles=[{"symbol": s, "mktCap": c} for s, c in caps.items()],
        peer_ratios={s: {"returnOnCapitalEmployed": r} for s, r in roic.items()},
        peer_ranks={s: i + 1 for i, s in enumerate(caps)}, n_total_peers=len(caps),
        focal_roic_ttm=0.10,
    )
    assert {c["ticker"] for c in rows} == {"P0", "P1", "P2", "P3", "P4"}
    scores = [c["competitive_score"] for c in rows]
    assert scores == sorted(scores, reverse=True)
    assert all(c["score_basis"] == "relative" for c in rows)


def test_the_research_peer_path_is_gone():
    """The grounded research list ("intel" / "intel_stale") was retired 2026-10-02. Pinned so
    it cannot come back as a dormant branch: a caller passing the old arguments fails loudly.
    (A most-direct-first list with "competes in" segments came back on 2026-12-21 from a
    different source, the checked competitor map — `direct_rows`, no web search.)"""
    import inspect

    from app.services.agents import ticker_report_data_collector as C

    params = set(inspect.signature(C._build_competitors).parameters)
    assert not params & {"peer_source", "peer_details"}
    for name in ("_INTEL_PEER_SOURCES", "_clean_competitor_segment"):
        assert not hasattr(C, name), name
    with pytest.raises(TypeError):
        _build_competitors(my_ticker="X", my_profile={}, my_ratios=[], my_revenue_growth=None,
                           peer_profiles=[], peer_source="intel")


def test_legacy_peer_ratio_key_still_scores_on_the_relative_path():
    """`returnOnCapitalEmployed` is the merged peer key `_fetch_peer_ratios` writes (TTM
    ROIC preferred). Cached collections carry it — it must not be renamed."""
    rows = _build_competitors(
        my_ticker="FOC", my_profile={}, my_ratios=[], my_revenue_growth=None,
        peer_profiles=[{"symbol": "PEER", "mktCap": 1e11}],
        peer_ratios={"PEER": {"returnOnCapitalEmployed": 0.15}},
        focal_roic_ttm=0.15, peer_ranks={"PEER": 1}, n_total_peers=1,
    )
    assert rows[0]["score_basis"] == "relative"
    # rank 1 of 1 → directness 10, equal ROIC → financial 5 → 8.0
    assert rows[0]["competitive_score"] == pytest.approx(8.0)


def test_score_basis_is_absolute_when_the_focal_has_no_roic():
    rows = _build_competitors(
        my_ticker="FOC", my_profile={}, my_ratios=[], my_revenue_growth=None,
        peer_profiles=[{"symbol": "PEER", "mktCap": 1e11}],
        peer_ratios={"PEER": {"operatingProfitMargin": 0.3, "returnOnCapitalEmployed": 0.2}},
    )
    assert rows[0]["score_basis"] == "absolute"


def test_focal_ttm_roic_is_preferred_over_the_annual_figure(caplog):
    common = dict(
        my_ticker="FOC", my_profile={}, my_revenue_growth=None,
        my_ratios=[{"returnOnCapitalEmployed": 0.05}],
        my_key_metrics=[{"returnOnInvestedCapital": 0.10}],     # annual: 10%
        peer_profiles=[{"symbol": "PEER", "mktCap": 1e11}],
        peer_ratios={"PEER": {"returnOnCapitalEmployed": 0.20}},  # TTM: 20%
    )
    ttm = _build_competitors(**common, focal_roic_ttm=0.20)
    assert ttm[0]["competitive_score"] == pytest.approx(5.0)      # equal TTM ROIC
    assert "mixed periods" not in caplog.text
    annual = _build_competitors(**common)
    # +10pp vs the annual 10% → financial 8.33, neutral directness 5 → 6.33
    assert annual[0]["competitive_score"] == pytest.approx(6.3)
    assert "mixed periods" in caplog.text


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, "0.2", None])
def test_a_non_finite_focal_ttm_roic_falls_back_to_annual(bad):
    rows = _build_competitors(
        my_ticker="FOC", my_profile={}, my_ratios=[], my_revenue_growth=None,
        my_key_metrics=[{"returnOnInvestedCapital": 0.20}],
        peer_profiles=[{"symbol": "PEER", "mktCap": 1e11}],
        peer_ratios={"PEER": {"returnOnCapitalEmployed": 0.20}},
        focal_roic_ttm=bad,
    )
    # "0.2" parses (float("0.2")) — every other bad value falls back to the annual 20%:
    # both land on equal ROIC → 5.0. None of them may crash or produce a NaN score.
    assert rows[0]["competitive_score"] == pytest.approx(5.0)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "abc", True])
def test_a_non_finite_peer_roic_never_scores_ten(bad):
    """float('nan') used to slip through `min(10, max(0, x))` as 10.0 → a fake High."""
    rows = _build_competitors(
        my_ticker="FOC", my_profile={}, my_ratios=[], my_revenue_growth=None,
        peer_profiles=[{"symbol": "PEER", "mktCap": 1e11}],
        peer_ratios={"PEER": {"returnOnCapitalEmployed": bad}},
        focal_roic_ttm=0.10,
    )
    assert rows == []          # no ROIC and no ratios → unscorable → dropped


def test_resolve_focal_roic_ttm_chain():
    km = [{"returnOnInvestedCapitalTTM": 0.31, "returnOnCapitalEmployedTTM": 0.25}]
    rt = [{"returnOnCapitalEmployedTTM": 0.19}]
    assert _resolve_focal_roic_ttm(km, rt) == 0.31
    assert _resolve_focal_roic_ttm([{"returnOnCapitalEmployedTTM": 0.25}], rt) == 0.25
    assert _resolve_focal_roic_ttm([{}], rt) == 0.19
    assert _resolve_focal_roic_ttm({"returnOnInvestedCapitalTTM": -0.04}, []) == -0.04
    assert _resolve_focal_roic_ttm([{"returnOnInvestedCapitalTTM": float("nan")}],
                                   [{"returnOnCapitalEmployed": 0.11}]) == 0.11
    for empty in (None, [], {}, "x", [None], [{"returnOnInvestedCapitalTTM": True}]):
        assert _resolve_focal_roic_ttm(empty, None) is None


# ── `_fetch_dependent` end to end: the peers and the focal TTM call ──


class _PeerFmp:
    """Records every FMP call pass 2 makes for the competitor legs."""

    def __init__(self, km_ttm=None, km_raises=False):
        self.calls: list = []
        self._km_ttm = km_ttm
        self._km_raises = km_raises

    async def get_company_profiles_batch(self, tickers, failed=None):
        self.calls.append(("profiles", tuple(tickers)))
        return [{"symbol": t, "companyName": t, "mktCap": 1e11} for t in tickers]

    async def get_ratios_ttm(self, sym):
        self.calls.append(("ratios_ttm", sym))
        return [{"operatingProfitMarginTTM": 0.2}]

    async def get_key_metrics_ttm(self, sym):
        self.calls.append(("km_ttm", sym))
        if sym == "AVGO":
            if self._km_raises:
                raise RuntimeError("429")
            return self._km_ttm
        return [{"returnOnInvestedCapitalTTM": 0.15}]

    async def _make_request(self, path, params=None):
        self.calls.append((path, (params or {}).get("symbol")))
        return [{"revenueGrowth": 0.1}]


def _stub_pass_two(monkeypatch):
    import app.services.ip_intel_service as ips
    from app.services.agents import ticker_report_data_collector as C

    class _NoIp:
        async def get_ip_intel(self, ticker, profile):
            return None

    async def _no_history(industry, sector):
        return {}

    import app.services.competitor_map_service as cms

    class _NoMap:
        """The competitor map is off here: these tests pin the industry-peer path, and the
        real service would reach SEC, the model and Supabase."""

        async def get_map(self, ticker, profile, *, timeout=None):
            return cms.CompetitorMap(status=cms.STATUS_UNAVAILABLE, reason="disabled")

    monkeypatch.setattr(ips, "get_ip_intel_service", lambda: _NoIp())
    monkeypatch.setattr(cms, "get_competitor_map_service", lambda: _NoMap())
    coll = C.TickerReportDataCollector.__new__(C.TickerReportDataCollector)
    monkeypatch.setattr(coll, "_fetch_sector_benchmark_history", _no_history)
    return coll, C


def test_pass_two_scores_the_fmp_peers_and_fetches_the_focal_ttm_once(monkeypatch):
    """The grounded research list is retired (2026-10-02): pass 2 scores FMP's peers in
    list order and still reads the focal's TTM ROIC exactly once."""
    coll, C = _stub_pass_two(monkeypatch)
    coll.fmp = _PeerFmp(km_ttm=[{"returnOnInvestedCapitalTTM": 0.42}])
    out = C.CollectedTickerData(ticker="AVGO", persona_key="warren_buffett", profile={})
    out.peer_tickers = ["MRVL", "QCOM"]
    out.ratios_ttm = [{"returnOnCapitalEmployedTTM": 0.11}]
    asyncio.run(coll._fetch_dependent(out))

    assert out.peer_ranks == {"MRVL": 1, "QCOM": 2}
    assert out.focal_roic_ttm == 0.42
    km_calls = [c for c in coll.fmp.calls if c[0] == "km_ttm"]
    assert km_calls.count(("km_ttm", "AVGO")) == 1
    # The focal is never added to the peer list (n_total_peers stays the peer count).
    assert ("profiles", ("MRVL", "QCOM")) in coll.fmp.calls


def test_pass_two_focal_ttm_failure_falls_back_to_ratios_ttm(monkeypatch):
    coll, C = _stub_pass_two(monkeypatch)
    coll.fmp = _PeerFmp(km_raises=True)
    out = C.CollectedTickerData(ticker="AVGO", persona_key="warren_buffett", profile={})
    out.peer_tickers = ["MRVL"]
    out.ratios_ttm = [{"returnOnCapitalEmployedTTM": 0.11}]
    asyncio.run(coll._fetch_dependent(out))
    assert out.peer_ranks == {"MRVL": 1}
    assert out.focal_roic_ttm == 0.11


def test_pass_two_without_peers_skips_the_focal_call(monkeypatch):
    coll, C = _stub_pass_two(monkeypatch)
    coll.fmp = _PeerFmp()
    out = C.CollectedTickerData(ticker="AVGO", persona_key="warren_buffett", profile={})
    asyncio.run(coll._fetch_dependent(out))
    assert out.peer_ranks == {}
    assert out.focal_roic_ttm is None
    assert coll.fmp.calls == []


def test_the_collected_data_carries_no_grounded_fields():
    """Pinned so a grounded field cannot come back by accident: the ones the retired
    Google Search grounding filled (2026-10-02), including the research peer list's
    source marker and per-peer "competes in" details."""
    import dataclasses
    from app.services.agents.ticker_report_data_collector import CollectedTickerData

    names = {f.name for f in dataclasses.fields(CollectedTickerData)}
    assert not names & {"price_catalyst_grounded", "geopolitical_factors", "moat_grounded_pillars",
                        "peer_source", "peer_details"}



# ── Measured-only market dynamics (owner decision 2026-10-22) ─────────────


def _ad_dossier(**over):
    from app.services.industry_dossier_service import IndustryDossier

    kw = dict(
        current_tam=342.8, future_tam=359.3, current_year="2024", future_year="2029",
        source_label="US Census AIES — Aerospace & defense manufacturing (NAICS 3364, 334511, 336992, "
                     "332992, 332993, 332994)",
        cagr_5y_pct=0.9, cagr_start_year=2017, industry="Aerospace & Defense", sector="Industrials",
        lifecycle_phase="mature", hhi=866.8, top1_share_pct=15.17, top2_share_pct=30.01,
        concentration_label="fragmented", constituent_count=86, source_grain="industry",
        concentration_basis="revenue_share",
    )
    kw.update(over)
    return IndustryDossier(**kw)


def test_apply_tam_measured_basis_sets_year_and_window():
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    _apply_tam_source(md, {"tam_source_quote": ""}, _ad_dossier())
    assert md["tam_basis"] == "measured"
    assert md["tam_year"] == 2024 and isinstance(md["tam_year"], int)
    assert md["tam_target_year"] is None
    assert (md["cagr_start_year"], md["cagr_end_year"]) == (2017, 2024)
    assert md["cagr_5yr"] == 0.9 and md["growth_source_label"].startswith("US Census AIES")
    assert md["concentration"] == "fragmented" and md["concentration_basis"] == "revenue_share"
    assert md["tam_scope"] == "us"
    assert md["future_tam"] > 0                       # legacy pair kept for builds <= 1.1


def test_apply_tam_company_quote_takes_only_stated_years():
    report_year = datetime.now(timezone.utc).year
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    quote = f"The space economy was $150B in {report_year} and could reach $300B by {report_year + 9}."
    _apply_tam_source(md, {"current_tam": 150e9, "future_tam": 300e9, "tam_source_quote": quote,
                           "current_year": str(report_year), "future_year": str(report_year + 9)},
                      _ad_dossier())
    assert md["tam_basis"] == "company_quote"
    assert md["tam_year"] == report_year and md["tam_target_year"] == report_year + 9
    assert md["future_year"] == str(report_year + 9)
    assert md.get("tam_scope") is None
    # The industry's measured growth stays beside the quote, attributed to its own source.
    assert md["cagr_5yr"] == 0.9 and md["growth_source_label"].startswith("US Census AIES")


@pytest.mark.parametrize("future_year_offset,stated", [(16, False), (-1, False), (15, True)])
def test_a_quote_target_year_must_be_stated_and_in_range(future_year_offset, stated):
    report_year = datetime.now(timezone.utc).year
    fy = report_year + future_year_offset
    md = _md_with_zero_tam()
    _apply_tam_source(md, {"current_tam": 150e9, "future_tam": 300e9, "current_year": str(report_year),
                           "future_year": str(fy), "tam_source_quote": f"$150B now, $300B by {fy}."},
                      _ad_dossier())
    assert (md["tam_target_year"] == fy) is stated
    # The LEGACY future_year (builds <= 1.1 show it under the company's future_tam) keeps the
    # AI's year whatever its range — never the now+5 default under a "$2.5T by 2050".
    assert md["future_year"] == str(fy)


def test_a_template_year_absent_from_the_quote_is_not_stated():
    report_year = datetime.now(timezone.utc).year
    md = _md_with_zero_tam()
    _apply_tam_source(md, {"current_tam": 150e9, "future_tam": 300e9, "current_year": "2025",
                           "future_year": str(report_year + 4),
                           "tam_source_quote": "We see a $150B market growing to $300B."}, _ad_dossier())
    assert md["tam_year"] is None and md["tam_target_year"] is None


def test_a_year_beyond_the_stored_200_characters_is_not_stated():
    report_year = datetime.now(timezone.utc).year
    fy = report_year + 8
    quote = "We see a large opportunity. " * 8 + f"It reaches $300B by {fy}."      # year past char 200
    assert quote.find(str(fy)) > 200
    md = _md_with_zero_tam()
    _apply_tam_source(md, {"current_tam": 150e9, "future_tam": 300e9, "future_year": str(fy),
                           "tam_source_quote": quote}, _ad_dossier())
    assert md["tam_target_year"] is None


def test_a_sector_grain_dossier_gives_no_growth_window():
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    _apply_tam_source(md, {"tam_source_quote": ""}, _ad_dossier(source_grain="sector"))
    assert md.get("cagr_start_year") is None and md.get("tam_basis") is None
    assert md["cagr_5yr"] is None


@pytest.mark.parametrize("start,end", [(None, "2024"), (2024, "2024"), (2030, "2024"), (2017, "x")])
def test_an_unusable_window_sets_neither_year(start, end):
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    _apply_tam_source(md, {"tam_source_quote": ""}, _ad_dossier(cagr_start_year=start, current_year=end))
    assert "cagr_start_year" not in md and "cagr_end_year" not in md
    assert md["cagr_5yr"] == 0.9


def test_dossier_concentration_none_never_overrides_a_peer_label():
    md = _md_with_zero_tam()
    md["concentration"], md["concentration_basis"] = "oligopoly", "revenue_share"
    _apply_tam_source(md, {"tam_source_quote": ""},
                      _ad_dossier(concentration_label=None, hhi=None, concentration_basis=None))
    assert md["concentration"] == "oligopoly" and md["concentration_basis"] == "revenue_share"


def test_cagr_is_never_negative_zero():
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    _apply_tam_source(md, {"tam_source_quote": ""}, _ad_dossier(cagr_5y_pct=-0.0))
    assert md["cagr_5yr"] == 0.0 and math.copysign(1.0, md["cagr_5yr"]) == 1.0


def test_current_tam_positive_implies_future_tam_positive():
    """Builds <= 1.1 render a 0 future as '$X → $0B': every producer keeps it > 0."""
    from app.services.industry_tam_service import IndustryTAM

    for proxy in (_ad_dossier(), _ad_dossier(cagr_5y_pct=None, future_tam=342.8),
                  IndustryTAM(current_tam=50.6, future_tam=53.7, current_year="2025", future_year="2030",
                              source_label="BEA Rail Transportation GDP (via FRED)", cagr_5y_pct=1.2)):
        md = _md_with_zero_tam()
        _apply_tam_source(md, {"tam_source_quote": ""}, proxy)
        assert md["current_tam"] > 0 and md["future_tam"] > 0


@pytest.mark.asyncio
async def test_fetch_peer_ratios_adds_ps_without_a_new_call():
    from app.services.agents.ticker_report_data_collector import TickerReportDataCollector

    calls = []

    class _FMP:
        async def get_ratios_ttm(self, sym):
            calls.append(f"ratios:{sym}")
            return [{"operatingProfitMarginTTM": 0.1, "priceToSalesRatioTTM": 2.5}]

        async def get_key_metrics_ttm(self, sym):
            calls.append(f"km:{sym}")
            return [{"returnOnEquityTTM": 0.2}]

        async def _make_request(self, endpoint, params=None):
            calls.append(f"{endpoint}:{params['symbol']}")
            return [{"revenueGrowth": 0.05}]

    collector = TickerReportDataCollector.__new__(TickerReportDataCollector)
    collector.fmp = _FMP()
    out = await collector._fetch_peer_ratios(["RTX"])
    assert out["RTX"]["priceToSalesRatio"] == 2.5
    assert sorted(calls) == ["financial-growth:RTX", "km:RTX", "ratios:RTX"]


def test_a_far_off_company_target_keeps_its_year_on_the_legacy_field():
    report_year = datetime.now(timezone.utc).year
    md = _md_with_zero_tam()
    _apply_tam_source(md, {"current_tam": 150e9, "future_tam": 2.5e12, "current_year": "2025",
                           "future_year": "2050",
                           "tam_source_quote": "Hydrogen is a $2.5 trillion market by 2050, up from $150 billion in 2025."},
                      _ad_dossier())
    assert md["future_year"] == "2050" and md["future_tam"] == 2500.0
    assert md["tam_target_year"] is None              # beyond now+15: not shown as a target
    assert md["future_year"] != str(report_year + 5)


def test_the_dossier_concentration_applies_whatever_won_the_tam_pair():
    """A quote winning the TAM pair must not swap the industry's measured label for the peer
    set's (the same industry read 'fragmented' or 'oligopoly' by TAM source)."""
    for ai_md in (None, {"current_tam": 630e9, "future_tam": 1.8e12,
                         "tam_source_quote": "The space economy is $630 billion now, $1.8 trillion by 2035."}):
        md = _md_with_zero_tam()
        md["concentration"], md["concentration_basis"] = "oligopoly", "peer_revenue_share"
        _apply_tam_source(md, ai_md, _ad_dossier())
        assert md["concentration"] == "fragmented" and md["concentration_basis"] == "revenue_share", ai_md


# ── Projection, header and scope line (owner decisions 2026-10-22) ─────────────────
#
# "i need data from today year to the next 5 year": a measured Census row also carries the
# server's projection (`industry_tam_projection`) in NEW keys only. Every legacy field keeps
# its measured meaning (builds <= 1.1 and the 10-22 build read them).

_PROJ_KEYS = {"projection_basis", "projection_year", "projection_tam", "projection_target_year",
              "projection_target_tam", "projection_rate_pct", "projection_source_label",
              "projection_year_label", "projection_target_year_label"}
_US_SCOPE = "Revenue of US-located businesses, incl. exports; excludes imports and foreign operations."


def _measured(dossier, start_year=2026, md=None):
    md = md if md is not None else _md_with_zero_tam()
    md["cagr_5yr"] = None
    _apply_tam_source(md, {"tam_source_quote": ""}, dossier, start_year=start_year)
    return md


def test_apply_tam_adds_the_projection_header_and_scope():
    md = _measured(_ad_dossier())
    assert (md["projection_basis"], md["projection_year"], md["projection_target_year"]) == ("bls_output", 2026, 2031)
    assert (md["projection_tam"], md["projection_target_tam"], md["projection_rate_pct"]) == (400.0, 494.6, 4.3)
    assert (md["projection_year_label"], md["projection_target_year_label"]) == ("2026e", "2031e")
    assert md["market_size_label"] == "US industry revenue" and md["scope_note"] == _US_SCOPE


def test_the_projection_changes_no_legacy_key(monkeypatch):
    import app.services.industry_tam_projection as proj

    with_proj = _measured(_ad_dossier())
    monkeypatch.setattr(proj, "project_industry_tam", lambda **kw: None)
    without = _measured(_ad_dossier())
    assert set(with_proj) - set(without) == _PROJ_KEYS
    assert {k: v for k, v in with_proj.items() if k not in _PROJ_KEYS} == without
    assert without["lifecycle_phase"] == with_proj["lifecycle_phase"]


def test_the_default_start_year_is_the_eastern_year(monkeypatch):
    import app.services.industry_tam_projection as proj

    monkeypatch.setattr(proj, "current_year_et", lambda now=None: 2027)
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    _apply_tam_source(md, {"tam_source_quote": ""}, _ad_dossier())
    assert (md["projection_year"], md["projection_tam"]) == (2027, 417.3)


def test_a_company_quote_gets_its_scope_line_and_no_projection():
    md = _md_with_zero_tam()
    ai = {"tam_source_quote": "We see a $50 billion market in 2025 growing to $120 billion by 2030.",
          "current_tam": 50e9, "future_tam": 120e9, "current_year": "2025", "future_year": "2030"}
    _apply_tam_source(md, ai, _ad_dossier(), start_year=2026)
    assert md["tam_basis"] == "company_quote"
    assert md["scope_note"] == "Company's own figure — scope as stated."
    assert "market_size_label" not in md and not (_PROJ_KEYS & set(md))


def test_a_measured_only_industry_gets_header_and_scope_but_no_projection():
    banks = _ad_dossier(industry="Banks - Diversified", current_tam=867.0, future_tam=1354.0,
                        source_label="US Census AIES — Commercial banking (NAICS 522110)", cagr_5y_pct=9.3)
    md = _measured(banks)
    assert md["market_size_label"] == "US industry revenue" and md["scope_note"] == _US_SCOPE
    assert not (_PROJ_KEYS & set(md))


def test_a_bea_row_is_value_added_with_no_scope_line_and_no_projection():
    rail = _ad_dossier(industry="Railroads", current_tam=50.6, future_tam=53.7, current_year="2025",
                       future_year="2030", source_label="BEA Rail Transportation GDP (via FRED)",
                       cagr_5y_pct=1.2, cagr_start_year=2018)
    md = _measured(rail)
    assert md["market_size_label"] == "US industry value added"
    assert "scope_note" not in md and not (_PROJ_KEYS & set(md))
    backup = _ad_dossier(industry="Restaurants", current_tam=708.9, current_year="2025",
                         source_label="BEA Food Services GDP (via FRED)", cagr_5y_pct=6.3)
    md = _measured(backup)
    assert md["market_size_label"] == "US industry value added" and not (_PROJ_KEYS & set(md))


def test_the_stale_single_code_ad_row_is_never_projected():
    stale = _ad_dossier(current_tam=247.0, future_tam=245.0, cagr_5y_pct=-0.2,
                        source_label="US Census AIES — Aerospace product and parts manufacturing (NAICS 3364)")
    md = _measured(stale)
    assert md["market_size_label"] == "US industry revenue" and not (_PROJ_KEYS & set(md))


def test_a_broad_dossier_gets_nothing_new():
    md = _measured(_ad_dossier(source_grain="sector"))
    assert not ({"market_size_label", "scope_note"} | _PROJ_KEYS) & set(md)


def test_a_projection_bug_never_costs_the_report(monkeypatch, caplog):
    import logging
    import app.services.industry_tam_projection as proj

    def boom(**kw):
        raise RuntimeError("table exploded")
    monkeypatch.setattr(proj, "project_industry_tam", boom)
    caplog.set_level(logging.ERROR)
    md = _measured(_ad_dossier())
    assert md["tam_basis"] == "measured" and md["current_tam"] == 342.8
    assert not (_PROJ_KEYS & set(md))
    assert any("step=tam_projection" in r.getMessage() for r in caplog.records)


def test_any_failure_in_the_projection_step_leaves_the_row_untouched(monkeypatch, caplog):
    """Review finding 2026-10-22: the imports and the label check sat outside the guard."""
    import logging
    import app.services.industry_tam_service as its

    def boom(label):
        raise ImportError("module renamed")
    monkeypatch.setattr(its, "census_label_codes", boom)
    caplog.set_level(logging.ERROR)
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    _apply_tam_source(md, {"tam_source_quote": ""}, _ad_dossier(), start_year=2026, ticker="RKLB")
    assert md["tam_basis"] == "measured" and md["current_tam"] == 342.8
    assert not ({"market_size_label", "scope_note"} | _PROJ_KEYS) & set(md)
    assert any("ticker=RKLB" in r.getMessage() and "step=tam_projection" in r.getMessage()
               for r in caplog.records)


# ── Global market row (owner decisions 2026-10-24, "Replace with global") ───────────────
#
# Chips, chip equipment, advertising and internet content show the WORLDWIDE market from a
# published government estimate (`industry_global_market`): its own header, scope line and
# 2026 → 2031 pair with basis "global_estimate". The legacy fields keep the US Census figure.

_CHIPS_LABEL = "US Census AIES — Semiconductor and other electronic component manufacturing (NAICS 3344)"


def _chips_dossier(**over):
    kw = dict(industry="Semiconductors", current_tam=116.2, future_tam=142.0,
              source_label=_CHIPS_LABEL, cagr_5y_pct=4.1, concentration_label="oligopoly",
              lifecycle_phase="secular_growth")
    kw.update(over)
    return _ad_dossier(**kw)


def test_a_chip_row_shows_the_global_market():
    md = _measured(_chips_dossier())
    assert md["market_size_label"] == "Global chip market"
    assert md["scope_note"] == "Worldwide semiconductor sales, all regions."
    assert md["projection_basis"] == "global_estimate"
    assert (md["projection_year"], md["projection_tam"]) == (2026, 1000.0)
    assert (md["projection_target_year"], md["projection_target_tam"]) == (2031, 1799.5)
    assert md["projection_rate_pct"] == 12.5
    assert (md["projection_year_label"], md["projection_target_year_label"]) == ("2026e", "2031e")
    assert md["projection_source_label"].startswith("Global estimate: European Commission")
    # The legacy fields are the measured US figure, for builds that read them.
    assert (md["current_tam"], md["tam_year"], md["tam_basis"], md["tam_scope"]) == (116.2, 2024, "measured", "us")
    assert md["cagr_5yr"] == 4.1 and md["tam_source_label"] == _CHIPS_LABEL


def test_the_global_row_changes_no_legacy_key(monkeypatch):
    import app.services.industry_global_market as glob

    with_global = _measured(_chips_dossier())
    monkeypatch.setattr(glob, "project_global_market", lambda **kw: None)
    us_path = _measured(_chips_dossier())
    assert us_path["market_size_label"] == "US industry revenue"
    assert us_path["projection_basis"] == "bls_output"          # the US path, as before the change
    new_keys = _PROJ_KEYS | {"market_size_label", "scope_note"}
    assert set(with_global) == set(us_path)
    assert {k: v for k, v in with_global.items() if k not in new_keys} == \
           {k: v for k, v in us_path.items() if k not in new_keys}


@pytest.mark.parametrize("industry, label, tam, start, target", [
    ("Semiconductor Equipment & Materials", "Global chip equipment", 116.2, 136.0, 216.0),
    ("Advertising Agencies", "Global advertising market", 92.4, 1271.2, 1825.0),
    ("Internet Content & Information", "Global digital ad market", 165.0, 762.7, 1095.0),
])
def test_the_other_three_global_rows(industry, label, tam, start, target):
    from app.services.industry_tam_service import INDUSTRY_TO_CENSUS, _census_source_label, census_codes

    codes = census_codes(INDUSTRY_TO_CENSUS[industry])
    dossier = _ad_dossier(industry=industry, current_tam=tam,
                          source_label=_census_source_label(", ".join(codes), "label"))
    md = _measured(dossier)
    assert md["market_size_label"] == label and md["projection_basis"] == "global_estimate"
    assert (md["projection_tam"], md["projection_target_tam"]) == (start, target)
    assert md["current_tam"] == tam


def test_internet_content_was_measured_only_in_the_us_and_is_now_global():
    """No US path tracked Internet Content (measured-only tier); the global row gives it a pair."""
    import app.services.industry_tam_projection as proj

    assert proj.projection_tier("Internet Content & Information") == "measured_only"


def test_past_the_extension_cap_the_row_falls_back_to_the_us_path():
    """2028 → 2033 is 4 years past the ad report's last stated year (2029): the US row again,
    with its own header, scope line and GDP-path projection."""
    from app.services.industry_tam_service import INDUSTRY_TO_CENSUS, _census_source_label, census_codes

    codes = census_codes(INDUSTRY_TO_CENSUS["Advertising Agencies"])
    dossier = _ad_dossier(industry="Advertising Agencies", current_tam=92.4,
                          source_label=_census_source_label(", ".join(codes), "label"))
    md = _measured(dossier, start_year=2028)
    assert md["market_size_label"] == "US industry revenue" and md["scope_note"] == _US_SCOPE
    assert md["projection_basis"] == "gdp_path"


def test_a_bea_backup_chip_row_gets_no_global_row():
    md = _measured(_chips_dossier(source_label="BEA Computer and Electronic Products GDP (via FRED)"))
    assert md["market_size_label"] == "US industry value added"
    assert not (_PROJ_KEYS & set(md)) and "scope_note" not in md


def test_a_chip_company_quote_keeps_its_own_figure():
    md = _md_with_zero_tam()
    ai = {"tam_source_quote": "We see a $1 trillion data center market by 2028, from $400 billion in 2025.",
          "current_tam": 400e9, "future_tam": 1e12, "current_year": "2025", "future_year": "2028"}
    _apply_tam_source(md, ai, _chips_dossier(), start_year=2026)
    assert md["tam_basis"] == "company_quote"
    assert "market_size_label" not in md and not (_PROJ_KEYS & set(md))


def test_a_global_row_bug_never_costs_the_report(monkeypatch, caplog):
    import logging
    import app.services.industry_global_market as glob

    def boom(**kw):
        raise RuntimeError("global table exploded")
    monkeypatch.setattr(glob, "project_global_market", boom)
    caplog.set_level(logging.ERROR)
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    _apply_tam_source(md, {"tam_source_quote": ""}, _chips_dossier(), start_year=2026, ticker="NVDA")
    assert md["tam_basis"] == "measured" and md["current_tam"] == 116.2
    assert not ({"market_size_label", "scope_note"} | _PROJ_KEYS) & set(md)
    assert any("ticker=NVDA" in r.getMessage() and "step=tam_projection" in r.getMessage()
               for r in caplog.records)


def test_the_production_call_shape_builds_the_global_row(monkeypatch):
    """Review 2026-10-24: production calls `_apply_tam_source` WITHOUT `start_year`; every other
    global test passed one, so dropping the current-year default survived every test."""
    import app.services.industry_tam_projection as proj

    monkeypatch.setattr(proj, "current_year_et", lambda now=None: 2027)
    md = _md_with_zero_tam()
    md["cagr_5yr"] = None
    _apply_tam_source(md, {"tam_source_quote": ""}, _chips_dossier(), ticker="NVDA")
    assert md["projection_basis"] == "global_estimate" and md["market_size_label"] == "Global chip market"
    assert (md["projection_year"], md["projection_tam"]) == (2027, 1124.7)


# ── "Live Data as of …": New York's clock, labelled ET (owner rule, 2026-10-29) ──────
#
# The fallback header (a report with no close date) printed the UTC clock with no label:
# from 8 PM ET it named TOMORROW ("Oct 30, 12:15 AM" for 8:15 PM ET on Oct 29). One report
# is shared by every viewer, so it is New York time, never a phone's zone. The close date
# itself is a date-only value and is printed as written.

from app.services.agents.ticker_report_data_collector import (  # noqa: E402
    _format_close_date,
    _format_live_date,
)

_UTC = timezone.utc


@pytest.mark.parametrize("now,expected", [
    # EDT (until 2026-11-01): 20:31 UTC is 4:31 PM in New York.
    (datetime(2026, 10, 29, 20, 31, tzinfo=_UTC), "Live Data as of Oct 29, 4:31 PM ET"),
    # The 8 PM ET / midnight UTC boundary: the UTC clock already reads Oct 30, 12:15 AM.
    (datetime(2026, 10, 30, 0, 15, tzinfo=_UTC), "Live Data as of Oct 29, 8:15 PM ET"),
    # The EST side (from 2026-11-01): the offset is five hours, not four.
    (datetime(2026, 11, 2, 21, 5, tzinfo=_UTC), "Live Data as of Nov 2, 4:05 PM ET"),
    # ... so the UTC day turns at 7 PM ET.
    (datetime(2026, 11, 3, 0, 30, tzinfo=_UTC), "Live Data as of Nov 2, 7:30 PM ET"),
    # Midnight and noon on the 12-hour clock.
    (datetime(2026, 11, 3, 5, 0, tzinfo=_UTC), "Live Data as of Nov 3, 12:00 AM ET"),
    (datetime(2026, 11, 3, 17, 0, tzinfo=_UTC), "Live Data as of Nov 3, 12:00 PM ET"),
    # An aware instant in another zone (Tokyo, already Oct 30) is the same New York moment.
    (datetime(2026, 10, 30, 9, 15, tzinfo=timezone(timedelta(hours=9))),
     "Live Data as of Oct 29, 8:15 PM ET"),
])
def test_the_live_date_is_new_york_time_labelled_et(now, expected):
    assert _format_live_date(now) == expected


def test_a_naive_generation_time_is_read_as_utc():
    """The caller passes `datetime.now(timezone.utc)`; a naive value is that same UTC clock,
    never the server's local zone."""
    assert _format_live_date(datetime(2026, 10, 30, 0, 15)) == "Live Data as of Oct 29, 8:15 PM ET"


def test_the_label_never_hard_codes_est_or_edt():
    for now in (datetime(2026, 7, 1, 16, 0, tzinfo=_UTC), datetime(2026, 12, 1, 16, 0, tzinfo=_UTC)):
        text = _format_live_date(now)
        assert text.endswith(" ET") and "EST" not in text and "EDT" not in text, text


def test_the_close_date_is_printed_as_written_at_the_utc_day_boundary():
    """A date-only close never moves through a zone, even when the generation instant is
    already the next UTC day."""
    late = datetime(2026, 10, 30, 0, 15, tzinfo=_UTC)
    assert _format_close_date("2026-10-28", late) == "As of Oct 28, 2026 close"
    assert _format_close_date("2026-11-02", datetime(2026, 11, 3, 4, 59, tzinfo=_UTC)) == (
        "As of Nov 2, 2026 close")


@pytest.mark.parametrize("bad", [None, "", "2026-13-45", "not-a-date",
                                 "2026-10-28T20:00:00Z", 20261028])
def test_a_missing_or_malformed_close_date_falls_back_to_the_et_live_date(bad):
    """Including a non-string, which used to raise TypeError out of the section builder."""
    late = datetime(2026, 10, 30, 0, 15, tzinfo=_UTC)
    assert _format_close_date(bad, late) == "Live Data as of Oct 29, 8:15 PM ET"


def test_the_section_builder_labels_a_report_without_a_close_in_et(monkeypatch):
    """Through the real `_compute_metrics` → `_build_sections` call site: no usable daily bar
    → no close date → `meta["live_date"]` is the generation time on New York's clock.
    Mutation: `_build_sections` formatting the UTC clock again."""
    from app.services.agents import ticker_report_data_collector as C

    class _EmptyLookup:
        def get_benchmark_series(self, industry, sector, metrics, period_type):
            return {m: {} for m in metrics}

        def get_benchmarks(self, industry, sector, metrics, period_type):
            return {m: {} for m in metrics}

        def get_current_benchmarks(self, industry, sector, metrics):
            return {}

    monkeypatch.setattr("app.services.sector_benchmark_lookup.get_sector_benchmark_lookup",
                        lambda: _EmptyLookup())
    coll = C.TickerReportDataCollector.__new__(C.TickerReportDataCollector)
    out = C.CollectedTickerData(ticker="XYZ", persona_key="warren_buffett")
    out.profile = {"companyName": "XYZ Corp", "exchangeShortName": "NYSE",
                   "sector": "Industrials", "industry": "Conglomerates"}
    out.quote = {"price": 50.0}
    out.historical = {"historical": [{"date": "", "close": None}]}   # no usable bar
    before = datetime.now(_UTC)
    coll._compute_metrics(out)
    coll._build_sections(out)
    after = datetime.now(_UTC)
    assert out.computed["price_close_date"] is None
    assert out.meta["live_date"] in {_format_live_date(before), _format_live_date(after)}
    assert out.meta["live_date"].endswith(" ET")


# ── The macro block's "Updated <day>": New York's calendar (owner rule, 2026-10-29) ──────

@pytest.mark.parametrize("now,label", [
    # EDT: 00:15 UTC on Oct 30 is 8:15 PM on Oct 29 in New York; the UTC date was the 30th.
    (datetime(2026, 10, 30, 0, 15, tzinfo=_UTC), "Updated Oct 29, 2026"),
    # EST: the UTC day turns at 7 PM ET.
    (datetime(2027, 1, 15, 0, 30, tzinfo=_UTC), "Updated Jan 14, 2027"),
    (datetime(2027, 1, 15, 5, 0, tzinfo=_UTC), "Updated Jan 15, 2027"),
    # Mid-day: both calendars agree. A naive instant is UTC.
    (datetime(2026, 10, 29, 15, 0), "Updated Oct 29, 2026"),
])
def test_the_macro_updated_day_is_new_yorks(now, label):
    from app.services.agents.ticker_report_data_collector import _macro_updated_label

    assert _macro_updated_label(now) == label


def test_the_macro_block_reads_its_day_through_the_new_york_helper():
    """`macro_data.last_updated` has one writer and it goes through the helper: a UTC
    `strftime("Updated …")` beside the report's ET stamps named tomorrow from 8 PM ET."""
    import inspect

    from app.services.agents import ticker_report_data_collector as coll

    src = inspect.getsource(coll)
    assert src.count('"last_updated": _macro_updated_label(),') == 1
    assert src.count('strftime("Updated %b %d, %Y")') == 1, "a second Updated-date writer appeared"


# ── Recent Price Movement: size floor, earnings context, S&P comparison ──────
# Owner decisions 2026-10-31. Intel fell 20.6% in 30 days into its Oct 29 report; with
# σ ≈ 5% a day that scored z 0.87, so no earnings date or headline was looked at and the
# insight called it "routine trading … not a fundamental change". These pin the fix.

import json as _json

from app.integrations.fmp import EmptyAfterFailure as _EAF
from app.services.agents import ticker_report_data_collector as _col

_INTC_LAST = date(2026, 10, 29)          # a Thursday — the report day
_INTC_ROWS = [
    {"symbol": "INTC", "date": "2027-01-28", "epsActual": None, "epsEstimated": 0.2898,
     "revenueActual": None, "revenueEstimated": 15968180000},
    {"symbol": "INTC", "date": "2026-10-29", "epsActual": 0.52, "epsEstimated": 0.4066,
     "revenueActual": 16513000000, "revenueEstimated": 16555180000},
    {"symbol": "INTC", "date": "2026-07-23", "epsActual": 0.42, "epsEstimated": 0.2173,
     "revenueActual": 16128000000, "revenueEstimated": 14434850000},
]


def _intel_shaped(n: int = 200, window: int = 22, move: float = -0.206):
    """A volatile stock (alternating ±5% sessions, σ ≈ 5%) whose last `window` sessions
    lose `move` overall with no session above 6% — the shape that scored Typical."""
    dates = _trading_days(_INTC_LAST, n)
    prices = [100.0]
    for i in range(1, n - window):
        prices.append(prices[-1] * (1.05 if i % 2 else 1 / 1.05))
    ref = prices[-1]
    per = (1 + move) ** (1 / window)
    for i in range(window):
        wiggle = 1.04 if i % 2 else 1 / 1.04
        prices.append(prices[-1] * per * wiggle)
    # land exactly on the target move (the wiggle leaves a small residue)
    prices[-1] = round(ref * (1 + move), 4)
    return prices, dates


def _spy(start: date, end: date, pct: float):
    days = _trading_days(end, 80)
    series = [(d, 500.0) for d in days if d <= start]
    after = [d for d in days if d > start]
    for i, d in enumerate(after, 1):
        series.append((d, 500.0 * (1 + pct / 100 * i / len(after))))
    return series


def test_intel_shaped_month_into_its_report_is_floored_and_carries_the_report():
    prices, dates = _intel_shaped()
    spy = _spy(date(2026, 9, 29), _INTC_LAST, 0.9)
    pa = _build_price_action(
        prices, prices[-1], [], [], recent_price_dates=dates,
        earnings_rows=list(_INTC_ROWS), market_series=spy, today=date(2026, 10, 30),
    )
    assert pa["window_label"] == "Last 30 Days" and pa["change_pct"] == -20.6
    assert pa["z_score"] is not None and pa["z_score"] < 1.0      # the floor lifts it, not z
    assert pa["tier"] == "Notable" and pa["tag"] == "Notable"
    assert pa["_floor"]["reason"] == "window_move"
    assert pa["event"] is None                                     # a last-bar report never anchors
    assert pa["_change_days"] == 22                                # SESSIONS, not calendar days
    assert pa["sigma_daily_pct"] is not None
    assert pa["expected_band_pct"] is None                         # "Hide it when floored"
    ec = pa["_earnings"]
    assert ec["date"] == "2026-10-29" and ec["position"] == "on_last_bar"
    assert ec["eps_result"] == "beat" and ec["eps_surprise_pct"] == 27.9
    assert ec["revenue_result"] == "in_line" and ec["reaction_pct"] is None
    mk = pa["_market"]
    assert mk["read"] == "company_specific" and abs(mk["change_pct"] - 0.9) < 0.11
    assert mk["start"] == "2026-09-29" and mk["end"] == "2026-10-29"
    assert pa["_window_start"] == "2026-09-29" and pa["_last_bar"] == "2026-10-29"
    _json.dumps(pa, allow_nan=False)                               # the collection cache's rule


def test_the_session_after_the_report_anchors_since_the_report_as_a_reaction():
    """Add the −28.6% session: the card reads "Since Oct 29", and a BEAT followed by a crash
    is an "Earnings Reaction", never an "Earnings Miss"."""
    prices, dates = _intel_shaped()
    prices.append(round(prices[-1] * (1 - 0.286), 4))
    dates.append(date(2026, 10, 30))
    pa = _build_price_action(
        prices, prices[-1], [], [], recent_price_dates=dates,
        earnings_rows=list(_INTC_ROWS), today=date(2026, 10, 31),
    )
    assert pa["window_label"] == "Since Oct 29"
    assert pa["tag"] == "Earnings Reaction"
    assert pa["event"]["tag"] == "Earnings Reaction"
    assert pa["_change_days"] == 1
    assert pa["tier"] in ("Unusual", "Extreme")
    assert pa["_earnings"]["position"] == "inside_window"
    assert pa["_earnings"]["reaction_pct"] < -25
    assert pa["_market"] is None                                   # no SPY series given
    assert pa["expected_band_pct"] is not None                     # z lifted it, not the floor


@pytest.mark.parametrize("reaction,eps,tag", [
    (-15.0, "beat", "Earnings Reaction"),
    (-15.0, "miss", "Earnings Miss"),
    (-15.0, None, "Earnings Miss"),          # EPS unknown → the old price-only rule
    (5.0, "beat", "Earnings Beat"),
    (5.0, "miss", "Earnings Reaction"),
    (2.0, "beat", "Earnings Reaction"),
    (None, "beat", "Earnings Reaction"),
    (5.0, "in_line", "Earnings Reaction"),
])
def test_the_earnings_tag_needs_the_result_and_the_price_to_agree(reaction, eps, tag):
    assert _col._earnings_tag(reaction, eps) == tag


def test_earnings_events_keep_only_reports_that_happened():
    as_of = date(2026, 10, 30)
    rows = [
        {"date": "2026-10-29", "epsActual": None},                         # pending, arrived
        {"date": "2026-10-29", "epsActual": 0.5, "epsEstimated": 0.4},     # same day, reported
        {"date": "2026-11-05", "epsActual": None},                         # upcoming
        {"date": "2026-08-10", "epsActual": None},                         # leftover: 9d after a report
        {"date": "2026-08-01", "epsActual": 0.3},
        {"date": "2026-06-01", "epsActual": None},                         # lone pending, long past
        {"date": "garbage"}, {"date": None}, "x", None, {"epsActual": 1.0},
    ]
    events = _col._earnings_events(rows, as_of)
    # the lone pending row from June is months old: a leftover/estimate, not a report
    assert [e["date"].isoformat() for e in events] == ["2026-08-01", "2026-10-29"]
    assert events[-1]["reported"] is True                                  # the reported row won
    # a pending row BEFORE a real report (within 21 days) is a leftover too
    assert _col._earnings_events(
        [{"date": "2026-10-20", "epsActual": None}, {"date": "2026-10-29", "epsActual": 0.5}],
        as_of,
    )[0]["date"] == date(2026, 10, 29)


def test_eps_and_revenue_against_estimates_refuse_bad_figures():
    assert _col._eps_vs_estimate({"epsActual": 5.2, "epsEstimated": 0.52}) == {}   # digit shift
    assert _col._eps_vs_estimate({"epsActual": float("nan"), "epsEstimated": 0.4}) == {}
    assert _col._eps_vs_estimate({"epsActual": "x", "epsEstimated": 0.4}) == {}
    zero = _col._eps_vs_estimate({"epsActual": 0.05, "epsEstimated": 0.0})
    assert zero["eps_surprise_pct"] is None and zero["eps_result"] == "beat"
    assert _col._eps_vs_estimate({"epsActual": 1.005, "epsEstimated": 1.0})["eps_result"] == "in_line"
    assert _col._eps_vs_estimate({"epsActual": -0.30, "epsEstimated": -0.20})["eps_result"] == "miss"
    assert _col._revenue_vs_estimate({"revenueActual": 9e9, "revenueEstimated": 1e9}) == {}  # 800%
    assert _col._revenue_vs_estimate({"revenueActual": 1e9, "revenueEstimated": 0}) == {}
    assert _col._revenue_vs_estimate({"revenueActual": -1, "revenueEstimated": 1e9}) == {}
    rev = _col._revenue_vs_estimate({"revenueActual": 1.05e9, "revenueEstimated": 1e9})
    assert rev == {"revenue_surprise_pct": 5.0, "revenue_result": "above"}


def test_a_failed_earnings_fetch_is_could_not_be_checked_not_no_report():
    from app.services.agents import narrative_prompts as npr
    from app.services.agents.persona_config import get_persona_config

    prices, dates = _intel_shaped()
    pa = _build_price_action(
        prices, prices[-1], [], [], recent_price_dates=dates,
        earnings_rows=_EAF("429 after retries"), today=date(2026, 10, 30),
    )
    assert pa["_earnings"] is None and pa["_earnings_unavailable"] is True
    prompt = npr._price_action_narrative_prompt(
        get_persona_config("warren_buffett"), "EVIDENCE", {"price_action": pa})
    assert "EARNINGS: Could not be checked" in prompt
    # the cleaner keeps the failure marker
    assert getattr(_col._clean_earnings_rows(_EAF("x"), "INTC"), "fetch_failed", False)


def test_the_settle_step_keeps_the_failed_marker_for_earnings_rows():
    out = _col.CollectedTickerData(ticker="INTC", persona_key="warren_buffett")
    _col._settle_pass1_result(out, "earnings_rows", RuntimeError("503"), [], "INTC")
    assert getattr(out.earnings_rows, "fetch_failed", False) is True


def test_clean_earnings_rows_drops_other_symbols_and_undated_rows():
    rows = [{"symbol": "INTC", "date": "2026-10-29"}, {"symbol": "AMD", "date": "2026-10-28"},
            {"symbol": "", "date": "2026-07-23"}, {"symbol": "INTC"}, "junk"]
    assert [r["date"] for r in _col._clean_earnings_rows(rows, "intc")] == ["2026-10-29", "2026-07-23"]
    assert _col._clean_earnings_rows(None, "INTC") == []


def test_an_ordinary_move_with_a_report_inside_the_window_still_hunts_and_stays_typical():
    """Size and cause are separate: a quiet month with a report in it opens the reason
    hunt (the report reaches the prompt) but the tier stays Typical."""
    dates = _trading_days(_INTC_LAST, 120)
    prices = [100.0 * (1.01 if i % 2 else 1 / 1.01) ** (i % 2) for i in range(120)]
    rows = [{"date": dates[-8].isoformat(), "epsActual": 1.1, "epsEstimated": 1.0}]
    pa = _build_price_action(prices, prices[-1], [], [], recent_price_dates=dates,
                             earnings_rows=rows, today=date(2026, 10, 30))
    assert pa["tier"] == "Typical" and pa["_floor"] is None
    assert pa["_earnings"]["position"] == "inside_window"
    assert pa["_earnings"]["eps_result"] == "beat"
    assert pa["event"] is None            # its own since-event move is not Notable → no anchor
    assert pa["expected_band_pct"] is not None


def test_a_report_in_the_window_opens_the_hunt_so_its_headlines_reach_the_prompt():
    """A quiet month (no floor, z < 1) with a report inside it still scans the news: a
    dated guidance headline reaches `_news_headlines` (without the report it would not)."""
    dates = _trading_days(_INTC_LAST, 120)
    prices = [100.0 * (1.01 if i % 2 else 1 / 1.01) ** (i % 2) for i in range(120)]
    news = [{"title": "Company cuts outlook for the year", "text": "", "site": "wire.com",
             "publishedDate": dates[-6].isoformat() + " 08:00:00"}]
    rows = [{"date": dates[-8].isoformat(), "epsActual": 1.1, "epsEstimated": 1.0}]
    with_report = _build_price_action(prices, prices[-1], [], news, recent_price_dates=dates,
                                      earnings_rows=rows, today=date(2026, 10, 30))
    without = _build_price_action(prices, prices[-1], [], news, recent_price_dates=dates,
                                  earnings_rows=[], today=date(2026, 10, 30))
    assert [h["tag"] for h in with_report["_news_headlines"]] == ["Guidance Cut"]
    assert without["_news_headlines"] == [] and without["tier"] == "Typical"


def test_a_ten_percent_session_in_the_last_30_days_floors_the_window():
    dates = _trading_days(_INTC_LAST, 200)
    prices = [100.0 * (1.03 if i % 2 else 1 / 1.03) ** (i % 2) for i in range(200)]
    prices[-5] = prices[-6] * 0.88          # a −12% session five sessions ago …
    for i in range(-4, 0):                  # … mostly retraced
        prices[i] = prices[i - 1] * 1.03
    pa = _build_price_action(prices, prices[-1], [], [], recent_price_dates=dates,
                             earnings_rows=[], today=date(2026, 10, 30))
    assert pa["tier"] == "Notable"
    assert pa["_floor"]["reason"] == "single_session"
    assert pa["_floor"]["session_move_pct"] == -12.0
    assert pa["_floor"]["session_date"] == dates[-5].isoformat()
    assert pa["expected_band_pct"] is None


def test_a_big_session_older_than_30_days_does_not_floor():
    dates = _trading_days(_INTC_LAST, 200)
    prices = [100.0 * (1.03 if i % 2 else 1 / 1.03) ** (i % 2) for i in range(200)]
    prices[-40] = prices[-41] * 0.88        # ~8 weeks ago
    for i in range(-39, 0):
        prices[i] = prices[-40] * (1.03 if i % 2 else 1.0)
    pa = _build_price_action(prices, prices[-1], [], [], recent_price_dates=dates,
                             earnings_rows=[], today=date(2026, 10, 30))
    assert pa["_floor"] is None and pa["tier"] == "Typical"


def test_a_last_bar_headline_never_anchors_but_still_reaches_the_prompt():
    prices, dates = _intel_shaped()
    news = [{"title": "Intel lowers guidance for Q4", "text": "", "site": "x.com",
             "publishedDate": "2026-10-29 16:30:00"}]
    pa = _build_price_action(prices, prices[-1], [], news, recent_price_dates=dates,
                             earnings_rows=[], today=date(2026, 10, 30))
    assert pa["event"] is None and pa["window_label"] == "Last 30 Days"
    assert [h["title"] for h in pa["_news_headlines"]] == ["Intel lowers guidance for Q4"]


def test_with_unknown_sigma_a_last_bar_report_still_never_anchors():
    """Fewer than 30 closes → σ unknown, so the per-catalyst size check is skipped; the
    last-bar rule alone must keep a report dated on the final bar from relabelling the
    window "Since <date>" over the window's own numbers."""
    dates = _trading_days(_INTC_LAST, 20)
    prices = [100.0] * 19 + [75.0]
    pa = _build_price_action(prices, 75.0, [], [], recent_price_dates=dates,
                             earnings_rows=[{"date": "2026-10-29", "epsActual": 0.1,
                                             "epsEstimated": 0.3}],
                             today=date(2026, 10, 30))
    assert pa["sigma_daily_pct"] is None
    assert pa["event"] is None and pa["window_label"].startswith("Last ")
    assert pa["tag"] == pa["tier"] == "Notable"            # the floor: −25%
    assert pa["_earnings"]["position"] == "on_last_bar"


def test_event_anchored_change_days_count_sessions_not_calendar_days():
    """A catalyst 10 sessions back (14 calendar days) → `_change_days` 10, and z/band use
    √10, not √14."""
    dates = _trading_days(_INTC_LAST, 200)
    prices = [100.0 * (1.01 if i % 2 else 1 / 1.01) ** (i % 2) for i in range(200)]
    for i in range(-10, 0):
        prices[i] = prices[i - 1] * 1.02    # +22% over the last 10 sessions
    ev_day = dates[-11]
    rows = [{"date": ev_day.isoformat(), "epsActual": 2.0, "epsEstimated": 1.5}]
    pa = _build_price_action(prices, prices[-1], [], [], recent_price_dates=dates,
                             earnings_rows=rows, today=date(2026, 10, 30))
    assert pa["window_label"] == f"Since {ev_day.strftime('%b')} {ev_day.day}"
    assert pa["_change_days"] == 10
    sigma = pa["sigma_daily_pct"] / 100
    assert pa["z_score"] == pytest.approx(abs(pa["change_pct"]) / (sigma * 10 ** 0.5 * 100), abs=0.02)


def test_the_market_comparison_refuses_a_stale_or_short_series():
    prices, dates = _intel_shaped()
    stale = [(d, v) for d, v in _spy(date(2026, 9, 29), _INTC_LAST, 1.0) if d <= date(2026, 10, 15)]
    pa = _build_price_action(prices, prices[-1], [], [], recent_price_dates=dates,
                             earnings_rows=[], market_series=stale, today=date(2026, 10, 30))
    assert pa["_market"] is None
    short = [(d, v) for d, v in _spy(date(2026, 9, 29), _INTC_LAST, 1.0) if d >= date(2026, 10, 10)]
    pa2 = _build_price_action(prices, prices[-1], [], [], recent_price_dates=dates,
                              earnings_rows=[], market_series=short, today=date(2026, 10, 30))
    assert pa2["_market"] is None


@pytest.mark.parametrize("stock,market,read", [
    (-20.6, 0.9, "company_specific"),
    (-20.0, -12.0, "market_wide"),
    (-20.0, -6.0, "partly_market"),
    (0.5, 3.0, None),                      # the stock barely moved → no read
    (2.0, 10.0, "market_larger"),          # the market moved far more: not "in step"
    (-1.5, -8.0, "market_larger"),
    (-10.0, -15.0, "market_wide"),         # share 1.5 is still in step
])
def test_market_read_bands(stock, market, read):
    series = [(date(2026, 9, 29), 100.0), (date(2026, 10, 29), 100.0 * (1 + market / 100))]
    mk = _col._market_comparison(stock, date(2026, 9, 29), date(2026, 10, 29), series)
    assert mk["read"] == read


def test_a_late_collection_does_not_drift_out_of_its_own_window():
    """Every window and scan anchors on the chart's LAST BAR: the same fixture read
    months later (or after 20:00 ET, already 'tomorrow' in UTC) gives the same card."""
    prices, dates = _intel_shaped()
    a = _build_price_action(prices, prices[-1], [], [], recent_price_dates=dates,
                            earnings_rows=list(_INTC_ROWS), today=date(2026, 10, 30))
    b = _build_price_action(prices, prices[-1], [], [], recent_price_dates=dates,
                            earnings_rows=list(_INTC_ROWS), today=date(2026, 12, 20))
    for k in ("window_label", "change_pct", "tier", "prices", "_change_days", "_earnings"):
        assert a[k] == b[k]
    # Once the NEXT report's date has arrived (pending, no figures yet), it is the report
    # after the chart's last close — and the prompt says its figures are not in yet.
    c = _build_price_action(prices, prices[-1], [], [], recent_price_dates=dates,
                            earnings_rows=list(_INTC_ROWS), today=date(2027, 1, 28))
    assert c["_earnings"]["position"] == "after_last_bar"
    assert c["_earnings"]["reported"] is False and c["_earnings"]["eps_result"] is None


def test_the_empty_state_carries_the_new_keys():
    pa = _build_price_action([], 10.0, [], [])
    for k in ("_earnings", "_market", "_floor"):
        assert pa[k] is None
    assert pa["_earnings_unavailable"] is False


@pytest.mark.asyncio
async def test_intraday_chart_fetches_exactly_the_detection_window():
    rows = [{"date": f"2026-10-{d:02d} {h}:00:00", "close": float(100 + d + h)}
            for d in range(20, 24) for h in (10, 11, 12, 13, 14)]
    seen = {}

    class _Spy(_FakeIntradayFMP):
        async def get_intraday_prices(self, ticker, interval="5min", from_date=None,
                                      to_date=None, extended=False):
            seen.update(from_date=from_date, to_date=to_date)
            return await super().get_intraday_prices(ticker, interval, from_date, to_date)

    from app.services.agents.ticker_report_data_collector import TickerReportDataCollector
    collector = TickerReportDataCollector(fmp=_Spy(rows))
    out = _pa_out("Notable", 7, [10.0, 11.0, 12.0])
    out.price_action_partial.update(_window_start="2026-10-20", _last_bar="2026-10-29")
    await collector._apply_intraday_chart(out)
    assert seen == {"from_date": "2026-10-20", "to_date": "2026-10-29"}


@pytest.mark.asyncio
async def test_the_macro_fetch_keeps_spys_series_for_the_market_comparison(macro_fakes):
    from app.services.agents.ticker_report_data_collector import (
        TickerReportDataCollector, _cached_market_series, _market_series_cache,
    )

    fmp, _fred = macro_fakes
    assert _cached_market_series() is None
    await TickerReportDataCollector(fmp=fmp)._fetch_macro_indicators()
    assert fmp.history_calls == 2                     # no extra FMP call for the S&P line
    series = _cached_market_series()
    assert series and series == sorted(series)        # oldest first, dated
    stamped, data = _market_series_cache["SPY"]
    _market_series_cache["SPY"] = (stamped - 3 * 3600, data)
    assert _cached_market_series() is None            # older than 2 snapshot TTLs → refused


# ── review round (2026-10-31): confirmed findings, pinned ─────────────────────

def test_a_postponed_reports_leftover_date_is_not_a_report():
    """FMP keeps a rescheduled report's ORIGINAL date as a pending row beside the real one.
    Before the real report lands no reported row is near it, so only the age rule can tell
    it is a leftover: it must not anchor "Since Oct 15" nor reach the prompt as scheduled."""
    rows = [{"date": "2026-07-24", "epsActual": 0.5, "epsEstimated": 0.4},
            {"date": "2026-10-15", "epsActual": None, "epsEstimated": 0.3},
            {"date": "2026-11-05", "epsActual": None, "epsEstimated": 0.3}]
    assert [e["date"].isoformat() for e in _col._earnings_events(rows, date(2026, 10, 29))] \
        == ["2026-07-24"]
    dates = _trading_days(date(2026, 10, 28), 200)
    prices = [100.0 * (1.01 if i % 2 else 1 / 1.01) ** (i % 2) for i in range(200)]
    for i in range(-10, 0):
        prices[i] = prices[i - 1] * 0.993
    pa = _build_price_action(prices, prices[-1], [], [], recent_price_dates=dates,
                             earnings_rows=rows, today=date(2026, 10, 29))
    assert pa["_earnings"] is None
    assert not (pa["event"] or {}).get("tag", "").startswith("Earnings")
    # ...while a pending row dated TODAY (an after-close report seen at noon) still counts
    today_row = rows + [{"date": "2026-10-29", "epsActual": None}]
    assert _col._earnings_events(today_row, date(2026, 10, 29))[-1]["reported"] is False


def test_an_anchored_card_is_never_typical_when_sigma_is_known():
    """The per-catalyst check and the re-anchor score IDENTICAL inputs (both rounded): a
    catalyst kept at z 1.004 must not print Typical with the "Normal range" band."""
    import random

    # 849, 1467 and 1585 are the seeds that land on the rounding edge (found by running
    # this loop against the unrounded check); the rest keep the sweep broad.
    for seed in [849, 1467, 1585, *range(400)]:
        rng = random.Random(seed)
        dates = _trading_days(date(2026, 10, 29), 120)
        prices = [100.0]
        for _ in range(119):
            prices.append(prices[-1] * (1 + rng.gauss(0, 0.012)))
        ev = rng.randint(80, 116)
        news = [{"title": "Company agrees to acquire rival", "text": "", "site": "w",
                 "publishedDate": dates[ev].isoformat()}]
        pa = _build_price_action(prices, prices[-1], [], news, recent_price_dates=dates,
                                 earnings_rows=[], today=date(2026, 10, 30))
        if pa["event"] is not None:
            assert pa["tier"] != "Typical", seed
            assert pa["window_label"].startswith("Since "), seed


def test_a_failed_earnings_fetch_still_scans_the_news_for_an_ordinary_move():
    dates = _trading_days(_INTC_LAST, 120)
    prices = [100.0 * (1.01 if i % 2 else 1 / 1.01) ** (i % 2) for i in range(120)]
    news = [{"title": "Company lowers guidance for the year", "text": "", "site": "wire.com",
             "publishedDate": dates[-6].isoformat() + " 08:00:00"}]
    pa = _build_price_action(prices, prices[-1], [], news, recent_price_dates=dates,
                             earnings_rows=_EAF("503"), today=date(2026, 10, 30))
    assert pa["_news_scanned"] is True
    assert [h["tag"] for h in pa["_news_headlines"]] == ["Guidance Cut"]
    quiet = _build_price_action(prices, prices[-1], [], news, recent_price_dates=dates,
                                earnings_rows=[], today=date(2026, 10, 30))
    assert quiet["_news_scanned"] is False and quiet["_news_headlines"] == []


def test_a_transient_earnings_failure_keeps_the_collection_out_of_shared_caches():
    import httpx
    from app.integrations.fmp import FMPNotEntitledException

    out = _col.CollectedTickerData(ticker="INTC", persona_key="warren_buffett")
    _col._settle_pass1_result(out, "earnings_rows", httpx.ReadTimeout("slow"), [], "INTC")
    assert out.degraded_sections == ["earnings_rows:ReadTimeout"]
    assert getattr(out.earnings_rows, "fetch_failed", False) is True
    out2 = _col.CollectedTickerData(ticker="INTC", persona_key="warren_buffett")
    _col._settle_pass1_result(out2, "earnings_rows", FMPNotEntitledException("no"), [], "INTC")
    assert out2.degraded_sections == []            # a permanent refusal stays cacheable
