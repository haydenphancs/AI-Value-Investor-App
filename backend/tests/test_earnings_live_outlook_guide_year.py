"""The Outlook table's full-year row must be the year the release guides (review 2026-12-03).

Found before the first push of the guide table: a release can print two years' guides ("For
full year 2026 ... For full year 2027 ..."), and nothing checked which one the model returned as
`full_year`. Next year's range was kept, shown under this year's label ("FY '26 EPS") and
tagged Raised against last quarter's guide of this year: a wrong number on the sheet. The year
is now read from the release's own words (`release_quarter_year`) and every full-year row's own
passage must name it, or no year at all (`guide_year_problem`). The degraded answer is a blank
row, never a guess.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Dict, List, Optional

import pytest

from app.services import earnings_filing_service as efs
from app.services import earnings_live_service as els


def _row(metric: str, period: str, low: str, high: str, evidence: str) -> Dict[str, Any]:
    return {"metric": metric, "period": period, "low": low, "high": high, "evidence": evidence}


_FY26 = "For full year 2026, the company narrows its GAAP diluted EPS guidance to $3.80 to $3.90."
_FY27 = "For full year 2027, the company expects GAAP diluted EPS of $4.05 to $4.15."

#: A calendar-year company's Q3 release that prints this year's AND next year's guide.
TWO_YEARS = (
    "Acme Corp Reports Third Quarter 2026 Results. Third quarter 2026 GAAP diluted EPS of $1.20. "
    "Compared with the third quarter of 2025, revenue grew 8%. Outlook. "
    f"{_FY26} {_FY27}"
)


def _rows(text: str, rows: List[Dict[str, Any]], fiscal_period: Any = "Q3 2026"):
    answer: Dict[str, Any] = {"is_quarterly_results": True, "currency": "USD",
                              "guidance_rows": rows}
    if fiscal_period is not None:
        answer["fiscal_period"] = fiscal_period
    figures, reasons = efs.verify_extraction(answer, text, accession="0000000000-26-000001",
                                             accepted_at=None, url="u", symbol="ACME")
    kept = [(r.metric, r.period, r.low, r.high) for r in (figures.guidance_rows or ())] \
        if figures is not None else []
    return kept, reasons.get("guidance_rows")


# ── The bug: next year's guide as this year's ───────────────────────

def test_next_years_guide_is_never_kept_as_this_years():
    kept, reasons = _rows(TWO_YEARS, [_row("eps_gaap", "full_year", "$4.05", "$4.15", _FY27)])
    assert kept == []
    assert reasons == "guide_year_later1"


def test_this_years_guide_is_kept_beside_next_years():
    kept, _ = _rows(TWO_YEARS, [_row("eps_gaap", "full_year", "$3.80", "$3.90", _FY26)])
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]


def test_next_year_offered_first_does_not_block_this_year_as_a_duplicate():
    kept, reasons = _rows(TWO_YEARS, [
        _row("eps_gaap", "full_year", "$4.05", "$4.15", _FY27),
        _row("eps_gaap", "full_year", "$3.80", "$3.90", _FY26),
    ])
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]
    assert "duplicate" not in reasons


def test_the_dropped_row_is_logged_with_its_reason(caplog):
    with caplog.at_level(logging.WARNING):
        _rows(TWO_YEARS, [_row("eps_gaap", "full_year", "$4.05", "$4.15", _FY27)])
    assert any("sym=ACME" in r.getMessage() and "dropped=guide_year_later" in r.getMessage()
               for r in caplog.records)


def test_the_sheet_never_shows_or_tags_next_years_range():
    """End to end: the row the bug kept would have been labelled this year and tagged Raised."""
    kept, _ = _rows(TWO_YEARS, [_row("eps_gaap", "full_year", "$4.05", "$4.15", _FY27)])
    assert kept == []
    prior = (efs.GuideRow("eps_gaap", "full_year", 3.75, 3.85, True),)
    wrong = efs.GuideRow("eps_gaap", "full_year", 4.05, 4.15, True)
    # What the old code would have tagged it: the reason the row must never reach the sheet.
    assert efs.outlook_change(wrong, prior, 3) == efs.OUTLOOK_RAISED


# ── Q4: the guide is for the NEXT year ──────────────────────────────

_Q4_TEXT = (
    "Acme Reports Fourth Quarter and Fiscal Year 2026 Results. Fourth quarter fiscal 2026 GAAP "
    "diluted EPS of $1.20. Fiscal 2027 Outlook. For fiscal 2027, Acme expects GAAP diluted EPS "
    "of $4.05 to $4.15."
)
_Q4_EVIDENCE = "For fiscal 2027, Acme expects GAAP diluted EPS of $4.05 to $4.15."


def test_a_q4_release_guides_the_next_year():
    kept, _ = _rows(_Q4_TEXT, [_row("eps_gaap", "full_year", "$4.05", "$4.15", _Q4_EVIDENCE)],
                    fiscal_period="Q4")
    assert kept == [("eps_gaap", "full_year", 4.05, 4.15)]


def test_a_q4_row_of_the_year_just_ended_is_dropped():
    text = _Q4_TEXT + " For fiscal 2026, Acme earned GAAP diluted EPS of $3.70 to $3.71."
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$3.70", "$3.71",
                                      "For fiscal 2026, Acme earned GAAP diluted EPS of $3.70 to "
                                      "$3.71.")], fiscal_period="Q4")
    assert kept == []
    assert reasons == "guide_year_other1"


# ── What must still be kept ─────────────────────────────────────────

def test_a_row_naming_no_year_is_kept():
    text = ("Acme Reports Third Quarter 2026 Results. Outlook. The company expects GAAP diluted "
            "EPS of $3.80 to $3.90 for the full year.")
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$3.80", "$3.90",
                                "The company expects GAAP diluted EPS of $3.80 to $3.90 for the "
                                "full year.")])
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]


def test_a_retailers_year_ending_in_the_next_calendar_year_is_kept():
    """A fiscal year named by the year it starts in ENDS on a date of the next: a date's year is
    no period."""
    evidence = ("For fiscal 2026 ending January 30, 2027, the company expects GAAP diluted EPS of "
                "$11.70 to $11.80.")
    text = f"Acme Reports Third Quarter 2026 Results. Outlook. {evidence}"
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$11.70", "$11.80", evidence)],
                    fiscal_period="Q3")
    assert kept == [("eps_gaap", "full_year", 11.70, 11.80)]


def test_an_earlier_year_named_as_a_comparison_is_kept():
    evidence = ("For full year 2026, the company expects GAAP diluted EPS of $3.80 to $3.90, up "
                "from $3.20 in 2025.")
    text = f"Acme Reports Third Quarter 2026 Results. Outlook. {evidence}"
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$3.80", "$3.90", evidence)])
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]


def test_the_fiscal_year_comes_from_the_release_when_the_model_names_none():
    """CRM's real answer said only "Q3": the release's "Third Quarter Fiscal 2027" decides."""
    evidence = "Salesforce now expects full year FY27 GAAP diluted EPS of $10.63 to $10.65."
    text = ("Salesforce Delivers Record Third Quarter Fiscal 2027 Results. Compared with the "
            f"third quarter of fiscal 2026, revenue grew. Guidance. {evidence}")
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$10.63", "$10.65", evidence)],
                    fiscal_period="Q3")
    assert kept == [("eps_gaap", "full_year", 10.63, 10.65)]


def test_a_next_quarter_row_is_not_year_checked():
    evidence = "For the first quarter of 2027, the company expects GAAP diluted EPS of $1.00 to $1.10."
    text = f"Acme Reports Fourth Quarter 2026 Results. Outlook. {evidence}"
    kept, _ = _rows(text, [_row("eps_gaap", "next_quarter", "$1.00", "$1.10", evidence)],
                    fiscal_period="Q4 2026")
    assert kept == [("eps_gaap", "next_quarter", 1.00, 1.10)]


# ── Fail closed when the year cannot be read ───────────────────────

def test_a_year_named_with_no_year_read_anywhere_is_dropped():
    text = f"Acme Reports Results. Outlook. {_FY26}"
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$3.80", "$3.90", _FY26)],
                          fiscal_period="Q3")
    assert kept == []
    assert reasons == "guide_year_unknown1"


def test_the_models_fiscal_period_year_stands_in_when_the_release_names_none():
    text = f"Acme Reports Results. Outlook. {_FY26} {_FY27}"
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", _FY27),
                           _row("eps_gaap", "full_year", "$3.80", "$3.90", _FY26)],
                    fiscal_period="Q3 2026")
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]


def test_a_release_and_a_model_year_that_disagree_give_the_lower():
    """A year read too HIGH lets next year's guide pass as this year's; one read too low only
    blanks a row. So two readings that disagree give the lower."""
    assert efs.guided_fiscal_year("Third Quarter Fiscal 2027 Results", "Q3 2026") == 2026
    assert efs.guided_fiscal_year("Third Quarter Fiscal 2026 Results", "Q3 FY27") == 2026
    assert efs.guided_fiscal_year("Fourth Quarter Fiscal 2026 Results", "Q4 2025") == 2026
    assert efs.guided_fiscal_year("Third Quarter Fiscal 2027 Results", "Q3 FY27") == 2027


@pytest.mark.parametrize("fiscal_period,year", [
    ("Q3 2026", 2026), ("Q3 FY27", 2027), ("3Q26", 2026), ("Q4 FY2026", 2027),
    ("Q3", None), ("Q3 2026 vs Q3 2025", None), (None, None), ("FY27", None),
])
def test_the_fallback_year_from_fiscal_period(fiscal_period, year):
    assert efs.guided_fiscal_year("Acme Reports Results.", fiscal_period) == year


@pytest.mark.parametrize("fiscal_period", [None, "", "TEXT", "Q3 and Q4", 7])
def test_no_fiscal_quarter_means_no_year_and_a_named_year_drops(fiscal_period):
    kept, reasons = _rows(TWO_YEARS, [_row("eps_gaap", "full_year", "$3.80", "$3.90", _FY26)],
                          fiscal_period=fiscal_period)
    assert kept == []
    assert reasons == "guide_year_unknown1"


def test_a_passage_naming_two_years_is_dropped_whichever_the_model_picked():
    """A table whose header names both years: the cell cannot be told apart by its year."""
    text = ("Acme Reports Third Quarter 2026 Results. Outlook Full Year 2026 and Full Year 2027 "
            "GAAP diluted EPS $3.80 to $3.90 and $4.05 to $4.15.")
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$3.80", "$3.90",
                                      "GAAP diluted EPS $3.80 to $3.90 and $4.05 to $4.15.")])
    assert kept == []
    assert "guide_year_later1" in reasons


# ── The readers ─────────────────────────────────────────────────────

@pytest.mark.parametrize("text,quarter,year", [
    ("Salesforce Delivers Record Third Quarter Fiscal 2027 Results", 3, 2027),
    ("FISCAL 2027 SECOND QUARTER RESULTS", 2, 2027),
    ("HP Inc. Reports Fiscal 2026 Full Year and Fourth Quarter Results", 4, 2026),
    ("FOURTH QUARTER AND FISCAL YEAR 2026 EARNINGS", 4, 2026),
    ("Intuit Reports Fourth Quarter and Full Year Fiscal 2026 Results", 4, 2026),
    ("Q4 FY 2026 Results", 4, 2026),
    ("JPMorgan 3Q26 results", 3, 2026),
    ("Q3'26 highlights", 3, 2026),
    ("Q2 FY27 revenue", 2, 2027),
    ("First Quarter of Fiscal Year 2027 Results", 1, 2027),
    ("SECOND QUARTER 2026 SALES. Up from the second quarter of 2025.", 2, 2026),
    # Comparisons name the year before: the latest wins.
    ("Third Quarter Fiscal Year 2027 Results. Third quarter of fiscal 2026, second quarter of fiscal "
     "2026, third quarter of fiscal 2026, third quarter of fiscal 2026.", 3, 2027),
])
def test_release_quarter_year_reads_the_reported_quarter(text, quarter, year):
    assert efs.release_quarter_year(text, quarter) == year


def test_a_quarter_ended_on_a_date_names_no_year():
    """CRM's Q3 FY27 ended October 31, 2026: the date's year is not the fiscal year."""
    assert efs.release_quarter_year("For the third quarter ended October 31, 2026, revenue "
                                    "grew.", 3) is None


def test_a_later_year_named_once_past_the_opening_is_not_the_reported_quarter():
    text = ("Acme Reports Third Quarter 2026 Results. Third quarter 2026 revenue grew. "
            + "Filler sentence. " * 60
            + "The deal is expected to close in the third quarter of 2027.")
    assert efs.release_quarter_year(text, 3) == 2026


def test_another_quarters_year_is_never_read():
    assert efs.release_quarter_year("Fourth Quarter Fiscal 2027 guidance", 3) is None


@pytest.mark.parametrize("quarter", [None, 0, 5, "3"])
def test_no_quarter_reads_no_year(quarter):
    assert efs.release_quarter_year("Third Quarter 2026 Results", quarter) is None


@pytest.mark.parametrize("text,years", [
    ("full year FY27 revenue", {2027}),
    ("FY 2027 and FY'26", {2026, 2027}),
    ("fiscal 27 billings", {2027}),
    ("Q4'26 and 3Q25", {2025, 2026}),
    ("fiscal 2026 ending January 30, 2027", {2026}),
    ("year ending Dec. 31 2026", set()),
    ("revenue of $2,026 million, 2026 million units, $20.26, 20.26, 2026%", set()),
    ("$46.25 - $46.40 billion, up 11% - 12% Y/Y", set()),
])
def test_guide_years_names_periods_never_figures_or_dates(text, years):
    assert efs._guide_years(text) == years


def test_guide_year_problem_matrix():
    ev = "full year 2026 EPS of $3.80 to $3.90"
    assert efs.guide_year_problem(ev, [ev], 2026) is None
    assert efs.guide_year_problem(ev, [ev], 2027) == "guide_year_other"
    assert efs.guide_year_problem(ev, [ev], 2025) == "guide_year_later"
    assert efs.guide_year_problem(ev, [ev], None) == "guide_year_unknown"
    plain = "EPS of $3.80 to $3.90"
    assert efs.guide_year_problem(plain, [plain], None) is None


# ── The real releases still give every row they print ───────────────

def test_the_salesforce_fixture_keeps_its_full_year_rows():
    from tests.test_earnings_live_outlook import DEC_TEXT, _dec_answer, _extras, _verify
    figures, _ = _verify(_dec_answer(fiscal_period="Q3"), DEC_TEXT)
    periods = sorted({(r.metric, r.period) for r in figures.guidance_rows})
    assert ("revenue", "full_year") in periods
    assert ("eps_adjusted", "full_year") in periods
    payload = els.outlook_payload("CRM", date(2026, 12, 2), figures, _extras("Q3 '26"))
    assert any(row["period"] == "full_year" for row in payload or [])


def test_the_new_verifier_inputs_are_pinned():
    """The year check is part of the verifier the version pin hashes."""
    from tests.test_earnings_filing_service import _verifier_source
    names = {label.rsplit(".", 1)[1] for label in _verifier_source()}
    for name in ("guided_fiscal_year", "release_quarter_year", "guide_year_problem", "_guide_years", "_GUIDE_YEAR_RE",
                 "_QUARTER_YEAR_AFTER_RE", "_QUARTER_YEAR_BEFORE_RE", "_GUIDE_DATE_LEAD_RE"):
        assert name in names, name


# ── Review round 2 (2026-12-03): the cases the first version let through ──

_DDOG_LIKE = (
    "Acme Reports Third Quarter 2026 Results. Third quarter 2026 non-GAAP net income per share "
    "of $0.70. •Full Year 2026 Outlook: ◦Revenue between $4.515 billion and $4.525 billion. "
    "◦Non-GAAP net income per share between $2.73 and $2.75, assuming approximately 375 "
    "million weighted average diluted shares outstanding. •Preliminary Full Year 2027 Outlook: "
    "◦Revenue between $5.3 billion and $5.4 billion. ◦Non-GAAP net income per share between "
    "$3.10 and $3.20, assuming approximately 380 million weighted average diluted shares "
    "outstanding."
)
_EPS26 = ("Non-GAAP net income per share between $2.73 and $2.75, assuming approximately 375 "
          "million weighted average diluted shares outstanding.")
_EPS27 = ("Non-GAAP net income per share between $3.10 and $3.20, assuming approximately 380 "
          "million weighted average diluted shares outstanding.")


def test_a_yearless_row_takes_the_year_of_its_section_heading():
    """The year is in the heading only, the usual layout of a bulleted outlook."""
    kept, reasons = _rows(_DDOG_LIKE, [
        _row("eps_adjusted", "full_year", "$3.10", "$3.20", _EPS27),
        _row("eps_adjusted", "full_year", "$2.73", "$2.75", _EPS26),
    ])
    assert kept == [("eps_adjusted", "full_year", 2.73, 2.75)]
    assert "guide_year_later1" in reasons and "duplicate" not in reasons


def test_a_heading_that_ends_in_a_stop_still_names_the_year():
    evidence = "The company expects GAAP diluted EPS of $4.05 to $4.15."
    text = (f"Acme Reports Third Quarter 2026 Results. Outlook. {_FY26} 2027 Outlook. {evidence}")
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


@pytest.mark.parametrize("words", ["For next year", "For the following fiscal year",
                                   "Looking to the coming year"])
def test_next_year_in_words_is_a_later_year_before_q4(words):
    evidence = f"{words}, the company expects GAAP diluted EPS of $4.05 to $4.15."
    text = f"Acme Reports Third Quarter 2026 Results. Outlook. {_FY26} {evidence}"
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


def test_next_year_in_words_is_the_guided_year_of_a_q4_report():
    evidence = "For the next fiscal year, Acme expects GAAP diluted EPS of $4.05 to $4.15."
    text = f"Acme Reports Fourth Quarter Fiscal 2026 Results. Outlook. {evidence}"
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)],
                    fiscal_period="Q4")
    assert kept == [("eps_gaap", "full_year", 4.05, 4.15)]


def test_a_q4_row_inherits_the_next_year_from_its_heading():
    evidence = "Acme expects GAAP diluted EPS of $4.05 to $4.15."
    text = f"Acme Reports Fourth Quarter Fiscal 2026 Results. Fiscal 2027 Outlook: {evidence}"
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)],
                    fiscal_period="Q4")
    assert kept == [("eps_gaap", "full_year", 4.05, 4.15)]


@pytest.mark.parametrize("text,year", [
    # A later event in the opening never sets the year: the headline comes first.
    ("Acme Reports Third Quarter 2026 Results. Acme expects the Beta deal to close in the third "
     "quarter of 2027.", 2026),
    ("Acme Reports Third Quarter 2026 Results. Product launch slated for 3Q27.", 2026),
    ("Acme Reports Third Quarter 2026 Results. " + "Filler. " * 200
     + "Close in the third quarter of 2027. After the third quarter of 2027.", 2026),
    # A year before the quarter word across a comma is another thing's.
    ("Redeemed all notes due 2029, and third quarter free cash flow was $1.1 billion.", None),
    # A comparison is the year before; the quarter's own date names no fiscal year.
    ("Results for its third quarter ended September 30, 2026. Net sales of $201.9 billion, "
     "compared with $180.2 billion in third quarter 2025.", None),
])
def test_release_quarter_year_never_reads_a_later_or_other_thing(text, year):
    assert efs.release_quarter_year(text, 3) == year


def test_release_quarter_year_is_linear_on_adversarial_text():
    import time
    text = "third quarter " + "full-year " * 4000 + "X " + ("third quarter of " * 5000)
    began = time.perf_counter()
    efs.release_quarter_year(text, 3)
    efs.guide_year_problem("EPS of $1.00 to $1.10", [text + " EPS of $1.00 to $1.10"], 2026, 3)
    assert time.perf_counter() - began < 2.0


# ── Review round 3: the check FAILS CLOSED around a later year ─────
#
# The second review found next year's row kept as this year's through spellings, words, dates,
# comparisons and prose that the v2 check could not read. A yearless row now inherits nothing
# past a later year printed before it, unless a heading or a "For <year>," lead-in of the guided
# year stands between; a later year is never skipped as a comparison; and the guided year is read
# from normalised text, never from a future event.

_NEXT_YEAR_SPELLINGS = ["FY27E", "FY2027E", "2027E", "CY27", "CY2027", "F2027", "FY-27", "'27",
                        "FY’27"]


@pytest.mark.parametrize("spelling", _NEXT_YEAR_SPELLINGS)
def test_every_spelling_of_next_year_is_read_as_a_year(spelling):
    assert efs._guide_years(f"For {spelling} the company expects") == {2027}


@pytest.mark.parametrize("spelling", _NEXT_YEAR_SPELLINGS)
def test_next_years_row_in_any_spelling_is_dropped(spelling):
    evidence = f"{spelling} GAAP diluted EPS: $4.05 to $4.15."
    text = f"Acme Corp Reports Third Quarter 2026 Results. Outlook. {_FY26} {evidence}"
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence),
                                 _row("eps_gaap", "full_year", "$3.80", "$3.90", _FY26)])
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]
    assert "guide_year_later1" in reasons


@pytest.mark.parametrize("spelling", ["F-35", "F-150", "$2,027 million", "2027 million"])
def test_things_that_are_not_years_stay_unread(spelling):
    assert efs._guide_years(f"Revenue from the {spelling} program") == set()


@pytest.mark.parametrize("sentence", [
    "Looking further ahead, the company expects GAAP diluted EPS of $4.05 to $4.15.",
    "The company also expects next-year GAAP diluted EPS of $4.05 to $4.15.",
    "For the year after, the company expects GAAP diluted EPS of $4.05 to $4.15.",
    "For the out-year, the company expects GAAP diluted EPS of $4.05 to $4.15.",
])
def test_later_year_wording_drops_the_row_even_offered_first(sentence):
    text = f"Acme Corp Reports Third Quarter 2026 Results. Full Year 2026 Outlook. {_FY26} {sentence}"
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", sentence),
                                 _row("eps_gaap", "full_year", "$3.80", "$3.90", _FY26)])
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]
    assert "guide_year_later1" in reasons and "duplicate" not in reasons


@pytest.mark.parametrize("sentence,kept_row", [
    # A calendar year ending past the guided one.
    ("For the year ending December 31, 2027, the company expects GAAP diluted EPS of $4.05 to "
     "$4.15.", False),
    # A fiscal year ending two calendar years on.
    ("For the fiscal year ending January 29, 2028, the company expects GAAP diluted EPS of $4.05 "
     "to $4.15.", False),
    # A fiscal year ending early in the next calendar year, with no quarter-end date to tell: a
    # retailer's this year, or (a company naming its years by their END) next year's. Dropped.
    ("For the fiscal year ending January 30, 2027, the company expects GAAP diluted EPS of $4.05 "
     "to $4.15.", False),
    # Beside the guided year's own name it is that year's end (a retailer's): kept.
    ("For fiscal 2026 ending January 30, 2027, the company expects GAAP diluted EPS of $4.05 "
     "to $4.15.", True),
])
def test_a_year_named_only_by_its_end_date(sentence, kept_row):
    text = f"Acme Reports Third Quarter Fiscal 2026 Results. Outlook. {sentence}"
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", sentence)])
    assert kept == ([("eps_gaap", "full_year", 4.05, 4.15)] if kept_row else [])
    if not kept_row:
        assert reasons == "guide_year_later1"


@pytest.mark.parametrize("sentence", [
    "For the following year, the company expects GAAP diluted EPS of $5.40 to $5.60.",
    "Next year, the company expects GAAP diluted EPS of $5.40 to $5.60.",
    "For the subsequent fiscal year, the company expects GAAP diluted EPS of $5.40 to $5.60.",
])
def test_a_q4_reports_year_after_the_guided_one_is_dropped(sentence):
    """Q4 2026: 2027 is guided; "the following year" after a 2027 guide is 2028."""
    first = "For full year 2027, the company expects GAAP diluted EPS of $4.80 to $4.90."
    text = ("Acme Corp Reports Fourth Quarter 2026 Results. Fourth quarter 2026 GAAP diluted EPS "
            f"of $1.20. Outlook. {first} {sentence}")
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$5.40", "$5.60", sentence),
                                 _row("eps_gaap", "full_year", "$4.80", "$4.90", first)],
                          fiscal_period="Q4 2026")
    assert kept == [("eps_gaap", "full_year", 4.80, 4.90)]
    assert "guide_year_later1" in reasons


def test_a_year_named_in_the_sentence_before_a_yearless_row_decides_it():
    text = ("Acme Reports Third Quarter Fiscal 2026 Results. Revenue for the third quarter was $2.6 "
            "billion. Fiscal 2026 Outlook. For fiscal 2026, Acme now expects revenue of $10.0 "
            "billion to $10.5 billion. Looking ahead to fiscal 2027, the Company expects continued "
            "growth. Acme expects revenue of $11.0 billion to $11.5 billion.")
    rows = [_row("revenue", "full_year", "$11.0 billion", "$11.5 billion",
                 "Acme expects revenue of $11.0 billion to $11.5 billion."),
            _row("revenue", "full_year", "$10.0 billion", "$10.5 billion",
                 "For fiscal 2026, Acme now expects revenue of $10.0 billion to $10.5 billion.")]
    kept, reasons = _rows(text, rows, fiscal_period="Q3 FY2026")
    assert [r[2:] for r in kept] == [(10.0e9, 10.5e9)]
    assert "guide_year_later1" in reasons and "duplicate" not in reasons


@pytest.mark.parametrize("middle", ["Our outlook assumes no further acquisitions.",
                                    "This guidance reflects current exchange rates.",
                                    "This outlook assumes 2026 tariff rates persist."])
def test_prose_about_an_outlook_never_hides_the_later_years_heading(middle):
    evidence = "The company expects GAAP diluted EPS of $4.05 to $4.15."
    text = ("Acme Corp Reports Third Quarter 2026 Results. Outlook. "
            f"{_FY26} Preliminary Full Year 2027 Outlook. {middle} {evidence}")
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


@pytest.mark.parametrize("evidence", [
    "The company expects GAAP diluted EPS of $4.05 to $4.15, up from full year 2026.",
    "Relative to fiscal 2026, GAAP diluted EPS is expected to be $4.05 to $4.15.",
])
def test_a_comparison_year_never_names_the_row(evidence):
    text = ("Acme Corp Reports Third Quarter 2026 Results. Outlook. "
            f"{_FY26} Preliminary Full Year 2027 Outlook. {evidence}")
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


def test_a_later_year_is_never_skipped_as_a_comparison():
    evidence = "Relative to 2026 guidance, fiscal 2027 GAAP diluted EPS is expected at $4.05 to $4.15."
    text = f"Acme Corp Reports Third Quarter 2026 Results. Outlook. {_FY26} {evidence}"
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


def test_the_guided_year_lead_in_after_a_later_year_still_keeps_its_list():
    """A Palo Alto-style release: a later year in the opening, then "For the fiscal year 2027, we
    expect: •..." over yearless bullets (the 2026-12-03 replay corpus)."""
    bullet = "Total revenue in the range of $14.10 billion to $14.20 billion."
    text = ("Acme Reports Fiscal Fourth Quarter 2026 Results. Acme reaffirms its FY28 targets. "
            "Revenue for fiscal fourth quarter 2026 grew 16%. Financial Outlook. For the fiscal "
            "year 2027, we expect: •ARR of $11.075 billion to $11.175 billion. "
            f"•{bullet}")
    kept, _ = _rows(text, [_row("revenue", "full_year", "$14.10 billion", "$14.20 billion",
                                bullet)], fiscal_period="Q4")
    assert [r[2:] for r in kept] == [(14.10e9, 14.20e9)]


