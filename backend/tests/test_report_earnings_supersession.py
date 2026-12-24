"""A paid report is never built from data a newer reported quarter has superseded (2026-12-24).

Every report cache layer and the persona-neutral collection went stale by the clock alone, at the
next weekday 18:00 ET close. On a release day a buyer paid 20 credits for a report built before the
release (the Financials tab already showed the new quarter), and a deep-door "Run Again" could hand
back the same pre-release copy. Now the PAID paths, and only they, check for positive evidence: the
earnings service reports a quarter at least 45 days past the newest one the stored data holds.

  * `ticker_data_cache.get_or_collect(..., paid=True)` — reached only through
    `TickerReportDataCollector.collect()`, both doors' paid runs — collects again;
  * `research_service._lookup_shared_cache` — the deep door's reuse — runs a fresh report.

Pinned here: the comparator's outliers, the shielded and bounded feed read, every outcome of the
re-collect (a failed or partial one never costs a paid run its report), the cooldown, and that the
free paths (`get_cached_report`, the direct door's free reads, chat, the PDF, the pre-warmer) never
reach any of it.
"""
from __future__ import annotations

import ast
import asyncio
import dataclasses
import gc
import logging
import math
import warnings
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import app.services.report_supersession as sup
import app.services.research_service as rs
import app.services.ticker_data_cache as tdc
import app.services.ticker_report_cache as trc
from app.schemas.earnings import EarningsQuarterSchema, EarningsResponse
from app.services.dcf_report_gate import current_dcf_source
from app.services.report_degradation import GROUNDING_FREE_KEY
from app.services.research_service import ResearchService

BACKEND = Path(__file__).resolve().parents[1]
APP = BACKEND / "app"
KEY = sup.NEWEST_REPORTED_KEY
Q2, Q3 = "2026-06-27", "2026-09-26"        # two consecutive quarter ends (91 days apart)


@pytest.fixture(autouse=True)
def _clean_state():
    tdc._INFLIGHT.clear()
    sup._REFRESH_ATTEMPTS.clear()
    yield
    tdc._INFLIGHT.clear()
    sup._REFRESH_ATTEMPTS.clear()


def _q(fiscal, actual=1.0, *, estimate=1.0, surprise=None) -> EarningsQuarterSchema:
    return EarningsQuarterSchema(quarter="Q", actual_value=actual, estimate_value=estimate,
                                 fiscal_date=fiscal, surprise_percent=surprise)


def _earnings(eps=(), revenue=(), degraded=()) -> EarningsResponse:
    return EarningsResponse(symbol="AAPL", eps_quarters=list(eps), revenue_quarters=list(revenue),
                            price_history=[], degraded=list(degraded))


# ── newest_reported_quarter: the outliers ─────────────────────────────────────

_TODAY = date(2026, 12, 24)


def _newest(earnings):
    return sup.newest_reported_quarter(earnings, today=_TODAY)


def test_the_newest_quarter_with_an_actual_wins_whatever_the_order():
    e = _earnings(eps=[_q("2026-03-28"), _q(Q3), _q(Q2), _q(Q3)])          # unsorted, duplicate
    assert _newest(e) == Q3


@pytest.mark.parametrize("earnings", [
    None, "not earnings", 7, {}, {"eps_quarters": None}, {"eps_quarters": "x"},
    _earnings(), _earnings(eps=[_q("2026-12-26", None)]),                  # an upcoming quarter only
])
def test_nothing_reported_is_none(earnings):
    assert _newest(earnings) is None


@pytest.mark.parametrize("actual", [None, math.nan, math.inf, -math.inf])
def test_a_row_without_a_finite_actual_is_skipped(actual):
    e = _earnings(eps=[_q(Q2), _q(Q3, actual)])
    assert _newest(e) == Q2


def test_dumped_rows_skip_bools_and_strings_as_actuals():
    dumped = {"eps_quarters": [
        {"fiscal_date": Q2, "actual_value": 1.5},
        {"fiscal_date": Q3, "actual_value": True},
        {"fiscal_date": "2026-12-26", "actual_value": "2.0"},
    ]}
    assert _newest(dumped) == Q2


@pytest.mark.parametrize("fiscal", [None, "", "2026-13-45", "2026-02-30", "20260926", "26-09-26",
                                    "Q3 '26", 20260926, ["2026-09-26"]])
def test_an_unreadable_period_end_is_skipped(fiscal):
    e = {"eps_quarters": [{"fiscal_date": Q2, "actual_value": 1.0},
                          {"fiscal_date": fiscal, "actual_value": 1.0}]}
    assert _newest(e) == Q2


def test_a_timestamped_period_end_reads_as_its_day():
    assert _newest({"eps_quarters": [{"fiscal_date": "2026-09-26T00:00:00Z",
                                      "actual_value": 1.0}]}) == Q3


def test_a_newer_quarter_only_in_revenue_still_counts():
    e = _earnings(eps=[_q(Q2)], revenue=[_q(Q2, 9.0e10), _q(Q3, 9.4e10)])
    assert _newest(e) == Q3


def test_a_screened_surprise_keeps_its_quarter():
    # `_screen_eps_digit_glitches` nulls the SURPRISE of a dropped-digit EPS and keeps the actual,
    # so the stored collection still holds that quarter (else every paid run would re-collect).
    e = _earnings(eps=[_q(Q2, 1.1, surprise=3.0), _q(Q3, 0.12, estimate=1.2, surprise=None)])
    assert _newest(e) == Q3


