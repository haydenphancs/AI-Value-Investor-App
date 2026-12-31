"""
Signals Service — builds the Home "App-Exclusive Signals" section
(``HomeDashboardView``): four "signals you won't find on free trackers" cards.

  • Congressional Buys   — most-bought tickers on Capitol Hill (distinct MEMBERS
                           who bought), windowed on the DISCLOSURE date (filings
                           lag 30–45 days, so "this week" = what was just filed).
                           Source: FMP ``senate-latest`` + ``house-latest``.
  • Whale Accumulation   — tickers the 13F whale registry ADDED SHARES of in each
                           fund's latest filing (a BOUGHT New/Increased trade, share
                           count × implied price — never a weight that rose with the
                           price). Distinct FUNDS, deduped by CIK (the registry
                           double-lists a person and their fund on ONE CIK). Source:
                           the daily-hydrated Supabase whale tables (no FMP calls).
  • Earnings Shockers    — biggest EPS beats/misses vs the Street (signed
                           surprise %). Source: FMP ``earnings-calendar``, ONE ET day
                           per call (a multi-day request is cut at 4,000 rows, newest
                           dates kept). A dropped/added-digit actual and a non-common
                           line (warrant / unit / right / preferred) never rank.
  • CEO Buys             — chief executives buying their OWN stock on the open
                           market (Form 4 P-Purchase, common stock), ranked by total
                           DOLLARS bought in the last 30 days of FILINGS (one CEO per
                           company, so a buyer count would be degenerate). Source:
                           FMP ``insider-trading/search`` with no symbol (market-wide,
                           fail-closed pager), gated like Earnings Shockers (NASDAQ/
                           NYSE/AMEX + $250M) plus a price-plausibility band.

Contract (mirrors the Daily Scanners): the backend emits only ranked DATA rows +
raw numbers; the iOS repository supplies the fixed per-card chrome and formats
the display strings. See ``schemas/home_dashboard.py`` (SignalRowResponse etc.).

Caching (CLAUDE.md invariant 4): the cards are rebuilt from source about TWICE A DAY
(owner decision 2026-10-15: a long-term-investor surface). Every stamp is the CONTENT's
age — when the build that produced it finished — never when a copy was last reloaded:
  • memory, fresh for ``_SIGNALS_MEM_TTL_SECONDS`` (12 h) of content age, + an
    ``_inflight`` dedup future (collapses concurrent cold builds into ONE fetch);
  • Supabase ``signals_cache`` Tier 2 (24 h expiry): carries ``computed_at``, so a restart
    or a second process reuses a row only while its content is younger than
    ``_SIGNALS_TIER2_REUSE_SECONDS`` (11.5 h). An older row is loaded as the fallback and
    the cards are REBUILT.
This service rides inside ``get_dashboard()``, and the Home warmer
(``HomeDashboardService.refresh_due_sections`` / ``warm_all``) refreshes it with
``get_signals(force=True)`` before the memory tier expires. Until 2026-10-15 a forced
refresh reloaded any unexpired Tier-2 row and stamped it "now", so the 40-min warm only
ever re-read the same row and the content really changed once a day (≈24 h 40 min).

Degradation (CLAUDE.md loud-failure rule): every branch degrades independently —
one source failing → that card is ``None`` (iOS omits it), the others still
render, the dashboard still returns 200. Nothing here ever raises to the caller
(``get_signals`` swallows to empty; ``get_signals_guarded`` also bounds latency).

A branch that FAILED (raised) is different from a branch that is honestly empty,
and the cache treats them differently (developer decision 2026-09-23): a build in
which any branch raised is kept in memory for only ``_SIGNALS_DEGRADED_TTL_SECONDS``
and is NEVER written to the 24 h Supabase tier. Tier 2 is read before any rebuild,
so a persisted partial build used to hide a transiently-failed card for up to a
day. So a branch reports failure by RAISING; ``None`` means "nothing qualified".

When a rebuild comes back degraded (or empty, or raises) while a GOOD payload is in memory
whose content is under ``_SIGNALS_STALE_SERVE_CEILING_SECONDS`` (24 h), that whole payload
is HELD instead (``_held_until``): served as-is, never mixed with the partial build, retried
every ``_SIGNALS_DEGRADED_TTL_SECONDS``. Only with no good copy that young does a degraded
build reach the screen (memory only, as above).
"""

import asyncio
import json
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, FrozenSet, List, NamedTuple, Optional, Set, Tuple

import re

from app.utils.postgrest_paging import fetch_all_rows
from app.utils.inflight import fail_shared_future
from app.utils.period_labels import _13F_FILING_LAG_DAYS, latest_filed_13f_quarter
from app.database import get_supabase
from app.integrations.fmp import (
    get_fmp_client,
    FMPClient,
    FMPNotEntitledException,
    FMPUnavailableException,
)
from app.services.earnings_service import _compute_surprise
from app.services._earnings_common import eps_digit_shift_suspect
from app.services.company_shares_service import get_company_shares_service
from app.services.earnings_window_service import et_date, fetch_calendar_days
# Reuse the dashboard's hardened primitives so signals fold class-share variants
# (BRK.B ↔ BRK-B) and reject NaN/Inf exactly like the scanners do. NOTE: the
# dashboard service must import THIS module function-locally to avoid a cycle.
from app.services.home_dashboard_service import (
    _canonical_symbol,
    _finite_float,
    _MOVERS_EXCHANGES,
)
from app.services._whale_common import (
    _parse_filing_period,
    parse_congress_amount_bounds,
    format_amount_range,
)
from app.services._whale_congress import _OLDEST_TRADE_YEAR
from app.services._insider_common import (
    ceo_role_label,
    classify_insider_transaction,
    drop_copied_filings,
    insider_reporter_key,
    is_ceo_role,
    is_common_stock,
    normalize_insider_name,
)
from app.schemas.home_dashboard import (
    SignalsGroupResponse,
    SignalGroupResponse,
    SignalRowResponse,
)
from app.schemas.signals_detail import (
    SignalTickerDetailResponse,
    SignalHolderResponse,
)
from pydantic import ValidationError
from app.services.price_service import price_source

logger = logging.getLogger(__name__)


# ── Config ─────────────────────────────────────────────────────────────
# Content cadence: about twice a day (owner decision 2026-10-15 — long-term investors). Every
# age below is CONTENT age (the build that produced the payload), never a reload time. The Home
# warmer refreshes at `home_dashboard_service._SIGNALS_REFRESH_AHEAD_SECONDS` (12 h − 20 min),
# and the order REUSE < REFRESH_AHEAD < MEM_TTL ≤ CEILING ≤ Tier-2 TTL is pinned by tests: a
# reused row is never due on arrival (no reload loop), and the warm lands before memory expires.
_SIGNALS_MEM_TTL_SECONDS = 12 * 3600     # memory freshness ceiling (content age)
_SIGNALS_TIER2_REUSE_SECONDS = 11 * 3600 + 1800  # a Tier-2 row younger than this is reused, not
                                         # rebuilt (a restart, or another process just built it)
_SIGNALS_SUPABASE_TTL_HOURS = 24         # Tier-2 expiry = the oldest content ever served
_SIGNALS_CACHE_KEY = "signals_v7"        # bump to invalidate stale rows on a semantics change —
                                         # v4 (2026-09-23) added the `ceo` card: a v3 row validates
                                         # (the field is optional) but would hide CEO Buys for up to
                                         # its 24h TTL after a deploy. The old row is simply ignored.
                                         # v5 (2026-10-03): `is_common_stock` now counts "Class C
                                         # Capital Stock" / beneficial-interest / "Ordinary Stock"
                                         # lines and drops ADS-linked and unit-award lines, and
                                         # `is_ceo_role` rejects region-tailed segment CEOs.
                                         # v6 (2026-10-09): Earnings Shockers fetches one ET day
                                         # per call, skips a dropped/added-digit EPS and drops
                                         # warrants/units/rights/preferreds (RZLVW sat at #7 of
                                         # the v5 row); Whale Accumulation counts SHARE increases
                                         # in each fund's latest 13F, not a weight change.
                                         # v7 (2026-10-15): Congressional Buys counts purchases
                                         # only — an "Exchange" is a spinoff/fund share swap
                                         # (holders_service dropped it for HONA) — and the card
                                         # and its drill-down share ONE row filter. Rows now
                                         # carry `computed_at` as the content's age.
_SIGNALS_DEGRADED_TTL_SECONDS = 300     # a build where a branch RAISED: memory only, 5 min, never
                                         # persisted — so the failed card comes back on the next
                                         # rebuild instead of being pinned for 24h by Tier 2. Also
                                         # how long a HELD good payload waits before the retry.
_SIGNALS_TABLE = "signals_cache"
_SIGNALS_BUILD_TIMEOUT_SECONDS = 8       # never let a cold build block the dashboard
# The oldest CONTENT that may still stand in — for a build that missed the guard, and as the
# held payload while rebuilds fail. It used to be ANY age, so a day of failing rebuilds kept
# serving the same cards; then 24 h on a RELOAD stamp (≈48 h of content). It is now measured on
# the content itself, so 24 h means 24 h, inside these cards' own cadence (30-day congress
# window, quarterly 13F, a week of earnings). Past it the section is hidden (or a degraded
# build shows). With two builds a day this only bites when every rebuild has failed for 12 h.
_SIGNALS_STALE_SERVE_CEILING_SECONDS = 24 * 3600
_SIGNALS_FUTURE_STAMP_TOLERANCE_SECONDS = 5   # a stamp further ahead is skew, never "fresh"

_SIGNAL_ROWS = 10                        # drill-down leaders per card (iOS scrolls the
                                         # expanded list in a bounded box past ~6 rows)

# Congress
# Window on DISCLOSURE date. 30 days (not 14): congressional filings lag 30-45 days
# and cluster, so a 2-week window almost never accumulates ≥2 members on one ticker
# (verified against live data — a 14d window left every ticker at 1 member and hid
# the card). 30d reliably surfaces the mega-caps (AAPL/GOOGL/MSFT ≈ 3 members) while
# staying "this month" fresh. Keep the iOS subtitle in sync with this span.
_CONGRESS_WINDOW_DAYS = 30
_CONGRESS_MIN_MEMBERS = 2                # a "most-bought" headline needs > 1 member
_CONGRESS_FEED_ROWS = 1000               # rows fetched per chamber (card AND drill-down). Nothing
                                         # guarantees they reach back the whole window, so a full
                                         # feed that does not is logged (`_congress_coverage_gaps`)

# Whale
_WHALE_MIN_FUNDS = 2                     # a "funds loading up" headline needs > 1 fund
# "Adding" is a SHARE increase in the fund's LATEST 13F: a `whale_trades` BOUGHT row of type
# New or Increased (shares_change × implied price, `_whale_common.calc_13f_trade_dollars`),
# or the same increase from the filing's full list when its snapshot has one (`_with_full_adds`).
# It used to be `whale_holdings.change_percent > 0`, which is the change in the stock's
# portfolio WEIGHT — a rally alone, or the rest of the book shrinking, counted as buying.
_WHALE_ADD_TRADE_TYPES = frozenset({"New", "Increased"})
_SNAPSHOT_PAGE_SIZE = 25                  # snapshots per page: one full list can hold 2,000 rows
# Which quarter a fund must have filed to count: `latest_filed_13f_quarter` with the 45-day
# statutory lag PLUS this grace. The deadline flips that quarter on the deadline day itself,
# but a fund filing ON the deadline is only hydrated by the next daily sweep — without the
# grace every deadline-day filer would read as late for a build, and that short card would
# be persisted for 24 h (possibly under `_WHALE_MIN_FUNDS`, hiding the card).
_WHALE_FILING_GRACE_DAYS = 7

# Earnings
_EARNINGS_WINDOW_DAYS = 7                 # bound staleness to ~the past week (was 10); ranking is
                                          # recency-first so fresher reports always lead the card.
_EARNINGS_MIN_ABS_SURPRISE = 10.0        # |surprise%| ≥ 10 to count as a "shocker"
_EARNINGS_MAX_ABS_SURPRISE = 1000.0      # garbage sanity bound (display is capped on iOS at ±200)
_EARNINGS_MIN_ABS_ESTIMATE = 0.05        # skip near-zero estimates: (actual-est)/|est| explodes when
                                          # est≈0.01 (penny-EPS artifact); a real low bar like NKE's
                                          # $0.11 estimate still clears.
_EARNINGS_QUOTE_CANDIDATES = 40          # over-fetch (was 25) so the exchange + $250M gate below does
                                          # not starve the final list of real large-cap shockers.
_EARNINGS_MIN_MARKET_CAP = 250_000_000   # $250M quality floor (parity with the scanner cards)
_EARNINGS_FETCH_DEADLINE_SECONDS = 20.0  # the whole 8-day round (parity with the earnings window's
                                          # own round). The client retries each call internally, so
                                          # without a bound a slow FMP could hold the build for minutes.
_EARNINGS_LOG_SAMPLE = 10                # rows named in one skip/drop log line

# Non-common listings. FMP's earnings calendar copies an issuer's EPS onto its warrant,
# unit, right and preferred lines, so a de-SPAC miss could rank twice: "Rezolve AI Limited
# Warrants" (RZLVW, -128%) sat at #7 of the live card on 2026-10-09. A "shocker" is a STOCK's
# report, so these lines are dropped (never remapped onto the parent — the parent ranks on
# its own row when it has one). Two signals, either one suffices:
#
# * the symbol's SHAPE. Dash suffixes: -WT/-WS warrants, -U/-UN units, -R/-RT rights, -WI
#   when-issued, -P / -P<letter> a preferred series. A class share carries ONE class letter
#   (BRK-B, BF-B, MOG-A, HEI-A, LEN-B) and never matches. NASDAQ's fifth-letter identifiers
#   W (warrant), R (rights), U (unit) apply to a 5-letter NASDAQ symbol only; the share-class
#   exceptions that use a fifth letter (GOOGL, FWONK, CMCSA) use other letters.
# * the quote's NAME. Warrants are named anywhere; rights/"wts" only as the trailing word
#   ("… Rights"); a coupon ("6.5% Series A …") or a preferred/notes phrase marks a fixed-income
#   line. Units are left to the symbol: an MLP's "Common Units" IS the common equity. A bare
#   "Series A" is not a rule either — Liberty's tracking stocks are named "Series A …".
_NON_COMMON_DASH_SUFFIX_RE = re.compile(r"-(?:WTS?|WS|W|UN|U|RTS?|R|WI|P[A-Z]?)$")
_NASDAQ_NON_COMMON_FIFTH_LETTERS = frozenset("WRU")
_NON_COMMON_NAME_MAX = 160               # names are short; cap before any regex runs
_NON_COMMON_NAME_RE = re.compile(
    r"\bwarrants?\b"
    r"|\bc/wts?\b"
    r"|\b(?:rights?|wts?)\W*$"
    r"|\d(?:\.\d+)?\s*%"
    r"|\bpreferred\s+(?:stock|shares?|securities)\b"
    r"|\b(?:pfd|prf)\b"
    r"|\bnotes?\s+due\b|\bdebentures?\b"
    r"|\bwhen[\s-]+issued\b",
    re.IGNORECASE,
)

