"""Server-side stale-while-revalidate (SWR) for the ticker detail screen's slow sections.

WHY. A cold Financials section (earnings, growth, profit power, revenue breakdown, health
check, signal of confidence) or the Holders tab rebuilds from FMP while the user waits —
seconds per section — the moment its 24 h Supabase row turns stale, even though that row is
only a day old and nothing it says has changed. This module lets the DETAIL ROUTES (and the
overview's ownership leg) serve that row at once and rebuild it in the background.

THE CONTRACT — every rule here is a way SWR could hand someone a wrong answer:

* **Opt-in per call.** A getter serves a stale row only when its caller passes
  ``allow_stale=True``; only the seven detail routes in ``endpoints/stocks.py`` and
  ``ownership_snapshot_service`` do. Every other caller (the report collector, the chat tools,
  the snapshots, marketing) keeps the strict path byte for byte.
* **A stale value never enters Tier 1.** Strict callers read each service's 5-minute in-memory
  tier, so a stale value written there would leak to them (a paid report, a 24 h snapshot
  row). Stale rows live in THIS module's bounded 60 s memo, read only by ``allow_stale`` callers.
* **The rebuild is the service's own strict getter.** The background task calls the strict
  getter, so it goes through the service's existing Tier-1 check, Supabase re-check, in-flight
  join and leader block — with every persist gate that block already has (a degraded build,
  ``CALENDAR_UNKNOWN``, an empty build is never written). A failed or degraded rebuild
  therefore never overwrites the good row, and the memo keeps serving it. The getter is
  called with the private ``_revalidate=True``, which looks past a degraded Tier-1 value
  (`SwrPolicy.bypasses_tier1`) exactly as an ``allow_stale`` caller does — otherwise the
  rebuild would return that value instantly, spend its cooldown and fetch nothing.
* **Never a degraded row, never across a reported quarter.** See `classify_row`. On a report
  day a row is served only while it is at most `REPORT_DAY_MAX_STALE` old — never longer, not
  even while a rebuild runs (review 2026-12-03: its ``as_of`` is under a day old, so the app
  cached such a pre-report body for its full 30 minutes).
* **Never older than a build already handed out.** A clean background rebuild records its
  build time per key (`_rebuilt_at`); a stored row older than that (the rebuild was served from
  memory but never persisted — ``CALENDAR_UNKNOWN``, a failed upsert) is expired, so a section
  never jumps back to older figures once Tier 1 lets the newer build go.
* **One Supabase read per request.** The strict Tier-2 read records what it downloaded in a
  `Tier2Probe`, and the stale read decodes THAT entry instead of selecting the row again; the
  memo is consulted before any read; a recent "expired" verdict (`recently_expired`) lets a
  caller holding a degraded Tier-1 build skip the read altogether.
* **Bounded.** At most ``REVALIDATE_MAX_CONCURRENT`` rebuilds run at once (the FMP pool has 20
  connections shared with every user's fan-out), at most ``REVALIDATE_MAX_PENDING`` wait, one
  per key, and a key is not rebuilt again within ``REVALIDATE_COOLDOWN_S`` of its last start.
  Tasks are held strongly in a module registry and cancelled by `shutdown_revalidations` in the
  lifespan teardown, BEFORE the FMP client closes.

Logs: ``[swr-serve]``, ``[swr-expired]``, ``[swr-revalidate-done]``, ``[swr-revalidate-failed]``
and ``[swr-revalidate-skipped]``, each with ``service=``, ``key=``, ``age=`` and ``reason=``.
"""

from __future__ import annotations

import asyncio
import enum
import logging
import time
import weakref
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, Hashable, Optional, Tuple

from app.services._earnings_common import earnings_stamp_day

logger = logging.getLogger(__name__)


