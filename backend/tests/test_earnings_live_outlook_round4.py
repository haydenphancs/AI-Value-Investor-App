"""Fourth review round on the Outlook rows, each pinned by a case that failed before its fix:

1. a label proves a row's metric and basis only: a row of two or more cells, revenue and a
   labelled EPS row too, is kept only when a column header places its low ("Raised Prior",
   "Current Guidance vs. Prior Guidance" and date columns place nothing), and a column word of a
   REPLACED guide alone ("Prior") marks the passage as new-beside-old;
2. a row's label word "guidance" / "outlook" ("Free cash flow guidance of approximately $500
   million") is no heading: it never cuts the passage after the "Current Prior" header;
3. a Low | High row is read by its period's slots ("Q4 2026 Full Year 2026 Low High Low High"),
   and a "Midpoint" column is allowed; a pair straddling two columns never is;
4. the ONE column header nearest the row decides: a heading's "Updated" over it and a row's
   "Current RPO growth" under it are no columns;
5. a basis header right under its outlook heading governs every period's rows stacked below it;
6. "Full Fiscal Year 2026" is a period name;
7. a prose guide printed beside the one it replaced ("raised to $X - $Y from $A - $B") keeps the
   guide in force only, never the old one or a pair of one end from each;
8. "between $X and $Y" is a range;
9. a loss guide printed "($0.12) to ($0.08)", "-$0.12 to -$0.08", or unsigned under the label's own
   "net loss per share" in a quarter whose verified actual is a loss, is kept negative;
10. a row label's own scale ("Revenue (in millions)") is a label word;
11. the ", or $1.05 to $1.08 on a non-GAAP basis" alternative of a GAAP range is read by its own
    trailing basis;
12. a footnote mark printed as text in a Low | High row's label ("Revenue (1)") is no cell.

Hermetic: the fixtures of `test_earnings_live_outlook.py`.
"""
from __future__ import annotations

from typing import Any, Dict, List

import pytest

import app.services.earnings_filing_service as efs

from test_earnings_live_outlook import _row, _rows_of
from test_earnings_live_outlook_hardening import _acme

_BASE = ("Acme Corp reported its third quarter. Revenue of $1.20 billion. Non-GAAP diluted EPS of "
         "$1.00. GAAP diluted EPS of $0.70. ")
_ADJ = "Non-GAAP diluted EPS $4.05 - $4.10 $3.90 - $3.95"
_REV = "Revenue $4.85 - $4.90 billion $4.80 - $4.84 billion"


def _kept(rows) -> List[Any]:
    return [(r.metric, r.period, r.low, r.high) for r in rows or ()]


def _with_revenue(rows):
    answer = _acme(rows)
    answer["revenue"] = {"value": 1.20, "unit": "billion", "quote": "Revenue of $1.20 billion."}
    return answer


def _one_basis(rows):
    answer = _acme(rows)
    del answer["eps_gaap_diluted"]
    return answer


# ── 1. a label never says which cell is the guide ───────────────────────────

_UNPLACED_HEADERS = [
    "Raised Prior",
    "Reaffirmed Prior",
    "Q3 Guidance Prior Guidance",
    "Current Guidance vs. Prior Guidance",
    "(as of December 3, 2026) (as of September 3, 2026)",
    "December 2026 September 2026",
]


@pytest.mark.parametrize("header", _UNPLACED_HEADERS)
@pytest.mark.parametrize("low, high", [("$3.90", "$3.95"), ("$4.05", "$4.10")],
                         ids=["old_column", "new_column"])
def test_a_labelled_two_range_row_no_header_places_is_dropped(header, low, high):
    """Before: kept from EITHER column (ok1), so the superseded $3.90-$3.95 was shown as today's
    guide. Nothing places the low, so blank beats a guess, whichever cell was picked."""
    text = _BASE + f"Fiscal 2026 Outlook {header} {_ADJ}"
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "full_year", low, high, _ADJ)]), text)
    assert rows is None and reasons["guidance_rows"] == "column_unclear1", reasons


@pytest.mark.parametrize("header", ["Current Guidance vs. Prior Guidance", "Raised Outlook Prior Outlook",
                                    "(as of December 3, 2026) (as of September 3, 2026)"])