# CEO Buys (home E2, 2026-09-23)
_CEO_WINDOW_DAYS = 30                    # FILING-date window: the market learns of a buy when it is
                                         # filed, the pager is ordered by filing date, and an amended
                                         # 4/A re-files under the OLD trade date (parity with congress)
_CEO_FUTURE_SKEW_DAYS = 2                # tolerate a filing dated slightly ahead (parity with congress)
_CEO_MAX_FILING_LAG_DAYS = 30            # trade→filing lag beyond this = a late filing of an old trade,
                                         # not "this month's" buying (Form 4 is due in 2 business days)
_CEO_MIN_TICKER_DOLLARS = 100_000.0      # parity with smart_money_sender.MIN_INSIDER_AMOUNT: live, most
                                         # CEO buys are token $5-20K director-style purchases
_CEO_MAX_ROW_DOLLARS = 5_000_000_000.0   # GARBAGE bound only — a real ~$1B CEO open-market buy exists
                                         # (Sep 2025). Unit errors are caught by three narrower
                                         # checks: the price band (price), `securitiesOwned` (shares)
                                         # and the market-cap share below (the product).
_CEO_PRICE_BAND = 10.0                   # a row's PRICE must sit within ref/10 … ref*10 of the live
                                         # quote (catches cents-for-dollars errors; it cannot see a
                                         # wrong share count — the price is unchanged by one)
_CEO_MAX_MCAP_SHARE = 0.10               # one row's dollars above 10% of the issuer's market cap is
                                         # not a CEO buying stock on the open market; it is a unit error
_CEO_QUOTE_CANDIDATES = 40               # over-fetch before the exchange + $250M gate (like earnings)
_CEO_FETCH_PAGE_SIZE = 1000              # verified live: 1000 rows ≈ 14 days of market-wide P rows
_CEO_FETCH_MAX_PAGES = 10                # 30 days ≈ 3 pages today; the cap RAISES (window uncovered)
_CEO_DETAIL_PAGE_SIZE = 1000             # the per-ticker feed is EVERY insider's buys, not just the
_CEO_DETAIL_MAX_PAGES = 5                # CEO's: 100 × 5 overflowed on a busy name and emptied the
                                         # drill-down beside a card showing "$X bought" (review 2026-09-23)
# Our ticker grammar after `_canonical_symbol` (BRK.B → BRK-B). ≤ 11 chars, inside the
# drill-down endpoint's 12-char limit, so every card ticker is tappable.
_CEO_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9]{0,6}(-[A-Z0-9]{1,3})?$")

_BAD_SYMBOLS = {"", "--", "N/A", "NA", "NONE"}

# The cards, in one place: `_build`'s gather, its failure set and the logs all come from this.
_SIGNAL_STEPS: Tuple[str, ...] = ("congress", "whale", "earnings", "ceo")

# Per-ticker drill-down (tap a signal ticker → who bought it). On-demand, so a
# short in-memory tier + inflight dedup is enough (no Supabase tier).
_DETAIL_TTL_SECONDS = 600                 # 10 min
_DETAIL_ROWS = 50                         # cap the holder list (screen scrolls). Never below what a
                                          # card can count: at 25 a Whale Accumulation row could say
                                          # "30 funds adding" over a 25-row list (the registry holds
                                          # 45 13F funds; a test pins the cap above that count)


def _norm_name(name: Any) -> str:
    """Normalized name key for matching a congress member to the registry.

    Lowercase, strip punctuation, collapse whitespace — but ORDER-PRESERVING (NOT
    token-sorted). Sorting tokens made "Robert J. Smith" and "J. Robert Smith"
    collide, which could deep-link a tap to the WRONG politician's profile. FMP
    rows and the registry both use "First Last" order, so an order-sensitive key
    matches them without that collision. A miss just leaves the row non-tappable
    (still shows the trade), never an error."""
    return " ".join(re.sub(r"[^a-z0-9\s]", " ", str(name or "").lower()).split())


def _congress_role(district: str, chamber: str) -> str:
    """Format a member's role for display (mirrors holders_service._format_district):
    "Senator (KY)" / "Representative (TX-11)"."""
    if not district:
        return "Senator" if chamber == "senate" else "Representative"
    if chamber == "senate":
        return f"Senator ({district})"
    m = re.match(r"([A-Za-z]{2})(\d+)", district)
    if m:
        return f"Representative ({m.group(1).upper()}-{m.group(2)})"
    return f"Representative ({district})"


def _whale_row_rank(r: SignalHolderResponse) -> Tuple[float, float, str]:
    """Sort key for whale drill-down rows (smaller = stronger): $ est desc (nulls
    last), then allocation desc, then name asc. Also used to pick the best row per
    CIK when a fund is registered under both a person and a firm name."""
    return (
        -(r.amount_est if r.amount_est is not None else -1.0),
        -(r.allocation_percent or 0.0),
        r.name,
    )


# ── Pure helpers (unit-tested without network / Supabase) ──────────────


def _parse_iso_date(s: Any) -> Optional[datetime]:
    """Parse a ``YYYY-MM-DD`` prefix into an aware UTC datetime; ``None`` on failure."""
    if not s:
        return None
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _congress_member_key(row: Dict[str, Any], chamber: str) -> str:
    """Stable per-member identity so a member who files several buys of the same
    ticker is counted ONCE. Name-based (chamber-scoped), with an ``office``/
    ``district`` fallback. ``""`` when the member can't be identified (row skipped)."""
    last = str(row.get("lastName") or row.get("last_name") or "").strip().lower()
    first = str(row.get("firstName") or row.get("first_name") or "").strip().lower()
    if last or first:
        return f"{chamber}|{last}|{first}"
    # Field by field, each stripped: joining them with `or` first let a whitespace-only
    # `office` hide a real `representative`, so a member `_congress_display_name` could name
    # was not counted. Same field order as the display name.
    for field in ("office", "representative", "senator", "district"):
        value = str(row.get(field) or "").strip().lower()
        if value:
            return f"{chamber}|{value}"
    return ""


def _congress_display_name(row: Dict[str, Any], chamber: str) -> str:
    """The name the drill-down shows for a member, from the SAME fields as
    ``_congress_member_key`` — so every member the card counts has a row to show. The
    drill-down used to need first/last or ``office`` and skipped anyone else, so a member
    the card counted by ``representative`` / ``senator`` / ``district`` was missing from it."""
    first = str(row.get("firstName") or row.get("first_name") or "").strip()
    last = str(row.get("lastName") or row.get("last_name") or "").strip()
    full = f"{first} {last}".strip()
    if full:
        return full
    for field in ("office", "representative", "senator"):
        value = str(row.get(field) or "").strip()
        if value:
            return value
    district = str(row.get("district") or "").strip()
    return _congress_role(district, chamber) if district else ""


def _congress_is_purchase(row: Dict[str, Any]) -> bool:
    """A congressional BUY: "Purchase" / "buy". NOT "Exchange" — a STOCK Act exchange is a
    share swap (a spinoff distribution, a fund conversion) where no money moved and no view
    was expressed. It counted as a buy here until 2026-10-15, long after
    ``holders_service`` dropped it for exactly that reason (three "Exchange" rows from the
    Honeywell Aerospace spinoff made HONA read as congressional buying)."""
    ttype = str(row.get("type") or "").lower()
    return "purchase" in ttype or "buy" in ttype


def _congress_disclosure_str(row: Dict[str, Any]) -> str:
    """The row's disclosure date as filed (``YYYY-MM-DD`` prefix), falling back the way the
    feeds name it. May be unparseable; callers parse it."""
    return str(
        row.get("disclosureDate") or row.get("dateReceived")
        or row.get("date") or row.get("transactionDate") or ""
    )[:10]


class _CongressBuy(NamedTuple):
    """One congressional PURCHASE that passed the shared filter (card AND drill-down)."""

    chamber: str
    member: str          # `_congress_member_key` (chamber-scoped)
    symbol: str          # canonical (BRK.B → BRK-B)
    name: str            # `_congress_display_name` — never "" for a non-empty member key
    asset: str           # the filing's asset description (the card's company name)
    disclosure: str      # parseable YYYY-MM-DD, or "" (kept only when NO buy is dated)
    row: Dict[str, Any]


def _congress_trade_day(buy: _CongressBuy) -> str:
    """The trade day (``YYYY-MM-DD``), or ``""`` when the filed one cannot be right: unreadable,
    a typing error ("0001-01-01"), or later than its own disclosure. The app prints this day with
    its year, so a wrong one is left out."""
    traded = _parse_iso_date(buy.row.get("transactionDate"))
    disclosed = _parse_iso_date(buy.disclosure)
    if traded is None or traded.year < _OLDEST_TRADE_YEAR:
        return ""
    if disclosed is not None and traded > disclosed:
        return ""
    return traded.strftime("%Y-%m-%d")


def _congress_subtitle(buy: _CongressBuy, traded: str) -> str:
    """The member's role, plus " · 2020 trade" when the trade was made more than a year before
    it was disclosed. App versions 1.0-1.05 print both days without a year, so a trade of
    March 2020 disclosed this month read as one of this March."""
    role = _congress_role(str(buy.row.get("district") or "").strip(), buy.chamber)
    # Compared as text: a year after February 29 there is no such day.
    if traded and f"{int(traded[:4]) + 1}{traded[4:]}" < buy.disclosure:
        return f"{role} · {traded[:4]} trade"
    return role


def _congress_buy_rows(
    senate: Any,
    house: Any,
    *,
    now: datetime,
    window_days: int = _CONGRESS_WINDOW_DAYS,
) -> List[_CongressBuy]:
    """The congressional buys behind Congressional Buys — ONE filter for the card's count and
    for the drill-down's list, so "N members disclosed buys" always opens onto N members.

    A purchase (``_congress_is_purchase``) of a real symbol by an identifiable member,
    windowed on the DISCLOSURE date (−2 … ``window_days`` days). If no buy in the WHOLE feed
    carries a parseable date (a degenerate feed), every buy is kept so the card stays alive;
    otherwise an undated row is dropped. The rule is decided over the whole feed, never per
    ticker, so the card and the drill-down cannot disagree about it (they used to: the
    drill-down kept undated rows the card had dropped).
    """
    candidates: List[Tuple[_CongressBuy, Optional[datetime]]] = []
    dated = False
    for chamber, trades in (("senate", senate), ("house", house)):
        if not isinstance(trades, list):
            continue
        for row in trades:
            if not isinstance(row, dict) or not _congress_is_purchase(row):
                continue
            sym = _canonical_symbol(row.get("symbol"))
            if sym in _BAD_SYMBOLS:
                continue
            member = _congress_member_key(row, chamber)
            if not member:
                continue
            dstr = _congress_disclosure_str(row)
            dobj = _parse_iso_date(dstr)
            if dobj is not None:
                dated = True
            candidates.append((
                _CongressBuy(
                    chamber=chamber,
                    member=member,
                    symbol=sym,
                    name=_congress_display_name(row, chamber),
                    asset=str(row.get("assetDescription") or "").strip(),
                    disclosure=dstr if dobj is not None else "",
                    row=row,
                ),
                dobj,
            ))
    if not dated:
        return [buy for buy, _ in candidates]
    return [
        buy for buy, dobj in candidates
        if dobj is not None and -2 <= (now - dobj).days <= window_days
    ]


def _congress_coverage_gaps(
    senate: Any,
    house: Any,
    *,
    now: datetime,
    window_days: int = _CONGRESS_WINDOW_DAYS,
) -> List[Tuple[str, str]]:
    """``(chamber, oldest date)`` for each chamber whose feed's oldest disclosure is still
    inside the window — the window was not covered, so the card's member counts may be short.
    Whatever the row count: these are "latest N" feeds over years of filings, so a feed that
    stops inside 30 days was cut — by our row cap, or by a page size the provider quietly
    lowered (then it comes back SHORT, which a "full feed only" rule never noticed). Rows of
    every type count: they all share the feed."""
    start = now - timedelta(days=window_days)
    gaps: List[Tuple[str, str]] = []
    for chamber, trades in (("senate", senate), ("house", house)):
        if not isinstance(trades, list) or not trades:
            continue
        dates = [
            d for d in (
                _parse_iso_date(_congress_disclosure_str(r))
                for r in trades if isinstance(r, dict)
            )
            if d is not None
        ]
        if dates and min(dates) > start:
            gaps.append((chamber, min(dates).strftime("%Y-%m-%d")))
    return gaps


