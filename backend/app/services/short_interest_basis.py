"""Short interest on ONE share basis: the counts of every settlement in today's shares.

WHY (2026-12-20)
----------------
The exchange reports each settlement's short position as it stood that day, so a stock split
multiplies the series: SNDK went from 5,326,599 to 58,099,017 shares short across its split and
the report printed "+869% vs 3mo" in red, with a paid paragraph about "a sudden surge in fresh
bearish bets". On one basis the position had barely moved.

`app/integrations/finra_short_interest.py` stays a thin client and its two caches stay RAW. This
module restates a COPY on read, so nothing is ever multiplied twice.

THE RULES
---------
* A split is never inferred from the size of a jump. A large step between two settlements (or a
  large 3-month change) only decides whether the split history is READ, because that read costs
  two price-series calls. Real surges (CRM 3.4x, NYAX 3.2x) are looked up, have no split, and come
  back untouched.
* A settlement dated before a split's first session is on the old share count; one on that day or
  later is on the new one.
* When the history could not be read, the 3-month change AND the series go together. A change with
  no series reads as a broken row to `_is_stale_finra_snapshot` and to the report cache, which
  would rebuild it forever.
* Days to cover is a ratio of two counts on one basis: never touched.
* A split since the newest settlement shows nowhere in the series. It comes from the look each
  screen makes once a day (`CorporateActionsService.get_running_split_rows`), and the float the
  count is divided by can be late as well: `on_one_share_basis` brings both to today's shares, or
  says that nobody can tell.

NOT COVERED: a split under about 4-for-3 between two settlements, and an ADR's since the newest one
(every screen leaves ADRs alone, as it does their insiders).
"""

from __future__ import annotations

import logging
import math
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.services._insider_common import (
    insider_window_cutoff,
    new_split_steps,
    restated_share_count,
    split_steps,
)
from app.services.corporate_actions_service import corporate_actions_source
from app.services.free_float import counts_far_fewer, same_count

logger = logging.getLogger(__name__)

#: A step between two settlements a split could explain: worth reading the split history for.
JUMP_UP, JUMP_DOWN = 1.4, 0.72
#: The integration's own 3-month rule (`finra_short_interest._fetch_from_finra`).
_CHANGE_TARGET_DAYS, _CHANGE_TOLERANCE_DAYS = 90, 45
#: A price session before the oldest settlement, so a split right after it can be seen.
_LEAD_DAYS = 10
#: On a restated copy: the split rows its counts were restated for, so that a second pass over it
#: (a cached bundle) multiplies by none of them again.
RESTATED_KEY = "_split_restated"
#: FMP's own counts have changed to the new shares this many days after a split
#: (`holders_service._SPLIT_SETTLES_DAYS`).
_FMP_SETTLES_DAYS = 7
#: FMP's count of a 13F day was up to 2.5 times too small (84 companies, 2026-12-31). A company that
#: splits its shares further has not tripled their number since; one before a reverse split can have.
_MOST_GROWN = 3.0

_Point = Tuple[date, float]


def _number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def _day(value: Any) -> Optional[date]:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _points(si: Dict[str, Any]) -> List[_Point]:
    """The readable settlements, oldest first."""
    history = si.get("history")
    out: List[_Point] = []
    for row in history if isinstance(history, (list, tuple)) else []:
        if not isinstance(row, dict):
            continue
        day, shares = _day(row.get("settlement_date")), _number(row.get("shares_short"))
        if day is not None and shares is not None and shares >= 0:
            out.append((day, shares))
    return sorted(out)


def _is_jump(old: float, new: float) -> bool:
    if old <= 0 or new <= 0:
        return False
    ratio = new / old
    return ratio >= JUMP_UP or ratio <= JUMP_DOWN


def _jump_spans(points: List[_Point]) -> List[Tuple[date, date]]:
    """The neighbouring settlements a split could lie between."""
    return [(a[0], b[0]) for a, b in zip(points, points[1:]) if _is_jump(a[1], b[1])]


