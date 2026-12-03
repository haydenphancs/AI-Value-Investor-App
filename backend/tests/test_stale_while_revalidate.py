"""Stale-while-revalidate for the stock-detail sections (`services/_stale_while_revalidate.py`).

What these pin — each is a way SWR could show a user a wrong number:

1. The classification matrix (`classify_row`): how old a stored row may be per section kind,
   the report-day rule, the 13F filing epoch, a future ``cached_at``, a degraded row.
2. The serving rules (`StaleWhileRevalidate.serve`): a degraded row is never served; a failed
   or degraded rebuild keeps the good row in the memo; the cooldown, the max-2 concurrency and
   the pending cap; the registry drained by `shutdown_revalidations`.
3. The service wiring: a STRICT caller never sees a stale value (Tier 1 untouched); holders'
   ``force_refresh`` wins quietly over ``allow_stale``; the ownership snapshot never persists a
   snapshot computed from a stale-served holders row.
4. The contract: the new ``as_of`` / ``degraded`` fields are Optional with a None default, so
   every shipped iOS build decodes the responses unchanged.

Hermetic: no network, no Supabase — fake tables only.
"""

from __future__ import annotations

import ast
import asyncio
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, List

import pytest

from app.services import _stale_while_revalidate as swr
from app.services._earnings_common import earnings_stamp_day
from app.services._stale_while_revalidate import (
    KIND_HOLDERS,
    KIND_PRICED,
    KIND_STATEMENT,
    CachedRow,
    RowState,
    StaleWhileRevalidate,
    SwrPolicy,
    classify_row,
    previous_close_cycle_start,
)
from app.services.ticker_report_cache import current_close_cycle_start
from app.utils.period_labels import latest_filed_13f_quarter

_BACKEND = Path(__file__).resolve().parents[1]


class _Val:
    """A section value: only ``degraded`` matters to the policy."""

    def __init__(self, degraded: Any = None, tag: str = "v"):
        self.degraded = degraded
        self.tag = tag


def _degraded(v: Any) -> bool:
    return bool(getattr(v, "degraded", None))


_STATEMENT = SwrPolicy(service="t_statement", kind=KIND_STATEMENT, is_degraded=_degraded)
_PRICED = SwrPolicy(service="t_priced", kind=KIND_PRICED, is_degraded=_degraded)
_HOLDERS = SwrPolicy(
    service="t_holders", kind=KIND_HOLDERS, is_degraded=_degraded, earnings_bound=False,
    filing_epoch=lambda dt: latest_filed_13f_quarter(dt),
)

# Wednesday 2026-12-02 20:00 UTC = 15:00 ET (before the 18:00 ET close refresh).
_NOW = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)


#: A report day far ahead: the default stamp, so a row's verdict turns on its age alone.
#: (An UNSTAMPED row — ``stamp=None`` — is capped at `UNSTAMPED_MAX_STALE`.)
_FAR = "2099-01-01"


def _row(cached_at: datetime, *, degraded: Any = None, stamp: Any = _FAR) -> CachedRow:
    return CachedRow(value=_Val(degraded), cached_at=cached_at, next_earnings=stamp)


@pytest.fixture(autouse=True)
def _clean_registry():
    swr.reset_for_tests()
    yield
    swr.reset_for_tests()


# ═══ 1. The classification matrix ════════════════════════════════════════════

def test_a_young_statement_row_before_its_report_day_is_fresh():
    assert classify_row(_row(_NOW - timedelta(hours=2), stamp="2027-01-28"), _STATEMENT,
                        now=_NOW) == (RowState.FRESH, "fresh")
    # no stamp at all (a company with no scheduled report)
    assert classify_row(_row(_NOW - timedelta(hours=2), stamp=None), _STATEMENT,
                        now=_NOW)[0] is RowState.FRESH


def test_a_three_day_old_statement_row_is_stale_and_an_eight_day_old_one_expired():
    assert classify_row(_row(_NOW - timedelta(days=3), stamp="2027-01-28"), _STATEMENT,
                        now=_NOW) == (RowState.STALE, "aged")
    assert classify_row(_row(_NOW - timedelta(days=8), stamp="2027-01-28"), _STATEMENT,
                        now=_NOW) == (RowState.EXPIRED, "max_stale")
    # the bound itself, both sides
    edge = _NOW - swr.STATEMENT_MAX_STALE
    assert classify_row(_row(edge), _STATEMENT, now=_NOW)[0] is RowState.STALE
    assert classify_row(_row(edge - timedelta(seconds=1)), _STATEMENT, now=_NOW)[0] \
        is RowState.EXPIRED


def test_a_priced_row_is_served_only_within_the_current_or_previous_close_cycle():
    current = current_close_cycle_start(_NOW)
    previous = previous_close_cycle_start(_NOW)
    assert previous < current
    assert current - previous >= timedelta(hours=23)
    # built in the current cycle → fresh
    assert classify_row(_row(current + timedelta(minutes=30)), _PRICED, now=_NOW)[0] \
        is RowState.FRESH
    # built late in the PREVIOUS cycle, still younger than 24 h → fresh
    assert classify_row(_row(current - timedelta(minutes=30)), _PRICED, now=_NOW)[0] \
        is RowState.FRESH
    # built early in the previous cycle, older than 24 h → stale (served, rebuilt)
    assert classify_row(_row(previous + timedelta(minutes=30)), _PRICED, now=_NOW) == \
        (RowState.STALE, "aged")
    # TWO cycles old: expired, where a statement row of the same age is still served
    two_back = previous - timedelta(minutes=30)
    assert classify_row(_row(two_back), _PRICED, now=_NOW) == (RowState.EXPIRED, "close_cycle")
    assert classify_row(_row(two_back), _STATEMENT, now=_NOW)[0] is RowState.STALE


def test_a_priced_row_older_than_a_day_but_in_the_previous_cycle_is_stale():
    late = datetime(2026, 12, 2, 22, 30, tzinfo=timezone.utc)   # 17:30 ET, before the close
    previous = previous_close_cycle_start(late)
    row = _row(previous + timedelta(minutes=30))
    assert late - row.cached_at > timedelta(hours=24)
    assert classify_row(row, _PRICED, now=late) == (RowState.STALE, "aged")


def test_the_previous_cycle_skips_the_weekend():
    monday = datetime(2026, 11, 30, 14, 0, tzinfo=timezone.utc)   # 09:00 ET Monday
    prev = previous_close_cycle_start(monday)
    assert prev.astimezone(timezone(timedelta(hours=-5))).weekday() == 3, \
        "Monday morning: current = Friday's close, previous = Thursday's"


def test_report_day_rules():
    today = _NOW.strftime("%Y-%m-%d")
    # built today, on the report day, 10 min ago → stale (served, rebuilt)
    assert classify_row(_row(_NOW - timedelta(minutes=10), stamp=today), _STATEMENT,
                        now=_NOW) == (RowState.STALE, "report_day")
    # built today, an hour ago → expired: never served past 15 minutes, not even while a
    # rebuild runs (review 2026-12-03: its as_of is under a day old, so the app kept it
    # for its full 30-minute Financials TTL)
    assert classify_row(_row(_NOW - timedelta(hours=1), stamp=today), _STATEMENT,
                        now=_NOW) == (RowState.EXPIRED, "report_day_max_stale")
    # built BEFORE the report day → it predates the report: expired (blocking rebuild)
    assert classify_row(_row(_NOW - timedelta(days=1), stamp=today), _STATEMENT,
                        now=_NOW) == (RowState.EXPIRED, "crossed_report")
    # the same on a priced section
    assert classify_row(_row(_NOW - timedelta(minutes=5), stamp=today), _PRICED,
                        now=_NOW) == (RowState.STALE, "report_day")
    # a datetime-shaped stamp reads by its day
    assert classify_row(_row(_NOW - timedelta(minutes=5), stamp=f"{today}T21:00:00"),
                        _STATEMENT, now=_NOW)[0] is RowState.STALE


