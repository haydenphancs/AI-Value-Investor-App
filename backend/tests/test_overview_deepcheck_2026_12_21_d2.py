"""Overview deep check 2026-12-21, decision D2: the Growth snapshot's 24h row drops on the
report day of the GrowthService build it copied.

The Overview Growth card (and the report's snap_growth, chat and the portfolio peek) copies
GrowthService's newest annual point into a 24h `snapshot_cache` row. That row checked only
its age, so on report day `growth_cache` dropped (`next_earnings_date`) and the Financials
chart showed the new fiscal year while the card kept last year's YoY and FY label for up to
a day. Now (research option A, zero added FMP calls and zero added Supabase reads):

* GrowthService notes the stamp of every value it puts in Tier 1 (a build's
  `next_earnings`, a Tier-2 row's `next_earnings_date`) and exposes `next_earnings_for`;
* the snapshot stores that stamp in its row (v9) and treats a missing or passed stamp as a
  miss; a build whose stamp is unknown is SERVED clean but never written.

Hermetic: a counting fake FMP, a fake benchmark lookup and a fake Supabase that counts reads.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from typing import Any, Dict, List, Optional, Tuple

import pytest

from app.schemas.growth import GrowthDataPointSchema, GrowthResponse
from app.schemas.stock_overview import SnapshotItemResponse
from app.services import _earnings_common, health_check_service
from app.services import growth_service as gmod
from app.services import growth_snapshot_service as gs
from app.services._earnings_common import CALENDAR_UNKNOWN
from tests._pinned_clock import pin_clock

#: ONE fixed "now" for every date below AND for the code under test. `_day(1)` in a parametrize
#: list is computed at COLLECTION: from the real clock it became "today" when a long run crossed
#: 00:00 UTC before this test ran (2026-12-23), and the row stamped "tomorrow" read as passed.
_NOW_UTC = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch):
    pin_clock(monkeypatch, _NOW_UTC, gs, gmod, health_check_service, _earnings_common)


def _day(offset: int) -> str:
    return (_NOW_UTC + timedelta(days=offset)).strftime("%Y-%m-%d")


_FAR = _day(60)


# ── fakes ─────────────────────────────────────────────────────────────────────


class _DB:
    """Fake Supabase: rows per table, every SELECT and UPSERT recorded by table name."""

    def __init__(self, rows: Optional[Dict[str, List[Dict[str, Any]]]] = None,
                 raise_on: Tuple[str, ...] = ()):
        self.rows = rows or {}
        self.raise_on = set(raise_on)
        self.selects: List[str] = []
        self.upserts: List[Tuple[str, Dict[str, Any]]] = []

    def table(self, name: str) -> "_Query":
        return _Query(self, name)

    def upserted(self, table: str) -> List[Dict[str, Any]]:
        return [payload for name, payload in self.upserts if name == table]


class _Query:
    def __init__(self, db: _DB, name: str):
        self.db, self.name, self.payload = db, name, None

    def select(self, *_a, **_k):
        self.db.selects.append(self.name)
        return self

    def eq(self, *_a, **_k):
        return self

    def limit(self, *_a, **_k):
        return self

    def upsert(self, payload, **_k):
        self.payload = payload
        return self

    def execute(self):
        if self.name in self.db.raise_on:
            raise ConnectionError(f"{self.name} read failed")
        if self.payload is not None:
            self.db.upserts.append((self.name, self.payload))
            return NS(data=[self.payload])
        return NS(data=list(self.db.rows.get(self.name, [])))


def _a(date: str, fy: str, revenue: float) -> Dict[str, Any]:
    return {"date": date, "period": "FY", "fiscalYear": fy, "revenue": revenue,
            "epsDiluted": revenue / 100, "netIncome": revenue / 10,
            "operatingIncome": revenue / 5}


_ANNUAL = [_a("2023-12-31", "2023", 100.0), _a("2024-12-31", "2024", 110.0),
           _a("2025-12-31", "2025", 121.0)]


class _CountingFMP:
    """Every FMP call is recorded by method name; an unexpected method is recorded too and
    fails the build, so a new upstream call cannot hide."""

    def __init__(self):
        self.calls: List[str] = []

    async def get_company_profile(self, ticker):
        self.calls.append("get_company_profile")
        return {"symbol": ticker, "sector": "Technology", "industry": "Semiconductors"}

    async def get_income_statement(self, ticker, period="annual", limit=5):
        self.calls.append(f"get_income_statement:{period}")
        return list(_ANNUAL) if period == "annual" else []

    async def get_cash_flow_statement(self, ticker, period="annual", limit=5):
        self.calls.append(f"get_cash_flow_statement:{period}")
        if period != "annual":
            return []
        return [{"date": r["date"], "period": "FY", "fiscalYear": r["fiscalYear"],
                 "freeCashFlow": r["revenue"] / 4, "operatingCashFlow": r["revenue"] / 3,
                 "capitalExpenditure": -r["revenue"] / 12} for r in _ANNUAL]

    def __getattr__(self, name):
        async def _unexpected(*_a, **_k):
            self.calls.append(name)
            raise AssertionError(f"unexpected FMP call {name}")
        return _unexpected


class _EmptyLookup:
    def get_benchmark_series(self, industry, sector, metrics, period_type):
        return {m: {} for m in metrics}

    get_benchmarks = get_benchmark_series


def _pt(period: str, yoy: Optional[float]) -> GrowthDataPointSchema:
    return GrowthDataPointSchema(period=period, value=10.0, yoy_change_percent=yoy,
                                 sector_average_yoy=None)


def _growth(period: str = "2024", yoy: Optional[float] = 12.0) -> GrowthResponse:
    pts = [_pt(period, yoy)]
    return GrowthResponse(symbol="TEST", eps_annual=pts, eps_quarterly=[], revenue_annual=pts,
                          revenue_quarterly=[], operating_profit_annual=pts,
                          free_cash_flow_annual=pts)


def _growth_row(stamp: Any, response: Optional[GrowthResponse] = None) -> Dict[str, Any]:
    body = (response or _growth()).model_dump()
    return {"response_json": {**body, "payload_version": gmod._GROWTH_PAYLOAD_VERSION},
            "cached_at": _NOW_UTC.isoformat(), "next_earnings_date": stamp}


def _snapshot_row(body: Dict[str, Any]) -> Dict[str, Any]:
    return {"response_json": body, "cached_at": _NOW_UTC.isoformat()}


@pytest.fixture
def fresh(monkeypatch):
    """Empty module-level tiers and memos on both services, restored afterwards."""
    for name in ("_cache", "_inflight", "_degraded_by_key", "_stamp_by_key", "_tier2_stamps"):
        monkeypatch.setattr(gmod, name, {})
    for name in ("_cache", "_inflight", "_degraded_by_key", "_build_stamp_by_key"):
        monkeypatch.setattr(gs, name, {})
    monkeypatch.setattr(gmod, "get_sector_benchmark_lookup", lambda: _EmptyLookup())


def _wire(monkeypatch, db: _DB, fmp: Optional[_CountingFMP] = None):
    """The REAL GrowthService and GrowthSnapshotService on one fake database."""
    growth_svc = gmod.GrowthService.__new__(gmod.GrowthService)
    growth_svc.fmp = fmp or _CountingFMP()
    growth_svc.supabase = db
    # Function-local import inside `_compute_with_status`: patch the SOURCE module.
    monkeypatch.setattr(gmod, "get_growth_service", lambda: growth_svc)
    snap_svc = gs.GrowthSnapshotService.__new__(gs.GrowthSnapshotService)
    snap_svc.supabase = db
    return growth_svc, snap_svc


async def _settle(db: _DB, table: str, n: int = 1) -> List[Dict[str, Any]]:
    """The fire-and-forget upserts run in the executor: wait for ``n`` (bounded)."""
    for _ in range(100):
        if len(db.upserted(table)) >= n:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.02)   # anything else in flight lands before the caller asserts
    return db.upserted(table)


class _StubGrowth:
    """A GrowthService double. ``stamp`` is what `next_earnings_for` answers (an Exception
    is raised); ``with_stamp=False`` has no `next_earnings_for` at all (an older double)."""

    def __init__(self, response: GrowthResponse, stamp: Any = None, with_stamp: bool = True):
        self.response, self.stamp = response, stamp
        if with_stamp:
            self.next_earnings_for = self._next_earnings_for

    async def get_growth_with_status(self, ticker):
        return self.response, []

    def _next_earnings_for(self, ticker, *, served=None):
        assert served is self.response, "the snapshot names the build it copied"
        if isinstance(self.stamp, BaseException):
            raise self.stamp
        return self.stamp


def _snap_with(monkeypatch, growth_double) -> Tuple[_DB, gs.GrowthSnapshotService]:
    monkeypatch.setattr(gmod, "get_growth_service", lambda: growth_double)
    db = _DB()
    svc = gs.GrowthSnapshotService.__new__(gs.GrowthSnapshotService)
    svc.supabase = db
    return db, svc


# ── 1. the snapshot row: version, stamp, report day ───────────────────────────


def test_the_payload_version_is_9():
    assert gs._SNAPSHOT_PAYLOAD_VERSION == 9


_BODY = SnapshotItemResponse(category="Growth", rating=4, metrics=[],
                             computed_at="2026-12-20T10:00:00Z").model_dump()


@pytest.mark.parametrize("stamp, served", [
    (_FAR, True), (None, True), ("", True), (_day(1), True),
    (_day(0), False), (_day(-1), False), (_day(0) + "T21:00:00", False),
    ("soon", False), (20261221, False), (..., False),
])
def test_the_row_drops_on_report_day_and_without_a_stamp(stamp, served):
    """Mutation: dropping the reader's `earnings_stamp_passed` check serves the rows stamped
    today / yesterday; dropping the missing-stamp check serves the `...` (no key) row."""
    body = {**_BODY, gs._VERSION_KEY: gs._SNAPSHOT_PAYLOAD_VERSION, gs._NEXT_EARNINGS_KEY: stamp}
    body = {k: v for k, v in body.items() if v is not ...}
    svc = gs.GrowthSnapshotService.__new__(gs.GrowthSnapshotService)
    svc.supabase = _DB({"snapshot_cache": [_snapshot_row(body)]})
    got = svc._check_supabase_cache("TEST")
    assert (got is not None) is served
    if served:
        assert gs._NEXT_EARNINGS_KEY not in got.model_dump(), "the stamp is not a response field"


def test_a_v9_row_without_the_stamp_key_is_a_named_miss(caplog):
    """Not this version's writer: a miss with its own log line (diagnosable from logs alone),
    never read as a junk stamp."""
    body = {**_BODY, gs._VERSION_KEY: gs._SNAPSHOT_PAYLOAD_VERSION}
    svc = gs.GrowthSnapshotService.__new__(gs.GrowthSnapshotService)
    svc.supabase = _DB({"snapshot_cache": [_snapshot_row(body)]})
    with caplog.at_level(logging.WARNING, logger=gs.__name__):
        assert svc._check_supabase_cache("TEST") is None
    assert "carries no earnings stamp" in caplog.text


def test_a_v8_row_is_a_miss_even_with_a_stamp():
    body = {**_BODY, gs._VERSION_KEY: 8, gs._NEXT_EARNINGS_KEY: _FAR}
    svc = gs.GrowthSnapshotService.__new__(gs.GrowthSnapshotService)
    svc.supabase = _DB({"snapshot_cache": [_snapshot_row(body)]})
    assert svc._check_supabase_cache("TEST") is None


@pytest.mark.asyncio
async def test_the_cache_only_peek_misses_a_row_whose_report_day_came(fresh):
    body = {**_BODY, gs._VERSION_KEY: gs._SNAPSHOT_PAYLOAD_VERSION,
            gs._NEXT_EARNINGS_KEY: _day(0)}
    svc = gs.GrowthSnapshotService.__new__(gs.GrowthSnapshotService)
    svc.supabase = _DB({"snapshot_cache": [_snapshot_row(body)]})
    assert await svc.peek_growth_snapshot_with_status("TEST") is None
    svc.supabase = _DB({"snapshot_cache": [_snapshot_row({**body, gs._NEXT_EARNINGS_KEY: _FAR})]})
    hit = await svc.peek_growth_snapshot_with_status("TEST")
    assert hit is not None and hit[1] == [], "negative control: a future stamp is a hit"


def test_the_writer_stores_the_stamp_and_refuses_an_unknown_one(caplog):
    svc = gs.GrowthSnapshotService.__new__(gs.GrowthSnapshotService)
    svc.supabase = _DB()
    snap = SnapshotItemResponse(**_BODY)
    with caplog.at_level(logging.WARNING, logger=gs.__name__):
        svc._upsert_supabase_cache("TEST", snap, CALENDAR_UNKNOWN)
    assert svc.supabase.upserts == [] and "upsert REFUSED for TEST" in caplog.text

    for stamp in (_FAR, None):
        svc.supabase = _DB()
        svc._upsert_supabase_cache("TEST", snap, stamp)
        (written,) = svc.supabase.upserted("snapshot_cache")
        body = written["response_json"]
        assert body[gs._NEXT_EARNINGS_KEY] == stamp
        assert body[gs._VERSION_KEY] == gs._SNAPSHOT_PAYLOAD_VERSION
        reader = gs.GrowthSnapshotService.__new__(gs.GrowthSnapshotService)
        reader.supabase = _DB({"snapshot_cache": [written]})
        assert reader._check_supabase_cache("TEST").model_dump() == snap.model_dump(), \
            "what it writes, it reads"


def test_the_build_stamp_is_matched_by_identity_and_taken_once(monkeypatch):
    monkeypatch.setattr(gs, "_build_stamp_by_key", {})
    value = object()
    gs._note_build_stamp("k", value, _FAR)
    assert gs._take_build_stamp("k", object()) is CALENDAR_UNKNOWN
    gs._note_build_stamp("k", value, _FAR)
    assert gs._take_build_stamp("k", value) == _FAR
    assert gs._take_build_stamp("k", value) is CALENDAR_UNKNOWN


# ── 2. the getter's persist rule ──────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp", [_FAR, None])
async def test_a_clean_build_with_a_known_stamp_is_written_with_it(fresh, monkeypatch, stamp):
    db, svc = _snap_with(monkeypatch, _StubGrowth(_growth(), stamp))
    snap, degraded = await svc.get_growth_snapshot_with_status("TEST")
    (written,) = await _settle(db, "snapshot_cache")
    assert degraded == [] and written["response_json"][gs._NEXT_EARNINGS_KEY] == stamp
    assert written["response_json"]["rating"] == snap.rating


@pytest.mark.asyncio
@pytest.mark.parametrize("double, marker", [
    (lambda: _StubGrowth(_growth(), CALENDAR_UNKNOWN), None),
    (lambda: _StubGrowth(_growth(), RuntimeError("memo blew up")),
     "[growth-snapshot-stamp-unavailable]"),
    # An older GrowthService double with no `next_earnings_for`: no crash, unknown stamp.
    (lambda: _StubGrowth(_growth(), with_stamp=False), "[growth-snapshot-stamp-unavailable]"),
])
async def test_an_unknown_stamp_build_is_served_clean_but_never_written(
    fresh, monkeypatch, caplog, double, marker,
):
    db, svc = _snap_with(monkeypatch, double())
    with caplog.at_level(logging.WARNING, logger=gs.__name__):
        snap, degraded = await svc.get_growth_snapshot_with_status("TEST")
        await _settle(db, "snapshot_cache")
    assert snap.rating > 0 and degraded == [], (
        "the stamp feeds no value: the card is complete and the report may use it"
    )
    assert db.upserts == [], "a row with no report-day bound reached the 24h tier"
    assert "NOT persisted for TEST" in caplog.text
    if marker:
        assert marker in caplog.text
    assert "growth_snapshot:TEST" in gs._cache, "the 5-min memory tier still absorbs retries"


@pytest.mark.asyncio
async def test_the_stamp_never_enters_the_degraded_list(fresh, monkeypatch):
    """The `(snapshot, degraded)` 2-tuple is the contract the report collector and the
    Overview's incomplete marker read; an unknown stamp must not mark the card."""
    _db, svc = _snap_with(monkeypatch, _StubGrowth(_growth(), CALENDAR_UNKNOWN))
    result = await svc._compute_with_status("TEST")
    assert isinstance(result, tuple) and len(result) == 2 and result[1] == []


