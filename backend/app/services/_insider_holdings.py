"""What each insider HOLDS after their latest reported Form 4 transactions — pure, no I/O.

WHY THIS EXISTS (TestFlight 1.0 (11), 2026-10-05). In an Updates chat on CRWV, right after
a director's Form 4 sale, "how many shares does he own now?" got "Caydex does not have
information on Director Brian Venturo's current total ownership". It did have it: every
Form 4 line carries ``securitiesOwned`` — the filing's "Amount of Securities Beneficially
Owned Following Reported Transaction(s)" column — and the Holders build fetches those rows
on every build. It summed the trades and dropped the balances.

Three things make "the balance after the latest transaction" harder than "the last row",
all measured on the live CRWV / NVDA feeds (2026-10-05):

  * A filing's lines are NOT listed in the order they happened. Venturo's 2026-09-30
    filing lists +17,391 → 368,142, then +109,380 → 350,751, then −65,616 → 302,526: the
    vest that came FIRST is listed second. "The first row of the day" or "the last row" is
    a coin flip; the end-of-day balance is found by CHAINING each line's balance before it
    (balance after − change) onto another line's balance after (`_chain`).
  * Indirect holdings are several holdings. A row says direct or indirect but not WHICH
    trust, family member or entity, and one CRWV director holds Class B through at least
    four of them (4,990,542 and 2,871,000 after two same-day conversions, plus a 1,578,349
    gift between two others). Each indirect chain's last balance is reported on its own,
    with its own date — never summed into one number nothing vouches for. One exception: what
    somebody with two share classes holds of all of them (`every_class`). And a chain can
    BREAK where the feed is missing a row: NVDA's CEO's main trust reads 581,378,470 on
    2025-09-15 and 521,378,470 before its next row, a 60,000,000-share move no fetched row
    records — so a balance last reported before the line's newest indirect transaction is
    marked ``reported_earlier`` (a separate holding OR an older state of a listed one).
  * Rows carry gaps: Form 4 lines with no code, no ownership form and 0 shares (Magnetar,
    2026-08-13; NVDA's empty Form 3s) would read "holds 0"; NVDA's 2024 sales arrive with
    no direct/indirect flag at all.

Rules that keep it honest:
  * A balance is the reported number or nothing. Missing, null, negative, non-finite,
    boolean or non-numeric ``securitiesOwned`` is UNKNOWN (`holding_value` → None), never 0;
    an acquisition whose reported balance is smaller than the shares it acquired is a unit
    error and unknown too (the CEO-buys card's rule, `signals_service`).
  * A row that cannot be placed (no direct/indirect flag) never becomes a balance, but a
    LATER such row, or a later row on the line with no usable balance, marks the balances
    it may have changed (`changed_after`).
  * A same-day group whose end-of-day balance the rows cannot decide stays ambiguous
    (`possible_shares`) until a later row's balance-before resolves it.

The input is the Holders build's rows AFTER `_insider_common.prepare_insider_rows` (this
issuer only, equity lines only, Form 4/A supersession). Options, RSUs and other derivative
lines are therefore not here — and are not "shares owned".
"""

from __future__ import annotations

import logging
import math
import re
import unicodedata
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from app.services._insider_common import (
    _display_name,
    _MARKET_PRICED,
    _filing_date,
    _finite_number,
    _form_type,
    _normalize_cik,
    _share_class_token,
    clean_role_title,
    filter_issuer_rows,
    insider_reporter_key,
    is_equity_line,
    officer_title,
    restated_share_count,
    share_class_multiple,
    transaction_family,
)

logger = logging.getLogger(__name__)

# Shares. A chain links when one line's balance-before equals another's balance-after
# within half a share (FMP balances are whole shares; fractional DRIP lots round).
_TOLERANCE = 0.5
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# A numeric STRING balance is accepted only as plain digits (an optional decimal part): "1e9",
# "-5", "1,234" and "NaN" are not balances a filing reports.
_PLAIN_NUMBER_RE = re.compile(r"^\d{1,15}(?:\.\d{1,6})?$")
_LABEL_MAX = 60
_ROLE_RAW_MAX = 200

#: People kept per issuer (most recent filers first), indirect balances kept per line, the
#: trades summarised for the newest day, and the balances an ambiguous day may have ended on.
MAX_PEOPLE = 25
MAX_INDIRECT_BALANCES = 5
MAX_TRADES = 4
MAX_CANDIDATES = 8
#: A filer this much staler than the newest one has most likely left (see the public function).
INACTIVE_AFTER_DAYS = 730
#: People left out (by the cap or as stale) are NAMED, up to this many per list.
MAX_NAMED = 40


