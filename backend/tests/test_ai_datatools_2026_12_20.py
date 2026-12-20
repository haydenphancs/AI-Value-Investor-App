"""Ask Cay AI's data tools, deep check of 2026-12-20: half-year filers, dividend cash coverage,
the share-count window, the year about to be reported, sub-cent EPS, foreign suffixes and the
peers of a dotted share class. Hermetic: every source is a fake.
"""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace as NS

import pytest

from app.services import chat_financials_tool as cft
from app.services import chat_ownership_tool as cot
from app.services import chat_profile_tool as cpt
from app.services.agents.chat_tools import normalize_period

TODAY = date(2026, 12, 20)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    cft._inflight.clear()
    cft._source_tasks.clear()
    cpt._peers_mem.clear()
    monkeypatch.setattr(cft, "_today_et", lambda: TODAY)
    monkeypatch.setattr(cft, "_BLOCK_WAIT_SECONDS", 2.0)
    yield
    cft._inflight.clear()
    cft._source_tasks.clear()
    cpt._peers_mem.clear()


def _kf(**over):
    base = {"ticker": "KO", "company_name": "Acme", "rows": {"Dividends": "2.12 (2.27%)"},
            "unavailable": [], "live_price_ok": True, "statement_currency": "USD",
            "price_currency": "USD", "is_fund": False, "fcf_not_meaningful": False,
            "financial_services": False,
            "balance_sheet": {"period_end": "2025-12-31", "fiscal_year": "2025"}}
    base.update(over)
    return base


def _pts(pairs):
    return [{"period": p, "value": v} for p, v in pairs]


def _period(text):
    per, _note = normalize_period(text)
    assert per is not None
    return per


# ── CFT-1: a half-year filer ─────────────────────────────────────────────────────

BHP_Q = [("Q4 '24", 27.2e9), ("Q2 '25", 25.2e9), ("Q4 '25", 26.1e9), ("Q2 '26", 27.0e9),
         ("Q4 '26", 27.6e9)]


def _bhp(**over):
    return {"revenue_quarterly": _pts(BHP_Q), "revenue_annual": _pts([("2025", 51.3e9), ("2026", 54.6e9)]),
            **over}


def test_half_year_rows_are_named_six_months_never_a_quarter():
    block = cft._growth_block(_bhp(), _kf(), 2, 3)
    assert block["revenue"]["quarterly"][0] == "six months to Q4 '26: 27.60B"
    assert all(r.startswith("six months to ") for r in block["revenue"]["quarterly"])
    assert block["revenue"]["annual"][0].startswith("FY2026")
    assert "not a quarter" in block["reporting_cadence"]


def test_the_half_year_filers_missing_quarter_is_not_a_gap_in_the_data():
    for wanted in ("Q1 FY2026", "Q3 FY2025", "Q1 FY2027"):
        text = cft._growth_period_block(_bhp(), _kf(), _period(wanted))["not_in_data"]
        assert "every six months" in text and "gap" not in text and "not reported yet" not in text
        assert "six months to Q" in text
    # a half-year it does hold is served, marked
    row = cft._growth_period_block(_bhp(), _kf(), _period("Q2 FY2026"))
    assert row["revenue"].startswith("six months to Q2 FY2026: 27.00B") and "reporting_cadence" in row


@pytest.mark.parametrize("labels,marked", [
    # one missing quarter in a quarterly filer, and a real gap: nothing is a half-year
    (["Q1 '25", "Q2 '25", "Q4 '25", "Q1 '26", "Q2 '26"], []),
    (["Q4 '25", "Q2 '26"], []),                                         # too few to judge
    ([], []),
    # went from quarters to half-years: the first row of the run is still a quarter
    (["Q1 '24", "Q2 '24", "Q4 '24", "Q2 '25"], ["Q4 '24", "Q2 '25"]),
    # went from half-years to quarters
    (["Q4 '23", "Q2 '24", "Q4 '24", "Q1 '25", "Q2 '25"], ["Q4 '23", "Q2 '24", "Q4 '24"]),
])
def test_only_the_half_year_run_is_marked(labels, marked):
    keys = cft._half_year_keys(_pts([(x, 1.0) for x in reversed(labels)]))
    assert keys == {cft._period_key(x) for x in marked}


