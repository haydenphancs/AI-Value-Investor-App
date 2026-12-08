"""The live earnings sheet's Outlook as numbers (plan C1-C3, owner 2026-12-03: "no. it's too much
words. keep it very simple! only use the important numbers", "Compare with last quarter",
"Revenue + EPS, quarter + year").

Hermetic: the SEC client, the model and the table are fakes; the release texts are fixtures under
`tests/fixtures/earnings_filing/` (Salesforce's Q3 FY27 exhibit, trimmed, and a RECONSTRUCTED
stand-in for its Q2 FY27 one: see each file's header comment).
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

import _filing_cache_fake
import app.services.earnings_filing_service as efs
import app.services.earnings_live_service as els
from app.config import settings
from app.integrations.sec_edgar import SECRateLimitException
from app.schemas.tracking import EarningsLiveResponse
from app.utils.market_hours import ET

from _filing_cache_fake import COLUMNS, FilingCache

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "earnings_filing"
_DEC_HTML = (_FIXTURES / "crm_q3fy27_ex991_trimmed.htm").read_text(encoding="utf-8")
_AUG_HTML = (_FIXTURES / "crm_q2fy27_ex991_reconstructed.htm").read_text(encoding="utf-8")
DEC_TEXT = efs._release_text(_DEC_HTML, "crm-q3fy27xexhibit991.htm")
AUG_TEXT = efs._release_text(_AUG_HTML, "crm-q2fy27xexhibit991.htm")

REPORT = date(2026, 12, 2)
DEC_ACC = "0001108524-26-000258"
AUG_ACC = "0001108524-26-000187"
CIK = "0001108524"

_Q4_REV = "Revenue $12.14 - $12.29 billion"
_FY_REV = "Revenue $46.25 - $46.40 billion"
_Q4_EPS = "Diluted net income per share $1.42 - $1.44 $3.39 - $3.41"
_FY_EPS = "Diluted net income per share $10.63 - $10.65 $17.31 - $17.33"


def _row(metric: str, period: str, low: Any, high: Any, evidence: Any) -> Dict[str, Any]:
    return {"metric": metric, "period": period, "low": low, "high": high, "evidence": evidence}


#: What a careful model answers for the Q3 FY27 release: both EPS columns, both periods.
DEC_ROWS = [
    _row("revenue", "next_quarter", "$12.14", "$12.29 billion", _Q4_REV),
    _row("revenue", "full_year", "$46.25", "$46.40 billion", _FY_REV),
    _row("eps_adjusted", "next_quarter", "$3.39", "$3.41", _Q4_EPS),
    _row("eps_gaap", "next_quarter", "$1.42", "$1.44", _Q4_EPS),
    _row("eps_adjusted", "full_year", "$17.31", "$17.33", _FY_EPS),
    _row("eps_gaap", "full_year", "$10.63", "$10.65", _FY_EPS),
]


def _dec_answer(rows: Any = None, **overrides: Any) -> Dict[str, Any]:
    answer: Dict[str, Any] = {
        "is_quarterly_results": True, "currency": "USD", "fiscal_period": "Q3 FY27",
        "revenue": {"value": 11.6, "unit": "billion",
                    "quote": "Revenue of $11.6 billion, up 13% Y/Y and in CC, including $470 "
                             "million Informatica contribution"},
        "eps_adjusted_diluted": {
            "value": 4.14, "quote": "non-GAAP diluted net income per share of $4.14, up 27% Y/Y"},
        "eps_gaap_diluted": {
            "value": 2.47, "quote": "GAAP diluted net income per share of $2.47, up 13% Y/Y"},
        "guidance_rows": DEC_ROWS if rows is None else rows,
    }
    answer.update(overrides)
    return {k: v for k, v in answer.items() if v is not _ABSENT}


_ABSENT = object()


def _aug_answer() -> Dict[str, Any]:
    fy_eps = "Diluted net income per share $10.21 - $10.25 $16.67 - $16.71"
    return {
        "is_quarterly_results": True, "currency": "USD", "fiscal_period": "Q2 FY27",
        "revenue": {"value": 11.2, "unit": "billion",
                    "quote": "Revenue of $11.2 billion, up 10% Y/Y and in CC"},
        "eps_adjusted_diluted": {
            "value": 3.90, "quote": "non-GAAP diluted net income per share of $3.90, up 20% Y/Y"},
        "eps_gaap_diluted": {
            "value": 2.20, "quote": "GAAP diluted net income per share of $2.20, up 12% Y/Y"},
        "guidance_rows": [
            _row("revenue", "next_quarter", "$11.42", "$11.5 billion",
                 "Revenue $11.42 - $11.5 billion"),
            _row("revenue", "full_year", "$46.1", "$46.4 billion", "Revenue $46.1 - $46.4 billion"),
            _row("eps_adjusted", "full_year", "$16.67", "$16.71", fy_eps),
            _row("eps_gaap", "full_year", "$10.21", "$10.25", fy_eps),
        ],
    }


def _verify(answer: Any, text: str = DEC_TEXT):
    return efs.verify_extraction(answer, text, accession=DEC_ACC, accepted_at=None, url="u",
                                 symbol="CRM")


def _rows_of(answer: Any, text: str = DEC_TEXT):
    figures, reasons = _verify(answer, text)
    return (figures.guidance_rows if figures is not None else None), reasons


def _only(row: Dict[str, Any], text: str = DEC_TEXT, **overrides: Any):
    return _rows_of(_dec_answer([row], **overrides), text)


def _extras(year_ago: Optional[str] = "Q3 '26") -> els.HistoryExtras:
    return els.HistoryExtras(last_quarters=(), year_ago_quarter=year_ago, year_ago_revenue=None,
                             year_ago_eps=None, year_ago_eps_comparable=False)


def _eps(actual: Optional[float], basis: Optional[str] = els.BASIS_ADJUSTED) -> els.LiveMetric:
    return els.LiveMetric(None, actual=actual, basis=basis)


def _rev(actual: Optional[float]) -> els.LiveMetric:
    return els.LiveMetric(None, actual=actual)


def _guide(metric: str, period: str, low: float, high: float, banded: bool = True) -> efs.GuideRow:
    return efs.GuideRow(metric, period, low, high, banded)


# ── C1: the rows of the Q3 FY27 release ─────────────────────────────────────


def test_the_salesforce_release_gives_every_row_it_prints():
    rows, reasons = _rows_of(_dec_answer())
    assert reasons["guidance_rows"] == "ok6"
    assert [(r.metric, r.period, r.low, r.high, r.banded) for r in rows] == [
        ("revenue", "next_quarter", 12.14e9, 12.29e9, True),
        ("eps_adjusted", "next_quarter", 3.39, 3.41, True),
        ("eps_gaap", "next_quarter", 1.42, 1.44, True),
        ("revenue", "full_year", 46.25e9, 46.40e9, True),
        ("eps_adjusted", "full_year", 17.31, 17.33, True),
        ("eps_gaap", "full_year", 10.63, 10.65, True),
    ]


def test_the_rows_cost_nothing_else_of_the_answer():
    figures, reasons = _verify(_dec_answer())
    assert (figures.revenue, figures.eps_adjusted, figures.eps_gaap) == (11.6e9, 4.14, 2.47)
    assert figures.guidance is None and figures.prior_guidance_rows is None
    assert figures.prior_accession is None


def test_an_answer_without_the_rows_reads_as_before():
    answer = _dec_answer()
    del answer["guidance_rows"]
    figures, reasons = _verify(answer)
    assert figures.guidance_rows is None and "guidance_rows" not in reasons


def test_rows_alone_keep_the_filing():
    """A release whose actuals did not verify still has its guide: a revenue row printed with its
    scale is kept, waiting for the record's own actual (`banded` False)."""
    answer = _dec_answer(revenue=_ABSENT, eps_adjusted_diluted=_ABSENT, eps_gaap_diluted=_ABSENT)
    figures, _ = _verify(answer)
    assert figures is not None and figures.revenue is None
    assert {(r.metric, r.period, r.banded) for r in figures.guidance_rows} == {
        ("revenue", "next_quarter", False), ("revenue", "full_year", False),
        ("eps_adjusted", "next_quarter", False), ("eps_gaap", "next_quarter", False),
        ("eps_adjusted", "full_year", False), ("eps_gaap", "full_year", False)}