def holding_value(value: Any) -> Optional[float]:
    """A reported share balance, or None when the field does not carry one — NEVER a coerced 0.

    None, booleans, negatives, NaN/±inf, and strings that are not plain digits are unknown.
    A real 0 (the person sold everything on that line) is kept: it is a reported number."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not _PLAIN_NUMBER_RE.match(text):
            return None
        number = float(text)
    else:
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _shares_transacted(value: Any) -> Optional[float]:
    number = _finite_number(value)
    return abs(number) if number is not None else None


def _positive_price(value: Any) -> Optional[float]:
    number = _finite_number(value)
    return number if number is not None and number > 0 else None


@dataclass
class _Row:
    order: int                 # position in the feed (FMP: newest filing first)
    reporter: str
    name: Any
    title: Any
    share_class: str           # "class-a" for "Class A Common Stock", "" for an unclassed line
    held: Optional[str]        # "direct" | "indirect" | None (the row did not say)
    security: str
    date: str                  # trade date, else filing date (YYYY-MM-DD)
    filed: str                 # filing date, "" when absent
    after: Optional[float]     # the reported balance after this line; None = unknown
    change: Optional[float]    # signed: + acquired, − disposed; None = unknown
    shares: Optional[float]
    price: Optional[float]
    code: str                  # FMP transactionType ("S-Sale"), "" when absent
    acquired: Optional[bool]
    # A separately reported LOT: a Form 4 line with no transaction (no code, no shares) that
    # only reports a balance, listed beside the lines that trade. (A Form 3 / Form 5 holding
    # line is not one — it states where the traded position stood; see `_parse`.)
    statement: bool = False

    @property
    def before(self) -> Optional[float]:
        if self.after is None or self.change is None:
            return None
        return self.after - self.change


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _is_day(text: Any) -> bool:
    """A real calendar date in ``YYYY-MM-DD`` form ("2026-02-30" matches the shape only)."""
    if not isinstance(text, str) or not _DATE_RE.match(text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _filed_day(row: Dict[str, Any], latest: str = "9999-12-31") -> str:
    """The filing date, or "" when it is absent, not a calendar date, or after `latest`."""
    filed = _filing_date(row)
    return filed if _is_day(filed) and filed <= latest else ""


# "Class A" and "Series A" both name a SECURITY (Liberty-style trackers file "Series A/C
# Common Stock"): two of them are two holdings. The holding line's key is the SAME token
# Form 4/A supersession groups on (`_insider_common._share_class_token`, "class-a" /
# "series-c"), so a line is one security in both places.
_line_class_token = _share_class_token


def _parse(order: int, row: Any, latest: str = "9999-12-31") -> Optional[_Row]:
    """One feed row as a `_Row`, or None when it carries nothing a holding can be read from.

    `latest` (``YYYY-MM-DD``) is the last date a row may carry: today, plus a day of slack."""
    if not isinstance(row, dict) or not is_equity_line(row.get("securityName")):
        # Options, RSUs, warrants: not shares owned. The Holders rows are already filtered
        # (`prepare_insider_rows`); this keeps a raw feed from ever reading as holdings.
        return None
    reporter = insider_reporter_key(row)
    # The trade date, else the filing date — `insider_row_date`'s order, except that a
    # malformed trade date ("2026-02-30") falls through to the filing date instead of
    # dropping the row. A Form 4 cannot report a trade AFTER its own filing (or after today):
    # such a date is a typo (2062 for 2026), and as the person's "newest" transaction it
    # would make every real filer read as two years stale. The filing date stands in for
    # it; with no usable filing date the row is not a balance at all.
    filed = _filed_day(row, latest)
    traded = row.get("transactionDate")
    traded = traded.strip()[:10] if isinstance(traded, str) else ""
    if _is_day(traded) and (traded > latest or (filed and traded > filed)):
        traded = ""
    day = traded if _is_day(traded) else filed
    if not reporter or not day:
        return None
    code = _text(row.get("transactionType"))
    shares = _shares_transacted(row.get("securitiesTransacted"))
    held = {"D": "direct", "I": "indirect"}.get(_text(row.get("directOrIndirect")).upper())
    security = _text(row.get("securityName"))[:_LABEL_MAX]
    if not code and not shares and held is None and not security:
        # An empty record: Form 4s whose only lines are derivatives, and "no securities owned"
        # Form 3s, arrive as one blank row with 0 shares. Its 0 is not a balance anyone filed.
        return None
    ad = _text(row.get("acquisitionOrDisposition")).upper()
    acquired = True if ad == "A" else False if ad == "D" else None
    after = holding_value(row.get("securitiesOwned"))
    if (acquired and after is not None and shares is not None
            and shares > after * 1.0001 + _TOLERANCE):
        # A holding smaller than the purchase that produced it is a unit error (the holding
        # typed into the shares column, or the reverse) — not a balance to repeat.
        after = None
    if not code and not shares:
        # A holdings line with no transaction ("Common Stock … I … By Trust" restated on a
        # Form 4, a Form 3 or Form 5 holding): the balance did not move on it.
        change: Optional[float] = 0.0
    elif shares is None or acquired is None:
        change = None
    else:
        change = shares if acquired else -shares
    # A separately reported LOT is a no-transaction line on a Form 4 (or 4/A) — listed beside
    # the lines that trade. A Form 3 (or Form 5) holding line states where a position STOOD
    # (AAPL's Borders: Form 3 39,130, his later chain starting from 39,162): it is a state of
    # the traded holding, not a second one.
    lot = not code and not shares and _form_type(row).startswith("4")
    return _Row(
        order=order, reporter=reporter, name=row.get("reportingName"),
        title=row.get("typeOfOwner"), share_class=_line_class_token(row.get("securityName")),
        held=held, security=security, date=day, filed=filed, after=after,
        change=change, shares=shares, price=_positive_price(row.get("price")), code=code,
        acquired=acquired, statement=lot,
    )


def _whole(value: float) -> int:
    """The nearest whole share — the key two balances are compared on. FMP balances are
    whole shares; a fractional (DRIP) chain still agrees with itself after rounding, since a
    balance-before is computed from the very numbers the previous line reported."""
    return int(math.floor(value + 0.5))


@dataclass
class _Tail:
    """The open end of one holding's chain: its latest known balance (or, when a same-day
    group could not be ordered, the balances it may have ended the day on)."""

    balance: Optional[float]
    date: str
    filed: str
    candidates: Tuple[float, ...] = ()
    # Opened by a holdings STATEMENT and never moved by a transaction since.
    statement: bool = False
    # Set when the chain OPENS and never cleared (review F1, 2026-10-07):
    #   lot — opened by a separately reported direct lot (`_Row.statement`). It stays a lot
    #     after it trades: listed beside the person's main holding, never competing with it.
    #     (It used to become an ordinary chain on its first trade — and, as the newest one,
    #     'the traded holding', so the main 5,000 shares vanished.)
    #   from_zero — opened by a line whose balance-before is 0: a position opened then, which
    #     continues no older chain.
    lot: bool = False
    from_zero: bool = False
    opened: str = ""                 # the date the chain opened
    # Lines on its last day that reported exactly this balance and were collapsed into it —
    # identical holdings lines (two trusts restated at 25,000, or one restated twice): 1
    # normally (review F2).
    lines: int = 1

    @property
    def anchored(self) -> bool:
        """Its history is known: it existed before its last day, or opened from 0 that day.
        An unanchored tail opened on its last day from a balance no row explains."""
        return self.opened < self.date or self.from_zero

    def keys(self) -> Tuple[int, ...]:
        if self.balance is not None:
            return (_whole(self.balance),)
        return tuple(_whole(c) for c in self.candidates)

    def move_to(self, row: _Row) -> None:
        self.balance, self.candidates = row.after, ()
        self.date, self.filed = row.date, row.filed
        self.lines = 1
        if not row.statement:
            self.statement = False


def _opened(row: _Row) -> _Tail:
    before = row.before
    return _Tail(
        row.after, row.date, row.filed, statement=row.statement, lot=row.statement,
        from_zero=not row.statement and before is not None and _whole(before) == 0,
        opened=row.date,
    )


class _Day:
    """One day's rows of one line, findable by balance in O(1).

    The first version rescanned every pending row (and every tail) for every row it
    placed: fine on real feeds (a five-page CRWV fetch in ~0.2 s) but cubic on adversarial
    input — 2,500 independent holdings took ~61 s, inside the async Holders build. Rows are
    now indexed by whole-share balance-before (a feed-ordered queue per balance, emptied
    lazily) and balance-after (a live count per balance), so linking a row is a lookup.
    """

    def __init__(self, rows: List[_Row]):
        self.rows = rows                              # feed order
        self.alive = [True] * len(rows)
        self.left = len(rows)
        self.by_before: Dict[int, deque] = {}
        self.after_alive: Dict[int, int] = {}
        for i, row in enumerate(rows):
            before = row.before
            if before is not None:
                self.by_before.setdefault(_whole(before), deque()).append(i)
            key = _whole(row.after)  # type: ignore[arg-type]
            self.after_alive[key] = self.after_alive.get(key, 0) + 1

    def take(self, i: int) -> _Row:
        self.alive[i] = False
        self.left -= 1
        self.after_alive[_whole(self.rows[i].after)] -= 1  # type: ignore[arg-type]
        return self.rows[i]

    def continuing(self, key: int) -> Optional[int]:
        """The first live row (feed order) whose balance-before is `key`."""
        queue = self.by_before.get(key)
        while queue and not self.alive[queue[0]]:
            queue.popleft()
        return queue[0] if queue else None

    def follow(self, key: int) -> Tuple[Optional[_Row], set]:
        """Where a chain starting at balance `key` would end today, WITHOUT taking a row:
        ``(the last row it would take — None if no live row continues it, the rows taken)``."""
        used: set = set()
        last: Optional[_Row] = None
        while True:
            nxt = next((i for i in self.by_before.get(key, ())
                        if self.alive[i] and i not in used), None)
            if nxt is None:
                return last, used
            used.add(nxt)
            last = self.rows[nxt]
            key = _whole(last.after)  # type: ignore[arg-type]

    def is_head(self, i: int) -> bool:
        """Its balance-before is unknown, or no OTHER live row ends on it (the holding's
        earlier history is outside the rows, or it starts from 0)."""
        row = self.rows[i]
        before = row.before
        if before is None:
            return True
        key = _whole(before)
        others = self.after_alive.get(key, 0) - (1 if _whole(row.after) == key else 0)  # type: ignore[arg-type]
        return others <= 0

    def live(self) -> List[int]:
        return [i for i, alive in enumerate(self.alive) if alive]


def _extend(day: _Day, tail: _Tail) -> None:
    """Follow `tail` through every live row that continues it.

    An AMBIGUOUS tail (the day it was last seen could not be ordered) resolves only when
    the rows say which balance it held: when exactly one of its candidates continues today,
    or when every candidate that continues ends the day on the same balance. When several
    continue to DIFFERENT ends — the same exercise-and-sell cycle repeated a month later —
    it stays ambiguous over those ends. It used to take whichever candidate's line the feed
    listed first, so one 10b5-1 month read 60,000 or 50,000 as a definite figure depending
    on the feed's order, which the rows cannot decide."""
    if tail.balance is None:
        paths = []
        for key in tail.keys():
            last, used = day.follow(key)
            if last is not None:
                paths.append((last, used))
        if not paths:
            return
        ends = {_whole(last.after) for last, _ in paths}  # type: ignore[arg-type]
        if len(paths) > 1 and len(ends) > 1:
            taken = set().union(*(used for _, used in paths))
            rows = [day.take(i) for i in sorted(taken)]
            tail.candidates = _cap(sorted({round(last.after, 4) for last, _ in paths}))  # type: ignore[arg-type]
            tail.date = max(r.date for r in rows)
            tail.filed = max(r.filed for r in rows)
            tail.lines = 1
            if not all(r.statement for r in rows):
                tail.statement = False
            return
        # One path — or several that agree: take the first path's rows in order.
        _, used = paths[0]
        key = next(k for k in tail.keys() if day.continuing(k) in used)
        i = day.continuing(key)
        while i is not None:
            row = day.take(i)
            tail.move_to(row)
            i = day.continuing(_whole(row.after))  # type: ignore[arg-type]
        return
    while True:
        i = day.continuing(_whole(tail.balance))
        if i is None:
            return
        tail.move_to(day.take(i))


