"""Which share each count in FMP's statements counts, for a foreign company (2027-01-01).

FMP can count a company's ordinary shares in one quarter and its US shares in the next. Sumitomo
Mitsui's count went from 3,848M to 6,303M in the first quarter of 2026. One US share stands for 0.6
of its ordinary shares, so the first number is 6,413M US shares: the company had 4% fewer shares
than at the end of 2024, and the payout card said "Diluting", +61%. TAL Education's count tripled
and Silicon Motion's fell by three quarters in 2025, for the same reason.

`us_share_factors` puts such counts on US shares, and goes by the company's own reports alone. The
cover of each says how many ordinary shares there are, and how many of them one US share stands for.
A count is the average of its quarter or year, so it lies between the covers from before and after
it. It is proven when only one way of counting (`_KINDS`) puts it there. With two or three it is not:
a company that doubled its shares looks the same as one whose shares were counted another way.

Nothing is changed unless a count is proven to count another share than the one before it, and goes on
from it once both count the same one. What no report speaks for is left blank then: beside counts that
were put right it would be a false jump, or a true one of the wrong size.

Pure: stdlib only, no I/O.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, List, Mapping, NamedTuple, Optional, Sequence, Set

__all__ = ["OwnCount", "levels_on_show", "reports_wanted", "share_levels", "us_share_factors"]

#: A count this many times another, or that much less, is on another LEVEL: days in a row of about one
#: size, which count one kind of share. The smallest step between two kinds is 1.2: that many ordinary
#: shares are a US share of Sumitomo Mitsui since October 2026.
_STEP = 1.15
#: How near a count must come to the covers around it. The widest gap seen is 1.2%.
_TOLERANCE = 1.05
#: What FMP's count can be, as the power of the ordinary shares per US share that the ordinary shares
#: were multiplied by: the US shares, the ordinary ones, converted twice (Silicon Motion), and
#: converted the wrong way round (TAL Education).
_KINDS = (-1, 0, -2, 1)
#: Where FMP begins to count another share, the company still has about as many of them. Further apart than
#: this the step has another reason as well, and the older covers can be from before a split that FMP has
#: put into all of its counts. The widest real one is Silence Therapeutics', 1.17: it sold shares then.
_GOES_ON = 1.25
#: FMP's date of a quarter and the filing's own are the same day, or the weekend between them.
_SAME_DAY = timedelta(days=15)
#: The newest days of a series are the ones a page shows: the payout card six years and eight quarters,
#: and not the newest of those while its cash flow is not in yet.
_ON_SHOW = 10
#: A level goes by the newest of its days that reports speak for, and the one before that: the cover of
#: a new report may not be out yet.
_DAYS_ASKED = 2

Counts = Mapping[date, Optional[float]]


class OwnCount(NamedTuple):
    """What the cover of one of the company's own reports says about its shares."""

    counted: date           # the day it counts them: the last of its year, or a few before it is filed
    ordinary: float         # the ordinary shares
    per_us_share: float     # how many of them one US share stands for

    @property
    def us_shares(self) -> float:
        return self.ordinary / self.per_us_share


def _within(one: float, other: float, times: float) -> bool:
    """Whether the larger of two numbers is less than ``times`` the smaller."""
    return one < other * times and other < one * times


def share_levels(counts: Counts) -> List[List[date]]:
    """The days of ``counts`` that have one, in rows of about one size, oldest first."""
    levels: List[List[date]] = []
    before = 0.0
    for day in sorted(day for day, count in counts.items() if count):
        count = counts[day]
        if not _within(count, before, _STEP):
            levels.append([])
        levels[-1].append(day)
        before = count
    return levels


def _on_show(counts: Counts) -> Set[date]:
    """The newest days of ``counts``. Two rows on one quarter are one."""
    shown: List[date] = []
    apart = 0
    for day in sorted(counts, reverse=True):
        apart += not shown or shown[-1] - day > _SAME_DAY
        if apart > _ON_SHOW:
            break
        shown.append(day)
    return set(shown)