# ── Bounds ────────────────────────────────────────────────────────
#: The strict tier's own freshness: a row this young (and before its report day) is FRESH.
FRESH_TTL = timedelta(hours=24)
#: Statement-only sections (profit power, growth, revenue breakdown): their numbers change
#: only when a company files, and a filing comes with an earnings date (the report-day rule).
STATEMENT_MAX_STALE = timedelta(days=7)
#: Holders: 13F aggregates move only per filing epoch, insider / congress rows daily.
HOLDERS_MAX_STALE = timedelta(hours=72)
#: On report day a row built on / after the stamp is served only this young …
REPORT_DAY_MAX_STALE = timedelta(minutes=15)
#: … and a ``cached_at`` further than this in the future is a bad clock or a bad row.
FUTURE_SKEW = timedelta(minutes=5)
#: An earnings-bound row stamped "no pending announcement" (None) carries no report-day
#: bound at all: a report FMP announced after the build would pass unseen. Its stale window
#: is therefore shorter than the section's own.
UNSTAMPED_MAX_STALE = timedelta(hours=72)

REVALIDATE_COOLDOWN_S = 300.0
REVALIDATE_MAX_CONCURRENT = 2
REVALIDATE_MAX_PENDING = 32
STALE_MEMO_TTL_S = 60.0
STALE_MEMO_MAX = 512
#: The memo bound for a section whose payload is large (holders: hundreds of KB, its Tier 1
#: capped at 256; earnings: six years of daily closes).
STALE_MEMO_MAX_LARGE = 128
#: Bound on the per-key "last started" stamps (pruned past the cooldown first).
_LAST_STARTED_MAX = 4096

#: Staleness families (`SwrPolicy.kind`).
KIND_STATEMENT = "statement"
KIND_PRICED = "priced"
KIND_HOLDERS = "holders"
_KINDS = (KIND_STATEMENT, KIND_PRICED, KIND_HOLDERS)


class RowState(enum.Enum):
    FRESH = "fresh"
    STALE = "stale"
    EXPIRED = "expired"


@dataclass(frozen=True)
class CachedRow:
    """A Supabase row that passed every CONTENT gate of its service (payload version, degraded
    marker, fund shape, one-sided 13F …) but NO freshness gate."""

    value: Any
    cached_at: datetime
    next_earnings: Optional[str] = None


@dataclass(frozen=True)
class SwrPolicy:
    service: str
    kind: str
    #: True for a value that must never be stale-served — and for a rebuild result that did
    #: not replace the row (the memo then keeps serving the good stale row).
    is_degraded: Callable[[Any], bool]
    #: Statement and priced sections carry a ``next_earnings_date``; holders does not.
    earnings_bound: bool = True
    #: Holders only: a row from another 13F filing epoch is never stale-served.
    filing_epoch: Optional[Callable[[datetime], Hashable]] = None
    fresh_ttl: timedelta = FRESH_TTL
    #: The stale memo's entry bound (`STALE_MEMO_MAX_LARGE` for a large payload).
    memo_max: int = STALE_MEMO_MAX
    #: Which Tier-1 values an ``allow_stale`` caller (and the background rebuild) looks past
    #: to the stored row: a TRANSIENT failure only (the build's ``degraded`` list). Defaults
    #: to `is_degraded`; a section whose `is_degraded` also covers a PERMANENT answer (a
    #: fund's empty build, a placeholder card) narrows it, so that answer keeps its Tier-1 hit.
    tier1_bypass: Optional[Callable[[Any], bool]] = None

    def __post_init__(self) -> None:
        if self.kind not in _KINDS:
            raise ValueError(f"unknown SWR kind {self.kind!r}")
        if self.memo_max < 1:
            raise ValueError(f"memo_max must be positive, got {self.memo_max!r}")

    def bypasses_tier1(self, value: Any) -> bool:
        """True for a Tier-1 value an ``allow_stale`` caller / a rebuild should look past."""
        check = self.tier1_bypass or self.is_degraded
        return bool(check(value))


def parse_cached_at(value: Any) -> Optional[datetime]:
    """A ``cached_at`` column value as an aware UTC datetime, or None when unreadable."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:  # defensive: the columns are timestamptz
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_utc(dt: datetime) -> str:
    """The ISO-8601 ``as_of`` string of a build time (a naive time is read as UTC, as the
    timestamptz columns are)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def now_iso() -> str:
    return iso_utc(datetime.now(timezone.utc))