# ── 3. GrowthService notes the stamp of what it serves ────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("row_stamp, expected", [(_FAR, _FAR), (None, None), ("", None)])
async def test_a_tier2_hit_carries_its_rows_stamp(fresh, monkeypatch, row_stamp, expected):
    fmp = _CountingFMP()
    db = _DB({"growth_cache": [_growth_row(row_stamp)]})
    growth_svc, _ = _wire(monkeypatch, db, fmp)
    resp, degraded = await growth_svc.get_growth_with_status("TEST")
    assert degraded == [] and growth_svc.next_earnings_for("TEST", served=resp) == expected
    # A Tier-1 hit serves the same build: the same stamp, still no FMP call.
    resp2, _ = await growth_svc.get_growth_with_status("test")
    assert growth_svc.next_earnings_for("test", served=resp2) == expected
    assert fmp.calls == [] and db.selects == ["growth_cache"]


@pytest.mark.asyncio
async def test_a_tier2_read_with_no_hand_off_reads_unknown_and_says_so(fresh, monkeypatch, caplog):
    growth_svc, _ = _wire(monkeypatch, _DB())
    monkeypatch.setattr(growth_svc, "_check_supabase_cache", lambda ticker: _growth())
    with caplog.at_level(logging.WARNING, logger=gmod.__name__):
        resp, _ = await growth_svc.get_growth_with_status("TEST")
    assert growth_svc.next_earnings_for("TEST", served=resp) is CALENDAR_UNKNOWN
    assert "[growth-tier2-stamp-missing] ticker=TEST" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("profit_power, expected", [
    ([{"next_earnings_date": _FAR}], _FAR), ([], None),
])
async def test_a_fresh_build_carries_its_own_stamp(fresh, monkeypatch, profit_power, expected):
    db = _DB({"profit_power_cache": profit_power})
    growth_svc, _ = _wire(monkeypatch, db)
    resp, degraded = await growth_svc.get_growth_with_status("TEST")
    assert degraded == [] and growth_svc.next_earnings_for("TEST", served=resp) == expected
    (row,) = await _settle(db, "growth_cache")
    assert row["next_earnings_date"] == expected, "the snapshot's stamp is growth_cache's"


