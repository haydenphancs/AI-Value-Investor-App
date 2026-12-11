"""Weekly AI portfolio digest — the deterministic FACTS (pure: no I/O, no settings).

Owner 2026-12-10 (decisions2.md "Digest"): a Pro/Max card under Portfolio Insights, generated
only on an explicit tap. CODE renders every number into fixed rows; the model writes only
number-free connecting text, which `portfolio_ai_compliance` checks. This module builds both
halves from data the service has already read:

  * the Portfolio Insights RESPONSE object (score, concentration, per-holding weights) —
    duck-typed and read defensively, because its v2 fields are Optional and still moving;
  * each holding's weekly move (`WeeklyMove`, read by the service from licensed FMP
    end-of-day bars or CoinGecko daily closes);
  * the earnings dates listed for the next 7 days (`EarningsEvent`);
  * the Caydex quality ratings already computed (`QualityMix`, cache peeks only).

What reaches the model (decisions2 "Portfolio AI — shared rules"): tickers, % weights,
sectors, industries, sizes, concentration, score, quality ratings, dated events and weekly
moves. NEVER a dollar amount, a share count, the portfolio's name or any free text the phone
supplied. Tickers and labels are re-validated here (`clean_ticker`, `clean_label`) before
they are sent anywhere: a value that does not look like one is dropped, never forwarded.

The covered week (`covered_week`) is the last COMPLETED Monday-Friday week in US Eastern
time; it flips at Saturday 00:00 ET. Its equity anchors come from `app/utils/market_hours`
(never a majority vote over bar dates): the week's last session is Friday, or the trading
day before it when Friday is a holiday (Good Friday); the "from" close is the trading day
before Monday. A bar must sit EXACTLY on both dates (`range_change_pct(tolerance_days=0)`),
otherwise the holding has "no weekly figure" — never a figure over a different window.
Crypto trades every day: its move is CoinGecko's daily close, Friday to Friday, labelled so.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from app.integrations.fmp_entitlements import is_blocked_symbol
from app.schemas.portfolio_digest import (
    SECTION_CONCENTRATION,
    SECTION_EMPTY,
    SECTION_EVENTS,
    SECTION_KEYS,
    SECTION_MOVERS,
    SECTION_OK,
    SECTION_QUALITY,
    SECTION_UNAVAILABLE,
    DigestRowResponse,
    DigestSectionResponse,
)
from app.services.asset_class import uses_coingecko_price
from app.services.portfolio_digest_claims import ClaimFacts, weekday_name
from app.services.portfolio_lookthrough import is_transient_reason
from app.services.price_window import range_change_pct, series_from_rows
from app.utils.market_hours import ET, is_trading_day, previous_trading_day

# Bump with any change to what the facts SAY (rows, notes, the model payload's shape): the
# service folds it into DIGEST_VERSION, so a cached digest built under the old facts reads
# "outdated" instead of being served as current.
# 2 (2026-12-10): a read failure is "Not known", apart from "No weekly figure"; each mover row
# carries its direction; the claim facts.
# 3 (2026-12-10 review): ONE holding order (`holding_order`) for the payload's `holdings`, the
# "Largest holding" row and the claim check — a near-tie no longer lists another ticker first.
FACTS_VERSION = 3

# Mirrors `portfolio_insights_service.MIN_HOLDINGS` (a test pins the two equal): below it
# the insights answer is None and there is nothing to describe.
MIN_HOLDINGS = 2

MOVERS_SHOWN = 5             # mover rows on the card (largest absolute weekly move first)
MOVES_MAX_SYMBOLS = 15       # holdings whose weekly move is read (largest weight first)
FACTS_MAX_HOLDINGS = 20      # holdings listed to the model (largest weight first)
EVENTS_DAYS = 7              # earnings window: today .. today + 6 (ET)
NO_FIGURE_LISTED = 8         # tickers named in the "No weekly figure" note before "+N more"

ROUTE_FMP = "fmp"
ROUTE_COINGECKO = "coingecko"
ROUTE_BLOCKED = "blocked"    # outside the FMP licence (index, commodity code, FX)
ROUTE_INVALID = "invalid"    # not a symbol we will send anywhere

SOURCE_FMP = "fmp_eod"
SOURCE_COINGECKO = "coingecko_daily"

REASON_NO_BARS = "no_bars"            # read fine, no bar exactly on both anchor dates
REASON_UNLICENSED = "unlicensed"      # ROUTE_BLOCKED / ROUTE_INVALID
REASON_NO_SESSION = "no_session"      # the covered week had no trading session at all
REASON_READ_FAILED = "read_failed"    # the price read raised or timed out
REASON_NOT_CHECKED = "not_checked"    # beyond MOVES_MAX_SYMBOLS

TIMING_BEFORE_OPEN = "before_open"
TIMING_AFTER_CLOSE = "after_close"

# The Caydex quality bands and dimensions (pinned equal to portfolio_insights_service's
# QUALITY_BUCKETS / QUALITY_DIMENSIONS labels by a test). The claim checks recognise them even
# when the ratings could not be read, so a rating claim then is refused, never unchecked.
QUALITY_BAND_LABELS: Tuple[str, ...] = ("Solid or High", "Moderate", "Soft or Low", "Not rated")
QUALITY_DIMENSION_LABELS: Tuple[str, ...] = ("Financial Health", "Growth", "Profitability")
QUALITY_NOT_RATED = "Not rated"
# A rating whose cache read FAILED (not a miss: a miss is "Not rated"). Kept apart so a failed
# read is never shown as a fact about the holding, and the digest is cached briefly.
QUALITY_NOT_KNOWN = "Not known"

SECTION_TITLES: Dict[str, str] = {
    SECTION_CONCENTRATION: "Where the value sits",
    SECTION_MOVERS: "This week's moves",
    SECTION_EVENTS: "Earnings in the next 7 days",
    SECTION_QUALITY: "Caydex quality ratings",
}

# The model's answer fields, in order. `headline` + one text per section.
FIELD_HEADLINE = "headline"
ANSWER_FIELDS: Tuple[str, ...] = (FIELD_HEADLINE,) + SECTION_KEYS


# ── The covered week ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CoveredWeek:
    """The last completed Monday-Friday week (ET) and its price anchors."""

    label: str                       # ISO week of `monday`, "YYYY-Www"
    monday: date
    friday: date
    prev_session: date               # the trading day before Monday: the "from" close
    last_session: Optional[date]     # Friday, or the trading day before it; None = no session
    flips_at: datetime               # aware (ET): the next Saturday 00:00

    @property
    def crypto_start(self) -> date:
        return self.friday - timedelta(days=7)

    @property
    def crypto_end(self) -> date:
        return self.friday


def covered_week(now: datetime) -> CoveredWeek:
    """The week a digest generated at `now` covers. `now` must be timezone-aware.

    Saturday 00:00 ET is the flip: from that instant the week that just ended is covered;
    until then (all of Mon-Fri) it is the week before."""
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("covered_week: `now` must be a timezone-aware datetime")
    today = now.astimezone(ET).date()
    saturday = today - timedelta(days=(today.weekday() - 5) % 7)
    friday = saturday - timedelta(days=1)
    monday = friday - timedelta(days=4)
    last = friday if is_trading_day(friday) else previous_trading_day(friday)
    iso_year, iso_week, _ = monday.isocalendar()
    return CoveredWeek(
        label=f"{iso_year:04d}-W{iso_week:02d}",
        monday=monday,
        friday=friday,
        prev_session=previous_trading_day(monday),
        last_session=last if last >= monday else None,
        flips_at=datetime.combine(saturday + timedelta(days=7), time(0, 0), tzinfo=ET),
    )


# ── Entered holdings + the cache key's hash ──────────────────────────────────────────────


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _canon_decimal(value: Any, places: int) -> str:
    """A stable text form of an entered number. A value that is present but not a finite
    number keeps a marker of its own, so two different garbage values never share a hash
    with a clean row."""
    f = _finite(value)
    if f is None:
        return "nan"
    try:
        d = Decimal(repr(f)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return "nan"
    if d == 0:
        d = abs(d)   # "-0.00" and "0.00" are the same entry
    return format(d, "f")


def is_entered(row: Mapping[str, Any]) -> bool:
    """Mirrors `PortfolioInsightsService._read_portfolio`: a ticker with shares entered (any
    value) or a positive amount. A test pins the two predicates to the same rows."""
    if not isinstance(row, Mapping) or not str(row.get("ticker") or "").strip():
        return False
    if row.get("shares") is not None:
        return True
    mv = _finite(row.get("market_value"))
    return mv is not None and mv > 0


def entered_rows(rows: Iterable[Any]) -> List[Dict[str, Optional[str]]]:
    """The ENTERED rows as canonical text: ticker (upper), shares (8 dp), market_value (cents).
    Never a price or anything derived from one."""
    out: List[Dict[str, Optional[str]]] = []
    for row in rows or []:
        if not is_entered(row):
            continue
        out.append({
            "ticker": str(row.get("ticker")).strip().upper(),
            "shares": None if row.get("shares") is None else _canon_decimal(row.get("shares"), 8),
            "market_value": (
                None if row.get("market_value") is None
                else _canon_decimal(row.get("market_value"), 2)
            ),
        })
    return out


def holdings_hash(rows: Sequence[Mapping[str, Optional[str]]]) -> str:
    """sha256 over the sorted ENTERED rows (ticker, shares, market_value to the cent) and
    their count. A price change never moves it; an edited amount or share count does."""
    canon = sorted(
        (str(r.get("ticker") or ""), str(r.get("shares")), str(r.get("market_value")))
        for r in rows
    )
    payload = json.dumps({"v": 1, "n": len(canon), "rows": canon}, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ── Sanitising what may be sent to the model ─────────────────────────────────────────────

_TICKER_RE = re.compile(r"[A-Z0-9][A-Z0-9.\-^=]{0,14}")
_DASHES = str.maketrans({c: "-" for c in "‐‑‒–—―−"})
_LABEL_RE = re.compile(r"[A-Za-z][A-Za-z &,.'()/+-]{0,59}")


def clean_ticker(raw: Any) -> Optional[str]:
    """An upper-case symbol, or None when the value does not look like one."""
    if not isinstance(raw, str):
        return None
    t = raw.strip().upper()
    return t if _TICKER_RE.fullmatch(t) else None


def clean_label(raw: Any) -> Optional[str]:
    """A sector / industry / size label safe to show and to send: letters, spaces and a few
    marks, at most 60 characters. Anything else is None (dropped, never forwarded)."""
    if not isinstance(raw, str):
        return None
    s = unicodedata.normalize("NFKC", raw).translate(_DASHES)
    s = "".join(ch for ch in s if unicodedata.category(ch)[0] != "C")
    s = re.sub(r"\s+", " ", s).strip()
    return s if s and _LABEL_RE.fullmatch(s) else None


# ── Weekly moves ─────────────────────────────────────────────────────────────────────────


def price_route(symbol: Any) -> str:
    """Where a holding's weekly closes come from. CoinGecko for a crypto PAIR ("BTCUSD"; a bare
    "BTC" is the listed ETF on FMP), licensed FMP end-of-day bars for equities and ETFs, and
    nothing for a symbol outside the FMP licence."""
    t = clean_ticker(symbol)
    if t is None:
        return ROUTE_INVALID
    if uses_coingecko_price(t):
        return ROUTE_COINGECKO
    if is_blocked_symbol(t):
        return ROUTE_BLOCKED
    return ROUTE_FMP


def move_window(route: str, week: CoveredWeek) -> Optional[Tuple[date, date]]:
    """The (from, to) close dates a route's weekly move spans, or None when it has none."""
    if route == ROUTE_COINGECKO:
        return week.crypto_start, week.crypto_end
    if route == ROUTE_FMP and week.last_session is not None:
        return week.prev_session, week.last_session
    return None


