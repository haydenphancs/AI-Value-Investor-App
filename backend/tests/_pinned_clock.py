"""A pinned wall clock for tests whose expected values are dates relative to "today".

Why (2026-12-23): four files built their dates from the real clock, some of them at COLLECTION
time (a module-level `NOW`, a `@pytest.mark.parametrize` list holding `_day(1)`), while the code
under test read the clock again at EXECUTION time. A full-suite run that crossed 00:00 UTC turned
"tomorrow" into "today" between the two and failed 7 tests. Each of those files now builds every
date from one fixed instant and gives the code under test the same instant through
`pin_clock`, so neither midnight nor the passing years move a result.

`pin_clock` replaces the module-global `datetime` of each named module (the modules call
`datetime.now(...)`, which reads that global at call time) with a subclass whose `now()` /
`utcnow()` / `today()` answer the pinned instant. Everything else on the class is the real
`datetime`; nothing else (time.time, monotonic clocks, asyncio) is touched.
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import ModuleType


def pinned_datetime(now: datetime) -> type:
    """A `datetime` subclass whose clock reads `now` (an aware UTC instant)."""
    if now.tzinfo is None:
        raise ValueError("pin an aware instant")

    class _PinnedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz is not None else now.astimezone(timezone.utc).replace(tzinfo=None)

        @classmethod
        def utcnow(cls):
            return now.astimezone(timezone.utc).replace(tzinfo=None)

        @classmethod
        def today(cls):
            return cls.utcnow()

    return _PinnedDatetime


def pin_clock(monkeypatch, now: datetime, *modules: ModuleType) -> None:
    """Make each module's `datetime.now()` read `now` for the rest of the test."""
    clock = pinned_datetime(now)
    for module in modules:
        # raising=True (the default): a module that no longer imports `datetime` fails here,
        # naming itself, instead of leaving the test on the real clock.
        monkeypatch.setattr(module, "datetime", clock)