def with_build_time(value: Any, as_of: Optional[str] = None, **extra: Any) -> Any:
    """Stamp a FRESHLY BUILT response with ``as_of`` (now, by default) plus any ``extra``
    field, IN PLACE, and return it. Call it only in a leader block, on the object its builder
    just made — before it reaches Tier 1, an in-flight future or the upsert — so nothing
    shared is mutated, and the object's identity (which `health_check_service._note_stamp`
    and the tests key on) is kept. A value that is not a Pydantic model carrying ``as_of``
    (a test double) is returned unchanged."""
    fields = getattr(type(value), "model_fields", None)
    if not isinstance(fields, dict) or "as_of" not in fields:
        return value
    setattr(value, "as_of", as_of or now_iso())
    for name, field_value in extra.items():
        if name in fields:
            setattr(value, name, field_value)
    return value


class Tier2Probe:
    """What ONE strict Tier-2 read downloaded, so the stale read that follows a strict miss
    decodes that entry instead of selecting the (large) row a second time.

    ``seen`` is True once the query ANSWERED (no row → ``entry`` None); a read that raised
    leaves it False, and the stale read then makes its own query."""

    __slots__ = ("seen", "entry")

    def __init__(self) -> None:
        self.seen = False
        self.entry: Optional[Dict[str, Any]] = None

    def record(self, data: Any) -> None:
        """Record a query's ``.data`` (a list of rows)."""
        self.seen = True
        self.entry = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else None


def note_probe(probe: Optional[Tier2Probe], data: Any) -> None:
    """`Tier2Probe.record` for an optional probe (the strict readers call it right after their
    query; a strict-only caller passes none)."""
    if probe is not None:
        probe.record(data)


def _row_from_entry(
    entry: Optional[Dict[str, Any]],
    decode: Callable[[Dict[str, Any], datetime], Any],
) -> Optional[CachedRow]:
    if not entry:
        return None
    cached_at = parse_cached_at(entry.get("cached_at"))
    if cached_at is None:
        return None
    value = decode(entry, cached_at)
    if value is None:
        return None
    return CachedRow(value=value, cached_at=cached_at, next_earnings=entry.get("next_earnings_date"))


def read_cache_row_sync(
    supabase: Any,
    *,
    service: str,
    table: str,
    columns: str,
    ticker: str,
    decode: Callable[[Dict[str, Any], datetime], Any],
    probe: Optional[Tier2Probe] = None,
) -> Optional[CachedRow]:
    """The SWR read of a service's 24 h row: the SAME query as its strict
    ``_check_supabase_cache`` and the same CONTENT gates (``decode``: version, degraded marker,
    fund shape …), but NO freshness gate — `classify_row` decides that. A row without a
    readable ``cached_at`` is never served stale. With a ``probe`` the strict read already
    answered, its entry is decoded and NO query is made. Synchronous: call via
    ``asyncio.to_thread``. Never raises."""
    try:
        if probe is not None and probe.seen:
            return _row_from_entry(probe.entry, decode)
        res = supabase.table(table).select(columns).eq("ticker", ticker).limit(1).execute()
        if not res.data:
            return None
        return _row_from_entry(res.data[0], decode)
    except Exception as e:
        logger.warning(
            "[swr-expired] service=%s key=%s reason=read_failed: %s: %s",
            service, ticker, type(e).__name__, e,
        )
        return None


def previous_close_cycle_start(now: Optional[datetime] = None) -> datetime:
    """The start of the close cycle BEFORE the current one: a priced row built on or after it
    is at most one settled close behind the live price."""
    # Lazy: ticker_report_cache pulls the report schema; keep this module import-light.
    from app.services.ticker_report_cache import current_close_cycle_start

    current = current_close_cycle_start(now)
    return current_close_cycle_start(current - timedelta(microseconds=1))


