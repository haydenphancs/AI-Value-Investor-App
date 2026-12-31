"""
Tracking Schemas — Pydantic models for the Tracking Assets feed.

Endpoints:
  GET  /api/v1/tracking/assets        → TrackingFeedResponse
  GET  /api/v1/tracking/holdings      → List[PortfolioHoldingResponse]
  POST /api/v1/tracking/holdings      → PortfolioHoldingResponse
  PUT  /api/v1/tracking/holdings/{t}  → PortfolioHoldingResponse
  DELETE /api/v1/tracking/holdings/{t} → message
"""

from pydantic import BaseModel, Field, model_serializer
from typing import Any, List, Literal, Optional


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
    # The day `sparkline_data` draws, "YYYY-MM-DD": the date of its own last bar (New York's).
    # Null for an empty line, or one whose day is not known. The app (1.06) may keep a line it
    # is already showing when a later answer comes without one, but only while it still draws
    # the day a fresh one would (`TrackingRowCarryOver`); older apps ignore the key.
    spark_day: Optional[str] = None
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
    # The night session's newest print (21:00-04:00 ET) while it is the newest trade, and its
    # move FROM `price`. Both or neither; the `extended_*` fields keep their own meaning beside
    # it. None unless `OVERNIGHT_SESSION_ENABLED`. Older clients ignore them.
    overnight_price: Optional[float] = None
    overnight_change_percent: Optional[float] = None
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
    # The server's night-session switch: whether an open tab may rebuild the feed overnight
    # for the "Overnight" chips (every 5 minutes). Off, the app makes no night build.
    overnight_enabled: bool = False
    # False when the feed answered at its time budget (`TRACKING_FEED_BUDGET_SECONDS`) with
    # something still loading behind it: a row's sparkline, extended-hours chip or an alert
    # section, or a value kept while its refresh is still running. Prices are never part of that:
    # the quotes are always complete. The app re-asks a few seconds later; such an answer is
    # never cached. 1.05 and older ignore the key and wait for their next poll — which never
    # comes outside price hours — so they are given a longer budget instead
    # (`TRACKING_FEED_BUDGET_OLD_APP_SECONDS`).
    complete: bool = True
    # False when nobody could say which reports are coming: the earnings calendar could not be
    # read, or its part was left out at the budget and this person has no earlier answer for it.
    # `complete` cannot tell: a slow sparkline makes it false, a failed calendar does not. The app
    # says "Nothing scheduled" only on true; 1.05 and older say it either way.
    upcoming_known: bool = True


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

    # v2: "position" | "sector" (market cap is display-only). v1 also sent "marketcap".
    key: str
    label: str       # human-readable: v2 "Holdings Spread" / "Sector Spread"
    points: int      # earned, 0..max_points
    max_points: int  # budget for this dimension
    zone: str        # "green" | "yellow" | "red"
    # One factual line saying WHY the bar sits where it does ("Technology holds 99.7% of
    # value"). Descriptive only — never "should", never a suggestion. Optional end to end:
    # builds before 2026-12 ignore the key.
    detail: Optional[str] = None


class PortfolioHoldingStatusResponse(BaseModel):
    """One ticker of the scored portfolio and whether it counted.

    ``status``:
      * ``scored``      — it has a value and is part of the score
      * ``unpriced``    — shares were entered but no price could be had (an index or a
                          commodity entered as shares, a symbol the quote feed does not
                          carry), so it is left out
      * ``zero``        — the entered shares / amount is zero
      * ``not_entered`` — no shares and no amount: it is in the portfolio but not counted

    iOS treats any status it does not know as "not counted". ``weight`` is the 0..100 share
    of the scored value (scored rows only).

    ``entered_amount`` / ``value_now`` (2026-12-18): only on a holding entered as DOLLARS whose
    value follows the price — what the user typed, and what it is worth in this answer. The edit
    sheet shows ``value_now`` while ``entered_amount`` is still the stored amount.
    """

    ticker: str
    status: str
    weight: Optional[float] = None
    sector: Optional[str] = None
    size: Optional[str] = None
    entered_amount: Optional[float] = None
    value_now: Optional[float] = None


class ConcentrationResponse(BaseModel):
    """Where the scored value sits. Every percentage is 0..100 of the scored value."""

    largest_ticker: str
    largest_pct: float
    top3_pct: float
    top5_pct: float
    top_sector: str
    top_sector_pct: float
    # The industries inside ``top_sector`` (each as a share of the WHOLE scored value),
    # largest first. Empty when the top sector is Crypto / Other or no industry is known.
    top_sector_industries: List[AllocationResponse] = []


