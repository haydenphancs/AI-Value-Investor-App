"""What a holding entered as a DOLLAR AMOUNT is worth now (owner 2026-12-18: "when the value is
changed, it should recalculate based on the new value right?", "Build both parts").

A holding is entered as shares or as dollars. Shares x the live price always moved; an amount was
used exactly as typed, forever. Now the amount is turned into the shares it bought at the price of
the moment it was typed (`portfolio_amount_basis`, migration 221), and its value is those shares x
the live price. `PortfolioInsightsService._read_portfolio` is the one reader, so the score, the
Snapshots weights, the weekly summary and the portfolio chat all see the same value.

`portfolio_items.market_value` stays what the user TYPED. The switch off, the table missing or a
row never started all read as it. A database that is briefly unreachable does not: the whole read
fails, as it does for the holdings themselves, so a moved amount never snaps back to the typed one.

STOCK SPLITS. After a 10:1 split the price is a tenth and the holder has ten times the shares; the
implied shares must be multiplied too, or the holding looks like it crashed. FMP's split calendar
is outside the licence, so splits come from `corporate_actions_service` (two price series per
symbol and window). They are read only when it can matter: the price jumped since the row was last
checked (`_QUIET_LOW` .. `_QUIET_HIGH`), or that was more than `_ALWAYS_CHECK_DAYS` ago. The row is
moved forward every `_ROLL_DAYS`, so the distance stays short and an ordinary gain cannot hide a
split. The price series confirm a split only once its first session is in them, so a jump the
settled closes do not explain is never stored, and a very large one (a halving, a doubling) keeps
the last settled value until they do, about two days.

Known limits: a stock dividend of about 10% or less looks like an ordinary move and is missed, and
a real one-day halving or doubling shows after those two days.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from app.config import settings
from app.services.asset_class import uses_coingecko_price
from app.services.corporate_actions_service import (
    AdjustmentEvent,
    ShareBasisHistory,
    corporate_actions_source,
)
from app.services.price_service import price_source
from app.utils.supabase_async import sb_exec
from app.utils.supabase_errors import is_transient_supabase_error, retry_idempotent_async

logger = logging.getLogger(__name__)

TABLE = "portfolio_amount_basis"
_COLUMNS = "ticker,entered_amount,implied_shares,last_price,last_price_at"
_ET = ZoneInfo("America/New_York")

#: Price now / price at the last check inside this band = no split to look for. The smallest split
#: looked for is 6:5 (x0.833); the band leaves room for an ordinary few-day move.
_QUIET_LOW, _QUIET_HIGH = 0.87, 1.15
#: A jump outside this band that the settled closes do not explain is not believed yet.
_SUSPECT_LOW, _SUSPECT_HIGH = 0.55, 1.8
#: An adjustment that is no nameable split is a spin-off (the share count stands) unless it is this
#: large: then it is a share split past the classifier's range (a 1-for-150).
_UNNAMED_SPLIT_FACTOR = 3.0
#: Split ratios the shared classifier leaves unnamed on purpose (its `_MIN_TERM`: a wrong name there
#: invents a whale's trade). Named here alone, and only this close: real splits are within 3e-4 of
#: their ratio, GE Vernova's spin-off (1.252967) is 2.4e-3 from 5:4.
_SMALL_SPLITS = (6 / 5, 5 / 4, 4 / 3, 5 / 3, 7 / 4)
_SMALL_SPLIT_TOLERANCE = 1e-3
_ROLL_DAYS = 3
_ALWAYS_CHECK_DAYS = 10
#: The price series are final this many days back (the vendor restates them after a split).
_SETTLE_DAYS = 2
#: A split this close to the last check can be on either side of it (the quote can carry the new
#: price before the open, or the old one after it): decided by the price, not by the clock.
_NEAR_DAYS = 3

_SPLIT_BUDGET_SECONDS = 6.0
_SPLIT_CONCURRENCY = 3
_MAX_SPLIT_LOOKUPS = 12
_WRITE_TIMEOUT_SECONDS = 3.0

_HISTORY_OK_TTL = 6 * 3600.0
#: A symbol that keeps failing is asked less and less often: 10 min, 20, 40 … up to 5 h 20.
_HISTORY_FAILED_TTL = 600.0
_HISTORY_FAILED_DOUBLINGS = 5
_HISTORY_MEMO_MAX = 512
_HistoryKey = Tuple[str, str, str]
#: (symbol, from, to) -> (stamp, history or None). None = could not look (asked again sooner).
_history_memo: Dict[_HistoryKey, Tuple[float, Optional[ShareBasisHistory]]] = {}
#: symbol -> failed reads in a row (across days: the key changes daily).
_history_failures: Dict[str, int] = {}
_history_inflight: Dict[_HistoryKey, "asyncio.Task[Optional[ShareBasisHistory]]"] = {}

_MISSING_TABLE_CODES = ("PGRST205", "42P01")
_MISSING_TABLE_RETRY_SECONDS = 300.0
_table_missing_at: Optional[float] = None

#: Saves' follow-up pricing: kept referenced so a task is not collected while it runs.
_start_tasks: Set["asyncio.Task[None]"] = set()


# ── Pure core ───────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class AmountBasis:
    entered: float
    shares: float
    last_price: float
    last_price_at: datetime


@dataclass(frozen=True)
class Settled:
    """A holding's value now, and the basis to store (None = leave the stored one alone)."""

    value: float
    store: Optional[AmountBasis] = None
    why: str = ""


