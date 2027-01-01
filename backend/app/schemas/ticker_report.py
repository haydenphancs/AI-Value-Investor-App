"""
Ticker Report Schemas — comprehensive Pydantic models for the full
TickerReportView screen.

Maps 1:1 to Swift TickerReportData + all nested structs.
Backend sends snake_case; Swift DTOs use explicit CodingKeys.
"""

from pydantic import BaseModel, Field

from app.schemas.dcf_fair_value import DcfFairValueResponse
from typing import Any, Dict, Literal, Optional, List

from app.schemas.growth import GrowthResponse
from app.schemas.profit_power import ProfitPowerResponse

from app.schemas.holders import (
    SmartMoneyDataSchema,
    CongressActivitySchema,
    InsiderActivitiesDataSchema,
)
from app.schemas.signal_of_confidence import SignalOfConfidenceDataPointSchema


# ── Atomic Sub-Models ──────────────────────────────────────────────────────────


class ExecutiveSummaryBulletResponse(BaseModel):
    category: str
    text: str
    sentiment: str  # "positive" | "neutral" | "negative"


# ── Core Thesis ────────────────────────────────────────────────────────────────


class CoreThesisResponse(BaseModel):
    bull_case: List[str]
    bear_case: List[str]


# ── Deep Dive: Fundamentals ───────────────────────────────────────────────────


class MetricHistoryPointResponse(BaseModel):
    """One point in a fundamentals metric's time series (oldest→newest)."""
    period: str               # "2024" (annual) or "Q1 '24" (quarterly)
    value: Optional[float] = None  # None = no datapoint for that period


class DeepDiveMetricResponse(BaseModel):
    label: str
    value: str
    trend: Optional[str] = None  # "up" | "down" | "flat" | null
    # ── Tap-to-expand history (optional; baked at report generation) ──
    # When present, iOS makes the parent card tappable and charts this
    # metric's 5–10y trend. All optional so legacy reports (and older app
    # versions) decode unchanged — a metric without history is simply not
    # charted. `history_key` is a stable id; `history_unit` ∈
    # {"percent","x","score"} tells iOS how to format the axis/values.
    history_key: Optional[str] = None
    history_unit: Optional[str] = None
    annual_history: Optional[List[MetricHistoryPointResponse]] = None
    quarterly_history: Optional[List[MetricHistoryPointResponse]] = None
    # Sector-average series (the "*" metrics only), aligned to the same period
    # labels as annual_history/quarterly_history so iOS overlays a sector line.
    sector_annual_history: Optional[List[MetricHistoryPointResponse]] = None
    sector_quarterly_history: Optional[List[MetricHistoryPointResponse]] = None
    # The peer group each line above is drawn from ("industry" | "sector"). A metric's
    # line is ONE population (2026-10-07, `get_benchmark_series`) and can be a different
    # group from the card-wide `peer_group_level`, so the drill-down legend reads these
    # first. Optional: older reports and app builds ignore them.
    sector_annual_level: Optional[str] = None
    sector_quarterly_level: Optional[str] = None
    # Whose median the "sector avg" in `label` is ("industry" | "sector"; the wire label
    # keeps the word "sector" for shipped iOS builds). Lets the report's model prompts name
    # an industry median as the industry's (2026-10-08), and is the peer word of the
    # drill-down's "Current" legend line (iOS 1.03 build 15+; older builds ignore it).
    peer_level: Optional[str] = None
    # The card row's OWN comparison, as numbers (owner decision 2026-11-13): the drill-down
    # legend's second line, "Current (TTM) 18.21x · Industry 29.32x · 0.62× vs industry",
    # coloured by `current_score` exactly as the card judged the row. Display units (a
    # percent row in percentage points). `current_value` is None where the row prints no
    # comparable number ("—", "Neg.", "N/A", "N/M"); `current_peer_median` is the median the
    # row was judged against (the one `label` prints; a Growth row's name prints none, so it
    # is the same fiscal year's peer YoY, None while that year is not reported). `current_score`
    # is the row's own score whenever either number is present (Earnings Yield: the P/E
    # row's, and only beside a median); None = unscored, drawn neutral. Present only on a
    # charted row (one with history). Optional and additive: legacy reports and older app
    # builds decode unchanged — a report without them shows the period line only.
    current_value: Optional[float] = None
    current_peer_median: Optional[float] = None
    current_score: Optional[int] = None
    # The CLOSED period `current_value` covers, as displayed ("FY2026"), when it is not "now"
    # (Growth owner decision 2026-11-13, "Name the periods": the Growth sheet never says
    # "Current"), or the fiscal year a Price row shown on a LAST-FISCAL-YEAR basis divides by
    # (a P/FCF or EV/EBITDA reconstruction; that row has no `current_value`, and the sheet
    # names the year instead of "TTM"). None on a TTM / current row (Valuation, Health),
    # which keeps its "Current (TTM)" wording. Optional and additive.
    current_period: Optional[str] = None