@pytest.mark.parametrize("release,fiscal_period", [
    # The headline names no year; a future event later in the text does.
    ("Acme Corp Reports First Quarter Results. Revenue for the first quarter was $2.6 billion. "
     "The acquisition of Beta is expected to close in the first quarter of 2027.", "Q1"),
    ("Acme Reports Third Quarter Results. NEW YORK, October 28, 2026 -- Acme today reported "
     "revenue for the third quarter of $2.6 billion. The transaction is expected to close in the "
     "third quarter of fiscal 2027.", "Third quarter (three months ended September 30, 2026)"),
    ("Acme Corp Reports Results for the Third Quarter Ended September 30, 2026. The Beta "
     "acquisition is expected to close in the third quarter of 2027.", "Q3"),
])
def test_a_future_events_year_never_sets_the_guided_year(release, fiscal_period):
    assert efs.guided_fiscal_year(release, fiscal_period) in (None, 2026)


def test_a_report_verb_after_from_keeps_the_headline_mention():
    release = ("Acme, the leader in data protection from edge to cloud, today reported results for "
               "the third quarter of fiscal 2026. Acme will ship Beta in the third quarter of "
               "fiscal 2027.")
    assert efs.release_quarter_year(release, 3) == 2026


@pytest.mark.parametrize("fiscal_period", ["Q3 FY’26", "Q3 F2026", "Q3 FY-26"])
def test_the_guided_year_reads_curly_and_short_spellings(fiscal_period):
    release = ("Acme Reports Q3 FY’26 Results. The Beta acquisition is expected to close in "
               "the third quarter of fiscal 2027.")
    assert efs.guided_fiscal_year(release, fiscal_period) == 2026