def weekly_change_from_rows(rows: Any, start: date, end: date) -> Optional[float]:
    """% change between the bars EXACTLY on `start` and `end`; None (never 0) otherwise.
    Finite or None: the result is memoised for the week, so a non-finite value must never
    get that far."""
    return _finite(range_change_pct(series_from_rows(rows), start, end, tolerance_days=0))


@dataclass(frozen=True)
class WeeklyMove:
    ticker: str
    change_pct: Optional[float]
    source: Optional[str] = None      # SOURCE_FMP | SOURCE_COINGECKO when a figure exists
    reason: Optional[str] = None      # a REASON_* when it does not


def rank_movers(moves: Iterable[WeeklyMove], weights: Mapping[str, float]) -> List[WeeklyMove]:
    """Moves with a figure, largest absolute move first; a tie goes to the larger weight,
    then to the ticker alphabetically, so the order never depends on read order."""
    with_figure = [
        m for m in moves
        if isinstance(m, WeeklyMove) and _finite(m.change_pct) is not None
    ]
    return sorted(
        with_figure,
        key=lambda m: (-abs(float(m.change_pct)), -float(weights.get(m.ticker, 0.0)), m.ticker),
    )


# ── Earnings + quality inputs ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class EarningsEvent:
    ticker: str
    day: date
    timing: Optional[str] = None      # TIMING_BEFORE_OPEN | TIMING_AFTER_CLOSE | None


