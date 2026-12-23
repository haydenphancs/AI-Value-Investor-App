"""Two follow-ups to the Financials deep check (pushed 2026-12-22, 7347d27e), from its merge review.

OVFIN-1 — the Growth rebuild loop. While a release's statement is pending, Profit Power stamps its
24h row TOMORROW (PP-B-4, "look again tomorrow"). GrowthService copies that stamp
(`_next_earnings_date_safe`); on the day it comes due it reads as TODAY, which Growth took for a
report day. Its growth_cache row and the Overview Growth card's snapshot row were then born stale:
a ~5-call FMP rebuild once per 5-minute window until something rebuilt Profit Power that day, on
up to 14 days a quarter. Profit Power's row now says what its stamp is (`NEXT_EARNINGS_KIND_KEY`);
Growth carries a due statement-pending stamp over to TOMORROW and keeps the report-day refresh for
a plain TODAY.

MERGE-1 — the report's double "Other". The route sends display names ("Other [member]" → "Other")
and the tab folds the unattributed remainder into the row it receives as "Other". The report
matched the RAW key, appended a second "Other", and the filer's row then kept its raw XBRL label
(the two names collided at emit): one "Other" on the tab, "Other [member]" plus "Other" in the
report and its PDF.

Hermetic: fake FMP answers, fake benchmark lookups and an in-memory stand-in for the PostgREST
calls these services make (JSON-path selects included).
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from typing import Any, Dict, List, Optional, Tuple

import pytest
from pydantic import ConfigDict

from app.schemas.profit_power import ProfitPowerResponse
from app.schemas.revenue_breakdown import RevenueBreakdownResponse, RevenueSourceSchema
from app.schemas.ticker_report import RevenueEngineResponse
from app.services import _earnings_common as ecm
from app.services import growth_service as gmod
from app.services import growth_snapshot_service as gs
from app.services import profit_power_service as ppmod
from app.services import ticker_data_cache as tdc
from app.services.agents import narrative_prompts as np_
from app.services.agents import ticker_report_data_collector as rcoll
from app.services.agents.persona_config import get_persona_config
from app.services.revenue_breakdown_service import display_revenue_breakdown
from app.utils.segment_names import OTHER_SEGMENT_NAME, display_segment_name

from tests import test_ios_revenue_reconciliation as ios_rr
from tests import test_overview_deepcheck_2026_12_21_d2 as d2
from tests import test_profit_power_deepcheck as ppd
from tests.test_narrative_prompts import _fully_populated_report
from tests.test_ticker_report_schema_parity import _make_collected_data
# Autouse once imported: the collection's benchmark and moat lookups answer from stubs, never
# Supabase (the suite is hermetic; `_build_sections` / `assemble_report` read them).
from tests.test_ticker_report_schema_parity import _no_live_benchmark_lookup  # noqa: F401


def _day(offset: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=offset)).strftime("%Y-%m-%d")


# ── Growth's clock, stopped ────────────────────────────────────────────────────────────────────

#: The instants Growth's copy is checked at: the two sides of the UTC day's turn (a year's turn
#: too), a leap day as tomorrow, and noon.
_INSTANTS = [
    datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc),       # Denver's wall clock: Dec 31 17:00
    datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc),  # one second before the turn
    datetime(2028, 2, 28, 23, 59, 59, tzinfo=timezone.utc),   # tomorrow is Feb 29
    datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc),
]
_DENVER_WINTER = timezone(timedelta(hours=-7))


def _on(instant: datetime, offset: int) -> str:
    return (instant + timedelta(days=offset)).strftime("%Y-%m-%d")


@contextmanager
def _growth_clock_at(instant: datetime):
    """Growth's clock stopped at ``instant``. A naive ``now()`` answers Denver's wall clock (the
    owner's Mac), so code that dropped the UTC zone takes Dec 31 for Jan 1 and fails here at
    00:00 UTC, as it would every evening in Denver."""
    real = datetime

    class _Stopped(real):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return instant.astimezone(_DENVER_WINTER).replace(tzinfo=None)
            return instant.astimezone(tz)

        @classmethod
        def utcnow(cls):
            return instant.replace(tzinfo=None)

        @classmethod
        def today(cls):
            return cls.now()

    with pytest.MonkeyPatch.context() as m:
        m.setattr(gmod, "datetime", _Stopped)
        yield


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# The PostgREST stand-in
# ═══════════════════════════════════════════════════════════════════════════════════════════════

_SELECT_PART = re.compile(r"(?:(?P<alias>\w+):)?(?P<col>\w+)(?:->>(?P<key>\w+))?")


def _project(row: Dict[str, Any], select: str) -> Dict[str, Any]:
    """The columns a PostgREST ``select`` returns, and ONLY those: ``col``, or
    ``alias:col->>key`` (the key's value as TEXT, null when absent or when the column is not a
    JSON object). Anything else fails the test, so a select string the real server would refuse
    cannot pass here."""
    out: Dict[str, Any] = {}
    for part in select.split(","):
        m = _SELECT_PART.fullmatch(part.strip())
        assert m, f"not a select this stand-in (or PostgREST) reads: {part!r} in {select!r}"
        col, key = m["col"], m["key"]
        if key is None:
            out[m["alias"] or col] = copy.deepcopy(row.get(col))
            continue
        doc = row.get(col)
        value = doc.get(key) if isinstance(doc, dict) else None
        out[m["alias"] or key] = (
            None if value is None else value if isinstance(value, str) else json.dumps(value)
        )
    return out


class _DB:
    """Rows per table. ``upsert(..., on_conflict=...)`` replaces the rows that match on the
    conflict columns and stores the payload AS JSON (what the wire carries: a `str` subclass
    arrives as a plain string). Every select is recorded as ``(table, select)``."""

    def __init__(self):
        self.rows: Dict[str, List[Dict[str, Any]]] = {}
        self.selects: List[Tuple[str, str]] = []

    def table(self, name: str) -> "_Query":
        return _Query(self, name)

    def one(self, table: str) -> Dict[str, Any]:
        (row,) = self.rows.get(table, [])
        return row


class _Query:
    def __init__(self, db: _DB, name: str):
        self.db, self.name = db, name
        self.columns: Optional[str] = None
        self.filters: List[Tuple[str, Any]] = []
        self.payload: Optional[Dict[str, Any]] = None
        self.conflict: Tuple[str, ...] = ()
        self.cap: Optional[int] = None

    def select(self, columns: str = "*", **_k):
        self.columns = columns
        return self

    def eq(self, column: str, value: Any):
        self.filters.append((column, value))
        return self

    def limit(self, n: int):
        self.cap = n
        return self

    def upsert(self, payload: Dict[str, Any], on_conflict: str = "", **_k):
        self.payload = json.loads(json.dumps(payload))
        self.conflict = tuple(c.strip() for c in on_conflict.split(",") if c.strip())
        return self

    def execute(self):
        rows = self.db.rows.setdefault(self.name, [])
        if self.payload is not None:
            assert self.conflict, "every upsert here names its conflict columns"
            rows[:] = [r for r in rows
                       if any(r.get(c) != self.payload.get(c) for c in self.conflict)]
            rows.append(self.payload)
            return NS(data=[self.payload])
        assert self.columns is not None, "a read without a select"
        self.db.selects.append((self.name, self.columns))
        hits = [r for r in rows if all(r.get(c) == v for c, v in self.filters)]
        return NS(data=[_project(r, self.columns) for r in hits[: self.cap]])


def _pp_row(stamp: Any, kind: Any = None, *, body: Any = None) -> Dict[str, Any]:
    """A profit_power_cache row as stored; ``kind`` lands under NEXT_EARNINGS_KIND_KEY."""
    doc = {"symbol": "TEST", "annual": [], "quarterly": [],
           "payload_version": ppmod._PP_PAYLOAD_VERSION} if body is None else body
    if kind is not None and isinstance(doc, dict):
        doc = {**doc, ecm.NEXT_EARNINGS_KIND_KEY: kind}
    return {"ticker": "TEST", "response_json": doc, "next_earnings_date": stamp,
            "cached_at": datetime.now(timezone.utc).isoformat()}


def _growth_on(db: _DB) -> gmod.GrowthService:
    svc = gmod.GrowthService.__new__(gmod.GrowthService)
    svc.supabase = db
    return svc


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# OVFIN-1 — what Growth copies from profit_power_cache
# ═══════════════════════════════════════════════════════════════════════════════════════════════

_PENDING = ecm.STATEMENT_PENDING_KIND


# Dates in this table are day OFFSETS from the instant Growth's clock is stopped at.
@pytest.mark.parametrize("instant", _INSTANTS, ids=lambda i: i.strftime("%Y%m%dT%H%M%SZ"))
@pytest.mark.parametrize("stamp, kind, want", [
    # the fix: PP-B-4's bound, due today → carried to tomorrow (no born-stale row)
    (0, _PENDING, 1),
    # a report day (no kind, or a kind this build does not know) keeps the report-day refresh
    (0, None, 0),
    (0, "report_day", 0),
    (0, "STATEMENT_PENDING", 0),
    (0, 1, 0),
    # the bound written TODAY (due tomorrow) is copied as it is
    (1, _PENDING, 1),
    (1, None, 1),
    (80, _PENDING, 80),
    # an expired stamp still falls back to the 24h TTL, whatever its kind
    (-1, _PENDING, None),
    (-1, None, None),
    # "no pending announcement"
    (None, _PENDING, None),
    ("", _PENDING, None),
    (None, None, None),
])
def test_growth_reads_what_kind_of_stamp_it_copies(instant, stamp, kind, want):
    stamp = _on(instant, stamp) if isinstance(stamp, int) else stamp
    want = _on(instant, want) if isinstance(want, int) else want
    db = _DB()
    db.rows["profit_power_cache"] = [_pp_row(stamp, kind)]
    with _growth_clock_at(instant):
        assert _growth_on(db)._next_earnings_date_safe("TEST") == want
    (read,) = db.selects
    assert read == ("profit_power_cache", gmod._PP_STAMP_COLUMNS), "one read, no added query"


@pytest.mark.parametrize("body", [["not", "an", "object"], "text", None])
def test_a_row_whose_payload_is_no_object_reads_as_a_report_day(body):
    """``->>`` on a non-object is null (as on the server): no kind, so TODAY stands."""
    instant = _INSTANTS[0]
    db = _DB()
    db.rows["profit_power_cache"] = [_pp_row(_on(instant, 0), body=body)]
    with _growth_clock_at(instant):
        assert _growth_on(db)._next_earnings_date_safe("TEST") == _on(instant, 0)


def test_no_profit_power_row_and_a_failed_read_are_unchanged():
    db = _DB()
    assert _growth_on(db)._next_earnings_date_safe("TEST") is None
    broken = _DB()
    broken.table = lambda _name: (_ for _ in ()).throw(ConnectionError("down"))
    assert _growth_on(broken)._next_earnings_date_safe("TEST") is ecm.CALENDAR_UNKNOWN


def test_the_select_is_the_json_path_form_the_dcf_read_uses_live():
    """`dcf_fair_value_service._read_rf_history` (verified against the live table) selects
    ``src:inputs->>rf_source_date``: the same ``alias:column->>key`` form, so the server parses
    it. The alias IS the key, which is what Growth reads back."""
    m = re.fullmatch(r"next_earnings_date, (\w+):response_json->>(\w+)", gmod._PP_STAMP_COLUMNS)
    assert m and m.group(1) == m.group(2) == ecm.NEXT_EARNINGS_KIND_KEY


# ── the stamp type and Profit Power's row ─────────────────────────────────────────────────────


def test_a_statement_pending_stamp_is_a_plain_date_to_every_reader():
    stamp = ecm.StatementPendingStamp(_day(1))
    assert stamp == _day(1) and isinstance(stamp, str) and hash(stamp) == hash(_day(1))
    assert json.dumps({"d": stamp}) == json.dumps({"d": _day(1)})
    assert ecm.stamp_is_persistable(stamp)
    assert type(json.loads(json.dumps(stamp))) is str
    assert stamp >= _day(0) and not (stamp > _day(1))
    with pytest.raises(AttributeError):
        stamp.kind = "x"       # no per-instance state: the type alone says what it is


def _pp_service(db: Any) -> ppmod.ProfitPowerService:
    svc = ppmod.ProfitPowerService.__new__(ppmod.ProfitPowerService)
    svc.supabase = db
    return svc


def _pp_response() -> ProfitPowerResponse:
    return ProfitPowerResponse(symbol="TEST", annual=[], quarterly=[])


@pytest.mark.parametrize("offset, pending", [(1, True), (1, False), (40, False), (None, False)])
def test_profit_powers_row_records_the_kind_only_for_its_look_again_bound(offset, pending):
    stamp = None if offset is None else _day(offset)
    if pending:
        stamp = ecm.StatementPendingStamp(stamp)
    recorded = _PENDING if pending else None
    db = _DB()
    _pp_service(db)._upsert_supabase_cache_safe("TEST", _pp_response(), stamp)
    row = db.one("profit_power_cache")
    assert row["next_earnings_date"] == stamp
    assert row["response_json"].get(ecm.NEXT_EARNINGS_KIND_KEY) == recorded
    assert row["response_json"]["payload_version"] == ppmod._PP_PAYLOAD_VERSION


def test_an_unknown_calendar_is_still_never_written():
    db = _DB()
    _pp_service(db)._upsert_supabase_cache_safe("TEST", _pp_response(), ecm.CALENDAR_UNKNOWN)
    assert db.rows.get("profit_power_cache", []) == []


def test_profit_power_reads_its_own_row_back_without_the_kind():
    """The kind describes the row, not the response: the decoded value carries no trace of it,
    and the payload version is unchanged (an old row without the kind still decodes)."""
    db = _DB()
    svc = _pp_service(db)
    svc._upsert_supabase_cache_safe("TEST", _pp_response(), ecm.StatementPendingStamp(_day(1)))
    got = svc._check_supabase_cache("TEST")
    assert isinstance(got, ProfitPowerResponse)
    assert ecm.NEXT_EARNINGS_KIND_KEY not in got.model_dump()
    assert got.model_dump(exclude={"as_of"}) == _pp_response().model_dump(exclude={"as_of"})


def test_the_kind_is_stripped_before_the_response_model_sees_the_row(monkeypatch):
    """Belt and braces: the read-back must not depend on the model IGNORING an unknown key (a
    model that forbade extras would turn every look-again row into a rebuild)."""
    class _Strict(ProfitPowerResponse):
        model_config = ConfigDict(extra="forbid")

    db = _DB()
    svc = _pp_service(db)
    svc._upsert_supabase_cache_safe("TEST", _pp_response(), ecm.StatementPendingStamp(_day(1)))
    monkeypatch.setattr(ppmod, "ProfitPowerResponse", _Strict)
    assert isinstance(svc._check_supabase_cache("TEST"), _Strict)


def test_profit_powers_own_row_still_drops_on_the_bounds_day():
    """PP-B-4 itself is untouched: on the day its bound comes due, Profit Power rebuilds."""
    db = _DB()
    db.rows["profit_power_cache"] = [_pp_row(_day(0), _PENDING)]
    assert _pp_service(db)._check_supabase_cache("TEST") is None


# ── the chain: Profit Power yesterday → Growth → the Overview Growth card today ───────────────


@contextmanager
def _clock_shifted(days: int):
    """Profit Power's build and row write (and the shared calendar helpers) run ``days`` off
    the real UTC clock."""
    real = datetime

    class _Shifted(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + timedelta(days=days)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(ppmod, "datetime", _Shifted)
        m.setattr(ecm, "datetime", _Shifted)
        yield


def _quarters_filed_long_ago():
    return [{"date": _day(-200 + 91 * i), "period": f"Q{i + 1}", "fiscalYear": "2026",
             "revenue": 100.0, "grossProfit": 60.0, "operatingIncome": 20.0, "netIncome": 10.0,
             "filingDate": _day(-170 + 91 * i)} for i in range(2)]       # newest filed T-79


def _cal(day: str, reported: bool) -> Dict[str, Any]:
    return {"date": day, "epsActual": 1.2 if reported else None, "epsEstimated": 1.1}


def _released_statement_pending():
    return [_cal(_day(-2), True), _cal(_day(88), False)]


def _reports_today():
    return [_cal(_day(-91), True), _cal(_day(0), False)]


async def _profit_power_built_yesterday(monkeypatch, db: _DB, calendar) -> Dict[str, Any]:
    """Profit Power's REAL getter on yesterday's clock: a cold miss, its build, and its own
    fire-and-forget row write (which reads the clock in the executor, so the wait stays inside
    the shift). Returns the row as stored."""
    monkeypatch.setattr(ppmod, "get_sector_benchmark_lookup", lambda: ppd._FakeLookup({}, {}))
    monkeypatch.setattr(ppmod, "_cache", {})
    monkeypatch.setattr(ppmod, "_inflight", {})
    fmp = ppd._fmp(**{"get_income_statement:quarter": _quarters_filed_long_ago(),
                      "get_earning_calendar_full": calendar})
    svc = _pp_service(db)
    svc.fmp = fmp
    with _clock_shifted(-1):
        await svc.get_profit_power("TEST")
        row = await _landed(db, "profit_power_cache")
        assert svc._check_supabase_cache("TEST") is not None, "fresh on the day it was written"
    return row


@pytest.fixture
def fresh(monkeypatch):
    for name in ("_cache", "_inflight", "_degraded_by_key", "_stamp_by_key", "_tier2_stamps"):
        monkeypatch.setattr(gmod, name, {})
    for name in ("_cache", "_inflight", "_degraded_by_key", "_build_stamp_by_key"):
        monkeypatch.setattr(gs, name, {})
    monkeypatch.setattr(gmod, "get_sector_benchmark_lookup", lambda: d2._EmptyLookup())


async def _landed(db: _DB, table: str) -> Dict[str, Any]:
    """The getters' fire-and-forget upserts run in the executor: wait (bounded, 10 s) for the row."""
    for _ in range(1000):
        if db.rows.get(table):
            break
        await asyncio.sleep(0.01)
    assert db.rows.get(table), f"no {table} row was written (a degraded or unbounded build?)"
    return db.one(table)


async def _overview_opens_twice(monkeypatch, db: _DB):
    """The Overview Growth card read, then the same read after the 5-minute memory window.
    Returns (stamp stored by growth_cache, stamp stored by the card's row, FMP calls of the
    first read, FMP calls of the second)."""
    fmp = d2._CountingFMP()
    _growth_svc, snap_svc = d2._wire(monkeypatch, db, fmp)
    _snap, degraded = await snap_svc.get_growth_snapshot_with_status("TEST")
    assert degraded == []
    growth_row = await _landed(db, "growth_cache")
    card_row = await _landed(db, "snapshot_cache")
    first = list(fmp.calls)
    for tier in (gmod._cache, gs._cache):
        tier.clear()                                        # the memory window has passed
    _snap, degraded = await snap_svc.get_growth_snapshot_with_status("TEST")
    assert degraded == []
    return (growth_row["next_earnings_date"], card_row["response_json"][gs._NEXT_EARNINGS_KEY],
            first, fmp.calls[len(first):])


_GROWTH_BUILD = sorted([
    "get_company_profile", "get_income_statement:annual", "get_income_statement:quarter",
    "get_cash_flow_statement:annual", "get_cash_flow_statement:quarter",
])


@pytest.mark.asyncio
async def test_a_due_look_again_bound_no_longer_rebuilds_growth_every_five_minutes(
        fresh, monkeypatch):
    """OVFIN-1, end to end. Yesterday Profit Power saw a release whose statement had not landed
    and stamped its row for today (PP-B-4). Today the Overview card misses and Growth rebuilds
    once; both rows are stamped TOMORROW, so the next open is served from them: no FMP call.
    Before the fix both rows carried TODAY and every open past the memory window paid the
    five-call rebuild again."""
    db = _DB()
    stored = await _profit_power_built_yesterday(monkeypatch, db, _released_statement_pending())
    assert stored["next_earnings_date"] == _day(0)
    assert stored["response_json"].get(ecm.NEXT_EARNINGS_KIND_KEY) == _PENDING, (
        "the getter handed its row write a plain date: the look-again kind was lost on the way"
    )

    growth_stamp, card_stamp, first, second = await _overview_opens_twice(monkeypatch, db)
    assert growth_stamp == card_stamp == _day(1)
    assert sorted(first) == _GROWTH_BUILD
    assert second == [], "a born-stale row: the card rebuilt Growth again"
    # Profit Power itself still looks again today (PP-B-4 unchanged). Its row is made fresh
    # first, so only its due stamp can retire it (written yesterday, it is past 24 h anyway).
    row = db.one("profit_power_cache")
    row["cached_at"] = datetime.now(timezone.utc).isoformat()
    assert _pp_service(db)._check_supabase_cache("TEST") is None, "PP-B-4 rebuilds on the due day"
    row["next_earnings_date"] = _day(1)
    assert _pp_service(db)._check_supabase_cache("TEST") is not None, "the stamp alone retired it"


@pytest.mark.asyncio
async def test_a_true_report_day_keeps_its_refresh(fresh, monkeypatch):
    """The contrast: yesterday Profit Power stamped today because the company REPORTS today.
    Growth copies TODAY, so both rows drop and the next open rebuilds, which is how the
    just-reported year reaches the card and the chart on the day (the report-day trade-off)."""
    db = _DB()
    stored = await _profit_power_built_yesterday(monkeypatch, db, _reports_today())
    assert stored["next_earnings_date"] == _day(0)
    assert ecm.NEXT_EARNINGS_KIND_KEY not in stored["response_json"]

    growth_stamp, card_stamp, first, second = await _overview_opens_twice(monkeypatch, db)
    assert growth_stamp == card_stamp == _day(0)
    assert sorted(first) == sorted(second) == _GROWTH_BUILD, "the report-day refresh is kept"


@pytest.mark.asyncio
async def test_the_bound_written_today_is_copied_as_it_is(fresh, monkeypatch):
    """Profit Power built TODAY with the statement still pending: its stamp is tomorrow
    already, and Growth copies it unchanged (one look a day, as Profit Power's own)."""
    db = _DB()
    db.rows["profit_power_cache"] = [_pp_row(_day(1), _PENDING)]
    growth_stamp, card_stamp, first, second = await _overview_opens_twice(monkeypatch, db)
    assert growth_stamp == card_stamp == _day(1) and second == []


# ═══════════════════════════════════════════════════════════════════════════════════════════════
# MERGE-1 — the report's "Other" is the tab's "Other"
# ═══════════════════════════════════════════════════════════════════════════════════════════════

_B = 1e9


def _breakdown(sources: List[Tuple[str, float]], reported: Optional[float],
               eliminations: Optional[float] = None) -> RevenueBreakdownResponse:
    return RevenueBreakdownResponse(
        symbol="TSMX", fiscal_year="2025",
        revenue_sources=[RevenueSourceSchema(name=n, value=v) for n, v in sources],
        cost_of_sales=0.0, operating_expense=0.0, tax=0.0,
        reported_revenue=reported, intersegment_eliminations=eliminations,
    )


def _segments_raw(current: Dict[str, float], prior: Dict[str, float]) -> List[Dict[str, Any]]:
    return [{"symbol": "TSMX", "fiscalYear": 2025, "date": "2025-12-31", "data": current},
            {"symbol": "TSMX", "fiscalYear": 2024, "date": "2024-12-31", "data": prior}]


def _engine(bd: RevenueBreakdownResponse, seg_raw=None) -> Dict[str, Any]:
    """The report's Revenue Engine, built by the collector's own path."""
    inputs = rcoll._revenue_engine_inputs(bd, seg_raw or [], [], ticker="TSMX")
    return rcoll._build_revenue_engine(
        inputs["segments"], fiscal_year=inputs["fiscal_year"],
        total_revenue=inputs["total_revenue"],
        intersegment_eliminations=inputs["intersegment_eliminations"],
    )


def _report_rows(bd: RevenueBreakdownResponse, seg_raw=None) -> List[Tuple[str, float, float]]:
    """(name, $, prior $) as the report and its PDF print them, largest first."""
    return [(s["name"], round(s["current_revenue"] * 1e6), round(s["previous_revenue"] * 1e6))
            for s in _engine(bd, seg_raw)["segments"]]


def _tab_rows(bd: RevenueBreakdownResponse) -> List[Tuple[str, float]]:
    """The tab, in ITS order: the route's display names (`display_revenue_breakdown`), then
    `StockRepository`'s `RevenueBreakdownDTO.toDisplayModel` fold (pinned below): into the FIRST
    row received as exactly "Other", else a new "Other" at the END; nothing unless the
    remainder is above 0.5% of reported revenue, nothing on a gross stack. The tab keeps the
    route's order and the report sorts largest first, so the two are compared order-free."""
    shown = display_revenue_breakdown(bd)
    rows = [[s.name, s.value] for s in shown.revenue_sources]
    reported = shown.reported_revenue
    if shown.intersegment_eliminations is None and reported and reported > 0:
        remainder = reported - sum(v for _, v in rows)
        if remainder > reported * rcoll._UNATTRIBUTED_FOLD_FLOOR:
            idx = next((i for i, (n, _) in enumerate(rows) if n == rcoll._OTHER_SEGMENT_NAME),
                       None)
            if idx is None:
                rows.append([rcoll._OTHER_SEGMENT_NAME, remainder])
            else:
                rows[idx][1] += remainder
    return [(n, round(v)) for n, v in rows]


def _same_rows(report: List[Tuple[str, float, float]], tab: List[Tuple[str, float]]) -> bool:
    return sorted((n, v) for n, v, _ in report) == sorted(tab)


def test_the_tab_fold_modelled_here_is_the_apps():
    """`_tab_rows` stands in for the Swift fold, so pin everything it copies from the Swift source
    (comment-stripped, brace-bound): every received row is kept, in order, with its name and
    value; only a NET stack with a positive reported revenue folds; the remainder is reported
    revenue less the sum of EVERY row; only a remainder ABOVE 0.5% of it folds; the FIRST row
    named exactly "Other" ADDS it, else an "Other" holding just the remainder is appended; and
    nothing else writes to the rows before they are handed on. Mutation-checked by hand on
    2026-12-22: "Others" in the match, `>=`, 0.01, a fold with no else, a replace instead of an
    add, a subtract, a doubled append, a sum that skips "Unallocated", a re-sort before the
    return, a sorted hand-off, a filtered loop, an `if`-wrapped append in the loop and a `+=`
    write (in the loop or after the fold) each fail it. A failure means the pinned Swift FORM
    changed, not necessarily its behaviour: re-check `_tab_rows` against the new form."""
    dto = ios_rr._decl_body(ios_rr._code(ios_rr._REPO_SWIFT), "struct RevenueBreakdownDTO")
    body = ios_rr._decl_body(dto, "func toDisplayModel() -> RevenueBreakdownData")
    other = re.escape(json.dumps(rcoll._OTHER_SEGMENT_NAME))
    changed = "the pinned Swift form changed ({}): re-check `_tab_rows` against it"
    # every received row, in order, name and value unchanged: ONE unfiltered loop (its header is
    # checked before it is cut out, so a `where` or `forEach` fails here, by name) whose append
    # runs for every row (at the loop's own brace depth, never inside an `if`), never skipped
    header = "for source in revenueSources {"
    assert body.count(header) == 1, changed.format("the row loop's header")
    loop = ios_rr._decl_body(body, header)
    appends = list(re.finditer(r"\bsources\.append\(RevenueSource\(name:\s*source\.name,\s*"
                               r"value:\s*source\.value,", loop))
    assert len(appends) == 1, changed.format("the row loop's append")
    before = loop[: appends[0].start()]
    assert before.count("{") - before.count("}") == 1, changed.format("an append that is conditional")
    assert not re.search(r"\b(?:continue|break|return)\b", loop), changed.format("a skipped row")
    # the gate, the sum and the remainder
    assert re.search(r"if intersegmentEliminations == nil,\s*let reportedRevenue,\s*"
                     r"reportedRevenue > 0\s*\{", body)
    assert re.search(r"let segmentSum\s*=\s*sources\.reduce\(0\)\s*\{\s*\$0\s*\+\s*"
                     r"\$1\.value\s*\}\s*\n", body), changed.format("the row sum")
    assert re.search(r"let remainder\s*=\s*reportedRevenue\s*-\s*segmentSum\s*\n", body)
    floor = re.findall(r"if remainder\s*(>=?)\s*reportedRevenue\s*\*\s*([0-9.]+)\s*\{", body)
    assert floor == [(">", repr(rcoll._UNATTRIBUTED_FOLD_FLOOR))], floor
    # the fold: ADD into the first "Other", else append one holding the remainder
    fold = re.search(
        r"if let idx = sources\.firstIndex\(where:\s*\{\s*\$0\.name\s*==\s*" + other
        + r"\s*\}\)\s*\{\s*sources\[idx\]\s*=\s*RevenueSource\(name:\s*" + other
        + r",\s*value:\s*sources\[idx\]\.value\s*\+\s*remainder\s*,[^{}]*\}\s*else\s*\{"
        + r"\s*sources\.append\(RevenueSource\(name:\s*" + other + r",\s*value:\s*remainder\s*,",
        body)
    assert fold, changed.format('the fold into the first "Other", else a new one')
    # nothing else touches the rows (no sort, no filter, no reassignment, no compound write such
    # as `sources += [...]`), and they go out as is
    touches = re.findall(
        r"\bsources(?:\s*\.\s*\w+|\[\w+\]\s*[-+*/]?=(?!=)|\s*[-+*/]?=(?!=))", body)
    assert [re.sub(r"\s+", "", t) for t in touches] == [
        "sources.append", "sources.reduce", "sources.firstIndex", "sources[idx]=",
        "sources.append"], touches
    assert re.search(r"return RevenueBreakdownData\([^()]*\brevenueSources:\s*sources\s*,", body)
    assert rcoll._OTHER_SEGMENT_NAME == OTHER_SEGMENT_NAME == "Other"


@pytest.mark.parametrize("raw, shown", [
    # a member key whose stem reads "other", in any case, is the catch-all
    ("OTHER [member]", "Other"), ("other [member]", "Other"), ("OTHER [MEMBER]", "Other"),
    ("OTHERMember", "Other"), ("otherMember", "Other"), ("  oThEr [member]  ", "Other"),
    ("Other [member]", "Other"), ("OtherMember", "Other"),
    # nothing cut, or another word: untouched
    ("OTHER", "OTHER"), ("other", "other"), ("Others [member]", "Others"),
    ("Other Products [member]", "Other Products"), ("Brother [member]", "Brother"),
    ("OtherSegmentsMember", "OtherSegments"), ("[member]", "[member]"), ("Member", "Member"),
    (None, None), (5, 5),
])
def test_a_cut_name_that_reads_other_is_shown_as_the_catch_all(raw, shown):
    assert display_segment_name(raw) == shown


@pytest.mark.parametrize("other_key", [
    "Other [member]", "OtherMember", "  Other [member]  ", "Other [Member]",
    "Other [member] [member]",
    # the same row in other cases: the tab greys it and folds into it too
    "OTHER [member]", "other [member]", "OTHERMember", "otherMember", "OTHER [MEMBER]",
])
def test_the_filers_own_other_takes_the_remainder_once(other_key):
    """The review's case: reported 100, "Wafer [member]" 80, the filer's own Other 18 — the tab
    shows Wafer 80 and ONE grey Other 20; so does the report now, with no prior-year figure (its
    old 15 did not hold the remainder)."""
    bd = _breakdown([("Wafer [member]", 80 * _B), (other_key, 18 * _B)], 100 * _B)
    seg_raw = _segments_raw({"Wafer [member]": 80 * _B, other_key: 18 * _B},
                            {"Wafer [member]": 70 * _B, other_key: 15 * _B})
    report = _report_rows(bd, seg_raw)
    assert report == [("Wafer", 80 * _B, 70 * _B), ("Other", 20 * _B, 0)]
    assert _same_rows(report, _tab_rows(bd))
    assert [n for n, _ in _tab_rows(bd)].count("Other") == 1


@pytest.mark.parametrize("sources, want", [
    # the breakdown's own "Other" (raw) is still the one that takes it; the filer's
    # "Other [member]" collides with it and keeps its raw name on both surfaces
    ([("Wafer [member]", 80.0), ("Other", 10.0), ("Other [member]", 8.0)],
     [("Wafer", 80.0), ("Other", 12.0), ("Other [member]", 8.0)]),
    ([("Wafer [member]", 80.0), ("Other", 10.0), ("OTHER [member]", 8.0)],
     [("Wafer", 80.0), ("Other", 12.0), ("OTHER [member]", 8.0)]),
    # a filer's own "OTHER [member]" is the tab's "Other"
    ([("Wafer", 80.0), ("OTHER [member]", 18.0)], [("Wafer", 80.0), ("Other", 20.0)]),
    # a bare "OTHER" is matched EXACTLY on both surfaces, as the tab's `== "Other"`: a row of its
    # own. Neither surface sees one today (the breakdown service renames a bare one "Other",
    # `_extract_segments`); pinned so the report's match never drifts from the tab's.
    ([("Wafer", 80.0), ("OTHER", 18.0)], [("Wafer", 80.0), ("OTHER", 18.0), ("Other", 2.0)]),
    # two keys that both clean to "Other" keep their raw names: neither is the tab's "Other"
    ([("Wafer [member]", 80.0), ("Other [member]", 9.0), ("OtherMember", 9.0)],
     [("Wafer", 80.0), ("Other [member]", 9.0), ("OtherMember", 9.0), ("Other", 2.0)]),
    ([("Wafer [member]", 80.0), ("OTHER [member]", 9.0), ("otherMember", 9.0)],
     [("Wafer", 80.0), ("OTHER [member]", 9.0), ("otherMember", 9.0), ("Other", 2.0)]),
    # no Other-like row at all: one is drawn for the remainder
    ([("Wafer [member]", 80.0), ("Platform [member]", 18.0)],
     [("Wafer", 80.0), ("Platform", 18.0), ("Other", 2.0)]),
    # "Others" / "Other Products" are filer labels, never the tab's "Other"
    ([("Wafer", 80.0), ("Other Products [member]", 18.0)],
     [("Wafer", 80.0), ("Other Products", 18.0), ("Other", 2.0)]),
    ([("Wafer", 80.0), ("Others [member]", 18.0)],
     [("Wafer", 80.0), ("Others", 18.0), ("Other", 2.0)]),
    # the filer's Other is the LARGEST row: it still takes the remainder and leads the stack
    ([("Other [member]", 60.0), ("Wafer [member]", 38.0)],
     [("Other", 62.0), ("Wafer", 38.0)]),
    # 0.6% of revenue unattributed: above the floor, so both fold it
    ([("Wafer [member]", 80.0), ("Other [member]", 19.4)], [("Wafer", 80.0), ("Other", 20.0)]),
])
def test_the_report_folds_where_the_tab_folds(sources, want):
    bd = _breakdown([(n, v * _B) for n, v in sources], 100 * _B)
    report = [(n, v / _B) for n, v, _ in _report_rows(bd)]
    assert report == want
    assert sorted((n, v / _B) for n, v in _tab_rows(bd)) == sorted(want)


def test_the_tab_keeps_the_routes_order_and_the_report_sorts_largest_first():
    """A difference older than MERGE-1, and cosmetic (review T3): the tab folds in place or
    appends "Other" at the end and never re-sorts; the report lists largest first. The rows and
    figures are the same."""
    bd = _breakdown([("Wafer [member]", 80 * _B), ("Platform [member]", 1 * _B)], 100 * _B)
    assert [n for n, _ in _tab_rows(bd)] == ["Wafer", "Platform", "Other"]
    assert [n for n, _, _ in _report_rows(bd)] == ["Wafer", "Other", "Platform"]
    assert _same_rows(_report_rows(bd), _tab_rows(bd))


@pytest.mark.parametrize("sources, reported, eliminations", [
    ([("Wafer [member]", 80.0), ("Other [member]", 19.6)], 100.0, None),   # 0.4%: noise
    ([("Wafer [member]", 80.0), ("Other [member]", 19.5)], 100.0, None),   # exactly 0.5%
    ([("Wafer [member]", 80.0), ("Other [member]", 20.0)], 100.0, None),   # exact
    ([("Wafer [member]", 81.0), ("Other [member]", 20.0)], 100.0, None),   # segments exceed it
    ([("Wafer [member]", 90.0), ("Other [member]", 20.0)], 100.0, 10.0),   # gross stack
    ([("Wafer [member]", 80.0), ("Other [member]", 18.0)], None, None),    # no reported revenue
])
def test_no_fold_where_the_tab_draws_none(sources, reported, eliminations):
    """The filer's Other keeps its own figure and prior year wherever the tab folds nothing."""
    bd = _breakdown([(n, v * _B) for n, v in sources],
                    None if reported is None else reported * _B,
                    None if eliminations is None else eliminations * _B)
    seg_raw = _segments_raw({n: v * _B for n, v in sources}, {n: 0.5 * v * _B for n, v in sources})
    engine = _engine(bd, seg_raw)
    report = {s["name"]: (s["current_revenue"] * 1e6, s["previous_revenue"]) for s in engine["segments"]}
    other = report["Other"]
    assert other[0] == pytest.approx(dict(sources)["Other [member]"] * _B) and other[1] > 0
    assert [s["name"] for s in engine["segments"]].count("Other") == 1
    assert np_.ENGINE_OTHER_MEASURED_KEY not in engine, "nothing folded, nothing to credit"
    assert sorted((n, round(v)) for n, (v, _) in report.items()) == sorted(_tab_rows(bd))


def test_the_fold_never_renames_or_drops_a_row_and_the_shares_add_up():
    rows = [{"name": "Wafer [member]", "current_revenue": 80.0, "previous_revenue": 70.0,
             "total_revenue": 100.0},
            {"name": "Other [member]", "current_revenue": 18.0, "previous_revenue": 15.0,
             "total_revenue": 100.0}]
    out = rcoll._fold_unattributed_remainder(copy.deepcopy(rows), 100.0, 98.0, "TSMX", "2025")
    assert [r["name"] for r in out] == ["Wafer [member]", "Other [member]"], "raw keys kept"
    assert sum(r["current_revenue"] for r in out) == pytest.approx(100.0)
    assert out[1]["previous_revenue"] == 0.0 and out[0]["previous_revenue"] == 70.0
    assert out[1][rcoll._MEASURED_BEFORE_FOLD] == 18.0, "the part that had a prior year"
    assert rcoll._MEASURED_BEFORE_FOLD not in out[0]


@pytest.mark.parametrize("prior", [0.0, None, -3.0, float("nan"), "n/a"])
def test_a_folded_row_without_a_usable_prior_year_records_no_measured_part(prior):
    rows = [{"name": "Wafer", "current_revenue": 80.0, "previous_revenue": 70.0,
             "total_revenue": 100.0},
            {"name": "Other [member]", "current_revenue": 18.0, "previous_revenue": prior,
             "total_revenue": 100.0}]
    out = rcoll._fold_unattributed_remainder(rows, 100.0, 98.0, "TSMX", "2025")
    assert all(rcoll._MEASURED_BEFORE_FOLD not in r for r in out)


@pytest.mark.parametrize("junk", [None, 5, ""])
def test_a_nameless_row_is_never_the_tabs_other(junk):
    rows = [{"name": junk, "current_revenue": 80.0, "previous_revenue": 0.0,
             "total_revenue": 100.0}]
    out = rcoll._fold_unattributed_remainder(rows, 100.0, 80.0, "TSMX", "2025")
    assert [r["name"] for r in out] == [junk, "Other"]
    assert out[1]["current_revenue"] == pytest.approx(20.0)


# ── the analysis note's gate: a folded Other's measured part still counts ─────────────────────

_P = get_persona_config("warren_buffett")
_MIX_ONLY = "Most segment revenue has no comparable prior-year figure"


def _note_prompt(engine: Dict[str, Any]) -> str:
    return np_._revenue_engine_analysis_note_prompt(_P, "EV", {"revenue_engine": engine})


@pytest.mark.parametrize("current, prior, measured_mix", [
    # the review's cases: a filer's large Other WITH a prior year takes a 2% remainder
    ({"Wafer [member]": 58, "Other [member]": 40},
     {"Wafer [member]": 50, "Other [member]": 35}, True),
    ({"Wafer [member]": 66, "Other [member]": 20, "Platform [member]": 12},
     {"Wafer [member]": 60, "Other [member]": 18}, True),
    ({"Wafer [member]": 58, "OTHER [member]": 40},
     {"Wafer [member]": 50, "OTHER [member]": 35}, True),
    # an Other with no prior year credits nothing: most revenue is unmeasured
    ({"Wafer [member]": 58, "Other [member]": 40}, {"Wafer [member]": 50}, False),
    # the SNDK shape with a small measured Other: still the mix only
    ({"Edge [member]": 60, "Datacenter [member]": 26, "Other [member]": 12},
     {"Other [member]": 10}, False),
])
def test_a_folded_others_measured_part_still_counts_for_the_note(current, prior, measured_mix):
    """MERGE1-2: the fold zeroes the Other row's prior year (its figure now holds the
    remainder), which took the 40 of the first case out of the gate's measured share: 0.98 →
    0.58, and the note fell to "describe the mix only". The part that HAD a prior year is
    carried to the gate; the row still reads "No prior-year figure"."""
    bd = _breakdown([(n, v * _B) for n, v in current.items()], 100 * _B)
    seg_raw = _segments_raw({n: v * _B for n, v in current.items()},
                            {n: v * _B for n, v in prior.items()})
    engine = _engine(bd, seg_raw)
    other = next(s for s in engine["segments"] if s["name"] == "Other")
    assert other["previous_revenue"] == 0.0 and other["current_revenue"] == pytest.approx(
        (current.get("Other [member]") or current.get("OTHER [member]")) * 1e3 + 2e3)
    assert (_MIX_ONLY not in _note_prompt(copy.deepcopy(engine))) is measured_mix
    if measured_mix:
        bare = copy.deepcopy(engine)
        bare.pop(np_.ENGINE_OTHER_MEASURED_KEY)
        assert _MIX_ONLY in _note_prompt(bare), "a case the fold used to flip"


def _engine_at_the_gate(**extra: Any) -> Dict[str, Any]:
    """An engine as the prompt reads it (millions) whose measured share sits JUST under the gate:
    "Wafer" 699.5 with a prior year, a folded "Other" 300.5 without. Uncredited 0.6995; a credit
    of 1.0 makes it 0.7005, so anything wrongly read as a number at all flips the frame."""
    total = 1000.0
    return {"segments": [
        {"name": "Wafer", "current_revenue": 699.5, "previous_revenue": 600.0,
         "total_revenue": total},
        {"name": "Other", "current_revenue": 300.5, "previous_revenue": 0.0,
         "total_revenue": total},
    ], "total_revenue": total, "reporting_currency": "USD", **extra}


def test_the_engine_at_the_gate_turns_on_a_single_unit():
    assert _MIX_ONLY in _note_prompt(_engine_at_the_gate())
    assert _MIX_ONLY not in _note_prompt(
        _engine_at_the_gate(**{np_.ENGINE_OTHER_MEASURED_KEY: 1.0}))


def _measured_engine() -> Dict[str, Any]:
    bd = _breakdown([("Wafer [member]", 58 * _B), ("Other [member]", 40 * _B)], 100 * _B)
    return _engine(bd, _segments_raw({"Wafer [member]": 58 * _B, "Other [member]": 40 * _B},
                                     {"Wafer [member]": 50 * _B, "Other [member]": 35 * _B}))


@pytest.mark.parametrize("junk", [float("nan"), float("inf"), True, None, "x", [1.0]])
def test_a_bad_measured_part_credits_nothing(junk):
    """Each would lift the at-the-gate engine if it were read as a number (`True` as 1.0)."""
    engine = _engine_at_the_gate(**{np_.ENGINE_OTHER_MEASURED_KEY: junk})
    assert _MIX_ONLY in _note_prompt(engine)


@pytest.mark.parametrize("measured", [-40_000.0, -1.0, 0.0, float("-inf")])
def test_a_negative_or_zero_measured_part_counts_as_nothing(measured):
    """The share clamps a row's measured part to [0, the row]: pinned here directly. The prompt's
    `<= 0` guard in front of it is defence in depth (deleting it alone changes no answer)."""
    rows = [{"name": "Wafer", "curr": 699.5, "yoy_pct": 16.6, "measured": 0.0},
            {"name": "Other", "curr": 300.5, "yoy_pct": None, "measured": measured}]
    assert np_._measured_segment_share(rows) == pytest.approx(0.6995)
    assert _MIX_ONLY in _note_prompt(_engine_at_the_gate(**{np_.ENGINE_OTHER_MEASURED_KEY: measured}))


@pytest.mark.parametrize("current, prior", [
    # a filer's Other [member] (with a prior year) is most of revenue; Wafer has none
    ({"Wafer [member]": 25, "Other [member]": 73}, {"Other [member]": 70}),
    ({"Wafer [member]": 25, "OtherMember": 73}, {"OtherMember": 70}),
])
def test_no_frame_rests_on_a_yoy_the_prompt_does_not_show(current, prior):
    """GATE-1 (2026-12-22): when only the folded Other's credit carries the gate, every row reads
    "YoY n/a", so the note describes the mix only: never "steady" over no figure, never "use the
    YoY numbers above". One YoY shown on a real row restores the measured frames."""
    def prompt_for(prior_rows):
        bd = _breakdown([(n, v * _B) for n, v in current.items()], 100 * _B)
        engine = _engine(bd, _segments_raw({n: v * _B for n, v in current.items()},
                                           {n: v * _B for n, v in prior_rows.items()}))
        assert engine[np_.ENGINE_OTHER_MEASURED_KEY] == pytest.approx(73_000.0)
        return _note_prompt(engine)

    blind = prompt_for(prior)
    assert _MIX_ONLY in blind
    assert "Say the mix is steady" not in blind and "Use the YoY numbers above" not in blind
    seen = prompt_for(dict(prior, **{"Wafer [member]": 20}))
    assert _MIX_ONLY not in seen and "Wafer is the engine pulling growth forward" in seen


def test_the_credit_never_exceeds_the_row_and_lands_on_the_folded_other_only():
    engine = _measured_engine()
    engine[np_.ENGINE_OTHER_MEASURED_KEY] = 10 ** 12          # far more than the row
    rows = [{"name": s["name"], "curr": s["current_revenue"],
             "yoy_pct": None if not s["previous_revenue"] else 1.0,
             "measured": engine[np_.ENGINE_OTHER_MEASURED_KEY] if s["name"] == "Other" else 0.0}
            for s in engine["segments"]]
    assert np_._measured_segment_share(rows) == pytest.approx(1.0)
    # no row shown as "Other": nothing is credited (the key names the fold's target only)
    renamed = copy.deepcopy(_measured_engine())
    for s in renamed["segments"]:
        if s["name"] == "Other":
            s["name"] = "Platform"
    assert _MIX_ONLY in _note_prompt(renamed)


def test_the_measured_part_is_internal_and_never_stored():
    engine = _measured_engine()
    assert engine[np_.ENGINE_OTHER_MEASURED_KEY] == pytest.approx(40_000.0)   # millions
    # the response model would drop it even if a path skipped the pop
    dumped = RevenueEngineResponse.model_validate(engine).model_dump()
    assert np_.ENGINE_OTHER_MEASURED_KEY not in dumped
    # Stage B reads it (each prompt is built when its job is) and pops it from the REPORT's own
    # copy; the engine it was copied from keeps it.
    report = _fully_populated_report()
    report["revenue_engine"] = dict(engine)
    jobs = np_.build_narrative_jobs(_P, "EV", report)
    (note,) = [j for j in jobs if j.label == "revenue_engine_analysis_note"]
    assert _MIX_ONLY not in note.prompt
    assert np_.ENGINE_OTHER_MEASURED_KEY not in report["revenue_engine"]
    assert engine[np_.ENGINE_OTHER_MEASURED_KEY] == pytest.approx(40_000.0)


def _collected_with_a_fold() -> rcoll.CollectedTickerData:
    out = _make_collected_data(ticker="TSMX")
    current = {"Wafer [member]": 58 * _B, "Other [member]": 40 * _B}
    out.revenue_breakdown = _breakdown(list(current.items()), 100 * _B)
    out.segments_raw = _segments_raw(current, {"Wafer [member]": 50 * _B,
                                               "Other [member]": 35 * _B})
    rcoll.TickerReportDataCollector()._build_sections(out)
    return out


def test_the_measured_part_rides_outside_the_cached_engine():
    """GATE-2 (2026-12-22): the collection is cached and read by other builds, so the measured
    part never sits in its engine. A build that does not know the field skips it on read, and
    never copies it onto a report it would store whole; this build's `assemble_report` copies
    it onto the report's own engine, where `build_narrative_jobs` reads it and pops it."""
    key, fld = np_.ENGINE_OTHER_MEASURED_KEY, "revenue_engine_other_measured"
    out = _collected_with_a_fold()
    assert key not in out.revenue_engine_partial
    assert out.revenue_engine_other_measured == pytest.approx(40_000.0)
    assert [s["name"] for s in out.revenue_engine_partial["segments"]] == ["Wafer", "Other"]

    payload = tdc._serialize(out)
    assert payload is not None and payload[fld] == pytest.approx(40_000.0)
    assert key not in payload["revenue_engine_partial"]
    names = {f.name for f in dataclasses.fields(rcoll.CollectedTickerData)}
    back = tdc._deserialize(copy.deepcopy(payload), names)
    older = tdc._deserialize(copy.deepcopy(payload), names - {fld})
    assert back.revenue_engine_other_measured == pytest.approx(40_000.0)
    assert older.revenue_engine_other_measured is None

    coll = rcoll.TickerReportDataCollector()
    report = coll.assemble_report(back, np_.stage_a_fallback())
    assert report["revenue_engine"][key] == pytest.approx(40_000.0)
    assert key not in back.revenue_engine_partial
    jobs = np_.build_narrative_jobs(_P, "EV", report)
    (note,) = [j for j in jobs if j.label == "revenue_engine_analysis_note"]
    assert _MIX_ONLY not in note.prompt
    assert key not in report["revenue_engine"]
    # a collection cached before this build: no credit, and the note falls to the mix
    old_report = coll.assemble_report(older, np_.stage_a_fallback())
    assert key not in old_report["revenue_engine"]


def test_a_rebuild_without_a_fold_clears_the_field():
    out = _collected_with_a_fold()
    out.revenue_breakdown = _breakdown([("Wafer [member]", 58 * _B),
                                        ("Other [member]", 42 * _B)], 100 * _B)
    rcoll.TickerReportDataCollector()._build_sections(out)
    assert out.revenue_engine_other_measured is None
    assert np_.ENGINE_OTHER_MEASURED_KEY not in out.revenue_engine_partial
