"""2026-12-22 — a company that changed its reporting currency: growth, per-share dividends, chat
and the report's research tool.

Owner, answering "Fix the same two-currency gap in growth, per-share dividends and chat here?":
"Fix all three here". The rules are the Signal of Confidence ones (test_soc_currency_mixed_2026_12_22):
statement amounts are LABELLED, never converted, and "two currencies" is told apart from "no
code" (which keeps today's wording and "$").

1. Growth: `reporting_currency` was None for "mixed" and "no code" alike, so the Financials tab
   showed no caption and the report's growth sheet captioned the Revenue Engine's ONE code over
   bars in another. Now `currency_mixed` says so and the app captions "Figures in two currencies".
2. Per-share dividends: each year names its own code (the app's headline was "$" for TSM-like
   filers), and dividend growth is measured within the newest currency (TWD over USD a share was
   reported as growth).
3. Chat: the growth blocks never name one code for two; the dividends block labels each year; the
   free-cash-flow coverage is never a total across the change.
4. The report's research tool (same gap): two-currency quarters and per-share years say so.
"""
from __future__ import annotations

import random
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, List, Tuple

import pytest

from app.schemas.growth import GrowthDataPointSchema, GrowthResponse
from app.schemas.signal_of_confidence import AnnualDividendSchema, DividendInfoSchema
from app.services import chat_financials_tool as cft
from app.services import growth_service as gmod
from app.services import signal_of_confidence_service as sosmod
from app.services.agents import fmp_tools
from app.services.agents import ticker_report_data_collector as tcoll
from app.services.agents.chat_tools import normalize_period
from app.services.signal_of_confidence_service import SignalOfConfidenceService as SoC

from tests import test_ai_datatools_2026_12_20 as tad
from tests import test_growth_deepcheck_backend as gd
from tests import test_report_statement_currency_2026_12_20 as rsc
from tests import test_research_agent as tra
from tests import test_soc_deepcheck as socd
from tests.test_ios_financials_profitsoc_2026_12_21 import _IOS, _block, _norm, _strip_swift_comments


# ═════════════════════════════════════════════════════════════════════════════════════════════
# 1. Growth — `currency_mixed`
# ═════════════════════════════════════════════════════════════════════════════════════════════

def _inc(fy: int, cur, revenue=100.0):
    return {"date": f"{fy}-12-31", "fiscalYear": str(fy), "period": "FY", "revenue": revenue,
            "reportedCurrency": cur}


def _cfr(fy: int, cur, fcf=5.0):
    # fcf None: a row with no cash-flow figure at all (nothing charted, so no vote).
    return {"date": f"{fy}-12-31", "fiscalYear": str(fy), "period": "FY", "freeCashFlow": fcf,
            "operatingCashFlow": None if fcf is None else fcf + 3.0,
            "capitalExpenditure": None if fcf is None else -3.0, "reportedCurrency": cur}


@pytest.mark.parametrize("income, cashflow, mixed, code", [
    ([_inc(2025, "TWD"), _inc(2024, "USD")], [], True, None),            # the change
    ([_inc(2025, "TWD"), _inc(2024, "TWD")], [], False, "TWD"),
    ([_inc(2025, " twd "), _inc(2024, "TWD")], [], False, "TWD"),        # one code, spelled twice
    ([_inc(2025, "TWD"), _inc(2024, None)], [], False, "TWD"),           # no code adds none
    ([_inc(2025, None), _inc(2024, "N/A")], [], False, None),            # "no code" is not mixed
    ([], [], False, None),
    ([_inc(2025, "TWD")], [_cfr(2024, "USD")], True, None),              # the FCF rows vote too
    ([_inc(2025, "TWD"), _inc(2024, "USD", revenue=None)], [], False, "TWD"),  # nothing charted
    ([_inc(2025, "TWD")], [_cfr(2024, "USD", fcf=None)], False, "TWD"),
])
def test_two_currencies_are_told_apart_from_no_code(income, cashflow, mixed, code):
    assert gmod._currency_mixed(income, cashflow) is mixed
    assert gmod._reporting_currency("X", income, cashflow) == code