def test_a_curly_apostrophe_release_keeps_this_year_and_drops_next():
    fy26 = "For FY’26, Acme expects revenue of $10.0 billion to $10.5 billion."
    fy27 = "For FY’27, Acme expects revenue of $11.0 billion to $11.5 billion."
    text = (f"Acme Reports Q3 FY’26 Results. Revenue for the third quarter was $2.6 billion. "
            f"Outlook: {fy26} {fy27}")
    straight = lambda s: s.replace("’", "'")  # noqa: E731 — rows arrive normalised
    kept, reasons = _rows(text, [
        _row("revenue", "full_year", "$11.0 billion", "$11.5 billion", straight(fy27)),
        _row("revenue", "full_year", "$10.0 billion", "$10.5 billion", straight(fy26))],
        fiscal_period="Q3 FY’26")
    assert [r[2:] for r in kept] == [(10.0e9, 10.5e9)]
    assert "guide_year_later1" in reasons


def test_a_retailer_dated_only_by_quarter_end_reads_the_lower_year():
    """"The quarter ended November 1, 2026" ends its fiscal year in early 2027: fiscal 2026 or
    2027, and the lower is taken even when the model says 2027."""
    release = ("Acme Stores Reports Third Quarter Results. For the quarter ended November 1, 2026, "
               "GAAP diluted EPS was $1.20.")
    assert efs.guided_fiscal_year(release, "Q3 FY2027") == 2026
    fy27 = "For fiscal 2027, the company expects GAAP diluted EPS of $4.05 to $4.15."
    kept, reasons = _rows(f"{release} Outlook. {fy27}",
                          [_row("eps_gaap", "full_year", "$4.05", "$4.15", fy27)],
                          fiscal_period="Q3 FY2027")
    assert kept == []
    assert reasons == "guide_year_later1"


