"""Signal of Confidence, a filer that reports every six months (2026-12-20).

FMP sends RIO's and BHP's halves as "quarters" labelled Q2 and Q4. The trailing year summed the
last FOUR of them (24 months) and each row was annualised x4, so a 4% payer read 8%. The other
side matters as much: a quarterly filer with missing quarters leaves the same dates and must
keep its figures. Hermetic: fake clients only.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.services import signal_of_confidence_service as sos
from app.services.signal_of_confidence_service import SignalOfConfidenceService as S
from tests.test_soc_deepcheck import _FMP, _svc, _wire

CAP = 150e9
END = {1: "03-31", 2: "06-30", 3: "09-30", 4: "12-31"}


def _row(label, size=None, **over):
    """One statement row (both statements in one dict): "Q2 25" of a company that pays 6.0B and
    buys back 1.5B a YEAR on 150B (4% and 1%). ``size`` = the quarters the row covers."""
    quarter, year = int(label[1]), f"20{label[-2:]}"
    size = size or 1
    return {"date": f"{year}-{END[quarter]}", "period": f"Q{quarter}", "fiscalYear": year,
            "weightedAverageShsOut": 1e9, "revenue": 10e9 * size, "reportedCurrency": "USD",
            "commonDividendsPaid": -1.5e9 * size, "commonStockRepurchased": -0.375e9 * size,
            "depreciationAndAmortization": 1e9 * size, "operatingCashFlow": 4e9 * size,
            "capitalExpenditure": -2e9 * size, "netIncome": 3e9 * size, **over}


def _halves(*labels, **over):
    return [_row(x, 2, **over) for x in labels]


def _quarters(*labels, **over):
    return [_row(x, 1, **over) for x in labels]


HALVES = [f"Q{q} {y}" for y in (21, 22, 23, 24, 25, 26) for q in (2, 4)][:11]


def _annual(*years, growth=None, **over):
    """The annual cash-flow rows of `_row`'s company; ``growth`` = ``{year: factor}``."""
    return [{**_row(f"Q4 {y}", 4), "period": "FY", **over} if not (growth or {}).get(y) else
            _scaled({**_row(f"Q4 {y}", 4), "period": "FY", **over}, growth[y]) for y in years]


def _scaled(row, factor):
    keys = ("revenue", *sos._YEAR_SUM_LINES)
    return {**row, **{k: row[k] * factor for k in keys}}


def _build(cashflow, income=None, cap=CAP, **kw):
    income = cashflow if income is None else income
    svc = _svc()
    points, diag = svc._build_quarters(cashflow, income, cap, ticker="RIO", **kw)
    missing, fallback = set(diag.missing_cash_flow_periods), set(diag.ttm_fallback_periods)
    summary = svc._build_summary(
        points, cap, missing_cash_flow_periods=missing, ttm_fallback_periods=fallback, ticker="RIO",
        trailing_cash=diag.trailing_cash)
    return points, diag, summary


def _yields(points):
    return {p.period: (p.dividend_yield, p.buyback_yield) for p in points}


# ── the bug ──────────────────────────────────────────────────────────────────


def test_a_half_year_filer_sums_two_halves_not_four():
    points, diag, summary = _build(_halves(*HALVES))
    assert len(points) == 8
    assert set(_yields(points).values()) == {(4.0, 1.0)}
    assert (summary.dividend_yield, summary.buyback_yield, summary.total_yield) == (4.0, 1.0, 5.0)
    assert summary.buyback_status == "Moderate"
    assert diag.ttm_fallback_periods == []          # two halves ARE a year, not an estimate
    assert points[-1].dividend_amount == 3000.0     # the bar's own cash is untouched


@pytest.mark.asyncio
async def test_the_served_card_reads_the_year_the_average_and_the_verdict():
    rows = _halves(*HALVES)
    fmp = _FMP(cashflow=rows, income=rows, quote={"marketCap": CAP, "price": 60.0},
               ratios=[{"date": "2025-12-31", "fiscalYear": "2025", "dividendPerShare": 6.0}],
               profile=[{"lastDividend": 6.0, "currency": "USD"}],
               hist=[{"date": r["date"], "marketCap": CAP} for r in rows])
    resp, _earnings, degraded = await _wire(fmp)._build_signal_of_confidence("RIO")
    assert degraded == []
    assert resp.summary.dividend_yield == 4.0 and resp.summary.buyback_status == "Moderate"
    info = resp.dividend_info
    # eight half-years are four years, and a flat payer yields its own average
    assert (info.five_year_avg_yield, info.avg_yield_window) == (4.0, "4Y")
    assert info.status == "Fair"


