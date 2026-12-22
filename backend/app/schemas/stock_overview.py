"""
Stock Overview schemas — response models for GET /stocks/{ticker}/overview.

Reuses shared models from etf.py (KeyStatisticItem, etc.) and adds
stock-specific snapshot / sector / profile models.
"""

from datetime import datetime, timezone

from pydantic import BaseModel

from app.schemas.dcf_fair_value import DcfFairValueResponse
from typing import Any, Dict, Literal, Optional, List

from app.schemas.etf import (
    KeyStatisticItem,
    KeyStatisticsGroupResponse,
    PerformancePeriodResponse,
    MarketStatusResponse,
    BenchmarkSummaryResponse,
    RelatedTickerResponse,
)


class SnapshotMetricResponse(BaseModel):
    name: str
    value: str
    # Optional scoring exposure for the deterministic card-verdict generator
    # (card_verdict.generate_card_verdict). `metric_key` is the canonical key
    # ("gross_margin", "pe", "altman_z", …); `score` is the 1-5 sector-relative
    # score (None = informational / unscored). Backward-compatible: absent on the
    # Financials-tab decoder and on legacy cached snapshots.
    metric_key: Optional[str] = None
    score: Optional[int] = None
    # "industry" | "sector": the peer group whose median `name` prints (2026-10-07). The
    # name keeps the literal words "sector avg" / "vs sector" whatever the level, because
    # shipped iOS builds strip the suffix with \s*\([^)]*sector[^)]*\); a build that knows
    # this field swaps in the industry wording when it says "industry". None whenever the
    # name prints no peer median. Optional and additive: older builds ignore it.
    peer_level: Optional[str] = None
    # The row's own comparison as NUMBERS (2026-11-13), for the report drill-down's
    # "Current" legend line, which must match the card's verdict to the digit. Both are in
    # DISPLAY units: a multiple as is, a percent row in percentage points (Earnings Yield
    # 5.49, not 0.0549). `numeric_value` is the number `name`'s "N.NNx" ratio divides (or,
    # where the label withholds a ratio that would print "0.00x", the number the row prints:
    # a "0.02%" yield) — None whenever the row prints no comparable number ("—", "Neg.",
    # "N/A", "N/M", "below 0.01%"). `peer_median` is the exact (unrounded) median `name` prints — None exactly
    # when `name` prints none. `peer_level` set implies `peer_median` set, never the reverse
    # (a median whose cell carries no known level still prints). Optional and additive: the
    # Financials-tab decoder and legacy cached rows have neither.
    # Growth rows (2026-11-13, owner decision "Name the periods") print no median in `name`:
    # there `numeric_value` is the newest annual YoY the row prints, unrounded, and
    # `peer_median` the SAME fiscal year's peer YoY the score was judged against — None while
    # that year is not reported (or the company has no peer group).
    numeric_value: Optional[float] = None
    peer_median: Optional[float] = None
    # The DISPLAY label of the CLOSED period the row's figure covers ("FY2026"), 2026-11-13.
    # Growth sets it on rows with a value (the newest fiscal year's YoY, never "now"). The
    # Price card sets it on a P/FCF or EV/EBITDA row shown on a LAST-FISCAL-YEAR basis (owner
    # decision "Fallback TTM labels"): that row's name still prints its median and keeps its
    # `peer_level`, but carries no `numeric_value` / `peer_median` — the one exception to the
    # rules above — so no "Current (TTM)" line is built from it. None on a TTM / current
    # row. Optional and additive: the Financials-tab decoder and legacy cached rows have none.
    period_label: Optional[str] = None


