"""One politician's disclosures → holdings + trade groups, and the plan that stores them.

Both whale writers — the nightly/6-hourly sweep (`scripts/hydrate_whales.py`) and the live
profile build (`whale_service.py`) — call this. They used to carry their own copies of the
walk and had drifted: the sweep never closed a position on "Sale (Full)" (Tuberville's top
holding was PayPal, fully sold in 2024), labelled partial sales "Closed", and each kept only
the SMALLEST of several same-day lots. Everything that decides a number lives here once.

``build_congress_book``  raw feed rows → :class:`CongressBook` (pure)
``pin_to_stored_dates``  keep the dates a filing is already stored under (pure)
``plan_congress_sync``   stored rows vs the book → what to write and delete (pure)
``apply_congress_sync``  run the plan against Supabase (sync; call it off the event loop)

What the numbers are: STOCK Act filings give dollar RANGES and no starting balance. The
book is a directional estimate from bucket midpoints, starting empty, with no price moves;
the ranges are what the UI shows.
"""

import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from app.services._whale_common import (
    CONGRESS_MAX_GROUPS,
    congress_bucket_string,
    dedupe_congress_trades,
    format_amount_range,
    generate_trade_summary,
    is_neutral_congress_type,
    parse_congress_amount_bounds,
    parse_congress_amount_dollars,
    resolve_congress_action,
    sum_amount_bounds,
)
from app.services._whale_row_rules import SAME_INGESTION_SECONDS, iso_day, stamp_of

logger = logging.getLogger(__name__)

#: Holdings shown (and stored); the rest of the book still counts in the totals.
MAX_HOLDINGS = 30
#: A disclosure older than this is never announced, whenever it reaches us.
ALERT_MAX_AGE_DAYS = 14
#: Share of a later filing that must EXACTLY repeat an earlier one before its other rows may
#: be paired a day apart, or be read as corrections of the original.
_REPEAT_FILING_SHARE = 0.5
_REPEAT_FILING_MIN = 3
#: Share of the trades two copies of one filing must have in common, counted both ways.
_SAME_FILING_SHARE = 0.5
#: Groups written before 2026-12-19 kept their 50 largest trades.
_OLD_STORED_CAP = 50
#: The STOCK Act is from 2012; an older year is a typing error ("0001-01-01").
_OLDEST_TRADE_YEAR = 1990

_SALE_KINDS = {
    "sale_full": "full", "sale (full)": "full",
    "sale_partial": "partial", "sale (partial)": "partial",
}

# assetType → what the row is called when it is NOT stock. A DENY list on purpose: the feeds
# file real listed units and funds under "Other Securities" / "Other" / "" (Pelosi's
# AllianceBernstein units), so anything not named here is treated as stock-like.
_NON_STOCK_KINDS: Dict[str, str] = {
    "stock option": "Options",
    "corporate bond": "Bond",
    "municipal security": "Bond",
    "government securities": "Bond",
    "cryptocurrency": "Crypto",
    "futures": "Futures",
    "commodities/futures contract": "Futures",
    "private equity fund": "Private fund",
    "non-public stock": "Private company",
}
_STOCK_LIKE_TYPES = frozenset({
    "", "stock", "etf", "reit", "mutual fund", "preferred-shares", "preferred shares",
    "other", "other securities", "other investment fund",
})
STOCK_KIND = "Stock"
CRYPTO_KIND = "Crypto"
_KIND_SEPARATOR = " · "

_unseen_asset_types: Set[str] = set()

_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
_US_CLASS_SHARE_RE = re.compile(r"^([A-Z]{1,5})[./]([A-Z])$")
# "AAPL - Apple Inc. - Common Stock" / "ACN" in a row whose symbol field is blank.
_DESCRIBED_TICKER_RE = re.compile(r"^([A-Z]{1,5}(?:[.\-][A-Z])?)(?: - \S.*)?$")
_RECOVERABLE_TYPES = frozenset({"stock", "etf", "reit"})


def normalize_congress_ticker(symbol: Any) -> str:
    """The canonical ticker, or "" when the value is not one.

    US class shares use the app's dash form (``BRK/B``, ``BRK.B`` → ``BRK-B``): the slash
    broke the detail route and the dot has no profile. Spin-off pairs (``"GE GEHC"``) are not
    a ticker."""
    sym = str(symbol or "").strip().upper().lstrip("$")
    if not sym or sym in ("--", "N/A", "NA", "NONE"):
        return ""
    m = _US_CLASS_SHARE_RE.match(sym)
    if m:
        sym = f"{m.group(1)}-{m.group(2)}"
    return sym if _TICKER_RE.match(sym) else ""


def congress_asset_kind(asset_type: Any) -> str:
    """:data:`STOCK_KIND`, or the plain-words name of what was traded instead."""
    key = str(asset_type or "").strip().lower()
    kind = _NON_STOCK_KINDS.get(key)
    if kind:
        return kind
    if key not in _STOCK_LIKE_TYPES and key not in _unseen_asset_types:
        _unseen_asset_types.add(key)
        logger.warning(
            "congress: unseen assetType %r — treated as stock-like; add it to "
            "_NON_STOCK_KINDS if it is not", asset_type,
        )
    return STOCK_KIND


