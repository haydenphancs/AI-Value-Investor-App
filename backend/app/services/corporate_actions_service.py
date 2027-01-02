"""Corporate actions derived from entitled price series — splits and ex-dividend dates.

WHY THIS EXISTS
---------------
FMP's ``/splits`` and ``/dividends`` are in the "Market Calendar" package, which is NOT on
the signed Order Form. Since enforcement (2026-09-03) both answer ``402``, and
``fmp.py``'s guard refuses them before the request. Every caller catches to ``[]``, so
**no split is detected at all** — and that is not a cosmetic loss:

* ``whale_service._diff_quarters`` restates a holder's previous-quarter share count across
  a split. With an empty ratio map a position merely HELD through a 10:1 split reads as a
  purchase, and a fabricated multi-million-dollar BOUGHT is written to ``whale_trades``,
  which feeds user alerts.
* ``holders_service._build_institutional_activities`` produced the documented KLAC case:
  BlackRock rendered as **+$34,275.0M / +901.88%** on a true move of about +$71M.

Both are entitled to be fixed from data we DO own. ``historical-price-eod/full`` is
adjusted; ``historical-price-eod/non-split-adjusted`` is raw. Their ratio is the cumulative
adjustment factor, and it changes on — and only on — a corporate action.

THE PART THAT IS NOT OBVIOUS
----------------------------
**"The factor changed" is NOT "a split happened."** FMP's ``/full`` series is adjusted for
**spin-offs** as well, and a spin-off changes **no holder's share count**. Treating one as a
split fabricates exactly the phantom trade this module exists to prevent. Measured over a
77-ticker / 49-event sweep, a bare "factor changed" rule produced **13 false positives** —
GE HealthCare (1.280866), GE Vernova (1.252967), T→WBD (1.323820), XPO→GXO (1.717958),
DHR→Veralto (1.128001), MMM, IBM→Kyndryl, MRK→Organon, IP→Sylvamo, ZBH→ZimVie, LH→Fortrea,
DD→Qnity.

Three discriminators were tested against live data and **ruled out** — do not re-litigate:

* **Volume ratio** — FMP applies the identical factor to volume, spin-offs included.
* **``historical-market-capitalization``** — back-computed from the adjusted series, so it
  carries the same factor. (It is therefore also *wrong* for any company that has spun off:
  GE's implied 2023 share count is 678M against a real 1.09B.)
* **``income-statement.weightedAverageShsOut`` / ``enterprise-values.numberOfShares``** —
  **split-restated**. GE sits flat at ~1.09B straight through its 1:8 reverse split and NVDA
  flat at ~24.6B through both of its splits, so they are blind to splits *and* spin-offs.

What works is the shape of the number itself. A real split is an exact small rational
(10:1, 3:2, 1:30); a spin-off adjustment is an arbitrary real. Snapping to ``p/q`` with
``min(p,q) <= 4``, ``max(p,q) <= 100`` and a relative tolerance of 1.4e-4 separated the
measured set perfectly:

===========================  =========  ========  ========
class                        detected   accepted  rejected
===========================  =========  ========  ========
forward splits                     28        28         0
reverse splits                      8         8         0
spin-offs / other actions          13         0        13
controls (15 tickers)               0         -         -
===========================  =========  ========  ========

Worst accepted real split: **2.80e-04** — GE's 1:8 reverse. That one is NOT machine-exact
like the other 35, and the reason sets the precision floor for this whole module: FMP
stores a rounded cumulative adjustment factor, so a symbol whose factor compounds a split
with spin-offs inherits that rounding. (Taking the median factor across the regime instead
of a single day-pair does not help — measured 2.93e-04, i.e. systematic, not per-bar noise.)

Nearest rejected non-split: **2.91e-02** (ZBH/ZimVie, nearest candidate 1:1). The tolerance
sits at the geometric midpoint, roughly 10x clear in both directions.

AN UNCLASSIFIED EVENT IS NOT "SUPPRESS"
---------------------------------------
Tempting, and wrong. A spin-off leaves share counts untouched, so for a spin-off the **raw
13F diff is already correct** and suppressing it would delete real flow. The genuinely
dangerous case is the opposite one: an out-of-range reverse split (1:150, 1:200 — routine in
delisting-defence microcaps, excluded by ``max(p,q) <= 100``). Price data alone cannot tell
those two apart, and this module does not pretend to.

The discriminator for that lives on the 13F side and already exists:
:func:`app.services._whale_common.is_implausible_share_flow` — "a quarterly net change
cannot plausibly exceed ~half the shares held". A spin-off's flow is ordinary and passes; a
missed 1:200 reverse moves >=50% of the position and is suppressed. So an unclassified event
here is a **log line**, and the safety belongs to that backstop.

THE RETURN SHAPE IS FMP'S OWN
-----------------------------
:meth:`CorporateActionsService.get_split_rows` emits ``{"date", "numerator", "denominator"}``
— byte-compatible with what ``/splits`` returned. ``holders_service._quarter_split_ratios``
and ``whale_service._split_ratio_in_window`` are pure functions over that shape and are
**not modified**, keeping every test they already have. Only the *fetch* moves.

Because the classifier yields an EXACT rational, two latent traps close for free:
``whale_service``'s ``if r and r != 1.0`` exact-float comparison can no longer see a
``1.0000001``, and ``_split_ratio_in_window``'s multiplication of ratios inside a window
compounds exact small rationals (4:1 then 10:1 gives exactly ``40.0``, not ``39.999999``).
"""

from __future__ import annotations

import asyncio
import logging
import math
import statistics
import time
from bisect import bisect_left
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from fractions import Fraction
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.integrations.fmp import get_fmp_client
from app.utils.inflight import fail_shared_future
from app.integrations.fmp_entitlements import is_blocked_symbol
from app.services._shared_reads import SharedReadPool
from app.utils.market_hours import previous_trading_day, session_trading_date

logger = logging.getLogger(__name__)


# ── Classifier constants ────────────────────────────────────────────────────────────────

#: A day-over-day change in the SPLIT adjustment factor smaller than this is noise, not an
#: event. Every real corporate action in the measured sweep moved it by >= 3%.
_FACTOR_EPS = 0.005

#: The same idea for DIVIDENDS, and it has to be an order of magnitude tighter — which is
#: exactly the bug this constant exists to fix. A dividend moves the factor by roughly the
#: yield of one payment, so `_FACTOR_EPS` (tuned for splits) silently discarded every
#: payment smaller than 0.5%: KO's 0.7% steps survived and AAPL's 0.09% ones did not, so
#: AAPL reported NO ex-dividend dates at all. Found by running it, not by a test.
#:
#: Measured over 2025-01-01..2026-06-30, real dividend steps against the background noise
#: of the same series:
#:
#:     AAPL 9.14e-04 .. 1.31e-03  (noise 4.58e-05)   MSFT 1.63e-03 .. 2.27e-03 (2.36e-05)
#:     KO   6.41e-03 .. 7.68e-03  (noise 1.51e-04)   JNJ  5.28e-03 .. 8.48e-03 (6.96e-05)
#:
#: So real steps start at 9.14e-04 and noise tops out at 1.51e-04; this is their geometric
#: midpoint, ~2.6x above the worst noise and ~2.3x below the smallest real payment.
#:
#: ⚠️ KNOWN FLOOR: a token dividend is undetectable this way. NVDA yields ~0.02% and only
#: ONE of its payments (1.16e-03) clears the noise; the rest sit at ~8e-05, indistinguishable
#: from price rounding. Ex-dividend dates are therefore best-effort for very low yielders.
#: AMOUNTS read off one step are an ESTIMATE only (`estimated_dividend_amount`): measured
#: +0.9% .. +2.7% high against SOXX's published distributions. They are printed only on the ETF
#: dividend history, always marked "≈" (owner decision 2026-11-14) — never as an exact figure,
#: and never for a stock (Signal of Confidence prints its amounts from `ratios`; since
#: 2026-12-25 its dividend YIELD rests on `AdjustmentEvent.amount`, which is far closer).
_DIVIDEND_FACTOR_EPS = 4e-4

#: A dividend step of at most this much money is taken for rounding: both series carry prices to
#: the cent, and four rounded prices make one step (two cents, a little more once later dividends
#: have lowered the old prices). Ford showed 11 such steps beside its 14 payments of 15 cents. A
#: real payment this small is left without an ``amount``.
_ROUNDING_STEP = 0.02

#: How many sessions on each side of a payment tell its amount. Over the whole stretch between two
#: payments, the ones too small to show as a step (NVIDIA's cent, Howmet's two) added up in the next
#: one that does; over these, a quarterly one between them is outvoted. As close to FMP's own
#: figure as the whole stretch; over 60 sessions half-yearly payers were up to 1.1% off.
_FACTOR_SESSIONS = 90