@pytest.mark.parametrize("actual", [0.0, -0.37, -2_500_000_000.0])
def test_a_loss_or_a_zero_is_a_reported_result(actual):
    assert _newest(_earnings(eps=[_q(Q3, actual)])) == Q3


def test_a_period_end_after_today_is_a_feed_glitch():
    e = _earnings(eps=[_q(Q3), _q("2026-12-26", 1.0)])                 # ends two days from now
    assert _newest(e) == Q3
    assert sup.newest_reported_quarter(_earnings(eps=[_q("2026-12-24")]), today=_TODAY) \
        == "2026-12-24"                                                  # today itself counts


def test_rows_that_are_not_rows_are_skipped():
    e = {"eps_quarters": [None, "row", 3, {"fiscal_date": Q3, "actual_value": 2.0}],
         "revenue_quarters": {"not": "a list"}}
    assert _newest(e) == Q3


def test_a_hostile_object_never_raises(caplog):
    class _Hostile:
        @property
        def eps_quarters(self):
            raise ZeroDivisionError("boom")

    with caplog.at_level(logging.WARNING, logger=sup.__name__):
        assert _newest(_Hostile()) is None
    assert "[report-supersession-unknown]" in caplog.text and "ZeroDivisionError" in caplog.text


def test_the_default_today_is_the_utc_date():
    future = (date.today() + timedelta(days=40)).isoformat()
    assert sup.newest_reported_quarter(_earnings(eps=[_q(Q2), _q(future)])) == Q2


# ── superseded_by ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("frozen, current, superseded", [
    (Q2, Q3, True),                                    # the next quarter (91 days)
    (Q2, "2026-08-11", True),                          # exactly 45 days
    (Q2, "2026-08-10", False),                         # 44 days: the same quarter, re-dated
    (Q2, Q2, False),
    ("2026-06-30", Q2, False),                         # same quarter, 52/53-week jitter
    (Q3, Q2, False),                                   # the feed dropped a row: never "newer"
    ("2025-12-27", "2026-03-28", True),                # across a year end
    ("2026-06-27T00:00:00Z", Q3, True),
    (None, Q3, False), (Q2, None, False), (None, None, False),
    ("Q2 '26", Q3, False), (Q2, "2026-13-01", False), (Q2, 20260926, False), ([], Q3, False),
])
def test_superseded_by(frozen, current, superseded):
    assert sup.superseded_by(frozen, current) is superseded


def test_the_gap_constant_sits_between_jitter_and_a_quarter():
    assert 10 < sup.MIN_NEWER_QUARTER_DAYS < 80


# ── the feed read: bounded, shielded, fail-open ───────────────────────────────

class _Service:
    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.calls = []

    async def get_earnings(self, ticker):
        self.calls.append(ticker)
        return await self.behaviour()


def _stub_service(monkeypatch, behaviour) -> _Service:
    svc = _Service(behaviour)
    # The probe imports from the SOURCE module at call time, so this is the binding to patch.
    monkeypatch.setattr("app.services.earnings_service.get_earnings_service", lambda: svc)
    return svc


async def _answer(resp):
    return resp


@pytest.mark.asyncio
async def test_the_probe_reads_the_newest_quarter_from_the_earnings_service(monkeypatch):
    svc = _stub_service(monkeypatch, lambda: _answer(_earnings(eps=[_q(Q2), _q(Q3)])))
    assert await sup.current_reported_quarter("AAPL", step="collection") == Q3
    assert svc.calls == ["AAPL"]
    assert not sup._PROBE_TASKS


@pytest.mark.asyncio
@pytest.mark.parametrize("degraded", [["earnings_feed"], ["income"], ["prices", "income"],
                                      ["estimates", "prices"]])
async def test_a_partial_build_is_unknown(monkeypatch, caplog, degraded):
    _stub_service(monkeypatch, lambda: _answer(_earnings(eps=[_q(Q3)], degraded=degraded)))
    with caplog.at_level(logging.WARNING, logger=sup.__name__):
        assert await sup.current_reported_quarter("AAPL", step="shared_reuse") is None
    assert ("[report-supersession-unknown] ticker=AAPL step=shared_reuse" in caplog.text
            and degraded[0] in caplog.text)


@pytest.mark.asyncio
async def test_a_build_missing_only_its_prices_still_reports_its_quarters(monkeypatch):
    """A failed price leg only empties the price lookup; the collector freezes such a build too."""
    _stub_service(monkeypatch, lambda: _answer(
        _earnings(eps=[_q(Q2), _q(Q3)], degraded=["prices"])))
    assert await sup.current_reported_quarter("AAPL", step="collection") == Q3


@pytest.mark.asyncio
@pytest.mark.parametrize("degraded", ["prices", {"prices": True}, 1])
async def test_a_degraded_field_that_is_not_a_list_is_unknown(monkeypatch, caplog, degraded):
    resp = SimpleNamespace(degraded=degraded, eps_quarters=[_q(Q3)], revenue_quarters=[])
    _stub_service(monkeypatch, lambda: _answer(resp))
    with caplog.at_level(logging.WARNING, logger=sup.__name__):
        assert await sup.current_reported_quarter("AAPL", step="collection") is None
    assert "is partial (?)" in caplog.text


def test_the_intact_reasons_are_the_ones_the_collector_freezes():
    from app.services.agents.ticker_report_data_collector import _FROZEN_FINANCIALS_IGNORABLE

    assert sup._QUARTERS_INTACT_DESPITE == _FROZEN_FINANCIALS_IGNORABLE["earnings"]


