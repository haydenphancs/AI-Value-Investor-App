#!/usr/bin/env python3
"""
Whale Data Hydration Engine
============================
Pre-computes all whale profiles so the API serves instant, fully-populated
payloads to the WhaleProfileView screen.

Pipeline per whale:
  1. Fetch raw data from FMP (13F or Congressional)
  2. Build holdings, diff quarters for trades, compute sectors
  3. Enrich holdings with company logos (batch FMP profiles)
  4. Calculate change_percent (current vs previous allocation)
  5. Fill sector data for politicians (from company profiles)
  6. Generate AI behavior + sentiment summaries via Gemini
  7. Persist to whale_filing_snapshots + denormalized tables

Usage:
    cd backend
    python -m scripts.hydrate_whales              # All whales
    python -m scripts.hydrate_whales --whale-id X # Single whale
    python -m scripts.hydrate_whales --force       # Skip hash dedup
    python -m scripts.hydrate_whales --dry-run     # No DB writes
    python -m scripts.hydrate_whales --rederive-13f [--period 2025-Q4] [--whale-id X] [--dry-run]
                                                   # OLDER stored 13F quarters, by hand only
"""

import asyncio
import argparse
import json
import logging
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Set, Any, Awaitable, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

# Ensure backend app package is importable
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.config import settings  # noqa: E402
from app.database import get_supabase  # noqa: E402
from app.utils.supabase_async import sb_exec  # noqa: E402
from app.utils.supabase_errors import (  # noqa: E402
    is_transient_supabase_error,
    retry_idempotent_sync,
)
from app.integrations.fmp import (  # noqa: E402
    FMPClient,
    FMPPartialPageException,
    get_fmp_client,
)
from app.integrations.gemini import GeminiClient  # noqa: E402
from app.services.whale_service import (  # noqa: E402
    _quarter_end_date,
    # Byte-identical clones lived here; the quarter selection is shared by BOTH 13F
    # writers (`_whale_common.select_13f_comparison`, imported below), and they upsert the
    # same `whale_trade_groups` row — so a one-sided fix would have made them pick
    # DIFFERENT quarters for one whale and flip-flop the profile.
    _noop_list,
    # The SIGNED formatter, imported not re-implemented. The local copy here had no
    # unit roll-up (so $999,999,999 rendered "+$1000.0M" while the very same figure
    # rendered "+$1.00B" one screen away, via the service) and derived its sign from
    # `action == "BOUGHT"`, which stamps a MINUS on any value that is not exactly that
    # string. Both defects were already fixed on the service copy.
    _format_amount,
    # `_finite_float`, NOT bare `float()`: `float("NaN")` SUCCEEDS, NaN is truthy so
    # `or 0` does not catch it, and `int(float("nan"))` raises ValueError — which
    # aborts the whole whale's hydration and, because `raw_hash` never advances,
    # repeats on every run until FMP fixes the row.
    _finite_float,
    # The 13F stale-trade prune: ONE implementation for both writers, keyed exactly like
    # the `whale_trades` upsert conflict target.
    _prune_stale_13f_trades,
    stored_13f_card_names,
    # …and its whole-group twin, for a quarter whose derivation writes no group.
    _clear_13f_trade_group,
    # One writer per whale at a time, shared with the live profile build.
    whale_write_lock,
    _whale_trade_row,
)
from app.services._whale_congress import (  # noqa: E402
    MAX_HOLDINGS as CONGRESS_MAX_HOLDINGS,
    apply_congress_sync,
    build_congress_book,
    pin_to_stored_dates,
    plan_congress_sync,
    read_stored_filings,
    trade_kinds,
)
from app.services.corporate_actions_service import corporate_actions_source  # noqa: E402
# The 13F split block is CALLED, never re-implemented: the same helper
# `whale_service._process_13f_path` and the Trillion-Dollar Club builder run. This
# script carried its own inline copy until 2026-09-24, and a second copy of this logic is
# what let the 13F diff paths drift apart in the first place (`_whale_common`).
from app.services.thirteen_f_splits import (  # noqa: E402
    NIGHTLY_SPLIT_LOOKUP_CAP,
    SPLIT_RETRY_DAYS,
    split_retries_over,
    resolve_13f_split_adjustments,
)
# The 13F diff, and every sentence said about it: one implementation for both writers.
from app.services._whale_13f_diff import (  # noqa: E402
    STORED_TRADES,
    align_13f_symbols,
    apply_company_names,
    diff_13f_quarters,
    log_unnamed_13f_value,
    no_trade_is_proven,
    disclosed_side,
    rule_based_sentiment,
    side_counts,
    readable_13f_book,
    take_flows,
    trade_phrases,
    traded_behavior,
)
from app.services._whale_common import (  # noqa: E402
    CONGRESS_MAX_GROUPS,
    congressional_raw_hash,
    parse_congress_amount_bounds,
    sum_amount_bounds,
    format_amount_range,
    snapshot_db_row,
    format_amount_short,
    thirteen_f_dates_row_quarter,
    thirteen_f_holdings,
    thirteen_f_raw_hash,
    thirteen_f_share_rows,
    full_book_13f_dates,
    select_13f_comparison,
    unconfirmed_sector,
    uncompared_13f_behavior,
    uncompared_13f_sentiment,
    # The sector donut: the SHARE holdings' company-profile sectors (v5, 2026-12-10).
    SECTOR_OTHER,
    SECTOR_UNRESOLVED_MAX_PCT,
    has_fund_flags,
    profile_sector,
    sector_classify_prefix,
    sectors_from_holdings,
    top_named_sectors,
    carried_sector_map,
    stamp_holding_sectors,
    AnnualReturn,
    THIRTEEN_F_FIRST_FULL_BOOK,
    annual_return_13f,
    thirteen_f_predecessor,
    compute_ticker_cagr,
    return_label_for,
    risk_profile_13f,
    unavailable_return_label,
    RETURN_UNAVAILABLE,
    RETURN_INSUFFICIENT,
)
from app.services.agents.persona_config import _IDENTITY_RULE  # noqa: E402
from app.log_redaction import SecretRedactingFilter  # noqa: E402

logger = logging.getLogger("hydrate_whales")

# ── Rate-Limit Controls ──────────────────────────────────────────────

FMP_SEMAPHORE = asyncio.Semaphore(5)


class _ThrottledCorporateActions:
    """The corporate-actions seam with every call AWAITED under the caller's throttle.

    `resolve_13f_split_adjustments` fans out two calls per split suspect (up to
    2 × NIGHTLY_SPLIT_LOOKUP_CAP per whale), each a pair of price-series fetches on a cold cache.
    The request path runs that unthrottled; this sweep walks EVERY whale and has always
    bounded it with `FMP_SEMAPHORE`, like its other FMP reads — so it hands the shared
    helper this wrapper rather than the bare seam.

    The inner call is made EAGERLY and only its await is throttled — exactly what the
    inline `_throttled(actions.get_split_rows(...))` did — so a seam that raises on the
    call itself still lands in the helper's batch-level fail-closed arm.
    """

    __slots__ = ("_inner", "_throttle")

    def __init__(self, inner: Any, throttle: Callable[[Awaitable[Any]], Awaitable[Any]]):
        self._inner = inner
        self._throttle = throttle

    def get_split_rows(self, *args: Any, **kwargs: Any) -> Awaitable[Any]:
        return self._throttle(self._inner.get_split_rows(*args, **kwargs))

    def has_unclassified_adjustment(self, *args: Any, **kwargs: Any) -> Awaitable[Any]:
        return self._throttle(self._inner.has_unclassified_adjustment(*args, **kwargs))


# `YYYY-MM-DD` and `YYYY-Qn`. The second is deliberately strict so a congressional
# snapshot's `YYYY-MM` period can never be mistaken for a 13F quarter.
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_QUARTER_PERIOD_RE = re.compile(r"^\d{4}-Q[1-4]$")

# Restored: both of these were swept up by the block deletion that moved the congressional
# hashing helpers into `app/services/_whale_common.py`. They sat on the two lines
# immediately after the moved block, so the deletion range simply ran too far — and NOTHING
# caught it, because both are used only inside functions, where an undefined global is a
# RUNTIME NameError rather than an import-time failure. `FMP_BATCH_SIZE` reached production
# and is in Sentry ("Politician hydration failed for Gilbert Cisneros"); `GEMINI_SEMAPHORE`
# is the same bug on a path that had not run yet.
GEMINI_SEMAPHORE = asyncio.Semaphore(3)
FMP_BATCH_SIZE = 30

# SECTOR_COLORS / DEFAULT_SECTOR_COLOR come from app.services._whale_common (one source).

# Profile lookups the 13F sector donut may spend in ONE run (`_resolve_13f_sector_map`).
# A new quarter costs ~0 (the logo pass already profiled every holding); the cap matters
# on the night a derivation-version bump re-derives every fund's same-period book, whose
# logo cache is warm. A whale left short is degraded (no donut, no hash) and finishes on a
# later night from the sectors carried on its holdings.
SECTOR_PROFILE_RUN_BUDGET = 3000


#

# ── Hydration Engine ─────────────────────────────────────────────────


# Share of the roster that may fail before a sweep counts as an outage and is retried. Not
# zero: one filer with a permanently failing CIK must not cost three full sweeps a day.
SWEEP_OUTAGE_SHARE = 0.20


def sweep_outage(stats: Mapping[str, int]) -> Optional[str]:
    """Why a finished sweep must NOT count as today's run, or None when it may.

    An upstream outage leaves every whale `upstream_failed` with nothing raised, so the day
    was recorded as done and never retried. Unchanged data (everything `skipped`) is a
    success; so is an empty roster."""
    roster = int(stats.get("roster") or 0)
    failed = int(stats.get("errors") or 0) + int(stats.get("upstream_failed") or 0)
    if roster <= 0 or failed / roster <= SWEEP_OUTAGE_SHARE:
        return None
    return (
        f"{failed} of {roster} whales failed (errors={stats.get('errors', 0)}, "
        f"upstream_failed={stats.get('upstream_failed', 0)})"
    )


#: `rederive_older_13f`: the part of a book ONE unanswered split lookup may cover.
MAX_UNCHECKED_WEIGHT = 0.05


def _book_weight(raw: Any, tickers: Iterable[str]) -> float:
    """The share (0-1) of a 13F share book held in ``tickers``; a book with no value is 1.0."""
    wanted = set(tickers)
    values = {str(r.get("symbol")): _finite_float(r.get("value")) for r in thirteen_f_share_rows(raw)}
    total = sum(values.values())
    return sum(v for t, v in values.items() if t in wanted) / total if total > 0 else 1.0


