"""
ETF look-through for Portfolio Insights (owner 2026-12-10: "Yes, look through").

A fund's weight is spread over its FMP sector weightings for the Sector side, and its
listed top holdings (at most 20, from the ETF screen's shared fundamentals bundle — no
extra FMP call) count as positions for the Holdings side; the unseen rest of the fund
counts as ONE independent position under the fund's own key, so

    N = 1 / (‖p‖² + Σ_E (w_E · r_E)²)

which never falls below the opaque value (the fund as one position) when its holdings do
not overlap the book. A fund that could not be read stays WHOLE — one position, one
"Funds" slice — and the answer is marked ``partial``: a split is never invented.

Leaf module: pure parsing + math, plus one async reader (`read_funds`) that waits on
`ETFService.get_fund_composition` (never raises) under a time budget — a fund already in
memory through `ETFService.peek_fund_composition`, with no read at all. It never imports
`portfolio_insights_service` (no cycle). Every result is per request; only the fund
compositions are cached (by `ETFService`, keyed by fund symbol, no user data).
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from app.schemas.tracking import (
    AllocationResponse,
    LookThroughFundResponse,
    LookThroughOverlapResponse,
    LookThroughResponse,
)
from app.services.portfolio_breadth import (
    CRYPTO_GROUP,
    BreadthExposures,
    effective_count,
    position_key,
    sorted_sum,
)
from app.services.sector_benchmark_service import (
    CANONICAL_SECTORS,
    _FMP_SECTOR_MAP,
    _normalize_sector,
)

logger = logging.getLogger(__name__)


# ── Labels and statuses ──────────────────────────────────────────────────────────────────

# Donut slices a fund NOT split by sector lands in. "Funds" is unknown for scoring (folded
# into the largest known group); the three named non-equity slices are EXCLUDED from
# sector breadth; a crypto fund joins the known "Crypto" group.
FUND_BUCKET = "Funds"
BONDS_BUCKET = "Bonds"
COMMODITIES_BUCKET = "Commodities"
CURRENCIES_BUCKET = "Currencies"
EXCLUDED_BUCKETS = (BONDS_BUCKET, COMMODITIES_BUCKET, CURRENCIES_BUCKET)
# The display slice the smallest sectors roll into — never "Other" (which means unknown).
SMALLER_SECTORS = "Smaller sectors"
# Value whose sector is unknown (equal to the service's OTHER_SECTOR).
OTHER_LABEL = "Other"
# Labels a stated stock sector may never take (they name our own slices).
RESERVED_LABELS = frozenset(
    s.lower() for s in (OTHER_LABEL, FUND_BUCKET, SMALLER_SECTORS) + EXCLUDED_BUCKETS
)

SECTORS_SPLIT = "split"
HOLDINGS_LOOKED_THROUGH = "looked_through"
WHOLE = "whole"
UNAVAILABLE = "unavailable"

REASON_NON_EQUITY = "non_equity"
REASON_SHOWN_WHOLE = "shown_whole"
# The read FAILED for this answer (a read that raised, a failed fundamentals build, or an
# etf/info leg that RAISED — a 429 / timeout / 5xx). Passing: a later read may succeed.
REASON_UNAVAILABLE = "unavailable"
# The read was still running at the answer's budget (or held back by the orphan cap).
REASON_PENDING = "pending"
# Past the per-answer fund cap (`PORTFOLIO_LOOKTHROUGH_MAX_FUNDS`): never read here.
REASON_NOT_CHECKED = "not_checked"
# Read FINE, but FMP has no usable breakdown for it: no fund info at all (etf/info answered
# empty, e.g. a 404 — so it cannot even be classified as an equity fund; also when EVERY
# leg answered empty, which the reader reports as `available: False`), or neither a
# usable sector breakdown nor a holdings list. Lasting: a retry reads the same answer.
REASON_NO_BREAKDOWN = "no_breakdown"
# The reasons that make an answer `partial` (the fund's composition was not read).
_UNREAD_REASONS = frozenset({REASON_UNAVAILABLE, REASON_PENDING, REASON_NOT_CHECKED})
UNREAD_REASONS = _UNREAD_REASONS
# The reasons a RETRY may change: the fund was not read for this answer because its read
# is still running (`pending`) or failed (`unavailable`). Everything else is lasting for
# the same inputs — a fund FMP has no breakdown for (`no_breakdown`), a non-equity or
# name-whole fund (`non_equity`, `shown_whole`), one past the per-answer cap
# (`not_checked`: config, not an outage), or a fund that was read (no reason). The score
# (`portfolio_insights_service`) refuses to answer "add another ticker" while a transient
# fund is all that keeps a book below the minimum, and the weekly digest reads it too:
# import this set (or `is_transient_reason`), never re-list the two values.
TRANSIENT_REASONS = frozenset({REASON_PENDING, REASON_UNAVAILABLE})


def is_transient_reason(reason: Any) -> bool:
    """True when a fund's look-through ``reason`` (a `FundView.reason` or the wire
    ``look_through.funds[].reason``) means its read is pending or failed — a retry may
    read it. False for every lasting reason, for None (read), and for anything that is
    not one of our strings."""
    return isinstance(reason, str) and reason in TRANSIENT_REASONS

STATUS_COMPLETE = "complete"
STATUS_PARTIAL = "partial"


# ── Tunables ─────────────────────────────────────────────────────────────────────────────

# The whole fund read's budget per insights answer. A read still running at the budget is
# "pending" for this answer and keeps running (it fills the cache the next load reads).
# Pinned with the app's request timeout (30 s default) by a test: 15 s of headroom for the
# portfolio read, the profile backfill and the price read before it.
LOOKTHROUGH_BUDGET_SECONDS = 6.0
# Fund reads still running with no answer waiting (process-wide). Past this many, a fund
# not already being read and not in memory is not read at all — it is "pending" at once:
# the upstream is slow, and each such read may spend 4 FMP calls nobody waits for. One
# stalled load's worth (`PORTFOLIO_LOOKTHROUGH_MAX_FUNDS` default). A warm fund (memory,
# through the peek) and a read already running are never held back by it.
LOOKTHROUGH_MAX_ORPHAN_READS = 8
# Rows the shared bundle keeps (`get_etf_holders(limit=20)`): a list this long may be cut.
LISTED_HOLDINGS_CAP = 20
MIN_SECTOR_COVERAGE = 0.50        # a fund's mapped sectors must cover half of it
RESIDUAL_ABSORB = 0.02            # an uncovered sliver up to 2 % is spread, not "Other"
MAX_ROW_TOTAL_PCT = 150.0         # sector rows adding past this are not a breakdown
SCALE_ABOVE_PCT = 100.5           # rows adding past this are scaled down to 100
OVERLAP_MIN_FRACTION = 0.001      # a via-fund share below 0.1 % of the book is not listed
OVERLAP_MAX_ROWS = 5
# Display rollup of the Sector donut: keep this many slices, and any sector slice below
# the share rolls up too.
ROLLUP_KEEP_SLICES = 6
ROLLUP_MIN_SHARE = 0.03


# ── One fund ─────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class FundView:
    """What look-through could make of one fund (shares are fractions of the FUND)."""

    symbol: str
    sectors_status: str
    holdings_status: str
    bucket: Optional[str] = None                       # slice when not split by sector
    reason: Optional[str] = None
    sectors: Tuple[Tuple[str, float], ...] = ()        # canonical sector → share
    residual: float = 0.0                              # share with no mapped sector
    sector_coverage: Optional[float] = None            # 0..100
    holdings: Tuple[Tuple[str, float], ...] = ()       # position key → share
    tail: float = 0.0                                  # the unseen rest (one position)
    holdings_complete: bool = False                    # the list was not cut
    holdings_listed: Optional[int] = None
    holdings_listed_pct: Optional[float] = None
    as_of: Optional[str] = None

    @property
    def sectors_split(self) -> bool:
        return self.sectors_status == SECTORS_SPLIT

    @property
    def holdings_looked_through(self) -> bool:
        return self.holdings_status == HOLDINGS_LOOKED_THROUGH


def opaque(symbol: str) -> FundView:
    """A fund nobody tried to read (no look-through on this path): one position, one
    "Funds" slice."""
    return FundView(symbol=_sym(symbol), sectors_status=WHOLE, holdings_status=WHOLE,
                    bucket=FUND_BUCKET)


def not_read(symbol: str, reason: str) -> FundView:
    """A fund whose composition was not read for this answer (`reason`): kept whole."""
    status = WHOLE if reason == REASON_NOT_CHECKED else UNAVAILABLE
    return FundView(symbol=_sym(symbol), sectors_status=status, holdings_status=status,
                    bucket=FUND_BUCKET, reason=reason)


def _sym(symbol: Any) -> str:
    return str(symbol or "").strip().upper()


def _iso_day(value: Any) -> Optional[str]:
    if not isinstance(value, str) or len(value.strip()) < 10:
        return None
    try:
        return datetime.strptime(value.strip()[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        return None


def parse_weight(value: Any) -> Optional[float]:
    """A percent weight (0 < w <= 100) from FMP's number or "13.5%" / "1,234" string;
    None for a bool, NaN, inf, zero, negative, > 100 or unparsable value."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.replace("%", "").replace(",", "").strip()
        if not value:
            return None
    try:
        w = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(w) or w <= 0 or w > 100:
        return None
    return w


