"""Wait for the cache writes `stock_overview_service` starts in the background (2026-12-03).

A build returns before its write has run, so a test that reads what was written right after it
loses that race on a busy machine (2026-12-19), and "nothing was written" proves nothing.
"""
import asyncio

from app.services import stock_overview_service as sos


async def writes_settled(timeout: float = 10.0) -> None:
    """Return once this loop's background writes have finished; fail if they never do."""
    loop = asyncio.get_running_loop()
    # Only THIS loop's: a task an earlier test's closed loop left behind can never settle.
    running = [t for t in (*sos._fundamentals_write_tasks, *sos._profile_write_tasks)
               if t.get_loop() is loop and not t.done()]
    if running:
        _, late = await asyncio.wait(running, timeout=timeout)
        assert not late, f"{len(late)} background cache write(s) never settled"


def settle_after_each_build(monkeypatch, svc) -> None:
    """Make `svc._get_fundamentals` return only after the write it started has run."""
    build = svc._get_fundamentals

    async def _settled(ticker):
        data = await build(ticker)
        await writes_settled()
        return data

    monkeypatch.setattr(svc, "_get_fundamentals", _settled)