class DeepDiveMetricCardResponse(BaseModel):
    title: str
    star_rating: int
    metrics: List[DeepDiveMetricResponse]
    quality_label: str
    # Sentiment of `quality_label` ("positive" | "negative" | "neutral"),
    # derived server-side. iOS colors the card footer by this so a negative
    # takeaway reads red even when the star_rating (mirrored from the
    # Financials tab) is high. Defaulted for reports cached before this field.
    quality_sentiment: str = "neutral"
    # Peer group the card's "vs ___ average" comparisons use: "industry" (the
    # company's industry peers) or "sector" (sector fallback / undersampled
    # industry). Drives the "* Compared to its industry/sector average" footnote
    # and the drill-down legend wording. Optional → reports cached before this
    # field decode as nil and keep the "sector" wording.
    peer_group_level: Optional[str] = None


class OverallAssessmentResponse(BaseModel):
    text: str
    average_rating: float
    strong_count: int
    weak_count: int


# ── Deep Dive: Revenue Forecast ───────────────────────────────────────────────


class RevenueProjectionResponse(BaseModel):
    period: str
    revenue: float
    revenue_label: str
    # YoY % vs the prior year. None for the earliest year when no anchor
    # is available (FMP returned fewer than 4 estimates). iOS hides the
    # % label on that bar/dot when null.
    revenue_yoy_pct: Optional[float] = None
    eps: float
    eps_label: str
    eps_yoy_pct: Optional[float] = None
    # Analyst coverage behind a FORECAST year (FMP numAnalysts*). None on
    # historical actual rows and older cached reports. Shown per-column in the
    # Earnings Timeline tap-to-inspect popup.
    revenue_analyst_count: Optional[int] = None
    eps_analyst_count: Optional[int] = None
    is_forecast: bool
    # Earnings Timeline (`annual_timeline`) rows only — None on `projections` and on
    # reports generated before these existed (iOS decodes both as Optional).
    # `period_end`: the fiscal period's END date ("yyyy-MM-dd"). `period` is the FISCAL
    # year, which is not the calendar year for an off-calendar filer (NVDA's "2025" runs
    # Feb 2024 – Jan 2025), so the price overlay places each close by period window.
    period_end: Optional[str] = None
    # "consensus" (analyst `epsAvg`, adjusted for most filers) on forecast years. On actual
    # years "adjusted" (since 2026-11-14: the four quarterly earnings-feed actuals summed, the
    # consensus's own basis, so the first forecast year's EPS YoY is measured) or "gaap"
    # (reported `epsDiluted`, when no adjusted history passes its checks; that first forecast
    # year's EPS YoY is then None because it would compare the two bases).
    eps_basis: Optional[str] = None
    # The reported GAAP EPS label ("$5.83") on an "adjusted" actual year whose adjusted and
    # GAAP figures differ by more than max(2%, $0.03); None otherwise (a GAAP-only reporter
    # such as Apple has none). iOS does not display it: its presence labels the line "Adj. EPS".
    eps_gaap_label: Optional[str] = None


class EarningsTrackRecordPointResponse(BaseModel):
    period: str  # e.g. "Q1 '24"
    surprise_percent: float  # signed beat (+) / miss (−) vs estimate, %
    # Kept for shipped builds: True only for a beat. A MET quarter is False here and
    # "met" in `result`, which the current build reads.
    beat: bool
    # "beat" | "miss" | "met" from the raw actual vs estimate (the Financials tab's rule).
    # None on reports generated before the field existed — iOS then falls back to `beat`.
    # Declared here because the model's default extra="ignore" would drop it otherwise.
    result: Optional[Literal["beat", "miss", "met"]] = None


class TimelinePricePointResponse(BaseModel):
    """One monthly close for the Earnings Timeline price overlay."""

    date: str  # "yyyy-MM-dd"
    price: float


