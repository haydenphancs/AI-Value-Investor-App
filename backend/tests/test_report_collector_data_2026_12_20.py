"""The collector's data layer (2026-12-20): which lost fetches keep a report out of the shared
caches, what the drill-down history may draw, and the share counts / currencies / labels the
helpers of this batch compute. Hermetic: fakes only."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import httpx
import pytest

from app.integrations.fmp import (
    FMPNotEntitledException, FMPRateLimitException, FMPUnavailableException,
)
from app.schemas.stock_overview import SnapshotItemResponse, SnapshotMetricResponse
from app.schemas.ticker_report import CapitalAllocationResponse
from app.services.agents import ticker_report_data_collector as C
import test_card_networks_vs_lenders_2026_10_08 as nv  # noqa: E402
from app.services.agents.narrative_prompts import stage_a_fallback
from tests.test_ticker_data_cache import _sample
from tests.test_ticker_report_schema_parity import _make_collected_data, _no_live_benchmark_lookup  # noqa: F401

NAN, INF = float("nan"), float("inf")
NOW = datetime.now(timezone.utc).date()
SHARED_INPUTS = ["historical", "estimates", "segments_raw", "cash_flow", "income_q", "balance_q",
                 "cash_flow_q", "ratios_q", "ratios_ttm"]


def _ago(days):
    return (NOW - timedelta(days=days)).isoformat()


def _http(status):
    req = httpx.Request("GET", "https://example.invalid/x")
    return httpx.HTTPStatusError(str(status), request=req, response=httpx.Response(status, request=req))


# ── a lost fetch is recorded ─────────────────────────────────────────────────

@pytest.mark.parametrize("attr", SHARED_INPUTS)
@pytest.mark.parametrize("exc, marked", [
    (FMPRateLimitException("429"), True), (FMPUnavailableException("503"), True),
    (TimeoutError(), True), (httpx.ReadTimeout("slow"), True), (_http(502), True),
    (_http(404), False), (FMPNotEntitledException("402"), False), (ValueError("bad"), False),
])
def test_a_transient_loss_of_a_report_input_is_recorded(attr, exc, marked):
    out = NS(degraded_sections=[])
    C._settle_pass1_result(out, attr, exc, [], "AAPL")
    assert getattr(out, attr) == []
    assert out.degraded_sections == ([f"{attr}:{type(exc).__name__}"] if marked else [])


@pytest.mark.parametrize("attr", ["key_metrics", "key_metrics_q", "quote", "news"])
def test_the_minor_fetches_never_block_the_shared_caches(attr):
    out = NS(degraded_sections=[])
    C._settle_pass1_result(out, attr, FMPRateLimitException("429"), [], "AAPL")
    assert out.degraded_sections == []


def test_an_empty_answer_is_not_a_loss():
    out = NS(degraded_sections=[])
    for attr in SHARED_INPUTS:
        C._settle_pass1_result(out, attr, [], [], "NEWCO")
        C._settle_pass1_result(out, attr, None, [], "NEWCO")
    assert out.degraded_sections == []


def test_one_malformed_row_costs_that_row_only(caplog):
    out = NS(degraded_sections=[])
    good = [{"date": "2026-06-30"}, {"date": "2025-06-30"}]
    with caplog.at_level(logging.WARNING):
        C._settle_pass1_result(out, "estimates", [good[0], None, "x", 3, good[1]], [], "AAPL")
    assert out.estimates == good and out.degraded_sections == []
    assert "3 malformed row" in caplog.text
    C._settle_pass1_result(out, "historical", {"historical": good}, [], "AAPL")
    assert out.historical == {"historical": good}, "the dict shape is left alone"


# ── the price when the daily history is gone ─────────────────────────────────

QUOTE = {"price": 110.0, "previousClose": 100.0}


@pytest.mark.parametrize("utc, want", [
    (datetime(2026, 12, 16, 18, 0), 100.0),    # Wed 13:00 ET: the session is running
    (datetime(2026, 12, 16, 22, 59), 100.0),   # Wed 17:59 ET
    (datetime(2026, 12, 16, 23, 1), 110.0),    # Wed 18:01 ET: that session is the last close
    (datetime(2026, 12, 17, 4, 0), 110.0),     # Wed 23:00 ET, already Thursday in UTC
    (datetime(2026, 12, 17, 13, 0), 100.0),    # Thu 08:00 ET
    (datetime(2026, 12, 19, 17, 0), 110.0),    # Saturday
    (datetime(2026, 12, 20, 17, 0), 110.0),    # Sunday
])
def test_the_fallback_price_is_the_last_settled_close(utc, want):
    assert C._price_without_a_settled_bar(QUOTE, utc.replace(tzinfo=timezone.utc)) == want


@pytest.mark.parametrize("quote, want", [
    ({}, 0.0), (None, 0.0), ("x", 0.0), ([], 0.0),
    ({"price": None, "previousClose": 5.0}, 5.0), ({"price": NAN, "previousClose": 5.0}, 5.0),
    ({"price": 0, "previousClose": 5.0}, 5.0), ({"price": 7.0}, 7.0),
    ({"price": 7.0, "previousClose": None}, 7.0),
])
@pytest.mark.parametrize("day", [16, 20])
def test_the_fallback_price_on_a_broken_quote(quote, want, day):
    now = datetime(2026, 12, day, 18, 0, tzinfo=timezone.utc)
    assert C._price_without_a_settled_bar(quote, now) == want


# ── interest coverage ────────────────────────────────────────────────────────

@pytest.mark.parametrize("value, row, want", [
    (0, {"interestExpense": 0}, None), (0.0, {}, None), (0, None, None), (0, "x", None),
    (0, {"interestExpense": None}, None), (0, {"interestExpense": NAN}, None),
    (0, {"interestExpense": 5e8}, 0.0), (-7.2, {"interestExpense": 5e8}, -7.2),
    (-7.2, {}, -7.2), (29.1, None, 29.1), (None, {"interestExpense": 5}, None), (NAN, {}, None),
])
def test_zero_coverage_without_interest_is_no_reading(value, row, want):
    assert C._interest_coverage_reading(value, row) == want


# ── the drill-down history ───────────────────────────────────────────────────

def _hist(rows, *, quarterly=True, profile=None, ttm=None):
    """rows: [(date, year, period, {overrides})] -> the history of every metric."""
    inc, bal, cf, km, rat = [], [], [], [], []
    for day, year, period, over in rows:
        base = {"date": day, "fiscalYear": str(year), "period": period}
        o = {"revenue": 1000.0, "equity": 500.0, "de": 1.0, "roe": 0.05, "roa": 0.02, "ps": 8.0,
             "cov": 5.0, "gm": 0.5, "interest": 10.0, "cap": 8000.0, "ccy": "USD", **over}
        inc.append({**base, "revenue": o["revenue"], "interestExpense": o["interest"],
                    "operatingIncome": 100.0, "reportedCurrency": o["ccy"], "netIncome": 25.0,
                    "epsDiluted": 1.0, "ebit": 100.0})
        bal.append({**base, "totalStockholdersEquity": o["equity"], "totalAssets": 2000.0,
                    "totalCurrentAssets": 600.0, "totalCurrentLiabilities": 300.0,
                    "retainedEarnings": 400.0, "totalLiabilities": 1500.0,
                    "reportedCurrency": o["ccy"]})
        cf.append({**base, "freeCashFlow": 50.0, "operatingCashFlow": 80.0,
                   "capitalExpenditure": -30.0, "depreciationAndAmortization": 20.0,
                   "reportedCurrency": o["ccy"]})
        km.append({**base, "returnOnEquity": o["roe"], "returnOnAssets": o["roa"],
                   "marketCap": o["cap"], "enterpriseValue": o["cap"] + 100})
        rat.append({**base, "debtToEquityRatio": o["de"], "interestCoverageRatio": o["cov"],
                    "grossProfitMargin": o["gm"], "netProfitMargin": 0.1,
                    "operatingProfitMargin": 0.2, "priceToSalesRatio": o["ps"],
                    "revenuePerShare": 10.0})
    return C._fundamentals_history_for_period(
        inc, bal, cf, km, rat, profile or {"currency": "USD", "mktCap": 8000.0},
        quarterly=quarterly, key_metrics_ttm=ttm)


def _vals(hist, key):
    return [p["value"] for p in hist.get(key, [])]


QTRS = [("2025-12-31", 2025, "Q4"), ("2026-03-31", 2026, "Q1"), ("2026-06-30", 2026, "Q2"),
        ("2026-09-30", 2026, "Q3")]


def _q(*overs):
    return [(d, y, p, o) for (d, y, p), o in zip(QTRS, overs)]


def test_the_history_draws_no_bar_for_a_period_without_interest():
    h = _hist(_q({}, {"cov": 0, "interest": 0}, {"cov": 0, "interest": 10.0}, {"cov": -3.0}))
    assert _vals(h, "interest_coverage") == [5.0, None, 0.0, -3.0]


@pytest.mark.parametrize("over, drawn", [
    ({"equity": -100.0, "de": -2.0, "roe": 2.08}, False),    # CRWV: losses read as +208%
    ({"equity": -100.0, "de": -2.0, "roe": -2.4}, False),    # DELL: a profit read as -240%
    ({"equity": -100.0, "de": None}, False), ({"equity": None, "de": -2.0}, False),
    ({"equity": 0.0, "de": None}, False), ({"equity": 0.0, "de": 1.5}, True),
    ({"equity": None, "de": None}, True), ({"equity": NAN, "de": 1.0}, True),
])
def test_roe_is_not_drawn_on_negative_equity(over, drawn):
    h = _hist(_q({}, over, {}, {}))
    assert (_vals(h, "roe")[1] is not None) is drawn
    assert _vals(h, "roa")[1] is not None, "assets are positive: ROA keeps its point"
    assert len(_vals(h, "roe")) == 4, "the period keeps its slot"


def test_debt_to_equity_keeps_its_negative_reading():
    assert _vals(_hist(_q({}, {"equity": -100.0, "de": -2.0}, {}, {})), "debt_to_equity")[1] == -2.0


def _rows(*days):
    return [(d, int(d[:4]), f"Q{(int(d[5:7]) + 2) // 3}", {}) for d in sorted(days)]


def test_a_half_year_filer_is_doubled_not_quadrupled():
    """BHP: FMP serves 06-30 and 12-31 only, each covering six months."""
    h = _hist(_rows("2024-12-31", "2025-06-30", "2025-12-31", "2026-06-30"))
    assert _vals(h, "roe") == [10.0] * 4 and _vals(h, "roa") == [4.0] * 4
    assert _vals(h, "ps") == [4.0] * 4
    q = _hist(_q({}, {}, {}, {}))
    assert _vals(q, "roe") == [20.0] * 4 and _vals(q, "ps") == [2.0] * 4
    assert _vals(h, "pfcf")[0] == 2 * _vals(q, "pfcf")[0]
    assert _vals(h, "ev_ebitda")[0] == pytest.approx(2 * _vals(q, "ev_ebitda")[0], rel=0.01)


@pytest.mark.parametrize("days, half", [
    ([], set()), (["2026-06-30"], set()), (["2025-12-31", "2026-06-30"], set()),
    (["2025-06-30", "2025-12-31", "2026-06-30"], {0, 1, 2}),
    # one missing quarter in a quarterly filer is not a half-year
    (["2025-06-30", "2025-12-31", "2026-03-31", "2026-06-30"], set()),
    # quarterly, then half-yearly: the 2024-12-31 row still covers three months
    (["2024-09-30", "2024-12-31", "2025-06-30", "2025-12-31"], {2, 3}),
    # half-yearly, then quarterly
    (["2024-12-31", "2025-06-30", "2025-12-31", "2026-03-31"], {0, 1, 2}),
    (["", "2025-06-30", "2025-12-31", "2026-06-30"], {1, 2, 3}),
    (["2025-06-30", "bad", "2026-06-30"], set()),
    (["2023-12-31", "2024-12-31", "2025-12-31"], set()),       # annual rows
    (["2025-06-30", "2025-06-30", "2025-12-31", "2026-06-30"], {1, 2, 3} - {1}),
])
def test_which_rows_cover_half_a_year(days, half):
    assert C._half_year_rows(days) == half


def test_annual_rows_are_never_annualized():
    rows = [(f"{y}-12-31", y, "FY", {}) for y in (2022, 2023, 2024, 2025)]
    assert _vals(_hist(rows, quarterly=False), "roe") == [5.0] * 4


def test_a_glitched_newest_gross_margin_is_withheld_not_replaced(monkeypatch):
    rows = _q({}, {}, {}, {"gm": 0.992})
    assert _vals(_hist(rows), "gross_margin")[-1] == 99.2
    monkeypatch.setattr(C, "suspect_newest_gross_margin_date", lambda inc: "2026-09-30")
    h = _hist(rows)
    assert _vals(h, "gross_margin") == [50.0, 50.0, 50.0, None]
    assert _vals(h, "operating_margin") == [20.0] * 4


def test_caps_in_a_third_currency_draw_no_multiple(caplog):
    """INFY files and trades in dollars; FMP's key-metrics caps are in rupees (~95x)."""
    with caplog.at_level(logging.WARNING):
        h = _hist(_q(*[{}] * 4), profile={"currency": "USD", "mktCap": 84.0},
                  ttm={"marketCap": 8000.0})
    before = _hist(_q(*[{}] * 4))
    for key in ("pfcf", "ev_ebitda", "altman_z"):
        assert not any(v is not None for v in _vals(h, key)), key
        assert any(v is not None for v in _vals(before, key)), "each is drawn with a usable cap"
    assert _vals(h, "roe") == [20.0] * 4 and "report-history-caps-foreign" in caplog.text