def test_mixed_is_exactly_no_one_code_while_some_row_states_one():
    rng = random.Random(20261222)
    for _ in range(400):
        income = [_inc(2015 + i, rng.choice(["USD", "TWD", "EUR", None, " usd ", "N/A"]),
                       revenue=rng.choice([100.0, None]))
                  for i in range(rng.randint(0, 6))]
        cashflow = [_cfr(2015 + i, rng.choice(["USD", "TWD", None]), fcf=rng.choice([5.0, None]))
                    for i in range(rng.randint(0, 4))]
        codes = gmod._charted_currencies(income, cashflow)
        assert gmod._currency_mixed(income, cashflow) is (len(codes) > 1)
        if gmod._currency_mixed(income, cashflow):
            assert gmod._reporting_currency("X", income, cashflow) is None


def _coded(rows, codes):
    return [{**r, "reportedCurrency": c} for r, c in zip(rows, codes)]


@pytest.mark.asyncio
@pytest.mark.parametrize("codes, mixed, code", [
    (["USD", "TWD", "TWD"], True, None),
    (["USD", "USD", "USD"], False, "USD"),
    ([None, None, None], False, None),
])
async def test_the_growth_build_carries_the_flag(monkeypatch, codes, mixed, code):
    fmp = gd._FakeFMP(annual=_coded(gd._ANNUAL, codes))
    svc = gd._service(monkeypatch, fmp, gd._yoy_metrics_lookup())
    response, _degraded = await svc._build_growth("TEST")
    assert response.currency_mixed is mixed
    assert response.reporting_currency == code


def test_the_field_is_optional_and_an_older_payload_reads_as_before():
    body = gd._plain([]).model_dump()
    assert body["currency_mixed"] is None
    old = {k: v for k, v in body.items() if k != "currency_mixed"}
    assert GrowthResponse.model_validate(old).currency_mixed is None
    assert GrowthResponse.model_validate({**old, "currency_mixed": True}).currency_mixed is True


def test_a_v10_growth_row_is_rebuilt_and_a_v11_row_keeps_the_flag():
    assert gmod._GROWTH_PAYLOAD_VERSION == 11
    svc = gmod.GrowthService.__new__(gmod.GrowthService)
    body = gd._plain([]).model_dump()
    svc.supabase = gd._FakeTable([gd._row({**body, "currency_mixed": True, "payload_version": 10})])
    assert svc._check_supabase_cache("TEST") is None, "a v10 row cannot tell mixed from no code"
    svc.supabase = gd._FakeTable([gd._row({**body, "currency_mixed": True, "payload_version": 11})])
    hit = svc._check_supabase_cache("TEST")
    assert isinstance(hit, GrowthResponse) and hit.currency_mixed is True


@pytest.mark.parametrize("blocking", [[], ["quarterly_income"], ["profile"]])
def test_the_reports_narrowed_growth_chart_keeps_the_flag(blocking):
    resp = GrowthResponse(
        symbol="TSM", eps_annual=[], eps_quarterly=[], revenue_quarterly=[], currency_mixed=True,
        revenue_annual=[GrowthDataPointSchema(period="2025", value=1.0, yoy_change_percent=None)])
    narrowed = tcoll._narrow_growth_chart(resp, blocking)
    assert narrowed is not None and narrowed.currency_mixed is True


# ═════════════════════════════════════════════════════════════════════════════════════════════
# 2. Per-share dividends — each year in its own code; growth within the newest currency
# ═════════════════════════════════════════════════════════════════════════════════════════════

def _ratio(fy, dps, cur, date=None):
    return {"date": date or f"{fy}-12-31", "fiscalYear": str(fy), "period": "FY",
            "dividendPerShare": dps, "reportedCurrency": cur}


_TSM_LIKE = [_ratio(2021, 0.50, "USD"), _ratio(2022, 0.55, "USD"), _ratio(2023, 0.60, "USD"),
             _ratio(2024, 16.0, "TWD"), _ratio(2025, 18.0, "TWD")]


def test_each_year_names_the_code_of_its_own_row():
    series = SoC._build_annual_dividends(_TSM_LIKE)
    assert [(a.year, a.per_share, a.currency) for a in series] == [
        ("2021", 0.5, "USD"), ("2022", 0.55, "USD"), ("2023", 0.6, "USD"),
        ("2024", 16.0, "TWD"), ("2025", 18.0, "TWD")]


@pytest.mark.parametrize("raw, code", [(" twd ", "TWD"), ("usd", "USD"), ("N/A", None), (None, None),
                                       ("", None), (5, None)])
def test_a_years_code_is_normalised_or_none(raw, code):
    (only,) = SoC._build_annual_dividends([_ratio(2025, 1.0, raw)])
    assert only.currency == code