@dataclass(frozen=True)
class QualityMix:
    """Counts per rating band, per dimension, over the `considered` largest holdings.
    `dimensions`: [(dimension label, [(band label, count), ...]), ...] in display order.
    `unread`: how many (dimension, holding) ratings could not be READ (counted under
    QUALITY_NOT_KNOWN); any > 0 makes the mix incomplete."""

    considered: int
    dimensions: Tuple[Tuple[str, Tuple[Tuple[str, int], ...]], ...] = ()
    band_labels: Tuple[str, ...] = ()
    unread: int = 0

    def any_rated(self, not_rated_label: str) -> bool:
        return any(
            count > 0 and band not in (not_rated_label, QUALITY_NOT_KNOWN)
            for _, bands in self.dimensions for band, count in bands
        )

    @property
    def complete(self) -> bool:
        return self.unread <= 0 and not any(
            band == QUALITY_NOT_KNOWN and count > 0
            for _, bands in self.dimensions for band, count in bands
        )


# ── Formatting (code renders every number) ───────────────────────────────────────────────


def _half_up(value: float, places: int = 1) -> Decimal:
    d = Decimal(repr(float(value))).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    return abs(d) if d == 0 else d


def fmt_pct(value: float, *, signed: bool = False) -> str:
    d = _half_up(value)
    if d == 0:
        return "0.0%"
    if signed:
        return f"+{d}%" if d > 0 else f"-{abs(d)}%"
    return f"{d}%"


