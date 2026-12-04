"""Second review round on the Outlook rows (plan C1-C3), each pinned by a case that failed before
its fix:

1. a re-read that verifies no rows must clear the 217 columns the upsert would otherwise MERGE in;
2. only a missing-column answer strips the 217 columns from a write, never a transient error;
3. no prior read (SEC or model) after 22:00 ET;
4. an EPS row whose own label names its basis is not column-checked (period-column tables), and a
   header from another passage is never this row's;
5. a basis word far before the EPS word, or in a heading, is read in the RELEASE;
6. two rows whose own words name their bases are never dropped for how a one-off quarter ranked;
7. a Low | High two-cell row is a range, and a growth rate beside a guide of one is no range end;
8. a prior read that settles with nothing, or is given up, is persisted so no restart reads it
   again, and an SEC throttle never uses up a try.

Hermetic: the fakes and fixtures of `test_earnings_live_outlook.py`.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

import _filing_cache_fake
import app.services.earnings_filing_service as efs
import app.services.earnings_live_service as els
from app.config import settings
from app.integrations.sec_edgar import SECRateLimitException
from app.utils.market_hours import ET

from _filing_cache_fake import FilingCache
from test_earnings_live_outlook import (  # noqa: F401  (`cache`, `table_217`, `watcher`: fixtures)
    CIK, DEC_ACC, REPORT, _AT_KEPT, _DEC_8K, _Model, _SEC, _full, _no_sleep,
    _payload_rows, _round, _row, _rows_of, _submissions, cache, table_217, watcher,
)
from test_earnings_live_outlook_hardening import _ACME, _acme, _restored

# ── 1. a re-read under a new verifier clears what the merge would keep ──────


class _MergingCache(FilingCache):
    """The table as PostgREST's upsert really writes it (`Prefer: resolution=merge-duplicates`):
    ON CONFLICT updates only the columns the body names, every other column keeps its value."""

    def _write(self, row: Dict[str, Any], on_conflict: str) -> SimpleNamespace:
        key = tuple(row[name] for name in _filing_cache_fake.PRIMARY_KEY)
        before = dict(self.rows.get(key, {}))
        answer = super()._write(row, on_conflict)
        self.rows[key] = {**before, **row}
        return answer


@pytest.fixture
def merging(monkeypatch) -> _MergingCache:
    held = _MergingCache()
    monkeypatch.setattr("app.database.get_supabase", lambda: held)
    return held


def _plain() -> efs.FilingFigures:
    return efs.FilingFigures(accession=DEC_ACC, accepted_at=_AT_KEPT, url="https://www.sec.gov/x",
                             revenue=11.6e9, eps_adjusted=4.14, eps_gaap=2.47,
                             fiscal_period="Q3 FY27", revenue_rounding=5e7, eps_rounding=0.005)


def test_the_fake_merges_like_postgrest(merging, table_217):
    merging._write({"symbol": "X", "report_date": "2026-12-02", "accession": "a",
                    "verifier_version": 1, "computed_at": "t", "guidance": "kept"},
                   "symbol,report_date")
    merging._write({"symbol": "X", "report_date": "2026-12-02", "accession": "a",
                    "verifier_version": 1, "computed_at": "t"}, "symbol,report_date")
    (row,) = merging.rows.values()
    assert row["guidance"] == "kept"


@pytest.mark.asyncio
async def test_a_reread_with_no_rows_clears_the_old_rows_and_prior(merging, table_217,
                                                                    monkeypatch):
    await els._store_filing(els.filing_cache_row("CRM", REPORT, _full(), _AT_KEPT))
    # A later verifier reads the same release again and keeps no guide row.
    monkeypatch.setattr(els, "FILING_VERIFIER_VERSION", els.FILING_VERIFIER_VERSION + 1)
    row = els.filing_cache_row("CRM", REPORT, _plain(), _AT_KEPT)
    assert {name: row[name] for name in els._FILING_CACHE_GUIDE_COLUMNS} == {
        "guidance_rows": None, "prior_guidance_rows": None, "prior_accession": None}
    await els._store_filing(row)
    (held,) = await els._read_held_filings([REPORT])
    assert held.figures.guidance_rows is None
    assert held.figures.prior_guidance_rows is None and held.figures.prior_accession is None
    assert efs.wants_prior(held.figures) is False   # no rows: nothing to compare


# ── 2. only a missing-column answer strips the outlook ──────────────────────


class _FlakyCache(FilingCache):
    """Fails its first `fail` writes with `error`, then writes as the table does."""

    def __init__(self, fail: int, error: Exception):
        super().__init__()
        self.fail = fail
        self.error = error
        self.tried: List[Dict[str, Any]] = []

    def _write(self, row: Dict[str, Any], on_conflict: str) -> SimpleNamespace:
        self.tried.append(row)
        if self.fail > 0:
            self.fail -= 1
            raise self.error
        return super()._write(row, on_conflict)


@pytest.mark.asyncio
async def test_a_transient_write_error_keeps_the_outlook(monkeypatch, table_217, caplog):
    caplog.set_level(logging.WARNING, logger=els.__name__)
    flaky = _FlakyCache(1, RuntimeError("httpx.ReadTimeout"))
    monkeypatch.setattr("app.database.get_supabase", lambda: flaky)
    await els._store_filing(els.filing_cache_row("CRM", REPORT, _full(), _AT_KEPT))
    (written,) = flaky.writes
    assert set(written) == _filing_cache_fake.COLUMNS, "the whole row, the outlook with it"
    (held,) = await els._read_held_filings([REPORT])
    assert held.figures == _full()
    assert not any("migration 217" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_write_failing_twice_is_an_error_and_never_stripped(monkeypatch, table_217,
                                                                    caplog):
    caplog.set_level(logging.WARNING, logger=els.__name__)
    flaky = _FlakyCache(2, RuntimeError("503 Service Unavailable"))
    monkeypatch.setattr("app.database.get_supabase", lambda: flaky)
    await els._store_filing(els.filing_cache_row("CRM", REPORT, _full(), _AT_KEPT))
    assert flaky.writes == [] and len(flaky.tried) == 2
    assert all(set(row) == _filing_cache_fake.COLUMNS for row in flaky.tried), "never stripped"
    (line,) = [r for r in caplog.records if "not kept" in r.getMessage()]
    assert line.levelno == logging.ERROR and "CRM" in line.getMessage()


@pytest.mark.asyncio
async def test_a_missing_column_answer_still_keeps_the_rest(cache, caplog):
    caplog.set_level(logging.WARNING, logger=els.__name__)
    await els._store_filing(els.filing_cache_row("CRM", REPORT, _full(), _AT_KEPT))
    (written,) = cache.writes
    assert not set(written) & set(els._FILING_CACHE_GUIDE_COLUMNS)
    assert any("PGRST204" in r.getMessage() and "migration 217" in r.getMessage()
               for r in caplog.records)


def test_only_a_missing_column_answer_names_one():
    assert els._names_a_guide_column(RuntimeError("PGRST204: no column in the schema cache"))
    assert els._names_a_guide_column(SimpleNamespace(code="PGRST204"))
    assert els._names_a_guide_column(
        RuntimeError("Could not find the 'prior_accession' column of 'earnings_filing_cache'"))
    for e in (RuntimeError("httpx.ReadTimeout"), TimeoutError(), RuntimeError("PGRST205"),
              RuntimeError("23502: null value in column ['accession']")):
        assert not els._names_a_guide_column(e), e


# ── 3. no prior read after 22:00 ET ─────────────────────────────────────────


def _et(hour: int, minute: int) -> datetime:
    return datetime(2026, 12, 2, hour, minute, tzinfo=ET).astimezone(timezone.utc)


@pytest.mark.asyncio
@pytest.mark.parametrize("hour, minute", [(22, 0), (23, 30), (5, 59)])
async def test_a_round_outside_the_hours_makes_no_prior_call(watcher, hour, minute):
    watcher.restore("CRM", REPORT, _restored())
    sec, model = _SEC(), _Model()
    await watcher.run_once(_et(hour, minute), [], REPORT, sec=sec, gemini=model,
                           cik_map={"CRM": CIK}, sleep=_no_sleep)
    assert sec.calls == [] and model.tags == []
    assert watcher.has_prior_waiting(REPORT), "still owed, for a round inside the hours"
    # Inside the hours the same round reads it.
    await watcher.run_once(_et(21, 30), [], REPORT, sec=sec, gemini=model,
                           cik_map={"CRM": CIK}, sleep=_no_sleep)
    assert sec.calls.count(f"sub:{CIK}") == 1


class _StubWatcher:
    def __init__(self):
        self.rounds: List[datetime] = []

    def has_prior_waiting(self, day: date) -> bool:
        return True

    def prune(self, days) -> None:
        return None

    async def run_once(self, now, *args, **kwargs):
        self.rounds.append(now)
        return {}


@pytest.mark.asyncio
async def test_the_tick_starts_no_prior_only_round_after_22_et(monkeypatch):
    monkeypatch.setattr("app.database.get_supabase", FilingCache)
    monkeypatch.setattr(els, "_service", els.EarningsLiveService())
    monkeypatch.setattr(settings, "EARNINGS_LIVE_FILINGS_ENABLED", False)
    stub = _StubWatcher()
    monkeypatch.setattr(efs, "get_earnings_filing_watcher", lambda: stub)
    await els.earnings_filing_tick(_et(23, 30), watched=[])
    assert stub.rounds == []
    await els.earnings_filing_tick(_et(21, 30), watched=[])
    assert stub.rounds == [_et(21, 30)]


# ── 4. a label that names its basis; a header of another passage ────────────

_BASE = ("Acme Corp reported its third quarter. Revenue of $1.20 billion. Non-GAAP diluted EPS of "
         "$1.00. GAAP diluted EPS of $0.70. ")
_PERIOD_TABLE = ("Outlook Q4 2026 Full Year 2026 Revenue $1.25 - $1.29 billion $4.80 - $4.84 "
                 "billion GAAP diluted EPS $0.80 - $0.84 $3.00 - $3.04 Non-GAAP diluted EPS "
                 "$1.05 - $1.08 $4.05 - $4.10")
_ADJ_ROW = "Non-GAAP diluted EPS $1.05 - $1.08 $4.05 - $4.10"
_GAAP_ROW = "GAAP diluted EPS $0.80 - $0.84 $3.00 - $3.04"
_PERIOD_ROWS = [
    _row("eps_adjusted", "next_quarter", "$1.05", "$1.08", _ADJ_ROW),
    _row("eps_adjusted", "full_year", "$4.05", "$4.10", _ADJ_ROW),
    _row("eps_gaap", "next_quarter", "$0.80", "$0.84", _GAAP_ROW),
    _row("eps_gaap", "full_year", "$3.00", "$3.04", _GAAP_ROW),
]
_ALL_FOUR = [("eps_adjusted", "next_quarter", 1.05, 1.08), ("eps_gaap", "next_quarter", 0.80, 0.84),
             ("eps_adjusted", "full_year", 4.05, 4.10), ("eps_gaap", "full_year", 3.00, 3.04)]
_BORROWED = "Third quarter results GAAP Non-GAAP Operating margin 20% 30%. "


def _kept(rows) -> List[Any]:
    return [(r.metric, r.period, r.low, r.high) for r in rows or ()]


@pytest.mark.parametrize("lead", ["", _BORROWED], ids=["alone", "after_another_header"])
def test_a_period_column_table_keeps_every_labelled_eps_row(lead):
    rows, reasons = _rows_of(_acme(_PERIOD_ROWS), _BASE + lead + _PERIOD_TABLE)
    assert _kept(rows) == _ALL_FOUR and reasons["guidance_rows"] == "ok4", reasons


def test_a_labelled_row_under_columns_no_header_names_is_kept():
    """Column heads the code cannot read as periods ("Three Months Ending ..."): the row's own
    label proves its basis, so its cells are never read as bases."""
    # The quarter's own end date tells "Fiscal Year Ending January 31, 2027" is this year's
    # (with none, a date early in the next calendar year may be next year's: guide_year_problem).
    text = (_BASE + "Results are for the quarter ended October 31, 2026. Outlook Three Months "
            "Ending January 31, 2027 Fiscal Year Ending January 31, 2027 " + _ADJ_ROW)
    rows, reasons = _rows_of(_acme(_PERIOD_ROWS[:2]), text)
    assert _kept(rows) == [("eps_adjusted", "next_quarter", 1.05, 1.08),
                           ("eps_adjusted", "full_year", 4.05, 4.10)], reasons


def test_a_header_of_another_passage_never_approves_a_column():
    """A basis-less GAAP row read as adjusted by the model: the borrowed "GAAP Non-GAAP" header
    of the results passage would call its second cell Non-GAAP."""
    text = _BASE + _BORROWED + _PERIOD_TABLE.replace("GAAP diluted EPS $0.80", "Diluted EPS $0.80")
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "full_year", "$3.00", "$3.04",
                                         "Diluted EPS $0.80 - $0.84 $3.00 - $3.04")]), text)
    assert rows is None and reasons["guidance_rows"] == "basis_unclear1"


def test_a_period_header_is_no_basis_header():
    """The period header nearest the row says its cells are periods; a basis header further back
    in the same passage is another table's."""
    text = (_BASE + "Results GAAP Non-GAAP Margin 20% 30% Outlook Q4 2026 Full Year 2026 Diluted "
            "EPS $1.05 - $1.08 $4.05 - $4.10 for the periods.")
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "full_year", "$4.05", "$4.10",
                                         "Diluted EPS $1.05 - $1.08 $4.05 - $4.10")]), text)
    assert rows is None and reasons["guidance_rows"] == "basis_unclear1"