# Wire format of `SnapshotItemResponse.computed_at`: ISO-8601 UTC to the second with a
# literal "Z" (what iOS's ISO8601DateFormatter parses by default).
SNAPSHOT_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def snapshot_build_time(now: Optional[datetime] = None) -> str:
    """`computed_at` for a snapshot built at ``now`` (default: this instant). A naive
    ``now`` is taken as UTC."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime(SNAPSHOT_TIME_FORMAT)


def with_cached_build_time(json_data: Dict[str, Any], cached_at: datetime) -> Dict[str, Any]:
    """Give a `snapshot_cache` row written before `computed_at` existed a build time.

    Such a row has no ``computed_at`` KEY at all; its build time is the row's own
    ``cached_at`` (each service upserts right after the build). A row that carries the key
    keeps its stored value — a cached card shows when it was BUILT, never when it was
    read. Mutates and returns ``json_data`` (callers pass their own copy of the row)."""
    if "computed_at" not in json_data:
        json_data["computed_at"] = snapshot_build_time(cached_at)
    return json_data


class DcfEstimateResponse(BaseModel):
    """FMP's discounted-cash-flow value for the Analysis tab's Valuation Meter.

    An INTRINSIC-VALUE estimate as of `as_of` — the present value of FMP's projected
    free cash flows at a generic cost of capital — never a price forecast. It is a
    mechanical single-stage model on trailing cash flow, so it reads far below price on
    fast growers (AAPL 135.83 vs 332.41, TER 43.73 vs 341.15 on 2026-09-17); iOS shows it
    as a labelled model value with a caveat past ±50%, and computes the gap against the
    LIVE header price (the snapshot is cached 24h, so no gap is sent on the wire).

    `status`: "ok" (value present), "negative_cash_flow" (FMP's model is ≤ 0 — a
    loss-maker like PLUG; no value is sent and iOS explains why). A missing model is
    simply an absent `dcf` on the snapshot.
    """
    status: str = "ok"
    value: Optional[float] = None
    as_of: Optional[str] = None


class SnapshotItemResponse(BaseModel):
    category: str          # "Profitability", "Growth", "Price", "Financial Health", "Insiders & Ownership"
    rating: int            # 0 = unavailable, 1-5 mapping to Swift SnapshotRatingLevel
    metrics: List[SnapshotMetricResponse]
    full_report_available: bool = True
    # Continuous pre-round composite (1.0–5.0) — the persona scorer maps this to a
    # 0-10 factor so the card's industry-relative score drives the final per-persona
    # score. Optional/back-compat: None on legacy cached snapshots; iOS ignores it.
    weighted_score: Optional[float] = None
    # Only the "Price" (valuation) snapshot fills this; Optional on the wire and in Swift
    # (shipped builds and the other four snapshot categories never carry it).
    dcf: Optional[DcfEstimateResponse] = None
    # The Caydex Fair Value Estimate (model dcf-v2, documents/research/dcf-methodology-v2.md).
    # Filled only when settings.DCF_ENABLED, and then `dcf` (FMP's model) is None: shipped
    # builds label `dcf` "FMP discounted-cash-flow model", so our value must never travel in
    # that slot. Optional end to end: builds predating it ignore the key.
    caydex_estimate: Optional[DcfFairValueResponse] = None
    # True when, while settings.DCF_ENABLED, the estimate's inputs could not be fetched for
    # this serve (`DcfInputsUnavailableError`: FRED or an FMP leg down) — `caydex_estimate` is
    # then None and iOS says "temporarily unavailable" instead of drawing no row at all (the
    # 2026-10-21 FRED outage blanked it everywhere). None otherwise, never False: a refusal
    # travels in `caydex_estimate`, and an odd ticker is not an outage. Set at SERVE time only
    # and never stored in `snapshot_cache` (valuation_snapshot_service). Optional end to end.
    caydex_estimate_unavailable: Optional[bool] = None
    # The plan gate (owner decision 2026-10-25: the estimate on the Analysis tab is Pro and
    # Max only). True when the caller's plan does not include the estimate AND the card held a
    # real (status "ok") estimate — a refusal, no estimate or "temporarily unavailable" passes
    # through unlocked ("Lock only real estimates", owner 2026-10-25). `caydex_estimate`
    # and `caydex_estimate_unavailable` are then None and iOS draws its lock card, which
    # names `caydex_estimate_tier_required` ("pro"). Set at the /overview ROUTE only
    # (`valuation_snapshot_service.redact_caydex_estimate`), on a per-request copy; None on
    # every other path (reports, Cay AI chat and the caches never carry it). Additive and
    # Optional, so shipped builds ignore both keys and simply show a free account no row.
    caydex_estimate_locked: Optional[bool] = None
    caydex_estimate_tier_required: Optional[str] = None
    # When this card's DATA was built (ISO-8601 UTC "…Z"), 2026-10-07. A cached card keeps
    # its stamp on every tier — the Snapshots header used to print today's date over a card
    # up to 24 h old. Since 2026-12-21 (Overview deep check) Financial Health, Growth and
    # Insiders & Ownership copy an upstream build and carry ITS `as_of`
    # (`app.utils.snapshot_stamp.snapshot_data_time`; a future or unreadable stamp → now);
    # Profitability, Valuation and the fallback cards carry their own build time
    # (`snapshot_build_time`). None only on a card built by a path that does not stamp it;
    # iOS then shows no date. Optional and additive.
    computed_at: Optional[str] = None


class SectorIndustryResponse(BaseModel):
    sector: str
    industry: str
    sector_performance: float
    industry_rank: str
    # False when no sector row matched (the group had < 5 members, or the profile's
    # sector name does not normalise to the screener's). `sector_performance` is then
    # the 0.0 wire placeholder, NOT a flat day — shipped builds decode a plain Double,
    # so the float cannot become Optional; this is the `pe_known` pattern. iOS renders
    # "—" when False. Defaults True so older cached snapshots keep their meaning.
    sector_performance_known: bool = True


class CompanyProfileResponse(BaseModel):
    description: str
    ceo: str
    founded: str
    employees: int
    headquarters: str
    website: str
    sector: str = "N/A"
    industry: str = "N/A"
    sector_performance: float = 0.0
    # Twin of `SectorIndustryResponse.sector_performance_known` (same value, same flag).
    sector_performance_known: bool = True


class StockOverviewCoreResponse(BaseModel):
    """Fast subset for GET /stocks/{ticker}/overview/core — price + chart + name.

    Served for the instant first paint of the stock detail Overview tab: the
    client renders the price header + chart from this the moment it arrives, then
    the full /overview call (fired in parallel) supersedes it with every section.
    Field names/types mirror StockOverviewResponse exactly so iOS reuses its
    chart-point decode. See stock_overview_service.get_overview_core.
    """
    symbol: str
    company_name: str
    current_price: float
    price_change: float
    price_change_percent: float
    # False when neither the quote nor the profile carried a day change — FMP
    # `/stable/profile` legitimately answers `change: null` for a halted/OTC listing,
    # and the quote leg can fail while the profile lands. `price_change` /
    # `price_change_percent` are then the 0.0 wire placeholder, NOT a flat day: shipped
    # builds decode a plain Double, so the floats cannot become Optional (the `pe_known`
    # / `sector_performance_known` pattern). The equity screen was the FIFTH asset class
    # and the only one without this flag — it painted "▲ +0.00 (+0.00%)" in green with
    # a bullish flash. iOS renders "—" when False. Defaults True so older cached
    # payloads keep their meaning.
    change_known: bool = True
    market_status: MarketStatusResponse
    chart_data: List[Dict[str, Any]]
    # The "Delisted" label (`app/schemas/listing_status.py`): all four set together for a
    # CONFIRMED delisting (`listing_status_service`), else all None — trading or unknown.
    # Appended last and Optional, so shipped builds ignore them. `current_price` is then the
    # LAST close, `change_known` is False and `market_status` is still the clock's.
    listing_status: Optional[Literal["delisted"]] = None
    delisted_date: Optional[str] = None       # "YYYY-MM-DD", FMP's date (US Eastern calendar)
    delisted_exchange: Optional[str] = None   # "NASDAQ"; None when FMP's row names none
    last_trade_date: Optional[str] = None     # "YYYY-MM-DD", newest session with volume > 0


class StockOverviewResponse(BaseModel):
    """Top-level response for GET /stocks/{ticker}/overview."""
    symbol: str
    company_name: str
    current_price: float
    price_change: float
    price_change_percent: float
    # Twin of `StockOverviewCoreResponse.change_known` — same rule, same source list.
    change_known: bool = True
    market_status: MarketStatusResponse
    chart_data: List[Dict[str, Any]]
    key_statistics: List[KeyStatisticItem]
    key_statistics_groups: List[KeyStatisticsGroupResponse]
    performance_periods: List[PerformancePeriodResponse]
    snapshots: List[SnapshotItemResponse]
    sector_industry: SectorIndustryResponse
    company_profile: CompanyProfileResponse
    related_tickers: List[RelatedTickerResponse]
    benchmark_summary: Optional[BenchmarkSummaryResponse] = None
    # Sections this build could not fill (2026-12-03), from a closed set: profitability,
    # growth, valuation, health, ownership (a snapshot leg that raised, or whose card its own
    # service refused to persist: a degraded build, a stale-served holders row), fundamentals
    # (a bundle with a failed essential slice), fair_value_estimate (the estimate's inputs
    # were unavailable), short_interest (still loading past the wait). A non-empty list means "do not cache":
    # the server skips its 120 s tier and iOS skips its overview cache and device snapshot.
    # None on a complete build. Optional and additive: shipped builds ignore it.
    incomplete_sections: Optional[List[str]] = None
    # Twins of `StockOverviewCoreResponse`'s four listing fields — same rule, read from the
    # FRESH quote only (never the bundle profile).
    listing_status: Optional[Literal["delisted"]] = None
    delisted_date: Optional[str] = None
    delisted_exchange: Optional[str] = None
    last_trade_date: Optional[str] = None
