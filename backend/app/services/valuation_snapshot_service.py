"""
Valuation Snapshot service — computes sector-relative valuation ratings
for P/E, P/S, P/FCF, and EV/EBITDA using pre-computed sector medians
from the sector_benchmarks table.

Uses the same data as the Financials tab (FMP financial_ratios + key_metrics)
so the user sees consistent numbers.

Uses a two-tier cache-aside pattern:
  Tier 1 — in-memory dict (5-minute TTL)
  Tier 2 — Supabase ``snapshot_cache`` table (24-hour TTL)

Matches the iOS SnapshotItemDTO struct.
"""

import asyncio
import logging
import math
import re
import time
from datetime import date, datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Tuple

from app.config import settings
from app.database import get_supabase
from app.utils.inflight import fail_shared_future
from app.utils.snapshot_rating import star_rating
from app.integrations.fmp import FMPNotEntitledException, get_fmp_client
from app.schemas.stock_overview import (
    DcfEstimateResponse,
    SnapshotItemResponse,
    SnapshotMetricResponse,
    StockOverviewResponse,
    snapshot_build_time,
    with_cached_build_time,
)
from app.services._earnings_common import (
    CALENDAR_UNKNOWN,
    EarningsStamp,
    has_reported_actual,
    next_earnings_stamp,
    stamp_is_persistable,
)
from app.services.company_shares_service import get_company_shares_service
from app.services.entitlements import (
    TIER_PRO,
    caydex_fair_value_unlocked,
    required_tier_for_caydex_fair_value,
)
from app.services.financials_metric_gate import (
    comparable_peer_metrics,
    resolve_payment_network,
    score_excluded_rows,
)
from app.services.health_check_service import earnings_stamp_passed
from app.services.sector_benchmark_lookup import (
    fs_industry_only,
    get_sector_benchmark_lookup,
    lookup_failed,
)
from app.services.sector_benchmark_service import _normalize_sector
from app.utils.earnings_yield import earnings_yield_text, parse_multiple
from app.utils.market_cap_currency import (
    currencies_differ,
    statement_currencies,
    statement_currency_market_cap,
    trading_currency,
)
from app.utils.period_labels import annual_fiscal_year

logger = logging.getLogger(__name__)

# ── In-memory cache ───────────────────────────────────────────────
_cache: Dict[str, Tuple[float, Any]] = {}
_CACHE_TTL = 300  # 5 minutes

# ── Payload version: invalidate rows written before a FORMATTING change ──────
#
# `snapshot_cache` stores `result.model_dump()`, i.e. the FORMATTED STRINGS — so a change
# to how a value is RENDERED does not reach a user until that row ages out, and the 24h
# window is long enough to be seen.
#
# It was seen. The "Neg." vs "—" fix rebuilt Key Statistics live while the Price card on
# the SAME SCREEN kept serving a pre-fix row, so one screen said both things about one
# company at once — the exact self-contradiction the bug report was about. Measured while
# fixing it: MRNA's row (written 16:22 UTC) still read "—" beside a Key Statistics
# "Neg.", while a cold RIVN rebuilt correctly.
#
# A VERSION, not a timestamp floor like `ticker_report_cache.CACHE_SCHEMA_FLOOR`. That
# pattern needs its literal to equal the deploy instant: set it earlier and rows the old
# build writes between the bump and the deploy survive; set it later and it is
# future-dated, which rejects even fresh rows and turns the cache permanently cold. A
# version has no such window — a row is either the current shape or it is not, whenever
# it was written. **Bump it whenever these strings change shape.**
#
# Forward-safe in both directions: an OLD build reading a NEW row rejects it on the version
# check before it parses anything (and a row that got past it would only have its extra keys
# ignored — Pydantic's default `extra="ignore"` — not raise). Nothing crashes; the worst
# case is one recomputation.
#
# 2 (2026-08-26): negative multiples render "Neg." (undefined) instead of "—" (unknown).
# 3 (2026-08-26): EV/EBITDA reads `enterpriseValueMultipleTTM` — the key `/stable`
#     actually populates — instead of falling through to a current-EV ÷ ANNUAL-EBITDA
#     reconstruction. Changes the number on every cached ticker (AAPL 32.19 → 27.59).
# 4 (2026-09-17): carries FMP's discounted-cash-flow value (`dcf`) for the Analysis tab's
#     Valuation Meter. Cached rows without it would render the meter with no DCF row.
# 5 (2026-09-30): a failed peer-benchmark lookup now marks the build degraded and it is
#     never persisted. A v4 row may have been written heuristic-only during such a
#     failure (the old lookup swallowed it) and would read back as clean; rebuild them.
# 6 (2026-10-07): P/FCF reads `priceToFreeCashFlowRatioTTM` — the key `/stable` sends —
#     instead of falling to market cap ÷ LAST FISCAL YEAR's FCF (KO 69.93 vs a true TTM
#     25.83); the peer median prints with decimals ("sector avg 0.98", was "sector avg 1");
#     with no peer median P/B, P/S, P/FCF and EV/EBITDA are unscored instead of scored on
#     P/E bands; NaN/inf inputs are dropped; each metric carries `peer_level` and the card
#     `computed_at`; the peer median itself comes from the 2026-10-07 lookup (a mature
#     same-period cell, never a partial year). Each snapshot service versions its OWN rows
#     (one `snapshot_cache` table, one row per category, same `_schema_v` key), so this
#     bump rebuilds the Price card only.
# 7 (2026-10-09, owner decision NET-4): a listed non-lender member of "Financial - Credit
#     Services" (`financials_metric_gate.NON_LENDER_MEMBERS`) is never compared with that
#     industry's median (a lenders' yardstick): no lookup, bare labels, and the card is
#     RATED only when at least two multiples were actually judged
#     (`_MIN_JUDGED_FOR_RATING`), else rating 0 with no `weighted_score` — the network-
#     scoped rule; every other company is unchanged. A v6 row of V read "P/E (2.72x sector
#     avg 11.7)" and 1/5 against lenders.
# 8 (2026-10-09, owner decision): Earnings Yield = 1 / the card's displayed P/E, compared with
#     1 / the P/E median at the P/E cell's peer level; "N/A" with no positive P/E. It was FMP's
#     net income ÷ market cap (C showed 8.09% beside P/E 13.75), which Ask Cay AI — deriving
#     every yield from the P/E beside it — contradicted.
# 9 (2026-10-21): the Financial Services peer rule (own industry from 10 companies, else no
#     peer — never the sector median; owner decision 2026-10-20), and an FS card with fewer
#     than two judged multiples is unrated (`peers_withheld`). A v8 row of JPM scored its
#     EV/EBITDA against the Financial Services sector (Banks - Diversified n=19 then).
# 10 (2026-11-05): `score_excluded_rows`: a bank's, an insurer's or a lender's P/S, P/FCF and
#     EV/EBITDA read "N/M" and do not vote, and P/E and P/B carry the card. A v9 row counted
#     them.
# 11 (2026-11-13, owner decision): each metric carries its comparison as numbers —
#     `numeric_value` and `peer_median`, in display units — for the report drill-down's
#     "Current (TTM)" legend line. A v10 row has neither, and a report built from it would
#     freeze without that line.
# 12 (2026-11-13, owner decision "Fallback TTM labels"): a P/FCF or EV/EBITDA row shown on a
#     LAST-FISCAL-YEAR basis carries no `numeric_value` / `peer_median` and names that year
#     (`period_label`), so the drill-down never calls it TTM. A v11 row did.
# 13 (2026-12-20): the row carries the next-earnings stamp (`_NEXT_EARNINGS_KEY`) and drops on
#     report day, as the Financial Health row does. A v12 row has none, and kept pre-earnings
#     multiples for up to 24h in reports built on the new quarter (NVDA 2026-11-18: P/E 19.64
#     on the card, 16.6 in the same report's own signals). The last-fiscal-year P/FCF and
#     EV/EBITDA rungs also take the market cap in the statements' currency.
# 14 (2026-12-22): stars round a half UP via app.utils.snapshot_rating.star_rating; pre-fix rows
#     held half-to-even stars (a 2.5 weighted mean stored 2★ "Soft", rebuilt it is 3★).
# 15 (2026-12-25): P/S, P/FCF and EV/EBITDA rest on a market cap that counts every share class
#     (`company_shares_service`). A v14 row of a two-class company could rest on one class.
# 16 (2027-01-01): the multiples of a foreign company whose US shares FMP counts wrong rest on the
#     right cap (`share_classes._us_share_factor`). A v15 row of BeOne held a P/S of 9.58, for 7.88.
_SNAPSHOT_PAYLOAD_VERSION = 16
_VERSION_KEY = "_schema_v"
# The earnings calendar's next pending date ("yyyy-MM-dd" or None), stored in the row JSON and
# popped on read — not a response field. Every writer since v13 stores it (None included), so a
# current-version row WITHOUT the key is a miss, never an unbounded 24h row (same rule and key as
# health_snapshot_service).
_NEXT_EARNINGS_KEY = "_next_earnings"
_STAMP_MISSING = object()
# Which DCF a cached row carries: True = the Caydex Fair Value Estimate (`caydex_estimate`),
# False/absent = FMP's model (`dcf`). A row that disagrees with settings.DCF_ENABLED is rebuilt,
# so flipping the switch takes effect within the in-memory TTL instead of after 24 h — and a
# row never serves FMP's number once ours is on, or ours once it is off.
_DCF_SOURCE_KEY = "_caydex_dcf"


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


# ── Build status of the value each key serves ─────────────────────
# A degraded build is SERVED (Tier 1 for 5 min, and to every in-flight joiner) but never
# persisted. The report collector freezes what it receives into the close-aligned
# ticker_data_cache and a paid report (the Valuation vital), so
# `get_valuation_snapshot_with_status` must report the status of the EXACT object handed
# out, on a Tier-1 hit and an in-flight join as much as on the build. Same role as
# growth_service's `_degraded_by_key`, but each entry holds `(value, degraded)` and a status
# is reported only for that very object (identity).
_degraded_by_key: Dict[str, Tuple[Any, List[str]]] = {}
# Larger than the Tier-1 cap: entries are written in lockstep with `_cache_set`, so the
# memo can only lose an entry Tier 1 still holds after twice as many writes.
_DEGRADED_MAX_ENTRIES = 2 * _CACHE_MAX_ENTRIES
# Reported when the served object has no memo entry (evicted, or a value reached Tier 1 by a
# path that never noted it). Fail CLOSED: an unknown provenance must not be frozen.
_STATUS_UNKNOWN = "status_unknown"


def _note_degraded(key: str, value: Any, degraded: List[str]) -> None:
    """Record the degraded legs of ``value``, the object now served under ``key``.

    Call it on EVERY write of a value to Tier 1, and before resolving the in-flight future
    with it, so a joiner resuming after `set_result` reads the leader's status."""
    _degraded_by_key.pop(key, None)
    _degraded_by_key[key] = (value, list(degraded))
    if len(_degraded_by_key) > _DEGRADED_MAX_ENTRIES:
        for _old in list(_degraded_by_key.keys())[: len(_degraded_by_key) - _DEGRADED_MAX_ENTRIES]:
            _degraded_by_key.pop(_old, None)