def _first_present(row: Mapping[str, Any], *keys: str) -> Any:
    for k in keys:
        if row.get(k) is not None:
            return row.get(k)
    return None


_SECTOR_ALIASES_CI = {k.lower(): v for k, v in _FMP_SECTOR_MAP.items()}


def canonical_sector(label: Any) -> Optional[str]:
    """One of the 11 canonical sector names for an FMP / GICS label, else None."""
    if not isinstance(label, str) or not label.strip():
        return None
    text = label.strip()
    name = _normalize_sector(text)
    if name in CANONICAL_SECTORS:
        return name
    name = _SECTOR_ALIASES_CI.get(text.lower())
    return name if name in CANONICAL_SECTORS else None


def _is_cash_row(label: str) -> bool:
    low = label.lower()
    return ("cash" in low and "other" in low) or low == "cash"


def non_equity_bucket(asset_class: Any) -> Optional[str]:
    """The named slice for a non-equity fund from FMP etf/info `assetClass`, else None.
    Checked BEFORE the name rule, so a short-term bond fund is a bond fund."""
    ac = str(asset_class or "").strip().lower()
    if not ac:
        return None
    if any(t in ac for t in ("crypto", "bitcoin", "digital", "ether")):
        return CRYPTO_GROUP
    if any(t in ac for t in ("bond", "fixed", "treasur", "money market")) or (
            "income" in ac and "equity" not in ac):
        return BONDS_BUCKET
    if any(t in ac for t in ("commodit", "gold", "precious", "metal")):
        return COMMODITIES_BUCKET
    if "currenc" in ac:
        return CURRENCIES_BUCKET
    return None


