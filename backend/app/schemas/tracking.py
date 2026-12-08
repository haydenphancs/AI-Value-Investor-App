"""
Tracking Schemas — Pydantic models for the Tracking Assets feed.

Endpoints:
  GET  /api/v1/tracking/assets        → TrackingFeedResponse
  GET  /api/v1/tracking/holdings      → List[PortfolioHoldingResponse]
  POST /api/v1/tracking/holdings      → PortfolioHoldingResponse
  PUT  /api/v1/tracking/holdings/{t}  → PortfolioHoldingResponse
  DELETE /api/v1/tracking/holdings/{t} → message
"""

from pydantic import BaseModel, Field
from typing import List, Literal, Optional


# ── Tracked Assets Feed ─────────────────────────────────────────────


class TrackedAssetResponse(BaseModel):
    """A watchlist item enriched with real-time price data.

    ``shares`` / ``market_value`` / ``asset_type`` carry the user's portfolio
    holding info for this ticker. They're populated when the user has opted
    this ticker into Portfolio Insights via the config sheet, and ``null``
    otherwise. iOS uses them to pre-fill the config sheet inputs.
    """

    ticker: str
    company_name: str
    price: float = 0.0
    change_percent: float = 0.0
    # `price_service` hands back a PRESENT `None` when the day change is genuinely
    # unknown (no usable prior close) or the price is not a price; the floats above are
    # then 0.0 wire placeholders, NOT a flat day / a $0 stock. Shipped builds decode
    # plain Doubles, so the floats stay; these say whether they mean anything. iOS
    # renders "—" when False. Default True so cached rows keep their meaning.
    price_known: bool = True
    change_known: bool = True
    # Previous trading day's close (authoritative, from the FMP quote). The
    # sparkline's dotted baseline anchors to this; nullable for degraded rows.
    previous_close: Optional[float] = None
    sparkline_data: List[float] = Field(default_factory=list)
    # Where `sparkline_data` sits inside this asset's own trading session, as
    # fractions of the card's width. iOS draws the series between `width *
    # spark_from` and `width * spark_to` and leaves the rest blank.
    #
    # This is the series' only time axis. Without it the client spread N points
    # edge-to-edge, so a 10:15 chart was pixel-identical to a completed session
    # and read as "the market already closed" beside a live price — and it
    # contradicted the asset-detail 1D chart, which has always left the untraded
    # remainder of the day empty.
    #
    # Defaults are full width: that is exactly the pre-span behaviour, so a
    # degraded row or an older client loses nothing.
    spark_from: float = 0.0
    spark_to: float = 1.0
    logo_url: Optional[str] = None
    sector: Optional[str] = None
    country: Optional[str] = None
    market_cap: Optional[float] = None
    shares: Optional[float] = None
    market_value: Optional[float] = None
    asset_type: Optional[str] = None
    # The newest pre-market / after-hours print (`TrackingService._get_extended_prints`),
    # outside the regular session only, for rows that have an extended session (not
    # crypto, indices or licence-blocked symbols). `price` above stays the
    # regular-session price; `extended_change_percent` is the print's move FROM it.
    # `extended_session` is "pre_market" | "after_hours" (`market_hours.WIRE_STATUS_*`),
    # named by the print's own ET time. All three set together, or all None; older
    # clients ignore them.
    extended_price: Optional[float] = None
    extended_change_percent: Optional[float] = None
    extended_session: Optional[str] = None
    # The after-hours trading of the session `sparkline_data` shows, drawn GRAY after the
    # green/red line (owner, 2026-11-11). Time-scaled: once the bell has rung the card's
    # axis runs from the open to the end of after-hours (20:00 ET; 17:00 after a half-day),
    # `extended_regular_share` is the regular session's share of it (≈ 0.619) — the
    # session line shrinks into it — and the tail ends at `extended_span_to`. All three or
    # none ([] / None / None), and only beside a chip (`extended_change_percent` set).
    # Never for crypto (no extended session). Before the open the tail is still the LAST
    # session's after-hours; today's pre-market moves only the ☀ chip. `spark_from` /
    # `spark_to` keep their meaning, so older clients draw exactly what they did.
    extended_sparkline: List[float] = Field(default_factory=list)
    extended_regular_share: Optional[float] = None
    extended_span_to: Optional[float] = None
    # When the ticker was STARRED: `watchlist_items.added_at`, written once by the add and
    # never rewritten (a group reorder rewrites `portfolio_items`, not this). The Holdings
    # "Date Added" sort reads it — `portfolio_items.position` was the stored order, not a
    # date. UTC "YYYY-MM-DDTHH:MM:SS.mmmZ" (`utils.iso_dates.iso_utc_millis`: exactly three
    # fractional digits, the only shape iOS's ISO8601DateFormatter reads). None when the
    # row has none or it is unreadable; iOS sorts that as unknown, last. Older clients
    # ignore it.
    added_at: Optional[str] = None
    # The "Delisted" label (`app/schemas/listing_status.py`): all four set together for a
    # CONFIRMED delisting (`listing_status_service`), else all None — trading or unknown.
    # `price` is then the LAST close and `change_known` False. Older clients ignore them.
    listing_status: Optional[Literal["delisted"]] = None
    delisted_date: Optional[str] = None       # "YYYY-MM-DD" (US Eastern calendar)
    delisted_exchange: Optional[str] = None   # "NASDAQ"; None when FMP's row names none
    last_trade_date: Optional[str] = None     # "YYYY-MM-DD", newest session with volume > 0