@pytest.mark.asyncio
@pytest.mark.parametrize("rows, covers", [(_halves(*HALVES), {"six months"}), (None, {None})])
async def test_the_research_tool_says_a_row_covers_six_months(rows, covers):
    """Listed under "quarters" as "Q2", a half's cash read as one quarter's."""
    from app.services.agents.fmp_tools import shareholder_returns_block

    rows = rows or _quarters(*[f"Q{q} {y}" for y in (23, 24, 25) for q in (1, 2, 3, 4)])
    fmp = _FMP(cashflow=rows, income=rows, quote={"marketCap": CAP, "price": 60.0},
               ratios=[{"date": "2025-12-31", "fiscalYear": "2025", "dividendPerShare": 6.0}],
               profile=[{"lastDividend": 6.0, "currency": "USD"}],
               hist=[{"date": r["date"], "marketCap": CAP} for r in rows])
    resp, _earnings, _degraded = await _wire(fmp)._build_signal_of_confidence("RIO")
    block = shareholder_returns_block(resp, "USD")
    assert block["available"] is True and block["quarters"]
    assert {r.get("covers") for r in block["quarters"]} == covers


def test_the_verdict_compares_this_year_with_the_years_before_it():
    """A halved payout is "Low" against its own history; the baseline starts right after the
    two halves that make up this year."""
    rows = _halves(*HALVES[:-2]) + _halves(*HALVES[-2:], commonDividendsPaid=-1.5e9)
    points, diag, summary = _build(rows)
    n = len(diag.trailing_cash.periods)
    newest, baseline = S._verdict_points(points, set(), set(diag.ttm_fallback_periods), n)
    assert n == 2 and newest.dividend_yield == summary.dividend_yield == 2.0
    assert [p.dividend_yield for p in baseline] == [4.0] * 6
    info = _svc()._build_dividend_info(
        [], 2.0, 1.0, data_points=points, pays_common_dividend=True, trailing_points=n,
        half_year_periods=diag.half_year_periods)
    assert info.status == "Low" and info.avg_yield_window == "4Y"


def test_uneven_halves_are_a_trailing_year_not_the_last_half_doubled():
    """An interim of 1B and a final of 5B: 4% at every point, never 1.33% then 6.67%."""
    rows = [_row(x, 2, commonDividendsPaid=-(1e9 if x[1] == "2" else 5e9)) for x in HALVES]
    points, _diag, summary = _build(rows)
    assert {p.dividend_yield for p in points} == {4.0} and summary.dividend_yield == 4.0


# ── lone, missing and duplicate halves ───────────────────────────────────────


def test_the_first_half_on_file_is_doubled():
    points, diag, summary = _build(_halves("Q2 25", "Q4 25", "Q2 26"), annual_cashflow=_annual(25))
    assert _yields(points) == {"Q2 '25": (4.0, 1.0), "Q4 '25": (4.0, 1.0), "Q2 '26": (4.0, 1.0)}
    assert diag.ttm_fallback_periods == ["Q2 '25"]
    assert summary.dividend_yield == 4.0


def test_a_missing_half_leaves_the_newest_one_doubled(caplog):
    """Both statements lack Q4 25: Q2 26 stands alone, and Q2 25 is never its other half."""
    rows = _halves("Q2 23", "Q4 23", "Q2 24", "Q4 24", "Q2 25") + _halves(
        "Q2 26", commonDividendsPaid=-2.4e9)
    with caplog.at_level("WARNING"):
        points, diag, summary = _build(rows)
    assert _yields(points)["Q2 '26"][0] == 3.2 == summary.dividend_yield
    assert "Q2 '26" in diag.ttm_fallback_periods and diag.trailing_cash.quarters == 2
    assert "[soc-ttm-partial] ticker=RIO" in caplog.text
    assert _yields(points)["Q2 '25"] == (4.0, 1.0)


def test_a_half_with_no_cash_flow_row_is_not_bridged():
    income = _halves(*HALVES)
    cash = [r for r in income if r["date"] != "2025-12-31"]
    points, diag, summary = _build(cash, income)
    assert diag.missing_cash_flow_periods == ["Q4 '25"]
    assert diag.trailing_cash.periods == ("Q2 '26",) and summary.dividend_yield == 4.0
    assert _yields(points)["Q2 '26"] == (4.0, 1.0)


