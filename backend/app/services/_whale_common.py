"""
Shared helpers for whale-trade amount parsing and 13F annual returns.

Ensures the Whales Bought/Sold alert feed (reads Supabase ``whale_trades``),
the per-whale profile view (reads Supabase ``whale_trades``), and the
Ticker Holders tab (computes live from FMP) all agree on dollar amounts
for the same underlying congressional disclosure or 13F filing.

Without these helpers, each call-site implemented its own range parser
and trade-dollar formula, giving different answers for the same trade.

The annual-return section at the bottom exists for the SAME reason, after the
same thing happened a second time: `whale_service._compute_avg_annual_return`
and `hydrate_whales._compute_ytd_return` were independent copies of one formula
and had silently drifted apart — different outlier floors (-100 vs -200) and
different captions ("13F Portfolio CAGR" vs "13F Portfolio Avg.") for the same
number, with the hydration copy being the one that actually runs in production.
"""

import hashlib
import json
import logging
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import (
    Any, Awaitable, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple,
)

# The 13F quarter helpers are the SINGLE source of truth for "which quarter should a
# filer have filed by now" — `latest_filed_13f_quarter` already encodes the statutory
# 45-day lag. Imported rather than re-derived: a second copy of that arithmetic is
# exactly how the two 13F diff paths drifted apart before.
from app.utils.period_labels import (
    _FILING_PERIOD_RE,
    filing_period_display,
    latest_filed_13f_quarter,
)
# The one 13F comparison vocabulary ("quarter" / "gap" / "first_filing"), shared with the
# Trillion-Dollar Club builder. A pydantic-only module, so importing it here cannot cycle.
from app.schemas.trillion_club import (
    COMPARISON_FIRST_FILING,
    COMPARISON_GAP,
    COMPARISON_QUARTER,
)

logger = logging.getLogger(__name__)


# ── Snapshot persistence guard ──────────────────────────────────────

# Keys that live on the in-memory snapshot dict but are NOT columns on the
# whale_filing_snapshots table. `trade_groups` (the full per-filing timeline) is
# synced to the whale_trade_groups TABLE instead; sending it as a column makes
# PostgREST reject the entire upsert (PGRST204) and silently kills the snapshot
# cache tier for congress AND 13F whales.
# `congress_book` (`_whale_congress.CongressBook`) travels with them for politicians.
_SNAPSHOT_NON_COLUMNS = (
    "trade_groups", "congress_book", "unchecked_tickers", "keep_stored_group",
    "risk_unread",
)


def snapshot_db_row(snapshot: dict) -> dict:
    """Return a copy of ``snapshot`` safe to upsert into whale_filing_snapshots.

    Strips in-memory-only keys (see ``_SNAPSHOT_NON_COLUMNS``). Keeps the full
    dict callers pass around for downstream syncing / rendering intact.

    A quarter whose stored card is kept (``keep_stored_group``) leaves the stored
    ``trade_group`` column alone too: only that copy lists every increase (``adds``), not
    the stored fifty, and the Home "funds adding" count reads it. An upsert writes only
    the columns it is sent.
    """
    row = {k: v for k, v in snapshot.items() if k not in _SNAPSHOT_NON_COLUMNS}
    if snapshot.get("keep_stored_group") and not row.get("trade_group"):
        row.pop("trade_group", None)
    return row


# ── Congressional (range-based) ─────────────────────────────────────


# FMP congressional `type` → our action. Lowercased, stripped keys.
#
# SINGLE SOURCE OF TRUTH. This table used to be duplicated in whale_service.py and
# hydrate_whales.py, and BOTH resolved an unrecognised type to "BOUGHT" — so any
# string FMP has not been seen to emit was silently booked as a PURCHASE, inflating
# `total_bought` and able to flip a filing's whole `net_action` from SOLD to BOUGHT.
CONGRESS_ACTION_BY_TYPE: dict = {
    "purchase": "BOUGHT",
    "purchase (partial)": "BOUGHT",
    "sale_full": "SOLD",
    "sale_partial": "SOLD",
    "sale (full)": "SOLD",
    "sale (partial)": "SOLD",
    "sale": "SOLD",
    "sale (full/partial)": "SOLD",
}

# Known types that are NEITHER a purchase nor a sale: shares handed over in a spin-off or
# merger. "Exchange" used to be booked as a PURCHASE, so a spin-off read as "bought HZN".
# They resolve to None like an unknown type, but are expected — callers log them at INFO.
CONGRESS_NEUTRAL_TYPES = frozenset({"exchange", "receive"})


def is_neutral_congress_type(raw_type) -> bool:
    return isinstance(raw_type, str) and raw_type.lower().strip() in CONGRESS_NEUTRAL_TYPES


def resolve_congress_action(raw_type) -> Optional[str]:
    """Map an FMP congressional trade `type` to BOUGHT / SOLD, or None if unknown.

    Returns **None** rather than defaulting to a direction. The UI renders a hard
    BOUGHT/SOLD badge and sums the trade into a net figure, so guessing here does not
    degrade gracefully — it states something false. Callers skip an unresolvable trade
    and log it, which loses one row rather than mis-stating every aggregate built on it.
    """
    if not isinstance(raw_type, str):
        return None
    key = raw_type.lower().strip()
    if not key:
        return None
    if key in CONGRESS_ACTION_BY_TYPE:
        return CONGRESS_ACTION_BY_TYPE[key]
    # Tolerate unseen decorations ("Sale (Partial) - Spouse") without guessing a
    # direction we have no evidence for: the words purchase/sale are unambiguous.
    if "purchase" in key or key.startswith("buy"):
        return "BOUGHT"
    if "sale" in key or key.startswith("sell"):
        return "SOLD"
    return None


# ── Congressional duplicate handling ────────────────────────────────
#
# `house-latest` / `senate-latest` return a GLOBAL feed of every member (the by-name
# path pulls 7500 rows) which the client then filters by name. It is paginated 30 pages
# at a time from a feed that is being WRITTEN TO, and it genuinely returns the same
# disclosure more than once. Measured 2026-08-21: Gilbert Cisneros 1091 rows / 1032
# distinct, Josh Gottheimer 138 / 136, Nancy Pelosi 21 / 21.
#
# ONE definition of "the same disclosure", shared by the idempotency hash and by BOTH
# aggregations, so they can never disagree about whether a row is a repeat.

# Content fields only. `link` is excluded deliberately: it is a PDF URL the Clerk can
# re-issue, and it says nothing about what was traded.
CONGRESS_TRADE_FIELDS: Tuple[str, ...] = (
    "transactionDate", "disclosureDate", "symbol", "type",
    "amount", "owner", "assetDescription",
    # Appended LAST: the hash sorts on a string that must keep starting with the dates.
    # Without them a stock purchase and an option purchase of the same size on the same day
    # (Pelosi, Bloom Energy, 2026-07-24) were one "repeat" and $3.75M of trades vanished.
    "assetType", "comment",
)

# Bumped whenever the CONGRESS derivation gives a different answer for the same feed
# (`_whale_congress.build_congress_book`). Folded into `congressional_raw_hash`, so a bump
# re-derives every politician once in the next sweep.
#   v2 (2026-12-19): one shared walk for both writers; a disclosed full sale closes the
#                    position; options / bonds / crypto are not stock holdings; repeats in an
#                    amended filing are dropped; same-day lots are summed; every trade of a
#                    filing is stored.
#   v3 (2026-12-19): the one-line summary never claims a size ("heavy", "significant").
CONGRESS_DERIVATION_VERSION = 3
# The disclosure dates the writers store as groups (the newest N), and so the hash covers.
CONGRESS_MAX_GROUPS = 12

# The hash covers the N most RECENT disclosures, chosen deterministically by date —
# never the first N as the upstream feed happened to order them.
CONGRESS_HASH_MAX = 50


def congress_trade_identity(trade: Dict[str, Any]) -> str:
    """What makes two congressional disclosures THE SAME filing."""
    return "|".join(str(trade.get(k) or "") for k in CONGRESS_TRADE_FIELDS)


