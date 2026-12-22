"""
Crypto detail schemas — response models for the CryptoDetailView screen.

All field names use snake_case. The Swift frontend decodes via
explicit CodingKeys (snake_case raw values), so no aliases needed.
"""

from pydantic import BaseModel
from typing import Any, Dict, Optional, List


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
    benchmark_label: str = "BTC"


class CryptoSnapshotResponse(BaseModel):
    category: str  # "Origin and Technology", "Tokenomics", "Next Big Moves", "Risks"
    paragraphs: List[str]


class CryptoProfileResponse(BaseModel):
    description: str
    symbol: str
    launch_date: str
    consensus_mechanism: str
    blockchain: str
    website: str
    whitepaper: Optional[str] = None


class RelatedCryptoResponse(BaseModel):
    symbol: str
    name: str
    price: float
    change_percent: float


class BenchmarkSummaryResponse(BaseModel):
    """Crypto's copy of the benchmark shape. Same contract as `schemas.etf`’s —
    read the invariant documented there before changing either.

    Kept separate only for its defaults: the benchmark here is BTC (or the S&P, for
    BTC itself) and `badge_threshold` is 5.0 rather than 0, because crypto CAGRs are
    large enough that a sub-5-point gap is noise.
    """

    avg_annual_return: float
    sp_benchmark: float
    benchmark_name: str = "Bitcoin (BTC)"
    since_date: Optional[str] = None
    badge_threshold: float = 5.0
    window_label: Optional[str] = None
    benchmark_available: bool = True
    # All-time secondary info (shown below the primary 5-year CAGR)
    alltime_annual_return: Optional[float] = None
    alltime_benchmark: Optional[float] = None
    alltime_since_date: Optional[str] = None
    # Contract D1 (see `schemas.etf.BenchmarkSummaryResponse`): "price" | "total"; the
    # service sends "price". No `basis_note` here: a coin pays no distributions.
    return_basis: Optional[str] = None
    basis_note: Optional[str] = None


class CryptoNewsArticleResponse(BaseModel):
    headline: str
    source_name: str
    source_icon: Optional[str] = None
    sentiment: str = "neutral"
    published_at: str
    thumbnail_url: Optional[str] = None
    related_tickers: List[str] = []
    summary_bullets: List[str] = []
    article_url: Optional[str] = None


class CryptoCoreResponse(BaseModel):
    """FIRST-PAINT slice: the header line.

    Crypto is the one of the four with no per-section chart cache — its history is a
    single 15-year FMP pull made inside the build — so there is nothing free to serve
    bars from and `chart_data` is always empty here. That is deliberate and honest: the
    header (name, price, 24h move) paints immediately from the two-tier-cached CoinGecko
    fundamentals, and the full response fills the chart a moment later.

    Field names and types match the same-named fields on `CryptoDetailResponse`.
    """

    symbol: str
    name: str
    current_price: float
    price_change: float
    price_change_percent: float
    # False when the provider carried no 24h change (a coin with <24h of history, or a
    # CoinGecko data gap): `price_change` / `price_change_percent` are then 0.0
    # placeholders, not a flat day. Same pattern as the index header; iOS renders
    # "—" and hides the dashed baseline. Defaults True for shipped builds.
    change_known: bool = True
    market_status: str
    chart_data: List[Dict[str, Any]] = []


class CryptoDetailResponse(BaseModel):
    symbol: str
    name: str
    current_price: float
    price_change: float
    price_change_percent: float
    # False when the provider carried no 24h change (a coin with <24h of history, or a
    # CoinGecko data gap): `price_change` / `price_change_percent` are then 0.0
    # placeholders, not a flat day. Same pattern as the index header; iOS renders
    # "—" and hides the dashed baseline. Defaults True for shipped builds.
    change_known: bool = True
    market_status: str  # "24/7 Trading" or "Maintenance"
    chart_data: List[Dict[str, Any]]
    key_statistics_groups: List[KeyStatisticsGroupResponse]
    performance_periods: List[PerformancePeriodResponse]
    snapshots: List[CryptoSnapshotResponse]
    crypto_profile: CryptoProfileResponse
    related_cryptos: List[RelatedCryptoResponse]
    benchmark_summary: Optional[BenchmarkSummaryResponse] = None
    news_articles: List[CryptoNewsArticleResponse] = []