@pytest.mark.asyncio
async def test_a_failed_read_is_unknown(monkeypatch, caplog):
    async def _boom():
        raise ConnectionError("FMP 503")

    _stub_service(monkeypatch, _boom)
    with caplog.at_level(logging.WARNING, logger=sup.__name__):
        assert await sup.current_reported_quarter("AAPL", step="collection") is None
    assert "ConnectionError: FMP 503" in caplog.text and "ticker=AAPL step=collection" in caplog.text


@pytest.mark.asyncio
async def test_a_service_that_cannot_be_built_is_unknown(monkeypatch, caplog):
    def _no_service():
        raise RuntimeError("no FMP key")

    monkeypatch.setattr("app.services.earnings_service.get_earnings_service", _no_service)
    with caplog.at_level(logging.WARNING, logger=sup.__name__):
        assert await sup.current_reported_quarter("AAPL", step="collection") is None
    assert "RuntimeError: no FMP key" in caplog.text


@pytest.mark.asyncio
async def test_a_slow_read_times_out_and_is_never_cancelled(monkeypatch, caplog):
    """On a release day the probe can LEAD the earnings service's shared build: cancelling it at
    the timeout would fail the Financials tab and chat waiting on the same build."""
    release = asyncio.Event()

    async def _slow():
        await release.wait()
        return _earnings(eps=[_q(Q3)])

    _stub_service(monkeypatch, _slow)
    monkeypatch.setattr(sup, "PROBE_TIMEOUT_SECONDS", 0.05)
    with caplog.at_level(logging.WARNING, logger=sup.__name__):
        # Bounded here too: a probe that ignored its own timeout would hang, not fail.
        got = await asyncio.wait_for(
            sup.current_reported_quarter("AAPL", step="collection"), timeout=2)
    assert got is None and "did not answer within" in caplog.text
    (build,) = tuple(sup._PROBE_TASKS)
    assert not build.done()
    release.set()
    await asyncio.wait({build}, timeout=2)
    assert not build.cancelled() and build.result().eps_quarters[0].fiscal_date == Q3
    assert not sup._PROBE_TASKS


def _capture_loop_errors(loop):
    seen: list = []
    loop.set_exception_handler(lambda _l, ctx: seen.append(ctx))
    return seen


@pytest.mark.asyncio
async def test_a_read_that_fails_after_the_timeout_is_not_reported_as_never_retrieved(monkeypatch):
    release = asyncio.Event()

    async def _slow_then_boom():
        await release.wait()
        raise ConnectionError("late failure")

    _stub_service(monkeypatch, _slow_then_boom)
    monkeypatch.setattr(sup, "PROBE_TIMEOUT_SECONDS", 0.02)
    loop = asyncio.get_running_loop()
    seen = _capture_loop_errors(loop)
    try:
        assert await asyncio.wait_for(
            sup.current_reported_quarter("AAPL", step="collection"), timeout=2) is None
        build = next(iter(sup._PROBE_TASKS))
        release.set()
        await asyncio.wait({build}, timeout=2)
        del build
        await asyncio.sleep(0)
        gc.collect()
        assert not [c for c in seen if "never retrieved" in str(c.get("message", ""))]
    finally:
        loop.set_exception_handler(None)


@pytest.mark.asyncio
async def test_cancelling_the_run_cancels_the_probe_but_not_the_build(monkeypatch):
    release = asyncio.Event()

    async def _slow():
        await release.wait()
        return _earnings(eps=[_q(Q3)])

    _stub_service(monkeypatch, _slow)
    probe = asyncio.create_task(sup.current_reported_quarter("AAPL", step="collection"))
    await asyncio.sleep(0.02)
    probe.cancel()
    with pytest.raises(asyncio.CancelledError):
        await probe
    (build,) = tuple(sup._PROBE_TASKS)
    assert not build.done()
    release.set()
    await asyncio.wait({build}, timeout=2)
    assert not build.cancelled()


@pytest.mark.asyncio
async def test_a_build_cancelled_elsewhere_is_unknown_not_a_cancelled_run(monkeypatch, caplog):
    async def _parked():
        await asyncio.sleep(3600)

    _stub_service(monkeypatch, _parked)
    probe = asyncio.create_task(sup.current_reported_quarter("AAPL", step="collection"))
    await asyncio.sleep(0.02)
    next(iter(sup._PROBE_TASKS)).cancel()
    with caplog.at_level(logging.WARNING, logger=sup.__name__):
        assert await asyncio.wait_for(probe, timeout=2) is None
    assert "was cancelled" in caplog.text


# ── get_or_collect: the paid check ────────────────────────────────────────────

def _coll(newest=Q2, *, degraded=None, name="stored"):
    """What get_or_collect reads from a collection: `earnings` and `degraded_sections`."""
    eps = [_q("2026-03-28"), _q(newest)] if newest else []
    return SimpleNamespace(earnings=_earnings(eps=eps), degraded_sections=degraded, name=name)


class _Cache:
    """`get_cached_collection` / `store_collection` / the probe, for one ticker."""

    def __init__(self, monkeypatch, *rows, current=Q3):
        self.rows = list(rows)          # successive reads; the last one repeats
        self.reads = 0
        self.writes = []
        self.probes = []
        self.fetches = 0
        self.current = current
        self.store_ok = True            # False: the upsert failed (store_collection -> False)

        async def _get(ticker):
            row = self.rows[min(self.reads, len(self.rows) - 1)]
            self.reads += 1
            return row

        async def _store(ticker, out):
            self.writes.append(out)
            if self.store_ok:
                self.rows = [out]
                self.reads = 0
            return self.store_ok

        async def _probe(ticker, *, step):
            self.probes.append((ticker, step))
            return self.current

        monkeypatch.setattr(tdc, "get_cached_collection", _get)
        monkeypatch.setattr(tdc, "store_collection", _store)
        monkeypatch.setattr(sup, "current_reported_quarter", _probe)

    def fetch(self, out=None, *, error=None, gate=None):
        async def _fetch():
            self.fetches += 1
            if gate is not None:
                await gate.wait()
            if error is not None:
                raise error
            return out
        return _fetch