class RevenueForecastResponse(BaseModel):
    # The growth rates the report PRINTS (insight, PDF, report chat), measured over the
    # bars the Future Forecast chart draws; 0.0 = not measurable. Not the scored rates.
    cagr: float
    eps_growth: float
    # Which fiscal years each rate spans ("FY2025–FY2030E": reported → consensus;
    # "FY2026E–FY2030E": consensus only). None on older reports and on the fallback to
    # the scored rate. Backend-only: iOS does not decode it.
    cagr_span: Optional[str] = None
    eps_growth_span: Optional[str] = None
    # "raised" | "maintained" | "lowered" — a READ of the latest earnings-call
    # transcript — or "unknown" when no transcript was available to read (the
    # transcripts package is off the Order Form, so that is every report today).
    # Stays a plain str: iOS decodes it as a required String, and the new build
    # hides the badge on anything but the three read values.
    management_guidance: str
    projections: List[RevenueProjectionResponse]
    # ONE continuous yearly series (historical actuals is_forecast=False → ALL
    # forward estimates is_forecast=True, gapless) for the "Earnings Timeline"
    # sheet. Independent of the curated `projections` window above; the client
    # uses this directly. Empty on older cached reports / when no data.
    annual_timeline: List[RevenueProjectionResponse] = Field(default_factory=list)
    # Monthly close series spanning the timeline's ACTUAL years, for the Earnings
    # Timeline PRICE overlay. EMBEDDED at generation so the report stays frozen
    # point-in-time — the panel no longer fetches /earnings live (that showed
    # TODAY's prices on an old report). Empty on older cached reports / no data.
    timeline_prices: List[TimelinePricePointResponse] = Field(default_factory=list)
    # Number of analysts behind the nearest forecast year (FMP numAnalysts*),
    # shown as forecast attribution. None when unavailable / older reports.
    forecast_analyst_count: Optional[int] = None
    guidance_quote: Optional[str] = None
    # Attribution metadata for the quote — only populated when the AI
    # extracted a verbatim quote from the earnings-call transcript.
    # `guidance_speaker`: one of "CFO" | "CEO" | "IR" or null.
    # `guidance_period`: the period the quote covers, e.g. "Q4 2025" |
    # "FY 2026" | null when the speaker didn't tag a period.
    guidance_speaker: Optional[str] = None
    guidance_period: Optional[str] = None
    # Stage-B narrative: the "why" behind the forward trajectory (what drives
    # the projected revenue/EPS growth + what the guidance stance signals).
    # Written by `_revenue_forecast_insight_prompt`; None on the fallback path.
    insight: Optional[str] = None
    # Earnings beat/miss track record — last ~6 reported quarters vs estimate.
    # Empty list + None summary on older cached reports / no earnings data.
    earnings_track_record: List[EarningsTrackRecordPointResponse] = []
    # e.g. "Beat 6 of 8" — a met quarter counts in the 8, not the 6, and adds " · 1 met".
    beat_summary: Optional[str] = None


# ── Deep Dive: Insider & Management ───────────────────────────────────────────


class InsiderTransactionResponse(BaseModel):
    type: str  # "Buys" | "Sells"
    # Trades: one person, one trade day, one direction. A report built before 2026-12-28
    # counted the price lines of the filings ("67 insider sales" were 10 sales by 4 people).
    count: int
    shares: str
    value: str
    # How many different people those trades are by. None when a filing names nobody, and on
    # every report built before 2026-12-28.
    people: Optional[int] = None


class CapitalAllocationResponse(BaseModel):
    # Shareholder-return discipline, reused from the Signal of Confidence
    # service (same numbers as the Financials tab). Shown in Insider &
    # Management; also feeds the 9th persona-scoring dimension.
    buyback_status: str   # Diluting / Diluting (Mild) / Low / Moderate / High / Very High
    dividend_status: str  # Low / Fair / High / Very High
    dividend_yield: float
    buyback_yield: float
    total_yield: float
    share_count_change: float  # % (negative = shrinking via buybacks)
    # False when fewer than two quarters report a share count: `share_count_change` is
    # then a placeholder 0.0 (non-Optional on shipped iOS), never a measured "flat".
    # None on reports built before 2026-09-30 (iOS derives it from data_points).
    share_count_change_known: Optional[bool] = None
    # False when the amounts and the market cap could not be put in one currency: the three
    # yields are then 0.0 placeholders (non-Optional on shipped iOS) and readers print a dash.
    # None / True = measured, and every report built before 2026-12-20.
    yields_known: Optional[bool] = None
    # 2026-12-21: the ISO code the per-quarter amounts are in (the Signal of Confidence
    # response's `reporting_currency`); None when unknown or mixed — the app then labels the
    # amounts with the revenue engine's code, else "$", unless `currency_mixed` is True.
    reporting_currency: Optional[str] = None
    # 2026-12-22: the Signal of Confidence response's `currency_mixed` — True when the amounts
    # are in two currencies: the app and the PDF print them with NO currency symbol (never the
    # revenue engine's code, which is the older one) and the note "Amounts reported in two
    # currencies". None (every report built before the field) or False keeps the rule above.
    currency_mixed: Optional[bool] = None
    # 2026-12-21: the window `share_count_change` is measured over — the first and last
    # points that REPORT a share count (an estimated newest count never ends it). None when
    # the change is unknown, and on every report built before 2026-12-21.
    share_count_change_from: Optional[str] = None
    share_count_change_to: Optional[str] = None
    # Per-quarter series (same data the Financials-tab chart uses) so the
    # Insider & Management card can render a compact dilution mini-chart and
    # label the share-count window. Empty when Signal of Confidence is
    # unavailable → iOS falls back to the numbers-only card.
    data_points: List[SignalOfConfidenceDataPointSchema] = Field(default_factory=list)


