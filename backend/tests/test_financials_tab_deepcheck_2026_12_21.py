"""Financials tab deep check (2026-12-21): the outlier fixes behind the six cards.

Each section names the review finding it pins (the ids of the adversarial review run on
2026-12-21: EARN-B-*, GROWTH-*, PP-*, HC-*, SOC-*, RB-*, RPT-FIN-*). Every assertion fails
on the code before the fix. Hermetic: FMP and Supabase are faked; dates that depend on
"today" are built relative to the real clock.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
import logging
from datetime import datetime, timedelta, timezone

import pytest

from app.services import earnings_service as es
from app.services.earnings_service import EarningsService

_TODAY = datetime.now(timezone.utc).date()


def _d(days_from_today: int) -> str:
    return (_TODAY + timedelta(days=days_from_today)).strftime("%Y-%m-%d")


# ═══════════════════════════════════════════════════════════════════════════
# Earnings
# ═══════════════════════════════════════════════════════════════════════════


class _FakeFMP:
    def __init__(self, income, estimates=None, feed=None):
        self.income, self.estimates, self.feed = income, estimates or [], feed or []
        self.calls = 0

    async def get_income_statement(self, ticker, period="quarter", limit=20):
        self.calls += 1
        return self.income

    async def get_analyst_estimates(self, ticker, period="quarter", limit=20):
        self.calls += 1
        return self.estimates

    async def get_historical_prices(self, ticker, from_date=None, to_date=None):
        self.calls += 1
        return []

    async def get_earning_calendar_full(self, ticker, raise_errors=False):
        self.calls += 1
        return self.feed


def _svc(fake) -> EarningsService:
    svc = EarningsService.__new__(EarningsService)
    svc.fmp = fake
    svc.supabase = None
    return svc


def _inc(date_, period, fy, eps=1.0, revenue=1e9, currency="USD"):
    return {"date": date_, "period": period, "fiscalYear": fy, "epsDiluted": eps,
            "eps": eps, "revenue": revenue, "reportedCurrency": currency}


def _rel(date_, eps=1.0, eps_est=0.98, rev=1e9, rev_est=0.99e9):
    return {"date": date_, "epsActual": eps, "epsEstimated": eps_est,
            "revenueActual": rev, "revenueEstimated": rev_est}


def _q(quarters, fiscal_date):
    return next((q for q in quarters if q.fiscal_date == fiscal_date), None)


# ── EARN-B-1: one quarter per period ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_restated_quarter_is_drawn_once_and_the_restatement_wins():
    # FMP newest-first: the restated Q1 (EPS 0.9) is listed before the original (0.8).
    income = [_inc("2026-06-30", "Q2", 2026, eps=1.1),
              _inc("2026-03-31", "Q1", 2026, eps=0.9),
              _inc("2026-03-31", "Q1", 2026, eps=0.8),
              _inc("2025-12-31", "Q4", 2025, eps=0.7)]
    resp = await _svc(_FakeFMP(income))._build_earnings("XYZ")
    for series in (resp.eps_quarters, resp.revenue_quarters, resp.price_history):
        dates = [q.fiscal_date for q in series]
        assert len(dates) == len(set(dates)), dates
    assert [q.quarter for q in resp.eps_quarters] == ["Q4 '25", "Q1 '26", "Q2 '26"]
    assert _q(resp.eps_quarters, "2026-03-31").actual_value == pytest.approx(0.9)


@pytest.mark.asyncio
async def test_a_fiscal_label_clash_keeps_the_later_period_and_logs_it(caplog):
    # A fiscal-year-end change: two different period ends both labelled "Q4 '25".
    income = [_inc("2025-12-31", "Q4", 2025, eps=0.6),
              _inc("2025-09-30", "Q4", 2025, eps=0.5),
              _inc("2025-06-30", "Q3", 2025, eps=0.4)]
    with caplog.at_level(logging.WARNING, logger=es.logger.name):
        resp = await _svc(_FakeFMP(income))._build_earnings("XYZ")
    labels = [q.quarter for q in resp.eps_quarters]
    assert labels.count("Q4 '25") == 1
    assert _q(resp.eps_quarters, "2025-12-31") is not None
    assert _q(resp.eps_quarters, "2025-09-30") is None
    assert "share the label Q4 '25" in caplog.text and "XYZ" in caplog.text


@pytest.mark.asyncio
async def test_repeated_and_near_duplicate_estimates_give_one_future_quarter_each():
    income = [_inc(_d(-100), "Q1", 2026), _inc(_d(-9), "Q2", 2026)]
    nxt, after = _d(82), _d(173)
    estimates = [
        {"date": nxt, "epsAvg": 1.2, "revenueAvg": 1.1e9},
        {"date": nxt, "epsAvg": 1.2, "revenueAvg": 1.1e9},        # the SONY shape
        {"date": _d(87), "epsAvg": 1.21, "revenueAvg": 1.1e9},   # 5 days later
        {"date": after, "epsAvg": 1.3, "revenueAvg": 1.2e9},
    ]
    resp = await _svc(_FakeFMP(income, estimates))._build_earnings("XYZ")
    future = [q for q in resp.eps_quarters if q.actual_value is None]
    assert [q.fiscal_date for q in future] == [nxt, after], (
        "the real next-but-one quarter stays inside the first two gray slots"
    )


# ── EARN-B-2: a passed report day with no actuals yet ────────────────────────


@pytest.mark.asyncio
async def test_an_unfilled_report_day_stamps_the_row_stale_without_touching_the_wire():
    income = [_inc(_d(-190), "Q1", 2026), _inc(_d(-100), "Q2", 2026)]
    feed = [_rel(_d(-170)), _rel(_d(-80)),
            {"date": _d(-1), "epsActual": None, "epsEstimated": 1.0},   # reported, unfilled
            {"date": _d(89), "epsActual": None, "epsEstimated": 1.1}]
    resp = await _svc(_FakeFMP(income, [], feed))._build_earnings("XYZ")
    assert resp._tier2_stale_on == _d(-1)
    assert "_tier2_stale_on" not in resp.model_dump()
    assert "tier2" not in resp.model_dump_json()


@pytest.mark.asyncio
async def test_a_filled_or_twinned_or_old_row_keeps_the_normal_stamp():
    income = [_inc(_d(-190), "Q1", 2026), _inc(_d(-100), "Q2", 2026)]
    base = [_rel(_d(-170)), _rel(_d(-80))]
    cases = {
        "filled": base + [_rel(_d(-1)), {"date": _d(89), "epsEstimated": 1.1}],
        # A reported twin 2 days before the unfilled row: a reschedule's leftover.
        "twin": base + [_rel(_d(-3)), {"date": _d(-1), "epsEstimated": 1.0}],
        # The rescheduled real date is still ahead (within 21 days): a leftover too.
        "moved": base + [{"date": _d(-1), "epsEstimated": 1.0},
                         {"date": _d(9), "epsEstimated": 1.0}],
        # Outside the 3-day bound: FMP never filled it; stop rebuilding.
        "old": base + [{"date": _d(-10), "epsEstimated": 1.0}],
    }
    for name, feed in cases.items():
        resp = await _svc(_FakeFMP(income, [], feed))._build_earnings("XYZ")
        assert resp._tier2_stale_on is None, name


@pytest.mark.asyncio
async def test_get_earnings_upserts_the_awaiting_day_as_the_rows_stamp(monkeypatch):
    income = [_inc(_d(-190), "Q1", 2026), _inc(_d(-100), "Q2", 2026)]
    feed = [_rel(_d(-170)), _rel(_d(-80)),
            {"date": _d(-1), "epsEstimated": 1.0},
            {"date": _d(89), "epsEstimated": 1.1}]
    svc = _svc(_FakeFMP(income, [], feed))
    stamps = []
    svc._check_supabase_cache = lambda ticker, probe=None: None
    svc._upsert_supabase_cache_safe = lambda ticker, result, stamp: stamps.append(stamp)
    es._cache.pop("earnings:STMP", None)
    try:
        resp = await svc.get_earnings("STMP")
        for _ in range(100):
            if stamps:
                break
            await asyncio.sleep(0.01)
    finally:
        es._cache.pop("earnings:STMP", None)
    assert stamps == [_d(-1)], "the row reads as stale at once and keeps rebuilding"
    # The card itself is unchanged: its next date is still the pending report.
    assert resp.next_earnings_date is not None and resp.next_earnings_date.date == _d(89)


# ── EARN-B-4: a junk symbol never reaches FMP ────────────────────────────────


@pytest.mark.asyncio
async def test_a_junk_symbol_is_refused_before_any_read():
    fake = _FakeFMP([])
    svc = _svc(fake)
    for junk in ("", "   ", "ABCDEFGHIJK", "../etc", "A B", "X;Y", None):
        with pytest.raises(ValueError, match=r"^Invalid ticker symbol"):
            await svc.get_earnings(junk)
    assert fake.calls == 0


@pytest.mark.asyncio
async def test_every_symbol_form_a_caller_uses_is_still_accepted():
    for sym in ("brk-b", "BRK.B", " aapl "):
        assert es._validate_ticker(sym) == sym.strip().upper()


# ── EARN-B-5: the just-reported quarter is scored as Phase A scores it ───────


def _a2_feed_without_consensus():
    d0, d1, d2 = _d(-130), _d(-39), _d(52)
    income = [_inc(_d(-221), "Q1", 2026, eps=1.4, revenue=1e9),
              _inc(d0, "Q2", 2026, eps=1.5, revenue=1.2e10)]
    estimates = [{"date": d0, "epsAvg": 1.5, "revenueAvg": 1.2e10},
                 {"date": d1, "epsAvg": 1.70, "revenueAvg": 1.3e10},
                 {"date": d2, "epsAvg": 1.80, "revenueAvg": 1.4e10}]
    feed = [{"date": _d(-190), "epsActual": 1.4, "epsEstimated": 1.38,
             "revenueActual": 1e9, "revenueEstimated": 1e9},
            {"date": _d(-100), "epsActual": 1.55, "epsEstimated": 1.5,
             "revenueActual": 1.2e10, "revenueEstimated": 1.19e10},
            # Just reported (no income row yet), and the feed carries NO consensus.
            {"date": _d(-9), "epsActual": 1.80, "epsEstimated": None,
             "revenueActual": 1.35e10, "revenueEstimated": None}]
    return income, estimates, feed, d1


@pytest.mark.asyncio
async def test_a2_never_scores_against_the_analyst_average():
    income, estimates, feed, d1 = _a2_feed_without_consensus()
    resp = await _svc(_FakeFMP(income, estimates, feed))._build_earnings("XYZ")
    e1, r1 = _q(resp.eps_quarters, d1), _q(resp.revenue_quarters, d1)
    assert e1.actual_value == pytest.approx(1.80)
    assert e1.has_estimate is False and e1.surprise_percent is None
    assert r1.actual_value == pytest.approx(1.35e10)
    assert r1.has_estimate is False and r1.surprise_percent is None


@pytest.mark.asyncio
async def test_a2_still_screens_with_the_analyst_average():
    income, estimates, feed, d1 = _a2_feed_without_consensus()
    feed[-1] = {**feed[-1], "epsActual": 0.169, "revenueActual": 1.35e9}  # dropped digits
    resp = await _svc(_FakeFMP(income, estimates, feed))._build_earnings("XYZ")
    assert _q(resp.eps_quarters, d1) is None
    assert _q(resp.revenue_quarters, d1) is None


# ── EARN-B-3 / EARN-IOS-1: a non-USD filer whose feed is in another unit ─────


def _twd_filer(feed_rev_usd: bool):
    q1, q2, q3 = _d(-280), _d(-190), _d(-100)
    scale = 1 / 31.0 if feed_rev_usd else 1.0
    income = [_inc(q1, "Q1", 2026, eps=15.0, revenue=700e9, currency="TWD"),
              _inc(q2, "Q2", 2026, eps=16.0, revenue=760e9, currency="TWD"),
              _inc(q3, "Q3", 2026, eps=17.0, revenue=820e9, currency="TWD")]
    estimates = [{"date": q3, "epsAvg": 16.5, "revenueAvg": 800e9},
                 {"date": _d(-9), "epsAvg": 18.0, "revenueAvg": 850e9},
                 {"date": _d(82), "epsAvg": 19.0, "revenueAvg": 900e9}]
    feed = [
        {"date": _d(-260), "epsActual": 15.0 * scale, "epsEstimated": 14.8 * scale,
         "revenueActual": 700e9 * scale, "revenueEstimated": 690e9 * scale},
        {"date": _d(-170), "epsActual": 16.0 * scale, "epsEstimated": 15.9 * scale,
         "revenueActual": 760e9 * scale, "revenueEstimated": 750e9 * scale},
        # Q3's feed row has no revenue: the filed TWD figure used to be charted beside USD.
        {"date": _d(-80), "epsActual": 17.0 * scale, "epsEstimated": 16.6 * scale,
         "revenueActual": None, "revenueEstimated": None},
    ]
    return income, estimates, feed, q3


@pytest.mark.asyncio
async def test_a_usd_feed_never_shares_a_chart_with_twd_filings_or_estimates(caplog):
    income, estimates, feed, q3 = _twd_filer(feed_rev_usd=True)
    with caplog.at_level(logging.WARNING, logger=es.logger.name):
        resp = await _svc(_FakeFMP(income, estimates, feed))._build_earnings("TSM")
    revenue = [q.actual_value for q in resp.revenue_quarters if q.actual_value is not None]
    assert revenue and max(revenue) < 50e9, "no 820B TWD point beside ~25B USD ones"
    assert _q(resp.revenue_quarters, q3) is None
    assert all(q.actual_value is not None for q in resp.eps_quarters), (
        "no TWD analyst estimates as gray future dots beside USD history"
    )
    assert max(q.estimate_value for q in resp.eps_quarters) < 1.0
    assert "another unit" in caplog.text and "TSM" in caplog.text


@pytest.mark.asyncio
async def test_a_feed_in_the_reporting_currency_is_left_as_it_was():
    income, estimates, feed, q3 = _twd_filer(feed_rev_usd=False)
    resp = await _svc(_FakeFMP(income, estimates, feed))._build_earnings("BBD")
    # One unit throughout: the filed revenue still fills the quarter with no feed figure,
    # and the analyst estimates still give the future quarters.
    assert _q(resp.revenue_quarters, q3).actual_value == pytest.approx(820e9)
    assert any(q.actual_value is None for q in resp.eps_quarters)


def test_a_euro_filer_stays_inside_the_unit_band():
    income = [_inc("2026-03-31", "Q1", 2026, revenue=10e9, currency="EUR")]
    assignments = {"2026-03-31": {"revenueActual": 10.8e9}}
    assert es._feed_unit_mismatch(income, assignments, {}, ticker="SAP") is False


def test_no_comparable_quarter_changes_nothing():
    income = [_inc("2026-03-31", "Q1", 2026, revenue=10e9, currency="JPY")]
    assert es._feed_unit_mismatch(income, {}, {}, ticker="TM") is False


# ═══════════════════════════════════════════════════════════════════════════
# Growth
# ═══════════════════════════════════════════════════════════════════════════

import json
import math

from app.schemas.growth import GrowthResponse
from app.services import growth_service as gmod
from app.services import profit_power_service as ppmod
from app.services import sector_benchmark_service as sbmod
from app.services.agents.card_verdict import growth_rows_at_a_loss
from app.utils.period_labels import preferred_annual_row

from tests import test_growth_deepcheck_backend as gd


def _yr(date_, fy, revenue, currency="USD", **kw):
    return {"date": date_, "fiscalYear": str(fy), "period": "FY", "revenue": revenue,
            "reportedCurrency": currency, **kw}


def _qr(date_, period, fy, revenue, currency="USD"):
    return {"date": date_, "period": period, "fiscalYear": str(fy), "revenue": revenue,
            "reportedCurrency": currency}


def _by_label(points):
    labels = [p["period"] for p in points]
    assert len(labels) == len(set(labels)), labels
    return {p["period"]: p for p in points}


# ── GROWTH-B-1: one bar per label ────────────────────────────────────────────


def test_a_june_to_december_year_end_change_draws_the_full_year_not_the_stub(caplog):
    rows = [  # FMP newest-first
        _yr("2025-12-31", 2025, 240.0),
        _yr("2024-12-31", 2024, 115.0),   # the six-month transition period, labelled 2024
        _yr("2024-06-30", 2024, 220.0),
        _yr("2023-06-30", 2023, 200.0),
    ]
    with caplog.at_level(logging.WARNING, logger=gmod.logger.name):
        points = gmod._compute_growth_points(rows, "revenue", False, ticker="FYX")
    by = _by_label(points)
    assert list(by) == ["2023", "2024", "2025"]
    assert by["2024"]["value"] == 220.0 and by["2024"]["yoy_change_percent"] == 10.0
    assert by["2025"]["yoy_change_percent"] is None, "never a full year against the stub"
    assert "FYX" in caplog.text and "2024" in caplog.text and "one bar kept" in caplog.text
    assert all("_rec" not in p and "_end" not in p for p in points)


def test_a_same_date_restatement_is_kept_once_and_is_the_next_years_base():
    rows = [
        _yr("2025-12-31", 2025, -240.0),
        _yr("2024-12-31", 2024, -480.0),   # the restatement, listed first for its date
        _yr("2024-12-31", 2024, -477.0),
        _yr("2023-12-31", 2023, -400.0),
    ]
    by = _by_label(gmod._compute_growth_points(rows, "revenue", False, ticker="RST"))
    assert list(by) == ["2023", "2024", "2025"]
    assert by["2024"]["value"] == -480.0
    assert by["2024"]["yoy_change_percent"] == -20.0
    assert by["2025"]["yoy_change_percent"] == 50.0, "measured against the kept -480"


def test_a_quarterly_same_date_duplicate_and_a_label_clash_give_one_bar_each():
    rows = [
        _qr("2025-09-30", "Q3", 2025, 30.0), _qr("2025-09-30", "Q3", 2025, 29.0),
        _qr("2025-06-30", "Q2", 2025, 20.0),
        # A fiscal-year-end change: two different quarters both labelled "Q4 '24".
        _qr("2024-12-31", "Q4", 2024, 14.0), _qr("2024-09-30", "Q4", 2024, 13.0),
    ]
    by = _by_label(gmod._compute_growth_points(rows, "revenue", True, ticker="QDP"))
    assert by["Q3 '25"]["value"] == 30.0
    assert by["Q4 '24"]["value"] == 14.0, "the later period keeps the label"


def test_the_card_verdict_reads_the_same_row_as_the_chart():
    june = {"date": "2025-06-30", "fiscalYear": "2025", "epsDiluted": -1.0}
    stub = {"date": "2025-12-31", "fiscalYear": "2025", "epsDiluted": 0.5}
    assert preferred_annual_row([stub, june], [stub, june]) is june
    # An undated row never beats a dated one; an empty list is None.
    undated = {"fiscalYear": "2025", "epsDiluted": 9.0}
    assert preferred_annual_row([undated, june], [undated, june]) is june
    assert preferred_annual_row([], []) is None
    chart = _by_label(gmod._compute_growth_points([stub, june], "epsDiluted", False))
    assert chart["2025"]["value"] == -1.0
    row = type("Row", (), {"metric_key": "eps_growth", "period_label": "FY2025"})()
    assert growth_rows_at_a_loss([row], [stub, june], []) == {"eps_growth"}


# ── GROWTH-I-3: no YoY across a reporting-currency change ────────────────────


@pytest.mark.parametrize("old, new, expect_null", [
    ("GBP", "USD", True), ("gbp", " usd ", True), ("USD", "USD", False),
    ("", "USD", False), (None, "USD", False), ("US$", "USD", False), ("N/A", "GBP", False),
])
def test_an_annual_currency_change_nulls_only_that_yoy(old, new, expect_null, caplog):
    rows = [_yr("2024-12-31", 2024, 150.0, currency=new),
            _yr("2023-12-31", 2023, 100.0, currency=old)]
    with caplog.at_level(logging.WARNING, logger=gmod.logger.name):
        by = _by_label(gmod._compute_growth_points(rows, "revenue", False, ticker="CCY"))
    assert by["2024"]["value"] == 150.0, "the bar is kept"
    if expect_null:
        assert by["2024"]["yoy_change_percent"] is None
        assert "[growth-currency-change]" in caplog.text and "CCY" in caplog.text
    else:
        assert by["2024"]["yoy_change_percent"] == 50.0


def test_a_quarterly_currency_change_nulls_the_yoy():
    rows = [_qr("2025-03-31", "Q1", 2025, 150.0, currency="USD"),
            _qr("2024-03-31", "Q1", 2024, 100.0, currency="CNY")]
    by = _by_label(gmod._compute_growth_points(rows, "revenue", True))
    assert by["Q1 '25"]["yoy_change_percent"] is None


# ── GROWTH-I-4: a half-year filer's six-month "quarters" ─────────────────────


def _bhp():
    return [_qr("2023-06-30", "Q4", 2023, 30.0), _qr("2023-12-31", "Q2", 2024, 28.0),
            _qr("2024-06-30", "Q4", 2024, 27.0), _qr("2024-12-31", "Q2", 2025, 26.0),
            _qr("2025-06-30", "Q4", 2025, 27.0)]


def test_six_month_rows_are_flagged_and_join_no_peer_value():
    points = gmod._compute_growth_points(_bhp(), "revenue", True)
    assert [p["covers_six_months"] for p in points] == [True] * 5
    assert all(p["_match_period"] == "" for p in points)
    by = _by_label(points)
    assert by["Q2 '25"]["yoy_change_percent"] == pytest.approx(-7.14, abs=0.01), (
        "a half against the same half a year before is a real YoY"
    )


def test_a_quarterly_filer_is_not_flagged_even_with_missing_rows():
    quarterly = [_qr(d, p, 2025, 10.0) for d, p in (
        ("2024-03-31", "Q1"), ("2024-06-30", "Q2"), ("2024-09-30", "Q3"),
        ("2024-12-31", "Q4"), ("2025-03-31", "Q1"))]
    assert all(p["covers_six_months"] is None for p in
               gmod._compute_growth_points(quarterly, "revenue", True))
    # Q2 and Q4 missing twice in a row: six-month gaps, but Q1 / Q3 rows (no half ends there).
    gappy = [_qr(d, p, 2025, 10.0) for d, p in (
        ("2024-03-31", "Q1"), ("2024-09-30", "Q3"), ("2025-03-31", "Q1"), ("2025-09-30", "Q3"))]
    assert all(p["covers_six_months"] is None for p in
               gmod._compute_growth_points(gappy, "revenue", True))


def test_a_cadence_switch_never_compares_a_half_with_a_quarter():
    # Quarterly through 2024, then halves: Q2 '25 (six months to Dec 2025) vs Q2 '24 (three).
    rows = [_qr("2024-03-31", "Q3", 2024, 10.0), _qr("2024-06-30", "Q4", 2024, 10.0),
            _qr("2024-09-30", "Q1", 2025, 10.0), _qr("2024-12-31", "Q2", 2025, 10.0),
            _qr("2025-06-30", "Q4", 2025, 20.5), _qr("2025-12-31", "Q2", 2026, 20.5),
            _qr("2026-06-30", "Q4", 2026, 21.0)]
    by = _by_label(gmod._compute_growth_points(rows, "revenue", True))
    assert by["Q4 '25"]["covers_six_months"] is True
    assert by["Q4 '25"]["yoy_change_percent"] is None, "never +105% from a doubled span"
    assert by["Q2 '26"]["yoy_change_percent"] is None
    assert by["Q4 '26"]["yoy_change_percent"] == pytest.approx(2.44, abs=0.01)


# ── GROWTH-B-3 / GROWTH-I-6: oversized numbers and a signed zero ─────────────


def test_an_oversized_json_integer_is_no_reading_in_every_twin():
    row = json.loads('{"date": "2025-12-31", "revenue": ' + "9" * 400 + "}")
    assert isinstance(row["revenue"], int)
    for mod in (gmod, ppmod, sbmod):
        assert mod._safe_float(row, "revenue") is None, mod.__name__
    points = gmod._compute_growth_points(
        [row, _yr("2024-12-31", 2024, 100.0)], "revenue", False)
    assert [p["period"] for p in points] == ["2024"]


def test_a_tiny_decline_is_a_plain_zero():
    yoy = gmod._compute_yoy(99.996, 100.0)
    assert yoy == 0.0 and math.copysign(1.0, yoy) == 1.0
    point = gmod.GrowthDataPointSchema(period="2025", value=1.0, yoy_change_percent=yoy)
    assert "-0.0" not in point.model_dump_json()


# ── PP-B-2 twin, GROWTH-I-1: a leg that is not a list; the reporting currency ─


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"Error Message": "Limit Reach"}, None, "text", 42])
@pytest.mark.parametrize("leg, kw", [
    ("annual_income", "annual"), ("quarterly_income", "quarterly"),
    ("annual_cashflow", "cf_annual"), ("quarterly_cashflow", "cf_quarterly"),
])
async def test_a_non_list_statement_leg_is_a_failed_leg(monkeypatch, body, leg, kw, caplog):
    fmp = gd._FakeFMP(**{kw: body})
    if body is None:  # the fake reads None as "use the default rows"
        fmp.answers[{"annual": ("income", "annual"), "quarterly": ("income", "quarter"),
                     "cf_annual": ("cash", "annual"),
                     "cf_quarterly": ("cash", "quarter")}[kw]] = None
    svc = gd._service(monkeypatch, fmp, gd._yoy_metrics_lookup())
    with caplog.at_level(logging.WARNING, logger=gmod.logger.name):
        response, degraded = await svc._build_growth("TEST")
    assert degraded == [leg] and response.degraded == [leg]
    assert "[growth-leg-not-a-list]" in caplog.text


@pytest.mark.asyncio
async def test_an_empty_statement_leg_is_not_degraded(monkeypatch):
    svc = gd._service(monkeypatch, gd._FakeFMP(annual=[]), gd._yoy_metrics_lookup())
    _response, degraded = await svc._build_growth("TEST")
    assert degraded == []


@pytest.mark.parametrize("codes, expected", [
    (["TWD", "TWD"], "TWD"), ([" usd ", "USD"], "USD"), (["TWD", "USD"], None),
    (["US$", "US$"], None), ([None, None], None), (["", "N/A"], None),
])
def test_the_reporting_currency_is_named_only_when_unanimous(codes, expected):
    income = [_yr(f"{2024 - i}-12-31", 2024 - i, 100.0, currency=c) for i, c in enumerate(codes)]
    assert gmod._reporting_currency("X", income, []) == expected


def test_a_row_with_no_charted_figure_does_not_vote_on_the_currency():
    income = [_yr("2024-12-31", 2024, 100.0, currency="TWD"),
              {"date": "2023-12-31", "reportedCurrency": "USD", "revenue": None}]
    assert gmod._reporting_currency("X", income, []) == "TWD"


def test_the_new_fields_round_trip_and_are_optional():
    body = GrowthResponse(symbol="X", eps_annual=[], eps_quarterly=[], revenue_annual=[],
                          revenue_quarterly=[]).model_dump()
    assert body["reporting_currency"] is None
    old = {k: v for k, v in body.items() if k != "reporting_currency"}
    assert GrowthResponse.model_validate(old).reporting_currency is None
    point = gmod.GrowthDataPointSchema(period="Q2 '25", value=1.0, covers_six_months=True)
    assert point.model_dump()["covers_six_months"] is True


# ═══════════════════════════════════════════════════════════════════════════
# Profit Power
# ═══════════════════════════════════════════════════════════════════════════

from app.services import _earnings_common as ecm
from app.services.profit_power_service import _build_margin_points
from app.utils.margins import newest_gross_margin_was_withheld, suspect_newest_gross_margin_date
from app.utils.period_labels import newest_filing_per_date

from tests import test_profit_power_deepcheck as ppd


def _pq(date_, period, fy, gross, op=20.0, revenue=100.0, **kw):
    return {"date": date_, "period": period, "fiscalYear": str(fy), "revenue": revenue,
            "grossProfit": gross, "operatingIncome": op, "netIncome": 10.0, **kw}


_STEADY = [_pq("2025-03-31", "Q1", 2025, 60.0), _pq("2025-06-30", "Q2", 2025, 60.0),
           _pq("2025-09-30", "Q3", 2025, 60.0), _pq("2025-12-31", "Q4", 2025, 60.0)]


# ── PP-B-3: one row per period end, the newest filing ────────────────────────


def test_a_repeated_glitch_quarter_is_drawn_once_and_withheld_on_both_surfaces():
    glitch = _pq("2026-03-31", "Q1", 2026, 99.0)
    rows = _STEADY + [glitch, dict(glitch)]
    points = _build_margin_points(rows, [], is_quarterly=True, ticker="ORCLX")
    assert [p["period"] for p in points].count("Q1 '26") == 1
    assert points[-1]["gross_margin"] is None
    schemas = [SimpleNamespace(**p) for p in points]
    assert newest_gross_margin_was_withheld(schemas) is True
    assert suspect_newest_gross_margin_date(rows) == "2026-03-31"
    assert all("_rec" not in p for p in points)


@pytest.mark.parametrize("order", ["original_first", "amendment_first"])
def test_the_newest_filing_wins_a_shared_period_end_in_either_order(order):
    original = _pq("2026-03-31", "Q1", 2026, 99.0, filingDate="2026-04-25")
    amended = _pq("2026-03-31", "Q1", 2026, 60.0, filingDate="2026-05-20")
    pair = [original, amended] if order == "original_first" else [amended, original]
    points = _build_margin_points(_STEADY + pair, [], is_quarterly=True)
    assert points[-1]["period"] == "Q1 '26" and points[-1]["gross_margin"] == 60.0
    assert suspect_newest_gross_margin_date(_STEADY + pair) is None
    annual_old = ppd._annual_row("2025-12-31", "2025", net=10.0, filingDate="2026-02-20")
    annual_new = ppd._annual_row("2025-12-31", "2025", net=7.0, filingDate="2026-05-01")
    annual = [annual_old, annual_new] if order == "original_first" else [annual_new, annual_old]
    (point,) = _build_margin_points(annual, [], is_quarterly=False)
    assert point["net_margin"] == 7.0
    cf_old = {"date": "2025-12-31", "freeCashFlow": 30.0, "acceptedDate": "2026-02-20 16:01:00"}
    cf_new = {"date": "2025-12-31", "freeCashFlow": 12.0, "acceptedDate": "2026-05-01 09:00:00"}
    cf = [cf_old, cf_new] if order == "original_first" else [cf_new, cf_old]
    (point,) = _build_margin_points([annual_new], cf, is_quarterly=False)
    assert point["fcf_margin"] == 12.0


def test_with_no_filing_dates_the_first_listed_row_is_kept():
    a, b = {"date": "2025-12-31", "x": 1}, {"date": "2025-12-31", "x": 2}
    assert newest_filing_per_date([a, b]) == [a]
    assert newest_filing_per_date([b, a]) == [b]
    undated = {"x": 3}
    assert newest_filing_per_date([undated, a, None, "junk", b]) == [undated, a]
    assert newest_filing_per_date(None) == [] and newest_filing_per_date({"date": "x"}) == []


def test_an_annual_stub_never_stands_for_its_year_on_profit_power():
    june = ppd._annual_row("2024-06-30", "2024", net=20.0)
    stub = ppd._annual_row("2024-12-31", "2024", net=5.0)
    points = _build_margin_points([stub, june], [], is_quarterly=False)
    assert [(p["period"], p["net_margin"]) for p in points] == [("2024", 20.0)]


# ── PP-B-2: a statement leg that is not a list ───────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"Error Message": "Limit Reach"}, None, "text", 42])
@pytest.mark.parametrize("leg, key", [
    ("annual_income", "get_income_statement:annual"),
    ("quarterly_income", "get_income_statement:quarter"),
    ("annual_cashflow", "get_cash_flow_statement:annual"),
    ("quarterly_cashflow", "get_cash_flow_statement:quarter"),
])
async def test_a_non_list_profit_power_leg_is_a_failed_leg(monkeypatch, body, leg, key, caplog):
    monkeypatch.setattr(ppmod, "get_sector_benchmark_lookup", lambda: ppd._FakeLookup({}, {}))
    fmp = ppd._fmp(**{key: body})
    with caplog.at_level(logging.WARNING, logger=ppmod.logger.name):
        resp, _stamp, degraded = await ppd._bare_service(fmp)._build_profit_power("ZZZ")
    assert degraded == [leg] and resp.degraded == [leg]
    assert "[pp-leg-not-a-list]" in caplog.text


# ── PP-B-4: a release whose statement has not landed ─────────────────────────


def _cal(day, actual=True):
    return {"date": day, "epsActual": 1.2 if actual else None, "epsEstimated": 1.1}


def test_the_statement_pending_check():
    today = _d(0)
    filed_old = [{"date": _d(-81), "filingDate": _d(-80)}]
    cal = [_cal(_d(-91)), _cal(today), _cal(_d(91), actual=False)]
    assert ecm.statement_pending_after_report(cal, filed_old, today) == today
    assert ecm.statement_pending_after_report(
        cal, filed_old + [{"date": _d(-1), "filingDate": today}], today) is None
    assert ecm.statement_pending_after_report(
        cal, [{"date": _d(-81), "acceptedDate": f"{_d(0)} 16:05:00"}], today) is None
    late = [_cal(_d(-20)), _cal(_d(71), actual=False)]
    assert ecm.statement_pending_after_report(late, filed_old, today) is None, "past the cap"
    assert ecm.statement_pending_after_report([_cal(_d(5), actual=False)], filed_old, today) is None
    assert ecm.statement_pending_after_report(cal, [{"date": _d(-81)}], today) is None, (
        "no filing date at all: unknown is not pending"
    )
    for junk in (None, "x", {}, [None, 5, {"date": None}]):
        assert ecm.statement_pending_after_report(junk, junk, today) is None
        assert ecm.statement_pending_after_report(cal, junk, today) is None
    assert ecm.statement_pending_after_report(cal, filed_old, "not a day") is None


@pytest.mark.asyncio
async def test_a_build_between_a_release_and_its_statement_is_stamped_tomorrow(monkeypatch):
    monkeypatch.setattr(ppmod, "get_sector_benchmark_lookup", lambda: ppd._FakeLookup({}, {}))
    quarters = [_pq(_d(-200 + 91 * i), f"Q{i + 1}", 2026, 60.0, filingDate=_d(-170 + 91 * i))
                for i in range(2)]                                   # newest filed 79 days ago
    cal = [_cal(_d(-1)), _cal(_d(90), actual=False)]
    fmp = ppd._fmp(**{"get_income_statement:quarter": quarters, "get_earning_calendar_full": cal})
    _resp, stamp, degraded = await ppd._bare_service(fmp)._build_profit_power("ZZZ")
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")
    assert degraded == [] and stamp == tomorrow
    landed = quarters + [_pq(_d(-15), "Q3", 2026, 60.0, filingDate=_d(0))]
    fmp = ppd._fmp(**{"get_income_statement:quarter": landed, "get_earning_calendar_full": cal})
    _resp, stamp, _degraded = await ppd._bare_service(fmp)._build_profit_power("ZZZ")
    assert stamp == _d(90), "once the statement is filed, the next report bounds the row"


# ═══════════════════════════════════════════════════════════════════════════
# Health Check
# ═══════════════════════════════════════════════════════════════════════════

import statistics

from app.services import health_check_service as hcmod
from app.services import health_snapshot_service as hsmod
from app.services.industry_benchmark_service import IndustryBenchmarkService
from app.services.sector_benchmark_service import METRIC_CONFIGS, SectorBenchmarkService

from tests import test_health_round2_health_check as hr2

_TTM_IMPLS = pytest.mark.parametrize(
    "ttm", [hcmod._sum_ttm_income, hsmod._sum_ttm_income], ids=["health_check", "snapshot"],
)


def _iq(end, revenue=100.0, ebit=20.0, **kw):
    return {"date": end, "revenue": revenue, "operatingIncome": ebit, **kw}


# ── HC-B-4: the trailing twelve months are four quarters in a row, or two halves ──


@_TTM_IMPLS
def test_a_repeated_quarter_is_never_counted_twice(ttm):
    q3 = _iq("2025-09-30", revenue=300.0)
    rows = [q3, dict(q3), _iq("2025-06-30"), _iq("2025-03-31")]
    assert ttm(rows) == {}, "Q3 twice + Q2 + Q1 is not twelve months"
    rows.append(_iq("2024-12-31", revenue=400.0))
    assert ttm(rows)["revenue"] == 300.0 + 100.0 + 100.0 + 400.0


@_TTM_IMPLS
@pytest.mark.parametrize("ends", [
    ("2025-09-30", "2025-06-30", "2025-03-31", "2023-12-31"),     # a missing year
    ("2025-09-30", "2025-06-30", "2025-05-31", "2025-03-31"),     # a month apart
])
def test_a_gap_or_a_crowded_quarter_is_never_twelve_months(ttm, ends):
    assert ttm([_iq(e) for e in ends]) == {}


@_TTM_IMPLS
def test_a_half_year_filer_sums_its_two_newest_halves(ttm):
    halves = [_iq("2026-06-30", 500.0, 50.0), _iq("2025-12-31", 450.0, 40.0),
              _iq("2025-06-30", 420.0, 30.0), _iq("2024-12-31", 400.0, 20.0)]
    out = ttm(list(reversed(halves)))
    assert (out["revenue"], out["operatingIncome"]) == (950.0, 90.0)


@_TTM_IMPLS
def test_an_undated_row_leaves_no_cadence_to_check(ttm):
    rows = [_iq("2025-12-31"), _iq("2025-09-30"), _iq("2025-06-30"), _iq("2025-03-31")]
    assert ttm(rows)["revenue"] == 400.0
    assert ttm(rows + [{"revenue": 5.0}]) == {}
    assert ttm(rows[:3] + [_iq("2025-02-30")]) == {}


@_TTM_IMPLS
@pytest.mark.parametrize("order", ["original_first", "amendment_first"])
def test_the_newest_filing_of_a_restated_quarter_is_summed(ttm, order):
    old = _iq("2025-12-31", revenue=999.0, filingDate="2026-02-01")
    new = _iq("2025-12-31", revenue=200.0, filingDate="2026-05-01")
    pair = [old, new] if order == "original_first" else [new, old]
    base = [_iq("2025-09-30"), _iq("2025-06-30"), _iq("2025-03-31")]
    assert ttm(pair + base)["revenue"] == 500.0


def _hc_answers(*, ratios=None, bs=None, income=None, profile=None):
    answers = hr2._answers(ratios=None if ratios is None else [ratios],
                           bs=None if bs is None else [bs])
    if income is not None:
        answers["get_income_statement"] = income
    if profile is not None:
        answers["get_company_profile"] = profile
    return answers


@pytest.mark.asyncio
async def test_a_repeated_or_gapped_quarter_in_the_fetch_never_moves_the_z(monkeypatch):
    clean = hr2._income()
    z = hr2._metric(await hr2._build(monkeypatch, _hc_answers(income=clean)), "altman_z_score")
    assert z is not None
    repeated = [clean[0], dict(clean[0], revenue=1.0, operatingIncome=1.0), *clean[1:],
                dict(hr2._QUARTER, date="2025-06-30")]
    got = hr2._metric(await hr2._build(monkeypatch, _hc_answers(income=repeated)),
                      "altman_z_score")
    assert got is not None and got.value == z.value
    gapped = [*clean[:3], dict(hr2._QUARTER, date="2024-12-31")]
    resp = await hr2._build(monkeypatch, _hc_answers(income=gapped))
    assert hr2._metric(resp, "altman_z_score") is None


@pytest.mark.asyncio
async def test_an_older_row_in_another_currency_never_refuses_the_z(monkeypatch):
    profile = dict(hr2._PROFILE, currency="USD")
    usd = [dict(r, reportedCurrency="USD") for r in hr2._income()]
    older = [*usd, dict(hr2._QUARTER, date="2025-06-30", reportedCurrency="EUR")]
    resp = await hr2._build(monkeypatch, _hc_answers(income=older, profile=profile))
    assert hr2._metric(resp, "altman_z_score") is not None


def test_the_health_services_fetch_six_quarters():
    assert hcmod.TTM_INCOME_FETCH_LIMIT == 6


# ── HC-B-1: the D/E row believes the balance-sheet witness ROE believes ─────


@pytest.mark.asyncio
async def test_a_lagging_positive_de_beside_negative_equity_is_the_negative_equity_row(
    monkeypatch,
):
    ratios = dict(hr2._RATIOS, debtToEquityRatioTTM=0.2)
    bs = dict(hr2._BS, totalStockholdersEquity=-1e9, totalDebt=2e9)
    resp = await hr2._build(monkeypatch, _hc_answers(ratios=ratios, bs=bs))
    de = hr2._metric(resp, "debt_to_equity")
    assert (de.status, de.highlighted_value, de.comparison_value, de.percent_difference) == (
        "negative", "Negative", None, None)
    assert de.value == -2.0
    assert "conservative" not in hr2._rendered(de).lower()
    assert hr2._metric(resp, "roe").highlighted_value == "N/M"
    hr2._assert_scoring_is_consistent(resp, {"roe"})


@pytest.mark.asyncio
@pytest.mark.parametrize("ratio_de, equity, debt", [
    (0.0, 0.0, 0.0),       # equity reported as zero beside a zero ratio: undefined
    (0.2, -1e9, 0.0),      # negative equity, no debt on the balance sheet
    (0.2, -1e9, None),     # negative equity, debt not reported
    (0.0, -1e9, 0.0),
])
async def test_an_undefined_de_is_left_out(monkeypatch, ratio_de, equity, debt):
    bs = dict(hr2._BS, totalStockholdersEquity=equity)
    if debt is not None:
        bs["totalDebt"] = debt
    resp = await hr2._build(monkeypatch, _hc_answers(
        ratios=dict(hr2._RATIOS, debtToEquityRatioTTM=ratio_de), bs=bs))
    assert hr2._metric(resp, "debt_to_equity") is None
    hr2._assert_scoring_is_consistent(resp, {"roe"})


@pytest.mark.asyncio
async def test_an_ordinary_de_is_still_compared_and_a_tiny_negative_never_prints_zero(
    monkeypatch,
):
    resp = await hr2._build(monkeypatch, _hc_answers(bs=dict(hr2._BS, totalDebt=125e9)))
    de = hr2._metric(resp, "debt_to_equity")
    assert de.value == 0.5 and de.comparison_value == 0.6 and de.status == "positive"
    resp = await hr2._build(monkeypatch, _hc_answers(
        ratios=dict(hr2._RATIOS, debtToEquityRatioTTM=-0.003)))
    de = hr2._metric(resp, "debt_to_equity")
    assert de.value == -0.01 and de.status == "negative"


# ── HC-B-2: a current or quick ratio of 0 is no reading ──────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("fill", [0.0, -0.5])
async def test_a_zero_filled_liquidity_ratio_is_left_out(monkeypatch, fill):
    base = await hr2._build(monkeypatch)
    ratios = dict(hr2._RATIOS, currentRatioTTM=fill, quickRatioTTM=fill)
    bs = dict(hr2._BS, totalCurrentAssets=0.0, totalCurrentLiabilities=0.0)
    resp = await hr2._build(monkeypatch, _hc_answers(ratios=ratios, bs=bs))
    assert hr2._metric(resp, "current_ratio") is None and hr2._metric(resp, "quick_ratio") is None
    assert resp.total_count == base.total_count - 2
    assert not any("Constrained" in hr2._rendered(m) for m in resp.metrics)
    hr2._assert_scoring_is_consistent(resp, set())
    low = await hr2._build(monkeypatch, _hc_answers(ratios=dict(hr2._RATIOS, currentRatioTTM=0.4)))
    assert hr2._metric(low, "current_ratio").status == "negative", "a real low ratio still fails"


# ── HC-IOS-3: a row judged without peers prints what it judged, in its colour's words ──

_BAND_WORDS = {
    "current_ratio": {"positive": ("Ample", "Healthy"), "neutral": ("Tight liquidity",),
                      "negative": ("Low liquidity",)},
    "quick_ratio": {"positive": ("Ample", "Healthy"), "neutral": ("Tight",),
                    "negative": ("Limited quick-asset",)},
    "roe": {"positive": ("Strong", "Decent"), "neutral": ("Modest",),
            "negative": ("Negative or negligible",)},
    "interest_coverage": {"positive": ("Outsized", "Comfortable"), "neutral": ("Adequate",),
                          "negative": ("Thin", "do not cover")},
    "pe_ratio": {"positive": ("Low valuation",), "neutral": ("Reasonable", "Moderate premium"),
                 "negative": ("Premium valuation",)},
    "debt_to_equity": {"positive": ("Low leverage",),
                       "neutral": ("Moderate debt", "Meaningful leverage"),
                       "negative": ("High leverage",)},
}


@pytest.mark.parametrize("metric, raws", [
    ("current_ratio", [0.79, 0.81, 1.2, 1.21, 1.30, 1.50, 1.5004, 1.51, 2.01]),
    ("quick_ratio", [0.49, 0.5004, 0.8, 1.0004, 1.2, 1.6]),
    ("roe", [-3.0, 4.99, 5.1, 12.5, 14.9, 15.004, 15.049, 15.05, 25.1]),
    ("interest_coverage", [-1.0, 1.96, 1.996, 2.004, 4.996, 5.004, 10.5]),
    ("pe_ratio", [11.0, 14.94, 14.96, 20.0, 37.0, 39.94, 39.96, 41.0]),
    ("debt_to_equity", [0.1, 0.4996, 0.7, 1.5, 1.996, 2.5]),
])
def test_the_no_peer_wording_agrees_with_the_colour_at_the_printed_value(metric, raws):
    for raw in raws:
        printed = hcmod._as_printed(metric, raw)
        status = hcmod._absolute_status(metric, printed)
        text, shown, _label = hcmod._fallback_insight(metric, printed)
        mine = _BAND_WORDS[metric][status]
        others = [w for s, ws in _BAND_WORDS[metric].items() if s != status for w in ws]
        assert any(w in text for w in mine), (metric, raw, printed, status, text)
        assert not any(w in text for w in others), (metric, raw, printed, status, text)
        decimals = 1 if metric in ("roe", "pe_ratio") else 2
        assert shown.rstrip("%") == f"{printed:.{decimals}f}", (metric, raw, shown)


def test_the_printed_value_has_no_double_rounding_gap_and_no_negative_zero():
    assert hcmod._as_printed("roe", 15.049) == 15.1, "the app prints %.1f of the 2-dp 15.05"
    assert hcmod._as_printed("interest_coverage", 1.996) == 2.0
    assert str(hcmod._as_printed("roe", -0.004)) == "0.0"


@pytest.mark.asyncio
async def test_a_no_peer_row_prints_and_judges_the_same_number(monkeypatch):
    ratios = dict(hr2._RATIOS, interestCoverageRatioTTM=1.996, currentRatioTTM=1.5004)
    bench = {k: v for k, v in hr2._BENCH.items() if k not in ("interest_coverage", "current_ratio")}
    resp = await hr2._build(monkeypatch, _hc_answers(ratios=ratios), bench=bench)
    ic, cr = hr2._metric(resp, "interest_coverage"), hr2._metric(resp, "current_ratio")
    assert (ic.value, ic.highlighted_value, ic.status) == (2.0, "2.00", "negative")
    assert "Thin" in ic.insight_text
    assert (cr.value, cr.highlighted_value, cr.status) == (1.5, "1.50", "neutral")
    assert "Tight" in cr.insight_text


# ── HC-B-2 / HC-B-3: the peer medians drop what is no reading ────────────────


def test_the_ttm_peer_medians_drop_negative_de_and_zero_filled_liquidity():
    negatives = [-8.0, -5.0, -3.0, -2.0, -1.5, -1.0, -0.5]
    positives = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.9, 1.0, 1.2, 1.5, 2.0, 2.5, 3.0]
    expected = (round(statistics.median(positives), 4), len(positives))
    assert IndustryBenchmarkService._ttm_median("debt_to_equity", negatives + positives) == expected
    _med, n = IndustryBenchmarkService._ttm_median("debt_to_equity", [0.0] * 3 + positives)
    assert n == len(positives) + 3, "a debt-free 0 is a reading"
    for metric in ("current_ratio", "quick_ratio"):
        assert IndustryBenchmarkService._ttm_median(
            metric, [0.0] * 10 + [-1.0] + positives) == expected
    _med, n = IndustryBenchmarkService._ttm_median("roe", [-0.2, 0.0] + positives)
    assert n == len(positives) + 2, "other metrics keep their own rule"


def test_the_fiscal_peer_values_follow_the_same_rules():
    sb = SectorBenchmarkService.__new__(SectorBenchmarkService)
    configs = {mc["name"]: mc for mc in METRIC_CONFIGS}
    companies = [
        {"ratios_annual": [{"date": "2025-12-31", "fiscalYear": "2025", "period": "FY",
                            "debtToEquityRatio": de, "currentRatio": cr, "quickRatio": cr}]}
        for de, cr in ((-3.0, 0.0), (0.0, 1.2), (0.8, -0.1))
    ]

    def flat(metric):
        return sorted(v for vals in sb._collect_metric_values(
            companies, configs[metric], "annual").values() for v in vals)

    assert flat("debt_to_equity") == [0.0, 0.8]
    assert flat("current_ratio") == flat("quick_ratio") == [1.2]


# ══ Signal of Confidence (2026-12-21) ═══════════════════════════════════════════════════
#
# SOC-B-1 / SOC-IOS-1: the amounts are in the statements' currency and the response now says
# which; SOC-B-2: a FAILED profile no longer reads as "same currency"; SOC-IOS-3 / -7: yields
# that were never measured are unknown, not 0.0% "Low"; SOC-IOS-5: the buyback verdict is
# graded on the share change AS PRINTED; SOC-B-4 / SOC-IOS-6: an estimated newest count is
# marked and never names the change's window; SOC-B-5: a non-string history date is skipped.

from decimal import ROUND_HALF_UP, Decimal

from app.schemas.signal_of_confidence import SignalOfConfidenceDataPointSchema
from app.schemas.ticker_report import CapitalAllocationResponse
from app.services import signal_of_confidence_service as sosmod
from app.services.agents import ticker_report_data_collector as tcoll
from app.services.signal_of_confidence_service import SignalOfConfidenceService as SoC

from tests import test_report_statement_currency_2026_12_20 as rsc
from tests import test_soc_deepcheck as socd
from tests import test_soc_preferred_dividends_and_share_glitches as spg
from tests import test_soc_round3_cashflow_reasons as r3


class _ProfileDown(rsc._AdrFMP):
    """The ADR fake with a profile leg that raises; ``quote_currency`` puts a code on the quote."""

    def __init__(self, km, *, quote_currency=None, **kw):
        super().__init__(km, **kw)
        self._quote_currency = quote_currency

    async def get_company_profile(self, ticker):
        raise RuntimeError("profile 503")

    async def get_stock_price_quote(self, ticker):
        quote = {"marketCap": rsc._TSM_USD, "price": 452.69}
        if self._quote_currency:
            quote["currency"] = self._quote_currency
        return quote


@pytest.mark.asyncio
@pytest.mark.parametrize("cur, expected", [("TWD", "TWD"), ("USD", "USD"), (None, None)])
async def test_soc_amounts_say_their_reporting_currency(cur, expected):
    resp, _, _ = await socd._wire(rsc._AdrFMP(rsc._GOOD_KM, cur=cur))._build_signal_of_confidence("TSM")
    assert resp.reporting_currency == expected
    assert resp.data_points[-1].dividend_amount == pytest.approx(129_650.0), "never converted"
    assert sosmod.SignalOfConfidenceResponse.model_validate(resp.model_dump()).reporting_currency == expected


def test_soc_reporting_currency_reads_the_charted_rows_only(caplog):
    # The chart's window is the newest `_BUYBACK_CHECK_WINDOW_ROWS` (14) days.
    assert sosmod._BUYBACK_CHECK_WINDOW_ROWS == 14
    newest = [{"date": f"{y}-{m:02d}-28", "reportedCurrency": "TWD"}
              for y in (2024, 2025) for m in range(1, 13)][-14:]
    old_usd = [{"date": f"2019-{m:02d}-28", "reportedCurrency": "USD"} for m in range(1, 13)]
    assert SoC._reporting_currency("X", newest + old_usd) == "TWD", "past the window"
    assert SoC._reporting_currency("X", newest + ["junk", None, 7]) == "TWD"
    assert SoC._reporting_currency("X", [{**r, "reportedCurrency": " twd "} for r in newest]) == "TWD"
    assert SoC._reporting_currency("X", [{"date": "2025-01-31"}]) is None
    assert SoC._reporting_currency("X", []) is None
    assert SoC._reporting_currency("X", [{**r, "reportedCurrency": "N/A"} for r in newest]) is None
    mixed = newest[:-1] + [{"date": "2025-12-31", "reportedCurrency": "USD"}]
    with caplog.at_level(logging.INFO, logger=sosmod.__name__):
        assert SoC._reporting_currency("X", mixed) is None
    assert "[soc-currency-mixed] ticker=X" in caplog.text


@pytest.mark.parametrize("ratios, expected", [
    ([{"date": "2024-12-31", "fiscalYear": "2024", "period": "FY", "dividendPerShare": 4.0,
       "reportedCurrency": "TWD"},
      {"date": "2025-12-31", "fiscalYear": "2025", "period": "FY", "dividendPerShare": 4.5,
       "reportedCurrency": "TWD"}], "TWD"),
    ([{"date": "2024-12-31", "fiscalYear": "2024", "period": "FY", "dividendPerShare": 4.0,
       "reportedCurrency": "USD"},
      {"date": "2025-12-31", "fiscalYear": "2025", "period": "FY", "dividendPerShare": 4.5,
       "reportedCurrency": "TWD"}], None),
    ([{"date": "2025-12-31", "fiscalYear": "2025", "period": "FY", "dividendPerShare": 4.5}], None),
    ("not a list", None),
])
def test_soc_per_share_currency(ratios, expected):
    years = [a.year for a in SoC._build_annual_dividends(ratios)] if isinstance(ratios, list) else []
    assert SoC._per_share_currency(ratios, years, "TSM") == expected


def test_soc_per_share_currency_ignores_years_not_shown():
    ratios = [{"date": "2019-12-31", "fiscalYear": "2019", "period": "FY", "dividendPerShare": 0,
               "reportedCurrency": "USD"},
              {"date": "2025-12-31", "fiscalYear": "2025", "period": "FY", "dividendPerShare": 4.5,
               "reportedCurrency": "TWD"}]
    assert SoC._per_share_currency(ratios, ["2025"], "TSM") == "TWD"


@pytest.mark.asyncio
async def test_a_payers_dividend_info_carries_the_per_share_currency():
    ratios = [{"date": f"{y}-12-31", "fiscalYear": str(y), "period": "FY",
               "dividendPerShare": 4.0 + (y - 2021) * 0.5, "reportedCurrency": "TWD"}
              for y in range(2021, 2026)]
    resp, _, _ = await socd._wire(
        rsc._AdrFMP(rsc._GOOD_KM, ratios=ratios))._build_signal_of_confidence("TSM")
    assert resp.dividend_info is not None
    assert resp.dividend_info.per_share_currency == "TWD"
    assert resp.dividend_info.dividend_per_share == 6.0


@pytest.mark.asyncio
async def test_a_failed_profile_never_prices_a_foreign_filers_cash_in_dollars(caplog):
    """FAILS on the old code: the empty profile read as "same currency", so TWD cash over a USD
    cap read a 22.09% dividend yield, "Very High"."""
    fmp = _ProfileDown(rsc._GOOD_KM)
    with caplog.at_level(logging.WARNING, logger=sosmod.__name__):
        resp, _, degraded = await socd._wire(fmp)._build_signal_of_confidence("TSM")
    s = resp.summary
    assert s.yields_known is False
    assert (s.dividend_yield, s.buyback_yield, s.total_yield) == (0.0, 0.0, 0.0)
    assert s.buyback_status == "N/A"
    assert {"profile", "market_cap"} <= set(degraded), "never persisted"
    assert fmp.km_calls == 0
    assert all(p.market_cap is None for p in resp.data_points)
    assert resp.reporting_currency == "TWD"
    assert "[soc-currency-unknown] ticker=TSM" in caplog.text


@pytest.mark.asyncio
async def test_a_failed_profile_keeps_a_dollar_filers_yields():
    fmp = _ProfileDown(rsc._GOOD_KM, cur="USD")
    resp, _, degraded = await socd._wire(fmp)._build_signal_of_confidence("X")
    assert resp.summary.yields_known is None
    assert resp.summary.dividend_yield == pytest.approx(22.09)
    assert "market_cap" not in degraded and fmp.km_calls == 0


@pytest.mark.asyncio
async def test_a_failed_profile_uses_the_quotes_currency_when_it_has_one():
    fmp = _ProfileDown(rsc._GOOD_KM, quote_currency="USD")
    resp, _, degraded = await socd._wire(fmp)._build_signal_of_confidence("TSM")
    assert fmp.km_calls == 1
    assert resp.summary.yields_known is None
    assert resp.summary.dividend_yield == pytest.approx(0.78)
    assert "market_cap" not in degraded and "profile" in degraded


@pytest.mark.asyncio
async def test_a_profile_without_a_currency_still_reads_one_currency():
    """A profile that ANSWERED without a code is the old, cacheable same-currency reading."""
    fmp = rsc._AdrFMP(rsc._GOOD_KM, trading=None)
    resp, _, degraded = await socd._wire(fmp)._build_signal_of_confidence("TSM")
    assert degraded == [] and fmp.km_calls == 0
    assert resp.summary.yields_known is None


def _r3_income(n=8, growth=0.0):
    return [r3._inc(d, shares=4.3e9 * (1 + growth) ** i) for i, d in enumerate(r3._QEND[-n:])]


@pytest.mark.asyncio
@pytest.mark.parametrize("cashflow", [
    [],                                                           # answered nothing
    [{"date": f"{d[:8]}15", "commonStockRepurchased": -1e9} for d in r3._QEND[-8:]],  # off-cycle
])
async def test_no_measured_cash_is_unknown_not_a_low_verdict(cashflow, caplog):
    """FAILS on the old code: every yield 0.0 and the buyback verdict "Low"."""
    with caplog.at_level(logging.WARNING, logger=sosmod.__name__):
        resp, _, degraded = await r3._wire(
            r3._FMP(cashflow=cashflow, income=_r3_income()))._build_signal_of_confidence("X")
    assert "cash_flow_statement_missing" in degraded
    assert resp.summary.yields_known is False
    assert resp.summary.buyback_status == "N/A"
    assert "[soc-yields-unmeasured] ticker=X" in caplog.text


@pytest.mark.asyncio
async def test_no_measured_cash_keeps_a_dilution_verdict():
    resp, _, _ = await r3._wire(r3._FMP(
        cashflow=[], income=_r3_income(growth=0.01)))._build_signal_of_confidence("X")
    assert resp.summary.yields_known is False
    assert resp.summary.share_count_change > 2.0
    assert resp.summary.buyback_status == "Diluting"


@pytest.mark.asyncio
async def test_measured_cash_keeps_its_yields():
    resp, _, degraded = await r3._wire(r3._FMP(
        cashflow=[r3._bb(d) for d in r3._QEND], income=_r3_income()))._build_signal_of_confidence("X")
    assert degraded == []
    assert resp.summary.yields_known is None
    assert resp.summary.buyback_yield == pytest.approx(4.0)
    assert resp.summary.buyback_status == "Very High"


@pytest.mark.asyncio
async def test_an_unpriced_newest_quarter_with_no_current_cap_is_unknown(caplog):
    """FAILS on the old code: no cap anywhere, every yield 0.0 — both verdicts read "Low"."""
    dates = socd._QEND[-2:]
    fmp = socd._FMP(cashflow=socd._aapl_like_cf(dates), income=[socd._inc(d) for d in dates],
                    quote={}, profile=[{"lastDividend": 1.01}], hist_raises=True)
    with caplog.at_level(logging.WARNING, logger=sosmod.__name__):
        resp, _, degraded = await socd._wire(fmp)._build_signal_of_confidence("AAPL")
    assert "market_cap" in degraded
    assert resp.summary.yields_known is False
    assert resp.summary.buyback_status == "N/A"
    if resp.dividend_info is not None:
        assert resp.dividend_info.status == "N/A"
    assert "[soc-yields-unpriced] ticker=AAPL" in caplog.text


@pytest.mark.asyncio
async def test_a_priced_newest_quarter_without_a_current_cap_keeps_its_yields():
    dates = socd._QEND[-2:]
    fmp = socd._FMP(cashflow=socd._aapl_like_cf(dates), income=[socd._inc(d) for d in dates],
                    quote={}, profile=[{"lastDividend": 1.01}],
                    hist=[{"date": d, "marketCap": 3.5e12} for d in dates])
    resp, _, degraded = await socd._wire(fmp)._build_signal_of_confidence("AAPL")
    assert "market_cap" not in degraded
    assert resp.summary.yields_known is None
    assert resp.summary.buyback_yield > 0 and resp.summary.buyback_status != "N/A"


def _swift_printed(pct: float) -> float:
    """Swift's `(pct * 10).rounded() / 10`: half away from zero on the EXACT double."""
    scaled = Decimal(pct * 10).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    out = float(scaled) / 10
    return 0.0 if out == 0 else out


