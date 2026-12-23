"""Earnings dates for the detail chart's "E" markers (`GET /stocks/{t}/chart-events`).

Why this exists (2026-12-21 chart deep check):

- The route used to call `FMPClient.get_historical_earnings_dates` with its default, which
  swallowed every failure into ``[]``. The route then answered 200 with no dates and the app
  cached that answer for 24 h (`CacheTTL.events`), so one FMP 429 erased a ticker's E markers
  on that phone for the rest of the day. The read now raises (`raise_errors=True`) and the
  route answers a typed error body, which the app never caches.
- There was no server cache at all: every device's first open of a ticker in each app session
  cost one FMP ``earnings`` call for data that changes about four times a year (invariant #4).

This is a process-local cache (6 h, bounded) with ``_inflight`` dedup. There is no Supabase
tier on purpose: the read is one small call, the dates are not persisted anywhere else, and
the six Financials services keep their own two-tier calendar caches (a different shape).
A failed read is never cached; an empty list from a SUCCESSFUL read (a ticker with no
announcements) is.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from typing import Any, Dict, List, Tuple

from app.utils.inflight import fail_shared_future

logger = logging.getLogger(__name__)

# Earnings dates move about four times a year; an upcoming date can be re-announced, so the
# entry is re-read a few times a day, never kept for days.
CHART_EVENTS_TTL_SECONDS = 6 * 3600
# ~60 bytes per date × ~120 dates per ticker ≈ 7 KB per entry → ≤ ~14 MB at the cap.
CHART_EVENTS_MAX_ENTRIES = 2048

_Key = Tuple[int, str]
_cache: "OrderedDict[_Key, Tuple[float, List[str]]]" = OrderedDict()
_inflight: Dict[_Key, asyncio.Future] = {}


def _key(fmp: Any, symbol: str) -> _Key:
    # The client is part of the key so a test's fake client never reads a real answer.
    return (id(fmp) if fmp is not None else 0, symbol)


def clear_cache() -> None:
    """Tests only: forget every cached answer."""
    _cache.clear()


async def get_earnings_dates(fmp: Any, symbol: str) -> List[str]:
    """``yyyy-MM-dd`` earnings dates (past and upcoming), newest first.

    Raises the FMP failure (rate limit, outage, a non-list body) — never answers ``[]`` for
    a failed read. Callers get their own list.
    """
    sym = (symbol or "").strip().upper()
    if not sym:
        raise ValueError("chart_events_service.get_earnings_dates: empty symbol")
    key = _key(fmp, sym)

    held = _cache.get(key)
    if held is not None:
        stamped_at, dates = held
        if time.monotonic() - stamped_at < CHART_EVENTS_TTL_SECONDS:
            _cache.move_to_end(key)
            logger.debug("[ChartEvents] cache hit %s (%d dates)", sym, len(dates))
            return list(dates)
        _cache.pop(key, None)

    joined = _inflight.get(key)
    if joined is not None:
        return list(await asyncio.shield(joined))

    future: asyncio.Future = asyncio.get_running_loop().create_future()
    _inflight[key] = future
    try:
        try:
            dates = await fmp.get_historical_earnings_dates(sym, raise_errors=True)
        except Exception as exc:
            logger.warning(
                "[ChartEvents] earnings dates for %s failed — not cached: %s: %s",
                sym, type(exc).__name__, exc,
            )
            raise
        dates = [d for d in dates if isinstance(d, str)]
        _cache[key] = (time.monotonic(), dates)
        _cache.move_to_end(key)
        while len(_cache) > CHART_EVENTS_MAX_ENTRIES:
            _cache.popitem(last=False)
        if not future.done():
            future.set_result(dates)
        logger.info("[ChartEvents] %s: %d earnings dates cached", sym, len(dates))
        return list(dates)
    except asyncio.CancelledError:
        fail_shared_future(future, RuntimeError("chart-events read was cancelled"))
        raise
    except Exception as exc:
        fail_shared_future(future, exc)
        raise
    finally:
        _inflight.pop(key, None)
