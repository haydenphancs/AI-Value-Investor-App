"""
Holders service — fetches institutional holder data, insider trading, and
insider roster from FMP, computes shareholder breakdown, recent activities,
and returns a response matching the iOS HoldersData struct.

Uses a two-tier cache-aside pattern:
  Tier 1 — in-memory dict (5-minute TTL)
  Tier 2 — Supabase ``holders_cache`` table (24-hour TTL)

Smart Money tabs currently return placeholder data.
"""

import asyncio
import hashlib
import json
import logging
import math
import re
import time
from datetime import date, datetime, timezone, timedelta
from typing import (
    Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Set, Tuple,
)

from app.services._stale_while_revalidate import (
    KIND_HOLDERS,
    STALE_MEMO_MAX_LARGE,
    CachedRow,
    StaleWhileRevalidate,
    SwrPolicy,
    Tier2Probe,
    iso_utc,
    note_probe,
    read_cache_row_sync,
    with_build_time,
)
from app.database import get_supabase
from app.utils.inflight import fail_shared_future
from app.integrations.fmp import (
    FMPNotEntitledException,
    FMPPartialPageException,
    get_fmp_client,
)
from app.services._insider_common import (
    classify_insider_transaction,
    INSIDER_MAX_PAGES,
    INSIDER_PAGE_SIZE,
    INSIDER_SPLITS_UNREAD,
    _normalize_cik,
    VALUE_ESTIMATED,
    VALUE_UNPRICED,
    clean_role_title,
    close_lookup,
    distinct_trades,
    insider_row_date,
    insider_row_shares,
    insider_row_value,
    insider_percent_base,
    insider_split_rows,
    insider_window_cutoff,
    is_equity_line,
    issuer_roster,
    needs_close,
    _display_name,
    prepare_insider_rows,
    prices_per_share,
    priced_close_lookup,
    read_ads_ratio,
    restated_share_count,
    share_class_multiple,
    split_days_of,
    split_lookup_needed,
    split_steps,
)
from app.services._insider_holdings import (
    every_class_counted, in_todays_shares, insider_holdings_from_rows, roster_from_holdings,
    without_former_insiders,
)
from app.services.company_shares_service import get_company_shares_service
from app.services.free_float import (
    company_count, counts_far_fewer, filed_percentages, float_row_problem, newest_float_row,
    ownership_count, ownership_scale, read_float_row, same_count,
)
from app.services.corporate_actions_service import (
    effective_window_for_quarter,
    corporate_actions_source,
    history_in_todays_shares,
    possible_split,
    recent_quarters,
    window_for_quarters,
    with_live_bar,
)
from app.services._whale_common import (
    parse_congress_amount_dollars,
    calc_13f_trade_dollars,
    is_implausible_share_flow,
    restate_prev_shares_for_split,
    SPLIT_SUPPRESS,
)
from app.utils.depositary_shares import may_be_ads
from app.utils.market_hours import session_trading_date
from app.utils.period_labels import latest_filed_13f_quarter
from app.services.entitlements import (
    TIER_PRO,
    congress_holders_unlocked,
    required_tier_for_congress_holders,
)
from app.schemas.holders import (
    CongressActivitiesDataSchema,
    CongressActivitySchema,
    CongressActivitySummarySchema,
    DailyPricePointSchema,
    HoldersResponse,
    InstitutionalActivitySchema,
    InstitutionalHolderSchema,
    InsiderActivitiesDataSchema,
    InsiderActivitySchema,
    InsiderActivitySummarySchema,
    InsiderHoldingsSchema,
    OwnershipDetailSchema,
    RecentActivitiesFlowSummarySchema,
    RecentActivitiesSchema,
    ShareholderBreakdownSchema,
    SmartMoneyDataSchema,
    SmartMoneyFlowDataPointSchema,
    SmartMoneyFlowSummarySchema,
    StockPriceDataPointSchema,
    Top10OwnersSchema,
    TopInsiderSchema,
    TopInstitutionSchema,
)
from app.services.price_service import price_source

logger = logging.getLogger(__name__)

# ── In-memory cache ───────────────────────────────────────────────
_cache: Dict[str, Tuple[float, Any]] = {}
_CACHE_TTL = 300  # 5 minutes


def _cache_get(key: str) -> Optional[Any]:
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, value = entry
    if time.time() - ts > _CACHE_TTL:
        del _cache[key]
        return None
    return value


# Hard cap on the in-memory tier. A HoldersResponse is one of the largest
# payloads in the codebase (8 quarters + 13 months + ~500 daily price points +
# every institutional/insider/congress activity row — hundreds of KB for an
# active ticker) and the dict had NO eviction: every ticker ever requested was
# pinned for its full TTL, and expired entries were only reclaimed if that exact
# key was read again. A crawl over a few thousand symbols grew it without bound.
_CACHE_MAX_ENTRIES = 256


def _cache_set(key: str, value: Any) -> None:
    _cache[key] = (time.time(), value)
    if len(_cache) <= _CACHE_MAX_ENTRIES:
        return
    # Sweep expired entries first; only if that isn't enough, drop the oldest.
    now = time.time()
    for k in [k for k, (ts, _) in _cache.items() if now - ts > _CACHE_TTL]:
        _cache.pop(k, None)
    while len(_cache) > _CACHE_MAX_ENTRIES:
        oldest = min(_cache, key=lambda k: _cache[k][0])
        _cache.pop(oldest, None)


class _HoldersEntry(NamedTuple):
    """A built response plus the CRITICAL sources that failed for it. The 5-minute tier and
    the in-flight future carry the pair, so a caller that freezes the response further down
    (the report's collection cache, the ownership snapshot's 24h row) can tell a degraded
    build from a complete one — `get_holders` used to drop the status, and a build holders
    itself refused to persist was pinned downstream anyway."""

    result: Any
    degraded: Tuple[str, ...]


def _as_entry(value: Any) -> _HoldersEntry:
    """A cached value as an entry; a bare response (no status recorded) reads as complete."""
    return value if isinstance(value, _HoldersEntry) else _HoldersEntry(value, ())


# ── In-flight deduplication ───────────────────────────────────────
_inflight: Dict[str, asyncio.Future] = {}

# Strong refs for fire-and-forget persistence writes. asyncio only holds a WEAK
# reference to a task, so a bare `ensure_future(...)` can be collected before it
# runs — the write silently never happens.
_background_tasks: set = set()

# ── Ticker validation ────────────────────────────────────────────
_TICKER_RE = re.compile(r"^[A-Z]{1,5}(-[A-Z]{1,2})?$")


def _validate_ticker(ticker: str) -> str:
    ticker = ticker.upper().strip()
    if not _TICKER_RE.match(ticker):
        raise ValueError(f"Invalid ticker symbol: {ticker!r}")
    return ticker


# ── Helpers ───────────────────────────────────────────────────────

def _safe_float(record: Dict[str, Any], key: str, default: float = 0.0) -> float:
    """Safely extract a FINITE float value from a dict.

    NaN / ±Inf coerce to ``default`` — they are NOT passed through. FMP payloads
    can carry the non-standard JSON tokens ``NaN`` / ``Infinity`` (httpx's
    ``response.json()`` parses them into Python floats without raising), and
    ``float("NaN")`` / ``float(float('inf'))`` also do not raise. A non-finite
    value reaching a REQUIRED response float 500s the ENTIRE Holders tab: FastAPI
    serializes via Starlette's ``JSONResponse``, which renders with
    ``json.dumps(..., allow_nan=False)`` and raises ``ValueError`` on any NaN/Inf.
    (This mirrors the isfinite guard in growth_service / profit_power_service.)
    """
    val = record.get(key)
    if val is None:
        return default
    try:
        result = float(val)
    except (ValueError, TypeError):
        return default
    return result if math.isfinite(result) else default


def _holder_name(record: Dict[str, Any], default: str = "Unknown") -> str:
    """Resolve an institutional holder's display name, never returning None.

    ``record.get("investorName", record.get("holder", "Unknown"))`` looks safe but
    is NOT: ``dict.get(key, default)`` only falls back when the key is ABSENT. FMP
    13F rows routinely carry ``"investorName": null`` (unattributed filings), so
    the expression yields ``None`` → ``InstitutionalHolderSchema(name=None)`` raises
    a Pydantic ValidationError → the endpoint's ``except Exception`` turns the
    ENTIRE Holders tab into a 502 because of one bad row. ``or``-chaining also
    collapses blank strings, which read as an anonymous row in the UI.
    """
    for key in ("investorName", "holder"):
        val = record.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if val is not None and not isinstance(val, str):
            text = str(val).strip()
            if text:
                return text
    return default


def _safe_int(value: Any, default: int = 0) -> int:
    """Coerce a possibly-None/NaN/Inf/str value to a finite int.

    FMP institutional position counts (``newPositions``, ``closedPositions`` …)
    feed ``int(...)`` directly; ``int(float('nan'))`` raises ``ValueError``, so an
    NaN token there would 500 the flow-summary build. Non-finite / unparseable →
    ``default``.
    """
    if value is None:
        return default
    try:
        f = float(value)
    except (ValueError, TypeError):
        return default
    if not math.isfinite(f):
        return default
    return int(f)


# Backward-compat alias — callers use the private name; shared impl lives in _insider_common.
_classify_insider_transaction = classify_insider_transaction

# Per-symbol insider window fetch — shared with the report collector (`_insider_common`).
_INSIDER_PAGE_SIZE = INSIDER_PAGE_SIZE
_INSIDER_MAX_PAGES = INSIDER_MAX_PAGES


def _settle_insider_window(ticker: str, value: Any, degraded: List[str]) -> List[Dict[str, Any]]:
    """Land the fail-closed insider window fetch (`get_insider_trades_since`).

    * rows → as-is;
    * page cap hit (`FMPPartialPageException` with no LOST page) → the rows that arrived:
      a contiguous newest span of a company that files more than the cap per year. That is
      the company's state, not an outage, so it is served AND persisted (marking it degraded
      would rebuild a heavy filer from FMP on every 5-minute miss, forever) — logged;
    * a lost page or any other failure → what arrived (or nothing), marked degraded so the
      build is served best-effort for 5 minutes and never pinned in the 24h tier. This used
      to be a plain `[]` swallowed in the client and persisted as "no insider activity".
    """
    if isinstance(value, FMPNotEntitledException):
        # Outside the licence: permanent, like the 403/404 the client already answers with
        # [] — marking it degraded would rebuild this ticker from FMP on every 5-min miss.
        logger.warning(
            "Insider trading not entitled for %s (%s) — served as no rows", ticker, value
        )
        return []
    if isinstance(value, FMPPartialPageException):
        rows = [r for r in (value.partial or []) if isinstance(r, dict)]
        if value.pages_failed == 0:
            logger.warning(
                "[holders-insider-cap] %s: insider window walk hit its %d-page cap with %d rows "
                "— serving the newest span (%s)", ticker, _INSIDER_MAX_PAGES, len(rows), value,
            )
            return rows
        logger.warning(
            "Insider trading fetch INCOMPLETE for %s (%d row(s) arrived): %s — serving them, "
            "not persisting", ticker, len(rows), value,
        )
        degraded.append("Insider trading")
        return rows
    if isinstance(value, Exception):
        logger.warning(
            "Insider trading fetch failed for %s: %s: %s", ticker, type(value).__name__, value
        )
        degraded.append("Insider trading")
        return []
    if not isinstance(value, list):
        logger.warning(
            "Insider trading fetch for %s returned %s, expected list", ticker, type(value).__name__
        )
        degraded.append("Insider trading")
        return []
    return value


_issuer_roster = issuer_roster


# ── Insider-feed freshness (Ask Cay AI's ownership tool, 2026-10-07) ───────────────
#
# The Holders row lives up to 24 h and nothing invalidates it when a Form 4 lands, so the chat
# tool asks one cheap question before trusting an old build: does the feed's newest page hold
# a filing this build did not read? The build records its NEWEST filing date and the identity
# of every raw row filed on it; the probe reads one page and compares.

#: Rows the freshness probe reads (the feed is newest first; one call).
_PROBE_ROWS = 50
#: More rows than this on the newest filing date: identities are not kept, and only a LATER
#: filing date counts as new (a busy day must not make every probe look new).
_MARKER_MAX_IDS = 500
_FILED_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _latest_filing_day(today: Optional[date] = None) -> str:
    """The last filing date a feed row may carry: today (UTC) plus a day of slack — the bound
    `_insider_holdings` puts on the same feed's filing dates."""
    return ((today or datetime.now(timezone.utc).date()) + timedelta(days=1)).isoformat()


def _filed_day10(row: Dict[str, Any], latest: str) -> str:
    """A raw row's filing date (``YYYY-MM-DD``; FMP may append a time), else "" — "" too for
    a date that is not a real calendar day or falls after `latest` (`_latest_filing_day`).

    Review F6 (2026-10-07): unbounded, one corrupt filing date ('2062-…', '2026-99-99') became
    the build's newest filing — the freshness marker — and every later probe answered 'nothing
    newer' for as long as the feed kept that row. The marker and the probe both read dates
    through here, so they ignore such a row alike."""
    filed = row.get("filingDate")
    if not isinstance(filed, str) or not _FILED_RE.match(filed):
        return ""
    day = filed[:10]
    try:
        date.fromisoformat(day)
    except ValueError:
        return ""
    return day if day <= latest else ""


def _impossible_filing_date(row: Dict[str, Any], latest: str) -> bool:
    """The row CARRIES a filing date, and no real filing can have it."""
    return row.get("filingDate") not in (None, "") and not _filed_day10(row, latest)


def congress_window(now: Optional[datetime] = None) -> Tuple[str, str]:
    """The first and the last trade day (both counted) of the Congress totals and chart: the
    trailing 365 days, the insider card's own window beside them (`insider_window_cutoff`).

    Twelve whole CALENDAR months until 2026-12-27. On Dec 27 that window began on Jan 1, so
    Apple's $5M-$25M sale of Dec 30, 2025 was the first row listed under a "Last 12 Months"
    card that read $1.06M sold (the true total: about $16.06M)."""
    now = now or datetime.now(timezone.utc)
    return insider_window_cutoff(now), now.strftime("%Y-%m-%d")


def in_congress_window(day: Any, start: str, end: str) -> bool:
    """Whether a trade dated ``day`` counts. Days are compared as text, so whatever is not a real
    calendar day is refused first ("N/A" sorts after every date), and so is a day after `end`:
    nobody has traded tomorrow, a filing that says so carries a typo."""
    if not isinstance(day, str) or len(day) != 10:
        return False
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return False
    return start <= day <= end


def _insider_row_identity(row: Dict[str, Any]) -> str:
    """A short, stable fingerprint of one raw feed row — the fields a filing reports."""
    fields = [row.get(k) for k in (
        "reportingCik", "reportingName", "transactionDate", "filingDate", "formType",
        "transactionType", "securityName", "securitiesTransacted", "securitiesOwned",
        "directOrIndirect", "acquisitionOrDisposition", "price",
    )]
    return hashlib.sha1(json.dumps(fields, default=str).encode("utf-8")).hexdigest()[:16]


def _insider_feed_marker(
    rows: Any, *, ticker: str = "", today: Optional[date] = None,
) -> Tuple[Optional[str], List[str]]:
    """``(newest filing date among the raw rows, sorted identities of the rows filed on it)``;
    ``(None, [])`` with no dated row. A row with an impossible filing date is left out (F6)."""
    latest = _latest_filing_day(today)
    dated: List[Tuple[str, Dict[str, Any]]] = []
    impossible = 0
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        day = _filed_day10(r, latest)
        if day:
            dated.append((day, r))
        elif _impossible_filing_date(r, latest):
            impossible += 1
    if impossible:
        logger.warning(
            "[holders-insider-marker] %s: %d insider row(s) carry an impossible filing date (not "
            "a calendar day, or after %s) — left out of the freshness marker", ticker or "?",
            impossible, latest,
        )
    if not dated:
        return None, []
    newest = max(day for day, _ in dated)
    ids = sorted({_insider_row_identity(r) for day, r in dated if day == newest})
    return newest, (ids if len(ids) <= _MARKER_MAX_IDS else [])


_SUPABASE_CACHE_TTL_HOURS = 24

#: Stamped into `holders_cache.response_json`; a row without the current value is
#: refused on read and rebuilt. Bump when the way a stored value is COMPUTED changes,
#: or the 24h tier keeps serving the old formula — exactly how AAPL's laundered
#: "Institutions 100.0%" row would have outlived its fix by a day.
#:
#: 1 → pre-versioning rows have no key and never match (the intent). Introduced with
#:     the institutional-percent plausibility gate (TestFlight E5, 2026-09-17).
#: 2 → insider rows rebuilt (2026-10-03): "Ordinary Shares" / "Common Shares" lines counted
#:     (NYAX read Buys 0 beside a Home CEO Buys card), warrants dropped, other issuers'
#:     rows filtered by CIK (BRK-B), Form 4/A amendments counted once, cleaned titles.
#: 3 → the row carries `ownership_detail` (2026-10-05): each insider's balance after their
#:     latest Form 4 transactions, for Ask Cay AI's ownership tool. A v2 row has none, and
#:     serving it would answer "how many shares does he own?" with "unavailable" for a day.
#: 4 → `ownership_detail` computed by the final review's rules (2026-10-07): a traded direct
#:     lot stays beside the main holding, equal same-day trusts stay two holdings, the stale
#:     cut reads filing dates, and the freshness marker ignores impossible filing dates. A v3
#:     row (written only by pre-release servers) could pin a marker in the future for a day.
#: 5 → round-5 review (2026-10-07): a direct holding opened from 0 and emptied over several
#:     days keeps its reported 0 as the current figure (a v4 row showed an older figure in
#:     its place), the direct cap keeps the running holding behind a run of from-zero awards,
#:     and an emptied from-zero lot no longer joins a same-day 'one of 0 or X'.
#: 6 → one insider roster (2026-10-08): the Top 10 Insiders sheet reads each person's direct
#:     holding after their latest Form 4 (`roster_from_holdings`, the balances chat states)
#:     instead of the first raw row per name — a v5 row showed CRWV's Venturo at an RSU line's
#:     984,380 beside chat's 302,526. The row also carries the float figure chat states
#:     (`ownership_detail.float_*`) and each congressional disclosure's filing date.
#: 7 → (2026-11-05) an open-market row with no price takes the trade-date close (marked
#:     `price_estimated` / `usd_estimated`), Class A and Class B share one unit on the chart,
#:     the list and the roster, and a joint Form 4 line counts once.
#: 8 → (2026-12-20) the insider bars and the summary card count every trade in today's shares:
#:     a v7 row added SNDK's 88K shares sold before its split to 31K sold after it.
#: 9 → (2026-12-21, Overview deep check) the breakdown carries `insiders_unknown` (no usable
#:     float row: the 0.0 insider figure is a placeholder, which the Overview's ownership card
#:     scored as the worst case "0% insiders"); a v8 row has no flag. A build whose shares-float
#:     read or a 13F quarter read failed transiently is no longer stored at all.
#: 10 → (2026-12-27) the Congress totals and chart count the trailing 365 days, like the insider
#:     card beside them, and the totals say from which day (`window_start`). A v9 row counted
#:     whole calendar months: Apple's card left out a $5M-$25M sale listed right under it.
#: 11 → (2026-12-28) institutions: a quarter carries its real net on one side. The bought/sold
#:     split of a v10 row was estimated and came out near 3:2 for almost every company. A sale
#:     filed several times under several owners counts once, and people who have left the
#:     company are off the insider list.
#: 12 → (2026-12-31) after a stock split the eight institution quarters are counted in one kind of
#:     share and the quarter's dollars use the filed price; the Congress trades its card counts
#:     are listed first; an insider figure from a float row that cannot be right is unknown.
#: 13 → (2026-12-31) every percentage but the insiders' total (100 − free float) is a share of the
#:     company's own count of today: where FMP divided by far fewer shares, NuScale's largest
#:     holder read 17.1% instead of 6.8%. Holdings are in today's shares from a split's first day.
#: 14 → (2026-12-31) an ADR's Top 10 Insiders: its price and share count are per US share, its
#:     filings count ordinary shares. A v13 row read Toyota's chairman (ten to one) at $5,440.6M and
#:     2.07% instead of $544M and 0.21%.
#: 15 → (2027-01-01) an insider with two share classes is listed with both, where the company's count
#:     holds both. A v14 row had SES AI's CEO at 1.55%, the Class A shares alone, instead of 12.93%.
#: 16 → (2027-01-01) eleven more ADRs have their number written down (`_ADS_KNOWN`): a v15 row lists no
#:     insider for Honda, Takeda or Mizuho.
#: 17 → (2027-01-01) a float in other shares than the company's (`free_float._in_one_unit`) and a trade
#:     filed with what all its shares were worth (`prices_per_share`) are put right: a v16 row reads
#:     "Insiders 80.0%" and "1,805 shares at $86929.24" at Mizuho.
#: 18 → (2027-01-01) the free float of 43 foreign companies with a large owner is their home listing's
#:     (`free_float._HOME_LISTING`): a v17 row reads "Insiders 0.0%" at NetEase, whose founder has 45%.
_HOLDERS_PAYLOAD_VERSION = 18
_VERSION_KEY = "payload_version"

#: Degraded reasons of the Institutions 2-year flow (`_build_hedge_fund_smart_money`): a quarter
#: whose positions-summary read failed transiently with no stored row to fall back on, or the
#: split lookup that withheld the missing quarters. Either quarter reads as zero in the 2-year
#: net — which can flip its SIGN — so the build is never stored, and the Overview's ownership
#: card (`ownership_snapshot_service`) prints "—" for Institutional Activity.
INST_FLOW_QUARTER_FAILED = "Inst quarter flow"
INST_FLOW_SPLITS_FAILED = "Inst quarter splits"
INST_FLOW_UNKNOWN_REASONS = frozenset({INST_FLOW_QUARTER_FAILED, INST_FLOW_SPLITS_FAILED})

#: Below this insider block, `institutions + insiders > 100` is physically impossible
#: (nobody double-counts a 0.1% insider stake); at or above it the overlap is REAL — at a
#: controlled company the >10% insider block is itself a 13F filer (PLCE: freeFloat 34.96
#: with ownershipPercent 78.35), which the breakdown deliberately reports unclamped.
_INST_OVERLAP_INSIDER_FLOOR = 5.0


def _institutional_pct_plausible(pct: Optional[float], insiders_pct: float) -> bool:
    """Could ``pct`` be a real institutional-ownership percentage beside ``insiders_pct``?

    A physical bound, not a magic ceiling: FMP's 13F roll-up runs to 95–105% on small
    caps through amended-filing over-counting, and a fixed 99 would blank those. What
    cannot be true is >100%, or a total above 100% when the insider block is too small
    to be the double-counted party. That is exactly the AAPL shape (0.1 + 100.0).
    """
    if pct is None or not math.isfinite(pct) or pct <= 0.0 or pct > 100.0:
        return False
    if insiders_pct < _INST_OVERLAP_INSIDER_FLOOR and pct + insiders_pct > 100.0:
        return False
    return True