def test_an_unknown_guided_year_drops_every_row_with_a_year_around_it():
    evidence = "The company expects GAAP diluted EPS of $3.80 to $3.90."
    text = f"Acme Reports Results. Outlook for 2026. {evidence}"
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$3.80", "$3.90", evidence)],
                          fiscal_period="Q3")
    assert kept == []
    assert reasons == "guide_year_unknown1"


def test_the_fail_closed_scan_is_linear_on_adversarial_text():
    import time
    text = ("For the year " * 3000 + "outlook " * 3000 + "FY-" * 3000 + "'2" * 3000
            + " EPS of $1.00 to $1.10")
    began = time.perf_counter()
    efs.guide_year_problem("EPS of $1.00 to $1.10", [text], 2026, 3)
    efs.guided_fiscal_year(text, "Q3 2026")
    assert time.perf_counter() - began < 2.0


def test_without_a_lead_in_the_later_year_before_the_list_drops_it():
    """The control of the lead-in test: the same list after a later year, with no "For <year>,"."""
    bullet = "Total revenue in the range of $14.10 billion to $14.20 billion."
    text = ("Acme Reports Fiscal Fourth Quarter 2026 Results. Acme reaffirms its FY28 targets. "
            "Financial Outlook. We expect: \u2022ARR of $11.075 billion to $11.175 billion. "
            f"\u2022{bullet}")
    kept, reasons = _rows(text, [_row("revenue", "full_year", "$14.10 billion", "$14.20 billion",
                                      bullet)], fiscal_period="Q4")
    assert kept == []
    assert reasons == "guide_year_later1"


def test_a_later_year_after_the_figures_in_the_same_sentence_drops_the_row():
    evidence = "Revenue of $11.0 billion to $11.5 billion"
    text = (f"Acme Reports Third Quarter Fiscal 2026 Results. Outlook. {evidence} is expected for "
            "fiscal 2027.")
    kept, reasons = _rows(text, [_row("revenue", "full_year", "$11.0 billion", "$11.5 billion",
                                      evidence)], fiscal_period="Q3 FY2026")
    assert kept == []
    assert reasons == "guide_year_later1"


def test_a_row_printed_twice_is_dropped_when_either_print_is_next_years():
    evidence = "The company expects GAAP diluted EPS of $4.05 to $4.15."
    text = (f"Acme Corp Reports Third Quarter 2026 Results. Full Year 2026 Outlook. {evidence} "
            f"Preliminary Full Year 2027 Outlook. Our view is cautious. {evidence}")
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


def test_an_earlier_years_heading_over_a_yearless_row_drops_it():
    """A Q4 2026 report guides 2027; a reprinted "Fiscal 2026 Outlook" table is last year's."""
    evidence = "Acme expects GAAP diluted EPS of $3.70 to $3.80."
    text = (f"Acme Reports Fourth Quarter Fiscal 2026 Results. Fiscal 2026 Outlook. The table "
            f"below is unchanged. {evidence}")
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$3.70", "$3.80", evidence)],
                          fiscal_period="Q4")
    assert kept == []
    assert reasons == "guide_year_other1"


def test_the_guided_year_reads_the_release_as_the_rows_are_read():
    """A zero-width character inside "FY26" (EDGAR HTML) hides the headline's year from a raw
    read; the normalised one sees it, as the rows' check does."""
    release = "Acme Reports Q3 FY\u200b26 Results. Q3 FY27 bookings rose 9%."
    assert efs.guided_fiscal_year(release, "Q3 FY\u200b26") == 2026
    assert efs.guided_fiscal_year(release, "Q3") == 2026
    assert efs.guided_fiscal_year("Acme Reports Q3 Results.", "Q3 FY\u200b26") == 2026


# ── Review round 4: a passing mention never vouches for a year ─────
#
# The third review found that a mention of this year in prose ("the rate enacted for 2026",
# "the 2026 tax law change") could still vouch for next year's row, and that a later mention of the
# quarter ("in the third quarter of 2027, Acme plans ...") could still set the guided year when the
# headline named none. Only a heading, a list lead-in or a period phrase before the figures names a
# row's year now; a later mention of the quarter counts only in a sentence that reports results.

_SECTION_2027 = ("Acme Corp Reports Third Quarter 2026 Results. Outlook. "
                 f"{_FY26} Preliminary Full Year 2027 Outlook. ")