def test_a_years_code_comes_from_the_row_its_amount_came_from():
    later = _ratio(2025, 18.0, "TWD", date="2025-12-31")
    earlier = _ratio(2025, 0.6, "USD", date="2025-06-30")
    for rows in ([later, earlier], [earlier, later]):
        (only,) = SoC._build_annual_dividends(rows)
        assert (only.per_share, only.currency) == (18.0, "TWD")
    # Same date, two rows: the first one seen keeps the year (as it always has), code included.
    twd, usd = _ratio(2025, 18.0, "TWD"), _ratio(2025, 0.6, "USD")
    for rows, expected in (([twd, usd], (18.0, "TWD")), ([usd, twd], (0.6, "USD"))):
        (only,) = SoC._build_annual_dividends(rows)
        assert (only.per_share, only.currency) == expected
    # A later row whose amount is unusable is not the year's row, and lends it no code.
    for unusable in (None, -1.0):
        rows = [_ratio(2025, unusable, "USD", date="2025-12-31"),
                _ratio(2025, 18.0, "TWD", date="2025-06-30")]
        (only,) = SoC._build_annual_dividends(rows)
        assert (only.per_share, only.currency) == (18.0, "TWD")


def test_the_leading_unpaid_years_drop_with_their_codes():
    rows = [_ratio(2019, 0.0, "USD"), _ratio(2020, 0.0, "USD"), _ratio(2021, 0.5, "USD"),
            _ratio(2022, 16.0, "TWD")]
    series = SoC._build_annual_dividends(rows)
    assert [(a.year, a.currency) for a in series] == [("2021", "USD"), ("2022", "TWD")]


def _old_map(rows):
    """`_annual_dividend_map` as it was before 2026-12-22 (verbatim), to prove the split into
    `_annual_dividend_rows` chose the same amounts."""
    by_year, dated = {}, {}
    if not isinstance(rows, list):
        return by_year
    for row in rows:
        if not isinstance(row, dict):
            continue
        date = str(row.get("date") or "")[:10]
        year = sosmod.annual_fiscal_year(row)
        if len(year) != 4 or not year.isdigit():
            continue
        value = sosmod._safe_float(row, "dividendPerShare")
        if value is None or value < 0:
            continue
        if year in by_year and date <= dated[year]:
            continue
        by_year[year] = value
        dated[year] = date
    return by_year


def test_the_annual_amounts_are_chosen_exactly_as_before():
    rng = random.Random(1222)
    assert SoC._annual_dividend_map(None) == _old_map(None) == {}
    for _ in range(600):
        rows: list = []
        for _r in range(rng.randint(0, 9)):
            if rng.random() < 0.08:
                rows.append(rng.choice([None, "row", 3]))
                continue
            row = {"date": rng.choice(["2024-12-31", "2024-06-30", "2025-12-31", "", None]),
                   "period": "FY",
                   "fiscalYear": rng.choice(["2024", "2025", "2023", "", "20x4", None]),
                   "dividendPerShare": rng.choice([None, -0.5, 0, 0.0, 0.25, 1.5, "1.10", "abc"]),
                   "reportedCurrency": rng.choice(["USD", "TWD", None, " twd "])}
            rows.append({k: v for k, v in row.items() if v is not None or rng.random() < 0.5})
        assert SoC._annual_dividend_map(rows) == _old_map(rows), rows
        series = SoC._build_annual_dividends(rows)
        old = _old_map(rows)
        assert all(round(old[a.year], 4) == a.per_share for a in series)


def _series(*years) -> List[AnnualDividendSchema]:
    return [AnnualDividendSchema(year=y, per_share=v, currency=c) for y, v, c in years]


@pytest.mark.parametrize("years, partial, expected", [
    # TWD a share over USD a share is not growth: the newest currency's years only.
    ([("2021", 0.5, "USD"), ("2022", 0.55, "USD"), ("2023", 0.6, "USD"), ("2024", 16.0, "TWD"),
      ("2025", 18.0, "TWD")], False, (12.5, 1)),
    ([("2021", 0.5, "USD"), ("2022", 0.55, "USD"), ("2023", 0.6, "USD"), ("2024", 16.0, "TWD"),
      ("2025", 18.0, "TWD")], True, (12.5, 1)),
    # One year since the change: undefined, like any one-year series.
    ([("2023", 0.5, "USD"), ("2024", 16.0, "TWD")], False, (None, None)),
    # A cut to nothing is -100% in any currency.
    ([("2021", 0.5, "USD"), ("2022", 0.55, "USD"), ("2023", 0.0, "TWD")], False, (-100.0, 2)),
    # The newest year names no currency: it could be either, so no rate.
    ([("2022", 0.5, "USD"), ("2023", 16.0, "TWD"), ("2024", 17.0, "TWD"), ("2025", 18.0, None)],
     False, (None, None)),
    # A year naming none ends the run; so does a switch back.
    ([("2021", 0.5, "USD"), ("2022", 15.0, "TWD"), ("2023", 16.0, None), ("2024", 17.0, "TWD"),
      ("2025", 18.0, "TWD")], False, (5.9, 1)),
    ([("2021", 10.0, "TWD"), ("2022", 0.4, "USD"), ("2023", 12.0, "TWD"), ("2024", 13.0, "TWD")],
     False, (8.3, 1)),
])
def test_dividend_growth_is_never_measured_across_a_change(years, partial, expected):
    assert SoC._dividend_growth(_series(*years), partial) == expected


