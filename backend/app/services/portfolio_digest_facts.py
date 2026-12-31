"""Weekly AI portfolio digest — the deterministic FACTS (pure: no I/O, no settings).

Owner 2026-12-10 (decisions2.md "Digest"): a Pro/Max card under Portfolio Insights, generated
only on an explicit tap. Owner 2026-12-12 ("only keep those two"): the digest has TWO parts.

  * **Top Movers** — the largest weekly moves among the holdings, each with WHY it moved, and an
    Insight summing the week up (owner 2026-12-13: "Cay AI writes it", "Summary and rows"). Cay AI
    WRITES one short reason per mover from that stock's SOURCES — the Updates tab's MOVE card for
    the week (`card_reason` + `card_points`) or the week's news articles (`news_items`, headline
    and snippet) — and the summary from those sources plus the week's market and sector CONTEXT
    (`context_payload`); `portfolio_digest_writing` checks every written line in code. A mover
    with no written reason gets code's sector line when its sector fund moved the same way
    (`sector_line`), else "No news found that explains this move." No headline is shown.
  * **Snapshot ratings** — the portfolio's five Snapshot points (the radar's value-weighted
    levels, `portfolio_insights_service.RADAR_AXES`) now, against the ratings saved with the
    previous summary ("Soft → Moderate"; `snapshot_changes`), and what drove each change.

CODE renders every row; the Snapshot sentences are code's (`portfolio_digest_sentences`) and the
model only picks their ids. This module builds the rows and the model's payload from data the
service has already read. What reaches the model: tickers, sectors, weekly % moves (holdings,
the broad market fund, sector funds, Bitcoin), news headlines and snippets (licensed FMP news),
the Updates card's text and the code-written sentences. NEVER a dollar amount, a share count, the
portfolio's name or any free text the phone supplied; a ticker is re-validated here
(`clean_ticker`) before it is sent anywhere.

The covered week (`covered_week`) is the last COMPLETED Monday-Friday week in US Eastern
time; it flips at Saturday 00:00 ET. Its equity anchors come from `app/utils/market_hours`
(never a majority vote over bar dates): the week's last session is Friday, or the trading
day before it when Friday is a holiday (Good Friday); the "from" close is the trading day
before Monday. A bar must sit EXACTLY on both dates (`range_change_pct(tolerance_days=0)`),
otherwise the holding has "no weekly figure" — never a figure over a different window.
Crypto trades every day: its move is CoinGecko's daily close, Friday to Friday (UTC days). The
card does not say so (owner 2026-12-31); CoinGecko is credited on the app's Data Sources page.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from functools import lru_cache
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from app.integrations.fmp_entitlements import is_blocked_symbol
from app.schemas.portfolio_digest import (
    SECTION_EMPTY,
    SECTION_MOVERS,
    SECTION_OK,
    SECTION_SNAPSHOTS,
    SECTION_UNAVAILABLE,
    TREND_DOWN,
    TREND_SAME,
    TREND_UP,
    DigestRowResponse,
    DigestSectionResponse,
)
from app.services.asset_class import uses_coingecko_price
from app.services.price_window import range_change_pct, series_from_rows
from app.utils.market_hours import ET, is_trading_day, previous_trading_day

# Bump with any change to what the facts SAY (rows, notes, the model payload's shape): the
# service folds it into DIGEST_VERSION, so a cached digest built under the old facts reads
# "outdated" instead of being served as current.
# 2 (2026-12-10): a read failure is "Not known", apart from "No weekly figure"; each mover row
# carries its direction; the claim facts.
# 3 (2026-12-10 review): ONE holding order (`holding_order`) for the payload's `holdings`, the
# "Largest holding" row and the claim check — a near-tie no longer lists another ticker first.
# 4 (2026-12-12): a coin's weekly close is read by its base symbol (ETHUSD → ETH; every coin
# read "No weekly figure" before); the ratings count STOCKS only (an ETF, fund or coin has no
# Caydex rating and was counted "Not known"), and the ratings note says so.
# 5 (2026-12-12, owner "only keep those two"): two parts — the moves with their reasons and the
# five Snapshot points against the previous summary; concentration, earnings and the three
# rating bands are gone.
# 6 (2026-12-12 review): a mover's news is the week's own (a dated FMP read, never the Updates
# tab's few recent days); no headline that carries a rating, a price target or a price
# prediction; "No news found" only when the read reached the week's start; a failed rating build
# is "Not known yet"; reworded change / meaning sentences; server-owned AI labels.
# 9 (2026-12-13, owner "Top Movers"): the section is "Top Movers"; reasons are Cay AI's written
# lines (no headline, source or day shown); a code sector line; the "Reasons come from" note is
# gone; the label is "Insight".
# 10 (2026-12-13 review): a snippet loses its wire credit, byline and any sentence a headline
# could not carry; a context group under SECTOR_CONTEXT_MIN_PCT is sent as "flat" ("moved
# little"); the week's directions by name feed the written lines' direction check.
# 11 (2026-12-13 review, round 2): datelines and wire credits stripped, a dropped event sentence
# cuts the news, a held proxy keeps its row's direction, holding names checked.
# 12 (2026-12-13 review, round 3): holding names come from each holding's company name, never
# a headline guess (`holding_names`, `DigestFacts.names`); a source's headline ends its sentence
# before the snippet; a dateline is cut and a product lead kept; a standing rank is no news.
# 13 (2026-12-13, owner: remove "each point is the value...", "we already have it above"): the
# Snapshot ratings note no longer repeats the method or the coverage, which the Snapshots card
# just above draws; it keeps the week it compares with and the not-known notes.
# 14 (2026-12-18, owner "why we have compared with the summary for Nov 30 to Dec 4?"): the "Change
# from the …" and "Compared with the summary for …" notes are gone. The app draws the covered week
# beside both titles; only a comparison with an OLDER week than the one before says so, in the
# snapshots section's `subtitle` ("Since the week of Nov 16").
# Still 14 (2026-12-31, owner: the "Crypto: CoinGecko daily close, …" line is not needed): a new
# summary has no such note and a saved one loses it on read (`current_movers_note`), so both read
# the same. A bump would only have marked every saved summary as written in an earlier format.
FACTS_VERSION = 14

# Mirrors `portfolio_insights_service.MIN_HOLDINGS` (a test pins the two equal): below it
# the insights answer is None and there is nothing to describe.
MIN_HOLDINGS = 2

MOVERS_SHOWN = 5             # mover rows on the card (largest absolute weekly move first)
MOVES_MAX_SYMBOLS = 15       # holdings whose weekly move is read (largest weight first)
NO_FIGURE_LISTED = 8         # tickers named in the "No weekly figure" note before "+N more"
NEWS_PER_MOVER = 6           # headlines from the week offered to the model per mover
NEWS_READ_LIMIT = 50         # a mover's articles read from its move's window (one FMP page)
HEADLINE_MAX_CHARS = 200     # a longer headline is not offered (never cut: it would misquote)
SNIPPET_MAX_CHARS = 400      # an article's snippet offered to the model (cut at a word; never shown)
CARD_POINTS_MAX = 4          # an Updates move card's bullets offered as its source text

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

# What a mover row says when neither the Updates tab nor the week's news gives a reason.
NO_REASON_TEXT = "No news found that explains this move."

# The code-owned label iOS draws (with the spark icon) over Cay AI's part of a section
# (`ai_label`). Owner 2026-12-13: the icon and "Insight" only, on both sections. Movers: when
# the summary or any written reason is shown; snapshots: over the Insight, whenever it has text.
AI_LABEL = "Insight"

SECTION_TITLES: Dict[str, str] = {
    SECTION_MOVERS: "Top Movers",
    SECTION_SNAPSHOTS: "Snapshot ratings",
}

# Sector context (owner 2026-12-13, "Summary and rows"). Each GICS-style sector the insights
# name, and the sector fund whose weekly move stands for it (pinned equal to
# `FMPClient._SECTOR_ETFS` by a test); how a row says it; the broad market's fund; a coin's
# proxy (Bitcoin). A row's sector line needs the fund to have moved the SAME way by at least
# `SECTOR_CONTEXT_MIN_PCT` — a fact ("also fell"), never a cause.
SECTOR_FUNDS: Dict[str, str] = {
    "Technology": "XLK",
    "Healthcare": "XLV",
    "Financial Services": "XLF",
    "Consumer Cyclical": "XLY",
    "Communication Services": "XLC",
    "Industrials": "XLI",
    "Consumer Defensive": "XLP",
    "Energy": "XLE",
    "Real Estate": "XLRE",
    "Utilities": "XLU",
    "Basic Materials": "XLB",
}
SECTOR_PLAIN: Dict[str, str] = {
    "Technology": "Technology stocks",
    "Healthcare": "Healthcare stocks",
    "Financial Services": "Financial stocks",
    "Consumer Cyclical": "Consumer cyclical stocks",
    "Communication Services": "Communication services stocks",
    "Industrials": "Industrial stocks",
    "Consumer Defensive": "Consumer staples stocks",
    "Energy": "Energy stocks",
    "Real Estate": "Real estate stocks",
    "Utilities": "Utility stocks",
    "Basic Materials": "Materials stocks",
}
CRYPTO_SECTOR = "Crypto"
CRYPTO_PROXY = "BTCUSD"
CRYPTO_PROXY_NAME = "Bitcoin"
MARKET_FUND = "SPY"
MARKET_NAME = "The broad US stock market"
SECTOR_CONTEXT_MIN_PCT = 1.0

# The five Snapshot points, in the radar's order, labelled as the stock screen prints them
# (pinned equal to `portfolio_insights_service.RADAR_AXES` by a test). Owner 2026-12-12 ("All 5,
# fixed wording"): Price and Insiders & Ownership appear here ONLY as code-rendered rows and
# code-written sentences — never as model-written words.
SNAPSHOT_AXES: Tuple[Tuple[str, str], ...] = (
    ("profitability", "Profitability"),
    ("growth", "Growth"),
    ("price", "Price"),
    ("health", "Financial Health"),
    ("ownership", "Insiders & Ownership"),
)
SNAPSHOT_LABELS: Dict[str, str] = dict(SNAPSHOT_AXES)
# The stock detail screen's 1-5 names.
LEVEL_NAMES: Dict[int, str] = {5: "High", 4: "Solid", 3: "Moderate", 2: "Soft", 1: "Low"}
# The shape of `stored_snapshot` (saved in the cache row's `facts`; read back by `parse_stored`).
SNAPSHOT_STORE_VERSION = 1

# An axis's state in this summary (`AxisChange.state`): the three trends, or why there is none.
STATE_FIRST = "first"            # no earlier summary saved for this portfolio
STATE_NO_EARLIER = "no_earlier"  # an earlier summary, but this point had no full rating then
STATE_NOT_RATED = "not_rated"    # no holding is rated on this point now
STATE_UNKNOWN = "unknown"        # a rating still loading or not read just now: never compared
STATE_NO_BASELINE = "no_baseline"  # the last summary could not be read just now
STATE_NO_POINTS = "no_points"    # earlier summaries exist, none kept its ratings to compare

# What moved an axis (`Driver.kind`).
DRIVER_RATING = "rating"                  # a holding's own rating changed
DRIVER_ADDED = "added"                    # a holding entered since the last summary
DRIVER_REMOVED = "removed"                # a holding no longer entered
DRIVER_NOW_COUNTS = "now_counts"          # held both times; rated and counted now only
DRIVER_NO_LONGER_COUNTS = "no_longer"     # held both times; rated and counted then only
DRIVER_WEIGHT = "weight"                  # same rating, a larger or smaller share of the value
DRIVERS_PER_AXIS = 2

# The model's answer fields: the movers' summary it writes, the Snapshot sentences it picks,
# and a written reason per mover.
FIELD_SUMMARY = "summary"
FIELD_INSIGHT = "insight"
FIELD_REASONS = "reasons"
ANSWER_FIELDS: Tuple[str, ...] = (FIELD_SUMMARY, FIELD_INSIGHT, FIELD_REASONS)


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


def _number(value: Any) -> Optional[float]:
    """A finite int / float, else None: stricter than `_finite` (no "2.0" string), for figures
    this service computed itself (the market context)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return _finite(value)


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


def clean_ticker(raw: Any) -> Optional[str]:
    """An upper-case symbol, or None when the value does not look like one."""
    if not isinstance(raw, str):
        return None
    t = raw.strip().upper()
    return t if _TICKER_RE.fullmatch(t) else None


def clean_text(raw: Any, max_chars: int) -> Optional[str]:
    """Upstream text (a headline, a source name) safe to show and to send: NFKC, no control
    characters, single spaces, 2..`max_chars` characters. Too long is None — never cut, which
    would misquote it."""
    if not isinstance(raw, str):
        return None
    s = unicodedata.normalize("NFKC", raw)
    s = re.sub(r"\s+", " ", s)            # a line break or tab is a space, never glued
    s = "".join(ch for ch in s if unicodedata.category(ch)[0] != "C")
    s = re.sub(r"\s+", " ", s).strip()
    return s if 2 <= len(s) <= max_chars else None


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


