"""Does a market-cap close count the company's own shares?

A close of ``historical-market-capitalization`` is a price times a share count FMP never states,
and that count is not always the company's. Measured on 321 companies (closes of 2026-12-23), 20
were more than 10% away from the count behind the company's CURRENT market cap, three of them in
the club: one at 1.74 times its shares on every close, one at 1.15 times since one day in November,
one at 0.82 times, because the average FMP uses leaves out shares the cover page counts. The value
on Home, the order of the cards and membership all come from those closes.

The current cap (the quote every stock page reads) normally counts the shares on the cover of the
newest 10-Q or 10-K, but it is not the truth either: in at least 8 of those 20 it was the one that
was wrong (a share class left out, an old count). So neither is believed over the other. What the
company filed settles a dispute:

* the count on the cover page, which SEC publishes by date for a company with one class of stock;
* else the average (basic) counts of its quarterly income statements. FMP builds the history FROM
  those, so a statement that agrees with the history proves nothing by itself. It is evidence against
  the current count only when that count is the LOWER one, the shape of a missing share class, and the
  stored value below does not contradict it.

What the filings cannot settle, the value the last run stored can: it was checked when it was
written, and its count is read in today's shares (:func:`stored_count`). That covers a history that
moved away while the current cap did not (a new listing's first, partial quarter), and a stock split:
the newest filing is from before it, if only by a day, and backs whichever count was left behind, or
BOTH were, and agree on a tenth of the company. So a count a split apart from the stored one is never
written, whatever backs it. (The price: a company that really adds a third to its shares at once, in an
all-stock merger, is unknown until its value is entered by hand or the stored one is too old.)

When nothing settles it the count is unknown (:class:`CountUnknown`): the caller keeps what it had.
A cap nobody can vouch for is never written, and never guessed at.

A second fault is handled on the way: FMP sometimes repeats one cap for weeks while the price moves
(35 closes of one club company in late 2026, up to 24% off). Such a run says nothing about shares,
and none of its caps is believed, however near it is: they belong to another day.

Pure: no I/O and no clock. ``jobs.check_share_counts`` does the reading.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import groupby
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from app.services.trillion_club.rules import _as_date, _as_positive_finite

#: Two counts this close are the same count. Definitions alone (a quarter's average or a cover page's
#: day) sit up to ~8% apart on a company this size; the errors confirmed start just above 10%.
COUNT_TOLERANCE = 0.10
#: A filing older than this no longer speaks for today, and neither does a stored value. The longest
#: normal wait of a company that reports every quarter is ~150 days, from a third-quarter period end
#: to the next annual report. (One that reports twice a year can wait longer: its count is then
#: unknown whenever it is disputed.)
FILING_MAX_AGE_DAYS = 200
#: A step this large between two neighbours (filings, closes) is a stock split, whose smallest common
#: ratio is 3-for-2, and not growth or a bad day: the older one is in other share units.
SPLIT_STEP = 1.4
#: FMP puts the closes from before a split on the new share count within a day or two (4 of 4 measured
#: 2026-12-19). A step in them younger than a week may be a split it has not carried back yet.
RESTATED_WITHIN_DAYS = 7
#: The 260 closes asked for go back ~375 days. A history shorter than this begins with a listing.
FULL_HISTORY_DAYS = 350
#: Cap days that may lack a price before the price answer is judged unreadable (1 day in 321
#: companies x 260 closes had none). The newest never may: it is the one the club shows.
MAX_DAYS_WITHOUT_CLOSE = 5
_QUARTER = timedelta(days=91)

SEC_COVER = "SEC cover page"
STATEMENT = "quarterly statement"
CURRENT_CAP = "current cap"
STORED_VALUE = "stored value"


class CountUnknown(Exception):
    """Nothing independent says which share count is right. Structural: a retry cannot fix it."""


class ClosesUnreadable(Exception):
    """FMP's price history does not cover its cap history, or is not the app's own: a bad read, worth
    asking again."""


def same_count(a: float, b: float) -> bool:
    return _apart(a, b) <= 1.0 + COUNT_TOLERANCE


def split_apart(a: float, b: float, by: Optional[str] = None) -> bool:
    """Whether a stock split could stand between two counts: a 3-for-2, or a 2-for-1 and anything beyond.

    The errors confirmed lie below that or in the gap (1.74 times). When a cover page is what speaks
    (``by``), the gap counts as well: it stays as it was printed, while FMP restates its statements."""
    times = _apart(a, b)
    return same_count(times, 1.5) or times >= (SPLIT_STEP if by == SEC_COVER else 2 / (1 + COUNT_TOLERANCE))


def jumped(cap: float, stored_cap: Optional[float]) -> bool:
    """Whether a value moved too far from the stored one to be written without a look at the prices."""
    return stored_cap is not None and not same_count(cap, stored_cap)


def _apart(a: float, b: float) -> float:
    return max(a, b) / min(a, b)


def _told(count: float) -> str:
    return f"{count / 1e6:,.0f}M"


# ── The current count ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CurrentCount:
    """The shares behind the app's current market cap, and the app's own newest stored close."""

    count: float
    close: Optional[float] = None
    close_date: Optional[date] = None

    def close_on(self, day: date) -> Optional[float]:
        """None unless the stored close is that very day's. The price now is no stand-in: a 5% move
        since the close makes a count that is 15% off read as 10% off."""
        return self.close if self.close_date == day else None


def current_count(quote: Any, snapshot: Any) -> Optional[CurrentCount]:
    """From one ``price_service`` quote and its stored close; None without a price or a market cap."""
    if not isinstance(quote, Mapping):
        return None
    price, cap = _as_positive_finite(quote.get("price")), _as_positive_finite(quote.get("marketCap"))
    if price is None or cap is None:
        return None
    stored = snapshot if isinstance(snapshot, Mapping) else {}
    return CurrentCount(cap / price, _as_positive_finite(stored.get("close")), _as_date(stored.get("trade_date")))


# ── What FMP's closes count ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CapDay:
    day: date
    cap: float
    close: Optional[float]          # None: FMP sent no price for that day
    stuck: bool                     # one of a run of identical caps during which the price moved

    @property
    def count(self) -> Optional[float]:
        return self.cap / self.close if self.close is not None else None


def values_by_day(rows: Iterable[Tuple[Any, Any]]) -> Dict[date, float]:
    """``day -> value`` of the readable ``(date, value)`` rows. A day sent with two values more than 1%
    apart is left out: nobody can say which is its own."""
    sent: Dict[date, List[float]] = {}
    for raw_day, raw_value in rows:
        day, value = _as_date(raw_day), _as_positive_finite(raw_value)
        if day is not None and value is not None:
            sent.setdefault(day, []).append(value)
    return {day: values[-1] for day, values in sent.items() if max(values) <= min(values) * 1.01}


def _usable(caps: Iterable[Tuple[Any, Any]], until: date) -> List[Tuple[date, float]]:
    """The ``(date, cap)`` rows dated on or before ``until``, oldest first, one a day."""
    return sorted((day, cap) for day, cap in values_by_day(caps).items() if day <= until)


def newest_repeats(caps: Iterable[Tuple[Any, Any]], *, until: date) -> bool:
    """Whether the newest cap is, to the dollar, the cap of the close before it. Either the price stood
    still or FMP is repeating an old cap; only the prices can tell, and asking this needs none."""
    last_two = _usable(caps, until)[-2:]
    return len(last_two) == 2 and last_two[0][1] == last_two[1][1]


def cap_days(caps: Iterable[Tuple[Any, Any]], closes: Mapping[date, float], *, until: date) -> List[CapDay]:
    """Every usable ``(date, cap)`` row dated on or before ``until``, oldest first, with its price.

    A whole run of repeated caps is stuck, its first day included: nothing says which day's price
    the cap belongs to (the first of the 35 was 12% off as well)."""
    out: List[CapDay] = []
    for cap, run in groupby(_usable(caps, until), key=lambda row: row[1]):
        priced = [(d, closes.get(d)) for d, _cap in run]
        stuck = len({close for _d, close in priced if close is not None}) > 1
        out += [CapDay(d, cap, close, stuck) for d, close in priced]
    missing = [d.day for d in out if d.close is None]
    if len(missing) > MAX_DAYS_WITHOUT_CLOSE or not out or out[-1].close is None:
        raise ClosesUnreadable(f"{len(missing)} of {len(out)} market-cap days have no price (the last one: "
                               f"{missing[-1] if missing else None})")
    if not _evidence(out):
        raise CountUnknown(f"on all {len(out)} closes FMP repeats an old market cap")
    return out


def _evidence(days: Sequence[CapDay]) -> List[Tuple[date, float]]:
    """``(day, count)`` where FMP shows the count it used, oldest first: neither a stuck cap nor a
    day without a price."""
    return [(d.day, d.count) for d in days if d.count is not None and not d.stuck]


def history_count(days: Sequence[CapDay]) -> float:
    """The count behind FMP's newest closes."""
    return _evidence(days)[-1][1]