def _old_growth(series, first_year_partial=False):
    """`_dividend_growth` as it was before 2026-12-22 (verbatim)."""
    if first_year_partial:
        series = series[1:]
    if len(series) < 2:
        return None, None
    first, last = series[0].per_share, series[-1].per_share
    if first <= 0:
        return None, None
    years = int(series[-1].year) - int(series[0].year)
    if years <= 0:
        return None, None
    return round((last / first - 1.0) * 100.0, 1), years


def test_a_series_in_one_currency_or_none_grows_exactly_as_before():
    rng = random.Random(2212)
    for _ in range(500):
        n = rng.randint(0, 7)
        start = rng.randint(2010, 2018)
        code = rng.choice(["USD", "TWD"])
        years = [(str(start + i), rng.choice([0.0, 0.1, 0.5, 1.0, 2.0]),
                  rng.choice([None, code])) for i in range(n)]
        series = _series(*years)
        partial = rng.random() < 0.3
        assert SoC._dividend_growth(series, partial) == _old_growth(series, partial), years


def test_an_older_series_with_no_currency_attribute_still_grows():
    rows = [SimpleNamespace(year="2024", per_share=1.0), SimpleNamespace(year="2025", per_share=1.1)]
    assert SoC._dividend_growth(rows) == (10.0, 1)


@pytest.mark.asyncio
async def test_the_build_labels_each_year_and_measures_growth_in_the_newest_currency():
    resp, _, _ = await socd._wire(rsc._AdrFMP(rsc._GOOD_KM, ratios=_TSM_LIKE)) \
        ._build_signal_of_confidence("TSM")
    info = resp.dividend_info
    assert info.per_share_currency is None, "two codes: the block names none"
    assert (info.dividend_per_share, info.dividend_per_share_year) == (18.0, "2025")
    assert [(a.year, a.currency) for a in info.annual_dividends][-2:] == [("2024", "TWD"),
                                                                          ("2025", "TWD")]
    assert (info.dividend_growth_pct, info.dividend_growth_years) == (12.5, 1)


def test_the_year_code_is_optional_on_the_wire():
    assert AnnualDividendSchema(year="2025", per_share=1.0).model_dump()["currency"] is None
    assert AnnualDividendSchema.model_validate({"year": "2025", "per_share": 1.0}).currency is None
    info = DividendInfoSchema.model_validate(
        {"annual_dividends": [{"year": "2025", "per_share": 1.0, "currency": "TWD"}]})
    assert info.annual_dividends[0].currency == "TWD"


# ═════════════════════════════════════════════════════════════════════════════════════════════
# 3. Chat
# ═════════════════════════════════════════════════════════════════════════════════════════════

def _chat_growth(**over):
    data = dict(
        symbol="TSM",
        revenue_annual=[GrowthDataPointSchema(period="2024", value=90.0e9),
                        GrowthDataPointSchema(period="2025", value=3.0e12)],
        revenue_quarterly=[GrowthDataPointSchema(period="Q4'25", value=0.9e12)],
        eps_annual=[GrowthDataPointSchema(period="2025", value=40.0)],
        eps_quarterly=[],
    )
    data.update(over)
    return GrowthResponse(**data)


@pytest.mark.parametrize("flag, label", [(True, cft._MIXED_CURRENCY_LABEL), (False, "TWD"), (None, "TWD")])
def test_the_growth_block_never_names_one_code_for_two(flag, label):
    kf = tad._kf(statement_currency="TWD")
    assert cft._growth_block(_chat_growth(currency_mixed=flag), kf, 2, 1)["currency"] == label
    period, _note = normalize_period("FY2025")
    assert cft._growth_period_block(_chat_growth(currency_mixed=flag), kf, period)["currency"] == label
    # A plain dict (as a frozen or cached source arrives) reads the same.
    as_dict = _chat_growth(currency_mixed=flag).model_dump()
    assert cft._growth_block(as_dict, kf, 2, 1)["currency"] == label


