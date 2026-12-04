"""Third review round on the Outlook rows (plan Part C), each pinned by a case that failed before
its fix:

1. words naming an EPS row's basis prove the BASIS only: a guide printed beside the one it
   replaced ("Current Prior") still has to say which cell is the guide in force, revenue too;
2. a Low | High row is a range only when it is exactly its two cells, under one "Low High" and no
   new-beside-old columns ("Updated Low High Previous Low High");
3. a basis header is never borrowed from a results table across an outlook heading, or across
   another EPS row;
4. a basis named right after the figures ("$0.80 to $0.84 on a GAAP basis") is read;
5. "Q4 Fiscal Year 2026" is ONE period, never a period-column header;
6. a prior read cut by a busy round's short deadline is no try: it waits for a calm round;
7. failed prior tries rest between them, so a few minutes of an outage never settle it for good;
8. a prior owed for an earlier day (a restore the morning after, a read owed at 22:00) is read
   on a later day's rounds.

Hermetic: the fakes and fixtures of `test_earnings_live_outlook.py`.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timezone
from typing import Any, List

import pytest

import app.services.earnings_filing_service as efs
from app.utils.market_hours import ET

from test_earnings_live_outlook import (  # noqa: F401  (`watcher`: a fixture)
    AUG_ACC, CIK, REPORT, _Model, _SEC, _no_sleep, _payload_rows, _row, _rows_of, watcher,
)
from test_earnings_live_outlook_hardening import _acme, _restored

_BASE = ("Acme Corp reported its third quarter. Revenue of $1.20 billion. Non-GAAP diluted EPS of "
         "$1.00. GAAP diluted EPS of $0.70. ")


def _kept(rows) -> List[Any]:
    return [(r.metric, r.period, r.low, r.high) for r in rows or ()]


def _one_basis(rows):
    answer = _acme(rows)
    del answer["eps_gaap_diluted"]
    return answer


def _with_revenue(rows):
    answer = _acme(rows)
    answer["revenue"] = {"value": 1.20, "unit": "billion", "quote": "Revenue of $1.20 billion."}
    return answer


# ── 1. a new guide beside the one it replaced ───────────────────────────────

_CURRENT_PRIOR = (_BASE + "Full Year 2026 Guidance Current Prior Non-GAAP diluted EPS $4.05 - "
                  "$4.10 $3.90 - $3.95 GAAP diluted EPS $3.00 - $3.04 $2.90 - $2.94")
_ADJ = "Non-GAAP diluted EPS $4.05 - $4.10 $3.90 - $3.95"


def test_a_labelled_row_read_from_the_prior_column_is_dropped():
    """Before: the label's "Non-GAAP" skipped every column check, so the superseded $3.90-$3.95
    was shown as the current full-year guide (ok1)."""
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "full_year", "$3.90", "$3.95", _ADJ)]),
                             _CURRENT_PRIOR)
    assert rows is None and reasons["guidance_rows"] == "wrong_column1", reasons


def test_the_current_column_of_that_table_is_kept():
    rows, reasons = _rows_of(_acme([
        _row("eps_adjusted", "full_year", "$4.05", "$4.10", _ADJ),
        _row("eps_gaap", "full_year", "$3.00", "$3.04",
             "GAAP diluted EPS $3.00 - $3.04 $2.90 - $2.94"),
    ]), _CURRENT_PRIOR)
    assert _kept(rows) == [("eps_adjusted", "full_year", 4.05, 4.10),
                           ("eps_gaap", "full_year", 3.00, 3.04)], reasons


def test_a_revenue_row_read_from_the_prior_column_is_dropped():
    text = (_BASE + "Fiscal 2026 Outlook Previous Guidance Updated Guidance Revenue $4.80 - $4.84 "
            "billion $4.85 - $4.90 billion")
    evidence = "Revenue $4.80 - $4.84 billion $4.85 - $4.90 billion"
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "full_year", "$4.80", "$4.84 billion", evidence)]), text)
    assert rows is None and reasons["guidance_rows"] == "wrong_column1", reasons
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "full_year", "$4.85", "$4.90 billion", evidence)]), text)
    assert _kept(rows) == [("revenue", "full_year", 4.85e9, 4.90e9)], reasons


def test_an_updated_heading_over_one_guide_drops_nothing():
    """One column word is a heading over ONE guide ("Updated Fiscal 2026 Outlook"), never a
    new-beside-old table: its period columns still read."""
    text = (_BASE + "Updated Fiscal 2026 Outlook Q4 2026 Full Year 2026 Non-GAAP diluted EPS "
            "$1.05 - $1.08 $4.05 - $4.10")
    evidence = "Non-GAAP diluted EPS $1.05 - $1.08 $4.05 - $4.10"
    rows, reasons = _rows_of(_acme([
        _row("eps_adjusted", "next_quarter", "$1.05", "$1.08", evidence),
        _row("eps_adjusted", "full_year", "$4.05", "$4.10", evidence)]), text)
    assert _kept(rows) == [("eps_adjusted", "next_quarter", 1.05, 1.08),
                           ("eps_adjusted", "full_year", 4.05, 4.10)], reasons


# ── 2. a Low | High pair is exactly its two cells ───────────────────────────

_FOUR_CELLS = (_BASE + "Fiscal 2026 Outlook Updated Low High Previous Low High Revenue $4,850 "
               "$4,900 $4,800 $4,840 (In millions)")


@pytest.mark.parametrize("low, high", [("$4,800", "$4,840"), ("$4,850", "$4,900")],
                         ids=["previous_pair", "updated_pair"])
def test_a_pair_of_a_four_cell_row_is_no_range(low, high):
    """Before: the previous pair passed as the revenue guide (ok1). Either pair is dropped: blank
    beats a guess at which two cells are the guide in force."""
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "full_year", low, high, "Revenue $4,850 $4,900 $4,800 $4,840")]),
        _FOUR_CELLS)
    assert rows is None and reasons["guidance_rows"] == "not_a_range1", reasons


def test_a_pair_under_an_updated_heading_is_still_a_range():
    text = (_BASE + "Updated Fourth Quarter 2026 Outlook Low High Revenue $ 1,250 $ 1,290 "
            "(In millions)")
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "next_quarter", "$ 1,250", "$ 1,290", "Revenue $ 1,250 $ 1,290")]), text)
    assert _kept(rows) == [("revenue", "next_quarter", 1.25e9, 1.29e9)], reasons


# ── 3. a results table's basis header is never the outlook's ────────────────

_RESULTS = "Third Quarter Results GAAP Non-GAAP Operating margin 20% 30% Diluted EPS $0.70 $1.00 "
_UNREAD_COLUMNS = ("Three Months Ending January 31, 2027 Fiscal Year Ending January 31, 2027 "
                   "Diluted EPS $1.05 - $1.08 $4.05 - $4.10 (non-GAAP; see reconciliation)")
_GUIDE_ROW = "Diluted EPS $1.05 - $1.08 $4.05 - $4.10"


@pytest.mark.parametrize("between", ["Outlook ", ""], ids=["outlook_heading", "eps_row_only"])
def test_a_results_header_never_names_an_outlook_rows_columns(between):
    """Before: the results table's "GAAP Non-GAAP" called the guide's first cell GAAP, so a
    non-GAAP $1.05-$1.08 was shown as the GAAP guide (ok1). Since round 4 the row's own span
    header ("Three Months Ending ... Fiscal Year Ending ...") is read as its period columns, so
    the row is dropped for naming no basis in a two-basis quarter (it was `column_unclear`)."""
    text = _BASE + _RESULTS + between + _UNREAD_COLUMNS
    rows, reasons = _rows_of(_acme([_row("eps_gaap", "next_quarter", "$1.05", "$1.08",
                                         _GUIDE_ROW)]), text)
    assert rows is None and reasons["guidance_rows"] == "basis_unclear1", reasons


def test_an_outlook_tables_own_basis_header_still_reads():
    text = (_BASE + _RESULTS + "Fourth Quarter Outlook GAAP Non-GAAP Revenue $1.25 billion "
            "$1.25 billion Diluted EPS $0.80 $1.05")
    rows, reasons = _rows_of(_acme([
        _row("eps_gaap", "next_quarter", "$0.80", "$0.80", "Diluted EPS $0.80 $1.05"),
        _row("eps_adjusted", "next_quarter", "$1.05", "$1.05", "Diluted EPS $0.80 $1.05")]), text)
    assert _kept(rows) == [("eps_adjusted", "next_quarter", 1.05, 1.05),
                           ("eps_gaap", "next_quarter", 0.80, 0.80)], reasons


# ── 4. a basis named after the figures ──────────────────────────────────────

_GAAP_TRAIL = _BASE + "For the fourth quarter, the company expects diluted EPS of $0.80 to $0.84 on a GAAP basis."
_GAAP_TRAIL_EVIDENCE = "the company expects diluted EPS of $0.80 to $0.84 on a GAAP basis"


def test_a_gaap_guide_named_after_its_figures_is_never_adjusted():
    """Before: a one-basis quarter read the GAAP guide as the adjusted one (ok1)."""
    rows, reasons = _rows_of(_one_basis([_row("eps_adjusted", "next_quarter", "$0.80", "$0.84",
                                              _GAAP_TRAIL_EVIDENCE)]), _GAAP_TRAIL)
    assert rows is None and reasons["guidance_rows"] == "wrong_basis1", reasons
    rows, reasons = _rows_of(_acme([_row("eps_gaap", "next_quarter", "$0.80", "$0.84",
                                         _GAAP_TRAIL_EVIDENCE)]), _GAAP_TRAIL)
    assert _kept(rows) == [("eps_gaap", "next_quarter", 0.80, 0.84)], reasons


@pytest.mark.parametrize("tail, evidence_tail", [
    (" on a non-GAAP basis.", " on a non-GAAP basis"),
    (" per diluted share on a non-GAAP basis.", " per diluted share on a non-GAAP basis"),
    (" (non-GAAP).", ""),
], ids=["on_a_basis", "per_share_on_a_basis", "parenthetical_outside_the_evidence"])
def test_an_adjusted_guide_named_after_its_figures_is_kept(tail, evidence_tail):
    """Before: dropped as basis_unclear in a quarter that reported both bases."""
    text = _BASE + "For the fourth quarter, the company expects diluted EPS of $1.05 to $1.08" + tail
    evidence = "the company expects diluted EPS of $1.05 to $1.08" + evidence_tail
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "next_quarter", "$1.05", "$1.08",
                                         evidence)]), text)
    assert _kept(rows) == [("eps_adjusted", "next_quarter", 1.05, 1.08)], reasons


def test_the_next_rows_label_is_no_trailing_basis():
    text = _BASE + "Outlook GAAP diluted EPS $0.80 - $0.84 Diluted EPS (Non-GAAP) $1.05 - $1.08"
    rows, reasons = _rows_of(_acme([
        _row("eps_gaap", "next_quarter", "$0.80", "$0.84", "GAAP diluted EPS $0.80 - $0.84")]),
        text)
    assert _kept(rows) == [("eps_gaap", "next_quarter", 0.80, 0.84)], reasons


# ── 5. one period and its fiscal year ───────────────────────────────────────


@pytest.mark.parametrize("heading", ["Q4 Fiscal Year 2026 Outlook",
                                     "Fourth Quarter Fiscal Year 2026 Outlook"])
def test_a_quarter_and_its_fiscal_year_is_one_period(heading):
    """Before: read as two period columns, so a two-cell GAAP | non-GAAP row's GAAP cell was kept
    as the adjusted guide in a one-basis quarter (ok1)."""
    assert efs._GUIDE_PERIOD_HEADER_RE.search(heading) is None
    text = f"{_BASE}{heading} Diluted EPS $0.80 - $0.84 $1.05 - $1.08 for the periods."
    rows, reasons = _rows_of(_one_basis([_row("eps_adjusted", "next_quarter", "$0.80", "$0.84",
                                              "Diluted EPS $0.80 - $0.84 $1.05 - $1.08")]), text)
    assert rows is None and reasons["guidance_rows"] == "column_unclear1", reasons
    assert efs._GUIDE_PERIOD_HEADER_RE.search("Q4 2026 Fiscal Year 2026") is not None


# ── 6. a cut by a busy round is no try ──────────────────────────────────────


def _et(day: int, hour: int, minute: int) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=ET).astimezone(timezone.utc)


class _SlowPrior(_Model):
    async def generate_json(self, prompt, **kwargs):
        if "Release date: 2026-08-26" in prompt:
            await asyncio.sleep(0.3)
        return await super().generate_json(prompt, **kwargs)


async def _crm_round(watcher, sec, model, delivered, at):
    async def on_prior(symbol, day, figures):
        delivered.append(figures)

    await watcher.run_once(at, ["CRM"], REPORT, sec=sec, gemini=model, cik_map={"CRM": CIK},
                           sleep=_no_sleep, on_prior=on_prior)


@pytest.mark.asyncio
async def test_busy_cuts_wait_for_a_calm_round_and_tag_the_row(watcher, monkeypatch, caplog):
    """Before: three busy rounds used up the three tries, and the give-up was settled for good
    ('none'): the calm round made no call and the full-year rows stayed untagged."""
    caplog.set_level(logging.WARNING, logger=efs.__name__)
    monkeypatch.setattr(efs, "_LATE_MODEL_DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(efs, "_PRIOR_SEC_SECONDS", 0.05)
    busy = {"on": True}
    monkeypatch.setattr(watcher, "_busy_during", lambda *a, **k: busy["on"])
    sec, model, delivered = _SEC(), _SlowPrior(), []
    for minute in (10, 11, 12):
        await _crm_round(watcher, sec, model, delivered, _et(2, 16, minute))
    assert delivered == [] and watcher.has_prior_waiting(REPORT)
    (item,) = watcher._priors.values()
    assert (item.tries, item.failures, item.wait_calm) == (0, 0, True)
    # One cut, then the busy rounds wait: no call is billed while it waits.
    assert model.tags.count("earnings_live_extract_prior") <= 1
    busy["on"] = False
    await _crm_round(watcher, sec, model, delivered, _et(2, 16, 40))
    (figures,) = delivered
    assert figures.prior_accession == AUG_ACC
    assert [r["change"] for r in _payload_rows(figures)] == ["new", "raised", "new", "raised"]
    cut = [r.getMessage() for r in caplog.records if "result=prior_cut" in r.getMessage()]
    assert cut and all("sym=CRM" in m and f"prior={AUG_ACC}" in m for m in cut)
    assert not any("$" in m for m in cut), "the log carries ids and reasons, never release text"


# ── 7. failed tries rest between them ───────────────────────────────────────


class _OutageModel(_Model):
    def __init__(self):
        super().__init__()
        self.down = True

    async def generate_json(self, prompt, **kwargs):
        if self.down and "Release date: 2026-08-26" in prompt:
            self.tags.append(kwargs["usage_tag"])
            raise RuntimeError("gemini 503")
        return await super().generate_json(prompt, **kwargs)


@pytest.mark.asyncio
async def test_three_minutes_of_503_never_settle_the_prior(watcher):
    """Before: three 60 s rounds of a 503 used up the tries and settled 'none' for good."""
    sec, model, delivered = _SEC(), _OutageModel(), []
    for minute in (10, 11, 12):
        await _crm_round(watcher, sec, model, delivered, _et(2, 16, minute))
    assert delivered == [] and watcher.has_prior_waiting(REPORT)
    assert model.tags.count("earnings_live_extract_prior") == 1, "the rest spaces the tries"
    model.down = False
    for minute in range(13, 21):
        await _crm_round(watcher, sec, model, delivered, _et(2, 16, minute))
    assert model.tags.count("earnings_live_extract_prior") == 2
    (figures,) = delivered
    assert figures.prior_accession == AUG_ACC and efs.wants_prior(figures) is False
    assert [r["change"] for r in _payload_rows(figures)] == ["new", "raised", "new", "raised"]


class _SubmissionsOutage(_SEC):
    def __init__(self):
        super().__init__()
        self.down = True

    async def get_submissions(self, cik):
        if self.down:
            self.calls.append(f"sub:{cik}")
            raise RuntimeError("SEC 503")
        return await super().get_submissions(cik)


@pytest.mark.asyncio
async def test_three_minutes_of_sec_errors_never_settle_a_restored_prior(watcher):
    watcher.restore("CRM", REPORT, _restored())
    sec, model, delivered = _SubmissionsOutage(), _Model(), []

    async def on_prior(symbol, day, figures):
        delivered.append(figures)

    async def tick(minute):
        await watcher.run_once(_et(2, 16, minute), [], REPORT, sec=sec, gemini=model,
                               cik_map={"CRM": CIK}, sleep=_no_sleep, on_prior=on_prior)

    for minute in (10, 11, 12):
        await tick(minute)
    assert sec.calls.count(f"sub:{CIK}") == 1 and delivered == []
    sec.down = False
    for minute in range(13, 21):
        await tick(minute)
    (figures,) = delivered
    assert figures.prior_accession == AUG_ACC


# ── 8. a prior owed for an earlier day ──────────────────────────────────────


@pytest.mark.asyncio
async def test_a_prior_owed_yesterday_is_read_the_next_morning(watcher):
    """A deploy the morning after the report. Before: every round served today's reports only,
    so the restored prior was never read."""
    watcher.restore("CRM", REPORT, _restored())
    nxt = date(2026, 12, 3)
    assert watcher.has_prior_waiting(nxt)
    sec, model, delivered = _SEC(), _Model(), []

    async def on_prior(symbol, day, figures):
        delivered.append((symbol, day, figures))

    for minute in (0, 10):      # the first round finds the prior release, the next reads it
        await watcher.run_once(_et(3, 7, minute), [], nxt, sec=sec, gemini=model,
                               cik_map={"CRM": CIK}, sleep=_no_sleep, on_prior=on_prior)
    ((symbol, day, figures),) = delivered
    assert (symbol, day, figures.prior_accession) == ("CRM", REPORT, AUG_ACC)
    assert not watcher.has_prior_waiting(nxt) and not watcher.has_prior_waiting(REPORT)


@pytest.mark.asyncio
async def test_a_prior_still_owed_at_22_is_read_the_next_day(watcher):
    sec, model, delivered = _SEC(), _Model(fail_prior=1), []
    await _crm_round(watcher, sec, model, delivered, _et(2, 21, 59))
    assert watcher.has_prior_waiting(REPORT) and delivered == []
    await _crm_round(watcher, sec, model, delivered, _et(2, 23, 30))   # after EDGAR's day
    assert model.tags.count("earnings_live_extract_prior") == 1
    nxt = date(2026, 12, 3)

    async def on_prior(symbol, day, figures):
        delivered.append(figures)

    await watcher.run_once(_et(3, 9, 0), [], nxt, sec=sec, gemini=model, cik_map={"CRM": CIK},
                           sleep=_no_sleep, on_prior=on_prior)
    assert model.tags.count("earnings_live_extract_prior") == 2
    (figures,) = delivered
    assert figures.prior_accession == AUG_ACC


def test_a_parenthesis_printing_the_other_basis_figures_tags_nothing():
    text = (_BASE + "For the fourth quarter, the company expects non-GAAP diluted EPS of $1.05 to "
            "$1.08 (GAAP: $0.80 to $0.84).")
    rows, reasons = _rows_of(_acme([_row(
        "eps_adjusted", "next_quarter", "$1.05", "$1.08",
        "the company expects non-GAAP diluted EPS of $1.05 to $1.08")]), text)
    assert _kept(rows) == [("eps_adjusted", "next_quarter", 1.05, 1.08)], reasons


@pytest.fixture(autouse=True)
def _outlook_table_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test here is about the table, so its switch is on whatever the environment says;
    the switch's OFF state is pinned in `test_earnings_live_outlook_switch.py`."""
    from app.config import settings as _settings
    monkeypatch.setattr(_settings, "EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED", True)