def dedupe_congress_trades(raw_trades: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Drop byte-identical repeats, preserving first-seen order.

    ⚠️ NOT cosmetic. Counting a repeat twice corrupts the portfolio, and not only by
    inflating it. Both aggregations sum every row into a per-symbol running value and
    then drop non-positive positions, so a SALE disclosed twice can drive a real
    position to zero and DELETE it. Measured on Josh Gottheimer: one duplicated IFNNY
    sale cancelled a genuine $8,000 holding and the ticker vanished — 25 positions
    served where 26 were real. On the serve path the same repeats inflated his whole
    portfolio to $1,828,012 against a true $1,062,009, with MSFT counted exactly twice.
    """
    seen: set = set()
    out: List[Dict[str, Any]] = []
    for t in raw_trades:
        if not isinstance(t, dict):
            continue
        key = congress_trade_identity(t)
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
    return out


def congressional_raw_hash(raw_trades: List[Dict[str, Any]]) -> str:
    """Stable idempotency hash for one member's disclosures.

    ⚠️ Why this is not `sha256(json.dumps(raw_trades[:50], sort_keys=True))`, which is
    what both callers used to do:

    1. `sort_keys=True` sorts keys *inside* each dict — it does NOT order the LIST. The
       name is a trap. Any reshuffle of the feed changed the hash.
    2. `[:50]` took the first 50 *as the feed ordered them*, so a new disclosure by ANY
       OTHER member shifted the window and changed this member's hash.

    Measured 2026-08-21: the five House members re-ran the full `_persist` write path on
    every sweep (01:46, 02:00 and 02:15 the same night, 7.6-14.8s each) while every
    Senate member correctly skipped — the House feed simply churns faster. Ted Cruz's
    stored hash was byte-identical across two months; no House member's ever matched a
    fresh fetch.

    The fix: identities from content fields only, DEDUPED (a shifting duplicate count is the
    same class of false change), SORTED so order cannot matter, and a WINDOW chosen by date.

    The window is everything the writers STORE — every row of the newest
    ``CONGRESS_MAX_GROUPS`` disclosure dates — plus the newest ``CONGRESS_HASH_MAX`` by
    transaction date. The transaction window alone missed a late disclosure of OLD trades
    (Boozman, 2026-08-24: 14 trades from Nov 2025, all older than his 50 newest), so the
    filing was skipped as "data unchanged" for a week. The member's OLDEST disclosure date is
    left out when others exist: it is the one partly aged out of the shared fetch window, and
    an ageing-out is not a change.
    """
    rows = [t for t in raw_trades if isinstance(t, dict)]
    by_tx = sorted({congress_trade_identity(t) for t in rows})[-CONGRESS_HASH_MAX:]
    disclosed = sorted({str(t.get("disclosureDate") or "") for t in rows} - {""})
    stored_dates = set(disclosed[1:][-CONGRESS_MAX_GROUPS:]) if len(disclosed) > 1 else set(disclosed)
    ids = set(by_tx) | {
        congress_trade_identity(t) for t in rows
        if str(t.get("disclosureDate") or "") in stored_dates
    }
    return hashlib.sha256(
        (f"congress-v{CONGRESS_DERIVATION_VERSION}\n" + json.dumps(sorted(ids))).encode()
    ).hexdigest()


_OPEN_AMOUNT_RE = re.compile(r"^(?:over\s+)?([\d.]+)\s*\+$|^over\s+([\d.]+)$", re.IGNORECASE)


def parse_congress_amount_dollars(amount_str: str) -> float:
    """Parse FMP's congressional amount range → midpoint in DOLLARS.

    Politicians report trades in ranges (by law). FMP returns strings like
    ``"$1,001 - $15,000"``. We convert to the range midpoint — used ONLY for sorting and
    net math, never shown.

    Handles:
      - Ranges:  ``"$1,001 - $15,000"``    → ``8_000.5``
      - Open:    ``"Over $50,000,000"`` / ``"$50,000,000+"`` → ``75_000_000.0`` (1.5× base)
      - Single:  ``"100000"``               → ``100_000.0``
      - Empty / unparseable / non-finite    → ``0.0``
    """
    low, high = parse_congress_amount_bounds(amount_str)
    if high is None:
        return low * 1.5
    return (low + high) / 2


def parse_congress_amount_bounds(
    amount_str: str,
) -> Tuple[float, Optional[float]]:
    """Parse FMP's congressional amount range → ``(low, high)`` DOLLAR bounds.

    Politicians disclose trades ONLY as ranges (by law) — never an exact
    figure. Returns the honest bounds so the UI can show a range instead of
    the fabricated-precision midpoint that :func:`parse_congress_amount_dollars`
    produces (that midpoint is still used internally for sorting / net math).

      - Range:   ``"$1,001 - $15,000"``   → ``(1001.0, 15000.0)``
      - Open:    ``"Over $50,000,000"`` / ``"$50,000,000+"`` → ``(50_000_000.0, None)``
      - Single:  ``"100000"``              → ``(100_000.0, 100_000.0)``
      - Empty / unparseable / non-finite    → ``(0.0, 0.0)``
    """
    if not amount_str:
        return (0.0, 0.0)

    def _num(text: str) -> Optional[float]:
        try:
            f = float(text.strip())
        except ValueError:
            return None
        return f if math.isfinite(f) and f >= 0 else None

    # Coerce defensively: FMP normally returns a string bucket, but a stray numeric would
    # raise AttributeError and abort the WHOLE congressional rebuild.
    # "Spouse/DC Over $1,000,000" is a real House category.
    clean = re.sub(r"\s*[-–—]\s*", " - ", str(amount_str).replace("$", "").replace(",", "")).strip()
    clean = re.sub(r"^spouse/dc\s+", "", clean, flags=re.IGNORECASE)

    if " - " in clean:
        parts = clean.split(" - ")
        low, high = _num(parts[0]), _num(parts[1])
        if low is not None and high is not None:
            return (low, high) if low <= high else (high, low)
        return (0.0, 0.0)

    open_ended = _OPEN_AMOUNT_RE.match(clean)
    if open_ended:
        base = _num(open_ended.group(1) or open_ended.group(2))
        return (base, None) if base is not None else (0.0, 0.0)

    value = _num(clean)
    return (value, value) if value is not None else (0.0, 0.0)


def congress_bucket_string(low: float, high: Optional[float]) -> str:
    """A summed range as a bucket string :func:`parse_congress_amount_bounds` reads back:
    ``"$251,002 - $515,000"``, or ``"Over $50,001,001"`` when any lot is open-ended. This is
    what ``whale_trades.amount_range`` holds, and iOS shows it verbatim."""
    if high is None:
        return f"Over ${low:,.0f}"
    return f"${low:,.0f} - ${high:,.0f}"


def sum_amount_bounds(
    bounds: list,
) -> Tuple[float, Optional[float]]:
    """Sum a list of ``(low, high)`` bounds into a single summed range.

    If ANY high is ``None`` (open-ended "Over $X" bucket), the summed high is
    ``None`` too — the total is open-ended.
    """
    total_low = 0.0
    total_high: Optional[float] = 0.0
    for low, high in bounds:
        total_low += low
        if total_high is not None:
            total_high = None if high is None else total_high + high
    return (total_low, total_high)


def format_amount_short(value: float) -> str:
    """Compact dollar label with no sign: ``$8K`` / ``$1.5M`` / ``$2.34B``.

    Rolls up to the next unit when rounding would render a four-digit mantissa
    in the lower unit (999_600 → ``$1.0M``, not ``$1000K``)."""
    amt = abs(value)
    if amt >= 1_000_000_000 or round(amt / 1_000_000, 1) >= 1000:
        return f"${amt / 1_000_000_000:.2f}B"
    if amt >= 1_000_000 or round(amt / 1_000, 0) >= 1000:
        return f"${amt / 1_000_000:.1f}M"
    if amt >= 1_000:
        return f"${amt / 1_000:.0f}K"
    return f"${amt:.0f}"


def format_amount_range(low: float, high: Optional[float]) -> str:
    """Format a summed congressional dollar RANGE for display.

      - Open-ended high (``None``)  → ``"$50M+"``
      - Collapsed (``low == high``) → ``"$8K"``
      - Otherwise                   → ``"$50K – $250K"``
    """
    if high is None:
        return f"{format_amount_short(low)}+"
    if abs(high - low) < 1.0:
        return format_amount_short(low)
    return f"{format_amount_short(low)} – {format_amount_short(high)}"


_RANGE_INSIGHT_RE = re.compile(
    r"^(?:Net (buying|selling) of|(Bought|Sold)) (\S.*?) \(disclosed range\)$"
)


def congress_range_from_insights(insights: Any, net_action: Any) -> Optional[str]:
    """The disclosed range a stored congress trade group was written with, read back out of
    its own insight line (``"Bought $752K – $3.9M (disclosed range)"``; rows written before
    2026-12-19 say ``"Net buying of …"``).

    ``whale_trade_groups`` has no range column, and re-summing the stored ``whale_trades``
    gave a different figure from the line beside it whenever rows were capped, merged or
    doubled. Only the line in the group's own direction counts. None when there is none."""
    want = "SOLD" if str(net_action or "").upper() == "SOLD" else "BOUGHT"
    for line in insights if isinstance(insights, (list, tuple)) else ():
        m = _RANGE_INSIGHT_RE.match(line) if isinstance(line, str) else None
        if not m:
            continue
        word = (m.group(1) or m.group(2)).lower()
        if ("SOLD" if word in ("selling", "sold") else "BOUGHT") == want:
            return m.group(3)
    return None


#: How many names one "New positions" / "Exited" line spells out.
_NAMES_SHOWN = 3
#: Label of a name line → the trade type it lists, and its label when only the largest trades
#: of the filing are stored, so that how many it leaves out is not known.
_NAME_LINES: Dict[str, Tuple[str, str]] = {
    "New positions": ("New", "Largest new positions"),
    "Exited": ("Closed", "Largest exits"),
}


def names_line(label: str, tickers: Iterable[str]) -> str:
    """``"Exited: V, MA, UNH and 13 more"``, or all of them: ``"Exited: V, MA and UNH"``. The "and"
    tells a complete line from an older one, which stopped after three names without saying so."""
    names = list(dict.fromkeys(tickers))
    if len(names) > _NAMES_SHOWN:
        names[_NAMES_SHOWN:] = [f"{len(names) - _NAMES_SHOWN} more"]
    *head, last = names or [""]
    return f"{label}: {', '.join(head)} and {last}" if head else f"{label}: {last}"


def _text_lines(insights: Any) -> List[str]:
    lines = insights if isinstance(insights, (list, tuple)) else ()
    return [line for line in lines if isinstance(line, str)]


def complete_name_lines(insights: Any, trades: Sequence[Any], trade_count: int) -> List[str]:
    """A stored 13F group's lines, with its name lines completed: the older ones stop after
    three names without saying so ("Exited: V, MA, UNH" of sixteen).

    ``trades`` are the stored rows. When they are the whole filing, the line is written again
    from them. When they are only its largest trades, how many it leaves out is not known, and it
    says "Largest exits: …" if the rows agree that these are the largest. Every other line stays
    as it is."""
    whole = len(trades) == trade_count
    lines: List[str] = []
    for line in _text_lines(insights):
        label, _, tail = line.partition(": ")
        names = tail.split(", ")
        if label in _NAME_LINES and len(names) == _NAMES_SHOWN and not tail.endswith(" more"):
            kind, largest = _NAME_LINES[label]
            # The builder's own order (`diff_13f_quarters`), so equal amounts line up too.
            rows = sorted(
                (t for t in trades if t.trade_type == kind), key=lambda t: (-t.amount, t.ticker))
            filed = list(dict.fromkeys(t.ticker for t in rows))
            if whole and filed:
                line = names_line(label, filed)
            elif filed[:_NAMES_SHOWN] == names[:len(filed)]:
                line = f"{largest}: {tail}"
        lines.append(line)
    return lines


def without_name_lines(insights: Any) -> List[str]:
    """A politician's lines without "New positions: …" and "Exited: …". A member discloses
    trades, never what they hold, so no text says that a position was opened or closed."""
    return [line for line in _text_lines(insights) if line.partition(": ")[0] not in _NAME_LINES]


# ── 13F Institutional (shares × implied price) ─────────────────────


# Sentinel: the split and the real flow cannot be separated, so emit NOTHING.
# Distinct from "no restatement needed" (which returns prev_shares unchanged).
SPLIT_SUPPRESS = object()

#: How many tickers a single 13F diff may look up corporate actions for.
#:
#: Lives here for the reason this module exists: `hydrate_whales` and `whale_service`
#: both bound the same fan-out, and a second copy of the number is how the annual-return
#: formula drifted. Each lookup costs TWO price-series fetches (a derived split reads
#: `/full` and `/non-split-adjusted`), and `whale_service._diff_quarters` runs on a user
#: request — so an entire restated book, where every position looks like a share
#: multiple, would otherwise fan out unbounded FMP calls inside one request.
MAX_SPLIT_LOOKUPS = 25


def restate_prev_shares_for_split(
    prev_shares: float, curr_shares: float, split_ratio: float
):
    """Put the previous quarter's share count on the current basis, or suppress.

    Returns the restated ``prev_shares``, ``prev_shares`` unchanged when the ratio does
    not apply, or :data:`SPLIT_SUPPRESS` when split and real flow are inseparable.

    ONE implementation, because there were THREE and they had already drifted twice.
    ``holders_service._compute_quarter_flow`` is the most-evolved of them and is the
    behaviour encoded here.

    ``ratio_obs = curr_shares / prev_shares`` mixes the split with real trading. The
    classifier compares it against two hypotheses — H0 "the feed is already split
    adjusted" (predicts ``ratio_obs ~ 1.0``) and H1 "the feed is raw" (predicts
    ``ratio_obs ~ ratio``) — and asks which is nearer.

    ⚠️ **The midpoint test is direction-dependent.** For a forward split the count
    INFLATES so H1 sits above H0 and the test is ``>=``. For a REVERSE split (1:10 →
    ratio 0.1) the count SHRINKS, H1 sits BELOW H0, and the test must flip to ``<=``.
    Both whale paths carried the ``>=`` form unconditionally, so on any reverse-split
    quarter an ordinary ``ratio_obs ~ 1.0`` fell into the ambiguous branch — which in
    `hydrate_whales` restated and **fabricated a large BOUGHT out of nothing**, the exact
    failure this codebase has already shipped once.

    ⚠️ **Ambiguity means SUPPRESS, never restate.** `calc_13f_trade_dollars` turns a bad
    `prev_shares` into a WRONG-SIGN trade, not merely a wrong magnitude — a holder who
    bought reads as a seller. A missing bar is recoverable; a fabricated multi-million
    dollar BOUGHT that feeds an alert is not. "No bar, not garbage."
    """
    if not split_ratio or split_ratio == 1.0:
        return prev_shares
    if prev_shares <= 0 or curr_shares <= 0:
        return prev_shares

    ratio_obs = curr_shares / prev_shares

    # Clean split signature — the residual is the real flow.
    if abs(ratio_obs - split_ratio) <= 0.15 * split_ratio:
        return prev_shares * split_ratio

    midpoint = (1.0 + split_ratio) / 2.0
    jumped_toward_split = (
        ratio_obs >= midpoint if split_ratio > 1.0 else ratio_obs <= midpoint
    )
    if jumped_toward_split:
        return SPLIT_SUPPRESS

    # The count did NOT move toward the split: spinoff / ADR-ratio change / a count
    # FMP's /splits mislabels. Keep the raw diff.
    return prev_shares


#: A split this large moves the per-share price too far for a real move to hide it, so the
#: price may VETO the restatement; a smaller one (3:2) a rally can mask, so it may not.
SPLIT_VETO_RATIO = 2.0
#: "The price clearly did not move": the two quarters' implied prices within 15%.
SPLIT_VETO_FLAT = 1.15


def restate_prev_shares_confirmed(
    prev_shares: float, curr_shares: float, split_ratio: float,
    *, prev_value: float, curr_value: float,
):
    """`restate_prev_shares_for_split` for a ratio CONFIRMED inside the quarter pair, with both
    positions' values at hand — the whale diffs' rule.

    FMP's 13F share counts are raw (checked on KLAC, BKNG, CVNA), so a confirmed split always
    applies: ``prev_shares * split_ratio``. The older resolver guesses that from the share
    ratio, which real trading also moves: a holder who sold 70% through a 10:1 split read as a
    BUYER (Dalio, KLAC), and one who bought 20% through a 5:1 had the trade dropped (Mandel,
    CVNA). The implied price separates the two, because trading does not move it.

    The older resolver still answers when a price is missing, and when a ratio of 2 or more
    (or 1/2 or less) left the implied price flat — a count FMP already adjusted.

    Between the two sits a price nearer (in log terms) to "did not move" than to the split: a
    filer who reported the post-split count early (a split paid on the last session) and whose
    stock then moved, or a real holder through a big rally. Applying the split again booked a
    90% sale for a 10:1 holder who did nothing, so there only an unmoved count or a clean split
    signature is believed; the rest is suppressed.
    """
    if not split_ratio or split_ratio == 1.0 or prev_shares <= 0 or curr_shares <= 0:
        return prev_shares
    if not (math.isfinite(split_ratio) and split_ratio > 0):
        return prev_shares
    if prev_value <= 0 or curr_value <= 0:
        return restate_prev_shares_for_split(prev_shares, curr_shares, split_ratio)
    large = split_ratio >= SPLIT_VETO_RATIO or split_ratio <= 1.0 / SPLIT_VETO_RATIO
    price_ratio = (prev_value / prev_shares) / (curr_value / curr_shares)
    if large and 1.0 / SPLIT_VETO_FLAT < price_ratio < SPLIT_VETO_FLAT:
        return restate_prev_shares_for_split(prev_shares, curr_shares, split_ratio)
    if large and abs(math.log(price_ratio)) < abs(math.log(price_ratio / split_ratio)):
        restated = restate_prev_shares_for_split(prev_shares, curr_shares, split_ratio)
        if restated == prev_shares and abs(curr_shares / prev_shares - 1.0) > 0.15:
            return SPLIT_SUPPRESS
        return restated
    return prev_shares * split_ratio


def is_implausible_share_flow(shares_change: float, curr_shares: float) -> bool:
    """Magnitude backstop, ported from ``holders_service._compute_quarter_flow``.

    A quarterly net change cannot plausibly exceed ~half the shares HELD. Anything at or
    above that is a corporate action or a data artifact, not flow. This catches a bad
    restatement regardless of which branch produced it — a backstop that does not depend
    on classifying the split correctly in the first place.
    """
    if curr_shares <= 0:
        return False
    if not math.isfinite(shares_change) or not math.isfinite(curr_shares):
        return True
    return abs(shares_change) >= 0.5 * curr_shares


def calc_13f_trade_dollars(
    curr_shares: float,
    curr_value: float,
    prev_shares: float,
    prev_value: float,
    min_amount: float = 1_000.0,
) -> Tuple[Optional[str], float]:
    """Compute institutional trade action + dollar size between two quarters.

    Uses ``shares_change × implied_price`` to strip out stock-price
    appreciation — otherwise a holder who sold shares during a rally could
    appear to have "bought" because their position's dollar value grew.

    Same formula as ``_build_institutional_activities`` in holders_service,
    so alert amounts match what the Ticker Holders tab shows.

    Returns ``(action, amount)``:
      - ``action``: ``"BOUGHT"`` | ``"SOLD"`` | ``None`` (below threshold)
      - ``amount``: absolute dollar value (always positive when non-None)
    """
    shares_change = curr_shares - prev_shares

    # Prefer the current quarter's implied price; fall back to prev
    # (useful for "Closed" positions where curr is zero/empty).
    implied_price = 0.0
    if curr_shares > 0 and curr_value > 0:
        implied_price = curr_value / curr_shares
    elif prev_shares > 0 and prev_value > 0:
        implied_price = prev_value / prev_shares

    if implied_price <= 0:
        return (None, 0.0)

    amount = abs(shares_change) * implied_price

    if amount < min_amount:
        return (None, 0.0)

    # A share count that did not move is not a trade in either direction. Reachable only
    # where `min_amount == 0.0` — which is exactly `holders_service`'s Recent Activities
    # call — so a perfect-wash quarter was rendered as a SALE of $0.
    if shares_change == 0:
        return (None, 0.0)

    action = "BOUGHT" if shares_change > 0 else "SOLD"
    return (action, amount)


# ── 13F share positions: the ONE input both quarter diffs read ─────
#
# FMP's `institutional-ownership/extract` returns one row per 13F information-table entry,
# so one stock can arrive as several rows:
#   * put / call rows (`putCallShare`) carrying the UNDERLYING's symbol, share count and
#     notional value — an option position, not shares the fund owns;
#   * a principal-amount line (`sharesType` PRN: a convertible or bond);
#   * the same CUSIP once per manager / investment discretion (a multi-manager filer lists
#     one stock under several managers);
#   * a 13F-HR/A amendment's rows next to the original filing's.
# Both 13F diff writers (`whale_service._diff_quarters`, `hydrate_whales._diff_quarters`)
# keyed these by symbol with the LAST row winning, so a fund's put position — or one
# manager's slice — overwrote the stock's own share count, and the quarter's "trade" was the
# difference between two unrelated rows. That fed `whale_trades`, the whale profiles' trade
# cards and the Home Whale Accumulation card. Read the extract the way
# `trillion_club.builder.normalize_rows` does instead, with one deliberate difference: a
# MISSING `sharesType` is kept (older rows and the diff fixtures carry none, and dropping
# them would turn every such position into an exit).
#
# The HOLDINGS read the same positions (`thirteen_f_holdings`; owner decision 2026-10-09).
# Both holdings builders used to sum EVERY row per symbol, and a 13F reports an option at
# the value of its UNDERLYING shares — so a put (a bet against the stock) showed as a large
# long "holding", and an options-heavy book's "13F Equity Portfolio" figure, allocations,
# change_percent, AI summaries and trade weights were mostly option notional. Measured with
# `scripts/measure_13f_option_notional.py`.

# Bumped whenever the 13F DERIVATION — the diff, and since v3 the holdings — gives a
# different answer for the SAME raw filing. It is folded into `thirteen_f_raw_hash`, which
# the nightly hydrator compares with the stored snapshot's to decide "already derived", so
# a bump re-derives every fund's latest quarter once, in the next sweep, with no manual step.
#   v2 (2026-10-09): option / principal rows dropped, per-manager rows summed, the latest
#                    accession replaces a position (`thirteen_f_share_positions`).
#   v3 (2026-10-09): holdings, the portfolio value, change_percent and the diffs' allocation
#                    denominators read those share positions too (`thirteen_f_holdings`).
#   v4 (2026-10-09): a quarter is diffed ONLY with the adjacent previous quarter; a gap or a
#                    first filing writes no trades (`select_13f_comparison`), and the
#                    comparison basis + the previous positions join the hash.
#   v5 (2026-12-10): the sector donut + the sector words in the summaries read the SHARE
#                    holdings' company-profile sectors (`sectors_from_holdings`), not FMP's
#                    holder-industry-breakdown, which counts option notional (Scion's PLTR /
#                    NVDA puts drew "Technology 79.5%" over a MOH / LULU / SLM stock book).
#   v6 (2026-12-19): one shared diff (`_whale_13f_diff`). A confirmed split is restated from
#                    the implied price, split suspects are ranked by dollars and fail closed
#                    over the cap; a renamed or lost symbol is carried by CUSIP; issuer names;
#                    behaviour and insight text from dollars, not counts; a broad fund is
#                    never a sector; US tickers for US-listed foreign issuers.
#   v7 (2026-12-19): the one-line summary claims "heavy" / "significant" by dollars over the
#                    book, never by the number of trades.
THIRTEEN_F_DIFF_VERSION = 7

#: The US ticker of a 13F security FMP files under a foreign listing's symbol, or under none.
#: Keyed by CUSIP and REVIEWED by hand, never derived: "TOTB.DE" is TTE, and stripping a
#: suffix would guess. A wrong CUSIP here only means the row keeps FMP's own symbol.
THIRTEEN_F_US_TICKER_BY_CUSIP: Dict[str, str] = {
    "89151E109": "TTE",    # TotalEnergies ADR, until 2025-12-08 (FMP: TOTB.DE)
    "F92124100": "TTE",    # TotalEnergies ordinary shares on the NYSE since 2025-12-08
    "89679M104": "TFPM",   # Triple Flag Precious Metals (FMP: TFPM.TO)
    "48581R205": "KSPI",   # Kaspi.kz ADS (FMP: KKS.F)
    "064058100": "BK",     # Bank of New York Mellon (FMP: no symbol in 2026-Q3)
}
#: A listing suffix: ".TO", ".DE", ".F", ".L". A US class share is "BRK-B" / "BRK.B".
_FOREIGN_SYMBOL_RE = re.compile(r"\.(?!(?:A|B|C|K)$)[A-Z]{1,4}$")
_foreign_13f_symbols_logged: Set[str] = set()


def _finite_or_zero(value: Any) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return 0.0
    return f if math.isfinite(f) else 0.0


#: A line of a position worth less than this hides no trade, whatever it leaves out.
_GAP_MIN_DOLLARS = 1_000.0


def _13f_row_gaps(row: Mapping[str, Any]) -> Set[str]:
    """What a share row does NOT say: ``"shares"`` and / or ``"value"``. A field that is
    missing, not a number or negative; and a zero beside a positive other one. Zero shares
    worth zero is an empty line, and says so; a line served at under $1,000 is no gap ($344
    of SPY without a count is half a share)."""
    def _read(*keys: str) -> Optional[float]:
        given = [row.get(k) for k in keys if row.get(k) is not None]
        raw = next((g for g in given if g), given[0] if given else None)
        try:
            number = float(raw)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) and number >= 0 else None

    shares, value = _read("sharesNumber", "shares"), _read("value")
    gaps: Set[str] = set()
    if (shares is None or (shares == 0 and value)) and not 0 < (value or 0) < _GAP_MIN_DOLLARS:
        gaps.add("shares")
    if value is None or (value == 0 and shares):
        gaps.add("value")
    return gaps