def test_a_quarter_another_series_holds_keeps_a_quarterly_filer_quarterly():
    eps = _pts([("Q4 '24", 1.0), ("Q2 '25", 1.0), ("Q4 '25", 1.0)])
    revenue = _pts([(q, 1e9) for q in ("Q4 '24", "Q1 '25", "Q2 '25", "Q3 '25", "Q4 '25")])
    block = cft._growth_block({"eps_quarterly": eps, "revenue_quarterly": revenue}, _kf(), 1, 8)
    assert "six months" not in json.dumps(block)


def test_a_true_gap_keeps_the_gap_wording():
    resp = {"revenue_quarterly": _pts([(q, 1e9) for q in ("Q1 '25", "Q2 '25", "Q4 '25", "Q1 '26")])}
    assert "a gap in the filed data" in cft._growth_period_block(
        resp, _kf(), _period("Q3 FY2025"))["not_in_data"]


def test_margins_and_earnings_mark_half_years_too():
    margins = {"quarterly": [{"period": p, "net_margin": 20.0} for p, _v in BHP_Q]}
    block = cft._margins_block(margins, 1, 2)
    assert block["quarterly"][0].startswith("six months to Q4 '26") and "reporting_cadence" in block
    days = ("2025-06-30", "2025-12-31", "2026-06-30")
    rows = [{"quarter": f"Q{i}", "actual_value": 1.0, "fiscal_date": d} for i, d in enumerate(days)]
    earnings = cft._earnings_block({"eps_quarters": rows}, _kf(), 6)
    assert all(r.startswith("six months to ") for r in earnings["eps"])
    assert "reporting_cadence" in earnings


@pytest.mark.asyncio
async def test_the_envelope_never_calls_a_half_year_a_fiscal_quarter(monkeypatch):
    async def kf(_s):
        return _kf()

    async def growth(_s):
        return _bhp()

    monkeypatch.setattr(cft, "_load_key_facts", kf)
    monkeypatch.setattr(cft, "_load_growth", growth)
    out = await cft.fetch_company_financials("BHP", "growth", "Q2 FY2026")
    assert out["period"] == "Q2 FY2026: a six-month period, not a fiscal quarter"


# ── CFT-2: the share count's window ──────────────────────────────────────────────

def _soc(quarters, *, info=True, **summary):
    """quarters: (label, dividends in millions, shares in millions[, cash_flow_reported])."""
    return {
        "data_points": [{"period": q[0], "dividend_amount": q[1], "shares_outstanding": q[2],
                         "cash_flow_reported": q[3] if len(q) > 3 else True} for q in quarters],
        "summary": {"share_count_change_known": True, "share_count_change": -7.0,
                    "dividend_yield": 2.8, **summary},
        "dividend_info": {} if info else None,
    }


def test_the_share_count_change_names_its_start_and_its_window():
    soc = _soc([("Q1 '25", 10, None), ("Q2 '25", 10, 1000.0), ("Q3 '25", 10, 930.0)])
    text = cft._dividends_block(soc, _kf())["share_count_change"]
    assert text == "-7.0% since Q2 '25 (up to eight quarters, not a twelve-month change)"


def test_the_dividends_basis_says_which_yield_is_current():
    basis = cft._dividends_block(_soc([]), _kf())["basis"]
    assert "key_stats_dividends, where shown, is today's dividend yield" in basis
    assert "not the live price" in basis and "Trailing-twelve-month" not in basis


# ── L3: dividends against the free cash flow of the same periods ─────────────────

KO = [("Q4 '24", 4000, 4300), ("Q1 '25", 100, 4300), ("Q2 '25", 2200, 4300), ("Q3 '25", 2200, 4300),
      ("Q4 '25", 4280, 4300), ("Q1 '26", 2250, 4300), ("Q2 '26", 2250, 4300), ("Q3 '26", 2250, 4300)]
KO_FCF = {"free_cash_flow_annual": _pts([("2025", 5.30e9)]),
          "free_cash_flow_quarterly": _pts([("Q4 '25", 2.0e9), ("Q1 '26", 2.0e9), ("Q2 '26", 4.0e9),
                                            ("Q3 '26", 4.5e9)])}


