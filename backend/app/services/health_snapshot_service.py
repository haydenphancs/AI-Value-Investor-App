"""
Financial Health Snapshot service — computes sector-relative health ratings
by reusing the existing HealthCheckService (Financials tab) to ensure
data consistency.

Extracts the overall rating and 4 metrics (Debt-to-Equity, P/E Ratio,
Return on Equity, Current Ratio) from the health check, maps them to
the 1-5 snapshot rating, and formats for display.

Uses a two-tier cache-aside pattern:
  Tier 1 — in-memory dict (5-minute TTL)
  Tier 2 — Supabase ``snapshot_cache`` table (24-hour TTL + earnings-aware: the row carries
           the Health Check's next-earnings stamp and drops on the same day its row does)

Matches the iOS SnapshotItemDTO struct.
"""

import asyncio
import math
import logging
import re
import time
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Tuple

from app.database import get_supabase
from app.utils.inflight import fail_shared_future
from app.utils.snapshot_rating import star_rating
from app.utils.snapshot_stamp import snapshot_data_time
from app.integrations.fmp import FMPNotEntitledException, get_fmp_client
from app.services._earnings_common import (
    CALENDAR_UNKNOWN,
    EarningsStamp,
    stamp_is_persistable,
)
from app.services.company_shares_service import get_company_shares_service
from app.services.health_check_service import (
    TTM_INCOME_FETCH_LIMIT,
    earnings_stamp_passed,
    ttm_income_rows,
)
from app.schemas.stock_overview import (
    SnapshotItemResponse,
    SnapshotMetricResponse,
    snapshot_build_time,
    with_cached_build_time,
)
from app.services.financials_metric_gate import (
    CURRENT_RATIO,
    DEBT_TO_EQUITY,
    INTEREST_COVERAGE,
    QUICK_RATIO,
    company_metric_applicable,
    comparable_peer_metrics,
    peer_median_comparable,
    resolve_payment_network,
    resolve_withheld_company_rows,
    trailing_interest_row,
)
from app.services.sector_benchmark_lookup import get_sector_benchmark_lookup, lookup_failed
from app.services.sector_benchmark_service import _normalize_sector
from app.services.valuation_snapshot_service import split_peer_cells
from app.utils.market_cap_currency import currencies_differ, statement_currency_market_cap

logger = logging.getLogger(__name__)

# ── In-memory cache ───────────────────────────────────────────────
_cache: Dict[str, Tuple[float, Any]] = {}
_CACHE_TTL = 300  # 5 minutes

# Version stamped into this card's snapshot_cache rows (same key and pattern as
# valuation_snapshot_service). Bump it when a stored value's computation changes, so
# rows written under the old rules rebuild on their next read instead of serving 24h.
# 2 (2026-09-30): neutral sector metrics earn half credit in pass_rating (they counted as
#     misses), and Altman Z is omitted for banks / insurers / REITs (it read as distress).
# 3 (2026-09-30 deep check): health-check status rules changed.
# 4 (2026-10-07): each compared metric carries `peer_level` (the Health Check's own on the
#     main path, the lookup cell's on the local fallback) and the card `computed_at`; the
#     fallback reads the 2026-10-07 lookup (a mature same-period peer cell, never a partial
#     year). Also re-reads every row built over the pre-2026-10-07 Health Check, whose
#     metrics this card copies (its own rows carry a separate version).
# 5 (2026-10-07, review round 2): insurance brokers get their Interest Coverage row back
#     (`financials_metric_gate`; the Health Check is v6); a current / quick ratio /
#     interest-coverage median that is the Financial Services SECTOR's (bank-dominated) is
#     no comparison on either path; and a card with fewer than two SCORED rows is rated 0
#     (unavailable) with no `weighted_score` — a bank's card rested on D/E alone (see
#     `_MIN_SCORED_FOR_RATING`).
# 6 (2026-10-08, owner decision 3, first cut — never deployed): a card network / payment
#     processor in "Financial - Credit Services" (interest income < 25% of revenue) got
#     current ratio, interest coverage and quick ratio back on both paths, on absolute
#     bands — so its card is RATED again; a v5 row of such a company is an unrated
#     D/E-only card, rebuilt.
# 7 (2026-10-08, same day): only a LISTED payment network (`financials_metric_gate.
#     PAYMENT_NETWORKS`: V, MA, PYPL, WU, GPN, unless its own income reads as a lender's)
#     gets them back, and its debt-to-equity is judged on absolute bands too (no peer
#     median, `peer_level` None; the Health Check is v8). A v6 row may be a first-cut card
#     of an unlisted lender (ENVA, SEZL) with the three rows, or a network's D/E compared
#     against lenders — written only by a local run, rebuilt either way.
# 8 (2026-10-09, owner decisions NET-4 / NET-5; the Health Check is v9): the non-lender fee
#     businesses TREE and PMTS join the listed members (`NON_LENDER_MEMBERS`) and keep the
#     three rows on absolute bands; a curated per-company fact withholds WU's current
#     ratio, quick ratio and interest coverage on the fallback too (`CURATED_WITHHELD_ROWS`
#     — its card is then unrated, one scored row); the fallback asks the lookup only for
#     the metrics it may compare (`comparable_peer_metrics`) and none at all for a listed
#     member, so a lookup failure no longer degrades a peer-free card. A v7 row of WU may
#     carry its made-up rows (local runs only); one of TREE / PMTS lacks theirs.
# 9 (2026-10-21): the Financial Services peer rule (own industry from 10 companies, else no
#     peer — never the sector median; owner decision 2026-10-20). A v8 fallback row of a
#     small FS industry compared D/E with the bank-dominated sector.
# 10 (2026-11-13, owner decision): each row carries `numeric_value` and `peer_median` (the
#     report drill-down's "Current" legend line). A v9 row has neither.
# 11 (2026-11-14, owner-approved parity fixes): the row carries the Health Check's
#     next-earnings stamp (`_NEXT_EARNINGS_KEY`) and drops on report day exactly as the
#     Health Check's row does (`earnings_stamp_passed`) — a v10 row has no stamp and kept
#     the pre-earnings card on the Overview and in new reports for up to 24h after the
#     Health Check rebuilt. The local fallback (health check down) now prints FMP's quick
#     ratio, (current assets − inventory) / current liabilities, where it printed (cash +
#     receivables) / current liabilities (ENPH 0.59 vs the Health Check's 1.84), and its
#     Altman Z at two decimals ("1.5" beside the Health Check's "1.48").
# 12 (2026-12-20; the Health Check is v12): a non-USD filer's Altman Z — copied from the
#     Health Check, or the fallback's own — divided a US-dollar market cap by local-currency
#     liabilities and read "Distress". A v11 row may carry one, and the rating it moved.
# 13 (2026-12-21, Overview deep check): a negative-equity company's Debt-to-Equity row reads
#     "Neg. equity" (score 2, no number) on both paths. A v12 row printed the Health Check's
#     bare "-3.50" — "less than no debt" on a lower-is-better ratio — where the fallback
#     printed "—" for the same company. Stars also round a half UP (`star_rating`).
# 14 (2026-12-21, Financials deep check; the Health Check is v13): the TTM income behind the
#     Altman Z is one row per period end, four consecutive quarters or two half-years
#     (`ttm_income_rows`). A v13 row may carry a Z summed over a repeated quarter (Q3 twice,
#     no Q4) or a gap, and the rating it moved — copied from the Health Check or the
#     fallback's own; and the Health Check's D/E, current and quick ratio rows changed.
# 15 (2026-12-25; the Health Check is v14): the Altman Z's market cap counts every share class
#     (`company_shares_service`), on both paths.
_SNAPSHOT_PAYLOAD_VERSION = 15
_VERSION_KEY = "_schema_v"
# The Health Check build's next-earnings stamp ("yyyy-MM-dd" or None), stored in the row
# JSON beside the version and popped on read the same way — not a response field. Every
# v11 writer stores it (None included), so a v11 row WITHOUT the key was not written here:
# it is a miss, never an unbounded 24h row.
_NEXT_EARNINGS_KEY = "_next_earnings"
_STAMP_MISSING = object()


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
# ticker_data_cache and a paid report — the partial card's `weighted_score` drives the
# Financial Health vital for every persona — so `get_health_snapshot_with_status` must
# report the status of the EXACT object handed out, on a Tier-1 hit and an in-flight join
# as much as on the build. Same role as growth_service's `_degraded_by_key`, but each entry
# holds `(value, degraded)` and a status is reported only for that very object (identity).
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