def is_13f_non_share_row(row: Mapping[str, Any]) -> bool:
    """True for an explicit put/call row or an explicit non-``SH`` (``PRN``) row.

    A missing ``putCallShare`` / ``sharesType`` is NOT evidence of either: it is read as a
    share row, exactly as before this rule existed."""
    put_call = str(row.get("putCallShare") or "").strip().lower()
    if put_call in ("put", "call"):
        return True
    shares_type = str(row.get("sharesType") or "").strip().upper()
    return bool(shares_type) and shares_type != "SH"


def thirteen_f_row_symbol(row: Mapping[str, Any]) -> str:
    """The ticker of one extract row, upper-cased; ``""`` when it has none.

    FMP's ``symbol`` (else the legacy ``tickercusip``), except that a missing or a
    foreign-listing symbol is answered from `THIRTEEN_F_US_TICKER_BY_CUSIP` when the row's
    CUSIP is in it. A foreign symbol the table does not know is kept and logged once."""
    from app.services.trillion_club.rules import normalize_cusip

    sym = str(row.get("symbol") or row.get("tickercusip") or "").strip().upper()
    if sym == "--":
        sym = ""
    foreign = bool(sym) and _FOREIGN_SYMBOL_RE.search(sym) is not None
    if sym and not foreign:
        return sym
    cusip = normalize_cusip(row.get("securityCusip"))
    mapped = THIRTEEN_F_US_TICKER_BY_CUSIP.get(cusip or "")
    if mapped:
        return mapped
    if foreign and sym not in _foreign_13f_symbols_logged:
        _foreign_13f_symbols_logged.add(sym)
        logger.info(
            "13F: %s (cusip=%s, %s) is filed under a foreign listing's symbol and is not in "
            "THIRTEEN_F_US_TICKER_BY_CUSIP — kept as is", sym, cusip, row.get("nameOfIssuer"),
        )
    return sym


def _thirteen_f_row_name(row: Mapping[str, Any], sym: str) -> str:
    """The issuer name an extract row carries (``nameOfIssuer`` is FMP's real field), else
    the symbol."""
    for key in ("nameOfIssuer", "securityName", "companyName"):
        name = row.get(key)
        if isinstance(name, str) and name.strip():
            return name.strip()
    return sym