@pytest.mark.parametrize("heading", ["Q4 FY27 Outlook", "Full Year FY27 Outlook"])
def test_one_period_and_its_year_is_no_period_header(heading):
    """"Q4 FY27" names ONE period: a two-cell row under it says nothing of what its cells are,
    even in a quarter that reported one basis."""
    text = f"{_BASE}{heading} Diluted EPS $1.05 - $1.08 $4.05 - $4.10 for the periods."
    answer = _acme([_row("eps_adjusted", "full_year", "$4.05", "$4.10",
                         "Diluted EPS $1.05 - $1.08 $4.05 - $4.10")])
    del answer["eps_gaap_diluted"]
    rows, reasons = _rows_of(answer, text)
    assert rows is None and reasons["guidance_rows"] == "column_unclear1"
    assert efs._GUIDE_PERIOD_HEADER_RE.search("Q4 2026 Full Year 2026") is not None


# ── 5. a basis word far back, or in a heading ───────────────────────────────

_FAR = (_BASE + "On a non-GAAP basis, the company expects fourth quarter diluted earnings per share "
        "of $1.05 to $1.08.")
_FAR_EVIDENCE = ("On a non-GAAP basis, the company expects fourth quarter diluted earnings per share "
                 "of $1.05 to $1.08")
_HEADING = (_BASE + "Non-GAAP Outlook\nFourth quarter fiscal 2026\nDiluted earnings per share "
            "$1.05 - $1.08\n")