def _list_tickers(tickers: Sequence[str]) -> str:
    shown = list(tickers[:NO_FIGURE_LISTED])
    rest = len(tickers) - len(shown)
    return ", ".join(shown) + (f" and {rest} more" if rest > 0 else "")


def fmt_weekday(d: date) -> str:
    """'Tue' — the day a headline was published, inside the covered week."""
    return d.strftime("%a")


def snapshots_subtitle(baseline_monday: Optional[date], week: Optional[date]) -> Optional[str]:
    """The week the Snapshot points are compared with, by its Monday ("Since the week of Nov 16"),
    when that is NOT simply the week before the covered one (`week`, its Monday): a missed week.
    None for the week before (the app draws the covered week itself) and when nothing is compared."""
    if baseline_monday is None:
        return None
    if week is not None and baseline_monday == week - timedelta(days=7):
        return None
    return f"Since the week of {baseline_monday.strftime('%b')} {baseline_monday.day}"


def week_monday(label: Any) -> Optional[date]:
    """The Monday of an ISO week label ("2026-W49"), or None when it is not one."""
    if not isinstance(label, str):
        return None
    m = re.fullmatch(r"(\d{4})-W(\d{2})", label)
    if not m:
        return None
    try:
        return date.fromisocalendar(int(m.group(1)), int(m.group(2)), 1)
    except ValueError:
        return None


# ── Reading upstream rows ────────────────────────────────────────────────────────────────


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _int_in(value: Any, lo: int, hi: int) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if lo <= value <= hi else None


def parse_instant(value: Any) -> Optional[datetime]:
    """An ISO-8601 instant (a trailing "Z" or an offset; a naive one is UTC, as the news and
    insight caches store them), aware; None when it is not one."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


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
    """THE holding order the service reads weekly moves in (largest weight first). `weights`
    are the insights' ROUNDED (one decimal) weights, so a near-tie (49.99 % / 50.01 %) reads
    50.0 / 50.0 and `by_weight` alone would break it by ticker name, while
    `concentration.largest_ticker` is ranked on the UNROUNDED weights: that ticker goes first
    whenever it is a scored holding; the rest keep `by_weight`'s order."""
    rank = by_weight(weights)
    conc = _get(insights, "concentration")
    largest = clean_ticker(_get(conc, "largest_ticker")) if conc is not None else None
    if largest is not None and largest in rank and rank[0] != largest:
        rank.remove(largest)
        rank.insert(0, largest)
    return rank


# ── Why each mover moved ─────────────────────────────────────────────────────────────────

# A headline that asks, ranks or advises states no cause ("Is X a buy?", "3 stocks to buy now").
# Never offered as a reason: a question or advice (`_ASKS_RE`), a ranking or numbered list of
# stocks ("3 Stocks That Can Double", "These 6 Stocks Are Green", "The best AI stock") unless it
# states a move and its cause ("Top AI stocks slide after DeepSeek …", "Nvidia, AMD among 5
# chip stocks hit by new export curbs": `_CAUSED_MOVE_RE`), and a law firm's solicitation of
# investors ("INVESTOR ALERT: … Law Firm Investigates", "Lead Plaintiff Deadline", "If You Lost
# Money … Contact … LLP"): an advertisement, never a cause, and it crowded the real headlines
# out of the per-mover cap (live, 2026-12-12: three of INTC's six). "LLP", "law firm" and "lost
# money" count only beside an ad's own words (2026-12-12 re-review: "Ernst & Young LLP resigns
# as auditor" and "Rivian lost money on every vehicle" are causes). A real lawsuit, ruling or
# settlement headline carries none of these markers and stays. So do a company named "Best
# Buy" ("Best Buy Stock Sinks After Weak Guidance": a list is PLURAL, or "the best … stock")
# and an index's member count ("S&P 500 stocks slide", "Dow 30 stocks").
_INDEX_COUNT = r"(?<!s&p )(?<!nasdaq )(?<!dow )(?<!russell )(?<!stoxx )(?<!ftse )(?<!nikkei )"
_ASKS_RE = re.compile(
    r"\?|\b(?:should you|stocks? to (?:buy|sell|watch|own)|buy now|sell now|buy the dip)\b",
    re.IGNORECASE,
)
_LIST_RE = re.compile(
    r"\b(?:(?:top|best) (?:\w+ ){0,2}stocks|(?:the|a|my|our|one) (?:top|best) (?:\w+ )?stock|"
    + _INDEX_COUNT + r"\d+ (?:\w+ ){0,2}stocks)\b",
    re.IGNORECASE,
)
_AD_RE = re.compile(
    r"\b(?:(?:investor|shareholder|stockholder) alert|lead plaintiff|"
    r"recover(?:ing)? (?:your )?losses|encouraged to contact|investigates claims|"
    r"(?:alerts|reminds) investors|securities fraud class action|"
    # live 2026-12-12: "ROSEN, SKILLED TRIAL ATTORNEYS, Encourages Intel Corporation Investors
    # to Secure Counsel Before Important Deadline" reached the offered list.
    r"secure counsel|investor rights law firm|"
    r"(?:investors|shareholders|stockholders) (?:have|has) (?:an |the )?opportunity to|"
    r"(?:investors|shareholders|stockholders) (?:with|who suffered) "
    r"(?:substantial |significant |large )?losses)\b",
    re.IGNORECASE,
)
_AD_MARKER_RE = re.compile(r"\b(?:law firm|llp|lost money)\b", re.IGNORECASE)
_AD_CONTEXT_RE = re.compile(
    r"\b(?:investors?|shareholders?|stockholders?|class action|lawsuits?|investigat\w*|"
    r"deadline|contact|counsel|encourag\w*|remind\w*|alerts?|losses|recover\w*|attorneys?|"
    r"plaintiffs?)\b",
    re.IGNORECASE,
)
# A price move, in the words headlines use (explicit forms: "surg\w*" would read "surgical").
_MOVE_WORDS = (
    r"(?:plung(?:e|es|ed|ing)|plummet(?:s|ed|ing)?|soar(?:s|ed|ing)?|surg(?:e|es|ed|ing)|"
    r"jump(?:s|ed|ing)?|fall(?:s|ing)?|fell|drop(?:s|ped|ping)?|slid(?:e|es|ing)?|"
    r"sink(?:s|ing)?|sank|sunk|tumbl(?:e|es|ed|ing)|rall(?:y|ies|ied|ying)|climb(?:s|ed|ing)?|"
    r"ris(?:e|es|ing|en)|rose|slump(?:s|ed|ing)?|crash(?:es|ed|ing)?|rebound(?:s|ed|ing)?|"
    r"spik(?:e|es|ed|ing)|tank(?:ed|ing)|sell[\s-]?offs?|selloffs?|slip(?:s|ped|ping)?|"
    r"skid(?:s|ded|ding)?|retreat(?:s|ed|ing)?|declin(?:e|es|ed|ing)|gain(?:s|ed|ing)?|"
    r"lower|higher|hit\s+(?:by|hard))"
)
_MOVE_RE = re.compile(r"\b" + _MOVE_WORDS + r"\b", re.IGNORECASE)
# A list that states a move AND its cause names a market event, not a ranking.
_CAUSED_MOVE_RE = re.compile(
    r"\bhit\s+by\b|\b" + _MOVE_WORDS + r"\b[^.;:!?]{0,60}?\b(?:after|as|amid|following|over|"
    r"despite|due\s+to|on(?!\s+(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day|the\s+(?:day|week)|"
    r"(?:the\s+)?(?:day|week|session|wall\s+street)\b)))\b",
    re.IGNORECASE,
)
# A move in ONE direction, for offering first the headlines that report the mover's own move
# ("CoreWeave shares tumble after Nvidia warns …" — live 2026-12-12, it lost its slot to each
# day's newest commentary).
_DOWN_MOVE_RE = re.compile(
    r"\b(?:plung(?:e|es|ed|ing)|plummet(?:s|ed|ing)?|fall(?:s|ing)?|fell|drop(?:s|ped|ping)?|"
    r"slid(?:e|es|ing)?|sink(?:s|ing)?|sank|sunk|tumbl(?:e|es|ed|ing)|slump(?:s|ed|ing)?|"
    r"crash(?:es|ed|ing)?|tank(?:s|ed|ing)?|sell[\s-]?offs?|selloffs?|slip(?:s|ped|ping)?|"
    r"skid(?:s|ded|ding)?|retreat(?:s|ed|ing)?|declin(?:e|es|ed|ing)|lower|hit\s+(?:by|hard))\b",
    re.IGNORECASE,
)
_UP_MOVE_RE = re.compile(
    r"\b(?:soar(?:s|ed|ing)?|surg(?:e|es|ed|ing)|jump(?:s|ed|ing)?|rall(?:y|ies|ied|ying)|"
    r"climb(?:s|ed|ing)?|ris(?:e|es|ing|en)|rose|rebound(?:s|ed|ing)?|spik(?:e|es|ed|ing)|"
    r"gain(?:s|ed|ing)?|higher)\b",
    re.IGNORECASE,
)


def reports_move(headline: str, sign: int) -> bool:
    """Whether `headline` reports a price move in the direction of `sign` (1 up, -1 down) and
    none the other way ("beats … but shares fall" is a fall, never a rise)."""
    same, other = (_UP_MOVE_RE, _DOWN_MOVE_RE) if sign > 0 else (_DOWN_MOVE_RE, _UP_MOVE_RE)
    return sign != 0 and bool(same.search(headline)) and not other.search(headline)


# An EVENT a refused headline may report — an analyst action or a price move — so it may be
# the very cause of the week's move (`news_withheld`).
_EVENT_RE = re.compile(
    r"\b(?:" + _MOVE_WORDS + r"|upgrad\w*|downgrad\w*|initiat\w*|reiterat\w*|price\s+target|"
    r"targets?|ratings?|rated|zacks\s+rank|outperform|underperform|overweight|underweight)\b",
    re.IGNORECASE,
)