def _degraded_of(key: str, value: Any) -> Optional[List[str]]:
    """The degraded legs noted for exactly ``value`` under ``key``; None when unknown."""
    entry = _degraded_by_key.get(key)
    if entry is None or entry[0] is not value:
        return None
    return list(entry[1])


# ── Earnings stamp of a fresh build (2026-12-20) ──────────────────
# `_compute_with_status` notes the calendar's stamp for the snapshot it returns; the getter
# takes it back for exactly that object and stores it in the 24h row. Kept OUT of the
# `(snapshot, degraded)` return: the calendar feeds no value of this card, so losing it is not
# a degradation (the report may still use the card). No entry → CALENDAR_UNKNOWN: served, never
# written. Same design as health_snapshot_service.
_build_stamp_by_key: Dict[str, Tuple[Any, EarningsStamp]] = {}


def _note_build_stamp(key: str, value: Any, next_earnings: EarningsStamp) -> None:
    _build_stamp_by_key.pop(key, None)
    _build_stamp_by_key[key] = (value, next_earnings)
    if len(_build_stamp_by_key) > _DEGRADED_MAX_ENTRIES:
        for _old in list(_build_stamp_by_key.keys())[
            : len(_build_stamp_by_key) - _DEGRADED_MAX_ENTRIES
        ]:
            _build_stamp_by_key.pop(_old, None)


def _take_build_stamp(key: str, value: Any) -> EarningsStamp:
    """The stamp noted for exactly ``value`` (removed); CALENDAR_UNKNOWN when unknown."""
    entry = _build_stamp_by_key.pop(key, None)
    if entry is None or entry[0] is not value:
        return CALENDAR_UNKNOWN
    return entry[1]


# The hours between a release and FMP adding it to the statements: the calendar already names
# the quarter AFTER next, so its stamp would let a card built on the old four quarters live 24h.
_NEW_QUARTER_WAIT_DAYS = 5
# The quarter a release reports ended at most ~90 days before it (a 10-K's deadline); the one
# before it at least ~95 (a 13-week quarter plus the few days the fastest reporters take).
_REPORTED_QUARTER_MAX_AGE_DAYS = 95


def _awaiting_reported_quarter(
    ec_raw: Any, balance_sheet: Any, today: Optional[date] = None,
) -> bool:
    """True when the calendar shows a report released in the last `_NEW_QUARTER_WAIT_DAYS` days
    but the newest quarterly balance sheet is still the quarter before it — FMP's TTM figures
    then are too. False whenever either date is unknown."""
    today = today or datetime.now(timezone.utc).date()
    end = _iso_day(balance_sheet.get("date")) if isinstance(balance_sheet, dict) else None
    released = [
        day for row in (ec_raw if isinstance(ec_raw, list) else [])
        if isinstance(row, dict) and has_reported_actual(row)
        and (day := _iso_day(row.get("date"))) is not None and day <= today
    ]
    if end is None or not released:
        return False
    newest = max(released)
    return (
        (today - newest).days <= _NEW_QUARTER_WAIT_DAYS
        and (newest - end).days >= _REPORTED_QUARTER_MAX_AGE_DAYS
    )


def _iso_day(raw: Any) -> Optional[date]:
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


# ── In-flight deduplication ───────────────────────────────────────
_inflight: Dict[str, asyncio.Future] = {}

# ── Ticker validation ────────────────────────────────────────────
_TICKER_RE = re.compile(r"^[A-Z]{1,5}(-[A-Z]{1,2})?$")


def _validate_ticker(ticker: str) -> str:
    ticker = ticker.upper().strip()
    if not _TICKER_RE.match(ticker):
        raise ValueError(f"Invalid ticker symbol: {ticker!r}")
    return ticker


# ── Helpers ───────────────────────────────────────────────────────

def _safe_float(record: Dict[str, Any], key: str) -> Optional[float]:
    val = record.get(key)
    if val is None:
        return None
    try:
        f = float(val)
    except (ValueError, TypeError):
        return None
    # NaN / ±inf ("NaN" / "Infinity" strings, an upstream overflow) are absent, as in the
    # sibling snapshot services: a NaN multiple fails every `<= 0` guard below, then prints
    # "nan" and scores 1 (`nan / median` compares False against every band).
    return f if math.isfinite(f) else None


def split_peer_cells(
    cells: Any,
) -> Tuple[Dict[str, Optional[float]], Dict[str, Optional[str]]]:
    """``({metric: median | None}, {metric: "industry" | "sector" | None})`` from
    `SectorBenchmarkLookup.get_current_benchmarks`' ``{metric: cell | None}``.

    Shared by the Price, Profitability and Financial Health cards: the value scores and
    labels a metric, the level is that metric's `peer_level`. A level is reported only
    beside a usable value, and a value that is not a finite number is dropped (logged) —
    it would otherwise print "nan" into a label."""
    values: Dict[str, Optional[float]] = {}
    levels: Dict[str, Optional[str]] = {}
    if not isinstance(cells, dict):
        return values, levels
    for metric, cell in cells.items():
        value: Optional[float] = None
        level: Optional[str] = None
        if isinstance(cell, dict):
            raw = cell.get("value")
            if raw is not None:
                try:
                    f = float(raw)
                except (TypeError, ValueError):
                    f = None
                if f is not None and math.isfinite(f) and not isinstance(raw, bool):
                    value = f
                else:
                    logger.warning(
                        "[peer-cell-malformed] metric=%s value=%r level=%r — no peer "
                        "comparison for this metric", metric, raw, cell.get("level"),
                    )
            if value is not None and cell.get("level") in ("industry", "sector"):
                level = cell["level"]
        values[metric] = value
        levels[metric] = level
    return values, levels


def _fmt_ratio(val: Optional[float]) -> str:
    """Format a valuation ratio for display. THREE outcomes, not two.

    A price multiple is undefined when its denominator is negative — a company losing
    money has no meaningful P/E, and one with negative book equity has no meaningful P/B.
    But "undefined" and "we could not fetch it" are different facts, and this used to
    collapse both to "—".

    That cost a TestFlight report ("Data is missing? Double check for me", MRNA): FMP
    returns `priceToEarningsRatioTTM = -18.75` for Moderna, we knew the number, and the
    card said the same thing it says when the upstream is down. Worse, the SAME card
    rendered `P/FCF = "Neg."` two rows below, because `_fmt_pfcf` had already worked this
    out and the rule was never generalised.

      None → "—"      genuinely unknown
      < 0  → "Neg."   known, and the multiple is undefined because earnings/book/etc.
                      are negative — which is itself the useful signal
      0    → "—"      FMP uses 0 for absent on these fields; a true zero multiple is not
                      a real quantity either way
      > 0  → the number

    ⚠️ DISPLAY ONLY. `_valuation_score` and `_sector_ctx` take the float and already treat
    `<= 0` as "no comparison" — do not route scoring through here, or a loss-maker's star
    rating would move as a side effect of a copy change.
    """
    if val is None or val == 0:
        return "—"
    if val < 0:
        return "Neg."
    return f"{val:.2f}"


def _fmt_pfcf(
    pfcf: Optional[float],
    km: Dict[str, Any],
    cf: Optional[Dict[str, Any]] = None,
) -> str:
    """P/FCF is undefined when free cash flow is negative. Surface that
    explicitly as "Neg." so the user knows the company is burning cash —
    different signal from "data missing" ("—"). Detected via the TTM
    `freeCashFlowYieldTTM` field (key-metrics-ttm), which carries the sign of
    TTM FCF; falls back to the LAST FISCAL YEAR's `freeCashFlow` only when no
    TTM yield is known at all.
    """
    # The ratio itself carries the sign when we have it, so `_fmt_ratio` now answers the
    # whole question — this function exists only for the case FMP leaves the ratio absent
    # (MRNA: the TTM ratio is null) and the SIGN has to be recovered from a sibling field.
    # `!= 0` keeps the old fall-through for a zero ratio, which on these fields means
    # "absent" rather than "zero".
    if pfcf is not None and pfcf != 0:
        return _fmt_ratio(pfcf)
    # `freeCashFlowYieldTTM` FIRST: it is the name /key-metrics-ttm sends, and the bare
    # name is never populated there — so the old read missed every TTM sign and decided on
    # the fiscal-year statement below, printing "Neg." for a company whose FY FCF was
    # negative but whose trailing year is positive. A known TTM sign decides; the FY
    # statement is consulted only when there is none.
    fcf_yield = _ttm_fcf_yield(km)
    if fcf_yield is not None:
        return "Neg." if fcf_yield < 0 else "—"
    if cf:
        fcf = _safe_float(cf, "freeCashFlow")
        if fcf is not None and fcf < 0:
            return "Neg."
    return "—"


def _ttm_fcf_yield(km: Dict[str, Any]) -> Optional[float]:
    """TTM free-cash-flow yield from /key-metrics-ttm (decimal; its sign is TTM FCF's)."""
    return _first_valid(
        _safe_float(km, "freeCashFlowYieldTTM"),
        _safe_float(km, "freeCashFlowYield"),
    )


def _first_valid(*vals: Optional[float]) -> Optional[float]:
    """The first value that is not None (0 counts as a value), else None."""
    for v in vals:
        if v is not None:
            return v
    return None


def _valuation_score(value: Optional[float], sector_median: Optional[float]) -> int:
    """
    Score 1-5 based on how a company's valuation compares to sector median.
    Lower multiples = better value (inverted scoring).

    The no-median branch is a set of P/E BANDS. Only P/E may use it: the other four
    multiples go through `_peer_relative_score`, which has no fallback (2026-10-07).
    """
    if value is None or value <= 0:
        return 3  # neutral if no data

    if sector_median is None or sector_median <= 0:
        # Absolute fallback thresholds (no sector data available) — P/E bands
        if value < 10:
            return 5
        if value < 18:
            return 4
        if value < 28:
            return 3
        if value < 40:
            return 2
        return 1

    ratio = value / sector_median
    if ratio <= 0.7:
        return 5   # 30%+ cheaper than sector
    if ratio <= 0.9:
        return 4   # 10-30% cheaper
    if ratio <= 1.2:
        return 3   # within 20% of sector
    if ratio <= 1.5:
        return 2   # 20-50% more expensive
    return 1        # 50%+ more expensive


def _peer_relative_score(value: Optional[float], sector_median: Optional[float]) -> Optional[int]:
    """1-5 score of P/B, P/S, P/FCF or EV/EBITDA against its peer median; None with no
    usable median.

    These four used to fall through to `_valuation_score`'s P/E bands when the median was
    missing, so a P/S of 7.5 (rich for most groups) read "5/5, under 10" and a P/B of 45
    "1/5" on a scale built for earnings multiples. With no peer the metric is UNSCORED:
    its `score` is None (not a verdict driver) and it votes the neutral 3 in the card's
    composite — exactly what a missing value already votes."""
    median = _usable_median(sector_median)
    if median is None:
        return None
    return _valuation_score(value, median)


def _usable_median(median: Optional[float]) -> Optional[float]:
    """A peer multiple's median the card may print and compare against, else None.

    Finite and still positive at the two decimals it prints with. A non-positive median
    anchors nothing, and one that prints "0.00" would sit beside a "1500.00x" multiple."""
    if median is None or not math.isfinite(median):
        return None
    return median if round(median, 2) > 0 else None


