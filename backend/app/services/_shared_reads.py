"""Reads that outlive the answer that started them (Tracking feed time budget, 2026-12-21).

The Assets feed answers within `TRACKING_FEED_BUDGET_SECONDS` (owner 2026-12-21: "showing
something out first" and loading the rest behind it). A per-ticker read that has not ended by
then (one FMP chart read hung ~10 s and held the whole feed on 2026-12-21) keeps running as a
task in one of these pools, writes its cache when it ends, and the next poll serves it.

Same shape as `portfolio_lookthrough`'s fund reads: ONE task per key across concurrent
answers, held strongly until it ends (the event loop holds tasks weakly), a pool-wide gate so
a cold watchlist cannot open more upstream calls at once than a single fan-out did, a cap on
reads running at once (past it a NEW read is not started: the answer serves what it has),
and `shutdown_shared_reads()` for the lifespan teardown, BEFORE `close_fmp_client()`.

A read's own factory catches and logs its failures (each wraps an existing per-ticker
fetcher that already does); a raise reaching a pool is a bug and is logged with its stack.
A read that takes `SLOW_READ_SECONDS` or longer is logged with its key (a ticker), the
incident class that started this: the answer no longer waits for it, so nothing else would.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

# A normal FMP / Supabase read here takes well under a second.
SLOW_READ_SECONDS = 3.0

_POOLS: List["SharedReadPool"] = []


class SharedReadPool:
    """One running read per key, kept alive until it ends, whoever stopped waiting."""

    def __init__(
        self, name: str, *, concurrency: int = 16, max_running: int = 512,
        describe: Optional[Callable[[str], str]] = None,
    ) -> None:
        self.name = name
        self.concurrency = concurrency
        self.max_running = max_running
        # How a key appears in the logs: the bare key (a ticker) unless the pool says
        # otherwise — a key made of a user's whole watchlist must never be logged as-is.
        self._describe = describe or (lambda key: key)
        self._tasks: Dict[str, "asyncio.Task[Any]"] = {}
        # One gate per event loop: an asyncio primitive binds to the loop it first waits on,
        # and tests (and only tests) run one loop after another in one process.
        self._gate: Optional[Tuple[asyncio.AbstractEventLoop, asyncio.Semaphore]] = None
        _POOLS.append(self)

    def _gate_for(self, loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
        if self._gate is None or self._gate[0] is not loop:
            self._gate = (loop, asyncio.Semaphore(self.concurrency))
        return self._gate[1]

    def running(self, key: str) -> Optional["asyncio.Task[Any]"]:
        task = self._tasks.get(key)
        if task is not None and not task.done() and task.get_loop() is asyncio.get_running_loop():
            return task
        return None

    def running_count(self) -> int:
        loop = asyncio.get_running_loop()
        return sum(1 for t in self._tasks.values() if not t.done() and t.get_loop() is loop)

    def start(
        self, key: str, factory: Callable[[], Awaitable[Any]]
    ) -> Optional["asyncio.Task[Any]"]:
        """The read already running for ``key``, else a new one; None when ``max_running``
        reads already run (logged — the caller serves what it has and says so)."""
        task = self.running(key)
        if task is not None:
            return task
        loop = asyncio.get_running_loop()
        if len(self._tasks) >= self.max_running:
            # Drop entries that ended or belong to another loop before refusing.
            for k in [k for k, t in self._tasks.items() if t.done() or t.get_loop() is not loop]:
                self._tasks.pop(k, None)
            if len(self._tasks) >= self.max_running:
                logger.warning(
                    "[shared_reads:%s] %d reads already running — %s not started this "
                    "answer (slow upstream)", self.name, len(self._tasks), self._describe(key),
                )
                return None
        gate = self._gate_for(loop)

        async def _run() -> Any:
            async with gate:
                started = loop.time()
                try:
                    return await factory()
                finally:
                    took = loop.time() - started
                    if took >= SLOW_READ_SECONDS:
                        logger.warning(
                            "[shared_reads:%s] read for %s took %.1fs (slow upstream)",
                            self.name, self._describe(key), took,
                        )

        task = loop.create_task(_run(), name=f"shared-read:{self.name}:{key}")
        self._tasks[key] = task
        task.add_done_callback(lambda t, k=key: self._done(k, t))
        return task

    def _done(self, key: str, task: "asyncio.Task[Any]") -> None:
        if self._tasks.get(key) is task:
            self._tasks.pop(key, None)
        if task.cancelled():
            logger.debug(
                "[shared_reads:%s] read cancelled — key=%s", self.name, self._describe(key),
            )
            return
        err = task.exception()   # also marks it retrieved
        if err is not None:
            logger.error(
                "[shared_reads:%s] read raised — key=%s: %s: %s",
                self.name, self._describe(key), type(err).__name__, err, exc_info=err,
            )

    def tasks_on(self, loop: asyncio.AbstractEventLoop) -> List["asyncio.Task[Any]"]:
        return [t for t in self._tasks.values() if not t.done() and t.get_loop() is loop]

    def clear(self) -> None:
        """Forget every task (tests' reset fixtures; never in production code)."""
        self._tasks.clear()
        self._gate = None


# Whole sections of an answer that were still running at its deadline (an alert section,
# the sector backfill). Not keyed: each is one answer's own work, kept alive until it ends
# so its caches fill, and logged if it fails after nobody waits for it.
_DETACHED: Set["asyncio.Task[Any]"] = set()


def detach(task: "asyncio.Task[Any]", what: str) -> None:
    """Keep ``task`` alive after its answer stopped waiting; log how it ends."""
    if task.done():
        _detached_done(what, task)
        return
    _DETACHED.add(task)
    task.add_done_callback(lambda t, w=what: _detached_done(w, t))


def _detached_done(what: str, task: "asyncio.Task[Any]") -> None:
    _DETACHED.discard(task)
    if task.cancelled():
        logger.info("[shared_reads] %s cancelled after its answer stopped waiting", what)
        return
    err = task.exception()   # also marks it retrieved
    if err is not None:
        logger.error(
            "[shared_reads] %s failed after its answer stopped waiting: %s: %s",
            what, type(err).__name__, err, exc_info=err,
        )
    else:
        logger.info("[shared_reads] %s finished after its answer stopped waiting", what)


async def wait_until(tasks: List["asyncio.Task[Any]"], timeout: float) -> None:
    """Wait for ``tasks`` at most ``timeout`` seconds WITHOUT cancelling any of them —
    `asyncio.wait`, never `wait_for`: a read stopped here would be lost to every other
    answer sharing it."""
    pending = [t for t in tasks if not t.done()]
    if not pending:
        return
    if timeout <= 0:
        return
    await asyncio.wait(pending, timeout=timeout)


async def shutdown_shared_reads(timeout: float = 2.0) -> None:
    """Cancel every shared read and detached section still running and wait, bounded, for
    them to unwind. For the lifespan teardown, BEFORE `close_fmp_client()`: these are loose
    tasks, so nothing else cancels them."""
    loop = asyncio.get_running_loop()
    tasks: List["asyncio.Task[Any]"] = []
    for pool in _POOLS:
        tasks.extend(pool.tasks_on(loop))
    tasks.extend(t for t in _DETACHED if not t.done() and t.get_loop() is loop)
    for task in tasks:
        task.cancel()
    if tasks:
        _done, pending = await asyncio.wait(tasks, timeout=timeout)
        if pending:
            logger.warning(
                "[shared_reads] %d read(s) still unwinding after %.1fs at shutdown",
                len(pending), timeout,
            )
    logger.info("[shared_reads] shutdown: cancelled %d read(s)", len(tasks))