def name_with_kinds(name: str, kinds: Iterable[str]) -> str:
    """``"NVIDIA Corporation · Options"``. A plain stock row keeps its bare name."""
    found = sorted(set(kinds), key=lambda k: (k != STOCK_KIND, k))
    if not found or found == [STOCK_KIND]:
        return name
    return f"{name}{_KIND_SEPARATOR}{' + '.join(found)}"


def trade_kinds(company_name: Any) -> Optional[str]:
    """``"Options"`` / ``"Stock + Options"`` from a stored name (`name_with_kinds`); None for
    a plain stock row, including one whose own name holds the separator."""
    _, found, tail = str(company_name or "").rpartition(_KIND_SEPARATOR)
    known = {STOCK_KIND, *_NON_STOCK_KINDS.values()}
    return tail if found and set(tail.split(" + ")) <= known else None


def is_crypto_trade_name(company_name: Any) -> bool:
    """True for a stored row whose only lots are cryptocurrency (`name_with_kinds`)."""
    return str(company_name or "").endswith(f"{_KIND_SEPARATOR}{CRYPTO_KIND}")


@dataclass
class _Lot:
    ticker: str
    name: str
    kind: str
    action: str
    sale: str               # "full" | "partial" | "" (a purchase, or a sale that does not say)
    amount: float
    low: float
    high: Optional[float]
    bucket: str
    date: str
    disclosure_date: str
    owner: str
    filing: str
    superseded_on: str = ""     # disclosure date of the filing that corrected this lot
    trade_type: str = ""
    previous_allocation: float = 0.0
    new_allocation: float = 0.0

    @property
    def is_stock(self) -> bool:
        return self.kind == STOCK_KIND

    @property
    def full_sale(self) -> bool:
        return self.sale == "full"

    @property
    def subject(self) -> Tuple[str, str, str, str]:
        return (self.ticker, self.action, self.owner, self.kind)

    @property
    def order(self) -> Tuple[Any, ...]:
        """The walk's order: total over everything that can change a number or a name, so the
        order the feed arrived in never does. Purchases before sales, full sales last."""
        return (self.date, self.action != "BOUGHT", self.full_sale, self.ticker, self.owner,
                -self.amount, self.disclosure_date, self.filing, self.kind, self.bucket,
                self.sale, self.name)


@dataclass
class CongressBook:
    """What one member's whole feed says (`build_congress_book`)."""

    holdings: List[Dict[str, Any]] = field(default_factory=list)       # every position
    trade_groups: List[Dict[str, Any]] = field(default_factory=list)   # newest first, ALL
    #: Disclosure dates seen in the feed, including ones whose rows were all repeats or
    #: exchanges and so have no group.
    feed_dates: Set[str] = field(default_factory=set)
    #: {disclosure date: (ticker, action, trade date, range) of every trade in the feed},
    #: repeats included — what a stored copy of that filing is recognised by. Holds each lot's
    #: own range and the day's summed one: rows stored before 2026-12-19 carry one lot's.
    feed_pairs: Dict[str, Set["_FeedKey"]] = field(default_factory=dict)
    #: The oldest disclosure date the feed holds (the shared feed's own when the caller knows
    #: it, else the member's). That date may be partly aged out of the shared fetch window,
    #: so nothing stored on or before it is ever deleted.
    feed_floor: Optional[str] = None
    #: True when the floor is the shared feed's own, so a filing ON it may be cut short.
    floor_is_shared: bool = False
    #: Newest disclosure of ANYTHING, with or without a ticker.
    last_disclosure_date: Optional[str] = None

    @property
    def total_value(self) -> float:
        return sum(h["value"] for h in self.holdings)