@pytest.mark.asyncio
async def test_a_failed_profit_power_read_is_unknown_on_both_tiers(fresh, monkeypatch, caplog):
    """Growth's own lookup raised (a Supabase outage): growth serves from memory, not
    persisted — and the snapshot inherits CALENDAR_UNKNOWN: served clean, never written."""
    db = _DB(raise_on=("profit_power_cache",))
    _growth_svc, snap_svc = _wire(monkeypatch, db)
    with caplog.at_level(logging.WARNING):
        snap, degraded = await snap_svc.get_growth_snapshot_with_status("TEST")
        await _settle(db, "snapshot_cache")
    assert degraded == [] and snap.rating > 0
    assert db.upserts == [], "neither 24h tier may hold a row with no report-day bound"
    assert "Growth NOT persisted for TEST" in caplog.text
    assert "Growth snapshot NOT persisted for TEST" in caplog.text


def test_served_must_be_the_build_the_entry_describes(fresh):
    a = _growth().model_copy(update={"as_of": "2026-12-21T10:00:00+00:00"})
    b = _growth().model_copy(update={"as_of": "2026-12-21T10:05:00+00:00"})
    assert gmod._stamp_of("growth:TEST") is CALENDAR_UNKNOWN, "no entry is unknown"
    gmod._note_stamp("growth:TEST", a, _FAR)
    assert gmod._stamp_of("growth:TEST") == _FAR
    assert gmod._stamp_of("growth:TEST", a.model_copy()) == _FAR, "a copy of the same build"
    assert gmod._stamp_of("growth:TEST", b) is CALENDAR_UNKNOWN, "another build"
    gmod._note_stamp("growth:TEST", b, None)
    assert gmod._stamp_of("growth:TEST", b) is None and gmod._stamp_of("growth:TEST", a) \
        is CALENDAR_UNKNOWN