def three_month_change(points: List[_Point]) -> Optional[float]:
    """The integration's rule on a restated series: the newest settlement against the one
    nearest 90 days earlier, within 45 days; None when there is none to compare with."""
    if len(points) < 2:
        return None
    latest_day, latest = points[-1]
    target = latest_day - timedelta(days=_CHANGE_TARGET_DAYS)
    day, old = min(points[:-1], key=lambda p: abs((p[0] - target).days))
    if abs((day - target).days) > _CHANGE_TOLERANCE_DAYS or old <= 0:
        return None
    change = (latest - old) / old * 100
    return round(change, 2) if math.isfinite(change) else None


def _withheld(si: Dict[str, Any]) -> Dict[str, Any]:
    """The payload without the figures that compare two settlements."""
    out = dict(si)
    out["short_change_3m"] = None
    out["history"] = []
    out.pop("shares_short_prior_month", None)
    return out


async def restate_short_interest_for_splits(
    ticker: str, si: Optional[Dict[str, Any]], *, owner: Any = None, known_split: bool = False,
) -> Optional[Dict[str, Any]]:
    """`get_short_interest`'s payload with every count in today's shares. Never raises.

    Returns ``si`` itself when there is nothing to restate, else a COPY (``si`` is a shared cached
    object and is never changed). ``owner`` is the calling service, for an injected
    `corporate_actions`; ``known_split`` skips the jump test when the caller already knows this
    ticker split inside the last year.
    """
    if not isinstance(si, dict) or not si or si.get(RESTATED_KEY):
        return si
    try:
        return await _restate(str(ticker or "").strip().upper(), si, owner, known_split)
    except Exception as e:  # noqa: BLE001 — one figure, never the caller's whole answer
        logger.exception(
            "[short-interest-basis] %s: restatement failed (%s: %s) — the 3-month change and the "
            "series are withheld", ticker, type(e).__name__, e,
        )
        return _withheld(si)


async def _restate(
    ticker: str, si: Dict[str, Any], owner: Any, known_split: bool,
) -> Dict[str, Any]:
    points = _points(si)
    change = _number(si.get("short_change_3m"))
    jumps = _jump_spans(points)
    if not (known_split or jumps or (change is not None and _is_jump(100.0, 100.0 + change))):
        return si
    settled = _day(si.get("settlement_date")) or (points[-1][0] if points else None)
    if settled is None:
        # Nothing says which side of a split a count is on, so nothing can be compared.
        if change is None and not si.get("history"):
            return si
        logger.warning("[short-interest-basis] %s: a large move with no settlement date — the "
                       "3-month change and the series are withheld", ticker)
        return _withheld(si)

    today = datetime.now(timezone.utc).date()
    oldest = points[0][0] if points else settled - timedelta(
        days=_CHANGE_TARGET_DAYS + _CHANGE_TOLERANCE_DAYS)
    # The insider split lookup's window when it covers the series, so one derivation serves both.
    start = insider_window_cutoff()
    if oldest.isoformat() < start:
        start = (oldest - timedelta(days=_LEAD_DAYS)).isoformat()
    source = corporate_actions_source(owner)
    try:
        rows = await source.get_split_rows(ticker, start, today.isoformat())
        unnamed = (None if rows is None else await source.unclassified_adjustment_dates_or_none(
            ticker, start, today.isoformat()))
    except Exception as e:  # noqa: BLE001 — "could not check" is never "no split"
        logger.warning("[short-interest-basis] %s: split lookup failed (%s: %s)", ticker,
                       type(e).__name__, e)
        rows = unnamed = None
    if rows is None or unnamed is None:
        logger.warning("[short-interest-basis] %s: splits could not be checked — the 3-month "
                       "change and the series are withheld", ticker)
        return _withheld(si)

    # A share-count change nobody could name (a reverse split past 1-for-100) inside a step.
    odd = [d for d in (_day(v) for v in unnamed) if d is not None]
    if any(a < d <= b for a, b in jumps for d in odd):
        logger.warning("[short-interest-basis] %s: an unnamed share adjustment lies inside a jump "
                       "— the 3-month change and the series are withheld", ticker)
        return _withheld(si)

    if not any(d > oldest.isoformat() for d, _ in split_steps(rows)):
        return si
    return _restated(ticker, si, points, settled, change, rows)