_ACROSS = (_BASE + "Non-GAAP Outlook Revenue $1.25 - $1.29 billion Diluted EPS $1.05 - $1.08 for "
           "the fourth quarter.")


@pytest.mark.parametrize("text, evidence", [
    (_FAR, _FAR_EVIDENCE),
    (_FAR, "the company expects fourth quarter diluted earnings per share of $1.05 to $1.08"),
    (_HEADING, "Diluted earnings per share $1.05 - $1.08"),
    (_ACROSS, "Diluted EPS $1.05 - $1.08"),
], ids=["far_clause", "far_clause_cut", "heading", "heading_across_rows"])
def test_an_adjusted_guide_named_far_back_is_never_gaap(text, evidence):
    rows, reasons = _rows_of(_acme([_row("eps_gaap", "next_quarter", "$1.05", "$1.08", evidence)]),
                             text)
    assert rows is None and reasons["guidance_rows"] == "wrong_basis1"
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "next_quarter", "$1.05", "$1.08",
                                         evidence)]), text)
    assert _kept(rows) == [("eps_adjusted", "next_quarter", 1.05, 1.08)], reasons


def test_a_guide_naming_no_basis_in_a_two_basis_quarter_is_unclear():
    text = _BASE + "For the fourth quarter the company expects diluted EPS of $1.05 to $1.08."
    rows, reasons = _rows_of(_acme([_row("eps_adjusted", "next_quarter", "$1.05", "$1.08",
                                         "the company expects diluted EPS of $1.05 to $1.08")]),
                             text)
    assert rows is None and reasons["guidance_rows"] == "basis_unclear1"