@pytest.mark.parametrize("ttm", [None, {}, {"marketCap": None}, {"marketCap": NAN},
                                 {"marketCap": 0}, {"marketCap": -1}, "x", {"marketCap": 9000.0}])
def test_caps_that_cannot_be_judged_are_used_as_before(ttm):
    assert C._period_caps_usable({"currency": "USD", "mktCap": 8000.0},
                                 [{"reportedCurrency": "USD"}], ttm) is True


# ── Altman Z in one currency ─────────────────────────────────────────────────

BAL = [{"totalAssets": 2000.0, "totalCurrentAssets": 600.0, "totalCurrentLiabilities": 300.0,
        "retainedEarnings": 400.0, "totalLiabilities": 1000.0, "reportedCurrency": "CNY"}]
INC = [{"revenue": 1500.0, "operatingIncome": 200.0, "ebit": 200.0, "reportedCurrency": "CNY"}]


def _z(profile, ttm=None, bal=BAL, inc=INC):
    return C._altman_z(bal, inc, profile, key_metrics_ttm=ttm)


def test_altman_uses_the_cap_in_the_balance_sheets_currency():
    usd = {"currency": "USD", "mktCap": 500.0}
    local = _z(usd, {"marketCap": 3500.0})
    assert local == _z({"currency": "CNY", "mktCap": 3500.0})
    assert local > _z({"currency": "CNY", "mktCap": 500.0}), "the dollar cap read as Distress"