@pytest.mark.parametrize("pct", [
    0.04, 0.05, -0.04, -0.05, 0.049999999999999996, 0.15, 0.25, 0.35, 1.95, 2.04, 2.05,
    2.049999999999999, -2.05, 12.345, 0.0, -0.0, 1e-12, 99.95,
])
def test_the_share_change_is_graded_as_the_app_prints_it(pct):
    assert sosmod._printed_share_change(pct) == _swift_printed(pct)


@pytest.mark.parametrize("bb_yield, change, expected", [
    (0.3, 0.04, "Low"),                 # prints "0.0%": not dilution (old: "Diluting (Mild)")
    (0.3, 0.05, "Diluting (Mild)"),     # prints "+0.1%"
    (0.3, 2.04, "Diluting (Mild)"),     # prints "+2.0%" (old: "Diluting")
    (0.3, 2.05, "Diluting"),            # prints "+2.1%"
    (5.0, 0.04, "Very High"),
    (0.3, -0.04, "Low"),
    (0.3, float("inf"), "Diluting"),
    (1.5, float("nan"), "Moderate"),
])
def test_the_buyback_ladder_reads_the_printed_change(bb_yield, change, expected):
    assert SoC._classify_buyback(bb_yield, change) == expected


@pytest.mark.parametrize("change, expected", [
    (0.04, "N/A"), (0.05, "Diluting (Mild)"), (2.04, "Diluting (Mild)"), (2.05, "Diluting"),
    (-1.0, "N/A"),
])
def test_the_yieldless_verdict_reads_the_printed_change(change, expected):
    assert SoC._buyback_verdict_without_yield(change) == expected