def _cycle_breaker(pending: List[_Row]) -> Optional[_Row]:
    """When every pending row's balance-before is another's balance-after, the row the day's
    chains most plausibly start from — or None (genuinely ambiguous).

      * a TRANSFER pair — one line disposes of every share it held (after 0) and another
        acquires the same number from nothing (before 0) under the same code, CRWV's
        2026-08-13 gift between two of a director's trusts: two holdings, so the disposing
        line starts a chain with history outside these rows;
      * else a line OPENED from nothing (before 0) — CRWV's 2026-07-01 trust converted Class
        B into 61,532 and 15,380 Class A shares and sold them down to 80 and 0: a position
        opened that day, never the continuation of one that closed at 0 the same day.
    """
    zero = [r for r in pending if r.before is not None and _whole(r.before) == 0]
    receivers = {
        (r.code, _whole(r.shares)) for r in zero
        if r.acquired is True and r.code and r.shares is not None
    }
    for out in pending:
        if (out.acquired is False and out.code and out.after is not None
                and _whole(out.after) == 0 and out.shares is not None
                and (out.code, _whole(out.shares)) in receivers):
            return out
    return zero[0] if zero else None


def _chain(rows: Iterable[_Row]) -> List[_Tail]:
    """Every holding's chain on one line (one person, one share class, direct or indirect),
    walked day by day, and the open tail each one ends on.

    Within a day the rows are linked by balance, not by feed order: a row continues an open
    tail when its balance-before equals that tail's balance (the most recent resolved tail
    first); otherwise a row nothing else on the day ends on starts a new chain. When every
    remaining row's balance-before is another remaining row's balance-after,
    `_cycle_breaker` picks the start a filing most plausibly means; when it cannot (a day
    that nets to zero for a holding with no earlier balance here), the rows cannot say which
    balance ended the day — the tail is AMBIGUOUS and carries them all until a later row's
    balance-before names one."""
    by_date: Dict[str, List[_Row]] = {}
    for row in rows:
        if row.after is not None:
            by_date.setdefault(row.date, []).append(row)
    tails: List[_Tail] = []
    for date_key in sorted(by_date):
        day = _Day(sorted(by_date[date_key], key=lambda r: r.order))
        # 1) Earlier holdings move first: most recent resolved tail, then the ambiguous ones.
        for tail in sorted(sorted(tails, key=lambda t: t.date, reverse=True),
                           key=lambda t: t.balance is None):
            _extend(day, tail)
        # 2) New chains, in feed order, each followed as far as it goes. A pass can leave a
        #    row that a later chain's growth turned into a head, so repeat while it progresses.
        while day.left:
            progressed = False
            for i in day.live():
                if day.alive[i] and day.is_head(i):
                    tail = _opened(day.take(i))
                    tails.append(tail)
                    _extend(day, tail)
                    progressed = True
            if progressed:
                continue
            # 3) Only cycles are left.
            pending = [day.rows[i] for i in day.live()]
            start = _cycle_breaker(pending)
            if start is not None:
                tail = _opened(day.take(next(i for i in day.live() if day.rows[i] is start)))
                tails.append(tail)
                _extend(day, tail)
                continue
            candidates = _cap(sorted({round(r.after, 4) for r in pending}))  # type: ignore[arg-type]
            filed = max(r.filed for r in pending)
            statement = all(r.statement for r in pending)
            if len(candidates) > 1:
                tails.append(_Tail(None, date_key, filed, candidates, statement=statement,
                                   lot=statement, opened=date_key))
            else:
                # Every line left reports the same balance: identical holdings lines, which
                # may be ONE holding restated or several of that size — one tail that says how
                # many lines it stands for (review F2).
                tails.append(_Tail(candidates[0], date_key, filed, statement=statement,
                                   lot=statement, opened=date_key, lines=len(pending)))
            for i in day.live():
                day.take(i)
    return tails


def _cap(values: List[float]) -> Tuple[float, ...]:
    """At most `MAX_CANDIDATES` balances, always keeping the smallest and the largest."""
    if len(values) <= MAX_CANDIDATES:
        return tuple(values)
    half = MAX_CANDIDATES // 2
    return tuple(values[:half] + values[-half:])


