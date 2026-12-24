"""
Revenue Breakdown service — fetches product segmentation + income statement
from FMP, groups small segments into "Other", and caches the result in
Supabase for 24 hours (or until next earnings date).

Matches the iOS RevenueBreakdownData struct.
"""

import asyncio
import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from app.services._earnings_common import next_pending_earnings_date
from app.services.asset_class import profile_is_fund
from app.services._stale_while_revalidate import (
    KIND_STATEMENT,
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
from app.utils.period_labels import annual_fiscal_year
from app.utils.segment_names import OTHER_SEGMENT_NAME, display_segment_name
from app.integrations.fmp import FMPUnavailableException, get_fmp_client
from app.schemas.revenue_breakdown import (
    RevenueBreakdownResponse,
    RevenueSourceSchema,
)

logger = logging.getLogger(__name__)

# ── In-memory cache ───────────────────────────────────────────────
_cache: Dict[str, Tuple[float, Any]] = {}
_CACHE_TTL = 300  # 5 minutes
# A DEGRADED build (see `RevenueBreakdownResponse.degraded`) is never written to Supabase
# and lives this long in memory only — long enough to absorb a burst of views, short enough
# that the next visit retries the feed that failed instead of re-serving the partial card.
_DEGRADED_CACHE_TTL = 60


def _cache_get(key: str) -> Optional[Any]:
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, value = entry
    if time.time() - ts > _CACHE_TTL:
        del _cache[key]
        return None
    return value


# Hard cap on the in-memory tier. Without it this dict grew with the number of DISTINCT
# keys ever requested and was never pruned: `_cache_get` only deletes an entry when that
# SAME key is read again after expiry, so a ticker fetched once and never revisited stayed
# resident for the life of the process. Across ~17 services on a long-lived Railway
# container that is a slow leak whose only resolution is an OOM restart — which drops every
# in-flight report with it. Bounded LRU-ish: evict from the head (least recently WRITTEN).
_CACHE_MAX_ENTRIES = 1024


def _cache_set(key: str, value: Any, ttl: Optional[float] = None) -> None:
    # A shorter `ttl` is stored as a BACKDATED stamp (home_dashboard_service's pattern), so
    # `_cache_get` keeps one expiry rule and the entry shape stays `(stamp, value)`.
    stamp = time.time()
    if ttl is not None and ttl < _CACHE_TTL:
        stamp -= _CACHE_TTL - max(ttl, 0)
    _cache.pop(key, None)
    _cache[key] = (stamp, value)
    if len(_cache) > _CACHE_MAX_ENTRIES:
        for _old in list(_cache.keys())[: len(_cache) - _CACHE_MAX_ENTRIES]:
            _cache.pop(_old, None)


# ── In-flight deduplication ───────────────────────────────────────
# Prevents thundering herd: if two requests arrive for the same ticker
# while the cache is cold, only one FMP fetch runs; the other awaits.
_inflight: Dict[str, asyncio.Future] = {}


# ── Ticker validation ────────────────────────────────────────────
_TICKER_RE = re.compile(r"^[A-Z]{1,5}(-[A-Z]{1,2})?$")


def _validate_ticker(ticker: str) -> str:
    """Validate and normalize ticker symbol. Raises ValueError if invalid."""
    ticker = ticker.upper().strip()
    if not _TICKER_RE.match(ticker):
        raise ValueError(f"Invalid ticker symbol: {ticker!r}")
    return ticker


# ── Helpers ───────────────────────────────────────────────────────

def _as_list(payload: Any) -> List[Dict[str, Any]]:
    """Normalize an FMP payload to a list of record dicts.

    ``FMPClient._make_request`` is typed ``-> Any`` ("list or dict"). A bare dict
    (an FMP error shape returned with a 200) would make ``income_raw[0]`` raise
    ``KeyError`` and iteration yield string keys → a bare 502 for the section.
    """
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if payload:
        logger.warning(
            "revenue_breakdown: expected a list from FMP, got %s — degrading to empty",
            type(payload).__name__,
        )
    return []


def _record_year(record: Dict[str, Any]) -> str:
    """Fiscal/calendar year of an FMP record as a string, or "" when unknown.

    Used to PAIR a product-segmentation record with the income statement for the
    same fiscal year, and as the card's "FY" label. Prefers ``fiscalYear`` (present on the
    stable segmentation payload), then ``calendarYear``, then the period-end date. Null-safe.

    2026-12-21: the shared fiscal-year rule (`period_labels.annual_fiscal_year`) for the two
    ends it covers — a ``fiscalYear`` that only repeats the end-date year of a Jan 1-7 close
    (a 52/53-week December filer: FY2025 ending 2026-01-03 is 2025), and a date with no year
    field (the year of ``date - 7 days``) — so this card names the year Growth and Profit Power
    name. A ``calendarYear`` still wins over the date, as before.
    """
    fiscal = str(record.get("fiscalYear") or "").strip()
    if len(fiscal) == 4 and fiscal.isdigit():
        return annual_fiscal_year(record)
    if fiscal:
        return fiscal
    calendar = record.get("calendarYear")
    if calendar:
        return str(calendar)
    date_str = record.get("date") or ""
    if len(date_str) < 4:  # a non-string date raises TypeError here, as it always has: callers log it
        return ""
    return annual_fiscal_year({"date": date_str}) or date_str[:4]


def _year_or_blank(record: Dict[str, Any], ticker: str = "") -> str:
    """`_record_year`, or "" for a row whose period-end date is not a string (2026-12-21): a
    malformed upstream row is skipped with a WARNING, never the whole card's failure."""
    try:
        return _record_year(record)
    except (TypeError, ValueError) as exc:
        logger.warning(
            "[revenue-seg-bad-year] %s: a statement row's year is unreadable (%s: %s) — the row "
            "is skipped", ticker or "?", type(exc).__name__, exc,
        )
        return ""


def _safe_float(record: Dict[str, Any], key: str, default: float = 0.0) -> float:
    """Safely extract a float value, returning *default* on None/error."""
    val = record.get(key)
    if val is None:
        return default
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (ValueError, TypeError, OverflowError):  # a JSON integer can exceed any float
        return default


def _safe_float_opt(record: Dict[str, Any], key: str) -> Optional[float]:
    """Like `_safe_float`, but returns None instead of a substitute value.

    Used for the composition fields (`netIncome`, `revenue`). Their whole purpose is to
    replace a wrong DERIVED number with a reported one, so "upstream did not report it"
    has to stay distinguishable from "upstream reported zero" — a 0.0 default here would
    render a company as having earned exactly nothing, which is precisely the class of
    fabricated-number bug this change exists to remove.
    """
    val = record.get(key)
    if val is None:
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (ValueError, TypeError, OverflowError):  # a JSON integer can exceed any float
        return None


# Keys that are metadata, not segment names, in FMP segmentation response
_SEGMENT_META_KEYS = {"date", "symbol", "reportedCurrency", "cik", "fillingDate",
                      "acceptedDate", "calendarYear", "period", "link", "finalLink",
                      "fiscalYear", "data"}

# Minimum percentage of total revenue for a segment to keep its own name
_OTHER_THRESHOLD_PCT = 5.0

# ── Reconciling the segments to REPORTED revenue (2026-09-17) ────────────────────
# FMP's product segmentation is a mix HINT, not the revenue. Surveyed live across 22 large
# caps: INTC's four segments sum to 134% of revenue (Intel Foundry's $17.7B of sales to
# Intel's own product groups, with an explicit "Intersegment Eliminations" row we used to
# DROP as "negative"); AMD 111% ("Gaming" listed inside "Client and Gaming"); CAT 172%
# (a "Reportable Subsegments" total line); while KO covers 78%, BA 46% and Ford 7% (only
# "Ford Credit"). The card stacked whatever it was given, so INTC's revenue bar towered
# over its costs in a loss year and Ford's shrank to a sliver. The income statement's
# `revenue` is the authority; the stack is reconciled to it with an EXPLICIT item.
_RECONCILE_TOLERANCE = 0.03      # ±3%: ordinary FMP rounding (LMT −0.9%, XOM −2.1%) is left alone
_MIN_SEGMENT_COVERAGE = 0.50     # below this the "breakdown" is one segment of many — not a breakdown
_UNALLOCATED_NAME = "Unallocated"
# A lender's segments are net of interest and FMP's revenue is gross, so the gap is the interest
# it pays, not revenue nobody allocated: JPMorgan FY2025 $101.2B against $97.9B of interest, BAC
# about $75B against $78B. It must earn more interest than it pays, so a REIT or a utility whose
# gap happens to match its interest bill keeps "Unallocated", and so does a lender whose interest
# income FMP zero-filled.
_INTEREST_GAP_NAME = "Interest Paid and Other"
_INTEREST_GAP_MIN_SHARE = 0.10   # interest paid, as a share of reported revenue
_INTEREST_GAP_TOLERANCE = 0.10   # how far the gap may sit from the interest paid
_ELIMINATION_RE = re.compile(r"eliminat|intersegment|inter-segment|reconcil|corporate (?:items|adjust)", re.I)
# "Total …" and the CAT "Reportable Subsegments" line by prefix; "Consolidated" only when
# it names a total (a segment can be "Consolidated Edison Company of New York"); a bare
# "Revenue(s)" / "Net revenue" only as an EXACT name — "Revenue from Services" is a segment.
# 2026-12-20: the XBRL members that mean "the segment(s)" ("Reportable Segment", "Operating
# Segments", "Segment", "Reportable Segment, Aggregation before Other Operating Segment") name no
# business either — ENPH and PL read "Reportable Segment powers the entire top line", and beside
# its own parts such a row doubles the stack. Only when the WHOLE name is made of those words.
_TOTAL_LIKE_RE = re.compile(
    r"^total\b|^reportable subsegments?$|^segment totals?$|^consolidated (?:revenues?|total|net)\b|^(?:net )?revenues?$"
    r"|^(?:(?:single|one|all|total|reportable|operating|business)\s+)*segments?(?:,\s*aggregation\b.*)?$",
    re.I,
)
# Catch-all names: real rows beside named segments (INTC, CAT keep "Other Segments"), but no
# breakdown when nothing else is left — DELL's newest year held only "Other Segments" (98%) and
# "Other", and the report called that its top business (2026-12-20).
_CATCH_ALL_SEGMENT_RE = re.compile(
    r"^(?:(?:all )?other(?: (?:operating|reportable|business))?(?: segments?)?|unallocated)$", re.I,
)
# The cache row carries the reconciled stack. Rows written before reconciliation existed
# hold the gross / thin stacks and must rebuild rather than serve for up to 24 h.
# v3 (2026-09-30): one merged "Other" row (a literal "Other" segment plus the folded small
# ones used to ship as TWO "Other" rows), and an income-statement failure is no longer
# stored as an all-zero card — a v2 row may BE that zero card, so v2 rows rebuild.
# v4 (2026-09-30, round 2): a LONE case/space variant ("other", " Other ") is renamed to
# exactly "Other" too — a v3 row may still carry the raw spelling, which iOS doubles —
# and a v3 row may have been stored after a SWALLOWED calendar failure (no next-earnings
# bound); the calendar is now fetched with raise_errors=True, so that build is degraded.
# v5 (2026-11-06): a lender's interest gap is named (`_INTEREST_GAP_NAME`), not "Unallocated".
# v6 (2026-12-20): a year that names no business is the Total Revenue bar; a v5 row may carry
# "Reportable Segment" or "Other Segments" as the whole company.
# v7 (2026-12-21, Financials deep check): a thin / unnamed / non-positive-revenue segmentation
# year that LAGS the income statement no longer labels the card with that older year's totals
# (the newest income does); revenue <= 0 is the Total Revenue bar, never segments beside a
# plug computed from the signed figure; a stack whose every row is under 5% is no breakdown; a
# sub-line under 5% is dropped before the fold (it read as invented eliminations), matched by
# whole words; a fiscalYear echoing a Jan 1-7 close's year is the prior year. A v6 row may
# hold any of them.
# v8 (2026-12-24, OTHER-1): the total-line, catch-all and "Other" checks read a name the way a
# reader sees it, without the XBRL member suffix (`_reads_as_other`, `app.utils.segment_names`):
# "Other [member]" merges into the one "Other", a year of suffixed catch-alls only
# ("Other Segments [member]") is the Total Revenue bar, and "Reportable Subsegments [member]"
# is a total line. A v7 row may hold a second "Other" or a suffixed catch-all as a business.
_RB_PAYLOAD_VERSION = 8
_VERSION_KEY = "payload_version"

_TOTAL_REVENUE_NAME = "Total Revenue"


def _is_placeholder_only(resp: RevenueBreakdownResponse) -> bool:
    """True for the "no revenue data at all" card: the single 0.0 Total Revenue bar with
    no reported revenue behind it. That card says "we know nothing", so it must never be
    stored for 24 h as though it were a measurement — whatever built it. A REPORTED zero
    or negative revenue (pre-revenue biotech, a negative-revenue filer) also draws the 0.0
    bar but carries `reported_revenue`, and is genuine data that may be cached."""
    srcs = resp.revenue_sources
    return (
        resp.reported_revenue is None
        and len(srcs) == 1
        and srcs[0].name == _TOTAL_REVENUE_NAME
        and srcs[0].value == 0.0
    )


# ── Fund-shaped empty builds (2026-10-01) ─────────────────────────────────────────
# A fund (VB, SPY …) that reaches this card has no income statement and no product
# segmentation: FMP answers both with a genuine 200 []. That build is the placeholder card
# marked `income_statement_empty`, which the gates below refuse — correct for an operating
# company (the empty answer may be an outage), but for a fund it is the permanent answer,
# so every view of a fund rebuilt it from FMP every 60 s. The ONE extra shape the cache
# admits is that exact empty card, and only when a POSITIVE fund flag on the FMP profile,
# fetched for this build, says so — never inferred from the empty answer itself. The row
# carries `security_kind: "fund"`; a reader admits the shape only with that marker, so an
# unmarked placeholder row (whoever wrote it) is still refused. The response itself is
# unchanged: iOS still sees `degraded == ["income_statement_empty"]`.
_SECURITY_KIND_KEY = "security_kind"
_SECURITY_KIND_FUND = "fund"
_FUND_SHAPE_DEGRADED = ["income_statement_empty"]


def _is_fund_shape(resp: RevenueBreakdownResponse) -> bool:
    """True for exactly the card a fund builds: the placeholder bar, and no degraded reason
    but `income_statement_empty` (so the segmentation and calendar legs both answered)."""
    return list(resp.degraded) == _FUND_SHAPE_DEGRADED and _is_placeholder_only(resp)


def _is_cacheable(resp: RevenueBreakdownResponse, fund_shape: bool = False) -> bool:
    """The Supabase tier stores only complete builds (see `RevenueBreakdownResponse.degraded`).

    ``fund_shape`` (the build's profile positively says fund, or the stored row carries the
    fund marker) admits ONE more shape: the empty fund card (`_is_fund_shape`). It never
    admits any other degraded or placeholder build."""
    if not resp.degraded and not _is_placeholder_only(resp):
        return True
    return bool(fund_shape) and _is_fund_shape(resp)


@dataclass
class _RevenueBuild:
    """`_build_revenue_breakdown_full`'s answer. ``statements_answered_empty`` is True only
    when the RAW income-statement AND product-segmentation answers were both exactly ``[]``
    (checked before `_as_list` drops junk rows: a list of junk rows is malformed upstream
    data, not a fund)."""

    response: RevenueBreakdownResponse
    next_earnings: Optional[str]
    statements_answered_empty: bool = False


def _explicit_eliminations(record: Dict[str, Any]) -> float:
    """Magnitude of the NEGATIVE rows FMP labels as eliminations / reconciling items.

    `_extract_segments` drops every negative row (a negative segment is not revenue); this
    reads the same record for the one negative that carries meaning — INTC FY2025
    "Intersegment Eliminations": −17,683,000,000 — so the builder can cross-check the gap
    it derives. Other negatives (CAT's "Power & Energy": −5.06B, a mangled feed row) are
    not eliminations and stay ignored. Returns 0.0 when there is none.
    """
    segment_dict = record.get("data")
    if not isinstance(segment_dict, dict):
        segment_dict = {k: v for k, v in record.items() if k not in _SEGMENT_META_KEYS}
    total = 0.0
    for key, val in segment_dict.items():
        try:
            amount = float(val)
        except (ValueError, TypeError, OverflowError):
            continue
        # Whatever the sign: a feed that books the row as +17.68B means the same thing.
        if math.isfinite(amount) and amount != 0 and _ELIMINATION_RE.search(str(key)):
            total += abs(amount)
    return total


def _gap_is_interest(
    gap: float, revenue: float, interest_expense: Optional[float], interest_income: Optional[float],
) -> bool:
    """Whether a stack's shortfall from revenue is the interest a lender pays."""
    if interest_expense is None or interest_income is None or gap <= 0:
        return False
    if not math.isfinite(interest_expense) or not math.isfinite(interest_income):
        return False
    return (
        interest_income > interest_expense
        and interest_expense >= revenue * _INTEREST_GAP_MIN_SHARE
        and abs(gap - interest_expense) <= interest_expense * _INTEREST_GAP_TOLERANCE
    )


#: Rows the service BUILDS (the merged / folded bucket and the two gap rows): never a "sub-line"
#: of another segment, whatever their names contain.
_NEVER_SUB_LINE = frozenset({"other", _UNALLOCATED_NAME.lower(), _INTEREST_GAP_NAME.lower()})


def _normal_segment_name(name: Any) -> str:
    return " ".join(str(name or "").split()).lower()


def _is_sub_line(part: str, whole: str) -> bool:
    """Whether segment name ``part`` (normalised) is a WORD-bounded piece of ``whole`` (AMD's
    "gaming" in "client and gaming"). A raw substring test (before 2026-12-21, RB-4) also matched
    "ai" in "retail" and "other" in "mother & baby"; a built row is never a sub-line."""
    if not part or part in _NEVER_SUB_LINE:
        return False
    return re.search(rf"(?<!\w){re.escape(part)}(?!\w)", whole) is not None


def _drop_raw_sub_line(
    segments: List[Tuple[str, float]], reported_revenue: Optional[float], ticker: str = "",
) -> List[Tuple[str, float]]:
    """The sub-line rule on the RAW rows, before small ones are folded into "Other" (2026-12-21,
    RB-3): a sub-line under 5% of the stack was folded first, its name lost, and the double
    count then showed as invented intersegment eliminations. Only when the raw stack is above
    revenue by more than the tolerance, and only a drop that lands within it is kept."""
    if (reported_revenue is None or not math.isfinite(reported_revenue)
            or reported_revenue <= 0 or not segments):
        return segments
    raw_sum = sum(v for _, v in segments)
    if raw_sum / reported_revenue - 1.0 <= _RECONCILE_TOLERANCE:
        return segments
    names = [_normal_segment_name(n) for n, _ in segments]
    for i, (name, value) in enumerate(segments):
        if not any(j != i and _is_sub_line(names[i], names[j]) for j in range(len(segments))):
            continue
        trial_sum = raw_sum - value
        if trial_sum > 0 and abs(trial_sum / reported_revenue - 1.0) <= _RECONCILE_TOLERANCE:
            logger.info("[revenue-seg-subline] %s: dropped %r (%.3g) before the fold — a sub-line "
                        "of a listed segment; the rest reconcile to revenue", ticker, name, value)
            return segments[:i] + segments[i + 1:]
    return segments


def _reconcile_segments(
    sources: List[RevenueSourceSchema],
    reported_revenue: Optional[float],
    explicit_eliminations: float = 0.0,
    ticker: str = "",
    interest_expense: Optional[float] = None,
    interest_income: Optional[float] = None,
) -> Tuple[List[RevenueSourceSchema], Optional[float], str]:
    """Fit the segment stack to reported revenue. Returns (sources, eliminations, outcome).

    outcome ∈ {"exact", "gross", "subline", "interest", "unallocated", "thin", "unreconciled"}:
      * within ±3% → untouched ("exact");
      * sum ABOVE revenue → first try dropping a segment whose name is a sub-line of another
        ("Gaming" inside "Client and Gaming" — AMD lands exactly on revenue once it goes);
        otherwise the stack is gross of intersegment sales and the excess is returned as
        `eliminations` (a positive magnitude) for iOS to draw as the first waterfall step
        ("gross"). The segments themselves stay AS REPORTED — INTC's CCG really did sell
        $32.2B — and the eliminations line is what makes the legend add to 100%;
      * sum BELOW revenue by about the interest paid → the gap is that interest
        (`_INTEREST_GAP_NAME`), whatever the coverage: a lender's segments are net ("interest");
      * sum BELOW revenue but covering ≥ 50% → an explicit "Unallocated" segment closes
        the gap ("unallocated"). Below 50% the feed listed one segment of many (Ford:
        "Ford Credit" 7%), which is not a breakdown: return [] so the caller falls back to
        the single Total Revenue bar ("thin");
      * no usable reported revenue → nothing to reconcile against ("unreconciled").
    Never changes a reported segment's value.
    """
    if not sources:
        return sources, None, "unreconciled"
    if reported_revenue is None or not math.isfinite(reported_revenue) or reported_revenue <= 0:
        return sources, None, "unreconciled"

    pos_sum = sum(s.value for s in sources)
    if pos_sum <= 0:
        return sources, None, "unreconciled"
    ratio = pos_sum / reported_revenue
    if abs(ratio - 1.0) <= _RECONCILE_TOLERANCE:
        return sources, None, "exact"

    if ratio > 1.0:
        # Sub-line double count: keep the drop only if it actually reconciles. Word-bounded,
        # and never a row this service built (`_is_sub_line`, 2026-12-21).
        names = [_normal_segment_name(s.name) for s in sources]
        for i, s in enumerate(sources):
            if any(j != i and _is_sub_line(names[i], names[j]) for j in range(len(sources))):
                trial = [t for j, t in enumerate(sources) if j != i]
                trial_sum = sum(t.value for t in trial)
                if trial_sum > 0 and abs(trial_sum / reported_revenue - 1.0) <= _RECONCILE_TOLERANCE:
                    logger.info("[revenue-seg-subline] %s: dropped %r (%.3g) — a sub-line of a "
                                "listed segment; the rest reconcile to revenue",
                                ticker, s.name, s.value)
                    return trial, None, "subline"
        eliminations = pos_sum - reported_revenue
        if explicit_eliminations > 0 and abs(explicit_eliminations - eliminations) > 0.05 * eliminations:
            logger.warning("[revenue-seg-eliminations-mismatch] %s: FMP eliminations row %.4g vs "
                           "derived gap %.4g — using the derived gap so the card reconciles",
                           ticker, explicit_eliminations, eliminations)
        else:
            logger.info("[revenue-seg-gross] %s: segments %.4g vs revenue %.4g — %.4g of "
                        "intersegment sales eliminated", ticker, pos_sum, reported_revenue, eliminations)
        return sources, eliminations, "gross"

    # ratio < 1
    gap = reported_revenue - pos_sum
    if _gap_is_interest(gap, reported_revenue, interest_expense, interest_income):
        logger.info("[revenue-seg-interest] %s: segments cover %.0f%% of revenue — the gap of "
                    "%.4g is the %.4g of interest paid", ticker, ratio * 100, gap, interest_expense)
        return sources + [RevenueSourceSchema(name=_INTEREST_GAP_NAME, value=gap)], None, "interest"
    if ratio < _MIN_SEGMENT_COVERAGE:
        logger.warning("[revenue-seg-thin] %s: segments cover %.0f%% of revenue — not a "
                       "breakdown; falling back to Total Revenue", ticker, ratio * 100)
        return [], None, "thin"
    logger.info("[revenue-seg-unallocated] %s: segments cover %.0f%% of revenue — %.4g unallocated",
                ticker, ratio * 100, gap)
    return sources + [RevenueSourceSchema(name=_UNALLOCATED_NAME, value=gap)], None, "unallocated"


def is_catch_all_segment(name: Any) -> bool:
    """True for a segment name that tells a reader nothing: a catch-all ("Other Segments", "All
    Other", "Unallocated") or a member that only means "the segment" ("Reportable Segment")."""
    text = " ".join(str(name or "").split())
    return bool(_CATCH_ALL_SEGMENT_RE.match(text) or _TOTAL_LIKE_RE.search(text))


def _reads_as_other(name: Any) -> bool:
    """True for a raw key a reader sees as the catch-all "Other": a bare "Other" in any case or
    spacing, and a member key whose cut name reads "other" ("Other [member]", "OTHER [member]",
    "OtherMember" — `display_segment_name`). Before 2026-12-24 (OTHER-1) the merge below matched
    only the bare spellings, so a suffixed one stayed a second row beside the breakdown's own
    "Other" and was ranked like a business line."""
    return str(display_segment_name(str(name or ""))).strip().lower() == OTHER_SEGMENT_NAME.lower()


def _reads_as_catch_all(name: Any) -> bool:
    """`is_catch_all_segment` on the name a reader sees (the XBRL member suffix cut):
    "Other Segments [member]" and "Reportable segments [member]" name no business either."""
    return is_catch_all_segment(display_segment_name(str(name or "")))


def _reads_as_total_line(name: Any) -> bool:
    """`_TOTAL_LIKE_RE` on the name a reader sees: "Reportable Subsegments [member]" is the same
    total line as "Reportable Subsegments" (CAT). The collector's prior-year values
    (`_raw_segment_values`) drop the same rows, so both years are summed alike."""
    return bool(_TOTAL_LIKE_RE.search(str(display_segment_name(str(name or ""))).strip()))


def names_no_segment(record: Dict[str, Any], reported_revenue: Optional[float] = None) -> bool:
    """True when a segmentation record HOLDS positive rows but `_extract_segments` (given the same
    ``reported_revenue``) answers [] for it: none of them names a business (`is_catch_all_segment`),
    or — 2026-12-21, RB-6 — every one is under 5% of the stack, so all that is left is one "Other".
    Told apart from a record with no usable row at all: that year was not reported, this one was,
    under placeholder names (or in pieces too small to name)."""
    found = False
    for key, val in _segment_items(record).items():
        try:
            amount = float(val)
        except (ValueError, TypeError, OverflowError):
            continue
        if not math.isfinite(amount) or amount <= 0 or 1900 <= amount <= 2100:
            continue
        if _ELIMINATION_RE.search(str(key)):
            continue
        found = True
        break
    return found and not _extract_segments(record, reported_revenue)


def _extract_segments(
    record: Dict[str, Any], reported_revenue: Optional[float] = None, ticker: str = "",
) -> List[RevenueSourceSchema]:
    """
    Extract revenue segments from an FMP product-segmentation record.

    FMP stable API returns:
      {"symbol": "AAPL", "fiscalYear": 2025, "date": "...", "data": {"iPhone": 209586000000, ...}}
    Segments live inside the nested "data" dict.
    Falls back to flat-key extraction if "data" is absent.

    IMPORTANT: The nested "data" dict may also contain metadata keys like
    "fiscalYear" (value: 2025) that must be filtered out — otherwise a year
    like 2025 gets treated as a $2K revenue segment and poisons percentages.

    ``reported_revenue`` (the paired year's income-statement revenue; optional) lets the
    sub-line rule run on the raw rows before the 5% fold (`_drop_raw_sub_line`, 2026-12-21).
    A stack whose every row folds into "Other" is no breakdown: [] (RB-6).
    """
    # Prefer nested "data" dict (stable API format)
    segment_dict = record.get("data")
    if isinstance(segment_dict, dict):
        # Filter metadata keys even inside the nested "data" dict
        segment_dict = {k: v for k, v in segment_dict.items() if k not in _SEGMENT_META_KEYS}
    else:
        # Fallback: treat top-level keys minus metadata as segments
        segment_dict = {k: v for k, v in record.items() if k not in _SEGMENT_META_KEYS}

    segments: List[Tuple[str, float]] = []
    for key, val in segment_dict.items():
        try:
            amount = float(val)
        except (ValueError, TypeError, OverflowError):
            continue
        if not math.isfinite(amount):
            continue  # NaN/Inf segment -> REQUIRED RevenueSourceSchema.value -> 500
        if amount <= 0:
            continue  # skip zero/negative segments (eliminations are read separately)
        # An eliminations / reconciling row is never revenue, even when the feed signs it
        # POSITIVE — stacked, it would double the very amount it is meant to remove.
        if _ELIMINATION_RE.search(str(key)):
            logger.info("[revenue-seg-elimination-row] dropped %r (%.3g) from the stack", key, amount)
            continue
        # Skip values that look like years (e.g. 2024, 2025) — not revenue
        if 1900 <= amount <= 2100:
            continue
        # A TOTAL line beside its components (CAT: "Reportable Subsegments" 73.95B next to
        # Construction / Resource / ...) is not a segment — stacking it doubles the bar.
        if _reads_as_total_line(key):
            logger.info("[revenue-seg-total-row] dropped %r (%.3g): a total, not a segment", key, amount)
            continue
        segments.append((key, amount))

    if not segments:
        return []
    if all(_reads_as_catch_all(name) for name, _ in segments):
        logger.info("[revenue-seg-catch-all] no named business in %s — not a breakdown",
                    [str(name) for name, _ in segments][:5])
        return []

    # Sort descending by value
    segments.sort(key=lambda s: s[1], reverse=True)
    segments = _drop_raw_sub_line(segments, reported_revenue, ticker)

    total = sum(v for _, v in segments)
    if total <= 0:
        return []

    # Group small segments into "Other"
    result: List[RevenueSourceSchema] = []
    other_total = 0.0

    for name, value in segments:
        pct = (value / total) * 100
        if pct < _OTHER_THRESHOLD_PCT:
            other_total += value
        else:
            result.append(RevenueSourceSchema(name=name, value=value))

    # ONE "Other" row. A filer's own "Other" segment (kept above at ≥ 5%) and the folded
    # small segments are the same bucket: appending a second row named "Other" shipped two
    # identical grey slices + legend lines, iOS folded the remainder into only the first,
    # and the report compared each against the prior year's single "Other" (a fake
    # "sharp decline"). Case-insensitive, because the feed's keys are the filer's labels —
    # and the row is ALWAYS renamed to exactly "Other", even with nothing to merge: iOS
    # matches the reserved grey and its remainder fold on the exact string, so a lone
    # "other" / "OTHER" / " Other " used to take a palette colour AND gain a second grey
    # "Other" row beside it for the reconciliation remainder. A member key that reads "other"
    # once its XBRL suffix is cut ("Other [member]", "OtherMember") is that same bucket
    # (`_reads_as_other`, 2026-12-24 OTHER-1).
    other_like = [s for s in result if _reads_as_other(s.name)]
    if other_like:
        merged = sum(s.value for s in other_like) + other_total
        result = [s for s in result if not _reads_as_other(s.name)]
        result.append(RevenueSourceSchema(name="Other", value=merged))
        result.sort(key=lambda s: s.value, reverse=True)
    elif other_total > 0:
        result.append(RevenueSourceSchema(name="Other", value=other_total))

    # Every row under 5%: one grey "Other" = 100% is no breakdown (2026-12-21, RB-6) — the
    # report already showed none. `names_no_segment` agrees, so the card stops at THIS year's
    # Total Revenue bar instead of walking to an older year's split.
    if result and all(_reads_as_catch_all(s.name) for s in result):
        logger.info("[revenue-seg-all-small] %s: every segment is under %.0f%% of the stack — "
                    "not a breakdown", ticker or "?", _OTHER_THRESHOLD_PCT)
        return []

    return result


# ── Older fiscal years (marketing's weekly theme post, 2026-11-20) ────────────────────────
# `get_revenue_breakdown` keeps ONE year: the newest segmentation year paired with that year's
# income statement. The weekly theme post ("how they make money", `marketing/company_news_adapter`)
# needs the years before it when that newest stack is GROSS — it includes intersegment sales (INTC
# since its Intel Foundry reorganisation: segments ~134% of revenue), so no segment's share of revenue
# can be stated from it. `get_segment_years` reads the SAME two licensed feeds the card reads
# (revenue-product-segmentation, income-statement; never the calendar) and reconciles EVERY paired
# year exactly as the card reconciles its one (`_extract_segments` + `_reconcile_segments`), so
# "gross" means what it means on the card. In-memory tier + in-flight dedupe only: its one caller is
# a weekly marketing build that memoises the answer again, and the Supabase row stays the card's
# single year (widening it would change an app-facing cache payload).
#: The income statement's rows read with the segmentation — the card's own `limit` (five fiscal years).
SEGMENT_YEARS_INCOME_ROWS = 5
_FISCAL_YEAR_RE = re.compile(r"[0-9]{4}")


@dataclass(frozen=True)
class SegmentYear:
    """One fiscal year's product-segment stack, reconciled to THAT year's reported revenue the way the
    card's newest year is (`outcome` is `_reconcile_segments`' own: "gross" carries
    `intersegment_eliminations` > 0). Duck-compatible with `RevenueBreakdownResponse` for the fields a
    segment reader uses (`symbol`, `fiscal_year`, `revenue_sources`, `reported_revenue`,
    `intersegment_eliminations`, `degraded`). A year that could not be reconciled carries a reason in
    `degraded` and no sources — never a guess."""

    symbol: str
    fiscal_year: str
    revenue_sources: Tuple[RevenueSourceSchema, ...]
    reported_revenue: Optional[float]
    intersegment_eliminations: Optional[float]
    outcome: str
    degraded: Tuple[str, ...] = ()


def _segment_items(record: Dict[str, Any]) -> Dict[str, Any]:
    """A segmentation record's segment mapping (the nested ``data`` dict, else the top-level keys
    minus metadata) — what two records of one fiscal year are compared on."""
    data = record.get("data")
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if k not in _SEGMENT_META_KEYS}
    return {k: v for k, v in record.items() if k not in _SEGMENT_META_KEYS}