@pytest.mark.asyncio
async def test_an_estimated_newest_count_is_marked_and_never_ends_the_window():
    resp, _, degraded = await spg._wire(spg._q4_window(
        [1213] * 4 + [0], [0.115 * 1213e6] * 4 + [0.1049 * 1213e6], [0.12] * 4 + [0.10],
        buyback_q4=2.4e9, annual_avg_m=1213, cap=120e9,
    ))._build_signal_of_confidence("FLAT")
    assert degraded == []
    newest = resp.data_points[-1]
    assert newest.shares_outstanding == 1327.76 and newest.shares_estimated is True
    assert all(p.shares_estimated is None for p in resp.data_points[:-1])
    s = resp.summary
    assert s.share_count_change_from == resp.data_points[0].period
    assert s.share_count_change_to == resp.data_points[-2].period != newest.period


def _pts(*shares, estimated=()):
    return [SignalOfConfidenceDataPointSchema(
        period=f"Q{i + 1} '25", shares_outstanding=n,
        shares_estimated=True if i in estimated else None) for i, n in enumerate(shares)]


@pytest.mark.parametrize("shares, estimated_labels, window", [
    ((100.0, 110.0, 130.0), None, ("Q1 '25", "Q3 '25")),
    ((100.0, 110.0, 130.0), {"Q3 '25"}, ("Q1 '25", "Q2 '25")),
    ((None, 110.0, 130.0), None, ("Q2 '25", "Q3 '25")),
    ((100.0, 0.0, None), None, (None, None)),                 # one reported count: unknown
    ((), None, (None, None)),
])
def test_the_summary_names_the_window_it_measured(shares, estimated_labels, window):
    s = SoC.__new__(SoC)._build_summary(_pts(*shares), 1e10,
                                         estimated_share_periods=estimated_labels)
    assert (s.share_count_change_from, s.share_count_change_to) == window