def _resolve_institutional_pct(
    inst_summary: Dict[str, Any],
    insiders_pct: float,
    outstanding_shares: float,
    inst_holders: List[Dict[str, Any]],
    prior_summary: Optional[Dict[str, Any]] = None,
    count_short: bool = False,
) -> Tuple[Optional[float], str]:
    """``(institutional %, source)`` down a numeric-first fallback chain, or ``(None,
    "unknown")`` when nothing plausible survives.

    Order: the summary's own ``ownershipPercent`` → recompute from the 13F share count
    over shares outstanding (rescues a stale denominator; NOT inflated share counts) →
    ``lastOwnershipPercent`` on the same row, else the prior settled quarter (fetched only
    when the gate trips) → the top-holder sum (a lower bound; partial by construction).
    Every candidate passes the same plausibility gate. ``count_short``: FMP divided by far fewer
    shares than the company has (`_institutions_of_today`), so neither its percentage nor an
    earlier quarter's is used.
    """
    def ok(v: Optional[float]) -> bool:
        return _institutional_pct_plausible(v, insiders_pct)

    def num(rec: Any, key: str) -> Optional[float]:
        if not isinstance(rec, dict) or rec.get(key) is None:
            return None
        v = _safe_float(rec, key, float("nan"))
        return v if math.isfinite(v) else None

    raw = None if count_short else num(inst_summary, "ownershipPercent")
    if ok(raw):
        return raw, "summary"

    shares_13f = num(inst_summary, "numberOf13Fshares")
    if shares_13f is not None and outstanding_shares and outstanding_shares > 0:
        recomputed = shares_13f / outstanding_shares * 100.0
        if ok(recomputed):
            return recomputed, "recomputed"

    last = None if count_short else num(inst_summary, "lastOwnershipPercent")
    if ok(last):
        return last, "last_quarter"
    prior = None if count_short else num(prior_summary, "ownershipPercent")
    if ok(prior):
        return prior, "last_quarter"

    if inst_holders:
        total = 0.0
        for h in inst_holders:
            if not isinstance(h, dict):
                continue
            v = num(h, "ownership")
            if v is None:
                v = num(h, "percentOfSharesHeld")
            if v is not None and v > 0:
                total += v
        if ok(total):
            return total, "top_holders_sum"

    return None, "unknown"


#: A 13F percentage below this says only roughly how many shares FMP divided by: it sends four
#: decimals.
_COUNTING_PCT = 0.01
#: A price that falls to this, or rises to its inverse, from one day to the next can be a split of
#: 2-for-1 or more whose figures FMP is late with. Ten times too much is worse than a week of FMP's
#: own percentages after such a day (25 in two years of 466 companies). A smaller fall says nothing:
#: a company with 1.3 times the shares FMP counts and a bad day of 30% reads like a 4-for-3.
_HALVED = 0.55
#: FMP has settled everything after a split by then.
_SPLIT_SETTLES_DAYS = 7


def _holder_pct(holder: Dict[str, Any]) -> float:
    """FMP's percentage of one 13F row, 0-100; 0.0 when it sent none."""
    return _safe_float(holder, "ownership", _safe_float(holder, "percentOfSharesHeld", 0.0))


def _counted_by_fmp(holder: Dict[str, Any]) -> Optional[float]:
    """How many shares FMP divided by for one 13F row; None when the row does not say."""
    pct = _holder_pct(holder)
    return ownership_count(holder.get("sharesNumber"), pct) if pct >= _COUNTING_PCT else None


def _history_rows(historical: Any) -> List[Dict[str, Any]]:
    """The rows of FMP's daily price history, whichever shape it came in."""
    rows = historical.get("historical") if isinstance(historical, dict) else historical
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _filed_price(holder: Dict[str, Any]) -> Optional[float]:
    """What one 13F row valued a share at, None without shares or a value."""
    shares = _safe_float(holder, "sharesNumber", 0.0)
    value = _safe_float(holder, "marketValue", _safe_float(holder, "value", 0.0))
    return value / shares if shares > 0 and value > 0 else None


class _ShareBasis(NamedTuple):
    """In which shares a build counts its percentages (`HoldersService._share_basis`)."""

    per_filed: Optional[float]   # today's shares per share of the 13F day; None = keep FMP's percentages
    insiders_of: Optional[float]   # what an insider's balance is a share of; None = the company's count
    known: bool   # False = a split seems to be under way that nothing confirms: do not keep the build


def _near(value: float, other: float) -> bool:
    return abs(value / other - 1.0) <= 0.05


def _closes_of(history: Iterable[Dict[str, Any]]) -> Callable[[str], Optional[float]]:
    """`close_lookup` over FMP's daily price rows."""
    return close_lookup(
        (r.get("date"), _safe_float(r, "close", _safe_float(r, "price", 0.0))) for r in history)