@pytest.mark.parametrize("ttm", [None, {}, {"marketCap": NAN}, {"marketCap": -5}, {"marketCap": 500.0}])
def test_altman_is_unknown_without_a_safe_rate(ttm):
    assert _z({"currency": "USD", "mktCap": 500.0}, ttm) is None


def test_altman_is_unchanged_when_a_currency_is_unknown():
    blank = [{**BAL[0], "reportedCurrency": None}], [{**INC[0], "reportedCurrency": None}]
    want = C._altman_z(BAL, INC, {}, mkt_cap_override=500.0)
    assert want is not None
    assert _z({"currency": "USD", "mktCap": 500.0}, {"marketCap": 9e9}, *blank) == want
    assert _z({"mktCap": 500.0}, {"marketCap": 9e9}) == want


# ── metrics: equity, coverage, gross margin, yield cap ───────────────────────

def _computed(**over):
    out = C.CollectedTickerData(ticker="TST", persona_key="warren_buffett")
    out.profile = {"symbol": "TST", "currency": "USD", "mktCap": 1e10, "price": 10.0}
    out.quote = {"price": 10.0, "previousClose": 10.0}
    year = NOW.year - 1
    out.income = [{"date": f"{year}-12-31", "fiscalYear": str(year), "revenue": 1e9,
                   "netIncome": 1e8, "operatingIncome": 2e8, "interestExpense": 1e7}]
    out.balance = [{"date": f"{year}-12-31", "fiscalYear": str(year), "totalAssets": 2e9,
                    "totalStockholdersEquity": 5e8, "totalLiabilities": 1.5e9}]
    out.cash_flow = [{"date": f"{year}-12-31", "fiscalYear": str(year), "freeCashFlow": 1e8}]
    out.ratios = [{"date": f"{year}-12-31", "fiscalYear": str(year), "debtToEquityRatio": 1.0,
                   "interestCoverageRatio": 20.0, "grossProfitMargin": 0.5, "revenuePerShare": 9.0}]
    out.ratios_ttm = [{"debtToEquityRatioTTM": 1.0, "interestCoverageRatioTTM": 20.0,
                       "grossProfitMarginTTM": 0.5, "revenuePerShareTTM": 9.0}]
    out.focal_km_ttm = {"returnOnEquityTTM": 0.2, "marketCap": 1e10}
    for key, value in over.items():
        setattr(out, key, value)
    C.TickerReportDataCollector.__new__(C.TickerReportDataCollector)._compute_metrics(out)
    return out.computed