def _soc_response(points, **summary):
    base = {"share_count_change": 30.0, "share_count_change_known": True,
            "share_count_change_from": "Q1 '25", "share_count_change_to": "Q3 '25",
            "buyback_status": "Diluting"}
    return sosmod.SignalOfConfidenceResponse(
        symbol="TSM", data_points=points, reporting_currency="TWD",
        summary=sosmod.SignalOfConfidenceSummarySchema(**{**base, **summary}))


def test_the_report_block_forwards_the_currency_and_the_window():
    block = tcoll._build_capital_allocation_block(_soc_response(_pts(100.0, 110.0, 130.0)))
    assert block["reporting_currency"] == "TWD"
    assert (block["share_count_change_from"], block["share_count_change_to"]) == ("Q1 '25", "Q3 '25")
    model = CapitalAllocationResponse.model_validate(block)
    assert model.reporting_currency == "TWD" and model.share_count_change_to == "Q3 '25"


def test_the_report_block_names_no_window_for_an_unknown_change():
    block = tcoll._build_capital_allocation_block(_soc_response(
        _pts(100.0), share_count_change=0.0, share_count_change_known=False))
    assert (block["share_count_change_from"], block["share_count_change_to"]) == (None, None)


def test_the_report_block_of_an_older_build_validates():
    """A SoC response from before 2026-12-21 (no currency, no window) still forwards cleanly."""
    soc = sosmod.SignalOfConfidenceResponse.model_validate({
        "symbol": "AAPL", "data_points": [{"period": "Q1 '25", "shares_outstanding": 100.0}],
        "summary": {"share_count_change": 1.0, "buyback_status": "Low"}})
    block = tcoll._build_capital_allocation_block(soc)
    assert block["reporting_currency"] is None
    assert (block["share_count_change_from"], block["share_count_change_to"]) == (None, None)
    CapitalAllocationResponse.model_validate(block)


