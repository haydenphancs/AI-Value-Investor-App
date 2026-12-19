"""Has the stock SPLIT since a price-alert rule last saw its price?

THE FAULT (2026-12-19)
----------------------
A price-level rule fires when the price moves across its line between two readings. After a
3-for-1 split the next reading is a third of the last one, so a "below $150" rule on a $300 stock
fired, and a one-shot rule was then switched off. A reverse split did the same to "above" rules.
Every other rule on that ticker silently kept a line from the old share count.

THE RULE (owner, 2026-12-19: "Convert and tell them")
-----------------------------------------------------
A jump large enough to be a split (`split_day_closes.looks_like_a_split`) is never believed from the
two readings alone. `judge` answers one of:

* ``REAL``  the jump is the stock's own move: evaluate the rule as usual;
* ``SPLIT`` the last reading is on the old share count: the caller divides the line and the last
  reading by ``multiplier`` and tells the user;
* ``HOLD``  it cannot be told yet (an outage, or FMP has not restated its figures): the caller
  leaves the rule untouched, so the same jump is judged again next cycle.

EVIDENCE, strongest first
* The stock's daily closes as traded beside the same closes on today's share count. Their ratio on
  the last session before a split IS the split. Measured 2026-12-19: exact for 4 of 4 (DCX 1:5,
  ZYN 1:12, WFF 1:10, COOT 1:80), while the traded closes BEFORE that session were divided twice
  for ZYN and WFF. So only the newest session whose two closes differ is read, and the date FMP's
  series would give the split is never used on its own.
* The batch quote's ``previousClose``, which is already on the live price's share count
  (`PriceService.batch_previous_closes`): it sits beside the last reading on an ordinary day and
  away from it by the split's ratio on a split day. It answers before the series are restated.

SMALL SPLITS (owner, 2026-12-19: "Build the safe check")
--------------------------------------------------------
A 5% stock dividend moves the price like an ordinary day, so a jump cannot give it away. When a
price rule is ABOUT TO FIRE on a fall of more than 1% (or a rise of more than 15%, for a reverse
split) between two readings, `small_split` looks for the split in the same series first. Confirmed: every price rule on that ticker converts, with the
same notice. Anything else (no split, not restated yet, unreadable, slow): the rule FIRES. It never
holds one, because a real earnings drop of the same size must not wait. Measured 2026-12-19: FMP
restates stock dividends (TR 3%, LARK 5%), each close within 2e-4 of the ratio.

COST: two FMP calls per ticker that jumped or is about to fire on such a move, remembered and asked
again after 10, 20, 40 ... 60 minutes.

NOT COVERED: a small split FMP has not restated when the rule fires, or one whose rules are not
about to fire (they keep the old line); and a large split on which FMP restates NEITHER figure
before it serves the new price, which then looks exactly like a crash.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from app.services.corporate_actions_service import (
    AdjustmentEvent,
    corporate_actions_source,
    snap_to_rational,
)
from app.services.portfolio_live_amounts import _share_multiplier
from app.services.split_day_closes import looks_like_a_split
from app.utils.market_hours import ET

logger = logging.getLogger(__name__)

#: (ISO date, close as it traded, the same close on today's share count), oldest first.
Bar = Tuple[str, float, float]

REAL, SPLIT, HOLD = "real", "split", "hold"
SAME_DAY = "small_split_same_day"

#: Two prices this close (as a ratio, either way round) are the same price on the same share count.
_NEAR = math.log(1 / 0.85)
#: Below this, a difference between a session's two closes is rounding, not a corporate action.
_STEP_EPS = 0.05
#: The last reading moved this much since the cycle before: worth comparing with the quote's
#: previous close. Keeps a stock that simply trades far from its last close out of the check.
_MOVED = 0.05
#: A price can slip back to the old share count for this long after a split's first session.
_FLAP_DAYS = 3
#: A move between two readings that could hide a small split. Down: more than 1% (a stock dividend
#: is 2% or more). Up: only a reverse split does that, and those start near +50%.
_SMALL_DROP, _SMALL_RISE = -0.01, 0.15
#: A session's two closes this far apart can be a stock dividend; below it, cents rounding.
_SMALL_STEP_EPS = 0.015
#: Stock dividends, in percent of the shares held. The shared classifier cannot name them (it
#: takes 21-for-20 for a spin-off), so they are named here, and only when the closes fit this well.
_STOCK_DIVIDENDS = (2, 3, 4, 5, 6, 7, 7.5, 8, 10, 12, 12.5, 15, 20)
_STOCK_DIVIDEND_TOLERANCE = 5e-4
_WINDOW_LEAD_DAYS = 10
_WINDOW_MAX_DAYS = 400

_READ_BUDGET_SECONDS = 10.0
#: A rule about to fire waits this long for its small-split check, then fires.
SMALL_READ_SECONDS = 4.0
_CONCURRENCY = 4
_MAX_READS = 40
_MEMO_OK_SECONDS, _MEMO_FAILED_SECONDS, _MEMO_MAX_SECONDS = 600.0, 60.0, 3600.0
_MEMO_MAX = 512
#: With the series unreadable for this long, the quote's own confirmation is enough: a real crash
#: must still reach the user when only the history endpoint is down.
_QUOTE_ALONE_AFTER_SECONDS = 1800.0


@dataclass(frozen=True)
class Verdict:
    kind: str
    #: What the split did to a holder's share count (3.0 for 3-for-1, 0.1 for 1-for-10).
    multiplier: float = 1.0
    #: The last session on the old share count: names the split in the notice's dedup key.
    since: str = ""
    why: str = ""


def _near(a: float, b: float) -> bool:
    return abs(math.log(a / b)) <= _NEAR


def _closer(x: float, a: float, b: float) -> bool:
    """Is ``x`` nearer to ``a`` than to ``b``, as a ratio?"""
    return abs(math.log(x / a)) < abs(math.log(x / b))


def could_be_a_split(last: float, price: float, previous_close: Optional[float]) -> bool:
    """Is there anything here to judge? Free, and False for every ordinary reading."""
    if looks_like_a_split(price, last):
        return True
    return (
        previous_close is not None
        and abs(price / last - 1.0) > _MOVED
        and looks_like_a_split(previous_close, last)
    )


def share_multiplier(observed: float) -> float:
    """The split behind an observed traded/restated ratio, exact when it can be named; 1.0 for a
    spin-off, which leaves the share count alone."""
    named = snap_to_rational(observed)
    return _share_multiplier(AdjustmentEvent(
        date="", observed=observed,
        numerator=named.numerator if named else None,
        denominator=named.denominator if named else None,
    ))


def judge(
    *, last: float, price: float, previous_close: Optional[float], bars: Sequence[Bar],
    seen_on: date, session: date,
) -> Verdict:
    """Pure. ``last`` was read on ``seen_on``; ``price`` belongs to ``session`` (both US Eastern).
    Every price is finite and positive."""
    bars = [b for b in bars if b[0] <= session.isoformat()]
    step = next((i for i in range(len(bars) - 1, -1, -1)
                 if abs(bars[i][1] / bars[i][2] - 1.0) > _STEP_EPS), None)
    if step is not None:
        day, traded, restated = bars[step]
        multiplier = share_multiplier(traded / restated)
        if multiplier == 1.0:
            return Verdict(REAL, why="spin_off")
        first_new = date.fromisoformat(bars[step + 1][0]) if step + 1 < len(bars) else session
        if seen_on > first_new + timedelta(days=1):
            on_old = False
        elif seen_on < date.fromisoformat(day):
            on_old = True
        else:
            # Around the split itself the clock cannot say which side the reading was on.
            on_old = _closer(last, traded, restated)
        if on_old:
            return _from_old_basis(last, price, multiplier, day)
        if (session - first_new).days <= _FLAP_DAYS and _near(price, traded) \
                and _closer(price, traded, restated):
            return Verdict(HOLD, why="price_back_on_the_old_share_count")
        return Verdict(REAL, why="after_the_split")

    before = [b for b in bars if b[0] < session.isoformat()]
    if previous_close is not None and before:
        day, traded, _ = before[-1]
        apart = not _near(traded, previous_close)
        # A close found among the stock's own traded closes is an ordinary close, only of
        # another session than the newest bar.
        if apart and all(abs(b[1] / previous_close - 1.0) > 0.02 for b in before):
            multiplier = share_multiplier(traded / previous_close)
            if snap_to_rational(traded / previous_close) is None and (
                    multiplier >= 3.0 or multiplier <= 1 / 3):
                multiplier = 1.0        # cents rounding: wait for the series' exact ratio
            if not _closer(last, traded, previous_close):
                return (Verdict(HOLD, why="price_back_on_the_old_share_count")
                        if _near(price, traded) else Verdict(REAL, why="after_the_split"))
            if multiplier == 1.0:
                return Verdict(HOLD, why="ratio_not_known_yet")
            return _from_old_basis(last, price, multiplier, day)
    if previous_close is not None and _near(last, previous_close):
        return Verdict(REAL, why="previous_close_agrees")
    if (previous_close is not None and before and seen_on.isoformat() >= before[-1][0]
            and _near(before[-1][1], previous_close)
            and not (_near(price, previous_close) and looks_like_a_split(price, last))):
        # The series and the quote agree on the last session's close, so the share count did not
        # change: the last reading was an after-hours move. Left out: a price that jumped back
        # ONTO that close, which is also what a split looks like while FMP is half restated.
        return Verdict(REAL, why="after_hours_move")
    if sum(1 for b in before if b[0] > seen_on.isoformat()) >= 2:
        return Verdict(REAL, why="series_settled")
    if previous_close is not None and any(_near(last, b[1]) for b in before):
        return Verdict(REAL, why="moved_over_missed_sessions")
    return Verdict(HOLD, why="unconfirmed")


def _from_old_basis(last: float, price: float, multiplier: float, day: str) -> Verdict:
    if _near(price, last) and _closer(price, last, last / multiplier):
        return Verdict(REAL, why="price_not_switched_yet")
    return Verdict(SPLIT, multiplier, day, "split")


def moved_enough(last: float, price: float) -> bool:
    """Could this move hide a small split at all? Keeps an ordinary crossing instant and free."""
    move = price / last - 1.0
    return move < _SMALL_DROP or move > _SMALL_RISE


def _step_multiplier(bars: Sequence[Bar], i: int) -> float:
    """The split behind session ``i``'s two closes, or 1.0 when it is not one. The closes before it
    that show the same ratio are added up, so rounding to the cent averages out."""
    observed = bars[i][1] / bars[i][2]
    traded = restated = 0.0
    for _, t, r in reversed(bars[max(0, i - 9):i + 1]):
        if abs(t / r / observed - 1.0) > 5e-3:
            break
        traded, restated = traded + t, restated + r
    pooled = traded / restated
    for percent in _STOCK_DIVIDENDS:
        known = 1 + percent / 100
        if abs(pooled / known - 1.0) <= _STOCK_DIVIDEND_TOLERANCE:
            return known
    return share_multiplier(pooled)


def small_split(
    *, last: float, price: float, bars: Sequence[Bar], seen_on: date, created_on: date,
    session: date,
) -> Optional[Verdict]:
    """The CONFIRMED split that a move too small for `judge` is, or None. Pure, and never HOLD.

    A verdict with ``why == SAME_DAY`` comes from a reading made after the last old session: the
    rule may have been converted already, which the caller must rule out.
    """
    bars = [b for b in bars if b[0] <= session.isoformat()]
    step = next((i for i in range(len(bars) - 1, -1, -1)
                 if abs(bars[i][1] / bars[i][2] - 1.0) > _SMALL_STEP_EPS), None)
    if step is None or bars[step][0] >= session.isoformat():
        return None
    day, traded, _ = bars[step]
    last_old = date.fromisoformat(day)
    first_new = date.fromisoformat(bars[step + 1][0]) if step + 1 < len(bars) else session
    if created_on > last_old or seen_on > first_new:
        return None                     # the line, or the reading, is on the new share count
    multiplier = _step_multiplier(bars, step)
    if not _closer(price, last / multiplier, last):
        return None                     # a spin-off (1.0); or the live price has not switched yet
    if seen_on <= last_old:
        return Verdict(SPLIT, multiplier, day, "small_split")
    # Read on the split's own day. Before the first trade the quote still carries the old close,
    # so only a reading that sits on that close is taken for one.
    if abs(math.log(last / traded)) > abs(math.log(multiplier)) / 2:
        return None
    return Verdict(SPLIT, multiplier, day, SAME_DAY)


def convert_price(value: float, multiplier: float) -> float:
    """``value`` per old share, per new share, at the precision a price is typed with."""
    out = value / multiplier
    return round(out, 2) if out >= 1 else float(f"{out:.6g}")


def split_name(multiplier: float) -> Optional[str]:
    """"3-for-1", "1-for-10 reverse"; None for a ratio with no short name."""
    ratio = Fraction(multiplier).limit_denominator(1000)
    if abs(float(ratio) / multiplier - 1.0) > 1e-9 or min(ratio.numerator, ratio.denominator) > 4:
        return None
    name = f"{ratio.numerator}-for-{ratio.denominator}"
    return name if multiplier > 1 else f"{name} reverse"


def split_title(symbol: str, multiplier: float) -> str:
    name = split_name(multiplier)
    if name:
        return f"{symbol} split {name}"
    percent = (multiplier - 1.0) * 100.0
    if any(abs(percent - known) < 1e-6 for known in _STOCK_DIVIDENDS):
        return f"{symbol} paid a {percent:.4g}% stock dividend"
    return f"{symbol} had a stock split"


# ── reads ───────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Read:
    at: float                       # time.monotonic()
    start: str
    bars: Optional[List[Bar]]       # None = could not be read
    tries: int


_memo: Dict[str, _Read] = {}
#: symbol -> its running read. One that outlasts the cycle goes on and answers the next one.
_running: Dict[str, "asyncio.Task[None]"] = {}
#: symbol -> time.monotonic() since when its series has been unreadable.
_unreadable_since: Dict[str, float] = {}


def _reset_for_tests() -> None:
    _memo.clear()
    _running.clear()
    _unreadable_since.clear()


def _fresh(hit: Optional[_Read], start: str) -> bool:
    if hit is None or start < hit.start:
        return False
    first = _MEMO_FAILED_SECONDS if hit.bars is None else _MEMO_OK_SECONDS
    return time.monotonic() - hit.at < min(_MEMO_MAX_SECONDS, first * 2 ** min(hit.tries, 10))


async def _read(symbol: str, start: str, end: str, gate: asyncio.Semaphore) -> None:
    bars: Optional[List[Bar]] = None
    try:
        async with gate:
            bars = await corporate_actions_source().get_daily_basis_or_none(symbol, start, end)
    except Exception as e:  # noqa: BLE001 — "could not read": the rules are held
        logger.warning("price alerts: split history failed for %s (%s: %s) — its price rules "
                       "are judged without it", symbol, type(e).__name__, e)
    now = time.monotonic()
    old = _memo.pop(symbol, None)
    same = old is not None and (old.bars is None) == (bars is None)
    _memo[symbol] = _Read(now, start, bars, old.tries + 1 if same else 0)
    if bars is None:
        _unreadable_since.setdefault(symbol, now)
    else:
        _unreadable_since.pop(symbol, None)
    while len(_memo) > _MEMO_MAX:
        gone = next(iter(_memo))
        _memo.pop(gone)
        _unreadable_since.pop(gone, None)


async def read_bars(
    wanted: Mapping[str, date], session: date, *, wait_seconds: Optional[float] = None,
    otherwise: str = "held until the next cycle",
) -> Dict[str, Optional[List[Bar]]]:
    """symbol -> its daily closes from before ``wanted[symbol]``; None where they could not be read
    in time. ``otherwise`` is what the caller does about those, for the log. Never raises."""
    budget = _READ_BUDGET_SECONDS if wait_seconds is None else wait_seconds
    gate = asyncio.Semaphore(_CONCURRENCY)
    floor = session - timedelta(days=_WINDOW_MAX_DAYS)
    starts = {s: max(d - timedelta(days=_WINDOW_LEAD_DAYS), floor).isoformat()
              for s, d in wanted.items()}
    due = [s for s in sorted(wanted) if not _fresh(_memo.get(s), starts[s])]
    if len(due) > _MAX_READS:
        logger.warning("price alerts: %d tickers to check for a split, past the cap of %d reads; "
                       "the rest are %s", len(due), _MAX_READS, otherwise)
    tasks = []
    for symbol in due[:_MAX_READS]:
        task = _running.get(symbol)
        if task is None or task.done():
            task = asyncio.create_task(_read(symbol, starts[symbol], session.isoformat(), gate),
                                       name=f"alert_split:{symbol}")
            _running[symbol] = task
            task.add_done_callback(
                lambda t, s=symbol: _running.pop(s, None) if _running.get(s) is t else None)
        tasks.append(task)
    if tasks:
        _done, late = await asyncio.wait(tasks, timeout=budget)
        if late:
            logger.warning("price alerts: %d split-history read(s) took over %.0fs — %s",
                           len(late), budget, otherwise)
    return {s: (_memo[s].bars if _fresh(_memo.get(s), starts[s]) else None) for s in wanted}


def without_series(symbol: str, last: float, previous_close: Optional[float]) -> Verdict:
    """The verdict while the series cannot be read: hold, until the quote alone is enough."""
    since = _unreadable_since.get(symbol)
    if (previous_close is not None and _near(last, previous_close) and since is not None
            and time.monotonic() - since >= _QUOTE_ALONE_AFTER_SECONDS):
        return Verdict(REAL, why="previous_close_agrees_series_unreadable")
    return Verdict(HOLD, why="series_unreadable")


def read_on(rule: Mapping[str, Any], session: date) -> date:
    """The US Eastern day of the rule's last reading. `updated_at` moves with every stored reading
    and every edit, and stays put while a rule is held."""
    return _day_of(rule, ("updated_at", "created_at"), session)


def created_on(rule: Mapping[str, Any], session: date) -> date:
    """The US Eastern day the rule was made; ``session`` when unknown."""
    return _day_of(rule, ("created_at",), session)


def _day_of(rule: Mapping[str, Any], keys: Sequence[str], session: date) -> date:
    for key in keys:
        raw = rule.get(key)
        try:
            at = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            continue
        at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
        return min(at.astimezone(ET).date(), session)
    return session