def _normalize(raw_trades: Sequence[Any], as_of: date) -> Tuple[List[_Lot], Set[str]]:
    lots: List[_Lot] = []
    dates: Set[str] = set()
    for t in raw_trades:
        if not isinstance(t, dict):
            continue
        tx = iso_day(t.get("transactionDate") or t.get("transaction_date"))
        disclosed = iso_day(
            t.get("disclosureDate") or t.get("disclosure_date")
            or t.get("dateRecieved") or t.get("dateReceived")
        )
        if tx is not None and tx.year < _OLDEST_TRADE_YEAR:
            tx = None
        disclosed = disclosed or tx
        # A trade with no date cannot sit on a timeline: stamping it "today" re-created it on
        # every sweep. One disclosed in the FUTURE is a typo that would stay on top for good.
        if (
            disclosed is None or disclosed.year < _OLDEST_TRADE_YEAR
            or disclosed > as_of + timedelta(days=1)
        ):
            logger.info(
                "congress: skipping a row with an unusable disclosure date %r (symbol=%s)",
                t.get("disclosureDate"), t.get("symbol"),
            )
            continue
        if tx is None or tx > disclosed + timedelta(days=1):
            tx = disclosed      # a trade cannot be made after it was disclosed
        dates.add(disclosed.isoformat())

        asset_type = str(t.get("assetType") or "").strip().lower()
        description = str(t.get("assetDescription") or t.get("asset_description") or "").strip()
        ticker = normalize_congress_ticker(t.get("symbol"))
        if not ticker and not str(t.get("symbol") or "").strip() and asset_type in _RECOVERABLE_TYPES:
            m = _DESCRIBED_TICKER_RE.match(description)
            ticker = normalize_congress_ticker(m.group(1)) if m else ""
        if not ticker:
            continue

        action = resolve_congress_action(t.get("type"))
        if action is None:
            # Unknown or neutral → SKIP, never a defaulted "BOUGHT": the badge and the net
            # sum are both hard directional claims.
            log = logger.info if is_neutral_congress_type(t.get("type")) else logger.warning
            log(
                "congress: skipping trade type=%r (symbol=%s) — neither a purchase nor a sale",
                t.get("type"), ticker,
            )
            continue

        bucket = str(t.get("amount") or "").strip() or "$1,001 - $15,000"
        low, high = parse_congress_amount_bounds(bucket)
        lots.append(_Lot(
            ticker=ticker,
            name=description or ticker,
            kind=congress_asset_kind(t.get("assetType")),
            action=action,
            sale=_SALE_KINDS.get(str(t.get("type") or "").strip().lower(), ""),
            amount=parse_congress_amount_dollars(bucket),
            low=low, high=high, bucket=bucket,
            date=tx.isoformat(), disclosure_date=disclosed.isoformat(),
            # The House leaves the filer's own trades blank.
            owner=str(t.get("owner") or "").strip().lower() or "self",
            filing=str(t.get("link") or "").strip() or f"~{disclosed.isoformat()}",
        ))
    lots.sort(key=lambda l: l.order)
    return lots, dates


def _shift(day: str, days: int) -> str:
    d = iso_day(day)
    try:
        return (d + timedelta(days=days)).isoformat() if d else day
    except OverflowError:
        return day


def _drop_repeats(lots: List[_Lot]) -> List[_Lot]:
    """The lots without those ANOTHER filing only discloses again (an amended report).

    Tuberville's Aug 5 2026 filings held 144 trades made from March 2024, 127 of them already
    disclosed: shown as his newest activity and counted twice in the book. A lot repeats when
    another document, disclosed earlier or the same day, holds the same trade (Mullin filed
    two reports of the same eight trades on 2025-10-01, and every range was shown doubled);
    matched by COUNT, so two equal lots in one filing stay two. A sale that does not say
    whether it was full or partial matches either. In a filing that mostly repeats, a
    leftover may also match a day away (FMP re-dates), and one with a CHANGED amount is a
    correction: it stands and the original leaves the book (it stays in the group it was
    disclosed in)."""
    filings: Dict[Tuple[str, str], List[_Lot]] = defaultdict(list)
    for lot in lots:
        filings[(lot.disclosure_date, lot.filing)].append(lot)

    kept: List[_Lot] = []
    pool: Dict[Tuple[Tuple[str, str, str, str], str], Dict[str, List[_Lot]]] = {}
    by_subject: Dict[Tuple[str, str, str, str], List[_Lot]] = defaultdict(list)

    for (disclosed, filing), rows in sorted(filings.items()):
        # What another document already disclosed. Each earlier copy can be repeated once per
        # later filing.
        used: Set[int] = set()

        def earlier(lot: _Lot, day: str) -> Optional[_Lot]:
            free = [
                cand for cand in pool.get((lot.subject, lot.bucket), {}).get(day, ())
                if id(cand) not in used and cand.filing != filing
                and (cand.sale == lot.sale or not cand.sale or not lot.sale)
            ]
            return min(free, key=lambda c: c.sale != lot.sale, default=None)

        repeats: Set[int] = set()
        rest: List[_Lot] = []
        for lot in rows:
            match = earlier(lot, lot.date)
            if match is not None:
                used.add(id(match))
                repeats.add(id(lot))
                match.sale = match.sale or lot.sale     # the copy that says "full" is right
            else:
                rest.append(lot)

        near: List[Tuple[_Lot, _Lot]] = []
        for lot in rest:
            match = earlier(lot, _shift(lot.date, -1)) or earlier(lot, _shift(lot.date, 1))
            if match is not None:
                used.add(id(match))
                near.append((lot, match))
        mostly_repeat = (
            len(rows) >= _REPEAT_FILING_MIN
            and len(repeats) >= _REPEAT_FILING_SHARE * len(rows)
        )
        if mostly_repeat:
            repeats.update(id(lot) for lot, _ in near)
            for lot in rest:
                if id(lot) in repeats:
                    continue
                for cand in by_subject.get(lot.subject, ()):
                    if (
                        id(cand) not in used and not cand.superseded_on
                        and cand.disclosure_date < disclosed and cand.date == lot.date
                    ):
                        used.add(id(cand))
                        cand.superseded_on = disclosed
                        break

        for lot in rows:
            if id(lot) in repeats:
                continue
            kept.append(lot)
            pool.setdefault((lot.subject, lot.bucket), {}).setdefault(lot.date, []).append(lot)
            by_subject[lot.subject].append(lot)
    kept.sort(key=lambda l: l.order)
    return kept