class WhaleTradeItemResponse(BaseModel):
    """One ticker entry inside a rolled-up whale-trade alert."""

    ticker: str
    company_name: str
    whale_count: int
    amount: str  # e.g. "$2.4B" (13F) or "$50K – $250K" (congress range)
    raw_amount: float  # midpoint dollars — sort key + legacy re-aggregation
    # Summed STOCK Act bounds so iOS re-aggregates an honest RANGE after trimming
    # to the active portfolio. 13F: low == high == exact; congress open-ended
    # top bucket: high is None. Optional for backward-compat with old clients.
    raw_amount_low: Optional[float] = None
    raw_amount_high: Optional[float] = None
    is_congress: bool = False  # True → amount is a STOCK Act range/estimate, not exact
    lead_whale_id: Optional[str] = None
    lead_whale_name: Optional[str] = None
    lead_whale_avatar_name: Optional[str] = None
    # Firm the lead whale runs (person-fronted profiles show both names).
    lead_whale_firm: Optional[str] = None


class AnalystRatingItemResponse(BaseModel):
    """One firm-update entry inside a rolled-up analyst-rating alert."""

    ticker: str
    firm_name: str
    rating_action: str  # "upgrade" | "downgrade" | "initiate" | "reiterate"
    new_rating: str
    previous_rating: Optional[str] = None
    price_target: Optional[float] = None
    previous_price_target: Optional[float] = None
    day: Optional[int] = None
    month: Optional[str] = None


class InsiderTransactionItemResponse(BaseModel):
    """One insider entry inside a rolled-up insider-transaction alert."""

    ticker: str
    insider_name: str
    insider_title: str
    amount: str  # e.g. "$348K"
    raw_amount: float  # numeric dollars — lets iOS re-aggregate after trimming to active portfolio
    day: Optional[int] = None
    month: Optional[str] = None


class AlertResponse(BaseModel):
    """An alert or upcoming event for the user's watchlist.

    Rolled-up types (whale_trade, analyst_rating, insider_transaction) carry
    their per-ticker breakdown under the corresponding `*_items` list.
    """

    type: str  # "earnings" | "market" | "whale_trade" | "analyst_rating" | "insider_transaction"
    title: str
    description: str

    # earnings / market
    ticker: Optional[str] = None
    company_name: Optional[str] = None
    day: Optional[int] = None
    month: Optional[str] = None
    report_time: Optional[str] = None  # "before_open" | "after_close"
    # earnings consensus — split out so iOS can render "EPS $X · Rev $Y" cleanly
    # in the detail view's Consensus row instead of repeating the full
    # description sentence.
    eps_estimate: Optional[float] = None
    revenue_estimate: Optional[float] = None
    # Live earnings results (`earnings_live_service`). Every field is OPTIONAL and absent
    # from a non-earnings row, so a shipped build that has never heard of them decodes the
    # feed exactly as before.
    #   earnings_status      "upcoming" | "live" | "reported" | "awaiting"
    #   report_date          "YYYY-MM-DD" — `day`/`month` carry no year
    #   eps_actual           adjusted EPS (FMP, or the company's release); GAAP only when
    #                        `eps_basis == "gaap"`, which is never coloured beat/miss
    #   *_surprise_pct       percent vs consensus, None when no honest one exists
    #   results_preliminary  True while a shown figure is from the company's release and
    #                        FMP has not confirmed it yet
    #   results_checked_at   ISO-8601 UTC of the last refresh of this report's sources
    #   *_checking           True while a sanity guard holds that metric's figure: its
    #                        `*_actual` is None, and it reads "being confirmed", not "not out"
    #   earnings_live_label  True on the report's own day while it is LIVE or in, to midnight ET
    #                        (owner 2026-11-20, "LIVE all day until midnight"): the badge reads
    #                        this, everything else `earnings_status`
    earnings_status: Optional[str] = None
    report_date: Optional[str] = None
    eps_actual: Optional[float] = None
    revenue_actual: Optional[float] = None
    eps_surprise_pct: Optional[float] = None
    revenue_surprise_pct: Optional[float] = None
    eps_basis: Optional[str] = None
    results_preliminary: Optional[bool] = None
    results_checked_at: Optional[str] = None
    eps_checking: Optional[bool] = None
    revenue_checking: Optional[bool] = None
    earnings_live_label: Optional[bool] = None

    # shared rollup fields (whale_trade, insider_transaction)
    action: Optional[str] = None  # "bought" | "sold"
    total_amount: Optional[str] = None
    time_window_label: Optional[str] = None

    # rollup item lists
    whale_trade_items: Optional[List[WhaleTradeItemResponse]] = None
    analyst_rating_items: Optional[List[AnalystRatingItemResponse]] = None
    insider_transaction_items: Optional[List[InsiderTransactionItemResponse]] = None