class LookThroughFundResponse(BaseModel):
    """One fund of the portfolio and what look-through could do with it.

    ``sectors_status``  ``split`` (its weight is spread over its sector weightings) |
                        ``whole`` (shown as one slice: ``bucket``) | ``unavailable`` (its
                        composition could not be read for this answer)
    ``holdings_status`` ``looked_through`` (its listed top holdings count as positions) |
                        ``whole`` (the fund counts as one position) | ``unavailable``
    ``bucket``          the donut slice a fund not split by sector lands in: "Funds" |
                        "Bonds" | "Commodities" | "Currencies" | "Crypto"; None when split
    ``reason``          why it was not looked into, when the whole fund was not:
                        ``non_equity`` | ``shown_whole`` (its structure is not split; never
                        a claim about the fund) | ``unavailable`` | ``pending`` (still
                        loading) | ``not_checked`` (past the per-answer fund cap) |
                        ``no_breakdown`` (read, but no usable sector or holdings data —
                        including no fund info at all; lasting, unlike ``unavailable``
                        and ``pending``)
    ``as_of``           the day its composition describes (YYYY-MM-DD), when known

    iOS treats any status or reason it does not know as "not split".
    """

    symbol: str
    weight: float                      # 0..100 of the scored value
    sectors_status: str
    holdings_status: str
    bucket: Optional[str] = None
    reason: Optional[str] = None
    sector_coverage: Optional[float] = None       # 0..100 of the fund its sector rows cover
    holdings_listed: Optional[int] = None         # listed holdings read
    holdings_listed_pct: Optional[float] = None   # 0..100 of the fund they make up
    as_of: Optional[str] = None


class LookThroughOverlapResponse(BaseModel):
    """A directly held ticker that is also inside a looked-through fund. Percentages are
    0..100 of the scored value; ``total_pct`` comes from the unrounded sum. ``lower_bound``
    = some fund was not looked through, or its list was cut before it could name this
    ticker, so the true total may be higher ("at least")."""

    ticker: str
    direct_pct: float
    via_funds_pct: float
    total_pct: float
    lower_bound: bool = False
    funds: List[AllocationResponse] = []   # name = fund symbol, percentage = via that fund


class LookThroughResponse(BaseModel):
    """ETF look-through for the answer (None when the portfolio holds no fund).

    ``status``  ``complete`` = every fund's composition was read (each then split or shown
                whole by rule); ``partial`` = at least one was not (unavailable, still
                loading, or past the per-answer fund cap) — that fund stays whole, never
                a guessed split.
    ``sectors_split`` / ``holdings_looked_through`` say what actually happened, so the app
    words "includes the holdings inside …" only when it is true.
    ``direct_effective_holdings`` = 1 / HHI over the entered rows, each fund one position.
    """

    status: str
    basis: str = "top_holdings"
    sectors_split: bool = False
    holdings_looked_through: bool = False
    funds: List[LookThroughFundResponse] = []
    sector_via_funds: List[AllocationResponse] = []   # 0..100 of the scored value
    overlap: List[LookThroughOverlapResponse] = []
    direct_effective_holdings: Optional[float] = None


# The v2 fields. Omitted from the JSON when None, so with `PORTFOLIO_SCORING_V2_ENABLED`
# off the SCORE fields are byte-for-byte the v1 answer (no new null keys). `ask_cay_ai` is
# the one exception: the per-portfolio route always stamps it (False while portfolio chat is
# off); the legacy GET /tracking/portfolio-insights leaves it None, so it is omitted there.
_V2_OMIT_WHEN_NONE = ("scoring_version", "look_through", "sector_rollup", "ask_cay_ai")