def _walk(
    lots: Iterable[_Lot], *, label: bool, before: Optional[str] = None,
) -> Dict[str, float]:
    """Oldest → newest, the stock position per ticker. With ``label`` each lot also gets its
    ``trade_type`` and the allocation before / after it. ``before``: the book as it stood
    before the filing of that disclosure date, corrections made by it undone.

    A position is held per OWNER: the member selling all of their own shares does not close a
    spouse's. Same-day order is fixed (purchases first, then sales), so both writers and
    every re-run agree whatever order the feed came in. A sale above the known position
    clamps at zero: members sell shares bought before any disclosure we can see."""
    if before is not None:
        lots = [l for l in lots if l.disclosure_date < before]
    held: Dict[Tuple[str, str], float] = defaultdict(float)
    symbol_total: Dict[str, float] = defaultdict(float)
    book = 0.0
    for lot in sorted(lots, key=lambda l: l.order):
        held_before = symbol_total[lot.ticker]
        if not lot.is_stock:
            # An option, bond or coin changes no stock position, so it can neither open nor
            # close one. It stays a disclosed purchase or sale.
            if label:
                lot.trade_type = "Increased" if lot.action == "BOUGHT" else "Decreased"
            continue
        alloc_before = held_before / book * 100 if book > 0 else 0.0
        if not lot.superseded_on or (before is not None and lot.superseded_on >= before):
            key = (lot.ticker, lot.owner)
            if lot.action == "BOUGHT":
                after_owner = held[key] + lot.amount
            elif lot.full_sale:
                after_owner = 0.0
            else:
                after_owner = max(held[key] - lot.amount, 0.0)
            delta = after_owner - held[key]
            held[key] = after_owner
            symbol_total[lot.ticker] = max(held_before + delta, 0.0)
            book = max(book + delta, 0.0)
        if label:
            if lot.action == "BOUGHT":
                lot.trade_type = "New" if held_before <= 0 else "Increased"
            else:
                # "Closed" is a DISCLOSED full sale, never inferred from midpoints: Ted Cruz's
                # three partial sales of one stock read as three exits.
                lot.trade_type = "Closed" if lot.full_sale else "Decreased"
            lot.previous_allocation = round(alloc_before, 2)
            lot.new_allocation = round(
                symbol_total[lot.ticker] / book * 100 if book > 0 else 0.0, 2
            )
    return {sym: value for sym, value in symbol_total.items() if value > 0.005}


def _allocations(book: Mapping[str, float]) -> Dict[str, float]:
    total = sum(book.values())
    return {s: v / total * 100 for s, v in book.items()} if total > 0 else {}


def merge_lots(lots: Sequence[_Lot]) -> List[Dict[str, Any]]:
    """One row per (ticker, direction, day) — the key ``whale_trades`` is unique on — with the
    lots' ranges SUMMED. Keeping one lot (the writers kept the last, i.e. the smallest) showed
    and pushed $50K–$100K for a day of $900K–$1.9M purchases. Largest first, total order."""
    grouped: Dict[Tuple[str, str, str], List[_Lot]] = {}
    for lot in sorted(lots, key=lambda l: l.order):
        grouped.setdefault((lot.ticker, lot.action, lot.date), []).append(lot)
    out: List[Dict[str, Any]] = []
    for (ticker, action, day), group in grouped.items():
        readable = [l for l in group if l.low > 0 or l.high is None or l.high > 0]
        if len(group) == 1 or not readable:
            first = group[0]
            bucket, low, high = first.bucket, first.low, first.high
        elif len(readable) == 1:
            bucket, low, high = readable[0].bucket, readable[0].low, readable[0].high
        else:
            low, high = sum_amount_bounds([(l.low, l.high) for l in readable])
            bucket = congress_bucket_string(low, high)
        types = {l.trade_type for l in group}
        trade_type = next(
            (t for t in ("Closed", "New", "Increased", "Decreased") if t in types),
            "Increased" if action == "BOUGHT" else "Decreased",
        )
        stock = [l for l in group if l.is_stock] or group
        out.append({
            "ticker": ticker,
            "company_name": name_with_kinds(stock[0].name, (l.kind for l in group)),
            "action": action,
            "trade_type": trade_type,
            "amount": sum(l.amount for l in group),
            "amount_range": bucket,
            "amount_low": low,
            "amount_high": high,
            "previous_allocation": stock[0].previous_allocation,
            "new_allocation": stock[-1].new_allocation,
            "date": day,
            "disclosure_date": max(l.disclosure_date for l in group),
        })
    out.sort(key=lambda t: (-t["amount"], t["ticker"], t["action"], t["date"]))
    return out


def _range_of(trades: Sequence[Mapping[str, Any]], action: str) -> Optional[str]:
    bounds = [(t["amount_low"], t["amount_high"]) for t in trades if t["action"] == action]
    if not bounds:
        return None
    low, high = sum_amount_bounds(bounds)
    if low <= 0 and high is not None and high <= 0:
        return None
    return format_amount_range(low, high)