class InsiderDataResponse(BaseModel):
    sentiment: str
    timeframe: str
    transactions: List[InsiderTransactionResponse]
    ownership_note: Optional[str] = None
    # Capital Allocation (buybacks + dividends). None when unavailable → hidden.
    capital_allocation: Optional[CapitalAllocationResponse] = None
    # Insider trend + specifics, reused from holders_response (same numbers as
    # the Holders tab). insider_flow = 12-mo buy/sell volume series (compact
    # chart); recent_transactions = per-trade list (top ~10; iOS shows 3 + more).
    # None when holders data is unavailable → iOS hides these blocks.
    insider_flow: Optional[SmartMoneyDataSchema] = None
    recent_transactions: Optional[InsiderActivitiesDataSchema] = None
    # True when the insider fetch FAILED for this report: the zero `transactions` are then
    # a placeholder, not "no insider trades" (iOS: "couldn't be loaded"). Absent/None on a
    # measured section. Optional on both sides, so older builds and stored reports decode.
    unavailable: Optional[bool] = None


class KeyManagerResponse(BaseModel):
    name: str
    title: str
    ownership: str
    ownership_value: str
    # 13D/13G total beneficial %, only on a `top_holders` row whose filed
    # percent agrees with its share count (or has nothing to be checked
    # against). iOS renders this as a green "43% owner" chip next to the name.
    percent_ownership: Optional[float] = None
    # Ownership % (this person's shares / shares outstanding). iOS shows
    # it for OFFICERS in the right column ("0.43% / 1.0M"); top holders use the
    # 13G chip above instead. None when shares-outstanding is unavailable.
    percent_owned: Optional[float] = None
    # True when the two figures above count every share class the person's Form 4s show, held
    # directly or not (2027-01-01). Otherwise an officer's are the directly held shares. Read by
    # report chat; iOS does not decode it.
    every_class: Optional[bool] = None


class KeyManagementResponse(BaseModel):
    # Split into two sub-sections so the UI can render them under
    # separate sub-headers. `top_holders` are individuals with a usable
    # 13D/13G filing (5%+, or tagged a 10% owner on Form 4) — capital
    # control. `officers` are sorted by canonical role rank (CEO → CFO →
    # COO → …) — operational control. One person is one row: a filing is
    # matched to an officer by NAME (a 13D/13G row's `cik` is the
    # issuer's), so a top holder never appears in `officers` too.
    top_holders: List[KeyManagerResponse] = []
    officers: List[KeyManagerResponse] = []
    ownership_insight: str


# ── Deep Dive: Price Action ───────────────────────────────────────────────────


class SourceCitationResponse(BaseModel):
    """A web-search citation backing a grounded factor (price catalyst, macro).
    Persisted for the report-detail PDF; the iOS report view ignores it."""
    title: str
    uri: str
    publisher: str


class PriceEventResponse(BaseModel):
    tag: str
    date: str
    index: int


class PriceActionResponse(BaseModel):
    prices: List[float]
    current_price: float
    event: Optional[PriceEventResponse] = None
    narrative: str
    change_pct: float
    direction: str
    window_label: str
    tag: str
    # Volatility-aware additions (optional so older cached reports decode).
    # `tier` is the user-facing label (Typical/Notable/Unusual/Extreme).
    # `z_score`, `sigma_daily_pct`, `expected_band_pct` back the sub-label
    # "Normal range: ±X% (Y% daily σ)" on iOS. The band is ONE sigma over the window, the
    # line where `tier` turns from Typical to Notable (two on a report stored before
    # 2026-12-28, corrected on read by `report_display_patches`).
    tier: Optional[str] = None
    z_score: Optional[float] = None
    sigma_daily_pct: Optional[float] = None
    expected_band_pct: Optional[float] = None
    # Web-search citations behind the grounded "Recent Price Movement" insight
    # (notable moves only). Carried for the PDF; iOS ignores the key.
    sources: Optional[List[SourceCitationResponse]] = None


# ── Deep Dive: Revenue Engine ─────────────────────────────────────────────────


class RevenueSegmentResponse(BaseModel):
    name: str
    current_revenue: float
    previous_revenue: float
    total_revenue: float


class RevenueEngineResponse(BaseModel):
    segments: List[RevenueSegmentResponse]
    # The share denominator, in millions: REPORTED revenue when the income statement has
    # it (the Financials tab's basis), else the segment sum. Every segment's
    # `total_revenue` repeats it.
    total_revenue: float
    revenue_unit: str  # the unit of every value here — always "Millions"
    period: str  # "FY 2025" (the breakdown's fiscal year), "" when unknown
    analysis_note: Optional[str] = None
    # Millions, positive: the intersegment sales a GROSS segment stack includes and
    # consolidation removes (INTC FY2025: 70.5B of segments vs 52.9B of revenue → 17.7B).
    # Set only for a gross stack; with it the shares of reported revenue add to 100%.
    # None otherwise and on older reports (iOS decodes it as Optional).
    intersegment_eliminations: Optional[float] = None
    # Millions: a lender's reported revenue, set only when `total_revenue` leaves out the
    # interest that figure includes (JPM FY2025: 178.6B of segments, 279.7B reported). The
    # analysis note says so in words. None otherwise; older builds ignore the key.
    gross_reported_revenue: Optional[float] = None
    # The ISO 4217 code the segment figures are reported in (the income statement's
    # `reportedCurrency`: "TWD" for a 20-F filer), never converted. The collector writes only
    # a 3-letter uppercase code (`_currency_code`), else None; None on older reports too.
    # Additive: iOS decodes it as an Optional and prefixes the Revenue Engine card's amounts
    # with the code instead of "$" (older builds ignore the key); report chat names it.
    reporting_currency: Optional[str] = None