def rendered_sign(value: Any) -> int:
    """+1 / -1 / 0 for a weekly figure AS RENDERED (one decimal, half up): "0.0%" is flat."""
    f = _finite(value)
    if f is None:
        return 0
    d = _half_up(f)
    return 1 if d > 0 else -1 if d < 0 else 0


_DIRECTION_WORD = {1: "up", -1: "down", 0: "flat"}


def fmt_day(d: date) -> str:
    """'Thu, Dec 17' — no zero padding, no platform-specific strftime flags."""
    return f"{d.strftime('%a')}, {d.strftime('%b')} {d.day}"


def _timing_text(timing: Optional[str]) -> str:
    if timing == TIMING_BEFORE_OPEN:
        return "Before the open"
    if timing == TIMING_AFTER_CLOSE:
        return "After the close"
    return "Time not announced"


def _list_tickers(tickers: Sequence[str]) -> str:
    shown = list(tickers[:NO_FIGURE_LISTED])
    rest = len(tickers) - len(shown)
    return ", ".join(shown) + (f" and {rest} more" if rest > 0 else "")


# ── The facts ────────────────────────────────────────────────────────────────────────────


@dataclass
class DigestFacts:
    week: CoveredWeek
    today: date
    holdings_count: int
    held: Tuple[str, ...]                          # the validator's `held`
    spans: Tuple[str, ...]                         # the validator's `facts_spans`
    sections: Dict[str, DigestSectionResponse]     # code-rendered rows; `text` empty
    model_payload: Dict[str, Any] = field(default_factory=dict)
    # False when any read FAILED (a weekly close, the calendar, a rating) or a held fund's
    # look-through read was still running or failed (`transient_funds`): the service then
    # caches the digest briefly, so the next tap after the outage re-reads instead of serving
    # the gap for the rest of the week.
    complete: bool = True
    claims: ClaimFacts = field(default_factory=ClaimFacts)
    # The held funds whose composition was not read for this answer because the read is
    # pending or failed (for the log line; any one makes `complete` False).
    transient_funds: Tuple[str, ...] = ()

    def section_has_data(self, key: str) -> bool:
        s = self.sections.get(key)
        return bool(s is not None and s.status == SECTION_OK)


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def scored_weights(insights: Any) -> Dict[str, float]:
    """ticker → 0..100 weight for the scored holdings of an insights answer (valid only)."""
    out: Dict[str, float] = {}
    for h in _get(insights, "holdings") or []:
        t = clean_ticker(_get(h, "ticker"))
        w = _finite(_get(h, "weight"))
        if t is None or w is None or w < 0 or w > 100.0001:
            continue
        if str(_get(h, "status") or "scored") != "scored":
            continue
        out[t] = max(out.get(t, 0.0), min(w, 100.0))
    return out


def by_weight(weights: Mapping[str, float]) -> List[str]:
    return [t for t, _ in sorted(weights.items(), key=lambda kv: (-kv[1], kv[0]))]


def holding_order(insights: Any, weights: Mapping[str, float]) -> List[str]:
    """THE holding order (2026-12-10 review): the payload's `holdings`, the claim check's
    `holding_rank` and the service's read order all use it, and it agrees with the "Largest
    holding" row. `weights` are the insights' ROUNDED (one decimal) weights, so a near-tie
    (49.99 % / 50.01 %) reads 50.0 / 50.0 and `by_weight` alone would break it by ticker name,
    while `concentration.largest_ticker` (the row, the payload's `largest_holding`) is ranked on
    the UNROUNDED weights. So that ticker goes first whenever it is a scored holding; the rest
    keep `by_weight`'s order."""
    rank = by_weight(weights)
    conc = _get(insights, "concentration")
    largest = clean_ticker(_get(conc, "largest_ticker")) if conc is not None else None
    if largest is not None and largest in rank and rank[0] != largest:
        rank.remove(largest)
        rank.insert(0, largest)
    return rank


def transient_funds(insights: Any) -> Tuple[str, ...]:
    """The held funds whose look-through read was still running or FAILED for this answer
    (`portfolio_lookthrough.is_transient_reason`: pending / unavailable — imported, never
    re-listed). Such a fund stays whole (one "Funds" slice) in the score and the sector rows,
    so a digest built on it describes an outage, not the week: `build_facts` marks it
    incomplete and the service keeps it for `PARTIAL_CACHE_SECONDS` only. A lasting reason
    (`no_breakdown`, `non_equity`, `shown_whole`) and the deterministic per-answer fund cap
    (`not_checked`) are facts about the book: they leave the digest complete.

    Read defensively: no `look_through` block (v1 scoring, or no fund held) = none. A block
    whose `funds` is not a list cannot say which fund was unread, so it counts as one unless
    its status is exactly "complete"."""
    lt = _get(insights, "look_through")
    if lt is None:
        return ()
    funds = _get(lt, "funds")
    if not isinstance(funds, (list, tuple)):
        return () if _get(lt, "status") == "complete" else ("?",)
    return tuple(
        clean_ticker(_get(fund, "symbol")) or "?"
        for fund in funds
        if is_transient_reason(_get(fund, "reason"))
    )


