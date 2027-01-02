"""
TickerReportDataCollector — single source of truth for the **non-AI**
portions of TickerReportResponse.

Both pipelines depend on this module:
  - TickerReportService (`/stocks/{ticker}/report` — single-pass)
  - ResearchAgent       (`/research/generate` — agentic loop)

Responsibilities:
  1. Fetch every FMP endpoint the report needs in parallel
  2. Reuse AnalystService + HoldersService so the report shows the same
     numbers as TickerDetailView's Analyst/Holders tabs
  3. Compute derived metrics (Altman Z, growth rates, CAGR, etc.) with
     explicit None / 0.0 fallbacks for missing inputs — no infinity, no
     divide-by-zero masking, no synthetic placeholders that look like
     real data
  4. Build the deterministic report sections (insider transactions,
     wall street consensus, hedge fund flow, key management roster,
     price-action event detection, revenue segments) directly from real
     FMP / service data
  5. Provide a single `assemble_report` entry point that merges the
     deterministic sections with whatever narrative + scoring the AI
     layer produced

Honest-placeholder policy:
  - Numeric fields default to 0.0 / 0 / [] when their source is missing.
  - String narrative fields the AI is supposed to write get a literal
    "Data unavailable for this ticker." until Stage B narrative gen
    runs (Phase 2).
  - The collector logs (with type + message) which FMP endpoint failed,
    so production debugging shows the real cause instead of silent
    fabrication.
"""

from __future__ import annotations

import asyncio
import bisect
import copy
import json
import logging
import math
import re
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone

import httpx

# Volatility-relative price-move math now lives in ONE shared leaf module
# (also imported by the pure materiality gate + the σ precompute). Re-imported
# here under the original names so `_build_price_action` is unchanged.
from app.services.sector_benchmark_lookup import (
    CALENDAR_QUARTER_PERIOD_TYPE,
    BenchmarkLookupFailed,
    fs_industry_only,
    lookup_failed,
)
from app.utils.macro_threat import MACRO_UNAVAILABLE_PREFIX
from app.utils.margins import (
    free_cash_flow_reading, revenue_backed_margin, suspect_newest_gross_margin_date,
)
from app.utils.market_cap_currency import currencies_differ, statement_currency_market_cap
from app.utils.market_hours import session_trading_date
from app.utils.period_labels import (
    annual_benchmark_key, annual_fiscal_year, calendar_quarter_key, newest_filing_per_date,
)
from app.services.financials_metric_gate import (
    CURRENT_RATIO,
    DEBT_TO_EQUITY,
    GATED_METRICS,
    INTEREST_COVERAGE,
    QUICK_RATIO,
    SCORE_EXCLUDED_ROWS,
    company_metric_applicable,
    comparable_peer_metrics,
    excluded_from_industry_median,
    is_mixed_lender_industry,
    liquidity_ratios_applicable,
    peer_median_comparable,
    peer_metric_applicable,
    resolve_payment_network,
    resolve_withheld_company_rows,
    score_excluded_rows,
    GROSS_REVENUE_CUSTODIANS,
    normalize_ticker,
    trailing_interest_row,
    without_excluded_metrics,
    withheld_company_rows,
)
from app.services._earnings_common import eps_digit_shift_suspect
from app.services.company_shares_service import get_company_shares_service
from app.utils.depositary_shares import may_be_ads
from app.utils.share_classes import least_cap
from app.services.price_volatility import (  # noqa: E402  (import-after-import block)
    _BASELINE_DAYS,
    _BIG_MOVE_Z,
    _DEFAULT_WINDOW,
    _EVAL_WINDOWS,
    _compute_price_volatility,
    _daily_returns,
    _std_dev_pop,
    _tier_for_z,
    _z_score_for_window,
    FLOOR_SESSION_RECENCY_DAYS,
    FLOOR_SINGLE_SESSION,
    TIER_NOTABLE,
    TIER_RANK,
    effective_tier,
    max_session_move,
)
from pathlib import Path
from typing import (
    Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Set, Tuple,
)

from app.config import settings
from app.integrations.fmp import FMPClient, get_fmp_client
from app.services.dcf_report_gate import current_dcf_source, strip_caydex_if_disabled
from app.services.report_degradation import GROUNDING_FREE_KEY
from app.utils.period_labels import quarterly_period_label
from app.utils.currency import currency_code, money_prefix
from app.services._analyst_common import analyst_is_usable
from app.schemas.analyst import (
    AnalystAnalysisResponse,
    AnalystConsensus,
)
from app.schemas.holders import HoldersResponse
from app.schemas.revenue_breakdown import RevenueBreakdownResponse
from app.schemas.signal_of_confidence import SignalOfConfidenceResponse
from app.schemas.earnings import EarningsResponse
from app.schemas.stock_overview import SnapshotItemResponse
from app.schemas.growth import GROWTH_CHAT_ONLY_SERIES, GrowthResponse
from app.schemas.profit_power import ProfitPowerResponse
from app.schemas.dcf_fair_value import DcfFairValueResponse
from app.services._insider_common import (
    INSIDER_MAX_PAGES,
    INSIDER_PAGE_SIZE,
    VALUE_ESTIMATED,
    VALUE_UNPRICED,
    classify_insider_transaction,
    clean_role_title,
    close_lookup,
    count_insider_trades,
    distinct_trades,
    ensure_insider_label,
    insider_count_text,
    insider_percent_base,
    insider_prompt_notes,
    insider_row_date,
    insider_row_shares,
    insider_row_value,
    insider_split_days,
    insider_split_rows,
    insider_window_cutoff,
    is_ceo_role,
    is_equity_line,
    is_informative,
    merge_same_day_trades,
    needs_close,
    new_split_steps,
    _display_name,
    normalize_insider_name,
    prepare_insider_rows,
    prices_per_share,
    priced_close_lookup,
    read_ads_ratio,
    restated_share_count,
    share_class_multiple,
    split_days_of,
    split_steps,
    _ENTITY_RE,
    _NOT_SITTING_RE,
    _normalize_cik,
)
from app.services.corporate_actions_service import (
    corporate_actions_source, history_in_todays_shares, with_live_bar,
)
from app.services.free_float import (
    company_count, newest_float_row, read_float_row, same_count, short_percent_of_float,
)
from app.services.short_interest_basis import on_one_share_basis, restate_short_interest_for_splits
from app.services._insider_holdings import (
    holding_value,
    in_todays_shares,
    insider_holdings_from_rows,
    roster_from_holdings,
    unlisted_filers,
    without_former_insiders,
)
from app.services.sector_aggregates_service import (
    SectorAggregates,
    get_sector_aggregates,
)
from app.services.agents.persona_scoring import compute_quality_score
from app.services.price_service import price_source
from app.services.price_window import normalize_history

logger = logging.getLogger(__name__)


# NOTE: the user-facing "Key Vitals" feature has been removed (iOS UI + client
# DTOs/schema deleted). This internal layer is emitted under the JSONB key
# `_scoring_inputs` (legacy alias `key_vitals` in reports cached before the
# rename) and is stripped from every client response —
# `patch_legacy_price_action` pops it on the raw-return paths, and the schema
# `model_dump` drops it on the validated path — so it is NOT part of the iOS
# contract.
#
# It is RETAINED as an internal, server-only scoring substrate:
#   • persona_scoring.compute_quality_score() rolls the 8 vital scores into the
#     report's quality_score / overall_score (the headline persona rating);
#   • research_service derives fair_value_estimate, the Buy/Hold/Sell
#     recommendation, and moat/valuation analysis from it;
#   • narrative_prompts pulls the insider key-insight from it.
# These derivations are cheap pure functions over already-collected data (no
# extra FMP/Gemini calls), so they stay. Do NOT surface it to clients.


DISCLAIMER = (
    "This analysis is for educational purposes only and does not constitute "
    "financial advice. AI-generated content may be inaccurate. Always conduct "
    "your own research and consult with a qualified financial advisor before "
    "making investment decisions."
)

# Persona key (backend) → agent tag (frontend enum).
# Swift's ReportAgentPersona exposes buffett/wood/lynch/ackman. iOS still maps
# the legacy "dalio" tag → .ackman for reports cached before this rename.
_AGENT_MAP: Dict[str, str] = {
    "warren_buffett": "buffett",
    "cathie_wood": "wood",
    "peter_lynch": "lynch",
    "bill_ackman": "ackman",
    "michael_burry": "burry",
}


# ── Macro indicators ──────────────────────────────────────────────────
#
# Per-request snapshot of the macro signals that anchor the Macro & Geopolitical
# module's risk factors.
#
# ⚠️ THIS LIST IS NOT A LIST OF FMP SYMBOLS ANY MORE, AND THAT IS THE WHOLE POINT.
#
# It used to be `("CLUSD","GCUSD","HGUSD","SIUSD","^VIX","^TNX","DXY","EURUSD",
# "USDJPY","USDCNY")`, fetched with `stock-price-change` + `quote`. Under FMP's
# 2026-09-03 enforcement that produced **zero** rows on **every** report, and it was
# dead on TWO independent axes — fixing either one alone changes nothing:
#
#   1. **The ENDPOINT.** `stock-price-change` belongs to the "Real-time Market Data"
#      package, which is not on the Order Form. `get_stock_price_change` swallowed the
#      refusal into `{}` (`fmp.py`), so `_one()` returned None for all ten and the
#      builder short-circuited on an empty list.
#   2. **The SYMBOLS.** `_raise_if_not_entitled` enforces separately on the symbol for
#      `historical-price-eod` and `historical-chart`, so re-pointing at the entitled
#      history endpoint would 402 for 9 of the 10 anyway.
#      `tests/test_fmp_entitlement_guard.py` already pins that.
#
# So each series now names a source that is actually licensed, and four of the original
# ten are simply gone because NOTHING read them (`SIUSD`, `EURUSD`, `USDJPY`, `USDCNY`
# appeared only in the tuple — 40% of the fan-out was pure waste).
#
# Copper is dropped rather than re-pointed: its only proxies are futures-based, and
# `documents/legal/fmp-16-datasets-build-or-free.md` rules those out because they lie
# (measured 5.5Y drift vs the underlying: CPER +11pp, and the same class of instrument
# gives USO +202pp vs WTI and UNG −70pp vs Henry Hub).
#
# The keys are deliberately NOT the old FMP tickers. A row keyed `"^VIX"` that actually
# carries SPY realized volatility is exactly the kind of quiet mislabelling this whole
# phase exists to remove.
_MacroSpec = NamedTuple(
    "_MacroSpec",
    [("key", str), ("label", str), ("source", str), ("ref", str)],
)

_MACRO_SERIES: Tuple[_MacroSpec, ...] = (
    # WTI crude — energy costs, inflation pass-through.
    # FRED/EIA spot: no copyright notice, daily, back to 1986, and the actual benchmark
    # rather than a contango-dragged fund. ~5 business days stale, which is noise in a
    # 3-month window (and why nothing here reads a 1-day change).
    _MacroSpec("WTI", "WTI crude", "fred", "DCOILWTICO"),
    # Gold — flight-to-safety / real-rate proxy. No clean DAILY FRED series exists
    # (the IMF ones are monthly, copyrighted, and ~2 months behind), so this uses the
    # physically-backed ETF, whose only drift vs spot is its expense ratio
    # (GLD vs IAU measured −1.8pp over 5.5 years).
    # Label names the INSTRUMENT: this row's `level` is GLD's share price (~$400),
    # not gold spot (~$4,000/oz). Only the % windows are used, but a future consumer
    # that printed the level under a bare "Gold" label would fabricate a gold price.
    _MacroSpec("GOLD", "Gold (GLD ETF)", "etf", "GLD"),
    # Equity volatility regime. NOT the VIX — see `realized_volatility_pct`.
    _MacroSpec("VOL", "S&P 500 realized volatility", "realized_vol", "SPY"),
    # 10-year Treasury yield — the discount denominator.
    _MacroSpec("UST10Y", "10-year Treasury yield", "fred", "DGS10"),
    # Broad trade-weighted dollar. `DXY` was never obtainable: FMP answers 200 with an
    # EMPTY list for it, so no package purchase would have fixed that one either.
    _MacroSpec("USD", "Broad US dollar index", "fred", "DTWEXBGS"),
)

#: Cache-key and iteration order. Kept under the old name because the snapshot cache key
#: and several tests are built from it.
_MACRO_SYMBOLS: Tuple[str, ...] = tuple(spec.key for spec in _MACRO_SERIES)

#: How much history each source pulls. 400 calendar days covers the 1Y window with
#: enough slack for weekends, holidays and FRED's publication lag.
_MACRO_HISTORY_DAYS: int = 400

# ── Shared market-wide macro snapshot cache ───────────────────────────
# These symbols are identical for EVERY ticker, so without a shared cache
# each report re-fetches ~2 FMP rows × N symbols. We cache the assembled
# snapshot at module scope (1h TTL) and dedup concurrent fetches via
# `_inflight`, so a burst of reports triggers ONE FMP fetch instead of one
# per ticker. FRED has its own 6h cache (fred.py); this gives the FMP side
# the same cross-ticker reuse. No dollar cost either way (FMP is flat-rate)
# — this saves rate-limit budget + report latency, not grounding $.
_MACRO_SNAPSHOT_TTL_SECONDS: int = 3600  # 1h — fresh enough for a backdrop
_macro_snapshot_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
_macro_snapshot_inflight: Dict[str, Any] = {}
# A snapshot that lost a series to an outage is kept only this long (FRED's own failure
# window, `fred._FAILURE_TTL_SECONDS`): one FRED blip used to leave every report without
# oil, the dollar and the yield move for a full hour (2026-12-20).
_MACRO_PARTIAL_TTL_SECONDS: int = 120


class _MacroRows(list):
    """Macro rows that remember which series a TRANSIENT failure dropped. A plain list to
    every reader; () = nothing lost that the next read would bring back."""

    transient_missing: Tuple[str, ...] = ()


# Recorded on `out.degraded_sections` when a macro series was lost to an outage.
_MACRO_PARTIAL_DEGRADED = "macro:partial"


def _note_partial_macro(out: Any, ticker: str) -> None:
    """Keep a report (and its collection) built during a macro outage out of every shared
    cache; it is still delivered (2026-12-20). An unconfigured FRED key, a refused series or
    a vendor gap repeats on every rebuild, so none of them counts."""
    lost = sorted({
        str(key)
        for rows in (getattr(out, "fred_indicators", None), getattr(out, "macro_indicators", None))
        for key in getattr(rows, "transient_missing", ()) or ()
    })
    if not lost:
        return
    logger.warning(
        "[report-degraded-section] %s: the macro backdrop is missing %s after a transient "
        "failure — used for this report, kept out of every shared cache",
        ticker, ", ".join(lost),
    )
    out.degraded_sections.append(_MACRO_PARTIAL_DEGRADED)

# SPY's dated daily closes, kept from the macro fetch (the realized-volatility row reads
# the same series) so the price-action section can say how the S&P 500 moved over the
# stock's own window at no extra FMP call. Written ONLY inside
# `_fetch_macro_indicators_uncached`, which every snapshot-cache write runs first, so a
# warm snapshot means this was filled by the same run — unless SPY's part of that run
# failed, in which case the reader answers None and the prompt says "not available".
_MARKET_SERIES_SYMBOL: str = "SPY"
_market_series_cache: Dict[str, Tuple[float, List[Tuple[date, float]]]] = {}


def _cached_market_series() -> Optional[List[Tuple[date, float]]]:
    """SPY's cached (date, close) series, oldest first — or None when it is missing or
    older than two snapshot TTLs (never serve a stale market comparison)."""
    hit = _market_series_cache.get(_MARKET_SERIES_SYMBOL)
    if hit is None:
        return None
    stamped, series = hit
    if time.time() - stamped > 2 * _MACRO_SNAPSHOT_TTL_SECONDS or not series:
        return None
    return series


# ── News catalyst classification ──────────────────────────────────────
#
# Module-scope keyword map so a future PR can swap to a smarter
# classifier (or model-based extractor) without touching the price-action
# builder. Match is case-insensitive substring against `title + " " + text`.
# Order matters within a tag — the first match wins, so longer / more
# specific phrases come first.
NEWS_CATALYST_KEYWORDS: List[Tuple[str, Tuple[str, ...]]] = [
    ("FDA Approval", (
        "fda approval", "fda approved", "fda clears",
        "approved by fda", "approval to market", "phase 3 success",
    )),
    ("FDA Rejection", (
        "fda rejects", "rejection letter",
        "complete response letter", "fda denied",
    )),
    ("M&A", (
        "to acquire", "acquisition of", "merger with",
        "buyout", "agreed to be acquired", "takeover bid",
    )),
    ("Analyst Upgrade", (
        "upgrades to", "raises price target",
        "raises rating", "analyst upgrade",
    )),
    ("Analyst Downgrade", (
        "downgrades to", "cuts price target",
        "lowers rating", "analyst downgrade",
    )),
    ("Guidance Raised", (
        "raises guidance", "raises full-year",
        "boosts outlook", "raises forecast",
    )),
    ("Guidance Cut", (
        "lowers guidance", "cuts outlook",
        "lowers forecast", "warns of",
    )),
    # Material legal/regulatory ONLY. Routine plaintiff-firm litigation PR
    # ("lawsuit", "class action", "files suit") is deliberately EXCLUDED: it
    # floods the wire for nearly every public company and is a LAGGING symptom
    # — securities suits are filed days/weeks AFTER a drop and cite it as the
    # basis, so blaming a price move on "a lawsuit" reverses causality. Keep
    # only enforcement actions and court rulings, which are genuine catalysts.
    ("Legal/Regulatory", (
        "sec investigation", "sec charges", "wells notice",
        "doj probe", "doj investigation", "antitrust",
        # Never a bare "probe": this reads the article body too, so a probe card, an ultrasound
        # probe or a space probe would read as a legal catalyst.
        "probe of", "probe into", "probes into", "federal probe", "senate probe",
        "congressional probe", "house probe", "regulatory probe", "justice department probe",
        "sec probe", "ftc probe", "antitrust probe",
        "indictment", "indicted", "criminal charges",
        "fraud charges", "charged with fraud",
        "jury verdict", "found liable", "subpoena", "injunction",
    )),
    ("Buyback", (
        "share buyback", "stock repurchase",
        "authorizes repurchase", "expands buyback",
    )),
    ("Dividend", (
        "raises dividend", "dividend increase", "special dividend",
    )),
    ("Layoffs", (
        "layoffs", "to cut jobs",
        "workforce reduction", "restructuring",
    )),
]


def _classify_news_catalyst(title: str, text: str) -> Optional[str]:
    """Return the catalyst tag for a headline, or None if nothing matches.

    Lowercases once; iterates the module-level keyword map in order so
    more-specific tags (FDA Rejection) take priority over less-specific
    ones (Layoffs) if both somehow matched. First match wins.
    """
    blob = f"{title or ''} {text or ''}".lower()
    if not blob.strip():
        return None
    for tag, phrases in NEWS_CATALYST_KEYWORDS:
        for phrase in phrases:
            if phrase in blob:
                return tag
    return None


# ── Output dataclass ──────────────────────────────────────────────────


@dataclass
class CollectedTickerData:
    """Everything the AI prompt and the report assembler need.

    Fields prefixed `raw_` are unprocessed FMP responses (used by AI
    prompts as context). Fields named `*_section` are pre-built dicts
    that drop directly into TickerReportResponse positions.
    """

    ticker: str
    persona_key: str

    # ── Raw FMP / service data ────────────────────────────────────────
    profile: Dict[str, Any] = field(default_factory=dict)
    # FMP `/stable/discounted-cash-flow` row (`{symbol, date, dcf, "Stock Price"}`). The
    # legacy v3 profile carried `dcf` inline; the stable profile does not. Empty when FMP
    # has no model — fair value is then UNMEASURED, never the current price.
    dcf: Dict[str, Any] = field(default_factory=dict)
    # The Caydex Fair Value Estimate, fetched INSTEAD of `dcf` while settings.DCF_ENABLED.
    # None when disabled or when its inputs were unavailable. Typed (not `Any`) so
    # tests/test_ticker_data_cache.py's registry guard can SEE it: as `Any` it slipped past
    # that guard, was never registered in ticker_data_cache._PYDANTIC_FIELDS, and every
    # collection write failed to serialize on launch day (Sentry, 2026-09-26).
    caydex_dcf: Optional[DcfFairValueResponse] = None
    quote: Dict[str, Any] = field(default_factory=dict)
    income: List[Dict[str, Any]] = field(default_factory=list)
    balance: List[Dict[str, Any]] = field(default_factory=list)
    cash_flow: List[Dict[str, Any]] = field(default_factory=list)
    key_metrics: List[Dict[str, Any]] = field(default_factory=list)
    ratios: List[Dict[str, Any]] = field(default_factory=list)
    # TTM ratios — the CURRENT valuation multiples. The `ratios` list above is ANNUAL and
    # stays annual: it drives the 10-year tap-to-expand history charts, where a fiscal
    # series is exactly right.
    #
    # They are not interchangeable for a HEADLINE number. FMP's annual ratios are priced
    # at the FISCAL YEAR CLOSE — proven arithmetically: MSFT's annual P/E 20.72 × its FY
    # epsDiluted 17.95 implies a price of 371.98, and MSFT actually closed at 373.02 on
    # its FY end 2026-06-30, against 496.37 today. Feeding that to the narrative had Cay
    # AI writing about a 20.7x multiple while the screen showed 27.6x.
    ratios_ttm: List[Dict[str, Any]] = field(default_factory=list)
    estimates: List[Dict[str, Any]] = field(default_factory=list)
    historical: Dict[str, Any] = field(default_factory=dict)
    news: List[Dict[str, Any]] = field(default_factory=list)
    insider_trades: List[Dict[str, Any]] = field(default_factory=list)
    # (No `insider_roster`: Key Management reads `roster_from_holdings` since 2026-10-08, so
    # the separate roster fetch — and the cache block its failure caused — are gone. A stored
    # collection carrying the key loads fine: `_deserialize` skips unknown fields.)
    # True when the insider window fetch FAILED or lost a page (`_settle_insider_rows`): the
    # report then states "unavailable" instead of computing "Buys 0 / Neutral" from nothing.
    # A failed fetch also lands on `degraded_sections`, which blocks the ticker_data_cache
    # write, so a stored collection never carries True.
    insider_unavailable: bool = False
    # SC 13D/G filings — used to upgrade Form 4 share counts for
    # 10%+ owners whose direct holdings understate true beneficial ownership.
    beneficial_owners: List[Dict[str, Any]] = field(default_factory=list)
    segments_raw: List[Dict[str, Any]] = field(default_factory=list)
    earnings_dates: List[str] = field(default_factory=list)
    analyst_analysis: Optional[AnalystAnalysisResponse] = None
    holders_response: Optional[HoldersResponse] = None
    # ── Capital Allocation (buybacks + dividends), Earnings beat/miss,
    #    Short interest — reused services; feed the new report blocks. ──
    signal_of_confidence: Optional[SignalOfConfidenceResponse] = None
    earnings: Optional[EarningsResponse] = None
    short_interest: Optional[Dict[str, Any]] = None
    # Shares-float (freeFloat %, floatShares, outstandingShares) — same FMP
    # source stock_overview uses for "Short % of Float", so the report matches.
    shares_float: Dict[str, Any] = field(default_factory=dict)

    # ── Snapshot services (parity with TickerDetailView Financials tab) ──
    snap_profitability: Optional[SnapshotItemResponse] = None
    snap_health: Optional[SnapshotItemResponse] = None
    snap_growth: Optional[SnapshotItemResponse] = None
    snap_valuation: Optional[SnapshotItemResponse] = None
    # Full rich Growth chart (parity with the free Growth chart): absolute bars +
    # YoY% + sector overlay, 5 metrics × A/Q. Frozen into the report. Reuses the
    # SAME GrowthService data the snapshot derives from (cache hit, no extra fan-out).
    growth_chart: Optional[GrowthResponse] = None
    # Full rich Profit Power chart (margins + per-margin sector medians) — parity
    # with the free TickerDetailView Profit Power chart. Frozen into the report so
    # the paid Profitability drill-down draws from identical data.
    profit_power: Optional[ProfitPowerResponse] = None
    revenue_breakdown: Optional[RevenueBreakdownResponse] = None
    # Financials sections REFUSED because their service served a DEGRADED (partial) build
    # — "growth_chart:quarterly_income", "earnings:earnings_feed", ... Those sections are
    # set to None rather than frozen: a 429 on one FMP leg used to bake an empty quarterly
    # Growth chart (or a feed-glitch EPS track record) into a paid report forever, and into
    # the close-aligned ticker_data_cache row every persona reuses. Empty for a complete
    # collection. A plain list of strings, so the cache serializer needs no registry entry.
    degraded_sections: List[str] = field(default_factory=list)

    # ── Peer + sector data for the Moat module (PR 2) ───────────────────
    # `peer_tickers` is fetched in pass 1 (alongside FMP financial calls).
    # `peer_profiles` and `sector_aggregates` are fetched in pass 2 since
    # they depend on `peer_tickers` and `profile.sector` resolving first.
    peer_tickers: List[str] = field(default_factory=list)
    peer_profiles: List[Dict[str, Any]] = field(default_factory=list)
    # TTM ratios keyed by peer ticker — feeds real op_margin / ROE /
    # revenue_growth into `_build_competitors` per-peer scoring (replaces
    # the old proxy that scored every peer off intraday %-change).
    peer_ratios: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Peer ranks keyed by uppercased ticker (1 = first in the source's list). With a
    # competitor map (`competitor_map` below) the map's order — a directness rank, and the
    # order the rows display. Otherwise FMP `/stock-peers` list order + industry-universe
    # augments — NOT a directness rank, only a scoring input; those rows display highest
    # threat score first. Feeds `_relative_peer_score`'s directness blend.
    peer_ranks: Dict[str, int] = field(default_factory=dict)
    # The company's checked competitors, most direct first (`competitor_map_service`, owner
    # 2026-12-21 "10-K first, then AI"): `{"ticker", "name", "segment", "basis"}` dicts, basis
    # "filing" (named in its annual report) or "knowledge" (the model's own). When present, the
    # peers ARE these tickers in this order, `peer_ranks` is their position (a real directness
    # rank) and the report's list is "direct". [] = the industry-peer fallback. Plain dicts, so
    # the cache serializer needs no registry entry.
    competitor_map: List[Dict[str, Any]] = field(default_factory=list)
    # The focal company's TTM ROIC (fraction) for the competitor scorer, so it
    # is compared with the peers' TTM ROIC rather than an annual figure up to
    # ~3 quarters old. Fetched in pass 2 only when peers exist; chain:
    # key-metrics-ttm ROIC → ROCE → ratios-ttm ROCE. None → the scorer falls
    # back to the annual focal ROIC (warns: mixed periods).
    focal_roic_ttm: Optional[float] = None
    # The focal's /key-metrics-ttm row. ROE and ROA live there, not on /ratios-ttm.
    focal_km_ttm: Dict[str, Any] = field(default_factory=dict)
    # Split dates over the insider window, read only when an open-market row has no price
    # (`needs_close`). None = the lookup failed, so no close may value such a row.
    insider_split_days: Optional[List[str]] = field(default_factory=list)
    # The splits (date, numerator, denominator) that restate the Form 4 share COUNTS in
    # today's shares, looked up only when a filed price sits far from its day's close. [] =
    # nothing to restate, None = could not check: the counts stay as filed (2026-12-20).
    insider_split_rows: Optional[List[Dict[str, Any]]] = field(default_factory=list)
    # The splits since the last finished quarter, looked for once per stock and trading day
    # (2026-12-31). [] also when the look failed: the Holders answer may know them.
    running_split_rows: List[Dict[str, Any]] = field(default_factory=list)
    sector_aggregates: Optional[SectorAggregates] = None
    # Pre-computed sector-median HISTORY ({period_type: {sector_metric_name:
    # {period_label: value}}}) for the "*" card metrics, read from the
    # sector_benchmarks table in pass 2. Feeds the drill-down's sector-average
    # line. Plain nested dict → cache-serializes cheaply; {} when unavailable.
    sector_benchmark_history: Dict[str, Any] = field(default_factory=dict)
    # The pass-2 company verdict (`financials_metric_gate.resolve_payment_network`): True
    # only for a LISTED non-lender member of a mixed industry (V, MA, PYPL, WU, GPN, TREE,
    # PMTS in "Financial - Credit Services"), whose every card is peer-free — no ticker-wide
    # `peer_group_level`, no peer wording in any verdict (`_build_sections`). False (the
    # fail-closed default) for everyone else and for a collection pass 2 never judged. A
    # plain bool, so the cache serializer needs no registry entry.
    non_lender_member: bool = False
    # The ticker is on the curated list in a mixed industry at all
    # (`financials_metric_gate.excluded_from_industry_median`), whatever its own income
    # says. A listed member VETOED as a lender (`non_lender_member` False) is judged as a
    # member by the surfaces that read no quarters (profitability, valuation: the list
    # stands) and as a lender by those that do, so its cards' verdicts read each card's
    # own rows (`_snapshot_to_card`). Plain bool, like the field above.
    listed_non_lender: bool = False
    # Industry-size projection (the industry dossier: Census → FRED, or a
    # Phase-B global row), used as a fallback when AI Stage A didn't extract
    # an explicit TAM quote from the earnings transcript. None when the
    # profile has no industry or the dossier read failed.
    # ⚠️ An `IndustryDossier` (from `get_or_compute_dossier_with_status`), NOT an
    # `IndustryTAM`: this comment said IndustryTAM, ticker_data_cache
    # registered that, and every cached collection read as a miss.
    industry_tam: Optional[Any] = None  # IndustryDossier (imported lazily)

    # ── Earnings call transcript (PR 3 — TAM extraction; PR 6 — guidance) ──
    # Latest available quarterly transcript text from FMP. Empty string when
    # the ticker has no transcripts (e.g. small-cap, foreign listings).
    transcript: str = ""

    # ── Macro indicators for the Macro module (PR 4) ────────────────────
    # Per-symbol dict: {symbol, current_price, change_1m_pct, change_1y_pct}
    # for commodities / FX / VIX / Treasury. Empty list when FMP is
    # unreachable — the Macro module then renders only AI-derived
    # geopolitical / regulatory factors.
    macro_indicators: List[Dict[str, Any]] = field(default_factory=list)

    # ── FRED snapshots for the Macro module (PR 5) ──────────────────────
    # Per-series snapshot: {series_id, latest, as_of, yoy_pct, ...}
    # for CPI, Fed Funds, 10Y Treasury, 10Y-2Y spread. Empty list when
    # FRED_API_KEY is missing or the API errors — risk factors derived
    # from these series simply don't appear; AI-driven factors still do.
    fred_indicators: List[Dict[str, Any]] = field(default_factory=list)

    # ── Phase 3C: USPTO + FDA payload for Intangible Assets pillar.
    # None when both sources resolve empty (caller treats as absent).
    ip_intel: Optional[Dict[str, Any]] = None

    # ── Computed metrics (real numbers / None) ────────────────────────
    computed: Dict[str, Any] = field(default_factory=dict)

    # ── Pre-built report sections (real-data-grounded) ────────────────
    meta: Dict[str, Any] = field(default_factory=dict)
    valuation_vital: Dict[str, Any] = field(default_factory=dict)
    financial_health_vital: Dict[str, Any] = field(default_factory=dict)
    revenue_vital: Dict[str, Any] = field(default_factory=dict)
    # Profitability-card-driven persona factor; None when the card is missing.
    profitability_vital: Optional[Dict[str, Any]] = None
    forecast_vital: Dict[str, Any] = field(default_factory=dict)
    insider_vital_partial: Dict[str, Any] = field(default_factory=dict)
    wall_street_vital: Dict[str, Any] = field(default_factory=dict)
    macro_vital_seed: Dict[str, Any] = field(default_factory=dict)
    revenue_forecast_partial: Dict[str, Any] = field(default_factory=dict)
    insider_data_partial: Dict[str, Any] = field(default_factory=dict)
    key_management_partial: Dict[str, Any] = field(default_factory=dict)
    price_action_partial: Dict[str, Any] = field(default_factory=dict)
    revenue_engine_partial: Dict[str, Any] = field(default_factory=dict)
    # INTERNAL (2026-12-22, GATE-2): the measured part of a folded "Other", in millions, for the
    # analysis note's gate (`narrative_prompts.ENGINE_OTHER_MEASURED_KEY`). Kept OUT of the
    # cached engine: a build that does not know this field skips it on read
    # (`ticker_data_cache._deserialize`), so only a build whose `build_narrative_jobs` pops the
    # key ever copies it onto a report (`assemble_report`).
    revenue_engine_other_measured: Optional[float] = None
    wall_street_consensus_partial: Dict[str, Any] = field(default_factory=dict)
    fundamental_metrics_partial: List[Dict[str, Any]] = field(default_factory=list)

    # ── Provenance stamp (Google Search grounding retirement, 2026-10-02) ──
    # True ONLY on a collection built by `_collect_fresh` in code with no grounded web
    # research. The default is deliberately the UNSAFE value: a `ticker_data_cache` row
    # written by the pre-retirement code has no such key, so it deserializes to False and
    # `ticker_data_cache.get_cached_collection` treats it as a miss — that code kept
    # writing grounded collections AFTER `CACHE_SCHEMA_FLOOR` (migration 188 was applied
    # before the deploy, and Railway overlaps old and new deployments), so no time floor
    # can tell them apart. `assemble_report` copies it onto the report as
    # `report_degradation.GROUNDING_FREE_KEY`. A plain bool, so the cache serializer
    # needs no registry entry. Never set it anywhere but `_collect_fresh`.
    grounding_free: bool = False


# ── Public API ────────────────────────────────────────────────────────


def _settle_pass1_result(out: Any, attr: str, result: Any, default: Any, ticker: str) -> None:
    """Land ONE pass-1 gather result on `out`. A module-level function (not a loop body)
    so its four arms are behaviourally testable — the source-pin guard this replaced could
    not see the `continue` that keeps the news marker off the default (W2 vacuity-2-2).

    * a value → stored (None falls to the default);
    * `profile` failed → re-raised: it is non-recoverable, and the endpoint's classifier
      must see the real upstream exception (FMPAuthException / FMPRateLimitException /
      httpx) to map FMP_UNAVAILABLE / FMP_RATE_LIMITED — the empty-dict default would
      masquerade as TICKER_NOT_FOUND;
    * `news` failed → an `EmptyAfterFailure` marker, NOT the plain `[]` default: Stage B
      otherwise narrated a Notable+ move as "no catalyst in window", the same shape as a
      quiet week;
    * anything else failed → its default, with a warning;
    * a snapshot card (`_SNAPSHOT_STATUS_ATTRS`) arrives as `(snapshot, degraded)` and is
      landed by `_settle_snapshot_result`, which refuses a degraded build;
    * `insider_trades` (the fail-closed window fetch) → `_settle_insider_rows`;
    * `holders_response` arrives as `(holders, degraded)` → `_settle_holders_result`;
    * `caydex_dcf` failed → `_settle_caydex_dcf_failure`: None, and a TRANSIENT input outage
      (`DcfInputsUnavailableError` not marked ``permanent``) also lands on ``degraded_sections``.
    """
    if attr in _SNAPSHOT_STATUS_ATTRS:
        _settle_snapshot_result(out, attr, result, ticker)
        return
    if attr == "insider_trades":
        _settle_insider_rows(out, result, ticker)
        return
    if attr == "holders_response":
        _settle_holders_result(out, result, ticker)
        return
    if attr == "caydex_dcf" and isinstance(result, BaseException):
        _settle_caydex_dcf_failure(out, result, ticker)
        return
    if isinstance(result, Exception):
        logger.warning(
            f"Collector: {attr} failed for {ticker}: "
            f"{type(result).__name__}: {result}"
        )
        if attr == "profile":
            raise result
        if attr in ("news", "earnings_rows"):
            # A failed earnings-calendar fetch is "could not be checked", not "no report
            # in the window" — the price-action prompt says so (`_earnings_unavailable`).
            from app.integrations.fmp import EmptyAfterFailure
            setattr(out, attr, EmptyAfterFailure(f"{type(result).__name__}: {result}"[:200]))
            if attr == "earnings_rows" and _is_transient_fetch_failure(result):
                # Never freeze an outage into the shared collection until the next close:
                # every persona's report would miss the earnings context after FMP
                # recovered. Delivered and billed as usual, kept out of shared caches —
                # the rule every other `get_earning_calendar_full(raise_errors=True)`
                # caller follows.
                out.degraded_sections.append(f"{attr}:{type(result).__name__}")
            return
        if (
            attr in (_ANNUAL_STATEMENT_ATTRS | _SHARED_REPORT_INPUT_ATTRS)
            and _is_transient_fetch_failure(result)
        ):
            # The annual statements feed every deterministic moat pillar (and the growth /
            # health cards). Landed as [] with only a warning, a 429 burst sent all five
            # pillars to the AI tier and the collection was still shared-cached for every
            # persona until the close. Recorded, the report is delivered and billed as usual
            # but kept out of every shared cache; a permanent refusal stays cacheable.
            out.degraded_sections.append(f"{attr}:{type(result).__name__}")
        setattr(out, attr, default)
        return
    if (
        attr in (_ANNUAL_STATEMENT_ATTRS | _SHARED_REPORT_INPUT_ATTRS | {"key_metrics"})
        and isinstance(result, list) and not all(isinstance(row, dict) for row in result)
    ):
        # One malformed row must cost that row, not the paid report: the readers below call
        # `.get` on every element (2026-12-20).
        rows = [row for row in result if isinstance(row, dict)]
        logger.warning(
            "Collector: %s for %s held %d malformed row(s) — dropped",
            attr, ticker, len(result) - len(rows),
        )
        result = rows
    setattr(out, attr, result if result is not None else default)


# The annual statements the moat scorer reads (`score_moat_dimensions`). A TRANSIENT failure
# of one marks the collection degraded (`_settle_pass1_result`).
_ANNUAL_STATEMENT_ATTRS = frozenset({"income", "balance", "ratios"})

# The other raw fetches whose loss leaves a hole every later buyer would inherit (2026-12-20):
# no price history (the previous session's price under a "live" label, an empty price card), no
# estimates (an unmeasured forecast), no prior-year segments, no free cash flow, no quarterly
# drill-down, a fiscal-year multiple where the current one belongs. Same rule: a TRANSIENT
# failure only. `key_metrics`, `quote` and `news` stay out on purpose (a fallback or its own
# marker covers them), so a minor hole never makes each opener pay for a new report.
_SHARED_REPORT_INPUT_ATTRS = frozenset({
    "historical", "estimates", "segments_raw", "cash_flow",
    "income_q", "balance_q", "cash_flow_q", "ratios_q", "ratios_ttm",
})


def _is_transient_fetch_failure(exc: BaseException) -> bool:
    """A failure the next fetch may not repeat: a 429 or 5xx after the client's retries
    (`sector_benchmark_service.classify_fetch_failure`), a transport error or a timeout.
    A 4xx / not-entitled refusal repeats on every rebuild, so it is not."""
    if isinstance(exc, (httpx.TransportError, asyncio.TimeoutError, TimeoutError)):
        return True
    # Local import: sector_benchmark_service pulls in the FMP client at import time.
    from app.services.sector_benchmark_service import (
        TRANSIENT_FETCH_FAILURES,
        classify_fetch_failure,
    )

    return classify_fetch_failure(exc) in TRANSIENT_FETCH_FAILURES


# Holders sources whose failure changes what the REPORT shows from `holders_response`: the
# insider flow chart + recent-transactions list (insider rows, the issuer filter), the
# chart's price line, the quote its largest holder's percentage needs (without the company's own
# share count Van Eck reads 17.1% of NuScale on 6.8%), an ADR's share count that was not checked yet,
# and the congressional trades the Hidden Market Signals module copies (a lost congress page
# truncates that set). A build degraded on one of them is used for this delivery but keeps the
# collection and the report out of every shared cache.
_HOLDERS_CONGRESS_FEEDS = frozenset({
    "Senate latest", "House latest", "Senate disclosure", "House disclosure",
})
_HOLDERS_REPORT_CRITICAL = frozenset({
    "Insider trading", "Issuer CIK", "Historical prices", "Quote", "Share count",
}) | _HOLDERS_CONGRESS_FEEDS


def _congress_feed_lost(out: Any) -> bool:
    """True when the congressional feed could not be (fully) read for this report
    (2026-12-20): no holders answer at all — which includes a refused symbol, a case
    `_settle_holders_result` deliberately leaves off `degraded_sections` — or a Senate /
    House source among the recorded holders reasons ("holders_response:Senate latest+…").
    Zero trades then means "unknown", never "no congressional trades"."""
    if getattr(out, "holders_response", None) is None:
        return True
    for entry in getattr(out, "degraded_sections", None) or []:
        section, _, reasons = str(entry).partition(":")
        if section == "holders_response" and _HOLDERS_CONGRESS_FEEDS.intersection(
            reasons.split("+")
        ):
            return True
    return False


def _settle_insider_rows(out: Any, result: Any, ticker: str) -> None:
    """Land the insider window fetch (`FMPClient.get_insider_trades_since`, fail-closed).

    * rows → stored;
    * the page cap hit with NO lost page (`FMPPartialPageException.pages_failed == 0`) → the
      contiguous newest rows: a company filing more than the cap per year. Company state,
      not an outage — kept cacheable (marking it degraded would regenerate that ticker's
      report on every open), logged;
    * anything else (a raise, a lost page, a non-list) → NO rows, ``insider_unavailable``
      and a ``degraded_sections`` entry. A partial window is not frozen either: the
      exception's own contract forbids caching it, and an under-counted window would feed
      the insider vital and every persona score. This used to be a swallowed failure
      returning ``[]``, which the report rendered — and cached — as "Buys 0 / Neutral".
    """
    from app.integrations.fmp import FMPNotEntitledException, FMPPartialPageException

    if isinstance(result, FMPNotEntitledException):
        # Outside the licence: a permanent state (the client answers 403/404 with [] the
        # same way), not an outage — never a reason to regenerate every report.
        logger.warning(
            "[report-insider-not-entitled] %s: insider window not entitled (%s) — no rows",
            ticker, result,
        )
        out.insider_trades = []
        return
    if isinstance(result, FMPPartialPageException) and result.pages_failed == 0:
        rows = [r for r in (result.partial or []) if isinstance(r, dict)]
        logger.warning(
            "[report-insider-cap] %s: insider window walk hit its %d-page cap with %d rows "
            "— using the newest span (%s)", ticker, INSIDER_MAX_PAGES, len(rows), result,
        )
        out.insider_trades = rows
        return
    if isinstance(result, list):
        out.insider_trades = result
        return
    reason = type(result).__name__ if isinstance(result, BaseException) else "malformed"
    logger.warning(
        "[report-insider-unavailable] %s: insider window fetch failed (%s: %s) — the "
        "report's insider section is marked unavailable and the collection is not cached",
        ticker, reason, result if isinstance(result, BaseException) else type(result).__name__,
    )
    out.insider_trades = []
    out.insider_unavailable = True
    out.degraded_sections.append(f"insider_trades:{reason}")


def _settle_holders_result(out: Any, result: Any, ticker: str) -> None:
    """Land `HoldersService.get_holders_with_status` → ``(holders, degraded)``.

    The report copies its insider chart and recent-transactions list (and the price line)
    from this object. Holders refuses to PERSIST a degraded build, but `get_holders` used to
    hand it over with no status, so the collector froze it into ticker_data_cache and the
    shared report caches anyway. A build degraded on a source the report shows
    (`_HOLDERS_REPORT_CRITICAL`) is still used, but recorded on ``degraded_sections``.
    A raise leaves ``holders_response`` None and is recorded too (fail closed).
    """
    if isinstance(result, BaseException):
        from app.integrations.fmp import FMPNotEntitledException

        logger.warning(
            "Collector: holders_response failed for %s: %s: %s",
            ticker, type(result).__name__, result,
        )
        out.holders_response = None
        # An invalid symbol (holders' ticker grammar is stricter than the report door's) or
        # an unlicensed path repeats on every rebuild: recording it would keep the ticker out
        # of every cache for good, so each open became a new 20-credit generation — the
        # round-3 P3/P4 lesson `_SNAPSHOT_COMPANY_STATE_REASONS` records. Transient failures
        # still block.
        if not isinstance(result, (ValueError, FMPNotEntitledException)):
            out.degraded_sections.append(f"holders_response:{type(result).__name__}")
        return
    if isinstance(result, tuple) and len(result) == 2:
        holders, raw = result
        reasons = [str(r) for r in raw if r] if isinstance(raw, (list, tuple)) else ["status_malformed"]
    else:
        holders, reasons = result, ["status_unknown"]
    out.holders_response = holders
    blocking = [r for r in reasons if r in _HOLDERS_REPORT_CRITICAL or r.startswith("status_")]
    if blocking:
        logger.warning(
            "[report-degraded-section] %s: holders_response was built from a DEGRADED "
            "upstream (%s) — used for this report, kept out of every shared cache",
            ticker, ", ".join(blocking),
        )
        out.degraded_sections.append(f"holders_response:{'+'.join(blocking)}")
    elif reasons:
        logger.info(
            "Collector: holders_response for %s degraded on sources outside "
            "_HOLDERS_REPORT_CRITICAL (%s) — not blocking the cache", ticker, ", ".join(reasons),
        )


def _settle_caydex_dcf_failure(out: Any, result: BaseException, ticker: str) -> None:
    """Land a FAILED Caydex Fair Value Estimate fetch (`_caydex_dcf` raised into the gather).

    The estimate is None on every arm (fair value unmeasured, never the price). What differs
    is whether the collection — and the report built from it — may be SHARED:

    * `DcfInputsUnavailableError` — an input the model cannot do without (the Treasury
      average, a statement, the consensus) could not be fetched: TRANSIENT. Recorded on
      ``degraded_sections``, so the collection and the report stay out of every shared
      cache. It used to land on the plain default: a report built during the 2026-10-21 FRED
      outage (RKLB) froze "No Caydex Fair Value Estimate is available for this report" into
      ticker_data_cache and the shared report caches until the close;
    * the same error marked ``permanent`` (every failed FMP leg was a permanent refusal: a 402
      not-entitled or a non-429 4xx) — it repeats on every rebuild, so it is logged only, NOT
      recorded: recording it would keep the ticker out of every cache for good and make each
      open a new 20-credit generation (the holders lesson, `_settle_holders_result`). Read with
      ``getattr(..., "permanent", False) is True``: an error without the attribute, or with
      anything but a real True, stays transient (fail closed — never shared by mistake);
    * `ValueError` — the DCF's ticker grammar is stricter than the report door's, so it
      repeats on every rebuild. Recording it would keep the ticker out of every cache for
      good, and each open would become a new 20-credit generation (the holders lesson,
      `_settle_holders_result`). Logged only;
    * anything else — unexpected (a bug, not an outage), so as likely to repeat as the
      ValueError: logged with its stack, not recorded.

    ``degraded_sections`` becomes the report's `DEGRADED_SECTIONS_KEY`, never
    `report_degradation.REPORT_DEGRADED_KEY`: the report is still delivered and billed.
    """
    from app.services.dcf_fair_value_service import DcfInputsUnavailableError

    out.caydex_dcf = None
    reason = f"{type(result).__name__}: {result}"
    if isinstance(result, DcfInputsUnavailableError):
        if getattr(result, "permanent", False) is True:
            logger.warning(
                "[report-dcf-unavailable] %s: Caydex Fair Value Estimate inputs refused "
                "permanently (%s) — no estimate on this report, which stays cacheable",
                ticker, reason,
            )
            return
        logger.warning(
            "[report-dcf-unavailable] %s: Caydex Fair Value Estimate inputs unavailable (%s) "
            "— no estimate on this report, which is kept out of every shared cache",
            ticker, reason,
        )
        out.degraded_sections.append(f"caydex_dcf:{type(result).__name__}")
        return
    if isinstance(result, ValueError):
        logger.warning(
            "[report-dcf-ticker-refused] %s: the Caydex Fair Value Estimate refused the "
            "symbol (%s) — no estimate, the report stays cacheable", ticker, reason,
        )
        return
    logger.error(
        "[report-dcf-failed] %s: the Caydex Fair Value Estimate raised unexpectedly (%s) — "
        "no estimate on this report", ticker, reason, exc_info=result,
    )


# A report can wait longer for the filing than a page does.
_SHARE_COUNT_WAIT_SECONDS: float = 10.0


async def _share_count_known(
    ticker: str, profile: "asyncio.Future[Any]", income_q: "asyncio.Future[Any]",
) -> bool:
    """Wait for two reads of pass 1, then ask for the company's own share count. False: the filing
    could not be read in time. Never raises (pass 1 lands a failed read itself)."""
    await asyncio.wait({profile, income_q})
    row, statements = (
        None if read.cancelled() or read.exception() else read.result() for read in (profile, income_q))
    rows = await get_company_shares_service().company_rows(
        ticker, profile=row, statements=statements, wait=_SHARE_COUNT_WAIT_SECONDS)
    return rows.settled


async def _once_known(known: "asyncio.Future[bool]", build: Any) -> Any:
    """A card that divides by the company's share count, built once that is known: one on FMP's
    wrong count would stand in the report beside the right market cap."""
    await asyncio.wait({known})
    return await build()


async def _count_every_share_class(out: Any) -> None:
    """Put the report's own market cap, and the trailing multiples built on it, on the company's
    own share count (`company_shares_service`): FMP's can leave a class out, or count a foreign
    company's shares wrong. The three rows are restated together. The rivals' caps stay FMP's: they
    only choose and order the rivals."""
    ratios = out.ratios_ttm if isinstance(out.ratios_ttm, list) else []
    service = get_company_shares_service()
    rows = await service.company_rows(
        out.ticker, profile=out.profile, ratios=_first_dict_row(ratios) or None,
        key_metrics=out.focal_km_ttm or None, statements=getattr(out, "income_q", None),
        wait=_SHARE_COUNT_WAIT_SECONDS,
    )
    out.profile = rows.profile
    counted = service.peek(out.ticker)
    if counted is not None and may_be_ads(out.quote, out.profile):
        # Pass 1 read the quote before the filing was. Its Holders build divides by the filing's count at
        # a foreign company only, and the two must agree (`_share_count_not_confirmed`).
        out.quote = service.quote_row(out.quote, out.ticker)
        out.past_caps_off = counted.eps_off          # read by `_build_fundamentals_history`
    out.focal_km_ttm = rows.key_metrics or {}
    if rows.ratios:
        out.ratios_ttm = [rows.ratios, *ratios[1:]]
    if not (rows.settled and getattr(out, "cards_on_checked_count", True)):
        logger.warning("[report-degraded-section] %s: the share count could not be checked in time — "
                       "figures on FMP's count are used, and the report is kept out of every shared "
                       "cache", out.ticker)
        out.degraded_sections.append("share_count:transient")


async def _caydex_dcf(ticker: str):
    """The Caydex Fair Value Estimate for the collector. A failure propagates into pass 1's
    gather and is landed by `_settle_caydex_dcf_failure`: `caydex_dcf` None (fair value then
    unmeasured), and a transient input outage keeps the collection out of the shared caches."""
    from app.services.dcf_fair_value_service import get_dcf_fair_value_service
    return await get_dcf_fair_value_service().get_fair_value(ticker)


async def _growth_chart_with_status(ticker: str) -> GrowthResponse:
    """The Growth chart WITH its degradation status attached. `get_growth_with_status`
    returns the failed FMP legs beside the response; they are copied onto
    `response.degraded` when the response does not already carry them, so
    `_refuse_degraded_financials` reads one field for every frozen Financials section."""
    from app.services.growth_service import get_growth_service

    response, degraded = await get_growth_service().get_growth_with_status(ticker)
    if degraded and not list(getattr(response, "degraded", None) or []):
        response = response.model_copy(update={"degraded": list(degraded)})
    return response


# The Financials sections the report FREEZES (persisted with the report, shared through
# ticker_report_cache / ticker_data_cache), mapped to the degradation reasons that do NOT
# touch what the report reads. The report reads only `eps_quarters` from the earnings
# build, so a failed PRICE leg there leaves the frozen data intact.
_FROZEN_FINANCIALS_IGNORABLE: Dict[str, frozenset] = {
    "growth_chart": frozenset(),
    "profit_power": frozenset(),
    "earnings": frozenset({"prices"}),
    # A newest quarter whose cash-flow row has not landed yet is a data LAG, not a failed
    # fetch (T12M is computed from the quarters that have one); every other SoC reason is
    # a failed leg (cash flow, income, ratios, profile, market cap) that skews the yields.
    # `cash_flow_row` names ONLY that lagging newest edge, and the SoC service itself
    # trims it from the series, so it never reaches the report as a "Buybacks: $0". An
    # interior or leading-edge gap emits no reason at all (P19, 2026-10-01): its point
    # is kept for the share line and ships `cash_flow_reported=False` (0.0 placeholders,
    # forwarded by `model_dump()` in `_build_capital_allocation_block`), never a measured $0.
    # `buyback_check` stays BLOCKING on purpose: SEC could not answer and no cached filing
    # data was left, so the buybacks are FMP's unchecked figures — INTC's tax withholding
    # would freeze into the report as "Buybacks $617M".
    # `share_count_check` blocks as well: the quarters of a foreign company may count two kinds of
    # share, and its own reports could not be read to tell. "4% fewer shares" would freeze as 61% more.
    "signal_of_confidence": frozenset({"cash_flow_row"}),
    # Refusing a breakdown whose SEGMENT feed failed sends the Revenue Engine down the
    # failed-fetch path (rebuild from raw segments) instead of freezing the income-only
    # placeholder. The other reasons describe the company, not an outage.
    "revenue_breakdown": frozenset(
        {"earnings_calendar_unavailable", "income_statement_empty", "revenue_unreported"}
    ),
}

# Reasons that describe the company's FILINGS at the vendor, not a failed fetch. The
# section is still refused (None: it would chart unknowns as $0), but NOT recorded on
# `degraded_sections`: a permanent vendor gap must not keep the collection and the report
# out of every shared cache forever. `cash_flow_statement_missing` is the Signal of
# Confidence build whose cash-flow leg ANSWERED but matched no displayed quarter (a raised
# leg is still "cash_flow", which blocks). Any other reason beside it still blocks.
_FROZEN_FINANCIALS_COMPANY_STATE: Dict[str, frozenset] = {
    "signal_of_confidence": frozenset({"cash_flow_statement_missing"}),
}

# The assembled report carries the refused/narrowed sections under this INTERNAL key (a
# leading underscore: `TickerReportResponse` ignores it, so it never reaches iOS). Both
# report doors read it to keep a report that lost Financials data to a degraded upstream
# build OUT of every shared cache — ticker_report_cache, and the deep door's cross-user
# `_lookup_shared_cache` reuse — while still delivering (and billing) it to its caller.
# NOT `report_degradation.REPORT_DEGRADED_KEY`: that one means "undeliverable, refund".
DEGRADED_SECTIONS_KEY = "_degraded_sections"


def report_degraded_sections(report: Any) -> List[str]:
    """The Financials sections a report lost to a degraded upstream build ([] if none).
    Tolerant of any blob shape — a non-dict or a malformed value reads as []."""
    if not isinstance(report, dict):
        return []
    raw = report.get(DEGRADED_SECTIONS_KEY)
    if isinstance(raw, (list, tuple)):
        return [str(r) for r in raw if r]
    return [str(raw)] if raw else []


def record_degraded_section(report: Dict[str, Any], section: str) -> None:
    """Add one lost section to a report, keeping any `assemble_report` already recorded. Every
    shared cache refuses a report that has one; its buyer still gets it."""
    lost = report_degraded_sections(report)
    if section not in lost:
        report[DEGRADED_SECTIONS_KEY] = [*lost, section]


# Growth: the FMP leg → the series it feeds (GrowthService._build_growth). A failed leg
# leaves those series EMPTY in the build; the others are complete.
_GROWTH_LEG_SERIES: Dict[str, Tuple[str, ...]] = {
    "annual_income": (
        "eps_annual", "revenue_annual", "net_income_annual", "operating_profit_annual",
    ),
    "quarterly_income": (
        "eps_quarterly", "revenue_quarterly", "net_income_quarterly",
        "operating_profit_quarterly",
    ),
    "annual_cashflow": (
        "free_cash_flow_annual", "operating_cash_flow_annual", "capital_expenditure_annual",
    ),
    "quarterly_cashflow": (
        "free_cash_flow_quarterly", "operating_cash_flow_quarterly",
        "capital_expenditure_quarterly",
    ),
}
_GROWTH_SERIES: Tuple[str, ...] = tuple(s for v in _GROWTH_LEG_SERIES.values() for s in v)
# Series only Ask Cay AI reads (`app.schemas.growth.GROWTH_CHAT_ONLY_SERIES`, imported above,
# 2026-11-14): no chart draws them, so they are never what keeps a narrowed build alive and the
# frozen `growth_chart` leaves them out (~25 KB per report, data the report never shows).
# `peer_group_levels` key of each series (GrowthService names FCF "fcf_*").
_GROWTH_LEVEL_KEY = {
    "free_cash_flow_annual": "fcf_annual", "free_cash_flow_quarterly": "fcf_quarterly",
}
# Legs whose failure costs ONLY the peer-benchmark overlay: the profile supplies the
# sector/industry the benchmark lookup keys on; "benchmarks" is a failed benchmark read.
_BENCHMARK_ONLY_LEGS = frozenset({"profile", "benchmarks"})


def _narrow_growth_chart(resp: Any, blocking: List[str]) -> Optional[Any]:
    """The Growth build with ONLY what its failed legs fed removed: a quarterly-income 429
    empties the quarterly income series (the annual chart stays), a profile failure
    strips the peer overlay (the company's own series stay). None when a reason is unknown
    (fail closed) or nothing measured is left."""
    if not hasattr(resp, "model_copy"):
        return None
    if any(r not in _GROWTH_LEG_SERIES and r not in _BENCHMARK_ONLY_LEGS for r in blocking):
        return None
    update: Dict[str, Any] = {}
    for leg in blocking:
        for series in _GROWTH_LEG_SERIES.get(leg, ()):
            update[series] = []
    strip_peers = any(r in _BENCHMARK_ONLY_LEGS for r in blocking)
    for series in _GROWTH_SERIES:
        if series in update:
            continue
        points = list(getattr(resp, series, None) or [])
        if strip_peers and points:
            update[series] = [
                p.model_copy(update={"sector_average_yoy": None, "sector_average_qoq": None})
                if hasattr(p, "model_copy") else p
                for p in points
            ]
    if not any(
        (update[s] if s in update else (getattr(resp, s, None) or []))
        for s in _GROWTH_SERIES if s not in GROWTH_CHAT_ONLY_SERIES
    ):
        return None
    levels = dict(getattr(resp, "peer_group_levels", None) or {})
    if strip_peers:
        levels = {}
    else:
        for series, value in update.items():
            if not value:
                levels.pop(_GROWTH_LEVEL_KEY.get(series, series), None)
    update["peer_group_levels"] = levels
    return resp.model_copy(update=update)


# Profit Power: the FMP leg → (the period list it feeds, "all" margins or "fcf" only).
_PROFIT_POWER_LEG: Dict[str, Tuple[str, str]] = {
    "annual_income": ("annual", "all"),
    "quarterly_income": ("quarterly", "all"),
    "annual_cashflow": ("annual", "fcf"),
    "quarterly_cashflow": ("quarterly", "fcf"),
}
_PROFIT_POWER_PEER_FIELDS = (
    "sector_average_net_margin", "sector_average_gross_margin",
    "sector_average_operating_margin", "sector_average_fcf_margin",
)


def _narrow_profit_power(resp: Any, blocking: List[str]) -> Optional[Any]:
    """The Profit Power build with only what its failed legs fed removed: an income leg
    empties that period list, a cash-flow leg blanks that list's FCF margin (company and
    peer), a profile/benchmark failure blanks every peer field. None when a reason is
    unknown (fail closed) or no period is left."""
    if not hasattr(resp, "model_copy"):
        return None
    if any(r not in _PROFIT_POWER_LEG and r not in _BENCHMARK_ONLY_LEGS for r in blocking):
        return None
    strip_peers = any(r in _BENCHMARK_ONLY_LEGS for r in blocking)
    update: Dict[str, Any] = {}
    for period in ("annual", "quarterly"):
        legs = [_PROFIT_POWER_LEG[r] for r in blocking if r in _PROFIT_POWER_LEG]
        if any(p == period and kind == "all" for p, kind in legs):
            update[period] = []
            continue
        blank: Dict[str, Any] = {}
        if any(p == period and kind == "fcf" for p, kind in legs):
            blank.update({"fcf_margin": None, "sector_average_fcf_margin": None})
        if strip_peers:
            blank.update({f: None for f in _PROFIT_POWER_PEER_FIELDS})
        if blank:
            update[period] = [
                p.model_copy(update=blank) if hasattr(p, "model_copy") else p
                for p in (getattr(resp, period, None) or [])
            ]
    annual = update.get("annual", getattr(resp, "annual", None) or [])
    quarterly = update.get("quarterly", getattr(resp, "quarterly", None) or [])
    if not annual and not quarterly:
        return None
    # The per-series peer levels follow the peer lines, exactly as `_narrow_growth_chart`
    # does: no peer line left → no level; an emptied period list → its level goes. A
    # frozen report must never name an "Industry"/"Sector" line that is not drawn.
    levels = dict(getattr(resp, "peer_group_levels", None) or {})
    if strip_peers:
        levels = {}
        update["peer_group_level"] = None
    else:
        emptied = [p for p in ("annual", "quarterly") if p in update and not update[p]]
        for period in emptied:
            levels.pop(period, None)
            # …and its per-margin keys ("annual.fcf_margin", profit_power v7).
            for key in [k for k in levels if k.startswith(f"{period}.")]:
                levels.pop(key, None)
        # A blanked FCF line (a failed cash-flow leg) loses its own level key too.
        for p, kind in [_PROFIT_POWER_LEG[r] for r in blocking if r in _PROFIT_POWER_LEG]:
            if kind == "fcf":
                levels.pop(f"{p}.fcf_margin", None)
        if emptied and getattr(resp, "peer_group_levels", None):
            # The single-level field is the annual line's level, else the quarterly
            # line's (profit_power_service); re-derive it from what is left.
            update["peer_group_level"] = levels.get("annual") or levels.get("quarterly")
    update["peer_group_levels"] = levels
    return resp.model_copy(update=update)


# Sections that keep what their healthy legs measured instead of being dropped whole.
_PARTIAL_SECTION_NARROWERS = {
    "growth_chart": _narrow_growth_chart,
    "profit_power": _narrow_profit_power,
}


def _refuse_degraded_financials(out: Any) -> None:
    """Drop (or narrow) every frozen Financials section whose service served a DEGRADED build.

    The services already refuse to PERSIST a partial build (it lives ~60 s in memory), but
    the report used to take whatever it was handed and freeze it into a 20-credit report
    shared through the caches. Now:

      * Growth / Profit Power keep what their healthy legs measured — a quarterly-income
        429 empties only the quarterly income series, a profile failure only the peer
        overlay (`_narrow_growth_chart` / `_narrow_profit_power`); an unknown reason drops
        the section;
      * every other degraded section is None — rendered as unavailable, exactly like a
        failed fetch.

    Either way the reason is recorded on `out.degraded_sections` (except a section whose
    only reasons describe the company, `_FROZEN_FINANCIALS_COMPANY_STATE`: None, not
    recorded), which keeps the collection out of ticker_data_cache and — carried onto the report under
    `DEGRADED_SECTIONS_KEY` — the report out of every shared report cache. It does NOT
    catch a feed that answers 200 with a wrong value (a dropped-digit EPS has no
    `degraded` reason): that is `_screen_eps_digit_glitches`. Never raises.
    """
    ticker = getattr(out, "ticker", "?")
    for attr, ignorable in _FROZEN_FINANCIALS_IGNORABLE.items():
        resp = getattr(out, attr, None)
        if resp is None:
            continue
        raw = getattr(resp, "degraded", None)
        reasons = [str(r) for r in raw] if isinstance(raw, (list, tuple)) else []
        blocking = [r for r in reasons if r not in ignorable]
        if not blocking:
            continue
        company_state = _FROZEN_FINANCIALS_COMPANY_STATE.get(attr, frozenset())
        if all(r in company_state for r in blocking):
            logger.info(
                "[report-section-unmeasured] ticker=%s step=%s: the vendor has no data to "
                "measure it (%s) — left out of the report; not an outage, so the "
                "collection and the report stay cacheable",
                ticker, attr, ", ".join(blocking),
            )
            setattr(out, attr, None)
            continue
        kept = None
        narrower = _PARTIAL_SECTION_NARROWERS.get(attr)
        if narrower is not None:
            try:
                kept = narrower(resp, blocking)
            except Exception as exc:  # a malformed build must never take the report down
                logger.warning(
                    "[report-degraded-section] %s: narrowing %s failed (%s: %s) — "
                    "dropping the section", ticker, attr, type(exc).__name__, exc,
                )
                kept = None
        if kept is not None:
            logger.warning(
                "[report-degraded-section] %s: %s served a PARTIAL build (degraded: %s) — "
                "kept the healthy legs only; the report will not be shared-cached",
                ticker, attr, ", ".join(blocking),
            )
        else:
            logger.warning(
                "[report-degraded-section] %s: %s served a PARTIAL build (degraded: %s) — "
                "dropped from the report instead of frozen into it",
                ticker, attr, ", ".join(blocking),
            )
        setattr(out, attr, kept)
        out.degraded_sections.append(f"{attr}:{'+'.join(blocking)}")


# Snapshot cards fetched WITH their build status (`get_*_snapshot_with_status`, which
# report the status of the build that produced the served value — a Tier-1 hit and an
# in-flight join included).
_SNAPSHOT_STATUS_ATTRS = frozenset(
    {"snap_profitability", "snap_health", "snap_growth", "snap_valuation"}
)


async def _await_with_status(call: Any) -> Any:
    """Run a zero-arg `*_with_status` call INSIDE the gathered coroutine, so building the
    task list can never raise (the service factory and the attribute lookup happen here,
    and a failure lands in `gather` like any other leg)."""
    return await call()


# Snapshot statuses that describe the COMPANY, not a failed upstream leg: a clean build
# with nothing measurable (a single 10-K, a fiscal-year-end change, a statement-less fund).
# Such a card carries only the neutral sentinel rating, so it is still left out (None), but
# the status repeats on every rebuild: recording it on `degraded_sections` kept the ticker
# out of ticker_data_cache and every shared report cache for good, so each open was a new
# 20-credit generation (round 3, P3/P4). A real outage always adds its own reason beside
# these (a leg name, "benchmarks", "status_unknown", ...), so it still blocks the caches.
_SNAPSHOT_COMPANY_STATE_REASONS = frozenset({"no_values", "health_check:no_metrics"})


def _settle_snapshot_result(out: Any, attr: str, result: Any, ticker: str) -> None:
    """Land one `(snapshot, degraded)` result on `out`.

    A snapshot built from a DEGRADED upstream (a 429'd ratios leg behind the health card,
    a partial Profit Power behind the profitability card) used to be frozen into the
    collection cache and every persona's vital scores for the close cycle. Now it is None
    — the vitals already fall back to their computed path — and `snap_<name>:<reasons>`
    goes on `out.degraded_sections`. Fail closed: a result without a readable status is
    refused, never trusted. A build whose ONLY reasons describe the company
    (`_SNAPSHOT_COMPANY_STATE_REASONS`) is also None but is not recorded, so the report
    stays cacheable. Never raises.
    """
    if isinstance(result, BaseException):
        logger.warning(
            f"Collector: {attr} failed for {ticker}: {type(result).__name__}: {result}"
        )
        setattr(out, attr, None)
        return
    if isinstance(result, tuple) and len(result) == 2:
        snapshot, raw = result
        if isinstance(raw, (list, tuple)):
            reasons = [str(r) for r in raw if r]
        else:
            reasons = ["status_malformed"]
    else:
        snapshot, reasons = result, ["status_unknown"]
    if snapshot is None:
        setattr(out, attr, None)
        return
    if reasons and all(r in _SNAPSHOT_COMPANY_STATE_REASONS for r in reasons):
        logger.info(
            "[report-snapshot-no-values] ticker=%s step=%s: the card has no measurable "
            "value (%s) — left out of the report; not an outage, so the collection and "
            "the report stay cacheable",
            ticker, attr, ", ".join(reasons),
        )
        setattr(out, attr, None)
        return
    if reasons:
        logger.warning(
            "[report-degraded-section] %s: %s was built from a DEGRADED upstream "
            "(degraded: %s) — dropped from the report instead of frozen into it",
            ticker, attr, ", ".join(reasons),
        )
        setattr(out, attr, None)
        out.degraded_sections.append(f"{attr}:{'+'.join(reasons)}")
        return
    setattr(out, attr, snapshot)


# Where a moat pillar's `peer_score` (the radar's gray "Peer Avg" point) came from, on the
# wire as `peer_source` (2026-10-28): the industry's own peer average, the AI's guess on an
# ai_legacy pillar, or the 5.0 midpoint placeholder. Only "industry" is a measured peer, so
# only it may be narrated as an edge or a gap (`narrative_prompts._measured_moat_dims`).
MOAT_PEER_SOURCE_INDUSTRY = "industry"
MOAT_PEER_SOURCE_AI = "ai_estimate"
MOAT_PEER_SOURCE_BASELINE = "baseline"

# Recorded on `out.degraded_sections` when a sector-history benchmark read FAILED.
_SECTOR_HISTORY_DEGRADED = "sector_history:benchmarks"
# Recorded on the REPORT's `DEGRADED_SECTIONS_KEY` (not on `out`) when `assemble_report`'s
# own benchmark reads FAILED: the moat scorer's sector medians or the radar's industry
# peer averages (`moat:benchmarks`, recorded once for either), or the competitor scoring's
# sector medians (a failed read there scores those peers on the fixed fallback bands).
_MOAT_BENCHMARKS_DEGRADED = "moat:benchmarks"
_COMPETITOR_BENCHMARKS_DEGRADED = "competitors:benchmarks"
# `moat_competition.competitor_source` of a list built from the checked competitor map
# (`competitor_map_service`): chat explains the list from it (iOS reads only the order).
COMPETITOR_SOURCE_FILING_MAP = "filing_map"
# The same, when no row it shows is named in the company's annual report (no report on file, no
# competition passage, or SEC down): the list is the model's own knowledge, each row checked.
COMPETITOR_SOURCE_KNOWLEDGE_MAP = "knowledge_map"
# Recorded on `out.degraded_sections` when the competitor map could not be built now (SEC, FMP
# or the model down, or not ready in time): this report uses the industry-peer fallback, and
# the collection and report stay out of the shared caches so the next one gets the real list.
_COMPETITOR_MAP_DEGRADED = "competitor_map:transient"


def _read_peer_line(
    lookup: Any, industry: str, sector: str, metrics: List[str], period_type: str,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Optional[str]], bool]:
    """One drill-down peer-line read: flat ``{metric: {period_label: value}}``, the peer
    level each metric's line comes from (``"industry"`` / ``"sector"``, or None when the
    line is empty or its cells do not name ONE level), and whether the read FAILED (a DB
    error inside the lookup) rather than answering "no rows".

    Reads `get_benchmark_series`: every period of a metric's line from ONE peer group (the
    industry when it is mature at the newest period, else the sector), so the dashed line
    never steps between populations where an industry's n crosses 20. The per-period
    merge (`get_benchmarks`) is right for a single value, not for a line (review
    2026-10-07). A lookup without the series reader (an older double) is read through
    `get_benchmarks`, and one exposing only the flat reader through
    `get_benchmark_values` (no levels); the `BenchmarkLookupFailed` flag is honoured on
    every path — the flat view's own plain-dict rebuild used to drop it.
    Synchronous: run it via `to_thread`.
    """
    rich_reader = getattr(lookup, "get_benchmark_series", None)
    if not callable(rich_reader):
        rich_reader = getattr(lookup, "get_benchmarks", None)
    if callable(rich_reader):
        raw = rich_reader(industry, sector, metrics, period_type)
        if not isinstance(raw, dict):
            return {}, {}, True
        flat: Dict[str, Dict[str, Any]] = {}
        levels: Dict[str, Optional[str]] = {}
        for metric, periods in raw.items():
            if not isinstance(periods, dict):
                continue
            flat[metric] = {
                label: cell["value"]
                for label, cell in periods.items()
                if isinstance(cell, dict) and "value" in cell
            }
            # A list, not a set: a malformed level (an unhashable value) must read as
            # "no single level", never raise the whole read into a failure.
            drawn = [
                cell.get("level")
                for cell in periods.values()
                if isinstance(cell, dict) and _finite_or_none(cell.get("value")) is not None
            ]
            first = drawn[0] if drawn else None
            levels[metric] = (
                first
                if first in ("industry", "sector") and all(lvl == first for lvl in drawn)
                else None
            )
        return flat, levels, lookup_failed(raw)
    raw = lookup.get_benchmark_values(industry, sector, metrics, period_type)
    if not isinstance(raw, dict):
        return {}, {}, True
    return (
        {m: dict(p) for m, p in raw.items() if isinstance(p, dict)},
        {},
        lookup_failed(raw),
    )


def _read_sector_history(
    lookup: Any, industry: str, sector: str, metrics: List[str], period_type: str,
) -> Tuple[Dict[str, Dict[str, Any]], bool]:
    """`_read_peer_line` without the levels: flat ``{metric: {period_label: value}}`` and
    whether the read FAILED. Synchronous: run it via `to_thread`."""
    flat, _levels, failed = _read_peer_line(lookup, industry, sector, metrics, period_type)
    return flat, failed


def _withheld_peer_line_reason(
    metric: str, line_level: Optional[str], industry: Any, sector: Any,
    *, network: bool = False,
) -> Optional[str]:
    """Why a drill-down peer line of ``metric`` is never drawn, or None.

    ``network`` is the company's `financials_metric_gate.resolve_payment_network` verdict
    (True only for a listed non-lender member — `NON_LENDER_MEMBERS`: a payment network or
    a non-lender fee business — of a mixed industry; the default False is the fail-closed
    answer for a caller with no ticker). Reasons:

      * ``"mixed_industry"`` — current ratio, quick ratio or interest coverage in an
        industry that mixes lenders with payment networks ("Financial - Credit Services":
        V, MA, PYPL beside AXP, COF, ENVA). A lender's row is omitted; a network's is kept
        but judged on absolute bands only, because the industry median pools lenders'
        meaningless values — so NO line, industry or sector, for any company there
        (`financials_metric_gate.peer_median_comparable`);
      * ``"payment_network"`` — EVERY other metric of a listed non-lender member of that
        industry (owner decision 2026-10-09, NET-4: D/E, ROE, margins, the multiples, the
        growth rates …): its cards judge everything on absolute bands (the Credit Services
        median is a lenders' yardstick), so no line either. A lender's lines there are
        drawn, as before;
      * ``"not_applicable"`` — the metric means nothing for the company's own industry
        (banks, insurers, lenders …): the Health card omits the row, so no line either;
      * ``"financial_services_sector"`` — the line is the Financial Services SECTOR median
        (`health_check_service._bank_pooled_sector_cell`), which the Health card already
        refuses to compare against. PERMANENT (2026-10-08), not a pending-rebuild guard:
        even with banks and insurers excluded, what remains of that sector for these
        metrics is shells, exchanges and developers — no peer group for SPGI's interest
        coverage or ICE's current ratio. A line not provably the INDUSTRY's own (level
        "sector" or unknown) counts as the sector's: fail closed.

    An industry line of a kept Financial Services industry is the company's own peers and
    is drawn; every other sector is untouched."""
    from app.services.health_check_service import _bank_pooled_sector_cell

    if metric not in GATED_METRICS:
        if not peer_median_comparable(metric, industry, network=network):
            return "payment_network"
        return None
    if is_mixed_lender_industry(industry):
        return "mixed_industry"
    if not peer_metric_applicable(metric, industry):
        return "not_applicable"
    if not peer_median_comparable(metric, industry, network=network):
        # Unreachable while every non-comparable metric is a non-applicable one or a mixed
        # industry's; kept so a future gate rule cannot draw a line the card refuses.
        return "not_comparable"
    if line_level != "industry" and _bank_pooled_sector_cell(metric, "sector", sector):
        return "financial_services_sector"
    return None


def _withhold_payment_network_lines(
    history: Any, *, network: bool, industry: Any, sector: Any, ticker: str,
) -> None:
    """Withhold, IN PLACE, every drill-down peer line a listed non-lender member's cards
    never compare — since 2026-10-09 (NET-4) EVERY line, on top of the liquidity / coverage lines `_fetch_sector_benchmark_history` already
    withheld for the whole mixed industry (the Credit Services median is a lenders'
    yardstick). Pass 2 applies it after that fetch, which gates without a company verdict
    (it knows no ticker). ``network`` is
    `financials_metric_gate.resolve_payment_network`'s verdict; False (a lender, an
    unlisted member, no ticker) changes nothing. A non-dict ``history`` (an empty or
    failed read) is left alone; a `BenchmarkLookupFailed` keeps its type. Never raises."""
    if network is not True or not isinstance(history, dict):
        return
    all_levels = history.get("levels")
    withheld: List[str] = []
    for tag in ("annual", "quarterly"):
        line = history.get(tag)
        levels = all_levels.get(tag) if isinstance(all_levels, dict) else None
        if not isinstance(levels, dict):
            levels = {}
        if not isinstance(line, dict):
            continue
        for metric in list(dict.fromkeys([*line, *levels])):
            reason = _withheld_peer_line_reason(
                metric, levels.get(metric), industry, sector, network=True)
            if reason is None:
                continue
            drawn = line.pop(metric, None)
            levels.pop(metric, None)
            if isinstance(drawn, dict) and any(
                _finite_or_none(v) is not None for v in drawn.values()
            ):
                withheld.append(f"{tag}:{metric}[{reason}]")
    if withheld:
        logger.info(
            "[report-sector-history] ticker=%s industry=%r sector=%r "
            "step=peer_line_gate_network: withheld %s — a listed non-lender member's cards "
            "judge every metric on absolute bands (the industry median pools lenders)",
            ticker, industry, sector, ", ".join(withheld),
        )


def _withhold_curated_company_lines(
    history: Any, *, withheld: Any, ticker: str,
) -> None:
    """Withhold, IN PLACE, the drill-down peer lines (and their levels) of every metric a
    curated per-company fact withholds (`financials_metric_gate.CURATED_WITHHELD_ROWS`: WU's
    current ratio, quick ratio and interest coverage) — the card omits those rows, so no
    line either, whatever the industry. ``withheld`` is the set
    `resolve_withheld_company_rows` returned (it logged the reasons). A non-dict
    ``history`` is left alone; a `BenchmarkLookupFailed` keeps its type. Never raises."""
    if not withheld or not isinstance(history, dict):
        return
    all_levels = history.get("levels")
    dropped: List[str] = []
    for tag in ("annual", "quarterly"):
        line = history.get(tag)
        levels = all_levels.get(tag) if isinstance(all_levels, dict) else None
        for metric in sorted(withheld):
            drawn = line.pop(metric, None) if isinstance(line, dict) else None
            if isinstance(levels, dict):
                levels.pop(metric, None)
            if drawn is not None:
                dropped.append(f"{tag}:{metric}")
    if dropped:
        logger.info(
            "[report-sector-history] ticker=%s step=peer_line_gate_curated: withheld %s — "
            "a curated per-company fact withholds these rows", ticker, ", ".join(dropped),
        )


def _peer_free_history() -> Dict[str, Any]:
    """The sector history of a company that compares no metric with a peer median (a
    listed non-lender member of a mixed industry): every line empty, as if every line had
    been read and withheld — `_fetch_dependent` makes no read for it. A fresh dict per
    call (pass 2 mutates the history in place)."""
    return {
        "annual": {}, "quarterly": {}, "levels": {"annual": {}, "quarterly": {}},
    }


def _settle_sector_history(out: Any, result: Any, ticker: str) -> None:
    """Land the pass-2 sector-history result on `out`. A failed benchmark read (or a
    raised fetch) keeps what loaded but records `_SECTOR_HISTORY_DEGRADED`, so the
    collection stays out of ticker_data_cache and the report out of every shared report
    cache: the missing sector line is a transient hole, not the company's shape. Never
    raises."""
    if isinstance(result, BaseException):
        logger.warning(
            "[report-sector-history] ticker=%s step=sector_history: fetch raised %s: %s — "
            "no sector line; the collection and report will not be shared-cached",
            ticker, type(result).__name__, result,
        )
        out.sector_benchmark_history = {}
        out.degraded_sections.append(_SECTOR_HISTORY_DEGRADED)
        return
    if lookup_failed(result):
        logger.warning(
            "[report-sector-history] ticker=%s step=sector_history: a benchmark read "
            "FAILED — kept what loaded; the collection and report will not be "
            "shared-cached", ticker,
        )
        out.sector_benchmark_history = dict(result)
        out.degraded_sections.append(_SECTOR_HISTORY_DEGRADED)
        return
    out.sector_benchmark_history = result or {}


# Recorded on `out.degraded_sections` when the industry dossier read was a TRANSIENT
# hole (Supabase read failure, a live TAM compute that raised / timed out, FRED down).
_INDUSTRY_TAM_DEGRADED = "industry_tam:transient"


def _settle_industry_tam(out: Any, result: Any, ticker: str, industry: Optional[str]) -> None:
    """Land the pass-2 industry-dossier result on `out`. A transient hole leaves the
    Moat TAM/CAGR at "—" for THIS report and records `_INDUSTRY_TAM_DEGRADED`, so the
    collection stays out of ticker_data_cache and the report out of every shared
    report cache — otherwise one 8-second FRED/Census stall would serve "—" to every
    user until the next close. A permanent gap (no industry-level figure exists) is
    NOT recorded: it must not keep the ticker out of the caches forever. Never raises."""
    if isinstance(result, BaseException):
        logger.warning(
            "[report-industry-tam] ticker=%s industry=%r step=industry_tam: raised %s: %s — "
            "no TAM/CAGR; the collection and report will not be shared-cached",
            ticker, industry, type(result).__name__, result,
        )
        out.industry_tam = None
        out.degraded_sections.append(_INDUSTRY_TAM_DEGRADED)
        return
    dossier, transient = result if isinstance(result, tuple) and len(result) == 2 else (result, False)
    out.industry_tam = dossier
    if transient:
        logger.warning(
            "[report-industry-tam] ticker=%s industry=%r step=industry_tam: transient "
            "dossier hole — TAM/CAGR shown as \"—\"; the collection and report will not "
            "be shared-cached", ticker, industry,
        )
        out.degraded_sections.append(_INDUSTRY_TAM_DEGRADED)


# A dropped-digit EPS (feed 0.169 for a real 1.69) answers 200 and carries no `degraded`
# reason, so the gate above never sees it; it became a permanent "-90% miss" in the
# Track Record. Its signature is a same-sign ratio to the estimate that sits on a power
# of ten (log10 within this tolerance of a whole number) outside the normal miss band.
# The rule (thresholds and all) lives in `_earnings_common.eps_digit_shift_suspect`, shared
# with earnings_service so the Financials tab and this Track Record agree on a quarter.
_eps_digit_shift_suspect = eps_digit_shift_suspect


def _gaap_eps_for(fiscal_date: Any, gaap_by_end: Dict[date, float]) -> Optional[float]:
    """The filed `epsDiluted` for the quarter ending on `fiscal_date` (exact, else the
    nearest period end within 10 days — the feed and the filing can disagree by a few
    days on a 52/53-week calendar)."""
    end = _iso_day(fiscal_date)
    if end is None or not gaap_by_end:
        return None
    if end in gaap_by_end:
        return gaap_by_end[end]
    best = min(gaap_by_end, key=lambda d: abs((d - end).days))
    return gaap_by_end[best] if abs((best - end).days) <= 10 else None


def _screen_eps_digit_glitches(out: Any) -> None:
    """Null the surprise of every EPS quarter with the dropped-digit signature, so the
    Track Record skips it instead of freezing a fabricated "-90% miss" (its filter needs a
    surprise). The actual is kept — never "corrected". Runs on the FRESH collection, where
    the quarterly income statement (the GAAP cross-check) is still attached. Never raises.
    """
    earnings = getattr(out, "earnings", None)
    ticker = getattr(out, "ticker", "?")
    try:
        quarters = list(getattr(earnings, "eps_quarters", None) or [])
        if not quarters:
            return
        gaap_by_end: Dict[date, float] = {}
        for rec in getattr(out, "income_q", None) or []:
            if not isinstance(rec, dict):
                continue
            end = _iso_day(rec.get("date"))
            eps = _num_or_none(rec.get("epsDiluted"))
            if end is not None and eps is not None:
                gaap_by_end.setdefault(end, eps)
        changed = False
        screened = []
        for q in quarters:
            if getattr(q, "surprise_percent", None) is not None and _eps_digit_shift_suspect(
                getattr(q, "actual_value", None), getattr(q, "estimate_value", None),
                _gaap_eps_for(getattr(q, "fiscal_date", None), gaap_by_end),
            ):
                gaap = _gaap_eps_for(getattr(q, "fiscal_date", None), gaap_by_end)
                logger.warning(
                    "[report-eps-digit-glitch] %s %s (%s): feed EPS %s vs estimate %s "
                    "(GAAP %s) has the dropped-digit signature — left out of the Track "
                    "Record", ticker, getattr(q, "quarter", "?"),
                    getattr(q, "fiscal_date", None), getattr(q, "actual_value", None),
                    getattr(q, "estimate_value", None), gaap,
                )
                screened.append(q.model_copy(update={"surprise_percent": None}))
                changed = True
            else:
                screened.append(q)
        if changed:
            out.earnings = earnings.model_copy(update={"eps_quarters": screened})
    except Exception as exc:
        logger.warning(
            "[report-eps-digit-glitch] %s: screen failed (%s: %s) — earnings left as served",
            ticker, type(exc).__name__, exc,
        )


# The split lookups cost two price-history calls and run only for a ticker that may have split.
# Bounded so a hanging one costs a figure, not the report.
_SPLIT_LOOKUP_TIMEOUT_SECONDS: float = 20.0


def _dict_rows(rows: Any) -> List[Dict[str, Any]]:
    """The dict rows of an FMP list answer; [] for anything else."""
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, (list, tuple)) else []


def _latest_equity(out: Any) -> Optional[float]:
    """`totalStockholdersEquity` on the newest balance sheet held: quarterly (what the
    Profitability card reads), else annual. None when neither states it."""
    for rows in (getattr(out, "balance_q", None), getattr(out, "balance", None)):
        newest = max(_dict_rows(rows), key=lambda r: str(r.get("date") or ""), default=None)
        equity = _finite_or_none((newest or {}).get("totalStockholdersEquity"))
        if equity is not None:
            return equity
    return None


def _interest_coverage_reading(value: Any, income_row: Any) -> Optional[float]:
    """A coverage ratio that is a reading, else None (2026-12-20). FMP answers exactly 0 for a
    period with no interest expense, or one it has not filled in yet, which drew the safest case
    as "0.0x". A 0 beside a real interest expense and every negative value are kept — the Health
    card's rule (`health_check_service`)."""
    coverage = _num_or_none(value)
    if coverage == 0:
        expense = _num_or_none(income_row.get("interestExpense")) \
            if isinstance(income_row, dict) else None
        if not expense:
            return None
    return coverage


class TickerReportDataCollector:
    """Fetches and shapes every non-AI field of TickerReportResponse."""

    def __init__(
        self,
        fmp: Optional[FMPClient] = None,
    ):
        self.fmp = fmp or get_fmp_client()

    # ── Main entry point ──────────────────────────────────────────────

    async def collect(
        self, ticker: str, persona_key: str
    ) -> CollectedTickerData:
        """Persona-neutral collection, cached by ticker (24h).

        The expensive FMP fan-out + deterministic assembly run ONCE per ticker;
        every persona reuses that base, and only the per-persona layer (score +
        Stage B narratives) differs downstream. persona_key affects ONLY
        out.persona_key and out.meta["agent"] during collection, so we apply the
        requesting persona to the (possibly cached) neutral base here.

        Reached only by the two report doors' PAID runs (and the owner's measurement
        script), so it asks for the paid check: a stored collection that a newer reported
        quarter has superseded is collected again (`ticker_data_cache.get_or_collect`).
        """
        ticker = ticker.upper().strip()
        # Lazy import breaks the import cycle (the cache module needs the
        # CollectedTickerData type from this module).
        from app.services.ticker_data_cache import get_or_collect

        base = await get_or_collect(ticker, lambda: self._collect_fresh(ticker), paid=True)
        # DEEP-copy the neutral base before stamping the persona. Under the
        # ticker-keyed _INFLIGHT dedup, concurrent same-ticker callers all
        # receive the SAME base instance; a shallow dataclasses.replace would
        # leave every nested mutable (computed, the *_vital/*_partial dicts,
        # raw FMP lists) ALIASED across personas, so an in-place mutation in
        # assemble_report could bleed across concurrent reports. A deep copy gives this
        # request its own object graph; cost is sub-ms vs. the Gemini Stage A/B
        # seconds that follow.
        return replace(
            copy.deepcopy(base),
            persona_key=persona_key,
            meta={**(base.meta or {}), "agent": _AGENT_MAP.get(persona_key, "buffett")},
        )

    async def _collect_fresh(self, ticker: str) -> CollectedTickerData:
        """The actual persona-NEUTRAL collection — FMP fan-out + deterministic
        assembly. Built under a canonical default persona; collect() applies the
        real requesting persona afterward. This is what get_or_collect caches."""
        # Taken BEFORE the first fetch: the close this report is built on can be no newer than
        # this instant. The caches judge freshness by it, so a run that crosses 18:00 ET is not
        # kept as the NEXT session's report (2026-12-20).
        collected_at = datetime.now(timezone.utc)
        out = CollectedTickerData(ticker=ticker, persona_key="warren_buffett")
        # The provenance stamp every cached-collection / cross-user report reader requires
        # (see the field). Set here and ONLY here: this is the one producer of a collection
        # that gets cached, and it runs no grounded research.
        out.grounding_free = True

        await self._fetch_all(out)
        if not out.profile:
            # Profile is the only non-recoverable miss — without it we
            # don't even know the company name.
            raise ValueError(f"No company profile found for ticker: {ticker}")

        self._compute_metrics(out)
        # Worker thread: `_build_sections` reads the SYNCHRONOUS sector-benchmark lookup
        # (sync supabase-py + a time.sleep retry) for the peer-group label, and the
        # section assembly is CPU work besides. `out` is not published to anyone until
        # this coroutine returns, so no other task can see it mid-build.
        await asyncio.to_thread(self._build_sections, out)
        # After `_build_sections`, which assigns `out.meta` afresh.
        out.meta["collected_at"] = collected_at.isoformat()
        # No grounded web research here any more: the price-move catalyst and the
        # geopolitical overlay used Google Search grounding, retired 2026-10-02 for its
        # terms (test_no_google_search_grounding.py). The FMP catalyst already in
        # `price_action_partial` and the FRED/FMP macro factors are the report's sources.
        await self._apply_intraday_chart(out)
        return out

    async def _apply_intraday_chart(self, out: "CollectedTickerData") -> None:
        """For a short-window BIG move, swap the daily sparkline for HOURLY
        closes so the chart shows intraday texture instead of a smooth daily
        line. Detection (%, label, σ, tier) is unchanged — only the rendered
        `prices` array changes. Graceful daily fallback on failure or when
        hourly history is too sparse.
        """
        pa = out.price_action_partial or {}
        tier = pa.get("tier")
        change_days = pa.get("_change_days")
        if (not pa or not tier or tier == "Typical"
                or not change_days or change_days > _INTRADAY_MAX_DAYS):
            return  # not a big move, or the window is long enough for daily
        # Exactly the detection window: from its opening bar to its last SETTLED bar.
        # `_change_days` counts sessions now, so "today − (days + 5)" could start inside
        # the window, and "to today" pulled in the unsettled session the card excludes.
        win_start = pa.get("_window_start")
        win_end = pa.get("_last_bar")
        if not (isinstance(win_start, str) and isinstance(win_end, str)):
            today = datetime.now(timezone.utc).date()
            win_start = (today - timedelta(days=int(change_days) * 7 // 5 + 5)).isoformat()
            win_end = today.isoformat()
        try:
            rows = await self.fmp.get_intraday_prices(
                out.ticker, interval="1hour",
                from_date=win_start, to_date=win_end,
            )
        except Exception as exc:
            logger.warning("intraday chart fetch failed for %s: %s", out.ticker, exc)
            return  # fallback: keep the daily sparkline
        closes = _intraday_closes(rows)
        if len(closes) < _INTRADAY_MIN_POINTS:
            return  # too sparse to be worth it → keep the daily line
        pa["prices"] = [round(c, 2) for c in closes]
        # The event dot indexes into the DAILY array; re-mapping it to hourly
        # by date is noisy, so drop the marker for the hourly view — the
        # catalyst is still named in the badge + Insight.
        pa["event"] = None
        logger.info(
            "intraday chart for %s: %d hourly points (~%d-day window)",
            out.ticker, len(closes), int(change_days),
        )

    # ── Phase 1: parallel fetch ───────────────────────────────────────

    async def _fetch_all(self, out: CollectedTickerData) -> None:
        """Fetch FMP endpoints + AnalystService + HoldersService in parallel.

        Each call is logged on failure and falls back to an empty
        default. Only the company-profile miss aborts the pipeline (in
        `collect`); everything else degrades gracefully.
        """
        ticker = out.ticker

        # Lazy imports avoid circulars (HoldersService imports get_supabase
        # which we don't want at module-import time in tests).
        from app.services.analyst_service import AnalystService
        from app.services.holders_service import HoldersService
        from app.services.profitability_snapshot_service import (
            get_profitability_snapshot_service,
        )
        from app.services.health_snapshot_service import (
            get_health_snapshot_service,
        )
        from app.services.growth_snapshot_service import (
            get_growth_snapshot_service,
        )
        from app.services.profit_power_service import get_profit_power_service
        from app.services.valuation_snapshot_service import (
            get_valuation_snapshot_service,
        )
        from app.services.revenue_breakdown_service import (
            get_revenue_breakdown_service,
        )
        from app.services.signal_of_confidence_service import (
            get_signal_of_confidence_service,
        )
        from app.services.earnings_service import get_earnings_service
        from app.integrations.finra_short_interest import get_short_interest

        analyst_service = AnalystService()
        holders_service = HoldersService()

        # 365-day insider window — matches `_build_insider_sections`' cutoff so
        # the report's buy/sell totals cover a full 12 months. Page the insider
        # fetch back to here instead of grabbing only the most-recent 200 rows,
        # which truncates the window on active tickers.
        insider_since = (
            datetime.now(timezone.utc) - timedelta(days=365)
        ).strftime("%Y-%m-%d")

        # Frozen Future Forecast price overlay must reach the leftmost of the last
        # ~5 reported years (see _build_annual_timeline). FMP caps the historical
        # window when `from` is omitted, which left the price line starting years
        # after the leftmost bar. Pin an explicit ~6y floor (5 shown actual years +
        # 1y margin for the earliest year's January weeks) so the overlay spans
        # every actual bar; _build_timeline_prices trims to the timeline's year_min
        # and downsamples to weekly, so the extra depth is filtered/thinned, never
        # shown raw. Newly-IPO'd names auto-start at first trade. Recent-window
        # consumers (recent_prices[:200], _monthly_closes) read the newest end and
        # are unaffected — a further-back `from` only appends older rows at the tail.
        hist_from = date(datetime.now(timezone.utc).year - 6, 1, 1).isoformat()

        profile = asyncio.ensure_future(self.fmp.get_company_profile(ticker))
        income_q = asyncio.ensure_future(self.fmp.get_income_statement(ticker, "quarter", 40))
        count_known = asyncio.ensure_future(_share_count_known(ticker, profile, income_q))

        # Each entry: (attribute_name, awaitable, default_on_failure)
        tasks: List[Tuple[str, Any, Any]] = [
            ("profile", profile, {}),
            # FMP's DCF is RETIRED while settings.DCF_ENABLED: the Caydex Fair Value Estimate
            # (documents/research/dcf-methodology-v2.md) drives fair value instead.
            (("caydex_dcf", _once_known(count_known, lambda: _caydex_dcf(ticker)), None)
             if settings.DCF_ENABLED else ("dcf", self.fmp.get_dcf(ticker), {})),
            ("quote", price_source(self).get_quote(ticker), {}),
            # 10y annual depth (was 5) so the Fundamentals & Growth cards'
            # tap-to-expand history charts a full decade. All downstream
            # consumers use [0]/[1] or iterate — more rows only adds context.
            ("income", self.fmp.get_income_statement(ticker, "annual", 10), []),
            ("balance", self.fmp.get_balance_sheet(ticker, "annual", 10), []),
            ("cash_flow", self.fmp.get_cash_flow_statement(ticker, "annual", 10), []),
            ("key_metrics", self.fmp.get_key_metrics(ticker, "annual", 10), []),
            ("ratios", self.fmp.get_financial_ratios(ticker, "annual", 10), []),
            # Current (TTM) multiples for the headline values + the AI context. Same
            # endpoint the peer fan-out already uses, so no new client surface.
            ("ratios_ttm", self.fmp.get_ratios_ttm(ticker), []),
            # Quarterly counterparts — TRANSIENT. These attrs are NOT declared
            # dataclass fields, so the ticker_data_cache serializer (which
            # iterates dataclasses.fields) skips them and the cache stays
            # small. They exist only between _fetch_all and _compute_metrics,
            # where _build_fundamentals_history folds them into the compact
            # per-metric series carried on fundamental_metrics_partial. 40
            # quarters (~10y) → a horizontally-scrollable Quarterly chart with
            # plenty of columns (and more positive-FCF periods for P/FCF).
            # Read later via getattr(out, "<name>", []).
            ("income_q", income_q, []),
            ("balance_q", self.fmp.get_balance_sheet(ticker, "quarter", 40), []),
            ("cash_flow_q", self.fmp.get_cash_flow_statement(ticker, "quarter", 40), []),
            ("key_metrics_q", self.fmp.get_key_metrics(ticker, "quarter", 40), []),
            ("ratios_q", self.fmp.get_financial_ratios(ticker, "quarter", 40), []),
            # Pull 10 years of analyst estimates so we have up to 4 forward years
            # on-screen, plus the FY immediately before the leftmost visible bar
            # as its off-screen YoY anchor. FMP returns newest-by-date first and
            # keeps the consensus of years already reported; sorted-ascending
            # those sit on the left and forward estimates on the right, which lets
            # the window helper pick "current = first FY with date >= today".
            ("estimates", self.fmp.get_analyst_estimates(ticker, "annual", 10), []),
            ("historical", self.fmp.get_historical_prices(ticker, from_date=hist_from), {}),
            ("news", self.fmp.get_stock_news(ticker, _NEWS_FEED_LIMIT), []),
            # FAIL-CLOSED window fetch (typed raise / FMPPartialPageException), landed by
            # `_settle_insider_rows`: an outage is "unavailable", never "Buys 0".
            (
                "insider_trades",
                self.fmp.get_insider_trades_since(
                    insider_since, symbol=ticker,
                    page_size=INSIDER_PAGE_SIZE, max_pages=INSIDER_MAX_PAGES,
                ),
                [],
            ),
            ("beneficial_owners", self.fmp.get_beneficial_ownership(ticker), []),
            (
                "segments_raw",
                self.fmp.get_revenue_product_segmentation(ticker, "annual", "flat"),
                [],
            ),
            # The FULL /stable/earnings rows (one call, the same endpoint the dates came
            # from): the price-action section reads each report's EPS / revenue actual vs
            # estimate. `earnings_dates` is derived from these rows after the gather; the
            # rows themselves stay a transient attribute (not a dataclass field), so the
            # collection cache shape is unchanged.
            (
                "earnings_rows",
                self.fmp.get_earning_calendar_full(ticker, raise_errors=True),
                [],
            ),
            ("analyst_analysis", analyst_service.get_analysis(ticker), None),
            # WITH its build status: a degraded holders build must not be frozen into the
            # collection (`_settle_holders_result`).
            (
                "holders_response",
                _once_known(count_known, lambda: holders_service.get_holders_with_status(ticker)),
                None,
            ),
            # Capital Allocation (buybacks + dividends) — same service the
            # Financials tab's "Signal of Confidence" uses (own 2-tier cache).
            (
                "signal_of_confidence",
                _once_known(
                    count_known,
                    lambda: get_signal_of_confidence_service().get_signal_of_confidence(ticker),
                ),
                None,
            ),
            # Earnings beat/miss track record — structured quarterly surprises.
            ("earnings", get_earnings_service().get_earnings(ticker), None),
            # Short interest snapshot + 12-month FINRA series (Hidden Market
            # Signals). Own 16-18 day cache; degrades to None.
            ("short_interest", get_short_interest(ticker), None),
            # Shares float — the canonical "% of float" divisor (matches the
            # Overview tab's Short % of Float). Cheap single FMP call.
            ("shares_float", read_float_row(self.fmp, ticker), {}),
            # Snapshot services — same data the Financials tab shows in
            # TickerDetailView. Fetching here gives the report cards the
            # exact same numbers the user already sees on the other view.
            #
            # Each WITH its build status (`_settle_snapshot_result`): a card built from a
            # degraded upstream is refused, never frozen into the collection cache and
            # every persona's vital scores.
            (
                "snap_profitability",
                _await_with_status(
                    lambda: get_profitability_snapshot_service()
                    .get_profitability_snapshot_with_status(ticker)
                ),
                None,
            ),
            (
                "snap_health",
                _once_known(
                    count_known,
                    lambda: get_health_snapshot_service().get_health_snapshot_with_status(ticker),
                ),
                None,
            ),
            (
                "snap_growth",
                _await_with_status(
                    lambda: get_growth_snapshot_service().get_growth_snapshot_with_status(ticker)
                ),
                None,
            ),
            # Full rich Growth chart — the SAME GrowthService data the snapshot
            # derives from (5-min cache → effectively a cache hit here, no extra
            # FMP fan-out). Frozen into the report so the paid Growth card matches
            # the free TickerDetailView chart. Fetched WITH its status so a partial
            # build is refused below (`_refuse_degraded_financials`), never frozen.
            (
                "growth_chart",
                _growth_chart_with_status(ticker),
                None,
            ),
            # Full rich Profit Power chart (margins + per-margin sector medians) —
            # the SAME ProfitPowerService data the free TickerDetailView chart uses,
            # frozen so the paid Profitability drill-down matches it exactly. Unlike
            # growth_chart this isn't otherwise pre-warmed, so it's a genuine FMP
            # fan-out on a cold report (its own 2-tier cache covers warm hits).
            (
                "profit_power",
                get_profit_power_service().get_profit_power(ticker),
                None,
            ),
            (
                "snap_valuation",
                _once_known(
                    count_known,
                    lambda: get_valuation_snapshot_service()
                    .get_valuation_snapshot_with_status(ticker),
                ),
                None,
            ),
            (
                "revenue_breakdown",
                get_revenue_breakdown_service().get_revenue_breakdown(ticker),
                None,
            ),
            # Peer ticker list — needed by pass 2 to fan out for peer
            # profiles. Cheap (single FMP call); kept in pass 1 so we
            # don't pay an extra round-trip when peers are empty.
            ("peer_tickers", self.fmp.get_stock_peers(ticker), []),
            # Earnings-call transcript — primary source for TAM extraction
            # (PR 3) and management-guidance extraction (PR 6). Two FMP
            # calls under the hood (list + content) but small payloads.
            ("transcript", self.fmp.get_earning_call_transcript(ticker), ""),
            # Macro indicators (PR 4) — commodities + FX + VIX + 10Y.
            # One FMP call per symbol via stock-price-change which already
            # returns 1D / 5D / 1M / 1Y % changes; no historical fetch
            # needed. Total ~10 extra parallel calls per request.
            ("macro_indicators", self._fetch_macro_indicators(), []),
            # FRED indicators (PR 5) — CPI / Fed Funds / 10Y / yield curve.
            # 4 FRED API calls behind a 6h in-memory cache, so usually 0
            # network calls per request after a worker warms up. No-op
            # when FRED_API_KEY is missing.
            ("fred_indicators", self._fetch_fred_indicators(), []),
        ]

        try:
            results = await asyncio.gather(
                *(t[1] for t in tasks), return_exceptions=True
            )
        finally:
            count_known.cancel()  # nothing to do unless this report was given up

        for (attr, _coro, default), result in zip(tasks, results):
            _settle_pass1_result(out, attr, result, default, ticker)
        out.cards_on_checked_count = count_known.result()  # read by `_count_every_share_class`
        _note_partial_macro(out, ticker)

        out.earnings_rows = _clean_earnings_rows(getattr(out, "earnings_rows", None), ticker)
        out.earnings_dates = sorted(
            {str(r["date"])[:10] for r in out.earnings_rows}, reverse=True,
        )

        # A Financials section served from a PARTIAL build must not be frozen into the
        # report (or the shared collection cache) — see the function's docstring.
        _refuse_degraded_financials(out)
        # A feed value that answered 200 but is a dropped digit carries no `degraded`
        # reason; screened here while the quarterly filings are still attached.
        _screen_eps_digit_glitches(out)

        # ── Pass 2: fetches that depend on pass-1 results ─────────────
        # peer_profiles needs peer_tickers; sector_aggregates needs
        # profile.sector. Both can run in parallel within the second pass.
        await self._fetch_dependent(out)

    async def _fetch_fred_indicators(self) -> List[Dict[str, Any]]:
        """Fetch FRED snapshots (CPI, Fed Funds, 10Y, T10Y2Y) in parallel.

        Returns dicts mirroring `FREDSeriesSnapshot` shape so downstream
        code can stay JSON-friendly without importing the dataclass.
        Empty list when the FRED API key is missing — caller treats that
        as "FRED unavailable" and skips the corresponding risk factors.
        """
        # Lazy import — keeps the FRED dependency out of test paths that
        # don't exercise the macro module (e.g. schema-parity tests).
        from app.integrations.fred import (
            MACRO_SERIES,
            FREDSeriesSnapshot,
            get_fred_client,
            read_failed_transiently,
        )

        client = get_fred_client()
        if not client.is_configured:
            return []
        lost: List[str] = []

        async def _one(series_id: str) -> Optional[FREDSeriesSnapshot]:
            try:
                snap = await client.get_snapshot(series_id)
                if snap is None and read_failed_transiently(series_id):
                    lost.append(series_id)
                return snap
            except Exception as e:
                if _is_transient_fetch_failure(e):
                    lost.append(series_id)
                logger.warning(
                    f"FRED snapshot failed for {series_id}: "
                    f"{type(e).__name__}: {e}"
                )
                return None

        snaps = await asyncio.gather(
            *[_one(sid) for sid in MACRO_SERIES.keys()]
        )
        out = _MacroRows()
        out.transient_missing = tuple(sorted(lost))
        for snap in snaps:
            if snap is None:
                continue
            out.append({
                "series_id": snap.series_id,
                "latest": snap.latest,
                "as_of": snap.as_of,
                "yoy_pct": snap.yoy_pct,
                "change_6mo_pct": snap.change_6mo_pct,
                "change_6mo_relative_pct": snap.change_6mo_relative_pct,
            })
        return out

    async def _fetch_macro_indicators(self) -> List[Dict[str, Any]]:
        """Market-wide macro snapshot, shared across all tickers.

        The snapshot depends only on `_MACRO_SYMBOLS` (identical for every
        ticker), so it's cached at module scope (1h TTL) with `_inflight`
        dedup — a burst of concurrent reports triggers ONE FMP fetch, not
        one per ticker. The cache-miss work lives in the `_uncached` variant.
        """
        key = ",".join(_MACRO_SYMBOLS)
        cached = _macro_snapshot_cache.get(key)
        if cached is not None and (
            time.time() - cached[0]
        ) < _MACRO_SNAPSHOT_TTL_SECONDS:
            return cached[1]

        inflight = _macro_snapshot_inflight.get(key)
        if inflight is not None:
            return await asyncio.shield(inflight)

        async def _run() -> List[Dict[str, Any]]:
            # The cache write lives INSIDE the shared task, not in the leader's frame.
            # It used to run after the leader's `await task`, so a cancelled leader
            # (shutdown, a client disconnect, a report hitting its pipeline timeout)
            # threw the finished result away even though every joiner had already been
            # served it — and the next caller re-ran the whole FMP fan-out.
            snapshot = await self._fetch_macro_indicators_uncached()
            # Cache-write only on success; never cache an exception. A snapshot short of a
            # series an outage dropped is back-dated, so it expires after
            # `_MACRO_PARTIAL_TTL_SECONDS` instead of an hour.
            stamped = time.time()
            if getattr(snapshot, "transient_missing", ()):
                stamped -= _MACRO_SNAPSHOT_TTL_SECONDS - _MACRO_PARTIAL_TTL_SECONDS
            _macro_snapshot_cache[key] = (stamped, snapshot)
            return snapshot

        task = asyncio.ensure_future(_run())
        _macro_snapshot_inflight[key] = task
        # Pop from the done-callback rather than a `finally`: the entry must live as
        # long as the TASK does, not as long as the leader's await does. A `finally`
        # that fires on the leader's cancellation would drop a still-running task from
        # the map, so the next caller would start a second identical fan-out.
        task.add_done_callback(lambda _t: _macro_snapshot_inflight.pop(key, None))
        # SHIELDED for the same reason every joiner is: this frame being cancelled must
        # not cancel the work everyone else is waiting on.
        return await asyncio.shield(task)

    async def _fetch_macro_indicators_uncached(self) -> List[Dict[str, Any]]:
        """Fetch the latest level + 5D/1M/3M/1Y windows for each `_MACRO_SERIES` entry.

        One licensed call per series — FRED `get_observations` (6h-cached in
        `integrations/fred.py`) or FMP `historical-price-eod/full` for the two entitled
        ETF-backed series — then every window is computed locally by
        `price_window.window_change_pct`, which sorts by date and bisects on the calendar
        rather than trusting row order or an observation index.

        Replaces two calls per symbol to `stock-price-change` + `quote`, BOTH of which
        were refused (see the `_MACRO_SERIES` note). A failure degrades to a dropped row
        rather than corrupting the gather — but unlike before it is LOGGED at warning,
        because "the whole tier silently returned []" is precisely how this stayed broken
        through 6,000 green tests.
        """
        from app.services.price_window import (
            series_from_observations,
            series_from_rows,
            window_change_pct,
            latest_value,
        )
        from app.services.price_volatility import realized_volatility_pct

        today = datetime.now(timezone.utc).date()
        start = (today - timedelta(days=_MACRO_HISTORY_DAYS)).isoformat()
        end = today.isoformat()
        lost: List[str] = []

        def _note_if_transient(spec: "_MacroSpec", exc: Optional[BaseException] = None) -> None:
            """Record a dropped series the next read may bring back. FMP has GLD and SPY on
            every trading day, so an empty or short 200 from it is a hiccup; a FRED series is
            one only when its own read just failed (an unconfigured key never is)."""
            if exc is not None:
                transient = _is_transient_fetch_failure(exc)
            elif spec.source == "fred":
                from app.integrations.fred import read_failed_transiently

                transient = read_failed_transiently(spec.ref)
            else:
                transient = True
            if transient:
                lost.append(spec.key)

        async def _series(spec: "_MacroSpec") -> List[Tuple[Any, float]]:
            if spec.source == "fred":
                from app.integrations.fred import get_fred_client

                client = get_fred_client()
                if not client.is_configured:
                    return []
                # `limit` is part of the FRED cache key, so keep it stable across calls.
                obs = await client.get_observations(spec.ref, limit=_MACRO_HISTORY_DAYS)
                return series_from_observations(obs)
            rows = await self.fmp.get_historical_prices(spec.ref, start, end)
            return series_from_rows(rows)

        async def _one(spec: "_MacroSpec") -> Optional[Dict[str, Any]]:
            try:
                series = await _series(spec)
                if spec.source != "fred" and spec.ref == _MARKET_SERIES_SYMBOL and series:
                    _market_series_cache[_MARKET_SERIES_SYMBOL] = (time.time(), list(series))
                if not series:
                    logger.warning(
                        "macro series %s (%s:%s) returned no usable observations — "
                        "the factor it feeds will be omitted",
                        spec.key, spec.source, spec.ref,
                    )
                    _note_if_transient(spec)
                    return None

                if spec.source == "realized_vol":
                    closes = [v for _, v in series]
                    level = realized_volatility_pct(closes)
                    if level is None:
                        logger.warning(
                            "macro series %s: not enough history for realized "
                            "volatility (%d closes)", spec.key, len(closes),
                        )
                        _note_if_transient(spec)
                        return None
                    # The trend arm compares today's vol with a month ago's, computed
                    # the same way — NOT the price change of SPY, which is a different
                    # quantity and would read as "volatility fell" on a rally.
                    prior = realized_volatility_pct(closes[:-21]) if len(closes) > 42 else None
                    change_1m = (
                        round((level / prior - 1.0) * 100.0, 4)
                        if prior and prior > 0 else None
                    )
                    return {
                        "symbol": spec.key,
                        "label": spec.label,
                        "level": level,
                        "change_5d_pct": None,
                        "change_1m_pct": change_1m,
                        "change_3m_pct": None,
                        "change_1y_pct": None,
                    }

                return {
                    "symbol": spec.key,
                    "label": spec.label,
                    "level": latest_value(series),
                    "change_5d_pct": window_change_pct(series, 5),
                    "change_1m_pct": window_change_pct(series, 30),
                    "change_3m_pct": window_change_pct(series, 90),
                    "change_1y_pct": window_change_pct(series, 365),
                }
            except Exception as e:
                logger.warning(
                    "macro indicator fetch failed for %s (%s:%s): %s: %s",
                    spec.key, spec.source, spec.ref, type(e).__name__, e,
                )
                _note_if_transient(spec, e)
                return None

        results = await asyncio.gather(*[_one(spec) for spec in _MACRO_SERIES])
        rows = _MacroRows(r for r in results if r is not None)
        rows.transient_missing = tuple(sorted(lost))
        if not rows:
            logger.error(
                "macro indicator tier produced NOTHING for any of %s — every "
                "deterministic macro factor will be missing from this report",
                list(_MACRO_SYMBOLS),
            )
        return rows

    async def _fetch_dependent(self, out: CollectedTickerData) -> None:
        """Second-pass fetches that depend on first-pass data resolving.

        Kept separate so the first pass stays a flat parallel gather
        (easy to reason about, no per-task ordering bugs). All sub-tasks
        here degrade gracefully — peer profiles missing means the Moat
        module's competitor list is empty, sector aggregates missing
        falls back to a peer-derived computation, FRED TAM missing
        falls back to "hide the TAM column".
        """
        ticker = out.ticker
        profile_data = out.profile or {}
        sector = profile_data.get("sector")
        industry = profile_data.get("industry")

        # Peers are the deterministic set: FMP's `/stock-peers` plus same-industry
        # universe constituents. (A Gemini grounded-research list — ranked, with a
        # "competes in" segment per peer — used to come first; it was retired
        # 2026-10-02 with Google Search grounding, whose terms forbid caching a grounded
        # answer for 100 days and serving it to every user.)
        #
        # FMP's `/stock-peers` is unreliable — micro-cap noise, mega-cap
        # misclassifications, or too few candidates. We always augment from
        # same-industry universe constituents when industry is known; FMP peers stay
        # first in the dedup'd list, universe peers are supplemental. The "don't
        # fabricate" guarantee is preserved by the max(focal × 5%, $5B) market-cap
        # floor + the 5-row (`_COMPETITOR_MAX_N`) cap in `_build_competitors()`.
        #
        # Since 2026-12-21 (owner, "10-K first, then AI") the checked competitor map comes
        # FIRST: when it has rows, the peers are exactly its tickers, most direct first, and the
        # industry list below is not read at all. It is only the fallback for a company the map
        # could not be built for, or whose mapped rivals cannot be shown today.
        #
        # The reads that do not depend on the peer list start BEFORE the map is awaited, so a
        # cold map (up to COMPETITOR_MAP_TIMEOUT_SECONDS) overlaps them instead of adding to them.
        # `_build_sections` values an open-market Form 4 row with no price at its close, which
        # is on the wrong share basis before a split. Read only for such a row.
        insider_splits_task = (
            insider_split_days(corporate_actions_source(self), ticker)
            if needs_close(out.insider_trades) else asyncio.sleep(0, result=[])
        )
        # The same window as the lookup above, so when both run they share one derivation.
        insider_split_rows_task = self._fetch_insider_split_rows(out)
        sector_agg_task = (
            get_sector_aggregates(sector)
            if sector else asyncio.sleep(0, result=None)
        )
        # Industry dossier read — GUARANTEES every ticker gets data via
        # the service's 4-tier fallback (Census → industry-FRED →
        # sector-FRED → all-industry USNGSP). The weekly batch
        # pre-computes most industries; the read path computes any
        # missing ones live (one-time cost, memoized for 5 min). Imported
        # lazily so the FRED dependency stays out of test paths that
        # don't exercise Moat data.
        from app.services.industry_dossier_service import (
            get_industry_dossier_service,
        )

        industry_tam_task = (
            get_industry_dossier_service().get_or_compute_dossier_with_status(
                industry=industry, sector=sector,
            )
            if industry else asyncio.sleep(0, result=(None, False))
        )

        # The company verdict comes FIRST, so the gate decides before the benchmark read
        # (`income_q` settled in pass 1): `resolve_payment_network` — the curated list,
        # vetoed only by a trailing-four-quarter income that reads as a lender's. Kept on
        # `out` (`non_lender_member`): `_build_sections` makes every card of such a
        # company peer-free.
        network = False
        if sector:
            network = resolve_payment_network(
                ticker, industry, trailing_interest_row(getattr(out, "income_q", None)),
                source="report_peer_lines",
            )
            out.non_lender_member = network is True
            out.listed_non_lender = excluded_from_industry_median(ticker, industry)

        # Sector-median history for the "*" drill-down line (pre-computed in
        # the sector_benchmarks table; one cached Supabase read per granularity).
        # A listed non-lender member of a mixed industry compares NO metric with the
        # industry median (`comparable_peer_metrics` → []), so every line would be
        # withheld below: no read at all, and so no failed read can mark this build
        # degraded and keep a peer-free report out of the shared caches (spec D1).
        if sector and not comparable_peer_metrics(
            _SECTOR_HISTORY_METRIC_NAMES, industry, network=network,
        ):
            logger.info(
                "[report-sector-history] ticker=%s industry=%r sector=%r "
                "step=sector_history: no peer read — a listed non-lender member compares "
                "no metric with the industry median (every line withheld; not degraded)",
                ticker, industry, sector,
            )
            sector_bench_task = asyncio.sleep(0, result=_peer_free_history())
        elif sector:
            sector_bench_task = self._fetch_sector_benchmark_history(industry, sector)
        else:
            sector_bench_task = asyncio.sleep(0, result={})

        independent = asyncio.ensure_future(asyncio.gather(
            sector_agg_task,
            industry_tam_task,
            sector_bench_task,
            insider_splits_task,
            insider_split_rows_task,
            self._fetch_running_split_rows(out),
            return_exceptions=True,
        ))

        async def _industry_peers(first: List[str]) -> List[str]:
            """FMP's `/stock-peers` plus same-industry universe constituents (the fallback)."""
            chosen = list(first)
            if industry:
                # Off the event loop: a cold universe read is a sync Supabase Storage download
                # (up to ~40 s with its retry) that would otherwise stall every request.
                augment = await asyncio.to_thread(
                    _industry_universe_peers,
                    industry,
                    {ticker.upper(), *(p.upper() for p in chosen)},
                )
                chosen = list(dict.fromkeys(chosen + augment))[:12]
                _note_universe_hole(out, ticker, industry)
            return chosen

        # The batch call answers with the survivors and names what it lost in `peer_failures`.
        peer_failures: List[BaseException] = []

        def _peer_reads(chosen: List[str]) -> Tuple[Any, Any]:
            return (
                self._fetch_peer_profiles(chosen, peer_failures)
                if chosen else asyncio.sleep(0, result=[]),
                self._fetch_peer_ratios(chosen) if chosen else asyncio.sleep(0, result={}),
            )

        try:
            out.competitor_map = await self._resolve_competitor_map(out)
            if out.competitor_map:
                peers: List[str] = [row["ticker"] for row in out.competitor_map]
            else:
                peers = await _industry_peers((out.peer_tickers or [])[:8])

            # Persist 1-based rank per peer ticker so downstream scoring
            # (in a different method on the same class) can blend the list
            # order into the threat score as directness. With a competitor map this IS a
            # directness ranking (most direct first); on the fallback it is FMP's list
            # order + universe augments, not one. Stored uppercased
            # to match the casing convention `_build_competitors` uses to look
            # up peer ratios + moats.
            out.peer_ranks = {
                p.upper(): i + 1 for i, p in enumerate(peers) if p
            }

            peer_profiles_task, peer_ratios_task = _peer_reads(peers)
            # The focal's own TTM key metrics: its ROIC is the same period as the peers'
            # (`_fetch_peer_ratios` reads /key-metrics-ttm), and its ROE and ROA the same period
            # as the Profitability card. One call, only when there are peers to score (with
            # none, ROE and ROA keep the annual figure) — and NEVER by adding the focal to
            # `peers`, which would shift `n_total_peers` (the directness denominator) and fetch
            # a profile the scorer then drops. Also for a filer whose statements are in another
            # currency than its price: this row holds the only market cap in the statements'
            # currency (2026-12-20).
            focal_km_ttm_task = (
                self.fmp.get_key_metrics_ttm(ticker)
                if peers or currencies_differ(
                    profile_data,
                    [*_dict_rows(out.balance)[:1], *_dict_rows(out.cash_flow)[:1]],
                ) else asyncio.sleep(0, result=None)
            )
            peer_profiles, peer_ratios, focal_km_ttm = await asyncio.gather(
                peer_profiles_task, peer_ratios_task, focal_km_ttm_task,
                return_exceptions=True,
            )

            if (
                out.competitor_map
                and not isinstance(peer_profiles, BaseException)
                and not isinstance(peer_ratios, BaseException)
                and not _direct_rows_usable(
                    ticker, profile_data, peer_profiles or [], peer_ratios or {},
                    out.competitor_map,
                    roic_scorable=_focal_roic_scorable(out, focal_km_ttm),
                )
            ):
                # Every mapped rival lost its profile, stopped trading or has no ratio to score
                # today: an empty Competitors section would be shared until the close. This
                # report takes the industry-peer list instead (and is labelled so).
                lost_to_outage = [e for e in peer_failures if _is_transient_fetch_failure(e)]
                logger.warning(
                    "[report-competitors] ticker=%s: none of the %d mapped competitors can be "
                    "shown today (no profile, not trading, another company, or no ratios; %d "
                    "profile reads failed transiently) — industry peers for this report",
                    ticker, len(out.competitor_map), len(lost_to_outage),
                )
                if lost_to_outage:
                    # An FMP burst cost the mapped rivals, not the map: the industry-peer list
                    # is shown to this reader only, never shared until the close, so the next
                    # report reads the map again.
                    logger.warning(
                        "[report-degraded-section] %s: mapped competitors lost to %s — "
                        "industry peers used for this report, kept out of every shared cache",
                        ticker, type(lost_to_outage[0]).__name__,
                    )
                    out.degraded_sections.append(_COMPETITOR_MAP_DEGRADED)
                out.competitor_map = []
                peers = await _industry_peers((out.peer_tickers or [])[:8])
                out.peer_ranks = {p.upper(): i + 1 for i, p in enumerate(peers) if p}
                peer_failures.clear()
                peer_profiles, peer_ratios = await asyncio.gather(
                    *_peer_reads(peers), return_exceptions=True,
                )

            (
                sector_agg, industry_tam, sector_bench, insider_splits, split_rows, running_splits,
            ) = await independent
        finally:
            if not independent.done():
                independent.cancel()
                # Nothing awaits it any more: retrieve its end so asyncio does not log
                # "exception was never retrieved" (an ERROR, so a Sentry event) for it.
                independent.add_done_callback(_retrieve_quietly)

        _settle_sector_history(out, sector_bench, ticker)
        # A listed non-lender member's peer lines are ALL withheld like its cards'
        # comparisons (`_withhold_payment_network_lines`; with the read skipped above
        # there is nothing left to withhold — kept as the backstop should any read land
        # for one). The fetch gated without a company verdict (it knows no ticker). A
        # curated per-company fact (WU) withholds its rows' lines too.
        if sector:
            _withhold_payment_network_lines(
                out.sector_benchmark_history, network=network, industry=industry,
                sector=sector, ticker=ticker,
            )
        _withhold_curated_company_lines(
            out.sector_benchmark_history,
            withheld=resolve_withheld_company_rows(ticker, source="report_peer_lines"),
            ticker=ticker,
        )

        if isinstance(peer_profiles, Exception):
            logger.warning(
                f"Collector pass 2: peer_profiles failed for {ticker}: "
                f"{type(peer_profiles).__name__}: {peer_profiles}"
            )
            peer_failures.append(peer_profiles)
            out.peer_profiles = []
        else:
            out.peer_profiles = peer_profiles or []
        if len(out.peer_profiles) < _COMPETITOR_MAX_N and any(
            _is_transient_fetch_failure(e) for e in peer_failures
        ):
            # Too few left to fill the competitor table, because of an outage: shared, every
            # buyer until the close would read "No competitor data available". A delisted
            # peer's 404 repeats on every rebuild and does not count.
            logger.warning(
                "[report-degraded-section] %s: %d of %d peer profiles failed (%s) and only %d "
                "came back — used for this report, kept out of every shared cache",
                ticker, len(peer_failures), len(peers), type(peer_failures[0]).__name__,
                len(out.peer_profiles),
            )
            out.degraded_sections.append("peer_profiles:transient")

        if isinstance(peer_ratios, Exception):
            logger.warning(
                f"Collector pass 2: peer_ratios failed for {ticker}: "
                f"{type(peer_ratios).__name__}: {peer_ratios}"
            )
            out.peer_ratios = {}
        else:
            out.peer_ratios = peer_ratios or {}

        if isinstance(focal_km_ttm, Exception):
            logger.warning(
                f"Collector pass 2: focal key-metrics-ttm failed for {ticker}: "
                f"{type(focal_km_ttm).__name__}: {focal_km_ttm} — focal ROE, ROA and ROIC "
                f"fall back to the annual figures, the peer table's ROIC to ratios-ttm"
            )
            focal_km_ttm = None
        out.focal_km_ttm = _first_dict_row(focal_km_ttm)
        await _count_every_share_class(out)
        if isinstance(insider_splits, Exception):
            logger.warning(
                f"Collector pass 2: insider split lookup failed for {ticker}: "
                f"{type(insider_splits).__name__}: {insider_splits} — rows with no price stay "
                f"unvalued"
            )
            insider_splits = None
        out.insider_split_days = insider_splits
        if isinstance(split_rows, BaseException):
            logger.warning(
                "Collector pass 2: insider split rows failed for %s: %s: %s — share counts stay "
                "as filed", ticker, type(split_rows).__name__, split_rows,
            )
            split_rows = None
        # None is not recorded on `degraded_sections`: it can be permanent (a share adjustment
        # nobody can name), and then no report on the ticker would ever be shared. The dollars,
        # the sentiment and the score do not use these counts.
        out.insider_split_rows = split_rows
        if isinstance(running_splits, BaseException):
            logger.warning(
                "Collector pass 2: the running quarter's splits failed for %s: %s: %s — the "
                "Holders answer's are used", ticker, type(running_splits).__name__, running_splits,
            )
            running_splits = None
        out.running_split_rows = running_splits or []
        if _share_count_not_confirmed(out):
            logger.warning(
                "[report-degraded-section] %s: the company's share count is not the one the "
                "percentages stand on (splits known: %s) — used for this report, kept out of every "
                "shared cache", ticker, split_steps(_known_splits(out)),
            )
            out.degraded_sections.append("share_splits:unconfirmed")
        await self._restate_short_interest(out)
        # The float it is divided by: one reading for the report, Home and the stock page.
        out.shares_float = newest_float_row(out.ticker, out.shares_float)
        await self._short_interest_on_one_basis(out, looked=running_splits is not None)
        if peers:
            out.focal_roic_ttm = _resolve_focal_roic_ttm(
                focal_km_ttm, out.ratios_ttm,
            )

        if isinstance(sector_agg, Exception):
            logger.warning(
                f"Collector pass 2: sector_aggregates failed for {ticker}: "
                f"{type(sector_agg).__name__}: {sector_agg}"
            )
            out.sector_aggregates = None
        else:
            out.sector_aggregates = sector_agg

        _settle_industry_tam(out, industry_tam, ticker, industry)

        # ── Phase 3C: fetch USPTO patents + FDA approvals for the
        # Intangible Assets pillar. Cached 180-day in ip_intel_cache so
        # the second user benefits. The deterministic moat scorer reads it
        # inside assemble_report.
        try:
            from app.services.ip_intel_service import get_ip_intel_service
            out.ip_intel = await get_ip_intel_service().get_ip_intel(
                out.ticker, out.profile or {},
            )
        except Exception as exc:
            logger.warning(
                "Collector pass 2: ip_intel fetch failed for %s: %s",
                out.ticker, exc,
            )
            out.ip_intel = None

    async def _fetch_sector_benchmark_history(
        self, industry: str, sector: str,
    ) -> Dict[str, Dict[str, Dict[str, float]]]:
        """Pre-computed peer-median history (annual + quarterly) for the "*" card
        metrics — overlaid as the drill-down's industry/sector-average line.

        The lookup is synchronous (Supabase sync SDK) + 1h-cached, so it's run
        via `to_thread`. Degrades to {} on any failure — the chart simply omits
        the sector line — and a FAILED read (not an empty one) returns the result as
        a `BenchmarkLookupFailed`, which `_settle_sector_history` records so the
        collection is not shared-cached. Quarterly is best-effort (the table may only
        carry annual rows for some sectors/metrics).

        Each metric's line is ONE peer group across every period
        (`get_benchmark_series`, via `_read_peer_line`): the industry when it is mature
        at the newest period, else the sector. Until 2026-10-07 each period took its own
        merged cell, so a line switched population wherever an industry's n crossed 20.

        The sector name is NORMALIZED (`_normalize_sector`) exactly as the
        snapshot services do before they look up the card's "*" comparison —
        the table is keyed by canonical names (e.g. FMP "Information
        Technology" → "Technology"), so skipping this would silently return an
        empty sector line even where the card's asterisk renders.

        The lines are gated here WITHOUT a company verdict (`_withheld_peer_line_reason`'s
        fail-closed default: not a non-lender member). A listed non-lender member
        (`NON_LENDER_MEMBERS`) is never read at all: `_fetch_dependent` asks
        `comparable_peer_metrics` first, which leaves it nothing to compare; should a read
        land for one, pass 2's `_withhold_payment_network_lines` withholds every line of it
        (this method knows no ticker).

        No TTM point (owner decision 2026-11-13, "Replace it", superseding 2026-06-24's "keep
        fiscal history line + TTM current point"): every line ends at its last served
        complete period. The TTM median used to be drawn as the current calendar year's
        annual point; a stored current-year row is never served before year end + 75 days,
        so the only company that ever had a point there was an off-calendar filer whose
        fiscal year had already CLOSED (ORCL May, MSFT June, AAPL September, NVDA January),
        and the legend compared that closed year's ratio with today's median (ORCL: "1.42×
        vs industry" in red, against 0.62× TTM to TTM, the card's own verdict). The current
        comparison is now the drill-down legend's second line, carried on each card row as
        `current_value` / `current_peer_median` (`_snapshot_to_card`)."""
        from app.services.sector_benchmark_lookup import get_sector_benchmark_lookup
        from app.services.sector_benchmark_service import _normalize_sector

        sector = _normalize_sector(sector) if sector else ""
        if not sector:
            return {"annual": {}, "quarterly": {}}

        lookup = get_sector_benchmark_lookup()
        metrics = list(_SECTOR_HISTORY_METRIC_NAMES)
        # Annual and calendar-quarter LINES (`_read_peer_line`: one peer group per metric;
        # an incomplete period is never served). Each read reports whether it FAILED, which
        # the flat `get_benchmark_values` view cannot: it rebuilt a plain dict and dropped
        # the `BenchmarkLookupFailed` flag, so a Supabase error read like "no rows" and the
        # report froze a missing sector line into every shared cache (round 3, P6/P23).
        period_types = ("annual", CALENDAR_QUARTER_PERIOD_TYPE)
        reads = await asyncio.gather(
            asyncio.to_thread(_read_peer_line, lookup, industry, sector, metrics, "annual"),
            # Calendar-quarter rows (migration 184), joined by `_history_period_id`.
            asyncio.to_thread(
                _read_peer_line, lookup, industry, sector, metrics,
                CALENDAR_QUARTER_PERIOD_TYPE,
            ),
            return_exceptions=True,
        )
        failed_reads: List[str] = []
        loaded: Dict[str, Tuple[Any, ...]] = {}
        for period_type, read in zip(period_types, reads):
            if isinstance(read, BaseException):
                logger.warning(
                    "[report-sector-history] industry=%r sector=%r step=%s: read raised "
                    "%s: %s", industry, sector, period_type, type(read).__name__, read,
                )
                failed_reads.append(period_type)
                continue
            *payload, failed = read
            loaded[period_type] = tuple(payload)
            if failed:
                failed_reads.append(period_type)
        annual, annual_levels = loaded.get("annual", ({}, {}))
        quarterly, quarterly_levels = loaded.get(CALENDAR_QUARTER_PERIOD_TYPE, ({}, {}))

        # Liquidity / coverage lines the Health card never compares against
        # (`_withheld_peer_line_reason`): a Financial Services SECTOR median of current
        # ratio, quick ratio or interest coverage (SPGI, ICE, CME: thin industries fall to
        # the sector line), a metric meaningless for the company's own industry, or ANY
        # line of these metrics in a mixed industry (V's industry line pools lenders). The
        # line AND its level go. (Every line of a listed non-lender member goes in pass 2 —
        # it is not read at all:
        # `_fetch_dependent`; `_withhold_payment_network_lines` is the backstop.)
        withheld: List[str] = []
        for tag, line, line_levels in (
            ("annual", annual, annual_levels), ("quarterly", quarterly, quarterly_levels),
        ):
            for metric in list(dict.fromkeys([*line, *line_levels])):
                reason = _withheld_peer_line_reason(
                    metric, line_levels.get(metric), industry, sector)
                if reason is None:
                    continue
                drawn = line.pop(metric, None)
                line_levels.pop(metric, None)
                if isinstance(drawn, dict) and any(
                    _finite_or_none(v) is not None for v in drawn.values()
                ):
                    withheld.append(f"{tag}:{metric}[{reason}]")

        if withheld:
            logger.info(
                "[report-sector-history] industry=%r sector=%r step=peer_line_gate: "
                "withheld %s — the Health card makes no such liquidity/coverage "
                "comparison", industry, sector, ", ".join(withheld),
            )

        # `levels`: each metric line's peer group, for the drill-down legend (a line is one
        # population, which can differ from the card-wide peer word).
        history = {
            "annual": annual, "quarterly": quarterly,
            "levels": {"annual": dict(annual_levels or {}), "quarterly": dict(quarterly_levels or {})},
        }
        if failed_reads:
            logger.warning(
                "[report-sector-history] industry=%r sector=%r: benchmark read(s) FAILED "
                "(%s) — kept what loaded; flagged so the caller keeps this collection "
                "out of the shared caches", industry, sector, "+".join(failed_reads),
            )
            # The flag the caller reads (`lookup_failed`); still a plain mapping otherwise.
            return BenchmarkLookupFailed(history)
        return history

    async def _resolve_competitor_map(self, out: CollectedTickerData) -> List[Dict[str, Any]]:
        """The company's checked competitors, most direct first ([] = use the industry-peer
        fallback). Never raises. Only a map that could not be built NOW and left this report on
        the fallback (an outage, or not ready within `COMPETITOR_MAP_TIMEOUT_SECONDS`) marks the
        collection degraded, so neither it nor the report is shared and the next one gets the
        real list. Rows built while a source was down (SEC unreachable: from knowledge only) are
        a real list and do NOT degrade it — degrading costs every later reader a whole report
        pipeline; the service rebuilds such a map after 30 minutes. A company with no checked
        rival ("empty") and the switch being off are answers, not holes."""
        from app.services.competitor_map_service import (
            STATUS_OK,
            get_competitor_map_service,
        )

        ticker = out.ticker
        try:
            result = await get_competitor_map_service().get_map(
                ticker, out.profile or {},
                timeout=float(settings.COMPETITOR_MAP_TIMEOUT_SECONDS),
            )
        except Exception as exc:  # noqa: BLE001 — `get_map` never raises; a bug must not either
            logger.exception(
                "[report-competitors] ticker=%s step=competitor_map: %s: %s — industry peers",
                ticker, type(exc).__name__, exc,
            )
            out.degraded_sections.append(_COMPETITOR_MAP_DEGRADED)
            return []
        if result.transient and result.status == STATUS_OK:
            logger.warning(
                "[report-competitors] ticker=%s step=competitor_map: built while a source was "
                "down (%s) — using its %d rows; rebuilt later", ticker, result.reason,
                len(result.rows),
            )
        elif result.transient:
            logger.warning(
                "[report-degraded-section] ticker=%s step=competitor_map: %s (%s) — using "
                "industry peers; the collection and report will not be shared-cached",
                ticker, result.status, result.reason,
            )
            out.degraded_sections.append(_COMPETITOR_MAP_DEGRADED)
        if result.status != STATUS_OK:
            if not result.transient:
                logger.info(
                    "[report-competitors] ticker=%s step=competitor_map: %s (%s) — industry "
                    "peers", ticker, result.status, result.reason,
                )
            return []
        return result.row_dicts()

    async def _fetch_peer_profiles(
        self, peers: List[str], failures: List[BaseException],
    ) -> List[Dict[str, Any]]:
        """The peers' profiles; what could not be read is appended to ``failures``. A coroutine
        so that anything it raises lands in the caller's gather, not in the collection."""
        return await self.fmp.get_company_profiles_batch(peers, failed=failures)

    async def _fetch_insider_split_rows(
        self, out: CollectedTickerData,
    ) -> Optional[List[Dict[str, Any]]]:
        """`insider_split_rows` on the report's own rows and closes, within
        `_SPLIT_LOOKUP_TIMEOUT_SECONDS`. No upstream call for an ordinary ticker.

        On PREPARED rows: the raw feed holds the company's own filings at OTHER issuers, whose
        prices would trip the gate."""
        profile = out.profile or {}
        rows = prepare_insider_rows(out.insider_trades, profile.get("cik"))[0]
        closes = [
            (r.get("date"), r.get("close")) for r in _hist_list(out.historical)
            if isinstance(r, dict)
        ]
        return await asyncio.wait_for(
            insider_split_rows(
                corporate_actions_source(self), out.ticker, rows, closes,
                is_adr=profile.get("isAdr") is True,
            ),
            timeout=_SPLIT_LOOKUP_TIMEOUT_SECONDS,
        )

    async def _fetch_running_split_rows(
        self, out: CollectedTickerData, **options: bool,
    ) -> Optional[List[Dict[str, Any]]]:
        """The splits since the last finished quarter, None when the look failed. The Holders tab's
        look, one request per stock and trading day for both: the Holders answer this collection
        holds can be of the evening before a split, and whoever had just an award before it gives
        no split away."""
        if (out.profile or {}).get("isAdr") is True:
            return []   # an ADS split says nothing about the ordinary shares a Form 4 counts
        history = with_live_bar(
            _closes_in_todays_shares(out), (out.quote or {}).get("price"), session_trading_date())
        return await corporate_actions_source(self).get_running_split_rows(out.ticker, history, **options)

    async def _short_interest_on_one_basis(self, out: CollectedTickerData, *, looked: bool) -> None:
        """The two sides of "short % of float" after a split since the newest settlement
        (`on_one_share_basis`). Here, not where the figure is built: a stored collection has lost the
        Holders answer. While nobody can say which shares the float counts, the percentage is left
        out. ``looked``: the running quarter's look was answered. Never raises."""
        try:
            if looked and (out.profile or {}).get("isAdr") is not True:
                # It saw nothing of today without a live price, or beside one of other shares. A step
                # no split can be named for is answered from that same look.
                rows = [r for r in _hist_list(out.historical) if isinstance(r, dict)]
                looked = bool((out.quote or {}).get("price")) and history_in_todays_shares(
                    rows, out.quote, session_trading_date())[1] and (
                        await self._fetch_running_split_rows(out, all_named=True)) is not None
            splits = _known_splits(out)
            out.short_interest, row = on_one_share_basis(
                out.short_interest, out.shares_float, splits, looked=looked,
                filed=(_holders_detail(out, "filed_count"), _holders_detail(out, "percent_base_day")))
        except Exception as exc:  # noqa: BLE001 — one signal, never the whole collection
            logger.warning("Collector pass 2: short interest beside a split failed for %s: %s: %s",
                           out.ticker, type(exc).__name__, exc)
            splits, row = None, None
        if row is None:
            logger.warning("[report-short-interest] %s: the float may count the shares from before a "
                           "split (splits known: %s, looked: %s) — no percent of the float", out.ticker,
                           split_steps(splits), looked)
            row = {**(out.shares_float or {}), "floatShares": None}
        out.shares_float = row

    async def _restate_short_interest(self, out: CollectedTickerData) -> None:
        """Short interest in today's shares (2026-12-20): SNDK's split read as "+869% vs 3mo" and
        the paid insight called it a surge in bearish bets. Never raises; when the check runs out
        of time the 3-month change and the series are withheld together, as the helper does when
        it cannot check.

        That hole is NOT recorded on `degraded_sections`, for the reason given where the insider
        split rows are stored: "could not check" can be permanent (too few bars, a symbol with no
        adjusted series), and then no report on a ticker whose short interest once jumped would
        ever be shared. The percent of float and the days to cover are still shown."""
        raw = out.short_interest
        if not isinstance(raw, dict) or not raw:
            return
        try:
            out.short_interest = await asyncio.wait_for(
                restate_short_interest_for_splits(
                    out.ticker, raw, owner=self,
                    known_split=bool(out.insider_split_rows or out.insider_split_days),
                ),
                timeout=_SPLIT_LOOKUP_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 — one signal, never the whole collection
            logger.warning(
                "Collector pass 2: short-interest restatement failed for %s: %s: %s — the "
                "3-month change and the series are withheld",
                out.ticker, type(exc).__name__, exc,
            )
            withheld = {k: v for k, v in raw.items() if k != "shares_short_prior_month"}
            out.short_interest = {**withheld, "short_change_3m": None, "history": []}

    async def _fetch_peer_ratios(
        self, peers: List[str],
    ) -> Dict[str, Dict[str, Any]]:
        """Fetch the four peer signals (op margin, ROE, revenue growth, ROIC)
        keyed by ticker.

        FMP split these across three endpoints in late 2025 and then
        reorganized again — ROIC moved off /ratios-ttm onto
        /key-metrics-ttm. Current field locations:
          * /ratios-ttm           → operatingProfitMarginTTM
          * /key-metrics-ttm      → returnOnEquityTTM,
                                    returnOnInvestedCapitalTTM,
                                    returnOnCapitalEmployedTTM
          * /financial-growth     → revenueGrowth

        We re-emit them under the legacy unsuffixed names so
        `_build_competitors` keeps working with no signature change.
        Returns {} for any peer whose three calls all failed.
        """
        sem = asyncio.Semaphore(8)

        async def _one(sym: str) -> Tuple[str, Dict[str, Any]]:
            async with sem:
                ratios_task = self.fmp.get_ratios_ttm(sym)
                km_task = self.fmp.get_key_metrics_ttm(sym)
                growth_task = self.fmp._make_request(
                    "financial-growth",
                    params={"symbol": sym.upper(), "period": "annual", "limit": 1},
                )
                ratios, km, growth = await asyncio.gather(
                    ratios_task, km_task, growth_task,
                    return_exceptions=True,
                )
                merged: Dict[str, Any] = {}
                if isinstance(ratios, list) and ratios:
                    op = ratios[0].get("operatingProfitMarginTTM")
                    if op is not None:
                        merged["operatingProfitMargin"] = op
                    # Revenue-share concentration (2026-10-22): revenue = cap ÷ P/S, from
                    # this same answer — no extra call.
                    ps = ratios[0].get("priceToSalesRatioTTM")
                    if ps is not None:
                        merged["priceToSalesRatio"] = ps
                    # ROIC may live on /ratios-ttm in older FMP shape;
                    # the canonical 2026 location is /key-metrics-ttm
                    # (extracted below) so this is a fallback only.
                    roic = ratios[0].get("returnOnCapitalEmployedTTM")
                    if roic is None:
                        roic = ratios[0].get("returnOnCapitalEmployed")
                    if roic is not None:
                        merged["returnOnCapitalEmployed"] = roic
                if isinstance(km, list) and km:
                    roe = km[0].get("returnOnEquityTTM")
                    if roe is not None:
                        merged["returnOnEquity"] = roe
                    # ROIC primary source — FMP /key-metrics-ttm is the
                    # endpoint that reliably carries it across all
                    # tickers. Prefer `returnOnInvestedCapitalTTM` (the
                    # textbook ROIC). Fall back to
                    # `returnOnCapitalEmployedTTM` (ROCE — slightly
                    # broader denominator) if ROIC is missing. Only
                    # overwrite a prior value when this one resolves so
                    # we never erase the /ratios-ttm fallback.
                    km_roic = km[0].get("returnOnInvestedCapitalTTM")
                    if km_roic is None:
                        km_roic = km[0].get("returnOnCapitalEmployedTTM")
                    if km_roic is not None:
                        merged["returnOnCapitalEmployed"] = km_roic
                if isinstance(growth, list) and growth:
                    rg = growth[0].get("revenueGrowth")
                    if rg is not None:
                        merged["revenueGrowth"] = rg
                if not merged:
                    for label, result in (
                        ("ratios-ttm", ratios),
                        ("key-metrics-ttm", km),
                        ("financial-growth", growth),
                    ):
                        if isinstance(result, Exception):
                            logger.debug(
                                f"peer {label} failed for {sym}: "
                                f"{type(result).__name__}: {result}"
                            )
                return sym.upper(), merged

        results = await asyncio.gather(*[_one(s) for s in peers])
        return {sym: row for sym, row in results}

    # ── Phase 2: derived metrics with edge-case correctness ───────────

    def _compute_metrics(self, out: CollectedTickerData) -> None:
        """Compute Altman Z, growth rates, ratios, fair value, etc.

        All helpers return None when input is missing/zero rather than
        substituting a sentinel that masquerades as real data.
        Downstream callers convert None → 0.0 for the JSON response and
        attach a "Data unavailable" label for the user.
        """
        c: Dict[str, Any] = {}
        profile, quote = out.profile, out.quote
        income, balance, cash_flow = out.income, out.balance, out.cash_flow
        ratios, estimates = out.ratios, out.estimates
        # ANNUAL (history) and TTM (current) are both needed — see `_cur` below.
        ratios_ttm = getattr(out, "ratios_ttm", []) or []
        key_metrics = out.key_metrics

        # ── Current price ─────────────────────────────────────────────
        # Last COMPLETED market close (EOD-only /historical, newest-first → first
        # valid bar). Stable for the whole trading day and identical for every
        # viewer that session; NOT the live intraday tick. Fallback chain:
        # last close → previousClose (the live price once the session has settled) → 0.
        close_date, last_close = _latest_completed_close(out.historical)
        current_price = (
            last_close
            if last_close is not None
            else _price_without_a_settled_bar(quote)
        )
        c["current_price"] = current_price
        c["price_close_date"] = close_date.isoformat() if close_date else None

        # ── Altman Z-Score (manufacturing formula) ────────────────────
        # ONE Z per report: the Financial Health card's own (the Health Check's latest-quarter
        # balance sheet + trailing-four-quarter income + market cap). This used to be the
        # ANNUAL statements with today's market cap — ORCL 1.56 beside the card's 1.48
        # (2026-11-14) — and it reached the model's EVIDENCE ("Altman Z-Score: 1.56"), which
        # the thesis and critical-factor syntheses may quote verbatim. The annual computation
        # stands in only when the card carries no Z (no snapshot, or the row was omitted).
        card_z = _card_altman_z(out.snap_health)
        c["altman_z"] = card_z if card_z is not None else _altman_z(
            balance, income, profile,
            key_metrics_ttm=getattr(out, "focal_km_ttm", None) or {},
        )

        # ── Revenue growth YoY ────────────────────────────────────────
        # The Growth card's figure for the newest year (2026-12-21, RPT-FIN-2): its base is the
        # year that ENDED 350-385 days earlier, never the next row by position — a fiscal-year-end
        # stub or a missing year gave the model and the persona scores a growth the card shows as
        # "—". None whenever the card has none (or the newest year reports no revenue).
        c["total_revenue"] = _safe_float(income[0], "revenue") if income else 0.0
        c["revenue_growth_yoy"] = _newest_annual_revenue_yoy(income, out.ticker)

        # ── Free cash flow ────────────────────────────────────────────
        if cash_flow:
            fcf = _safe_float(cash_flow[0], "freeCashFlow")
            c["fcf"] = fcf
            c["fcf_negative"] = fcf < 0
        else:
            c["fcf"] = None
            c["fcf_negative"] = False

        # ── Key ratios ────────────────────────────────────────────────
        # FMP /stable/ratios renamed several fields in late 2025 (PE, EV/EBITDA,
        # debt/equity, interest coverage) and moved ROE/ROA to /key-metrics.
        # We try the new name first, then the legacy name as fallback so this
        # keeps working if the upstream reverts.
        if ratios or ratios_ttm:
            r0 = ratios[0] if ratios else {}
            t0 = ratios_ttm[0] if ratios_ttm else {}
            km0 = key_metrics[0] if key_metrics else {}

            def _cur(*names):
                """The CURRENT value: TTM first, then the annual fiscal-year figure.

                These are the headline numbers — they reach `build_financial_context`
                (the Gemini prompt) and `_scoring_inputs._style_signals`. The annual
                `ratios` list is priced at the FISCAL YEAR CLOSE, so on the annual path
                MSFT read a P/E of 20.72 (its 2026-06-30 close of 373.02 over FY EPS
                17.95) while the screen showed 27.58 — the app stating two different
                things about one company.

                `/ratios-ttm` suffixes every field with `TTM`; try both spellings of each
                name so an upstream rename does not silently drop back to annual.
                """
                for n in names:
                    v = t0.get(f"{n}TTM")
                    if v is None:
                        v = t0.get(n)
                    if v is not None:
                        return v
                for n in names:
                    v = r0.get(n)
                    if v is not None:
                        return v
                return None

            def _cur_margin(name):
                """`_cur` for a margin, read only where its own row shows revenue.

                FMP answers a company with NO revenue with 0 for every margin (VKTX,
                2026-10-11), which reached the model as "Net Margin: 0.0%" — a heavy
                loss-maker reading as break-even, beside the card's "—" — and fed the
                persona style-fit a fabricated flat margin trend. Same rule as the card
                (`profitability_snapshot_service._ttm_margin`) and the peer medians
                (`app.utils.margins.revenue_backed_margin`). The TTM row decides when it
                carries the margin (no TTM revenue → None, never last fiscal year's
                figure); the annual row only when the TTM row lacks it.
                """
                v = t0.get(f"{name}TTM")
                if v is None:
                    v = t0.get(name)
                if v is not None:
                    rps = t0.get("revenuePerShareTTM")
                    if rps is None:
                        rps = t0.get("revenuePerShare")
                    return revenue_backed_margin(_num_or_none(v), _num_or_none(rps))
                return revenue_backed_margin(
                    _num_or_none(r0.get(name)), _num_or_none(r0.get("revenuePerShare")),
                )

            c["gross_margin"] = _pct_or_none(_cur_margin("grossProfitMargin"))
            suspect_quarter = suspect_newest_gross_margin_date(getattr(out, "income_q", None))
            if suspect_quarter is not None and c["gross_margin"] is not None:
                # FMP's first version of a just-reported quarter can carry almost no cost of
                # revenue (ORCL 99.2%), and the trailing figure holds it. Withheld here as on
                # the card, or the model calls it pricing power (2026-12-20).
                logger.warning(
                    "[report-gross-margin-suspect] %s: the quarter ended %s has an implausible "
                    "gross margin — the trailing gross margin %s is withheld",
                    getattr(out, "ticker", "?"), suspect_quarter, c["gross_margin"],
                )
                c["gross_margin"] = None
            c["net_margin"] = _pct_or_none(_cur_margin("netProfitMargin"))
            c["operating_margin"] = _pct_or_none(_cur_margin("operatingProfitMargin"))
            # TTM first, the period the Profitability card scores. /ratios-ttm has no ROE
            # field, so `_cur` alone fell through to the fiscal year and the Buffett style
            # score read 9.3% beside a card reading 11.86%. `is None`, never `or`: a real 0.0
            # or a loss is a reading.
            km_ttm = getattr(out, "focal_km_ttm", None) or {}

            def _ttm_return(name: str) -> Any:
                ttm = _finite_or_none(km_ttm.get(f"{name}TTM"))
                return ttm if ttm is not None else (_cur(name) or km0.get(name))

            c["roe"] = _pct_or_none(_ttm_return("returnOnEquity"))
            c["roa"] = _pct_or_none(_ttm_return("returnOnAssets"))
            c["pe_ratio"] = _num_or_none(
                _cur("priceToEarningsRatio", "priceEarningsRatio")
            )
            c["pb_ratio"] = _num_or_none(_cur("priceToBookRatio"))
            c["ps_ratio"] = _num_or_none(_cur("priceToSalesRatio"))
            c["pfcf_ratio"] = _num_or_none(
                _cur("priceToFreeCashFlowRatio", "priceToFreeCashFlowsRatio")
            )
            # `enterpriseValueMultiple` is the name `/stable` populates —
            # `enterpriseValueOverEBITDA` is None for every ticker tested. Same finding
            # that fixed the detail screen's Price card.
            c["ev_ebitda"] = _num_or_none(
                _cur("enterpriseValueMultiple", "enterpriseValueOverEBITDA")
            )
            c["debt_equity"] = _num_or_none(
                _cur("debtToEquityRatio", "debtEquityRatio")
            )
            c["current_ratio"] = _num_or_none(_cur("currentRatio"))
            c["interest_coverage"] = _interest_coverage_reading(
                _cur("interestCoverageRatio", "interestCoverage"),
                income[0] if income else None,
            )
            # Net income over a NEGATIVE equity flips ROE's sign (a loss-maker reads +303%):
            # the card prints "N/M", and neither the model nor the style score may read it.
            from app.services.profitability_snapshot_service import _equity_state

            equity_state = _equity_state(c["debt_equity"], _latest_equity(out))
            if equity_state is not None:
                c["roe"] = None
                c["equity_negative"] = equity_state == "negative"
        else:
            for k in (
                "gross_margin", "net_margin", "operating_margin", "roe", "roa",
                "pe_ratio", "pb_ratio", "ps_ratio", "pfcf_ratio", "ev_ebitda",
                "debt_equity", "current_ratio", "interest_coverage",
            ):
                c[k] = None
        # FMP's raw current ratio / interest coverage feed the model's context only
        # (`build_financial_context`). Where the cards omit the row — a bank's, insurer's or
        # lender's meaningless ratio, WU's curated withheld rows — the value is dropped here
        # too, so no reader of `computed` can hand the model a number the report hides.
        _drop_gated_context_values(out, c)

        # Earnings Yield = 1/PE * 100. None for negative or zero PE — a
        # negative E/Y from negative earnings is meaningless and would
        # mislead the user; surface as "N/A" downstream.
        c["earnings_yield"] = compute_earnings_yield(c)

        # ── Fair value from FMP DCF + upside ──────────────────────────
        # `/stable/discounted-cash-flow` first; the legacy v3 `profile.dcf` only as a
        # back-compat read of old cached rows. A stable profile never carries `dcf`, so
        # before the dedicated fetch existed this was None for EVERY ticker and the
        # valuation vital fabricated fair_value = current_price (2026-09-12).
        if settings.DCF_ENABLED:
            # The Caydex estimate — one value for every reader (hard rule 1). A refusal or a
            # failed fetch leaves fair value UNMEASURED, never the current price.
            est = out.caydex_dcf
            dcf = (_num_or_none(getattr(est, "fair_value", None))
                   if getattr(est, "status", None) == "ok" else None)
        else:
            dcf_row = out.dcf if isinstance(out.dcf, dict) else {}
            dcf = _num_or_none(dcf_row.get("dcf"))
            if dcf is None:
                dcf = _num_or_none(profile.get("dcf"))
        c["fair_value"] = dcf if dcf and dcf > 0 else None
        c["upside_pct"] = _safe_pct_change(c["fair_value"], current_price) \
            if c["fair_value"] is not None else None

        # ── Analyst forecast CAGRs ────────────────────────────────────
        # Sort by ISO date string ascending so start=oldest, end=newest
        # regardless of FMP's response order (newest-first vs oldest-first
        # has flipped historically across endpoint versions).
        if estimates and len(estimates) >= 2:
            # The SCORED forecast CAGRs (forecast vital, persona inputs): up to 4 estimate
            # years from the one in progress. No longer what any reader is shown — the
            # legacy 4-bar chart is gone; the insight, PDF and chat print the timeline's own
            # rate (`_timeline_growth`). Left as is so scores do not move (owner, 2026-11-14:
            # "Keep scores unchanged"). The off-screen anchor returned by the helper is
            # consumed only by _build_revenue_forecast_partial for the leftmost bar's YoY
            # chip — it must NOT stretch the CAGR span.
            visible_est, _ = _select_visible_forecast_window(
                estimates, income=income,
            )
            n = len(visible_est)
            if n >= 2:
                est0_rev = _est_revenue(visible_est[0])
                estn_rev = _est_revenue(visible_est[-1])
                c["revenue_cagr"] = _safe_cagr(est0_rev, estn_rev, n)
                est0_eps = _est_eps(visible_est[0])
                estn_eps = _est_eps(visible_est[-1])
                c["eps_cagr"] = _safe_cagr(est0_eps, estn_eps, n)
            else:
                c["revenue_cagr"] = None
                c["eps_cagr"] = None
        else:
            c["revenue_cagr"] = None
            c["eps_cagr"] = None

        # ── Historical price chart data ───────────────────────────────
        # Pull 200 closes to support the 180-day baseline σ used by the
        # price-action volatility classifier. The sparkline still renders
        # only the chosen evaluation window (7/15/30/45 days) — the rest
        # is baseline data the user never sees but the math needs.
        #
        # We also carry the trading-day date for each close so the window
        # selector can map "Last 30 Days" to a true 30-calendar-day window
        # (close on/before today−30 days) instead of indexing 30 entries
        # back in the array, which would land ~42 calendar days back.
        hist_list = _hist_list(out.historical)
        recent_pairs: List[Tuple[date, float]] = []
        for p in hist_list[:200]:
            close = p.get("close")
            if close is None:
                continue
            date_str = p.get("date") or ""
            try:
                d = date.fromisoformat(date_str[:10])
            except ValueError:
                continue
            try:
                px = float(close)
            except (TypeError, ValueError):
                continue
            # Drop NaN/Inf closes: `float("nan")` parses fine but corrupts the
            # volatility move/z math downstream (see price_volatility guards).
            if not math.isfinite(px):
                continue
            # End the series at the SETTLED close `current_price` reports. FMP's EOD feed
            # carries the in-progress session's partial bar, so a mid-session collection
            # used to score the move on a bar that was still moving while the card showed
            # yesterday's close — and "results after the chart's last close" had no fixed
            # meaning.
            if close_date is not None and d > close_date:
                continue
            recent_pairs.append((d, px))
        recent_pairs.reverse()  # FMP returns newest-first; we want chronological.
        c["recent_prices"] = [px for _, px in recent_pairs]
        c["recent_price_dates"] = [d for d, _ in recent_pairs]

        # ── Monthly closes for the Wall Street chart ──────────────────
        c["monthly_prices"] = _monthly_closes(hist_list, count=12)

        # ── Extra raw signals for the persona style-fit score ─────────
        # net income + market cap (→ FCF conversion & FCF yield), prior-year
        # gross margin (→ margin trend), and ROIC (best-effort; None when FMP
        # doesn't surface it for the focal company). Consumed only by
        # style_fit_adjustment via _scoring_inputs._style_signals.
        c["net_income"] = _num_or_none(income[0].get("netIncome")) if income else None
        # In the STATEMENTS' currency: it is only ever divided into the free cash flow above
        # (TSM's TWD cash flow over a dollar cap scored a ~30x yield). None when the two differ
        # and there is no safe rate: the yield then drops out of the style score (2026-12-20).
        c["mkt_cap"] = statement_currency_market_cap(
            profile, _dict_rows(cash_flow)[:1], getattr(out, "focal_km_ttm", None) or {},
            ticker=getattr(out, "ticker", None),
        )
        # A prior year with no revenue has no margin (FMP's 0, `revenue_backed_margin`):
        # against it a real margin read as a fabricated "expanding" trend.
        c["gross_margin_prev"] = (
            _pct_or_none(revenue_backed_margin(
                _num_or_none(ratios[1].get("grossProfitMargin")),
                _num_or_none(ratios[1].get("revenuePerShare")),
            ))
            if ratios and len(ratios) >= 2 else None
        )
        _km0 = key_metrics[0] if key_metrics else {}
        _r0 = ratios[0] if ratios else {}
        # `focal_km_ttm`, never `focal_roic_ttm`: that one falls back to ROCE for the peer table.
        _roic_ttm = _finite_or_none(
            (getattr(out, "focal_km_ttm", None) or {}).get("returnOnInvestedCapitalTTM")
        )
        c["roic"] = _pct_or_none(
            _roic_ttm if _roic_ttm is not None else (
                _km0.get("returnOnInvestedCapital")
                or _r0.get("returnOnInvestedCapital")
                or _km0.get("roic")
            )
        )

        out.computed = c

    # ── Phase 3: deterministic section assembly ───────────────────────

    def _build_sections(self, out: CollectedTickerData) -> None:
        """Build every TickerReportResponse section that does not require AI.

        AI-derived structural fields (moat dimensions, market dynamics,
        macro risk factors, fundamental_metrics ratings, core_thesis,
        executive_summary, critical_factors, quality_score) are NOT
        produced here — those merge in via `assemble_report`.
        """
        c = out.computed
        profile, quote = out.profile, out.quote
        current_price = c.get("current_price") or 0.0
        fair_value = c.get("fair_value")
        upside = c.get("upside_pct")

        now = datetime.now(timezone.utc)

        # ── Meta block ────────────────────────────────────────────────
        out.meta = {
            "symbol": out.ticker,
            "company_name": profile.get("companyName") or out.ticker,
            # Mirror endpoints/stocks.py: FMP's `/stable/profile` often returns
            # only the generic `exchange` (e.g. "NYSE") and leaves
            # `exchangeShortName` empty — fall back so the header isn't blank.
            "exchange": (
                profile.get("exchangeShortName")
                or profile.get("exchange")
                or ""
            ),
            "logo_url": profile.get("image"),
            "live_date": _format_close_date(c.get("price_close_date"), now),
            "agent": _AGENT_MAP.get(out.persona_key, "buffett"),
        }

        # ── Valuation vital ───────────────────────────────────────────
        # A DCF rests on free cash flow, so it never stands in for a financial company's
        # unrated Price card.
        out.valuation_vital = _build_valuation_vital(
            current_price,
            None if _score_excluded(out) else fair_value,
            None if _score_excluded(out) else upside,
            out.snap_valuation,
        )

        # ── Financial health vital ────────────────────────────────────
        out.financial_health_vital = _build_health_vital(
            c.get("altman_z"), c.get("debt_equity"), c.get("fcf_negative"),
            card_weighted=(out.snap_health.weighted_score if out.snap_health else None),
            industry=(profile or {}).get("industry"),
        )

        # ── Profitability vital (Profitability card → persona factor) ──
        out.profitability_vital = _build_profitability_vital(
            out.snap_profitability.weighted_score if out.snap_profitability else None
        )

        # ── Revenue vital — top segment hooked from real segments ─────
        # RevenueBreakdownService's reconciled stack (parity with TickerDetailView's
        # Financials tab). Raw FMP segmentation is used ONLY when that service failed,
        # and then through the service's own extraction + reconciliation rules — never
        # when it deliberately chose its Total Revenue placeholder (see the function).
        engine_inputs = _revenue_engine_inputs(
            out.revenue_breakdown, out.segments_raw, out.income, ticker=out.ticker,
        )
        segments_built = engine_inputs["segments"]
        top_segment = _top_named_segment(segments_built)
        top_segment_name = top_segment["name"] if top_segment else "Primary"
        top_segment_growth = _segment_growth_pct([top_segment] if top_segment else [])
        out.revenue_vital = _build_revenue_vital(
            c.get("total_revenue") or 0.0,
            c.get("revenue_growth_yoy"),
            top_segment_name,
            top_segment_growth,
            card_weighted=(out.snap_growth.weighted_score if out.snap_growth else None),
        )

        # ── Forecast vital ────────────────────────────────────────────
        out.forecast_vital = _build_forecast_vital(
            c.get("revenue_cagr"), c.get("eps_cagr")
        )

        # ── Wall Street vital + consensus from AnalystService ────────
        out.wall_street_vital, out.wall_street_consensus_partial = \
            _build_wall_street_sections(
                out.analyst_analysis,
                out.holders_response,
                current_price,
                fair_value,
                c.get("monthly_prices") or [],
            )
        # The published estimate rides on the Wall Street card (it replaces the dead analyst
        # price-target block). A refusal is carried as well, so the card can say why.
        if settings.DCF_ENABLED and out.caydex_dcf is not None:
            out.wall_street_consensus_partial["caydex_fair_value"] = out.caydex_dcf.model_dump()
        # Stamp the DCF source so a report cache never serves this report under the other
        # setting (dcf_report_gate.report_dcf_source_matches).
        out.wall_street_consensus_partial["dcf_source"] = current_dcf_source()
        # Macro vital seed: real risk factor count placeholder (fully
        # populated after AI risk_factors arrive in assemble_report).
        out.macro_vital_seed = {
            "score": {"value": 5.0, "status": "neutral"},
            "threat_level": "low",
            "top_risk": "No Major Risks",
            "risk_trend": "stable",
            "active_risk_count": 0,
        }

        # ── Insider transactions, sentiment, and vital ────────────────
        # One pass over the fetched rows, the SAME as HoldersService (whose chart + list this
        # report copies): the issuer's own rows (the per-symbol feed carries the company's
        # 10%-owner filings at OTHER issuers — BRK-B), its stock only, each amended trade once.
        issuer_cik = (profile or {}).get("cik")
        insider_rows, foreign = prepare_insider_rows(out.insider_trades, issuer_cik)
        if foreign:
            logger.warning(
                "[report-insider-foreign-cik] %s: dropped %d insider row(s) filed under other "
                "issuers' CIKs %s (issuer CIK %s) — the company's own 10%%-owner filings "
                "elsewhere, or a CIK change", out.ticker, sum(foreign.values()),
                sorted(foreign), issuer_cik,
            )
        closes = _closes_in_todays_shares(out)
        splits = _known_splits(out)
        close_on = priced_close_lookup(
            ((row.get("date"), row.get("close")) for row in closes if isinstance(row, dict)),
            None if out.insider_split_days is None
            else [*out.insider_split_days, *split_days_of(splits)],
            is_adr=profile.get("isAdr") is True,
        )
        # Every day's close, the ones before a split included (`insider_row_shares`).
        split_close_on = close_lookup(
            (row.get("date"), row.get("close")) for row in closes if isinstance(row, dict)
        )
        ads_ratio = _ads_ratio_of(out, insider_rows, split_close_on)
        insider_rows = prices_per_share(insider_rows, split_close_on, out.ticker, ads_ratio)
        insider_data, insider_vital_partial = _build_insider_sections(
            insider_rows, unavailable=bool(getattr(out, "insider_unavailable", False)),
            symbol=out.ticker, close_on=close_on,
            splits=splits,
            split_close_on=split_close_on,
        )
        out.insider_data_partial = insider_data
        out.insider_vital_partial = insider_vital_partial
        if insider_vital_partial.get("unpriced_rows") and (
            not closes or out.insider_split_days is None
        ):
            # A read that failed once, not a fact about the company: the insider verdict went
            # unstated because of it, so this collection must not be shared until the close.
            out.degraded_sections.append("insider_data:closes_unavailable")

        # ── Key management roster ─────────────────────────────────────
        _km_shares_out = (
            (out.shares_float or {}).get("outstandingShares")
            or (out.quote or {}).get("sharesOutstanding")
            or 0
        )
        out.key_management_partial = _build_key_management(
            _key_management_roster(
                out, insider_rows, issuer_cik, (profile or {}).get("ceo"), split_close_on),
            profile,
            # In the shares the balances beside it are restated to: `current_price`, but for a
            # split's first hours.
            _latest_completed_close(closes)[1] or current_price,
            beneficial_owners=out.beneficial_owners,
            shares_outstanding=float(_km_shares_out or 0),
            symbol=out.ticker,
            company_shares=company_count(out.quote, profile),
            splits=splits,
            percent_base=_holders_percent_base(out),
            every_class_counted=_holders_detail(out, "every_class_counted"),
            ads_ratio=ads_ratio,
        )

        # ── Price action: deterministic earnings + news-catalyst event ──
        out.price_action_partial = _build_price_action(
            c.get("recent_prices") or [],
            current_price,
            out.earnings_dates,
            out.news,
            recent_price_dates=c.get("recent_price_dates") or [],
            earnings_rows=getattr(out, "earnings_rows", None),
            market_series=_cached_market_series(),
        )

        # ── Revenue engine segments ───────────────────────────────────
        built_engine = _build_revenue_engine(
            segments_built,
            fiscal_year=engine_inputs["fiscal_year"],
            total_revenue=engine_inputs["total_revenue"],
            intersegment_eliminations=engine_inputs["intersegment_eliminations"],
            gross_reported_revenue=engine_inputs["gross_reported_revenue"],
            reporting_currency=_engine_reporting_currency(
                out.income, engine_inputs["fiscal_year"], out.ticker,
            ),
        )
        # The fold's measured part rides on its own field, never in the cached engine
        # (`revenue_engine_other_measured`).
        from app.services.agents.narrative_prompts import ENGINE_OTHER_MEASURED_KEY

        out.revenue_engine_other_measured = built_engine.pop(ENGINE_OTHER_MEASURED_KEY, None)
        out.revenue_engine_partial = built_engine

        # ── Revenue forecast (projections + CAGR — guidance from AI) ─
        out.revenue_forecast_partial = _build_revenue_forecast_partial(
            out.estimates, c.get("revenue_cagr"), c.get("eps_cagr"), out.income,
            revenue_crosses_basis=_revenue_crosses_basis(out),
            # The code every annual income row agrees on (None → "$", as before).
            currency=_engine_reporting_currency(out.income, None, out.ticker),
            earnings=getattr(out, "earnings", None),
        )

        # ── Fundamental metrics (4 cards) — deterministic from the
        #    same snapshot services that power TickerDetailView's
        #    Financials tab. AI's Stage A version is discarded. ────────
        #    Each metric also carries a compact 10y annual + ~quarterly
        #    series (tap-to-expand history) computed from the raw FMP
        #    arrays already on `out` plus the transient *_q quarterly
        #    fetches. Baked here so it travels with the frozen report.
        fundamentals_history = _build_fundamentals_history(out)
        # A curated per-company fact (WU: no current/non-current split in its own filings;
        # FMP's interest expense is not its own) withholds those rows on every card, so the
        # report freezes none of their made-up series either (pass 2 logged the reasons).
        for withheld_key in withheld_company_rows(getattr(out, "ticker", None)):
            fundamentals_history.pop(withheld_key, None)
        non_lender_member = getattr(out, "non_lender_member", False) is True
        listed_non_lender = getattr(out, "listed_non_lender", False) is True

        # One peer-group level for the 4 cards' "vs industry/sector" labels:
        # "industry" when the company's industry has benchmark rows, else "sector".
        # `_build_sections` is sync and runs on a worker thread (`_collect_fresh`), so
        # this lookup never blocks the event loop even when the async sector-history
        # fetch failed to warm its gb: key. Best-effort: any failure leaves it None →
        # iOS keeps the "sector" wording.
        # A listed non-lender member (pass 2's verdict) is compared with no peer group on any
        # card, so it has no ticker-wide level and no lookup is made.
        peer_group_level: Optional[str] = None
        if non_lender_member:
            logger.info(
                "[report-peer-level] ticker=%s: a listed non-lender member — every card is "
                "peer-free, peer_group_level None (no lookup)", getattr(out, "ticker", "?"),
            )
        try:
            from app.services.sector_benchmark_service import _normalize_sector
            from app.services.sector_benchmark_lookup import (
                get_sector_benchmark_lookup,
            )

            _profile = out.profile or {}
            _raw_sector = _profile.get("sector") or ""
            _norm_sector = _normalize_sector(_raw_sector) if _raw_sector else ""
            _industry = _profile.get("industry") or ""
            if _norm_sector and not non_lender_member:
                # Derive the label from the SAME current-snapshot lookup that produces
                # the displayed card values (the snapshot services use
                # get_current_benchmark_values → get_current_benchmarks: TTM-first with
                # mature-annual fallback). Voting on the ANNUAL rows instead mislabels a
                # card whose values fell back to the sector level (e.g. industry has
                # annual rows but no TTM rows, so the value is the sector TTM) — TTM and
                # annual rows are populated by two independent jobs and can disagree.
                cur = get_sector_benchmark_lookup().get_current_benchmarks(
                    _industry, _norm_sector, list(_SECTOR_HISTORY_METRIC_NAMES),
                )
                levels = [cell.get("level") for cell in cur.values() if cell]
                if levels:
                    peer_group_level = (
                        "industry"
                        if levels.count("industry") >= levels.count("sector")
                        else "sector"
                    )
        except Exception as exc:
            logger.warning(
                "peer-group level computation failed for %s: %s",
                getattr(out, "ticker", "?"), exc,
            )

        out.fundamental_metrics_partial = _build_fundamental_metrics_from_snapshots(
            profitability=out.snap_profitability,
            growth=out.snap_growth,
            valuation=out.snap_valuation,
            health=out.snap_health,
            history_lookup=fundamentals_history,
            peer_group_level=peer_group_level,
            non_lender_member=non_lender_member,
            listed_non_lender=listed_non_lender,
            growth_at_a_loss=_growth_rows_at_a_loss(out),
            per_row_peers=fs_industry_only(
                (out.profile or {}).get("industry") or "",
                (out.profile or {}).get("sector") or "",
            ),
        )

    # ── Phase 4: merge with AI output into final TickerReportResponse ─

    def assemble_report(
        self,
        out: CollectedTickerData,
        ai: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Merge real-data sections with AI narrative + scoring.

        `ai` is the dict produced by the AI generation step (Stage A in
        Phase 2; the legacy single-shot prompt today). Real data wins
        for every numeric/structural field; AI fills narrative and the
        few inherently-qualitative scores (moat dimensions, etc.).
        """
        c = out.computed
        meta = out.meta
        frozen = _financial_company_lines_withheld(out)

        # ── Quality score ─────────────────────────────────────────────
        # FALLBACK only: the AI's Stage-A self-rating. Overwritten below by
        # the deterministic persona-weighted compute_quality_score once the
        # scoring_inputs vitals are assembled (kept here for the rare case
        # where no vitals could be built).
        quality_score = _coerce_score(ai.get("quality_score"), default=50.0)

        # ── Overall assessment ─ numerics deterministic from cards;
        #    text comes from Stage B narrative or AI fallback. ────────
        ai_assessment = ai.get("overall_assessment") if isinstance(
            ai.get("overall_assessment"), dict
        ) else {}
        ai_assessment_text = (ai_assessment or {}).get("text") if ai_assessment else None
        if out.fundamental_metrics_partial:
            overall_assessment = _overall_assessment_from_cards(
                out.fundamental_metrics_partial, ai_assessment_text,
            )
        else:
            overall_assessment = ai_assessment or {
                "text": "Data unavailable for this ticker.",
                "average_rating": 0.0,
                "strong_count": 0,
                "weak_count": 0,
            }

        # ── Insider sentiment / ownership note (AI sets sentiment too,
        #    but we trust real net dollar volume from the collector). ─
        insider_data = dict(out.insider_data_partial)
        # The first day the table counted. A collection is reused until the next close, and a list
        # cut by today's clock would then miss a trade that the count above it still holds.
        insider_cutoff = insider_data.pop("_window_start", None) or insider_window_cutoff()
        insider_ai = ai.get("insider_analysis") or {}
        insider_data["ownership_note"] = (
            _stage_a_text(insider_ai.get("ownership_note"))
            or insider_data.get("ownership_note")
        )
        # Capital Allocation block (buybacks + dividends) — reuses the same
        # Signal of Confidence service the Financials tab uses. None hides it.
        insider_data["capital_allocation"] = _build_capital_allocation_block(
            out.signal_of_confidence
        )

        # Insider trend chart + recent transactions — reused from
        # holders_response (same numbers as the Holders tab; NO extra fetch).
        # insider_flow KEEPS the price line so the report chart overlays price
        # on the buy/sell bars (like the Holders tab — the paid report shouldn't
        # be poorer than the free tab). The daily price series is already windowed
        # to the trailing 365 days at the source (holders_service
        # ._build_insider_smart_money), matching the bars, so it ships as-is.
        # Recent transactions are capped (iOS shows 3 + "Show more"). Left None
        # when there's no data → iOS hides the blocks.
        # Not when the report's own insider fetch failed: a chart from a separate holders
        # fetch beside an "unavailable" table would contradict it. And never an all-zero
        # chart: holders always emits 13 month buckets, so attaching any non-empty series
        # drew a fabricated ±1M axis of zero bars and kept iOS's empty state unreachable.
        # Gate on the volumes, not `has_activity` (the schema defaults it to True).
        insider_unavailable = bool(insider_data.get("unavailable"))
        hr = None if insider_unavailable else out.holders_response
        if hr is not None:
            sm = hr.insider_data
            if any(
                (p.buy_volume or 0) > 0 or (p.sell_volume or 0) > 0
                for p in (sm.flow_data or [])
            ):
                insider_data["insider_flow"] = sm.model_dump()
            recent = hr.recent_activities.insider_activities
            # Informative trades only (open-market P/S) — drops RSU vesting,
            # option exercises, gifts. Matches the aggregate table above, which
            # is also informative-only. Windowed to the SAME trailing 365 days
            # as the table + flow chart, and kept in FULL (no [:10] cap), newest
            # first: iOS shows 3 collapsed + "Show N more", so an older-but-
            # counted buy is always reachable instead of being hidden behind a
            # wall of more-recent sells.
            informative = [
                a for a in recent.activities
                if a.transaction_type in ("Informative Buy", "Informative Sell")
                and a.date >= insider_cutoff
            ]
            informative.sort(key=lambda a: a.date, reverse=True)
            # One row per trade, like the table's count. A collection cached before 2026-12-28
            # still counts price lines (it has no `people`): its list then stays one row per line.
            if any("people" in t for t in insider_data.get("transactions") or []):
                informative = merge_same_day_trades(informative)
            if informative:
                insider_data["recent_transactions"] = recent.model_copy(
                    update={"activities": informative}
                ).model_dump()

        # ── Insider vital: AI provides only key_insight ──────────────
        insider_vital = dict(out.insider_vital_partial)
        insider_vital["key_insight"] = (
            # Never the model's words about data it did not have.
            "Insider trading data couldn't be loaded for this report."
            if insider_unavailable
            else (
                insider_ai.get("key_insight")
                or insider_vital.get("key_insight")
                or "Insider activity reflected above."
            )
        )

        # ── Key management: AI provides ownership_insight ────────────
        key_management = dict(out.key_management_partial)
        ai_km = ai.get("key_management") or {}
        key_management["ownership_insight"] = (
            ai_km.get("ownership_insight")
            or key_management.get("ownership_insight")
            or "Data unavailable for this ticker."
        )

        # ── Price action: AI provides narrative ───────────────────────
        price_action = dict(out.price_action_partial)
        ai_pa = ai.get("price_action") or {}
        price_action["narrative"] = (
            ai_pa.get("narrative")
            or "Recent price action reflected above."
        )

        # ── Revenue engine: AI provides analysis_note ────────────────
        revenue_engine = dict(out.revenue_engine_partial)
        if out.revenue_engine_other_measured is not None:
            # For the analysis note's gate: `build_narrative_jobs` pops it from this copy.
            from app.services.agents.narrative_prompts import ENGINE_OTHER_MEASURED_KEY

            revenue_engine[ENGINE_OTHER_MEASURED_KEY] = out.revenue_engine_other_measured
        ai_re = ai.get("revenue_engine") or {}
        revenue_engine["analysis_note"] = ai_re.get("analysis_note")

        # ── Revenue forecast: AI extracts guidance from transcript (PR 6).
        # Anti-fabrication overlay mirrors the TAM logic — when AI
        # claims "raised"/"lowered" without a verbatim source quote,
        # we coerce to "maintained" and null the attribution metadata.
        # This matches the Stage A prompt rule that requires a quote
        # for any non-default status.
        revenue_forecast = dict(out.revenue_forecast_partial)
        # Embed a FROZEN monthly price series for the Earnings Timeline overlay so
        # the panel renders from the report (no live /earnings fetch → no
        # point-in-time leak showing today's prices on an old report).
        revenue_forecast["timeline_prices"] = _build_timeline_prices(
            out.historical, revenue_forecast.get("annual_timeline") or []
        )
        # Pass Stage A's block through UNCOERCED: a missing / null block means Stage A
        # never answered, and the overlay must record "unknown", not the safe default.
        _overlay_ai_guidance(
            revenue_forecast, ai.get("revenue_forecast"),
            transcript_available=bool((out.transcript or "").strip()),
        )
        # Earnings beat/miss track record (last ~6 reported quarters).
        _attach_earnings_track_record(revenue_forecast, out.earnings)

        # ── Wall Street consensus: AI fills only wall_street_insight ─────
        wall_street_consensus = dict(out.wall_street_consensus_partial)
        ai_ws = ai.get("wall_street") or {}
        wall_street_consensus["wall_street_insight"] = ai_ws.get("wall_street_insight")

        # ── Moat: dimensions, durability_note, competitive_insight come ─
        # from Stage A AI (qualitative). market_dynamics + competitors
        # are now collector-derived from real FMP data — AI's versions
        # are intentionally discarded for parity with the rest of the
        # "real data wins" policy that already governs fundamental_metrics
        # and the wall-street consensus.
        ai_moat = ai.get("moat_competition") or {}
        # ── Phase 3A: deterministic moat scoring grounded in real
        # FMP financials + sector benchmarks. Per-pillar: when ≥2
        # metrics resolve (confidence high/medium), use the
        # deterministic score; when <2 resolve (confidence low for
        # that pillar), fall through to the legacy AI Stage A dimension.
        # (A Gemini grounded-research tier sat between the two until
        # 2026-10-02, when Google Search grounding was retired for its terms.)
        from app.services.moat_scoring_service import (
            own_industry_peers,
            score_moat_dimensions,
            PILLAR_ORDER,
            SCORER_VERSION as MOAT_SCORER_VERSION,
        )
        # Benchmark reads made HERE (after the collection was stored) that FAILED. They
        # ride the report's `DEGRADED_SECTIONS_KEY` below, never `out.degraded_sections`:
        # the collection is shared by every persona assembled from it (and by in-flight
        # waiters) and is already in ticker_data_cache, so this assembly's outage must not
        # be written onto it.
        assembly_degraded: List[str] = []
        try:
            deterministic_pillars = score_moat_dimensions(
                sector=(out.profile or {}).get("sector"),
                industry=(out.profile or {}).get("industry"),
                profile=out.profile or {},
                income=out.income or [],
                balance=out.balance or [],
                ratios=out.ratios or [],
                industry_tam=out.industry_tam,
                transcript=out.transcript or None,
                ip_intel=out.ip_intel,
                ticker=out.ticker,
            )
        except Exception as exc:
            # A bug or a data shape, not an outage (a failed sector-median read is caught
            # inside the scorer and flagged `lookup_failed` below): it repeats on every
            # rebuild, so it is logged with its stack and NOT recorded as degraded —
            # recording it would keep the ticker out of every cache for good and make each
            # open a new 20-credit generation (the `_settle_caydex_dcf_failure` rule).
            logger.exception(
                "[report-moat-scoring-failed] ticker=%s: %s: %s — every pillar falls to "
                "the AI dimension", out.ticker, type(exc).__name__, exc,
            )
            deterministic_pillars = {}
        if lookup_failed(deterministic_pillars):
            # The moat service already logged the failed read; say what it costs here.
            logger.warning(
                "[report-degraded-section] ticker=%s step=moat: the sector-median read "
                "FAILED — pillars that needed a median fell to the AI dimension; the "
                "report is delivered but will not be shared-cached", out.ticker,
            )
            assembly_degraded.append(_MOAT_BENCHMARKS_DEGRADED)
        # Stage A's pillars, matched on a normalized name ("switching costs " is the pillar).
        ai_dims_by_name = {
            d["name"].strip().casefold(): d
            for d in (ai_moat.get("dimensions") or [])
            if isinstance(d, dict) and isinstance(d.get("name"), str)
        }
        merged_dims: List[Dict[str, Any]] = []
        for pillar_name in PILLAR_ORDER:
            det = deterministic_pillars.get(pillar_name)
            if det is not None and det.score is not None:
                dim = det.to_dict()
                dim["source"] = "deterministic"
                # The scorer's 5.0 anchor until an industry row replaces it below.
                dim["peer_source"] = MOAT_PEER_SOURCE_BASELINE
                merged_dims.append(dim)
                continue
            # Final fallback — legacy AI Stage A dimension, with the AI's own peer guess.
            ai_dim = ai_dims_by_name.get(pillar_name.casefold())
            if ai_dim is None:
                # Neither tier scored it: dropped, never published as a fabricated 0.0/10
                # (iOS draws the remaining pillars, or "scores unavailable" below three).
                logger.warning(
                    "[report-moat] ticker=%s pillar=%s: no deterministic or AI score — "
                    "dropped from the radar", out.ticker, pillar_name,
                )
                continue
            ai_dim["name"] = pillar_name
            ai_dim["source"] = "ai_legacy"
            ai_dim["peer_source"] = MOAT_PEER_SOURCE_AI
            merged_dims.append(ai_dim)
        # Overlay real industry peer averages onto each dimension's
        # peer_score. Without this the gray "Peer Avg" pentagon on the
        # iOS radar collapses to a flat 5.0 (the legacy sector-median
        # anchor). Falls back to that 5.0 floor when the industry has
        # no benchmark row yet — new ticker, niche industry, or before
        # the first recompute_all() bootstrap completes.
        # A FAILED read (flagged `BenchmarkLookupFailed`, a non-mapping answer, or a raise)
        # is an outage, not the industry's shape: the radar falls to the 5.0 baseline for
        # THIS report, which is delivered and billed as usual but kept out of every shared
        # cache via `_MOAT_BENCHMARKS_DEGRADED` (the next caller re-reads). A malformed
        # industry name is skipped, never read, so a vendor quirk cannot keep a ticker out
        # of the shared caches for good.
        # A financial company read against its own industry (`own_industry_peers`) has no peer
        # for a pillar it was not measured on: the row it would take is built from other
        # companies on another scale (Brand Power of AmEx would read beside Visa's, of Goldman
        # beside bitcoin miners'), or is left over from before its industry fell under 10. So
        # that pillar keeps the AI's own peer, tagged as such, and neither the Insight nor chat
        # calls it an industry peer. Every other company's overlay stands.
        focal_industry = (out.profile or {}).get("industry")
        own_industry = own_industry_peers(
            (out.profile or {}).get("sector"), focal_industry, out.ticker,
        )
        if isinstance(focal_industry, str) and focal_industry.strip():
            peer_avgs: Any = {}
            try:
                from app.services.industry_moat_benchmark_service import (
                    get_industry_moat_benchmark_lookup,
                )
                peer_avgs = get_industry_moat_benchmark_lookup().get_pillar_benchmarks(
                    focal_industry,
                )
                read_failed = not isinstance(peer_avgs, dict) or lookup_failed(peer_avgs)
                failure = "the read FAILED" if read_failed else ""
            except Exception as exc:
                read_failed = True
                failure = f"the read raised {type(exc).__name__}: {exc}"
            if read_failed:
                logger.warning(
                    "[report-degraded-section] ticker=%s step=moat_peer_averages: "
                    "industry=%r — %s; the radar's Peer Avg falls to the 5.0 baseline; "
                    "the report is delivered but will not be shared-cached",
                    out.ticker, focal_industry, failure,
                )
                if _MOAT_BENCHMARKS_DEGRADED not in assembly_degraded:
                    assembly_degraded.append(_MOAT_BENCHMARKS_DEGRADED)
                peer_avgs = {}
            for dim in merged_dims:
                name = dim.get("name")
                ind_avg = peer_avgs.get(name) if isinstance(name, str) else None
                if ind_avg is not None and (not own_industry or dim.get("source") == "deterministic"):
                    dim["peer_score"] = ind_avg
                    dim["peer_source"] = MOAT_PEER_SOURCE_INDUSTRY
        moat_dims = _apply_peer_score_baseline(merged_dims)
        deterministic_market_dynamics = _build_market_dynamics(
            out.profile, out.peer_profiles, out.peer_ratios, out.ratios_ttm,
        )
        # Two-tier TAM source priority: AI-extracted transcript quote
        # (highest trust — explicit, grounded), then FRED industry
        # value-added proxy (BEA series). If neither resolves, TAM stays
        # at 0.0 and iOS hides the column.
        _apply_tam_source(
            deterministic_market_dynamics,
            ai_moat.get("market_dynamics"),
            out.industry_tam,
            ticker=getattr(out, "ticker", None),
        )
        # Build the sector-medians map keyed by NORMALIZED sector so
        # `_build_competitors` can score each peer (and the focal)
        # against ITS OWN sector — gives absolute, comparable 0-10
        # scores instead of min-max-within-set. One CURRENT-benchmark read per
        # unique sector (`get_current_benchmarks` with industry="": the sector TTM
        # median when mature — the same basis as the peers' TTM op margin / ROE —
        # else the newest COMPLETE annual year with a mature median, else None;
        # 1-hour cache). Until 2026-10-07 this took max(label) of the annual map with
        # no floor: the partial current year, from the early filers only.
        sector_medians_by_sector: Dict[str, Dict[str, Optional[float]]] = {}
        try:
            from app.services.sector_benchmark_service import _normalize_sector
            from app.services.sector_benchmark_lookup import (
                get_sector_benchmark_lookup,
            )
            seen_sectors: Set[str] = set()
            # A malformed profile (non-dict, non-string sector) is skipped, not raised:
            # a raise here now marks the report degraded, and a vendor-shape quirk must
            # not keep a ticker out of the shared caches for good.
            for p in [out.profile, *(out.peer_profiles or [])]:
                raw = p.get("sector") if isinstance(p, dict) else None
                if isinstance(raw, str) and raw.strip():
                    # Same key `_build_competitors._sector_medians_for` computes.
                    seen_sectors.add(_normalize_sector(raw))
            seen_sectors.discard("")
            if seen_sectors:
                lookup = get_sector_benchmark_lookup()
                metrics_to_fetch = list(_COMPETITOR_BENCHMARK_METRICS.keys())
                failed_sectors: List[str] = []
                for sec in sorted(seen_sectors):
                    cells = lookup.get_current_benchmarks("", sec, metrics_to_fetch)
                    if lookup_failed(cells) or not isinstance(cells, dict):
                        failed_sectors.append(sec)
                    sector_medians_by_sector[sec] = _current_sector_medians(cells)
                if failed_sectors:
                    logger.warning(
                        "[report-degraded-section] ticker=%s step=competitors: the sector "
                        "median read FAILED for %s — those peers are scored on the "
                        "fixed bands; the report is delivered but will not be "
                        "shared-cached", out.ticker, ", ".join(failed_sectors),
                    )
                    assembly_degraded.append(_COMPETITOR_BENCHMARKS_DEGRADED)
        except Exception as exc:
            logger.warning(
                "[report-degraded-section] ticker=%s step=competitors: sector-median "
                "lookup raised %s: %s — falling back to absolute-threshold scoring; the "
                "report is delivered but will not be shared-cached",
                out.ticker, type(exc).__name__, exc,
            )
            assembly_degraded.append(_COMPETITOR_BENCHMARKS_DEGRADED)

        # No per-peer moat: the only stored one was the grounded `moat_intel_cache`
        # average (retired 2026-10-02 with Google Search grounding), and per-ticker
        # deterministic pillar scores are not persisted. Every peer takes the neutral
        # 1.0× durability multiplier inside `_build_competitors`.
        peer_moats: Dict[str, float] = {}

        deterministic_competitors = _build_competitors(
            my_ticker=out.ticker,
            my_profile=out.profile,
            my_ratios=out.ratios,
            my_revenue_growth=c.get("revenue_growth_yoy"),
            peer_profiles=out.peer_profiles,
            peer_ratios=out.peer_ratios,
            my_key_metrics=out.key_metrics,
            sector_medians_by_sector=sector_medians_by_sector,
            peer_moats=peer_moats,
            peer_ranks=out.peer_ranks,
            # n_total_peers stays at the ORIGINAL upstream peer count
            # (Phase 2: usually 4-7; Phase 1: up to 12) so the directness
            # denominator is stable even when peers are dropped downstream
            # (mkt-cap floor on the heuristic path, unscorable on either).
            # Rank 1 is always 10.0 directness, rank n is 10/n — regardless
            # of how many survive scoring.
            n_total_peers=len(out.peer_ranks),
            focal_roic_ttm=out.focal_roic_ttm,
            roic_comparable=not _score_excluded(out),
            direct_rows=out.competitor_map or None,
        )
        competitors_direct = bool(out.competitor_map) and bool(deterministic_competitors)
        # "filing_map" only when a row it SHOWS is named in the annual report; a list from the
        # model's knowledge alone (no report on file, no competition passage, SEC down) must not
        # be explained as coming from the annual report.
        competitor_source = (
            (COMPETITOR_SOURCE_FILING_MAP
             if any(c.get("basis") == "filing" for c in deterministic_competitors)
             else COMPETITOR_SOURCE_KNOWLEDGE_MAP)
            if competitors_direct else "industry_peers"
        )
        # Coverage note: when one or more pillars fall flat because the industry's real moats
        # live outside the financial-statement lens (mining, banks, insurers, REITs,
        # utilities, energy), the user should learn that a low radar corner is
        # industry-normal rather than a company weakness. Stage A leaves both narrative
        # fields empty and Stage B overwrites them, so a suffix added here never survived.
        # The note travels under `_coverage_note` and `build_narrative_jobs` pops it and
        # appends it to real model text on BOTH fields: the durability note (rendered as
        # "Insight" under the radar) and the competitive insight (iOS no longer renders it,
        # its `competitiveInsightSection` was removed in 5672700d, but the PDF and the report
        # chat still read it). The "Data unavailable" placeholder never gets a suffix.
        moat_competition = {
            "market_dynamics": deterministic_market_dynamics,
            "dimensions": moat_dims,
            "durability_note": (
                ai_moat.get("durability_note") or "Data unavailable for this ticker."
            ),
            "competitors": deterministic_competitors,
            "competitive_insight": (
                ai_moat.get("competitive_insight") or "Data unavailable for this ticker."
            ),
            # For a company under `own_industry_peers` an estimate is left out: its fallback
            # peer says nothing about the industry, so "flat" would be false of it.
            "_coverage_note": _build_moat_coverage_note(
                [d for d in moat_dims if d.get("source") == "deterministic"]
                if own_industry else moat_dims,
                focal_industry,
            ),
            # The ORDER MARKER every "most direct first" claim depends on (chat,
            # iOS caption, Stage-B prompts, PDF). "direct" / COMPETITOR_SOURCE_FILING_MAP
            # when the rows are the checked competitor map in its order (2026-12-21: the
            # rivals the annual report names, then the model's own knowledge), or "direct" /
            # COMPETITOR_SOURCE_KNOWLEDGE_MAP when no row shown is named in it; "threat" /
            # "industry_peers" for the industry-peer fallback. Reports stored 2026-10-01..02
            # carry "direct" / "research" (the retired grounded research), and None (read as
            # "threat") on reports stored before 2026-10-01.
            "competitor_order": "direct" if competitors_direct else "threat",
            "competitor_source": competitor_source,
            # The scorer vintage the pillars were built with. The paid reuse door
            # (`moat_scoring_service.report_moat_model_is_current`) never re-sells another one.
            "model_version": MOAT_SCORER_VERSION,
        }
        moat_vital = _derive_moat_vital(moat_dims)

        # ── Macro: deterministic numeric factors merge into AI's qualitative
        # ones. Order of priority (real data wins on category collision):
        #   1. FRED snapshots (CPI / Fed Funds / yield curve / unemployment
        #      / claims / HY spread) — primary authoritative tier
        #   2. FMP commodities/FX/VIX (level-gated) — secondary
        #   3. AI-generated geopolitical / regulatory factors — overlay
        #
        # Threat tier is computed deterministically via the composite
        # formula in `_compute_macro_threat` (0.5×breadth + 0.5×tail)
        # with sector β sensitivity — never delegated to Gemini.
        ai_macro = ai.get("macro_data") or {}  # still used for headline + brief
        fred_factors = _build_macro_risk_factors_from_fred(out.fred_indicators)
        macro_sector = (out.profile or {}).get("sector")
        fmp_factors = _build_macro_risk_factors_from_indicators(
            out.macro_indicators, macro_sector,
        )
        # The web-grounded geopolitical overlay (geopolitical_macro_service) was retired
        # 2026-10-02 with Google Search grounding; the two deterministic tiers are the
        # whole factor set. Composite on the FULL (uncapped) set so breadth isn't
        # truncated by the 6-card UI ceiling.
        full_factor_set = fred_factors + fmp_factors

        # Was the deterministic macro tier actually read?
        #
        # ⚠️ This keyed on `fred_indicators` ALONE, and that was the bug that hid the
        # whole outage. There are TWO deterministic tiers, and the second one — the
        # market-indicator snapshot behind oil, gold, volatility, rates and the dollar —
        # returned `[]` on EVERY report from 2026-09-03 (both its endpoint and its symbols
        # were outside the licence). `macro_measured` still read True off the FRED half,
        # so `_fallback_macro_headline` printed "Benign macro backdrop — no indicators
        # tripping risk thresholds": an all-clear derived from data that was never read,
        # which is the exact sentence `test_macro_degradation_honesty.py` exists to forbid.
        # It never caught it because it tests that function GIVEN a flag, and nothing
        # tested how the flag is computed.
        #
        # Both tiers now have to be empty before we claim to have measured nothing, and
        # neither may vouch for the other.
        macro_measured = bool(out.fred_indicators) and bool(out.macro_indicators)

        threat_level, composite = _compute_macro_threat(
            full_factor_set, macro_sector,
        )

        # Display list — dedupe by category (FRED wins), most severe first, cap at 6.
        risk_factors_internal = _merge_macro_risk_factors(fred_factors, fmp_factors)
        # Strip internal `_`-prefixed markers (`_risk_group`, `_source`) before
        # the list goes to Pydantic. `sources` (public) is preserved for the PDF.
        risk_factors = [_strip_risk_group(rf) for rf in risk_factors_internal]
        macro_data = {
            "overall_threat_level": threat_level,
            # `measured` = did the AUTHORITATIVE tier actually produce anything? With
            # FRED unconfigured `fred_factors` is empty AND no FRED read happened, so an
            # empty risk set means "not measured", not "nothing tripped".
            "headline": _stage_a_text(ai_macro.get("headline")) or _fallback_macro_headline(
                threat_level, risk_factors, measured=macro_measured
            ),
            "risk_factors": risk_factors,
            "intelligence_brief": (
                ai_macro.get("intelligence_brief")
                or _fallback_macro_brief(
                    threat_level, risk_factors, measured=macro_measured
                )
            ),
            "last_updated": _macro_updated_label(),
            # Internal, popped by `build_narrative_jobs`: nothing was read, so the brief
            # above stays the code's own "unknown". The AI brief was told "low, no
            # significant risks" and replaced it with an all-clear (2026-12-20).
            "_unmeasured": not macro_measured and not risk_factors,
        }
        macro_vital = _derive_macro_vital(
            risk_factors, threat_level, composite, measured=macro_measured,
        )

        # ── Key vitals (assembled) ────────────────────────────────────
        # INTERNAL scoring substrate only (see the NOTE at the top of this
        # file): feeds the persona rating (compute_quality_score), fair value,
        # recommendation, and moat/valuation analysis. Stripped from every
        # client response; the user-facing Key Vitals UI has been removed.
        scoring_inputs = {
            "valuation": out.valuation_vital,
            "moat": moat_vital,
            "financial_health": out.financial_health_vital,
            "revenue": out.revenue_vital,
            "profitability": out.profitability_vital,  # None → renormalized out
            "insider": insider_vital,
            "macro": macro_vital,
            "forecast": out.forecast_vital,
            "wall_street": out.wall_street_vital,
            # 9th dimension — disciplined return of capital (buybacks/dividends).
            # None when the Signal of Confidence service had no data → the
            # persona scorer renormalizes it out (no deflation).
            "capital_allocation": _build_capital_allocation_vital(
                out.signal_of_confidence
            ),
        }

        # Raw signals for the persona STYLE-FIT term, nested INSIDE the internal
        # scoring substrate so they're stripped from every client response along
        # with the rest of _scoring_inputs (never a new top-level key → no schema
        # change). compute_quality_score reads these via _scoring_inputs.
        # _style_signals, so the collector score and the research_service
        # re-score compute identically. Units: percentages as percent numbers,
        # ratios as ratios, fcf/net_income/mkt_cap in the statements' currency
        # (dollars for a US filer), moat 0-10.
        _c = out.computed or {}
        _moat_score_obj = (moat_vital or {}).get("score")
        scoring_inputs["_style_signals"] = {
            "roe": _c.get("roe"),
            "roic": _c.get("roic"),
            "debt_equity": _c.get("debt_equity"),
            "gross_margin": _c.get("gross_margin"),
            "gross_margin_prev": _c.get("gross_margin_prev"),
            "pe_ratio": _c.get("pe_ratio"),
            "fcf": _c.get("fcf"),
            "net_income": _c.get("net_income"),
            "mkt_cap": _c.get("mkt_cap"),
            "revenue_growth": _c.get("revenue_growth_yoy"),
            "revenue_cagr": _c.get("revenue_cagr"),
            "eps_cagr": _c.get("eps_cagr"),
            "moat_score": (
                _moat_score_obj.get("value")
                if isinstance(_moat_score_obj, dict) else None
            ),
            "mos_pct": _c.get("upside_pct"),
        }
        if _c.get("equity_negative") is True:
            scoring_inputs["_style_signals"]["equity_negative"] = True
        excluded_rows = _score_excluded(out)
        if excluded_rows:
            # What the cards show as N/M does not steer the score through the style nudge.
            # D/E too: a bank's flips with its funding and nearly every insurer earns the
            # same bonus (owner decision 2026-11-05: same rule for all of them).
            scoring_inputs["_style_signals"].update(
                dict.fromkeys(_STYLE_SIGNALS_EXCLUDED),
                excluded_rows=sorted(excluded_rows),
            )
        if _revenue_gross_of_interest(out):
            scoring_inputs["_style_signals"]["revenue_gross_of_interest"] = True
        elif _revenue_basis_unclear(out):
            scoring_inputs["_style_signals"]["revenue_basis_unclear"] = True
        # Not a score: what is known about owners who are not people, for the insight prompt.
        scoring_inputs["ownership_base"] = _ownership_base(out.holders_response)

        # Deterministic, persona-weighted headline score — the SINGLE source
        # of truth for BOTH entry paths (the report endpoint and the research
        # agent both flow through assemble_report). It rolls up the MEASURED
        # vitals and renormalizes the unmeasured ones out, which makes the
        # number reproducible and grounded in the modules rather than LLM
        # variance. Only in the pathological case where NOT ONE vital was
        # measurable does it return 0.0 — there (and only there) we keep the
        # AI's Stage-A self-rating from above rather than publish a misleading
        # 0 / "Distressed".
        computed = compute_quality_score(
            out.persona_key, {"_scoring_inputs": scoring_inputs}
        )
        if computed > 0.0:
            quality_score = computed

        # ── Top-level assembly ────────────────────────────────────────
        report: Dict[str, Any] = {
            "symbol": meta["symbol"],
            "company_name": meta["company_name"],
            "exchange": meta["exchange"],
            "logo_url": meta["logo_url"],
            "live_date": meta["live_date"],
            # Raw close date so iOS can format the header label render-time.
            "price_close_date": c.get("price_close_date"),
            "agent": meta["agent"],
            "quality_score": quality_score,

            "executive_summary_text": (
                ai.get("executive_summary_text")
                or "Data unavailable for this ticker."
            ),
            # Removed from the UI — the Executive Summary is now a general
            # overview paragraph; the specific points live in Bull/Bear.
            # Emitted empty to keep the response contract / iOS decode stable.
            "executive_summary_bullets": [],

            "_scoring_inputs": scoring_inputs,

            "core_thesis": _sanitize_thesis(
                ai.get("core_thesis"), drop_excluded=bool(excluded_rows),
            ),

            # fundamental_metrics is now collector-derived (matches the
            # snapshot data the user sees in TickerDetailView's
            # Financials tab). AI's array is intentionally discarded.
            "fundamental_metrics": list(out.fundamental_metrics_partial or []),
            # Rich Growth chart (parity with the free Growth chart), frozen into
            # the report. JSON-clean dict → TickerReportResponse coerces back to
            # GrowthResponse. None when the growth fetch failed (legacy-safe).
            "growth_chart": (
                frozen.growth_chart.model_dump(
                    mode="json", exclude=set(GROWTH_CHAT_ONLY_SERIES) | {"as_of"}
                )
                if frozen.growth_chart else None
            ),
            # `as_of` (the section row's build time, 2026-12-03) is left out of both: it is
            # not the report's time and a report freezes these charts for good.
            # Rich Profit Power chart (margins + per-margin sector medians), frozen
            # into the report. JSON-clean dict → TickerReportResponse coerces back
            # to ProfitPowerResponse. None when the fetch failed (legacy-safe).
            "profit_power": (
                frozen.profit_power.model_dump(mode="json", exclude={"as_of"})
                if frozen.profit_power else None
            ),
            "overall_assessment": overall_assessment,

            "revenue_forecast": revenue_forecast,
            "insider_data": insider_data,
            "key_management": key_management,
            "price_action": price_action,
            "revenue_engine": revenue_engine,
            "moat_competition": moat_competition,
            "macro_data": macro_data,
            "wall_street_consensus": wall_street_consensus,
            # New module — congress trades (reused from holders_response, so it
            # matches the Holders tab) + short interest snapshot/series. None
            # when both sub-signals are absent → iOS hides the module.
            "hidden_market_signals": _build_hidden_market_signals(
                out.holders_response,
                out.short_interest,
                (out.shares_float or {}).get("floatShares"),
                outstanding=(out.shares_float or {}).get("outstandingShares"),
                company=company_count(out.profile, out.quote),
                congress_unavailable=_congress_feed_lost(out),
                ticker=out.ticker,
            ),

            # Hard cap at 5 ("never more than 5") — the Stage A prompt targets
            # 2-3, this is the deterministic safety net. Applied before Stage B
            # so only the kept factors get narrative jobs.
            "critical_factors": _sanitize_stage_a_factors(ai.get("critical_factors")),

            "disclaimer_text": DISCLAIMER,
        }

        # The Financials sections this collection lost to a DEGRADED upstream build
        # (`_refuse_degraded_financials` / `_settle_snapshot_result`). Internal — the
        # response schema ignores it — and read by BOTH report doors: the report is still
        # delivered to (and billed to) this caller, but never written to a shared cache,
        # so the next caller re-collects instead of inheriting the hole.
        # Plus the benchmark reads THIS assembly made that failed (moat sector medians,
        # competitor sector medians) — recorded on the report only, never on `out`.
        lost_sections = list(getattr(out, "degraded_sections", None) or [])
        lost_sections += [s for s in assembly_degraded if s not in lost_sections]
        if lost_sections:
            report[DEGRADED_SECTIONS_KEY] = lost_sections

        # Provenance stamp, on EVERY report this returns (this is assemble_report's only
        # return). Copied from the collection, never assumed: True only when the
        # collection was built by the post-retirement `_collect_fresh`. Every cross-user
        # report reader requires it and `upsert_cached_report` refuses a report without it
        # (report_degradation.GROUNDING_FREE_KEY). Both doors store this dict as-is
        # (research_reports.ticker_report_data and ticker_report_cache are written from
        # the raw dict, never a model_dump, which would drop a leading-underscore key).
        report[GROUNDING_FREE_KEY] = getattr(out, "grounding_free", False) is True

        # When the collection STARTED (`_collect_fresh`). Internal: the shared report caches
        # compare it with the close cycle. Absent on a collection stored before 2026-12-20,
        # which every reader treats as "no check".
        collected_at = (meta or {}).get("collected_at")
        if isinstance(collected_at, str) and collected_at:
            from app.services.ticker_report_cache import COLLECTED_AT_KEY
            report[COLLECTED_AT_KEY] = collected_at

        # The period end of the newest quarter whose result the collection held. Internal: the
        # deep door's paid reuse compares it with the earnings feed and runs a fresh report once a
        # newer quarter is reported (report_supersession). Absent when there is none to compare.
        from app.services.report_supersession import NEWEST_REPORTED_KEY, newest_reported_quarter
        newest = newest_reported_quarter(getattr(out, "earnings", None))
        if newest is not None:
            report[NEWEST_REPORTED_KEY] = newest

        return report


# ── Numeric helpers (None-safe) ───────────────────────────────────────


def _safe_float(d: Any, key: str, default: float = 0.0) -> float:
    if not isinstance(d, dict):
        return default
    v = d.get(key)
    if v is None:
        return default
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):  # a JSON integer can exceed any float
        return default
    # Reject non-finite. FMP's non-standard JSON can carry NaN/Infinity literals
    # (Python's json tolerates them); an inf leaking through would NaN-poison the
    # insider score (clamp → fake 10.0) and crash int(nan) in _format_shares_short.
    return f if math.isfinite(f) else default


def _est_revenue(est: Dict[str, Any]) -> float:
    """Pull the average revenue estimate off an analyst-estimates row.

    FMP `/stable` returns `revenueAvg`; the deprecated `/api/v3` shape
    returned `estimatedRevenueAvg`. Try the current name first, fall
    back so older test fixtures and any straggler responses still parse.
    The same pattern is used in stock_overview_service and the stocks
    endpoint — keep them in sync.
    """
    return (
        _safe_float(est, "revenueAvg")
        or _safe_float(est, "estimatedRevenueAvg")
    )


def _est_eps(est: Dict[str, Any]) -> float:
    """Pull the average EPS estimate off an analyst-estimates row.
    See `_est_revenue` for the rationale on the two-name lookup."""
    return (
        _safe_float(est, "epsAvg")
        or _safe_float(est, "estimatedEpsAvg")
    )


def _num_or_none(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):  # a JSON integer can exceed any float
        return None
    return f if math.isfinite(f) else None  # NaN OR ±inf → None


def _pct_or_none(v: Any) -> Optional[float]:
    """FMP returns ratios as fractions (0.32 = 32%); convert to display %."""
    n = _num_or_none(v)
    return round(n * 100, 1) if n is not None else None


def _history_earnings_yield(pe_raw: Any) -> Optional[float]:
    """A drill-down period's earnings yield, in percent: 100 / that period's P/E AS THE P/E
    SERIES SHOWS IT (2 decimals) — the Price card's rule since payload v8 (owner decision
    2026-10-09) — or None (an "undefined" point, never a fabricated 0) when the P/E is missing,
    zero, negative, non-finite, or so large the yield would round to 0.00.

    Never FMP's own `earningsYield`: where it is present it is net income ÷ market cap, not the
    per-share earnings the P/E divides by, and the two split where preferred dividends or a
    moving share count do (C: 8.09% beside P/E 13.75, whose inverse is 7.27%)."""
    if isinstance(pe_raw, bool):         # float(True) is 1.0: a malformed row, not a P/E of 1
        return None
    pe = _positive_or_none(_num_or_none(pe_raw))
    if pe is None or round(pe, 2) <= 0:
        return None
    ey = round(100.0 / round(pe, 2), 2)
    return ey if ey > 0 else None


def _reciprocal_peer_map(
    medians: Dict[Tuple[int, Optional[int]], float],
) -> Dict[Tuple[int, Optional[int]], float]:
    """{period: 1 / P/E median} for each period with a usable P/E median (finite, positive at
    two decimals) — the earnings-yield peer line as a fraction, like the card's 1 / the P/E
    median. A period whose median is unusable gets no point."""
    out: Dict[Tuple[int, Optional[int]], float] = {}
    for period, median in medians.items():
        if median is not None and math.isfinite(median) and round(median, 2) > 0:
            out[period] = 1.0 / median
    return out


def _positive_or_none(v: Optional[float]) -> Optional[float]:
    """Return None for a non-positive value so the period renders as an
    "undefined" 0-line marker instead of a misleading negative bar. Used for:
      • price MULTIPLES (P/E, P/B, P/S, P/FCF, EV/EBITDA) — a "negative multiple"
        (negative earnings / book / FCF) is computable but not a meaningful
        valuation; and
      • liquidity ratios (current, quick) — STRUCTURALLY ≥ 0 (assets and
        liabilities are non-negative), so a negative is bad data, not real.
    Consistent with `_hist_pfcf` / `_hist_ev_ebitda` (gate on a positive
    denominator). Ratios that CAN be legitimately negative — D/E (negative
    equity), interest coverage (operating loss), growth rates, margins — are
    NOT gated."""
    return v if v is not None and v > 0 else None


def compute_earnings_yield(computed: Dict[str, Any]) -> Optional[float]:
    """Earnings Yield = 1/PE * 100. None when PE is missing or non-positive.

    A negative PE (negative earnings) produces a meaningless negative
    yield, so we surface None and let the renderer show "N/A" instead.
    """
    pe = computed.get("pe_ratio")
    if pe is None or pe <= 0:
        return None
    return round(100.0 / pe, 2)


def _safe_pct_change(
    current: Optional[float], previous: Optional[float]
) -> Optional[float]:
    """Percentage change. Returns None when prior is missing or zero — and (2026-12-21) when
    the result is not finite: a near-zero base overflows to inf, which no JSON column takes.
    `+ 0.0` turns a rounded -0.0 into 0.0 (growth_service `_compute_yoy`'s rule)."""
    if current is None or previous is None or previous == 0:
        return None
    try:
        result = round(((current - previous) / abs(previous)) * 100, 1) + 0.0
    except OverflowError:
        return None
    return result if math.isfinite(result) else None


def _newest_annual_revenue_yoy(income: Any, ticker: str = "") -> Optional[float]:
    """The Growth card's revenue YoY (%, 1 dp) for the year ``income[0]`` is (FMP's newest-first
    order: the row the report's total revenue reads), or None — fewer than two rows, no point
    for that year (no finite revenue), or the card's null (no row 350-385 days earlier, a
    short transition base, a change of reporting currency). Pure."""
    rows = [r for r in (income or []) if isinstance(r, dict)]
    if len(rows) < 2 or not isinstance((income or [None])[0], dict):
        return None
    from app.services.growth_service import _annual_period_label, _compute_growth_points

    label = _annual_period_label(income[0])
    if not label:
        return None
    points = _compute_growth_points(rows, "revenue", is_quarterly=False, ticker=ticker)
    yoy = next((p.get("yoy_change_percent") for p in points if p.get("period") == label), None)
    if yoy is None or not math.isfinite(yoy):
        return None
    return round(yoy, 1) + 0.0


def _safe_cagr(
    start: Optional[float], end: Optional[float], periods: int
) -> Optional[float]:
    """CAGR. Returns None when either endpoint is non-positive."""
    if start is None or end is None:
        return None
    if start <= 0 or end <= 0 or periods <= 1:
        return None
    return round(((end / start) ** (1.0 / max(periods - 1, 1)) - 1) * 100, 1)


def _select_visible_forecast_window(
    estimates: List[Dict[str, Any]],
    today: Optional[date] = None,
    income: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Pick the 4 chart-visible projections plus the off-screen anchor.

    The leftmost visible projection is the earliest FY whose `date` field
    is >= today (i.e., the FY currently in progress, or the next FY when
    the prior one just closed). We then take that and the next 3 forward
    FYs (4 total). The FY immediately before the leftmost visible serves
    as the YoY anchor for the first bar so the chip on bar 1 has a real
    prior-year baseline.

    Fewer than 4 forward entries, with reported years known (`income`): only the fiscal years
    after the last reported one, however few (the newest 4 when a filer is further behind), and
    no anchor. A reported year is not a forecast: the old fallback kept Berkshire's FY2025
    consensus as the base of its CAGR, and made TER's revenue CAGR 36.1% against a real 22.8%
    and GME's EPS CAGR 198.4% against 3.3%. Compared by FISCAL year (`_forecast_fiscal_label`),
    so a 52/53-week filer cannot slip a reported year through on its date.

    An empty `income` (a failed read): only the entries dated from today on, since no reported
    year can be told apart. Otherwise, and when `income` is not passed at all, the last 4 by
    date with the 5th-from-last as the anchor, which keeps the synthetic fixtures' lists
    producing the same count.
    """
    # One malformed row must not cost the whole forecast.
    estimates = [e for e in (estimates or []) if isinstance(e, dict)]
    if not estimates:
        return [], None
    today = today or datetime.now(timezone.utc).date()
    today_iso = today.isoformat()
    sorted_all = sorted(estimates, key=lambda e: str(e.get("date") or ""))
    first_future = next(
        (
            i for i, e in enumerate(sorted_all)
            if (e.get("date") or "")[:10] >= today_iso
        ),
        None,
    )
    if first_future is not None and first_future + 4 <= len(sorted_all):
        visible = sorted_all[first_future:first_future + 4]
        anchor = (
            sorted_all[first_future - 1] if first_future > 0 else None
        )
        return visible, anchor
    actuals, _ = _annual_timeline_rows(income, None) if income else ([], [])
    if actuals:
        last_actual = actuals[-1]

        def _is_forward(est: Dict[str, Any]) -> bool:
            label = _forecast_fiscal_label(est, last_actual)
            return label is not None and label.isdigit() and int(label) > last_actual.fy

        return [e for e in sorted_all if _is_forward(e)][-4:], None
    if income is not None and first_future is not None:
        anchor = sorted_all[first_future - 1] if first_future > 0 else None
        return sorted_all[first_future:], anchor
    visible = sorted_all[-4:]
    anchor = sorted_all[-5] if len(sorted_all) >= 5 else None
    return visible, anchor


def _coerce_score(v: Any, default: float = 50.0) -> float:
    """Force AI's quality_score into [0, 100] float, even when sent as a string."""
    if v is None:
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f:
        return default
    return max(0.0, min(100.0, f))


def _card_altman_z(snap: Any) -> Optional[float]:
    """The Financial Health card's own Altman Z, or None.

    Read from the card's `altman_z` row: its `numeric_value` (the Health Check's value), else
    its printed `value` when that is a plain number ("1.48"; "—" is no value). Works on the
    response model and on a plain dict (a collection read back from cache). A non-finite or
    unparseable figure is None, so the caller's annual fallback applies.
    """
    metrics = snap.get("metrics") if isinstance(snap, dict) else getattr(snap, "metrics", None)
    if not isinstance(metrics, (list, tuple)):
        return None
    for m in metrics:
        get = m.get if isinstance(m, dict) else (lambda k, _m=m: getattr(_m, k, None))
        if get("metric_key") != "altman_z":
            continue
        z = _finite_or_none(get("numeric_value"))
        if z is None and isinstance(get("value"), str):
            z = _finite_or_none(get("value").strip())
        return z
    return None


def _altman_z(
    balance: List[Dict[str, Any]],
    income: List[Dict[str, Any]],
    profile: Dict[str, Any],
    mkt_cap_override: Optional[float] = None,
    *,
    key_metrics_ttm: Any = None,
) -> Optional[float]:
    """Altman Z (manufacturing). Returns None when inputs are unusable.

    No more silent `or 1` divide-by-zero masks — a zero-asset balance
    sheet returns None and the report renders 0.0 with a "Data
    unavailable" label, instead of a fake "safe zone" rating.

    ``mkt_cap_override`` lets the per-period HISTORY pass the contemporaneous
    market cap so an old year's market-value-of-equity term (0.6 * mktCap /
    totalLiab) reflects that period, not today. None → use the current profile
    market cap (the snapshot / current-quarter call), in the currency of the balance sheet:
    a foreign filer's dollar cap over its local-currency liabilities read as "Distress", so
    ``key_metrics_ttm`` (the /key-metrics-ttm row) supplies the local cap, and without one
    there is no Z (2026-12-20).
    """
    if not balance or not income:
        return None

    # 🔴 Delegated to the ONE implementation. This was a third transcription of the
    # formula, and this module's `_safe_float` DEFAULTS TO 0.0 — so an absent
    # `operatingIncome` (weight 3.3), `revenue` (weight 1.0) or `mktCap` (weight 0.6)
    # arrived as a hard zero and was scored as a real measurement. The docstring above
    # already promised the opposite ("returns None when inputs are unusable"); only the
    # zero-asset case actually did it. This one is the worst-placed of the four copies:
    # its Z is FROZEN into the report and re-used for the per-period history, so a wrong
    # value is never recomputed.
    #
    # `_num_or_none` (not `_safe_float`) for the market cap, so "absent" survives the trip
    # rather than being flattened to 0.0 before the canonical function can see it.
    from app.services.health_check_service import _compute_z_score

    mkt_cap = (
        mkt_cap_override if mkt_cap_override is not None
        else statement_currency_market_cap(
            profile or {}, _dict_rows([balance[0], income[0]]), key_metrics_ttm or {},
            ticker=(profile or {}).get("symbol"),
        )
    )
    # ndigits=2 keeps this caller's published precision — the report has always shown two.
    # sector= / industry= let the ONE implementation refuse a bank / insurer / REIT: the
    # manufacturing Z reads their balance sheet as "Distress", and the report froze that
    # verdict (`_build_health_vital` then says "Data unavailable" instead).
    _profile = profile or {}
    return _compute_z_score(
        balance[0], income[0], mkt_cap, ndigits=2,
        sector=_profile.get("sector"), industry=_profile.get("industry"),
    )


def _hist_list(historical: Any) -> List[Dict[str, Any]]:
    """FMP `historical-price-eod/full`: a flat list on some plan tiers, a
    ``{"historical": [...]}`` dict on others.

    Delegates to the shared implementation. This had been copy-pasted three times with
    byte-identical docstrings; a fourth consumer (Phase 4's macro re-point) is what made
    that worth collapsing. Kept as a module-level name because tests patch it.
    """
    return normalize_history(historical)


def _latest_completed_close(
    historical: Any, now: Optional[datetime] = None,
) -> Tuple[Optional[date], Optional[float]]:
    """Most recent SETTLED daily close from FMP /historical (newest-first).

    "EOD-only, so during market hours this is the prior session's close" was the premise
    and it is false: `historical-price-eod/full` includes the CURRENT session's partial
    bar (live evidence 2026-09-16, the last ^GSPC row was a ~10-minute snapshot with 6M of
    volume against 32-46M on every prior bar). A report generated mid-session therefore
    anchored `current_price` — and every "last close" comparison — to a bar that was still
    moving. Rows dated after the current close cycle's date (weekday 18:00 ET, the same
    boundary the report cache uses, so FMP has finalised the bar) are skipped. Returns
    (close_date, close_price), or (None, None) when no usable bar exists.
    """
    from app.services.ticker_report_cache import current_close_cycle_start
    from app.utils.market_hours import ET

    cutoff = current_close_cycle_start(now).astimezone(ET).date()
    for p in _hist_list(historical):
        close = p.get("close")
        date_str = p.get("date") or ""
        if close is None or not date_str:
            continue
        try:
            d = date.fromisoformat(date_str[:10])
        except (TypeError, ValueError):
            continue
        if d > cutoff:
            continue  # the in-progress session (or a stray future-dated row)
        try:
            return d, float(close)
        except (TypeError, ValueError):
            continue
    return None, None


def _price_without_a_settled_bar(
    quote: Any, now: Optional[datetime] = None,
) -> float:
    """The last settled price when the daily history could not be read (2026-12-20).

    The quote's ``previousClose`` is the close BEFORE its last session, which is right while
    that session runs and one session old once it has settled: from 18:00 ET on a trading day
    and over a weekend the quote's ``price`` is the settled close. Every other hour, a weekday
    holiday included, keeps ``previousClose``."""
    from app.services.ticker_report_cache import current_close_cycle_start
    from app.utils.market_hours import ET

    row = quote if isinstance(quote, dict) else {}
    live = _safe_float(row, "price")
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(ET)
    settled = (
        local.weekday() >= 5
        or local.date() == current_close_cycle_start(now).astimezone(ET).date()
    )
    if settled and live > 0:
        return live
    return _num_or_none(row.get("previousClose")) or live


def _monthly_closes(
    hist_list: List[Dict[str, Any]], count: int = 12
) -> List[Dict[str, Any]]:
    """Last `count` monthly closes formatted as {"month": "MM/YYYY", "price": close}.

    FMP returns daily prices newest-first; we walk forward picking the
    first close we encounter for each YYYY-MM, then reverse to chart
    order (oldest → newest) for the iOS chart.
    """
    seen: set = set()
    out: List[Dict[str, Any]] = []
    for p in hist_list[: 365 * 2]:  # ~2 years of trading days max
        d = (p.get("date") or "")[:7]
        if not d or d in seen:
            continue
        seen.add(d)
        try:
            month_fmt = f"{d[5:7]}/{d[:4]}"
        except (IndexError, ValueError):
            continue
        out.append({"month": month_fmt, "price": _safe_float(p, "close")})
        if len(out) >= count:
            break
    out.reverse()
    return out


# ── Section builders (deterministic from real data) ──────────────────


def _format_live_date(now: datetime) -> str:
    """The generation time on New York's clock, labelled "ET": "Live Data as of Oct 29,
    8:15 PM ET". It used to print the UTC clock with no label (that instant read
    "Oct 30, 12:15 AM"). One report is shared by every viewer, so it is never put in a
    phone's zone. A naive ``now`` is read as UTC (the caller passes
    ``datetime.now(timezone.utc)``). Platform-safe replacement for strftime('%-d') / '%-I'."""
    from app.utils.market_hours import ET

    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    et = now.astimezone(ET)
    hour = et.hour % 12 or 12
    ampm = "AM" if et.hour < 12 else "PM"
    return f"Live Data as of {et.strftime('%b')} {et.day}, {hour}:{et.strftime('%M')} {ampm} ET"


def _macro_updated_label(now: Optional[datetime] = None) -> str:
    """The macro block's "Updated Oct 29, 2026", on New York's calendar like the report's ET
    stamps: the UTC date was already tomorrow from 8 PM ET (7 PM in EST), beside a "Live Data
    as of Oct 29, 8:15 PM ET" from the same instant. A naive ``now`` is read as UTC."""
    from app.utils.market_hours import ET

    moment = now if now is not None else datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ET).strftime("Updated %b %d, %Y")


def _format_close_date(close_date_iso: Optional[str], now: datetime) -> str:
    """Label the report's price as the last market close (the report is anchored
    to the last completed close, not the live tick). Falls back to the
    generation timestamp only when no close date is available. The close date is
    a date-only value: printed as written, never moved through a zone."""
    if close_date_iso:
        try:
            d = date.fromisoformat(close_date_iso)
            return f"As of {d.strftime('%b')} {d.day}, {d.year} close"
        except (TypeError, ValueError):
            pass
    return _format_live_date(now)


def _format_revenue(rev: Optional[float], currency: Any = None) -> str:
    """Compact revenue ("$710M", "$1.2B"). `currency` is the filer's reporting currency: a
    non-USD code replaces the "$" ("CNY 1.0T" — BABA's yuan read as dollars beside a USD
    price line, 2026-11-14); USD, None or garbage keep "$" (`money_prefix`)."""
    prefix = money_prefix(currency)
    if not rev or rev <= 0 or not math.isfinite(rev):
        return f"{prefix}0"
    # The tier is chosen on the ROUNDED figure: 999.97B printed "$1000.0B".
    if rev >= 1e12 or round(rev / 1e9, 1) >= 1000:
        return f"{prefix}{rev / 1e12:.1f}T"
    if rev >= 1e9 or round(rev / 1e6) >= 1000:
        return f"{prefix}{rev / 1e9:.1f}B"
    if rev >= 1e6:
        return f"{prefix}{rev / 1e6:.0f}M"
    return f"{prefix}{rev:,.0f}"


def _format_money_compact(value: Optional[float], currency: Any = None, *,
                          unknown_prefix: str = "$") -> str:
    """Signed, compact dollar string for AI-facing context (evidence + digest).

    Large values are abbreviated (-$394M, $1.2B, $53B, $2.1T); values under $1M
    are written out in full ($250,000). The Bull/Bear thesis and Critical
    Factors quote these numbers VERBATIM, so shortening them here is what turns
    "Free CF: $-394,000,000" into "Free CF: -$394M". Unlike `_format_revenue`,
    this handles negatives (FCF, buybacks). 0 → "$0"; None/unparseable → "N/A".

    `currency` (optional; passed by the Revenue Segments block — the engine's
    `reporting_currency` — and by the statement lines, each row's own
    `reportedCurrency`): a non-USD code replaces the "$" with the code and a space
    ("TWD 2.2T", "-TWD 394M", "TWD 0"); USD, None or garbage keep "$"
    (`app.utils.currency.money_prefix`), so every other caller is unchanged.

    NaN / inf and a bool are "N/A", never "$nan" or "$1": a malformed statement
    row must not hand the model a figure (2026-10-09).
    """
    if value is None or isinstance(value, bool):
        return "N/A"
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return "N/A"
    if not math.isfinite(v):
        return "N/A"
    # `unknown_prefix` for an UNKNOWN currency: "$" by default (every caller before reporting
    # currencies were carried), "" at the Revenue Segments block (final review 2026-10-09).
    prefix = unknown_prefix if currency_code(currency) is None else money_prefix(currency)
    if v == 0:
        return f"{prefix}0"
    sign = "-" if v < 0 else ""
    a = abs(v)

    def _abbr(x: float) -> str:
        s = f"{x:.1f}"
        return s[:-2] if s.endswith(".0") else s  # 394.0 → "394", 1.2 → "1.2"

    if a >= 1e12 or round(a / 1e9, 1) >= 1000:   # the tier of the ROUNDED figure
        return f"{sign}{prefix}{_abbr(a / 1e12)}T"
    if a >= 1e9 or round(a / 1e6, 1) >= 1000:
        return f"{sign}{prefix}{_abbr(a / 1e9)}B"
    if a >= 1e6:
        return f"{sign}{prefix}{_abbr(a / 1e6)}M"
    # Under $1M — write it out in full.
    return f"{sign}{prefix}{a:,.0f}"


def _format_currency_short(v: float) -> str:
    """For insider transaction value column ($K/M/B)."""
    if v <= 0:
        return "$0"
    if v >= 1e9:
        return f"${v / 1e9:.1f}B"
    if v >= 1e6:
        return f"${v / 1e6:.1f}M"
    if v >= 1e3:
        return f"${v / 1e3:.0f}K"
    return f"${v:,.0f}"


def _format_shares_short(v: float) -> str:
    """Compact share count for the insider summary card."""
    if v <= 0:
        return "0"
    if v >= 1e6:
        return f"{v / 1e6:.1f}M"
    if v >= 1e3:
        return f"{v / 1e3:.0f}K"
    if v < 1:
        # A converted line: 200 Class B shares on a BRK-A report.
        return f"{v:.2f}"
    return f"{int(v):,}"


def _format_pct(v: Optional[float]) -> str:
    if v is None:
        return "—"
    return f"{v:.2f}%"


_VALUATION_STATUS_LEVEL = {
    "deep_undervalued": 4,
    "underpriced": 3,
    "fair_value": 2,
    "overpriced": 1,
}
_LEVEL_TO_STATUS = {v: k for k, v in _VALUATION_STATUS_LEVEL.items()}


def _snapshot_to_valuation_status(rating: int) -> Tuple[str, float]:
    """Map a 1-5 snapshot rating to a (status, upside_potential) pair."""
    if rating >= 5:
        return "underpriced", 10.0
    if rating == 4:
        return "underpriced", 5.0
    if rating == 3:
        return "fair_value", 0.0
    if rating == 2:
        return "overpriced", -5.0
    if rating == 1:
        return "overpriced", -15.0
    return "fair_value", 0.0  # rating=0 → unavailable, neutral default


def _valuation_score_from_upside(upside: float) -> float:
    """Continuous 0-10 valuation score from DCF/snapshot upside %.

    Monotone in upside, anchored to the discrete `_VALUATION_SCALE` band
    values so new (continuous) and legacy (string-fallback) reports stay
    comparable: -40 -> 1.0, -10 -> 3.5 (overpriced edge), 0 -> 5.5 (fair),
    +10 -> 7.5 (underpriced edge), +30 -> 9.5 (deep value), +50 -> 10. Unlike
    the 4-bucket scale, a -50% overvaluation now scores strictly below a -12%
    one (the bucket flattened both to 3.0).
    """
    pts = [(-40.0, 1.0), (-10.0, 3.5), (0.0, 5.5), (10.0, 7.5), (30.0, 9.5), (50.0, 10.0)]
    if upside <= pts[0][0]:
        return pts[0][1]
    if upside >= pts[-1][0]:
        return pts[-1][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= upside <= x1:
            t = (upside - x0) / (x1 - x0)
            return round(y0 + t * (y1 - y0), 1)
    return 5.5


def _valuation_score_status(score: float) -> str:
    return "good" if score >= 6.5 else "critical" if score < 3.5 else "neutral"


def _card_weighted_to_score10(weighted_1to5: Optional[float]) -> Optional[float]:
    """Map a Fundamentals card's continuous weighted composite (1.0–5.0) to the
    0–10 vital scale the persona scorer uses (1→0, 3→5, 5→10). None in → None out
    so the dimension renormalizes out instead of voting a neutral 5.

    This is the seam that makes the industry/sector-relative CARD score drive the
    final per-persona score (see persona_scoring.compute_quality_score)."""
    if weighted_1to5 is None:
        return None
    w = float(weighted_1to5)
    # A non-finite composite (NaN/±inf — only reachable via an externally corrupted
    # cache row, since fresh-compute weighted is a finite sum in [1,5]) must NOT vote.
    # The max(0, min(10, …)) clamp is order-dependent on NaN and would silently map a
    # NaN to a PERFECT 10.0; drop out instead so the dimension renormalizes away.
    if not math.isfinite(w):
        return None
    return round(max(0.0, min(10.0, (w - 1.0) * 2.5)), 1)


def _build_profitability_vital(card_weighted: Optional[float]) -> Optional[Dict[str, Any]]:
    """Profitability-card-driven persona factor (margins / ROE / ROA vs industry).
    None when the Profitability card is missing → the scorer renormalizes it out."""
    score10 = _card_weighted_to_score10(card_weighted)
    if score10 is None:
        return None
    status = "good" if score10 >= 6.5 else "critical" if score10 < 3.5 else "neutral"
    return {"score": {"value": score10, "status": status}}


def _build_valuation_vital(
    current_price: float,
    fair_value: Optional[float],
    upside: Optional[float],
    valuation_snapshot: Optional[SnapshotItemResponse] = None,
) -> Dict[str, Any]:
    """Sets status from real DCF upside, with multi-metric snapshot as a
    tiebreaker, plus a CONTINUOUS 0-10 `score.value` from the upside (was
    quantized to 4 string buckets by the persona scorer). When DCF is missing,
    snapshot rating drives the decision; when BOTH are missing the dimension
    is UNMEASURED (score.value=None) so the scorer renormalizes it out.
    """
    snap_rating = int(valuation_snapshot.rating) if (
        valuation_snapshot is not None and valuation_snapshot.rating
    ) else 0
    # The valuation FACTOR score now comes from the Valuation card's industry-relative
    # composite (when present); the DCF still drives `status` + `fair_value` below.
    card10 = _card_weighted_to_score10(
        valuation_snapshot.weighted_score if valuation_snapshot is not None else None
    )

    if upside is None or fair_value is None:
        # No DCF — defer to the multi-metric snapshot when available.
        if snap_rating > 0:
            status, snap_upside = _snapshot_to_valuation_status(snap_rating)
            score_value = card10 if card10 is not None else _valuation_score_from_upside(snap_upside)
            # No DCF → no fair value. This used to write `round(current_price, 2)`, and
            # once `/stable/profile` stopped carrying `dcf` that "default" became EVERY
            # report's `fair_value_estimate`: the PDF hero printed "Fair Value $332.27 ·
            # Caydex estimate", "Margin of Safety +0.0% Fairly Valued" beside a $332.27
            # price while the same report's bear case said "no margin of safety". A
            # missing model is None end to end (`research_service` persists NULL, the
            # schema and iOS decoders are Optional).
            return {
                "score": {"value": score_value, "status": _valuation_score_status(score_value)},
                "status": status,
                "current_price": round(current_price, 2),
                "fair_value": None,
                "upside_potential": snap_upside,
            }
        # Neither DCF nor snapshot — UNMEASURED: fair_value None, and emit
        # score.value=None so this dimension renormalizes OUT of the headline
        # rather than voting a neutral 5.5 that drags the score toward 50.
        return {
            "score": (
                {"value": card10, "status": _valuation_score_status(card10)}
                if card10 is not None else {"value": None, "status": "unmeasured"}
            ),
            "status": "fair_value",
            "current_price": round(current_price, 2),
            "fair_value": None,
            "upside_potential": 0.0,
        }

    # DCF present — pick the DCF-implied status first.
    if upside >= 30:
        status = "deep_undervalued"
    elif upside >= 10:
        status = "underpriced"
    elif upside >= -10:
        status = "fair_value"
    else:
        status = "overpriced"

    # Reconcile with the snapshot when both signals are available. If
    # the multi-metric snapshot disagrees by ≥2 levels (e.g., DCF says
    # deep_undervalued but P/E + EV/EBITDA + P/FCF say overpriced),
    # downgrade one level milder rather than silently trusting a stale
    # DCF.
    if snap_rating > 0:
        snap_status, _ = _snapshot_to_valuation_status(snap_rating)
        dcf_level = _VALUATION_STATUS_LEVEL.get(status, 2)
        snap_level = _VALUATION_STATUS_LEVEL.get(snap_status, 2)
        if abs(dcf_level - snap_level) >= 2:
            # Move one level toward the snapshot — never wholesale flip.
            adjusted = dcf_level + (1 if snap_level > dcf_level else -1)
            status = _LEVEL_TO_STATUS.get(adjusted, status)

    score_value = card10 if card10 is not None else _valuation_score_from_upside(upside)
    return {
        "score": {"value": score_value, "status": _valuation_score_status(score_value)},
        "status": status,
        "current_price": round(current_price, 2),
        "fair_value": round(fair_value, 2),
        "upside_potential": round(upside, 1),
    }


def _build_health_vital(
    altman_z: Optional[float],
    debt_equity: Optional[float],
    fcf_negative: bool,
    card_weighted: Optional[float] = None,
    industry: Optional[str] = None,
) -> Dict[str, Any]:
    """Continuous 0-10 `score.value` blending Altman-Z (solvency core) with
    leverage and FCF. The old version set `level` from Altman-Z ONLY and left
    D/E and negative FCF as cosmetic labels that never touched the score — so
    a heavily-levered, cash-burning company with a benign Z scored as healthy.
    Now leverage + FCF apply real penalties. `level` is kept for the card.

    UNMEASURED (``score.value`` None, so `compute_quality_score` renormalizes the
    dimension out) for a bank / insurer / lender — an `industry` whose liquidity ratios
    `financials_metric_gate` calls meaningless — when neither the Health card's composite
    (the card is unrated: one comparable row left, or no card) nor an Altman Z (refused
    for these balance sheets) is there (2026-10-08). The absolute fallback below would
    otherwise vote on absolute D/E bands and the sign of FCF: deposits are a bank's
    funding and loan growth is its business, so a bank with D/E 2.9 and a negative FCF
    read "critical" (2.5) in every persona's headline score.
    """
    # The health FACTOR score now comes from the Health card's industry-relative
    # composite (40% Altman-Z + 60% sector-pass-rate) when present; the absolute
    # Altman-Z/leverage/FCF path below is the fallback and keeps `level`/labels.
    card10 = _card_weighted_to_score10(card_weighted)

    # Leverage + FCF penalties apply on both the known-Z and unknown-Z paths.
    leverage_penalty = 0.0
    if debt_equity is not None:
        if debt_equity > 2.5:
            leverage_penalty = 1.5
        elif debt_equity > 1.0:
            leverage_penalty = 0.5
    fcf_penalty = 1.0 if fcf_negative else 0.0

    if altman_z is None and card10 is None and not liquidity_ratios_applicable(industry):
        return {
            "score": {"value": None, "status": "unmeasured"},
            "level": "moderate",
            "altman_z_score": 0.0,
            "altman_z_label": "Data unavailable",
            "additional_metric": "Leverage not comparable for this industry",
            "additional_metric_status": "neutral",
            "fcf_note": "FCF not comparable for this industry",
        }

    if altman_z is None and card10 is None and debt_equity is None:
        # No card, no Z and no leverage: nothing about solvency was measured, so the dimension
        # drops out instead of voting a neutral 5 (2026-12-20).
        return {
            "score": {"value": None, "status": "unmeasured"},
            "level": "moderate",
            "altman_z_score": 0.0,
            "altman_z_label": "Data unavailable",
            "additional_metric": "Leverage data unavailable",
            "additional_metric_status": "neutral",
            "fcf_note": "FCF data unavailable",
        }

    if altman_z is None:
        # No solvency core — card score when present, else neutral base docked
        # for leverage/FCF.
        score_value = card10 if card10 is not None else max(0.0, min(10.0, 5.0 - leverage_penalty - fcf_penalty))
        _hstatus = "good" if score_value >= 6.5 else "critical" if score_value < 3.5 else "neutral"
        return {
            "score": {"value": round(score_value, 1), "status": _hstatus},
            "level": "moderate",
            "altman_z_score": 0.0,
            "altman_z_label": "Data unavailable",
            "additional_metric": "Leverage data unavailable"
            if debt_equity is None else _leverage_label(debt_equity),
            "additional_metric_status": "neutral",
            "fcf_note": "FCF data unavailable",
        }

    # Continuous Altman-Z base, piecewise-aligned to the published zone bands.
    # ONE boundary convention app-wide: Distress <= 1.8, Grey (1.8, 3.0], Safe > 3.0 —
    # the Health Check card's `_zscore_status`. This used `<`, so a Z of exactly 3.00 was
    # "Safe" in the report and "Grey" on the Financials tab for the same company (and
    # 1.80 "Grey" vs "Distress"). The base is continuous at both cut points (4.0 at 1.8,
    # 8.0 at 3.0), so moving the boundary moves no score — only the label and level.
    if altman_z <= 1.8:
        level, z_label = "critical", "Distress Zone (1.8 or below)"
        base = max(0.0, 1.0 + (altman_z / 1.8) * 3.0)        # 0..4
    elif altman_z < 2.4:
        level, z_label = "weak", "Grey Zone (1.8-3.0)"
        base = 4.0 + ((altman_z - 1.8) / 0.6) * 2.0          # 4..6
    elif altman_z <= 3.0:
        level, z_label = "moderate", "Grey Zone (1.8-3.0)"
        base = 6.0 + ((altman_z - 2.4) / 0.6) * 2.0          # 6..8
    else:
        level, z_label = "strong", "Safe Zone (Above 3.0)"
        base = 8.0 + min(2.0, (altman_z - 3.0) * 0.5)        # 8..10

    score_value = card10 if card10 is not None else max(0.0, min(10.0, base - leverage_penalty - fcf_penalty))
    status = (
        "good" if score_value >= 6.5
        else "critical" if score_value < 3.5
        else "neutral"
    )

    return {
        "score": {"value": round(score_value, 1), "status": status},
        "level": level,
        "altman_z_score": altman_z,
        "altman_z_label": z_label,
        "additional_metric": (
            "Leverage data unavailable" if debt_equity is None
            else _leverage_label(debt_equity)
        ),
        "additional_metric_status": level,
        "fcf_note": "Negative FCF" if fcf_negative else "Positive FCF",
    }


def _leverage_label(de: float) -> str:
    if de > 2.5:
        return "High Leverage"
    if de > 1.0:
        return "Moderate Leverage"
    return "Low Leverage"


def _build_revenue_vital(
    total_revenue: float,
    yoy_growth: Optional[float],
    top_segment: str,
    top_segment_growth: Optional[float],
    card_weighted: Optional[float] = None,
) -> Dict[str, Any]:
    growth = yoy_growth if yoy_growth is not None else 0.0
    if growth > 15:
        status = "good"
    elif growth < -15:
        status = "critical"
    elif growth < -5:
        status = "warning"
    elif growth >= 5:
        status = "good"
    else:
        status = "neutral"

    # The growth FACTOR score now comes from the Growth card's industry-relative
    # composite when present; the absolute `5 + growth/5` is the fallback.
    card10 = _card_weighted_to_score10(card_weighted)
    score: Optional[float] = (
        card10 if card10 is not None else max(1.0, min(10.0, 5.0 + growth / 5.0))
    )
    if card10 is None and yoy_growth is None:
        # A company with one annual report has no growth to judge: UNMEASURED, like every
        # other dimension, not a neutral 5 that hides the low-coverage note (2026-12-20).
        score, status = None, "unmeasured"
    return {
        "score": {"value": score, "status": status},
        "total_revenue": _format_revenue(total_revenue),
        "revenue_growth": growth,
        "top_segment": top_segment,
        "top_segment_growth": top_segment_growth if top_segment_growth is not None else 0.0,
    }


def _build_forecast_vital(
    revenue_cagr: Optional[float], eps_cagr: Optional[float]
) -> Dict[str, Any]:
    # No forward estimates at all → the dimension is UNMEASURED, not neutral.
    # Emit score.value=None so compute_quality_score renormalizes it out rather
    # than voting a 5.0 that drags the headline toward 50.
    measured = revenue_cagr is not None or eps_cagr is not None
    rev = revenue_cagr if revenue_cagr is not None else 0.0
    eps = eps_cagr if eps_cagr is not None else 0.0
    if not measured:
        status, outlook = "neutral", "No Forward Estimates"
    elif rev >= 15:
        status, outlook = "good", "Accelerating Growth"
    elif rev < 0:
        status, outlook = "warning", "Decelerating"
    else:
        status, outlook = "neutral", "Steady Growth"

    if measured:
        # Responsive 0-10 (was hard-coded 7.0): revenue CAGR drives the base,
        # EPS CAGR tilts it ±1. rev +40% → ~10, flat → 5, −30% → ~1.
        base = 5.0 + max(-30.0, min(40.0, rev)) / 8.0
        eps_tilt = max(-40.0, min(40.0, eps)) / 40.0
        score_value = round(max(0.0, min(10.0, base + eps_tilt)), 1)
    else:
        score_value = None

    return {
        "score": {"value": score_value, "status": status},
        "revenue_cagr": rev,
        "eps_cagr": eps,
        "guidance": "maintained",  # AI overrides with real management_guidance
        "outlook": outlook,
    }


# ── Capital Allocation · Earnings Track Record · Hidden Market Signals ──
# New Deep-Dive data blocks, all sourced from services the app already runs
# (reused, not rebuilt) so the report stays consistent with TickerDetailView.


def _points_reporting_shares(points: List[Any]) -> List[Tuple[Any, float]]:
    """``(point, count)`` for the points that REPORT a share count: positive, finite, and not
    the chart-only EPS estimate (`shares_estimated`, 2026-12-21) — the SoC summary's rule."""
    out: List[Tuple[Any, float]] = []
    for dp in points:
        if getattr(dp, "shares_estimated", None) is True:
            continue
        n = _num_or_none(getattr(dp, "shares_outstanding", None))
        if n is not None and n > 0:
            out.append((dp, n))
    return out


def _share_count_change_over(points: List[Any]) -> Tuple[float, bool]:
    """(change %, known) over `points` by the SoC summary's own rule: oldest → newest of the
    points that REPORT a share count; unknown (0.0, False) with fewer than two."""
    measured = [n for _, n in _points_reporting_shares(points)]
    if len(measured) < 2:
        return 0.0, False
    return round((measured[-1] - measured[0]) / measured[0] * 100, 2), True


def _share_count_window(points: List[Any]) -> Tuple[Optional[str], Optional[str]]:
    """(from, to) period labels of the window `_share_count_change_over` measures; (None,
    None) when the change is unknown."""
    measured = _points_reporting_shares(points)
    if len(measured) < 2:
        return None, None
    first, last = measured[0][0], measured[-1][0]
    return (
        str(getattr(first, "period", "") or "") or None,
        str(getattr(last, "period", "") or "") or None,
    )


def _trim_unmeasured_cash_tail(soc: SignalOfConfidenceResponse) -> Tuple[List[Any], List[Any]]:
    """(kept points, trimmed points) — now always (all points, []).

    The Signal of Confidence service itself trims a newest quarter whose cash-flow row has
    not landed (`signal_of_confidence_service._build_quarters`, the `unmeasured_tail`), so
    the NEWEST point that reaches the report always has a cash-flow row: a newest all-zero
    point is a MEASURED zero (a company that paused buybacks), never an unknown. An
    interior or leading-edge quarter with no row keeps its point (the share line) flagged
    `cash_flow_reported=False`, and that flag rides through `model_dump()` — it is not
    trimmed here. Trimming the tail again here dropped real quarters. Kept as a seam so
    `_build_capital_allocation_block` stays unchanged.
    """
    return list(soc.data_points or []), []


def _build_capital_allocation_block(
    soc: Optional[SignalOfConfidenceResponse],
) -> Optional[Dict[str, Any]]:
    """Compact capital-allocation block for the Insider & Management section.
    Reuses the Signal of Confidence service (same numbers as the Financials
    tab). None when unavailable → iOS hides the block.

    Two honesty rules on top of the service's numbers:
      * `share_count_change_known` rides along — False when fewer than two quarters report
        a share count, where `share_count_change` is a placeholder 0.0 (a non-Optional
        Double on shipped iOS), never a measured "flat";
      * a newest quarter whose cash-flow row has not landed (`cash_flow_row`) is trimmed
        (`_trim_unmeasured_cash_tail`) instead of shown as "Buybacks: $0"; the share-count
        change is then re-measured over the kept points, so the figure and its window
        (data_points' first → last period) always describe the same quarters.
    """
    if soc is None:
        return None
    s = soc.summary
    div = soc.dividend_info
    points, trimmed = _trim_unmeasured_cash_tail(soc)
    if trimmed:
        share_change, share_known = _share_count_change_over(points)
        change_from, change_to = (
            _share_count_window(points) if share_known else (None, None)
        )
        from app.services.signal_of_confidence_service import SignalOfConfidenceService

        if getattr(s, "yields_known", None) is False:
            buyback_status = SignalOfConfidenceService._buyback_verdict_without_yield(
                share_change if share_known else 0.0
            )
        else:
            buyback_status = SignalOfConfidenceService._classify_buyback(
                s.buyback_yield, share_change,
            )
        logger.warning(
            "[report-soc-cash-unmeasured] %s: newest quarter(s) %s have no cash-flow row "
            "yet — trimmed from the report's capital allocation (shown as unknown, not "
            "'$0'); share-count change re-measured over %d point(s): %s%% (known=%s)",
            getattr(soc, "symbol", "?"), ", ".join(str(getattr(p, "period", "?")) for p in trimmed),
            len(points), share_change, share_known,
        )
    else:
        share_change = s.share_count_change
        share_known = bool(getattr(s, "share_count_change_known", True))
        buyback_status = s.buyback_status
        change_from = getattr(s, "share_count_change_from", None) if share_known else None
        change_to = getattr(s, "share_count_change_to", None) if share_known else None
    return {
        # Read from the SUMMARY, which is always present. This used to fall back to a
        # hardcoded "Low" whenever `dividend_info` was None — i.e. for every company
        # that pays no dividend — so the report asserted weak buybacks for AMZN, BRK-B
        # and NFLX, three of the largest repurchasers on the market.
        "buyback_status": buyback_status,
        # "None", not "Fair". `div` is None only for a company that pays NO dividend, and
        # calling that "Fair" asserts a verdict on a payout that does not exist. Same class
        # of bug as the `buyback_status` fallback fixed directly above, and it was far
        # wider: `_build_dividend_info` used to gate on the per-payment history, which FMP
        # stopped licensing on 2026-09-03, so `div` was None for EVERY ticker and every
        # 20-credit report asserted a dividend verdict it had never computed.
        #
        # The wire type is a non-Optional Swift `String`, so this cannot be null without
        # crashing shipped builds; "None" is already the vocabulary that surface uses
        # (ReportInsiderSection renders it whenever the yield is zero).
        "dividend_status": (div.status if div else "None"),
        "dividend_yield": round(s.dividend_yield, 2),
        "buyback_yield": round(s.buyback_yield, 2),
        "total_yield": round(s.total_yield, 2),
        "share_count_change": round(share_change, 2),
        # False → `share_count_change` is the 0.0 placeholder, not a measurement: the
        # prompts, the PDF and iOS (which derives the same rule from data_points until
        # the response schema declares this key) render it as "not reported".
        "share_count_change_known": share_known,
        # False → the three yields are 0.0 placeholders: the amounts and the market cap could
        # not be put in one currency (2026-12-20). Readers print a dash.
        "yields_known": getattr(s, "yields_known", None),
        # What the amounts are in (2026-12-21): labelled, never converted. None (unknown or
        # mixed) → the app takes the revenue engine's code, else "$" ...
        "reporting_currency": getattr(soc, "reporting_currency", None),
        # ... unless the amounts are in two currencies (2026-12-22): the engine's code is then
        # the OLDER one, so the app and the PDF print no currency symbol at all, with a note.
        "currency_mixed": getattr(soc, "currency_mixed", None),
        # The window the change is measured over (reported counts only, 2026-12-21).
        "share_count_change_from": change_from,
        "share_count_change_to": change_to,
        # Forward the per-quarter series (already computed — no extra fetch) so
        # iOS can draw the compact dilution mini-chart and derive the share-count
        # window label. share_count_change is measured oldest→newest across these
        # points, so the chart makes the (up to ~2yr) window self-evident.
        "data_points": [dp.model_dump() for dp in points],
    }


def _build_capital_allocation_vital(
    soc: Optional[SignalOfConfidenceResponse],
) -> Optional[Dict[str, Any]]:
    """0-10 capital-allocation score (9th persona-scoring dimension):
    disciplined return of capital scores high. Total shareholder yield rewards;
    a shrinking share count (buybacks) rewards; dilution penalises. None when
    no data → the persona scorer renormalizes it out (no score deflation)."""
    if soc is None:
        return None
    s = soc.summary
    if getattr(s, "yields_known", None) is False:
        return None   # 0.0 placeholders, not "returns nothing" (2026-12-20)
    total_yield = (s.dividend_yield or 0.0) + (s.buyback_yield or 0.0)
    scc = s.share_count_change or 0.0  # negative = shrinking (good)
    scc_term = max(-3.0, min(3.0, scc * 0.3))
    score = max(0.0, min(10.0, 5.0 + min(4.0, total_yield * 0.5) - scc_term))
    status = "good" if score >= 6.5 else "critical" if score < 3.5 else "neutral"
    return {"score": {"value": round(score, 1), "status": status}}


def _attach_earnings_track_record(
    revenue_forecast: Dict[str, Any],
    earnings: Optional[EarningsResponse],
) -> None:
    """Add `earnings_track_record` (last ~10 REPORTED quarters' beat/miss vs
    estimate) + a `beat_summary` to the forecast dict. Safe no-op: emits an
    empty list + None summary when earnings are unavailable. The surprise is
    EPS-based (reported vs estimated EPS from `eps_quarters`)."""
    record: List[Dict[str, Any]] = []
    if earnings is not None:
        # KNOWN DIVERGENCE from the Financials tab (kept on purpose): a quarter whose
        # surprise is None is left out here even when it has a real estimate — a consensus
        # of exactly 0.00 (the service cannot divide by it) and a dropped-digit EPS
        # (`_screen_eps_digit_glitches`). TickerDetail still scores the first as a beat or
        # miss from the raw values, so the two "last N quarters" sets can differ by such a
        # quarter. The point cannot carry it: `surprise_percent` is a non-Optional Double on
        # shipped iOS builds, and a null would fail the whole report decode.
        reported = [
            q for q in (earnings.eps_quarters or [])
            if q.actual_value is not None and q.surprise_percent is not None
            # No COMPARABLE consensus (GAAP actual vs non-GAAP estimate, a different
            # source/currency, an implausible consensus): the estimate slot repeats the
            # actual, so there is no beat or miss to record. The service already nulls
            # the surprise; this is the explicit half of that contract.
            and getattr(q, "has_estimate", None) is not False
            and math.isfinite(q.surprise_percent)
        ]
        reported.sort(key=lambda q: q.fiscal_date or "")  # oldest → newest
        scored = [
            (q, r) for q in reported
            if (r := _track_record_result(q.actual_value, q.estimate_value)) is not None
        ]
        for q, result in scored[-10:]:
            record.append({
                "period": q.quarter,
                "surprise_percent": round(q.surprise_percent, 1),
                # Kept for shipped builds, which branch on `beat` alone: a MET quarter
                # is not a beat. The new build reads `result`.
                "beat": result == "beat",
                "result": result,
            })
    revenue_forecast["earnings_track_record"] = record
    if record:
        # A met quarter counts in N but not in X — it is neither a beat nor a miss
        # (it used to be counted as a miss and drawn as a red arrow over "+0.0%").
        beats = sum(1 for r in record if r["result"] == "beat")
        met = sum(1 for r in record if r["result"] == "met")
        summary = f"Beat {beats} of {len(record)}"
        if met:
            summary += f" · {met} met"
        revenue_forecast["beat_summary"] = summary
    else:
        revenue_forecast["beat_summary"] = None


def _track_record_result(
    actual: Optional[float], estimate: Optional[float],
) -> Optional[str]:
    """"beat" | "miss" | "met" from the RAW actual vs estimate — the same comparison the
    Financials tab's `EarningsQuarterData.result` makes. Never from `surprise_percent`:
    it is rounded (2 dp by the service, 1 dp here), so a 0.004% beat arrives as 0.0 and
    an exact match was indistinguishable from it. None when either side is unusable."""
    a = _num_or_none(actual)
    e = _num_or_none(estimate)
    if a is None or e is None:
        return None
    if a > e:
        return "beat"
    if a < e:
        return "miss"
    return "met"


def _build_short_interest_signal(
    si: Dict[str, Any], float_shares: Optional[float], *,
    outstanding: Optional[float] = None, company: Optional[float] = None,
) -> Dict[str, Any]:
    """Snapshot (+ up to 12-month FINRA series) for the short-interest signal. `% of float` is
    the one of Home and the stock page (`free_float.short_percent_of_float`), None without a
    usable float: a share of all the shares is never printed under that name."""
    shares_short = si.get("shares_short")
    pct = short_percent_of_float(si, float_shares, outstanding=outstanding, company=company)
    history: List[Dict[str, Any]] = []
    # Up to 24 biweekly FINRA settlement points ≈ 12 months (FINRA publishes
    # twice monthly). The integration already caps the series at rows[-24:].
    for p in (si.get("history") or [])[-24:]:
        if not isinstance(p, dict):
            continue
        history.append({
            "settlement_date": p.get("settlement_date"),
            "shares_short": p.get("shares_short"),
            "days_to_cover": p.get("days_to_cover"),
        })
    return {
        "percent_of_float": pct,
        "days_to_cover": si.get("short_ratio"),
        "shares_short": shares_short,
        "change_3m": si.get("short_change_3m"),
        "settlement_date": si.get("settlement_date"),
        "history": history,
    }


def _build_hidden_market_signals(
    holders: Optional[HoldersResponse],
    short_interest: Optional[Dict[str, Any]],
    float_shares: Optional[float],
    *,
    outstanding: Optional[float] = None,
    company: Optional[float] = None,
    congress_unavailable: bool = False,
    ticker: str = "",
) -> Optional[Dict[str, Any]]:
    """New "Hidden Market Signals" module: congressional trades (REUSED from
    `holders_response`, so the numbers match the Holders tab exactly) + short
    interest. `insight` is filled by the Stage-B narrative pass. Returns None
    when BOTH sub-signals are absent → iOS hides the whole module.

    `congress_unavailable` (the caller's `_congress_feed_lost`) travels on the wire as
    True when the feed could not be read, so an outage is never shown as "No congressional
    trades in the last 12 months" (2026-12-20). With trades present it means the list may
    be incomplete (one chamber failed). None = read fine."""
    congress: Optional[Dict[str, Any]] = None
    congress_lost = bool(congress_unavailable) or holders is None
    try:
        summ = (
            holders.recent_activities.congress_activities.summary
            if holders is not None else None
        )
        if summ is not None and (summ.num_buyers or summ.num_sellers):
            net = (summ.total_buys_in_millions or 0.0) - (
                summ.total_sells_in_millions or 0.0
            )
            # Per-trade detail (WHO traded). The `.activities` list is all-time;
            # filter it to the SAME window the summary above was computed over
            # and sort most-recent-first. Same objects the Holders → Congress tab
            # renders, so iOS reuses its CongressActivity row.
            #
            # The summary names the first day it counted (`window_start`, 2026-12-27), and the
            # rows are cut at THAT day, never at this report's own clock: the Holders payload
            # can be a day old, and two windows that differ at the left edge once rendered
            # "1 Buyer" as a pill directly above TWO purchase rows from two different members.
            # No `window_start` = a payload built before the field, whose totals counted whole
            # calendar months.
            from app.services.holders_service import (
                HoldersService,
                congress_window,
                in_congress_window,
            )

            acts = holders.recent_activities.congress_activities.activities or []
            window_start = getattr(summ, "window_start", None)
            if not window_start:
                oldest_month, oldest_year = HoldersService._generate_month_keys(12)[0].split("/")
                window_start = f"{oldest_year}-{oldest_month}-01"
            window_end = congress_window()[1]
            recent = sorted(
                [a for a in acts if in_congress_window(a.date, window_start, window_end)],
                key=lambda a: a.date or "",
                reverse=True,
            )
            congress = {
                "num_buyers": summ.num_buyers,
                "num_sellers": summ.num_sellers,
                "total_buys_in_millions": round(summ.total_buys_in_millions or 0.0, 2),
                "total_sells_in_millions": round(summ.total_sells_in_millions or 0.0, 2),
                # A direction only when the members and the dollars agree (2026-12-20):
                # 4 buyers / 6 sellers with $4.2M bought against $0.1M sold read "Net Buy"
                # over more sellers than buyers, on the strength of one disclosure band.
                "net_direction": (
                    "buy" if net > 0 and summ.num_buyers > summ.num_sellers
                    else "sell" if net < 0 and summ.num_sellers > summ.num_buyers
                    else "balanced"
                ),
                # Not the Holders label ("Totals: last 12 months"): the report lists only the
                # trades its totals count.
                "period": "Last 12 Months",
                "trades": [a.model_dump() for a in recent],
            }
    except Exception as e:
        logger.warning(
            "[report-hidden-signals] ticker=%s step=congress failed: %s: %s — shown as "
            "unavailable, not as no trades", ticker, type(e).__name__, e, exc_info=True,
        )
        congress = None
        congress_lost = True

    short: Optional[Dict[str, Any]] = None
    if short_interest:
        try:
            short = _build_short_interest_signal(
                short_interest, float_shares, outstanding=outstanding, company=company)
        except Exception as e:
            logger.warning(
                "[report-hidden-signals] ticker=%s step=short_interest failed: %s: %s",
                ticker, type(e).__name__, e, exc_info=True,
            )
            short = None

    if congress is None and short is None:
        return None
    return {
        "congress": congress,
        "short_interest": short,
        "insight": "",
        "congress_unavailable": True if congress_lost else None,
    }


def _build_wall_street_sections(
    analyst: Optional[AnalystAnalysisResponse],
    holders: Optional[HoldersResponse],
    current_price: float,
    fair_value: Optional[float],
    monthly_prices: List[Dict[str, Any]],
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Real wall-street sections from AnalystService + HoldersService.

    Returns (wall_street_vital, wall_street_consensus_partial). The
    consensus partial is missing only `wall_street_insight` (AI-written).
    """
    # ── Defaults if AnalystService is missing ─────────────────────────
    # `analyst_is_usable` rather than `is None`: an unlicensed or uncovered response is present
    # but carries only zero defaults, and reading them produces `consensus_rating="hold"` with
    # nobody covering the stock. Collapsing it to the missing case is what makes `analyst_signal`
    # below go False, which sends `ws_score_value` to None so `compute_quality_score`
    # renormalizes the dimension out instead of voting a neutral 5.0.
    if not analyst_is_usable(analyst):
        consensus_rating = "hold"
        target_price = 0.0
        low_target = 0.0
        high_target = 0.0
        upgrades = 0
        downgrades = 0
        maintains = 0
        strong_buy = buy = hold = sell = strong_sell = 0
    else:
        consensus_rating = _consensus_to_key(analyst.consensus)
        target_price = float(analyst.target_price or 0.0)
        low_target = float(analyst.price_target.low_price or 0.0)
        high_target = float(analyst.price_target.high_price or 0.0)
        upgrades = int(analyst.actions_summary.upgrades or 0)
        downgrades = int(analyst.actions_summary.downgrades or 0)
        maintains = int(analyst.actions_summary.maintains or 0)
        # Analyst rating distribution → Buy/Hold/Sell bar. Same grades source.
        strong_buy = buy = hold = sell = strong_sell = 0
        for d in (analyst.distributions or []):
            if d.label == "Strong Buy":
                strong_buy = int(d.count or 0)
            elif d.label == "Buy":
                buy = int(d.count or 0)
            elif d.label == "Hold":
                hold = int(d.count or 0)
            elif d.label == "Sell":
                sell = int(d.count or 0)
            elif d.label == "Strong Sell":
                strong_sell = int(d.count or 0)

    # ── Vital status & score — ANALYST sentiment only ────────────────
    # This dimension reflects ANALYST conviction (price targets + consensus
    # rating + 12-mo momentum), NOT the DCF fair-value upside — that belongs to
    # the valuation dimension, and borrowing it here would double-count the
    # same signal for personas that weight both. No analyst coverage at all
    # (no targets, no grades, no rating actions) → UNMEASURED: score.value=None
    # so compute_quality_score renormalizes it out instead of voting a neutral
    # 5.0 that drags the headline toward 50.
    analyst_signal = (
        target_price > 0
        or (strong_buy + buy + hold + sell + strong_sell) > 0
        or (upgrades + downgrades + maintains) > 0
    )
    # Target upside only when a REAL analyst price target exists (never the DCF).
    target_upside = (
        round(((target_price - current_price) / current_price) * 100, 1)
        if target_price > 0 and current_price > 0 else 0.0
    )
    if target_upside > 20:
        ws_status = "good"
    elif consensus_rating == "strong_sell":
        ws_status = "critical"
    elif consensus_rating == "sell":
        ws_status = "warning"
    else:
        ws_status = "neutral"

    # Responsive 0-10: analyst target upside drives the base, the consensus
    # rating nudges it, and 12-mo momentum (upgrades − downgrades) tilts ±1.5.
    _CONSENSUS_NUDGE = {
        "strong_buy": 1.0, "buy": 0.5, "hold": 0.0, "sell": -1.0, "strong_sell": -2.0,
    }
    if not analyst_signal:
        ws_score_value = None
    else:
        ws_base = 5.0 + max(-40.0, min(40.0, target_upside)) / 8.0
        ws_momentum = max(-1.5, min(1.5, (upgrades - downgrades) * 0.25))
        ws_score_value = round(max(0.0, min(10.0,
            ws_base + _CONSENSUS_NUDGE.get(consensus_rating, 0.0) + ws_momentum)), 1)

    wall_street_vital = {
        "score": {"value": ws_score_value, "status": ws_status},
        "consensus_rating": consensus_rating,
        "price_target": round(target_price if target_price > 0 else (fair_value or 0.0), 2),
        "current_price": round(current_price, 2),
        "upgrades": upgrades,
        "downgrades": downgrades,
    }

    # ── Hedge fund flow data: real institutional from HoldersService ─
    hf_price_data = [
        {"month": p["month"], "price": p["price"]}
        for p in monthly_prices
    ]
    # Pin the last (most recent) point to live `current_price` so the chart
    # line terminates exactly where the iOS `$<currentPrice>` badge sits —
    # otherwise the line ends at the prior month's close while the badge is
    # at currentPrice.y, leaving a visible gap. Preserves 12-point parity
    # with `hf_flow_data`.
    if hf_price_data and current_price > 0:
        hf_price_data[-1] = {
            "month": hf_price_data[-1]["month"],
            "price": round(current_price, 2),
        }
    hf_flow_data = _hedge_fund_flow_from_holders(holders, monthly_prices)

    # ── Valuation status uses DCF upside (model-implied), distinct ───
    # from analyst-implied target upside.
    if fair_value is None:
        val_status = "fair_value"
        discount_pct = 0.0
    else:
        if current_price <= 0:
            val_status = "fair_value"
            discount_pct = 0.0
        else:
            upside_pct = ((fair_value - current_price) / current_price) * 100
            if upside_pct >= 30:
                val_status = "deep_undervalued"
            elif upside_pct >= 10:
                val_status = "underpriced"
            elif upside_pct >= -10:
                val_status = "fair_value"
            else:
                val_status = "overpriced"
            discount_pct = round(
                ((fair_value - current_price) / max(fair_value, 1e-6)) * 100, 1
            )

    # Honest empty state: only emit analyst targets when FMP actually
    # returned a real consensus range. We previously fabricated Min/Avg/Max
    # as current × 0.85 / 1.0 / 1.3 (or fair_value) when analyst coverage was
    # missing, which surfaced invented numbers as if they were real Wall
    # Street targets. When absent, send null and let iOS render a "no analyst
    # coverage" state — mirroring `_hedge_fund_flow_from_holders`, which
    # returns honest zeros rather than synthetic noise.
    has_analyst_targets = (
        target_price > 0 and low_target > 0 and high_target > 0
    )

    consensus_partial = {
        "rating": consensus_rating,
        "current_price": round(current_price, 2),
        # `valuation_status` DEFAULTS to "fair_value" when there is no DCF at all
        # (a loss-maker, a failed fetch). Readers that narrate the lens need to
        # tell "measured, and at fair value" from "nothing measured" — the prompt
        # and the executive digest used to read the default as a verdict.
        "dcf_measured": fair_value is not None and current_price > 0,
        "target_price": round(target_price, 2) if has_analyst_targets else None,
        "low_target": round(low_target, 2) if has_analyst_targets else None,
        "high_target": round(high_target, 2) if has_analyst_targets else None,
        "valuation_status": val_status,
        "discount_percent": max(0.0, discount_pct),
        # AI "Insight" — big-picture synthesis across price targets, institutions,
        # and momentum. Filled by the Stage-B narrative pass in assemble_report.
        "wall_street_insight": None,
        # NAMING: these `hedge_fund_*` keys = FMP 13F institutional-ownership data;
        # the iOS UI labels it "Institutions" (SmartMoneyTab.hedgeFunds =
        # "Institutions"), not "Hedge Funds".
        "hedge_fund_price_data": hf_price_data,
        "hedge_fund_flow_data": hf_flow_data,
        # Pass the Holders quarterly smart-money payload through verbatim so
        # the report's Institutions chart + net-flow badge mirror the Holders
        # tab. Stored as a plain dict (the partial is persisted as JSON and
        # re-validated by TickerReportResponse.model_validate).
        "hedge_fund_smart_money": (
            holders.hedge_funds_data.model_dump()
            if holders is not None and holders.hedge_funds_data is not None
            else None
        ),
        "momentum_upgrades": upgrades,
        "momentum_downgrades": downgrades,
        "momentum_maintains": maintains,
        "analyst_strong_buy": strong_buy,
        "analyst_buy": buy,
        "analyst_hold": hold,
        "analyst_sell": sell,
        "analyst_strong_sell": strong_sell,
    }

    return wall_street_vital, consensus_partial


def _consensus_to_key(c: Optional[AnalystConsensus]) -> str:
    if c is None:
        return "hold"
    mapping = {
        AnalystConsensus.STRONG_BUY: "strong_buy",
        AnalystConsensus.BUY: "buy",
        AnalystConsensus.HOLD: "hold",
        AnalystConsensus.SELL: "sell",
        AnalystConsensus.STRONG_SELL: "strong_sell",
    }
    return mapping.get(c, "hold")


def _hedge_fund_flow_from_holders(
    holders: Optional[HoldersResponse],
    monthly_prices: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Map HoldersService hedge_funds_data quarterly flow → 12 monthly points.

    HoldersService returns up to 8 quarters with `buy_volume` /
    `sell_volume` in millions. We align them to the 12 monthly chart
    slots by spreading each quarter's volume across its 3 months
    proportional to that month's price position (so a quarter labeled
    Q1'25 contributes to Jan/Feb/Mar 2025 entries in the chart).

    When no real data is available, returns zero-volume points (NOT
    hash-derived synthetic noise) — the iOS chart renders empty bars,
    which honestly conveys missing data instead of a fake pattern.
    """
    if not monthly_prices:
        return []

    # Default: empty volume (honest placeholder when HoldersService missing)
    out: List[Dict[str, Any]] = [
        {"month": p["month"], "buy_volume": 0.0, "sell_volume": 0.0}
        for p in monthly_prices
    ]

    if holders is None or not holders.hedge_funds_data \
            or not holders.hedge_funds_data.flow_data:
        return out

    # Build (year, quarter) → (buy, sell) lookup from holders flow data.
    qtr_flow: Dict[Tuple[int, int], Tuple[float, float]] = {}
    for fp in holders.hedge_funds_data.flow_data:
        # HoldersService formats the label as "Q3\n'25"
        label = fp.month.strip()
        try:
            q_part, y_part = label.split("\n")
            quarter = int(q_part.replace("Q", "").strip())
            year = 2000 + int(y_part.replace("'", "").strip())
        except (ValueError, IndexError):
            continue
        qtr_flow[(year, quarter)] = (float(fp.buy_volume or 0.0), float(fp.sell_volume or 0.0))

    # Spread each quarter evenly across its 3 months in the chart.
    for i, p in enumerate(monthly_prices):
        try:
            mm, yyyy = p["month"].split("/")
            month_num = int(mm)
            year_num = int(yyyy)
        except (ValueError, KeyError):
            continue
        quarter = (month_num - 1) // 3 + 1
        flow = qtr_flow.get((year_num, quarter))
        if not flow:
            continue
        buy_v, sell_v = flow
        # Even split across the 3 months in the quarter so the bar
        # height per month makes sense visually.
        out[i]["buy_volume"] = round(buy_v / 3.0, 2)
        out[i]["sell_volume"] = round(sell_v / 3.0, 2)

    return out


# ── Saved-report live overlay (Wall Street Consensus only) ───────────


async def refresh_wall_street_consensus_block(
    ticker: str,
    persisted_block: Dict[str, Any],
) -> Dict[str, Any]:
    """Overlay live analyst + holders + price data onto a persisted
    `wall_street_consensus` block.

    Why: a research_reports row is an immutable snapshot taken at
    generation time. The WS Consensus block is purely numeric (analyst
    targets, hedge-fund flow, current price), so a saved report can
    drift from what `/stocks/{ticker}/analyst-analysis` and
    `/stocks/{ticker}/holders` are currently showing. This helper
    refreshes the live-derivable fields while preserving
    DCF-dependent fields (`valuation_status`, `discount_percent`) and
    the AI-written `wall_street_insight` from the persisted snapshot.

    Best-effort: on ANY failure (FMP outage, service down, missing
    quote, analyst service empty) we return the persisted block
    unchanged so the read path never breaks.

    Live-overwritten fields:
      * rating, current_price, target_price, low_target, high_target
      * hedge_fund_price_data, hedge_fund_flow_data, hedge_fund_smart_money
      * momentum_upgrades, momentum_downgrades, momentum_maintains

    Preserved-from-snapshot fields:
      * valuation_status, discount_percent (depend on the original
        report's DCF model — re-deriving without that fair_value
        would either need to re-run the DCF or fall back to a
        degraded sentinel)
      * wall_street_insight (AI-written prose from the original generation)
    """
    if not isinstance(persisted_block, dict):
        return persisted_block

    try:
        # Lazy imports — keep these services out of test paths that
        # don't exercise the WS overlay (matches the pattern at the
        # top of `collect`).
        from app.services.analyst_service import AnalystService
        from app.services.holders_service import HoldersService

        fmp = get_fmp_client()
        analyst_service = AnalystService()
        holders_service = HoldersService()

        quote, analyst, holders, historical = await asyncio.gather(
            price_source().get_quote(ticker),
            analyst_service.get_analysis(ticker),
            holders_service.get_holders(ticker),
            fmp.get_historical_prices(ticker),
            return_exceptions=True,
        )

        # Current price is mandatory — without it the chart pinning
        # at the end of `_build_wall_street_sections` would
        # short-circuit, and the iOS chart endpoint wouldn't land on
        # the pill we just refreshed.
        if isinstance(quote, Exception) or not isinstance(quote, dict):
            return persisted_block
        current_price = float(quote.get("price") or 0.0)
        if current_price <= 0:
            return persisted_block

        # Analyst data is what feeds the Low/High/Target fields the
        # user wants to match Analysis tab. If AnalystService failed,
        # the builder now emits null targets (no synthetic fallback) —
        # merging those would WIPE the persisted real numbers. Skip the
        # refresh in that case and keep the persisted block intact.
        analyst_obj = analyst if not isinstance(analyst, Exception) else None
        if analyst_obj is None:
            return persisted_block

        # Holders data feeds hedge_fund_price_data / hedge_fund_flow_data.
        # If absent, flow rows degrade to all-zero placeholders — also
        # strictly worse than persisted real data. Skip on failure.
        holders_obj = holders if not isinstance(holders, Exception) else None
        if holders_obj is None:
            return persisted_block

        historical_list = _hist_list(historical) if not isinstance(
            historical, Exception
        ) else []
        monthly_prices = _monthly_closes(historical_list, count=12)

        # `_build_wall_street_sections` returns (vital, consensus_partial).
        # fair_value=None is fine: with analyst_obj populated and real
        # targets present, the builder emits the live analyst numbers for
        # the analyst-derived fields. valuation_status / discount_percent
        # come out as sentinels from None, but we discard those and
        # keep the persisted block's values below.
        _, fresh_block = _build_wall_street_sections(
            analyst_obj, holders_obj, current_price, None, monthly_prices,
        )

        merged = dict(persisted_block)
        for k in (
            "rating", "current_price", "target_price", "low_target",
            "high_target", "hedge_fund_price_data", "hedge_fund_flow_data",
            "hedge_fund_smart_money",
            "momentum_upgrades", "momentum_downgrades", "momentum_maintains",
            "analyst_strong_buy", "analyst_buy", "analyst_hold",
            "analyst_sell", "analyst_strong_sell",
        ):
            if k in fresh_block:
                merged[k] = fresh_block[k]
        return merged
    except Exception as e:
        logger.warning(
            f"WS Consensus refresh failed for {ticker}: "
            f"{type(e).__name__}: {e} — serving persisted block as-is"
        )
        return persisted_block


async def patch_wall_street_consensus_live(
    payload: Dict[str, Any], ticker: str,
) -> Dict[str, Any]:
    """Return the saved report's payload UNCHANGED — saved/cached reports
    are frozen snapshots.

    Previously this live-overlaid the `wall_street_consensus` block with
    current analyst targets / price / momentum / hedge-fund flow on every
    read. That made an "old" report silently show today's numbers — and,
    when the live analyst fetch returned no targets, it replaced the
    report's REAL saved targets with ±15%/+30% estimates off the current
    price (the synthetic fallback in `_build_wall_street_sections`).

    Per product decision, a report must reflect the data from WHEN IT WAS
    GENERATED, so we no longer overlay live data. The implementation is
    retained in `refresh_wall_street_consensus_block` below in case we
    later want an opt-in "refresh, but never fall back to estimates" mode;
    it is simply no longer wired into the read paths.

    The one thing it DOES change: while settings.DCF_ENABLED is off, a stored
    `wall_street_consensus.caydex_fair_value` block is dropped from the served copy. Turning
    the switch off is the kill switch for the Caydex Fair Value Estimate, and reports generated
    while it was on must stop showing it too. The stored row itself is untouched.
    """
    return strip_caydex_if_disabled(payload)


def _format_earnings_yield(ey: Optional[float]) -> str:
    """Render earnings yield for a DeepDiveMetric.value cell."""
    if ey is None:
        return "N/A"
    return f"{ey:.2f}%"


# ── Fundamentals & Growth tap-to-expand history ──────────────────────────
# Each snapshot metric's display label carries a sector-context suffix
# ("Gross Margin (1.2x sector avg 35%)"), so we map label → stable history
# key by PREFIX. These prefixes are mutually non-overlapping.
_HISTORY_KEY_BY_LABEL_PREFIX: List[Tuple[str, str]] = [
    ("Gross Margin", "gross_margin"),
    ("Operating Margin", "operating_margin"),
    ("Net Margin", "net_margin"),
    ("Return on Equity", "roe"),
    ("Return on Assets", "roa"),
    ("Revenue Growth", "revenue_growth"),
    ("EPS Growth", "eps_growth"),
    ("Free Cash Flow Growth", "fcf_growth"),
    ("Operating Income Growth", "operating_income_growth"),
    ("P/FCF", "pfcf"),
    ("P/E", "pe"),
    ("P/B", "pb"),
    ("P/S", "ps"),
    ("EV/EBITDA", "ev_ebitda"),
    ("Earnings Yield", "earnings_yield"),
    ("Altman Z-Score", "altman_z"),
    ("Debt-to-Equity", "debt_to_equity"),
    ("Current Ratio", "current_ratio"),
    ("Interest Coverage", "interest_coverage"),
    ("Quick Ratio", "quick_ratio"),
]

# The past figures that are built on a market cap. Not the P/E and its yield: they are built on the
# earnings per share, like the card's own.
_HISTORY_ON_THE_CAP = frozenset({"pb", "ps", "pfcf", "ev_ebitda", "altman_z"})

# iOS chart axis/value formatting per key: "percent" → "42.1%",
# "x" → "35.8x", "score" → "12.5".
_HISTORY_UNITS: Dict[str, str] = {
    "gross_margin": "percent", "operating_margin": "percent",
    "net_margin": "percent", "roe": "percent", "roa": "percent",
    "revenue_growth": "percent", "eps_growth": "percent",
    "fcf_growth": "percent", "operating_income_growth": "percent",
    "earnings_yield": "percent",
    "pe": "x", "pb": "x", "ps": "x", "pfcf": "x", "ev_ebitda": "x",
    "debt_to_equity": "x", "current_ratio": "x", "quick_ratio": "x",
    "interest_coverage": "x",
    "altman_z": "score",
}

# history_key → sector_benchmarks `metric_name`, for the "*" (sector-compared)
# metrics read straight from the table. Growth rates and altman_z have no "*" and
# get no sector line (altman_z isn't in the table anyway); earnings_yield's line is
# DERIVED as 100 / the pe_ratio line (`_RECIPROCAL_SECTOR_LINE_BY_HISTORY_KEY`
# below), never read. Most names match; the valuation multiples carry a `_ratio`
# suffix in the benchmark table.
_SECTOR_METRIC_BY_HISTORY_KEY: Dict[str, str] = {
    "gross_margin": "gross_margin",
    "operating_margin": "operating_margin",
    "net_margin": "net_margin",
    "roe": "roe",
    "roa": "roa",
    "pe": "pe_ratio",
    "pb": "pb_ratio",
    "ps": "ps_ratio",
    "pfcf": "pfcf_ratio",
    "ev_ebitda": "ev_ebitda",
    "debt_to_equity": "debt_to_equity",
    "current_ratio": "current_ratio",
    "interest_coverage": "interest_coverage",
    "quick_ratio": "quick_ratio",
}
# history_key → the sector_benchmarks metric whose line it is the RECIPROCAL of. Earnings yield
# is sector-compared on the valuation card, and since Price-card payload v8 (owner decision
# 2026-10-09) that comparison is 1 / P/E against 1 / the P/E median. Its drill-down peer line is
# the same: 100 / the P/E line of the same period and peer group, never the STORED earnings_yield medians (net income ÷ market cap — a few percent off
# median 1/P/E where preferred dividends are common), which are no longer read. Withholding the
# P/E line withholds this one with it. (Odd peer counts: median(1/P/E) = 1/median(P/E) exactly.)
_RECIPROCAL_SECTOR_LINE_BY_HISTORY_KEY: Dict[str, str] = {
    "earnings_yield": "pe_ratio",
}
_SECTOR_HISTORY_METRIC_NAMES = sorted(set(_SECTOR_METRIC_BY_HISTORY_KEY.values()))


def _parse_history_label(label: str) -> Optional[Tuple[int, Optional[int]]]:
    """Parse a period label WE emit ("2024" or "Q1 '24") back to
    (year, quarter|None) — used to align the sector series to the company
    series. Also handles the sector table's space-less "Q1'24"."""
    s = (label or "").strip().upper().replace(" ", "")
    if s.startswith("Q") and "'" in s:
        try:
            qpart, ypart = s.split("'", 1)
            quarter = int(qpart[1:])
            yy = int(ypart)
            year = 2000 + yy if yy < 100 else yy
            return (year, quarter if 1 <= quarter <= 4 else None)
        except (ValueError, IndexError):
            return None
    try:
        return (int(s), None)
    except ValueError:
        return None


def _resolve_history_key(label: str) -> Optional[str]:
    """Map a snapshot metric label to its stable history key, or None."""
    for prefix, key in _HISTORY_KEY_BY_LABEL_PREFIX:
        if label.startswith(prefix):
            return key
    return None


def _history_period_id(
    rec: Any, quarterly: bool,
) -> Optional[Tuple[str, str, int, Optional[int], str]]:
    """Return (join_key, display_label, cal_year, quarter|None, sort_date), or None.

    - `join_key` / `cal_year` / `quarter` are CALENDAR-based: annual rows use
      `annual_benchmark_key` (the year of the period end minus 7 days; calendarYear /
      the date's year only when the date is unusable); quarterly rows use the CALENDAR
      quarter the
      period ends in (`calendar_quarter_key`, 1-7-day spill), the key of the stored
      'calendar_quarter' benchmark rows. This identity dedups the arrays, looks up
      the sector benchmark, and anchors same-quarter-prior-year growth.
    - `display_label` is FISCAL-year-based ("Q1 '26") so an off-calendar fiscal
      company (e.g. Oracle, FY ends May) reads chronologically monotonic — its
      fiscal Q1 (Aug) and the prior fiscal Q4 (May) share a calendar year, which
      would otherwise scramble the axis and look like missing quarters. Mirrors
      growth_service's use_fiscal_year-display / calendar-join split.
    - `sort_date` orders the series chronologically (calendar labels can't).
    - Guards non-dict rows (malformed FMP) → None. Quarter comes from FMP's
      `period` ("Q1".."Q4"), else the date month.
    """
    if not isinstance(rec, dict):
        return None
    date_str = rec.get("date") or ""
    raw_cal = rec.get("calendarYear")
    if raw_cal in (None, ""):
        raw_cal = date_str[:4] if len(date_str) >= 4 else None
    try:
        cal_year = int(raw_cal)
    except (TypeError, ValueError):
        return None

    # Fiscal year drives the DISPLAY label only (falls back to the calendar year).
    fy = rec.get("fiscalYear")
    try:
        disp_year = int(fy) if fy not in (None, "") else cal_year
    except (TypeError, ValueError):
        disp_year = cal_year

    if not quarterly:
        # JOIN on `annual_benchmark_key` (the year of the period end minus 7 days): the
        # key the producer stores annual peer rows under, and the one growth_service's
        # `_match_period`, profit_power_service and the moat scorer join on. The old
        # calendarYear / date[:4] key put a 52/53-week year ending Jan 1-7 (Cadence FY2025,
        # 2026-01-03) on the NEXT year's peer median, and gave FY2021 (2022-01-01) and
        # FY2022 (2022-12-31) one key. The display label stays on the fiscal year.
        join_key = annual_benchmark_key(rec)
        join_year = int(join_key) if join_key.isdigit() else cal_year
        # The DISPLAY year is the Growth card's (`annual_fiscal_year`, 2026-12-21): a fiscalYear
        # that only repeats a Jan 1-7 close's year, or a row with no fiscalYear ending Jan 1-7,
        # is the prior year — the raw field called Cadence's FY2025 "2026", and gave FY2021
        # (2022-01-01) and FY2022 (2022-12-31) one label, so one of the two was dropped.
        display_year = annual_fiscal_year(rec) or str(disp_year)
        return (str(join_year), display_year, join_year, None,
                date_str or str(join_year))

    quarter: Optional[int] = None
    period = rec.get("period")
    if isinstance(period, str):
        p = period.strip().upper()
        if p.startswith("Q") and p[1:].isdigit():
            quarter = int(p[1:])
    if quarter is None and len(date_str) >= 7:
        try:
            month = int(date_str[5:7])
            if 1 <= month <= 12:
                quarter = (month - 1) // 3 + 1
        except ValueError:
            quarter = None
    if quarter is not None and 1 <= quarter <= 4:
        # Display via the shared helper (single source for the "Q4 '26" form) on the
        # FISCAL quarter; the JOIN key is the CALENDAR quarter the period ends in
        # (`calendar_quarter_key`, 1-7-day spill), the key of the stored
        # 'calendar_quarter' benchmark rows (migration 184). The old key paired the
        # FISCAL quarter number with the end-date year, so Microsoft's fiscal Q1
        # (Jul-Sep) met its peers' Jan-Mar. Undated rows keep the old pairing.
        display = quarterly_period_label(
            {"period": f"Q{quarter}", "fiscalYear": disp_year}, use_fiscal_year=True
        )
        cal_key = calendar_quarter_key(date_str) if date_str else None
        join_year, join_q = cal_key if cal_key is not None else (cal_year, quarter)
        return (f"{join_year}-Q{join_q}", display,
                join_year, join_q, date_str or f"{join_year}-Q{join_q}")
    # Last resort: a per-row unique key (the date) so the row still charts;
    # YoY can't be computed for it (no derivable quarter), which is correct.
    return (date_str or f"{cal_year}-?",
            date_str[:7] if len(date_str) >= 7 else str(disp_year),
            cal_year, None, date_str or str(cal_year))


# P/FCF & EV/EBITDA above this are near-zero-denominator artefacts (FMP data
# errors / rounding), not real multiples — drop them so one bad year doesn't
# distort the chart. A genuine high-flyer rarely exceeds a few hundred ×.
_RECON_RATIO_CEIL = 1000.0


# Quarterly drill-down rows that divide ONE quarter's flow by a balance or a price, and the
# factor that puts them on a yearly scale (owner, 2026-11-14: "Annualize ×4"). FMP's quarterly
# returnOnEquity / returnOnAssets are one quarter's net income over the period-end equity /
# assets and its quarterly priceToSalesRatio is price over one quarter's sales, and the
# P/FCF and EV/EBITDA reconstructions below read quarterly flows: ORCL's Q4 '26 bars read ROE
# 10.1% / ROA 1.6% / P/S 37.2 / EV/EBITDA 86.9 against FY2026's 40.2% / 6.5% / 10.6 / 25.1 on
# the same 2026-05-31 balance sheet, and the card's 42.58% / 6.24% / 5.28 / 13.2. The peer
# quarterly line is built the same way (sector_benchmark_service reads the same FMP fields per
# quarter), so it is scaled by the same factor and every bar-vs-peer ratio is unchanged.
# NOT here: P/E (FMP annualizes quarterly EPS: Q4 '26 42.2 vs FY 41.78) and earnings yield
# (100 / that P/E); P/B, D/E, current / quick ratio (balance over balance); margins and
# interest coverage (flow over flow); growth (same quarter a year earlier).
_QUARTERS_PER_YEAR = 4.0
_QUARTERLY_ANNUALIZATION: Dict[str, float] = {
    "roe": _QUARTERS_PER_YEAR,             # flow ÷ balance → ×4
    "roa": _QUARTERS_PER_YEAR,
    "ps": 1.0 / _QUARTERS_PER_YEAR,        # price ÷ flow → ÷4
    "pfcf": 1.0 / _QUARTERS_PER_YEAR,
    "ev_ebitda": 1.0 / _QUARTERS_PER_YEAR,
}

# The same table for a row that covers SIX months (`_half_year_rows`): two periods a year.
_HALF_YEAR_ANNUALIZATION: Dict[str, float] = {
    key: factor / 2.0 if factor > 1.0 else factor * 2.0
    for key, factor in _QUARTERLY_ANNUALIZATION.items()
}


def _scaled(v: Optional[float], factor: Optional[float]) -> Optional[float]:
    """``v * factor`` when both are present; ``v`` unchanged when no factor applies."""
    if v is None or factor is None:
        return v
    return v * factor


def _hist_pfcf(
    km: Dict[str, Any], cf: Dict[str, Any], flow_scale: float = 1.0,
) -> Optional[float]:
    """P/FCF = market cap ÷ FCF. None for non-positive FCF or an artefact-grade
    multiple (near-zero FCF → astronomical ratio). Mirrors the reconstruction
    in sector_benchmark_service / valuation_snapshot_service. ``flow_scale`` annualizes a
    quarter's FCF (4.0) BEFORE the ceiling, so the ceiling judges the yearly multiple."""
    mcap = _safe_float(km, "marketCap")
    fcf = _safe_float(cf, "freeCashFlow") * flow_scale
    if mcap <= 0 or fcf <= 0:
        return None
    ratio = mcap / fcf
    return ratio if ratio <= _RECON_RATIO_CEIL else None


def _hist_ev_ebitda(
    km: Dict[str, Any], cf: Dict[str, Any], inc: Dict[str, Any],
    flow_scale: float = 1.0,
) -> Optional[float]:
    """EV/EBITDA with the same EBITDA fallback chain used elsewhere
    (inc.ebitda → operatingIncome + D&A). The fallback requires a POSITIVE
    operating income — otherwise a deep operating loss + heavy D&A can
    manufacture a fake positive EBITDA and a misleading multiple. Also drops
    artefact-grade multiples (near-zero EBITDA). ``flow_scale`` annualizes a quarter's
    EBITDA (4.0) BEFORE the ceiling, so the ceiling judges the yearly multiple."""
    ev = _safe_float(km, "enterpriseValue")
    if ev <= 0:
        return None
    ebitda = _safe_float(inc, "ebitda")
    if ebitda <= 0:
        op_income = _safe_float(inc, "operatingIncome")
        if op_income <= 0:
            return None
        d_and_a = (
            _safe_float(cf, "depreciationAndAmortization")
            or _safe_float(inc, "depreciationAndAmortization")
        )
        ebitda = op_income + d_and_a
    if ebitda <= 0:
        return None
    ratio = ev / (ebitda * flow_scale)
    return ratio if ratio <= _RECON_RATIO_CEIL else None


def _prev_calendar_quarter(year: int, quarter: int) -> Tuple[int, int]:
    """The calendar quarter before (year, quarter): Q1 2026 → Q4 2025."""
    return (year, quarter - 1) if quarter > 1 else (year - 1, 4)


def _ttm_income_at(
    idx_inc: Dict[str, Dict[str, Any]], year: int, quarter: Optional[int],
) -> Optional[Dict[str, float]]:
    """Trailing-four-quarter income totals ending at calendar quarter (year, quarter), or None.

    The four quarters are found by their calendar JOIN keys (`"{year}-Q{n}"`, the keys
    `_history_period_id` gives quarterly rows), so they are contiguous by construction: a
    missing quarter, a semi-annual filer (its halves land on every other calendar quarter)
    or a fiscal-year-end change that skips a key yields None instead of a sum over the
    wrong span. The sum itself is the Health Check's (`_sum_ttm_income`: four rows
    required, a field missing in any of them dropped), so the drill-down's quarterly Altman
    Z and the card's Z read the same flows.
    """
    if quarter is None or not 1 <= quarter <= 4:
        return None
    rows: List[Dict[str, Any]] = []
    y, q = year, quarter
    for _ in range(4):
        rec = idx_inc.get(f"{y}-Q{q}")
        if not isinstance(rec, dict):
            return None
        rows.append(rec)
        y, q = _prev_calendar_quarter(y, q)
    from app.services.health_check_service import _sum_ttm_income

    return _sum_ttm_income(rows) or None


# Days between two period ends of a half-year filer (`stock_overview_service`'s bounds), and the
# longest gap that is still a quarter.
_HALF_YEAR_ROW_GAP_DAYS = (150, 215)
_QUARTER_ROW_GAP_MAX_DAYS = 135


def _half_year_rows(sort_dates: List[str]) -> Set[int]:
    """Positions (oldest first) of the rows that cover SIX months although FMP serves them as
    quarters (BHP: 06-30 and 12-31 only). Annualizing one x4 doubled its ROE and halved its P/S
    (2026-12-20).

    Needs two half-year gaps in a row, because a quarterly filer with one missing quarter shows
    one ~182-day gap too. The first row of such a run stands three months after a quarterly row
    when the company just changed its reporting; it is then still a quarter. An undated row ends
    a run; with fewer than three rows nothing is judged."""
    days = [_iso_day(d) for d in sort_dates]
    gaps = [
        (b - a).days if a is not None and b is not None else None
        for a, b in zip(days, days[1:])
    ]
    low, high = _HALF_YEAR_ROW_GAP_DAYS
    half = [g is not None and low <= g <= high for g in gaps]
    rows: Set[int] = set()
    for i in range(len(half) - 1):
        if half[i] and half[i + 1]:
            rows.update((i + 1, i + 2))
            before = gaps[i - 1] if i > 0 else None
            if before is None or before > _QUARTER_ROW_GAP_MAX_DAYS:
                rows.add(i)
    return rows


def _period_caps_usable(profile: Any, statements: Any, key_metrics_ttm: Any) -> bool:
    """False when FMP's key-metrics caps are in neither the price's nor the statements' currency
    (INFY: files and trades in US dollars, caps in rupees, ~95x). Judged on the current pair of
    caps; True whenever it cannot be judged (2026-12-20)."""
    from app.utils.market_cap_currency import statement_currencies, trading_currency

    trading = trading_currency(profile)
    if trading is None or statement_currencies(statements) != {trading}:
        return True
    local = _finite_or_none(_first_dict_row(key_metrics_ttm).get("marketCap"))
    cap = _finite_or_none((profile or {}).get("mktCap") or (profile or {}).get("marketCap"))
    if not local or not cap or local <= 0 or cap <= 0:
        return True
    return 1 / 3 <= local / cap <= 3


def _fundamentals_history_for_period(
    income: List[Dict[str, Any]],
    balance: List[Dict[str, Any]],
    cash_flow: List[Dict[str, Any]],
    key_metrics: List[Dict[str, Any]],
    ratios: List[Dict[str, Any]],
    profile: Dict[str, Any],
    quarterly: bool,
    key_metrics_ttm: Any = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """Compute {history_key: [{period, value}, …]} oldest→newest for ONE
    granularity (annual or quarterly). Cross-array metrics are joined by a
    stable period KEY; everything is best-effort (missing input → null point).

    Robustness (hardened after the edge-case audit):
    - Non-dict rows are skipped (a malformed FMP element never crashes the join).
    - Each array is de-duped keeping the FIRST occurrence; under FMP's
      newest-first ordering that means a restatement wins over the stale
      original for the same period.
    - Periods are SORTED by (year, quarter) ascending, so output is
      oldest→newest regardless of the input order.
    - YoY growth compares against the SAME period one year earlier via a
      direct key lookup (year-1, same quarter) — NOT a positional offset — so
      a data gap can never pair a quarter with the wrong prior quarter; a
      genuinely missing prior period yields no growth point (correct)."""

    from app.services.growth_service import (
        _currency_changed, _ends_a_short_period, _period_end, _six_month_period_ends,
        _year_ago_row,
    )
    from app.services.profitability_snapshot_service import _equity_state

    def index(records: List[Dict[str, Any]]):
        idx: Dict[str, Dict[str, Any]] = {}
        meta: Dict[str, Tuple[int, Optional[int], str, str]] = {}
        for r in records:
            pid = _history_period_id(r, quarterly)
            if pid is None:
                continue
            key, label, cal_year, quarter, sort_date = pid
            if key not in idx:                      # keep-first → newest wins
                idx[key] = r
                meta[key] = (cal_year, quarter, label, sort_date)
        return idx, meta

    # One statement row per period end, the newest filing (`newest_filing_per_date`,
    # 2026-12-21): an amended statement listed after its original is the row the Growth card
    # reads — the keep-first index below read the original.
    idx_inc, meta_inc = index(newest_filing_per_date(income))
    idx_bal, _ = index(newest_filing_per_date(balance))
    idx_cf, _ = index(newest_filing_per_date(cash_flow))
    idx_km, _ = index(key_metrics)
    idx_rat, meta_rat = index(ratios)

    # income anchors growth; ratios is the fallback spine for valuation-only
    # tickers. Sort ascending by the period-end DATE → true chronological order
    # (calendar-year labels alone scramble off-calendar fiscal companies).
    spine_meta = meta_inc if meta_inc else meta_rat
    ordered = sorted(spine_meta.items(), key=lambda kv: kv[1][3] or "")

    # Two DISTINCT calendar join keys can collapse to the SAME fiscal display
    # label when a company changes its fiscal-year-end (two different calendar
    # quarters both read "Q4 '24" because they share fiscalYear). Duplicate
    # `period` labels would overlap bars and corrupt the categorical x-axis on
    # iOS (chartXScale(domain:)), and the sector overlay would bind the label to
    # only one key. Collapse to the chronologically-latest record per display
    # label (ordered is ascending by sort_date → a later entry wins), matching
    # _period_calendar_keys which keeps the newest under FMP's newest-first order.
    _by_label: Dict[str, Tuple[str, Tuple[int, Optional[int], str, str]]] = {}
    for _k, _m in ordered:
        _by_label[_m[2]] = (_k, _m)
    if len(_by_label) != len(ordered):
        logger.warning(
            "fundamentals history: collapsed %d duplicate display label(s) "
            "(fiscal-year-end change?) — kept newest per label",
            len(ordered) - len(_by_label),
        )
        ordered = sorted(_by_label.values(), key=lambda kv: kv[1][3] or "")

    out_series: Dict[str, List[Dict[str, Any]]] = {}

    def add(metric_key: str, label: str, value: Optional[float]) -> None:
        out_series.setdefault(metric_key, []).append(
            {"period": label, "value": round(value, 2) if value is not None else None}
        )

    # The year-ago row of a growth point is the Growth card's (growth_service
    # `_compute_growth_points`, 2026-12-21): the row whose period ENDED 350-385 days earlier
    # (quarterly: the same fiscal quarter label), one row per period end (the newest filing).
    # The old calendar-key lookup (`year - 1`) compared a full year with a fiscal-year-end
    # transition stub (a doubled "growth" the card shows as "—"). No comparison is made against
    # a short transition period, between a six-month and a three-month quarterly row, or across
    # a change of reporting currency — the card's nulls; such a period gets no growth point,
    # exactly like a period with no year-ago row at all.
    def _dated_rows(records: Any) -> List[Tuple[Any, Dict[str, Any]]]:
        return [
            (end, r) for r in newest_filing_per_date(records)
            if (end := _period_end(r)) is not None
        ]

    def _by_period(dated: List[Tuple[Any, Dict[str, Any]]]) -> Dict[str, List[Tuple[Any, Dict[str, Any]]]]:
        grouped: Dict[str, List[Tuple[Any, Dict[str, Any]]]] = {}
        for end, r in dated:
            grouped.setdefault(r.get("period") or "", []).append((end, r))
        return grouped

    inc_dated, cf_dated = _dated_rows(income), _dated_rows(cash_flow)
    inc_by_period, cf_by_period = _by_period(inc_dated), _by_period(cf_dated)
    inc_six = _six_month_period_ends([r for _, r in inc_dated]) if quarterly else set()
    cf_six = _six_month_period_ends([r for _, r in cf_dated]) if quarterly else set()

    def _comparable_year_ago(rec: Dict[str, Any], dated, by_period, six_ends) -> Optional[Dict[str, Any]]:
        end = _period_end(rec)
        if end is None:
            return None
        candidates = by_period.get(rec.get("period") or "", []) if quarterly else dated
        prev = _year_ago_row(rec, end, candidates)
        if prev is None:
            return None
        prev_end = _period_end(prev)
        if prev_end is not None:
            if not quarterly and _ends_a_short_period(prev_end, dated):
                return None
            if quarterly and (end in six_ends) != (prev_end in six_ends):
                return None
        if _currency_changed(rec, prev):
            return None
        return prev

    # A quarter's ROE / ROA / P/S / P/FCF / EV/EBITDA on a yearly scale
    # (`_QUARTERLY_ANNUALIZATION`); annual rows are already yearly.
    # A half-year row is doubled, not quadrupled (`_half_year_rows`). The peer line keeps x4: its
    # medians are built from single quarters.
    half_rows = _half_year_rows([m[3] for _, m in ordered]) if quarterly else set()
    if half_rows:
        logger.info(
            "fundamentals history: %d of %d quarterly row(s) cover half a year — annualized x2",
            len(half_rows), len(ordered),
        )
    # FMP's first version of a just-reported quarter can carry almost no cost of revenue; its
    # gross margin point is withheld until it is corrected.
    suspect_gross_day = suspect_newest_gross_margin_date(income) if quarterly else None
    caps_usable = _period_caps_usable(
        profile, _dict_rows(balance)[:1] + _dict_rows(cash_flow)[:1], key_metrics_ttm,
    )
    if not caps_usable:
        logger.warning(
            "[report-history-caps-foreign] %s: FMP's key-metrics market caps are not in the "
            "statements' currency — no P/FCF, EV/EBITDA or Altman Z history",
            (profile or {}).get("symbol") or "?",
        )

    for position, (key, (year, quarter, label, _sort_date)) in enumerate(ordered):
        q_scale: Dict[str, float] = {}
        q_flow = 1.0
        if quarterly:
            half = position in half_rows
            q_scale = _HALF_YEAR_ANNUALIZATION if half else _QUARTERLY_ANNUALIZATION
            q_flow = _QUARTERS_PER_YEAR / 2.0 if half else _QUARTERS_PER_YEAR
        inc, bal = idx_inc.get(key), idx_bal.get(key)
        cf, km, rat = idx_cf.get(key), idx_km.get(key), idx_rat.get(key)

        if rat is not None:
            # A period with no revenue has no margin: FMP's 0 (`revenue_backed_margin`) drew a
            # 0.0% bar for every year of a pre-revenue company under the card's "—" row, and
            # told the AI its margins were "0.0%→0.0% (flat)". None = no point for that period.
            rat_rps = _num_or_none(rat.get("revenuePerShare"))
            for _mkey, _field in (
                ("gross_margin", "grossProfitMargin"),
                ("operating_margin", "operatingProfitMargin"),
                ("net_margin", "netProfitMargin"),
            ):
                if (
                    _mkey == "gross_margin" and suspect_gross_day is not None
                    and inc is not None and inc.get("date") == suspect_gross_day
                ):
                    add(_mkey, label, None)
                    continue
                add(_mkey, label, _pct_or_none(
                    revenue_backed_margin(_num_or_none(rat.get(_field)), rat_rps)
                ))
            add("earnings_yield", label, _history_earnings_yield(rat.get("priceToEarningsRatio")))
            # Price multiples are undefined when non-positive → None (renders as
            # an "undefined" red 0-line marker, like P/FCF / EV/EBITDA — not a
            # misleading negative bar). D/E etc. below are NOT gated.
            add("pe", label, _positive_or_none(_num_or_none(rat.get("priceToEarningsRatio"))))
            add("pb", label, _positive_or_none(_num_or_none(rat.get("priceToBookRatio"))))
            add("ps", label, _scaled(
                _positive_or_none(_num_or_none(rat.get("priceToSalesRatio"))),
                q_scale.get("ps"),
            ))
            add("debt_to_equity", label, _num_or_none(rat.get("debtToEquityRatio")))
            # Current/Quick ratio are structurally >= 0 (assets & liabilities are
            # non-negative) → gate a negative as bad data (undefined marker).
            # Interest coverage is NOT gated — it can legitimately be negative
            # (operating loss → can't cover interest), which is meaningful.
            add("current_ratio", label, _positive_or_none(_num_or_none(rat.get("currentRatio"))))
            add("quick_ratio", label, _positive_or_none(_num_or_none(rat.get("quickRatio"))))
            # An exact 0 with no interest expense is "nothing to cover", not 0.0x.
            add("interest_coverage", label, _interest_coverage_reading(
                rat.get("interestCoverageRatio"), inc))

        if km is not None:
            # On negative (or zero) equity ROE's sign is wrong: CRWV's losses drew +208%, and
            # DELL's card reads "N/M" over -240% bars. D/E above stays ungated on purpose.
            no_roe = _equity_state(
                _num_or_none((rat or {}).get("debtToEquityRatio")),
                _num_or_none((bal or {}).get("totalStockholdersEquity")),
            ) is not None
            add("roe", label, None if no_roe else _pct_or_none(
                _scaled(_num_or_none(km.get("returnOnEquity")), q_scale.get("roe"))))
            add("roa", label, _pct_or_none(
                _scaled(_num_or_none(km.get("returnOnAssets")), q_scale.get("roa"))))
            if cf is not None:
                add("pfcf", label, (
                    _hist_pfcf(km, cf, flow_scale=q_flow) if caps_usable else None))
                if inc is not None:
                    add("ev_ebitda", label, (
                        _hist_ev_ebitda(km, cf, inc, flow_scale=q_flow) if caps_usable else None))

        if bal is not None and inc is not None:
            # Use this period's own market cap (from key_metrics) so the
            # historical Altman Z reflects the market value of equity AT THAT
            # period — not today's. Falls back to the current profile mktCap
            # when the period has no key_metrics row.
            _km_mcap = _num_or_none(km.get("marketCap")) if isinstance(km, dict) else None
            # Altman's EBIT/TA (weight 3.3) and Sales/TA (1.0) are ANNUAL flows. A quarter's
            # point used that ONE quarter's EBIT and revenue beside a full balance sheet, so
            # every quarterly bar read ~0.4 low: ORCL Q4 '26 2.11 vs FY2026 2.48 on the same
            # 2026-05-31 balance sheet, Q1 '27 1.29 under the card's 1.48 (2026-11-14, owner:
            # "TTM flows"). A quarter now sums the four quarters ending there, as the card's
            # Z does; fewer than four contiguous quarters is no point, never a low one.
            z_inc = _ttm_income_at(idx_inc, year, quarter) if quarterly else inc
            add("altman_z", label, (
                _altman_z([bal], [z_inc], profile, mkt_cap_override=_km_mcap,
                          key_metrics_ttm=key_metrics_ttm)
                if z_inc and caps_usable else None
            ))

        # YoY vs the year-ago row (the Growth card's rule — see `_comparable_year_ago`).
        inc_prev = (
            _comparable_year_ago(inc, inc_dated, inc_by_period, inc_six) if inc is not None else None
        )
        if inc is not None and inc_prev is not None:
            add("revenue_growth", label, _safe_pct_change(
                _num_or_none(inc.get("revenue")),
                _num_or_none(inc_prev.get("revenue"))))
            add("eps_growth", label, _safe_pct_change(
                _num_or_none(inc.get("epsDiluted")),
                _num_or_none(inc_prev.get("epsDiluted"))))
            add("operating_income_growth", label, _safe_pct_change(
                _num_or_none(inc.get("operatingIncome")),
                _num_or_none(inc_prev.get("operatingIncome"))))
        # Free cash flow through `free_cash_flow_reading` (the Growth card's FCF series): FMP
        # zero-fills a cash-flow row it does not have yet, and that 0 drew a -100% point. No
        # reading this period → no point (the card draws no bar); a blank year-ago base → an
        # undefined (None) point, like any zero base.
        fcf_now = (
            free_cash_flow_reading(_num_or_none(cf.get("freeCashFlow"))) if cf is not None else None
        )
        if fcf_now is not None:
            cf_prev = _comparable_year_ago(cf, cf_dated, cf_by_period, cf_six)
            if cf_prev is not None:
                add("fcf_growth", label, _safe_pct_change(
                    fcf_now, free_cash_flow_reading(_num_or_none(cf_prev.get("freeCashFlow")))))

    return out_series


def _has_history_value(points: List[Dict[str, Any]]) -> bool:
    return any(pt.get("value") is not None for pt in points)


def _sector_period_map(
    metric_dict: Dict[str, Any],
) -> Dict[Tuple[int, Optional[int]], float]:
    """{period_label: value} (from sector_benchmarks) → {(year, quarter): value}."""
    out: Dict[Tuple[int, Optional[int]], float] = {}
    for label, value in (metric_dict or {}).items():
        key = _parse_history_label(label)
        num = _num_or_none(value)
        if key is not None and num is not None:
            out[key] = num
    return out


def _period_calendar_keys(
    income: List[Dict[str, Any]],
    ratios: List[Dict[str, Any]],
    quarterly: bool,
) -> Dict[str, Tuple[int, Optional[int]]]:
    """Map each company DISPLAY label (fiscal, e.g. "Q1 '26") → its CALENDAR
    (cal_year, quarter) key. The company series is labelled by fiscal year but
    the sector benchmark is keyed by calendar — so the overlay must join on the
    calendar key, not by re-parsing the (fiscal) display label."""
    out: Dict[str, Tuple[int, Optional[int]]] = {}
    spine = income if income else ratios
    if not isinstance(spine, list):
        return out
    for r in spine:
        pid = _history_period_id(r, quarterly)
        if pid is None:
            continue
        _join, display_label, cal_year, quarter, _date = pid
        out.setdefault(display_label, (cal_year, quarter))
    return out


def _aligned_sector_series(
    company_points: List[Dict[str, Any]],
    label_to_calkey: Dict[str, Tuple[int, Optional[int]]],
    sector_map: Dict[Tuple[int, Optional[int]], float],
    to_percent: bool,
) -> Tuple[List[Dict[str, Any]], bool]:
    """Build a sector series that shares the COMPANY series' (fiscal) period
    labels — so the chart's LineMark aligns to the BarMark x categories — but
    looks the sector value up by the CALENDAR key (`label_to_calkey`). `to_percent`
    ×100 for percent-unit metrics (the benchmark stores margins/ROE/ROA as
    fractions). Returns (series, has_any_real_value)."""
    series: List[Dict[str, Any]] = []
    has_value = False
    for pt in company_points:
        ck = label_to_calkey.get(pt.get("period", ""))
        v = sector_map.get(ck) if ck is not None else None
        if v is not None:
            v = round(v * 100, 2) if to_percent else round(v, 2)
            has_value = True
        series.append({"period": pt.get("period"), "value": v})
    return series, has_value


def _build_fundamentals_history(out: "CollectedTickerData") -> Dict[str, Dict[str, Any]]:
    """Compact per-metric history for the 4 Fundamentals & Growth cards.

    Returns {history_key: {"unit", "annual": [...], "quarterly": [...]}}.
    Annual uses the (now 10y) statement arrays on `out`; quarterly uses the
    TRANSIENT `*_q` attrs fetched in _fetch_all. Best-effort: a key with no
    real datapoint in either granularity is dropped entirely (so iOS leaves
    that metric row un-charted). Never raises — a bad ticker degrades to {}.

    The two granularities are computed under SEPARATE guards so a failure in
    one (e.g. a malformed quarterly array) can't take down the other.
    """
    profile = out.profile or {}

    def _safe(label: str, fn) -> Dict[str, List[Dict[str, Any]]]:
        try:
            return fn()
        except Exception as exc:  # never block a report on a history glitch
            logger.warning(
                "fundamentals %s history failed for %s: %s: %s",
                label, getattr(out, "ticker", "?"), type(exc).__name__, exc,
            )
            return {}

    km_ttm = getattr(out, "focal_km_ttm", None) or {}
    annual = _safe("annual", lambda: _fundamentals_history_for_period(
        out.income or [], out.balance or [], out.cash_flow or [],
        out.key_metrics or [], out.ratios or [], profile, quarterly=False,
        key_metrics_ttm=km_ttm,
    ))
    quarterly = _safe("quarterly", lambda: _fundamentals_history_for_period(
        getattr(out, "income_q", []) or [],
        getattr(out, "balance_q", []) or [],
        getattr(out, "cash_flow_q", []) or [],
        getattr(out, "key_metrics_q", []) or [],
        getattr(out, "ratios_q", []) or [],
        profile, quarterly=True, key_metrics_ttm=km_ttm,
    ))

    # Where FMP converted a foreign company's shares twice, its past caps are off as well, and not
    # always by as much (RERE: 242M, then 362M for 220M shares). Beside today's repaired multiples
    # they would show a jump that never was, so those years are left out (2027-01-01). Every other
    # company's stand: FMP builds them on the statement's own count, not on the one it has wrong today
    # (BeOne's of 2022 and 2024 are its US closing price times that count, to the last digit).
    left_out = _HISTORY_ON_THE_CAP if getattr(out, "past_caps_off", False) else frozenset()
    if left_out:
        logger.info("[report-history-count-off] %s: FMP's past share counts are wrong too — no history "
                    "of %s", getattr(out, "ticker", "?"), ", ".join(sorted(left_out)))

    result: Dict[str, Dict[str, Any]] = {}
    for key in {k for _, k in _HISTORY_KEY_BY_LABEL_PREFIX} - left_out:
        a = annual.get(key, [])
        q = quarterly.get(key, [])
        if not _has_history_value(a) and not _has_history_value(q):
            continue
        result[key] = {
            "unit": _HISTORY_UNITS.get(key, "x"),
            "annual": a,
            "quarterly": q,
        }

    # ── Sector-average line (the "*" metrics) ─────────────────────────────
    # Align the pre-computed sector medians to the company's period labels so
    # iOS can overlay a dashed line on the bars. Best-effort: missing/sparse
    # benchmark data → no (or partial) sector series, never an error.
    bench = out.sector_benchmark_history if isinstance(getattr(out, "sector_benchmark_history", None), dict) else {}
    annual_bench = bench.get("annual") or {}
    quarterly_bench = bench.get("quarterly") or {}
    # Each line's peer group; absent on a collection cached before 2026-10-07.
    bench_levels = bench.get("levels") if isinstance(bench.get("levels"), dict) else {}
    annual_levels = bench_levels.get("annual") if isinstance(bench_levels.get("annual"), dict) else {}
    quarterly_levels = (
        bench_levels.get("quarterly") if isinstance(bench_levels.get("quarterly"), dict) else {}
    )
    # fiscal-label → calendar-key, so the (calendar-keyed) sector benchmark can
    # be joined onto the (fiscal-labelled) company series.
    ann_keys = _period_calendar_keys(out.income or [], out.ratios or [], quarterly=False)
    qtr_keys = _period_calendar_keys(
        getattr(out, "income_q", []) or [], getattr(out, "ratios_q", []) or [], quarterly=True)
    for key, payload in result.items():
        reciprocal_of = _RECIPROCAL_SECTOR_LINE_BY_HISTORY_KEY.get(key)
        sector_name = reciprocal_of or _SECTOR_METRIC_BY_HISTORY_KEY.get(key)
        if not sector_name:
            continue  # non-"*" metric → no sector line
        to_percent = _HISTORY_UNITS.get(key) == "percent"

        def _peer_map(bench_by_metric: Dict[str, Any]) -> Dict[Tuple[int, Optional[int]], float]:
            medians = _sector_period_map(bench_by_metric.get(sector_name, {}))
            return _reciprocal_peer_map(medians) if reciprocal_of else medians

        sa, sa_has = _aligned_sector_series(
            payload["annual"], ann_keys, _peer_map(annual_bench), to_percent)
        # The quarterly peer medians are one-quarter figures exactly like the company's
        # (`_QUARTERLY_ANNUALIZATION`): the same factor puts them on the yearly scale, and a
        # median scales with its members, so bar-vs-peer is unchanged.
        q_factor = _QUARTERLY_ANNUALIZATION.get(key)
        q_peer = _peer_map(quarterly_bench)
        if q_factor is not None:
            q_peer = {k: v * q_factor for k, v in q_peer.items() if v is not None}
        sq, sq_has = _aligned_sector_series(
            payload["quarterly"], qtr_keys, q_peer, to_percent)
        if sa_has:
            payload["sector_annual"] = sa
            if annual_levels.get(sector_name) in ("industry", "sector"):
                payload["sector_annual_level"] = annual_levels[sector_name]
        if sq_has:
            payload["sector_quarterly"] = sq
            if quarterly_levels.get(sector_name) in ("industry", "sector"):
                payload["sector_quarterly_level"] = quarterly_levels[sector_name]

    return result


_GROWTH_ROW_VALUE_RE = re.compile(r"[+-]?\d[\d,]*(?:\.\d+)?%")


def _growth_row_values(metrics: Any) -> Dict[str, float]:
    """{metric_key: percentage} for the Growth rows that print one ("+3.3%"); "N/M" and "—"
    print none."""
    values: Dict[str, float] = {}
    for m in metrics or []:
        key, text = getattr(m, "metric_key", None), getattr(m, "value", None)
        if key and isinstance(text, str) and _GROWTH_ROW_VALUE_RE.fullmatch(text.strip()):
            values[key] = float(text.strip().rstrip("%").replace(",", ""))
    return values


def _current_comparison(m: Any, rows: Any) -> Dict[str, Any]:
    """The drill-down's second legend line for one card row (owner decisions 2026-11-13):
    ``current_value`` / ``current_peer_median`` / ``current_score`` / ``current_period``,
    from the row's own `numeric_value` / `peer_median` / `score` / `period_label` — the
    comparison the card itself printed and scored, so the line can never disagree with the
    card.

    - The numbers are emitted only when finite (a NaN would 500 the report and cannot be
      stored in jsonb).
    - ``current_score`` is the row's own score (an int, never a bool) whenever the line has
      a number at all — a value, a median, or both: a Growth row whose year has no peer
      figure yet ("FY2026 34.33% · Industry not out yet") is still coloured as the card
      judged it. EXCEPT Earnings Yield, unscored by design: it takes the P/E row's score,
      and only beside a median — its median is 1 / the P/E row's usable median and its value
      1 / the displayed P/E, so the P/E bands judge exactly that pair (cheap P/E = high
      yield = good), and nothing else.
    - ``current_period`` ("FY2026") names the CLOSED period the row's figure covers, whenever
      the row has a `period_label`: a Growth row (its value is a fiscal year's YoY), or a
      Price row shown on a LAST-FISCAL-YEAR basis (a P/FCF or EV/EBITDA reconstruction, which
      carries no value or median — the period alone stops the sheet calling it TTM). A row
      without it is a TTM / current row and keeps its "Current (TTM)" wording.

    A snapshot cached before these fields existed yields nothing — period line only."""
    out: Dict[str, Any] = {}
    value = _finite_or_none(getattr(m, "numeric_value", None))
    if value is not None:
        out["current_value"] = value
    median = _finite_or_none(getattr(m, "peer_median", None))
    if median is not None:
        out["current_peer_median"] = median
    period = getattr(m, "period_label", None)
    if isinstance(period, str) and period.strip():
        out["current_period"] = period.strip()
    if value is None and median is None:
        return out
    score = getattr(m, "score", None)
    if getattr(m, "metric_key", None) == "earnings_yield":
        pe_row = next(
            (r for r in (rows or []) if getattr(r, "metric_key", None) == "pe"), None)
        score = (
            getattr(pe_row, "score", None)
            if (pe_row is not None and median is not None) else None
        )
    if isinstance(score, int) and not isinstance(score, bool):
        out["current_score"] = score
    return out


def _snapshot_to_card(
    title: str,
    snap: Optional[SnapshotItemResponse],
    extra_metrics: Optional[List[Dict[str, Any]]] = None,
    history_lookup: Optional[Dict[str, Dict[str, Any]]] = None,
    peer_group_level: Optional[str] = None,
    *,
    non_lender_member: bool = False,
    listed_non_lender: bool = False,
    per_row_peers: bool = False,
    negative_level_metrics: Iterable[str] = (),
) -> Dict[str, Any]:
    """Map a SnapshotItemResponse onto a FundamentalMetricCardResponse dict.

    `peer_group_level` ("industry"/"sector"/None) is the ticker-wide peer group
    the card's benchmark comparisons use — it labels the "vs industry/sector"
    footnote + drill-down legend.

    `non_lender_member` (2026-10-09, NET-4): the company is a listed non-lender member of a
    mixed industry (pass 2's verdict), compared with no peer group on ANY card, so every
    card's verdict is peer-free (`peer_compared=False`). Everyone else keeps the Health-only
    rule below — except a ticker on the curated list that its own income VETOED as a lender
    (`listed_non_lender` without `non_lender_member`): the surfaces judged it differently
    (the list alone where no quarters are read, the quarters elsewhere), so each card's
    verdict reads its own rows, peer-free when none printed a median.

    `per_row_peers` (the Financial Services rule, 2026-10-20: own industry from 10
    companies, else no peer): rows of one card can be judged differently — a Data & Stock
    Exchanges P/E on its absolute bands beside a P/B against the industry — so every card
    reads its own rows (Growth: whether any row drew a peer line), and a "{peer}" phrase is
    peer-free for each row that printed no median ("Low P/E", never "Cheaper Than Industry").

    `negative_level_metrics` (2026-12-20): the rows whose own figure is still below zero, so a
    strong growth rate reads "Losses Narrowing", never "Surging Earnings".

    Honest fallback when the snapshot is missing: star_rating=0, empty
    metrics, quality_label="Data unavailable" — Pydantic still validates
    and the iOS card simply shows the unavailable state.
    """
    if snap is None:
        metrics = list(extra_metrics or [])
        return {
            "title": title,
            "star_rating": 0,
            "metrics": metrics,
            "quality_label": "Data unavailable",
            "quality_sentiment": "neutral",
            "peer_group_level": peer_group_level,
        }

    metrics: List[Dict[str, Any]] = []
    for m in snap.metrics:
        md: Dict[str, Any] = {"label": m.name, "value": m.value, "trend": None}
        if getattr(m, "peer_level", None) in ("industry", "sector"):
            md["peer_level"] = m.peer_level   # for the model prompts' peer wording
        # Attach tap-to-expand history when we have a series for this metric. Never on a row
        # `score_excluded_rows` shows as "N/M": the history would print the multiple.
        hk = None if (
            m.value == "N/M" and getattr(m, "metric_key", None) in SCORE_EXCLUDED_ROWS
        ) else _resolve_history_key(m.name)
        h = history_lookup.get(hk) if (hk and history_lookup) else None
        if h is not None:
            md["history_key"] = hk
            md["history_unit"] = h.get("unit")
            md["annual_history"] = h.get("annual") or []
            md["quarterly_history"] = h.get("quarterly") or []
            # Sector-average overlay (present only for the "*" metrics that
            # have benchmark coverage; aligned to the company period labels).
            if h.get("sector_annual"):
                md["sector_annual_history"] = h["sector_annual"]
                if h.get("sector_annual_level"):
                    md["sector_annual_level"] = h["sector_annual_level"]
            if h.get("sector_quarterly"):
                md["sector_quarterly_history"] = h["sector_quarterly"]
                if h.get("sector_quarterly_level"):
                    md["sector_quarterly_level"] = h["sector_quarterly_level"]
            md.update(_current_comparison(m, snap.metrics))
        metrics.append(md)
    if extra_metrics:
        metrics.extend(extra_metrics)
    # Deterministic verdict comment + footer sentiment, derived from the per-metric
    # sector-relative scores (no AI). Replaces the old Stage-B Gemini label job, so
    # the comment always matches the data, the star rating, and the chart bands.
    from app.services.agents.card_verdict import generate_card_verdict
    # A Health card none of whose rows printed a peer median compared nothing with peers
    # (a listed non-lender member: Altman Z omitted, every kept row on absolute bands; or a
    # failed benchmark lookup), so its verdict names no peer group even though the
    # ticker-wide `peer_group_level` says "industry". `peer_level` is set on a snapshot
    # row exactly when its name prints a median (`SnapshotMetricResponse`).
    # A listed non-lender member compared nothing with peers on ANY card (2026-10-09); a
    # listed ticker vetoed as a lender is judged card by card from its rows.
    rows_compared = any(
        getattr(m, "peer_level", None) in ("industry", "sector") for m in snap.metrics
    )
    peer_free_metrics: Optional[set] = None
    if non_lender_member is True:
        peer_compared = False
    elif per_row_peers and title == "Growth":
        # Growth rows carry no `peer_level` (their names print no median); the card
        # compared something exactly when a row drew a peer line.
        peer_compared = any(md.get("sector_annual_history") for md in metrics)
    elif listed_non_lender is True or title == "Health" or per_row_peers:
        peer_compared = rows_compared
    else:
        peer_compared = True
    if per_row_peers:
        peer_free_metrics = {
            m.metric_key for m in snap.metrics
            if m.metric_key and getattr(m, "peer_level", None) not in ("industry", "sector")
        }
    label, sentiment = generate_card_verdict(
        title,
        int(snap.rating or 0),
        peer_group_level,
        [(m.metric_key, m.score) for m in snap.metrics],
        peer_compared=peer_compared,
        peer_free_metrics=peer_free_metrics,
        row_values=_growth_row_values(snap.metrics),
        negative_level_metrics=frozenset(negative_level_metrics),
    )
    return {
        "title": title,
        "star_rating": int(snap.rating or 0),
        "metrics": metrics,
        "quality_label": label,
        "quality_sentiment": sentiment,
        "peer_group_level": peer_group_level,
    }


def _growth_rows_at_a_loss(out: Any) -> frozenset:
    """The Growth rows whose own figure is still negative (`card_verdict.growth_rows_at_a_loss`),
    from this collection's annual statements. Empty without a Growth card."""
    snap = getattr(out, "snap_growth", None)
    if snap is None:
        return frozenset()
    from app.services.agents.card_verdict import growth_rows_at_a_loss

    return growth_rows_at_a_loss(
        getattr(snap, "metrics", None), getattr(out, "income", None),
        getattr(out, "cash_flow", None),
    )


def _build_fundamental_metrics_from_snapshots(
    profitability: Optional[SnapshotItemResponse],
    growth: Optional[SnapshotItemResponse],
    valuation: Optional[SnapshotItemResponse],
    health: Optional[SnapshotItemResponse],
    history_lookup: Optional[Dict[str, Dict[str, Any]]] = None,
    peer_group_level: Optional[str] = None,
    *,
    non_lender_member: bool = False,
    listed_non_lender: bool = False,
    per_row_peers: bool = False,
    growth_at_a_loss: Iterable[str] = (),
) -> List[Dict[str, Any]]:
    """Build the 4 fundamental cards from the same snapshot services
    TickerDetailView's Financials tab uses, so the values match exactly.

    Order matches the existing iOS card order: Profitability, Growth,
    Valuation, Health. Earnings Yield is part of the Valuation snapshot
    itself (with sector context), so no `extra_metrics` is needed.

    `peer_group_level` ("industry"/"sector") is uniform per ticker (the industry
    either has benchmark rows or it doesn't), so the same value labels all 4 cards.
    `non_lender_member` makes all four verdicts peer-free; `listed_non_lender` (a listed
    ticker vetoed as a lender) makes each verdict read its own rows (`_snapshot_to_card`);
    so does `per_row_peers` (a Financial Services company with an industry, 2026-10-20).
    """
    kwargs = dict(
        history_lookup=history_lookup, peer_group_level=peer_group_level,
        non_lender_member=non_lender_member, listed_non_lender=listed_non_lender,
        per_row_peers=per_row_peers,
    )
    return [
        _snapshot_to_card("Profitability", profitability, **kwargs),
        _snapshot_to_card(
            "Growth", growth, negative_level_metrics=growth_at_a_loss, **kwargs,
        ),
        _snapshot_to_card("Valuation", valuation, **kwargs),
        _snapshot_to_card("Health", health, **kwargs),
    ]


def _overall_assessment_from_cards(
    cards: List[Dict[str, Any]], ai_text: Optional[str],
) -> Dict[str, Any]:
    """Recompute the four numeric fields from the deterministic cards.

    text comes from AI/Stage B narrative when present, otherwise an
    honest sentinel. The numerics are always recomputed so they can't
    contradict the per-card star ratings.
    """
    ratings = [int(c.get("star_rating") or 0) for c in cards]
    valid = [r for r in ratings if r > 0]
    avg = round(sum(valid) / len(valid), 1) if valid else 0.0
    strong = sum(1 for r in ratings if r >= 4)
    weak = sum(1 for r in ratings if 0 < r <= 2)
    return {
        "text": ai_text or "Data unavailable for this ticker.",
        "average_rating": avg,
        "strong_count": strong,
        "weak_count": weak,
    }


# ── Revenue Engine: segment selection (parity with the Financials tab) ──────────────
#
# The report used to take the breakdown's segments and divide by their own SUM, label the
# panel "FY {today's year}", pair every segment with `segments_raw[1]` whatever year the
# breakdown used, and — whenever the breakdown held only its Total Revenue placeholder —
# fall back to the RAW segmentation with no reconciliation at all. So INTC's report said
# "Total Revenue $70.5B, Client Computing 46%" (the tab: $52.9B and 61% with a −33%
# eliminations line), Ford's said "Ford Credit 100% of total" against $185B of revenue,
# and a thin newest year paired a year with itself ("Stable +0.0%" on every segment).

_OTHER_SEGMENT_NAME = "Other"
_UNALLOCATED_SEGMENT_NAME = "Unallocated"
_TOTAL_REVENUE_PLACEHOLDER = "Total Revenue"
# The breakdown's "Other" is the sum of the filer's small segments; rebuilding its prior
# year needs the SAME members, so the raw record must reproduce that sum this closely.
_OTHER_COMPOSITION_TOLERANCE = 0.01


def _finite_positive(v: Any) -> Optional[float]:
    n = _num_or_none(v)
    return n if n is not None and n > 0 else None


def _is_synthetic_segment(name: str) -> bool:
    """"Other" (folded small segments) and "Unallocated" (the gap the breakdown closes)
    are built by the breakdown service — never a filer's raw key, so no raw prior-year
    value exists under their name."""
    stripped = (name or "").strip()
    return stripped.lower() == _OTHER_SEGMENT_NAME.lower() or stripped == _UNALLOCATED_SEGMENT_NAME


# XBRL member names that say nothing about the business. Exact names only: "Other Products"
# or "Segment Solutions" is a filer's own label.
_PLACEHOLDER_SEGMENT_NAMES = frozenset({
    "other segments", "other segment", "all other", "all other segments",
    "reportable segment", "reportable segments", "operating segment", "operating segments",
    "segment",
})


def _is_placeholder_segment(name: Any) -> bool:
    """A segment name that is no real business: the breakdown's synthetic rows, or a bare
    XBRL placeholder ("Reportable Segment") that was shown as the top business (2026-12-20).

    Separate from `_is_synthetic_segment` on purpose: "Other Segments" IS a raw FMP key, and
    `_segment_rows` uses that test to rebuild "Other"'s prior year from the raw keys."""
    text = name if isinstance(name, str) else ""
    return _is_synthetic_segment(text) or (
        " ".join(text.split()).casefold() in _PLACEHOLDER_SEGMENT_NAMES
    )


def _empty_engine_inputs() -> Dict[str, Any]:
    return {
        "segments": [],
        "fiscal_year": None,
        "total_revenue": None,
        "intersegment_eliminations": None,
        "gross_reported_revenue": None,
    }


def _raw_segment_values(rec: Any) -> Dict[str, float]:
    """One raw FMP segmentation record → {segment key: value}, filtered by the SAME rules
    `revenue_breakdown_service._extract_segments` applies (metadata keys, non-finite or
    non-positive values, year-like values, elimination rows, total rows) but WITHOUT the
    5% "Other" grouping — a prior year is matched by raw key, and grouping each year
    separately can move a segment into "Other" in one year and not the other. A total line
    is told by the name a reader sees, as the service does (`_reads_as_total_line`, v8)."""
    from app.services.revenue_breakdown_service import (
        _ELIMINATION_RE,
        _SEGMENT_META_KEYS as _RB_META_KEYS,
        _reads_as_total_line,
    )

    if not isinstance(rec, dict):
        return {}
    nested = rec.get("data")
    seg = nested if isinstance(nested, dict) else rec
    values: Dict[str, float] = {}
    for key, raw in seg.items():
        if key in _RB_META_KEYS:
            continue
        amount = _num_or_none(raw)
        if amount is None or amount <= 0 or 1900 <= amount <= 2100:
            continue
        name = str(key)
        if _ELIMINATION_RE.search(name) or _reads_as_total_line(name):
            continue
        values[name] = amount
    return values


def _segmentation_by_year(segments_raw: Any) -> Dict[str, Dict[str, Any]]:
    """Raw segmentation records keyed by the breakdown service's own year key
    (`_record_year`: fiscalYear → calendarYear → date[:4]), newest period-end first —
    sorted here because the collector's fetch is NOT sorted (the service's is). A row whose
    date is not a string is skipped with a WARNING (`_year_or_blank`), never the whole map."""
    from app.services.revenue_breakdown_service import _year_or_blank

    rows = [r for r in (segments_raw or []) if isinstance(r, dict)]
    rows.sort(key=lambda r: str(r.get("date") or ""), reverse=True)
    by_year: Dict[str, Dict[str, Any]] = {}
    for rec in rows:
        year = _year_or_blank(rec)
        if year and year not in by_year:
            by_year[year] = rec
    return by_year


def _prior_year_key(fiscal_year: Any) -> Optional[str]:
    try:
        return str(int(str(fiscal_year).strip()) - 1)
    except (TypeError, ValueError):
        return None


def _segment_rows(
    sources: List[Tuple[str, float]],
    fiscal_year: Optional[str],
    segments_raw: Any,
    basis: float,
    ticker: str = "",
) -> List[Dict[str, Any]]:
    """Segment rows (dollars) with `previous_revenue` read from the raw record for
    EXACTLY `fiscal_year - 1`, never by position. No such record → 0 for every segment,
    which renders as "No prior-year figure" rather than a fabricated YoY.

      * a named segment → the prior record's value under the same raw key;
      * "Other" → the prior values of the raw keys that make up THIS year's "Other"
        (re-derived from the current raw record and accepted only when they reproduce
        the breakdown's "Other" within 1%); never a raw key that happens to be "Other";
      * "Unallocated" → 0 (a computed gap has no prior-year twin).
    `total_revenue` on every row is `basis` — the share denominator. A raw key that reads
    "other" once its XBRL suffix is cut ("Other [member]") is one of "Other"'s members, the
    key the service merged into it (`_reads_as_other`, 2026-12-24 OTHER-1).
    """
    from app.services.revenue_breakdown_service import _OTHER_THRESHOLD_PCT, _reads_as_other

    by_year = _segmentation_by_year(segments_raw)
    prior_key = _prior_year_key(fiscal_year)
    prior_rec = by_year.get(prior_key) if prior_key else None
    prior_vals = _raw_segment_values(prior_rec)
    if prior_key and prior_rec is None and by_year:
        logger.info(
            "[report-revenue-engine] %s: no FY%s segmentation record to pair with FY%s — "
            "segment YoY left unmeasured", ticker, prior_key, fiscal_year,
        )

    named = {name for name, _ in sources if not _is_synthetic_segment(name)}
    other_value = next(
        (v for name, v in sources if name.strip().lower() == _OTHER_SEGMENT_NAME.lower()),
        None,
    )
    other_prior = 0.0
    if other_value is not None and prior_vals:
        cur_vals = _raw_segment_values(by_year.get(str(fiscal_year)) if fiscal_year else None)
        cur_total = sum(cur_vals.values())
        folded = [
            key for key, val in cur_vals.items()
            if key not in named and (
                _reads_as_other(key)
                or (cur_total > 0 and val / cur_total * 100 < _OTHER_THRESHOLD_PCT)
            )
        ]
        folded_sum = sum(cur_vals[k] for k in folded)
        # A member with no prior-year value under its key (a renamed or newly split line,
        # which FMP does between years) cannot be summed as 0: that made "Other" +49% when
        # it grew +6%. Accept the prior only when the members missing from it are within
        # the composition tolerance of "Other" — the rule a named segment follows.
        missing_prior = [k for k in folded if k not in prior_vals]
        missing_value = sum(cur_vals[k] for k in missing_prior)
        if folded and abs(folded_sum - other_value) <= _OTHER_COMPOSITION_TOLERANCE * other_value:
            if missing_value <= _OTHER_COMPOSITION_TOLERANCE * other_value:
                other_prior = sum(prior_vals.get(k, 0.0) for k in folded)
            else:
                logger.info(
                    "[report-revenue-engine] %s: FY%s 'Other' members %s have no FY%s "
                    "value (%.4g of %.4g) — its YoY is left unmeasured",
                    ticker, fiscal_year, missing_prior, prior_key, missing_value,
                    other_value,
                )
        else:
            logger.info(
                "[report-revenue-engine] %s: FY%s 'Other' (%.4g) is not reproducible from "
                "the raw record (%.4g over %d keys) — its YoY is left unmeasured",
                ticker, fiscal_year, other_value, folded_sum, len(folded),
            )

    rows: List[Dict[str, Any]] = []
    for name, value in sources:
        stripped = name.strip()
        if stripped.lower() == _OTHER_SEGMENT_NAME.lower():
            prev = other_prior
        elif stripped == _UNALLOCATED_SEGMENT_NAME:
            prev = 0.0
        else:
            prev = float(prior_vals.get(name, 0.0))
        rows.append({
            "name": name,
            "current_revenue": float(value),
            "previous_revenue": prev,
            "total_revenue": float(basis),
        })
    rows.sort(key=lambda r: r["current_revenue"], reverse=True)
    return rows


#: The Financials tab folds revenue the segments leave unattributed into "Other" above this share
#: of reported revenue (`StockRepository.toDisplayModel`'s 0.5% floor: below it is rounding noise).
#: ONE constant, the breakdown service's, which chat's copy of the fold reads too (2026-12-24).
from app.services.revenue_breakdown_service import (  # noqa: E402
    UNATTRIBUTED_FOLD_FLOOR as _UNATTRIBUTED_FOLD_FLOOR,
)
#: A folded row's own internal key: its figure before the remainder was added, set only when that
#: figure had a prior year. Never emitted on a row (`_build_revenue_engine` builds fresh dicts):
#: the emit hands it to the analysis note's gate as `ENGINE_OTHER_MEASURED_KEY`.
_MEASURED_BEFORE_FOLD = "_measured_before_fold"


def _fold_unattributed_remainder(
    rows: List[Dict[str, Any]], reported: float, gross_sum: float, ticker: str = "",
    fiscal_year: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """The Financials tab's own fold (2026-12-21, RPT-FIN-1): segments that reconcile to revenue
    within the breakdown's ±3% can still leave 0.5-3% of it unattributed. The tab adds that
    remainder to "Other" (or draws an "Other" for it), so its shares add to 100%; the report
    left it out, so the two "Other" figures differed and the report's shares summed short.
    The row that takes the remainder has no comparable prior year (its old figure did not hold
    it): `previous_revenue` 0, "No prior-year figure", never a growth that is the remainder.

    It is the row the TAB calls "Other" (2026-12-22, MERGE-1). The route sends DISPLAY names
    (`display_revenue_breakdown`: "Other [member]" → "Other") and the tab folds into the row
    whose name it received is exactly "Other" (`$0.name == "Other"`). Matching the raw key
    alone appended a second "Other" beside a filer's own "Other [member]" / "OtherMember",
    which then kept its raw XBRL label at emit (the two names collided): one grey "Other" on
    the tab, "Other [member]" plus "Other" in the report and its PDF."""
    remainder = reported - gross_sum
    if not math.isfinite(remainder) or remainder <= reported * _UNATTRIBUTED_FOLD_FLOOR:
        return rows
    # The first row whose DISPLAY name is exactly "Other", as the tab matches it. That is the
    # breakdown's own "Other" when there is one (a filer's "Other [member]" beside it keeps its
    # raw name, `display_segment_names`' collision rule), else a filer's own "Other [member]" /
    # "OtherMember", in any case ("OTHER [member]" is shown as "Other" too). Two keys that both
    # clean to "Other" keep their raw names, so neither is the tab's "Other". A bare "OTHER"
    # never gets here: the breakdown service renames it "Other" (`_extract_segments`).
    from app.utils.segment_names import display_segment_names

    shown = display_segment_names([r.get("name") for r in rows])
    other = next((r for r, name in zip(rows, shown) if name == _OTHER_SEGMENT_NAME), None)
    if other is not None:
        before = float(other["current_revenue"])
        prior = _num_or_none(other.get("previous_revenue"))
        if prior is not None and prior > 0:
            # The part of the row that HAS a prior year (2026-12-22, MERGE-1 follow-up): the
            # analysis note's gate counts it as measured, so a filer's large "Other [member]"
            # does not turn a measured mix into "describe the mix only". The row's own figure
            # still reads "No prior-year figure" below.
            other[_MEASURED_BEFORE_FOLD] = before
        other["current_revenue"] = before + remainder
        other["previous_revenue"] = 0.0
    else:
        rows.append({
            "name": _OTHER_SEGMENT_NAME, "current_revenue": float(remainder),
            "previous_revenue": 0.0, "total_revenue": float(reported),
        })
    rows.sort(key=lambda r: r["current_revenue"], reverse=True)
    logger.info(
        "[report-revenue-engine] %s: FY%s segments leave %.4g of %.4g revenue unattributed — "
        "folded into \"Other\" (%r) as the Financials tab does", ticker, fiscal_year, remainder,
        reported, other["name"] if other is not None else _OTHER_SEGMENT_NAME,
    )
    return rows


def _engine_inputs_from_sources(
    sources: List[Tuple[str, float]],
    fiscal_year: Optional[str],
    reported_revenue: Optional[float],
    intersegment_eliminations: Optional[float],
    segments_raw: Any,
    ticker: str = "",
) -> Dict[str, Any]:
    """The share denominator is REPORTED revenue whenever it is known (the Financials
    tab's `revenueBasis`); the segment sum only when it is not. A gross stack keeps its
    segments AS REPORTED and carries the eliminations so the panel can draw the line that
    makes the shares add to 100%: switching the denominator without that line would show
    shares summing to 134% with nothing to explain them.

    A lender is the exception (2026-11-06). Its segments are net of interest while FMP's
    revenue is gross, and the breakdown closes that gap with `_INTEREST_GAP_NAME`. That row
    is not a revenue source: JPMorgan's was the largest bar, at 36% of "revenue". It leaves
    the Engine here, the shares are of the segments, as the bank reports them, and the gross
    figure travels beside them so the report can say what the total leaves out."""
    from app.services.revenue_breakdown_service import _INTEREST_GAP_NAME

    gross_reported: Optional[float] = None
    if any(name == _INTEREST_GAP_NAME for name, _ in sources):
        sources = [row for row in sources if row[0] != _INTEREST_GAP_NAME]
        gross_reported = _finite_positive(reported_revenue)
        reported_revenue = None
    if sources and all(_is_placeholder_segment(name) for name, _ in sources):
        # Nothing here names a business, so there is no split to report. The Financials tab
        # still lists the row under the filer's placeholder name.
        logger.info(
            "[report-revenue-engine] %s: FY%s segments are placeholders only (%s) — no "
            "segment split to show", ticker, fiscal_year, ", ".join(n for n, _ in sources),
        )
        return _empty_engine_inputs()
    gross_sum = sum(v for _, v in sources)
    reported = _finite_positive(reported_revenue)
    basis = reported if reported is not None else gross_sum
    if not sources or basis <= 0:
        return _empty_engine_inputs()
    eliminations = _finite_positive(intersegment_eliminations) if reported is not None else None
    fy = str(fiscal_year).strip() if fiscal_year not in (None, "") else None
    rows = _segment_rows(sources, fy, segments_raw, basis, ticker)
    if reported is not None and eliminations is None:
        rows = _fold_unattributed_remainder(rows, reported, gross_sum, ticker, fy)
    return {
        "segments": rows,
        "fiscal_year": fy,
        "total_revenue": basis,
        "intersegment_eliminations": eliminations,
        "gross_reported_revenue": gross_reported,
    }


def _raw_engine_inputs(
    segments_raw: Any,
    income: Any,
    ticker: str = "",
) -> Dict[str, Any]:
    """Rebuild the segments from the collector's own raw fetch when the breakdown
    SERVICE failed — through the service's rules, not around them: extract (drops
    totals, eliminations, year-like values; folds < 5% into "Other"), pair each year
    with the SAME fiscal year's income, reconcile to its reported revenue, and skip a
    "thin" (< 50% coverage) or unreconcilable year exactly as the service does."""
    from app.services.revenue_breakdown_service import (
        _explicit_eliminations,
        _extract_segments,
        _reconcile_segments,
        _safe_float_opt,
        _year_or_blank,
        names_no_segment,
    )

    # `_year_or_blank` (2026-12-21): a row whose date is not a string is skipped with a WARNING,
    # as the Financials tab skips it — it used to raise and cost the report its Revenue Engine.
    income_by_year: Dict[str, Dict[str, Any]] = {}
    for rec in (income or []):
        if not isinstance(rec, dict):
            continue
        year = _year_or_blank(rec, ticker)
        if year and year not in income_by_year:
            income_by_year[year] = rec

    seg_rows = [r for r in (segments_raw or []) if isinstance(r, dict)]
    seg_rows.sort(key=lambda r: str(r.get("date") or ""), reverse=True)
    for seg_rec in seg_rows:
        year = _year_or_blank(seg_rec, ticker)
        matched_income = income_by_year.get(year) if year else None
        if matched_income is None:
            continue
        # The paired revenue goes in first (2026-12-21): the sub-line rule runs before the 5%
        # fold, and a stack of pieces all under 5% is no breakdown — the service's own rules.
        reported = _safe_float_opt(matched_income, "revenue")
        sources = _extract_segments(seg_rec, reported, ticker=ticker)
        if not sources:
            if names_no_segment(seg_rec, reported):
                # The newest year IS reported, only under placeholder names. An older year's
                # split would be shown as this one's (2026-12-20).
                logger.info(
                    "[report-revenue-engine-raw] %s: FY%s names no business segment — no "
                    "segment split to show", ticker, year,
                )
                return _empty_engine_inputs()
            continue
        if reported is not None and reported <= 0:
            # The service shows this year's Total Revenue bar (RB-5): no older year's split.
            logger.info(
                "[report-revenue-engine-raw] %s: FY%s reports revenue %s with positive "
                "segments — no segment split to show", ticker, year, reported,
            )
            return _empty_engine_inputs()
        sources, eliminations, outcome = _reconcile_segments(
            sources, reported, _explicit_eliminations(seg_rec), ticker=ticker,
            interest_expense=_safe_float_opt(matched_income, "interestExpense"),
            interest_income=_safe_float_opt(matched_income, "interestIncome"),
        )
        if outcome in ("thin", "unreconciled"):
            logger.info(
                "[report-revenue-engine-raw] %s: FY%s segmentation is %s — not a breakdown",
                ticker, year, outcome,
            )
            continue
        return _engine_inputs_from_sources(
            [(s.name, float(s.value)) for s in sources],
            year, reported,
            eliminations if outcome == "gross" else None,
            segments_raw, ticker,
        )
    return _empty_engine_inputs()


def _revenue_engine_inputs(
    breakdown: Optional[RevenueBreakdownResponse],
    segments_raw: Any = None,
    income: Any = None,
    ticker: str = "",
) -> Dict[str, Any]:
    """{segments, fiscal_year, total_revenue, intersegment_eliminations} for the Revenue
    Engine. Segments are dollars, largest first; [] means "breakdown unavailable".

    Tells apart the two situations that both look like "no segments" in the breakdown:
      * the service DELIBERATELY chose its single Total Revenue bar (a thin feed like
        Ford's 7% "Ford Credit", no year match with the income statement, no
        segmentation at all) → [] — the report agrees with the tab, never resurrects
        the rejected raw feed;
      * the service FAILED (None — the collector's gather default — or its segment leg
        failed, degraded "segmentation_unavailable") → rebuilt from the raw fetch
        through the service's own rules (`_raw_engine_inputs`).
    """
    degraded = list(getattr(breakdown, "degraded", None) or []) if breakdown is not None else []
    if breakdown is None or "segmentation_unavailable" in degraded:
        logger.warning(
            "[report-revenue-engine-raw] %s: revenue breakdown %s — rebuilding the "
            "segments from the raw segmentation through the service's reconciliation",
            ticker, "unavailable" if breakdown is None else f"degraded ({', '.join(degraded)})",
        )
        return _raw_engine_inputs(segments_raw, income, ticker)

    sources: List[Tuple[str, float]] = []
    for s in breakdown.revenue_sources or []:
        value = _finite_positive(getattr(s, "value", None))
        if s.name and s.name != _TOTAL_REVENUE_PLACEHOLDER and value is not None:
            sources.append((s.name, value))
    if not sources:
        logger.info(
            "[report-revenue-engine] %s: the breakdown chose its Total Revenue placeholder "
            "(FY%s) — no segment split to show", ticker, breakdown.fiscal_year or "?",
        )
        return _empty_engine_inputs()
    return _engine_inputs_from_sources(
        sources,
        breakdown.fiscal_year or None,
        breakdown.reported_revenue,
        breakdown.intersegment_eliminations,
        segments_raw,
        ticker,
    )


def _top_named_segment(segments: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The largest REAL segment — never the synthetic "Other" / "Unallocated" rows or an XBRL
    placeholder name (`_is_placeholder_segment`), which
    can out-size every named segment (a filer whose segments cover 55% of revenue) and
    would otherwise reach the revenue vital and the AI as the "top segment"."""
    for s in segments or []:
        if not _is_placeholder_segment(str(s.get("name") or "")):
            return s
    return None


def _segment_growth_pct(
    segments: List[Dict[str, Any]],
) -> Optional[float]:
    if not segments:
        return None
    s = segments[0]
    prev = s.get("previous_revenue") or 0.0
    curr = s.get("current_revenue") or 0.0
    return _safe_pct_change(curr, prev)


def _currency_code(value: Any) -> Optional[str]:
    """An ISO-4217-shaped code ("USD", "TWD") or None — the ONE shared rule
    (`app.utils.currency.currency_code`: trimmed, 3 ASCII letters, upper-cased; "ßU" is never
    "SSU"), so the report's Revenue Engine code, the Overview's financials currency and report
    chat never read one FMP `reportedCurrency` differently. Kept as a thin wrapper: tests and
    callers in this module import the name."""
    return currency_code(value)


def _engine_reporting_currency(
    income: Any, fiscal_year: Any, ticker: str = "",
) -> Optional[str]:
    """The currency the Revenue Engine's figures are reported in — the income statement's
    `reportedCurrency`, never converted (segment values come from the filer's own segment
    note, in its reporting currency).

    The row for the engine's fiscal year decides (the breakdown pairs each segmentation year
    with the SAME fiscal year's income, by `_record_year`). With no year, no row for it, or no
    valid code on it, the code every annual row agrees on is used. Duplicate rows for the
    year that disagree, mixed codes with no year match, no rows or no valid code → None (report
    chat then says "reporting currency"): a wrong currency label is worse than none."""
    from app.services.revenue_breakdown_service import _record_year

    rows = [r for r in income if isinstance(r, dict)] if isinstance(income, (list, tuple)) else []
    fy = str(fiscal_year).strip() if fiscal_year not in (None, "") else ""
    year_codes: Set[str] = set()
    all_codes: Set[str] = set()
    for rec in rows:
        code = _currency_code(rec.get("reportedCurrency"))
        if code is None:
            continue
        all_codes.add(code)
        if not fy:
            continue
        try:
            year = _record_year(rec)
        except (TypeError, ValueError) as exc:  # a non-string period-end date
            # A malformed upstream row (degraded: it can no longer decide the year's code).
            logger.warning(
                "[report-revenue-engine-currency] %s: income row year unreadable (%s: %s) — "
                "not matched to FY%s", ticker, type(exc).__name__, exc, fy,
            )
            continue
        if year == fy:
            year_codes.add(code)
    if len(year_codes) == 1:
        return next(iter(year_codes))
    if len(year_codes) > 1:
        # Duplicate rows for one fiscal year that contradict each other: bad upstream data,
        # and the label is dropped — WARNING. (Mixed codes ACROSS years, below, is a real
        # history — a filer that changed currency — so it stays INFO.)
        logger.warning(
            "[report-revenue-engine-currency] %s: FY%s income rows disagree on the reporting "
            "currency (%s) — left unknown", ticker, fy, ", ".join(sorted(year_codes)),
        )
        return None
    if len(all_codes) == 1:
        return next(iter(all_codes))
    if all_codes:
        logger.info(
            "[report-revenue-engine-currency] %s: annual income rows carry mixed reporting "
            "currencies (%s) and none matches FY%s — left unknown",
            ticker, ", ".join(sorted(all_codes)), fy or "?",
        )
    return None


def _build_revenue_engine(
    segments: List[Dict[str, Any]],
    *,
    fiscal_year: Optional[str] = None,
    total_revenue: Optional[float] = None,
    intersegment_eliminations: Optional[float] = None,
    gross_reported_revenue: Optional[float] = None,
    reporting_currency: Optional[str] = None,
) -> Dict[str, Any]:
    """Emit segments in MILLIONS — iOS decides how to render (M / B / T).

    Older versions of this function pre-divided by the chosen display unit
    (1e9 for big-cap, 1e12 for mega-cap), which silently broke the iOS
    formatter — it assumes millions and infers the user-facing tier from
    magnitude. Always emitting in millions keeps the API contract single-unit.

    * `revenue_unit` is the TRUE unit of the emitted numbers, always "Millions". It used
      to say "Billions" for any $1B+ company over values in millions, and three prompts
      printed that label beside them — a 1000× magnitude error in AI prose.
    * `period` is the breakdown's FISCAL year ("FY 2025"), "" when unknown — never the
      generation year, which labelled FY2025 data "FY 2026" for most of every year.
    * `total_revenue` is the share denominator: reported revenue when known (see
      `_engine_inputs_from_sources`), else the segment sum.
    * `intersegment_eliminations` (millions, positive) is set only for a gross stack.
    * `gross_reported_revenue` (millions) is set only when `total_revenue` leaves out the
      interest a lender's reported revenue includes (`_engine_inputs_from_sources`).
    * `reporting_currency` is the ISO code the values are in (`_engine_reporting_currency`),
      re-guarded here (`_currency_code`) so no caller can put a garbage code on the wire;
      None when unknown.
    """
    period = f"FY {fiscal_year}" if fiscal_year else ""
    currency = _currency_code(reporting_currency)
    if not segments:
        return {
            "segments": [],
            "total_revenue": 0.0,
            "revenue_unit": "Millions",
            "period": period,
            "intersegment_eliminations": None,
            "gross_reported_revenue": None,
            "reporting_currency": currency,
            "analysis_note": None,  # filled by AI
        }

    gross = sum(s["current_revenue"] for s in segments)
    total = _finite_positive(total_revenue) or gross
    eliminations = _finite_positive(intersegment_eliminations)
    gross_reported = _finite_positive(gross_reported_revenue)

    # Display names (2026-12-21): the XBRL member suffix some filers' keys carry ("Wafer
    # [member]") is cut HERE, at emit, and nowhere upstream — the prior-year values above were
    # matched on the RAW key, and a cleaned name that would duplicate another row keeps its raw
    # name (`display_segment_names`). The Stage A / B prompts read these rows, so the AI cites
    # the clean name too.
    from app.utils.segment_names import display_segment_names

    divisor = 1e6  # always emit in millions
    names = display_segment_names([s["name"] for s in segments])
    scaled = []
    other_measured: Optional[float] = None
    for s, name in zip(segments, names):
        if name == _OTHER_SEGMENT_NAME and s.get(_MEASURED_BEFORE_FOLD) is not None:
            other_measured = round(s[_MEASURED_BEFORE_FOLD] / divisor, 6)
        scaled.append({
            "name": name,
            # 6 dp = whole dollars (2026-12-21, RPT-FIN-5): at 2 dp a company with under $1M
            # of revenue had its segments rounded to $10K steps, and the shares the app takes
            # of them (and "$0M") moved off the tab's.
            "current_revenue": round(s["current_revenue"] / divisor, 6),
            "previous_revenue": round(s["previous_revenue"] / divisor, 6),
            "total_revenue": round(total / divisor, 6),
        })

    engine: Dict[str, Any] = {
        "segments": scaled,
        "total_revenue": round(total / divisor, 6),
        "revenue_unit": "Millions",
        "period": period,
        "intersegment_eliminations": (
            round(eliminations / divisor, 6) if eliminations is not None else None
        ),
        "gross_reported_revenue": (
            round(gross_reported / divisor, 6) if gross_reported is not None else None
        ),
        "reporting_currency": currency,
        "analysis_note": None,  # AI fills
    }
    if other_measured is not None:
        # INTERNAL, for the analysis note's gate only: `_build_sections` moves it onto its own
        # collection field (`revenue_engine_other_measured`), `assemble_report` puts it on the
        # report's copy and `build_narrative_jobs` pops it from there. Lazy import:
        # narrative_prompts imports this module's neighbours.
        from app.services.agents.narrative_prompts import ENGINE_OTHER_MEASURED_KEY

        engine[ENGINE_OTHER_MEASURED_KEY] = other_measured
    return engine


def _int_or_none(v: Any) -> Optional[int]:
    """FMP `numAnalysts*` → int, or None when absent / zero / unparseable / non-finite
    (`int(nan)` raises, and a NaN is truthy, so it used to reach that call)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return int(v) if v else None


class _TimelineRow(NamedTuple):
    """One fiscal year of the Earnings Timeline. `revenue` / `eps` are None when genuinely
    absent (→ "N/A"), distinct from a real 0.0."""

    fy: int
    revenue: Optional[float]
    eps: Optional[float]
    is_forecast: bool
    revenue_analyst_count: Optional[int]
    eps_analyst_count: Optional[int]
    period_end: str  # "yyyy-MM-dd" — the fiscal period's END date
    # Which EPS `eps` holds: "gaap" (the income statement's `epsDiluted`) or "adjusted" (the
    # four quarterly earnings-feed actuals summed, `_adjusted_annual_eps`) on a reported year,
    # "consensus" on a forecast year. `gaap_eps` keeps the GAAP figure of an "adjusted" year.
    eps_basis: str = "gaap"
    gaap_eps: Optional[float] = None


def _iso_day(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _rows_symbol(*row_lists: Any) -> str:
    """The FMP `symbol` on the first row that has one — log context for helpers that are
    handed only the statement rows."""
    for rows in row_lists:
        for rec in rows or []:
            if isinstance(rec, dict) and rec.get("symbol"):
                return str(rec["symbol"])
    return "?"


def _annual_timeline_rows(
    income: Optional[List[Dict[str, Any]]],
    estimates: Optional[List[Dict[str, Any]]],
    *,
    adjusted_eps: Optional[Dict[int, float]] = None,
) -> Tuple[List[_TimelineRow], List[_TimelineRow]]:
    """(actual rows, forecast rows), each ascending by FISCAL year, one row per year.

    `adjusted_eps` (from `_adjusted_annual_eps`): when given, EVERY reported year's EPS is
    that year's adjusted figure — None (→ "N/A") for a year it has none — and the GAAP figure
    moves to `gaap_eps`. Never a mix: a year without an adjusted figure is not filled with
    GAAP, which would put two measures on one line.

    Actual years come from `annual_fiscal_year` (FMP `fiscalYear`, else the period END
    minus 7 days) — NOT `date[:4]`. A 52/53-week filer that closes its year on the
    Saturday nearest Dec 31 ends FY2021 on 2022-01-01 and FY2022 on 2022-12-31, and
    `date[:4]` shipped two "2022" columns, no 2025, and dropped the FY2026 consensus as
    "already reported" — while the report's other panels label by fiscal year. Two rows
    for one fiscal year (a changed year-end) keep the LATER period end.

    Analyst-estimate rows carry no `fiscalYear`, so a forecast's year is the last actual
    year plus the whole number of years between the two period ends. Without actuals the
    estimate's own end date is keyed like an actual row. Forecasts for a year already
    reported are dropped (actuals win).
    """
    from app.utils.period_labels import annual_fiscal_year

    ticker = _rows_symbol(income, estimates)

    def _est_num(est: Dict[str, Any], primary: str, legacy: str) -> Optional[float]:
        # `/stable` uses revenueAvg/epsAvg; the deprecated `/api/v3` used the
        # estimated* names. None-preserving (a genuinely absent field → "N/A"),
        # unlike _est_revenue/_est_eps which collapse missing to 0.0.
        v = _num_or_none(est.get(primary))
        if v is None:
            v = _num_or_none(est.get(legacy))
        if v == 0:
            # FMP sends a BLANK consensus as an exact 0 (BABA FY2031: epsAvg 0 from 7 analysts
            # beside a CNY 1-trillion revenue). Drawn as a real 0.00 the EPS line dropped to
            # zero and the popup read -100%. An average of several estimates landing on exactly
            # zero is not a forecast anyone made: it is absent ("N/A").
            logger.info(
                "[report-timeline-blank-estimate] %s: %s %s is 0 — shown as N/A",
                ticker, str(est.get("date") or "")[:10], primary,
            )
            return None
        return v

    actual_by_fy: Dict[int, _TimelineRow] = {}
    for rec in income or []:
        if not isinstance(rec, dict):
            continue
        end = _iso_day(rec.get("date"))
        fy_key = annual_fiscal_year(rec) if end is not None else ""
        if not fy_key.isdigit():
            continue
        fy = int(fy_key)
        held = actual_by_fy.get(fy)
        if held is not None:
            logger.warning(
                "[report-timeline-duplicate-fy] %s: two annual rows map to FY%s (%s, %s) — "
                "keeping the later period end", ticker, fy, held.period_end, end.isoformat(),
            )
            if held.period_end >= end.isoformat():
                continue
        # Reported actuals have no analyst coverage.
        gaap = _num_or_none(rec.get("epsDiluted"))
        if adjusted_eps is not None:
            actual_by_fy[fy] = _TimelineRow(
                fy, _num_or_none(rec.get("revenue")), adjusted_eps.get(fy),
                False, None, None, end.isoformat(), "adjusted", gaap,
            )
        else:
            actual_by_fy[fy] = _TimelineRow(
                fy, _num_or_none(rec.get("revenue")), gaap,
                False, None, None, end.isoformat(),
            )
    actuals = [actual_by_fy[k] for k in sorted(actual_by_fy)]

    last = actuals[-1] if actuals else None
    last_end = _iso_day(last.period_end) if last is not None else None
    forecast_by_fy: Dict[int, _TimelineRow] = {}
    est_rows = [e for e in (estimates or []) if isinstance(e, dict)]
    for est in sorted(est_rows, key=lambda r: str(r.get("date") or "")):
        end = _iso_day(est.get("date"))
        if end is None:
            continue
        if last is not None and last_end is not None:
            fy = last.fy + round((end - last_end).days / 365.25)
            if fy <= last.fy:
                continue  # actuals win for already-reported years
        else:
            fy_key = annual_fiscal_year(est)
            if not fy_key.isdigit():
                continue
            fy = int(fy_key)
        if fy in forecast_by_fy:
            logger.warning(
                "[report-timeline-duplicate-fy] %s: two estimate rows map to FY%s (%s, %s) — "
                "keeping the later period end",
                ticker, fy, forecast_by_fy[fy].period_end, end.isoformat(),
            )
        forecast_by_fy[fy] = _TimelineRow(
            fy,
            _est_num(est, "revenueAvg", "estimatedRevenueAvg"),
            _est_num(est, "epsAvg", "estimatedEpsAvg"),
            True,
            _int_or_none(est.get("numAnalystsRevenue")),
            _int_or_none(est.get("numAnalystsEps")),
            end.isoformat(),
            "consensus",
        )
    forecasts = [forecast_by_fy[k] for k in sorted(forecast_by_fy)]

    years = [r.fy for r in actuals + forecasts]
    if any(b - a != 1 for a, b in zip(years, years[1:])):
        logger.warning(
            "[report-timeline-gap] %s: fiscal years are not consecutive %s — a YoY across "
            "a gap is left unmeasured", ticker, years,
        )
    return actuals, forecasts


# ── Adjusted EPS history (owner, 2026-11-14: "Switch to adjusted") ──────────────────────
# Reported years used to plot GAAP `epsDiluted` while forecast years plot the consensus,
# which is ADJUSTED for most companies: ORCL drew GAAP $5.83 → consensus $8.15, a "+40%" step
# that is mostly the gap between the two measures, so the first forecast year's EPS change was
# left blank. Every platform researched (Yahoo, stockanalysis, Finviz, Zacks, TIKR, Seeking
# Alpha, Morningstar) measures that year against the last reported year ON THE CONSENSUS'S
# BASIS (ORCL: 8.15 / 7.63 = +6.8%), because the data vendors record each "actual" on the
# basis most analysts forecast. The earnings feed's quarterly actuals are those figures (ORCL
# 1.47 + 2.26 + 1.79 + 2.11 = 7.63 = Yahoo's normalized FY2026), so a reported year's EPS is
# the sum of its four quarters. Measured on 58 cached collections (2026-11-14): within a few
# percent of the year's consensus for nearly every large company.
#
# A year's quarters: the four feed quarters whose period ends fall inside its fiscal window,
# each consensus-comparable (`has_estimate`, a surprise was computed — a GAAP fallback or a
# dropped-digit quarter has neither). Anything else (three quarters, a half-year filer, a
# changed year-end) leaves that year N/A, never a GAAP figure.
_ADJ_EPS_SLACK_DAYS = 7          # a quarter's period end vs the fiscal window's edges
# Consecutive quarter ends. 125, not 105: a 12/12/12/16-week calendar (Costco, PepsiCo) has a
# 112-day fourth quarter (119 in a 53-week year). Half-years are ~182 apart.
_ADJ_EPS_QUARTER_GAP_DAYS = (75, 125)
# A reported year carries its GAAP figure (`eps_gaap_label`, the signal iOS reads to label the
# line "Adj. EPS") only when the two differ by more than this: Apple, Alphabet and Meta report
# GAAP EPS alone, their feed quarters sum to it within a cent or two, and "Adj." would be false.
_ADJ_EPS_GAAP_DIFF_SHARE = 0.02
_ADJ_EPS_GAAP_DIFF_FLOOR = 0.03
# The LAST reported year (the first forecast year's base) must land near that year's own
# consensus, or the whole timeline keeps GAAP: Berkshire's feed holds GAAP-like quarters
# ($29.21 vs a $21.48 operating consensus), Nike's $2.09 sat 39% above a $1.50 consensus.
# Only that year: FMP's consensus rows for OLDER years are unreliable (FY2024: ORCL 3.99,
# CSCO 2.29, AVGO 2.23 beside true adjusted 5.56 / 3.73 / 4.86) and would drop good years.
_ADJ_EPS_CONSENSUS_TOLERANCE = 0.25
_ADJ_EPS_CONSENSUS_FLOOR = 0.10  # per share: a near-zero EPS has no meaningful % gap
_ADJ_EPS_CONSENSUS_MATCH_DAYS = 10


def _eps_consensus_at(estimates: Optional[List[Dict[str, Any]]], end: date) -> Optional[float]:
    """The analyst EPS consensus FMP keeps for the fiscal year ending `end` (the estimate row
    whose period end is nearest, within `_ADJ_EPS_CONSENSUS_MATCH_DAYS`). None when absent; a
    blank 0 (FMP's empty consensus) is absent too."""
    best: Optional[Tuple[int, float]] = None
    for est in estimates or []:
        if not isinstance(est, dict):
            continue
        d = _iso_day(est.get("date"))
        if d is None:
            continue
        gap = abs((d - end).days)
        if gap > _ADJ_EPS_CONSENSUS_MATCH_DAYS:
            continue
        value = _num_or_none(est.get("epsAvg"))
        if value is None:
            value = _num_or_none(est.get("estimatedEpsAvg"))
        if value is None or value == 0:
            continue
        if best is None or gap < best[0]:
            best = (gap, value)
    return best[1] if best is not None else None


def _comparable_quarter(q: Any) -> Optional[Tuple[date, Optional[float]]]:
    """(period end, actual) of one earnings-feed EPS quarter; the actual is None when the
    quarter is not a consensus-comparable figure. None when the quarter is undatable."""
    end = _iso_day(getattr(q, "fiscal_date", None))
    if end is None:
        return None
    actual = getattr(q, "actual_value", None)
    surprise = getattr(q, "surprise_percent", None)
    comparable = (
        getattr(q, "has_estimate", None) is True
        and not isinstance(actual, bool) and _num_or_none(actual) is not None
        and not isinstance(surprise, bool) and _num_or_none(surprise) is not None
    )
    return end, (float(actual) if comparable else None)


def _adjusted_annual_eps(
    income: Optional[List[Dict[str, Any]]],
    estimates: Optional[List[Dict[str, Any]]],
    earnings: Any,
    *,
    currency: Any = None,
) -> Optional[Dict[int, float]]:
    """{fiscal year: adjusted EPS} for the Earnings Timeline's reported years, or None when the
    timeline keeps GAAP (see the block comment above). None when: there is no forecast year (no
    consensus to match), the filer does not report in USD (the feed's currency and per-share
    unit are unverified for foreign filers), the last reported year has no four comparable
    quarters, or its sum is off its own consensus. Every None is logged with its reason."""
    ticker = _rows_symbol(income, estimates)
    actuals, forecasts = _annual_timeline_rows(income, estimates)
    if not actuals or not forecasts:
        return None
    if currency != "USD":
        logger.info(
            "[report-timeline-adjusted-eps] %s: reporting currency %s — GAAP EPS kept (the "
            "feed's currency is unverified for a non-USD filer)", ticker, currency,
        )
        return None
    quarters = [
        cq for q in (getattr(earnings, "eps_quarters", None) or [])
        if (cq := _comparable_quarter(q)) is not None
    ]
    slack = timedelta(days=_ADJ_EPS_SLACK_DAYS)
    lo_gap, hi_gap = _ADJ_EPS_QUARTER_GAP_DAYS
    by_year: Dict[int, float] = {}
    for i, row in enumerate(actuals):
        end = _iso_day(row.period_end)
        if end is None:
            continue
        prev = actuals[i - 1] if i > 0 and actuals[i - 1].fy == row.fy - 1 else None
        prev_end = _iso_day(prev.period_end) if prev is not None else None
        opens = (prev_end if prev_end is not None else end - timedelta(days=366)) + slack
        inside = sorted(q for q in quarters if opens < q[0] <= end + slack)
        ends = [d for d, _ in inside]
        if (
            len(inside) != 4 or len(set(ends)) != 4
            or any(v is None for _, v in inside)
            or abs((ends[-1] - end).days) > _ADJ_EPS_SLACK_DAYS
            or any(not lo_gap <= (b - a).days <= hi_gap for a, b in zip(ends, ends[1:]))
        ):
            continue
        # `+ 0.0`: quarters that cancel out (-0.05 - 0.02 + 0.03 + 0.04) round to -0.0,
        # which printed "$-0.00".
        by_year[row.fy] = round(sum(v for _, v in inside if v is not None), 4) + 0.0

    last = actuals[-1]
    adjusted = by_year.get(last.fy)
    if adjusted is None:
        logger.info(
            "[report-timeline-adjusted-eps] %s: FY%s has no four comparable feed quarters — "
            "GAAP EPS kept", ticker, last.fy,
        )
        return None
    last_end = _iso_day(last.period_end)
    consensus = _eps_consensus_at(estimates, last_end) if last_end is not None else None
    if consensus is None:
        logger.info(
            "[report-timeline-adjusted-eps] %s: no FY%s EPS consensus to check the adjusted "
            "%.4f against — GAAP EPS kept", ticker, last.fy, adjusted,
        )
        return None
    allowed = max(_ADJ_EPS_CONSENSUS_TOLERANCE * abs(consensus), _ADJ_EPS_CONSENSUS_FLOOR)
    if abs(adjusted - consensus) > allowed:
        logger.warning(
            "[report-timeline-adjusted-eps] %s: FY%s adjusted EPS %.4f is %.4f from its "
            "consensus %.4f (allowed %.4f) — not the consensus's basis; GAAP EPS kept",
            ticker, last.fy, adjusted, abs(adjusted - consensus), consensus, allowed,
        )
        return None
    missing = [r.fy for r in actuals[-_TIMELINE_ACTUALS_SHOWN:] if r.fy not in by_year]
    logger.info(
        "[report-timeline-adjusted-eps] %s: adjusted EPS for %s (FY%s %.4f vs consensus "
        "%.4f)%s", ticker, sorted(by_year), last.fy, adjusted, consensus,
        f"; N/A for {missing}" if missing else "",
    )
    return by_year


def _signed_revenue_label(rev: Optional[float], currency: Any = None) -> str:
    """`_format_revenue` with a sign: it collapses every non-positive value to "$0", which
    captioned a below-zero bar (a financial's negative revenue year) "$0". `currency` is the
    filer's reporting currency ("CNY 1.0T", never "$1.0T" for a figure in yuan)."""
    if rev is None:
        return "N/A"
    if rev < 0:
        return "-" + _format_revenue(-rev, currency)
    return _format_revenue(rev, currency)


def _signed_eps_label(eps: Optional[float], currency: Any = None) -> str:
    """"-$2.00", not "$-2.00" — the module's sign style (`_format_money_compact`); a non-USD
    filer's code replaces the "$" ("-CNY 2.00")."""
    if eps is None:
        return "N/A"
    eps = eps + 0.0  # -0.0 → 0.0: f"{-0.0:.2f}" is "-0.00"
    prefix = money_prefix(currency)
    if eps < 0 and round(abs(eps), 2) > 0:
        return f"-{prefix}{abs(eps):.2f}"
    return f"{prefix}{abs(eps):.2f}" if eps < 0 else f"{prefix}{eps:.2f}"


# The Earnings Timeline's window: the last N reported years (the standard forecast-chart past)
# and up to M forward estimate years (whatever FMP has, capped).
_TIMELINE_ACTUALS_SHOWN = 5
_TIMELINE_FORECASTS_SHOWN = 5


def _timeline_window(
    income: Optional[List[Dict[str, Any]]],
    estimates: Optional[List[Dict[str, Any]]],
    *,
    adjusted_eps: Optional[Dict[int, float]] = None,
) -> Tuple[List[_TimelineRow], List[_TimelineRow]]:
    """(off-screen YoY anchor, DISPLAYED rows) of the Earnings Timeline — the one window the
    chart (`_build_annual_timeline`) and the growth rates its text cites (`_timeline_growth`)
    both read, so the insight can never quote a span the chart does not draw.

    The anchor is the one older actual (when present) kept only as the leftmost bar's YoY
    base, so it still gets a % chip; it is never drawn."""
    actuals, forecasts = _annual_timeline_rows(income, estimates, adjusted_eps=adjusted_eps)
    anchor: List[_TimelineRow] = (
        actuals[-(_TIMELINE_ACTUALS_SHOWN + 1):-_TIMELINE_ACTUALS_SHOWN]
        if len(actuals) > _TIMELINE_ACTUALS_SHOWN else []
    )
    return anchor, actuals[-_TIMELINE_ACTUALS_SHOWN:] + forecasts[:_TIMELINE_FORECASTS_SHOWN]


def _span_cagr(
    rows: List[_TimelineRow], first: int, last: int, field: str,
) -> Tuple[Optional[float], Optional[str]]:
    """(CAGR %, span label) of `field` ("revenue" / "eps") from rows[first] to rows[last].

    The exponent is the FISCAL-YEAR difference, never the row count. None (and no label)
    when the span is not one consecutive run of years (a gap, a duplicate, an unordered
    year), is shorter than one year, or either end is missing or not positive — a growth
    rate from or to a loss is not defined."""
    if not (0 <= first < last < len(rows)):
        return None, None
    span = rows[first:last + 1]
    if any(b.fy - a.fy != 1 for a, b in zip(span, span[1:])):
        return None, None
    start, end = getattr(span[0], field), getattr(span[-1], field)
    if start is None or end is None or start <= 0 or end <= 0:
        return None, None
    years = span[-1].fy - span[0].fy
    rate = round(((end / start) ** (1.0 / years) - 1) * 100, 1)
    if not math.isfinite(rate):
        return None, None
    first_label = f"FY{span[0].fy}{'E' if span[0].is_forecast else ''}"
    return rate + 0.0, f"{first_label}–FY{span[-1].fy}{'E' if span[-1].is_forecast else ''}"


def _timeline_growth(
    income: Optional[List[Dict[str, Any]]],
    estimates: Optional[List[Dict[str, Any]]],
    *,
    revenue_crosses_basis: bool = False,
    adjusted_eps: Optional[Dict[int, float]] = None,
) -> Dict[str, Any]:
    """The growth rates the report's TEXT cites (insight prompt, evidence, PDF, chat), measured
    over the bars the Future Forecast chart actually draws (`_timeline_window`).

    The old figure was the consensus CAGR over a 4-estimate window of the legacy module chart
    (PLUG: FY2026E-FY2029E, "22% annually") — a span drawn nowhere once the chart became the
    timeline, skipping the FY2025→FY2026 step and the last bar. Owner, 2026-11-14:
    - Revenue: the last REPORTED year → the last forecast year ("Last reported → last
      forecast"). Where reported and consensus revenue are different measures (a bank,
      `revenue_crosses_basis`) or nothing is reported, the first → last forecast year.
    - EPS: the same span when the reported years are ADJUSTED (`adjusted_eps`, the
      consensus's basis — 2026-11-14). On GAAP years, first → last forecast year only: GAAP
      against an adjusted consensus is not a growth rate.
    The SCORED rates (`c["revenue_cagr"]` / `c["eps_cagr"]`) are untouched ("Keep scores
    unchanged"). Every value is None when it cannot be measured."""
    out: Dict[str, Any] = {
        "revenue_cagr": None, "revenue_span": None, "eps_cagr": None, "eps_span": None,
    }
    _anchor, rows = _timeline_window(income, estimates, adjusted_eps=adjusted_eps)
    n_actual = sum(1 for r in rows if not r.is_forecast)
    if not rows or n_actual == len(rows) or any(r.is_forecast for r in rows[:n_actual]):
        return out  # no forecast column, or actuals and forecasts interleaved
    last = len(rows) - 1
    rev_first = n_actual - 1 if n_actual > 0 and not revenue_crosses_basis else n_actual
    out["revenue_cagr"], out["revenue_span"] = _span_cagr(rows, rev_first, last, "revenue")
    eps_first = (
        n_actual - 1 if n_actual > 0 and rows[n_actual - 1].eps_basis == "adjusted" else n_actual
    )
    out["eps_cagr"], out["eps_span"] = _span_cagr(rows, eps_first, last, "eps")
    return out


def _build_annual_timeline(
    income: Optional[List[Dict[str, Any]]],
    estimates: Optional[List[Dict[str, Any]]],
    *,
    revenue_crosses_basis: bool = False,
    currency: Any = None,
    adjusted_eps: Optional[Dict[int, float]] = None,
) -> List[Dict[str, Any]]:
    """One continuous yearly revenue+EPS series for the Earnings Timeline view:
    the last 5 reported ACTUAL years (is_forecast=False) followed GAPLESSLY by up
    to 5 forward analyst-estimate years (is_forecast=True).

    EPS since 2026-11-14 ("Switch to adjusted"): with `adjusted_eps` the reported years are
    the ADJUSTED figures the consensus is on (`_adjusted_annual_eps`), so the first forecast
    year's EPS change is measured like every other year's (ORCL FY2027E: 8.15 vs 7.63 =
    +6.8%), each reported row carries its GAAP figure as `eps_gaap_label`, and `eps_basis` is
    "adjusted". Without it (no four comparable quarters, a non-USD filer, a last year off its
    consensus) the rules below hold unchanged.

    This is the industry-standard forecast window — a short, deliberate past (not a
    company's whole history: Apple/Coca-Cola back to the 1990s is noise on a forecast
    chart) plus the forward consensus. Matches stockanalysis.com / Simply Wall St.
    Young names show only what exists (floor = first reported year / IPO); nothing is
    padded. Missing revenue/EPS/analyst-count values are PRESERVED as absent and
    surfaced as "N/A" downstream — never a misleading $0 or a hidden blank.

    Years are FISCAL years (see `_annual_timeline_rows`), so each row also carries its
    `period_end`: the label no longer equals a calendar year, and the price overlay is
    placed by period window, not by calendar year.

    EPS changes BASIS at the actual → forecast boundary: actual years are the income
    statement's GAAP `epsDiluted`, forecasts are the analyst consensus `epsAvg` (adjusted
    for most filers). The first forecast year's EPS YoY is therefore None — AVGO's GAAP
    $4.77 against a $10.00 consensus read as "+110%" growth — and every row says which
    basis it is on (`eps_basis`). Revenue is the same basis on both sides and keeps its YoY,
    except where `revenue_crosses_basis` says it is not: FMP's revenue for a bank is gross of
    the interest it pays while the consensus is net, so JPMorgan's FY2026 read -25.5% against
    a true +14.6% (2026-11-06). That first forecast row's revenue YoY is None; later rows are
    estimate against estimate and keep theirs (`_revenue_crosses_basis`).
    A YoY across a missing fiscal year is None too (it would be a 2-year change).

    Self-contained: its own divisor + YoY, independent of the curated forecast
    window in `_build_revenue_forecast_partial`. Reuses inputs the collector
    already fetched (no new FMP calls). Returns [] when there is no data.
    """
    # Window: last 5 actuals DISPLAYED, plus one older actual (when present) kept
    # ONLY as the leftmost bar's off-screen YoY anchor (so it still gets a % chip),
    # then up to 5 forecasts. The same window `_timeline_growth` measures.
    anchor, display_rows = _timeline_window(income, estimates, adjusted_eps=adjusted_eps)
    if not display_rows:
        return []
    rows_for_yoy = anchor + display_rows
    anchor_offset = len(anchor)  # index in rows_for_yoy where the DISPLAYED rows start

    max_rev = max((abs(r.revenue) for r in display_rows if r.revenue is not None), default=0.0)
    divisor = 1e12 if max_rev >= 1e12 else 1e9 if max_rev >= 1e9 else 1e6

    def _yoy(curr: Optional[float], prior: Optional[float]) -> Optional[float]:
        # abs(prior) so a NEGATIVE base (loss years — EPS/FCF for names like PLUG)
        # still yields a correctly-signed %: a narrowing loss reads positive, a
        # widening loss negative. Only a zero prior has no defined YoY.
        # THREE decimals: every reader rounds again (iOS "%.0f", the PDF "%+.1f", the prompt
        # ":+.0f"), and a 1-dp value rounded twice: PLUG FY2024's -29.453% became -29.5, then
        # "-30" (half-to-even) on the chip, one point off (2026-11-14).
        if curr is None or prior is None or prior == 0:
            return None
        return round((curr - prior) / abs(prior) * 100, 3)

    def _revenue_yoy(curr: Optional[float], prior: Optional[float]) -> Optional[float]:
        # The abs(prior) rule is for EPS loss years. Revenue at or below zero has no growth
        # rate: PLUG FY2021 read +639% against its FY2020 revenue of -$93M (2026-11-14).
        if curr is None or prior is None or prior <= 0 or curr < 0:
            return None
        return _yoy(curr, prior)

    series: List[Dict[str, Any]] = []
    for k in range(anchor_offset, len(rows_for_yoy)):
        row = rows_for_yoy[k]
        prior = rows_for_yoy[k - 1] if k > 0 else None
        if prior is not None and prior.fy != row.fy - 1:
            prior = None  # a gap year: no single-year change to measure
        prior_rev = prior.revenue if prior is not None else None
        # Reported → forecast. A GAAP actual → consensus EPS change is not a growth rate (see
        # the docstring); an ADJUSTED actual is on the consensus's basis, so it is one.
        boundary = prior is not None and row.is_forecast and not prior.is_forecast
        eps_crosses = boundary and prior is not None and prior.eps_basis != "adjusted"
        prior_eps = prior.eps if prior is not None and not eps_crosses else None
        if boundary and revenue_crosses_basis:
            prior_rev = None
        rev, eps = row.revenue, row.eps
        # The GAAP figure beside an adjusted one only where the two really differ
        # (`_ADJ_EPS_GAAP_DIFF_*`); never on an N/A year, which has nothing to set it beside.
        gaap = row.gaap_eps
        gaap_differs = (
            not row.is_forecast and row.eps_basis == "adjusted"
            and eps is not None and gaap is not None
            and abs(eps - gaap) > max(_ADJ_EPS_GAAP_DIFF_SHARE * abs(gaap), _ADJ_EPS_GAAP_DIFF_FLOOR)
        )
        series.append({
            "period": str(row.fy),
            "period_end": row.period_end,
            # 4 dp: at 2 dp NVDA's $26.9B bar beside a $1.21T maximum was stored as 0.03T,
            # drawn ~11% too tall (2026-11-14).
            "revenue": round(rev / divisor, 4) if rev else 0.0,
            "revenue_label": _signed_revenue_label(rev, currency),
            "revenue_yoy_pct": _revenue_yoy(rev, prior_rev),
            "eps": round(eps, 2) if eps else 0.0,
            "eps_label": _signed_eps_label(eps, currency),
            "eps_yoy_pct": _yoy(eps, prior_eps),
            "eps_basis": "consensus" if row.is_forecast else row.eps_basis,
            # The reported GAAP figure of an adjusted year that differs from it; None otherwise
            # (GAAP, forecast and N/A rows included). Not displayed (owner: "we don't need to
            # show GAAP anymore"): its presence is what makes iOS label the line "Adj. EPS".
            "eps_gaap_label": _signed_eps_label(gaap, currency) if gaap_differs else None,
            "revenue_analyst_count": row.revenue_analyst_count,
            "eps_analyst_count": row.eps_analyst_count,
            "is_forecast": row.is_forecast,
        })
    return series


# The price overlay's first column has no previous period end on the wire; its window
# opens this many days before its own end. iOS `EarningsTimelineChart` uses the same span.
_TIMELINE_FIRST_COLUMN_DAYS = 365


def _build_timeline_prices(
    historical: Any, annual_timeline: List[Dict[str, Any]],
    *, now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Weekly close series (last trading day per ISO week) spanning the Earnings
    Timeline's ACTUAL years, for its price overlay.

    EMBEDDED in the report so it's FROZEN at generation: the iOS panel used to
    fetch /earnings live for this line, which surfaced TODAY's prices (and newer
    quarters) on an OLD report — a point-in-time leak. Weekly (~52 pts/yr) draws a
    smooth line — far finer than the earlier monthly downsample — yet stays ~5x
    lighter than the full daily series and reads as smooth at the inline chart's
    width. Reuses `historical` the collector already fetched (no new FMP call);
    the date parsing runs ONCE here at generation, never on the iOS render path
    (which is why monthly's cheap string-slice bucketing isn't needed). [] when no
    data.

    The window opens at the first actual column's fiscal START (its period end minus
    one year) when every actual row carries `period_end`. Filtering on the CALENDAR year
    of the first label dropped NVDA's Feb–Dec prices of its first fiscal year (FY2022
    runs Feb 2021 – Jan 2022). Rows without `period_end` (older timelines) keep the
    calendar-year floor.

    Only SETTLED closes: FMP's EOD feed carries the current session's partial bar, which a
    report generated mid-session froze as its "last close" (2026-11-14). Rows dated after
    the current close cycle's day are skipped — the rule `_latest_completed_close` uses.
    """
    from app.services.ticker_report_cache import current_close_cycle_start
    from app.utils.market_hours import ET

    settled_through = current_close_cycle_start(now).astimezone(ET).date()
    actual_rows = [p for p in (annual_timeline or []) if not p.get("is_forecast")]
    if not actual_rows:
        return []
    ends = [_iso_day(p.get("period_end")) for p in actual_rows]
    if all(e is not None for e in ends):
        window_opens_after = min(ends) - timedelta(days=_TIMELINE_FIRST_COLUMN_DAYS)

        def _in_window(d: date) -> bool:
            return d > window_opens_after
    else:
        actual_years = [
            int(p["period"]) for p in actual_rows if str(p.get("period", "")).isdigit()
        ]
        if not actual_years:
            return []
        year_min = min(actual_years)

        def _in_window(d: date) -> bool:
            return d.year >= year_min

    weekly: Dict[Tuple[int, int], Tuple[str, float]] = {}  # (iso_year, iso_week) -> (date, close)
    for rec in _hist_list(historical):
        ds = (rec.get("date") or "")[:10]
        if len(ds) < 10:
            continue
        try:
            d = date.fromisoformat(ds)
        except ValueError:
            continue
        if not _in_window(d) or d > settled_through:
            continue
        close = _safe_float(rec, "close", _safe_float(rec, "price", 0.0))
        if close <= 0:
            continue
        iso = d.isocalendar()
        wkey = (iso[0], iso[1])  # ISO (year, week): a stable Mon–Sun bucket
        prev = weekly.get(wkey)
        if prev is None or ds > prev[0]:  # keep the latest close within the week
            weekly[wkey] = (ds, close)

    return [
        {"date": d, "price": round(c, 2)} for d, c in sorted(weekly.values())
    ]


def _forecast_analyst_count(
    income: Optional[List[Dict[str, Any]]],
    estimates: Optional[List[Dict[str, Any]]],
) -> Optional[int]:
    """How many analysts back the NEAREST forecast year — the max of FMP's
    `numAnalystsRevenue` / `numAnalystsEps` for the first fiscal year past the last
    reported one (the Earnings Timeline's first forecast column, via the same fiscal-year
    mapping). Shown as forecast attribution ("consensus of N analysts"). None when
    unavailable."""
    _actuals, forecasts = _annual_timeline_rows(income, estimates)
    if not forecasts:
        return None
    nearest = forecasts[0]
    nums = [c for c in (nearest.revenue_analyst_count, nearest.eps_analyst_count) if c]
    return max(nums) if nums else None


def _forecast_fiscal_label(est: Any, last_actual: Optional[_TimelineRow]) -> Optional[str]:
    """The fiscal-year label `_annual_timeline_rows` gives an analyst-estimate row: the last
    actual fiscal year plus the whole years between the two period ends (estimates carry no
    `fiscalYear`), else the row's own `annual_fiscal_year`. None when undatable."""
    from app.utils.period_labels import annual_fiscal_year

    if not isinstance(est, dict):
        return None
    end = _iso_day(est.get("date"))
    if end is None:
        return None
    last_end = _iso_day(last_actual.period_end) if last_actual is not None else None
    if last_actual is not None and last_end is not None:
        return str(last_actual.fy + round((end - last_end).days / 365.25))
    fy_key = annual_fiscal_year(est)
    return fy_key if fy_key.isdigit() else None


def _build_revenue_forecast_partial(
    estimates: List[Dict[str, Any]],
    revenue_cagr: Optional[float],
    eps_cagr: Optional[float],
    income: Optional[List[Dict[str, Any]]] = None,
    *,
    revenue_crosses_basis: bool = False,
    currency: Any = None,
    earnings: Any = None,
) -> Dict[str, Any]:
    # `earnings`: the collection's EarningsResponse, whose quarterly feed actuals give the
    # timeline's reported years their ADJUSTED EPS (`_adjusted_annual_eps`, 2026-11-14).
    # `revenue_cagr` / `eps_cagr` are the SCORED rates (the 4-estimate window below). The
    # wire's `cagr` / `eps_growth` — what the insight, the PDF and report chat print — are
    # measured over the timeline the chart draws (`_timeline_growth`) whenever it has a
    # forecast column; the scored ones are only the fallback for a report without one.
    # `currency`: the filer's reporting currency, for every money label ("CNY 1.0T").
    # Pick up to 4 forward projections plus the off-screen anchor (FY before
    # "current") for the leftmost bar's YoY chip. With fewer than 4 forward
    # years there is no anchor — see `_select_visible_forecast_window`.
    sorted_estimates, anchor = _select_visible_forecast_window(estimates, income=income)

    # Pick a single divisor across all bars so they're visually comparable.
    revs = [_est_revenue(est) for est in sorted_estimates]
    max_rev = max(revs) if revs else 0.0
    if max_rev >= 1e12:
        divisor = 1e12
    elif max_rev >= 1e9:
        divisor = 1e9
    else:
        divisor = 1e6

    def _yoy(curr: float, prior: float) -> Optional[float]:
        """YoY % change. Uses abs(prior) so a negative base (loss years) still
        yields a correctly-signed % (a narrowing loss reads positive). None only
        when prior is exactly zero (no defined YoY). Three decimals: readers round again
        (see `_build_annual_timeline`)."""
        if prior is None or prior == 0:
            return None
        return round((curr - prior) / abs(prior) * 100, 3)

    def _revenue_yoy(curr: float, prior: Optional[float]) -> Optional[float]:
        # Revenue at or below zero has no growth rate (abs(prior) is for EPS loss years).
        if prior is None or prior <= 0 or curr < 0:
            return None
        return _yoy(curr, prior)

    # Label each projection with the SAME fiscal year the Earnings Timeline gives that
    # estimate (`_forecast_fiscal_label`). `date[:4]` named HD's FY2026 estimate (ending
    # 2027-01-31) "2027" while the timeline bar said 2026, so the Stage B insight — built
    # from these labels — cited a year one ahead of the chart it sits under.
    adjusted_eps = _adjusted_annual_eps(income, estimates, earnings, currency=currency)
    timeline_actuals, _timeline_forecasts = _annual_timeline_rows(
        income, estimates, adjusted_eps=adjusted_eps,
    )
    last_actual = timeline_actuals[-1] if timeline_actuals else None

    projections: List[Dict[str, Any]] = []
    for i, est in enumerate(sorted_estimates):
        date_str = est.get("date") or ""
        period = _forecast_fiscal_label(est, last_actual) or (
            date_str[:4] if len(date_str) >= 4 else f"FY{i}"
        )
        rev = _est_revenue(est)
        eps = _est_eps(est)
        # Prior year is the previous visible projection, or the anchor
        # for the first visible year. With no anchor the first bar reads
        # against the last reported year, or null when that is not the prior year.
        if i == 0:
            prior_rev = _est_revenue(anchor) if anchor else None
            prior_eps = _est_eps(anchor) if anchor else None
            # No estimate row before the window: the first bar reads against the last REPORTED
            # revenue, only when that is the year before it (a filer behind on its reports
            # would print a multi-year change as YoY, which the timeline refuses too). EPS
            # stays None: a GAAP actual against a consensus figure is not a growth rate
            # (`crosses_basis`), Berkshire would show about -28%. Nor does revenue where it
            # changes basis too (`_build_annual_timeline`). An ADJUSTED reported EPS is on the
            # consensus's basis, so it is read (2026-11-14), as the timeline does.
            follows = (
                anchor is None and last_actual is not None
                and period == str(last_actual.fy + 1)
            )
            if follows and not revenue_crosses_basis:
                prior_rev = last_actual.revenue
            if follows and last_actual is not None and last_actual.eps_basis == "adjusted":
                prior_eps = last_actual.eps
        else:
            prior_est = sorted_estimates[i - 1]
            prior_rev = _est_revenue(prior_est)
            prior_eps = _est_eps(prior_est)
        projections.append({
            "period": period,
            "revenue": round(rev / divisor, 4) if rev else 0.0,
            "revenue_label": _format_revenue(rev, currency),
            "revenue_yoy_pct": _revenue_yoy(rev, prior_rev) if rev else None,
            "eps": round(eps, 2) if eps else 0.0,
            "eps_label": _signed_eps_label(eps, currency) if eps else f"{money_prefix(currency)}0",
            "eps_yoy_pct": _yoy(eps, prior_eps) if eps else None,
            "revenue_analyst_count": _int_or_none(est.get("numAnalystsRevenue")),
            "eps_analyst_count": _int_or_none(est.get("numAnalystsEps")),
            # The window holds forward fiscal years only, so every entry here
            # is an analyst estimate, never an actual.
            "is_forecast": True,
        })

    annual_timeline = _build_annual_timeline(
        income, estimates, revenue_crosses_basis=revenue_crosses_basis, currency=currency,
        adjusted_eps=adjusted_eps,
    )
    if any(row.get("is_forecast") for row in annual_timeline):
        growth = _timeline_growth(
            income, estimates, revenue_crosses_basis=revenue_crosses_basis,
            adjusted_eps=adjusted_eps,
        )
        shown_rev, rev_span = growth["revenue_cagr"], growth["revenue_span"]
        shown_eps, eps_span = growth["eps_cagr"], growth["eps_span"]
    else:
        shown_rev, rev_span, shown_eps, eps_span = revenue_cagr, None, eps_cagr, None

    return {
        # Required floats on the wire: 0.0 is how "no rate" arrives (narrative_prompts and
        # chat_context_resolver read it that way). The span says which bars a rate covers.
        "cagr": shown_rev if shown_rev is not None else 0.0,
        "cagr_span": rev_span,
        "eps_growth": shown_eps if shown_eps is not None else 0.0,
        "eps_growth_span": eps_span,
        "management_guidance": GUIDANCE_UNKNOWN,  # Stage A overlay sets a read only when a transcript existed
        "projections": projections,
        # Full GAPLESS yearly series (historical actuals + ALL forward estimates
        # after the last reported year) for the "Earnings Timeline" sheet —
        # independent of the curated `projections` window above (own divisor +
        # YoY). The module chart keeps using `projections`; the sheet uses this.
        "annual_timeline": annual_timeline,
        "forecast_analyst_count": _forecast_analyst_count(income, estimates),
        "guidance_quote": None,         # AI fills via Stage A (PR 6)
        "guidance_speaker": None,       # AI fills via Stage A (PR 6)
        "guidance_period": None,        # AI fills via Stage A (PR 6)
        "insight": None,                # Stage B fills (revenue_forecast_insight)
    }


def _build_insider_sections(
    insider_trades: List[Dict[str, Any]],
    *,
    unavailable: bool = False,
    symbol: str = "",
    close_on: Optional[Callable[[str], Optional[float]]] = None,
    splits: Iterable[Dict[str, Any]] = (),
    split_close_on: Optional[Callable[[str], Optional[float]]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Aggregate the last 12 months of real insider trades.

    ``splits`` restates each line's share COUNT in today's shares (never its dollars, which are
    price x shares as filed): SNDK's table added pre- and post-split shares and printed 119K
    shares for $137.0M.

    Sentiment is derived from net dollar value (buys − sells), not raw
    counts — a single $50M sell from the CEO outweighs three $100K
    buys from junior officers. When no trades are available, returns
    honest zeros + neutral status.

    ``unavailable`` (the insider fetch failed — `_settle_insider_rows`) is NOT "no trades":
    the section carries ``unavailable: True`` (iOS says the data couldn't be loaded instead
    of "no insider buys or sells") and the vital is UNMEASURED (score None, renormalised out
    of every persona's overall score) rather than a neutral 5 computed from nothing.

    Returns (insider_data_partial, insider_vital_partial). The partial
    insider_data only lacks `ownership_note`, and the partial vital
    only lacks `key_insight` — both filled in `assemble_report`.
    """
    if unavailable:
        # NO transaction rows (not zero rows): every reader that ignores `unavailable` —
        # the PDF, report-chat grounding, an app build older than the flag — would print or
        # narrate "Buys 0 / Sells 0" as measured. The timeframe carries the message, because
        # it is the caption every shipped iOS build already prints.
        return (
            {
                "sentiment": "neutral",
                "timeframe": "Insider data couldn't be loaded",
                "transactions": [],
                "ownership_note": None,
                "unavailable": True,
            },
            {
                "score": {"value": None, "status": "neutral"},
                "sentiment": "neutral",
                "net_activity": "Unavailable",
                "buy_count": 0,
                "sell_count": 0,
                "key_insight": None,
            },
        )

    # 12-month window so the aggregate matches the 12-mo flow chart + the
    # recent-transactions list shown alongside it (was 90 days, which disagreed
    # with the chart's timeline). The shared date-string cutoff: every insider surface
    # compares the same string, so a trade on the cutoff day is in or out everywhere.
    cutoff = insider_window_cutoff()

    def _is_in_window(t: Dict[str, Any]) -> bool:
        date_str = insider_row_date(t)
        try:
            datetime.strptime(date_str, "%Y-%m-%d")
        except (ValueError, TypeError):
            return False
        return date_str >= cutoff

    recent = [t for t in distinct_trades(insider_trades) if _is_in_window(t)]

    # Match HoldersService Smart Money classification: keep only the issuer's stock
    # (`is_equity_line` — common AND ordinary shares; a "common stock" substring test here
    # dropped every "Ordinary Shares" filer, e.g. NYAX's CEO buys, and kept warrants)
    # + only Informative trades (open-market P-Purchase / pure S-Sale).
    # Drops RSU vesting, option exercises, tax withholding, gifts — i.e.
    # compensation mechanics that don't carry sentiment signal. Without
    # this, the report's buy/sell counts disagree with the Holders tab.
    buys: List[Dict[str, Any]] = []
    sells: List[Dict[str, Any]] = []
    for t in recent:
        if not is_equity_line(t.get("securityName")):
            continue
        classification = classify_insider_transaction(
            t.get("transactionType") or ""
        )
        if not is_informative(classification):
            continue
        if classification == "Informative Buy":
            buys.append(t)
        else:  # "Informative Sell"
            sells.append(t)

    def _aggregate(rows: List[Dict[str, Any]]) -> Tuple[float, float, bool, int]:
        """(today's shares in `symbol`'s class, dollars, any estimated, unpriced row count)."""
        shares = 0.0
        value = 0.0
        estimated = False
        unpriced = 0
        for r in rows:
            shares += insider_row_shares(
                r, symbol=symbol, splits=splits, close_on=split_close_on,
            )
            dollars, how = insider_row_value(r, symbol=symbol, close_on=close_on)
            value += dollars
            estimated = estimated or how == VALUE_ESTIMATED
            unpriced += how == VALUE_UNPRICED
        return shares, value, estimated, unpriced

    buy_shares, buy_value, buy_estimated, buy_unpriced = _aggregate(buys)
    sell_shares, sell_value, sell_estimated, sell_unpriced = _aggregate(sells)
    unpriced_rows = buy_unpriced + sell_unpriced

    def _value_text(value: float, estimated: bool, unpriced: int) -> str:
        """A filed total prints as itself and `~` marks one with a close in it, so an estimate
        can never read as a filed figure on the card or in a prompt. A side holding a row
        nobody can value has no total: a partial sum is a floor, not an estimate."""
        if unpriced:
            return "N/A"
        text = _format_currency_short(value)
        return f"~{text}" if estimated else text

    # Sentiment from net dollar value (threshold: $100K to ignore noise). A row with no value
    # is an unknown amount that could flip the sign, so no verdict is stated from a partial sum.
    net = buy_value - sell_value
    if unpriced_rows:
        sentiment, status, net_label = "neutral", "neutral", "Balanced"
    elif net > 1e5:
        sentiment, status, net_label = "positive", "good", "Net Buying"
    elif net < -1e5:
        sentiment, status, net_label = "negative", "critical", "Net Selling"
    else:
        sentiment, status, net_label = "neutral", "neutral", "Balanced"

    # Trades and people, not Form 4 lines: one order filled at ten prices is one sale. Shares and
    # dollars above still add up every line.
    buy_count, buyers = count_insider_trades(buys)
    sell_count, sellers = count_insider_trades(sells)
    transactions = [
        {
            "type": "Buys",
            "count": buy_count,
            "people": buyers,
            "shares": _format_shares_short(buy_shares),
            "value": _value_text(buy_value, buy_estimated, buy_unpriced),
        },
        {
            "type": "Sells",
            "count": sell_count,
            "people": sellers,
            "shares": _format_shares_short(sell_shares),
            "value": _value_text(sell_value, sell_estimated, sell_unpriced),
        },
    ]

    insider_data_partial = {
        "sentiment": sentiment,
        "timeframe": "Last 12 Months",
        "transactions": transactions,
        "ownership_note": None,  # AI fills
        "_window_start": cutoff,  # read and removed in `assemble_report`
    }

    # Vital score — ASYMMETRIC, centered at 5 (neutral). Insider BUYING is an
    # informative bullish signal (insiders rarely buy except on conviction) → reward
    # it fully (5 → 10). Insider SELLING is mostly NOISE at healthy companies —
    # routine comp/diversification, not a distress signal — and is empirically weak
    # at predicting returns, so penalize it only mildly and floor at 3 (NOT 1). The
    # old symmetric `5 + ratio*5` scored every net-seller ~1, dragging 84% of real
    # companies (incl. NVDA/MSFT/every successful name where execs sell vested comp)
    # to the bottom and capping the headline score. No informative transactions in
    # the window, or a row that cannot be valued → UNMEASURED (None) so
    # compute_quality_score renormalizes it out.
    if unpriced_rows:
        score = None
    elif (buy_value + sell_value) > 0:
        ratio = (buy_value - sell_value) / (buy_value + sell_value)
        raw = 5.0 + ratio * 5.0 if ratio >= 0 else 5.0 + ratio * 2.0
        # Defensive: a non-finite raw must DROP OUT (None), never let the
        # max/min clamp silently resolve a NaN to a fake bullish 10.0. _safe_float
        # already strips non-finite upstream; this mirrors _card_weighted_to_score10.
        score = max(3.0, min(10.0, round(raw, 1))) if math.isfinite(raw) else None
    else:
        score = None

    insider_vital_partial = {
        "score": {"value": score, "status": status},
        "sentiment": sentiment,
        "net_activity": net_label,
        "buy_count": buy_count,
        "sell_count": sell_count,
        "estimated_value": buy_estimated or sell_estimated,
        "unpriced_rows": unpriced_rows,
        "key_insight": None,  # AI fills
    }

    return insider_data_partial, insider_vital_partial


# Shared with the Holders activity list (`_insider_common.clean_role_title`).
_clean_role_title = clean_role_title


_CFO_ROLE_RE = re.compile(r"\bcfo\b|chief financial|principal financial")
_COO_ROLE_RE = re.compile(r"\bcoo\b|chief operat")
_PRESIDENT_ROLE_RE = re.compile(r"(?<!vice )(?<!vice-)president")
_DEPUTY_ROLE_RE = re.compile(
    r"\b(?:deputy|vice|assistant|associate|regional|divisional|division|segment)[\s-]+"
    r"(?:cfo|coo|chief\s+(?:financial|operat))"
    r"|\b(?:to|of)\s+the\s+(?:cfo|coo|president|chief\s+(?:financial|operat))"
)


def _role_rank(cleaned_title: str, raw_type: str, *, ceo: bool = False) -> int:
    """Numeric priority for ordering the Officers sub-section
    (lower = higher in the list). Pulls CEO/CFO/COO/President to the
    top regardless of share count, then other C-level, then other
    officers, then directors-only.

    ``ceo`` is `_insider_common.is_ceo_role` on the raw FMP title — the SAME CEO rule as the
    Home CEO Buys card. Without it only a title of exactly "CEO" or one containing "chief
    executive" ranked first: NYAX's "CEO, Co Founder & Chairman" matched "chair" (5) and was
    listed below its CFO, COO and President.
    """
    title_l = (cleaned_title or "").lower()
    type_l = (raw_type or "").lower()
    # A former or incoming officer, or someone else's deputy, never takes a C-level slot.
    sitting = not _NOT_SITTING_RE.search(title_l)

    if ceo or (sitting and ("chief executive" in title_l or title_l == "ceo")):
        return 1
    if sitting and not _DEPUTY_ROLE_RE.search(title_l):
        # Filed abbreviations ("EVP & CFO", "SVP, COO") rank as the role they name
        # (2026-12-20: they fell to 10 and the CFO dropped off a five-row list).
        if _CFO_ROLE_RE.search(title_l):
            return 2
        if _COO_ROLE_RE.search(title_l):
            return 3
        if _PRESIDENT_ROLE_RE.search(title_l):
            return 4
    if "chair" in title_l:
        return 5
    if sitting and "chief" in title_l:
        return 6
    # Directors above rank-and-file officers — governance role (hire/fire
    # CEO, approve strategy) is material even when they have no officer tag.
    if "director" in type_l:
        return 7
    if "officer" in type_l:
        return 10
    return 99


def _roster_rank(row: Dict[str, Any]) -> int:
    """`_role_rank` of one roster row, which carries FMP's raw `typeOfOwner` as `title`."""
    raw = row.get("title") or row.get("typeOfOwner")
    return _role_rank(_clean_role_title(raw), row.get("typeOfOwner") or "", ceo=is_ceo_role(raw))


def _filer_key(name: Any) -> str:
    """Identity key for matching a 13G filer to a Form 4 roster entry.

    Name is the ONLY identifier the two sources share — roster rows are derived from
    `reportingName` and carry no CIK — so this normalizes away the formatting that
    differs between them: case, punctuation, and "Last First" vs "First Last" (EDGAR
    emits both). Sorting the tokens makes the comparison order-insensitive, which is
    what lets "ELLISON LAWRENCE J" match "Lawrence J. Ellison".
    """
    text = normalize_insider_name(name) if name else ""
    if not text:
        return ""
    tokens = [t for t in re.split(r"[^a-z0-9]+", text.lower()) if len(t) > 1]
    return " ".join(sorted(tokens))


def _holder_key(name: Any) -> str:
    """`_filer_key` for Key Management, used on BOTH sides of the match. When only a surname is
    left ("J.R. Simplot") the initials are kept: a surname alone is no identity, and a key built
    for the filing only would list the same person twice."""
    key = _filer_key(name)
    if not key or len(set(key.split()) - _KM_NAME_SUFFIXES) >= 2:
        return key
    tokens = [t for t in re.split(r"[^a-z0-9]+", str(name).lower()) if t]
    return " ".join(sorted(tokens))


def _holders_detail(out: Any, name: str) -> Any:
    """One field of the `ownership_detail` of the Holders build this collection holds, or None."""
    detail = getattr(getattr(out, "holders_response", None), "ownership_detail", None)
    return getattr(detail, name, None)


def _closes_in_todays_shares(out: Any) -> List[Dict[str, Any]]:
    """The daily closes in the shares the quote counts. On a split's first morning FMP's history
    still stands in the old ones: beside such a close a restated holding was ten times its dollars
    off, and a filing made in the new shares read as one from before the split."""
    rows = [r for r in _hist_list(out.historical) if isinstance(r, dict)]
    return history_in_todays_shares(rows, out.quote, session_trading_date())[0]


def _known_splits(out: Any) -> List[Dict[str, Any]]:
    """The splits to restate a balance or a 13D/13G filing for: this collection's own look-ups, the
    one asked only when a filed price gives a split away and the running quarter's, and what the
    Holders build it holds found (`share_splits`, [] for an ADR). `split_steps` counts one split
    named twice once."""
    return [*(out.insider_split_rows or ()), *(out.running_split_rows or ()),
            *(_holders_detail(out, "share_splits") or ())]


def _holders_percent_base(out: Any) -> Optional[float]:
    """The count the insiders' percentages of that Holders build are a share of, in the shares
    `_known_splits` restates a balance to. The build can be a day old: one of the evening before a
    10-for-1 knows of no split, and with the one this collection found 8% of a company read 80%."""
    base, day = _holders_detail(out, "percent_base"), _holders_detail(out, "percent_base_day")
    if not base or not day:
        return None
    return base * math.prod(
        ratio for first, ratio in new_split_steps(
            _known_splits(out), _holders_detail(out, "share_splits")) if first > day)


def _ads_ratio_of(
    out: Any, insider_rows: List[Dict[str, Any]], close_on: Callable[[str], Optional[float]],
) -> Optional[float]:
    """How many of the ordinary shares its filings count one US share of this company is: 1.0 unless
    it is an ADR, None when an ADR's filings do not tell (`read_ads_ratio`). Read again here: the
    Holders build of this collection can be a day old. On the morning a US share came to stand for
    ten shares instead of one, the page's one beside today's price made $8.0B of $800M. Any ratio but
    that build's gives None, so its `_holders_percent_base` always counts these shares.

    That build also looked for the splits of the US share. None when it could not, at a company where
    one is not ruled out. Without the build (or without its quote) nobody did: the report is its
    buyer's alone."""
    on_page, splits = _holders_detail(out, "is_adr"), _holders_detail(out, "ads_splits")
    if on_page is not True and (out.profile or {}).get("isAdr") is not True:
        return 1.0
    if on_page and splits is None:
        return None
    return read_ads_ratio(
        insider_rows, close_on, splits, out.ticker,
        None if on_page is None else _holders_detail(out, "ads_ratio"))


def _share_count_not_confirmed(out: Any) -> bool:
    """Do the Holders answer and the company itself count different shares? They do around a split:
    the company's count can be days late, the split can still be to come (FMP divides its older
    closes twice in the days around one), or no look could name it. An insider's figures can then
    be off by the split, and nobody but this buyer gets the report. With one of the two counts
    missing, a split of the last week is enough. The company's count of an ADR is of US shares, the
    other one of the ordinary shares they stand for."""
    base, count = _holders_percent_base(out), company_count(out.quote, out.profile)
    if base and count:
        return not same_count(base / (_holders_detail(out, "ads_ratio") or 1.0), count)
    week_ago = (datetime.now(timezone.utc).date() - timedelta(days=7)).isoformat()
    return any(day > week_ago for day, _ in split_steps(_known_splits(out)))


def _key_management_roster(
    out: Any, insider_rows: List[Dict[str, Any]], issuer_cik: Any, ceo_name: Any = None,
    close_on: Optional[Callable[[str], Optional[float]]] = None,
) -> List[Dict[str, Any]]:
    """Key Management's officer roster — ONE source with the Holders tab's Top 10 and Ask Cay
    AI (2026-10-08): each person's direct holding after their latest Form 4, or every class of
    somebody who holds two (`roster_from_holdings`), never the first raw Form 4 row per name (an
    RSU line read 984,380 for CRWV's Venturo beside chat's 302,526).

    Read from the Holders build this collection already holds (`holders_response`, the very
    object the chat tool reads) when it carries the holdings; otherwise derived here from this
    collection's own prepared rows (`insider_holdings_from_rows` — the same derivation; the
    holders object can arrive without them, and `ownership_detail` is excluded from every
    `model_dump`). An unavailable insider fetch, or rows naming several issuers with no issuer
    CIK to tell them apart, give an EMPTY roster — never the raw one. Officers with no direct
    figure — an ambiguous or possibly-stale balance, or stock held only through a trust or
    entity — stay listed with an unknown count ("—"), and so does anyone who filed in the
    trailing window on another line (options, RSUs) or past the holdings' people cap
    (`_km_unlisted`): Key Management lists officers by ROLE, so the CEO never vanishes while
    junior officers stay. People who have left are taken off (`_km_current`; `ceo_name` is the
    company profile's CEO, who always stays). Never raises."""
    detail = getattr(getattr(out, "holders_response", None), "ownership_detail", None)
    holdings = getattr(detail, "insider_holdings", None) if detail is not None else None
    ticker = getattr(out, "ticker", "?")
    try:
        if holdings is not None:
            roster = roster_from_holdings(holdings, include_unknown=True, symbol=out.ticker)
            return _km_current(out, roster, issuer_cik, ceo_name)
        if getattr(out, "insider_unavailable", False):
            logger.warning(
                "[report-key-management] %s: insider rows unavailable — no officer holdings "
                "(never the raw roster)", ticker,
            )
            return []
        if _normalize_cik(issuer_cik) is None:
            issuers = {
                cik for cik in (_normalize_cik(r.get("companyCik"))
                                for r in insider_rows or [] if isinstance(r, dict))
                if cik
            }
            if len(issuers) > 1:
                logger.warning(
                    "[report-key-management] %s: no issuer CIK and the insider rows name %d "
                    "issuers — officer holdings withheld", ticker, len(issuers),
                )
                return []
        built = insider_holdings_from_rows(
            insider_rows or [], close_on=close_on, symbol=out.ticker)
        roster = roster_from_holdings(built, include_unknown=True, symbol=out.ticker)
        return _km_current(out, roster, issuer_cik, ceo_name)
    except Exception:  # noqa: BLE001 — Key Management falls back to its CEO row, never a 500
        logger.exception("[report-key-management] %s: roster derivation FAILED", ticker)
        return []


def _km_current(
    out: Any, roster: List[Dict[str, Any]], issuer_cik: Any, ceo_name: Any,
) -> List[Dict[str, Any]]:
    """The holdings roster and this year's other filers, without the people who have left:
    Intel's list showed Patrick Gelsinger as CEO beside Lip-Bu Tan (2026-12-27)."""
    return without_former_insiders(
        roster + _km_unlisted(out, roster, issuer_cik),
        getattr(out, "insider_trades", None), issuer_cik,
        ceo_name=ceo_name, symbol=getattr(out, "ticker", "?"),
    )


def _km_unlisted(
    out: Any, roster: List[Dict[str, Any]], issuer_cik: Any,
) -> List[Dict[str, Any]]:
    """This issuer's filers in the trailing insider window that the holdings roster does not
    name (only option / RSU lines, or past its people cap) — unknown counts, never a figure
    from a derivative line. The collection's RAW window rows (`insider_trades`, every security
    line), issuer-filtered; withheld (logged) when no issuer CIK can tell several issuers
    apart. Raises only through the caller's guard."""
    from app.services._insider_common import filter_issuer_rows

    raw = getattr(out, "insider_trades", None)
    if not isinstance(raw, list) or not raw:
        return []
    rows, _ = filter_issuer_rows(raw, issuer_cik)
    if _normalize_cik(issuer_cik) is None:
        issuers = {cik for cik in (_normalize_cik(r.get("companyCik")) for r in rows) if cik}
        if len(issuers) > 1:
            logger.warning(
                "[report-key-management] %s: no issuer CIK and the raw insider rows name %d "
                "issuers — filers outside the holdings roster withheld",
                getattr(out, "ticker", "?"), len(issuers),
            )
            return []
    names = [r.get("display_name") or r.get("owner") for r in roster if isinstance(r, dict)]
    return unlisted_filers(rows, names, since=insider_window_cutoff())


# ── 13D/13G filings behind Key Management (2026-12-20) ────────────────────────────
# FMP returns every filing a holder ever made. Shown unfiltered, a 2001 filing was printed as
# today's Top Holder at today's price (Gordon Moore on INTC, J.R. Simplot on MU).
_KM_RECENT_DAYS = 730                # 24 months: an older filing needs other proof
_KM_AGREE_RATIO = 1.5                # filed percent vs shares / shares outstanding
_KM_MIN_STAKE_PCT = 5.0              # the 13D/13G threshold itself
_KM_MIN_COMPUTED_PCT = 1.0
_KM_NAME_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv"})
# What may follow a comma in a name filed first-name first. No bare "V": "Smith, V" is a surname
# and an initial.
_KM_TRAILING_RE = re.compile(
    r"(?:jr|sr|ii|iii|iv|2d|3d|2nd|3rd|4th|md|phd|esq|cpa|cfa|(?:as)?trustee)", re.I,
)


def _km_pct_agrees(filed: Optional[float], computed: Optional[float]) -> bool:
    if not filed or not computed:
        return False
    return max(filed, computed) / min(filed, computed) <= _KM_AGREE_RATIO


def _same_person(a: str, b: str) -> bool:
    """Two name keys (space-joined tokens) that read as one person: one name's tokens inside the
    other's ("William Marshall" / "William Spencer Marshall"), at least two of them shared, and
    the same Jr/Sr/II/III."""
    ta, tb = frozenset(a.split()), frozenset(b.split())
    if ta & _KM_NAME_SUFFIXES != tb & _KM_NAME_SUFFIXES:
        return False
    ta, tb = ta - _KM_NAME_SUFFIXES, tb - _KM_NAME_SUFFIXES
    return min(len(ta), len(tb)) >= 2 and (ta <= tb or tb <= ta)


def _merge_name_variants(by_name: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """One filing per person when a holder filed under several spellings: the newest wins, so an
    exit filed as "William Marshall" still removes the older "William Spencer Marshall". Only
    when every spelling in the group fits every other one: "John Smith" beside both "John Adam
    Smith" and "John Brian Smith" names neither, and nothing is merged."""
    groups = {
        key: frozenset(o for o in by_name if o == key or _same_person(key, o)) for key in by_name
    }
    return {
        key: entry for key, entry in by_name.items()
        if any(groups[o] != groups[key] for o in groups[key])
        or key == max(groups[key], key=lambda o: (by_name[o]["_order"], o))
    }


# Whose shares a 13D/13G row reports (2026-12-28). A manager and the person who controls it sign
# ONE filing with the same count, so the shares Fidelity's funds hold for their customers read
# "Abigail P. Johnson, $1.3B". These "type of reporting person" codes hold other people's money:
# adviser, holding company, fund, insurer, bank, broker, benefit plan, savings association.
_KM_MANAGER_CODES = frozenset({"IA", "HC", "IV", "IC", "BK", "BD", "EP", "SA"})
_KM_SAME_STAKE = 0.9                 # the same shares: one count is at least 90% of the other
_KM_SAME_COUNT = 0.99                # the same count: within 1%
# An entity that only controls the holder is named when nothing else reports the stake.
_KM_CONTROL_ENTITY_RE = re.compile(r"\b(?:gp|general partner|manager|trustee)\b", re.I)
_KM_OWN_VOTE = 0.1                   # below this share of the votes, the stake is the entity's
_KM_OWNER_BOX_RE = re.compile(r"\b10(?: percent|%) owner\b\W*", re.I)
# A Form 4 "10 percent owner" box with no office beside it: a stake, not a role.
_KM_OWNER_ONLY_RE = re.compile(r"10(?: percent|%) owner\W*", re.I)
# A seat on the board, that box, or both: nobody who runs the company.
_KM_NO_OFFICE_RE = re.compile(r"(?:(?:director|10(?: percent|%) owner)\W*)+", re.I)
_KM_SEVERAL = "several entities"
_KM_VOTES_SHARED = ", votes shared with others"
# What three lines of the app's row hold on the narrowest phone, a role in capitals included
# (`ReportKeyManagementTable.swift`).
_KM_TITLE_CHARS = 70


def _reporting_codes(row: Dict[str, Any]) -> Set[str]:
    return set(re.findall(r"[A-Z]+", str(row.get("typeOfReportingPerson") or "").upper()))


def _filed_shares(row: Dict[str, Any]) -> float:
    """The aggregate stake when the row carries it: a founder holding through a trust has
    little SOLE voting power."""
    shares = _safe_float(row, "amountBeneficiallyOwned")
    return shares if shares > 0 else _safe_float(row, "soleVotingPower")


def _schedule_id(row: Dict[str, Any]) -> str:
    """One 13D/13G document: its address, else the second it was accepted. A bare day names no
    document (hundreds of 13Gs land on one day), so such a row stands alone ("")."""
    url = row.get("url")
    if isinstance(url, str) and url.strip():
        return url.strip()
    accepted = str(row.get("acceptedDate") or "").strip()
    return f"{row.get('filingDate')} {accepted}" if ":" in accepted else ""


def _signs_for_manager(row: Dict[str, Any], shares: float, others: List[Dict[str, Any]]) -> bool:
    """True when the shares are a manager's customers' and the person only signs for the
    manager: the same document reports them for the firm too, or the person has no vote on
    any of them. All four power boxes at 0 is a form left blank (a real 5.9% holder of CRMD
    files it so) and says nothing."""
    if any(
        _reporting_codes(other) & _KM_MANAGER_CODES
        and _filed_shares(other) >= _KM_SAME_STAKE * shares
        for other in others
    ):
        return True
    votes = [holding_value(row.get(k)) for k in ("soleVotingPower", "sharedVotingPower")]
    disposal = [
        holding_value(row.get(k)) for k in ("soleDispositivePower", "sharedDispositivePower")
    ]
    return votes == [0.0, 0.0] and disposal != [0.0, 0.0]


def _entity_name(row: Dict[str, Any]) -> str:
    """The partnership, company or trust a 13D/13G row reports for, as filed. "" for a person, a
    page header or a loose word (both have been served as filers)."""
    raw = row.get("nameOfReportingPerson")
    name = " ".join(re.sub(r"\([^)]*\)", " ", raw).split()) if isinstance(raw, str) else ""
    return name if "IN" not in _reporting_codes(row) and _ENTITY_RE.search(name) else ""


def _count_match(a: Optional[float], b: Optional[float]) -> float:
    """The smaller share count over the larger one, 0 when either is missing."""
    return min(a, b) / max(a, b) if a and b else 0.0


def _votes_few_alone(entry: Dict[str, Any]) -> bool:
    """True when less than a tenth of the votes are the person's own."""
    return (entry["sole"] or 0.0) < _KM_OWN_VOTE * entry["shares"]


def _held_through(entry: Dict[str, Any], others: List[Dict[str, Any]]) -> str:
    """Who holds the shares a person reports, read from the other rows of the same document: the
    partnership, company or trust with the same shares, as filed; "several entities" when smaller
    ones add up to them; else "".

    The count must be within 1% of the person's, or of the votes they share: one filing can cover
    a dozen funds, and at AKTS another signer's fund had 95% as many shares as Luke Evnin. A
    partnership before its "GP" entity, then the shortest name."""
    shares = entry["shares"]
    found = []
    smaller: Dict[str, float] = {}
    for other in others:
        name, codes, held = _entity_name(other), _reporting_codes(other), _filed_shares(other)
        if not name or codes & _KM_MANAGER_CODES or held <= 0:
            continue
        if held < shares:
            smaller[other["nameOfReportingPerson"]] = held       # a row is at times served twice
        match = _count_match(held, shares)
        if match >= _KM_SAME_STAKE and (
            max(match, _count_match(held, entry["shared"])) >= _KM_SAME_COUNT
        ):
            found.append(
                (bool(_KM_CONTROL_ENTITY_RE.search(name)), "PN" not in codes, len(name), name)
            )
    if found:
        return min(found)[-1]
    # Never for somebody who votes a tenth alone: a company and its parent report the same shares,
    # so the rows can add up although a third is held directly (Jorge Mas at MTZ).
    several = len(smaller) > 1 and sum(smaller.values()) >= _KM_SAME_STAKE * shares
    return _KM_SEVERAL if several and _votes_few_alone(entry) else ""


def _same_block(shown: Dict[str, Any], other: Dict[str, Any]) -> bool:
    """True when two people of ONE document report the same shares: the block they vote
    together is (almost) all the second one has, or the counts are equal and at least one of
    them does not vote theirs alone."""
    if not shown["document"] or shown["document"] != other["document"]:
        return False
    if other["shared"] and other["shared"] == shown["shared"]:
        return other["shared"] >= _KM_SAME_STAKE * other["shares"]
    return shown["shares"] == other["shares"] and not (shown["sole"] and other["sole"])


def _one_row_per_stake(
    filings: Dict[str, Dict[str, Any]], listed: List[str],
) -> Dict[str, str]:
    """{filer: the filer whose row already shows the same shares}. Three trustees of one trust
    are one stake, not three (Rocket Lab's CEO, his wife and their lawyer, 46.0M each). The
    one on the officer list is shown (`listed`, best role first), else the largest, else the
    first filed."""
    rank = {key: n for n, key in enumerate(listed)}
    ordered = sorted(
        filings,
        key=lambda k: (rank.get(k, len(rank)), -filings[k]["shares"], filings[k]["_seq"]),
    )
    shown: List[str] = []
    folded: Dict[str, str] = {}
    for key in ordered:
        host = next((k for k in shown if _same_block(filings[k], filings[key])), None)
        if host is None:
            shown.append(key)
        else:
            folded[key] = host
    return folded


def _printed_pct(entry: Dict[str, Any]) -> float:
    """The percent the holder's row prints: the filed one, or shares / shares outstanding when the
    two disagree (one share class, or an old share count). With `unit_unknown` the row prints none,
    and its title says no more than the smaller one."""
    if entry["agrees"] or entry["computed"] is None:
        return entry["pct"] or 0.0
    if entry["unit_unknown"] and entry["pct"]:
        return min(entry["computed"], entry["pct"])
    return entry["computed"]


def _stake_words(entry: Dict[str, Any], room: int) -> str:
    """"10% Owner", "5%+ Owner through Neos Partners, LP" or, when the row prints less than 5%,
    "shares held through Critical Minerals Trust". A name too long for `room` is cut at a word."""
    stake, entity = _printed_pct(entry), entry["through"]
    size = "10% Owner" if stake >= 10 else "5%+ Owner" if stake >= _KM_MIN_STAKE_PCT else ""
    if not entity:
        return size or "Shareholder"
    words = f"{size or 'shares held'} through "
    room = max(room - len(words), len(_KM_SEVERAL))
    if len(entity) > room:
        entity = entity[:room - 1].rsplit(" ", 1)[0].rstrip(" ,&") + "…"
    return words + entity


def _holder_title(
    key: str, filings: Dict[str, Dict[str, Any]], folded: Dict[str, str],
) -> str:
    """The title of a holder with no role in the company: "10% Owner through Neos Partners, LP",
    "5%+ Owner, shared with 2 others", "5%+ Owner, votes shared with others"."""
    entry = filings[key]
    others = sum(
        1 for other, host in folded.items()
        if host == key and filings[other]["shares"] >= _KM_SAME_STAKE * entry["shares"]
    )
    end = _KM_VOTES_SHARED if _votes_shared(entry) else ""
    if others:
        end = f", shared with {others} other{'s' if others != 1 else ''}"
    return _stake_words(entry, _KM_TITLE_CHARS - len(end)) + end


def _votes_through_entity(entry: Dict[str, Any]) -> bool:
    """True when the shares are (almost) all somebody else's to vote: the filing names the entity
    and the person alone votes less than a tenth of them."""
    return bool(entry["through"]) and _votes_few_alone(entry)


def _votes_shared(entry: Dict[str, Any]) -> bool:
    """True when nearly every vote is shared and the filing names no entity: whose shares these
    are is not known (one director's 503M at SpaceX, none of them his to vote alone)."""
    return (
        not entry["entities"] and _votes_few_alone(entry)
        and (entry["shared"] or 0.0) >= _KM_SAME_STAKE * entry["shares"]
    )


def _role_and_stake(role: str, entry: Dict[str, Any]) -> str:
    """The title of an officer or director whose listed stake an entity holds: "director, 10%
    Owner through Public Investment Fund". Lucid's card gave one director $802M of Saudi Arabia's
    state fund's shares under his own name (2026-12-28)."""
    office = _KM_OWNER_BOX_RE.sub("", role).strip(" ,:;")
    office = f"{office}, " if office else ""
    return office + _stake_words(entry, _KM_TITLE_CHARS - len(office))


def _beneficial_filings(
    rows: Any, shares_outstanding: float, today: date, symbol: str = "",
    splits: Sequence[Dict[str, Any]] = (), ads_ratio: Optional[float] = 1.0,
) -> Dict[str, Dict[str, Any]]:
    """The newest usable 13D/13G filing per individual filer, keyed by their normalized NAME
    (`_filer_key`). ⚠️ Never by the row's `cik`: that is the ISSUER's, so one key held every
    holder of the company and one person's exit filing erased the others (2026-12-20).

    Newest first, filtered after: an exit filing reports 0 shares, so dropping zero rows
    BEFORE picking the newest revived the older positive filing. An undated row never wins
    over a dated one. Each entry: ``shares``, ``pct`` (the filed percent or None),
    ``computed`` (shares / shares outstanding, or None), ``agrees``, ``recent``, ``name``,
    ``entities`` (the document names one), ``through`` (who holds the shares, `_held_through`)
    and what `_same_block` reads.
    Somebody whose newest filing only signs for a manager is left out: those shares belong to
    the manager's customers. A filing from before one of the `splits` is counted in today's
    shares, like the price and the share count it is set beside.

    `unit_unknown`: one US share is `ads_ratio` ordinary ones, and the filing's own percent does not
    show that it counted those. It can have counted US shares: then it is `up_to` times as many. Or
    the percent is that of one share class, as the form asks for: at two to one, 60M shares filed as
    10% of class A read 120M. So its count stands as filed, with no percent and no value. Its `place`
    among the holders is that of its own percent, or of the most it can be."""
    rows = [f for f in rows if isinstance(f, dict)] if isinstance(rows, list) else []
    documents: Dict[str, List[Dict[str, Any]]] = {}
    for f in rows:
        documents.setdefault(_schedule_id(f), []).append(f)
    by_name: Dict[str, Dict[str, Any]] = {}
    bad_names = 0
    for seq, f in enumerate(rows):
        codes = _reporting_codes(f)
        if "IN" not in codes or codes - _KM_MANAGER_CODES != {"IN"}:
            continue
        name = f.get("nameOfReportingPerson") or f.get("reportingPersonName") or f.get("name")
        name = " ".join(name.split()) if isinstance(name, str) else ""
        # "Page 2 of 7" has been served as a person; Larry Page is one.
        key = _holder_key(name)
        if not key or re.search(r"\d|^\W*page\W*$|\bpage\s+(?:of|no)\b", name, re.I):
            bad_names += 1
            continue
        filed = _iso_day(f.get("filingDate")) or _iso_day(f.get("acceptedDate"))
        if filed is not None and filed > today + timedelta(days=7):
            filed = None             # a mistyped future date proves nothing about age
        shares = _filed_shares(f)
        pct = _safe_float(f, "percentOfClass")
        document = _schedule_id(f)
        others = documents[document] if document else []
        entry = {
            "name": name,
            "shares": shares,
            "pct": pct if 0 < pct <= 100 else None,
            "date": filed,
            "document": document,
            "entities": any(_entity_name(other) for other in others),
            "shared": holding_value(f.get("sharedVotingPower")),
            "sole": holding_value(f.get("soleVotingPower")),
            "_signs": len(codes) > 1 or _signs_for_manager(f, shares, others),
            "_seq": seq,
            "_order": (filed or date.min, str(f.get("acceptedDate") or ""), shares),
        }
        entry["through"] = _held_through(entry, others)
        prev = by_name.get(key)
        if prev is None or entry["_order"] > prev["_order"]:
            by_name[key] = entry

    usable: Dict[str, Dict[str, Any]] = {}
    dropped = 0
    signers: List[str] = []
    for key, entry in _merge_name_variants(by_name).items():
        for count in ("shares", "sole", "shared"):
            if splits and entry[count]:
                entry[count] = restated_share_count(entry[count], entry["date"], splits)
        shares = entry["shares"]
        computed = shares / shares_outstanding * 100 if shares_outstanding > 0 else None
        # 0 shares = the holder left; more shares than exist = an old share basis. Not when a US
        # share is half a share: 60M of them are 60% of a company with 50M shares.
        if shares <= 0 or (computed is not None and computed * min(ads_ratio or 1.0, 1.0) > 100):
            dropped += 1
            continue
        if entry["_signs"]:
            signers.append(entry["name"])
            continue
        entry["computed"] = computed
        entry["agrees"] = _km_pct_agrees(entry["pct"], computed)
        entry["unit_unknown"] = not entry["agrees"] and ads_ratio not in (None, 1.0)
        entry["up_to"] = max(ads_ratio, 1.0) if entry["unit_unknown"] else 1.0
        entry["place"] = (
            entry["pct"] or (computed or 0.0) * entry["up_to"] if entry["unit_unknown"] else 0.0)
        entry["recent"] = (
            entry["date"] is not None and (today - entry["date"]).days <= _KM_RECENT_DAYS
        )
        usable[key] = entry
    if bad_names or dropped:
        logger.info(
            "[report-key-management] %s: skipped %d 13D/13G row(s) with no usable name and %d "
            "filer(s) whose newest filing shows no shares or more than exist",
            symbol or "?", bad_names, dropped,
        )
    if signers:
        logger.info(
            "[report-key-management] %s: %d 13D/13G filer(s) only sign for a manager, whose "
            "customers own the shares, and are not listed: %s",
            symbol or "?", len(signers), ", ".join(sorted(signers)[:5]),
        )
    return usable


def _match_filers(
    roster_keys: List[str], filer_keys: Iterable[str],
) -> Dict[int, str]:
    """Roster position → the filing key of the SAME person.

    Exact name key first. Then `_same_person`, with exactly one candidate on both sides — a
    relative must never receive the stake."""
    free = set(filer_keys)
    matched: Dict[int, str] = {}
    for i, key in enumerate(roster_keys):
        if " " in key and key in free:
            matched[i] = key
            free.discard(key)

    rest = [i for i, key in enumerate(roster_keys) if key and i not in matched]
    for i in rest:
        candidates = [k for k in free if _same_person(roster_keys[i], k)]
        if len(candidates) != 1:
            continue
        if sum(1 for j in rest if _same_person(roster_keys[j], candidates[0])) != 1:
            continue
        matched[i] = candidates[0]
    return matched


def _filer_display_name(raw: str) -> str:
    """A 13D/13G filer's name. These are filed first-name first ("William H. Gates III"), so
    only an ALL-CAPS or comma name goes through `normalize_insider_name`, which reads the
    first token as the surname. A comma before a suffix or credential ("William H. Gates, III")
    separates nothing and is dropped first."""
    name = " ".join(re.sub(r"\([^)]*\)", " ", raw).split()) or raw
    head, *tail = [part.strip() for part in name.split(",")]
    if head and tail and all(
        _KM_TRAILING_RE.fullmatch(re.sub(r"[.\s]", "", part)) for part in tail
    ):
        name = " ".join([head, *tail])
    return normalize_insider_name(name) if "," in name or name.isupper() else name


def _profile_person_name(raw: Any) -> str:
    """The chief's name from FMP's company profile, "" when there is none. It is written
    first-name first ("Mr. Daniel G. Ek"): `normalize_insider_name` made "Daniel G. Ek Mr" of it."""
    name = " ".join(raw.split()) if isinstance(raw, str) else ""
    return re.sub(r"^(?:mr|mrs|ms|miss|dr|prof)\.?(?: |$)", "", name, flags=re.I)


def _build_key_management(
    insider_roster: List[Dict[str, Any]],
    profile: Dict[str, Any],
    current_price: float = 0.0,
    beneficial_owners: Optional[List[Dict[str, Any]]] = None,
    shares_outstanding: float = 0.0,
    symbol: str = "",
    *,
    today: Optional[date] = None,
    company_shares: Optional[float] = None,
    splits: Sequence[Dict[str, Any]] = (),
    percent_base: Optional[float] = None,
    every_class_counted: Optional[bool] = None,
    ads_ratio: Optional[float] = 1.0,
) -> Dict[str, Any]:
    """Split key management into two sub-sections so the UI can render
    them under separate sub-headers:

    - **top_holders**: people with a usable 13D/13G stake — a roster
      person tagged `"10 percent owner"` or holding 5%+, and a recent 5%+
      filer the roster does not name. iOS shows these first with the green
      "N% owner" chip (no chip when the filed percent and shares / shares
      outstanding disagree) — these are the people who *control* the company.
    - **officers**: everyone else, ordered by canonical role rank
      (CEO → CFO → COO → President → Chair → other C-level → other
      officer → director), then shares desc as tiebreaker. These are
      the people who *run* the company day-to-day.

    One person is one row: every roster row is matched to a filing by name
    (`_match_filers`), and a matched filer is never added a second time.
    One stake is one row too: people who filed the same shares together are
    `_one_row_per_stake`; an officer whose stake another row shows keeps
    their own Form 4 row. Caps: top_holders=3, officers=5.

    Names are normalized via `_insider_common.normalize_insider_name`.
    Titles are passed through `_clean_role_title` to drop the FMP
    `officer:` tag prefix.

    Empty-roster fallback: a single placeholder row goes into
    `officers` so iOS never sees both sub-sections empty (the view
    assumes ≥1 row across the whole table).

    Founders/major holders whose Form 4 `securitiesOwned` understates
    true beneficial ownership (Ellison @ ORCL: 571K direct vs 1.157B
    beneficial) get their shares replaced with the filing's and
    `percent_ownership` attached for the chip. `today` pins the clock for tests.

    Somebody who holds two share classes stands with both where the Holders tab
    lists both (`every_class_counted`), also beside a filing that counts less.

    Everything is counted in today's shares: a balance or a filing from before one of the
    `splits` is restated, or its value and percent would be wrong by the split.
    `company_shares` is the whole company's count: every percent is a share of it
    (`insider_percent_base`), and a filed one that is not (of one class, or of the company before it
    issued many new shares) gets no chip. `percent_base` is the count the Holders build used, which
    goes first: on a split's first day the company's own can count the other kind of share.
    An ADR's price and its company's count are per US share, and its filings count ordinary shares,
    `ads_ratio` of them to one. None = nobody knows: the share counts stay, but no value or percent.
    """
    if ads_ratio is None:
        percent_base = current_price = 0.0
    else:
        percent_base = percent_base or ads_ratio * insider_percent_base(
            shares_outstanding, company_shares)
        current_price /= ads_ratio
    insider_roster = in_todays_shares(
        insider_roster, splits, percent_base if every_class_counted else None)
    # Individual (IN-type) filers only: a company's 13G (CO) is not an insider.
    filings = _beneficial_filings(
        beneficial_owners, percent_base,
        today or datetime.now(timezone.utc).date(), symbol, splits, ads_ratio,
    )

    # ⚠️ MATCH THE FILING TO THE PERSON BY NAME, NEVER BY POSITION.
    #
    # This used to be a queue: 13G filers sorted shares-desc, roster sorted
    # shares-desc, and `ind_queue.pop(0)` grafted the largest filing onto the largest
    # roster entry tagged "10 percent owner". Nothing checked they were the same human.
    #
    # The mismatch is the NORMAL case, not the exotic one, because the two sources have
    # different populations: the roster is derived from recent Form 4 TRANSACTIONS
    # (`roster_from_holdings` since 2026-10-08; FMP's last-100 roster before), so a founder
    # who has not traded recently — precisely the
    # holder 13G exists to surface — is absent from it, while some other person tagged
    # "10 percent owner" is present. The report then printed that other person's name
    # next to the founder's 1.157B shares and a "43% owner" chip. Misattributing a
    # nine-figure position to a named individual is the worst output this screen can
    # produce, and nothing downstream could detect it.
    #
    # Name is the only identity available: roster rows carry `owner` and NO cik (they
    # are built from `reportingName` alone), and a 13D/13G row's `cik` is the issuer's.
    top_holders: List[Dict[str, Any]] = []
    officers: List[Dict[str, Any]] = []
    matched: Dict[int, str] = {}
    folded = _one_row_per_stake(filings, [])

    if insider_roster:
        # Largest holder first, so two rows of one name give the filing to the larger.
        # The officers are re-sorted by role rank below.
        ranked = sorted(
            insider_roster,
            key=lambda r: _safe_float(r, "numberOfShares"),
            reverse=True,
        )
        matched = _match_filers([_holder_key(r.get("owner")) for r in ranked], filings)
        folded = _one_row_per_stake(
            filings, [matched[i] for i in sorted(matched, key=lambda i: (_roster_rank(ranked[i]), i))],
        )
        ignored = 0
        for i, r in enumerate(ranked):
            raw_type = (
                (r.get("title") or "") + " " + (r.get("typeOfOwner") or "")
            ).lower()
            is_major = (
                "10 percent owner" in raw_type
                or "10% owner" in raw_type
            )
            # None = the filings leave the balance ambiguous (`roster_from_holdings` with
            # `include_unknown`): an UNKNOWN count, shown "—" — never "0".
            shares_known = r.get("numberOfShares") is not None
            shares = _safe_float(r, "numberOfShares")
            one_class = _safe_float(r, "one_class") or shares
            pct: Optional[float] = None
            in_top = by_filing = False
            # `shares` stay in the line's own class for the row's share count. Its value and
            # percent are in the priced class: Buffett's 188,290 Class A at the BRK-B price
            # read $109M and 0.0088%. A 13G names no class, so its count is left as filed.
            multiple = share_class_multiple(symbol, r.get("security"))
            cleaned_title = _clean_role_title(
                r.get("title") or r.get("typeOfOwner")
            )
            owner_only = _KM_OWNER_ONLY_RE.fullmatch(cleaned_title) is not None
            # Upgrade a Form 4 balance to the full beneficial stake ONLY for the person the
            # filing names, and only while the filing still describes them. A stake another
            # row already shows is not shown twice (Oklo's founders filed theirs together):
            # an officer keeps the Form 4 row, a mere owner has nothing left to show.
            filing = filings.get(matched[i]) if i in matched else None
            if filing is not None and matched[i] in folded:
                if owner_only:
                    continue
                filing = None
            if filing is not None:
                own = one_class * multiple
                # A filing whose own percent still matches its share count is current at any
                # age: an unchanged 13G needs no amendment (Ellison's on ORCL). Otherwise it
                # must be recent and no smaller than what their Form 4 already shows.
                usable = (
                    own <= filing["shares"] * _KM_AGREE_RATIO if filing["agrees"]
                    else filing["recent"] and (
                        filing["shares"] * filing["up_to"] >= own
                        or filing["pct"] is None or filing["computed"] is None
                    )
                )
                stake = filing["pct"] or filing["computed"] or 0.0
                if usable and (is_major or stake >= _KM_MIN_STAKE_PCT):
                    in_top = True
                    # A filing can leave a class out: Brin's counts two of Alphabet's three. Then
                    # all of theirs together stand, without its chip.
                    by_filing = shares == one_class or shares <= filing["shares"] * (
                        _KM_AGREE_RATIO if filing["agrees"] else filing["up_to"])
                if by_filing:
                    shares = filing["shares"]
                    shares_known = True
                    multiple = 1.0
                    # Two percents that disagree (one share class, or a stale one): no chip.
                    pct = (
                        filing["pct"] if filing["agrees"] or filing["computed"] is None
                        else None
                    )
                if in_top:
                    if stake >= _KM_MIN_STAKE_PCT and owner_only:
                        cleaned_title = _holder_title(matched[i], filings, folded)
                    elif stake >= _KM_MIN_STAKE_PCT and _votes_through_entity(filing):
                        cleaned_title = _role_and_stake(cleaned_title, filing)
                    # Not for an officer: a founder shares the votes with his family's trusts.
                    elif _KM_NO_OFFICE_RE.fullmatch(cleaned_title) and _votes_shared(filing):
                        cleaned_title += _KM_VOTES_SHARED
                elif not usable:
                    ignored += 1
            priced_shares = 0.0 if by_filing and filing["unit_unknown"] else shares * multiple

            if priced_shares > 0 and current_price > 0:
                value_str = _format_currency_short(priced_shares * current_price)
            else:
                value_str = "—"

            # Ownership % = this person's shares / shares outstanding.
            # iOS shows it for OFFICERS ("0.43% / 1.0M"); top holders use the
            # 13G beneficial chip (percent_ownership) instead.
            percent_owned = (
                round(priced_shares / percent_base * 100, 6)
                if percent_base > 0 and priced_shares > 0 else None
            )
            ownership_text = _format_shares_short(shares) if shares_known else "—"
            if shares_known and multiple != 1.0:
                # Native count, so name its class: "188K" beside "$163.6B" would not add up.
                label = str(r.get("security") or "other class").replace(" Common Stock", "")
                ownership_text = f"{ownership_text} {label}"
            display = r.get("display_name")
            row = {
                # `roster_from_holdings` rows carry the display name already; normalising it
                # again would reorder it ("M. Venturo Brian"). A raw FMP name is normalised.
                "name": (display.strip() if isinstance(display, str) and display.strip()
                         else _display_name(r.get("owner"))),
                "title": cleaned_title,
                "ownership": ownership_text,
                "ownership_value": value_str,
                "percent_ownership": round(pct, 1) if pct else None,
                "percent_owned": percent_owned,
            }
            if shares != one_class and not by_filing:
                row["every_class"] = True

            if in_top:
                row["_place"] = filing["place"] if by_filing else 0.0
                top_holders.append(row)
            else:
                row["_rank"] = _roster_rank(r)
                row["_shares"] = priced_shares
                officers.append(row)
        if ignored:
            logger.info(
                "[report-key-management] %s: %d 13D/13G filing(s) left off a roster person "
                "(old, or smaller than their own Form 4 balance)", symbol or "?", ignored,
            )

    # A 13G filer the Form 4 roster never mentioned is a REAL top holder — the
    # founder-who-does-not-trade case this data source exists for — but only while the filing
    # is recent and still a 5%+ stake.
    taken = set(matched.values())
    unused = 0
    for key, entry in filings.items():
        if key in taken or key in folded:
            continue
        computed = entry["computed"]
        stake = entry["pct"] or computed or 0.0
        if (
            not entry["recent"] or stake < _KM_MIN_STAKE_PCT
            or (computed is not None and computed * entry["up_to"] < _KM_MIN_COMPUTED_PCT)
        ):
            unused += 1
            continue
        f_shares = entry["shares"]
        chip = entry["pct"] if entry["agrees"] or computed is None else None
        top_holders.append({
            "name": _filer_display_name(entry["name"]),
            "title": _holder_title(key, filings, folded),
            "ownership": _format_shares_short(f_shares),
            "ownership_value": (
                _format_currency_short(f_shares * current_price)
                if current_price > 0 and not entry["unit_unknown"] else "—"
            ),
            "percent_ownership": round(chip, 1) if chip else None,
            "percent_owned": (
                round(computed, 6) if computed is not None and not entry["unit_unknown"] else None),
            "_place": entry["place"],
        })
    if unused:
        logger.info(
            "[report-key-management] %s: %d 13D/13G filer(s) not listed (older than 24 months "
            "or under 5%%)", symbol or "?", unused,
        )

    top_holders.sort(
        key=lambda r: r.get("percent_ownership") or r.get("percent_owned") or r["_place"], reverse=True,
    )
    officers.sort(key=lambda r: (r["_rank"], -r["_shares"]))

    top_holders = top_holders[:3]
    for holder in top_holders:
        holder.pop("_place")
    officers = officers[:5]
    for o in officers:
        o.pop("_rank", None)
        o.pop("_shares", None)

    if not top_holders and not officers:
        ceo = _profile_person_name(profile.get("ceo"))
        officers.append({
            "name": ceo or "Data unavailable",
            "title": "CEO" if ceo else "Officer",
            "ownership": "—",
            "ownership_value": "—",
            "percent_ownership": None,
            "percent_owned": None,
        })

    return {
        "top_holders": top_holders,
        "officers": officers,
        "ownership_insight": None,  # AI fills
    }


def _ownership_base(holders: Any) -> Dict[str, Any]:
    """What the Holders build knows about owners who are not people; Key Management lists
    individuals only. ``outside_float_pct``: the percent held outside the public float
    (insiders and strategic holders together). ``largest_13f``: [name, percent] of the largest
    13F holder. Each is None when it is not known: a placeholder 0.0, an unnamed row, or a
    figure no company can have."""
    breakdown = getattr(holders, "shareholder_breakdown", None)
    if breakdown is None:
        return {"outside_float_pct": None, "largest_13f": None}
    outside = None if breakdown.insiders_unknown else _finite_positive(breakdown.insiders_percent)
    sized = [(_finite_positive(h.percent_ownership) or 0.0, h.name.strip())
             for h in breakdown.top_holders]
    pct, name = max(sized, key=lambda pair: pair[0], default=(0.0, ""))
    if breakdown.insiders_unknown and breakdown.institutions_unknown:
        # Neither total fits the company: the counts behind these percents are another size.
        # NuScale's largest holder read 17.1% on 28M of its 411M shares.
        pct = 0.0
    return {
        "outside_float_pct": outside if outside is not None and outside <= 100 else None,
        "largest_13f": (
            [name, pct] if 0 < pct <= 100 and name.lower() not in ("", "unknown") else None
        ),
    }


def _price_change_at_index(
    recent_prices: List[float], idx: int,
) -> float:
    """Percent change at the given chart index using the same
    `(after - before) / before * 100` formula the earnings path uses
    so the two candidate types are scored on equal terms.

    Returns 0.0 when `before` is missing/zero so we don't accidentally
    score a divide-by-zero as a giant move.
    """
    if not recent_prices or idx < 0 or idx >= len(recent_prices):
        return 0.0
    before = recent_prices[max(0, idx - 1)]
    after = recent_prices[min(len(recent_prices) - 1, idx + 1)]
    if not before:
        return 0.0
    return (after - before) / before * 100


def _index_for_date(
    target: date, today: date, recent_prices: List[float],
    recent_price_dates: Optional[List[date]] = None,
) -> int:
    """Map a calendar date to a chart-array index.

    ⚠️ `recent_prices` is a TRADING-DAY series (FMP /historical is EOD and skips
    weekends and market holidays), so stepping back by CALENDAR days lands on the
    wrong bar — roughly 30% too far into the past, since ~5 of every 7 calendar days
    carry a bar. A catalyst 42 calendar days ago is ~29 sessions ago; the old
    arithmetic put it 42 bars back, ~13 bars early.

    That index is not cosmetic. It selects `ev_ref = recent_prices[ev_idx]`, the
    reference price behind the "% since <event>" headline in the Recent Price
    Movement module, and it feeds `_price_change_at_index`, which RANKS candidates —
    so the wrong bar both mis-states the number and can pick the wrong catalyst.

    When the parallel date series is available we binary-search it for the last bar
    at or before `target`, which is exact. `recent_price_dates` is built alongside
    `recent_prices` in `_compute_metrics` and is chronological, so `bisect` applies
    directly (the same lookup this module already does for the chart's minimum span).
    The calendar arithmetic stays as the fallback for callers that have no dates
    (and for the legacy test path), and both clamp to the array bounds.
    """
    if recent_price_dates and len(recent_price_dates) == len(recent_prices):
        return max(
            0,
            min(
                len(recent_prices) - 1,
                bisect.bisect_right(recent_price_dates, target) - 1,
            ),
        )
    days_ago = (today - target).days
    return max(0, min(len(recent_prices) - 1, len(recent_prices) - days_ago - 1))


def _detect_news_catalysts(
    news: List[Dict[str, Any]],
    recent_prices: List[float],
    today: date,
    window_start: date,
    recent_price_dates: Optional[List[date]] = None,
) -> List[Dict[str, Any]]:
    """Scan FMP news within the chart window and return scored candidates.

    Each candidate carries `tag/date/index/abs_move_pct/title/site/url`
    so the price-action builder can compare against an earnings event
    and also so the narrative prompt can cite real headlines.

    Pass-through items missing a parseable date are skipped (rather than
    snapped to "today") because a misdated catalyst would corrupt the
    priority comparison with the earnings event.
    """
    if not news or not recent_prices:
        return []
    candidates: List[Dict[str, Any]] = []
    for item in news:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "")
        text = str(item.get("text") or "")
        tag = _classify_news_catalyst(title, text)
        if tag is None:
            continue
        d = _iso_day(item.get("publishedDate") or item.get("date"))
        if d is None:
            continue
        if not (window_start <= d <= today):
            continue
        idx = _index_for_date(d, today, recent_prices, recent_price_dates)
        move = _price_change_at_index(recent_prices, idx)
        candidates.append({
            "tag": tag,
            "date": d,
            "index": idx,
            "abs_move_pct": abs(move),
            "title": title,
            "site": item.get("site") or "",
            "url": item.get("url") or "",
            # False when only the article BODY holds the keyword (2026-12-20): 12 of 17
            # stored matches did, e.g. "Micron Reports Earnings Thursday" read as a Buyback.
            # Such a row reaches the prompt but never anchors the chart. A stub title
            # ("Press release") says nothing, so its body stands in for it.
            "title_match": (
                len(title.split()) <= 3 or _classify_news_catalyst(title, "") is not None
            ),
        })
    return candidates



# Articles asked for per report. A heavily covered company fills this in a day or two, so a
# full page that does not reach back to the window's start is flagged `_news_truncated`.
# Kept at 20: more articles mean more false body-text matches in `_detect_news_catalysts`.
_NEWS_FEED_LIMIT: int = 20


# Minimum sparkline span (calendar days). The chart always shows AT LEAST this
# much history so a short-window move isn't a flat line — purely a visual-context
# floor; change_pct/window_label/σ/tier still reflect the actual detection window.
_MIN_CHART_DAYS: int = 30


# Short-window moves (detection span ≤ this many trading days) render the chart
# from HOURLY closes for intraday texture instead of a smooth daily line; longer
# windows stay daily. Detection (σ / z / label / %) is always daily regardless.
_INTRADAY_MAX_DAYS: int = 15
_INTRADAY_MIN_POINTS: int = 12  # fewer hourly bars than this → keep the daily line


def _intraday_closes(rows: List[Dict[str, Any]]) -> List[float]:
    """Chronological close prices from FMP intraday rows.

    FMP `historical-chart/{interval}` returns newest-first rows with a
    `close` field; we reverse to oldest→newest for the sparkline.
    """
    out: List[float] = []
    for r in rows or []:
        c = r.get("close")
        if c is None:
            continue
        try:
            out.append(float(c))
        except (TypeError, ValueError):
            continue
    out.reverse()
    return out


# ── Earnings context + market comparison for the price-action section ─────────
#
# Owner decisions 2026-10-31 ("Floor 20% / 10%", "AI context only", "Flag it in the
# insight"). Intel fell 20.6% in a month into a weak quarter; with σ ≈ 5% a day that scored
# z 0.87, so no earnings date or headline was ever looked at and the insight called the move
# "routine trading … not a fundamental change". The section now always checks for a report
# in (or just after) its window, says how the S&P 500 moved over the same days, and floors
# the tier on absolute size (`price_volatility.effective_tier`).

# A move into/out of a report larger than this (%, two sessions) is a price REACTION.
_EARNINGS_REACTION_PCT: float = 3.0
# EPS / revenue within this % of the estimate read "in line".
_EARNINGS_IN_LINE_PCT: float = 1.0
# An EPS estimate smaller than this (per share) gives no meaningful surprise %.
_EPS_MIN_ESTIMATE_FOR_PCT: float = 0.01
# A revenue surprise beyond this is a unit/vendor glitch, not a result (the earnings
# card's own plausibility idea).
_REVENUE_MAX_PLAUSIBLE_SURPRISE_PCT: float = 50.0
_EARNINGS_SCAN_MIN_DAYS: int = 45
# A pending row (no actuals) counts as a report only this many days after its date: FMP
# fills a release's actuals within a day or two, so an older pending row is a postponed
# report's leftover or a feed estimate — never "results scheduled inside the window".
_PENDING_REPORT_MAX_AGE_DAYS: int = 5
_REPORT_HEADLINES_MAX: int = 5
_REPORT_HEADLINE_MAX_CHARS: int = 140
# Market share of the stock's move (m / s) at or above this reads market-wide; at or below
# the second (or opposite sign) company-specific; between, partly market. Below
# _MARKET_READ_MIN_MOVE_PCT the stock barely moved and no read is given.
_MARKET_WIDE_SHARE: float = 0.5
# Above this share the market moved FAR more than the stock (+10% vs +2%): that is not
# "in step with the market" — it reads `market_larger`.
_MARKET_LARGER_SHARE: float = 1.5
_COMPANY_SPECIFIC_SHARE: float = 0.2
_MARKET_READ_MIN_MOVE_PCT: float = 1.0

EARNINGS_INSIDE_WINDOW = "inside_window"
EARNINGS_ON_LAST_BAR = "on_last_bar"
EARNINGS_AFTER_LAST_BAR = "after_last_bar"


def _iso_day(raw: Any) -> Optional[date]:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _clean_earnings_rows(rows: Any, ticker: str) -> List[Dict[str, Any]]:
    """The ticker's own dated `/stable/earnings` rows. A failed fetch (an
    `EmptyAfterFailure`) is returned as is, so its `fetch_failed` marker survives."""
    if getattr(rows, "fetch_failed", False):
        return rows
    symbol = (ticker or "").upper()
    cleaned: List[Dict[str, Any]] = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or _iso_day(r.get("date")) is None:
            continue
        row_symbol = str(r.get("symbol") or "").upper()
        if row_symbol and row_symbol != symbol:
            continue
        cleaned.append(r)
    return cleaned


def _earnings_events(rows: Any, as_of: date) -> List[Dict[str, Any]]:
    """Report dates that have HAPPENED by `as_of` (the ET date), oldest first.

    One event per announcement date (`date` is the release day — never the period-end
    `fiscal_date`), preferring a row that carries actuals. A pending row (no actuals yet)
    counts only when its date has arrived, it is at most `_PENDING_REPORT_MAX_AGE_DAYS`
    old (FMP keeps a postponed report's original date as a pending row beside the real
    one), and no reported row lies within `STALE_RESCHEDULE_DAYS` on either side; an
    upcoming row never counts. A legacy date-only row (`_date_only`, from a caller that
    passed bare date strings) is a past announcement and counts as reported.
    """
    from app.services._earnings_common import STALE_RESCHEDULE_DAYS, has_reported_actual

    def _reported(r: Dict[str, Any]) -> bool:
        return bool(r.get("_date_only")) or has_reported_actual(r)

    by_day: Dict[date, Dict[str, Any]] = {}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        d = _iso_day(r.get("date"))
        if d is None or d > as_of:
            continue
        prev = by_day.get(d)
        if prev is None or (not _reported(prev) and _reported(r)):
            by_day[d] = r
    reported_days = [d for d, r in by_day.items() if has_reported_actual(r)]
    events: List[Dict[str, Any]] = []
    for d, r in by_day.items():
        reported = _reported(r)
        if not reported and (
            (as_of - d).days > _PENDING_REPORT_MAX_AGE_DAYS
            or any(abs((d - rd).days) <= STALE_RESCHEDULE_DAYS for rd in reported_days)
        ):
            continue
        events.append({"date": d, "row": r, "reported": reported})
    events.sort(key=lambda e: e["date"])
    return events


def _eps_vs_estimate(row: Dict[str, Any]) -> Dict[str, Any]:
    """EPS actual vs estimate, never vs the share price (foreign filers report per ADS)."""
    a = _num_or_none(row.get("epsActual", row.get("eps")))
    e = _num_or_none(row.get("epsEstimated"))
    if a is None or e is None or eps_digit_shift_suspect(a, e):
        return {}
    diff = a - e
    surprise = diff / abs(e) * 100.0 if abs(e) >= _EPS_MIN_ESTIMATE_FOR_PCT else None
    if abs(diff) < 0.005 or (surprise is not None and abs(surprise) < _EARNINGS_IN_LINE_PCT):
        result = "in_line"
    else:
        result = "beat" if diff > 0 else "miss"
    return {
        "eps_actual": round(a, 4),
        "eps_estimate": round(e, 4),
        "eps_surprise_pct": round(surprise, 1) if surprise is not None else None,
        "eps_result": result,
    }


def _revenue_vs_estimate(row: Dict[str, Any]) -> Dict[str, Any]:
    """Revenue surprise % only (unit-free); dropped when implausible."""
    a = _num_or_none(row.get("revenueActual", row.get("revenue")))
    e = _num_or_none(row.get("revenueEstimated"))
    if a is None or e is None or e <= 0 or a < 0:
        return {}
    surprise = (a - e) / e * 100.0
    if abs(surprise) > _REVENUE_MAX_PLAUSIBLE_SURPRISE_PCT:
        return {}
    if abs(surprise) < _EARNINGS_IN_LINE_PCT:
        result = "in_line"
    else:
        result = "above" if surprise > 0 else "below"
    return {"revenue_surprise_pct": round(surprise, 1), "revenue_result": result}


def _earnings_reaction_pct(recent_prices: List[float], idx: int) -> Optional[float]:
    """Close the session BEFORE the report's bar → close the session AFTER it: covers a
    before-open and an after-close release alike. None unless both bars exist (a report on
    the chart's last bar has no 'after' yet)."""
    if idx - 1 < 0 or idx + 1 >= len(recent_prices):
        return None
    before = _num_or_none(recent_prices[idx - 1])
    after = _num_or_none(recent_prices[idx + 1])
    if before is None or after is None or before <= 0:
        return None
    pct = (after - before) / before * 100.0
    return round(pct, 2) if math.isfinite(pct) else None


def _pct_between(before: Any, after: Any) -> Optional[float]:
    """`before` → `after` in percent, 2 dp; None unless both are finite and before > 0."""
    b, a = _num_or_none(before), _num_or_none(after)
    if a is None or b is None or b <= 0:
        return None
    pct = (a - b) / b * 100.0
    return round(pct, 2) if math.isfinite(pct) else None


def _close_index_before(day: date, price_dates: Optional[List[date]]) -> Optional[int]:
    """Index of the last close strictly BEFORE `day`, so a same-day reaction counts as
    "since". None with no dates or no earlier close."""
    if not price_dates:
        return None
    idx = bisect.bisect_left(price_dates, day) - 1
    return idx if idx >= 0 else None


def _news_coverage(
    news: Any, window_start: date,
) -> Tuple[Optional[str], bool]:
    """(`_news_oldest`, `_news_truncated`): the earliest dated article, and whether the feed
    came back full without reaching the window's start — "no headline found" then covers
    only the days back to that date (2026-12-20)."""
    if not isinstance(news, list):
        return None, False
    days = [d for d in (
        _iso_day(i.get("publishedDate") or i.get("date")) for i in news if isinstance(i, dict)
    ) if d is not None]
    if not days:
        return None, False
    oldest = min(days)
    return oldest.isoformat(), len(news) >= _NEWS_FEED_LIMIT and oldest > window_start


def _earnings_tag(reaction_pct: Optional[float], eps_result: Optional[str]) -> str:
    """The event pill. With EPS known, "Beat"/"Miss" only when the result and the price
    agree — a beat followed by a −15% session is a reaction, not a miss. With EPS unknown
    the price-only rule stands."""
    if reaction_pct is None:
        return "Earnings Reaction"
    up = reaction_pct > _EARNINGS_REACTION_PCT
    down = reaction_pct < -_EARNINGS_REACTION_PCT
    if eps_result is None:
        return "Earnings Beat" if up else "Earnings Miss" if down else "Earnings Reaction"
    if eps_result == "beat" and up:
        return "Earnings Beat"
    if eps_result == "miss" and down:
        return "Earnings Miss"
    return "Earnings Reaction"


def _opposite_reaction(reaction_pct: Optional[float], change_pct: float) -> bool:
    """The shares clearly reacted to the report one way and the shown move is the other."""
    return (
        reaction_pct is not None
        and abs(reaction_pct) > _EARNINGS_REACTION_PCT
        and reaction_pct * change_pct < 0
    )


def _report_headlines(
    news: Optional[List[Dict[str, Any]]], since: date, until: date,
) -> List[Dict[str, Any]]:
    """Up to five headlines published from the report day on, newest first — picked by
    DATE, not by keyword: no keyword list catches "forecasts revenue below estimates"."""
    picked: List[Tuple[date, Dict[str, Any]]] = []
    for item in news or []:
        if not isinstance(item, dict):
            continue
        d = _iso_day(item.get("publishedDate") or item.get("date"))
        title = str(item.get("title") or "").strip()
        if d is None or not title or not (since <= d <= until):
            continue
        picked.append((d, {
            "date": d.isoformat(),
            "title": title[:_REPORT_HEADLINE_MAX_CHARS],
            "site": str(item.get("site") or "")[:60],
        }))
    picked.sort(key=lambda t: t[0], reverse=True)
    return [h for _, h in picked[:_REPORT_HEADLINES_MAX]]


def _earnings_context(
    event: Dict[str, Any],
    last_bar: date,
    recent_prices: List[float],
    recent_price_dates: Optional[List[date]],
    news: Optional[List[Dict[str, Any]]],
    as_of: date,
    today: date,
) -> Dict[str, Any]:
    """The `_earnings` block the Stage B prompt reads: where the report sits against the
    chart's last bar, its results against estimates, and the price reaction when the
    chart holds both sides of it. ISO strings and finite rounded floats only (the
    collection cache `json.dumps` it)."""
    d: date = event["date"]
    if d < last_bar:
        position = EARNINGS_INSIDE_WINDOW
    elif d == last_bar:
        position = EARNINGS_ON_LAST_BAR
    else:
        position = EARNINGS_AFTER_LAST_BAR
    ctx: Dict[str, Any] = {
        "date": d.isoformat(),
        "position": position,
        "reported": bool(event["reported"]),
        "eps_actual": None,
        "eps_estimate": None,
        "eps_surprise_pct": None,
        "eps_result": None,
        "revenue_surprise_pct": None,
        "revenue_result": None,
        "reaction_pct": None,
        # The last close BEFORE the report → the last bar: does the report explain the move?
        "move_since_pct": None,
    }
    ctx.update(_eps_vs_estimate(event["row"]))
    ctx.update(_revenue_vs_estimate(event["row"]))
    if position == EARNINGS_INSIDE_WINDOW:
        idx = _index_for_date(d, today, recent_prices, recent_price_dates)
        ctx["reaction_pct"] = _earnings_reaction_pct(recent_prices, idx)
    if d <= last_bar:
        before = _close_index_before(d, recent_price_dates)
        if before is not None:
            ctx["move_since_pct"] = _pct_between(recent_prices[before], recent_prices[-1])
    ctx["headlines"] = _report_headlines(news, d, max(as_of, today))
    return ctx


def _market_comparison(
    stock_change_pct: float,
    start: Optional[date],
    end: Optional[date],
    market_series: Optional[List[Tuple[date, float]]],
) -> Optional[Dict[str, Any]]:
    """How the S&P 500 (SPY) moved over the stock's own window, and a plain read of how
    much of the stock's move the market explains. None when the series is missing or does
    not cover the window (`range_change_pct` refuses a stale anchor)."""
    from app.services.price_window import range_change_pct

    if not market_series or start is None or end is None:
        return None
    m = range_change_pct(market_series, start, end)
    s = _num_or_none(stock_change_pct)
    if m is None or s is None:
        return None
    read: Optional[str] = None
    if abs(s) >= _MARKET_READ_MIN_MOVE_PCT:
        share = m / s
        if share > _MARKET_LARGER_SHARE:
            read = "market_larger"
        elif share >= _MARKET_WIDE_SHARE:
            read = "market_wide"
        elif share <= _COMPANY_SPECIFIC_SHARE:
            read = "company_specific"
        else:
            read = "partly_market"
    return {
        "change_pct": round(m, 1),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "relative_pts": round(s - m, 1),
        "read": read,
    }


def _build_price_action(
    recent_prices: List[float],
    current_price: float,
    earnings_dates: List[str],
    news: Optional[List[Dict[str, Any]]] = None,
    recent_price_dates: Optional[List[date]] = None,
    *,
    earnings_rows: Optional[List[Dict[str, Any]]] = None,
    market_series: Optional[List[Tuple[date, float]]] = None,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """Volatility-aware price-movement section with dynamic window selection.

    Pipeline — significance is decided BEFORE any reason is sought:
      1. Compute σ_daily over the 180-day baseline and the most-unusual
         evaluation window (7/15/30/45/60 days; calendar-day in production,
         trading-day in the legacy test path), with the absolute-size floor
         (`effective_tier`: 20%+ over the window, or a 10%+ session in it, is at
         least Notable).
      2. GATE — the reason hunt runs for a big move (|z| ≥ _BIG_MOVE_Z), a floored
         one, unknown σ, or when an earnings report falls in (or after) the window:
         a report is a reason to look whatever the size. An ordinary move with no
         report skips it and shows "Last N Days" + the tier badge.
      3. When it runs: scan earnings + FMP news, and anchor the chart to a catalyst
         ("Since <date>") when its bar is before the chart's last bar, its OWN
         since-event move is at least Notable and no smaller a tier than the window's, and
         the shares did not react to it the other way — otherwise keep the window.

    Internal (Pydantic-ignored) keys feed the Stage B prompt: `_news_headlines`
    (matched catalysts, each with the move before and since it), `_news_oldest` /
    `_news_truncated` (how far back the feed reached), `_last_session_pct`, `_earnings`
    (the report in or after the window, with results vs estimates), `_market` (the S&P 500 over the same days), `_floor` (why the size
    floor lifted the tier). `today` pins the clock for tests; production passes None.
    """
    if not recent_prices:
        return _empty_price_action(current_price)

    from app.utils.market_hours import ET

    # The legacy (date-less) path keeps the UTC clock its index arithmetic always used;
    # "has a pending report date arrived" is an ET question.
    today_utc = today or datetime.now(timezone.utc).date()
    as_of = today or datetime.now(ET).date()
    n = len(recent_prices)
    dated = bool(recent_price_dates) and len(recent_price_dates) == n
    price_dates: Optional[List[date]] = recent_price_dates if dated else None
    # Every window, scan and position is anchored on the chart's LAST BAR, never the
    # wall clock: a collection made after 20:00 ET is already "tomorrow" in UTC, and a
    # fixed-date test must not drift out of its own window.
    last_bar: date = price_dates[-1] if price_dates else today_utc
    recent_from_idx = (
        bisect.bisect_right(price_dates, last_bar - timedelta(days=FLOOR_SESSION_RECENCY_DAYS))
        if price_dates else max(1, n - FLOOR_SESSION_RECENCY_DAYS)
    )

    # ── Volatility & dynamic window selection ─────────────────────────
    vol = _compute_price_volatility(recent_prices, price_dates)
    sigma_daily = vol["sigma_daily"]
    chosen_window = vol["chosen_window"]
    chosen_ref_idx = vol["chosen_ref_idx"]

    # ── STEP 1 · HOW BIG IS IT?  (decided FIRST, before any reason) ───
    # Score the move the user will actually see — current price vs the close that
    # opens the chosen window — against the stock's own daily σ (in SESSIONS), then
    # apply the absolute-size floor.
    if chosen_ref_idx is not None:
        ref_idx = chosen_ref_idx
    else:
        ref_idx = max(0, n - (chosen_window + 1))
        if price_dates:
            ref_idx = max(0, bisect.bisect_right(
                price_dates, last_bar - timedelta(days=chosen_window)) - 1)
    ref_price = recent_prices[ref_idx]
    change_days = max(1, n - 1 - ref_idx)
    window_days = chosen_window
    change_pct = round(
        (current_price - ref_price) / ref_price * 100, 1,
    ) if ref_price else 0.0
    z_score = _z_score_for_window(change_pct, sigma_daily, change_days)
    session_pct, session_idx = max_session_move(recent_prices, ref_idx, recent_from_idx)
    tier, floor_reason = effective_tier(z_score, change_pct, session_pct)
    window_start: date = price_dates[ref_idx] if price_dates else (
        last_bar - timedelta(days=change_days)
    )

    # ── Earnings in scope: a report that has HAPPENED, dated from the window's start
    # through today (after the last bar too — results out after the chart's close). ──
    earnings_failed = bool(getattr(earnings_rows, "fetch_failed", False))
    if earnings_rows is None:
        # Legacy callers pass bare date strings: dates with no results attached.
        earnings_rows = [
            {"date": d, "_date_only": True} for d in earnings_dates or [] if isinstance(d, str)
        ]
    events = _earnings_events(earnings_rows, as_of)
    in_scope = [e for e in events if e["date"] >= window_start]

    big_move = z_score is not None and z_score >= _BIG_MOVE_Z
    # σ unavailable (<30 closes) → we can't judge "big", so fall back to scanning
    # (keeps low-history tickers + legacy tests working).
    # A failed earnings fetch also opens it: "no report found" is then unknown, and the
    # local news scan costs no extra call.
    hunt_for_reason = (
        big_move or floor_reason is not None or sigma_daily is None or bool(in_scope)
        or earnings_failed
    )

    # ── STEP 2 · FIND THE REASON ──────────────────────────────────────
    earnings_candidate: Optional[Dict[str, Any]] = None
    news_candidates: List[Dict[str, Any]] = []
    chosen_event: Optional[Dict[str, Any]] = None
    if hunt_for_reason:
        # Scan within the larger of (45 days, chosen window) so we don't miss an
        # old-but-significant event.
        scan_start = last_bar - timedelta(days=max(_EARNINGS_SCAN_MIN_DAYS, chosen_window))

        # The LATEST report that can anchor: dated in [scan_start, last bar) with its bar
        # before the chart's last bar (a report on the last bar has no reaction yet).
        for ev in reversed(events):
            d = ev["date"]
            if not (scan_start <= d <= last_bar):
                continue
            idx = _index_for_date(d, today_utc, recent_prices, price_dates)
            if idx >= n - 1:
                continue
            reaction = _earnings_reaction_pct(recent_prices, idx)
            eps = _eps_vs_estimate(ev["row"])
            earnings_candidate = {
                "tag": _earnings_tag(reaction, eps.get("eps_result")),
                "date": d,
                "index": idx,
                "abs_move_pct": abs(reaction) if reaction is not None else 0.0,
                "_reaction": reaction,
                "_source": "earnings",
            }
            break

        news_candidates = _detect_news_catalysts(
            news or [], recent_prices, today_utc, scan_start, price_dates,
        )

        # Priority: largest absolute move wins. Ties → earnings (higher confidence).
        # Catalyst-only ties → most recent date. Only a catalyst whose bar is before the
        # chart's last bar may anchor; a last-bar headline still reaches the prompt.
        # Nor may a keyword found only in an article's body (`title_match`).
        anchorable = [c for c in news_candidates if c["index"] < n - 1 and c["title_match"]]
        best_news: Optional[Dict[str, Any]] = None
        if anchorable:
            anchorable.sort(key=lambda c: (c["abs_move_pct"], c["date"]), reverse=True)
            best_news = anchorable[0]

        if earnings_candidate and best_news:
            chosen_event = (
                best_news
                if best_news["abs_move_pct"] > earnings_candidate["abs_move_pct"]
                else earnings_candidate
            )
        elif earnings_candidate:
            chosen_event = earnings_candidate
        elif best_news:
            chosen_event = best_news

        # Per-catalyst check: only ANCHOR on a catalyst whose OWN since-event move is
        # itself at least Notable (z or the size floor) and at least the window's own tier.
        # If it isn't, the headline didn't drive the move — the chart keeps the volatility
        # window. Nor on a report the shares answered the OTHER way (2026-12-20: a −25%
        # before-open miss followed by a rebound read "Earnings Miss, +8.8%").
        if chosen_event:
            ev_idx = chosen_event["index"]
            ev_ref = recent_prices[ev_idx] if 0 <= ev_idx < n else None
            ev_days = max(1, n - 1 - ev_idx)
            # Rounded like the card's own `change_pct`, so this check and the re-anchor
            # below score identical inputs (a z of 1.004 unrounded could print Typical).
            ev_change = round(
                (current_price - ev_ref) / ev_ref * 100, 1,
            ) if ev_ref else 0.0
            ev_z = _z_score_for_window(ev_change, sigma_daily, ev_days)
            # Only the session right after the event is the event's own; a later big day is not.
            ev_session, _ = max_session_move(
                recent_prices[:ev_idx + 2], ev_idx, recent_from_idx)
            ev_tier, _ = effective_tier(ev_z, ev_change, ev_session)
            if (
                sigma_daily is not None
                and TIER_RANK[ev_tier] < max(TIER_RANK[TIER_NOTABLE], TIER_RANK[tier])
            ) or _opposite_reaction(chosen_event.get("_reaction"), ev_change):
                chosen_event = None
        # A catalyst on (or past) the last bar has no move after it to anchor: never let
        # its tag and "Since <date>" label sit on top of the window's numbers.
        if chosen_event and not (0 <= chosen_event["index"] < n - 1):
            chosen_event = None

    # ── A surviving catalyst RE-ANCHORS the move to the event date ────
    # (otherwise the STEP-1 window values computed above stand.) The tier is
    # recomputed for the since-event span the card now shows — with σ known that span
    # was just required to be at least Notable, so it cannot fall back to Typical.
    if chosen_event and 0 <= chosen_event["index"] < n - 1:
        ref_idx = chosen_event["index"]
        ref_price = recent_prices[ref_idx]
        change_days = max(1, n - 1 - ref_idx)
        window_days = max((last_bar - chosen_event["date"]).days, 7)  # lead-in before the marker
        change_pct = round(
            (current_price - ref_price) / ref_price * 100, 1,
        ) if ref_price else 0.0
        z_score = _z_score_for_window(change_pct, sigma_daily, change_days)
        session_pct, session_idx = max_session_move(recent_prices, ref_idx, recent_from_idx)
        tier, floor_reason = effective_tier(z_score, change_pct, session_pct)
        window_start = price_dates[ref_idx] if price_dates else chosen_event["date"]

    if abs(change_pct) < 1.0:
        direction = "flat"
    elif change_pct > 0:
        direction = "up"
    else:
        direction = "down"

    # ── Tag + window label ────────────────────────────────────────────
    if chosen_event:
        date_label = chosen_event["date"].strftime("%b ") + str(chosen_event["date"].day)
        window_label = f"Since {date_label}"
        tag = chosen_event["tag"]  # event tag wins over tier tag
        ev_reaction = chosen_event.get("_reaction")
        if ev_reaction is not None and (
            abs(ev_reaction) <= _EARNINGS_REACTION_PCT or ev_reaction * change_pct < 0
        ):
            # The badge prints this tag beside the move SINCE the report; a report the
            # shares barely answered (or answered the other way) does not name that move.
            tag = tier
    else:
        label_days = window_days
        if price_dates:
            # A stock listed for 9 days has no "Last 30 Days".
            label_days = max(1, min(window_days, (last_bar - price_dates[0]).days))
        window_label = f"Last {label_days} Days" if label_days != 1 else "Last 1 Day"
        tag = tier  # Typical / Notable / Unusual / Extreme

    # ── Chart span: AT LEAST _MIN_CHART_DAYS of history so a short-window
    # move isn't a flat line. Only the sparkline widens for visual context —
    # the DETECTION window (change_pct/window_label/σ/tier above) is unchanged.
    # Using min(detect_idx, min_chart_idx) takes the EARLIER index, so the
    # chart naturally uses the longer span when the move itself is > 1 month.
    if price_dates:
        target = last_bar - timedelta(days=_MIN_CHART_DAYS)
        min_chart_idx = max(0, bisect.bisect_right(price_dates, target) - 1)
    else:
        min_chart_idx = max(0, n - (_MIN_CHART_DAYS + 1))

    if not chosen_event and chosen_ref_idx is not None:
        detect_idx = chosen_ref_idx
    elif chosen_event:
        detect_idx = max(0, min(ref_idx, n - (window_days + 1)))
    else:
        detect_idx = max(0, n - (window_days + 1))

    chart_start = min(detect_idx, min_chart_idx)
    sparkline = recent_prices[chart_start:]
    offset = chart_start

    # Re-index the event marker against the trimmed sparkline.
    event_out: Optional[Dict[str, Any]] = None
    if chosen_event:
        new_idx = chosen_event["index"] - offset
        if 0 <= new_idx < len(sparkline):
            event_out = {
                "tag": chosen_event["tag"],
                "date": chosen_event["date"].strftime("%b ") + str(chosen_event["date"].day),
                "index": new_idx,
            }

    # ── Headlines for the AI narrative prompt — 20 most-recent matches
    headline_evidence = sorted(
        news_candidates, key=lambda c: c["date"], reverse=True,
    )[:20]
    evidence_payload = []
    for c in headline_evidence:
        before_pct = since_pct = None
        # How much of the window's move came before this headline, and how much since: a
        # headline dated after the fall cannot have caused it (ENPH, 2026-12-18).
        before_idx = _close_index_before(c["date"], price_dates)
        if before_idx is not None and before_idx >= ref_idx:
            before_pct = _pct_between(ref_price, recent_prices[before_idx])
            since_pct = _pct_between(recent_prices[before_idx], recent_prices[-1])
        evidence_payload.append({
            "tag": c["tag"],
            "date": c["date"].isoformat(),
            "title": c["title"],
            "site": c["site"],
            "title_match": c["title_match"],
            "move_before_pct": before_pct,
            "move_since_pct": since_pct,
        })
    news_oldest, news_truncated = _news_coverage(news, window_start)

    # ── The report in (or after) the FINAL window, for the prompt ─────
    final_scope = [e for e in events if e["date"] >= window_start]
    earnings_ctx = (
        _earnings_context(
            final_scope[-1], last_bar, recent_prices, price_dates, news, as_of, today_utc,
        )
        if final_scope else None
    )

    # ── Sigma context exposed to iOS for the sub-label ────────────────
    # The band is ONE σ over the window's SESSIONS: the line where the size word turns from
    # Typical to Notable. At 2σ the card said "Normal range: ±21.8%" above "larger than this
    # stock usually moves" for a 12.7% rise (TSLA, 2026-12-27). Hidden (None — shipped apps
    # already drop the label) when only the size floor lifted the tier: "Normal range: ±47%"
    # under a "Notable" pill read as a contradiction (owner, "Hide it when floored").
    sigma_daily_pct = round(sigma_daily * 100, 2) if sigma_daily else None
    expected_band_pct = None
    if sigma_daily and floor_reason is None:
        expected_band_pct = round(sigma_daily * (change_days ** 0.5) * 100, 2)
    z_out = round(z_score, 2) if z_score is not None else None

    floor_out: Optional[Dict[str, Any]] = None
    if floor_reason is not None:
        floor_out = {"reason": floor_reason, "session_move_pct": None, "session_date": None}
        if floor_reason == FLOOR_SINGLE_SESSION and session_pct is not None:
            floor_out["session_move_pct"] = session_pct
            if price_dates and session_idx is not None:
                floor_out["session_date"] = price_dates[session_idx].isoformat()

    return {
        "prices": sparkline,
        "current_price": round(current_price, 2),
        "event": event_out,
        "narrative": None,  # AI fills
        "change_pct": change_pct,
        "direction": direction,
        "window_label": window_label,
        "tag": tag,
        "tier": tier,
        "z_score": z_out,
        "sigma_daily_pct": sigma_daily_pct,
        "expected_band_pct": expected_band_pct,
        "_news_headlines": evidence_payload,  # Pydantic-ignored
        "_change_days": change_days,  # detection-window span in SESSIONS (Pydantic-ignored)
        # The news arm FAILED (an `EmptyAfterFailure`): "no matched headlines" is then an
        # outage, not a finding, and the Stage B prompt must say "could not be checked"
        # rather than let the model narrate a big move as catalyst-free.
        "_news_unavailable": bool(getattr(news, "fetch_failed", False)),
        # False when the reason hunt never ran (an ordinary-size move with no report): the
        # prompt then says the headlines were not checked, not "none in window".
        "_news_scanned": bool(hunt_for_reason),
        "_earnings": earnings_ctx,
        "_earnings_unavailable": earnings_failed,
        "_market": _market_comparison(change_pct, window_start, last_bar, market_series),
        "_floor": floor_out,
        # The window's opening bar and last bar (ISO) — the hourly chart fetches exactly
        # this range instead of reaching into the unsettled session.
        "_window_start": window_start.isoformat(),
        "_last_bar": last_bar.isoformat(),
        # The last DAILY session, kept here because the hourly chart replaces `prices`.
        "_last_session_pct": (
            _pct_between(recent_prices[-2], recent_prices[-1]) if n >= 2 else None
        ),
        "_news_oldest": news_oldest,
        "_news_truncated": news_truncated,
    }


def _empty_price_action(current_price: float) -> Dict[str, Any]:
    """Honest empty state for tickers without enough price history."""
    return {
        "prices": [],
        "current_price": round(current_price, 2) if current_price else 0.0,
        "event": None,
        "narrative": None,
        "change_pct": 0.0,
        "direction": "flat",
        "window_label": f"Last {_DEFAULT_WINDOW} Days",
        "tag": "Typical",
        "tier": "Typical",
        "z_score": None,
        "sigma_daily_pct": None,
        "expected_band_pct": None,
        "_news_headlines": [],
        "_news_unavailable": False,
        "_news_scanned": False,
        "_earnings": None,
        "_earnings_unavailable": False,
        "_market": None,
        "_floor": None,
        "_last_session_pct": None,
        "_news_oldest": None,
        "_news_truncated": False,
    }


def _default_market_dynamics(profile: Dict[str, Any]) -> Dict[str, Any]:
    """Honest empty state when no peer set can be measured.

    `cagr_5yr` and `tam_*` are None so iOS renders "—" placeholders
    rather than misleading zeros. Concentration is the sentinel "unknown"
    (2026-10-22) — never a fabricated "fragmented", and never null: shipped
    iOS builds decode it non-optionally (they map the unknown string to
    Fragmented, what they showed before; builds from 2026-10-22 show "—").
    """
    now_year = datetime.now(timezone.utc).year
    return {
        "industry": profile.get("industry") or "Unknown",
        "concentration": "unknown",
        "cagr_5yr": None,
        "current_tam": 0.0,
        "future_tam": 0.0,
        "current_year": str(now_year),
        "future_year": str(now_year + 5),
        "lifecycle_phase": "mature",
        "tam_source_quote": None,
        "tam_source_label": None,
        "source_grain": None,
        "tam_scope": None,
        "concentration_basis": None,
    }


# A peer-set concentration needs at least this many measured firms: below it HHI >= 1,500
# (10,000 / n) for any shares, so the label could only ever read "oligopoly".
_PEER_CONCENTRATION_MIN_FIRMS = 7


def _aggregates_from_peers(
    focal_profile: Dict[str, Any],
    peer_profiles: List[Dict[str, Any]],
    peer_ratios: Optional[Dict[str, Dict[str, Any]]] = None,
    focal_ratios_ttm: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Derive REVENUE-share concentration from the focal company and its in-hand peers
    (owner decision 2026-10-22, "Revenue-share HHI" — the same basis as the industry
    dossier). The fallback when the dossier has no measured concentration.

    Revenue = profile market cap ÷ `priceToSalesRatioTTM` (`app/utils/implied_revenue`),
    the P/S coming from the ratios-ttm answers the collector already holds (the focal's
    `ratios_ttm`, the peers' `_fetch_peer_ratios`) — no extra FMP call. Guards the dossier's
    universe path gets from its build:
      * a listing whose profile `currency` is not USD is dropped (its cap is in local
        currency, so cap ÷ P/S would mix currencies into one HHI);
      * duplicate (cap, P/S) pairs — two share classes of one company carry the same cap
        and statements — count once;
      * fewer than `_PEER_CONCENTRATION_MIN_FIRMS` (7) positive revenues — below it
        the HHI cannot fall under the oligopoly line — or a revenue LEADER with P/S
        below `MIN_PLAUSIBLE_PS` (corrupt data, WARNING) → None (unmeasured).
    Its basis is "peer_revenue_share": a peer list, never described as the industry.

    Skips CAGR — we'd need historical revenue per peer, too expensive inline.
    """
    from app.services.sector_aggregates_service import compute_hhi
    from app.utils.implied_revenue import MIN_PLAUSIBLE_PS, implied_ttm_revenue_usd

    ratios_by_sym = peer_ratios or {}

    def _peer_ps(profile: Dict[str, Any]) -> Any:
        sym = profile.get("symbol")
        if not isinstance(sym, str) or not sym:
            return None
        row = ratios_by_sym.get(sym) or ratios_by_sym.get(sym.upper()) or {}
        return row.get("priceToSalesRatio") if isinstance(row, dict) else None

    focal_ps = None
    if isinstance(focal_ratios_ttm, list) and focal_ratios_ttm and isinstance(focal_ratios_ttm[0], dict):
        focal_ps = focal_ratios_ttm[0].get("priceToSalesRatioTTM")
    candidates: List[Tuple[Any, Any]] = [(focal_profile, focal_ps)]
    candidates += [(p, _peer_ps(p)) for p in (peer_profiles or []) if isinstance(p, dict)]

    seen: set = set()
    measured: List[Tuple[float, float, str]] = []      # (revenue, cap, symbol)
    for profile, ps in candidates:
        if not isinstance(profile, dict):
            continue
        currency = profile.get("currency")
        if isinstance(currency, str) and currency.strip() and currency.strip().upper() != "USD":
            continue
        cap = profile.get("mktCap")
        rev = implied_ttm_revenue_usd(cap, ps)
        if rev is None or rev <= 0:
            continue
        key = (round(float(cap), -6), round(float(ps), 4))
        if key in seen:
            continue
        seen.add(key)
        measured.append((rev, float(cap), str(profile.get("symbol") or "?")))

    # At least 7: with n firms HHI >= 10000/n, so 6 or fewer read "oligopoly" by
    # arithmetic whatever the shares — a label about the peer list, not the industry.
    if len(measured) < _PEER_CONCENTRATION_MIN_FIRMS:
        return None
    measured.sort(reverse=True)
    lead_rev, lead_cap, lead_sym = measured[0]
    if lead_cap / lead_rev < MIN_PLAUSIBLE_PS:
        logger.warning(
            "peer concentration unmeasured for %s (%s): revenue leader %s implies $%.1fB on a "
            "$%.1fB cap (P/S %.4f < %.2f) — corrupt data",
            focal_profile.get("symbol") if isinstance(focal_profile, dict) else "?",
            focal_profile.get("industry") if isinstance(focal_profile, dict) else "?",
            lead_sym, lead_rev / 1e9, lead_cap / 1e9, lead_cap / lead_rev, MIN_PLAUSIBLE_PS,
        )
        return None
    values = [r for r, _, _ in measured]
    total = sum(values)
    return {
        "hhi": compute_hhi(values),
        "top1_share_pct": (values[0] / total) * 100.0,
        "top2_share_pct": ((values[0] + values[1]) / total) * 100.0,
        "num_constituents": len(values),
        # A PEER SET, not the industry's listed companies: surfaces word it as such.
        "basis": "peer_revenue_share",
    }


def _stated_year(value: Any, quote: str, *, lo: int, hi: int) -> Optional[int]:
    """A 4-digit year from the AI pass, kept only when it lies in [lo, hi] AND appears
    verbatim in the stored quote — so a Stage-A template default ('2025' / '2030') never
    reads as a year the company stated, and the year a user sees is in the quote they see."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    text = str(value).strip()
    if len(text) != 4 or not text.isdigit():
        return None
    year = int(text)
    if not lo <= year <= hi:
        return None
    if not re.search(rf"(?<!\d){text}(?!\d)", quote or ""):
        return None
    return year


def _int_year(value: Any) -> Optional[int]:
    """A data year as an int in 1990..2100 (the collector writes Python ints: research.py
    serves the raw JSONB); None for anything else."""
    if isinstance(value, bool):
        return None
    try:
        year = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return year if 1990 <= year <= 2100 else None


def _normalize_ai_tam_billions(v: Any) -> Optional[float]:
    """Normalize an AI-extracted TAM to BILLIONS (the unit the schema, the
    industry-proxy path, and iOS all expect).

    The Stage-A prompt asks Gemini for TAM as a raw USD number
    ("150000000000 for $150B"), but the value was previously stored as-is — so
    a raw $100T figure rendered as "$100000000000.0T" on iOS (which treats this
    field as billions). Convert raw USD → billions, tolerate an AI that already
    answered in billions, and drop implausible magnitudes (a hallucinated
    > $50T market) so a bad extraction becomes "no figure" — iOS then hides the
    TAM cell instead of showing an absurd number.
    """
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f <= 0:
        return None
    # >= $1M ⇒ a raw-USD figure → convert to billions. A smaller number is
    # assumed to be already-in-billions (AI deviating from the raw-USD contract).
    billions = f / 1e9 if f >= 1e6 else f
    # Industry TAMs run ~$1B–$20T; above ~$50T (≈ half of world GDP) or below
    # ~$100M is a hallucination / unit error → treat as no figure.
    if billions < 0.1 or billions > 50_000:
        return None
    return round(billions, 1)


# The market row's own words (owner decisions 2026-10-22). The figure is US PRODUCTION —
# revenue of US-located businesses, exports in, imports and foreign operations out — never
# "the US market"; a company's earnings-call TAM is its own figure at its own (usually worldwide)
# scope. Backend-authored so the wording changes without an app release; iOS shows them as-is.
_US_REVENUE_LABEL = "US industry revenue"
_US_VALUE_ADDED_LABEL = "US industry value added"
_US_REVENUE_SCOPE_NOTE = (
    "Revenue of US-located businesses, incl. exports; excludes imports and foreign operations."
)
_COMPANY_TAM_SCOPE_NOTE = "Company's own figure — scope as stated."

# A Census row whose figure covers less than the industry name says (owner 2026-12-10, "Yes, start
# them"): its own header and scope line instead of "US industry revenue". A header is drawn on ONE
# line at >= 75% scale on iOS, so keep it within the longest shipped one ("Global advertising
# market", 25 characters) — pinned by a test.
_MARKET_SIZE_OVERRIDES: Dict[str, Tuple[str, str]] = {
    # NAICS 2213 in the Census business surveys counts PRIVATELY owned systems only.
    "Regulated Water": (
        "US private water revenue",
        "Revenue of investor-owned water and sewer systems; municipal systems, most of the US "
        "market, are not counted.",
    ),
}


def _apply_tam_source(
    market_dynamics: Dict[str, Any],
    ai_md: Optional[Dict[str, Any]],
    industry_tam: Optional[Any],
    *,
    start_year: Optional[int] = None,
    ticker: Optional[str] = None,
) -> None:
    """Apply the TAM pair + industry growth attributes, mutating
    `market_dynamics` in place.

    PROJECTION (2026-10-22, owner: "data from today year to the next 5 year"): a MEASURED Census
    row also gets `projection_*` — its value scaled to `start_year` (default: the current
    US/Eastern year) and +5 along the pinned public-domain path of `industry_tam_projection`
    (BLS / CMS / US GDP, or none for a measured-only industry). The projection lives ONLY in those
    new keys: every legacy field keeps its measured meaning for builds that read it, and nothing
    downstream (lifecycle, moat, the LLM digest) reads the projection. `market_size_label` /
    `scope_note` carry the row's header and scope line ("US industry revenue" for a Census row,
    "US industry value added" for a BEA row, the company's own figure for a quote).

    TWO independent decisions (the split is the bug fix):

    TAM PAIR (current_tam, future_tam, years, source label):
      Priority 1 — AI-extracted earnings-call quote, but ONLY when it carries a
        COMPLETE pair: BOTH current AND future as plausible positive numbers,
        plus a non-empty quote. A one-sided quote (e.g. a future "$3T by 2030"
        with no current figure) is REJECTED here — applied alone it renders
        "$0B → $3T" and buries the real current TAM the industry proxy holds.
        (Strict on the quote to prevent fabrication.)
      Priority 2 — industry-level proxy (industry dossier: Census NAICS → FRED,
        resolved upstream) — but ONLY when it measures the industry itself
        (`source_grain == 'industry'`) with a positive TAM. A sector / all-industry
        stand-in is HIDDEN (owner decision 2026-10-01): "Airlines → $2.9T of US
        manufacturing GDP" under a "Market Size (TAM)" header is misinformation,
        and iOS shows no caption that could qualify it.
      Priority 3 — leave 0.0 (iOS renders "—").

    CAGR + lifecycle: taken from the industry dossier whenever it is
      industry-specific, REGARDLESS of which TAM source won. This fixes the
      "CAGR shows —" bug: a valid AI TAM quote used to `return` early and silently
      skip the dossier's CAGR. CAGR only fills when sector_aggregates (higher
      trust) didn't already set it, so that precedence is preserved. A broad
      dossier contributes no CAGR and no lifecycle (both would be the sector's).

    `tam_scope` (the "US"/"Global" header prefix) is set only when a TAM is
    actually shown — the placeholder used to yield "US - Market Size (TAM) —".

    The dossier's measured concentration overrides the peer-set figure whichever
    TAM source won, and even when the dossier's TAM is hidden: it comes from the
    industry's constituents, not from FRED/Census.
    """
    # ── TAM PAIR ──────────────────────────────────────────────────────
    ai_tam_applied = False
    if isinstance(ai_md, dict):
        quote_raw = ai_md.get("tam_source_quote")
        quote = quote_raw.strip() if isinstance(quote_raw, str) else ""
        if quote:
            # Normalize to BILLIONS + drop implausible magnitudes. (Was stored
            # as raw USD, so a $100T figure rendered as "$100000000000.0T".)
            current = _normalize_ai_tam_billions(ai_md.get("current_tam"))
            future = _normalize_ai_tam_billions(ai_md.get("future_tam"))

            # Require BOTH sides — a one-sided quote renders "$0B → $X" (or
            # "$X → $0B") and hides the proxy's complete current+future+CAGR.
            if current is not None and future is not None:
                stored_quote = quote[:200]
                market_dynamics["current_tam"] = current
                market_dynamics["future_tam"] = future
                market_dynamics["tam_source_quote"] = stored_quote
                market_dynamics["tam_source_label"] = "Earnings call quote"
                market_dynamics["tam_basis"] = "company_quote"

                # The company's own years — only as STATED in the quote the user sees
                # (a Stage-A template default never reads as stated), and in range.
                report_year = datetime.now(timezone.utc).year
                tam_year = _stated_year(ai_md.get("current_year"), stored_quote,
                                        lo=report_year - 3, hi=report_year)
                market_dynamics["tam_year"] = tam_year
                market_dynamics["tam_target_year"] = _stated_year(
                    ai_md.get("future_year"), stored_quote,
                    lo=max(tam_year or report_year, report_year) + 1, hi=report_year + 15,
                )
                # Legacy future_year (builds <= 1.1, which show it under the company's
                # future_tam): the AI's 4-digit year as before, so a far-off "$2.5T by
                # 2050" keeps 2050 — never the now+5 default under the company's
                # figure. current_year stays the generation year, so an old build does
                # not compound a fresh quote. The new card reads tam_target_year only.
                fy = ai_md.get("future_year")
                if isinstance(fy, (int, str)) and not isinstance(fy, bool):
                    fy_text = str(fy).strip()
                    if fy_text.isdigit() and len(fy_text) == 4 and 1990 <= int(fy_text) <= 2100:
                        market_dynamics["future_year"] = fy_text
                market_dynamics["scope_note"] = _COMPANY_TAM_SCOPE_NOTE
                ai_tam_applied = True

    # Is the dossier's figure about THIS industry, with a real TAM? A plain
    # `IndustryTAM` (no grain attribute) comes from Census / an industry FRED
    # mapping and counts as industry-level.
    dossier_tam = (
        _finite_or_none(getattr(industry_tam, "current_tam", None))
        if industry_tam is not None else None
    )
    dossier_is_specific = (
        dossier_tam is not None
        and dossier_tam > 0
        and getattr(industry_tam, "source_grain", None) in (None, "industry")
        and _industry_keeps_its_own_source(industry_tam, ticker)
    )

    if not ai_tam_applied and industry_tam is not None:
        if dossier_is_specific:
            # Priority 2: industry-level proxy (Census → FRED chain, or the
            # pre-computed industry_dossier row).
            market_dynamics["current_tam"] = industry_tam.current_tam
            market_dynamics["future_tam"] = industry_tam.future_tam
            market_dynamics["current_year"] = industry_tam.current_year
            market_dynamics["future_year"] = industry_tam.future_year
            market_dynamics["tam_source_label"] = industry_tam.source_label
            # Measured: the card shows current_tam at ITS year, never a projection.
            market_dynamics["tam_basis"] = "measured"
            market_dynamics["tam_year"] = _int_year(industry_tam.current_year)
            market_dynamics["tam_target_year"] = None

            # `source_grain` is set when the proxy is an IndustryDossier.
            grain = getattr(industry_tam, "source_grain", None)
            if grain:
                market_dynamics["source_grain"] = grain

            _apply_tam_projection(market_dynamics, industry_tam, start_year, ticker)

    # Industry-wide concentration (revenue shares of ALL the industry's listed
    # constituents, computed quarterly) is more authoritative than the focal
    # ticker's peer-set figure computed live. Override when measured — WHATEVER
    # won the TAM pair (2026-10-22: gated on the non-quote path, a report whose
    # TAM came from an earnings-call quote kept the peer label and so the same
    # industry read "fragmented" or "oligopoly" by TAM source) and even when the
    # TAM above is hidden, since it does not come from FRED/Census.
    if industry_tam is not None:
        dossier_concentration = getattr(industry_tam, "concentration_label", None)
        if dossier_concentration:
            market_dynamics["concentration"] = dossier_concentration
            market_dynamics["concentration_basis"] = getattr(industry_tam, "concentration_basis", None)

    # ── CAGR + lifecycle from the dossier — applied REGARDLESS of which TAM
    #    source won, so a valid AI TAM quote can't blank out the dossier's
    #    CAGR (the "CAGR shows —" bug). ──────────────────────────────────
    if industry_tam is not None:
        # Scope label ("US") follows the industry's resolved data source — set only
        # when the MEASURED industry figure is shown: never over "—" (the tester's
        # "US - Market Size (TAM) —"), never from a broad stand-in the card hides, and
        # never on a company's earnings-call quote (2026-10-22: with Phase B retired
        # every dossier is 'us', so an inherited scope put "US" over a usually-GLOBAL
        # company TAM).
        shown_tam = _finite_or_none(market_dynamics.get("current_tam"))
        if dossier_is_specific and not ai_tam_applied and shown_tam is not None and shown_tam > 0:
            market_dynamics["tam_scope"] = getattr(industry_tam, "tam_scope", "us")
        # Dossier-derived lifecycle wins outright when present (derived from the
        # industry's CAGR). From a BROAD dossier nothing is trusted: its phase came
        # from the sector-wide CAGR (the constituent-count 'emerging' it used to
        # carry is retired, 2026-10-09).
        dossier_lifecycle = getattr(industry_tam, "lifecycle_phase", None)
        if not dossier_is_specific:
            dossier_lifecycle = None
        if dossier_lifecycle and dossier_lifecycle != "mature":
            # `mature` is the dataclass default — only override when the
            # dossier produced a non-default classification (a real signal).
            market_dynamics["lifecycle_phase"] = dossier_lifecycle

        # Surface the industry's realized average yearly growth, with its real
        # window, only from an industry-specific dossier (and only when nothing set
        # a rate first).
        if dossier_is_specific and market_dynamics.get("cagr_5yr") is None:
            cagr = _finite_or_none(getattr(industry_tam, "cagr_5y_pct", None))
            if cagr is not None:
                market_dynamics["cagr_5yr"] = cagr + 0.0        # never -0.0 ("+-0.0%")
                start = _int_year(getattr(industry_tam, "cagr_start_year", None))
                end = _int_year(getattr(industry_tam, "current_year", None))
                if start is not None and end is not None and start < end:
                    market_dynamics["cagr_start_year"] = start
                    market_dynamics["cagr_end_year"] = end
                market_dynamics["growth_source_label"] = getattr(industry_tam, "source_label", None)
                # Legacy promotion — only when the proxy didn't publish a
                # lifecycle (plain IndustryTAM, not a dossier). Through the one
                # classifier, so it carries the same ±1%/yr dead band.
                if not dossier_lifecycle and market_dynamics.get("lifecycle_phase") == "mature":
                    promoted = _classify_lifecycle(cagr)
                    if promoted != "mature":
                        market_dynamics["lifecycle_phase"] = promoted


def _industry_keeps_its_own_source(industry_tam: Any, ticker: Optional[str]) -> bool:
    """False for a stored dossier row whose industry the code no longer maps to an industry-grain
    source (`industry_tam_service.stored_row_lost_its_source`, shared with the moat Network Effects
    input). Such a row keeps its old 'industry' grain until the next dossier refresh, so an industry
    withdrawn on purpose (2026-12-10: Software - Services, Marine Shipping, Renewable Utilities)
    would otherwise keep its figure, growth and phase until someone ran that refresh. A live
    `IndustryTAM` carries no name → True. A failure → True and logged: the check only ever HIDES
    the industry's figures, it never invents them."""
    try:
        from app.services.industry_tam_service import stored_row_lost_its_source

        if not stored_row_lost_its_source(industry_tam):
            return True
    except Exception as e:  # noqa: BLE001 — the check must never cost the report its market row
        logger.exception("[report-industry-tam] ticker=%s industry=%r step=own_source_check: %s: %s — "
                         "row kept", ticker, getattr(industry_tam, "industry", None), type(e).__name__, e)
        return True
    logger.info("[report-industry-tam] ticker=%s industry=%r: stored industry-grain row, but the industry "
                "has no own source in code any more — its TAM, growth and phase are not used (the next "
                "dossier refresh rewrites the row)", ticker, getattr(industry_tam, "industry", None))
    return False


def _apply_tam_projection(
    market_dynamics: Dict[str, Any],
    industry_tam: Any,
    start_year: Optional[int],
    ticker: Optional[str] = None,
) -> None:
    """Header, scope line and projected pair for a MEASURED industry row (the measured branch of
    `_apply_tam_source` calls it after copying the figure). Adds keys only, all inside one guard:
    any failure — an import, a bad table, a bug — leaves the measured row exactly as it was and
    logs `[report-industry-tam] step=tam_projection` with the ticker.

    GLOBAL ROW (owner 2026-10-24, "Replace with global"): on a Census row of an industry with a
    published global estimate (`industry_global_market`: chips, chip equipment, advertising,
    internet content), the header, scope line and projection are the WORLDWIDE market's
    (`projection_basis = "global_estimate"`) instead of the US path. The legacy fields keep the
    measured US figure either way; with no usable global row the US path applies as before."""
    industry = getattr(industry_tam, "industry", None) or market_dynamics.get("industry")
    added: Dict[str, Any] = {}
    try:
        from app.services.industry_global_market import project_global_market
        from app.services.industry_tam_projection import current_year_et, project_industry_tam
        from app.services.industry_tam_service import census_label_codes

        label = getattr(industry_tam, "source_label", None)
        if census_label_codes(label) is not None:
            year = start_year if start_year is not None else current_year_et()
            global_row = project_global_market(industry=industry, start_year=year)
            if global_row is not None:
                added.update(global_row.response_fields())
            else:
                header, note = _MARKET_SIZE_OVERRIDES.get(
                    industry, (_US_REVENUE_LABEL, _US_REVENUE_SCOPE_NOTE))
                added["market_size_label"] = header
                added["scope_note"] = note
                projection = project_industry_tam(
                    industry=industry,
                    measured_tam_b=_finite_or_none(getattr(industry_tam, "current_tam", None)),
                    measured_year=market_dynamics.get("tam_year"),
                    source_label=label,
                    start_year=year,
                )
                if projection is not None:
                    added.update(projection.response_fields())
        elif isinstance(label, str) and label.startswith("BEA "):
            # BEA GDP-by-industry (Railroads, or a backup while Census is down) is value added,
            # not revenue: its own header, no revenue scope line, never a projection.
            added["market_size_label"] = _US_VALUE_ADDED_LABEL
    except Exception as e:  # noqa: BLE001 — a projection failure must never cost the report
        logger.exception("[report-industry-tam] ticker=%s industry=%r step=tam_projection: %s: %s — "
                         "measured value only", ticker, industry, type(e).__name__, e)
        return
    market_dynamics.update(added)


def _apply_peer_score_baseline(
    dims: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Normalize every moat dimension into the shape iOS declares.

    `peer_score`: AI Stage A frequently leaves it at the 0.0 default from the JSON
    template. A 0.0 collapses the gray "Peer Avg" polygon to the radar centre,
    making it invisible. Replace any `<= 0` value with 5.0 (midpoint of the 0-10
    scale) so the polygon is always anchored at a sensible reference — AI is free to
    write higher / lower values when it actually has signal.

    `score` and `name`: coerced HERE because on the `ai_legacy` tier these come
    straight out of free-form Gemini JSON and were the ONLY dimension fields never
    typed. Swift declares `MoatDimensionDTO.score: Double` and `name: String`
    non-optionally, and the deep pipeline never validates its output against
    `TickerReportResponse` before writing `research_reports.ticker_report_data` —
    `GET /research/reports/{id}/ticker-report` serves that JSONB raw. So a single
    `"score": null` (or `"7"`, or an omitted key) from one Stage-A call did not
    degrade one pillar: it threw in Swift's synthesized `init(from:)`, collapsing the
    ENTIRE report screen to "Received unexpected data from the server" — every time
    that report is opened, forever, after the user paid 20 credits for it. A pillar
    with no usable score is DROPPED instead, which the radar now renders as an honest
    "scores unavailable" state rather than a fabricated 0.

    `peer_source` (2026-10-28): the ≤0 → 5.0 lift applies only to a NON-industry peer (the
    AI's template 0.0); a real industry average of 0.0 (Gold's Intangible Assets) stays 0.0.
    Every lifted value is tagged `baseline`. `peer_score` itself is never null: iOS decodes
    it as a non-optional Double, so a null would fail the whole report.
    """
    out: List[Dict[str, Any]] = []
    for d in dims:
        if not isinstance(d, dict):
            continue
        name = d.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        score = _finite_or_none(d.get("score"))
        if score is None:
            continue
        d["name"] = name.strip()
        d["score"] = max(0.0, min(10.0, score))

        peer = _finite_or_none(d.get("peer_score"))
        industry_peer = d.get("peer_source") == MOAT_PEER_SOURCE_INDUSTRY
        if peer is None or (peer <= 0 and not industry_peer):
            d["peer_score"] = 5.0
            d["peer_source"] = MOAT_PEER_SOURCE_BASELINE
        else:
            d["peer_score"] = max(0.0, min(10.0, peer))
            if d.get("peer_source") not in (
                MOAT_PEER_SOURCE_INDUSTRY, MOAT_PEER_SOURCE_AI, MOAT_PEER_SOURCE_BASELINE,
            ):
                # A caller that built the dim without a tag: a peer it cannot vouch for.
                d["peer_source"] = MOAT_PEER_SOURCE_BASELINE
        out.append(d)
    return out


def _finite_or_none(v: Any) -> Optional[float]:
    """`float(v)` when that yields a real number, else None.

    NaN/±Inf are rejected as well as unparseable values: they survive `float()` but
    are not representable in JSON, so FastAPI (`allow_nan=False`) 500s the whole
    response rather than shipping them, and `jsonb` cannot store them at all.
    """
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# ── Moat coverage note ───────────────────────────────────────────────
#
# Some industries (mining, banks, insurers, REITs, utilities) have real
# moats that don't show up in financial-statement metrics — reserve life
# for miners, deposit franchises for banks, regulatory licensing for
# insurers, etc. When a pillar's peer_average sits at 0-1 (no peer
# carries that metric) or at the 5.0 baseline (no benchmark row exists
# for this industry yet), users see a flat / collapsed corner of the
# Moat radar and may assume the report is broken. The helper below
# detects these "wrong pillar for this industry" cases and emits an
# explanatory sentence appended to `competitive_insight` so the iOS
# Industry & Competitive Moat panel can read it inline.

_MOAT_ARCHETYPE_KEYWORDS: List[Tuple[str, Tuple[str, ...]]] = [
    ("mining", (
        "gold", "silver", "copper", "mining", "precious metals",
        "aluminum", "steel", "coal", "iron ore",
    )),
    ("insurance", ("insurance", "healthcare plans")),
    ("bank", ("banks", "capital markets", "credit services")),
    ("reit", ("reit", "real estate")),
    # FMP's live names are "Regulated Gas" / "Regulated Electric" / "Regulated Water":
    # without "regulated " a gas distributor fell through to energy's "gas".
    ("utility", ("utilities", "regulated ")),
    ("energy", ("oil", "gas", "pipeline")),
]

_MOAT_ARCHETYPE_EXPLANATIONS: Dict[str, str] = {
    "mining":    "mining moats are physical (reserves, cost position), not balance-sheet IP.",
    "insurance": "insurer moats are scale and regulatory licensing, not balance-sheet IP.",
    "bank":      "bank moats are deposit franchises, not balance-sheet IP.",
    "reit":      "REIT moats are property-driven, not R&D-driven.",
    "utility":   "utility moats are regulated territory, not R&D-driven.",
    "energy":    "energy moats are physical assets (reserves, infrastructure), not R&D-driven.",
}


def _classify_industry_archetype(industry: Optional[str]) -> Optional[str]:
    """Map an industry name to one of the archetypes that have a tailored
    coverage-note. Returns None when no archetype matches; the caller
    falls back to a generic explanation.
    """
    if not isinstance(industry, str) or not industry:
        return None
    lo = industry.lower()
    for archetype, keywords in _MOAT_ARCHETYPE_KEYWORDS:
        if any(k in lo for k in keywords):
            return archetype
    return None


def _build_moat_coverage_note(
    moat_dims: List[Dict[str, Any]],
    industry: Optional[str],
) -> Optional[str]:
    """Detect pillars where the data doesn't really apply to the industry
    and return a short note to append to `competitive_insight`. Returns
    None when every pillar resolved cleanly (no weak coverage to flag).

    A pillar is considered weak when either:
      1. `peer_score <= 2.0` AND `score <= 2.5` — uniformly-low signal,
         meaning the industry as a whole doesn't carry that metric
         (e.g. R&D in mining, intangibles in insurance).
      2. `peer_source == "baseline"` AND the pillar's source is grounded or
         ai_legacy — the deterministic path couldn't resolve AND no
         industry benchmark row exists, so we fell back twice. The
         radar's gray corner sits at the sentinel midpoint (it used to be
         read as `peer_score == 5.0`, which also caught a real 5.0 industry
         average).
    """
    weak: List[str] = []
    for d in moat_dims:
        if not isinstance(d, dict):
            continue
        # A real industry 0.0 is a reading (2026-10-28: no longer lifted to 5.0).
        peer = _finite_or_none(d.get("peer_score"))
        score = _finite_or_none(d.get("score"))
        if peer is None or score is None:
            continue
        source = d.get("source")
        # Uniformly-low — focal AND peer both near zero
        if peer <= 2.0 and score <= 2.5:
            weak.append(d.get("name") or "")
            continue
        # Baseline-sentinel — no industry peer row AND focal also
        # couldn't resolve deterministically
        if d.get("peer_source") == MOAT_PEER_SOURCE_BASELINE and source in ("grounded", "ai_legacy"):
            weak.append(d.get("name") or "")

    weak = [w for w in weak if w]
    if not weak:
        return None

    if len(weak) == 1:
        pillar_phrase = weak[0]
    elif len(weak) == 2:
        pillar_phrase = " and ".join(weak)
    else:
        pillar_phrase = ", ".join(weak[:-1]) + f", and {weak[-1]}"

    archetype = _classify_industry_archetype(industry)
    if archetype and archetype in _MOAT_ARCHETYPE_EXPLANATIONS:
        explanation = _MOAT_ARCHETYPE_EXPLANATIONS[archetype]
    else:
        explanation = (
            "this industry's real moats aren't captured by financial-statement metrics."
        )
    return f" Note: {pillar_phrase} flat — {explanation}"


# ── Macro risk-factor derivation ─────────────────────────────────────


def _macro_trend(change_pct: Optional[float]) -> str:
    """Map a signed 1M change into the iOS trend enum.

    Positive change → 'worsening' for risk-shaped indicators (oil,
    gold rallying, VIX spiking). Caller may invert when the indicator
    semantics are reversed (e.g. copper: a decline is the worry).
    """
    if change_pct is None:
        return "stable"
    if change_pct > 1.0:
        return "worsening"
    if change_pct < -1.0:
        return "improving"
    return "stable"


# ── Threat-level math (composite breadth + tail) ──────────────────────


# String severity ↔ 1–5 int mapping. The deterministic builders emit
# severities ≥ "elevated" (2); a "low" reading is silenced rather than
# emitted, so the composite formula only sees materially-active factors.
_SEVERITY_INT: Dict[str, int] = {
    "low": 1,
    "elevated": 2,
    "high": 3,
    "severe": 4,
    "critical": 5,
}
_INT_TO_SEVERITY: Dict[int, str] = {v: k for k, v in _SEVERITY_INT.items()}


# Tier cutoffs for the composite score (0.5×breadth + 0.5×tail).
# Calibrated so a lone HIGH (3) signal reads HIGH, a multi-front SEVERE
# stack lands SEVERE, and a full-blown crisis hits CRITICAL.
def _composite_to_tier(composite: float) -> str:
    if composite > 4.5:
        return "critical"
    if composite > 3.5:
        return "severe"
    if composite > 2.5:
        return "high"
    if composite > 1.5:
        return "elevated"
    return "low"


# Sector → risk_group → β sensitivity multiplier. β ∈ [0.5, 1.5].
# Defaults to 1.0 for any (sector, group) not listed. Inverted-exposure
# cases (e.g. Energy benefits from high oil) are NOT modeled with
# negative β — instead the oil card of
# `_build_macro_risk_factors_from_indicators` is skipped for the Energy
# sector when oil RISES (a fall is still its risk). Risk groups:
#   rates, yield_curve, real_rate, inflation, inflation_exp,
#   credit, oil, fx, vix, manufacturing, unemployment, claims,
#   geopolitical, regulation
_MACRO_SENSITIVITY_BY_SECTOR: Dict[str, Dict[str, float]] = {
    "Real Estate": {
        "rates": 1.5, "real_rate": 1.5, "yield_curve": 1.3,
        "credit": 1.3, "oil": 0.6, "inflation": 1.1,
    },
    "Financial Services": {
        "yield_curve": 1.4, "credit": 1.4, "rates": 1.2,
        "real_rate": 1.2, "unemployment": 1.2,
    },
    "Financials": {  # alternative naming sometimes returned by FMP
        "yield_curve": 1.4, "credit": 1.4, "rates": 1.2,
        "real_rate": 1.2, "unemployment": 1.2,
    },
    "Utilities": {
        "rates": 1.3, "real_rate": 1.3, "oil": 0.6, "inflation": 0.9,
    },
    "Consumer Defensive": {  # FMP wording for staples
        "inflation": 0.8, "oil": 0.7, "fx": 1.1, "unemployment": 0.8,
    },
    "Consumer Cyclical": {  # FMP wording for discretionary
        "inflation": 1.3, "unemployment": 1.3, "rates": 1.2,
        "claims": 1.3, "credit": 1.2,
    },
    "Energy": {
        "oil": 1.5, "credit": 1.2, "fx": 1.1, "inflation": 0.9,
    },
    "Industrials": {
        "oil": 1.2, "fx": 1.2, "claims": 1.3, "manufacturing": 1.4,
        "rates": 1.1,
    },
    "Technology": {
        "rates": 1.3, "real_rate": 1.3, "oil": 0.5,
        "inflation": 0.9, "fx": 1.2, "geopolitical": 1.3,
    },
    "Communication Services": {
        "rates": 1.2, "regulation": 1.3, "fx": 1.1,
    },
    "Healthcare": {
        "regulation": 1.4, "rates": 0.8, "oil": 0.7, "inflation": 0.9,
    },
    "Basic Materials": {  # FMP wording for materials
        "oil": 1.2, "fx": 1.3, "manufacturing": 1.4, "inflation": 1.2,
    },
}


# category/title → risk_group fallback for AI-emitted factors and any
# deterministic factor that didn't carry `_risk_group`. Tries category
# first, then title-keyword. Returns "geopolitical" as a default since
# that's where un-categorized AI factors usually live.
def _infer_risk_group(category: str, title: str = "") -> str:
    cat = (category or "").lower()
    t = (title or "").lower()
    if cat == "inflation":
        if "breakeven" in t or "expectation" in t:
            return "inflation_exp"
        return "inflation"
    if cat == "interest_rates":
        if "curve" in t or "spread" in t or "2y" in t:
            return "yield_curve"
        if "real" in t:
            return "real_rate"
        return "rates"
    if cat == "currency":
        if "gold" in t or "safe-haven" in t:
            return "credit"  # gold flow ≈ risk-off / credit stress proxy
        return "fx"
    if cat == "energy":
        return "oil"
    if cat == "credit":
        return "credit"
    if cat == "supply_chain":
        return "manufacturing"
    if cat == "recession":
        if "unemploy" in t or "sahm" in t:
            return "unemployment"
        if "claim" in t or "icsa" in t:
            return "claims"
        return "unemployment"
    if cat == "regulation":
        if "volatility" in t or "vix" in t:
            return "vix"
        return "regulation"
    if cat == "geopolitical":
        return "geopolitical"
    return "geopolitical"


# Threshold band evaluator. `bands` is an ordered tuple of upper
# bounds keyed to (elevated, high, severe, critical) — anything below
# the first bound is LOW. Direction-aware: with reverse=True, lower
# values trip higher severities (used for yield curve, where spread
# < 0 is severe).
def _classify_indicator_severity(
    value: float,
    bands: Tuple[float, float, float, float],
    *,
    reverse: bool = False,
) -> Tuple[str, int, float]:
    """Return (severity_str, severity_int 1-5, impact 0-1).

    Bands are interpreted as boundary thresholds. With reverse=False
    and bands=(2, 3, 4, 5): value<2 LOW (1), 2≤v<3 ELEV (2), 3≤v<4
    HIGH (3), 4≤v<5 SEVERE (4), v≥5 CRIT (5). With reverse=True the
    comparisons flip.
    """
    elev, high, severe, crit = bands
    if reverse:
        if value <= crit:
            sev_int = 5
        elif value <= severe:
            sev_int = 4
        elif value <= high:
            sev_int = 3
        elif value <= elev:
            sev_int = 2
        else:
            sev_int = 1
    else:
        if value >= crit:
            sev_int = 5
        elif value >= severe:
            sev_int = 4
        elif value >= high:
            sev_int = 3
        elif value >= elev:
            sev_int = 2
        else:
            sev_int = 1
    impact = max(0.05, min(1.0, sev_int / 5.0))
    return _INT_TO_SEVERITY[sev_int], sev_int, impact


def _beta(sector: Optional[str], risk_group: str) -> float:
    """Look up the (sector, risk_group) sensitivity multiplier.

    Defaults to 1.0 for any unmapped combo so the composite degrades
    gracefully when FMP returns an unfamiliar sector string.
    """
    if not sector:
        return 1.0
    table = _MACRO_SENSITIVITY_BY_SECTOR.get(sector)
    if not table:
        return 1.0
    return float(table.get(risk_group, 1.0))


# Risk groups where a fall is good news for a company: a weaker dollar, lower yields, Fed
# easing. Oil is NOT one: a collapse in crude is an adverse demand signal of its own.
_TAILWIND_RISK_GROUPS = frozenset({"fx", "rates"})


def _is_macro_tailwind(rf: Dict[str, Any]) -> bool:
    """A factor whose own sentence calls it a tailwind. Shown, never scored as a threat."""
    if rf.get("trend") != "improving":
        return False
    group = rf.get("_risk_group") or _infer_risk_group(
        rf.get("category") or "", rf.get("title") or "",
    )
    return group in _TAILWIND_RISK_GROUPS


def _tailwind_severity(
    sev: str, sev_int: int, impact: float, favourable: bool,
) -> Tuple[str, float]:
    """(severity, impact) to EMIT. A favourable move is graded on its size, so a 6.5% fall in
    the dollar carried a red "severe" icon over the word "tailwind": at most 'elevated'."""
    if favourable and sev_int > 2:
        return _INT_TO_SEVERITY[2], 2 / 5.0
    return sev, impact


def _build_macro_risk_factors_from_indicators(
    indicators: List[Dict[str, Any]],
    sector: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Translate the macro indicator snapshot into MacroRiskFactor entries.

    Oil/gold/rates/dollar are gated on a 3-month window (regime shifts, not weekly
    noise); volatility is gated on an absolute LEVEL, because a 35 → 36 reading is
    HIGH stress even though the Δ is invisible. The 3M window prefers `change_3m_pct`
    and falls back to `change_1m_pct`.

    Each emitted factor carries `_risk_group` for `_compute_macro_threat` sector β lookup.
    `sector` gates the one inverted exposure: RISING oil is no risk for an Energy company
    (its card said "pressures margins" on producers' reports). Skipped rather than worded as
    a tailwind — the sector also holds refiners and solar names.

    ⚠️ **Two sets of bands were re-derived when the sources changed** (see `_MACRO_SERIES`).
    A band calibrated for one instrument is not transferable to a different one, and
    carrying the old numbers over would have silently changed how often each card fires:

    * **Volatility** was the Cboe VIX (implied); it is now SPY realized volatility. These
      are different quantities — correlation on levels is only +0.35. Bands were
      percentile-matched against `VIXCLS` over 2016-01-01→2026-09-05 (n≈2,663 sessions):
      VIX 16/22/30/40 sit at the 43.0/77.7/94.3/98.6th percentiles, which map to realized
      **11.1 / 18.6 / 27.8 / 51.3**, rounded to 11 / 18.5 / 28 / 50. Sanity check on the
      day of the change: VIX 15.3 (below its old floor) and realized 8.0 (below the new
      one) — both correctly emit nothing.
    * **The dollar** was `DXY`; it is now FRED's BROAD trade-weighted index, which is
      less volatile because it spans 26 currencies rather than 6. Measured over the same
      window, the old 2/5/8/12 bands land at the **56.7 / 93.6 / 99.8 / 100.0th**
      percentiles on the broad index — i.e. the top two tiers become unreachable.
      Percentile-matched to UUP (a DXY tracker) they become **1.5 / 4 / 6 / 9**.

    Oil and rates keep their bands: FRED `DCOILWTICO` is the same WTI benchmark the old
    `CLUSD` quoted, and a % change in `DGS10` is the same quantity as a % change in
    `^TNX`. Gold keeps its bands because GLD's only drift from spot is its expense ratio.
    """
    if not indicators:
        return []

    by_sym = {row["symbol"]: row for row in indicators}
    out: List[Dict[str, Any]] = []

    def _three_month(row: Dict[str, Any]) -> Optional[float]:
        v = row.get("change_3m_pct")
        if v is None:
            v = row.get("change_1m_pct")
        return None if v is None else float(v)

    # ── WTI Crude oil — 3-mo % (energy shock window) ────────────────
    oil = by_sym.get("WTI")
    if oil:
        change_3m = _three_month(oil)
        if change_3m is not None:
            sev, sev_int, impact = _classify_indicator_severity(
                abs(change_3m), (10.0, 20.0, 35.0, 50.0),
            )
            if sev_int >= 2 and not (sector == "Energy" and change_3m > 0):
                out.append({
                    "category": "energy",
                    "title": "Oil Price Pressure",
                    "impact": round(impact, 2),
                    "trend": _macro_trend(change_3m),
                    "severity": sev,
                    "description": (
                        f"WTI crude {'+' if change_3m >= 0 else ''}{change_3m:.1f}% "
                        "over the last 3 months — "
                        f"{'energy shock feeds CPI and pressures margins.' if change_3m > 0 else 'sharp drawdown weighs on energy-linked earnings.'}"
                    ),
                    "_risk_group": "oil",
                })

    # ── Gold — 3-mo % (flight-to-safety / risk-off proxy) ───────────
    gold = by_sym.get("GOLD")
    if gold:
        change_3m = _three_month(gold)
        if change_3m is not None:
            # Only RISING gold is risk-off; falling gold is neutral.
            if change_3m >= 3.0:
                sev, sev_int, impact = _classify_indicator_severity(
                    change_3m, (3.0, 8.0, 15.0, 25.0),
                )
                if sev_int >= 2:
                    out.append({
                        "category": "currency",
                        "title": "Gold / Safe-Haven Flow",
                        "impact": round(impact, 2),
                        "trend": "worsening",
                        "severity": sev,
                        "description": (
                            f"Gold +{change_3m:.1f}% over 3 months — classic "
                            "flight-to-safety signal alongside other risk-off flows."
                        ),
                        "_risk_group": "credit",
                    })

    # ── Copper / "Industrial Demand Weakness" — REMOVED, not re-pointed ────
    #
    # FMP 402s `HGUSD`, and copper has no honest substitute. The only entitled proxies
    # are futures-based funds, whose roll drag makes them a different asset: CPER drifted
    # +11pp from copper over 5.5 years, and its siblings are far worse (USO +202pp vs
    # WTI, UNG −70pp vs Henry Hub). FRED's copper series is monthly, IMF-copyrighted and
    # ~2 months stale — useless for a 1-month industrial-demand signal.
    #
    # `documents/legal/fmp-16-datasets-build-or-free.md` rules this DROP. Do not "restore"
    # it with CPER: a wrong number under a "Dr. Copper" heading is worse than no card.
    # `supply_chain` therefore produces no factor at all.

    # ── Equity volatility — absolute LEVEL (volatility regime) ──────
    # REALIZED, not implied. The description says so: it used to print
    # "VIX at 15.3", and printing a Cboe index level is display of licensed IP whose
    # FRED reprint permission runs to FRED, not to us. Bands are percentile-matched,
    # not inherited — see this function's docstring.
    vol = by_sym.get("VOL")
    if vol and vol.get("level") is not None:
        vol_level = float(vol["level"])
        sev, sev_int, impact = _classify_indicator_severity(
            vol_level, (11.0, 18.5, 28.0, 50.0),
        )
        change_1m = vol.get("change_1m_pct")
        if sev_int >= 2:
            out.append({
                "category": "volatility",  # market-regime / equity-vol front
                "title": "Risk-Off Volatility Regime",
                "impact": round(impact, 2),
                "trend": (
                    "worsening" if change_1m and float(change_1m) > 5
                    else "stable"
                ),
                "severity": sev,
                "description": (
                    f"S&P 500 realized volatility {vol_level:.1f}% annualized — "
                    f"equity vol regime "
                    f"{'in stress band.' if sev_int >= 3 else 'above benign-cycle norms.'}"
                ),
                "_risk_group": "vix",
            })

    # ── 10Y Treasury yield, 3-month MOVE ────────────────────────────
    # Distinct from the FRED block's DGS10 factor, which scores the LEVEL. This one
    # scores the CHANGE, so a yield that is high-but-stable and one that has just
    # repriced 20% are not the same card. Both now read the same series.
    #
    # ⚠️ The comment here used to justify this as catching "sharp moves between the
    # monthly FRED snapshots". That rationale was void: `DGS10` is a DAILY series.
    # The real justification is level-vs-change, above.
    tnx = by_sym.get("UST10Y")
    if tnx:
        change_3m = _three_month(tnx)
        if change_3m is not None and abs(change_3m) >= 8.0:
            sev, sev_int, impact = _classify_indicator_severity(
                abs(change_3m), (8.0, 15.0, 25.0, 40.0),
            )
            sev, impact = _tailwind_severity(sev, sev_int, impact, change_3m < 0)
            if sev_int >= 2:
                out.append({
                    "category": "interest_rates",
                    "title": "Sharp Rate Move",
                    "impact": round(impact, 2),
                    "trend": "worsening" if change_3m > 0 else "improving",
                    "severity": sev,
                    "description": (
                        f"10Y Treasury yield {'+' if change_3m >= 0 else ''}{change_3m:.1f}% "
                        "over 3 months — "
                        f"{'multiple compression risk.' if change_3m > 0 else 'multiple-expansion tailwind.'}"
                    ),
                    "_risk_group": "rates",
                })

    # ── USD index — 3-mo % (multinational FX translation risk) ─────
    dxy = by_sym.get("USD")
    if dxy:
        change_3m = _three_month(dxy)
        if change_3m is not None:
            # Re-derived for the BROAD index — the old DXY bands put the top two tiers
            # at the 99.8th percentile and beyond here. See the docstring.
            sev, sev_int, impact = _classify_indicator_severity(
                abs(change_3m), (1.5, 4.0, 6.0, 9.0),
            )
            sev, impact = _tailwind_severity(sev, sev_int, impact, change_3m < 0)
            if sev_int >= 2:
                out.append({
                    "category": "currency",
                    "title": "USD Strength" if change_3m > 0 else "USD Weakness",
                    "impact": round(impact, 2),
                    "trend": "worsening" if change_3m > 0 else "improving",
                    "severity": sev,
                    "description": (
                        f"US dollar index {'+' if change_3m >= 0 else ''}{change_3m:.1f}% "
                        "over 3 months — "
                        f"{'foreign-revenue translation drag.' if change_3m > 0 else 'tailwind for international revenue.'}"
                    ),
                    "_risk_group": "fx",
                })

    for f in out:
        f["_source"] = "deterministic"
    return out


def _build_macro_risk_factors_from_fred(
    fred: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Translate FRED snapshots into MacroRiskFactor entries.

    Each snapshot becomes at most one factor — silenced entirely when
    the latest value is below the ELEVATED threshold (severity_int=1).
    Embeds the actual number in `description` so iOS users see the
    source figure (e.g. "CPI: 4.2% YoY").

    Calibration windows are bound to the 0–5 severity scale defined
    in `_classify_indicator_severity`. Bands (elev/high/severe/crit):

      Inflation
      * CPI YoY → (2, 3, 5, 8)
      * Core PCE YoY → (2, 3, 4.5, 6)
      * 5Y breakeven → (2, 2.5, 3.5, 5)
      Monetary
      * Fed Funds level → (2, 4, 5.5, 7)
      * Fed Funds 6-mo Δ (|pp|) → (0.5, 1, 2, 3)
      * 10Y level → (3, 4.5, 5.5, 7)
      * Real 10Y (DGS10 − CPI YoY) → (0, 1, 2.5, 4)
      Recession
      * Unemployment 6-mo Δ (pp) → (0.1, 0.3, 0.5, 0.7) — Sahm proxy
      * Initial claims (k) → (275, 325, 400, 500)
      * 10Y-2Y spread (reverse) → (1, 0.3, -0.3, -1)
      Credit
      * HY OAS → (3, 4, 6, 8)

    `trend` is 'stable' for every factor that reads only a LEVEL (2026-12-20): severity is
    not a direction, and a "Worsening" arrow on a curve that had steepened was false. Only a
    measured change (Fed Funds 6-mo Δ, unemployment 6-mo Δ) says worsening / improving.

    Each emitted factor carries `_risk_group` for β sensitivity lookup
    by `_compute_macro_threat`. Pydantic ignores the underscore field
    on serialize (extra="ignore" default), but `_strip_internal_fields`
    in the assembler still clears it defensively.
    """
    if not fred:
        return []
    by_id: Dict[str, Dict[str, Any]] = {row["series_id"]: row for row in fred}
    out: List[Dict[str, Any]] = []

    # ── CPI (CPIAUCSL) — headline inflation ─────────────────────────
    cpi = by_id.get("CPIAUCSL")
    cpi_yoy: Optional[float] = None
    if cpi and cpi.get("yoy_pct") is not None:
        cpi_yoy = float(cpi["yoy_pct"])
        sev, sev_int, impact = _classify_indicator_severity(
            cpi_yoy, (2.0, 3.0, 5.0, 8.0),
        )
        if sev_int >= 2:
            out.append({
                "category": "inflation",
                "title": "Headline CPI Above Target" if sev_int == 2 else "Elevated Inflation",
                "impact": round(impact, 2),
                "trend": "stable",
                "severity": sev,
                "description": (
                    f"CPI is +{cpi_yoy:.1f}% YoY (as of {cpi.get('as_of', 'recent')}) — "
                    f"{'pressure on margins and consumer spend.' if sev_int >= 3 else 'above the Fed 2% target.'}"
                ),
                "_risk_group": "inflation",
            })

    # ── Core PCE (PCEPILFE) — Fed's preferred gauge ─────────────────
    pce = by_id.get("PCEPILFE")
    if pce and pce.get("yoy_pct") is not None:
        pce_yoy = float(pce["yoy_pct"])
        sev, sev_int, impact = _classify_indicator_severity(
            pce_yoy, (2.0, 3.0, 4.5, 6.0),
        )
        if sev_int >= 2:
            out.append({
                "category": "inflation",
                "title": "Sticky Core Inflation",
                "impact": round(impact, 2),
                "trend": "stable",
                "severity": sev,
                "description": (
                    f"Core PCE is +{pce_yoy:.1f}% YoY (as of {pce.get('as_of', 'recent')}) — "
                    "the Fed's preferred inflation gauge."
                ),
                "_risk_group": "inflation",
            })

    # ── 5Y breakeven (T5YIE) — inflation expectations ───────────────
    bei = by_id.get("T5YIE")
    if bei and bei.get("latest") is not None:
        bei_val = float(bei["latest"])
        sev, sev_int, impact = _classify_indicator_severity(
            bei_val, (2.0, 2.5, 3.5, 5.0),
        )
        if sev_int >= 2:
            out.append({
                "category": "inflation",
                "title": (
                    "Unanchored Inflation Expectations" if sev_int >= 4
                    else "Inflation Expectations Above Target"
                ),
                "impact": round(impact, 2),
                "trend": "stable",
                "severity": sev,
                "description": (
                    f"5Y breakeven at {bei_val:.2f}% — markets pricing inflation "
                    "above the Fed's 2% target over the next half-decade."
                ),
                "_risk_group": "inflation_exp",
            })

    # ── Fed Funds level (FEDFUNDS) ──────────────────────────────────
    ff = by_id.get("FEDFUNDS")
    ff_level: Optional[float] = None
    if ff and ff.get("latest") is not None:
        ff_level = float(ff["latest"])
        sev, sev_int, impact = _classify_indicator_severity(
            ff_level, (2.0, 4.0, 5.5, 7.0),
        )
        if sev_int >= 2:
            out.append({
                "category": "interest_rates",
                "title": "Restrictive Policy Rate",
                "impact": round(impact, 2),
                "trend": "stable",
                "severity": sev,
                "description": (
                    f"Effective Fed Funds at {ff_level:.2f}% — capital-cost "
                    "headwind for rate-sensitive sectors."
                ),
                "_risk_group": "rates",
            })

    # ── Fed Funds 6-mo Δ (FEDFUNDS) — tightening pace ──────────────
    if ff and ff.get("change_6mo_pct") is not None:
        # 2 dp, as printed: the series has 2 dp, and subtraction noise sits on the bands.
        delta = round(float(ff["change_6mo_pct"]), 2)
        sev, sev_int, impact = _classify_indicator_severity(
            abs(delta), (0.5, 1.0, 2.0, 3.0),
        )
        sev, impact = _tailwind_severity(sev, sev_int, impact, delta < 0)
        if sev_int >= 2:
            out.append({
                "category": "interest_rates",
                "title": "Fed Funds Tightening" if delta > 0 else "Fed Funds Easing",
                "impact": round(impact, 2),
                "trend": "worsening" if delta > 0 else "improving",
                "severity": sev,
                "description": (
                    f"Fed Funds {'+' if delta >= 0 else ''}{delta:.2f}pp over the "
                    "last 6 months — policy-stance shift."
                ),
                "_risk_group": "rates",
            })

    # ── 10Y Treasury level (DGS10) ──────────────────────────────────
    tnx = by_id.get("DGS10")
    tnx_level: Optional[float] = None
    if tnx and tnx.get("latest") is not None:
        tnx_level = float(tnx["latest"])
        sev, sev_int, impact = _classify_indicator_severity(
            tnx_level, (3.0, 4.5, 5.5, 7.0),
        )
        if sev_int >= 2:
            out.append({
                "category": "interest_rates",
                "title": "Elevated Long-Term Rates",
                "impact": round(impact, 2),
                "trend": "stable",
                "severity": sev,
                "description": (
                    f"10Y Treasury at {tnx_level:.2f}% — discount-rate "
                    "pressure on equity multiples."
                ),
                "_risk_group": "rates",
            })

    # ── Real 10Y rate (derived: DGS10 − CPI YoY) ────────────────────
    # Bands tuned so mildly positive real rates (a feature of normal
    # late-cycle expansions, not a stress signal) sit in LOW. ≥1.5%
    # is "genuinely tight" — the typical 2023-2024 reading that
    # actually drove the duration drawdown.
    if tnx_level is not None and cpi_yoy is not None:
        real_rate = tnx_level - cpi_yoy
        sev, sev_int, impact = _classify_indicator_severity(
            real_rate, (1.5, 2.5, 3.5, 4.5),
        )
        if sev_int >= 2:
            out.append({
                "category": "interest_rates",
                "title": "High Real Rates",
                "impact": round(impact, 2),
                "trend": "stable",
                "severity": sev,
                "description": (
                    f"Real 10Y yield {real_rate:+.2f}% (10Y nominal − CPI YoY) — "
                    "monetary policy genuinely tight in real terms."
                ),
                "_risk_group": "real_rate",
            })

    # ── 10Y-2Y spread (T10Y2Y) — recession signal ──────────────────
    spread = by_id.get("T10Y2Y")
    if spread and spread.get("latest") is not None:
        s = float(spread["latest"])
        # Reverse: a *low* value trips severity (-1pp inversion = CRIT).
        sev, sev_int, impact = _classify_indicator_severity(
            s, (1.0, 0.3, -0.3, -1.0), reverse=True,
        )
        if sev_int >= 2:
            inverted = s < 0
            out.append({
                "category": "interest_rates",
                "title": (
                    "Inverted Yield Curve" if inverted
                    else "Flat Yield Curve" if s <= 0.3 else "Narrow Yield Spread"
                ),
                "impact": round(impact, 2),
                "trend": "stable",
                "severity": sev,
                "description": (
                    f"10Y-2Y spread at {s:+.2f}% — "
                    + (
                        "historically reliable recession signal." if inverted
                        else "a flat curve, a slowdown signal." if s <= 0.3
                        else "a narrow gap, a mild slowdown signal."
                    )
                ),
                "_risk_group": "yield_curve",
            })

    # ── Unemployment 6-mo Δ (UNRATE) — Sahm-rule proxy ─────────────
    unemp = by_id.get("UNRATE")
    if unemp and unemp.get("change_6mo_pct") is not None:
        # Rounded before it is graded: UNRATE has one decimal, so every move of 0.1 / 0.3 /
        # 0.5 / 0.7 sits exactly on a band and subtraction noise picked the side.
        unemp_delta = round(float(unemp["change_6mo_pct"]), 2)
        unemp_level = float(unemp.get("latest") or 0.0)
        if unemp_delta > 0:  # only emit on rising unemployment
            sev, sev_int, impact = _classify_indicator_severity(
                unemp_delta, (0.1, 0.3, 0.5, 0.7),
            )
            if sev_int >= 2:
                out.append({
                    "category": "recession",
                    "title": "Rising Unemployment (Sahm Watch)",
                    "impact": round(impact, 2),
                    "trend": "worsening",
                    "severity": sev,
                    "description": (
                        f"Unemployment at {unemp_level:.1f}%, +{unemp_delta:.2f}pp over 6 months — "
                        f"{'Sahm-rule recession trigger near.' if sev_int >= 3 else 'labor market softening.'}"
                    ),
                    "_risk_group": "unemployment",
                })

    # ── Initial claims (ICSA) — high-frequency labor signal ────────
    claims = by_id.get("ICSA")
    if claims and claims.get("latest") is not None:
        claims_level = float(claims["latest"])  # FRED reports raw, not in thousands
        claims_k = claims_level / 1000.0 if claims_level > 10_000 else claims_level
        sev, sev_int, impact = _classify_indicator_severity(
            claims_k, (275.0, 325.0, 400.0, 500.0),
        )
        if sev_int >= 2:
            out.append({
                "category": "recession",
                "title": "Elevated Jobless Claims",
                "impact": round(impact, 2),
                "trend": "stable",
                "severity": sev,
                "description": (
                    f"Initial claims at {claims_k:.0f}k — labor market stress "
                    "leading indicator."
                ),
                "_risk_group": "claims",
            })

    # ── HY credit spread (BAMLH0A0HYM2) — financial stress ─────────
    hy = by_id.get("BAMLH0A0HYM2")
    if hy and hy.get("latest") is not None:
        hy_level = float(hy["latest"])
        sev, sev_int, impact = _classify_indicator_severity(
            hy_level, (3.0, 4.0, 6.0, 8.0),
        )
        if sev_int >= 2:
            out.append({
                "category": "credit",
                "title": "Elevated Credit Spreads",
                "impact": round(impact, 2),
                "trend": "stable",
                "severity": sev,
                "description": (
                    f"ICE BofA HY OAS at {hy_level:.2f}% — credit markets "
                    "pricing default risk above benign-cycle norms."
                ),
                "_risk_group": "credit",
            })

    for f in out:
        f["_source"] = "deterministic"
    return out


def _merge_macro_risk_factors(
    deterministic: List[Dict[str, Any]],
    overlay: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Combine two risk-factor lists, dedupe by category (deterministic wins on
    overlap so a sourced "Oil Price Pressure" isn't replaced by a vaguer overlay
    entry), then surface the MOST SEVERE first and cap at 6 (iOS shows up to 6).

    Severity-ranking the cap (rather than insertion order) ensures a
    high-severity factor from the second list isn't
    squeezed out of the 6 cards by a stack of lower-severity deterministic ones.
    Python's sort is stable, so within one severity tier deterministic factors
    still precede overlay ones.
    """
    out: List[Dict[str, Any]] = list(deterministic)
    seen_categories = {f.get("category") for f in deterministic}
    for f in overlay or []:
        if not isinstance(f, dict):
            continue
        cat = f.get("category")
        if cat in seen_categories:
            continue
        out.append(f)
        seen_categories.add(cat)
    # A tailwind comes after the risks of its own tier, so it never leads the headline.
    out.sort(
        key=lambda rf: (
            _SEVERITY_INT.get((rf.get("severity") or "low").lower(), 1),
            not _is_macro_tailwind(rf),
        ),
        reverse=True,
    )
    return out[:6]


_VALID_GUIDANCE_STATUSES = ("raised", "maintained", "lowered")
_VALID_GUIDANCE_SPEAKERS = ("CFO", "CEO", "IR")
#: The stance when nothing could have measured it — no earnings-call transcript was
#: available (the "Earnings Call Transcripts" package is not on the Order Form, so
#: `get_earning_call_transcript` returns "" before any HTTP call), or Stage A never
#: answered. Distinct from "maintained", which is a READ of a transcript that did not
#: move guidance. Wire: still a string (iOS decodes `management_guidance` as a
#: required String); the new iOS build hides the badge on it, older builds keep
#: reading it through their `.maintained` fallback exactly as they did before.
GUIDANCE_UNKNOWN = "unknown"


def _overlay_ai_guidance(
    revenue_forecast: Dict[str, Any], ai_rf: Optional[Dict[str, Any]],
    *, transcript_available: bool = True,
) -> None:
    """Mutate `revenue_forecast` in place with the AI-extracted guidance fields.

    Anti-fabrication rules (mirror the TAM overlay design):
      0. No transcript → GUIDANCE_UNKNOWN and no attribution, whatever the AI
         said. Stage A's rule "maintained otherwise (including when the
         transcript wasn't supplied)" made every report carry a confident
         "MAINTAINED" badge once transcripts left the licence (TestFlight
         2026-09-16, research_reports E1) — a constant, not a measurement.
      1. With a transcript, "maintained" is accepted only when the AI SAID it
         (a read that did not move guidance); a missing block, a missing key
         or an unrecognised value is GUIDANCE_UNKNOWN. We only escalate to
         "raised"/"lowered" when AI provided BOTH that status AND a non-empty
         source quote.
      2. `guidance_quote` is required for non-default status. Without
         it, the entire attribution payload is rejected — speaker /
         period drop to null and status falls back to "maintained".
      3. Quote is truncated at 280 chars (transcript sentences can
         get long; iOS bubble caps at this width).
      4. `guidance_speaker` is normalized to one of the iOS-supported
         labels ("CFO" / "CEO" / "IR"). Anything else → null.
      5. `guidance_period` is taken at face value (any short string)
         and capped at 30 chars.
    """
    if not transcript_available:
        revenue_forecast["management_guidance"] = GUIDANCE_UNKNOWN
        revenue_forecast["guidance_quote"] = None
        revenue_forecast["guidance_speaker"] = None
        revenue_forecast["guidance_period"] = None
        return

    raw_status = ai_rf.get("management_guidance") if isinstance(ai_rf, dict) else None
    status = raw_status.lower().strip() if isinstance(raw_status, str) else ""
    if status not in _VALID_GUIDANCE_STATUSES:
        # A transcript existed but Stage A gave no block, no status, or garbage —
        # nothing READ it. "maintained" is the AI's answer, never ours. (Review
        # finding, 2026-09-19: the old `return` here kept whatever the caller had
        # seeded, and the call site had coerced a missing block to `{}`, so a Stage
        # A that skipped the key shipped a MAINTAINED badge.)
        revenue_forecast["management_guidance"] = GUIDANCE_UNKNOWN
        revenue_forecast["guidance_quote"] = None
        revenue_forecast["guidance_speaker"] = None
        revenue_forecast["guidance_period"] = None
        return

    raw_quote = ai_rf.get("guidance_quote")
    quote: Optional[str] = None
    if isinstance(raw_quote, str):
        cleaned = raw_quote.strip()
        if cleaned and cleaned.lower() not in ("null", "none", "n/a"):
            quote = cleaned[:280]

    # Anti-fabrication: a non-default status without a quote is a hallucination.
    if status in ("raised", "lowered") and not quote:
        status = "maintained"
        quote = None

    speaker_raw = ai_rf.get("guidance_speaker")
    speaker: Optional[str] = None
    if isinstance(speaker_raw, str):
        s = speaker_raw.strip().upper()
        if s in _VALID_GUIDANCE_SPEAKERS:
            speaker = s

    period_raw = ai_rf.get("guidance_period")
    period: Optional[str] = None
    if isinstance(period_raw, str):
        p = period_raw.strip()
        if p and p.lower() not in ("null", "none", "n/a"):
            period = p[:30]

    # Speaker / period only meaningful when we actually have a quote.
    if quote is None:
        speaker = None
        period = None

    revenue_forecast["management_guidance"] = status
    revenue_forecast["guidance_quote"] = quote
    revenue_forecast["guidance_speaker"] = speaker
    revenue_forecast["guidance_period"] = period


def _classify_concentration(
    top1_share_pct: float, top2_share_pct: float, hhi: float,
) -> str:
    """Map concentration shares to the iOS enum value.

    Callers pass REVENUE shares of LISTED companies (owner decision 2026-10-22,
    "Revenue-share HHI" — the dossier's universe constituents, or the in-hand
    peer set). Market-cap shares let one richly valued listing decide the label
    (SpaceX was 54% of US-listed A&D cap). The label still tops out at
    "oligopoly": the denominator holds only US-listed companies (no Airbus, no
    private firms) and revenue is company-wide, not segment-level, so
    "monopoly"/"duopoly" — market-SHARE structures — are never inferred. Keep the
    thresholds equal to `industry_dossier_service.classify_concentration`.
    """
    if top1_share_pct > 50.0 or top2_share_pct > 70.0 or hhi >= 1500.0:
        return "oligopoly"
    return "fragmented"


def _classify_lifecycle(
    cagr_5yr: Optional[float], num_constituents: Optional[int] = None,
) -> str:
    """Map an industry / sector CAGR to the iOS lifecycle enum — from the growth rate ALONE
    (owner decision 2026-10-09): > 15% → `secular_growth`, <= -1% → `declining`, otherwise
    `mature`; CAGR None / non-finite → `mature` (no growth signal to differentiate).

    The ±1%/yr dead band (owner decision 2026-10-22, "±1%/yr dead band"): a nominal rate
    within 1%/yr of zero is flat, not a decline. A&D's -0.16%/yr (2017 Economic Census →
    2024 AIES, a 7-year change of -1.1%) used to read "declining" and cost every A&D ticker
    two points on the moat Network Effects lifecycle input. Callers pass the stored 1-dp
    value, so -1.0 itself is declining (|-1.0| is not < 1).

    `num_constituents` is accepted and IGNORED. "Fewer than 5 public players = emerging"
    measured FMP's coverage (and the US-only universe, or a ticker's peer list), not the
    industry's maturity: the cleaned roster would have labelled ~10 more industries
    "emerging" and lifted their moat Network Effects score with no change in growth.
    """
    if cagr_5yr is None or not math.isfinite(cagr_5yr):
        return "mature"
    if cagr_5yr > 15.0:
        return "secular_growth"
    if cagr_5yr <= -1.0:
        return "declining"
    return "mature"


def _build_market_dynamics(
    profile: Dict[str, Any],
    peer_profiles: Optional[List[Dict[str, Any]]] = None,
    peer_ratios: Optional[Dict[str, Dict[str, Any]]] = None,
    focal_ratios_ttm: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Real `MarketDynamicsResponse` payload before the industry overlay.

    Concentration comes from the in-hand peer set's REVENUE shares
    (`_aggregates_from_peers`) when it can be measured, else the sentinel
    "unknown" (`_default_market_dynamics`). `_apply_tam_source` then overlays the
    industry dossier — its measured concentration, TAM, growth window and
    lifecycle — or an earnings-call TAM quote.

    The old priority 1, a cached sector-wide `SectorAggregates` row, is gone
    (2026-10-22): its writer has no caller, and a revived batch would have put a
    SECTOR CAGR ahead of the industry figure on an industry card.

    Lifecycle (Swift `LifecyclePhase`) starts "mature": the peer set carries no
    growth rate; the dossier's CAGR decides it (±1%/yr dead band).
    """
    now_year = datetime.now(timezone.utc).year
    industry = profile.get("industry") or "Unknown"

    peer_agg = _aggregates_from_peers(profile, peer_profiles or [], peer_ratios, focal_ratios_ttm)
    if peer_agg is not None:
        concentration = _classify_concentration(
            peer_agg["top1_share_pct"],
            peer_agg["top2_share_pct"],
            peer_agg["hhi"],
        )
        return {
            "industry": industry,
            "concentration": concentration,
            "cagr_5yr": None,
            "current_tam": 0.0,
            "future_tam": 0.0,
            "current_year": str(now_year),
            "future_year": str(now_year + 5),
            "lifecycle_phase": _classify_lifecycle(None),
            "tam_source_quote": None,
            "tam_source_label": None,
            "source_grain": None,
            "tam_scope": None,
            "concentration_basis": peer_agg["basis"],
        }

    # Honest empty state
    return _default_market_dynamics(profile)


# ── Absolute (sector-relative) competitive scoring ─────────────────
#
# Replaces the min-max peer-set scaling for competitor moat scores.
# Each peer is scored against ITS OWN sector's medians, so a "9" means
# "top decile vs sector" for any peer in any sector, comparable across
# reports. A "5" means "at sector median". Old min-max scaling would
# always force one peer to 10 and another to 0 regardless of absolute
# strength, which the user (correctly) flagged as unreal.

# Sector benchmark keys to fetch + their unit convention.
# `is_fraction` = True means the median is stored as 0–1 (e.g. 0.22 for 22%
# margin); peer values are passed in as percent (22.0), so the median
# must be multiplied by 100 before comparison. `False` means the median
# is already a percent (e.g. revenue_yoy stored as 10.0 for 10%).
_COMPETITOR_BENCHMARK_METRICS: Dict[str, Dict[str, Any]] = {
    "operating_margin": {"is_fraction": True},
    "roe":              {"is_fraction": True},
    "revenue_yoy":      {"is_fraction": False},
}

# Absolute-threshold fallback bands used when sector_benchmarks has no
# row for this peer's sector. Each tuple is (peer_pct_value, score).
# Linear interpolation between adjacent bands; clamp at endpoints.
# Same band shapes for op_margin / roe (mature-profitability scale)
# and growth (mid-cap growth scale).
_PROFITABILITY_BANDS: List[Tuple[float, float]] = [
    (0.0,  0.0), (10.0, 3.0), (20.0, 5.0), (30.0, 7.0), (40.0, 9.0), (50.0, 10.0),
]
_ROE_BANDS: List[Tuple[float, float]] = [
    (0.0,  0.0), (8.0,  3.0), (15.0, 5.0), (25.0, 7.0), (35.0, 9.0), (50.0, 10.0),
]
_GROWTH_BANDS: List[Tuple[float, float]] = [
    (0.0,  0.0), (5.0,  3.0), (10.0, 5.0), (20.0, 7.0), (30.0, 9.0), (50.0, 10.0),
]
_FALLBACK_BANDS: Dict[str, List[Tuple[float, float]]] = {
    "operating_margin": _PROFITABILITY_BANDS,
    "roe":              _ROE_BANDS,
    "revenue_yoy":      _GROWTH_BANDS,
}


def _interpolate_bands(
    bands: List[Tuple[float, float]], value: float,
) -> float:
    """Linear interpolation between (x, y) pairs; clamp outside the range."""
    if value <= bands[0][0]:
        return bands[0][1]
    if value >= bands[-1][0]:
        return bands[-1][1]
    for (x0, y0), (x1, y1) in zip(bands, bands[1:]):
        if x0 <= value <= x1:
            if x1 - x0 < 1e-9:
                return y0
            return y0 + (y1 - y0) * (value - x0) / (x1 - x0)
    return bands[-1][1]


def _absolute_threshold_fallback(
    metric_key: str, peer_value_pct: float,
) -> float:
    """Map a peer's percentage value onto a 0-10 score via fixed bands.

    Used only when the peer's sector has no current mature median (no sector TTM
    and no complete annual year with enough companies, or a failed read — which
    `assemble_report` records as degraded).
    """
    bands = _FALLBACK_BANDS.get(metric_key, _PROFITABILITY_BANDS)
    return _interpolate_bands(bands, peer_value_pct)


def _absolute_component_score(
    peer_value_pct: float,
    sector_median_raw: Optional[float],
    metric_key: str,
) -> float:
    """Score one component on 0-10, anchored at sector median = 5.

    Formula: 5 + (peer - median) / |median| × 5, clamped to [0, 10].
    - peer == median           → 5
    - peer == 2 × median       → 10
    - peer == 0 (median > 0)   → 0
    - peer < 0 (median > 0)    → 0 (clamped)

    If `sector_median_raw` is None or near-zero, fall back to the
    absolute-threshold bands so the component still has a number.
    """
    if sector_median_raw is None:
        return _absolute_threshold_fallback(metric_key, peer_value_pct)

    meta = _COMPETITOR_BENCHMARK_METRICS.get(metric_key, {})
    # Convert sector median to percent if stored as fraction (op_margin,
    # roe). Growth metrics like revenue_yoy are already in percent.
    median_pct = (
        sector_median_raw * 100.0 if meta.get("is_fraction") else sector_median_raw
    )
    if abs(median_pct) < 1e-3:
        # Sector median is ~0 — can't divide by it; fall back to bands.
        return _absolute_threshold_fallback(metric_key, peer_value_pct)

    raw = 5.0 + ((peer_value_pct - median_pct) / abs(median_pct)) * 5.0
    return max(0.0, min(10.0, raw))


# ── ROIC-relative peer scoring with moat-as-durability multiplier ────
#
# Replaces the older absolute sector-relative composite for peers that
# report ROIC. Anchors at "equal to focal" = 5.0, ±10pp ROIC swing maps
# to the score endpoints, and each peer's aggregate moat (mean of its
# 5 cached pillar scores) scales the result by 0.7–1.3× to reward
# durability. Falls back to `_absolute_peer_score` for ROIC-gap peers.
#
# `_RELATIVE_ROIC_SCALE_PP` controls how much the peer must beat the
# focal by (in percentage points of ROIC) to hit a 10.0 financial
# score. 15pp keeps the scale aligned with real cross-sector ROIC
# spreads — top-tier S&P names cluster around 25-30% ROIC while
# mature large-caps sit in the 10-20% band. A 15pp delta means the
# peer's ROIC is roughly double the focal's — a top-decile competitive
# advantage, not a routine single-digit-pp gap.
_RELATIVE_ROIC_SCALE_PP = 15.0

# Threshold bands for the threat-level label, applied to the final
# multiplier-adjusted score. Symmetric in semantic weight around the
# 5.0 "equal threat" anchor: ≥7 means "peer is clearly ahead of focal
# on competitiveness × durability," ≤3 means clearly behind.
_THREAT_HIGH_THRESHOLD = 7.0
_THREAT_LOW_THRESHOLD = 3.0

# Blend weight for Gemini's grounded-research directness rank vs. the
# ROIC-derived financial score. 60% directness reflects that "who the
# peer competes with directly" is a stronger signal than "who has the
# highest absolute ROIC" — but ROIC firepower still moves the needle
# because dominant-capital peers genuinely threaten more.
_DIRECTNESS_BLEND_WEIGHT = 0.6


def _moat_multiplier(peer_moat_avg: Optional[float]) -> float:
    """Map aggregate moat (0–10) to a durability multiplier (0.7–1.3).

    Neutral (5.0 moat) → 1.0×. Returns 1.0 when moat is unknown so
    cache misses neither penalize nor boost the threat score.
    """
    if peer_moat_avg is None:
        return 1.0
    clamped = max(0.0, min(10.0, float(peer_moat_avg)))
    return 0.7 + (clamped / 10.0) * 0.6


def _directness_from_rank(
    gemini_rank: Optional[int], n_peers: int,
) -> float:
    """Convert a peer's rank in its source list to a 0-10 directness score. Since 2026-12-21
    the list is usually the checked competitor map, most direct first (a real directness
    rank); the history below is the retired grounded list and the industry-peer fallback.

    Rank 1 (the most central revenue-mix competitor per Gemini's
    grounded research) → 10.0. Rank n → 10/n. The denominator stays at
    the ORIGINAL peer count so scores are stable when peers get dropped
    downstream (mkt-cap floor, ratios gap, etc.); ranks are absolute,
    not relative to the surviving set.

    Returns the neutral 5.0 anchor when rank or n_peers is missing (a
    peer we couldn't position in the source list) rather than silently
    penalizing. NOTE: Phase-1 (heuristic) peers DO carry ranks — FMP's
    `/stock-peers` list order + industry-universe augments — which is a
    list order, not a directness judgement; whether they should get the
    neutral anchor instead is an open owner decision (it changes scores).
    """
    if gemini_rank is None or n_peers <= 0:
        return 5.0
    rank = max(1, min(n_peers, int(gemini_rank)))
    return 10.0 * (n_peers - rank + 1) / n_peers


def _relative_peer_score(
    peer_roic: Optional[float],
    focal_roic: Optional[float],
    peer_moat_avg: Optional[float],
    gemini_rank: Optional[int] = None,
    n_peers: int = 0,
) -> Optional[float]:
    """Blended directness + ROIC score with moat-as-durability multiplier.

    Inputs are ROIC as fractions (0.15 for 15%) — same shape FMP emits.
    `gemini_rank` is 1-indexed (1 = first in the source list: the most
    direct competitor on the grounded-research path, FMP list order on
    the Phase-1 path); when None, directness defaults to the neutral 5.0
    anchor so a peer missing from the list isn't silently penalized.

    Returns None when either ROIC is missing so the caller can fall
    back to the absolute path — a peer with no ROIC signal shouldn't
    get a 5.0 anchor by default.
    """
    if peer_roic is None or focal_roic is None:
        return None
    delta_pp = (float(peer_roic) - float(focal_roic)) * 100.0
    financial = 5.0 + (delta_pp / _RELATIVE_ROIC_SCALE_PP) * 5.0
    financial = max(0.0, min(10.0, financial))
    directness = _directness_from_rank(gemini_rank, n_peers)
    # 60% directness, 40% financial — the blend means a peer Gemini
    # ranks as most central gets a strong head start, with ROIC
    # firepower as a secondary modifier. Moat multiplier then scales
    # the blended result by durability (0.7–1.3×).
    blended = (
        _DIRECTNESS_BLEND_WEIGHT * directness
        + (1.0 - _DIRECTNESS_BLEND_WEIGHT) * financial
    )
    score = blended * _moat_multiplier(peer_moat_avg)
    return max(0.0, min(10.0, score))


def _absolute_peer_score(
    op_margin_pct: Optional[float],
    roe_pct: Optional[float],
    growth_pct: Optional[float],
    sector_medians: Dict[str, Optional[float]],
) -> Optional[float]:
    """Composite 0-10 competitive score, sector-relative.

    `sector_medians` is keyed by `_COMPETITOR_BENCHMARK_METRICS` keys
    ("operating_margin", "roe", "revenue_yoy"); values may be None if
    a particular metric isn't covered for this sector. Each component
    falls through to absolute-threshold bands when its median is None.

    Returns None when ALL three peer inputs are missing — the peer
    can't be ranked and is dropped downstream.
    """
    components: List[float] = []
    if op_margin_pct is not None:
        components.append(_absolute_component_score(
            op_margin_pct, sector_medians.get("operating_margin"),
            "operating_margin",
        ))
    if roe_pct is not None:
        components.append(_absolute_component_score(
            roe_pct, sector_medians.get("roe"), "roe",
        ))
    if growth_pct is not None:
        components.append(_absolute_component_score(
            growth_pct, sector_medians.get("revenue_yoy"), "revenue_yoy",
        ))
    if not components:
        return None
    return round(sum(components) / len(components), 1)


def _current_sector_medians(
    cells: Any,
) -> Dict[str, Optional[float]]:
    """``{metric: median or None}`` for the competitor-scoring metrics, from
    `SectorBenchmarkLookup.get_current_benchmarks(industry="", sector, ...)` —
    ``{metric: cell | None}``, where a cell is already the CURRENT mature median (sector
    TTM, else the newest complete annual year with at least MATURE_SAMPLE_FLOOR
    companies). A missing, malformed or non-finite cell is None, so that component falls
    to the fixed bands instead of being anchored on a wrong number.

    Replaces `_latest_sector_medians`, which took ``max(period_label)`` of the raw annual
    map with no sample floor: the partial current year, from its early filers only.
    """
    cells = cells if isinstance(cells, dict) else {}
    out: Dict[str, Optional[float]] = {}
    for key in _COMPETITOR_BENCHMARK_METRICS:
        cell = cells.get(key)
        out[key] = _finite_or_none(cell.get("value")) if isinstance(cell, dict) else None
    return out


# FMP `/stock-peers` + industry-universe lists carry micro-cap misclassifications,
# so a size floor guards them.
_COMPETITOR_MKT_CAP_FLOOR_RATIO = 0.05    # 5% of focal mkt cap
_COMPETITOR_MKT_CAP_FLOOR_ABS = 5_000_000_000.0   # $5B hard floor
# Variable count, at most this many rows: the top N by mkt cap that survive the
# floor (WDAY-style edge-of-floor peers drop at the cap).
_COMPETITOR_MAX_N = 5


# ── Industry-universe peer fallback ────────────────────────────────────
#
# FMP's `/stock-peers` endpoint is unreliable for mega-caps — it can
# return micro-cap misclassifications (e.g. "Helport AI" for ORCL) or
# nothing at all. When the FMP-supplied peer list is sparse, augment
# with same-FMP-industry constituents from
# `backend/data/industry_universe.json` (the file already maintained by
# `scripts/discover_industries.py` and consumed by
# `industry_dossier_service`). Augmented peers still flow through the
# existing `_build_competitors()` floor + scoring, so the "don't
# fabricate" guarantee is preserved.

# Single resolver — see `app/services/universe_data.py`. There were FOUR different
# path idioms for this one directory, and the file is FMP-derived so it has to be
# able to move out of the repo (ToS §2.6.1) without a hunt.
from app.services.universe_data import INDUSTRY_UNIVERSE, is_unavailable, load_universe, universe_path
_INDUSTRY_PEERS_CACHE: Dict[str, List[str]] = {}

# Recorded on `out.degraded_sections` when the industry universe could not be read (a
# Storage blip — `universe_data` retries after 300 s): the report is still delivered, with
# only FMP's peers, but the collection and report stay out of the shared caches so the next
# request re-collects instead of serving a short competitor list until the close
# (2026-10-23: one boot-time Storage timeout did exactly that).
_INDUSTRY_UNIVERSE_DEGRADED = "industry_universe:transient"


def _note_universe_hole(out: Any, ticker: str, industry: str) -> None:
    """Record `_INDUSTRY_UNIVERSE_DEGRADED` when the universe read just failed (it is
    unavailable right now). An industry the universe simply does not hold is a real answer,
    not a hole. Never raises."""
    if not is_unavailable(INDUSTRY_UNIVERSE):
        return
    logger.warning(
        "[report-peers] ticker=%s industry=%r step=industry_universe: the industry universe "
        "is unavailable — competitors from FMP's peers only; the collection and report will "
        "not be shared-cached", ticker, industry,
    )
    out.degraded_sections.append(_INDUSTRY_UNIVERSE_DEGRADED)


def _load_industry_peers_from_universe(industry: str) -> List[str]:
    """One-off file read + market-cap sort. Returns every ticker in
    `industry` sorted by market cap descending. Called once per
    industry per process (cached by `_industry_universe_peers`).
    """
    industries = load_universe(INDUSTRY_UNIVERSE)
    if not industries:
        return []          # already logged at ERROR by `load_universe`
    for entry in industries:
        if entry.get("industry") == industry:
            mcaps = entry.get("market_caps") or {}
            return [
                t for t, _ in sorted(
                    mcaps.items(),
                    key=lambda x: x[1] or 0,
                    reverse=True,
                )
            ]
    return []


def _industry_universe_peers(industry: str, exclude: Set[str]) -> List[str]:
    """Tickers in `industry` sorted by market cap desc, excluding any
    in `exclude`. Returns up to 20 candidates; caller trims further.
    Cached in-process — universe file is static between deploys.
    """
    if not industry:
        return []
    sorted_tickers = _INDUSTRY_PEERS_CACHE.get(industry)
    if sorted_tickers is None:
        sorted_tickers = _load_industry_peers_from_universe(industry)
        # Memoise only a NON-EMPTY answer. `load_universe` returns `[]` while Storage is
        # down (and retries after its own failure window), but this memo has no TTL —
        # so an industry first asked for during a boot-time blip stayed peerless for the
        # life of the process even after the universe recovered. An empty answer is a
        # cheap in-memory filter to recompute; a wrong one is permanent.
        if sorted_tickers:
            _INDUSTRY_PEERS_CACHE[industry] = sorted_tickers
    return [t for t in sorted_tickers if t not in exclude][:20]


def _first_dict_row(rows: Any) -> Dict[str, Any]:
    """The first row of an FMP list answer (or a bare dict answer); {} otherwise."""
    if isinstance(rows, dict):
        return rows
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        return rows[0]
    return {}


def _resolve_focal_roic_ttm(km_ttm: Any, ratios_ttm: Any) -> Optional[float]:
    """The focal company's TTM ROIC (fraction), the same period the peers' ROIC
    comes from (`_fetch_peer_ratios`): /key-metrics-ttm ROIC → its ROCE →
    /ratios-ttm ROCE. None when none resolves to a finite number — the scorer then
    falls back to the ANNUAL focal ROIC and warns about the mixed periods."""
    km0 = _first_dict_row(km_ttm)
    for key in ("returnOnInvestedCapitalTTM", "returnOnCapitalEmployedTTM"):
        val = _finite_or_none(km0.get(key))
        if val is not None:
            return val
    r0 = _first_dict_row(ratios_ttm)
    for key in ("returnOnCapitalEmployedTTM", "returnOnCapitalEmployed"):
        val = _finite_or_none(r0.get(key))
        if val is not None:
            return val
    return None


def _cap_usd(profile: Any, *, ticker: str = "") -> Optional[float]:
    """The profile's market cap in US DOLLARS, for the competitor floor and size sort only
    (2026-12-20). FMP gives a foreign listing's cap in its own currency: NAVER's 33 trillion
    won outranked Microsoft on the GOOGL report and pushed Meta off the list.

    No currency or USD → as sent. A non-positive / non-finite cap → 0.0 (below every floor).
    A currency that is present but has no rate → None and a warning: the size is unknown, so
    the peer cannot be ranked. The rates are rounded (`_FLOOR_UNITS_PER_USD`); never show
    this figure."""
    row = profile if isinstance(profile, dict) else {}
    cap = _finite_or_none(least_cap(row))
    if cap is None or cap <= 0:
        return 0.0
    raw_currency = row.get("currency")
    if raw_currency is None or not str(raw_currency).strip():
        return cap
    from app.services.moat_scoring_service import _FLOOR_UNITS_PER_USD

    rate = _FLOOR_UNITS_PER_USD.get(currency_code(raw_currency) or "")
    if not rate:
        logger.warning(
            "[report-competitors] ticker=%s: %s trades in %r, which has no US-dollar rate — "
            "its market cap cannot be ranked", ticker, row.get("symbol"), raw_currency,
        )
        return None
    return cap / rate


def _same_issuer(a: Any, b: Any) -> bool:
    """Two profiles of ONE company (GOOG / GOOGL, an ADR and its home listing). The SEC's CIK
    decides when both carry one; only when either lacks it do the normalized names decide.
    Two different CIKs are two companies whatever their names; nothing matches on two blanks."""
    from app.services.stock_search_service import _normalize_company_name

    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    cik_a, cik_b = _normalize_cik(a.get("cik")), _normalize_cik(b.get("cik"))
    if cik_a and cik_b:
        return cik_a == cik_b
    names = [
        _normalize_company_name(p.get("companyName"))
        if isinstance(p.get("companyName"), str) else ""
        for p in (a, b)
    ]
    return bool(names[0]) and names[0] == names[1]


def _build_competitors(
    my_ticker: str,
    my_profile: Dict[str, Any],
    my_ratios: List[Dict[str, Any]],
    my_revenue_growth: Optional[float],
    peer_profiles: List[Dict[str, Any]],
    peer_ratios: Optional[Dict[str, Dict[str, Any]]] = None,
    my_key_metrics: Optional[List[Dict[str, Any]]] = None,
    sector_medians_by_sector: Optional[
        Dict[str, Dict[str, Optional[float]]]
    ] = None,
    peer_moats: Optional[Dict[str, float]] = None,
    peer_ranks: Optional[Dict[str, int]] = None,
    n_total_peers: int = 0,
    focal_roic_ttm: Optional[float] = None,
    *,
    roic_comparable: bool = True,
    direct_rows: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Real competitor list from FMP peer profiles, each row scored by a
    blended directness × financial × moat threat score.

    DIRECT mode (`direct_rows`, the checked competitor map, most direct first; 2026-12-21):
    the rows keep THAT order, are never re-selected by market cap (Intel's AMD was sixth by
    size and cut) and carry the map's `segment` and `basis`; a rival is skipped when it has no
    profile today, stopped trading, reports no market cap at all, is now another company
    behind its ticker, or is the focal's own listing or a second listing of a kept rival
    (`_select_direct_survivors`). Every remaining rival is scored, and the first
    `_COMPETITOR_MAX_N` that could be keep the map's order. `peer_ranks` is then the map
    position, so the directness half of the score is a real rank. The caller marks the list
    "direct".
    Without `direct_rows`, the industry-peer fallback below.

    Scoring is a two-path hybrid:
      * Preferred — `_relative_peer_score`: blends the peer's rank in the
        source list as directness (60%) with ROIC delta vs focal (40%),
        then scales by the peer's aggregate moat (mean of 5 cached
        pillar scores) as a durability multiplier (0.7–1.3×). Row gets
        `score_basis = "relative"`.
      * Fallback — `_absolute_peer_score`: sector-relative composite of op
        margin, ROE, and revenue growth vs the PEER's own sector median.
        Used when the peer (or focal) lacks ROIC. `score_basis = "absolute"`.

    Selection (FMP `/stock-peers` + industry universe, whose ranks are list
    order, not directness): drop the focal's other share classes and listings
    (`_same_issuer`) and peers below max(focal × 5%, $5B), keep the top
    `_COMPETITOR_MAX_N` by market cap in US dollars (`_cap_usd`), one listing per
    company, score, drop the unscorable, return highest score first. The caller marks the report
    `competitor_order = "threat"`.

    Threat buckets read off the final score (≥7.0 high, ≤3.0 low, else
    moderate) on both scoring paths.

    The focal ROIC is `focal_roic_ttm` (the same TTM period as the peers')
    when given; otherwise the annual /ratios → /key-metrics chain, with a
    warning that the periods are mixed.

    `peer_moats` is `{ticker: aggregate_moat (0-10)}` (the report passes {} since the
    grounded `moat_intel_cache` source was retired). Missing tickers default to a
    neutral 5.0 → multiplier 1.0 (no boost or penalty), keeping cache
    misses honest.

    `peer_ranks` is `{ticker: 1-based-rank}` from the upstream peer list.
    `n_total_peers` is the directness denominator — kept at the original
    peer count so scores stay stable when peers are dropped downstream.
    Both default to None/0 → directness defaults to the neutral 5.0 anchor.

    `market_share_percent` is emitted as 0.0 for every peer for
    backwards compatibility with the iOS DTO; iOS no longer renders
    that field.

    `sector_medians_by_sector` is keyed by NORMALIZED sector name
    (e.g., "Technology"); each value is the output of
    `_current_sector_medians(...)`. Used only on the absolute-path
    fallback.

    Returns [] when no peer survives selection or the rankable-data drop.
    """
    if not peer_profiles:
        return []
    peer_ratios = peer_ratios or {}
    peer_moats = peer_moats or {}
    peer_ranks = peer_ranks or {}
    focal_sym = (my_ticker or "").upper()

    focal_mkt_cap = _cap_usd(my_profile, ticker=my_ticker) or 0.0
    floor = max(
        focal_mkt_cap * _COMPETITOR_MKT_CAP_FLOOR_RATIO,
        _COMPETITOR_MKT_CAP_FLOOR_ABS,
    )

    direct = _direct_index(direct_rows)

    # ── 1. Candidates ─────────────────────────────────────────────────
    # Direct mode: the map's order, see `_select_direct_survivors`. Fallback: floor + top N
    # by market cap.
    survivors: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for p in ([] if direct else peer_profiles):
        if not isinstance(p, dict):
            continue
        raw_sym = p.get("symbol")
        sym = raw_sym.strip().upper() if isinstance(raw_sym, str) else ""
        if not sym or sym == focal_sym or sym in seen:
            continue
        if _same_issuer(p, my_profile):
            logger.info(
                "[report-competitors] ticker=%s: %s is the same company — not a competitor",
                my_ticker, sym,
            )
            continue
        mkt_cap = _cap_usd(p, ticker=my_ticker)
        if mkt_cap is None or mkt_cap < floor:
            continue
        seen.add(sym)
        survivors.append({"profile": p, "symbol": sym, "mkt_cap": mkt_cap})

    if direct:
        survivors = _select_direct_survivors(my_ticker, my_profile, peer_profiles, direct)
        if not survivors:
            logger.warning(
                "[report-competitors] ticker=%s: none of the %d mapped competitors had a usable "
                "profile today (%d profiles loaded) — no competitor rows",
                my_ticker, len(direct), len(peer_profiles),
            )
            return []
    elif not survivors:
        logger.info(
            f"_build_competitors({my_ticker}): no peers passed mkt-cap "
            f"floor ${floor / 1e9:.1f}B (had {len(peer_profiles)} candidates)"
        )
        return []

    if not direct:
        survivors.sort(key=lambda s: s["mkt_cap"], reverse=True)
        # One row per company: the larger listing of a dual-class or ADR pair (2026-12-20).
        # `n_total_peers` and the ranks stay the original peer list's.
        unique: List[Dict[str, Any]] = []
        for s in survivors:
            if not any(_same_issuer(s["profile"], kept["profile"]) for kept in unique):
                unique.append(s)
        survivors = unique[:_COMPETITOR_MAX_N]

    total_peer_cap = sum(s["mkt_cap"] or 0.0 for s in survivors)
    if total_peer_cap <= 0 and not direct:
        # Defensive: should never hit because every survivor has mkt_cap > 0,
        # but logs surface a field-name regression in FMP profile responses.
        logger.warning(
            f"_build_competitors({my_ticker}): total_peer_cap is 0 after "
            f"filtering — peer profiles may be missing mktCap field"
        )
        return []

    sector_medians_by_sector = sector_medians_by_sector or {}

    # Local import to avoid pulling sector_benchmark_service into test
    # paths that don't exercise competitor scoring.
    from app.services.sector_benchmark_service import _normalize_sector

    def _sector_medians_for(profile: Dict[str, Any]) -> Dict[str, Optional[float]]:
        """Resolve the sector_medians dict for a given profile. Returns
        an empty dict when sector is unknown or has no benchmark row —
        `_absolute_peer_score` falls back to absolute-threshold bands."""
        raw_sector = (profile or {}).get("sector") or ""
        sector = _normalize_sector(raw_sector) if raw_sector else ""
        return sector_medians_by_sector.get(sector, {})

    def _pct(v: Any) -> Optional[float]:
        """A 0-1 fraction as percent; None for missing / non-finite / bool."""
        f = _finite_or_none(v)
        return None if f is None else f * 100

    # ── 2a. Focal absolute components (for the absolute-path fallback) ─
    my_op_margin: Optional[float] = None
    my_roe: Optional[float] = None
    my_roic_frac: Optional[float] = None
    r0 = my_ratios[0] if my_ratios and isinstance(my_ratios[0], dict) else None
    if r0 is not None:
        my_op_margin = _pct(r0.get("operatingProfitMargin"))  # ratios use 0-1
        my_roe = _pct(r0.get("returnOnEquity"))
        # ROIC stays as a fraction for `_relative_peer_score`; the helper
        # converts to percentage points internally. Try annual /ratios
        # first as a fallback, but FMP's /ratios endpoint stopped carrying
        # `returnOnCapitalEmployed` / `returnOnInvestedCapital` at some
        # point, which silently disabled relative-path scoring before the
        # /key-metrics read below.
        my_roic_frac = _finite_or_none(r0.get("returnOnCapitalEmployed"))
        if my_roic_frac is None:
            my_roic_frac = _finite_or_none(r0.get("returnOnInvestedCapital"))
    # /key-metrics (ANNUAL here) overrides the /ratios fallback. Prefer ROIC
    # (investedCapital denominator) over ROCE (capitalEmployed denominator).
    km0 = (
        my_key_metrics[0]
        if my_key_metrics and isinstance(my_key_metrics[0], dict) else None
    )
    if km0 is not None:
        for key in (
            "returnOnInvestedCapitalTTM", "returnOnInvestedCapital",
            "returnOnCapitalEmployedTTM", "returnOnCapitalEmployed",
        ):
            km_roic = _finite_or_none(km0.get(key))
            if km_roic is not None:
                my_roic_frac = km_roic
                break
    # The focal's TTM ROIC wins: the peers' ROIC is TTM (`_fetch_peer_ratios`),
    # and an annual focal figure can be ~3 quarters older than theirs.
    ttm_roic = _finite_or_none(focal_roic_ttm)
    if ttm_roic is not None:
        my_roic_frac = ttm_roic
    elif my_roic_frac is not None:
        logger.warning(
            f"_build_competitors({my_ticker}): no focal TTM ROIC — scoring "
            f"against the focal's ANNUAL ROIC while peers use TTM (mixed periods)"
        )
    # A bank's invested capital is an arbitrary figure (BAC +$47.6B gives 29.4%, JPM -$551.8B
    # gives 3.3%), so the gap between two of them measures nothing and pinned BAC at a threat
    # of 10.0 (2026-11-06). With no focal ROIC every peer takes the absolute path.
    if not roic_comparable:
        my_roic_frac = None
    # FMP stopped emitting returnOnEquity on /ratios in late 2025;
    # /key-metrics still carries it. Fall through so the focal isn't
    # under-scored vs peers (who already get ROE via /key-metrics-ttm).
    if my_roe is None and km0 is not None:
        my_roe = _pct(km0.get("returnOnEquity"))
    # Focal absolute score is computed only as the fallback anchor for
    # peers without ROIC; the relative path keeps the focal at the
    # 5.0 anchor by construction.
    my_abs_score = _absolute_peer_score(
        my_op_margin, my_roe, my_revenue_growth,
        _sector_medians_for(my_profile),
    )

    # ── 3. Score each candidate ───────────────────────────────────────
    peer_data: List[Dict[str, Any]] = []
    for s in survivors:
        sym = s["symbol"]
        p = s["profile"]
        ratios_row = peer_ratios.get(sym, {}) or {}
        if not isinstance(ratios_row, dict):
            ratios_row = {}

        # NOTE: the legacy key name — `_fetch_peer_ratios` stores TTM ROIC
        # (preferred) or ROCE under `returnOnCapitalEmployed`. Not renamed:
        # cached collections and tests read it.
        peer_roic_frac = _finite_or_none(ratios_row.get("returnOnCapitalEmployed"))

        # Prefer the blended directness + ROIC path with moat-as-
        # durability multiplier. Falls back to the absolute composite
        # when either ROIC is missing so a peer with a coverage gap
        # still renders a number rather than disappearing from the list.
        # `peer_ranks.get(sym)` returns None for a peer we couldn't
        # position in the source list; the scorer then falls back to the
        # neutral 5.0 directness anchor for that peer alone.
        score_relative = _relative_peer_score(
            peer_roic_frac, my_roic_frac, peer_moats.get(sym),
            gemini_rank=peer_ranks.get(sym),
            n_peers=n_total_peers,
        )
        if score_relative is not None:
            score = score_relative
            scoring_path = "relative"
        else:
            score = _absolute_peer_score(
                _pct(ratios_row.get("operatingProfitMargin")),
                _pct(ratios_row.get("returnOnEquity")),
                _pct(ratios_row.get("revenueGrowth")),
                _sector_medians_for(p),
            )
            scoring_path = "absolute"

        name = p.get("companyName")
        mapped = direct.get(sym) or {}
        peer_data.append({
            "name": name if isinstance(name, str) and name.strip() else sym,
            "ticker": sym,
            "mkt_cap": s["mkt_cap"],
            "score": _finite_or_none(score),
            "scoring_path": scoring_path,
            "segment": mapped.get("segment"),
            "basis": mapped.get("basis"),
        })

    # ── 4. Drop peers we cannot score ────────────────────────────────
    # A peer with no rankable signal (no ROIC AND all three ratios
    # missing) has no honest score. Better to render fewer confident
    # rows than fabricate a number for a coverage gap.
    peer_data = [p for p in peer_data if p["score"] is not None]
    if not peer_data:
        logger.info(
            f"_build_competitors({my_ticker}): no peers had rankable "
            f"ratio data — returning empty list"
        )
        return []
    if direct:
        # Every mapped rival was scored; the first five that could be keep the map's order,
        # so a spare covers a rival whose ratios did not load today.
        peer_data = peer_data[:_COMPETITOR_MAX_N]

    # ── 5. Emit rows with threat thresholds on the score ─────────────
    # Relative-path scores are already focal-anchored at 5.0, so threat
    # buckets read directly off the absolute score. Absolute-fallback
    # rows live on the same 0-10 axis, anchored at the peer's sector
    # median, so the same thresholds apply with comparable semantics.
    out: List[Dict[str, Any]] = []
    for p in peer_data:
        competitive_score = round(max(0.0, min(10.0, p["score"])), 1)
        if competitive_score >= _THREAT_HIGH_THRESHOLD:
            threat = "high"
        elif competitive_score <= _THREAT_LOW_THRESHOLD:
            threat = "low"
        else:
            threat = "moderate"
        row: Dict[str, Any] = {
            "name": p["name"],
            "ticker": p["ticker"],
            "competitive_score": competitive_score,
            # iOS no longer renders Market Share, but the DTO field is
            # still required — emit 0.0 so old cached reports decode.
            "market_share_percent": 0.0,
            "threat_level": threat,
            "score_basis": p["scoring_path"],
        }
        if direct:
            segment = p.get("segment")
            if isinstance(segment, str) and segment.strip():
                row["segment"] = segment.strip()[:_COMPETITOR_SEGMENT_MAX_CHARS]
            if p.get("basis") in _COMPETITOR_BASES:
                row["basis"] = p["basis"]
        out.append(row)

    # Direct mode keeps the map's most-direct-first order (the caller marks it "direct").
    # Otherwise strongest threats first: the source list's order is not a most-direct-first
    # ranking.
    if not direct:
        out.sort(key=lambda c: c["competitive_score"], reverse=True)
    return out


#: The iOS row's "competes in" line, and `competitor_map_service.SEGMENT_MAX_CHARS`.
_COMPETITOR_SEGMENT_MAX_CHARS = 48
#: Where a direct row came from: "filing" (named in the annual report) or "knowledge".
_COMPETITOR_BASES = ("filing", "knowledge")


def _direct_index(direct_rows: Optional[List[Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
    """The map's rows by upper-case ticker, first occurrence kept, each with its `_order`."""
    direct: Dict[str, Dict[str, Any]] = {}
    for i, row in enumerate(direct_rows or []):
        sym = row.get("ticker") if isinstance(row, dict) else None
        if isinstance(sym, str) and sym.strip() and sym.strip().upper() not in direct:
            direct[sym.strip().upper()] = {**row, "_order": i}
    return direct


def _join_symbol(value: Any) -> str:
    """The join key for one ticker across FMP answers ("BRK.B" and "BRK-B" are one)."""
    return str(value or "").strip().upper().replace(".", "-")


def _select_direct_survivors(
    my_ticker: str,
    my_profile: Dict[str, Any],
    peer_profiles: List[Dict[str, Any]],
    direct: Dict[str, Dict[str, Any]],
    *,
    quiet: bool = False,
) -> List[Dict[str, Any]]:
    """The mapped competitors that can be shown, in the MAP's order (never by size), all of
    them (the caller keeps the first `_COMPETITOR_MAX_N` it can score). Skipped, each logged
    unless `quiet`: a rival with no profile today, one that stopped trading
    (`isActivelyTrading` False: FMP keeps a delisted company's last cap for months), one whose
    profile reports no market cap at all, one whose ticker now belongs to another company (its
    profile name is not the name the map stored), the focal company's own listing, a second
    listing of a rival already kept. A cap in a currency with no rate (None) is kept: the size
    is not used to choose or order direct rows. Profiles are joined to the map on
    `_join_symbol` (FMP echoes "BRK.B" for a "BRK-B" request on some days)."""
    from app.services.competitor_map_service import names_match

    by_symbol: Dict[str, Dict[str, Any]] = {}
    for p in peer_profiles:
        if isinstance(p, dict) and isinstance(p.get("symbol"), str):
            by_symbol.setdefault(_join_symbol(p["symbol"]), p)
    focal_sym = _join_symbol(my_ticker)
    kept: List[Dict[str, Any]] = []
    for sym, row in sorted(direct.items(), key=lambda kv: kv[1]["_order"]):
        p = by_symbol.get(_join_symbol(sym))
        stored_name = row.get("name")
        reason = None
        if p is None:
            reason = "no profile today"
        elif _join_symbol(sym) == focal_sym or _same_issuer(p, my_profile):
            reason = "the same company"
        elif p.get("isActivelyTrading") is False:
            reason = "not trading"
        elif (
            isinstance(stored_name, str) and stored_name.strip()
            and isinstance(p.get("companyName"), str) and p["companyName"].strip()
            and not names_match(stored_name, p["companyName"])
        ):
            reason = f"now another company ({p['companyName']!r}, mapped as {stored_name!r})"
        elif any(_same_issuer(p, k["profile"]) for k in kept):
            reason = "another listing of a kept rival"
        else:
            cap = _cap_usd(p, ticker=my_ticker)
            if cap is not None and cap <= 0:
                reason = "no market cap"
        if reason is not None:
            if not quiet:
                logger.info("[report-competitors] ticker=%s: mapped rival %s skipped — %s",
                            my_ticker, sym, reason)
            continue
        kept.append({"profile": p, "symbol": sym, "mkt_cap": _cap_usd(p, ticker=my_ticker)})
    return kept


#: Any one of these lets `_build_competitors` score a rival on the absolute path.
_ABSOLUTE_RATIO_KEYS = ("operatingProfitMargin", "returnOnEquity", "revenueGrowth")
#: ...and ROIC on the relative path, which needs the focal company's ROIC too
#: (`_focal_roic_scorable`).
_RANKABLE_RATIO_KEYS = ("returnOnCapitalEmployed",) + _ABSOLUTE_RATIO_KEYS


def _retrieve_quietly(fut: "asyncio.Future[Any]") -> None:
    """Done callback for a future nobody awaits any more: reads its end, so asyncio does not log
    an unretrieved exception."""
    if not fut.cancelled():
        fut.exception()


def _focal_roic_scorable(out: Any, focal_km_ttm: Any) -> bool:
    """Whether `_build_competitors` will have a focal ROIC to score rivals against: the company's
    ROIC is comparable (not a bank's, `_score_excluded`) and one of its TTM or annual figures
    resolves. False → a rival with ROIC alone cannot be scored."""
    if _score_excluded(out):
        return False
    if _resolve_focal_roic_ttm(focal_km_ttm, getattr(out, "ratios_ttm", None)) is not None:
        return True
    km0 = _first_dict_row(getattr(out, "key_metrics", None))
    r0 = _first_dict_row(getattr(out, "ratios", None))
    return any(_finite_or_none(km0.get(k)) is not None for k in (
        "returnOnInvestedCapitalTTM", "returnOnInvestedCapital",
        "returnOnCapitalEmployedTTM", "returnOnCapitalEmployed",
    )) or any(_finite_or_none(r0.get(k)) is not None for k in (
        "returnOnCapitalEmployed", "returnOnInvestedCapital",
    ))


def _direct_rows_usable(
    my_ticker: str,
    my_profile: Dict[str, Any],
    peer_profiles: List[Dict[str, Any]],
    peer_ratios: Dict[str, Dict[str, Any]],
    direct_rows: List[Dict[str, Any]],
    *,
    roic_scorable: bool = True,
) -> bool:
    """Whether at least one mapped rival can be shown today: it survives
    `_select_direct_survivors` and has a ratio to score (ROIC only when `roic_scorable`, as
    `_build_competitors` scores ROIC only against a focal ROIC). False → the caller falls back
    to the industry-peer list rather than share an empty Competitors section."""
    keys = _RANKABLE_RATIO_KEYS if roic_scorable else _ABSOLUTE_RATIO_KEYS
    survivors = _select_direct_survivors(
        my_ticker, my_profile, peer_profiles, _direct_index(direct_rows), quiet=True,
    )
    for s in survivors:
        ratios = peer_ratios.get(s["symbol"]) if isinstance(peer_ratios, dict) else None
        if isinstance(ratios, dict) and any(
            _finite_or_none(ratios.get(k)) is not None for k in keys
        ):
            return True
    return False


def _derive_moat_vital(moat_dims: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Derive overall_rating (card label), tags, and a continuous 0-10
    `score.value` from the FULL dimension profile.

    The score was previously taken from the single MAX dimension, so five
    strong moat walls scored identically to one. It now blends the strongest
    pillars (a moat is defined by its best walls) while rewarding breadth.
    `overall_rating` still reflects the top pillar so the moat card's
    wide/narrow/none label is unchanged.

    No competitor threat dock (removed 2026-11-05). A peer's `threat_level` is 60% its
    position in FMP's `/stock-peers` list, and that list is A-to-Z, so "high threat" partly
    meant "sorts early": Berkshire lost a full point for CSX and Duke Energy. A real
    directness input could bring a dock back; list order never should.

    MEASURED pillars only (owner decision 2026-10-28, "Show it, but exclude it from backend
    verdicts"): an `ai_legacy` pillar is an ungrounded Stage A guess — Switching Costs is one
    on every report, since its transcript input is unlicensed — so it stays on the radar but
    never sets this score, the persona rating or the rating label. With no measured pillar
    the score is an explicit None, which `persona_scoring._vital_score` renormalizes out (a
    vital with no `score` dict used to fall to the legacy label scale and read 3.0).
    """
    from app.services.moat_scoring_service import MOAT_RATING_NARROW, MOAT_RATING_WIDE

    moat_dims = [
        d for d in (moat_dims or [])
        if isinstance(d, dict) and d.get("source") == "deterministic"
    ]
    if not moat_dims:
        return {
            "score": {"value": None, "status": "neutral"},
            "overall_rating": "none",
            "primary_source": "Data unavailable",
            "tags": [{"label": "Data unavailable", "strength": "none"}],
            "value_label": "Weak",
            "stability_label": "At Risk",
        }
    max_score = max((float(d.get("score") or 0.0) for d in moat_dims), default=0.0)
    if max_score >= MOAT_RATING_WIDE:
        overall_rating = "wide"
    elif max_score >= MOAT_RATING_NARROW:
        overall_rating = "narrow"
    else:
        overall_rating = "none"

    # Composite that rewards breadth without averaging away a deep single moat.
    ranked = sorted(
        (float(d.get("score") or 0.0) for d in moat_dims), reverse=True
    )
    if len(ranked) >= 3:
        composite = 0.5 * ranked[0] + 0.3 * ranked[1] + 0.2 * ranked[2]
    elif len(ranked) == 2:
        composite = 0.6 * ranked[0] + 0.4 * ranked[1]
    else:
        composite = ranked[0]

    composite = max(0.0, min(10.0, composite))
    moat_status = (
        "good" if composite >= 7.0
        else "critical" if composite < 4.0
        else "neutral"
    )

    tags = []
    for d in moat_dims:
        s = float(d.get("score") or 0.0)
        if s >= 6.0:
            tags.append({
                "label": d.get("name") or "Moat Source",
                "strength": "wide" if s >= MOAT_RATING_WIDE else "narrow",
            })
    primary_source = "Unknown"
    for d in moat_dims:
        if float(d.get("score") or 0.0) == max_score:
            primary_source = d.get("name") or primary_source
            break

    return {
        "score": {"value": round(composite, 1), "status": moat_status},
        "overall_rating": overall_rating,
        "primary_source": primary_source,
        "tags": tags or [{"label": primary_source, "strength": overall_rating}],
        "value_label": (
            "Durable" if overall_rating == "wide"
            else "Moderate" if overall_rating == "narrow" else "Weak"
        ),
        "stability_label": "Stable" if max_score >= MOAT_RATING_NARROW else "At Risk",
    }


def _sanitize_risk_factor(rf: Dict[str, Any]) -> Dict[str, Any]:
    """Clamp impact to [0,1] and provide defaults so Pydantic doesn't
    reject. Preserves `_risk_group` if present, otherwise infers it
    from category + title so the AI-emitted factor still routes
    through sector β in `_compute_macro_threat`.
    """
    impact = rf.get("impact")
    try:
        impact = max(0.0, min(1.0, float(impact)))
    except (TypeError, ValueError):
        impact = 0.5
    # Normalize to the snake_case categories iOS maps (e.g. "Interest Rates"
    # → "interest_rates"); unknowns fall back to iOS's "regulation" default.
    category = (rf.get("category") or "regulation").strip().lower().replace(" ", "_")
    title = rf.get("title") or "Unknown Risk"
    risk_group = rf.get("_risk_group") or _infer_risk_group(category, title)
    return {
        "category": category,
        "title": title,
        "impact": impact,
        "description": rf.get("description") or "Data unavailable.",
        "trend": rf.get("trend") or "stable",
        "severity": rf.get("severity") or "elevated",
        "_risk_group": risk_group,
        # Provenance so _compute_macro_threat caps AI severities and excludes
        # them from the deterministic breadth gate.
        "_source": "ai",
    }


def _compute_macro_threat(
    risk_factors: List[Dict[str, Any]],
    sector: Optional[str],
) -> Tuple[str, float]:
    """Composite threat = 0.5 × breadth + 0.5 × tail.

    breadth = mean(weighted severities of emitted factors)
    tail    = max(weighted severities of emitted factors)
    weighted_i = severity_int_i × β(sector, risk_group_i), capped to 5.0

    Two guards keep the top tiers honest, so "severe"/"critical" means a
    real, sourced, multi-front regime — not one extreme print or an AI hunch:

      1. CAP AI — AI-emitted factors (`_source == "ai"`) are capped at
         "high" (3) before weighting, so only sourced numeric FRED/FMP
         data can push the composite into the severe/critical band. (The
         "tier is computed deterministically, never delegated to Gemini"
         design promise — now actually enforced.)
      2. REQUIRE SEVERE BREADTH — "severe"/"critical" require ≥2 distinct
         deterministic SEVERE-or-worse fronts (distinct `category` among
         non-AI factors with severity ≥ "severe"). A pile of merely "high"
         readings — even many, even amplified by sector β into a severe-
         looking composite — is held at "high"; the top tiers mean a real
         multi-front crisis (2008 / COVID), not a busy-but-moderate macro
         backdrop. A lone extreme indicator caps at "high"; correlated rate
         metrics collapse to one front.

    A factor its own card calls a tailwind (`_is_macro_tailwind`: a weaker dollar, lower
    yields, Fed easing) is left out of the score (2026-12-20): graded on abs(change) alone, a
    falling dollar with falling yields read CRITICAL on a calm tape.

    Empty risk-factor set (or nothing but tailwinds) → ("low", 1.0). No fabrication.

    Returns (tier_string, composite_score). Tier mapping is in
    `_composite_to_tier`. Sector β is looked up by `_beta`; an
    un-mapped (sector, group) pair degrades to β=1.0.
    """
    risk_factors = [rf for rf in risk_factors or [] if not _is_macro_tailwind(rf)]
    if not risk_factors:
        return "low", 1.0

    _HIGH = _SEVERITY_INT["high"]
    _SEVERE = _SEVERITY_INT["severe"]
    weighted: List[float] = []
    deterministic_severe_fronts = set()
    for rf in risk_factors:
        sev_str = (rf.get("severity") or "low").lower()
        sev_int = _SEVERITY_INT.get(sev_str, 1)
        is_ai = rf.get("_source") == "ai"
        if is_ai:
            # Gemini severities can't drive the deterministic tier.
            sev_int = min(sev_int, _HIGH)
        risk_group = rf.get("_risk_group") or _infer_risk_group(
            rf.get("category") or "", rf.get("title") or "",
        )
        beta = _beta(sector, risk_group)
        w = min(5.0, max(0.5, sev_int * beta))
        weighted.append(w)
        # A severe "front" = a distinct macro category flashing SEVERE+ (not
        # merely high) from real (non-AI) data. A pile of "high" readings — even
        # β-amplified — does NOT count: the severe tier is reserved for a real
        # multi-front crisis (2008 / COVID), where individual gauges (credit,
        # recession, vol) hit their TOP bands. Correlated metrics collapse to
        # one front.
        if not is_ai and sev_int >= _SEVERE:
            deterministic_severe_fronts.add(rf.get("category") or risk_group)

    breadth = sum(weighted) / len(weighted)
    tail = max(weighted)
    composite = 0.5 * breadth + 0.5 * tail
    tier = _composite_to_tier(composite)

    # Severity gate: severe/critical require ≥2 sourced SEVERE+ fronts — a
    # genuine multi-front crisis. A stack of "high" factors (however many, and
    # even amplified by sector β into a severe-looking composite) is held at
    # "high": threat tracks how IMPORTANT the events are, not how many there are.
    if tier in ("severe", "critical") and len(deterministic_severe_fronts) < 2:
        tier = "high"
        composite = min(composite, 3.5)

    return tier, round(composite, 3)


def _strip_risk_group(rf: Dict[str, Any]) -> Dict[str, Any]:
    """Drop internal `_risk_group` so the Pydantic response stays
    minimal (extra fields are ignored by the schema anyway, but we
    strip explicitly to avoid surprises in downstream consumers)."""
    return {k: v for k, v in rf.items() if not k.startswith("_")}


_THREAT_PHRASE = {
    "low": "Low macro risk",
    "elevated": "Elevated macro risk",
    "high": "High macro risk",
    "severe": "Severe macro risk",
    "critical": "Critical macro risk",
}


def _fallback_macro_headline(
    threat_level: str,
    risk_factors: List[Dict[str, Any]],
    *,
    measured: bool,
) -> str:
    """Deterministic macro headline for when the AI narrative is absent.

    Never claims "unavailable" while factors exist — it summarizes the
    DETERMINISTIC tier + the top (most-severe-first) factor instead, so the
    headline can't contradict the threat badge + factor list shown beneath it.

    ⚠️ `measured=False` means the AUTHORITATIVE tier was never read: FRED was
    unconfigured or returned nothing, so CPI, Core PCE, breakevens, Fed Funds,
    DGS10, T10Y2Y, UNRATE, ICSA and HY OAS were all absent from the factor set.
    An empty factor set then looks identical to a genuinely calm tape — and this
    function used to answer it with a confident "Benign macro backdrop — no
    indicators tripping risk thresholds", which is an all-clear derived from no
    data at all. In a product that publishes its own ratings, that is the most
    dangerous shape a fallback can take. Say "unavailable" instead: unknown and
    benign are different claims.
    """
    if not risk_factors:
        if not measured:
            return (
                f"{MACRO_UNAVAILABLE_PREFIX} — economic indicators could not be read, "
                "so no macro assessment was made."
            )
        return "Benign macro backdrop — no indicators tripping risk thresholds."
    phrase = _THREAT_PHRASE.get((threat_level or "elevated").lower(), "Elevated macro risk")
    if all(_is_macro_tailwind(rf) for rf in risk_factors):
        return f"{phrase} — the only moves on the board are tailwinds."
    top = (risk_factors[0].get("title") or "").strip()
    n = len(risk_factors)
    suffix = f"{n} active factor{'s' if n != 1 else ''}"
    return f"{phrase} — led by {top} ({suffix})." if top else f"{phrase} — {suffix}."


def _fallback_macro_brief(
    threat_level: str,
    risk_factors: List[Dict[str, Any]],
    *,
    measured: bool,
) -> str:
    """Deterministic intelligence brief when the AI narrative is absent — a
    one-liner grounded in the computed tier + the top factors, so the brief
    doesn't read "Data unavailable" while factors are displayed above it.

    `measured=False` carries the same meaning as in `_fallback_macro_headline`:
    the authoritative FRED tier was never read, so silence is unknown rather
    than benign."""
    if not risk_factors:
        if not measured:
            return (
                "Economic indicators could not be read at compute time, so this "
                "report contains no macro assessment. Treat the macro backdrop as "
                "unknown rather than benign."
            )
        return "No macro indicators are currently tripping risk thresholds for this name."
    if all(_is_macro_tailwind(rf) for rf in risk_factors):
        return (
            f"The macro backdrop reads {(threat_level or 'low').lower()}: the only moves on "
            "the board are tailwinds. Watch for a reversal that could re-rate the name."
        )
    titles = [(rf.get("title") or "").strip() for rf in risk_factors[:3] if rf.get("title")]
    lead = ", ".join(titles) if titles else "multiple fronts"
    return (
        f"The macro backdrop reads {(threat_level or 'elevated').lower()} on "
        f"{len(risk_factors)} active factor(s) — chiefly {lead}. Monitor these "
        f"for shifts that could re-rate the name."
    )


def _derive_macro_vital(
    risk_factors: List[Dict[str, Any]],
    threat_level: str,
    composite: float,
    measured: bool = True,
) -> Dict[str, Any]:
    """Derive the internal Macro vital (scoring substrate, not surfaced to clients).

    `composite` is the 1.0–5.0 score from `_compute_macro_threat`.
    Mapped to a 0–10 score that feeds the persona rating roll-up in
    persona_scoring.compute_quality_score, on a 10-point scale:
      composite 1.0 (benign)   → score 8.0
      composite 5.0 (critical) → score 0.0

    `measured=False` means NOTHING was read — no FRED series and no FMP
    commodity/VIX snapshot — which is a real production state (an unset
    `FRED_API_KEY` on the deploy target; see tests/test_macro_degradation_honesty.py).
    With no factors, `composite` bottoms out at its benign end and the old
    unconditional formula scored it **8.0/10 — "good"** and voted that into every
    persona's weighted rating. The module directly above it renders "macro data
    unavailable", so the score and the prose asserted opposite things about the same
    absence, and the more data was missing the better the company scored. Emit
    `value: None` instead: `compute_quality_score` renormalizes an unmeasured
    dimension OUT rather than letting it vote, the same contract
    `_build_profitability_vital` and the DCF-less `_build_valuation_vital` already use.
    """
    if threat_level in ("severe", "critical"):
        status = "critical"
    elif threat_level in ("high", "elevated"):
        status = "warning"
    else:
        status = "good"

    score_value: Optional[float] = round(10.0 - 2.0 * composite, 1)
    score_value = max(0.0, min(10.0, score_value))
    if not measured:
        score_value = None
        status = "unmeasured"

    top_risk = risk_factors[0]["title"] if risk_factors else "No Major Risks"

    if risk_factors:
        trends = [r.get("trend", "stable") for r in risk_factors]
        if trends.count("worsening") > len(trends) / 2:
            dominant_trend = "worsening"
        elif trends.count("improving") > len(trends) / 2:
            dominant_trend = "improving"
        else:
            dominant_trend = "stable"
    else:
        dominant_trend = "stable"

    active = sum(
        1 for r in risk_factors
        if r.get("severity") in ("elevated", "high", "severe", "critical")
    )

    return {
        "score": {"value": score_value, "status": status},
        "threat_level": threat_level,
        "top_risk": top_risk,
        "risk_trend": dominant_trend,
        "active_risk_count": active,
    }


def _stage_a_text(value: Any) -> Optional[str]:
    """A Stage A free-text value, or None. The model can answer any type here, and one wrong
    type used to fail the whole report at the schema check after Stage B was paid for."""
    return value if isinstance(value, str) and value.strip() else None


def _sanitize_stage_a_factors(raw: Any) -> List[Dict[str, Any]]:
    """Stage A's critical factors in the shape `CriticalFactorResponse` requires, at most 5.

    A factor with no title cannot be written or shown, so it is dropped. Stage B writes
    `description` and `watch`, and synthesis usually replaces the list, so a missing one is
    filled, not fatal.

    `severity` is one of "high" / "medium" / "low", lower-cased and trimmed, anything else
    "medium" — the rule `narrative_prompts._clean_critical_factors` applies to the synthesis.
    These factors are what is STORED when synthesis yields fewer than two, and the model's
    "High" passed through raw: iOS lower-cases it (amber), the PDF matched it exactly (blue).
    """
    valid_severities = ("high", "medium", "low")
    if not isinstance(raw, list):
        return []
    factors: List[Dict[str, Any]] = []
    for factor in raw:
        if not isinstance(factor, dict) or not _stage_a_text(factor.get("title")):
            continue
        severity = str(factor.get("severity") or "medium").strip().lower()
        factors.append({
            **factor,
            "severity": severity if severity in valid_severities else "medium",
            "description": _stage_a_text(factor.get("description")) or "",
            "watch": _stage_a_text(factor.get("watch")),
        })
    return factors[:5]


def _sanitize_thesis(
    thesis: Optional[Dict[str, Any]], *, drop_excluded: bool = False,
) -> Dict[str, Any]:
    """Pydantic-safe core_thesis. Bull/bear cap to 5 each (the prompt also
    enforces a signal-driven 2-5 count; this is the post-write defense).
    `drop_excluded`: no bullet leans on a measure the score left out."""
    if not isinstance(thesis, dict):
        return {"bull_case": [], "bear_case": []}
    def _points(raw: Any) -> List[str]:
        # Only non-empty strings: `{"bull_case": 5}` used to raise TypeError in `list()`,
        # and a bare string would have become one bullet per character.
        if not isinstance(raw, list):
            return []
        points = [p for p in raw if isinstance(p, str) and p.strip()][:5]
        return without_excluded_metrics(points) if drop_excluded else points

    # ensure_insider_label: a Stage-A fallback bullet citing insider buy/sell
    # counts ("55 sells vs 1 buy") must say "insider" — these bullets render with
    # no section header, and the Stage-A prompt has no self-labeling rule.
    bull = [ensure_insider_label(p) for p in _points(thesis.get("bull_case"))]
    bear = [ensure_insider_label(p) for p in _points(thesis.get("bear_case"))]
    return {"bull_case": bull, "bear_case": bear}


# ── Singleton accessor (matches AnalystService / HoldersService) ─────


_collector: Optional[TickerReportDataCollector] = None


def get_collector() -> TickerReportDataCollector:
    global _collector
    if _collector is None:
        _collector = TickerReportDataCollector()
    return _collector


# ── The financials gate on the model's context (2026-10-09) ──────────
#
# The cards omit a bank's, insurer's, broker-dealer's, asset manager's or lender's current
# ratio, quick ratio and interest coverage (meaningless for them), and WU's three rows on
# every card (`CURATED_WITHHELD_ROWS`: FMP's figures are made up). The model's context must
# agree, or Stage A / Stage B write "a current ratio of 3.75" or "weak interest coverage"
# beside cards that deliberately show neither.

#: `computed` key → the gate's metric, for the liquidity / coverage values `_compute_metrics`
#: derives from FMP's raw ratios (there is no raw quick ratio in `computed`).
_CONTEXT_GATED_KEYS: Tuple[Tuple[str, str], ...] = (
    ("current_ratio", CURRENT_RATIO),
    ("interest_coverage", INTEREST_COVERAGE),
)

#: Every gated row, in the order the context names it, with its prose name.
_CONTEXT_GATED_NAMES: Tuple[Tuple[str, str], ...] = (
    (CURRENT_RATIO, "current ratio"),
    (QUICK_RATIO, "quick ratio"),
    (INTEREST_COVERAGE, "interest coverage"),
)

_GATE_NOT_MEANINGFUL = "not_meaningful"
_GATE_WITHHELD = "withheld"


# Stated where the figures would be, and digit-free, as `_gated_context_lines`: silence invites
# the model to recall one. P/E, P/B, margins and returns stay in the evidence.
_EXCLUDED_CONTEXT_LINE = (
    "P/S, P/FCF, EV/EBITDA, gross margin, operating and free cash flow, total debt and "
    "debt-to-equity DO NOT APPLY to a company in this industry: its deposits, reserves and "
    "funding drive them. Do not cite them or call them a strength or a weakness."
)
# `_style_signals` a company with `score_excluded_rows` leaves out.
# `mos_pct` too: it is a DCF's upside, and a DCF is built on free cash flow.
_STYLE_SIGNALS_EXCLUDED = (
    "debt_equity", "fcf", "gross_margin", "gross_margin_prev", "roic", "mos_pct",
)


# Interest paid, as a share of reported revenue, from which a financial company's revenue is
# read as gross of it. FY2025: JPM 35%, BAC 41%, USB 33%, INDB 27%; PGR 0.3%, TRV 0.9%, MET 1.4%.
_GROSS_REVENUE_MIN_INTEREST_SHARE = 0.10


def _revenue_crosses_basis(out: Any) -> bool:
    """Whether the last reported year and the first estimate may be on different revenue bases,
    so no change is read across them. The company type alone decides, never the size of the
    fall, so a real decline elsewhere still shows."""
    return bool(_score_excluded(out)) or (
        normalize_ticker(getattr(out, "ticker", None)) in GROSS_REVENUE_CUSTODIANS
    )


def _lender_revenue_read(out: Any) -> Optional[Tuple[float, float, float]]:
    """(reported revenue, interest paid, next year's estimate) for a financial company whose
    interest is a real share of its reported revenue, else None."""
    if not _revenue_crosses_basis(out):
        return None
    income = getattr(out, "income", None)
    rows = [r for r in (income or []) if isinstance(r, dict)]
    if not rows:
        return None
    latest = max(rows, key=lambda r: str(r.get("date") or ""))
    revenue = _finite_positive(latest.get("revenue"))
    interest = _finite_positive(latest.get("interestExpense"))
    if revenue is None or interest is None:
        return None
    if interest < revenue * _GROSS_REVENUE_MIN_INTEREST_SHARE:
        return None
    _actuals, forecasts = _annual_timeline_rows(income, getattr(out, "estimates", None))
    estimate = _finite_positive(forecasts[0].revenue) if forecasts else None
    return None if estimate is None else (revenue, interest, estimate)


def _revenue_gross_of_interest(out: Any) -> bool:
    """True when this financial company's reported revenue holds interest that analyst
    estimates leave out. Narrower than `_score_excluded`: an insurer has no such gap, so the
    sentence saying so would be false on one. The consensus has to agree: the next year's
    estimate must sit nearer revenue less interest than revenue, as JPMorgan's $208.4B does
    between $181.8B and $279.7B. A statement row already net, or a lender whose analysts use
    the gross figure, stays unmarked. This decides the words only: the chip follows
    `_revenue_crosses_basis`, so a miss here never brings a cross-basis change back.

    Read on 29 real companies, 2026-11-05: every one marked (JPM BAC WFC C GS MS USB PNC TFC SYF
    NLY BK HSBC RY, plus STT NTRS) has an estimate 1.01-1.30 times revenue less interest. No
    insurer, and neither SCHW nor AXP, whose estimates sit at their reported revenue."""
    read = _lender_revenue_read(out)
    if read is None:
        return False
    revenue, interest, estimate = read
    return abs(estimate - (revenue - interest)) < abs(estimate - revenue)


def _revenue_basis_unclear(out: Any) -> bool:
    """True for a lender with a real interest line whose estimates don't sit nearer revenue less
    interest. Their chip is gone too, and "estimates leave interest out" can't be said of them:
    Ally's $9.1B sits almost midway between $5.7B and $12.2B, Capital One's $64.0B nearer its
    reported $69.3B. So the sentence says only that the two may differ."""
    return _lender_revenue_read(out) is not None and not _revenue_gross_of_interest(out)


_FINANCIAL_COMPANY_MARGIN_BLANKS = {
    "gross_margin": None, "fcf_margin": None,
    "sector_average_gross_margin": None, "sector_average_fcf_margin": None,
}


class _FrozenCharts(NamedTuple):
    growth_chart: Any
    profit_power: Any


def _financial_company_lines_withheld(out: Any) -> _FrozenCharts:
    """(growth_chart, profit_power) as the report freezes them (2026-12-21, PP-B-1).

    A bank's, insurer's or lender's gross-margin and FCF lines are not shown (owner decision
    2026-11-05): the services leave them out once the PROFILE names the industry. A build whose
    profile read failed could not tell, served them, and the report froze them into a paid
    report. Pass 2 knows the company (`_score_excluded`: the collector's own profile and
    `non_lender_member`), so here such a build loses exactly what a healthy one never had —
    Profit Power's gross and FCF margins (company and peer), the Growth chart's FCF and
    operating-cash-flow series, named in `series_not_meaningful` as the service does. Only a
    build degraded on "profile": a healthy build already follows the service's own verdict.
    Copies; ``out`` is never changed."""
    growth = getattr(out, "growth_chart", None)
    profit = getattr(out, "profit_power", None)
    excluded = _score_excluded(out)
    if not excluded:
        return _FrozenCharts(growth, profit)
    ticker = getattr(out, "ticker", None)
    if (
        profit is not None and hasattr(profit, "model_copy") and "gross_margin" in excluded
        and "profile" in (getattr(profit, "degraded", None) or [])
    ):
        profit = profit.model_copy(update={
            period: [
                p.model_copy(update=_FINANCIAL_COMPANY_MARGIN_BLANKS) if hasattr(p, "model_copy") else p
                for p in (getattr(profit, period, None) or [])
            ]
            for period in ("annual", "quarterly")
        })
        logger.info(
            "[report-financial-lines] %s: Profit Power was built without the profile — its gross "
            "and FCF margin lines are left out, as for any financial company", ticker,
        )
    if (
        growth is not None and hasattr(growth, "model_copy") and "fcf_growth" in excluded
        and "profile" in (getattr(growth, "degraded", None) or [])
    ):
        growth = growth.model_copy(update={
            "free_cash_flow_annual": [], "free_cash_flow_quarterly": [],
            "operating_cash_flow_annual": [], "operating_cash_flow_quarterly": [],
            "series_not_meaningful": ["free_cash_flow", "operating_cash_flow"],
        })
        logger.info(
            "[report-financial-lines] %s: the Growth chart was built without the profile — its "
            "free and operating cash flow series are left out, as for any financial company",
            ticker,
        )
    return _FrozenCharts(growth, profit)


def _score_excluded(out: Any) -> frozenset:
    """`score_excluded_rows` for this collection, from the same inputs as `_context_gated_rows`.
    Empty for an operating company, so nothing below changes for one."""
    profile = getattr(out, "profile", None)
    return score_excluded_rows(
        profile.get("industry") if isinstance(profile, dict) else None,
        network=getattr(out, "non_lender_member", False) is True,
        ticker=getattr(out, "ticker", None),
    )


def _context_gated_rows(out: Any) -> Dict[str, str]:
    """``{metric: "not_meaningful" | "withheld"}`` for every `GATED_METRICS` row this
    company's cards omit — the answer `company_metric_applicable` gives the Health Check,
    the snapshot cards and the drill-down lines, from the ticker, the profile's industry and
    pass 2's company verdict (`out.non_lender_member`: False — gated — for a collection pass
    2 never judged). "withheld" = a curated per-company fact (`withheld_company_rows`: WU);
    "not_meaningful" = the industry gate. ``{}`` for a company that keeps every row, and for
    an unknown industry (the gate keeps rows there). Pure (no logging)."""
    ticker = getattr(out, "ticker", None)
    profile = getattr(out, "profile", None)
    industry = profile.get("industry") if isinstance(profile, dict) else None
    network = getattr(out, "non_lender_member", False) is True
    withheld = withheld_company_rows(ticker)
    rows: Dict[str, str] = {}
    for metric, _name in _CONTEXT_GATED_NAMES:
        if metric in withheld:
            rows[metric] = _GATE_WITHHELD
        elif not company_metric_applicable(metric, industry, network=network, ticker=ticker):
            rows[metric] = _GATE_NOT_MEANINGFUL
    return rows


def _drop_gated_context_values(out: Any, c: Dict[str, Any]) -> None:
    """`_compute_metrics`' half of the gate: every `_CONTEXT_GATED_KEYS` value the cards
    omit becomes None in ``c``; one INFO line names those that held a number."""
    gated = _context_gated_rows(out)
    dropped: List[str] = []
    for key, metric in _CONTEXT_GATED_KEYS:
        if metric in gated:
            if c.get(key) is not None:
                dropped.append(f"{key}[{gated[metric]}]")
            c[key] = None
    if dropped:
        profile = getattr(out, "profile", None)
        logger.info(
            "[report-context-gate] ticker=%s industry=%r step=compute_metrics: dropped %s "
            "from the model context — the cards omit these rows (financials_metric_gate)",
            getattr(out, "ticker", None),
            profile.get("industry") if isinstance(profile, dict) else None,
            ", ".join(dropped),
        )


def _gated_context_lines(gated: Dict[str, str]) -> List[str]:
    """The evidence lines that STATE the gate where a number would be — one per kind,
    naming every row the cards omit; ``[]`` when nothing is gated. Stated, not just left
    out: silence invites the model to recall a figure (the analyst-consensus lesson).
    Digit-free by design — `CURATED_WITHHELD_ROWS`' reasons quote the made-up figures, so
    they are never printed here."""
    lines: List[str] = []
    for kind in (_GATE_NOT_MEANINGFUL, _GATE_WITHHELD):
        names = [name for metric, name in _CONTEXT_GATED_NAMES if gated.get(metric) == kind]
        if not names:
            continue
        one = len(names) == 1
        listed = names[0] if one else f"{', '.join(names[:-1])} and {names[-1]}"
        if kind == _GATE_NOT_MEANINGFUL:
            verdict = (
                "NOT MEANINGFUL for a company in this industry — its funding and balance "
                f"sheet make {'this ratio' if one else 'these ratios'} say nothing about its "
                "health"
            )
        else:
            verdict = (
                "NOT AVAILABLE for this company — the available figures do not match the "
                "company's own filings"
            )
        lines.append(
            f"{listed[0].upper()}{listed[1:]}: {verdict}; omitted from every card. Do not "
            f"cite, estimate, compute or recall {'it' if one else 'them'}."
        )
    return lines


# ── Shared evidence/context builder for AI prompts ────────────────────


def _non_usd_statement_codes(rows: Any) -> List[str]:
    """The non-USD reporting currencies of the statement rows printed in the financial
    context, sorted and deduped (`app.utils.currency.currency_code`; USD, unknown and garbage
    are left out). A filer that changed its reporting currency lists both. Pure; [] for junk."""
    if not isinstance(rows, (list, tuple)):
        return []
    codes = {currency_code(r.get("reportedCurrency")) for r in rows if isinstance(r, dict)}
    return sorted(c for c in codes if c and c != "USD")


def _margin_period_tag(out: Any, name: str) -> str:
    """" (TTM)" when `computed`'s margin came from the trailing-twelve-month ratios, else ""
    (2026-12-20). An untagged 12-month margin was written up as a fiscal year's result. The
    same presence test as `_compute_metrics._cur_margin`: the TTM row decides when it carries
    the field, else the annual row answered."""
    rows = getattr(out, "ratios_ttm", None)
    row = rows[0] if isinstance(rows, list) and rows else rows
    if not isinstance(row, dict):
        return ""
    return " (TTM)" if (
        row.get(f"{name}TTM") is not None or row.get(name) is not None
    ) else ""


#: After an estimate line that carries no estimate. A refusal is our model's limit, yet the
#: writer turned "free cash flow was negative in the last fiscal year, so ... not published"
#: into a bear point and a critical factor against the company (2026-12-20).
_NO_ESTIMATE_RULE = (
    "This is a limit of our own model, not a fact about the company. Never cite it, never "
    "use it as a bull point, bear point or factor, and do not mention that an estimate is "
    "missing."
)


def _institutions_flow_text(net_flow_millions: Any) -> str:
    """"net selling of 12.2M shares": the size without a sign. A signed figure beside the
    word reached readers as "shed negative 12.2M shares" (2026-12-20)."""
    flow = _finite_or_none(net_flow_millions)
    if flow is None:
        return "net share change not available"
    flow = round(flow, 1)
    if flow == 0:
        return "no net change in shares"
    return f"net {'buying' if flow > 0 else 'selling'} of {abs(flow):,.1f}M shares"


def build_financial_context(out: CollectedTickerData) -> str:
    """Compact, fact-only evidence string for Stage A and Stage B prompts.

    Every line should be a number/string the AI can ground its
    narrative in. Used by both `TickerReportService` (direct path) and
    `ResearchAgent` (deep-research path) so prompts see the same
    grounding regardless of which entry point the user hit.
    """
    c = out.computed
    profile, quote = out.profile, out.quote
    # `out.ratios` (ANNUAL) is deliberately not bound here any more: the multiples
    # below now come from `out.computed`, which resolves TTM-first.
    income, estimates = out.income, out.estimates
    balance, cash_flow = out.balance, out.cash_flow

    parts: List[str] = []

    if profile:
        parts.append(f"Company: {profile.get('companyName', out.ticker)}")
        parts.append(
            f"Sector: {profile.get('sector', 'N/A')} | "
            f"Industry: {profile.get('industry', 'N/A')}"
        )
        parts.append(
            f"Market Cap: {_format_money_compact(profile.get('mktCap') or None)}"
        )
        parts.append(f"CEO: {profile.get('ceo', 'N/A')}")
        parts.append(
            f"Employees: {profile.get('fullTimeEmployees', 'N/A')}"
        )
        if profile.get("description"):
            parts.append(f"Description: {profile['description'][:400]}")

    if quote:
        # ⚠️ NOT `quote.get('price', 0):.2f`. Two separate defects lived in that line, and both
        # shipped straight into the prompt of a 20-credit report:
        #
        #   1. CRASH. `price_service._shape()` always EMITS a `price` key and sets it to None
        #      when `_finite()` rejects the upstream value (thin / just-listed / halted /
        #      delisted names, and anything FMP returns NaN or Inf for). `dict.get(k, default)`
        #      returns None for a PRESENT-but-None key — the default is only used when the key
        #      is ABSENT — so this reached `f"{None:.2f}"` and raised
        #      `TypeError: unsupported format string passed to NoneType.__format__`.
        #   2. FABRICATION. `yearLow`/`yearHigh` come from the retired `quote` endpoint. They
        #      are now parsed from `profile.range` by `price_service`, but when that band is
        #      unparseable the keys are absent and the `, 0` default rendered
        #      "52W Range: $0.00 - $0.00" — which the model then reasons from, e.g. "trading at
        #      the top of its 52-week range".
        #
        # Every number here is either real or the literal "N/A". An LLM given "N/A" says it does
        # not know; an LLM given $0.00 invents.
        parts.append(f"\nPrice: {_fmt_money_or_na(quote.get('price'))}")
        parts.append(
            f"52W Range: {_fmt_money_or_na(quote.get('yearLow'))} - "
            f"{_fmt_money_or_na(quote.get('yearHigh'))}"
        )
        parts.append(f"P/E (quote): {_fmt_or_na(quote.get('pe'))}")

    parts.append(f"\nAltman Z-Score: {_fmt_or_na(c.get('altman_z'))}")
    parts.append(
        f"Revenue Growth YoY: {_fmt_pct_or_na(c.get('revenue_growth_yoy'))}"
    )
    ey = c.get("earnings_yield")
    parts.append(
        f"Earnings Yield: {_fmt_pct_or_na(ey) if ey is not None else 'N/A — negative or missing earnings'}"
    )
    # Re-decided here like the gate below: a figure the score leaves out must not reach the
    # model at all, or it comes back as a bull or bear point.
    excluded_rows = _score_excluded(out)
    if not excluded_rows:
        parts.append(
            f"Gross Margin{_margin_period_tag(out, 'grossProfitMargin')}: "
            f"{_fmt_pct_or_na(c.get('gross_margin'))}")
    parts.append(
        f"Net Margin{_margin_period_tag(out, 'netProfitMargin')}: "
        f"{_fmt_pct_or_na(c.get('net_margin'))}")
    parts.append(
        f"Operating Margin{_margin_period_tag(out, 'operatingProfitMargin')}: "
        f"{_fmt_pct_or_na(c.get('operating_margin'))}")
    parts.append(f"ROE: {_fmt_pct_or_na(c.get('roe'))}")
    if excluded_rows:
        parts.append(_EXCLUDED_CONTEXT_LINE)
    else:
        parts.append(f"D/E: {_fmt_or_na(c.get('debt_equity'))}")
    # The gate is re-decided HERE, not trusted from `computed`: a collection cached before
    # `_compute_metrics` dropped the gated values still carries FMP's raw ratio.
    gated = _context_gated_rows(out)
    if CURRENT_RATIO not in gated:
        parts.append(f"Current Ratio: {_fmt_or_na(c.get('current_ratio'))}")
    gated_lines = _gated_context_lines(gated)
    if gated_lines:
        parts.extend(gated_lines)
        logger.info(
            "[report-context-gate] ticker=%s industry=%r step=financial_context: stated %s "
            "instead of a number (the cards omit these rows)",
            out.ticker, (profile or {}).get("industry"),
            ", ".join(f"{metric}[{kind}]" for metric, kind in sorted(gated.items())),
        )
    if settings.DCF_ENABLED:
        # The PUBLISHED Caydex Fair Value Estimate, worded exactly as the card shows it, with
        # the wording rule — never a bare "fair value" + "upside" (hard rules 3-4,
        # documents/research/dcf-methodology-v2.md §5). Lazy import: narrative_prompts is
        # heavier and imports this module's neighbours.
        from app.services.agents.narrative_prompts import (
            _CAYDEX_ESTIMATE_RULE, _caydex_estimate_line,
        )
        est = out.caydex_dcf
        line = _caydex_estimate_line({
            "caydex_fair_value": est.model_dump() if est is not None else None,
            "current_price": _num_or_none((quote or {}).get("price")) or _num_or_none(profile.get("price")),
        })
        if line:
            parts.append(line)
            parts.append(_CAYDEX_ESTIMATE_RULE)
        elif est is not None and getattr(est, "status", None) == "refused":
            parts.append("Caydex Fair Value Estimate: not published.")
            parts.append(_NO_ESTIMATE_RULE)
        else:
            parts.append("Caydex Fair Value Estimate: unavailable.")
            parts.append(_NO_ESTIMATE_RULE)
    else:
        parts.append(f"DCF Fair Value: {_fmt_currency_or_na(c.get('fair_value'))}")
        parts.append(f"DCF Upside: {_fmt_pct_or_na(c.get('upside_pct'))}")
    # The rates the report PRINTS (the Future Forecast chart's own span, `_timeline_growth`),
    # with that span — never a second, differently-spanned figure beside the insight's. A
    # collection built since 2026-11-14 always carries the span keys: then the printed value
    # is the only one shown, N/A when the chart's span could not be measured (the scored
    # 4-estimate rate here, unlabelled, contradicted the insight's "n/a" and the PDF's dash).
    # A present span means MEASURED, so 0.0 is a flat outlook, not "no rate". Only an older
    # cached collection, without the keys, still prints the scored rate.
    rf_partial = getattr(out, "revenue_forecast_partial", None)
    rf_partial = rf_partial if isinstance(rf_partial, dict) else {}
    for label, key, span_key, scored in (
        ("Revenue CAGR (analyst est.)", "cagr", "cagr_span", c.get("revenue_cagr")),
        ("EPS CAGR (analyst est.)", "eps_growth", "eps_growth_span", c.get("eps_cagr")),
    ):
        if span_key not in rf_partial:
            parts.append(f"{label}: {_fmt_pct_or_na(scored)}")
            continue
        shown, span = rf_partial.get(key), rf_partial.get(span_key)
        number = shown if isinstance(shown, (int, float)) and not isinstance(shown, bool) else None
        if span:
            parts.append(f"{label}, {span}: {_fmt_pct_or_na(number)}")
        else:
            parts.append(f"{label}: {_fmt_pct_or_na(number if number else None)}")

    if income:
        for stmt in income[:3]:
            # `/stable` renamed `calendarYear` → `fiscalYear`, so this printed a literal
            # "?" for every year and the model could not tell the three statements apart.
            # Fall through to the date's year rather than back to "?".
            yr = (
                stmt.get("fiscalYear")
                or stmt.get("calendarYear")
                or (stmt.get("date") or "")[:4]
                or "?"
            )
            # Each statement row's OWN `reportedCurrency` (2026-10-09): TSM's rows are TWD, and a
            # bare "$" here sat a few lines above the segments block's "TWD 2.2T" — two
            # currencies for one revenue figure. USD / unknown still print "$".
            cur = stmt.get("reportedCurrency")
            parts.append(
                f"\n[{yr}] Revenue: {_format_money_compact(stmt.get('revenue', 0), cur)} | "
                f"Net Income: {_format_money_compact(stmt.get('netIncome', 0), cur)}"
            )

    if balance:
        b = balance[0]
        cur = b.get("reportedCurrency")
        parts.append(f"\nTotal Assets: {_format_money_compact(b.get('totalAssets', 0), cur)}")
        if not excluded_rows:
            parts.append(f"Total Debt: {_format_money_compact(b.get('totalDebt', 0), cur)}")
        parts.append(f"Cash: {_format_money_compact(b.get('cashAndCashEquivalents', 0), cur)}")

    if cash_flow:
        cf = cash_flow[0]
        cur = cf.get("reportedCurrency")
        # Both, or neither: JPM's capex reads 0, so its operating cash flow IS the free one.
        if not excluded_rows:
            parts.append(
                f"\nOperating CF: {_format_money_compact(cf.get('operatingCashFlow', 0), cur)}")
            parts.append(f"Free CF: {_format_money_compact(cf.get('freeCashFlow', 0), cur)}")
        # No "Buybacks:" line from the raw annual row (removed 2026-10-22): FMP's
        # `commonStockRepurchased` is sometimes employee tax withholding or preferred
        # redemptions (INTC, META, AMD, JPM). The report's capital-allocation block carries
        # the SEC-checked figures from Signal of Confidence instead.

    statement_codes = _non_usd_statement_codes(
        list(income[:3] if income else []) + list(balance[:1] if balance else [])
        + list(cash_flow[:1] if cash_flow else []))
    if statement_codes:
        parts.append(
            f"(Statement amounts above are in {', '.join(statement_codes)} as reported, not "
            "converted to US dollars.)")

    # The multiples the MODEL is told must be the ones the USER is shown. `out.computed`
    # already resolves TTM-first (see `_cur` in `_compute_metrics`), so read it rather
    # than re-deriving from the ANNUAL `ratios` list — which is priced at the fiscal year
    # close and had Cay AI describing MSFT as a 20.7x business while its screen said 27.6x.
    _cm = out.computed or {}
    _pe, _ev, _pfcf = _cm.get("pe_ratio"), _cm.get("ev_ebitda"), _cm.get("pfcf_ratio")
    if _pe is not None or _ev is not None or _pfcf is not None:
        def _mult(v):
            # "N/A" for absent. A NEGATIVE value is passed through, not hidden: telling
            # the model a loss-maker has no P/E and telling it the P/E is -18.75 lead to
            # different prose, and only the second is true.
            return "N/A" if v is None else f"{v:.2f}"
        parts.append(f"\nP/E: {_mult(_pe)}")
        if not excluded_rows:
            parts.append(f"EV/EBITDA: {_mult(_ev)}")
            parts.append(f"P/FCF: {_mult(_pfcf)}")

    # The NEXT two forecast years, through the chart's own row builder (2026-12-20): FMP sends
    # estimates furthest year first, so the raw `estimates[:2]` was the two least covered
    # years, and a blank EPS printed as $0.00.
    actuals, forecasts = _annual_timeline_rows(income, estimates)
    if not actuals:
        # With no income statement nothing marks a past year as reported, and FMP's estimates
        # go years back: keep only the years still ahead.
        today = datetime.now(timezone.utc).date().isoformat()
        forecasts = [row for row in forecasts if row.period_end >= today]
    if forecasts:
        parts.append("\nAnalyst Estimates:")
        # In the filer's reporting currency, as the chart and the projection list label them:
        # BABA's yuan estimates read "$1.1T" here beside "CNY 1.1T" there (2026-11-14).
        est_currency = _engine_reporting_currency(out.income, None, out.ticker)
        for row in forecasts[:2]:
            parts.append(
                f"  FY{row.fy} (ends {row.period_end}): "
                f"Rev {_format_money_compact(row.revenue, est_currency)}, "
                f"EPS {_signed_eps_label(row.eps, est_currency)}"
            )
        if _revenue_gross_of_interest(out):
            parts.append(
                "  Reported revenue above includes interest paid out; these estimates usually "
                "leave it out. Never compare one with the other."
            )
        elif _revenue_basis_unclear(out):
            parts.append(
                "  These estimates may be on a different revenue basis from reported revenue "
                "above. Never compare one with the other."
            )

    # ⚠️ `analyst_is_usable`, not `if out.analyst_analysis`. The response object is ALWAYS
    # present and, since `grades` / `price-target-consensus` went 402, always carries
    # `consensus=HOLD, total_analysts=0, targets 0.0/0.0/0.0`. The truthiness test therefore
    # passed for every ticker and wrote
    #
    #     Analyst Consensus: HOLD (0 analysts)
    #     Target avg/low/high: $0.00 / $0.00 / $0.00
    #
    # into the Stage-A prompt of a 20-CREDIT report, where the model reads it as measurement
    # and reasons from it ("trading far below the Street's target", and worse).
    if analyst_is_usable(out.analyst_analysis):
        a = out.analyst_analysis
        parts.append(
            f"\nAnalyst Consensus: {a.consensus.value} "
            f"({a.total_analysts} analysts)"
        )
        parts.append(
            f"  Target avg/low/high: ${a.target_price:.2f} / "
            f"${a.price_target.low_price:.2f} / "
            f"${a.price_target.high_price:.2f}"
        )
        parts.append(
            f"  Last 12mo: {a.actions_summary.upgrades} upgrades, "
            f"{a.actions_summary.maintains} maintains, "
            f"{a.actions_summary.downgrades} downgrades"
        )
    else:
        # Stated, not omitted. Silence invites the model to fill the gap from training data —
        # it knows roughly what analysts said about Apple — and an invented consensus is the
        # failure this branch exists to prevent, not merely a missing sentence.
        parts.append(
            "\nAnalyst Consensus: NOT AVAILABLE — no analyst ratings or price targets. "
            "Do not estimate, infer or recall them; omit the topic."
        )

    # Institutions (13F) — the third leg of the Wall Street Consensus insight,
    # so the AI can synthesize price targets + institutions + momentum together.
    if out.holders_response and out.holders_response.hedge_funds_data:
        hf = out.holders_response.hedge_funds_data
        summ = hf.summary
        parts.append(
            f"\nInstitutions (13F, {summ.period_description}): "
            f"{_institutions_flow_text(summ.total_net_flow)}"
        )
        # The newest quarter or none: after a stock split it has no counts, and an older
        # quarter's stood here as the latest.
        latest = hf.flow_data[-1] if hf.flow_data else None
        if (latest is not None and latest.buyers_count is not None
                and latest.sellers_count is not None):
            qtr = latest.month.replace("\n", " ")
            parts.append(
                f"  Latest quarter ({qtr}): "
                f"{latest.buyers_count} added / {latest.sellers_count} trimmed"
            )
    # Nothing here names a holder, and the model read that as "no dominant shareholder" at
    # companies a parent controls (2026-12-28).
    parts.append(
        "\nOwnership: no shareholder is named in this evidence. Never say that nobody holds a "
        "large or controlling stake, and never call the ownership dispersed."
    )

    if out.insider_data_partial:
        i = out.insider_data_partial
        if i.get("unavailable"):
            # The fetch failed: zeros here would be narrated as "no insider buying".
            parts.append(
                "\nInsider Activity (12mo): UNAVAILABLE (the insider data could not be "
                "loaded) — do not describe insider buying, selling or its absence."
            )
        else:
            txns = i.get("transactions", [])
            tx_strs = [
                f"{insider_count_text(t)} ({t['shares']} sh, {t['value']})"
                for t in txns
            ]
            parts.append(
                f"\nInsider Activity (12mo): {i.get('sentiment', 'neutral')} "
                f"— " + ", ".join(tx_strs)
            )
            parts.extend(insider_prompt_notes(txns))

    if out.revenue_engine_partial.get("segments"):
        # Pre-formatted amounts. The engine's values are MILLIONS, and this header used to
        # print "Billions" beside them for every $1B+ company — the model was told iPhone
        # earned 209,586 billion. A formatted "$209.6B" leaves no unit to misread.
        # They are in the filer's REPORTING currency (`reporting_currency`): a non-USD code
        # prefixes them ("TWD 2.2T") and is named in the header, so TSM's segments never
        # read as dollars; USD or unknown keep "$" (2026-10-09).
        engine = out.revenue_engine_partial
        money = currency_code(engine.get("reporting_currency"))
        # An UNKNOWN currency (mixed codes, a failed income read, a collection cached before the
        # field existed) is never dressed as dollars beside statement lines in the filer's own
        # code (final review 2026-10-09): no symbol, and the header says it is not confirmed.
        if money is None:
            in_code = ("; amounts in the company's reporting currency, not confirmed — never "
                       "assume US dollars")
        elif money != "USD":
            in_code = f"; amounts in {money}, not converted"
        else:
            in_code = ""

        def _seg_money(v: float) -> str:
            return _format_money_compact(v, money, unknown_prefix="")

        parts.append(
            f"\nRevenue Segments ({engine.get('period') or 'latest fiscal year'}{in_code}):")
        for seg in engine["segments"][:6]:
            prior = seg.get("previous_revenue") or 0.0
            parts.append(
                f"  {seg['name']}: {_seg_money(seg['current_revenue'] * 1e6)} "
                f"(prior year: "
                f"{_seg_money(prior * 1e6) if prior > 0 else 'n/a'})"
            )
        if engine.get("total_revenue") and engine.get("gross_reported_revenue"):
            parts.append(
                f"  Segment revenue, after interest paid out: "
                f"{_seg_money(engine['total_revenue'] * 1e6)}"
            )
            parts.append(
                f"  Reported revenue, including that interest: "
                f"{_seg_money(engine['gross_reported_revenue'] * 1e6)}"
            )
        elif engine.get("total_revenue"):
            parts.append(f"  Total revenue: {_seg_money(engine['total_revenue'] * 1e6)}")
        if engine.get("intersegment_eliminations"):
            parts.append(
                "  Intersegment eliminations: "
                f"-{_seg_money(engine['intersegment_eliminations'] * 1e6)} "
                "(segments are reported gross; their shares of revenue add to more than 100%)"
            )

    if out.news:
        parts.append("\nRecent News:")
        for a in out.news[:5]:
            title = a.get("title", "")
            date = (a.get("publishedDate", "") or "")[:10]
            if title:
                parts.append(f"  [{date}] {title[:120]}")

    # Earnings-call transcript excerpt for TAM extraction (PR 3) and
    # guidance extraction (PR 6 — landing later). We send the *first
    # 2K chars* (prepared remarks where executives front-load the
    # company's TAM/market-size story) plus *every paragraph that
    # contains a TAM keyword* up to 3K more chars. That gives the AI
    # the high-signal portion of the call without inflating the prompt
    # with the Q&A section, which is rarely where a clean TAM lives.
    if out.transcript:
        excerpt = _extract_tam_relevant_excerpt(out.transcript)
        if excerpt:
            parts.append("\n\nEARNINGS-CALL TRANSCRIPT EXCERPT (verbatim — use only quoted figures):")
            parts.append(excerpt)

    # Card values block — the EXACT numbers iOS renders for the four
    # Fundamentals & Growth cards. The Insight narrative must cite these
    # rather than the raw FMP-derived values above, because two parallel
    # computation paths (snapshot service vs. data collector) can produce
    # subtly different numbers (e.g. Altman Z manufacturing-formula vs.
    # universal). When the AI sees both, it cherry-picks; pinning it to
    # the card values eliminates the contradiction.
    card_block = _format_snapshot_card_values(out)
    if card_block:
        parts.append(card_block)

    return "\n".join(parts)


# What twelve months (or what day) a card's figures cover, for the model only. Growth says its
# own period in the header. Placed after the colon: "Profitability (4/5): [...]".
_CARD_PERIOD_NOTE = {
    "Profitability": "trailing twelve months",
    "Valuation": "trailing twelve months",
    "Financial Health": "latest balance sheet unless a row says otherwise",
}
# On the row, never in the note above: a bank's card has no interest-coverage row, and the
# model is not told about a figure the report withholds.
_HEALTH_INCOME_ROW_PERIOD = {
    "interest_coverage": "trailing twelve months",
    "altman_z": "latest balance sheet with trailing-twelve-month income",
}
_MARGIN_METRIC_KEYS = frozenset({"gross_margin", "operating_margin", "net_margin"})


def _row_period_note(title: str, metric: Any) -> Optional[str]:
    """The period of a row that differs from its card's note, or None.

    Valuation names it (`period_label`, "FY2026"). Profitability's fiscal-year margin
    fallback is the one margin shown with a figure but no score (`profitability_snapshot_
    service`: "shown, but neither compared nor scored")."""
    if not any(ch.isdigit() for ch in str(getattr(metric, "value", None) or "")):
        return None
    key = getattr(metric, "metric_key", None)
    if title == "Financial Health":
        return _HEALTH_INCOME_ROW_PERIOD.get(key) if isinstance(key, str) else None
    closed: Optional[str] = None
    if title == "Valuation":
        label = getattr(metric, "period_label", None)
        closed = label.strip() if isinstance(label, str) and label.strip() else None
    elif (
        title == "Profitability" and key in _MARGIN_METRIC_KEYS
        and getattr(metric, "score", None) is None
    ):
        closed = "latest full fiscal year"
    return f"{closed} figure, not trailing twelve months" if closed else None


def _format_snapshot_card_values(out: "CollectedTickerData") -> str:
    """Render the four Fundamentals & Growth cards as a single ground-truth
    block. Returns '' when no snapshot succeeded so we don't waste tokens
    on an empty header."""
    snaps = [
        ("Profitability", out.snap_profitability),
        ("Growth", out.snap_growth),
        ("Valuation", out.snap_valuation),
        ("Financial Health", out.snap_health),
    ]
    # The metric names: peer-worded, plus the model-only renames — ONE helper with the thesis
    # digest, so the two report-model surfaces can never word a metric apart. Lazy import:
    # narrative_prompts is heavy (the Gemini client, persona_config) and every lazy importer
    # of this module (ticker_data_cache, widget_movers_service) would load it too.
    from app.services.agents.narrative_prompts import report_model_metric_name

    excluded_rows = _score_excluded(out)
    rendered: List[str] = []
    for title, snap in snaps:
        if snap is None or not snap.metrics:
            continue
        rating = int(snap.rating or 0)
        # 0 = not rated (no peer comparison), never "0 out of 5" to the model.
        rated = f"{rating}/5" if rating > 0 else "unrated"
        # The Growth rows are annual on purpose; the other cards are TTM.
        period = ", latest full fiscal year" if title == "Growth" else ""
        note = _CARD_PERIOD_NOTE.get(title)
        rendered.append(f"\n{title} ({rated}{period}):" + (f" [{note}]" if note else ""))
        for m in snap.metrics:
            if excluded_rows and getattr(m, "metric_key", None) == DEBT_TO_EQUITY:
                continue
            # The wire name says "sector avg" / "vs sector" for every median (shipped iOS
            # strips the suffix by that word); `peer_level` names whose median it is. The
            # 1.1 card calls an industry median "industry avg", so the model must too, or
            # the frozen narrative says "sector average" beside it (2026-10-08). The same
            # helper applies the model-only renames ("Insider Ownership" is 100 − free float:
            # `narrative_prompts.REPORT_INSIDER_OWNERSHIP_LABEL`); the wire label is untouched.
            row_note = _row_period_note(title, m)
            rendered.append(
                f"  {report_model_metric_name(m)}: {m.value}"
                + (f" ({row_note})" if row_note else "")
            )
    if not rendered:
        return ""
    header = (
        "\n\n========== CARD VALUES (AS DISPLAYED TO USER) ==========\n"
        "These are the exact values the user sees on the Fundamentals & Growth\n"
        "cards. The Insight narrative MUST cite numbers from this block — never\n"
        "invent a different value for a metric listed here."
    )
    footer = (
        "\n========================================================"
    )
    return header + "".join(rendered) + footer


_TAM_KEYWORDS = (
    "addressable market",
    "total addressable market",
    "tam",
    "sam",  # serviceable addressable market
    "market opportunity",
    "market size",
    "billion-dollar market",
    "billion market",
    "trillion market",
    "industry size",
    "market is estimated",
    "market is projected",
)


def _extract_tam_relevant_excerpt(transcript: str, head_chars: int = 2000) -> str:
    """Build a compact transcript excerpt focused on TAM-relevant content.

    Returns the first ``head_chars`` characters (prepared remarks) plus
    every paragraph that contains a TAM keyword (so the Q&A section's
    market-size signal isn't lost), capped at ~5K chars total. This is
    a heuristic snippet — strict prompt rules in Stage A guard against
    fabrication when no real TAM appears.
    """
    if not transcript:
        return ""
    text = transcript.strip()
    head = text[:head_chars]

    # Pull paragraphs containing TAM keywords from the rest of the call.
    rest = text[head_chars:]
    paragraphs = rest.split("\n")
    extra_chunks: List[str] = []
    extra_budget = 3000
    spent = 0
    lower = lambda s: s.lower()
    for para in paragraphs:
        if spent >= extra_budget:
            break
        ll = lower(para)
        if any(kw in ll for kw in _TAM_KEYWORDS):
            chunk = para.strip()
            if not chunk:
                continue
            extra_chunks.append(chunk)
            spent += len(chunk) + 1

    body = head
    if extra_chunks:
        body += "\n\n[TAM-mention paragraphs from later in the call]\n" + "\n\n".join(extra_chunks)
    return body[:5000]


def _fmt_money_or_na(v: Any) -> str:
    """`$123.45`, or `"N/A"` for anything that is not a real finite number.

    Non-finite is rejected as well as None: FMP emits NaN/Inf for thin symbols, and
    `f"{float('nan'):.2f}"` renders the string "nan" into the prompt, which reads to the model
    as a value rather than as an absence.
    """
    if v is None or isinstance(v, bool):
        return "N/A"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "N/A"
    return f"${f:.2f}" if math.isfinite(f) else "N/A"


def _fmt_or_na(v: Any) -> str:
    if v is None:
        return "N/A"
    if isinstance(v, float):
        return f"{v:.2f}"
    return str(v)


def _fmt_pct_or_na(v: Any) -> str:
    if v is None:
        return "N/A"
    return f"{float(v):.1f}%"


def _fmt_currency_or_na(v: Any) -> str:
    if v is None:
        return "N/A"
    return f"${float(v):.2f}"