def test_dividends_above_free_cash_flow_are_said_plainly():
    rows = cft._cash_coverage(_soc(KO), KO_FCF, _kf())["by_period"]
    assert rows[0] == ("the four quarters Q4 FY2025 to Q3 FY2026: dividends paid 11.03B, free cash "
                       "flow 12.50B - dividends were 88.2% of free cash flow")
    assert rows[1] == ("FY2025: dividends paid 8.78B, free cash flow 5.30B - dividends EXCEEDED "
                       "free cash flow (165.7% of it)")


def test_a_negative_free_cash_flow_never_gives_a_percentage():
    rows = cft._cash_coverage(_soc(KO), {"free_cash_flow_annual": _pts([("2025", -1.2e9)])},
                              _kf())["by_period"]
    assert rows == ["FY2025: dividends paid 8.78B, free cash flow -1.20B - dividends EXCEEDED free "
                    "cash flow, which was negative"]


def test_the_latest_four_quarters_are_not_repeated_when_they_are_the_fiscal_year():
    growth = {"free_cash_flow_annual": _pts([("2025", 10e9)]),
              "free_cash_flow_quarterly": _pts([(f"Q{q} '25", 2.5e9) for q in (1, 2, 3, 4)])}
    assert len(cft._cash_coverage(_soc(KO[:5]), growth, _kf())["by_period"]) == 1


@pytest.mark.parametrize("quarters,growth", [
    # a blank or unreported dividend quarter, a hole in the run, free cash flow for another period
    ([("Q4 '25", 10, 1), ("Q1 '26", 0.0, 1), ("Q2 '26", 10, 1), ("Q3 '26", 10, 1)], KO_FCF),
    ([("Q4 '25", 10, 1), ("Q1 '26", 10, 1, False), ("Q2 '26", 10, 1), ("Q3 '26", 10, 1)], KO_FCF),
    ([("Q3 '25", 10, 1), ("Q4 '25", 10, 1), ("Q2 '26", 10, 1), ("Q3 '26", 10, 1)], KO_FCF),
    ([("Q4 '25", 10, 1), ("Q1 '26", 10, 1), ("Q2 '26", 10, 1), ("Q3 '26", 10, 1)],
     {"free_cash_flow_quarterly": KO_FCF["free_cash_flow_quarterly"][:3]}),
    ([("Q4 '25", 10, 1), ("Q1 '26", 10, 1), ("Q2 '26", 10, 1), ("Q3 '26", float("nan"), 1)], KO_FCF),
    ([], KO_FCF),
])
def test_periods_that_do_not_align_are_never_computed(quarters, growth):
    out = cft._cash_coverage(_soc(quarters), growth, _kf())
    assert "by_period" not in out and out["status"].startswith("not computed")


def test_no_coverage_for_a_lender_or_a_non_payer_and_a_status_when_unknown():
    soc = _soc(KO)
    assert cft._cash_coverage(soc, KO_FCF, _kf(fcf_not_meaningful=True)) is None
    assert cft._cash_coverage(soc, {**KO_FCF, "series_not_meaningful": ["free_cash_flow"]}, _kf()) is None
    assert cft._cash_coverage(_soc(KO, info=False), KO_FCF, _kf()) is None
    unknown = cft._cash_coverage(soc, KO_FCF, _kf(fcf_not_meaningful=None, financial_services=None))
    assert "bank or insurer" in unknown["status"]


# ── A half-year payer: the card's trailing year is two reports, not four ─────────

HALVES = [f"Q{q} '{y}" for y in (23, 24, 25, 26) for q in (2, 4)]


def _half_payer(labels=HALVES, six_months=None, **over):
    """BHP-shaped, built by the real service: 3.0B each half on a 150B value is 4.00% a year.
    ``six_months`` = the labels that are half-years (all by default); every fiscal year's annual
    statement books 4.0B of depreciation and 8.0B of operating cash flow."""
    from app.services.signal_of_confidence_service import SignalOfConfidenceService

    svc = object.__new__(SignalOfConfidenceService)
    ends = {"1": "03-31", "2": "06-30", "3": "09-30", "4": "12-31"}
    rows = [{"date": f"20{p[-2:]}-{ends[p[1]]}", "period": p[:2], "fiscalYear": f"20{p[-2:]}",
             "commonDividendsPaid": -3e9, "commonStockRepurchased": -0.5e9,
             "weightedAverageShsOut": 5e9 + i * 1e7,
             "depreciationAndAmortization": 1e9 * n, "operatingCashFlow": 2e9 * n}
            for i, p in enumerate(labels)
            for n in [2 if six_months is None or p in six_months else 1]]
    annual = [{"date": f"20{p[-2:]}-12-31", "depreciationAndAmortization": 4e9,
               "operatingCashFlow": 8e9} for p in labels if p[1] == "4"]
    points, diag = svc._build_quarters(rows, rows, 150e9, ticker="BHP", annual_cashflow=annual)
    info = {"five_year_avg_yield": 8.0, "avg_yield_window": "8Q", "dividend_per_share": 1.2, **over}
    return NS(data_points=points, dividend_info=info, degraded=[],
              summary=svc._build_summary(points, 150e9, trailing_cash=diag.trailing_cash))