_EPS_2027 = "The company expects GAAP diluted EPS of $4.05 to $4.15."


@pytest.mark.parametrize("middle", [
    "The 2027 outlook assumes the tax rate enacted for 2026 continues.",
    "It builds on the raised 2026 guidance.",
    "Share count reflects buybacks completed for 2026.",
    "The 2026 outlook was raised twice.",
])
def test_a_passing_mention_of_this_year_never_rescues_next_years_row(middle):
    kept, reasons = _rows(_SECTION_2027 + f"{middle} {_EPS_2027}",
                          [_row("eps_gaap", "full_year", "$4.05", "$4.15", _EPS_2027)])
    assert kept == []
    assert reasons == "guide_year_later1"


@pytest.mark.parametrize("clause", [
    "excluding the impact of the 2026 tax law change",
    "including the acquisition that closed in 2026",
    "reflecting 2026 divestitures",
])
def test_this_years_event_in_next_years_row_never_names_it(clause):
    bullet = f"◦Non-GAAP net income per share between $3.10 and $3.20, {clause}."
    text = ("Acme Reports Third Quarter 2026 Results. •Full Year 2026 Outlook: ◦Non-GAAP "
            "net income per share between $2.73 and $2.75. •Preliminary Full Year 2027 "
            "Outlook: ◦Revenue between $5.3 billion and $5.4 billion. Assumptions are unchanged. "
            "Costs are tracked by segment. " + bullet)
    evidence = bullet[1:]
    kept, reasons = _rows(text, [_row("eps_adjusted", "full_year", "$3.10", "$3.20", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


def test_a_period_phrase_before_the_figures_still_names_this_years_row():
    """The control: "Revenue for fiscal 2026 is expected ..." names its year after a later one."""
    evidence = "Revenue for fiscal 2026 is expected to be $10.0 billion to $10.5 billion."
    text = ("Acme Reports Third Quarter Fiscal 2026 Results. We remain on track for our fiscal 2028 "
            f"targets. Outlook. {evidence}")
    kept, _ = _rows(text, [_row("revenue", "full_year", "$10.0 billion", "$10.5 billion",
                                evidence)], fiscal_period="Q3 FY2026")
    assert [r[2:] for r in kept] == [(10.0e9, 10.5e9)]


_FUTURE_QUARTER = [
    "Beta remains on track for the third quarter of 2027.",
    "Beta deliveries are slated for the third quarter of 2027.",
    "Acme sees Beta revenue in the third quarter of 2027.",
    "The Beta plant, which received its final permits this month after a two-year review, comes "
    "online in the third quarter of 2027.",
    "In the third quarter of 2027, Acme plans to open its Ohio plant.",
    "The Beta acquisition is expected to close, subject to U.S. antitrust clearance, in the third "
    "quarter of 2027.",
    '"We look forward to the third quarter of 2027," said the CEO.',
]


@pytest.mark.parametrize("middle", _FUTURE_QUARTER)
@pytest.mark.parametrize("headline", [
    "Acme Reports Third Quarter Results. NEW YORK, October 28, 2026 -- Acme today reported revenue "
    "for the third quarter of $2.6 billion.",
    "Acme Corp Reports Results for the Third Quarter Ended September 30, 2026. Third quarter GAAP "
    "diluted EPS of $1.20.",
])
def test_a_future_quarter_never_sets_the_guided_year(headline, middle):
    text = f"{headline} {middle} Outlook. {_FY26} {_FY27}"
    assert efs.guided_fiscal_year(text, "Q3") in (None, 2026)
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", _FY27),
                           _row("eps_gaap", "full_year", "$3.80", "$3.90", _FY26)],
                    fiscal_period="Q3")
    assert ("eps_gaap", "full_year", 4.05, 4.15) not in kept


@pytest.mark.parametrize("lead", ["backed by Berkshire", "the leader in payments through mobile"])
def test_a_forward_looking_word_in_the_company_description_keeps_the_headline(lead):
    text = (f"Acme Inc. (NYSE: ACME), {lead}, today reported third quarter 2026 results. Revenue "
            "rose 8%. In the third quarter of 2027, Acme plans to open its Ohio plant.")
    assert efs.guided_fiscal_year(text, "Q3") in (None, 2026)


def test_a_q4_report_never_guides_two_years_ahead():
    text = ("Acme Reports Results for the Fourth Quarter and Full Year Ended December 31, 2026. "
            "Fourth quarter GAAP diluted EPS of $1.20. In the fourth quarter of 2027, Acme plans to "
            "open its Ohio plant. Outlook. For full year 2027, the company expects GAAP diluted EPS "
            "of $4.05 to $4.15. For full year 2028, the company expects GAAP diluted EPS of $5.00 "
            "to $5.40.")
    assert efs.guided_fiscal_year(text, "Q4") in (None, 2027)


def test_a_later_report_sentence_reads_the_year_when_the_headline_names_none():
    """A Cisco-style release: "CISCO REPORTS FIRST QUARTER EARNINGS", then a sentence reporting
    the first quarter of fiscal 2027 (the 2026-12-03 replay corpus)."""
    text = ("CISCO REPORTS FIRST QUARTER EARNINGS. Acme announced financial results for the first "
            "quarter of fiscal 2027, which ended October 25, 2026.")
    assert efs.release_quarter_year(text, 1) == 2027


def test_the_quarter_end_date_caps_a_read_year():
    """A Q3 ending September 30, 2026 is of fiscal 2026 or earlier, whatever a later line says."""
    text = ("Acme Reports Results for the Third Quarter Ended September 30, 2026. Revenue for the "
            "third quarter of 2027 was $2.6 billion.")
    assert efs.release_quarter_year(text, 3) == 2027
    assert efs.guided_fiscal_year(text, "Q3") == 2026


@pytest.mark.parametrize("release,evidence", [
    # A January year-end named by its END year: fiscal 2027 ends January 31, 2027.
    ("Acme Delivers Third Quarter Fiscal 2027 Results. Third quarter revenue of $10.3 billion for "
     "the quarter ended October 31, 2026. Guidance. For fiscal 2027, the company expects revenue "
     "of $41.3 billion to $41.5 billion. ",
     "For the fiscal year ending January 31, 2028, the company expects revenue of $45.0 billion to "
     "$45.5 billion."),
    # A March year-end: fiscal 2027 ends March 31, 2027.
    ("Acme Reports Results for Third Quarter Fiscal Year 2027. Net revenue for the quarter ended "
     "December 31, 2026 was $1.9 billion. Outlook. For fiscal year 2027, the company expects GAAP "
     "net revenue of $6.70 billion to $6.80 billion. ",
     "For the fiscal year ending March 31, 2028, the company expects revenue of $45.0 billion to "
     "$45.5 billion."),
])
def test_a_year_ending_past_the_guided_years_end_is_later_for_an_end_year_namer(release, evidence):
    kept, reasons = _rows(release + evidence,
                          [_row("revenue", "full_year", "$45.0 billion", "$45.5 billion",
                                evidence)], fiscal_period="Q3 FY27")
    assert kept == []
    assert reasons == "guide_year_later1"


@pytest.mark.parametrize("old", [
    "Results exceeded the prior full year 2026 outlook for GAAP diluted EPS of $3.60 to $3.70.",
    "Last quarter, full year 2026 GAAP diluted EPS was expected at $3.60 to $3.70.",
    "Versus fiscal 2026 GAAP diluted EPS guidance of $3.60 to $3.70, the year ended stronger.",
])
def test_a_q4_reports_old_guide_of_the_year_just_ended_is_never_next_years(old):
    fy27 = "For full year 2027, the company expects GAAP diluted EPS of $4.05 to $4.15."
    text = f"Acme Reports Fourth Quarter and Full Year 2026 Results. {old} 2027 Outlook. {fy27}"
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$3.60", "$3.70", old),
                                 _row("eps_gaap", "full_year", "$4.05", "$4.15", fy27)],
                          fiscal_period="Q4 2026")
    assert kept == [("eps_gaap", "full_year", 4.05, 4.15)]
    assert "guide_year_other1" in reasons and "duplicate" not in reasons


@pytest.mark.parametrize("spelling", ["For the new fiscal year,", "For the year ahead,",
                                      "In F'27", "For FY2026/27", "For fiscal 2026–27,",
                                      "For calendar 2026-27"])
def test_more_later_year_spellings_drop_the_row(spelling):
    evidence = f"{spelling} the company expects GAAP diluted EPS of $4.05 to $4.15."
    text = f"Acme Corp Reports Third Quarter 2026 Results. Outlook. {_FY26} {evidence}"
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


def test_a_long_next_year_section_still_reads_its_heading():
    filler = " ".join(f"Segment {i} revenue is expected to grow in the mid single digits." for i in
                      range(55))
    text = _SECTION_2027 + filler + " GAAP diluted EPS is expected to be between $4.05 and $4.15."
    evidence = "GAAP diluted EPS is expected to be between $4.05 and $4.15."
    assert len(filler) > 3000
    kept, reasons = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