def levels_on_show(counts: Counts) -> List[List[date]]:
    """Those of its levels that reach into the days a page shows."""
    shown = _on_show(counts)
    return [level for level in share_levels(counts) if not shown.isdisjoint(level)]


def _began(day: date, counts: Counts) -> date:
    """When the quarter or year that ends on ``day`` began: the end of the one before it."""
    return max((other for other in counts if day - other > _SAME_DAY), default=date.min)


def reports_wanted(counts: Counts, filed: Mapping[date, date]) -> Set[date]:
    """The reports that can tell what the levels on show count: for a day, the one on the quarter or
    year that ends then, and the newest one filed before that began. ``filed``: the day each report of
    the company was filed. A report goes by the last day of the quarter or year it is on."""
    wanted: Set[date] = set()
    for level in levels_on_show(counts):
        asked = 0
        for day in reversed(level):
            began = _began(day, counts)
            closing = max((end for end in filed if abs(end - day) <= _SAME_DAY), default=None)
            before = max((end for end, on in filed.items() if on - began <= _SAME_DAY), default=None)
            if closing and before and asked < _DAYS_ASKED:
                wanted.update((closing, before))
                asked += 1
    return wanted


def _factor(day: date, counts: Counts, told: Mapping[date, OwnCount]) -> Optional[float]:
    """What the count of ``day`` is multiplied by to count US shares. None when the covers from before
    and after do not tell: they must leave one way of counting, with no other within a step of them."""
    began = _began(day, counts)
    after = max((own for end, own in told.items()
                 if abs(end - day) <= _SAME_DAY and day - own.counted <= _SAME_DAY), default=None)
    before = max((own for own in told.values() if own.counted - began <= _SAME_DAY), default=None)
    if before is None or after is None:
        return None
    low, high = sorted((before.us_shares, after.us_shares))
    if before.per_us_share != after.per_us_share and not _within(low, high, _STEP):
        return None             # not a split at home, which leaves as many US shares: another US share
    ways = [factor for factor in (after.per_us_share ** (-1 - kind) for kind in _KINDS)
            if low / _STEP < counts[day] * factor < high * _STEP]
    if len(ways) != 1 or not low / _TOLERANCE < counts[day] * ways[0] < high * _TOLERANCE:
        return None
    return ways[0]


def _factors(counts: Counts, told: Mapping[date, OwnCount]) -> Dict[date, Optional[float]]:
    """`_factor` of every day. Those of one level count one kind of share, so what is proven of one is
    true of all, unless two of them are proven to differ."""
    known: Dict[date, Optional[float]] = {}
    for level in share_levels(counts):
        proven = [factor for day in level if (factor := _factor(day, counts, told))]
        agree = proven and _within(min(proven), max(proven), _TOLERANCE)
        known.update(dict.fromkeys(level, proven[-1] if agree else None))
    factors = dict(known)
    for day in counts.keys() - known.keys():     # no count: known where the days around it agree
        before = max((other for other in known if other < day), default=None)
        after = min((other for other in known if other > day), default=None)
        factors[day] = known[before] if before and after and known[before] == known[after] else None
    return factors


def us_share_factors(
    series: Sequence[Counts], told: Mapping[date, OwnCount],
) -> List[Dict[date, Optional[float]]]:
    """For each of ``series``, one company's share counts by day: what the count of a day is multiplied
    by to count its US shares, None where no report tells. ``told``: what its reports say, each by the
    last day of the quarter or year it is on.

    {} for each, and all stays as it is, unless a count on show is proven to count another share than the
    one before it, and goes on from it once both are put right."""
    found = [_factors(counts, told) for counts in series]
    for counts, factors in zip(series, found):
        shown = [(factor, counts[day] * factor) for day in sorted(_on_show(counts))
                 if counts[day] and (factor := factors[day])]
        for (one, count), (other, following) in zip(shown, shown[1:]):
            if not _within(one, other, _TOLERANCE) and _within(count, following, _GOES_ON):
                return found
    return [{} for _ in series]