def test_a_row_built_before_a_passed_report_is_expired_even_when_young():
    """The crossed quarter: the strict reader refuses the row, and so does SWR."""
    yesterday = (_NOW - timedelta(days=1)).strftime("%Y-%m-%d")
    built = datetime(2026, 11, 30, 23, 0, tzinfo=timezone.utc)
    assert classify_row(_row(built, stamp=yesterday), _STATEMENT, now=_NOW) == \
        (RowState.EXPIRED, "crossed_report")
    # built ON the passed report day: the stamp is a day, so the row may predate an
    # after-close release — the day after, it is expired too (review B4: it used to be
    # served while any build ran, showing last quarter's numbers)
    on_day = datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc)
    assert classify_row(_row(on_day, stamp=yesterday), _STATEMENT, now=_NOW) == \
        (RowState.EXPIRED, "crossed_report")
    # built AFTER the passed report day (the calendar has not moved on yet) → never FRESH,
    # served only while young
    after = datetime(2026, 12, 2, 0, 30, tzinfo=timezone.utc)
    assert classify_row(_row(after, stamp=yesterday), _STATEMENT, now=_NOW) == \
        (RowState.EXPIRED, "report_day_max_stale")
    assert classify_row(_row(_NOW - timedelta(minutes=5), stamp=yesterday), _STATEMENT,
                        now=_NOW) == (RowState.STALE, "report_day")


@pytest.mark.parametrize("policy", [_STATEMENT, _PRICED], ids=["statement", "priced"])
def test_a_row_built_before_an_after_close_release_is_never_served_the_next_days(policy):
    """Review B4 finding 1: a row built at 00:30 UTC on report day D (before an after-close
    release) carries stamp D. On D+1 (and later) it must be EXPIRED — never served while a
    build runs — on every earnings-bound kind."""
    d = "2026-12-01"
    row = _row(datetime(2026, 12, 1, 0, 30, tzinfo=timezone.utc), stamp=d)
    d1 = datetime(2026, 12, 2, 1, 0, tzinfo=timezone.utc)
    assert classify_row(row, policy, now=d1) == (RowState.EXPIRED, "crossed_report")
    d2 = datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)
    assert classify_row(row, policy, now=d2)[0] is RowState.EXPIRED
    # ON day D itself the same row is the report-day case: past 15 minutes it is expired
    on_d = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    assert classify_row(row, policy, now=on_d) == (RowState.EXPIRED, "report_day_max_stale")
    assert classify_row(row, policy, now=datetime(2026, 12, 1, 0, 40, tzinfo=timezone.utc)) \
        == (RowState.STALE, "report_day")


@pytest.mark.asyncio
async def test_a_report_day_row_is_not_served_the_day_after_even_while_building():
    """The serve path: on D+1 a row built on D is a blocking rebuild even with a leader
    running (it used to be handed to every joiner of that leader)."""
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    built = datetime.fromisoformat(f"{yesterday}T00:30:00+00:00")
    inflight: dict = {"k": object()}
    front = _front(inflight=inflight)

    async def rebuild():
        return _Val()

    assert await front.serve("k", _reader(_row(built, stamp=yesterday)), rebuild) is None
    assert front.memo_get("k") is None


def test_an_unstamped_row_is_capped_shorter_than_its_section():
    """A row stamped "no pending announcement" has no report-day bound: a report announced
    after its build would pass unseen, so it is served for `UNSTAMPED_MAX_STALE` at most."""
    assert swr.UNSTAMPED_MAX_STALE < swr.STATEMENT_MAX_STALE
    edge = _NOW - swr.UNSTAMPED_MAX_STALE
    assert classify_row(_row(edge, stamp=None), _STATEMENT, now=_NOW) == (RowState.STALE, "aged")
    assert classify_row(_row(edge - timedelta(seconds=1), stamp=None), _STATEMENT,
                        now=_NOW) == (RowState.EXPIRED, "unstamped_max_stale")
    # the same age with a report day ahead is still served (the section's own bound)
    assert classify_row(_row(edge - timedelta(hours=1)), _STATEMENT, now=_NOW)[0] \
        is RowState.STALE
    # holders carry no stamp at all and keep their own bound (same 13F epoch here)
    assert latest_filed_13f_quarter(_NOW - timedelta(hours=71)) == latest_filed_13f_quarter(_NOW)
    assert classify_row(_row(_NOW - timedelta(hours=71), stamp=None), _HOLDERS,
                        now=_NOW) == (RowState.STALE, "aged")


def test_an_unreadable_stamp_is_never_served():
    assert classify_row(_row(_NOW - timedelta(hours=2), stamp="soon"), _STATEMENT,
                        now=_NOW) == (RowState.EXPIRED, "unreadable_stamp")
    assert classify_row(_row(_NOW - timedelta(hours=2), stamp=20261202), _STATEMENT,
                        now=_NOW)[0] is RowState.EXPIRED


def test_a_future_cached_at_is_expired_and_small_skew_is_tolerated():
    assert classify_row(_row(_NOW + timedelta(minutes=10)), _STATEMENT, now=_NOW) == \
        (RowState.EXPIRED, "future_cached_at")
    assert classify_row(_row(_NOW + timedelta(minutes=2)), _STATEMENT, now=_NOW)[0] \
        is RowState.FRESH


def test_a_degraded_row_is_expired_on_every_kind():
    for policy in (_STATEMENT, _PRICED, _HOLDERS):
        assert classify_row(_row(_NOW - timedelta(hours=1), degraded=["x"]), policy,
                            now=_NOW) == (RowState.EXPIRED, "degraded"), policy.kind


def test_an_unreadable_value_is_expired():
    boom = SwrPolicy(service="t", kind=KIND_STATEMENT,
                     is_degraded=lambda v: (_ for _ in ()).throw(TypeError("bad")))
    assert classify_row(_row(_NOW - timedelta(hours=1)), boom, now=_NOW) == \
        (RowState.EXPIRED, "degraded_check_failed")


def test_holders_are_bounded_by_age_and_the_13f_filing_epoch():
    # 2026-11-14 = Sep 30 + 45 days: the Q3 filings became complete that day.
    now = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)
    before_epoch = datetime(2026, 11, 13, 0, 0, tzinfo=timezone.utc)
    same_epoch = datetime(2026, 11, 14, 6, 0, tzinfo=timezone.utc)
    assert latest_filed_13f_quarter(before_epoch) != latest_filed_13f_quarter(now)
    assert latest_filed_13f_quarter(same_epoch) == latest_filed_13f_quarter(now)
    assert classify_row(_row(before_epoch), _HOLDERS, now=now) == \
        (RowState.EXPIRED, "13f_epoch")
    assert classify_row(_row(same_epoch), _HOLDERS, now=now) == (RowState.STALE, "aged")
    # beyond 72 h, whatever the epoch
    assert classify_row(_row(_NOW - timedelta(hours=73)), _HOLDERS, now=_NOW) == \
        (RowState.EXPIRED, "max_stale")
    # holders carry no earnings stamp: a junk stamp is ignored
    assert classify_row(_row(_NOW - timedelta(hours=2), stamp="junk"), _HOLDERS,
                        now=_NOW)[0] is RowState.FRESH


def test_earnings_stamp_day_parses_only_a_dated_stamp():
    assert earnings_stamp_day(None) == (True, None)
    assert earnings_stamp_day("") == (True, None)
    assert earnings_stamp_day("2026-12-02") == (True, "2026-12-02")
    assert earnings_stamp_day("2026-12-02T21:00:00Z") == (True, "2026-12-02")
    assert earnings_stamp_day("Dec 2") == (False, None)
    assert earnings_stamp_day(20261202) == (False, None)


def test_an_unknown_kind_is_refused():
    with pytest.raises(ValueError):
        SwrPolicy(service="t", kind="weekly", is_degraded=_degraded)


# ═══ 2. Serving and rebuilding ═══════════════════════════════════════════════

def _front(policy: SwrPolicy = _STATEMENT, inflight: dict | None = None) -> StaleWhileRevalidate:
    return StaleWhileRevalidate(policy, {} if inflight is None else inflight)


def _reader(row: CachedRow | None, calls: List[int] | None = None):
    async def read():
        if calls is not None:
            calls.append(1)
        return row
    return read