def _pct_ok(value: Any) -> Optional[float]:
    f = _finite(value)
    return f if f is not None and 0.0 <= f <= 100.0001 else None


def _concentration(insights: Any, spans: List[str]) -> Tuple[DigestSectionResponse, Dict[str, Any]]:
    rows: List[DigestRowResponse] = []
    payload: Dict[str, Any] = {}

    score = _get(insights, "score")
    if isinstance(score, int) and not isinstance(score, bool) and 0 <= score <= 100:
        label = clean_label(_get(insights, "message"))
        rows.append(DigestRowResponse(label="Diversification score", value=f"{score} / 100",
                                      detail=label))
        payload["score"] = score
        if label:
            payload["score_label"] = label
            spans.append(label)

    count = _get(insights, "holdings_count")
    if isinstance(count, int) and not isinstance(count, bool) and count > 0:
        rows.append(DigestRowResponse(label="Holdings counted", value=str(count)))
        payload["holdings_counted"] = count

    eff = _finite(_get(insights, "effective_holdings"))
    if eff is not None and eff > 0:
        rows.append(DigestRowResponse(label="Equal-size equivalent",
                                      value=f"{_half_up(eff)} holdings"))
        payload["equal_size_equivalent"] = float(_half_up(eff))

    conc = _get(insights, "concentration")
    if conc is not None:
        largest = clean_ticker(_get(conc, "largest_ticker"))
        largest_pct = _pct_ok(_get(conc, "largest_pct"))
        if largest and largest_pct is not None:
            rows.append(DigestRowResponse(label="Largest holding",
                                          value=f"{largest}, {fmt_pct(largest_pct)}",
                                          ticker=largest))
            payload["largest_holding"] = {"ticker": largest, "weight_pct": largest_pct}
        top3 = _pct_ok(_get(conc, "top3_pct"))
        if top3 is not None and isinstance(count, int) and count > 3:
            rows.append(DigestRowResponse(label="Top 3 holdings", value=fmt_pct(top3)))
            payload["top3_weight_pct"] = top3
        sector = clean_label(_get(conc, "top_sector"))
        sector_pct = _pct_ok(_get(conc, "top_sector_pct"))
        if sector and sector_pct is not None:
            rows.append(DigestRowResponse(label="Largest sector",
                                          value=f"{sector}, {fmt_pct(sector_pct)}"))
            payload["largest_sector"] = {"name": sector, "weight_pct": sector_pct}
            spans.append(sector)
            for ind in (_get(conc, "top_sector_industries") or [])[:1]:
                name = clean_label(_get(ind, "name"))
                pct = _pct_ok(_get(ind, "percentage"))
                if name and pct is not None:
                    rows.append(DigestRowResponse(label=f"Largest industry in {sector}",
                                                  value=f"{name}, {fmt_pct(pct)}"))
                    payload["largest_industry"] = {"name": name, "weight_pct": pct}
                    spans.append(name)

    sectors = _get(insights, "sector_count")
    if isinstance(sectors, int) and not isinstance(sectors, bool) and sectors > 0:
        rows.append(DigestRowResponse(label="Sectors", value=str(sectors)))
        payload["sector_count"] = sectors

    status = SECTION_OK if rows else SECTION_EMPTY
    payload["status"] = status
    note = "Percentages are shares of the value entered for the counted holdings."
    return (
        DigestSectionResponse(key=SECTION_CONCENTRATION, title=SECTION_TITLES[SECTION_CONCENTRATION],
                              status=status, rows=rows, note=note if rows else None),
        payload,
    )


def _shown_pct(m: WeeklyMove) -> float:
    """The ONE figure a mover row is built from (2026-12-10 review). The row's text, its
    `change_pct` (iOS colours by `rendered_sign(change_pct)`), the model's `direction` and the
    claim checker's sign (`_claim_facts` reads the row's `change_pct`) must all come from the
    same number: building the text from the raw value but sending it rounded to 4 places let
    raw 0.04996 read "0.0%" / "flat" while change_pct 0.05 rendered "+0.1%" and painted a gain."""
    return round(float(m.change_pct), 4)


