"""
Growth service — fetches the income and cash-flow statements from FMP (five calls: the
profile plus annual and quarterly income and cash flow), computes YoY growth for EPS,
revenue, net income, operating income and free cash flow, and looks up the pre-computed
peer median YoY from the sector_benchmarks table.

The same cash-flow rows also feed two CHAT-ONLY series (2026-11-14, owner decision "Yes, add
capex"): operating cash flow and capital expenditure (the cash spent, a positive amount). No
chart draws them and they have no peer median; Ask Cay AI's financials tool reads them.

A cash-flow figure FMP zero-fills (a statement it does not have) is no point at all — a gap,
never 0.00 with a -100% YoY (`app.utils.margins`'s readings; owner decision "Fix it too").

Matches the iOS GrowthSectionData struct.
"""

import asyncio
import logging
import math
import threading
import time
from datetime import datetime, timezone, timedelta
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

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
from app.integrations.fmp import get_fmp_client
from app.services._earnings_common import (
    CALENDAR_UNKNOWN,
    NEXT_EARNINGS_KIND_KEY,
    STATEMENT_PENDING_KIND,
    EarningsStamp,
    stamp_is_persistable,
)
from app.utils.currency import currency_code
from app.utils.period_labels import (
    annual_benchmark_key,
    annual_fiscal_year,
    calendar_quarter_label,
    extract_year as _extract_year,
    newest_filing_per_date,
    preferred_annual_row,
    quarterly_period_label,
)
from app.schemas.growth import GrowthDataPointSchema, GrowthResponse
from app.services.financials_metric_gate import (
    comparable_peer_metrics,
    resolve_payment_network,
    score_excluded_rows,
    trailing_interest_row,
)
from app.services.sector_benchmark_lookup import (
    CALENDAR_QUARTER_PERIOD_TYPE,
    benchmark_levels,
    flatten_benchmark_values,
    get_sector_benchmark_lookup,
    lookup_failed,
    series_peer_level,
)
from app.services.sector_benchmark_service import _normalize_sector
from app.utils.margins import (
    capital_expenditure_reading,
    free_cash_flow_reading,
    operating_cash_flow_reading,
)

logger = logging.getLogger(__name__)


# Moved to sector_benchmark_lookup (shared with profit_power_service).
_series_peer_level = series_peer_level

# ── In-memory cache ───────────────────────────────────────────────
_cache: Dict[str, Tuple[float, Any]] = {}
_CACHE_TTL = 300  # 5 minutes

# Version stamped into every `growth_cache.response_json`. A row without it (or with an
# older one) is a MISS and is rebuilt, so a 24h row written by a build that computed a
# different number cannot outlive the deploy that fixed it.
# 2 (2026-09-30): YoY pairs rows by period-end DATE SPAN (52/53-week filers), annual
#     labels are fiscal years, the off-calendar quarterly peer line is hidden, and the
#     response carries `degraded` + `peer_group_levels`.
# 3 (2026-09-30, round 2): a quarter whose legacy benchmark key names another calendar
#     quarter (a 52/53-week Q4 closing Jan 1-7) draws no peer value, so a v2 row could
#     still show a peer value 6-12 months off.
# 4 (2026-09-30): quarterly peers come from the CALENDAR-quarter benchmark rows and join
#     on the calendar quarter of the period end; the off-calendar hide is gone.
# 5 (2026-10-07): ONE peer group per chart line (`get_benchmark_series`): a series' line
#     is its industry's medians when that industry is mature (>= 20 companies) at the
#     line's NEWEST period — its older, thinner periods included, each that industry's own
#     median — else the sector's. A period that is not fully reported is hidden, and no
#     period borrows another period's value; the unused QoQ peer value is gone.
# 6 (2026-10-09, owner decision NET-4): a listed non-lender member of "Financial - Credit
#     Services" (`financials_metric_gate.NON_LENDER_MEMBERS`) is never compared with that
#     industry's median (a lenders' yardstick): no peer line, `peer_group_levels` empty,
#     no benchmark read (`comparable_peer_metrics`). A v5 row of MA drew the lenders'
#     +24.6% operating-income line under its +15.7%.
# 7 (2026-10-21): the Financial Services peer rule (own industry line from 10 companies per
#     period, else no line — never the sector's; owner decision 2026-10-20). A v6 row of a
#     small FS industry drew the Financial Services sector's growth line.
# 8 (2026-11-05): carries the profile's `industry`, which the Growth card needs for
#     `score_excluded_rows`. A v7 row has none, so a bank's would count FCF growth for 24 h.
#     Its FCF series is also empty for a company with `score_excluded_rows`: a bank's FCF
#     growth is a deposit swing, and the chart must not show what the row calls N/M.
# 9 (2026-11-14, owner decisions "Yes, add capex" / "Fix it too" / "Hide, say why"): the
#     chat-only operating cash flow and capital expenditure series and `series_not_meaningful`;
#     an FCF row FMP zero-filled is a GAP (no point, and the next year's YoY is None), never
#     0.00 with a -100% YoY. A v8 row carries the zero point and none of the new series.
# 10 (2026-12-21, Financials deep check): one bar per period label (a restated row or a
#     fiscal-year-end stub drew two bars with one label); no YoY across a reporting-currency
#     change or between a six-month and a three-month period; half-year rows say so
#     (`covers_six_months`) and draw no peer value; `reporting_currency`; a statement leg FMP
#     answered with something other than a list is a failed (degraded) leg, never an empty
#     series persisted for 24 h; a -0.0 YoY is 0.0. A v9 row carries the duplicate bars.
# 11 (2026-12-22): `currency_mixed` — the charted rows are in two currencies (a company that
#     changed its reporting currency). A v10 row left `reporting_currency` None for "mixed"
#     and for "no code" alike, so the report's growth sheet captioned the Revenue Engine's
#     code (one of the two) over every bar.
_GROWTH_PAYLOAD_VERSION = 11
_VERSION_KEY = "payload_version"

# profit_power_cache's stamp and what it is (`_next_earnings_date_safe`): the kind rides in the
# same select as a JSON path (PostgREST ``alias:column->>key``, as the DCF history read does),
# so telling a report day from PP-B-4's "look again tomorrow" bound costs no added read.
_PP_STAMP_COLUMNS = (
    f"next_earnings_date, {NEXT_EARNINGS_KIND_KEY}:response_json->>{NEXT_EARNINGS_KIND_KEY}"
)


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


def _cache_set(key: str, value: Any) -> None:
    _cache.pop(key, None)
    _cache[key] = (time.time(), value)
    if len(_cache) > _CACHE_MAX_ENTRIES:
        for _old in list(_cache.keys())[: len(_cache) - _CACHE_MAX_ENTRIES]:
            _cache.pop(_old, None)


# Degraded legs of the build CURRENTLY held in Tier 1, keyed like `_cache`. A degraded
# build is served from Tier 1 for 5 min but never persisted; without this memo a caller
# that hit Tier 1 (or joined the in-flight leader) could not tell it apart from a
# complete build, and the growth SNAPSHOT would write it to its own 24h tier. Updated on
# EVERY Tier-1 write, so an entry always describes the value `_cache` holds for its key.
_degraded_by_key: Dict[str, List[str]] = {}


def _note_degraded(key: str, degraded: List[str]) -> None:
    _degraded_by_key.pop(key, None)
    if not degraded:
        return
    _degraded_by_key[key] = list(degraded)
    if len(_degraded_by_key) > _CACHE_MAX_ENTRIES:
        for _old in list(_degraded_by_key.keys())[: len(_degraded_by_key) - _CACHE_MAX_ENTRIES]:
            _degraded_by_key.pop(_old, None)


def _degraded_of(key: str) -> List[str]:
    return list(_degraded_by_key.get(key) or [])


def _with_degraded(response: GrowthResponse, degraded: List[str]) -> GrowthResponse:
    """A COPY of ``response`` whose ``degraded`` is exactly ``degraded``.

    Never mutate the object held in Tier 1 or handed to in-flight joiners: it is shared
    by every concurrent caller, and the field must describe the value each one receives.
    """
    return response.model_copy(update={"degraded": list(degraded)})


# ── Earnings stamp of the value each key serves (2026-12-21, Overview deep check D2) ──
# The Growth SNAPSHOT (growth_snapshot_service) copies this card's newest annual point into
# its own 24h `snapshot_cache` row. That row checked only its age, so on report day
# `growth_cache` dropped (`next_earnings_date`) and the Financials chart showed the new
# fiscal year while the Overview card, new reports, chat and the portfolio peek kept last
# year's YoY and FY label for up to a day. The snapshot now stores the stamp of the build it
# copied and drops its row on the same day, so every value this getter puts in Tier 1 has its
# stamp noted here — a fresh build's `next_earnings` (CALENDAR_UNKNOWN included), a Tier-2
# row's `next_earnings_date` — and `GrowthService.next_earnings_for` reads it back. No added
# FMP call and no added Supabase read: the stamp is the one this service already has.
#
# Per KEY, like `_degraded_by_key` (the getter hands out `_with_degraded` COPIES, so the
# identity match health_check_service uses cannot work here), and each entry also holds the
# ``as_of`` of the Tier-1 value it describes: a reader holding another build (``served=``,
# a different ``as_of``) reads CALENDAR_UNKNOWN. No entry is CALENDAR_UNKNOWN too — the
# snapshot then serves its build but never writes it. Written only on the event loop, in
# lockstep with `_cache_set`; larger than the Tier-1 cap, so the memo can only lose an entry
# Tier 1 still holds after twice as many writes.
_stamp_by_key: Dict[str, Tuple[Optional[str], EarningsStamp]] = {}
_STAMP_MAX_ENTRIES = 2 * _CACHE_MAX_ENTRIES