#: Relative error allowed when snapping an observed factor to a rational.
#: Chosen from measurement, not taste. Over 36 real splits and 13 spin-offs the two
#: populations sit at [2.80e-04 .. 2.91e-02] and do not overlap; this is their geometric
#: midpoint, ~9x above the worst real split and ~12x below the nearest spin-off.
#: Re-derive it — do not nudge it — if `_MIN_TERM` or `_MAX_TERM` change, because the
#: separation is a property of the candidate set (see `_MIN_TERM`).
_SNAP_REL_TOL = 2.5e-3

#: Split ratios are small rationals. `_MAX_TERM` bounds the extreme (1:100 reverse splits
#: are real, in delisting-defence microcaps).
#:
#: `_MIN_TERM` is the load-bearing one, and 2 is not arbitrary. Every one of the 36 real
#: splits measured is `n:1` or `1:n`; spin-off factors are arbitrary reals that only look
#: rational once you allow busy denominators. Measured separation between the worst real
#: split and the nearest spin-off, by `_MIN_TERM`:
#:
#:     1 -> 104x     2 -> 104x     3 -> 17x     4 -> 8x     10 -> 8x
#:
#: So 2 buys the full separation of an `n:1`-only rule while still admitting a genuine 3:2
#: or 5:2 split. Raising it to 3 costs a factor of six for ratios (4:3, 5:3) that have not
#: occurred in the modern market, and 4 lets GE Vernova's 1.252967 sit 2.4e-03 from 5:4.
_MAX_TERM = 100
_MIN_TERM = 2

#: Floor for any price used as a denominator. Guards sub-penny symbols and bad rows.
_MIN_PRICE = 1e-9

#: Trading days do not fall on fixed calendar dates, so a window that starts exactly on a
#: quarter boundary can begin AFTER a split that took effect on the quarter's first trading
#: day — leaving no prior bar to compare against, and silently missing the split. Ten
#: calendar days guarantees at least one prior session across every US market closure.
_WINDOW_LEAD_DAYS = 10

_EVENTS_TTL_OPEN = 900.0      # window touches today — a new action could still appear
_EVENTS_TTL_CLOSED = 21600.0  # window fully in the past — immutable, see below
#: The running quarter (`get_running_split_rows`): the key carries the newest session, so a stock is
#: asked about once per trading day and once per day of a weekend (its closes can have been corrected
#: by then); on the evening a quarter ends the window moves and it is asked a second time. A failed
#: read is asked again by the next Holders build (its memory is five minutes): one that waits longer
#: costs a whole build each time.
_RUNNING_TTL = 86400.0
_RUNNING_RETRY = 240.0
#: No short-interest count in use is older than this (`short_interest_basis.on_one_share_basis`):
#: the look begins that long before the quarter, or a split of a quarter's last days was missing in
#: the first ones of the next.
_RUNNING_LEAD_DAYS = 35
#: A price step above a tenth with no split's ratio can still be one: a 5-for-4, or a close FMP has
#: corrected in one of its two series only.
_STEP_COUNTS = math.log(1 / 0.9)
#: Every Holders build and every report waits for it: FMP's client gives a hanging read 90 seconds.
#: An answer that comes later serves the next build; thrown away, it was asked for all day.
_RUNNING_TIMEOUT = 5.0
_RUNNING_READS = SharedReadPool("running-splits")
#: The quote's previous close and the history's last ones this far apart count different shares:
#: the smallest common split is 5-for-4 (a fifth). `split_day_closes` uses the same limit.
_OTHER_SHARES = 0.15
#: ... unless it is one of the last few closes itself: FMP's own, to the cent. As wide as
#: `_OTHER_SHARES`, a 5-for-4 after a good week read as the close of the week before.
_SAME_CLOSE = 0.01
#: The running session's live prices in two series are at most this far apart: 11% was measured, on
#: a day the stock moved 20%. Further apart, the newest bar still stands in the old shares.
_LIVE_APART = 1.2
#: For this many days a step on the last session of a finished window is answered but not stored
#: (`_can_be_the_next_mornings`).
_LAST_STEP_SETTLE_DAYS = 14
#: The terms of an unusual split, and how exact it is (`possible_split`). FMP's factors of 36 real
#: splits were off by 2.8e-4 at most; GE Vernova's spin-off, 1.252967, is 2.4e-3 from 5-for-4.
_UNUSUAL_MAX_TERM = 6
_UNUSUAL_REL_TOL = 1e-3

_CACHE_MAX_ENTRIES = 2048

_cache: Dict[str, Tuple[float, Any]] = {}
_inflight: Dict[str, asyncio.Future] = {}


def _cache_get(key: str, ttl: float) -> Optional[Any]:
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, value = entry
    if time.time() - ts > ttl:
        _cache.pop(key, None)
        return None
    return value