# Backward-compat alias; remove after all callers migrate.
EarningsAlertResponse = AlertResponse


class TrackingFeedResponse(BaseModel):
    """Aggregated response for the Assets tab."""

    assets: List[TrackedAssetResponse] = Field(default_factory=list)
    alerts: List[AlertResponse] = Field(default_factory=list)
    # The earnings cards from before today (`earnings_live_service.recent_snapshots`: reported,
    # or awaiting until 12:00 ET on the next trading day), so an after-close report is still
    # on screen with its results the next morning. A separate field and not more rows in
    # `alerts`: a shipped build ignores an unknown key, whereas a past-dated row in `alerts`
    # would render as "INTC reports earnings on OCT 29" under Upcoming the day after. Same
    # `AlertResponse` shape (type "earnings").
    recent_earnings_alerts: List[AlertResponse] = Field(default_factory=list)


# ── Live earnings results (GET /tracking/earnings/{ticker}/live) ────


class EarningsLiveMetricResponse(BaseModel):
    """One metric of one report. `actual` is null while pending — or while `checking`, when
    a figure exists but a sanity guard holds it until a second source confirms it."""

    estimate: Optional[float] = None
    actual: Optional[float] = None
    surprise_pct: Optional[float] = None
    source: Optional[str] = None        # "fmp" | "filing"
    basis: Optional[str] = None         # EPS only: "adjusted" | "gaap"
    checking: bool = False


class EarningsLiveQuarterResponse(BaseModel):
    quarter: str                        # the Financials tab's own label, e.g. "Q3 '25"
    result: str                         # "beat" | "missed" | "matched" | "no_estimate"
    surprise_pct: Optional[float] = None


class EarningsLiveYearAgoResponse(BaseModel):
    quarter: Optional[str] = None
    revenue: Optional[float] = None
    # Null when the year-ago EPS is on a different basis (GAAP vs adjusted) — comparing
    # the two would print a swing that never happened.
    eps: Optional[float] = None
    revenue_growth_pct: Optional[float] = None
    eps_growth_pct: Optional[float] = None


class EarningsLiveFilingResponse(BaseModel):
    url: Optional[str] = None           # the SEC filing index page
    accepted_at: Optional[str] = None   # ISO-8601 UTC


class EarningsOutlookRow(BaseModel):
    """One line of the Outlook table (owner 2026-12-03: "keep it very simple! only use the
    important numbers"). Every number is the company's own release figure, read and checked by
    code; every word (`label`) is written by code, never by the model."""

    metric: str                         # "revenue" | "eps_adjusted" | "eps_gaap"
    period: str                         # "next_quarter" | "full_year"
    # e.g. "Q4 '27 revenue", "FY '27 EPS"; "Next quarter revenue" / "Full-year EPS" when the
    # quarter cannot be named; a GAAP EPS row ends " (GAAP)".
    label: str
    low: float                          # revenue in dollars, EPS in dollars per share
    high: float                         # equal to `low` for a guide of one figure
    change: Optional[str] = None        # "raised" | "lowered" | "maintained" | "new" | null
    # The previous release's range, when `change` is raised / lowered / maintained.
    prior_low: Optional[float] = None
    prior_high: Optional[float] = None