def segment_years(ticker: str, seg_raw: Any, income_raw: Any) -> Tuple[SegmentYear, ...]:
    """Pure. Every fiscal year the product segmentation holds, NEWEST first (one entry per year),
    reconciled to that year's reported revenue — or marked degraded, with no sources:
      * ``year_conflict`` — two segmentation records, or two income statements, of one fiscal year
        that disagree (which one is the filing's is unknown);
      * ``income_unpaired`` — no income statement of that fiscal year among the rows read;
      * ``segments_empty`` — the record holds no positive segment, or none that names a business.
    A record without a readable four-digit fiscal year is skipped (logged)."""
    income_by_year: Dict[str, Dict[str, Any]] = {}
    conflict: set = set()
    for rec in _as_list(income_raw):
        yr = _year_or_blank(rec, ticker)
        if not _FISCAL_YEAR_RE.fullmatch(yr):
            continue
        prev = income_by_year.get(yr)
        if prev is None:
            income_by_year[yr] = rec
        elif _safe_float_opt(prev, "revenue") != _safe_float_opt(rec, "revenue"):
            conflict.add(yr)
    seg_by_year: Dict[str, Dict[str, Any]] = {}
    for rec in _as_list(seg_raw):
        yr = _year_or_blank(rec, ticker)
        if not _FISCAL_YEAR_RE.fullmatch(yr):
            logger.info("[revenue-seg-years] %s: a segmentation record without a readable fiscal year "
                        "(%r) — skipped", ticker, str(yr)[:12])
            continue
        prev = seg_by_year.get(yr)
        if prev is None:
            seg_by_year[yr] = rec
        elif _segment_items(prev) != _segment_items(rec):
            conflict.add(yr)
    out: List[SegmentYear] = []
    for yr in sorted(seg_by_year, key=int, reverse=True):
        rec = seg_by_year[yr]

        def refused(reason: str, revenue: Optional[float] = None) -> SegmentYear:
            return SegmentYear(symbol=ticker, fiscal_year=yr, revenue_sources=(), reported_revenue=revenue,
                               intersegment_eliminations=None, outcome=reason, degraded=(reason,))

        if yr in conflict:
            logger.warning("[revenue-seg-years] %s FY%s: two records of one fiscal year disagree — "
                           "that year is not used", ticker, yr)
            out.append(refused("year_conflict"))
            continue
        income = income_by_year.get(yr)
        if income is None:
            out.append(refused("income_unpaired"))
            continue
        revenue = _safe_float_opt(income, "revenue")
        sources = _extract_segments(rec, revenue, ticker=f"{ticker} FY{yr}")
        if not sources:
            out.append(refused("segments_empty", revenue))
            continue
        sources, eliminations, outcome = _reconcile_segments(
            sources, revenue, _explicit_eliminations(rec), ticker=f"{ticker} FY{yr}",
            interest_expense=_safe_float_opt(income, "interestExpense"),
            interest_income=_safe_float_opt(income, "interestIncome"),
        )
        out.append(SegmentYear(symbol=ticker, fiscal_year=yr, revenue_sources=tuple(sources),
                               reported_revenue=revenue, intersegment_eliminations=eliminations,
                               outcome=outcome))
    return tuple(out)