def build_congress_group(trades: List[Dict[str, Any]], disclosure_date: str) -> Dict[str, Any]:
    """The trade group of one disclosure date from its merged rows (`merge_lots`).

    ``net_amount_range`` is the summed range of the trades in the net direction; None for a
    filing whose buys and sells balance. The insight lines say "Bought X" / "Sold Y", each
    the total of that side: "Net buying of X" put a one-sided total under the word "net"."""
    bought = sum(t["amount"] for t in trades if t["action"] == "BOUGHT")
    sold = sum(t["amount"] for t in trades if t["action"] == "SOLD")
    net = bought - sold
    buys = [t for t in trades if t["action"] == "BOUGHT"]
    sells = [t for t in trades if t["action"] == "SOLD"]
    # Sales whose amounts could not be read net to 0 too: they are still sales, and nothing
    # balances until both sides have a figure.
    net_action = "BOUGHT" if buys and (net >= 0 or not sells) else "SOLD"
    balanced = bought > 0 and sold > 0 and abs(net) < 0.01

    ranges = {"BOUGHT": _range_of(trades, "BOUGHT"), "SOLD": _range_of(trades, "SOLD")}
    insights: List[str] = []
    for action in (net_action, "SOLD" if net_action == "BOUGHT" else "BOUGHT"):
        if ranges[action]:
            word = "Bought" if action == "BOUGHT" else "Sold"
            insights.append(f"{word} {ranges[action]} (disclosed range)")
    for label, kind in (("New positions", "New"), ("Exited", "Closed")):
        names = [t["ticker"] for t in trades if t["trade_type"] == kind]
        names = list(dict.fromkeys(names))[:3]
        if names:
            insights.append(f"{label}: {', '.join(names)}")

    return {
        "date": disclosure_date,
        "disclosure_date": disclosure_date,
        "transaction_date": max((t["date"] for t in trades), default=""),
        "trade_count": len(trades),
        "net_action": net_action,
        "net_amount": abs(net),
        "net_amount_range": None if balanced else ranges[net_action],
        "summary": generate_trade_summary(
            buys, sells, "BALANCED" if abs(net) < 0.01 else net_action
        ),
        "insights": insights[:4],
        "trades": trades,
    }


def build_congress_book(
    raw_trades: Sequence[Any], as_of: Optional[str] = None, *, feed_floor: Any = None,
) -> CongressBook:
    """One member's complete feed → book + one trade group per disclosure date. Pure; never
    raises on a malformed row. ``feed_floor``: the oldest disclosure date in the whole shared
    feed this member was filtered out of (`FMPClient.congress_feed_floor`)."""
    today = iso_day(as_of) or date.today()
    rows = dedupe_congress_trades([t for t in (raw_trades or []) if isinstance(t, dict)])
    lots, feed_dates = _normalize(rows, today)
    filed: Dict[str, List[_Lot]] = defaultdict(list)
    for lot in lots:
        filed[lot.disclosure_date].append(lot)
    feed_pairs: Dict[str, Set[_FeedKey]] = {
        day: {(l.ticker, l.action, l.date, l.bucket) for l in rows_}
        | {(*_row_key(t), str(t["amount_range"])) for t in merge_lots(rows_)}
        for day, rows_ in filed.items()
    }
    lots = _drop_repeats(lots)

    book = _walk(lots, label=True)
    by_date: Dict[str, List[_Lot]] = defaultdict(list)
    for lot in lots:
        by_date[lot.disclosure_date].append(lot)

    # What the newest filing changed. Comparing the stored months instead credited members
    # with "+17.8%" in stocks nobody had traded, whenever an old trade left the feed window.
    newest = max(by_date, default=None)
    allocation = _allocations(book)
    changed: Dict[str, float] = {}
    if newest is not None:
        before = _allocations(_walk(lots, label=False, before=newest))
        changed = {
            l.ticker: round(allocation.get(l.ticker, 0.0) - before.get(l.ticker, 0.0), 2)
            for l in by_date[newest] if l.is_stock
        }

    names: Dict[str, str] = {}
    for lot in lots:
        if lot.is_stock:
            names.setdefault(lot.ticker, lot.name)
    holdings = [
        {
            "ticker": sym,
            "company_name": names.get(sym, sym),
            "value": value,
            "allocation": round(allocation[sym], 2),
            "change_percent": changed.get(sym, 0.0),
            "logo_url": None,
        }
        for sym, value in book.items()
    ]
    # Ticker breaks the tie: STOCK Act buckets collapse to a handful of midpoints.
    holdings.sort(key=lambda h: (-h["value"], h["ticker"]))

    groups = [build_congress_group(merge_lots(rows_), day) for day, rows_ in by_date.items()]
    groups.sort(key=lambda g: g["date"], reverse=True)
    return CongressBook(
        holdings=holdings,
        trade_groups=groups,
        feed_dates=feed_dates,
        feed_pairs=feed_pairs,
        feed_floor=(
            d.isoformat() if (d := iso_day(feed_floor)) is not None
            else min(feed_dates, default=None)
        ),
        floor_is_shared=iso_day(feed_floor) is not None,
        last_disclosure_date=max(feed_dates, default=None),
    )


# ── Storing it ───────────────────────────────────────────────────────────────────────────
#
# FMP re-dates a disclosure by a day and back again: the Senate feed moves the disclosure
# date, the House feed the transaction date. Stored rows are keyed on both, so every flip
# added a second copy of the filing (Pelosi's Jan 23 filing showed exactly twice its range)
# and followers were pushed twice. The FIRST date stored wins from then on: the derivation is
# moved onto it, so rows update in place and `created_at`, the push cursor, never moves.