class PortfolioInsightsResponse(BaseModel):
    """Server-computed Portfolio Insights payload.

    Null when the user has fewer than the minimum holdings for a meaningful
    score. ``score`` (0..100) is the SUM of the sub-score points.

    v2 (``scoring_version`` 2, 2026-12-10): two bars, Holdings Spread (key
    ``position``, 60) and Sector Spread (key ``sector``, 40; omitted — position takes
    100 — when no sector group is known); market cap is display-only. Every sector-side
    field (``sector_allocations``, ``sector_count``, ``concentration.top_sector``, the
    sector detail) reads the SAME look-through exposures as the score.
    ``sector_count`` (v2) = the number of KNOWN groups (sectors + "Crypto") in the full
    map — "Other", "Funds" and the non-equity slices are not counted.
    ``effective_holdings`` (1 / HHI over positions, fund holdings included when looked
    through) is an intuitive caption.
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
    # ── Added 2026-12 (all Optional: shipped builds ignore them) ──────────
    # When this answer was computed (ISO-8601 UTC), so a kept or offline copy can say "as of".
    computed_at: Optional[str] = None
    # Every ticker of the portfolio with whether it counted (per-portfolio route only; the
    # legacy watchlist route leaves it None).
    holdings: Optional[List[PortfolioHoldingStatusResponse]] = None
    concentration: Optional[ConcentrationResponse] = None
    # ── Added 2026-12-10 (batch 2; Optional, and OMITTED from the JSON when None) ──
    # 2 = the fixed-scale breadth score. Absent = the v1 evenness score.
    scoring_version: Optional[int] = None
    # ETF look-through (per-portfolio route, v2 only; absent when no fund is held).
    look_through: Optional[LookThroughResponse] = None
    # The sector slices folded into the one "Smaller sectors" slice of
    # `sector_allocations` (display only — the score reads the full map). Absent when
    # nothing was folded.
    sector_rollup: Optional[List[AllocationResponse]] = None
    # Whether the app may offer "Ask Cay AI about this portfolio" (2026-12-10):
    # `portfolio_chat_context.portfolio_chat_available()` = PORTFOLIO_CHAT_ENABLED AND the
    # chat hooks installed. Set by the per-portfolio route on EVERY response, after any
    # cache read; never stored in a cache or snapshot. Absent (old server / legacy route)
    # = do not offer the chat.
    ask_cay_ai: Optional[bool] = None

    @model_serializer(mode="wrap")
    def _omit_absent_v2_fields(self, handler: Any) -> Any:
        data = handler(self)
        if isinstance(data, dict):
            for key in _V2_OMIT_WHEN_NONE:
                if key in data and data[key] is None:
                    del data[key]
        return data

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema: Any, handler: Any) -> Any:
        # A wrap serializer makes the SERIALIZATION schema `{}` (its return type is Any),
        # which would blank this response in the OpenAPI document. The serializer only
        # omits absent Optional keys, so the field schema still describes the output.
        if getattr(handler, "mode", None) == "serialization" and "serialization" in core_schema:
            core_schema = {k: v for k, v in core_schema.items() if k != "serialization"}
        return super().__get_pydantic_json_schema__(core_schema, handler)


class QualityBucketResponse(BaseModel):
    """One rating band of a quality dimension across the portfolio."""

    key: str          # "strong" | "moderate" | "soft" | "not_rated"
    label: str        # "Solid or higher" / "Moderate" / "Soft or lower" / "Not rated"
    count: int
    weight_pct: float  # 0..100 of the considered value
    tickers: List[str] = []


class QualityDimensionResponse(BaseModel):
    key: str     # "health" | "growth" | "profitability"
    label: str   # "Financial Health" / "Growth" / "Profitability"
    buckets: List[QualityBucketResponse]
    # How many of the "Not rated" holdings were not READ in time (the budget ran out or the
    # build is still running) — not "no rating". The app says "still loading" and offers
    # Refresh; the next request reads the cache that build fills. Optional on iOS: an older
    # app ignores it and shows them as "Not rated", as before.
    pending: int = 0


class QualityAxisHoldingResponse(BaseModel):
    """One considered holding's own Snapshot rating on one radar axis — the same 1-5 the
    stock detail screen shows for that company."""

    ticker: str
    weight_pct: float  # 0..100 of the considered value (the dimension buckets' base)
    # 1-5, or 0 = no rating: a fund, a coin, a failed or unjudged build, or not read in time.
    rating: int
    # Not read in time (the budget ran out or the build still runs): the app says "still
    # loading" and offers Refresh. Its rating is 0 meanwhile.
    pending: bool = False


class QualityAxisResponse(BaseModel):
    """One axis of the portfolio Snapshots radar: the value-weighted average of the RATED
    holdings' own 1-5 ratings on that axis. Describes the holdings' ratings — no verdict on
    the portfolio, no suggestion."""

    key: str     # "profitability" | "growth" | "price" | "health" | "ownership"
    label: str   # the stock screen's: "Profitability" / "Growth" / "Price" /
                 # "Financial Health" / "Insiders & Ownership"
    # 1.00-5.00, the weighted mean over rated holdings (2 dp); None when none is rated.
    score: Optional[float]
    # The server's 1-5 band of the UNROUNDED mean, rounded half up (2.5 → 3); 0 = none rated.
    level: int
    # 0..100: the share of the considered value rated on this axis.
    rated_value_pct: float
    # How many of this axis's ratings were not read in time (as the dimensions' `pending`).
    pending: int = 0
    # Every considered holding, largest first (then by ticker).
    holdings: List[QualityAxisHoldingResponse]


class PortfolioQualityResponse(BaseModel):
    """The portfolio's mix of the per-company snapshot ratings (the same 1-5 ratings the
    stock detail screen shows), weighted by value. Descriptive only — no verdict on the
    portfolio. A company whose rating could not be had is "Not rated", never "Soft".

    ``considered`` = the largest scored holdings rated (capped to bound upstream calls);
    ``scored`` = all scored holdings. Their difference is said on the card.

    ``dimensions`` (Financial Health / Growth / Profitability bands) stay as they were for
    a build that predates the radar; ``axes`` is the five-axis Snapshots radar (2026-12-11),
    Optional so an older server's answer still decodes. ``radar_rated_value_pct`` = the
    share of the considered value rated on at least one axis.
    """

    computed_at: str
    considered: int
    scored: int
    # 0..100: the share of the scored value the considered holdings make up.
    considered_value_pct: float
    dimensions: List[QualityDimensionResponse]
    axes: Optional[List[QualityAxisResponse]] = None
    radar_rated_value_pct: Optional[float] = None
