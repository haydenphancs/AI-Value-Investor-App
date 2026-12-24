"""
Ticker COLLECTION cache — the persona-NEUTRAL data layer (24h TTL, Supabase).

`TickerReportDataCollector.collect()` produces a `CollectedTickerData` that is
identical for every persona: persona_key only labels `meta.agent` and drives the
per-persona score, and BOTH happen AFTER collection. This caches that collection
by TICKER so personas 2..N — and later users on the same ticker — skip the
~20-call FMP fan-out + deterministic assembly and only re-run the genuinely
per-persona layer (scoring + Stage B narratives). It sits BELOW the
per-(ticker,persona) `ticker_report_cache`: a different-persona request misses
the report cache, then HITS this collection cache.

Design (intentional deviation from the usual two-tier in-memory+Supabase norm):
  - Supabase `ticker_data_cache` (24h + shared CACHE_SCHEMA_FLOOR) is the cache.
    Reads deserialize a FRESH object every time, so there is NO shared mutable
    live object across personas/requests (these objects are large and re-read by
    assemble_report — a fresh copy is the safe choice). A warm hit is one DB
    round-trip (~tens of ms) versus seconds of FMP fan-out.
  - A module-level `_inflight` map collapses concurrent first-callers for the
    same ticker into a single fetch (thundering-herd guard).

FAIL-SAFE: serialization, deserialization, and DB calls NEVER raise. They log and
degrade to a cache MISS (a fresh collect), so a serialization imperfection can
only slow a request, never corrupt a report. Reconstruction is additionally
post-validated (profile + computed present) before it's trusted.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Optional

from app.database import get_supabase
from app.services import report_supersession
from app.services.asset_class import detect_asset_class
# Shared close-aligned freshness (schema floor + trading-close cycle) so this
# collection cache refreshes on the SAME boundary as ticker_report_cache —
# critical, else a post-close report regen would reuse stale historical here.
from app.services.ticker_report_cache import freshness_stamp, is_cache_fresh

# Typed objects carried on CollectedTickerData, reconstructed on read.
from app.schemas.analyst import AnalystAnalysisResponse
from app.schemas.holders import HoldersResponse
from app.schemas.revenue_breakdown import RevenueBreakdownResponse
from app.schemas.signal_of_confidence import SignalOfConfidenceResponse
from app.schemas.earnings import EarningsResponse
from app.schemas.stock_overview import SnapshotItemResponse
from app.schemas.growth import GROWTH_CHAT_ONLY_SERIES, GrowthResponse
from app.schemas.profit_power import ProfitPowerResponse
from app.schemas.dcf_fair_value import DcfFairValueResponse
from app.services.dcf_report_gate import report_dcf_source_matches
from app.services.sector_aggregates_service import SectorAggregates
from app.services.industry_dossier_service import IndustryDossier

logger = logging.getLogger(__name__)

CACHE_TTL_HOURS = 24
TABLE_NAME = "ticker_data_cache"

# Pydantic fields → model class (reconstructed via model_validate; model_dump
# (mode="json") handles any nested dates/enums on write).
#
# ⚠️ EVERY Pydantic-typed field on CollectedTickerData MUST be listed here, and the
# omission is SILENT until it ships. `_serialize` checks `if val is None` BEFORE this
# lookup, so an unregistered field only breaks once it is actually populated; it then
# falls to the `else` branch, the `json.dumps` guard raises, `_serialize` returns None
# and `store_collection` skips the write. The request still succeeds — the cache is
# simply dead.
#
# That happened. `profit_power` was added to CollectedTickerData on 2026-06-23 (e21d5b6e)
# and never registered here, so this ENTIRE tier wrote nothing for ~2 months: the service
# that populates it never returns None for a normal ticker, so every write failed. Note
# the author DID bump CACHE_SCHEMA_FLOOR that day for this very field — the floor was
# remembered and the registry forgotten. `growth_chart`, added two days earlier in
# e615bd21, was registered correctly, which is what makes this a slip rather than intent.
#
# `tests/test_ticker_data_cache.py::test_every_pydantic_field_is_registered` now fails
# the build on the next omission — the INVERSE of the older registry test, which only
# checked that entries present here are models and so could never see a missing one.
_PYDANTIC_FIELDS: Dict[str, Any] = {
    "analyst_analysis": AnalystAnalysisResponse,
    "holders_response": HoldersResponse,
    "revenue_breakdown": RevenueBreakdownResponse,
    "signal_of_confidence": SignalOfConfidenceResponse,
    "earnings": EarningsResponse,
    "snap_profitability": SnapshotItemResponse,
    "snap_health": SnapshotItemResponse,
    "snap_growth": SnapshotItemResponse,
    "snap_valuation": SnapshotItemResponse,
    "growth_chart": GrowthResponse,
    "profit_power": ProfitPowerResponse,
    # The SAME slip a third time, on launch day of the Caydex Fair Value Estimate
    # (2026-09-26, Sentry `/api/v1/research/generate`): the field was annotated `Any`, which
    # the guard cannot see, so it was never registered and every write was skipped.
    "caydex_dcf": DcfFairValueResponse,
}

# Flat dataclass fields → (class, [datetime field names needing ISO round-trip]).
#
# The class must be EXACTLY the type the producer returns — `_serialize` refuses any
# other. `industry_tam` was registered as `IndustryTAM` from the day this registry was
# written (2026-06-16), but its producer, `IndustryDossierService.get_or_compute_dossier`,
# has returned an `IndustryDossier` since 2026-05-21. The write succeeded (`asdict` takes
# any dataclass) and every read raised `IndustryTAM(**d)` → TypeError on the dossier's
# extra keys → MISS. Because `is_cached_collection_fresh` saw a fresh row, the pre-warmer
# skipped it, and every report on an equity with an FMP industry re-ran the full cold
# collection (found 2026-10-01). Superset or not, never register a "compatible" class:
# a narrower dict read into a wider class takes its defaults (`source_grain="industry"`)
# and turns a missing value into a confident one.
# `tests/test_ticker_data_cache.py::test_dataclass_registry_matches_each_producer` pins
# each entry to its producer's return annotation.
_DATACLASS_FIELDS: Dict[str, Any] = {
    "sector_aggregates": (SectorAggregates, ["computed_at"]),
    "industry_tam": (IndustryDossier, []),
}

# Concurrent-fetch dedup, keyed by ticker (module-level so it spans collector
# instances, which are created per ResearchAgent run).
_INFLIGHT: Dict[str, "asyncio.Future"] = {}

# The provenance stamp's key in `collected_data` — the name of the
# `CollectedTickerData.grounding_free` field, which `_serialize` writes as a plain JSON
# boolean. Migration 189 deletes every row where it is not exactly JSON `true`;
# tests/test_grounding_free_stamp.py pins the literal to the field and to that SQL.
GROUNDING_FREE_FIELD = "grounding_free"


def collection_is_grounding_free(raw: Any) -> bool:
    """Whether a RAW `collected_data` payload carries the post-retirement stamp.

    True only when the key holds exactly the JSON boolean true — written only by
    `_collect_fresh` in code with no Google Search grounding. A pre-retirement row (no key),
    False, "true", 1 or a non-dict payload → False, which every reader treats as a MISS.
    Pure, so the gate is testable without a database.
    """
    return isinstance(raw, dict) and raw.get(GROUNDING_FREE_FIELD) is True


# ── Serialization (fail-safe) ───────────────────────────────────────


def _serialize_computed(computed: Any) -> Any:
    """`computed` is a plain dict EXCEPT `recent_price_dates` (List[date]).
    Convert those dates to ISO strings; everything else is already JSON-safe."""
    if not isinstance(computed, dict):
        return computed
    out = dict(computed)
    rpd = out.get("recent_price_dates")
    if isinstance(rpd, list):
        out["recent_price_dates"] = [
            d.isoformat() if isinstance(d, (date, datetime)) else d for d in rpd
        ]
    return out


def _deserialize_computed(computed: Any) -> Any:
    if not isinstance(computed, dict):
        return computed
    out = dict(computed)
    rpd = out.get("recent_price_dates")
    if isinstance(rpd, list):
        parsed = []
        for s in rpd:
            try:
                parsed.append(date.fromisoformat(s) if isinstance(s, str) else s)
            except ValueError:
                parsed.append(s)
        out["recent_price_dates"] = parsed
    return out


def _serialize(out: Any) -> Optional[Dict[str, Any]]:
    """CollectedTickerData → JSON-clean dict, or None if it can't be made clean
    (in which case we simply don't cache — never raise)."""
    try:
        result: Dict[str, Any] = {}
        for f in dataclasses.fields(out):
            name = f.name
            val = getattr(out, name)
            if val is None:
                result[name] = None
            elif name in _PYDANTIC_FIELDS:
                # The growth chart's chat-only series (capex, operating cash flow — 2026-11-14)
                # are never read back from a collection (the report freezes the chart without
                # them; chat reads GrowthService itself): ~25 KB a row of dead weight.
                exclude = set(GROWTH_CHAT_ONLY_SERIES) if name == "growth_chart" else None
                result[name] = val.model_dump(mode="json", exclude=exclude)
            elif name in _DATACLASS_FIELDS:
                cls, dt_fields = _DATACLASS_FIELDS[name]
                if type(val) is not cls:
                    # A row the reader cannot rebuild as the same type must never be
                    # written: it reads as a MISS while the freshness probe calls it fresh.
                    raise TypeError(
                        f"{name} holds {type(val).__name__}; _DATACLASS_FIELDS "
                        f"registers {cls.__name__}"
                    )
                d = dataclasses.asdict(val)
                for k in dt_fields:
                    if isinstance(d.get(k), (datetime, date)):
                        d[k] = d[k].isoformat()
                result[name] = d
            elif name == "computed":
                result[name] = _serialize_computed(val)
            else:
                result[name] = val
        # Guarantee JSON-clean WITHOUT default=str (which would silently stringify
        # an unexpected type and round-trip wrong). A raise here → don't cache.
        json.dumps(result)
        return result
    except Exception as e:
        # ERROR, not warning, and it says what the CONSEQUENCE is. The old line named
        # neither the ticker nor the effect, so a reader could not tell that the whole
        # 24h tier was dead — which is exactly how the profit_power omission survived
        # two months while this fired on every single write.
        logger.error(
            "ticker_data_cache serialize failed — CACHE WRITE SKIPPED, this tier is "
            "returning nothing: %s: %s. A field on CollectedTickerData is missing from "
            "_PYDANTIC_FIELDS/_DATACLASS_FIELDS, or registered there under the wrong class.",
            type(e).__name__, e, exc_info=True,
        )
        return None


def _deserialize(data: Dict[str, Any], field_names: set) -> Optional[Any]:
    """JSON dict → CollectedTickerData, or None on any failure / incomplete
    reconstruction (→ treated as a cache miss). `field_names` is the live set of
    dataclass field names so a removed field in stale data degrades to a miss."""
    try:
        from app.services.agents.ticker_report_data_collector import (
            CollectedTickerData,
        )

        kwargs: Dict[str, Any] = {}
        for name, val in data.items():
            if name not in field_names:
                continue  # field no longer on the dataclass → skip (fail-safe)
            if val is None:
                kwargs[name] = None
            elif name in _PYDANTIC_FIELDS:
                kwargs[name] = _PYDANTIC_FIELDS[name].model_validate(val)
            elif name in _DATACLASS_FIELDS:
                cls, dt_fields = _DATACLASS_FIELDS[name]
                d = dict(val)
                for k in dt_fields:
                    if isinstance(d.get(k), str):
                        d[k] = datetime.fromisoformat(d[k])
                kwargs[name] = cls(**d)
            elif name == "computed":
                kwargs[name] = _deserialize_computed(val)
            else:
                kwargs[name] = val

        out = CollectedTickerData(**kwargs)
        # Trust only a structurally-complete reconstruction.
        if not out.profile or not out.computed:
            logger.warning(
                "ticker_data_cache deserialize incomplete (missing profile/"
                "computed) — treating as miss"
            )
            return None
        return out
    except Exception as e:
        logger.warning(
            "ticker_data_cache deserialize failed: %s: %s", type(e).__name__, e
        )
        return None


# ── Supabase read / write (fail-safe) ───────────────────────────────


async def get_cached_collection(ticker: str) -> Optional[Any]:
    """Return a FRESH persona-neutral CollectedTickerData for `ticker` if a
    cache row is < 24h old and on/after the schema floor, else None."""
    ticker = ticker.upper().strip()

    def _query() -> Optional[Dict[str, Any]]:
        try:
            supabase = get_supabase()
            row = (
                supabase.table(TABLE_NAME)
                .select("collected_data, cached_at")
                .eq("ticker", ticker)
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
            if not is_cache_fresh(cached_at):
                logger.info("ticker_data_cache STALE/PRE-FLOOR for %s", ticker)
                return None
            data = entry.get("collected_data")
            return data if isinstance(data, dict) else None
        except Exception as e:
            logger.warning(
                "ticker_data_cache read failed for %s: %s: %s",
                ticker, type(e).__name__, e,
            )
            return None

    data = await asyncio.to_thread(_query)
    if data is None:
        return None

    # On the RAW payload, BEFORE `_deserialize`: a pre-retirement row has no stamp, and
    # deserializing it would only drop its removed grounded fields while keeping what was
    # baked from them (`price_action_partial`'s grounded catalyst). Fresh by the clock is
    # not enough — that code wrote these rows after CACHE_SCHEMA_FLOOR (see the field).
    if not collection_is_grounding_free(data):
        logger.warning(
            "ticker_data_cache row for %s is a pre-retirement collection (no %s stamp — "
            "possibly Google Search grounded) — treating as a miss; the fresh collection "
            "overwrites it", ticker, GROUNDING_FREE_FIELD,
        )
        return None

    # Deserialize off the event loop too — it touches Pydantic validation which
    # can be non-trivial for big payloads.
    from app.services.agents.ticker_report_data_collector import CollectedTickerData
    field_names = {f.name for f in dataclasses.fields(CollectedTickerData)}
    out = await asyncio.to_thread(_deserialize, data, field_names)
    if out is not None and not _built_under_current_dcf(out):
        # A collection carries the DCF it was built with — the estimate, the fair value and
        # valuation derived from it, and the `dcf_source` stamp on the Wall Street partial.
        # Served across a DCF_ENABLED flip, it would build a report under the OTHER setting
        # (an estimate the kill switch just withdrew, or FMP's DCF beside the Caydex tab)
        # for up to a day. Same rule as the report caches: a mismatch is a miss. The same
        # goes for an estimate computed by another DCF model version.
        logger.info(
            "ticker_data_cache DCF-SOURCE/MODEL MISMATCH for %s — treating as a miss", ticker,
        )
        return None
    if out is not None:
        logger.info("ticker_data_cache HIT for %s", ticker)
    return out


def _built_under_current_dcf(out: Any) -> bool:
    """Whether a cached collection was built under the current DCF setting — and, while the
    Caydex estimate is on (settings.DCF_ENABLED), by the current model. A row that predates
    the source stamp was built with FMP's DCF.

    The model half: the collection freezes the estimate it was built with (`caydex_dcf`, the
    fair value and valuation derived from it, the Wall Street card's copy). Served across a
    `MODEL_VERSION` bump it would build today's reports from yesterday's model — v1's
    "company changed shape" refusal on STX beside the Analysis tab's v2 value — until the
    close. So an estimate of any other version (or none readable) is a miss. A collection
    with NO estimate stays a hit: it carries no version, and its source stamp is checked
    above. The freshness probe (`is_cached_collection_fresh`) cannot see this — it reads
    `cached_at` only — so after a bump the pre-warmer may skip a ticker whose first real
    read then re-collects: the same one-close-cycle window as the grounding stamp.
    The FREE report caches are deliberately NOT invalidated by a bump (a miss there charges
    the next opener 20 credits); their rows age out at the close. The paid deep door's reuse
    does skip an older model (dcf_report_gate.report_dcf_model_is_current).
    """
    partial = getattr(out, "wall_street_consensus_partial", None)
    if not report_dcf_source_matches(
        {"wall_street_consensus": partial if isinstance(partial, dict) else {}}
    ):
        return False
    from app.config import settings

    if not settings.DCF_ENABLED:
        return True
    # Lazy: the service pulls in the FMP / FRED clients and Supabase at import.
    from app.services.dcf_fair_value_service import MODEL_VERSION

    # After `_deserialize` the field is a DcfFairValueResponse; the Wall Street partial holds
    # its `model_dump()` dict. Both are read, so neither copy can carry an older model.
    estimates = [getattr(out, "caydex_dcf", None)]
    if isinstance(partial, dict):
        estimates.append(partial.get("caydex_fair_value"))
    versions = [_estimate_model_version(e) for e in estimates if e is not None]
    stale = [v for v in versions if v != MODEL_VERSION]
    if stale:
        logger.info(
            "ticker_data_cache DCF-MODEL MISMATCH for %s — the collection holds an estimate "
            "built by %s, the current model is %s",
            getattr(out, "ticker", "?"), ", ".join(map(repr, stale)), MODEL_VERSION,
        )
        return False
    return True


def _estimate_model_version(estimate: Any) -> Any:
    """`model_version` of a stored estimate — a DcfFairValueResponse or its dumped dict.
    Anything else reads as None, which never equals a real version (fail closed: a miss)."""
    if isinstance(estimate, dict):
        return estimate.get("model_version")
    return getattr(estimate, "model_version", None)


async def is_cached_collection_fresh(ticker: str) -> bool:
    """Whether a FRESH cache row exists for `ticker`, WITHOUT reading the payload.

    ⚠️ Use this — never `get_cached_collection(...) is not None` — whenever the answer you
    want is "do I need to collect?" rather than "give me the data".

    `collected_data` is the largest row in the database: measured in production it averages
    ~930 KB and peaks at ~1.4 MB (10 years of statements, price history, news, holders,
    segments, peers, plus eleven nested Pydantic response objects). `warm_ticker_collection`
    called the full reader on its fast path and threw the result away, so the steady state —
    the hourly pre-warmer across 20 tickers, plus `POST /stocks/{ticker}/prewarm-report`,
    which iOS fires on EVERY detail-view open — paid ~930 KB and a full Pydantic
    deserialization to look at one timestamp. `cached_at` alone is ~40 bytes.

    Degrades to False on any error, exactly like a cache MISS, so a probe failure can only
    cost a redundant collection — never a wrong answer.

    ⚠️ It does NOT see the provenance stamp (`collection_is_grounding_free`), by design — that
    lives in the payload. So a PRE-RETIREMENT row (written by the grounded code, after
    CACHE_SCHEMA_FLOOR) probes FRESH here while `get_cached_collection` reads it as a miss:
    the pre-warmer skips that ticker for the rest of the close cycle. Nothing grounded is
    ever served — the first real read misses, re-collects and overwrites the row with a
    stamped one — and migration 189 deletes every unstamped row outright. The window is one
    close cycle after the deploy; every row the current code writes is stamped
    (`_serialize_readable` refuses an unstamped one), so the mismatch cannot recur.
    """
    ticker = ticker.upper().strip()

    def _query() -> bool:
        try:
            row = (
                get_supabase()
                .table(TABLE_NAME)
                .select("cached_at")
                .eq("ticker", ticker)
                .limit(1)
                .execute()
            )
            if not row.data:
                return False
            cached_at_str = row.data[0].get("cached_at")
            if not cached_at_str:
                return False
            cached_at = datetime.fromisoformat(cached_at_str.replace("Z", "+00:00"))
            return is_cache_fresh(cached_at)
        except Exception as e:
            logger.warning(
                "ticker_data_cache freshness probe failed for %s: %s: %s",
                ticker, type(e).__name__, e,
            )
            return False

    return await asyncio.to_thread(_query)


def _serialize_readable(ticker: str, out: Any) -> Optional[Dict[str, Any]]:
    """`_serialize`, then read the payload back exactly as `get_cached_collection` will.

    A row that serializes but cannot be read back is worse than no row: every read
    MISSES while `is_cached_collection_fresh` reports it fresh, so the pre-warmer skips
    the ticker and every report re-runs the cold collection — the `industry_tam`
    outage (see `_DATACLASS_FIELDS`). One extra deserialization per write (at most
    once per ticker per close cycle) buys the guarantee that a fresh row is a usable row.
    """
    payload = _serialize(out)
    if payload is None:
        return None
    # The reader's first check is the provenance stamp, so an unstamped payload is a row
    # that would never read back. Only `_collect_fresh` stamps a collection; reaching this
    # means some other producer was cached — a bug, so ERROR.
    if not collection_is_grounding_free(payload):
        logger.error(
            "ticker_data_cache write SKIPPED for %s — the collection has no %s stamp, so "
            "every read would miss it; only TickerReportDataCollector._collect_fresh may "
            "produce a cached collection", ticker, GROUNDING_FREE_FIELD,
        )
        return None
    if _deserialize(payload, {f.name for f in dataclasses.fields(out)}) is None:
        logger.error(
            "ticker_data_cache write SKIPPED for %s — the payload does not read back "
            "(reason in the preceding deserialize warning); a fresh-but-unreadable row "
            "would make every read miss while the pre-warmer skips the ticker",
            ticker,
        )
        return None
    return payload


async def store_collection(ticker: str, out: Any) -> bool:
    """Write/refresh the cache row. Fire-and-forget: failures are logged, never
    raised, and a payload that fails to serialize OR to read back skips the write.

    Returns whether the row was written. A superseding re-collect reads it (2026-12-24): one
    whose row was not written replaced nothing, so it counts as a failed refresh
    (`report_supersession.refresh_failed_recently`)."""
    ticker = ticker.upper().strip()
    payload = await asyncio.to_thread(_serialize_readable, ticker, out)
    if payload is None:
        logger.warning(
            "ticker_data_cache write SKIPPED for %s (serialize/read-back failed) — every "
            "subsequent read for this ticker will MISS and re-run the full collection",
            ticker,
        )
        return False

    def _upsert() -> bool:
        try:
            get_supabase().table(TABLE_NAME).upsert(
                {
                    "ticker": ticker,
                    "collected_data": payload,
                    # When the collection STARTED: one that crossed 18:00 ET holds the
                    # previous close, and stamped with the write time it read as fresh for the
                    # whole next session. It reads as stale here, and the next collection
                    # starts after the boundary, so the pre-warmer cannot loop.
                    "cached_at": freshness_stamp(payload.get("meta", {}).get("collected_at")
                                                 if isinstance(payload.get("meta"), dict) else None),
                },
                on_conflict="ticker",
                # postgrest-py defaults every write to returning=representation, so this
                # echoed the ~930 KB payload straight back and made each cold collection pay
                # for it twice. Nothing reads the result.
                returning="minimal",
            ).execute()
            logger.info("ticker_data_cache UPSERTED for %s", ticker)
            return True
        except Exception as e:
            logger.warning(
                "ticker_data_cache upsert failed for %s: %s: %s",
                ticker, type(e).__name__, e,
            )
            return False

    return await asyncio.to_thread(_upsert)


# ── Cache-or-collect with in-flight dedup ───────────────────────────


async def get_or_collect(ticker: str, fetch_fresh, *, paid: bool = False) -> Any:
    """Return the persona-neutral CollectedTickerData for `ticker` from cache, or
    run `fetch_fresh()` (async callable → CollectedTickerData), store it, and
    return it. Concurrent first-callers for the same ticker share one fetch.

    `paid` is set only by `TickerReportDataCollector.collect()`, i.e. the two report doors'
    paid runs: for them a stored collection that a newer reported quarter has SUPERSEDED is
    collected again (`_collection_for_paid_run`, report_supersession). Every other caller (the
    pre-warmer) keeps the clock-only rule.

    The returned object is persona-NEUTRAL; the caller applies its persona."""
    ticker = ticker.upper().strip()

    cached = await get_cached_collection(ticker)
    if cached is not None:
        if paid:
            return await _collection_for_paid_run(ticker, fetch_fresh, cached)
        return cached

    inflight = _INFLIGHT.get(ticker)
    if inflight is not None:
        return await asyncio.shield(inflight)  # a concurrent caller is already fetching this ticker

    return await _collect_and_store(ticker, fetch_fresh)


async def _collection_for_paid_run(ticker: str, fetch_fresh, stored: Any) -> Any:
    """`stored`, unless a newer reported quarter has superseded it: then a new collection.

    Positive evidence only (report_supersession): the stored collection's own `earnings` holds a
    reported quarter, and the earnings feed now reports one at least
    `MIN_NEWER_QUARTER_DAYS` newer from a complete build. Anything unknown keeps `stored`, exactly
    as before 2026-12-24. The new collection replaces the row for every later caller (both doors,
    every persona, chat), so this happens about once per ticker per release. A new collection that
    fails or comes back partial never costs this run its report: it gets `stored`, and so does
    every paid run waiting on it here.

    A re-collect already running is JOINED before the cooldown is read, so a caller arriving
    during it gets the new collection, not the stored one."""
    frozen = report_supersession.newest_reported_quarter(getattr(stored, "earnings", None))
    if frozen is None:
        return stored
    current = await report_supersession.current_reported_quarter(ticker, step="collection")
    if not report_supersession.superseded_by(frozen, current):
        return stored

    inflight = _INFLIGHT.get(ticker)
    if inflight is not None:
        try:
            got = await asyncio.shield(inflight)
        except Exception as e:
            logger.warning(
                "[report-collection-superseded] ticker=%s: the collection already running failed "
                "(%s: %s) — this paid run uses the stored one", ticker, type(e).__name__, e,
            )
            return stored
        lost = getattr(got, "degraded_sections", None)
        if lost:
            logger.warning(
                "[report-collection-superseded] ticker=%s: the collection already running lost "
                "%s — this paid run uses the stored complete one", ticker, lost,
            )
            return stored
        return got

    if report_supersession.refresh_in_cooldown(ticker):
        logger.warning(
            "[report-collection-superseded] ticker=%s: the stored collection holds results "
            "through %s and the earnings feed reports %s, but this ticker was collected again "
            "less than %d min ago — not collecting again yet", ticker, frozen, current,
            report_supersession.REFRESH_COOLDOWN_SECONDS // 60,
        )
        # That collection may be the row by now: it can have been stored after this run read.
        again = await get_cached_collection(ticker)
        return again if again is not None else stored

    logger.info(
        "[report-collection-superseded] ticker=%s: the stored collection holds reported results "
        "through the quarter ending %s; the earnings feed now reports the quarter ending %s — "
        "collecting again for this paid run", ticker, frozen, current,
    )
    return await _collect_and_store(ticker, fetch_fresh, stored=stored)


async def _collect_and_store(ticker: str, fetch_fresh, *, stored: Any = None) -> Any:
    """Lead ONE collection of `ticker` for every caller that joins it through `_INFLIGHT`, and
    store it unless it lost a section.

    `stored` is set only for a superseding re-collect (`_collection_for_paid_run`): the complete
    collection it replaces. Then a collection that raises or comes back partial is not stored and
    THIS caller gets `stored`; the joiners get the real outcome, as from any collection (a paid
    run that joined through `_collection_for_paid_run` falls back to its own stored one, and a run
    whose own read missed is never handed a collection it did not read). The finished attempt
    starts the ticker's cooldown (report_supersession.note_refresh_attempt), and counts as a
    refresh only when the new collection was complete AND its row was written."""
    loop = asyncio.get_running_loop()
    fut: "asyncio.Future" = loop.create_future()
    _INFLIGHT[ticker] = fut
    refreshed: Optional[bool] = None   # set by every exit except a cancel
    try:
        out = await fetch_fresh()
        # A collection whose Financials sections were REFUSED (their service served a
        # partial build — see ticker_report_data_collector._refuse_degraded_financials)
        # is fine to use for THIS request: the section is absent, never wrong. Persisting
        # it would keep the section absent for every persona until the next close.
        degraded_sections = getattr(out, "degraded_sections", None)
        if degraded_sections:
            refreshed = False
            if stored is not None:
                logger.warning(
                    "[report-collection-superseded] ticker=%s: the new collection lost %s — not "
                    "stored; this paid run uses the stored complete one",
                    ticker, degraded_sections,
                )
            else:
                logger.warning(
                    "ticker_data_cache write SKIPPED for %s — degraded sections %s; the next "
                    "request re-collects",
                    ticker, degraded_sections,
                )
        else:
            refreshed = (await store_collection(ticker, out)) is True
            if stored is not None and not refreshed:
                logger.warning(
                    "[report-collection-superseded] ticker=%s: the new collection could not be "
                    "stored — this paid run and the runs waiting on it use it; later paid runs "
                    "keep the stored one until the cooldown ends", ticker,
                )
        if not fut.done():
            fut.set_result(out)
        if degraded_sections and stored is not None:
            return stored
        return out
    except asyncio.CancelledError:
        # CancelledError is BaseException (NOT Exception), so it would skip the
        # handler below and leave `fut` unresolved — every attached waiter
        # (`return await inflight` above), including a real report's collect(),
        # would then hang forever (and a warm waiter would leak its
        # _WARM_SEMAPHORE slot) when a fire-and-forget owner (prewarm task) is
        # cancelled on shutdown/redeploy. Hand waiters a NORMAL exception so they
        # fail fast through their own error/refund path, then re-raise our cancel.
        if not fut.done():
            fut.set_exception(RuntimeError("ticker collection was cancelled"))
            fut.exception()  # mark retrieved — see the Exception arm
        raise
    except Exception as e:
        if not fut.done():
            fut.set_exception(e)
            # Mark the exception retrieved. The owner re-raises `e` on its own frame (a
            # superseding re-collect logs it and returns `stored` instead) and is the
            # only party that has to see it; when NO waiter ever attached, the
            # future is garbage-collected unread and asyncio logs "Future exception was
            # never retrieved" with a full traceback at ERROR (5 per 2 h on Railway,
            # 2026-09-11 — every one a Sentry event). Attached waiters are unaffected:
            # their `await` still raises the stored exception.
            fut.exception()
        if stored is not None:
            refreshed = False
            logger.warning(
                "[report-collection-superseded] ticker=%s: the new collection failed (%s: %s) — "
                "this paid run uses the stored one",
                ticker, type(e).__name__, e, exc_info=True,
            )
            return stored
        raise
    finally:
        _INFLIGHT.pop(ticker, None)
        if stored is not None and refreshed is not None:
            report_supersession.note_refresh_attempt(ticker, refreshed=refreshed)


# ── On-view / scheduled pre-warm helper ─────────────────────────────
# Distinct-ticker concurrency cap so a burst of detail-view opens on MANY
# different tickers can't trigger that many simultaneous _collect_fresh fan-outs
# at once (same-ticker already collapses via _INFLIGHT). Lazily built inside the
# loop so it binds to the running event loop.
_WARM_SEMAPHORE: Optional["asyncio.Semaphore"] = None

# Symbols whose warm was skipped because the report collector cannot serve their asset
# class. Once-per-process INFO so the hourly pre-warmer does not re-announce ^GSPC every
# cycle; a set (not a TTL) because the classification of a symbol never changes.
_NON_EQUITY_WARM_SKIPPED: set = set()


# Ticker → monotonic time of a warm whose collection lost a section. Such a collection is never
# stored, so without this every detail-view open re-ran the whole ~20-call fan-out for as long
# as a market-wide outage lasted (2026-12-20). WARM PATH ONLY: a paid report always collects.
_WARM_DEGRADED_AT: Dict[str, float] = {}
_WARM_DEGRADED_COOLDOWN_SECONDS = 1800


def _warm_in_cooldown(ticker: str) -> bool:
    at = _WARM_DEGRADED_AT.get(ticker)
    return at is not None and time.monotonic() - at < _WARM_DEGRADED_COOLDOWN_SECONDS


def _note_warm_outcome(ticker: str, out: Any) -> None:
    """Start (or clear) the ticker's cooldown, and drop the expired ones."""
    now = time.monotonic()
    for key in [k for k, at in _WARM_DEGRADED_AT.items()
                if now - at >= _WARM_DEGRADED_COOLDOWN_SECONDS]:
        del _WARM_DEGRADED_AT[key]
    lost = getattr(out, "degraded_sections", None)
    if not lost:
        _WARM_DEGRADED_AT.pop(ticker, None)
        return
    _WARM_DEGRADED_AT[ticker] = now
    logger.info(
        "ticker_data_cache warm for %s lost %s and was not stored — next warm in %d min at the "
        "earliest (a report still collects on demand)",
        ticker, ", ".join(sorted({str(s) for s in lost})), _WARM_DEGRADED_COOLDOWN_SECONDS // 60,
    )


def _get_warm_semaphore() -> "asyncio.Semaphore":
    global _WARM_SEMAPHORE
    if _WARM_SEMAPHORE is None:
        from app.config import settings
        _WARM_SEMAPHORE = asyncio.Semaphore(
            max(1, settings.REPORT_PREWARM_DETAIL_CONCURRENCY)
        )
    return _WARM_SEMAPHORE


async def warm_ticker_collection(ticker: str) -> None:
    """Best-effort warm of the persona-neutral ticker_data_cache for `ticker`.

    Reuses get_or_collect → freshness-guarded (close-aligned) + _INFLIGHT-deduped,
    so it is idempotent: at most ONE _collect_fresh per ticker per close cycle no
    matter how many detail-view opens trigger it — and at most one per
    _WARM_DEGRADED_COOLDOWN_SECONDS while its collections lose a section (those are
    never stored). Bounded across DISTINCT tickers by _WARM_SEMAPHORE. NEVER raises — a failed/dropped warm simply falls back to
    on-demand collection when a report actually runs. Used by the on-view prewarm
    endpoint AND the scheduled pre-warmer.
    """
    try:
        # Normalize INSIDE the try so the "never raises" contract holds even for
        # a non-str input (e.g. a malformed RPC row).
        ticker = ticker.upper().strip()
        # Equity-only. `get_top_watchlist_tickers` now carries indices, coins and commodity
        # pairs, and the report collector hard-fails on anything without a company profile:
        # ^GSPC / BTCUSD / ETHUSD / SOLUSD / DOGEUSD each cost ~20 FMP calls, nine
        # "Invalid ticker symbol" collectors, a 402 on `historical` and FINRA/Nasdaq errors
        # (~15 WARNINGs per symbol per hourly cycle, measured on Railway 2026-09-11) before
        # raising "No company profile found". ETFs classify as "stock" here on purpose — they
        # carry a profile and the collector degrades rather than fails, and a real report
        # request would collect exactly the same thing. A bare "BTC" is the Grayscale ETF
        # (asset_class.py), so include_bare_coins stays False.
        asset_class = detect_asset_class(ticker)
        if asset_class != "stock":
            if ticker not in _NON_EQUITY_WARM_SKIPPED:
                _NON_EQUITY_WARM_SKIPPED.add(ticker)
                logger.info(
                    "ticker_data_cache warm skipped for %s (%s — the report collector is "
                    "equity-only; logged once per process)", ticker, asset_class,
                )
            return
        # Fast path: already fresh → don't even take a slot (steady state).
        # Probes `cached_at` ONLY. This used to call `get_cached_collection`, which selects
        # `collected_data` too — a ~930 KB read plus a full Pydantic deserialization, on every
        # hourly pre-warm tick and every ticker-detail open, purely to discard it.
        if await is_cached_collection_fresh(ticker) or _warm_in_cooldown(ticker):
            return
        # Lazy imports break the cycle (collector imports this module).
        from app.integrations.fmp import get_fmp_client
        from app.services.agents.ticker_report_data_collector import (
            TickerReportDataCollector,
        )

        async with _get_warm_semaphore():
            if _warm_in_cooldown(ticker):       # another warm of it finished while we queued
                return
            collector = TickerReportDataCollector(fmp=get_fmp_client())
            # get_or_collect re-checks freshness + _INFLIGHT inside the slot
            # (handles the race where it became fresh while we queued).
            out = await get_or_collect(ticker, lambda: collector._collect_fresh(ticker))
            _note_warm_outcome(ticker, out)
        # Says only what it KNOWS. This used to read "ticker_data_cache WARMED
        # (prewarm)", which is emitted after the collection runs and claims nothing
        # about whether the write landed — so while the tier was dead (see
        # _PYDANTIC_FIELDS) this line reported success on every one of the ~24 wasted
        # cold collections per ticker per day. The write outcome is logged where it is
        # actually known: `ticker_data_cache UPSERTED` on success, or the SKIPPED
        # warning in store_collection. Do not reintroduce a success claim here.
        logger.info("ticker_data_cache collection COMPLETE (prewarm) for %s", ticker)
    except Exception as e:
        logger.warning(
            "warm_ticker_collection failed for %s: %s: %s",
            ticker, type(e).__name__, e,
        )
