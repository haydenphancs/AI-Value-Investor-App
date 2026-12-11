"""Cash runway + Altman Z reading in Ask Cay AI's financials tool (2026-12-10, answer first).

The JOBY turn ("What is the % chance it will go bankrupt?") answered "Caydex's data does not
provide…" although the year-end cash and that year's free cash flow were both in the cached
fundamentals bundle. The health section now carries:

- `cash_runway`: one fiscal year's year-end cash ÷ that SAME year's burn (negative FCF / 12),
  with fixed statuses — never 0 and never a figure from another year, another currency or a
  company whose cash flow is not a burn (Financial Services).
- `altman_z_reading` beside an Altman Z-Score row: the card's bands, and that the score is one
  input to a risk assessment, not a probability of failure.
- Both are ADDITIVE evidence on every build (no `CHAT_ANSWER_FIRST_ENABLED` twin), so their texts
  are neutral for every reader — deep dives' rule says never estimate: no "estimate" wording.
- The balance block's fiscal-year label, normalised like the growth rows (Jan 1-7 closers).

The inputs come from `StockOverviewService.get_key_facts` (`annual_free_cash_flow`,
`financial_services`), read from the bundle's cached `cashflow_annual` slice — no new call.
"""

from __future__ import annotations

from datetime import date

import pytest

import app.services.chat_financials_tool as cft
import app.services.stock_overview_service as sos
from app.schemas.stock_overview import SnapshotItemResponse, SnapshotMetricResponse
from app.services.stock_overview_service import StockOverviewService, _annual_free_cash_flow

_END = "2025-12-31"


def _kf(*, cash_sti=1_200e6, cash_eq=900e6, fcf=-480e6, ocf=-300e6, flow_end=_END,
        flow_ccy="USD", sheet_ccy="USD", fin=False, excluded=False, end=_END, fy="2025", **over):
    """`fin` = the sector test (`financial_services`), `excluded` = the growth section's FCF
    gate (`fcf_not_meaningful`, None = no industry to test)."""
    sheet = {"total_debt": 100e6, "period_end": end, "fiscal_year": fy, "reported_currency": sheet_ccy}
    if cash_sti is not None:
        sheet["cash_and_short_term_investments"] = cash_sti
    if cash_eq is not None:
        sheet["cash_and_cash_equivalents"] = cash_eq
    flow = (None if fcf is None else
            {"free_cash_flow": fcf, "operating_cash_flow": ocf, "period_end": flow_end,
             "reported_currency": flow_ccy})
    base = {"balance_sheet": sheet, "annual_free_cash_flow": flow, "financial_services": fin,
            "fcf_not_meaningful": excluded, "statement_currency": "USD", "degraded": []}
    base.update(over)
    return base


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(cft, "_today_et", lambda: date(2026, 12, 10))


# ── the runway block ──────────────────────────────────────────────────────────

def test_a_burning_company_gets_its_runway_with_its_inputs():
    b = cft._cash_runway_block(_kf())
    assert b["status"] == "computed"
    assert b["runway"] == "about 30 months"            # 1,200 / (480 / 12)
    assert b["period"] == "FY2025" and b["period_end"] == _END
    assert b["annual_cash_burn"] == cft._money(480e6)
    assert "cash and short term investments" in b["cash_used"]
    assert b["months_since_period_end"] == 11
    assert "not a forecast" in b["basis"] and "same fiscal year" in b["basis"]
    # The basis names the figure divided (fix round 2, 2026-12-10).
    assert b["basis"] == cft._RUNWAY_BASIS
    assert b["basis"].startswith("Fiscal-year-end cash and short-term investments divided by")
    assert "A historical measure from the last annual statement, not a forecast" in b["basis"]


def test_cash_equivalents_stand_in_only_when_short_term_investments_are_missing():
    b = cft._cash_runway_block(_kf(cash_sti=None))
    # 900 / 40 = 22.5: rounded half UP (banker's rounding read "about 22").
    assert b["runway"] == "about 23 months" and "cash and cash equivalents" in b["cash_used"]
    # The basis names the equivalents it divided — never "cash and short-term investments".
    assert b["basis"] == cft._RUNWAY_BASIS_CASH_EQUIVALENTS
    assert b["basis"].startswith("Fiscal-year-end cash and cash equivalents divided by")
    assert "short-term investments" not in b["basis"]


# ── which cash (hardening 2026-12-10): the data uses 0 for a line it does not have ──────

@pytest.mark.parametrize("sti,eq,want,key", [
    # STI 0 is a blank, not "no cash": 500 / (120 / 12) = 50 months, never "less than 1 month".
    (0.0, 500e6, "about 50 months", "cash and cash equivalents"),
    # STI below the equivalents it must include is inconsistent: the larger figure is used.
    (300e6, 500e6, "about 50 months", "cash and cash equivalents"),
    (-5.0, 500e6, "about 50 months", "cash and cash equivalents"),
    (500e6, 500e6, "about 50 months", "cash and short term investments"),
    (600e6, 500e6, "about 60 months", "cash and short term investments"),
    (600e6, 0.0, "about 60 months", "cash and short term investments"),
    (600e6, None, "about 60 months", "cash and short term investments"),
])
def test_the_larger_consistent_cash_figure_is_used(sti, eq, want, key):
    b = cft._cash_runway_block(_kf(cash_sti=sti, cash_eq=eq, fcf=-120e6))
    assert b["status"] == "computed" and b["runway"] == want
    assert b["cash_used"].endswith(f"({key})")
    # The basis and `cash_used` name the SAME figure on both paths.
    named = "cash and short-term investments" if "short term" in key else "cash and cash equivalents"
    assert b["basis"].startswith(f"Fiscal-year-end {named} divided by")


@pytest.mark.parametrize("sti,eq", [(0.0, 0.0), (0.0, None), (None, 0.0), (-5.0, None),
                                    (-5.0, -1.0), (None, None)])
def test_no_positive_cash_figure_is_not_in_the_data_never_zero(sti, eq):
    b = cft._cash_runway_block(_kf(cash_sti=sti, cash_eq=eq))
    assert b["status"] == "not computed: FY2025's cash is not in Caydex's data - never treat it as zero"
    assert "runway" not in b
    assert b["basis"] == cft._RUNWAY_BASIS_NOT_DIVIDED   # no figure divided: figure-neutral


