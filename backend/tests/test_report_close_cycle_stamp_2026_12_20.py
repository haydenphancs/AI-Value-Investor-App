"""A collection that started before 18:00 ET and ended after it belongs to the OLD close cycle
(2026-12-20): the shared caches judge it by the instant it started, never by its write time."""
from __future__ import annotations

import asyncio
import dataclasses
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.services import ticker_data_cache as tdc
from app.services import ticker_report_cache as trc
from app.services.agents import ticker_report_data_collector as C
from app.services.ticker_report_cache import (
    COLLECTED_AT_KEY, current_close_cycle_start, freshness_stamp, is_cache_fresh,
    report_predates_close_cycle,
)
from app.schemas.ticker_report import TickerReportResponse
from app.services.agents.narrative_prompts import stage_a_fallback
from tests.test_ticker_data_cache import _sample
from tests.test_ticker_report_schema_parity import _make_collected_data, _no_live_benchmark_lookup  # noqa: F401

# Friday 2026-12-18 18:00 ET = 23:00 UTC; the cycle then lasts until Monday 18:00 ET.
CLOSE = datetime(2026, 12, 18, 23, 0, tzinfo=timezone.utc)
BEFORE, AFTER = CLOSE - timedelta(minutes=1), CLOSE + timedelta(minutes=2)


def test_data_collected_at_17_59_is_stale_at_18_02():
    stamp = datetime.fromisoformat(freshness_stamp(BEFORE.isoformat(), now=AFTER))
    assert stamp == BEFORE
    assert is_cache_fresh(stamp, now=AFTER) is False
    assert is_cache_fresh(AFTER, now=AFTER) is True, "the write time read as fresh all weekend"


def test_data_collected_after_the_boundary_stays_fresh_until_the_next_one():
    stamp = datetime.fromisoformat(freshness_stamp(CLOSE.isoformat(), now=AFTER))
    assert is_cache_fresh(stamp, now=AFTER) and is_cache_fresh(stamp, now=CLOSE + timedelta(days=2))
    assert not is_cache_fresh(stamp, now=CLOSE + timedelta(days=3, minutes=1))


@pytest.mark.parametrize("raw", [None, "", "  ", "soon", 5, {}, [], "2026-13-45T00:00:00", "NaN",
                                 (AFTER + timedelta(hours=1)).isoformat(), "9999-12-31T23:59:59-23:00"])
def test_an_unusable_stamp_writes_now_as_before(raw):
    assert freshness_stamp(raw, now=AFTER) == AFTER.isoformat()


@pytest.mark.parametrize("raw", ["2026-12-18T22:59:00", "2026-12-18T22:59:00Z",
                                 "2026-12-18T17:59:00-05:00"])
def test_the_stamp_is_read_as_an_instant(raw):
    assert freshness_stamp(raw, now=AFTER) == BEFORE.isoformat()
    assert report_predates_close_cycle({COLLECTED_AT_KEY: raw}, now=AFTER) is True


@pytest.mark.parametrize("report, stale", [
    ({COLLECTED_AT_KEY: BEFORE.isoformat()}, True), ({COLLECTED_AT_KEY: CLOSE.isoformat()}, False),
    ({COLLECTED_AT_KEY: AFTER.isoformat()}, False),
    ({}, False), ({COLLECTED_AT_KEY: None}, False), ({COLLECTED_AT_KEY: "x"}, False),
    (None, False), ([], False),
    # an older CLOSE is legitimate (a holiday, a bar posted late): only the instant counts
    ({COLLECTED_AT_KEY: AFTER.isoformat(), "live_date": "Dec 17, 2026"}, False),
])
def test_which_reports_predate_the_cycle(report, stale):
    assert report_predates_close_cycle(report, now=AFTER) is stale


# ── the collector stamps it ──────────────────────────────────────────────────

def _run_collect(monkeypatch):
    marks = {}

    async def fetch(self, out):
        marks["fetch"] = datetime.now(timezone.utc)
        out.profile = {"symbol": "AAPL"}
        await asyncio.sleep(0.01)

    def sections(self, out):
        out.meta = {"symbol": "AAPL"}          # what the real one does: assign it afresh
        marks["end"] = datetime.now(timezone.utc)

    monkeypatch.setattr(C.TickerReportDataCollector, "_fetch_all", fetch)
    monkeypatch.setattr(C.TickerReportDataCollector, "_compute_metrics", lambda self, out: None)
    monkeypatch.setattr(C.TickerReportDataCollector, "_build_sections", sections)
    coll = C.TickerReportDataCollector.__new__(C.TickerReportDataCollector)
    coll._apply_intraday_chart = AsyncMock()
    return asyncio.run(coll._collect_fresh("AAPL")), marks