def test_the_reports_remeasure_skips_an_estimated_count():
    pts = _pts(100.0, 110.0, 130.0, estimated=(2,))
    assert tcoll._share_count_change_over(pts) == (10.0, True)
    assert tcoll._share_count_window(pts) == ("Q1 '25", "Q2 '25")
    assert tcoll._share_count_window(_pts(100.0, estimated=())) == (None, None)


def test_a_non_string_history_date_is_skipped_not_fatal(caplog):
    rows = [{"date": 1_727_654_400, "marketCap": 1e9}, {"date": ["2025"], "marketCap": 1e9},
            {"date": "2025-09-30T00:00:00", "marketCap": 2e9}, "junk", None,
            {"date": None, "marketCap": 3e9}, {"date": "", "marketCap": 3e9},
            {"date": "2025-06-30", "marketCap": float("inf")}]
    with caplog.at_level(logging.WARNING, logger=sosmod.__name__):
        assert sosmod._build_market_cap_lookup(rows, ticker="X") == {"2025-09-30": 2e9}
    assert "[soc-mcap-bad-date] ticker=X" in caplog.text and "2 row(s)" in caplog.text


@pytest.mark.asyncio
async def test_a_bad_history_date_does_not_fail_the_build():
    dates = socd._QEND[-4:]
    hist = [{"date": d, "marketCap": 3.5e12} for d in dates] + [{"date": 20250101, "marketCap": 1.0}]
    fmp = socd._FMP(cashflow=socd._aapl_like_cf(dates), income=[socd._inc(d) for d in dates],
                    hist=hist)
    resp, _, degraded = await socd._wire(fmp)._build_signal_of_confidence("AAPL")
    assert degraded == [] and resp.summary.buyback_yield > 0