# ── each cash candidate is checked BEFORE the choice (fix round 3, 2026-12-10) ─────────

@pytest.mark.parametrize("sti", [1e19, -1e19, float("nan"), float("inf"), True, False, "1.2B",
                                 None, 0.0])
def test_an_unusable_short_term_investments_figure_never_hides_real_equivalents(sti):
    """{STI 1e19, equivalents 5e8}: STI was chosen (1e19 >= 5e8), `_money` then dropped it and
    the status said the cash was not in the data although 5e8 was. 500 / (480 / 12) = 12.5."""
    b = cft._cash_runway_block(_kf(cash_sti=sti, cash_eq=5e8))
    assert b["status"] == "computed", sti
    assert b["runway"] == "about 13 months"
    assert b["cash_used"] == f"{cft._money(5e8)} (cash and cash equivalents)"
    assert b["basis"] == cft._RUNWAY_BASIS_CASH_EQUIVALENTS
    assert "not in Caydex's data" not in str(b)


@pytest.mark.parametrize("eq", [1e19, float("nan"), True, "500M"])
def test_an_unusable_equivalents_figure_leaves_the_short_term_investments(eq):
    b = cft._cash_runway_block(_kf(cash_sti=6e8, cash_eq=eq, fcf=-120e6))
    assert b["status"] == "computed" and b["runway"] == "about 60 months", eq
    assert b["cash_used"].endswith("(cash and short term investments)")
    assert b["basis"] == cft._RUNWAY_BASIS


def test_runway_cash_checks_each_candidate_first():
    assert cft._runway_cash({"cash_and_short_term_investments": 1e19,
                             "cash_and_cash_equivalents": 5e8}) == ("cash_and_cash_equivalents", 5e8)
    assert cft._runway_cash({"cash_and_short_term_investments": 1e19}) == (None, None)
    assert cft._runway_cash({"cash_and_short_term_investments": 1e19,
                             "cash_and_cash_equivalents": 1e19}) == (None, None)


# ── a block that divides nothing names no cash figure (fix round 3, 2026-12-10) ────────

@pytest.mark.parametrize("kw", [
    {"excluded": True},                                      # financial company (the gate)
    {"fin": None, "excluded": None, "degraded": ["profile"]},  # profile did not load
    {"fin": None, "excluded": None},                         # no sector, no industry
    {"fin": True, "excluded": None},                         # Financial Services, no industry
    {"ocf": 8e9},                                            # capital spending, not a burn
    {"ocf": 0.0},                                            # operating cash flow blank
    {"fcf": None, "degraded": ["annual_cash_flow"]},         # flow did not load
    {"fcf": None},                                           # flow not in the data
    {"fcf": 0.0},
    {"flow_end": "2024-12-31"},
    {"cash_sti": None, "cash_eq": None},                     # no positive cash
    {"cash_sti": 0.0, "cash_eq": 0.0},
    {"cash_sti": 1e19, "cash_eq": None},
    {"cash_sti": None, "cash_eq": 9e8, "fcf": None},         # equivalents present, nothing divided
    {"flow_ccy": "EUR"},                                     # currencies differ
    {"fcf": 250e6},                                          # no burn
])
def test_a_block_that_divides_nothing_has_the_figure_neutral_basis(kw):
    b = cft._cash_runway_block(_kf(**kw))
    assert b["status"] != "computed" and "runway" not in b and "cash_used" not in b
    assert b["basis"] == cft._RUNWAY_BASIS_NOT_DIVIDED
    low = b["basis"].lower()
    assert "short-term investments" not in low and "cash equivalents" not in low
    assert "a historical measure from the last annual statement, not a forecast" in low
    assert "estimat" not in low


def test_the_figure_neutral_basis_is_never_on_a_computed_block():
    for kw, basis in (({}, cft._RUNWAY_BASIS),
                      ({"cash_sti": None}, cft._RUNWAY_BASIS_CASH_EQUIVALENTS)):
        b = cft._cash_runway_block(_kf(**kw))
        assert b["status"] == "computed" and b["basis"] == basis
        assert b["basis"] != cft._RUNWAY_BASIS_NOT_DIVIDED


@pytest.mark.parametrize("cash,fcf,want", [
    (10e6, -480e6, "less than 1 month"),
    (39.9e6, -480e6, "less than 1 month"),
    (100e9, -1e6, "more than 120 months"),
    (40e6, -480e6, "about 1 month"),              # singular, never "about 1 months"
    (59.9e6, -480e6, "about 1 month"),            # 1.4975
    (60e6, -480e6, "about 2 months"),             # 1.5 → 2
    (100e6, -480e6, "about 3 months"),            # 2.5 → 3 (half up; banker's gave 2)
    (180e6, -480e6, "about 5 months"),            # 4.5 → 5 (banker's gave 4)
    (4_800e6, -480e6, "about 120 months"),        # exactly the cap is still a figure
    (4_820e6, -480e6, "more than 120 months"),
])
def test_the_extremes_are_words_never_a_wild_number(cash, fcf, want):
    assert cft._cash_runway_block(_kf(cash_sti=cash, cash_eq=None, fcf=fcf))["runway"] == want


@pytest.mark.parametrize("sheet_ccy, flow_ccy, want", [
    ("EUR", "EUR", "EUR"), ("JPY", None, "JPY"), (None, "TWD", "TWD"), ("USD", "USD", "USD")])
def test_every_runway_amount_carries_its_currency(sheet_ccy, flow_ccy, want):
    """Final review 2026-12-10: a foreign filer's cash and burn are never read as dollars."""
    b = cft._cash_runway_block(_kf(sheet_ccy=sheet_ccy, flow_ccy=flow_ccy))
    assert b["status"] == "computed" and b["currency"] == want
    nb = cft._cash_runway_block(_kf(sheet_ccy=sheet_ccy, flow_ccy=flow_ccy, fcf=250e6))
    assert "free_cash_flow" in nb and nb["currency"] == want


def test_no_burn_is_not_meaningful_never_infinite():
    b = cft._cash_runway_block(_kf(fcf=250e6))
    assert b["status"] == "not meaningful: free cash flow was positive in FY2025, so there was no cash burn"
    assert "runway" not in b and b["free_cash_flow"] == cft._money(250e6)