def _aggregate_congress(
    senate: Any,
    house: Any,
    *,
    now: Optional[datetime] = None,
    window_days: int = _CONGRESS_WINDOW_DAYS,
    top_n: int = _SIGNAL_ROWS,
) -> Optional[SignalGroupResponse]:
    """Rank tickers by DISTINCT congress members who bought them (disclosure window).

    The rows are ``_congress_buy_rows`` — purchases only, the same filter the drill-down
    lists (so the count and the list always agree). Returns ``None`` (card omitted) when
    there are no qualifying buys, nothing in the window, or the top ticker is below the
    ``_CONGRESS_MIN_MEMBERS`` floor — honest, never padded.
    """
    if now is None:
        now = datetime.now(timezone.utc)

    buys = _congress_buy_rows(senate, house, now=now, window_days=window_days)
    if not buys:
        return None  # no purchases, or dates exist but nothing recent → honest empty

    agg: Dict[str, Dict[str, Any]] = {}
    for buy in buys:
        e = agg.setdefault(buy.symbol, {"members": set(), "name": "", "date": ""})
        e["members"].add(buy.member)
        if buy.asset and not e["name"]:
            e["name"] = buy.asset
        if buy.disclosure > e["date"]:
            e["date"] = buy.disclosure

    ranked = sorted(agg.items(), key=lambda kv: (-len(kv[1]["members"]), kv[0]))
    if not ranked or len(ranked[0][1]["members"]) < _CONGRESS_MIN_MEMBERS:
        return None

    entries = [
        SignalRowResponse(
            rank=i + 1, symbol=sym, name=e["name"], value=float(len(e["members"])),
        )
        for i, (sym, e) in enumerate(ranked[:top_n])
    ]
    as_of = max((e["date"] for _, e in ranked if e["date"]), default="") or None
    return SignalGroupResponse(kind="congress", entries=entries, as_of_date=as_of)


class _WhaleAdd(NamedTuple):
    """One fund's share increase in one stock, from its LATEST 13F (a `whale_trades` row)."""

    whale_id: str
    dedup: str                       # the fund's CIK, or `nocik:<whale_id>`
    symbol: str                      # canonical (BRK.B → BRK-B)
    trade_type: str                  # "New" | "Increased"
    amount: Optional[float]          # shares added × implied price (an ESTIMATE)
    new_allocation: Optional[float]  # the position's weight in that filing (%)
    quarter_end: str                 # the 13F row's `date`: the quarter END, never a filing day
    company_name: str