def thirteen_f_share_positions(
    raw: Any, *, gaps: Optional[Dict[str, Set[str]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """``{SYMBOL: {"symbol", "name", "value", "shares"}}`` — one filing's SHARE positions.

    * a non-dict row, or one with no symbol (`thirteen_f_row_symbol`), is skipped, as the
      diffs always did;
    * an explicit Put/Call or non-``SH`` row is skipped (``is_13f_non_share_row``);
    * within one accession, rows for the same position (its CUSIP, else its symbol) are
      SUMMED — one row per manager / discretion;
    * across accessions the LATEST accession wins per position (a 13F-HR/A restates it).
      Accessions come from ``link`` / ``finalLink``; rows without one share a group keyed
      by ``filingDate``, ordered oldest first;
    * positions are then summed per symbol (two CUSIPs can resolve to one ticker).

    ``value`` and ``shares`` coerce NaN / Inf / garbage to 0 (the diffs' ``_finite_float``
    rule); ``shares`` is an ``int``; ``name`` is the issuer's (`_thirteen_f_row_name`), else
    the symbol. Never raises on a malformed row.

    ``gaps`` (out-parameter) receives ``{SYMBOL: {"shares", "value"}}`` for a position of
    which ANY counted row lacks one (`_13f_row_gaps`): one manager's line without its share
    count makes the sum too small, which the figures alone cannot show.
    """
    # Imported here, not at module top: `trillion_club.rules` is pure and light, but this
    # module is imported by nearly every whale/holders path and must stay cycle-free.
    from app.services.trillion_club.rules import accession_from_link, normalize_cusip

    groups: Dict[str, Dict[str, Dict[str, Any]]] = {}
    order: Dict[str, Tuple[str, str, str]] = {}
    for r in raw if isinstance(raw, (list, tuple)) else ():
        if not isinstance(r, dict):
            continue
        if is_13f_non_share_row(r):
            continue
        sym = thirteen_f_row_symbol(r)
        if not sym:
            continue
        accession = accession_from_link(r.get("link")) or accession_from_link(r.get("finalLink"))
        filed = str(r.get("filingDate") or "")[:10]
        key = accession or f"~unknown:{filed}"
        rank = (filed, str(r.get("acceptedDate") or ""), accession or "")
        order[key] = rank if key not in order else min(order[key], rank)
        position = normalize_cusip(r.get("securityCusip")) or f"sym:{sym}"
        value = _finite_or_zero(r.get("value"))
        shares = _finite_or_zero(r.get("sharesNumber") or r.get("shares"))
        bucket = groups.setdefault(key, {})
        seen = bucket.get(position)
        if seen is None:
            bucket[position] = {
                "symbol": sym,
                "name": _thirteen_f_row_name(r, sym),
                "value": value,
                "shares": shares,
                "gaps": set(), "unpriced": 0.0, "priced": (0.0, 0.0),
            }
        else:
            seen["value"] += value
            seen["shares"] += shares
            if seen["name"] == sym:
                # A later row may carry the issuer name the first one lacked.
                seen["name"] = _thirteen_f_row_name(r, sym)
        pos, missing = bucket[position], _13f_row_gaps(r)
        pos["gaps"] |= missing
        if "value" in missing:
            pos["unpriced"] += shares
        elif shares > 0:
            pos["priced"] = (pos["priced"][0] + shares, pos["priced"][1] + value)

    latest: Dict[str, Dict[str, Any]] = {}
    for key in sorted(order, key=lambda k: order[k]):   # oldest first: a later accession overwrites
        latest.update(groups[key])

    out: Dict[str, Dict[str, Any]] = {}
    unread: Dict[str, List[Any]] = {}       # symbol (two CUSIPs can be one) -> gaps and their size
    for pos in latest.values():
        size = unread.setdefault(pos["symbol"], [set(), 0.0, 0.0, 0.0])
        size[0] |= pos.pop("gaps")
        for i, amount in enumerate((pos.pop("unpriced"), *pos.pop("priced")), 1):
            size[i] += amount
        cur = out.get(pos["symbol"])
        if cur is None:
            out[pos["symbol"]] = dict(pos)
        else:
            cur["value"] += pos["value"]
            cur["shares"] += pos["shares"]
    for pos in out.values():
        pos["shares"] = int(pos["shares"])
    for sym, (missing, unpriced, priced_shares, priced_value) in unread.items():
        if priced_shares and unpriced * priced_value / priced_shares < _GAP_MIN_DOLLARS:
            missing.discard("value")          # three shares at $0 beside a million: rounding
        if missing and gaps is not None:
            gaps.setdefault(sym, set()).update(missing)
    return out


def thirteen_f_holdings(raw: Any) -> List[Dict[str, Any]]:
    """One 13F filing's HOLDINGS: its share positions (`thirteen_f_share_positions`) with a
    positive value, one row per symbol, largest first (ties by ticker).

    Each row: ``ticker``, ``company_name``, ``logo_url`` (None — enrichment fills it),
    ``value``, ``shares``, ``allocation`` (% of the SHARE book, 2 dp) and ``change_percent``
    (0.0 — each writer sets it against the previous quarter). ``[]`` when no position has a
    positive value. Put/call and non-``SH`` rows are never part of a holding, its value or
    any allocation denominator; one row per symbol keeps `whale_holdings`' UNIQUE(whale_id,
    ticker), and a position cannot go negative, so allocation stays inside its 0..100 CHECK.
    Both holdings builders (`whale_service._build_holdings`,
    `hydrate_whales._build_13f_holdings`) return exactly this.
    """
    positions = [p for p in thirteen_f_share_positions(raw).values() if p["value"] > 0]
    total = sum(p["value"] for p in positions)
    if total <= 0:
        return []
    holdings = [
        {
            "ticker": p["symbol"],
            "company_name": p["name"],
            "logo_url": None,
            "value": p["value"],
            "shares": p["shares"],
            "allocation": round(p["value"] / total * 100, 2),
            "change_percent": 0.0,
        }
        for p in positions
    ]
    holdings.sort(key=lambda h: (-h["value"], h["ticker"]))
    return holdings


def thirteen_f_book_value(positions: Mapping[str, Mapping[str, Any]]) -> float:
    """The allocation denominator for a ``thirteen_f_share_positions`` map: the sum of its
    POSITIVE positions — the same total `thirteen_f_holdings` divides by, so a diff's
    ``previous_allocation`` / ``new_allocation`` match the holdings' allocations."""
    return sum(p["value"] for p in positions.values() if p["value"] > 0)


def thirteen_f_share_rows(raw: Any) -> List[Dict[str, Any]]:
    """``thirteen_f_share_positions`` as a row list (``symbol`` / ``value`` / ``shares``) for
    the split resolver (`thirteen_f_splits.resolve_13f_split_adjustments`), which must pick
    its split SUSPECTS from the same positions the diff then restates — a put row or one
    manager's slice would otherwise decide which tickers get a split lookup."""
    return list(thirteen_f_share_positions(raw).values())


def thirteen_f_raw_hash(
    raw: Any, *, basis: Optional[str] = None, previous_raw: Any = None,
) -> str:
    """The 13F snapshot's ``raw_hash``: the raw extract AND ``THIRTEEN_F_DIFF_VERSION`` —
    plus, from the writers, what the quarter was compared WITH.

    Both 13F writers stamp it; the hydrator skips a quarter whose stored hash is equal.
    Folding the version in is what makes a diff fix reach rows that were already derived.
    ``basis`` (``ThirteenFComparison.basis``) and the previous quarter's share positions
    make it re-derive when the comparison changes under an unchanged extract: FMP listing
    the adjacent quarter later (a confidential book disclosed, a late filing), or a
    13F-HR/A restating the previous quarter. The positions, not the raw rows, so FMP's row
    order and fields the diff never reads cannot churn the hash; values are whole dollars
    (float sums can differ in the last bit by row order, and the diff's floor is $1,000)."""
    payload = json.dumps(raw, sort_keys=True, default=str)
    head = f"13f-diff-v{THIRTEEN_F_DIFF_VERSION}"
    if basis is not None or previous_raw is not None:
        gaps: Dict[str, Set[str]] = {}
        prev = sorted(
            (sym, int(p["shares"]), round(p["value"]))
            for sym, p in thirteen_f_share_positions(previous_raw, gaps=gaps).items()
        )
        head += f"\nbasis={basis or ''}\nprevious={json.dumps(prev)}"
        if gaps:      # a row FMP later completes or removes may leave the sums as they were
            head += f"\ngaps={json.dumps(sorted((s, sorted(g)) for s, g in gaps.items()))}"
    return hashlib.sha256(f"{head}\n{payload}".encode()).hexdigest()


# ── 13F comparison: which quarter the latest filing is diffed WITH ──────────────────────
#
# A 13F is diffed ONLY with the ADJACENT previous quarter — the rule the Trillion-Dollar
# Club builder already follows (`diff_13f_positions(comparison=...)`). Both whale writers
# used `whale_service._find_previous_quarter`, which returned the most recent EARLIER entry
# of FMP's `institutional-ownership/dates` list, so a quarter missing from that list booked
# every share change across the hole as trades of the latest quarter. Found 2026-10-09:
# Norges Bank files its Q1 and Q3 books under SEC confidential treatment
# (`isConfidentialOmitted`, a near-empty public table) and discloses each about a year later
# in a 13F-HR/A, so FMP lists neither while the Q2 / Q4 filing after it is the latest —
# 2026-Q2 was diffed with 2025-Q4 and six months of changes went out as Q2 trades, pushes
# and Home-card "adds". Owner decision 2026-10-09 (option A): a quarter with no adjacent
# previous quarter on file — a gap, or a first filing — writes NO trades; its holdings are
# shown, change_percent is not compared, and the summaries say so
# (`uncompared_13f_behavior` / `uncompared_13f_sentiment`). Measured with
# `scripts/measure_13f_quarter_gaps.py` (1 of 45 registry filers on 2026-10-09).

_QUARTER_END_MMDD = {1: "03-31", 2: "06-30", 3: "09-30", 4: "12-31"}


def _previous_quarter(yq: Tuple[int, int]) -> Tuple[int, int]:
    year, quarter = yq
    return (year - 1, 4) if quarter == 1 else (year, quarter - 1)


def _period_label(yq: Tuple[int, int]) -> str:
    return f"{yq[0]}-Q{yq[1]}"


def _quarter_end(yq: Tuple[int, int]) -> date:
    month, day = (int(x) for x in _QUARTER_END_MMDD[yq[1]].split("-"))
    return date(yq[0], month, day)


def thirteen_f_dates_row_quarter(row: Any) -> Optional[Tuple[Tuple[int, int], str]]:
    """One ``institutional-ownership/dates`` row → ``((year, quarter), date)``, or None.

    ``year`` / ``quarter`` are FMP's own fields; a row missing them falls back to its
    ``date`` (``YYYY-MM-DD``, the quarter END). The writers used to default a missing
    quarter to 1 — a quarter nobody filed. ``date`` becomes the trade group's ``date`` (its
    key, compared as ``YYYY-MM-DD`` text by its readers), so it is returned in exactly that
    form — ``""`` when the row has none or it does not parse (``fromisoformat`` also takes
    ``20260630``, which would sort apart from every dashed key). A bool is not a number
    here. Never raises."""
    if not isinstance(row, Mapping):
        return None
    parsed_date = _parse_iso_date(str(row.get("date") or "").strip()[:10])
    filed = parsed_date.date().isoformat() if parsed_date is not None else ""
    y, q = row.get("year"), row.get("quarter")
    yq: Optional[Tuple[int, int]] = None
    if not isinstance(y, bool) and not isinstance(q, bool):
        try:
            yq = (int(y), int(q))
        except (TypeError, ValueError, OverflowError):
            yq = None
    if yq is None or yq[1] not in (1, 2, 3, 4) or not 1900 <= yq[0] <= 9998:
        if parsed_date is None or not 1900 <= parsed_date.year <= 9998:
            return None
        yq = (parsed_date.year, (parsed_date.month - 1) // 3 + 1)
    return yq, filed


@dataclass(frozen=True)
class ThirteenFComparison:
    """What a 13F filer's latest quarter is compared with (`select_13f_comparison`)."""

    latest: Tuple[int, int]                 # the newest quarter FMP lists
    latest_date: str                        # its listed `date`, else the quarter's last day
    comparison: str                         # COMPARISON_QUARTER | _GAP | _FIRST_FILING
    previous: Optional[Tuple[int, int]]     # the ADJACENT quarter; set only for _QUARTER
    older: Optional[Tuple[int, int]]        # the newest listed quarter before `latest`
    skipped_rows: int = 0                   # dates rows with no usable quarter
    unread_rows: int = 0                    # those of them naming no quarter at all

    @property
    def compared(self) -> bool:
        return self.comparison == COMPARISON_QUARTER

    @property
    def period(self) -> str:
        """``"2026-Q2"`` — the `whale_filing_snapshots.filing_period` of the latest quarter."""
        return _period_label(self.latest)

    @property
    def adjacent(self) -> Tuple[int, int]:
        """The quarter before ``latest``, listed or not."""
        return _previous_quarter(self.latest)

    @property
    def basis(self) -> str:
        """What the derivation compared with, for `thirteen_f_raw_hash`: the hash changes
        when FMP lists the adjacent quarter later, or a first filing gains an older one."""
        if self.comparison == COMPARISON_QUARTER and self.previous is not None:
            return f"{COMPARISON_QUARTER}:{_period_label(self.previous)}"
        return self.comparison


#: A filer whose earlier 13Fs are not its full book → the first quarter that is. Pershing Square's
#: holdings moved to this CIK for 2026-Q2; until then it reported Howard Hughes alone, so comparing
#: across the hand-over reads the whole portfolio as new positions.
THIRTEEN_F_FIRST_FULL_BOOK: Mapping[str, Tuple[int, int]] = {"0002026053": (2026, 2)}
#: Who filed that book before. Read for the annual return (`annual_return_13f`)
#: and for re-deriving the quarters before the hand-over (`--rederive-13f`).
#: The marketing engine's table, read from the other side, is `THIRTEEN_F_SUCCESSORS`.
THIRTEEN_F_PREDECESSOR: Mapping[str, str] = {"0002026053": "0001336528"}


def thirteen_f_predecessor(cik: Any) -> Optional[str]:
    return THIRTEEN_F_PREDECESSOR.get(str(cik or "").strip().zfill(10))


def full_book_13f_dates(cik: Any, filing_dates: Any) -> Any:
    """``filing_dates`` without the quarters before the filer's first full book
    (`THIRTEEN_F_FIRST_FULL_BOOK`). Rows that name no quarter stay: the selection counts them."""
    since = THIRTEEN_F_FIRST_FULL_BOOK.get(str(cik or "").strip().zfill(10))
    if since is None or not isinstance(filing_dates, (list, tuple)):
        return filing_dates
    return [row for row in filing_dates
            if (parsed := thirteen_f_dates_row_quarter(row)) is None or parsed[0] >= since]


def select_13f_comparison(
    filing_dates: Any, *, today: Optional[date] = None,
) -> Optional[ThirteenFComparison]:
    """Decide a filer's latest 13F quarter and what it is compared with, from FMP's
    ``institutional-ownership/dates`` list. ``None`` when no row names a usable quarter.

    * ``latest`` is the NEWEST listed quarter — never ``dates[0]`` on trust (the writers
      used to take the list order as given). A quarter that has not ENDED by ``today``
      (UTC) is skipped as unusable: no 13F can describe it, and under "newest wins" one
      such row would otherwise stand in for the real latest filing;
    * ``quarter`` when the ADJACENT previous quarter is listed — the only comparison that
      may produce trades;
    * ``gap`` when only older quarters are listed, ``first_filing`` when none is: both mean
      NOT COMPARED (no trades, no change_percent), exactly as `diff_13f_positions` reads
      them. Rows repeating a quarter keep the first listed ``date``.
    """
    today = today or datetime.now(timezone.utc).date()
    listed: Dict[Tuple[int, int], str] = {}
    skipped = unread = 0
    for row in filing_dates if isinstance(filing_dates, (list, tuple)) else ():
        parsed = thirteen_f_dates_row_quarter(row)
        unread += parsed is None
        if parsed is None or _quarter_end(parsed[0]) > today:
            skipped += 1
            continue
        yq, filed = parsed
        if not listed.get(yq):
            listed[yq] = filed
    if not listed:
        return None
    latest = max(listed)
    adjacent = _previous_quarter(latest)
    older = max((yq for yq in listed if yq < latest), default=None)
    if adjacent in listed:
        comparison, previous = COMPARISON_QUARTER, adjacent
    else:
        comparison = COMPARISON_GAP if older is not None else COMPARISON_FIRST_FILING
        previous = None
    latest_date = listed[latest] or f"{latest[0]}-{_QUARTER_END_MMDD[latest[1]]}"
    return ThirteenFComparison(
        latest=latest, latest_date=latest_date, comparison=comparison,
        previous=previous, older=older, skipped_rows=skipped, unread_rows=unread,
    )


def uncompared_13f_note(selection: ThirteenFComparison) -> str:
    """Why a quarter's changes are not shown — the clause both writers' summaries end on."""
    if selection.comparison == COMPARISON_GAP:
        missing = filing_period_display(_period_label(selection.adjacent))
        return f"no 13F holdings are on file for {missing}, the quarter before"
    return "this is the first 13F on file"


# ── Sector exposure from the SHARE holdings ──────────────────────────────────
#
# The Sector Exposure donut used to be FMP's `institutional-ownership/holder-industry-
# breakdown`, which weights a 13F's put/call rows at their UNDERLYING's notional — the very
# rows the holdings stopped counting on 2026-10-09 (`thirteen_f_holdings`). Scion's Q3 2025
# book is MOH / LULU / SLM stock, yet its donut read "Technology 79.5%" from PLTR and NVDA
# PUTS (bets AGAINST technology), and the AI summary repeated it. The donut is the free
# preview of every whale profile, so every user saw it.
#
# Now the donut is the holdings' own weights, bucketed by each ticker's company-profile
# sector. Three rules keep it honest:
#   1. A slice is only ever a sector some holding's PROFILE named. An ETF / fund, a
#      placeholder ("N/A", ""), an unknown label or a holding with no ticker is "Other" —
#      never guessed.
#   2. Only the holdings covering ``SECTOR_CLASSIFY_COVERAGE_PCT`` of the book are looked up
#      (the "prefix"); the long tail of a 6,000-line quant book goes to "Other" on purpose,
#      which bounds the profile calls without moving the picture.
#   3. A PREFIX ticker whose lookup FAILED is "unresolved". Above
#      ``SECTOR_UNRESOLVED_MAX_PCT`` of the book the caller publishes NO donut (``[]`` —
#      iOS "No sector data available") and leaves the snapshot hash-less so it is
#      re-derived: a missing donut, never a wrong one.

SECTOR_COLORS: Dict[str, str] = {
    "Technology": "3B82F6",
    "Financial Services": "22C55E",
    "Healthcare": "EF4444",
    "Energy": "F97316",
    "Consumer Cyclical": "8B5CF6",
    "Industrials": "6366F1",
    "Communication Services": "EC4899",
    "Consumer Defensive": "14B8A6",
    "Real Estate": "F59E0B",
    "Utilities": "6B7280",
    "Basic Materials": "A78BFA",
}
DEFAULT_SECTOR_COLOR = "6B7280"
SECTOR_OTHER = "Other"

SECTOR_CLASSIFY_COVERAGE_PCT = 98.0
SECTOR_UNRESOLVED_MAX_PCT = 5.0

_unknown_sector_labels_logged: Set[str] = set()


def profile_sector(profile: Any) -> Optional[str]:
    """The donut sector for one company profile, or ``None`` when there is no profile.

    Accepts both shapes stored in ``company_profile_cache`` (FMP's raw profile and the
    Overview's formatted row, whose empty sector is the literal "N/A"). An ETF or fund has
    no single sector, so it is "Other"; so is a placeholder or a label outside
    ``SECTOR_COLORS`` (logged once per label, so a renamed FMP sector is noticed)."""
    if not isinstance(profile, Mapping):
        return None
    if profile.get("isEtf") is True or profile.get("isFund") is True:
        return SECTOR_OTHER
    raw = profile.get("sector")
    # Imported here: a pure helper module, kept off this module's import-time graph.
    from app.services._classification_common import is_placeholder_text
    if is_placeholder_text(raw):
        return SECTOR_OTHER
    label = str(raw).strip()
    if label in SECTOR_COLORS:
        return label
    if label not in _unknown_sector_labels_logged:
        _unknown_sector_labels_logged.add(label)
        logger.info("sector: profile sector %r is not a donut sector — bucketed as Other", label)
    return SECTOR_OTHER


def has_fund_flags(profile: Any) -> bool:
    """Does this company profile SAY whether it is a fund?

    A `company_profile_cache` row written before the fund flags were copied has neither
    ``isEtf`` nor ``isFund``, and FMP's sector for a fund is "Financial Services" — so SPY read
    as a bank (11 of the 18.5 points of Dalio's "Financial Services"). Both sector readers
    treat such a row as a miss and ask FMP, falling back to it only when FMP does not answer.
    Not in `profile_sector`, which also reads raw FMP profiles."""
    return isinstance(profile, Mapping) and (
        isinstance(profile.get("isEtf"), bool) or isinstance(profile.get("isFund"), bool)
    )


def _holding_weight(h: Mapping[str, Any]) -> float:
    w = _finite_or_zero(h.get("allocation"))
    return w if w > 0 else 0.0


def sector_classify_prefix(
    holdings: Sequence[Mapping[str, Any]],
    coverage: float = SECTOR_CLASSIFY_COVERAGE_PCT,
) -> List[str]:
    """Tickers worth classifying: largest allocation first (ties by ticker), until the
    running allocation reaches ``coverage`` % of the book. Rows without a ticker or a
    positive allocation are skipped (they are "Other" either way)."""
    rows = [
        (str(h.get("ticker")).strip(), _holding_weight(h))
        for h in holdings
        if isinstance(h, Mapping) and h.get("ticker") and str(h.get("ticker")).strip()
    ]
    rows = [r for r in rows if r[1] > 0]
    rows.sort(key=lambda r: (-r[1], r[0]))
    out: List[str] = []
    seen: Set[str] = set()
    running = 0.0
    for ticker, weight in rows:
        if running >= coverage:
            break
        if ticker in seen:
            continue
        seen.add(ticker)
        out.append(ticker)
        running += weight
    return out


def sectors_from_holdings(
    holdings: Sequence[Mapping[str, Any]],
    sector_by_ticker: Mapping[str, Optional[str]],
    prefix: Sequence[str],
) -> Tuple[List[Dict[str, Any]], float]:
    """The donut for a set of holdings, and the % of the book whose sector is UNRESOLVED.

    ``sector_by_ticker`` maps a ticker to its donut sector (`profile_sector`), or to
    ``None`` when its lookup FAILED. A holding with no ticker, a tail ticker (not in
    ``prefix``) and a ticker with no entry at all are "Other" and resolved; a PREFIX ticker
    mapped to ``None`` is "Other" AND counts toward the unresolved %. Slices: named sectors
    by weight (ties by name), "Other" last; summed unrounded, rounded to 1 dp, 0..100.
    ``([], 0.0)`` when no holding has a positive allocation."""
    in_prefix = set(prefix)
    accum: Dict[str, float] = {}
    unresolved = 0.0
    for h in holdings:
        if not isinstance(h, Mapping):
            continue
        weight = _holding_weight(h)
        if weight <= 0:
            continue
        ticker = str(h.get("ticker") or "").strip()
        sector = SECTOR_OTHER
        if ticker and ticker in sector_by_ticker:
            resolved = sector_by_ticker[ticker]
            if resolved is None:
                if ticker in in_prefix:
                    unresolved += weight
            else:
                sector = resolved if resolved in SECTOR_COLORS else SECTOR_OTHER
        accum[sector] = accum.get(sector, 0.0) + weight
    if not accum:
        return [], 0.0

    def _slice(name: str, weight: float) -> Dict[str, Any]:
        return {
            "name": name,
            "allocation": max(0.0, min(100.0, round(weight, 1))),
            "color_hex": SECTOR_COLORS.get(name, DEFAULT_SECTOR_COLOR),
        }

    named = sorted(
        ((n, w) for n, w in accum.items() if n != SECTOR_OTHER),
        key=lambda nw: (-nw[1], nw[0]),
    )
    out = [_slice(n, w) for n, w in named]
    if accum.get(SECTOR_OTHER, 0.0) > 0:
        out.append(_slice(SECTOR_OTHER, accum[SECTOR_OTHER]))
    return out, round(unresolved, 4)


def top_named_sectors(sectors: Any, n: int = 3) -> List[str]:
    """The first ``n`` sector names of a donut, never "Other" — every summary sentence that
    names a sector reads this, so a book that is mostly ETFs never "concentrates in Other"."""
    out: List[str] = []
    if not isinstance(sectors, (list, tuple)):
        return out
    for s in sectors:
        if not isinstance(s, Mapping):
            continue
        name = str(s.get("name") or "").strip()
        if not name or name == SECTOR_OTHER or name in out:
            continue
        out.append(name)
        if len(out) >= n:
            break
    return out


#: Stamped beside ``holding["sector"]``. 2 (2026-12-19): the sector comes from a profile
#: that says whether it is a fund (`has_fund_flags`).
SECTOR_STAMP_VERSION = 2


def unconfirmed_sector(label: Optional[str]) -> Optional[str]:
    """The sector of a stored profile that does not say whether it is a fund, when FMP could
    not be asked: None for "Financial Services", which is what FMP calls SPY too. Accepted, it
    was stamped as checked and stayed for the quarter (a fund with 60% in SPY read as a bank)."""
    return None if label == "Financial Services" else label


def carried_sector_map(holdings: Any) -> Dict[str, str]:
    """``{ticker: sector}`` stamped on a stored snapshot's holdings by an earlier derivation
    (``holding["sector"]``) — reused so a re-derive of the same book costs no lookups.

    An older stamp (no current ``sector_v``) is reused unless it says "Financial Services":
    that is the sector FMP gives every fund, so it may be SPY or IWM mislabelled, and
    carrying it would copy the mistake into every later derivation."""
    out: Dict[str, str] = {}
    if not isinstance(holdings, list):
        return out
    for h in holdings:
        if not isinstance(h, Mapping):
            continue
        ticker = str(h.get("ticker") or "").strip()
        sector = h.get("sector")
        if ticker and isinstance(sector, str) and sector.strip():
            label = sector.strip()
            if label == "Financial Services" and h.get("sector_v") != SECTOR_STAMP_VERSION:
                continue
            out[ticker] = label if label in SECTOR_COLORS else SECTOR_OTHER
    return out


def stamp_holding_sectors(
    holdings: List[Dict[str, Any]], sector_by_ticker: Mapping[str, Optional[str]],
) -> None:
    """Write each RESOLVED sector onto its holding (``holding["sector"]``) for the next
    derivation's `carried_sector_map`. An unresolved ticker carries none."""
    for h in holdings:
        if not isinstance(h, dict):
            continue
        sector = sector_by_ticker.get(str(h.get("ticker") or "").strip())
        if isinstance(sector, str) and sector:
            h["sector"] = sector
            h["sector_v"] = SECTOR_STAMP_VERSION


def uncompared_13f_behavior(sectors: Sequence[Mapping[str, Any]]) -> Dict[str, str]:
    """``behavior_summary`` for a quarter that was NOT compared with the one before.

    iOS renders "This whale is currently <action> <primaryFocus> and <secondaryAction>
    <secondaryFocus>". The no-trades text ("Holding existing positions and Maintaining
    portfolio allocation") claims nothing changed, which is false when nothing was
    compared — this one describes the holdings only. "Holding" is a directionless verb,
    so iOS paints it neutral. Only a NAMED sector is quoted — never "Other"."""
    named = top_named_sectors(sectors, 1)
    top = named[0] if named else ""
    return {
        "action": "Holding",
        "primaryFocus": "its disclosed positions",
        "secondaryAction": "Concentrated in",
        "secondaryFocus": top.lower() if top else "various sectors",
    }


def uncompared_13f_sentiment(
    holdings: Sequence[Mapping[str, Any]],
    sectors: Sequence[Mapping[str, Any]],
    selection: ThirteenFComparison,
) -> str:
    """``sentiment_text`` for a quarter that was NOT compared with the one before: the
    holdings as filed, then why no change is shown — never "stable positioning with no
    significant changes", which is a claim about a comparison that was not made. Shared
    by both writers so the live profile and the nightly sweep store the same text (no
    model call: there is no activity for one to describe)."""
    tickers = ", ".join(
        str(h.get("ticker")) for h in list(holdings)[:5]
        if isinstance(h, Mapping) and h.get("ticker")
    )
    named = top_named_sectors(sectors, 1)
    top = named[0] if named else ""
    first = f"Portfolio concentrated in {top or 'various sectors'}"
    first += f" with top positions in {tickers}." if tickers else "."
    return f"{first} Changes since the previous quarter are not shown: {uncompared_13f_note(selection)}."


#: Net dollars traded, as a percent of the book, from which a filing is a "heavy accumulation" or a
#: "significant reduction". About a third of the stored 13F quarters reach it (2026-12-19).
LARGE_NET_MOVE_PCT = 10.0


def generate_trade_summary(
    buys: List[Dict], sells: List[Dict], net_action: str,
    *, n_buys: Optional[int] = None, n_sells: Optional[int] = None,
    net_pct: Optional[float] = None,
) -> str:
    """One-line trade group summary. Rendered verbatim under the trade-group card.

    The one-sided cases are checked FIRST. "Heavy" and "significant" are claims about SIZE, so they
    come from ``net_pct`` (net dollars over the book) and never from the number of trades: nine small
    sells, 0.2% of Ackman's book, read "Significant reduction", and a net sale of 37.6% of
    Laffont's read "Portfolio rebalancing". ``net_pct`` is None where no book is known (a
    politician's filing): only the counts are stated. ``net_action`` is BOUGHT / SOLD, or
    "BALANCED". ``n_buys`` / ``n_sells`` override the list lengths when the lists were cut.
    """
    n_buys = len(buys) if n_buys is None else n_buys
    n_sells = len(sells) if n_sells is None else n_sells

    if n_buys and not n_sells:
        return f"Pure buying activity with {n_buys} {positions_word(n_buys)}"
    if n_sells and not n_buys:
        return f"Pure selling activity with {n_sells} {positions_word(n_sells)}"
    buys_text = f"{n_buys} {'buy' if n_buys == 1 else 'buys'}"
    sells_text = f"{n_sells} {'sell' if n_sells == 1 else 'sells'}"
    if n_buys and n_sells and (_share_pct(net_pct) or 0.0) >= LARGE_NET_MOVE_PCT:
        if net_action == "BOUGHT":
            return f"Heavy accumulation with {buys_text}"
        if net_action == "SOLD":
            return f"Significant reduction with {sells_text}"
    if max(n_buys, n_sells) >= 3 and max(n_buys, n_sells) > 2 * min(n_buys, n_sells):
        return f"{buys_text} and {sells_text}"
    return "Portfolio rebalancing"


def positions_word(n: int) -> str:
    """"position" / "positions" — a count of 1 must not read "1 positions"."""
    return "position" if n == 1 else "positions"


# ── 13F position diff by CUSIP, share counts only (Trillion-Dollar Club) ─────────────
#
# The whale `_diff_quarters` copies answer "what did this INVESTOR trade" in dollars
# (BOUGHT/SOLD). A company's 13F needs a different, stricter answer: which positions are
# newly reported, gone, up or down in SHARES — never a dollar "trade", and never "bought":
# most of Q2 2026's new rows were IPO conversions (SpaceX listed 2026-06-12 and appeared
# at Alphabet, NVIDIA and AMD). The split machinery is REUSED from above, not copied:
# `restate_prev_shares_for_split`, `SPLIT_SUPPRESS`, `is_implausible_share_flow`.

_DIFF_CUSIP_RE = re.compile(r"^[0-9A-Z]{9}$")
# Order the change rows are listed in (unchanged rows are counted, never listed).
_DIFF_ROW_ORDER = (
    "newly_reported", "increased", "decreased", "no_longer_reported", "corporate_action",
)
_DIFF_COMPARISONS = ("quarter", "first_filing", "gap")


def _diff_finite(value: Any, *, positive: bool) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):   # float(10**400) overflows: garbage
        return None
    if not math.isfinite(f):
        return None
    if positive and f <= 0:
        return None
    return f


def _diff_iso_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and len(value) >= 10:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _diff_positions(rows: Optional[Sequence[Dict[str, Any]]], side: str) -> Dict[str, Dict[str, Any]]:
    """Validated positions keyed by CUSIP. A row without a CUSIP or a positive, finite
    share count cannot be compared and is skipped (logged). Duplicate CUSIPs — which the
    builder's per-accession normalisation should already have merged — are summed."""
    out: Dict[str, Dict[str, Any]] = {}
    skipped = duplicates = 0
    for r in rows or ():
        if not isinstance(r, dict):
            skipped += 1
            continue
        raw_cusip = r.get("cusip")
        cusip = raw_cusip.strip().upper() if isinstance(raw_cusip, str) else ""
        shares = _diff_finite(r.get("shares"), positive=True)
        if not _DIFF_CUSIP_RE.match(cusip) or shares is None:
            skipped += 1
            continue
        raw_symbol = r.get("symbol")
        symbol = raw_symbol.strip().upper() if isinstance(raw_symbol, str) else ""
        entry = {
            "cusip": cusip,
            "symbol": symbol if symbol and symbol != "--" else None,
            "name": (r.get("name") or "").strip() if isinstance(r.get("name"), str) else "",
            "shares": shares,
            "value": _diff_finite(r.get("value"), positive=False),
            "weight": _diff_finite(r.get("weight"), positive=False),
            "ipo_date": _diff_iso_date(r.get("ipo_date")),
        }
        seen = out.get(cusip)
        if seen is None:
            out[cusip] = entry
            continue
        duplicates += 1
        seen["shares"] += shares
        for k in ("value", "weight"):
            if seen[k] is not None and entry[k] is not None:
                seen[k] += entry[k]
            else:
                seen[k] = seen[k] if seen[k] is not None else entry[k]
        seen["symbol"] = seen["symbol"] or entry["symbol"]
        seen["name"] = seen["name"] or entry["name"]
    if skipped:
        logger.warning(
            "diff_13f_positions: skipped %d %s row(s) with no CUSIP or no positive, finite "
            "share count", skipped, side,
        )
    if duplicates:
        logger.warning(
            "diff_13f_positions: %d duplicate CUSIP row(s) in the %s filing were summed — "
            "the caller should normalise per accession first", duplicates, side,
        )
    return out


def _diff_split_ratio(split_ratios: Mapping[str, float], *symbols: Optional[str]) -> Optional[float]:
    for s in symbols:
        if not s:
            continue
        r = _diff_finite((split_ratios or {}).get(s), positive=True)
        if r is not None and abs(r - 1.0) > 1e-9:
            return r
    return None


def _diff_both(
    c: Dict[str, Any], p: Dict[str, Any], split_ratios: Mapping[str, float],
    unclassified: Set[str],
) -> Tuple[str, float, Optional[float]]:
    """``(change, prev_shares, share_change)`` for a position present in both quarters."""
    prev_shares = p["shares"]
    ratio = _diff_split_ratio(split_ratios, c["symbol"], p["symbol"])
    if ratio is not None:
        restated = restate_prev_shares_for_split(prev_shares, c["shares"], ratio)
        if restated is SPLIT_SUPPRESS:
            # The split and the real flow cannot be separated: say so, never guess.
            return "corporate_action", prev_shares, None
        prev_shares = restated
    share_change = c["shares"] - prev_shares
    flagged = any(s in (unclassified or set()) for s in (c["symbol"], p["symbol"]) if s)
    if flagged and is_implausible_share_flow(share_change, c["shares"]):
        return "corporate_action", prev_shares, None
    # Under one share is fractional-share noise from a restated count (a 3:2 split of an
    # odd holding), not a change — raw 13F counts are whole numbers.
    if abs(share_change) < 1.0:
        return "unchanged", prev_shares, 0.0
    return ("increased" if share_change > 0 else "decreased"), prev_shares, share_change


def diff_13f_positions(
    curr: Sequence[Dict[str, Any]],
    prev: Optional[Sequence[Dict[str, Any]]],
    *,
    split_ratios: Mapping[str, float],
    unclassified: Set[str],
    comparison: str,
    prev_ipo_cutoff: Optional[date],
    prev_period: Optional[str] = None,
) -> Dict[str, Any]:
    """Quarter-over-quarter SHARE changes between two 13F filings, keyed by CUSIP.

    ``curr`` / ``prev`` are normalised holdings (``cusip``, ``symbol``, ``name``,
    ``shares``, ``value``, ``weight``, ``ipo_date``), one per CUSIP. ``split_ratios`` and
    ``unclassified`` are SYMBOL-keyed (``thirteen_f_splits.resolve_13f_split_adjustments``)
    and are looked up through each row's symbol. ``comparison`` is decided by the caller,
    explicitly — ``"quarter"`` only when ``prev`` IS the adjacent quarter:

    * ``"first_filing"`` / ``"gap"`` — nothing to compare: ``rows`` is ``[]`` and every
      count is 0 (a non-adjacent quarter would book months of history as one change).
      ⚠️ Those zeros mean NOT COMPARED, not "no changes". A reader must key off
      ``comparison`` and show counts, per-holding change labels or "no share-count
      changes" ONLY for ``"quarter"`` — a ``"gap"`` quarter rendered as "unchanged" is a
      false statement about share counts that were never compared. ``prev_period`` is
      whatever the caller passed for a gap (``None`` when it only knew that an older
      filing exists), and always ``None`` for a first filing.
    * ``"quarter"`` — every CUSIP is classified ``newly_reported`` (with ``newly_listed``
      when its ``ipo_date`` is after ``prev_ipo_cutoff``, i.e. it went public after the
      previous period ended; unknown ``ipo_date`` -> never ``newly_listed``),
      ``no_longer_reported``, ``increased``, ``decreased``, ``unchanged`` or
      ``corporate_action`` (a split the counts cannot be separated from, or an implausible
      move next to an unclassified corporate action). A second pass joins a lone
      "no longer reported" row and a lone "newly reported" row that share a symbol — a
      CUSIP re-key, not an exit and an entry.

    Returns the ``trillion_club_filings.changes`` object: ``comparison``, ``prev_period``,
    ``counts`` (all six outcomes) and ``rows`` (never ``unchanged``). Raises ``ValueError``
    for an unknown ``comparison`` or for ``"quarter"`` without a usable previous filing or
    current filing — an empty side would book the whole book as new, or as gone.
    """
    if comparison not in _DIFF_COMPARISONS:
        raise ValueError(f"diff_13f_positions: unknown comparison {comparison!r}")
    counts = {k: 0 for k in (
        "newly_reported", "increased", "decreased", "no_longer_reported", "unchanged",
        "corporate_action",
    )}
    if comparison != "quarter":
        return {
            "comparison": comparison,
            "prev_period": None if comparison == "first_filing" else prev_period,
            "counts": counts,
            "rows": [],
        }

    cur_pos = _diff_positions(curr, "current")
    prev_pos = _diff_positions(prev, "previous")
    if not cur_pos or not prev_pos:
        raise ValueError(
            "diff_13f_positions: comparison='quarter' needs usable positions on both sides "
            f"(current={len(cur_pos)}, previous={len(prev_pos)}) — an empty side would "
            "book the whole filing as newly reported or as no longer reported"
        )

    # outcome per CUSIP: (change, row-dict, sort value)
    outcome: Dict[str, Tuple[str, Dict[str, Any], float]] = {}

    def _row(c: Optional[Dict[str, Any]], p: Optional[Dict[str, Any]], change: str,
             prev_shares: Optional[float], share_change: Optional[float]) -> Dict[str, Any]:
        src = c or p
        newly_listed = bool(
            change == "newly_reported" and c is not None and c["ipo_date"] is not None
            and prev_ipo_cutoff is not None and c["ipo_date"] > prev_ipo_cutoff
        )
        return {
            "cusip": src["cusip"],
            "symbol": (c and c["symbol"]) or (p and p["symbol"]) or None,
            "name": (c and c["name"]) or (p and p["name"]) or "",
            "change": change,
            "newly_listed": newly_listed,
            "shares": c["shares"] if c else None,
            "prev_shares": prev_shares,
            "share_change": share_change,
            "value": c["value"] if c else None,
            "weight": c["weight"] if c else None,
        }

    def _sort_value(c: Optional[Dict[str, Any]], p: Optional[Dict[str, Any]]) -> float:
        for side in (c, p):
            if side is not None and side["value"] is not None:
                return side["value"]
        return 0.0

    for cusip in set(cur_pos) | set(prev_pos):
        c, p = cur_pos.get(cusip), prev_pos.get(cusip)
        if c is not None and p is not None:
            change, prev_shares, share_change = _diff_both(c, p, split_ratios, unclassified)
            outcome[cusip] = (change, _row(c, p, change, prev_shares, share_change), _sort_value(c, p))
        elif c is not None:
            outcome[cusip] = ("newly_reported", _row(c, None, "newly_reported", None, None), _sort_value(c, None))
        else:
            outcome[cusip] = ("no_longer_reported", _row(None, p, "no_longer_reported", p["shares"], None), _sort_value(None, p))

    # Second pass: a CUSIP re-key (same symbol, one row gone, one row new) is one position.
    new_by_sym: Dict[str, List[str]] = {}
    gone_by_sym: Dict[str, List[str]] = {}
    for cusip, (change, row, _v) in outcome.items():
        if row["symbol"] and change == "newly_reported":
            new_by_sym.setdefault(row["symbol"], []).append(cusip)
        elif row["symbol"] and change == "no_longer_reported":
            gone_by_sym.setdefault(row["symbol"], []).append(cusip)
    for sym, new_cusips in new_by_sym.items():
        gone_cusips = gone_by_sym.get(sym, [])
        if len(new_cusips) != 1 or len(gone_cusips) != 1:
            if gone_cusips:
                logger.warning(
                    "diff_13f_positions: symbol %s has %d new and %d gone CUSIP(s) — "
                    "ambiguous, not joined as a re-key", sym, len(new_cusips), len(gone_cusips),
                )
            continue
        nc, gc = new_cusips[0], gone_cusips[0]
        c, p = cur_pos[nc], prev_pos[gc]
        change, prev_shares, share_change = _diff_both(c, p, split_ratios, unclassified)
        logger.info(
            "diff_13f_positions: joined %s CUSIP re-key %s -> %s as %s", sym, gc, nc, change,
        )
        del outcome[gc]
        outcome[nc] = (change, _row(c, p, change, prev_shares, share_change), _sort_value(c, p))

    rows: List[Tuple[int, float, str, Dict[str, Any]]] = []
    for cusip, (change, row, sort_value) in outcome.items():
        counts[change] += 1
        if change != "unchanged":
            rows.append((_DIFF_ROW_ORDER.index(change), -sort_value, cusip, row))
    rows.sort(key=lambda t: (t[0], t[1], t[2]))
    return {
        "comparison": comparison,
        "prev_period": prev_period,
        "counts": counts,
        "rows": [r for *_k, r in rows],
    }

# ── 13F annual return (CAGR) ─────────────────────────────────────────
#
# ONE implementation, because two of them drifted. See the module docstring.
#
# WHAT THIS NUMBER IS, precisely — the info sheet on the Whale Profile screen
# has to be able to say this truthfully:
#   * It chains FMP's own year-over-year performance figures for the filer's
#     13F sleeve. It is NOT the manager's fund return, not net of fees, and not
#     what an investor in that fund earned.
#   * It covers US-listed long equity only. Bonds, cash, private companies,
#     foreign listings, shorts and most derivatives never appear on a 13F.
#   * It is therefore never a statement about the person's total wealth.

# A "CAGR" needs at least two compounded calendar years. Below this we report
# `insufficient_history` rather than a number.
#
# This threshold is the fix for a real defect: the old code, finding no
# December-31 rows, fell back to a SINGLE latest 1-year return and still
# labelled it "13F Portfolio CAGR". A one-year figure presented as a compound
# annual growth rate is simply a false statement about the data.
MIN_CAGR_YEARS = 2

# A yearly return <= -90% is a broken row, not a year: no long-only 13F sleeve loses that
# much, and a near-empty quarter in FMP's history (a late or partial filing) produces exactly
# such figures, dragging the whole CAGR down with them. >= 500% is corrupt the same way.
#
# The floor was once -200. `hydrate_whales` used -200, which admits
# impossible values — and because an EVEN count of sub-(-100) values multiplies
# to a spuriously POSITIVE product, they slip past the `product > 0` guard and
# emerge as a plausible-looking positive CAGR.
YEAR_RETURN_FLOOR = -90.0
YEAR_RETURN_CEIL = 500.0

# Return statuses. `insufficient_history` and `unavailable` are deliberately
# DISTINCT: the first means "we read the data and it isn't enough", the second
# means "we could not read it". Only the first may overwrite a stored value —
# see the persistence rule in whale_service / hydrate_whales.
RETURN_OK = "ok"
RETURN_INSUFFICIENT = "insufficient_history"
RETURN_UNAVAILABLE = "unavailable"

SOURCE_13F = "13f_avg"
SOURCE_STOCK = "stock_cagr"

_YEAR_END_RE = re.compile(r"^(\d{4})-12-31")


# ── Activity / dormancy disclosure ───────────────────────────────────────────
#
# A tracked filer can stop producing data at any time: a fund deregisters or drops below
# the $100M 13F threshold, a politician retires or simply stops trading. Without a signal
# the app renders that as a BROKEN screen — Michael Burry's profile served a confident
# $1.37B portfolio and +11.06% return next to zero holdings and zero trades, with the
# only hint being a "Q3 2025" tile caption.
#
# ⚠️ TWO RULES THIS MODULE EXISTS TO ENFORCE.
#
# 1. 13F staleness is counted in MISSED FILING QUARTERS, never in days. A 13F is due 45
#    days after quarter end, so EVERY healthy filer is ~51 days stale the moment a
#    quarter closes — a day-based threshold flags all 45 of them. `latest_filed_13f_quarter`
#    already encodes the lag; this reuses it rather than doing new date maths.
#
# 2. Congress is NOT 13F. A member who does not trade files nothing, so silence is not
#    evidence of retirement. `ACTIVITY_DORMANT` is unreachable for a congressional filer
#    by construction — the strongest thing we may say about a sitting senator is the DATE
#    of their last disclosure.
ACTIVITY_CURRENT = "current"      # filing on the expected cadence
ACTIVITY_LATE = "late"            # 13F only: missed exactly 1 expected quarter
ACTIVITY_DORMANT = "dormant"      # 13F only: missed >= 2 — has stopped filing
ACTIVITY_QUIET = "quiet"          # congress only: nothing disclosed in >= QUIET_DAYS
ACTIVITY_NONE = "none"            # nothing has ever been disclosed
ACTIVITY_UNKNOWN = ""             # not computed / legacy row -> render nothing

# A congressional filer is "quiet" only after ~6 months. Deliberately generous: the STOCK
# Act requires a report within 30-45 days OF A TRADE, so a long gap is ordinary for a
# member who does not trade much, and calling that "inactive" would be a false statement
# about a real named person.
CONGRESS_QUIET_DAYS = 180

DATA_SOURCE_13F = "13f"


@dataclass(frozen=True)
class Activity:
    """Whether a filer is still producing data, and the sentence that says so.

    Mirrors `AnnualReturn`: the provenance travels with the claim so a caller cannot
    render the status and the caption from two different computations.
    """

    status: str                     # one of the ACTIVITY_* constants
    label: str                      # user-facing sentence; "" when nothing to say
    as_of: Optional[str]            # the date/quarter the label refers to, or None

    @property
    def is_current(self) -> bool:
        return self.status in (ACTIVITY_CURRENT, ACTIVITY_UNKNOWN)

    @property
    def needs_disclosure(self) -> bool:
        """True when the UI should show a chip/notice at all."""
        return self.status not in (ACTIVITY_CURRENT, ACTIVITY_UNKNOWN)


def _quarters_between(newer: Tuple[int, int], older: Tuple[int, int]) -> int:
    """Signed count of calendar quarters from `older` to `newer`. Handles year rollover."""
    return (newer[0] - older[0]) * 4 + (newer[1] - older[1])


def compute_activity(
    data_source: Optional[str],
    last_filing_period: Optional[str] = None,
    last_activity_date: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Activity:
    """Classify a filer's activity from PERSISTED data only.

    ⚠️ Deliberately takes no live probe result. Every FMP method in `integrations/fmp.py`
    swallows its exception and returns `[]`, so "empty" is indistinguishable from a 429,
    a plan downgrade, a timeout, or an unknown CIK — and `_fetch_congress_pages` will even
    return a partially truncated list with no error. A "N consecutive empty probes ⇒
    dormant" rule would therefore mark real whales dormant during an FMP outage. What we
    already HOLD cannot be corrupted by an outage, so that is what this reads.

    ``last_filing_period`` is a 13F quarter (``"2026-Q2"``); congressional snapshots key on
    a wall-clock month (``"2026-08"``) and must NOT parse as a quarter, or a politician
    would be rendered as having filed a 13F they never file.
    ``last_activity_date`` is ``MAX(whale_trade_groups.date)``: for a congressional filer
    the disclosure date, for a 13F filer the QUARTER END the filing reports (FMP's
    institutional-ownership ``date``) — never the day the 13F was filed.
    """
    # `str(...)` before `.strip()`: this reads a Supabase row where a column could be any
    # JSON scalar, and `(123 or "").strip()` is an AttributeError, not a fallback.
    is_13f = str(data_source or "").strip().lower() == DATA_SOURCE_13F

    if is_13f:
        quarter = _parse_filing_period(last_filing_period)
        if quarter is None:
            # No usable quarter on file. Fall through to the date-based statement rather
            # than claiming dormancy we cannot evidence.
            return _activity_from_date(last_activity_date, now, is_13f=True)
        expected = latest_filed_13f_quarter(now=now)
        behind = _quarters_between(expected, quarter)
        as_of = filing_period_display(last_filing_period or "") or None
        if behind <= 0:
            return Activity(ACTIVITY_CURRENT, "", as_of)
        if behind == 1:
            # One quarter can simply be a late filer or an NT 13F; it is not evidence
            # that they have stopped.
            return Activity(ACTIVITY_LATE, f"Last filed {as_of}" if as_of else "", as_of)
        return Activity(ACTIVITY_DORMANT, f"Last filed {as_of}" if as_of else "", as_of)

    return _activity_from_date(last_activity_date, now, is_13f=False)


def _activity_from_date(
    last_activity_date: Optional[str], now: Optional[datetime], *, is_13f: bool
) -> Activity:
    """Date-based classification, used for congress and as the 13F fallback."""
    parsed = _parse_iso_date(last_activity_date)
    if parsed is None:
        return Activity(
            ACTIVITY_NONE,
            "No filings on record" if is_13f else "No trades disclosed yet",
            None,
        )
    ref = (now or datetime.now(timezone.utc))
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    days = (ref - parsed).days
    pretty = parsed.strftime("%b %Y")
    if days < CONGRESS_QUIET_DAYS:
        return Activity(ACTIVITY_CURRENT, "", pretty)
    # NOT "dormant" and NOT "inactive": a member who does not trade files nothing, and
    # this says nothing about whether they still hold office.
    return Activity(ACTIVITY_QUIET, f"No trades disclosed since {pretty}", pretty)


def _parse_filing_period(period: Optional[str]) -> Optional[Tuple[int, int]]:
    """``"2026-Q2"`` -> ``(2026, 2)``. Anything else -> None (incl. congress's ``YYYY-MM``)."""
    if not isinstance(period, str):
        return None
    m = _FILING_PERIOD_RE.match(period.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _parse_iso_date(value: Optional[str]) -> Optional[datetime]:
    """``"2026-06-30"`` -> an aware datetime, or None. Never raises."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip()[:10])
    except (ValueError, TypeError):
        return None
    return dt.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class AnnualReturn:
    """The annual-return tile's value AND its provenance.

    Provenance travels with the number on purpose. The screen previously showed
    a bare percent whose window was unknowable — a 2-year and a 10-year figure
    rendered identically — and whose absence rendered as a confident green
    "+0.0%". Both are only fixable if the caller can see `window_years` and
    `status`.
    """

    value: Optional[float]          # percent; None whenever status != RETURN_OK
    window_years: Optional[int]     # calendar years compounded; None unless OK
    source: str                     # SOURCE_13F | SOURCE_STOCK | ""
    status: str                     # RETURN_OK | RETURN_INSUFFICIENT | RETURN_UNAVAILABLE

    @property
    def is_ok(self) -> bool:
        return self.status == RETURN_OK


# ── Risk badge (13F filers) ──────────────────────────────────────────────────
#
# Owner, 2026-12-19 ("do what you need to do"). Two facts a 13F does state: how much of the book
# the filer replaces in a quarter, and how much of it is one stock. The old score counted POSITIONS
# added or dropped, so a book of 4,000 small ones read "conservative" whatever its money did
# (Millennium, which trades a quarter of its book every quarter; Cathie Wood), and it moved on one
# quarter. Cut-offs set on the 45 registry filers (FMP, 2026-Q3).

#: Average share of the book replaced per quarter, in percent. Below the first: held about five
#: years or more (Gates 0.5, Buffett 2.4, Akre 4.1). Over the second: most of the book a year
#: (Dalio 23, Druckenmiller 28, Mandel 42). Over the third: twice a year.
RISK_TURNOVER_MODERATE_PCT = 5.0
RISK_TURNOVER_AGGRESSIVE_PCT = 20.0
RISK_TURNOVER_HIGH_PCT = 50.0
#: One stock at this share of the book moves the label up one level (Buffett's Apple is 25%).
RISK_ONE_STOCK_PCT = 40.0
#: Quarters averaged, newest first.
RISK_TURNOVER_QUARTERS = 4
#: A quarter that bought this much of the book and sold nothing is a book STARTING (a new filer, or
#: one whose previous quarter was confidential). It and everything older say nothing about trading.
_RISK_NEW_BOOK_BUY_PCT = 50.0
RISK_LEVELS: Tuple[str, ...] = ("conservative", "moderate", "aggressive", "very_aggressive")


def _share_pct(value: Any) -> Optional[float]:
    """A real, finite percent >= 0, else ``None`` (an absent figure is never a zero)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) and f >= 0 else None


def quarterly_turnover_pct(
    perf_list: Any, filing_date: Optional[str]
) -> Optional[float]:
    """Average percent of the book replaced per quarter: the smaller of the dollars bought and the
    dollars sold (the standard turnover measure — money only coming in or only going out is not
    trading), over up to `RISK_TURNOVER_QUARTERS` CONSECUTIVE quarters of FMP's performance rows.
    Starts at the filing's quarter or the one before it. ``None`` when no quarter can be read."""
    rows: Dict[Tuple[int, int], Tuple[Any, Any]] = {}
    for row in perf_list if isinstance(perf_list, (list, tuple)) else ():
        day = _parse_iso_date(row.get("date")) if isinstance(row, dict) else None
        if day is not None:
            rows.setdefault((day.year, (day.month - 1) // 3 + 1), (
                row.get("turnoverAlternateBuy"), row.get("turnoverAlternateSell")))
    filed = _parse_iso_date(filing_date)
    if filed is None:
        return None

    def _before(q: Tuple[int, int]) -> Tuple[int, int]:
        return (q[0] - 1, 4) if q[1] == 1 else (q[0], q[1] - 1)

    quarter = (filed.year, (filed.month - 1) // 3 + 1)
    if quarter not in rows:
        quarter = _before(quarter)
    replaced: List[float] = []
    while quarter in rows and len(replaced) < RISK_TURNOVER_QUARTERS:
        bought, sold = (_share_pct(v) for v in rows[quarter])
        if bought is None or sold is None or (sold == 0 and bought >= _RISK_NEW_BOOK_BUY_PCT):
            break
        replaced.append(min(bought, sold))
        quarter = _before(quarter)
    return sum(replaced) / len(replaced) if replaced else None


def risk_profile_13f(
    perf_list: Any, filing_date: Optional[str], largest_position_pct: Any
) -> Optional[str]:
    """One of `RISK_LEVELS`, or ``None`` (no badge) without a turnover figure: one large position
    alone is no reading of how a filer invests."""
    turnover = quarterly_turnover_pct(perf_list, filing_date)
    if turnover is None:
        return None
    level = sum(turnover >= cut for cut in (
        RISK_TURNOVER_MODERATE_PCT, RISK_TURNOVER_AGGRESSIVE_PCT, RISK_TURNOVER_HIGH_PCT))
    if (_share_pct(largest_position_pct) or 0.0) >= RISK_ONE_STOCK_PCT:
        level += 1
    return RISK_LEVELS[min(level, len(RISK_LEVELS) - 1)]


def _usable_year_returns(perf_list: Sequence[Dict[str, Any]]) -> Dict[int, float]:
    """Pure: {calendar_year: return_pct} for in-range December-31 rows.

    Keyed by YEAR rather than accumulated into a list because FMP can return
    more than one row for the same year-end. A duplicate would be compounded
    twice AND inflate the exponent's denominator, quietly changing the answer.
    """
    out: Dict[int, float] = {}
    for row in perf_list:
        if not isinstance(row, dict):
            continue
        match = _YEAR_END_RE.match(str(row.get("date") or ""))
        if not match:
            continue
        raw = row.get("performancePercentage1year")
        if raw is None:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        if not (YEAR_RETURN_FLOOR < value < YEAR_RETURN_CEIL):
            continue
        out[int(match.group(1))] = value
    return out


def _newest_contiguous_years(
    by_year: Mapping[int, float], left_out: Optional[int] = None
) -> Dict[int, float]:
    """The unbroken run of calendar years ending at the newest usable one. "15-yr CAGR" names a
    period; years compounded across a hole (missing or unusable) belong to no period. The one
    exception is ``left_out``, a hand-over year (`annual_return_13f`): stepped over, not counted."""
    run: Dict[int, float] = {}
    year = max(by_year, default=None)
    while year is not None and (year in by_year or year == left_out):
        if year != left_out:
            run[year] = by_year[year]
        year -= 1
    return run


def compute_13f_cagr(
    perf_list: Optional[Sequence[Dict[str, Any]]], *, left_out: Optional[int] = None
) -> AnnualReturn:
    """Compound the filer's year-end 13F returns into a true CAGR, over the newest
    CONTIGUOUS run of usable years.

    Returns RETURN_UNAVAILABLE when there is nothing to read (an upstream miss),
    and RETURN_INSUFFICIENT when there is data but fewer than MIN_CAGR_YEARS
    usable calendar years. Callers must treat those differently: only the latter
    is a judgement about the whale, and only the latter may clear a stored value.
    """
    if not perf_list or not isinstance(perf_list, (list, tuple)):
        return AnnualReturn(None, None, "", RETURN_UNAVAILABLE)

    by_year = _newest_contiguous_years(_usable_year_returns(perf_list), left_out)
    if len(by_year) < MIN_CAGR_YEARS:
        return AnnualReturn(None, None, "", RETURN_INSUFFICIENT)

    product = math.prod(1 + r / 100 for r in by_year.values())
    if product <= 0:
        # Total loss or corrupt input — a CAGR is undefined, not zero.
        return AnnualReturn(None, None, "", RETURN_INSUFFICIENT)

    cagr = (product ** (1 / len(by_year)) - 1) * 100
    if not math.isfinite(cagr):
        return AnnualReturn(None, None, "", RETURN_INSUFFICIENT)

    return AnnualReturn(round(cagr, 2), len(by_year), SOURCE_13F, RETURN_OK)


async def annual_return_13f(
    cik: Any, perf_rows: Any, fetch_performance: Callable[[str], Awaitable[Any]],
) -> AnnualReturn:
    """`compute_13f_cagr`, over BOTH filers' records when the book moved to a new CIK.

    Same manager, same book: Pershing Square's 21 years read "Not enough history" the day its new
    filer took over. The old filer's years end before the hand-over year, the new filer's start
    after it, and the hand-over year itself is left out: the old record stops inside it, and the new
    filer's figure for it compounds quarters in which it held one stock. Either record unread →
    ``RETURN_UNAVAILABLE`` (the stored value stays), never a return over half the history."""
    key = str(cik or "").strip().zfill(10)
    before, since = thirteen_f_predecessor(key), THIRTEEN_F_FIRST_FULL_BOOK.get(key)
    if before is None or since is None or not perf_rows:
        return compute_13f_cagr(perf_rows)
    try:
        old_rows = await fetch_performance(before)
    except Exception as e:
        logger.warning("13F return for CIK %s: the old filer %s could not be read: %s: %s",
                       key, before, type(e).__name__, e)
        old_rows = None

    def _year(row: Any) -> Optional[int]:
        day = _parse_iso_date(row.get("date")) if isinstance(row, dict) else None
        return day.year if day else None

    year, quarter = since
    old_rows = [r for r in old_rows if (y := _year(r)) is not None and y < year] \
        if isinstance(old_rows, (list, tuple)) else []
    if not _usable_year_returns(old_rows):        # also an error body FMP sent with a 200
        logger.warning("13F return for CIK %s: no year read for the old filer %s — keeping the "
                       "stored return", key, before)
        return AnnualReturn(None, None, "", RETURN_UNAVAILABLE)
    left_out = year if quarter > 1 else None          # a book taken over on Jan 1 loses no year
    return compute_13f_cagr(
        old_rows + [r for r in perf_rows if (y := _year(r)) is not None and y >= year],
        left_out=left_out,
    )


def compute_ticker_cagr(
    max_return_pct: Optional[float], years: Optional[float]
) -> AnnualReturn:
    """Annualize an associated public vehicle's since-inception price change.

    Used for the five whales with an `associated_ticker` (BRK-A, PSH.L, ARKK,
    IEP, MKL). NOT a 13F number at all — it is that vehicle's SHARE PRICE, so
    the UI must name the ticker rather than implying it describes the sleeve in
    the tile beside it. Price-return only; no dividends.
    """
    try:
        pct = float(max_return_pct)  # type: ignore[arg-type]
        span = float(years)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return AnnualReturn(None, None, "", RETURN_UNAVAILABLE)

    if not math.isfinite(pct) or not math.isfinite(span) or span <= 0:
        return AnnualReturn(None, None, "", RETURN_UNAVAILABLE)

    growth = 1 + pct / 100
    if growth <= 0:
        return AnnualReturn(None, None, "", RETURN_INSUFFICIENT)

    cagr = (growth ** (1 / span) - 1) * 100
    if not math.isfinite(cagr):
        return AnnualReturn(None, None, "", RETURN_INSUFFICIENT)

    return AnnualReturn(round(cagr, 1), int(span), SOURCE_STOCK, RETURN_OK)


def return_label_for(source: str, ticker: Optional[str] = None) -> str:
    """The ONLY producer of the annual-return caption.

    Centralised because the two call sites had drifted to different strings for
    the same computation ("13F Portfolio CAGR" vs "13F Portfolio Avg."), so the
    caption a user saw depended on which code path happened to refresh the row.
    """
    if source == SOURCE_STOCK and ticker:
        return f"{ticker} CAGR"
    if source == SOURCE_13F:
        return "13F Portfolio CAGR"
    return ""


def unavailable_return_label(status: str) -> str:
    """Caption for a tile with no believable number.

    Sent as `return_label` so that ALREADY-SHIPPED clients — which render that
    string verbatim under a green "+0.0%" and cannot be taught the em-dash —
    at least stop captioning that zero as a "13F Portfolio CAGR".
    """
    if status == RETURN_UNAVAILABLE:
        return "Return data unavailable"
    return "Not enough history"