def test_the_stamp_is_the_start_of_the_collection(monkeypatch):
    out, marks = _run_collect(monkeypatch)
    at = datetime.fromisoformat(out.meta["collected_at"])
    assert at.tzinfo is not None and at <= marks["fetch"] < marks["end"]
    assert out.meta["symbol"] == "AAPL"


def test_the_stamp_survives_the_collection_cache(monkeypatch):
    fresh, _ = _run_collect(monkeypatch)
    out = _sample()
    out.meta = fresh.meta
    names = {f.name for f in dataclasses.fields(out)}
    assert tdc._deserialize(tdc._serialize(out), names).meta["collected_at"] == out.meta["collected_at"]


# ── the two cache writers ────────────────────────────────────────────────────

class _Db:
    def __init__(self):
        self.rows = []

    def table(self, name):
        return self

    def upsert(self, row, **kw):
        self.rows.append(row)
        return self

    def __getattr__(self, name):
        return lambda *a, **k: self

    def execute(self):
        return NS(data=[])


@pytest.fixture
def db(monkeypatch):
    fake = _Db()
    for mod in (tdc, trc):
        monkeypatch.setattr(mod, "get_supabase", lambda: fake)
    return fake


def _previous_cycle():
    return current_close_cycle_start() - timedelta(minutes=1)


def _collection(at):
    out = _sample()                             # the shape the read-back check accepts
    out.ticker, out.grounding_free = "AAPL", True
    out.meta = {**out.meta, **({"collected_at": at} if at is not None else {})}
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("known", [True, False])
async def test_the_collection_cache_keeps_the_start(db, known):
    start = _previous_cycle()
    await tdc.store_collection("AAPL", _collection(start.isoformat() if known else None))
    (row,) = db.rows
    written = datetime.fromisoformat(row["cached_at"])
    assert (written == start) is known and is_cache_fresh(written) is (not known)


@pytest.mark.asyncio
@pytest.mark.parametrize("offset", [-1, 0, None])
async def test_the_report_cache_keeps_the_start(db, monkeypatch, offset):
    """A report collected before the cycle began is never written: no read would serve it, and it
    would replace the valid report another run collected after 18:00 ET."""
    start = current_close_cycle_start() + timedelta(minutes=offset or 0)
    monkeypatch.setattr(trc, "report_schema_problem", lambda _r: None)
    monkeypatch.setattr(trc, "report_dcf_source_matches", lambda _r: True)
    report = {"symbol": "AAPL", "_grounding_free": True}
    if offset is not None:
        report[COLLECTED_AT_KEY] = start.isoformat()
    await trc.upsert_cached_report("AAPL", "warren_buffett", report)
    if offset == -1:
        assert db.rows == []
        return
    (row,) = db.rows
    written = datetime.fromisoformat(row["cached_at"])
    assert (written == start) is (offset == 0) and is_cache_fresh(written)


# ── the warm path's cooldown ─────────────────────────────────────────────────

@pytest.fixture
def warms(monkeypatch):
    """`warm_ticker_collection` on fakes: `state["lost"]` is what the next collection loses."""
    state = {"calls": [], "lost": ["macro:partial"], "now": 1_000.0}

    class _Collector:
        def __init__(self, fmp=None):
            pass

        async def _collect_fresh(self, ticker):
            state["calls"].append(ticker)
            if isinstance(state["lost"], Exception):
                raise state["lost"]
            await asyncio.sleep(0)
            return NS(degraded_sections=list(state["lost"]), profile={"x": 1})

    async def _miss(_ticker):
        return None

    monkeypatch.setattr(tdc, "_WARM_DEGRADED_AT", {})
    monkeypatch.setattr(tdc, "_WARM_SEMAPHORE", None)
    monkeypatch.setattr(tdc, "get_cached_collection", _miss)
    monkeypatch.setattr(tdc, "is_cached_collection_fresh", _miss)
    monkeypatch.setattr(tdc, "store_collection", AsyncMock())
    monkeypatch.setattr(tdc, "time", NS(monotonic=lambda: state["now"], time=lambda: state["now"],
                                        perf_counter=lambda: state["now"]))
    monkeypatch.setattr(C, "TickerReportDataCollector", _Collector)
    monkeypatch.setattr("app.integrations.fmp.get_fmp_client", lambda: object())
    return state