def test_a_revenue_row_of_two_ranges_no_header_places_is_dropped(header):
    """Before: the old $4.80-$4.84 billion was kept as the full-year revenue guide (ok1)."""
    text = _BASE + f"Fiscal 2026 Outlook {header} {_REV}"
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "full_year", "$4.80", "$4.84 billion", _REV)]), text)
    assert rows is None and reasons["guidance_rows"] == "column_unclear1", reasons


def test_an_exact_current_prior_header_keeps_the_current_column_of_an_unlabelled_row():
    text = _BASE + "Fiscal 2026 Outlook Current Prior Diluted EPS $4.05 - $4.10 $3.90 - $3.95"
    evidence = "Diluted EPS $4.05 - $4.10 $3.90 - $3.95"
    rows, reasons = _rows_of(_one_basis([_row("eps_adjusted", "full_year", "$4.05", "$4.10",
                                              evidence)]), text)
    assert _kept(rows) == [("eps_adjusted", "full_year", 4.05, 4.10)], reasons
    rows, reasons = _rows_of(_one_basis([_row("eps_adjusted", "full_year", "$3.90", "$3.95",
                                              evidence)]), text)
    assert rows is None and reasons["guidance_rows"] == "wrong_column1", reasons


@pytest.mark.parametrize("header", ["Full Year 2026 Guidance Current Prior",
                                    "Fiscal 2026 Outlook Prior Guidance Current Guidance"])
def test_a_revenue_row_right_under_a_current_prior_header_is_read_by_its_columns(header):
    """Before: the header's last word ("Prior", "Current") read as the revenue label's, so the
    honest current column was dropped as a segment."""
    evidence = ("Revenue $4.85 - $4.90 billion $4.80 - $4.84 billion" if "Current Prior" in header
                else "Revenue $4.80 - $4.84 billion $4.85 - $4.90 billion")
    text = _BASE + f"{header} {evidence}"
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "full_year", "$4.85", "$4.90 billion", evidence)]), text)
    assert _kept(rows) == [("revenue", "full_year", 4.85e9, 4.90e9)], reasons
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "full_year", "$4.80", "$4.84 billion", evidence)]), text)
    assert rows is None and reasons["guidance_rows"] == "wrong_column1", reasons


def test_a_revenue_row_with_an_na_cell_is_one_cell():
    text = _BASE + "Fiscal 2026 Outlook Revenue $4.85 - $4.90 billion N/A Diluted EPS for it."
    evidence = "Revenue $4.85 - $4.90 billion N/A"
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "full_year", "$4.85", "$4.90 billion", evidence)]), text)
    assert _kept(rows) == [("revenue", "full_year", 4.85e9, 4.90e9)], reasons


# ── 2. a label's "guidance" is no heading ───────────────────────────────────


@pytest.mark.parametrize("row", [
    "Free cash flow guidance approximately $500 million $480 million",
    "Capital expenditures guidance of approximately $500 million $480 million",
    "Tax rate outlook ~21% 22%",
], ids=["guidance_approximately", "guidance_of_approximately", "outlook_tilde"])
def test_a_heading_word_inside_a_row_label_never_hides_the_columns(row):
    """Before: the row's "guidance" restarted the passage after "Current Prior", so the prior
    column's $3.90-$3.95 was kept (ok1)."""
    text = (_BASE + "Full Year 2026 Current Prior Revenue $4.85 - $4.90 billion $4.80 - $4.84 "
            f"billion {row} {_ADJ}")
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "full_year", "$3.90", "$3.95", _ADJ)]),
                             text)
    assert rows is None and reasons["guidance_rows"] == "wrong_column1", reasons
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "full_year", "$4.05", "$4.10", _ADJ)]),
                             text)
    assert _kept(rows) == [("eps_adjusted", "full_year", 4.05, 4.10)], reasons


def test_a_heading_followed_by_a_year_is_still_a_heading():
    assert efs._GUIDE_HEADING_RE.search("Outlook for 2026") is not None
    assert efs._GUIDE_HEADING_RE.search("Guidance in 2026") is not None
    assert efs._GUIDE_HEADING_RE.search("guidance of approximately $500") is None
    assert efs._GUIDE_HEADING_RE.search("outlook ~21%") is None


# ── 3. Low | High slots ─────────────────────────────────────────────────────

_PERIOD_LOW_HIGH = (_BASE + "Outlook Q4 2026 Full Year 2026 Low High Low High Revenue $1,250 "
                    "$1,290 $4,850 $4,900 (in millions)")
_PLH_EVIDENCE = "Revenue $1,250 $1,290 $4,850 $4,900"