def _movers(moves: Sequence[WeeklyMove], weights: Mapping[str, float], week: CoveredWeek,
            ) -> Tuple[DigestSectionResponse, Dict[str, Any]]:
    ranked = rank_movers(moves, weights)
    shown = ranked[:MOVERS_SHOWN]
    rows = [
        DigestRowResponse(
            label=m.ticker,
            value=fmt_pct(_shown_pct(m), signed=True),
            detail="CoinGecko daily close" if m.source == SOURCE_COINGECKO else None,
            ticker=m.ticker,
            change_pct=_shown_pct(m),
        )
        for m in shown
    ]
    def by_weight_of(items: Iterable[WeeklyMove]) -> List[str]:
        return [m.ticker for m in sorted(items, key=lambda m: (-float(weights.get(m.ticker, 0.0)),
                                                                m.ticker))]

    # A read that FAILED is "Not known" (the outage may end in a minute); a holding read fine
    # with no bar on an anchor date, an unlicensed symbol or a week with no session has "No
    # weekly figure". Never one line for both.
    no_figure = by_weight_of(
        m for m in moves
        if _finite(m.change_pct) is None and m.reason not in (REASON_NOT_CHECKED, REASON_READ_FAILED)
    )
    not_known = by_weight_of(
        m for m in moves if _finite(m.change_pct) is None and m.reason == REASON_READ_FAILED
    )
    not_checked = [m.ticker for m in moves if m.reason == REASON_NOT_CHECKED]
    checked = [m for m in moves if m.reason != REASON_NOT_CHECKED]
    failed = [m for m in checked if m.reason == REASON_READ_FAILED]

    if rows:
        status = SECTION_OK
    elif checked and len(failed) == len(checked):
        status = SECTION_UNAVAILABLE
    else:
        status = SECTION_EMPTY

    notes: List[str] = []
    if status == SECTION_UNAVAILABLE:
        notes.append("Not known: the weekly closes could not be read just now.")
    else:
        if week.last_session is not None:
            notes.append(
                f"Change from the {fmt_day(week.prev_session)} close to the "
                f"{fmt_day(week.last_session)} close."
            )
        else:
            notes.append("The market had no session in the covered week.")
        if any(m.source == SOURCE_COINGECKO for m in shown):
            notes.append(
                f"Crypto: CoinGecko daily close, {fmt_day(week.crypto_start)} to "
                f"{fmt_day(week.crypto_end)} (UTC day)."
            )
        if not_known:
            notes.append(f"Not known (could not be read just now): {_list_tickers(not_known)}.")
        if no_figure:
            notes.append(f"No weekly figure: {_list_tickers(no_figure)}.")
        if not_checked:
            notes.append(f"Moves are read for the {MOVES_MAX_SYMBOLS} largest holdings.")

    payload: Dict[str, Any] = {
        "status": status,
        "rows": [
            {"ticker": m.ticker, "weekly_change_pct": round(_shown_pct(m), 2),
             "direction": _DIRECTION_WORD[rendered_sign(_shown_pct(m))], "source": m.source}
            for m in shown
        ],
        "no_weekly_figure": no_figure,
        "not_known": not_known,
    }
    return (
        DigestSectionResponse(key=SECTION_MOVERS, title=SECTION_TITLES[SECTION_MOVERS],
                              status=status, rows=rows, note=" ".join(notes) or None),
        payload,
    )


def _events(events: Optional[Sequence[EarningsEvent]], held: Sequence[str], today: date,
            ) -> Tuple[DigestSectionResponse, Dict[str, Any]]:
    """`events` None = the calendar could not be read: "Not known", never "none listed"."""
    title = SECTION_TITLES[SECTION_EVENTS]
    if events is None:
        return (
            DigestSectionResponse(
                key=SECTION_EVENTS, title=title, status=SECTION_UNAVAILABLE,
                note="Not known: the earnings calendar could not be read just now.",
            ),
            {"status": SECTION_UNAVAILABLE},
        )
    held_set = set(held)
    last = today + timedelta(days=EVENTS_DAYS - 1)
    seen = set()
    kept: List[EarningsEvent] = []
    for e in events:
        if not isinstance(e, EarningsEvent) or not isinstance(e.day, date):
            continue
        t = clean_ticker(e.ticker)
        if t is None or t not in held_set or not (today <= e.day <= last) or (t, e.day) in seen:
            continue
        seen.add((t, e.day))
        kept.append(EarningsEvent(t, e.day, e.timing))
    kept.sort(key=lambda e: (e.day, e.ticker))
    rows = [
        DigestRowResponse(label=e.ticker, value=fmt_day(e.day), detail=_timing_text(e.timing),
                          ticker=e.ticker)
        for e in kept
    ]
    status = SECTION_OK if rows else SECTION_EMPTY
    note = (
        f"Dates as listed on {fmt_day(today)}; companies can move them."
        if rows else
        f"No earnings reports are listed for these holdings from {fmt_day(today)} "
        f"to {fmt_day(last)}."
    )
    payload = {
        "status": status,
        "as_of": today.isoformat(),
        "rows": [
            {"ticker": e.ticker, "date": e.day.isoformat(), "weekday": e.day.strftime("%A"),
             "timing": e.timing or "not_announced"}
            for e in kept
        ],
    }
    return (
        DigestSectionResponse(key=SECTION_EVENTS, title=title, status=status, rows=rows, note=note),
        payload,
    )