def test_a_dropped_row_says_why_with_the_symbol_and_the_accession(caplog):
    caplog.set_level(logging.WARNING, logger=efs.__name__)
    rows, reasons = _only(_row("revenue", "next_quarter", "$12.14", "$12.29 billion",
                               "Revenue $12.14 - $12.99 billion"))
    assert rows is None and reasons["guidance_rows"] == "evidence_not_verbatim1"
    (line,) = [r.getMessage() for r in caplog.records if "guide_row=" in r.getMessage()]
    assert f"sym=CRM acc={DEC_ACC}" in line and "dropped=evidence_not_verbatim" in line
    assert "12.99" not in line, "never the release text"


@pytest.mark.parametrize("low, high, reason", [
    ("$12.15", "$12.29 billion", "low_not_in_evidence"),
    ("$12.14", "$12.30 billion", "high_not_in_evidence"),
    ("$12.1", "$12.29 billion", "low_not_in_evidence"),      # a cut number
    ("$12.14 - $12.29", "$12.29 billion", "low_not_in_evidence"),   # two numbers
    ("NaN", "$12.29 billion", "low_not_in_evidence"),
    ("twelve", "$12.29 billion", "low_not_in_evidence"),
    (12.14, "$12.29 billion", "low_not_in_evidence"),         # not a string
    ("", "$12.29 billion", "low_not_in_evidence"),
    ("$12.14", None, "high_not_in_evidence"),
])
def test_a_figure_not_printed_in_its_evidence_drops_the_row(low, high, reason):
    rows, reasons = _only(_row("revenue", "next_quarter", low, high, _Q4_REV))
    assert rows is None and reasons["guidance_rows"] == f"{reason}1"


@pytest.mark.parametrize("high", ["$12.29 billion", "$12.29", "12.29", "12.29 billion"])
def test_a_span_may_leave_the_scale_word_behind_its_digits(high):
    """"$12.29" of "$12.29 billion" is still that number, its scale read from the evidence."""
    rows, _ = _only(_row("revenue", "next_quarter", "$12.14", high, _Q4_REV))
    assert [(r.low, r.high, r.banded) for r in rows] == [(12.14e9, 12.29e9, True)]


def test_a_percentage_is_never_a_figure():
    evidence = "Revenue growth 8% - 10% 9% - 10% CC"
    rows, reasons = _only(_row("revenue", "next_quarter", "8", "10", evidence))
    assert rows is None and reasons["guidance_rows"] == "low_not_in_evidence1"


def test_a_bare_table_number_takes_the_one_scale_its_band_allows():
    text = (f"{DEC_TEXT} Fourth quarter guidance (in millions, except per share) "
            "Revenue 12,140 - 12,290")
    rows, _ = _only(_row("revenue", "next_quarter", "12,140", "12,290", "Revenue 12,140 - 12,290"),
                    text)
    assert [(r.low, r.high, r.banded) for r in rows] == [(12.14e9, 12.29e9, True)]


def test_a_bare_number_two_scales_could_fit_is_dropped(monkeypatch):
    """The real bands are narrower than a factor of 1000, so two scales never fit them; a band
    that wide would, and the row must go rather than guess."""
    monkeypatch.setattr(efs, "GUIDE_BANDS", {**efs.GUIDE_BANDS,
                                             ("revenue", "next_quarter"): (1e-4, 1e4)})
    text = f"{DEC_TEXT} Fourth quarter guidance Revenue 12,140 - 12,290"
    rows, reasons = _only(
        _row("revenue", "next_quarter", "12,140", "12,290", "Revenue 12,140 - 12,290"), text)
    assert rows is None and reasons["guidance_rows"] == "ambiguous_scale1"


def test_a_bare_number_with_no_actual_is_dropped():
    text = f"{DEC_TEXT} Fourth quarter guidance Revenue 12,140 - 12,290"
    rows, reasons = _only(
        _row("revenue", "next_quarter", "12,140", "12,290", "Revenue 12,140 - 12,290"), text,
        revenue=_ABSENT)
    assert rows is None and reasons["guidance_rows"] == "no_actual1"


def test_the_gaap_column_called_adjusted_is_refused_by_its_band():
    """CRM's Q4 GAAP EPS $1.42 - $1.44 against its Q3 adjusted $4.14 is 0.34x: below 0.4x. The
    row's column header refuses it first (GAAP is its first column); without a header, a quarter
    that reported both bases cannot say which one a basis-less guide is; with one basis, the band."""
    rows, reasons = _only(_row("eps_adjusted", "next_quarter", "$1.42", "$1.44", _Q4_EPS))
    assert rows is None and reasons["guidance_rows"] == "wrong_column1"
    text = f"{DEC_TEXT} For the fourth quarter Salesforce expects diluted EPS of $1.42 to $1.44."
    row = _row("eps_adjusted", "next_quarter", "$1.42", "$1.44",
               "Salesforce expects diluted EPS of $1.42 to $1.44")
    rows, reasons = _only(row, text)
    assert rows is None and reasons["guidance_rows"] == "basis_unclear1"
    rows, reasons = _only(row, text, eps_gaap_diluted=_ABSENT)
    assert rows is None and reasons["guidance_rows"] == "out_of_band1"


def test_a_full_year_called_the_next_quarter_is_refused_by_its_band():
    rows, reasons = _only(_row("revenue", "next_quarter", "$46.25", "$46.40 billion", _FY_REV))
    assert rows is None and reasons["guidance_rows"] == "out_of_band1"
    rows, reasons = _only(_row("eps_adjusted", "next_quarter", "$17.31", "$17.33", _FY_EPS))
    assert rows is None and reasons["guidance_rows"] == "out_of_band1"


def test_a_quarter_called_the_full_year_is_refused_by_its_band():
    rows, reasons = _only(_row("revenue", "full_year", "$12.14", "$12.29 billion", _Q4_REV))
    assert rows is None and reasons["guidance_rows"] == "out_of_band1"


def test_a_segment_is_no_company_revenue():
    text = f"{DEC_TEXT} Subscription and support revenue $11.0 - $11.1 billion"
    rows, reasons = _only(_row("revenue", "next_quarter", "$11.0", "$11.1 billion",
                               "Subscription and support revenue $11.0 - $11.1 billion"), text)
    assert rows is None and reasons["guidance_rows"] == "segment1"
    # The evidence opening on the revenue word: the word the release prints before it decides.
    rows, reasons = _only(_row("revenue", "next_quarter", "$11.0", "$11.1 billion",
                               "revenue $11.0 - $11.1 billion"), text)
    assert rows is None and reasons["guidance_rows"] == "segment1"


def test_a_figure_of_another_metric_is_refused():
    rows, reasons = _only(_row("eps_adjusted", "next_quarter", "$12.14", "$12.29 billion",
                               _Q4_REV))
    assert rows is None and reasons["guidance_rows"] == "wrong_metric1"