def disputed(days: Sequence[CapDay], current: float) -> bool:
    """Whether FMP counted other shares than ``current`` on any day."""
    return any(not same_count(count, current) for _day, count in _evidence(days))


def _split_steps(closes: Mapping[date, float], until: date) -> List[date]:
    """The days whose close is a split's worth away from the one before."""
    days = sorted(d for d in closes if d <= until)
    return [day for before, day in zip(days, days[1:]) if _apart(closes[before], closes[day]) >= SPLIT_STEP]


def awaiting_restatement(closes: Mapping[date, float], *, until: date) -> bool:
    """Whether the newest closes hold a one-day step as large as a split.

    Until FMP has put the closes before a split on the new share count, no count read from them can
    be compared with a later one. A crash looks the same for :data:`RESTATED_WITHIN_DAYS`, which
    costs that company two or three runs."""
    return any((until - day).days < RESTATED_WITHIN_DAYS for day in _split_steps(closes, until))


# ── What the last run stored ─────────────────────────────────────────────────────────


def stored_count(cap: Optional[float], day: Optional[date], closes: Mapping[date, float], *,
                 until: date) -> Optional[float]:
    """The shares behind the stored value, in today's shares: ``closes`` are split-adjusted, so a split
    since ``day`` is already in them. None when nothing is stored, its day has no price, it is too old
    to speak for today, or a step since then says the closes may not be adjusted yet."""
    if cap is None or day is None or day not in closes or _too_old(day, until) \
            or any(step > day for step in _split_steps(closes, until)):
        return None
    return cap / closes[day]