class EarningsLiveResponse(BaseModel):
    ticker: str
    company_name: Optional[str] = None
    report_date: str
    status: str                         # "upcoming" | "live" | "reported" | "awaiting" | "none"
    checked_at: Optional[str] = None
    preliminary: bool = False
    eps: EarningsLiveMetricResponse
    revenue: EarningsLiveMetricResponse
    filing: Optional[EarningsLiveFilingResponse] = None
    guidance: Optional[str] = None
    # The outlook as numbers, in this order: next-quarter revenue, full-year revenue, next-quarter
    # EPS, full-year EPS (adjusted; GAAP only where no adjusted guide). Null, never [], with none.
    # Optional for 1.04 and earlier, which read `guidance` alone.
    outlook: Optional[List[EarningsOutlookRow]] = None
    # The release was read and the sheet has no outlook of it to show, no sentence and no row
    # (owner 2026-12-07): the sheet says "No revenue or EPS outlook we could confirm in the
    # release." False with no release read, and while a held row may still be drawn (the figures
    # not yet final). Known residuals (`live_payload`): a row restored without migration 217's
    # columns, and a release whose text was never read, read True. 1.05 and earlier never read it.
    no_outlook: bool = False
    year_ago: Optional[EarningsLiveYearAgoResponse] = None
    last_quarters: List[EarningsLiveQuarterResponse] = Field(default_factory=list)
    # How often the client should ask again: 30 while `status == "live"`, on an `upcoming` or
    # `awaiting` answer for a day nobody has read yet, on a report that still wants FMP's answer
    # while its day awaits its first load, and on FMP's leftover row that reads `reported` while
    # its own figures fill; 120 while a reported report's preliminary figures can still be
    # confirmed by FMP; once just after midnight ET for a report in on its own day (that ask
    # takes its LIVE label off); null otherwise.
    poll_seconds: Optional[int] = None
    # The LIVE label: the report's own day, LIVE or in, to midnight ET (`live_label`); never on
    # FMP's leftover row dated the day after a report.
    live_label: bool = False


# ── Portfolio Holdings CRUD ─────────────────────────────────────────


class AddHoldingRequest(BaseModel):
    """Request body for adding a portfolio holding.

    Either ``shares`` or ``market_value`` must be supplied. When ``shares`` is
    set, the backend recomputes ``market_value`` from the current FMP price on
    every read so the diversification score stays accurate as the market moves.
    """

    ticker: str
    company_name: Optional[str] = None
    shares: Optional[float] = None
    market_value: Optional[float] = None
    # `None`, like `AddToWatchlistRequest`: an undeclared class means "resolve from the
    # symbol" on BOTH writers. The old `"Stock"` default silently DECLARED every holdings
    # post a security, so a bare "DOGE" posted here stayed bare (the listed security) while
    # the same symbol posted to `POST /watchlist` became the coin — two spellings of one
    # holding, the ambiguity migration 160 removed.
    asset_type: Optional[str] = None


class UpdateHoldingRequest(BaseModel):
    """Request body for updating a portfolio holding."""

    shares: Optional[float] = None
    market_value: Optional[float] = None
    asset_type: Optional[str] = None


class PortfolioHoldingResponse(BaseModel):
    """A single portfolio holding.

    ``market_value`` is refreshed against the current FMP price when ``shares``
    is set; otherwise it's the static dollar amount the user entered.

    ``market_cap`` / ``industry`` / ``beta`` are profile signals used by the
    diversification scorer (market-cap mix, future correlation proxy). They're
    optional — a degraded row simply drops out of the dimensions that need them.
    """

    id: str
    ticker: str
    company_name: str
    market_value: float
    shares: Optional[float] = None
    sector: Optional[str] = None
    asset_type: str = "Stock"
    country: str = "US"
    market_cap: Optional[float] = None
    industry: Optional[str] = None
    beta: Optional[float] = None


class BulkHoldingUpdateItem(BaseModel):
    """One row of the bulk-update payload.

    ``shares = null && market_value = null`` clears the holding values for that
    ticker (the row stays on the watchlist, but is excluded from insights).
    """

    ticker: str
    shares: Optional[float] = None
    market_value: Optional[float] = None


# ── Portfolio Insights (diversification health score) ───────────────


class AllocationResponse(BaseModel):
    """One slice of a breakdown donut (sector / market-cap / region)."""

    name: str
    percentage: float  # 0..100


class DiversificationSubScoreResponse(BaseModel):
    """One additive dimension of the diversification score.

    ``points`` is what this dimension earned out of its ``max_points`` budget.
    The dimensions' ``max_points`` sum to 100, so the bars add up to the overall
    score (the "old way" — each bar contributes points to the whole). ``zone``
    drives the bar color on iOS.
    """

    key: str         # "position" | "sector" | "marketcap"
    label: str       # human-readable, e.g. "Position Balance"
    points: int      # earned, 0..max_points
    max_points: int  # budget for this dimension
    zone: str        # "green" | "yellow" | "red"


class PortfolioInsightsResponse(BaseModel):
    """Server-computed Portfolio Insights payload.

    Null when the user has fewer than the minimum holdings for a meaningful
    score. ``score`` (0..100) is the SUM of the sub-score points; the three
    dimensions (position / sector / market-cap) each contribute
    additive points. ``effective_holdings`` (1 / HHI) is an intuitive caption.
    """

    score: int   # 0..100 = sum of sub-score points
    zone: str    # "green" | "yellow" | "red" — overall bar color
    effective_holdings: float
    message: str
    sector_count: int
    sub_scores: List[DiversificationSubScoreResponse]
    sector_allocations: List[AllocationResponse]
    marketcap_allocations: List[AllocationResponse]
    holdings_count: int
    total_value: float