def test_a_zero_free_cash_flow_is_a_blank_never_no_cash_burn():
    """The data uses 0 for a line it does not have: exactly 0 is "not in Caydex's data"."""
    for zero in (0.0, 0, -0.0):
        b = cft._cash_runway_block(_kf(fcf=zero))
        assert b["status"] == ("not computed: FY2025's free cash flow is not in Caydex's data - "
                               "never treat it as zero"), zero
        assert "runway" not in b and "no cash burn" not in b["status"]


@pytest.mark.parametrize("kw,reason", [
    ({"cash_sti": 1e19, "cash_eq": None}, "FY2025's cash is not in Caydex's data"),
    ({"cash_sti": 1e19, "cash_eq": 1e19}, "FY2025's cash is not in Caydex's data"),
    ({"fcf": -1e19}, "FY2025's free cash flow is not in Caydex's data"),
])
def test_an_implausible_amount_is_no_figure(kw, reason):
    b = cft._cash_runway_block(_kf(**kw))
    assert b["status"] == f"not computed: {reason} - never treat it as zero"
    assert "None" not in str(b)


def test_a_financial_company_is_not_meaningful():
    b = cft._cash_runway_block(_kf(fin=True, excluded=True))
    assert b["status"] == cft._RUNWAY_FINANCIAL
    assert b["status"].startswith("not meaningful for a financial company")
    assert "runway" not in b
    # The gate decides, never the sector alone (fix round 5, 2026-12-10): a Financial Services
    # company the gate keeps (a bitcoin miner, an asset manager) gets its runway …
    assert cft._cash_runway_block(_kf(fin=True, excluded=False))["status"] == "computed"
    # … and a company the gate excludes outside that sector (a mortgage REIT) does not.
    assert cft._cash_runway_block(_kf(fin=False, excluded=True))["status"] == cft._RUNWAY_FINANCIAL


_PROFILE_NOT_LOADED = ("not computed: the company's profile did not load in this build, so it "
                       "cannot be told apart from a bank or insurer (where a runway is not "
                       "meaningful) - never treat it as zero")
_SECTOR_UNKNOWN = ("not computed: the company's sector is not in Caydex's data, so it cannot be "
                   "told apart from a bank or insurer (where a runway is not meaningful) - never "
                   "treat it as zero")


def test_a_failed_profile_is_not_computed_never_a_banks_runway():
    """A bank whose profile did not load (`financial_services` None, "profile" degraded) once got
    a "computed" runway from its deposit-driven cash flow."""
    b = cft._cash_runway_block(_kf(fin=None, excluded=None, degraded=["profile"]))
    assert b["status"] == _PROFILE_NOT_LOADED
    assert "runway" not in b and "cash_used" not in b and "free_cash_flow" not in b
    # A profile that did not load is never "its sector is not in Caydex's data" (fix round 2).
    assert "did not load" in b["status"] and "sector is not in Caydex's data" not in b["status"]


@pytest.mark.parametrize("fin", [None, "yes", 1, 0, "False"])
def test_an_unknown_sector_test_is_not_computed(fin):
    """No industry for the gate to test AND no sector to rule a bank out: never computed."""
    b = cft._cash_runway_block(_kf(fin=fin, excluded=None))
    assert b["status"] == _SECTOR_UNKNOWN
    assert "runway" not in b and "did not load" not in b["status"]
    missing = _kf()
    missing.pop("financial_services")
    missing.pop("fcf_not_meaningful")
    assert cft._cash_runway_block(missing)["status"] == b["status"]
    # A junk gate answer is no answer either.
    for junk in ("yes", 1, 0, "False"):
        assert cft._cash_runway_block(_kf(fin=None, excluded=junk))["status"] == b["status"], junk


# ── the cash-flow statement that did not load (hardening 2026-12-10) ─────────

def test_a_cash_flow_statement_that_did_not_load_is_never_not_in_the_data():
    b = cft._cash_runway_block(_kf(fcf=None, degraded=["annual_cash_flow"]))
    assert b["status"] == ("not computed: the cash-flow statement did not load in this build - "
                           "never treat it as zero")
    assert "not in Caydex's data" not in b["status"] and "runway" not in b
    # The slice loaded but holds no statement for that year-end: an answered absence.
    b = cft._cash_runway_block(_kf(fcf=None, degraded=[]))
    assert b["status"] == ("not computed: FY2025's free cash flow is not in Caydex's data - never "
                           "treat it as zero")
    # An unrelated failed leg changes nothing.
    assert cft._cash_runway_block(_kf(degraded=["quarterly_income"]))["status"] == "computed"


# ── the label-less period reads naturally (hardening 2026-12-10) ─────────────

def test_a_latest_annual_period_reads_as_the_latest_fiscal_year():
    b = cft._cash_runway_block(_kf(fy=None, fcf=None))
    assert b["period"] == "latest annual"
    assert b["status"] == ("not computed: the latest fiscal year's free cash flow is not in "
                           "Caydex's data - never treat it as zero")
    b = cft._cash_runway_block(_kf(fy=None, cash_sti=None, cash_eq=None))
    assert b["status"].startswith("not computed: the latest fiscal year's cash is not")
    b = cft._cash_runway_block(_kf(fy=None, fcf=1e6))
    assert b["status"] == ("not meaningful: free cash flow was positive in the latest fiscal "
                           "year, so there was no cash burn")
    for status in (b["status"], cft._cash_runway_block(_kf(fy=None, fcf=None))["status"]):
        assert "latest annual" not in status


@pytest.mark.parametrize("kw,reason", [
    ({"fcf": None}, "FY2025's free cash flow is not in Caydex's data"),
    ({"flow_end": "2024-12-31"}, "FY2025's free cash flow is not in Caydex's data"),
    ({"cash_sti": None, "cash_eq": None}, "FY2025's cash is not in Caydex's data"),
    ({"cash_sti": -5.0, "cash_eq": None}, "FY2025's cash is not in Caydex's data"),
    ({"flow_ccy": "EUR"}, "the balance sheet and the cash-flow statement are in different currencies"),
])
def test_a_missing_or_mismatched_input_is_not_computed_never_zero(kw, reason):
    b = cft._cash_runway_block(_kf(**kw))
    assert b["status"] == f"not computed: {reason} - never treat it as zero"
    assert "runway" not in b and "0 months" not in str(b)