# ── Deep Dive: Moat & Competition ─────────────────────────────────────────────


class MarketDynamicsResponse(BaseModel):
    """The Moat card's market-dynamics row.

    Owner decision 2026-10-22, "Measured only": the card shows the published market size at
    its OWN year and the average yearly growth over its real window — never a projection.
    The legacy fields below keep their types and meaning because shipped iOS builds (1.0 /
    1.01 / 1.1) decode `industry`, `concentration`, `current_year`, `future_year` and
    `lifecycle_phase` NON-optionally and still project `current_tam` / `future_tam` to the
    device year by `cagr_5yr`; the Optional fields after `tam_scope` carry the new meaning
    and only builds from 2026-10-22 read them.
    """
    industry: str
    # "oligopoly" | "fragmented" — REVENUE shares of the listed constituents (2026-10-22;
    # monopoly / duopoly are never emitted). "unknown" when not measured: never null, an
    # old build decodes it non-optionally (and maps the unknown string to Fragmented).
    concentration: str
    # The industry's realized average yearly growth over cagr_start_year → cagr_end_year
    # (7 years as of 2026-10 despite the name). None when no source produced one.
    cagr_5yr: Optional[float] = None
    current_tam: float
    # Legacy: the trailing rate extended 5 years (or a company quote's own target). Kept
    # > 0 whenever current_tam > 0 for builds <= 1.1, which render a 0 as "$X → $0B".
    future_tam: float
    current_year: str
    future_year: str
    lifecycle_phase: str  # "secular_growth" | "mature" | "declining" (±1%/yr dead band)
    # Verbatim sentence from the earnings transcript / company description
    # that the AI used to derive `current_tam`/`future_tam`. Empty string
    # when no source quote was found (TAM stays 0 in that case).
    tam_source_quote: Optional[str] = None
    # Short human caption identifying which source produced the TAM: "Earnings
    # call quote" for a company's own figure, else the Census / BEA source label.
    # Builds from 2026-10-22 render it under the row. None when TAM stayed at 0.
    tam_source_label: Optional[str] = None
    # Grain of the underlying data source: 'industry' | 'sector' | 'all_industry'. The
    # report shows a TAM only for 'industry' (`_apply_tam_source`); iOS renders no chip.
    source_grain: Optional[str] = None
    # Scope of the TAM figure: "us" (Census/FRED US-domestic). Set only for a MEASURED
    # industry figure — never for a company's earnings-call quote (usually global).
    tam_scope: Optional[str] = None
    # ── Measured-only fields (2026-10-22; builds from that date) ──
    tam_basis: Optional[str] = None          # "measured" | "company_quote"; None = older report / no TAM
    tam_year: Optional[int] = None           # year current_tam was measured, or stated in the quote
    tam_target_year: Optional[int] = None    # company_quote only: the quote's stated target year
    cagr_start_year: Optional[int] = None    # first year of cagr_5yr's window
    cagr_end_year: Optional[int] = None      # last year of that window (the data year)
    growth_source_label: Optional[str] = None  # source of cagr_5yr (differs from tam_source_label on a quote)
    concentration_basis: Optional[str] = None  # "revenue_share" | "market_cap" | "peer_revenue_share" (live peer fallback); None = not measured
    # ── Header, scope line and projection (owner decisions 2026-10-22, "data from today year to
    #    the next 5 year"; builds from that date). The projection is the measured Census value
    #    scaled along a pinned public-domain path (`industry_tam_projection`): only on a measured
    #    Census row whose industry's tier projects, all nine `projection_*` keys or none. The
    #    legacy fields above never carry it. The in-app card shows no source line (owner); the
    #    PDF prints `projection_source_label`. A "global_estimate" row (owner 2026-10-24,
    #    `industry_global_market`: chips, chip equipment, advertising, internet content) is the
    #    WORLDWIDE market instead — its own header and scope line, the published global path,
    #    and the card's growth column shows its rate; the legacy fields stay the US figure.
    market_size_label: Optional[str] = None   # "US industry revenue" | "US industry value added" | a global header ("Global chip market"); None → legacy header
    scope_note: Optional[str] = None          # the row's one-line scope (Census row, global row, or a company quote)
    projection_basis: Optional[str] = None    # "bls_output" | "cms_nhe" | "gdp_path" | "global_estimate"; None = not projected
    projection_year: Optional[int] = None     # the current year (US/Eastern) at report build
    projection_year_label: Optional[str] = None   # "2026e": the card prints it, marked as projected
    projection_tam: Optional[float] = None    # $B, current dollars
    projection_target_year: Optional[int] = None  # projection_year + 5
    projection_target_year_label: Optional[str] = None  # "2031e"
    projection_target_tam: Optional[float] = None  # $B, current dollars
    projection_rate_pct: Optional[float] = None    # compound %/yr between the two
    projection_source_label: Optional[str] = None  # "Projection: <source>, +4.3%/yr" (PDF only)


