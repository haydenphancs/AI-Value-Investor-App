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
Assets chip. Concurrent callers for one (symbol, source, session) share one read
(`_inflight`). The 5-minute result is cached once and folded per request, so every chart
interval from 5 minutes up shares that read. A 1-MINUTE chart (2026-12-22) has its own
1-minute read in its own slot (`source_interval`): it used to be answered with the
5-minute bars, which the app had to hide because they mixed two bar sizes in its
indicators. FMP answers a 1-minute request with its newest three calendar days only, so
that read names its days (`chart_helper._fetch_intraday_days`): one request on a Monday
morning would have held no Friday. Every answer says the size of its bars
(``bar_interval``), so an app never has to guess.

Cost: 0 FMP calls in the regular session; ≤ 1 per symbol per minute in pre-market /
after-hours (shared by every viewer); ≤ 4 per symbol per hour when closed. The 1-minute
read is a SECOND stream at the same pace, spent only while someone watches a 1-minute
chart of that symbol. It is one request per refresh, plus, on a Monday morning or after a
holiday, one for the last session's day, which is shared until the next session boundary
(`price_history_service.closed_intraday_chunk`).

The night session (2026-12-18), only while `OVERNIGHT_SESSION_ENABLED` is on: the same one
read asks for every session (`fetch_all_session_bars`) and the night's bars are split off
first, so everything above is computed from the same bars as before. 21:00-04:00 ET before a
trading day is its own cache tag (so 21:00 forces a read) and refreshes every 5 minutes: ≤ 84
calls per viewed symbol a night. In the regular session a caller that asks for the night's
BARS (``overnight=True``, the 24-hour chart) costs ≤ 1 call per symbol per hour; any other
caller still costs none.
"""
from __future__ import annotations

import asyncio
import logging
import time as _time
from datetime import date, datetime
from typing import Any, Dict, Optional, Tuple

from app.config import settings
from app.integrations.fmp import FMPClient, get_fmp_client
from app.integrations.fmp_entitlements import is_blocked_symbol
from app.services.asset_class import resolve_asset_class
from app.services.chart_helper import (
    INTRADAY_INTERVAL_MINUTES,
    ONE_MINUTE,
    SPARKLINE_INTERVAL,
    after_hours_bars,
    aggregate_intraday,
    fetch_all_session_bars,
    fetch_extended_bars,
    latest_extended_bar,
    latest_overnight_print,
    split_night_bars,
)
from app.utils.inflight import fail_shared_future
from app.utils.market_hours import (
    ET,
    SESSION_CLOSED,
    SESSION_REGULAR,
    last_regular_session,
    latest_night_trade_date,
    night_session_trade_date,
    session_phase,
)

logger = logging.getLogger(__name__)

# Pre-market / after-hours: bars land every 5 minutes (every minute on the 1-minute read),
# so 60 s keeps the line within about one 5-minute bar of FMP. Same value and reason as `tracking_service.EXTENDED_PRINT_TTL`.
EXTENDED_HOURS_TTL = 60
# 20:00-04:00 ET, weekends and holidays: nothing can move. A half-day's 13:00-17:00
# after-hours also reads CLOSED in `session_phase`, so it refreshes at this pace too
# (`tracking_service.EXTENDED_PRINT_CLOSED_TTL`).
EXTENDED_HOURS_CLOSED_TTL = 900
# The night session: its bars land every 5 minutes and nobody needs them sooner. The same
# pace on the 1-minute read: finer bars, refreshed as often.
OVERNIGHT_TTL = 300
# The night's bars asked for during the regular session: that night is over.
OVERNIGHT_FINISHED_TTL = 3600
# Keyed by (symbol, source), so bounded by the symbols ever opened (two slots each at
# most); swept like the Assets cache.
_CACHE_SWEEP_AT = 5000

# (symbol, source interval) → (monotonic_ts, tag, raw) where raw is None or
# {"price", "session", "as_of", "session_date", "bars"} with bars of the source size. With
# the night session switched on it is always a dict, the first four None when nothing
# traded after the bell, plus {"overnight": {"price", "date"} | None, "night_date",
# "night_bars"}. The two sources never share a slot or a read: a 1-minute raw folded for a
# 5-minute caller would pass through unfolded (`aggregate_intraday`).
_cache: Dict[Any, Tuple[float, str, Optional[Dict[str, Any]]]] = {}
_inflight: Dict[Tuple[str, str, str], asyncio.Future] = {}


def source_interval(interval: str) -> str:
    """The bar size read for a chart at ``interval``: 1 minute for a 1-minute chart, else
    the shared 5-minute read that every coarser interval is folded from."""
    return ONE_MINUTE if interval == ONE_MINUTE else SPARKLINE_INTERVAL


def _print_stamp(raw: Optional[Dict[str, Any]]) -> Optional[str]:
    """The newest bar stamp a read's print names ("YYYY-MM-DD HH:MM:SS", ET): the night's
    print when it has one (it is sent only while it is the newest trade), else ``as_of``.
    None for a read with no print."""
    if not isinstance(raw, dict):
        return None
    night = raw.get("overnight")
    stamps = [
        s for s in (raw.get("as_of"), night.get("date") if isinstance(night, dict) else None)
        if isinstance(s, str) and s
    ]
    return max(stamps) if stamps else None


#: Inside one 5-minute bucket the 5-minute read's print wins only when that read STARTED at
#: least this long after the 1-minute read: a 5-minute close may trail the 1-minute feed
#: (bars built from finished minutes, or a slower feed; unmeasured, fix review round 5).
#: Until then the 1-minute print stands, naming its own minute. The lead covers a TOTAL
#: trail up to itself; past that the header can step back by the excess (fix review round
#: 6: no single value covers every habit: shorter fails a trailing feed, longer leaves the
#: header a whole minute stale with equal delays). Never 0: "the later read" alone stepped
#: the header back as soon as the two feeds' delays differ.
_SAME_BUCKET_LEAD_SECONDS = 60.0


def _print_bucket(stamp: str) -> str:
    """The 5-minute bucket a bar stamp falls in ("YYYY-MM-DD HH:MM"): the finest unit both
    bar sizes can be ranked by. A stamp of another shape is its own bucket."""
    try:
        minute = int(stamp[14:16])
    except (TypeError, ValueError):
        return stamp
    if len(stamp) < 16 or not 0 <= minute < 60:
        return stamp
    return f"{stamp[:14]}{minute - minute % 5:02d}"


def _tag_family(tag: str) -> Optional[Tuple[str, bool]]:
    """The stretch of time a read's print belongs to: the last regular session's date
    (from that session's close to the next one's open) and whether the night switch was on
    (an on-read carries the night's print, an off-read never does). None for a read made in
    the regular session (only for the night's bars): its print is the session before's and
    is never lent."""
    parts = tag.split(":")
    if len(parts) < 2 or parts[1] == SESSION_REGULAR:
        return None
    return parts[0], (parts[-1] == "all" or "night" in parts[2:])


def _newest_print(
    sym: str, source: str, tag: str, raw: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """``raw``, or the OTHER bar size's held read when its print is the later trade: the
    header's print fields (price, session, as_of, session_date, the night's print) come
    from it, the bars never do.

    Each bar size has its own slot, read at its own moment, so a phone switching its chart
    between 1 minute and any other interval saw the after-hours or overnight price step
    back with no trade in between (review 2026-12-22). A bar's close is a trade made before
    the bar's END and before the read, so the prints are ranked by 5-minute bucket (a later
    bucket is a later trade, whatever FMP's habits; never by raw stamps: a 1-minute bar
    starting inside a 5-minute bar is no later than that bar's close). Inside one bucket the
    1-minute print stands unless the 5-minute read STARTED `_SAME_BUCKET_LEAD_SECONDS` or
    more after it (a slot's time is its read's start, `ExtendedHoursService._read`: a slow
    read that finished later is not a later look). That never steps back whether FMP sends
    finished or still-forming bars, while the 5-minute close trails the 1-minute feed by no
    more than the lead IN TOTAL (how the bar is built plus the feed's delay). Not covered,
    all unmeasured: a longer trail (steps back by the excess), a 1-minute feed BEHIND the
    5-minute one, and two reads overlapping in flight (about one read's latency).

    The other read lends within the same stretch (`_tag_family`, so across the 20:00 and
    04:00 phase changes but never across sessions or a switch flip), whatever its age (a
    lender that stopped when its slot aged out stepped the header back: fix review round 3),
    and only if it HAS a print.
    """
    family = _tag_family(tag)
    other = SPARKLINE_INTERVAL if source == ONE_MINUTE else ONE_MINUTE
    theirs = _cache.get((sym, other))
    if family is None or theirs is None:
        return raw
    their_ts, their_tag, their_raw = theirs
    if _tag_family(their_tag) != family:
        return raw
    their_stamp = _print_stamp(their_raw)
    if their_stamp is None:
        return raw
    my_stamp = _print_stamp(raw)
    if my_stamp is None:
        return their_raw
    mine, theirs_bucket = _print_bucket(my_stamp), _print_bucket(their_stamp)
    if mine != theirs_bucket:
        return their_raw if theirs_bucket > mine else raw
    held = _cache.get((sym, source))
    if held is None or held[2] is not raw:
        return raw                     # our own read's time unknown (never expected)
    five_ts, one_ts = (held[0], their_ts) if source == SPARKLINE_INTERVAL else (their_ts, held[0])
    five_wins = five_ts - one_ts >= _SAME_BUCKET_LEAD_SECONDS
    return raw if five_wins == (source == SPARKLINE_INTERVAL) else their_raw


def has_extended_session(symbol: str, stored_type: Optional[str] = None) -> bool:
    """Whether ``symbol`` can have a pre-market / after-hours print at all — the rule of
    `tracking_service._has_extended_session`: a licence-blocked symbol (index, commodity
    code, FX or crypto pair) has no FMP bars, and a coin trades round the clock."""
    if is_blocked_symbol(symbol):
        return False
    return resolve_asset_class(symbol, stored_type) not in ("crypto", "index")


def empty_extended_hours(symbol: str, bar_interval: Optional[str] = None) -> Dict[str, Any]:
    """The "nothing to show" answer: in the regular session, for a symbol with no extended
    session, or when nothing traded after the bell. A 200, never an error. ``bar_interval``
    is the size every bar of the answer comes at: the chart's interval."""
    return {
        "symbol": symbol,
        "bar_interval": bar_interval,
        "session": None,
        "price": None,
        "as_of": None,
        "session_date": None,
        "after_hours_bars": [],
        "overnight_enabled": bool(settings.OVERNIGHT_SESSION_ENABLED),
        "overnight_price": None,
        "overnight_as_of": None,
        "overnight_date": None,
        "overnight_bars": [],
    }


def session_cache_tag(now: datetime) -> Tuple[str, float]:
    """``(tag, ttl)`` for an extended-hours read at ``now``, outside the regular session:
    the one rule both readers cache by (this service and the Assets rows). With the night
    session on, a live night is its own tag, so a value read at 20:50 is not served at 21:01."""
    phase = session_phase(now)
    tag = f"{last_regular_session(now).isoformat()}:{phase}"
    if settings.OVERNIGHT_SESSION_ENABLED:
        night = night_session_trade_date(now)
        if night is not None:
            return f"{tag}:night:{night.isoformat()}", OVERNIGHT_TTL
        tag = f"{tag}:all"
    return tag, (EXTENDED_HOURS_CLOSED_TTL if phase == SESSION_CLOSED else EXTENDED_HOURS_TTL)


def _cache_get(key: Any, tag: str, ttl: float) -> Tuple[bool, Optional[Dict[str, Any]]]:
    entry = _cache.get(key)
    if entry is None:
        return False, None
    ts, held_tag, value = entry
    if held_tag != tag or _time.monotonic() - ts > ttl:
        return False, None
    return True, value


def _cache_set(
    key: Any, tag: str, value: Optional[Dict[str, Any]], *, at: Optional[float] = None
) -> None:
    """Hold ``value``, timed from ``at`` (the read's start, `ExtendedHoursService._read`)
    or now."""
    if len(_cache) >= _CACHE_SWEEP_AT:
        now = _time.monotonic()
        for stale in [k for k, (ts, _t, _v) in _cache.items() if now - ts > OVERNIGHT_FINISHED_TTL]:
            _cache.pop(stale, None)
        if len(_cache) >= _CACHE_SWEEP_AT:
            overflow = len(_cache) - _CACHE_SWEEP_AT + 1
            for oldest in list(_cache.keys())[:overflow]:
                _cache.pop(oldest, None)
    _cache[key] = (_time.monotonic() if at is None else at, tag, value)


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
        overnight: bool = False,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """The ``ExtendedHoursResponse`` dict for ``symbol`` (the TRADED symbol).

        ``interval`` is the 1D chart's (`INTRADAY_INTERVAL_MINUTES`): the tail and the night
        come at exactly that size (``bar_interval``), folded from the shared 5-minute read,
        or from the 1-minute read for a 1-minute chart (`source_interval`). ``stored_type`` is a class hint
        (``"etf"`` from the ETF / index / commodity routes). ``overnight`` asks for the
        night's bars too (the 24-hour chart), the only thing ever sent in the regular
        session; ignored while the switch is off. Raises on a failed FMP read
        (the route maps it to the typed error body); every "nothing" is a 200.
        """
        if interval not in INTRADAY_INTERVAL_MINUTES:
            raise ValueError(f"ExtendedHoursService.get: unsupported interval {interval!r}")
        sym = (symbol or "").strip().upper()
        if not sym:
            raise ValueError("ExtendedHoursService.get: empty symbol")
        if now is None:
            now = datetime.now(ET)
        night_bars_wanted = overnight and settings.OVERNIGHT_SESSION_ENABLED
        regular = session_phase(now) == SESSION_REGULAR
        if not has_extended_session(sym, stored_type) or (regular and not night_bars_wanted):
            # The live price already IS the latest trade / the asset has no such session.
            return empty_extended_hours(sym, interval)
        tag, ttl = session_cache_tag(now)
        if regular:
            ttl = OVERNIGHT_FINISHED_TTL

        source = source_interval(interval)
        source_minutes = INTRADAY_INTERVAL_MINUTES[source]
        raw = await self._read(sym, source, tag, ttl, now)
        # The regular session sends only the night's bars, no print.
        printed = None if regular else _newest_print(sym, source, tag, raw)
        if raw is None and printed is None:
            return empty_extended_hours(sym, interval)
        out = empty_extended_hours(sym, interval)
        if raw is not None and night_bars_wanted and raw.get("night_bars"):
            out.update(
                overnight_date=raw["night_date"],
                overnight_bars=aggregate_intraday(
                    raw["night_bars"], INTRADAY_INTERVAL_MINUTES[interval],
                    source_minutes=source_minutes,
                ),
            )
        if regular or printed is None:
            return out
        night_print = printed.get("overnight")
        if night_print is not None:
            out.update(
                overnight_price=night_print["price"], overnight_as_of=night_print["date"]
            )
        out.update(
            session=printed["session"],
            price=printed["price"],
            as_of=printed["as_of"],
            session_date=printed["session_date"],
            # Our own read's bars only (none when it saw no trade yet): a borrowed print
            # never brings the other size's bars.
            after_hours_bars=aggregate_intraday(
                raw["bars"] if raw is not None else [],
                INTRADAY_INTERVAL_MINUTES[interval], source_minutes=source_minutes,
            ),
        )
        return out

    async def _read(
        self, sym: str, source: str, tag: str, ttl: float, now: datetime
    ) -> Optional[Dict[str, Any]]:
        slot = (sym, source)
        hit, held = _cache_get(slot, tag, ttl)
        if hit:
            return held

        key = (sym, source, tag)
        joined = _inflight.get(key)
        if joined is not None:
            return await asyncio.shield(joined)

        future: asyncio.Future = asyncio.get_running_loop().create_future()
        _inflight[key] = future
        # The slot is timed from here: what FMP answered reflects when it was asked, and
        # `_newest_print` ranks two reads inside one bucket by that (fix review round 5).
        started = _time.monotonic()
        try:
            try:
                if settings.OVERNIGHT_SESSION_ENABLED:
                    raw = self._summarise_all(
                        await fetch_all_session_bars(self.fmp, sym, now=now, interval=source),
                        latest_night_trade_date(now), last_regular_session(now),
                    )
                else:
                    raw = self._summarise(
                        await fetch_extended_bars(self.fmp, sym, now=now, interval=source)
                    )
            except Exception as exc:
                logger.warning(
                    "[ExtendedHours] %s read for %s (%s) failed — not cached: %s: %s",
                    source, sym, tag, type(exc).__name__, exc,
                )
                raise
            _cache_set(slot, tag, raw, at=started)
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

    @classmethod
    def _summarise_all(cls, bars: Any, trade_date: date, since: date) -> Dict[str, Any]:
        """`_summarise` of every bar but the night's, plus the night: its print (while it
        is the newest trade) and its bars."""
        others, night = split_night_bars(bars, trade_date, since=since)
        raw = cls._summarise(others) or {
            "price": None, "session": None, "as_of": None, "session_date": None, "bars": [],
        }
        return {
            **raw,
            "overnight": latest_overnight_print(others, night, trade_date),
            "night_date": trade_date.isoformat(),
            "night_bars": night,
        }


_service: Optional[ExtendedHoursService] = None


def get_extended_hours_service() -> ExtendedHoursService:
    global _service
    if _service is None:
        _service = ExtendedHoursService()
    return _service