def test_a_malformed_flow_is_not_computed():
    for flow in ("x", {"free_cash_flow": "lots"}, {"free_cash_flow": True}, {}):
        b = cft._cash_runway_block(_kf(annual_free_cash_flow=flow))
        assert b["status"].startswith("not computed:"), flow


def test_no_sheet_is_none_and_a_degraded_one_did_not_load():
    assert cft._cash_runway_block({"balance_sheet": None, "degraded": []}) is None
    with pytest.raises(cft._Incomplete):
        cft._cash_runway_block({"balance_sheet": None, "degraded": ["balance_sheet"]})


def test_a_period_end_after_today_omits_the_elapsed_months():
    b = cft._cash_runway_block(_kf(end="2027-03-31", flow_end="2027-03-31", fy="2027"))
    assert b["status"] == "computed" and "months_since_period_end" not in b


# ── the fiscal-year label ─────────────────────────────────────────────────────

def test_a_january_close_is_labelled_like_the_growth_rows():
    kf = _kf(end="2025-01-03", flow_end="2025-01-03", fy="2025")
    anchor = cft._fiscal_anchor(kf)
    assert anchor is not None
    assert cft._balance_period_label(kf) == f"FY{anchor[0]}"
    assert cft._balance_block(kf)["period"] == cft._cash_runway_block(kf)["period"]
    # No 4-digit fiscal year: the raw label, never a guess.
    odd = _kf(fy="FY25")
    assert cft._balance_period_label(odd) == "FY25"
    assert cft._balance_period_label(_kf(fy=None)) == "latest annual"


# ── the Altman Z reading ──────────────────────────────────────────────────────

def _snap(*metrics):
    return SnapshotItemResponse(category="Financial Health", rating=2, metrics=list(metrics))


def test_the_altman_reading_rides_beside_an_altman_row_only():
    with_z = cft._health_block(cft._WithStatus(_snap(
        SnapshotMetricResponse(name="Altman Z-Score", value="0.42"),
        SnapshotMetricResponse(name="Current Ratio", value="9.10")), []))
    reading = with_z["altman_z_reading"]
    assert "above 3.0 safe, 1.8 to 3.0 grey, 1.8 or below distress" in reading
    assert "not a probability of failure" in reading
    assert "early-stage company" in reading
    assert "one input to a risk assessment" in reading and "estimate" not in reading.lower()
    # Fix round 5 (2026-12-10): the studies' share is a base rate, never this company's number.
    assert reading.endswith("published studies is a base rate for similar companies, not a "
                            "reported probability for this company.")
    assert "chance of failing" not in reading
    without = cft._health_block(cft._WithStatus(_snap(
        SnapshotMetricResponse(name="Current Ratio", value="9.10")), []))
    assert "altman_z_reading" not in without
    # A placeholder Altman row is "not available", not a row to read.
    placeholder = cft._health_block(cft._WithStatus(_snap(
        SnapshotMetricResponse(name="Altman Z-Score", value="N/A"),
        SnapshotMetricResponse(name="Current Ratio", value="9.10")), []))
    assert "altman_z_reading" not in placeholder


def test_the_new_texts_name_no_vendor():
    for text in (cft._RUNWAY_BASIS, cft._RUNWAY_BASIS_CASH_EQUIVALENTS, cft._RUNWAY_FINANCIAL,
                 cft._RUNWAY_NO_BURN, cft._RUNWAY_BASIS_NOT_DIVIDED,
                 cft._RUNWAY_NOT_COMPUTED, cft._RUNWAY_PROFILE_NOT_LOADED,
                 cft._RUNWAY_SECTOR_UNKNOWN, cft._RUNWAY_FLOW_NOT_LOADED, cft._ALTMAN_Z_READING,
                 cft._FUTURE_OUTLOOK, cft._FUTURE_PERIOD_NOTE, cft._NOT_ENDED_NOTE,
                 cft._NOT_REPORTED_NOTE, cft._RUNWAY_INDUSTRY_UNKNOWN, cft._RUNWAY_CAPEX_DRIVEN,
                 cft._RUNWAY_OCF_MISSING, cft._RUNWAY_ELAPSED):
        low = text.lower()
        for word in ("fmp", "financial modeling prep", "gemini", "google", "brave", "openai"):
            assert word not in low


def test_the_runway_and_altman_texts_never_speak_of_an_estimate():
    """Fix round 2 (2026-12-10): the runway block and the Altman reading ship whatever the
    answer-first switch says (no twin), so they also reach deep dives, whose rule says never
    estimate. No text of theirs may speak of an estimate — any status, any basis."""
    texts = [cft._RUNWAY_BASIS, cft._RUNWAY_BASIS_CASH_EQUIVALENTS, cft._RUNWAY_FINANCIAL,
             cft._RUNWAY_NO_BURN, cft._RUNWAY_BASIS_NOT_DIVIDED, cft._RUNWAY_NOT_COMPUTED, cft._RUNWAY_PROFILE_NOT_LOADED,
             cft._RUNWAY_SECTOR_UNKNOWN, cft._RUNWAY_FLOW_NOT_LOADED, cft._ALTMAN_Z_READING,
             cft._RUNWAY_INDUSTRY_UNKNOWN, cft._RUNWAY_CAPEX_DRIVEN, cft._RUNWAY_OCF_MISSING,
             cft._RUNWAY_ELAPSED]
    for kw in ({}, {"cash_sti": None}, {"fcf": 5e6}, {"excluded": True},
               {"fin": None, "excluded": None}, {"fin": True, "excluded": None},
               {"fin": None, "excluded": None, "degraded": ["profile"]},
               {"fcf": None, "degraded": ["annual_cash_flow"]},
               {"cash_sti": None, "cash_eq": None}, {"flow_ccy": "EUR"}, {"ocf": 8e9},
               {"ocf": None}, {"cash_sti": 100e6, "cash_eq": None}):
        block = cft._cash_runway_block(_kf(**kw))
        texts.extend(v for v in block.values() if isinstance(v, str))
    for text in texts:
        assert "estimat" not in text.lower(), text


# ── the inputs, from the cached bundle ────────────────────────────────────────

