"""Findings of the replay over 37 real releases (2026-12-03, `scripts/earnings_outlook_replay.py`,
owner: "Yes, switch + replay"). Every one of the 57 rows the table would have shown was checked by
hand against its release: no wrong number, metric, period, basis or scale, but three rows showed a
guide of "plus or minus" as one exact figure (AMAT "Total revenue $ 11,100 +/- $ 500" as $11.10B,
"Non-GAAP diluted EPS $ 4.35 +/- $ 0.20" as $4.35; AMD "approximately $17 billion, plus or minus
3%" as $17B). A single figure followed by its band is now refused (`plus_minus_as_single`): a
blank row beats one that hides the band. The wording below is the releases' own, its figures
moved to fit the CRM fixture's actuals ($11.6B revenue, $4.14 adjusted EPS)."""

from __future__ import annotations

import pytest

import app.services.earnings_filing_service as efs

from test_earnings_live_outlook import DEC_TEXT, _dec_answer, _row, _rows_of

_AMAT_REV = "Total revenue $ 12,100 +/- $ 500"
_AMAT_EPS = "Non-GAAP diluted EPS $ 4.35 +/- $ 0.20"
_AMD_REV = ("For the fourth quarter of 2026, Acme expects revenue to be approximately $12 billion, "
            "plus or minus 3%.")
_NVDA_REV = "Revenue is expected to be $12.0 billion, plus or minus 3%."
_PLUS_SIGN = "Revenue is expected to be $12.0 billion ± 2%."
_PAREN = "Revenue of $12.0 billion (plus or minus 2%) is expected."
_POINT = "Acme expects fourth quarter revenue of approximately $12.0 billion."
_POINT_GROWTH = "Acme expects fourth quarter revenue of $12.0 billion, up 4% Y/Y."

# An evidence opening on "Revenue" is read with the release's word in front of it (the `segment`
# check), so each such line follows an outlook heading, as in a release.
_TEXT = " ".join([DEC_TEXT, _AMAT_REV, _AMAT_EPS, _AMD_REV, "Outlook:", _NVDA_REV, "Outlook:",
                  _PLUS_SIGN, "Outlook:", _PAREN, _POINT, _POINT_GROWTH])


def _one(metric: str, low: str, high: str, evidence: str):
    return _rows_of(_dec_answer([_row(metric, "next_quarter", low, high, evidence)]), _TEXT)


@pytest.mark.parametrize("metric, low, evidence", [
    ("revenue", "$ 12,100", _AMAT_REV),
    ("eps_adjusted", "$ 4.35", _AMAT_EPS),
    ("revenue", "$12 billion", _AMD_REV),
    ("revenue", "$12.0 billion", _NVDA_REV),
    ("revenue", "$12.0 billion", _PLUS_SIGN),
    ("revenue", "$12.0 billion", _PAREN),
])
def test_a_figure_with_its_band_behind_it_is_no_single_guide(metric, low, evidence):
    rows, reasons = _one(metric, low, low, evidence)
    assert rows is None, rows
    assert "plus_minus_as_single" in reasons["guidance_rows"], reasons


@pytest.mark.parametrize("evidence", [_POINT, _POINT_GROWTH])
def test_a_single_figure_with_no_band_still_reads(evidence):
    rows, reasons = _one("revenue", "$12.0 billion", "$12.0 billion", evidence)
    assert rows is not None, reasons
    assert [(r.low, r.high) for r in rows] == [(12.0e9, 12.0e9)]


def test_a_printed_range_is_untouched():
    rows, reasons = _rows_of(_dec_answer(), _TEXT)
    assert reasons["guidance_rows"] == "ok6"


@pytest.mark.parametrize("tail, band", [
    (" +/- $ 500", True), (" +/- 5%", True), (" billion, plus or minus 3%", True),
    (" ± $0.09", True), (" +/– $0.09", True), (" (plus or minus 2%)", True),
    (" plus/minus 2%", True),
    (" - $12.29 billion", False), (" billion, up 3%", False), (" to $3.41", False),
    (" billion. Plus, margins", False), (" billion and minus items", False),
])
def test_the_band_pattern(tail, band):
    text = "$12.0" + tail
    tok = efs._numbers_in(text)[0]
    assert (efs._GUIDE_PLUS_MINUS_RE.match(text, tok.end) is not None) is band