def test_duplicate_unsorted_and_drifting_rows_change_nothing():
    income = _halves(*HALVES)
    cash = [dict(r, date=r["date"].replace("12-31", "12-30")) for r in income]
    assert _build([*reversed(cash), cash[3], cash[-1]], [income[-1], *income])[2] == \
        _build(income)[2]


@pytest.mark.parametrize("weeks", [(26, 26), (26, 27), (27, 26), (25, 28)])
def test_52_53_week_halves(weeks):
    day, rows = date(2021, 7, 3), []
    for i in range(10):
        rows.append(_row(HALVES[i], 2, date=day.isoformat()))
        day += timedelta(weeks=weeks[i % 2])
    points, _diag, summary = _build(rows)
    assert {p.dividend_yield for p in points} == {4.0} and summary.dividend_yield == 4.0


def test_the_no_cap_summary_reads_the_newest_points_own_year():
    rows = _halves(*HALVES)
    svc = _svc()
    points, diag = svc._build_quarters(rows, rows, None, {r["date"]: CAP for r in rows})
    assert svc._build_summary(points, None, trailing_cash=diag.trailing_cash).dividend_yield == 4.0


def test_unknown_yields_stay_unknown_for_a_half_year_filer():
    rows = _halves(*HALVES)
    points, diag = _svc()._build_quarters(rows, rows, None)
    out = _svc()._build_summary(points, None, yields_known=False, trailing_cash=diag.trailing_cash)
    assert out.yields_known is False and out.dividend_yield == 0.0


# ── a filer that switched cadence ────────────────────────────────────────────

Q_2425 = ["Q1 24", "Q2 24", "Q3 24", "Q4 24", "Q1 25", "Q2 25", "Q3 25", "Q4 25"]


def test_half_years_then_quarters():
    """The halves stay halves, the first quarters are quarters, and no window mixes 15 months."""
    old = _halves("Q2 22", "Q4 22", "Q2 23", "Q4 23", "Q2 24", "Q4 24")
    for new in (["Q1 25"], ["Q1 25", "Q2 25"], ["Q1 25", "Q2 25", "Q3 25"],
                ["Q1 25", "Q2 25", "Q3 25", "Q4 25"], Q_2425[4:] + ["Q1 26"]):
        points, diag, summary = _build(old + _quarters(*new))
        assert {p.dividend_yield for p in points} == {4.0}, new
        assert summary.dividend_yield == 4.0 and summary.buyback_yield == 1.0, new
        assert not diag.half_year_periods & {f"{x[:2]} '{x[3:]}" for x in new}
    assert diag.trailing_cash is None               # four quarters: the ordinary sum


def test_quarters_then_half_years():
    """A run of two halves after quarters is told from two missing quarters by the annual
    statement: the year's two rows add up to it."""
    for new in (["Q2 26", "Q4 26"], ["Q2 26", "Q4 26", "Q2 27"]):
        points, diag, summary = _build(
            _quarters(*Q_2425) + _halves(*new), annual_cashflow=_annual(24, 25, 26))
        assert diag.half_year_periods == {f"{x[:2]} '{x[3:]}" for x in new}
        assert {p.dividend_yield for p in points} == {4.0} and summary.dividend_yield == 4.0


def test_an_average_over_mixed_reports_says_how_many_quarters():
    points, diag, _s = _build(_halves("Q2 23", "Q4 23", "Q2 24", "Q4 24") + _quarters("Q1 25"))
    info = _svc()._build_dividend_info(
        [], 4.0, 1.0, data_points=points, pays_common_dividend=True,
        half_year_periods=diag.half_year_periods)
    assert info.avg_yield_window == "9Q"


# ── a quarterly filer is left alone ──────────────────────────────────────────


def _without(*gone):
    return [r for r, label in zip(_quarters(*Q_2425), Q_2425) if label not in gone]