@pytest.mark.parametrize("row,expected", [
    ({"date": _END, "freeCashFlow": -4.8e8, "reportedCurrency": "USD"}, -4.8e8),
    ({"date": _END, "operatingCashFlow": -3e8, "capitalExpenditure": -1.8e8}, -4.8e8),
    ({"date": _END, "operatingCashFlow": -3e8, "capitalExpenditure": 1.8e8}, -4.8e8),
    # A freeCashFlow of exactly 0 is the data's blank: the statement's own lines stand in.
    ({"date": _END, "freeCashFlow": 0, "operatingCashFlow": -3e8, "capitalExpenditure": -1.8e8},
     -4.8e8),
])
def test_annual_free_cash_flow_reads_the_same_years_statement(row, expected):
    out = _annual_free_cash_flow([row], _END)
    assert out["free_cash_flow"] == pytest.approx(expected) and out["period_end"] == _END
    # The SAME row's operating cash flow rides along (None when that row has none).
    assert out["operating_cash_flow"] == row.get("operatingCashFlow")


# ── the operating cash flow beside it (fix round 5, 2026-12-10) ───────────────

@pytest.mark.parametrize("ocf,want", [
    (-3e8, -3e8), (8e9, 8e9),
    (0, None), (0.0, None), (-0.0, None),            # FMP's blank, never "no operating cash flow"
    (None, None), (float("nan"), None), (float("inf"), None), (True, None), ("-3e8", None),
])
def test_annual_free_cash_flow_carries_the_same_rows_operating_cash_flow(ocf, want):
    row = {"date": _END, "freeCashFlow": -4.8e8, "reportedCurrency": "USD"}
    if ocf is not None:
        row["operatingCashFlow"] = ocf
    out = _annual_free_cash_flow([row], _END)
    assert out["free_cash_flow"] == -4.8e8 and out["operating_cash_flow"] == want


def test_annual_free_cash_flow_never_borrows_another_years_operating_cash_flow():
    rows = [{"date": _END, "freeCashFlow": -4.8e8},
            {"date": "2024-12-31", "freeCashFlow": -4e8, "operatingCashFlow": -2e8}]
    assert _annual_free_cash_flow(rows, _END)["operating_cash_flow"] is None
    rows = [{"date": "2024-12-31", "operatingCashFlow": -2e8},
            {"date": _END, "freeCashFlow": -4.8e8, "operatingCashFlow": -3.5e8}]
    assert _annual_free_cash_flow(rows, _END)["operating_cash_flow"] == -3.5e8


@pytest.mark.parametrize("rows,end", [
    ([{"date": "2024-12-31", "freeCashFlow": -4.8e8}], _END),          # another year
    ([{"date": _END, "freeCashFlow": float("nan")}], _END),
    ([{"date": _END, "freeCashFlow": True}], _END),
    ([{"date": _END, "operatingCashFlow": -3e8}], _END),               # no capex, no FCF
    ([{"date": _END, "freeCashFlow": -4.8e8}], None),                  # no balance sheet
    ([], _END),
    # Exactly 0 is a blank, never "no cash burn" (hardening 2026-12-10):
    ([{"date": _END, "freeCashFlow": 0}], _END),                       # no lines to stand in
    ([{"date": _END, "freeCashFlow": 0.0, "operatingCashFlow": -3e8}], _END),   # no capex
    ([{"date": _END, "freeCashFlow": 0, "operatingCashFlow": 0,
       "capitalExpenditure": 0}], _END),                               # both lines blank
    ([{"date": _END, "freeCashFlow": 0, "operatingCashFlow": 1e8,
       "capitalExpenditure": -1e8}], _END),                            # still exactly 0
    ([{"date": _END, "operatingCashFlow": 1e8, "capitalExpenditure": 1e8}], _END),  # no FCF, 0
    ([{"date": _END, "freeCashFlow": 0, "operatingCashFlow": float("inf"),
       "capitalExpenditure": -1e8}], _END),
    # An operatingCashFlow of exactly 0 is the data's blank too (fix round 2, 2026-12-10): the
    # fallback would pass the capex off as the whole year's burn (−5e7 here).
    ([{"date": _END, "freeCashFlow": 0, "operatingCashFlow": 0,
       "capitalExpenditure": -5e7}], _END),
    ([{"date": _END, "freeCashFlow": 0.0, "operatingCashFlow": -0.0,
       "capitalExpenditure": 5e7}], _END),
    ([{"date": _END, "operatingCashFlow": 0, "capitalExpenditure": -5e7}], _END),  # no FCF line
    # A capitalExpenditure of exactly 0 is the data's blank on such a row too (fix round 3,
    # 2026-12-10): ocf − 0 would pass operating cash flow off as free cash flow.
    ([{"date": _END, "freeCashFlow": 0, "operatingCashFlow": 2e8,
       "capitalExpenditure": 0}], _END),
    ([{"date": _END, "freeCashFlow": 0, "operatingCashFlow": -3e8,
       "capitalExpenditure": 0}], _END),
    ([{"date": _END, "freeCashFlow": 0.0, "operatingCashFlow": -3e8,
       "capitalExpenditure": -0.0}], _END),
    ([{"date": _END, "operatingCashFlow": -3e8, "capitalExpenditure": 0}], _END),  # no FCF line
])
def test_annual_free_cash_flow_is_none_rather_than_a_guess(rows, end):
    assert _annual_free_cash_flow(rows, end) is None