async def _drain():
    for _ in range(5):
        await asyncio.sleep(0)
    tasks = [t for t in list(swr._tasks.values()) if not t.done()]
    if tasks:
        await asyncio.wait(tasks, timeout=2)
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_stale_row_is_served_and_rebuilt_once_then_the_memo_gives_way():
    front = _front()
    row = _row(datetime.now(timezone.utc) - timedelta(days=3))
    rebuilt: List[str] = []

    async def rebuild():
        rebuilt.append("k")
        return _Val(tag="new")

    got = await front.serve("k", _reader(row), rebuild)
    assert got is row
    assert front.memo_get("k") is row
    await _drain()
    assert rebuilt == ["k"]
    assert front.memo_get("k") is None, "a successful rebuild drops the stale memo"


@pytest.mark.asyncio
async def test_a_degraded_row_is_never_served_nor_rebuilt_in_the_background():
    front = _front()
    started: List[int] = []

    async def rebuild():
        started.append(1)

    row = _row(datetime.now(timezone.utc) - timedelta(days=2), degraded=["income"])
    assert await front.serve("k", _reader(row), rebuild) is None
    await _drain()
    assert started == [], "an expired row falls through to the strict blocking path"
    assert front.memo_get("k") is None


@pytest.mark.asyncio
async def test_a_failed_rebuild_keeps_the_row_and_the_memo(caplog):
    front = _front()
    row = _row(datetime.now(timezone.utc) - timedelta(days=3))

    async def rebuild():
        raise RuntimeError("FMP 503")

    caplog.set_level("INFO")
    assert await front.serve("k", _reader(row), rebuild) is row
    await _drain()
    assert front.memo_get("k") is row
    assert any("[swr-revalidate-failed]" in r.getMessage() and "reason=raised" in r.getMessage()
               and "service=t_statement" in r.getMessage() and "key=k" in r.getMessage()
               for r in caplog.records)
    # the next request is served from the memo without a second read or a second rebuild
    reads: List[int] = []
    assert await front.serve("k", _reader(row, reads), rebuild) is row
    assert reads == []
    assert any("reason=cooldown" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_degraded_rebuild_keeps_the_memo(caplog):
    front = _front()
    row = _row(datetime.now(timezone.utc) - timedelta(days=3))

    async def rebuild():
        return _Val(degraded=["cash_flow"])

    caplog.set_level("INFO")
    await front.serve("k", _reader(row), rebuild)
    await _drain()
    assert front.memo_get("k") is row
    assert any("reason=degraded" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_the_cooldown_stops_a_second_rebuild_of_the_same_key():
    front = _front()
    row = _row(datetime.now(timezone.utc) - timedelta(days=3))
    n: List[int] = []

    async def rebuild():
        n.append(1)
        return _Val()

    await front.serve("k", _reader(row), rebuild)
    await _drain()
    assert n == [1]
    # memo dropped by the success, so this is a fresh DB read of the same (still stale) row
    await front.serve("k", _reader(row), rebuild)
    await _drain()
    assert n == [1], "a key is not rebuilt again within REVALIDATE_COOLDOWN_S"
    # another key is not held by this key's cooldown
    await front.serve("other", _reader(row), rebuild)
    await _drain()
    assert n == [1, 1]


@pytest.mark.asyncio
async def test_at_most_two_rebuilds_run_at_once():
    front = _front()
    row = _row(datetime.now(timezone.utc) - timedelta(days=3))
    gate = asyncio.Event()
    running = 0
    peak = 0

    async def rebuild():
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await gate.wait()
        running -= 1
        return _Val()

    for k in ("a", "b", "c", "d", "e"):
        assert await front.serve(k, _reader(row), rebuild) is row
    for _ in range(10):
        await asyncio.sleep(0)
    assert running == 2 and swr.pending_count() == 5
    gate.set()
    await _drain()
    assert peak == swr.REVALIDATE_MAX_CONCURRENT == 2
    assert swr.pending_count() == 0 and not swr._tasks


@pytest.mark.asyncio
async def test_the_pending_cap_skips_new_rebuilds(monkeypatch, caplog):
    monkeypatch.setattr(swr, "REVALIDATE_MAX_PENDING", 1)
    front = _front()
    gate = asyncio.Event()

    async def rebuild():
        await gate.wait()
        return _Val()

    caplog.set_level("INFO")
    assert front.schedule("a", rebuild) is True
    assert front.schedule("b", rebuild) is False
    assert any("reason=pending_cap" in r.getMessage() for r in caplog.records)
    gate.set()
    await _drain()


@pytest.mark.asyncio
async def test_a_key_the_service_is_already_building_starts_no_second_rebuild():
    inflight: dict = {}
    front = _front(inflight=inflight)
    inflight["k"] = object()          # a user's blocking build is leading
    started: List[int] = []

    async def rebuild():
        started.append(1)

    row = _row(datetime.now(timezone.utc) - timedelta(days=3))
    assert await front.serve("k", _reader(row), rebuild) is row
    await _drain()
    assert started == []


@pytest.mark.asyncio
async def test_a_report_day_row_older_than_15_minutes_is_never_served():
    """Review 2026-12-03 (findings 1 and 5): such a row was served while ANY rebuild was
    registered — even one only queued behind the semaphore — and its as_of (under a day
    old) let the app keep a pre-report body for 30 minutes. It now always blocks."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    built = datetime.now(timezone.utc) - timedelta(minutes=40)
    if built.strftime("%Y-%m-%d") != today:
        pytest.skip("too close to UTC midnight for a same-day report-day row")
    row = _row(built, stamp=today)

    async def rebuild():
        return _Val()

    inflight: dict = {}
    front = _front(inflight=inflight)
    assert await front.serve("k", _reader(row), rebuild) is None, "nothing building → blocking"
    inflight["k"] = object()          # a user's build is running …
    assert await front.serve("k", _reader(row), rebuild) is None, "… still blocking"
    # … and a rebuild only QUEUED behind the semaphore (both slots held) changes nothing
    del inflight["k"]
    gate = asyncio.Event()

    async def slow():
        await gate.wait()
        return _Val()

    assert front.schedule("a", slow) and front.schedule("b", slow)
    assert front.schedule("k", slow)
    await asyncio.sleep(0)
    assert front.is_building("k"), "registered, waiting on the semaphore"
    assert await front.serve("k", _reader(row), rebuild) is None
    gate.set()
    await _drain()
    assert not swr._tasks


@pytest.mark.asyncio
async def test_a_fresh_row_after_a_strict_miss_is_served_and_revalidated():
    front = _front()
    row = _row(datetime.now(timezone.utc) - timedelta(hours=1))
    n: List[int] = []

    async def rebuild():
        n.append(1)
        return _Val()

    assert await front.serve("k", _reader(row), rebuild) is row
    await _drain()
    assert n == [1]


@pytest.mark.asyncio
async def test_no_row_or_a_failing_read_falls_through():
    front = _front()

    async def boom():
        raise RuntimeError("supabase down")

    async def rebuild():
        return _Val()

    assert await front.serve("k", _reader(None), rebuild) is None
    assert await front.serve("k", boom, rebuild) is None


@pytest.mark.asyncio
async def test_the_memo_expires_after_a_minute(monkeypatch):
    front = _front()
    row = _row(datetime.now(timezone.utc) - timedelta(days=3))
    front.memo_put("k", row)
    assert front.memo_get("k") is row
    real = swr.time.monotonic
    monkeypatch.setattr(swr.time, "monotonic", lambda: real() + swr.STALE_MEMO_TTL_S + 1)
    assert front.memo_get("k") is None


def test_the_memo_is_bounded():
    front = _front()
    row = _row(datetime.now(timezone.utc))
    for i in range(swr.STALE_MEMO_MAX + 10):
        front.memo_put(f"k{i}", row)
    assert len(front._memo) == swr.STALE_MEMO_MAX
    assert front.memo_get("k0") is None and front.memo_get(f"k{swr.STALE_MEMO_MAX + 9}") is row


def test_the_memo_reclaims_expired_entries_on_write(monkeypatch):
    """Review B4: an expired entry used to stay until its OWN key was read again, so a crawl
    over many tickers kept every (large) payload resident."""
    front = _front()
    row = _row(datetime.now(timezone.utc))
    clock = [1000.0]
    monkeypatch.setattr(swr.time, "monotonic", lambda: clock[0])
    for i in range(50):
        front.memo_put(f"old{i}", row)
    clock[0] += swr.STALE_MEMO_TTL_S + 1
    front.memo_put("new", row)
    assert list(front._memo) == ["new"], "every expired entry is reclaimed by the next write"
    # a young entry survives the sweep
    clock[0] += 10
    front.memo_put("newer", row)
    assert list(front._memo) == ["new", "newer"]


def test_large_payload_sections_keep_a_smaller_memo():
    from app.services import earnings_service, holders_service

    for m in (earnings_service, holders_service):
        assert m._SWR.policy.memo_max == swr.STALE_MEMO_MAX_LARGE == 128
    front = _front(SwrPolicy(service="t_big", kind=KIND_STATEMENT, is_degraded=_degraded,
                             memo_max=3))
    row = _row(datetime.now(timezone.utc))
    for i in range(10):
        front.memo_put(f"k{i}", row)
    assert list(front._memo) == ["k7", "k8", "k9"]
    with pytest.raises(ValueError):
        SwrPolicy(service="t", kind=KIND_STATEMENT, is_degraded=_degraded, memo_max=0)


@pytest.mark.asyncio
async def test_a_memo_hit_does_not_extend_its_own_life(monkeypatch):
    """Review B4: `serve` re-put the memo on a memo hit, so a key read once a minute never
    re-read its row. A memo entry now lives `STALE_MEMO_TTL_S` from its DB read."""
    front = _front()
    row = _row(datetime.now(timezone.utc) - timedelta(days=3))
    reads: List[int] = []
    clock = [5000.0]
    monkeypatch.setattr(swr.time, "monotonic", lambda: clock[0])

    async def rebuild():
        raise RuntimeError("FMP down")   # the memo keeps serving

    for _step in range(5):               # every 25 s for 100 s
        assert await front.serve("k", _reader(row, reads), rebuild) is row
        clock[0] += 25
    await _drain()
    # reads at t=0 and t=75 (the entry from t=0 expired at t=60) — never one per request,
    # never zero after the first
    assert len(reads) == 2, reads


def test_reset_for_tests_clears_every_front_memo():
    from app.services import profit_power_service as m

    row = _row(datetime.now(timezone.utc))
    m._SWR.memo_put("profit_power:LEAK", row)
    local = _front()
    local.memo_put("k", row)
    swr.reset_for_tests()
    assert m._SWR.memo_get("profit_power:LEAK") is None and local.memo_get("k") is None


def test_a_task_of_a_closed_loop_never_counts_as_pending():
    loop = asyncio.new_event_loop()
    loop.close()

    class _DeadTask:                     # a task its closed loop will never run or finish
        def get_loop(self):
            return loop

        def done(self):
            return False

    swr._tasks[("t", "dead")] = _DeadTask()
    assert swr.pending_count() == 0
    assert ("t", "dead") not in swr._tasks


def test_the_front_sees_a_rebound_inflight_dict(monkeypatch):
    """A test (or a reload) that REBINDS the module's `_inflight` must not leave the front
    looking at the old dict — `is_building` would then miss the leader."""
    from app.services import profit_power_service as m

    fresh: dict = {"profit_power:X": object()}
    monkeypatch.setattr(m, "_inflight", fresh)
    assert m._SWR._inflight is fresh
    assert m._SWR.is_building("profit_power:X")


@pytest.mark.asyncio
async def test_shutdown_cancels_and_drains_the_registry():
    front = _front()
    never = asyncio.Event()

    async def rebuild():
        await never.wait()

    for k in ("a", "b", "c"):
        assert front.schedule(k, rebuild)
    await asyncio.sleep(0)
    tasks = list(swr._tasks.values())
    assert len(tasks) == 3
    await swr.shutdown_revalidations(timeout=1.0)
    assert not swr._tasks
    assert all(t.cancelled() for t in tasks)


def test_with_build_time_stamps_in_place_and_keeps_identity():
    from app.schemas.holders import HoldersResponse

    resp = HoldersResponse(symbol="T")
    out = swr.with_build_time(resp, degraded=["Insider trading"])
    assert out is resp
    assert resp.as_of and resp.degraded == ["Insider trading"]
    assert swr.parse_cached_at(resp.as_of) is not None
    plain = object()
    assert swr.with_build_time(plain) is plain


def test_read_cache_row_never_serves_a_row_without_a_build_time():
    class _T:
        def __init__(self, rows): self.rows = rows
        def table(self, _): return self
        def select(self, *_a): return self
        def eq(self, *_a): return self
        def limit(self, *_a): return self
        def execute(self):
            from types import SimpleNamespace
            return SimpleNamespace(data=self.rows)

    kw = dict(service="t", table="x_cache", columns="response_json, cached_at", ticker="T",
              decode=lambda entry, at: _Val())
    assert swr.read_cache_row_sync(_T([{"response_json": {}}]), **kw) is None
    assert swr.read_cache_row_sync(_T([{"response_json": {}, "cached_at": "nope"}]), **kw) is None
    got = swr.read_cache_row_sync(
        _T([{"response_json": {}, "cached_at": "2026-12-01T00:00:00+00:00",
             "next_earnings_date": "2027-01-28"}]), **kw)
    assert got.next_earnings == "2027-01-28" and got.cached_at.tzinfo is not None

    class _Raise(_T):
        def execute(self): raise RuntimeError("down")

    assert swr.read_cache_row_sync(_Raise([]), **kw) is None


# ═══ 3. Service wiring ═══════════════════════════════════════════════════════

class _Table:
    """A Supabase table double: records the read chain, returns ``rows``."""

    def __init__(self, rows):
        self.rows = rows
        self.calls: List[tuple] = []
        self.upserts: List[Any] = []

    def table(self, name):
        self.calls.append(("table", name))
        return self

    def select(self, *a, **k):
        self.calls.append(("select",) + a)
        return self

    def eq(self, *a, **k):
        self.calls.append(("eq",) + a)
        return self

    def gte(self, *a, **k):
        self.calls.append(("gte",) + a)
        return self

    def limit(self, *a, **k):
        self.calls.append(("limit",) + a)
        return self

    def upsert(self, payload, **k):
        self.upserts.append(payload)
        return self

    def execute(self):
        from types import SimpleNamespace
        return SimpleNamespace(data=self.rows)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


@pytest.fixture
def pp(monkeypatch):
    from app.schemas.profit_power import ProfitPowerResponse
    from app.services import profit_power_service as m

    monkeypatch.setattr(m, "_cache", {})
    monkeypatch.setattr(m, "_inflight", {})
    m._SWR.memo_clear()
    built: List[str] = []
    gate = {"event": None}

    async def fake_build(self, ticker):
        if gate["event"] is not None:
            await gate["event"].wait()
        built.append(ticker)
        return ProfitPowerResponse(symbol=ticker, annual=[], quarterly=[]), "2099-01-01", []

    monkeypatch.setattr(m.ProfitPowerService, "_build_profit_power", fake_build)
    monkeypatch.setattr(m.ProfitPowerService, "_upsert_supabase_cache_safe",
                        lambda self, *a, **k: None)
    svc = m.ProfitPowerService.__new__(m.ProfitPowerService)
    stored = {**ProfitPowerResponse(symbol="OLD", annual=[], quarterly=[]).model_dump(),
              m._VERSION_KEY: m._PP_PAYLOAD_VERSION}
    svc.supabase = _Table([{
        "response_json": stored,
        "cached_at": _iso(datetime.now(timezone.utc) - timedelta(days=3)),
        "next_earnings_date": "2099-01-01",
    }])
    yield m, svc, built, gate
    m._SWR.memo_clear()


@pytest.mark.asyncio
async def test_profit_power_serves_the_stale_row_only_to_the_opted_in_caller(pp):
    m, svc, built, gate = pp
    gate["event"] = asyncio.Event()

    stale = await svc.get_profit_power("TEST", allow_stale=True)
    assert stale.symbol == "OLD", "the stored row, served at once"
    assert stale.as_of is not None and swr.parse_cached_at(stale.as_of) < \
        datetime.now(timezone.utc) - timedelta(days=2), "as_of = the row's cached_at"
    assert "profit_power:TEST" not in m._cache, "a stale value never enters Tier 1"

    # a strict caller (a report, a snapshot) joins the background rebuild — never the row
    strict = asyncio.ensure_future(svc.get_profit_power("TEST"))
    await asyncio.sleep(0.01)
    assert not strict.done()
    gate["event"].set()
    fresh = await strict
    await _drain()
    assert fresh.symbol == "TEST" and built == ["TEST"], "ONE build: the strict caller joined"
    assert fresh.as_of is not None
    assert m._cache["profit_power:TEST"][1] is fresh
    # once rebuilt, the opted-in caller gets the fresh build from Tier 1
    assert (await svc.get_profit_power("TEST", allow_stale=True)) is fresh


@pytest.mark.asyncio
async def test_profit_power_strict_caller_never_sees_the_stale_row(pp):
    m, svc, built, _gate = pp
    fresh = await svc.get_profit_power("TEST")
    assert fresh.symbol == "TEST" and built == ["TEST"]
    assert m._SWR.memo_get("profit_power:TEST") is None


@pytest.mark.asyncio
async def test_profit_power_a_degraded_tier1_build_gives_way_to_a_good_stored_row(pp):
    from app.schemas.profit_power import ProfitPowerResponse

    m, svc, built, _gate = pp
    bad = ProfitPowerResponse(symbol="BAD", annual=[], quarterly=[], degraded=["income"])
    m._cache_set("profit_power:TEST", bad)
    assert (await svc.get_profit_power("TEST")) is bad, "strict: unchanged"
    got = await svc.get_profit_power("TEST", allow_stale=True)
    assert got.symbol == "OLD"
    await _drain()


@pytest.mark.asyncio
async def test_profit_power_the_rebuild_looks_past_a_degraded_tier1_build(pp):
    """Review B4: with a degraded Tier-1 build, the background rebuild (the strict getter)
    returned that build at once — no FMP call, its cooldown spent, the stale row served for
    minutes with no attempt. It now looks past it and really rebuilds."""
    from app.schemas.profit_power import ProfitPowerResponse

    m, svc, built, _gate = pp
    bad = ProfitPowerResponse(symbol="BAD", annual=[], quarterly=[], degraded=["income"])
    m._cache_set("profit_power:TEST", bad)
    got = await svc.get_profit_power("TEST", allow_stale=True)
    assert got.symbol == "OLD"
    await _drain()
    assert built == ["TEST"], "the background rebuild fetched"
    assert m._cache["profit_power:TEST"][1].symbol == "TEST", "the good build replaced it"
    assert (await svc.get_profit_power("TEST")).symbol == "TEST"


@pytest.mark.asyncio
async def test_holders_the_rebuild_looks_past_a_degraded_tier1_build(holders):
    from app.schemas.holders import HoldersResponse

    m, svc, built = holders
    m._cache_set("holders:TEST", m._HoldersEntry(HoldersResponse(symbol="BAD"), ("insider",)))
    resp, status = await svc.get_holders_with_status("TEST", allow_stale=True)
    assert resp.symbol == "OLD" and status == [m.STALE_ROW_STATUS]
    await _drain()
    assert built == ["TEST"]
    assert m._cache["holders:TEST"][1].result.symbol == "TEST"


@pytest.mark.asyncio
async def test_growth_the_rebuild_looks_past_a_degraded_tier1_build(monkeypatch):
    from app.schemas.growth import GrowthResponse
    from app.services import growth_service as m

    monkeypatch.setattr(m, "_cache", {})
    monkeypatch.setattr(m, "_inflight", {})
    monkeypatch.setattr(m, "_degraded_by_key", {})
    built: List[str] = []

    async def fake_build(self, ticker):
        built.append(ticker)
        return GrowthResponse.model_validate({"symbol": ticker, "eps_annual": [], "eps_quarterly": [],
                                        "revenue_annual": [], "revenue_quarterly": []}), []

    monkeypatch.setattr(m.GrowthService, "_build_growth", fake_build)
    monkeypatch.setattr(m.GrowthService, "_check_supabase_cache", lambda self, t: None)
    monkeypatch.setattr(m.GrowthService, "_next_earnings_date_safe",
                        lambda self, t: "2099-01-01")
    monkeypatch.setattr(m.GrowthService, "_upsert_supabase_cache_safe",
                        lambda self, *a, **k: None)
    svc = m.GrowthService.__new__(m.GrowthService)

    bad = GrowthResponse.model_validate({"symbol": "BAD", "eps_annual": [], "eps_quarterly": [],
                                        "revenue_annual": [], "revenue_quarterly": []})
    m._cache_set("growth:TEST", bad)
    m._note_degraded("growth:TEST", ["income"])
    resp = await svc._swr_rebuild("TEST")
    assert built == ["TEST"] and resp.symbol == "TEST" and resp.degraded == []


@pytest.mark.parametrize("module,key,value", [
    # a fund's empty Signal of Confidence build — its standing answer
    ("signal_of_confidence_service", "signal_of_confidence:T",
     "soc_fund"),
    # the "no revenue data at all" card
    ("revenue_breakdown_service", "rev_breakdown:T", "rev_placeholder"),
    # a fund's `no_metrics` health check
    ("health_check_service", "health_check:T", "hc_fund"),
])
@pytest.mark.asyncio
async def test_a_permanent_answer_in_tier1_is_served_without_a_supabase_read(module, key, value):
    """Review B4: the opted-in Tier-1 bypass fired for a fund's / placeholder answer too, so
    every route request skipped Tier 1 and read Supabase (twice past 24 h) for the very same
    object. Only a FAILED build is looked past now; the permanent answer is still never
    stale-served (`is_degraded` keeps covering it)."""
    import importlib
    from types import SimpleNamespace

    m = importlib.import_module(f"app.services.{module}")
    doubles = {
        "soc_fund": SimpleNamespace(degraded=None, data_points=[]),
        "rev_placeholder": SimpleNamespace(
            degraded=None, reported_revenue=None,
            revenue_sources=[SimpleNamespace(name=getattr(m, "_TOTAL_REVENUE_NAME", ""),
                                             value=0.0)],
        ),
        "hc_fund": SimpleNamespace(degraded=["no_metrics"], metrics=[]),
    }
    v = doubles[value]
    assert m._SWR.policy.is_degraded(v), "never stale-served"
    assert not m._SWR.policy.bypasses_tier1(v), "but never looked past in Tier 1"
    # …while a FAILED build still is
    assert m._SWR.policy.bypasses_tier1(SimpleNamespace(degraded=["income"], metrics=[1],
                                                        data_points=[1]))
    saved = dict(m._cache)
    try:
        m._cache.clear()
        m._cache_set(key, v)
        cls = {"signal_of_confidence_service": "SignalOfConfidenceService",
               "revenue_breakdown_service": "RevenueBreakdownService",
               "health_check_service": "HealthCheckService"}[module]
        getter = {"signal_of_confidence_service": "get_signal_of_confidence",
                  "revenue_breakdown_service": "get_revenue_breakdown",
                  "health_check_service": "get_health_check"}[module]
        svc = getattr(m, cls).__new__(getattr(m, cls))
        svc.supabase = _Table([])
        assert (await getattr(svc, getter)("T", allow_stale=True)) is v
        assert svc.supabase.calls == [], "no Supabase read for a Tier-1 permanent answer"
    finally:
        m._cache.clear()
        m._cache.update(saved)


@pytest.mark.asyncio
async def test_profit_power_an_expired_row_blocks_on_the_build(pp):
    m, svc, built, _gate = pp
    svc.supabase.rows[0]["cached_at"] = _iso(datetime.now(timezone.utc) - timedelta(days=8))
    got = await svc.get_profit_power("TEST", allow_stale=True)
    assert got.symbol == "TEST" and built == ["TEST"]


@pytest.fixture
def holders(monkeypatch):
    from app.schemas.holders import HoldersResponse
    from app.services import holders_service as m

    monkeypatch.setattr(m, "_cache", {})
    monkeypatch.setattr(m, "_inflight", {})
    m._SWR.memo_clear()
    built: List[str] = []

    async def fake_build(self, ticker):
        built.append(ticker)
        return HoldersResponse(symbol=ticker), []

    monkeypatch.setattr(m.HoldersService, "_build_holders", fake_build)
    monkeypatch.setattr(m.HoldersService, "_upsert_supabase_cache_safe",
                        lambda self, *a, **k: None)
    svc = m.HoldersService.__new__(m.HoldersService)
    stored = {**HoldersResponse(symbol="OLD").model_dump(),
              m._VERSION_KEY: m._HOLDERS_PAYLOAD_VERSION}
    # 30 h old, inside the current 13F epoch unless one turned over in the last 30 h
    at = datetime.now(timezone.utc) - timedelta(hours=30)
    if latest_filed_13f_quarter(at) != latest_filed_13f_quarter():
        pytest.skip("a 13F filing epoch turned over in the last 30 h")
    svc.supabase = _Table([{"response_json": stored, "cached_at": _iso(at)}])
    yield m, svc, built
    m._SWR.memo_clear()


@pytest.mark.asyncio
async def test_holders_stale_serve_reports_its_status_and_stays_out_of_tier1(holders):
    m, svc, built = holders
    resp, status = await svc.get_holders_with_status("TEST", allow_stale=True)
    assert resp.symbol == "OLD" and status == [m.STALE_ROW_STATUS]
    assert resp.degraded == [] and resp.as_of
    assert "holders:TEST" not in m._cache
    await _drain()
    assert built == ["TEST"], "rebuilt in the background"
    assert m._cache["holders:TEST"][1].result.symbol == "TEST"


@pytest.mark.asyncio
async def test_holders_force_refresh_wins_quietly_over_allow_stale(holders):
    m, svc, built = holders
    resp, status = await svc.get_holders_with_status(
        "TEST", force_refresh=True, allow_stale=True,
    )
    assert resp.symbol == "TEST" and status == [] and built == ["TEST"]
    assert m._SWR.memo_get("holders:TEST") is None


@pytest.mark.asyncio
async def test_holders_strict_callers_never_see_the_stale_row(holders):
    m, svc, built = holders
    resp = await svc.get_holders("TEST")
    assert resp.symbol == "TEST" and built == ["TEST"]
    gated = await svc.get_holders_for_tier("TEST", "free")
    assert gated.symbol == "TEST"


@pytest.mark.asyncio
async def test_holders_route_path_threads_allow_stale(holders):
    m, svc, built = holders
    resp = await svc.get_holders_for_tier("TEST", "pro", allow_stale=True)
    assert resp.symbol == "OLD"
    await _drain()


def _snapshot_with_holders(monkeypatch, status):
    """A snapshot service over a holders double answering ``status``; returns
    ``(oss, svc, asked)`` — ``asked`` records each holders call's keywords."""
    from app.schemas.holders import HoldersResponse
    from app.services import holders_service as hs
    from app.services import ownership_snapshot_service as oss

    asked: List[dict] = []

    class _Holders:
        async def get_holders_with_status(self, ticker, **kw):
            asked.append(kw)
            stale = kw.get("allow_stale") is True and status == "stale"
            return HoldersResponse(symbol=ticker), ([hs.STALE_ROW_STATUS] if stale else [])

    monkeypatch.setattr(hs, "get_holders_service", lambda: _Holders())
    monkeypatch.setattr(oss, "_cache", {})
    monkeypatch.setattr(oss, "_short_ttl", {})
    monkeypatch.setattr(oss, "_inflight", {})
    svc = object.__new__(oss.OwnershipSnapshotService)
    svc.supabase = _Table([])
    return oss, svc, asked


@pytest.mark.asyncio
async def test_the_ownership_snapshot_never_persists_a_stale_holders_result(monkeypatch):
    oss, svc, asked = _snapshot_with_holders(monkeypatch, "stale")
    stale = await svc.get_ownership_snapshot("NYAX", allow_stale=True)
    await asyncio.sleep(0.05)   # a run_in_executor upsert would have landed
    assert asked == [{"allow_stale": True}]
    assert svc.supabase.upserts == [], "a stale-derived snapshot must never be pinned for 24 h"
    # under its OWN key, for a minute — never the shared key a strict caller reads
    assert list(oss._cache) == [oss._stale_key("NYAX")]
    assert oss._short_ttl[oss._stale_key("NYAX")] == oss._STALE_HOLDERS_CACHE_TTL == 60
    assert not oss._inflight
    # the next opted-in read within the minute is a memory hit (no second holders call)
    assert (await svc.get_ownership_snapshot("NYAX", allow_stale=True)) is stale
    assert len(asked) == 1
    # a later complete build at the shared key keeps the normal TTL
    oss._cache_set("ownership_snapshot:NYAX", "x")
    assert "ownership_snapshot:NYAX" not in oss._short_ttl


@pytest.mark.asyncio
async def test_a_strict_snapshot_caller_never_gets_a_stale_derived_snapshot(monkeypatch):
    """Review B4: chat's ownership tool calls `get_ownership_snapshot(ticker)`. It must ask
    holders strictly and never read the stale key the overview's opt-in wrote."""
    oss, svc, asked = _snapshot_with_holders(monkeypatch, "stale")
    stale = await svc.get_ownership_snapshot("NYAX", allow_stale=True)
    asked.clear()
    strict = await svc.get_ownership_snapshot("NYAX")
    assert strict is not stale, "the stale key is never read by a strict caller"
    assert asked == [{}], "the strict leader asks holders with the call it always made"
    await asyncio.sleep(0.05)
    assert len(svc.supabase.upserts) == 1, "a complete strict build is persisted as before"


@pytest.mark.asyncio
async def test_an_opted_in_snapshot_with_a_real_holders_build_takes_the_strict_path(monkeypatch):
    oss, svc, asked = _snapshot_with_holders(monkeypatch, "fresh")
    got = await svc.get_ownership_snapshot("NYAX", allow_stale=True)
    await asyncio.sleep(0.05)
    assert asked == [{"allow_stale": True}, {}]
    assert oss._cache["ownership_snapshot:NYAX"][1] is got
    assert oss._stale_key("NYAX") not in oss._cache
    assert len(svc.supabase.upserts) == 1


def test_the_snapshot_and_holders_agree_on_the_stale_status():
    from app.services import holders_service as hs
    from app.services import ownership_snapshot_service as oss

    assert oss._STALE_HOLDERS == hs.STALE_ROW_STATUS


# The seven sections: the SWR read must be the strict read (same table, same columns, same
# filters) — only the freshness gate may differ.
_SECTIONS = [
    ("profit_power_service", "ProfitPowerService", KIND_STATEMENT),
    ("growth_service", "GrowthService", KIND_STATEMENT),
    ("revenue_breakdown_service", "RevenueBreakdownService", KIND_STATEMENT),
    ("earnings_service", "EarningsService", KIND_PRICED),
    ("health_check_service", "HealthCheckService", KIND_PRICED),
    ("signal_of_confidence_service", "SignalOfConfidenceService", KIND_PRICED),
    ("holders_service", "HoldersService", KIND_HOLDERS),
]


@pytest.mark.parametrize("module,cls,kind", _SECTIONS)
def test_each_section_reads_the_same_row_both_ways(module, cls, kind):
    import importlib

    m = importlib.import_module(f"app.services.{module}")
    assert m._SWR.policy.kind == kind
    assert m._SWR._inflight is m._inflight, "the SWR front must see the service's own builds"
    svc = getattr(m, cls).__new__(getattr(m, cls))
    row = {"response_json": {"symbol": "T"},
           "cached_at": _iso(datetime.now(timezone.utc) - timedelta(days=2)),
           "next_earnings_date": None}
    strict, stale = _Table([dict(row)]), _Table([dict(row)])
    svc.supabase = strict
    svc._check_supabase_cache("T")
    svc.supabase = stale
    svc._read_cache_row("T")
    first_read = lambda calls: calls[: next(  # noqa: E731
        (i for i, c in enumerate(calls[1:], 1) if c[0] == "table"), len(calls))]
    assert first_read(stale.calls) == first_read(strict.calls)


@pytest.mark.parametrize("module,cls,kind", _SECTIONS)
def test_each_getter_takes_allow_stale_keyword_only_defaulting_off(module, cls, kind):
    import importlib
    import inspect

    m = importlib.import_module(f"app.services.{module}")
    getter = {
        "ProfitPowerService": "get_profit_power", "GrowthService": "get_growth",
        "RevenueBreakdownService": "get_revenue_breakdown", "EarningsService": "get_earnings",
        "HealthCheckService": "get_health_check",
        "SignalOfConfidenceService": "get_signal_of_confidence",
        "HoldersService": "get_holders_for_tier",
    }[cls]
    p = inspect.signature(getattr(getattr(m, cls), getter)).parameters["allow_stale"]
    assert p.kind is inspect.Parameter.KEYWORD_ONLY and p.default is False


def test_only_the_detail_routes_opt_in():
    """`allow_stale=True` appears in the seven detail routes and the ownership snapshot only."""
    hits = {}
    for path in (_BACKEND / "app").rglob("*.py"):
        if path.name == "_stale_while_revalidate.py":
            continue
        with warnings.catch_warnings():   # another module's escape sequences are not ours
            warnings.simplefilter("ignore", DeprecationWarning)
            tree = ast.parse(path.read_text())
        n = sum(
            1 for node in ast.walk(tree)
            if isinstance(node, ast.keyword) and node.arg == "allow_stale"
            and isinstance(node.value, ast.Constant) and node.value.value is True
        )
        if n:
            hits[str(path.relative_to(_BACKEND / "app"))] = n
    # holders/growth forward the opt-in to their own inner getter (conditional, strict
    # callers keep the call they always made)
    # ownership_snapshot: its opt-in branch + `_compute_with_status`'s conditional forward.
    # stock_overview_service: the overview's ownership leg asks the snapshot with the opt-in.
    # The seven detail routes opt in only for an app that caps a stale body (`as_of`), so
    # they pass `_detail_allow_stale()`, never a literal True (counted below).
    assert hits == {
        "services/stock_overview_service.py": 1,
        "services/ownership_snapshot_service.py": 2,
        "services/holders_service.py": 2,
        "services/growth_service.py": 1,
    }, hits
    tree = ast.parse((_BACKEND / "app/api/v1/endpoints/stocks.py").read_text())
    gated = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.keyword) and node.arg == "allow_stale"
    ]
    assert len(gated) == 7 and all(
        isinstance(k.value, ast.Call) and getattr(k.value.func, "id", None) == "_detail_allow_stale"
        for k in gated
    ), [ast.dump(k.value) for k in gated]