# ── Earnings stamp of a fresh build (2026-11-14) ──────────────────
# `_compute_with_status` notes the next-earnings stamp of the Health Check build it copied
# (`HealthCheckService.next_earnings_for`) against the snapshot it returns; the getter takes
# it back for exactly that object and stores it in the 24h row. Kept OUT of the
# `(snapshot, degraded)` return: the stamp is not a degradation (the report collector refuses
# a degraded snapshot, and the calendar feeds no value), and that 2-tuple is the method's
# contract. No entry — the fallback ran, the calendar failed, or a build that never asked
# the Health Check — reads CALENDAR_UNKNOWN: the build is served and never written.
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


# ── In-flight deduplication ───────────────────────────────────────
_inflight: Dict[str, asyncio.Future] = {}

# ── Ticker validation ────────────────────────────────────────────
_TICKER_RE = re.compile(r"^[A-Z]{1,5}(-[A-Z]{1,2})?$")


def _validate_ticker(ticker: str) -> str:
    ticker = ticker.upper().strip()
    if not _TICKER_RE.match(ticker):
        raise ValueError(f"Invalid ticker symbol: {ticker!r}")
    return ticker


# ── Display helpers ──────────────────────────────────────────────

# Map health check metric types to display names
_DISPLAY_NAMES = {
    "debt_to_equity": "Debt-to-Equity",
    "pe_ratio": "P/E Ratio",
    "roe": "Return on Equity (ROE)",
    "current_ratio": "Current Ratio",
    "altman_z_score": "Altman Z-Score",
    "interest_coverage": "Interest Coverage",
    "quick_ratio": "Quick Ratio",
}

# Snapshot intentionally hides these — P/E lives in the Valuation card
# (different domain) and ROE lives in the Profitability card (duplicate).
# Interest Coverage and Quick Ratio replace them as proper health metrics.
_HIDE_FROM_SNAPSHOT = {"pe_ratio", "roe"}

# Metric types that participate in the sector-comparable side of the rating
# blend. Altman Z-Score is excluded — it has its own anchor weight via
# `_zscore_rating()` and uses absolute thresholds, not sector comparisons.
_SECTOR_RATING_TYPES = {
    "debt_to_equity",
    "current_ratio",
    "interest_coverage",
    "quick_ratio",
}

# A card is RATED (1-5 + `weighted_score`) only when at least this many of its rows carry a
# score (decided 2026-10-07, review round 2, HC-3 / F1). For a bank, insurer, broker-dealer,
# asset manager or lender the Health Check omits Altman Z and the three liquidity rows, and
# this card hides P/E and ROE, so ONE row was left — Debt-to-Equity — and the card read
# Solid / Moderate / Soft (4.2 / 3.0 / 1.8 against the neutral Z anchor) on that ratio
# alone, persisted 24h, shown as the report's Health stars and fed into the persona
# health factor. One comparison is not a financial-health verdict. With fewer than two
# scored rows the card is rated 0 and carries no `weighted_score`. On the Overview, rating 0
# reads as unavailable ("--") on every iOS build, as the degraded Price card already does. In
# the paid report the card says "Not Rated" (card_verdict) — grey from 1.01 on, but RED on the
# shipped build 10, whose report card colours any 0-star label with its bearish arm (known
# cosmetic issue until 1.01 is adopted; no backend value avoids it without inventing a rating).
# The report's health vital is then unmeasured for these gated financials (no absolute D/E
# bands on a bank's balance sheet) instead of voting on one ratio. The rows keep
# their own scores: the D/E comparison is real, only the card-level verdict is withheld.
# It is a company state, not an outage, so the build is still persisted. (Alternatives
# rejected: folding in the Health Check's P/E and ROE would let a valuation multiple decide
# "health" and duplicate the Price / Profitability cards; a constant neutral 3 is a made-up
# verdict.) Same rule on the local fallback path.
_MIN_SCORED_FOR_RATING = 2

# A PARTIAL build carries no card-level verdict either (2026-12-24). A Health Check build
# that names a failed FMP leg (`profile`, `ratios`, `key_metrics`, `balance_sheet`, `income`)
# is served from memory for 5 minutes and never stored, and this card used to rate it all
# the same: a missing Altman Z scores the blend's neutral 3 (`_zscore_rating(None)`), so a
# company whose whole build read Z 1.00 and 3/5 read 4/5 while its balance sheet or income
# leg had failed — a partial card rated HIGHER than the whole one, on the Overview of every
# app build, in Cay AI's snapshot line and in the portfolio's Financial Health band. Such a
# card is served UNRATED, exactly as a card with too few scored rows: rating 0, no
# `weighted_score` (every iOS build draws it "--" with grey stars; chat says its rating
# could not be checked). Its rows keep their values and scores: each is a real reading from
# a leg that answered. Fail closed: the rating stands only when EVERY reason is one of these:
#   * "health_check": the Health Check raised and this card's local fallback stood in; that
#     card is whole on its own legs (a fallback leg that fails adds its own reason);
#   * "benchmarks" / "health_check:benchmarks": the peer lookup failed, and no row is
#     missing for it. The Health Check judges each row on its absolute bands; a fallback
#     row left without a median scores nothing, which leaves that card unrated already
#     unless two rows still score;
#   * "health_check:no_metrics" / "no_values": nothing was measured (a fund), so no row
#     scores and the card is rated 0 already.
# Any other reason withholds it: a failed leg on either path (the fallback's own are
# `balance_sheet`, `income`, `profile`, `key_metrics`), a reason added later,
# "status_unknown". Key metrics reach the card only through a two-currency filer's Altman Z
# cap, and there a failure drops the Z exactly as a failed balance sheet does (measured on a
# distressed Z: one star higher with the leg down, on both paths). A same-currency filer's
# card does not move, and it is withheld anyway, for at most those 5 minutes: telling the
# two apart would repeat the currency check here and trust that no shown row ever comes
# from that leg. Not a payload change: a degraded build is never written to
# snapshot_cache, so no stored row can be one of these cards.
_RATING_WHOLE_REASONS = frozenset({
    "health_check",
    "benchmarks",
    "health_check:benchmarks",
    "health_check:no_metrics",
    "no_values",
})


def rating_withheld_reasons(degraded: Any) -> List[str]:
    """The reasons in a Financial Health build status that withhold the card's rating
    (`_RATING_WHOLE_REASONS`), ``[]`` when the rating stands. A status that is not a list is
    ``["status_unknown"]`` and an entry that is not a string is withheld (fail closed). Read
    by this card's build and by Cay AI's snapshot line (`chat_service._get_snapshot_summary`)."""
    if not isinstance(degraded, (list, tuple)):
        return [_STATUS_UNKNOWN]
    return [
        str(reason) for reason in degraded
        if not (isinstance(reason, str) and reason in _RATING_WHOLE_REASONS)
    ]