def _positive(x: Any) -> Optional[float]:
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def same_amount(a: Any, b: Any) -> bool:
    """Two typed amounts are the same to the cent (the column is numeric(20,2))."""
    x, y = _positive(a), _positive(b)
    return x is not None and y is not None and abs(round(x, 2) - round(y, 2)) < 0.005


def parse_basis(row: Any) -> Optional[AmountBasis]:
    """A stored row, or None when any part of it is unusable (it is then rebuilt)."""
    if not isinstance(row, Mapping):
        return None
    entered, shares, price = (_positive(row.get(k))
                              for k in ("entered_amount", "implied_shares", "last_price"))
    raw_at = row.get("last_price_at")
    if entered is None or shares is None or price is None or not isinstance(raw_at, str):
        return None
    try:
        at = datetime.fromisoformat(raw_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return AmountBasis(entered, shares, price,
                       at if at.tzinfo else at.replace(tzinfo=timezone.utc))


def _et_date(at: datetime) -> date:
    return at.astimezone(_ET).date()


def _in_band(ratio: float, low: float, high: float) -> bool:
    return low <= ratio <= high


def needs_history(basis: AmountBasis, price: float, now: datetime) -> bool:
    """A split could be hiding between the last check and now."""
    return (not _in_band(price / basis.last_price, _QUIET_LOW, _QUIET_HIGH)
            or now - basis.last_price_at > timedelta(days=_ALWAYS_CHECK_DAYS))


def _share_multiplier(ev: AdjustmentEvent) -> float:
    """What the event did to a holder's share count (1.0 for a spin-off)."""
    ratio = _positive(ev.ratio)
    if ratio is not None:
        return ratio
    observed = _positive(ev.observed) or 1.0
    for known in _SMALL_SPLITS:
        if abs(observed / known - 1.0) <= _SMALL_SPLIT_TOLERANCE:
            return known
    extreme = observed >= _UNNAMED_SPLIT_FACTOR or observed <= 1.0 / _UNNAMED_SPLIT_FACTOR
    return observed if extreme else 1.0


def _closer_to_old(price: float, old: float, new: float) -> bool:
    return abs(math.log(price / old)) < abs(math.log(price / new))


def split_factor(history: ShareBasisHistory, basis: AmountBasis) -> float:
    """The share multiplier of every split since the last check. An event's ``date`` is its first
    session on the new share count."""
    seen_on = _et_date(basis.last_price_at)
    factor = 1.0
    for ev in history.events:
        multiplier = _share_multiplier(ev)
        try:
            gap = (date.fromisoformat(ev.date) - seen_on).days
        except ValueError:
            continue
        if multiplier == 1.0:
            continue
        before = [d for d in history.closes if d < ev.date]
        if abs(gap) <= _NEAR_DAYS and before:
            old = history.closes[max(before)]
            since_check = _closer_to_old(basis.last_price, old, old / multiplier)
        else:
            since_check = gap > 0
        if since_check:
            factor *= multiplier
    return factor


def settled_close(history: ShareBasisHistory, now: datetime) -> Optional[Tuple[date, float]]:
    """(day, close) of the newest final close, on today's share count; None when the series holds
    none."""
    cutoff = (_et_date(now) - timedelta(days=_SETTLE_DAYS)).isoformat()
    final = [d for d in history.closes if d <= cutoff]
    if not final:
        return None
    last = max(final)
    close = history.closes[last]
    for ev in history.events:
        if ev.date > last:
            close /= _positive(ev.observed) or 1.0
    value = _positive(close)
    return None if value is None else (date.fromisoformat(last), value)


def settle(
    entered: float, price: Optional[float], basis: Optional[AmountBasis], now: datetime,
    *, history: Optional[ShareBasisHistory] = None, can_split: bool = True,
) -> Settled:
    """What ``entered`` dollars are worth at ``price``. ``history``: the share-count adjustments
    since the last check, None when they were not or could not be read (`needs_history` says when
    they matter). Pure; the value is always finite and positive."""
    if basis is None or not same_amount(basis.entered, entered):
        if price is None:
            return Settled(entered, why="no_price")
        shares = _positive(entered / price)
        if shares is None:
            return Settled(entered, why="unusable")
        return Settled(entered, AmountBasis(entered, shares, price, now), "started")

    kept = _positive(basis.shares * basis.last_price)
    if kept is None:
        return Settled(entered, why="unusable")
    if price is None:
        return Settled(kept, why="no_price")

    def at_price(shares: float, why: str, *, store: bool) -> Settled:
        value = _positive(shares * price)
        if value is None or _positive(shares) is None:
            return Settled(kept, why="unusable")
        return Settled(value, AmountBasis(basis.entered, shares, price, now) if store else None, why)

    if not can_split or not needs_history(basis, price, now):
        due = now - basis.last_price_at >= timedelta(days=_ROLL_DAYS)
        return at_price(basis.shares, "live", store=due)

    final = settled_close(history, now) if history is not None else None
    if history is None or final is None:
        # Could not look: an ordinary move is followed (and asked about again), a jump is not.
        if _in_band(price / basis.last_price, _SUSPECT_LOW, _SUSPECT_HIGH):
            return at_price(basis.shares, "unchecked", store=False)
        return Settled(kept, why="held_unread")

    factor = split_factor(history, basis)
    shares = basis.shares * factor
    # What the price is measured against: the newest one known to be right. A check made after that
    # close is newer than it (an amount typed on the day of a big move belongs to THAT price); on
    # the same day either can be, so the one nearer to the price now.
    day, known = final
    seen_on, seen = _et_date(basis.last_price_at), _positive(basis.last_price / factor) or known
    if seen_on > day or (seen_on == day and _closer_to_old(price, seen, known)):
        known = seen
    jump = price / known
    if _in_band(jump, _QUIET_LOW, _QUIET_HIGH):
        return at_price(shares, "checked", store=True)
    if _in_band(jump, _SUSPECT_LOW, _SUSPECT_HIGH):
        return at_price(shares, "unsettled", store=False)
    return Settled(_positive(shares * known) or kept, why="held")


# ── Split history reads ─────────────────────────────────────────────────────────────────


def _history_key(symbol: str, since: datetime, now: datetime) -> _HistoryKey:
    """The window starts on the 1st of a month, at least 10 days before the last check (there must
    be a bar before the split), so users whose rows were checked on different days share one read."""
    start = (_et_date(since) - timedelta(days=10)).replace(day=1)
    return symbol, start.isoformat(), _et_date(now).isoformat()


def _memo_get(key: _HistoryKey) -> Tuple[bool, Optional[ShareBasisHistory]]:
    hit = _history_memo.get(key)
    if hit is None:
        return False, None
    again = max(0, _history_failures.get(key[0], 1) - 1)
    ttl = (_HISTORY_FAILED_TTL * 2 ** min(again, _HISTORY_FAILED_DOUBLINGS)
           if hit[1] is None else _HISTORY_OK_TTL)
    return (True, hit[1]) if time.monotonic() - hit[0] < ttl else (False, None)


async def _read_history(key: _HistoryKey, gate: asyncio.Semaphore) -> Optional[ShareBasisHistory]:
    """One symbol's history, remembered (a failure for a shorter time). Raises only a cancel."""
    try:
        async with gate:
            got = await corporate_actions_source().get_share_basis_or_none(*key)
    except Exception as e:  # noqa: BLE001 — "could not look", logged; the caller degrades
        logger.warning("[live_amounts] split history failed for %s: %s: %s",
                       key[0], type(e).__name__, e)
        got = None
    if len(_history_memo) >= _HISTORY_MEMO_MAX:
        oldest = sorted(_history_memo, key=lambda k: _history_memo[k][0])
        for old in oldest[:_HISTORY_MEMO_MAX // 4]:
            _history_memo.pop(old, None)
    if got is None:
        _history_failures[key[0]] = _history_failures.get(key[0], 0) + 1
    else:
        _history_failures.pop(key[0], None)
    _history_memo[key] = (time.monotonic(), got)
    return got


async def _read_histories(
    wanted: Mapping[str, datetime], now: datetime, portfolio_id: str,
) -> Dict[str, Optional[ShareBasisHistory]]:
    """symbol -> its split history since the last check; None where it could not be read in time.
    Reads are shared between callers and outlive one request's budget, so a slow one answers the
    next read."""
    out: Dict[str, Optional[ShareBasisHistory]] = {}
    tasks: Dict[str, "asyncio.Task[Optional[ShareBasisHistory]]"] = {}
    gate = asyncio.Semaphore(_SPLIT_CONCURRENCY)
    skipped = 0
    for symbol in sorted(wanted):
        key = _history_key(symbol, wanted[symbol], now)
        known, out[symbol] = _memo_get(key)
        if known:
            continue
        task = _history_inflight.get(key)
        if task is None:
            if len(tasks) >= _MAX_SPLIT_LOOKUPS:
                skipped += 1
                continue
            task = asyncio.create_task(_read_history(key, gate), name=f"split_history:{symbol}")
            _history_inflight[key] = task
            # From the task's own end, so one cancelled before it ran clears too.
            task.add_done_callback(lambda _t, k=key: _history_inflight.pop(k, None))
        tasks[symbol] = task
    if skipped:
        logger.warning("[live_amounts] portfolio=%s: %d split lookups past the cap of %d wait for "
                       "a later read", portfolio_id, skipped, _MAX_SPLIT_LOOKUPS)
    if tasks:
        await asyncio.wait(set(tasks.values()), timeout=_SPLIT_BUDGET_SECONDS)
        for symbol, task in tasks.items():
            if task.done() and not task.cancelled():
                out[symbol] = task.result()
    return out


# ── The table ───────────────────────────────────────────────────────────────────────────


def _note_table_error(e: BaseException, what: str, portfolio_id: str) -> None:
    """One warning per failure; a MISSING table (the migration is not applied) is remembered for a
    few minutes so every read does not ask and log again."""
    global _table_missing_at
    text = f"{getattr(e, 'code', '') or ''} {e}"
    if any(code in text for code in _MISSING_TABLE_CODES):
        _table_missing_at = time.monotonic()
        logger.warning(
            "[live_amounts] %s is missing (migration 221 not applied) — dollar amounts stay as "
            "typed; asked again in %.0fs", TABLE, _MISSING_TABLE_RETRY_SECONDS)
        return
    logger.warning("[live_amounts] %s failed portfolio=%s: %s: %s",
                   what, portfolio_id, type(e).__name__, e)


def _available() -> bool:
    return bool(settings.PORTFOLIO_LIVE_AMOUNTS_ENABLED) and (
        _table_missing_at is None
        or time.monotonic() - _table_missing_at > _MISSING_TABLE_RETRY_SECONDS)


async def read_bases(sb: Any, portfolio_id: str) -> Optional[Dict[str, Optional[AmountBasis]]]:
    """UPPERCASE ticker -> its stored basis (None for an unusable row); None when the feature is
    off or the table cannot be read at all (missing, refused): every amount then stays as typed
    and nothing is written. Raises when the database is briefly unreachable, retries included: the
    typed amounts would then be a wrong answer, and the holdings' own read fails the same way."""
    if not _available():
        return None
    try:
        res = await retry_idempotent_async(
            lambda: sb.table(TABLE).select(_COLUMNS).eq("portfolio_id", portfolio_id).execute(),
            what=f"amount basis read portfolio={portfolio_id}", logger=logger)
        return {str(r.get("ticker") or "").strip().upper(): parse_basis(r)
                for r in (res.data or []) if isinstance(r, Mapping)}
    except Exception as e:  # noqa: BLE001 — degrades to the typed amounts, logged
        if is_transient_supabase_error(e):
            raise
        _note_table_error(e, "read", portfolio_id)
        return None


async def _store(sb: Any, portfolio_id: str, changes: Mapping[str, AmountBasis]) -> None:
    """Best effort. Each row is complete and consistent in itself (its shares belong to its price),
    so of two writers the last one wins without harm."""
    rows = [{"portfolio_id": portfolio_id, "ticker": t, "entered_amount": round(b.entered, 2),
             "implied_shares": b.shares, "last_price": b.last_price,
             "last_price_at": b.last_price_at.isoformat()} for t, b in changes.items()]
    try:
        await asyncio.wait_for(
            sb_exec(sb.table(TABLE).upsert(rows, on_conflict="portfolio_id,ticker")),
            timeout=_WRITE_TIMEOUT_SECONDS)
    except Exception as e:  # noqa: BLE001 — the values stand; the next read stores again
        _note_table_error(e, "write", portfolio_id)


# ── The two entry points ────────────────────────────────────────────────────────────────


async def live_amounts(
    sb: Any, portfolio_id: str, entered: Mapping[str, float], prices: Mapping[str, float],
    bases: Mapping[str, Optional[AmountBasis]], *, now: Optional[datetime] = None,
) -> Dict[str, float]:
    """UPPERCASE ticker -> what its typed amount is worth now. ``entered``: the holdings entered as
    dollars; ``prices``: live prices (absent = no price); ``bases``: `read_bases`' answer. Never
    raises: a failure leaves every amount as typed."""
    now = now or datetime.now(timezone.utc)
    try:
        coins = {t for t in entered if uses_coingecko_price(t)}
        wanted: Dict[str, datetime] = {}
        for t, amount in entered.items():
            basis, price = bases.get(t), prices.get(t)
            if (t not in coins and basis is not None and price is not None
                    and same_amount(basis.entered, amount) and needs_history(basis, price, now)):
                wanted[t] = basis.last_price_at
        histories = await _read_histories(wanted, now, portfolio_id) if wanted else {}
        out: Dict[str, float] = {}
        changes: Dict[str, AmountBasis] = {}
        for t, amount in entered.items():
            done = settle(amount, prices.get(t), bases.get(t), now,
                          history=histories.get(t), can_split=t not in coins)
            out[t] = done.value
            if done.store is not None:
                changes[t] = done.store
            if t in wanted:
                logger.info("[live_amounts] portfolio=%s %s: %s (last checked %s)",
                            portfolio_id, t, done.why, wanted[t].isoformat(timespec="minutes"))
    except Exception as e:  # noqa: BLE001 — the typed amounts are still a valid answer
        logger.exception("[live_amounts] failed portfolio=%s — amounts stay as typed: %s: %s",
                         portfolio_id, type(e).__name__, e)
        return {t: float(v) for t, v in entered.items()}
    if changes:
        await _store(sb, portfolio_id, changes)
    return out


async def _start(sb: Any, portfolio_id: str, amounts: Mapping[str, float]) -> None:
    try:
        quotes, _failed = await price_source().get_quotes_checked(sorted(amounts))
        prices = {t: p for t in amounts if (p := _positive((quotes.get(t) or {}).get("price")))}
        await live_amounts(sb, portfolio_id, amounts, prices, {})
    except Exception as e:  # noqa: BLE001 — the next read starts them from its own price
        logger.warning("[live_amounts] start failed portfolio=%s: %s: %s",
                       portfolio_id, type(e).__name__, e)


async def restart(
    sb: Any, portfolio_id: str, amounts: Mapping[str, float], cleared: Iterable[str],
) -> None:
    """The user typed these dollar amounts just now: each starts again from today's price (read in
    the background). ``cleared`` = holdings that no longer are dollar amounts. Never raises: a row
    that could not be dropped is rebuilt by the next read, unless the same amount was typed again."""
    typed = {t.strip().upper(): float(v) for t, v in amounts.items() if _positive(v)}
    gone: List[str] = sorted({t.strip().upper() for t in (*amounts, *cleared)})
    if not gone or not _available():
        return
    try:
        await retry_idempotent_async(
            lambda: sb.table(TABLE).delete().eq("portfolio_id", portfolio_id)
            .in_("ticker", gone).execute(),
            what=f"amount basis delete portfolio={portfolio_id}", logger=logger)
    except Exception as e:  # noqa: BLE001
        _note_table_error(e, "delete", portfolio_id)
        return
    if typed:
        task = asyncio.create_task(
            _start(sb, portfolio_id, typed), name=f"live_amounts:{portfolio_id}")
        _start_tasks.add(task)
        task.add_done_callback(_start_tasks.discard)
