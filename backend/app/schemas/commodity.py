"""
Commodity detail schemas — response models for the CommodityDetailView screen.

All field names use snake_case. The Swift frontend decodes via
explicit CodingKeys (snake_case raw values).
"""

from pydantic import BaseModel
from typing import Optional, List


class KeyStatisticItem(BaseModel):
    label: str
    value: str
    is_highlighted: bool = False


class KeyStatisticsGroupResponse(BaseModel):
    statistics: List[KeyStatisticItem]


class PerformancePeriodResponse(BaseModel):
    label: str
    change_percent: float
    vs_market_percent: Optional[float] = None
    sp_return_percent: Optional[float] = None
    benchmark_label: str = "S&P 500"


class CommodityChartPointResponse(BaseModel):
    date: str
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    close: float
    volume: Optional[float] = None


class CommodityNewsArticleResponse(BaseModel):
    headline: str
    source_name: str
    source_icon: Optional[str] = None
    sentiment: str = "neutral"
    published_at: str
    thumbnail_url: Optional[str] = None
    related_tickers: List[str] = []
    summary_bullets: List[str] = []
    article_url: Optional[str] = None


class CommodityProfileResponse(BaseModel):
    description: str = ""
    category: str = ""
    exchange: str = ""
    trading_hours: str = ""
    contract_size: str = ""
    unit: str = ""
    currency: str = "USD"
    tick_size: str = ""
    major_producers: str = ""
    major_consumers: str = ""


class RelatedCommodityResponse(BaseModel):
    symbol: str
    name: str
    price: float = 0
    change_percent: float = 0


class BenchmarkSummaryResponse(BaseModel):
    """Commodity's copy of the benchmark shape. Same contract as `schemas.etf`’s —
    read the invariant documented there before changing either.

    ⚠️ `badge_threshold` is SENT, explicitly 0.0 — it used to be absent "so iOS falls back
    to 0", and that premise was wrong. There is ONE shared decoder for this shape on the
    client (`BenchmarkSummaryDTO` in `CryptoAPIModels.swift`, whose own comment warns that
    "a field added here reaches all four screens at once — and so does a mistake"), and its
    fallback is `badgeThreshold ?? 5.0` — CRYPTO's threshold, chosen because crypto CAGRs
    are large enough that a sub-5-point gap is noise. Commodities are not. Gold, silver and
    palladium all land within a few points of the S&P's CAGR over the ~19-year window FMP's
    5,000-row cap yields, so the most-viewed commodity screens were exactly the ones that
    silently lost their "Outperforming / Underperforming all-time" verdict, while an
    identically sized gap on a stock or ETF (both of which send 0.0 explicitly) drew it.
    Relying on a client default that disagrees with the server's intent is not a contract.
    """

    avg_annual_return: float
    sp_benchmark: float
    badge_threshold: float = 0.0
    benchmark_name: str = "S&P 500"
    since_date: Optional[str] = None
    window_label: Optional[str] = None
    benchmark_available: bool = True
    alltime_annual_return: Optional[float] = None
    alltime_benchmark: Optional[float] = None
    alltime_since_date: Optional[str] = None
    # Contract D1 (see `schemas.etf.BenchmarkSummaryResponse`): "price" | "total"; the
    # service sends "price". No `basis_note` here: a commodity pays no distributions.
    return_basis: Optional[str] = None
    basis_note: Optional[str] = None