@pytest.mark.asyncio
async def test_key_facts_carries_the_runway_inputs(monkeypatch):
    svc = StockOverviewService.__new__(StockOverviewService)
    svc.fmp = svc.supabase = None

    class _Price:
        async def get_quote(self, sym):
            return {"price": 10.0}

    svc.price = _Price()
    bundle = {
        "profile": {"companyName": "Joby", "currency": "USD", "sector": "Industrials"},
        "key_metrics": [{"date": _END}], "income_annual": [{"date": _END, "reportedCurrency": "USD"}],
        "income_quarterly": [{"epsDiluted": -0.2}],
        "balance_annual": [{"date": _END, "fiscalYear": "2025", "reportedCurrency": "USD",
                            "cashAndShortTermInvestments": 1.2e9, "totalDebt": 1e8}],
        "cashflow_annual": [{"date": _END, "freeCashFlow": -4.8e8, "operatingCashFlow": -3.6e8,
                             "reportedCurrency": "USD"},
                            {"date": "2024-12-31", "freeCashFlow": -4.0e8}],
        "short_interest": {"settlement_date": "2026-11-28"},
    }

    async def _fund(sym):
        return bundle

    monkeypatch.setattr(svc, "_get_fundamentals", _fund)
    kf = await svc.get_key_facts("JOBY")
    assert kf["annual_free_cash_flow"] == {"free_cash_flow": -4.8e8, "operating_cash_flow": -3.6e8,
                                           "period_end": _END, "reported_currency": "USD"}
    assert kf["financial_services"] is False
    assert kf["fcf_not_meaningful"] is None              # this profile names no industry
    assert cft._cash_runway_block(kf)["runway"] == "about 30 months"

    bundle["profile"] = {**bundle["profile"], "sector": "Financial Services"}
    assert (await svc.get_key_facts("JOBY"))["financial_services"] is True
    bundle["profile"] = {}
    kf = await svc.get_key_facts("JOBY")
    assert kf["financial_services"] is None and "profile" in kf["degraded"]
    # C1: a failed profile is never a "computed" runway (it could be a bank's deposit flows).
    assert cft._cash_runway_block(kf)["status"] == _PROFILE_NOT_LOADED
    # A profile with no sector cannot tell either.
    for sector in (None, "", "  ", 7):
        bundle["profile"] = {"companyName": "Joby", "currency": "USD", "sector": sector}
        kf = await svc.get_key_facts("JOBY")
        assert kf["financial_services"] is None and "profile" not in kf["degraded"], sector
        assert cft._cash_runway_block(kf)["status"] == _SECTOR_UNKNOWN, sector
    assert sos  # module import kept for monkeypatch targets in sibling suites


def _joby_service(monkeypatch, bundle):
    svc = StockOverviewService.__new__(StockOverviewService)
    svc.fmp = svc.supabase = None

    class _Price:
        async def get_quote(self, sym):
            return {"price": 10.0}

    svc.price = _Price()

    async def _fund(sym):
        return bundle

    monkeypatch.setattr(svc, "_get_fundamentals", _fund)
    return svc


def _joby_bundle(**over):
    base = {
        "profile": {"companyName": "Joby", "currency": "USD", "sector": "Industrials"},
        "key_metrics": [{"date": _END}], "income_annual": [{"date": _END, "reportedCurrency": "USD"}],
        "income_quarterly": [{"epsDiluted": -0.2}],
        "balance_annual": [{"date": _END, "fiscalYear": "2025", "reportedCurrency": "USD",
                            "cashAndShortTermInvestments": 0, "cashAndCashEquivalents": 5e8,
                            "totalDebt": 1e8}],
        "cashflow_annual": [{"date": _END, "freeCashFlow": -1.2e8, "operatingCashFlow": -0.9e8,
                             "reportedCurrency": "USD"}],
        "short_interest": {"settlement_date": "2026-11-28"},
    }
    base.update(over)
    return base


@pytest.mark.asyncio
async def test_key_facts_zero_short_term_investments_read_end_to_end(monkeypatch):
    """STI 0 (a blank), equivalents 500M, FCF −120M: about 50 months, never "less than 1"."""
    kf = await _joby_service(monkeypatch, _joby_bundle()).get_key_facts("JOBY")
    b = cft._cash_runway_block(kf)
    assert b["runway"] == "about 50 months"
    assert b["cash_used"].endswith("(cash and cash equivalents)")
    assert b["basis"] == cft._RUNWAY_BASIS_CASH_EQUIVALENTS


@pytest.mark.asyncio
async def test_key_facts_names_a_cash_flow_statement_that_did_not_load(monkeypatch):
    """C3: the cashflow slice is not an essential leg (a failed fetch is cached as [] for up to
    24 h). An empty one for a listed company is "did not load", never "not in Caydex's data"."""
    for empty in ([], None, "garbage", [None, 7]):
        kf = await _joby_service(monkeypatch, _joby_bundle(cashflow_annual=empty)).get_key_facts("JOBY")
        assert kf["degraded"] == ["annual_cash_flow"], empty
        assert kf["annual_free_cash_flow"] is None
        status = cft._cash_runway_block(kf)["status"]
        assert status == ("not computed: the cash-flow statement did not load in this build - "
                          "never treat it as zero"), empty
        # Every other reader of `degraded` ignores the new name: Key Stats is not "incomplete".
        ks = cft._key_stats_block({**kf, "rows": {"Beta": "1.20"}, "unavailable": []},
                                  cft._SUMMARY_KEY_STATS)
        assert ks is not None and "incomplete" not in ks
        assert cft._balance_block(kf) is not None
    # Loaded, but no statement for that fiscal year-end: an answered absence.
    other_year = [{"date": "2024-12-31", "freeCashFlow": -1e8, "reportedCurrency": "USD"}]
    kf = await _joby_service(monkeypatch, _joby_bundle(cashflow_annual=other_year)).get_key_facts("JOBY")
    assert kf["degraded"] == []
    assert cft._cash_runway_block(kf)["status"] == (
        "not computed: FY2025's free cash flow is not in Caydex's data - never treat it as zero")


@pytest.mark.asyncio
async def test_a_fund_with_no_cash_flow_statement_is_not_degraded(monkeypatch):
    profile = {"companyName": "SPDR S&P 500 ETF Trust", "currency": "USD", "isEtf": True}
    bundle = _joby_bundle(profile=profile, key_metrics=[], income_quarterly=[], balance_annual=[],
                          income_annual=[], cashflow_annual=[])
    kf = await _joby_service(monkeypatch, bundle).get_key_facts("SPY")
    assert kf["is_fund"] is True and kf["degraded"] == []


# ── fix round 5 (2026-12-10) ──────────────────────────────────────────────────
# E2: only an OPERATING burn is divided. A utility's build-out (NextEra-shaped: cash 2.0B, FCF
# −12B, OCF +8B) once read "about 2 months" — capital spending, not cash running out.

def test_a_capex_driven_deficit_is_not_meaningful_never_a_runway():
    b = cft._cash_runway_block(_kf(cash_sti=2.0e9, cash_eq=None, fcf=-12e9, ocf=8e9))
    assert b["status"] == ("not meaningful: operating cash flow was positive; free cash flow was "
                           "negative because of capital spending, not an operating cash burn")
    assert b["status"] == cft._RUNWAY_CAPEX_DRIVEN
    assert "about 2 months" not in str(b) and "runway" not in b and "cash_used" not in b
    assert "annual_cash_burn" not in b and b["basis"] == cft._RUNWAY_BASIS_NOT_DIVIDED