def test_a_period_by_range_low_high_table_keeps_both_periods():
    """Before: dropped as not_a_range2 ("Low High" printed twice, four cells)."""
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "next_quarter", "$1,250", "$1,290", _PLH_EVIDENCE),
        _row("revenue", "full_year", "$4,850", "$4,900", _PLH_EVIDENCE)]), _PERIOD_LOW_HIGH)
    assert _kept(rows) == [("revenue", "next_quarter", 1.25e9, 1.29e9),
                           ("revenue", "full_year", 4.85e9, 4.90e9)], reasons


@pytest.mark.parametrize("period, low, high", [
    ("full_year", "$1,290", "$4,850"),        # straddles the two columns
    ("full_year", "$1,250", "$1,290"),        # the quarter's slots called the year's
    ("next_quarter", "$4,850", "$4,900"),     # the year's slots called the quarter's
], ids=["straddle", "quarter_as_year", "year_as_quarter"])
def test_a_pair_outside_its_periods_slots_is_no_range(period, low, high):
    rows, reasons = _rows_of(_with_revenue([_row("revenue", period, low, high, _PLH_EVIDENCE)]),
                             _PERIOD_LOW_HIGH)
    assert rows is None and reasons["guidance_rows"] == "not_a_range1", reasons


def test_a_low_high_midpoint_table_is_read():
    """Before: not_a_range1 (three cells)."""
    text = _BASE + "Fiscal 2026 Outlook Low High Midpoint Revenue $4,850 $4,900 $4,875 (in millions)"
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "full_year", "$4,850", "$4,900", "Revenue $4,850 $4,900 $4,875")]), text)
    assert _kept(rows) == [("revenue", "full_year", 4.85e9, 4.90e9)], reasons


def test_a_low_high_low_high_with_no_period_header_is_no_range():
    text = _BASE + "Fiscal 2026 Outlook Low High Low High Revenue $1,250 $1,290 $4,850 $4,900"
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "full_year", "$4,850", "$4,900", _PLH_EVIDENCE)]), text)
    assert rows is None and reasons["guidance_rows"] == "not_a_range1", reasons


# ── 4. the one header nearest the row ───────────────────────────────────────


@pytest.mark.parametrize("text", [
    _BASE + f"Updated Fiscal 2026 Outlook Current Prior {_ADJ}",
    _BASE + f"Updated Full Year 2026 Guidance Current Guidance Prior Guidance {_ADJ}",
    _BASE + ("Full Year 2026 Guidance Current Prior Revenue $4.85 - $4.90 billion $4.80 - $4.84 "
             f"billion Current RPO growth 10% 9% {_ADJ}"),
    _BASE + ("Full Year 2026 Guidance Current Prior Revenue $4.85 - $4.90 billion $4.80 - $4.84 "
             f"billion New ARR $50 million $45 million {_ADJ}"),
], ids=["updated_heading", "updated_heading_long_header", "current_rpo_row", "new_arr_row"])
def test_a_current_word_outside_the_header_is_no_column(text):
    """Before: column_unclear1, the honest current-column guide lost."""
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "full_year", "$4.05", "$4.10", _ADJ)]),
                             text)
    assert _kept(rows) == [("eps_adjusted", "full_year", 4.05, 4.10)], reasons
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "full_year", "$3.90", "$3.95", _ADJ)]),
                             text)
    assert rows is None and reasons["guidance_rows"] == "wrong_column1", reasons


@pytest.mark.parametrize("header", ["Prior Previous", "Current Updated"])
def test_a_header_of_two_columns_of_one_kind_is_unclear(header):
    text = _BASE + f"Fiscal 2026 Outlook {header} {_ADJ}"
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "full_year", "$4.05", "$4.10", _ADJ)]),
                             text)
    assert rows is None and reasons["guidance_rows"] == "column_unclear1", reasons


# ── 5. one basis header over stacked period rows ────────────────────────────