class CommodityQuoteResponse(BaseModel):
    """Light refresh slice for the iOS 30s loop and the range picker.

    Every field name and type is identical to the same-named field on
    `CommodityDetailResponse`, so the client decodes them with DTOs it already has.

    Deliberately EXCLUDES the close-cadence sections a 30-second refresh cannot change —
    `performance_periods`, `benchmark_summary`, `commodity_profile` — and `news_articles`,
    which comes from `GET /commodities/{symbol}/news`. The 30s loop and every range tap
    used to re-request the whole monolith to move a price and a chart.
    """

    symbol: str
    current_price: float
    price_change: float
    price_change_percent: float
    # Mirrors `CommodityDetailResponse.change_known` — the 30 s refresh must not turn an
    # unknown change back into a green "+$0.00 (+0.00%)". Defaults True.
    change_known: bool = True
    market_status: str
    # Mirror `CommodityDetailResponse`'s last-close stamp (projected, never recomputed).
    market_closed_date: Optional[str] = None
    market_closed_time: Optional[str] = None
    market_closed_timezone: Optional[str] = None
    # Empty unless `range` was supplied — the loop only needs bars on an intraday chart.
    chart_data: List[CommodityChartPointResponse] = []
    key_statistics_groups: List[KeyStatisticsGroupResponse] = []
    related_commodities: List[RelatedCommodityResponse] = []


class CommodityCoreResponse(BaseModel):
    """FIRST-PAINT slice: the header line and, when it is free, the chart.

    Not a light version of the refresh slice — a different job. `CommodityQuoteResponse`
    is a PROJECTION of the assembled build, so on a cold cache it costs exactly what the
    full detail costs and cannot serve first paint. This is assembled from the two CHEAP
    per-section builders only (`_get_quote` + `_get_chart`).

    Field names and types match the same-named fields on `CommodityDetailResponse`, so
    the client decodes them with DTOs it already has.
    """

    symbol: str
    name: str
    current_price: float
    price_change: float
    price_change_percent: float
    # False when the quote carried no day change (a FRED series with one observation,
    # a profile row without a change): the two floats above are then 0.0
    # placeholders, not a flat day. Same pattern as the index header; iOS renders
    # "—" and hides the dashed baseline. Defaults True for shipped builds.
    change_known: bool = True
    market_status: str
    # Same last-close stamp as `CommodityDetailResponse` (same helper, no I/O), so a closed
    # metal's first paint already reads "Closed Dec 18, 4:00 PM EST" instead of a bare
    # "Market Closed" that re-lays out when the full response lands. Optional.
    market_closed_date: Optional[str] = None
    market_closed_time: Optional[str] = None
    market_closed_timezone: Optional[str] = None
    # Empty when the bars would have cost a multi-thousand-row history pull — see
    # `CommodityService._get_chart(fast_only=True)`. The full response fills them in.
    chart_data: List[CommodityChartPointResponse] = []


class CommodityDetailResponse(BaseModel):
    symbol: str
    name: str
    current_price: float
    price_change: float
    price_change_percent: float
    # False when the quote carried no day change (a FRED series with one observation,
    # a profile row without a change): the two floats above are then 0.0
    # placeholders, not a flat day. Same pattern as the index header; iOS renders
    # "—" and hides the dashed baseline. Defaults True for shipped builds.
    change_known: bool = True
    market_status: str
    # The LAST REAL CLOSE the price on screen comes from, while `market_status` reads
    # "Market Closed" on an ETF-backed metal (GC/SI/PL/PA show GLD/SLV/PPLT/PALL's price):
    # the same `market_status_fields()` stamp the ETF/index/stock headers render as
    # "Closed Dec 18, 4:00 PM EST" — ISO-8601 instant, "4:00 PM", "EST". All None while the
    # fund's session is live, and ALWAYS None on a FRED screen (WTI, Henry Hub: a dated
    # settlement, not a session close). Optional, so shipped builds ignore them.
    market_closed_date: Optional[str] = None
    market_closed_time: Optional[str] = None
    market_closed_timezone: Optional[str] = None
    chart_data: List[CommodityChartPointResponse]
    key_statistics_groups: List[KeyStatisticsGroupResponse]
    performance_periods: List[PerformancePeriodResponse]
    news_articles: List[CommodityNewsArticleResponse] = []
    commodity_profile: Optional[CommodityProfileResponse] = None
    related_commodities: List[RelatedCommodityResponse] = []
    benchmark_summary: Optional[BenchmarkSummaryResponse] = None