def test_the_lifespan_drains_rebuilds_before_closing_the_fmp_client():
    src = (_BACKEND / "app/main.py").read_text()
    drain = src.find("await shutdown_revalidations(")
    close = src.find("close_fmp_client()", drain if drain >= 0 else 0)
    assert drain >= 0, "the lifespan must cancel SWR rebuilds"
    assert close > drain, "…before the FMP client closes"


# ═══ 4. The contract ═════════════════════════════════════════════════════════

_RESPONSES = [
    ("app.schemas.earnings", "EarningsResponse"),
    ("app.schemas.growth", "GrowthResponse"),
    ("app.schemas.profit_power", "ProfitPowerResponse"),
    ("app.schemas.revenue_breakdown", "RevenueBreakdownResponse"),
    ("app.schemas.health_check", "HealthCheckResponse"),
    ("app.schemas.signal_of_confidence", "SignalOfConfidenceResponse"),
    ("app.schemas.holders", "HoldersResponse"),
]


@pytest.mark.parametrize("module,name", _RESPONSES)
def test_as_of_is_optional_and_defaults_to_none(module, name):
    import importlib

    model = getattr(importlib.import_module(module), name)
    field = model.model_fields["as_of"]
    assert not field.is_required() and field.default is None


def test_holders_degraded_is_optional_and_defaults_to_none():
    from app.schemas.holders import HoldersResponse

    field = HoldersResponse.model_fields["degraded"]
    assert not field.is_required() and field.default is None
    # an old stored payload (no as_of, no degraded) still validates
    old = HoldersResponse.model_validate({"symbol": "T"})
    assert old.as_of is None and old.degraded is None