def test_a_guide_naming_no_basis_in_a_one_basis_quarter_is_read_as_labelled():
    text = _BASE + "For the fourth quarter the company expects diluted EPS of $1.05 to $1.08."
    answer = _acme([_row("eps_adjusted", "next_quarter", "$1.05", "$1.08",
                         "the company expects diluted EPS of $1.05 to $1.08")])
    del answer["eps_gaap_diluted"]
    rows, reasons = _rows_of(answer, text)
    assert _kept(rows) == [("eps_adjusted", "next_quarter", 1.05, 1.08)], reasons


# ── 6. a one-time GAAP gain says nothing of how the guides rank ─────────────


def test_guides_named_by_their_words_survive_a_one_time_gaap_gain():
    text = _ACME.replace("GAAP diluted EPS of $0.70", "GAAP diluted EPS of $1.50")
    evidence = ("Acme expects GAAP diluted EPS of $0.80 to $0.84 and non-GAAP diluted EPS of "
                "$1.05 to $1.08")
    answer = _acme([_row("eps_gaap", "next_quarter", "$0.80", "$0.84", evidence),
                    _row("eps_adjusted", "next_quarter", "$1.05", "$1.08", evidence)])
    answer["eps_gaap_diluted"] = {"value": 1.50, "quote": "GAAP diluted EPS of $1.50."}
    rows, reasons = _rows_of(answer, text)
    assert _kept(rows) == [("eps_adjusted", "next_quarter", 1.05, 1.08),
                           ("eps_gaap", "next_quarter", 0.80, 0.84)], reasons