def test_roe_is_withheld_from_the_model_on_negative_equity():
    c = _computed()
    assert c["roe"] == 20.0 and not c.get("equity_negative")
    row = {"date": _ago(60), "totalStockholdersEquity": -5e8}
    c = _computed(balance_q=[{"date": _ago(150), "totalStockholdersEquity": 5e8}, row])
    assert c["roe"] is None and c["equity_negative"] is True, "the newest row, in any order"


@pytest.mark.parametrize("rows, want", [
    ([], 5e8), ([None, "x"], 5e8), ([{"date": None, "totalStockholdersEquity": NAN}], 5e8),
    ([{"date": "2026-09-30", "totalStockholdersEquity": 0}], 0.0),
    ([{"date": "2026-09-30", "totalStockholdersEquity": -1.0}], -1.0),
])
def test_the_latest_equity(rows, want):
    out = NS(balance_q=rows, balance=[{"date": "2025-12-31", "totalStockholdersEquity": 5e8}])
    assert C._latest_equity(out) == want


def test_no_interest_is_not_zero_coverage_in_the_evidence():
    ttm = [{"debtToEquityRatioTTM": 0.0, "interestCoverageRatioTTM": 0}]
    inc = _income_without_interest()
    assert _computed(ratios_ttm=ttm, income=inc)["interest_coverage"] is None
    assert _computed(ratios_ttm=ttm)["interest_coverage"] == 0.0