def test_the_mixed_label_says_two_currencies_and_forbids_a_total():
    text = cft._MIXED_CURRENCY_LABEL
    assert text.startswith("two currencies")
    assert "never name one currency" in text and "never compare or add" in text


def _div_soc(years, *, dps=None, dps_year=None):
    return {"data_points": [], "summary": {"dividend_yield": 0.0},
            "dividend_info": {"annual_dividends": [{"year": y, "per_share": v, "currency": c}
                                                   for y, v, c in years],
                              "dividend_per_share": dps, "dividend_per_share_year": dps_year}}


def test_the_dividends_block_labels_each_year_when_the_years_hold_two_codes():
    soc = _div_soc([("2022", 0.55, "USD"), ("2023", 0.6, None), ("2024", 0.0, "TWD"),
                    ("2025", 18.0, "TWD")], dps=18.0, dps_year="2025")
    block = cft._dividends_block(soc, tad._kf(statement_currency="TWD"))
    assert block["latest_fiscal_year_dividend_per_share"] == "FY2025: 18.0000 TWD"
    assert block["per_share_by_year"] == [
        "FY2025: 18.0000 TWD", "FY2024: 0.0000 TWD (none paid)",
        "FY2023: 0.6000 (currency not stated)", "FY2022: 0.5500 USD"]
    assert block["per_share_currency"] == cft._PER_SHARE_MIXED_NOTE


def test_a_headline_year_with_no_code_says_so():
    soc = _div_soc([("2024", 0.6, "USD"), ("2025", 18.0, None), ("2023", 16.0, "TWD")],
                   dps=18.0, dps_year="2025")
    block = cft._dividends_block(soc, tad._kf())
    assert block["latest_fiscal_year_dividend_per_share"] == "FY2025: 18.0000 (currency not stated)"


@pytest.mark.parametrize("years", [
    [("2024", 0.98, "USD"), ("2025", 1.02, "USD")],
    [("2024", 0.98, None), ("2025", 1.02, None)],
    [("2024", 0.98, "USD"), ("2025", 1.02, None)],
    [("2024", 0.98, "USD"), ("2025", 1.02, "garbage")],
])
def test_one_code_or_none_reads_exactly_as_before(years):
    block = cft._dividends_block(_div_soc(years, dps=1.02, dps_year="2025"), tad._kf())
    assert block["latest_fiscal_year_dividend_per_share"] == "FY2025: 1.0200"
    assert block["per_share_by_year"] == ["FY2025: 1.0200", "FY2024: 0.9800"]
    assert "per_share_currency" not in block


_KO_FIRST_ROW = ("the four quarters Q4 FY2025 to Q3 FY2026: dividends paid 11.03B, free cash flow "
                 "12.50B - dividends were 88.2% of free cash flow")


def _coverage(soc_over=None, growth_over=None):
    return cft._cash_coverage({**tad._soc(tad.KO), **(soc_over or {})},
                              {**tad.KO_FCF, **(growth_over or {})}, tad._kf())


@pytest.mark.parametrize("soc_over, growth_over, reason", [
    ({"currency_mixed": True}, {}, cft._COVERAGE_MIXED_REASON),
    ({"currency_mixed": True, "reporting_currency": "USD"}, {"reporting_currency": "USD"},
     cft._COVERAGE_MIXED_REASON),
    ({}, {"currency_mixed": True}, cft._COVERAGE_MIXED_REASON),
    ({"reporting_currency": ""}, {"currency_mixed": True}, cft._COVERAGE_MIXED_REASON),
    ({"reporting_currency": "TWD"}, {"reporting_currency": "USD"},
     cft._COVERAGE_CURRENCIES_DIFFER_REASON),
])
def test_coverage_is_never_a_total_across_two_currencies(soc_over, growth_over, reason):
    out = _coverage(soc_over, growth_over)
    assert out == {"status": cft._CASH_COVERAGE_NOT_COMPUTED.format(reason=reason)}
    assert "by_period" not in out


