"""Pre-market / after-hours for the detail screens' top card (owner, 2026-12-08).

The stock, ETF, index and commodity detail screens show the regular-session price as
their big number. Outside the session this service adds what traded since the bell:

  * the newest pre-market / after-hours PRINT (the "☾ After hours $182.20 −1.18 (−0.64%)"
    line under the day change — "Second line"), and
  * the last session's own AFTER-HOURS BARS (the 1D chart's gray tail — "Gray after-hours
    tail").

Licence: FMP's real-time `aftermarket-quote` is in a package we did not buy (402). Both
come from the licensed 5-minute `historical-chart` bars with ``extended=true``, the read
the Assets tab's chip already makes (`chart_helper.fetch_extended_bars`,
`latest_extended_bar`, `after_hours_bars`).

``symbol`` is the TRADED symbol: an index screen's caller passes its proxy ETF (^GSPC →
SPY) and a metal commodity screen its ETF (GC → GLD), because that is the price the
screen shows. A FRED commodity and crypto never reach a read.

Cache: process-local only, the Assets chip's shape and constants
(`tracking_service._extended_cache`): keyed by symbol, tagged
``"<last regular session>:<phase>"`` so 04:00, 16:00 and 20:00 ET each force a fresh
read; 60 s while pre-market / after-hours bars land, 15 min when closed; a cached None
("nothing traded after the bell") is a HIT; a FAILED read is never cached and RAISES —
a failure must not read as "no after-hours trades". No Supabase tier: the value is
minute-fresh intraday data (a 24 h row could only ever be stale), exactly like the
Assets chip. Concurrent callers for one (symbol, session) share one read (`_inflight`).
The 5-minute result is cached once and folded per request, so every chart interval
shares that read.

Cost: 0 FMP calls in the regular session; ≤ 1 per symbol per minute in pre-market /
after-hours (shared by every viewer); ≤ 4 per symbol per hour when closed.
"""
from __future__ import annotations

import asyncio
import logging
import time as _time
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from app.integrations.fmp import FMPClient, get_fmp_client
from app.integrations.fmp_entitlements import is_blocked_symbol
from app.services.asset_class import resolve_asset_class
from app.services.chart_helper import (
    INTRADAY_INTERVAL_MINUTES,
    after_hours_bars,
    aggregate_intraday,
    fetch_extended_bars,
    latest_extended_bar,
)
from app.utils.inflight import fail_shared_future
from app.utils.market_hours import (
    ET,
    SESSION_CLOSED,
    SESSION_REGULAR,
    last_regular_session,
    session_phase,
)

logger = logging.getLogger(__name__)

# Pre-market / after-hours: bars land every 5 minutes, so 60 s keeps the line within about
# one bar of FMP. Same value and reason as `tracking_service.EXTENDED_PRINT_TTL`.
EXTENDED_HOURS_TTL = 60
# 20:00-04:00 ET, weekends and holidays: nothing can move. A half-day's 13:00-17:00
# after-hours also reads CLOSED in `session_phase`, so it refreshes at this pace too
# (`tracking_service.EXTENDED_PRINT_CLOSED_TTL`).
EXTENDED_HOURS_CLOSED_TTL = 900
# Keyed by symbol, so bounded by the symbols ever opened; swept like the Assets cache.
_CACHE_SWEEP_AT = 5000

# symbol → (monotonic_ts, tag, raw) where raw is None or
# {"price", "session", "as_of", "session_date", "bars"} with 5-minute bars.
_cache: Dict[str, Tuple[float, str, Optional[Dict[str, Any]]]] = {}
_inflight: Dict[Tuple[str, str], asyncio.Future] = {}


def has_extended_session(symbol: str, stored_type: Optional[str] = None) -> bool:
    """Whether ``symbol`` can have a pre-market / after-hours print at all — the rule of
    `tracking_service._has_extended_session`: a licence-blocked symbol (index, commodity
    code, FX or crypto pair) has no FMP bars, and a coin trades round the clock."""
    if is_blocked_symbol(symbol):
        return False
    return resolve_asset_class(symbol, stored_type) not in ("crypto", "index")


def empty_extended_hours(symbol: str) -> Dict[str, Any]:
    """The "nothing to show" answer: in the regular session, for a symbol with no extended
    session, or when nothing traded after the bell. A 200, never an error."""
    return {
        "symbol": symbol,
        "session": None,
        "price": None,
        "as_of": None,
        "session_date": None,
        "after_hours_bars": [],
    }


def _cache_get(symbol: str, tag: str, ttl: float) -> Tuple[bool, Optional[Dict[str, Any]]]:
    entry = _cache.get(symbol)
    if entry is None:
        return False, None
    ts, held_tag, value = entry
    if held_tag != tag or _time.monotonic() - ts > ttl:
        return False, None
    return True, value