def _income_without_interest():
    year = NOW.year - 1
    return [{"date": f"{year}-12-31", "fiscalYear": str(year), "revenue": 1e9, "netIncome": 1e8,
             "operatingIncome": 2e8, "interestExpense": 0}]


def test_a_glitched_gross_margin_never_reaches_the_model(monkeypatch, caplog):
    assert _computed()["gross_margin"] == 50.0
    monkeypatch.setattr(C, "suspect_newest_gross_margin_date", lambda inc: "2026-11-30")
    with caplog.at_level(logging.WARNING):
        c = _computed()
    assert c["gross_margin"] is None and "report-gross-margin-suspect" in caplog.text


def test_the_yield_cap_is_in_the_cash_flows_currency():
    year = NOW.year - 1
    twd = [{"date": f"{year}-12-31", "fiscalYear": str(year), "freeCashFlow": 1e12,
            "reportedCurrency": "TWD"}]
    tsm = {"symbol": "TSM", "currency": "USD", "mktCap": 1e12, "price": 10.0}
    assert _computed(cash_flow=twd, profile=tsm, focal_km_ttm={"marketCap": 3.1e13})["mkt_cap"] == 3.1e13
    assert _computed(cash_flow=twd, profile=tsm, focal_km_ttm={})["mkt_cap"] is None
    assert _computed()["mkt_cap"] == 1e10


# ── unmeasured vitals, money tiers ───────────────────────────────────────────

def test_no_growth_and_no_card_is_unmeasured():
    v = C._build_revenue_vital(1e8, None, "Core", None, None)
    assert v["score"] == {"value": None, "status": "unmeasured"} and v["revenue_growth"] == 0.0
    assert C._build_revenue_vital(1e8, 0.0, "Core", None, None)["score"]["value"] == 5.0
    assert C._build_revenue_vital(1e8, None, "Core", None, 4.0)["score"]["value"] is not None


def test_no_solvency_reading_is_unmeasured():
    assert C._build_health_vital(None, None, False)["score"]["value"] is None
    assert C._build_health_vital(None, 0.5, False)["score"]["value"] == 5.0
    assert C._build_health_vital(None, -2.0, True)["score"]["value"] == 4.0


@pytest.mark.parametrize("value, want", [
    (999.5e6, "$1.0B"), (999.4e6, "$999M"), (999.96e9, "$1.0T"), (999.94e9, "$999.9B"),
    (1e12, "$1.0T"), (1e9, "$1.0B"), (0, "$0"), (NAN, "$0"), (INF, "$0"), (None, "$0"), (-5e9, "$0"),
])
def test_a_figure_never_prints_1000_of_a_unit(value, want):
    assert C._format_revenue(value) == want


@pytest.mark.parametrize("value", [999.96e6, 999.96e9, -999.96e6, -999.96e9, 999.99e9, 999.999e6])
def test_the_compact_form_moves_up_a_tier(value):
    text = C._format_money_compact(value)
    assert "1000" not in text and text.lstrip("-−").startswith("$1")
    assert text.endswith("T" if abs(value) > 1e10 else "B")


# ── insider share counts across a split ──────────────────────────────────────

def _trade(days_ago, shares, price, kind="S-Sale"):
    return {"transactionDate": _ago(days_ago), "securitiesTransacted": shares, "price": price,
            "transactionType": kind, "securityName": "Common Stock",
            "reportingName": f"P{days_ago}", "reportingCik": str(days_ago)}


SPLIT = [{"date": _ago(40), "numerator": 10, "denominator": 1}]
TRADES = [_trade(80, 10_000, 1000.0), _trade(10, 20_000, 101.0)]
CLOSES = {_ago(80): 100.0, _ago(10): 101.0}


def _sells(**kw):
    data, _ = C._build_insider_sections(TRADES, symbol="SNDK", **kw)
    return next(r for r in data["transactions"] if r["type"] == "Sells")