def _fmt_age(age: Optional[timedelta]) -> str:
    if age is None:
        return "?"
    return f"{age.total_seconds() / 3600:.2f}h"


def classify_row(
    row: CachedRow, policy: SwrPolicy, *, now: Optional[datetime] = None,
) -> Tuple[RowState, str]:
    """``(state, reason)`` for a stored row. "Today" is the UTC date, as every strict reader.

    1. ``cached_at`` more than `FUTURE_SKEW` ahead → EXPIRED (a bad clock is never "fresh").
    2. A degraded value → EXPIRED (never stale-served, whoever wrote it).
    3. The section's bound: statement ≤ `STATEMENT_MAX_STALE`; priced — built in the current
       or the previous close cycle (`previous_close_cycle_start`); holders ≤
       `HOLDERS_MAX_STALE`.
    4. The report-day rule (earnings-bound sections with a stamp): before the stamp's day, no
       effect. ON the stamp's day, a row built before that day → EXPIRED (it predates the
       report: the rebuild blocks, as today); a row built that day is STALE while ≤
       `REPORT_DAY_MAX_STALE` old, else EXPIRED — never longer, not even while a rebuild
       runs: such a row's ``as_of`` is under a day old, so the app would keep it its full
       Financials TTL (review 2026-12-03). AFTER the stamp's day, a row built on or before it
       → EXPIRED: the stamp is a DAY, so a row built on it may predate the release (an
       after-close report), and serving it the day after would show last quarter's numbers.
       Only a row built after the stamp's day (the calendar not yet moved on) stays
       servable, STALE by the same 15-minute rule. Never FRESH. An unreadable stamp counts as passed and its row as predating it.
       An unstamped row (None: no pending announcement) older than `UNSTAMPED_MAX_STALE` →
       EXPIRED: it has no report-day bound, so its stale window is capped.
    5. Holders: a row of another 13F filing epoch → EXPIRED.
    6. ≤ ``fresh_ttl`` → FRESH; otherwise STALE.

    FRESH ⇔ the strict readers' rule: younger than 24 h and its report day not reached.
    """
    now = now or datetime.now(timezone.utc)
    cached_at = row.cached_at
    if cached_at.tzinfo is None:
        cached_at = cached_at.replace(tzinfo=timezone.utc)
    if cached_at - now > FUTURE_SKEW:
        return RowState.EXPIRED, "future_cached_at"
    age = max(now - cached_at, timedelta(0))

    try:
        degraded = bool(policy.is_degraded(row.value))
    except Exception as e:  # an unreadable value is never served
        logger.warning(
            "[swr-expired] service=%s reason=degraded_check_failed: %s: %s",
            policy.service, type(e).__name__, e,
        )
        return RowState.EXPIRED, "degraded_check_failed"
    if degraded:
        return RowState.EXPIRED, "degraded"

    if policy.kind == KIND_STATEMENT and age > STATEMENT_MAX_STALE:
        return RowState.EXPIRED, "max_stale"
    if policy.kind == KIND_HOLDERS and age > HOLDERS_MAX_STALE:
        return RowState.EXPIRED, "max_stale"
    if policy.kind == KIND_PRICED and cached_at < previous_close_cycle_start(now):
        return RowState.EXPIRED, "close_cycle"

    if policy.earnings_bound:
        readable, stamp_day = earnings_stamp_day(row.next_earnings)
        today = now.strftime("%Y-%m-%d")
        if not readable:
            return RowState.EXPIRED, "unreadable_stamp"
        if stamp_day is None and age > UNSTAMPED_MAX_STALE:
            return RowState.EXPIRED, "unstamped_max_stale"
        if stamp_day is not None and today >= stamp_day:
            built_day = cached_at.strftime("%Y-%m-%d")
            if built_day < stamp_day or (built_day == stamp_day and today > stamp_day):
                return RowState.EXPIRED, "crossed_report"
            if age <= REPORT_DAY_MAX_STALE:
                return RowState.STALE, "report_day"
            return RowState.EXPIRED, "report_day_max_stale"

    if (
        policy.filing_epoch is not None
        and age > policy.fresh_ttl
        and policy.filing_epoch(cached_at) != policy.filing_epoch(now)
    ):
        return RowState.EXPIRED, "13f_epoch"

    if age <= policy.fresh_ttl:
        return RowState.FRESH, "fresh"
    return RowState.STALE, "aged"