def test_a_basis_header_under_its_outlook_heading_governs_stacked_periods():
    """Before: only the quarter's pair was kept (column_unclear2+ok2)."""
    text = (_BASE + "Outlook GAAP Non-GAAP Fourth quarter 2026 Diluted EPS $0.80 - $0.84 $1.05 - "
            "$1.08 Full year 2026 Diluted EPS $3.00 - $3.04 $4.05 - $4.10")
    q4, fy = ("Diluted EPS $0.80 - $0.84 $1.05 - $1.08", "Diluted EPS $3.00 - $3.04 $4.05 - $4.10")
    rows, reasons = _rows_of(_acme([
        _row("eps_gaap", "next_quarter", "$0.80", "$0.84", q4),
        _row("eps_adjusted", "next_quarter", "$1.05", "$1.08", q4),
        _row("eps_gaap", "full_year", "$3.00", "$3.04", fy),
        _row("eps_adjusted", "full_year", "$4.05", "$4.10", fy)]), text)
    assert sorted(_kept(rows)) == sorted([("eps_gaap", "next_quarter", 0.80, 0.84),
                                          ("eps_adjusted", "next_quarter", 1.05, 1.08),
                                          ("eps_gaap", "full_year", 3.00, 3.04),
                                          ("eps_adjusted", "full_year", 4.05, 4.10)]), reasons


def test_a_results_heading_over_a_basis_header_still_ends_at_its_eps_row():
    text = (_BASE + "Third Quarter Results GAAP Non-GAAP Diluted EPS $0.70 $1.00 Fourth quarter "
            "2026 Diluted EPS $0.80 - $0.84 $1.05 - $1.08")
    rows, reasons = _rows_of(_acme([_row("eps_gaap", "next_quarter", "$0.80", "$0.84",
                                         "Diluted EPS $0.80 - $0.84 $1.05 - $1.08")]), text)
    assert rows is None and reasons["guidance_rows"] == "column_unclear1", reasons


# ── 6. "Full Fiscal Year" ───────────────────────────────────────────────────


@pytest.mark.parametrize("header", ["Fourth Quarter Fiscal Year 2026 Full Fiscal Year 2026",
                                    "Q4 2026 Full Fiscal Year 2026", "Q4 2026 Full Fiscal 2026"])
def test_a_full_fiscal_year_column_is_a_period(header):
    """Before: [] column_unclear2 for the first."""
    assert efs._GUIDE_PERIOD_HEADER_RE.search(header) is not None
    text = _BASE + f"Outlook {header} Diluted EPS $1.05 - $1.08 $4.05 - $4.10"
    evidence = "Diluted EPS $1.05 - $1.08 $4.05 - $4.10"
    rows, reasons = _rows_of(_one_basis([
        _row("eps_adjusted", "next_quarter", "$1.05", "$1.08", evidence),
        _row("eps_adjusted", "full_year", "$4.05", "$4.10", evidence)]), text)
    assert _kept(rows) == [("eps_adjusted", "next_quarter", 1.05, 1.08),
                           ("eps_adjusted", "full_year", 4.05, 4.10)], reasons


def test_a_quarter_of_a_fiscal_year_alone_is_no_period_header():
    assert efs._GUIDE_PERIOD_HEADER_RE.search("Q4 Fiscal Year 2026 Outlook") is None
    assert efs._GUIDE_PERIOD_HEADER_RE.search("Fourth Quarter Fiscal Year 2026 Outlook") is None


# ── 7. a raise printed beside the guide it replaced ─────────────────────────

_F1 = ("Acme raised its full year revenue guidance from $4.80 billion - $4.84 billion to "
       "$4.85 billion - $4.90 billion.")
_F2 = "Acme raised its full year non-GAAP diluted EPS guidance to $4.05 - $4.10 from $3.90 - $3.95."
_F3 = "Acme raised its full year adjusted EPS outlook from $3.90 to $3.95 to $4.05 to $4.10."
_F5 = ("Acme raised its full year revenue guidance to a range of $4.85 billion to $4.90 billion, "
       "from a range of $4.80 billion to $4.84 billion.")
_F6 = "Acme raised its full year revenue guidance to $4.85 billion from $4.80 billion."
_F7 = ("Acme lowered its full year non-GAAP diluted EPS guidance to $3.80 to $3.85 from $3.90 to "
       "$3.95.")


def _sentence(text: str) -> str:
    return text.rstrip(".")