def _fmt_median(median: float) -> str:
    """A peer median as printed in a label: two decimals below 10, one from 10 up —
    "0.98", "4.25", "16.0", "22.4". It printed with NO decimals, so a P/S median of 0.98
    read "sector avg 1" beside a "7.50x" multiple and a 0.4 median "sector avg 0"."""
    return f"{median:.2f}" if round(median, 2) < 10 else f"{median:.1f}"


def _sector_ctx(val: Optional[float], sector_median: Optional[float]) -> str:
    """Build sector context string like '1.30x sector avg 22.4'. When the
    company's value is missing or non-positive (e.g. P/FCF rendered as
    "Neg." or EV/EBITDA unavailable) but the sector benchmark exists, we
    still emit "sector avg N" — iOS's displayLabel regex picks that up to
    render the "*" footnote marker. Returns '' only when no sector data.

    The words stay "sector avg" whatever the peer level: shipped iOS builds strip the
    suffix by the word "sector", and newer builds swap the wording by `peer_level`.
    """
    median = _usable_median(sector_median)
    if median is None:
        return ""
    if val is None or val <= 0:
        return f"sector avg {_fmt_median(median)}"
    ratio = val / median
    return f"{ratio:.2f}x sector avg {_fmt_median(median)}"


def _metric_name(label: str, ctx: str) -> str:
    """Metric name with its sector context (`_sector_ctx` / `_sector_ctx_pct`), if any.
    No '(—)' when data is missing."""
    return f"{label} ({ctx})" if ctx else label


def _fmt_pct(val: Optional[float]) -> str:
    """Format a decimal-form percentage for display (e.g. 0.0425 → '4.25%')."""
    if val is None or val <= 0:
        return "N/A"
    return f"{val * 100:.2f}%"


def _sector_ctx_pct(val: Optional[float], sector_median: Optional[float]) -> str:
    """Sector context for percentage metrics. Both inputs are decimals
    (e.g. 0.0425 for 4.25%). Output displays the median as a percent.
    Same fallback as `_sector_ctx`: emit "sector avg X%" when the company
    value is missing so iOS still adds the asterisk. A median that would print
    "0.00%" (or is not finite) is no benchmark."""
    if (
        sector_median is None
        or not math.isfinite(sector_median)
        or round(sector_median * 100, 2) <= 0
    ):
        return ""
    if val is None or val <= 0:
        return f"sector avg {sector_median * 100:.2f}%"
    ratio = val / sector_median
    return f"{ratio:.2f}x sector avg {sector_median * 100:.2f}%"



# ── Service ───────────────────────────────────────────────────────