@pytest.mark.parametrize("soc_over, growth_over", [
    ({}, {}),                                                             # today's payloads
    ({"currency_mixed": False}, {"currency_mixed": False}),
    ({"reporting_currency": "USD"}, {"reporting_currency": "USD"}),
    ({"reporting_currency": "USD"}, {"reporting_currency": None}),        # growth names none
    ({"reporting_currency": None}, {"reporting_currency": "USD"}),
    # Growth's older years were in another currency, but the dividends name one: their quarters,
    # and the free cash flow of the same quarters, sit after the change.
    ({"reporting_currency": "TWD"}, {"currency_mixed": True}),
])
def test_coverage_in_one_currency_is_computed_as_before(soc_over, growth_over):
    assert _coverage(soc_over, growth_over)["by_period"][0] == _KO_FIRST_ROW


def test_coverage_reads_the_flags_off_the_real_models_too():
    soc = tra._KO_SOC.model_copy(update={"currency_mixed": True})
    growth = _chat_growth(free_cash_flow_annual=[GrowthDataPointSchema(period="2025", value=9e9)])
    assert cft._cash_coverage(soc, growth, tad._kf()) == {
        "status": cft._CASH_COVERAGE_NOT_COMPUTED.format(reason=cft._COVERAGE_MIXED_REASON)}
    growth_mixed = growth.model_copy(update={"currency_mixed": True})
    assert cft._cash_coverage(tra._KO_SOC, growth_mixed, tad._kf()) == {
        "status": cft._CASH_COVERAGE_NOT_COMPUTED.format(reason=cft._COVERAGE_MIXED_REASON)}


# ═════════════════════════════════════════════════════════════════════════════════════════════
# 4. The report's research tool (`shareholder_returns_block`)
# ═════════════════════════════════════════════════════════════════════════════════════════════

def _ko(years=None, **update):
    soc = tra._KO_SOC
    if years is not None:
        info = soc.dividend_info.model_copy(update={"annual_dividends": _series(*years)})
        update = {**update, "dividend_info": info}
    return soc.model_copy(update=update)


@pytest.mark.parametrize("currency", ["TWD", "USD", None])
def test_two_currency_quarters_are_never_given_one_code(currency):
    block = fmp_tools.shareholder_returns_block(_ko(currency_mixed=True), currency)
    assert block["amounts_in"] == fmp_tools._RETURNS_TWO_CURRENCIES
    assert block["quarters"][-1]["dividends_paid"] == 2196.0, "the amounts themselves stay"


@pytest.mark.parametrize("flag", [False, None])
def test_one_currency_quarters_read_as_before(flag):
    assert fmp_tools.shareholder_returns_block(_ko(currency_mixed=flag), "TWD")["amounts_in"] == \
        "TWD millions"


def test_two_currency_per_share_years_each_name_their_own():
    block = fmp_tools.shareholder_returns_block(
        _ko([("2023", 0.6, "USD"), ("2024", 16.0, "TWD"), ("2025", 18.0, None)]), None)
    assert block["annual_dividends_per_share"] == [
        {"fiscal_year": "2023", "per_share": 0.6, "currency": "USD"},
        {"fiscal_year": "2024", "per_share": 16.0, "currency": "TWD"},
        {"fiscal_year": "2025", "per_share": 18.0, "currency": "not stated"}]
    assert block["per_share_note"] == fmp_tools._RETURNS_PER_SHARE_MIXED_NOTE


@pytest.mark.parametrize("years", [
    [("2024", 1.94, "USD"), ("2025", 2.0402, "USD")],
    [("2024", 1.94, None), ("2025", 2.0402, None)],
    [("2024", 1.94, "USD"), ("2025", 2.0402, None)],
])
def test_one_currency_per_share_years_read_exactly_as_before(years):
    block = fmp_tools.shareholder_returns_block(_ko(years), "USD")
    assert block["annual_dividends_per_share"] == [{"fiscal_year": "2024", "per_share": 1.94},
                                                   {"fiscal_year": "2025", "per_share": 2.0402}]
    assert "per_share_note" not in block


def test_an_older_build_without_the_new_fields_reads_as_before():
    info = SimpleNamespace(status="Fair", annual_dividends=[SimpleNamespace(year="2025", per_share=2.0)])
    soc = tra._KO_SOC.model_copy(update={"dividend_info": info})
    block = fmp_tools.shareholder_returns_block(soc, "USD")
    assert block["available"] is True and block["amounts_in"] == "USD millions"
    assert block["annual_dividends_per_share"] == [{"fiscal_year": "2025", "per_share": 2.0}]