# A fund whose name says its holdings do not describe its exposure (a leveraged, inverse
# or daily-reset product: swaps plus stocks at weights that do not reflect 3x or -1x). A
# heuristic that only ever fails CLOSED (the fund is shown whole), and never a label: the
# app says "shown whole", never "leveraged or inverse".
_NOT_PLAIN_NAME = re.compile(
    r"(?i)\b(?:ultrapro|ultrashort|ultra|inverse|bear|bull|leveraged|daily|short|"
    r"\d+(?:\.\d+)?x)\b"
)
# Cash-like and short-dated bond names are plain funds: removed before the test above.
_PLAIN_SHORT = re.compile(
    r"(?i)\bultra[- ]short\b|\bshort[- ](?:term|duration|maturity|treasury|treasuries|"
    r"bond|bonds|government|govt|t-bills?|bills?|income|dated)\b"
)


def name_says_not_plain(name: Any) -> bool:
    if not isinstance(name, str) or not name.strip():
        return False
    return bool(_NOT_PLAIN_NAME.search(_PLAIN_SHORT.sub(" ", name)))


# A holdings row that is cash, currency or a derivative leg — never a stock position (a
# cash row's asset "USD" would otherwise match the ProShares USD ETF held directly).
_NON_SECURITY_NAME = re.compile(
    r"(?i)\b(?:cash|currency|currencies|future|futures|swap|swaps|forward|forwards|"
    r"option|options|collateral|money market|treasury bill|t-bill|repo|repurchase)\b"
)
_TICKERISH = re.compile(r"^[A-Z0-9][A-Z0-9\-]{0,11}$")
_NON_SECURITY_ASSETS = frozenset({"USD", "CASH", "EUR", "GBP", "JPY", "CAD", "CHF", "AUD"})


def _parse_sectors(rows: List[Mapping[str, Any]]):
    """→ (sectors, residual, coverage) or None when the rows are not a breakdown."""
    mapped: Dict[str, List[float]] = {}
    other: List[float] = []
    row_count = 0
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        label = _first_present(row, "industry", "sector", "name")
        if not isinstance(label, str) or not label.strip():
            continue
        w = parse_weight(_first_present(row, "exposure", "weightPercentage", "weight"))
        if w is None:
            continue
        row_count += 1
        name = canonical_sector(label)
        if name is not None and not _is_cash_row(label):
            mapped.setdefault(name, []).append(w)
        else:
            other.append(w)
    if not mapped:
        return None
    total = sorted_sum([w for ws in mapped.values() for w in ws] + other)
    if total > MAX_ROW_TOTAL_PCT or (total <= 1.0 and row_count >= 2):
        return None      # not percent units we can read
    k = 100.0 / total if total > SCALE_ABOVE_PCT else 1.0
    shares = {name: k * sorted_sum(ws) / 100.0 for name, ws in mapped.items()}
    coverage = sorted_sum(shares.values())
    if coverage < MIN_SECTOR_COVERAGE:
        return None
    residual = max(0.0, 1.0 - coverage)
    if residual <= RESIDUAL_ABSORB:
        shares = {name: s / coverage for name, s in shares.items()}
        residual = 0.0
    ordered = tuple(sorted(shares.items(), key=lambda kv: (-kv[1], kv[0])))
    return ordered, residual, coverage