def _note_stamp(key: str, value: Any, next_earnings: EarningsStamp) -> None:
    """Record the earnings stamp of ``value``, the object now held in Tier 1 under ``key``.

    Call it on EVERY Tier-1 write, and before resolving the in-flight future with the
    value, so a joiner resuming after `set_result` reads the leader's stamp."""
    _stamp_by_key.pop(key, None)
    _stamp_by_key[key] = (getattr(value, "as_of", None), next_earnings)
    if len(_stamp_by_key) > _STAMP_MAX_ENTRIES:
        for _old in list(_stamp_by_key.keys())[: len(_stamp_by_key) - _STAMP_MAX_ENTRIES]:
            _stamp_by_key.pop(_old, None)


def _stamp_of(key: str, served: Any = None) -> EarningsStamp:
    """The stamp noted under ``key``; CALENDAR_UNKNOWN when there is none, or when
    ``served`` (if given) is not the build the entry describes (another ``as_of``)."""
    entry = _stamp_by_key.get(key)
    if entry is None:
        return CALENDAR_UNKNOWN
    if served is not None and getattr(served, "as_of", None) != entry[0]:
        return CALENDAR_UNKNOWN
    return entry[1]


# The strict Tier-2 read runs in a worker thread and returns only the response (its callers
# and tests rely on that signature), so it hands the row's stamp to the getter here, keyed by
# the CACHE KEY (`growth:{T}`) and matched by IDENTITY of the returned object (the
# health_check_service per-key pattern); the getter takes it back right after the read,
# before the `_with_degraded` copy. One entry per key, OVERWRITTEN by every hand-off: an entry
# the getter never takes (its task was cancelled while the thread ran, or a direct
# `_check_supabase_cache` call) is replaced by the next Tier-2 hit of that ticker, so at most
# one leftover exists per ticker (it was keyed by id(value) before, and a leftover then stayed
# until 2048 others pushed it out — ~140 KB each). Two concurrent Tier-2 hits of ONE ticker:
# the earlier reader finds the later reader's object, reads CALENDAR_UNKNOWN and logs it —
# its snapshot is served, not persisted, and the next miss retries. The cap bounds the
# leftovers across tickers; a live hand-off is taken on its coroutine's next loop turn, so
# far fewer are ever pending at once.
_tier2_stamps: Dict[str, Tuple[Any, EarningsStamp]] = {}
_tier2_stamps_lock = threading.Lock()
_TIER2_HAND_OFF_MAX_ENTRIES = 256


def _hand_off_tier2_stamp(key: str, value: Any, next_earnings: EarningsStamp) -> None:
    """Hand ``value``'s row stamp to the getter under ``key``, replacing any earlier entry."""
    with _tier2_stamps_lock:
        _tier2_stamps.pop(key, None)
        _tier2_stamps[key] = (value, next_earnings)
        evicted = []
        if len(_tier2_stamps) > _TIER2_HAND_OFF_MAX_ENTRIES:
            evicted = list(_tier2_stamps.keys())[
                : len(_tier2_stamps) - _TIER2_HAND_OFF_MAX_ENTRIES
            ]
            for _old in evicted:
                _tier2_stamps.pop(_old, None)
    if evicted:
        # Almost always a leftover; a live one evicted shows up as the getter's
        # `[growth-tier2-stamp-missing]` warning.
        logger.info("[growth-tier2-stamp-evicted] keys=%s (hand-off cap %d)",
                    ",".join(evicted), _TIER2_HAND_OFF_MAX_ENTRIES)


def _take_tier2_stamp(key: str, value: Any) -> EarningsStamp:
    """The stamp handed off under ``key`` for exactly ``value`` (then removed);
    CALENDAR_UNKNOWN when none, or when the entry holds another object — which is left in
    place for the reader that handed it off."""
    with _tier2_stamps_lock:
        entry = _tier2_stamps.get(key)
        if entry is None or entry[0] is not value:
            return CALENDAR_UNKNOWN
        del _tier2_stamps[key]
    return entry[1]


# ── In-flight deduplication ───────────────────────────────────────
# One growth MISS costs FIVE FMP calls (the profile, plus annual and quarterly income and
# cash flow — `_build_growth`). Without this, N concurrent viewers of the same cold ticker
# each fired the whole fan-out.
_inflight: Dict[str, asyncio.Future] = {}

# ── Stale-while-revalidate (the detail route only; `_stale_while_revalidate`) ──
# Statement-only section: a stored row is served stale for up to 7 days, never across a
# reported quarter (the row's stamp is copied from profit_power_cache), never degraded; the
# rebuild is this service's own strict getter. A stale serve is never noted in
# `_degraded_by_key` (that memo describes Tier 1, which never holds a stale value).
_SWR = StaleWhileRevalidate(
    SwrPolicy(
        service="growth",
        kind=KIND_STATEMENT,
        is_degraded=lambda v: bool(getattr(v, "degraded", None)),
    ),
    lambda: _inflight,
)


# ── Helpers ───────────────────────────────────────────────────────

def _safe_float(record: Dict[str, Any], key: str) -> Optional[float]:
    """Safely extract a FINITE float from a dict.

    NaN / +-Inf coerce to None so a bad upstream value never reaches the
    (non-optional) growth-point ``value``. When the report freezes ``growth_chart``,
    a non-finite value would otherwise break serialization — Postgres JSONB rejects
    bare ``NaN`` / ``Infinity``, so the conditional report write would raise and the
    whole report would flip to ``status="failed"`` rather than degrading the point.
    A None value is skipped by the callers (``if current_val is None: continue``).

    A bool is no figure either (2026-11-14): ``float(True)`` is 1.0, so a malformed
    ``true`` in a statement row used to chart as $1."""
    val = record.get(key)
    if val is None or isinstance(val, bool):
        return None
    try:
        result = float(val)
    except (ValueError, TypeError, OverflowError):
        # OverflowError: a JSON integer too large for a float (2026-12-21) — one bad cell is
        # no reading, never a failed build for the whole card.
        return None
    return result if math.isfinite(result) else None


def _compute_yoy(current: Optional[float], previous: Optional[float]) -> Optional[float]:
    """Year-over-year % change, SIGN-CORRECTED for negative bases.

    Uses abs(previous) in the denominator so the SIGN is always meaningful — an
    improvement (current > previous) reads positive and a deterioration reads
    negative, even when the base is negative (a deepening loss correctly reads
    negative instead of the +% that naive negative÷negative would give). The
    magnitude can be huge on a small base: Oracle's free cash flow went from
    -$0.39B to -$23.7B, a deepening NEGATIVE base, which reads -5911.7% (owner
    decision 2026-11-13: "Keep the exact figure"). That value is CORRECT and is
    shown verbatim — the chart's YoY line uses a robust/compressed scale so one
    outlier doesn't flatten the rest. Matches the collector's _safe_pct_change
    convention. None for a missing value or a zero base (undefined) — never for a
    large magnitude or a sign change — and for a result that is not finite (2026-11-14):
    a near-zero base (1e-305) overflows to inf, which Postgres JSONB rejects.
    """
    if current is None or previous is None or previous == 0:
        return None
    # `+ 0.0` turns a rounded -0.0 into 0.0 (2026-12-21): a decline under 0.005% printed a
    # green "-0.0%" in the app.
    result = round((current - previous) / abs(previous) * 100, 2) + 0.0
    return result if math.isfinite(result) else None


def _as_list(payload: Any) -> List[Dict[str, Any]]:
    """Normalize an FMP payload to a list of record dicts.

    ``FMPClient._make_request`` is typed ``-> Any`` and documented "list or dict":
    on some error shapes FMP answers 200 with a bare object. Iterating that dict
    yields its string KEYS, and the first ``rec.get(...)`` raises
    ``AttributeError: 'str' object has no attribute 'get'`` → a bare 502 for the
    whole section. Degrade to an empty series instead, loudly.
    """
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if payload:
        logger.warning(
            "growth: expected a list from FMP, got %s — degrading to empty series",
            type(payload).__name__,
        )
    return []


def _sort_key_date(record: Dict[str, Any]) -> str:
    """Sort key for an FMP record's period-end date.

    ``record.get("date", "")`` returns **None** when the key is present and null
    (the default only applies to a MISSING key), and ``None < str`` raises
    ``TypeError`` — 502-ing the section on one malformed upstream row. Coerce.
    """
    return record.get("date") or ""


# ``_extract_year`` is imported from app.utils.period_labels — the shared version
# is null-safe (``record.get("date") or ""``); the local copy this replaces did
# ``len(record.get("date", ""))`` and raised TypeError on a null date.