def test_a_half_year_payers_two_years_of_cash_are_never_a_trailing_year():
    soc = _half_payer()
    block = cft._dividends_block(soc, _kf())
    assert (block["dividend_yield_ttm"], block["buyback_yield_ttm"]) == ("4.00%", "0.67%")
    assert block["average_yield"] == "8.00% (average over the last 8 quarters)"
    assert "every six months" in block["reporting_cadence"]
    assert block["key_stats_dividends"].startswith("2.12 (2.27%)")
    assert block["share_count_change"] == (
        "+1.4% since Q2 '23 (up to eight reports, half-years among them, not a twelve-month change)")


def test_a_yearly_average_survives_for_a_half_year_payer():
    soc = _half_payer(five_year_avg_yield=4.1, avg_yield_window="5Y")
    assert cft._dividends_block(soc, _kf())["average_yield"] == "4.10% (average over 5 years)"


@pytest.mark.parametrize("labels,six_months,named", [
    # quarterly throughout, and with ONE quarter missing: the card's own figures stand
    (["Q3 '25", "Q4 '25", "Q1 '26", "Q2 '26", "Q3 '26"], [], False),
    (["Q2 '25", "Q4 '25", "Q1 '26", "Q2 '26", "Q3 '26"], [], False),
    # the fiscal year's Q1 and Q3 are missing: a half-year's own labels, but two quarters
    (["Q1 '24", "Q2 '24", "Q3 '24", "Q4 '24", "Q2 '25", "Q4 '25"], [], False),
    # half-years before the last four quarters are not in the trailing year; one inside is named
    (["Q2 '24", "Q4 '24", "Q2 '25", "Q3 '25", "Q4 '25", "Q1 '26", "Q2 '26"],
     ["Q2 '24", "Q4 '24", "Q2 '25"], False),
    (["Q2 '24", "Q4 '24", "Q2 '25", "Q3 '25", "Q4 '25", "Q1 '26"],
     ["Q2 '24", "Q4 '24", "Q2 '25"], True),
    # a half-year filer missing one half: no two six-month label gaps in a row
    (["Q2 '23", "Q4 '23", "Q4 '24", "Q2 '25"], ["Q2 '23", "Q4 '23", "Q4 '24", "Q2 '25"], True),
])
def test_the_cadence_is_the_services_verdict_never_the_labels(labels, six_months, named):
    soc = _half_payer(labels, six_months)
    assert {p.period for p in soc.data_points if p.covers_six_months} == set(six_months)
    block = cft._dividends_block(soc, _kf())
    assert "dividend_yield_ttm" in block and "buyback_yield_ttm" in block
    assert "average_yield" in block                 # every point is a trailing year now
    assert ("reporting_cadence" in block) is named
    assert ("half-years among them" in block["share_count_change"]) is bool(six_months)


def test_two_half_years_are_the_fiscal_year_for_coverage():
    growth = {"free_cash_flow_annual": _pts([("2026", 5e9)]),
              "free_cash_flow_quarterly": _pts([(p, 2.5e9) for p in HALVES])}
    assert cft._cash_coverage(_half_payer(), growth, _kf())["by_period"] == [
        "FY2026: dividends paid 6.00B, free cash flow 5.00B - dividends EXCEEDED free cash flow "
        "(120.0% of it)"]
    # the year the filer went quarterly lacks its Q1 row: never a part-year called a year
    mixed = _half_payer(["Q2 '25", "Q4 '25", "Q2 '26", "Q3 '26", "Q4 '26"],
                        ["Q2 '25", "Q4 '25", "Q2 '26"])
    assert "status" in cft._cash_coverage(mixed, growth, _kf())
    # a half-year and three quarters have consecutive labels but are fifteen months of cash
    flows = {**growth, "free_cash_flow_quarterly": _pts(
        [(p, 2.5e9) for p in ("Q2 '26", "Q3 '26", "Q4 '26", "Q1 '27")])}
    mixed = _half_payer(["Q2 '25", "Q4 '25", "Q2 '26", "Q3 '26", "Q4 '26", "Q1 '27"],
                        ["Q2 '25", "Q4 '25", "Q2 '26"])
    assert "status" in cft._cash_coverage(mixed, flows, _kf())