def _parse_holdings(rows: List[Mapping[str, Any]], own_symbol: str):
    """→ (holdings, tail, listed_count, listed_share) or None when nothing usable."""
    own = position_key(own_symbol)
    seen: Set[Tuple[str, str, float]] = set()
    by_key: Dict[str, List[float]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        raw = _first_present(row, "asset", "symbol")
        if not isinstance(raw, str):
            continue
        key = position_key(raw)
        if not key or key == own or key in _NON_SECURITY_ASSETS or not _TICKERISH.match(key):
            continue
        name = row.get("name")
        if isinstance(name, str) and _NON_SECURITY_NAME.search(name):
            continue
        w = parse_weight(_first_present(row, "weightPercentage", "weight", "exposure"))
        if w is None:
            continue
        ident = (key, str(name or "").strip(), w)
        if ident in seen:
            continue      # the same row listed twice counts once
        seen.add(ident)
        by_key.setdefault(key, []).append(w)
    if not by_key:
        return None
    pcts = {k: sorted_sum(ws) for k, ws in by_key.items()}
    total = sorted_sum(pcts.values())
    if total <= 1.0 and len(pcts) >= 5:
        return None      # fractions, not percents: units unclear
    if total > SCALE_ABOVE_PCT:
        pcts = {k: p * 100.0 / total for k, p in pcts.items()}
        total = 100.0
    shares = tuple(sorted(((k, p / 100.0) for k, p in pcts.items()),
                          key=lambda kv: (-kv[1], kv[0])))
    listed = sorted_sum(s for _, s in shares)
    tail = max(0.0, 1.0 - listed)
    return shares, tail, len(shares), listed


def parse_fund(symbol: str, composition: Any) -> FundView:
    """Classify one fund from `ETFService.get_fund_composition` (never mutates it).

    Order: not a mapping → unavailable; no fund info with the etf/info leg ANSWERED
    (``etf_info_failed`` exactly False) → whole, ``no_breakdown`` (lasting) — tested
    BEFORE ``available``; otherwise unreadable, or no fund info with the leg raised or
    unreported → unavailable (transient); etf/info assetClass (Bonds / Commodities /
    Currencies / Crypto) → whole; then the name rule (shown whole); then the sector rows
    and the listed holdings, each on its own. With no fund info the fund is never split:
    the assetClass check comes first, so a bond fund's rows would otherwise read as
    equity."""
    sym = _sym(symbol)
    if not isinstance(composition, Mapping):
        return not_read(sym, REASON_UNAVAILABLE)
    if not composition.get("etf_info_present") and composition.get("etf_info_failed") is False:
        # The etf/info leg answered, empty (nothing raised): FMP has no fund info for it.
        # Kept whole, never "could not be broken down right now" — a retry reads the same
        # answer. Ahead of `available`: a symbol FMP's ETF package does not cover (a mutual
        # or closed-end fund, a new listing) answers EMPTY on every leg, which the reader
        # reports as ``available: False`` — still a clean read, never an outage.
        return FundView(symbol=sym, sectors_status=WHOLE, holdings_status=WHOLE,
                        bucket=FUND_BUCKET, reason=REASON_NO_BREAKDOWN,
                        as_of=_iso_day(composition.get("as_of")))
    if composition.get("available") is not True or not composition.get("etf_info_present"):
        # Unreadable, or the etf/info leg raised (or the reader did not say): a failure,
        # which may pass.
        return not_read(sym, REASON_UNAVAILABLE)
    as_of = _iso_day(composition.get("as_of"))

    bucket = non_equity_bucket(composition.get("asset_class"))
    if bucket is not None:
        return FundView(symbol=sym, sectors_status=WHOLE, holdings_status=WHOLE,
                        bucket=bucket, reason=REASON_NON_EQUITY, as_of=as_of)
    if name_says_not_plain(composition.get("name")):
        return FundView(symbol=sym, sectors_status=WHOLE, holdings_status=WHOLE,
                        bucket=FUND_BUCKET, reason=REASON_SHOWN_WHOLE, as_of=as_of)

    sectors_list = composition.get("sectors_list")
    sector_rows = [r for r in sectors_list if isinstance(r, Mapping)] \
        if isinstance(sectors_list, list) else []
    if not sector_rows:
        weights = composition.get("sector_weights")
        sector_rows = [r for r in weights if isinstance(r, Mapping)] \
            if isinstance(weights, list) else []
    parsed_sectors = _parse_sectors(sector_rows)

    holders = composition.get("holders")
    holder_rows = [r for r in holders if isinstance(r, Mapping)] \
        if isinstance(holders, list) else []
    complete = composition.get("holders_complete")
    if not isinstance(complete, bool):
        complete = 0 < len(holder_rows) < LISTED_HOLDINGS_CAP
    parsed_holdings = _parse_holdings(holder_rows, sym)

    kwargs: Dict[str, Any] = {"symbol": sym, "as_of": as_of}
    if parsed_sectors is not None:
        sectors, residual, coverage = parsed_sectors
        kwargs.update(sectors_status=SECTORS_SPLIT, bucket=None, sectors=sectors,
                      residual=residual, sector_coverage=round(coverage * 100.0, 1))
    else:
        kwargs.update(sectors_status=WHOLE, bucket=FUND_BUCKET)
    if parsed_holdings is not None:
        shares, tail, count, listed = parsed_holdings
        kwargs.update(holdings_status=HOLDINGS_LOOKED_THROUGH, holdings=shares, tail=tail,
                      holdings_complete=bool(complete), holdings_listed=count,
                      holdings_listed_pct=round(listed * 100.0, 1))
    else:
        kwargs.update(holdings_status=WHOLE)
    if parsed_sectors is None and parsed_holdings is None:
        kwargs["reason"] = REASON_NO_BREAKDOWN
    return FundView(**kwargs)


# ── The whole book ───────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class DirectHolding:
    """One merged, scored holding as the service classified it.

    ``kind``  "stock" | "crypto" | "fund"
    ``group`` a stock's known sector label (None = unknown); ignored for crypto and funds
    """

    ticker: str
    weight: float
    kind: str
    group: Optional[str] = None


def merge_direct(holdings: Iterable[DirectHolding]) -> List[DirectHolding]:
    """Rows of one position key (BRK.B / BRK-B) merged into one, with the same lead rule
    as `portfolio_breadth.merge_rows` (largest member; ties by the smaller ticker), so a
    direct-only book scores exactly as the offline mirror scores it."""
    by_key: Dict[str, List[DirectHolding]] = {}
    for h in holdings:
        w = h.weight
        if (isinstance(w, bool) or not isinstance(w, (int, float))
                or not math.isfinite(w) or w <= 0):
            continue
        by_key.setdefault(position_key(h.ticker), []).append(h)
    out: List[DirectHolding] = []
    for key in sorted(by_key):
        members = by_key[key]
        lead = min(members, key=lambda m: (-m.weight, _sym(m.ticker)))
        out.append(DirectHolding(ticker=_sym(lead.ticker),
                                 weight=sorted_sum(m.weight for m in members),
                                 kind=lead.kind, group=lead.group))
    return out


@dataclass(frozen=True)
class LookThroughBook:
    exposures: BreadthExposures
    # Full Sector-donut map (known groups + "Other" + "Funds" + the non-equity slices).
    display: Dict[str, float]
    via_funds: Dict[str, float]
    direct_effective_holdings: float
    sectors_split: bool
    holdings_looked_through: bool


def _add(acc: Dict[str, List[float]], key: str, value: float) -> None:
    if value > 0 and math.isfinite(value):
        acc.setdefault(key, []).append(value)


def _summed(acc: Dict[str, List[float]]) -> Dict[str, float]:
    return {k: sorted_sum(v) for k, v in acc.items()}


def build_book(
    holdings: Iterable[DirectHolding], funds: Mapping[str, FundView],
) -> LookThroughBook:
    """Direct holdings + fund views → the exposures the score reads and the display map.

    With no fund, or no fund split, this equals `portfolio_breadth.exposures_from_rows`
    over the same rows (pinned by a test)."""
    positions: Dict[str, List[float]] = {}
    known: Dict[str, List[float]] = {}
    other: List[float] = []
    fund_unknown: List[float] = []
    excluded: Dict[str, List[float]] = {}
    via: Dict[str, List[float]] = {}
    direct_positions: List[float] = []
    any_split = any_looked = False

    for h in holdings:
        w = h.weight
        if (isinstance(w, bool) or not isinstance(w, (int, float))
                or not math.isfinite(w) or w <= 0):
            continue
        direct_positions.append(w)
        key = position_key(h.ticker)
        if h.kind == "fund":
            fv = funds.get(_sym(h.ticker)) or opaque(h.ticker)
            if fv.sectors_split:
                any_split = True
                for name, share in fv.sectors:
                    _add(known, name, w * share)
                    _add(via, name, w * share)
                if fv.residual > 0:
                    other.append(w * fv.residual)
            elif fv.bucket in EXCLUDED_BUCKETS:
                _add(excluded, fv.bucket, w)
            elif fv.bucket == CRYPTO_GROUP:
                _add(known, CRYPTO_GROUP, w)
            else:
                fund_unknown.append(w)
            if fv.holdings_looked_through:
                any_looked = True
                for ckey, share in fv.holdings:
                    _add(positions, ckey, w * share)
                if fv.tail > 0:
                    _add(positions, key, w * fv.tail)
            else:
                _add(positions, key, w)
        elif h.kind == "crypto":
            _add(positions, key, w)
            _add(known, CRYPTO_GROUP, w)
        else:
            _add(positions, key, w)
            if h.group:
                _add(known, h.group, w)
            else:
                other.append(w)

    known_s = _summed(known)
    excluded_s = _summed(excluded)
    other_s = sorted_sum(other)
    funds_s = sorted_sum(fund_unknown)
    display: Dict[str, float] = dict(known_s)
    if other_s > 0:
        display[OTHER_LABEL] = other_s
    if funds_s > 0:
        display[FUND_BUCKET] = funds_s
    display.update(excluded_s)
    return LookThroughBook(
        exposures=BreadthExposures(
            positions=_summed(positions),
            known_groups=known_s,
            unknown=sorted_sum(other + fund_unknown),
            excluded=excluded_s,
        ),
        display=display,
        via_funds=_summed(via),
        direct_effective_holdings=effective_count(direct_positions),
        sectors_split=any_split,
        holdings_looked_through=any_looked,
    )


def rollup(display: Mapping[str, float]) -> Tuple[List[AllocationResponse], Optional[List[AllocationResponse]]]:
    """The Sector donut's slices (0..100) with the smallest SECTOR slices rolled into one
    "Smaller sectors" slice: every sector after the 6th slice, or under 3 %. "Other",
    "Funds", "Crypto" and the non-equity slices are never rolled (they mean something
    else). Only rolls when at least two slices would go. → (slices, rolled members)."""
    ranked = sorted(((k, w) for k, w in display.items() if w > 0),
                    key=lambda kv: (-kv[1], kv[0]))
    rollable = {k for k, _ in ranked
                if k not in (OTHER_LABEL, FUND_BUCKET, CRYPTO_GROUP, SMALLER_SECTORS)
                and k not in EXCLUDED_BUCKETS}
    rolled = [(k, w) for i, (k, w) in enumerate(ranked)
              if k in rollable and (i >= ROLLUP_KEEP_SLICES or w < ROLLUP_MIN_SHARE)]
    if len(rolled) < 2:
        return _alloc(ranked), None
    gone = {k for k, _ in rolled}
    kept = [(k, w) for k, w in ranked if k not in gone]
    kept.append((SMALLER_SECTORS, sorted_sum(w for _, w in rolled)))
    kept.sort(key=lambda kv: (-kv[1], kv[0]))
    return _alloc(kept), _alloc(rolled)


def _alloc(pairs: Iterable[Tuple[str, float]]) -> List[AllocationResponse]:
    return [AllocationResponse(name=k, percentage=round(w * 100.0, 1)) for k, w in pairs]


def look_through_response(
    holdings: List[DirectHolding],
    funds: Mapping[str, FundView],
    book: LookThroughBook,
) -> Optional[LookThroughResponse]:
    """The `look_through` block of the answer; None when the book holds no fund."""
    fund_rows = [h for h in holdings if h.kind == "fund" and h.weight > 0]
    if not fund_rows:
        return None
    views = [(h, funds.get(_sym(h.ticker)) or opaque(h.ticker)) for h in fund_rows]
    views.sort(key=lambda hv: (-hv[0].weight, _sym(hv[0].ticker)))

    fund_out = [
        LookThroughFundResponse(
            symbol=fv.symbol, weight=round(h.weight * 100.0, 1),
            sectors_status=fv.sectors_status, holdings_status=fv.holdings_status,
            bucket=None if fv.sectors_split else fv.bucket, reason=fv.reason,
            sector_coverage=fv.sector_coverage, holdings_listed=fv.holdings_listed,
            holdings_listed_pct=fv.holdings_listed_pct, as_of=fv.as_of,
        )
        for h, fv in views
    ]
    status = (STATUS_PARTIAL if any(fv.reason in _UNREAD_REASONS for _, fv in views)
              else STATUS_COMPLETE)

    looked = [(h, fv) for h, fv in views if fv.holdings_looked_through]
    any_unlooked = any(not fv.holdings_looked_through for _, fv in views)
    overlap: List[Tuple[float, str, LookThroughOverlapResponse]] = []
    for d in holdings:
        if d.kind == "fund" or d.weight <= 0:
            continue
        key = position_key(d.ticker)
        legs: List[Tuple[str, float]] = []
        for h, fv in looked:
            share = dict(fv.holdings).get(key)
            if share:
                legs.append((fv.symbol, h.weight * share))
        via_total = sorted_sum(v for _, v in legs)
        if via_total < OVERLAP_MIN_FRACTION:
            continue
        cut_without = any(not fv.holdings_complete and key not in dict(fv.holdings)
                          for _, fv in looked)
        legs.sort(key=lambda kv: (-kv[1], kv[0]))
        overlap.append((via_total, _sym(d.ticker), LookThroughOverlapResponse(
            ticker=_sym(d.ticker),
            direct_pct=round(d.weight * 100.0, 1),
            via_funds_pct=round(via_total * 100.0, 1),
            total_pct=round((d.weight + via_total) * 100.0, 1),
            lower_bound=any_unlooked or cut_without,
            funds=[AllocationResponse(name=s, percentage=round(v * 100.0, 1)) for s, v in legs],
        )))
    overlap.sort(key=lambda t: (-t[0], t[1]))

    via_sorted = sorted(book.via_funds.items(), key=lambda kv: (-kv[1], kv[0]))
    return LookThroughResponse(
        status=status,
        sectors_split=book.sectors_split,
        holdings_looked_through=book.holdings_looked_through,
        funds=fund_out,
        sector_via_funds=_alloc(via_sorted),
        overlap=[row for _, _, row in overlap[:OVERLAP_MAX_ROWS]],
        direct_effective_holdings=round(book.direct_effective_holdings, 1),
    )


# ── Reading the funds (async) ────────────────────────────────────────────────────────────

CompositionSource = Callable[[str], Awaitable[Dict[str, Any]]]
# The same reader's memory-only answer (`ETFService.peek_fund_composition`): a dict, or
# None when only I/O can answer.
CompositionPeek = Callable[[str], Optional[Dict[str, Any]]]

# One read per fund symbol across concurrent answers, kept alive until it ends (the event
# loop holds tasks weakly) ...
_READS: Dict[str, "asyncio.Task[Dict[str, Any]]"] = {}
# ... and the reads nobody waits on any more (their answer's budget ran out or it went
# away). Only those log their own ending; the rest are reported by their answer.
_ORPHANS: Set["asyncio.Task[Dict[str, Any]]"] = set()


async def _read_one(source: CompositionSource, symbol: str) -> Dict[str, Any]:
    try:
        got = await source(symbol)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 — the source never raises; a bug, logged loudly
        logger.warning("[portfolio_lookthrough] fund read raised — symbol=%s: %s: %s",
                       symbol, type(e).__name__, e, exc_info=True)
        return {"symbol": symbol, "available": False}
    if not isinstance(got, dict):
        logger.warning("[portfolio_lookthrough] fund read returned %s, not a dict — "
                       "symbol=%s", type(got).__name__, symbol)
        return {"symbol": symbol, "available": False}
    return got


def _read_done(symbol: str, task: "asyncio.Task[Dict[str, Any]]") -> None:
    if _READS.get(symbol) is task:
        _READS.pop(symbol, None)
    orphaned = task in _ORPHANS
    _ORPHANS.discard(task)
    if task.cancelled():
        if orphaned:
            logger.info("[portfolio_lookthrough] orphaned fund read cancelled — symbol=%s",
                        symbol)
        return
    err = task.exception()   # also marks it retrieved
    if err is not None:
        logger.warning("[portfolio_lookthrough] fund read failed — symbol=%s: %s: %s",
                       symbol, type(err).__name__, err, exc_info=err)
    elif orphaned:
        result = task.result()
        logger.info("[portfolio_lookthrough] fund read finished after its answer stopped "
                    "waiting — symbol=%s available=%s (the next load reads it)",
                    symbol, isinstance(result, dict) and result.get("available") is True)


def _running_read(symbol: str) -> Optional["asyncio.Task[Dict[str, Any]]"]:
    task = _READS.get(symbol)
    if task is not None and not task.done() and task.get_loop() is asyncio.get_running_loop():
        return task
    return None


def _shared_read(source: CompositionSource, symbol: str) -> "asyncio.Task[Dict[str, Any]]":
    task = _running_read(symbol)
    if task is not None:
        return task
    loop = asyncio.get_running_loop()
    task = loop.create_task(_read_one(source, symbol), name=f"portfolio-lookthrough:{symbol}")
    _READS[symbol] = task
    task.add_done_callback(lambda t, s=symbol: _read_done(s, t))
    return task


def _peeked(peek: Optional[CompositionPeek], symbol: str) -> Optional[Dict[str, Any]]:
    """The reader's memory-only answer, or None (no peek, a miss, or a peek that failed —
    logged; the read then runs as usual)."""
    if peek is None:
        return None
    try:
        got = peek(symbol)
    except Exception as e:  # noqa: BLE001 — the peek never raises; a bug, logged loudly
        logger.warning("[portfolio_lookthrough] fund peek raised — symbol=%s: %s: %s",
                       symbol, type(e).__name__, e, exc_info=True)
        return None
    return got if isinstance(got, dict) else None


async def read_funds(
    symbols: List[str], source: CompositionSource, *, budget_seconds: float,
    peek: Optional[CompositionPeek] = None,
) -> Dict[str, FundView]:
    """Read and classify each fund, all at once, under one budget.

    A fund ``peek`` answers from memory is classified at once (no read). A fund read still
    running at the budget is ``pending`` for this answer and keeps running (its result
    fills the composition cache the next load reads). While
    ``LOOKTHROUGH_MAX_ORPHAN_READS`` reads already run with nobody waiting, a fund that
    would need a NEW read is ``pending`` at once, unread. A failed read is
    ``unavailable``. Both are `TRANSIENT_REASONS`. Never raises (except cancellation of
    the caller)."""
    wanted = [s for s in dict.fromkeys(_sym(s) for s in symbols) if s]
    if not wanted:
        return {}
    out: Dict[str, FundView] = {}
    tasks: Dict[str, "asyncio.Task[Dict[str, Any]]"] = {}
    held_back: List[str] = []
    for sym in wanted:
        warm = _peeked(peek, sym)
        if warm is not None:
            out[sym] = parse_fund(sym, warm)
            continue
        running = _running_read(sym)
        if running is not None:
            tasks[sym] = running
        elif len(_ORPHANS) >= LOOKTHROUGH_MAX_ORPHAN_READS:
            held_back.append(sym)
            out[sym] = not_read(sym, REASON_PENDING)
        else:
            tasks[sym] = _shared_read(source, sym)
    if held_back:
        logger.warning(
            "[portfolio_lookthrough] %d fund read(s) not started — %d earlier reads still "
            "running with nobody waiting (slow upstream): %s",
            len(held_back), len(_ORPHANS), held_back[:10],
        )
    if tasks:
        try:
            await asyncio.wait(set(tasks.values()), timeout=max(0.0, budget_seconds))
        except asyncio.CancelledError:
            for t in tasks.values():
                if not t.done():
                    _ORPHANS.add(t)
            raise
    for sym, t in tasks.items():
        if not t.done():
            _ORPHANS.add(t)
            out[sym] = not_read(sym, REASON_PENDING)
        elif t.cancelled() or t.exception() is not None:
            out[sym] = not_read(sym, REASON_UNAVAILABLE)
        else:
            out[sym] = parse_fund(sym, t.result())
    return {sym: out[sym] for sym in wanted}


async def shutdown_fund_reads(timeout: float = 2.0) -> None:
    """Cancel every fund read still running (waited on or orphaned) and wait, bounded, for
    it to unwind. For the lifespan teardown, BEFORE `close_fmp_client()`: these reads are
    loose tasks, so nothing else cancels them."""
    loop = asyncio.get_running_loop()
    tasks = [t for t in set(_READS.values()) | set(_ORPHANS)
             if not t.done() and t.get_loop() is loop]
    for task in tasks:
        task.cancel()
    if tasks:
        _done, pending = await asyncio.wait(tasks, timeout=timeout)
        if pending:
            logger.warning(
                "[portfolio_lookthrough] %d fund read(s) still unwinding after %.1fs at "
                "shutdown", len(pending), timeout,
            )
    logger.info("[portfolio_lookthrough] shutdown: cancelled %d fund read(s)", len(tasks))


def summarize(views: Mapping[str, FundView]) -> Dict[str, int]:
    """Counts for the one log line per look-through."""
    counts = {"split": 0, "looked_through": 0, "whole": 0, "unavailable": 0,
              "pending": 0, "not_checked": 0, "no_breakdown": 0}
    for fv in views.values():
        if fv.sectors_split:
            counts["split"] += 1
        if fv.holdings_looked_through:
            counts["looked_through"] += 1
        if fv.reason == REASON_PENDING:
            counts["pending"] += 1
        elif fv.reason == REASON_NOT_CHECKED:
            counts["not_checked"] += 1
        elif fv.reason == REASON_UNAVAILABLE:
            counts["unavailable"] += 1
        elif fv.reason == REASON_NO_BREAKDOWN:
            counts["no_breakdown"] += 1
        elif not fv.sectors_split and not fv.holdings_looked_through:
            counts["whole"] += 1
    return counts