def _cache_set(key: str, value: Any) -> None:
    if len(_cache) >= _CACHE_MAX_ENTRIES:
        # The hydration scripts sweep the whole universe; without a bound this leaks.
        for stale in list(_cache)[: _CACHE_MAX_ENTRIES // 4]:
            _cache.pop(stale, None)
    _cache[key] = (time.time(), value)


def _finite(value: Any) -> Optional[float]:
    """A float, or None for anything that is not a real finite number.

    Guards on ``math.isfinite`` rather than truthiness because NaN defeats ordinary
    ``<= 0`` comparisons *and* ``except (TypeError, ValueError)`` — the trap recorded in
    `project_whale_tab_deep_check_2026_08`. Mirrors ``price_service._finite``.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


# ── The classifier — pure, no I/O, so it tests without a network or a client ─────────────

def _positive_int(value: Any) -> Optional[int]:
    """A split term as a strictly-positive int, or None for anything else.

    `bool` is rejected explicitly: it is an `int` subclass, so `True` would otherwise
    become the numerator 1.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _build_candidates() -> Tuple[Fraction, ...]:
    """Every plausible split ratio as a reduced fraction, built once at import.

    Enumerated rather than found by a continued-fraction expansion, deliberately. A CF
    convergent is the *best* approximation at a given denominator and would happily return
    a fraction outside the admissible set (XPO's 1.717958 converges on 12/7, whose
    ``min(p, q)`` is 7), which then has to be filtered out afterwards. Enumerating the
    admissible set first means the reported error is the error against a ratio a split could
    actually have — for XPO that is 7:4, an error of 1.9e-02 instead of 2.1e-03, which is a
    ten-fold wider reject margin for the same rule.
    """
    out = set()
    for p in range(1, _MAX_TERM + 1):
        for q in range(1, _MAX_TERM + 1):
            if min(p, q) > _MIN_TERM:
                continue
            if math.gcd(p, q) != 1:
                continue
            out.add(Fraction(p, q))
    return tuple(sorted(out))


_CANDIDATES: Tuple[Fraction, ...] = _build_candidates()


def snap_to_rational(x: float) -> Optional[Fraction]:
    """The observed factor as an exact split ratio, or None if it is not one.

    Returns the nearest admissible ``p/q`` when it is within :data:`_SNAP_REL_TOL`
    relatively, else ``None`` — meaning "a corporate action happened here, but it is not a
    share split we can name". See the module docstring for why ``None`` must NOT be treated
    as either "no event" or "suppress".
    """
    if x is None or isinstance(x, bool):
        return None
    try:
        value = float(x)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None

    best: Optional[Fraction] = None
    best_err = float("inf")
    for cand in _CANDIDATES:
        err = abs(value - float(cand)) / value
        if err < best_err:
            best, best_err = cand, err
    if best is not None and best_err < _SNAP_REL_TOL:
        return best
    return None


def possible_split(x: float) -> Optional[Fraction]:
    """The split a step without a name (:func:`snap_to_rational`) can be, None when it is none.

    Past a hundred it is a split: no spin-off moves the factor that far. Both ways, so that a
    damaged price, which goes there and back, cancels itself. A ratio of small terms, 5-for-4 or
    4-for-3, can still be a spin-off's by chance: the caller needs a second figure for it, the
    company's own share count."""
    if x <= 0:   # a damaged stored row
        return None
    if x < 1.0 / _MAX_TERM:
        return Fraction(1, round(1.0 / x))
    if x > _MAX_TERM:
        return Fraction(round(x))
    ratio = Fraction(x).limit_denominator(_UNUSUAL_MAX_TERM)
    exact = abs(float(ratio) / x - 1.0) <= _UNUSUAL_REL_TOL
    return ratio if exact and ratio.numerator <= _UNUSUAL_MAX_TERM else None


@dataclass(frozen=True)
class AdjustmentEvent:
    """One day-over-day change in the split/dividend adjustment factor.

    ``date`` is the first session on the NEW basis, which is what FMP's ``/splits.date``
    was and what both quarter-bucketing helpers key on, so attribution is unchanged.
    """

    date: str
    observed: float
    numerator: Optional[int] = None
    denominator: Optional[int] = None
    #: The ADJUSTED (`/full`) close of the session before ``date`` — what a dividend step
    #: is a fraction of, so ``prev_close * (1 - observed)`` estimates the per-share amount
    #: on today's share basis. In-memory only: never written to the Supabase tier, so a
    #: stored event reads back ``None`` and its amount is "unknown", never guessed.
    #: ``compare=False`` keeps equality on the event itself (stored vs derived rows).
    prev_close: Optional[float] = field(default=None, compare=False)
    #: What a dividend payment paid per share, on today's share basis (`with_dividend_amounts`).
    #: ``None`` for any other step. In-memory only, like ``prev_close``.
    amount: Optional[float] = field(default=None, compare=False)

    @property
    def is_split(self) -> bool:
        """True when the factor snapped to a nameable split ratio."""
        return self.numerator is not None and self.denominator is not None

    @property
    def ratio(self) -> Optional[float]:
        """The EXACT share multiplier, or None when unclassified.

        Exact matters: callers multiply these together across a window and one compares
        against 1.0 with ``!=``.
        """
        if not self.is_split:
            return None
        return self.numerator / self.denominator  # type: ignore[operator]


@dataclass(frozen=True)
class ShareBasisHistory:
    """The share-count adjustments of a window, with the raw closes they were read from.

    ``closes`` = ISO date -> the close as it TRADED that day (``/non-split-adjusted``). A caller
    that must tell "no split" from "the bars do not cover today's split yet" compares the live
    price with the last of them. In-memory only: a price is never written to the cache table.
    """

    events: List[AdjustmentEvent]
    closes: Dict[str, float]


def _rows_by_date(rows: Optional[Iterable[Dict[str, Any]]], *fields: str) -> Dict[str, float]:
    """`{date: price}` for the first usable field, dropping unusable rows entirely."""
    out: Dict[str, float] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        raw_date = row.get("date")
        if not isinstance(raw_date, str) or len(raw_date) < 10:
            continue
        value = None
        for field in fields:
            value = _finite(row.get(field))
            if value is not None:
                break
        if value is None or value <= _MIN_PRICE:
            continue
        out[raw_date[:10]] = value
    return out


def _settle_live_factor(factors: List[float]) -> List[float]:
    """The factors of a split series, its newest one settled: that of the running session.

    The session has a live price of its own in each series, some percent apart: a 1-for-25 of this
    morning read as 1-for-24. Both are in today's shares when their factor is about 1 and nearer to
    it than to the session before. When not, the split comes after the newest session and every one
    is still in the old shares."""
    if len(factors) < 2:
        return factors
    now, before = math.log(factors[-1]), math.log(factors[-2])
    live = abs(now) <= min(math.log(_LIVE_APART), abs(now - before) + _FACTOR_EPS)
    return [*factors[:-1], 1.0] if live else factors


def _hold_newest_factor(factors: List[float]) -> List[float]:
    """``factors`` (dividend-adjusted price over close, oldest first) without a newest one that no
    dividend can have made: a payment raises the factor, and to 1 at most, so it is never above 1,
    and it is 1 where the session before stands there already.

    While the market is open the newest row of each series is a live price, read at its own moment
    and rounded its own way. On 2026-12-24 at 10:35 in New York the two differed for 169 of 318
    symbols (Santander 11.415 and 11.42, Trane 397.55 and 398.07); the day before, only for Philip
    Morris, whose dividend came off overnight. Above 1 that read as a payment: 6 of 222 payout cards
    wrongly gave that day as the ex-dividend date. Below 1 it could cancel the last small payment in
    `dividend_steps`.

    A factor of 2 or more is a split that one series does not carry yet; it stays, and
    `dividend_steps` leaves it out."""
    if len(factors) < 2 or factors[-1] >= 2.0:
        return factors
    return [*factors[:-1], 1.0 if factors[-2] >= 1.0 else min(factors[-1], 1.0)]


def derive_adjustment_events(
    full_rows: Optional[Iterable[Dict[str, Any]]],
    raw_rows: Optional[Iterable[Dict[str, Any]]],
    *,
    eps: float = _FACTOR_EPS,
    classify: bool = True,
    session: Optional[str] = None,
) -> List[AdjustmentEvent]:
    """Every adjustment-factor discontinuity between an adjusted and a raw price series.

    ``full_rows`` come from ``historical-price-eod/full`` (``close``, adjusted);
    ``raw_rows`` from ``/non-split-adjusted`` or ``/dividend-adjusted`` (``adjClose`` —
    FMP's field naming, not a description).

    The two series are **intersected on date, never zipped by index**: they are aligned in
    practice (measured: zero divergence across large caps, ETFs, recent IPOs, penny stocks,
    international and dash-class symbols) but a single missing bar would otherwise shift
    every subsequent comparison and manufacture events wholesale.

    ``session``: the running one; a bar of it holds a live price (`_settle_live_factor`). A newest
    bar from before it is a real close: on a split's morning the older ones can carry the ratio
    twice (ZYN, WFF), and settled there, a 1-for-10 read as 1-for-100.
    """
    adjusted = _rows_by_date(full_rows, "close", "adjClose", "price")
    raw = _rows_by_date(raw_rows, "adjClose", "close", "price")

    dates = sorted(set(adjusted) & set(raw))
    if len(dates) < 2:
        # A nonexistent or delisted symbol returns 200 with [] on BOTH legs, and a
        # single-bar window has no pair to compare. Both mean "no split", not "unknown".
        return []

    factors: List[Tuple[str, float]] = []
    for d in dates:
        f = raw[d] / adjusted[d]
        if math.isfinite(f) and f > _MIN_PRICE:
            factors.append((d, f))
    running = bool(session and factors and factors[-1][0] >= session)
    if running or not classify:   # `classify=False` is the dividend series
        settled = (_settle_live_factor if classify else _hold_newest_factor)([f for _, f in factors])
        factors = [(d, f) for (d, _), f in zip(factors, settled)]

    events: List[AdjustmentEvent] = []
    for i in range(1, len(factors)):
        d_prev, f_prev = factors[i - 1]
        d_cur, f_cur = factors[i]
        ratio = f_prev / f_cur
        if not math.isfinite(ratio) or ratio <= 0:
            continue
        if abs(ratio - 1.0) <= eps:
            continue
        # `classify=False` for the dividend series. A dividend step is ~0.1-1% and would
        # snap to 1:1 inside `_SNAP_REL_TOL`, labelling every payment a "1-for-1 split" —
        # harmless downstream but a lie in the data.
        frac = snap_to_rational(ratio) if classify else None
        events.append(
            AdjustmentEvent(
                date=d_cur,
                observed=ratio,
                numerator=frac.numerator if frac else None,
                denominator=frac.denominator if frac else None,
                prev_close=adjusted.get(d_prev),
            )
        )
    return events


def _split_rows(symbol: str, events: Iterable[AdjustmentEvent]) -> List[Dict[str, Any]]:
    """The splits among ``events`` in FMP's row shape, newest first, one row per split: see
    :meth:`CorporateActionsService.get_split_rows`."""
    splits = sorted((ev for ev in events if ev.is_split), key=lambda e: e.date, reverse=True)
    return [
        {"symbol": (symbol or "").strip().upper(),
         "date": ev.date,
         "numerator": ev.numerator,
         "denominator": ev.denominator}
        for ev, later in zip(splits, [None, *splits])
        if later is None or not _same_split(ev, later)
    ]


def _unusual_split_rows(
    symbol: str, events: Iterable[AdjustmentEvent],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """:meth:`CorporateActionsService.get_unusual_split_rows` of these ``events``."""
    steps = {ev.date: ev for ev in events if not ev.is_split}
    rows = _split_rows(symbol, [
        replace(ev, numerator=split.numerator, denominator=split.denominator)
        for ev in steps.values() if (split := possible_split(ev.observed))])
    small = [row for row in rows if row["numerator"] + row["denominator"] <= 2 * _UNUSUAL_MAX_TERM]
    return [row for row in rows if row not in small], small


def _split_between(*closes: Tuple[float, float]) -> Optional[Tuple[float, Fraction]]:
    """(how far they are off, the split) that every pair of one close in the old and in the new
    shares tells; None when one tells none, or another."""
    told = {snap_to_rational(old / new) for old, new in closes}
    split = told.pop()
    if told or split is None:
        return None
    return max(abs(old / new / float(split) - 1.0) for old, new in closes), split


def history_in_todays_shares(
    rows: List[Dict[str, Any]], quote: Any, session: date,
) -> Tuple[List[Dict[str, Any]], bool]:
    """The daily history in the shares the live ``quote`` counts, and whether it is.

    On a split's first session FMP's quote is in the new shares at once, with the close it measures
    the day's change from (4 of 4 on 2026-12-19), while its history can keep the old closes for
    hours. A previous close far from each of the last five closes before ``session`` restates them
    by the split between the two; the running session gets the live price if it has no bar yet.
    ``False``: the two count different shares and no split can be named, so nothing is restated."""
    today = session.isoformat()
    closes = {d: c for d, c in _rows_by_date(rows, "close", "price").items() if d < today}
    last = [closes[d] for d in sorted(closes)[-5:]]
    price, previous = (
        _finite(quote.get(key)) if isinstance(quote, dict) else None
        for key in ("price", "previousClose"))
    if (not last or not price or not previous or min(price, previous) <= _MIN_PRICE
            or abs(previous / last[-1] - 1.0) <= _OTHER_SHARES
            or any(abs(previous / close - 1.0) <= _SAME_CLOSE for close in last)):
        return rows, True
    # Before the open the quote can still tell the last session, measured from the close before it.
    # The right pairing fits a split to the cent, the other one by chance.
    fits = [fit for fit in (
        _split_between((last[-2], previous), (last[-1], price)) if len(last) > 1 else None,
        _split_between((last[-1], previous))) if fit]
    if not fits or max(closes) != previous_trading_day(session).isoformat():
        logger.warning(
            "corporate_actions: the quote's previous close %.6g counts other shares than the "
            "history's last closes %s, by no split that can be named", previous, last)
        return rows, False

    ratio = float(min(fits, key=lambda fit: fit[0])[1])

    def restated(row: Dict[str, Any]) -> Dict[str, Any]:
        # The session's own bar can stand on either side: on the one nearer to the live price.
        close = _finite(row.get("close"))
        if str(row.get("date") or "")[:10] >= today and not (
                close and close > 0
                and abs(math.log(close / ratio / price)) < abs(math.log(close / price))):
            return row
        return {**row, **{key: value / ratio for key in ("close", "adjClose", "price")
                          if (value := _finite(row.get(key))) is not None}}

    return with_live_bar([restated(r) for r in rows], price, session), True


def with_live_bar(
    rows: List[Dict[str, Any]], price: Optional[float], session: date,
) -> List[Dict[str, Any]]:
    """The daily history with the live price as the running session's bar where it has none, and
    on that bar as its "traded" price: a look for a split kept since the morning holds the price of
    then, and a stock that doubled since read as a 2-for-1.

    No bar for a stock listed yesterday, whose one close has no second to be compared with."""
    today = session.isoformat()
    if len(rows) < 2 or not price:
        return rows
    if not any(str(r.get("date") or "")[:10] >= today for r in rows):
        rows = [{"date": today, "close": price}, *rows]
    return [{**r, "traded": price} if str(r.get("date") or "")[:10] == today else r for r in rows]


async def _given(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """``rows`` the caller holds, in the place of a read."""
    return rows


def _same_split(ev: AdjustmentEvent, later: AdjustmentEvent) -> bool:
    """`later` names the split of `ev` again: the same ratio within a week."""
    apart = date.fromisoformat(later.date[:10]) - date.fromisoformat(ev.date[:10])
    return apart.days <= 7 and (
        (ev.numerator, ev.denominator) == (later.numerator, later.denominator))


#: A dividend step larger than this share of the prior close is not a dividend this module
#: will put a number on. Real distributions (including December capital-gain payouts) sit
#: far below it; anything above is a corrupt bar or an unclassified action.
_MAX_DIVIDEND_SHARE_OF_PRICE = 0.5


def dividend_steps(events: Iterable[AdjustmentEvent]) -> List[AdjustmentEvent]:
    """The steps that can be dividend payments, newest first.

    * A split moves the dividend-adjusted series too: a dividend step is a fraction of a
      percent, never a factor of 2 (``0.5 < observed``).
    * A payment can only LOWER the factor (``observed < 1``). A rise is a data artefact.
    * A down-step that a later step exactly reverses (product within
      `_DIVIDEND_FACTOR_EPS` of 1, consecutive in date order) is a one-bar glitch or a
      restatement in FMP's series, not a payment — both are dropped (review 2026-11-14).
    """
    ordered = sorted(
        (ev for ev in events or [] if 0.5 < ev.observed < 2.0), key=lambda ev: ev.date
    )
    dropped = set()
    for i in range(len(ordered) - 1):
        a, b = ordered[i], ordered[i + 1]
        if abs(a.observed * b.observed - 1.0) <= _DIVIDEND_FACTOR_EPS:
            dropped.update((i, i + 1))
    kept = [
        ev for i, ev in enumerate(ordered) if i not in dropped and ev.observed < 1.0
    ]
    return sorted(kept, key=lambda ev: ev.date, reverse=True)


def estimated_dividend_amount(event: AdjustmentEvent) -> Optional[float]:
    """Per-share amount implied by a dividend step, or ``None`` when it cannot be estimated.

    On the ex-date the dividend-adjusted factor moves by ``1 - D / prev_close``, so
    ``D = prev_close * (1 - observed)``. It is an ESTIMATE — FMP stores rounded adjusted
    prices, and measured against SOXX's published distributions it reads +0.9% .. +2.7%
    high — so callers print it only with "≈" (see `_DIVIDEND_FACTOR_EPS`).

    ``None`` (never 0, never a guess) for: a missing / non-finite / non-positive prior close,
    a step that is not a payment (``observed >= 1``), or one implying more than
    `_MAX_DIVIDEND_SHARE_OF_PRICE` of the price.
    """
    prev = _finite(getattr(event, "prev_close", None))
    observed = _finite(getattr(event, "observed", None))
    if prev is None or observed is None or prev <= _MIN_PRICE:
        return None
    amount = prev * (1.0 - observed)
    if not math.isfinite(amount) or amount <= 0:
        return None
    if amount >= prev * _MAX_DIVIDEND_SHARE_OF_PRICE:
        return None
    return amount


def with_dividend_amounts(
    events: List[AdjustmentEvent],
    full_rows: Optional[Iterable[Dict[str, Any]]],
    dividend_rows: Optional[Iterable[Dict[str, Any]]],
) -> List[AdjustmentEvent]:
    """``events`` with the ``amount`` of every step that is a dividend payment.

    One day's step keeps the rounding of four prices in it, so a 5-cent payment can read 3 or 7.
    Between two payments the factor moves only by that rounding, and by any payment too small to
    show (`_FACTOR_SESSIONS`), so its median over the sessions before and after averages it out.
    Measured against FMP's own trailing-year figure (2026-12-25, 204 payers): all agree within
    0.5%, against 166 on one day's step."""
    payments = sorted(
        (ev for ev in dividend_steps(events)
         if (estimated_dividend_amount(ev) or 0) > _ROUNDING_STEP),
        key=lambda ev: ev.date,
    )
    if not payments:
        return events
    closes = _rows_by_date(full_rows, "close", "adjClose", "price")
    lowered = _rows_by_date(dividend_rows, "adjClose", "close", "price")
    days = sorted(set(closes) & set(lowered))
    factors = _hold_newest_factor([lowered[day] / closes[day] for day in days])
    cuts = [0, *(bisect_left(days, ev.date) for ev in payments), len(days)]
    amounts = {}
    for ev, previous, cut, following in zip(payments, cuts, cuts[1:], cuts[2:]):
        before = statistics.median(factors[max(previous, cut - _FACTOR_SESSIONS):cut])
        after = statistics.median(factors[cut:min(following, cut + _FACTOR_SESSIONS)])
        amounts[ev.date] = ev.prev_close * (1 - before / after)
    return [
        replace(ev, amount=amounts[ev.date]) if amounts.get(ev.date, 0) > _ROUNDING_STEP else ev
        for ev in events
    ]


# ── Windows ─────────────────────────────────────────────────────────────────────────────

def _quarter_bounds(year: int, quarter: int) -> Tuple[date, date]:
    """Calendar bounds of a 13F reporting quarter, inclusive."""
    if quarter not in (1, 2, 3, 4):
        raise ValueError(f"quarter must be 1-4, got {quarter!r}")
    start_month = 3 * (quarter - 1) + 1
    start = date(year, start_month, 1)
    end = date(year + (quarter == 4), 1 if quarter == 4 else start_month + 3, 1) - timedelta(days=1)
    return start, end


def effective_window_for_quarter(year: int, quarter: int) -> Tuple[str, str]:
    """``(from_excl, to_incl)`` naming exactly the period a 13F quarter describes.

    The half-open shape matches `holders_service._quarter_split_ratios` and
    `whale_service._split_ratio_in_window` ("prev quarter-end < date <= quarter-end"), so
    the unclassified-adjustment gate and the split ratio it guards cover the SAME span.
    Distinct from :func:`window_for_quarters`, which sizes the FETCH and is deliberately
    wider — see :meth:`CorporateActionsService.has_unclassified_adjustment`.
    """
    start, end = _quarter_bounds(year, quarter)
    return (start - timedelta(days=1)).isoformat(), end.isoformat()


def window_for_quarters(pairs: Sequence[Tuple[int, int]]) -> Optional[Tuple[str, str]]:
    """One merged ``(from, to)`` covering every ``(year, quarter)`` asked for.

    Two things this exists to get right:

    **The lead.** The window does NOT start on the quarter boundary. Trading days do not
    land on fixed calendar dates — 2024-03-31 was a Sunday — so ``from=<quarter start>``
    can begin *after* a split that took effect on the quarter's first trading day, leaving
    no prior bar to compare and silently missing it. :data:`_WINDOW_LEAD_DAYS` of calendar
    slack guarantees at least one earlier session across every US market closure.

    **One window, not N.** Callers ask about a run of consecutive quarters. Fetching each
    separately multiplies a ~24 KB pair of responses by the number of quarters for data
    that is one contiguous series.
    """
    valid = [(y, q) for y, q in (pairs or []) if isinstance(y, int) and q in (1, 2, 3, 4)]
    if not valid:
        return None
    starts, ends = zip(*(_quarter_bounds(y, q) for y, q in valid))
    return (
        (min(starts) - timedelta(days=_WINDOW_LEAD_DAYS)).isoformat(),
        max(ends).isoformat(),
    )


#: Lookback when a caller has no lower bound (a fund's first filing, so there is no
#: previous quarter to restate). Generous enough to cover any realistic diff, bounded so
#: the request stays small.
_UNBOUNDED_LOOKBACK_DAYS = 400


def window_for_range(start_excl: Optional[str], end_incl: str) -> Tuple[str, str]:
    """Fetch window covering ``(start_excl, end_incl]``, with the lead applied.

    The consumers filter splits by ``start_excl < date <= end_incl``, so the *fetch* has to
    reach back far enough to have a bar BEFORE ``start_excl`` — otherwise a split effective
    on the first trading day of the range has nothing to compare against. See
    :func:`window_for_quarters` for why the lead is calendar days rather than sessions.
    """
    end = str(end_incl)[:10]
    if start_excl:
        try:
            begin = date.fromisoformat(str(start_excl)[:10]) - timedelta(days=_WINDOW_LEAD_DAYS)
            return begin.isoformat(), end
        except (TypeError, ValueError):
            pass
    try:
        begin = date.fromisoformat(end) - timedelta(days=_UNBOUNDED_LOOKBACK_DAYS)
    except (TypeError, ValueError):
        return end, end
    return begin.isoformat(), end


def recent_quarters(count: int = 4, *, today: Optional[date] = None) -> List[Tuple[int, int]]:
    """The last ``count`` COMPLETED calendar quarters, oldest first.

    13F data always describes a finished quarter (filings lag it by up to 45 days), so a
    caller that does not yet know which quarter it is looking at can bound the fetch with
    this instead of reaching back an arbitrary number of days to "today".

    Ending on a completed quarter also makes the window CLOSED, which matters: a closed
    window's split factors are immutable, so it earns the long cache TTL rather than the
    15-minute one a window touching today would get.
    """
    ref = today or date.today()
    y, q = ref.year, (ref.month - 1) // 3 + 1
    out: List[Tuple[int, int]] = []
    for _ in range(max(1, count)):
        q -= 1
        if q == 0:
            q, y = 4, y - 1
        out.append((y, q))
    return list(reversed(out))


#: Calendar days a window must have been closed for before its derivation is persisted.
#: The Tier-2 row has NO expiry (a closed window's ratios are invariant under FMP's later
#: rescaling), so it must not be written from series that may not yet carry the window's
#: final bar restated: at 00:30 UTC on the day after a quarter end — 20:30 ET, minutes
#: after the close — a split effective on that last session can still be absent from
#: `/full`, and a `[]` derived then would be frozen as "no split" for the quarter every
#: Holders build keys on. Two days covers the vendor's restatement lag with a weekend.
_SETTLE_DAYS = 2


def _window_is_closed(to_date: Optional[str]) -> bool:
    """True when the window ended at least `_SETTLE_DAYS` ago, so its bars are final."""
    if not to_date:
        return False
    try:
        return date.fromisoformat(str(to_date)[:10]) < date.today() - timedelta(days=_SETTLE_DAYS)
    except (TypeError, ValueError):
        return False


def _can_be_the_next_mornings(events: Iterable[AdjustmentEvent], to_date: str) -> bool:
    """Is a step dated on the last session of a window that ended in the last two weeks?

    In the days around a split FMP can divide the closes older than the last one before it twice
    (ZYN, WFF), and then a split of the next quarter's first morning reads as one of this window's
    last session. A stored answer never expires, so this one waits until those days are over."""
    ended = date.fromisoformat(to_date[:10])
    last = previous_trading_day(ended + timedelta(days=1)).isoformat()
    return (date.today() - ended < timedelta(days=_LAST_STEP_SETTLE_DAYS)
            and any(ev.date >= last for ev in events))


# ── Service ─────────────────────────────────────────────────────────────────────────────

class CorporateActionsService:
    """Splits and ex-dividend dates, derived from entitled price series."""

    async def get_adjustment_events(
        self,
        symbol: str,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        *,
        kind: str = "split",
    ) -> List[AdjustmentEvent]:
        """Every adjustment-factor discontinuity for ``symbol`` inside the window.

        ``kind="split"`` compares against ``/non-split-adjusted`` (share-basis changes);
        ``kind="dividend"`` against ``/dividend-adjusted`` (ex-dividend dates).

        A derivation that could not be performed reads as `[]` here — the same shape
        callers have always received. Anything that must tell the two apart uses
        :meth:`_events_or_none` instead; :meth:`has_unclassified_adjustment` does, because
        for it "we could not look" has to arm the magnitude backstop rather than clear it.
        """
        return (await self._events_or_none(symbol, from_date, to_date, kind=kind)) or []

    async def _events_or_none(
        self,
        symbol: str,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        *,
        kind: str = "split",
    ) -> Optional[List[AdjustmentEvent]]:
        """As :meth:`get_adjustment_events`, but ``None`` when the derivation failed.

        Nothing is cached in EITHER tier for a failure — see :meth:`_derive`. A blocked or
        empty symbol still returns `[]`: that is a real, permanent answer, not a failure.
        """
        sym = (symbol or "").strip().upper()
        if not sym:
            return []
        if is_blocked_symbol(sym):
            # Indices, commodities, crypto and FX are outside the licence at the SYMBOL
            # level. `fmp.py` would refuse anyway; short-circuiting keeps that off the
            # exception path. ⚠️ FMP itself serves `/non-split-adjusted` for these even
            # though `/full` 402s them — our guard is deliberately stricter than theirs.
            logger.debug("corporate_actions: %s is outside the licence — no events", sym)
            return []

        key = f"ca:{kind}:{sym}:{from_date or ''}:{to_date or ''}"
        ttl = _EVENTS_TTL_CLOSED if _window_is_closed(to_date) else _EVENTS_TTL_OPEN
        hit = _cache_get(key, ttl)
        if hit is not None:
            return hit

        if key in _inflight:
            # Shielded so a caller that times out cannot cancel the shared fetch and leave
            # every other awaiter with a CancelledError. A whale profile fans out over many
            # suspect tickers and they collide on the same symbol constantly.
            return await asyncio.shield(_inflight[key])

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[key] = future
        try:
            events = None
            closed = _window_is_closed(to_date) and bool(from_date)
            # Belt AND braces around the cache tier. `_db_get`/`_db_put` already swallow
            # their own failures, but a cache must never be ABLE to break the request it
            # is meant to accelerate — including when a future edit forgets that.
            if closed:
                try:
                    events = await self._db_get(sym, kind, from_date, to_date)
                except Exception as e:
                    logger.warning(
                        "corporate_actions: cache read raised for %s (%s: %s) — deriving",
                        sym, type(e).__name__, e,
                    )
                    events = None
            if events is None:
                events = await self._derive(sym, from_date, to_date, kind)
                if events is None:
                    # DO NOT CACHE A FAILURE, in either tier. Persisting it writes a row
                    # that is byte-identical to the legitimate "no adjustment in this
                    # window", into a table with no expiry and no read-side freshness
                    # predicate — so nothing could ever find or heal it again. The
                    # in-memory tier is skipped for the same reason on a smaller clock
                    # (`_EVENTS_TTL_CLOSED` is 6h). Re-derives on the next call instead.
                    logger.warning(
                        "corporate_actions: derivation degraded for %s %s %s..%s — "
                        "caching NOTHING; callers must treat this as unknown, not as "
                        "'no corporate action'", sym, kind, from_date, to_date,
                    )
                    if not future.done():
                        future.set_result(None)
                    return None
                if closed and not (
                        kind == "split" and _can_be_the_next_mornings(events, to_date)):
                    try:
                        await self._db_put(sym, kind, from_date, to_date, events)
                    except Exception as e:
                        logger.warning(
                            "corporate_actions: cache write raised for %s (%s: %s) "
                            "— non-fatal", sym, type(e).__name__, e,
                        )
            _cache_set(key, events)
            if not future.done():
                future.set_result(events)
            return events
        except asyncio.CancelledError:
            # CancelledError is a BaseException, so it skips `except Exception`
            # below. Without this arm the future is never settled and every joiner
            # parked on `asyncio.shield(...)` waits for the life of the process —
            # while `finally` has already popped the key, so nothing can recover it.
            fail_shared_future(future, RuntimeError("shared fetch was cancelled"))
            raise
        except Exception as e:
            fail_shared_future(future, e)
            raise
        finally:
            _inflight.pop(key, None)

    async def _derive(
        self, sym: str, from_date: Optional[str], to_date: Optional[str], kind: str
    ) -> Optional[List[AdjustmentEvent]]:
        """Derived events, or ``None`` when the derivation could not be performed.

        ⚠️ ``None`` and ``[]`` MUST stay distinct all the way out of this module. `[]`
        means "we looked and this window holds no adjustment" — the correct answer for the
        large majority of queries, and worth caching forever. `None` means "we could not
        look", and caching it is how a transient FMP 429 becomes a permanent, confident
        lie: a stored `[]` is byte-identical to the legitimate answer, so no later query,
        TTL or DELETE predicate can ever find it again.

        The consequence is not cosmetic. A poisoned row makes `_split_ratio_in_window`
        yield 1.0 (no restatement) AND `has_unclassified_adjustment` yield False (magnitude
        backstop disarmed) — both failing OPEN, and the fail-closed handlers in
        `whale_service` / `holders_service` never fire because a cached row raises nothing.
        That is precisely the KLAC 10:1 rendering BlackRock at +$34,275.0M / +901.88%, and
        `whale_service` writing that fabricated BOUGHT into `whale_trades`, which feeds
        user alerts.
        """
        legs = await self._price_legs(sym, from_date, to_date, kind)
        if legs is None:
            return None
        return self._events_from_legs(sym, legs, kind, session_trading_date().isoformat())

    async def _price_legs(
        self, sym: str, from_date: Optional[str], to_date: Optional[str], kind: str,
        adjusted: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]]:
        """(adjusted rows, raw or dividend-adjusted rows) for the window, or ``None`` when
        either one cannot be used (see :meth:`_derive`). ``adjusted``: rows the caller holds, so
        they are not read."""
        fmp = get_fmp_client()
        is_dividend = kind == "dividend"
        raw_call = (
            fmp.get_historical_prices_dividend_adjusted(sym, from_date, to_date)
            if is_dividend
            else fmp.get_historical_prices_non_split_adjusted(sym, from_date, to_date)
        )
        full, raw = await asyncio.gather(
            fmp.get_historical_prices(sym, from_date, to_date) if adjusted is None
            else _given(adjusted),
            raw_call,
            return_exceptions=True,
        )

        # BOTH legs or nothing. The derivation is a ratio between the two series, so one
        # leg alone cannot produce an answer — and must not be allowed to look like one.
        # Returns None, NOT `[]`: see the docstring. This used to return `[]`, which the
        # caller then persisted as a permanent "no corporate action".
        for label, leg in (("full", full), (kind, raw)):
            if isinstance(leg, BaseException):
                logger.warning(
                    "corporate_actions: %s leg failed for %s (%s: %s) — cannot derive",
                    label, sym, type(leg).__name__, leg,
                )
                return None

        full_rows = full if isinstance(full, list) else (full or {}).get("historical", [])
        raw_rows = raw if isinstance(raw, list) else (raw or {}).get("historical", [])

        # A caller bug must not silently derive a split from a different company's prices.
        for rows, label in ((full_rows, "full"), (raw_rows, kind)):
            for row in rows or []:
                got = (row.get("symbol") or "").upper() if isinstance(row, dict) else ""
                if got and got != sym:
                    logger.error(
                        "corporate_actions: %s leg for %s returned rows for %s — refusing",
                        label, sym, got,
                    )
                    return None
                break

        # A leg that came back EMPTY is a third route to the same poison, and the
        # exception check above structurally cannot see it: `fmp.get_historical_prices_
        # non_split_adjusted` coerces any non-list response to `[]`, so a 200-with-junk
        # answers "successfully, with nothing". Two points are the minimum for a ratio
        # SERIES, and any real closed window holds ~60 trading days — so a short leg means
        # the derivation is broken, not that the market was quiet.
        for rows, label in ((full_rows, "full"), (raw_rows, kind)):
            if len(rows or []) < 2:
                logger.warning(
                    "corporate_actions: %s leg for %s returned %d rows over %s..%s — too "
                    "short to derive a ratio series; refusing rather than reporting 'none'",
                    label, sym, len(rows or []), from_date, to_date,
                )
                return None
        return full_rows, raw_rows

    @staticmethod
    def _events_from_legs(
        sym: str, legs: Tuple[List[Dict[str, Any]], List[Dict[str, Any]]], kind: str,
        session: Optional[str] = None,
    ) -> List[AdjustmentEvent]:
        """The adjustment events of two usable price series, logging each unnameable one."""
        is_dividend = kind == "dividend"
        events = derive_adjustment_events(
            *legs,
            eps=_DIVIDEND_FACTOR_EPS if is_dividend else _FACTOR_EPS,
            classify=not is_dividend,
            session=session,
        )
        if is_dividend:
            return with_dividend_amounts(events, *legs)
        for ev in events:
            if not ev.is_split and kind == "split":
                logger.info(
                    "corporate_actions: %s %s factor %.6f is not a nameable split ratio "
                    "(spin-off, or a reverse split outside 1:%d) — left unclassified; the "
                    "share-flow magnitude backstop decides",
                    sym, ev.date, ev.observed, _MAX_TERM,
                )
        return events

    async def get_share_basis_or_none(
        self, symbol: str, from_date: str, to_date: str
    ) -> Optional[ShareBasisHistory]:
        """Every share-count adjustment in the window WITH the raw closes, or ``None`` when it
        could not be read. Two price-series calls and no cache: the one caller
        (`portfolio_live_amounts`) asks rarely and keeps its own memo. A symbol outside the
        licence has no history and answers an empty one."""
        sym = (symbol or "").strip().upper()
        if not sym or is_blocked_symbol(sym):
            return ShareBasisHistory([], {})
        legs = await self._price_legs(sym, from_date, to_date, "split")
        if legs is None:
            return None
        return ShareBasisHistory(
            events=self._events_from_legs(sym, legs, "split"),
            closes=_rows_by_date(legs[1], "adjClose", "close", "price"),
        )

    async def get_daily_basis_or_none(
        self, symbol: str, from_date: str, to_date: str
    ) -> Optional[List[Tuple[str, float, float]]]:
        """``(date, close as it traded, close on today's share count)`` per session, oldest first;
        ``None`` when it could not be read. Two price-series calls and no cache: both callers
        (`price_alert_splits`, `company_shares_service`) ask rarely and keep what they made of it.

        For a caller that must not depend on WHICH day a split is dated: measured 2026-12-19, the
        traded closes OLDER than the last session before a split can be divided twice (ZYN, WFF), so
        the derived events carry the split on two days. The newest session whose two closes differ
        was right for all four splits measured."""
        sym = (symbol or "").strip().upper()
        if not sym or is_blocked_symbol(sym):
            return []
        legs = await self._price_legs(sym, from_date, to_date, "split")
        if legs is None:
            return None
        adjusted = _rows_by_date(legs[0], "close", "adjClose", "price")
        raw = _rows_by_date(legs[1], "adjClose", "close", "price")
        return [(d, raw[d], adjusted[d]) for d in sorted(set(raw) & set(adjusted))]

    # ── Supabase tier ───────────────────────────────────────────────────────────────
    # ONLY closed windows are stored. A closed window's factors are immutable: FMP
    # restates its adjusted series after every corporate action, so `f[d]` for an old date
    # does change — but the RATIO between two consecutive days inside the window does not,
    # because any later rescaling multiplies both sides equally. That is what makes this
    # safe to keep with no expiry, and it is why nothing here persists a price.
    #
    # Both halves degrade silently-but-loudly: a missing table (migration 159 not yet
    # applied) or any Supabase failure just means the derivation runs. Deploy order does
    # not matter, same posture as 157/158.

    async def _db_get(
        self, sym: str, kind: str, from_date: str, to_date: str
    ) -> Optional[List[AdjustmentEvent]]:
        try:
            from app.database import get_supabase  # noqa: PLC0415

            def _q():
                return (
                    get_supabase()
                    .table("corporate_action_cache")
                    .select("events")
                    .eq("symbol", sym).eq("kind", kind)
                    .eq("from_date", from_date).eq("to_date", to_date)
                    .limit(1)
                    .execute()
                )

            rows = (await asyncio.to_thread(_q)).data or []
        except Exception as e:
            logger.warning(
                "corporate_actions: cache read failed for %s %s (%s: %s) — deriving",
                sym, kind, type(e).__name__, e,
            )
            return None
        if not rows:
            return None
        raw = rows[0].get("events")
        if not isinstance(raw, list):
            return None
        out: List[AdjustmentEvent] = []
        for item in raw:
            if not isinstance(item, dict) or not item.get("date"):
                continue
            observed = _finite(item.get("observed"))
            if observed is None:
                continue
            # `numerator`/`denominator` get the same scrutiny as `observed`. They arrive
            # from JSONB, which carries no type or range guarantee, and `is_split` is just
            # "both are not None" — so `{"numerator": 10, "denominator": 0}` reads as a
            # classified split and `AdjustmentEvent.ratio` raises ZeroDivisionError inside
            # the restatement math, while a string pair raises TypeError. Neither is
            # caught downstream. Dropping the pair degrades the event to UNCLASSIFIED,
            # which is the conservative direction: an unclassified action ARMS the
            # implausible-share-flow backstop rather than fabricating a share multiplier.
            num, den = _positive_int(item.get("numerator")), _positive_int(item.get("denominator"))
            if (num is None) != (den is None):
                num = den = None
            if num is None or den is None:
                logger.warning(
                    "corporate_actions: cache row for %s %s on %s has an unusable "
                    "ratio (%r/%r) — treating the event as unclassified",
                    sym, kind, item.get("date"),
                    item.get("numerator"), item.get("denominator"),
                )
                num = den = None
            out.append(
                AdjustmentEvent(
                    date=str(item["date"])[:10],
                    observed=observed,
                    numerator=num,
                    denominator=den,
                )
            )
        return out

    async def _db_put(
        self, sym: str, kind: str, from_date: str, to_date: str,
        events: List[AdjustmentEvent],
    ) -> None:
        try:
            from app.database import get_supabase  # noqa: PLC0415

            payload = {
                "symbol": sym, "kind": kind,
                "from_date": from_date, "to_date": to_date,
                # An EMPTY list is a meaningful, valuable result — "no split in this
                # window" is the answer to the large majority of queries — so it is
                # stored, not skipped.
                "events": [
                    {"date": e.date, "observed": e.observed,
                     "numerator": e.numerator, "denominator": e.denominator}
                    for e in events
                ],
            }

            def _w():
                return (
                    get_supabase()
                    .table("corporate_action_cache")
                    .upsert(payload, on_conflict="symbol,kind,from_date,to_date",
                            returning="minimal")
                    .execute()
                )

            await asyncio.to_thread(_w)
        except Exception as e:
            logger.warning(
                "corporate_actions: cache write failed for %s %s (%s: %s) — non-fatal",
                sym, kind, type(e).__name__, e,
            )

    async def get_split_rows(
        self, symbol: str, from_date: Optional[str] = None, to_date: Optional[str] = None
    ) -> Optional[List[Dict[str, Any]]]:
        """Splits in FMP's own ``/splits`` row shape — or **None** when it could not look.

        ``[{"date": "2024-06-10", "numerator": 10, "denominator": 1}, ...]``, newest first
        to match what the retired endpoint returned.

        ⚠️ ``None`` (a failed derivation: a price leg raised, a symbol mismatch, <2 bars)
        is NOT ``[]`` (looked, no split). This used to collapse the two via
        :meth:`get_adjustment_events`'s ``or []``, and the collapse was load-bearing in
        the worst way: `whale_service` and `holders_service` run TWO derivations per
        ticker — this one for the ratio, `has_unclassified_adjustment` for the backstop
        gate — and a failure is deliberately cached in neither tier, so the first could
        degrade (one 429 in a 25-ticker burst) while the second, a fresh re-derive,
        succeeded. Ratio 1.0 (no restatement) AND gate False (a cleanly classified 10:1
        is not "unclassified") is the one combination that writes the raw 10x share diff
        to `whale_trades` as a BOUGHT. Callers treat ``None`` as "could not check" and arm
        the magnitude backstop, exactly as they do for a raised exception.

        Emitting FMP's shape rather than a new one is deliberate: it lets
        ``holders_service._quarter_split_ratios`` and
        ``whale_service._split_ratio_in_window`` stay byte-for-byte unchanged, keeping the
        tests they already have. Only the *fetch* moved.

        Unclassified adjustments are **not** included — they are not splits, and a caller
        parsing this shape must never see a row it cannot interpret. Use
        :meth:`get_adjustment_events` for the full picture.

        One split is one row. In the days around a split FMP can divide the older closes twice
        (ZYN 1-for-12, WFF 1-for-10, measured 2026-12-19), which dates it on two sessions: a
        caller that multiplies the rows made 1-for-144 of it. The later date is kept, the first
        session on the new shares.
        """
        events = await self._events_or_none(symbol, from_date, to_date, kind="split")
        return None if events is None else _split_rows(symbol, events)

    async def get_running_split_rows(
        self, symbol: str, adjusted_rows: Iterable[Dict[str, Any]], *, all_named: bool = False,
    ) -> Optional[List[Dict[str, Any]]]:
        """The splits since the last finished quarter and in the month before its end, in
        :meth:`get_split_rows`' shape and with its ``None`` for "could not look"; also one past
        1-for-100 or 100-for-1. With ``all_named`` also ``None`` when the prices of the last
        `_RUNNING_LEAD_DAYS` step by more than a tenth on a day no split can be named for: a 5-for-4
        and a spin-off look the same."""
        events = await self._running_events(symbol, adjusted_rows)
        if events is None:
            return None
        rows = [*_split_rows(symbol, events), *_unusual_split_rows(symbol, events)[0]]
        since = (session_trading_date() - timedelta(days=_RUNNING_LEAD_DAYS)).isoformat()
        named = {row["date"] for row in rows}
        if all_named and any(
                ev.date >= since and not ev.is_split and ev.date not in named
                and abs(math.log(ev.observed)) > _STEP_COUNTS for ev in events):
            return None
        return rows

    async def get_unusual_split_rows(
        self, symbol: str, adjusted_rows: Iterable[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """(the splits past 1-for-100 or 100-for-1, the steps that can be a 5-for-4 or a spin-off)
        among the adjustments :meth:`get_split_rows` leaves out, in its shape
        (:func:`possible_split`).

        From the looks behind the last four quarters' :meth:`get_split_rows` and
        :meth:`get_running_split_rows`: when both have answered, this asks for nothing."""
        window = window_for_quarters(recent_quarters(4)) or (None, None)
        return _unusual_split_rows(symbol, [
            *await self.get_adjustment_events(symbol, *window),
            *(await self._running_events(symbol, adjusted_rows) or [])])

    async def _running_events(
        self, symbol: str, adjusted_rows: Iterable[Dict[str, Any]]
    ) -> Optional[List[AdjustmentEvent]]:
        """Every adjustment since the last finished quarter and in the month before its end, ``None``
        for "could not look".

        ONE price-series call per stock and trading day (owner, 2026-12-31): ``adjusted_rows`` is
        the daily history the caller holds already, and the closes as they traded are kept for the
        day of its newest bar. The closes, not the answer: FMP restates its history some hours into
        a split's first session, and the next build finds the split with no further call. A window of
        its own that ends today costs two calls, every quarter of an hour. Without two sessions
        since then (a new listing, a delisted stock) nothing is asked, nor for one close older than
        a week: that stock stopped trading, and the live price beside it only repeats it."""
        sym, today = (symbol or "").strip().upper(), session_trading_date()
        ended = _quarter_bounds(*recent_quarters(1)[0])[1]
        since = (ended - timedelta(days=_RUNNING_LEAD_DAYS)).isoformat()
        adjusted = {
            day: close for day, close in
            _rows_by_date(adjusted_rows, "close", "adjClose", "price").items() if day >= since
        }
        closed = [day for day in adjusted if day < today.isoformat()]
        if not sym or is_blocked_symbol(sym) or len(adjusted) < 2 or (
                len(closed) == 1 and closed[0] < (today - timedelta(days=7)).isoformat()):
            return []

        def as_rows(closes: Dict[str, float]) -> List[Dict[str, Any]]:
            return [{"date": day, "close": close} for day, close in closes.items()]

        newest = max(adjusted)
        key = f"ca:running:{sym}:{since}:{newest}"

        async def read() -> None:
            legs = await self._price_legs(sym, since, newest, "split", adjusted=as_rows(adjusted))
            closes = _rows_by_date(legs[1], "adjClose", "close", "price") if legs else {}
            if len(set(closes) & set(adjusted)) < 2:
                _cache_set(f"{key}:failed", True)
            else:
                _cache_set(key, closes)

        if _cache_get(key, _RUNNING_TTL) is None and not _cache_get(f"{key}:failed", _RUNNING_RETRY):
            task = _RUNNING_READS.start(key, read)
            if task is not None:
                await asyncio.wait({task}, timeout=_RUNNING_TIMEOUT)
        traded = _cache_get(key, _RUNNING_TTL)
        if traded is None:
            logger.warning(
                "corporate_actions: could not look for a split of %s since %s — asked again with "
                "a later build", sym, since,
            )
            return None
        # Without a traded price of the newest session yet, its split still belongs to it.
        raw = {newest: adjusted[newest],
               **{day: close for day, close in traded.items() if day in adjusted},
               **_rows_by_date(adjusted_rows, "traded")}   # the live one, not the kept look's
        return self._events_from_legs(
            sym, (as_rows(adjusted), as_rows(raw)), "split", today.isoformat())

    async def has_unclassified_adjustment(
        self,
        symbol: str,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        *,
        effective_from: Optional[str] = None,
        effective_to: Optional[str] = None,
    ) -> bool:
        """True when this window holds an adjustment we could NOT resolve to a split ratio.

        This is the signal the 13F magnitude backstop should key on. Suppressing a holder's
        move purely because it is large is wrong at the per-holder level: measured against
        real FMP 13F analytics (2026 Q2, 10 mega-caps, 1,000 rows), `|change| >= 50% of
        shares held` fires on **10.1%** of rows — Citadel +212% in XOM, UBS -62%, Barclays
        -34% in KO — none of which involve a corporate action at all. Those are the
        highest-conviction trades on the screen.

        The threshold is calibrated for an AGGREGATE across every holder, where a >50% net
        move genuinely is implausible (`_build_institutional_flow_summary`,
        `_compute_quarter_flow`). Per holder, doubling or halving a position is routine.

        So the backstop is gated on this instead: it fires only when something happened in
        the window that the classifier declined to name — a spin-off, or a reverse split
        outside `_MAX_TERM`. Shares the cache with `get_split_rows`, so asking both costs
        one fetch.

        ⚠️ THE FETCH WINDOW IS NOT THE EFFECTIVE WINDOW, and conflating them made this
        gate systematically over-wide. `from_date`/`to_date` size the DERIVATION: they are
        deliberately generous so the cache is shared with `get_split_rows` and so a split
        on the first trading day of the range still has a prior bar
        (`_WINDOW_LEAD_DAYS`). The question being asked is narrower — "did something
        unnameable happen in the period these 13F counts describe" — and every caller
        already filters its split RATIO that way (`_quarter_split_ratios`,
        `_split_ratio_in_window`, both `start_excl < date <= end_incl`).

        Measured over-reach when they are conflated:
          * Holders — fetch is four quarters (375 days) while the ratio is narrowed to the
            single data quarter (91 days). T's WBD spin-off of 2025-07-01, named in this
            module's docstring as unclassifiable, kept the gate True for a FULL YEAR of
            subsequent quarters, arming the magnitude backstop on rows with no corporate
            action anywhere near them — the 10.1% deletion this gate exists to prevent.
          * Whale — `window_for_range` backs the start off by 10 days, so an event in the
            previous quarter's last 10 days (~11% of every diff) flagged the current one,
            while the ratio path correctly ignored it.

        Pass `effective_from`/`effective_to` to filter events to `effective_from < date <=
        effective_to`. Omitting them keeps the whole fetch window, which is right only
        when the caller genuinely means it.
        """
        events = await self._events_or_none(symbol, from_date, to_date, kind="split")
        if events is None:
            # FAIL CLOSED. "We could not derive" is not "there is no corporate action" —
            # and this is the single gate on the 13F magnitude backstop, so answering
            # False here disarms it in all three writers at once. Returning True costs
            # some suppressed rows on a transient upstream failure; returning False costs
            # a fabricated multi-million-dollar BOUGHT in `whale_trades` and user alerts.
            # `_whale_common` settles the trade-off: "a missing bar is recoverable; a
            # fabricated BOUGHT that feeds an alert is not."
            logger.warning(
                "corporate_actions: cannot determine unclassified adjustments for %s "
                "%s..%s — arming the magnitude backstop (fail-closed)",
                symbol, from_date, to_date,
            )
            return True
        lo = str(effective_from)[:10] if effective_from else None
        hi = str(effective_to)[:10] if effective_to else None
        return any(
            not ev.is_split
            and (lo is None or ev.date > lo)
            and (hi is None or ev.date <= hi)
            for ev in events
        )

    async def unclassified_adjustment_or_none(
        self,
        symbol: str,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        *,
        effective_from: Optional[str] = None,
        effective_to: Optional[str] = None,
    ) -> Optional[bool]:
        """TRI-STATE twin of :meth:`has_unclassified_adjustment`: ``True`` / ``False`` when
        the window could be derived, ``None`` when it could not (a price leg raised, came
        back short, or carried another symbol's rows).

        Same fetch window, same cache, same ``effective_from < date <= effective_to``
        filter. The difference is the failure answer, and it is the whole point:
        :meth:`has_unclassified_adjustment` fails CLOSED (``True``) because, for the 13F
        magnitude backstop, "could not look" must arm the backstop. A caller that is NOT
        a backstop — the Signal of Confidence spin-off guard, where ``True`` swaps the
        relative dividend verdict for the absolute ladder — read that fail-closed ``True``
        as "a spin-off happened": one 429 on either price leg turned AAPL's "Fair" into a
        red "Low" and the build was persisted for a day. Such a caller needs to see
        "unknown" and decide for itself. The 13F callers keep the fail-closed method.
        """
        events = await self._events_or_none(symbol, from_date, to_date, kind="split")
        if events is None:
            logger.warning(
                "corporate_actions: cannot determine unclassified adjustments for %s "
                "%s..%s — answering UNKNOWN (None), not 'none' and not 'one'",
                symbol, from_date, to_date,
            )
            return None
        lo = str(effective_from)[:10] if effective_from else None
        hi = str(effective_to)[:10] if effective_to else None
        return any(
            not ev.is_split
            and (lo is None or ev.date > lo)
            and (hi is None or ev.date <= hi)
            for ev in events
        )

    async def unclassified_adjustment_dates_or_none(
        self, symbol: str, from_date: Optional[str] = None, to_date: Optional[str] = None,
    ) -> Optional[List[str]]:
        """The dates (newest first) of share-basis changes inside the window that could NOT be
        resolved to a split ratio — a reverse split beyond 1-for-100, a spin-off — or None when
        the window could not be derived. Same derivation and cache key as :meth:`get_split_rows`
        (no extra upstream call after it). For Ask Cay AI's splits line (final review
        2026-10-09): `get_split_rows` drops these events, so a window holding only a 1-for-150
        reverse split read as "no stock split" — a confident false statement."""
        events = await self._events_or_none(symbol, from_date, to_date, kind="split")
        if events is None:
            return None
        return sorted((ev.date for ev in events if not ev.is_split), reverse=True)

    async def get_dividend_events(
        self, symbol: str, from_date: Optional[str] = None, to_date: Optional[str] = None
    ) -> List[AdjustmentEvent]:
        """Dividend steps inside the window, newest first. A failed derivation is `[]`.

        Each event carries ``prev_close`` so :func:`estimated_dividend_amount` can put an
        ESTIMATED amount on it — the ETF dividend history prints that with "≈" (owner
        decision 2026-11-14). Stocks never print one: KO's half-cent dividends do not round
        to the declared value, and Signal of Confidence prints exact per-share amounts from
        ``ratios`` (period=annual).
        """
        return (await self.get_dividend_events_or_none(symbol, from_date, to_date)) or []

    async def get_dividend_events_or_none(
        self, symbol: str, from_date: Optional[str] = None, to_date: Optional[str] = None
    ) -> Optional[List[AdjustmentEvent]]:
        """As :meth:`get_dividend_events`, but ``None`` when the price series could not be read,
        for a caller that must not take that for "pays no dividend" (Signal of Confidence).

        The dates are ex-dividend dates, verified exact on AAPL (11/11) and SOXX (5/5)."""
        events = await self._events_or_none(symbol, from_date, to_date, kind="dividend")
        return None if events is None else dividend_steps(events)


_service: Optional[CorporateActionsService] = None


def get_corporate_actions_service() -> CorporateActionsService:
    global _service
    if _service is None:
        _service = CorporateActionsService()
    return _service


def corporate_actions_source(owner: Any = None) -> Any:
    """The corporate-actions primitive for ``owner``, honouring an injected stand-in.

    Mirrors ``price_service.price_source``. Services hold their upstream as ``self.fmp``
    and dozens of tests drive them by assigning a fake to it; splits no longer come from
    that client, so they need a seam of their own — set ``svc.corporate_actions``.
    Production never sets it, so ``owner`` falls through to the singleton.
    """
    injected = getattr(owner, "corporate_actions", None)
    return injected if injected is not None else get_corporate_actions_service()