def _quality(mix: Optional[QualityMix], not_rated_label: str,
             ) -> Tuple[DigestSectionResponse, Dict[str, Any]]:
    """`mix` None = the ratings could not be read: "Not known"."""
    title = SECTION_TITLES[SECTION_QUALITY]
    if mix is None:
        return (
            DigestSectionResponse(
                key=SECTION_QUALITY, title=title, status=SECTION_UNAVAILABLE,
                note="Not known: the Caydex ratings could not be read just now.",
            ),
            {"status": SECTION_UNAVAILABLE},
        )
    rows: List[DigestRowResponse] = []
    dims_payload: List[Dict[str, Any]] = []
    for label, bands in mix.dimensions:
        parts = [f"{count} {band}" for band, count in bands if count > 0]
        if not parts:
            continue
        rows.append(DigestRowResponse(label=label, value=" · ".join(parts)))
        dims_payload.append({"dimension": label, "counts": {b: c for b, c in bands if c > 0}})
    if rows and mix.any_rated(not_rated_label):
        status = SECTION_OK
        note = (
            f"Ratings Caydex has already computed for the {mix.considered} largest holdings; "
            f"one not computed yet reads {not_rated_label}."
        )
        if not mix.complete:
            note += f" {QUALITY_NOT_KNOWN}: a rating that could not be read just now."
    elif not mix.complete:
        # Nothing rated among what WAS read, and some ratings were not read: whether any holding
        # is rated is not known — never "none computed".
        status = SECTION_UNAVAILABLE
        note = "Not known: some Caydex ratings could not be read just now."
    else:
        status = SECTION_EMPTY
        note = "No Caydex ratings are computed yet for these holdings."
    return (
        DigestSectionResponse(key=SECTION_QUALITY, title=title, status=status,
                              rows=rows if status == SECTION_OK else [], note=note),
        {"status": status, "holdings_considered": mix.considered,
         "dimensions": dims_payload if status == SECTION_OK else []},
    )


def build_facts(
    insights: Any,
    *,
    week: CoveredWeek,
    today: date,
    entered_tickers: Sequence[str],
    moves: Sequence[WeeklyMove],
    events: Optional[Sequence[EarningsEvent]],
    quality: Optional[QualityMix],
    quality_not_rated_label: str = "Not rated",
) -> DigestFacts:
    """Assemble the code-rendered sections and the model's payload from what was read."""
    spans: List[str] = []
    weights = scored_weights(insights)
    rank = holding_order(insights, weights)   # ONE order: payload, row and claim check

    held_list: List[str] = []
    for t in list(entered_tickers) + [_get(h, "ticker") for h in (_get(insights, "holdings") or [])]:
        c = clean_ticker(t)
        if c and c not in held_list:
            held_list.append(c)

    holdings_payload: List[Dict[str, Any]] = []
    by_ticker = {clean_ticker(_get(h, "ticker")): h for h in (_get(insights, "holdings") or [])}
    for t in rank[:FACTS_MAX_HOLDINGS]:
        h = by_ticker.get(t)
        item: Dict[str, Any] = {"ticker": t, "weight_pct": round(weights[t], 1)}
        sector = clean_label(_get(h, "sector")) if h is not None else None
        size = clean_label(_get(h, "size")) if h is not None else None
        if sector:
            item["sector"] = sector
            spans.append(sector)
        if size:
            item["size"] = size
            spans.append(size)
        holdings_payload.append(item)

    conc_section, conc_payload = _concentration(insights, spans)
    movers_section, movers_payload = _movers(moves, weights, week)
    events_section, events_payload = _events(events, held_list, today)
    quality_section, quality_payload = _quality(quality, quality_not_rated_label)
    if quality is not None:
        spans.extend(label for label, _ in quality.dimensions)
        spans.extend(quality.band_labels)

    spans.extend(held_list)
    spans.extend(SECTION_TITLES.values())
    spans.extend(["Caydex", "CoinGecko"])

    count = _get(insights, "holdings_count")
    holdings_count = count if isinstance(count, int) and not isinstance(count, bool) and count > 0 \
        else len(weights)

    payload = {
        "week": {
            "from": week.monday.isoformat(),
            "to": week.friday.isoformat(),
        },
        "holdings": holdings_payload,
        SECTION_CONCENTRATION: conc_payload,
        SECTION_MOVERS: movers_payload,
        SECTION_EVENTS: events_payload,
        SECTION_QUALITY: quality_payload,
    }
    unique_spans = tuple(dict.fromkeys(s for s in spans if isinstance(s, str) and len(s) >= 2))
    unread_funds = transient_funds(insights)
    complete = (
        not any(isinstance(m, WeeklyMove) and m.reason == REASON_READ_FAILED for m in moves)
        and events is not None
        and quality is not None and quality.complete
        and all(sec.status != SECTION_UNAVAILABLE
                for sec in (conc_section, movers_section, events_section, quality_section))
        # A fund read still running or failed: the score and the "Funds" sector row describe
        # the outage, and the next load (once the fund build lands) splits it.
        and not unread_funds
    )
    claims = _claim_facts(
        insights, rank=rank, held=held_list, movers_section=movers_section,
        events_section=events_section, events_payload=events_payload, quality=quality,
        quality_section=quality_section, spans=unique_spans,
    )
    return DigestFacts(
        week=week,
        today=today,
        holdings_count=holdings_count,
        held=tuple(held_list),
        spans=unique_spans,
        sections={
            SECTION_CONCENTRATION: conc_section,
            SECTION_MOVERS: movers_section,
            SECTION_EVENTS: events_section,
            SECTION_QUALITY: quality_section,
        },
        model_payload=payload,
        complete=complete,
        claims=claims,
        transient_funds=unread_funds,
    )