# Metrics where the value is a percentage (ROE)
_PCT_METRICS = {"roe"}

# The Debt-to-Equity row of a company whose shareholders' equity is NEGATIVE (2026-12-21).
# The Health Check emits D/E = round(debt / equity, 2) < 0 with status "negative" ("Negative
# shareholder equity."); this card printed it as a bare "-3.50", which on a lower-is-better
# ratio reads "less than no debt", while its own fallback printed "—" for the same company.
# Both paths now print this text, score the row 2 (the Health Check's "negative" status) and
# carry no number. Not "N/M": the rating gate below skips an "N/M" row as unscored, and the
# Health Check does score this one.
_NEG_EQUITY_TEXT = "Neg. equity"
_NEG_EQUITY_SCORE = 2


def _fmt_value(metric_type: str, value: Optional[float]) -> str:
    """Format metric value for display."""
    if value is None:
        return "—"
    if metric_type in _PCT_METRICS:
        return f"{value:.2f}%"
    return f"{value:.2f}"


def _metric_name(metric_type: str, value: Optional[float], comparison_value: Optional[float]) -> str:
    """Build metric name with optional sector context.

    The words stay "vs sector" whatever the peer level: shipped iOS builds strip the
    suffix by the word "sector", and newer builds swap the wording by `peer_level`."""
    label = _DISPLAY_NAMES.get(metric_type, metric_type)
    if _compared(value, comparison_value):
        return f"{label} (vs sector {comparison_value:.2f})"
    return label


def _compared(value: Optional[float], comparison_value: Optional[float]) -> bool:
    """True when `_metric_name` prints a peer median — the one condition under which a
    metric carries a `peer_level`."""
    return value is not None and comparison_value is not None


def _peer_level(level: Any, value: Optional[float], comparison_value: Optional[float]) -> Optional[str]:
    """`peer_level` for a metric: the level of the median its name prints, else None."""
    if not _compared(value, comparison_value):
        return None
    return level if level in ("industry", "sector") else None