def _annual_period_label(record: Dict[str, Any]) -> str:
    """DISPLAY label for an annual row, e.g. '2025' — the FISCAL year.

    `/stable` rows carry no ``calendarYear``, so the old ``date[:4]`` label called a
    52/53-week filer's FY2025 (ended 2026-01-03: Cadence, Snap-on) "2026" — a year that
    has not ended — and gave Kellanova two bars both labelled "2022" (FY2021 ends
    2022-01-01, FY2022 ends 2022-12-31). The benchmark JOIN keeps the calendar key
    (``_match_period``), because the stored annual benchmarks are keyed that way.
    """
    return annual_fiscal_year(record) or _extract_year(record)


# A year-ago comparison row must END 50-55 weeks before the current one: 52 weeks is
# 364 days, a 53-week year 371, a calendar year 365/366. Pairing by YEAR LABEL instead
# compared Disney's Q1 FY23 (ended 2022-12-31) with Q1 FY21 (ended 2022-01-01 → the
# same "2022" key was overwritten) and printed +45% where the truth is +7.8%, and
# nulled every 53-week filer's latest annual YoY as a "2024 -> 2026 year gap".
_YOY_MIN_DAYS = 350
_YOY_MAX_DAYS = 385
_YOY_TARGET_DAYS = 364


def _period_end(record: Dict[str, Any]) -> Optional[datetime]:
    """Parsed period-END date of a statement row, or None when absent/unparsable."""
    raw = record.get("date")
    if not raw:
        return None
    try:
        return datetime.strptime(str(raw)[:10], "%Y-%m-%d")
    except (ValueError, TypeError):
        return None


def _fiscal_year_int(record: Dict[str, Any]) -> Optional[int]:
    try:
        return int(str(record.get("fiscalYear") or "").strip())
    except ValueError:
        return None


def _year_ago_row(
    record: Dict[str, Any],
    end: datetime,
    candidates: List[Tuple[datetime, Dict[str, Any]]],
) -> Optional[Dict[str, Any]]:
    """The candidate whose period ended 350-385 days before ``end`` (nearest 364 wins;
    a fiscalYear exactly one lower breaks a tie). None when no row qualifies — a gap,
    a fiscal-year-end change, or the oldest row — which the caller turns into a null
    YoY rather than a comparison against the wrong base."""
    cur_fy = _fiscal_year_int(record)
    best: Optional[Dict[str, Any]] = None
    best_key: Optional[Tuple[int, int]] = None
    for cand_end, cand in candidates:
        gap = (end - cand_end).days
        if not (_YOY_MIN_DAYS <= gap <= _YOY_MAX_DAYS):
            continue
        cand_fy = _fiscal_year_int(cand)
        fy_miss = 0 if (cur_fy is not None and cand_fy == cur_fy - 1) else 1
        key = (abs(gap - _YOY_TARGET_DAYS), fy_miss)
        if best_key is None or key < best_key:
            best, best_key = cand, key
    return best


def _ends_a_short_period(
    end: datetime, candidates: List[Tuple[datetime, Dict[str, Any]]],
) -> bool:
    """True when the annual row ending at ``end`` follows its predecessor by less than
    50 weeks — a fiscal-year-end TRANSITION stub (e.g. a 6-month period). A full year
    measured against a stub would print a doubled "growth"; the caller nulls that YoY.
    Same-date duplicates (gap 0) are not a predecessor."""
    return any(0 < (end - cand_end).days < _YOY_MIN_DAYS for cand_end, _ in candidates)


def _quarterly_period_label(
    record: Dict[str, Any], use_fiscal_year: bool = False
) -> str:
    """Build quarterly period label like \"Q1'21\" from FMP income statement."""
    period = record.get("period") or ""  # "Q1", "Q2", etc. (null-safe)
    # Off-calendar fiscal years (e.g. Oracle, FY ends May 31) get non-monotonic
    # quarter LABELS when the fiscal quarter is paired with the calendar year
    # (fiscal Q1/Aug shares a calendar year with the prior fiscal Q4/May).
    # use_fiscal_year pairs it with FMP's fiscalYear ("Q1'26") for DISPLAY only;
    # the sector-benchmark join stays on the calendar label (see `_match_period`).
    if use_fiscal_year and record.get("fiscalYear"):
        year = str(record.get("fiscalYear"))
    else:
        year = _extract_year(record)
    if len(year) >= 4:
        return f"{period}'{year[-2:]}"
    return f"{period}'{year}"


def _quarterly_join_key(record: Dict[str, Any]) -> str:
    """Benchmark JOIN key for one quarterly row: the CALENDAR quarter its period ends in
    (``period_labels.calendar_quarter_label``, e.g. "Q3'25"; an end on day 1-7 counts as
    the previous month, so a 52/53-week Q4 closing 2026-01-03 is Q4'25). The stored
    quarterly benchmarks are keyed the same way (period_type ``calendar_quarter``,
    migration 184), so Microsoft's fiscal Q1 (Jul-Sep) meets its peers' Jul-Sep and
    Nvidia's Q4 ending late January meets their Jan-Mar (its END date's quarter) — no
    more 6-10-month mis-joins, and no
    off-calendar hide. ``""`` (no peer value) for an undated row: there is no key to
    join on, and inventing one is how the old mis-joins began. Shared rule with
    profit_power_service so the two cards agree on which quarter a peer value is.
    """
    return calendar_quarter_label(record)


#: Maps a finite raw statement value to the value a series charts, or None (no reading).
Reading = Callable[[float], Optional[float]]


# A half-year filer (BHP, many UK / Australian filers) reaches FMP's quarterly statements as
# "quarters" six months apart. Two six-month gaps in a row mark them — one gap alone is a
# quarterly filer with a missing quarter — and the first row of such a run that follows a
# three-month gap is still a quarter. A run with a row labelled Q1 or Q3 is a quarterly filer
# with missing rows (a half-year never ends there). The same dates rule as the chat tool's
# `_half_year_items` (2026-12-21).
_HALF_YEAR_GAP_DAYS = (150, 215)
_QUARTER_GAP_MAX_DAYS = 135


def _six_month_period_ends(records: List[Dict[str, Any]]) -> set:
    """The period ends (datetimes) of the quarterly rows that cover SIX months."""
    labels: Dict[datetime, set] = {}
    for rec in records:
        end = _period_end(rec)
        if end is not None:
            labels.setdefault(end, set()).add(str(rec.get("period") or "").strip().upper())
    days = sorted(labels)
    low, high = _HALF_YEAR_GAP_DAYS

    def _gap(a: datetime, b: datetime) -> int:
        span = (b - a).days
        return 2 if low <= span <= high else 1 if span <= _QUARTER_GAP_MAX_DAYS else 0

    gaps = [_gap(a, b) for a, b in zip(days, days[1:])]
    half: set = set()
    for i in range(len(gaps) - 1):
        if gaps[i] == 2 and gaps[i + 1] == 2:
            window = list(days[i + 1:i + 3])
            if i == 0 or gaps[i - 1] != 1:
                window.insert(0, days[i])
            if any(labels[d] & {"Q1", "Q3"} for d in window):
                continue
            half.update(window)
    return half