_TradeKey = Tuple[str, str, str]                # ticker, action, trade date
_FeedKey = Tuple[str, str, str, str]            # … and the disclosed range


def _row_key(row: Mapping[str, Any]) -> _TradeKey:
    return (
        normalize_congress_ticker(row.get("ticker")) or str(row.get("ticker") or ""),
        str(row.get("action") or ""),
        str(row.get("date") or "")[:10],
    )


def _same_filing(
    stored_rows: Sequence[Mapping[str, Any]], feed_keys: Optional[Set[_FeedKey]],
) -> float:
    """How far a stored group and one filing of the feed are the same document, 0 to 1.

    A trade matches on ticker, direction, range and a trade date at most a day away. Counted
    BOTH ways: a one-trade filing followed the next day by a bigger one that trades the same
    stock is not a copy of it (Roy, 2026-05-11 and -12), and treating it as one deleted it.
    A group stored from a feed that held only part of the filing is recognised when EVERY one
    of its trades is in the other, trade date and range included."""
    stored = {(*_row_key(r), str(r.get("amount_range") or "")) for r in stored_rows}
    if not stored or not feed_keys:
        return 0.0
    matched = {
        k for k in stored
        if any((k[0], k[1], day, k[3]) in feed_keys
               for day in (k[2], _shift(k[2], -1), _shift(k[2], 1)))
    }
    if stored <= feed_keys:
        return 1.0
    in_feed = min(len({k[:3] for k in feed_keys}), _OLD_STORED_CAP)
    return min(len(matched) / len(stored), len(matched) / in_feed, 1.0)


@dataclass
class StoredFiling:
    id: str
    date: str
    trades: List[Dict[str, Any]]
    trade_count: Optional[int] = None


def _pin_rows(
    trades: Sequence[Mapping[str, Any]], stored_rows: Sequence[Mapping[str, Any]],
    disclosure_date: str,
) -> List[Dict[str, Any]]:
    """The derived trades on the transaction dates they are already stored under.

    A trade whose exact key is stored keeps it. Otherwise a stored row with the same ticker
    and action one day away, which the derivation does not produce itself, is the same trade
    re-dated: one-to-one, so genuine consecutive-day trades both survive."""
    derived_keys = {_row_key(t) for t in trades}
    free: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    stored_keys = set()
    for row in stored_rows:
        key = _row_key(row)
        stored_keys.add(key)
        if key not in derived_keys:
            free[key[:2]].append(key[2])
    out: List[Dict[str, Any]] = []
    for t in trades:
        row = {**t, "disclosure_date": disclosure_date}
        key = _row_key(t)
        if key not in stored_keys:
            for day in (_shift(key[2], -1), _shift(key[2], 1)):
                if day in free.get(key[:2], ()):
                    free[key[:2]].remove(day)
                    row["date"] = day
                    break
        out.append(row)
    return out


def pin_to_stored_dates(book: CongressBook, stored: Sequence[StoredFiling]) -> CongressBook:
    """The book with each filing on the disclosure and transaction dates it is stored under.

    A filing whose date is not stored, next to a stored one a day away that the feed no
    longer has and that shares at least half its trades (`_same_filing`), is that filing
    re-dated; the best match is paired first. A trade that a stored filing already aged out of
    the feed holds too is an amendment's repeat of it (`_without_aged_out_repeats`)."""
    by_date = {s.date: s for s in stored}
    options = sorted(
        (
            (-_same_filing(by_date[d].trades, book.feed_pairs.get(g["date"])), g["date"], d)
            for g in book.trade_groups if g["date"] not in by_date
            for d in (_shift(g["date"], -1), _shift(g["date"], 1))
            if d in by_date and d not in book.feed_dates
        ),
    )
    moved: Dict[str, str] = {}
    for score, day, target_day in options:
        if -score >= _SAME_FILING_SHARE and day not in moved and target_day not in moved.values():
            moved[day] = target_day
    groups: List[Dict[str, Any]] = []
    feed_dates = set(book.feed_dates)
    feed_pairs = dict(book.feed_pairs)
    for group in book.trade_groups:
        day = group["date"]
        target = by_date.get(moved.get(day, day))
        if day in moved:
            feed_dates.discard(day)
            feed_dates.add(moved[day])
            feed_pairs[moved[day]] = feed_pairs.pop(day, set())
        if target is None:
            groups.append(group)
            continue
        trades = _pin_rows(group["trades"], target.trades, target.date)
        groups.append({
            **group,
            "date": target.date,
            "disclosure_date": target.date,
            "transaction_date": max((t["date"] for t in trades), default=""),
            "trades": trades,
        })
    groups = _without_aged_out_repeats(groups, stored, book.feed_floor)
    groups.sort(key=lambda g: g["date"], reverse=True)
    return replace(book, trade_groups=groups, feed_dates=feed_dates, feed_pairs=feed_pairs)