class MoatDimensionResponse(BaseModel):
    name: str
    score: float
    peer_score: float
    # Phase 3A — deterministic moat scoring metadata. When this pillar
    # was scored from real FMP financials + sector benchmarks, `drivers`
    # holds the per-metric breakdown (focal value, sector median, sub-
    # score) and `confidence` is "high" (≥3 metrics) or "medium" (2).
    # When the legacy Gemini Stage A dimension was used as fallback,
    # both fields are None — iOS treats absence as "no driver detail".
    drivers: Optional[List[Dict[str, Any]]] = None
    confidence: Optional[str] = None
    # Which tier produced this pillar: "deterministic" (Phase 3A — FMP
    # metrics + sector medians), "grounded" (Phase 3D — Gemini grounded
    # research with web citations; retired 2026-10-02, old reports only), or
    # "ai_legacy" (Stage A AI estimate when the deterministic tier could not
    # score it). Kept separate from `confidence` so iOS can show provenance
    # independently of strength.
    source: Optional[str] = None
    # Where `peer_score` came from (2026-10-28): "industry" (the industry's own peer
    # average), "ai_estimate" (Stage A's guess on an ai_legacy pillar) or "baseline" (the
    # 5.0 midpoint placeholder). None on reports stored before. `peer_score` itself stays a
    # non-null float — iOS decodes it as a non-optional Double.
    peer_source: Optional[str] = None


class CompetitorResponse(BaseModel):
    name: str
    ticker: str
    # 0–10 — peer's competitive threat to the focal company: 60% directness
    # rank + 40% ROIC delta vs focal, × a moat-as-durability multiplier
    # (`_relative_peer_score` in ticker_report_data_collector; see `score_basis`).
    # 5.0 is the "equal threat" anchor; ≥ 7.0 = high, ≤ 3.0 = low
    # (`_THREAT_HIGH_THRESHOLD` / `_THREAT_LOW_THRESHOLD`).
    competitive_score: float
    market_share_percent: float
    threat_level: str  # "low" | "moderate" | "high"
    # Short "competes in" label (≤ 48 chars). Set on a "direct" list: the checked competitor
    # map since 2026-12-21 (`competitor_map_service`), and the retired grounded research on
    # reports stored 2026-10-01..02. None on an industry-peer row. Declared so the direct door's
    # re-dump keeps it (undeclared keys drop).
    segment: Optional[str] = None
    # How `competitive_score` was computed: "relative" (0.6 × directness rank + 0.4 ×
    # ROIC vs the focal, × moat 0.7–1.3; 5 = neutral midpoint) or "absolute" (op margin /
    # ROE / revenue growth vs the peer's own sector median; 5 = median). None on old rows.
    score_basis: Optional[str] = None
    # Where a "direct" row came from (2026-12-21): "filing" = the company's own latest annual
    # report names it as a competitor; "knowledge" = Cay AI's own knowledge, added when the
    # report names fewer than three checked rivals. None on industry-peer rows and old reports.
    # iOS does not decode it (chat reads it).
    basis: Optional[str] = None


class MoatCompetitionResponse(BaseModel):
    market_dynamics: MarketDynamicsResponse
    dimensions: List[MoatDimensionResponse]
    durability_note: str
    competitors: List[CompetitorResponse]
    competitive_insight: str
    # The ORDER MARKER for `competitors`: "direct" = rows most direct first (the checked
    # competitor map since 2026-12-21; the retired grounded research on reports stored
    # 2026-10-01..02); "threat" = the industry-peer fallback, rows highest threat score
    # first. None on every report stored before 2026-10-01 — those rows are threat
    # ordered, so a consumer treats None as "threat" and never says "most direct" unless
    # this is exactly "direct".
    competitor_order: Optional[str] = None
    # "filing_map" | "knowledge_map" (since 2026-12-21; both with competitor_order "direct")
    # | "research" (2026-10-01..02) | "industry_peers"; None on old reports.
    competitor_source: Optional[str] = None
    # The moat scorer vintage the pillars were built with (`moat_scoring_service.
    # SCORER_VERSION`); None on reports stored before 2026-10-28.
    model_version: Optional[str] = None