async def _until(cond, timeout=2.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not cond():
        assert asyncio.get_running_loop().time() < deadline, "condition never held"
        await asyncio.sleep(0.005)


@pytest.mark.asyncio
async def test_the_prewarm_and_every_unpaid_caller_never_reads_the_feed(monkeypatch):
    old = _coll(Q2)
    cache = _Cache(monkeypatch, old)
    assert await tdc.get_or_collect("AAPL", cache.fetch(_coll(Q3))) is old
    assert cache.probes == [] and cache.fetches == 0


@pytest.mark.asyncio
async def test_a_superseded_collection_is_collected_once_and_replaces_the_row(monkeypatch, caplog):
    old, new = _coll(Q2), _coll(Q3, name="new")
    cache = _Cache(monkeypatch, old)
    with caplog.at_level(logging.INFO, logger=tdc.__name__):
        got = await tdc.get_or_collect("aapl", cache.fetch(new), paid=True)
    assert got is new and cache.fetches == 1 and cache.writes == [new]
    assert cache.probes == [("AAPL", "collection")]
    assert ("[report-collection-superseded] ticker=AAPL" in caplog.text
            and Q2 in caplog.text and Q3 in caplog.text)
    # The next paid run reads the new row: nothing is collected again (no loop).
    assert await tdc.get_or_collect("AAPL", cache.fetch(_coll(Q3)), paid=True) is new
    assert cache.fetches == 1
    assert sup.refresh_in_cooldown("AAPL") and not sup.refresh_failed_recently("AAPL")
    assert "AAPL" not in tdc._INFLIGHT


@pytest.mark.asyncio
@pytest.mark.parametrize("current", [Q2, "2026-08-10", "2026-03-28", None, "Q3 '26"])
async def test_without_positive_evidence_the_stored_collection_is_used(monkeypatch, current):
    old = _coll(Q2)
    cache = _Cache(monkeypatch, old, current=current)
    assert await tdc.get_or_collect("AAPL", cache.fetch(_coll(Q3)), paid=True) is old
    assert cache.fetches == 0 and cache.writes == [] and len(cache.probes) == 1
    assert not sup.refresh_in_cooldown("AAPL")


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [
    SimpleNamespace(earnings=None, degraded_sections=None),
    SimpleNamespace(degraded_sections=None),
    SimpleNamespace(earnings=_earnings(eps=[_q(Q3, None)]), degraded_sections=None),
])
async def test_a_collection_with_no_reported_quarter_is_never_checked(monkeypatch, stored):
    cache = _Cache(monkeypatch, stored)
    assert await tdc.get_or_collect("AAPL", cache.fetch(_coll(Q3)), paid=True) is stored
    assert cache.probes == [] and cache.fetches == 0


@pytest.mark.asyncio
async def test_a_failed_recollect_keeps_the_stored_collection_for_every_paid_run(monkeypatch, caplog):
    old = _coll(Q2)
    cache = _Cache(monkeypatch, old)
    gate = asyncio.Event()
    fetch = cache.fetch(error=RuntimeError("FMP 503"), gate=gate)
    with caplog.at_level(logging.WARNING, logger=tdc.__name__):
        leader = asyncio.create_task(tdc.get_or_collect("AAPL", fetch, paid=True))
        await _until(lambda: "AAPL" in tdc._INFLIGHT)
        joiner = asyncio.create_task(tdc.get_or_collect("AAPL", fetch, paid=True))
        await _until(lambda: len(cache.probes) == 2)
        await asyncio.sleep(0.01)
        gate.set()
        got = await asyncio.gather(leader, joiner)
    assert got == [old, old] and cache.fetches == 1 and cache.writes == []
    failed = [r for r in caplog.records if "the new collection failed" in r.getMessage()]
    assert failed and "RuntimeError: FMP 503" in failed[0].getMessage() and failed[0].exc_info
    assert sup.refresh_failed_recently("AAPL") and "AAPL" not in tdc._INFLIGHT


@pytest.mark.asyncio
async def test_a_partial_recollect_is_not_stored_and_not_served(monkeypatch, caplog):
    old = _coll(Q2)
    partial = _coll(Q3, degraded=["growth_chart:quarterly_income"], name="partial")
    cache = _Cache(monkeypatch, old)
    gate = asyncio.Event()
    fetch = cache.fetch(partial, gate=gate)
    with caplog.at_level(logging.WARNING, logger=tdc.__name__):
        leader = asyncio.create_task(tdc.get_or_collect("AAPL", fetch, paid=True))
        await _until(lambda: "AAPL" in tdc._INFLIGHT)
        joiner = asyncio.create_task(tdc.get_or_collect("AAPL", fetch, paid=True))
        await _until(lambda: len(cache.probes) == 2)
        await asyncio.sleep(0.01)
        gate.set()
        got = await asyncio.gather(leader, joiner)
    assert got == [old, old] and cache.writes == [] and cache.fetches == 1
    assert "lost ['growth_chart:quarterly_income']" in caplog.text
    assert sup.refresh_failed_recently("AAPL")