# ── The registry (module level: every service shares the concurrency budget) ──
_tasks: Dict[Tuple[str, str], asyncio.Task] = {}
_last_started: Dict[Tuple[str, str], float] = {}
#: Per key, the build time of the last CLEAN background rebuild (`_on_done`). A stored row
#: older than it is never served stale: that rebuild was handed out from memory, and the row
#: it did not replace (``CALENDAR_UNKNOWN``, a failed upsert) would make the section jump back
#: to older figures once Tier 1 let the newer build go.
_rebuilt_at: Dict[Tuple[str, str], datetime] = {}
_semaphores: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)


def _semaphore() -> asyncio.Semaphore:
    """One semaphore per event loop (the test suite runs a loop per test)."""
    loop = asyncio.get_running_loop()
    sem = _semaphores.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(REVALIDATE_MAX_CONCURRENT)
        _semaphores[loop] = sem
    return sem


def _live_task(slot: Tuple[str, str]) -> Optional[asyncio.Task]:
    """The registry's task for ``slot`` when it is still running on THIS loop; a task of a
    dead loop (never finished) is dropped so it cannot pin a slot forever."""
    task = _tasks.get(slot)
    if task is None:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if task.done() or task.get_loop() is not loop:
        if task.done() or not task.get_loop().is_running():
            _tasks.pop(slot, None)
        return None
    return task


def _prune_dead_tasks() -> None:
    """Drop registered tasks whose event loop is CLOSED: they can never run or finish, and
    would otherwise count against `REVALIDATE_MAX_PENDING` forever (the test suite closes a
    loop per test; production has one loop)."""
    for slot, task in list(_tasks.items()):
        try:
            closed = task.get_loop().is_closed()
        except Exception:  # defensive: an unreadable task is not worth a slot
            closed = True
        if closed and _tasks.get(slot) is task:
            _tasks.pop(slot, None)


def pending_count() -> int:
    """Registered rebuilds that have not finished (running or waiting on the semaphore)."""
    _prune_dead_tasks()
    return sum(1 for t in list(_tasks.values()) if not t.done())


def _note_rebuilt(slot: Tuple[str, str], at: datetime) -> None:
    _rebuilt_at.pop(slot, None)
    _rebuilt_at[slot] = at
    if len(_rebuilt_at) > _LAST_STARTED_MAX:
        # Past every section's longest stale bound a marker can no longer refuse anything.
        horizon = datetime.now(timezone.utc) - STATEMENT_MAX_STALE
        for old in [k for k, v in _rebuilt_at.items() if v < horizon]:
            _rebuilt_at.pop(old, None)
        while len(_rebuilt_at) > _LAST_STARTED_MAX:
            _rebuilt_at.pop(next(iter(_rebuilt_at)), None)


def _result_build_time(result: Any) -> Optional[datetime]:
    """The ``as_of`` of a rebuild's result (a response, or holders' entry wrapping one)."""
    for candidate in (result, getattr(result, "result", None)):
        parsed = parse_cached_at(getattr(candidate, "as_of", None))
        if parsed is not None:
            return parsed
    return None


def _note_started(slot: Tuple[str, str], at: float) -> None:
    _last_started.pop(slot, None)
    _last_started[slot] = at
    if len(_last_started) > _LAST_STARTED_MAX:
        for old in [k for k, v in _last_started.items() if at - v > REVALIDATE_COOLDOWN_S]:
            _last_started.pop(old, None)
        while len(_last_started) > _LAST_STARTED_MAX:
            _last_started.pop(next(iter(_last_started)), None)


#: Every front, so `reset_for_tests` can clear their memos (weak: a test's throwaway front
#: is not kept alive by this set).
_fronts: "weakref.WeakSet[StaleWhileRevalidate]" = weakref.WeakSet()