# ══ How X Makes Money (revenue breakdown) — 2026-12-21 ═════════════════════════════════════════════════
# RB-1 a thin / unnamed segmentation year that lags the income statement labelled the card with the older
# year's totals; RB-3 a sub-line under 5% was folded into "Other" before the sub-line rule saw it, and the
# double count read as invented eliminations; RB-4 the sub-line test was a raw substring ("ai" in "retail")
# and could drop a built row; RB-5 revenue <= 0 kept the segments beside a plug computed from the SIGNED
# revenue; RB-6 a stack of pieces all under 5% was one grey "Other" = 100%; RB-7 a JSON integer past any
# float raised OverflowError; and a fiscalYear echoing a Jan 1-7 close's year labelled the card a year late.

from app.services import revenue_breakdown_service as rbs
from app.services.agents import ticker_report_data_collector as rcoll
from app.services.marketing import company_news_adapter as cna

_RB = 1_000_000_000.0


def _rb_income(year, revenue, *, date=None, fiscal=None):
    return {"fiscalYear": str(fiscal if fiscal is not None else year), "date": date or f"{year}-12-31",
            "revenue": revenue, "costOfRevenue": abs(revenue) * 0.6, "operatingExpenses": abs(revenue) * 0.2,
            "incomeTaxExpense": abs(revenue) * 0.02, "netIncome": revenue * 0.15}


def _rb_seg(year, data, *, date=None, fiscal=None):
    return {"fiscalYear": fiscal if fiscal is not None else year, "date": date or f"{year}-12-31", "data": data}


def _rb_svc(seg, income):
    class _FMP:
        async def get_revenue_product_segmentation(self, *a, **k):
            return seg

        async def get_income_statement(self, *a, **k):
            return income

        async def get_earning_calendar_full(self, *a, **k):
            return []

    svc = rbs.RevenueBreakdownService.__new__(rbs.RevenueBreakdownService)
    svc.fmp, svc.supabase = _FMP(), None
    return svc


async def _rb_card(seg, income, ticker="T"):
    card, _ = await _rb_svc(seg, income)._build_revenue_breakdown(ticker)
    return card


def test_rb_payload_version_evicts_a_v6_row():
    # v8 (2026-12-24, OTHER-1) is pinned exactly in test_segment_suffix_checks_2026_12_24.py.
    assert rbs._RB_PAYLOAD_VERSION >= 7
    now = datetime.now(timezone.utc)
    entry = {"response_json": {"symbol": "T", "fiscal_year": "2025", "cost_of_sales": 1.0,
                               "operating_expense": 1.0, "tax": 0.0, "reported_revenue": 5.0,
                               "revenue_sources": [{"name": "A", "value": 5.0}], rbs._VERSION_KEY: 6}}
    assert _rb_svc([], [])._decode_cache_entry("T", entry, now) is None


# ── RB-1: a lagging thin / unnamed year never labels the card ────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("lagging", [
    {"Ford Credit": 7 * _RB},                                   # thin (7% coverage)
    {"Reportable Segment": 95 * _RB},                           # names no business
    {f"Line {i}": 4 * _RB for i in range(24)},                  # RB-6: every piece under 5%
])
async def test_a_lagging_year_with_no_split_shows_the_newest_income(lagging):
    card = await _rb_card([_rb_seg(2024, lagging)], [_rb_income(2025, 120 * _RB), _rb_income(2024, 96 * _RB)])
    assert card.fiscal_year == "2025", "the newest income year — Growth and Profit Power's year"
    assert [(s.name, s.value) for s in card.revenue_sources] == [("Total Revenue", 120 * _RB)]
    assert card.reported_revenue == 120 * _RB
    assert card.cost_of_sales == pytest.approx(120 * _RB * 0.6), "2025's costs, never 2024's"
    assert card.degraded == []


@pytest.mark.asyncio
async def test_the_fallback_income_is_the_newest_by_date_not_the_feed_order():
    income = [_rb_income(2024, 96 * _RB), _rb_income(2025, 120 * _RB)]          # oldest first
    card = await _rb_card([], income)
    assert card.fiscal_year == "2025" and card.revenue_sources[0].value == 120 * _RB


@pytest.mark.asyncio
async def test_an_older_years_real_split_still_beats_a_thin_newest_year():
    seg = [_rb_seg(2025, {"Ford Credit": 7 * _RB}), _rb_seg(2024, {"A": 60 * _RB, "C": 40 * _RB})]
    card = await _rb_card(seg, [_rb_income(2025, 100 * _RB), _rb_income(2024, 100 * _RB)])
    assert card.fiscal_year == "2024" and [s.name for s in card.revenue_sources] == ["A", "C"]


# ── RB-3 / RB-4: the sub-line rule ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("part, whole, expected", [
    ("gaming", "client and gaming", True),
    ("services", "financial services", True),
    ("cloud", "intelligent cloud", True),
    ("gaming", "client & gaming", True),
    ("ai", "retail", False),
    ("car", "carpets & rugs", False),
    ("other", "mother & baby", False),
    ("other", "other products", False),                         # a built / catch-all row: never
    ("unallocated", "unallocated corporate", False),
    ("interest paid and other", "interest paid and other income", False),
    ("", "anything", False),
    ("a+b", "x a+b y", True),                                   # regex characters are literal
])
def test_a_sub_line_is_a_whole_word_piece_of_another_row(part, whole, expected):
    assert rbs._is_sub_line(part, whole) is expected


def test_a_sub_line_under_five_percent_is_dropped_before_the_fold():
    rec = {"data": {"Data Center": 50 * _RB, "Client and Gaming": 40 * _RB, "Embedded": 10 * _RB,
                    "Gaming": 4 * _RB}}
    sources = rbs._extract_segments(rec, 100 * _RB, ticker="AMD")
    assert [s.name for s in sources] == ["Data Center", "Client and Gaming", "Embedded"]
    out, elim, outcome = rbs._reconcile_segments(sources, 100 * _RB, ticker="AMD")
    assert (outcome, elim) == ("exact", None), "no invented eliminations"
    # Without the paired revenue (an older caller) the rows fold as before: nothing is dropped blind.
    assert "Other" in [s.name for s in rbs._extract_segments(rec)]


def test_the_raw_drop_only_runs_when_it_reconciles():
    # Above revenue, but dropping the sub-line lands BELOW the band: keep every row (a gross stack).
    rec = {"data": {"Data Center": 60 * _RB, "Client and Gaming": 50 * _RB, "Gaming": 4 * _RB}}
    assert "Other" in [s.name for s in rbs._extract_segments(rec, 90 * _RB)]
    # Inside the band already: nothing to drop.
    rec2 = {"data": {"Data Center": 55 * _RB, "Client and Gaming": 43 * _RB, "Gaming": 2 * _RB}}
    assert "Other" in [s.name for s in rbs._extract_segments(rec2, 100 * _RB)]
    # No usable revenue: nothing to reconcile against, nothing dropped.
    for revenue in (None, 0.0, -5 * _RB, float("nan"), float("inf")):
        assert "Other" in [s.name for s in rbs._extract_segments(rec, revenue)], revenue


def test_a_filers_other_row_is_never_a_sub_line_of_a_named_one():
    srcs = [rbs.RevenueSourceSchema(name="Mother & Baby", value=50 * _RB),
            rbs.RevenueSourceSchema(name="Food", value=45 * _RB),
            rbs.RevenueSourceSchema(name="Other", value=10 * _RB)]
    out, elim, outcome = rbs._reconcile_segments(srcs, 95 * _RB, ticker="T")
    assert outcome == "gross" and elim == pytest.approx(10 * _RB)
    assert [s.name for s in out] == ["Mother & Baby", "Food", "Other"]


def test_a_substring_that_is_not_a_word_is_not_dropped():
    srcs = [rbs.RevenueSourceSchema(name="Retail", value=60 * _RB),
            rbs.RevenueSourceSchema(name="AI", value=45 * _RB)]
    _, elim, outcome = rbs._reconcile_segments(srcs, 60 * _RB, ticker="T")
    assert outcome == "gross" and elim == pytest.approx(45 * _RB)


# ── RB-5: revenue at or below zero ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("revenue", [0.0, -12 * _RB])
async def test_non_positive_revenue_is_the_total_revenue_bar_never_the_segments(revenue, caplog):
    seg = [_rb_seg(2025, {"Royalties": 30 * _RB, "Products": 20 * _RB}),
           _rb_seg(2024, {"A": 60 * _RB, "C": 40 * _RB})]
    with caplog.at_level(logging.WARNING, logger=rbs.__name__):
        card = await _rb_card(seg, [_rb_income(2025, revenue), _rb_income(2024, 100 * _RB)], "BIO")
    assert card.fiscal_year == "2025", "never the older year's split"
    assert [(s.name, s.value) for s in card.revenue_sources] == [("Total Revenue", 0.0)]
    assert card.reported_revenue == revenue and card.degraded == []
    assert "[revenue-seg-unreconciled] BIO" in caplog.text


def test_the_reports_raw_path_shows_no_split_for_non_positive_revenue():
    seg = [_rb_seg(2025, {"Royalties": 30.0, "Products": 20.0}), _rb_seg(2024, {"A": 60.0, "C": 40.0})]
    income = [{"date": "2025-12-31", "fiscalYear": "2025", "revenue": -5.0},
              {"date": "2024-12-31", "fiscalYear": "2024", "revenue": 100.0}]
    assert rcoll._raw_engine_inputs(seg, income, "BIO") == rcoll._empty_engine_inputs()


# ── RB-6: every piece under 5% ──────────────────────────────────────────────────────────────────────

def test_a_stack_of_small_pieces_is_no_breakdown():
    rec = {"data": {f"Line {i}": 4 * _RB for i in range(25)}}
    assert rbs._extract_segments(rec) == []
    assert rbs.names_no_segment(rec) is True, "the year WAS reported: stop at its Total Revenue bar"
    # One named row at or above 5% keeps the breakdown.
    rec["data"]["Big"] = 6 * _RB
    assert [s.name for s in rbs._extract_segments(rec)] == ["Big", "Other"]
    assert rbs.names_no_segment(rec) is False