class ValuationSnapshotService:
    def __init__(self):
        self.fmp = get_fmp_client()
        self.supabase = get_supabase()

    async def get_valuation_snapshot(self, ticker: str) -> SnapshotItemResponse:
        """Public entry point: the cached snapshot, plus — while settings.DCF_ENABLED — the
        Caydex Fair Value Estimate attached on EVERY serve.

        The estimate is never frozen into this 24 h row: it has its own caches (keyed to the ET
        date), and freezing it here stacked a second 24 h on top, so the Analysis tab could show
        yesterday's value while a report generated today showed today's. A fetch failure
        degrades to no row for this serve only."""
        snapshot, _degraded = await self.get_valuation_snapshot_with_status(ticker)
        return snapshot

    async def get_valuation_snapshot_with_status(
        self, ticker: str,
    ) -> Tuple[SnapshotItemResponse, List[str]]:
        """`get_valuation_snapshot` plus the degraded slices of the multiples build served.

        ``degraded`` is ``[]`` for a clean build and for a Supabase-tier hit (only clean
        builds are persisted). A Tier-1 hit and an in-flight join report the status of the
        build that produced the value they received. A served object with no recorded
        status reports ``["status_unknown"]`` (fail closed).

        The status describes the CACHED multiples snapshot only. The Caydex estimate
        attached at serve time has its own caches and its own failure mode (no row for
        this serve); the report reads its fair value separately, so a missing estimate is
        not reported here.
        """
        snapshot, degraded = await self.get_price_snapshot_with_status(ticker)
        return await self._attach_serve_time_estimate(ticker, snapshot), degraded

    async def get_price_snapshot_with_status(
        self, ticker: str,
    ) -> Tuple[SnapshotItemResponse, List[str]]:
        """The cached multiples snapshot and the status of the build served — RATING ONLY:
        never the serve-time Caydex Fair Value Estimate (`_attach_serve_time_estimate`).

        The estimate is Pro/Max on the stock screen (`gate_caydex_estimate`), and every
        `get_valuation_snapshot*` serve attaches it unredacted, so a caller that only needs
        the card's 1-5 rating — the portfolio Snapshots radar
        (`portfolio_insights_service.compute_quality_for_portfolio`) — reads this one and
        never holds the estimate at all. Same caches, in-flight dedup and status as
        `get_valuation_snapshot_with_status` (which is this plus the estimate)."""
        snapshot = await self._get_snapshot_cached(ticker)
        # Read before any further await: the memo describes exactly this object.
        cache_key = f"val_snapshot:{_validate_ticker(ticker)}"
        degraded = _degraded_of(cache_key, snapshot)
        if degraded is None:
            logger.warning(
                "Valuation snapshot status UNKNOWN for %s — reporting it degraded so it is "
                "not frozen into a long-lived cache", ticker,
            )
            degraded = [_STATUS_UNKNOWN]
        return snapshot, degraded

    async def peek_price_snapshot_with_status(
        self, ticker: str,
    ) -> Optional[Tuple[SnapshotItemResponse, List[str]]]:
        """CACHE-ONLY read: the in-memory tier, then the Supabase tier — never a build,
        never an FMP call, never an in-flight join, never the Caydex estimate. ``None`` on a
        miss. Same keys, TTLs and status notes as `get_price_snapshot_with_status` (a
        Supabase hit is promoted to the memory tier and noted clean, exactly as there). For
        a caller that must rate what is already known without starting work — the portfolio
        Snapshots radar (`portfolio_insights_service.compute_quality_for_portfolio`).
        Mirrors `growth_snapshot_service.peek_growth_snapshot_with_status`.
        A failed Supabase read RAISES (logged), never reads as a miss: a caller that never
        builds (the weekly digest) counts it Not known, never Not rated."""
        ticker = _validate_ticker(ticker)
        notes_key = f"val_snapshot:{ticker}"
        cache_key = notes_key + get_company_shares_service().count_key(ticker)
        cached = _cache_get(cache_key)
        if cached is not None:
            degraded = _degraded_of(notes_key, cached)
            return cached, (degraded if degraded is not None else [_STATUS_UNKNOWN])
        db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker,
                                            raise_errors=True)
        if db_cached is None:
            return None
        logger.info(f"Valuation snapshot Supabase HIT (peek) for {ticker}")
        _cache_set(cache_key, db_cached)
        # Only clean builds are persisted, so a Tier-2 row is clean by construction.
        _note_degraded(notes_key, db_cached, [])
        return db_cached, []

    async def _attach_serve_time_estimate(
        self, ticker: str, snapshot: SnapshotItemResponse,
    ) -> SnapshotItemResponse:
        """While settings.DCF_ENABLED, a COPY carrying today's Caydex estimate (FMP's DCF
        retired); otherwise the cached object itself (recording the shadow estimate when
        DCF_SHADOW is on).

        The copy also carries `caydex_estimate_unavailable` — True when the estimate's inputs
        could not be fetched for this serve, else None (never False) — so the Analysis tab says
        "temporarily unavailable" instead of drawing no row. It describes the estimate, not the
        multiples build, so it is never part of the degraded status."""
        if not settings.DCF_ENABLED:
            if settings.DCF_SHADOW:
                _shadow_record(_validate_ticker(ticker))
            return snapshot
        estimate, unavailable = await caydex_estimate_with_status(_validate_ticker(ticker))
        return snapshot.model_copy(update={
            "caydex_estimate": estimate,
            "dcf": None,
            "caydex_estimate_unavailable": True if unavailable else None,
        })

    async def _get_snapshot_cached(self, ticker: str) -> SnapshotItemResponse:
        """Two-tier caching and in-flight dedup of the multiples snapshot.

        Every value it hands out has its build status noted (`_note_degraded`), which
        `get_valuation_snapshot_with_status` reads back."""
        ticker = _validate_ticker(ticker)
        notes_key = f"val_snapshot:{ticker}"
        cache_key = notes_key + get_company_shares_service().count_key(ticker)

        # ── Tier 1: in-memory cache ──
        cached = _cache_get(cache_key)
        if cached is not None:
            logger.info(f"Valuation snapshot in-memory HIT for {ticker}")
            return cached

        # ── Tier 2: Supabase cache ──
        db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker)
        if db_cached is not None:
            logger.info(f"Valuation snapshot Supabase HIT for {ticker}")
            _cache_set(cache_key, db_cached)
            # Only clean builds are persisted, so a Tier-2 row is clean by construction.
            _note_degraded(notes_key, db_cached, [])
            return db_cached

        # ── In-flight deduplication ──
        if cache_key in _inflight:
            logger.info(f"Valuation snapshot in-flight JOIN for {ticker}")
            return await asyncio.shield(_inflight[cache_key])

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[cache_key] = future

        try:
            logger.info(f"Valuation snapshot cache MISS for {ticker} — computing")
            result, degraded = await self._compute_with_status(ticker)
            # No await since the build returned: the note describes this object.
            next_earnings = _take_build_stamp(notes_key, result)

            # NEVER persist a degraded build. A single 429 on one of the seven slots is
            # folded into `{}` by `return_exceptions=True` and the meter still renders —
            # without its DCF row, or with blank multiples — so a transient blip written to
            # the 24h tier would be served as "no model" to every user for a day. The
            # 5-minute in-memory tier absorbs the retry storm. Mirrors profit_power /
            # signal_of_confidence. A permanent 402 (`FMPNotEntitledException`) is NOT
            # degradation — that slice will not come back on retry.
            if degraded:
                logger.warning(
                    "Valuation snapshot NOT persisted for %s (degraded slices: %s) — "
                    "will rebuild after the in-memory TTL", ticker, ", ".join(degraded),
                )
            elif not stamp_is_persistable(next_earnings):
                # Complete values (NOT degraded), but the row would have no report-day bound
                # and could outlive the next release by up to 24h.
                logger.warning(
                    "Valuation snapshot NOT persisted for %s (no usable report-day bound for "
                    "the 24h row: the earnings calendar could not be read, or a just-released "
                    "quarter is not in the figures yet); served from memory, rebuilt after "
                    "the in-memory TTL", ticker,
                )
            else:
                # Persist to Supabase in background thread
                asyncio.get_running_loop().run_in_executor(
                    None, self._upsert_supabase_cache, ticker, result, next_earnings,
                )

            _cache_set(cache_key, result)
            # Noted BEFORE set_result: a joiner reads it when it resumes.
            _note_degraded(notes_key, result, degraded)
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

    # ── Supabase helpers ──────────────────────────────────────────

    def _check_supabase_cache(
        self, ticker: str, raise_errors: bool = False,
    ) -> Optional[SnapshotItemResponse]:
        """The Tier-2 row, or None (a miss, a stale or old-format row). A FAILED read is logged
        and is None too — unless `raise_errors`: a cache-only peek re-raises it, so a caller that
        never builds tells "could not read" from "not computed" (round-5 review: a failed read
        counted "Not rated" in the weekly digest and was kept for the week)."""
        try:
            row = (
                self.supabase.table("snapshot_cache")
                .select("response_json, cached_at")
                .eq("ticker", ticker)
                .eq("category", "Price")
                .limit(1)
                .execute()
            )
            if not row.data:
                return None

            entry = row.data[0]
            cached_at_str = entry.get("cached_at")
            if not cached_at_str:
                return None

            cached_at = datetime.fromisoformat(cached_at_str.replace("Z", "+00:00"))
            age = datetime.now(timezone.utc) - cached_at
            if age > timedelta(hours=24):
                logger.info(f"Valuation snapshot Supabase STALE (age={age}) for {ticker}")
                return None
            json_data = dict(entry["response_json"] or {})
            version = json_data.pop(_VERSION_KEY, 1)
            next_earnings = json_data.pop(_NEXT_EARNINGS_KEY, _STAMP_MISSING)
            caydex_row = bool(json_data.pop(_DCF_SOURCE_KEY, False))
            if caydex_row != bool(settings.DCF_ENABLED):
                logger.info(
                    "Valuation snapshot DCF source (caydex=%s) != DCF_ENABLED=%s for %s — rebuilding",
                    caydex_row, settings.DCF_ENABLED, ticker,
                )
                return None
            if version != _SNAPSHOT_PAYLOAD_VERSION:
                # Written by a build that formatted these strings differently — see the
                # version's comment. Rebuild rather than serve a row that disagrees with
                # the rest of the screen.
                logger.info(
                    "Valuation snapshot payload v%s != v%s for %s — rebuilding",
                    version, _SNAPSHOT_PAYLOAD_VERSION, ticker,
                )
                return None
            if next_earnings is _STAMP_MISSING:
                logger.warning(
                    "Valuation snapshot Supabase row for %s carries no earnings stamp "
                    "(%r) — not written by this version's writer; rebuilding",
                    ticker, _NEXT_EARNINGS_KEY,
                )
                return None
            # Report day: the multiples' trailing year is about to change. The same rule as the
            # Health Check and Financial Health rows, so one report reads one trailing year.
            if earnings_stamp_passed(next_earnings):
                logger.info(
                    "Valuation snapshot Supabase STALE (past earnings %r) for %s",
                    next_earnings, ticker,
                )
                return None
            return SnapshotItemResponse(**with_cached_build_time(json_data, cached_at))

        except Exception as e:
            logger.warning(f"Valuation snapshot cache check failed for {ticker}: {e}")
            if raise_errors:
                raise
            return None

    def _upsert_supabase_cache(
        self, ticker: str, result: SnapshotItemResponse, next_earnings: EarningsStamp,
    ) -> None:
        """Write the 24h row with its next-earnings stamp. A stamp that is not a date or None
        (CALENDAR_UNKNOWN) is refused (the getter already refuses it — belt and braces)."""
        if not stamp_is_persistable(next_earnings):
            logger.warning(
                "Valuation snapshot upsert REFUSED for %s — earnings stamp %r is not a date "
                "(an unread earnings calendar is never persisted)", ticker, next_earnings,
            )
            return
        try:
            self.supabase.table("snapshot_cache").upsert(
                {
                    "ticker": ticker,
                    "category": "Price",
                    "response_json": {
                        # Both are serve-time only (`_attach_serve_time_estimate`): a stored
                        # flag would say "temporarily unavailable" for up to 24 h. The two
                        # plan-gate keys are per-REQUEST (`redact_caydex_estimate`, never set
                        # on this instance): a stored lock would lock every paid caller too.
                        **result.model_dump(
                            exclude={
                                "caydex_estimate", "caydex_estimate_unavailable",
                                "caydex_estimate_locked", "caydex_estimate_tier_required",
                            },
                        ),
                        _VERSION_KEY: _SNAPSHOT_PAYLOAD_VERSION,
                        _DCF_SOURCE_KEY: bool(settings.DCF_ENABLED),
                        _NEXT_EARNINGS_KEY: next_earnings,
                    },
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="ticker,category",
            ).execute()
        except Exception as e:
            logger.warning(f"Valuation snapshot upsert failed for {ticker}: {e}")

    # ── Core computation ──────────────────────────────────────────

    async def _compute(self, ticker: str) -> SnapshotItemResponse:
        """`_compute_with_status` without the degradation flag (tests and the overview's
        fallback card call this directly)."""
        snapshot, _degraded = await self._compute_with_status(ticker)
        return snapshot

    async def _compute_with_status(self, ticker: str) -> Tuple[SnapshotItemResponse, List[str]]:
        """Fetch TTM ratios + same fallback data as Financials tab and score
        against sector benchmarks.

        Returns ``(snapshot, degraded)`` where ``degraded`` names every upstream slice
        that RAISED (a permanent `FMPNotEntitledException` excluded), plus ``benchmarks``
        when the peer lookup failed — `get_valuation_snapshot` refuses to write such a
        build to the 24h tier. The earnings calendar is not one of them: it feeds no value,
        only the row's report-day stamp, noted for the returned snapshot
        (`_note_build_stamp`; CALENDAR_UNKNOWN when the calendar failed, or when a
        just-released quarter is not in FMP's figures yet).

        Switched from `period=annual` to TTM (`ratios-ttm` / `key-metrics-ttm`)
        in 2026-05 — the annual endpoints anchor to the last fiscal year-end,
        which for ORCL (FY ends May) was up to 24 months stale and drove a
        62% gap on P/B vs Webull. TTM rolls the trailing four quarters so
        denominators stay current.
        """

        # Parallel fetch — TTM-first for valuation ratios, annual cash_flow +
        # income kept only as fallback for the P/FCF / EV/EBITDA reconstruction
        # paths (FMP doesn't expose TTM cash flow statements directly). The
        # latest quarterly balance sheet feeds the EV reconstruction rung
        # (EV = mcap + totalDebt − cash) when FMP omits enterpriseValue.
        results = await asyncio.gather(
            self.fmp.get_company_profile(ticker),
            self.fmp.get_ratios_ttm(ticker),
            self.fmp.get_key_metrics_ttm(ticker),
            self.fmp.get_cash_flow_statement(ticker, period="annual", limit=1),
            self.fmp.get_income_statement(ticker, period="annual", limit=1),
            self.fmp.get_balance_sheet(ticker, period="quarter", limit=1),
            # FMP's DCF (entitled). `{}` when there is no model — the Valuation Meter then
            # simply has no DCF row; it must never fall back to "fair value = price".
            # RETIRED while settings.DCF_ENABLED: the Caydex estimate replaces it (below).
            self.fmp.get_dcf(ticker) if not settings.DCF_ENABLED else _no_dcf(),
            # raise_errors=True: the default swallows a failure into [] ("no announcements"),
            # and the row would be stored with no report-day bound.
            self.fmp.get_earning_calendar_full(ticker, raise_errors=True),
            return_exceptions=True,
        )

        def _parse_first(raw) -> Dict:
            if isinstance(raw, list) and raw:
                return raw[0]
            if isinstance(raw, dict):
                return raw
            return {}

        degraded: List[str] = []
        _slot_names = ("profile", "ratios_ttm", "key_metrics_ttm", "cash_flow", "income", "balance_sheet", "dcf")
        for name, raw in zip(_slot_names, results):
            if isinstance(raw, Exception) and not isinstance(raw, FMPNotEntitledException):
                degraded.append(name)

        profile = _parse_first(results[0]) if not isinstance(results[0], Exception) else {}
        fr = _parse_first(results[1]) if not isinstance(results[1], Exception) else {}
        km = _parse_first(results[2]) if not isinstance(results[2], Exception) else {}
        cf = _parse_first(results[3]) if not isinstance(results[3], Exception) else {}
        inc = _parse_first(results[4]) if not isinstance(results[4], Exception) else {}
        bs = _parse_first(results[5]) if not isinstance(results[5], Exception) else {}
        if isinstance(results[6], Exception):
            logger.warning(
                "[valuation-dcf-unavailable] %s: %s: %s — the Valuation Meter renders "
                "without its DCF row", ticker, type(results[6]).__name__, results[6],
            )
            dcf_row: Dict[str, Any] = {}
        else:
            dcf_row = _parse_first(results[6])

        # P/S, P/FCF and EV/EBITDA are built on FMP's cap, which can leave a share class out.
        profile, fr, km, shares_settled = await get_company_shares_service().company_rows(
            ticker, profile=profile, ratios=fr, key_metrics=km, reported=[inc, cf, bs],
        )

        # Get sector for benchmark comparison
        raw_sector = profile.get("sector", "")
        sector = _normalize_sector(raw_sector) if raw_sector else ""
        # Industry-relative: prefer INDUSTRY peers, fall back to sector per cell.
        industry = profile.get("industry", "") if isinstance(profile, dict) else ""

        # Which medians this card may compare at all (`financials_metric_gate`): none for a
        # listed non-lender member of a mixed industry — V's P/E against a median of
        # lenders read "2.72x sector avg 11.7", 1/5. The verdict rests on the curated list
        # alone here (income row None): this card fetches only an ANNUAL income row, and
        # every surface uses one input — the trailing quarters where fetched, else none.
        network = resolve_payment_network(
            ticker, industry, None, source="valuation_snapshot",
        )
        excluded_rows = score_excluded_rows(industry, network=network, ticker=ticker)
        if excluded_rows:
            # These legs feed only the rows shown as N/M: losing one must not cost a bank its
            # Price card, as `_QUARTERLY_ONLY_LEGS` does for the Growth card.
            degraded = [leg for leg in degraded if leg not in _LEGS_FOR_EXCLUDED_ROWS]
        # No "earnings_yield": the card's yield row compares against 1 / the P/E median (v8).
        bench_metrics = comparable_peer_metrics(
            ["pe_ratio", "ps_ratio", "pb_ratio", "pfcf_ratio", "ev_ebitda"],
            industry, network=network,
        )

        # CURRENT benchmark per metric (`get_current_benchmarks`: mature industry TTM →
        # mature sector TTM → newest complete mature annual → none), as the median
        # {metric: value | None} plus the peer level of each cell for `peer_level`.
        cur_bench: Dict[str, Optional[float]] = {}
        cur_levels: Dict[str, Optional[str]] = {}
        if sector and not bench_metrics:
            # Nothing comparable: NO lookup, and NOT degraded (a company state, not an
            # outage — a failed read would keep a peer-free card out of the 24h tier).
            logger.info(
                "Valuation snapshot for %s: no multiple is compared with a peer median "
                "(industry=%r) — no benchmark lookup", ticker, industry,
            )
        elif sector:
            try:
                lookup = get_sector_benchmark_lookup()
                # Sync lookup (supabase-py + time.sleep retry): keep it off the loop.
                cells = await asyncio.to_thread(
                    lookup.get_current_benchmarks,
                    industry,
                    sector,
                    bench_metrics,
                )
                cur_bench, cur_levels = split_peer_cells(cells)
                # A FAILED lookup (swallowed DB error) answers the same all-None shape as
                # "this peer group has no rows" — but it is a transient hole, not an
                # answer: every multiple loses its sector comparison and scores on
                # absolute heuristics. Serve it; never persist it for 24h.
                if lookup_failed(cells):
                    logger.warning(
                        "Valuation snapshot: benchmark lookup FAILED for %s "
                        "(industry=%r, sector=%r) — scoring without peers, build marked "
                        "degraded", ticker, industry, sector,
                    )
                    degraded.append("benchmarks")
            except Exception as e:
                logger.warning(
                    "Valuation snapshot: benchmark lookup raised for %s: %s: %s — scoring "
                    "without peers, build marked degraded", ticker, type(e).__name__, e,
                )
                cur_bench, cur_levels = {}, {}
                degraded.append("benchmarks")

        snapshot = build_price_snapshot(
            fr=fr, km=km, cf=cf, inc=inc, bs=bs, profile=profile,
            bench=cur_bench, bench_levels=cur_levels, ticker=ticker,
            # The two-judged-multiples rule: when the gate withheld the medians for a
            # listed non-lender member, and for every Financial Services company with an
            # industry (2026-10-20): own industry from 10 companies or no peer, so a small
            # FS industry is left with P/E on its own bands — one multiple is no rating.
            # Not on a FAILED lookup: an outage says nothing about whether peers exist, and
            # that build is served degraded (never stored), scored as before.
            excluded_rows=excluded_rows,
            peers_withheld=network is True or (
                fs_industry_only(industry, sector) and "benchmarks" not in degraded
            ),
        )
        # While DCF_ENABLED, FMP's DCF is retired and the Caydex estimate is attached at SERVE
        # time (get_valuation_snapshot), never stored in this row.
        snapshot.dcf = None if settings.DCF_ENABLED else dcf_estimate_from_row(dcf_row)
        next_earnings = next_earnings_stamp(
            results[7], ticker=ticker, service="valuation_snapshot",
        )
        if _awaiting_reported_quarter(results[7], bs):
            logger.warning(
                "[valuation-awaiting-new-quarter] ticker=%s: a report was just released but "
                "the newest balance sheet is still %s — the TTM multiples are pre-earnings; "
                "served from memory, NOT persisted", ticker, bs.get("date"),
            )
            next_earnings = CALENDAR_UNKNOWN
        if not shares_settled:
            # Complete values on FMP's own cap, so not degraded; the row must not outlive them.
            logger.warning("[share-classes] sym=%s step=valuation_snapshot: share count not "
                           "checked yet — served from memory, NOT persisted", ticker)
            next_earnings = CALENDAR_UNKNOWN
        _note_build_stamp(
            f"val_snapshot:{_validate_ticker(ticker)}", snapshot, next_earnings,
        )
        return snapshot, degraded


async def _no_dcf() -> Dict[str, Any]:
    return {}


# Strong references to in-flight shadow computations: a bare create_task can be garbage-collected
# before it finishes.
_shadow_tasks: "set[asyncio.Task]" = set()


def _shadow_record(ticker: str) -> None:
    """DCF_SHADOW: compute (and so record, in the service's cache + history) today's estimate in
    the background without touching the response. The service's date-keyed caches make this at
    most one computation per ticker per day."""
    task = asyncio.get_running_loop().create_task(caydex_estimate_or_none(ticker))
    _shadow_tasks.add(task)
    task.add_done_callback(_shadow_tasks.discard)


async def caydex_estimate_with_status(ticker: str) -> Tuple[Optional[Any], bool]:
    """``(estimate, unavailable)`` — the Caydex Fair Value Estimate, or None with the reason.

    A refusal IS returned as the estimate (the card says why there is no number). Only
    `DcfInputsUnavailableError` — an input (the Treasury average, an FMP leg) could not be
    fetched right now, a transient outage — is ``(None, True)``: the Analysis tab then says
    "temporarily unavailable" instead of drawing no row. The same error marked ``permanent``
    (every failed FMP leg was a permanent refusal: a 402 not-entitled or a non-429 4xx) is
    ``(None, False)``: it is not temporary, so "temporarily unavailable" would be false for good.
    Only a real ``permanent is True`` counts; a missing attribute stays transient. Anything else
    (the service's stricter ticker regex raising ValueError, an unexpected error) is
    ``(None, False)``: no row, as before. All are logged; the Valuation Meter still renders
    either way.
    """
    # Function-scoped: tests patch the SOURCE module's factory (test_dcf_fair_value_wiring).
    from app.services.dcf_fair_value_service import (
        DcfInputsUnavailableError,
        get_dcf_fair_value_service,
    )
    try:
        return await get_dcf_fair_value_service().get_fair_value(ticker), False
    except DcfInputsUnavailableError as e:
        if getattr(e, "permanent", False) is True:
            logger.warning(
                "[caydex-dcf-unavailable] %s: %s: %s — inputs refused permanently; rendering "
                "without the fair value row",
                ticker, type(e).__name__, e,
            )
            return None, False
        logger.warning(
            "[caydex-dcf-unavailable] %s: %s: %s — rendering the fair value row as "
            "temporarily unavailable",
            ticker, type(e).__name__, e,
        )
        return None, True
    except Exception as e:
        logger.warning(
            "[caydex-dcf-unavailable] %s: %s: %s — rendering without the fair value row",
            ticker, type(e).__name__, e,
        )
        return None, False


async def caydex_estimate_or_none(ticker: str):
    """The Caydex Fair Value Estimate, or None when it cannot be served right now
    (`caydex_estimate_with_status` without the reason; the shadow recorder's entry point)."""
    estimate, _unavailable = await caydex_estimate_with_status(ticker)
    return estimate


def dcf_estimate_from_row(row: Any) -> Optional[DcfEstimateResponse]:
    """`DcfEstimateResponse` from FMP's `{symbol, date, dcf, "Stock Price"}` row.

    * finite `dcf` > 0 → `status="ok"` with the value (rounded to cents) and its date;
    * finite `dcf` ≤ 0 → `status="negative_cash_flow"`, NO value — the model has nothing
      to say about a loss-maker (PLUG reads −13.54), and a negative "fair value" printed
      beside a price would be a fabricated verdict;
    * missing / non-finite / non-numeric → ``None`` (no row at all).
    The GAP against price is deliberately not computed here: the snapshot is cached for
    24h while the header price is live, so iOS derives it at render time.
    """
    if not isinstance(row, dict):
        return None
    raw = row.get("dcf")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    as_of = str(row.get("date") or "")[:10] or None
    if value <= 0:
        return DcfEstimateResponse(status="negative_cash_flow", value=None, as_of=as_of)
    return DcfEstimateResponse(status="ok", value=round(value, 2), as_of=as_of)



_NOT_MEANINGFUL = "N/M"
_LEGS_FOR_EXCLUDED_ROWS = frozenset({"cash_flow", "income", "balance_sheet"})

#: The Price card of a company whose peer medians were withheld (`peers_withheld`) is rated
#: only when at least this many multiples were actually judged (NET-4, 2026-10-09). With
#: the medians withheld only P/E can be judged, so a listed non-lender member's card is
#: always unrated; a Financial Services company's (2026-10-20) is rated whenever its own
#: industry supplies at least one usable median beside a positive P/E.
_MIN_JUDGED_FOR_RATING = 2


# `build_price_snapshot._metric`'s "use the bench cell" default — None is a real override there
# (the yield row with no usable P/E median prints no peer median).
_FROM_BENCH = object()
# How far FMP's own earnings yield may sit from the card's 1/P/E before the build logs it
# (`[earnings-yield-source-gap]`, INFO): the gap is explained — net income ÷ current market cap
# vs per-share earnings — but worth seeing in the logs.
_EY_SOURCE_GAP_LOG = 0.05


def build_price_snapshot(
    *,
    fr: Dict[str, Any],
    km: Dict[str, Any],
    cf: Dict[str, Any],
    inc: Dict[str, Any],
    bs: Dict[str, Any],
    profile: Dict[str, Any],
    bench: Dict[str, Optional[float]],
    bench_levels: Optional[Dict[str, Optional[str]]] = None,
    ticker: str = "?",
    peers_withheld: bool = False,
    excluded_rows: frozenset = frozenset(),
) -> SnapshotItemResponse:
    """Ratios + benchmark medians -> the "Price" snapshot card.

    Extracted from `_compute` so the DEGRADED fallback in
    `stock_overview_service._build_valuation_snapshot` renders the same card
    through the same code. It used to have its own copy: annual ratios instead
    of TTM, a hardcoded sector-average table instead of `sector_benchmarks`, a
    `pe > 0` guard that printed "—" for a loss-maker (re-introducing the exact
    bug the "Neg." fix removed), and four metrics where this emits six. Three of
    those are silently WRONG numbers rather than missing ones, on a card the
    user cannot tell apart from the real thing.

    `bench` is `{metric_key: median | None}` from `sector_benchmark_lookup`; an
    empty dict is fine and degrades each label to a bare name — which is the
    honest rendering, and the reason the hardcoded averages could be deleted.

    `bench_levels` is `{metric_key: "industry" | "sector" | None}` — the peer level of
    each median (`split_peer_cells`), copied to the metric's `peer_level` whenever its
    label prints that median. Optional: a caller holding only the medians (the overview's
    degraded fallback) gets `peer_level` None and the client keeps its generic wording.

    Takes the parsed FMP payloads rather than fetching, so it is pure and the
    caller owns the I/O and the caching policy. `ticker` is diagnostics only —
    it names the symbol in the EV/EBITDA reconstruction log lines, which are the
    only way to see WHY a ticker fell to "—" without re-instrumenting.

    `peers_withheld` (owner decision 2026-10-09, NET-4; widened 2026-10-20): True when
    `financials_metric_gate` withheld every median for a listed non-lender member of a
    mixed industry, and for every Financial Services company with an industry (its peers
    are its own industry from 10 companies, or none — never the sector, so a small FS
    industry can leave P/E alone on its bands). The card is then RATED only when at least
    `_MIN_JUDGED_FOR_RATING` multiples were actually judged — a positive P/E (its absolute
    bands), or a positive P/B, P/S, P/FCF or EV/EBITDA beside a usable median; otherwise
    rating 0 and no `weighted_score` (iOS: unavailable; the report's valuation vital falls
    back to the DCF upside), each row keeping its own score, logged as
    ``[valuation-unrated]``. Without it, P/E on bands plus four neutral 3 votes made a
    "fair" rating out of nothing (the precedent the Health card and the Overview Price
    fallback already set). Every other caller: unchanged.

    IN PRACTICE TODAY a withheld card is ALWAYS unrated: with the medians withheld,
    `_compute_with_status` makes no lookup and passes ``bench={}``, so no multiple but P/E
    has a usable median and at most ONE multiple can be judged (V, MA, PYPL, WU, GPN,
    TREE, PMTS: rating 0). The two-judged branch is reachable only if a member is ever
    given a real peer median (e.g. a payments peer group) — revisit this rule then; the
    tests that rate a withheld card with medians cover that future path, not production.

    Stamps `computed_at` with the build instant.
    """
    # Extract valuation metrics. /ratios-ttm uses a `TTM` suffix on field
    # names; /key-metrics-ttm uses a different convention. Cover both
    # plus the legacy names so a quiet FMP rename doesn't NULL out the
    # whole card (`_first_valid`: the first that is present).

    # ── Why there are TWO P/E values on the ticker detail screen ────────────
    #
    # This card's "P/E (1.63x sector avg 22)" and Key Statistics' "P/E (TTM)"
    # render in the SAME scroll view (TickerDetailOverviewContent.swift:19 and
    # :30) and can disagree. That is the design, not a bug.
    #
    # Both use the same TTM EPS basis. Only the PRICE TIMESTAMP differs:
    #   • Key Statistics (stock_overview_service._build_key_statistics) is
    #     live quote price ÷ our own 4-quarter epsDiluted sum, in-memory for
    #     120s and never persisted.
    #   • This row is FMP's own `priceToEarningsRatioTTM`, priced at FMP's
    #     timestamp, then held up to 24h in `snapshot_cache`.
    # Measured drift: KO identical, AAPL $1.07 of price, UBER 1.8% (the worst
    # observed).
    #
    # ⚠️ DO NOT UNIFY THEM. If you are here because they disagree:
    #   • Recomputing THIS row from a live quote bakes a live price into a
    #     24-hour Supabase row — the exact bug class the ETF/index/commodity
    #     cache decomposition removed ("Only sections that CANNOT contain a
    #     live price are persisted" — etf_service.py, index_service.py,
    #     commodity_service.py, and the etf_snapshot_cache table COMMENT).
    #   • Making Key Statistics read THIS cached ratio stales a number that is
    #     internally consistent on screen: 35.90 × 8.73 = $313.40, the price
    #     shown directly above it.
    # They also answer different questions — "what is it trading at right now"
    # versus "how does that compare to its industry", the latter against a
    # median on a much slower clock. Mixing a 120-second numerator into a
    # daily-median comparison is false precision.
    #
    # The invariant this row MUST keep is narrower than "no price-derived
    # multiple" — every multiple here is price-derived at some timestamp, and
    # `mcap` (price × shares) legitimately feeds the P/FCF and EV/EBITDA
    # fallbacks below (not the earnings yield since payload v8: 1 / P/E). The rule is:
    #
    #     never read the LIVE-QUOTE endpoint, and never persist an ABSOLUTE
    #     price. Profile / key-metrics market cap is a slow, daily-cadence
    #     upstream field on the same clock as FMP's own TTM ratios — inside the
    #     24-hour staleness budget by construction. A live quote is not.
    #
    # Pinned by test_negative_earnings_display.py, section 9.
    pe = _first_valid(
        _safe_float(fr, "priceToEarningsRatioTTM"),
        _safe_float(fr, "priceToEarningsRatio"),
        _safe_float(km, "peRatioTTM"),
        _safe_float(km, "peRatio"),
    )
    ps = _first_valid(
        _safe_float(fr, "priceToSalesRatioTTM"),
        _safe_float(fr, "priceToSalesRatio"),
        _safe_float(km, "priceToSalesRatioTTM"),
        _safe_float(km, "priceToSalesRatio"),
    )
    pb = _first_valid(
        _safe_float(fr, "priceToBookRatioTTM"),
        _safe_float(fr, "priceToBookRatio"),
        _safe_float(km, "pbRatioTTM"),
        _safe_float(km, "pbRatio"),
    )
    # ⚠️ `priceToFreeCashFlowRatioTTM` (singular "Flow") FIRST — it is the key `/stable`
    # ratios-ttm sends. This read the plural `priceToFreeCashFlowsRatioTTM` first, which
    # /stable never populates, so EVERY ticker fell to the market-cap ÷ LAST FISCAL YEAR
    # FCF reconstruction below: verified on prod 2026-10-07, KO showed 69.93 against FMP's
    # TTM 25.83 and MSFT 57.37 against 58.72. The plural names stay behind it in case an
    # upstream rename goes back.
    pfcf = _first_valid(
        _safe_float(fr, "priceToFreeCashFlowRatioTTM"),
        _safe_float(fr, "priceToFreeCashFlowRatio"),
        _safe_float(fr, "priceToFreeCashFlowsRatioTTM"),
        _safe_float(fr, "priceToFreeCashFlowsRatio"),
        _safe_float(km, "pfcfRatioTTM"),
        _safe_float(km, "pfcfRatio"),
    )
    # ⚠️ `enterpriseValueMultipleTTM` FIRST — it is the only one of these `/stable`
    # actually populates. Measured across AAPL, MSFT, KO, NVDA, JPM, XOM, MRNA, PLUG,
    # RIVN and UBER: `enterpriseValueOverEBITDATTM` is None for EVERY one, so the
    # primary lookup always failed and the reconstruction ladder below ran instead —
    # dividing a CURRENT enterprise value by the LAST FISCAL YEAR's EBITDA, because
    # `inc` is fetched `period="annual", limit=1`.
    #
    # For AAPL that read 4648.51B / 144.43B = 32.19 against a true TTM 4648.51B /
    # 168.49B = 27.59: we overstated it by ~17%, and EV/EBITDA was the only annual
    # metric on a card whose P/E, P/B, P/S and P/FCF are all TTM. Verified that
    # `enterpriseValueMultipleTTM` equals EV(TTM)/EBITDA(TTM) exactly.
    #
    # The older names stay behind it so an upstream rename back still works.
    ev_ebitda = _first_valid(
        _safe_float(fr, "enterpriseValueMultipleTTM"),
        _safe_float(fr, "enterpriseValueMultiple"),
        _safe_float(km, "enterpriseValueMultipleTTM"),
        _safe_float(km, "enterpriseValueMultiple"),
        _safe_float(fr, "enterpriseValueOverEBITDATTM"),
        _safe_float(fr, "enterpriseValueOverEBITDA"),
        _safe_float(km, "enterpriseValueOverEBITDATTM"),
        _safe_float(km, "enterpriseValueOverEBITDA"),
    )

    # Market-cap fallback chain — FMP sometimes omits it from key_metrics
    # for less-covered tickers. Profile.mktCap and key_metrics.marketCap
    # are typically identical; profile is the more reliable surface.
    #
    # `mktCap` is safe despite `/stable` having renamed the raw field to `marketCap`:
    # `fmp._normalize_profile` aliases it back on BOTH profile paths (single and
    # batch), precisely so this class of rename cannot silently zero out
    # market-cap-driven logic. Do not "fix" this to read `marketCap` — it is already
    # handled one layer down, and duplicating it here just implies the shim is absent.
    #
    # Both rungs divide it by (or add it to) statement figures, so when both currencies are
    # known it must be in the statements' (2026-12-20): the profile's is US dollars for an
    # ADR, and the key-metrics one can be neither (INFY: statements USD, key metrics INR).
    _statements = [cf, inc, bs]
    mcap = None
    if trading_currency(profile) and statement_currencies(_statements):
        mcap = statement_currency_market_cap(profile, _statements, km, ticker=ticker)
    if mcap is None and not currencies_differ(profile, _statements):
        mcap = _safe_float(km, "marketCap") or _safe_float(profile, "mktCap")

    # Fallbacks when no P/FCF key is populated, TTM before fiscal year:
    #   1. 1 / freeCashFlowYieldTTM — the same TTM FCF over market cap, inverted. A
    #      negative yield leaves pfcf None and `_fmt_pfcf` prints "Neg." from its sign.
    #   2. marketCap / the LAST FISCAL YEAR's freeCashFlow — only when no TTM yield is
    #      known at all. A trailing-year sign must never be overruled by an older year's
    #      (a negative FY FCF beside a positive TTM one printed "Neg."; the reverse
    #      printed a multiple for a company burning cash today). When FCF is negative the
    #      ratio is meaningless (negative multiples don't compare), so pfcf stays None.
    # A ratio of exactly 0 is FMP's "absent" on these fields (`_fmt_pfcf` already reads it
    # so), so it takes the fallbacks too instead of scoring a neutral 3 beside a "—".
    #
    # Which BASIS each of P/FCF and EV/EBITDA was shown on (owner decision 2026-11-13,
    # "Fallback TTM labels"): every field of /ratios-ttm and /key-metrics-ttm (and 1 / the TTM
    # FCF yield) is trailing-twelve-month; the rungs below that divide by the LAST FISCAL
    # YEAR's statement (`cf` / `inc` are fetched `period="annual", limit=1`) are not. A row
    # shown on that fiscal-year basis carries no `numeric_value` / `peer_median`
    # (`_metric(ttm=False)`), so the report drill-down never builds its "Current (TTM)" line
    # from it, and names the statement's fiscal year (`period_label`, e.g. "FY2025") so the
    # drill-down header and caption say which year it divides by instead of "TTM". The
    # value, the label, the score and the rating are unchanged.
    pfcf_fiscal_year = False
    ev_ebitda_fiscal_year = False
    if pfcf == 0:
        pfcf = None
    if pfcf is None:
        fcf_yield_ttm = _ttm_fcf_yield(km)
        if fcf_yield_ttm is not None:
            if fcf_yield_ttm > 0:
                pfcf = round(1.0 / fcf_yield_ttm, 2)
        else:
            fcf = _safe_float(cf, "freeCashFlow")
            if mcap and mcap > 0 and fcf and fcf > 0:
                pfcf = round(mcap / fcf, 2)
                pfcf_fiscal_year = True
                logger.info(
                    "P/FCF for %s reconstructed from the last fiscal year's FCF "
                    "(no TTM ratio or yield): %.2f", ticker, pfcf,
                )
            elif fcf is not None and fcf < 0:
                # No multiple, but `_fmt_pfcf` prints "Neg." from THIS fiscal-year sign (no
                # TTM yield to decide it): the row's figure is still a fiscal-year one, and a
                # "Current (TTM) Negative" line would call it trailing.
                pfcf_fiscal_year = True

    # Fallback chain for EV/EBITDA when both /ratios-ttm and /key-metrics-ttm
    # return null:
    #   1. Reconstruct EV/EBITDA from key_metrics.enterpriseValue ÷ inc.ebitda
    #   2. EBITDA fallback: operatingIncome + D&A from cf or inc
    #   3. EBITDA last resort: netIncome + interestExpense + incomeTaxExpense + D&A
    #   4. EV fallback: mcap + totalDebt − cash from latest quarterly balance sheet
    # Logs which rung succeeded so the next time a ticker drops to "—" we can
    # see why without rerunning instrumentation.
    if ev_ebitda is None:
        ev = _safe_float(km, "enterpriseValue")
        ev_source = "key_metrics.enterpriseValue"

        ebitda = _safe_float(inc, "ebitda")
        ebitda_source = "inc.ebitda"

        # `!= 0`, not `> 0`: a negative EBITDA is a real (if undefined-as-a-multiple)
        # denominator, and `_fmt_ratio` now renders the resulting negative as "Neg.".
        # Gating it out here is what left loss-makers on "—" even when the numbers
        # were all present. Zero stays excluded — it would divide by zero.
        if ebitda is None or ebitda == 0:
            op_income = _safe_float(inc, "operatingIncome")
            d_and_a = (
                _safe_float(cf, "depreciationAndAmortization")
                or _safe_float(inc, "depreciationAndAmortization")
            )
            if op_income is not None and d_and_a is not None:
                ebitda = op_income + d_and_a
                ebitda_source = "operatingIncome + D&A"

        if ebitda is None or ebitda == 0:
            # Last resort: EBITDA ≈ NI + interest + tax + D&A
            ni = _safe_float(inc, "netIncome")
            interest = _safe_float(inc, "interestExpense")
            tax = _safe_float(inc, "incomeTaxExpense")
            d_and_a = (
                _safe_float(cf, "depreciationAndAmortization")
                or _safe_float(inc, "depreciationAndAmortization")
            )
            if ni is not None and d_and_a is not None:
                ebitda = ni + (interest or 0) + (tax or 0) + d_and_a
                ebitda_source = "NI + interest + tax + D&A"

        if (ev is None or ev <= 0) and mcap and mcap > 0:
            # Reconstruct EV from balance sheet: mcap + totalDebt − cash.
            total_debt = _safe_float(bs, "totalDebt")
            cash = (
                _safe_float(bs, "cashAndShortTermInvestments")
                or _safe_float(bs, "cashAndCashEquivalents")
            )
            if total_debt is not None:
                ev = mcap + total_debt - (cash or 0)
                ev_source = "mcap + totalDebt − cash"

        # `ebitda != 0`, not `> 0` — the final gate, and the one that actually kept
        # loss-makers on "—" even when every input above resolved. A negative ratio
        # now flows out and `_fmt_ratio` renders it "Neg.". `ev > 0` is left alone: a
        # negative enterprise value (net cash above market cap) is a different and far
        # rarer condition, and not what this change is about.
        if ev and ev > 0 and ebitda:
            ev_ebitda = round(ev / ebitda, 2)
            # Every EBITDA rung above reads the LAST FISCAL YEAR's statement (`inc` / `cf`
            # are annual, limit 1), whatever the EV rung: a fiscal-year basis.
            ev_ebitda_fiscal_year = True
            logger.info(
                "EV/EBITDA reconstructed for %s via ev=%s, ebitda=%s, ratio=%.2f",
                ticker, ev_source, ebitda_source, ev_ebitda,
            )
        else:
            logger.warning(
                "EV/EBITDA unavailable for %s — ev=%s (source=%s), ebitda=%s (source=%s)",
                ticker, ev, ev_source, ebitda, ebitda_source,
            )

    # Earnings Yield = 1 / THIS card's displayed P/E (owner decision 2026-10-09, payload v8).
    #
    # It used to relay FMP's own yield first (the ratios-ttm keys never arrive on /stable, so
    # key-metrics `earningsYieldTTM`), which is total TTM net income ÷ CURRENT market cap — not
    # the per-share earnings the P/E above divides by. Where preferred dividends or a moving
    # share count split the two, the card printed a P/E and a yield that do not invert (read-only
    # probe 2026-10-09: C P/E 13.75 beside 8.09%, 1/13.75 = 7.27%; BA 1.62% vs 1.40%; CRM; GS),
    # and Ask Cay AI — which derives every yield from the P/E beside it
    # (`app.utils.earnings_yield`) — said 7.27% next to a screen saying 8.09%.
    #
    # Derived from the DISPLAYED (2-decimal) P/E with the same function chat uses, so for every
    # positive P/E the card's text and chat's are byte-identical. No P/E, a zero or a negative
    # one → "N/A": never a yield from another source beside "—" or "Neg." (the net income ÷
    # market cap fallback put a positive fiscal-year yield next to a loss-maker's "Neg."); chat
    # words a loss-maker's as "negative (TTM loss)" — the same meaning. FMP's own yield is read
    # only to log how far it sits from 1/P/E. Unscored either way (see the row below).
    pe_shown = _fmt_ratio(pe)
    pe_display = parse_multiple(pe_shown)
    ey: Optional[float] = (1.0 / pe_display) if pe_display is not None else None
    ey_display = earnings_yield_text(pe_shown) if ey is not None else "N/A"
    upstream_ey = _first_valid(
        _safe_float(fr, "earningsYieldTTM"),
        _safe_float(fr, "earningsYield"),
        _safe_float(km, "earningsYieldTTM"),
        _safe_float(km, "earningsYield"),
    )
    if ey is not None and upstream_ey is not None and upstream_ey > 0 \
            and abs(upstream_ey - ey) / ey > _EY_SOURCE_GAP_LOG:
        logger.info(
            "[earnings-yield-source-gap] %s: FMP's yield %.4f vs 1/P/E %.4f (P/E %s) — the card "
            "shows 1/P/E", ticker, upstream_ey, ey, pe_shown,
        )

    levels = bench_levels or {}

    def _median(key: str) -> Optional[float]:
        # The overview's fallback hands in its own flat dict: coerce like `_safe_float`.
        return _safe_float(bench, key) if isinstance(bench, dict) else None

    sector_pe = _median("pe_ratio")
    sector_ps = _median("ps_ratio")
    sector_pb = _median("pb_ratio")
    sector_pfcf = _median("pfcf_ratio")
    sector_ev = _median("ev_ebitda")
    # The yield row's peer median is the P/E median inverted (owner decision 2026-10-09): the
    # same cell, peer level and companies as the P/E row, so the two rows mirror each other
    # exactly. The stored earnings-yield median is FMP's net income ÷ market cap, a few percent
    # off the median 1/P/E where preferred dividends are common (banks).
    usable_pe_median = _usable_median(sector_pe)
    ey_median = (1.0 / usable_pe_median) if usable_pe_median is not None else None
    ey_vs_median = ey if ey_display[:1].isdigit() else None
    if ey_vs_median is not None and ey_median and round(ey_vs_median / ey_median, 2) <= 0:
        ey_vs_median = None

    # Score each metric against sector median (lower = better). P/E keeps its absolute
    # bands as the no-peer fallback (they are P/E bands); the other four are scored
    # against a peer median or not at all (`_peer_relative_score` → None), and an
    # unscored multiple votes the neutral 3 in the composite, as a missing one does.
    score_pe = _valuation_score(pe, _usable_median(sector_pe))
    score_ps = _peer_relative_score(ps, sector_ps)
    score_pb = _peer_relative_score(pb, sector_pb)
    score_pfcf = _peer_relative_score(pfcf, sector_pfcf)
    score_ev = _peer_relative_score(ev_ebitda, sector_ev)

    def _vote(score: Optional[int]) -> int:
        return 3 if score is None else score

    # Weighted average: P/E 25%, P/B 15%, P/S 15%, P/FCF 20%, EV/EBITDA 25%
    weighted = (
        score_pe * 0.25
        + _vote(score_pb) * 0.15
        + _vote(score_ps) * 0.15
        + _vote(score_pfcf) * 0.20
        + _vote(score_ev) * 0.25
    )
    # A half rounds UP (`star_rating`), never Python's half-to-even.
    rating = star_rating(weighted)
    weighted_score: Optional[float] = round(weighted, 3)

    if excluded_rows:
        # `score_excluded_rows`: only a multiple that means something for this business votes.
        # No neutral 3 for what is left out, or for a negative P/E or a P/B with no median:
        # the rows left are renormalized, and fewer than two is no rating.
        parts = [
            (score, weight)
            for key, value, score, weight in (
                ("pe", pe, score_pe, 0.25),
                ("pb", pb, score_pb, 0.15),
                ("ps", ps, score_ps, 0.15),
                ("pfcf", pfcf, score_pfcf, 0.20),
                ("ev_ebitda", ev_ebitda, score_ev, 0.25),
            )
            if key not in excluded_rows and value is not None and value > 0 and score is not None
        ]
        if len(parts) >= _MIN_JUDGED_FOR_RATING:
            weighted = sum(score * weight for score, weight in parts) / sum(w for _, w in parts)
            rating = star_rating(weighted)
            weighted_score = round(weighted, 3)
        else:
            logger.info(
                "[valuation-unrated] ticker=%s judged=%d of the rows that apply to this "
                "industry (`score_excluded_rows`): fewer than %d — rating 0, no weighted_score",
                ticker, len(parts), _MIN_JUDGED_FOR_RATING,
            )
            rating = 0
            weighted_score = None
    elif peers_withheld:
        # How many multiples were actually JUDGED (never a neutral vote): P/E on its own
        # bands when positive; the other four only beside a usable median.
        judged = sum((
            pe is not None and pe > 0,
            *(
                value is not None and value > 0 and _usable_median(median) is not None
                for value, median in (
                    (pb, sector_pb), (ps, sector_ps), (pfcf, sector_pfcf), (ev_ebitda, sector_ev),
                )
            ),
        ))
        if judged < _MIN_JUDGED_FOR_RATING:
            logger.info(
                "[valuation-unrated] ticker=%s judged=%d: the peer medians were withheld "
                "(a listed non-lender member — so only P/E, on its own bands, can be "
                "judged) or absent (a Financial Services industry too small for its own "
                "median) and fewer than %d multiples were judged — rating 0, no "
                "weighted_score; each row keeps its own score",
                ticker, judged, _MIN_JUDGED_FOR_RATING,
            )
            rating = 0
            weighted_score = None

    def _statement_year(*records) -> Optional[str]:
        """"FY2025" for the first annual statement row that names its fiscal year."""
        for record in records:
            if isinstance(record, dict) and record:
                fy = annual_fiscal_year(record)
                if fy:
                    return f"FY{fy}"
        return None

    def _metric(label, key, bench_key, value, display, score, pct=False, median=_FROM_BENCH,
                shown=_FROM_BENCH, ttm=True, basis_period=None):
        # `median` overrides the bench cell (the yield row passes 1 / the P/E median, None
        # included); `bench_key` still names the cell whose peer level the label prints.
        # `ttm=False`: the row was shown on a LAST-FISCAL-YEAR basis (a P/FCF or EV/EBITDA
        # reconstruction): no `numeric_value` and no `peer_median`, so no "Current (TTM)"
        # drill-down line is built from a fiscal-year figure. The name, value, level and
        # score stay exactly as the card prints and scores them.
        median = _median(bench_key) if median is _FROM_BENCH else median
        ctx = (_sector_ctx_pct if pct else _sector_ctx)(value, median)
        # `peer_level` is the level of the median the label PRINTS — None when it prints none.
        level = levels.get(bench_key) if ctx else None
        # The same comparison as NUMBERS, in display units (a percent row ×100): exactly the
        # median `ctx` printed and the value its "N.NNx" divides, so the report drill-down's
        # "Current" line reproduces the label's ratio and the row's score to the digit. No
        # ctx → no median; a missing, non-finite or non-positive value ("—", "Neg.", "N/A",
        # a yield too small to print) → no value, while the printed median stays. `shown`
        # overrides the value when the label withholds its ratio but the row still prints a
        # number (the yield row: a yield whose ratio rounds to 0.00 prints "0.02%").
        scale = 100.0 if pct else 1.0
        if shown is not _FROM_BENCH:
            value = shown
        peer_median = None
        if ctx:
            usable = median if pct else _usable_median(median)
            peer_median = usable * scale if usable is not None else None
        numeric_value = (
            value * scale
            if value is not None and math.isfinite(value) and value > 0 else None
        )
        if not ttm:
            numeric_value = peer_median = None
        return SnapshotMetricResponse(
            name=_metric_name(label, ctx), value=display, metric_key=key, score=score,
            period_label=basis_period if not ttm else None,
            peer_level=level if level in ("industry", "sector") else None,
            numeric_value=numeric_value, peer_median=peer_median,
        )

    def _not_scored(label, key):
        """A row that means nothing for this business: a bare name, no peer line, no score."""
        return SnapshotMetricResponse(name=label, value=_NOT_MEANINGFUL, metric_key=key, score=None)

    # One line per build naming the rows shown on a fiscal-year basis (an "N/M" row shows
    # nothing, so it is not named): why the report drill-down has no "Current (TTM)" line there.
    fiscal_year_rows = [
        key for key, fiscal_year in (("pfcf", pfcf_fiscal_year), ("ev_ebitda", ev_ebitda_fiscal_year))
        if fiscal_year and key not in excluded_rows
    ]
    if fiscal_year_rows:
        logger.info(
            "[valuation-fiscal-year-basis] ticker=%s rows=%s: shown from the LAST FISCAL YEAR's "
            "statement (no TTM figure) — no numeric_value / peer_median, so the report "
            "drill-down draws no \"Current (TTM)\" line for them",
            ticker, ",".join(fiscal_year_rows),
        )

    metrics = [
        _metric("P/E", "pe", "pe_ratio", pe, _fmt_ratio(pe),
                score_pe if pe is not None else None),
        _metric("P/B", "pb", "pb_ratio", pb, _fmt_ratio(pb),
                score_pb if pb is not None else None),
        _not_scored("P/S", "ps") if "ps" in excluded_rows else
        _metric("P/S", "ps", "ps_ratio", ps, _fmt_ratio(ps),
                score_ps if ps is not None else None),
        _not_scored("P/FCF", "pfcf") if "pfcf" in excluded_rows else
        _metric("P/FCF", "pfcf", "pfcf_ratio", pfcf, _fmt_pfcf(pfcf, km, cf),
                score_pfcf if pfcf is not None else None, ttm=not pfcf_fiscal_year,
                basis_period=_statement_year(cf)),
        _not_scored("EV/EBITDA", "ev_ebitda") if "ev_ebitda" in excluded_rows else
        _metric("EV/EBITDA", "ev_ebitda", "ev_ebitda", ev_ebitda, _fmt_ratio(ev_ebitda),
                score_ev if ev_ebitda is not None else None, ttm=not ev_ebitda_fiscal_year,
                basis_period=_statement_year(inc, cf)),
        # Earnings Yield: informational — not part of the composite
        # star-rating (which weights P/E, P/B, P/S, P/FCF, EV/EBITDA only)
        # to keep historical ratings comparable. score=None → not a verdict driver.
        # 1 / the P/E row's value against 1 / the P/E row's median, at the P/E cell's peer
        # level. A yield too small to print ("below 0.01%"), or one whose multiple would print
        # "0.00x" (a P/E in the thousands), carries no "N.NNx" — only the median.
        _metric("Earnings Yield", "earnings_yield", "pe_ratio", ey_vs_median, ey_display, None,
                pct=True, median=ey_median,
                shown=ey if ey is not None and ey_display[:1].isdigit() else None),
    ]

    return SnapshotItemResponse(
        category="Price",
        rating=rating,
        metrics=metrics,
        full_report_available=True,
        weighted_score=weighted_score,
        computed_at=snapshot_build_time(),
    )


# ── How many multiples a cached Price card actually JUDGED (portfolio radar, 2026-12-11) ──
#
# `build_price_snapshot` lets a multiple it could not judge — absent, zero or negative, or a
# P/B / P/S / P/FCF / EV/EBITDA with no usable peer median — vote the neutral 3 in the
# composite, so a loss-maker with thin peers reads "Moderate" from almost nothing. The CARD
# keeps that rule (owner decisions above); the portfolio Snapshots radar does not average such
# a rating in: a missing number is not a rating (as `portfolio_insights_service._growth_rated`).
#
# Read back from the CACHED object, Supabase rows included, with NO payload-version bump (a
# bump rebuilds every stored Price row — FMP cost): a weighed multiple was judged exactly when
# its row carries a score AND prints a number. `_fmt_ratio` / `_fmt_pfcf` print a number only
# for a POSITIVE multiple ("—" absent or zero, "Neg." negative; "N/M" for a row
# `score_excluded_rows` leaves out, which has no score either), and a positive multiple is
# scored exactly when it was judged (P/E on its bands or its median; the other four only
# beside a usable median, else `score` None). Pinned against cards built by
# `build_price_snapshot` itself (tests/test_snapshot_peeks_price_ownership.py), so a change
# to either rule fails there rather than silently unrating every card.

#: The five multiples the composite weighs (Earnings Yield is informational, never scored).
PRICE_WEIGHED_KEYS: Tuple[str, ...] = ("pe", "pb", "ps", "pfcf", "ev_ebitda")
#: Fewer judged multiples than this and the radar reads the card as unrated — the card's own
#: floor for a withheld / excluded-row card (`_MIN_JUDGED_FOR_RATING`).
MIN_JUDGED_FOR_PORTFOLIO_RATING = _MIN_JUDGED_FOR_RATING


def _prints_a_multiple(display: Any) -> bool:
    """True when a row's displayed value is a number — which `_fmt_ratio` / `_fmt_pfcf`
    print only for a positive multiple (a tiny positive one prints "0.00")."""
    if not isinstance(display, str):
        return False
    try:
        value = float(display.strip())
    except ValueError:
        return False
    return math.isfinite(value) and value >= 0


def judged_multiple_count(snap: Any) -> int:
    """How many of the five weighed multiples ``snap`` (a Price card, fresh or cached)
    actually judged: a row with a 1-5 `score` that prints a number. Pure; 0 for anything
    that is not a card."""
    metrics = getattr(snap, "metrics", None)
    if not isinstance(metrics, (list, tuple)):
        return 0
    judged: set = set()
    for metric in metrics:
        key = getattr(metric, "metric_key", None)
        if key not in PRICE_WEIGHED_KEYS or key in judged:
            continue
        score = getattr(metric, "score", None)
        if isinstance(score, bool) or not isinstance(score, int) or not 1 <= score <= 5:
            continue
        if _prints_a_multiple(getattr(metric, "value", None)):
            judged.add(key)
    return len(judged)

# ── Plan gate: the Caydex Fair Value Estimate is Pro/Max (2026-10-25) ─────────────
#
# Owner decision (2026-10-25): "for Analysis tab, lock caydex fair value estimate for free
# accounts, it should show for Pro and Max only" — enforced server-side ("Server-side
# (Recommended)"), like the Congress segment of the Holders tab
# (`holders_service.redact_congress`). Applied at the `/stocks/{ticker}/overview` ROUTE
# only: reports and Cay AI chat read the estimate through other paths and stay ungated
# (owner, 2026-10-25: "Leave reports as is (Recommended)" — a free account can still open a
# shared cached report for free and read the estimate there; known and accepted), and the
# estimate itself is still computed once per (ticker, date, model) for everyone (DCF HARD
# RULE 1) — the gate decides only who is SHOWN it.
#
# What is locked (owner, 2026-10-25: "Lock only real estimates (Recommended)"): ONLY an
# actual estimate (`caydex_estimate.status == "ok"`), so upgrading always reveals a number. A
# free account sees a REFUSAL ("Not modelled" + its reason), the "temporarily unavailable"
# state and a card with no estimate exactly as a paying one does — none of them holds a
# number, and a lock there would sell an upgrade that shows nothing.

_PRICE_CATEGORY = "Price"


def _holds_real_estimate(snap: SnapshotItemResponse) -> bool:
    """True when ``snap`` carries an actual Caydex estimate — status "ok", the only state
    with a fair value and a range (a refusal carries a code and a reason, never a number:
    `dcf_fair_value_service._refuse`). Anything else is the free account's to see."""
    est = snap.caydex_estimate
    return est is not None and est.status == "ok"


def redact_caydex_estimate(
    resp: StockOverviewResponse, tier_required: str,
) -> StockOverviewResponse:
    """A COPY of ``resp`` with every REAL Caydex estimate withheld and the lock pair raised
    on the Price card that held it.

    Never mutates: `stock_overview_service.get_overview` serves ONE instance per
    (ticker, range, interval, session) from its 120 s in-memory tier to every caller, and its
    Price snapshot is the valuation service's own serve-time copy — an in-place edit would
    hide the estimate from the next paying caller. Only the snapshot list and the snapshots
    it changes are copied; everything else is shared by reference, as `model_copy` does.

    Only a card holding an estimate with status "ok" changes (owner, 2026-10-25: "Lock only
    real estimates (Recommended)"): a refused estimate, a None estimate and the
    `caydex_estimate_unavailable` outage flag pass through as the very same snapshot object.
    The Price card gets the lock pair; any OTHER card that carried a real estimate (none does
    today) loses it too — fail closed — without a lock card of its own.
    """
    snapshots = []
    for snap in resp.snapshots:
        if not _holds_real_estimate(snap):
            snapshots.append(snap)
            continue
        update: Dict[str, Any] = {
            "caydex_estimate": None,
            "caydex_estimate_unavailable": None,
        }
        if snap.category == _PRICE_CATEGORY:
            update["caydex_estimate_locked"] = True
            update["caydex_estimate_tier_required"] = tier_required
        snapshots.append(snap.model_copy(update=update))
    return resp.model_copy(update={"snapshots": snapshots})


def gate_caydex_estimate(resp: Any, tier: Optional[str]) -> Any:
    """The overview as ONE caller on ONE plan may see it — the route's single gate.

    Returns ``resp`` itself (the same object) when the caller's plan includes the estimate,
    when settings.DCF_ENABLED is off (the kill switch: no Caydex estimate exists then, and
    FMP's `dcf` row is not part of this gate), when ``resp`` is not an overview model (an
    error ``JSONResponse`` passes through untouched), and when no card holds a REAL estimate
    (status "ok"): a refusal, the outage flag and an estimate-less Price card reach a free
    account unchanged (owner, 2026-10-25: "Lock only real estimates (Recommended)" — the
    lock appears only where upgrading reveals a number).
    """
    if not settings.DCF_ENABLED:
        return resp
    if not isinstance(resp, StockOverviewResponse):
        return resp
    if caydex_fair_value_unlocked(tier):
        return resp
    if not any(_holds_real_estimate(s) for s in resp.snapshots):
        logger.info(
            "Caydex estimate gate: no ok estimate on the %s overview — nothing to lock",
            resp.symbol,
        )
        return resp
    return redact_caydex_estimate(
        resp, required_tier_for_caydex_fair_value(tier) or TIER_PRO,
    )


# ── Singleton ─────────────────────────────────────────────────────

_service: Optional[ValuationSnapshotService] = None


def get_valuation_snapshot_service() -> ValuationSnapshotService:
    global _service
    if _service is None:
        _service = ValuationSnapshotService()
    return _service