# A headline that carries a CALL on a stock is never shown either (2026-12-12 review): the
# summary "never recommends trades" (the support page), and quoting someone else's call would —
# an analyst's rating ("upgrades Intel to Buy", "rated Outperform at Citi", "Is a Strong Buy"),
# "Better Buy", "Buy, Sell, or Hold", a valuation verdict ("undervalued", "overbought"), or a
# prediction of the share price ("could double", "may fall 50%"). A rating word counts only
# where a rating sits — "to" / "at" a rating after a rating verb, at a clause's end or before
# "from" / "at" / "by" …, or after "rated" / "is a" — so a deal, a plan or a central bank stays
# ("agrees to buy Informatica", "moves to sell its stake", "to hold an investor day", "Fed cuts
# rates, signals hold"); so does a downgrade that names no rating ("Morgan Stanley downgrades
# Intel"). "Hold" and "Neutral" follow only an analyst's own verbs (upgrade, initiate …): "Fed
# moves to neutral" is policy. A price target, "upside" / "downside" and an imperative ("Sell
# Intel before …") are the advice scan's own rules (`_HEADLINE_SCAN_RULES`).
_RATING_STRONG = (
    r"(?:buy|sell|outperform|underperform|overweight|underweight|equal[\s-]?weight|"
    r"market[\s-]?perform|sector[\s-]?perform|peer[\s-]?perform)"
)
_RATING_ANY = r"(?:" + _RATING_STRONG + r"|hold(?!\s+on\b)|neutral)"
_RATING_END = (
    r"(?=\s*(?:$|[,.;:!)|'\"‘’“”–—-]|"
    r"(?:from|rating|ratings|on|after|amid|citing|in|at|by|with|as|says?|said|right|now|today)\b))"
)
_RATED_TO = r"\b[^.;:!?]{0,40}?\b(?:to|at)\s+(?:an?\s+)?(?:strong\s+)?"
_STOCK_CALL_RE = re.compile(
    r"\b(?:upgrade[sd]?|downgrade[sd]?|reiterat(?:es|ed|e)|initiat(?:es|ed|e)|maintain(?:s|ed)?|"
    r"start(?:s|ed)?|resum(?:es|ed|e))" + _RATED_TO + _RATING_ANY + r"\b" + _RATING_END
    + r"|\b(?:mov(?:es|ed|e)|lift(?:s|ed)?|cut(?:s)?|rais(?:es|ed|e)|lower(?:s|ed)?|"
    r"boost(?:s|ed)?)" + _RATED_TO + _RATING_STRONG + r"\b" + _RATING_END
    + r"|\b(?:rated|rating)\s+(?:an?\s+)?(?:strong\s+)?" + _RATING_ANY + r"\b(?!-)"
    + r"|\b(?:is|are|remains?|still)\s+an?\s+(?:[\w-]+\s+)?(?:buy|sell)\b"
    r"(?!\s*-|\s+(?:side|signal|signals|order|orders|button)\b)"
    r"|\bbetter\s+buy\b|\bbuy,?\s+(?:sell,?\s+)?or\s+(?:hold|sell)\b"
    r"|\b(?:under|over)-?valued\b|\bfairly\s+valued\b|\bover(?:bought|sold)\b"
    r"|\b(?:could|will|would|may|might|can|set\s+to|poised\s+to)\s+(?:\w+\s+)?"
    r"(?:double|triple|quadruple|halve|skyrocket)\b"
    r"|\b(?:poised|primed)\s+(?:to|for)\s+(?:an?\s+)?(?:\w+\s+)?(?:soar|surge|rally|jump|climb|"
    r"rise|gain|run|breakout|break\s+out|rebound|fall|drop|plunge|sink|tumble|crash|slide)"
    # A call in the imperative at a headline's or a clause's start, on a TRADING verb only:
    # the advice scan's own imperative rule reads every verb-like word ("Hedge funds trim …",
    # "Cut in rates …", "Shift in demand …") as an order, and a headline is not our voice.
    r"|(?:^|[:;]\s+|\s[-–—]\s+)[\"'‘“(]?(?:buy|sell|hold|trim|add|dump|unload|offload|avoid|"
    r"ditch|grab|load\s+up|double\s+down|go\s+(?:long|short)|get\s+out|snap\s+up|"
    r"exit(?!\s+(?:of|from|by|polls?)\b)|"
    r"short(?!\s+(?:sellers?|selling|interest|squeeze|positions?|reports?|bets?|term)\b))\b(?!-)"
    r"|\b(?:could|will|would|may|might|can)\s+(?:rise|fall|drop|gain|climb|jump|sink|tumble|surge|"
    r"soar|rally|plunge|crash|slide|rebound)\s+(?:another\s+|a\s+further\s+|as\s+much\s+as\s+|"
    r"up\s+to\s+|by\s+)?\d+(?:\.\d+)?\s?(?:%|percent)"
    # 2026-12-12 re-review: a rating an analyst keeps, starts or gives with no "to" / "at"
    # ("Citi reiterates Buy on Nvidia", "initiates Nvidia with Buy rating", "Earns Buy Rating"),
    # a rating named as one ("Outperform rating"), a quant rank, a call as a verdict ("Strong
    # Buy", "a Screaming Buy", "Says Buy Nvidia", "Time To Sell", "3 reasons to sell"), a price
    # target or a price to be reached ("$500 target", "could hit $200"), a cheap / dear verdict
    # and a first-person trade ("Why I'm loading up on Tesla").
    + r"|\b(?:reiterat\w*|maintain(?:s|ed|ing)?|initiat\w*|assign(?:s|ed|ing)?|resum(?:e|es|ed)|"
    r"start(?:s|ed)?|earn(?:s|ed)?|receiv(?:e|es|ed)|gets?|got|giv(?:e|es|en)|gave)"
    r"\s+(?:[\w.&'’-]+\s+){0,3}?(?:an?\s+)?(?:strong\s+)?(?<!\bon )" + _RATING_ANY + r"\b(?!-)"
    + _RATING_END
    + r"|\b(?:strong\s+)?" + _RATING_ANY + r"\s+ratings?\b"
    r"|\bzacks\s+rank\b|\(\s*(?:strong\s+)?(?:buy|sell|hold)\s*\)"
    r"|\bstrong[\s-]+(?:buy|sell)\b(?![-\s]*(?:side|offs?|orders?|signals?)\b)(?!-)"
    r"|\bscreaming\s+(?:buy|sell)\b"
    r"|\bsays?\s+(?:to\s+)?(?:buy|sell)\b(?!-|\s+(?:side|off)\b)"
    r"|\b(?:time|reasons?)\s+to\s+(?:buy|sell|own|dump|avoid|ditch)\b"
    r"|\$\s?\d[\d,.]*\s*(?:[kmb]\s+)?(?:price\s+)?target\b"
    r"|\btarget\s+(?:price\s+)?(?:of\s+|to\s+|at\s+)?\$\s?\d"
    r"|\b(?:could|can|will|would|may|might|to|set\s+to|poised\s+to|on\s+track\s+to)\s+"
    r"(?:hit|reach|top|touch|cross|surpass)\s+\$\s?\d"
    r"|\b(?:over|under)priced\b"
    r"|\b(?:looks?|is|are|seems?|appears?|still)\s+(?:\w+\s+)?(?:cheap|expensive|pricey|"
    r"a\s+bargain|a\s+steal)\b"
    r"|\b(?:i[’']?m|we[’']?re|i\s+am|we\s+are)\s+(?:buying|selling|loading\s+up|adding|dumping|"
    r"trimming)\b"
    # live 2026-12-12 (offered for ACHR's fall): a pundit's stance ("Bullish on CoreWeave Stock
    # and Bearish on Archer"), a labelled prediction or a beat-the-market forecast ("Prediction:
    # Archer Aviation Will Crush the S&P 500"), and a "the sell-off is overdone" verdict.
    r"|\b(?:bullish|bearish)\s+(?:on|about)\b"
    r"|\bpredictions?\s*:"
    r"|\bwill\s+(?:crush|beat|outperform|trounce|smash|outrun)\s+the\s+(?:market|s&p|nasdaq|dow)\b"
    r"|\b(?:is|are|looks?|seems?|was|were)\s+(?:\w+\s+)?(?:overdone|overblown)\b"
    # Re-check 2026-12-12: a publisher's rating label ("… Gone Too Far Again (Rating
    # Upgrade)"), a move called excessive, and an analyst's percentage outlook ("Still Sees
    # 145% Gains").
    r"|\(\s*rating\s+(?:upgrade|downgrade|reiterat\w*|initiat\w*)\s*\)"
    r"|\b(?:sell[\s-]?off|selloff|decline|drop|fall|rally|run[\s-]?up|surge)\s+(?:has\s+|have\s+)?"
    r"(?:gone|went|is|was)\s+too\s+far\b"
    # A PRICE outlook only: "sees 3% drop in revenue" is a company's forecast — a cause.
    r"|\bsees?\s+[^.;:!?]{0,20}?\d+(?:\.\d+)?\s?(?:%|percent)\s+(?:upside|downside|"
    r"(?:gains?|returns?)\b(?!\s+(?:in|on)\b))\b",
    re.IGNORECASE,
)
# The digest advice scan's rules a quoted headline may never trip (`scan_digest_fields`): a
# price target, fair value, "upside" / "downside" (valuation · fair_value), a valuation verdict
# (valuation · looks_attractive), "poised for a rally" (forecast · poised_to), and a call as a
# verdict or a negated / joined order (directive · rating_word / negated_imperative /
# conjunction_imperative). Not the scan's plain imperative (`_STOCK_CALL_RE` reads the trading
# verbs at a clause's start instead: the scan's list reads "Hedge funds …" as an order), not
# its voice rules (digits, a ticker the portfolio does not hold, "falls after …": a headline is
# a publisher's words) and not its broad trade words ("hedge funds", "trims jobs",
# "diversifies its supply chain" are real causes).
_HEADLINE_SCAN_RULES = frozenset({
    ("valuation", "fair_value"), ("valuation", "looks_attractive"), ("forecast", "poised_to"),
    ("directive", "conjunction_imperative"), ("directive", "negated_imperative"),
    ("directive", "rating_word"),
})


def headline_refused(text: Any) -> Optional[str]:
    """Why a headline (a news article's, or an Updates card's) may NOT be shown as a mover's
    reason, or None when it may: "ad" (a law firm's solicitation), "not_a_reason" (a question,
    advice, a list of stocks that states no caused move), "stock_call" (a rating, a price
    target, a valuation verdict, a price prediction) or "advice_scan:<code>:<rule>". Pure; an
    unreadable value is refused."""
    if not isinstance(text, str) or not text.strip():
        return "not_text"
    if _AD_RE.search(text) or (_AD_MARKER_RE.search(text) and _AD_CONTEXT_RE.search(text)):
        return "ad"
    if _ASKS_RE.search(text):
        return "not_a_reason"
    if _LIST_RE.search(text) and not _CAUSED_MOVE_RE.search(text):
        return "not_a_reason"
    if _STOCK_CALL_RE.search(text):
        return "stock_call"
    from app.services.portfolio_ai_compliance import scan_digest_fields

    for v in scan_digest_fields({"headline": text}, ("headline",)):
        if (v.code, v.rule) in _HEADLINE_SCAN_RULES:
            return f"advice_scan:{v.code}:{v.rule}"
        if v.code == "shape":
            return f"advice_scan:shape:{v.rule}"
    return None


def news_window(route: str, week: CoveredWeek) -> Optional[Tuple[datetime, datetime]]:
    """The instants (aware) a mover's weekly figure spans, so a reason from outside them is
    never offered: equities from the "from" close (16:00 ET) to the last session's close;
    crypto from the end of the start UTC day to the end of the last one (CoinGecko's daily
    close is the 00:00 UTC print). None when the route has no weekly window."""
    window = move_window(route, week)
    if window is None:
        return None
    start, end = window
    if route == ROUTE_COINGECKO:
        return (datetime.combine(start + timedelta(days=1), time(0, 0), tzinfo=timezone.utc),
                datetime.combine(end + timedelta(days=1), time(0, 0), tzinfo=timezone.utc))
    return (datetime.combine(start, time(16, 0), tzinfo=ET),
            datetime.combine(end, time(16, 0), tzinfo=ET))


def card_reason(card: Any, *, sign: int,
                window: Optional[Tuple[datetime, datetime]]) -> Optional[str]:
    """The cause the Updates tab's move card states (its headline), or None. It is a SOURCE
    Cay AI writes the mover's reason from (with `card_points`), never shown as it stands.
    Used only when ALL hold:

    * a MOVE card (`card["move"]`, from the tag `insight_move.parse_move_tag` reads) whose kind
      is ``company`` or ``market`` — a ``none`` card says no cause was found;
    * its direction is the weekly move's AS RENDERED (`sign`: +1 up, -1 down; a flat row has
      no reason to give);
    * it was generated inside the move's `window` (a card from another week explains another
      move);
    * it is NOT web-fed (`web_assisted` / `web_only`): text written from Brave or Claude web
      pages stays on the shared Updates card only (Brave's terms: transient storage), never in
      a summary stored for weeks;
    * its headline passes `headline_refused`, exactly as a news headline must: a company card's
      headline is Cay AI's own words on the Updates tab, and the summary shows no rating, price
      target or price prediction whoever wrote it."""
    return _card_cause(card, sign=sign, window=window)[0]


def card_points(card: Any) -> Tuple[str, ...]:
    """The move card's bullets (at most `CARD_POINTS_MAX`), offered beside its headline as the
    source text a written reason may rest on. A bullet that is not usable text, or that carries a
    rating, a price target or a price prediction (`headline_refused`), is left out."""
    raw = card.get("bullets") if isinstance(card, Mapping) else None
    if not isinstance(raw, (list, tuple)):
        return ()
    out: List[str] = []
    for b in raw:
        text = clean_text(b, 300)
        if text is not None and not headline_refused(text) and text not in out:
            out.append(text)
        if len(out) >= CARD_POINTS_MAX:
            break
    return tuple(out)


def card_withheld(card: Any, *, sign: int,
                  window: Optional[Tuple[datetime, datetime]]) -> bool:
    """Whether `card` IS this move's Updates move card (every check of `card_reason` holds)
    but its headline was refused (`headline_refused`) or unusable: the app's own card names a
    cause the summary will not quote, so the row must never say "No news found" (2026-12-12
    re-review). It may still show a headline the model picks from the week's news."""
    return _card_cause(card, sign=sign, window=window)[1]


def _card_cause(card: Any, *, sign: int, window: Optional[Tuple[datetime, datetime]],
                ) -> Tuple[Optional[str], bool]:
    """(the card's cause as shown, or None; whether a matching move card was held back)."""
    if not isinstance(card, Mapping) or sign == 0 or window is None:
        return None, False
    if card.get("web_assisted") or card.get("web_only"):
        return None, False
    move = card.get("move")
    if not isinstance(move, Mapping) or move.get("kind") not in ("company", "market"):
        return None, False
    if move.get("direction") != ("up" if sign > 0 else "down"):
        return None, False
    when = parse_instant(card.get("generated_at"))
    if when is None or not (window[0] <= when <= window[1]):
        return None, False
    text = clean_text(card.get("headline"), HEADLINE_MAX_CHARS)
    if text is None or headline_refused(text):
        return None, True
    return text, False