def test_the_reports_raw_path_stops_at_a_small_pieces_year():
    seg = [_rb_seg(2025, {f"Line {i}": 4.0 for i in range(25)}), _rb_seg(2024, {"A": 60.0, "C": 40.0})]
    income = [{"date": f"{y}-12-31", "fiscalYear": str(y), "revenue": 100.0} for y in (2025, 2024)]
    assert rcoll._raw_engine_inputs(seg, income, "X") == rcoll._empty_engine_inputs()


def test_two_overflowing_rows_never_reach_the_card():
    # inf + inf: every share reads 0%, all fold into one "Other" = inf — now no breakdown at all.
    rec = {"data": {"A": 1e308, "B": 1e308}}
    assert rbs._extract_segments(rec) == []


# ── RB-7: integers past any float ───────────────────────────────────────────────────────────────────

def test_an_integer_past_any_float_is_skipped_not_fatal():
    huge = 10 ** 400
    assert rbs._safe_float({"revenue": huge}, "revenue") == 0.0
    assert rbs._safe_float_opt({"revenue": huge}, "revenue") is None
    assert [s.name for s in rbs._extract_segments({"data": {"A": huge, "B": 5 * _RB, "C": 4 * _RB}})] == ["B", "C"]
    assert rbs._explicit_eliminations({"data": {"Intersegment Eliminations": huge, "A": 1.0}}) == 0.0
    assert rbs.names_no_segment({"data": {"A": huge}}) is False


@pytest.mark.asyncio
async def test_a_card_with_an_overflowing_revenue_still_builds():
    card = await _rb_card([_rb_seg(2025, {"A": 60 * _RB, "C": 40 * _RB})],
                          [{"fiscalYear": "2025", "date": "2025-12-31", "revenue": 10 ** 400, "netIncome": 1.0}])
    assert card.reported_revenue is None and card.fiscal_year == "2025"


# ── The Jan 1-7 fiscal-year rule ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("record, year", [
    ({"fiscalYear": "2026", "date": "2026-01-03"}, "2025"),    # FMP echoing the end-date year
    ({"fiscalYear": 2026, "date": "2026-01-07"}, "2025"),
    ({"fiscalYear": "2025", "date": "2026-01-03"}, "2025"),    # already right
    ({"fiscalYear": "2026", "date": "2026-01-08"}, "2026"),    # past the spill window
    ({"date": "2026-01-03"}, "2025"),                          # no year field: date - 7 days
    ({"date": "2025-12-31"}, "2025"),
    ({"fiscalYear": 2025, "calendarYear": 2024}, "2025"),
    ({"calendarYear": 2024, "date": "2023-12-31"}, "2024"),
    ({"fiscalYear": "FY25"}, "FY25"),                          # unreadable: as before, refused downstream
    ({"date": None}, ""), ({}, ""), ({"date": "20"}, ""),
])
def test_the_card_year_follows_the_shared_fiscal_year_rule(record, year):
    assert rbs._record_year(record) == year


@pytest.mark.asyncio
async def test_a_52_53_week_filer_is_labelled_and_paired_like_growth():
    seg = [_rb_seg(2026, {"Stores": 70 * _RB, "Online": 30 * _RB}, date="2026-01-03", fiscal="2026")]
    income = [_rb_income(2026, 100 * _RB, date="2026-01-03", fiscal="2026")]
    card = await _rb_card(seg, income)
    assert card.fiscal_year == "2025" and [s.name for s in card.revenue_sources] == ["Stores", "Online"]


@pytest.mark.parametrize("row", [
    {"fiscalYear": "2026", "date": "2026-01-03"}, {"fiscalYear": 2025}, {"calendarYear": 2024},
    {"date": "2026-01-02"}, {"date": "2023-12-31"}, {}, {"fiscalYear": "FY25"},
])
def test_marketing_pairs_years_with_the_breakdowns_own_key(row):
    assert cna._row_fy(row) == rbs._record_year(row)


# ══ The report collector — 2026-12-21 ══════════════════════════════════════════════════════════════════
# GROWTH-B-2 / RPT-FIN-4 the history's growth points used a calendar-key year-ago and raw FCF (a zero-filled
# cash-flow row read -100%); RPT-FIN-2 revenue_growth_yoy paired income rows by position; RPT-FIN-3 the
# annual history label skipped the Jan 1-7 rule; RPT-FIN-1 the Revenue Engine left the 0.5-3% remainder the
# tab folds into "Other"; RPT-FIN-5 it rounded to $10K steps; PP-B-1 a profile-less bank build froze gross /
# FCF lines into a paid report; and integers past any float raised.

from app.schemas.growth import GrowthDataPointSchema, GrowthResponse
from app.schemas.profit_power import ProfitPowerDataPointSchema, ProfitPowerResponse


def _chist(income, cash_flow=(), quarterly=False):
    return rcoll._fundamentals_history_for_period(
        list(income), [], list(cash_flow), [], [], {}, quarterly=quarterly)


def _cpts(hist, key):
    return [(p["period"], p["value"]) for p in hist.get(key, [])]


def _cyr(date, revenue=None, fcf=None, *, fy=None, period="FY", cur=None):
    row = {"date": date, "period": period}
    if fy is not None:
        row["fiscalYear"] = fy
    if revenue is not None:
        row["revenue"] = revenue
    if fcf is not None:
        row["freeCashFlow"] = fcf
    if cur is not None:
        row["reportedCurrency"] = cur
    return row


def test_collector_numbers_past_any_float_are_no_reading():
    huge = 10 ** 400
    assert rcoll._safe_float({"x": huge}, "x", default=7.0) == 7.0
    assert rcoll._num_or_none(huge) is None
    assert rcoll._safe_pct_change(1e308, 1e-300) is None, "an overflow is no growth figure"
    flat = rcoll._safe_pct_change(100.00001, 100.0)
    assert flat == 0.0 and math.copysign(1.0, flat) == 1.0
    assert math.copysign(1.0, rcoll._safe_pct_change(99.99999, 100.0)) == 1.0, "never a -0.0"
    assert rcoll._safe_pct_change(110.0, 100.0) == 10.0 and rcoll._safe_pct_change(1.0, 0.0) is None


def test_a_zero_filled_cash_flow_row_is_no_fcf_growth_point():
    income = [_cyr(f"{y}-12-31", 100.0 + y - 2022) for y in (2025, 2024, 2023, 2022)]
    cf = [_cyr("2025-12-31", fcf=120.0), _cyr("2024-12-31", fcf=0.0),       # FMP's zero fill
          _cyr("2023-12-31", fcf=100.0), _cyr("2022-12-31", fcf=80.0)]
    fcf = dict(_cpts(_chist(income, cf), "fcf_growth"))
    assert "2024" not in fcf, "the card draws no bar for a zero-filled year — never -100%"
    assert fcf["2025"] is None, "a blank base is an undefined point"
    assert fcf["2023"] == 25.0


def test_an_amended_cash_flow_statement_is_the_fcf_row():
    income = [_cyr(f"{y}-12-31", 100.0) for y in (2025, 2024, 2023)]
    cf = [_cyr("2025-12-31", fcf=110.0),
          dict(_cyr("2024-12-31", fcf=80.0), filingDate="2025-02-01"),
          dict(_cyr("2024-12-31", fcf=100.0), filingDate="2025-04-01"),
          _cyr("2023-12-31", fcf=100.0)]
    assert _cpts(_chist(income, cf), "fcf_growth") == [("2024", 0.0), ("2025", 10.0)]


def test_a_negative_fcf_is_a_real_figure():
    income = [_cyr(f"{y}-12-31", 100.0) for y in (2025, 2024)]
    cf = [_cyr("2025-12-31", fcf=-50.0), _cyr("2024-12-31", fcf=100.0)]
    assert _cpts(_chist(income, cf), "fcf_growth") == [("2025", -150.0)]


def test_a_transition_stub_is_never_a_growth_base():
    income = [_cyr("2023-12-31", 120.0, fy="2023"), _cyr("2022-12-31", 55.0, fy="2022"),  # 6-month stub
              _cyr("2022-06-30", 100.0, fy="2022"), _cyr("2021-06-30", 90.0, fy="2021")]
    hist = _chist(income)
    growth = dict(_cpts(hist, "revenue_growth"))
    assert "2023" not in growth, "a full year against a six-month stub is the card's '—'"
    assert rcoll._newest_annual_revenue_yoy(income, "T") is None


def test_a_reporting_currency_change_is_no_growth_point():
    income = [_cyr("2025-12-31", 120.0, cur="USD"), _cyr("2024-12-31", 100.0, cur="EUR"),
              _cyr("2023-12-31", 90.0, cur="EUR")]
    growth = dict(_cpts(_chist(income), "revenue_growth"))
    assert "2025" not in growth and growth["2024"] == pytest.approx(11.1)


def test_a_half_year_row_is_never_compared_with_a_quarter():
    def q(date, period, revenue):
        return {"date": date, "period": period, "revenue": revenue, "fiscalYear": date[:4]}
    income = [q("2025-12-31", "Q4", 60.0), q("2025-09-30", "Q3", 55.0), q("2025-06-30", "Q2", 50.0),
              q("2025-03-31", "Q1", 45.0), q("2024-12-31", "Q4", 100.0), q("2024-06-30", "Q2", 95.0),
              q("2023-12-31", "Q4", 90.0), q("2023-06-30", "Q2", 85.0)]
    growth = dict(_cpts(_chist(income, quarterly=True), "revenue_growth"))
    assert "Q2 '25" not in growth and "Q4 '25" not in growth, "three months vs six"
    assert growth["Q2 '24"] == pytest.approx(11.8) and growth["Q4 '24"] == pytest.approx(11.1)


def test_quarterly_growth_needs_the_same_fiscal_quarter():
    def q(date, period, revenue):
        return {"date": date, "period": period, "revenue": revenue, "fiscalYear": date[:4]}
    # A quarter relabelled across a year (FMP's period field) is not a year-ago base.
    income = [q("2025-03-31", "Q1", 130.0), q("2024-03-31", "Q4", 100.0)]
    assert _cpts(_chist(income, quarterly=True), "revenue_growth") == []


def test_undated_rows_have_no_growth_point():
    income = [{"calendarYear": "2025", "revenue": 120.0}, {"calendarYear": "2024", "revenue": 100.0}]
    assert "revenue_growth" not in _chist(income), "no period end: no year-ago row, as on the card"


@pytest.mark.parametrize("income, label", [
    ([_cyr("2022-12-31", 120.0), _cyr("2022-01-01", 100.0)], ["2021", "2022"]),           # Kellanova
    ([_cyr("2026-01-03", 120.0, fy="2026"), _cyr("2025-01-04", 100.0, fy="2025")], ["2024", "2025"]),
    ([_cyr("2025-12-31", 120.0, fy="2025"), _cyr("2024-12-31", 100.0, fy="2024")], ["2024", "2025"]),
    ([_cyr("2026-02-01", 120.0, fy="2025"), _cyr("2025-02-02", 100.0, fy="2024")], ["2024", "2025"]),
])
def test_the_history_names_a_year_as_the_growth_card_does(income, label):
    from app.services.growth_service import _annual_period_label
    ratios = [dict(r, priceToEarningsRatio=10.0) for r in income]
    hist = rcoll._fundamentals_history_for_period(income, [], [], [], ratios, {}, quarterly=False)
    assert [p for p, _ in _cpts(hist, "pe")] == label
    assert sorted(_annual_period_label(r) for r in income) == label
    keys = rcoll._period_calendar_keys(income, ratios, quarterly=False)
    assert sorted(keys) == label, "the peer overlay maps the same labels"


def test_the_reports_revenue_growth_is_the_growth_cards():
    income = [_cyr("2025-12-31", 121.0, fy="2025"), _cyr("2024-12-31", 110.0, fy="2024"),
              _cyr("2023-12-31", 100.0, fy="2023")]
    assert rcoll._newest_annual_revenue_yoy(income, "T") == 10.0
    # A missing year: the old positional pair called 2025 vs 2023 "one year".
    gap = [_cyr("2025-12-31", 121.0, fy="2025"), _cyr("2023-12-31", 100.0, fy="2023")]
    assert rcoll._newest_annual_revenue_yoy(gap, "T") is None
    # The newest year reports no revenue: never -100% and never an older year's growth.
    blank = [_cyr("2025-12-31", None, fy="2025"), _cyr("2024-12-31", 110.0, fy="2024"),
             _cyr("2023-12-31", 100.0, fy="2023")]
    assert rcoll._newest_annual_revenue_yoy(blank, "T") is None
    for bad in ([], None, [income[0]], ["x", income[1]], [None, income[0], income[1]]):
        assert rcoll._newest_annual_revenue_yoy(bad, "T") is None, bad
    huge = [_cyr("2025-12-31", 10 ** 400, fy="2025"), _cyr("2024-12-31", 110.0, fy="2024")]
    assert rcoll._newest_annual_revenue_yoy(huge, "T") is None


# ── Revenue Engine ───────────────────────────────────────────────────────────────────────────────────

def _engine(sources, reported, eliminations=None):
    return rcoll._engine_inputs_from_sources(sources, "2025", reported, eliminations, [], "T")