def display_revenue_breakdown(resp: RevenueBreakdownResponse) -> RevenueBreakdownResponse:
    """``resp`` as a READER sees it: segment names without the XBRL member suffix some filers'
    keys carry ("Wafer [member]" → "Wafer", `app.utils.segment_names`), the report's Revenue
    Engine rule (2026-12-21), so the Financials tab and the report name a segment alike.

    Emit-time only, and a COPY: the response this service builds, caches (both tiers) and
    hands to the report collector and marketing keeps the RAW keys, because the collector
    matches its prior-year values on them. Chat reads the tab's rows through
    `tab_revenue_sources` (these names plus the app's remainder fold, 2026-12-24 OTHER-3). A
    cleaned name that would duplicate another row's keeps its raw name. Returns ``resp`` itself
    when no name changes; never mutates it (a Tier-1 hit is a shared object)."""
    from app.utils.segment_names import display_segment_names

    sources = list(resp.revenue_sources or [])
    names = [s.name for s in sources]
    shown = display_segment_names(names)
    if shown == names:
        return resp
    return resp.model_copy(update={
        "revenue_sources": [
            s if new == s.name else s.model_copy(update={"name": new})
            for s, new in zip(sources, shown)
        ],
    })


#: The Financials tab folds the revenue the segments leave unattributed into "Other" only above
#: this share of reported revenue (`StockRepository.toDisplayModel`'s 0.5% floor: below it is
#: rounding noise). The report's Revenue Engine (`ticker_report_data_collector
#: ._fold_unattributed_remainder`) and chat (`tab_revenue_sources`) read this one constant.
UNATTRIBUTED_FOLD_FLOOR = 0.005