@pytest.mark.parametrize("text, metric, low, high, reason", [
    (_F1, "revenue", "$4.80 billion", "$4.84 billion", "superseded1"),
    (_F1, "revenue", "$4.84 billion", "$4.85 billion", "superseded1"),
    (_F2, "eps_adjusted", "$3.90", "$3.95", "superseded1"),
    (_F3, "eps_adjusted", "$3.90", "$3.95", "superseded1"),
    (_F3, "eps_adjusted", "$3.95", "$4.05", "range_chain1"),
    (_F5, "revenue", "$4.80 billion", "$4.84 billion", "superseded1"),
    (_F6, "revenue", "$4.80 billion", "$4.80 billion", "superseded1"),
    (_F7, "eps_adjusted", "$3.90", "$3.95", "superseded1"),
], ids=["from_to_old", "from_to_straddle", "to_from_old", "to_chain_old", "to_chain_straddle",
        "range_of_old", "single_old", "lowered_old"])
def test_the_guide_a_raise_replaced_is_never_shown(text, metric, low, high, reason):
    """Before: each was kept (ok1) as today's full-year guide, the old range then tagged
    'maintained' against the prior release."""
    rows, reasons = _rows_of(_with_revenue([_row(metric, "full_year", low, high,
                                                 _sentence(text))]), _BASE + text)
    assert rows is None and reasons["guidance_rows"] == reason, reasons


@pytest.mark.parametrize("text, metric, low, high, values", [
    (_F1, "revenue", "$4.85 billion", "$4.90 billion", (4.85e9, 4.90e9)),
    (_F2, "eps_adjusted", "$4.05", "$4.10", (4.05, 4.10)),
    (_F3, "eps_adjusted", "$4.05", "$4.10", (4.05, 4.10)),
    (_F5, "revenue", "$4.85 billion", "$4.90 billion", (4.85e9, 4.90e9)),
    (_F6, "revenue", "$4.85 billion", "$4.85 billion", (4.85e9, 4.85e9)),
    (_F7, "eps_adjusted", "$3.80", "$3.85", (3.80, 3.85)),
], ids=["from_to", "to_from", "to_chain", "range_of", "single", "lowered"])
def test_the_guide_in_force_of_a_raise_is_kept(text, metric, low, high, values):
    rows, reasons = _rows_of(_with_revenue([_row(metric, "full_year", low, high,
                                                 _sentence(text))]), _BASE + text)
    assert _kept(rows) == [(metric, "full_year", *values)], reasons


@pytest.mark.parametrize("sentence", [
    "For the fourth quarter Acme expects non-GAAP diluted EPS to range from $1.05 to $1.08.",
    "For the fourth quarter Acme expects non-GAAP diluted EPS from $1.05 to $1.08.",
    "For the fourth quarter Acme expects adjusted EPS from $1.05 to $1.08.",
    "For the fourth quarter Acme expects non-GAAP diluted EPS in a range from $1.05 to $1.08.",
], ids=["range_from", "bare_from", "adjusted_from", "in_a_range_from"])
def test_a_from_that_opens_the_range_itself_is_kept(sentence):
    evidence = sentence[sentence.index("Acme"):].rstrip(".")
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "next_quarter", "$1.05", "$1.08",
                                         evidence)]), _BASE + sentence)
    assert _kept(rows) == [("eps_adjusted", "next_quarter", 1.05, 1.08)], reasons


def test_a_raise_from_one_figure_to_another_is_no_range():
    """"raised ... from $4.80 billion to $4.85 billion" names an old figure and a new one, never a
    range of $4.80-$4.85 billion."""
    sentence = "Acme raised its full year revenue guidance from $4.80 billion to $4.85 billion."
    rows, reasons = _rows_of(_with_revenue([_row("revenue", "full_year", "$4.80 billion",
                                                 "$4.85 billion", _sentence(sentence))]),
                             _BASE + sentence)
    assert rows is None and reasons["guidance_rows"] == "superseded1", reasons


# ── 8. "between $X and $Y" ──────────────────────────────────────────────────


@pytest.mark.parametrize("sentence, metric, low, high, values", [
    ("Fourth quarter net sales are expected to be between $1.25 billion and $1.29 billion.",
     "revenue", "$1.25 billion", "$1.29 billion", (1.25e9, 1.29e9)),
    ("Fourth quarter net sales are expected to be between $1.25 and $1.29 billion.",
     "revenue", "$1.25", "$1.29 billion", (1.25e9, 1.29e9)),
    ("For the fourth quarter, non-GAAP diluted EPS is expected to be between $1.05 and $1.08.",
     "eps_adjusted", "$1.05", "$1.08", (1.05, 1.08)),
], ids=["revenue", "revenue_one_scale", "eps"])
def test_a_between_and_range_is_kept(sentence, metric, low, high, values):
    """Before: not_a_range1."""
    rows, reasons = _rows_of(_with_revenue([_row(metric, "next_quarter", low, high,
                                                 _sentence(sentence))]), _BASE + sentence)
    assert _kept(rows) == [(metric, "next_quarter", *values)], reasons