def _without_aged_out_repeats(
    groups: Sequence[Dict[str, Any]], stored: Sequence[StoredFiling], feed_floor: Optional[str],
) -> List[Dict[str, Any]]:
    """The groups without trades a stored filing the feed no longer holds already lists.

    `_drop_repeats` needs the original in the feed. Once it ages out, an amendment's copies of
    its trades came back as that filing's own news: Tuberville's went from 17 trades to 134.
    Only keeps such a trade OUT: one already stored in the group stays."""
    listed = {s.date: {_row_key(r) for r in s.trades} for s in stored}
    aged: Dict[_FeedKey, str] = {}
    for s in stored:
        if feed_floor and s.date <= feed_floor:
            for r in s.trades:
                key = (*_row_key(r), str(r.get("amount_range") or ""))
                aged[key] = min(aged.get(key, s.date), s.date)
    if not aged:
        return list(groups)
    out: List[Dict[str, Any]] = []
    for group in groups:
        rows = [
            t for t in group["trades"]
            if _row_key(t) in listed.get(group["date"], ())
            or aged.get((*_row_key(t), str(t["amount_range"])), group["date"]) >= group["date"]
        ]
        if len(rows) == len(group["trades"]):
            out.append(group)
        elif rows:
            out.append(build_congress_group(rows, group["date"]))
    return out


@dataclass
class CongressSyncPlan:
    groups: List[Dict[str, Any]] = field(default_factory=list)     # to upsert, with trades
    delete_trade_ids: List[str] = field(default_factory=list)
    delete_group_ids: List[str] = field(default_factory=list)
    #: The newest filing was not stored before, and is recent: the one case worth an alert.
    newest_is_new: bool = False


_COMPARED_FIELDS = (
    "company_name", "trade_type", "amount_range", "disclosure_date",
)


def _unchanged(stored: Mapping[str, Any], derived: Mapping[str, Any]) -> bool:
    if any((stored.get(f) or None) != (derived.get(f) or None) for f in _COMPARED_FIELDS):
        return False
    if str(stored.get("ticker") or "") != derived["ticker"]:
        return False
    for f in ("amount", "previous_allocation", "new_allocation"):
        try:
            if abs(float(stored.get(f) or 0) - float(derived.get(f) or 0)) > 0.01:
                return False
        except (TypeError, ValueError):
            return False
    return True


def plan_congress_sync(
    book: CongressBook,
    stored: Sequence[StoredFiling],
    *,
    today: Optional[date] = None,
    max_new_groups: int = CONGRESS_MAX_GROUPS,
) -> CongressSyncPlan:
    """What to write and delete so the stored filings match the feed. Idempotent.

    ``book`` must already be pinned (`pin_to_stored_dates`). Every stored filing the
    feed still holds whole is repaired; only the newest ``max_new_groups`` may be CREATED.
    Deleted: a row of such a filing the derivation no longer contains, and a stored filing
    that is a re-dated copy of one the feed holds under the next day, or whose rows turned out
    to be repeats. A filing on or before ``feed_floor`` may be missing rows in the feed, and
    one before it can never be fetched again: nothing in it is rewritten or removed, except a
    second copy of it that a LATER run stored under the next day."""
    today = today or date.today()
    trade_groups, feed_dates, feed_floor = book.trade_groups, book.feed_dates, book.feed_floor
    plan = CongressSyncPlan()
    by_date = {s.date: s for s in stored}
    derived_by_date = {g["date"]: g for g in trade_groups}
    newest_dates = set(sorted(derived_by_date, reverse=True)[:max_new_groups])

    def prunable(day: str) -> bool:
        return bool(feed_floor) and day > str(feed_floor)

    for day, group in sorted(derived_by_date.items(), reverse=True):
        target = by_date.get(day)
        if target is None and (
            day not in newest_dates or (book.floor_is_shared and not prunable(day))
        ):
            continue
        if target is not None and not prunable(day):
            continue            # what the feed still has of it may be a fragment
        if target is None:
            plan.groups.append(dict(group))
            continue
        stored_by_key: Dict[_TradeKey, Mapping[str, Any]] = {}
        stale: List[str] = []
        derived_keys = {_row_key(t) for t in group["trades"]}
        for row in target.trades:
            key = _row_key(row)
            exact = str(row.get("ticker") or "") == key[0]
            if key in derived_keys and exact and key not in stored_by_key:
                stored_by_key[key] = row
            elif row.get("id"):
                stale.append(str(row["id"]))
        changed = [
            t for t in group["trades"]
            if _row_key(t) not in stored_by_key
            or not _unchanged(stored_by_key[_row_key(t)], t)
        ]
        plan.groups.append({**group, "trades": changed, "id": target.id})
        plan.delete_trade_ids.extend(stale)

    for s in stored:
        if s.date in derived_by_date:
            continue
        if prunable(s.date) and s.date in feed_dates:
            gone = True         # the feed has the date, and nothing on it is a new trade
        else:
            gone = any(
                _same_filing(s.trades, book.feed_pairs.get(d)) >= _SAME_FILING_SHARE
                and (prunable(s.date) or _stored_apart(s, by_date.get(d)))
                for d in (_shift(s.date, -1), _shift(s.date, 1))
            )
        if gone:
            plan.delete_trade_ids.extend(str(r["id"]) for r in s.trades if r.get("id"))
            plan.delete_group_ids.append(s.id)

    newest = max(derived_by_date, default=None)
    if newest is not None and (day := iso_day(newest)) is not None:
        # A group with no trades was never announced: its trade write failed. A copy stored
        # under the day beside it was; a DIFFERENT filing made the next day is news.
        announced = bool(by_date.get(newest) and by_date[newest].trades) or any(
            _same_filing(by_date[d].trades, book.feed_pairs.get(newest)) >= _SAME_FILING_SHARE
            for d in (_shift(newest, -1), _shift(newest, 1)) if d in by_date
        )
        plan.newest_is_new = not announced and (today - day).days <= ALERT_MAX_AGE_DAYS
    return plan