@pytest.mark.parametrize("number", ["Investor Relations: (650) 555-2028", "dial 1-877-407-2029"])
def test_a_phone_number_is_never_a_year(number):
    assert efs._guide_years(number) == set()
    assert efs._guide_years("For fiscal 2026-2027") == {2026, 2027}


def test_prints_of_one_evidence_are_capped():
    """300 prints of one short evidence, each after 30 "next year": only the first few are read."""
    import time
    e = " GAAP diluted EPS of $1.00 to $1.10."
    text = "Acme Reports Fourth Quarter 2026 Results. " + ("next year " * 30 + e) * 300
    began = time.perf_counter()
    efs.guide_year_problem(e.strip(), [text], 2027, 4)
    assert time.perf_counter() - began < 0.3


def test_a_long_run_of_next_year_words_stays_fast_in_a_q4_report():
    import time
    evidence = "EPS of $1.00 to $1.10 " + "next year " * 10000
    began = time.perf_counter()
    efs.guide_year_problem(evidence, [evidence], 2026, 4)
    assert time.perf_counter() - began < 1.0


@pytest.mark.parametrize("middle", [
    # A forward word too far before the quarter for the lead check: the sentence still looks ahead.
    "Acme intends, subject to approvals and to financing arrangements with its partners, to open a "
    "site in the third quarter of 2027.",
    # No result reported in the sentence.
    "The Ohio site's third quarter of 2027 opening date is firm.",
    # A result word, but the sentence looks ahead (too far back for the lead check).
    "Revenue from the Ohio site, which Acme intends to open once the regulators finish their long "
    "review, arrives in the third quarter of 2027.",
    # Opens its sentence, but no result is reported in it.
    "Third quarter of 2027 is the Ohio site's opening date.",
    "Third quarter of 2027 is the date the Ohio site was named.",
])
def test_a_later_mention_counts_only_in_a_sentence_reporting_results(middle):
    text = f"Acme Reports Third Quarter Results. {middle} Revenue rose 8%."
    assert efs.release_quarter_year(text, 3) is None


def test_a_first_mention_that_is_a_future_event_sets_no_year():
    text = ("Acme expects to close the Beta deal in the third quarter of 2027. Revenue for the "
            "quarter was $2.6 billion.")
    assert efs.release_quarter_year(text, 3) is None


def test_a_period_phrase_after_the_figures_never_names_the_row():
    bullet = ("\u25e6Non-GAAP net income per share between $3.10 and $3.20, which includes costs "
              "planned for 2026 that slipped.")
    text = ("Acme Reports Third Quarter 2026 Results. \u2022Full Year 2026 Outlook: \u25e6Non-GAAP "
            "net income per share between $2.73 and $2.75. \u2022Preliminary Full Year 2027 "
            "Outlook. Assumptions are unchanged. Costs are tracked by segment. " + bullet)
    kept, reasons = _rows(text, [_row("eps_adjusted", "full_year", "$3.10", "$3.20", bullet[1:])])
    assert kept == []
    assert reasons == "guide_year_later1"


# ── Review round 5: event clauses, future quarters' dates, dashes, quarters a sentence moves ──
#
# The fourth review found that an event's year in the row's own lead clause ("the acquisition
# completed during 2026") still read as the row's period; that a NEXT quarter's date ("Guidance
# for the Fourth Quarter Ending December 31, 2026", a buyback "period ending December 31, 2027")
# was read as the reported quarter's end; that a sentence carrying on after this year's words
# ("Full year 2026 guidance is unchanged.") still rescued next year's row; that "FY‑27" with a
# Unicode hyphen was no year; and that a quarter a sentence moves ("Beta revenue was delayed to the
# third quarter of 2027") or a year an event leads ("notes maturing in 2027 and third quarter
# revenue") set the reported quarter's year. Each now fails closed.

_Q3_HEAD = ("Acme Corp Reports Third Quarter 2026 Results. Third quarter 2026 GAAP diluted EPS of "
            f"$1.20. Outlook. {_FY26} ")
_PRELIM_2027 = "Preliminary Full Year 2027 Outlook. "


@pytest.mark.parametrize("clause", [
    "Including the Beta acquisition completed during 2026,",
    "Excluding costs recorded for 2026,",
    "Reflecting share repurchases made in fiscal 2026,",
])
def test_an_event_year_before_the_figures_never_names_next_years_row(clause):
    evidence = f"{clause} the company expects GAAP diluted EPS of $4.05 to $4.15."
    kept, reasons = _rows(_Q3_HEAD + _PRELIM_2027 + evidence,
                          [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


def test_a_guide_word_before_the_period_phrase_still_names_this_years_row():
    """The control: "raises its EPS guidance for the full year 2026" names its year after 2027's."""
    evidence = "The company also raises its EPS guidance for the full year 2026 to $3.85 to $3.95."
    text = _Q3_HEAD + _PRELIM_2027 + "Acme expects GAAP diluted EPS of $4.05 to $4.15. " + evidence
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$3.85", "$3.95", evidence)])
    assert kept == [("eps_gaap", "full_year", 3.85, 3.95)]


_YEAR_ENDING_2026 = ("For the year ending December 31, 2026, the company expects GAAP diluted EPS "
                     "of $3.80 to $3.90.")
_YEAR_ENDING_2027 = ("For the year ending December 31, 2027, the company expects GAAP diluted EPS "
                     "of $4.05 to $4.15.")


@pytest.mark.parametrize("headline", [
    "Acme Corp Reports Third Quarter 2026 Results and Provides Guidance for the Fourth Quarter "
    "Ending December 31, 2026. Acme today reported results for the quarter ended September 30, 2026.",
    "Acme Reports Third Quarter 2026 Results. Outlook. For the fourth quarter ending December 31, "
    "2026, the company expects revenue of $2.70 billion to $2.80 billion.",
])
def test_a_next_quarters_end_date_never_moves_the_guided_years_end(headline):
    text = f"{headline} Third quarter 2026 GAAP diluted EPS of $1.20. {_YEAR_ENDING_2026} {_YEAR_ENDING_2027}"
    assert efs._guided_year_end([text], 3) in (None, (2026, 12))
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", _YEAR_ENDING_2027),
                           _row("eps_gaap", "full_year", "$3.80", "$3.90", _YEAR_ENDING_2026)])
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]


def test_a_q4_reports_next_quarter_date_never_lets_two_years_ahead_through():
    ending_2028 = ("For the year ending December 31, 2028, the company expects GAAP diluted EPS of "
                   "$4.65 to $4.85.")
    text = ("Acme Reports Fourth Quarter and Full Year 2026 Results. Revenue for the fourth quarter "
            "of 2026 was $2.6 billion. Fourth quarter GAAP diluted EPS of $1.20. Outlook. For the "
            "first quarter ending March 31, 2027, the company expects revenue of $2.70 billion to "
            f"$2.80 billion. {_YEAR_ENDING_2027} {ending_2028}")
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$4.65", "$4.85", ending_2028)],
                    fiscal_period="Q4 2026")
    assert kept == []


@pytest.mark.parametrize("middle", [
    "Full year 2026 guidance is unchanged.",
    "Fourth quarter 2026 guidance is provided in the table below.",
    "Full year 2026 outlook assumptions carry over.",
    "For 2026, the company delivered record bookings.",
    "In 2026 guidance, the tax rate was 21%.",
    "Fourth Quarter 2026 Outlook:",
    # A quarter's heading with its own sentence after it: the row's passage holds no heading.
    "Fourth Quarter 2026 Outlook: Revenue of $2.7 billion.",
])
def test_a_sentence_that_goes_on_never_rescues_next_years_row(middle):
    kept, reasons = _rows(_Q3_HEAD + _PRELIM_2027 + f"{middle} {_EPS_2027}",
                          [_row("eps_gaap", "full_year", "$4.05", "$4.15", _EPS_2027)])
    assert kept == []
    assert reasons == "guide_year_later1"


@pytest.mark.parametrize("heading", [
    "•Full Year 2026 Outlook: ◦",
    "Fiscal Year 2026 Outlook •",
    "Full Year 2026 Guidance - ",
])
@pytest.mark.parametrize("between", ["", "Revenue of $10.0 billion to $10.5 billion. "])
def test_a_heading_that_ends_still_rescues_this_years_row(heading, between):
    """The control: this year's heading after next year's section governs the rows under it,
    the row right under it and the row a sentence further down."""
    evidence = "GAAP diluted EPS of $3.80 to $3.90."
    text = (f"Acme Corp Reports Third Quarter 2026 Results. Third quarter 2026 GAAP diluted EPS of "
            f"$1.20. {_PRELIM_2027}{_EPS_2027} {heading}{between}{evidence}")
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$3.80", "$3.90", evidence)])
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]