def test_a_single_figure_is_a_guide_of_one():
    text = f"{DEC_TEXT} For the fourth quarter, Salesforce expects non-GAAP EPS of $3.40."
    rows, _ = _only(_row("eps_adjusted", "next_quarter", "$3.40", "$3.40",
                         "Salesforce expects non-GAAP EPS of $3.40."), text)
    assert [(r.low, r.high) for r in rows] == [(3.40, 3.40)]


def test_two_figures_not_joined_as_a_range_are_no_range():
    text = f"{DEC_TEXT} Revenue $12.14 billion and margin of 34% and $12.29 billion"
    rows, reasons = _only(_row("revenue", "next_quarter", "$12.14", "$12.29 billion",
                               "Revenue $12.14 billion and margin of 34% and $12.29 billion"), text)
    assert rows is None and reasons["guidance_rows"] == "not_a_range1"


def test_low_above_high_is_dropped():
    text = f"{DEC_TEXT} Next quarter Revenue $12.29 - $12.14 billion"
    rows, reasons = _only(_row("revenue", "next_quarter", "$12.29", "$12.14 billion",
                               "Revenue $12.29 - $12.14 billion"), text)
    assert rows is None and reasons["guidance_rows"] == "low_above_high1"


def test_high_printed_before_low_is_no_range():
    rows, reasons = _only(_row("revenue", "next_quarter", "$12.29 billion", "$12.14", _Q4_REV))
    assert rows is None and reasons["guidance_rows"] == "high_not_in_evidence1"


_LOSS = ("Acme Biotech reported its third quarter. Revenue of $0.9 billion. GAAP net loss per "
         "share of $(0.15). For the fourth quarter Acme expects GAAP net loss per share of $(0.20) "
         "to $(0.10). Acme also sees GAAP net loss per share of $(0.05) to $0.05 in a later case.")


def _loss_answer(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"is_quarterly_results": True, "currency": "USD", "fiscal_period": "Q3 2026",
            "eps_gaap_diluted": {"value": -0.15, "quote": "GAAP net loss per share of $(0.15)."},
            "guidance_rows": [row]}


def test_a_loss_guided_on_both_ends_is_kept_negative():
    rows, reasons = _rows_of(_loss_answer(_row(
        "eps_gaap", "next_quarter", "$(0.20)", "$(0.10)",
        "Acme expects GAAP net loss per share of $(0.20) to $(0.10).")), _LOSS)
    assert [(r.low, r.high, r.banded) for r in rows] == [(-0.20, -0.10, True)], reasons


def test_a_loss_on_one_end_and_a_profit_on_the_other_is_dropped():
    rows, reasons = _rows_of(_loss_answer(_row(
        "eps_gaap", "next_quarter", "$(0.05)", "$0.05",
        "Acme also sees GAAP net loss per share of $(0.05) to $0.05")), _LOSS)
    assert rows is None and reasons["guidance_rows"] == "mixed_sign1"


def test_a_negative_revenue_is_dropped():
    text = f"{DEC_TEXT} Next quarter Revenue $(12.14) - $(12.29) billion"
    rows, reasons = _only(_row("revenue", "next_quarter", "$(12.14)", "$(12.29) billion",
                               "Revenue $(12.14) - $(12.29) billion"), text)
    assert rows is None and reasons["guidance_rows"] == "not_positive1"


def test_an_eps_with_a_scale_word_is_dropped():
    text = f"{DEC_TEXT} non-GAAP EPS of $3 billion to $4 billion"
    rows, reasons = _only(_row("eps_adjusted", "next_quarter", "$3 billion", "$4 billion",
                               "non-GAAP EPS of $3 billion to $4 billion"), text)
    assert rows is None and reasons["guidance_rows"] == "eps_scaled1"


def test_a_foreign_currency_is_dropped():
    text = f"{DEC_TEXT} Revenue €12.14 - €12.29 billion"
    rows, reasons = _only(_row("revenue", "next_quarter", "12.14", "12.29 billion",
                               "Revenue €12.14 - €12.29 billion"), text)
    assert rows is None and reasons["guidance_rows"] == "foreign_currency1"


def test_a_second_row_of_one_metric_and_period_is_dropped_and_the_first_kept():
    rows, reasons = _rows_of(_dec_answer([
        _row("revenue", "next_quarter", "$12.14", "$12.29 billion", _Q4_REV),
        _row("revenue", "next_quarter", "$12.14", "$12.29", _Q4_REV),
    ]))
    assert [(r.low, r.high) for r in rows] == [(12.14e9, 12.29e9)]
    assert reasons["guidance_rows"] == "duplicate1+ok1"


@pytest.mark.parametrize("nodes, reason", [
    ("Revenue $12.14 - $12.29 billion", "not_a_list1"),
    ({"metric": "revenue"}, "not_a_list1"),
    (42, "not_a_list1"),
    ([1, "x", None, []], "not_an_object4"),
    ([{"metric": "sales", "period": "next_quarter"}], "enum1"),
    ([{"metric": "revenue", "period": "next_year"}], "enum1"),
    ([{"metric": "revenue", "period": "next_quarter"}], "evidence_not_verbatim1"),
    ([{"metric": "revenue", "period": "next_quarter", "evidence": ["x"]}],
     "evidence_not_verbatim1"),
])
def test_a_garbage_answer_gives_no_rows_and_no_crash(nodes, reason):
    rows, reasons = _rows_of(_dec_answer(nodes))
    assert rows is None and reasons["guidance_rows"] == reason
    figures, _ = _verify(_dec_answer(nodes))
    assert figures.revenue == 11.6e9, "the figures stand"


def test_a_long_answer_is_read_only_to_its_bound():
    rows, reasons = _rows_of(_dec_answer(DEC_ROWS + [{"metric": "revenue"}] * 50))
    assert len(rows) == 6
    assert f"past_{efs._GUIDE_ROWS_READ}_rows1" in reasons["guidance_rows"]


def test_none_rows_is_no_rows():
    rows, reasons = _rows_of(_dec_answer(None) | {"guidance_rows": None})
    assert rows is None


# ── the pure band ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("metric, period, low, high, actual, ok", [
    ("revenue", "next_quarter", 12.14e9, 12.29e9, 11.6e9, True),
    ("revenue", "next_quarter", 12.14e9, 12.29e9, None, False),
    ("revenue", "next_quarter", 12.14e9, 12.29e9, 0.0, False),
    ("revenue", "next_quarter", 12.14e9, 12.29e9, float("nan"), False),
    ("revenue", "next_quarter", 12.14e9, 12.29e9, float("inf"), False),
    ("eps_adjusted", "full_year", 17.31, 17.33, 4.14, True),
    ("eps_gaap", "full_year", 10.63, 10.65, 4.14, True),      # the FY swap residual
    ("eps_adjusted", "next_quarter", 1.42, 1.44, 4.14, False),
    ("eps_gaap", "next_quarter", 0.20, 0.10, -0.15, False),   # a profit guided against a loss
])
def test_the_band(metric, period, low, high, actual, ok):
    assert efs.guide_in_band(metric, period, low, high, actual) is ok


# ── C2: the tag ─────────────────────────────────────────────────────────────

_PRIOR = (_guide("revenue", "full_year", 46.1e9, 46.4e9),
          _guide("eps_adjusted", "full_year", 16.67, 16.71),
          _guide("eps_gaap", "full_year", 10.21, 10.25))