@pytest.mark.parametrize("rows", [
    _without("Q1 25", "Q3 25"),                          # Q4, Q2, Q4: a half-year's own labels
    _without("Q2 24", "Q4 24"),
    _without("Q3 25"), _without("Q1 24", "Q2 24"), _without("Q2 25", "Q3 25"),
    [dict(r, revenue=None) for r in _without("Q1 25", "Q3 25")],      # nothing to size by
    [dict(r, revenue=r["revenue"] * (1.4 if r["period"] in ("Q2", "Q4") else 0.6))
     for r in _without("Q1 25", "Q3 25")],               # 70% of the year in those two
    _quarters("Q1 25", "Q3 25", "Q1 26"),                # nothing but the holes
    _quarters("Q2 25", "Q4 25", "Q2 26"),
    _quarters("Q1 24", "Q3 24", "Q1 25", "Q3 25"),       # the labels say so
    _quarters("Q2 25", "Q4 25"),                         # one gap proves nothing
    _quarters(*Q_2425), _quarters("Q4 25"), [],
], ids=range(14))
def test_missing_quarters_are_never_half_years(rows):
    points, diag, summary = _build(rows)
    assert diag.half_year_periods == set() and diag.trailing_cash is None
    # today's figures: a quarter with no four in a row behind it is x4, the last four are the year
    assert all(p.dividend_yield == 4.0 for p in points)
    assert summary.dividend_yield == (4.0 if rows else 0.0)


def test_a_quarter_one_statement_still_holds_settles_it():
    """The cash flow lacks every Q1 and Q3, the income statement has them all."""
    income = _quarters(*Q_2425)
    cash = [r for r in income if r["period"] in ("Q2", "Q4")]
    _points, diag, _summary = _build(cash, income)
    assert diag.half_year_periods == set()


# ── the annual statement decides (review of 2026-12-20) ─────────────────────


SIX_HALVES = ["Q2 25", "Q4 25", "Q2 26", "Q4 26", "Q2 27", "Q4 27"]


@pytest.mark.parametrize("annual", [None, _annual(24, 25, 26, 27, growth={25: .7, 26: .7, 27: .7})])
def test_halves_after_quarters_survive_a_revenue_fall(annual):
    rows = _quarters("Q1 24", "Q2 24", "Q3 24", "Q4 24") + [
        _scaled(r, 0.7) for r in _halves(*SIX_HALVES)]
    points, diag, summary = _build(rows, annual_cashflow=annual)
    assert len(diag.half_year_periods) == 6
    assert set(_yields(points).values()) == {(4.0, 1.0)}
    assert (summary.dividend_yield, summary.buyback_yield) == (4.0, 1.0)
    assert [p.covers_six_months for p in points] == [None] * 2 + [True] * 6


@pytest.mark.parametrize("annual", [None, _annual(22, 23, 24, 25, growth={25: 1.4})])
def test_halves_before_quarters_survive_growth(annual):
    rows = _halves("Q2 22", "Q4 22", "Q2 23", "Q4 23", "Q2 24", "Q4 24") + [
        _scaled(r, 1.4) for r in _quarters("Q1 25", "Q2 25", "Q3 25", "Q4 25")]
    points, diag, summary = _build(rows, annual_cashflow=annual)
    assert len(diag.half_year_periods) == 4 and diag.trailing_cash is None
    assert set(_yields(points).values()) == {(4.0, 1.0)} and summary.dividend_yield == 4.0


@pytest.mark.parametrize("growth", [1.0, 1.5, 1.6, 2.0, 4.0])
@pytest.mark.parametrize("with_annual", [True, False])
def test_a_growing_quarterly_filer_with_two_missing_quarters(growth, with_annual):
    rows = _quarters("Q1 23", "Q2 23", "Q3 23", "Q4 23", "Q1 24", "Q2 24", "Q3 24", "Q4 24") + [
        _scaled(r, growth) for r in _quarters("Q2 25", "Q4 25")]
    annual = _annual(23, 24, 25, growth={25: growth}) if with_annual else None
    points, diag, summary = _build(rows, annual_cashflow=annual)
    assert diag.half_year_periods == set() and diag.trailing_cash is None
    assert all(p.covers_six_months is None for p in points)
    assert (summary.dividend_yield, summary.buyback_status) == (4.0, "Moderate")


def _spans(labels, annual, size=None, **over):
    rows = {r["date"]: r for r in (_row(x, size, **over) for x in labels)}
    return {d[2:7] for d in S._half_year_dates(rows, {}, annual)}


def test_many_missing_quarters_are_settled_by_the_annual_statement():
    """Five six-month gaps and not one Q1 or Q3: only the year's total tells."""
    labels = ["Q2 23", "Q4 23", "Q2 24", "Q4 24", "Q2 25", "Q4 25"]
    assert _spans(labels, None) and not _spans(labels, _annual(23, 24, 25))
    assert len(_spans(labels, _annual(23, 24, 25), size=2)) == 6