def test_two_quarters_of_a_quarterly_payer_are_never_its_fiscal_year():
    """Q1 and Q3 2026 are missing: 6.0B of dividends are on file, not the year's 12.0B."""
    labels = ["Q1 '25", "Q2 '25", "Q3 '25", "Q4 '25", "Q2 '26", "Q4 '26"]
    growth = {"free_cash_flow_annual": _pts([("2025", 16e9), ("2026", 16e9)])}
    rows = cft._cash_coverage(_half_payer(labels, []), growth, _kf())["by_period"]
    assert len(rows) == 1 and rows[0].startswith("FY2025: dividends paid 12.00B")


# ── A suspended payer keeps its dividend card: zero is not missing ───────────────

ZEROS = [(p, 0.0, 4300) for p, _d, _s in KO]


@pytest.mark.parametrize("row", ["None", "—", None])
def test_a_suspended_dividend_is_not_called_missing_data(row):
    soc = _soc(ZEROS)
    soc["dividend_info"] = {"dividend_per_share": 0.0}
    kf = _kf(rows={"Dividends": row} if row else {})
    assert cft._cash_coverage(soc, KO_FCF, kf) is None
    assert cft._cash_coverage(soc, None, kf) is None


@pytest.mark.parametrize("dps,quarters,row", [
    (0.0, ZEROS[:-1] + [("Q3 '26", 0.0, 4300, False)], None),      # a quarter nobody reported
    (0.0, ZEROS[:3], None),                                        # too little history
    (None, ZEROS, None), (1.2, ZEROS, None),                       # the year says unknown, or paid
    (0.0, ZEROS, "0.50 (1.10%)"),                                  # paying again today
])
def test_an_unknown_dividend_still_says_not_computed(dps, quarters, row):
    soc = _soc(quarters)
    soc["dividend_info"] = {"dividend_per_share": dps}
    out = cft._cash_coverage(soc, KO_FCF, _kf(rows={"Dividends": row} if row else {}))
    assert out["status"].startswith("not computed")