def test_the_stamp_memo_is_bounded_and_evicts_the_oldest_write(fresh, monkeypatch):
    assert gmod._STAMP_MAX_ENTRIES == 2 * gmod._CACHE_MAX_ENTRIES
    monkeypatch.setattr(gmod, "_STAMP_MAX_ENTRIES", 3)
    value = _growth()
    for key in ("k0", "k1", "k2"):
        gmod._note_stamp(key, value, _FAR)
    gmod._note_stamp("k0", value, None)          # a re-write moves k0 to the tail
    gmod._note_stamp("k3", value, _FAR)          # evicts k1, the oldest write
    assert len(gmod._stamp_by_key) == 3
    assert gmod._stamp_of("k1") is CALENDAR_UNKNOWN
    assert gmod._stamp_of("k0") is None and gmod._stamp_of("k3") == _FAR


def test_the_tier2_hand_off_is_by_key_and_identity_and_taken_once(fresh):
    a, b = _growth(), _growth()
    gmod._hand_off_tier2_stamp("growth:TEST", a, _FAR)
    assert gmod._take_tier2_stamp("growth:TEST", b) is CALENDAR_UNKNOWN, \
        "an equal object is not the one"
    assert gmod._take_tier2_stamp("growth:OTHER", a) is CALENDAR_UNKNOWN, "another key"
    assert gmod._take_tier2_stamp("growth:TEST", a) == _FAR, "a mismatch left it in place"
    assert gmod._take_tier2_stamp("growth:TEST", a) is CALENDAR_UNKNOWN, "taken once"
    assert gmod._tier2_stamps == {}