def test_an_old_payload_without_as_of_still_validates():
    from app.schemas.profit_power import ProfitPowerResponse

    r = ProfitPowerResponse.model_validate({"symbol": "T", "annual": [], "quarterly": []})
    assert r.as_of is None
    assert "as_of" in r.model_dump()


def test_a_report_never_freezes_a_sections_as_of():
    """A paid report freezes its Growth and Profit Power charts for good; the section row's
    build time (`as_of`) is not the report's time, so both dumps leave it out. AST over the
    collector, so a comment naming `as_of` cannot satisfy it."""
    src = (_BACKEND / "app/services/agents/ticker_report_data_collector.py").read_text()
    tree = ast.parse(src)
    found = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "model_dump"):
            continue
        owner = node.func.value
        name = getattr(owner, "attr", "")
        if name not in ("growth_chart", "profit_power"):
            continue
        excl = [k.value for k in node.keywords if k.arg == "exclude"]
        found[name] = bool(excl) and "as_of" in ast.unparse(excl[0])
    assert found == {"growth_chart": True, "profit_power": True}, found


# ═══ 5. Review fixes (2026-12-03) ════════════════════════════════════════════

def _reads(table: "_Table") -> int:
    """Supabase queries a `_Table` double answered (one ``table(...)`` call each)."""
    return sum(1 for c in table.calls if c[0] == "table")