def _number(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(float(value), 4)


def _entry(
    security: str, held: str, tail: _Tail, stale_after: str, *, earlier: bool = False,
    lines: int = 1,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "security": security or "Shares",
        "held": held,
        "shares": _number(tail.balance),
        "as_of": tail.date,
        "filed": tail.filed or None,
        "reported_earlier": earlier,
    }
    if tail.balance is None:
        entry["possible_shares"] = [_number(c) for c in tail.candidates]
    if lines > 1:
        # Several lines that day ended on exactly this balance and nothing shows they are
        # separate holdings: one entry — which says it may stand for more than one (F2).
        entry["same_balance_lines"] = lines
    # ON the balance's own day too: a day's lines have no known order (the reason `_chain`
    # exists), so a same-day line that reported no usable balance — or no direct/indirect
    # flag — may be the day's LAST trade. Venturo's 09-30 sale with a null balance left the
    # pre-sale 368,142 unflagged beside that very sale.
    if stale_after and stale_after >= tail.date:
        entry["changed_after"] = stale_after
    return entry


def _merged(group: List[_Tail]) -> _Tail:
    """One day's chains as one tail: ambiguous over their ends when they differ."""
    if len(group) == 1:
        return group[0]
    values = sorted({v for t in group
                     for v in ((t.balance,) if t.balance is not None else t.candidates)})
    day, filed = group[0].date, max(t.filed for t in group)
    return _Tail(None, day, filed, _cap(values)) if len(values) > 1 else _Tail(values[0], day, filed)


def _emptied(tail: _Tail) -> bool:
    return tail.balance is not None and not tail.balance > 0


def _without_older_repeats(tails: List[_Tail]) -> List[_Tail]:
    """`tails` minus any that end on exactly the balance of one from a NEWER date — that same
    holding past a row the feed lacks, or a lot size the filer repeats (OKTA's director
    converted 65,000 Class A shares from 0 on five dates): listing it again adds nothing.
    Same-day equal balances are left to the caller. Order kept; O(n log n)."""
    newer: set = set()
    today: set = set()
    current = None
    dropped: set = set()
    for tail in sorted(tails, key=lambda t: t.date, reverse=True):
        if tail.date != current:
            newer |= today
            today, current = set(), tail.date
        if tail.balance is None:
            continue
        key = _whole(tail.balance)
        if key in newer:
            dropped.add(id(tail))
        else:
            today.add(key)
    return [t for t in tails if id(t) not in dropped]


def _direct_entries(
    security: str, tails: List[_Tail], stale_after: str,
) -> Tuple[List[Dict[str, Any]], int]:
    """The direct line: the holding the person trades from, plus any lot reported on its own.

    * The TRADED holding is the transaction chain that moved last. Chains ending on that
      same day (a same-day chain broken by a missing or unreadable line) cannot be told
      apart — one ambiguous entry.
    * An OLDER chain is the traded holding's own earlier state past a row the feed lacks,
      and is not repeated — unless every chain after it OPENED FROM 0 (`from_zero`): a
      position opened from nothing continues no older chain, so the older one's last figure
      stays, as an earlier figure (review F1: a conversion sold down to 80 erased the 302,526
      held directly the day before). A position opened from 0 and emptied on that same day
      adds nothing beside it; one that ran across days is the running holding, and its 0 is
      the current figure (R5-1). The cap never cuts the chain the walk back ends on (R5-2).
    * A LOT is a chain opened by a separately footnoted 'Common Stock … D' line (an ESPP or
      restricted-stock lot) on a Form 4, and it stays one after it trades (`_Tail.lot`):
      listed beside the traded holding, never competing with it (review F1: one withheld lot
      share made the lot 'the traded holding' and the main 5,000 shares vanished — or, beside
      a restated main line, merged into a fake 'one of 2,000 or 5,000'). An emptied lot adds
      nothing; a holdings line that never traded and restates a shown balance is not a lot.
    * Anything last reported before the line's newest date is `reported_earlier` — the
      traded holding too, when a lot moved after it: the rows cannot say whether an older
      figure is a separate holding or a stale state of one listed. An older figure equal to
      a newer one is not repeated (`_without_older_repeats`, the indirect line's rule).
    """
    newest = max(t.date for t in tails)
    by_day: Dict[str, List[_Tail]] = {}
    for t in tails:
        if not t.lot:
            by_day.setdefault(t.date, []).append(t)
    lots = [t for t in tails if t.lot]
    picked: List[_Tail] = []
    fallback: Optional[_Tail] = None
    anchor: Optional[_Tail] = None
    for n, day in enumerate(sorted(by_day, reverse=True)):
        # A position opened from 0 and emptied, beside another chain that day: its 0 is that
        # position's own, never the day's figure (review R5-3: MGRX's CEO read 'one of 0 or
        # 3,305,000' after gifting an award lot into his main holding).
        group = [t for t in by_day[day] if not (t.from_zero and _emptied(t))] or by_day[day]
        tail = _merged(group)
        fallback = fallback or tail
        from_zero = all(t.from_zero for t in group)
        # Only a position opened AND emptied on its own last day adds nothing beside older
        # figures. A from-zero chain that ran across days is the person's running holding, and
        # its 0 is the reported current figure — always listed (review R5-1: a CAO's sale to 0
        # read as a 2025 figure).
        opened_and_closed = from_zero and all(t.opened == t.date for t in group)
        if not (_emptied(tail) and (n or opened_and_closed)):
            picked.append(tail)
        if not from_zero:
            anchor = tail if picked and picked[-1] is tail else None
            break
    seen = {k for t in picked for k in t.keys()}
    for lot in sorted(lots, key=lambda t: (t.date, t.balance or 0.0), reverse=True):
        keys = set(lot.keys())
        if _emptied(lot) or (lot.statement and keys & seen):
            continue
        seen.update(keys)
        picked.append(lot)
    if not picked:
        # Every holding on the line was emptied: the newest figure is the answer (0 shares).
        picked = [fallback or max(lots, key=lambda t: (t.date, t.filed))]
    picked = _without_older_repeats(picked)
    shown = picked[:1 + MAX_INDIRECT_BALANCES]
    if (anchor is not None and len(picked) > len(shown)
            and any(t is anchor for t in picked) and all(t is not anchor for t in shown)):
        # The walk back's last chain is the running holding it exists to keep: it takes the
        # last place, and the oldest from-zero figure before it is cut and counted instead
        # (review R5-2: six quarterly awards pushed a director's 14,953 out of the cap).
        shown = shown[:-1] + [anchor]
    entries = [_entry(security, "direct", t, stale_after, earlier=t.date < newest) for t in shown]
    return entries, len(picked) - len(shown)


def _merge_equal_balances(live: List[_Tail]) -> List[Tuple[_Tail, int]]:
    """Indirect tails (newest first) → ``(tail, lines it stands for)`` to list.

    * An OLDER tail ending on exactly the balance a newer one ends on is that same holding
      with a missing row between (NVDA's general counsel's trust read 2,687,660 on 08-31 and
      again on 09-21) — listing it twice would read as two trusts. Dropped quietly.
    * On the SAME day, two tails whose histories are known (`anchored`) are two holdings,
      however equal: twin trusts gifted 500,000 shares each and selling 10,000 each (review
      F2 — they used to read as ONE 490,000-share trust). A tail opened that day from a
      balance no row explains is folded into the day's entry for that balance instead — the
      filer who prints the end-of-day balance on every fill line (6,000 then 4,000 sold, both
      lines '490,000') must not read as two trusts — and the entry carries the number of
      lines it stands for, so it is never asserted to be exactly one holding.
    """
    order: List[Any] = []
    groups: Dict[Tuple[str, int], List[_Tail]] = {}
    newer: set = set()
    today: set = set()
    current = None
    for tail in live:
        if tail.date != current:
            newer |= today
            today, current = set(), tail.date
        if tail.balance is None:
            order.append(tail)
            continue
        key = _whole(tail.balance)
        if key in newer:
            continue
        today.add(key)
        group_key = (tail.date, key)
        if group_key not in groups:
            groups[group_key] = []
            order.append(group_key)
        groups[group_key].append(tail)
    picked: List[Tuple[_Tail, int]] = []
    for item in order:
        if isinstance(item, _Tail):
            picked.append((item, item.lines))
            continue
        members = groups[item]
        anchored = [t for t in members if t.anchored]
        loose = [t for t in members if not t.anchored]
        heads = anchored or loose[:1]
        folded = sum(t.lines for t in (loose if anchored else loose[1:]))
        for n, tail in enumerate(heads):
            picked.append((tail, tail.lines + (folded if n == 0 else 0)))
    return picked


def _line_entries(
    rows: List[_Row], held: str, unplaced_dates: List[str],
) -> Tuple[List[Dict[str, Any]], int]:
    """The balance entries of one line, plus how many indirect balances were left out."""
    labelled = [r for r in rows if r.security]
    security = max(labelled, key=lambda r: (r.date, r.filed, -r.order)).security if labelled else ""
    tails = _chain(rows)
    # A later row that may have moved this line's balance without reporting a usable one:
    # this line's own rows with an unknown balance, and same-class rows with no ownership form.
    unknown = [r.date for r in rows if r.after is None] + unplaced_dates
    stale_after = max(unknown) if unknown else ""
    if not tails:
        return [], 0
    if held == "direct":
        return _direct_entries(security, tails, stale_after)
    # Indirect: every holding seen, newest first. An emptied holding (a reported 0) adds
    # nothing beside the others; it is kept only when it is all there is. A balance last
    # reported BEFORE the line's newest indirect transaction is `reported_earlier`: it may be a
    # separate holding that has not traded since, or an older state of a listed one whose
    # chain broke on a row the feed is missing — the two cannot be told apart, so it is never
    # presented as current beside the others, and nothing is summed.
    newest = max(t.date for t in tails)
    live = [t for t in tails if t.balance is None or t.balance > 0]
    if not live:
        live = [max(tails, key=lambda t: (t.date, t.filed))]
    live.sort(key=lambda t: (t.date, t.balance or 0.0), reverse=True)
    picked = _merge_equal_balances(live)
    shown = picked[:MAX_INDIRECT_BALANCES]
    return (
        [_entry(security, held, t, stale_after, earlier=t.date < newest, lines=lines)
         for t, lines in shown],
        len(picked) - len(shown),
    )


def _trades(rows: List[_Row]) -> List[Dict[str, Any]]:
    """The person's newest day of transactions, one entry per (code, direction, share class).
    Two classes never merge: 2 Class A and 200 Class B are not "202 shares" at one average."""
    groups: Dict[Tuple[str, Optional[bool], str], List[_Row]] = {}
    for row in rows:
        if row.code or row.shares:
            groups.setdefault((row.code, row.acquired, row.share_class), []).append(row)
    out: List[Dict[str, Any]] = []
    for (code, acquired, _share_class), members in groups.items():
        counted = [r.shares for r in members if r.shares is not None]
        priced = [(r.shares, r.price) for r in members if r.shares and r.price]
        weight = sum(s for s, _ in priced)
        out.append({
            "transaction_type": code,
            "acquired": acquired,
            "shares": _number(sum(counted)) if counted else None,
            "average_price": round(sum(s * p for s, p in priced) / weight, 4) if weight else None,
        })
    out.sort(key=lambda t: -(t["shares"] or 0.0))
    return out[:MAX_TRADES]


def _price_to_close(
    rows: List[_Row], entry: Dict[str, Any], close_on: Optional[Callable[[str], Optional[float]]],
    symbol: object,
) -> Optional[float]:
    """The market price in the filing `entry` comes from, over that day's split-adjusted close:
    about 1 in today's shares, about 10 in those from before a 10-for-1 split. One Form 4 counts
    one kind of share, so any of its lines filed at a market price will do. None without one."""
    close = close_on(entry["as_of"]) if close_on is not None else None
    if close is None or not close > 0:
        return None
    for row in rows:
        if (row.price and row.date == entry["as_of"] and row.filed == (entry["filed"] or "")
                and transaction_family(row.code) in _MARKET_PRICED):
            return row.price / share_class_multiple(symbol, row.security) / close
    return None


def _person(
    rows: List[_Row], close_on: Optional[Callable[[str], Optional[float]]] = None,
    symbol: object = "",
) -> Dict[str, Any]:
    newest_first = sorted(rows, key=lambda r: (r.date, r.filed, -r.order), reverse=True)
    latest_date = newest_first[0].date
    on_latest = [r for r in rows if r.date == latest_date]
    filed = max((r.filed for r in on_latest if r.filed), default="")
    # The newest row that names the person / their role; never an invented "Officer".
    name = next((r.name for r in newest_first if isinstance(r.name, str) and r.name.strip()), None)
    title = next((r.title for r in newest_first if isinstance(r.title, str) and r.title.strip()), None)
    role = clean_role_title(title).rstrip(":").strip() if title else "Insider"

    holdings: List[Dict[str, Any]] = []
    hidden = 0
    unplaced_by_class: Dict[str, List[str]] = {}
    for row in rows:
        if row.held is None:
            unplaced_by_class.setdefault(row.share_class, []).append(row.date)
    lines: Dict[Tuple[str, str], List[_Row]] = {}
    for row in rows:
        if row.held is not None:
            lines.setdefault((row.share_class, row.held), []).append(row)
    for (share_class, held) in sorted(lines, key=lambda k: (k[1] != "direct", k[0])):
        entries, omitted = _line_entries(
            lines[(share_class, held)], held, unplaced_by_class.get(share_class, []),
        )
        holdings.extend(entries)
        hidden += omitted
    for entry in holdings:
        entry["price_to_close"] = _price_to_close(rows, entry, close_on, symbol)
    return {
        "name": _display_name(name),
        "role": role or "Insider",
        # The filing's own role string ("director, officer: VP Sales"), kept for the one roster
        # (`roster_from_holdings`): Key Management ranks officers by FMP's "officer:" tag,
        # which `role` has cleaned away.
        "type_of_owner": title.strip()[:_ROLE_RAW_MAX] if title else None,
        "latest_transaction_date": latest_date,
        "latest_filing_date": filed or None,
        "latest_trades": _trades(on_latest),
        "holdings": holdings,
        # Left out by a line's cap — indirect holdings, and direct lots or earlier direct
        # figures (the direct line can list several since F1). It was named for indirect
        # holdings only, and the chat would have called a hidden direct lot "indirect".
        "holdings_not_shown": hidden,
    }


def _days_between(older: str, newer: str) -> int:
    return (date.fromisoformat(newer) - date.fromisoformat(older)).days


def insider_holdings_from_rows(
    rows: Any, *, max_people: int = MAX_PEOPLE, today: Optional[date] = None,
    close_on: Optional[Callable[[str], Optional[float]]] = None, symbol: object = "",
) -> Dict[str, Any]:
    """Per insider, the shares held right after their latest reported transaction on each
    holding line (direct; and each indirect holding separately), dated by that transaction.

    Returns ``{"covers_filings_since", "insiders", "insiders_not_shown",
    "insiders_not_shown_names", "inactive_not_shown", "inactive_not_shown_names",
    "rows_skipped"}``: people ordered most recent transaction first (at most ``max_people``;
    the rest NAMED, so a question about one of them is answered "not loaded", never "no
    filing"), and ``covers_filings_since`` the oldest filing date among the rows — a holding
    with no reported transaction since then is not visible here. A person whose newest
    FILING (on any of their rows; the trade date where a row has none) is more than
    `INACTIVE_AFTER_DAYS` older than the newest anyone filed is left out and named
    (`inactive_not_shown_names`): a light filer's page reaches back years (AAPL's reaches a
    director who left in 2019), and an officer or director files at least yearly. It used to
    read the TRADE date while the chat says "last filing": a Form 4 filed three weeks ago for
    a 2016 trade (filed late, or 2016 typed for 2026) hid a current director as "most likely
    no longer an insider" (review F5). `today` (UTC by default) bounds every date a row may
    carry. `close_on` (`close_lookup` over split-adjusted closes) gives every balance its
    `price_to_close`, which `in_todays_shares` needs for a Form 4 filed after a split. Never
    raises on malformed rows (they are skipped and counted)."""
    today = today or datetime.now(timezone.utc).date()
    latest = (today + timedelta(days=1)).isoformat()
    source = rows if isinstance(rows, list) else []
    parsed: List[_Row] = []
    skipped = 0
    for order, raw in enumerate(source):
        row = _parse(order, raw, latest)
        if row is None:
            skipped += 1
        else:
            parsed.append(row)
    filed_dates = [d for d in (_filed_day(r, latest) for r in source if isinstance(r, dict)) if d]
    by_person: Dict[str, List[_Row]] = {}
    for row in parsed:
        by_person.setdefault(row.reporter, []).append(row)
    filers = [(_person(members, close_on, symbol), max(r.filed or r.date for r in members))
              for members in by_person.values()]
    filers.sort(key=lambda pf: (pf[0]["latest_transaction_date"],
                                pf[0]["latest_filing_date"] or "", pf[0]["name"]), reverse=True)
    people: List[Dict[str, Any]] = []
    inactive: List[Dict[str, Any]] = []
    if filers:
        newest = max(last for _, last in filers)
        for person, last in filers:
            stale = _days_between(last, newest) > INACTIVE_AFTER_DAYS
            (inactive if stale else people).append(person)
    return {
        "covers_filings_since": min(filed_dates) if filed_dates else None,
        "insiders": people[:max_people],
        "insiders_not_shown": max(0, len(people) - max_people),
        "insiders_not_shown_names": [p["name"] for p in people[max_people:]][:MAX_NAMED],
        "inactive_not_shown": len(inactive),
        "inactive_not_shown_names": [p["name"] for p in inactive][:MAX_NAMED],
        "rows_skipped": skipped,
    }


# ── One roster for every surface (2026-10-08) ──────────────────────────────────────────
#
# The Holders tab's "Top 10 Insiders" sheet and the report's Key Management used to take the
# FIRST raw Form 4 row per person (`FMPClient.get_insider_roster`): for CRWV's Brian Venturo
# that row was an RSU line (984,380 units) while Ask Cay AI said 302,526 Class A shares held
# directly — three surfaces, three numbers. `roster_from_holdings` turns the chained balances
# above (the same `insider_holdings` the chat tool reads) into the roster both builders read.

#: What every roster row's number is — said once, so no surface reads it as a total.
ROSTER_BASIS = "shares held directly right after the person's latest reported Form 4 transaction"
#: The same for somebody who holds two share classes (`every_class`).
ROSTER_BASIS_EVERY_CLASS = (
    "shares of every class, held directly or not, after the person's latest reported Form 4 "
    "transactions")


def _field(obj: Any, key: str) -> Any:
    """`key` from a dict (`insider_holdings_from_rows`) or a model (`InsiderHoldingsSchema`)."""
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _traded_direct(holdings: Any, symbol: object = "") -> Optional[Any]:
    """The person's traded DIRECT holding: the first entry of each direct line (the holding
    the person trades from — lots and earlier figures follow it, `_direct_entries`), and of
    those the newest; on the same day the larger (two share classes held side by side are
    never added together)."""
    firsts: Dict[str, Any] = {}
    for entry in holdings if isinstance(holdings, (list, tuple)) else []:
        if _field(entry, "held") != "direct":
            continue
        security = str(_field(entry, "security") or "")
        firsts.setdefault(security, entry)
    if not firsts:
        return None

    def rank(entry: Any) -> Tuple[str, float]:
        as_of = _field(entry, "as_of")
        shares = holding_value(_field(entry, "shares"))
        if shares is not None and classes_differ:
            # Worth, not recency or raw count: 5,000 Class A outweigh 2,000,000 Class B.
            return ("", shares * share_class_multiple(symbol, _field(entry, "security")))
        return (as_of if isinstance(as_of, str) else "", shares if shares is not None else -1.0)

    classes_differ = len({
        share_class_multiple(symbol, _field(entry, "security")) for entry in firsts.values()
    }) > 1
    return max(firsts.values(), key=rank)


def _possibly_stale(entry: Any) -> bool:
    """True when a later transaction on the line reported no usable balance
    (`changed_after` on or after the entry's own date): the figure is the balance BEFORE that
    trade, so it is not the person's holding after their latest Form 4 — a 50,000 pre-sale
    balance beside a 40,000-share sale that printed no balance read as "holds 50,000"."""
    after = _field(entry, "changed_after")
    if not isinstance(after, str) or not after.strip():
        return False
    as_of = _field(entry, "as_of")
    return not isinstance(as_of, str) or not as_of or after.strip()[:10] >= as_of[:10]


# "Class B Common Units" are a partnership's, held beside as many Class B shares of the company.
_UNITS_RE, _STOCK_RE = re.compile(r"\bunits?\b", re.I), re.compile(r"\b(?:stock|shares?)\b", re.I)


def every_class(holdings: Any, symbol: object = "") -> List[Any]:
    """The balances that make up what somebody with two share classes owns today: the one they are
    listed with (`_traded_direct`), then every other current one, direct or not. [] for everybody
    with one class, who stays listed as before.

    Owner, 2027-01-01: "Count all classes". SES AI's CEO stood at 1.55% of the company on the
    Class A shares alone, beside eight times as many Class B.

    Only lines that name their class, or one holding could count twice: "Common Stock" beside "Class
    A Common Stock" is the same shares after a renaming (Snowflake), "Common Units" the other half
    of as many Class B shares (X-energy). A "Series" can be another business of the same filer
    (Liberty Media's tracking stocks). Classes that are not worth the same (Berkshire, Biglari, Erie)
    are not added. Nor is a balance that is 0, ambiguous, an earlier figure, or older than a trade
    that may have changed it."""
    def current(entry: Any) -> bool:
        label = str(_field(entry, "security") or "")
        return (
            _share_class_token(label).startswith("class-")
            and (_STOCK_RE.search(label) is not None or _UNITS_RE.search(label) is None)
            and (holding_value(_field(entry, "shares")) or 0.0) > 0
            and not _possibly_stale(entry))

    listed = _traded_direct(holdings, symbol)
    if listed is None or not current(listed):
        return []
    lines = [listed, *(e for e in holdings
                       if e is not listed and current(e) and not _field(e, "reported_earlier"))]
    labels = [_field(e, "security") for e in lines]
    two_classes = len({_share_class_token(label) for label in labels}) > 1
    same_worth = len({share_class_multiple(symbol, label) for label in labels}) == 1
    return lines if two_classes and same_worth else []


def classes_together(
    lines: Any, splits: Any, company_shares: Optional[float],
) -> Optional[float]:
    """The balances of `every_class` in one figure, each counted in today's shares by its own date
    first. None when there is nothing to add, when the company's own count is not known, and when
    the sum is above it: then one of the two counts something else, and the person stays listed
    with the one class.

    The same balance direct and indirect is one holding. Stock put into the person's own trust is
    no reportable trade, so the direct line can keep its last figure for good."""
    if not lines or not company_shares:
        return None
    total = 0.0
    held: Dict[Tuple[str, int], Any] = {}
    for line in lines:
        shares = _count_today(line, _field(line, "shares"), splits)
        key = (_share_class_token(_field(line, "security")), round(shares))
        if held.setdefault(key, _field(line, "held")) == _field(line, "held"):
            total += shares
    return total if total <= company_shares else None


#: The part of every class's shares a company's count must hold for it to be the count of them all.
#: Measured on the newest cover pages of 75 companies (2027-01-01): .955 and up where it is, or where
#: the second class is that small; .94 (Planet Labs) down to .51 (Kinetik) where it is not.
_EVERY_CLASS_COUNTED = 0.95


def every_class_counted(cover: Any, company_shares: float, splits: Any) -> bool:
    """Does the company's count, which a percentage is a share of, hold every class on its newest
    cover page (`CompanySharesService.newest_cover`)? Only then are somebody's classes added. FMP's
    can be of the listed class alone: of Kinetik it counts 83.5M shares out of 162.4M, and a founder's
    Class B over that reads as twice what it is. A page with one class says that the other one is
    gone (Vertiv's Class B, last filed in 2018)."""
    if cover is None or len(cover.classes) < 2:         # a page that cannot be read has none
        return False
    return company_shares >= _EVERY_CLASS_COUNTED * sum(
        restated_share_count(c.shares, cover.as_of, splits) for c in cover.classes)


def roster_from_holdings(
    holdings: Any, *, include_unknown: bool = False, symbol: object = "",
) -> List[Dict[str, Any]]:
    """One roster row per listed insider, from `insider_holdings_from_rows` output (a dict) or
    an `InsiderHoldingsSchema`: ``{owner, display_name, title, typeOfOwner, role,
    numberOfShares, as_of, security, basis}``, in the holdings' order (most recent filer
    first). ``title`` / ``typeOfOwner`` are the filing's raw role string (as the old roster
    carried them — Key Management ranks officers by its "officer:" tag), ``role`` the cleaned
    one; a holdings row stored before the raw string was kept falls back to ``role``.

    ``numberOfShares`` is the person's traded DIRECT holding after their latest Form 4
    (`_traded_direct`) — never an option or RSU line (those are not holdings), never an
    indirect holding. Somebody who holds two share classes has the balances of both under
    ``classes`` (`every_class`), which `in_todays_shares` adds up; nothing else is ever
    summed. Three kinds of person have NO such figure:
    one whose direct balance the filings leave ambiguous (the day's lines do not show which
    came last — `possible_shares`), one whose direct balance a later transaction reporting no
    usable balance may have changed (`changed_after`, `_possibly_stale`), and one with no
    direct holding at all (held only through a trust, family member or entity). They are left
    out of a RANKED list (the Top 10 sheet ranks direct holdings), or, with
    ``include_unknown`` (Key Management, which lists officers by ROLE — an indirect-only CEO
    must not vanish while junior officers stay), kept with ``numberOfShares`` None — unknown,
    shown "—", never 0. ``owner`` and ``display_name`` are the
    holdings' display name ("Brian M. Venturo"): `normalize_insider_name` is NOT idempotent
    on it, so readers take ``display_name`` as it is. Pure; never raises; [] for None or a
    malformed input.
    """
    people = _field(holdings, "insiders") if holdings is not None else None
    out: List[Dict[str, Any]] = []
    for person in people if isinstance(people, (list, tuple)) else []:
        try:
            name = _field(person, "name")
            if not isinstance(name, str) or not name.strip():
                continue
            entry = _traded_direct(_field(person, "holdings"), symbol)
            if entry is None and not include_unknown:
                continue
            shares = None
            if entry is not None and not _possibly_stale(entry):
                shares = holding_value(_field(entry, "shares"))
            if shares is None and not include_unknown:
                continue
            role = _field(person, "role")
            role = role.strip() if isinstance(role, str) and role.strip() else "Insider"
            raw_role = _field(person, "type_of_owner")
            raw_role = raw_role.strip() if isinstance(raw_role, str) and raw_role.strip() else role
            as_of = _field(entry, "as_of") if entry is not None else None
            classes = every_class(_field(person, "holdings"), symbol)
            out.append({
                "owner": name.strip(),
                "display_name": name.strip(),
                # The old roster's shape: `title` / `typeOfOwner` are the filing's raw role
                # string (the builders clean it themselves); `role` is the cleaned one.
                "title": raw_role,
                "typeOfOwner": raw_role,
                "role": role,
                "numberOfShares": shares,
                "as_of": as_of if isinstance(as_of, str) and as_of else None,
                "filed": _field(entry, "filed") if entry is not None else None,
                "price_to_close": _field(entry, "price_to_close") if entry is not None else None,
                "security": (str(_field(entry, "security") or "Shares") if entry is not None
                             else None),
                "basis": ROSTER_BASIS,
                **({"classes": classes} if classes else {}),
            })
        except Exception as e:  # noqa: BLE001 — one malformed person never costs the roster
            logger.warning("[insider-roster] skipped a malformed holdings entry: %s: %s",
                           type(e).__name__, e)
            continue
    return out


def _count_today(balance: Any, shares: Any, splits: Any) -> float:
    return restated_share_count(
        shares, _field(balance, "as_of"), splits,
        price=_field(balance, "price_to_close"), close=1.0, filed=_field(balance, "filed"))


def in_todays_shares(
    roster: List[Dict[str, Any]], splits: Any, company_shares: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """The roster with every balance in TODAY's shares. A balance counts the shares of the day it
    was reported for (`as_of`), so somebody who last filed before a 10-for-1 split stood with a
    tenth of the holding, its value and its percent; one filed after the split may count the new
    ones already (`price_to_close`). Rows with no count or no date, and a company with no known
    split, are left as they are.

    With the company's own count (`company_shares`, where it is `every_class_counted`), somebody
    who holds two share classes reads both together (`classes_together`); ``one_class`` keeps the
    class they are listed with."""
    if splits:
        roster = [
            {**row, "numberOfShares": _count_today(row, row.get("numberOfShares"), splits)}
            if row.get("numberOfShares") is not None else row
            for row in roster
        ]
    if not company_shares:
        return roster
    out = []
    for row in roster:
        total = classes_together(row.get("classes"), splits, company_shares)
        out.append(row if total is None else {
            **row, "numberOfShares": total, "one_class": row["numberOfShares"],
            "basis": ROSTER_BASIS_EVERY_CLASS})
    return out


def roster_name_key(name: Any) -> str:
    """A name compared across shapes: lower-cased tokens, one-letter ones (initials) dropped,
    sorted — "Brian M. Venturo", "VENTURO BRIAN M" and "Venturo, Brian" are one key."""
    if not isinstance(name, str):
        return ""
    tokens = [t for t in re.split(r"[^a-z0-9]+", name.lower()) if len(t) > 1]
    return " ".join(sorted(tokens))


def unlisted_filers(
    rows: Any, listed_names: Iterable[Any], *, since: str,
) -> List[Dict[str, Any]]:
    """Roster rows, ``numberOfShares`` None, for people who filed a Form 4 dated on or after
    `since` (``YYYY-MM-DD``) in `rows` — this issuer's rows on ANY security line, options and
    RSUs included — but are not among `listed_names` (`roster_name_key`). Key Management lists
    officers by role: a CEO whose only lines in the window are option grants or RSU vestings
    (`_parse` drops those lines, so the holdings never name them), or who is past the
    holdings' people cap, is listed with an unknown count ("—") instead of vanishing. Each
    person's role and name come from their newest row. Newest filer first; pure; never raises
    (a malformed row is skipped)."""
    listed = {k for k in (roster_name_key(n) for n in listed_names or []) if k}
    newest: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    for raw in rows if isinstance(rows, list) else []:
        try:
            if not isinstance(raw, dict):
                continue
            day = _text(raw.get("transactionDate"))[:10]
            if not _is_day(day):
                day = _filed_day(raw)
            reporter = insider_reporter_key(raw)
            if not reporter or not day or day < since:
                continue
            prev = newest.get(reporter)
            if prev is None or day > prev[0]:
                newest[reporter] = (day, raw)
        except Exception as e:  # noqa: BLE001 — one malformed row never costs the list
            logger.warning("[insider-roster] skipped a malformed filer row: %s: %s",
                           type(e).__name__, e)
    out: List[Dict[str, Any]] = []
    seen = set(listed)
    for day, raw in sorted(newest.values(), key=lambda dr: dr[0], reverse=True):
        name = _display_name(raw.get("reportingName"))
        key = roster_name_key(name)
        if not key or key in seen or name.strip().lower() == "insider":
            continue
        seen.add(key)
        title = raw.get("typeOfOwner")
        title = title.strip()[:_ROLE_RAW_MAX] if isinstance(title, str) and title.strip() else None
        role = clean_role_title(title).rstrip(":").strip() if title else "Insider"
        out.append({
            "owner": name.strip(),
            "display_name": name.strip(),
            "title": title or role or "Insider",
            "typeOfOwner": title or role or "Insider",
            "role": role or "Insider",
            "numberOfShares": None,
            "as_of": None,
            "security": None,
            "basis": ROSTER_BASIS,
        })
    return out


# ── Who has left (2026-12-28) ──────────────────────────────────────────────────────────
#
# Nobody files "I have left", so the roster kept everyone who had filed within two years: Intel
# showed Patrick Gelsinger as CEO beside Lip-Bu Tan, Teradyne two finance chiefs. Two things tell:
# somebody else now files under a title only one person can hold, or a regular filer has gone
# silent while the others kept filing. The limits were chosen on the filings of 101 companies,
# replayed month by month over ten years.

#: Late forms: a CEO, CFO or COO who still filed after the successor had begun is off the list
#: once the successor's newest filing is more than this many days younger. Only these three
#: seats: many officers file once a year.
SEAT_SILENT_DAYS = 180
#: A regular filer more than this many days behind the company's newest filing has left ...
FILER_SILENT_DAYS = 400
#: ... if at least this many others filed within the last year. Where few people file (Berkshire
#: Hathaway, Tesla), a silent year says nothing.
MIN_ACTIVE_FILERS = 8

_TOP_SEATS = {
    "CEO": re.compile(r"\bceo\b|\bchief executive\b"),
    "CFO": re.compile(r"\bcfo\b|\b(?:chief|principal)(?: \w+)? financial\b"),
    "COO": re.compile(r"\bcoo\b|\bchief(?: \w+)? operating\b"),
}
# The words of a company-wide title. Any other word names a part of the company ("SVP, CFO
# Europe", "CEO Amazon Web Services"), whose head never replaces the head of the whole.
_COMPANY_TITLE_WORDS = frozenset(
    "ceo cfo coo cto cio cao clo cpo cco cob chief executive financial operating operations "
    "accounting administrative technology information legal product strategy architect principal "
    "officer off offcr ofcr ofc president pres chairman chairwoman chairperson chair board bod "
    "vice executive exec senior sr evp svp sevp vp corporate corp treasurer secretary secy asst "
    "assistant controller finance director directors member founder interim acting of the "
    "company".split()
)
# With one of these a title is shared, one of several alike, or not held today.
_NO_SEAT_WORDS = frozenset(
    "co group division divisional segment sector unit region regional area deputy former retired "
    "past previous emeritus outgoing incoming elect ex until".split()
)
_BELOW_CHIEF_RE = re.compile(
    r"\b(?:vice|assistant|asst|associate) (?:ceo|cfo|coo|chief|principal)\b")
_CHIEF_RE = re.compile(r"\bchief\b|\bc[a-z]{1,2}o\b")
_PRESIDENT_RE = re.compile(r"(?<!vice )\bpres(?:ident)?\b")
_TEN_PERCENT_OWNER_RE = re.compile(r"\b10(?: percent|\s*%) owner", re.I)


@dataclass
class _Filer:
    """One reporting person: their name as displayed, and per filing day the role strings."""
    name: str
    roles: Dict[str, Set[str]]

    @property
    def last(self) -> str:
        return max(self.roles)


def _seats(role: Any) -> FrozenSet[str]:
    """What a filing's role string says that only ONE person can be: "CEO", "CFO", "COO", else
    the cleaned title itself when it names a chief ("evp chief legal officer") or one particular
    president ("president semiconductor test"). Empty for a title several people can hold."""
    text = re.sub(r"[.'\u2019]", "", officer_title(role).lower())
    text = re.sub(r"\bco\W*founder", "founder", text)
    words = [w for w in re.findall(r"[a-z0-9]+", text) if w != "and"]
    text = " ".join(words)
    if not words or _NO_SEAT_WORDS & set(words) or _BELOW_CHIEF_RE.search(text):
        return frozenset()
    if set(words) <= _COMPANY_TITLE_WORDS:
        top = frozenset(seat for seat, pattern in _TOP_SEATS.items() if pattern.search(text))
        if top:
            return top
    elif _PRESIDENT_RE.search(text):
        return frozenset({text})
    return frozenset({text}) if _CHIEF_RE.search(text) else frozenset()


def _held_since(filer: _Filer, seat: str) -> str:
    """The first filing day of the person's unbroken run under `seat` up to their newest filing.
    The run, not the first ever: an interim CFO who went back to her old job and is now the CFO
    holds the seat only since then."""
    since = filer.last
    for day in sorted(filer.roles, reverse=True):
        if not any(seat in _seats(role) for role in filer.roles[day]):
            break
        since = day
    return since


def _successor(
    seat: str, mine: Set[str], last: str, holders: Dict[str, str], filers: Dict[str, _Filer],
) -> Optional[str]:
    """Who holds `seat` now ({reporter: since when} in `holders`) instead of the person behind
    the reporters `mine`, whose newest filing is `last`; None when nobody took it over."""
    others = {who: since for who, since in holders.items() if who not in mine}
    found = [who for who, since in others.items() if since > last]
    began = min((holders[who] for who in mine if who in holders), default="")
    if not found and began and seat in _TOP_SEATS:
        # Late forms after a handover. Two who kept filing side by side for longer share the title.
        found = [who for who, since in others.items()
                 if began < since and _days_between(since, last) <= SEAT_SILENT_DAYS
                 and _days_between(last, filers[who].last) > SEAT_SILENT_DAYS]
    return max(found, key=lambda who: filers[who].last) if found else None


def _name_tokens(name: Any) -> FrozenSet[str]:
    """A name without accents, apostrophes and initials, so that the company profile's "Stéphane
    Bancel" is the filings' "Bancel Stephane"."""
    if not isinstance(name, str):
        return frozenset()
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return frozenset(t for t in re.split(r"[^a-z0-9]+", plain.replace("'", "")) if len(t) > 1)


def former_insiders(
    roster: Any, rows: Any, *, ceo_name: Any = None, today: Optional[date] = None,
) -> Dict[str, str]:
    """The people on `roster` who no longer hold the post their last filing names, as
    ``{roster_name_key: why}``. `rows` are this issuer's filings on ANY security line: an option
    grant shows that a person is still there.

      * Somebody else holds every seat of the person's title (`_seats`): they began filing under
        it after this person's last filing (or see `SEAT_SILENT_DAYS`).
      * Or the person filed in at least two quarters of their last year on file and has been
        silent since (`FILER_SILENT_DAYS`, `MIN_ACTIVE_FILERS`).

    Never the CEO the company profile names (`ceo_name`; when nobody listed has that name, the
    newest filer under the CEO title), never a 10 percent owner, never everybody. Rows naming
    several issuers say nothing about this one. Pure; malformed rows are skipped."""
    latest = ((today or datetime.now(timezone.utc).date()) + timedelta(days=1)).isoformat()
    filers: Dict[str, _Filer] = {}
    by_name: Dict[str, Set[str]] = {}
    issuers: Set[str] = set()
    for raw in rows if isinstance(rows, list) else []:
        if not isinstance(raw, dict):
            continue
        who, day = insider_reporter_key(raw), _filed_day(raw, latest)
        if not who or not day:
            continue
        issuer = _normalize_cik(raw.get("companyCik"))
        if issuer:
            issuers.add(issuer)
        name = _display_name(raw.get("reportingName"))
        by_name.setdefault(roster_name_key(name), set()).add(who)
        filer = filers.setdefault(who, _Filer(name, {}))
        filer.roles.setdefault(day, set()).add(_text(raw.get("typeOfOwner")))
    people: Dict[str, Any] = {}
    for row in roster if isinstance(roster, list) else []:
        key = roster_name_key(_field(row, "display_name"))
        if key:
            people.setdefault(key, row)
    if not filers or not people or len(issuers) > 1:
        return {}

    newest = max(filer.last for filer in filers.values())
    holders: Dict[str, Dict[str, str]] = {}        # seat -> {reporter: since when}
    for who, filer in filers.items():
        for seat in {seat for role in filer.roles[filer.last] for seat in _seats(role)}:
            holders.setdefault(seat, {})[who] = _held_since(filer, seat)

    ceo = _name_tokens(ceo_name)
    names = {key: _name_tokens(_field(row, "display_name")) for key, row in people.items()}
    sitting = {key for key, own in names.items() if ceo and own and (ceo <= own or own <= ceo)}
    if not sitting and holders.get("CEO"):
        top = max(holders["CEO"], key=lambda who: filers[who].last)
        sitting = {key for key in people if top in by_name.get(key, ())}

    gone: Dict[str, str] = {}
    for key, row in people.items():
        mine = by_name.get(key)
        if not mine or key in sitting:
            continue
        title = _text(_field(row, "title"))
        last = max(filers[who].last for who in mine)
        if any(_TEN_PERCENT_OWNER_RE.search(role) for role in
               [title, *(r for who in mine for r in filers[who].roles.get(last, ()))]):
            continue
        after = {seat: _successor(seat, mine, last, holders.get(seat, {}), filers)
                 for seat in sorted(_seats(title))}
        if after and all(after.values()):
            gone[key] = "last filed %s; %s" % (last, ", ".join(
                "%s since %s: %s" % (seat, holders[seat][who], filers[who].name)
                for seat, who in after.items()))
            continue
        silent = _days_between(last, newest)
        others = sum(1 for who, filer in filers.items()
                     if who not in mine and _days_between(filer.last, newest) <= 365)
        quarters = {(day[:4], (int(day[5:7]) - 1) // 3) for who in mine
                    for day in filers[who].roles if _days_between(day, last) <= 365}
        if silent > FILER_SILENT_DAYS and others >= MIN_ACTIVE_FILERS and len(quarters) >= 2:
            gone[key] = "last filed %s, %d days before the company's newest filing" % (last, silent)
    return gone if len(gone) < len(people) else {}


def without_former_insiders(
    roster: List[Dict[str, Any]], rows: Any, issuer_cik: Any, *,
    ceo_name: Any = None, symbol: object = "", today: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """`roster` without the people `former_insiders` names, each logged with the reason. `rows`
    is the raw insider feed; it is cut to this issuer here. Never raises: when the check itself
    fails, everybody stays listed."""
    try:
        own, _ = filter_issuer_rows(rows, issuer_cik)
        gone = former_insiders(roster, own, ceo_name=ceo_name, today=today)
        if not gone:
            return roster
        kept, left = [], []
        for row in roster:
            why = gone.get(roster_name_key(_field(row, "display_name")))
            if why is None:
                kept.append(row)
            else:
                left.append(f"{_field(row, 'display_name')} ({why})")
    except Exception:  # noqa: BLE001 — a defect here must never cost the list its people
        logger.exception("[insider-roster] %s: could not tell who has left", symbol)
        return roster
    logger.info("[insider-roster] %s: %d of %d people no longer hold the post on file and are "
                "not listed: %s", symbol, len(left), len(roster), "; ".join(left))
    return kept