def test_two_concurrent_hand_offs_of_one_ticker_the_later_wins(fresh):
    """Two Tier-2 hits of one ticker whose threads both finish before either getter resumes:
    the earlier reader reads CALENDAR_UNKNOWN (its snapshot is served, not persisted) and
    must NOT remove the later reader's entry."""
    first, second = _growth(), _growth()
    gmod._hand_off_tier2_stamp("growth:TEST", first, _FAR)
    gmod._hand_off_tier2_stamp("growth:TEST", second, None)
    assert len(gmod._tier2_stamps) == 1, "one entry per key"
    assert gmod._take_tier2_stamp("growth:TEST", first) is CALENDAR_UNKNOWN
    assert gmod._take_tier2_stamp("growth:TEST", second) is None
    assert gmod._tier2_stamps == {}


def test_a_leftover_hand_off_is_replaced_per_key_and_the_cap_bounds_tickers(fresh, monkeypatch):
    """Collateral fix (verifier, 2026-12-21): keyed by id(value), a hand-off never taken (a
    cancelled reader) stayed until 2048 others pushed it out (~140 KB each). Keyed by ticker,
    a leftover is overwritten by the next hand-off of that ticker; the cap bounds tickers.
    Mutation: keying by id(value) again makes the first block hold four entries."""
    held = [_growth() for _ in range(4)]       # never taken (e.g. cancelled readers)
    for v in held:
        gmod._hand_off_tier2_stamp("growth:TEST", v, _FAR)
    assert list(gmod._tier2_stamps) == ["growth:TEST"]
    assert gmod._take_tier2_stamp("growth:TEST", held[0]) is CALENDAR_UNKNOWN
    assert gmod._take_tier2_stamp("growth:TEST", held[-1]) == _FAR

    assert gmod._TIER2_HAND_OFF_MAX_ENTRIES <= 256, "a live hand-off is taken at once"
    monkeypatch.setattr(gmod, "_TIER2_HAND_OFF_MAX_ENTRIES", 2)
    values = {f"growth:T{i}": _growth() for i in range(4)}
    for key, v in values.items():
        gmod._hand_off_tier2_stamp(key, v, None)
    assert list(gmod._tier2_stamps) == ["growth:T2", "growth:T3"], "the oldest are evicted"
    assert gmod._take_tier2_stamp("growth:T0", values["growth:T0"]) is CALENDAR_UNKNOWN
    assert gmod._take_tier2_stamp("growth:T3", values["growth:T3"]) is None