def test_a_lead_in_list_still_rescues_rows_past_its_first_item():
    """The control (PANW-style): "For the fiscal year 2027, we expect: •... . •..." in a Q4 report."""
    item = "•Diluted non-GAAP net income per share in the range of $4.16 to $4.19."
    text = ("Acme Reports Fiscal Fourth Quarter 2026 Results. Fourth quarter non-GAAP net income "
            "per share of $1.20. We remain on track for our fiscal 2028 targets. Outlook. For the "
            "fiscal year 2027, we expect: •Total revenue in the range of $14.10 billion to "
            f"$14.20 billion. {item}")
    kept, _ = _rows(text, [_row("eps_adjusted", "full_year", "$4.16", "$4.19", item[1:])],
                    fiscal_period="Q4 2026")
    assert kept == [("eps_adjusted", "full_year", 4.16, 4.19)]


@pytest.mark.parametrize("fy", ["FY‑27", "FY–27", "FY—'27", "FY‑'27", "FY−27"])
def test_a_unicode_hyphen_still_names_a_year(fy):
    evidence = f"For {fy}, the company expects GAAP diluted EPS of $4.05 to $4.15."
    assert efs._guide_years(evidence) == {2027}
    kept, reasons = _rows(_Q3_HEAD + evidence,
                          [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


def test_a_unicode_hyphen_still_names_this_years_row():
    evidence = "For FY‑26, the company expects GAAP diluted EPS of $3.80 to $3.90."
    text = ("Acme Corp Reports Third Quarter 2026 Results. Third quarter 2026 GAAP diluted EPS of "
            f"$1.20. Outlook. {evidence}")
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$3.80", "$3.90", evidence)])
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]


_NO_YEAR_HEAD = ("Acme Reports Third Quarter Results. NEW YORK, October 28, 2026 -- Acme today "
                 "reported revenue for the third quarter of $2.6 billion. ")


@pytest.mark.parametrize("middle", [
    "Beta revenue was delayed to the third quarter of 2027.",
    "Beta sales ramp in the third quarter of 2027.",
    "Beta sales are now pushed out to the third quarter of 2027.",
    "Acme now forecasts initial Beta revenue in the third quarter of 2027.",
    "The Beta contract's revenue moves into the third quarter of 2027.",
    "Beta revenue of $200 million was delayed to the third quarter of 2027.",
    "Beta revenue of $200 million slipped into the third quarter of 2027.",
    # A figure in the sentence, but the quarter is not the one it reports ("set at", not "for").
    "Revenue was $2.6 billion, with the Beta backlog now set at the third quarter of 2027.",
    "Acme refinanced its term loan maturing in 2027 and third quarter revenue rose 8%.",
    "Acme repaid notes maturing in 2027 and third quarter free cash flow increased to $1.1 billion.",
    # Results right after the quarter, so only the event's preposition refuses the year before it.
    "Acme repaid notes maturing in 2027 and third quarter results were strong.",
    # Opens its sentence and names revenue, so only the delay word refuses it.
    "Third quarter 2027 Beta revenue was deferred.",
    "The Board approved a $5 billion buyback program covering the period ending December 31, 2027.",
    "Acme amended its credit agreement to raise the leverage covenant for the period ending "
    "December 31, 2027.",
])
def test_a_quarter_the_sentence_does_not_report_never_sets_the_guided_year(middle):
    text = f"{_NO_YEAR_HEAD}{middle} Outlook. {_FY26} {_FY27}"
    assert efs.guided_fiscal_year(text, "Q3") in (None, 2026)
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", _FY27),
                           _row("eps_gaap", "full_year", "$3.80", "$3.90", _FY26)],
                    fiscal_period="Q3")
    assert ("eps_gaap", "full_year", 4.05, 4.15) not in kept


def test_a_retailers_moved_quarter_never_sets_the_guided_year():
    fy26 = "For fiscal 2026, the company expects GAAP diluted EPS of $3.80 to $3.90."
    fy27 = "For fiscal 2027, the company expects GAAP diluted EPS of $4.05 to $4.15."
    text = ("Acme Stores Reports Third Quarter Results. For the quarter ended November 1, 2026, "
            "GAAP diluted EPS was $1.20. Beta sales were delayed to the third quarter of fiscal "
            f"2027. Outlook. {fy26} {fy27}")
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", fy27),
                           _row("eps_gaap", "full_year", "$3.80", "$3.90", fy26)],
                    fiscal_period="Q3")
    assert ("eps_gaap", "full_year", 4.05, 4.15) not in kept


@pytest.mark.parametrize("text,quarter,year", [
    # Cisco: the quarter opens a quoted sentence after a closing quote.
    ('CISCO REPORTS FIRST QUARTER EARNINGS. "We grew in every region," said the CEO. "Q1 FY27 was '
     'another record quarter for Cisco, with revenue and EPS above the range."', 1, 2027),
    # Cisco: the headline bullet "Q1 FY 2027 Results:".
    ("CISCO REPORTS FIRST QUARTER EARNINGS. News Summary: •Q1 FY 2027 Results: ◦Revenue: "
     "$18.5 billion", 1, 2027),
    # Target: "Third quarter 2026 results included ...", and "$1.65 for Q2 2026".
    ("Target Corporation Reports Third Quarter Earnings. ◦Third quarter 2026 results included "
     "tariff refund benefits of $0.50.", 3, 2026),
    ("Target Corporation Reports Second Quarter Earnings. GAAP EPS was $4.11, which included "
     "tariff refund benefits of $1.65 for Q2 2026.", 2, 2026),
])
def test_a_later_mention_that_reports_the_quarter_still_reads_its_year(text, quarter, year):
    """The controls, from the 2026-12-03 replay corpus."""
    assert efs.release_quarter_year(text, quarter) == year


def test_a_headline_quarter_a_word_moves_never_sets_the_guided_year():
    text = ("Acme Reports Results; Beta Revenue Falls Into the Third Quarter of 2027. Acme reported "
            f"revenue of $2.6 billion. Outlook. {_FY26} {_FY27}")
    assert efs.guided_fiscal_year(text, "Q3") in (None, 2026)


def test_results_right_after_a_later_mention_still_read_its_year():
    text = "ACME REPORTS FIRST QUARTER EARNINGS. Highlights include Q1 FY 2027 results above budget."
    assert efs.release_quarter_year(text, 1) == 2027


def test_a_sentence_about_this_years_outlook_never_names_next_years_row():
    evidence = ("The 2026 outlook was raised twice, and the company expects GAAP diluted EPS of $4.05 "
                "to $4.15.")
    kept, reasons = _rows(_Q3_HEAD + _PRELIM_2027 + evidence,
                          [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


def test_a_guide_word_period_phrase_after_the_figures_never_names_the_row():
    bullet = ("\u25e6Non-GAAP net income per share between $3.10 and $3.20, which includes the revenue "
              "for 2026 from Beta.")
    text = ("Acme Reports Third Quarter 2026 Results. \u2022Full Year 2026 Outlook: \u25e6Non-GAAP "
            "net income per share between $2.73 and $2.75. \u2022Preliminary Full Year 2027 "
            "Outlook. Assumptions are unchanged. Costs are tracked by segment. " + bullet)
    kept, reasons = _rows(text, [_row("eps_adjusted", "full_year", "$3.10", "$3.20", bullet[1:])])
    assert kept == []
    assert reasons == "guide_year_later1"


# ── Review round 6: clause-led years, four-digit spans, "next" without "year", end dates ──
#
# The fifth review found next year's guide kept as this year's through: "for 2026" in a lead
# clause a guide word starts ("Following record results for 2026, the company expects ..."); the
# spans "2026/2027", "FYE27", "2027F"; "the current and next fiscal years" / "this year and next";
# a fiscal year named only by its end date when the quarter's end date reads "third quarter fiscal
# 2027 ended ..." or is missing, or sits in a 52/53-week year, or a four-week period's date comes
# first; a fiscal Q4's "For this year, ... For next year, ..."; modal wording ("is to be
# recognized in the third quarter of fiscal 2027"); and a headline's future event ("Ohio Plant
# Opening in Third Quarter of 2027").

_R26 = _row("eps_gaap", "full_year", "$3.80", "$3.90", _FY26)


@pytest.mark.parametrize("lead", [
    "Following record results for 2026,",
    "Building on the raised guidance for 2026,",
    "Excluding the higher tax rate for 2026,",
    "On top of EPS growth for 2026,",
])
def test_a_guide_words_period_phrase_in_a_closed_clause_never_names_next_years_row(lead):
    evidence = f"{lead} the company expects GAAP diluted EPS of $4.05 to $4.15."
    kept, _ = _rows(_Q3_HEAD + _PRELIM_2027 + evidence,
                    [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence), _R26])
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]


@pytest.mark.parametrize("spelling", ["For fiscal 2026/2027,", "For FY2026/2027,", "For 2026/2027,",
                                      "For FYE27,", "For 2027F,"])