def _currency_changed(rec: Dict[str, Any], prev_rec: Optional[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    """(old, new) when both rows state a reporting currency and they differ, else None. A
    missing or unreadable code on either side changes nothing (never a guess)."""
    if prev_rec is None:
        return None
    new, old = currency_code(rec.get("reportedCurrency")), currency_code(prev_rec.get("reportedCurrency"))
    return (old, new) if new and old and new != old else None


def _merge_same_label(
    results: List[Dict[str, Any]], all_rows: List[Dict[str, Any]], is_quarterly: bool,
    *, ticker: str, metric_key: str,
) -> List[Dict[str, Any]]:
    """ONE point per period label (2026-12-21). FMP can send a restated row beside the
    original (same period end) or, after a fiscal-year-end change, two periods with one
    label; each drew its own bar under the same label, and iOS keys a bar on its label.

    Annual: `preferred_annual_row` (a full year over a transition stub, then the latest-dated,
    then the first row FMP lists for a date — its restatement). Quarterly: the latest-dated,
    then the first listed. The kept point keeps its own YoY. One WARNING per call."""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for point in results:
        groups.setdefault(point["period"], []).append(point)
    if all(len(members) == 1 for members in groups.values()):
        return results
    keep: set = set()
    for label, members in groups.items():
        if len(members) == 1:
            keep.add(id(members[0]))
            continue
        if is_quarterly:
            winner = max(
                enumerate(members),
                key=lambda item: (item[1]["_end"] or datetime.min, -item[0]),
            )[1]
        else:
            chosen = preferred_annual_row([m["_rec"] for m in members], all_rows)
            winner = next(m for m in members if m["_rec"] is chosen)
        keep.add(id(winner))
    merged = [label for label, members in groups.items() if len(members) > 1]
    logger.warning(
        "growth %s %s %s: %d period label(s) carried more than one statement row (%s) — "
        "one bar kept per label (a restatement or a fiscal-year-end change)",
        ticker or "?", metric_key, "quarterly" if is_quarterly else "annual",
        len(merged), ", ".join(merged),
    )
    return [p for p in results if id(p) in keep]


def _read(record: Optional[Dict[str, Any]], metric_key: str,
          reading: Optional[Reading]) -> Optional[float]:
    """The charted value of ``metric_key`` in ``record``: ``_safe_float``, then ``reading``
    when given. None = no point (and no base for a YoY)."""
    if record is None:
        return None
    value = _safe_float(record, metric_key)
    if value is None or reading is None:
        return value
    return reading(value)


def _compute_growth_points(
    records: List[Dict[str, Any]],
    metric_key: str,
    is_quarterly: bool,
    *,
    reading: Optional[Reading] = None,
    ticker: str = "",
) -> List[Dict[str, Any]]:
    """
    Compute YoY growth data points from sorted income statement records.

    The year-ago base is chosen by PERIOD-END DATE SPAN (350-385 days earlier), never
    by year label — see ``_YOY_MIN_DAYS``. Quarterly additionally requires the same
    fiscal ``period`` ("Q1"). No qualifying base → the bar still charts with a null
    YoY (a gap or a fiscal-year-end change is a discontinuity, not zero growth).

    ``reading`` (2026-11-14, `app.utils.margins`) maps each finite raw value — the
    current one AND its year-ago base — to the charted value, or None: no point, and a
    YoY whose base reads None is None. The base is still the row 350-385 days earlier;
    a blank base never sends the comparison to an older row. Without it every value is
    charted as filed (every income-statement series).

    2026-12-21: one point per period label (`_merge_same_label`); no YoY across a change of
    reporting currency, nor between a six-month and a three-month quarterly row; a six-month
    row says so (`covers_six_months`) and joins no peer value.

    Returns list of dicts with period, value, yoy_change_percent, covers_six_months.
    """
    records = _as_list(records)
    if not records:
        return []
    # One row per period end: an original and its amendment share a date; the newest filing
    # wins (`newest_filing_per_date`, the rule Earnings and Profit Power read too).
    unique = newest_filing_per_date(records)
    if len(unique) < len(records):
        logger.warning(
            "growth %s %s %s: %d repeated statement row(s) for one period end dropped (the "
            "newest filing is kept)", ticker or "?", metric_key,
            "quarterly" if is_quarterly else "annual", len(records) - len(unique),
        )
    records = unique

    # Sort by date ascending (oldest first)
    sorted_recs = sorted(records, key=_sort_key_date)

    results = []

    if is_quarterly:
        # Same-fiscal-quarter rows with a usable period end, per period ("Q1" → rows).
        by_period: Dict[str, List[Tuple[datetime, Dict[str, Any]]]] = {}
        for rec in sorted_recs:
            end = _period_end(rec)
            if end is not None:
                by_period.setdefault(rec.get("period") or "", []).append((end, rec))
        six_month_ends = _six_month_period_ends(sorted_recs)

        for rec in sorted_recs:
            period = rec.get("period") or ""
            cal_year = _extract_year(rec)
            try:
                int(cal_year)
            except ValueError:
                continue  # no year at all → no label; unchanged from before

            current_val = _read(rec, metric_key, reading)
            if current_val is None:
                continue  # no chartable value for this quarter

            # A missing prior-year same quarter (FMP gap) must NOT drop the bar —
            # it has a real, chartable value. Emit it with a null YoY, mirroring
            # the annual branch's 'always emit the bar' invariant.
            end = _period_end(rec)
            prev_rec = (
                _year_ago_row(rec, end, by_period.get(period, []))
                if end is not None else None
            )
            prev_val = _read(prev_rec, metric_key, reading)
            yoy = _compute_yoy(current_val, prev_val)
            six_months = end is not None and end in six_month_ends
            prev_end = _period_end(prev_rec) if prev_rec is not None else None
            if yoy is not None and prev_end is not None and six_months != (prev_end in six_month_ends):
                # A half-year against a quarter (a filer that changed its cadence) is no
                # growth figure: one side covers twice the time of the other.
                logger.warning(
                    "growth quarterly %s %s: %s covers %s months and its year-ago row %s "
                    "covers %s — null YoY rather than comparing periods of different length",
                    ticker or "?", metric_key, rec.get("date"),
                    "six" if six_months else "three", prev_rec.get("date"),
                    "three" if six_months else "six",
                )
                yoy = None
            changed = _currency_changed(rec, prev_rec)
            if yoy is not None and changed:
                logger.warning(
                    "[growth-currency-change] %s metric=%s %s->%s at %s: null YoY (no figure "
                    "in one currency is compared with one in another)",
                    ticker or "?", metric_key, changed[0], changed[1], rec.get("date"),
                )
                yoy = None

            results.append({
                # period = fiscal label for DISPLAY; _match_period = the CALENDAR
                # quarter the period ends in (the benchmark join key) — see
                # `_quarterly_join_key`. A six-month row joins NO peer value: the stored
                # medians are three-month quarters.
                "period": quarterly_period_label(rec, use_fiscal_year=True),
                "_match_period": "" if six_months else _quarterly_join_key(rec),
                "value": current_val,
                "yoy_change_percent": yoy,
                "covers_six_months": True if six_months else None,
                "cal_year": cal_year,
                "quarter": period,
                "_end": end,
                "_rec": rec,
            })
    else:
        # Annual: every year with a finite value gets a bar, the OLDEST included (a
        # single-filing listing would otherwise chart nothing). Whether a YoY is
        # meaningful is decided separately — it must NOT drop the bar: a gap year
        # still has a real, chartable value. Emit the bar, null the YoY, break the line.
        dated: List[Tuple[datetime, Dict[str, Any]]] = [
            (end, rec) for rec in sorted_recs if (end := _period_end(rec)) is not None
        ]
        for rec in sorted_recs:
            current_val = _read(rec, metric_key, reading)
            if current_val is None:
                continue  # non-finite / missing value / no reading: genuinely unchartable

            yoy: Optional[float] = None
            end = _period_end(rec)
            if end is not None:
                prev_rec = _year_ago_row(rec, end, dated)
                if prev_rec is None:
                    if any(cand_end < end for cand_end, _ in dated):
                        logger.warning(
                            "growth annual: no prior year ending 350-385d before %s for "
                            "metric=%s (gap or fiscal-year-end change); emitting bar with "
                            "null YoY", rec.get("date"), metric_key,
                        )
                    # else: oldest point — nothing to compare against
                else:
                    prev_end = _period_end(prev_rec)
                    if prev_end is not None and _ends_a_short_period(prev_end, dated):
                        logger.warning(
                            "growth annual: prior period ending %s is a short transition "
                            "period for metric=%s; null YoY for %s rather than a full "
                            "year vs a stub", prev_rec.get("date"), metric_key,
                            rec.get("date"),
                        )
                    else:
                        yoy = _compute_yoy(current_val, _read(prev_rec, metric_key, reading))
                        changed = _currency_changed(rec, prev_rec)
                        if yoy is not None and changed:
                            logger.warning(
                                "[growth-currency-change] %s metric=%s %s->%s at %s: null "
                                "YoY (no figure in one currency is compared with one in "
                                "another)", ticker or "?", metric_key, changed[0], changed[1],
                                rec.get("date"),
                            )
                            yoy = None

            results.append({
                # period = FISCAL year for display; _match_period = the benchmark join
                # key (year of the period end minus 7 days — see annual_benchmark_key;
                # shared with profit_power_service so the two cards agree).
                "period": _annual_period_label(rec),
                "_match_period": annual_benchmark_key(rec) or _extract_year(rec),
                "value": current_val,
                "yoy_change_percent": yoy,
                "covers_six_months": None,
                "cal_year": _extract_year(rec),
                "quarter": None,
                "_end": end,
                "_rec": rec,
            })

    results = _merge_same_label(
        results, sorted_recs, is_quarterly, ticker=ticker, metric_key=metric_key,
    )
    for point in results:
        point.pop("_end", None)
        point.pop("_rec", None)
    return results


def latest_annual_growth(
    records: Any, metric_key: str, *, reading: Optional[Reading] = None, ticker: str = "",
) -> Tuple[Optional[float], Optional[str]]:
    """(YoY %, display period) of the NEWEST annual point the Growth chart draws for
    ``metric_key``: the figure the Growth card's row shows (`growth_snapshot_service._latest`
    reads the same point, ``points[-1]``, off the built `GrowthResponse`).

    Every rule of `_compute_growth_points` applies, because it IS that function: one row per
    period end (the newest filing), a base that ended 350-385 days earlier, no YoY over a short
    transition period or across a change of reporting currency, one point per fiscal year.
    (None, None) = no point; (None, "2025") = a newest point with no YoY. Pure. Shared with
    the overview's DEGRADED Growth card (OVFIN-2, 2026-12-22), which used to take the first
    two rows FMP listed: a same-date amendment, a transition stub or a currency switch printed
    a year-over-year figure the Growth chart refuses."""
    points = _compute_growth_points(
        records, metric_key, is_quarterly=False, reading=reading, ticker=ticker,
    )
    if not points:
        return None, None
    newest = points[-1]
    return newest.get("yoy_change_percent"), newest.get("period")


# The income fields the four income-statement charts read; the cash-flow chart reads FCF.
_CHARTED_INCOME_FIELDS = ("epsDiluted", "revenue", "netIncome", "operatingIncome")


def _charted_currencies(income_rows: List[Any], cashflow_rows: List[Any]) -> Set[str]:
    """The ISO codes stated by the statement rows behind the charted points; a row with no
    charted figure, or no readable code, adds none. ONE reading for the label
    (`_reporting_currency`) and the two-currency flag (`_currency_mixed`), 2026-12-22."""
    codes: Set[str] = set()
    for rows, fields, reading in (
        (income_rows, _CHARTED_INCOME_FIELDS, None),
        (cashflow_rows, ("freeCashFlow",), free_cash_flow_reading),
    ):
        for rec in rows:
            if not isinstance(rec, dict):
                continue
            if not any(_read(rec, field, reading) is not None for field in fields):
                continue
            code = currency_code(rec.get("reportedCurrency"))
            if code:
                codes.add(code)
    return codes


def _currency_mixed(income_rows: List[Any], cashflow_rows: List[Any]) -> bool:
    """True when the charted rows state two or more currencies (2026-12-22): a company that
    changed its reporting currency. `_reporting_currency` is then None, which alone also means
    "no code": the app captions "Figures in two currencies" instead of naming one, and the
    report's growth sheet never borrows the Revenue Engine's code (one of the two)."""
    return len(_charted_currencies(income_rows, cashflow_rows)) > 1


def _reporting_currency(
    ticker: str, income_rows: List[Any], cashflow_rows: List[Any],
) -> Optional[str]:
    """The ONE reporting currency of the statement rows behind the charted points
    (2026-12-21), or None: no row states a readable code, or the rows state more than one (a
    company that changed currency — its YoY across the change is already null;
    `_currency_mixed` tells the two apart). Never defaulted to USD: the app captions a non-USD
    code, and None keeps today's wording."""
    codes = _charted_currencies(income_rows, cashflow_rows)
    if len(codes) == 1:
        return next(iter(codes))
    if len(codes) > 1:
        logger.info(
            "[growth-currency-mixed] %s: the charted rows state %s — no reporting currency "
            "is named", ticker, "/".join(sorted(codes)),
        )
    return None


def _log_positive_capex(ticker: str, span: str, records: Any) -> None:
    """One WARNING per span for the capitalExpenditure rows filed POSITIVE (the statement
    files capex as a negative outflow): `capital_expenditure_reading` gives them no point —
    a sign anomaly or netted disposals is never shown as spending — and that must not be
    silent."""
    dates = [
        str(rec.get("date") or "?")
        for rec in _as_list(records)
        if (v := _safe_float(rec, "capitalExpenditure")) is not None and v > 0
    ]
    if dates:
        logger.warning(
            "[growth-capex-sign] ticker=%s span=%s: %d capitalExpenditure row(s) are positive "
            "(%s) - no reading, never shown as spending",
            ticker, span, len(dates), ", ".join(sorted(dates)[:4]),
        )


# ── Service ───────────────────────────────────────────────────────

class GrowthService:
    def __init__(self):
        self.fmp = get_fmp_client()
        self.supabase = get_supabase()

    def next_earnings_for(
        self, ticker: str, *, served: Optional[GrowthResponse] = None,
    ) -> EarningsStamp:
        """The next-earnings stamp of the build `get_growth_with_status(ticker)` serves
        from Tier 1: a ``yyyy-MM-dd`` string, None ("no pending announcement"), or
        CALENDAR_UNKNOWN — the lookup failed, nothing is noted for the ticker (evicted, or a
        value that never passed through this getter), or ``served`` is a different build.

        Call it right after a STRICT `get_growth_with_status` returns, before any further
        await, and pass the response it returned as ``served``. The Growth snapshot stores
        the stamp in its own 24h row and drops that row on the same day `growth_cache` drops
        (2026-12-21); it never persists a build whose stamp is CALENDAR_UNKNOWN. A stale
        value served under ``allow_stale`` is never noted (it never enters Tier 1)."""
        return _stamp_of(f"growth:{ticker.upper().strip()}", served)

    async def get_growth(self, ticker: str, *, allow_stale: bool = False) -> GrowthResponse:
        """Main entry point — two-tier cache-aside with in-flight dedup.

        Tier 1: in-memory dict (5 min) · Tier 2: Supabase ``growth_cache``
        (24h, invalidated early by the next earnings date). Mirrors
        profit_power_service, the reference template.
        """
        response, _degraded = await (
            self.get_growth_with_status(ticker, allow_stale=True) if allow_stale
            else self.get_growth_with_status(ticker)
        )
        return response

    async def _swr_rebuild(self, ticker: str) -> GrowthResponse:
        """The background rebuild: the strict getter, looking past a degraded Tier-1 build
        (`_revalidate`), as the response (its ``degraded`` set) the SWR helper checks."""
        response, _degraded = await self.get_growth_with_status(ticker, _revalidate=True)
        return response

    async def get_growth_with_status(
        self, ticker: str, *, allow_stale: bool = False, _revalidate: bool = False,
    ) -> Tuple[GrowthResponse, List[str]]:
        """`get_growth` plus the legs that failed in the build being served — the FMP
        statement legs, and ``"benchmarks"`` when a peer-benchmark read failed.

        ``degraded`` is empty for a Tier-2 hit (only complete builds are persisted) and
        for a complete build. A Tier-1 hit or an in-flight join reports the degradation of
        the build it received, so a caller with its own long-lived cache (the growth
        snapshot) can refuse to persist what this service itself refused to persist.

        The same list rides on the response itself (``GrowthResponse.degraded``), set on
        EVERY path from the memo for the value actually handed out — never trusted from
        a cached object — so the endpoint's body tells iOS not to keep a partial build.

        ``allow_stale`` (the detail route ONLY): after a strict Tier-2 miss, serve the stored
        row if `_stale_while_revalidate.classify_row` allows it (``degraded == []``) and
        rebuild in the background. A stale value never enters Tier 1.
        """
        # UNIQUE(ticker) in growth_cache is case-SENSITIVE, so "aapl" and "AAPL"
        # would occupy two rows and cost two FMP fan-outs (and the
        # profit_power_cache lookup below would miss). Every current caller
        # already uppercases; normalise here so that stays true.
        ticker = ticker.upper().strip()
        cache_key = f"growth:{ticker}"

        # ── Tier 1: in-memory ──
        cached = _cache_get(cache_key)
        # A stale-allowed caller (and the background rebuild, `_revalidate`) looks past a
        # degraded Tier-1 build to a good stored row / a fresh build.
        if cached is not None and not ((allow_stale or _revalidate) and _degraded_of(cache_key)):
            degraded_now = _degraded_of(cache_key)
            return _with_degraded(cached, degraded_now), degraded_now

        rebuild = lambda: self._swr_rebuild(ticker)  # noqa: E731
        probe: Optional[Tier2Probe] = None
        if allow_stale:
            # The stale memo first: a row served within the last minute needs no Supabase read.
            memo_row = _SWR.serve_memo(cache_key, rebuild)
            if memo_row is not None:
                return _with_degraded(memo_row.value, []), []
            if cached is not None and _SWR.recently_expired(cache_key):
                # A degraded Tier-1 build, and the stored row found unservable within the
                # minute: answer as a strict caller would, with no Supabase read.
                degraded_now = _degraded_of(cache_key)
                return _with_degraded(cached, degraded_now), degraded_now
            probe = Tier2Probe()

        # ── Tier 2: Supabase (in a thread — the SDK is sync) ──
        # The background rebuild skips it: its caller has just found the row not fresh.
        if _revalidate:
            db_cached = None
        elif probe is not None:
            db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker, probe)
        else:
            db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker)
        if db_cached is not None:
            logger.info(f"Growth Supabase HIT for {ticker}")
            # The row's earnings stamp, handed off by `_check_supabase_cache` for this very
            # object — taken BEFORE the copy below, which is a new object.
            row_stamp = _take_tier2_stamp(cache_key, db_cached)
            if row_stamp is CALENDAR_UNKNOWN:
                logger.warning(
                    "[growth-tier2-stamp-missing] ticker=%s step=tier2_hit: the Supabase hit "
                    "carried no earnings stamp hand-off — served; the Growth snapshot will "
                    "serve its copy but not persist it", ticker,
                )
            # Only complete builds are persisted; force the field so a stray value in a
            # hand-edited row can never mark (or un-mark) what is served.
            db_cached = _with_degraded(db_cached, [])
            _cache_set(cache_key, db_cached)
            _note_degraded(cache_key, [])
            _note_stamp(cache_key, db_cached, row_stamp)
            return db_cached, []

        # ── Stale-while-revalidate (opt-in) ──
        if allow_stale:
            stale = await _SWR.serve(
                cache_key,
                lambda: asyncio.to_thread(self._read_cache_row, ticker, probe),
                rebuild,
            )
            if stale is not None:
                return _with_degraded(stale.value, []), []
            if cached is not None:  # the degraded Tier-1 build, as a strict caller gets
                degraded_now = _degraded_of(cache_key)
                return _with_degraded(cached, degraded_now), degraded_now

        # ── In-flight dedup ──
        if cache_key in _inflight:
            logger.info(f"Growth in-flight JOIN for {ticker}")
            # SHIELDED. Awaiting the shared future directly means a joiner that gives up
            # (client disconnect, request timeout) CANCELS THE FUTURE ITSELF — and the leader's
            # `set_result` then raises InvalidStateError, 500ing a request whose data loaded
            # perfectly, while every other joiner gets a CancelledError. Verified: an
            # unshielded joiner cancellation makes the leader's set_result raise; a shielded
            # one leaves it untouched. Matches profit_power_service.py.
            joined = await asyncio.shield(_inflight[cache_key])
            # The leader notes its degradation BEFORE resolving the future.
            degraded_now = _degraded_of(cache_key)
            return _with_degraded(joined, degraded_now), degraded_now

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[cache_key] = future

        try:
            logger.info(f"Growth cache MISS for {ticker} — fetching from FMP")
            result, degraded = await self._build_growth(ticker)
            degraded = list(degraded)
            result = with_build_time(_with_degraded(result, degraded))
            next_earnings = await asyncio.to_thread(
                self._next_earnings_date_safe, ticker
            )

            # Best-effort write-through (never blocks the response) — but ONLY when the build
            # was complete. One transient FMP failure otherwise pins a hole in the chart for
            # 24 hours and bakes it into every paid report generated in that window.
            if degraded:
                logger.warning(
                    "Growth NOT persisted for %s (degraded: %s) — will rebuild after the "
                    "5-min in-memory TTL",
                    ticker, ", ".join(degraded),
                )
            elif next_earnings is CALENDAR_UNKNOWN:
                logger.warning(
                    "Growth NOT persisted for %s (next-earnings lookup failed — no "
                    "report-day bound for the 24h row); served from memory", ticker,
                )
            else:
                loop.run_in_executor(
                    None, self._upsert_supabase_cache_safe, ticker, result, next_earnings
                )

            _cache_set(cache_key, result)
            # A joiner reads the memos when it resumes after set_result below.
            _note_degraded(cache_key, degraded)
            _note_stamp(cache_key, result, next_earnings)
            # Guarded: a joiner that was cancelled before we shielded the join could have
            # already resolved this future, and a bare set_result would raise InvalidStateError.
            if not future.done():
                future.set_result(result)
            return result, list(degraded)
        except Exception as e:
            fail_shared_future(future, e)
            raise
        finally:
            # CancelledError is a BaseException, so the `except Exception` above does NOT
            # resolve the future when this coroutine is cancelled (a client disconnect
            # mid-fetch, or a pre-warm task cancelled at shutdown). Any joiner awaiting it
            # would then hang forever.
            #
            # Hand waiters a NORMAL exception rather than `future.cancel()`: a joiner awaiting
            # a cancelled future receives CancelledError, which inside an async handler reads
            # as "this request was cancelled" and propagates as task cancellation instead of
            # failing cleanly through the caller's own error path. Matches
            # profit_power_service.py and holders_service.py.
            if not future.done():
                future.set_exception(RuntimeError("in-flight growth fetch was cancelled"))
                future.exception()   # mark retrieved; silences the GC warning when unjoined
            _inflight.pop(cache_key, None)

    # ── Supabase helpers ──────────────────────────────────────────

    def _check_supabase_cache(
        self, ticker: str, probe: Optional[Tier2Probe] = None,
    ) -> Optional[GrowthResponse]:
        """Return the cached response if fresh (<24h and before next earnings).
        Synchronous — call via asyncio.to_thread()."""
        try:
            row = (
                self.supabase.table("growth_cache")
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

            cached_at = datetime.fromisoformat(cached_at_str.replace("Z", "+00:00"))
            if cached_at.tzinfo is None:  # defensive: column is timestamptz
                cached_at = cached_at.replace(tzinfo=timezone.utc)
            age = datetime.now(timezone.utc) - cached_at
            if age > timedelta(hours=24):
                logger.info(f"Growth Supabase cache STALE (age={age}) for {ticker}")
                return None

            next_earnings = entry.get("next_earnings_date")
            if next_earnings:
                today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                if today_str >= next_earnings:
                    logger.info(
                        f"Growth Supabase cache STALE (past earnings {next_earnings}) "
                        f"for {ticker}"
                    )
                    return None

            resp = self._decode_cache_entry(ticker, entry, cached_at)
            if resp is not None:
                # The row's stamp travels to the getter with this very object (a passed one
                # returned above; NULL / "" is "no pending announcement"), so the Growth
                # snapshot copying it drops its own row on the same day (2026-12-21). Keyed
                # like the getter's `cache_key`.
                _hand_off_tier2_stamp(
                    f"growth:{ticker.upper().strip()}", resp, next_earnings or None,
                )
            return resp
        except Exception as e:
            logger.warning(f"Growth Supabase cache check failed for {ticker}: {e}")
            return None

    def _decode_cache_entry(
        self, ticker: str, entry: Dict[str, Any], cached_at: datetime,
    ) -> Optional[GrowthResponse]:
        """The CONTENT gates of a stored row (no freshness check), shared by the strict
        `_check_supabase_cache` and the stale-while-revalidate read. May raise: both callers
        wrap it. ``as_of`` is the row's ``cached_at``."""
        json_data = entry.get("response_json")
        if not isinstance(json_data, dict):
            logger.warning("Growth Supabase cache row for %s is not an object — rebuilding",
                           ticker)
            return None
        json_data = dict(json_data)
        version = json_data.pop(_VERSION_KEY, None)
        if version != _GROWTH_PAYLOAD_VERSION:
            # Written by a build that paired YoY by year label (see the version note):
            # rebuild rather than serve a number this build would not compute.
            logger.info(
                "Growth Supabase cache STALE for %s (%s=%r, want %d) — rebuilding",
                ticker, _VERSION_KEY, version, _GROWTH_PAYLOAD_VERSION,
            )
            return None
        json_data["as_of"] = iso_utc(cached_at)
        try:
            return GrowthResponse(**json_data)
        except Exception as e:  # a shape change forces a rebuild, never a 500
            logger.warning(
                "Growth Supabase cache row for %s does not validate (%s: %s) — rebuilding",
                ticker, type(e).__name__, e,
            )
            return None

    def _read_cache_row(
        self, ticker: str, probe: Optional[Tier2Probe] = None,
    ) -> Optional[CachedRow]:
        """The stale-while-revalidate read: the strict query and content gates, no freshness
        gate. Synchronous — call via asyncio.to_thread()."""
        return read_cache_row_sync(
            self.supabase, service="growth", table="growth_cache",
            columns="response_json, cached_at, next_earnings_date", ticker=ticker,
            decode=lambda entry, cached_at: self._decode_cache_entry(ticker, entry, cached_at),
            probe=probe,
        )

    def _next_earnings_date_safe(self, ticker: str) -> EarningsStamp:
        """Reuse the profit-power cache's next-earnings date when present.

        Growth doesn't fetch the earnings calendar itself (it would be a sixth
        FMP call); the sibling cache for the same ticker already stores it, so
        read it opportunistically. None just means "expire on the 24h TTL".

        CALENDAR_UNKNOWN when the lookup itself RAISED: the getter then serves the
        build from memory and does not persist it. An ABSENT profit_power row is still
        None (the documented 24h fallback) — so a cold ticker during an earnings-calendar
        outage, when profit_power stops writing, still gets a 24h row with no report-day
        bound (accepted residual, P20).

        The date must be TODAY or later. profit_power writes the next PENDING
        report date (``_earnings_common.next_pending_earnings_date``), which is
        TODAY on report day: copying it makes this row stale for the rest of
        that day (``today >= next_earnings`` in ``_check_supabase_cache``), so
        Growth rebuilds after each 5-minute in-memory window and picks up the
        just-reported quarter — the report-day trade-off the other five
        Financials services already make. Rejecting it (the old ``>`` rule)
        fell back to the plain 24h TTL and kept the pre-release morning build
        until the next day.

        A date BEFORE today is still rejected: that profit_power row is old (its
        date only refreshes when someone hits the profit-power path), and a
        growth row carrying it would be born stale — the Supabase tier would
        never hit and every 5-minute window would re-run the 5-call FMP
        fan-out for as long as the stale date stayed in profit_power_cache.

        TODAY is a report day only when profit_power wrote it as one (2026-12-22,
        OVFIN-1). While a release's statement is pending, profit_power stamps its
        row TOMORROW (PP-B-4, "look again tomorrow") and records that kind
        (`NEXT_EARNINGS_KIND_KEY`). Read on the day it comes due, before Profit
        Power is rebuilt that day, it is TODAY: copied as such, this row and the
        Overview Growth card's snapshot row were born stale and rebuilt once per
        5-minute window until something rebuilt Profit Power (on up to 14 days a
        quarter). Such a stamp carries over to TOMORROW instead: Growth looks
        again tomorrow, as Profit Power does while the statement is pending. A
        plain TODAY keeps the report-day refresh above. A row without the kind
        (written before this, or any other stamp) reads as before.
        """
        try:
            row = (
                self.supabase.table("profit_power_cache")
                .select(_PP_STAMP_COLUMNS)
                .eq("ticker", ticker)
                .limit(1)
                .execute()
            )
            if row.data:
                entry = row.data[0]
                candidate = entry.get("next_earnings_date")
                now = datetime.now(timezone.utc)
                today_str = now.strftime("%Y-%m-%d")
                if (
                    candidate == today_str
                    and entry.get(NEXT_EARNINGS_KIND_KEY) == STATEMENT_PENDING_KIND
                ):
                    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
                    logger.info(
                        "Growth %s: profit_power_cache's stamp %s is PP-B-4's look-again "
                        "bound (a statement still pending), due today — not a report day; "
                        "this row is stamped %s", ticker, candidate, tomorrow,
                    )
                    return tomorrow
                if candidate and candidate >= today_str:
                    return candidate
                if candidate:
                    logger.info(
                        "Growth %s: ignoring stale next_earnings_date %s from "
                        "profit_power_cache (before today) — using the 24h TTL",
                        ticker, candidate,
                    )
        except Exception as e:
            logger.warning(
                "[growth-next-earnings-unavailable] ticker=%s step=next_earnings_lookup: "
                "%s: %s — this build is served from memory, NOT persisted",
                ticker, type(e).__name__, e,
            )
            return CALENDAR_UNKNOWN
        return None

    def _upsert_supabase_cache_safe(
        self,
        ticker: str,
        result: GrowthResponse,
        next_earnings: EarningsStamp,
    ) -> None:
        """Write-through to the Supabase tier. Best-effort: logged, never fatal."""
        if not stamp_is_persistable(next_earnings):
            # Belt-and-braces: the getter already refuses a CALENDAR_UNKNOWN build.
            logger.warning(
                "Growth upsert REFUSED for %s — next_earnings_date %r is not a date "
                "(a failed next-earnings lookup is never persisted)", ticker, next_earnings,
            )
            return
        try:
            self.supabase.table("growth_cache").upsert(
                {
                    "ticker": ticker,
                    "response_json": {
                        **result.model_dump(), _VERSION_KEY: _GROWTH_PAYLOAD_VERSION,
                    },
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "next_earnings_date": next_earnings,
                },
                on_conflict="ticker",
            ).execute()
        except Exception as e:
            logger.warning(f"Growth Supabase upsert failed for {ticker}: {e}")

    async def _build_growth(self, ticker: str) -> Tuple[GrowthResponse, list]:
        """Fetch income + cash flow statements, compute YoY growth, look up sector benchmarks.

        FIVE FMP calls (the profile, annual and quarterly income, annual and quarterly cash
        flow). The cash-flow rows feed free cash flow and the two chat-only series —
        operating cash flow and capital expenditure (cash spent, positive) — with no extra
        call; each reads its rows through an `app.utils.margins` reading, so FMP's zero-filled
        cash-flow row is a gap, never a 0.00 point with a -100% YoY. For a company whose
        `score_excluded_rows` holds "fcf_growth" (banks, insurers, lenders, brokers) FCF and
        operating cash flow are emptied and named in `series_not_meaningful`; capex stays.
        """

        # Phase 1: parallel fetch — profile + income + cash flow (5 FMP calls)
        (
            profile,
            annual_income,
            quarterly_income,
            annual_cashflow,
            quarterly_cashflow,
        ) = await asyncio.gather(
            self.fmp.get_company_profile(ticker),
            self.fmp.get_income_statement(ticker, period="annual", limit=16),
            self.fmp.get_income_statement(ticker, period="quarter", limit=80),
            self.fmp.get_cash_flow_statement(ticker, period="annual", limit=16),
            self.fmp.get_cash_flow_statement(ticker, period="quarter", limit=80),
            return_exceptions=True,
        )

        # Handle failures gracefully
        # Legs replaced by an empty default. Such a build still renders — a missing
        # quarterly cash-flow leg simply yields no quarterly FCF series — but persisting it
        # to the 24h Supabase tier pins that hole for a day and freezes it into paid reports.
        degraded: list[str] = []

        if isinstance(profile, Exception):
            logger.warning(f"Profile fetch failed for {ticker}: {profile}")
            profile = {}
            degraded.append("profile")
        if isinstance(annual_income, Exception):
            logger.error(f"Annual income fetch failed for {ticker}: {annual_income}")
            annual_income = []
            degraded.append("annual_income")
        if isinstance(quarterly_income, Exception):
            logger.error(f"Quarterly income fetch failed for {ticker}: {quarterly_income}")
            quarterly_income = []
            degraded.append("quarterly_income")
        if isinstance(annual_cashflow, Exception):
            logger.error(f"Annual cash flow fetch failed for {ticker}: {annual_cashflow}")
            annual_cashflow = []
            degraded.append("annual_cashflow")
        if isinstance(quarterly_cashflow, Exception):
            logger.error(f"Quarterly cash flow fetch failed for {ticker}: {quarterly_cashflow}")
            quarterly_cashflow = []
            degraded.append("quarterly_cashflow")

        # A statement leg FMP answered with something other than a list (a 200 error object,
        # null) is a FAILED leg too (2026-12-21): read as "no rows" it emptied the series
        # and the build was persisted for 24 h. A genuine [] (a new listing) is not one.
        def _list_leg(leg: Any, name: str) -> List[Any]:
            if isinstance(leg, list):
                return leg
            logger.warning(
                "[growth-leg-not-a-list] ticker=%s step=%s: answered %s, not a list — "
                "treated as a failed leg; served from memory, not persisted",
                ticker, name, type(leg).__name__,
            )
            if name not in degraded:
                degraded.append(name)
            return []

        annual_income = _list_leg(annual_income, "annual_income")
        quarterly_income = _list_leg(quarterly_income, "quarterly_income")
        annual_cashflow = _list_leg(annual_cashflow, "annual_cashflow")
        quarterly_cashflow = _list_leg(quarterly_cashflow, "quarterly_cashflow")

        # Phase 2: get sector from profile (normalize to canonical name for benchmark lookup)
        raw_sector = profile.get("sector", "") if isinstance(profile, dict) else ""
        sector = _normalize_sector(raw_sector)
        # Industry-relative benchmarks: prefer the company's INDUSTRY peer group,
        # fall back to its sector per (metric, period). FMP industry names match
        # the benchmark table directly, so no normalization is needed.
        industry = profile.get("industry", "") if isinstance(profile, dict) else ""

        # Phase 3: compute target ticker's YoY growth for the 5 charted metrics (+2 chat-only)
        # EPS & Revenue (from income statement)
        eps_annual_points = _compute_growth_points(annual_income, "epsDiluted", is_quarterly=False, ticker=ticker)
        eps_quarterly_points = _compute_growth_points(quarterly_income, "epsDiluted", is_quarterly=True, ticker=ticker)
        rev_annual_points = _compute_growth_points(annual_income, "revenue", is_quarterly=False, ticker=ticker)
        rev_quarterly_points = _compute_growth_points(quarterly_income, "revenue", is_quarterly=True, ticker=ticker)
        # Net Income & Operating Income (from income statement)
        ni_annual_points = _compute_growth_points(annual_income, "netIncome", is_quarterly=False, ticker=ticker)
        ni_quarterly_points = _compute_growth_points(quarterly_income, "netIncome", is_quarterly=True, ticker=ticker)
        op_annual_points = _compute_growth_points(annual_income, "operatingIncome", is_quarterly=False, ticker=ticker)
        op_quarterly_points = _compute_growth_points(quarterly_income, "operatingIncome", is_quarterly=True, ticker=ticker)
        # Free Cash Flow (from cash flow statement). FMP zero-fills a cash-flow statement it
        # does not have: that 0 is no point (a gap), never 0.00 with a -100% YoY (owner
        # decision 2026-11-14, "Fix it too").
        fcf_annual_points = _compute_growth_points(
            annual_cashflow, "freeCashFlow", is_quarterly=False, reading=free_cash_flow_reading, ticker=ticker,
        )
        fcf_quarterly_points = _compute_growth_points(
            quarterly_cashflow, "freeCashFlow", is_quarterly=True, reading=free_cash_flow_reading, ticker=ticker,
        )
        # Chat-only (2026-11-14, "Yes, add capex"): operating cash flow and capital
        # expenditure from the SAME cash-flow rows — no new FMP call, no peer median, no chart.
        # Capex is the cash SPENT (FMP files it negative); a positive row is no reading, logged.
        ocf_annual_points = _compute_growth_points(
            annual_cashflow, "operatingCashFlow", is_quarterly=False,
            reading=operating_cash_flow_reading, ticker=ticker,
        )
        ocf_quarterly_points = _compute_growth_points(
            quarterly_cashflow, "operatingCashFlow", is_quarterly=True,
            reading=operating_cash_flow_reading, ticker=ticker,
        )
        capex_annual_points = _compute_growth_points(
            annual_cashflow, "capitalExpenditure", is_quarterly=False,
            reading=capital_expenditure_reading, ticker=ticker,
        )
        capex_quarterly_points = _compute_growth_points(
            quarterly_cashflow, "capitalExpenditure", is_quarterly=True,
            reading=capital_expenditure_reading, ticker=ticker,
        )
        _log_positive_capex(ticker, "annual", annual_cashflow)
        _log_positive_capex(ticker, "quarterly", quarterly_cashflow)

        # Phase 4: look up pre-computed sector benchmarks (fast DB lookup, cached) — only
        # for the metrics this company may be compared on at all (`financials_metric_gate`):
        # none for a listed non-lender member of a mixed industry (its industry median is a
        # lenders' yardstick). The verdict reads the trailing four of the quarters fetched
        # above (one input on every surface; unreadable → the curated list stands).
        network = resolve_payment_network(
            ticker, industry, trailing_interest_row(quarterly_income), source="growth",
        )
        # A bank's, insurer's, lender's or broker's cash flows swing with deposits, loans and
        # claims: its FCF and operating cash flow are not shown, and the response SAYS so
        # (`series_not_meaningful`, owner decision 2026-11-14 "Hide, say why") so chat never
        # reads the empty series as missing data. Capex is a real figure and stays.
        series_not_meaningful: List[str] = []
        if "fcf_growth" in score_excluded_rows(industry, network=network, ticker=ticker):
            fcf_annual_points, fcf_quarterly_points = [], []
            ocf_annual_points, ocf_quarterly_points = [], []
            series_not_meaningful = ["free_cash_flow", "operating_cash_flow"]
        all_yoy_metrics = comparable_peer_metrics(
            [
                "eps_yoy", "revenue_yoy", "net_income_yoy",
                "operating_income_yoy", "fcf_yoy",
            ],
            industry, network=network,
        )

        benchmarks_annual: Dict[str, Dict[str, float]] = {}
        benchmarks_quarterly: Dict[str, Dict[str, float]] = {}
        # Peer level of the value each benchmark cell SHOWS, per metric and period
        # label — feeds `peer_group_levels` for the legend wording.
        levels_annual: Dict[str, Dict[str, Optional[str]]] = {}
        levels_quarterly: Dict[str, Dict[str, Optional[str]]] = {}
        # Which benchmark reads FAILED (a DB error inside the lookup), as opposed to
        # answering "no rows for this peer group". The lookup degrades a failure to the
        # same empty shape and does not cache it, so the next build recovers — this
        # build must therefore not be persisted (a peer-less chart, and a snapshot
        # re-scored on absolute heuristics, pinned for 24h).
        failed_lookups: List[str] = []
        if sector and not all_yoy_metrics:
            # Nothing comparable: neither series read runs, no peer line is drawn, and the
            # build is NOT degraded (a company state, not an outage).
            logger.info(
                "Growth %s: no metric is compared with a peer median (industry=%r) — no "
                "benchmark read, no peer line", ticker, industry,
            )
        elif sector:
            lookup = get_sector_benchmark_lookup()
            # The lookup is SYNCHRONOUS (sync supabase-py + a time.sleep retry), and a
            # cold key costs two paginated PostgREST reads. Run each on a worker thread
            # so a cache miss cannot stall the single uvicorn worker's event loop.
            # Sequential on purpose: the keys differ, and a thread per call would only
            # add concurrent use of the shared sync client.
            rich_annual = await asyncio.to_thread(
                lookup.get_benchmark_series, industry, sector, all_yoy_metrics, "annual",
            )
            # Quarterly peers are the CALENDAR-quarter rows (migration 184): never the
            # legacy fiscal-keyed 'quarterly' rows, which pooled peer quarters 3-10
            # months apart for every off-calendar company.
            rich_quarterly = await asyncio.to_thread(
                lookup.get_benchmark_series, industry, sector, all_yoy_metrics,
                CALENDAR_QUARTER_PERIOD_TYPE,
            )
            if lookup_failed(rich_annual):
                failed_lookups.append("annual")
            if lookup_failed(rich_quarterly):
                failed_lookups.append("quarterly")
            # One peer group per line (`get_benchmark_series`): every point of a metric's
            # line is the same group's median for its own period, and the lookup already
            # hid incomplete periods, so a just-closed year draws NO peer value (never an
            # earlier year's). The levels are read from the RICH cells: the flatten
            # discards them.
            levels_annual = benchmark_levels(rich_annual)
            levels_quarterly = benchmark_levels(rich_quarterly)
            benchmarks_annual = flatten_benchmark_values(rich_annual)
            benchmarks_quarterly = flatten_benchmark_values(rich_quarterly)

        if failed_lookups:
            logger.warning(
                "Growth %s: benchmark lookup FAILED (%s) — peer line omitted; build marked "
                "degraded (benchmarks) and NOT persisted", ticker, "+".join(failed_lookups),
            )
            degraded.append("benchmarks")

        # Phase 5: assemble response with sector averages matched by period label
        def _to_schemas(
            points: List[Dict],
            metric_name: str,
            benchmarks: Dict[str, Dict[str, float]],
        ) -> List[GrowthDataPointSchema]:
            metric_benchmarks = benchmarks.get(metric_name, {})

            def _peer(cells: Dict[str, float], p: Dict[str, Any]) -> Optional[float]:
                # Match on the join key (_match_period), not the fiscal display label,
                # for both annual and quarterly points. "" = this point draws no peer
                # value (a quarter whose legacy key names another calendar quarter).
                key = p.get("_match_period", p["period"])
                return cells.get(key) if key else None

            return [
                GrowthDataPointSchema(
                    period=p["period"],
                    value=p["value"],
                    yoy_change_percent=p["yoy_change_percent"],
                    covers_six_months=p.get("covers_six_months"),
                    sector_average_yoy=_peer(metric_benchmarks, p),
                    # sector_average_qoq stays None: no client reads a QoQ peer value,
                    # and its lookup's failure used to degrade the whole build.
                )
                for p in points
            ]

        # (wire key, points, yoy metric, flattened benchmarks, levels) per series.
        series_specs = [
            ("eps_annual", eps_annual_points, "eps_yoy", benchmarks_annual, levels_annual),
            ("eps_quarterly", eps_quarterly_points, "eps_yoy", benchmarks_quarterly, levels_quarterly),
            ("revenue_annual", rev_annual_points, "revenue_yoy", benchmarks_annual, levels_annual),
            ("revenue_quarterly", rev_quarterly_points, "revenue_yoy", benchmarks_quarterly, levels_quarterly),
            ("net_income_annual", ni_annual_points, "net_income_yoy", benchmarks_annual, levels_annual),
            ("net_income_quarterly", ni_quarterly_points, "net_income_yoy", benchmarks_quarterly, levels_quarterly),
            ("operating_profit_annual", op_annual_points, "operating_income_yoy", benchmarks_annual, levels_annual),
            ("operating_profit_quarterly", op_quarterly_points, "operating_income_yoy", benchmarks_quarterly, levels_quarterly),
            ("fcf_annual", fcf_annual_points, "fcf_yoy", benchmarks_annual, levels_annual),
            ("fcf_quarterly", fcf_quarterly_points, "fcf_yoy", benchmarks_quarterly, levels_quarterly),
        ]
        peer_group_levels: Dict[str, str] = {}
        for key, pts, metric, bench, lvls in series_specs:
            level = _series_peer_level(pts, bench.get(metric, {}), lvls.get(metric, {}))
            if level is not None:
                peer_group_levels[key] = level

        charted_income = [*annual_income, *quarterly_income]
        charted_cashflow = [*annual_cashflow, *quarterly_cashflow]
        response = GrowthResponse(
            symbol=ticker,
            industry=industry or None,
            reporting_currency=_reporting_currency(ticker, charted_income, charted_cashflow),
            # 2026-12-22: "two currencies" said apart from "no code" (both leave the code None).
            currency_mixed=_currency_mixed(charted_income, charted_cashflow),
            eps_annual=_to_schemas(eps_annual_points, "eps_yoy", benchmarks_annual),
            eps_quarterly=_to_schemas(eps_quarterly_points, "eps_yoy", benchmarks_quarterly),
            revenue_annual=_to_schemas(rev_annual_points, "revenue_yoy", benchmarks_annual),
            revenue_quarterly=_to_schemas(rev_quarterly_points, "revenue_yoy", benchmarks_quarterly),
            net_income_annual=_to_schemas(ni_annual_points, "net_income_yoy", benchmarks_annual),
            net_income_quarterly=_to_schemas(
                ni_quarterly_points, "net_income_yoy", benchmarks_quarterly,
            ),
            operating_profit_annual=_to_schemas(op_annual_points, "operating_income_yoy", benchmarks_annual),
            operating_profit_quarterly=_to_schemas(
                op_quarterly_points, "operating_income_yoy", benchmarks_quarterly,
            ),
            free_cash_flow_annual=_to_schemas(fcf_annual_points, "fcf_yoy", benchmarks_annual),
            free_cash_flow_quarterly=_to_schemas(
                fcf_quarterly_points, "fcf_yoy", benchmarks_quarterly,
            ),
            # Chat-only: no benchmark metric, so never a peer value (`{}`) and no
            # `peer_group_levels` key (not in `series_specs`).
            operating_cash_flow_annual=_to_schemas(ocf_annual_points, "operating_cash_flow", {}),
            operating_cash_flow_quarterly=_to_schemas(
                ocf_quarterly_points, "operating_cash_flow", {},
            ),
            capital_expenditure_annual=_to_schemas(
                capex_annual_points, "capital_expenditure", {},
            ),
            capital_expenditure_quarterly=_to_schemas(
                capex_quarterly_points, "capital_expenditure", {},
            ),
            series_not_meaningful=series_not_meaningful,
            degraded=list(degraded),
            peer_group_levels=peer_group_levels,
        )
        return response, degraded


# ── Singleton ─────────────────────────────────────────────────────

_growth_service: Optional[GrowthService] = None


def get_growth_service() -> GrowthService:
    global _growth_service
    if _growth_service is None:
        _growth_service = GrowthService()
    return _growth_service