@pytest.mark.asyncio
async def test_a_reader_cancelled_mid_tier2_read_leaves_one_entry_the_next_read_clears(
    fresh, monkeypatch,
):
    """The verifier's probe P3: cancel the getter while its Tier-2 thread runs. The thread
    still hands off (one leftover); the next read of the same ticker replaces it and takes
    its own stamp, so nothing is left behind and the stamp is the new row's."""
    import threading

    db = _DB({"growth_cache": [_growth_row(_FAR)]})
    growth_svc, _ = _wire(monkeypatch, db)
    real = growth_svc._check_supabase_cache
    entered, gate = threading.Event(), threading.Event()

    def _slow(ticker, probe=None):
        entered.set()
        gate.wait(5)
        return real(ticker, probe)

    monkeypatch.setattr(growth_svc, "_check_supabase_cache", _slow)
    task = asyncio.ensure_future(growth_svc.get_growth_with_status("TEST"))
    assert await asyncio.to_thread(entered.wait, 5), "the Tier-2 read never started"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.set()
    for _ in range(200):
        if gmod._tier2_stamps:
            break
        await asyncio.sleep(0.005)
    assert list(gmod._tier2_stamps) == ["growth:TEST"], "the cancelled read's leftover"
    assert "growth:TEST" not in gmod._cache, "the cancelled getter put nothing in Tier 1"

    monkeypatch.setattr(growth_svc, "_check_supabase_cache", real)
    db.rows["growth_cache"] = [_growth_row(None)]
    resp, degraded = await growth_svc.get_growth_with_status("TEST")
    assert degraded == [] and growth_svc.next_earnings_for("TEST", served=resp) is None
    assert gmod._tier2_stamps == {}, "the leftover was replaced, then taken"