def _agreed(values: Iterable[Optional[float]]) -> Optional[float]:
    """The middle one of three or more positive values when most of them are near it."""
    ordered = sorted(v for v in values if v is not None)
    if len(ordered) < 3:
        return None
    middle = ordered[len(ordered) // 2]
    return middle if 2 * sum(_near(v, middle) for v in ordered) > len(ordered) else None


def _filed_count(rows: Iterable[Dict[str, Any]], summary: Dict[str, Any]) -> Optional[float]:
    """The company's shares on the 13F day as FMP counts them: by the filers' total, or by most of
    the listed holders."""
    return (ownership_count(summary.get("numberOf13Fshares"), summary.get("ownershipPercent"))
            or _agreed(map(_counted_by_fmp, rows)))


def _institutions_of_today(
    holders: Optional[List[Dict[str, Any]]], summary: Dict[str, Any],
    company: Optional[float], split_factor: Optional[float],
) -> Tuple[List[Dict[str, Any]], bool]:
    """The 13F rows with each percentage as a share of today's company (a copy where one
    changes), and whether FMP's percentage for their total counts too few shares as well.

    FMP divides a quarter's holdings by a share count of its own. For 11 of 84 companies that was
    far below the company's count of today (`free_float.ownership_scale`): NuScale's institutions
    read 152%, its largest holder 17.1% instead of 6.8%. All rows of a company stand on one count,
    so a percentage that contradicts shares valued like everybody else's gets the count the others
    agree on: Morgan Stanley read 14.42% of Sandisk on 1.8% of the shares, and as its largest
    holder in the paid report. ``split_factor``: `_ShareBasis.per_filed`."""
    rows = [h for h in holders or [] if isinstance(h, dict)]
    counted, price = _agreed(map(_counted_by_fmp, rows)), _agreed(map(_filed_price, rows))
    total = ownership_count(summary.get("numberOf13Fshares"), summary.get("ownershipPercent"))
    if counted is None and total and all(_near(c, total) for c in map(_counted_by_fmp, rows) if c):
        counted = total   # one or two rows are no majority, but these say what the total says
    scale = ownership_scale(counted, company, split_factor)
    out: List[Dict[str, Any]] = []
    for h in rows:
        pct, count, valued = _holder_pct(h), _counted_by_fmp(h), _filed_price(h)
        if (counted and price and count and valued
                and not _near(count, counted) and _near(valued, price)):
            pct *= count / counted
        if scale is not None:
            pct *= scale
        out.append(h if pct == _holder_pct(h) else {**h, "ownership": pct})
    return out, ownership_scale(total or counted, company, split_factor) is not None


def _insiders_pct_from_profile(profile: Dict[str, Any]) -> float:
    """Insider %: ``100 − freeFloat`` from shares-float, else the profile's own figure."""
    free_float = _safe_float(profile, "freeFloat", 0.0)
    if free_float > 0:
        return max(0.0, min(100.0, 100.0 - free_float))
    insiders_pct = _safe_float(profile, "insidersPercentage", 0.0)
    if 0 < insiders_pct < 1.0:
        insiders_pct *= 100.0
    return max(0.0, min(100.0, insiders_pct))


def _insiders_pct_unknown(profile: Dict[str, Any]) -> bool:
    """True when `_insiders_pct_from_profile` had nothing to READ, so its figure is a
    placeholder: no ``freeFloat`` in (0, 100] and no ``insidersPercentage`` in (0, 100] — an
    empty or failed shares-float row, or a freeFloat above 100 that clamps to "0%". A
    freeFloat of exactly 100 is a real reading (no insider stake). Same branches as
    `_insiders_pct_from_profile` (2026-12-21: the Overview's ownership card scored this 0.0 as
    the worst case "0% insiders" and printed a Public & Other that absorbed their stake)."""
    if not isinstance(profile, dict):
        return True
    free_float = _safe_float(profile, "freeFloat", 0.0)
    if free_float > 0:
        return free_float > 100.0
    insiders_pct = _safe_float(profile, "insidersPercentage", 0.0)
    if 0 < insiders_pct < 1.0:
        insiders_pct *= 100.0
    return not (0.0 < insiders_pct <= 100.0)


def _float_stamps(row: Any) -> Dict[str, Any]:
    """The shares-float row's figures for `OwnershipDetailSchema` (the ONE float source the
    chat tool states): float shares and shares outstanding only when finite and positive, the
    free-float percent only inside (0, 100] — the same reading `_insiders_pct_from_profile`
    takes of ``freeFloat`` — and the row's date only when it is a calendar date. Anything
    else is None (not reported), never 0. Never raises."""
    if not isinstance(row, dict):
        return {}

    def positive(key: str) -> Optional[float]:
        if isinstance(row.get(key), bool):
            return None
        value = _safe_float(row, key, float("nan"))
        return value if math.isfinite(value) and value > 0 else None

    free_float = positive("freeFloat")
    as_of = row.get("date")
    day = as_of.strip()[:10] if isinstance(as_of, str) else ""
    try:
        date.fromisoformat(day)
    except ValueError:
        day = ""
    return {
        "float_shares": positive("floatShares"),
        "outstanding_shares": positive("outstandingShares"),
        "free_float_percent": free_float if free_float is not None and free_float <= 100.0 else None,
        "float_as_of": day or None,
    }

# The most recent N quarters are NOT settled: 13F filings arrive over the ~45
# days after quarter-end and keep getting amended for months. A row cached
# early (few filers reported) can be wildly wrong, so we never trust the
# hedge_fund_quarters cache for these — always recompute + re-upsert them.
_REFRESH_RECENT_QUARTERS = 2

# Hedge-fund quarterly flow is now stored in MILLIONS OF SHARES (not dollars):
# 13F share changes are comparable across quarters, whereas dollar values are
# distorted by price drift. Any cached row computed before this instant holds
# the legacy dollar values and must be recomputed. Bump this when the flow
# unit/formula changes again.
_HFQ_SHARES_FLOOR = datetime(2026, 6, 1, 0, 0, 0, tzinfo=timezone.utc)

#: How far back a Holders build asks for daily prices.
_PRICE_HISTORY_DAYS = 760


# ── Service class ─────────────────────────────────────────────────

def redact_congress(resp: HoldersResponse, tier_required: str) -> HoldersResponse:
    """A COPY of ``resp`` with the Congress segment withheld and the lock pair raised.

    Never mutates: every exit of `get_holders` returns the SAME cached instance (in-memory
    tier, in-flight join, Supabase tier), so an in-place edit would blank Congress for
    the next paying caller until the row rebuilt. The substitutes are empty but
    well-formed — `SmartMoneyDataSchema(tab="Congress")` serialises `tab`, `price_data`,
    `flow_data`, `summary` and `CongressActivitiesDataSchema()` its `summary` /
    `activities`, which is exactly what the shipped iOS DTOs require non-Optional.
    Sending ``null`` for either would crash decode on build 1.0 (8).
    """
    return resp.model_copy(update={
        "congress_data": SmartMoneyDataSchema(tab="Congress"),
        "recent_activities": resp.recent_activities.model_copy(update={
            "congress_activities": CongressActivitiesDataSchema(),
        }),
        "congress_locked": True,
        "congress_tier_required": tier_required,
    })


# ── Stale-while-revalidate (`_stale_while_revalidate`) ──────────
# Opt-in for the Holders route and the overview's ownership leg only. A stored row is served
# stale for up to 72 h, never across a 13F filing epoch (`latest_filed_13f_quarter`), never
# degraded; the rebuild is the strict getter. A stale serve reports this status beside an
# otherwise complete row, so a caller that FREEZES results (the ownership snapshot's 24 h
# row) refuses to keep it, exactly as it refuses a degraded build.
STALE_ROW_STATUS = "stale_row"
_SWR = StaleWhileRevalidate(
    SwrPolicy(
        service="holders",
        kind=KIND_HOLDERS,
        is_degraded=lambda v: bool(_as_entry(v).degraded)
        or bool(getattr(_as_entry(v).result, "degraded", None)),
        earnings_bound=False,
        filing_epoch=lambda dt: latest_filed_13f_quarter(dt),
        fresh_ttl=timedelta(hours=_SUPABASE_CACHE_TTL_HOURS),
        memo_max=STALE_MEMO_MAX_LARGE,  # a payload is hundreds of KB (Tier 1 holds 256)
    ),
    lambda: _inflight,
    # A forced rebuild (`force_refresh`) leads under its own key; it rebuilds the same row,
    # so it counts as "building" too — no second full holders fan-out beside it.
    building_keys=lambda key: (key, _forced_flight_key(key)),
)


def _forced_flight_key(cache_key: str) -> str:
    """The in-flight key a forced rebuild of ``cache_key`` (``holders:<T>``) leads under."""
    return "holders-rebuild:" + cache_key.split(":", 1)[-1]


class HoldersService:
    """Builds the HoldersData payload for a given ticker."""

    def __init__(self):
        self.fmp = get_fmp_client()
        self.supabase = get_supabase()

    # ── Public API ────────────────────────────────────────────────

    async def get_holders_for_tier(
        self, ticker: str, tier: Optional[str], *, allow_stale: bool = False,
    ) -> HoldersResponse:
        """The holders payload as ONE caller on ONE plan may see it.

        `get_holders` stays ungated: it is also what the ticker-report collector and the
        ownership snapshot read, and neither carries a tier (a ``None`` tier folds to
        Free in `normalize_tier`, which would strip Congress from every 20-credit report).
        The route calls this instead, so the gate sits at one exit above every cache
        layer — the same split `whale_service` uses for its paid sections.
        """
        # Strict callers keep the exact call they always made (a stub without the
        # keyword keeps working); only the opt-in route passes it on.
        resp = await (
            self.get_holders(ticker, allow_stale=True) if allow_stale
            else self.get_holders(ticker)
        )
        if congress_holders_unlocked(tier):
            return resp
        return redact_congress(resp, required_tier_for_congress_holders(tier) or TIER_PRO)

    async def get_holders(self, ticker: str, *, allow_stale: bool = False) -> HoldersResponse:
        result, _ = await (
            self.get_holders_with_status(ticker, allow_stale=True) if allow_stale
            else self.get_holders_with_status(ticker)
        )
        return result

    async def get_holders_with_status(
        self, ticker: str, *, force_refresh: bool = False, allow_stale: bool = False,
        _revalidate: bool = False,
    ) -> Tuple[HoldersResponse, List[str]]:
        """The holders payload and the critical sources that failed building it (``[]`` for
        a complete build, including every Supabase hit — only complete builds are persisted).

        For callers that FREEZE the result beyond holders' own 5-minute tier: a non-empty
        list means "serve it, never pin it".

        ``force_refresh`` skips both cache tiers and rebuilds from the filings. It joins only
        another FORCED rebuild in flight — never a plain read, which may be resolved from the
        24h row: the very build the caller set out to replace (review F3, 2026-10-07: a forced
        call joined a Holders-tab read served from Supabase and got the 20-hour-old build
        back). Ask Cay AI's ownership tool passes it only when a probe found an insider filing
        newer than the cached build (`newer_insider_filing`). A forced build that comes back
        DEGRADED is returned to its caller but never replaces the 5-minute entry other readers
        get: a transient failure must not trade a good, older build for an empty one.

        ``allow_stale`` (the Holders route and the ownership snapshot ONLY): after a strict
        Tier-2 miss, serve the stored row if `_stale_while_revalidate.classify_row` allows it,
        with the status ``[STALE_ROW_STATUS]``, and rebuild in the background. A stale value
        never enters Tier 1. ``force_refresh`` wins over it quietly (a forced rebuild exists
        to replace the stored row, never to serve it).
        """
        ticker = _validate_ticker(ticker)
        if force_refresh:
            allow_stale = False
        cache_key = f"holders:{ticker}" + get_company_shares_service().count_key(ticker)
        flight_key = _forced_flight_key(cache_key) if force_refresh else cache_key

        # Tier 1: in-memory
        cached = None if force_refresh else _cache_get(cache_key)
        # A stale-allowed caller (and the background rebuild, `_revalidate`) looks past a
        # degraded Tier-1 build to a good stored row / a fresh build.
        if cached is not None and not (
            (allow_stale or _revalidate) and _as_entry(cached).degraded
        ):
            logger.info(f"Holders in-memory cache HIT for {ticker}")
            entry = _as_entry(cached)
            return entry.result, list(entry.degraded)

        # Stale-while-revalidate (opt-in). The strict path reads Tier 2 inside the leader;
        # this caller reads it first, so a fresh row is adopted exactly as the leader would —
        # ONCE: the stale read decodes the same download (`Tier2Probe`), and a leader this
        # caller then becomes skips its own Tier-2 read (`tier2_checked`).
        tier2_checked = False
        if allow_stale:
            rebuild = lambda: self._swr_rebuild(ticker)  # noqa: E731
            memo_row = _SWR.serve_memo(cache_key, rebuild)
            if memo_row is not None:
                return memo_row.value, [STALE_ROW_STATUS]
            if cached is not None and _SWR.recently_expired(cache_key):
                # A degraded Tier-1 build, and the stored row found unservable within the
                # minute: answer as a strict caller would, with no Supabase read.
                entry = _as_entry(cached)
                return entry.result, list(entry.degraded)
            probe = Tier2Probe()
            db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker, probe)
            if db_cached is not None:
                logger.info(f"Holders Supabase cache HIT for {ticker}")
                _cache_set(cache_key, _HoldersEntry(db_cached, ()))
                return db_cached, []
            tier2_checked = probe.seen
            stale = await _SWR.serve(
                cache_key,
                lambda: asyncio.to_thread(self._read_cache_row, ticker, probe),
                rebuild,
            )
            if stale is not None:
                return stale.value, [STALE_ROW_STATUS]
            if cached is not None:  # the degraded Tier-1 build, as a strict caller gets
                entry = _as_entry(cached)
                return entry.result, list(entry.degraded)

        # In-flight dedup
        if flight_key in _inflight:
            logger.info("Holders in-flight JOIN for %s%s", ticker,
                        " (forced rebuild)" if force_refresh else "")
            # SHIELDED. Awaiting the shared future directly means a joiner that gives up
            # (client disconnect, request timeout) CANCELS THE FUTURE ITSELF — and the leader's
            # `set_result` then raises InvalidStateError, 500ing a request whose data loaded
            # perfectly, while every other joiner gets a CancelledError. Verified: an
            # unshielded joiner cancellation makes the leader's set_result raise; a shielded
            # one leaves it untouched. Matches profit_power_service.py.
            entry = _as_entry(await asyncio.shield(_inflight[flight_key]))
            return entry.result, list(entry.degraded)

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[flight_key] = future

        try:
            # Tier 2: Supabase persistent cache — skipped by a forced rebuild, by this
            # caller when it has just read the row (`tier2_checked`), and by the background
            # rebuild, whose caller has just found the row not fresh (`_revalidate`).
            db_cached = (
                None if (force_refresh or tier2_checked or _revalidate)
                else await asyncio.to_thread(self._check_supabase_cache, ticker)
            )
            if db_cached is not None:
                logger.info(f"Holders Supabase cache HIT for {ticker}")
                entry = _HoldersEntry(db_cached, ())
                _cache_set(cache_key, entry)
                if not future.done():
                    future.set_result(entry)
                return db_cached, []

            # Cache miss — build from FMP
            if force_refresh:
                logger.info("Holders FORCED refresh for %s — rebuilding from FMP", ticker)
            else:
                logger.info(f"Holders cache MISS for {ticker} — fetching from FMP")
            result, degraded = await self._build_holders(ticker)
            result = with_build_time(result, degraded=list(degraded))
            entry = _HoldersEntry(result, tuple(degraded))
            if force_refresh and degraded:
                logger.warning(
                    "Holders forced refresh for %s DEGRADED (%s) — returned to its caller, "
                    "the 5-minute tier keeps its previous entry", ticker, ", ".join(degraded),
                )
            else:
                _cache_set(cache_key, entry)
            if not future.done():
                future.set_result(entry)

            # Upsert to Supabase in background (non-blocking) — but ONLY when the
            # build was complete. A degraded build (an FMP call failed and
            # _unwrap substituted an empty default) still renders, yet persisting
            # it pinned the hole for a FULL 24 HOURS: a one-second blip on the
            # ownership-summary call froze "Institutions 0.0%" for the rest of
            # the day, and the report/snapshot services read the same poisoned
            # row. The 5-minute in-memory tier still absorbs the retry storm.
            if degraded:
                logger.warning(
                    f"Holders NOT persisted for {ticker} (degraded: "
                    f"{', '.join(degraded)}) — will rebuild after the 5-min "
                    f"in-memory TTL"
                )
            else:
                # Keep a strong reference until the write completes: a bare
                # ensure_future task is only weakly held by the event loop and
                # can be garbage-collected mid-flight.
                task = asyncio.ensure_future(
                    asyncio.to_thread(self._upsert_supabase_cache_safe, ticker, result)
                )
                _background_tasks.add(task)
                task.add_done_callback(_background_tasks.discard)

            return result, list(degraded)
        except Exception as e:
            fail_shared_future(future, e)
            raise
        finally:
            _inflight.pop(flight_key, None)
            # CancelledError is a BaseException (3.8+), so the `except Exception`
            # above never fires when the originating client disconnects mid-build.
            # Popping the key stops NEW joiners, but every request that already
            # awaited this future would hang forever. Resolve it here so joined
            # waiters fail fast and retry instead of blocking a worker until the
            # client times out. (Same class of bug as the CancelledError hang
            # documented for the report pipeline.)
            if not future.done():
                future.set_exception(
                    RuntimeError(
                        f"Holders build for {ticker} was cancelled before completion"
                    )
                )
                # Mark retrieved so a future with no joiner doesn't emit
                # "Future exception was never retrieved" on GC.
                future.exception()

    async def _swr_rebuild(self, ticker: str) -> _HoldersEntry:
        """The background rebuild: the STRICT getter, as an entry so the SWR helper can tell
        a degraded build (kept out of the 24 h row by the leader) from a complete one.
        ``_revalidate`` looks past a degraded Tier-1 build, which would otherwise answer
        the rebuild instantly and spend its cooldown with nothing fetched."""
        result, degraded = await self.get_holders_with_status(ticker, _revalidate=True)
        return _HoldersEntry(result, tuple(degraded))

    # ── Supabase cache helpers ────────────────────────────────────

    def _check_supabase_cache(
        self, ticker: str, probe: Optional[Tier2Probe] = None,
    ) -> Optional[HoldersResponse]:
        try:
            row = (
                self.supabase.table("holders_cache")
                .select("response_json, cached_at")
                .eq("ticker", ticker)
                .limit(1)
                .execute()
            )
            note_probe(probe, row.data)  # the stale read reuses this download
            if not row.data:
                return None

            entry = row.data[0]
            cached_at_str = entry.get("cached_at", "")
            cached_at = None
            if cached_at_str:
                cached_at = datetime.fromisoformat(
                    cached_at_str.replace("Z", "+00:00")
                )
                age = datetime.now(timezone.utc) - cached_at
                if age > timedelta(hours=_SUPABASE_CACHE_TTL_HOURS):
                    logger.info(
                        f"Holders Supabase cache STALE for {ticker} "
                        f"(age={age.total_seconds()/3600:.1f}h)"
                    )
                    return None

            return self._decode_cache_entry(ticker, entry, cached_at)
        except Exception as e:
            logger.warning(f"Holders Supabase cache check failed for {ticker}: {e}")
            return None

    def _decode_cache_entry(
        self, ticker: str, entry: Dict[str, Any], cached_at: Optional[datetime],
    ) -> Optional[HoldersResponse]:
        """The CONTENT gates of a stored row (no freshness check), shared by the strict
        `_check_supabase_cache` and the stale-while-revalidate read. May raise: both callers
        wrap it. ``as_of`` is the row's ``cached_at``; ``degraded`` is ``[]`` (only complete
        builds are persisted)."""
        response_json = entry.get("response_json")
        if response_json:
            response_json = dict(response_json)
            version = response_json.pop(_VERSION_KEY, None)
            if version != _HOLDERS_PAYLOAD_VERSION:
                logger.info(
                    "Holders Supabase cache STALE for %s (payload_version=%s, want %s)",
                    ticker, version, _HOLDERS_PAYLOAD_VERSION,
                )
                return None
            response_json["as_of"] = iso_utc(cached_at) if cached_at is not None else None
            response_json["degraded"] = []
            return HoldersResponse(**response_json)
        return None

    def _read_cache_row(
        self, ticker: str, probe: Optional[Tier2Probe] = None,
    ) -> Optional[CachedRow]:
        """The stale-while-revalidate read: the strict query and content gates, no freshness
        gate (a row with no ``cached_at`` is never served stale). Synchronous — call via
        asyncio.to_thread()."""
        return read_cache_row_sync(
            self.supabase, service="holders", table="holders_cache",
            columns="response_json, cached_at", ticker=ticker,
            decode=lambda entry, cached_at: self._decode_cache_entry(ticker, entry, cached_at),
            probe=probe,
        )

    def _upsert_supabase_cache_safe(self, ticker: str, result: HoldersResponse):
        try:
            # `ownership_detail` is excluded from `model_dump()` (it never goes on the wire),
            # so it is written explicitly; `_check_supabase_cache` reads it back through
            # `HoldersResponse(**response_json)` like every other key.
            detail = result.ownership_detail
            self.supabase.table("holders_cache").upsert(
                {
                    "ticker": ticker,
                    "response_json": {
                        **result.model_dump(),
                        "ownership_detail": detail.model_dump() if detail is not None else None,
                        _VERSION_KEY: _HOLDERS_PAYLOAD_VERSION,
                    },
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="ticker",
            ).execute()
            logger.info(f"Holders Supabase cache UPSERTED for {ticker}")
        except Exception as e:
            logger.warning(f"Holders Supabase upsert failed for {ticker}: {e}")

    # ── Build holders data from FMP ───────────────────────────────

    async def _quote(self, ticker: str) -> Tuple[Dict[str, Any], bool]:
        """(the quote, whether its share count is final), or an error when it could not be read.
        `get_quote` answers {} for that as for a symbol without a price, and a tab without a price,
        or without the company's own share count, was kept for a day.

        FMP counts some foreign companies' shares wrong (2027-01-01), and every percentage here
        divides by that count. The quote itself knows better only once the filing was read, and the
        stock page can still be waiting for that while this tab is built."""
        source = price_source(self)
        quote = await source.get_quote(ticker) or await source.get_quote_strict(ticker)
        if not may_be_ads(quote):
            return quote, True
        rows = await get_company_shares_service().company_rows(ticker, profile=quote)
        return rows.profile, rows.settled

    async def _build_holders(
        self, ticker: str
    ) -> Tuple[HoldersResponse, List[str]]:
        """Fetch all FMP data in parallel and assemble the response.

        Returns ``(response, degraded_sources)``. ``degraded_sources`` names the
        CRITICAL upstream calls that failed and were substituted with an empty
        default; ``get_holders`` uses it to decide whether the result is fit to
        pin in the 24h Supabase cache. Returned rather than stashed on ``self``
        because the service is a process-wide singleton serving concurrent
        requests.
        """

        # Phase 1: Core data (all in parallel)
        now = datetime.now(timezone.utc)
        # ~2 years for hedge fund chart
        from_date = (now - timedelta(days=_PRICE_HISTORY_DAYS)).strftime("%Y-%m-%d")
        # 365-day window for the insider chart/table/list — page the insider
        # fetch back to here so an active ticker's "last 12 months" isn't
        # truncated by a single 200-row page. Business cutoff lives here, not
        # in fmp.py.
        insider_since = (now - timedelta(days=365)).strftime("%Y-%m-%d")

        # Determine data quarter for aggregate institutional fetch — the newest
        # quarter whose 13F deadline has PASSED (see latest_filed_13f_quarter).
        data_year, data_quarter = latest_filed_13f_quarter(now)

        (
            shares_float,
            quote_data,
            institutional_holders,
            inst_ownership_summary,
            inst_quarter_aggregate,
            insider_trading,
            insider_roster,
            historical_prices,
            senate_latest,
            house_latest,
            senate_disclosure,
            house_disclosure,
            stock_splits,
        ) = await asyncio.gather(
            read_float_row(self.fmp, ticker),
            self._quote(ticker),
            self.fmp.get_institutional_holder(ticker, limit=20),
            self.fmp.get_institutional_ownership_summary(ticker),
            self.fmp.get_institutional_ownership_for_quarter(ticker, data_year, data_quarter),
            # FAIL-CLOSED window fetch: a failure raises (typed) instead of reading as
            # "no insider traded", a lost later page raises FMPPartialPageException, the
            # walk stops on filingDate (the feed's order) and drops page-shift repeats.
            self.fmp.get_insider_trades_since(
                insider_since, symbol=ticker,
                page_size=_INSIDER_PAGE_SIZE, max_pages=_INSIDER_MAX_PAGES,
            ),
            self.fmp.get_insider_roster(ticker),
            self.fmp.get_historical_prices(ticker, from_date=from_date),
            self.fmp.get_senate_latest(limit=1000),
            self.fmp.get_house_latest(limit=1000),
            self.fmp.get_senate_disclosure(ticker),
            self.fmp.get_house_disclosure(ticker),
            # Needed to RESTATE the 13F share deltas below onto a post-split basis.
            # `_compute_quarter_flow` (the chart) already does this; Recent Activities
            # did not, so across a split it reported the mechanical share multiplication
            # as a real trade — e.g. KLAC's 10:1 on 2026-06-12 made BlackRock's row read
            # "+$34.3B / +901.9%" when the true move was +236,583 shares (~+$71M).
            # Derived, not fetched: `/splits` is outside the FMP licence and answers 402,
            # so this argument was silently `[]` and the KLAC row above was LIVE.
            # `corporate_actions_source` returns FMP's own row shape, so
            # `_quarter_split_ratios` below is unchanged.
            # Bounded to the last four COMPLETED quarters: the 13F data quarter resolved
            # below is at most two back (filings lag by up to 45 days), and ending on a
            # finished quarter keeps the window CLOSED so it earns the long cache TTL
            # instead of the short one a window touching today would get.
            corporate_actions_source(self).get_split_rows(
                ticker, *(window_for_quarters(recent_quarters(4)) or (None, None))
            ),
            return_exceptions=True,
        )

        # Handle failures gracefully. Track WHICH sources degraded: the caller
        # uses this to decide whether the result is fit to pin in the 24h
        # Supabase cache (see get_holders).
        degraded: List[str] = []

        def _unwrap(val, name, default, critical: bool = False):
            if isinstance(val, Exception):
                logger.warning(
                    f"{name} fetch failed for {ticker}: {type(val).__name__}: {val}"
                )
                if critical:
                    degraded.append(name)
                return default
            return val

        shares_float = _unwrap(shares_float, "Shares float", {}, critical=True)
        if getattr(shares_float, "fetch_failed", False):
            # `FMPClient.get_shares_float` folds a 429 / 5xx into an EMPTY row flagged
            # `fetch_failed` (it never raises, so the `_unwrap` branch above could not see
            # it). That empty row reads "insiders own 0%" — fit to serve as unknown
            # (`insiders_unknown`), never to pin for 24 h (2026-12-21 deep check).
            logger.warning(
                "Shares float fetch failed for %s (transient: %s) — insider %% unknown, "
                "build not persisted", ticker, getattr(shares_float, "reason", ""),
            )
            if "Shares float" not in degraded:
                degraded.append("Shares float")
        quote_data, count_is_final = _unwrap(quote_data, "Quote", ({}, True), critical=True)
        if not count_is_final:
            degraded.append("Share count")
        institutional_holders = _unwrap(
            institutional_holders, "Institutional holders", [], critical=True
        )
        inst_ownership_summary = _unwrap(
            inst_ownership_summary, "Inst ownership summary", {}, critical=True
        )
        inst_quarter_aggregate = _unwrap(inst_quarter_aggregate, "Inst quarter aggregate", None)
        # Where a US share has changed what it stands for, FMP's percentages are of no number there ever was.
        institutional_holders, inst_ownership_summary = (
            filed_percentages(ticker, rows) for rows in (institutional_holders, inst_ownership_summary))
        insider_trading = _settle_insider_window(ticker, insider_trading, degraded)
        insider_roster = _unwrap(insider_roster, "Insider roster", [])
        # `critical=True`: without it a build that got NO price data at all was pinned in
        # the 24h holders_cache. Every dollar figure on the tab is derived from these
        # closes, so an FMP blip on this one call persisted a price-free Holders tab for
        # a day. Its five neighbours were already marked critical; this one was missed.
        historical_prices = _unwrap(
            historical_prices, "Historical prices", [], critical=True
        )
        stock_splits = _unwrap(stock_splits, "Stock splits", None)
        # critical=True on all four: these now raise FMPPartialPageException when
        # the paginated feed loses a page, and a truncated congressional set must
        # NOT be pinned into the 24h Supabase cache — that would freeze a
        # missing-rows view of a member's trades for a day. Degraded means the
        # build is still served best-effort, just never persisted, so the 5-min
        # rebuild picks up the complete feed.
        senate_latest = _unwrap(senate_latest, "Senate latest", [], critical=True)
        house_latest = _unwrap(house_latest, "House latest", [], critical=True)
        senate_disclosure = _unwrap(
            senate_disclosure, "Senate disclosure", [], critical=True
        )
        house_disclosure = _unwrap(
            house_disclosure, "House disclosure", [], critical=True
        )

        current_price = _safe_float(quote_data, "price", 0.0)
        session = session_trading_date(now)
        historical_prices, one_kind_of_share = history_in_todays_shares(
            _history_rows(historical_prices), quote_data, session)
        # One float reading and one rule for every screen (`free_float`): a row that cannot be
        # right says nothing about the insiders either (BRK-B read "insiders 99.9%").
        shares_float = newest_float_row(ticker, shares_float)
        company_shares = company_count(quote_data)
        company_profile = shares_float
        float_refused = float_row_problem(shares_float, {}, company_shares)
        if float_refused:
            logger.warning(
                "[holders-float] %s: float row not used (%s): %r free of %r, the company has %r",
                ticker, float_refused, shares_float.get("floatShares"),
                shares_float.get("outstandingShares"), company_shares,
            )
            company_profile = {**shares_float, "freeFloat": None}

        # Extract monthly price data from historical prices
        monthly_prices = self._extract_monthly_prices(historical_prices)
        daily_prices = self._extract_daily_prices(historical_prices)

        # Merge congressional trades: symbol-filtered disclosure + latest, deduplicated
        senate_from_latest = [s for s in senate_latest if s.get("symbol", "").upper() == ticker]
        house_from_latest = [h for h in house_latest if h.get("symbol", "").upper() == ticker]
        senate_for_ticker = self._dedup_congress_trades(senate_disclosure, senate_from_latest)
        house_for_ticker = self._dedup_congress_trades(house_disclosure, house_from_latest)

        # Insider rows: this issuer only, its stock only, each amended trade once — ONE pass
        # here so the chart, the summary card and the list (and the report, which copies
        # the chart and list) describe the same rows. See `_insider_common.prepare_insider_rows`.
        issuer_cik = await self._issuer_cik(
            ticker, inst_ownership_summary, inst_quarter_aggregate, degraded
        )
        raw_insider_rows = insider_trading
        insider_trading, foreign = prepare_insider_rows(insider_trading, issuer_cik)
        # The list is "Last 12 Months" too, like the chart and the summary card: a 1000-row
        # page reaches back years, and the old 100-row pager's ~99-row overshoot became up to
        # thousands of out-of-window rows under that label. Supersession has already run.
        insider_cutoff = insider_window_cutoff()
        every_insider_row = insider_trading
        insider_trading = [r for r in insider_trading if insider_row_date(r) >= insider_cutoff]
        if foreign:
            logger.warning(
                "[holders-insider-foreign-cik] %s: dropped %d insider row(s) filed under other "
                "issuers' CIKs %s (issuer CIK %s) — the company's own 10%%-owner filings "
                "elsewhere, or a CIK change", ticker, sum(foreign.values()),
                sorted(foreign), issuer_cik,
            )
        if getattr(insider_roster, "fetch_failed", False):
            # Since 2026-10-08 the roster only supplies the activity list's TITLES (the Top 10
            # sheet reads `roster_from_holdings`), and each activity falls back to its own
            # row's `typeOfOwner`: a failed roster costs nothing worth refusing the 24h tier
            # for. Logged, not degraded.
            logger.warning(
                "[holders-roster] Insider roster fetch failed for %s (%s) — activity titles "
                "fall back to each row's own role; build still persisted",
                ticker, getattr(insider_roster, "reason", ""),
            )
        insider_roster = _issuer_roster(insider_roster, issuer_cik)

        # Build each section. The prior settled quarter's summary is fetched ONLY when
        # the current aggregate fails the plausibility gate (zero steady-state cost) —
        # it is the third rung of `_resolve_institutional_pct`'s fallback chain.
        prior_summary: Optional[Dict[str, Any]] = None
        # One lookup for the sheet's balances, the chart and the list, so they count the same
        # shares and value a row with no price the same way.
        # The look for a split gets the live price where today has no bar yet: before the first bell
        # FMP's whole history can count the new shares already, and then no step shows.
        filed_on = effective_window_for_quarter(data_year, data_quarter)[1]
        counted = _filed_count(
            [h for h in institutional_holders or [] if isinstance(h, dict)], inst_ownership_summary or {})
        is_adr = None if "Quote" in degraded else quote_data.get("isAdr") is True
        bars = with_live_bar(historical_prices, current_price, session)
        close_on, splits, every_split_read, ads_ratio = await self._insider_basis(
            ticker, insider_trading, daily_prices, stock_splits, is_adr, bars, filed_on,
            company_shares / counted if company_shares and counted else None, every_insider_row)
        # A line filed with the worth of all its shares gets the price of one (Mizuho, 2027-01-01).
        closes = close_lookup((dp.date, dp.price) for dp in daily_prices)
        every_insider_row = prices_per_share(every_insider_row, closes, ticker, ads_ratio)
        insider_trading = [r for r in every_insider_row if insider_row_date(r) >= insider_cutoff]
        # Each insider's balance after their latest transactions, for Ask Cay AI — from EVERY
        # prepared row, before the 12-month trim: the fetch returns whole pages, so a
        # light filer's older rows are here too, and a person's newest rows are always in
        # whatever span arrived (the feed is newest first). Pure CPU over up to five pages
        # of rows, so off the event loop. Stamped with when the filings were read (`now`, the
        # start of this build) and what the newest of them was, for the chat's freshness probe.
        ownership_detail = await asyncio.to_thread(
            self._ownership_detail,
            ticker, every_insider_row, degraded, data_year, data_quarter, issuer_cik=issuer_cik,
            built_at=now.isoformat(timespec="seconds"), raw_rows=raw_insider_rows,
            float_row=shares_float, company_shares=company_shares, close_on=closes,
        )
        # Answered from that same look.
        split_possible = quote_data.get("isAdr") is not True and (not bars or (
            every_split_read and await corporate_actions_source(self).get_running_split_rows(
                ticker, bars, all_named=True) is None))
        # A split of the ADS says nothing about the ordinary shares a Form 4 counts, so no insider of an
        # ADR is restated. Only the count their shares are a part of has split.
        insider_splits = [] if is_adr else splits
        figures = (institutional_holders, inst_ownership_summary or {}, historical_prices, filed_on,
                   current_price, company_shares)
        basis = self._share_basis(*figures, insider_splits, one_kind_of_share)
        of_insiders = self._share_basis(*figures, splits, one_kind_of_share) if is_adr else basis
        if not (every_split_read and basis.known and of_insiders.known):
            # The bars may add two share counts: fit to serve, not to pin for 24 hours.
            degraded.append(INSIDER_SPLITS_UNREAD)
        ads_splits: Optional[List[Dict[str, Any]]] = splits if is_adr else []
        if is_adr and not (every_split_read and historical_prices) and not (
                one_kind_of_share and self._nothing_split(
                    institutional_holders, historical_prices, filed_on, counted, company_shares, splits)):
            # Nobody could look for a split of the ADS, and the figures do not rule one out. A price
            # filed before one tells no ratio, here or in the report.
            ads_ratio, ads_splits = None, None
        # In the shares the filings count: an ADR's own count is, like its price, per US share.
        percent_base = (ads_ratio or 0.0) * (of_insiders.insiders_of or insider_percent_base(
            _safe_float(company_profile, "outstandingShares", 0.0), company_shares))
        _, count_short = _institutions_of_today(
            institutional_holders, inst_ownership_summary or {}, company_shares, basis.per_filed)
        if not count_short and not _institutional_pct_plausible(
            _safe_float(inst_ownership_summary or {}, "ownershipPercent", float("nan")),
            _insiders_pct_from_profile(company_profile),
        ):
            prior_year, prior_quarter = (data_year, data_quarter - 1) if data_quarter > 1 else (data_year - 1, 4)
            try:
                prior_summary = filed_percentages(ticker, await self.fmp.get_institutional_ownership_for_quarter(
                    ticker, prior_year, prior_quarter, strict=True
                ))
            except Exception as e:
                # A transient failure on the rescue rung leaves the figure at a lower
                # bound (top-holder sum) or unknown. That is honest to SERVE but not to
                # PIN for 24h — a 5-minute rebuild may recover the real number.
                logger.warning("[holders-inst-fallback] %s: prior-quarter summary %dQ%d failed: %s: %s "
                               "— build not persisted", ticker, prior_year, prior_quarter, type(e).__name__, e)
                degraded.append("Inst prior-quarter summary")
                prior_summary = None
        # Top 10 Insiders: ONE roster with chat and the report — each person's direct holding
        # after their latest Form 4, or every class of somebody who holds two
        # (`roster_from_holdings`), never the first raw roster row
        # (an RSU line read 984,380 for CRWV's Venturo beside chat's 302,526). No holdings (the
        # issuer CIK unknown, the rows unattributable, the fetch failed) → an EMPTY sheet: the
        # raw roster is not a fallback, it is the bug. Without the people who have left, whom the
        # report's Key Management leaves out too: a former CEO's last balance stayed on the sheet
        # for years. Every row of the feed counts here, an option grant shows somebody is still
        # there; pure CPU over all of them, so off the event loop.
        top_insiders = await asyncio.to_thread(
            without_former_insiders, self._top_insider_roster(ticker, ownership_detail),
            raw_insider_rows, issuer_cik, symbol=ticker,
        )
        whole_company = percent_base if company_shares and percent_base else None
        all_counted: Optional[bool] = None
        if whole_company and any(row.get("classes") for row in top_insiders):
            # Two small SEC pages, for the few companies where somebody listed holds two classes.
            cover, settled = await get_company_shares_service().newest_cover(ticker, issuer_cik)
            if settled:
                all_counted = every_class_counted(cover, whole_company, insider_splits)
            else:
                degraded.append("Share classes")        # one class for now, and not for 24 hours
        top_insiders = in_todays_shares(
            top_insiders, insider_splits, whole_company if all_counted else None)
        if ads_ratio is None:
            # Nobody knows what one of these shares is worth, nor how many there are. The app says so
            # for an empty list; a 0 it prints as "$0.0M".
            top_insiders = []
        ownership_detail = ownership_detail.model_copy(
            update={"share_splits": insider_splits, "percent_base_day": filed_on, "filed_count": counted,
                    "split_possible": split_possible,
                    "percent_base": whole_company, "every_class_counted": all_counted,
                    "is_adr": is_adr, "ads_ratio": ads_ratio, "ads_splits": ads_splits})
        breakdown = self._build_shareholder_breakdown(
            company_profile, institutional_holders, top_insiders, current_price / (ads_ratio or 1.0),
            inst_ownership_summary, prior_summary=prior_summary, ticker=ticker,
            company_shares=company_shares, split_factor=basis.per_filed, insider_base=percent_base,
        )
        # Split ratio for the 13F data quarter. A split multiplies the share count
        # mechanically, so `changeInSharesNumber` / `numberOf13FsharesChange` report the
        # multiplication as if institutions had bought. `_quarter_split_ratios` is the
        # same helper the quarterly chart uses — this is the missing half.
        # `None` = the derivation could not be performed (see `get_split_rows`): no ratio,
        # so no restatement — the backstop below MUST be armed regardless of what the
        # separate `has_unclassified_adjustment` re-derive says.
        split_lookup_failed = stock_splits is None
        inst_split_ratio = self._quarter_split_ratios(
            stock_splits or [], [(data_year, data_quarter)]
        ).get((data_year, data_quarter), 1.0)
        # Did anything happen IN THE DATA QUARTER that the classifier declined to name?
        # Only then does the per-holder magnitude backstop apply — see the comment at its
        # site.
        #
        # ⚠️ The fetch window (four quarters) is NOT the question. `inst_split_ratio` just
        # above is narrowed to the single data quarter, and the gate has to cover the same
        # span or it fires on rows that have nothing to do with any corporate action. At
        # 375 days vs 91, T's WBD spin-off of 2025-07-01 kept the gate True through a full
        # year of later quarters — arming the magnitude backstop that deletes 10.1% of
        # real holder rows, which is precisely what the gate was introduced to stop.
        # The wide fetch stays: it shares the cache with `get_split_rows` above.
        eff_from, eff_to = effective_window_for_quarter(data_year, data_quarter)
        try:
            inst_unclassified = await corporate_actions_source(
                self
            ).has_unclassified_adjustment(
                ticker,
                *(window_for_quarters(recent_quarters(4)) or (None, None)),
                effective_from=eff_from,
                effective_to=eff_to,
            )
        except Exception as e:
            # FAIL CLOSED. This used to be `False` ("not suppressing"), which encodes
            # "we could not check" as "we checked and there is nothing" — house rule #1
            # at the boolean level. And it is worse than it looks: the split RATIO comes
            # from the same derivation, so the failure that blinds this probe also leaves
            # `inst_split_ratio` at 1.0 with no restatement at all. That is exactly the
            # state that renders BlackRock's KLAC row as +$34,275.0M / +901.88%, so it is
            # the moment the backstop matters most, not least.
            #
            # The cost is bounded and recoverable: for one ticker, on a transient error,
            # some large rows are withheld. `_whale_common` states the trade-off already —
            # "a missing bar is recoverable; a fabricated multi-million dollar BOUGHT that
            # feeds an alert is not."
            logger.warning(
                "holders: unclassified-adjustment probe failed for %s (%s: %s) — arming "
                "the magnitude backstop (fail-closed)", ticker, type(e).__name__, e,
            )
            inst_unclassified = True
        if split_lookup_failed:
            inst_unclassified = True

        # Read once: the read below can take seconds, and a build that crosses midnight would
        # store a card and a chart that count different days.
        congress_days = congress_window()
        recent = self._build_recent_activities(
            institutional_holders, insider_trading, insider_roster, current_price,
            inst_quarter_aggregate=inst_quarter_aggregate,
            daily_prices=daily_prices,
            senate_trades=senate_for_ticker,
            house_trades=house_for_ticker,
            # 🔴 THESE TWO WERE MISSING. `inst_split_ratio` was computed above and then
            # DISCARDED — `_build_recent_activities` defaults `split_ratio` to 1.0, so the
            # restatement never reached the renderer and KLAC's 10:1 still rendered
            # BlackRock as +$34,275.0M / +901.88% against a true +$71M. The unit test that
            # covers this calls `_build_institutional_activities` directly with a ratio, so
            # it passed while the production path had none.
            split_ratio=inst_split_ratio,
            unclassified_action=inst_unclassified,
            symbol=ticker,
            close_on=close_on,
            insider_splits=insider_splits,
            congress_days=congress_days,
        )

        # Build live smart money data
        insider_sm = self._build_insider_smart_money(
            insider_trading, monthly_prices, daily_prices, symbol=ticker, close_on=close_on,
            splits=insider_splits,
        )
        hedge_sm = await self._build_hedge_fund_smart_money(ticker, daily_prices, degraded)
        congress_sm = self._build_congress_smart_money(
            senate_for_ticker, house_for_ticker, monthly_prices, daily_prices,
            congress_days=congress_days,
        )

        if degraded:
            logger.warning(
                f"Holders build DEGRADED for {ticker} — sources unavailable: "
                f"{', '.join(degraded)}. Serving best-effort; will NOT persist to "
                f"holders_cache."
            )

        if "Insider trading" in degraded:
            # Say so on the wire: an empty insider list / zero bars from a FAILED fetch must
            # not read as "no insider transactions" (served 5 min, never persisted).
            insider_sm = insider_sm.model_copy(update={"unavailable": True})
            recent = recent.model_copy(update={
                "insider_activities": recent.insider_activities.model_copy(
                    update={"unavailable": True}
                ),
            })

        return HoldersResponse(
            symbol=ticker,
            shareholder_breakdown=breakdown,
            insider_data=insider_sm,
            hedge_funds_data=hedge_sm,
            congress_data=congress_sm,
            recent_activities=recent,
            ownership_detail=ownership_detail,
        ), degraded

    @staticmethod
    def _ownership_detail(
        ticker: str,
        rows: List[Dict[str, Any]],
        degraded: List[str],
        data_year: int,
        data_quarter: int,
        *,
        issuer_cik: Optional[str] = None,
        built_at: Optional[str] = None,
        raw_rows: Optional[List[Dict[str, Any]]] = None,
        float_row: Any = None,
        company_shares: Optional[float] = None,
        close_on: Optional[Callable[[str], Optional[float]]] = None,
    ) -> OwnershipDetailSchema:
        """Ownership detail (`HoldersResponse.ownership_detail`, never on the wire itself): Ask
        Cay AI's ownership figures AND, through `_top_insider_roster`, the Top 10 Insiders sheet
        (and the report's Key Management) — so withheld holdings EMPTY that sheet too.

        Insider holdings are WITHHELD (None — the chat tool says "unavailable", the Top 10
        Insiders sheet is empty) when the rows
        cannot be trusted to be this issuer's: the CIK lookup failed (BRK-B's feed would read
        Berkshire's stakes in other companies as its insiders' holdings) — or no CIK was found
        at all and the rows name more than one issuer — or the fetch failed with nothing to
        show. A fetch that lost a later page still has every listed person's
        newest rows (the feed is newest first) — served, marked incomplete.

        Every outcome is stamped with `built_at` (when the filings were read) and the feed
        marker of `raw_rows` (`_insider_feed_marker`), which the chat's freshness probe
        compares against (`newer_insider_filing`), and with the float figures of `float_row`
        (the build's shares-float row, `_float_stamps`) and the ``company_shares`` they are
        checked against. `close_on` is `insider_holdings_from_rows`'s.

        Never raises: a defect here must not cost the Holders tab its build.
        """
        try:
            newest_filed, newest_ids = _insider_feed_marker(
                raw_rows if raw_rows is not None else rows, ticker=ticker,
            )
        except Exception:  # noqa: BLE001 — a missing marker only costs a re-read
            logger.exception("[holders-insider-holdings] %s: feed marker failed", ticker)
            newest_filed, newest_ids = None, []
        stamps = dict(
            institutions_quarter=f"Q{data_quarter} {data_year}", built_at=built_at,
            newest_filed=newest_filed, newest_filed_ids=newest_ids,
            company_shares=company_shares, **_float_stamps(float_row),
        )
        if "Issuer CIK" in degraded:
            logger.warning(
                "[holders-insider-holdings] %s: issuer CIK unknown (lookup failed) — insider "
                "holdings withheld: other issuers' rows cannot be told apart", ticker,
            )
            return OwnershipDetailSchema(insider_holdings=None, **stamps)
        if issuer_cik is None:
            issuers = {
                cik for cik in (_normalize_cik(r.get("companyCik")) for r in rows if isinstance(r, dict))
                if cik
            }
            if len(issuers) > 1:
                logger.warning(
                    "[holders-insider-holdings] %s: no issuer CIK and the rows name %d issuers "
                    "(%s) — insider holdings withheld", ticker, len(issuers), sorted(issuers)[:5],
                )
                return OwnershipDetailSchema(insider_holdings=None, **stamps)
        fetch_failed = "Insider trading" in degraded
        if fetch_failed and not rows:
            logger.warning(
                "[holders-insider-holdings] %s: insider fetch failed with no rows — holdings "
                "unavailable (not 'no holdings')", ticker,
            )
            return OwnershipDetailSchema(insider_holdings=None, **stamps)
        try:
            built = insider_holdings_from_rows(rows, close_on=close_on, symbol=ticker)
            skipped = built.pop("rows_skipped", 0)
            if skipped:
                logger.info(
                    "[holders-insider-holdings] %s: %d of %d insider row(s) carried nothing to read "
                    "(empty records, no reporter or no date) — skipped", ticker, skipped, len(rows),
                )
            holdings = InsiderHoldingsSchema(complete=not fetch_failed, **built)
        except Exception:  # noqa: BLE001 — a defect here must never fail the Holders build
            # Final review 2026-10-09: no longer chat-only — the Top 10 Insiders sheet ranks from
            # these holdings, so a failed derivation empties it (the old line said "the Holders
            # tab itself is unaffected", which stopped being true).
            logger.exception(
                "[holders-insider-holdings] %s: holdings derivation FAILED — withheld from "
                "chat AND the Top 10 Insiders sheet is empty (the rest of the tab is built)",
                ticker,
            )
            holdings = None
        return OwnershipDetailSchema(insider_holdings=holdings, **stamps)

    async def newer_insider_filing(
        self, ticker: str, detail: Optional[OwnershipDetailSchema],
    ) -> Optional[bool]:
        """Has an insider filing landed since `detail`'s build read the feed?

        ONE call: the feed's newest page (`_PROBE_ROWS` rows; the feed is newest first). True
        when it holds a row filed after the build's newest filing date, or a row filed ON that
        date that the build did not read (`_insider_row_identity`); False when it holds
        neither; None when it could not be checked (a failed or unreadable read) — the caller
        says so instead of guessing. Ask Cay AI's ownership tool calls this before trusting a
        Holders build cached hours ago: a user asks "how many shares does he own now?" right
        after a new Form 4, exactly when the 24-hour row predates it.
        """
        try:
            page = await self.fmp.get_insider_trading(_validate_ticker(ticker), limit=_PROBE_ROWS)
        except Exception as e:  # noqa: BLE001 — "could not check" is an answer
            logger.warning(
                "[holders-insider-probe] %s: probe failed: %s: %s", ticker, type(e).__name__, e,
            )
            return None
        if getattr(page, "fetch_failed", False) or not isinstance(page, list):
            logger.warning(
                "[holders-insider-probe] %s: probe unreadable (%s) — freshness unknown",
                ticker, getattr(page, "reason", None) or type(page).__name__,
            )
            return None
        newest = getattr(detail, "newest_filed", None) if detail is not None else None
        known = set(getattr(detail, "newest_filed_ids", None) or [])
        latest = _latest_filing_day()
        if newest is not None and _filed_day10({"filingDate": newest}, latest) != newest:
            # A marker no real filing can carry (stored before the F6 bound): nothing to compare
            # against, so 'newer' — one rebuild, whose marker is bounded — never a day of 'no'.
            logger.warning(
                "[holders-insider-probe] %s: the build's marker %r is not a possible filing "
                "date — treated as unknown", ticker, newest,
            )
            newest = None
        newer, impossible = False, 0
        for row in page:
            if not isinstance(row, dict):
                continue
            filed = _filed_day10(row, latest)
            if not filed:
                impossible += _impossible_filing_date(row, latest)
                continue
            if newest is None or filed > newest:
                newer = True
            elif filed == newest and known and _insider_row_identity(row) not in known:
                newer = True
        if impossible:
            logger.warning(
                "[holders-insider-probe] %s: %d probed row(s) carry an impossible filing date "
                "(not a calendar day, or after %s) — ignored", ticker, impossible, latest,
            )
        return newer

    async def _issuer_cik(
        self,
        ticker: str,
        inst_summary: Any,
        inst_quarter_aggregate: Any,
        degraded: List[str],
    ) -> Optional[str]:
        """The issuer's SEC CIK, used to drop other issuers' rows from the insider feed.

        Read from the institutional positions summary already fetched for this build (it
        carries the issuer's `cik`), so the common path costs no call. Only when neither
        summary has one is the profile fetched. A profile call that RAISES marks the build
        degraded: without the CIK filter a BRK-B-style feed would be pinned for 24h with
        another company's purchases counted as insider buys. A profile with no CIK is not a
        failure — the rows are then kept unfiltered.
        """
        for source in (inst_summary, inst_quarter_aggregate):
            if not isinstance(source, dict) or source.get("cik") in (None, ""):
                continue
            cik = _normalize_cik(source.get("cik"))
            if cik:
                return cik
            # A present but unusable value ("0000000000", "N/A") must not silently switch
            # the filter off: fall through to the profile.
            logger.warning(
                "Issuer CIK %r from the positions summary for %s is not a CIK — asking the "
                "profile", source.get("cik"), ticker,
            )
        try:
            profile = await self.fmp.get_company_profile(ticker)
        except Exception as e:
            logger.warning(
                "Issuer CIK lookup failed for %s: %s: %s — insider rows unfiltered, build "
                "not persisted", ticker, type(e).__name__, e,
            )
            degraded.append("Issuer CIK")
            return None
        return _normalize_cik(profile.get("cik")) if isinstance(profile, dict) else None

    # ── Shareholder Breakdown ─────────────────────────────────────

    @staticmethod
    def _top_insider_roster(
        ticker: str, detail: Optional[OwnershipDetailSchema],
    ) -> List[Dict[str, Any]]:
        """The Top 10 Insiders roster: `roster_from_holdings` over this build's own
        `ownership_detail.insider_holdings` — the balances, as filed, that Ask Cay AI and the
        report's Key Management read too, each with the build's `share_splits`
        (`in_todays_shares`). Withheld holdings give an EMPTY roster (WARNING), never the raw
        first-row roster. The sheet ranks people who hold shares DIRECTLY: those whose direct
        balance the filings leave ambiguous, whose direct balance a later no-balance transaction may
        have changed (`changed_after`), or who hold only indirectly (a trust, family member or
        entity — often a founder) are left out of the ranking and counted in a WARNING, never
        ranked on a guess. Never raises: a defect here must not cost the tab."""
        holdings = getattr(detail, "insider_holdings", None) if detail is not None else None
        if holdings is None:
            logger.warning(
                "[holders-top-insiders] %s: ranked sheet empty (reason=holdings_unavailable) — "
                "the Top 10 Insiders sheet is empty (never the raw roster)", ticker,
            )
            return []
        try:
            ranked = roster_from_holdings(holdings, symbol=ticker)
            unknown = len(
                roster_from_holdings(holdings, include_unknown=True, symbol=ticker)
            ) - len(ranked)
        except Exception:  # noqa: BLE001
            logger.exception("[holders-top-insiders] %s: ranked sheet empty "
                             "(reason=derivation_failed)", ticker)
            return []
        if unknown:
            logger.warning(
                "[holders-top-insiders] %s: %d insider(s) left out of the ranked sheet — no "
                "current direct figure (ambiguous or possibly stale in the filings, or held "
                "only indirectly; never ranked as 0)", ticker, unknown,
            )
        if not ranked:
            # ONE greppable line per blank sheet (final review 2026-10-09), so the rate of empty
            # Top 10 Insiders sheets after the v6 rollout can be measured from the logs.
            logger.warning(
                "[holders-top-insiders] %s: ranked sheet empty (reason=%s)", ticker,
                "no_direct_figure" if unknown else "no_insiders",
            )
        return ranked

    def _build_shareholder_breakdown(
        self,
        profile: Dict[str, Any],
        inst_holders: List[Dict[str, Any]],
        top_insiders: List[Dict[str, Any]],
        current_price: float,
        inst_summary: Optional[Dict[str, Any]] = None,
        prior_summary: Optional[Dict[str, Any]] = None,
        ticker: str = "",
        company_shares: Optional[float] = None,
        split_factor: Optional[float] = 1.0,
        insider_base: float = 0.0,
    ) -> ShareholderBreakdownSchema:
        # ── Derive ownership percentages ──────────────────────────
        # Insiders: from shares-float endpoint (freeFloat %)
        insiders_pct = _insiders_pct_from_profile(profile)
        # Nothing to read (an empty, failed or refused float row): the 0.0 above is a placeholder,
        # flagged for the apps and the Overview's ownership card, which print "—" (see the schema).
        insiders_unknown = _insiders_pct_unknown(profile)
        if insiders_unknown:
            logger.warning(
                "[holders-insiders-unknown] %s: no usable freeFloat / insidersPercentage in the "
                "shares-float row (%s) — insider %% unknown (0.0 placeholder)",
                ticker or "?",
                "fetch failed" if getattr(profile, "fetch_failed", False)
                else ("empty row" if not profile else "unusable values"),
            )

        # Institutional %: the positions-summary aggregate, gated for plausibility and
        # walked down a numeric fallback chain. It used to be taken verbatim and clamped
        # with `min(100, …)`, which laundered an implausible 13F roll-up into a confident
        # "Institutions 100.0% / Public/Other 0.0%" (AAPL, 2026-09-03 — its real figure
        # is ~66%). Unknown is now UNKNOWN: 0.0 placeholders + `institutions_unknown`,
        # never `100 − insiders` for Public (that would fabricate the third number too).
        inst_summary = inst_summary or {}
        outstanding_shares = _safe_float(profile, "outstandingShares", 0.0)
        # The institutions are a share of the company's own count of today; the 13F share counts
        # are from the quarter's end, so the total is divided by that day's shares.
        filed_holders = inst_holders
        inst_holders, count_short = _institutions_of_today(
            filed_holders, inst_summary, company_shares, split_factor)
        if split_factor is None and _institutions_of_today(
                filed_holders, inst_summary, company_shares, 1.0)[1]:
            logger.warning(
                "[holders-inst-count] %s: FMP's 13F percentages count far fewer shares than the "
                "company's %.0f, but a split since the quarter cannot be ruled out — kept as sent",
                ticker or "?", company_shares,
            )
        institutions_val, institutions_source = _resolve_institutional_pct(
            inst_summary, insiders_pct,
            company_shares / split_factor if company_shares and split_factor else outstanding_shares,
            inst_holders, prior_summary, count_short=count_short,
        )
        raw_pct = inst_summary.get("ownershipPercent")
        institutions_unknown = institutions_val is None
        if institutions_unknown:
            institutions_pct = 0.0
            public_other_pct = 0.0
            logger.warning(
                "[holders-inst-implausible] %s: ownershipPercent=%r rejected and no "
                "plausible fallback (insiders=%.2f%%) — institutions read as unknown",
                ticker or "?", raw_pct, insiders_pct,
            )
        else:
            institutions_pct = institutions_val
            if institutions_source != "summary":
                logger.warning(
                    "[holders-inst-fallback] %s: ownershipPercent=%r rejected "
                    "(insiders=%.2f%%, too few shares counted=%s) → %.2f%% via %s",
                    ticker or "?", raw_pct, insiders_pct, count_short, institutions_pct,
                    institutions_source,
                )
            # Do NOT clamp institutions to `100 - insiders`. Insider % (derived from
            # shares-float `freeFloat`) and institutional % (13F `ownershipPercent`)
            # come from DIFFERENT filings and legitimately OVERLAP: at a controlled
            # company the >10% insider block is itself a 13F filer, so the same shares
            # are counted by both. The old clamp silently rewrote the real figure — PLCE
            # Q1'26 (freeFloat 34.96, ownershipPercent 78.35) rendered "Institutions
            # 35.0%" here while the Overview tab of the SAME screen showed "% Held Inst.
            # 78.35%", a 43pp contradiction one tab apart, plus a fabricated "Public/
            # Other 0.0%". Report both source figures honestly; the iOS stacked bar
            # normalizes by their sum (ShareholderBreakdownBar.segmentWidth), so an
            # overlapping total > 100 still renders correctly. (The plausibility gate
            # above rejects only the case where the insider block is too small to be
            # the double-counted party.)
            institutions_pct = max(0.0, min(100.0, institutions_pct))
            if insiders_pct + institutions_pct > 100.0:
                logger.info(
                    "Shareholder breakdown overlap: insiders=%.2f%% + institutions=%.2f%% "
                    "> 100%% (insider block is also a 13F filer); public/other floored at 0",
                    insiders_pct, institutions_pct,
                )
            public_other_pct = max(0.0, 100.0 - insiders_pct - institutions_pct)

        # The insiders' percent is a share of the float row's OWN count. NuScale's row counted
        # 134M of 411M shares, fewer than the 13F filers alone held: it is from before new shares
        # were issued, and its "2.8% insiders" is about another company size. Where the
        # institutions are counted on the company's shares because FMP's count was too small, a
        # float row that is too small as well has no place beside them: AST SpaceMobile's 11.1%
        # insiders of 300M shares stood beside 42.5% institutions of 424M.
        if not insiders_unknown and (
            count_short and ownership_scale(outstanding_shares, company_shares) is not None
            or institutions_unknown and counts_far_fewer(outstanding_shares, company_shares)
            and (_safe_float(inst_summary, "numberOf13Fshares", 0.0) > outstanding_shares
                 or _safe_float(inst_summary, "ownershipPercent", 0.0) + insiders_pct > 100.0)
        ):
            logger.warning(
                "[holders-insiders-unknown] %s: the shares-float row counts %.0f of the company's "
                "%.0f shares, too few to stand beside the 13F figures — insider %% unknown (0.0 "
                "placeholder)", ticker or "?", outstanding_shares, company_shares,
            )
            insiders_pct, insiders_unknown = 0.0, True
            if not institutions_unknown:
                public_other_pct = max(0.0, 100.0 - institutions_pct)

        # Build top holders (legacy list)
        top_holders = self._build_top_holders(inst_holders[:10])

        # Build top 10 owners.
        # Pass the FULL fetched list (20 rows): FMP returns them sorted by
        # OWNERSHIP %, while _build_top_institutions ranks by MARKET VALUE and
        # slices to 10 itself. Pre-truncating to [:10] discarded rows that ranked
        # outside the top 10 by percent but inside it by value — e.g. LUV Q1'26,
        # where Ameriprise ($375.1M) was dropped at index 10 while FMR LLC
        # ($366.8M) was shown at rank #10.
        top_10_institutions = self._build_top_institutions(inst_holders)
        top_10_insiders = self._build_top_insiders(
            top_insiders, current_price, insider_base, symbol=ticker,
        )

        return ShareholderBreakdownSchema(
            insiders_percent=round(insiders_pct, 1),
            institutions_percent=round(institutions_pct, 1),
            public_other_percent=round(public_other_pct, 1),
            institutions_unknown=institutions_unknown,
            institutions_source=institutions_source,
            insiders_unknown=insiders_unknown,
            top_holders=top_holders,
            top_10_owners=Top10OwnersSchema(
                institutions=top_10_institutions,
                insiders=top_10_insiders,
            ),
        )

    def _build_top_holders(
        self, holders: List[Dict[str, Any]]
    ) -> List[InstitutionalHolderSchema]:
        """Build legacy top holders list from analytics data."""
        result = []
        for h in holders:
            pct = _holder_pct(h)
            change = _safe_float(h, "changeInSharesNumberPercentage",
                        _safe_float(h, "changeInSharesPercentage", 0.0))

            result.append(InstitutionalHolderSchema(
                name=_holder_name(h),
                shares_held=_safe_float(h, "sharesNumber", 0.0),
                percent_ownership=round(pct, 2),
                change_percent=round(change, 1) if change != 0.0 else None,
            ))
        return result

    def _build_top_institutions(
        self, holders: List[Dict[str, Any]]
    ) -> List[TopInstitutionSchema]:
        """Build top 10 institutions from analytics data."""
        def value_of(h: Dict[str, Any]) -> float:
            return _safe_float(h, "marketValue", _safe_float(h, "value", 0.0))

        # Who sold everything is still in the 13F answer, with 0 shares: not an owner, as in the
        # insiders' list. Two of COOT's ten "top owners" held nothing.
        owners = [h for h in holders if value_of(h) > 0 or _safe_float(h, "sharesNumber", 0.0) > 0]

        result = []
        for rank, h in enumerate(sorted(owners, key=value_of, reverse=True)[:10], 1):
            value = value_of(h)
            pct = _holder_pct(h)

            name = _holder_name(h)
            result.append(TopInstitutionSchema(
                rank=rank,
                name=name,
                # Was `h.get("investorName", "")` — a null investorName made this
                # `None.lower()` inside _categorize_institution (AttributeError →
                # 502 for the whole tab). Reuse the already-resolved name.
                category=self._categorize_institution(name),
                # 9 dp, whole dollars. At 1 dp a $40M stake was sent as 0.0 and read "$0M";
                # at 4 dp a $65,305 one was sent as $100K and a $22K one as nothing (COOT).
                value_in_billions=round(value / 1_000_000_000, 9) if value > 0 else 0.0,
                # 4 dp matches _build_top_insiders and feeds the iOS adaptive
                # `formatOwnershipPercent` (which prints down to 4 dp). Rounding
                # to 1 dp collapsed every sub-0.05% stake to 0.0 → "0.00%".
                percent_ownership=round(pct, 4),
            ))
        return result

    async def _insider_basis(
        self,
        ticker: str,
        trades: List[Dict[str, Any]],
        daily_prices: List[DailyPricePointSchema],
        stock_splits: Optional[List[Dict[str, Any]]],
        is_adr: Optional[bool],
        history: Sequence[Dict[str, Any]] = (),
        filed_on: str = "",
        grown: Optional[float] = None,
        every_row: Sequence[Dict[str, Any]] = (),
    ) -> Tuple[Optional[Callable[[str], Optional[float]]], List[Dict[str, Any]], bool, Optional[float]]:
        """(`close_on` for a row with no price, the splits found to restate the share counts for (an
        ADR's are the ADS's, and restate nobody's), whether every look-up for them was answered, how
        many of the shares its filings count one share of this company is: 1.0, but for an ADR
        `read_ads_ratio`, None when they do not tell). ``every_row``: ``trades`` with those of before the
        last 12 months. Who files once a year shows a split at home only beside them.

        `close_on` is None when no row needs one (`priced_close_lookup`). The filings' own split
        look-up is made only for a ticker that needs it (`split_lookup_needed`), and a failed read
        never values a row on the wrong share basis; ``is_adr`` None: the quote, which says it,
        could not be read. One failed look-up leaves what the others found: thrown away, a holding
        stood in old shares for a day in the chat.

        A filed price gives a split away only when the person bought or sold: whoever had just an
        award before it stood with the old count (a Netflix director, 2026-12-31). So the splits
        the institutions' part has read and one look at the running quarter (`_splits_in_hand`)
        count too."""
        pairs = [(dp.date, dp.price) for dp in daily_prices]
        asked = split_lookup_needed(trades, pairs, ticker)
        held, all_read = await self._splits_in_hand(
            ticker, daily_prices, stock_splits, history, filed_on, grown)
        # Without the quote: one for one, unless the filed prices say otherwise. They are an ADR's then, or
        # of before a split nobody found, and nobody knows what these shares are a part of.
        ads_ratio = 1.0 if is_adr is False else read_ads_ratio(
            every_row or trades, close_lookup(pairs), held, ticker, None if is_adr else 1.0)
        if not asked and not held:
            return None, held, all_read, ads_ratio
        if is_adr is None:
            logger.warning(
                "[holders-insider-close] %s: without the quote nobody knows whether this is an ADR "
                "— rows with no price stay unvalued and share counts stay as filed", ticker,
            )
            return None, [], False, ads_ratio
        if is_adr or not asked:
            return None, held, all_read, ads_ratio
        splits = await insider_split_rows(
            corporate_actions_source(self), ticker, trades, pairs, known=held)
        close_on = None
        if needs_close(trades):
            close_on = priced_close_lookup(
                pairs, None if splits is None else split_days_of([*splits, *held]))
        if splits is None:
            return close_on, held, False, ads_ratio
        return close_on, [*splits, *held], all_read, ads_ratio

    async def _splits_in_hand(
        self,
        ticker: str,
        daily_prices: List[DailyPricePointSchema],
        stock_splits: Optional[List[Dict[str, Any]]],
        history: Sequence[Dict[str, Any]] = (),
        filed_on: str = "",
        grown: Optional[float] = None,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """The splits this build reads for the 13F share counts anyway: the last four quarters'
        (`stock_splits`) and those of the Institutions chart's two years, which it asks for again
        in a moment. And whether both windows were read. The two years hold the four quarters, but
        for the six weeks after a quarter's end, when the chart's last quarter is still one behind:
        then the newest quarter counts too, if the stock traded in it (one that stopped a year ago
        answers None for the four quarters on every build).
        A stock that began trading later has no split to know of in them (`_no_split_to_miss`).
        Neither window reaches the running quarter: that one is looked at once per trading day,
        against the daily ``history`` of this build.

        A 1-for-150 or a 5-for-4 has no name in them (`get_unusual_split_rows`). The step of a
        5-for-4 could be a spin-off's too: it counts when the company's share count moved with it.
        ``grown`` is how many shares one of the 13F day ``filed_on`` has become by that count, None
        when unknown."""
        charted = window_for_quarters(self._generate_quarter_keys(8))
        newest = window_for_quarters(recent_quarters(4))
        actions = corporate_actions_source(self)
        older = await actions.get_split_rows(ticker, *charted) if charted else None
        running = await actions.get_running_split_rows(ticker, history) if history else []
        every_read = older is not None or bool(
            charted and self._no_split_to_miss(daily_prices, charted[1]))
        if stock_splits is None and charted and newest and newest[1] > charted[1] and (
                not daily_prices
                or any(charted[1] < bar.date[:10] <= newest[1] for bar in daily_prices)):
            every_read = self._no_split_to_miss(daily_prices, newest[1])
        found = [*(running or []), *(stock_splits or []), *(older or [])]
        if history and running is not None and stock_splits is not None:   # both looks answered
            unusual, possible = await actions.get_unusual_split_rows(ticker, history)
            possible = [row for row in possible if row["date"] > filed_on]
            since, moved = (
                math.prod(ratio for day, ratio in split_steps(rows) if day > filed_on)
                for rows in ([*found, *unusual], possible))
            if possible and same_count(since * moved, grown) and not same_count(since, grown):
                unusual = [*unusual, *possible]
            if unusual:
                logger.info("[holders-unusual-split] %s: %s", ticker, [
                    (row["date"], row["numerator"], row["denominator"]) for row in unusual])
            found += unusual
        return found, every_read and running is not None

    def _build_top_insiders(
        self,
        roster: List[Dict[str, Any]],
        current_price: float,
        outstanding_shares: float = 0.0,
        symbol: str = "",
    ) -> List[TopInsiderSchema]:
        """Rank `roster` (`roster_from_holdings` rows) by holding value, top 10. The price and
        `outstanding_shares` are of the shares it counts: of an ADR's ordinary ones, not of the ADS.

        A row with an unknown share count (None, NaN, a bool, a non-number) or none at all
        (0) holds nothing that can be ranked: it is left out — never listed as "$0.0M"."""
        if not roster:
            return []

        # Build insiders with their share value
        insiders = []
        for r in roster:
            if not isinstance(r, dict) or isinstance(r.get("numberOfShares"), bool):
                continue
            shares = _safe_float(r, "numberOfShares", 0.0)
            if shares <= 0:
                continue
            # In the priced class, the same rule as Key Management, so the two rosters agree.
            shares *= share_class_multiple(symbol, r.get("security"))
            value_millions = (shares * current_price) / 1_000_000 if current_price > 0 else 0.0
            # Compute ownership % from shares / outstanding shares
            if outstanding_shares > 0 and shares > 0:
                ownership_pct = (shares / outstanding_shares) * 100.0
            else:
                ownership_pct = _safe_float(r, "ownershipPercent", 0.0)
                if 0 < ownership_pct < 1.0:
                    ownership_pct *= 100.0

            display = r.get("display_name")
            insiders.append({
                # `roster_from_holdings` rows carry the display name already ("Brian M.
                # Venturo"); `normalize_insider_name` is not idempotent on it ("M. Venturo
                # Brian"), so only a raw FMP name ("VENTURO BRIAN M") is normalised.
                "name": (display.strip() if isinstance(display, str) and display.strip()
                         else _display_name(r.get("owner"))),
                # `.get(k, default)` does NOT fall back on a present-but-null
                # value, and TopInsiderSchema.title is a required str.
                "title": clean_role_title(r.get("title") or r.get("typeOfOwner")),
                "valueInMillions": value_millions,
                "shares": shares,
                "percentOwnership": ownership_pct,
            })

        # Sort by value descending, take top 10. When the quote call failed
        # (current_price == 0) every valueInMillions is 0.0, so this sort was a
        # no-op and the "Top 10 Insiders" ranking degenerated to raw FMP roster
        # order — a junior officer could be ranked #1 above the founder, and the
        # ranks contradicted the share counts displayed in the same rows. Shares
        # are the price-free ordering that survives a missing quote.
        insiders.sort(
            key=lambda x: (x["valueInMillions"], x["shares"]), reverse=True
        )

        result = []
        for rank, ins in enumerate(insiders[:10], 1):
            result.append(TopInsiderSchema(
                rank=rank,
                name=ins["name"],
                title=ins["title"],
                value_in_millions=round(ins["valueInMillions"], 6),   # whole dollars
                percent_ownership=round(ins["percentOwnership"], 4),
            ))
        return result

    @staticmethod
    def _categorize_institution(name: str) -> str:
        """Derive a category label from the institution name."""
        name_lower = name.lower()
        if any(kw in name_lower for kw in ["vanguard", "blackrock", "state street", "fidelity", "geode"]):
            return "Asset Management"
        if any(kw in name_lower for kw in ["morgan stanley", "goldman sachs", "jp morgan", "jpmorgan"]):
            return "Investment Banking"
        if any(kw in name_lower for kw in ["bank of america", "northern trust", "wells fargo"]):
            return "Financial Services"
        if any(kw in name_lower for kw in ["capital", "advisors", "advisory"]):
            return "Investment Advisor"
        if any(kw in name_lower for kw in ["mutual", "fund"]):
            return "Mutual Funds"
        return "Asset Management"

    # ── Recent Activities ─────────────────────────────────────────

    def _build_recent_activities(
        self,
        inst_holders: List[Dict[str, Any]],
        insider_trades: List[Dict[str, Any]],
        insider_roster: List[Dict[str, Any]],
        current_price: float,
        inst_quarter_aggregate: Optional[Dict[str, Any]] = None,
        daily_prices: Optional[List[DailyPricePointSchema]] = None,
        senate_trades: Optional[List[Dict[str, Any]]] = None,
        house_trades: Optional[List[Dict[str, Any]]] = None,
        split_ratio: float = 1.0,
        symbol: str = "",
        unclassified_action: bool = False,
        close_on: Optional[Callable[[str], Optional[float]]] = None,
        insider_splits: Sequence[Dict[str, Any]] = (),
        congress_days: Optional[Tuple[str, str]] = None,
    ) -> RecentActivitiesSchema:
        # Build institutional activities (all, before truncation)
        all_inst_activities = self._build_institutional_activities(
            inst_holders, split_ratio=split_ratio,
            unclassified_action=unclassified_action,
        )
        # Flow summary: prefer aggregate data from ALL institutions (not just top 15)
        flow_summary = self._build_institutional_flow_summary(
            all_inst_activities,
            aggregate_data=inst_quarter_aggregate,
            daily_prices=daily_prices,
            split_ratio=split_ratio,
            unclassified_action=unclassified_action,
            filed_price=self._filed_share_price(inst_holders),
        )
        # Sort by absolute value for the display list (return ALL for frontend pagination)
        inst_activities = sorted(
            all_inst_activities, key=lambda a: abs(a.change_in_millions), reverse=True
        )

        # Build insider activities — summary from 12-month window, return all for frontend
        all_insider_acts = self._build_insider_activities(
            insider_trades, insider_roster, symbol=symbol, close_on=close_on,
        )
        # Insider summary window = trailing 365 days (day-level), the SAME cutoff
        # the insider flow chart and the report's Insider table use — so the
        # summary card's volumes/buyer counts describe the same span as the bars
        # beside them (was 12 calendar months, which dropped the partial 13th
        # month and could disagree with the chart at the boundary).
        insider_cutoff = insider_window_cutoff()
        acts_in_window = [a for a in all_insider_acts if a.date >= insider_cutoff]
        insider_summary = self._build_insider_activity_summary(
            acts_in_window, splits=insider_splits, daily_prices=daily_prices,
        )

        # Build congress activities — return all for frontend. The summary counts the same
        # trailing 365 days as the insider card and the Congress chart (`congress_window`).
        all_congress_acts = self._build_congress_activities(
            senate_trades or [], house_trades or [], daily_prices
        )
        congress_start, congress_end = congress_days or congress_window()
        congress_summary = self._build_congress_activity_summary(
            [a for a in all_congress_acts
             if in_congress_window(a.date, congress_start, congress_end)],
            window_start=congress_start,
        )

        return RecentActivitiesSchema(
            institutional_flow_summary=flow_summary,
            institutional_activities=inst_activities,
            insider_activities=InsiderActivitiesDataSchema(
                summary=insider_summary,
                activities=all_insider_acts,
            ),
            congress_activities=CongressActivitiesDataSchema(
                summary=congress_summary,
                activities=[
                    a if in_congress_window(a.date, congress_start, congress_end)
                    else self._after_the_counted(a)
                    for a in all_congress_acts
                ],
            ),
        )

    @staticmethod
    def _filed_share_price(holders: Optional[List[Dict[str, Any]]]) -> Optional[float]:
        """The quarter-end price the 13F filers used: value / shares, when most of the listed
        holders agree on one; None otherwise. On the share basis of the filings, unlike the
        price series, which is restated for every later split."""
        return _agreed(_filed_price(h) for h in (holders or [])[:15] if isinstance(h, dict))

    @classmethod
    def _nothing_split(
        cls, holders: Optional[List[Dict[str, Any]]], history: List[Dict[str, Any]], quarter_end: str,
        counted: Optional[float], company: Optional[float], splits: Sequence[Dict[str, Any]],
    ) -> bool:
        """Has nothing split since the 13F day but for ``splits``? Asked when a look for more of them
        failed. Both the company's count, beside the one ``counted`` on that day, and the price the
        filers used have to say so: either can be days late. A build without its price history has
        only the count to ask."""
        since = math.prod(ratio for day, ratio in split_steps(splits) if day > quarter_end)
        filed, close = cls._filed_share_price(holders), _closes_of(history)(quarter_end)
        return same_count((counted or 0.0) * since, company) and (
            not close or (filed is not None and _near(filed / close, since)))

    @classmethod
    def _share_basis(
        cls, holders: Optional[List[Dict[str, Any]]], summary: Dict[str, Any],
        history: List[Dict[str, Any]], quarter_end: str, current_price: float,
        company: Optional[float], splits: Sequence[Dict[str, Any]], one_kind_of_share: bool = True,
    ) -> _ShareBasis:
        """In which shares this build counts its percentages.

        Around a split FMP's price history, the company's count and its own 13F figures change to
        the new shares on different days, and 40M shares over the wrong count are ten times too
        much or too little. The splits found since the 13F day (``splits``) say what FMP's count of
        that day is in today's shares. When the company's own count agrees, or differs with no sign
        of a split under way (NuScale has 2.5 times as many shares), it is the company's. With a
        sign, FMP's own percentages stay, and an insider's balance, which stands in the shares of
        the same ``splits``, is a share of FMP's count."""
        rows = [h for h in holders or [] if isinstance(h, dict)]
        counted = _filed_count(rows, summary)
        steps = [(day, ratio) for day, ratio in split_steps(splits) if day > quarter_end]
        since = math.prod(ratio for _, ratio in steps)
        if company and counted and same_count(counted * since, company):
            return _ShareBasis(since, None, one_kind_of_share)

        # The price the filers valued a share at, over that day's close in today's shares, is the
        # split since then, or a spin-off.
        close_on = _closes_of(history)
        filed, close = cls._filed_share_price(rows), close_on(quarter_end)
        told = filed / close if filed and close else None
        agrees = told is None or _near(told, since)
        today = datetime.now(timezone.utc).date()
        week_ago = (today - timedelta(days=_SPLIT_SETTLES_DAYS)).isoformat()
        fresh = any(day > week_ago for day, _ in steps)
        # A split of this week that no second figure confirms may not have begun: FMP divides its
        # older closes twice in the days around one, and that reads like a split of its own.
        sure = one_kind_of_share and (not fresh or (told is not None and agrees))
        if not company or not counted:
            return _ShareBasis(since, None, sure)

        days = [close_on((today - timedelta(days=n)).isoformat())
                for n in range(_SPLIT_SETTLES_DAYS, -1, -1)]
        recent = [p for p in (*days, current_price) if p and p > 0]
        step = any(not _HALVED < after / before < 1 / _HALVED
                   for before, after in zip(recent, recent[1:]))
        late = same_count(counted, company)   # its count is still that of before the split
        # A spin-off lowers the price by a ratio no split has, and nobody has more or fewer shares.
        # When the company's count moved with the price, it was a stock dividend.
        spun_off = (since == 1 and told is not None and 1 < told < 2
                    and not possible_split(told) and not _near(company, counted * told))
        if one_kind_of_share and (agrees or spun_off) and not (step or fresh or late):
            return _ShareBasis(since, None, True)
        return _ShareBasis(None, counted * since, sure and not step)

    def _build_institutional_activities(
        self,
        holders: List[Dict[str, Any]],
        split_ratio: float = 1.0,
        unclassified_action: bool = False,
    ) -> List[InstitutionalActivitySchema]:
        """Convert institutional holder analytics into recent activity entries.

        ``split_ratio`` restates the PRIOR quarter's share count onto the post-split
        basis. Without it a split is reported as a purchase: FMP's
        ``changeInSharesNumber`` is a raw ``current - last``, and after KLAC's 10:1 on
        2026-06-12 BlackRock's row read ``+$34,275.0M / +901.88%`` — the true move was
        +236,583 shares (~$71M). ``changeInSharesNumberPercentage`` is likewise raw and
        is now recomputed from the restated basis rather than forwarded.
        """
        result = []
        for h in holders[:15]:
            # Skip unattributed FMP 13F rows — a blank investorName + null holder
            # (often a bogus "+100% / new" multi-billion stake) can't be shown
            # to a user as anything but the generic "Asset Management" category.
            name = (h.get("investorName") or h.get("holder") or "").strip()
            if not name:
                continue

            # Shared 13F formula — same one whale_service uses to populate
            # Supabase whale_trades.amount — so alert totals match this view.
            shares_change = _safe_float(h, "changeInSharesNumber", 0.0)
            total_shares = _safe_float(h, "sharesNumber", 0.0)
            total_value = _safe_float(
                h, "marketValue", _safe_float(h, "value", 0.0)
            )
            # Reconstruct prev from current + delta so we can reuse the helper, then
            # RESTATE it onto the post-split basis when a split landed in this quarter.
            # `lastSharesNumber` is the pre-split count, so the raw delta is dominated by
            # the multiplication rather than by any trade.
            prev_shares = max(total_shares - shares_change, 0.0)
            if split_ratio and split_ratio > 0 and split_ratio != 1.0:
                last_reported = _safe_float(h, "lastSharesNumber", prev_shares)
                # ⚠️ DIRECT restatement, deliberately NOT `restate_prev_shares_for_split`.
                #
                # That helper resolves an ambiguity this caller does not have. It weighs
                # H0 "the feed is already split adjusted" against H1 "the feed is raw",
                # which is a real question for `_compute_quarter_flow` and both whale
                # writers — they diff two INDEPENDENTLY FETCHED quarterly snapshots. Here
                # `sharesNumber` and `lastSharesNumber` arrive in the SAME row of the same
                # response, and FMP's own `changeInSharesNumberPercentage` of +901.88% on
                # BlackRock's KLAC row across the 10:1 is the proof that it does not
                # restate. H0 is structurally impossible on this input.
                #
                # Routing through it anyway was a WRONG-SIGN fabrication, not a rounding
                # error. A holder that sold 46% across a 10:1 reports last=100,000
                # curr=540,000, so `ratio_obs` = 5.4: not within 15% of 10, and just under
                # the 5.5 midpoint — so the helper took its "did not move toward the split"
                # branch and returned the RAW PRE-SPLIT 100,000. The row rendered
                # +$39.6M BOUGHT / +440.0% for a holder that actually sold $41.4M.
                # Anything worse than -45% on a 10:1 (or -25% on a 2:1) landed there.
                # Symmetrically, a holder whose real move merely exceeded ±15% tripped
                # `SPLIT_SUPPRESS` and was deleted from the top-15 outright.
                #
                # The magnitude backstop cannot cover either: it is gated on
                # `unclassified_action`, and a 10:1 snaps cleanly, so nothing is
                # unclassified. And it could not be ungated here — `|change| >= 50% of
                # shares HELD` is measured against the CURRENT holding, so a legitimate
                # -46% sell (460k of a restated 1.0M, against 540k held) reads implausible
                # and would be deleted just the same.
                prev_shares = max(last_reported * split_ratio, 0.0)
                shares_change = total_shares - prev_shares
            # Magnitude backstop, INDEPENDENT of whether the split was classified.
            # Splits are now derived from price series, and that derivation deliberately
            # refuses to name an adjustment it cannot resolve to a small rational. A
            # spin-off needs no restatement (share counts are untouched, so the raw delta
            # above is already right), but a reverse split outside the derivation's range
            # — 1:150, 1:200, routine in delisting-defence microcaps — would otherwise
            # reproduce exactly the KLAC row this function's docstring describes.
            # `_build_institutional_flow_summary` has had this guard for a while; this
            # per-holder path is the one that never did.
            # ⚠️ GATED on `unclassified_action`, NOT on magnitude alone. Ungated, this
            # threshold drops 10.1% of real 13F holder rows — measured over 1,000 rows
            # across 10 mega-caps — including Citadel +212% in XOM, UBS -62% and Barclays
            # -34% in KO, none of which involve a corporate action. It is calibrated for an
            # AGGREGATE across holders (`_build_institutional_flow_summary` at :1033,
            # `_compute_quarter_flow` at :1831), where a >50% net move genuinely is
            # implausible. Per holder, doubling or halving a position is an ordinary
            # conviction trade — precisely what this section exists to surface.
            if unclassified_action and is_implausible_share_flow(shares_change, total_shares):
                logger.warning(
                    "institutional activities: implausible share flow for %s "
                    "(change=%.0f of %.0f held, split_ratio=%s) alongside an UNCLASSIFIED "
                    "corporate action — dropping the row rather than rendering it as a trade",
                    name, shares_change, total_shares, split_ratio,
                )
                continue

            implied_price = (
                total_value / total_shares if total_shares > 0 else 0.0
            )
            prev_value = prev_shares * implied_price

            action, amount = calc_13f_trade_dollars(
                curr_shares=total_shares,
                curr_value=total_value,
                prev_shares=prev_shares,
                prev_value=prev_value,
                min_amount=0.0,  # institutional section shows tiny deltas too
            )

            # FMP's percentage is computed off the RAW (pre-split) prior count, so
            # across a split it reports the multiplication — KLAC 10:1 gave +901.88% for
            # a holder who barely moved. Compute it from `prev_shares`, which is the
            # restated basis in a split quarter and FMP's own reconstructed prior count
            # otherwise, so the percentage always agrees with the dollar figure beside it.
            #
            # FMP's field is the FALLBACK, not the primary, and only where the division
            # is undefined (a brand-new position has no prior count to grow from). It used
            # to be the primary with a `0.0` default, so a row missing both spellings
            # published a confident "0.00%" next to a real multi-million-dollar change —
            # an unknown rendered as a measurement.
            if prev_shares > 0:
                change_pct = (total_shares - prev_shares) / prev_shares * 100
            else:
                change_pct = _safe_float(h, "changeInSharesNumberPercentage",
                                _safe_float(h, "changeInSharesPercentage", 0.0))

            if action is None or amount == 0.0:
                continue

            # Preserve sign (negative = sold) for the UI's existing contract.
            signed_amount = amount if action == "BOUGHT" else -amount
            change_value_millions = signed_amount / 1_000_000

            # Filing date
            date_str = h.get("filingDate", h.get("dateReported", ""))
            if not date_str:
                date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

            # Brand-new position: prior quarter held nothing. FMP encodes this as
            # change% = 100, which misreads as "doubled" — flag it so the UI says
            # "New" instead.
            is_new = prev_shares <= 0.0 and total_shares > 0.0 and action == "BOUGHT"

            result.append(InstitutionalActivitySchema(
                institution_name=name,
                category=self._categorize_institution(name),
                date=date_str[:10],
                change_in_millions=round(change_value_millions, 6),   # whole dollars
                change_percent=round(change_pct, 2),
                # Whole dollars, as in `_build_top_institutions`.
                total_held_in_billions=round(total_value / 1_000_000_000, 9) if total_value > 0 else 0.0,
                is_new_position=is_new,
            ))

        # Sort by absolute change value descending (caller truncates to top 10)
        result.sort(key=lambda a: abs(a.change_in_millions), reverse=True)
        return result

    def _build_institutional_flow_summary(
        self,
        activities: List[InstitutionalActivitySchema],
        aggregate_data: Optional[Dict[str, Any]] = None,
        daily_prices: Optional[List[DailyPricePointSchema]] = None,
        split_ratio: float = 1.0,
        unclassified_action: bool = False,
        filed_price: Optional[float] = None,
    ) -> RecentActivitiesFlowSummarySchema:
        """The newest filed quarter over ALL 13F filers: the net change in shares held, at the
        quarter-end price, and how many institutions added and trimmed.

        Only the net is known (``_net_sides``): in / out carry it on one side, for the apps
        that draw those two. Without a usable total, the listed holders' own changes are
        summed instead and the summary says so (``listed_holders_only``).

        No counts in a quarter with a split (or an adjustment nobody could name): FMP compares
        the share numbers from before and after it, so nearly every holder reads as "added"
        (KLAC's 10:1: 3,012 of 3,139).
        """
        # Newest FULLY-FILED 13F quarter — must match the quarter `_build_holders`
        # actually fetched `aggregate_data` for, and the one
        # `get_institutional_holder` pulls the per-holder rows for.
        data_year, data_quarter = latest_filed_13f_quarter()

        def _sum_activities() -> Tuple[float, float]:
            """Fallback: sum per-holder activities (already price-stripped)."""
            inflow_m = 0.0
            outflow_m = 0.0
            for act in activities:
                val = act.change_in_millions
                if val >= 0:
                    inflow_m += val
                else:
                    outflow_m += abs(val)
            return inflow_m / 1000, outflow_m / 1000

        added: Optional[int] = None
        trimmed: Optional[int] = None
        listed_only = aggregate_data is None
        if aggregate_data is not None:
            # ── Primary path: use ALL-institution aggregate data ──
            # _safe_int / _safe_float reject NaN/Inf tokens FMP can inject: int()
            # on a NaN raises ValueError (→ 502) and a NaN share change flows
            # into a required response float (→ 500 at allow_nan=False render).
            if split_ratio == 1.0 and not unclassified_action:
                added = max(0, _safe_int(aggregate_data.get("newPositions"))
                            + _safe_int(aggregate_data.get("increasedPositions")))
                trimmed = max(0, _safe_int(aggregate_data.get("closedPositions"))
                              + _safe_int(aggregate_data.get("reducedPositions")))
                if added + trimmed == 0:
                    added = trimmed = None      # no counts on the row, not "nobody traded"
            shares_change = _safe_float(aggregate_data, "numberOf13FsharesChange", 0.0)

            # RESTATE across a split, and suppress an implausible magnitude — the two
            # guards `_compute_quarter_flow` already applies to this exact FMP field, and
            # which this summary was missing. Live KLAC (10:1 on 2026-06-12) produced
            # "+$343.1B in / $15.3B out" here while the chart drew NO bar for the same
            # quarter, on the same tab. A raw delta that is more than half the total
            # position is a restatement artefact, not a quarter's trading.
            cur_total = _safe_float(aggregate_data, "numberOf13Fshares", 0.0)
            last_total = _safe_float(aggregate_data, "lastNumberOf13Fshares", 0.0)
            if split_ratio and split_ratio > 0 and split_ratio != 1.0 and last_total > 0:
                shares_change = cur_total - (last_total * split_ratio)
            if cur_total > 0 and abs(shares_change) >= 0.5 * cur_total:
                logger.warning(
                    "Institutional flow summary: |change| %.0f is >= half the total "
                    "position %.0f for %sQ%s — suppressing as a restatement artefact "
                    "and falling back to the per-holder sum",
                    abs(shares_change), cur_total, data_year, data_quarter,
                )
                shares_change = 0.0

            # Quarter-end price (same approach as _build_hedge_fund_smart_money).
            #
            # There is deliberately NO totalInvested/numberOf13Fshares fallback
            # here. That ratio is only a valid price when the two fields describe
            # the same population, and on the (still-amending) quarter this
            # function selects they routinely do not — the implied price came out
            # ~20x the real close and turned a $12B/$18B quarter into
            # "$244.0B in / $365.9B out". A missing quarter-end close means the
            # historical-prices call failed or the ticker has no EOD rows in the
            # window; in both cases the per-holder sum below is the honest
            # (if top-15-bounded) answer.
            qtr_prices = self._quarter_end_prices(daily_prices)
            price = qtr_prices.get((data_year, data_quarter), 0.0)
            # A split AFTER the quarter: the price series is restated for it, the 13F share counts
            # are as filed. SanDisk's 10-for-1 (November 2026) made a tenth of the real dollars.
            # A price that is off by more than any split (1-for-500) is a wrong value on the
            # filings instead.
            if price > 0 and filed_price:
                apart = filed_price / price
                if 0.002 <= apart < 0.8 or 1.25 < apart <= 100.0:
                    logger.info(
                        "[holders-inst-split-after-quarter] %sQ%s: close %.4f, as filed %.4f — "
                        "the quarter's net is valued at the filed price",
                        data_year, data_quarter, price, filed_price)
                    price = filed_price
            if price <= 0:
                logger.warning(
                    "Institutional flow summary: no quarter-end close for "
                    "%sQ%s — falling back to the per-holder activity sum "
                    "(top-15 bounded, understates) instead of an implied price",
                    data_year, data_quarter,
                )
                listed_only = True
            elif shares_change == 0.0:
                # Suppressed above (or genuinely flat): the top-15 per-holder sum is the
                # honest answer rather than a $0 headline.
                listed_only = True
            else:
                net_billions = shares_change * price / 1e9
                inflow, outflow = max(net_billions, 0.0), max(-net_billions, 0.0)
        if listed_only:
            inflow, outflow = _sum_activities()

        quarter_start_month = (data_quarter - 1) * 3 + 1
        month_names = [
            "", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
            "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"
        ]
        period_start = month_names[quarter_start_month]
        period_end = month_names[quarter_start_month + 2]

        return RecentActivitiesFlowSummarySchema(
            period_description=f"{period_start} - {period_end} {data_year}",
            quarter_description=f"Q{data_quarter}",
            # 4 dp ($100K resolution), NOT 1. These are BILLIONS, and app versions up to
            # 1.05 derive BOTH the "Net Flow" headline (`(in - out) * 1000` millions) and the
            # green/red bar split from them. At 1 dp a small-cap quarter with
            # $40M in / $10M out serialized as 0.0 / 0.0 → the badge read
            # "Net Flow: +$0M" and the bar fell into its `total == 0` guard,
            # drawing a fabricated even 50/50 green/red split.
            in_flow_in_billions=round(inflow, 4),
            out_flow_in_billions=round(outflow, 4),
            # None = nothing to state (no total and no listed change), never "+ $0".
            net_flow_in_billions=round(inflow - outflow, 6) if inflow or outflow else None,
            institutions_added=added,
            institutions_trimmed=trimmed,
            listed_holders_only=listed_only,
        )

    def _build_insider_activities(
        self,
        trades: List[Dict[str, Any]],
        roster: List[Dict[str, Any]],
        symbol: str = "",
        close_on: Optional[Callable[[str], Optional[float]]] = None,
    ) -> List[InsiderActivitySchema]:
        """Convert FMP insider trading data into InsiderActivity entries."""
        # Build a title lookup from roster — keyed on the NORMALIZED name so it
        # matches the (also-normalized) reporting name below even when the roster
        # and insider-trading endpoints return the same person in different
        # shapes ('Ellison, Lawrence Joseph' vs 'ELLISON LAWRENCE JOSEPH').
        title_map: Dict[str, str] = {}
        for r in roster:
            if not (r.get("owner") or "").strip():
                continue
            name = _display_name(r.get("owner"))
            title = r.get("title") or r.get("typeOfOwner") or "Officer"
            title_map[name.lower()] = title

        result = []
        for tx in distinct_trades(trades):
            # Only show the issuer's stock (common / ordinary shares), not RSUs, options or
            # warrants. The shared rule: a "common stock" substring test here dropped every
            # "Ordinary Shares" filer (NYAX) and kept "Common Stock Purchase Warrant" rows.
            if not isinstance(tx, dict) or not is_equity_line(tx.get("securityName")):
                continue

            # Normalize FMP's messy 'LAST FIRST' / comma name shapes to ONE
            # canonical form so: (a) the list matches the roster/report display;
            # (b) the summary's distinct-name buyer/seller counts don't
            # double-count one insider reported under two shapes; (c) a numeric
            # reportingCik fallback can't crash `.lower()` (str-coerce first).
            # An entity filer (LLC, fund, trust) is not a "LAST FIRST" person: reordering it
            # printed "Financial Llc Magnetar" (CRWV, 2026-12-20).
            reporting_name = _display_name(
                tx.get("reportingName") or str(tx.get("reportingCik") or "")
            )
            tx_type_raw = tx.get("transactionType", "")
            classified = _classify_insider_transaction(tx_type_raw)

            # Get shares and price
            shares = abs(_safe_float(tx, "securitiesTransacted", 0.0))
            price = _safe_float(tx, "price", 0.0)
            value_millions = (shares * price) / 1_000_000 if price > 0 else 0.0

            # Drop rows carrying no share count — nothing to show or sum.
            if shares <= 0:
                continue
            # Historically this dropped every row with price == 0, to hide RSU
            # conversions. That filter is now WRONG for informative trades: this
            # list is denominated in SHARES, and FMP leaves `price` blank on plenty
            # of real open-market Form 4 rows. The chart
            # (_build_insider_smart_money) and the report's Buys/Sells table
            # (_build_insider_sections) both key off the informative/uninformative
            # classification and ignore price, so a price-less informative buy was
            # counted by them and dropped here — the Holders summary card read
            # "1 buyer" directly beneath a bar that had summed TWO buyers' shares,
            # while TickerReportView reported "Buys 2". Keep the RSU suppression,
            # but only where it was actually aimed: uninformative rows.
            if price <= 0 and "Uninformative" in classified:
                continue

            # Insider activity is now denominated in SHARES (millions of shares)
            # to match the insider flow chart — Form 4 reports exact share
            # counts, comparable over time without a price. In the priced class, like the
            # chart, and the price with it, so shares x price still equals the trade.
            multiple = share_class_multiple(symbol, tx.get("securityName"))
            change_millions = shares * multiple / 1_000_000
            # A row the filing left without a price carries the same close the chart valued it
            # at, marked, so the list, the chart and chat state one figure.
            dollars, how = insider_row_value(tx, symbol=symbol, close_on=close_on)
            price = dollars / (shares * multiple)

            # Sign convention: negative for sells
            if "Sell" in classified:
                change_millions = -change_millions

            # Get date — TRANSACTION-date preferred, matching the insider flow
            # chart (_build_insider_smart_money). Both consume the SAME insider
            # list, so they must key off the same date field or they disagree at
            # the 365-day window edge and on cross-month trades: Form 4 filingDate
            # is always >= transactionDate, so a trade transacted just before the
            # cutoff but filed just after it would be dropped by the chart yet
            # kept by this summary card (and land under a different month bar).
            # Transaction date is also the economically correct bucketing
            # ("did insiders sell into strength or weakness?").
            date_str = insider_row_date(tx)
            if not date_str:
                date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

            # Title: the roster's (the insider's newest filing), else this row's own
            # `typeOfOwner` — an insider outside the newest-100 roster used to read
            # "Officer" — with FMP's "officer:" tag stripped ("officer: CFO" → "CFO").
            title = clean_role_title(
                title_map.get(reporting_name.lower()) or tx.get("typeOfOwner")
            )

            result.append(InsiderActivitySchema(
                name=reporting_name,
                title=title,
                date=date_str[:10],
                # 10 dp keeps a whole share even when converted: 1 Class B share on a BRK-A
                # report is 1/1500 of a share (6.7e-10M). 2 dp would zero out small trades
                # (a 200-share sale = 0.0002M).
                change_in_millions=round(change_millions, 10),  # millions of SHARES
                transaction_type=classified,
                price_at_transaction=round(price, 2),
                price_estimated=True if how == VALUE_ESTIMATED else None,
                filed=tx.get("filingDate") if isinstance(tx.get("filingDate"), str) else None,
            ))

        # Sort by date descending; caller truncates for display
        result.sort(key=lambda a: a.date, reverse=True)
        return result

    def _build_insider_activity_summary(
        self,
        activities: List[InsiderActivitySchema],
        splits: Sequence[Dict[str, Any]] = (),
        daily_prices: Optional[List[DailyPricePointSchema]] = None,
    ) -> InsiderActivitySummarySchema:
        """Aggregate insider activities into a summary.

        The list keeps each trade as filed (its count x its price is the trade); the totals are
        in today's shares, like the bars (`insider_row_shares`)."""
        closes = close_lookup((dp.date, dp.price) for dp in daily_prices or []) if splits else None

        def _shares(act: InsiderActivitySchema) -> float:
            count = abs(act.change_in_millions)
            if closes is None:
                return count
            return restated_share_count(
                count, act.date, splits, price=act.price_at_transaction, close=closes(act.date),
                filed=act.filed,
            )

        informative_buys = 0.0
        informative_sells = 0.0
        buyer_names = set()
        seller_names = set()

        for act in activities:
            if act.transaction_type == "Informative Buy":
                informative_buys += _shares(act)
                buyer_names.add(act.name)
            elif act.transaction_type == "Informative Sell":
                informative_sells += _shares(act)
                seller_names.add(act.name)

        return InsiderActivitySummarySchema(
            period_description="Last 12 Months",
            # 6 dp: these are now millions of SHARES — keep share-level precision.
            informative_buys_in_millions=round(informative_buys, 6),
            informative_sells_in_millions=round(informative_sells, 6),
            num_buyers=len(buyer_names),
            num_sellers=len(seller_names),
        )

    # ── Congress Recent Activities ─────────────────────────────────

    def _build_congress_activities(
        self,
        senate_trades: List[Dict[str, Any]],
        house_trades: List[Dict[str, Any]],
        daily_prices: Optional[List[DailyPricePointSchema]] = None,
    ) -> List[CongressActivitySchema]:
        """Convert FMP congressional trades into CongressActivity entries."""
        # Build a date→price lookup from daily prices
        price_lookup: Dict[str, float] = {}
        if daily_prices:
            for dp in daily_prices:
                price_lookup[dp.date] = dp.price

        def _find_price_at_date(date_str: str) -> float:
            """Find closest price on or before the given date."""
            if date_str in price_lookup:
                return price_lookup[date_str]
            # Try up to 5 days back (weekends/holidays)
            from datetime import timedelta
            try:
                dt = datetime.strptime(date_str, "%Y-%m-%d")
                for i in range(1, 6):
                    prev = (dt - timedelta(days=i)).strftime("%Y-%m-%d")
                    if prev in price_lookup:
                        return price_lookup[prev]
            except ValueError:
                pass
            return 0.0

        def _format_district(district: str, chamber: str) -> str:
            """Format district into role string.

            Senate: district='KY' → 'Senator (KY)'
            House: district='TX11' → 'Representative (TX-11)'
            """
            if not district:
                return "Senator" if chamber == "senate" else "Representative"
            if chamber == "senate":
                return f"Senator ({district})"
            # House district: 'TX11' → 'TX-11', 'CA12' → 'CA-12'
            # Extract state letters and district number
            match = re.match(r"([A-Z]{2})(\d+)", district)
            if match:
                return f"Representative ({match.group(1)}-{match.group(2)})"
            return f"Representative ({district})"

        result: List[CongressActivitySchema] = []

        for chamber, trades in [("senate", senate_trades), ("house", house_trades)]:
            for trade in trades:
                first = (trade.get("firstName") or trade.get("first_name") or "").strip()
                last = (trade.get("lastName") or trade.get("last_name") or "").strip()
                if not last:
                    continue

                name = f"{last}, {first}" if first else last
                district = (trade.get("district") or "").strip()
                role = _format_district(district, chamber)

                tx_date = (trade.get("transactionDate") or "")[:10]
                if not tx_date:
                    continue

                tx_type_raw = (trade.get("type") or "").lower()
                amount_str = trade.get("amount", "")
                amount_millions = self._parse_congress_amount(amount_str)
                amount_max_millions = self._parse_congress_amount_max(amount_str)

                if amount_millions <= 0:
                    continue

                # Determine buy/sell.
                #
                # "Exchange" is NOT a purchase. STOCK Act exchanges are share
                # swaps — spinoff distributions, fund conversions — where no
                # money moved and no conviction was expressed. Counting them as
                # buys fabricated congressional accumulation: HONA's only real
                # 2026 disclosure was a SALE, yet three "Exchange" rows from the
                # Honeywell Aerospace spinoff made the report's Hidden Market
                # Signals assert net_direction="buy". Unmatched types fall
                # through to the skip below.
                is_buy = "purchase" in tx_type_raw or "buy" in tx_type_raw
                is_sell = "sale" in tx_type_raw or "sell" in tx_type_raw

                if not is_buy and not is_sell:
                    continue

                tx_type = "Purchase" if is_buy else "Sale"
                signed_amount = amount_millions if is_buy else -amount_millions

                # Owner field
                owner_raw = (trade.get("owner") or "").strip()
                owner = owner_raw if owner_raw else "Self"

                # When the report was filed (the trade `date` may be 45 days earlier).
                disclosed = trade.get("disclosureDate")
                disclosed = disclosed.strip()[:10] if isinstance(disclosed, str) else ""
                try:
                    datetime.strptime(disclosed, "%Y-%m-%d")
                except ValueError:
                    disclosed = ""

                # Price at transaction date
                price = _find_price_at_date(tx_date)

                result.append(CongressActivitySchema(
                    name=name,
                    role=role,
                    date=tx_date,
                    change_in_millions=round(signed_amount, 4),
                    amount_range=amount_str,
                    amount_range_max_millions=round(amount_max_millions, 4),
                    owner=owner,
                    transaction_type=tx_type,
                    price_at_transaction=round(price, 2),
                    disclosure_date=disclosed or None,
                ))

        # Sort by date descending
        result.sort(key=lambda a: a.date, reverse=True)
        return result

    @staticmethod
    def _after_the_counted(act: CongressActivitySchema) -> CongressActivitySchema:
        """A trade the "last 12 months" card does not count, moved behind the ones it counts.

        Every trade ever disclosed stays on the list, but the apps open it sorted by value, and
        `amount_range_max_millions` is only their sort key (the row prints `amount_range`). With
        the real key Apple's list began with two sales of $5M-$25M from the days just before the
        window, right under a card that said $1.06M sold (2026-12-30). Still by size among
        themselves."""
        return act.model_copy(update={
            "amount_range_max_millions": act.amount_range_max_millions / 1e6})

    @staticmethod
    def _build_congress_activity_summary(
        activities: List[CongressActivitySchema],
        window_start: Optional[str] = None,
    ) -> CongressActivitySummarySchema:
        """Aggregate congress activities (already cut to the window) into a summary."""
        total_buys = 0.0
        total_sells = 0.0
        buyer_names: set = set()
        seller_names: set = set()

        for act in activities:
            if act.transaction_type == "Purchase":
                total_buys += abs(act.change_in_millions)
                buyer_names.add(act.name)
            elif act.transaction_type == "Sale":
                total_sells += abs(act.change_in_millions)
                seller_names.add(act.name)

        # To the dollar, like the chart's bars; the app rounds what it prints. In $0.01M steps
        # Apple's card said -$14.88M beside a chart that said -$14.89M (2026-12-27).
        return CongressActivitySummarySchema(
            # Printed above the card. The list under it goes back further than the totals.
            period_description="Totals: last 12 months",
            total_buys_in_millions=round(total_buys, 6),
            total_sells_in_millions=round(total_sells, 6),
            num_buyers=len(buyer_names),
            num_sellers=len(seller_names),
            window_start=window_start,
        )

    # ── Smart Money Helpers ──────────────────────────────────────────

    @staticmethod
    def _generate_month_keys(count: int = 12, now: Optional[datetime] = None) -> List[str]:
        """Generate last N month keys like '03/2026'.

        Uses proper calendar arithmetic instead of timedelta(days=30)
        to avoid drift that can duplicate or skip months.
        """
        now = now or datetime.now(timezone.utc)
        months = []
        for i in range(count - 1, -1, -1):
            year = now.year
            month = now.month - i
            while month <= 0:
                month += 12
                year -= 1
            months.append(f"{month:02d}/{year}")
        return months

    @staticmethod
    def _extract_monthly_prices(
        historical: Any,
    ) -> Dict[str, float]:
        """Extract last closing price per month from historical EOD data."""
        monthly: Dict[str, float] = {}
        if isinstance(historical, dict):
            historical = historical.get("historical", [])
        if not isinstance(historical, list):
            return monthly

        for rec in historical:
            # `.get("date", "")` returns None when the key is PRESENT and null — the
            # default only covers a MISSING key — and `None[:10]` is a TypeError that
            # escapes `_build_holders` and 502s the whole Holders tab. Neither of these
            # two extractors is inside a try. `rec` can also be a non-dict when FMP
            # returns an error payload, which is an AttributeError on `.get`.
            if not isinstance(rec, dict):
                continue
            date_str = (rec.get("date") or "")[:10]
            price = _safe_float(rec, "close", _safe_float(rec, "price", 0.0))
            if not date_str or price <= 0:
                continue
            # Key: MM/YYYY
            try:
                month_key = f"{date_str[5:7]}/{date_str[:4]}"
            except (IndexError, ValueError):
                continue
            # Keep the LAST date per month (most recent close)
            monthly[month_key] = price

        return monthly

    @staticmethod
    def _extract_daily_prices(
        historical: Any,
    ) -> List[DailyPricePointSchema]:
        """Extract daily closing prices from historical EOD data, sorted oldest-first."""
        if isinstance(historical, dict):
            historical = historical.get("historical", [])
        if not isinstance(historical, list):
            return []

        points = []
        for rec in historical:
            # Same null-date / non-dict guard as `_extract_monthly_prices` above.
            if not isinstance(rec, dict):
                continue
            date_str = (rec.get("date") or "")[:10]
            price = _safe_float(rec, "close", _safe_float(rec, "price", 0.0))
            if date_str and price > 0:
                points.append(DailyPricePointSchema(date=date_str, price=round(price, 2)))

        # FMP returns newest-first; reverse to oldest-first for chart rendering
        points.sort(key=lambda p: p.date)
        return points

    def _build_price_data(
        self, monthly_prices: Dict[str, float], month_keys: List[str]
    ) -> List[StockPriceDataPointSchema]:
        """Build StockPriceDataPoint list from monthly price map.

        Forward-fills missing months with the last known price instead
        of defaulting to 0.0 (which would create a misleading chart dip).

        LEADING months — those before the first real close — have nothing to
        forward-fill FROM, so they were emitted at price 0.0. When
        ``get_historical_prices`` failed entirely (degraded to ``[]`` by
        ``_unwrap``) that meant all 12/13 points were 0.0, and the iOS chart drew
        a flat blue price line at $0 across the whole window above otherwise
        correct buy/sell bars — a price the stock never had. Emit nothing until
        the first real close instead, mirroring ``_build_quarterly_price_data``'s
        ``if not daily_prices: return []`` honest-empty behavior. iOS renders the
        bars with no price overlay rather than a fabricated one.
        """
        if not monthly_prices:
            return []

        result = []
        last_known_price = 0.0
        for m in month_keys:
            price = monthly_prices.get(m, 0.0)
            if price > 0:
                last_known_price = price
            else:
                price = last_known_price
            if price <= 0:
                # No real close yet — skip rather than plot $0.
                continue
            result.append(StockPriceDataPointSchema(
                month=m, price=round(price, 2)
            ))
        return result

    @staticmethod
    def _build_summary(
        flow_data: List[SmartMoneyFlowDataPointSchema],
        usd_buy_millions: Optional[float] = None,
        usd_sell_millions: Optional[float] = None,
        usd_estimated: bool = False,
        share_digits: int = 2,
        plain_net: bool = False,
    ) -> SmartMoneyFlowSummarySchema:
        """Compute summary from flow data points.

        `total_*` stay in the BARS' unit (millions of shares for Insider/Institutions,
        dollars for Congress). When dollar totals are supplied — Insider only — they are
        carried alongside and become the verdict: `is_positive` is derived from the
        dollar net so this badge cannot contradict TickerReportView, which has always
        judged insider sentiment on net dollar value. `share_digits` is 6 for Congress (its card
        carries the same sums to the dollar) and when the Insider tab withholds its dollars: the
        badge then prints this figure, and 2 dp would read a real 4,000-share net as 0.
        """
        total_buy = sum(f.buy_volume for f in flow_data)
        total_sell = sum(f.sell_volume for f in flow_data)
        net = total_buy - total_sell

        usd_net = None
        if usd_buy_millions is not None and usd_sell_millions is not None:
            usd_net = round(usd_buy_millions - usd_sell_millions, 4)

        # Judge on dollars when we have them, else on the bars' own unit. Compare the
        # ROUNDED value — the one that is actually printed — so the arrow, the colour and
        # the number can never disagree (`round(-0.002, 2)` is `-0.0`, and `-0.0 >= 0`).
        verdict_value = usd_net if usd_net is not None else round(net, share_digits)
        return SmartMoneyFlowSummarySchema(
            # `plain_net`: exactly the difference of the two totals sent beside it. The app's
            # Congress card subtracts those itself, and a third rounding printed $431K on the
            # card and $432K on the chart (Apple, 2026-12-30).
            total_net_flow=(round(total_buy, share_digits) - round(total_sell, share_digits)
                            if plain_net else round(net, share_digits)),
            total_buy=round(total_buy, share_digits),
            total_sell=round(total_sell, share_digits),
            is_positive=verdict_value >= 0,
            period_description="12-Month",
            net_flow_usd_millions=usd_net,
            total_buy_usd_millions=(
                round(usd_buy_millions, 4) if usd_buy_millions is not None else None
            ),
            total_sell_usd_millions=(
                round(usd_sell_millions, 4) if usd_sell_millions is not None else None
            ),
            usd_estimated=True if usd_estimated and usd_net is not None else None,
        )

    # ── Insider Smart Money Tab ───────────────────────────────────

    def _build_insider_smart_money(
        self,
        insider_trades: List[Dict[str, Any]],
        monthly_prices: Dict[str, float],
        daily_prices: Optional[List[DailyPricePointSchema]] = None,
        symbol: str = "",
        close_on: Optional[Callable[[str], Optional[float]]] = None,
        splits: Sequence[Dict[str, Any]] = (),
    ) -> SmartMoneyDataSchema:
        """Build insider smart money from individual trade data.

        Uses insider-trading/search results which have per-transaction
        shares and price. Falls back to quarterly stats if needed.
        """
        # Trailing-365-day window — the SAME cutoff the report's Insider table
        # and recent-transactions list use, so the chart bars, the table totals,
        # and the list can't describe different time spans. 365 days touches up
        # to 13 calendar months, so generate 13 buckets; the oldest is partial
        # and a day-level cutoff (below) keeps only its post-cutoff trades.
        cutoff_str = insider_window_cutoff()
        month_keys = self._generate_month_keys(13)
        monthly_flows: Dict[str, Dict[str, float]] = {
            m: {"buy": 0.0, "sell": 0.0} for m in month_keys
        }

        # Split-adjusted closes: they tell a count filed before a split from one already restated.
        split_closes = (
            close_lookup((dp.date, dp.price) for dp in daily_prices or []) if splits else None
        )
        informative_count = 0
        skipped_count = 0
        # Dollar totals for the VERDICT (see the note at the accumulation below).
        usd_buy_millions = 0.0
        usd_sell_millions = 0.0
        unpriced_rows = 0
        estimated_rows = 0

        for tx in distinct_trades(insider_trades):
            # Only count informative trades (open-market buys/sells).
            # Skip option grants, 10b5-1 plan sales, gifts, tax withholding,
            # and Form 3 initial ownership filings (empty transactionType).
            tx_type = tx.get("transactionType", "")
            classified = _classify_insider_transaction(tx_type)
            if "Uninformative" in classified:
                skipped_count += 1
                continue

            # Only count the issuer's stock (the shared rule — see _build_insider_activities).
            # Skip RSU vestings, stock options, warrants, phantom stock, etc.
            if not is_equity_line(tx.get("securityName")):
                skipped_count += 1
                continue

            # Use transactionDate or filingDate
            date_str = insider_row_date(tx)
            if not date_str:
                continue

            # Day-level window, the SAME date-string cutoff as the report table, the
            # summary card and the report's list. A trade in the partial oldest month but
            # dated before the cutoff is excluded.
            try:
                datetime.strptime(date_str, "%Y-%m-%d")
            except (ValueError, TypeError):
                continue
            if date_str < cutoff_str:
                continue

            m_key = f"{date_str[5:7]}/{date_str[:4]}"
            if m_key not in monthly_flows:
                continue

            # Insider flow is denominated in SHARES (millions of shares), like
            # the hedge-fund chart. Form 4 reports the exact share count
            # (`securitiesTransacted`) as it stood that day, so it is added up in today's
            # shares and in the priced class (21 Berkshire Class A shares are 31,500 Class B).
            shares_millions = insider_row_shares(
                tx, symbol=symbol, splits=splits, close_on=split_closes,
            ) / 1_000_000
            if shares_millions <= 0:
                continue

            # DOLLAR value of the same trade, accumulated in parallel. The BARS stay
            # share-denominated (Form 4 reports exact shares, and a row whose price is
            # missing would silently vanish from a dollar chart), but the SUMMARY VERDICT
            # — the badge, its colour, and `is_positive` — is dollar-denominated so it
            # agrees with TickerReportView's `_build_insider_sections`, which has always
            # derived sentiment from net dollar value.
            #
            # Without this the two screens could state OPPOSITE conclusions for the same
            # ticker: buy 1M shares at $1 and sell 100K at $50 is "Net Buy 900K shares"
            # (green) here and "Net Selling / critical" (red) there. Both were defensible
            # in isolation; disagreeing on screen was not.
            dollars, how = insider_row_value(tx, symbol=symbol, close_on=close_on)
            value_millions = dollars / 1_000_000
            unpriced_rows += how == VALUE_UNPRICED
            estimated_rows += how == VALUE_ESTIMATED

            # Buy vs sell from the transactionType classification (P=Buy /
            # S=Sell) — the SAME rule the report table and the recent-trade list
            # use. (Was acquisitionOrDisposition A/D, which could disagree with
            # the table and silently dropped any row whose A/D field was blank.)
            if "Buy" in classified:
                monthly_flows[m_key]["buy"] += shares_millions
                usd_buy_millions += value_millions
                informative_count += 1
            else:  # "Informative Sell"
                monthly_flows[m_key]["sell"] += shares_millions
                usd_sell_millions += value_millions
                informative_count += 1

        logger.info(
            f"Insider smart money: {informative_count} informative trades, "
            f"{skipped_count} uninformative skipped"
        )

        flow_data = [
            SmartMoneyFlowDataPointSchema(
                month=m,
                # 10 dp keeps single-share fidelity (1 share = 1e-6 M), and a converted one
                # on a BRK-A report (1/1500 of a share). The old round(,2) zeroed out any
                # month under ~5,000 shares, so a real small insider buy arrived as 0.0 and
                # rendered as a 0-height (invisible) bar. iOS floors tiny non-zero bars to a
                # visible minimum, but only if the value survives to it.
                buy_volume=round(monthly_flows[m]["buy"], 10),
                sell_volume=round(monthly_flows[m]["sell"], 10),
                has_activity=(monthly_flows[m]["buy"] > 0 or monthly_flows[m]["sell"] > 0),
            )
            for m in month_keys
        ]

        # Window the daily price line to the SAME trailing-365-day cutoff as the
        # bars. The raw daily series spans ~2 years (sized for the hedge-fund
        # chart, which keeps the full series); stretched over 13-month bars it
        # would sit each bar under the wrong date — misreading "did insiders sell
        # into strength or weakness?". Monthly price_data is already windowed via
        # _build_price_data(month_keys), so it's left as-is.
        windowed_daily = [
            dp for dp in (daily_prices or []) if dp.date >= cutoff_str
        ]

        return SmartMoneyDataSchema(
            tab="Insider",
            price_data=self._build_price_data(monthly_prices, month_keys),
            daily_prices=windowed_daily,
            flow_data=flow_data,
            # A row with no value is an unknown amount that could flip the dollar verdict, so
            # the badge falls back to the share bars rather than judging a partial sum.
            summary=self._build_summary(
                flow_data,
                usd_buy_millions=None if unpriced_rows else usd_buy_millions,
                usd_sell_millions=None if unpriced_rows else usd_sell_millions,
                usd_estimated=estimated_rows > 0,
                share_digits=6 if unpriced_rows else 2,
            ),
        )

    # ── Hedge Fund Smart Money Tab (quarterly, incremental DB) ────

    @staticmethod
    def _generate_quarter_keys(count: int = 8) -> List[Tuple[int, int]]:
        """Return the last *count* (year, quarter) pairs, oldest-first.

        Starts from the most recently *fully-filed* quarter — 13F reports are due
        45 days after quarter-end, so the quarter that merely ENDED most recently
        is still half-empty and its aggregate reads as a mass exodus (see
        ``latest_filed_13f_quarter``). E.g. on 2026-07-23 the newest settled
        quarter is Q1'26, so 8 quarters → Q2'24 … Q1'26.
        """
        cur_year, cur_q = latest_filed_13f_quarter()

        pairs: List[Tuple[int, int]] = []
        y, q = cur_year, cur_q
        for _ in range(count):
            pairs.append((y, q))
            q -= 1
            if q == 0:
                q = 4
                y -= 1
        pairs.reverse()  # oldest-first
        return pairs

    @staticmethod
    def _quarter_label(year: int, quarter: int) -> str:
        """Format a quarter as a chart label, e.g. ``Q3\\n'25``."""
        return f"Q{quarter}\n'{year % 100:02d}"

    @staticmethod
    def _net_sides(net: float) -> Tuple[float, float]:
        """A net change as (buy side, sell side): all of it on one side, 0 on the other.

        13F filings show positions at the quarter's end, never the purchases and sales between
        them, so the NET is all that is known. Until 2026-12-28 a gross split was estimated from
        the number of buyers and sellers and drawn as shares bought and sold; it came out near
        3:2 for almost every company."""
        if not math.isfinite(net):
            return 0.0, 0.0
        return round(max(0.0, net), 4), round(max(0.0, -net), 4)

    @staticmethod
    def _compute_quarter_flow(
        data: Dict[str, Any],
        split_ratio: float = 1.0,
    ) -> Tuple[float, float, float, int, int]:
        """Pure per-quarter flow math, in MILLIONS OF SHARES.

        Returns ``(buy_shares_m, sell_shares_m, net_shares_m, buyers, sellers)``.

        The net is the real net 13F share change from the positions-summary —
        the ONE institutional-flow figure FMP reports completely — in millions
        of shares, as filed. We use shares, not dollars: dollar values are
        distorted by price drift, while share counts compare across quarters
        once a later split is restated (``_build_hedge_fund_smart_money`` does).

        ``split_ratio`` corrects a stock split that took effect DURING this
        quarter. FMP reports raw (unadjusted) 13F counts, so ``lastNumberOf13F
        shares`` is pre-split while ``numberOf13Fshares`` is post-split, making
        the raw ``numberOf13FsharesChange`` mostly the split (e.g. NVDA Q2'24 =
        +14.2B from the 10:1, not buying). We restate last quarter onto the
        post-split basis: ``net = cur - last*ratio``. Default ``1.0`` = no split
        = identical to the raw change. (See ``_quarter_split_ratios``.)

        Only the net is measured — 13F discloses end-of-quarter positions, not
        transactions — so buy or sell carries the whole net and the other side is 0
        (``_net_sides``).
        """
        # _safe_int / _safe_float reject NaN/Inf/None: int(NaN) raises, and a
        # non-finite net share change both 500s the response (allow_nan=False)
        # AND fails the hedge_fund_quarters numeric column + buy_volume>=0 CHECK
        # on upsert.
        # Clamp counts to >= 0: FMP occasionally emits a negative position count
        # (data artifact); a negative buyers_count/sellers_count violates the
        # hedge_fund_quarters CHECK, and _save_quarters upserts the whole 8-row
        # batch atomically — one bad row would block ALL quarters from caching.
        buyers = max(
            0,
            _safe_int(data.get("newPositions"))
            + _safe_int(data.get("increasedPositions")),
        )
        sellers = max(
            0,
            _safe_int(data.get("closedPositions"))
            + _safe_int(data.get("reducedPositions")),
        )
        net_shares = _safe_float(data, "numberOf13FsharesChange", 0.0)
        if split_ratio and split_ratio != 1.0:
            cur = _safe_float(data, "numberOf13Fshares", 0.0)
            last_raw = data.get("lastNumberOf13Fshares")
            last = _safe_float(data, "lastNumberOf13Fshares", 0.0) if last_raw is not None else (cur - net_shares)
            if last > 0:
                ratio_obs = cur / last
                # Clean split signature: the count moved by ~the split ratio, so
                # last is pre-split and cur is post-split → restate onto the
                # post-split basis. (NVDA 10:1 etc.)
                if abs(ratio_obs - split_ratio) <= 0.15 * split_ratio:
                    net_shares = cur - last * split_ratio
                # Ambiguous zone: the count clearly jumped TOWARD the split
                # (closer to the ratio than to 1.0) but a large concurrent real
                # position change means the raw net is an inseparable mix of
                # split + real flow. Showing it raw fabricates a wrong-sign bar
                # (e.g. a 2:1 split while institutions trimmed 20% reads as a
                # huge BUY). We can't cleanly separate the two → suppress the flow
                # (keep the real holder counts), matching the magnitude guard's
                # "render no bar, not garbage" philosophy.
                #
                # DIRECTION MATTERS. The midpoint (1+ratio)/2 only separates
                # "jumped toward the split" from "did not move" when the split
                # INFLATES the count (forward split, ratio > 1). For a REVERSE
                # split (1:10 → ratio 0.1) the count SHRINKS, so the test flips:
                # a normal quarter sitting at ratio_obs ≈ 1.0 is >= the 0.55
                # midpoint and was being suppressed, silently zeroing real 13F
                # flow for every quarter containing a reverse split.
                elif (
                    ratio_obs >= (1.0 + split_ratio) / 2.0
                    if split_ratio > 1.0
                    else ratio_obs <= (1.0 + split_ratio) / 2.0
                ):
                    return 0.0, 0.0, 0.0, buyers, sellers
                # else: the count did NOT jump toward the split (ratio_obs ≈ 1.0)
                # → a spinoff / ADR-ratio change / already-adjusted count that
                # FMP's /splits mislabels as a split. Keep the raw net.
        net_shares_m = net_shares / 1_000_000
        # Magnitude safety guard: a quarterly net change can't plausibly exceed
        # ~half the institutional shares HELD. Anything at/above that is a
        # corporate action / data artifact (reverse-split micro-caps, mergers
        # like SIRI) — not real flow. Suppress it (zero flow, keep the real
        # holder counts) so the chart renders NO bar for that quarter.
        total_m = _safe_float(data, "numberOf13Fshares", 0.0) / 1_000_000
        if total_m > 0 and abs(net_shares_m) >= 0.5 * total_m:
            return 0.0, 0.0, 0.0, buyers, sellers
        net_m = round(net_shares_m, 2)
        buy_m, sell_m = HoldersService._net_sides(net_m)
        return buy_m, sell_m, net_m, buyers, sellers

    @staticmethod
    def _quarter_split_ratios(
        splits: Optional[List[Dict[str, Any]]],
        pairs: List[Tuple[int, int]],
    ) -> Dict[Tuple[int, int], float]:
        """Map each (year, quarter) → product of stock-split ratios that took
        effect DURING that quarter (prev quarter-end < split date <= quarter-end).

        A split inflates the prior quarter's reported 13F share count, so the
        split quarter's net must restate last quarter onto the post-split basis
        (see ``_compute_quarter_flow``). FMP ``/splits`` rows carry ``date`` +
        ``numerator``/``denominator`` (e.g. 10/1 = 10:1). Quarters with no split
        map to ``1.0``.
        """
        events: List[Tuple[str, float]] = []
        for s in splits or []:
            d = str(s.get("date") or "")[:10]
            num = s.get("numerator")
            den = s.get("denominator")
            if d and num and den:
                try:
                    ratio = float(num) / float(den)
                except (ValueError, ZeroDivisionError, TypeError):
                    continue
                # Drop non-finite ratios (NaN/Inf tokens) — a NaN split ratio
                # would silently disable the split restatement further down.
                if math.isfinite(ratio) and ratio > 0:
                    events.append((d, ratio))
        _Q_END = {1: "-03-31", 2: "-06-30", 3: "-09-30", 4: "-12-31"}
        out: Dict[Tuple[int, int], float] = {}
        for (y, q) in pairs:
            qend = f"{y}{_Q_END[q]}"
            pend = f"{y - 1}-12-31" if q == 1 else f"{y}{_Q_END[q - 1]}"
            ratio = 1.0
            for sdate, sr in events:
                if pend < sdate <= qend:
                    ratio *= sr
            out[(y, q)] = ratio
        return out

    # ── DB helpers for hedge_fund_quarters ──────────────────────

    def _load_existing_quarters(
        self, ticker: str, pairs: List[Tuple[int, int]]
    ) -> Dict[Tuple[int, int], Dict[str, Any]]:
        """Read already-computed quarters from Supabase."""
        try:
            years = list({y for y, _ in pairs})
            rows = (
                self.supabase.table("hedge_fund_quarters")
                .select("*")
                .eq("ticker", ticker)
                .in_("year", years)
                .execute()
            )
            target_set = {tuple(p) for p in pairs}
            result: Dict[Tuple[int, int], Dict[str, Any]] = {}
            for r in rows.data or []:
                key = (r["year"], r["quarter"])
                if key not in target_set:
                    continue
                # Skip rows that need re-computation:
                # 1) Truly empty rows (no flow AND no holders) — recompute.
                #    A magnitude-suppressed quarter (see _compute_quarter_flow)
                #    has zero flow but REAL buyer/seller counts; KEEP it so it
                #    isn't refetched forever — the chart just renders no bar.
                # (A row with one side 0 is the normal row, and the estimated split of rows
                # stored before 2026-12-28 needs no refetch: the builder reads `net_flow`.)
                bv = r.get("buy_volume", 0) or 0
                sv = r.get("sell_volume", 0) or 0
                nf = r.get("net_flow", 0) or 0
                bc = r.get("buyers_count", 0) or 0
                sc = r.get("sellers_count", 0) or 0
                if bv == 0 and sv == 0 and nf == 0 and bc == 0 and sc == 0:
                    continue
                # 2) Legacy DOLLAR rows (computed before the shares switch):
                #    flow is now stored in millions of SHARES, so the old dollar
                #    values are the wrong unit — recompute.
                ca = r.get("computed_at")
                try:
                    ca_dt = datetime.fromisoformat(str(ca).replace("Z", "+00:00"))
                    if ca_dt < _HFQ_SHARES_FLOOR:
                        continue
                except (ValueError, TypeError, AttributeError):
                    continue  # missing/unparseable timestamp → recompute to be safe
                result[key] = r
            return result
        except Exception as e:
            logger.warning(f"hedge_fund_quarters read failed for {ticker}: {e}")
            return {}

    def _save_quarters(
        self, ticker: str, rows: List[Dict[str, Any]]
    ) -> None:
        """Upsert computed quarter rows into Supabase."""
        if not rows:
            return
        # Stamp computed_at before upsert: Postgres DEFAULT now() only fires on
        # INSERT, so an upsert-UPDATE of an existing (ticker, year, quarter) row
        # would keep its OLD computed_at — leaving it permanently below
        # _HFQ_SHARES_FLOOR, so _load_existing_quarters treats it as stale and
        # every holders build re-fetches all 8 quarters from FMP. setdefault lets
        # a caller (e.g. the bulk hydrator) pass an explicit stamp.
        now_iso = datetime.now(timezone.utc).isoformat()
        for r in rows:
            r.setdefault("computed_at", now_iso)
        try:
            self.supabase.table("hedge_fund_quarters").upsert(
                rows, on_conflict="ticker,year,quarter"
            ).execute()
            logger.info(
                f"hedge_fund_quarters: upserted {len(rows)} rows for {ticker}"
            )
        except Exception as e:
            logger.warning(f"hedge_fund_quarters upsert failed for {ticker}: {e}")

    # ── Main builder ───────────────────────────────────────────

    @staticmethod
    def _quarter_end_prices(
        daily_prices: Optional[List[DailyPricePointSchema]],
    ) -> Dict[Tuple[int, int], float]:
        """Extract the last closing price per quarter from daily price data."""
        qtr_prices: Dict[Tuple[int, int], float] = {}
        if not daily_prices:
            return qtr_prices
        for dp in daily_prices:
            try:
                m = int(dp.date[5:7])
                y = int(dp.date[:4])
            except (IndexError, ValueError):
                continue
            q = (m - 1) // 3 + 1
            qtr_prices[(y, q)] = dp.price  # last wins (sorted oldest-first)
        return qtr_prices

    @staticmethod
    def _first_bar_after(
        daily_prices: Optional[List[DailyPricePointSchema]],
        day: Any,
    ) -> Optional[str]:
        """The stock's first bar (ISO date) when EVERY bar in ``daily_prices`` is after ``day``.

        ``None`` = not proven: no bars, a bar on or before ``day``, an unparseable ``day``,
        or ANY bar whose date does not parse (that unreadable bar could be the one inside the
        window, so it never gets skipped). Order-independent: the earliest bar is found, never
        assumed to be ``daily_prices[0]``. Used in `_build_hedge_fund_smart_money`, to tell a NEW
        LISTING from a failed split lookup and to leave out the quarters before it.
        """
        try:
            cutoff = date.fromisoformat(str(day)[:10])
        except (TypeError, ValueError):
            return None
        first: Optional[date] = None
        for dp in daily_prices or []:
            raw = getattr(dp, "date", None)
            if not isinstance(raw, str):
                return None
            try:
                bar = date.fromisoformat(raw[:10])
            except ValueError:
                return None
            if first is None or bar < first:
                first = bar
        if first is None or first <= cutoff:
            return None
        return first.isoformat()

    @classmethod
    def _no_split_to_miss(
        cls, daily_prices: Optional[List[DailyPricePointSchema]], last_day: str,
    ) -> bool:
        """Whether the stock had at most one day of trading up to ``last_day``: a split needs a day
        before it, and with one bar the look-up for one answers None on every build. It began after
        that day, or on it (Palantir on 2020-09-30, the last session of a quarter)."""
        return any(cls._first_bar_after(bars, last_day)
                   for bars in (daily_prices, (daily_prices or [])[1:]))

    async def _build_hedge_fund_smart_money(
        self,
        ticker: str,
        daily_prices: Optional[List[DailyPricePointSchema]] = None,
        degraded: Optional[List[str]] = None,
    ) -> SmartMoneyDataSchema:
        """Build hedge fund smart money with incremental quarterly DB store.

        ``degraded`` (the Holders build's list, as `_issuer_cik` takes it): gets
        `INST_FLOW_QUARTER_FAILED` when a quarter's read failed TRANSIENTLY with no stored row
        to fall back on, and `INST_FLOW_SPLITS_FAILED` when the split lookup withheld the
        missing quarters — either quarter reads as zero in the 2-year net (which can flip its
        sign), so the build must not be pinned for 24 h (2026-12-21 deep check). "FMP has no
        row" (a quarter before the IPO) is an answer, not a failure: nothing is added. Nor
        is a split lookup that found no bars because the stock FIRST TRADED after the split
        window (an IPO / spin-off / de-SPAC listed after the newest target quarter, proven by
        this build's own ``daily_prices``): there is no split to restate and no 13F quarter
        to read, so the quarters render as no-activity and the build stays storable
        (2026-12-22 final review — the degrade had fired on every build of such a stock).

        NAMING: "hedge fund" / ``hedge_fund_*`` / the ``hedge_fund_quarters`` table
        here = FMP 13F institutional-ownership data. The UI labels it "Institutions"
        (iOS SmartMoneyTab.hedgeFunds = "Institutions"), not "Hedge Funds".

        Flow is expressed in MILLIONS OF SHARES (not dollars): the net is
        ``numberOf13FsharesChange`` straight from the positions-summary — the
        real net 13F share change, stored as filed and restated here to the
        newest quarter's shares when the company split since (dollar values
        would be distorted by price drift). A quarter's buy OR sell side carries
        that net (``_net_sides``): 13F reports positions, not transactions, so
        what was bought and sold in between is not known.

        1. Determine the 8 target quarters (last 2 years).
        2. Load already-computed rows from ``hedge_fund_quarters``.
        3. Fetch only missing quarters from FMP (parallel).
        4. Compute buy/sell volumes and persist new rows.
        5. Return 8 quarterly flow-data points.
        """
        target_pairs = self._generate_quarter_keys(8)

        # 1. Load existing rows from DB
        existing = await asyncio.to_thread(
            self._load_existing_quarters, ticker, target_pairs
        )

        # Drop the most recent (unsettled) quarters from the cache-hit set so
        # they are always recomputed from FMP and re-upserted. Without this, a
        # quarter cached early — when 13F filings were incomplete — stays frozen
        # at a bad value (e.g. an inflated price fallback) that dominates the
        # chart's shared y-axis and flattens every other quarter to ~0.
        volatile = set(target_pairs[-_REFRESH_RECENT_QUARTERS:])
        # Keep the persisted rows aside as a FALLBACK. Dropping them outright
        # meant a transient FMP failure on a volatile quarter (429 burst, 5xx)
        # left `existing` with no row at all → the loop below emitted 0.0/0.0
        # for that quarter. That is not just an understatement: the 2-year
        # `total_buy - total_sell` and therefore `is_positive` can FLIP SIGN,
        # inverting the "Institutional Activity" reading on the Overview
        # snapshot — which then pins the wrong value in its own 24h cache.
        stale_volatile = {k: v for k, v in existing.items() if k in volatile}
        existing = {k: v for k, v in existing.items() if k not in volatile}

        logger.info(
            f"Hedge fund quarters for {ticker}: "
            f"{len(existing)}/{len(target_pairs)} in DB "
            f"(forcing refresh of {sorted(volatile)})"
        )

        # 2. Identify missing quarters
        missing = [p for p in target_pairs if p not in existing]

        # 3. Fetch missing from FMP in parallel
        new_rows: List[Dict[str, Any]] = []
        split_ratios: Dict[Tuple[int, int], float] = {}
        no_counts: Set[Tuple[int, int]] = set()
        if missing:
            # Split ratios for the quarters we're (re)computing, so a split
            # quarter's raw 13F change isn't mistaken for buying (see
            # _compute_quarter_flow).
            #
            # Derived from entitled price series (`/splits` is 402). ONE merged window
            # over all eight quarters rather than one fetch each — the data is a
            # single contiguous series, and `window_for_quarters` also backs the start off
            # the quarter boundary so a split on a quarter's first trading day is not
            # missed when that boundary falls on a weekend. The stored quarters are in it
            # because their buyer / seller counts cannot be used across a split (below).
            _win = window_for_quarters(target_pairs)
            split_rows = (
                await corporate_actions_source(self).get_split_rows(ticker, *_win)
                if _win else []
            )
            # A NEW LISTING is not a failed lookup (2026-12-22 final review). A stock that
            # first traded after the window's last day has fewer than two bars in it, so
            # `get_split_rows` answers None ("could not look") on EVERY build until the next
            # 13F quarter settles past the listing — up to ~4.5 months in which the Holders
            # build was never stored, the Overview ownership card printed "—" and was never
            # cached, and the overview stayed `incomplete`. Proven only by this build's own
            # non-empty price series (every bar parses and the earliest is after the window):
            # an empty or unreadable series, or a second bar inside the window, keeps FAIL CLOSED.
            _listed_on = (
                HoldersService._first_bar_after(daily_prices, _win[1])
                if split_rows is None and _win else None
            )
            if _listed_on is not None:
                # Every missing quarter ended before the listing: no split to restate, no 13F
                # position to read. The quarters stay withheld (no-activity, as before the
                # degrade existed), nothing is persisted, no FMP quarter read is spent, and
                # the build is NOT marked degraded.
                logger.info(
                    "hedge_fund_quarters: [new_listing] %s first traded %s, after the split "
                    "window %s — no split to restate; %d missing quarter(s) (%s) ended before "
                    "the listing and are shown as no-activity; build NOT degraded",
                    ticker, _listed_on, _win, len(missing),
                    ", ".join(f"{y}Q{q}" for y, q in missing),
                )
                missing = []
            elif split_rows is None and self._no_split_to_miss(daily_prices, _win[1]):
                # It began on the window's last session: nothing to restate, and its first quarter
                # has 13F positions to read like any other.
                logger.info("hedge_fund_quarters: [new_listing] %s first traded on the last "
                            "session of the split window %s", ticker, _win)
            elif split_rows is None:
                # FAIL CLOSED. `None` is "could not look" (see `get_split_rows`), and
                # `or []` turned it into ratio 1.0 for every quarter — so a 10:1 split
                # quarter booked institutions as buyers of ~9x their position, and the
                # row was PERSISTED and reused as `existing` on every later call. The
                # quarters are withheld from this response instead (they render as
                # no-activity), nothing is written, and the next call re-derives.
                logger.warning(
                    "hedge_fund_quarters: split lookup FAILED for %s over %s — %d missing "
                    "quarter(s) withheld (%s), not computed and not persisted; build "
                    "marked degraded (%s)",
                    ticker, _win, len(missing),
                    ", ".join(f"{y}Q{q}" for y, q in missing), INST_FLOW_SPLITS_FAILED,
                )
                # The withheld quarters read as zero in the 2-year net: the Holders build
                # that carries it must not be stored for 24 h either.
                if degraded is not None and INST_FLOW_SPLITS_FAILED not in degraded:
                    degraded.append(INST_FLOW_SPLITS_FAILED)
                missing = []
            split_ratios = HoldersService._quarter_split_ratios(split_rows or [], target_pairs)
            no_counts = await self._quarters_without_counts(
                ticker, _win, split_rows, split_ratios, target_pairs)
            # STRICT reads: a 429 / 5xx RAISES (instead of reading as "FMP has no row"), so a
            # lost quarter is told apart from a quarter with no 13F data at all.
            fmp_results = await asyncio.gather(
                *[
                    self.fmp.get_institutional_ownership_for_quarter(
                        ticker, y, q, strict=True
                    )
                    for y, q in missing
                ],
                return_exceptions=True,
            )
            lost_quarters: List[str] = []
            for (y, q), data in zip(missing, fmp_results):
                if isinstance(data, BaseException) and not isinstance(data, Exception):
                    # A cancelled read (CancelledError is a BaseException): never folded into
                    # a quarter — the cancellation is the caller's.
                    raise data
                if isinstance(data, Exception):
                    fallback = stale_volatile.get((y, q))
                    if fallback is not None:
                        logger.warning(
                            "hedge_fund_quarters: FMP read FAILED for %s %sQ%s (%s: %s) — "
                            "reusing the persisted row (computed_at=%s)",
                            ticker, y, q, type(data).__name__, data,
                            fallback.get("computed_at"),
                        )
                        existing[(y, q)] = fallback
                    else:
                        logger.warning(
                            "hedge_fund_quarters: FMP read FAILED for %s %sQ%s (%s: %s) and "
                            "no stored row — the quarter is missing from the 2-year net",
                            ticker, y, q, type(data).__name__, data,
                        )
                        lost_quarters.append(f"{y}Q{q}")
                    continue
                if data is None:
                    # FMP gave us nothing for this quarter. If we deliberately
                    # dropped a persisted row to force-refresh it, restore that
                    # row rather than rendering a fabricated zero-flow quarter.
                    fallback = stale_volatile.get((y, q))
                    if fallback is not None:
                        logger.warning(
                            "hedge_fund_quarters: FMP refresh returned nothing for "
                            "%s %sQ%s — reusing the persisted row (computed_at=%s) "
                            "instead of emitting a zero quarter",
                            ticker, y, q, fallback.get("computed_at"),
                        )
                        existing[(y, q)] = fallback
                    continue

                buy_m, sell_m, net_m, buyers, sellers = (
                    self._compute_quarter_flow(data, split_ratios.get((y, q), 1.0))
                )
                row = {
                    "ticker": ticker,
                    "year": y,
                    "quarter": q,
                    "quarter_date": (data.get("date") or "")[:10],
                    "buy_volume": buy_m,
                    "sell_volume": sell_m,
                    "net_flow": net_m,
                    "buyers_count": buyers,
                    "sellers_count": sellers,
                }
                new_rows.append(row)
                existing[(y, q)] = row

            if lost_quarters:
                logger.warning(
                    "hedge_fund_quarters: %s lost %d quarter(s) to a transient failure (%s) — "
                    "the 2-year Institutions net is partial; build marked degraded (%s)",
                    ticker, len(lost_quarters), ", ".join(lost_quarters),
                    INST_FLOW_QUARTER_FAILED,
                )
                if degraded is not None and INST_FLOW_QUARTER_FAILED not in degraded:
                    degraded.append(INST_FLOW_QUARTER_FAILED)

        # 4. Persist new rows in background
        if new_rows:
            # Strong ref — see _background_tasks.
            task = asyncio.ensure_future(
                asyncio.to_thread(self._save_quarters, ticker, new_rows)
            )
            _background_tasks.add(task)
            task.add_done_callback(_background_tasks.discard)

        # 5. Build flow_data from all quarters (oldest-first)
        flow_data: List[SmartMoneyFlowDataPointSchema] = []
        total_buy = 0.0
        total_sell = 0.0
        # The stored quarters are as filed, each in the shares of its own time. A split changes
        # the count of every quarter BEFORE it, so all eight are drawn and added in the newest
        # quarter's shares (the split's own quarter is: `_compute_quarter_flow`). Netflix's
        # 10-for-1 read "233M sold in two years" where it was 406M (2026-12-30).
        later, to_newest = 1.0, {}
        for pair in reversed(target_pairs):
            to_newest[pair] = later
            later *= split_ratios.get(pair, 1.0)

        # Prices that begin well after the start asked for: this stock did not trade before that
        # day. A quarter that ended earlier is about another one (Wolfspeed's old shares, replaced
        # on 2025-09-29, took 13M off the new stock's total; AKTS was Akoustis before it was
        # Aktis), so it is no data, as before an IPO.
        began = self._first_bar_after(daily_prices, (
            datetime.now(timezone.utc) - timedelta(days=_PRICE_HISTORY_DAYS - 14)).date())

        for y, q in target_pairs:
            label = self._quarter_label(y, q)
            row = existing.get((y, q))
            if began and effective_window_for_quarter(y, q)[1] < began:
                row = None
            if row:
                # Everything drawn comes from the net: rows stored before 2026-12-28 still
                # carry the estimated split in buy_volume / sell_volume (their difference is
                # the net, for a row older than the net_flow column).
                nf_raw = row.get("net_flow")
                nf = float(nf_raw) if nf_raw is not None else round(
                    float(row.get("buy_volume") or 0) - float(row.get("sell_volume") or 0), 2)
                # Four decimals (100 shares): after a 1-for-20 a stored 10,000 shares are 500.
                nf = round(nf * to_newest[(y, q)], 4)
                bv, sv = self._net_sides(nf)
                bc_raw = row.get("buyers_count")
                sc_raw = row.get("sellers_count")
                bc = int(bc_raw) if bc_raw is not None else None
                sc = int(sc_raw) if sc_raw is not None else None
                if (y, q) in no_counts:
                    bc = sc = None
            else:
                bv, sv, nf, bc, sc = 0.0, 0.0, 0.0, None, None
            total_buy += bv
            total_sell += sv
            flow_data.append(SmartMoneyFlowDataPointSchema(
                month=label,
                buy_volume=bv,
                sell_volume=sv,
                has_activity=(bv > 0 or sv > 0),
                net_flow=nf,
                buyers_count=bc,
                sellers_count=sc,
            ))

        net = round(total_buy - total_sell, 4)
        summary = SmartMoneyFlowSummarySchema(
            total_net_flow=net,
            total_buy=round(total_buy, 4),
            total_sell=round(total_sell, 4),
            is_positive=net >= 0,
            period_description="2-Year",
        )

        # 6. Build quarterly price data from daily prices
        price_data = self._build_quarterly_price_data(daily_prices, target_pairs)

        return SmartMoneyDataSchema(
            tab="Institutions",
            price_data=price_data,
            daily_prices=daily_prices or [],
            flow_data=flow_data,
            summary=summary,
        )

    async def _quarters_without_counts(
        self,
        ticker: str,
        window: Optional[Tuple[str, str]],
        split_rows: Optional[List[Dict[str, Any]]],
        split_ratios: Dict[Tuple[int, int], float],
        pairs: List[Tuple[int, int]],
    ) -> Set[Tuple[int, int]]:
        """The quarters whose "added" / "trimmed" counts say nothing, by the activity card's rule.

        FMP counts who holds more shares than a quarter earlier: across a split that is nearly
        everybody (KLAC 10:1: 3,012 added / 127 trimmed), and so it is across a 5% stock dividend
        or another adjustment nobody could name. A look-up that failed vouches for no quarter."""
        if split_rows is None:
            return set(pairs)
        without = {pair for pair in pairs if split_ratios.get(pair, 1.0) != 1.0}
        if window is None:
            return without
        try:
            # The split look-up's own window, so it is answered from its cache.
            unnamed = await corporate_actions_source(
                self).unclassified_adjustment_dates_or_none(ticker, *window)
        except Exception as exc:  # noqa: BLE001 — "could not check" is never "nothing happened"
            logger.warning("hedge_fund_quarters: %s: unnamed share adjustments could not be read "
                           "(%s: %s)", ticker, type(exc).__name__, exc)
            unnamed = None
        if unnamed is None:
            logger.warning("hedge_fund_quarters: %s: no counts for any quarter", ticker)
            return set(pairs)
        for y, q in pairs:
            start, end = effective_window_for_quarter(y, q)
            if any(start < day <= end for day in unnamed):
                without.add((y, q))
        return without

    @staticmethod
    def _build_quarterly_price_data(
        daily_prices: Optional[List[DailyPricePointSchema]],
        quarter_pairs: List[Tuple[int, int]],
    ) -> List[StockPriceDataPointSchema]:
        """Pick the last closing price of each quarter for the price overlay."""
        if not daily_prices:
            return []

        # Index daily prices by (year, quarter)
        qtr_prices: Dict[Tuple[int, int], float] = {}
        for dp in daily_prices:
            try:
                m = int(dp.date[5:7])
                y = int(dp.date[:4])
            except (IndexError, ValueError):
                continue
            q = (m - 1) // 3 + 1
            qtr_prices[(y, q)] = dp.price  # last wins (sorted oldest-first)

        result: List[StockPriceDataPointSchema] = []
        last_known = 0.0
        for y, q in quarter_pairs:
            label = f"Q{q}\n'{y % 100:02d}"
            price = qtr_prices.get((y, q), 0.0)
            if price > 0:
                last_known = price
            else:
                price = last_known
            result.append(StockPriceDataPointSchema(month=label, price=round(price, 2)))
        return result

    # ── Congress Smart Money Tab ──────────────────────────────────

    @staticmethod
    def _dedup_congress_trades(
        primary: List[Dict[str, Any]],
        secondary: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Merge two trade lists, deduplicating by key fields.

        The key must be narrow enough to collapse the SAME disclosure arriving
        from both the symbol-filtered ``*-disclosure`` feed and the global
        ``*-latest`` feed, but wide enough not to swallow genuinely DISTINCT
        disclosures. ``owner`` and ``assetDescription`` are load-bearing for the
        latter: one member routinely files several same-day, same-bucket rows —
        e.g. NVDA 2026-06-26 Cleo Fields "Purchase / $1,001 - $15,000" appears as
        "NVIDIA Corporation", "NVIDIA Corporation (1)" and "NVIDIA Corporation (2)"
        — and separate Self / Spouse accounts file identical rows. Without those
        two fields all of them collapsed to one, halving-or-worse the congress
        buy/sell totals, the monthly bar heights, AND the report's Hidden Market
        Signals summary (which reuses this data verbatim).

        Both feeds originate from the same FMP dataset, so the added fields are
        spelled identically across them and cross-feed dedup still works.
        """
        def _norm(value: Any) -> str:
            return re.sub(r"\s+", " ", str(value or "")).strip().lower()

        seen: set = set()
        result: List[Dict[str, Any]] = []
        for trade in primary + secondary:
            # Normalize type to base form: "Sale (Full)" / "Sale (Partial)" → "sale"
            # FMP returns each trade twice with different type variants.
            base_type = _norm(trade.get("type")).split("(")[0].strip()
            key = (
                _norm(trade.get("transactionDate")),
                _norm(trade.get("firstName") or trade.get("first_name")),
                _norm(trade.get("lastName") or trade.get("last_name")),
                base_type,
                _norm(trade.get("amount")),
                _norm(trade.get("owner")),
                _norm(trade.get("assetDescription")),
            )
            if key not in seen:
                seen.add(key)
                result.append(trade)
        return result

    @staticmethod
    def _parse_congress_amount(amount_str: str) -> float:
        """Congressional amount range → midpoint in MILLIONS.

        Thin adapter over the shared dollar-returning helper so this service
        and ``whale_service`` never disagree on the same range.
        """
        return parse_congress_amount_dollars(amount_str) / 1_000_000

    @staticmethod
    def _parse_congress_amount_max(amount_str: str) -> float:
        """Parse FMP congressional amount range to MAX value in millions.

        Used for sorting — users care about the maximum potential exposure.
        """
        if not amount_str:
            return 0.0

        # str-coerce first: FMP occasionally returns `amount` as a NUMBER rather
        # than a range string, and `int.replace` raises AttributeError → the
        # endpoint's bare `except Exception` 502s the whole Holders tab. The
        # midpoint twin (parse_congress_amount_dollars in _whale_common) already
        # coerces; this one did not.
        clean = str(amount_str).replace("$", "").replace(",", "").strip()

        if " - " in clean:
            parts = clean.split(" - ")
            try:
                high = float(parts[1].strip())
                if math.isfinite(high):
                    return high / 1_000_000
            except (ValueError, IndexError):
                pass

        if clean.lower().startswith("over "):
            try:
                base = float(clean[5:].strip())
            except ValueError:
                base = float("nan")
            # Open-ended "Over $X" has no upper bound. The midpoint helper models
            # it as base*1.5 (parse_congress_amount_dollars), so the MAX must be
            # AT LEAST that — otherwise amount_range_max_millions < change_in_millions
            # on the same trade (an impossible "max below the representative value")
            # and the client's sort-by-max ranks a huge open-ended disclosure BELOW
            # a bounded one. Mirror the midpoint's 1.5x so max >= midpoint.
            if math.isfinite(base):
                return (base * 1.5) / 1_000_000

        try:
            v = float(clean)
            if math.isfinite(v):
                return v / 1_000_000
        except ValueError:
            pass
        return 0.0

    def _build_congress_smart_money(
        self,
        senate_trades: List[Dict[str, Any]],
        house_trades: List[Dict[str, Any]],
        monthly_prices: Dict[str, float],
        daily_prices: Optional[List[DailyPricePointSchema]] = None,
        congress_days: Optional[Tuple[str, str]] = None,
    ) -> SmartMoneyDataSchema:
        """Build congress smart money from senate + house latest trades.

        The trailing 365 days of the summary card (`congress_window`), so the bars and the card
        add up the same trades. Those days touch up to 13 calendar months, hence 13 bars (the
        oldest one partial), exactly as in `_build_insider_smart_money`."""
        window_start, window_end = congress_days or congress_window()
        month_keys = self._generate_month_keys(13, datetime.strptime(window_end, "%Y-%m-%d"))
        monthly_flows: Dict[str, Dict[str, float]] = {
            m: {"buy": 0.0, "sell": 0.0} for m in month_keys
        }

        all_trades = senate_trades + house_trades
        for trade in all_trades:
            tx_date = (trade.get("transactionDate") or "")[:10]
            tx_type = (trade.get("type") or "").lower()
            amount_str = trade.get("amount", "")
            amount_millions = round(self._parse_congress_amount(amount_str), 4)  # as the list keeps it

            if amount_millions <= 0 or not in_congress_window(tx_date, window_start, window_end):
                continue

            m_key = f"{tx_date[5:7]}/{tx_date[:4]}"
            if m_key not in monthly_flows:
                continue

            # "exchange" deliberately excluded — see _build_congress_activities.
            # The two predicates MUST stay in lockstep or the chart bars and the
            # summary card describe different trade sets.
            if "purchase" in tx_type or "buy" in tx_type:
                monthly_flows[m_key]["buy"] += amount_millions
            elif "sale" in tx_type or "sell" in tx_type:
                monthly_flows[m_key]["sell"] += amount_millions

        flow_data = [
            SmartMoneyFlowDataPointSchema(
                month=m,
                buy_volume=round(monthly_flows[m]["buy"], 6),
                sell_volume=round(monthly_flows[m]["sell"], 6),
                has_activity=(monthly_flows[m]["buy"] > 0 or monthly_flows[m]["sell"] > 0),
            )
            for m in month_keys
        ]

        # Window the daily price line to the SAME span as the bars. The raw daily
        # series spans ~2 years (sized for the hedge-fund chart, which keeps the
        # full series); stretched over 13 monthly bars it would sit each bar under
        # the wrong date — misreading "did Congress buy into strength or
        # weakness?". The left edge is the first day of the OLDEST of the 13 months,
        # not `window_start`: every bar is one whole month wide, so a line that
        # starts late in a month ran up to 30 days ahead of the bars. Monthly
        # price_data is already windowed via _build_price_data(month_keys).
        o_month, o_year = month_keys[0].split("/")  # "MM/YYYY"
        first_bar_day = f"{o_year}-{o_month}-01"
        windowed_daily = [
            dp for dp in (daily_prices or []) if dp.date >= first_bar_day
        ]

        return SmartMoneyDataSchema(
            tab="Congress",
            price_data=self._build_price_data(monthly_prices, month_keys),
            daily_prices=windowed_daily,
            flow_data=flow_data,
            summary=self._build_summary(flow_data, share_digits=6, plain_net=True),
        )


# ── Singleton accessor ────────────────────────────────────────────

_service: Optional[HoldersService] = None


def get_holders_service() -> HoldersService:
    global _service
    if _service is None:
        _service = HoldersService()
    return _service