def _quarter_of(value: Any) -> Optional[Tuple[int, int]]:
    """``(year, quarter)`` of a ``YYYY-MM-DD`` date, read from the MONTH — so the hydrators'
    fallback quarter ends (03-30 / 12-30) land in the same quarter as the real 03-31."""
    d = _parse_iso_date(value)
    return (d.year, (d.month - 1) // 3 + 1) if d is not None else None


def _expected_13f_quarter(now: datetime) -> Tuple[int, int]:
    """The quarter a CURRENT 13F filer has filed by ``now`` (statutory lag + the grace)."""
    return latest_filed_13f_quarter(
        now=now, lag_days=_13F_FILING_LAG_DAYS + _WHALE_FILING_GRACE_DAYS
    )


def _quarter_floor(quarter: Tuple[int, int]) -> str:
    """First day of ``quarter`` (``YYYY-MM-DD``): the date floor for the group read."""
    return f"{quarter[0]:04d}-{(quarter[1] - 1) * 3 + 1:02d}-01"


def _whale_roster(whales: Any) -> Dict[str, Tuple[str, Optional[Tuple[int, int]]]]:
    """``whale_id → (dedup key, last filed quarter)`` for the 13F roster rows.

    The dedup key is the CIK — a fund registered under both a person and a firm name
    (Ray Dalio ↔ Bridgewater) shares one — or ``nocik:<id>`` when the CIK is blank, so
    null-CIK whales never collapse into one fund. The quarter is ``whales.last_filing_period``
    (``"2026-Q2"``, written by the nightly hydrator), ``None`` when absent or unparseable."""
    roster: Dict[str, Tuple[str, Optional[Tuple[int, int]]]] = {}
    for w in whales if isinstance(whales, list) else ():
        if not isinstance(w, dict) or w.get("id") is None:
            continue
        wid = str(w["id"])
        cik = str(w.get("cik") or "").strip()
        roster[wid] = (cik or f"nocik:{wid}", _parse_filing_period(w.get("last_filing_period")))
    return roster


def _latest_13f_groups(
    roster: Dict[str, Tuple[str, Optional[Tuple[int, int]]]], groups: Any, *, now: datetime,
) -> Dict[str, Tuple[str, str]]:
    """``trade_group_id → (whale_id, group date)``: each CURRENT fund's latest-quarter group.

    * a fund's latest quarter is the newest quarter among its ``whale_trade_groups``;
    * it must be at or after ``_expected_13f_quarter(now)`` — a late or dormant filer's
      newest buys are a quarter (or years) old, not "accumulation";
    * ``last_filing_period`` newer than every group means the fund FILED a newer quarter
      that held no trades: its older buys are not current, so it contributes nothing;
    * ONE group per fund — the latest date inside that quarter (a fallback ``-30`` date and
      the real quarter end can both exist as groups; ``(whale_id, date)`` is the key).
    Malformed rows (not a dict, no id, unparseable date, not a roster whale) are skipped."""
    expected = _expected_13f_quarter(now)
    best: Dict[str, Tuple[Tuple[int, int], str, str]] = {}
    for g in groups if isinstance(groups, list) else ():
        if not isinstance(g, dict):
            continue
        wid = str(g.get("whale_id") or "")
        gid = str(g.get("id") or "")
        quarter = _quarter_of(g.get("date"))
        if wid not in roster or not gid or quarter is None:
            continue
        cand = (quarter, str(g.get("date"))[:10], gid)
        if wid not in best or cand > best[wid]:
            best[wid] = cand

    chosen: Dict[str, Tuple[str, str]] = {}
    for wid, (quarter, gdate, gid) in best.items():
        filed = roster[wid][1]
        if filed is not None and filed > quarter:
            continue
        if quarter < expected:
            continue
        chosen[gid] = (wid, gdate)
    return chosen


def _whale_add_rank(add: "_WhaleAdd") -> Tuple[float, float, str]:
    """Which of a fund's registry rows represents it (smaller = stronger): the larger add,
    then the larger weight, then the whale id — a TOTAL order, so a person and their fund
    sharing one CIK always resolve to the same row, whatever order the rows arrived in."""
    return (-(add.amount or 0.0), -(add.new_allocation or 0.0), add.whale_id)


def _latest_quarter_adds(
    roster: Dict[str, Tuple[str, Optional[Tuple[int, int]]]],
    chosen: Dict[str, Tuple[str, str]],
    trades: Any,
) -> Dict[str, Dict[str, _WhaleAdd]]:
    """``symbol → {fund dedup key → _WhaleAdd}`` — who ADDED SHARES in their latest 13F.

    A trade counts when it belongs to one of the ``chosen`` groups, under that group's own
    whale and date, with action BOUGHT and trade_type New or Increased. Shared by the card
    and the drill-down, so "N funds adding" and the list behind it cannot disagree.
    Defensive skips (each logged once per build, never silently):
      * a row whose ``date`` differs from its group's (the writers set them equal);
      * a (fund, stock) pair holding BOTH a BOUGHT and a SOLD row in one group — a stale row
        left by an older derivation (the writers upserted without pruning until 2026-10-09),
        and no way to tell which one is current.
    Per (stock, fund) the largest add is kept (a class share can arrive as BRK.B and BRK-B)."""
    actions: Dict[Tuple[str, str], Set[str]] = {}
    best: Dict[Tuple[str, str], Dict[str, Any]] = {}
    mismatched = 0
    for t in trades if isinstance(trades, list) else ():
        if not isinstance(t, dict):
            continue
        owner = chosen.get(str(t.get("trade_group_id") or ""))
        if owner is None:
            continue
        wid, gdate = owner
        if str(t.get("whale_id") or "") != wid:
            continue
        if str(t.get("date") or "")[:10] != gdate:
            mismatched += 1
            continue
        sym = _canonical_symbol(t.get("ticker"))
        if sym in _BAD_SYMBOLS:
            continue
        action = str(t.get("action") or "").strip().upper()
        actions.setdefault((wid, sym), set()).add(action)
        if action != "BOUGHT" or t.get("trade_type") not in _WHALE_ADD_TRADE_TYPES:
            continue
        amount = _finite_float(t.get("amount"))
        prev = best.get((wid, sym))
        if prev is None or (amount or 0.0) > (prev["_amount"] or 0.0):
            best[(wid, sym)] = {**t, "_amount": amount}

    out: Dict[str, Dict[str, _WhaleAdd]] = {}
    contradictory: List[str] = []
    for (wid, sym), t in best.items():
        if {"BOUGHT", "SOLD"} <= actions.get((wid, sym), set()):
            contradictory.append(f"{sym}@{wid}")
            continue
        allocation = _finite_float(t.get("new_allocation"))
        add = _WhaleAdd(
            whale_id=wid,
            dedup=roster[wid][0],
            symbol=sym,
            trade_type=str(t.get("trade_type")),
            amount=t["_amount"] if t["_amount"] is not None and t["_amount"] > 0 else None,
            new_allocation=allocation if allocation is not None and allocation > 0 else None,
            quarter_end=str(t.get("date") or "")[:10],
            company_name=str(t.get("company_name") or "").strip(),
        )
        funds = out.setdefault(sym, {})
        cur = funds.get(add.dedup)
        if cur is None or _whale_add_rank(add) < _whale_add_rank(cur):
            funds[add.dedup] = add
    if mismatched:
        logger.warning(
            "Whale Accumulation: skipped %d trade row(s) whose date differs from their "
            "group's (the writers set them equal)", mismatched,
        )
    if contradictory:
        logger.warning(
            "Whale Accumulation: skipped %d (stock, fund) pair(s) holding both a BOUGHT and "
            "a SOLD row in one 13F group (a stale row from an older derivation): %s",
            len(contradictory), ", ".join(sorted(contradictory)[:_EARNINGS_LOG_SAMPLE]),
        )
    return out


def _with_full_adds(
    chosen: Dict[str, Tuple[str, str]],
    trades: Any,
    full: Dict[str, List[Dict[str, Any]]],
    *,
    only: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """``trades`` with each fund's rows replaced by its FULL list of share increases.

    ``whale_trades`` stores a filing's 50 largest trades. Counted from those, "N funds
    adding" missed every increase outside a big fund's top 50, and the ranking with it. The
    filing's snapshot holds them all (``trade_group.adds``); a fund whose snapshot has no
    such list (written before it existed) keeps its stored rows. Weight and company name
    still come from the stored row when the trade is among the 50. ``only``: one symbol."""
    rows = [t for t in (trades if isinstance(trades, list) else ()) if isinstance(t, dict)]
    covered = {gid: owner for gid, owner in chosen.items() if owner[0] in full}
    if not covered:
        return rows
    stored: Dict[Tuple[str, str], Dict[str, Any]] = {}
    out: List[Dict[str, Any]] = []
    for t in rows:
        gid = str(t.get("trade_group_id") or "")
        if gid not in covered:
            out.append(t)
        elif str(t.get("action") or "").strip().upper() == "BOUGHT":
            stored.setdefault((gid, _canonical_symbol(t.get("ticker"))), t)
    for gid, (wid, day) in covered.items():
        for add in full[wid]:
            if not isinstance(add, dict):
                continue
            sym = _canonical_symbol(add.get("ticker"))
            if only is not None and sym != only:
                continue
            row = stored.get((gid, sym), {})
            out.append({
                "trade_group_id": gid, "whale_id": wid, "date": day, "ticker": sym,
                "action": "BOUGHT", "trade_type": str(add.get("type")), "amount": add.get("amount"),
                "new_allocation": row.get("new_allocation"),
                "company_name": row.get("company_name"),
            })
    return out


def _whale_adds(whales: Any, groups: Any, trades: Any, *, now: datetime) -> Dict[str, Dict[str, _WhaleAdd]]:
    """The three steps in one call (roster → latest groups → adds), for one-shot callers."""
    roster = _whale_roster(whales)
    return _latest_quarter_adds(roster, _latest_13f_groups(roster, groups, now=now), trades)


def _whale_card_name(symbol: str, funds: Dict[str, _WhaleAdd], names: Dict[str, str]) -> str:
    """Display name for a card row: the profile-enriched holdings name when one exists,
    else a trade's own name unless it is just the ticker (the 13F extract often carries no
    issuer name, and the writers then store the symbol), else ``""``."""
    if names.get(symbol):
        return names[symbol]
    for add in sorted(funds.values(), key=lambda a: a.dedup):
        n = add.company_name
        if n and n.upper() not in (symbol, symbol.replace("-", ".")):
            return n
    return ""


def _aggregate_whale(
    adds: Dict[str, Dict[str, _WhaleAdd]],
    *,
    names: Optional[Dict[str, str]] = None,
    as_of: Optional[str] = None,
    top_n: int = _SIGNAL_ROWS,
) -> Optional[SignalGroupResponse]:
    """Rank tickers by DISTINCT 13F funds that ADDED SHARES in their latest filing.

    ``adds`` is ``_latest_quarter_adds``' map (already deduped by CIK). Returns ``None``
    when nothing qualifies or the top ticker is below ``_WHALE_MIN_FUNDS``."""
    if not isinstance(adds, dict):
        return None
    names = names or {}
    ranked = sorted(
        ((sym, funds) for sym, funds in adds.items() if funds),
        key=lambda kv: (-len(kv[1]), kv[0]),
    )
    if not ranked or len(ranked[0][1]) < _WHALE_MIN_FUNDS:
        return None
    entries = [
        SignalRowResponse(
            rank=i + 1, symbol=sym, name=_whale_card_name(sym, funds, names),
            value=float(len(funds)),
        )
        for i, (sym, funds) in enumerate(ranked[:top_n])
    ]
    return SignalGroupResponse(kind="whale", entries=entries, as_of_date=as_of)


def _aggregate_earnings(
    calendar: Any,
    *,
    min_abs: float = _EARNINGS_MIN_ABS_SURPRISE,
    max_abs: float = _EARNINGS_MAX_ABS_SURPRISE,
    top_n: int = _SIGNAL_ROWS,
) -> Optional[SignalGroupResponse]:
    """Rank recent US reporters FRESHEST-FIRST, then by |EPS surprise %| within a day.

    Reuses ``earnings_service._compute_surprise``. A row is skipped when: the symbol
    is foreign (dotted, e.g. ZOO.L), its shape marks a non-common line (``-WT``, ``-U``,
    ``-PB``…; the name-based rules need the quote and run in ``_build_earnings``),
    actual/estimate is missing, ``|estimate|`` is below ``_EARNINGS_MIN_ABS_ESTIMATE``
    (near-zero denominators explode the %), the actual has the dropped/added-digit
    signature (``eps_digit_shift_suspect`` — a 0.169 for a real 1.69 would otherwise lead
    the card as a "-90% miss"), or ``|surprise|`` is outside [min_abs, max_abs]. A symbol
    reporting twice keeps its MOST-RECENT report. Ranking is (date desc, |surprise| desc)
    so the card leads with the latest shockers, not a stale big one. Returns ``None`` when
    nothing qualifies.
    NOTE: no exchange/market-cap filter here (calendar rows carry none) — the caller
    ``_build_earnings`` over-ranks candidates then applies the exchange + $250M gate.
    """
    if not isinstance(calendar, list):
        return None

    digit_shift: List[str] = []
    non_common: List[str] = []
    best: Dict[str, Dict[str, Any]] = {}
    for row in calendar:
        if not isinstance(row, dict):
            continue
        raw_symbol = str(row.get("symbol") or "")
        # Drop non-US listings: FMP's earnings-calendar spans global exchanges and
        # tags foreign tickers with a "." suffix (ZOO.L, 005930.KS). US commons are
        # dot-free. This also drops US class shares (BRK.B) — acceptable, they're
        # never "shockers". Done on the RAW symbol, BEFORE _canonical_symbol folds
        # "." → "-" (which would otherwise disguise a foreign ticker as US).
        if "." in raw_symbol:
            continue
        sym = _canonical_symbol(raw_symbol)
        if sym in _BAD_SYMBOLS:
            continue
        if _non_common_symbol_shape(sym):
            non_common.append(sym)
            continue
        actual = _finite_float(row.get("epsActual"))
        if actual is None:
            actual = _finite_float(row.get("eps"))
        estimate = _finite_float(row.get("epsEstimated"))
        if estimate is None:
            estimate = _finite_float(row.get("epsEstimate"))
        if actual is None or estimate is None:
            continue
        # Near-zero estimates make (actual - est)/|est| explode into meaningless
        # thousands-of-% "surprises" (the est≈0.01 penny-EPS artifact). Skip them at
        # the source; a genuine low bar like NKE's $0.11 estimate still clears.
        if abs(estimate) < _EARNINGS_MIN_ABS_ESTIMATE:
            continue
        # The calendar carries no filed GAAP EPS, so the signature alone decides (the same
        # call earnings_service makes for a quarter with no filing yet): the row is SKIPPED,
        # never shown with a "corrected" number.
        if eps_digit_shift_suspect(actual, estimate, None):
            digit_shift.append(f"{sym} {actual:g} vs {estimate:g}")
            continue
        surprise = _compute_surprise(actual, estimate)
        if surprise is None:
            continue
        surprise = surprise + 0.0  # collapse a possible signed -0.0 → 0.0
        if not (min_abs <= abs(surprise) <= max_abs):
            continue
        date_str = str(row.get("date") or "")[:10]
        # Keep the FRESHEST report per symbol (a name can appear twice near a quarter
        # boundary): recency drives the card, so a newer report supersedes an older
        # one; a same-date tie keeps the larger-magnitude surprise.
        cur = best.get(sym)
        if (
            cur is None
            or date_str > cur["date"]
            or (date_str == cur["date"] and abs(surprise) > abs(cur["surprise"]))
        ):
            best[sym] = {"surprise": surprise, "date": date_str}

    if digit_shift:
        logger.warning(
            "Earnings Shockers: skipped %d row(s) whose EPS actual has the dropped/added-"
            "digit signature (feed glitch, not a surprise): %s",
            len(digit_shift), "; ".join(digit_shift[:_EARNINGS_LOG_SAMPLE]),
        )
    if non_common:
        logger.info(
            "Earnings Shockers: skipped %d non-common line(s) by symbol shape: %s",
            len(non_common), ", ".join(non_common[:_EARNINGS_LOG_SAMPLE]),
        )
    if not best:
        return None

    # Freshest-first: most-recent report date leads, then larger |surprise| within a
    # day (reverse=True makes BOTH descending). Older reports only fill lower slots
    # when there aren't enough fresh ones — so the card reflects THIS week, not last.
    ranked = sorted(
        best.items(),
        key=lambda kv: (kv[1]["date"], abs(kv[1]["surprise"])),
        reverse=True,
    )
    entries = [
        SignalRowResponse(
            rank=i + 1, symbol=sym, name="", value=round(e["surprise"], 2) + 0.0,
        )
        for i, (sym, e) in enumerate(ranked[:top_n])
    ]
    as_of = max(
        (e["date"] for _, e in ranked[:top_n]), default=""
    ) or None
    return SignalGroupResponse(kind="earnings", entries=entries, as_of_date=as_of)


def _earnings_quote_ok(quote: Any) -> bool:
    """Quality gate for an earnings-shocker candidate, from its FMP ``/quote`` row.

    Mirrors the Daily Scanners' bar so the card can't fill with OTC/penny junk: the
    symbol must trade on a major US exchange (drops OTC lines like TCYSF/BKRRF whose
    caps clear $250M but are illiquid foreign ordinaries) AND clear the $250M
    market-cap floor. A missing/NaN cap is rejected via ``_finite_float``.
    """
    if not isinstance(quote, dict):
        return False
    if str(quote.get("exchange") or "").upper() not in _MOVERS_EXCHANGES:
        return False
    market_cap = _finite_float(quote.get("marketCap"))
    return market_cap is not None and market_cap >= _EARNINGS_MIN_MARKET_CAP


def _non_common_symbol_shape(symbol: Any, exchange: Any = None) -> bool:
    """True when the SYMBOL alone marks a warrant / unit / right / preferred line (see the
    ``_NON_COMMON_*`` note). ``exchange`` unlocks NASDAQ's fifth-letter rule; without it
    (before the quote) only the dash suffixes are read."""
    sym = str(symbol or "").strip().upper()
    if not sym:
        return False
    if _NON_COMMON_DASH_SUFFIX_RE.search(sym):
        return True
    return (
        str(exchange or "").strip().upper() == "NASDAQ"
        and len(sym) == 5
        and sym.isalpha()
        and sym[-1] in _NASDAQ_NON_COMMON_FIFTH_LETTERS
    )


def _is_non_common_listing(symbol: Any, name: Any, exchange: Any) -> bool:
    """True for a warrant / unit / right / preferred / notes line, by symbol shape or by
    the quote's name. A missing name leaves the symbol rules alone; never raises.

    Earnings Shockers only: CEO Buys already keeps the common line at the source (the
    Form 4 security title, ``is_common_stock``), and an MLP's "Common Units" or a tracking
    stock's "Series A" name must not be read as a non-common line there or here."""
    if _non_common_symbol_shape(symbol, exchange):
        return True
    if not isinstance(name, str) or not name.strip():
        return False
    return bool(_NON_COMMON_NAME_RE.search(name[:_NON_COMMON_NAME_MAX]))


# ── CEO Buys (pure; the drill-down reuses exactly the card's filters) ──────────


class _CeoBuy(NamedTuple):
    """One qualifying Form 4 line: a CEO's open-market purchase of common stock."""

    symbol: str
    reporter: str          # identity key: reportingCik, else the normalised name
    name_raw: str
    title_raw: str
    filing_date: str       # YYYY-MM-DD (the window key)
    transaction_date: str  # YYYY-MM-DD, or "" when FMP's is unparseable
    shares: float
    price: float
    dollars: float
    ownership: str         # "D" (direct) / "I" (indirect) / ""
    form_type: str         # "4" or "4/A"


# Per-person identity, shared with the report/Holders amendment rule
# (`_insider_common.supersede_form4_amendments`) so both group a reporter the same way.
_ceo_reporter_key = insider_reporter_key


def _extract_ceo_buys(
    rows: Any, *, now: Optional[datetime] = None, window_days: int = _CEO_WINDOW_DAYS
) -> List[_CeoBuy]:
    """Filter FMP insider rows to CEO open-market common-stock buys filed in the window,
    then de-duplicate. Pure — no network; every malformed row is skipped, never fatal.

    Filters, in order: a dict; ``transactionType`` a P (open-market purchase); acquisition
    ``A`` and a Form 4 when those fields are present; a usable ticker (``BRK.B`` folds to
    ``BRK-B``); common/ordinary stock; a sitting CEO; finite shares > 0 and price > 0 with
    a sane dollar product; a parseable FILING date inside ``[-skew, window]``; a trade date
    (when parseable) no later than the filing + 1 day and no more than the lag bound before
    it; an identifiable reporter.

    De-duplication, per (symbol, reporter, trade date, ownership):
      * an amendment SUPERSEDES: when a 4/A is present, only the rows of the most recently
        filed amendment count — a corrected 4/A must replace the original, not add to it;
      * the same (shares, price) line reported on two different filings counts once
        (the earliest filing; copies filed the same day: `drop_copied_filings`). Identical
        lines on ONE filing are distinct fills and all count (FMP rows carry no line number;
        the pager already drops page-shift repeats).
    """
    if not isinstance(rows, list):
        return []
    now = now or datetime.now(timezone.utc)
    kept: List[_CeoBuy] = []
    for row in drop_copied_filings(rows):
        tx = row.get("transactionType")
        if not isinstance(tx, str) or classify_insider_transaction(tx) != "Informative Buy":
            continue
        acq = row.get("acquisitionOrDisposition")
        if acq not in (None, "") and str(acq).strip().upper() != "A":
            continue
        form = row.get("formType")
        form_type = str(form).strip().upper() if form not in (None, "") else "4"
        if not form_type.startswith("4"):
            continue
        raw_symbol = row.get("symbol")
        if not isinstance(raw_symbol, str):
            continue
        symbol = _canonical_symbol(raw_symbol.strip())
        if symbol in _BAD_SYMBOLS or not _CEO_SYMBOL_RE.match(symbol):
            continue
        if not is_common_stock(row.get("securityName")):
            continue
        title = row.get("typeOfOwner")
        if not is_ceo_role(title):
            continue
        shares = _finite_float(row.get("securitiesTransacted"))
        price = _finite_float(row.get("price"))
        if shares is None or price is None or shares <= 0 or price <= 0:
            continue
        # A purchase can never exceed the holding it produced (`securitiesOwned` is the
        # post-transaction position). A larger figure is a share-count unit error — e.g. the
        # holding typed into the shares column — which the PRICE band cannot see.
        owned = _finite_float(row.get("securitiesOwned"))
        if owned is not None and owned > 0 and shares > owned * 1.0001:
            continue
        dollars = _finite_float(shares * price)
        if dollars is None or dollars > _CEO_MAX_ROW_DOLLARS:
            continue
        filed = _parse_iso_date(row.get("filingDate"))
        if filed is None:
            continue  # the window AND the pager key — no keep-everything fallback here
        age = (now - filed).days
        if not (-_CEO_FUTURE_SKEW_DAYS <= age <= window_days):
            continue
        traded = _parse_iso_date(row.get("transactionDate"))
        if traded is not None:
            if traded > filed + timedelta(days=1):
                continue
            if (filed - traded).days > _CEO_MAX_FILING_LAG_DAYS:
                continue
        reporter = _ceo_reporter_key(row)
        if not reporter:
            continue
        own = row.get("directOrIndirect")
        kept.append(_CeoBuy(
            symbol=symbol,
            reporter=reporter,
            name_raw=str(row.get("reportingName") or ""),
            title_raw=title,
            filing_date=filed.strftime("%Y-%m-%d"),
            transaction_date=traded.strftime("%Y-%m-%d") if traded else "",
            shares=shares,
            price=price,
            dollars=dollars,
            ownership=str(own).strip().upper() if isinstance(own, str) else "",
            form_type=form_type,
        ))

    groups: Dict[Tuple[str, str, str, str], List[_CeoBuy]] = {}
    for b in kept:
        key = (b.symbol, b.reporter, b.transaction_date or b.filing_date, b.ownership)
        groups.setdefault(key, []).append(b)

    out: List[_CeoBuy] = []
    for members in groups.values():
        amendments = [b for b in members if "/A" in b.form_type]
        if amendments:
            latest = max(b.filing_date for b in amendments)
            amended = [b for b in amendments if b.filing_date == latest]
            originals = [b for b in members if "/A" not in b.form_type]
            if len(amended) >= len(originals):
                # A full restatement: the latest amendment replaces the day outright.
                members = amended
            else:
                # A PARTIAL 4/A — an omitted line added, or one line corrected. Replacing
                # the whole day would wipe the purchases it never restated, so drop only the
                # original lines it corrects (same size at a new price, or same price at a
                # new size) and keep the rest.
                def _corrected(o: _CeoBuy) -> bool:
                    return any(
                        (round(a.shares, 4) == round(o.shares, 4))
                        != (round(a.price, 4) == round(o.price, 4))
                        for a in amended
                    )
                members = [o for o in originals if not _corrected(o)] + amended
        by_line: Dict[Tuple[float, float], List[_CeoBuy]] = {}
        for b in members:
            by_line.setdefault((round(b.shares, 4), round(b.price, 4)), []).append(b)
        for line in by_line.values():
            first_filing = min(b.filing_date for b in line)
            out.extend(b for b in line if b.filing_date == first_filing)
    return out


def _rank_ceo_buys(
    buys: List[_CeoBuy],
    *,
    top_n: int = _SIGNAL_ROWS,
    names: Optional[Dict[str, str]] = None,
    min_ticker_dollars: float = _CEO_MIN_TICKER_DOLLARS,
) -> Optional[SignalGroupResponse]:
    """Σ dollars per ticker → the ranked card, or ``None`` when nothing clears the floor.

    Order: total dollars desc, then the latest filing desc, then symbol asc (total
    determinism). ``as_of_date`` is the latest filing over ALL ``buys`` — how fresh the
    feed is, not just the leaders.
    """
    if not buys:
        return None
    totals: Dict[str, float] = {}
    latest: Dict[str, str] = {}
    for b in buys:
        totals[b.symbol] = totals.get(b.symbol, 0.0) + b.dollars
        if b.filing_date > latest.get(b.symbol, ""):
            latest[b.symbol] = b.filing_date
    qualifying = [
        s for s, total in totals.items()
        if math.isfinite(total) and total >= min_ticker_dollars
    ]
    qualifying.sort()
    qualifying.sort(key=lambda s: latest[s], reverse=True)
    qualifying.sort(key=lambda s: totals[s], reverse=True)
    names = names or {}
    entries = [
        SignalRowResponse(
            rank=i + 1,
            symbol=sym,
            name=names.get(sym, ""),
            value=round(totals[sym], 2) + 0.0,
        )
        for i, sym in enumerate(qualifying[: max(0, top_n)])
    ]
    if not entries:
        return None
    return SignalGroupResponse(
        kind="ceo", entries=entries, as_of_date=max(b.filing_date for b in buys)
    )


def _aggregate_ceo_buys(
    rows: Any,
    *,
    now: Optional[datetime] = None,
    window_days: int = _CEO_WINDOW_DAYS,
    top_n: int = _SIGNAL_ROWS,
) -> Optional[SignalGroupResponse]:
    """The pure end-to-end aggregation (extract → de-dup → rank), before the quote gate."""
    return _rank_ceo_buys(_extract_ceo_buys(rows, now=now, window_days=window_days), top_n=top_n)


def _ceo_price_plausible(
    row_price: Any, ref_price: Any, band: float = _CEO_PRICE_BAND
) -> bool:
    """Is a Form 4 line's price within ``ref/band … ref*band`` of the live quote?

    ``True`` when there is no usable reference (missing / non-finite / ≤ 0) — an
    unverifiable row is not evidence of a unit error. A non-finite row price is not
    plausible."""
    row = _finite_float(row_price)
    if row is None or row <= 0:
        return False
    ref = _finite_float(ref_price)
    if ref is None or ref <= 0:
        return True
    return ref / band <= row <= ref * band


# ── Tier redaction (App-Exclusive Signals are Pro/Max — entitlements.signals_unlocked) ──

_MASK_CHAR = "•"
_MASK_MIN_LEN = 2
_MASK_MAX_LEN = 5


def _mask_symbol(symbol: Any) -> str:
    """A same-length bullet mask for a withheld ticker (``"HONA"`` → ``"••••"``).

    Length is preserved (clamped to 2–5) purely so the blurred chip keeps the width it
    would have had; a ticker's LENGTH is not the paid information, the ticker is. A
    missing/blank/non-str symbol still yields a mask rather than "" so the row never
    renders a naked stat with an empty slot above it.
    """
    text = symbol.strip() if isinstance(symbol, str) else ""
    length = min(max(len(text) or 4, _MASK_MIN_LEN), _MASK_MAX_LEN)
    return _MASK_CHAR * length


def _redact_group(
    group: Optional[SignalGroupResponse], tier_required: str
) -> Optional[SignalGroupResponse]:
    """One card, with its ticker withheld. Returns a NEW object; never mutates ``group``."""
    if group is None:
        return None

    entries = list(group.entries or [])
    if not entries:
        # Nothing to withhold. Flagging an empty card as locked would be a lie the UI
        # can't render anyway — iOS omits a card with no entries either way.
        return group.model_copy(deep=True)

    top = entries[0]
    return SignalGroupResponse(
        kind=group.kind,
        # ONE masked entry, not ten. iOS derives the headline from entries[0] and a
        # locked row can't expand, so the other nine rows are pure leak surface with
        # nothing to render them. `value` survives verbatim — it is the stat the card
        # shows ("3 members disclosed buys"), and it names no ticker.
        entries=[
            SignalRowResponse(
                rank=top.rank,
                symbol=_mask_symbol(top.symbol),
                name="",
                value=top.value,
            )
        ],
        as_of_date=group.as_of_date,
        is_locked=True,
        tier_required=tier_required,
        locked_count=len(entries),
    )


def redact_signals(
    groups: SignalsGroupResponse, tier_required: str
) -> SignalsGroupResponse:
    """Return a NEW response with every card's ticker masked, for a locked caller.

    ⚠️ **Must never mutate ``groups``.** The argument is normally the object held in
    the class-level ``SignalsService._cache`` — ONE instance shared by every caller for
    45 minutes. Redacting it in place would strip the tickers for every PAYING user
    until the next rebuild, and the damage would survive long past the request that
    caused it. Every field here is copied into fresh models for that reason; there is a
    regression test (``test_signals_entitlement.py``) that asserts the input is intact
    after a call.
    """
    # Every field of the model, not a hand-written list: a card added later cannot
    # slip past the lock (test_signals_entitlement pins this against model_fields).
    return SignalsGroupResponse(**{
        field: _redact_group(getattr(groups, field), tier_required)
        for field in SignalsGroupResponse.model_fields
    })


def _iso_epoch(value: Any) -> Optional[float]:
    """Epoch seconds of an ISO-8601 timestamp (``Z`` or an offset; naive is UTC), else None.

    Reads the Tier-2 ``computed_at`` / ``expires_at`` that PostgREST returns as text."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        ts = dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return None
    return ts if math.isfinite(ts) else None


def _has_any_group(result: SignalsGroupResponse) -> bool:
    """≥1 card present — iterates the model's fields so a new card is counted without
    anyone remembering to add it here (the old check named the three by hand)."""
    return any(getattr(result, f) is not None for f in SignalsGroupResponse.model_fields)


class SignalDetailUnavailable(Exception):
    """A per-ticker drill-down could not be built (a source failed or came back incomplete).

    Raised — never an empty holder list — so the endpoint answers 503
    ``SIGNAL_DETAIL_UNAVAILABLE`` and iOS shows Retry. An empty list used to come back as a
    200, and the app said "No congress members bought MSFT…" beside a card claiming four.
    An empty list now only ever means nothing qualified."""

    def __init__(self, kind: str, symbol: str) -> None:
        super().__init__(f"signal detail {kind}/{symbol} unavailable")
        self.kind = kind
        self.symbol = symbol


# ── Service ─────────────────────────────────────────────────────────────


class SignalsService:
    """Builds the four App-Exclusive Signal cards from FMP + the whale registry."""

    # Class-level so the cache/dedup are shared across requests (mirrors scanners). An entry
    # is (CONTENT stamp, payload): the epoch the build that produced the payload finished — a
    # Tier-2 reload keeps the row's `computed_at`, never "now" (that was the once-a-day bug).
    _cache: Dict[str, Tuple[float, SignalsGroupResponse]] = {}
    _inflight: Dict[str, asyncio.Future] = {}
    # Keys whose in-memory entry came from a DEGRADED build (a branch raised): they use
    # `_SIGNALS_DEGRADED_TTL_SECONDS` and were never written to Tier 2.
    _degraded_keys: Set[str] = set()
    # Keys whose GOOD entry is being HELD past its TTL because the rebuild failed: served until
    # this epoch (the retry gate — a request or the warmer rebuilds after it) while its content
    # is under `_SIGNALS_STALE_SERVE_CEILING_SECONDS`. Cleared by the next good entry.
    _held_until: Dict[str, float] = {}
    # Background refreshes a request kicked while it served a stale good copy (see
    # `get_signals`). Held here only so the task is referenced until it finishes.
    _background: Set["asyncio.Task[Any]"] = set()
    # Per-(kind, ticker) drill-down cache + dedup.
    _detail_cache: Dict[str, Tuple[float, SignalTickerDetailResponse]] = {}
    _detail_inflight: Dict[str, asyncio.Future] = {}
    # (chosen filings, read at, whale_id → its full list of increases) — `_read_full_adds`.
    _full_adds_memo: Optional[
        Tuple[Tuple[Tuple[str, str], ...], float, Dict[str, List[Dict[str, Any]]]]
    ] = None

    def __init__(self) -> None:
        self.fmp: FMPClient = get_fmp_client()

    # ── Public API ────────────────────────────────────────────────────

    async def get_signals(self, *, force: bool = False) -> SignalsGroupResponse:
        """Signals, cache-aside (12 h of content in memory → 24 h Supabase) + in-flight dedup.

        Never re-raises: a build failure returns the held good payload or empty groups and
        is NOT cached, so the next request retries (keeps awaiters unpoisoned and the
        shielded background build — see ``get_signals_guarded`` — from leaking an exception).

        ``force`` (the Home warmers) skips ONLY the in-memory freshness check. A build
        already in flight is still joined, so a forced call never starts a second one, and
        the Supabase tier is still read first — but its row is reused only while its CONTENT
        is younger than ``_SIGNALS_TIER2_REUSE_SECONDS`` (see ``_refresh``).

        A request never WAITS on a rebuild while a good copy under the stale-serve ceiling is
        in memory (past its TTL, or held past its retry epoch): it is answered with that copy
        at once and the refresh runs in the background (stale-while-revalidate). Otherwise
        every Home request during a failing retry sat out the whole build guard (8 s) only to
        be handed the same held cards by the guard's fallback.
        """
        if not force:
            now = time.time()
            hit = self._servable_from_memory(now)
            if hit is not None:
                logger.debug("Signals served from in-memory cache")
                return hit
            stale = self._good_copy(now)
            if stale is not None:
                self._refresh_in_background()
                logger.debug(
                    "Signals served stale (content %.0fs old) while they refresh", now - stale[0]
                )
                return stale[1]

        inflight = self._inflight.get(_SIGNALS_CACHE_KEY)
        if inflight is not None:
            logger.debug("Signals joining in-flight build")
            return await asyncio.shield(inflight)

        loop = asyncio.get_event_loop()
        fut: asyncio.Future = loop.create_future()
        self._inflight[_SIGNALS_CACHE_KEY] = fut
        try:
            result = await self._refresh()
            if not fut.done():
                fut.set_result(result)
            return result
        except BaseException as exc:
            # CancelledError (a BaseException) on shutdown must still settle the
            # future, or a joined request hangs forever. Mirrors get_scanners.
            fail_shared_future(fut, exc)
            raise
        finally:
            self._inflight.pop(_SIGNALS_CACHE_KEY, None)

    def _refresh_in_background(self) -> None:
        """Start a forced refresh without waiting on it, unless one is already running (its
        result lands in memory for the next request). Never raises: ``get_signals`` swallows
        a build failure, and a hold it sets is what gates the next retry."""
        if _SIGNALS_CACHE_KEY in self._inflight:
            return
        task = asyncio.get_running_loop().create_task(self.get_signals(force=True))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _servable_from_memory(self, now: float) -> Optional[SignalsGroupResponse]:
        """The in-memory payload when it may be served without a rebuild, else None.

        A degraded entry for ``_SIGNALS_DEGRADED_TTL_SECONDS``; a good one while its content
        is under ``_SIGNALS_MEM_TTL_SECONDS``; a HELD good one (its rebuild failed) until its
        retry epoch, bounded by the stale-serve ceiling. A stamp in the future is clock skew
        or a bad row, never "fresh" — it is rebuilt.
        """
        entry = self._cache.get(_SIGNALS_CACHE_KEY)
        if entry is None:
            return None
        age = now - entry[0]
        if age <= -_SIGNALS_FUTURE_STAMP_TOLERANCE_SECONDS:
            return None
        if _SIGNALS_CACHE_KEY in self._degraded_keys:
            return entry[1] if age < _SIGNALS_DEGRADED_TTL_SECONDS else None
        if age < _SIGNALS_MEM_TTL_SECONDS:
            return entry[1]
        if (
            now < self._held_until.get(_SIGNALS_CACHE_KEY, 0.0)
            and age < _SIGNALS_STALE_SERVE_CEILING_SECONDS
        ):
            return entry[1]
        return None

    async def _refresh(self) -> SignalsGroupResponse:
        """Tier 2 first, then a real build. Runs inside the in-flight future (one at a time).

        A Tier-2 row is reused only while its content is younger than
        ``_SIGNALS_TIER2_REUSE_SECONDS``: a restart, or another process that just built it.
        An older (still unexpired) row goes into memory under its own stamp FIRST — so a
        request the guard times out on during the rebuild is served it instead of an empty
        section, and so a failing rebuild has it to hold — and then the cards are rebuilt.
        A read failure is a MISS (→ rebuild), never a reason to blank the card: the two
        tiers fail independently.
        """
        try:
            row = await asyncio.to_thread(self._read_supabase_cache)
        except Exception as exc:  # noqa: BLE001 — read failure → miss, then rebuild
            logger.warning(
                "Signals Tier-2 read failed: %s: %s", type(exc).__name__, exc
            )
            row = None

        if row is not None:
            tier2, computed_at = row
            age = time.time() - computed_at
            if age <= -_SIGNALS_FUTURE_STAMP_TOLERANCE_SECONDS:
                logger.warning(
                    "Signals Tier-2 row is stamped %.0fs in the future (clock skew?) — "
                    "ignored, rebuilding",
                    -age,
                )
            else:
                self._adopt(computed_at, tier2)
                if age < _SIGNALS_TIER2_REUSE_SECONDS:
                    logger.debug(
                        "Signals served from Supabase cache (content %.0fs old)", age
                    )
                    return self._cache[_SIGNALS_CACHE_KEY][1]
                logger.info(
                    "Signals Tier-2 row is %.0fs old (reused under %ds) — kept as the "
                    "fallback, rebuilding",
                    age, _SIGNALS_TIER2_REUSE_SECONDS,
                )

        try:
            result, failed = await self._build()
        except Exception as exc:  # noqa: BLE001 — build failed → held copy or empty (not cached)
            logger.warning(
                "Signals build failed: %s: %s", type(exc).__name__, exc
            )
            return self._hold_or(SignalsGroupResponse(), reason=type(exc).__name__, stamp=None)

        built_at = time.time()
        if not failed and _has_any_group(result):
            # PERSIST only a build in which no branch raised: Tier 2 is read before every
            # rebuild, so a persisted partial build would hide the failed card for hours.
            self._store(built_at, result)
            try:
                await asyncio.to_thread(self._write_supabase_cache, result, built_at)
            except Exception as exc:  # noqa: BLE001 — best-effort; memory still serves
                logger.warning(
                    "Signals Tier-2 write failed: %s: %s", type(exc).__name__, exc
                )
            return result
        return self._hold_or(
            result,
            reason=", ".join(sorted(failed)) or "every card empty",
            stamp=built_at,
        )

    def _store(self, stamp: float, result: SignalsGroupResponse) -> None:
        """Put a GOOD payload in memory under its content stamp: clears the degraded mark
        and any hold."""
        self._cache[_SIGNALS_CACHE_KEY] = (stamp, result)
        self._degraded_keys.discard(_SIGNALS_CACHE_KEY)
        self._held_until.pop(_SIGNALS_CACHE_KEY, None)

    def _adopt(self, computed_at: float, result: SignalsGroupResponse) -> None:
        """A Tier-2 row into memory under its own content stamp — never over a NEWER good
        entry: an old row read on a cold path must not replace fresher cards. A degraded
        entry, or one stamped in the future, always gives way."""
        current = self._cache.get(_SIGNALS_CACHE_KEY)
        if (
            current is None
            or _SIGNALS_CACHE_KEY in self._degraded_keys
            or current[0] < computed_at
            or current[0] - time.time() >= _SIGNALS_FUTURE_STAMP_TOLERANCE_SECONDS
        ):
            self._store(computed_at, result)

    def _good_copy(self, now: float) -> Optional[Tuple[float, SignalsGroupResponse]]:
        """The in-memory entry when it is good (not degraded) and its content is under the
        stale-serve ceiling, else None. (It replaced `_still_good_signals`, which allowed only
        the memory TTL: with a 12 h TTL, the first request after it would have swapped a
        degraded build over cards that were still fine to show.)"""
        current = self._cache.get(_SIGNALS_CACHE_KEY)
        if current is None or _SIGNALS_CACHE_KEY in self._degraded_keys:
            return None
        age = now - current[0]
        if -_SIGNALS_FUTURE_STAMP_TOLERANCE_SECONDS < age < _SIGNALS_STALE_SERVE_CEILING_SECONDS:
            return current
        return None

    def _hold_or(
        self,
        result: SignalsGroupResponse,
        *,
        reason: str,
        stamp: Optional[float],
    ) -> SignalsGroupResponse:
        """A rebuild that raised, came back degraded, or came back with every card empty.

        With a good payload in memory whose content is under the stale-serve ceiling, HOLD it:
        serve it unchanged (never mixed with the partial build), persist nothing, and let a
        request or the warmer retry after ``_SIGNALS_DEGRADED_TTL_SECONDS`` (``_held_until``
        is the retry gate, so an outage is not rebuilt back to back). Without one, a degraded
        build that still has cards is cached in memory only, marked degraded; an empty build
        or a raise is not cached at all, so the next request retries.
        """
        now = time.time()
        good = self._good_copy(now)
        if good is not None:
            self._held_until[_SIGNALS_CACHE_KEY] = now + _SIGNALS_DEGRADED_TTL_SECONDS
            logger.warning(
                "Signals refresh came back degraded (failed: %s) — holding the last good "
                "cards (content %.0fs old, ceiling %ds), retrying in %ds; NOT persisting",
                reason, now - good[0], _SIGNALS_STALE_SERVE_CEILING_SECONDS,
                _SIGNALS_DEGRADED_TTL_SECONDS,
            )
            return good[1]
        if stamp is not None and _has_any_group(result):
            self._cache[_SIGNALS_CACHE_KEY] = (stamp, result)
            self._degraded_keys.add(_SIGNALS_CACHE_KEY)
            self._held_until.pop(_SIGNALS_CACHE_KEY, None)
            logger.warning(
                "Signals build DEGRADED (failed: %s) — serving the other cards from memory "
                "for %ds; NOT persisting to Tier 2",
                reason, _SIGNALS_DEGRADED_TTL_SECONDS,
            )
            return result
        logger.warning(
            "Signals refresh produced no cards (%s) and no good copy is under %ds — nothing "
            "cached; the next request retries",
            reason, _SIGNALS_STALE_SERVE_CEILING_SECONDS,
        )
        return SignalsGroupResponse()

    async def get_signals_guarded(self) -> SignalsGroupResponse:
        """Await signals up to a hard timeout. ``asyncio.shield`` ensures a timeout
        never CANCELS the shared build (it keeps running and caches for the next
        request) — we just ship the dashboard without signals this round, serving
        the last cached value while its CONTENT is under
        `_SIGNALS_STALE_SERVE_CEILING_SECONDS` (memory is stamped with the build time, a
        reloaded Tier-2 row with its `computed_at`, so this is the cards' real age).
        The cards carry no price and no day change (counts, a surprise %, a dollar
        total, each with its own as-of date), so no trading-session check applies."""
        try:
            return await asyncio.wait_for(
                asyncio.shield(self.get_signals()),
                _SIGNALS_BUILD_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # TimeoutError or anything unexpected
            cached = self._cache.get(_SIGNALS_CACHE_KEY)
            if cached is not None:
                age = time.time() - cached[0]
                servable = (
                    -_SIGNALS_FUTURE_STAMP_TOLERANCE_SECONDS
                    < age
                    < _SIGNALS_STALE_SERVE_CEILING_SECONDS
                )
                if servable:
                    logger.info(
                        "Signals build slow (%s); serving last cached (age=%.0fs)",
                        type(exc).__name__, age,
                    )
                    return cached[1]
                logger.warning(
                    "Signals build slow (%s: %s) and the cached copy is %.0fs old (ceiling "
                    "%ds; a negative age is a clock-skewed stamp) — section hidden",
                    type(exc).__name__, exc, age, _SIGNALS_STALE_SERVE_CEILING_SECONDS,
                )
                return SignalsGroupResponse()
            logger.warning(
                "Signals not ready this build (no cache yet): %s: %s",
                type(exc).__name__, exc,
            )
            return SignalsGroupResponse()

    # ── Build (4 branches, degrade independently) ─────────────────────

    async def _build(self) -> Tuple[SignalsGroupResponse, FrozenSet[str]]:
        """Every card in parallel. Returns the groups AND the steps that RAISED.

        ``None`` from a branch is an honest "nothing qualified"; an exception is a
        failure — the card is omitted either way, but only a failure marks the build
        degraded (``get_signals`` then refuses to persist it).
        """
        builders = {
            "congress": self._build_congress,
            "whale": self._build_whale,
            "earnings": self._build_earnings,
            "ceo": self._build_ceo,
        }
        results = await asyncio.gather(
            *(builders[step]() for step in _SIGNAL_STEPS), return_exceptions=True
        )
        groups: Dict[str, Optional[SignalGroupResponse]] = {}
        failed: Set[str] = set()
        for step, res in zip(_SIGNAL_STEPS, results):
            if isinstance(res, BaseException):
                logger.warning(
                    "Signal %s failed: %s: %s", step, type(res).__name__, res
                )
                failed.add(step)
                groups[step] = None
            else:
                groups[step] = res
        return SignalsGroupResponse(**groups), frozenset(failed)

    async def _build_congress(self) -> Optional[SignalGroupResponse]:
        senate, house = await asyncio.gather(
            self.fmp.get_senate_latest(_CONGRESS_FEED_ROWS),
            self.fmp.get_house_latest(_CONGRESS_FEED_ROWS),
            return_exceptions=True,
        )
        # `return_exceptions` so ONE chamber failing cannot leave the other's
        # task un-retrieved, and so the incomplete case is handled here rather
        # than by the outer gather's generic warning.
        for label, res in (("senate", senate), ("house", house)):
            if isinstance(res, BaseException):
                # The card's headline is a COUNT ("N members disclosed buys"). A
                # truncated feed would under-count it while looking complete, so
                # omit the card rather than publish a number we know is short.
                logger.warning(
                    "Congressional Buys: %s feed incomplete (%s: %s) — omitting "
                    "card rather than publishing an under-count",
                    label, type(res).__name__, res,
                )
                # RAISE, not `return None`: an incomplete feed is a FAILURE, and the
                # build must know it so it is not persisted to the 24 h tier.
                raise res
        # Both methods self-swallow non-partial FMP errors → []. Empty is the
        # honest-empty case (no disclosures), not a failure.
        if not senate and not house:
            logger.info("Congressional Buys: no disclosures returned — omitting card")
            return None
        now = datetime.now(timezone.utc)
        # Loud, not fatal: a full feed that stops inside the window may under-count members,
        # but the counts it has are real. If this fires regularly, raise _CONGRESS_FEED_ROWS.
        for chamber, oldest in _congress_coverage_gaps(senate or [], house or [], now=now):
            logger.warning(
                "Congressional Buys: the %s feed (%d requested) reaches back only to %s — "
                "the %d-day window is not fully covered, member counts may be short",
                chamber, _CONGRESS_FEED_ROWS, oldest, _CONGRESS_WINDOW_DAYS,
            )
        return _aggregate_congress(senate or [], house or [], now=now)

    async def _build_whale(self) -> Optional[SignalGroupResponse]:
        # Supabase SDK is sync → run the whole query+aggregate off the event loop.
        return await asyncio.to_thread(self._query_and_aggregate_whale)

    def _query_and_aggregate_whale(
        self, *, now: Optional[datetime] = None
    ) -> Optional[SignalGroupResponse]:
        """Whale Accumulation: funds that ADDED SHARES in their latest 13F (see
        ``_latest_quarter_adds``). Supabase only — no FMP call.

        Four paged reads: the 13F roster, each fund's trade groups since the expected
        quarter began, those groups' trades, and the holdings names for the card rows. A
        Supabase failure RAISES so ``_build`` records a failure (card omitted, build not
        persisted) rather than an honest "no fund is adding" ``None``."""
        now = now if now is not None else datetime.now(timezone.utc)
        try:
            sb = get_supabase()
            whales = (
                fetch_all_rows(
                    lambda: sb.table("whales")
                    .select("id, cik, last_hydrated_at, last_filing_period")
                    .eq("data_source", "13f"),
                    order_by="id",
                    what="signals: 13F whale roster",
                )
            )
            roster = _whale_roster(whales)
            if not roster:
                logger.info(
                    "Whale Accumulation: no 13F whales in registry — omitting card"
                )
                return None
            hydrated = [str(w.get("last_hydrated_at"))[:10] for w in whales
                        if isinstance(w, dict) and w.get("last_hydrated_at")]
            as_of = max(hydrated) if hydrated else None
            whale_ids = sorted(roster)
            floor = _quarter_floor(_expected_13f_quarter(now))

            groups = (
                fetch_all_rows(
                    lambda: sb.table("whale_trade_groups")
                    .select("id, whale_id, date")
                    .in_("whale_id", whale_ids)
                    .gte("date", floor),
                    order_by="id",
                    what="signals: 13F trade groups since the expected quarter",
                )
            )
            chosen = _latest_13f_groups(roster, groups, now=now)
            if not chosen:
                logger.info(
                    "Whale Accumulation: no 13F fund has a current quarter on file "
                    "(groups since %s: %d) — omitting card", floor, len(groups),
                )
                return None

            # BOTH actions: a SOLD row beside a BOUGHT row in one group is a stale pair,
            # and `_latest_quarter_adds` can only refuse it if it can see it.
            trades = (
                fetch_all_rows(
                    lambda: sb.table("whale_trades")
                    .select(
                        "id, whale_id, trade_group_id, ticker, company_name, action, "
                        "trade_type, amount, new_allocation, date"
                    )
                    .in_("trade_group_id", sorted(chosen)),
                    order_by="id",
                    what="signals: latest-quarter 13F trades",
                )
            )
            adds = _latest_quarter_adds(
                roster, chosen,
                _with_full_adds(chosen, trades, self._read_full_adds(sb, chosen, fresh=True)),
            )

            names: Dict[str, str] = {}
            holdings = (
                fetch_all_rows(
                    lambda: sb.table("whale_holdings")
                    .select("id, ticker, company_name")
                    .in_("whale_id", whale_ids),
                    order_by="id",
                    what="signals: 13F holding names",
                )
            )
            for h in holdings:
                sym = _canonical_symbol(h.get("ticker")) if isinstance(h, dict) else ""
                cn = str(h.get("company_name") or "").strip() if isinstance(h, dict) else ""
                if sym in adds and cn and cn.upper() != sym and sym not in names:
                    names[sym] = cn

            logger.info(
                "Whale Accumulation: %d fund(s) current since %s, %d trade row(s), "
                "%d stock(s) with a share increase",
                len(chosen), floor, len(trades), len(adds),
            )
            return _aggregate_whale(adds, names=names, as_of=as_of)
        except Exception as exc:  # noqa: BLE001 — degrade this card, never the dashboard
            logger.warning(
                "Whale Accumulation query failed: %s: %s", type(exc).__name__, exc
            )
            # Re-raise so `_build` records a FAILURE (card omitted, build not persisted)
            # rather than an honest "no fund is adding" `None`.
            raise

    async def _build_earnings(
        self, *, now: Optional[datetime] = None
    ) -> Optional[SignalGroupResponse]:
        now = now if now is not None else datetime.now(timezone.utc)
        # ONE CALL PER ET DAY, never one D-7..D window: FMP cuts an `earnings-calendar`
        # answer at 4,000 rows and keeps the NEWEST dates, so in peak season the single
        # request silently lost the oldest days of the week this card ranks. ET, not UTC:
        # the calendar's `date` is the US announcement day, and from 20:00 ET the UTC
        # date is already tomorrow. `fetch_calendar_days` is all-or-nothing — one failed
        # or malformed day RAISES, so `_build` marks the card failed and the 24 h tier is
        # never written with a week that is missing a day.
        today = et_date(now)
        days = [today - timedelta(days=i) for i in range(_EARNINGS_WINDOW_DAYS, -1, -1)]
        try:
            by_day = await asyncio.wait_for(
                fetch_calendar_days(self.fmp.get_earnings_calendar, days),
                timeout=_EARNINGS_FETCH_DEADLINE_SECONDS,
            )
        except asyncio.TimeoutError as exc:
            raise FMPUnavailableException(
                f"Earnings Shockers: calendar {days[0].isoformat()}..{days[-1].isoformat()} "
                f"({len(days)} day calls) not fetched within "
                f"{_EARNINGS_FETCH_DEADLINE_SECONDS:.0f}s"
            ) from exc
        calendar = [row for d in days for row in by_day.get(d, [])]
        logger.info(
            "Earnings Shockers: %d calendar row(s) over %s..%s (%d day calls)",
            len(calendar), days[0].isoformat(), days[-1].isoformat(), len(days),
        )
        # Rank a bounded candidate set, THEN enforce the same $250M quality floor the
        # movers/volume/shorts cards use. Earnings-calendar rows carry no market cap,
        # so quote the top candidates and drop micro-caps (mirrors _build_shorts) —
        # otherwise a $30M name with a huge beat outranks the real large-cap shockers.
        candidates = _aggregate_earnings(
            calendar, top_n=_EARNINGS_QUOTE_CANDIDATES
        )
        if candidates is None or not candidates.entries:
            return None

        symbols = [e.symbol for e in candidates.entries]
        quotes = await price_source(self).get_quotes_list(symbols)
        qmap = {
            _canonical_symbol(q.get("symbol")): q
            for q in (quotes or [])
            if isinstance(q, dict) and q.get("symbol")
        }
        if not qmap:
            # Candidates exist but not ONE quote came back: a quote outage, not "no
            # shocker cleared the floor". Returning None here would be persisted to the
            # 24 h tier as an honest empty and hide the card for a day; raising marks
            # the build degraded instead (mirrors _build_ceo).
            raise FMPUnavailableException(
                f"Earnings Shockers: no quotes returned for {len(symbols)} candidate(s)"
            )

        kept: List[SignalRowResponse] = []
        non_common: List[str] = []
        for e in candidates.entries:  # already ranked freshest-first
            quote = qmap.get(e.symbol, {})
            if not _earnings_quote_ok(quote):
                continue
            # The quote is the first place the NAME and EXCHANGE are known, so this is
            # where "… Warrants" and NASDAQ's W/R/U fifth letter are read.
            if _is_non_common_listing(e.symbol, quote.get("name"), quote.get("exchange")):
                non_common.append(f"{e.symbol} ({quote.get('name') or 'no name'})")
                continue
            # Fill the company name from the quote already in hand so the card reads
            # "Nike", not a bare "NKE" (iOS strips the legal suffix for display).
            kept.append(
                SignalRowResponse(
                    rank=len(kept) + 1,
                    symbol=e.symbol,
                    name=str(quote.get("name") or ""),
                    value=e.value,
                )
            )
            if len(kept) >= _SIGNAL_ROWS:
                break

        if non_common:
            logger.info(
                "Earnings Shockers: dropped %d non-common listing(s) (warrant / unit / "
                "right / preferred): %s",
                len(non_common), "; ".join(non_common[:_EARNINGS_LOG_SAMPLE]),
            )
        if not kept:
            logger.info(
                "Earnings Shockers: no candidate cleared the exchange + $%dM floor "
                "and the common-stock check — omitting card",
                _EARNINGS_MIN_MARKET_CAP // 1_000_000,
            )
            return None

        return SignalGroupResponse(
            kind="earnings", entries=kept, as_of_date=candidates.as_of_date
        )

    async def _build_ceo(self) -> Optional[SignalGroupResponse]:
        """CEO Buys: market-wide Form 4 CEO purchases → top tickers by dollars bought.

        ``None`` = honestly nothing qualified (or the feed is not on the Order Form —
        a permanent contract condition, not a retryable failure). Every other failure
        RAISES so the build is marked degraded and not persisted.
        """
        now = datetime.now(timezone.utc)
        since = (now - timedelta(days=_CEO_WINDOW_DAYS)).strftime("%Y-%m-%d")
        try:
            rows = await self.fmp.get_insider_trades_since(
                since,
                transaction_type="P-Purchase",
                page_size=_CEO_FETCH_PAGE_SIZE,
                max_pages=_CEO_FETCH_MAX_PAGES,
            )
        except FMPNotEntitledException as exc:
            logger.warning("CEO Buys: insider feed not entitled (%s) — omitting card", exc)
            return None

        if not rows:
            # Thirty days of market-wide open-market purchases is never empty (~2,000 rows
            # live). An empty answer is an upstream problem — raise so the build is marked
            # degraded instead of persisting "no CEO bought anything" for 24 h.
            raise FMPUnavailableException(
                "CEO Buys: the market-wide insider feed returned 0 rows for a 30-day window"
            )

        buys = _extract_ceo_buys(rows, now=now)
        candidates = _rank_ceo_buys(buys, top_n=_CEO_QUOTE_CANDIDATES)
        if candidates is None:
            logger.info(
                "CEO Buys: %d insider row(s), %d CEO buy(s), none clears $%.0fK — omitting card",
                len(rows), len(buys), _CEO_MIN_TICKER_DOLLARS / 1000,
            )
            return None

        symbols = [e.symbol for e in candidates.entries]
        quotes = await price_source(self).get_quotes_list(symbols)
        qmap = {
            _canonical_symbol(q.get("symbol")): q
            for q in (quotes or [])
            if isinstance(q, dict) and q.get("symbol")
        }
        if not qmap:
            # Candidates exist but not ONE quote came back: an outage, not "nothing
            # qualified" — raise so the degraded build is not pinned for 24 h.
            raise FMPUnavailableException(
                f"CEO Buys: no quotes returned for {len(symbols)} candidate(s)"
            )

        gated = {sym: q for sym, q in qmap.items() if _earnings_quote_ok(q)}
        kept: List[_CeoBuy] = []
        implausible: List[str] = []
        for b in buys:
            quote = gated.get(b.symbol)
            if quote is None:
                continue
            if not _ceo_price_plausible(b.price, quote.get("price")):
                implausible.append(f"{b.symbol}@{b.price:g} vs {quote.get('price')}")
                continue
            market_cap = _finite_float(quote.get("marketCap"))
            if market_cap is not None and market_cap > 0 and b.dollars > _CEO_MAX_MCAP_SHARE * market_cap:
                implausible.append(f"{b.symbol} ${b.dollars:,.0f} vs cap ${market_cap:,.0f}")
                continue
            kept.append(b)
        if implausible:
            logger.warning(
                "CEO Buys: dropped %d row(s) whose price is outside ×%g of the live quote, "
                "or whose dollars exceed %d%% of the market cap (likely a unit error): %s",
                len(implausible), _CEO_PRICE_BAND, int(_CEO_MAX_MCAP_SHARE * 100),
                "; ".join(implausible[:10]),
            )

        names = {sym: str(q.get("name") or "") for sym, q in gated.items()}
        final = _rank_ceo_buys(kept, top_n=_SIGNAL_ROWS, names=names)
        if final is None:
            logger.info(
                "CEO Buys: no candidate cleared the exchange + $%dM floor — omitting card",
                _EARNINGS_MIN_MARKET_CAP // 1_000_000,
            )
            return None
        return SignalGroupResponse(
            kind="ceo", entries=final.entries, as_of_date=candidates.as_of_date
        )

    # ── Supabase Tier-2 (best-effort) ─────────────────────────────────

    def _read_supabase_cache(self) -> Optional[Tuple[SignalsGroupResponse, float]]:
        """``(payload, computed_at epoch)`` for an unexpired row, or ``None`` (miss /
        expired / parse error).

        The stamp is the CONTENT's age: ``computed_at``. A row whose ``computed_at`` cannot
        be read is dated ``expires_at`` minus the Tier-2 TTL (every row is written with both
        from the same instant); with neither readable it is a miss, so the cards are rebuilt
        rather than served under a made-up age."""
        try:
            sb = get_supabase()
            now_iso = datetime.now(timezone.utc).isoformat()
            res = (
                sb.table(_SIGNALS_TABLE)
                .select("data, computed_at, expires_at")
                .eq("cache_key", _SIGNALS_CACHE_KEY)
                .gt("expires_at", now_iso)
                .limit(1)
                .execute()
            )
            rows = res.data or []
            if not rows:
                return None
            row = rows[0]
            payload = SignalsGroupResponse.model_validate(row["data"])
            stamp = _iso_epoch(row.get("computed_at"))
            if stamp is None:
                expires = _iso_epoch(row.get("expires_at"))
                if expires is None:
                    logger.warning(
                        "Signals Tier-2 row has no readable computed_at or expires_at — "
                        "treated as a miss"
                    )
                    return None
                stamp = expires - _SIGNALS_SUPABASE_TTL_HOURS * 3600
                logger.warning(
                    "Signals Tier-2 row has no readable computed_at — dated from expires_at"
                )
            return payload, stamp
        except ValidationError as exc:
            # A row that no longer matches the schema is likely real corruption / a
            # schema drift — surface at ERROR (not the transient-failure WARNING) so
            # it's visible in alerting; return None to rebuild from source.
            logger.error(
                "Signals Tier-2 row failed schema validation (possible corruption): %s",
                exc,
            )
            return None
        except Exception as exc:
            logger.warning(
                "Signals Tier-2 read failed: %s: %s", type(exc).__name__, exc
            )
            return None

    def _write_supabase_cache(self, result: SignalsGroupResponse, computed_at: float) -> None:
        """Best-effort write-through; a failure only warns (in-mem tier still serves).

        ``computed_at`` is the build's own stamp — the same float memory holds — so a
        restart or a second process reads back exactly the content age this process has."""
        try:
            sb = get_supabase()
            computed = datetime.fromtimestamp(computed_at, timezone.utc)
            expires = computed + timedelta(hours=_SIGNALS_SUPABASE_TTL_HOURS)
            sb.table(_SIGNALS_TABLE).upsert(
                {
                    "cache_key": _SIGNALS_CACHE_KEY,
                    "data": json.loads(result.model_dump_json()),
                    "computed_at": computed.isoformat(),
                    "expires_at": expires.isoformat(),
                },
                on_conflict="cache_key",
            ).execute()
        except Exception as exc:
            logger.warning(
                "Signals Tier-2 write failed: %s: %s", type(exc).__name__, exc
            )

    # ── Per-ticker drill-down (tap a signal ticker → who bought it) ────

    async def get_ticker_detail(
        self, kind: str, ticker: str
    ) -> SignalTickerDetailResponse:
        """WHO bought/added `ticker` behind the whale/congress/ceo signal, WHEN, HOW
        MUCH. Cache-aside (10 min) + in-flight dedup. A build failure raises
        ``SignalDetailUnavailable`` (uncached, so the next tap retries; joiners get the
        same error) — never an empty holder list, which iOS shows as "nobody bought it"."""
        kind = (kind or "").strip().lower()
        sym = _canonical_symbol(ticker)
        key = f"{kind}:{sym}"

        cached = self._detail_cache.get(key)
        if cached is not None and (time.time() - cached[0]) < _DETAIL_TTL_SECONDS:
            return cached[1]

        inflight = self._detail_inflight.get(key)
        if inflight is not None:
            return await asyncio.shield(inflight)

        loop = asyncio.get_event_loop()
        fut: asyncio.Future = loop.create_future()
        self._detail_inflight[key] = fut
        try:
            try:
                result = await self._build_ticker_detail(kind, sym)
            except Exception as exc:  # noqa: BLE001 — typed for the endpoint's 503
                logger.warning(
                    "Signal detail %s/%s failed: %s: %s",
                    kind, sym, type(exc).__name__, exc,
                )
                raise SignalDetailUnavailable(kind, sym) from exc
            self._detail_cache[key] = (time.time(), result)
            if not fut.done():
                fut.set_result(result)
            return result
        except BaseException as exc:
            fail_shared_future(fut, exc)
            raise
        finally:
            self._detail_inflight.pop(key, None)

    def _card_content_time(self) -> datetime:
        """When the signal cards in memory were built (their content stamp), or now when
        there is no usable copy — the anchor every drill-down windows on."""
        entry = self._cache.get(_SIGNALS_CACHE_KEY)
        now = time.time()
        if entry is not None and (
            -_SIGNALS_FUTURE_STAMP_TOLERANCE_SECONDS < now - entry[0]
            < _SIGNALS_STALE_SERVE_CEILING_SECONDS
        ):
            return datetime.fromtimestamp(entry[0], timezone.utc)
        return datetime.fromtimestamp(now, timezone.utc)

    async def _build_ticker_detail(
        self, kind: str, sym: str
    ) -> SignalTickerDetailResponse:
        # Header (best-effort): company + price + market cap for the tappable ticker
        # header. A profile failure degrades to symbol-only, never fatal.
        company_name, price, market_cap = "", None, None
        try:
            # Query FMP profile with the canonical DASH form (`sym`). Verified live:
            # /stable/profile resolves "BRK-B"/"BF-B" but returns nothing for the dot
            # form "BRK.B" — so the canonical symbol is correct as-is here.
            prof = await self.fmp.get_company_profile(sym)
            if isinstance(prof, dict):
                prof = get_company_shares_service().quote_row(prof, sym)
                company_name = prof.get("companyName") or ""
                price = _finite_float(prof.get("price"))
                market_cap = _finite_float(prof.get("marketCap") or prof.get("mktCap"))
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Signal detail profile %s failed: %s: %s", sym, type(exc).__name__, exc
            )

        # Every list is windowed on the moment the CARD on screen was built, not the tap: the
        # card can be ~12 h old (up to 24 h while held), and re-windowing at the tap let a
        # "2 members disclosed buys" row open onto members aged out of the 30 days — or a 13F quarter
        # flip — in between.
        anchor = self._card_content_time()
        if kind == "whale":
            holders, as_of = await asyncio.to_thread(self._detail_whale_rows, sym, now=anchor)
        elif kind == "congress":
            holders, as_of = await self._detail_congress_rows(sym, now=anchor)
        elif kind == "ceo":
            holders, as_of = await self._detail_ceo_rows(
                sym, ref_price=price, market_cap=market_cap, now=anchor
            )
        else:
            holders, as_of = [], None

        return SignalTickerDetailResponse(
            symbol=sym, kind=kind, company_name=company_name,
            price=price, market_cap=market_cap, as_of_date=as_of, holders=holders,
        )

    @classmethod
    def _read_full_adds(
        cls, sb: Any, chosen: Dict[str, Tuple[str, str]], *, fresh: bool = False
    ) -> Dict[str, List[Dict[str, Any]]]:
        """``whale_id → every share increase of that fund's chosen 13F`` from its stored
        filing snapshot, for the funds whose snapshot carries the list. SYNC; a failed read
        raises, like every other read behind this card.

        Kept ``_DETAIL_TTL_SECONDS`` per set of chosen filings, for the drill-downs: a big
        fund's list runs to thousands of rows and each needs one ticker out of all of them.
        The card build (``fresh``) always reads."""
        key = tuple(sorted(chosen.values()))
        held = cls._full_adds_memo
        if not fresh and held is not None and held[0] == key and (
            0 <= time.time() - held[1] < _DETAIL_TTL_SECONDS
        ):
            return held[2]
        periods = sorted({
            f"{q[0]}-Q{q[1]}" for q in (_quarter_of(day) for _, day in key) if q is not None
        })
        rows = fetch_all_rows(
            lambda: sb.table("whale_filing_snapshots")
            .select(
                "id, whale_id, group_date:trade_group->>date, adds:trade_group->adds"
            )
            .in_("whale_id", sorted({wid for wid, _ in key}))
            .in_("filing_period", periods),
            order_by="id",
            what="signals: full 13F share increases",
            page_size=_SNAPSHOT_PAGE_SIZE,
        )
        dates = dict(key)
        full = {
            str(r["whale_id"]): r["adds"]
            for r in rows
            if isinstance(r, dict) and isinstance(r.get("adds"), list)
            and r.get("group_date") and str(r["group_date"])[:10] == dates.get(str(r.get("whale_id")))
        }
        cls._full_adds_memo = (key, time.time(), full)
        return full

    def _detail_whale_rows(
        self, sym: str, *, now: Optional[datetime] = None
    ) -> Tuple[List[SignalHolderResponse], Optional[str]]:
        """The registry 13F funds that ADDED SHARES of this ticker in their latest 13F —
        the SAME reads and the SAME ``_latest_13f_groups`` / ``_latest_quarter_adds`` as the
        card, so the list is exactly its "N funds adding", and every fund is tappable.

        Per fund (deduped by CIK, the largest add kept): its weight in that filing, "New"
        for a new position, the implied-price $ estimate of the shares added, and the
        quarter END the filing reports (iOS: "Q2 2026 13F"). No weight CHANGE is sent — it
        moves with price, which is exactly what this card stopped counting."""
        now = now if now is not None else datetime.now(timezone.utc)
        try:
            sb = get_supabase()
            whales = (
                fetch_all_rows(
                    lambda: sb.table("whales")
                    .select("id, name, cik, firm_name, last_hydrated_at, last_filing_period")
                    .eq("data_source", "13f"),
                    order_by="id",
                    what="signals: 13F whale roster (detail)",
                )
            )
            roster = _whale_roster(whales)
            info: Dict[str, Dict[str, str]] = {}
            hydrated: List[str] = []
            for w in whales:
                if not isinstance(w, dict) or w.get("id") is None:
                    continue
                info[str(w["id"])] = {
                    "name": w.get("name") or "",
                    # strip: a whitespace-only firm (bad row edit) must fall
                    # through to the "13F fund" subtitle, not render blank.
                    "firm": (w.get("firm_name") or "").strip(),
                }
                if w.get("last_hydrated_at"):
                    hydrated.append(str(w["last_hydrated_at"])[:10])
            as_of = max(hydrated) if hydrated else None
            if not roster:
                return [], as_of

            floor = _quarter_floor(_expected_13f_quarter(now))
            groups = (
                fetch_all_rows(
                    lambda: sb.table("whale_trade_groups")
                    .select("id, whale_id, date")
                    .in_("whale_id", sorted(roster))
                    .gte("date", floor),
                    order_by="id",
                    what="signals: 13F trade groups since the expected quarter (detail)",
                )
            )
            chosen = _latest_13f_groups(roster, groups, now=now)
            if not chosen:
                return [], as_of

            # Class-share tickers are stored with either delimiter; read both forms. BOTH
            # actions, for the same stale-pair refusal the card applies.
            variants = sorted({sym, sym.replace("-", ".")})
            trades = (
                fetch_all_rows(
                    lambda: sb.table("whale_trades")
                    .select(
                        "id, whale_id, trade_group_id, ticker, company_name, action, "
                        "trade_type, amount, new_allocation, date"
                    )
                    .in_("trade_group_id", sorted(chosen))
                    .in_("ticker", variants),
                    order_by="id",
                    what="signals: latest-quarter 13F trades for this ticker",
                )
            )
            funds = _latest_quarter_adds(
                roster, chosen,
                _with_full_adds(chosen, trades, self._read_full_adds(sb, chosen), only=sym),
            ).get(sym, {})

            rows: List[SignalHolderResponse] = []
            for add in funds.values():
                who = info.get(add.whale_id, {"name": "", "firm": ""})
                rows.append(SignalHolderResponse(
                    whale_id=add.whale_id,
                    name=who["name"],
                    # Person-fronted whales carry their firm here ("Bridgewater
                    # Associates" under "Ray Dalio") so the name never appears
                    # without the firm; generic label only when no firm exists.
                    subtitle=who["firm"] or "13F fund",
                    # The 13F row's `date` is the QUARTER END its filing reports holdings
                    # for (FMP's institutional-ownership `date`), never the day the 13F was
                    # filed; disclosure_date stays None (congress-only). iOS labels it by
                    # quarter: "Q2 2026 13F".
                    transaction_date=add.quarter_end or None,
                    allocation_percent=add.new_allocation,
                    allocation_change=None,
                    is_new_position=add.trade_type == "New",
                    amount_est=add.amount,
                    action="BOUGHT",
                ))
            rows.sort(key=_whale_row_rank)
            return rows[:_DETAIL_ROWS], as_of
        except Exception as exc:  # noqa: BLE001
            # RE-RAISE (don't swallow to []): a Supabase failure must propagate so
            # get_ticker_detail raises SignalDetailUnavailable (uncached → a 503 the app
            # offers Retry on) and the next tap retries — swallowing to [] here would pin an empty screen for the 10-min
            # cache TTL even after Supabase recovers. A genuine "no funds adding"
            # returns [] normally above (and is legitimately cached).
            logger.warning(
                "Whale detail for %s failed: %s: %s", sym, type(exc).__name__, exc
            )
            raise

    async def _detail_congress_rows(
        self, sym: str, *, now: Optional[datetime] = None
    ) -> Tuple[List[SignalHolderResponse], Optional[str]]:
        """Members who bought this ticker — SAME FMP feed + 30d disclosure window as
        the card. ONE row per DISTINCT MEMBER (so the count matches the card's
        "N members disclosed buys"), showing the newest trade of their most recent filing.
        Tappable only for the ~8 politicians in our registry."""
        senate, house = await asyncio.gather(
            self.fmp.get_senate_latest(_CONGRESS_FEED_ROWS),
            self.fmp.get_house_latest(_CONGRESS_FEED_ROWS),
            return_exceptions=True,
        )
        # This list must match the card's distinct-member count. A truncated feed
        # would silently drop members from the drill-down while the card claims a
        # higher number, so an incomplete fetch yields NO rows, not short ones.
        for label, res in (("senate", senate), ("house", house)):
            if isinstance(res, BaseException):
                logger.warning(
                    "Congress detail for %s: %s feed incomplete (%s: %s) — "
                    "returning no rows rather than a short list",
                    sym, label, type(res).__name__, res,
                )
                # RAISE, not `return [], None`: get_ticker_detail caches a normal
                # return for the 10-min TTL, so a transient FMP failure would pin
                # "no members bought" on screen. Raising yields an uncached
                # SignalDetailUnavailable (a 503 with Retry) and the next tap retries
                # (same contract as whale / ceo).
                raise res
        reg = await asyncio.to_thread(self._congress_registry_map)
        now = now if now is not None else datetime.now(timezone.utc)

        # The card's own rows (`_congress_buy_rows`: purchases only, same window, same
        # undated-row rule, same member key), narrowed to this ticker — then ONE row per
        # member. So the list length IS the card's "N members". A filing of December 22, 2026
        # listed one member's Alphabet buys from 2019 to 2026: the newest trade stands for it.
        best: Dict[str, Tuple[str, str, _CongressBuy]] = {}
        for buy in _congress_buy_rows(senate, house, now=now):
            if buy.symbol != sym:
                continue
            traded = _congress_trade_day(buy)
            prev = best.get(buy.member)
            if prev is not None and (buy.disclosure, traded) <= prev[:2]:
                continue  # first-seen on ties
            best[buy.member] = (buy.disclosure, traded, buy)

        entries: List[SignalHolderResponse] = []
        for _, traded, buy in best.values():
            row = buy.row
            low, high = parse_congress_amount_bounds(row.get("amount") or "")
            amount_range = format_amount_range(low, high) if (low or high) else None
            entries.append(SignalHolderResponse(
                # The House feed names Crenshaw "Daniel" and his `office` "Dan Crenshaw", the
                # registry's name. Full names only, both times: never the surname alone.
                whale_id=(
                    reg.get((buy.chamber, _norm_name(buy.name)))
                    or reg.get((buy.chamber, _norm_name(row.get("office"))))
                ),
                name=buy.name,
                subtitle=_congress_subtitle(buy, traded),
                transaction_date=traded or None,
                disclosure_date=buy.disclosure or None,
                amount_range=amount_range,
                owner=(str(row.get("owner") or "").strip() or None),
                action="BOUGHT",
            ))
        entries.sort(key=lambda r: (r.disclosure_date or ""), reverse=True)
        as_of = max((r.disclosure_date for r in entries if r.disclosure_date), default=None)
        return entries[:_DETAIL_ROWS], as_of

    async def _detail_ceo_rows(
        self,
        sym: str,
        *,
        ref_price: Optional[float] = None,
        market_cap: Optional[float] = None,
        now: Optional[datetime] = None,
    ) -> Tuple[List[SignalHolderResponse], Optional[str]]:
        """The CEO purchases behind this ticker's CEO Buys row — the SAME filters and
        price band as the card, so the rows add up to the card's dollar figure. One row
        per (CEO, trade day), summed across that day's fills.

        No try/except on purpose (the same contract as the whale and congress branches):
        an FMP failure must propagate so ``get_ticker_detail`` raises an uncached
        ``SignalDetailUnavailable`` (a 503 with Retry) and the next tap retries. A genuine
        "no CEO buys" returns ``[]`` and is legitimately cached.
        """
        now = now if now is not None else datetime.now(timezone.utc)
        since = (now - timedelta(days=_CEO_WINDOW_DAYS)).strftime("%Y-%m-%d")
        rows = await self.fmp.get_insider_trades_since(
            since,
            transaction_type="P-Purchase",
            symbol=sym,
            page_size=_CEO_DETAIL_PAGE_SIZE,
            max_pages=_CEO_DETAIL_MAX_PAGES,
        )
        candidates = [b for b in _extract_ceo_buys(rows, now=now) if b.symbol == sym]
        price = _finite_float(ref_price)
        cap = _finite_float(market_cap)
        if candidates and (price is None or price <= 0):
            # The profile header failed, but here the price is not decoration: it is the
            # reference the card's plausibility band ran against. Use the card's own source;
            # without ANY reference, raise (uncached) rather than list rows the card rejected.
            quotes = await price_source(self).get_quotes_list([sym])
            quote = next((q for q in quotes or [] if isinstance(q, dict)
                          and _canonical_symbol(q.get("symbol")) == sym), None)
            price = _finite_float(quote.get("price")) if quote else None
            cap = cap if cap is not None else (_finite_float(quote.get("marketCap")) if quote else None)
            if price is None or price <= 0:
                raise FMPUnavailableException(
                    f"CEO detail {sym}: no reference price for the plausibility band"
                )
        buys = [
            b for b in candidates
            if _ceo_price_plausible(b.price, price)
            and not (cap is not None and cap > 0 and b.dollars > _CEO_MAX_MCAP_SHARE * cap)
        ]
        grouped: Dict[Tuple[str, str], List[_CeoBuy]] = {}
        for b in buys:
            grouped.setdefault((b.reporter, b.transaction_date or b.filing_date), []).append(b)

        holders: List[SignalHolderResponse] = []
        for (_, day), fills in grouped.items():
            first = fills[0]
            dollars = sum(b.dollars for b in fills)
            shares = sum(b.shares for b in fills)
            holders.append(SignalHolderResponse(
                whale_id=None,
                name=normalize_insider_name(first.name_raw),
                subtitle=ceo_role_label(first.title_raw),
                transaction_date=first.transaction_date or None,
                disclosure_date=max(b.filing_date for b in fills),
                amount_est=round(dollars, 2) + 0.0 if math.isfinite(dollars) else None,
                shares=round(shares, 4) + 0.0 if math.isfinite(shares) else None,
                action="BOUGHT",
            ))
        holders.sort(key=lambda h: h.name)
        holders.sort(key=lambda h: -(h.amount_est or 0.0))
        holders.sort(key=lambda h: h.transaction_date or h.disclosure_date or "", reverse=True)
        as_of = max((b.filing_date for b in buys), default=None)
        return holders[:_DETAIL_ROWS], as_of

    def _congress_registry_map(self) -> Dict[Tuple[str, str], str]:
        """(chamber, normalized-name) → whale_id for our tracked politicians (~8).

        Chamber-scoped + order-sensitive keys prevent deep-linking a tap to the WRONG
        member (a Senate and a House "John Smith", or First/Last permutations). A
        genuine collision (two registry rows → one key) is logged and the FIRST kept,
        so a bad registry entry is visible rather than silently shadowing another."""
        try:
            sb = get_supabase()
            rows = (
                sb.table("whales")
                .select("id, name, fmp_name, data_source")
                .in_("data_source", ["congressional_house", "congressional_senate"])
                .limit(500)
                .execute()
                .data
                or []
            )
            m: Dict[Tuple[str, str], str] = {}
            for r in rows:
                wid = r.get("id")
                if wid is None:
                    continue
                chamber = "house" if "house" in (r.get("data_source") or "") else "senate"
                for nm in (r.get("fmp_name"), r.get("name")):
                    k = _norm_name(nm)
                    if not k:
                        continue
                    key = (chamber, k)
                    prev = m.get(key)
                    if prev is not None and prev != str(wid):
                        logger.warning(
                            "Congress registry name collision on %s: keeping whale_id=%s, "
                            "ignoring %s (name=%r)", key, prev, wid, r.get("name"),
                        )
                        continue
                    m[key] = str(wid)
            return m
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Congress registry map failed: %s: %s", type(exc).__name__, exc
            )
            return {}


# ── Singleton ─────────────────────────────────────────────────────────

_service: Optional[SignalsService] = None


def get_signals_service() -> SignalsService:
    global _service
    if _service is None:
        _service = SignalsService()
    return _service