@dataclass(frozen=True)
class NewsItem:
    headline: str
    day: date                       # ET date it was published
    source: Optional[str] = None    # the outlet: never shown, never sent; refused in written text
    summary: str = ""               # the article's snippet (`snippet`), model input only


# A wire credit or press-release dateline at a snippet's start ("NEW YORK, Dec 12 (Reuters) - ",
# "Dec 9 (Reuters) - ", "(Bloomberg) -- ", "SAN JOSE, Calif., Dec. 9, 2026 (GLOBE NEWSWIRE) -- ",
# "NEW YORK, Dec. 9, 2026 /PRNewswire/ -- ", "CUPERTINO, Calif.--(BUSINESS WIRE)--",
# "TORONTO, Dec. 9, 2026 /CNW/ - "), a byline ("By Jane Doe, "), and a reporting note anywhere
# ("(Reporting by …; Editing by …)"). Round 2 of the 2026-12-13 review: the slashed and
# dashed wire forms and a year were kept, so the model was handed a city, a date and a wire.
# Round 3 of the 2026-12-13 review: a dateline's date is a real month ("Model 3 (Tesla) -" is a
# product, not a dateline), its place may carry a full state or country ("AUSTIN, Texas,",
# "TEL AVIV, Israel,") or a dotted one ("PRINCETON, N.J.,"), and ACCESSWIRE writes
# "MIAMI, FL / ACCESSWIRE / December 9, 2026 /".
_MONTH = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
          r"Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")
_DATELINE_DATE = _MONTH + r"\.?\s+\d{1,2}(?:st|nd|rd|th)?(?:,\s*\d{4})?"
_DATELINE_PLACE = (r"[A-Z][A-Z.'&-]*(?:\s+[A-Z][A-Z.'&-]*){0,3}"
                   r"(?:,\s*(?:(?:[A-Z]\.){2,3}|[A-Z][a-z]{1,5}\.|[A-Z]{2}\b|[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?))?")
_WIRE_CREDIT_RE = re.compile(
    r"^\s*(?:" + _DATELINE_PLACE + r"\s*,?\s*)?"
    r"(?:(?:" + _DATELINE_DATE + r")\s*)?-{0,2}\s*"
    r"(?:\([^()]{2,40}\)|/[^/\s][^/]{1,39}/)\s*(?:-{1,2}|–|—|:)\s*"
    r"|^\s*" + _DATELINE_PLACE + r"\s*/\s*[A-Z][\w .-]{2,30}?\s*/\s*" + _DATELINE_DATE
    + r"\s*/\s*")
_BYLINE_RE = re.compile(
    r"^\s*By\s+[A-Z][\w.'-]+(?:\s+[A-Z][\w.'-]+){0,3}(?:\s+and\s+[A-Z][\w.'-]+"
    r"(?:\s+[A-Z][\w.'-]+){0,3})?\s*(?:[,|:–—-]\s*|\s+)")
_CREDIT_NOTE_RE = re.compile(r"\((?:additional\s+)?(?:reporting|writing|editing)\s+by[^()]*\)",
                             re.IGNORECASE)
_SNIPPET_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[\"“(]?[A-Z])")
# A standing rank or rating ("The stock currently has a Zacks Rank #3 (Hold).") is boilerplate
# in most weekly recaps, not an event: a dropped sentence holding one hides a cause only when it
# also reports a rating ACTION (round 3 of the 2026-12-13 review).
_STANDING_RANK_RE = re.compile(
    r"\bzacks\s+rank\b|\b(?:has|holds|carries|sports|maintains|keeps)\s+an?\s+(?:[\w-]+\s+){0,2}"
    r"(?:rank|rating|grade|score)\b", re.IGNORECASE)
_RATING_ACTION_RE = re.compile(
    r"\b(?:upgrad\w*|downgrad\w*|initiat\w*|(?:raised|cut|lowered|boosted|trimmed|lifted|hiked|"
    r"slashed|moved)\s+(?:its\s+|the\s+|their\s+|his\s+|her\s+)?(?:\w+\s+)?(?:price\s+)?"
    r"(?:targets?|ratings?|ranks?|estimates?))\b", re.IGNORECASE)


def _strip_credits(text: str, outlet: Optional[str]) -> str:
    """`text` without its wire credit, byline, reporting notes and a leading mention of its own
    `outlet` ("Electrek — …"): an outlet named only in its own credit is not named BY the news
    (`portfolio_digest_writing` lets a written line name an outlet its sources name)."""
    text = _CREDIT_NOTE_RE.sub(" ", text)
    for _ in range(3):
        before = text
        text = _WIRE_CREDIT_RE.sub("", text, count=1)
        text = _BYLINE_RE.sub("", text, count=1)
        if outlet and outlet.strip():
            text = re.sub(r"^\s*(?:the\s+)?" + re.escape(outlet.strip())
                          + r"(?![\w.])\s*(?:[-–—:|,]+\s*|\s+(?=[A-Z]))?",
                          "", text, count=1, flags=re.IGNORECASE)
        if text == before:
            break
    return re.sub(r"\s+", " ", text).strip()