# ── 7. a Low | High table; a growth rate beside a guide of one ──────────────

_LOW_HIGH = (_BASE + "Fourth Quarter 2026 Outlook Low High Revenue $ 1,250 $ 1,290 Non-GAAP diluted "
             "EPS $ 1.05 $ 1.08 (In millions, except per share data)")


def _with_revenue(rows):
    answer = _acme(rows)
    answer["revenue"] = {"value": 1.20, "unit": "billion", "quote": "Revenue of $1.20 billion."}
    return answer


def test_a_low_high_table_row_is_a_range():
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "next_quarter", "$ 1,250", "$ 1,290", "Revenue $ 1,250 $ 1,290"),
        _row("eps_adjusted", "next_quarter", "$ 1.05", "$ 1.08",
             "Non-GAAP diluted EPS $ 1.05 $ 1.08"),
    ]), _LOW_HIGH)
    assert _kept(rows) == [("revenue", "next_quarter", 1.25e9, 1.29e9),
                           ("eps_adjusted", "next_quarter", 1.05, 1.08)], reasons


def test_two_cells_without_a_low_high_header_are_no_range():
    text = _LOW_HIGH.replace(" Low High", "")
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "next_quarter", "$ 1,250", "$ 1,290", "Revenue $ 1,250 $ 1,290")]), text)
    assert rows is None and reasons["guidance_rows"] == "not_a_range1"


def test_a_low_high_header_of_another_passage_makes_no_range():
    text = (_BASE + "Ranges Low High apply below. Fourth Quarter 2026 Outlook Revenue $ 1,250 "
            "$ 1,290 (In millions)")
    rows, reasons = _rows_of(_with_revenue([
        _row("revenue", "next_quarter", "$ 1,250", "$ 1,290", "Revenue $ 1,250 $ 1,290")]), text)
    assert rows is None and reasons["guidance_rows"] == "not_a_range1"


def test_a_growth_rate_beside_a_guide_of_one_is_no_range_end():
    text = (_BASE + "For the fourth quarter Acme expects revenue of approximately $1.25 billion - "
            "12% growth Y/Y.")
    rows, reasons = _rows_of(_with_revenue([_row(
        "revenue", "next_quarter", "$1.25 billion", "$1.25 billion",
        "Acme expects revenue of approximately $1.25 billion - 12% growth Y/Y.")]), text)
    assert _kept(rows) == [("revenue", "next_quarter", 1.25e9, 1.25e9)], reasons


# ── 8. a settled prior read is persisted; a throttle is no try ──────────────


class _NoPriorSEC(_SEC):
    async def get_submissions(self, cik):
        self.calls.append(f"sub:{cik}")
        return _submissions([_DEC_8K])     # no results release 45-200 days back