@pytest.mark.asyncio
async def test_profit_power_a_stale_request_reads_supabase_once_and_the_rebuild_never(pp):
    """Findings 2/11: a stale request selected the (large) row twice — the strict read, then
    the SWR read — and its background rebuild a third time. One read now: the SWR read
    decodes the strict download (`Tier2Probe`), the memo answers the next request, and the
    rebuild skips Tier 2 (its caller just found the row not fresh)."""
    m, svc, built, gate = pp
    gate["event"] = asyncio.Event()
    got = await svc.get_profit_power("TEST", allow_stale=True)
    assert got.symbol == "OLD"
    assert _reads(svc.supabase) == 1, svc.supabase.calls
    again = await svc.get_profit_power("TEST", allow_stale=True)
    assert again.symbol == "OLD" and _reads(svc.supabase) == 1, "the memo answers, no read"
    gate["event"].set()
    await _drain()
    assert built == ["TEST"]
    assert _reads(svc.supabase) == 1, "the background rebuild made no Tier-2 read"


@pytest.mark.asyncio
async def test_holders_a_stale_request_reads_supabase_once(holders):
    m, svc, built = holders
    resp, status = await svc.get_holders_with_status("TEST", allow_stale=True)
    assert resp.symbol == "OLD" and status == [m.STALE_ROW_STATUS]
    await _drain()
    assert built == ["TEST"]
    assert _reads(svc.supabase) == 1, svc.supabase.calls