@pytest.mark.parametrize("row, prior, quarter, tag", [
    (_guide("revenue", "next_quarter", 12.14e9, 12.29e9), _PRIOR, 3, "new"),
    (_guide("revenue", "next_quarter", 12.14e9, 12.29e9), None, None, "new"),
    (_guide("revenue", "full_year", 46.25e9, 46.40e9), _PRIOR, 3, "raised"),     # +0.16%
    (_guide("eps_adjusted", "full_year", 17.31, 17.33), _PRIOR, 3, "raised"),
    (_guide("eps_adjusted", "full_year", 16.0, 16.1), _PRIOR, 3, "lowered"),
    (_guide("eps_adjusted", "full_year", 16.67, 16.71), _PRIOR, 3, "maintained"),
    (_guide("eps_adjusted", "full_year", 16.68, 16.71), _PRIOR, 3, "maintained"),   # +0.03%
    (_guide("revenue", "full_year", 46.2e9, 46.35e9), _PRIOR, 2, "maintained"),    # +0.05%
    (_guide("revenue", "full_year", 46.2e9, 46.4e9), _PRIOR, 2, "raised"),         # +0.11%
    (_guide("revenue", "full_year", 46.05e9, 46.4e9), _PRIOR, 2, "maintained"),    # -0.05%
    (_guide("revenue", "full_year", 46.0e9, 46.3e9), _PRIOR, 2, "lowered"),        # -0.22%
    (_guide("revenue", "full_year", 46.25e9, 46.40e9), _PRIOR, 4, "new"),
    (_guide("revenue", "full_year", 46.25e9, 46.40e9), _PRIOR, None, None),
    (_guide("revenue", "full_year", 46.25e9, 46.40e9), None, 3, None),
    (_guide("revenue", "full_year", 46.25e9, 46.40e9), (), 3, None),
    # GAAP only with GAAP, adjusted only with adjusted.
    (_guide("eps_gaap", "full_year", 10.63, 10.65), (_PRIOR[1],), 3, None),
    (_guide("eps_gaap", "full_year", 10.63, 10.65), _PRIOR, 3, "raised"),
    # A prior next-quarter row is no full-year row.
    (_guide("revenue", "full_year", 46.25e9, 46.40e9),
     (_guide("revenue", "next_quarter", 11.42e9, 11.5e9),), 3, None),
    (_guide("eps_gaap", "full_year", -0.5, -0.4),
     (_guide("eps_gaap", "full_year", 0.0, 0.0),), 3, None),         # a prior midpoint of zero
    (_guide("eps_gaap", "full_year", -0.5, -0.4),
     (_guide("eps_gaap", "full_year", -0.8, -0.6),), 3, "raised"),   # a smaller loss
])
def test_the_tag(row, prior, quarter, tag):
    assert efs.outlook_change(row, prior, quarter) == tag


@pytest.mark.parametrize("period, quarter", [
    ("Q3 FY27", 3), ("Q3 2026", 3), ("3Q26", 3), ("third quarter of fiscal 2027", 3),
    ("Fourth Quarter", 4), ("q1", 1), (None, None), ("", None), ("FY27", None),
    ("Q3 and Q4", None), (42, None),
])
def test_the_fiscal_quarter(period, quarter):
    assert efs.fiscal_quarter_of(period) == quarter


@pytest.mark.parametrize("year_ago, quarter, labels", [
    ("Q3 '26", 3, ("Q4 '27", "FY '27")),
    ("Q3 '26", None, ("Q4 '27", "FY '27")),
    ("Q4 '26", 4, ("Q1 '28", "FY '28")),
    ("Q1 '99", 1, ("Q2 '00", "FY '00")),
    ("Q3 '26", 2, None),                  # the release's own quarter disagrees
    (None, 3, None), ("Q3 2026", 3, None), ("garbage", 3, None), ("Q5 '26", None, None),
])
def test_the_labels(year_ago, quarter, labels):
    assert els.outlook_periods(year_ago, quarter) == labels


# ── C2: finding the previous release ────────────────────────────────────────