def test_one_end_of_a_between_range_is_no_guide_of_one():
    sentence = "Fourth quarter net sales are expected to be between $1.25 billion and $1.29 billion."
    for end in ("$1.25 billion", "$1.29 billion"):
        rows, reasons = _rows_of(_with_revenue([_row("revenue", "next_quarter", end, end,
                                                     _sentence(sentence))]), _BASE + sentence)
        assert rows is None and reasons["guidance_rows"] == "range_end_as_single1", reasons


@pytest.mark.parametrize("sentence", [
    "Acme expects fourth quarter revenue of $1.25 billion and $1.29 billion of bookings.",
    "Acme expects fourth quarter revenue of $1.25 billion and non-GAAP diluted EPS of $1.29.",
], ids=["no_between", "two_metrics"])
def test_a_bare_and_is_no_range(sentence):
    high = "$1.29 billion" if "bookings" in sentence else "$1.29"
    rows, reasons = _rows_of(_with_revenue([_row("revenue", "next_quarter", "$1.25 billion", high,
                                                 _sentence(sentence))]), _BASE + sentence)
    assert rows is None and reasons["guidance_rows"] == "not_a_range1", reasons


# ── 9. loss guides ──────────────────────────────────────────────────────────

_LOSS_BASE = ("Acme Biotech reported its third quarter. Revenue of $0.9 billion. GAAP net loss per "
              "share of $(0.10). Non-GAAP net loss per share of $(0.05). ")


def _loss(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"is_quarterly_results": True, "currency": "USD", "fiscal_period": "Q3 2026",
            "eps_gaap_diluted": {"value": -0.10, "quote": "GAAP net loss per share of $(0.10)."},
            "eps_adjusted_diluted": {"value": -0.05,
                                     "quote": "Non-GAAP net loss per share of $(0.05)."},
            "guidance_rows": [row]}


@pytest.mark.parametrize("sentence, low, high", [
    ("For the fourth quarter Acme expects GAAP net loss per share of ($0.12) to ($0.08).",
     "($0.12)", "($0.08)"),
    ("For the fourth quarter Acme expects GAAP net loss per share of ($0.12) to ($0.08).",
     "$0.12", "$0.08"),
    ("Fourth quarter outlook GAAP net loss per share ($0.12) - ($0.08) for the quarter.",
     "($0.12)", "($0.08)"),
    ("For the fourth quarter Acme expects GAAP EPS of -$0.12 to -$0.08.", "-$0.12", "-$0.08"),
    ("For the fourth quarter Acme expects GAAP net loss per share of $0.12 to $0.08.",
     "$0.12", "$0.08"),
    ("For the fourth quarter Acme expects GAAP net loss per share of $0.08 to $0.12.",
     "$0.08", "$0.12"),
], ids=["parens_outside", "parens_outside_bare_spans", "table_parens", "leading_minus",
        "unsigned_under_loss_label", "unsigned_ascending"])
def test_a_loss_guide_is_kept_negative(sentence, low, high):
    """Before: not_a_range1 for the signed shapes, loss_wording1 for the unsigned ones."""
    start = sentence.index("GAAP")
    evidence = sentence[start:].rstrip(".")
    rows, reasons = _rows_of(_loss(_row("eps_gaap", "next_quarter", low, high, evidence)),
                             _LOSS_BASE + sentence)
    assert _kept(rows) == [("eps_gaap", "next_quarter", -0.12, -0.08)], reasons


def test_a_loss_word_not_the_labels_own_still_drops_unsigned_figures():
    sentence = "For the fourth quarter Acme expects an operating loss and GAAP EPS of $0.12 to $0.08."
    rows, reasons = _rows_of(_loss(_row("eps_gaap", "next_quarter", "$0.12", "$0.08",
                                        "an operating loss and GAAP EPS of $0.12 to $0.08")),
                             _LOSS_BASE + sentence)
    assert rows is None and reasons["guidance_rows"] == "loss_wording1", reasons


# ── 10. a scale in the row label ────────────────────────────────────────────


@pytest.mark.parametrize("label", ["Revenue (in millions)", "Revenue ($ in millions)",
                                   "Total revenue ($ in millions)"])