def test_shares_before_a_split_are_counted_in_todays_shares():
    as_filed = _sells()
    restated = _sells(splits=SPLIT, split_close_on=CLOSES.get)
    assert as_filed["shares"] == C._format_shares_short(30_000)
    assert restated["shares"] == C._format_shares_short(120_000)
    assert restated["value"] == as_filed["value"], "the dollars are price x shares as filed"


@pytest.mark.parametrize("splits", [(), [], [{}], [{"date": None}], ["x"],
                                    [{"date": _ago(40), "numerator": 0, "denominator": 0}],
                                    [{"date": _ago(40), "numerator": NAN, "denominator": 1}]])
def test_a_malformed_split_row_restates_nothing(splits):
    assert _sells(splits=splits, split_close_on=CLOSES.get)["shares"] == C._format_shares_short(30_000)


# ── pass 2: every helper is bounded and costs one section ────────────────────

class _Fmp:
    def __init__(self, lost=0, exc=None, raises=None):
        self.lost, self.exc, self.raises, self.calls = lost, exc, raises, []

    async def get_company_profiles_batch(self, tickers, failed=None):
        if self.raises:
            raise self.raises
        failed.extend([self.exc] * self.lost)
        return [{"symbol": t, "companyName": t, "mktCap": 1e11} for t in tickers[self.lost:]]

    async def get_ratios_ttm(self, sym):
        return [{"operatingProfitMarginTTM": 0.2}]

    async def get_key_metrics_ttm(self, sym):
        self.calls.append(sym)
        return [{"returnOnInvestedCapitalTTM": 0.15, "marketCap": 3.1e13}]

    async def _make_request(self, path, params=None):
        return [{"revenueGrowth": 0.1}]


def _pass_two(monkeypatch, fmp=None, peers=8, split_rows=None, restate=None, **over):
    import app.services.ip_intel_service as ips

    class _NoIp:
        async def get_ip_intel(self, ticker, profile):
            return None

    async def _no_history(industry, sector):
        return {}

    async def _no_rows(*a, **k):
        return []

    async def _same(ticker, si, **k):
        return si

    monkeypatch.setattr(ips, "get_ip_intel_service", lambda: _NoIp())
    nv._no_competitor_map(monkeypatch)
    monkeypatch.setattr(C, "insider_split_rows", split_rows or _no_rows)
    monkeypatch.setattr(C, "restate_short_interest_for_splits", restate or _same)
    coll = C.TickerReportDataCollector.__new__(C.TickerReportDataCollector)
    monkeypatch.setattr(coll, "_fetch_sector_benchmark_history", _no_history)
    coll.fmp = fmp or _Fmp()
    out = C.CollectedTickerData(ticker="SNDK", persona_key="warren_buffett", profile={})
    out.peer_tickers = [f"P{i}" for i in range(peers)]
    out.short_interest = {"shares_short": 5, "short_change_3m": 869.0, "history": [{"a": 1}],
                          "shares_short_prior_month": 4}
    for key, value in over.items():
        setattr(out, key, value)
    asyncio.run(asyncio.wait_for(coll._fetch_dependent(out), 10))
    return out


@pytest.mark.parametrize("fmp, marked", [
    (_Fmp(lost=8, exc=FMPRateLimitException("429")), True),
    (_Fmp(lost=4, exc=FMPUnavailableException("503")), True),
    (_Fmp(lost=3, exc=FMPRateLimitException("429")), False),    # five left: a full table
    (_Fmp(lost=8, exc=_http(404)), False), (_Fmp(), False),
    (_Fmp(raises=FMPRateLimitException("429")), True), (_Fmp(raises=ValueError("x")), False),
])
def test_a_lost_competitor_table_is_not_shared(monkeypatch, fmp, marked):
    out = _pass_two(monkeypatch, fmp)
    assert ("peer_profiles:transient" in out.degraded_sections) is marked


def test_a_short_peer_list_without_a_failure_is_not_an_outage(monkeypatch):
    assert _pass_two(monkeypatch, peers=2).degraded_sections == []


def test_split_rows_reach_the_collection_and_the_short_interest(monkeypatch):
    seen = {}

    async def rows(source, symbol, trades, closes, *, is_adr=False):
        seen.update(symbol=symbol, closes=list(closes), is_adr=is_adr)
        return SPLIT

    async def restate(ticker, si, *, owner=None, known_split=False):
        seen["known"] = known_split
        return {**si, "short_change_3m": -3.1}

    out = _pass_two(monkeypatch, split_rows=rows, restate=restate,
                    historical=[{"date": "2026-12-01", "close": 5.0}, None, {"date": "x"}],
                    profile={"isAdr": True})
    assert out.insider_split_rows == SPLIT and out.short_interest["short_change_3m"] == -3.1
    assert seen == {"symbol": "SNDK", "closes": [("2026-12-01", 5.0), ("x", None)],
                    "is_adr": True, "known": True}