@pytest.mark.asyncio
async def test_holders_an_unservable_row_is_read_once_before_the_blocking_build(holders):
    """Finding 2: strict read + SWR read + the leader's own Tier-2 read = three selects of
    one row before a cold build. The leader now skips what this caller just read."""
    m, svc, built = holders
    svc.supabase.rows[0]["cached_at"] = _iso(datetime.now(timezone.utc) - timedelta(days=40))
    resp, status = await svc.get_holders_with_status("TEST", allow_stale=True)
    assert resp.symbol == "TEST" and status == [] and built == ["TEST"]
    assert _reads(svc.supabase) == 1, svc.supabase.calls


@pytest.mark.asyncio
async def test_a_degraded_tier1_build_over_an_expired_row_stops_reading_supabase(pp):
    """Finding 12: every opted-in request read Supabase (twice) for a row it had just found
    unservable, because a degraded Tier-1 build is looked past. Within the memo minute the
    degraded build is answered with no read."""
    from app.schemas.profit_power import ProfitPowerResponse

    m, svc, built, _gate = pp
    svc.supabase.rows[0]["cached_at"] = _iso(datetime.now(timezone.utc) - timedelta(days=8))
    bad = ProfitPowerResponse(symbol="BAD", annual=[], quarterly=[], degraded=["income"])
    m._cache_set("profit_power:TEST", bad)
    assert (await svc.get_profit_power("TEST", allow_stale=True)) is bad
    assert _reads(svc.supabase) == 1
    for _ in range(3):
        assert (await svc.get_profit_power("TEST", allow_stale=True)) is bad
    assert _reads(svc.supabase) == 1, "no further read within the minute"
    assert built == [], "an expired row schedules no background rebuild"