class WhaleHydrator:
    """Core engine that pre-computes whale profile data."""

    def __init__(
        self,
        fmp: FMPClient,
        gemini: GeminiClient,
        force: bool = False,
        dry_run: bool = False,
    ):
        self.fmp = fmp
        self.gemini = gemini
        self.force = force
        self.dry_run = dry_run
        self.sb = get_supabase()
        # `no_data` is its own bucket. It used to fall into `skipped` alongside
        # "unchanged since last run" and "manual whale", so the one counter that could
        # reveal a filer going dormant was averaged into two benign ones.
        self.stats = {
            "processed": 0, "skipped": 0, "errors": 0, "no_data": 0,
            # Empty result that was caused by an FMP FAILURE rather than by the filer
            # genuinely having nothing. Separated because the two demand opposite
            # responses: a real empty is a dormancy hint, an outage is an alert — and
            # because only the real empty may take the ticker-only WRITE path.
            "upstream_failed": 0,
        }
        # Cache profile data across whales to avoid duplicate FMP calls
        self._profile_cache: Dict[str, Dict] = {}
        # FMP profile calls the 13F sector donut has spent this run (SECTOR_PROFILE_RUN_BUDGET).
        self._sector_profile_calls = 0

    # ── Main Entry ───────────────────────────────────────────────────

    async def run(self, whale_id: Optional[str] = None) -> Dict[str, int]:
        """Hydrate all whales or a single one by ID.

        Returns a copy of the run counters. `processed` is the number of whales that
        actually took the WRITE path — the caller records it as the run's
        `items_written`, which is the only way a consumer can distinguish "the sweep ran
        and legitimately wrote nothing" (every payload hash-stable) from "the sweep never
        ran". A returned copy, not the live dict, so a caller cannot mutate run state.
        """
        if whale_id:
            result = await sb_exec(
                self.sb.table("whales").select("*").eq("id", whale_id)
            )
        else:
            result = await sb_exec(self.sb.table("whales").select("*"))

        whales = result.data or []
        self.stats["roster"] = len(whales)
        logger.info("Starting hydration for %d whale(s)...", len(whales))

        for whale in whales:
            t0 = time.monotonic()
            try:
                await self._hydrate_one(whale)
                elapsed = time.monotonic() - t0
                logger.info(
                    "  %s — done in %.1fs", whale["name"], elapsed
                )
            except Exception as e:
                logger.error(
                    "  %s — FAILED: %s", whale["name"], e, exc_info=True
                )
                self.stats["errors"] += 1

        logger.info(
            "Hydration complete. processed=%d  skipped=%d  no_data=%d  errors=%d  "
            "upstream_failed=%d",
            self.stats["processed"],
            self.stats["skipped"],
            self.stats["no_data"],
            self.stats["errors"],
            self.stats["upstream_failed"],
        )

        return dict(self.stats)

    # ── Single Whale Pipeline ────────────────────────────────────────

    async def _hydrate_one(self, whale: Dict[str, Any]):
        whale_id = str(whale["id"])
        name = whale["name"]
        data_source = whale.get("data_source", "manual")

        logger.info("Processing: %s (source=%s)", name, data_source)

        # Snapshot BEFORE the fetch. Every FMP method swallows its exception and returns
        # [], so an empty `raw` below is ambiguous; a move in this counter is what makes
        # "upstream is down" separable from "this filer disclosed nothing".
        fmp_failures_before = getattr(self.fmp, "request_failures", 0)

        # Step 1: Route to data source
        if data_source == "13f":
            raw = await self._process_13f(whale_id, whale["cik"])
        elif data_source in ("congressional_house", "congressional_senate"):
            chamber = "house" if "house" in data_source else "senate"
            raw = await self._process_congressional(
                whale_id, whale["fmp_name"], chamber
            )
        else:
            logger.info("  Skipping manual whale: %s", name)
            self.stats["skipped"] += 1
            return

        if not raw:
            # Structured, and counted. This is the only LIVE hint that a filer may have
            # gone dormant, and it used to be an unstructured WARNING immediately
            # followed by run()'s "done in %.1fs" success line.
            #
            # ⚠️ It is NOT proof of dormancy: every FMP method swallows its exception and
            # returns [], so this fires identically for a 429, a plan downgrade and a
            # timeout. Dormancy is classified from PERSISTED data in
            # `_whale_common.compute_activity`; this counter is an operational hint only.
            if getattr(self.fmp, "request_failures", 0) > fmp_failures_before:
                # An OUTAGE, not an empty filer. Return before the ticker-only fallback
                # below: that path issues a blocking `whales` UPDATE, so on a 429 storm
                # every ticker-backed whale wrote a return computed from degraded data,
                # on every sweep, indefinitely. Counted separately from `no_data` so a
                # dormancy review is never fed an outage.
                self.stats["upstream_failed"] += 1
                logger.error(
                    "  FMP FAILED for %s (whale_id=%s data_source=%s) — %d request "
                    "failure(s) during this whale's fetch. Skipping all writes; this is "
                    "an upstream outage, NOT an empty filer and NOT dormancy.",
                    name, whale_id, data_source,
                    getattr(self.fmp, "request_failures", 0) - fmp_failures_before,
                )
                return

            self.stats["no_data"] += 1
            logger.warning(
                "  No data returned for %s (whale_id=%s data_source=%s) — upstream "
                "returned EMPTY with no request failure; NOT proof of dormancy",
                name, whale_id, data_source,
            )
            # Ticker-only fallback: if whale has an associated_ticker
            # (e.g. PSH.L, ARKK), we can still compute its Tier-1 CAGR
            # even without 13F holdings.
            if whale.get("associated_ticker"):
                result = await self._compute_ytd_return(
                    whale_id, 0.0, [], whale=whale
                )
                if result.is_ok:
                    # Computed ONCE and reused for both the write and the log, so the
                    # two can never disagree.
                    label = return_label_for(
                        result.source, whale.get("associated_ticker")
                    )
                    try:
                        # RETRY-SAFE: PK-keyed UPDATE, fixed payload.
                        await asyncio.to_thread(
                            retry_idempotent_sync,
                            lambda: self.sb.table("whales").update({
                                "ytd_return": result.value,
                                "return_source": result.source,
                                "return_window_years": result.window_years,
                                "return_status": result.status,
                                "return_label": label,
                            }).eq("id", whale_id).execute(),
                            what=f"whales ticker-only return whale_id={whale_id}",
                            logger=logger,
                        )
                    except Exception as e:
                        _transient = is_transient_supabase_error(e)
                        (logger.warning if _transient else logger.error)(
                            "  Ticker-only update failed for %s: %s: %s",
                            name, type(e).__name__, e, exc_info=not _transient,
                        )
                    else:
                        # try/except/ELSE on purpose. These two lines used to live
                        # INSIDE the try, right after a log line that referenced two
                        # names bound NOWHERE in this scope (`ytd_return`,
                        # `return_label` — the code around them was refactored to the
                        # `result` AnnualReturn and this call site was missed). The
                        # NameError fired AFTER the UPDATE had already committed, was
                        # swallowed by the handler above and reported as "Ticker-only
                        # update failed" — a lie — so `processed` never incremented
                        # and EVERY ticker-only whale was miscounted as skipped.
                        # Keeping the counter in `else` means it can never again be
                        # gated on a log line succeeding.
                        logger.info(
                            "  %s — ticker-only return updated: %s%% (%s)",
                            name, result.value, label,
                        )
                        self.stats["processed"] += 1
                        return
            self.stats["skipped"] += 1
            return

        holdings = raw["holdings"]
        sectors = raw["sectors"]
        # 13F returns a single "trade_group"; congress returns "trade_groups".
        single_group = raw.get("trade_group")
        trade_groups = raw.get("trade_groups") or (
            [single_group] if single_group else []
        )
        primary_group = trade_groups[0] if trade_groups else None
        is_congress = raw.get("is_congress", False)
        total_value = raw["total_value"]
        raw_hash = raw["raw_hash"]
        perf_data_list = raw.get("perf_data_list", [])
        filing_period = raw["filing_period"]
        filing_date = raw["filing_date"]
        prev_holdings = raw.get("prev_holdings", [])

        # Step 2: Idempotency — skip if hash unchanged. The stored row is read under
        # `--force` too: its trade-group date decides whether this derivation is a NEW
        # group (alert) or a re-derivation of one already announced (no alert, step 8).
        existing_logo_cache: Dict[str, Any] = {}
        existing_group_date: Optional[str] = None
        existing = await sb_exec(
            self.sb.table("whale_filing_snapshots")
            .select("raw_hash, logo_cache, trade_group")
            .eq("whale_id", whale_id)
            .eq("filing_period", filing_period)
        )
        if existing.data:
            stored_group = existing.data[0].get("trade_group")
            if isinstance(stored_group, dict) and stored_group.get("date"):
                existing_group_date = str(stored_group["date"])
            elif primary_group and not is_congress:
                # The last run wrote no group (every change withheld, or a gap) but may have
                # kept the one already announced: ask the table before calling this news.
                kept = await sb_exec(
                    self.sb.table("whale_trade_groups").select("date")
                    .eq("whale_id", whale_id).eq("date", primary_group["date"]).limit(1))
                if kept.data:
                    existing_group_date = str(primary_group["date"])
            if not self.force:
                # A NULL hash on either side is never "unchanged": it marks a degraded
                # derivation (a failed split lookup, or a failed denorm write below).
                # Nor is a whale this job never finished: a live profile build stores the
                # same hash without `last_hydrated_at`, and skipping on it left a newly
                # added investor as "No filings on record" until their next quarter.
                if (
                    raw_hash is not None
                    and existing.data[0].get("raw_hash") == raw_hash
                    and whale.get("last_hydrated_at")
                ):
                    logger.info("  Skipping %s — data unchanged", name)
                    self.stats["skipped"] += 1
                    return
                existing_logo_cache = existing.data[0].get("logo_cache") or {}

        # A 13F quarter with no adjacent previous quarter on file (`_process_13f`).
        uncompared = raw.get("uncompared")

        # Step 3: Calculate change_percent — never against a quarter that was not compared:
        # an empty previous book makes every holding's change its whole weight ("+12.3%"
        # on everything), where the live profile path leaves 0.0.
        if uncompared is None and not is_congress:
            holdings = self._calculate_change_percent(holdings, prev_holdings)

        congress_book = raw.get("congress_book")
        full_holdings = holdings
        if is_congress:
            holdings = holdings[:CONGRESS_MAX_HOLDINGS]

        # Step 4: Enrich logos (batch)
        holdings, logo_cache = await self._enrich_logos(
            holdings, existing_logo_cache
        )

        # Step 4b: company names, for the rows the profile shows and for the trades (built
        # before any name was known: every stored 13F trade was named by its ticker).
        trade_flows = take_flows(primary_group)
        traded_profiles: Dict[str, Dict[str, Any]] = {}
        if data_source == "13f":
            traded = primary_group["trades"] if primary_group else []
            traded_profiles = await self._known_profiles(
                [h["ticker"] for h in holdings[:30]] + [t["ticker"] for t in traded]
            )
            names = {t: p.get("companyName") for t, p in traded_profiles.items()}
            apply_company_names(holdings, names)
            apply_company_names(traded, names)

        # Step 5: Sectors. 13F: the SHARE holdings' profile sectors — never FMP's
        # holder-industry-breakdown, which weights put/call rows at their underlying's
        # notional (Scion's PLTR / NVDA puts drew "Technology 79.5%" over a stock book of
        # MOH / LULU / SLM). Politicians: the same rules over their WHOLE derived book — the
        # 30 rows kept for display are ~40% of an active member's, and a donut over them
        # added up to 40%.
        sector_map: Dict[str, Optional[str]] = {}
        if data_source == "13f" or is_congress:
            carried: Dict[str, str] = {}
            if existing.data and not self.force:
                carried = await asyncio.to_thread(
                    self._carried_sectors, whale_id, filing_period,
                )
            sector_map, prefix, sources = await self._resolve_13f_sector_map(
                full_holdings, carried
            )
            sectors, unresolved_pct = sectors_from_holdings(
                full_holdings, sector_map, prefix,
            )
            stamp_holding_sectors(holdings, sector_map)
            other_pct = next(
                (s["allocation"] for s in sectors if s.get("name") == SECTOR_OTHER), 0.0
            )
            logger.info(
                "  %s sectors: %d classified (carried=%d memory=%d table=%d fmp=%d "
                "failed=%d over_budget=%d), Other %.1f%%, unresolved %.1f%%",
                name, len(prefix), sources["carried"], sources["memory"],
                sources["table"], sources["fmp"], sources["failed"],
                sources["over_budget"], other_pct, unresolved_pct,
            )
            if unresolved_pct > SECTOR_UNRESOLVED_MAX_PCT:
                unresolved = [t for t in prefix if sector_map.get(t) is None]
                logger.warning(
                    "  %s (whale_id=%s period=%s): sector lookups unresolved for %.1f%% "
                    "of the book (> %.1f%%; e.g. %s) — publishing NO sector donut and NO "
                    "raw_hash so the next run re-derives",
                    name, whale_id, filing_period, unresolved_pct,
                    SECTOR_UNRESOLVED_MAX_PCT, ", ".join(unresolved[:10]),
                )
                sectors = []
                raw_hash = None

        # Step 6: AI summaries (parallel). None for a quarter that was not compared: the
        # model would be told "no recent trades" and answer "stable positioning" — a claim
        # about a comparison never made. The shared texts say why no change is shown, and
        # match the live profile path's word for word.
        if uncompared is not None:
            behavior = uncompared_13f_behavior(sectors)
            sentiment = uncompared_13f_sentiment(holdings, sectors, uncompared)
        else:
            # A closed position is in no current holding, so its sector comes from the stored
            # profiles read above (only when the profile says it is not a fund).
            # A politician's focus is tickers only: their amounts are ranges.
            unconfirmed = not primary_group and bool(
                raw.get("withheld") or raw.get("unproven"))
            behavior = uncompared_13f_behavior(sectors) if unconfirmed else traded_behavior(
                primary_group,
                None if is_congress else {
                    **{t: profile_sector(p) for t, p in traded_profiles.items()
                       if has_fund_flags(p)},
                    **sector_map,
                },
                flows=trade_flows,
            )
            sentiment = await self._generate_ai_sentiment(
                name, holdings, primary_group, sectors, is_congress=is_congress,
                unconfirmed=unconfirmed,
            )

        # Step 7: Compute ytd_return + risk profile
        annual_return = await self._compute_ytd_return(
            whale_id, total_value, perf_data_list, whale=whale
        )
        # 13F only, and only for a quarter that was compared. A politician's disclosures are
        # ranges for single trades, never a whole book: nothing to read a risk level from.
        risk_profile = None if is_congress or uncompared is not None else risk_profile_13f(
            perf_data_list, filing_date,
            max((_finite_float(h.get("allocation")) for h in full_holdings), default=0.0),
        )

        risk_unread = data_source == "13f" and uncompared is None and not perf_data_list
        # The old filer's record is a read of its own (`annual_return_13f`).
        return_unread = (annual_return.status == RETURN_UNAVAILABLE
                         and thirteen_f_predecessor(whale.get("cik")) is not None)
        if (risk_unread or return_unread) and not split_retries_over(filing_date):
            raw_hash = None       # a tile is still to be read: not a finished quarter

        # Step 8: Persist
        snapshot = {
            "whale_id": whale_id,
            "filing_period": filing_period,
            "filing_date": filing_date,
            "total_value": total_value,
            "holdings_data": holdings,
            "sector_data": sectors,
            "trade_group": primary_group,   # backward-compat (most recent)
            "trade_groups": trade_groups,   # full per-filing timeline
            "congress_book": congress_book,  # politicians: what `_persist` syncs from
            # 13F, in memory only: what a failed lookup must not delete (`_persist_sync` 5, 5a).
            "unchecked_tickers": raw.get("unchecked_tickers") or [],
            "keep_stored_group": bool(raw.get("keep_stored_group")),
            # In memory only: FMP's performance rows did not come, so the badge stays as it is.
            "risk_unread": risk_unread,
            "behavior_summary": behavior,
            "sentiment_text": sentiment,
            "raw_hash": raw_hash,
            "logo_cache": logo_cache,
        }

        if not self.dry_run:
            await self._persist(
                whale_id, snapshot, annual_return, risk_profile,
                associated_ticker=whale.get("associated_ticker"),
                # 13F only: one group per quarter. Politicians prune through their own plan
                # (`_whale_congress.plan_congress_sync`).
                prune_stale_trades=not is_congress,
                # 13F only: a re-derivation of a group ALREADY stored for this quarter (a
                # derivation-version bump, a degraded retry, `--force`) is not news, so it
                # must not post a fresh 7-day "Large whale move" banner. An uncompared
                # quarter that later becomes compared has no stored group → it alerts.
                suppress_alert=(
                    not is_congress
                    and primary_group is not None
                    and existing_group_date is not None
                    and existing_group_date == str(primary_group.get("date") or "")
                ),
            )

        self.stats["processed"] += 1

    # ── 13F Processing ───────────────────────────────────────────────

    async def _process_13f(
        self, whale_id: str, cik: str
    ) -> Optional[Dict[str, Any]]:
        """Fetch 13F data: filing dates, current + previous holdings, sectors."""

        # Get filing dates
        async with FMP_SEMAPHORE:
            filing_dates = await self.fmp.get_institutional_filing_dates(cik)
        if not filing_dates:
            logger.warning("  No 13F filing dates for CIK %s", cik)
            return None

        # The latest filing and what it is compared WITH — the ADJACENT previous quarter
        # only (`select_13f_comparison`, the live profile path's rule too). The most recent
        # EARLIER filing used to stand in for it, so a quarter FMP does not list (Norges
        # Bank's confidential Q1 2026) booked six months of changes as Q2 trades.
        selection = select_13f_comparison(full_book_13f_dates(cik, filing_dates))
        if selection is None:
            logger.warning(
                "  13F filing dates for CIK %s name no usable quarter (%d row(s))",
                cik, len(filing_dates),
            )
            return None
        if selection.skipped_rows:
            logger.warning(
                "  13F filing dates for CIK %s: skipped %d row(s) with no usable quarter",
                cik, selection.skipped_rows,
            )
        year, quarter = selection.latest
        period = selection.period
        filing_date = selection.latest_date

        # The ADJACENT previous quarter, or None: a gap or a first filing is NOT COMPARED
        # (owner decision 2026-10-09) — holdings only, no trades, no change_percent, and
        # summaries that say why.
        prev_entry = selection.previous
        if not selection.compared:
            logger.info(
                "  whale_id=%s cik=%s period=%s has no adjacent previous quarter on file "
                "(%s; newest older: %s) — holdings only: no trades, change_percent not "
                "compared",
                whale_id, cik, period, selection.comparison,
                f"{selection.older[0]}-Q{selection.older[1]}" if selection.older else "none",
            )

        # Fetch all data concurrently, THROTTLED.
        #
        # ⚠️ `async with FMP_SEMAPHORE:` around `self.fmp.get_...(...)` was a NO-OP: that
        # expression only CONSTRUCTS a coroutine, it does not await it. The semaphore was
        # acquired and released before any HTTP request existed, and all four calls then
        # ran unthrottled inside the gather below. `_throttled` puts the acquire inside
        # the awaited coroutine, which is where it has to be.
        async def _throttled(coro):
            async with FMP_SEMAPHORE:
                return await coro

        prev_coro = (
            self.fmp.get_institutional_holdings(cik, prev_entry[0], prev_entry[1])
            if prev_entry
            else _noop_list()
        )

        results = await asyncio.gather(
            _throttled(self.fmp.get_institutional_holdings(cik, year, quarter)),
            _throttled(prev_coro),
            _throttled(self.fmp.get_institutional_performance(cik)),
            return_exceptions=True,
        )

        current_raw = results[0] if not isinstance(results[0], BaseException) else []
        prev_raw = results[1] if not isinstance(results[1], BaseException) else []
        perf_data_list = results[2] if not isinstance(results[2], BaseException) else []
        perf_data_list = full_book_13f_dates(cik, perf_data_list)     # same rows, by quarter

        for idx, r in enumerate(results):
            if isinstance(r, BaseException):
                logger.error("  13F fetch section %d failed: %s", idx, r)

        if not current_raw:
            return None

        # ⚠️ Distinguish "there IS no prior quarter" from "the prior-quarter fetch
        # FAILED". Both leave `prev_raw == []`, and an empty prior book makes
        # `_diff_quarters` book EVERY position as New/BOUGHT — so a single 429 or 5xx on
        # this one call rewrote a whale's entire history as "bought its whole book this
        # quarter", with a net amount equal to the full AUM. That trivially clears the
        # $500M alert threshold, so the transient error also pushed a fabricated alert.
        #
        # Abort the whale instead. The previous snapshot stays untouched and the next
        # scheduled run retries; the `raw_hash` is left alone so nothing is skipped.
        if prev_entry and not prev_raw:
            logger.error(
                "  13F previous-quarter fetch returned no rows for CIK %s "
                "(%s-Q%s) although a prior filing EXISTS — aborting this whale rather "
                "than booking its entire book as new positions",
                cik, prev_entry[0], prev_entry[1],
            )
            return None

        # One symbol per security across the two quarters, before anything reads them. The
        # hash below stays on the rows as FMP served them.
        log_ctx = f"whale_id={whale_id} cik={cik} period={period}"
        filed_current, filed_previous = current_raw, prev_raw
        current_raw, prev_raw = align_13f_symbols(current_raw, prev_raw, log_ctx=log_ctx)
        if not (readable_13f_book(current_raw) and readable_13f_book(prev_raw)):
            # The same abort as an empty extract: the stored snapshot stays.
            logger.error(
                "  13F extract unreadable (%s): share rows without a symbol or a share count — "
                "aborting this whale rather than reading them as an empty book", log_ctx,
            )
            return None
        log_unnamed_13f_value(current_raw, log_ctx=log_ctx)

        # Build holdings
        holdings = self._build_13f_holdings(current_raw)
        prev_holdings = self._build_13f_holdings(prev_raw)
        total_value = sum(h.get("value", 0) for h in holdings)

        # Sectors are built in `_hydrate_one` step 5, from these SHARE holdings — no
        # breakdown fetch here (it counted option notional, and ran before the hash skip,
        # costing one FMP call per filer per night for nothing).
        sectors: List[Dict[str, Any]] = []

        # Split restatement inputs — the shared 13F split block
        # (`thirteen_f_splits.resolve_13f_split_adjustments`, the same call
        # `whale_service._process_13f_path` makes). FMP's 13F share counts are RAW, so a
        # held-through 10:1 split otherwise reads as a ~9x purchase. It never raises for a
        # lookup problem: a failed lookup arms the magnitude backstop
        # (`unclassified_tickers`) AND lands in `lookup_failed_tickers`, which keeps
        # `raw_hash` off the snapshot below. Pinned end to end by
        # `tests/test_hydrate_whales_splits_characterisation.py`.
        # Only a COMPARED quarter is diffed — and so only it needs the split block.
        trade_group: Optional[Dict[str, Any]] = None
        withheld: List[str] = []
        card_unread = False
        unreadable: List[str] = []
        lookup_failed_tickers: Set[str] = set()
        if prev_entry:
            prev_end = _quarter_end_date(prev_entry[0], prev_entry[1])
            curr_end = _quarter_end_date(year, quarter)
            (
                split_ratios, unclassified_tickers, lookup_failed_tickers,
            ) = await resolve_13f_split_adjustments(
                # Split suspects from the SAME share positions the diff reads.
                thirteen_f_share_rows(current_raw), thirteen_f_share_rows(prev_raw), prev_end, curr_end,
                actions=_ThrottledCorporateActions(corporate_actions_source(self), _throttled),
                log_ctx=f"whale_id={whale_id} cik={cik} period={period}",
                by_dollars=True, max_lookups=NIGHTLY_SPLIT_LOOKUP_CAP,
            )

            # Diff quarters for trade group
            trade_group = self._diff_quarters(
                current_raw, prev_raw, filing_date, total_value, split_ratios,
                unclassified_tickers, withheld=withheld, lookup_failed=lookup_failed_tickers,
                unreadable=unreadable,
            )
            if trade_group and unreadable:
                # A card rewritten without them would show their trades under totals that no
                # longer count them: it stays whole until FMP serves the positions.
                named = await stored_13f_card_names(
                    self.sb, whale_id, filing_date, unreadable, log_ctx=log_ctx)
                card_unread = named is None
                if named is not False:
                    trade_group = None
            if lookup_failed_tickers and split_retries_over(curr_end) and (
                await self._left_open_before(whale_id, period)
            ):
                logger.warning(
                    "13F splits (%s): %d lookup(s) failed again after %d days (%s) — final: their "
                    "changes stay withheld and the filing is closed",
                    log_ctx, len(lookup_failed_tickers), SPLIT_RETRY_DAYS,
                    ", ".join(sorted(lookup_failed_tickers)[:10]),
                )
                lookup_failed_tickers = set()
        # Not known YET: their stored trades stay until a lookup answers, or until FMP serves
        # the position whole (a corrected row changes the hash, so the sweep re-derives it).
        unchecked = lookup_failed_tickers.intersection(withheld).union(unreadable)
        unproven = bool(prev_entry) and not trade_group and not no_trade_is_proven(
            current_raw, prev_raw)
        # A dates row that could not be read may be the quarter before: no group is cleared.
        dates_unread = not selection.compared and bool(selection.unread_rows)

        # Raw filing + `THIRTEEN_F_DIFF_VERSION` + what it was compared with: a diff fix, or
        # FMP listing the adjacent quarter later, re-derives already-stored quarters in the
        # next sweep (the hydrator skips only on an EQUAL hash).
        raw_hash: Optional[str] = thirteen_f_raw_hash(
            filed_current, basis=selection.basis, previous_raw=filed_previous,
        )
        if lookup_failed_tickers:
            # DEGRADED, not final: rows were withheld because a lookup FAILED. Hashing
            # this as the answer for the raw filing would make `_hydrate_one` skip it as
            # "data unchanged" on every later run — a one-off 429 became a permanent hole
            # in the whale's trades that only `--force` healed. NULL means "re-derive".
            logger.warning(
                "  Snapshot for whale_id=%s cik=%s period=%s is DEGRADED — split lookups "
                "failed for %d ticker(s) (%s); NO raw_hash so the next run re-derives",
                whale_id, cik, period, len(lookup_failed_tickers),
                ", ".join(sorted(lookup_failed_tickers)[:10]),
            )
            raw_hash = None
        if dates_unread or card_unread:
            raw_hash = None

        return {
            "holdings": holdings,
            "prev_holdings": prev_holdings,
            "sectors": sectors,
            "trade_group": trade_group,
            "total_value": total_value,
            "raw_hash": raw_hash,
            "perf_data_list": perf_data_list if isinstance(perf_data_list, list) else [],
            "filing_period": period,
            "filing_date": filing_date,
            # None when the quarter WAS compared; else the selection the "not compared"
            # summaries name (no change_percent, no model call — `_hydrate_one`).
            "uncompared": None if selection.compared else selection,
            # Tickers whose change could not be checked: with no trade group, "not known".
            "withheld": withheld,
            "unproven": unproven,
            "unchecked_tickers": sorted(unchecked),
            "keep_stored_group": bool(unchecked) or unproven or dates_unread,
        }

    async def _left_open_before(self, whale_id: str, period: str) -> bool:
        """True when an earlier run already stored this quarter without a `raw_hash`. Only then
        is a failed lookup a stock nobody can price: one bad night on an old quarter (a version
        bump re-derives them all) must not close it. Unreadable → False, so it stays open."""
        try:
            rows = (await sb_exec(
                self.sb.table("whale_filing_snapshots").select("raw_hash")
                .eq("whale_id", whale_id).eq("filing_period", period).limit(1)
            )).data or []
        except Exception as e:
            logger.warning("  Could not read whether %s %s was left open: %s: %s",
                           whale_id, period, type(e).__name__, e)
            return False
        return bool(rows) and rows[0].get("raw_hash") is None

    # ── Older 13F quarters (by hand) ─────────────────────────────────

    async def rederive_older_13f(
        self, whale_id: Optional[str] = None, period: Optional[str] = None,
    ) -> Dict[str, int]:
        """Re-derive the 13F trade groups of quarters OLDER than each filer's latest, with
        today's diff. The sweep only ever writes the latest quarter, so a group an older diff
        got wrong (a split booked as a purchase, a quarter diffed across a gap) stays in the
        profile's timeline for good. Run by hand (``--rederive-13f``), never by a schedule.

        Writes the group's row and its trades, nothing else: no snapshot, holdings, text,
        return or alert. A quarter is left exactly as it is unless BOTH its filings were read
        and nearly every split lookup answered (the rest is withheld); a group is deleted only
        when FMP's own list says the quarter has no adjacent one to compare with, or when both
        books were read whole and no position changed. Surviving trades keep their
        ``created_at`` (the push cursor). Cost: one dates call per fund, two extracts per
        quarter (one shared with its neighbour), and the split lookups."""
        query = self.sb.table("whales").select("id, name, cik, data_source").eq(
            "data_source", "13f")
        if whale_id:
            query = query.eq("id", whale_id)
        whales = [w for w in (await sb_exec(query)).data or [] if w.get("cik")]
        done = {"rewritten": 0, "cleared": 0, "left": 0, "errors": 0}
        passes: List[Tuple[Dict[str, Any], Optional[Tuple[int, int]]]] = []
        for whale in whales:
            passes.append((whale, None))
            # A book that moved: the quarters before the hand-over are the OLD filer's.
            if before := thirteen_f_predecessor(whale["cik"]):
                passes.append(({**whale, "cik": before}, THIRTEEN_F_FIRST_FULL_BOOK[
                    str(whale["cik"]).strip().zfill(10)]))
        for whale, until in passes:
            try:
                await self._rederive_older_for(whale, period, done, until=until)
            except Exception as e:
                done["errors"] += 1
                logger.error(
                    "  Older 13F quarters of %s (whale_id=%s) FAILED: %s: %s",
                    whale.get("name"), whale["id"], type(e).__name__, e, exc_info=True,
                )
        logger.info(
            "Older 13F quarters%s: %d rewritten, %d cleared, %d left as they were, %d failure(s)",
            " (dry run)" if self.dry_run else "", done["rewritten"], done["cleared"],
            done["left"], done["errors"],
        )
        return done

    async def _rederive_older_for(
        self, whale: Dict[str, Any], period: Optional[str], done: Dict[str, int],
        *, until: Optional[Tuple[int, int]] = None,
    ) -> None:
        """``until``: this CIK's book moved to another filer from that quarter on."""
        whale_id, cik, name = str(whale["id"]), whale["cik"], whale.get("name")
        async with FMP_SEMAPHORE:
            filing_dates = full_book_13f_dates(
                cik, await self.fmp.get_institutional_filing_dates(cik, strict=True))
        listed: Dict[str, Tuple[int, int]] = {}
        rows_by_quarter: List[Tuple[Tuple[int, int], Any]] = []
        for row in filing_dates or []:
            parsed = thirteen_f_dates_row_quarter(row)
            if parsed is None:
                continue
            rows_by_quarter.append((parsed[0], row))
            listed[_quarter_end_date(*parsed[0])] = parsed[0]
            if parsed[1]:
                listed[parsed[1]] = parsed[0]
        latest = select_13f_comparison(filing_dates)
        if latest is None:
            logger.warning("  %s: FMP lists no usable 13F quarter — nothing done", name)
            return

        groups = (await sb_exec(
            self.sb.table("whale_trade_groups").select("id, date").eq("whale_id", whale_id)
            .order("date", desc=True)
        )).data or []
        since = THIRTEEN_F_FIRST_FULL_BOOK.get(str(cik).strip().zfill(10))
        groups = [g for g in groups if
                  (until is None or str(g.get("date") or "") < _quarter_end_date(*until))
                  and (since is None or str(g.get("date") or "") >= _quarter_end_date(*since))]
        extracts: Dict[Tuple[int, int], List[Dict]] = {}

        async def _extract(yq: Tuple[int, int]) -> List[Dict]:
            if yq not in extracts:
                async with FMP_SEMAPHORE:
                    extracts[yq] = await self.fmp.get_institutional_holdings(
                        cik, yq[0], yq[1], strict=True)
            return extracts[yq]

        rewritten: Set[str] = set()
        try:
            await self._rederive_groups(
                whale, groups, listed, rows_by_quarter, latest, period, _extract, done, rewritten,
                stop=until or latest.latest)
        finally:
            # Also after a failure: the quarters already corrected must not stay hidden behind
            # the stored profile for a day.
            if rewritten:
                await asyncio.to_thread(self._drop_stored_profile, whale_id)

    async def _rederive_groups(
        self, whale: Dict[str, Any], groups: List[Dict[str, Any]],
        listed: Mapping[str, Tuple[int, int]], rows_by_quarter: List[Tuple[Tuple[int, int], Any]],
        latest: Any, period: Optional[str],
        _extract: Callable[[Tuple[int, int]], Awaitable[List[Dict]]],
        done: Dict[str, int], rewritten: Set[str], *, stop: Tuple[int, int],
    ) -> None:
        """`_rederive_older_for`'s loop, over the quarters before ``stop``. A quarter whose write fails is counted and logged, and
        the next one is still done; ``rewritten`` gets each group BEFORE its write, which can
        fail with the trades already in place."""
        whale_id, cik, name = str(whale["id"]), whale["cik"], whale.get("name")

        async def _write(label: str, write: Callable[..., Any], *args: Any) -> bool:
            rewritten.add(label)
            try:
                await asyncio.to_thread(write, whale_id, *args)
                return True
            except Exception as e:
                done["errors"] += 1
                logger.error("  %s (whale_id=%s): write FAILED — run again: %s: %s",
                             label, whale_id, type(e).__name__, e, exc_info=True)
                return False

        for group in groups:
            group_date = str(group.get("date") or "")[:10]
            yq = listed.get(group_date)
            label = f"{name} {group_date}"
            if yq is not None and yq >= stop:
                continue                      # the nightly sweep's own quarter
            if period and (yq is None or f"{yq[0]}-Q{yq[1]}" != period):
                continue
            selection = None if yq is None else select_13f_comparison(
                [row for quarter, row in rows_by_quarter if quarter <= yq])
            if selection is None or selection.latest != yq:
                done["left"] += 1
                logger.warning("  %s: not a quarter FMP lists — left as it is", label)
                continue
            log_ctx = f"rederive whale_id={whale_id} cik={cik} period={selection.period}"

            if selection.previous is None and latest.unread_rows:
                done["left"] += 1
                logger.warning("  %s: no adjacent previous quarter, but %d dates row(s) could not "
                               "be read — left as it is", label, latest.unread_rows)
                continue
            if selection.previous is None:
                logger.info(
                    "  %s: no adjacent previous quarter (%s) — %s", label, selection.comparison,
                    "would clear" if self.dry_run else "clearing its group")
                if self.dry_run or await _write(label, self._drop_older_group, str(group["id"])):
                    done["cleared"] += 1
                continue

            try:
                current_raw, prev_raw = await _extract(yq), await _extract(selection.previous)
            except Exception as e:
                done["left"] += 1
                logger.warning("  %s: filings unreadable — left as it is: %s: %s",
                               label, type(e).__name__, e)
                continue
            if not current_raw or not prev_raw:
                done["left"] += 1
                logger.warning("  %s: FMP returned an empty filing — left as it is", label)
                continue
            current_raw, prev_raw = align_13f_symbols(current_raw, prev_raw, log_ctx=log_ctx)
            if not (readable_13f_book(current_raw) and readable_13f_book(prev_raw)):
                done["left"] += 1
                logger.warning("  %s: share rows without a symbol or a share count — left as it "
                               "is", label)
                continue

            async def _throttled(coro):
                async with FMP_SEMAPHORE:
                    return await coro

            # Asked twice: an answer is kept, so the second round repeats only the failures. A
            # few that fail both times are stocks FMP has no prices for, and would block the
            # quarter for good; many are an outage.
            prices = get_fmp_client()                # the split lookups' own client
            for _round in range(2):
                errors_before = prices.request_failures
                ratios, unclassified, failed = await resolve_13f_split_adjustments(
                    thirteen_f_share_rows(current_raw), thirteen_f_share_rows(prev_raw),
                    _quarter_end_date(*selection.previous), _quarter_end_date(*yq),
                    actions=_ThrottledCorporateActions(corporate_actions_source(self), _throttled),
                    log_ctx=log_ctx, by_dollars=True, max_lookups=NIGHTLY_SPLIT_LOOKUP_CAP,
                )
                if not failed:
                    break
            # One stock of a small book is over the 2%. It is withheld alone when FMP answered
            # (no prices, not an outage) and it is a small part of the book: CCCS, 2% of Akre's,
            # had kept a card of invented sales.
            if len(failed) * 50 > len(current_raw) and (
                    len(failed) > 1 or prices.request_failures > errors_before or any(
                    _book_weight(book, failed) > MAX_UNCHECKED_WEIGHT
                    for book in (current_raw, prev_raw))):
                done["left"] += 1
                logger.warning("  %s: %d split lookup(s) failed — left as it is, run again",
                               label, len(failed))
                continue
            if failed:
                logger.warning("  %s: no split answer for %s — their changes are withheld",
                               label, ", ".join(sorted(failed)))
            total = sum(h["value"] for h in self._build_13f_holdings(current_raw))
            withheld: List[str] = []
            unreadable: List[str] = []
            trade_group = self._diff_quarters(
                current_raw, prev_raw, group_date, total, ratios, unclassified,
                withheld=withheld, lookup_failed=failed, unreadable=unreadable)
            if trade_group and unreadable and await stored_13f_card_names(
                    self.sb, whale_id, group_date, unreadable, log_ctx=log_ctx) is not False:
                trade_group = None
            take_flows(trade_group)
            if not trade_group and (withheld or not no_trade_is_proven(current_raw, prev_raw)):
                done["left"] += 1
                logger.warning("  %s: no trade can be stated, and not every position could be "
                               "checked — left as it is", label)
                continue
            if not trade_group:
                # Both books read and nothing traded: the stored group is an older diff's error,
                # and the nightly sweep clears its own quarter the same way.
                logger.info("  %s: no position changed — %s", label,
                            "would clear" if self.dry_run else "clearing its group")
                if self.dry_run or await _write(label, self._drop_older_group, str(group["id"])):
                    done["cleared"] += 1
                continue
            profiles = await self._known_profiles([t["ticker"] for t in trade_group["trades"]])
            apply_company_names(
                trade_group["trades"], {t: p.get("companyName") for t, p in profiles.items()})
            logger.info(
                "  %s: %s %s, %d trades — %s%s", label, trade_group["net_action"],
                format_amount_short(trade_group["net_amount"]), trade_group["trade_count"],
                "; ".join(trade_group["insights"][:2]), " (dry run)" if self.dry_run else "",
            )
            if self.dry_run or await _write(
                label, self._write_older_group, str(group["id"]), trade_group
            ):
                done["rewritten"] += 1

    def _write_older_group(
        self, whale_id: str, group_id: str, trade_group: Dict[str, Any],
    ) -> int:
        """The trades first, then the group's own figures. SYNCHRONOUS — call in a thread."""
        trades = trade_group["trades"][:STORED_TRADES]
        self._upsert_trades(self.sb, whale_id, group_id, trades)
        pruned = _prune_stale_13f_trades(self.sb, group_id, trades)
        self.sb.table("whale_trade_groups").update({
            key: trade_group[key]
            for key in ("trade_count", "net_action", "net_amount", "summary", "insights")
        }).eq("id", group_id).eq("whale_id", whale_id).execute()
        logger.info("  whale_id=%s group=%s: written, %d stale trade(s) removed",
                    whale_id, group_id, pruned)
        return pruned

    def _drop_older_group(self, whale_id: str, group_id: str) -> None:
        """Trades, then the group. `_clear_13f_trade_group` also switches off the whale's
        banner, which describes its LATEST quarter. SYNCHRONOUS — call in a thread."""
        _prune_stale_13f_trades(self.sb, group_id, [])
        self.sb.table("whale_trade_groups").delete().eq("id", group_id).eq(
            "whale_id", whale_id).execute()

    # ── Congressional Processing ─────────────────────────────────────

    async def _process_congressional(
        self, whale_id: str, fmp_name: str, chamber: str
    ) -> Optional[Dict[str, Any]]:
        """Fetch and aggregate congressional trading data."""
        now = datetime.now(timezone.utc)
        period = now.strftime("%Y-%m")

        try:
            async with FMP_SEMAPHORE:
                if chamber == "senate":
                    raw_trades = await self.fmp.get_senate_trades_by_name(fmp_name)
                else:
                    raw_trades = await self.fmp.get_house_trades_by_name(fmp_name)
        except FMPPartialPageException as e:
            # SKIP THIS WHALE FOR THIS SWEEP. `e.partial` holds the rows that did
            # arrive, and using them would be actively destructive: the truncated
            # set is aggregated and `_persist`-ed OVER the good stored snapshot,
            # and because `congressional_raw_hash` covers this member's own
            # disclosures, the missing page ALSO changes the hash and forces the
            # full write path again on the next sweep. One skipped sweep is cheap;
            # a snapshot overwritten with a gap is not.
            logger.warning(
                "  INCOMPLETE congressional feed for %s (whale_id=%s chamber=%s) — "
                "%d/%d pages failed on %s, %d row(s) arrived. Skipping ALL writes "
                "for this whale this sweep; the stored snapshot is left intact. %s",
                fmp_name, whale_id, chamber,
                e.pages_failed, e.pages_total, e.endpoint, len(e.partial), e,
            )
            return None

        if not raw_trades:
            return None

        book = build_congress_book(
            raw_trades, now.strftime("%Y-%m-%d"),
            feed_floor=getattr(self.fmp, "congress_feed_floor", {}).get(chamber),
        )
        return {
            # The FULL book: the sector donut covers all of it. `_hydrate_one` stores the
            # largest CONGRESS_MAX_HOLDINGS. `change_percent` is already on each row — what
            # the newest filing changed, never a comparison with last month's snapshot.
            "holdings": book.holdings,
            "sectors": [],  # Filled later in step 5
            "trade_groups": book.trade_groups[:CONGRESS_MAX_GROUPS],
            "congress_book": book,
            "is_congress": True,
            "total_value": book.total_value,
            "raw_hash": congressional_raw_hash(raw_trades),
            "filing_period": period,
            "filing_date": now.strftime("%Y-%m-%d"),
        }

    # ── Holdings Builders ────────────────────────────────────────────

    def _build_13f_holdings(
        self, raw_holdings: List[Dict]
    ) -> List[Dict[str, Any]]:
        """Transform raw FMP 13F data into normalized holdings — SHARE positions only.

        `_whale_common.thirteen_f_holdings`, the implementation `whale_service._build_holdings`
        returns too. Put/call rows are out (a 13F values an option at its UNDERLYING's
        shares, so they inflated `total_value` → `whales.portfolio_value` and every
        allocation; owner decision 2026-10-09), and so are non-SH principal rows. Positions
        still merge per ticker — several CUSIPs, one symbol — so the INSERT cannot hit the
        UNIQUE(whale_id, ticker) constraint, and NaN / Inf coerce to 0 rather than reaching
        a persisted column or `int()`.
        """
        return thirteen_f_holdings(raw_holdings)

    def _aggregate_congressional(
        self, raw_trades: List[Dict], as_of_date: str
    ) -> Tuple[List[Dict], List[Dict]]:
        """``(holdings, trade_groups)`` of one member's raw feed rows.

        The derivation is `_whale_congress.build_congress_book`, the one
        `whale_service._aggregate_congressional_trades` returns too."""
        book = build_congress_book(raw_trades, as_of_date)
        return book.holdings[:CONGRESS_MAX_HOLDINGS], book.trade_groups[:CONGRESS_MAX_GROUPS]

    # ── Quarter Diffing (13F) ────────────────────────────────────────

    def _diff_quarters(
        self,
        current_raw: List[Dict],
        previous_raw: List[Dict],
        filing_date: str,
        total_current_value: float,
        split_ratios: Optional[Dict[str, float]] = None,
        unclassified_tickers: Optional[Set[str]] = None,
        withheld: Optional[List[str]] = None,
        lookup_failed: Optional[Iterable[str]] = None,
        unreadable: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """One quarter's trades — `_whale_13f_diff.diff_13f_quarters`, the implementation
        `whale_service._diff_quarters` returns too."""
        return diff_13f_quarters(
            current_raw, previous_raw, filing_date, total_current_value,
            split_ratios, unclassified_tickers, log_ctx=f"nightly {filing_date}",
            withheld=withheld, lookup_failed=lookup_failed, unreadable=unreadable,
        )

    # ── Sector Builders ──────────────────────────────────────────────

    def _carried_sectors(self, whale_id: str, filing_period: str) -> Dict[str, str]:
        """``{ticker: sector}`` an earlier derivation of this quarter stamped on its stored
        holdings (`stamp_holding_sectors`) — a re-derive of the same book then costs no
        lookups. Read only once the run has decided to re-derive (a fund's holdings JSON
        can be thousands of rows); a failed read just means looking them up again."""
        try:
            res = (
                self.sb.table("whale_filing_snapshots")
                .select("holdings_data")
                .eq("whale_id", whale_id)
                .eq("filing_period", filing_period)
                .execute()
            )
        except Exception as e:
            logger.warning(
                "  carried-sector read failed for whale_id=%s period=%s — looking every "
                "sector up again: %s: %s",
                whale_id, filing_period, type(e).__name__, e,
            )
            return {}
        if not res.data:
            return {}
        return carried_sector_map(res.data[0].get("holdings_data"))

    async def _resolve_13f_sector_map(
        self, holdings: List[Dict], carried: Mapping[str, str],
    ) -> Tuple[Dict[str, Optional[str]], List[str], Dict[str, int]]:
        """The donut sector of every PREFIX ticker (`sector_classify_prefix`), ``None`` when
        its lookup FAILED. Sources, each only for tickers still missing: the sectors carried
        on the stored holdings → this run's in-memory profiles (the logo pass fetched every
        holding of a new quarter) → `company_profile_cache` (read only, any age: a sector
        does not go stale in a week) → FMP `/profile`, charged to SECTOR_PROFILE_RUN_BUDGET.
        A stored profile that does not say whether it is a fund (`has_fund_flags`) is only the
        LAST resort, for a ticker FMP did not answer, and never with "Financial Services", which
        is what it calls SPY (`unconfirmed_sector`).

        An FMP batch with no failure that returns no profile for a ticker → "Other" (FMP
        has none, e.g. a CUSIP-style symbol). A batch during which the client counted a
        failed request, or one over the run budget → ``None`` for its missing tickers.
        Returns ``(sector_map, prefix, source_counts)``."""
        prefix = sector_classify_prefix(holdings)
        out: Dict[str, Optional[str]] = {}
        sources = {
            "carried": 0, "memory": 0, "table": 0, "fmp": 0, "failed": 0, "over_budget": 0,
        }
        missing: List[str] = []
        for t in prefix:
            if t in carried:
                out[t] = carried[t]
                sources["carried"] += 1
                continue
            sector = profile_sector(
                self._profile_cache.get(t) or self._profile_cache.get(t.upper())
            )
            if sector is not None:
                out[t] = sector
                sources["memory"] += 1
            else:
                missing.append(t)

        unflagged: Dict[str, str] = {}
        if missing:
            for i in range(0, len(missing), 100):
                chunk = missing[i: i + 100]
                try:
                    res = await asyncio.to_thread(self._read_profile_rows, chunk)
                except Exception as e:
                    logger.warning(
                        "  company_profile_cache read failed for %d ticker(s) — trying FMP: "
                        "%s: %s", len(chunk), type(e).__name__, e,
                    )
                    continue
                for row in res:
                    t = row.get("ticker")
                    sector = profile_sector(row.get("profile_json"))
                    if t not in chunk or sector is None or t in out:
                        continue
                    if not has_fund_flags(row.get("profile_json")):
                        unflagged[t] = sector
                        continue
                    out[t] = sector
                    sources["table"] += 1

        still = [t for t in missing if t not in out]
        for i in range(0, len(still), FMP_BATCH_SIZE):
            batch = still[i: i + FMP_BATCH_SIZE]
            if self._sector_profile_calls + len(batch) > SECTOR_PROFILE_RUN_BUDGET:
                for t in batch:
                    out[t] = unconfirmed_sector(unflagged.get(t))
                sources["over_budget"] += len(batch)
                continue
            self._sector_profile_calls += len(batch)
            before = getattr(self.fmp, "request_failures", 0)
            profiles: List[Dict[str, Any]] = []
            failed = False
            try:
                async with FMP_SEMAPHORE:
                    profiles = await self.fmp.get_company_profiles_batch(batch)
            except Exception as e:
                failed = True
                logger.warning(
                    "  sector profile batch failed (%d ticker(s)): %s: %s",
                    len(batch), type(e).__name__, e,
                )
            failed = failed or getattr(self.fmp, "request_failures", 0) != before
            got: Dict[str, Dict[str, Any]] = {}
            for p in profiles or []:
                if not isinstance(p, dict):
                    continue
                sym = str(p.get("symbol") or "").upper()
                if sym:
                    got[sym] = p
                    self._profile_cache[sym] = p
            for t in batch:
                profile = got.get(t.upper())
                if profile is not None:
                    out[t] = profile_sector(profile) or SECTOR_OTHER
                    sources["fmp"] += 1
                elif failed:
                    out[t] = unconfirmed_sector(unflagged.get(t))
                    sources["failed"] += 1
                else:
                    out[t] = unconfirmed_sector(unflagged.get(t)) or SECTOR_OTHER
                    sources["fmp"] += 1
        return out, prefix, sources

    def _read_profile_rows(self, tickers: List[str]) -> List[Dict[str, Any]]:
        """`company_profile_cache` rows for up to 100 tickers. SYNCHRONOUS — call in a thread."""
        res = (
            self.sb.table("company_profile_cache")
            .select("ticker, profile_json")
            .in_("ticker", tickers)
            .execute()
        )
        return [row for row in res.data or [] if isinstance(row, dict)]

    async def _known_profiles(self, tickers: List[str]) -> Dict[str, Dict[str, Any]]:
        """The profiles already at hand for these tickers: this run's, then the stored ones.
        Never an FMP call — it only improves a name, or names a closed position's sector."""
        wanted = list(dict.fromkeys(t for t in tickers if t))
        found = {
            t: self._profile_cache[t] for t in wanted
            if isinstance(self._profile_cache.get(t), dict)
        }
        missing = [t for t in wanted if t not in found]
        for i in range(0, len(missing), 100):
            chunk = missing[i: i + 100]
            try:
                rows = await asyncio.to_thread(self._read_profile_rows, chunk)
            except Exception as e:
                logger.warning(
                    "  company_profile_cache name read failed for %d ticker(s) — issuer names "
                    "kept as filed: %s: %s", len(chunk), type(e).__name__, e,
                )
                continue
            for row in rows:
                if row.get("ticker") in chunk and isinstance(row.get("profile_json"), dict):
                    found[row["ticker"]] = row["profile_json"]
        return found

    # ── Enrichment: change_percent ───────────────────────────────────

    def _calculate_change_percent(
        self, current: List[Dict], previous: List[Dict]
    ) -> List[Dict]:
        """change_percent = current_allocation - previous_allocation."""
        prev_map: Dict[str, float] = {}
        for h in previous:
            ticker = (h.get("ticker") or h.get("symbol") or "").upper()
            if ticker:
                prev_map[ticker] = _finite_float(h.get("allocation"))

        for h in current:
            prev_alloc = prev_map.get(h["ticker"].upper(), 0.0)
            h["change_percent"] = round(
                _finite_float(h.get("allocation")) - prev_alloc, 2
            )
        return current

    # ── Enrichment: Logos ────────────────────────────────────────────

    async def _enrich_logos(
        self, holdings: List[Dict], existing_cache: Dict
    ) -> Tuple[List[Dict], Dict]:
        """Batch-fetch company logos via FMP profiles."""
        logo_cache = dict(existing_cache)

        tickers_to_fetch = [
            h["ticker"] for h in holdings if h["ticker"] not in logo_cache
        ]

        for i in range(0, len(tickers_to_fetch), FMP_BATCH_SIZE):
            batch = tickers_to_fetch[i: i + FMP_BATCH_SIZE]
            try:
                async with FMP_SEMAPHORE:
                    profiles = await self.fmp.get_company_profiles_batch(batch)

                for p in profiles:
                    sym = (p.get("symbol") or "").upper()
                    image = p.get("image") or p.get("logo") or None
                    if sym:
                        logo_cache[sym] = image
                        # Also cache profile data for sector enrichment
                        self._profile_cache[sym] = p
            except Exception as e:
                logger.warning("  Logo batch fetch failed: %s", e)

        # Apply logos + company names from fetched profiles
        for h in holdings:
            h["logo_url"] = logo_cache.get(h["ticker"])
            profile = self._profile_cache.get(h["ticker"])
            if profile:
                fmp_name = profile.get("companyName")
                # Upgrade SEC filing names to proper company names
                if fmp_name and (
                    h.get("company_name", "") == h.get("ticker", "")
                    or h.get("company_name", "").isupper()
                ):
                    h["company_name"] = fmp_name

        return holdings, logo_cache

    # ── AI Summaries ─────────────────────────────────────────────────

    async def _generate_ai_sentiment(
        self,
        whale_name: str,
        holdings: List[Dict],
        trade_group: Optional[Dict],
        sectors: List[Dict],
        is_congress: bool = False,
        unconfirmed: bool = False,
    ) -> str:
        """The summary paragraph: the model's, or the rule-based one when it fails."""
        try:
            text = await self._ai_sentiment(
                whale_name, holdings, trade_group, sectors, is_congress, unconfirmed
            )
            if text:
                return text
            logger.warning("  Gemini returned an empty summary for %s — using the fallback", whale_name)
        except Exception as e:
            logger.warning(
                "  Gemini summary failed for %s, using the fallback: %s: %s",
                whale_name, type(e).__name__, e,
            )
        return rule_based_sentiment(
            holdings, trade_group, sectors, is_congress, unconfirmed=unconfirmed)

    async def _ai_sentiment(
        self,
        whale_name: str,
        holdings: List[Dict],
        trade_group: Optional[Dict],
        sectors: List[Dict],
        is_congress: bool = False,
        unconfirmed: bool = False,
    ) -> str:
        """Gemini text generation for sentiment paragraph."""
        buys, sells = side_counts(trade_group)

        if is_congress:
            # The latest disclosure ONLY. A politician's holdings and sectors are rebuilt from
            # years of disclosures; under "Recently Traded" they made one WBD sale read as
            # trading in ten stocks.
            trade_info = "No recent trades disclosed."
            if trade_group:
                # Each side with its own range: the group's range is one side's total, and
                # under "net bought" it read as the difference between the two.
                trade_info = (
                    f"{trade_group['trade_count']} trades: {buys} purchases, {sells} sales."
                )
                for label, action, n in (
                    ("Purchases", "BOUGHT", buys), ("Sales", "SOLD", sells)
                ):
                    if n:
                        trade_info += "\n- " + disclosed_side(
                            trade_group, action, label, both=bool(buys and sells))
            prompt = (
                f"Write a 2-3 sentence summary of the latest trading disclosure of "
                f"{whale_name}.\n\n"
                f"The latest disclosure:\n"
                f"- {trade_info}\n\n"
                "Requirements:\n"
                "- These are congressional STOCK Act disclosures reported ONLY "
                "as dollar RANGES, on a 30-45 day lag. NEVER state a precise "
                "dollar figure — say 'a range of' or use the provided range.\n"
                "- Describe only the disclosed direction (buying or selling) "
                "and the tickers listed above, each on the side it is listed under. One marked "
                "Options, Bond or Crypto must be called that, never shares or stock. These trades are the whole of what is known: "
                "say nothing about what is held, opened or closed.\n"
                "- Do NOT infer motive, strategy, sentiment, or investment "
                "thesis (no 'profit-taking', 'cautious stance', 'conviction', "
                "etc.). Stick strictly to what was disclosed.\n"
                "- Third person, past tense, under 55 words.\n"
                "- Only reference the tickers provided above."
            )
        else:
            top_holdings_str = ", ".join(
                f"{h['ticker']} ({h.get('allocation', 0):.1f}%)" for h in holdings[:10]
            ) or "none (the filing reports no share positions)"
            trade_info = (
                "Changes against the previous quarter could not be confirmed. Say nothing "
                "about whether the portfolio changed." if unconfirmed
                else "No share changes against the previous quarter."
            )
            if trade_group:
                trade_info = (
                    f"Changes since the previous quarter: {trade_group['trade_count']} "
                    f"({buys} increased or new, {sells} reduced or closed), "
                    f"net {str(trade_group['net_action']).lower()} "
                    f"{format_amount_short(_finite_float(trade_group.get('net_amount')))}."
                )
                # Each ticker with WHAT happened to it: given bare tickers, the model wrote
                # "completely exiting GOOGL" over a position still held.
                for label, action in (("Top buys", "BOUGHT"), ("Top sells", "SOLD")):
                    phrases = trade_phrases(trade_group, action, 3)
                    if phrases:
                        trade_info += f"\n- {label}: {', '.join(phrases)}"
            prompt = (
                f"Write a 2-3 sentence investment sentiment summary for "
                f"{whale_name}.\n\n"
                f"Portfolio Data:\n"
                f"- Top Holdings: {top_holdings_str}\n"
                f"- Sector Exposure: {_sector_prompt_text(sectors)}\n"
                f"- {_SECTOR_SCOPE_NOTE}\n"
                f"- {trade_info}\n\n"
                "Requirements:\n"
                "- Describe overall investment posture\n"
                "- Mention specific sectors or holdings being emphasized\n"
                "- Note any notable strategy shifts\n"
                "- Say 'exited' or 'closed' ONLY of a position marked fully closed, and "
                "'initiated', 'opened' or 'new' ONLY of one marked new position; the others were "
                "added to or reduced, and are still held\n"
                "- Third person, present tense, under 60 words\n"
                "- Be specific to the actual data"
            )

        system = _IDENTITY_RULE + (
            "You are a financial analyst writing concise investor summaries. "
            "Write naturally without markdown. Only state facts present in the "
            "provided data — never fabricate figures. Return only the summary "
            "paragraph."
        )

        async with GEMINI_SEMAPHORE:
            result = await self.gemini.generate_text(
                prompt=prompt, system_instruction=system
            )

        return result["text"].strip()

    # ── ytd_return ───────────────────────────────────────────────────

    async def _compute_ytd_return(
        self,
        whale_id: str,
        total_value: float,
        perf_data: Any,
        whale: Optional[Dict] = None,
    ) -> AnnualReturn:
        """Best annual return: associated-ticker CAGR → 13F CAGR → none.

        FMP I/O only. Every piece of arithmetic lives in
        `app.services._whale_common`, which is the whole point: this function
        and `whale_service._compute_avg_annual_return` were independent copies
        of one formula and had drifted to DIFFERENT outlier floors (-200 here
        vs -100 there) and different captions for the same number — and this
        copy is the one that actually runs in production.
        """
        ticker = (whale or {}).get("associated_ticker")
        if ticker:
            try:
                price_change = await self.fmp.get_stock_price_change(ticker)
                max_return = (price_change or {}).get("max")
                profiles = await self.fmp.get_company_profiles_batch([ticker])
                ipo_str = profiles[0].get("ipoDate") if profiles else None
                if ipo_str:
                    ipo_date = datetime.strptime(ipo_str, "%Y-%m-%d")
                    years = (datetime.now() - ipo_date).days / 365.25
                    if years >= 1:
                        result = compute_ticker_cagr(max_return, years)
                        if result.is_ok:
                            return result
            except Exception as e:
                logger.warning("  Ticker CAGR failed for %s: %s", ticker, e)

        async def _performance(cik: str):
            async with FMP_SEMAPHORE:
                return await self.fmp.get_institutional_performance(cik)

        return await annual_return_13f(
            (whale or {}).get("cik"), perf_data if isinstance(perf_data, list) else [], _performance)

    # ── Persistence ──────────────────────────────────────────────────

    async def _persist(
        self,
        whale_id: str,
        snapshot: Dict[str, Any],
        annual_return: AnnualReturn,
        risk_profile: Optional[str] = None,
        associated_ticker: Optional[str] = None,
        *,
        prune_stale_trades: bool = False,
        suppress_alert: bool = False,
    ):
        """Write to snapshot cache + denormalized tables, OFF the event loop.

        The body is one synchronous unit (its retry rules need that) and takes 5-7 s of
        Supabase round-trips, during which the API this job shares a process with answered
        nobody. The per-whale lock keeps a live profile build from interleaving its own
        delete-then-insert of the same holdings and sector rows."""
        async with whale_write_lock(whale_id):
            await asyncio.to_thread(
                self._persist_sync, whale_id, snapshot, annual_return, risk_profile,
                associated_ticker, prune_stale_trades=prune_stale_trades,
                suppress_alert=suppress_alert,
            )
        # The web process also keeps the assembled profile in memory for an hour. Imported
        # here: the CLI runs this file with no web app behind it. The order matters: a build
        # that started on the old rows refuses to store its profile once the generation has
        # moved, so the row is deleted AFTER that, or a half-updated one stays for 24 h.
        from app.services.whale_service import invalidate_whale_profile
        invalidate_whale_profile(whale_id)
        await asyncio.to_thread(self._drop_stored_profile, whale_id)

    def _persist_sync(
        self,
        whale_id: str,
        snapshot: Dict[str, Any],
        annual_return: AnnualReturn,
        risk_profile: Optional[str] = None,
        associated_ticker: Optional[str] = None,
        *,
        prune_stale_trades: bool = False,
        suppress_alert: bool = False,
    ) -> None:
        """The write path of `_persist`. SYNCHRONOUS — call it only through a thread.

        ``suppress_alert``: this derivation re-states a trade group already stored for the
        quarter, so step 6 posts no "Large whale move" banner (`_hydrate_one` decides).

        ``prune_stale_trades`` (13F only): after a group's trades are upserted, the ones
        this derivation no longer contains are deleted (`_prune_stale_13f_trades`). A
        failed prune counts as a failed denormalized write, so 5b resets the hash and the
        next run re-derives instead of skipping a quarter that still holds stale rows.
        """
        sb = self.sb

        # 0. Invalidate whale_profile_cache so stale assembled JSON is cleared (`_persist`
        # does it again once every row is written).
        self._drop_stored_profile(whale_id)

        # 0a. Politicians: read what is stored, and put the derivation on the dates each
        # filing is already stored under BEFORE anything is written.
        congress_plan = None
        congress_read_failed = False
        book = snapshot.get("congress_book")
        if book is not None:
            try:
                stored = read_stored_filings(sb, whale_id)
                book = pin_to_stored_dates(book, stored)
                congress_plan = plan_congress_sync(book, stored)
                groups = book.trade_groups[:CONGRESS_MAX_GROUPS]
                snapshot = {
                    **snapshot,
                    "congress_book": book,
                    "trade_groups": groups,
                    "trade_group": groups[0] if groups else None,
                }
            except Exception as e:
                # Never plan from a failed read as "nothing stored": that would re-insert
                # every re-dated filing and push it again. 5b resets the hash.
                congress_read_failed = True
                logger.warning(
                    "  Stored trades unreadable for whale_id=%s — trade groups left as they "
                    "are, no alert, raw_hash reset for the next run: %s: %s",
                    whale_id, type(e).__name__, e,
                )

        # 1. Upsert snapshot.
        # `trade_groups` is NOT a column — it lives only in-memory (synced to the
        # whale_trade_groups table in step 5). Sending it would make PostgREST
        # reject the whole row (PGRST204) and silently kill the snapshot cache.
        #
        # WITHOUT its raw_hash: that is the "this quarter is stored" mark the next sweep skips
        # on, so it is written last (5b). A deploy, a crash or an OOM between here and there
        # leaves None, and the next sweep repairs the whale instead of skipping it.
        snapshot_ok = False
        raw_hash = snapshot.get("raw_hash")
        snapshot = {**snapshot, "raw_hash": None}
        try:
            # RETRY-SAFE: a true UPSERT on the whale_id,filing_period unique key, with
            # a fixed payload (snapshot_db_row is a pure key-filter — no now(), no
            # counters), so replaying it converges to the identical row. Supabase's
            # Cloudflare edge intermittently answers 520 with an HTML body, which
            # postgrest raises as APIError('JSON could not be generated'); that blip
            # used to lose the snapshot for a whole day.
            retry_idempotent_sync(
                lambda: sb.table("whale_filing_snapshots").upsert(
                    snapshot_db_row(snapshot), on_conflict="whale_id,filing_period"
                ).execute(),
                what=f"whale_filing_snapshots upsert whale_id={whale_id}",
                logger=logger,
            )
            snapshot_ok = True
        except Exception as e:
            # Transient after retries → WARNING (the next run repairs it); a genuine
            # failure keeps ERROR + stack.
            _transient = is_transient_supabase_error(e)
            (logger.warning if _transient else logger.error)(
                "  Failed to upsert snapshot whale_id=%s period=%s: %s: %s",
                whale_id, snapshot.get("filing_period"),
                type(e).__name__, e,
                exc_info=not _transient,
            )

        # 2. Update whales record. Only advertise the cache as warm
        # (last_hydrated_at) if the snapshot actually persisted — otherwise the
        # serve path would see last_hydrated_at, find no snapshot, and re-run the
        # full FMP fan-out on every view.
        denorm_ok = not congress_read_failed
        try:
            whale_update: Dict[str, Any] = {
                "portfolio_value": snapshot["total_value"],
                "behavior_summary": snapshot["behavior_summary"],
                "sentiment_summary": snapshot["sentiment_text"],
            }
            # Denormalized activity signals (migration 145). The roster needs them on a
            # single select and PostgREST has no GROUP BY, so they are written here
            # rather than aggregated at read time. Derived from the SNAPSHOT's own
            # filing/disclosure dates, never from the clock — otherwise the monthly
            # congressional period rollover would look like fresh activity even when
            # zero trades were disclosed.
            whale_update.update(_activity_signals(snapshot))
            if snapshot_ok:
                whale_update["last_hydrated_at"] = datetime.now().isoformat()
            # WRITE THE JUDGEMENT, INCLUDING A NEGATIVE ONE. The old code wrote
            # `if ytd_return is not None`, so a bogus value — e.g. one the
            # deleted 1-year fallback produced — could never be cleared:
            # recomputing it as None simply skipped the write and left the bad
            # number in the row forever.
            #
            # `unavailable` is the one status that must NOT overwrite: it means
            # FMP could not be read, and an outage must never blank good data.
            if annual_return.status != RETURN_UNAVAILABLE:
                whale_update["ytd_return"] = annual_return.value
                whale_update["return_source"] = annual_return.source
                whale_update["return_window_years"] = annual_return.window_years
                whale_update["return_status"] = annual_return.status
                whale_update["return_label"] = (
                    return_label_for(annual_return.source, associated_ticker)
                    if annual_return.is_ok
                    # Shipped clients render this verbatim under a green
                    # "+0.0%" they cannot be taught to suppress; at least stop
                    # captioning that zero as a CAGR.
                    else unavailable_return_label(annual_return.status)
                )
            # None = nothing to read a level from (a politician, a quarter not compared, a new
            # filer), which must clear an older label: the column is nullable and the app hides
            # the badge. Only an unreadable FMP keeps the stored one.
            if not snapshot.get("risk_unread"):
                whale_update["risk_profile"] = risk_profile
            # RETRY-SAFE: PK-keyed UPDATE with a fixed payload — absorbing, so a
            # replay after a lost ack lands on the same row values.
            retry_idempotent_sync(
                lambda: sb.table("whales").update(whale_update).eq(
                    "id", whale_id
                ).execute(),
                what=f"whales update whale_id={whale_id}",
                logger=logger,
            )
        except Exception as e:
            denorm_ok = False
            _transient = is_transient_supabase_error(e)
            (logger.warning if _transient else logger.error)(
                "  Failed to update whale record: %s: %s",
                type(e).__name__, e, exc_info=not _transient,
            )

        # `denorm_ok` tracks whether every denormalized write (steps 2–5) succeeded. The
        # dedup skip in _hydrate_one keys on raw_hash, so 5b stamps it only then: a stored
        # hash on partly written tables reads as "data unchanged" and is never repaired.

        # 3. Replace holdings
        #
        # RETRY-SAFE ONLY AS A WHOLE BLOCK — hence the closure. The block OPENS with
        # a DELETE of every row for this whale, so replaying it wipes whatever a
        # partially-committed prior attempt left behind and rebuilds from scratch.
        # ⚠️ An individual insert must NEVER be retried on its own:
        # whale_holdings_whale_id_ticker_key means a committed-but-unacked row makes
        # the replay raise 23505, aborting the block and leaving holdings truncated.
        # That is exactly why retry_idempotent_sync takes a callable — you cannot
        # express "retry insert #17" through it.
        def _sync_holdings():
            sb.table("whale_holdings").delete().eq(
                "whale_id", whale_id
            ).execute()
            # ONE insert, not 30. The postgrest client is SYNCHRONOUS, and this job
            # shares an event loop with the live API — 30 sequential blocking round-trips
            # here (x56 whales, plus the trades loop below) is what made API requests
            # landing during the nightly run wait 40+ seconds.
            #
            # The delete-first, whole-block-only retry rule is UNCHANGED and is in fact
            # strengthened: a single statement cannot partially commit, so there is no
            # longer a mid-loop state for a replay to collide with.
            rows = [
                {
                    "whale_id": whale_id,
                    "ticker": h["ticker"],
                    "company_name": h.get("company_name", h["ticker"]),
                    "logo_url": h.get("logo_url"),
                    "allocation": h.get("allocation", 0),
                    "change_percent": h.get("change_percent", 0),
                }
                for h in snapshot["holdings_data"][:30]
            ]
            if rows:
                sb.table("whale_holdings").insert(rows).execute()

        try:
            retry_idempotent_sync(
                _sync_holdings,
                what=f"whale_holdings sync whale_id={whale_id}",
                logger=logger,
            )
        except Exception as e:
            denorm_ok = False
            _transient = is_transient_supabase_error(e)
            (logger.warning if _transient else logger.error)(
                "  Failed to sync holdings: %s: %s",
                type(e).__name__, e, exc_info=not _transient,
            )

        # 4. Replace sector allocations
        #
        # Same delete-first shape, same whole-block-only retry rule. This table has
        # NO unique key, which makes the granularity even more load-bearing: a
        # per-statement retry here would silently DUPLICATE allocation rows rather
        # than fail loudly.
        def _sync_sectors():
            sb.table("whale_sector_allocations").delete().eq(
                "whale_id", whale_id
            ).execute()
            rows = [
                {
                    "whale_id": whale_id,
                    "sector": sec["name"],
                    "allocation": sec["allocation"],
                }
                for sec in snapshot["sector_data"]
            ]
            if rows:
                sb.table("whale_sector_allocations").insert(rows).execute()

        try:
            retry_idempotent_sync(
                _sync_sectors,
                what=f"whale_sector_allocations sync whale_id={whale_id}",
                logger=logger,
            )
        except Exception as e:
            denorm_ok = False
            _transient = is_transient_supabase_error(e)
            (logger.warning if _transient else logger.error)(
                "  Failed to sync sectors: %s: %s",
                type(e).__name__, e, exc_info=not _transient,
            )

        # 5. Upsert trade groups + their trades (one group per filing).
        #
        # The KNOWN GAP recorded here previously is now closed. The old shape was
        # select-exists → INSERT → insert each trade, which had two failure modes that
        # turned a transient blip into PERMANENT damage:
        #   (a) If the group INSERT committed but its ack was lost, the replay hit the
        #       select-exists guard, `continue`d, and the trades were never written —
        #       and every FUTURE run took the same skip, so the loss was permanent.
        #       The raw_hash reset in 5b could not repair it: the guard defeated it.
        #   (b) `whale_trades` had no unique key, so replaying a mid-loop trade insert
        #       silently DUPLICATED the trade.
        #
        # Both are now upserts against real unique keys —
        # `uq_whale_trade_groups_whale_date` (migration 077) and
        # `uq_whale_trades_group_ticker_action_date` (migration 143) — so a replay
        # REPAIRS the group instead of skipping or duplicating it, and the block is
        # safely idempotent.
        #
        # ⚠️ Still NOT wrapped in a retry helper: `retry_idempotent_sync` replays from
        # the top of the block it guards, and the enclosing per-group try/except already
        # gives per-group isolation. Idempotency makes a replay SAFE, not free.
        #
        # Schema-tolerant on purpose: if migration 143 has not been applied yet, the
        # trades upsert falls back to the previous insert path, so deploy order does not
        # matter in either direction.
        groups = snapshot.get("trade_groups")
        if not groups:
            single = snapshot.get("trade_group")
            groups = [single] if single else []
        if congress_plan is not None:
            # Politicians: one plan over every stored filing — repair, add, and remove what
            # a re-dated or amended filing left behind. EVERY trade of a filing is stored:
            # the old top-50 cut was unstable among equal ranges, so each sweep added new
            # rows to an announced filing and pushed it again.
            try:
                done = apply_congress_sync(sb, whale_id, congress_plan, self._trade_row)
                logger.info(
                    "  Politician trades synced whale_id=%s: %d group(s), %d trade row(s) "
                    "written; %d stale trade(s), %d stale group(s) removed",
                    whale_id, done["groups"], done["trades"],
                    done["deleted_trades"], done["deleted_groups"],
                )
            except Exception as e:
                denorm_ok = False
                suppress_alert = True
                _transient = is_transient_supabase_error(e)
                (logger.warning if _transient else logger.error)(
                    "  Failed to sync politician trades whale_id=%s: %s: %s",
                    whale_id, type(e).__name__, e, exc_info=not _transient,
                )
        for tg in [] if book is not None else groups:
            if not tg or not tg.get("date"):
                continue
            try:
                # UPSERT, not select-then-insert. Concurrent writers (the hourly job and
                # a live profile build, or two Railway replicas) converge instead of one
                # of them stranding its trades under a losing group id.
                tg_result = sb.table("whale_trade_groups").upsert({
                    "whale_id": whale_id,
                    "date": tg["date"],
                    "trade_count": tg["trade_count"],
                    "net_action": tg["net_action"],
                    "net_amount": tg["net_amount"],
                    "summary": tg.get("summary"),
                    "insights": tg.get("insights", []),
                }, on_conflict="whale_id,date").execute()

                if tg_result.data:
                    tg_id = tg_result.data[0]["id"]
                else:
                    # Some PostgREST configurations return no representation on an
                    # upsert that changed nothing. Read the id back rather than
                    # `continue`-ing, which is precisely how trades used to be
                    # stranded.
                    lookup = (
                        sb.table("whale_trade_groups")
                        .select("id")
                        .eq("whale_id", whale_id)
                        .eq("date", tg["date"])
                        .limit(1)
                        .execute()
                    )
                    if not lookup.data:
                        logger.warning(
                            "  Trade group upsert returned no id for whale=%s date=%s "
                            "— skipping its trades this run",
                            whale_id, tg["date"],
                        )
                        continue
                    tg_id = lookup.data[0]["id"]

                # Existing trades for this group, so a REPAIR run tops up a partially
                # written group instead of either skipping it or duplicating it.
                # ONE write for up to 50 trades, per group. This was the single largest
                # blocking loop in the nightly job.
                trades = tg.get("trades", [])[:50]
                self._upsert_trades(sb, whale_id, tg_id, trades)
                if prune_stale_trades and trades:
                    try:
                        pruned = _prune_stale_13f_trades(
                            sb, tg_id, trades, snapshot.get("unchecked_tickers") or ())
                        if pruned:
                            logger.info(
                                "  Pruned %d stale 13F trade(s) whale_id=%s date=%s",
                                pruned, whale_id, tg["date"],
                            )
                    except Exception as prune_err:
                        denorm_ok = False
                        logger.warning(
                            "  Stale 13F trade prune failed whale_id=%s date=%s: %s: %s "
                            "— raw_hash will be reset so the next run re-derives",
                            whale_id, tg["date"], type(prune_err).__name__, prune_err,
                        )
                continue
            except Exception as e:
                denorm_ok = False
                _transient = is_transient_supabase_error(e)
                (logger.warning if _transient else logger.error)(
                    "  Failed to sync trade group: %s: %s",
                    type(e).__name__, e, exc_info=not _transient,
                )

        # 5a. A 13F quarter whose derivation wrote NO trade group keeps none: one stored for
        # it came from an older derivation (before 2026-10-09, diffed across a gap). Delete
        # only (`_clear_13f_trade_group`) — 13F only, like the prune; a failure resets the
        # hash in 5b so the next run retries instead of skipping the quarter.
        if prune_stale_trades and not any(tg and tg.get("date") for tg in groups) \
                and snapshot.get("filing_date") and not snapshot.get("keep_stored_group"):
            try:
                cleared, cleared_trades = _clear_13f_trade_group(
                    sb, whale_id, str(snapshot["filing_date"])
                )
                if cleared:
                    logger.info(
                        "  Removed %d stale 13F trade group(s) and %d trade(s) whale_id=%s "
                        "date=%s — this quarter has no trades",
                        cleared, cleared_trades, whale_id, snapshot["filing_date"],
                    )
            except Exception as clear_err:
                denorm_ok = False
                logger.warning(
                    "  Stale 13F trade group clear failed whale_id=%s date=%s: %s: %s — "
                    "raw_hash will be reset so the next run retries",
                    whale_id, snapshot.get("filing_date"),
                    type(clear_err).__name__, clear_err,
                )

        # 5b. Everything landed: stamp the hash, so the next sweep may skip this whale. After
        # a failed write it stays None and the next run re-derives; the snapshot JSONB is
        # intact either way, so the profile still serves.
        if snapshot_ok and not denorm_ok:
            logger.warning(
                "  raw_hash withheld for whale_id=%s period=%s — a denormalized write "
                "failed; the next run will repair it.", whale_id, snapshot.get("filing_period"),
            )
        elif snapshot_ok and raw_hash:
            try:
                # RETRY-SAFE: key-scoped UPDATE to a constant.
                retry_idempotent_sync(
                    lambda: sb.table("whale_filing_snapshots").update(
                        {"raw_hash": raw_hash}
                    ).eq("whale_id", whale_id).eq(
                        "filing_period", snapshot["filing_period"]
                    ).execute(),
                    what=f"raw_hash stamp whale_id={whale_id}",
                    logger=logger,
                )
            except Exception as e:
                logger.warning(
                    "  raw_hash not stamped for whale_id=%s period=%s — the next run repeats "
                    "this whale: %s: %s",
                    whale_id, snapshot.get("filing_period"), type(e).__name__, e,
                )

        # 6. Generate alert if significant activity detected — never for a group that was
        # already stored (and so already announced) for this quarter. For a politician, only
        # when the newest filing is not stored yet under its date or a day beside it, and
        # was disclosed in the last two weeks (`plan_congress_sync`).
        if book is not None and not (congress_plan and congress_plan.newest_is_new):
            suppress_alert = True
        if suppress_alert:
            logger.info(
                "  whale_id=%s period=%s: trade group re-derived, not new — no alert",
                whale_id, snapshot.get("filing_period"),
            )
        else:
            self._maybe_generate_alert(whale_id, snapshot)

    def _drop_stored_profile(self, whale_id: str) -> None:
        try:
            self.sb.table("whale_profile_cache").delete().eq(
                "whale_id", whale_id
            ).execute()
        except Exception as exc:
            # NOT silent. A failed delete leaves the STALE assembled profile serving as
            # though the hydration never ran — the one outcome this call exists to prevent,
            # and the hardest to spot because everything else in the run reports success.
            logger.warning(
                "whale_profile_cache invalidation failed for whale_id=%s (%s: %s) — the "
                "stale assembled profile will keep serving until its own TTL expires",
                whale_id, type(exc).__name__, exc,
            )

    @staticmethod
    def _upsert_trades(
        sb, whale_id: str, tg_id: str, trades: List[Dict[str, Any]]
    ) -> None:
        """Write a group's trades in ONE statement, repairing rather than duplicating.

        Bulk because this job shares an event loop with the live API and the postgrest
        client is synchronous: 50 sequential blocking round-trips per group, across 56
        whales, is what stalled API requests for 40+ seconds during the nightly run.

        Same migration-143 upsert + 42P10 fallback as the single-row version it replaces,
        so it still ships safely against a database without the unique index.
        """
        if not trades:
            return
        # ⚠️ DEDUPE ON THE CONFLICT KEY BEFORE THE BULK UPSERT.
        #
        # Postgres refuses a multi-row `ON CONFLICT DO UPDATE` whose payload touches the
        # same row twice: SQLSTATE 21000, "ON CONFLICT DO UPDATE command cannot affect
        # row a second time". That message contains neither "42p10" nor "no unique or
        # exclusion constraint", so it would fall through the fallback below and raise —
        # and the caller has ALREADY committed the `whale_trade_groups` row advertising
        # `trade_count = N`. The filing card would claim N trades with zero rows behind
        # it, and the 5b `raw_hash` reset guarantees the next run fails identically.
        #
        # One congressional filing routinely discloses the same symbol/direction/
        # transaction-date more than once — spouse + self, two amount buckets, or an FMP
        # page overlap. Measured against live FMP: ~16-45% of filings, including
        # Josh Gottheimer (GOOGL x3 on 2026-08-11) and Ro Khanna.
        #
        # LAST-WINS, which is exactly what the per-row upsert this replaced produced:
        # the second row simply took the DO UPDATE branch and overwrote the first. So
        # this restores the previous behaviour rather than inventing a new one.
        deduped: Dict[tuple, Dict[str, Any]] = {}
        for t in trades:
            row = WhaleHydrator._trade_row(whale_id, tg_id, t)
            deduped[(row["ticker"], row["action"], row["date"])] = row
        rows = list(deduped.values())
        try:
            sb.table("whale_trades").upsert(
                rows, on_conflict="trade_group_id,ticker,action,date"
            ).execute()
        except Exception as e:
            msg = str(e).lower()
            if "42p10" in msg or "no unique or exclusion constraint" in msg:
                # ⚠️ Do NOT claim "migration 143 is not applied" here. That message was
                # FALSE in production and sent readers hunting for an unapplied
                # migration: 42P10 also fires when the unique index EXISTS but is
                # PARTIAL, because PostgREST emits a bare `ON CONFLICT (cols)` and
                # Postgres cannot infer a partial index without a matching WHERE clause.
                logger.warning(
                    "  whale_trades upsert could not infer a conflict target (42P10) — "
                    "the unique index is missing, or it exists but is PARTIAL and so is "
                    "not inferable. Falling back to per-row inserts for %d trade(s).",
                    len(rows),
                )
                # PER-ROW, deliberately, and ONLY on this fallback path.
                #
                # A bulk insert is atomic: one already-present row raises 23505 and takes
                # the whole group's trades with it. That is the exact failure this
                # fallback exists to avoid — measured in production, 12 fallbacks aborted
                # 24 groups in one cycle, so a repair run could never top up a partially
                # written group.
                #
                # This path only runs on a database WITHOUT migration 143, so the slow
                # shape is confined to a schema that no longer exists in production.
                for row in rows:
                    try:
                        sb.table("whale_trades").insert(row).execute()
                    except Exception as row_err:
                        # 23505 = the row is already there, which is precisely the state
                        # the upsert was trying to reach. That is the fallback SUCCEEDING.
                        rmsg = str(row_err).lower()
                        if "23505" in rmsg or "duplicate key value" in rmsg:
                            continue
                        raise
            else:
                raise

    @staticmethod
    def _trade_row(whale_id: str, tg_id: str, trade: Dict[str, Any]) -> Dict[str, Any]:
        """One `whale_trades` row. Shared by the bulk writer and its fallback."""
        return _whale_trade_row(whale_id, tg_id, trade)

    def _maybe_generate_alert(
        self, whale_id: str, snapshot: Dict[str, Any]
    ):
        """Create a whale alert if the latest trade group has significant activity."""
        tg = snapshot.get("trade_group")
        if not tg:
            return

        trades = [t for t in (tg.get("trades") or []) if isinstance(t, dict)]
        net_amount = abs(_finite_float(tg.get("net_amount")))
        trade_count = int(_finite_float(tg.get("trade_count")))
        net_action = tg.get("net_action", "BOUGHT")
        new_rows = [t for t in trades if t.get("trade_type") == "New"]
        # A 13F group stores its 50 largest trades but counts all of them.
        new_positions = int(_finite_float(tg.get("new_count"))) or len(new_rows)

        is_congress = snapshot.get("congress_book") is not None or any(
            t.get("amount_range") for t in trades
        )
        # Five first purchases of $1,001–$15,000 are not a large move, and a politician's "new"
        # only means new within the feed we hold: that rule is for funds.
        many_new = new_positions >= 5 and not is_congress

        # Thresholds for alert generation
        # Institutional: >$500M move or 5+ new positions
        # Congressional: >$1M move
        should_alert = (
            net_amount >= 500_000_000
            or many_new
            or (net_amount >= 1_000_000 and trade_count >= 3)
        )
        if not should_alert:
            return

        def _size(rows: List[Dict[str, Any]], total: Optional[float] = None) -> Optional[str]:
            """What these trades add up to: the disclosed RANGE for a politician (never a
            midpoint), dollars for a 13F. None when it cannot be stated."""
            if is_congress:
                bounds = [parse_congress_amount_bounds(t.get("amount_range")) for t in rows]
                low, high = sum_amount_bounds(bounds)
                return format_amount_range(low, high) if high is None or high > 0 else None
            value = total if total else sum(_finite_float(t.get("amount")) for t in rows)
            return _format_amount(value, "").lstrip("+-") if value > 0 else None

        # The largest trade IN THE NET DIRECTION, with its OWN amount. The filing's whole net
        # used to be attached to the largest trade of either side: "Just sold $1B in NVDA"
        # over an NVDA purchase.
        lead = max(
            (t for t in trades if t.get("action") == net_action),
            key=lambda t: _finite_float(t.get("amount")), default=None,
        )
        ticker = lead.get("ticker") if lead else None

        title = "Large whale move detected"
        if many_new:
            size = _size(new_rows, _finite_float(tg.get("new_total")))
            description = f"Disclosed {new_positions} new positions"
            if size:
                description += f" worth {size} in total"
        elif lead:
            size = _size([lead])
            # Options, a bond or a coin must not read as the stock.
            kinds = trade_kinds(lead.get("company_name")) if is_congress else None
            description = (
                f"Disclosed {'buying' if net_action == 'BOUGHT' else 'selling'} "
                f"{f'{size} of ' if size else ''}{ticker}{f' ({kinds})' if kinds else ''}"
            )
        else:
            return

        try:
            # Expire old alerts for this whale
            self.sb.table("whale_alerts").update(
                {"is_active": False}
            ).eq("whale_id", whale_id).eq("is_active", True).execute()

            # Insert new alert with 7-day expiry
            self.sb.table("whale_alerts").insert({
                "whale_id": whale_id,
                "title": title,
                "description": description,
                "ticker": ticker,
                "action_title": "View Full Alert",
                "expires_at": (
                    datetime.now(timezone.utc) + timedelta(days=7)
                ).isoformat(),
            }).execute()
            logger.info("  Created alert for whale %s: %s", whale_id, description)
        except Exception as e:
            logger.error("  Failed to create alert: %s", e)


# ── Module-Level Helpers ─────────────────────────────────────────────


def _activity_signals(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Denormalized activity columns for `whales` (migration 145).

    `last_activity_date` is MAX over the trade groups' OWN dates — the 13F QUARTER END
    (FMP's institutional-ownership `date`, never the day the 13F was filed) or the
    congressional disclosure date — so it reflects the filer, not this job. Using
    `datetime.now()` here (or leaning on `last_hydrated_at`) would make every monthly
    congressional snapshot rollover look like fresh activity even when zero trades were
    disclosed.

    `last_filing_period` is 13F-only: congressional snapshots key on a wall-clock month
    (`YYYY-MM`), and letting that through would render a politician as having filed a 13F
    quarter they never file.
    """
    groups = snapshot.get("trade_groups") or []
    if not groups:
        single = snapshot.get("trade_group")
        groups = [single] if single else []
    dates = [
        str(g.get("date"))
        for g in groups
        if g and g.get("date") and _ISO_DATE_RE.match(str(g.get("date")))
    ]

    # A politician's newest disclosure of ANYTHING in the feed, so "no trades disclosed
    # since …" is never said over a filing whose rows carry no ticker.
    feed_dates = getattr(snapshot.get("congress_book"), "feed_dates", None)
    if feed_dates:
        dates.append(max(feed_dates))

    out: Dict[str, Any] = {}
    if dates:
        out["last_activity_date"] = max(dates)
    period = snapshot.get("filing_period")
    if isinstance(period, str) and _QUARTER_PERIOD_RE.match(period.strip()):
        out["last_filing_period"] = period.strip()
    return out


# Told to the model on every 13F summary: the donut is the STOCK book only, so a fund whose
# largest bets are options is never described as "concentrated in" its options' sector.
_SECTOR_SCOPE_NOTE = (
    "Sector exposure covers stock positions only; options are excluded."
)


def _sector_prompt_text(sectors: Any) -> str:
    """The named sectors (never "Other") with their weights, for a summary prompt."""
    names = top_named_sectors(sectors, 5)
    if not names:
        return "Not classified"
    weights = {
        s.get("name"): s.get("allocation", 0)
        for s in sectors if isinstance(s, dict)
    }
    return ", ".join(f"{n} ({float(weights.get(n) or 0):.1f}%)" for n in names)


# ── CLI Entry Point ──────────────────────────────────────────────────


async def main():
    parser = argparse.ArgumentParser(
        description="Whale Data Hydration Engine — "
        "Pre-compute whale profiles for instant API serving."
    )
    parser.add_argument(
        "--whale-id",
        type=str,
        default=None,
        help="Hydrate a single whale by UUID",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Skip raw_hash deduplication check",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and compute only — no database writes",
    )
    parser.add_argument(
        "--rederive-13f",
        action="store_true",
        help="Re-derive the trade groups of OLDER stored 13F quarters, and nothing else",
    )
    parser.add_argument(
        "--period",
        type=str,
        default=None,
        help="With --rederive-13f: one quarter only, e.g. 2025-Q4",
    )
    args = parser.parse_args()
    if args.period and not (args.rederive_13f and re.fullmatch(r"\d{4}-Q[1-4]", args.period)):
        parser.error("--period takes a quarter like 2025-Q4 and needs --rederive-13f")

    fmp = FMPClient()
    gemini = GeminiClient()
    hydrator = WhaleHydrator(
        fmp=fmp,
        gemini=gemini,
        force=args.force,
        dry_run=args.dry_run,
    )

    try:
        if args.rederive_13f:
            await hydrator.rederive_older_13f(whale_id=args.whale_id, period=args.period)
        else:
            await hydrator.run(whale_id=args.whale_id)
    finally:
        await fmp.close()


if __name__ == "__main__":
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s  %(name)s  %(levelname)s  %(message)s",
        datefmt="%H:%M:%S",
    )
    # As app/main.py does: every console record, from ANY module (FMP puts `apikey=` in its
    # query string and httpx logs each URL at INFO), is scrubbed of secrets.
    for _handler in logging.getLogger().handlers:
        _handler.addFilter(SecretRedactingFilter())
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(main())