def test_a_dividend_just_suspended_keeps_the_year_it_did_pay():
    rows = cft._cash_coverage(_soc(KO), KO_FCF, _kf(rows={"Dividends": "None"}))["by_period"]
    assert any(r.startswith("FY2025: dividends paid 8.78B") for r in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("growth_fails", [False, True])
async def test_the_dividends_section_carries_the_coverage(monkeypatch, growth_fails):
    async def give(value):
        if isinstance(value, Exception):
            raise value
        return value

    sources = {"key_facts": _kf(), "dividends": _soc(KO), "splits": {"rows": [], "unclassified": []},
               "growth": RuntimeError("boom") if growth_fails else KO_FCF}
    for name, value in sources.items():
        monkeypatch.setattr(cft, f"_load_{name}", lambda _s, v=value: give(v))
    out = await cft.fetch_company_financials("KO", "dividends")
    cover = out["dividends"]["cash_coverage"]
    if growth_fails:
        assert "did not load" in cover["status"] and "upstream" not in out
        assert out["dividends"]["dividend_yield_ttm"] == "2.80%"
    else:
        assert any("EXCEEDED" in r for r in cover["by_period"])


# ── CFT-4: the year about to be reported ─────────────────────────────────────────

def _est(day, forward):
    return {"date": day, "is_forward": forward, "revenue": {"avg": 50e9, "low": 49e9, "high": 51e9}}


def test_the_closed_but_unreported_year_keeps_its_estimate(monkeypatch):
    monkeypatch.setattr(cft, "_today_et", lambda: date(2027, 1, 15))
    payload = {"periods": [_est("2025-12-28", False), _est("2026-12-31", False),
                           _est("2027-12-31", True)]}
    rows = cft._estimates_block(payload, _kf())["periods"]
    assert len(rows) == 2                        # FY2025 is already reported, days off or not
    assert rows[0].startswith("FY2026 (period ending 2026-12-31, year ended, results not in")
    assert rows[1].startswith("FY2027 (period ending 2027-12-31): ")
    # no anchor: the old, forward-only behaviour
    assert len(cft._estimates_block(payload, _kf(balance_sheet=None))["periods"]) == 1


def test_a_company_that_stopped_reporting_has_no_year_about_to_be_reported():
    kf = _kf(balance_sheet={"period_end": "2022-12-31", "fiscal_year": "2022"})
    assert cft._estimates_block({"periods": [_est("2023-12-31", False)]}, kf) is None


# ── CFT-8: figures under ten cents ───────────────────────────────────────────────

@pytest.mark.parametrize("value,text", [
    (0.004, "0.004"), (-0.004, "-0.004"), (0.014, "0.014"), (0.05, "0.05"), (0.0996, "0.0996"),
    (0.10, "0.10"), (-1.234, "-1.23"), (0.0, "0.00"), (-0.00001, "0.00"), (0.09999, "0.10"),
    (float("nan"), None), (None, None), (True, None),
])
def test_per_share_figures(value, text):
    assert cft._per_share(value) == text


# ── CFT-5 / CFT-6: the ownership tool ────────────────────────────────────────────

class _Holders:
    def __init__(self):
        self.asked = []

    async def get_holders_with_status(self, sym):
        self.asked.append(sym)
        raise type("FMPRateLimitException", (Exception,), {})("FMP rate limit exceeded")


@pytest.fixture
def holders(monkeypatch):
    import app.services.holders_service as hs

    fake = _Holders()
    monkeypatch.setattr(hs, "get_holders_service", lambda: fake)

    async def short(_sym):
        return None

    monkeypatch.setattr(cot, "_load_short_interest", short)
    return fake


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker", ["VOD.L", "SHOP.TO", "MC.PA", "BMW.DE", "7203.T"])
async def test_a_foreign_listing_is_refused_never_made_a_us_share_class(holders, ticker):
    out = await cot.fetch_ownership(ticker)
    assert out["error"].startswith("not a US-listed stock symbol") and out["ticker"] == ticker
    assert holders.asked == []


@pytest.mark.asyncio
async def test_an_ownership_outage_never_names_a_vendor_or_a_class(holders):
    out = await cot.fetch_ownership(" brk.b ")
    assert holders.asked == ["BRK-B"]
    assert out["upstream"] is True and out["error"] == "ownership filings could not be loaded"
    assert "FMP" not in json.dumps(out) and "Exception" not in json.dumps(out)


# ── CFT-7: peers of a dotted share class ─────────────────────────────────────────

def _peer_feed(monkeypatch, peers):
    import app.integrations.fmp as fmp

    asked = []

    async def collection(sym):
        asked.append(("collection", sym))
        return []

    async def get_stock_peers(sym):
        asked.append(("list", sym))
        return peers.get(sym, [])

    monkeypatch.setattr(cpt, "_collection_peers", collection)
    monkeypatch.setattr(fmp, "get_fmp_client", lambda: NS(get_stock_peers=get_stock_peers))
    return asked


@pytest.mark.asyncio
async def test_a_dotted_share_class_retries_its_peers_in_the_dash_form(monkeypatch):
    asked = _peer_feed(monkeypatch, {"BRK-B": ["BRK-B", "PGR", "CB"]})
    assert await cpt._peers("BRK.B") == {"peers": [{"symbol": "PGR"}, {"symbol": "CB"}]}
    assert [a for a in asked if a[0] == "list"] == [("list", "BRK.B"), ("list", "BRK-B")]
    n = len(asked)
    assert (await cpt._peers("BRK.B"))["peers"] and len(asked) == n      # kept under the asked symbol


@pytest.mark.asyncio
@pytest.mark.parametrize("sym", ["VOD.L", "AAPL"])
async def test_no_invented_dash_symbol_is_looked_up(monkeypatch, sym):
    asked = _peer_feed(monkeypatch, {})
    assert "peers_note" in await cpt._peers(sym)
    assert {s for _k, s in asked} == {sym}