@pytest.mark.asyncio
async def test_concurrent_joiners_read_the_leaders_stamp(fresh, monkeypatch):
    growth_svc, _ = _wire(monkeypatch, _DB())
    release = asyncio.Event()

    async def _slow_build(ticker):
        await release.wait()
        return _growth("2025"), []

    monkeypatch.setattr(growth_svc, "_build_growth", _slow_build)
    monkeypatch.setattr(growth_svc, "_next_earnings_date_safe", lambda ticker: _FAR)

    async def _read():
        resp, _degraded = await growth_svc.get_growth_with_status("TEST")
        return growth_svc.next_earnings_for("TEST", served=resp)   # no await in between

    leader = asyncio.ensure_future(_read())
    for _ in range(200):
        if "growth:TEST" in gmod._inflight:
            break
        await asyncio.sleep(0.005)
    assert "growth:TEST" in gmod._inflight, "the leader never registered; no join happens"
    joiners = [asyncio.ensure_future(_read()) for _ in range(3)]
    for _ in range(20):
        await asyncio.sleep(0.005)               # the joiners' Tier-2 reads, then their joins
    release.set()
    assert await asyncio.gather(leader, *joiners) == [_FAR] * 4


# ── 4. end to end: the card follows the chart, at no added upstream cost ──────