def _stored_apart(a: StoredFiling, b: Optional[StoredFiling]) -> bool:
    """Two stored groups written by different runs. One run stores two dates only when the
    feed held both at once, which makes them two filings."""
    if b is None:
        return False
    first = [min((s for s in (stamp_of(r.get("created_at")) for r in f.trades) if s), default=None)
             for f in (a, b)]
    if first[0] is None or first[1] is None:
        return False
    return abs((first[0] - first[1]).total_seconds()) > SAME_INGESTION_SECONDS


def read_stored_filings(sb, whale_id: str) -> List[StoredFiling]:
    """Every stored trade group of one whale with its trades. Raises on a Supabase error: a
    read that failed must never be planned from as "nothing stored"."""
    from app.utils.postgrest_paging import fetch_all_rows

    groups = fetch_all_rows(
        lambda: sb.table("whale_trade_groups")
        .select("id, date, trade_count").eq("whale_id", whale_id),
        order_by="id", what=f"congress groups whale_id={whale_id}",
    )
    trades = fetch_all_rows(
        lambda: sb.table("whale_trades")
        .select(
            "id, trade_group_id, ticker, company_name, action, trade_type, amount, "
            "amount_range, disclosure_date, previous_allocation, new_allocation, date, "
            "created_at"
        )
        .eq("whale_id", whale_id),
        order_by="id", what=f"congress trades whale_id={whale_id}",
    )
    by_group: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in trades:
        by_group[str(row.get("trade_group_id") or "")].append(row)
    return [
        StoredFiling(id=str(g["id"]), date=str(g.get("date") or "")[:10],
                     trades=by_group.get(str(g["id"]), []), trade_count=g.get("trade_count"))
        for g in groups if g.get("id") and g.get("date")
    ]


_WRITE_CHUNK = 400


def apply_congress_sync(sb, whale_id: str, plan: CongressSyncPlan, trade_row) -> Counter:
    """Run a plan. SYNCHRONOUS — call it through ``asyncio.to_thread``. Raises on failure.

    ``trade_row(whale_id, group_id, trade)`` builds one ``whale_trades`` payload. No payload
    carries ``created_at``: a surviving row keeps its stamp, a new one gets now(). Trades are
    deleted before their group, whose foreign key would otherwise leave orphans behind."""
    done: Counter = Counter()
    if plan.groups:
        payload = [
            {
                "whale_id": whale_id,
                "date": g["date"],
                "trade_count": g["trade_count"],
                "net_action": g["net_action"],
                "net_amount": g["net_amount"],
                "summary": g.get("summary"),
                "insights": g.get("insights") or [],
            }
            for g in plan.groups
        ]
        result = sb.table("whale_trade_groups").upsert(
            payload, on_conflict="whale_id,date"
        ).execute()
        ids = {str(r.get("date") or "")[:10]: str(r["id"]) for r in (result.data or []) if r.get("id")}
        missing = [g["date"] for g in plan.groups if g["date"] not in ids and not g.get("id")]
        if missing:
            # Some PostgREST configurations return no representation.
            lookup = (
                sb.table("whale_trade_groups").select("id, date")
                .eq("whale_id", whale_id).in_("date", missing).execute()
            )
            for r in lookup.data or []:
                ids[str(r.get("date") or "")[:10]] = str(r["id"])
        rows: List[Dict[str, Any]] = []
        for g in plan.groups:
            group_id = ids.get(g["date"]) or g.get("id")
            if not group_id:
                raise RuntimeError(
                    f"whale_trade_groups upsert returned no id whale_id={whale_id} date={g['date']}"
                )
            rows.extend(trade_row(whale_id, group_id, t) for t in g["trades"])
        for i in range(0, len(rows), _WRITE_CHUNK):
            sb.table("whale_trades").upsert(
                rows[i:i + _WRITE_CHUNK], on_conflict="trade_group_id,ticker,action,date"
            ).execute()
        done["groups"], done["trades"] = len(plan.groups), len(rows)
    for i in range(0, len(plan.delete_trade_ids), 100):
        sb.table("whale_trades").delete().in_("id", plan.delete_trade_ids[i:i + 100]).execute()
    for i in range(0, len(plan.delete_group_ids), 100):
        sb.table("whale_trade_groups").delete().in_("id", plan.delete_group_ids[i:i + 100]).execute()
    done["deleted_trades"] = len(plan.delete_trade_ids)
    done["deleted_groups"] = len(plan.delete_group_ids)
    return done