def _finite(x: Any) -> Optional[float]:
    """``x`` as a finite float, else None (a bool is not a number here)."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return float(x) if math.isfinite(x) else None


def _row_numbers(
    value: Optional[float], comparison_value: Optional[float],
) -> Dict[str, Optional[float]]:
    """`numeric_value` / `peer_median` for a row (2026-11-13): the value the row prints and
    the median its name prints, as numbers — for the report drill-down's "Current" legend
    line. The median only under the same rule that prints it (`_compared`), so the line
    never shows a median the card did not compare against. A negative value stays (an
    interest coverage below zero is a real reading the card prints)."""
    numeric_value = _finite(value)
    peer_median = _finite(comparison_value) if _compared(value, comparison_value) else None
    return {"numeric_value": numeric_value, "peer_median": peer_median}


def _safe_float(record: Dict[str, Any], key: str) -> Optional[float]:
    val = record.get(key)
    if val is None:
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (ValueError, TypeError):
        return None


def _sum_ttm_income(quarterly: List[Dict[str, Any]], *, ticker: str = "") -> Dict[str, float]:
    """Sum the trailing twelve months of income-statement records into a TTM dict.

    FMP returns quarterly statements newest-first when sorted by date desc,
    but we re-sort here defensively. Skips a field if any of the TTM rows
    (four quarters, or a half-year filer's two halves) is missing it (rather
    than partial-summing 2 or 3 quarters, which would understate the TTM
    number and silently corrupt ratios).

    🔴 That last sentence used to be false. Below four quarters the function fell back to
    `sorted_q = quarterly[:4]` — which is the SAME records, minus the sort — under the
    comment "Better to expose partial data than render '—' for new tickers". So a company
    with two filings (a recent IPO, or a symbol FMP holds partial history for — GMRS
    returns exactly 2 quarterly records, verified live) had its **half-year** EBIT and
    revenue summed and published as a trailing-twelve-month figure.

    That is not a cosmetic understatement. Altman Z weights `ebit/assets` at **3.3** and
    `revenue/assets` at 1.0, so halving both numerators can move the verdict a whole band,
    and the Z is 40% of this card's rating. `_compute_z_score` already OMITS the metric
    when a field is absent — that is the honest degradation, and this makes it fire.
    `health_check_service._sum_ttm_income` was fixed for exactly this; the twin was not.
    """
    if not isinstance(quarterly, list):
        logger.warning(
            "health_snapshot TTM: expected a list of income statements, got %s",
            type(quarterly).__name__,
        )
        return {}
    # The Health Check's rows (2026-12-21, HC-B-4): one row per period end; four
    # consecutive quarters, or a half-year filer's two halves — never a repeated quarter
    # counted twice or a gap summed as twelve months (`ttm_income_rows` logs why not).
    sorted_q = ttm_income_rows(quarterly, ticker=ticker)
    if not sorted_q:
        return {}
    summed: Dict[str, float] = {}
    for field in (
        "operatingIncome", "interestExpense", "revenue",
        "netIncome", "ebitda", "depreciationAndAmortization",
    ):
        vals: List[float] = []
        for rec in sorted_q:
            v = _safe_float(rec, field)
            if v is None:
                vals = []
                break
            vals.append(v)
        if vals:
            summed[field] = sum(vals)
        else:
            # A partial sum would understate a TTM flow figure, so the field is dropped —
            # but dropping it SILENTLY is how a downstream `or 0` fabricated a zero EBIT.
            logger.warning(
                "health_snapshot TTM: %r missing in at least one of the last %d rows "
                "— field omitted from the TTM sum", field, len(sorted_q),
            )
    return summed


def _compute_z_score(
    bs: Dict, inc: Dict, mcap: Optional[float], *, ndigits: int = 1,
    sector: Optional[str] = None, industry: Optional[str] = None,
) -> Optional[float]:
    """Compute Altman Z-Score — delegated to the ONE implementation.

    ``sector`` / ``industry`` reach the canonical gate, which returns None for banks,
    insurers and REITs (the model reads their deposit funding as distress).

    🔴 This was a byte-for-byte transcription of the pre-fix version, kept green by having
    its own tests: `(ebit or 0)`, `(mcap or 0)` and `(rev or 0)` substituted **0** for a
    missing term, so a failed profile fetch valued the equity at zero and turned a fortress
    balance sheet into "Grey zone. Moderate financial stress signals". The Z also feeds
    `_zscore_rating`, which is 40% of this card's rating.

    Same name and signature as before (plus the canonical ``ndigits``: the fallback card
    asks for 2, the Health Check's precision); only the substitution is gone. See
    `health_check_service._compute_z_score` for the full reasoning and
    `tests/test_altman_z_single_implementation.py` for the anti-drift guard.
    """
    from app.services.health_check_service import _compute_z_score as _canonical

    return _canonical(bs, inc, mcap, ndigits=ndigits, sector=sector, industry=industry)


def _zscore_rating(z: Optional[float]) -> int:
    """Score Z-Score 1-5 using Altman's universal thresholds."""
    if z is None:
        return 3
    if z > 3.0:
        return 5  # Safe zone
    if z > 2.5:
        return 4
    if z > 1.8:
        return 3  # Grey zone
    if z > 1.0:
        return 2
    return 1      # Distress zone


# ── Verdict scoring (drivers for card_verdict.generate_card_verdict) ──
# HealthCheck metric type → the canonical key the deterministic card verdict
# uses; plus a 1-5 score (Altman Z from its absolute zones, the sector-comparable
# ratios from their positive/neutral/negative status).
_VERDICT_KEY = {
    "altman_z_score": "altman_z",
    "debt_to_equity": "debt_to_equity",
    "current_ratio": "current_ratio",
    "interest_coverage": "interest_coverage",
    "quick_ratio": "quick_ratio",
}


def _status_score(status: Optional[str]) -> Optional[int]:
    if status == "positive":
        return 4
    if status == "negative":
        return 2
    if status == "neutral":
        return 3
    return None


def _health_metric_score(m: Any) -> Optional[int]:
    """1-5 verdict score for a HealthCheck metric (None when its value is missing)."""
    if getattr(m, "value", None) is None:
        return None
    if getattr(m, "type", None) == "altman_z_score":
        return _zscore_rating(m.value)
    return _status_score(getattr(m, "status", None))


def _fallback_sector_score(
    value: Optional[float], benchmark: Optional[float], *, lower_is_better: bool,
) -> Optional[int]:
    """Quick 4 (beats) / 2 (lags) score for the local-fallback path — used only
    when HealthCheckService is down (no per-metric status to read)."""
    if value is None or benchmark is None or benchmark <= 0:
        return None
    beats = (value < benchmark) if lower_is_better else (value > benchmark)
    return 4 if beats else 2


# ── Service ───────────────────────────────────────────────────────

class HealthSnapshotService:
    def __init__(self):
        self.fmp = get_fmp_client()
        self.supabase = get_supabase()

    async def get_health_snapshot_with_status(
        self, ticker: str,
    ) -> Tuple[SnapshotItemResponse, List[str]]:
        """`get_health_snapshot` plus the degraded legs of the build being served.

        ``degraded`` is ``[]`` for a clean build and for a Supabase-tier hit (only clean
        builds are persisted). A Tier-1 hit and an in-flight join report the status of the
        build that produced the value they received — e.g. ``["health_check:ratios"]``
        while the health check served a build whose ratios leg 429'd. A served object with
        no recorded status reports ``["status_unknown"]`` (fail closed).
        """
        snapshot = await self.get_health_snapshot(ticker)
        # No await between the return above and this read: the memo describes this object.
        cache_key = f"health_snapshot:{_validate_ticker(ticker)}"
        degraded = _degraded_of(cache_key, snapshot)
        if degraded is None:
            logger.warning(
                "Health snapshot status UNKNOWN for %s — reporting it degraded so it is "
                "not frozen into a long-lived cache", ticker,
            )
            degraded = [_STATUS_UNKNOWN]
        return snapshot, degraded

    async def peek_health_snapshot_with_status(
        self, ticker: str,
    ) -> Optional[Tuple[SnapshotItemResponse, List[str]]]:
        """CACHE-ONLY read: the in-memory tier, then the Supabase tier — never a build,
        never an FMP call, never an in-flight join. ``None`` on a miss. Same keys, TTLs and
        status notes as `get_health_snapshot` (a Supabase hit is promoted to the memory
        tier and noted clean, exactly as there). For a caller that must rate what is
        already known without starting work — the portfolio quality mix
        (`portfolio_insights_service.compute_quality_for_portfolio`).
        A failed Supabase read RAISES (logged), never reads as a miss: a caller that never
        builds (the weekly digest) counts it Not known, never Not rated."""
        ticker = _validate_ticker(ticker)
        notes_key = f"health_snapshot:{ticker}"
        cache_key = notes_key + get_company_shares_service().count_key(ticker)
        cached = _cache_get(cache_key)
        if cached is not None:
            degraded = _degraded_of(notes_key, cached)
            return cached, (degraded if degraded is not None else [_STATUS_UNKNOWN])
        db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker,
                                            raise_errors=True)
        if db_cached is None:
            return None
        logger.info(f"Health snapshot Supabase HIT (peek) for {ticker}")
        _cache_set(cache_key, db_cached)
        # Only clean builds are persisted, so a Tier-2 row is clean by construction.
        _note_degraded(notes_key, db_cached, [])
        return db_cached, []

    async def get_health_snapshot(self, ticker: str) -> SnapshotItemResponse:
        """Public entry point with two-tier caching and in-flight dedup.

        Every value it hands out has its build status noted (`_note_degraded`), which
        `get_health_snapshot_with_status` reads back."""
        ticker = _validate_ticker(ticker)
        notes_key = f"health_snapshot:{ticker}"
        cache_key = notes_key + get_company_shares_service().count_key(ticker)

        # ── Tier 1: in-memory cache ──
        cached = _cache_get(cache_key)
        if cached is not None:
            logger.info(f"Health snapshot in-memory HIT for {ticker}")
            return cached

        # ── Tier 2: Supabase cache ──
        db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker)
        if db_cached is not None:
            logger.info(f"Health snapshot Supabase HIT for {ticker}")
            _cache_set(cache_key, db_cached)
            # Only clean builds are persisted, so a Tier-2 row is clean by construction.
            _note_degraded(notes_key, db_cached, [])
            return db_cached

        # ── In-flight deduplication ──
        if cache_key in _inflight:
            logger.info(f"Health snapshot in-flight JOIN for {ticker}")
            return await asyncio.shield(_inflight[cache_key])

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[cache_key] = future

        try:
            logger.info(f"Health snapshot cache MISS for {ticker} — computing")
            result, degraded = await self._compute_with_status(ticker)
            # No await since the build returned: the note describes this object.
            next_earnings = _take_build_stamp(notes_key, result)

            # NEVER persist a degraded build. HealthCheckService refuses to persist a
            # result with no metrics; this card would turn it into "Financial Health —"
            # rated with the neutral sentinel 3 and pin that in snapshot_cache for 24h,
            # where the Overview card and the report's snap_health read it. Serve it, keep
            # the 5-min memory tier, rebuild on the next miss. Mirrors
            # valuation_snapshot_service.
            if degraded:
                logger.warning(
                    "Health snapshot NOT persisted for %s (degraded: %s) — will rebuild "
                    "after the in-memory TTL", ticker, ", ".join(degraded),
                )
            elif not stamp_is_persistable(next_earnings):
                # Complete values (the calendar feeds none of them, so NOT degraded — the
                # report may still use this card), but the row would carry no report-day
                # bound and could outlive the release the Health Check rebuilds on. The
                # Health Check refuses its own row for the same reason.
                logger.warning(
                    "Health snapshot NOT persisted for %s (the health check's earnings "
                    "stamp is unknown — no report-day bound for the 24h row); served from "
                    "memory, rebuilt after the in-memory TTL", ticker,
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
                .eq("category", "Financial Health")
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
                logger.info(f"Health snapshot Supabase STALE (age={age}) for {ticker}")
                return None

            json_data = dict(entry.get("response_json") or {})
            version = json_data.pop(_VERSION_KEY, 1)
            next_earnings = json_data.pop(_NEXT_EARNINGS_KEY, _STAMP_MISSING)
            if version != _SNAPSHOT_PAYLOAD_VERSION:
                logger.info(
                    "Health snapshot payload v%s != v%s for %s — rebuilding",
                    version, _SNAPSHOT_PAYLOAD_VERSION, ticker,
                )
                return None
            if next_earnings is _STAMP_MISSING:
                logger.warning(
                    "Health snapshot Supabase row for %s carries no earnings stamp "
                    "(%r) — not written by this version's writer; rebuilding",
                    ticker, _NEXT_EARNINGS_KEY,
                )
                return None
            # The Health Check's own rule (`earnings_stamp_passed`): on report day both rows
            # drop together, so the Overview card and a new report read the rebuilt build.
            if earnings_stamp_passed(next_earnings):
                logger.info(
                    "Health snapshot Supabase STALE (past earnings %r) for %s",
                    next_earnings, ticker,
                )
                return None
            return SnapshotItemResponse(**with_cached_build_time(json_data, cached_at))

        except Exception as e:
            logger.warning(
                "Health snapshot cache check failed for %s: %s: %s",
                ticker, type(e).__name__, e,
            )
            if raise_errors:
                raise
            return None

    def _upsert_supabase_cache(
        self, ticker: str, result: SnapshotItemResponse, next_earnings: EarningsStamp,
    ) -> None:
        """Write the 24h row with the Health Check build's next-earnings stamp. A stamp that
        is not a date or None (CALENDAR_UNKNOWN) is refused: that row would have no
        report-day bound (the getter already refuses it — belt and braces)."""
        if not stamp_is_persistable(next_earnings):
            logger.warning(
                "Health snapshot upsert REFUSED for %s — earnings stamp %r is not a date "
                "(an unread earnings calendar is never persisted)", ticker, next_earnings,
            )
            return
        try:
            self.supabase.table("snapshot_cache").upsert(
                {
                    "ticker": ticker,
                    "category": "Financial Health",
                    "response_json": {**result.model_dump(),
                                      _VERSION_KEY: _SNAPSHOT_PAYLOAD_VERSION,
                                      _NEXT_EARNINGS_KEY: next_earnings},
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="ticker,category",
            ).execute()
        except Exception as e:
            logger.warning(
                "Health snapshot upsert failed for %s: %s: %s",
                ticker, type(e).__name__, e,
            )

    # ── Core computation ──────────────────────────────────────────

    async def _compute(self, ticker: str) -> SnapshotItemResponse:
        """`_compute_with_status` without the degradation list."""
        snapshot, _degraded = await self._compute_with_status(ticker)
        return snapshot

    async def _compute_with_status(
        self, ticker: str,
    ) -> Tuple[SnapshotItemResponse, List[str]]:
        """Reuse HealthCheckService (Financials tab) + compute Altman Z-Score.

        Returns ``(snapshot, degraded)``; `get_health_snapshot` refuses to persist a build
        with a non-empty list. Degraded means: the health check RAISED (the local
        fallback then stands in, plus any of its own bs/income/profile legs that raised),
        the health check RETURNED a build it marked degraded (``health_check:<reason>``),
        the fallback's peer-benchmark lookup failed (``benchmarks``), or no metric in the
        card carries a value, which includes a health check that
        returned no metrics (the build it refuses to persist itself). A permanent
        `FMPNotEntitledException` is not degradation — that slice will not come back on
        retry. A build whose list names a failed leg (`rating_withheld_reasons`) is returned
        UNRATED — rating 0, no `weighted_score` — whatever its rows would blend to.

        The next-earnings stamp of the health check build it copied is noted for the
        returned snapshot (`_note_build_stamp`; CALENDAR_UNKNOWN on the fallback) — it is
        never part of ``degraded``.

        Income-statement fields (operatingIncome, interestExpense, revenue)
        are summed over the trailing twelve months (four quarters, or a half-year filer's
        two halves: `ttm_income_rows`) to get TTM values. The balance
        sheet itself is a snapshot — the latest quarterly filing is used so
        ratios like Quick Ratio and Debt-to-Equity reflect current state
        rather than the prior fiscal year-end.
        """
        from app.services.health_check_service import get_health_check_service

        hc_service = get_health_check_service()
        degraded: List[str] = []
        # The stamp of the health check build this card copies; the fallback has none.
        next_earnings: EarningsStamp = CALENDAR_UNKNOWN
        health = None
        try:
            health = await hc_service.get_health_check(ticker)
        except Exception as e:
            # A permanent `FMPNotEntitledException` still runs the fallback but is not
            # degradation (it will not come back on retry). CancelledError is not caught.
            if isinstance(e, FMPNotEntitledException):
                # The fallback IS the answer, and no Health Check row exists to drop on
                # report day: the row keeps the plain 24h TTL (None = no bound) — the rule
                # `_earnings_common.next_earnings_stamp` applies to a not-entitled calendar.
                next_earnings = None
            else:
                degraded.append("health_check")
            logger.warning(
                "Health snapshot %s: health check raised %s: %s — using the local fallback",
                ticker, type(e).__name__, e,
            )
        if health is not None:
            # A health check that RETURNED can still be partial (one FMP leg 429'd, the
            # peer lookup failed). HealthCheckService serves that build from memory and
            # refuses to persist it; this card would otherwise freeze the same partial
            # verdict into snapshot_cache for 24h. The health check's flag rides on its
            # response, so a Tier-1 hit there carries it too. The report reads this list
            # through `get_health_snapshot_with_status`, which is what keeps the partial
            # card out of its snap_health and ticker_data_cache.
            degraded.extend(
                f"health_check:{reason}"
                for reason in (getattr(health, "degraded", None) or [])
            )
            try:
                next_earnings = hc_service.next_earnings_for(ticker, served=health)
            except Exception as e:
                # Best effort: the stamp feeds no value, so the card is still served —
                # only never written (an unknown stamp has no report-day bound).
                logger.warning(
                    "Health snapshot %s: could not read the health check's earnings stamp "
                    "(%s: %s) — served, NOT persisted", ticker, type(e).__name__, e,
                    exc_info=True,
                )
                next_earnings = CALENDAR_UNKNOWN

        # Build the snapshot metrics. The happy path reuses HealthCheckService's
        # metrics directly (it now emits D/E, P/E, ROE, Current Ratio, Altman Z,
        # Interest Coverage, Quick Ratio — see METRIC_DEFS in
        # health_check_service.py). P/E and ROE are hidden from the snapshot
        # because they live in the Valuation and Profitability cards. The
        # explicit-compute block below is the **fallback** for when the upstream
        # HealthCheckService call failed — without it we'd silently drop to a
        # single-metric "Financial Health: —" card.
        metrics: List[SnapshotMetricResponse] = []
        z_rating = 3

        if health is not None:
            for m in health.metrics:
                if m.type in _HIDE_FROM_SNAPSHOT:
                    continue
                if (
                    m.type == "debt_to_equity"
                    and isinstance(m.value, (int, float))
                    and m.value < 0
                ):
                    # Negative shareholders' equity (`_NEG_EQUITY_TEXT`): the words, the Health
                    # Check's own score (its status is "negative" → 2), no number and no median.
                    logger.info(
                        "Health snapshot %s: Debt-to-Equity %r is negative (negative "
                        "shareholders' equity) — row reads %r, score from the Health Check's "
                        "status %r", ticker, m.value, _NEG_EQUITY_TEXT,
                        getattr(m, "status", None),
                    )
                    metrics.append(SnapshotMetricResponse(
                        name=_metric_name(m.type, None, None),
                        value=_NEG_EQUITY_TEXT,
                        metric_key=_VERDICT_KEY.get(m.type),
                        score=_health_metric_score(m),
                        numeric_value=None,
                        peer_median=None,
                    ))
                    continue
                name = _metric_name(m.type, m.value, m.comparison_value)
                value = _fmt_value(m.type, m.value)
                metrics.append(SnapshotMetricResponse(
                    name=name, value=value,
                    metric_key=_VERDICT_KEY.get(m.type),
                    score=_health_metric_score(m),
                    # The Health Check's own level for its `comparison_value` (absent on a
                    # build that predates the field → None, generic wording on iOS).
                    peer_level=_peer_level(
                        getattr(m, "peer_level", None), m.value, m.comparison_value,
                    ),
                    **_row_numbers(m.value, m.comparison_value),
                ))

            # Z-Score for the rating blend
            z_val_from_hc = next(
                (m.value for m in health.metrics if m.type == "altman_z_score"), None
            )
            z_rating = _zscore_rating(z_val_from_hc)
        else:
            # ── Fallback path: compute D/E, CR, IC, QR + Z-Score locally ──
            # The balance sheet, income and profile feed ONLY this path, so they are
            # fetched only once the health check has raised (2026-11-14) — they used to be
            # gathered beside it on every cache miss: three FMP calls per build for
            # nothing. Each failed leg (but a permanent FMPNotEntitledException) degrades
            # the build. `bs` is a point-in-time figure (latest quarter); `inc` a flow,
            # summed over the trailing twelve months (`ttm_income_rows`).
            legs = await asyncio.gather(
                self.fmp.get_balance_sheet(ticker, period="quarter", limit=1),
                self.fmp.get_income_statement(
                    ticker, period="quarter", limit=TTM_INCOME_FETCH_LIMIT,
                ),
                self.fmp.get_company_profile(ticker),
                return_exceptions=True,
            )
            for name, raw in zip(("balance_sheet", "income", "profile"), legs):
                # BaseException: a leg CANCELLED inside the gather comes back as a
                # CancelledError instance, which is not an Exception.
                if isinstance(raw, BaseException):
                    if not isinstance(raw, FMPNotEntitledException):
                        degraded.append(name)
                    logger.warning(
                        "Health snapshot fallback %s: %s leg failed: %s: %s",
                        ticker, name, type(raw).__name__, raw,
                    )
            bs_raw = legs[0] if not isinstance(legs[0], BaseException) else []
            inc_raw = legs[1] if not isinstance(legs[1], BaseException) else []
            profile_raw = legs[2] if not isinstance(legs[2], BaseException) else {}

            bs = bs_raw[0] if isinstance(bs_raw, list) and bs_raw else {}
            if not isinstance(bs, dict):
                bs = {}
            inc = _sum_ttm_income(inc_raw, ticker=ticker) if isinstance(inc_raw, list) else {}
            profile = {}
            if isinstance(profile_raw, dict):
                profile = profile_raw
            elif isinstance(profile_raw, list) and profile_raw and isinstance(
                profile_raw[0], dict,
            ):
                profile = profile_raw[0]

            from app.services.health_check_service import (
                _absolute_status,
                _bank_pooled_sector_cell,
                altman_z_applicable,
            )

            # The Z's market cap must be in the statements' currency. Only a filer whose
            # two currencies differ needs FMP's key-metrics cap, so only it costs a call.
            km_raw: Any = None
            # Only the rows the TTM sums: an older row in another currency (fetched for the
            # cadence check) must not refuse the cap (2026-12-21).
            z_rows = [bs, *(ttm_income_rows(inc_raw, ticker=ticker) or [])]
            if currencies_differ(profile, z_rows) and altman_z_applicable(
                profile.get("sector"), profile.get("industry"),
            ):
                try:
                    km_raw = await self.fmp.get_key_metrics_ttm(ticker)
                except Exception as e:
                    if not isinstance(e, FMPNotEntitledException):
                        degraded.append("key_metrics")
                    logger.warning(
                        "Health snapshot fallback %s: key_metrics leg failed: %s: %s — no "
                        "market cap in the statements' currency, Altman Z omitted",
                        ticker, type(e).__name__, e,
                    )
            # On every share class: FMP's cap can leave one out.
            whole = await get_company_shares_service().company_rows(
                ticker, profile=profile, statements=inc_raw,
                key_metrics=km_raw[0] if isinstance(km_raw, list) and km_raw else km_raw,
            )
            if not whole.settled:
                next_earnings = CALENDAR_UNKNOWN  # served, never stored
            mcap = statement_currency_market_cap(
                whole.profile, z_rows, whole.key_metrics, ticker=ticker)

            raw_sector = profile.get("sector", "")
            sector = _normalize_sector(raw_sector) if raw_sector else ""
            # Industry-relative: prefer INDUSTRY peers, fall back to sector per cell.
            industry = profile.get("industry", "") if isinstance(profile, dict) else ""
            # A listed non-lender member of a MIXED industry keeps the liquidity and coverage
            # rows (the same verdict as the Health Check: the curated list, vetoed only by
            # a trailing-four-quarter income that reads as a lender's — from the quarters
            # fetched above). Every other member, and a call with no ticker, is gated.
            network = resolve_payment_network(
                ticker, industry, trailing_interest_row(inc_raw),
                source="health_snapshot_fallback",
            )
            # The medians this card may compare at all (`comparable_peer_metrics`): none for
            # a listed non-lender member (every row on absolute bands), D/E alone for a bank
            # or a lender. Nothing to compare → no lookup, so a failed read cannot mark a
            # peer-free card degraded.
            fb_metrics = comparable_peer_metrics(
                ["interest_coverage", "quick_ratio", "debt_to_equity", "current_ratio"],
                industry, network=network,
            )
            sector_ic = sector_qr = sector_de = sector_cr = None
            fb_levels: Dict[str, Optional[str]] = {}
            if sector and not fb_metrics:
                logger.info(
                    "Health snapshot fallback %s: no metric is compared with a peer median "
                    "(industry=%r) — no benchmark lookup; every row on absolute bands",
                    ticker, industry,
                )
            elif sector:
                try:
                    # CURRENT benchmark per metric (`get_current_benchmarks`: mature
                    # industry TTM → mature sector TTM → newest complete mature annual →
                    # none), with the level of each cell for `peer_level`.
                    # Sync lookup (supabase-py + time.sleep retry): keep it off the loop.
                    cells = await asyncio.to_thread(
                        get_sector_benchmark_lookup().get_current_benchmarks,
                        industry,
                        sector,
                        fb_metrics,
                    )
                    cur, fb_levels = split_peer_cells(cells)
                    # A FAILED lookup (swallowed DB error) answers the same all-None
                    # shape as "this peer group has no rows" — but it is a transient
                    # hole, not an answer: every ratio falls back to absolute heuristics.
                    # Serve it; never persist it (same rule as the health check's own).
                    if lookup_failed(cells):
                        logger.warning(
                            "Health snapshot fallback: benchmark lookup FAILED for %s "
                            "(industry=%r, sector=%r) — scoring on absolute heuristics, "
                            "build marked degraded", ticker, industry, sector,
                        )
                        degraded.append("benchmarks")
                    # The Financial Services SECTOR median of a liquidity / coverage
                    # ratio is never a peer group — bank and insurer values, or, once the
                    # producer leaves those out, shells, exchanges and developers: no
                    # comparison (the Health Check's PERMANENT rule,
                    # `_bank_pooled_sector_cell`).
                    # Nor is ANY median of these ratios for a gated or mixed industry, nor
                    # any median at all for a listed non-lender member
                    # (`peer_median_comparable`; not even asked for above — this guard is
                    # the backstop for a lookup that answers more than it was asked).
                    for metric in (
                        "interest_coverage", "quick_ratio", "current_ratio", "debt_to_equity",
                    ):
                        if cur.get(metric) is None:
                            continue
                        if not peer_median_comparable(metric, industry, network=network):
                            logger.info(
                                "Health snapshot fallback %s: %s median %r (%s) is no peer "
                                "group for industry=%r — no comparison",
                                ticker, metric, cur.get(metric), fb_levels.get(metric),
                                industry,
                            )
                            cur = {**cur, metric: None}
                        elif _bank_pooled_sector_cell(metric, fb_levels.get(metric), sector):
                            logger.info(
                                "Health snapshot fallback %s: %s median %r is the Financial "
                                "Services SECTOR's (industry=%r) — not a peer group, no "
                                "comparison",
                                ticker, metric, cur.get(metric), industry,
                            )
                            cur = {**cur, metric: None}
                    # A non-positive median is no benchmark — `_fallback_sector_score`
                    # already refused to score on one, but the label printed it
                    # ("vs sector -0.50").
                    sector_ic, sector_qr, sector_de, sector_cr = (
                        v if v is not None and v > 0 else None
                        for v in (
                            cur.get("interest_coverage"), cur.get("quick_ratio"),
                            cur.get("debt_to_equity"), cur.get("current_ratio"),
                        )
                    )
                except Exception as e:
                    logger.warning(
                        "Health snapshot fallback: benchmark lookup raised for %s: %s: %s "
                        "— scoring on absolute heuristics, build marked degraded",
                        ticker, type(e).__name__, e,
                    )
                    degraded.append("benchmarks")

            # Z-Score from balance sheet + TTM income + market cap. Omitted outright for a
            # bank / insurer / REIT, exactly as the health check omits it, so the two
            # paths of this card show the same rows for the same company. Two decimals and
            # the card's own formatter, as the Health Check computes and prints it ("1.48";
            # the 1-dp default printed "1.5", and its zone was judged on the rounder value).
            z_score = _compute_z_score(
                bs, inc, mcap, ndigits=2, sector=raw_sector, industry=industry,
            )
            if altman_z_applicable(raw_sector, industry):
                z_value = _fmt_value("altman_z_score", z_score)
                metrics.append(SnapshotMetricResponse(
                    name="Altman Z-Score", value=z_value,
                    metric_key="altman_z",
                    # An "—" row scores nothing (`_zscore_rating(None)` is the neutral
                    # blend anchor, not a reading of this company).
                    score=_zscore_rating(z_score) if z_score is not None else None,
                    **_row_numbers(z_score, None),
                ))
            z_rating = _zscore_rating(z_score)

            def _row_score(
                metric: str, value: Optional[float], median: Optional[float],
                *, lower_is_better: bool = False,
            ) -> Optional[int]:
                """The fallback's 4 / 2 score against a peer median — or, for a row that is
                never compared (`peer_median_comparable` False: every row of a listed
                non-lender member), the Health Check's own ABSOLUTE band, so both paths
                judge it alike."""
                if peer_median_comparable(metric, industry, network=network):
                    return _fallback_sector_score(
                        value, median, lower_is_better=lower_is_better,
                    )
                if value is None:
                    return None
                return _status_score(_absolute_status(metric, value))

            # Debt-to-Equity = total debt / shareholders' equity
            total_debt = _safe_float(bs, "totalDebt")
            equity = (
                _safe_float(bs, "totalStockholdersEquity")
                or _safe_float(bs, "totalEquity")
            )
            de = None
            if total_debt is not None and equity is not None and equity > 0:
                de = round(total_debt / equity, 2)
            # Debt against NEGATIVE equity: the Health Check's "negative" D/E (debt ÷ a
            # negative equity < 0) — the same `_NEG_EQUITY_TEXT` row, scored 2, where this
            # path used to print "—". Exactly zero equity (no ratio at all) or no debt stays
            # "—", as the Health Check never forces those.
            neg_equity = (
                total_debt is not None and total_debt > 0
                and equity is not None and equity < 0
            )
            if neg_equity:
                logger.info(
                    "Health snapshot fallback %s: shareholders' equity %r is negative against "
                    "total debt %r — Debt-to-Equity row reads %r (score %d)",
                    ticker, equity, total_debt, _NEG_EQUITY_TEXT, _NEG_EQUITY_SCORE,
                )
                de_score: Optional[int] = _NEG_EQUITY_SCORE
                metrics.append(SnapshotMetricResponse(
                    name=_metric_name("debt_to_equity", None, None),
                    value=_NEG_EQUITY_TEXT,
                    metric_key="debt_to_equity",
                    score=de_score,
                    numeric_value=None,
                    peer_median=None,
                ))
            else:
                de_score = _row_score(DEBT_TO_EQUITY, de, sector_de, lower_is_better=True)
                metrics.append(SnapshotMetricResponse(
                    name=_metric_name("debt_to_equity", de, sector_de),
                    value=_fmt_value("debt_to_equity", de),
                    metric_key="debt_to_equity",
                    peer_level=_peer_level(fb_levels.get("debt_to_equity"), de, sector_de),
                    **_row_numbers(de, sector_de),
                    score=de_score,
                ))

            # Current ratio, interest coverage and quick ratio are omitted for a bank /
            # insurer / capital-markets firm / lender, and current + quick ratio only for an
            # insurance broker, exactly as the health check omits them
            # (`financials_metric_gate`), so the two paths of this card show the same rows;
            # a mixed-industry company keeps them only when it is a listed non-lender member
            # (`network`), and a curated per-company fact withholds them in any industry
            # (`CURATED_WITHHELD_ROWS`: WU — logged once here). Omitted values stay None, so
            # they are not scored in pass_rating below either.
            curated_withheld = resolve_withheld_company_rows(
                ticker, source="health_snapshot_fallback",
            )
            liquidity_ok = company_metric_applicable(
                CURRENT_RATIO, industry, network=network, ticker=ticker,
            )
            coverage_ok = company_metric_applicable(
                INTEREST_COVERAGE, industry, network=network, ticker=ticker,
            )
            quick_ok = company_metric_applicable(
                QUICK_RATIO, industry, network=network, ticker=ticker,
            )

            industry_omitted = [
                name for name, key, ok in (
                    ("current ratio", CURRENT_RATIO, liquidity_ok),
                    ("interest coverage", INTEREST_COVERAGE, coverage_ok),
                    ("quick ratio", QUICK_RATIO, quick_ok),
                ) if not ok and key not in curated_withheld
            ]
            if industry_omitted:
                logger.info(
                    "Health snapshot fallback %s: %s omitted — not meaningful for "
                    "industry=%r", ticker, ", ".join(industry_omitted), industry,
                )

            # Current Ratio = total current assets / total current liabilities
            curr_assets = _safe_float(bs, "totalCurrentAssets")
            curr_liab = _safe_float(bs, "totalCurrentLiabilities")
            cr = None
            if (
                liquidity_ok and curr_assets is not None and curr_liab is not None
                and curr_liab > 0
            ):
                cr = round(curr_assets / curr_liab, 2)
            if liquidity_ok:
                metrics.append(SnapshotMetricResponse(
                    name=_metric_name("current_ratio", cr, sector_cr),
                    value=_fmt_value("current_ratio", cr),
                    metric_key="current_ratio",
                    peer_level=_peer_level(fb_levels.get("current_ratio"), cr, sector_cr),
                    **_row_numbers(cr, sector_cr),
                    score=_row_score("current_ratio", cr, sector_cr),
                ))

            # Interest Coverage = EBIT / |Interest Expense|. interestExpense
            # is reported as a positive number on the income statement.
            op_income = _safe_float(inc, "operatingIncome")
            int_expense = _safe_float(inc, "interestExpense")
            ic = None
            if (
                coverage_ok and op_income is not None and int_expense is not None
                and abs(int_expense) > 0
            ):
                ic = round(op_income / abs(int_expense), 2)
            if coverage_ok:
                metrics.append(SnapshotMetricResponse(
                    name=_metric_name("interest_coverage", ic, sector_ic),
                    value=_fmt_value("interest_coverage", ic),
                    metric_key="interest_coverage",
                    peer_level=_peer_level(fb_levels.get("interest_coverage"), ic, sector_ic),
                    **_row_numbers(ic, sector_ic),
                    score=_row_score("interest_coverage", ic, sector_ic),
                ))

            # Quick Ratio = (current assets − inventory) / current liabilities — FMP's own
            # `quickRatio`, the figure the Health Check prints (verified exact against it on
            # CRDO, LRCX, ENPH, PWR, OKLO, STX and ROKU, 2026-11-14). This path used
            # (cash + receivables) / current liabilities, which leaves out short-term
            # investments and other current assets: ENPH read 0.59 here and 1.84 on the
            # Health Check. A missing inventory line is 0 (a company with no inventory: the
            # quick ratio IS the current ratio). Missing current assets or current
            # liabilities ≤ 0 → "—". A negative inventory, or one larger than current
            # assets, cannot be a real balance sheet (inventory is part of current assets):
            # "—" rather than a made-up ratio.
            inventory = _safe_float(bs, "inventory")
            qr = None
            if (
                quick_ok and curr_assets is not None and curr_liab is not None
                and curr_liab > 0
            ):
                quick_assets = curr_assets - (inventory or 0.0)
                if (inventory is not None and inventory < 0) or quick_assets < 0:
                    logger.warning(
                        "Health snapshot fallback %s: quick ratio omitted — inventory %r "
                        "against current assets %r is not a readable balance sheet",
                        ticker, inventory, curr_assets,
                    )
                else:
                    qr = round(quick_assets / curr_liab, 2)
            if quick_ok:
                metrics.append(SnapshotMetricResponse(
                    name=_metric_name("quick_ratio", qr, sector_qr),
                    value=_fmt_value("quick_ratio", qr),
                    metric_key="quick_ratio",
                    peer_level=_peer_level(fb_levels.get("quick_ratio"), qr, sector_qr),
                    **_row_numbers(qr, sector_qr),
                    score=_row_score("quick_ratio", qr, sector_qr),
                ))

        # ── Rating blend: 40% Altman Z + 60% pass-rate over the 4 sector-
        # comparable metrics (D/E, Current Ratio, Interest Coverage, Quick
        # Ratio). Z-Score keeps its anchor weight because Altman thresholds
        # are calibrated to bankruptcy risk, not sector-relative comparisons.
        pass_rating = 3
        if health is not None:
            positives = sum(
                1 for m in health.metrics
                if m.type in _SECTOR_RATING_TYPES and m.status == "positive"
            )
            # Neutral = in line with peers, HALF credit — the same rule the Financials
            # tab's own rating uses (health_check_service Phase 5). Counting only strict
            # passes made four in-line ratios score the same pass_rating 1 as four
            # failures, so one company read "Mix" on the tab and 2/5 in its report.
            neutrals = sum(
                1 for m in health.metrics
                if m.type in _SECTOR_RATING_TYPES and m.status == "neutral"
            )
            total_sector = sum(
                1 for m in health.metrics if m.type in _SECTOR_RATING_TYPES
            )
            if total_sector > 0:
                ratio = (positives + 0.5 * neutrals) / total_sector
                if ratio >= 1.0:
                    pass_rating = 5
                elif ratio >= 0.75:
                    pass_rating = 4
                elif ratio >= 0.5:
                    pass_rating = 3
                elif ratio >= 0.25:
                    pass_rating = 2
                else:
                    pass_rating = 1
        else:
            # Fallback path ran → derive pass_rating from the 4 sector-comparable
            # ratios we computed locally. Previously pass_rating stayed the constant
            # 3, so a leveraged/illiquid company's D/E, CR, IC, QR did not move the
            # overall Financial Health rating at all (it was driven by Altman Z alone).
            # D/E's score as its row shows it (`de_score`: the negative-equity row's 2
            # included, as the Health Check counts that row a failure).
            _fb = [
                de_score,
                _row_score("current_ratio", cr, sector_cr),
                _row_score("interest_coverage", ic, sector_ic),
                _row_score("quick_ratio", qr, sector_qr),
            ]
            _fb = [s for s in _fb if s is not None]
            if _fb:
                # A half rounds UP (`star_rating`), never Python's half-to-even.
                pass_rating = star_rating(sum(_fb) / len(_fb))

        weighted: Optional[float] = 0.4 * z_rating + 0.6 * pass_rating
        rating = star_rating(weighted)
        # Fewer than two scored rows: no card-level verdict (`_MIN_SCORED_FOR_RATING`).
        scored_rows = [
            m for m in metrics
            if m.score is not None and m.value not in (None, "", "—", "N/M")
        ]
        if len(scored_rows) < _MIN_SCORED_FOR_RATING:
            logger.info(
                "Health snapshot %s: %d scored row(s) (%s) — card rated 0 (unavailable), "
                "no weighted_score; one comparison is not a health verdict",
                ticker, len(scored_rows),
                ", ".join(m.metric_key or m.name for m in scored_rows) or "none",
            )
            weighted = None
            rating = 0

        # Also covers a health check that returned NO metrics, the case HealthCheckService
        # itself refuses to persist: the card then has nothing but the placeholder below.
        if not any(m.value not in (None, "", "—") for m in metrics):
            degraded.append("no_values")
        if not metrics:
            metrics.append(SnapshotMetricResponse(name="Financial Health", value="—"))

        # A PARTIAL build is served unrated (`rating_withheld_reasons`, 2026-12-24): the blend
        # above rated what loaded, and a missing Altman Z voted the neutral 3.
        withheld = rating_withheld_reasons(degraded)
        if withheld and (rating != 0 or weighted is not None):
            logger.info(
                "[health-rating-withheld] ticker=%s rating=%s weighted=%s reasons=%s — a "
                "partial build carries no card verdict; served unrated (rating 0, no "
                "weighted_score)",
                ticker, rating, None if weighted is None else round(weighted, 3),
                ",".join(withheld),
            )
            weighted = None
            rating = 0

        snapshot = SnapshotItemResponse(
            category="Financial Health",
            rating=rating,
            metrics=metrics,
            full_report_available=True,
            weighted_score=round(weighted, 3) if weighted is not None else None,
            # DATA age (D3, 2026-12-21): the main path copies a Health Check build that can be
            # up to 24 h old, so it carries that build's `as_of`. The fallback read FMP just
            # now, so it carries the build time.
            computed_at=(
                snapshot_data_time(
                    getattr(health, "as_of", None), ticker=ticker, card="health",
                )
                if health is not None
                else snapshot_build_time()
            ),
        )
        # For the getter's 24h row (`_take_build_stamp`); keyed like its cache key.
        _note_build_stamp(f"health_snapshot:{ticker}", snapshot, next_earnings)
        return snapshot, degraded


# ── Singleton ─────────────────────────────────────────────────────

_service: Optional[HealthSnapshotService] = None


def get_health_snapshot_service() -> HealthSnapshotService:
    global _service
    if _service is None:
        _service = HealthSnapshotService()
    return _service