def _cache_set(symbol: str, tag: str, value: Optional[Dict[str, Any]]) -> None:
    if len(_cache) >= _CACHE_SWEEP_AT:
        now = _time.monotonic()
        for key in [k for k, (ts, _t, _v) in _cache.items() if now - ts > EXTENDED_HOURS_CLOSED_TTL]:
            _cache.pop(key, None)
        if len(_cache) >= _CACHE_SWEEP_AT:
            overflow = len(_cache) - _CACHE_SWEEP_AT + 1
            for key in list(_cache.keys())[:overflow]:
                _cache.pop(key, None)
    _cache[symbol] = (_time.monotonic(), tag, value)


class ExtendedHoursService:
    def __init__(self, fmp: Optional[FMPClient] = None):
        self._fmp = fmp

    @property
    def fmp(self) -> FMPClient:
        if self._fmp is None:
            self._fmp = get_fmp_client()
        return self._fmp

    async def get(
        self,
        symbol: str,
        *,
        interval: str = "5min",
        stored_type: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """The ``ExtendedHoursResponse`` dict for ``symbol`` (the TRADED symbol).

        ``interval`` is the 1D chart's (`INTRADAY_INTERVAL_MINUTES`); the tail's 5-minute
        bars are folded into it, never read finer. ``stored_type`` is a class hint
        (``"etf"`` from the ETF / index / commodity routes). Raises on a failed FMP read
        (the route maps it to the typed error body); every "nothing" is a 200.
        """
        if interval not in INTRADAY_INTERVAL_MINUTES:
            raise ValueError(f"ExtendedHoursService.get: unsupported interval {interval!r}")
        sym = (symbol or "").strip().upper()
        if not sym:
            raise ValueError("ExtendedHoursService.get: empty symbol")
        if now is None:
            now = datetime.now(ET)
        phase = session_phase(now)
        if phase == SESSION_REGULAR or not has_extended_session(sym, stored_type):
            # The live price already IS the latest trade / the asset has no such session.
            return empty_extended_hours(sym)
        tag = f"{last_regular_session(now).isoformat()}:{phase}"
        ttl = EXTENDED_HOURS_CLOSED_TTL if phase == SESSION_CLOSED else EXTENDED_HOURS_TTL

        raw = await self._read(sym, tag, ttl, now)
        if raw is None:
            return empty_extended_hours(sym)
        out = empty_extended_hours(sym)
        out.update(
            session=raw["session"],
            price=raw["price"],
            as_of=raw["as_of"],
            session_date=raw["session_date"],
            after_hours_bars=aggregate_intraday(raw["bars"], INTRADAY_INTERVAL_MINUTES[interval]),
        )
        return out

    async def _read(
        self, sym: str, tag: str, ttl: float, now: datetime
    ) -> Optional[Dict[str, Any]]:
        hit, held = _cache_get(sym, tag, ttl)
        if hit:
            return held

        key = (sym, tag)
        joined = _inflight.get(key)
        if joined is not None:
            return await asyncio.shield(joined)

        future: asyncio.Future = asyncio.get_running_loop().create_future()
        _inflight[key] = future
        try:
            try:
                bars = await fetch_extended_bars(self.fmp, sym, now=now)
            except Exception as exc:
                logger.warning(
                    "[ExtendedHours] read for %s (%s) failed — not cached: %s: %s",
                    sym, tag, type(exc).__name__, exc,
                )
                raise
            raw = self._summarise(bars)
            _cache_set(sym, tag, raw)
            if not future.done():
                future.set_result(raw)
            return raw
        except asyncio.CancelledError:
            fail_shared_future(future, RuntimeError("extended-hours read was cancelled"))
            raise
        except Exception as exc:
            fail_shared_future(future, exc)
            raise
        finally:
            _inflight.pop(key, None)

    @staticmethod
    def _summarise(bars: Any) -> Optional[Dict[str, Any]]:
        """One read → the cached shape: the print and, beside it only, the tail. A tail
        without a print never ships (the Assets rule: the chip and the gray line describe
        the same read)."""
        printed = latest_extended_bar(bars)
        if printed is None:
            return None
        tail = after_hours_bars(bars)
        return {
            "price": printed["price"],
            "session": printed["session"],
            "as_of": printed["date"],
            "session_date": tail["session_date"] if tail else None,
            "bars": tail["bars"] if tail else [],
        }


_service: Optional[ExtendedHoursService] = None


def get_extended_hours_service() -> ExtendedHoursService:
    global _service
    if _service is None:
        _service = ExtendedHoursService()
    return _service