@pytest.mark.asyncio
async def test_a_recollect_whose_row_was_not_written_counts_as_a_failed_refresh(monkeypatch, caplog):
    """The new collection is complete but its upsert failed: this run (and its joiners) use it,
    and the deep door's reuse treats the ticker as not refreshed — a fresh deep-door run would be
    built from the old row again, so it reuses instead of re-running the pipeline."""
    old, new = _coll(Q2), _coll(Q3, name="new")
    cache = _Cache(monkeypatch, old)
    cache.store_ok = False
    with caplog.at_level(logging.WARNING, logger=tdc.__name__):
        got = await tdc.get_or_collect("AAPL", cache.fetch(new), paid=True)
    assert got is new and cache.writes == [new]
    assert "[report-collection-superseded] ticker=AAPL: the new collection could not be stored" \
        in caplog.text
    assert sup.refresh_failed_recently("AAPL")
    # The row still holds the old collection; the next paid run waits out the cooldown on it.
    assert await tdc.get_or_collect("AAPL", cache.fetch(_coll(Q3)), paid=True) is old
    assert cache.fetches == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["raises", "partial"])
async def test_a_run_whose_own_read_missed_gets_the_real_outcome(monkeypatch, outcome):
    """A run that joins a superseding re-collect after its OWN read missed (the row went stale at
    18:00 ET meanwhile) is never handed the collection the leader read: it gets what a joiner of
    any collection gets — the failure, or the partial collection."""
    old = _coll(Q2)
    partial = _coll(Q3, degraded=["earnings"], name="partial")
    cache = _Cache(monkeypatch, old, None)          # the leader reads the row, the joiner misses
    gate = asyncio.Event()
    fetch = (cache.fetch(error=RuntimeError("FMP 503"), gate=gate) if outcome == "raises"
             else cache.fetch(partial, gate=gate))
    leader = asyncio.create_task(tdc.get_or_collect("AAPL", fetch, paid=True))
    await _until(lambda: "AAPL" in tdc._INFLIGHT)
    joiner = asyncio.create_task(tdc.get_or_collect("AAPL", fetch, paid=True))
    await _until(lambda: cache.reads == 2)
    await asyncio.sleep(0.01)
    gate.set()
    assert await leader is old
    if outcome == "raises":
        with pytest.raises(RuntimeError, match="FMP 503"):
            await joiner
    else:
        assert await joiner is partial
    assert cache.fetches == 1 and cache.writes == [] and len(cache.probes) == 1
    assert sup.refresh_failed_recently("AAPL")


@pytest.mark.asyncio
async def test_concurrent_paid_runs_share_one_recollect(monkeypatch):
    old, new = _coll(Q2), _coll(Q3, name="new")
    cache = _Cache(monkeypatch, old)
    gate = asyncio.Event()
    fetch = cache.fetch(new, gate=gate)
    runs = [asyncio.create_task(tdc.get_or_collect("AAPL", fetch, paid=True)) for _ in range(4)]
    await _until(lambda: len(cache.probes) == 4)
    await asyncio.sleep(0.01)
    gate.set()
    assert await asyncio.gather(*runs) == [new] * 4
    assert cache.fetches == 1 and cache.writes == [new]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["raises", "partial", "complete"])
async def test_joining_a_collection_another_caller_leads(monkeypatch, outcome):
    """A superseded paid run that finds a collection already running joins it, whoever leads it;
    a failed or partial one leaves it with its stored complete collection."""
    old, new = _coll(Q2), _coll(Q3, name="new")
    cache = _Cache(monkeypatch, old)
    fut = asyncio.get_running_loop().create_future()
    tdc._INFLIGHT["AAPL"] = fut
    run = asyncio.create_task(tdc.get_or_collect("AAPL", cache.fetch(_coll(Q3)), paid=True))
    await _until(lambda: cache.probes)
    await asyncio.sleep(0.01)
    if outcome == "raises":
        fut.set_exception(RuntimeError("ticker collection was cancelled"))
    elif outcome == "partial":
        fut.set_result(_coll(Q3, degraded=["earnings"]))
    else:
        fut.set_result(new)
    got = await run
    assert got is (new if outcome == "complete" else old)
    assert cache.fetches == 0


@pytest.mark.asyncio
async def test_the_cooldown_stops_a_second_recollect_and_rereads_the_row(monkeypatch, caplog):
    old, row_now = _coll(Q2), _coll(Q2, name="row now")
    cache = _Cache(monkeypatch, old, row_now)
    sup.note_refresh_attempt("AAPL", refreshed=False)
    with caplog.at_level(logging.WARNING, logger=tdc.__name__):
        got = await tdc.get_or_collect("AAPL", cache.fetch(_coll(Q3)), paid=True)
    assert got is row_now and cache.fetches == 0 and cache.reads == 2
    assert "less than 30 min ago" in caplog.text


@pytest.mark.asyncio
async def test_a_reread_that_finds_nothing_keeps_the_first_read(monkeypatch):
    old = _coll(Q2)
    cache = _Cache(monkeypatch, old, None)
    sup.note_refresh_attempt("AAPL", refreshed=True)
    assert await tdc.get_or_collect("AAPL", cache.fetch(_coll(Q3)), paid=True) is old
    assert cache.fetches == 0


