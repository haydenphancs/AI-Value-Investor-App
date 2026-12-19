"""The day change's previous close on a stock-split day, for the BATCH readers.

THE FAULT (2026-12-19)
----------------------
A batch day change divides the live screener price by the close stored in
`market_close_snapshot`. On the first session after a split the price is already on the new
share count while the stored close can still be on the old one, so a 3-for-1 split reads about
-66% and a 1-for-10 reverse split about +900%: on Home, Tracking, the widgets, the movers, the
portfolio, and in percent-move alerts.

WHAT FMP DOES (measured 2026-12-19 on DCX 1:5, ZYN 1:12, WFF 1:10 and COOT 1:80, all effective
12-18)
* `batch-eod` RESTATES the session before a split: ZYN's stored 12-17 close is 2.58, its raw
  close that day was 0.215. The hourly ingest reads both sessions in one cycle, so once FMP has
  restated them the stored pair is on one basis and the fault heals itself. The fault lives from
  the moment FMP's price switches until that ingest, and can return the other way round when the
  close is restated first.
* `/stable/profile`'s `change` is measured from the RESTATED close (4 of 4).

THE RULE
--------
A change too large to pass unread (`looks_like_a_split`) is checked against the single-symbol
quote, whose previous close already follows the one definition of the daily change
(`PriceService.with_plain_change`: the plain stored close, or FMP's own when the two are over
15% apart, i.e. a split). The batch reader then divides by THAT close, so a tile and the
symbol's own page agree. Until it is checked, or when the quote cannot settle it, the change is
UNKNOWN (None), never a fabricated crash or jump. A genuine large move is confirmed by the same
check and shown.

COST: one profile call per large mover, asked again after 10, 20, 40 ... minutes (a check made
before FMP restated its own figures must not stand all day). About 25-70 symbols a day are that
large, so roughly 150-300 calls a day, shared by every reader in the process.

NOT COVERED: a split smaller than the limits below (a 10% stock dividend), and the case where
FMP's profile itself still measures from the old close; the repeat checks shorten that one.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

#: A change outside this band is checked. The smallest common splits are 5-for-4 (-20%) and
#: 2-for-3 / 1-for-2 (+50% / +100%); the band leaves room for the day's own move on top.
_DROP_PCT, _RISE_PCT = -15.0, 40.0
#: The quote's price and the batch price must be on one share basis before the quote's
#: previous close can be used. Also the gap past which two closes are not the same close.
_MAX_GAP = 0.15
#: The first repeat of an answered check, then doubled each time up to the ceiling.
_RECHECK_SECONDS, _RECHECK_MAX_SECONDS = 600.0, 4 * 3600.0
#: The first retry of a check that settled nothing, doubled up to the ceiling.
_RETRY_SECONDS, _RETRY_MAX_SECONDS = 60.0, 3600.0
#: How long a batch read waits for checks nobody has made yet. They go on in the background.
_WAIT_SECONDS = 2.0
_CONCURRENCY = 8
#: New checks one read may start, largest moves first. On a crash day with hundreds of large
#: moves the rest read "unknown" and are started by the next reads, a minute apart.
_MAX_NEW_CHECKS = 60
_MAX_VERDICTS = 4096

#: (the stored close in use, its row's trade_date): a restated or newer close is a new question.
CloseKey = Tuple[float, str]
ReadQuote = Callable[[str], Awaitable[Optional[Mapping[str, Any]]]]


@dataclass(frozen=True)
class _Verdict:
    key: CloseKey
    previous_close: Optional[float]     # None = could not be settled
    next_check: float                   # time.monotonic()
    tries: int
    price: float                        # the live price it was made at

    def answers(self, key: CloseKey, price: float) -> bool:
        """Does this verdict still answer for `price` against the stored close `key`?

        A restated or newer close is a new question. So is a confirmed REAL move whose price has
        since jumped by the size of a split: the split may have arrived after the check.
        """
        if self.key != key:
            return False
        return not (self.previous_close == key[0] and looks_like_a_split(price, self.price))


_verdicts: Dict[str, _Verdict] = {}
#: symbol -> (its running check, the time.monotonic() it started at).
_checks: Dict[str, Tuple["asyncio.Task[None]", float]] = {}


def _reset_for_tests() -> None:
    _verdicts.clear()
    _checks.clear()


def _positive(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) and out > 0 else None


def looks_like_a_split(price: float, previous_close: float) -> bool:
    """Is this change too large to pass without a check?"""
    pct = (price / previous_close - 1.0) * 100.0
    return pct <= _DROP_PCT or pct >= _RISE_PCT


def settle_previous_close(
    price: float, stored: float, quote: Optional[Mapping[str, Any]],
) -> Optional[float]:
    """The close to measure `price` from, or None when `quote` cannot settle it. Pure.

    None when the quote has no price or no previous close (an outage, an inactive listing);
    when its price is on another share basis than the batch price (one feed has switched, the
    other has not, so neither close fits the batch price for certain); or when it claims no
    change at all beside a stored close far away (a blank change reads the same as a flat day).
    """
    if not isinstance(quote, Mapping):
        return None
    quoted = _positive(quote.get("price"))
    previous = _positive(quote.get("previousClose"))
    if quoted is None or previous is None:
        return None
    if abs(price / quoted - 1.0) > _MAX_GAP:
        return None
    if abs(previous - stored) <= stored * _MAX_GAP:
        return stored
    if abs(quoted - previous) <= previous * 1e-9:
        return None
    return previous


def _backoff(first: float, ceiling: float, tries: int) -> float:
    return min(ceiling, first * (2 ** min(tries, 16)))


def _store(symbol: str, key: CloseKey, settled: Optional[float], price: float) -> None:
    old = _verdicts.get(symbol)
    if old is not None and not old.answers(key, price):
        old = None
    now = time.monotonic()
    if settled is None:
        if old is not None and old.previous_close is not None:
            # A failed REPEAT does not undo an answer.
            settled, tries = old.previous_close, old.tries
        else:
            tries = old.tries + 1 if old is not None else 0
        wait = _backoff(_RETRY_SECONDS, _RETRY_MAX_SECONDS, tries)
    else:
        answered = old is not None and old.previous_close is not None
        tries = old.tries + 1 if answered else 0
        wait = _backoff(_RECHECK_SECONDS, _RECHECK_MAX_SECONDS, tries)
        if settled != key[0] and (old is None or old.previous_close != settled):
            logger.warning(
                "split_day: %s — stored close %.4f (%s) is on another share basis than the live "
                "price %.4f; day change measured from %.4f",
                symbol, key[0], key[1] or "undated", price, settled,
            )
    _verdicts.pop(symbol, None)         # re-inserted last, so the oldest is evicted first
    _verdicts[symbol] = _Verdict(key, settled, now + wait, tries, price)
    while len(_verdicts) > _MAX_VERDICTS:
        _verdicts.pop(next(iter(_verdicts)))


async def _check(
    symbol: str, price: float, key: CloseKey, read_quote: ReadQuote, gate: asyncio.Semaphore,
) -> None:
    """One check, stored. Never raises: a failure is stored as "could not be settled"."""
    settled: Optional[float] = None
    try:
        async with gate:
            quote = await read_quote(symbol)
        settled = settle_previous_close(price, key[0], quote)
        if settled is None:
            logger.info("split_day: %s at %.4f against a stored close of %.4f could not be "
                        "settled — its day change reads as unknown", symbol, price, key[0])
    except Exception as e:  # noqa: BLE001 — a failed check leaves the change unknown
        logger.warning("split_day: check failed for %s (%s: %s) — its day change reads as "
                       "unknown", symbol, type(e).__name__, e)
    finally:
        if (_checks.get(symbol) or (None,))[0] is asyncio.current_task():
            _checks.pop(symbol, None)
    _store(symbol, key, settled, price)


async def settled_previous_closes(
    rows: Mapping[str, Tuple[float, float, Optional[str]]],
    read_quote: ReadQuote,
    *,
    wait_seconds: Optional[float] = None,
) -> Dict[str, Optional[float]]:
    """The previous close to use INSTEAD of the stored one, for the symbols that need it.

    ``rows`` maps symbol -> (live price, the stored close picked for it, that row's trade_date).
    Pass every priced row: an ordinary move costs one comparison and is absent from the answer,
    which means "keep the stored close". A present value of None means "unknown". Only checks
    nobody has made yet are waited for; a repeat runs in the background on the old answer.
    """
    out: Dict[str, Optional[float]] = {}
    fresh: Dict[str, Tuple[float, CloseKey]] = {}
    repeat: Dict[str, Tuple[float, CloseKey]] = {}
    now = time.monotonic()
    for symbol, (price, stored, trade_date) in rows.items():
        if not (price > 0 and stored > 0):
            continue
        key = (stored, str(trade_date or "")[:10])
        verdict = _verdicts.get(symbol)
        if verdict is not None and not verdict.answers(key, price):
            verdict = None
        large = looks_like_a_split(price, stored)
        if verdict is None:
            if large:
                out[symbol] = None
                fresh[symbol] = (price, key)
            continue
        if verdict.previous_close is None and not large:
            continue
        # A settled split stands even once the raw change has shrunk into the quiet band (a
        # 1-for-2 reverse split and a 35% fall leave +30%).
        out[symbol] = verdict.previous_close
        if large and now >= verdict.next_check:
            (repeat if verdict.previous_close is not None else fresh)[symbol] = (price, key)
    if not fresh and not repeat:
        return out

    loop = asyncio.get_running_loop()
    gate = asyncio.Semaphore(_CONCURRENCY)
    waiting, started, skipped = [], 0, 0
    budget = _WAIT_SECONDS if wait_seconds is None else wait_seconds
    wait_until = now
    for group in (fresh, repeat):
        for symbol in sorted(group, key=lambda s: -abs(math.log(group[s][0] / group[s][1][0]))):
            price, key = group[symbol]
            task, since = _checks.get(symbol) or (None, now)
            if task is None or task.done() or task.get_loop() is not loop:
                if started >= _MAX_NEW_CHECKS:
                    skipped += 1
                    continue
                started += 1
                task = loop.create_task(_check(symbol, price, key, read_quote, gate),
                                        name=f"split_day:{symbol}")
                since = now
                _checks[symbol] = (task, since)     # the strong reference
            if group is fresh:
                waiting.append(task)
                # Measured from the check's own start: one hung call must not cost every
                # later read the whole wait again.
                wait_until = max(wait_until, since + budget)
    if skipped:
        logger.warning("split_day: %d large moves past the cap of %d checks wait for the next "
                       "read (unknown until then)", skipped, _MAX_NEW_CHECKS)
    if waiting:
        # `asyncio.wait` leaves the checks running when the time is up or the caller is cancelled.
        await asyncio.wait(waiting, timeout=max(0.0, wait_until - now))
        for symbol, (_price, key) in fresh.items():
            verdict = _verdicts.get(symbol)
            if verdict is not None and verdict.key == key:
                out[symbol] = verdict.previous_close
    return out