def _restated(
    ticker: str, si: Dict[str, Any], points: List[_Point], settled: date,
    change: Optional[float], rows: List[Dict[str, Any]],
) -> Dict[str, Any]:
    def today_shares(value: Any, day: date) -> Any:
        count = _number(value)
        if count is None:
            return value
        return int(round(restated_share_count(count, day.isoformat(), rows)))

    out = dict(si)
    out[RESTATED_KEY] = rows
    out["shares_short"] = today_shares(si.get("shares_short"), settled)
    history = []
    for row in si.get("history") or []:
        day = _day(row.get("settlement_date")) if isinstance(row, dict) else None
        if day is None:
            # No date, no basis: a bar nobody can place would be drawn at the wrong height.
            continue
        history.append(dict(row, shares_short=today_shares(row.get("shares_short"), day)))
    # Fewer than two points is no trend, and a change never ships without its series.
    out["history"] = history if len(history) >= 2 else []
    if points:
        restated = [(d, float(today_shares(v, d))) for d, v in points]
        out["short_change_3m"] = three_month_change(restated) if out["history"] else None
        out["shares_short_prior_month"] = int(restated[-2][1]) if len(restated) >= 2 else None
    else:
        # A snapshot with no series. A split after the settlement moves both sides alike; one
        # before it may lie between them, and only the series could tell.
        since = settled - timedelta(days=_CHANGE_TARGET_DAYS + _CHANGE_TOLERANCE_DAYS)
        if any(since.isoformat() < d <= settled.isoformat() for d, _ in split_steps(rows)):
            out["short_change_3m"] = None
        out.pop("shares_short_prior_month", None)
    logger.info("[short-interest-basis] %s: counts restated for a split; 3-month change %s -> %s",
                ticker, change, out.get("short_change_3m"))
    return out


# ── a split since the newest settlement: the percentage of the float ────────────────────


def on_one_share_basis(
    short_interest: Any, float_row: Any, splits: Sequence[Dict[str, Any]],
    *, filed: Tuple[Any, Any] = (None, None), looked: bool = True,
) -> Tuple[Any, Optional[Dict[str, Any]]]:
    """(the short interest, the shares-float row) in today's shares, for the percentage of the two.
    Copies where something changes. The row is None while it cannot be told which shares it counts:
    the percentage is then unknown. Pure.

    The newest settlement stands in the shares of its day until the next one is published, two to
    five weeks later: after a 10-for-1, 0.22% was shown where 2.22% was right (2026-12-31). So its
    count, and the whole series, is multiplied by the ``splits`` found since. FMP's float row can
    count the old shares as well in a split's first days, and the company's own count with it: the
    two then agree and prove nothing. ``filed`` is (FMP's share count of the last 13F day, that
    day), which no later split changes: times the splits since, it says which shares the row counts.

    ``looked``: False when nobody could look for a split. That is not "no split": then the row has to
    count what the 13F day and the known ``splits`` say."""
    si = short_interest if isinstance(short_interest, dict) else {}
    row = float_row if isinstance(float_row, dict) else {}
    done = si.get(RESTATED_KEY, [])
    if _number(si.get("shares_short")) is None or not isinstance(done, list):
        return short_interest, row
    points = _points(si)
    settled = _day(si.get("settlement_date")) or (points[-1][0] if points else None)
    steps = split_steps([*done, *splits])
    since = [(day, ratio) for day, ratio in steps
             if settled is None or day > settled.isoformat()]
    if since and settled is None:
        return short_interest, None   # no date, no basis
    todo = math.prod(ratio for day, ratio in new_split_steps(list(splits), done)
                     if settled is not None and day > settled.isoformat())
    if todo != 1:
        short_interest = _times(si, todo, [*done, *splits])
    if not _number(row.get("floatShares")):
        return short_interest, row

    count, expected = _number(row.get("outstandingShares")) or 0.0, _number(filed[0])
    filed_on = _day(filed[1])
    expected = None if expected is None or filed_on is None else expected * math.prod(
        ratio for day, ratio in steps if day > filed_on.isoformat())
    week_ago = (datetime.now(timezone.utc).date() - timedelta(days=_FMP_SETTLES_DAYS)).isoformat()
    behind = _behind(count, [ratio for _, ratio in since], expected,
                     fresh=any(day > week_ago for day, _ in since))
    if behind is None or not (looked or same_count(count * behind, expected)):
        return short_interest, None
    if behind == 1:
        return short_interest, row
    return short_interest, {**row, **{key: value * behind for key in ("floatShares", "outstandingShares")
                                      if (value := _number(row.get(key))) is not None}}