class StaleWhileRevalidate:
    """One service's SWR front: its policy, its stale memo and its view of the registry.

    ``inflight`` is the service's own ``_inflight`` dict — or, as the services pass it, a
    zero-argument callable returning it, read at every use so a dict REBOUND on the module
    (a test's ``monkeypatch.setattr(m, "_inflight", {})``) is the one consulted. A key
    building there (a user's blocking request leading it) counts as "a rebuild is running",
    so no second one starts. ``building_keys`` maps a cache key to EVERY in-flight key that
    rebuilds it (holders' forced rebuild leads under its own key).
    """

    def __init__(
        self,
        policy: SwrPolicy,
        inflight: "Dict[str, Any] | Callable[[], Dict[str, Any]]",
        *,
        building_keys: Optional[Callable[[str], Tuple[str, ...]]] = None,
    ):
        self.policy = policy
        self._inflight_source = inflight
        self._building_keys = building_keys
        self._memo: Dict[str, Tuple[float, CachedRow]] = {}
        #: Keys whose stored row was found unservable, and when (monotonic): the negative memo.
        self._expired: Dict[str, float] = {}
        _fronts.add(self)

    @property
    def _inflight(self) -> Dict[str, Any]:
        source = self._inflight_source
        return source() if callable(source) else source

    # ── Memo ──────────────────────────────────────────────────────
    # Insertion order IS age order: `memo_put` re-inserts at the end, and nothing else
    # refreshes an entry (a memo hit does not extend its life). The services consult the
    # memo BEFORE their strict Tier-2 read (`serve_memo`), so a row being served is read from
    # Supabase at most about once a minute.
    def memo_get(self, key: str) -> Optional[CachedRow]:
        entry = self._memo.get(key)
        if entry is None:
            return None
        stored, row = entry
        if time.monotonic() - stored > STALE_MEMO_TTL_S:
            self._memo.pop(key, None)
            return None
        return row

    def memo_put(self, key: str, row: CachedRow) -> None:
        now = time.monotonic()
        self._memo.pop(key, None)
        # Reclaim expired entries first (oldest first): an entry otherwise lived until its
        # own key was read again — a crawl over many tickers kept every payload.
        while self._memo:
            oldest = next(iter(self._memo))
            if now - self._memo[oldest][0] <= STALE_MEMO_TTL_S:
                break
            self._memo.pop(oldest, None)
        self._memo[key] = (now, row)
        self._expired.pop(key, None)
        while len(self._memo) > self.policy.memo_max:
            self._memo.pop(next(iter(self._memo)), None)

    def memo_drop(self, key: str) -> None:
        self._memo.pop(key, None)

    def memo_clear(self) -> None:
        self._memo.clear()
        self._expired.clear()

    # ── Negative memo ─────────────────────────────────────────────
    def recently_expired(self, key: str) -> bool:
        """True while the stored row of ``key`` was found unservable within the memo TTL.
        A caller holding a degraded Tier-1 build answers with it WITHOUT reading Supabase
        (twice, before) for a row it already knows it cannot serve. A rebuild that lands
        clears it (`_on_done`), as does a servable row (`memo_put`)."""
        at = self._expired.get(key)
        if at is None:
            return False
        if time.monotonic() - at > STALE_MEMO_TTL_S:
            self._expired.pop(key, None)
            return False
        return True

    def _note_expired(self, key: str) -> None:
        now = time.monotonic()
        self._expired.pop(key, None)
        while self._expired:
            oldest = next(iter(self._expired))
            if now - self._expired[oldest] <= STALE_MEMO_TTL_S:
                break
            self._expired.pop(oldest, None)
        self._expired[key] = now
        while len(self._expired) > STALE_MEMO_MAX:
            self._expired.pop(next(iter(self._expired)), None)

    # ── Rebuilds ──────────────────────────────────────────────────
    def is_building(self, key: str) -> bool:
        inflight = self._inflight
        keys = self._building_keys(key) if self._building_keys is not None else (key,)
        return (
            any(k in inflight for k in keys)
            or _live_task((self.policy.service, key)) is not None
        )

    def schedule(
        self, key: str, rebuild: Callable[[], Awaitable[Any]], *, age: Optional[timedelta] = None,
    ) -> bool:
        """Start ONE background rebuild of ``key`` unless one is running, it started within
        the cooldown, or too many are pending. Never raises; returns whether it started."""
        service = self.policy.service
        slot = (service, key)
        reason = None
        if self.is_building(key):
            reason = "building"
        else:
            last = _last_started.get(slot)
            if last is not None and time.monotonic() - last < REVALIDATE_COOLDOWN_S:
                reason = "cooldown"
            elif pending_count() >= REVALIDATE_MAX_PENDING:
                reason = "pending_cap"
        if reason is not None:
            logger.info(
                "[swr-revalidate-skipped] service=%s key=%s age=%s reason=%s",
                service, key, _fmt_age(age), reason,
            )
            return False
        try:
            loop = asyncio.get_running_loop()
            task = loop.create_task(self._run(key, rebuild), name=f"swr:{service}:{key}")
        except Exception as e:  # never fail the request that only wanted to serve the row
            logger.warning(
                "[swr-revalidate-failed] service=%s key=%s age=%s reason=schedule_failed: %s: %s",
                service, key, _fmt_age(age), type(e).__name__, e,
            )
            return False
        started = time.monotonic()
        _tasks[slot] = task
        _note_started(slot, started)
        task.add_done_callback(
            lambda t, _slot=slot, _age=age, _t0=started: self._on_done(t, _slot, _age, _t0)
        )
        return True

    async def _run(self, key: str, rebuild: Callable[[], Awaitable[Any]]) -> Any:
        async with _semaphore():
            return await rebuild()

    def _on_done(
        self, task: asyncio.Task, slot: Tuple[str, str], age: Optional[timedelta], t0: float,
    ) -> None:
        if _tasks.get(slot) is task:
            _tasks.pop(slot, None)
        service, key = slot
        took = time.monotonic() - t0
        if task.cancelled():
            logger.info(
                "[swr-revalidate-failed] service=%s key=%s age=%s reason=cancelled took=%.2fs",
                service, key, _fmt_age(age), took,
            )
            return
        exc = task.exception()  # marks it retrieved: no "never retrieved" warning at GC
        if exc is not None:
            logger.warning(
                "[swr-revalidate-failed] service=%s key=%s age=%s reason=raised took=%.2fs: "
                "%s: %s — the stored row keeps being served",
                service, key, _fmt_age(age), took, type(exc).__name__, exc,
            )
            return
        try:
            degraded = bool(self.policy.is_degraded(task.result()))
        except Exception as e:
            logger.warning(
                "[swr-revalidate-failed] service=%s key=%s age=%s reason=unreadable_result: "
                "%s: %s", service, key, _fmt_age(age), type(e).__name__, e,
            )
            return
        if degraded:
            # The service's own gates refused to persist it; keep serving the good row.
            logger.warning(
                "[swr-revalidate-failed] service=%s key=%s age=%s reason=degraded took=%.2fs "
                "— the stored row keeps being served", service, key, _fmt_age(age), took,
            )
            return
        self.memo_drop(key)
        self._expired.pop(key, None)
        # The rebuild's own build time (its ``as_of``); a result carrying none counts from
        # the rebuild's start. Either way a stored row older than it is never served again.
        built = _result_build_time(task.result())
        if built is None:
            built = datetime.now(timezone.utc) - timedelta(seconds=took)
        _note_rebuilt(slot, built)
        logger.info(
            "[swr-revalidate-done] service=%s key=%s age=%s reason=rebuilt took=%.2fs",
            service, key, _fmt_age(age), took,
        )

    # ── Serving ───────────────────────────────────────────────────
    def serve_memo(
        self, key: str, rebuild: Callable[[], Awaitable[Any]],
    ) -> Optional[CachedRow]:
        """The memo's row for ``key`` when it may still be served (a background rebuild
        scheduled if due), else None. Call it BEFORE the strict Tier-2 read: a row served
        within the last minute needs no Supabase read at all. A successful rebuild drops the
        memo, and a strict leader's build sits in Tier 1, read before this."""
        row = self.memo_get(key)
        if row is None:
            return None
        return self._decide(key, row, rebuild, source="memo")

    async def serve(
        self,
        key: str,
        read_row: Callable[[], Awaitable[Optional[CachedRow]]],
        rebuild: Callable[[], Awaitable[Any]],
    ) -> Optional[CachedRow]:
        """The stored row to serve NOW (and a background rebuild scheduled), or None: no row,
        or one that may not be served — the caller then takes its strict blocking path.

        Call it only after the strict Tier-2 read MISSED: a FRESH verdict here means the two
        reads disagreed (a transient read error, a race with a writer), so it is served and
        revalidated like a STALE one rather than trusted as fresh. Pass a ``read_row`` that
        decodes the strict read's `Tier2Probe` so the row is not downloaded twice.
        """
        row = self.memo_get(key)
        if row is not None:
            return self._decide(key, row, rebuild, source="memo")
        try:
            row = await read_row()
        except Exception as e:  # the strict path still runs
            logger.warning(
                "[swr-expired] service=%s key=%s reason=read_failed: %s: %s",
                self.policy.service, key, type(e).__name__, e,
            )
            return None
        if row is None:
            self._note_expired(key)
            return None
        return self._decide(key, row, rebuild, source="db")

    def _decide(
        self, key: str, row: CachedRow, rebuild: Callable[[], Awaitable[Any]], *, source: str,
    ) -> Optional[CachedRow]:
        now = datetime.now(timezone.utc)
        state, reason = classify_row(row, self.policy, now=now)
        age = max(now - row.cached_at, timedelta(0))
        if state is RowState.FRESH:
            state, reason = RowState.STALE, "strict_miss"
        rebuilt = _rebuilt_at.get((self.policy.service, key))
        if state is not RowState.EXPIRED and rebuilt is not None and row.cached_at < rebuilt:
            state, reason = RowState.EXPIRED, "older_than_rebuild"
        if state is RowState.EXPIRED:
            self.memo_drop(key)
            self._note_expired(key)
            logger.info(
                "[swr-expired] service=%s key=%s age=%s reason=%s source=%s — blocking rebuild",
                self.policy.service, key, _fmt_age(age), reason, source,
            )
            return None
        self.schedule(key, rebuild, age=age)
        if source == "db":  # a memo hit never extends its own life (no sliding TTL)
            self.memo_put(key, row)
        logger.info(
            "[swr-serve] service=%s key=%s age=%s state=%s reason=%s source=%s",
            self.policy.service, key, _fmt_age(age), state.value, reason, source,
        )
        return row


async def shutdown_revalidations(timeout: float = 2.0) -> None:
    """Cancel every background rebuild and wait (bounded) for it to unwind. For the lifespan
    teardown, BEFORE the shared HTTP clients close: a rebuild still running would otherwise
    fail its joiners with closed-client errors (and could re-open the FMP client)."""
    loop = asyncio.get_running_loop()
    tasks = [t for t in list(_tasks.values()) if not t.done() and t.get_loop() is loop]
    for task in tasks:
        task.cancel()
    if tasks:
        _done, pending = await asyncio.wait(tasks, timeout=timeout)
        if pending:
            logger.warning(
                "[swr-revalidate-failed] %d rebuild(s) still unwinding after %.1fs at shutdown",
                len(pending), timeout,
            )
    logger.info("[swr] shutdown: cancelled %d background rebuild(s)", len(tasks))
    _tasks.clear()


def reset_for_tests() -> None:
    """Clear the module registry and every front's stale memo (tests run a loop per test)."""
    _tasks.clear()
    _last_started.clear()
    _rebuilt_at.clear()
    for front in list(_fronts):
        front.memo_clear()
