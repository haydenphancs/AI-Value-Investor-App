"""Review findings on the Outlook rows (plan C1-C2), each pinned by a case that failed before its
fix: a GAAP / non-GAAP column swap, a guided loss printed without a sign, one end of a range read
as a guide of one, a fiscal Q1 tagged against last year's guide, a restart that lost the prior
read, and the prior delivery's loop over a dict that can grow under it.

Hermetic: the fakes and fixtures of `test_earnings_live_outlook.py`.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Dict, List

import pytest

import app.services.earnings_filing_service as efs
from app.utils.market_hours import ET

from test_earnings_live_outlook import (  # noqa: F401  (`watcher` is a fixture)
    AUG_ACC, CIK, DEC_ACC, DEC_TEXT, REPORT, _AUG_8K, _DEC_8K, _FY_EPS, _FY_REV, _Model,
    _PRIOR, _Q4_EPS, _SEC, _dec_answer, _guide, _no_sleep, _only, _payload_rows, _row,
    _rows_of, _submissions, _8k, watcher,
)

# ── GAAP vs adjusted: the column a two-column table row prints ──────────────


@pytest.mark.parametrize("row", [
    # CRM's table prints GAAP first, Non-GAAP second: the first range is never the adjusted one.
    _row("eps_adjusted", "full_year", "$10.63", "$10.65", _FY_EPS),
    _row("eps_gaap", "full_year", "$17.31", "$17.33", _FY_EPS),
    _row("eps_gaap", "next_quarter", "$3.39", "$3.41", _Q4_EPS),
    # Evidence cut before the second column: the release still prints it there.
    _row("eps_adjusted", "full_year", "$10.63", "$10.65",
         "Diluted net income per share $10.63 - $10.65"),
])
def test_an_eps_range_from_the_other_column_is_dropped(row):
    rows, reasons = _only(row)
    assert rows is None and reasons["guidance_rows"] == "wrong_column1"


def test_a_fully_swapped_pair_shows_no_eps_and_no_false_lowered_tag():
    rows, reasons = _rows_of(_dec_answer([
        _row("eps_adjusted", "full_year", "$10.63", "$10.65", _FY_EPS),
        _row("eps_gaap", "full_year", "$17.31", "$17.33", _FY_EPS),
        _row("revenue", "full_year", "$46.25", "$46.40 billion", _FY_REV),
    ]))
    assert [(r.metric, r.period) for r in rows] == [("revenue", "full_year")]
    assert reasons["guidance_rows"] == "ok1+wrong_column2"


def test_the_right_columns_still_read():
    rows, reasons = _rows_of(_dec_answer())
    assert reasons["guidance_rows"] == "ok6"


# ── GAAP vs adjusted: the words of a sentence ───────────────────────────────

_ACME = ("Acme Corp reported its third quarter. Revenue of $1.20 billion. Non-GAAP diluted EPS of "
         "$1.00. GAAP diluted EPS of $0.70. Outlook: for the fourth quarter Acme expects GAAP "
         "diluted EPS of $0.80 to $0.84 and non-GAAP diluted EPS of $1.05 to $1.08.")


def _acme(rows: List[Dict[str, Any]], text: str = _ACME) -> Dict[str, Any]:
    return {"is_quarterly_results": True, "currency": "USD", "fiscal_period": "Q3 2026",
            "eps_adjusted_diluted": {"value": 1.00, "quote": "Non-GAAP diluted EPS of $1.00."},
            "eps_gaap_diluted": {"value": 0.70, "quote": "GAAP diluted EPS of $0.70."},
            "guidance_rows": rows}


def test_a_gaap_figure_called_adjusted_is_dropped_by_its_words():
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "next_quarter", "$0.80", "$0.84",
                                         "Acme expects GAAP diluted EPS of $0.80 to $0.84")]),
                             _ACME)
    assert rows is None and reasons["guidance_rows"] == "wrong_basis1"


def test_the_named_basis_reads_both_rows_of_one_sentence():
    evidence = ("Acme expects GAAP diluted EPS of $0.80 to $0.84 and non-GAAP diluted EPS of "
                "$1.05 to $1.08")
    rows, reasons = _rows_of(_acme([
        _row("eps_gaap", "next_quarter", "$0.80", "$0.84", evidence),
        _row("eps_adjusted", "next_quarter", "$1.05", "$1.08", evidence),
    ]), _ACME)
    assert [(r.metric, r.low, r.high) for r in rows] == [
        ("eps_adjusted", 1.05, 1.08), ("eps_gaap", 0.80, 0.84)], reasons


def test_two_bases_named_ahead_of_two_ranges_is_unclear():
    text = (f"{_ACME} For the year Acme expects GAAP and non-GAAP diluted EPS of $3.10 to $3.20 "
            "and $3.90 to $4.00.")
    evidence = "Acme expects GAAP and non-GAAP diluted EPS of $3.10 to $3.20 and $3.90 to $4.00"
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "full_year", "$3.90", "$4.00",
                                         evidence)]), text)
    assert rows is None and reasons["guidance_rows"] == "basis_unclear1"


def test_guides_ranked_against_their_own_actuals_drop_both():
    """The bases come from a COLUMN header, not the rows' own words, and the guides rank them the
    other way round from the quarter's verified actuals (adjusted $1.00 over GAAP $0.70): one of
    them is misread (a header that is not this row's), so neither is shown. Rows whose own words
    name their bases are read as printed: test_earnings_live_outlook_round2."""
    text = f"{_ACME} Full year outlook GAAP Non-GAAP Diluted EPS $4.10 - $4.20 $3.10 - $3.20 for it."
    evidence = "Diluted EPS $4.10 - $4.20 $3.10 - $3.20"
    rows, reasons = _rows_of(_acme([
        _row("eps_gaap", "full_year", "$4.10", "$4.20", evidence),
        _row("eps_adjusted", "full_year", "$3.10", "$3.20", evidence),
    ]), text)
    assert rows is None and reasons["guidance_rows"] == "basis_order2"


def test_a_two_range_row_with_no_basis_header_is_dropped():
    text = f"{_ACME} Full year outlook. Diluted EPS $3.10 - $3.20 $3.90 - $4.00 for the year."
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "full_year", "$3.90", "$4.00",
                                         "Diluted EPS $3.10 - $3.20 $3.90 - $4.00")]), text)
    assert rows is None and reasons["guidance_rows"] == "column_unclear1"


# ── a guided loss printed without a sign ────────────────────────────────────

_NEAR_EVEN = ("Beta Inc reported its third quarter. Revenue of $0.30 billion. Non-GAAP net income "
              "per diluted share of $0.05. Outlook: for the fourth quarter Beta expects non-GAAP "
              "net loss per share of $0.03 to $0.05. Beta expects non-GAAP net income (loss) per "
              "share of $0.04 to $0.06 for the fourth quarter, in the other case.")


def _beta(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"is_quarterly_results": True, "currency": "USD", "fiscal_period": "Q3 2026",
            "eps_adjusted_diluted": {
                "value": 0.05, "quote": "Non-GAAP net income per diluted share of $0.05."},
            "guidance_rows": [row]}


def test_a_loss_printed_without_a_sign_is_never_a_profit():
    rows, reasons = _rows_of(_beta(_row(
        "eps_adjusted", "next_quarter", "$0.03", "$0.05",
        "Beta expects non-GAAP net loss per share of $0.03 to $0.05")), _NEAR_EVEN)
    assert rows is None and reasons["guidance_rows"] == "loss_wording1"


def test_a_table_label_income_loss_is_no_loss():
    rows, reasons = _rows_of(_beta(_row(
        "eps_adjusted", "next_quarter", "$0.04", "$0.06",
        "Beta expects non-GAAP net income (loss) per share of $0.04 to $0.06")), _NEAR_EVEN)
    assert [(r.low, r.high) for r in rows] == [(0.04, 0.06)], reasons


# ── one end of a range is no guide of one ───────────────────────────────────


@pytest.mark.parametrize("row", [
    _row("revenue", "full_year", "$46.40 billion", "$46.40 billion", _FY_REV),
    _row("revenue", "full_year", "$46.25", "$46.25", _FY_REV),
    _row("eps_adjusted", "full_year", "$17.33", "$17.33", _FY_EPS),
    _row("eps_adjusted", "next_quarter", "$3.41", "$3.41", _Q4_EPS),
    # The evidence cut after the low end: the release joins it to its high end.
    _row("revenue", "full_year", "$46.25", "$46.25", "Revenue $46.25"),
])
def test_one_end_of_a_printed_range_is_dropped(row):
    rows, reasons = _only(row)
    assert rows is None and reasons["guidance_rows"] == "range_end_as_single1"


def test_a_real_guide_of_one_is_still_kept():
    text = f"{DEC_TEXT} For the fourth quarter, Salesforce expects non-GAAP EPS of $3.40."
    rows, _ = _only(_row("eps_adjusted", "next_quarter", "$3.40", "$3.40",
                         "Salesforce expects non-GAAP EPS of $3.40."), text)
    assert [(r.low, r.high) for r in rows] == [(3.40, 3.40)]


# ── the tag: a full-year move too big to be a change of guide ───────────────


@pytest.mark.parametrize("row, tag", [
    (_guide("eps_adjusted", "full_year", 10.63, 10.65), None),     # -36%: a swap, not a cut
    (_guide("revenue", "full_year", 56.0e9, 56.2e9), None),        # +21%
    (_guide("revenue", "full_year", 52.0e9, 52.2e9), "raised"),    # +12.7%
    (_guide("eps_adjusted", "full_year", 15.0, 15.1), "lowered"),  # -9.7%
])
def test_a_full_year_move_past_the_bound_carries_no_tag(row, tag):
    assert efs.outlook_change(row, _PRIOR, 3) == tag


# ── a fiscal Q1 never compares with last year's guide ───────────────────────


_Q1_DAY = date(2027, 5, 12)
_Q1_ACC = "0001108524-27-000080"


def _q1_record():
    return _submissions([
        _8k(_Q1_ACC, "2027-05-12"),
        _8k("0001108524-27-000040", "2027-03-30"),     # Q4 FY27: 43 days, too new
        _8k("0001108524-26-000258", "2026-11-10"),     # Q3 FY27: 183 days, last year's guide
    ])


def test_a_fiscal_q1_reads_no_release_older_than_its_bound():
    assert efs.find_prior_release(_q1_record(), _Q1_DAY, not_accession=_Q1_ACC,
                                  max_days=efs.prior_release_max_days(1)) is None
    # Any other quarter keeps the 200-day reach.
    assert efs.prior_release_max_days(2) == efs.PRIOR_RELEASE_MAX_DAYS
    assert efs.prior_release_max_days(1) < 180


def test_a_fiscal_q1_release_queues_no_prior_from_last_year():
    w = efs.EarningsFilingWatcher()
    figures = efs.FilingFigures(accession=_Q1_ACC, accepted_at=None, url=None,
                                fiscal_period="Q1 FY28",
                                guidance_rows=(_guide("revenue", "full_year", 4.4e9, 4.5e9),))
    filing = efs.ResultsFiling(_Q1_ACC, _Q1_DAY, None, "crm-q1.htm")
    w._queue_prior("CRM", CIK, _Q1_DAY, filing, figures, _q1_record())
    assert not w.has_prior_waiting(_Q1_DAY) and _Q1_ACC in w._priors_done


# ── a restart keeps the prior read ──────────────────────────────────────────

_INDEX_URL = ("https://www.sec.gov/Archives/edgar/data/1108524/000110852426000258/"
              "0001108524-26-000258-index.htm")
_LATER = datetime(2026, 12, 2, 16, 30, tzinfo=ET).astimezone(timezone.utc)
_LATEST = datetime(2026, 12, 2, 16, 45, tzinfo=ET).astimezone(timezone.utc)


def _restored() -> efs.FilingFigures:
    figures, _ = efs.verify_extraction(_dec_answer(), DEC_TEXT, accession=DEC_ACC,
                                       accepted_at=datetime(2026, 12, 2, 21, 5,
                                                            tzinfo=timezone.utc),
                                       url=_INDEX_URL, symbol="CRM")
    assert figures is not None and figures.prior_accession is None
    return figures


@pytest.mark.asyncio
async def test_a_restored_filing_still_gets_its_prior_read(watcher):
    watcher.restore("CRM", REPORT, _restored())
    assert watcher.has_prior_waiting(REPORT)
    sec, model, delivered = _SEC(), _Model(), []

    async def on_prior(symbol, day, figures):
        delivered.append((symbol, day, figures))

    for at in (_LATER, _LATEST):
        await watcher.run_once(at, [], REPORT, sec=sec, gemini=model, cik_map={"CRM": CIK},
                               sleep=_no_sleep, on_prior=on_prior)
    assert sec.calls.count("sub:0001108524") == 1, sec.calls
    assert model.tags == ["earnings_live_extract_prior"]
    ((symbol, day, figures),) = delivered
    assert (symbol, day, figures.prior_accession) == ("CRM", REPORT, AUG_ACC)
    assert [r["change"] for r in _payload_rows(figures)] == ["new", "raised", "new", "raised"]
    assert not watcher.has_prior_waiting(REPORT)


@pytest.mark.asyncio
async def test_a_restored_filing_with_no_link_settles_with_no_tag(watcher):
    restored = efs.FilingFigures(**{**_restored().__dict__, "url": None})
    watcher.restore("CRM", REPORT, restored)
    sec, model = _SEC(), _Model()
    await watcher.run_once(_LATER, [], REPORT, sec=sec, gemini=model, cik_map={"CRM": CIK},
                           sleep=_no_sleep)
    assert sec.calls == [] and model.tags == [] and not watcher.has_prior_waiting(REPORT)


# ── the prior delivery survives a restore that grows the watch ──────────────


@pytest.mark.asyncio
async def test_a_watch_added_during_the_prior_delivery_never_ends_the_round(watcher):
    sec, model, delivered = _SEC(), _Model(), []

    async def on_prior(symbol, day, figures):
        delivered.append(symbol)
        # The FMP loop's restore_filings runs beside this one and adds a sheet day's watch.
        watcher.restore("ZZZ", date(2026, 12, 1), efs.FilingFigures(
            accession="0000000001-26-000001", accepted_at=None, url=None, revenue=1.0))

    await watcher.run_once(datetime(2026, 12, 2, 16, 10, tzinfo=ET).astimezone(timezone.utc),
                           ["CRM"], REPORT, sec=sec, gemini=model, cik_map={"CRM": CIK},
                           sleep=_no_sleep, on_prior=on_prior)
    assert delivered == ["CRM"]


@pytest.fixture(autouse=True)
def _outlook_table_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test here is about the table, so its switch is on whatever the environment says;
    the switch's OFF state is pinned in `test_earnings_live_outlook_switch.py`."""
    from app.config import settings as _settings
    monkeypatch.setattr(_settings, "EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED", True)