@pytest.mark.asyncio
async def test_a_degraded_warm_is_not_repeated_for_half_an_hour(warms):
    for _ in range(3):
        await tdc.warm_ticker_collection("aapl")
    await tdc.warm_ticker_collection("MSFT")
    assert warms["calls"] == ["AAPL", "MSFT"], "one ticker's cooldown is its own"
    warms["now"] += 1_799
    await tdc.warm_ticker_collection("AAPL")
    assert warms["calls"].count("AAPL") == 1
    warms["now"] += 1
    warms["lost"] = []
    await tdc.warm_ticker_collection("AAPL")
    assert warms["calls"].count("AAPL") == 2
    assert tdc._WARM_DEGRADED_AT == {}, "a good warm clears its own stamp, an expired one is dropped"


@pytest.mark.asyncio
async def test_the_cooldown_never_holds_back_a_report(warms):
    await tdc.warm_ticker_collection("AAPL")
    out = await tdc.get_or_collect("AAPL", lambda: C.TickerReportDataCollector()._collect_fresh("AAPL"))
    assert out.profile and warms["calls"] == ["AAPL", "AAPL"]


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", [[], RuntimeError("boom")])
async def test_a_complete_or_failed_warm_starts_no_cooldown(warms, lost):
    warms["lost"] = lost
    await tdc.warm_ticker_collection("AAPL")
    await tdc.warm_ticker_collection("AAPL")
    assert warms["calls"] == ["AAPL", "AAPL"] and tdc._WARM_DEGRADED_AT == {}


@pytest.mark.asyncio
async def test_a_warm_that_queued_behind_the_degraded_one_does_not_repeat_it(warms, monkeypatch):
    monkeypatch.setattr(tdc, "_WARM_SEMAPHORE", asyncio.Semaphore(1))
    await asyncio.gather(*(tdc.warm_ticker_collection("AAPL") for _ in range(3)))
    assert warms["calls"] == ["AAPL"]
    # …and one that arrives later does not even wait for a slot.
    monkeypatch.setattr(tdc, "_WARM_SEMAPHORE", asyncio.Semaphore(0))
    await asyncio.wait_for(tdc.warm_ticker_collection("AAPL"), timeout=1)


# ── another user's report ────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("offset, served", [(-1, False), (0, True), (None, True)])
async def test_a_straddling_report_is_not_copied_to_another_user(monkeypatch, offset, served):
    import app.services.research_service as rs

    blob = {"symbol": "AAPL", "_grounding_free": True}
    if offset is not None:
        blob[COLLECTED_AT_KEY] = (
            current_close_cycle_start() + timedelta(minutes=offset)).isoformat()
    svc = object.__new__(rs.ResearchService)

    class _Read(_Db):
        not_ = property(lambda self: self)

        def execute(self):
            return NS(data=[{"ticker_report_data": blob,
                             "completed_at": datetime.now(timezone.utc).isoformat()}])

    svc.supabase = _Read()
    for name, answer in (("report_dcf_source_matches", True), ("report_schema_problem", None)):
        monkeypatch.setattr(rs, name, lambda _b, _a=answer: _a)
    got = await svc._lookup_shared_cache("AAPL", "warren_buffett")
    assert (got is not None) is served


# ── assemble_report carries it ───────────────────────────────────────────────

@pytest.mark.parametrize("at", [None, "2026-12-18T22:59:00+00:00"])
def test_the_report_carries_the_stamp_and_still_validates(at, _no_live_benchmark_lookup):
    out = _make_collected_data()
    out.meta = {**out.meta, **({"collected_at": at} if at is not None else {})}
    report = C.TickerReportDataCollector().assemble_report(out, stage_a_fallback())
    assert report.get(COLLECTED_AT_KEY) == at and (COLLECTED_AT_KEY in report) is (at is not None)
    wire = TickerReportResponse.model_validate(report).model_dump()
    assert COLLECTED_AT_KEY not in wire