# ── What the company filed ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class FiledCounts:
    """A company's own share counts, by the days they speak for."""

    source: str
    #: The newest filing's count.
    newest: float
    #: No later filing speaks yet: from this day on the settled current count does.
    current_from: date
    #: ``(first day, count)`` of every earlier stretch, oldest first.
    earlier: Tuple[Tuple[date, float], ...]

    def speaks_for(self, *counts: float) -> bool:
        """Whether the newest filing backs any of ``counts``. One that backs none counts something
        else: one share class of two, an ADR's ordinary shares, shares from before a split."""
        return any(same_count(self.newest, count) for count in counts)

    def in_force(self, current: float, newest: date, listed: Optional[date] = None) -> List[Tuple[date, float]]:
        """``(first day, count)`` oldest first, ending with ``current``, which the ``newest`` close
        counts even when the filing is dated later (a weekend). Going back stops at a split, and before
        the day a new company was ``listed``: a cover page from before it does not count the shares sold
        then, and the average of a quarter begun before it counts them for a part of the quarter only."""
        steps = [(min(self.current_from, newest), current)]
        for first_day, count in reversed(self.earlier):
            if _apart(count, steps[-1][1]) >= SPLIT_STEP or (listed is not None and first_day < listed):
                break
            steps.append((first_day, count))
        return steps[::-1]


def _too_old(newest: date, today: date) -> bool:
    return (today - newest).days > FILING_MAX_AGE_DAYS