def _submissions(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    cols = {k: [] for k in ("accessionNumber", "filingDate", "form", "items", "primaryDocument",
                            "acceptanceDateTime")}
    for r in rows:
        for k in cols:
            cols[k].append(r.get(k, ""))
    return {"filings": {"recent": cols}}


def _8k(acc: str, day: str, *, form: str = "8-K", items: str = "2.02,9.01",
        stamp: str = "") -> Dict[str, Any]:
    return {"accessionNumber": acc, "filingDate": day, "form": form, "items": items,
            "primaryDocument": f"crm-{day}.htm", "acceptanceDateTime": stamp}


_DEC_8K = _8k(DEC_ACC, "2026-12-02", stamp="2026-12-02T21:05:00.000Z")
_AUG_8K = _8k(AUG_ACC, "2026-08-26", stamp="2026-08-26T20:05:00.000Z")


def test_the_previous_release_is_found():
    found = efs.find_prior_release(_submissions([_DEC_8K, _AUG_8K]), REPORT,
                                   not_accession=DEC_ACC)
    assert (found.accession, found.filing_date) == (AUG_ACC, date(2026, 8, 26))


@pytest.mark.parametrize("day, found", [
    ("2026-10-18", True),     # 45 days
    ("2026-10-19", False),    # 44 days: too new
    ("2026-05-16", True),     # 200 days
    ("2026-05-15", False),    # 201 days: too old
    ("2026-12-02", False),    # this one
    ("2026-12-10", False),    # after it
])
def test_only_a_release_45_to_200_days_back_counts(day, found):
    data = _submissions([_DEC_8K, _8k("0001108524-26-000100", day)])
    got = efs.find_prior_release(data, REPORT, not_accession=DEC_ACC)
    assert (got is not None) is found


def test_the_newest_release_in_the_window_wins_and_only_an_item_202_8k():
    data = _submissions([
        _8k("0001108524-26-000050", "2026-05-28"),
        _8k("0001108524-26-000187", "2026-08-26"),
        _8k("0001108524-26-000200", "2026-09-10", items="5.02"),
        _8k("0001108524-26-000201", "2026-09-12", form="10-Q", items="2.02"),
        _8k("0001108524-26-000202", "2026-09-15", form="8-K/A"),
    ])
    assert efs.find_prior_release(data, REPORT).accession == "0001108524-26-000187"


@pytest.mark.parametrize("data", [None, {}, {"filings": {}}, {"filings": {"recent": []}},
                                  {"filings": {"recent": {"accessionNumber": [1]}}}, "garbage"])
def test_an_unreadable_record_finds_nothing(data):
    assert efs.find_prior_release(data, REPORT) is None


@pytest.mark.parametrize("fiscal, rows, prior_acc, wanted", [
    ("Q3 FY27", (_guide("revenue", "full_year", 1, 2),), None, True),
    ("Q4 FY27", (_guide("revenue", "full_year", 1, 2),), None, False),     # a new year
    ("FY27", (_guide("revenue", "full_year", 1, 2),), None, False),        # no quarter
    ("Q3 FY27", (_guide("revenue", "next_quarter", 1, 2),), None, False),  # nothing to compare
    ("Q3 FY27", None, None, False),
    ("Q3 FY27", (_guide("revenue", "full_year", 1, 2),), AUG_ACC, False),  # read already
])
def test_a_prior_read_is_wanted_only_when_it_can_tag_something(fiscal, rows, prior_acc, wanted):
    figures = efs.FilingFigures(accession=DEC_ACC, accepted_at=None, url=None,
                                fiscal_period=fiscal, guidance_rows=rows,
                                prior_accession=prior_acc)
    assert efs.wants_prior(figures) is wanted
    assert efs.wants_prior(None) is False


# ── the watcher: this release, then the previous one ────────────────────────

_EXHIBITS = {DEC_ACC: ("crm-q3fy27xexhibit991.htm", _DEC_HTML),
             AUG_ACC: ("crm-q2fy27xexhibit991.htm", _AUG_HTML)}


def _index(acc: str) -> str:
    name = _EXHIBITS[acc][0]
    folder = acc.replace("-", "")
    return ("<table class=\"tableFile\"><tr><th>Seq</th><th>Description</th><th>Document</th>"
            "<th>Type</th><th>Size</th></tr>"
            f"<tr><td>1</td><td>8-K</td><td><a href=\"/Archives/edgar/data/1108524/{folder}/"
            f"crm-8k.htm\">crm-8k.htm</a></td><td>8-K</td><td>30 KB</td></tr>"
            f"<tr><td>2</td><td>PRESS RELEASE</td><td><a href=\"/Archives/edgar/data/1108524/"
            f"{folder}/{name}\">{name}</a></td><td>EX-99.1</td><td>90 KB</td></tr></table>")


class _SEC:
    def __init__(self, *, throttle_prior: bool = False):
        self.calls: List[str] = []
        self.throttle_prior = throttle_prior

    async def get_submissions(self, cik):
        self.calls.append(f"sub:{cik}")
        return _submissions([_DEC_8K, _AUG_8K])

    async def get_filing_document(self, cik, acc, document):
        self.calls.append(f"doc:{acc}:{document}")
        if acc == AUG_ACC and self.throttle_prior:
            raise SECRateLimitException("429", status_code=429, retry_after=60.0)
        if document.endswith("-index.htm"):
            return _index(acc)
        name, html = _EXHIBITS[acc]
        assert document == name, document
        return html


class _Model:
    """Answers by the release date the prompt names. `fail_prior` raises on that many prior
    calls; `prior_answer` replaces the previous release's answer."""

    def __init__(self, *, fail_prior: int = 0, prior_answer: Any = None):
        self.fail_prior = fail_prior
        self.prior_answer = prior_answer
        self.tags: List[str] = []

    async def generate_json(self, prompt, **kwargs):
        self.tags.append(kwargs["usage_tag"])
        assert kwargs["response_schema"] is efs.EXTRACTION_SCHEMA
        if "Release date: 2026-08-26" in prompt:
            if self.fail_prior > 0:
                self.fail_prior -= 1
                raise RuntimeError("gemini 503")
            answer = self.prior_answer if self.prior_answer is not None else _aug_answer()
        else:
            assert "Release date: 2026-12-02" in prompt
            answer = _dec_answer()
        return {"text": json.dumps(answer), "model": "m", "tokens_used": 10}


async def _no_sleep(_s):
    return None


@pytest.fixture
def watcher(monkeypatch):
    monkeypatch.setattr(settings, "SEC_EDGAR_USER_AGENT", "Caydex test@example.com")
    monkeypatch.setattr(settings, "EARNINGS_LIVE_FILINGS_ENABLED", True)
    return efs.EarningsFilingWatcher()


_AT = datetime(2026, 12, 2, 16, 10, tzinfo=ET).astimezone(timezone.utc)
_CIKS = {"CRM": CIK}


async def _round(watcher, sec, model, delivered, at=_AT):
    async def on_prior(symbol, day, figures):
        delivered.append((symbol, day, figures))

    return await watcher.run_once(at, ["CRM"], REPORT, sec=sec, gemini=model, cik_map=_CIKS,
                                  sleep=_no_sleep, on_prior=on_prior)


def _payload_rows(figures: efs.FilingFigures) -> Optional[List[Dict[str, Any]]]:
    return els.outlook_payload("CRM", REPORT, figures, _extras(), eps=_eps(4.14),
                               revenue=_rev(11.6e9))


_EXPECTED_CRM = [
    {"metric": "revenue", "period": "next_quarter", "label": "Q4 '27 revenue",
     "low": 12.14e9, "high": 12.29e9, "change": "new", "prior_low": None, "prior_high": None},
    {"metric": "revenue", "period": "full_year", "label": "FY '27 revenue",
     "low": 46.25e9, "high": 46.40e9, "change": "raised",
     "prior_low": 46.1e9, "prior_high": 46.4e9},
    {"metric": "eps_adjusted", "period": "next_quarter", "label": "Q4 '27 EPS",
     "low": 3.39, "high": 3.41, "change": "new", "prior_low": None, "prior_high": None},
    {"metric": "eps_adjusted", "period": "full_year", "label": "FY '27 EPS",
     "low": 17.31, "high": 17.33, "change": "raised", "prior_low": 16.67, "prior_high": 16.71},
]


@pytest.mark.asyncio
async def test_salesforce_end_to_end_the_four_rows_and_their_tags(watcher):
    sec, model, delivered = _SEC(), _Model(), []
    found = await _round(watcher, sec, model, delivered)
    figures = found["CRM"]
    assert figures.revenue == 11.6e9 and len(figures.guidance_rows) == 6
    # This report's figures first, then the previous release: one extra call, its own tag.
    assert model.tags == ["earnings_live_extract", "earnings_live_extract_prior"]
    assert sec.calls.count(f"sub:{CIK}") == 1, "the prior is found in the record already read"
    ((symbol, day, with_prior),) = delivered
    assert (symbol, day, with_prior.prior_accession) == ("CRM", REPORT, AUG_ACC)
    assert {(r.metric, r.low, r.high) for r in with_prior.prior_guidance_rows} >= {
        ("revenue", 46.1e9, 46.4e9), ("eps_adjusted", 16.67, 16.71)}
    assert watcher._watch[("CRM", REPORT)].figures == with_prior
    assert _payload_rows(with_prior) == _EXPECTED_CRM
    # Never read twice in this process.
    again: List[Any] = []
    later = datetime(2026, 12, 2, 16, 40, tzinfo=ET).astimezone(timezone.utc)
    await _round(watcher, sec, model, again, at=later)
    assert again == [] and len(model.tags) == 2


@pytest.mark.asyncio
async def test_before_the_prior_read_the_rows_show_untagged(watcher):
    sec, model, delivered = _SEC(), _Model(fail_prior=1), []
    found = await _round(watcher, sec, model, delivered)
    rows = _payload_rows(found["CRM"])
    assert [(r["label"], r["change"]) for r in rows] == [
        ("Q4 '27 revenue", "new"), ("FY '27 revenue", None), ("Q4 '27 EPS", "new"),
        ("FY '27 EPS", None)]
    assert all(r["prior_low"] is None and r["prior_high"] is None for r in rows)


@pytest.mark.asyncio
async def test_a_failed_prior_read_keeps_the_figures_and_is_tried_three_times(watcher, caplog):
    caplog.set_level(logging.WARNING, logger=efs.__name__)
    sec, model, delivered = _SEC(), _Model(fail_prior=99), []
    found = await _round(watcher, sec, model, delivered)
    assert found["CRM"].revenue == 11.6e9 and len(found["CRM"].guidance_rows) == 6
    for minute in (20, 30, 40):
        await _round(watcher, sec, model, delivered,
                     at=datetime(2026, 12, 2, 16, minute, tzinfo=ET).astimezone(timezone.utc))
    assert model.tags.count("earnings_live_extract_prior") == efs._PRIOR_MAX_TRIES
    assert model.tags.count("earnings_live_extract") == 1
    # Given up: settled with nothing, so no restart reads it again, and no tag from it.
    ((_, _, settled),) = delivered
    assert settled.prior_accession == efs.PRIOR_ACCESSION_NONE
    assert settled.prior_guidance_rows == () and not efs.wants_prior(settled)
    held = watcher._watch[("CRM", REPORT)].figures
    assert held == settled
    assert [r["change"] for r in _payload_rows(held)] == ["new", None, "new", None]
    messages = [r.getMessage() for r in caplog.records]
    assert sum("result=prior_failed" in m for m in messages) == efs._PRIOR_MAX_TRIES
    assert any("result=prior_gave_up" in m and "sym=CRM" in m for m in messages)
    assert not watcher.has_prior_waiting(REPORT)


@pytest.mark.asyncio
async def test_a_throttled_prior_read_parks_the_watcher_and_keeps_the_figures(watcher):
    sec, model, delivered = _SEC(throttle_prior=True), _Model(), []
    found = await _round(watcher, sec, model, delivered)
    assert found["CRM"].revenue == 11.6e9
    assert model.tags == ["earnings_live_extract"] and delivered == []
    assert watcher._parked_until > 0 and watcher.has_prior_waiting(REPORT)


@pytest.mark.asyncio
async def test_a_previous_release_with_no_guide_settles_with_no_tag(watcher):
    no_rows = _aug_answer()
    del no_rows["guidance_rows"]
    sec, model, delivered = _SEC(), _Model(prior_answer=no_rows), []
    await _round(watcher, sec, model, delivered)
    ((_, _, figures),) = delivered
    assert figures.prior_guidance_rows == () and figures.prior_accession == AUG_ACC
    assert [r["change"] for r in _payload_rows(figures)] == ["new", None, "new", None]


@pytest.mark.asyncio
async def test_a_previous_release_that_is_garbage_is_tried_again(watcher):
    sec, model, delivered = _SEC(), _Model(prior_answer={"oops": True}), []
    await _round(watcher, sec, model, delivered)
    assert delivered == [] and watcher.has_prior_waiting(REPORT)


@pytest.mark.asyncio
async def test_a_prior_row_its_own_actual_cannot_measure_is_not_kept(watcher, caplog):
    caplog.set_level(logging.WARNING, logger=efs.__name__)
    unmeasured = _aug_answer()
    del unmeasured["revenue"], unmeasured["eps_adjusted_diluted"], unmeasured["eps_gaap_diluted"]
    sec, model, delivered = _SEC(), _Model(prior_answer=unmeasured), []
    await _round(watcher, sec, model, delivered)
    ((_, _, figures),) = delivered
    assert figures.prior_guidance_rows == ()
    assert any("prior_no_actual" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_fiscal_q4_report_reads_no_prior(watcher, monkeypatch):
    sec, model, delivered = _SEC(), _Model(), []
    real = _dec_answer

    def q4(rows=None, **overrides):
        return real(rows, **{"fiscal_period": "Q4 FY27", **overrides})

    monkeypatch.setitem(globals(), "_dec_answer", q4)
    found = await _round(watcher, sec, model, delivered)
    assert found["CRM"].fiscal_period == "Q4 FY27"
    assert model.tags == ["earnings_live_extract"] and not watcher.has_prior_waiting(REPORT)


# ── C3: the payload ─────────────────────────────────────────────────────────


def _figures(rows=None, prior=None, *, fiscal="Q3 FY27", prior_acc=None) -> efs.FilingFigures:
    return efs.FilingFigures(accession=DEC_ACC, accepted_at=None, url="https://www.sec.gov/x",
                             revenue=11.6e9, eps_adjusted=4.14, eps_gaap=2.47,
                             fiscal_period=fiscal, guidance_rows=rows,
                             prior_guidance_rows=prior, prior_accession=prior_acc)


_ALL = (_guide("revenue", "next_quarter", 12.14e9, 12.29e9),
        _guide("eps_adjusted", "next_quarter", 3.39, 3.41),
        _guide("eps_gaap", "next_quarter", 1.42, 1.44),
        _guide("revenue", "full_year", 46.25e9, 46.40e9),
        _guide("eps_adjusted", "full_year", 17.31, 17.33),
        _guide("eps_gaap", "full_year", 10.63, 10.65))


def test_the_payload_from_stored_rows_is_the_four_rows():
    assert _payload_rows(_figures(_ALL, _PRIOR, prior_acc=AUG_ACC)) == _EXPECTED_CRM


def test_no_rows_is_none_never_an_empty_list():
    assert _payload_rows(_figures(None)) is None
    assert _payload_rows(_figures(())) is None


def test_a_gaap_row_shows_only_where_no_adjusted_row_is():
    rows = (_guide("eps_gaap", "next_quarter", 1.42, 1.44), _ALL[4])
    out = _payload_rows(_figures(rows, _PRIOR, prior_acc=AUG_ACC))
    assert [(r["metric"], r["label"], r["change"]) for r in out] == [
        ("eps_gaap", "Q4 '27 EPS (GAAP)", "new"), ("eps_adjusted", "FY '27 EPS", "raised")]


def test_labels_fall_back_when_the_quarter_cannot_be_named():
    for extras in (None, _extras(None), _extras("garbage"), _extras("Q2 '26")):
        out = els.outlook_payload("CRM", REPORT, _figures(_ALL, _PRIOR, prior_acc=AUG_ACC),
                                  extras, eps=_eps(4.14), revenue=_rev(11.6e9))
        assert [r["label"] for r in out] == ["Next quarter revenue", "Full-year revenue",
                                             "Next quarter EPS", "Full-year EPS"]


def test_a_quarter_the_tab_contradicts_tags_no_full_year_row():
    out = els.outlook_payload("CRM", REPORT, _figures(_ALL, _PRIOR, prior_acc=AUG_ACC),
                              _extras("Q2 '26"), eps=_eps(4.14), revenue=_rev(11.6e9))
    assert [r["change"] for r in out] == ["new", None, "new", None]


def test_a_fiscal_q4_full_year_guide_is_new():
    out = els.outlook_payload("CRM", REPORT, _figures(_ALL, _PRIOR, fiscal="Q4 FY27"),
                              _extras("Q4 '26"), eps=_eps(4.14), revenue=_rev(11.6e9))
    assert [(r["label"], r["change"]) for r in out] == [
        ("Q1 '28 revenue", "new"), ("FY '28 revenue", "new"), ("Q1 '28 EPS", "new"),
        ("FY '28 EPS", "new")]


def test_an_unbanded_row_is_measured_against_the_record(caplog):
    caplog.set_level(logging.WARNING, logger=els.__name__)
    unbanded = (_guide("revenue", "next_quarter", 12.14e9, 12.29e9, banded=False),
                _guide("eps_adjusted", "next_quarter", 3.39, 3.41, banded=False))
    figures = _figures(unbanded)
    shown = els.outlook_payload("CRM", REPORT, figures, _extras(), eps=_eps(4.14),
                                revenue=_rev(11.6e9))
    assert [r["metric"] for r in shown] == ["revenue", "eps_adjusted"]
    # No actual on the record: no row.
    assert els.outlook_payload("CRM", REPORT, figures, _extras(), eps=_eps(None),
                               revenue=_rev(None)) is None
    # An EPS of the other basis measures nothing.
    shown = els.outlook_payload("CRM", REPORT, figures, _extras(),
                                eps=_eps(2.47, els.BASIS_GAAP), revenue=_rev(11.6e9))
    assert [r["metric"] for r in shown] == ["revenue"]
    # Out of the band of the record's actual.
    assert els.outlook_payload("CRM", REPORT, figures, _extras(), eps=_eps(40.0),
                               revenue=_rev(1e9)) is None
    assert any("out_of_band_record" in r.getMessage() for r in caplog.records)


def test_the_payload_validates_and_the_sentence_stays():
    snap = SimpleNamespace(
        eps=_eps(4.14), revenue=_rev(11.6e9), status=els.STATUS_REPORTED, preliminary=False,
        checked_at=None, filing=_figures(_ALL, _PRIOR, prior_acc=AUG_ACC), poll_seconds=None,
        company_name="Salesforce, Inc.", live_label=False)
    payload = els.live_payload("CRM", REPORT, snap, company_name=None, eps_estimate=None,
                               revenue_estimate=None, extras=_extras(), today=REPORT)
    assert payload["outlook"] == _EXPECTED_CRM
    response = EarningsLiveResponse.model_validate(payload)
    assert [r.change for r in response.outlook] == ["new", "raised", "new", "raised"]
    assert response.guidance is None, "the old sentence field is untouched (none here)"
    dumped = json.loads(response.model_dump_json())
    assert set(dumped["outlook"][0]) == {"metric", "period", "label", "low", "high", "change",
                                         "prior_low", "prior_high"}

    snap.filing = _figures(None)
    payload = els.live_payload("CRM", REPORT, snap, company_name=None, eps_estimate=None,
                               revenue_estimate=None, extras=_extras(), today=REPORT)
    assert payload["outlook"] is None
    assert EarningsLiveResponse.model_validate(payload).outlook is None


def test_a_payload_with_no_filing_has_no_outlook():
    payload = els.live_payload("CRM", REPORT, None, company_name=None, eps_estimate=3.85,
                               revenue_estimate=11.5e9, extras=None, today=REPORT)
    assert payload["outlook"] is None
    assert EarningsLiveResponse.model_validate(payload).outlook is None


# ── C3: the table ───────────────────────────────────────────────────────────

_AT_KEPT = datetime(2026, 12, 2, 21, 12, tzinfo=timezone.utc)


@pytest.fixture
def cache(monkeypatch) -> FilingCache:
    held = FilingCache()
    monkeypatch.setattr("app.database.get_supabase", lambda: held)
    return held


@pytest.fixture
def table_217(monkeypatch):
    monkeypatch.setattr(_filing_cache_fake, "COLUMNS",
                        COLUMNS | set(els._FILING_CACHE_GUIDE_COLUMNS))


def _full() -> efs.FilingFigures:
    return efs.FilingFigures(accession=DEC_ACC, accepted_at=_AT_KEPT, url="https://www.sec.gov/x",
                             revenue=11.6e9, eps_adjusted=4.14, eps_gaap=2.47,
                             fiscal_period="Q3 FY27", revenue_rounding=5e7, eps_rounding=0.005,
                             guidance_rows=_ALL, prior_guidance_rows=_PRIOR,
                             prior_accession=AUG_ACC)


def test_the_migration_adds_exactly_the_three_columns():
    sql = (Path(__file__).resolve().parents[1] / "database" / "migrations"
           / "217_earnings_filing_guidance_rows.sql").read_text(encoding="utf-8")
    body = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    added = set()
    for name in els._FILING_CACHE_GUIDE_COLUMNS:
        assert (f"ADD COLUMN IF NOT EXISTS {name}" in " ".join(body.split())), name
        added.add(name)
    assert added == {"guidance_rows", "prior_guidance_rows", "prior_accession"}
    assert "DROP" not in body.upper() and "efs" not in body


@pytest.mark.asyncio
async def test_the_rows_and_the_prior_survive_the_table(cache, table_217):
    full = _full()
    await els._store_filing(els.filing_cache_row("crm", REPORT, full, _AT_KEPT))
    (written,) = cache.writes
    assert set(written) == _filing_cache_fake.COLUMNS
    (held,) = await els._read_held_filings([REPORT])
    assert held.figures == full
    assert all(type(r.low) is float for r in held.figures.guidance_rows)


@pytest.mark.asyncio
async def test_a_filing_with_no_rows_writes_only_the_209_columns(cache):
    plain = efs.FilingFigures(accession=DEC_ACC, accepted_at=_AT_KEPT, url="https://www.sec.gov/x",
                              revenue=11.6e9, revenue_rounding=5e7)
    await els._store_filing(els.filing_cache_row("CRM", REPORT, plain, _AT_KEPT))
    (written,) = cache.writes
    assert not set(written) & set(els._FILING_CACHE_GUIDE_COLUMNS)


@pytest.mark.asyncio
async def test_before_migration_217_the_write_keeps_the_rest_and_says_why(cache, caplog):
    caplog.set_level(logging.WARNING, logger=els.__name__)
    await els._store_filing(els.filing_cache_row("CRM", REPORT, _full(), _AT_KEPT))
    (written,) = cache.writes
    assert set(written) <= COLUMNS and written["revenue"] == 11.6e9
    assert any("is migration 217 applied?" in r.getMessage() for r in caplog.records)
    (held,) = await els._read_held_filings([REPORT])
    assert held.figures.revenue == 11.6e9
    assert held.figures.guidance_rows is None and held.figures.prior_accession is None


@pytest.mark.asyncio
async def test_a_row_from_before_migration_217_reads_back_whole(cache, table_217):
    plain = efs.FilingFigures(accession=DEC_ACC, accepted_at=_AT_KEPT, url="https://www.sec.gov/x",
                              revenue=11.6e9, revenue_rounding=5e7)
    row = els.filing_cache_row("CRM", REPORT, plain, _AT_KEPT)
    cache.hold(row)          # no 217 key at all: NULL in each column
    (held,) = await els._read_held_filings([REPORT])
    assert held.figures == plain


@pytest.mark.asyncio
async def test_a_malformed_stored_row_entry_costs_only_itself(cache, table_217, caplog):
    caplog.set_level(logging.WARNING, logger=els.__name__)
    row = els.filing_cache_row("CRM", REPORT, _full(), _AT_KEPT)
    good = row["guidance_rows"][0]
    row["guidance_rows"] = [good, {"metric": "sales", "period": "full_year", "low": 1, "high": 2},
                            {**good, "low": "12"}, {**good, "low": 3.0, "high": 1.0},
                            {**good, "banded": "yes"}, {**good, "low": True}, "x", None]
    row["prior_guidance_rows"] = {"not": "a list"}
    cache.hold(row)
    (held,) = await els._read_held_filings([REPORT])
    assert held.figures.guidance_rows == (_ALL[0],)
    assert held.figures.prior_guidance_rows == (), "read but unreadable: settled, no tag"
    assert held.figures.revenue == 11.6e9
    assert sum("malformed — dropped" in r.getMessage() for r in caplog.records) == 7


def test_a_prior_accession_with_null_rows_reads_as_settled_with_none():
    row = els.filing_cache_row("CRM", REPORT, _full(), _AT_KEPT)
    row["prior_guidance_rows"] = None
    held = els.held_filing_from(row)
    assert held.figures.prior_guidance_rows == () and held.figures.prior_accession == AUG_ACC


@pytest.fixture(autouse=True)
def _outlook_table_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test here is about the table, so its switch is on whatever the environment says;
    the switch's OFF state is pinned in `test_earnings_live_outlook_switch.py`."""
    from app.config import settings as _settings
    monkeypatch.setattr(_settings, "EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED", True)


# ── "No outlook" (owner 2026-12-07: "A short note (Recommended)") ───────────────────────────────
# The sheet says "No revenue or EPS outlook we could confirm in the release." only when the SERVER
# says the release was read and gave no outlook that verified: the 2026-12-07 review found the
# phone, deciding alone, claiming none while a verified row waited for FMP's actual.


def _payload_of(filing: Optional[efs.FilingFigures], *, eps=4.14, rev=11.6e9,
                status=els.STATUS_REPORTED) -> Dict[str, Any]:
    snap = SimpleNamespace(
        eps=_eps(eps), revenue=_rev(rev), status=status, preliminary=False, checked_at=None,
        filing=filing, poll_seconds=None, company_name="Toll Brothers, Inc.", live_label=False)
    return els.live_payload("TOL", REPORT, snap, company_name=None, eps_estimate=None,
                            revenue_estimate=None, extras=_extras(), today=REPORT)


def _read_with(rows=None, guidance=None) -> efs.FilingFigures:
    return efs.FilingFigures(accession=DEC_ACC, accepted_at=None, url="https://www.sec.gov/x",
                             guidance=guidance, guidance_rows=rows)


def test_a_release_read_with_no_outlook_says_so_and_validates():
    payload = _payload_of(_read_with())
    assert payload["no_outlook"] is True and payload["outlook"] is None
    response = EarningsLiveResponse.model_validate(payload)
    assert response.no_outlook is True
    assert json.loads(response.model_dump_json())["no_outlook"] is True


@pytest.mark.parametrize("filing", [
    None,
    _read_with(guidance="We expect revenue of $3.4 billion for the first quarter."),
    _read_with(rows=_ALL),
], ids=["no_release_read", "a_sentence", "rows_on_the_table"])
def test_no_note_without_a_read_release_or_with_an_outlook(filing):
    payload = _payload_of(filing)
    assert payload["no_outlook"] is False
    assert EarningsLiveResponse.model_validate(payload).no_outlook is False


def test_no_note_while_a_verified_row_waits_for_fmps_actual():
    """The review's case: no figure of the release verified, its rows unbanded, FMP not in yet. The
    table has nothing to draw (`outlook_payload` drops each row, `no_actual`) and the next poll after
    FMP's fill draws it, so the sheet must not claim there is none meanwhile."""
    unbanded = (_guide("revenue", "next_quarter", 12.14e9, 12.29e9, banded=False),)
    payload = _payload_of(_read_with(rows=unbanded), eps=None, rev=None, status=els.STATUS_LIVE)
    assert payload["outlook"] is None and payload["no_outlook"] is False
    filled = _payload_of(_read_with(rows=unbanded))
    assert filled["outlook"] and filled["no_outlook"] is False


def test_no_note_when_the_table_is_switched_off(monkeypatch):
    monkeypatch.setattr(settings, "EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED", False)
    payload = _payload_of(_read_with(rows=_ALL))
    assert payload["outlook"] is None and payload["no_outlook"] is False
    assert _payload_of(_read_with())["no_outlook"] is True


def test_a_restored_release_with_no_outlook_still_says_so(table_217):
    """A row kept with NULL rows (migration 217's columns there) is a release that had none: the
    note survives a restart, like the link it sits above."""
    row = els.filing_cache_row("TOL", REPORT, _read_with(), _AT_KEPT)
    assert row["guidance_rows"] is None
    held = els.held_filing_from(row)
    assert _payload_of(held.figures)["no_outlook"] is True
    kept = els.held_filing_from(els.filing_cache_row("TOL", REPORT, _read_with(rows=_ALL), _AT_KEPT))
    assert _payload_of(kept.figures)["no_outlook"] is False


def test_a_late_reads_stripped_figures_keep_the_flag_true():
    """A late or catch-up read keeps the outlook and the link alone (`_outlook_and_link_only`): a
    release with none still says so."""
    stripped = els._outlook_and_link_only(_figures(None))
    assert not stripped.has_figures
    assert _payload_of(stripped)["no_outlook"] is True


def _payload_on(filing: efs.FilingFigures, eps: els.LiveMetric, revenue: els.LiveMetric, *,
                preliminary: bool = False) -> Dict[str, Any]:
    snap = SimpleNamespace(
        eps=eps, revenue=revenue, status=els.STATUS_REPORTED, preliminary=preliminary,
        checked_at=None, filing=filing, poll_seconds=None, company_name="Toll Brothers, Inc.",
        live_label=False)
    return els.live_payload("TOL", REPORT, snap, company_name=None, eps_estimate=None,
                            revenue_estimate=None, extras=_extras(), today=REPORT)


@pytest.mark.parametrize("rows,eps,revenue", [
    # A GAAP-only EPS guide its release's own GAAP EPS could not measure, beside FMP's adjusted
    # EPS: the table can measure it on no basis the sheet will ever show.
    ((_guide("eps_gaap", "full_year", 10.63, 10.65, banded=False),),
     _eps(4.14), _rev(11.6e9)),
    # A revenue guide FMP's confirmed revenue puts out of band (`out_of_band_record`).
    ((_guide("revenue", "next_quarter", 1.0e9, 1.1e9, banded=False),),
     _eps(4.14), _rev(11.6e9)),
], ids=["gaap_guide_beside_adjusted_eps", "out_of_band_of_the_confirmed_record"])
def test_a_held_row_that_can_never_be_drawn_still_gives_the_note(rows, eps, revenue):
    """The fix-pass review of 2026-12-07: a held row kept the note off for good while the table
    dropped it on every poll, so the sheet showed no Outlook and no note, the very state the note
    exists to end. Once the figures are final, a row the table could not draw never will be."""
    payload = _payload_on(_read_with(rows=rows), eps, revenue)
    assert payload["outlook"] is None and payload["guidance"] is None
    assert payload["no_outlook"] is True
    assert EarningsLiveResponse.model_validate(payload).no_outlook is True


@pytest.mark.parametrize("eps,revenue,preliminary", [
    # The release's own GAAP EPS stands (preliminary): FMP's adjusted figure, still to come, may
    # measure the adjusted guide.
    (_eps(3.80, basis=els.BASIS_GAAP), _rev(11.6e9), True),
    # FMP's EPS held by a guard: the figure the row is measured against may still move.
    (els.LiveMetric(None, actual=None, basis=els.BASIS_ADJUSTED, checking=True), _rev(11.6e9),
     False),
    # No EPS yet at all.
    (_eps(None), _rev(11.6e9), False),
], ids=["preliminary", "eps_checking", "eps_not_in"])
def test_a_held_row_that_may_still_be_drawn_keeps_the_note_off(eps, revenue, preliminary):
    rows = (_guide("eps_adjusted", "full_year", 17.31, 17.33, banded=False),)
    payload = _payload_on(_read_with(rows=rows), eps, revenue, preliminary=preliminary)
    assert payload["outlook"] is None, "nothing to draw yet"
    assert payload["no_outlook"] is False


def test_a_read_with_no_outlook_says_so_while_preliminary_too():
    """The release's own figures stand (preliminary) and it holds no outlook at all: nothing about
    that can change when FMP confirms the figures (the release is read once), so the note shows
    now, like a table or a sentence would."""
    payload = _payload_on(_read_with(), _eps(3.80, basis=els.BASIS_GAAP), _rev(11.6e9),
                          preliminary=True)
    assert payload["preliminary"] is True and payload["no_outlook"] is True


def test_a_drawn_row_is_never_a_note():
    rows = (_guide("eps_adjusted", "full_year", 17.31, 17.33, banded=False),)
    payload = _payload_on(_read_with(rows=rows), _eps(4.14), _rev(11.6e9))
    assert payload["outlook"] and payload["no_outlook"] is False