def test_four_digit_spans_and_suffixes_name_next_year(spelling):
    evidence = f"{spelling} the company expects GAAP diluted EPS of $4.05 to $4.15."
    assert 2027 in efs._guide_years(evidence)
    kept, reasons = _rows(_Q3_HEAD + evidence,
                          [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"


@pytest.mark.parametrize("evidence", [
    "Acme now expects GAAP diluted EPS of $3.80 to $3.90 and $4.05 to $4.15 for the current and "
    "next fiscal years, respectively.",
    "For the current and next fiscal years, Acme expects GAAP diluted EPS of $3.80 to $3.90 and "
    "$4.05 to $4.15, respectively.",
    "For this year and next, Acme expects GAAP diluted EPS of $3.80 to $3.90 and $4.05 to $4.15, "
    "respectively.",
    "Acme expects GAAP diluted EPS of $3.80 to $3.90 and $4.05 to $4.15 in the current and the next "
    "fiscal years.",
])
def test_next_without_a_singular_year_is_later(evidence):
    text = ("Acme Corp Reports Third Quarter 2026 Results. Third quarter 2026 GAAP diluted EPS of "
            f"$1.20. Outlook. {evidence}")
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []


def test_the_full_year_and_next_quarter_is_no_later_year():
    """The control (Intuit's real wording): "guidance for both the full fiscal year and next
    quarter" names no year after the guided one."""
    assert not efs._GUIDE_NEXT_YEAR_RE.search(
        "All guidance for both the full fiscal year and next quarter does not include")


@pytest.mark.parametrize("fiscal_period", ["Q3", "Q3 FY27"])
def test_an_end_year_namers_next_year_by_its_end_date_is_dropped(fiscal_period):
    """Salesforce's real release: "third quarter fiscal 2027 ended October 31, 2026"."""
    import test_earnings_live_outlook as real
    evidence = ("For the fiscal year ending January 31, 2028, Salesforce expects revenue of $50.0 "
                "billion to $50.5 billion.")
    kept, _ = _rows(real.DEC_TEXT + " " + evidence,
                    [_row("revenue", "full_year", "$50.0 billion", "$50.5 billion", evidence)],
                    fiscal_period=fiscal_period)
    assert kept == []


def test_the_quarter_end_reads_through_its_fiscal_year():
    text = "Salesforce Delivers Results for its third quarter fiscal 2027 ended October 31, 2026."
    assert efs._quarter_end([text]) == (2026, 10)


def test_a_q4_reports_next_year_after_this_year_is_later():
    this_year = "For this year, the company expects GAAP diluted EPS of $4.80 to $4.90."
    next_year = "For next year, the company expects GAAP diluted EPS of $5.40 to $5.60."
    text = ("Acme Corp Reports Fourth Quarter 2026 Results. Fourth quarter 2026 GAAP diluted EPS "
            f"of $1.20. Outlook. {this_year} {next_year}")
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$5.40", "$5.60", next_year),
                           _row("eps_gaap", "full_year", "$4.80", "$4.90", this_year)],
                    fiscal_period="Q4 2026")
    assert kept == [("eps_gaap", "full_year", 4.80, 4.90)]


def test_a_52_53_week_years_next_year_by_its_end_date_is_dropped():
    fy27 = ("For the fiscal year ending January 2, 2028, the company expects GAAP diluted EPS of "
            "$3.80 to $3.90.")
    fy28 = ("For the fiscal year ending December 31, 2028, the company expects GAAP diluted EPS of "
            "$4.05 to $4.15.")
    text = ("Acme Reports Third Quarter Fiscal 2027 Results. Acme today reported results for the "
            "quarter ended October 3, 2027. Third quarter GAAP diluted EPS of $1.20. Outlook. "
            f"{fy27} {fy28}")
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", fy28),
                           _row("eps_gaap", "full_year", "$3.80", "$3.90", fy27)],
                    fiscal_period="Q3 FY2027")
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]


@pytest.mark.parametrize("middle", [
    "Quarter-to-date, comparable sales for the four-week period ended October 25, 2026 rose 3%.",
    "Revenue was up from $2.4 billion in the quarter ended December 31, 2025.",
])
def test_the_quarter_end_is_never_a_week_periods_or_a_comparisons(middle):
    text = ("Acme Reports Third Quarter 2026 Results. Acme today reported results for the quarter "
            f"ended September 30, 2026. {middle}")
    assert efs._quarter_end([text]) == (2026, 9)
    reversed_text = ("Acme Reports Third Quarter 2026 Results. Quarter-to-date, comparable sales "
                     "for the period ended October 25, 2026 rose 3%. Acme reported results for "
                     "the quarter ended September 30, 2026.")
    assert efs._quarter_end([reversed_text]) == (2026, 9)


def test_an_earlier_week_periods_date_never_lowers_the_quarter_end():
    """The control: a holiday four-week period of last January is no quarter's end."""
    text = ("Acme Reports Third Quarter 2026 Results. Holiday sales for the four-week period ended "
            "January 3, 2026 rose 5%. Acme reported results for the quarter ended September 27, "
            "2026.")
    assert efs._quarter_end([text]) == (2026, 9)


@pytest.mark.parametrize("middle", [
    "The $200 million Beta milestone payment is to be recognized as revenue in the third quarter "
    "of fiscal 2027.",
    "The $200 million Beta milestone payment should be recorded as revenue in the third quarter of "
    "fiscal 2027.",
    "Acme would recognize the $200 million Beta payment as income in the third quarter of fiscal "
    "2027.",
    # Opens its sentence and names revenue: only the word that looks ahead refuses it.
    "Third quarter of fiscal 2027 Beta revenue is pending approval.",
    "Third quarter of fiscal 2027 Beta revenue opens a new segment.",
    "Third quarter of fiscal 2027 Beta revenue is seen at $1 billion.",
])
def test_modal_wording_never_sets_the_guided_year(middle):
    fy26 = "For fiscal 2026, the company expects GAAP diluted EPS of $3.80 to $3.90."
    fy27 = "For fiscal 2027, the company expects GAAP diluted EPS of $4.05 to $4.15."
    text = ("Acme Stores Reports Third Quarter Earnings. For the quarter ended November 1, 2026, "
            f"GAAP diluted EPS was $1.20. {middle} Outlook. {fy26} {fy27}")
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", fy27),
                           _row("eps_gaap", "full_year", "$3.80", "$3.90", fy26)],
                    fiscal_period="Q3")
    assert kept == [("eps_gaap", "full_year", 3.80, 3.90)]


@pytest.mark.parametrize("headline", [
    "Acme Reports Record Results; Ohio Plant Opening in Third Quarter of 2027.",
    "Acme Reports Record Results; Beta Approval Now Seen in Third Quarter of 2027.",
    "Acme Reports Record Results; Beta Revenue Pending, Now in Third Quarter 2027.",
    "Acme Announced That Its Ohio Plant Starts Up In the Third Quarter of 2027.",
    # A report verb, but about something else: only the verb's own lead accepts a quarter.
    "Acme announced its Ohio plant revenue doubles in the third quarter of 2027.",
    # "results" right after, but "into" moves the quarter.
    "Beta revenue falls into third quarter 2027 results.",
])
def test_a_headlines_future_event_never_sets_the_guided_year(headline):
    text = (f"{headline} Acme today reported revenue for the third quarter of $2.6 billion and GAAP "
            "diluted EPS of $1.20 for the quarter ended October 4, 2026. Outlook. "
            f"{_FY26} {_FY27}")
    assert efs.guided_fiscal_year(text, "Q3") in (None, 2026)
    kept, _ = _rows(text, [_row("eps_gaap", "full_year", "$4.05", "$4.15", _FY27), _R26],
                    fiscal_period="Q3")
    assert ("eps_gaap", "full_year", 4.05, 4.15) not in kept


@pytest.mark.parametrize("text,quarter,year", [
    ("Acme Announces Fiscal 2027 Third Quarter Financial Results", 3, 2027),
    ("Acme today reported record third quarter 2026 revenue of $2.6 billion.", 3, 2026),
])
def test_a_headline_that_reports_its_quarter_still_reads_its_year(text, quarter, year):
    assert efs.release_quarter_year(text, quarter) == year


def test_a_results_lead_reads_a_later_mentions_year():
    text = ("ACME REPORTS FIRST QUARTER EARNINGS. Acme's results for the first quarter of fiscal "
            "2027 were strong.")
    assert efs.release_quarter_year(text, 1) == 2027


@pytest.mark.parametrize("evidence", [
    "The company expects the acquisition completed during 2026 to add GAAP diluted EPS of $4.05 to "
    "$4.15.",
    "During 2026, Acme bought back $5 billion of stock and expects GAAP diluted EPS of $4.05 to "
    "$4.15.",
    "During fiscal 2026, the company expects GAAP diluted EPS of $4.05 to $4.15.",
])
def test_an_event_or_clause_year_never_names_next_years_row(evidence):
    kept, reasons = _rows(_Q3_HEAD + _PRELIM_2027 + evidence,
                          [_row("eps_gaap", "full_year", "$4.05", "$4.15", evidence)])
    assert kept == []
    assert reasons == "guide_year_later1"