@pytest.mark.asyncio
async def test_the_cooldown_ends(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(sup, "_clock", lambda: clock[0])
    old, new = _coll(Q2), _coll(Q3, name="new")
    cache = _Cache(monkeypatch, old)
    sup.note_refresh_attempt("AAPL", refreshed=False)
    clock[0] += sup.REFRESH_COOLDOWN_SECONDS - 1
    assert await tdc.get_or_collect("AAPL", cache.fetch(new), paid=True) is old
    clock[0] += 2
    assert await tdc.get_or_collect("AAPL", cache.fetch(new), paid=True) is new
    assert cache.fetches == 1


@pytest.mark.asyncio
async def test_a_running_collection_is_joined_before_the_cooldown_is_read(monkeypatch):
    old, new = _coll(Q2), _coll(Q3, name="new")
    cache = _Cache(monkeypatch, old)
    sup.note_refresh_attempt("AAPL", refreshed=False)
    fut = asyncio.get_running_loop().create_future()
    tdc._INFLIGHT["AAPL"] = fut
    run = asyncio.create_task(tdc.get_or_collect("AAPL", cache.fetch(_coll(Q3)), paid=True))
    await _until(lambda: cache.probes)
    await asyncio.sleep(0.01)
    fut.set_result(new)
    assert await run is new


@pytest.mark.asyncio
async def test_a_cancelled_recollect_hands_joiners_the_stored_one_and_starts_no_cooldown(monkeypatch):
    old = _coll(Q2)
    cache = _Cache(monkeypatch, old)
    gate = asyncio.Event()
    fetch = cache.fetch(_coll(Q3), gate=gate)
    leader = asyncio.create_task(tdc.get_or_collect("AAPL", fetch, paid=True))
    await _until(lambda: "AAPL" in tdc._INFLIGHT)
    joiner = asyncio.create_task(tdc.get_or_collect("AAPL", fetch, paid=True))
    await _until(lambda: len(cache.probes) == 2)
    await asyncio.sleep(0.01)
    leader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await leader
    assert await asyncio.wait_for(joiner, timeout=2) is old
    assert not sup.refresh_in_cooldown("AAPL") and "AAPL" not in tdc._INFLIGHT


@pytest.mark.asyncio
async def test_a_plain_miss_is_unchanged(monkeypatch):
    """No stored collection: the old leader path, failures re-raised, nothing probed."""
    cache = _Cache(monkeypatch, None)
    with pytest.raises(RuntimeError, match="FMP 503"):
        await tdc.get_or_collect("AAPL", cache.fetch(error=RuntimeError("FMP 503")), paid=True)
    new = _coll(Q3)
    assert await tdc.get_or_collect("AAPL", cache.fetch(new), paid=True) is new
    assert cache.probes == [] and cache.writes == [new] and not sup.refresh_in_cooldown("AAPL")


def test_expired_cooldowns_are_dropped(monkeypatch):
    clock = [50.0]
    monkeypatch.setattr(sup, "_clock", lambda: clock[0])
    sup.note_refresh_attempt("OLD", refreshed=False)
    clock[0] += sup.REFRESH_COOLDOWN_SECONDS
    sup.note_refresh_attempt("NEW", refreshed=True)
    assert set(sup._REFRESH_ATTEMPTS) == {"NEW"}
    assert not sup.refresh_in_cooldown("OLD") and not sup.refresh_failed_recently("OLD")


def test_a_failed_refresh_stops_counting_when_the_cooldown_ends(monkeypatch):
    """The deep door reuses only while the failed attempt is recent; the entry itself stays
    until the next attempt drops it, so the clock alone has to end it."""
    clock = [5000.0]
    monkeypatch.setattr(sup, "_clock", lambda: clock[0])
    sup.note_refresh_attempt("AAPL", refreshed=False)
    clock[0] += sup.REFRESH_COOLDOWN_SECONDS - 1
    assert sup.refresh_failed_recently("AAPL") and sup.refresh_in_cooldown("AAPL")
    clock[0] += 2
    assert not sup.refresh_failed_recently("AAPL") and not sup.refresh_in_cooldown("AAPL")
    assert "AAPL" in sup._REFRESH_ATTEMPTS


@pytest.mark.asyncio
async def test_collect_asks_for_the_paid_check(monkeypatch):
    from app.services.agents.ticker_report_data_collector import (
        CollectedTickerData, TickerReportDataCollector,
    )

    base = CollectedTickerData(ticker="AAPL", persona_key="warren_buffett",
                               profile={"symbol": "AAPL"}, computed={"roe": 0.5}, meta={})
    seen = []

    async def _fake(ticker, fetch_fresh, **kwargs):
        seen.append(kwargs)
        return base

    monkeypatch.setattr(tdc, "get_or_collect", _fake)
    coll = TickerReportDataCollector.__new__(TickerReportDataCollector)
    await coll.collect("AAPL", "cathie_wood")
    assert seen == [{"paid": True}]


@pytest.mark.asyncio
async def test_the_prewarmer_never_reads_the_feed(monkeypatch):
    old = _coll(Q2)
    cache = _Cache(monkeypatch, old)

    async def _stale(_t):
        return False

    monkeypatch.setattr(tdc, "is_cached_collection_fresh", _stale)
    monkeypatch.setattr("app.integrations.fmp.get_fmp_client", lambda: object())
    await tdc.warm_ticker_collection("AAPL")
    assert cache.probes == [] and cache.fetches == 0


# ── the collection round trip: a row stored before the deploy is checked ─────

from test_ticker_report_schema_parity import (  # noqa: E402,F401
    _make_collected_data,
    _no_live_benchmark_lookup,
)


def test_a_stored_and_reread_collection_keeps_its_newest_quarter():
    from app.services.agents.ticker_report_data_collector import CollectedTickerData

    out = _make_collected_data()
    out.earnings = _earnings(eps=[_q(Q2), _q(Q3)], revenue=[_q(Q3, 9.0e10)])
    raw = tdc._serialize(out)
    assert raw is not None and "newest_reported_quarter" not in str(raw.keys())
    back = tdc._deserialize(raw, {f.name for f in dataclasses.fields(CollectedTickerData)})
    assert back is not None and sup.newest_reported_quarter(back.earnings) == Q3


# ── assemble_report's stamp ───────────────────────────────────────────────────

def _assembled(earnings):
    from app.services.agents.narrative_prompts import stage_a_fallback
    from app.services.agents.ticker_report_data_collector import TickerReportDataCollector

    out = _make_collected_data()
    out.grounding_free = True
    out.earnings = earnings
    return TickerReportDataCollector().assemble_report(out, stage_a_fallback())


def test_the_report_carries_its_collections_newest_quarter():
    report = _assembled(_earnings(eps=[_q(Q2), _q(Q3), _q("2026-12-26", None)]))
    assert report[KEY] == Q3


@pytest.mark.parametrize("earnings", [None, _earnings(), _earnings(eps=[_q(Q3, None)])])
def test_no_reported_quarter_no_stamp(earnings):
    assert KEY not in _assembled(earnings)


def test_the_stamp_never_reaches_the_response_model():
    from app.schemas.ticker_report import TickerReportResponse

    report = _assembled(_earnings(eps=[_q(Q3)]))
    assert KEY in report
    assert KEY not in TickerReportResponse.model_validate(report).model_dump()


@pytest.mark.asyncio
async def test_the_free_report_cache_stores_the_stamp_with_the_report(monkeypatch):
    """The direct door's writer stores the raw dict, so the first paid run after a release also
    refreshes that persona's free copy, stamp included."""
    report = _assembled(_earnings(eps=[_q(Q3)]))
    db = MagicMock()
    db.table.return_value = db
    db.upsert.return_value = db
    monkeypatch.setattr(trc, "get_supabase", lambda: db)
    monkeypatch.setattr(trc, "report_schema_problem", lambda _r: None)
    await trc.upsert_cached_report("AAPL", "warren_buffett", report)
    row = db.upsert.call_args.args[0]
    assert row["ticker_report_data"][KEY] == Q3


@pytest.mark.asyncio
async def test_the_stamp_never_reaches_report_chat(monkeypatch):
    from test_report_pdf_chat_delivery_2026_12_20 import _chat_block, _small_report

    block = await _chat_block(monkeypatch, _small_report(**{KEY: "2026-09-26"}))
    assert KEY not in block and "2026-09-26" not in block


# ── the deep door's paid reuse ────────────────────────────────────────────────

def _chain(rows):
    q = MagicMock()
    for m in ("table", "select", "eq", "gte", "not_", "is_", "order", "limit"):
        getattr(q, m).return_value = q
    q.not_ = q
    q.execute.return_value = MagicMock(data=rows)
    return q


def _blob(stamp=Q2, **extra) -> dict:
    blob = {"symbol": "AAPL", "quality_score": 70.0, GROUNDING_FREE_KEY: True,
            "wall_street_consensus": {"dcf_source": current_dcf_source()}, **extra}
    if stamp is not None:
        blob[KEY] = stamp
    return blob


@pytest.fixture
def lookup(monkeypatch):
    """`_lookup_shared_cache` over one stored row, with the feed read stubbed."""
    monkeypatch.setattr(rs, "report_schema_problem", lambda report: None)
    state = SimpleNamespace(current=Q3, probes=[])

    async def _probe(ticker, *, step):
        state.probes.append((ticker, step))
        return state.current

    monkeypatch.setattr(sup, "current_reported_quarter", _probe)

    async def _run(blob):
        svc = object.__new__(ResearchService)
        svc.supabase = _chain([{"ticker_report_data": blob, "completed_at": "2026-12-24T15:00:00Z"}])
        return await svc._lookup_shared_cache("aapl", "warren_buffett")

    state.run = _run
    return state


@pytest.mark.asyncio
async def test_a_superseded_shared_report_is_a_miss_at_the_same_price(lookup, caplog):
    with caplog.at_level(logging.INFO, logger=rs.__name__):
        assert await lookup.run(_blob(Q2)) is None
    assert lookup.probes == [("AAPL", "shared_reuse")]
    assert ("[report-reuse-superseded] AAPL/warren_buffett" in caplog.text
            and "same charge" in caplog.text)


@pytest.mark.asyncio
@pytest.mark.parametrize("current", [Q2, "2026-08-10", "2026-03-28", None])
async def test_a_shared_report_with_no_newer_quarter_is_reused(lookup, current):
    lookup.current = current
    blob = _blob(Q2)
    assert await lookup.run(blob) == blob


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp", [None, "", "Q2 '26", 20260627, ["2026-06-27"], {"d": 1}])
async def test_a_report_without_a_readable_stamp_is_reused_without_a_read(lookup, stamp):
    blob = _blob(None)
    if stamp is not None:
        blob[KEY] = stamp
    assert await lookup.run(blob) == blob
    assert lookup.probes == []


@pytest.mark.asyncio
async def test_reuse_while_a_new_collection_just_failed(lookup, caplog):
    """A fresh run would be built from the same stored collection (its re-collect failed and is
    cooling down): reuse instead of a full pipeline for the same report."""
    sup.note_refresh_attempt("AAPL", refreshed=False)
    blob = _blob(Q2)
    with caplog.at_level(logging.WARNING, logger=rs.__name__):
        assert await lookup.run(blob) == blob
    assert "failed less than 30 min ago" in caplog.text


@pytest.mark.asyncio
async def test_a_successful_new_collection_does_not_keep_the_old_report(lookup):
    sup.note_refresh_attempt("AAPL", refreshed=True)
    assert await lookup.run(_blob(Q2)) is None


@pytest.mark.asyncio
async def test_the_earlier_gates_still_run_first(lookup):
    # A degraded shell is refused by the existing gate before any feed read.
    assert await lookup.run(_blob(Q2, _degraded="stage_a_fallback")) is None
    assert lookup.probes == []


# ── the free paths keep their copy ────────────────────────────────────────────

def test_the_free_report_cache_still_serves_a_superseded_report(monkeypatch):
    blob = _blob(Q2)
    seen = []

    async def _probe(ticker, *, step):
        seen.append(step)
        return Q3

    monkeypatch.setattr(sup, "current_reported_quarter", _probe)
    monkeypatch.setattr(trc, "get_supabase",
                        lambda: _chain([{"ticker_report_data": blob, "cached_at": "2026-12-24T15:00:00Z"}]))
    monkeypatch.setattr(trc, "is_cache_fresh", lambda *_a, **_k: True)
    assert asyncio.run(trc.get_cached_report("AAPL", "warren_buffett")) == blob
    assert seen == []


def _parse(path: Path) -> ast.AST:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)       # other files' escape sequences
        warnings.simplefilter("ignore", DeprecationWarning)
        return ast.parse(path.read_text())