@pytest.mark.asyncio
async def test_a_tier2_growth_hit_carries_its_stamp_into_the_snapshot_row(fresh, monkeypatch):
    """Zero FMP calls and zero added Supabase reads: the stamp rides on the growth_cache row
    GrowthService already downloads (no calendar call, no profit_power_cache read)."""
    fmp = _CountingFMP()
    db = _DB({"growth_cache": [_growth_row(_FAR)]})
    _growth_svc, snap_svc = _wire(monkeypatch, db, fmp)
    snap, degraded = await snap_svc.get_growth_snapshot_with_status("TEST")
    (written,) = await _settle(db, "snapshot_cache")
    assert degraded == [] and written["response_json"][gs._NEXT_EARNINGS_KEY] == _FAR
    assert fmp.calls == [], "the snapshot added an FMP call"
    assert sorted(db.selects) == ["growth_cache", "snapshot_cache"], db.selects


@pytest.mark.asyncio
async def test_on_report_day_the_card_rebuilds_with_the_chart(fresh, monkeypatch):
    """Yesterday's snapshot row copied a growth row stamped TODAY (FY2024). Today both drop
    together: the card is rebuilt from the fresh FY2025 build the chart shows, and its new
    row carries the next quarter's stamp. The only FMP calls are GrowthService's own five-call
    rebuild — the snapshot adds none."""
    stale_snapshot = {**_BODY, gs._VERSION_KEY: gs._SNAPSHOT_PAYLOAD_VERSION,
                      gs._NEXT_EARNINGS_KEY: _day(0)}
    fmp = _CountingFMP()
    db = _DB({
        "snapshot_cache": [_snapshot_row(stale_snapshot)],
        "growth_cache": [_growth_row(_day(0), _growth("2024"))],
        "profit_power_cache": [{"next_earnings_date": _FAR}],
    })
    _growth_svc, snap_svc = _wire(monkeypatch, db, fmp)
    snap, degraded = await snap_svc.get_growth_snapshot_with_status("TEST")
    assert degraded == []
    revenue = next(m for m in snap.metrics if m.metric_key == "revenue_growth")
    assert revenue.period_label == "FY2025", "the card kept last fiscal year on report day"
    assert sorted(fmp.calls) == sorted([
        "get_company_profile", "get_income_statement:annual", "get_income_statement:quarter",
        "get_cash_flow_statement:annual", "get_cash_flow_statement:quarter",
    ]), fmp.calls
    assert sorted(db.selects) == ["growth_cache", "profit_power_cache", "snapshot_cache"]
    await _settle(db, "growth_cache")
    (written,) = await _settle(db, "snapshot_cache")
    assert written["response_json"][gs._NEXT_EARNINGS_KEY] == _FAR
    assert db.upserted("growth_cache")[0]["next_earnings_date"] == _FAR, \
        "the card's row and the chart's row carry the same stamp"


@pytest.mark.asyncio
async def test_a_snapshot_joining_the_charts_build_inherits_its_stamp(fresh, monkeypatch):
    """The Financials tab leads the growth build; the Overview card joins it in flight and
    must store the leader's stamp, not an unknown one."""
    db = _DB()
    growth_svc, snap_svc = _wire(monkeypatch, db)
    release = asyncio.Event()

    async def _slow_build(ticker):
        await release.wait()
        return _growth("2025"), []

    monkeypatch.setattr(growth_svc, "_build_growth", _slow_build)
    monkeypatch.setattr(growth_svc, "_next_earnings_date_safe", lambda ticker: _FAR)

    chart = asyncio.ensure_future(growth_svc.get_growth_with_status("TEST"))
    for _ in range(200):
        if "growth:TEST" in gmod._inflight:
            break
        await asyncio.sleep(0.005)
    card = asyncio.ensure_future(snap_svc.get_growth_snapshot_with_status("TEST"))
    for _ in range(200):
        if db.selects.count("growth_cache") >= 2:   # the card's own growth Tier-2 read
            break
        await asyncio.sleep(0.005)
    for _ in range(5):
        await asyncio.sleep(0.005)                  # ...then its in-flight join
    release.set()
    await chart
    _snap, degraded = await card
    (written,) = await _settle(db, "snapshot_cache")
    assert degraded == [] and written["response_json"][gs._NEXT_EARNINGS_KEY] == _FAR