def filed_on_cover(payload: Any, *, today: date) -> Optional[FiledCounts]:
    """From SEC's ``companyconcept`` answer for ``dei:EntityCommonStockSharesOutstanding``.

    None when SEC has no count that speaks for today. It publishes totals only: a company with two
    share classes answers 404, or a series that stopped when it began reporting them apart."""
    units = payload.get("units") if isinstance(payload, Mapping) else None
    facts = units.get("shares") if isinstance(units, Mapping) else None
    by_day: Dict[date, Tuple[date, float]] = {}
    for fact in facts if isinstance(facts, list) else ():
        if not isinstance(fact, Mapping):
            continue
        day, filed = _as_date(fact.get("end")), _as_date(fact.get("filed"))
        count = _as_positive_finite(fact.get("val"))
        if day is None or filed is None or count is None or day > today:
            continue
        if day not in by_day or filed >= by_day[day][0]:          # an amendment restates its day
            by_day[day] = (filed, count)
    if not by_day or _too_old(max(by_day), today):
        return None
    days = sorted(by_day)
    return FiledCounts(SEC_COVER, by_day[days[-1]][1], days[-1], tuple((d, by_day[d][1]) for d in days[:-1]))


def filed_in_statements(rows: Any, *, today: date) -> Optional[FiledCounts]:
    """From FMP's quarterly income statements: each quarter's average count, for the quarter's days.

    None when no quarter with a count speaks for today (a new listing's are 0)."""
    quarters: Dict[date, float] = {}
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, Mapping):
            continue
        end, average = _as_date(row.get("date")), _as_positive_finite(row.get("weightedAverageShsOut"))
        if end is not None and average is not None and end <= today:
            quarters[end] = average
    if not quarters or _too_old(max(quarters), today):
        return None
    ends = sorted(quarters)
    first_days = [ends[0] - _QUARTER] + [end + timedelta(days=1) for end in ends[:-1]]
    return FiledCounts(STATEMENT, quarters[ends[-1]], ends[-1] + timedelta(days=1),
                       tuple((first, quarters[end]) for first, end in zip(first_days, ends)))


# ── The verdict ──────────────────────────────────────────────────────────────────────


def settle(current: float, history: float, filed: Optional[FiledCounts],
           stored: Optional[float] = None) -> Tuple[float, str]:
    """``(the count in force today, what settled it)``: ``current``, or ``history`` (the one behind
    FMP's newest closes). :class:`CountUnknown` when nothing settles it.

    1. Two that agree need nobody.
    2. A split apart, only the stored count says which of them was left behind: the filings are from
       before the split too. ``history`` is taken only against a LOWER current count, the one from
       before a split. A current count that jumped UP can be new shares, which no stored count knows.
    3. Otherwise the newest filing decides, by the one it is nearer to.
    4. Otherwise the stored count does, when it backs ``current`` alone.

    A filing has no say where its count proves nothing (:func:`_vote`). Where it backs ``history`` and the
    stored count does not, the shares may be new or the filing old or wrong: only a cover page is believed
    then, only for MORE shares, and only over a gap no split could leave. Whatever they say, a count a split
    apart from the stored one is never believed."""
    told = f"the current cap counts {_told(current)} shares, FMP's history {_told(history)}"
    vote = _vote(current, history, filed)
    if same_count(current, history):
        count, by = current, CURRENT_CAP
    elif split_apart(current, history):
        if stored is not None and same_count(stored, current) and vote != history:
            count, by = current, STORED_VALUE
        elif stored is not None and same_count(stored, history) and current < history:
            count, by = history, STORED_VALUE
        else:
            raise CountUnknown(f"{told}: a stock split could be all that is between them")
    elif filed is not None and (vote == current or vote == history and (
            stored is None or same_count(stored, history)
            or (filed.source == SEC_COVER and current < history and _apart(stored, history) < SPLIT_STEP))):
        count, by = vote, filed.source
    elif vote is None and stored is not None and same_count(stored, current) and not same_count(stored, history):
        count, by = current, STORED_VALUE
    elif filed is None:
        raise CountUnknown(f"{told}, and no filing states a count for today")
    else:
        raise CountUnknown(f"{told}, and the {filed.source} ({_told(filed.newest)}) does not settle it")
    if stored is not None and split_apart(count, stored, by):
        raise CountUnknown(f"{told}, the stored value {_told(stored)}: a stock split could be all that is "
                           f"between them")
    return count, by