def test_a_row_labels_own_scale_is_a_label_word(label):
    """Before: label1."""
    text = _BASE + f"Fourth Quarter Outlook {label} $1,250 - $1,290 for the quarter."
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "next_quarter", "$1,250", "$1,290", f"{label} $1,250 - $1,290")]), text)
    assert _kept(rows) == [("revenue", "next_quarter", 1.25e9, 1.29e9)], reasons


# ── 11. ", or ... on a non-GAAP basis" ──────────────────────────────────────


@pytest.mark.parametrize("sentence", [
    "For the fourth quarter, Acme expects GAAP diluted EPS of $0.80 to $0.84, or $1.05 to $1.08 "
    "on a non-GAAP basis.",
    "For the fourth quarter, Acme expects diluted EPS of $0.80 to $0.84 on a GAAP basis, or $1.05 "
    "to $1.08 on a non-GAAP basis.",
], ids=["leading_gaap", "both_trailing"])
def test_the_or_alternative_is_read_by_its_own_basis(sentence):
    """Before: the adjusted row was dropped as label1 (GAAP kept alone)."""
    evidence = sentence[sentence.index("Acme"):].rstrip(".")
    rows, reasons = _rows_of(_acme([
        _row("eps_gaap", "next_quarter", "$0.80", "$0.84", evidence),
        _row("eps_adjusted", "next_quarter", "$1.05", "$1.08", evidence)]), _BASE + sentence)
    assert sorted(_kept(rows)) == [("eps_adjusted", "next_quarter", 1.05, 1.08),
                                   ("eps_gaap", "next_quarter", 0.80, 0.84)], reasons


def test_an_or_alternative_naming_no_basis_stays_dropped():
    sentence = "For the fourth quarter, Acme expects GAAP diluted EPS of $0.80 to $0.84, or $1.05 to $1.08."
    evidence = sentence[sentence.index("Acme"):].rstrip(".")
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "next_quarter", "$1.05", "$1.08",
                                         evidence)]), _BASE + sentence)
    assert rows is None and reasons["guidance_rows"] == "label1", reasons


def test_an_or_alternative_of_the_other_basis_is_the_wrong_basis():
    sentence = ("For the fourth quarter, Acme expects GAAP diluted EPS of $0.80 to $0.84, or $1.05 "
                "to $1.08 on a non-GAAP basis.")
    evidence = sentence[sentence.index("Acme"):].rstrip(".")
    rows, reasons = _rows_of(_acme([_row("eps_gaap", "next_quarter", "$1.05", "$1.08",
                                         evidence)]), _BASE + sentence)
    assert rows is None and reasons["guidance_rows"] == "wrong_basis1", reasons


# ── 12. a plain-text footnote mark ──────────────────────────────────────────


def test_a_plain_footnote_mark_in_a_low_high_label_is_no_cell():
    """Before: not_a_range2 (the "(1)" read as the row's first cell)."""
    html = ("<p>Acme Corp reported its third quarter. Revenue of $1.20 billion. Non-GAAP diluted "
            "EPS of $1.00. GAAP diluted EPS of $0.70.</p><p>Fourth Quarter Outlook</p><table>"
            "<tr><td></td><td>Low</td><td>High</td></tr>"
            "<tr><td>Revenue (1)</td><td>$</td><td>1,250</td><td>$</td><td>1,290</td></tr>"
            "<tr><td>Non-GAAP diluted EPS (2)</td><td>$</td><td>1.05</td><td>$</td><td>1.08</td>"
            "</tr></table>")
    text = efs._release_text(html, "ex991.htm")
    rev = text[text.index("Revenue (1)"):text.index("1,290") + 5]
    eps = text[text.index("Non-GAAP diluted EPS (2)"):text.index("1.08") + 4]
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "next_quarter", "1,250", "1,290", rev),
        _row("eps_adjusted", "next_quarter", "1.05", "1.08", eps)]), text)
    assert _kept(rows) == [("revenue", "next_quarter", 1.25e9, 1.29e9),
                           ("eps_adjusted", "next_quarter", 1.05, 1.08)], reasons


@pytest.fixture(autouse=True)
def _outlook_table_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test here is about the table, so its switch is on whatever the environment says;
    the switch's OFF state is pinned in `test_earnings_live_outlook_switch.py`."""
    from app.config import settings as _settings
    monkeypatch.setattr(_settings, "EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED", True)