@lru_cache(maxsize=4096)
def _screen_snippet(raw: str, outlet: Optional[str]) -> Tuple[str, bool]:
    """(`snippet`'s text, whether a sentence it DROPPED reported an event — `_EVENT_RE`, refused
    for anything but its form or an ad, as `news_withheld` counts a headline). Sentences are
    screened in order only until `SNIPPET_MAX_CHARS` is kept: the rest never reaches the model.
    Memoised: `news_items`, `news_left_out` and `news_withheld` each read every in-window
    article (round 2 of the 2026-12-13 review: ~500 screens per digest on the event loop)."""
    text = clean_text(raw, 100_000)
    if text is None:
        return "", False
    text = _strip_credits(text, outlet)
    kept: List[str] = []
    size, withheld = 0, False
    for sentence in _SNIPPET_SENTENCE_RE.split(text):
        sentence = sentence.strip()
        if not sentence:
            continue
        if size > SNIPPET_MAX_CHARS:
            break
        why = headline_refused(sentence)
        if why is None:
            kept.append(sentence)
            size += len(sentence) + 1
        elif why not in ("not_text", "ad") and _EVENT_RE.search(sentence) and not (
                _STANDING_RANK_RE.search(sentence) and not _RATING_ACTION_RE.search(sentence)):
            withheld = True
    text = " ".join(kept)
    if len(text) > SNIPPET_MAX_CHARS:
        cut = text[:SNIPPET_MAX_CHARS]
        space = cut.rfind(" ")
        text = (cut[:space] if space > SNIPPET_MAX_CHARS // 2 else cut).rstrip(" ,;:") + " …"
    return text, withheld


def snippet(raw: Any, outlet: Optional[str] = None) -> str:
    """An article's snippet for the model: `clean_text` at any length, without its wire credit,
    dateline, byline or the article's own `outlet` at its start (`_strip_credits`), and without
    any sentence a headline could not carry (`headline_refused`: a rating, a price target or
    prediction, a list of stocks to buy, an ad, any "?") (2026-12-13 review: the
    written reason rests on the snippet, so a call in it would reach the card in Cay AI's words).
    Cut at a word boundary to `SNIPPET_MAX_CHARS` (never shown, so a cut cannot misquote); ""
    when nothing is left. A dropped sentence that reported an event makes the row's news "cut"
    (`news_withheld`), so the row never says "No news found" over a cause it hid."""
    if not isinstance(raw, str):
        return ""
    return _screen_snippet(raw, outlet if isinstance(outlet, str) else None)[0]


def _news_candidates(articles: Any, window: Optional[Tuple[datetime, datetime]],
                     ) -> Tuple[List[NewsItem], bool]:
    """(every headline from inside `window` that may be offered — a usable headline
    (`clean_text`), not refused (`headline_refused`), each once, the newest copy kept — newest
    first; whether an in-window headline could NOT be offered for its form: too long to quote
    whole, or unreadable)."""
    if window is None or not isinstance(articles, (list, tuple)):
        return [], False
    found: List[Tuple[datetime, NewsItem]] = []
    unusable = False
    for a in articles:
        if not isinstance(a, Mapping):
            continue
        when = parse_instant(a.get("published_at"))
        if when is None or not (window[0] <= when <= window[1]):
            continue
        raw = a.get("headline")
        headline = clean_text(raw, HEADLINE_MAX_CHARS)
        if headline is None:
            unusable = unusable or (isinstance(raw, str) and bool(raw.strip()))
            continue
        if headline_refused(headline):
            continue
        outlet = clean_text(a.get("source_name"), 60)
        found.append((when, NewsItem(headline, when.astimezone(ET).date(), outlet,
                                     snippet(a.get("summary"), outlet))))
    # Newest first, THEN once each: the newest copy of a repeated headline is kept, whatever
    # order the read returned them in.
    found.sort(key=lambda pair: pair[0], reverse=True)
    out: List[NewsItem] = []
    seen = set()
    for _, item in found:
        if item.headline.casefold() in seen:
            continue
        seen.add(item.headline.casefold())
        out.append(item)
    return out, unusable


def news_items(articles: Any, window: Optional[Tuple[datetime, datetime]],
               sign: int = 0) -> Tuple[NewsItem, ...]:
    """The week's headlines the model may pick a reason from, newest first, at most
    `NEWS_PER_MOVER` (`_news_candidates`). With more than that, the headlines that report a
    move the SAME way as the mover's (`reports_move`, `sign` 1 up / -1 down) are offered first —
    the cause is usually stated beside the move — and the rest are SPREAD over the week's days
    (the newest of each day first, newest day first, then each day's next), so a Monday cause
    is not crowded out by Friday's commentary (2026-12-12 re-review and live check)."""
    found, _ = _news_candidates(articles, window)
    if len(found) <= NEWS_PER_MOVER:
        return tuple(found)
    picked: List[NewsItem] = [i for i in found if reports_move(i.headline, sign)][:NEWS_PER_MOVER]
    taken = {id(i) for i in picked}
    by_day: Dict[date, List[NewsItem]] = {}
    for item in found:                              # already newest first
        if id(item) not in taken:
            by_day.setdefault(item.day, []).append(item)
    days = sorted(by_day, reverse=True)
    depth = 0
    while len(picked) < NEWS_PER_MOVER:
        for d in days:
            if depth < len(by_day[d]) and len(picked) < NEWS_PER_MOVER:
                picked.append(by_day[d][depth])
        depth += 1
    order = {id(item): i for i, item in enumerate(found)}
    return tuple(sorted(picked, key=lambda item: order[id(item)]))


def news_left_out(articles: Any, window: Optional[Tuple[datetime, datetime]]) -> bool:
    """Whether a headline from inside `window` that is neither refused nor a repeat was NOT
    offered — more than `NEWS_PER_MOVER` of them, or one too long to quote whole: it may be the
    cause, so the row must not then say "No news found" (2026-12-12 re-review)."""
    found, unusable = _news_candidates(articles, window)
    return unusable or len(found) > NEWS_PER_MOVER


def news_withheld(articles: Any, window: Optional[Tuple[datetime, datetime]]) -> bool:
    """Whether a headline from inside `window` was held back (`headline_refused`) although it
    reports an EVENT — an analyst action or a price move (`_EVENT_RE`): such a headline may be
    the very cause of the move ("Intel Downgraded to Sell at Citi: Time to Exit?", "Intel
    plunges after weak guidance: is the turnaround over?"), so the row must not then say "No
    news found" (2026-12-12 review; re-review: a question carrying a call counts too, whatever
    refusal it hit first). An ad, and a refused opinion that reports no event ("Is Apple a buy
    now?", "3 reasons to sell Intel"), do not count. A sentence dropped from an article's
    snippet counts the same way (`_screen_snippet`)."""
    if window is None or not isinstance(articles, (list, tuple)):
        return False
    for a in articles:
        if not isinstance(a, Mapping):
            continue
        when = parse_instant(a.get("published_at"))
        headline = clean_text(a.get("headline"), HEADLINE_MAX_CHARS)
        if when is None or headline is None or not (window[0] <= when <= window[1]):
            continue
        why = headline_refused(headline)
        if why is not None and why not in ("not_text", "ad") and _EVENT_RE.search(headline):
            return True
        # A snippet sentence held back although it reported an event (round 2 of the 2026-12-13
        # review: "Morgan Stanley downgraded Nvidia …" was dropped and the row said "No news").
        raw = a.get("summary")
        if isinstance(raw, str) and _screen_snippet(
                raw, clean_text(a.get("source_name"), 60))[1]:
            return True
    return False


def news_reaches(articles: Any, window: Optional[Tuple[datetime, datetime]]) -> bool:
    """Whether a news read of the move's window (the service reads it by date, newest first,
    one page of `NEWS_READ_LIMIT`) covers the window back to its start: a full page whose oldest
    article is newer than that start may have cut off the week's earlier news, so "no news
    found" cannot be said, and neither can "none of these explains it" (`ShownMover.detail`)."""
    if window is None or not isinstance(articles, (list, tuple)):
        return False
    if len(articles) < NEWS_READ_LIMIT:
        return True
    times = [parse_instant(a.get("published_at")) for a in articles if isinstance(a, Mapping)]
    return any(t is not None and t <= window[0] for t in times)


@dataclass(frozen=True)
class MoverReason:
    """What the service read for one shown mover: the Updates card's cause (`card_text`, from
    `card_reason`, with its bullets `card_points`), else the week's news (`articles` as read;
    None = the read FAILED or never ran — a shown mover with no entry at all is read the same
    way, never as "no news")."""

    card_text: Optional[str] = None
    articles: Optional[Sequence[Any]] = None
    # The Updates move card for THIS move was held back (`card_withheld`): never "No news found".
    card_withheld: bool = False
    card_points: Tuple[str, ...] = ()


CARD_SOURCE_ID = "U1"


def _sentences(*parts: Optional[str]) -> str:
    """`parts` joined as sentences: a headline without an end mark gets a full stop, so its last
    word is never read as the subject of the snippet's first one (round 3 of the 2026-12-13
    review: "… Deal With OpenAI Shares jumped …" made OpenAI a mover's name)."""
    out: List[str] = []
    for part in parts:
        part = (part or "").strip()
        if not part:
            continue
        if out and not re.search(r"[.!?…:;\"”')]$", out[-1]):
            out[-1] += "."
        out.append(part)
    return " ".join(out)


@dataclass(frozen=True)
class ShownMover:
    id: str                                        # "M1".. in row order
    ticker: str
    change_pct: float                              # the shown figure (`_shown_pct`)
    card_text: Optional[str] = None                # the Updates move card's cause (a source)
    news: Tuple[Tuple[str, NewsItem], ...] = ()    # (article id "A1".., the article)
    news_failed: bool = False
    # "No news found" cannot be said: the read did not reach the week's start
    # (`news_reaches`), a headline reporting an event was held back (`news_withheld`), a
    # headline was not offered (`news_left_out`) or the Updates move card was held back
    # (`MoverReason.card_withheld`) — any of them may be the cause.
    news_cut: bool = False
    card_points: Tuple[str, ...] = ()
    sector: Optional[str] = None
    # Code's own line when no written reason is shown and the sector fund (or Bitcoin) moved
    # the same way (`sector_line`).
    sector_text: Optional[str] = None

    @property
    def sign(self) -> int:
        return rendered_sign(self.change_pct)

    def sources(self) -> Tuple[Tuple[str, str], ...]:
        """(source id, its text) the model may write this mover's reason from: the Updates move
        card ("U1": headline + bullets), else the week's articles ("A1"..: headline + snippet).
        Empty for a flat week."""
        if self.sign == 0:
            return ()
        if self.card_text:
            return ((CARD_SOURCE_ID, _sentences(self.card_text, *self.card_points)),)
        return tuple((aid, _sentences(item.headline, item.summary)) for aid, item in self.news)

    def source_text(self, source_id: Any) -> Optional[str]:
        for sid, text in self.sources():
            if sid == source_id:
                return text
        return None

    def outlets(self) -> Tuple[str, ...]:
        """The outlets of this mover's articles: a written line may never name one."""
        return tuple(dict.fromkeys(item.source for _, item in self.news if item.source))

    def reason_is_ai(self, written: Optional[str]) -> bool:
        """Whether the line `detail(written)` shows is Cay AI's (a written reason), so the
        section carries `AI_LABEL`. Code's sector line, "No news found…" and no line are not."""
        return self.sign != 0 and bool(written)

    def detail(self, written: Optional[str]) -> Optional[str]:
        """The row's reason line. `written`: the accepted reason Cay AI wrote (non-empty), ""
        when the model said none of the sources explains the move, None when there is no
        accepted answer (refused, a stated effect against the move, or no pick). Order:

        1. the written reason;
        2. code's sector line (`sector_text`) — a fact beside the move, never a cause;
        3. "No news found that explains this move." — only when the week's news was read in
           full, nothing was held back (`news_cut` False), no Updates move card named a cause,
           and either no article was found or the model said none explains the move;
        4. no line. A flat week (0.0% as shown) has nothing to explain: no line."""
        if self.sign == 0:
            return None
        if written:
            return written
        if self.sector_text:
            return self.sector_text
        if self.card_text or self.news_failed:
            return None
        if not self.news:
            return None if self.news_cut else NO_REASON_TEXT
        if written == "":
            return None if self.news_cut else NO_REASON_TEXT
        return None


def _shown_pct(m: WeeklyMove) -> float:
    """The ONE figure a mover row is built from (2026-12-10 review): its text, its `change_pct`
    (iOS colours by `rendered_sign(change_pct)`) and the direction a reason must match all come
    from the same number (raw 0.04996 read "0.0%" while change_pct 0.05 painted a gain)."""
    return round(float(m.change_pct), 4)


def top_movers(moves: Sequence[WeeklyMove], weights: Mapping[str, float]) -> List[WeeklyMove]:
    """The moves the card shows (`MOVERS_SHOWN`), largest absolute move first."""
    return rank_movers(moves, weights)[:MOVERS_SHOWN]


def _is_crypto(ticker: str) -> bool:
    return price_route(ticker) == ROUTE_COINGECKO


def _coin_base(ticker: str) -> str:
    from app.services.coingecko_adapter import crypto_base_symbol

    return str(crypto_base_symbol(ticker) or "").upper()


def holding_sectors(insights: Any) -> Dict[str, str]:
    """ticker → sector for the insights' holdings: a coin (CoinGecko route) is `CRYPTO_SECTOR`;
    a stock its profile sector as the insights carry it; anything else (a fund, no sector) is
    left out."""
    out: Dict[str, str] = {}
    for h in _get(insights, "holdings") or []:
        t = clean_ticker(_get(h, "ticker"))
        if t is None:
            continue
        if _is_crypto(t):
            out[t] = CRYPTO_SECTOR
            continue
        sector = _get(h, "sector")
        if isinstance(sector, str) and sector.strip() in SECTOR_FUNDS:
            out[t] = sector.strip()
    return out


def context_symbols(tickers: Iterable[str], sectors: Mapping[str, str]) -> List[str]:
    """The context funds read for these movers: the broad market fund, each mover's sector fund
    once, and Bitcoin when a coin other than Bitcoin moved. A mover that IS its proxy adds none."""
    out: List[str] = [MARKET_FUND]
    for t in tickers:
        sector = sectors.get(t)
        if sector == CRYPTO_SECTOR:
            sym = CRYPTO_PROXY if _coin_base(t) != "BTC" else None
        else:
            sym = SECTOR_FUNDS.get(sector or "")
            sym = None if sym == t else sym
        if sym and sym not in out:
            out.append(sym)
    return out


def _proxy(ticker: str, sector: Optional[str]) -> Optional[Tuple[str, str]]:
    """(the fund or coin whose move stands for this holding's group, how a line names it)."""
    if sector == CRYPTO_SECTOR:
        return None if _coin_base(ticker) == "BTC" else (CRYPTO_PROXY, CRYPTO_PROXY_NAME)
    fund, name = SECTOR_FUNDS.get(sector or ""), SECTOR_PLAIN.get(sector or "")
    if fund is None or name is None or fund == ticker:
        return None
    return fund, name


def sector_line(ticker: str, change_pct: Any, sector: Optional[str],
                context: Mapping[str, Any]) -> Optional[str]:
    """Code's row line beside a move with no written reason: "Technology stocks also fell this
    week." / "Bitcoin also rose this week." — only when that group's proxy (`_proxy`) has a
    figure (`context`: symbol → weekly %), moved the SAME way as the row as shown, by at least
    `SECTOR_CONTEXT_MIN_PCT`. A fact beside the move, never a cause; None otherwise."""
    sign = rendered_sign(change_pct)
    proxy = _proxy(ticker, sector)
    if sign == 0 or proxy is None:
        return None
    pct = _number(context.get(proxy[0])) if isinstance(context, Mapping) else None
    if pct is None or abs(pct) < SECTOR_CONTEXT_MIN_PCT or (1 if pct > 0 else -1) != sign:
        return None
    return f"{proxy[1]} also {'rose' if sign > 0 else 'fell'} this week."


def _context_name(symbol: str) -> Optional[str]:
    if symbol == MARKET_FUND:
        return MARKET_NAME
    if symbol == CRYPTO_PROXY:
        return CRYPTO_PROXY_NAME
    for sector, fund in SECTOR_FUNDS.items():
        if fund == symbol:
            return SECTOR_PLAIN[sector]
    return None


def group_sign(pct: float) -> int:
    """A context group's direction: flat (0) under `SECTOR_CONTEXT_MIN_PCT`, the same bar the
    row's sector line uses (2026-12-13 review: a 0.2 % dip was sent as "fell")."""
    return 0 if abs(pct) < SECTOR_CONTEXT_MIN_PCT else (1 if pct > 0 else -1)


def _context_key(symbol: str) -> Optional[str]:
    """The `portfolio_digest_writing` direction key of a context symbol ("group:market", …)."""
    from app.services.portfolio_digest_writing import GROUP_CRYPTO, GROUP_MARKET, GROUP_PREFIX

    if symbol == MARKET_FUND:
        return GROUP_MARKET
    if symbol == CRYPTO_PROXY:
        return GROUP_CRYPTO
    for sector, fund in SECTOR_FUNDS.items():
        if fund == symbol:
            return GROUP_PREFIX + sector
    return None


def group_name(key: str) -> Optional[str]:
    """The plain name of a `context_directions` group key ("group:Technology" → "Technology
    stocks"), or None for a ticker or an unknown key."""
    from app.services.portfolio_digest_writing import GROUP_CRYPTO, GROUP_MARKET, GROUP_PREFIX

    if key == GROUP_MARKET:
        return MARKET_NAME
    if key == GROUP_CRYPTO:
        return CRYPTO_PROXY_NAME
    if isinstance(key, str) and key.startswith(GROUP_PREFIX):
        return SECTOR_PLAIN.get(key[len(GROUP_PREFIX):])
    return None


def _held_signs(moves: Sequence[WeeklyMove]) -> Dict[str, int]:
    """ticker → `rendered_sign` of the shown weekly figure, for every holding with one."""
    return {m.ticker: rendered_sign(_shown_pct(m)) for m in moves
            if isinstance(m, WeeklyMove) and _finite(m.change_pct) is not None}


def _group_signs(context: Mapping[str, Any], moves: Sequence[WeeklyMove],
                 add_held: bool = False) -> List[Tuple[str, float, int]]:
    """(context symbol, weekly %, direction) of every context group with a figure. A group whose
    proxy is itself a HOLDING (BTCUSD held beside another coin, a sector fund held) takes the
    holding's shown direction, so the payload never calls Bitcoin "flat" beside a green BTCUSD
    row (round 2 of the 2026-12-13 review). `add_held`: a held proxy the context did not read is
    added the same way — for the direction CHECK only (`context_directions`: "Bitcoin slipped"
    over a green BTCUSD row), never the payload, which carries only what the context read (a
    failed read still drops all context). Every other group: `group_sign`."""
    held = {m.ticker: m for m in moves
            if isinstance(m, WeeklyMove) and _finite(m.change_pct) is not None}
    out: List[Tuple[str, float, int]] = []
    seen = set()
    for symbol, raw in (context or {}).items():
        pct = _number(raw)
        if pct is None or _context_name(symbol) is None:
            continue
        sign = rendered_sign(_shown_pct(held[symbol])) if symbol in held else group_sign(pct)
        out.append((symbol, pct, sign))
        seen.add(symbol)
    for symbol, m in held.items():
        if add_held and symbol not in seen and _context_name(symbol) is not None:
            out.append((symbol, _shown_pct(m), rendered_sign(_shown_pct(m))))
    return out


def context_directions(context: Mapping[str, Any], moves: Sequence[WeeklyMove],
                       ) -> Dict[str, int]:
    """The week's direction by name, for the written lines' direction check: every holding with a
    weekly figure (ticker → `rendered_sign` of its shown figure) and every context group with a
    figure (`portfolio_digest_writing` group key → `_group_signs`)."""
    out: Dict[str, int] = dict(_held_signs(moves))
    for symbol, _, sign in _group_signs(context, moves, add_held=True):
        key = _context_key(symbol)
        if key is not None:
            out[key] = sign
    return out


def context_payload(context: Mapping[str, Any], moves: Sequence[WeeklyMove],
                    sectors: Mapping[str, str]) -> Tuple[Dict[str, Any], Tuple[str, ...]]:
    """(the summary's CONTEXT for the model, the code-written lines a summary may rest on).
    Context: each context fund or coin with a figure ({name, direction, weekly change}: "flat"
    under `SECTOR_CONTEXT_MIN_PCT`, `group_sign`; a proxy that is itself a holding as its row
    shows, `_group_signs`) and every holding with a weekly figure
    ({ticker, sector, direction}). The lines say the same in words ("Technology stocks fell this
    week.", "… moved little this week.") for the grounding check. No weight, no dollar."""
    groups: List[Dict[str, Any]] = []
    lines: List[str] = []
    for symbol, pct, sign in _group_signs(context, moves):
        name = _context_name(symbol)
        if name is None:
            continue
        direction = _DIRECTION_WORD[sign]
        groups.append({"name": name, "direction": direction, "weekly_change_pct": round(pct, 2)})
        verb = {"up": "rose", "down": "fell", "flat": "moved little"}[direction]
        lines.append(f"{name} {verb} this week.")
    holdings = [
        {"ticker": m.ticker, "sector": sectors.get(m.ticker) or "Other",
         "direction": _DIRECTION_WORD[rendered_sign(_shown_pct(m))]}
        for m in moves if isinstance(m, WeeklyMove) and _finite(m.change_pct) is not None
    ]
    for h in holdings:
        if h["sector"] in SECTOR_PLAIN:
            lines.append(f"{h['ticker']} is in the {h['sector']} sector.")
    return {"groups": groups, "holdings": holdings}, tuple(lines)


# Coins' names a line may use for a held coin, never its bare symbol ("DOGE" is also an agency,
# "TRUMP" a person: round 3 of the 2026-12-13 review). Bitcoin is the crypto group
# (`_group_signs`).
_COIN_NAMES: Dict[str, Tuple[str, ...]] = {
    "ETH": ("Ether", "Ethereum"), "SOL": ("Solana",), "DOGE": ("Dogecoin",),
    "ADA": ("Cardano",), "XRP": ("Ripple",), "LTC": ("Litecoin",), "AVAX": ("Avalanche",),
    "DOT": ("Polkadot",), "LINK": ("Chainlink",), "BNB": ("Binance Coin",),
}
# What ends a company's legal name ("Oracle Corporation", "Alibaba Group Holding Limited").
_LEGAL_SUFFIX_RE = re.compile(
    r"(?:,?\s+(?:inc|incorporated|corp|corporation|co|company|ltd|limited|plc|llc|l\.?p|n\.?v|"
    r"s\.?a|a\.?g|se|holdings?|group|class\s+[a-c]|common\s+stock|ordinary\s+shares|adrs?|"
    r"ads|sponsored|the)\.?)+\s*$", re.IGNORECASE)
# A first word that is never a company's name on its own ("Advanced Micro Devices" is never
# "Advanced"); such a company is named only in full.
_GENERIC_NAME_WORDS = frozenset(
    "american international general united first global national new digital advanced applied "
    "energy financial bank royal southern northern western eastern pacific atlantic capital "
    "health universal standard super micro data cloud life air home real public south north west "
    "east central great golden silver green blue red black white best big true world china "
    "japan canadian british texas florida california alpha omega prime smart select enterprise "
    "pioneer liberty union federal state city community citizens peoples consolidated allied "
    "associated continental regional interactive integrated crown star ocean mountain river "
    "park iron steel gold oil gas water power electric solar wind nuclear medical bio pharma "
    "semiconductor software systems technologies technology communications entertainment media "
    "motors airlines foods brands resources industries materials properties realty trust "
    "partners ventures solutions services networks devices instruments labs sciences insurance "
    "mutual the walt".split())


def company_aliases(name: Any, ticker: Any = None) -> Tuple[str, ...]:
    """The names a written line may use for a company: its name without the legal suffix or a
    leading "The" ("Oracle Corporation" → "Oracle"), and that name's first word when it is
    distinctive ("Exxon Mobil" → also "Exxon"; "Advanced Micro Devices" → only in full). Never
    the ticker itself, never a word of two letters or fewer."""
    if not isinstance(name, str):
        return ()
    base = re.sub(r"\s+", " ", name).strip()
    base = re.sub(r"^the\s+", "", base, flags=re.IGNORECASE)
    base = _LEGAL_SUFFIX_RE.sub("", base).strip(" ,.")
    tick = ticker.casefold() if isinstance(ticker, str) else None
    out: List[str] = []
    for cand in (base, base.split(" ")[0] if " " in base else None):
        if not cand or len(cand) < 3 or cand.casefold() == tick or cand in out:
            continue
        if cand is not base and (cand.casefold() in _GENERIC_NAME_WORDS or len(cand) < 4
                                 or not re.fullmatch(r"[A-Za-z][A-Za-z&'-]+", cand)):
            continue
        out.append(cand)
    return tuple(out)


def holding_names(insights: Any) -> Dict[str, Tuple[str, ...]]:
    """ticker → the names a line may use for that holding (`company_aliases` of its
    `company_name`; a coin's `_COIN_NAMES`)."""
    out: Dict[str, Tuple[str, ...]] = {}
    for h in _get(insights, "holdings") or []:
        t = clean_ticker(_get(h, "ticker"))
        if t is None:
            continue
        if _is_crypto(t):
            base = _coin_base(t)
            if base and base != "BTC" and base in _COIN_NAMES:
                out[t] = _COIN_NAMES[base]
            continue
        names = company_aliases(_get(h, "company_name"), t)
        if names:
            out[t] = names
    return out


def holding_aliases(shown: Sequence["ShownMover"], held: Iterable[str],
                    names: Mapping[str, Sequence[str]]) -> Dict[str, int]:
    """The shown movers' company and coin names (`holding_names`) as
    `portfolio_digest_writing.ALIAS_PREFIX` direction keys with the mover's shown direction,
    flat (0) included (round 2 of the 2026-12-13 review: "Nvidia rose …, while Bitcoin slipped"
    passed over a red NVDA row and a green BTCUSD row). Round 3: the names come from the
    holdings' own company names, never guessed from headlines (that made "Supply", "Nevada",
    "OpenAI" and "Trump" holdings' names). Never a held ticker (any case: "Arm" is ARM's) or a
    context group's name; a name two movers claim is kept only when they moved the same way
    (GOOG and GOOGL are both "Alphabet")."""
    from app.services.portfolio_digest_writing import ALIAS_PREFIX, _GROUP_PATTERNS

    held_fold = {t.casefold() for t in held if isinstance(t, str)}
    signs: Dict[str, set] = {}
    for m in shown:
        if not isinstance(m, ShownMover):
            continue
        for name in names.get(m.ticker, ()) or ():
            if not isinstance(name, str) or name.casefold() in held_fold or any(
                    p.fullmatch(name) for p in _GROUP_PATTERNS.values()):
                continue
            signs.setdefault(name.casefold(), set()).add(m.sign)
    return {ALIAS_PREFIX + name: next(iter(sgn)) for name, sgn in signs.items() if len(sgn) == 1}


def _movers(moves: Sequence[WeeklyMove], weights: Mapping[str, float], week: CoveredWeek,
            reasons: Mapping[str, MoverReason], sectors: Optional[Mapping[str, str]] = None,
            context: Optional[Mapping[str, Any]] = None,
            ) -> Tuple[DigestSectionResponse, Tuple[ShownMover, ...], Dict[str, Any], bool]:
    """(the section — rows without their reason line, which `_assemble` adds — the shown movers,
    the model's part of the payload, whether every reason read worked). `sectors`: ticker →
    sector (`holding_sectors`); `context`: context symbol → weekly % (`context_symbols`)."""
    sectors = sectors or {}
    context = context or {}
    shown_moves = top_movers(moves, weights)
    shown: List[ShownMover] = []
    next_article = 1
    reads_ok = True
    for i, m in enumerate(shown_moves, start=1):
        r = reasons.get(m.ticker) or MoverReason()
        card_text = clean_text(r.card_text, HEADLINE_MAX_CHARS) if r.card_text else None
        points = tuple(p for p in (r.card_points or ()) if isinstance(p, str))
        if card_text is not None and headline_refused(card_text):
            # `card_reason` refuses these already; a caller that skipped it gets no line (its
            # news was never read), never "No news found".
            card_text, r = None, MoverReason()
        news: List[Tuple[str, NewsItem]] = []
        failed = cut = False
        if rendered_sign(_shown_pct(m)) == 0:
            card_text, points = None, ()  # a flat week: nothing to explain, nothing was read
        elif card_text is None:
            window = news_window(price_route(m.ticker), week)
            if r.articles is None:
                failed = True
                reads_ok = False
            else:
                for item in news_items(r.articles, window, rendered_sign(_shown_pct(m))):
                    news.append((f"A{next_article}", item))
                    next_article += 1
                cut = (not news_reaches(r.articles, window)
                       or news_withheld(r.articles, window)
                       or news_left_out(r.articles, window)
                       or r.card_withheld)
        sector = sectors.get(m.ticker)
        shown.append(ShownMover(f"M{i}", m.ticker, _shown_pct(m), card_text, tuple(news),
                                failed, cut, points if card_text else (), sector,
                                sector_line(m.ticker, _shown_pct(m), sector, context)))
    rows = [
        DigestRowResponse(label=s.ticker, value=fmt_pct(s.change_pct, signed=True),
                          ticker=s.ticker, change_pct=s.change_pct)
        for s in shown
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
    failed_reads = [m for m in checked if m.reason == REASON_READ_FAILED]

    if rows:
        status = SECTION_OK
    elif checked and len(failed_reads) == len(checked):
        status = SECTION_UNAVAILABLE
    else:
        status = SECTION_EMPTY

    notes: List[str] = []
    if status == SECTION_UNAVAILABLE:
        notes.append("Not known: the weekly closes could not be read just now.")
    else:
        if week.last_session is None:
            notes.append("The market had no session in the covered week.")
        if not_known:
            notes.append(f"Not known (could not be read just now): {_list_tickers(not_known)}.")
        if no_figure:
            notes.append(f"No weekly figure: {_list_tickers(no_figure)}.")
        if not_checked:
            notes.append(f"Moves are read for the {MOVES_MAX_SYMBOLS} largest holdings.")
        if status == SECTION_EMPTY and not notes:
            notes.append("No weekly figure to show.")   # never a bare title

    # Only movers with a source: each gets exactly one reasons entry. No source name, no day,
    # no weight: the written line may name none of them.
    payload = []
    for s in shown:
        sources = []
        if s.sign != 0 and s.card_text:
            sources.append({"id": CARD_SOURCE_ID, "headline": s.card_text,
                            "detail": " ".join(s.card_points)})
        elif s.sign != 0:
            sources.extend({"id": aid, "headline": item.headline, "snippet": item.summary}
                           for aid, item in s.news)
        if sources:
            payload.append({"id": s.id, "ticker": s.ticker, "sector": s.sector or "Other",
                            "weekly_change_pct": round(s.change_pct, 2),
                            "direction": _DIRECTION_WORD[s.sign], "sources": sources})
    # No `ai_label` here: it follows the lines actually shown, which only the picks decide
    # (`portfolio_digest_service._assemble`, `ShownMover.reason_is_ai`).
    return (
        DigestSectionResponse(key=SECTION_MOVERS, title=SECTION_TITLES[SECTION_MOVERS],
                              status=status, rows=rows, note=" ".join(notes) or None),
        tuple(shown), {"movers": payload}, reads_ok,
    )


# ── The five Snapshot points, now and at the previous summary ────────────────────────────


@dataclass(frozen=True)
class AxisRead:
    """One Snapshot point as read: `level` 1-5 (0 = no holding rated), `score` the unrounded
    weighted mean (2 dp), `complete` False when any of its ratings was still loading or could
    not be read (then it is never compared), `ratings` (ticker, % of the considered value,
    rating 0-5) largest first."""

    key: str
    level: int
    score: Optional[float]
    complete: bool
    ratings: Tuple[Tuple[str, float, int], ...] = ()

    @property
    def label(self) -> str:
        return SNAPSHOT_LABELS[self.key]


@dataclass(frozen=True)
class SnapshotRead:
    axes: Tuple[AxisRead, ...]          # `SNAPSHOT_AXES` order; an axis the answer lacked is absent
    held: Tuple[str, ...]               # every entered ticker (for "added" / "removed")
    covered_pct: Optional[float] = None  # share of the portfolio's value with a rating, 0..100


def _axis_from(raw: Any, unread: Iterable[Tuple[str, str]] = ()) -> Optional[AxisRead]:
    """One axis of the radar answer (or of a stored summary). `unread` = (axis key, ticker)
    pairs whose rating FAILED to build: the radar answers those 0 ("Not rated"), exactly like a
    stock with no rating, so only the caller can tell them apart — such an axis is never
    compared (a failed read would otherwise drop a rated holding and fake a change)."""
    key = _get(raw, "key")
    if key not in SNAPSHOT_LABELS:
        return None
    level = _int_in(_get(raw, "level"), 0, 5)
    if level is None:
        return None
    score = _finite(_get(raw, "score"))
    if score is not None and not 1.0 <= score <= 5.0:
        return None
    if (level == 0) != (score is None):
        return None   # a level with no mean, or a mean with no level: not a reading
    pending = _int_in(_get(raw, "pending", 0), 0, 10_000)
    failed = {t for k, t in unread if k == key}
    complete = pending == 0
    ratings: List[Tuple[str, float, int]] = []
    seen = set()
    for h in _get(raw, "holdings") or []:
        t = clean_ticker(_get(h, "ticker"))
        w = _finite(_get(h, "weight_pct"))
        r = _int_in(_get(h, "rating"), 0, 5)
        if t is None or w is None or not 0.0 <= w <= 100.0001 or r is None or t in seen:
            complete = False   # a row we cannot read: the point is not compared
            continue
        if _get(h, "pending") is True or t in failed:
            complete = False
        seen.add(t)
        ratings.append((t, round(min(w, 100.0), 1), r))
    return AxisRead(key, level, None if score is None else round(score, 2), complete, tuple(ratings))


def read_snapshot(quality: Any, held: Sequence[str],
                  unread: Iterable[Tuple[str, str]] = ()) -> Optional[SnapshotRead]:
    """The radar answer (`PortfolioQualityResponse`, read defensively) as the five points; None
    when it carries no usable `axes` (an older shape, a failed read). `unread`: see
    `_axis_from`."""
    unread = frozenset(
        (k, t) for k, t in (p for p in unread if isinstance(p, tuple) and len(p) == 2)
        if isinstance(k, str) and isinstance(t, str)
    )
    raw_axes = _get(quality, "axes")
    if not isinstance(raw_axes, (list, tuple)):
        return None
    by_key: Dict[str, AxisRead] = {}
    for raw in raw_axes:
        axis = _axis_from(raw, unread)
        if axis is not None and axis.key not in by_key:
            by_key[axis.key] = axis
    if not by_key:
        return None
    rated = _finite(_get(quality, "radar_rated_value_pct"))
    considered = _finite(_get(quality, "considered_value_pct"))
    covered = (round(rated * considered / 100.0, 1)
               if rated is not None and considered is not None
               and 0 <= rated <= 100.0001 and 0 <= considered <= 100.0001 else None)
    return SnapshotRead(
        axes=tuple(by_key[k] for k, _ in SNAPSHOT_AXES if k in by_key),
        held=tuple(dict.fromkeys(t for t in (clean_ticker(x) for x in held) if t)),
        covered_pct=covered,
    )


def stored_snapshot(read: SnapshotRead) -> Dict[str, Any]:
    """What the cache row keeps (`facts.snapshots`) so the NEXT week's summary can say what
    changed (owner 2026-12-12: "Your last summary")."""
    return {
        "v": SNAPSHOT_STORE_VERSION,
        "held": list(read.held),
        "axes": [
            {"key": a.key, "level": a.level, "score": a.score, "complete": a.complete,
             "holdings": [[t, w, r] for t, w, r in a.ratings]}
            for a in read.axes
        ],
    }


@dataclass(frozen=True)
class Baseline:
    """The previous summary's five points (`parse_stored` of its row)."""

    week_label: str
    axes: Dict[str, AxisRead]
    held: Tuple[str, ...]

    @property
    def monday(self) -> Optional[date]:
        return week_monday(self.week_label)


def parse_stored(raw: Any, week_label: Any) -> Optional[Baseline]:
    """A stored `stored_snapshot` back, or None when it is not one (another version, a
    malformed row): no baseline then — never a guessed one."""
    if not isinstance(raw, Mapping) or raw.get("v") != SNAPSHOT_STORE_VERSION:
        return None
    if week_monday(week_label) is None:
        return None
    held = raw.get("held")
    axes_raw = raw.get("axes")
    if not isinstance(held, list) or not isinstance(axes_raw, list):
        return None
    axes: Dict[str, AxisRead] = {}
    for a in axes_raw:
        if not isinstance(a, Mapping) or not isinstance(a.get("holdings"), list):
            continue
        holdings = [
            {"ticker": h[0], "weight_pct": h[1], "rating": h[2]}
            for h in a["holdings"] if isinstance(h, list) and len(h) == 3
        ]
        parsed = _axis_from({"key": a.get("key"), "level": a.get("level"), "score": a.get("score"),
                             "holdings": holdings})
        if parsed is None or len(holdings) != len(a["holdings"]):
            continue
        complete = a.get("complete") is True and parsed.complete
        axes.setdefault(parsed.key, AxisRead(parsed.key, parsed.level, parsed.score, complete,
                                             parsed.ratings))
    return Baseline(str(week_label), axes,
                    tuple(dict.fromkeys(t for t in (clean_ticker(x) for x in held) if t)))


@dataclass(frozen=True)
class Driver:
    kind: str                  # DRIVER_*
    ticker: str
    old: int = 0               # its rating at the previous summary (0 = none counted)
    new: int = 0               # its rating now (0 = none counted)
    larger: Optional[bool] = None   # DRIVER_WEIGHT: True = a larger share of the value now


@dataclass(frozen=True)
class AxisChange:
    key: str
    state: str                 # TREND_UP / TREND_DOWN / TREND_SAME or a STATE_*
    now_level: int = 0
    then_level: int = 0
    drivers: Tuple[Driver, ...] = ()
    # False when the portfolio itself did most of the move (`_by_companies`).
    by_companies: bool = True

    @property
    def label(self) -> str:
        return SNAPSHOT_LABELS[self.key]


def _sign(x: float) -> int:
    return 1 if x > 1e-9 else -1 if x < -1e-9 else 0


def _mean(ratings: Sequence[Tuple[str, float, int]]) -> Optional[float]:
    rated = [(w, r) for _, w, r in ratings if r > 0 and w > 0]
    total = math.fsum(w for w, _ in rated)
    return math.fsum(w * r for w, r in rated) / total if total > 0 else None


def _drivers(now: AxisRead, then: AxisRead, baseline: Baseline, read: SnapshotRead,
             direction: int) -> Tuple[Driver, ...]:
    """What moved a point the way it moved (`direction` +1 / -1), largest effect first, at
    most `DRIVERS_PER_AXIS`. Only causes that push the SAME way are named, so a sentence never
    reads against the change. One weight shift, the largest, is named when nothing else explains
    the move, or when it did more than any company's own rating and the companies did not do half
    of the move (2026-12-31: INTC cut from 22% to 2% did nine tenths, and JNJ was named)."""
    then_mean = then.score if then.score is not None else _mean(then.ratings)
    if then_mean is None:
        return ()
    now_map = {t: (w, r) for t, w, r in now.ratings}
    then_map = {t: (w, r) for t, w, r in then.ratings}
    found: List[Tuple[float, str, Driver]] = []
    shifts: List[Tuple[float, str, Driver]] = []
    for t in list(dict.fromkeys(list(now_map) + list(then_map))):
        wn, rn = now_map.get(t, (0.0, 0))
        wt, rt = then_map.get(t, (0.0, 0))
        if rn and rt and rn != rt:
            push, size = _sign(rn - rt), wn / 100.0 * abs(rn - rt)
            d = Driver(DRIVER_RATING, t, rt, rn)
        elif rn and not rt:
            push, size = _sign(rn - then_mean), wn / 100.0 * abs(rn - then_mean)
            d = Driver(DRIVER_NOW_COUNTS if t in baseline.held else DRIVER_ADDED, t, 0, rn)
        elif rt and not rn:
            push, size = _sign(then_mean - rt), wt / 100.0 * abs(rt - then_mean)
            d = Driver(DRIVER_NO_LONGER_COUNTS if t in read.held else DRIVER_REMOVED, t, rt, 0)
        elif rn and rt and abs(wn - wt) >= 0.05:
            push = _sign((wn - wt) * (rn - then_mean))
            size = abs(wn - wt) / 100.0 * abs(rn - then_mean)
            if push == direction and size > 0:
                shifts.append((size, t, Driver(DRIVER_WEIGHT, t, rt, rn, larger=wn > wt)))
            continue
        else:
            continue
        if push == direction and size > 0:
            found.append((size, t, d))
    found.sort(key=lambda x: (-x[0], x[1]))
    # The LARGEST shift (2026-12-12 review: the first one in weight order was named). Never beside
    # an amount that was added or removed: that alone shrinks every other share.
    shift = min(shifts, key=lambda x: (-x[0], x[1]), default=None)
    if shift and (not found or (shift[0] > found[0][0]
                                and all(d.kind == DRIVER_RATING for _, _, d in found)
                                and not _by_companies(now, then, direction))):
        return (shift[2],)
    return tuple(d for _, _, d in found[:DRIVERS_PER_AXIS])


def _by_companies(now: AxisRead, then: AxisRead, direction: int) -> bool:
    """Whether the companies' own ratings did at least half of a point's move. The rest is the
    portfolio's: an amount added, cleared or changed. `_drivers` asks it too, so its first driver
    alone does not tell."""
    now_mean = now.score if now.score is not None else _mean(now.ratings)
    then_mean = then.score if then.score is not None else _mean(then.ratings)
    before = {t: r for t, _, r in then.ratings if r}
    rated = [(t, w, r) for t, w, r in now.ratings if r and w > 0]
    total = math.fsum(w for _, w, _ in rated)
    if now_mean is None or then_mean is None or total <= 0:
        return False
    # Today's holdings at today's weights, each from its earlier rating to today's.
    own = math.fsum(w * (r - before.get(t, r)) for t, w, r in rated) / total
    return own * direction > 0 and 2 * own * direction >= (now_mean - then_mean) * direction


def snapshot_changes(read: Optional[SnapshotRead], baseline: Optional[Baseline],
                     baseline_failed: bool = False,
                     had_earlier: bool = False) -> Tuple[AxisChange, ...]:
    """Each point now against the previous summary. A point is compared only when it was
    fully read BOTH times (`AxisRead.complete`) and rated both times; a trend is the LEVEL's
    (the names the app shows), never the unrounded score's. `baseline_failed`: the last
    summary could not be READ — never told as "no earlier summary". `had_earlier`: an earlier
    summary EXISTS but none kept its ratings (its own Snapshot read failed) — STATE_NO_POINTS,
    never "the first summary" (2026-12-12 review)."""
    if read is None:
        return ()
    out: List[AxisChange] = []
    for now in read.axes:
        if not now.complete:
            out.append(AxisChange(now.key, STATE_UNKNOWN))
            continue
        if baseline_failed:
            out.append(AxisChange(now.key, STATE_NO_BASELINE if now.level else STATE_NOT_RATED,
                                  now.level))
            continue
        then = baseline.axes.get(now.key) if baseline is not None else None
        then_level = then.level if then is not None and then.complete else 0
        if now.level == 0:
            out.append(AxisChange(now.key, STATE_NOT_RATED, 0, then_level))
            continue
        if baseline is None:
            out.append(AxisChange(now.key, STATE_NO_POINTS if had_earlier else STATE_FIRST,
                                  now.level))
            continue
        if then is None or not then.complete or then.level == 0:
            out.append(AxisChange(now.key, STATE_NO_EARLIER, now.level))
            continue
        if now.level == then.level:
            out.append(AxisChange(now.key, TREND_SAME, now.level, then.level))
            continue
        direction = 1 if now.level > then.level else -1
        out.append(AxisChange(now.key, TREND_UP if direction > 0 else TREND_DOWN, now.level,
                              then.level, _drivers(now, then, baseline, read, direction),
                              _by_companies(now, then, direction)))
    return tuple(out)


_ROW_DETAIL = {TREND_UP: "Up", TREND_DOWN: "Down", TREND_SAME: "No change"}


def _snapshot_row(c: AxisChange) -> DigestRowResponse:
    if c.state in (TREND_UP, TREND_DOWN, TREND_SAME):
        return DigestRowResponse(
            label=c.label, value=f"{LEVEL_NAMES[c.then_level]} → {LEVEL_NAMES[c.now_level]}",
            detail=_ROW_DETAIL[c.state], trend=c.state,
        )
    if c.state == STATE_FIRST:
        # The AI Insight says there is no earlier summary; the row shows the level alone.
        return DigestRowResponse(label=c.label, value=LEVEL_NAMES[c.now_level])
    if c.state in (STATE_NO_EARLIER, STATE_NO_POINTS):
        return DigestRowResponse(label=c.label, value=LEVEL_NAMES[c.now_level],
                                 detail="No earlier rating to compare")
    if c.state == STATE_NO_BASELINE:
        return DigestRowResponse(label=c.label, value=LEVEL_NAMES[c.now_level],
                                 detail="Not compared just now")
    if c.state == STATE_NOT_RATED:
        return DigestRowResponse(
            label=c.label, value="Not rated",
            detail=f"Was {LEVEL_NAMES[c.then_level]}" if c.then_level else None,
        )
    return DigestRowResponse(label=c.label, value="Not known yet")


# The Snapshot note's sentences retired on 2026-12-13 (FACTS_VERSION 13; owner: "we already have
# it above"). A summary SAVED before then still carries them, and an `outdated` answer serves the
# saved body, so every read-back drops them (`current_snapshot_note`, called by the service's
# `_with_current_copy`). Exact code-owned wordings only — never a guess at free text.
_RETIRED_SNAPSHOT_NOTE_RES: Tuple[re.Pattern, ...] = (
    re.compile(r"Each point is the value-weighted average of the stocks' own Snapshot ratings "
               r"among the largest holdings\. ETFs, funds and coins have no Snapshot rating\."),
    re.compile(r"Ratings cover \d+(?:\.\d+)?% of the portfolio's value\."),
)

# The two notes retired on 2026-12-18 (FACTS_VERSION 14), as a saved summary still carries them.
# Exact code-owned wordings only, like the ones above.
_OLD_MOVERS_NOTE_RE = re.compile(
    r"Change from the [A-Z][a-z]{2}, [A-Z][a-z]{2} \d{1,2} close to the "
    r"[A-Z][a-z]{2}, [A-Z][a-z]{2} \d{1,2} close\.")
_OLD_COMPARED_NOTE_RE = re.compile(
    r"Compared with the summary for ([A-Z][a-z]{2} \d{1,2}) to [A-Z][a-z]{2} \d{1,2}\.")
# Retired on 2026-12-31 (owner: "i don't think we need the line").
_OLD_COIN_NOTE_RE = re.compile(
    r"Crypto: CoinGecko daily close, [A-Z][a-z]{2}, [A-Z][a-z]{2} \d{1,2} to "
    r"[A-Z][a-z]{2}, [A-Z][a-z]{2} \d{1,2} \(UTC day\)\.")


def _without(note: str, sentence: str) -> Optional[str]:
    return re.sub(r"\s+", " ", note.replace(sentence, "", 1)).strip() or None


def current_movers_note(note: Optional[str]) -> Optional[str]:
    """A saved Top Movers note without its two retired sentences ("Change from the Fri, Dec 4 close
    to the Fri, Dec 11 close." and "Crypto: CoinGecko daily close, Fri, Dec 4 to Fri, Dec 11 (UTC
    day)."); None when nothing is left, unchanged without them. Pure."""
    for retired in (_OLD_MOVERS_NOTE_RE, _OLD_COIN_NOTE_RE):
        m = retired.search(note) if isinstance(note, str) else None
        if m is not None:
            note = _without(note, m.group(0))
    return note


def current_snapshot_compare(subtitle: Optional[str], note: Optional[str],
                             week: Optional[date]) -> Tuple[Optional[str], Optional[str]]:
    """(subtitle, note) of a saved Snapshot ratings section, as today's code words them: the old
    "Compared with the summary for Nov 30 to Dec 4." note goes. When that Monday is the one before
    `week` (the saved summary's own Monday; None when unknown) nothing replaces it; otherwise the
    subtitle says "Since the week of Nov 30". Without such a note, unchanged. Pure."""
    m = _OLD_COMPARED_NOTE_RE.search(note) if isinstance(note, str) and not subtitle else None
    if m is None:
        return subtitle, note
    before = week - timedelta(days=7) if week is not None else None
    if before is not None and m.group(1) == f"{before.strftime('%b')} {before.day}":
        new = None
    else:
        new = f"Since the week of {m.group(1)}"
    return new, _without(note, m.group(0))


def current_snapshot_note(note: Optional[str]) -> Optional[str]:
    """A saved Snapshot ratings note without the retired method and coverage sentences; None when
    nothing is left. Any other text (the week compared with, the not-known lines) is kept as
    written. Pure; a non-str is returned unchanged."""
    if not isinstance(note, str):
        return note
    out = note
    for pattern in _RETIRED_SNAPSHOT_NOTE_RES:
        out = pattern.sub("", out)
    if out == note:
        return note
    out = re.sub(r"\s+", " ", out).strip()
    return out or None


def _snapshots(read: Optional[SnapshotRead], read_failed: bool, baseline: Optional[Baseline],
               changes: Sequence[AxisChange], week: CoveredWeek) -> DigestSectionResponse:
    title = SECTION_TITLES[SECTION_SNAPSHOTS]
    if read is None:
        if read_failed:
            return DigestSectionResponse(
                key=SECTION_SNAPSHOTS, title=title, status=SECTION_UNAVAILABLE,
                note="Not known: the Snapshot ratings could not be read just now.")
        return DigestSectionResponse(
            key=SECTION_SNAPSHOTS, title=title, status=SECTION_EMPTY,
            note="Snapshot ratings need at least two holdings with a value.")
    if all(c.state == STATE_NOT_RATED for c in changes):
        return DigestSectionResponse(
            key=SECTION_SNAPSHOTS, title=title, status=SECTION_EMPTY,
            note="None of the largest holdings has a Snapshot rating to show. ETFs, funds and "
                 "coins have no Snapshot rating.")
    # The method and the coverage are NOT repeated here (owner 2026-12-13: "we already have it
    # above"): the Snapshots card, which shows this section, draws both, and its info sheet explains
    # the averaging. Only the not-known states stay.
    notes: List[str] = []
    if any(c.state == STATE_UNKNOWN for c in changes):
        notes.append("Not known yet: a rating was still loading or could not be read just now. "
                     "Try again later.")
    if any(c.state == STATE_NO_BASELINE for c in changes):
        notes.append("The last summary could not be read just now, so nothing is compared. "
                     "Try again later.")
    # Only over rows that ARE compared: with every point new, unread or unrated, "Since the week
    # of Nov 16" would sit over bare levels.
    compared = any(c.state in (TREND_UP, TREND_DOWN, TREND_SAME)
                   or (c.state == STATE_NOT_RATED and c.then_level) for c in changes)
    return DigestSectionResponse(key=SECTION_SNAPSHOTS, title=title, status=SECTION_OK,
                                 subtitle=(snapshots_subtitle(baseline.monday, week.monday)
                                           if baseline is not None and compared else None),
                                 rows=[_snapshot_row(c) for c in changes],
                                 note=" ".join(notes) or None)


# ── The facts ────────────────────────────────────────────────────────────────────────────


@dataclass
class DigestFacts:
    week: CoveredWeek
    today: date
    holdings_count: int
    held: Tuple[str, ...]                          # the advice scan's `held` (now + last summary)
    spans: Tuple[str, ...]                         # the advice scan's `facts_spans`
    sections: Dict[str, DigestSectionResponse]     # code-rendered rows; `text` empty
    movers: Tuple[ShownMover, ...] = ()
    changes: Tuple[AxisChange, ...] = ()
    baseline: Optional[Baseline] = None
    # What the cache row keeps for next week (`stored_snapshot`); None = the radar was not read.
    stored: Optional[Dict[str, Any]] = None
    model_payload: Dict[str, Any] = field(default_factory=dict)
    # Code-written lines on the week's market / sector / holdings context (`context_payload`):
    # what a written summary may rest on besides the movers' sources.
    context_lines: Tuple[str, ...] = ()
    # The week's direction by name (`context_directions`, plus the shown movers' company and
    # coin names, `holding_aliases`): what a written line may say moved.
    directions: Dict[str, int] = field(default_factory=dict)
    # ticker → the names a line may use for that holding (`holding_names`): a mover's own name
    # is never "not in its sources" or an outlet (round 3: "Morningstar" for MORN).
    names: Dict[str, Tuple[str, ...]] = field(default_factory=dict)
    # False when any read FAILED (a weekly close, a mover's news, a Snapshot rating): the
    # service then caches the digest briefly, so the next tap after the outage re-reads instead
    # of serving the gap for the rest of the week.
    complete: bool = True

    def section_has_data(self, key: str) -> bool:
        s = self.sections.get(key)
        return bool(s is not None and s.status == SECTION_OK)

    @property
    def movers_to_pick(self) -> Tuple[ShownMover, ...]:
        """The movers whose reason the model writes: those with a source (the Updates move
        card or the week's articles; a flat week has none)."""
        return tuple(m for m in self.movers if m.sources())

    @property
    def has_summary_input(self) -> bool:
        """Whether a Top Movers summary has anything to rest on: a mover with a source, or a
        market / sector figure in the context (`context_payload` groups)."""
        groups = (self.model_payload.get("context") or {}).get("groups") \
            if isinstance(self.model_payload, Mapping) else None
        return bool(self.movers) and (bool(self.movers_to_pick) or bool(groups))

    def summary_sources(self) -> Tuple[str, ...]:
        """Everything a written summary may rest on: every mover's sources and the context
        lines (the grounding check's pages)."""
        return tuple(text for m in self.movers for _, text in m.sources()) + self.context_lines

    def outlets(self) -> Tuple[str, ...]:
        """Every outlet of an offered article: no written line may name one."""
        return tuple(dict.fromkeys(o for m in self.movers for o in m.outlets()))


def build_facts(
    insights: Any,
    *,
    week: CoveredWeek,
    today: date,
    entered_tickers: Sequence[str],
    moves: Sequence[WeeklyMove],
    reasons: Mapping[str, MoverReason],
    snapshot: Optional[SnapshotRead],
    snapshot_failed: bool = False,
    baseline: Optional[Baseline] = None,
    baseline_failed: bool = False,
    had_earlier: bool = False,
    context: Optional[Mapping[str, Any]] = None,
    context_failed: bool = False,
) -> DigestFacts:
    """Assemble the two code-rendered sections and the model's payload from what was read.
    `snapshot` None with `snapshot_failed` = the ratings read failed ("Not known");
    `baseline_failed` = the last summary could not be read (nothing compared, said so);
    `had_earlier` = an earlier summary exists although none kept its ratings
    (`snapshot_changes`); `context` = context symbol → weekly % (`context_symbols`), with
    `context_failed` when that read failed (no context then, the digest kept briefly)."""
    weights = scored_weights(insights)
    held_list: List[str] = []
    # The tickers a sentence may name: held now, and held at the last summary (a "no longer has
    # an amount" driver names one of those; the advice scan refuses any other ticker).
    earlier: List[str] = []
    if baseline is not None and not baseline_failed:
        earlier = list(baseline.held) + [t for a in baseline.axes.values() for t, _, _ in a.ratings]
    for t in (list(entered_tickers) + [_get(h, "ticker") for h in (_get(insights, "holdings") or [])]
              + earlier):
        c = clean_ticker(t)
        if c and c not in held_list:
            held_list.append(c)

    sectors = holding_sectors(insights)
    names = holding_names(insights)
    context = {} if context_failed else dict(context or {})
    movers_section, shown, movers_payload, reasons_ok = _movers(moves, weights, week, reasons,
                                                                sectors, context)
    ctx_payload, ctx_lines = context_payload(context, moves, sectors)
    directions = context_directions(context, moves)
    directions.update(holding_aliases(shown, held_list, names))
    changes = snapshot_changes(snapshot, None if baseline_failed else baseline, baseline_failed,
                               had_earlier=had_earlier and not baseline_failed)
    snapshots_section = _snapshots(snapshot, snapshot_failed, baseline, changes, week)

    spans: List[str] = list(held_list)
    spans.extend(SNAPSHOT_LABELS.values())
    spans.extend(LEVEL_NAMES.values())
    spans.extend(SECTION_TITLES.values())
    spans.extend(["Caydex", "Snapshot", "Insiders", "Ownership"])

    count = _get(insights, "holdings_count")
    holdings_count = count if isinstance(count, int) and not isinstance(count, bool) and count > 0 \
        else len(weights)

    payload = {
        "week": {"from": week.monday.isoformat(), "to": week.friday.isoformat()},
        **movers_payload,
        "context": ctx_payload,
    }
    complete = (
        not any(isinstance(m, WeeklyMove) and m.reason == REASON_READ_FAILED for m in moves)
        and reasons_ok
        and not context_failed
        and snapshot is not None
        and not baseline_failed
        and all(c.state != STATE_UNKNOWN for c in changes)
        and movers_section.status != SECTION_UNAVAILABLE
    )
    return DigestFacts(
        week=week,
        today=today,
        holdings_count=holdings_count,
        held=tuple(held_list),
        spans=tuple(dict.fromkeys(s for s in spans if isinstance(s, str) and len(s) >= 2)),
        sections={SECTION_MOVERS: movers_section, SECTION_SNAPSHOTS: snapshots_section},
        movers=shown,
        changes=changes,
        baseline=None if baseline_failed else baseline,
        stored=stored_snapshot(snapshot) if snapshot is not None else None,
        model_payload=payload,
        context_lines=ctx_lines,
        directions=directions,
        names=names,
        complete=complete,
    )