async def _boom(*a, **k):
    raise RuntimeError("down")


async def _hang(*a, **k):
    await asyncio.sleep(60)


@pytest.mark.parametrize("bad", [_boom, _hang])
def test_a_failing_split_lookup_costs_one_figure(monkeypatch, caplog, bad):
    monkeypatch.setattr(C, "_SPLIT_LOOKUP_TIMEOUT_SECONDS", 0.05)
    with caplog.at_level(logging.WARNING):
        out = _pass_two(monkeypatch, split_rows=bad, restate=bad)
    assert out.insider_split_rows is None and out.degraded_sections == []
    si = out.short_interest
    assert si["short_change_3m"] is None and si["history"] == [] and si["shares_short"] == 5
    assert "shares_short_prior_month" not in si
    assert len(out.peer_profiles) == 8, "the rest of the collection is untouched"
    assert "insider split rows failed" in caplog.text and "restatement failed" in caplog.text


@pytest.mark.parametrize("si", [None, {}, [], "x"])
def test_no_short_interest_is_left_alone(monkeypatch, si):
    assert _pass_two(monkeypatch, restate=_boom, short_interest=si).short_interest == si


@pytest.mark.parametrize("trades, historical", [
    (None, None), ([None, "x", {}], [None]), ([{"transactionDate": 5}], {"historical": "x"}),
])
def test_malformed_insider_inputs_never_fail_the_collection(monkeypatch, trades, historical):
    out = _pass_two(monkeypatch, insider_trades=trades, historical=historical)
    assert len(out.peer_profiles) == 8


@pytest.mark.parametrize("currency, fetched", [("USD", []), ("TWD", ["SNDK"]), (None, [])])
def test_a_foreign_filer_without_peers_still_gets_its_local_cap(monkeypatch, currency, fetched):
    fmp = _Fmp()
    out = _pass_two(monkeypatch, fmp, peers=0, profile={"currency": "USD", "mktCap": 1e12},
                    balance=[{"reportedCurrency": currency}])
    assert fmp.calls == fetched and bool(out.focal_km_ttm) is bool(fetched)
    assert out.focal_roic_ttm is None, "no peer table, no ROIC for it"


def test_the_split_rows_survive_the_collection_cache():
    from app.services.ticker_data_cache import _deserialize, _serialize

    out = _sample()
    out.insider_split_rows = SPLIT
    payload = json.loads(json.dumps(_serialize(out)))
    names = {f.name for f in dataclasses.fields(out)}
    assert _deserialize(payload, names).insider_split_rows == SPLIT
    payload.pop("insider_split_rows")
    assert _deserialize(payload, names).insider_split_rows == [], "a row cached before the field"


# ── capital allocation without a yield ───────────────────────────────────────

def _soc(known, change=-2.0):
    return NS(symbol="BABA", dividend_info=None, data_points=[], summary=NS(
        dividend_yield=0.0, buyback_yield=0.0, total_yield=0.0, share_count_change=change,
        share_count_change_known=True, buyback_status="Unknown", yields_known=known))


def test_unknown_yields_are_flagged_and_never_scored():
    block = C._build_capital_allocation_block(_soc(False))
    assert block["yields_known"] is False
    assert CapitalAllocationResponse(**block).yields_known is False
    assert C._build_capital_allocation_vital(_soc(False)) is None
    assert C._build_capital_allocation_vital(_soc(True)) is not None
    assert C._build_capital_allocation_vital(_soc(None)) is not None
    block.pop("yields_known")
    assert CapitalAllocationResponse(**block).yields_known is None, "a stored report still decodes"


def test_a_trimmed_quarter_does_not_bring_back_a_yield_verdict(monkeypatch):
    soc = _soc(False)
    monkeypatch.setattr(C, "_trim_unmeasured_cash_tail", lambda s: ([], [NS(period="Q3")]))
    monkeypatch.setattr(C, "_share_count_change_over", lambda p: (-2.0, True))
    from app.services.signal_of_confidence_service import SignalOfConfidenceService as S
    assert C._build_capital_allocation_block(soc)["buyback_status"] == \
        S._buyback_verdict_without_yield(-2.0) != S._classify_buyback(0.0, -2.0)


# ── Growth card on a loss; placeholder segments ──────────────────────────────

def _growth_out(eps):
    metric = NS(name="EPS Growth (YoY)", value="+42.5%", metric_key="eps_growth",
                period_label="FY2025", score=5, peer_level=None, sector_avg=None)
    return NS(snap_growth=NS(metrics=[metric], rating=5), cash_flow=[],
              income=[{"date": "2025-12-31", "fiscalYear": "2025", "period": "FY", "epsDiluted": eps}])