def _vote(current: float, history: float, filed: Optional[FiledCounts]) -> Optional[float]:
    """Which of two counts more than 10% apart the newest filing backs; None when that proves nothing:

    * it backs neither;
    * they are a split apart and it backs the lower one: it can be from before the split;
    * it is a statement and backs a LOWER history: FMP builds the history from it, and its average can
      leave out a share class or most of a quarter."""
    if filed is None or not filed.speaks_for(current, history):
        return None
    backed = min((current, history), key=lambda count: _apart(filed.newest, count))
    if backed == min(current, history) and (
            split_apart(current, history, filed.source) or (backed == history and filed.source == STATEMENT)):
        return None
    return backed


@dataclass(frozen=True)
class Recounted:
    #: ``(day, cap)`` for every day with a price, oldest first.
    caps: List[Tuple[date, float]]
    #: Closes whose cap was replaced.
    changed: int
    #: Closes nobody can vouch for: they count other shares and are older than every usable count on
    #: file, or lie before a split-sized step. They are left as FMP sent them, so they must not decide
    #: anything.
    unvouched: int
    #: The day after the last of those: what a membership may be decided on. None when there are none.
    vouched_from: Optional[date]


def recount(days: Sequence[CapDay], current: float, filed: Optional[FiledCounts] = None,
            stored_on: Optional[date] = None) -> Recounted:
    """Every cap that counts other shares, replaced by price x the count in force that day.

    ``current`` is the settled count. A day is right when it counts those shares or the ones on file
    for that day, and is then returned exactly as FMP sent it. A stuck cap never is, and a day without
    a price is left out: nobody can say what its cap counts.

    The count in force is ``current`` from the first close that counts it: a later one that does not
    stands between two that do. (When the window opens with such a close, that includes the stuck ones
    before it.) So does the stored value's day, ``stored_on``, when that value counts ``current``.
    Before that it is the one on file. Filings that do not back ``current`` (one share class of two)
    say nothing about the past either, and neither does a close from before a step as large as a split:
    FMP may never have put it on the new share count, and the cap beside it then counts both."""
    newest, evidence = days[-1].day, _evidence(days)
    agreeing = [day for day, count in evidence if same_count(count, current)]
    since = newest if not agreeing else date.min if agreeing[0] == evidence[0][0] else agreeing[0]
    since = min(since, stored_on or newest)
    one_basis = max(_split_steps({d.day: d.close for d in days if d.close is not None}, newest), default=date.min)
    listed = days[0].day if (newest - days[0].day).days < FULL_HISTORY_DAYS else None
    steps = filed.in_force(current, newest, listed) if filed is not None and filed.speaks_for(current) else []
    first_days = [first_day for first_day, _count in steps]

    caps: List[Tuple[date, float]] = []
    unvouched: List[date] = []
    changed = 0
    for d in days:
        if d.close is None:
            continue
        i = bisect_right(first_days, d.day) - 1
        on_file = steps[i][1] if i >= 0 else None
        cap, count = d.cap, d.cap / d.close
        if d.day < one_basis:
            unvouched.append(d.day)
        elif d.stuck or not (same_count(count, current) or (on_file is not None and same_count(count, on_file))):
            right = current if d.day >= since else on_file
            if right is None:
                unvouched.append(d.day)
            else:
                cap = float(round(d.close * right))
        changed += cap != d.cap
        caps.append((d.day, cap))
    return Recounted(caps, changed, len(unvouched), unvouched[-1] + timedelta(days=1) if unvouched else None)


__all__ = [
    "COUNT_TOLERANCE", "FILING_MAX_AGE_DAYS", "SPLIT_STEP", "RESTATED_WITHIN_DAYS",
    "FULL_HISTORY_DAYS", "MAX_DAYS_WITHOUT_CLOSE", "SEC_COVER", "STATEMENT", "CURRENT_CAP",
    "STORED_VALUE", "CountUnknown", "ClosesUnreadable", "CurrentCount", "CapDay", "FiledCounts",
    "Recounted", "same_count", "split_apart", "jumped", "current_count", "values_by_day",
    "newest_repeats", "cap_days", "history_count", "disputed", "awaiting_restatement", "stored_count",
    "filed_on_cover", "filed_in_statements", "settle", "recount",
]