def test_a_year_no_annual_row_covers_follows_the_nearest_judged_one():
    labels = ["Q2 23", "Q4 23", "Q2 24", "Q4 24", "Q2 25"]
    assert len(_spans(labels, _annual(24), size=2)) == 5
    assert not _spans(labels, _annual(24))


def test_two_halves_alone_on_file_are_a_year_when_the_annual_says_so():
    points, diag, summary = _build(_halves("Q2 25", "Q4 25"), annual_cashflow=_annual(25))
    assert set(_yields(points).values()) == {(4.0, 1.0)} and diag.trailing_cash.quarters == 4
    assert summary.dividend_yield == 4.0


def test_a_filer_that_switched_in_mid_year():
    """A half, then two quarters, add up to the year; so do two quarters, then a half."""
    first = {r["date"]: r for r in _halves("Q2 25") + _quarters("Q3 25", "Q4 25")}
    last = {r["date"]: r for r in _quarters("Q1 25", "Q2 25") + _halves("Q4 25")}
    assert S._half_year_dates(first, {}, _annual(25)) == {"2025-06-30"}
    assert S._half_year_dates(last, {}, _annual(25)) == {"2025-12-31"}
    gone = {r["date"]: r for r in _quarters("Q2 25", "Q3 25", "Q4 25")}
    assert S._half_year_dates(gone, {}, _annual(25)) == set()
    assert S._proven_spans(gone, _annual(25)) == {"2025-06-30": False}


def test_half_year_cash_beside_a_quarterly_income_statement():
    """The cash flow comes every six months, the income statement every three."""
    income = _quarters(*Q_2425)
    cash = _halves("Q2 24", "Q4 24", "Q2 25", "Q4 25")
    points, diag, summary = _build(cash, income, annual_cashflow=_annual(24, 25))
    assert diag.half_year_periods == {"Q2 '24", "Q4 '24", "Q2 '25", "Q4 '25"}
    assert (summary.dividend_yield, summary.buyback_yield) == (4.0, 1.0)
    assert {p.dividend_yield for p in points if p.cash_flow_reported} == {4.0}


@pytest.mark.parametrize("annual", [
    [{"date": None}, {"date": "x"}, "row", None],                      # malformed
    [{"date": "2026-12-31"}],                                          # no lines
    [{**_annual(26)[0], "depreciationAndAmortization": 0, "operatingCashFlow": None,
      "capitalExpenditure": "n/a", "netIncome": 0.0}],                 # blanks
    [{**_annual(26)[0], "depreciationAndAmortization": 2e9, "operatingCashFlow": 8e9}],  # a tie
    _annual(24, 25),                                                   # not filed yet
], ids=["malformed", "no-lines", "blank", "tie", "absent"])
def test_an_annual_row_that_cannot_be_compared_leaves_two_gaps_as_quarters(annual):
    labels = [*Q_2425, "Q2 26", "Q4 26"]
    assert _spans(labels, annual) == set()


def test_an_annual_row_in_another_currency_is_not_compared():
    labels = ["Q2 25", "Q4 25"]
    assert len(_spans(labels, _annual(25), size=2)) == 2
    assert _spans(labels, _annual(25, reportedCurrency="EUR"), size=2) == set()


def test_dividends_paid_only_in_those_two_quarters_prove_nothing():
    rows = {r["date"]: r for r in _quarters(*Q_2425, "Q2 26", "Q4 26", commonDividendsPaid=-3e9)}
    annual = [{"date": "2026-12-31", "commonDividendsPaid": -6e9}]
    assert S._half_year_dates(rows, {}, annual) == set()


@pytest.mark.asyncio
async def test_the_builder_hands_over_the_annual_statement():
    """Two halves after quarters: only the annual leg can tell, so it must be wired."""
    rows = _quarters(*Q_2425) + _halves("Q2 26", "Q4 26")

    class Fmp(_FMP):
        async def get_cash_flow_statement(self, ticker, period="annual", limit=0, **kw):
            return _annual(24, 25, 26) if period == "annual" else rows

    fmp = Fmp(cashflow=rows, income=rows, quote={"marketCap": CAP, "price": 60.0},
              ratios=[{"date": "2026-12-31", "fiscalYear": "2026", "dividendPerShare": 6.0}],
              profile=[{"lastDividend": 6.0, "currency": "USD"}],
              hist=[{"date": r["date"], "marketCap": CAP} for r in rows])
    resp, *_rest = await _wire(fmp)._build_signal_of_confidence("RIO")
    assert resp.summary.dividend_yield == 4.0
    assert [p.period for p in resp.data_points if p.covers_six_months] == ["Q2 '26", "Q4 '26"]