def test_the_engine_folds_the_unattributed_remainder_into_other_like_the_tab():
    inputs = _engine([("Cloud", 60.0), ("Devices", 37.5)], 100.0)
    rows = {r["name"]: r for r in inputs["segments"]}
    assert rows["Other"]["current_revenue"] == pytest.approx(2.5) and rows["Other"]["previous_revenue"] == 0.0
    assert sum(r["current_revenue"] for r in inputs["segments"]) == pytest.approx(100.0)
    assert inputs["intersegment_eliminations"] is None


def test_an_existing_other_takes_the_remainder_and_loses_its_prior():
    seg_raw = [{"fiscalYear": 2025, "date": "2025-12-31", "data": {"Cloud": 60.0, "Other": 36.0}},
               {"fiscalYear": 2024, "date": "2024-12-31", "data": {"Cloud": 50.0, "Other": 30.0}}]
    inputs = rcoll._engine_inputs_from_sources(
        [("Cloud", 60.0), ("Other", 36.0)], "2025", 100.0, None, seg_raw, "T")
    rows = {r["name"]: r for r in inputs["segments"]}
    assert rows["Other"]["current_revenue"] == pytest.approx(40.0)
    assert rows["Other"]["previous_revenue"] == 0.0, "no prior year held the remainder"
    assert rows["Cloud"]["previous_revenue"] == 50.0
    assert [r["name"] for r in inputs["segments"]].count("Other") == 1


@pytest.mark.parametrize("sources, reported, eliminations", [
    ([("Cloud", 60.0), ("Devices", 39.6)], 100.0, None),        # 0.4%: rounding noise, as on the tab
    ([("Cloud", 60.0), ("Devices", 40.0)], 100.0, None),        # exact
    ([("Cloud", 70.0), ("Devices", 40.0)], 100.0, 10.0),        # gross: the eliminations close it
    ([("Cloud", 60.0), ("Devices", 39.5)], None, None),         # no reported revenue
])
def test_no_fold_where_the_tab_draws_none(sources, reported, eliminations):
    names = [r["name"] for r in _engine(sources, reported, eliminations)["segments"]]
    assert "Other" not in names


def test_a_lenders_engine_never_gains_an_other():
    from app.services.revenue_breakdown_service import _INTEREST_GAP_NAME
    inputs = _engine([("Consumer", 40.0), ("Markets", 30.0), (_INTEREST_GAP_NAME, 30.0)], 100.0)
    assert [r["name"] for r in inputs["segments"]] == ["Consumer", "Markets"]


def test_the_engine_keeps_whole_dollars_for_a_tiny_company():
    rows = [{"name": "Licences", "current_revenue": 412_345.0, "previous_revenue": 300_001.0,
             "total_revenue": 812_346.0},
            {"name": "Services", "current_revenue": 400_001.0, "previous_revenue": 0.0,
             "total_revenue": 812_346.0}]
    engine = rcoll._build_revenue_engine(rows, fiscal_year="2025", total_revenue=812_346.0)
    first = engine["segments"][0]
    assert first["current_revenue"] == 0.412345 and first["previous_revenue"] == 0.300001
    assert engine["total_revenue"] == 0.812346
    share = first["current_revenue"] / engine["total_revenue"]
    assert share == pytest.approx(412_345.0 / 812_346.0, rel=1e-6), "the tab's share, not a $10K-step one"
    big = rcoll._build_revenue_engine([dict(rows[0], current_revenue=5e9, total_revenue=5e9)],
                                      fiscal_year="2025", total_revenue=5e9)
    assert big["total_revenue"] == 5000.0 and big["segments"][0]["current_revenue"] == 5000.0


# ── PP-B-1: a profile-less financial company's frozen charts ───────────────────────────────────────────

def _bank_out(*, industry="Banks - Diversified", degraded=("profile",), network=False):
    pp = ProfitPowerResponse(
        symbol="JPM", degraded=list(degraded),
        annual=[ProfitPowerDataPointSchema(period="2025", gross_margin=55.0, operating_margin=40.0,
                                           fcf_margin=-12.0, net_margin=30.0,
                                           sector_average_gross_margin=50.0, sector_average_fcf_margin=5.0)],
        quarterly=[ProfitPowerDataPointSchema(period="Q4'25", gross_margin=54.0, fcf_margin=3.0, net_margin=29.0)],
    )
    point = GrowthDataPointSchema(period="2025", value=10.0)
    gc = GrowthResponse(symbol="JPM", degraded=list(degraded), eps_annual=[point], eps_quarterly=[],
                        revenue_annual=[point], revenue_quarterly=[], free_cash_flow_annual=[point],
                        free_cash_flow_quarterly=[point], operating_cash_flow_annual=[point])
    return SimpleNamespace(ticker="JPM", profile={"industry": industry}, non_lender_member=network,
                           profit_power=pp, growth_chart=gc)


def test_a_profile_less_banks_frozen_charts_lose_the_lines_a_healthy_build_never_has():
    out = _bank_out()
    growth, profit = rcoll._financial_company_lines_withheld(out)
    for p in profit.annual + profit.quarterly:
        assert (p.gross_margin, p.fcf_margin, p.sector_average_gross_margin, p.sector_average_fcf_margin) == (
            None, None, None, None)
    assert profit.annual[0].net_margin == 30.0 and profit.annual[0].operating_margin == 40.0
    assert growth.free_cash_flow_annual == [] and growth.free_cash_flow_quarterly == []
    assert growth.operating_cash_flow_annual == []
    assert growth.series_not_meaningful == ["free_cash_flow", "operating_cash_flow"]
    assert growth.revenue_annual and growth.eps_annual, "every other series stays"
    # Copies: the shared collection keeps what it had.
    assert out.profit_power.annual[0].gross_margin == 55.0 and out.growth_chart.free_cash_flow_annual


@pytest.mark.parametrize("kwargs", [
    {"degraded": ()},                                          # healthy: the service's own verdict stands
    {"degraded": ("benchmarks",)},                             # an outage that is not the profile
    {"industry": "Software - Infrastructure"},                 # not a financial company
    {"industry": None},                                        # unknown industry keeps every row
    {"industry": "Credit Services", "network": True},          # a listed non-lender member (V / MA)
])
def test_the_frozen_charts_are_untouched_otherwise(kwargs):
    out = _bank_out(**kwargs)
    growth, profit = rcoll._financial_company_lines_withheld(out)
    assert growth is out.growth_chart and profit is out.profit_power


def test_missing_charts_are_left_missing():
    out = _bank_out()
    out.profit_power = out.growth_chart = None
    assert rcoll._financial_company_lines_withheld(out) == (None, None)


# ── A wrong-type period-end date (2026-12-21) ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_non_string_date_skips_the_row_never_the_card(caplog):
    seg = [_rb_seg(2025, {"A": 60 * _RB, "C": 40 * _RB}),
           {"date": 20990101, "data": {"Old": 100 * _RB}}]          # int date, sorted first, no year
    income = [_rb_income(2025, 100 * _RB), {"date": 20240101, "revenue": 90 * _RB}]
    with caplog.at_level(logging.WARNING, logger=rbs.__name__):
        card = await _rb_card(seg, income, "BAD")
    assert card.fiscal_year == "2025" and [s.name for s in card.revenue_sources] == ["A", "C"]
    assert "[revenue-seg-bad-year] BAD" in caplog.text
    years = rbs.segment_years("BAD", seg, income)
    assert [y.fiscal_year for y in years] == ["2025"]


def test_the_year_key_still_raises_for_its_logging_callers():
    with pytest.raises(TypeError):
        rbs._record_year({"date": 20250101})
    assert rbs._year_or_blank({"date": 20250101}, "T") == ""


@pytest.mark.parametrize("row", [{"date": 20250101}, {"date": ["2025-12-31"]}, None, "2025", 7])
def test_marketings_year_key_never_raises(row):
    assert cna._row_fy(row) == ""


# ── The report collector: wiring, amendments, whole-dollar rounding (2026-12-21) ─────────────────────

from test_ticker_report_schema_parity import _no_live_benchmark_lookup  # noqa: E402,F401 (autouse stub)


def test_an_integer_growth_past_any_float_is_no_figure():
    assert rcoll._safe_pct_change(10 ** 400, 1) is None
    assert rcoll._safe_pct_change(1, 10 ** 400) == -100.0, "a huge integer base still divides"


def test_an_amended_statement_is_the_history_row_and_the_base():
    income = [
        _cyr("2025-12-31", 121.0, fy="2025"),
        dict(_cyr("2024-12-31", 100.0, fy="2024"), filingDate="2025-02-01"),   # the original
        dict(_cyr("2024-12-31", 110.0, fy="2024"), filingDate="2025-04-01"),   # its 10-K/A
        _cyr("2023-12-31", 100.0, fy="2023"),
    ]
    growth = dict(_cpts(_chist(income), "revenue_growth"))
    assert growth == {"2024": 10.0, "2025": 10.0}, growth


def test_the_year_maps_skip_a_non_string_date(caplog):
    seg = [{"date": 20250101, "data": {"Old": 5.0}}, _rb_seg(2025, {"A": 60 * _RB, "C": 40 * _RB})]
    with caplog.at_level(logging.WARNING):
        assert list(rcoll._segmentation_by_year(seg)) == ["2025"]
        inputs = rcoll._raw_engine_inputs(seg, [_rb_income(2025, 100 * _RB), {"date": 7, "revenue": 1.0}], "BAD")
    assert [r["name"] for r in inputs["segments"]] == ["A", "C"]
    assert "[revenue-seg-bad-year]" in caplog.text


def test_the_reports_metrics_read_the_cards_revenue_growth():
    from test_ticker_report_schema_parity import _make_collected_data

    out = _make_collected_data()
    coll = rcoll.TickerReportDataCollector.__new__(rcoll.TickerReportDataCollector)
    out.income = [_cyr("2025-12-31", 121.0, fy="2025"), _cyr("2024-12-31", 110.0, fy="2024")]
    coll._compute_metrics(out)
    assert out.computed["revenue_growth_yoy"] == 10.0 and out.computed["total_revenue"] == 121.0
    out.income = [_cyr("2025-12-31", 121.0, fy="2025"), _cyr("2023-12-31", 100.0, fy="2023")]
    coll._compute_metrics(out)
    assert out.computed["revenue_growth_yoy"] is None, "no year ended a year earlier"


def test_the_report_freezes_a_profile_less_banks_charts_without_the_withheld_lines():
    from test_ticker_report_schema_parity import _make_collected_data

    from app.schemas.ticker_report import TickerReportResponse
    from app.services.agents.narrative_prompts import stage_a_fallback

    out = _make_collected_data(ticker="JPM")
    bank = _bank_out()
    out.profile = dict(out.profile or {}, industry="Banks - Diversified")
    out.non_lender_member = False
    out.profit_power, out.growth_chart = bank.profit_power, bank.growth_chart
    report = rcoll.TickerReportDataCollector().assemble_report(out, stage_a_fallback())
    pp, gc = report["profit_power"], report["growth_chart"]
    assert pp["annual"][0]["gross_margin"] is None and pp["annual"][0]["net_margin"] == 30.0
    assert pp["quarterly"][0]["fcf_margin"] is None
    assert gc["free_cash_flow_annual"] == [] and gc["series_not_meaningful"] == [
        "free_cash_flow", "operating_cash_flow"]
    assert "as_of" not in pp and "as_of" not in gc
    TickerReportResponse.model_validate(report)
    # The collected build itself is untouched (chat and the cache read it).
    assert out.profit_power.annual[0].gross_margin == 55.0


def test_every_engine_figure_keeps_whole_dollars():
    rows = [{"name": "Loans", "current_revenue": 612_345.0, "previous_revenue": 500_001.0,
             "total_revenue": 900_001.0}]
    engine = rcoll._build_revenue_engine(
        rows, fiscal_year="2025", total_revenue=900_001.0,
        intersegment_eliminations=12_345.0, gross_reported_revenue=1_000_003.0)
    seg = engine["segments"][0]
    assert (seg["current_revenue"], seg["previous_revenue"], seg["total_revenue"]) == (
        0.612345, 0.500001, 0.900001)
    assert engine["total_revenue"] == 0.900001
    assert engine["intersegment_eliminations"] == 0.012345
    assert engine["gross_reported_revenue"] == 1.000003


# ── HC-IOS-2 (backend half): a failed profile read cannot decide the industry gate ─────────────────────

_GATED_ROWS = {"current_ratio", "quick_ratio", "interest_coverage"}


@pytest.mark.asyncio
async def test_a_failed_profile_read_withholds_the_gated_rows(monkeypatch, caplog):
    from app.integrations.fmp import FMPRateLimitException

    bank_like = dict(hr2._RATIOS, currentRatioTTM=0.30, quickRatioTTM=0.30, interestCoverageRatioTTM=0.6)
    with caplog.at_level(logging.WARNING, logger=hcmod.__name__):
        resp = await hr2._build(monkeypatch, _hc_answers(
            ratios=bank_like, profile=FMPRateLimitException("429")))
    assert "profile" in (resp.degraded or [])
    assert not ({m.type for m in resp.metrics} & _GATED_ROWS), "never red liquidity rows for a maybe-bank"
    assert "withheld for this build" in caplog.text
    # Control: the same company with its profile read keeps the three rows.
    healthy = await hr2._build(monkeypatch, _hc_answers(ratios=bank_like))
    assert _GATED_ROWS <= {m.type for m in healthy.metrics}
    assert "profile" not in (healthy.degraded or [])