def _claim_facts(insights: Any, *, rank: Sequence[str], held: Sequence[str],
                 movers_section: DigestSectionResponse, events_section: DigestSectionResponse,
                 events_payload: Mapping[str, Any], quality: Optional[QualityMix],
                 quality_section: DigestSectionResponse, spans: Sequence[str]) -> ClaimFacts:
    """What `portfolio_digest_claims` checks the model's sentences against: exactly what the
    card SHOWS (the mover rows, the event rows, the quality counts), never more."""
    signs: Dict[str, int] = {}
    shown: List[Tuple[str, float]] = []
    for r in movers_section.rows if movers_section.status == SECTION_OK else []:
        if r.ticker and _finite(r.change_pct) is not None:
            signs[r.ticker] = rendered_sign(r.change_pct)
            shown.append((r.ticker, float(r.change_pct)))
    gains = [t for t, v in sorted(shown, key=lambda tv: -tv[1]) if signs[t] > 0]
    drops = [t for t, v in sorted(shown, key=lambda tv: tv[1]) if signs[t] < 0]

    sector_labels: List[str] = []
    industry_labels: List[str] = []
    for h in _get(insights, "holdings") or []:
        sec = clean_label(_get(h, "sector"))
        if sec and sec not in sector_labels:
            sector_labels.append(sec)
    conc = _get(insights, "concentration")
    largest_sector = clean_label(_get(conc, "top_sector")) if conc is not None else None
    if largest_sector and largest_sector not in sector_labels:
        sector_labels.append(largest_sector)
    largest_industry = None
    for ind in ((_get(conc, "top_sector_industries") or []) if conc is not None else []):
        name = clean_label(_get(ind, "name"))
        if name and name not in industry_labels:
            industry_labels.append(name)
            largest_industry = largest_industry or name

    counts: Optional[Dict[str, Dict[str, int]]] = None
    considered = 0
    if quality is not None and quality_section.status == SECTION_OK:
        counts = {label: {band: int(n) for band, n in bands} for label, bands in quality.dimensions}
        considered = int(quality.considered)
    band_labels = tuple(dict.fromkeys(
        list(QUALITY_BAND_LABELS) + list(quality.band_labels if quality is not None else ())
        + [QUALITY_NOT_KNOWN]
    ))
    dim_labels = tuple(dict.fromkeys(
        list(QUALITY_DIMENSION_LABELS)
        + [label for label, _ in (quality.dimensions if quality is not None else ())]
    ))

    # The earnings rows exactly as shown (the payload carries the same rows, deduplicated).
    ev_map: Optional[Dict[str, frozenset]] = None
    if events_section.status == SECTION_OK:
        tmp: Dict[str, set] = {}
        for row in events_payload.get("rows") or []:
            try:
                day = date.fromisoformat(str(row.get("date")))
            except ValueError:
                continue
            timing = row.get("timing")
            tmp.setdefault(str(row.get("ticker")), set()).add(
                (weekday_name(day), timing if timing in (TIMING_BEFORE_OPEN, TIMING_AFTER_CLOSE) else None)
            )
        ev_map = {t: frozenset(v) for t, v in tmp.items()}

    # Labels the claim check treats as plain names: everything the facts show except the held
    # tickers (a ticker is matched case-SENSITIVELY as a ticker, never as a label).
    held_set = set(held)
    other_labels = tuple(sp for sp in spans if sp not in held_set and clean_ticker(sp) != sp)

    return ClaimFacts(
        held=tuple(held),
        mover_signs=signs,
        mover_rank=tuple(t for t, _ in shown),
        gain_rank=tuple(gains),
        drop_rank=tuple(drops),
        holding_rank=tuple(rank),          # `holding_order`: the row's ticker first
        largest_sector=largest_sector,
        sector_labels=tuple(sector_labels),
        largest_industry=largest_industry,
        industry_labels=tuple(industry_labels),
        other_labels=tuple(other_labels),
        quality_counts=counts,
        quality_considered=considered,
        dimension_labels=dim_labels,
        band_labels=band_labels,
        events=ev_map,
    )