@pytest.mark.parametrize("eps, want", [(-0.5, {"eps_growth"}), (0.5, set()), (None, set()), (NAN, set())])
def test_the_growth_rows_still_at_a_loss(eps, want):
    assert C._growth_rows_at_a_loss(_growth_out(eps)) == want
    assert C._growth_rows_at_a_loss(NS(snap_growth=None)) == frozenset()


def test_only_the_growth_card_is_told_about_a_loss(monkeypatch):
    seen = {}

    def card(title, snap, **kw):
        seen[title] = kw.get("negative_level_metrics", ())
        return {"title": title}

    monkeypatch.setattr(C, "_snapshot_to_card", card)
    C._build_fundamental_metrics_from_snapshots(None, None, None, None, growth_at_a_loss={"eps_growth"})
    assert seen.pop("Growth") == {"eps_growth"} and seen and not any(seen.values())


def test_placeholder_segments_never_fall_back_to_an_older_year():
    def seg(year, data):
        return {"date": f"{year}-12-31", "fiscalYear": year, "data": data}

    income = [{"date": f"{y}-12-31", "fiscalYear": str(y), "revenue": 100.0} for y in (2025, 2024)]
    old = seg(2024, {"Cloud": 60.0, "Devices": 40.0})
    raw = C._raw_engine_inputs([seg(2025, {"Reportable Segment": 100.0}), old], income, "X")
    assert raw == C._empty_engine_inputs()
    walked = C._raw_engine_inputs([seg(2025, {}), old], income, "X")
    assert [s["name"] for s in walked["segments"]] == ["Cloud", "Devices"], "no data: last year stands"


# ── through the real section builders ────────────────────────────────────────

def _built(out):
    coll = C.TickerReportDataCollector.__new__(C.TickerReportDataCollector)
    coll._compute_metrics(out)
    coll._build_sections(out)
    return out


@pytest.mark.parametrize("rows, shares", [(SPLIT, 120_000), ([], 30_000), (None, 30_000)])
def test_the_real_insider_table_is_in_todays_shares(_no_live_benchmark_lookup, rows, shares):
    out = _make_collected_data()
    out.ticker, out.insider_trades, out.insider_split_rows = "SNDK", list(TRADES), rows
    out.historical = [{"date": d, "close": c} for d, c in CLOSES.items()]
    table = _built(out).insider_data_partial["transactions"]
    sells = next(r for r in table if r["type"] == "Sells")
    assert sells["shares"] == C._format_shares_short(shares) and sells["value"] == "$12.0M"


def test_the_real_history_gets_the_current_local_cap():
    day = {"date": "2025-12-31", "fiscalYear": "2025", "period": "FY", "reportedCurrency": "USD"}
    out = NS(ticker="INFY", profile={"currency": "USD", "mktCap": 84.0}, ratios=[],
             balance=[day], income=[{**day, "revenue": 1000.0, "operatingIncome": 100.0}],
             cash_flow=[{**day, "freeCashFlow": 50.0, "operatingCashFlow": 80.0,
                         "capitalExpenditure": -30.0}],
             key_metrics=[{**day, "marketCap": 8000.0}], sector_benchmark_history={},
             focal_km_ttm={"marketCap": 8000.0})
    assert "pfcf" not in C._build_fundamentals_history(out)
    out.focal_km_ttm = {}
    assert C._build_fundamentals_history(out)["pfcf"]["annual"], "unknown: as before"


def test_the_real_growth_card_says_a_loss_is_narrowing(_no_live_benchmark_lookup):
    out = _make_collected_data()
    out.snap_growth = SnapshotItemResponse(category="Growth", rating=5, metrics=[
        SnapshotMetricResponse(name="EPS Growth (YoY)", value="+42.5%", metric_key="eps_growth",
                               score=5, period_label="FY2025")])
    out.income = [{"date": "2025-12-31", "fiscalYear": "2025", "period": "FY",
                   "revenue": 1e9, "epsDiluted": -0.5}]
    card = next(c for c in _built(out).fundamental_metrics_partial if c["title"] == "Growth")
    assert card["quality_label"] == "Losses Narrowing"


@pytest.mark.parametrize("negative", [True, False])
def test_the_style_score_hears_of_negative_equity(_no_live_benchmark_lookup, negative):
    out = _make_collected_data()
    out.computed = {**out.computed, "equity_negative": negative}
    report = C.TickerReportDataCollector().assemble_report(out, stage_a_fallback())
    signals = report["_scoring_inputs"]["_style_signals"]
    assert signals.get("equity_negative") is (True if negative else None)