# ── Deep Dive: Macro & Geopolitical ───────────────────────────────────────────


class MacroRiskFactorResponse(BaseModel):
    category: str  # "inflation" | "interest_rates" | "geopolitical" | etc
    title: str
    impact: float
    description: str
    trend: str  # "improving" | "stable" | "worsening"
    severity: str  # "low" | "elevated" | "high" | "severe" | "critical"
    # Web-search citations — present only on the web-grounded geopolitical factors of
    # reports built before that overlay was retired (2026-10-02, Google Search grounding
    # terms). No new report sets it; kept Optional so a stored report still validates.
    # iOS doesn't declare this key, so Swift Codable silently ignores it.
    sources: Optional[List[SourceCitationResponse]] = None


class MacroDataResponse(BaseModel):
    overall_threat_level: str
    headline: str
    risk_factors: List[MacroRiskFactorResponse]
    intelligence_brief: str
    last_updated: str


# ── Deep Dive: Wall Street Consensus ──────────────────────────────────────────


class StockPricePointResponse(BaseModel):
    month: str
    price: float


class SmartMoneyFlowPointResponse(BaseModel):
    month: str
    buy_volume: float
    sell_volume: float


class WallStreetConsensusResponse(BaseModel):
    rating: str  # "strong_buy" | "buy" | "hold" | "sell" | "strong_sell"
    current_price: float
    # Analyst price targets are null when FMP has no real consensus coverage.
    # We do NOT fabricate them (previously current × 0.85 / 1.0 / 1.3); iOS
    # renders an honest "no analyst targets" state instead of fake numbers.
    target_price: Optional[float] = None
    low_target: Optional[float] = None
    high_target: Optional[float] = None
    valuation_status: str
    discount_percent: float
    # False when no DCF value existed and `valuation_status` is only its default;
    # absent on reports frozen before 2026-09-19. Optional: iOS ignores it.
    dcf_measured: Optional[bool] = None
    # The Caydex Fair Value Estimate as PUBLISHED when this report was generated (reports are
    # frozen snapshots). Present only when settings.DCF_ENABLED; a refusal is carried too, so
    # the card can say why there is no number. Optional: older reports and builds ignore it.
    caydex_fair_value: Optional[DcfFairValueResponse] = None
    # Which DCF this report was BUILT with: "caydex" | "fmp" (None on older reports = "fmp").
    # Report caches treat a mismatch with settings.DCF_ENABLED as a miss (dcf_report_gate).
    dcf_source: Optional[str] = None
    # AI "Insight" — a big-picture synthesis across the whole Wall Street Consensus
    # card: analyst price targets + institutions (13F) + momentum. Written by the
    # Stage-B narrative pass. Optional/defaulted so legacy persisted reports (which
    # stored it under the old `hedge_fund_note` key) re-validate as None until
    # regenerated.
    wall_street_insight: Optional[str] = None
    # NAMING: these `hedge_fund_*` fields = FMP 13F institutional-ownership data;
    # iOS renders them in the report's "Institutions" section
    # (SmartMoneyTab.hedgeFunds = "Institutions"), not a "Hedge Funds" label.
    hedge_fund_price_data: List[StockPricePointResponse]
    hedge_fund_flow_data: List[SmartMoneyFlowPointResponse]
    # Quarterly institutional 13F flow, mirrored verbatim from the Holders
    # tab's `hedge_funds_data` so the report's Institutions chart + net-flow
    # badge match TickerDetail exactly. Optional: legacy persisted reports
    # predate this field (iOS falls back to the monthly chart above).
    hedge_fund_smart_money: Optional[SmartMoneyDataSchema] = None
    momentum_upgrades: int
    momentum_downgrades: int
    # Analyst "maintain"/reiterate count over the SAME trailing-12-month window
    # as upgrades/downgrades (see analyst_service._compute_actions_summary).
    # Defaulted so legacy persisted reports (pre-`momentum_maintains`) re-validate.
    momentum_maintains: int = 0
    # Analyst rating distribution (one most-recent grade per firm), from the SAME
    # `get_grades` source as momentum. iOS aggregates these to Buy/Hold/Sell for the
    # consensus bar. Defaulted so legacy persisted reports re-validate as 0.
    analyst_strong_buy: int = 0
    analyst_buy: int = 0
    analyst_hold: int = 0
    analyst_sell: int = 0
    analyst_strong_sell: int = 0


# ── Critical Factors ──────────────────────────────────────────────────────────


class CriticalFactorResponse(BaseModel):
    title: str
    description: str  # short SIGNAL — what's notable + why it matters
    severity: str  # "high" | "medium" | "low" — priority to watch
    # Forward-looking WATCH action: what to monitor next (Stage B). None on
    # the fallback path / older cached reports — iOS hides the Watch line.
    watch: Optional[str] = None


# ── Deep Dive: Hidden Market Signals (congress + short interest) ───────────────