@pytest.mark.parametrize("ocf", [0, 0.0, -0.0, None, float("nan"), float("inf"), True, "-3e8",
                                 -1e19])
def test_an_operating_cash_flow_not_in_the_data_is_not_computed(ocf):
    """Exactly 0 is the data's blank; a missing, junk or implausible figure is none either."""
    b = cft._cash_runway_block(_kf(ocf=ocf))
    assert b["status"] == "not computed: operating cash flow not in the data", ocf
    assert b["status"] == cft._RUNWAY_OCF_MISSING
    assert "runway" not in b and "cash_used" not in b
    assert b["basis"] == cft._RUNWAY_BASIS_NOT_DIVIDED
    flow = _kf()["annual_free_cash_flow"]
    flow.pop("operating_cash_flow")                      # the key absent altogether
    assert cft._cash_runway_block(_kf(annual_free_cash_flow=flow))["status"] == cft._RUNWAY_OCF_MISSING


def test_the_operating_cash_flow_only_matters_for_a_free_cash_flow_deficit():
    # A positive free cash flow is "no burn" whatever the operating line says.
    for ocf in (None, 0.0, 9e8, -1e8):
        b = cft._cash_runway_block(_kf(fcf=250e6, ocf=ocf))
        assert b["status"].startswith("not meaningful: free cash flow was positive"), ocf
    # Negative operating cash flow: the runway is computed, as before.
    assert cft._cash_runway_block(_kf(ocf=-1.0))["status"] == "computed"


# E3: a runway no longer than the months since period_end describes a date already passed.

@pytest.mark.parametrize("cash,status", [
    (1.1e9, "elapsed"),          # exactly 11.0 months == months_since_period_end (11)
    (0.5e9, "elapsed"),          # 5 months, 11 already gone
    (10e6, "elapsed"),           # "less than 1 month"
    (1.101e9, "computed"),       # 11.01 months: still ahead of today
    (2.4e9, "computed"),
])
def test_a_runway_already_passed_is_elapsed_with_its_inputs_kept(cash, status):
    b = cft._cash_runway_block(_kf(cash_sti=cash, cash_eq=None, fcf=-1.2e9))   # 100M a month
    assert b["months_since_period_end"] == 11
    if status == "elapsed":
        assert b["status"] == ("elapsed: at that year's burn the cash would have run out before "
                               "today, so it says nothing about today's cash; check for financing "
                               "since period_end")
        assert b["status"] == cft._RUNWAY_ELAPSED
    else:
        assert b["status"] == "computed"
    # Every other field is kept either way.
    assert b["runway"] == cft._runway_months_text(cash / 1e8)
    assert b["cash_used"] == f"{cft._money(cash)} (cash and short term investments)"
    assert b["annual_cash_burn"] == cft._money(1.2e9) and b["period_end"] == _END
    assert b["basis"] == cft._RUNWAY_BASIS


def test_the_elapsed_test_reads_today(monkeypatch):
    kf = _kf(cash_sti=1.1e9, cash_eq=None, fcf=-1.2e9)                        # 11 months
    monkeypatch.setattr(cft, "_today_et", lambda: date(2026, 6, 10))          # 5 months on
    b = cft._cash_runway_block(kf)
    assert b["status"] == "computed" and b["months_since_period_end"] == 5
    monkeypatch.setattr(cft, "_today_et", lambda: date(2026, 11, 30))         # 10 months on
    assert cft._cash_runway_block(kf)["status"] == "computed"
    monkeypatch.setattr(cft, "_today_et", lambda: date(2026, 12, 31))         # 12 months on
    b = cft._cash_runway_block(kf)
    assert b["status"] == cft._RUNWAY_ELAPSED and b["months_since_period_end"] == 12
    # The very month after period_end (0 whole months) never marks "less than 1 month" elapsed.
    monkeypatch.setattr(cft, "_today_et", lambda: date(2026, 1, 15))
    b = cft._cash_runway_block(_kf(cash_sti=10e6, cash_eq=None, fcf=-1.2e9))
    assert b["months_since_period_end"] == 0 and b["status"] == "computed"
    assert b["runway"] == "less than 1 month"
    # No elapsed months (a period_end after today): never "elapsed".
    monkeypatch.setattr(cft, "_today_et", lambda: date(2025, 12, 1))
    b = cft._cash_runway_block(_kf(cash_sti=10e6, cash_eq=None, fcf=-1.2e9))
    assert b["status"] == "computed" and "months_since_period_end" not in b


def test_a_fiscal_year_ending_jan_1_to_7():
    """A 52/53-week year closing 2026-01-03 is FY2025 (like the growth rows); 11 months on."""
    end = "2026-01-03"
    kw = {"end": end, "flow_end": end, "fy": "2025"}
    b = cft._cash_runway_block(_kf(cash_sti=2.4e9, cash_eq=None, fcf=-1.2e9, **kw))
    assert b["period"] == "FY2025" and b["status"] == "computed"
    assert b["months_since_period_end"] == 11 and b["runway"] == "about 24 months"
    b = cft._cash_runway_block(_kf(cash_sti=0.5e9, cash_eq=None, fcf=-1.2e9, **kw))
    assert b["period"] == "FY2025" and b["status"] == cft._RUNWAY_ELAPSED
    assert cft._cash_runway_block(_kf(fcf=1e8, **kw))["status"] == (
        "not meaningful: free cash flow was positive in FY2025, so there was no cash burn")
    assert cft._cash_runway_block(_kf(fcf=None, **kw))["status"].startswith(
        "not computed: FY2025's free cash flow")
    assert _annual_free_cash_flow([{"date": end, "freeCashFlow": -1.2e9,
                                    "operatingCashFlow": -1e9}], end)["period_end"] == end


# E1: the growth section's FCF gate decides — banks, insurers, lenders and the listed brokers
# keep "not meaningful"; bitcoin miners, crypto treasuries, trading venues and asset managers
# filed under Financial Services keep their free cash flow, so they get a runway.

