"""
Insiders & Ownership Snapshot service — reuses the existing HoldersService
(Holders tab) to extract shareholder breakdown and smart money flow signals.

Metrics displayed:
  1. Institutional Ownership %
  2. Insider Ownership %
  3. Insider Activity (12M net flow)
  4. Institutional Activity (12M net flow)
  5. Public & Other %

Rating (1-5) based on insider/institutional activity signals:
  insider buying = bullish signal.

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
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Tuple

from app.database import get_supabase
from app.services.company_shares_service import get_company_shares_service
from app.utils.inflight import fail_shared_future
from app.utils.snapshot_rating import star_rating
from app.utils.snapshot_stamp import snapshot_data_time
from app.schemas.stock_overview import (
    SnapshotItemResponse,
    SnapshotMetricResponse,
    with_cached_build_time,
)

logger = logging.getLogger(__name__)

# ── In-memory cache ───────────────────────────────────────────────
_cache: Dict[str, Tuple[float, Any]] = {}
_CACHE_TTL = 300  # 5 minutes

#: Stamped into `snapshot_cache.response_json` (same idiom as `valuation_snapshot_service`).
#: A row without the current value is refused on read and recomputed, so a change in how
#: a stored value is COMPUTED reaches users on the next read rather than 24h later.
#:
#: 1 → pre-versioning rows (no key; they never match — the intent).
#: 2 → the Institutional Ownership metric honours the Holders tab's plausibility gate
#:     (`institutions_unknown` → "—", and the rating no longer scores an unknown as
#:     "<10%"). Rows written before this can still carry AAPL's laundered "100.0%".
#: 3 → the insider flow it summarises was rebuilt (2026-10-03): "Ordinary Shares" filers
#:     (NYAX) read "Neutral" with no insider trades, other issuers' rows counted (BRK-B),
#:     Form 4/A amendments double-counted.
#: 4 → (2026-10-08, the 1.01 release) a Form 4/A now supersedes only the lines of ITS OWN share
#:     class or series (`_insider_common` keeps "Series A" / "Series C" apart), so the insider
#:     flow of a Series-class issuer (FWONA/FWONK, LBRDA/LBRDK) can change; the Holders payload
#:     moved to v5 for the same rows, and this card must not keep the old flow for 24 h beside it.
#: 5 → (2026-11-05) the insider flow values a Form 4 row with no price at the trade-date close
#:     and states Class A and Class B in one unit, so its dollars can change (Holders v7).
#: 6 → (2026-12-21, Overview deep check; Holders v9) an UNKNOWN insider stake (no usable float
#:     row: `insiders_unknown`) prints "—" for Insider Ownership and Public & Other and votes a
#:     neutral 3 — a v5 row scored it the worst case "0% insiders" and printed a Public & Other
#:     that absorbed the insiders' real stake; fewer than two measured factors → rating 0
#:     (a v5 row read "Soft" 2/5 over four "—" rows); stars round a half UP (`star_rating`).
#: 7 → (2026-12-31, Holders v12) a float row that cannot be right leaves the insider stake
#:     unknown: BRK-B printed "99.9%" insiders, NuScale's was a share of an old share count.
#: 8 → (2026-12-31, Holders v13) the institutions' percentage is a share of the company's own
#:     count: Tesla printed 51.9% for 42.5%, NuScale "—" for 60.6%.
#: 9 → (2027-01-01, Holders v17) the free float is counted in the same shares as the company: Mizuho
#:     printed "80.0%" insiders.
#: 10 → (2027-01-01, Holders v18) a parent, a state or a founder is not free float: NetEase printed
#:     "0.0%" insiders, its founder has 45%.
_SNAPSHOT_PAYLOAD_VERSION = 10
_VERSION_KEY = "_schema_v"


# Keys whose Tier-1 entry lives SHORTER than `_CACHE_TTL`: a snapshot computed from a
# stale-served holders row (`holders_service.STALE_ROW_STATUS`), kept under its OWN key
# (`_stale_key`) that only an ``allow_stale`` caller reads, and only for a minute — never
# under the shared key, in the in-flight future or in Supabase, so a strict caller (chat)
# never receives it. Kept beside `_cache` (not in its tuples) so every existing reader of
# `_cache` is unchanged.
_STALE_HOLDERS_CACHE_TTL = 60
_short_ttl: Dict[str, float] = {}


def _cache_get(key: str) -> Optional[Any]:
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, value = entry
    if time.time() - ts > _short_ttl.get(key, _CACHE_TTL):
        del _cache[key]
        _short_ttl.pop(key, None)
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
    _cache.pop(key, None)
    _cache[key] = (time.time(), value)
    if ttl is None:
        _short_ttl.pop(key, None)
    else:
        _short_ttl[key] = ttl
    if len(_cache) > _CACHE_MAX_ENTRIES:
        for _old in list(_cache.keys())[: len(_cache) - _CACHE_MAX_ENTRIES]:
            _cache.pop(_old, None)
            _short_ttl.pop(_old, None)


# ── In-flight deduplication ───────────────────────────────────────
_inflight: Dict[str, asyncio.Future] = {}

#: `holders_service.STALE_ROW_STATUS`, repeated here so this module keeps importing holders
#: lazily (pinned equal by tests/test_stale_while_revalidate.py).
_STALE_HOLDERS = "stale_row"


def _stale_key(ticker: str) -> str:
    """The Tier-1 key of a snapshot computed from a stale-served holders row."""
    return f"ownership_snapshot_stale:{ticker}"


# ── Build status, by identity ─────────────────────────────────────
# What `get_ownership_snapshot_with_status` reports for the object it hands out: ``[]`` for a
# clean build or a Supabase hit, the holders build's degraded sources for a degraded one, and
# ``[_STALE_HOLDERS]`` for one computed from a stale-served holders row. The overview reads it
# so a snapshot this service refused to persist never rides a cached / device-kept overview
# (review 2026-12-03). Keyed by cache key, recorded for exactly one object (identity), as the
# other snapshot services do; a served object with no record reports `_STATUS_UNKNOWN`.
_STATUS_UNKNOWN = "status_unknown"
_status_by_key: Dict[str, Tuple[Any, List[str]]] = {}
_STATUS_MAX_ENTRIES = 1024


def _note_status(key: str, value: Any, status: List[str]) -> None:
    _status_by_key.pop(key, None)
    _status_by_key[key] = (value, list(status))
    if len(_status_by_key) > _STATUS_MAX_ENTRIES:
        for _old in list(_status_by_key.keys())[: len(_status_by_key) - _STATUS_MAX_ENTRIES]:
            _status_by_key.pop(_old, None)


def _status_of(key: str, value: Any) -> Optional[List[str]]:
    entry = _status_by_key.get(key)
    if entry is None or entry[0] is not value:
        return None
    return list(entry[1])


# ── Ticker validation ────────────────────────────────────────────
_TICKER_RE = re.compile(r"^[A-Z]{1,5}(-[A-Z]{1,2})?$")


def _validate_ticker(ticker: str) -> str:
    ticker = ticker.upper().strip()
    if not _TICKER_RE.match(ticker):
        raise ValueError(f"Invalid ticker symbol: {ticker!r}")
    return ticker


# ── Helpers ──────────────────────────────────────────────────────

#: Fewer MEASURED factors than this → rating 0 ("unavailable", "--" on every iOS build), the
#: rule health's `_MIN_SCORED_FOR_RATING` applies (2026-12-21). Of the four factors (insider
#: %, institutional %, insider activity, institutional activity) each unknown one votes a
#: neutral 3, so a card with one or none measured read a made-up verdict — "Soft" 2/5 over
#: four "—" rows.
_MIN_MEASURED_FOR_RATING = 2


def _fmt_pct(val: Optional[float]) -> str:
    """Format ownership percentage."""
    if val is None or val == 0:
        return "—"
    return f"{val:.1f}%"


def _fmt_usd_flow(
    net_flow_millions: float, is_positive: bool, estimated: bool = False,
) -> str:
    """Format a net flow denominated in MILLIONS OF DOLLARS.

    Used for the insider row, whose VERDICT is dollar-denominated so it agrees with
    TickerReportView (see `SmartMoneyFlowSummarySchema.net_flow_usd_millions`). The
    Holders chart BARS remain share-denominated; only this figure and the badge move.
    `estimated` (a trade in it is valued at its close) prints "~", as the report does.
    """
    if not math.isfinite(net_flow_millions):
        return "—"
    mag = abs(net_flow_millions)
    if mag == 0:
        return "Neutral"
    if mag >= 1_000:
        formatted = f"${mag / 1_000:.2f}B"
    elif mag >= 1:
        formatted = f"${mag:.2f}M"
    elif mag >= 0.001:
        formatted = f"${mag * 1_000:.0f}K"
    else:
        formatted = f"${mag * 1_000_000:.0f}"
    label = "Net Buy" if is_positive else "Net Sell"
    return f"{label} {'~' if estimated else ''}{formatted}"


def _fmt_share_flow(net_flow_millions: float, is_positive: bool) -> str:
    """Format a smart-money net flow that is denominated in MILLIONS OF SHARES.

    Both ``insider_data.summary`` and ``hedge_funds_data.summary`` on the Holders
    response carry share counts, not dollars: ``_build_insider_smart_money`` and
    ``_build_hedge_fund_smart_money`` sum ``securitiesTransacted`` /
    ``numberOf13FsharesChange`` divided by 1e6 (see ``_HFQ_SHARES_FLOOR``).

    The previous implementation treated the value as raw DOLLARS, which was wrong
    twice over: the unit ("$" on a share count) and the scale (a 2.5-million-share
    net buy arrives as ``2.5`` and fell into the ``else`` branch as "Net Buy $2").
    Every real ticker rendered "$0"–"$900" on the Overview card while the Holders
    tab showed "+2.50M shares" for the same quantity.

    Mirrors the iOS ``SmartMoneyFlowSummary.formattedNetFlow`` ``.shares`` branch
    so the Overview snapshot and the Holders tab read identically.
    """
    if not math.isfinite(net_flow_millions):
        return "—"
    mag = abs(net_flow_millions)
    if mag == 0:
        return "Neutral"
    if mag >= 1_000:
        formatted = f"{mag / 1_000:.2f}B shares"
    elif mag >= 1:
        formatted = f"{mag:.2f}M shares"
    else:
        formatted = f"{mag * 1_000:.0f}K shares"
    label = "Net Buy" if is_positive else "Net Sell"
    return f"{label} {formatted}"


# ── Service ───────────────────────────────────────────────────────

class OwnershipSnapshotService:
    def __init__(self):
        self.supabase = get_supabase()

    async def get_ownership_snapshot(
        self, ticker: str, *, allow_stale: bool = False,
    ) -> SnapshotItemResponse:
        """Public entry point with two-tier caching and in-flight dedup.

        ``allow_stale`` (the overview's ownership leg ONLY): after a strict Tier-2 miss, ask
        holders for a stale-served row (`holders_service` SWR) rather than wait on a full
        holders rebuild. A snapshot computed from such a row lives one minute under its OWN
        key (`_stale_key`), is never persisted and never resolves the shared in-flight
        future — every other caller (chat's ownership tool) keeps the strict path."""
        snapshot, _status = await self.get_ownership_snapshot_with_status(
            ticker, allow_stale=allow_stale,
        )
        return snapshot

    async def get_ownership_snapshot_with_status(
        self, ticker: str, *, allow_stale: bool = False,
    ) -> Tuple[SnapshotItemResponse, List[str]]:
        """`get_ownership_snapshot` plus the status of the object handed out: ``[]`` (a clean
        build or a Supabase hit), the holders build's degraded sources, ``["stale_row"]`` for
        a snapshot computed from a stale-served holders row, or ``["status_unknown"]`` (fail
        closed) for a Tier-1 value with no record."""
        ticker = _validate_ticker(ticker)
        cache_key = f"ownership_snapshot:{ticker}" + get_company_shares_service().count_key(ticker)

        # ── Tier 1: in-memory cache ──
        cached = _cache_get(cache_key)
        if cached is not None:
            logger.info(f"Ownership snapshot in-memory HIT for {ticker}")
            return cached, self._recorded_status(cache_key, cached, ticker)
        if allow_stale:
            stale_key = _stale_key(ticker)
            stale_cached = _cache_get(stale_key)
            if stale_cached is not None:
                logger.info(f"Ownership snapshot stale in-memory HIT for {ticker}")
                status = _status_of(stale_key, stale_cached)
                return stale_cached, status if status is not None else [_STALE_HOLDERS]

        # ── Tier 2: Supabase cache ──
        db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker)
        if db_cached is not None:
            logger.info(f"Ownership snapshot Supabase HIT for {ticker}")
            _cache_set(cache_key, db_cached)
            _note_status(cache_key, db_cached, [])
            return db_cached, []

        # ── Stale-while-revalidate (opt-in) ──
        if allow_stale:
            result, holders_degraded = await self._compute_with_status(ticker, allow_stale=True)
            if _STALE_HOLDERS in holders_degraded:
                logger.info(
                    "Ownership snapshot NOT persisted for %s — computed from a stale-served "
                    "holders row (rebuilding in the background); in memory for %ds under "
                    "its own key", ticker, _STALE_HOLDERS_CACHE_TTL,
                )
                _cache_set(_stale_key(ticker), result, ttl=_STALE_HOLDERS_CACHE_TTL)
                _note_status(_stale_key(ticker), result, holders_degraded)
                return result, list(holders_degraded)
            # Holders handed back a real build (now in its own Tier 1): take the strict path,
            # which reads it from there and persists only a complete one.

        # ── In-flight deduplication ──
        if cache_key in _inflight:
            logger.info(f"Ownership snapshot in-flight JOIN for {ticker}")
            joined = await asyncio.shield(_inflight[cache_key])
            # The leader notes the status BEFORE resolving the future.
            return joined, self._recorded_status(cache_key, joined, ticker)

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[cache_key] = future

        try:
            logger.info(f"Ownership snapshot cache MISS for {ticker} — computing")
            result, holders_degraded = await self._compute_with_status(ticker)

            # Only a COMPLETE holders build may be pinned for 24h. A degraded one (an FMP
            # source failed — e.g. the insider fetch, whose failure used to read as "no
            # insider activity") is served from the 5-minute tier only, so the next read
            # recomputes from a fresh build, the same rule holders applies to itself.
            # (This leader asks holders STRICTLY, so a stale-served row never reaches it.)
            if holders_degraded:
                logger.warning(
                    "Ownership snapshot NOT persisted for %s — holders build degraded (%s)",
                    ticker, ", ".join(holders_degraded),
                )
            else:
                asyncio.get_running_loop().run_in_executor(
                    None, self._upsert_supabase_cache, ticker, result,
                )

            _cache_set(cache_key, result)
            _note_status(cache_key, result, holders_degraded)
            if not future.done():
                future.set_result(result)
            return result, list(holders_degraded)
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

    async def peek_ownership_snapshot_with_status(
        self, ticker: str,
    ) -> Optional[Tuple[SnapshotItemResponse, List[str]]]:
        """CACHE-ONLY read on the STRICT key: the in-memory tier, then the Supabase tier —
        never a build, never an FMP call, never an in-flight join, and never the one-minute
        stale-served key (`_stale_key`, the overview's opt-in only). ``None`` on a miss. Same
        keys, TTLs and status notes as `get_ownership_snapshot_with_status` without
        ``allow_stale`` (a Supabase hit is promoted to the memory tier and noted clean,
        exactly as there); a memory value with no recorded status reports
        ``["status_unknown"]``. For a caller that must rate what is already known without
        starting work — the portfolio Snapshots radar
        (`portfolio_insights_service.compute_quality_for_portfolio`). Mirrors
        `growth_snapshot_service.peek_growth_snapshot_with_status`.
        A failed Supabase read RAISES (logged), never reads as a miss: a caller that never
        builds (the weekly digest) counts it Not known, never Not rated."""
        ticker = _validate_ticker(ticker)
        cache_key = f"ownership_snapshot:{ticker}" + get_company_shares_service().count_key(ticker)
        cached = _cache_get(cache_key)
        if cached is not None:
            status = _status_of(cache_key, cached)
            return cached, (status if status is not None else [_STATUS_UNKNOWN])
        db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker,
                                            raise_errors=True)
        if db_cached is None:
            return None
        logger.info(f"Ownership snapshot Supabase HIT (peek) for {ticker}")
        _cache_set(cache_key, db_cached)
        # Only complete builds are persisted, so a Tier-2 row is clean by construction.
        _note_status(cache_key, db_cached, [])
        return db_cached, []

    @staticmethod
    def _recorded_status(key: str, value: Any, ticker: str) -> List[str]:
        status = _status_of(key, value)
        if status is None:
            logger.warning(
                "Ownership snapshot status UNKNOWN for %s — reporting it degraded so it is "
                "not kept in a long-lived cache", ticker,
            )
            return [_STATUS_UNKNOWN]
        return status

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
                .eq("category", "Insiders & Ownership")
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
                logger.info(f"Ownership snapshot Supabase STALE (age={age}) for {ticker}")
                return None

            json_data = dict(entry["response_json"] or {})
            version = json_data.pop(_VERSION_KEY, 1)
            if version != _SNAPSHOT_PAYLOAD_VERSION:
                # Written before the institutional-percent plausibility gate; this row
                # can still carry AAPL's laundered "100.0%" for a day after the fix.
                logger.info(
                    "Ownership snapshot payload v%s != v%s for %s — rebuilding",
                    version, _SNAPSHOT_PAYLOAD_VERSION, ticker,
                )
                return None
            # A row from before `computed_at` existed: its build time is its cached_at.
            return SnapshotItemResponse(**with_cached_build_time(json_data, cached_at))

        except Exception as e:
            logger.warning(f"Ownership snapshot cache check failed for {ticker}: {e}")
            if raise_errors:
                raise
            return None

    def _upsert_supabase_cache(self, ticker: str, result: SnapshotItemResponse) -> None:
        try:
            self.supabase.table("snapshot_cache").upsert(
                {
                    "ticker": ticker,
                    "category": "Insiders & Ownership",
                    "response_json": {
                        **result.model_dump(),
                        _VERSION_KEY: _SNAPSHOT_PAYLOAD_VERSION,
                    },
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="ticker,category",
            ).execute()
        except Exception as e:
            logger.warning(f"Ownership snapshot upsert failed for {ticker}: {e}")

    # ── Core computation ──────────────────────────────────────────

    async def _compute_with_status(
        self, ticker: str, *, allow_stale: bool = False,
    ) -> Tuple[SnapshotItemResponse, List[str]]:
        """The snapshot plus the holders build's degraded sources (``[]`` = complete;
        ``[STALE_ROW_STATUS]`` for a stale-served row, which the caller never persists).

        ``allow_stale`` only from `get_ownership_snapshot`'s opt-in branch; the strict
        leader keeps the call it always made."""
        from app.services.holders_service import INST_FLOW_UNKNOWN_REASONS, get_holders_service

        holders, degraded = await (
            get_holders_service().get_holders_with_status(ticker, allow_stale=True)
            if allow_stale
            else get_holders_service().get_holders_with_status(ticker)
        )
        # A 13F quarter lost to a transient failure (or withheld by a failed split lookup)
        # reads as zero in the 2-year net: the Institutional Activity figure is then unknown,
        # not a measurement (the build is degraded, so this card is served, never stored).
        inst_flow_unknown = any(str(r) in INST_FLOW_UNKNOWN_REASONS for r in degraded)
        return self._compute_from_holders(
            holders, inst_flow_unknown=inst_flow_unknown,
        ), degraded

    async def _compute(self, ticker: str) -> SnapshotItemResponse:
        """Reuse HoldersService (Holders tab) to get exact same data the user sees."""
        from app.services.holders_service import get_holders_service

        holders = await get_holders_service().get_holders(ticker)
        return self._compute_from_holders(holders)

    def _compute_from_holders(
        self, holders: Any, *, inst_flow_unknown: bool = False,
    ) -> SnapshotItemResponse:
        """The card from one holders build. ``inst_flow_unknown``: the build's 2-year
        institutional flow lost a quarter (`holders_service.INST_FLOW_UNKNOWN_REASONS`) —
        the row prints "—" and the factor is not measured. ``computed_at`` is the holders
        build's own ``as_of`` on every path (`snapshot_data_time`)."""

        # Extract shareholder breakdown. An UNKNOWN institutional figure (implausible
        # 13F aggregate, no plausible fallback) arrives as 0.0 + `institutions_unknown`;
        # `_fmt_pct(0)` already renders "—", and the rating must not score it as "<10%".
        # An UNKNOWN insider stake (no usable shares-float row) arrives as 0.0 +
        # `insiders_unknown` (2026-12-21): "—", scored neutral — never the worst case "0%
        # insiders" — and Public & Other is unknown with it (100 − 0 − institutions would
        # count the insiders' real stake as public).
        breakdown = holders.shareholder_breakdown
        institutions_unknown = bool(getattr(breakdown, "institutions_unknown", False))
        insiders_unknown = getattr(breakdown, "insiders_unknown", False) is True
        inst_pct = None if institutions_unknown else breakdown.institutions_percent
        insider_pct = None if insiders_unknown else breakdown.insiders_percent
        public_pct = (
            None if (institutions_unknown or insiders_unknown)
            else breakdown.public_other_percent
        )

        # Extract smart money flow summaries
        insider_summary = holders.insider_data.summary
        # `hedge_funds_data` = FMP 13F institutional ownership (UI label
        # "Institutions"); hence the `inst_summary` name here.
        inst_summary = holders.hedge_funds_data.summary

        insider_flow = insider_summary.total_net_flow
        insider_positive = insider_summary.is_positive
        # The insider fetch FAILED for this holders build: its zeros are a placeholder.
        # Show "—" and score the factor as no-signal, never "Neutral" as a measurement.
        insider_unavailable = getattr(holders.insider_data, "unavailable", None) is True
        # The insider VERDICT is dollar-denominated when the Holders service supplies it
        # (it does for the Insider tab), so that this card, the Holders badge and
        # TickerReportView cannot state opposite conclusions for one ticker. `is_positive`
        # upstream is already derived from this same dollar net. Falls back to the share
        # figure when absent, so nothing breaks if the field is ever missing.
        insider_usd = getattr(insider_summary, "net_flow_usd_millions", None)
        insider_usd = insider_usd if isinstance(insider_usd, (int, float)) else None
        inst_flow = inst_summary.total_net_flow
        inst_positive = inst_summary.is_positive

        # Build metrics
        metrics = [
            SnapshotMetricResponse(
                name="Institutional Ownership",
                value=_fmt_pct(inst_pct),
            ),
            SnapshotMetricResponse(
                name="Insider Ownership",
                value=_fmt_pct(insider_pct),
            ),
            SnapshotMetricResponse(
                name="Insider Activity (12M)",
                value=(
                    "—" if insider_unavailable
                    else _fmt_usd_flow(
                        insider_usd, insider_positive,
                        getattr(insider_summary, "usd_estimated", None) is True,
                    )
                    if insider_usd is not None
                    else _fmt_share_flow(insider_flow, insider_positive)
                ),
            ),
            SnapshotMetricResponse(
                # Label the REAL window. `hedge_funds_data.summary` spans 8
                # quarters (period_description == "2-Year"); the bare
                # "Institutional Activity" read as if it matched the 12M insider
                # row above it.
                name="Institutional Activity (2Y)",
                value=(
                    "—" if inst_flow_unknown else _fmt_share_flow(inst_flow, inst_positive)
                ),
            ),
            SnapshotMetricResponse(
                name="Public & Other",
                value=_fmt_pct(public_pct),
            ),
        ]

        # A factor is MEASURED when its row prints a value: a known, non-zero ownership
        # percent (a 0 prints "—" too), an insider fetch that answered, a 2-year flow with
        # no lost quarter. Fewer than `_MIN_MEASURED_FOR_RATING` → no verdict.
        measured = sum((
            insider_pct is not None and insider_pct > 0,
            inst_pct is not None and inst_pct > 0,
            not insider_unavailable,
            not inst_flow_unknown,
        ))
        if measured < _MIN_MEASURED_FOR_RATING:
            logger.info(
                "Ownership snapshot for %s: %d of 4 factors measured (insider %% %s, "
                "institutional %% %s, insider activity %s, institutional activity %s) — "
                "rating unavailable (0)",
                getattr(holders, "symbol", None) or "?", measured,
                "unknown" if insider_pct is None else insider_pct,
                "unknown" if inst_pct is None else inst_pct,
                "unavailable" if insider_unavailable else "measured",
                "unknown" if inst_flow_unknown else "measured",
            )
            rating = 0
        else:
            # Weighted rating across 4 factors; an unmeasured one votes a neutral 3.
            rating = self._compute_rating(
                insider_pct, inst_pct,
                0.0 if insider_unavailable else insider_flow, insider_positive,
                0.0 if inst_flow_unknown else inst_flow, inst_positive,
                insider_usd_millions=0.0 if insider_unavailable else insider_usd,
            )

        return SnapshotItemResponse(
            category="Insiders & Ownership",
            rating=rating,
            metrics=metrics,
            full_report_available=True,
            # DATA age (D3, 2026-12-21): the holders build's own `as_of` on EVERY path, never
            # "now". A strict hit can be up to 24 h old and a stale-served row up to 72 h, and
            # the card's "Updated on" must not call either one today's (review 2026-12-03 did
            # this for the stale path only).
            computed_at=snapshot_data_time(
                getattr(holders, "as_of", None),
                ticker=getattr(holders, "symbol", None) or "?", card="ownership",
            ),
        )

    def _compute_rating(
        self,
        insider_pct: Optional[float],
        inst_pct: Optional[float],
        insider_flow: float,
        insider_positive: bool,
        inst_flow: float,
        inst_positive: bool,
        insider_usd_millions: Optional[float] = None,
    ) -> int:
        """
        Weighted rating across 4 factors:
          - Insider Ownership level (25%)
          - Institutional Ownership level (15%)
          - Insider Activity / net flow (40%) — strongest signal
          - Institutional Activity / net flow (20%)
        """
        # 1. Insider Ownership score (25%)
        #    1-5% ideal (skin in the game), 0% bad, >30% risky. None = the stake is
        #    UNKNOWN (no usable shares-float row): neutral, as an unknown institutional %
        #    is — never the worst case "0%".
        if insider_pct is None:
            s_insider_own = 3
        elif insider_pct <= 0:
            s_insider_own = 1
        elif insider_pct < 1:
            s_insider_own = 2
        elif insider_pct <= 10:
            s_insider_own = 5  # sweet spot
        elif insider_pct <= 20:
            s_insider_own = 4
        elif insider_pct <= 30:
            s_insider_own = 3
        else:
            s_insider_own = 2  # too concentrated

        # 2. Institutional Ownership score (15%)
        #    40-80% healthy, <20% low confidence, >90% crowded. None = the figure is
        #    UNKNOWN (implausible 13F aggregate): neutral, not "<10%".
        if inst_pct is None:
            s_inst_own = 3
        elif inst_pct < 10:
            s_inst_own = 1
        elif inst_pct < 20:
            s_inst_own = 2
        elif inst_pct < 40:
            s_inst_own = 3
        elif inst_pct <= 80:
            s_inst_own = 5  # sweet spot
        elif inst_pct <= 90:
            s_inst_own = 3
        else:
            s_inst_own = 2  # crowded

        # 3. Insider Activity score (40%) — strongest signal
        #    Net buying = very bullish, net selling = could be routine or bearish.
        #
        #    UNITS: `insider_flow` is MILLIONS OF SHARES (Form 4
        #    `securitiesTransacted` / 1e6), not dollars. The old thresholds
        #    (10_000_000 / 50_000_000) were dollar-scale, so a real 2.5M-share
        #    net sale arrived as 2.5 and could never clear them — the whole
        #    40%-weight factor was pinned to 4 (any buying) or 3 (any selling)
        #    on every ticker in the app. Tiers below are share counts.
        #    Judged on DOLLARS when available, so the magnitude and the direction come
        #    from the SAME unit. `insider_positive` is now dollar-derived upstream, so
        #    pairing it with a share magnitude would score a company by one unit's
        #    direction and another's size. Share tiers are kept as the fallback for a
        #    payload without the dollar net.
        if insider_usd_millions is not None:
            abs_insider = abs(insider_usd_millions)
            if abs_insider == 0:
                s_insider_act = 3  # no activity = neutral
            elif insider_positive:
                s_insider_act = 5 if abs_insider >= 1.0 else 4   # $1M+ = meaningful
            else:
                if abs_insider >= 25.0:
                    s_insider_act = 1  # heavy selling ($25M+)
                elif abs_insider >= 2.0:
                    s_insider_act = 2  # notable selling ($2M+)
                else:
                    s_insider_act = 3  # minor selling (likely routine)
        else:
            abs_insider = abs(insider_flow)
            if abs_insider == 0:
                s_insider_act = 3  # no activity = neutral
            elif insider_positive:
                # Buying — scale by magnitude
                if abs_insider >= 0.1:
                    s_insider_act = 5  # meaningful buying (100K+ shares)
                else:
                    s_insider_act = 4  # token buying
            else:
                # Selling — scale by magnitude
                if abs_insider >= 5.0:
                    s_insider_act = 1  # heavy selling (5M+ shares)
                elif abs_insider >= 0.5:
                    s_insider_act = 2  # notable selling (500K+ shares)
                else:
                    s_insider_act = 3  # minor selling (likely routine)

        # 4. Institutional Activity score (20%) — also MILLIONS OF SHARES, over
        #    8 quarters. Same dead-threshold bug as above (1_000_000_000 could
        #    never be reached by a share count in millions).
        abs_inst = abs(inst_flow)
        if abs_inst == 0:
            s_inst_act = 3  # neutral
        elif inst_positive:
            s_inst_act = 5 if abs_inst >= 10.0 else 4  # 10M+ net shares added
        else:
            s_inst_act = 1 if abs_inst >= 10.0 else 2

        # Weighted average
        weighted = (
            s_insider_own * 0.25
            + s_inst_own * 0.15
            + s_insider_act * 0.40
            + s_inst_act * 0.20
        )
        # A half rounds UP (`star_rating`), never Python's half-to-even.
        return star_rating(weighted)


# ── Singleton ─────────────────────────────────────────────────────

_service: Optional[OwnershipSnapshotService] = None


def get_ownership_snapshot_service() -> OwnershipSnapshotService:
    global _service
    if _service is None:
        _service = OwnershipSnapshotService()
    return _service