@pytest.mark.asyncio
async def test_a_negative_memo_needs_a_degraded_tier1_build_and_gives_way_to_a_rebuild():
    front = _front()
    row = _row(datetime.now(timezone.utc) - timedelta(days=9))     # expired

    async def rebuild():
        return _Val()

    assert await front.serve("k", _reader(row), rebuild) is None
    assert front.recently_expired("k")
    front.memo_put("k", _row(datetime.now(timezone.utc) - timedelta(days=2)))
    assert not front.recently_expired("k"), "a served row clears the note"


@pytest.mark.asyncio
async def test_holders_a_forced_rebuild_in_flight_counts_as_building(holders):
    """Finding 3: a forced holders rebuild runs under `holders-rebuild:T`, not the cache key,
    so a stale serve meanwhile scheduled a SECOND full holders build."""
    m, svc, built = holders
    m._inflight["holders-rebuild:TEST"] = asyncio.get_running_loop().create_future()
    assert m._SWR.is_building("holders:TEST")
    resp, status = await svc.get_holders_with_status("TEST", allow_stale=True)
    assert resp.symbol == "OLD" and status == [m.STALE_ROW_STATUS]
    await _drain()
    assert built == [], "no second build beside the forced one"
    m._inflight.clear()


@pytest.mark.asyncio
async def test_a_row_older_than_a_build_already_handed_out_is_never_served_again():
    """Finding 6: a clean rebuild served from memory but never persisted (no report-day
    bound, a failed upsert) left the old row in Supabase; once Tier 1 let the build go, the
    next request served the OLDER row. The front remembers the build time per key."""
    front = _front()
    old = _row(datetime.now(timezone.utc) - timedelta(days=3))

    async def rebuild():
        return _Val()          # no as_of: its start time is the build time

    assert await front.serve("k", _reader(old), rebuild) is old
    await _drain()
    front.memo_clear()
    assert await front.serve("k", _reader(old), rebuild) is None, "older than the rebuild"
    newer = _row(datetime.now(timezone.utc))
    assert await front.serve("k", _reader(newer), rebuild) is newer, "a newer row still serves"
    await _drain()


@pytest.mark.asyncio
async def test_a_rebuild_marker_takes_the_results_own_as_of():
    front = _front()
    old = _row(datetime.now(timezone.utc) - timedelta(days=3))
    built_at = datetime.now(timezone.utc) - timedelta(days=2)

    async def rebuild():
        v = _Val()
        v.as_of = built_at.isoformat()
        return v

    assert await front.serve("k", _reader(old), rebuild) is old
    await _drain()
    front.memo_clear()
    assert await front.serve("k", _reader(old), rebuild) is None
    between = _row(datetime.now(timezone.utc) - timedelta(days=1))
    assert await front.serve("k", _reader(between), rebuild) is between
    await _drain()


@pytest.mark.asyncio
async def test_a_failed_or_degraded_rebuild_sets_no_marker():
    front = _front()
    old = _row(datetime.now(timezone.utc) - timedelta(days=3))

    async def degraded():
        return _Val(degraded=["income"])

    assert await front.serve("k", _reader(old), degraded) is old
    await _drain()
    assert not swr._rebuilt_at


@pytest.mark.asyncio
async def test_the_ownership_snapshot_reports_the_status_of_what_it_hands_out(monkeypatch):
    """Findings 4/7: the overview could not tell a degraded or stale-derived ownership card
    from a clean one, so it kept it 120 s and the app persisted it."""
    oss, svc, asked = _snapshot_with_holders(monkeypatch, "stale")
    snap, status = await svc.get_ownership_snapshot_with_status("NYAX", allow_stale=True)
    assert status == [oss._STALE_HOLDERS]
    again, status2 = await svc.get_ownership_snapshot_with_status("NYAX", allow_stale=True)
    assert again is snap and status2 == [oss._STALE_HOLDERS], "the stale key keeps its status"
    strict, status3 = await svc.get_ownership_snapshot_with_status("NYAX")
    assert strict is not snap and status3 == []
    _hit, status4 = await svc.get_ownership_snapshot_with_status("NYAX")
    assert status4 == [], "a Tier-1 hit reports what its build recorded"
    # a Tier-1 value with no recorded status fails closed
    oss._cache_set("ownership_snapshot:ZZZ", object())
    _v, status5 = await svc.get_ownership_snapshot_with_status("ZZZ")
    assert status5 == ["status_unknown"]


@pytest.mark.asyncio
async def test_a_stale_derived_snapshot_carries_the_holders_rows_build_time(monkeypatch):
    """Finding 7: the card's "Updated" time said today for a holders row up to 72 h old."""
    from app.schemas.holders import HoldersResponse
    from app.services import holders_service as hs
    from app.services import ownership_snapshot_service as oss

    row_at = datetime.now(timezone.utc) - timedelta(hours=40)

    class _Holders:
        async def get_holders_with_status(self, ticker, **kw):
            return (HoldersResponse(symbol=ticker, as_of=row_at.isoformat()),
                    [hs.STALE_ROW_STATUS])

    monkeypatch.setattr(hs, "get_holders_service", lambda: _Holders())
    monkeypatch.setattr(oss, "_cache", {})
    monkeypatch.setattr(oss, "_short_ttl", {})
    monkeypatch.setattr(oss, "_inflight", {})
    svc = object.__new__(oss.OwnershipSnapshotService)
    svc.supabase = _Table([])
    snap, status = await svc.get_ownership_snapshot_with_status("NYAX", allow_stale=True)
    assert status == [hs.STALE_ROW_STATUS]
    shown = swr.parse_cached_at(snap.computed_at)
    assert shown is not None and abs((shown - row_at).total_seconds()) < 2, snap.computed_at


# Finding 10: shipped apps (≤ 1.04) cache a detail body for 30 min with no notion of `as_of`,
# so a stale-served row could stay on screen far past its bound. The routes opt in only for
# an app version that caps a stale body (`ServerBuildTime.cacheCap`), failing closed.

_GATED_ROUTES = [
    ("get_earnings", "get_earnings_service", "get_earnings"),
    ("get_growth", "get_growth_service", "get_growth"),
    ("get_profit_power", "get_profit_power_service", "get_profit_power"),
    ("get_health_check", "get_health_check_service", "get_health_check"),
    ("get_revenue_breakdown", "get_revenue_breakdown_service", "get_revenue_breakdown"),
    ("get_signal_of_confidence", "get_signal_of_confidence_service", "get_signal_of_confidence"),
    ("get_holders", "get_holders_service", "get_holders_for_tier"),
]


@pytest.mark.parametrize("header,expected", [
    (None, False), ("", False), ("1.04", False), ("1.4", False), ("1.0.9", False),
    ("garbage", False), ("1.05", True), ("1.5.1", True), ("2.0", True),
])
def test_the_detail_opt_in_needs_an_app_that_caps_a_stale_body(header, expected):
    from app.api.v1.endpoints import stocks
    from app.core.client_app_version import _client_app_version, set_client_app_version

    token = _client_app_version.set(None)
    try:
        set_client_app_version(header)
        assert stocks._detail_allow_stale() is expected
    finally:
        _client_app_version.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("route,factory,method", _GATED_ROUTES)
@pytest.mark.parametrize("header,expected", [(None, False), ("1.04", False), ("1.05", True)])
async def test_each_gated_route_passes_the_version_verdict(
    monkeypatch, route, factory, method, header, expected
):
    import inspect

    from app.api.v1.endpoints import stocks
    from app.core.client_app_version import capture_client_app_version

    seen: List[Any] = []

    class _Svc:
        async def _get(self, ticker, *a, **kw):
            seen.append(kw.get("allow_stale"))
            return {"symbol": ticker}
    setattr(_Svc, method, _Svc._get)
    monkeypatch.setattr(stocks, factory, lambda: _Svc())

    fn = getattr(stocks, route)
    dep = inspect.signature(fn).parameters["_app_version"].default
    assert getattr(dep, "dependency", None) is capture_client_app_version, route
    await capture_client_app_version(header)        # what FastAPI runs for the request
    kwargs = {"user": {"id": "u-1", "tier": "pro"}} if route == "get_holders" else {}
    await fn("ORCL", **kwargs)
    assert seen == [expected], (route, header, seen)