def _growth_gate(industry, ticker, quarters):
    """`GrowthService._build_growth`'s FCF gate, called exactly as that section calls it."""
    from app.services.financials_metric_gate import (
        resolve_payment_network, score_excluded_rows, trailing_interest_row)

    network = resolve_payment_network(
        ticker, industry, trailing_interest_row(quarters), source="growth")
    return "fcf_growth" in score_excluded_rows(industry, network=network, ticker=ticker)


_LENDER_QUARTERS = [{"date": f"2025-{m:02d}-28", "revenue": 1e9, "interestIncome": 4e8,
                     "netInterestIncome": 3e8, "epsDiluted": 1.0} for m in (3, 6, 9, 12)]


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker,sector,industry,quarters,excluded", [
    ("MARA", "Financial Services", "Financial - Capital Markets", None, False),
    ("RIOT", "Financial Services", "Financial - Capital Markets", None, False),
    ("NAKA", "Financial Services", "Financial - Capital Markets", None, False),
    ("BMNR", "Financial Services", "Financial - Capital Markets", None, False),
    ("MKTX", "Financial Services", "Financial - Capital Markets", None, False),
    ("BLK", "Financial Services", "Asset Management", None, False),
    ("MMC", "Financial Services", "Insurance - Brokers", None, False),
    ("GS", "Financial Services", "Financial - Capital Markets", None, True),
    ("SCHW", "Financial Services", "Financial - Capital Markets", None, True),
    ("hood", "Financial Services", "Financial—Capital Markets", None, True),
    ("JPM", "Financial Services", "Banks - Diversified", None, True),
    ("ZION", "Financial Services", "Banks - Regional", None, True),
    ("PGR", "Financial Services", "Insurance - Property & Casualty", None, True),
    ("COF", "Financial Services", "Financial - Credit Services", None, True),
    ("AGNC", "Real Estate", "REIT - Mortgage", None, True),
    ("V", "Financial Services", "Financial - Credit Services", None, False),
    # A listed network whose own trailing income reads as a lender's: gated, as in growth.
    ("V", "Financial Services", "Financial - Credit Services", _LENDER_QUARTERS, True),
    ("JOBY", "Industrials", "Airports & Air Services", None, False),
    ("JPM", None, "Banks - Diversified", None, True),       # industry decides without a sector
    ("F", None, "Auto - Manufacturers", None, False),
])
async def test_the_runway_follows_the_growth_sections_fcf_gate(
        monkeypatch, ticker, sector, industry, quarters, excluded):
    profile = {"companyName": ticker, "currency": "USD", "sector": sector, "industry": industry}
    over = {"profile": profile}
    if quarters is not None:
        over["income_quarterly"] = quarters
    bundle = _joby_bundle(**over)
    kf = await _joby_service(monkeypatch, bundle).get_key_facts(ticker)
    sym = ticker.strip().upper()
    assert kf["fcf_not_meaningful"] is excluded
    assert kf["fcf_not_meaningful"] is _growth_gate(industry, sym, bundle["income_quarterly"])
    b = cft._cash_runway_block(kf)
    if excluded:
        assert b["status"] == cft._RUNWAY_FINANCIAL and "runway" not in b
    else:
        assert b["status"] == "computed" and b["runway"] == "about 50 months"


@pytest.mark.asyncio
@pytest.mark.parametrize("industry", [None, "", "   ", 7])
async def test_the_financial_gate_with_the_industry_missing(monkeypatch, industry):
    """No industry for the gate to test. A Financial Services profile cannot rule a bank out:
    not computed (never "not meaningful" for what may be a miner, never a bank's runway). A
    profile whose sector rules a bank out keeps its runway; no sector either stays unknown."""
    fs = {"companyName": "X", "currency": "USD", "sector": "Financial Services",
          "industry": industry}
    kf = await _joby_service(monkeypatch, _joby_bundle(profile=fs)).get_key_facts("MARA")
    assert kf["fcf_not_meaningful"] is None and kf["financial_services"] is True
    b = cft._cash_runway_block(kf)
    assert b["status"] == ("not computed: the company's industry is not in Caydex's data, so it "
                           "cannot be told apart from a bank or insurer (where a runway is not "
                           "meaningful) - never treat it as zero")
    assert "runway" not in b and "did not load" not in b["status"]
    other = {**fs, "sector": "Industrials"}
    kf = await _joby_service(monkeypatch, _joby_bundle(profile=other)).get_key_facts("JOBY")
    assert kf["fcf_not_meaningful"] is None
    assert cft._cash_runway_block(kf)["status"] == "computed"
    none = {**fs, "sector": None}
    kf = await _joby_service(monkeypatch, _joby_bundle(profile=none)).get_key_facts("JOBY")
    assert cft._cash_runway_block(kf)["status"] == _SECTOR_UNKNOWN


@pytest.mark.asyncio
async def test_key_facts_operating_cash_flow_end_to_end(monkeypatch):
    """NextEra-shaped statements read through `get_key_facts`: never "about 2 months"."""
    nee_sheet = [{"date": _END, "fiscalYear": "2025", "reportedCurrency": "USD",
                  "cashAndShortTermInvestments": 2.0e9, "totalDebt": 8e10}]
    nee_flow = [{"date": _END, "freeCashFlow": -12e9, "operatingCashFlow": 8e9,
                 "capitalExpenditure": -20e9, "reportedCurrency": "USD"}]
    profile = {"companyName": "Utility", "currency": "USD", "sector": "Utilities",
               "industry": "Regulated Electric"}
    kf = await _joby_service(monkeypatch, _joby_bundle(
        profile=profile, balance_annual=nee_sheet, cashflow_annual=nee_flow)).get_key_facts("NEE")
    assert kf["annual_free_cash_flow"]["operating_cash_flow"] == 8e9
    b = cft._cash_runway_block(kf)
    assert b["status"] == cft._RUNWAY_CAPEX_DRIVEN and "about 2 months" not in str(b)
    # A row with no operating line (or FMP's 0): not computed, never a runway.
    for ocf_row in ({}, {"operatingCashFlow": 0}):
        flow = [{"date": _END, "freeCashFlow": -1.2e8, "reportedCurrency": "USD", **ocf_row}]
        kf = await _joby_service(monkeypatch, _joby_bundle(cashflow_annual=flow)).get_key_facts("JOBY")
        assert kf["annual_free_cash_flow"]["operating_cash_flow"] is None
        assert cft._cash_runway_block(kf)["status"] == cft._RUNWAY_OCF_MISSING