# ═════════════════════════════════════════════════════════════════════════════════════════════
# 5. iOS — source guards (comments stripped, brace-bound, each run against mutated copies)
# ═════════════════════════════════════════════════════════════════════════════════════════════

_REPO_SWIFT = _IOS / "Core" / "Repositories" / "StockRepository.swift"
_GROWTH_MODELS = _IOS / "Models" / "GrowthModels.swift"
_MIXED_CAPTION = "Figures in two currencies, as reported, not converted"

Mutation = Tuple[str, str]


def _src(path: Path) -> str:
    assert path.exists(), f"guard is stale — {path.name} moved"
    return path.read_text(encoding="utf-8")


def _holds(check: Callable[[str], None], src: str) -> bool:
    try:
        check(src)
    except (AssertionError, ValueError):
        return False
    return True


def _guard(check: Callable[[str], None], path: Path, mutations: List[Mutation]) -> None:
    """`check` holds on the real file and FAILS on each mutated copy — it can fail."""
    src = _src(path)
    check(src)
    for old, new in mutations:
        assert src.count(old) == 1, f"mutation anchor {old!r} is not unique in {path.name}"
        assert not _holds(check, src.replace(old, new, 1)), f"guard survived {old!r} -> {new!r}"


def _dto_fields(body: str) -> dict:
    """`{wire key: (swift name, optional?)}` from a DTO body's stored lets + CodingKeys."""
    lets = {m.group(1): m.group(2).rstrip().endswith("?")
            for m in re.finditer(r"\blet\s+(\w+)\s*:\s*([^\n=]+)", body)}
    keys = _block(body, "enum CodingKeys: String, CodingKey {")
    out = {}
    for m in re.finditer(r"case\s+(\w+)(?:\s*=\s*\"([^\"]+)\")?", keys):
        out[m.group(2) or m.group(1)] = (m.group(1), lets.get(m.group(1)))
    return out


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _check_growth_dto(src: str) -> None:
    dto = _block(_strip_swift_comments(src),
                 "struct GrowthResponseDTO: nonisolated Codable, FinancialsCacheable {")
    assert _dto_fields(dto).get("currency_mixed") == ("currencyMixed", True), \
        "currency_mixed must decode as an OPTIONAL Bool (old payloads, device snapshots)"
    mapper = _block(dto, "func toDisplayModel() -> GrowthSectionData {")
    assert "section.currencyMixed = currencyMixed ?? false" in _norm(mapper)


def test_ios_growth_dto_decodes_the_flag_and_maps_it():
    _guard(_check_growth_dto, _REPO_SWIFT, [
        ("    /// before the field lack the key, and read as before.\n    let currencyMixed: Bool?",
         "    /// before the field lack the key, and read as before.\n    let currencyMixed: Bool"),
        ('case peerGroupLevels = "peer_group_levels"\n        case reportingCurrency = '
         '"reporting_currency"\n        case currencyMixed = "currency_mixed"',
         'case peerGroupLevels = "peer_group_levels"\n        case reportingCurrency = '
         '"reporting_currency"\n        case currencyMixed = "currencyMixed"'),
        ("// 2026-12-22: two currencies, said so (the caption names neither).\n"
         "        section.currencyMixed = currencyMixed ?? false",
         "// 2026-12-22: two currencies, said so (the caption names neither).\n"
         "        // section.currencyMixed = currencyMixed ?? false"),
        ("// 2026-12-22: two currencies, said so (the caption names neither).\n"
         "        section.currencyMixed = currencyMixed ?? false",
         "// 2026-12-22: two currencies, said so (the caption names neither).\n"
         "        section.currencyMixed = false"),
    ])


_CAPTION_SIGNATURE = "func currencyCaption(fallbackCurrency: String? = nil) -> String? {"
_MIXED_FIRST = "if currencyMixed { return Self.mixedCurrencyCaption }"


def _bodies(code: str, signature: str) -> List[str]:
    """Every brace-balanced body of a declaration starting with `signature` (a type can have
    several extensions)."""
    out, start = [], 0
    while (i := code.find(signature, start)) != -1:
        rest = code[i:]
        out.append(_block(rest, signature) if rest.count(signature) == 1
                   else _block(rest[:rest.find(signature, len(signature))], signature))
        start = i + len(signature)
    return out