def test_an_undated_row_never_raises():
    assert S._half_year_dates({"not-a-date": {}}, {}) == set()
    assert S._half_year_dates({}, {}) == set()


def test_cached_rows_of_the_old_sum_are_rebuilt():
    assert sos._PAYLOAD_VERSION >= 18


# ── the first half after quarterly reports, before its annual statement ──────


def _cash(rows, *opening_closing):
    """The rows with their opening and closing cash, oldest first."""
    return [{**r, "cashAtBeginningOfPeriod": o, "cashAtEndOfPeriod": c}
            for r, (o, c) in zip(rows, opening_closing)]


_STEPS = [(10e9, 11e9), (11e9, 9e9), (9e9, 12e9), (12e9, 14e9)]
_Q_25 = _quarters("Q1 25", "Q2 25", "Q3 25", "Q4 25")


def _switch(opening=14e9, size=2, **over):
    return _cash(_Q_25 + [{**_row("Q2 26", size), **over}], *_STEPS, (opening, 20e9))


def test_the_first_half_after_quarters_is_a_half_before_the_annual_is_filed():
    points, diag, summary = _build(_switch(), annual_cashflow=_annual(25))
    assert diag.half_year_periods == {"Q2 '26"} and points[-1].covers_six_months is True
    assert _yields(points)["Q2 '26"] == (4.0, 1.0)            # the half and the two quarters before
    assert (summary.dividend_yield, summary.buyback_yield) == (4.0, 1.0)


def test_the_second_half_of_that_year_follows_the_first():
    rows = _switch() + _cash([_row("Q4 26", 2)], (20e9, 21e9))
    assert S._half_year_dates({r["date"]: r for r in rows}, {}, _annual(25)) == {
        "2026-06-30", "2026-12-31"}


@pytest.mark.parametrize("rows", [
    _switch(opening=12e9, size=1),                       # the missing quarter moved the cash
    _switch(opening=12e9, size=2.2),                     # ... whatever the company's growth
    _switch(size=1),                                     # cash stood still, but one quarter's size
    _switch(size=1.5),                                   # ... or a fast grower's quarter
    _switch(opening=0), _switch(opening=None), _switch(opening="n/a"),
    _switch(depreciationAndAmortization=0), _switch(depreciationAndAmortization=None),
    _switch(depreciationAndAmortization=-2e9), _switch(reportedCurrency="EUR"),
    _switch()[3:],                                       # one quarter is no yardstick
    [_switch()[0], *_switch()[3:]],                      # nor are quarters with a hole
], ids=["missing", "missing-growth", "flat-cash", "flat-cash-growth", "zero", "null", "text",
        "no-dep", "null-dep", "negative-dep", "currency", "one-quarter", "hole"])
def test_anything_less_than_both_proofs_stays_a_quarter(rows):
    by_date = {r["date"]: r for r in rows}
    assert "2026-06-30" not in S._half_year_dates(by_date, {}, None)


def test_an_annual_statement_outranks_the_opening_cash():
    """Filed and adding up to more than the rows: quarters are missing, whatever the cash says."""
    rows = _switch(size=2) + _cash([_row("Q4 26", 1)], (20e9, 21e9))
    annual = [{**_annual(26)[0], **{k: _annual(26)[0][k] * 2 for k in sos._YEAR_SUM_LINES}}]
    assert S._half_year_dates({r["date"]: r for r in rows}, {}, annual) == set()


def test_the_opening_cash_proof_needs_quarters_before_it():
    """A long-standing half-year filer never reaches it, and one bad date never raises."""
    assert S._opens_after_last_close(_cash(_halves("Q2 25", "Q4 25"), (1e9, 2e9), (2e9, 3e9)), 1) is False
    bad = _switch() + [{**_row("Q4 26", 2), "date": "not-a-date"}]
    assert S._half_year_dates({r["date"]: r for r in bad}, {}, None) == {"2026-06-30"}
