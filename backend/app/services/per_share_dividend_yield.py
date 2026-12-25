"""The payout card's dividend yields counted per share, from the payments its price series show.

Why (owner, 2026-12-25). The card divided the dividend CASH of four reported quarters by the market
cap. Cash settles by the calendar, so four quarters can hold three or five quarterly payments: TD's
year to October 2026 held three (2.37% for 2.85%), Coca-Cola's to September five (2.78% for 2.26%).
Counted per share, a year is the payments whose ex-dividend dates fall in it, over the share price.

The payments come from the two price series the card already reads (`corporate_actions_service`), so
nothing here costs an FMP call. A wrong one would be worse than cash, so `per_share_yields` answers
only what it can CHECK: the company pays to a steady rhythm, every year asked for is whole, and the
newest one agrees with FMP's own per-share figure. Anything else is None and the caller keeps cash
for the WHOLE card: two ways of counting never share one.

Pure: no I/O, no clock.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import product
from typing import Any, Dict, List, Mapping, Optional, Tuple

#: ``(payments a year, shortest, longest usual gap in days)``. A gap outside every band is no rhythm.
#: Two payments a year can be five and seven months apart (Novo Nordisk: March and August).
_RHYTHMS = ((12, 25, 40), (4, 75, 110), (2, 125, 245), (1, 330, 400))

#: How far from the same date a year on a payment can come and still be the same one. Of 3,216
#: payments measured 97% came within ten days of it, and all but 12 within these 45.
_MAX_DATE_MOVE = timedelta(days=45)

#: A year is whole when no two payments in it are further apart than this many usual gaps.
_LONGEST_GAP = 1.5

#: How closely the newest year must agree with FMP's own figure: within this share of it, or a cent.
#: All 204 payers measured whose newest year is whole agree within 0.5%; but a payment a few days old
#: is measured to about half a cent, which is 4% of the 14 cents Empire State Realty pays a year.
_AGREEMENT = 0.02
_CENT = 0.01

#: A payment above this share of the price can be a spin-off that only one of the two series was
#: adjusted for (Danaher's Fortive, 2016: 36%). FMP's figure would tell only in its first year. The
#: largest real payment behind a card counted this way is 14% (Kenon Holdings). A smaller spin-off
#: would pass; of 20 looked at since 2019 one shows as a payment (Sanofi's EuroAPI, 2022: 0.5%).
_SPIN_OFF_SIZED = 0.15

#: A split can reach FMP's quote and its price history on different days, and a yield across the two
#: is wrong by the split. The close the quote counts its day's change from must be one of the last
#: closes, give or take a dividend; on 318 of 321 companies it was, to a tenth of a percent.
_LAST_CLOSES = 3
_SAME_CLOSE = 0.05
#: The quote's own two prices this far apart: only one of them is after the split (3 for 2 is 1.5).
_SPLIT_SIZED = 1.4

Payment = Tuple[date, float]


@dataclass(frozen=True)
class PerShareYields:
    """``now``: FMP's dividends per share of the last twelve months over today's price, as the
    Overview shows it. ``by_end``: the yield at each period end asked for. Percent, two decimals."""

    now: float
    by_end: Dict[str, float]


def payments_a_year(payments: List[Payment]) -> Optional[int]:
    """12, 4, 2 or 1 from the usual gap between payments; None with no steady rhythm, or fewer than
    three payments to tell one from."""
    days = [day for day, _ in payments]
    if len(days) < 3:
        return None
    gap = statistics.median((later - day).days for day, later in zip(days, days[1:]))
    return next((n for n, low, high in _RHYTHMS if low <= gap <= high), None)


def _a_year_on(day: date) -> date:
    """The same date a year later; 1 March for 29 February."""
    if (day.month, day.day) == (2, 29):
        return date(day.year + 1, 3, 1)
    return day.replace(year=day.year + 1)


def counts_until(
    payments: List[Payment], today: date, early: bool = True, late: bool = True
) -> List[date]:
    """For each payment the day it stops counting: when the one that repeats it a year on comes, or
    a year after it when none does.

    Ex-dividend dates move by days, so 365 days can hold the same quarter's payment twice, or miss
    one that comes a few days later than last year's. Counted this way each one counts once, as in
    FMP's own figure, and a one-off (Costco's $15 of December 2023) counts for a year, on top.

    One to one, the closest pair first: Costco's $30 of 24 November 2026 does not repeat the regular
    dividend of 31 October 2025, which the one of 30 October 2026 does.

    Only a later payment can settle two things, so the caller chooses. ``early``: a payment that
    came before a repeat was due is that repeat (Costco's $15 looked like it for five weeks, until
    the regular dividend came). ``late``: one that itself repeated another still counts while its
    repeat is overdue (FedEx's of December 2025, in FMP's own figure on 24 December 2026)."""
    pairs = sorted(
        (off, i, j)
        for i, (day, _) in enumerate(payments)
        for j, (later, _) in enumerate(payments)
        if (off := abs(later - _a_year_on(day))) <= _MAX_DATE_MOVE
        and (early or _a_year_on(day) <= payments[-1][0])
    )
    repeated_by: Dict[int, int] = {}
    repeats = set()
    for _, i, j in pairs:
        if i not in repeated_by and j not in repeats:
            repeated_by[i] = j
            repeats.add(j)
    until = []
    for i, (day, _) in enumerate(payments):
        due = _a_year_on(day)
        if i in repeated_by:
            until.append(payments[repeated_by[i]][0])
        elif late and i in repeats and today <= due + _MAX_DATE_MOVE:
            until.append(date.max)
        else:
            until.append(due)
    return until


def year_total(
    payments: List[Payment], until: List[date], end: date, a_year: int
) -> Optional[float]:
    """The dividends per share of the year ending at ``end``: the payments that count that day
    (`counts_until`). None when that year is not whole."""
    year = [(day, amount) for (day, amount), stop in zip(payments, until) if day <= end < stop]
    days = [end - timedelta(days=365), *(day for day, _ in year), end]
    longest = _LONGEST_GAP * 365 / a_year
    if len(year) < a_year or any((b - a).days > longest for a, b in zip(days, days[1:])):
        return None
    return sum(amount for _, amount in year)


def _apart(a: float, b: float) -> float:
    return max(a, b) / min(a, b)


def per_share_yields(
    events: List[Any],
    closes: Mapping[str, float],
    at_ends: Mapping[str, Optional[float]],
    fmp_per_share: float,
    price: Optional[float],
    previous_close: Optional[float],
) -> Tuple[Optional[PerShareYields], str]:
    """``(yields, "")``, or ``(None, why)`` when they cannot be checked.

    ``events``: the dividend steps of the price series, with their ``amount``. ``closes``: the series
    itself, ``{day: close}``. ``at_ends``: the close at each period end asked for. ``fmp_per_share``:
    FMP's dividends per share of the last twelve months. ``price`` and ``previous_close``: today's
    quote. All in the currency the share trades in."""
    if not price or not previous_close or not closes:
        return None, "no price, or no close, to check against"
    last = [closes[day] for day in sorted(closes)[-_LAST_CLOSES:]]
    if (min(_apart(previous_close, close) for close in last) > 1 + _SAME_CLOSE
            or _apart(price, previous_close) >= _SPLIT_SIZED):
        return None, "the quote and the last closes are not of the same share"
    # Only the payments these years need: an older one says nothing about them (ConocoPhillips paid
    # twice a quarter until 2023).
    oldest = min(map(date.fromisoformat, at_ends)) - timedelta(days=365) - _MAX_DATE_MOVE
    paid = [ev for ev in events if ev.amount and date.fromisoformat(ev.date) >= oldest]
    if any(ev.amount > _SPIN_OFF_SIZED * ev.prev_close for ev in paid):
        return None, "one payment is the size of a spin-off"
    payments = sorted((date.fromisoformat(ev.date), ev.amount) for ev in paid)
    # In the weeks before a yearly payer's next payment they are two (ICICI Bank's, from late July to
    # mid August); the one before them tells its rhythm then.
    every = sorted((date.fromisoformat(ev.date), ev.amount) for ev in events if ev.amount)
    a_year = payments_a_year(payments if len(payments) > 2 else every[-3:])
    if a_year is None:
        return None, f"no steady rhythm in {len(payments)} payment(s)"
    # A payment of the newest session may be in FMP's figure already or not yet (it follows a day
    # later), and may be none at all: the two series are separate reads, and that day's price moves
    # between them (Trane showed 52 cents on a day it paid nothing). What the dates leave open
    # (`counts_until`) FMP's figure settles too: the first reading that agrees is the one.
    today = date.fromisoformat(max(closes))
    settled = [payment for payment in payments if payment[0] < today]
    off = max(_AGREEMENT * fmp_per_share, _CENT)
    totals = []
    for known, early, late in product((settled, payments), (True, False), (True, False)):
        total = year_total(known, counts_until(known, today, early, late), today, a_year)
        if total is not None and abs(total - fmp_per_share) <= off:
            break
        totals.append(total)
    else:
        return None, f"the last year's payments add up to {totals[0]}, FMP says {fmp_per_share}"
    until = counts_until(settled, today, early, late)
    by_end: Dict[str, float] = {}
    for end, close in at_ends.items():
        total = year_total(settled, until, date.fromisoformat(end), a_year)
        if total is None or not close:
            return None, f"the year to {end} is not whole, or has no price"
        by_end[end] = round(total / close * 100, 2)
    return PerShareYields(now=round(fmp_per_share / price * 100, 2), by_end=by_end), ""