def _check_growth_caption(src: str) -> None:
    code = _strip_swift_comments(src)
    assert re.search(r"\bvar currencyMixed: Bool = false\b", _block(code, "struct GrowthSectionData {"))
    (home,) = [b for b in _bodies(code, "extension GrowthSectionData {") if _CAPTION_SIGNATURE in b]
    caption = _norm(_block(home, _CAPTION_SIGNATURE))
    assert caption.startswith(_MIXED_FIRST), "mixed must caption before any code or fallback"
    assert caption.count("mixedCurrencyCaption") == 1
    assert code.count("static let mixedCurrencyCaption") == 1
    text = re.search(r'static let mixedCurrencyCaption: String = "([^"\n]*)"', home)
    assert text and text.group(1) == _MIXED_CAPTION


def test_ios_growth_caption_says_two_currencies_before_any_code():
    _guard(_check_growth_caption, _GROWTH_MODELS, [
        (_MIXED_FIRST, ""),
        (_MIXED_FIRST, "// " + _MIXED_FIRST),
        (_MIXED_FIRST, "if currencyMixed && fallbackCurrency == nil { return Self.mixedCurrencyCaption }"),
        ("    var currencyMixed: Bool = false\n", "    var currencyMixed: Bool = true\n"),
        (f'"{_MIXED_CAPTION}"', '"Figures in USD, as reported, not converted"'),
    ])


def _check_annual_dividend_dto(src: str) -> None:
    dto = _block(_strip_swift_comments(src), "struct AnnualDividendDTO: nonisolated Codable {")
    assert _dto_fields(dto) == {"year": ("year", False), "per_share": ("perShare", False),
                                "currency": ("currency", True)}


def test_ios_annual_dividend_dto_decodes_each_years_code_as_optional():
    _guard(_check_annual_dividend_dto, _REPO_SWIFT, [
        ("    let currency: String?\n\n    enum CodingKeys: String, CodingKey {\n        case year\n"
         '        case perShare = "per_share"\n',
         "    let currency: String\n\n    enum CodingKeys: String, CodingKey {\n        case year\n"
         '        case perShare = "per_share"\n'),
        ('        case perShare = "per_share"\n        case currency\n    }',
         '        case perShare = "per_share"\n    }'),
    ])


_ROW_CODE = "AnnualDividend(year: $0.year, perShare: $0.perShare, currency: $0.currency ?? dto.perShareCurrency)"
_HEADLINE_CODE = ("info.perShareCurrency = (dto.annualDividends ?? [])"
                  ".last(where: { $0.year == dto.dividendPerShareYear })?.currency"
                  " ?? dto.perShareCurrency")


def _check_dividend_mapping(src: str) -> None:
    mapper = _squash(_block(_strip_swift_comments(src),
                            "func toDisplayModel() -> SignalOfConfidenceSectionData {"))
    assert _squash(_ROW_CODE) in mapper, "each year must keep its own code"
    assert _squash(_HEADLINE_CODE) in mapper, "the headline must take its own year's code"
    assert "info.perShareCurrency=dto.perShareCurrency" not in mapper


def test_ios_dividend_years_and_headline_keep_their_own_code():
    _guard(_check_dividend_mapping, _REPO_SWIFT, [
        ("currency: $0.currency ?? dto.perShareCurrency)", "currency: dto.perShareCurrency)"),
        (".last(where: { $0.year == dto.dividendPerShareYear })?.currency", ".first?.currency"),
        ("info.perShareCurrency = (dto.annualDividends ?? [])",
         "// info.perShareCurrency = (dto.annualDividends ?? [])"),
        ("info.perShareCurrency = (dto.annualDividends ?? [])",
         "info.perShareCurrency = dto.perShareCurrency\n            _ = (dto.annualDividends ?? [])"),
    ])


def _headline_code_port(years: List[Tuple[str, str]], headline_year, block_code):
    """`toDisplayModel`'s headline rule, mirrored: the newest row of the headline's own year
    names the code; an older payload (no per-year code) keeps the block's."""
    match = [code for year, code in years if year == headline_year]
    return (match[-1] if match else None) or block_code


@pytest.mark.parametrize("years, year, block, expected", [
    ([("2024", "USD"), ("2025", "TWD")], "2025", None, "TWD"),      # mixed: the block names none
    ([("2024", "USD"), ("2025", None)], "2025", None, None),        # "$", as before
    ([("2024", None), ("2025", None)], "2025", "TWD", "TWD"),       # an older backend
    ([("2024", "USD"), ("2025", "TWD")], None, None, None),
])
def test_the_headline_code_rule(years, year, block, expected):
    assert _headline_code_port(years, year, block) == expected