def _behind(
    count: float, ratios: List[float], expected: Optional[float], *, fresh: bool,
) -> Optional[float]:
    """What a float row of ``count`` shares has to be multiplied by to count today's: 1, or the
    newest of the ``ratios`` (oldest first) FMP has not changed it for. None when that cannot be told.

    ``expected`` is a quarter's average and can be far too small, never far too large: a company's
    shares do not vanish. A week after a split FMP has settled, and only a row that fits nothing but
    the old shares is doubted."""
    if not ratios:
        return 1.0
    behind = [1.0]
    for ratio in reversed(ratios):
        behind.append(behind[-1] * ratio)
    most = expected * _MOST_GROWN if expected and min(ratios) > 1 else math.inf
    fits = ([f for f in behind if same_count(count * f, expected)]
            or [f for f in behind if not counts_far_fewer(count * f, expected) and count * f < most])
    told = fits[0] if len(fits) == 1 else None
    if fresh:
        return told
    return 1.0 if told is None or told == 1 else None


def _times(si: Dict[str, Any], ratio: float, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """A copy with every count multiplied. The 3-month change and the days to cover compare two
    counts of one kind: they stay."""
    def counted(row: Any, key: str) -> Any:
        value = _number(row.get(key)) if isinstance(row, dict) else None
        return row if value is None else {**row, key: int(round(value * ratio))}

    out = counted(counted(si, "shares_short"), "shares_short_prior_month")
    history = si.get("history")
    if isinstance(history, (list, tuple)):
        out["history"] = [counted(row, "shares_short") for row in history]
    return {**out, RESTATED_KEY: rows}


# ── a split since the newest settlement (Home's Skeptical Money) ────────────────────────

_SINCE_TTL_SECONDS, _SINCE_FAILED_TTL_SECONDS, _SINCE_MAX = 21600.0, 600.0, 512
#: (ticker, settlement) -> (time.monotonic(), multiplier or None).
_since_memo: Dict[Tuple[str, str], Tuple[float, Optional[float]]] = {}


async def split_factor_since(
    ticker: str, settlement_date: Any, *, owner: Any = None,
) -> Optional[float]:
    """What a split since ``settlement_date`` did to that day's share count (0.1 after a
    1-for-10), 1.0 for no split, None when it could not be checked. Never raises.

    For a list that divides an old short position by today's float: a 1-for-10 reverse split reads
    as ten times the real short interest until the next print. Two small price-series calls per
    ticker, remembered for six hours (ten minutes after a failure)."""
    sym, day = str(ticker or "").strip().upper(), _day(settlement_date)
    if not sym or day is None:
        return None
    key = (sym, day.isoformat())
    hit = _since_memo.get(key)
    if hit is not None and time.monotonic() - hit[0] < (
            _SINCE_FAILED_TTL_SECONDS if hit[1] is None else _SINCE_TTL_SECONDS):
        return hit[1]
    factor: Optional[float] = None
    try:
        rows = await corporate_actions_source(owner).get_split_rows(
            sym, (day - timedelta(days=_LEAD_DAYS)).isoformat(),
            datetime.now(timezone.utc).date().isoformat(),
        )
        if rows is not None:
            factor = restated_share_count(1.0, day.isoformat(), rows)
    except Exception as e:  # noqa: BLE001 — unknown, stated as unknown
        logger.warning("[short-interest-basis] %s: split check since %s failed (%s: %s)", sym, day,
                       type(e).__name__, e)
    if factor is None:
        logger.warning("[short-interest-basis] %s: splits since %s could not be checked", sym, day)
    _since_memo.pop(key, None)
    _since_memo[key] = (time.monotonic(), factor)
    while len(_since_memo) > _SINCE_MAX:
        _since_memo.pop(next(iter(_since_memo)))
    return factor