@pytest.mark.asyncio
async def test_no_prior_in_reach_is_settled_and_kept(watcher):
    sec, model, delivered = _NoPriorSEC(), _Model(), []
    await _round(watcher, sec, model, delivered)
    assert model.tags == ["earnings_live_extract"]
    ((symbol, day, figures),) = delivered
    assert (symbol, day) == ("CRM", REPORT)
    assert figures.prior_accession == efs.PRIOR_ACCESSION_NONE
    assert figures.prior_guidance_rows == ()
    assert [r["change"] for r in _payload_rows(figures)] == ["new", None, "new", None]
    # Through the table and a restart: settled, so nothing is read again.
    held = els.held_filing_from(els.filing_cache_row("CRM", REPORT, figures, _AT_KEPT))
    assert held.figures == figures
    fresh = efs.EarningsFilingWatcher()
    fresh.restore("CRM", REPORT, held.figures)
    assert not fresh.has_prior_waiting(REPORT)


@pytest.mark.asyncio
async def test_a_given_up_prior_read_is_not_read_again_after_a_restart(watcher):
    sec, model, delivered = _SEC(), _Model(fail_prior=99), []
    for minute in (10, 20, 30, 40):
        await _round(watcher, sec, model, delivered, at=_et(16, minute))
    assert model.tags.count("earnings_live_extract_prior") == efs._PRIOR_MAX_TRIES
    ((_, _, settled),) = delivered
    held = els.held_filing_from(els.filing_cache_row("CRM", REPORT, settled, _AT_KEPT))
    fresh = efs.EarningsFilingWatcher()
    fresh.restore("CRM", REPORT, held.figures)
    assert not fresh.has_prior_waiting(REPORT)
    sec2, model2 = _SEC(), _Model()
    await fresh.run_once(_et(17, 0), [], REPORT, sec=sec2, gemini=model2, cik_map={"CRM": CIK},
                         sleep=_no_sleep)
    assert sec2.calls == [] and model2.tags == []


@pytest.mark.asyncio
async def test_a_throttled_prior_read_uses_up_no_try(watcher):
    sec, model, delivered = _SEC(throttle_prior=True), _Model(), []
    for minute in (10, 20, 30, 40, 50):
        watcher._parked_until = 0.0         # each throttle's park has passed
        await _round(watcher, sec, model, delivered, at=_et(16, minute))
    assert watcher.has_prior_waiting(REPORT) and delivered == []
    (item,) = watcher._priors.values()
    assert (item.tries, item.failures) == (0, 0)


class _ThrottledThenFailingSEC(_SEC):
    def __init__(self, throttles: int):
        super().__init__()
        self.throttles = throttles

    async def get_submissions(self, cik):
        self.calls.append(f"sub:{cik}")
        if self.throttles > 0:
            self.throttles -= 1
            raise SECRateLimitException("429", status_code=429, retry_after=60.0)
        raise RuntimeError("SEC 500")


@pytest.mark.asyncio
async def test_a_throttled_find_uses_up_no_try(watcher):
    watcher.restore("CRM", REPORT, _restored())
    sec, model = _ThrottledThenFailingSEC(throttles=3), _Model()
    for minute in (10, 20, 30, 40):
        watcher._parked_until = 0.0
        await watcher.run_once(_et(16, minute), [], REPORT, sec=sec, gemini=model,
                               cik_map={"CRM": CIK}, sleep=_no_sleep)
    # Three throttles and one real failure: one try of three, still owed.
    assert sec.calls.count(f"sub:{CIK}") == 4 and model.tags == []
    assert watcher.has_prior_waiting(REPORT)
    (item,) = watcher._priors_to_find.values()
    assert item.tries == 1


@pytest.mark.asyncio
async def test_a_find_given_up_is_settled_and_delivered(watcher):
    watcher.restore("CRM", REPORT, _restored())
    sec, model, delivered = _ThrottledThenFailingSEC(throttles=0), _Model(), []

    async def on_prior(symbol, day, figures):
        delivered.append(figures)

    for minute in (10, 20, 30):
        await watcher.run_once(_et(16, minute), [], REPORT, sec=sec, gemini=model,
                               cik_map={"CRM": CIK}, sleep=_no_sleep, on_prior=on_prior)
    (figures,) = delivered
    assert figures.prior_accession == efs.PRIOR_ACCESSION_NONE and model.tags == []
    assert not watcher.has_prior_waiting(REPORT)


@pytest.fixture(autouse=True)
def _outlook_table_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test here is about the table, so its switch is on whatever the environment says;
    the switch's OFF state is pinned in `test_earnings_live_outlook_switch.py`."""
    from app.config import settings as _settings
    monkeypatch.setattr(_settings, "EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED", True)