def _calls_to(name: str):
    """(path relative to app/, enclosing function) of every call of `name` under app/."""
    found = set()
    for path in APP.rglob("*.py"):
        tree = _parse(path)
        parents = {ch: node for node in ast.walk(tree) for ch in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if called != name:
                continue
            cur, enclosing = node, None
            while cur in parents:
                cur = parents[cur]
                if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    enclosing = cur.name
                    break
            found.add((str(path.relative_to(APP)), enclosing))
    return found


def test_only_the_two_paid_checks_read_the_feed():
    assert _calls_to("current_reported_quarter") == {
        ("services/ticker_data_cache.py", "_collection_for_paid_run"),
        ("services/research_service.py", "_lookup_shared_cache"),
    }


def test_only_collect_asks_for_the_paid_check():
    """Every call of get_or_collect: only the paid doors' collect() passes paid=True; the
    pre-warmer passes nothing."""
    found = set()
    for path in APP.rglob("*.py"):
        tree = _parse(path)
        parents = {ch: node for node in ast.walk(tree) for ch in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if called != "get_or_collect":
                continue
            cur = node
            while cur in parents and not isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                cur = parents[cur]
            paid = [k.value for k in node.keywords if k.arg == "paid"]
            value = (paid[0].value if paid and isinstance(paid[0], ast.Constant) else
                     ("<expr>" if paid else None))
            found.add((str(path.relative_to(APP)), getattr(cur, "name", None), value))
    assert found == {
        ("services/agents/ticker_report_data_collector.py", "collect", True),
        ("services/ticker_data_cache.py", "warm_ticker_collection", None),
    }


def _names_in(tree) -> set:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            out.add(node.id)
        elif isinstance(node, ast.Attribute):
            out.add(node.attr)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            out.update(a.name.split(".")[-1] for a in node.names)
            if isinstance(node, ast.ImportFrom) and node.module:
                out.add(node.module.split(".")[-1])
    return out


_SUPERSESSION_NAMES = {"report_supersession", "current_reported_quarter", "superseded_by",
                       "refresh_failed_recently", "refresh_in_cooldown", "note_refresh_attempt"}


@pytest.mark.parametrize("rel", [
    "services/ticker_report_cache.py",            # get_cached_report: the free report cache
    "api/v1/endpoints/ticker_report.py",          # _free_report, the legacy cache, GET /cached
    "services/chat_context_resolver.py",          # report chat
    "services/pdf_report_service.py",             # the PDF
    "services/ticker_report_service.py",          # the direct door reaches it only via collect()
])
def test_the_free_paths_never_reach_the_check(rel):
    names = _names_in(ast.parse((APP / rel).read_text()))
    assert not names & _SUPERSESSION_NAMES, rel


@pytest.mark.parametrize("fn", ["get_cached_collection", "is_cached_collection_fresh",
                                "warm_ticker_collection", "store_collection"])
def test_the_collection_cache_checks_only_on_the_paid_path(fn):
    src = (APP / "services/ticker_data_cache.py").read_text()
    node = next(n for n in ast.walk(ast.parse(src))
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == fn)
    names = _names_in(node)
    assert not names & _SUPERSESSION_NAMES, fn
    assert "_collection_for_paid_run" not in names, fn


def test_the_reuse_reads_the_feed_in_the_coroutine_not_in_its_thread():
    src = (APP / "services/research_service.py").read_text()
    lookup = next(n for n in ast.walk(ast.parse(src))
                  if isinstance(n, ast.AsyncFunctionDef) and n.name == "_lookup_shared_cache")
    query = next(n for n in ast.walk(lookup) if isinstance(n, ast.FunctionDef) and n.name == "_query")
    assert "current_reported_quarter" in _names_in(lookup)
    assert not _names_in(query) & _SUPERSESSION_NAMES


def test_the_dead_six_hour_window_is_gone():
    assert not hasattr(rs, "SHARED_CACHE_TTL_HOURS")
    assert "SHARED_CACHE_TTL_HOURS" not in (APP / "services/research_service.py").read_text()