class TabRevenueRow(NamedTuple):
    """One row as the Financials tab draws it."""

    name: Any       # the name the tab shows (`display_segment_names`)
    value: Any      # its amount; on the fold's target, the remainder is added
    raw_name: Any   # the service's raw key; None for an "Other" the fold appended


def _attr(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        out = float(value)
    except (OverflowError, ValueError):
        return None
    return out if math.isfinite(out) else None


def tab_revenue_sources(resp: Any) -> Tuple[List[TabRevenueRow], Optional[float]]:
    """The rows the Financials tab draws for ``resp``, in the tab's order, and the amount its
    remainder fold added (None when it folded nothing) — so a reader that is not the app (Cay AI
    chat, 2026-12-24 OTHER-3) names and sizes a segment exactly as the screen does.

    The route's display names first (`display_segment_names` over every row, its collision rule
    included), then `StockRepository.toDisplayModel`'s fold: only a NET stack (intersegment
    eliminations absent — 0.0 is present, as the app's `== nil`) with a positive reported
    revenue folds; the remainder is reported revenue less the sum of EVERY row ("Unallocated" and
    a lender's interest row included, so a reconciled stack never folds); only a remainder ABOVE
    `UNATTRIBUTED_FOLD_FLOOR` of reported revenue folds, ADDED to the FIRST row shown as exactly
    "Other", else a new "Other" at the end. Any value that is not a finite number means no fold
    (the app never receives one: JSON carries no NaN or infinity). Pure: reads a model or a dict
    and never changes it."""
    from app.utils.segment_names import display_segment_names

    sources = list(_attr(resp, "revenue_sources") or [])
    raw_names = [_attr(src, "name") for src in sources]
    shown = display_segment_names(raw_names)
    rows = [TabRevenueRow(name, _attr(src, "value"), raw)
            for name, src, raw in zip(shown, sources, raw_names)]
    reported = _finite(_attr(resp, "reported_revenue"))
    if _attr(resp, "intersegment_eliminations") is not None or reported is None or reported <= 0:
        return rows, None
    values = [_finite(r.value) for r in rows]
    if any(v is None for v in values):
        return rows, None
    remainder = reported - sum(values)
    if not math.isfinite(remainder) or not remainder > reported * UNATTRIBUTED_FOLD_FLOOR:
        return rows, None
    target = next((i for i, r in enumerate(rows) if r.name == OTHER_SEGMENT_NAME), None)
    if target is None:
        rows.append(TabRevenueRow(OTHER_SEGMENT_NAME, remainder, None))
    else:
        rows[target] = rows[target]._replace(value=values[target] + remainder)
    return rows, remainder


def _find_next_earnings_date_simple(ec_records: List[Dict[str, Any]]) -> Optional[str]:
    """Next pending earnings date (yyyy-MM-dd) — includes TODAY's pending report and
    skips a stale reschedule row. Shared rule: ``_earnings_common.next_pending_earnings``."""
    return next_pending_earnings_date(ec_records)


# ── Service ───────────────────────────────────────────────────────

# ── Stale-while-revalidate (the detail route only; `_stale_while_revalidate`) ──
# Statement-only section: a stored row is served stale for up to 7 days, never across a
# reported quarter, never degraded or placeholder-only (so never the fund card either — it
# just rebuilds, as today); the rebuild is this service's own strict getter.
_SWR = StaleWhileRevalidate(
    SwrPolicy(
        service="revenue_breakdown",
        kind=KIND_STATEMENT,
        is_degraded=lambda v: bool(getattr(v, "degraded", None)) or _is_placeholder_only(v),
        # Look past a Tier-1 build only for a FAILED leg, never for the placeholder card:
        # with no segment data that card is the company's standing answer, and bypassing it
        # cost every request a Supabase read for the same object.
        tier1_bypass=lambda v: bool(getattr(v, "degraded", None)),
    ),
    lambda: _inflight,
)


class RevenueBreakdownService:
    def __init__(self):
        self.fmp = get_fmp_client()
        self.supabase = get_supabase()

    async def get_revenue_breakdown(
        self, ticker: str, *, allow_stale: bool = False, _revalidate: bool = False,
    ) -> RevenueBreakdownResponse:
        """Public entry point with two-tier caching and in-flight dedup.

        ``allow_stale`` (the detail route ONLY): after a strict Tier-2 miss, serve the stored
        row if `_stale_while_revalidate.classify_row` allows it and rebuild in the background.
        A stale value never enters Tier 1, so every other caller stays strict."""
        ticker = _validate_ticker(ticker)
        cache_key = f"rev_breakdown:{ticker}"

        # ── Tier 1: in-memory cache ──
        cached = _cache_get(cache_key)
        # A stale-allowed caller (and the background rebuild, `_revalidate`) looks past a
        # Tier-1 build that FAILED (`SwrPolicy.bypasses_tier1`) to a good stored row / a build.
        if cached is not None and not (
            (allow_stale or _revalidate) and _SWR.policy.bypasses_tier1(cached)
        ):
            logger.info(f"Revenue breakdown in-memory HIT for {ticker}")
            return cached

        # ── Tier 2: Supabase cache (run in thread to avoid blocking event loop) ──
        rebuild = lambda: self.get_revenue_breakdown(ticker, _revalidate=True)  # noqa: E731
        probe: Optional[Tier2Probe] = None
        if allow_stale:
            # The stale memo first: a row served within the last minute needs no Supabase read.
            memo_row = _SWR.serve_memo(cache_key, rebuild)
            if memo_row is not None:
                return memo_row.value
            if cached is not None and _SWR.recently_expired(cache_key):
                # A degraded Tier-1 build, and the stored row found unservable within the
                # minute: answer as a strict caller would, with no Supabase read.
                return cached
            probe = Tier2Probe()
        # The background rebuild skips Tier 2: its caller has just found the row not fresh.
        if _revalidate:
            db_cached = None
        elif probe is not None:
            db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker, probe)
        else:
            db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker)
        if db_cached is not None:
            logger.info(f"Revenue breakdown Supabase HIT for {ticker}")
            _cache_set(cache_key, db_cached)
            return db_cached

        # ── Stale-while-revalidate (opt-in) ──
        if allow_stale:
            stale = await _SWR.serve(
                cache_key,
                lambda: asyncio.to_thread(self._read_cache_row, ticker, probe),
                rebuild,
            )
            if stale is not None:
                return stale.value
            if cached is not None:  # the degraded Tier-1 build, as a strict caller gets
                return cached

        # ── In-flight deduplication ──
        # If another request is already fetching this ticker, wait for it
        if cache_key in _inflight:
            logger.info(f"Revenue breakdown in-flight JOIN for {ticker}")
            return await asyncio.shield(_inflight[cache_key])

        # Create a future so other concurrent requests can wait on us
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[cache_key] = future

        try:
            # ── Cache miss: build from FMP ──
            logger.info(f"Revenue breakdown cache MISS for {ticker} — fetching from FMP")
            build = await self._build_revenue_breakdown_full(ticker)
            result, next_earnings = build.response, build.next_earnings
            # Only an empty build pays for the profile call; one with income rows makes none.
            fund_shape = await self._is_fund_build(ticker, build)
            result = with_build_time(result)

            if _is_cacheable(result, fund_shape=fund_shape):
                if fund_shape and not _is_cacheable(result):
                    logger.info("[fund-shape] ticker=%s step=%s", ticker, "revenue_breakdown_write")
                # Persist to Supabase in background thread (truly fire-and-forget)
                asyncio.get_running_loop().run_in_executor(
                    None,
                    self._upsert_supabase_cache_safe,
                    ticker,
                    result,
                    next_earnings,
                    fund_shape,
                )
                _cache_set(cache_key, result)
            else:
                # A partial card must not be frozen for 24 h (it used to be: one 429 on the
                # income statement stored AAPL as an all-zero card for every user).
                logger.warning(
                    "[revenue-breakdown-degraded] %s: degraded=%s placeholder_only=%s — not "
                    "persisted; in-memory for %ss only",
                    ticker, result.degraded, _is_placeholder_only(result), _DEGRADED_CACHE_TTL,
                )
                _cache_set(cache_key, result, ttl=_DEGRADED_CACHE_TTL)
            if not future.done():
                future.set_result(result)
            return result
        except asyncio.CancelledError:
            # CancelledError is a BaseException, NOT an Exception, so it skips the handler
            # below and used to leave this future unresolved forever — every joiner attached
            # via `await _inflight[...]` then hung for the life of the process. Reachable
            # whenever the LEADER is a cancellable caller: a report run hitting
            # RESEARCH_PIPELINE_TIMEOUT_SECONDS, or any pre-warm task cancelled at shutdown.
            # Hand waiters a normal exception so they fail fast through their own error path.
            fail_shared_future(future, RuntimeError("in-flight fetch was cancelled"))
            raise
        except Exception as e:
            fail_shared_future(future, e)
            raise
        finally:
            _inflight.pop(cache_key, None)

    async def get_segment_years(self, ticker: str) -> Tuple[SegmentYear, ...]:
        """Every fiscal year's reconciled segment stack, newest first (`segment_years`) — for a caller
        whose newest stack is GROSS and that needs the newest year that is not (the weekly theme post).
        Two licensed calls, the card's own (product segmentation + the income statement's last
        `SEGMENT_YEARS_INCOME_ROWS` years); in-memory tier (an empty answer kept only
        `_DEGRADED_CACHE_TTL`: it may be a failure the client swallowed) + in-flight dedupe. A failed or
        malformed leg RAISES (typed) — nothing is cached and the caller treats it as no older year."""
        ticker = _validate_ticker(ticker)
        cache_key = f"rev_segment_years:{ticker}"
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached
        if cache_key in _inflight:
            return await asyncio.shield(_inflight[cache_key])
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        _inflight[cache_key] = future
        try:
            seg_raw, income_raw = await asyncio.gather(
                self.fmp.get_revenue_product_segmentation(ticker, period="annual"),
                self.fmp.get_income_statement(ticker, period="annual", limit=SEGMENT_YEARS_INCOME_ROWS),
                return_exceptions=True,
            )
            for leg, raw in (("segmentation", seg_raw), ("income statement", income_raw)):
                if isinstance(raw, BaseException):
                    logger.warning("[revenue-seg-years] %s: %s fetch failed (%s: %s) — no older years",
                                   ticker, leg, type(raw).__name__, raw)
                    raise raw
                if not isinstance(raw, list):
                    raise FMPUnavailableException(
                        f"{leg} for {ticker} returned {type(raw).__name__}, not a list")
            years = segment_years(ticker, seg_raw, income_raw)
            _cache_set(cache_key, years, ttl=None if years else _DEGRADED_CACHE_TTL)
            if not future.done():
                future.set_result(years)
            return years
        except asyncio.CancelledError:
            fail_shared_future(future, RuntimeError("in-flight fetch was cancelled"))
            raise
        except Exception as e:
            fail_shared_future(future, e)
            raise
        finally:
            _inflight.pop(cache_key, None)

    # ── Supabase helpers ──────────────────────────────────────────

    def _check_supabase_cache(
        self, ticker: str, probe: Optional[Tier2Probe] = None,
    ) -> Optional[RevenueBreakdownResponse]:
        """Return cached response if fresh (< 24h and before next earnings).
        This is a synchronous method — call via asyncio.to_thread().
        """
        try:
            row = (
                self.supabase.table("revenue_breakdown_cache")
                .select("response_json, cached_at, next_earnings_date")
                .eq("ticker", ticker)
                .limit(1)
                .execute()
            )
            note_probe(probe, row.data)  # the stale read reuses this download
            if not row.data:
                return None

            entry = row.data[0]
            cached_at_str = entry.get("cached_at")
            if not cached_at_str:
                return None

            # Parse cached_at and check 24-hour freshness
            cached_at = datetime.fromisoformat(cached_at_str.replace("Z", "+00:00"))
            age = datetime.now(timezone.utc) - cached_at
            if age > timedelta(hours=24):
                logger.info(f"Supabase cache STALE (age={age}) for {ticker}")
                return None

            # Check next earnings date — invalidate if we've passed it
            next_earnings = entry.get("next_earnings_date")
            if next_earnings:
                today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                if today_str >= next_earnings:
                    logger.info(f"Supabase cache STALE (past earnings {next_earnings}) for {ticker}")
                    return None

            return self._decode_cache_entry(ticker, entry, cached_at)

        except Exception as e:
            logger.warning(f"Supabase cache check failed for {ticker}: {type(e).__name__}: {e}")
            return None

    def _decode_cache_entry(
        self, ticker: str, entry: Dict[str, Any], cached_at: datetime,
    ) -> Optional[RevenueBreakdownResponse]:
        """The CONTENT gates of a stored row (no freshness check), shared by the strict
        `_check_supabase_cache` and the stale-while-revalidate read. May raise: both callers
        wrap it. ``as_of`` is the row's ``cached_at``."""
        # Deserialize — refusing a row written before the stack was reconciled to
        # reported revenue (it holds INTC's gross 70.5B stack / Ford's 7% sliver).
        json_data = entry["response_json"]
        if not isinstance(json_data, dict) or json_data.get(_VERSION_KEY) != _RB_PAYLOAD_VERSION:
            logger.info("Supabase cache STALE (%s=%s, want %s) for %s", _VERSION_KEY,
                        (json_data or {}).get(_VERSION_KEY) if isinstance(json_data, dict) else None,
                        _RB_PAYLOAD_VERSION, ticker)
            return None
        # Copy before popping (never mutate the SDK's row); the marker is storage-only
        # and never reaches the model.
        body = dict(json_data)
        security_kind = body.pop(_SECURITY_KIND_KEY, None)
        fund_shape = security_kind == _SECURITY_KIND_FUND
        body["as_of"] = iso_utc(cached_at)
        resp = RevenueBreakdownResponse(**body)
        # Read-side backstop for the write gate: a partial or "no data at all" card is
        # never served from the 24 h tier, whoever wrote it — except the empty fund
        # card, and only on a row the writer marked as a fund.
        if not _is_cacheable(resp, fund_shape=fund_shape):
            logger.warning("Supabase cache REFUSED for %s: degraded=%s placeholder_only=%s "
                           "security_kind=%r", ticker, resp.degraded,
                           _is_placeholder_only(resp), security_kind)
            return None
        if fund_shape and not _is_cacheable(resp):
            logger.info("[fund-shape] ticker=%s step=%s", ticker, "revenue_breakdown_read")
        return resp

    def _read_cache_row(
        self, ticker: str, probe: Optional[Tier2Probe] = None,
    ) -> Optional[CachedRow]:
        """The stale-while-revalidate read: the strict query and content gates, no freshness
        gate. Synchronous — call via asyncio.to_thread()."""
        return read_cache_row_sync(
            self.supabase, service="revenue_breakdown", table="revenue_breakdown_cache",
            columns="response_json, cached_at, next_earnings_date", ticker=ticker,
            decode=lambda entry, cached_at: self._decode_cache_entry(ticker, entry, cached_at),
            probe=probe,
        )

    def _upsert_supabase_cache_safe(
        self,
        ticker: str,
        result: RevenueBreakdownResponse,
        next_earnings: Optional[str],
        fund_shape: bool = False,
    ) -> None:
        """Upsert to Supabase cache — safe wrapper that logs and swallows errors.
        This is a synchronous method — call via run_in_executor().

        ``fund_shape`` is the entry point's verdict (`_is_fund_build`); it is what lets the
        empty fund card through, and it is stamped into the row so the reader can tell it
        from an unmarked placeholder.
        """
        if not _is_cacheable(result, fund_shape=fund_shape):
            # Write-side backstop: `get_revenue_breakdown` already skips the call for these.
            logger.warning("revenue_breakdown %s: refusing to persist a degraded=%s / "
                           "placeholder-only build (fund_shape=%s)", ticker, result.degraded,
                           fund_shape)
            return
        response_json: Dict[str, Any] = {**result.model_dump(), _VERSION_KEY: _RB_PAYLOAD_VERSION}
        if fund_shape and not _is_cacheable(result):
            response_json[_SECURITY_KIND_KEY] = _SECURITY_KIND_FUND
        try:
            self.supabase.table("revenue_breakdown_cache").upsert(
                {
                    "ticker": ticker,
                    "response_json": response_json,
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "next_earnings_date": next_earnings,
                },
                on_conflict="ticker",
            ).execute()
        except Exception as e:
            logger.warning(f"Supabase upsert failed for {ticker}: {e}")

    # ── Fund check ────────────────────────────────────────────────

    async def _is_fund_build(self, ticker: str, build: _RevenueBuild) -> bool:
        """True when ``build`` is the empty fund card AND the FMP profile positively says
        the symbol is a fund (`asset_class.profile_is_fund`).

        The profile is fetched ONLY for a build whose raw income and segmentation answers
        were both exactly ``[]`` and whose sole degraded reason is
        ``income_statement_empty`` — a build with income rows, a failed side feed or junk
        rows makes no extra call. A profile that fails, or that does not say fund, keeps
        today's refusal (logged by the caller's degraded-build warning)."""
        if not build.statements_answered_empty or not _is_fund_shape(build.response):
            return False
        try:
            profile = await self.fmp.get_company_profile(ticker)
        except Exception as e:
            logger.warning(
                "[fund-shape] ticker=%s step=fund_check: profile fetch failed (%s: %s) — "
                "treating it as NOT a fund; the empty card stays unpersisted",
                ticker, type(e).__name__, e,
            )
            return False
        is_fund = profile_is_fund(profile)
        if not is_fund:
            logger.info(
                "revenue_breakdown %s: empty statements but the profile does not say fund "
                "(step=fund_check) — the empty card stays unpersisted", ticker,
            )
        return is_fund

    # ── Builder ───────────────────────────────────────────────────

    async def _build_revenue_breakdown(
        self, ticker: str
    ) -> Tuple[RevenueBreakdownResponse, Optional[str]]:
        """
        Fetch FMP data and assemble the response.
        Returns (response, next_earnings_date) — the shape callers and tests unpack; the
        entry point uses `_build_revenue_breakdown_full` for the raw-answer verdict too.
        """
        build = await self._build_revenue_breakdown_full(ticker)
        return build.response, build.next_earnings

    async def _build_revenue_breakdown_full(self, ticker: str) -> _RevenueBuild:
        """`_build_revenue_breakdown` plus whether both statement legs answered exactly []."""
        # Parallel FMP calls
        seg_raw, income_raw, ec_raw = await asyncio.gather(
            self.fmp.get_revenue_product_segmentation(ticker, period="annual"),
            # limit=5 (was 1): the segmentation feed often lags the income
            # statement by a fiscal year, so we need several years available to
            # pair the segments with the SAME year's costs (see below).
            self.fmp.get_income_statement(ticker, period="annual", limit=5),
            # raise_errors=True: by default the client swallows a 429 / 5xx / non-list body
            # into [], which is indistinguishable from "no announcements" — the calendar
            # branch below then never fired and the card was persisted for 24 h with no
            # next-earnings bound (report-day invalidation lost). Raised, the failure lands
            # in this gather slot as an exception and marks the build degraded.
            self.fmp.get_earning_calendar_full(ticker, raise_errors=True),
            return_exceptions=True,
        )

        degraded: List[str] = []

        # ── The income statement is the card's spine: a failure is an ERROR, never data ──
        # It used to be logged and replaced by [], which built an all-zero card ("Total
        # Revenue 0 / Net Profit 0", fiscal year "") that was then cached for 24 h for every
        # user — one 429 froze AAPL at zero. Raise instead: the typed FMP exception maps to
        # FMP_RATE_LIMITED / FMP_UNAVAILABLE (classify_exception), the leader fails the
        # in-flight future, nothing is cached, and the report collector degrades to None.
        if isinstance(income_raw, BaseException):
            logger.warning(
                "revenue_breakdown %s: income statement fetch failed (%s: %s) — refusing "
                "to build an all-zero card", ticker, type(income_raw).__name__, income_raw,
            )
            raise income_raw
        if not isinstance(income_raw, list):
            # An FMP error dict returned with a 200 is a failed call, not "no statements".
            logger.warning(
                "revenue_breakdown %s: income statement came back as %s, not a list — "
                "treating it as an upstream failure", ticker, type(income_raw).__name__,
            )
            raise FMPUnavailableException(
                f"income statement for {ticker} returned {type(income_raw).__name__}, not a list"
            )

        # Exactly [] on BOTH statement legs, read BEFORE any coercion: a non-list body is
        # turned into [] below and a list of junk rows is emptied by `_as_list` — neither
        # is a fund's answer (see `_RevenueBuild`).
        statements_answered_empty = (
            isinstance(income_raw, list) and len(income_raw) == 0
            and isinstance(seg_raw, list) and len(seg_raw) == 0
        )

        # The other two are NOT the spine: a failed segment feed still leaves an honest
        # income-only Total Revenue card, and a failed calendar only loses the freshness
        # bound. Both are served, marked degraded, and never persisted (see `_is_cacheable`).
        if isinstance(seg_raw, BaseException) or not isinstance(seg_raw, list):
            logger.warning(
                "revenue_breakdown %s: segmentation fetch failed (%s: %s) — serving the "
                "income-only card, degraded and not persisted",
                ticker, type(seg_raw).__name__, seg_raw,
            )
            degraded.append("segmentation_unavailable")
            seg_raw = []
        if isinstance(ec_raw, BaseException) or not isinstance(ec_raw, list):
            logger.warning(
                "revenue_breakdown %s: earnings calendar fetch failed (%s: %s) — no "
                "next-earnings bound, degraded and not persisted",
                ticker, type(ec_raw).__name__, ec_raw,
            )
            degraded.append("earnings_calendar_unavailable")
            ec_raw = []

        # Drop non-dict rows (a malformed row would make `.get` raise below).
        seg_raw = _as_list(seg_raw)
        income_raw = _as_list(income_raw)
        ec_raw = _as_list(ec_raw)

        if not income_raw:
            # A genuine [] (an ETF, an unknown or brand-new symbol). Not transient enough to
            # raise as an outage, but a card built on nothing must not be cached either.
            logger.warning(
                "revenue_breakdown %s: FMP returned no income statement — placeholder "
                "card, degraded and not persisted", ticker,
            )
            degraded.append("income_statement_empty")

        # ── Pair the segmentation year with the SAME fiscal year's income ──
        # The segments (revenue) and the cost/tax figures must come from ONE
        # fiscal year: FMP's product segmentation commonly lags the income
        # statement by a year, so blindly pairing "latest segmentation" with
        # "latest income" reported one year's revenue mix against another
        # year's costs — and labelled the card with the income year. Walk the
        # segmentation records newest→oldest and take the first year that also
        # has an income statement; degrade to the income-only Total Revenue
        # fallback rather than mixing years.
        income_by_year: Dict[str, Dict[str, Any]] = {}
        for rec in income_raw:
            yr = _year_or_blank(rec, ticker)
            if yr and yr not in income_by_year:
                income_by_year[yr] = rec

        # `str(...)`: a non-string date beside string ones made the sort itself raise.
        sorted_seg = sorted(seg_raw, key=lambda r: str(r.get("date") or ""), reverse=True)

        revenue_sources: List[RevenueSourceSchema] = []
        income: Dict[str, Any] = {}
        intersegment_eliminations: Optional[float] = None
        thin_segmentation = False
        unnamed_segmentation = False
        nonpositive_revenue = False
        for seg_rec in sorted_seg:
            seg_year = _year_or_blank(seg_rec, ticker)
            matched_income = income_by_year.get(seg_year) if seg_year else None
            if matched_income is None:
                continue
            paired_revenue = _safe_float_opt(matched_income, "revenue")
            sources = _extract_segments(seg_rec, paired_revenue, ticker=ticker)
            if not sources:
                if names_no_segment(seg_rec, paired_revenue):
                    # This year WAS reported, only under placeholder names ("Reportable
                    # Segment") or in pieces too small to name: stop here with the Total
                    # Revenue bar. Walking on would swap this year's revenue and costs for an
                    # older year's to gain a split. The NEWEST income labels it (below): this
                    # year may lag the income statement (2026-12-21, RB-1).
                    logger.info(
                        "[revenue-seg-unnamed] %s: FY%s names no business — Total Revenue only",
                        ticker, seg_year,
                    )
                    unnamed_segmentation = True
                    break
                continue
            if paired_revenue is not None and paired_revenue <= 0:
                # Revenue at or below zero with positive segments (2026-12-21, RB-5): drawn as
                # the stack, the segments sat beside a plug computed from the SIGNED revenue,
                # which added the same amount back as "Other Income" — the waterfall missed net
                # income. The zero-height Total Revenue bar carries the signed figure instead.
                logger.warning(
                    "[revenue-seg-unreconciled] %s: FY%s reports revenue %.4g with positive "
                    "segments — Total Revenue only", ticker, seg_year, paired_revenue,
                )
                nonpositive_revenue = True
                break
            # Reconcile to THIS year's reported revenue (see _reconcile_segments). A thin
            # feed returns [] here and the Total Revenue fallback below takes over — the
            # income record is still this year's, so the costs stay paired correctly.
            sources, intersegment_eliminations, outcome = _reconcile_segments(
                sources, _safe_float_opt(matched_income, "revenue"),
                _explicit_eliminations(seg_rec), ticker=ticker,
                interest_expense=_safe_float_opt(matched_income, "interestExpense"),
                interest_income=_safe_float_opt(matched_income, "interestIncome"),
            )
            if outcome == "thin":
                # Keep walking: an older year with real coverage beats a single bar. If
                # every year is thin, the NEWEST income labels the fallback (below) — a thin
                # year that lags the income statement used to put its older totals on the
                # card (2026-12-21, RB-1).
                thin_segmentation = True
                continue
            revenue_sources = sources
            income = matched_income
            break

        if (
            not revenue_sources and sorted_seg
            and not thin_segmentation and not unnamed_segmentation and not nonpositive_revenue
        ):
            logger.warning(
                "revenue_breakdown %s: segmentation years %s have no matching income "
                "statement (income years %s) — falling back to income-only Total Revenue "
                "rather than pairing mismatched fiscal years",
                ticker,
                [_year_or_blank(r, ticker) for r in sorted_seg[:3]],
                sorted(income_by_year.keys(), reverse=True),
            )

        # Costs/tax/label come from the SAME record the segments were paired
        # with; only the no-segment path falls back to the latest income year — by period
        # end, not by the feed's order (first wins a tie, which keeps FMP's newest-first row).
        if not income:
            income = (
                max(income_raw, key=lambda r: str(r.get("date") or "")) if income_raw else {}
            )

        cost_of_sales = _safe_float(income, "costOfRevenue")
        # ⚠️ FMP's `operatingExpenses` is legitimately NEGATIVE for some filers, and it is
        # NOT an error to pass through. It is SG&A + R&D + otherExpenses, so a company that
        # books most SG&A inside cost of sales and carries a large other-income credit nets
        # below zero — LMT FY2025 is exactly 50M + 2,000M + (-2,162M) = -112M. A negative
        # cost is a CREDIT; iOS relabels it rather than pretending it is an expense. Do not
        # clamp it here: clamping would silently move 112M into net profit.
        operating_expense = _safe_float(income, "operatingExpenses")
        tax = _safe_float(income, "incomeTaxExpense")
        total_revenue_income = _safe_float(income, "revenue")
        fiscal_year = _year_or_blank(income, ticker)

        # ── The composition (see RevenueBreakdownResponse's docstring) ──
        # Optional on purpose: absent must stay distinguishable from zero.
        net_income = _safe_float_opt(income, "netIncome")
        reported_revenue = _safe_float_opt(income, "revenue")

        # The plug that closes the waterfall: interest, non-operating items, minority
        # interest, discontinued ops. Only computable when BOTH ends are reported —
        # deriving it from a substituted zero would recreate the bug being fixed.
        other_expense: Optional[float] = None
        if net_income is not None and reported_revenue is not None:
            other_expense = (
                reported_revenue - cost_of_sales - operating_expense - tax - net_income
            )
        else:
            logger.info(
                "revenue_breakdown %s: netIncome=%s revenue=%s — composition omitted, "
                "iOS will fall back to the derived residual",
                ticker, net_income, reported_revenue,
            )

        # Fallback: if no segments, use total revenue from income statement
        if not revenue_sources and total_revenue_income > 0:
            revenue_sources = [
                RevenueSourceSchema(name=_TOTAL_REVENUE_NAME, value=total_revenue_income)
            ]
            logger.info(f"No segment data for {ticker}, using Total Revenue fallback")

        # Still nothing: a zero-height Total Revenue bar. Its VALUE stays 0.0 even for a
        # negative-revenue filer — a negative source would drive the chart's scale and the
        # stack fractions negative — and the signed figure travels in `reported_revenue`,
        # which iOS prints in the legend. Two different situations reach here:
        if not revenue_sources:
            if reported_revenue is not None:
                # REPORTED revenue at or below zero (a pre-revenue biotech, a negative-revenue
                # filer). Genuine data, not "no data" — cacheable like any other card.
                logger.info(
                    "revenue_breakdown %s: reported revenue %.4g <= 0 — zero-height revenue "
                    "bar; the signed figure is in reported_revenue", ticker, reported_revenue,
                )
            else:
                # No usable revenue at all. `_is_placeholder_only` keeps it out of the cache.
                if income_raw:
                    degraded.append("revenue_unreported")
                logger.warning(
                    "revenue_breakdown %s: no usable revenue (income records=%d) — "
                    "placeholder card, not persisted", ticker, len(income_raw),
                )
            revenue_sources = [RevenueSourceSchema(name=_TOTAL_REVENUE_NAME, value=0.0)]

        # ── Next earnings date ──
        next_earnings = _find_next_earnings_date_simple(ec_raw if isinstance(ec_raw, list) else [])

        response = RevenueBreakdownResponse(
            symbol=ticker,
            fiscal_year=fiscal_year,
            revenue_sources=revenue_sources,
            cost_of_sales=cost_of_sales,
            operating_expense=operating_expense,
            tax=tax,
            net_income=net_income,
            reported_revenue=reported_revenue,
            other_expense=other_expense,
            intersegment_eliminations=intersegment_eliminations,
            degraded=degraded,
        )

        return _RevenueBuild(
            response=response,
            next_earnings=next_earnings,
            statements_answered_empty=statements_answered_empty,
        )


# ── Singleton ─────────────────────────────────────────────────────
_revenue_breakdown_service: Optional[RevenueBreakdownService] = None


def get_revenue_breakdown_service() -> RevenueBreakdownService:
    global _revenue_breakdown_service
    if _revenue_breakdown_service is None:
        _revenue_breakdown_service = RevenueBreakdownService()
    return _revenue_breakdown_service