class CongressSignalResponse(BaseModel):
    # Reused from holders_response → identical to the TickerDetailView Holders
    # tab. Net buyers/sellers + dollar flow over the trailing window.
    num_buyers: int
    num_sellers: int
    total_buys_in_millions: float
    total_sells_in_millions: float
    net_direction: str  # "buy" | "sell" | "balanced"
    period: str  # e.g. "Last 12 Months"
    # Individual trades (last 12 months, most-recent first) so the UI can show
    # WHO traded — same shape/objects as the Holders → Congress tab rows.
    trades: List[CongressActivitySchema] = []


class ShortInterestPointResponse(BaseModel):
    settlement_date: Optional[str] = None
    shares_short: Optional[float] = None
    days_to_cover: Optional[float] = None


class ShortInterestSignalResponse(BaseModel):
    percent_of_float: Optional[float] = None
    days_to_cover: Optional[float] = None
    shares_short: Optional[float] = None
    change_3m: Optional[float] = None  # % vs ~3 months ago
    settlement_date: Optional[str] = None
    # Up to 12 FINRA settlement-date points. Empty when only a snapshot was
    # available (Nasdaq snapshot fallback) → iOS renders no trend chart.
    history: List[ShortInterestPointResponse] = []


class HiddenMarketSignalsResponse(BaseModel):
    congress: Optional[CongressSignalResponse] = None
    short_interest: Optional[ShortInterestSignalResponse] = None
    insight: str = ""  # Stage-B one-line synthesis
    # True when the congressional feed could not be read (2026-12-20): with no `congress`
    # the trades are unknown, not zero; with `congress` present the list may be incomplete.
    # None = read fine, or a report stored before the field existed.
    congress_unavailable: Optional[bool] = None
    # True when the CALLER's plan does not include congressional trades (2026-12-21, owner:
    # "Gate it like Holders"): `congress` and `congress_unavailable` are then None — a lock
    # is not a read failure — and the iOS card shows a "Pro" lock note. Never stored: set
    # per request by `report_congress_gate.gate_report_congress` on the way out. None = not
    # locked (a paid plan, or a payload from before the gate).
    congress_locked: Optional[bool] = None
    # The plan that unlocks the block ("pro") when `congress_locked`; None otherwise.
    congress_tier_required: Optional[str] = None


# ── Full Ticker Report ────────────────────────────────────────────────────────


class TickerReportResponse(BaseModel):
    """Complete ticker report matching Swift TickerReportData."""
    symbol: str
    company_name: str
    exchange: str
    logo_url: Optional[str] = None
    live_date: str
    # ISO "yyyy-MM-dd" of the last COMPLETED market close the report's price
    # reflects. iOS formats the header label ("Previous Close · …") render-time
    # from this (so a report opened in a later year shows the year). None on
    # legacy reports that predate the field → iOS falls back to live_date.
    price_close_date: Optional[str] = None

    # Agent & Rating
    agent: str  # "buffett" | "wood" | "lynch" | "ackman" | "burry" (legacy reports: "dalio")
    quality_score: float

    # Executive Summary
    executive_summary_text: str
    executive_summary_bullets: List[ExecutiveSummaryBulletResponse]

    # Core Thesis
    core_thesis: CoreThesisResponse

    # Deep Dive: Fundamentals
    fundamental_metrics: List[DeepDiveMetricCardResponse]
    # Rich Growth chart (parity with the free TickerDetailView Growth chart):
    # absolute-value bars + YoY% + sector-average overlay, 5 metrics × A/Q.
    # Frozen into the report at generation. Optional → legacy/old-app safe.
    growth_chart: Optional[GrowthResponse] = None
    # Rich Profit Power chart (margins + per-margin sector-average overlay), frozen
    # at generation so the Profitability drill-down matches the free TickerDetailView
    # Profit Power chart. Optional → legacy/old-app safe.
    profit_power: Optional[ProfitPowerResponse] = None
    overall_assessment: OverallAssessmentResponse

    # Deep Dive: Revenue Forecast
    revenue_forecast: RevenueForecastResponse

    # Deep Dive: Insider & Management
    insider_data: InsiderDataResponse
    key_management: KeyManagementResponse

    # Deep Dive: Price Action
    price_action: PriceActionResponse

    # Deep Dive: Revenue Engine
    revenue_engine: RevenueEngineResponse

    # Deep Dive: Moat & Competition
    moat_competition: MoatCompetitionResponse

    # Deep Dive: Macro & Geopolitical
    macro_data: MacroDataResponse

    # Deep Dive: Wall Street Consensus
    wall_street_consensus: WallStreetConsensusResponse

    # Deep Dive: Hidden Market Signals (congress + short interest). None when
    # both sub-signals are absent → iOS hides the module.
    hidden_market_signals: Optional[HiddenMarketSignalsResponse] = None

    # Critical Factors
    critical_factors: List[CriticalFactorResponse]

    # Disclaimer
    disclaimer_text: str
