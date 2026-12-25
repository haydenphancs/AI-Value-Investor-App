"""
Portfolio Insights Service — server-side diversification scoring.

Single source of truth for the Portfolio Insights / Diversification Health
score (iOS consumes ``GET /portfolios/{id}/insights``; the legacy watchlist route is
``GET /tracking/portfolio-insights``; the Swift ``DiversificationCalculator`` is only an
offline fallback).

Two scorers, one switch (``settings.PORTFOLIO_SCORING_V2_ENABLED``, read per call):

* **v2 — fixed-scale breadth** (``scoring_version`` 2, default since 2026-12-10, owner
  "Fixed-scale breadth (Recommended)" / "20 holdings / 6 sectors, 60/40"). The math lives
  in `portfolio_breadth` (pure, constants in one place): Holdings Spread (60) =
  ln(N)/ln(20) over the effective number of positions, Sector Spread (40) = ln(S)/ln(6)
  over the effective number of known sector groups, unknown value folded pessimistically
  into the largest known group. Market cap is display-only. On the per-portfolio route a
  held ETF is LOOKED THROUGH (`portfolio_lookthrough`): its weight is split over its
  sector weightings and its listed top holdings count as positions; a fund that could not
  be read stays whole and the answer says ``partial``.
* **v1 — evenness** (``_score_holdings_v1``, kept verbatim): a 0..100 composite of
  normalized-HHI sub-scores (position / sector / market-cap, 40/40/20). With the switch
  off the answer is byte-for-byte the v1 answer and no fund is read.

The scoring itself is a pure function (``score_holdings``) so it's unit-tested
without Supabase / FMP. The service wraps it with data fetching: for holdings
with ``shares`` set, ``market_value`` is recomputed from the current FMP price,
and rows missing ``sector`` / ``market_cap`` are lazy-enriched from the FMP
company profile on read (this is the fix for the "Other 100%" donut — watchlist
rows never had a sector before).
"""

import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Set, Tuple

from app.config import settings
from app.database import get_supabase
from app.services import portfolio_breadth as breadth
from app.services import portfolio_live_amounts as live
from app.services import portfolio_lookthrough as lookthrough
from app.services._classification_common import is_placeholder_text
from app.services.asset_class import profile_is_fund, resolve_asset_class
from app.services.company_shares_service import get_company_shares_service
from app.integrations.fmp import get_fmp_client
from app.schemas.tracking import (
    AllocationResponse,
    ConcentrationResponse,
    DiversificationSubScoreResponse,
    PortfolioHoldingResponse,
    PortfolioHoldingStatusResponse,
    PortfolioInsightsResponse,
    PortfolioQualityResponse,
    QualityAxisHoldingResponse,
    QualityAxisResponse,
    QualityBucketResponse,
    QualityDimensionResponse,
)
from app.services.sector_benchmark_service import _normalize_sector
from app.services.price_service import price_source
from app.utils.supabase_async import sb_exec

logger = logging.getLogger(__name__)


# ── Tunable thresholds ──────────────────────────────────────────────

MIN_HOLDINGS = 2

# Additive point budgets per dimension — they SUM TO 100, so the bars add up to
# the overall score (the "old way" the bars contribute points to the whole).
# Position Balance is the normalized HHI of position weights, which already
# captures single-name concentration (HHI is quadratic, so a dominant holding
# is heavily penalized) — so there is NO separate concentration dimension (it
# would double-count). Market-cap is the minor one; when its data is
# unavailable its budget is redistributed across the other two (see
# _BUDGETS_NO_CAP) so the total can still reach 100. (Geography is excluded —
# US-only universe.)
_BUDGETS = [
    ("position", "Position Balance", 40),
    ("sector", "Sector Spread", 40),
    ("marketcap", "Market-Cap Mix", 20),
]
_BUDGETS_NO_CAP = [
    ("position", "Position Balance", 50),
    ("sector", "Sector Spread", 50),
]

# Market-cap bucket cutoffs (USD).
CAP_MEGA = 200_000_000_000.0
CAP_LARGE = 10_000_000_000.0
CAP_MID = 2_000_000_000.0


# ── Pure scoring helpers (no I/O — unit-tested directly) ────────────


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _round_half_up(x: float) -> int:
    """Schoolbook rounding (.5 goes UP) for a non-negative number.

    Python's ``round`` rounds .5 to EVEN, while the iOS offline mirror
    (`DiversificationCalculator`) uses Swift's ``.rounded()`` (.5 away from zero), so the
    same holdings could read one point apart online and offline ($1k / $3k / $6k: 40 vs 41).
    Both sides use this rule now."""
    return int(math.floor(x + 0.5))


def _pct_text(weight: float, *, is_whole: bool) -> str:
    """A 0..1 weight as a whole-number percent that never overstates: a slice that is not
    the whole book never reads "100%", and a non-zero slice never reads "0%".

    ``is_whole`` = the slice is the ONLY one in its group — decided by structure, the way
    the app decides it (`DiversificationCard.shareText(_:isWhole:)`: the slice count), never
    by how close the weight is to 1. An epsilon swallowed a sliver of 1e-10 of the book
    that the app still listed, so the reason line read "100%" under a legend reading ">99%".

    Rounded from the SAME 1-decimal percent the response carries (``round(w * 100, 1)``),
    because the app rounds that number, not the raw weight: 40.46 % is sent as 40.5 and the
    legend reads "41%", so the reason line above it must read "41%" too, never "40%".
    `DiversificationCard.shareText` is the app's half of this rule."""
    p = round(weight * 100.0, 1)
    if p >= 99.5 and not is_whole:
        return ">99%"
    if weight > 0 and p < 0.5:
        return "<1%"
    return f"{_round_half_up(p)}%"


def hhi(weights: List[float]) -> float:
    """Herfindahl-Hirschman Index = Σ wᵢ². Expects weights summing to ~1."""
    return sum(w * w for w in weights)


def effective_holdings(weights: List[float]) -> float:
    """1 / HHI — the effective number of independent positions."""
    h = hhi(weights)
    return (1.0 / h) if h > 0 else 0.0


def normalized_hhi_score(weights: List[float], n: int) -> float:
    """Map a weight distribution to 0..100 (100 = perfectly equal across the
    ``n`` buckets, 0 = fully concentrated in one). ``n`` is the number of
    buckets actually present, so 2 sectors at 50/50 reads as 100."""
    if n <= 1:
        return 0.0
    observed = hhi(weights)
    min_hhi = 1.0 / n
    if 1.0 - min_hhi <= 0:
        return 100.0
    norm = (observed - min_hhi) / (1.0 - min_hhi)  # 0 (equal) .. 1 (concentrated)
    return _clamp((1.0 - norm) * 100.0, 0.0, 100.0)


def _cap_bucket(market_cap: Optional[float]) -> Optional[str]:
    if not market_cap or market_cap <= 0:
        return None
    if market_cap >= CAP_MEGA:
        return "Mega Cap"
    if market_cap >= CAP_LARGE:
        return "Large Cap"
    if market_cap >= CAP_MID:
        return "Mid Cap"
    return "Small Cap"


# Bucket labels. `CRYPTO_BUCKET` names a coin's slice in BOTH donuts; `OTHER_SECTOR` is
# where a missing or placeholder sector lands; `UNKNOWN_CAP` is an equity with no cap
# (deliberately NOT in `PLACEHOLDER_TEXT` — it is a label we emit, never a value we read).
CRYPTO_BUCKET = "Crypto"
OTHER_SECTOR = "Other"
UNKNOWN_CAP = "Unknown"


def _is_crypto(h: PortfolioHoldingResponse) -> bool:
    """A coin holding: the stored class says so, or the symbol is a pair form.

    `resolve_asset_class` trusts a stored ``'crypto'`` and otherwise calls any long
    ``*USD`` symbol crypto — which is also what an FX pair looks like, so the same
    exclusion `uses_coingecko_price` carries applies here (an `EURUSD` row must not become
    a "Crypto" slice). Never `include_bare_coins`: a bare ``BTC`` / ``LTC`` / ``SOL`` is
    the LISTED security of that name after migration 160.
    """
    return _is_crypto_symbol(h.ticker, h.asset_type)


def _is_crypto_symbol(ticker: Any, asset_type: Optional[str]) -> bool:
    """`_is_crypto` for a bare (ticker, stored asset_type) pair."""
    from app.integrations.fmp_entitlements import _is_fx_pair

    t = str(ticker or "").strip().upper()
    if resolve_asset_class(t, asset_type) != "crypto":
        return False
    return not _is_fx_pair(t)


def snapshot_rateable(ticker: Any, asset_type: Optional[str]) -> bool:
    """True when the stock screen's Snapshot ratings exist for this holding: a company —
    never an ETF, fund, coin, index or commodity. The ONE rule the Snapshots card
    (`compute_quality_for_portfolio`) and the weekly digest's ratings section
    (`portfolio_digest_service._quality_mix`) share, so the two never count different
    holdings. ``asset_type`` is the stored ``watchlist_items.asset_type`` (its "Stock" column
    default is not trusted: `resolve_asset_class` falls back to the symbol's form)."""
    t = str(ticker or "").strip().upper()
    if not t:
        return False
    return resolve_asset_class(t, asset_type).lower() == "stock" and not _is_crypto_symbol(t, asset_type)


def _sector_bucket(h: PortfolioHoldingResponse) -> str:
    """The Sector-donut bucket for one holding.

    Before this existed the string ``"N/A"`` — persisted by the feed's backfill from
    `stock_overview_service`'s formatted profile — passed the caller's truthiness test and
    became a bucket named "N/A" beside "Other", so the card drew a legend row reading
    "N/A 0%" and `sector_count` / the sector HHI counted one sector too many. A coin has no
    GICS sector and used to fall into "Other" (the TestFlight 1.0 (8) report: "I have
    crypto, but it doesn't reflect in here").
    """
    if _is_crypto(h):
        return CRYPTO_BUCKET
    if is_placeholder_text(h.sector):
        return OTHER_SECTOR
    return _normalize_sector(str(h.sector).strip())


def _size_bucket(h: PortfolioHoldingResponse) -> str:
    """The Size-donut bucket. A coin's market cap is not an equity size factor and the
    stored cap is NULL for it anyway (migration 160), so it gets its own named slice
    rather than "Unknown"."""
    if _is_crypto(h):
        return CRYPTO_BUCKET
    return _cap_bucket(h.market_cap) or UNKNOWN_CAP


def _zone(ratio_0_100: int) -> str:
    """Color band for a 0..100 quality ratio (points / max_points)."""
    if ratio_0_100 >= 70:
        return "green"
    if ratio_0_100 >= 40:
        return "yellow"
    return "red"


def _weighted_group(pairs: List[Tuple[str, float]]) -> Dict[str, float]:
    """Sum weights by key."""
    out: Dict[str, float] = {}
    for key, w in pairs:
        out[key] = out.get(key, 0.0) + w
    return out


def _allocations(group: Dict[str, float]) -> List[AllocationResponse]:
    return [
        AllocationResponse(name=name, percentage=round(weight * 100.0, 1))
        for name, weight in sorted(group.items(), key=lambda kv: kv[1], reverse=True)
    ]


def _message(score: int) -> str:
    """Short, neutral descriptor of the overall score (no advice)."""
    if score >= 85:
        return "Excellent diversification"
    if score >= 70:
        return "Well diversified"
    if score >= 55:
        return "Moderately diversified"
    if score >= 40:
        return "Somewhat concentrated"
    return "Highly concentrated"


def score_holdings(
    holdings: List[PortfolioHoldingResponse],
    *,
    funds: Optional[Mapping[str, "lookthrough.FundView"]] = None,
) -> Optional[PortfolioInsightsResponse]:
    """Pure diversification scoring: v2 (fixed-scale breadth) unless
    ``settings.PORTFOLIO_SCORING_V2_ENABLED`` is off, then exactly v1.

    ``funds`` = the look-through views of the held funds (per-portfolio route, v2 only).
    None = no look-through on this path: every fund is one opaque position and the answer
    carries no ``look_through`` block. v1 never reads it."""
    if not settings.PORTFOLIO_SCORING_V2_ENABLED:
        return _score_holdings_v1(holdings)
    return _score_holdings_v2(holdings, funds=funds)


def _score_holdings_v1(
    holdings: List[PortfolioHoldingResponse],
) -> Optional[PortfolioInsightsResponse]:
    """Pure diversification scoring. Returns ``None`` when there are fewer than
    ``MIN_HOLDINGS`` positions or the total value is non-positive. No I/O — the
    caller supplies fully-resolved holdings (price-refreshed + enriched).

    Each dimension earns ``points = quality x max_points``; the dimensions'
    ``max_points`` sum to 100, so the bars add up to the overall ``score``.
    Geography is excluded (US-only universe)."""
    if len(holdings) < MIN_HOLDINGS:
        return None

    # Drop zero/negative-value positions before weighting. A failed FMP price
    # refresh (or a shares==0 row) can leave market_value == 0; such a phantom
    # holding contributes no weight but would still inflate ``n`` and the
    # sector/cap bucket counts, deflating the normalized-HHI denominators and
    # dragging the score down (and making holdings_count disagree with
    # effective_holdings). Exclude them so every count agrees.
    holdings = [h for h in holdings if h.market_value and h.market_value > 0]
    if len(holdings) < MIN_HOLDINGS:
        return None

    total_value = sum(h.market_value for h in holdings)
    if total_value <= 0:
        return None

    weights = [h.market_value / total_value for h in holdings]
    n = len(holdings)

    # ── Per-dimension quality (0..100, normalized HHI = weight-responsive) ──
    position_q = normalized_hhi_score(weights, n)

    sector_group = _weighted_group(
        [(_sector_bucket(h), w) for h, w in zip(holdings, weights)]
    )
    sector_q = normalized_hhi_score(list(sector_group.values()), len(sector_group))

    # Market-cap mix (scored only over holdings with a known cap).
    cap_group: Dict[str, float] = {}
    known_cap_weight = 0.0
    for h, w in zip(holdings, weights):
        # A coin never enters the equity size mix — even if a cap is ever stored for it,
        # "Mega Cap" is not what Bitcoin's dominance means. Same rule the iOS offline
        # mirror (`DiversificationCalculator`) applies, and it has to: the Tracking feed
        # hands that mirror CoinGecko's cap for a coin.
        if _is_crypto(h):
            continue
        bucket = _cap_bucket(h.market_cap)
        if bucket:
            cap_group[bucket] = cap_group.get(bucket, 0.0) + w
            known_cap_weight += w
    # Only score market-cap MIX when it is actually a measurable diversity
    # signal: at least two distinct cap buckets AND at least half the book
    # priced. Gating on "any single holding has a cap" was both non-monotonic
    # (adding one cap datum could flip 100→80) and unfair to a legitimately
    # single-bucket blue-chip book (one bucket → normalized-HHI 0 → capped at
    # 80). When it doesn't qualify, its 20-pt budget folds into position/sector.
    marketcap_available = len(cap_group) >= 2 and known_cap_weight >= 0.5
    marketcap_q = (
        normalized_hhi_score(
            [w / known_cap_weight for w in cap_group.values()], len(cap_group)
        )
        if marketcap_available
        else 0.0
    )

    qualities = {
        "position": position_q,
        "sector": sector_q,
        "marketcap": marketcap_q,
    }

    eff = effective_holdings(weights)
    size_group = _weighted_group(
        [(_size_bucket(h), w) for h, w in zip(holdings, weights)]
    )
    details = {
        "position": _position_detail(holdings, weights, eff),
        "sector": _sector_detail(sector_group),
        "marketcap": _size_detail(size_group),
    }

    # ── Additive points (max_points sum to 100; bars add up to the score) ──
    budgets = _BUDGETS if marketcap_available else _BUDGETS_NO_CAP
    sub_scores: List[DiversificationSubScoreResponse] = []
    total = 0
    for key, label, max_points in budgets:
        quality = qualities[key]
        points = int(max(0, min(max_points, _round_half_up(quality / 100.0 * max_points))))
        total += points
        ratio = _round_half_up(points / max_points * 100) if max_points else 0
        sub_scores.append(
            DiversificationSubScoreResponse(
                key=key, label=label, points=points,
                max_points=max_points, zone=_zone(ratio),
                detail=details.get(key),
            )
        )
    total = int(max(0, min(100, total)))

    # ── Allocations (donuts: sector + size) ─────────────────────────────
    sector_allocations = _allocations(sector_group)
    marketcap_allocations = _allocations(size_group)

    return PortfolioInsightsResponse(
        score=total,
        zone=_zone(total),
        effective_holdings=round(eff, 1),
        message=_message(total),
        sector_count=len(sector_group),
        sub_scores=sub_scores,
        sector_allocations=sector_allocations,
        marketcap_allocations=marketcap_allocations,
        holdings_count=n,
        total_value=total_value,
        concentration=_concentration(holdings, weights, sector_group),
    )


# ── Descriptive detail lines + concentration (pure) ─────────────────
#
# Every string here is a FACT about the entered holdings — where the value sits. Never
# "should", "consider", "add", "reduce" or any other suggestion: the card's disclaimer says
# it is not personalised advice, and `test_portfolio_insights_scoring.py` pins the
# vocabulary.


def _ranked(holdings: List[PortfolioHoldingResponse], weights: List[float]) -> List[Tuple[str, float]]:
    """(ticker, weight) largest first; ties broken by ticker so the order is stable."""
    return sorted(
        ((str(h.ticker).upper(), w) for h, w in zip(holdings, weights)),
        key=lambda tw: (-tw[1], tw[0]),
    )


def _position_detail(
    holdings: List[PortfolioHoldingResponse], weights: List[float], eff: float,
) -> Optional[str]:
    ranked = _ranked(holdings, weights)
    if not ranked:
        return None
    ticker, weight = ranked[0]
    # "~4.2" reads as precision we do not have for a small book; one decimal only past 10.
    eff_text = f"{eff:.0f}" if eff >= 10 else f"{eff:.1f}"
    if eff_text.endswith(".0"):
        eff_text = eff_text[:-2]
    noun = "holding" if eff_text == "1" else "holdings"
    share = _pct_text(weight, is_whole=len(ranked) <= 1)
    return f"Largest: {ticker} {share} · weighted like {eff_text} equal-size {noun}"


def _sector_detail(sector_group: Dict[str, float]) -> Optional[str]:
    if not sector_group:
        return None
    ranked = sorted(sector_group.items(), key=lambda kv: (-kv[1], kv[0]))
    top, weight = ranked[0]
    if len(ranked) == 1:
        if top == OTHER_SECTOR:
            return "No sector is known for these holdings"
        return f"All of the value is in {top}"
    if top == OTHER_SECTOR:
        return (f"Sector unknown for {_pct_text(weight, is_whole=False)} of value · "
                f"{len(ranked)} groups")
    # "Crypto" and "Other" are buckets, not GICS sectors — count them as "groups".
    noun = "groups" if any(name in (CRYPTO_BUCKET, OTHER_SECTOR) for name, _ in ranked) else "sectors"
    return f"{top} holds {_pct_text(weight, is_whole=False)} of value · {len(ranked)} {noun}"


def _size_detail(size_group: Dict[str, float]) -> Optional[str]:
    ranked = sorted(size_group.items(), key=lambda kv: (-kv[1], kv[0]))
    if not ranked:
        return None
    whole = len(ranked) <= 1
    parts = [f"{name} {_pct_text(w, is_whole=whole)}" for name, w in ranked[:3]]
    return " · ".join(parts)


def _concentration(
    holdings: List[PortfolioHoldingResponse],
    weights: List[float],
    sector_group: Dict[str, float],
) -> Optional[ConcentrationResponse]:
    ranked = _ranked(holdings, weights)
    if not ranked or not sector_group:
        return None
    sectors = sorted(sector_group.items(), key=lambda kv: (-kv[1], kv[0]))
    top_sector, top_sector_weight = sectors[0]

    industries: List[AllocationResponse] = []
    if top_sector not in (CRYPTO_BUCKET, OTHER_SECTOR):
        by_industry: Dict[str, float] = {}
        for h, w in zip(holdings, weights):
            if _sector_bucket(h) != top_sector:
                continue
            name = OTHER_SECTOR if is_placeholder_text(h.industry) else str(h.industry).strip()
            by_industry[name] = by_industry.get(name, 0.0) + w
        # Only worth a row when at least one industry is actually known.
        if any(name != OTHER_SECTOR for name in by_industry):
            industries = [
                AllocationResponse(name=name, percentage=round(w * 100.0, 1))
                for name, w in sorted(by_industry.items(), key=lambda kv: (-kv[1], kv[0]))
            ]

    def _top(k: int) -> float:
        return round(min(100.0, sum(w for _, w in ranked[:k]) * 100.0), 1)

    return ConcentrationResponse(
        largest_ticker=ranked[0][0],
        largest_pct=_top(1),
        top3_pct=_top(3),
        top5_pct=_top(5),
        top_sector=top_sector,
        top_sector_pct=round(top_sector_weight * 100.0, 1),
        top_sector_industries=industries,
    )


# ── v2: fixed-scale breadth + ETF look-through (pure) ──────────────
#
# The math is `portfolio_breadth`'s; the fund split is `portfolio_lookthrough`'s. This
# block only classifies the service's rows and assembles the response. Every sector-side
# field (donut, `sector_count`, the sector detail, `concentration.top_sector`) reads the
# SAME look-through exposures the score reads.


def _is_fund(h: PortfolioHoldingResponse) -> bool:
    """An exchange-traded fund held as one row (stored class ``etf`` / ``fund``; legacy
    rows stored as "Stock" are healed by `_enrich_missing` from the FMP profile). A coin
    is never a fund here, whatever its row says."""
    if _is_crypto(h):
        return False
    return resolve_asset_class(str(h.ticker or "").strip().upper(), h.asset_type) == "etf"


def _v2_kind(h: PortfolioHoldingResponse) -> str:
    if _is_crypto(h):
        return "crypto"
    if _is_fund(h):
        return "fund"
    return "stock"


def _v2_group(h: PortfolioHoldingResponse) -> Optional[str]:
    """A stock's KNOWN sector group, else None (unknown): a missing or placeholder
    sector, an index or commodity symbol (no sector by nature), or a stated label that
    names one of our own slices ("Other", "Funds", "Bonds" …)."""
    cls = resolve_asset_class(str(h.ticker or "").strip().upper(), h.asset_type)
    if cls in ("index", "commodity") or is_placeholder_text(h.sector):
        return None
    name = _normalize_sector(str(h.sector).strip())
    if not name or name.lower() in lookthrough.RESERVED_LABELS:
        return None
    return name


def _v2_sector_bucket(
    h: PortfolioHoldingResponse, funds: Mapping[str, "lookthrough.FundView"],
) -> str:
    """The row's own sector label in `holdings[]` (it describes the HOLDING; the donut
    describes the exposure): a fund's slice name ("Funds" when split or unread)."""
    kind = _v2_kind(h)
    if kind == "crypto":
        return CRYPTO_BUCKET
    if kind == "fund":
        fv = funds.get(str(h.ticker or "").strip().upper())
        return (fv.bucket if fv is not None and fv.bucket else lookthrough.FUND_BUCKET)
    return _v2_group(h) or OTHER_SECTOR


def _v2_size_bucket(h: PortfolioHoldingResponse) -> str:
    """Size donut (display only in v2): a fund is one "Funds" slice — its own AUM-like
    profile cap is not an equity size — and a coin is "Crypto"."""
    kind = _v2_kind(h)
    if kind == "crypto":
        return CRYPTO_BUCKET
    if kind == "fund":
        return lookthrough.FUND_BUCKET
    mc = h.market_cap
    if not isinstance(mc, (int, float)) or isinstance(mc, bool) or not math.isfinite(mc):
        return UNKNOWN_CAP
    return _cap_bucket(mc) or UNKNOWN_CAP


def _sorted_allocations(group: Mapping[str, float]) -> List[AllocationResponse]:
    return [
        AllocationResponse(name=name, percentage=round(weight * 100.0, 1))
        for name, weight in sorted(group.items(), key=lambda kv: (-kv[1], kv[0]))
        if weight > 0
    ]


@dataclass(frozen=True)
class _V2Book:
    rows: List[PortfolioHoldingResponse]
    total_value: float
    weighted: List[Tuple[PortfolioHoldingResponse, float]]
    direct: List["lookthrough.DirectHolding"]
    book: "lookthrough.LookThroughBook"


def _v2_book(
    holdings: List[PortfolioHoldingResponse],
    views: Mapping[str, "lookthrough.FundView"],
) -> Optional[_V2Book]:
    """The valued rows, their weights, the merged direct holdings and the look-through
    book; None when nothing has a positive, finite value."""
    rows = [
        h for h in holdings
        if isinstance(h.market_value, (int, float)) and not isinstance(h.market_value, bool)
        and math.isfinite(h.market_value) and h.market_value > 0
    ]
    if not rows:
        return None
    total_value = breadth.sorted_sum(h.market_value for h in rows)
    if not (math.isfinite(total_value) and total_value > 0):
        return None
    weighted = [(h, h.market_value / total_value) for h in rows]
    direct = lookthrough.merge_direct(
        lookthrough.DirectHolding(
            ticker=str(h.ticker), weight=w, kind=_v2_kind(h), group=_v2_group(h),
        )
        for h, w in weighted
    )
    return _V2Book(rows=rows, total_value=total_value, weighted=weighted, direct=direct,
                   book=lookthrough.build_book(direct, views))


def _unread_funds_short_of_minimum(
    holdings: List[PortfolioHoldingResponse],
    funds: Optional[Mapping[str, "lookthrough.FundView"]],
) -> Dict[str, str]:
    """``{fund symbol: reason}`` when the v2 book is below ``MIN_HOLDINGS`` positions AND a
    fund in it was not read for a passing reason (`lookthrough.TRANSIENT_REASONS`: still
    loading, or the read failed) — read, it might have counted as several positions, so
    ``None`` ("add another ticker") would be a guess. Empty otherwise: the book reaches the
    minimum, nothing is valued, or it is short for a LASTING reason (one stock, one fund FMP
    has no breakdown for, a bond fund, a fund past the per-answer cap). Pure."""
    if not funds:
        return {}
    built = _v2_book(holdings, funds)
    if built is None or len(built.book.exposures.positions) >= MIN_HOLDINGS:
        return {}
    out: Dict[str, str] = {}
    for d in built.direct:
        if d.kind != "fund":
            continue
        fv = funds.get(str(d.ticker or "").strip().upper())
        if fv is not None and lookthrough.is_transient_reason(fv.reason):
            out[fv.symbol] = str(fv.reason)
    return out


def _score_holdings_v2(
    holdings: List[PortfolioHoldingResponse],
    *,
    funds: Optional[Mapping[str, "lookthrough.FundView"]],
) -> Optional[PortfolioInsightsResponse]:
    """Fixed-scale breadth (see `portfolio_breadth`). ``None`` when fewer than
    ``MIN_HOLDINGS`` position exposures remain (a single fund whose holdings were looked
    through IS scored; a single fund that was not read is not — the per-portfolio route
    then raises `PortfolioLookThroughUnavailableError` when that read is pending or failed,
    see `_unread_funds_short_of_minimum`)."""
    views: Mapping[str, lookthrough.FundView] = funds or {}
    built = _v2_book(holdings, views)
    if built is None:
        return None
    rows, total_value, weighted, direct = (built.rows, built.total_value, built.weighted,
                                           built.direct)
    book = built.book
    exp = book.exposures
    if len(exp.positions) < MIN_HOLDINGS:
        return None
    result = breadth.score_breadth(exp)

    largest = min(direct, key=lambda d: (-d.weight, d.ticker))
    sub_scores = [DiversificationSubScoreResponse(
        key=breadth.POSITION_KEY, label=breadth.POSITION_LABEL,
        points=result.position_points, max_points=result.position_max,
        zone=result.position_zone,
        detail=breadth.position_detail(
            largest.ticker, largest.weight,
            entered_positions=len(direct),
            effective_holdings=result.effective_holdings,
            counting_fund_holdings=book.holdings_looked_through,
        ),
    )]
    if result.has_sector_bar:
        sub_scores.append(DiversificationSubScoreResponse(
            key=breadth.SECTOR_KEY, label=breadth.SECTOR_LABEL,
            points=int(result.sector_points or 0), max_points=int(result.sector_max or 0),
            zone=result.sector_zone or breadth.ZONE_FLOOR,
            detail=breadth.sector_detail(exp.known_groups, exp.unknown, exp.excluded),
        ))

    sector_allocations, rolled = lookthrough.rollup(book.display)
    size_acc: Dict[str, List[float]] = {}
    for h, w in weighted:
        size_acc.setdefault(_v2_size_bucket(h), []).append(w)
    size_group = {k: breadth.sorted_sum(v) for k, v in size_acc.items()}

    return PortfolioInsightsResponse(
        score=result.score,
        zone=result.zone,
        effective_holdings=round(result.effective_holdings, 1),
        message=result.message,
        sector_count=sum(1 for v in exp.known_groups.values() if v > 0),
        sub_scores=sub_scores,
        sector_allocations=sector_allocations,
        marketcap_allocations=_sorted_allocations(size_group),
        holdings_count=len(rows),
        total_value=total_value,
        concentration=_concentration_v2(direct, weighted, book.display),
        scoring_version=breadth.SCORING_VERSION,
        look_through=(lookthrough.look_through_response(direct, views, book)
                      if funds is not None else None),
        sector_rollup=rolled,
    )


def _concentration_v2(
    direct: List["lookthrough.DirectHolding"],
    weighted: List[Tuple[PortfolioHoldingResponse, float]],
    display: Mapping[str, float],
) -> Optional[ConcentrationResponse]:
    """Largest / top-3 / top-5 over the ENTERED (merged) holdings; the top sector is the
    largest slice of the look-through Sector map; its industries come from DIRECT stocks
    only (a fund's constituents carry no industry here)."""
    ranked = sorted(((d.ticker, d.weight) for d in direct), key=lambda tw: (-tw[1], tw[0]))
    slices = [(k, v) for k, v in display.items() if v > 0]
    if not ranked or not slices:
        return None
    top_sector, top_weight = min(slices, key=lambda kv: (-kv[1], kv[0]))
    not_sectors = (CRYPTO_BUCKET, OTHER_SECTOR, lookthrough.FUND_BUCKET,
                   *lookthrough.EXCLUDED_BUCKETS)
    industries: List[AllocationResponse] = []
    if top_sector not in not_sectors:
        by_industry: Dict[str, List[float]] = {}
        for h, w in weighted:
            if _v2_kind(h) != "stock" or _v2_group(h) != top_sector:
                continue
            name = OTHER_SECTOR if is_placeholder_text(h.industry) else str(h.industry).strip()
            by_industry.setdefault(name, []).append(w)
        if any(name != OTHER_SECTOR for name in by_industry):
            industries = _sorted_allocations(
                {k: breadth.sorted_sum(v) for k, v in by_industry.items()})

    def _top(k: int) -> float:
        return round(min(100.0, breadth.sorted_sum(w for _, w in ranked[:k]) * 100.0), 1)

    return ConcentrationResponse(
        largest_ticker=ranked[0][0],
        largest_pct=_top(1),
        top3_pct=_top(3),
        top5_pct=_top(5),
        top_sector=top_sector,
        top_sector_pct=round(top_weight * 100.0, 1),
        top_sector_industries=industries,
    )


# ── Service ─────────────────────────────────────────────────────────


class PortfolioPricingUnavailableError(Exception):
    """The quote feed failed for a portfolio that has holdings entered as SHARES.

    Before this existed the failure became ``{}`` prices → those rows fell back to a stored
    value of 0 → dropped → ``200 null`` → iOS showed the first-run "Enter shares or
    amounts" card (and could auto-open the setup sheet) to a user who HAD entered
    everything. Scoring only the dollar-amount rows instead would describe a different
    portfolio. So it is a typed failure: `classify_exception` maps it to FMP_UNAVAILABLE
    (502, "try again"), which every shipped build already shows as "Couldn't load your
    diversification score · Retry". Carries identifiers for the log line, never prices.
    """

    def __init__(self, portfolio_id: str, unpriced: List[str]):
        self.portfolio_id = portfolio_id
        self.unpriced = list(unpriced)
        super().__init__(
            f"quotes unavailable for portfolio={portfolio_id}: "
            f"{len(self.unpriced)} share-based holding(s) could not be priced"
        )


class PortfolioLookThroughUnavailableError(PortfolioPricingUnavailableError):
    """v2: a held fund's composition read is still running or FAILED
    (`portfolio_lookthrough.TRANSIENT_REASONS`), and without it the book holds fewer than
    ``MIN_HOLDINGS`` positions — e.g. a portfolio of only VOO on a cold or failing read.

    ``200 null`` would make the app say "add another ticker" to a user who needs nothing of
    the kind (and the next warm load scores the same book). Same failure class as the quote
    outage above — market data that did not arrive — so it SUBCLASSES it: the insights
    route, the portfolio chat and the digest already catch that one and answer "try again"
    (`classify_exception` → FMP_UNAVAILABLE, the app's "Couldn't load · Retry"). A fund FMP
    has no breakdown for (lasting) never raises this: that book keeps today's ``null``.
    Carries identifiers for the log line, never values."""

    def __init__(self, portfolio_id: str, funds: Mapping[str, str]):
        # `unpriced` stays empty: no quote is missing (the parent's catch sites read it).
        Exception.__init__(
            self,
            f"fund details unavailable for portfolio={portfolio_id}: "
            f"{len(funds)} held fund(s) not read yet ({_fund_reasons_text(funds)})",
        )
        self.portfolio_id = portfolio_id
        self.unpriced = []
        self.funds = dict(funds)


def _fund_reasons_text(funds: Mapping[str, str]) -> str:
    """"VOO: pending, QQQ: unavailable" (at most five, sorted) for the error's message."""
    items = sorted(funds.items())
    text = ", ".join(f"{s}: {r}" for s, r in items[:5])
    return text + (f", +{len(items) - 5} more" if len(items) > 5 else "")


# Holding statuses (`PortfolioHoldingStatusResponse.status`).
STATUS_SCORED = "scored"
STATUS_UNPRICED = "unpriced"
STATUS_ZERO = "zero"
STATUS_NOT_ENTERED = "not_entered"


# Quality mix bounds (see `compute_quality_for_portfolio`).
QUALITY_MAX_HOLDINGS = 10
# At most this many rating BUILDS run for one request at a time. A build holds its slot
# until it ENDS (or the budget does), never freed while the build still runs — when the
# slot was freed at a per-job timeout, one tap on a slow FMP could start 12 builds at once
# (review round 3).
QUALITY_CONCURRENCY = 3
# Cache reads (phase 1, no build, no FMP call) run this many at a time.
QUALITY_PEEK_CONCURRENCY = 6
# How long ONE cache read may take. Kept well under the total budget (a quarter of it,
# pinned by a test). Every rating is first looked up in the caches, ALL of them before any
# build starts, so a warm rating is never queued behind a cold build: when one shared
# queue held both, three slow cold builds at its head held every slot to the deadline and
# the warm ratings behind them — which cost nothing — all read "Not rated" (round 2).
QUALITY_TICKER_TIMEOUT_SECONDS = 5.0
# Builds still running after the request that started them stopped waiting (process-wide:
# the budget ran out, or the request went away). Past this many, a new build is not
# started at all — the rating reads "still loading" at once: the upstream is slow, and
# every such build keeps calling FMP, so starting more would multiply the load. Two
# stalled taps' worth. Cache reads are never held back by it.
QUALITY_MAX_ORPHAN_BUILDS = 6
# The WHOLE rating fan-out's budget, from its first job. Up to 50 jobs (the 5 radar axes x
# 10 holdings; 30 before the radar, 2026-12-11) behind `QUALITY_CONCURRENCY` slots would
# otherwise queue for ~17 x 20 s on a slow FMP, far past the app's request timeout — and the
# user would get "Couldn't load" instead of the promised "Not rated" rows. A job that has not
# finished (or not started) by the deadline is "Not rated". Kept well under the app's
# `.getPortfolioQuality` timeout (45 s in APIEndpoint.swift), which also covers the portfolio
# read and the price read before the fan-out; `test_portfolio_insights_scoring` pins the two
# together. With 50 jobs a cold portfolio reads "still loading" more often: the builds keep
# running and fill the caches the next tap reads.
QUALITY_TOTAL_BUDGET_SECONDS = 20.0
# The three bands portfolio Cay AI chat describes (`portfolio_chat_context._quality_mix`).
# NEVER add Price or Insiders & Ownership here: a portfolio-level valuation band or
# insider-trading blend must not reach a model's own words (owner 2026-12-11). The ONE
# exception, owner 2026-12-12 ("All 5, fixed wording"): the weekly digest shows all five
# `RADAR_AXES` below, but only as code-rendered rows and code-written sentences
# (`portfolio_digest_sentences`) the model picks by id — never words the model writes.
QUALITY_DIMENSIONS: List[Tuple[str, str]] = [
    ("health", "Financial Health"),
    ("growth", "Growth"),
    ("profitability", "Profitability"),
]
# The portfolio Snapshots radar (owner 2026-12-11: "Keep all 5 axes", "Weighted by value"):
# the stock screen's five Snapshot ratings, labels exactly as that screen prints them. A
# superset of `QUALITY_DIMENSIONS`, rated in ONE job set (`compute_quality_for_portfolio`);
# the card, and the weekly digest's fixed sentences (above) — never chat.
RADAR_AXES: List[Tuple[str, str]] = [
    ("profitability", "Profitability"),
    ("growth", "Growth"),
    ("price", "Price"),
    ("health", "Financial Health"),
    ("ownership", "Insiders & Ownership"),
]
# How far below an exact half a float mean may sit and still round up: a mean that is 2.5
# on paper can land at 2.4999999999999996 after the value-share division. Far below any
# real difference between two holdings' weighted ratings.
_LEVEL_HALF_EPSILON = 1e-9
# The stock detail screen's 1-5 names: 5 High, 4 Solid, 3 Moderate, 2 Soft, 1 Low.
QUALITY_BUCKETS: List[Tuple[str, str]] = [
    ("strong", "Solid or High"),
    ("moderate", "Moderate"),
    ("soft", "Soft or Low"),
    ("not_rated", "Not rated"),
]


# A rating not read in time (the budget ran out, the build is still running, or too many
# builds already run): it reads "Not rated" AND is counted in the dimension's `pending`,
# so the app can say "still loading" and offer Refresh — the next tap reads the cache that
# build fills. Distinct from 0 ("no rating": an ETF, a coin, a failed build).
_QUALITY_PENDING = -1


def _quality_bucket(rating: int) -> str:
    if rating >= 4:
        return "strong"
    if rating == 3:
        return "moderate"
    if rating in (1, 2):
        return "soft"
    return "not_rated"


# `growth_snapshot_service`'s degraded mark for a build with no metric value.
_GROWTH_NO_VALUES = "no_values"

# Strong references to every running rating build (the event loop keeps only weak ones, so
# an unreferenced task can vanish mid-build) ...
_QUALITY_BUILDS: Set["asyncio.Task[Any]"] = set()
# ... and the subset nobody waits on any more (the wait timed out or was cancelled). Only
# these log their own ending: a build with a waiter is reported by that waiter.
_QUALITY_ORPHANS: Set["asyncio.Task[Any]"] = set()


def _spawn_quality_build(coro: Any, key: str, ticker: str) -> "asyncio.Task[Any]":
    """Run one rating build as its own task, kept alive until it ends, its ending logged."""
    task = asyncio.ensure_future(coro)
    _QUALITY_BUILDS.add(task)

    def _done(t: "asyncio.Task[Any]") -> None:
        _QUALITY_BUILDS.discard(t)
        orphaned = t in _QUALITY_ORPHANS
        _QUALITY_ORPHANS.discard(t)
        if t.cancelled():
            logger.info(
                "[portfolio_insights] quality build cancelled — dimension=%s ticker=%s",
                key, ticker,
            )
            return
        err = t.exception()   # also marks it retrieved: never "exception never retrieved"
        if err is not None and orphaned:
            logger.warning(
                "[portfolio_insights] quality build failed after its wait gave up — "
                "dimension=%s ticker=%s: %s: %s", key, ticker, type(err).__name__, err,
                exc_info=err,
            )

    task.add_done_callback(_done)
    return task


def _rating_of(snap: Any) -> int:
    """A snapshot's 1-5 rating, or 0 ("no rating") for anything else."""
    rating = getattr(snap, "rating", 0)
    try:
        rating = int(rating)
    except (TypeError, ValueError, OverflowError):
        return 0
    return rating if 1 <= rating <= 5 else 0


def _growth_rated(snap: Any, degraded: Optional[List[str]]) -> Any:
    """Growth answers a build with NO metric value (a statements outage, a recent listing
    with no prior year) with the neutral sentinel 3 and the degraded mark "no_values" —
    health and profitability answer 0 there. Read the mark, or every such company lands in
    "Moderate": a missing number is not a rating."""
    if _GROWTH_NO_VALUES in (degraded or []):
        return snap.model_copy(update={"rating": 0})
    return snap


def _unrated(snap: Any) -> Any:
    """``snap`` with rating 0 ("no rating"), whatever it is."""
    copy = getattr(snap, "model_copy", None)
    if callable(copy):
        return copy(update={"rating": 0})
    return _NoRating()


class _NoRating:
    """A rating-0 stand-in for a value that is not a snapshot model."""

    rating = 0


# A build's status markers that describe the COMPANY, not an outage: "no_values" is a company
# with no metric value to score (a recent listing with no prior year), and
# "health_check:no_metrics" a Health Check that had no metric to measure — both the same on
# every rebuild. This is the report collector's own rule
# (`ticker_report_data_collector._SNAPSHOT_COMPANY_STATE_REASONS`, pinned equal by
# `tests/test_portfolio_insights_scoring.py`): a real outage always adds its own leg marker
# beside them. Any other marker — a failed statement / profile / benchmark leg — or an unknown
# status (None, "status_unknown") is an outage.
_STABLE_STATUS_MARKS = frozenset({_GROWTH_NO_VALUES, "health_check:no_metrics"})


class _DegradedRead:
    """A rating read from a DEGRADED or unknown-status build: ``rating`` exactly as the card
    shows it (0 when the build was zeroed, as `_price_rated` / `_ownership_rated` /
    `_growth_rated` do, else the build's own). `compute_quality_for_portfolio` adds it to
    ``unread_out``, so the weekly digest never compares that point (2026-12-12 review: a
    degraded build read "Not rated" like a stock with none, and faked a rating change)."""

    __slots__ = ("rating",)

    def __init__(self, rating: int) -> None:
        self.rating = rating


def _status_marked(snap: Any, status: Optional[List[str]]) -> Any:
    """``snap`` as read, or a `_DegradedRead` of it when its build's ``status`` is unknown or
    names an outage (`_STABLE_STATUS_MARKS`)."""
    if status is None or any(m not in _STABLE_STATUS_MARKS for m in status):
        return _DegradedRead(_rating_of(snap))
    return snap


def _price_rated(snap: Any, degraded: Optional[List[str]], ticker: str = "?") -> Any:
    """The Price card counts on the radar only when it is CLEAN and JUDGED at least
    `MIN_JUDGED_FOR_PORTFOLIO_RATING` multiples: a degraded or unknown build is unrated
    (`["status_unknown"]` and ``None`` included — fail closed), and so is a card whose
    composite is mostly the neutral 3 an unjudged multiple votes (a loss-maker with no P/E,
    thin peers): a missing number is not a rating, as `_growth_rated`."""
    from app.services.valuation_snapshot_service import (
        MIN_JUDGED_FOR_PORTFOLIO_RATING,
        judged_multiple_count,
    )

    if _rating_of(snap) == 0:
        return snap
    if degraded is None or degraded:
        logger.info(
            "[portfolio_insights] radar Price not rated — build status %s — ticker=%s",
            degraded, ticker,
        )
        return _unrated(snap)
    judged = judged_multiple_count(snap)
    if judged < MIN_JUDGED_FOR_PORTFOLIO_RATING:
        logger.info(
            "[portfolio_insights] radar Price not rated — %d of 5 multiples judged (< %d; the "
            "card's rating %s is mostly neutral votes) — ticker=%s",
            judged, MIN_JUDGED_FOR_PORTFOLIO_RATING, _rating_of(snap), ticker,
        )
        return _unrated(snap)
    return snap


# The ownership card's insider-flow row and the "—" it prints when the insider fetch failed
# (`ownership_snapshot_service._compute_from_holders`).
_OWNERSHIP_INSIDER_ROW = "Insider Activity (12M)"
_OWNERSHIP_NO_VALUE = "—"


def _ownership_rated(snap: Any, status: Optional[List[str]], ticker: str = "?") -> Any:
    """The Insiders & Ownership card counts on the radar only when its status is ``[]``
    (a complete holders build, or a Supabase row — only complete builds are stored). Any
    degraded holders source — an insider-fetch outage among them, which the card scores as
    "no activity" (a neutral 3 on its heaviest factor) — or an unknown status is unrated. As
    a second, independent check, an insider-flow row printing "—" (no value) is unrated too."""
    if _rating_of(snap) == 0:
        return snap
    if status is None or status:
        logger.info(
            "[portfolio_insights] radar Insiders & Ownership not rated — build status %s — "
            "ticker=%s", status, ticker,
        )
        return _unrated(snap)
    for metric in getattr(snap, "metrics", None) or []:
        if (getattr(metric, "name", None) == _OWNERSHIP_INSIDER_ROW
                and getattr(metric, "value", None) == _OWNERSHIP_NO_VALUE):
            logger.warning(
                "[portfolio_insights] radar Insiders & Ownership not rated — a CLEAN status "
                "but the insider-flow row reads %r — ticker=%s",
                _OWNERSHIP_NO_VALUE, ticker,
            )
            return _unrated(snap)
    return snap


def _axis_level(mean: float) -> int:
    """The server's 1-5 band of an UNROUNDED weighted mean, rounded half UP (2.5 → 3,
    3.5 → 4, 4.5 → 5) — never Python's `round`, which sends halves to the even number."""
    return max(1, min(5, math.floor(mean + 0.5 + _LEVEL_HALF_EPSILON)))


def _radar_axes(
    holdings: List[Tuple[str, float]], ratings: Mapping[Tuple[str, str], int],
) -> Tuple[List[QualityAxisResponse], float]:
    """(one `QualityAxisResponse` per `RADAR_AXES` entry, the share of the considered value
    rated on at least one axis). Pure.

    ``holdings`` = every considered holding as (UPPERCASE ticker, value share of the
    considered total — the dimension buckets' weights); ``ratings`` = (axis key, ticker) →
    1-5, 0 (no rating) or `_QUALITY_PENDING`; a missing entry (a fund, a coin) is 0.

    Per axis: ``score`` = the value-weighted mean over RATED holdings only (pending and
    unrated left out of both sums; a weight that is not a finite positive number is skipped),
    2 dp; ``level`` = `_axis_level` of the unrounded mean; both None / 0 when nothing is
    rated. ``rated_value_pct`` = the rated weights' sum (1 dp)."""
    def _usable(w: float) -> bool:
        return isinstance(w, (int, float)) and math.isfinite(w) and w > 0

    def _pct(w: float) -> float:
        return round(w * 100.0, 1) if _usable(w) else 0.0

    order = sorted(holdings, key=lambda tw: (-(tw[1] if _usable(tw[1]) else 0.0), tw[0]))
    axes: List[QualityAxisResponse] = []
    rated_anywhere: Set[int] = set()
    for key, label in RADAR_AXES:
        rows: List[QualityAxisHoldingResponse] = []
        weights: List[float] = []
        products: List[float] = []
        pending = 0
        for idx, (ticker, w) in enumerate(order):
            raw = ratings.get((key, ticker), 0)
            is_pending = raw == _QUALITY_PENDING
            rating = raw if isinstance(raw, int) and 1 <= raw <= 5 else 0
            pending += 1 if is_pending else 0
            rows.append(QualityAxisHoldingResponse(
                ticker=ticker, weight_pct=_pct(w), rating=rating, pending=is_pending,
            ))
            if rating and _usable(w):
                weights.append(w)
                products.append(w * rating)
                rated_anywhere.add(idx)
        total_w = math.fsum(weights)
        if weights and total_w > 0:
            mean = math.fsum(products) / total_w
            score: Optional[float] = round(mean, 2)
            level = _axis_level(mean)
        else:
            score, level = None, 0
        axes.append(QualityAxisResponse(
            key=key, label=label, score=score, level=level,
            rated_value_pct=round(total_w * 100.0, 1) if weights else 0.0,
            pending=pending, holdings=rows,
        ))
    radar_rated = math.fsum(order[i][1] for i in rated_anywhere)
    return axes, round(radar_rated * 100.0, 1)


def _orphan_quality_build(task: "asyncio.Task[Any]") -> None:
    """Mark a build nobody waits on any more (it keeps running; see `_spawn_quality_build`)."""
    if not task.done():
        _QUALITY_ORPHANS.add(task)


#: How long a portfolio entered only as dollar amounts waits for the quote feed.
_AMOUNT_PRICE_SECONDS = 5.0
#: Quote reads that outlived that wait: kept referenced so they finish and fill the caches.
_price_reads: Set["asyncio.Task[Any]"] = set()


@dataclass
class _PortfolioRead:
    """One read of a portfolio: the valued holdings plus every ticker's status."""

    holdings: List[PortfolioHoldingResponse] = field(default_factory=list)
    # ticker → status for EVERY portfolio_items row, in the stored order.
    statuses: Dict[str, str] = field(default_factory=dict)
    # UPPERCASE tickers whose quote is missing because the feed itself failed (not "a
    # symbol had no quote"). Only those make an unpriced share row an outage.
    pricing_failed: FrozenSet[str] = field(default_factory=frozenset)
    # ticker → (typed, now) for each holding entered as dollars that follows the price. Empty
    # while `portfolio_live_amounts` is off or unreadable (the amount then counts as typed).
    live_amounts: Dict[str, Tuple[float, float]] = field(default_factory=dict)

    def outage_unpriced(self) -> List[str]:
        """Share rows left without a value BY AN OUTAGE (in stored order)."""
        return [
            t for t, s in self.statuses.items()
            if s == STATUS_UNPRICED and t.strip().upper() in self.pricing_failed
        ]


# (ticker, field) pairs whose FMP profile was fetched and had NO usable value for that
# field (an ETF has no sector; a thin listing has no cap). Without this every insights load
# re-asked FMP for the same rows forever. Keyed PER FIELD, and only on what the PROFILE
# lacked — never on what a row lacks: the memo is process-wide, and a row that is missing a
# value FMP does have (its write-back failed, or another user's add-time fetch failed) must
# still be filled. Process-local and bounded; a FAILED fetch is never recorded (that is
# transient and must be retried).
_PROFILE_CHECKED_TTL_SECONDS = 24 * 3600
_PROFILE_CHECKED_MAX = 5000
_profile_checked: Dict[str, float] = {}
_MEMO_FIELDS = ("sector", "market_cap")


def _memo_key(ticker: str, column: str) -> str:
    return f"{ticker.strip().upper()}|{column}"


def _recently_checked(ticker: str, column: str, now: Optional[float] = None,
                      ttl: Optional[float] = None) -> bool:
    """Checked within ``ttl`` seconds (default `_PROFILE_CHECKED_TTL_SECONDS`)."""
    key = _memo_key(ticker, column)
    stamp = _profile_checked.get(key)
    if stamp is None:
        return False
    now = time.time() if now is None else now
    if now - stamp > (_PROFILE_CHECKED_TTL_SECONDS if ttl is None else ttl):
        _profile_checked.pop(key, None)
        return False
    return True


def _row_needs(row: dict) -> List[str]:
    """The memoised fields this row is missing."""
    out = []
    if not row.get("sector"):
        out.append("sector")
    if row.get("market_cap") is None:
        out.append("market_cap")
    return out


# Memo field for "this sectorless row's FMP profile is not a fund" (v2 heal, see
# `_enrich_missing`).
_FUND_MEMO_FIELD = "fund"


# Memo field for "the shared `company_profile_cache` HAS this SECTORED "Stock"-default
# row's profile and it is not an ETF, and no ETF data names it a fund" (v2 heal, see
# `_heal_funds_from_profile_cache`): not asked again for a day.
_FUND_CACHE_MEMO_FIELD = "fund_cache"
# Memo field for "no zero-FMP source knows this row yet" (no cached profile, no ETF data):
# NOT "not an ETF" — a later overview / ETF-screen / chat read may fill a source — only a
# short backoff, so a held stock nobody has opened is not re-read on every load.
_FUND_CACHE_MISS_MEMO_FIELD = "fund_cache_miss"
_FUND_CACHE_MISS_TTL_SECONDS = 3600


@dataclass(frozen=True)
class _FundEvidence:
    """What the zero-FMP sources say about sectored "Stock"-default rows."""

    etfs: FrozenSet[str]            # a source says fund: heal to "etf"
    not_etfs: FrozenSet[str]        # a cached profile exists, not an ETF, no source says fund
    complete: bool = True           # every source answered (False → memoise nothing)


def _stored_as_default_stock(row: dict) -> bool:
    """Stored with the capitalised "Stock" column default (or nothing): an ETF added before
    the add-time writers stored "etf" (2026-09-11 / 2026-12) still looks like this. A
    lower-case "stock" was WRITTEN — declared by the app, or derived by `POST /watchlist`
    when its profile read did not say "fund" — and a declared class is never overridden
    (the add-time writers' rule), so it is never healed (the design's rule: None, "" or
    "Stock")."""
    raw = row.get("asset_type")
    return raw is None or (isinstance(raw, str) and raw.strip() in ("", "Stock"))


def _needs_fund_check(row: dict) -> bool:
    """A "Stock"-default row with no sector: asked of its FMP profile (`isEtf` / `isFund`)
    in the same fetch that fills the sector."""
    return _stored_as_default_stock(row) and not row.get("sector")


def _needs_cached_fund_check(row: dict) -> bool:
    """A "Stock"-default row that HAS a sector — an ETF's FMP profile often carries one
    (its issuer's "Financial Services"), written here or by the tracking backfill before
    the heal existed. Never asked of FMP (that would be a profile call per held stock a
    day); checked against the shared `company_profile_cache` and the ETF screen's cached
    data instead (0 FMP calls, `_cached_etf_tickers`)."""
    return (_stored_as_default_stock(row) and bool(row.get("sector"))
            and resolve_asset_class(str(row.get("ticker") or ""), row.get("asset_type"))
            .lower() == "stock")


def _profile_lacks(profile: dict) -> List[str]:
    """The memoised fields this FMP profile has no usable value for (the same tests the
    write path applies: a placeholder sector, a missing / zero / unparsable cap)."""
    out = []
    if is_placeholder_text(profile.get("sector")):
        out.append("sector")
    mc = profile.get("marketCap") or profile.get("mktCap")
    try:
        if not mc or float(mc) <= 0:
            out.append("market_cap")
    except (TypeError, ValueError):
        out.append("market_cap")
    return out


def _mark_checked(keys: List[str], now: Optional[float] = None) -> None:
    """Record `_memo_key` keys as checked now (bounded: expired first, then the oldest)."""
    now = time.time() if now is None else now
    if len(_profile_checked) + len(keys) > _PROFILE_CHECKED_MAX:
        for key, stamp in list(_profile_checked.items()):
            if now - stamp > _PROFILE_CHECKED_TTL_SECONDS:
                _profile_checked.pop(key, None)
        # Still full: drop the oldest so the map stays bounded.
        overflow = len(_profile_checked) + len(keys) - _PROFILE_CHECKED_MAX
        if overflow > 0:
            for key, _ in sorted(_profile_checked.items(), key=lambda kv: kv[1])[:overflow]:
                _profile_checked.pop(key, None)
    for key in keys:
        _profile_checked[key] = now


class PortfolioInsightsService:
    """Compute the Portfolio Insights payload for a user."""

    async def get_holdings(
        self, user_id: str
    ) -> List[PortfolioHoldingResponse]:
        """Fetch portfolio holdings — watchlist rows the user opted into the
        portfolio by setting ``shares`` or ``market_value``.

        Rows missing ``sector`` / ``market_cap`` are lazy-enriched from the FMP
        company profile (and written back). For rows with ``shares`` set,
        ``market_value`` is recomputed from the current FMP price.
        """
        sb = get_supabase()
        result = (
            (await sb_exec(
                sb.table("watchlist_items")
                .select("*")
                .eq("user_id", user_id)
            ))
        )
        rows = result.data or []
        if not rows:
            return []

        # Keep only rows the user opted into the portfolio.
        rows = [
            r for r in rows
            if r.get("shares") is not None or float(r.get("market_value") or 0) > 0
        ]
        if not rows:
            return []

        # Fill in missing sector / market_cap / industry / beta from FMP.
        await self._enrich_missing(user_id, rows)

        # Refresh prices for share-based rows in one parallel batch.
        share_tickers = [r["ticker"] for r in rows if r.get("shares")]
        price_map = await self._fetch_prices(share_tickers)

        out: List[PortfolioHoldingResponse] = []
        for row in rows:
            stored_value = float(row.get("market_value") or 0)
            shares = row.get("shares")
            if shares and row["ticker"] in price_map:
                market_value = float(shares) * price_map[row["ticker"]]
            else:
                market_value = stored_value

            mc = row.get("market_cap")
            beta = row.get("beta")
            out.append(
                PortfolioHoldingResponse(
                    id=str(row["id"]),
                    ticker=row["ticker"],
                    company_name=row.get("company_name") or row["ticker"],
                    market_value=market_value,
                    shares=float(shares) if shares is not None else None,
                    sector=row.get("sector"),
                    asset_type=row.get("asset_type") or "Stock",
                    country=row.get("country") or "US",
                    market_cap=float(mc) if mc is not None else None,
                    industry=row.get("industry"),
                    beta=float(beta) if beta is not None else None,
                )
            )
        out.sort(key=lambda h: h.market_value, reverse=True)
        return out

    async def compute_insights(
        self, user_id: str
    ) -> Optional[PortfolioInsightsResponse]:
        """Fetch the user's flat watchlist holdings and score them. ``None``
        when there are fewer than ``MIN_HOLDINGS`` positions or non-positive
        total value. (Legacy watchlist-scoped path.)"""
        holdings = await self.get_holdings(user_id)
        return score_holdings(holdings)

    async def get_portfolio_holdings(
        self, user_id: str, portfolio_id: str
    ) -> List[PortfolioHoldingResponse]:
        """Holdings for ONE named portfolio: per-portfolio shares / market_value
        from ``portfolio_items`` (each valued at the live price: shares x price, or the typed
        amount grown with it — `portfolio_live_amounts`) joined with the metadata (sector / market_cap /
        country / beta) on the user's ``watchlist_items`` rows, which are
        lazy-enriched from the FMP profile when missing."""
        return (await self._read_portfolio(user_id, portfolio_id)).holdings

    async def _read_portfolio(
        self, user_id: str, portfolio_id: str, *, enrich: bool = True,
    ) -> _PortfolioRead:
        """`get_portfolio_holdings` plus every ticker's status and whether the quote
        feed failed. Reads ONLY this portfolio's ``portfolio_items`` (the metadata join on
        ``watchlist_items`` labels a ticker; it never adds or removes one).

        ``enrich=False`` skips the FMP profile backfill: the quality mix reads none of the
        fields it fills (sector, industry, market cap, beta, country), and that backfill
        runs before the quality budget starts, with no time limit of its own."""
        sb = get_supabase()
        items, bases = await asyncio.gather(
            sb_exec(
                sb.table("portfolio_items")
                .select("ticker,shares,market_value")
                .eq("portfolio_id", portfolio_id)
            ),
            live.read_bases(sb, portfolio_id),
        )
        item_rows = items.data or []
        read = _PortfolioRead()
        for r in item_rows:
            ticker = str(r.get("ticker") or "").strip()
            if not ticker or ticker in read.statuses:
                continue
            read.statuses[ticker] = STATUS_NOT_ENTERED

        # Only rows the user actually entered a holding value for.
        holdings_rows = [
            r for r in item_rows
            if r.get("ticker")
            and (r.get("shares") is not None or float(r.get("market_value") or 0) > 0)
        ]
        if not holdings_rows:
            return read

        tickers = [r["ticker"].upper() for r in holdings_rows]
        meta_rows = (
            (await sb_exec(
                sb.table("watchlist_items")
                .select("*")
                .eq("user_id", user_id)
                .in_("ticker", tickers)
            ))
            .data
            or []
        )
        # Enrich missing sector / market_cap / etc. (mutates rows + writes back).
        if enrich:
            await self._enrich_missing(user_id, meta_rows)
        meta_by_ticker = {m["ticker"].upper(): m for m in meta_rows}

        share_tickers = [r["ticker"] for r in holdings_rows if r.get("shares")]
        # Entered as dollars. `bases` None (off / unreadable) = counted as typed, no quote read.
        entered = {} if bases is None else {
            str(r["ticker"]).strip().upper(): float(r["market_value"])
            for r in holdings_rows
            if not r.get("shares") and math.isfinite(float(r.get("market_value") or 0))
            and float(r.get("market_value") or 0) > 0
        }
        price_map, failed = await self._fetch_holding_prices(share_tickers, list(entered))
        read.pricing_failed = failed
        amounts = await live.live_amounts(
            sb, portfolio_id, entered, price_map, bases) if entered else {}

        out: List[PortfolioHoldingResponse] = []
        for r in holdings_rows:
            ticker = r["ticker"]
            meta = meta_by_ticker.get(ticker.upper(), {})
            shares = r.get("shares")
            stored_value = float(r.get("market_value") or 0)
            if shares and ticker in price_map:
                market_value = float(shares) * price_map[ticker]
            elif (worth := amounts.get(str(ticker).strip().upper())) is not None:
                market_value = worth
                read.live_amounts[ticker] = (stored_value, worth)
            else:
                market_value = stored_value

            if market_value > 0 and math.isfinite(market_value):
                read.statuses[ticker] = STATUS_SCORED
            elif shares and float(shares) > 0 and ticker not in price_map:
                read.statuses[ticker] = STATUS_UNPRICED
            else:
                read.statuses[ticker] = STATUS_ZERO

            mc = meta.get("market_cap")
            beta = meta.get("beta")
            out.append(
                PortfolioHoldingResponse(
                    id=f"{portfolio_id}:{ticker}",
                    ticker=ticker,
                    company_name=meta.get("company_name") or ticker,
                    market_value=market_value,
                    shares=float(shares) if shares is not None else None,
                    sector=meta.get("sector"),
                    asset_type=meta.get("asset_type") or "Stock",
                    country=meta.get("country") or "US",
                    market_cap=float(mc) if mc is not None else None,
                    industry=meta.get("industry"),
                    beta=float(beta) if beta is not None else None,
                )
            )
        out.sort(key=lambda h: h.market_value, reverse=True)
        read.holdings = out
        return read

    async def compute_insights_for_portfolio(
        self, user_id: str, portfolio_id: str
    ) -> Optional[PortfolioInsightsResponse]:
        """Score one named portfolio's holdings. ``None`` when it has fewer than
        ``MIN_HOLDINGS`` priced positions. This is the path the iOS app uses —
        it matches exactly what the user enters in the config sheet.

        Raises `PortfolioPricingUnavailableError` when the quote feed failed and a
        share-based holding therefore has no value: a score over the remaining rows would
        describe a different portfolio, and ``null`` would read as "nothing entered". v2
        raises its subclass `PortfolioLookThroughUnavailableError` when the book is short of
        the minimum only because a held fund's read is pending or failed: ``null`` would
        read as "add another ticker"."""
        read = await self._read_portfolio(user_id, portfolio_id)
        outage = read.outage_unpriced()
        if outage:
            logger.warning(
                "[portfolio_insights] quote feed down — refusing to score portfolio=%s "
                "user=%s with %d share-based holding(s) unpriced by the outage: %s",
                portfolio_id, user_id, len(outage), outage[:10],
            )
            raise PortfolioPricingUnavailableError(portfolio_id, outage)
        unpriced = [t for t, s in read.statuses.items() if s == STATUS_UNPRICED]
        if unpriced:
            # Not an outage: these symbols simply have no quote (an index or commodity
            # entered as shares). They are named on the card; logged for support.
            logger.info(
                "[portfolio_insights] portfolio=%s: %d holding(s) entered as shares have "
                "no quote and are left out: %s", portfolio_id, len(unpriced), unpriced[:10],
            )

        if not settings.PORTFOLIO_SCORING_V2_ENABLED:
            # v1, byte for byte: no fund is read.
            result = score_holdings(read.holdings)
            if result is None:
                return None
            return self._with_statuses(result, read)

        funds = await self._look_through_funds(
            read, user_id=user_id, portfolio_id=portfolio_id)
        result = score_holdings(read.holdings, funds=funds)
        if result is None:
            waiting = _unread_funds_short_of_minimum(read.holdings, funds)
            if waiting:
                logger.warning(
                    "[portfolio_insights] portfolio=%s user=%s is below %d positions only "
                    "because %d fund(s) were not read (pending or failed) — answering "
                    "'try again', never null: %s", portfolio_id, user_id, MIN_HOLDINGS,
                    len(waiting), dict(sorted(waiting.items())[:10]),
                )
                raise PortfolioLookThroughUnavailableError(portfolio_id, waiting)
            return None
        return self._with_statuses(result, read, funds=funds)

    @staticmethod
    def _fund_composition_source() -> "lookthrough.CompositionSource":
        """The fund reader (a seam for tests): `ETFService.get_fund_composition`, which
        never raises and reads only the ETF screen's shared `fundamentals` section."""
        from app.services.etf_service import get_etf_service

        return get_etf_service().get_fund_composition

    @staticmethod
    def _fund_composition_peek(
        source: Any,
    ) -> Optional["lookthrough.CompositionPeek"]:
        """The memory-only peek of the SAME reader ``source`` is bound to
        (`ETFService.peek_fund_composition`), or None. Derived from the source rather than
        a second seam, so a test that stubs the source never reads the real ETF cache."""
        owner = getattr(source, "__self__", None)
        peek = getattr(owner, "peek_fund_composition", None) if owner is not None else None
        return peek if callable(peek) else None

    async def _look_through_funds(
        self, read: _PortfolioRead, *, user_id: str, portfolio_id: str,
    ) -> Dict[str, "lookthrough.FundView"]:
        """Read the held funds' compositions (largest first, at most
        ``PORTFOLIO_LOOKTHROUGH_MAX_FUNDS``; the rest stay whole as ``not_checked``), all
        under one budget. Never raises (except the caller's cancellation)."""
        values: Dict[str, List[float]] = {}
        for h in read.holdings:
            mv = h.market_value
            if (isinstance(mv, bool) or not isinstance(mv, (int, float))
                    or not math.isfinite(mv) or mv <= 0 or not _is_fund(h)):
                continue
            values.setdefault(str(h.ticker or "").strip().upper(), []).append(mv)
        if not values:
            return {}
        ranked = sorted(values, key=lambda s: (-breadth.sorted_sum(values[s]), s))
        cap = max(0, int(settings.PORTFOLIO_LOOKTHROUGH_MAX_FUNDS))
        chosen, skipped = ranked[:cap], ranked[cap:]
        started = time.monotonic()
        views: Dict[str, lookthrough.FundView] = {}
        if chosen:
            try:
                source = self._fund_composition_source()
                views = await lookthrough.read_funds(
                    chosen, source,
                    budget_seconds=lookthrough.LOOKTHROUGH_BUDGET_SECONDS,
                    peek=self._fund_composition_peek(source),
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:  # read_funds never raises; a bug must not cost the score
                logger.exception(
                    "[portfolio_insights] look-through failed — portfolio=%s user=%s "
                    "funds=%s: %s: %s", portfolio_id, user_id, chosen, type(e).__name__, e,
                )
                views = {s: lookthrough.not_read(s, lookthrough.REASON_UNAVAILABLE)
                         for s in chosen}
        for s in skipped:
            views[s] = lookthrough.not_read(s, lookthrough.REASON_NOT_CHECKED)
        counts = lookthrough.summarize(views)
        logger.info(
            "[portfolio_insights] look-through portfolio=%s user=%s funds=%d %s in %.2fs",
            portfolio_id, user_id, len(views), counts, time.monotonic() - started,
        )
        if skipped:
            logger.info(
                "[portfolio_insights] portfolio=%s: %d fund(s) past the look-through cap "
                "of %d kept whole: %s", portfolio_id, len(skipped), cap, skipped[:10],
            )
        not_read = [s for s, fv in views.items() if lookthrough.is_transient_reason(fv.reason)]
        if not_read:
            logger.warning(
                "[portfolio_insights] portfolio=%s user=%s: %d fund(s) not read for this "
                "answer (kept whole, status partial): %s", portfolio_id, user_id,
                len(not_read), {s: views[s].reason for s in not_read[:10]},
            )
        return views

    @staticmethod
    def _with_statuses(
        result: PortfolioInsightsResponse, read: _PortfolioRead,
        funds: Optional[Mapping[str, "lookthrough.FundView"]] = None,
    ) -> PortfolioInsightsResponse:
        """Attach `computed_at` and the per-ticker status list to a scored answer.
        ``funds`` given = a v2 answer: each row's sector / size use the v2 buckets."""
        scored = [h for h in read.holdings if h.market_value and h.market_value > 0]
        total = sum(h.market_value for h in scored)
        weight_by_ticker: Dict[str, float] = {}
        bucket_by_ticker: Dict[str, Tuple[str, str]] = {}
        for h in scored:
            weight_by_ticker[h.ticker] = (h.market_value / total) if total > 0 else 0.0
            if funds is None:
                bucket_by_ticker[h.ticker] = (_sector_bucket(h), _size_bucket(h))
            else:
                bucket_by_ticker[h.ticker] = (_v2_sector_bucket(h, funds), _v2_size_bucket(h))

        rows: List[PortfolioHoldingStatusResponse] = []
        for ticker, status in read.statuses.items():
            if status == STATUS_SCORED and ticker in weight_by_ticker:
                sector, size = bucket_by_ticker[ticker]
                typed, now = read.live_amounts.get(ticker, (None, None))
                rows.append(PortfolioHoldingStatusResponse(
                    ticker=ticker, status=status,
                    weight=round(weight_by_ticker[ticker] * 100.0, 1),
                    sector=sector, size=size,
                    entered_amount=typed, value_now=None if now is None else round(now, 2),
                ))
            else:
                rows.append(PortfolioHoldingStatusResponse(
                    ticker=ticker,
                    status=STATUS_ZERO if status == STATUS_SCORED else status,
                ))
        # Scored rows largest first, then the rest by ticker: the card lists them in this order.
        rows.sort(key=lambda r: (r.status != STATUS_SCORED, -(r.weight or 0.0), r.ticker))
        return result.model_copy(update={
            "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "holdings": rows,
        })

    # ── Quality mix (on demand: GET /portfolios/{id}/insights/quality) ──

    async def compute_quality_for_portfolio(
        self, user_id: str, portfolio_id: str,
        *, unread_out: Optional[Set[Tuple[str, str]]] = None,
    ) -> Optional[PortfolioQualityResponse]:
        """The portfolio's value-weighted mix of the per-company snapshot ratings — the
        same 1-5 ratings the stock detail screen shows. ``dimensions``: the Financial Health
        / Growth / Profitability bands (`QUALITY_DIMENSIONS`); ``axes``: the five-axis
        Snapshots radar (`RADAR_AXES`, adding Price and Insiders & Ownership — the card, and
        the weekly digest through code-written sentences only; never chat), each a
        value-weighted mean over the RATED holdings (`_radar_axes`). Both come from ONE set of
        ratings. ``None`` when fewer than ``MIN_HOLDINGS`` holdings are scored.

        ``unread_out``: when given, every (axis key, ticker) whose build FAILED, or whose
        rating came from a DEGRADED or unknown-status build (`_status_marked`), is added to
        it. The answer reads a failed rating 0 ("Not rated"), exactly like a stock that has
        none, and a degraded build's as that build rated it, so only this set tells them
        apart (the weekly digest never compares an axis with one: a failed or degraded read
        would fake a change).

        Bounded on purpose (the owner weighs FMP volume as a cost): only the
        ``QUALITY_MAX_HOLDINGS`` largest scored holdings are rated, only companies (an
        ETF, coin, index or commodity has no such rating → "Not rated"), the whole
        fan-out under ``QUALITY_TOTAL_BUDGET_SECONDS``. Two phases:

        1. Every rating is looked up in the snapshot services' caches (memory, then
           Supabase — `peek_*_snapshot_with_status`): no build, no FMP call, never held
           back by the bounds below, so a warm rating is never queued behind a cold build.
        2. Only the misses are BUILT, largest holding first, at most
           ``QUALITY_CONCURRENCY`` at once for this request — each holds its slot until
           it ends — and none at all while ``QUALITY_MAX_ORPHAN_BUILDS`` earlier builds
           still run with nobody waiting. A build goes through the service's own
           in-flight dedup (it may join the stock overview's build).

        A rating that fails is "Not rated" — never "Soft": a missing number is not a weak
        company. One not read in time is "Not rated" too, and counted in its dimension's
        ``pending`` (the app offers Refresh; its build keeps running and fills the cache).
        """
        read = await self._read_portfolio(user_id, portfolio_id, enrich=False)
        outage = read.outage_unpriced()
        if outage:
            logger.warning(
                "[portfolio_insights] quote feed down — refusing the quality mix for "
                "portfolio=%s user=%s: %s", portfolio_id, user_id, outage[:10],
            )
            raise PortfolioPricingUnavailableError(portfolio_id, outage)

        scored = [h for h in read.holdings if h.market_value and h.market_value > 0
                  and math.isfinite(h.market_value)]
        if len(scored) < MIN_HOLDINGS:
            return None
        total = sum(h.market_value for h in scored)
        if total <= 0:
            return None
        scored.sort(key=lambda h: (-h.market_value, str(h.ticker).upper()))
        considered = scored[:QUALITY_MAX_HOLDINGS]
        considered_total = sum(h.market_value for h in considered)

        raters = self._quality_raters()
        peekers = self._quality_peekers()
        peek_sem = asyncio.Semaphore(QUALITY_PEEK_CONCURRENCY)
        sem = asyncio.Semaphore(QUALITY_CONCURRENCY)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + QUALITY_TOTAL_BUDGET_SECONDS
        # A failed cache read is logged by the snapshot service itself, and since the round-5
        # review a peek RAISES it (the digest must tell "could not read" from "not computed"),
        # so one outage reaches this card's peek once per (holding, axis) — up to 50 per call.
        # Only the FIRST such failure carries its traceback; the rest are one line each
        # (round-6 review: 50 tracebacks per request for one Supabase outage).
        traced: List[bool] = [False]

        def _noted(key: str, ticker: str, snap: Any) -> int:
            """``snap``'s rating; a `_DegradedRead` (a degraded or unknown-status build) is
            also added to ``unread_out``: the card shows its rating as before, the digest
            never compares it (2026-12-12 review)."""
            if isinstance(snap, _DegradedRead) and unread_out is not None:
                unread_out.add((key, ticker))
            return _rating_of(snap)

        async def _peek(key: str, ticker: str) -> Optional[int]:
            """Phase 1: the rating a cache already holds, else ``None`` (a miss)."""
            async with peek_sem:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return None
                try:
                    snap = await asyncio.wait_for(
                        peekers[key](ticker),
                        timeout=min(QUALITY_TICKER_TIMEOUT_SECONDS, remaining),
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 — a miss: phase 2 builds it, logged
                    trace = not isinstance(e, asyncio.TimeoutError) and not traced[0]
                    if trace:
                        traced[0] = True
                    logger.warning(
                        "[portfolio_insights] quality cache read failed — building instead "
                        "— dimension=%s ticker=%s portfolio=%s: %s: %s",
                        key, ticker, portfolio_id, type(e).__name__, e,
                        exc_info=e if trace else None,
                    )
                    return None
            return None if snap is None else _noted(key, ticker, snap)

        async def _build(key: str, ticker: str) -> int:
            """Phase 2: build one missing rating, within the bounds."""
            async with sem:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    logger.warning(
                        "[portfolio_insights] quality rating not built — budget of %.0fs "
                        "spent — dimension=%s ticker=%s portfolio=%s",
                        QUALITY_TOTAL_BUDGET_SECONDS, key, ticker, portfolio_id,
                    )
                    return _QUALITY_PENDING
                if len(_QUALITY_ORPHANS) >= QUALITY_MAX_ORPHAN_BUILDS:
                    logger.warning(
                        "[portfolio_insights] quality rating not built — %d earlier builds "
                        "still running with nobody waiting (slow upstream) — dimension=%s "
                        "ticker=%s portfolio=%s",
                        len(_QUALITY_ORPHANS), key, ticker, portfolio_id,
                    )
                    return _QUALITY_PENDING
                # The build runs as its OWN task and only the wait is bounded: the snapshot
                # getters build in the caller's frame and share that build with every
                # joiner (the stock overview, a report, a chat tool), so cancelling it here
                # would fail all of them and throw away the FMP calls already made. Left
                # running past the budget, it fills the caches the next tap reads.
                build = _spawn_quality_build(raters[key](ticker), key, ticker)
                try:
                    # The slot is held until the build ENDS (or the budget does): this
                    # request never has more than `QUALITY_CONCURRENCY` builds running.
                    snap = await asyncio.wait_for(asyncio.shield(build), timeout=remaining)
                except asyncio.CancelledError:
                    # The request went away; the build carries on (and logs its own end) —
                    # unless it ended in this same loop pass, before the shield's outer
                    # future did: it is never orphaned then, so log a failure it raised here.
                    if build.done() and not build.cancelled() and build.exception() is not None:
                        err = build.exception()
                        logger.warning(
                            "[portfolio_insights] quality build failed as its request went "
                            "away — dimension=%s ticker=%s portfolio=%s: %s: %s",
                            key, ticker, portfolio_id, type(err).__name__, err, exc_info=err,
                        )
                    _orphan_quality_build(build)
                    raise
                except Exception as e:  # noqa: BLE001 — every failure is "not rated", logged
                    if isinstance(e, asyncio.TimeoutError) and not build.done():
                        _orphan_quality_build(build)
                        logger.warning(
                            "[portfolio_insights] quality rating still building at the "
                            "budget — reads as pending — dimension=%s ticker=%s "
                            "portfolio=%s", key, ticker, portfolio_id,
                        )
                        return _QUALITY_PENDING
                    if (isinstance(e, asyncio.TimeoutError) and build.done()
                            and not build.cancelled()):
                        # The build ended in the SAME loop pass as the deadline: the
                        # shield's outer future resolves one pass later, so `wait_for`
                        # timed out on a finished build. Its own outcome is the answer —
                        # a rating it read is never "Not rated", and a failure it raised is
                        # the one logged (not the TimeoutError).
                        own = build.exception()
                        if own is None:
                            return _noted(key, ticker, build.result())
                        e = own
                    logger.warning(
                        "[portfolio_insights] quality rating unavailable — dimension=%s "
                        "ticker=%s portfolio=%s: %s: %s",
                        key, ticker, portfolio_id, type(e).__name__, e, exc_info=e,
                    )
                    if unread_out is not None:
                        unread_out.add((key, ticker))
                    return 0
            return _noted(key, ticker, snap)

        rateable = [h for h in considered if snapshot_rateable(h.ticker, h.asset_type)]
        # Largest holding first, all of its axes together: when the budget ends part-way,
        # what was rated is the value that matters most. ONE job set for the radar's five
        # axes; the three dimensions read the same ratings.
        jobs = [(key, str(h.ticker).upper()) for h in rateable for key, _ in RADAR_AXES]
        peeked = await asyncio.gather(*[_peek(k, t) for k, t in jobs])
        ratings: Dict[Tuple[str, str], int] = {
            job: r for job, r in zip(jobs, peeked) if r is not None
        }
        misses = [job for job, r in zip(jobs, peeked) if r is None]
        built = await asyncio.gather(*[_build(k, t) for k, t in misses])
        ratings.update(zip(misses, built))

        dimensions: List[QualityDimensionResponse] = []
        for key, label in QUALITY_DIMENSIONS:
            grouped: Dict[str, List[Tuple[str, float]]] = {b: [] for b, _ in QUALITY_BUCKETS}
            for h in considered:
                ticker = str(h.ticker).upper()
                bucket = _quality_bucket(ratings.get((key, ticker), 0))
                grouped[bucket].append((ticker, h.market_value / considered_total))
            buckets = [
                QualityBucketResponse(
                    key=b, label=b_label, count=len(grouped[b]),
                    weight_pct=round(sum(w for _, w in grouped[b]) * 100.0, 1),
                    tickers=[t for t, _ in grouped[b]],
                )
                for b, b_label in QUALITY_BUCKETS
            ]
            pending = sum(
                1 for h in considered
                if ratings.get((key, str(h.ticker).upper())) == _QUALITY_PENDING
            )
            dimensions.append(QualityDimensionResponse(
                key=key, label=label, buckets=buckets, pending=pending,
            ))

        axes, radar_rated_value_pct = _radar_axes(
            [(str(h.ticker).upper(), h.market_value / considered_total) for h in considered],
            ratings,
        )
        return PortfolioQualityResponse(
            computed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            considered=len(considered),
            scored=len(scored),
            considered_value_pct=round(considered_total / total * 100.0, 1),
            dimensions=dimensions,
            axes=axes,
            radar_rated_value_pct=radar_rated_value_pct,
        )

    @staticmethod
    def _quality_raters():
        """axis key (every `RADAR_AXES` key) → ``async (ticker) -> SnapshotItemResponse``.
        Imported lazily (the snapshot services build FMP + Supabase clients on first use);
        one seam for tests.

        Price reads the RATING-ONLY multiples snapshot (`get_price_snapshot_with_status`),
        never `get_valuation_snapshot*`, which attach the Pro/Max Caydex estimate.
        Ownership is STRICT (never ``allow_stale``)."""
        from app.services.growth_snapshot_service import get_growth_snapshot_service
        from app.services.health_snapshot_service import get_health_snapshot_service
        from app.services.ownership_snapshot_service import get_ownership_snapshot_service
        from app.services.profitability_snapshot_service import (
            get_profitability_snapshot_service,
        )
        from app.services.valuation_snapshot_service import get_valuation_snapshot_service

        async def health(ticker: str):
            snap, degraded = await (
                get_health_snapshot_service().get_health_snapshot_with_status(ticker)
            )
            return _status_marked(snap, degraded)

        async def growth(ticker: str):
            snap, degraded = await (
                get_growth_snapshot_service().get_growth_snapshot_with_status(ticker)
            )
            return _status_marked(_growth_rated(snap, degraded), degraded)

        async def profitability(ticker: str):
            snap, degraded = await (
                get_profitability_snapshot_service().get_profitability_snapshot_with_status(ticker)
            )
            return _status_marked(snap, degraded)

        async def price(ticker: str):
            snap, degraded = await (
                get_valuation_snapshot_service().get_price_snapshot_with_status(ticker)
            )
            return _status_marked(_price_rated(snap, degraded, ticker), degraded)

        async def ownership(ticker: str):
            snap, status = await (
                get_ownership_snapshot_service().get_ownership_snapshot_with_status(ticker)
            )
            return _status_marked(_ownership_rated(snap, status, ticker), status)

        return {
            "health": health,
            "growth": growth,
            "profitability": profitability,
            "price": price,
            "ownership": ownership,
        }

    @staticmethod
    def _quality_peekers():
        """axis key → ``async (ticker) -> SnapshotItemResponse | None``: the CACHE-ONLY
        reads behind `_quality_raters` (never a build, never an FMP call); ``None`` = miss.
        One seam for tests, like `_quality_raters`.

        The digest and portfolio chat call this too, but read only the `QUALITY_DIMENSIONS`
        keys: Price and Insiders & Ownership never reach an AI surface."""
        from app.services.growth_snapshot_service import get_growth_snapshot_service
        from app.services.health_snapshot_service import get_health_snapshot_service
        from app.services.ownership_snapshot_service import get_ownership_snapshot_service
        from app.services.profitability_snapshot_service import (
            get_profitability_snapshot_service,
        )
        from app.services.valuation_snapshot_service import get_valuation_snapshot_service

        async def health(ticker: str):
            got = await get_health_snapshot_service().peek_health_snapshot_with_status(ticker)
            return None if got is None else _status_marked(got[0], got[1])

        async def growth(ticker: str):
            got = await get_growth_snapshot_service().peek_growth_snapshot_with_status(ticker)
            return None if got is None else _status_marked(_growth_rated(*got), got[1])

        async def profitability(ticker: str):
            got = await (
                get_profitability_snapshot_service()
                .peek_profitability_snapshot_with_status(ticker)
            )
            return None if got is None else _status_marked(got[0], got[1])

        async def price(ticker: str):
            got = await get_valuation_snapshot_service().peek_price_snapshot_with_status(ticker)
            return None if got is None else _status_marked(
                _price_rated(got[0], got[1], ticker), got[1])

        async def ownership(ticker: str):
            got = await (
                get_ownership_snapshot_service().peek_ownership_snapshot_with_status(ticker)
            )
            return None if got is None else _status_marked(
                _ownership_rated(got[0], got[1], ticker), got[1])

        return {"health": health, "growth": growth, "profitability": profitability,
                "price": price, "ownership": ownership}

    # ── Internals ──────────────────────────────────────────────────

    async def _enrich_missing(self, user_id: str, rows: List[dict]) -> None:
        """Fill in sector / market_cap / industry / beta / country for rows
        that are missing them, from the FMP company profile, and write the
        values back so future reads (and the assets feed) are fast.

        Best-effort: any FMP or write failure is logged and skipped — the score
        still computes from whatever data is present.
        """
        # Only classes FMP profiles: `profile?symbol=BTCUSD` is crypto data we do not
        # licence (and it never carries a sector, so the row stayed "missing" and the call
        # repeated on EVERY insights load). Same predicate as
        # `tracking_service._backfill_classification`.
        # A row is skipped only when EVERY field it is missing is one FMP was seen to lack.
        # v2 also asks for a sectorless "Stock" row whose fund-ness was not checked: an ETF
        # added before the add-time writers stored "etf" still holds the column default and
        # would be scored as a sectorless stock instead of being looked through.
        heal_funds = bool(settings.PORTFOLIO_SCORING_V2_ENABLED)
        if heal_funds:
            # Sectored "Stock" rows first (no FMP call): a healed row leaves both checks.
            await self._heal_funds_from_profile_cache(user_id, rows)
        missing = [
            r["ticker"] for r in rows
            if resolve_asset_class(r["ticker"], r.get("asset_type")).lower() in {"stock", "etf"}
            and (any(not _recently_checked(r["ticker"], f) for f in _row_needs(r))
                 or (heal_funds and _needs_fund_check(r)
                     and not _recently_checked(r["ticker"], _FUND_MEMO_FIELD)))
        ]
        if not missing:
            return

        try:
            fmp = get_fmp_client()
            profiles = await fmp.get_company_profiles_batch(missing)
        except Exception as e:
            logger.warning(
                "[portfolio_insights] Profile enrichment fetch failed for %s: %s: %s",
                missing, type(e).__name__, e,
            )
            return

        shares = get_company_shares_service()
        by_ticker = {
            str(p.get("symbol", "")).upper(): shares.quote_row(p)
            for p in profiles if p.get("symbol")
        }
        if not by_ticker:
            return

        sb = get_supabase()
        for row in rows:
            profile = by_ticker.get(row["ticker"].upper())
            if not profile:
                continue

            update: dict = {}
            # Decided BEFORE the column fill below, which may write the profile's sector
            # into the row: an ETF's profile often carries one (its issuer's "Financial
            # Services"), and testing after the fill skipped exactly those funds — scored
            # as a Financial Services stock, never looked through, never asked again.
            heal_to_fund = (heal_funds and _needs_fund_check(row)
                            and profile_is_fund(profile))
            # Placeholder-aware on WRITE, like `classification_from_profile`: FMP has served
            # the string "N/A" for these, and persisting it here made a bucket named "N/A"
            # that neither healer would ever revisit (both test falsiness).
            for column in ("sector", "industry", "country"):
                if row.get(column):
                    continue
                value = profile.get(column)
                if is_placeholder_text(value, iso_code=(column == "country")):
                    continue
                row[column] = str(value).strip()
                update[column] = str(value).strip()
            if row.get("market_cap") is None:
                mc = profile.get("marketCap") or profile.get("mktCap")
                if mc:
                    try:
                        row["market_cap"] = float(mc)
                        update["market_cap"] = float(mc)
                    except (TypeError, ValueError):
                        pass
            if row.get("beta") is None and profile.get("beta") is not None:
                try:
                    row["beta"] = float(profile["beta"])
                    update["beta"] = float(profile["beta"])
                except (TypeError, ValueError):
                    pass
            # The fund's sector, if its profile has one, is still written above: v2 never
            # reads a fund's own sector (it is looked through, or one unknown position), the
            # tracking backfill writes the same value, and a row left sectorless would only
            # be re-fetched on the next load to fill it.
            if heal_to_fund:
                logger.info(
                    "[portfolio_insights] healing asset_type of %s to 'etf' (stored %r; the "
                    "FMP profile says fund) — user=%s",
                    row["ticker"], row.get("asset_type"), user_id,
                )
                row["asset_type"] = "etf"
                update["asset_type"] = "etf"

            if not update:
                continue
            try:
                (await sb_exec(
                    sb.table("watchlist_items").update(update).eq(
                    "user_id", user_id
                    ).eq("ticker", row["ticker"])
                ))
            except Exception as e:
                logger.warning(
                    "[portfolio_insights] Enrichment write-back failed for %s: %s: %s",
                    row["ticker"], type(e).__name__, e,
                )

        # A profile came back with no usable value for a field (an ETF has no sector): FMP
        # has nothing more to give for THAT field, so do not ask again for it for a day. A
        # ticker with NO profile in the answer is not recorded — the batch swallows
        # per-symbol failures, so its absence may be transient. Recorded from the PROFILE,
        # not the row, so a failed write-back above never stops the next load re-filling it.
        lacked = sorted({
            _memo_key(t, column)
            for t, profile in by_ticker.items()
            for column in _profile_lacks(profile)
        } | ({
            # Not a fund: do not ask again for a day whether this sectorless row is one.
            _memo_key(t, _FUND_MEMO_FIELD)
            for t, profile in by_ticker.items() if not profile_is_fund(profile)
        } if heal_funds else set()))
        if lacked:
            _mark_checked(lacked)

    @staticmethod
    async def _cached_etf_tickers(tickers: List[str]) -> _FundEvidence:
        """What the zero-FMP sources say about ``tickers`` (a seam for tests). 0 FMP calls.

        * the shared `company_profile_cache`: ``isEtf`` exactly True → fund (`isFund` also
          covers mutual and closed-end funds, which the ETF data package may not break
          down); a usable cached profile without it → not an ETF;
        * the ETF screen's `fundamentals` data — this process's memory
          (`etf_service.fund_symbols_in_memory`, no I/O) and its `etf_snapshot_cache`
          rows (one batched read, any age): fund info there → fund (FMP's ETF package knows
          the symbol; it answers empty for an operating company), whatever the profile says.

        Both reads run at once. RAISES when the profile-cache read fails, so the caller
        never memoises an outage as "not a fund"; a failed snapshot read is logged and
        makes the answer incomplete (the caller then memoises nothing)."""
        from app.services.etf_service import (
            fund_symbols_from_snapshot_rows,
            fund_symbols_in_memory,
        )

        wanted = sorted({str(t).strip().upper() for t in tickers if str(t or "").strip()})
        if not wanted:
            return _FundEvidence(etfs=frozenset(), not_etfs=frozenset())
        in_memory = fund_symbols_in_memory(wanted)
        sb = get_supabase()
        to_ask = [t for t in wanted if t not in in_memory]
        # Both queries are BUILT before either coroutine exists, so a builder that raises
        # leaves no un-awaited read behind.
        queries = [sb.table("company_profile_cache")
                   .select("ticker, profile_json")
                   .in_("ticker", wanted)]
        if to_ask:
            queries.append(sb.table("etf_snapshot_cache")
                           .select("symbol, response_json")
                           .eq("category", "fundamentals")
                           .in_("symbol", to_ask))
        got = await asyncio.gather(*(sb_exec(q) for q in queries), return_exceptions=True)
        res = got[0]
        snap = got[1] if len(got) > 1 else None
        if isinstance(res, BaseException):
            raise res
        if isinstance(snap, asyncio.CancelledError):
            raise snap
        etfs: Set[str] = set(in_memory)
        profiled: Set[str] = set()
        for row in (getattr(res, "data", None) or []):
            if not isinstance(row, dict):
                continue
            profile = row.get("profile_json")
            raw = row.get("ticker")
            if not (isinstance(profile, dict) and isinstance(raw, str) and raw.strip()):
                continue
            sym = raw.strip().upper()
            profiled.add(sym)
            if profile.get("isEtf") is True:
                etfs.add(sym)
        complete = True
        if isinstance(snap, BaseException):
            complete = False
            logger.warning(
                "[portfolio_insights] fund check against the ETF snapshot cache failed — "
                "tickers=%d (%s): %s: %s — nothing memoised, asked again next load",
                len(to_ask), to_ask[:10], type(snap).__name__, snap,
            )
        elif snap is not None:
            etfs |= fund_symbols_from_snapshot_rows(getattr(snap, "data", None))
        wanted_set = set(wanted)
        etfs &= wanted_set
        return _FundEvidence(
            etfs=frozenset(etfs),
            not_etfs=frozenset((profiled & wanted_set) - etfs),
            complete=complete,
        )

    async def _heal_funds_from_profile_cache(self, user_id: str, rows: List[dict]) -> None:
        """v2: heal a SECTORED "Stock"-default row to ``etf`` when a zero-FMP source says it
        is a fund (`_cached_etf_tickers`: the shared profile cache, or the ETF screen's
        data) — else it is scored as a stock in its issuer's sector and never looked
        through (a sectorless row is asked of FMP instead, in `_enrich_missing`). Memo: a
        row whose cached profile says "not an ETF" is not asked again for a day; a row no
        source knows yet only for `_FUND_CACHE_MISS_TTL_SECONDS` (its profile or ETF data
        may be cached later — never recorded as "not an ETF"). A failed or incomplete read
        is logged and memoises nothing. 0 FMP calls. Never raises."""
        candidates = sorted({
            str(r["ticker"]).strip().upper() for r in rows
            if r.get("ticker") and _needs_cached_fund_check(r)
            and not _recently_checked(r["ticker"], _FUND_MEMO_FIELD)
            and not _recently_checked(r["ticker"], _FUND_CACHE_MEMO_FIELD)
            and not _recently_checked(r["ticker"], _FUND_CACHE_MISS_MEMO_FIELD,
                                      ttl=_FUND_CACHE_MISS_TTL_SECONDS)
        })
        if not candidates:
            return
        try:
            evidence = await self._cached_etf_tickers(candidates)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(
                "[portfolio_insights] fund check against the profile cache failed — "
                "user=%s tickers=%d (%s): %s: %s — asked again next load",
                user_id, len(candidates), candidates[:10], type(e).__name__, e,
            )
            return
        etfs = set(evidence.etfs) & set(candidates)
        if evidence.complete:
            # A cached profile that is not an ETF, and no ETF data naming a fund: not asked
            # again for a day.
            _mark_checked([_memo_key(t, _FUND_CACHE_MEMO_FIELD)
                           for t in candidates if t in evidence.not_etfs and t not in etfs])
            # No source knows it yet: a short backoff only, never "not an ETF".
            unknown = [t for t in candidates
                       if t not in etfs and t not in evidence.not_etfs]
            if unknown:
                _mark_checked([_memo_key(t, _FUND_CACHE_MISS_MEMO_FIELD) for t in unknown])
                logger.info(
                    "[portfolio_insights] no cached profile or ETF data yet for %d sectored "
                    "'Stock' row(s) — user=%s: %s — checked again in %ds",
                    len(unknown), user_id, unknown[:10], _FUND_CACHE_MISS_TTL_SECONDS,
                )
        if not etfs:
            return
        sb = get_supabase()
        for row in rows:
            ticker = str(row.get("ticker") or "").strip().upper()
            if ticker not in etfs or not _needs_cached_fund_check(row):
                continue
            logger.info(
                "[portfolio_insights] healing asset_type of %s to 'etf' (stored %r with "
                "sector %r; the cached FMP profile or the ETF screen's data says fund) — "
                "user=%s", row["ticker"], row.get("asset_type"), row.get("sector"), user_id,
            )
            row["asset_type"] = "etf"
            try:
                await sb_exec(
                    sb.table("watchlist_items").update({"asset_type": "etf"})
                    .eq("user_id", user_id).eq("ticker", row["ticker"])
                )
            except Exception as e:
                logger.warning(
                    "[portfolio_insights] fund heal write-back failed for %s — user=%s: "
                    "%s: %s (healed for this answer; retried next load)",
                    row["ticker"], user_id, type(e).__name__, e,
                )

    async def _fetch_prices(self, tickers: List[str]) -> Dict[str, float]:
        """Fetch current FMP prices for the given tickers in parallel. Returns
        a ticker→price map; tickers whose quote fails are omitted — the caller
        falls back to the stored ``market_value`` for those rows. (Legacy
        watchlist path; the per-portfolio path uses `_fetch_prices_checked`.)"""
        if not tickers:
            return {}

        # ONE `batch-quote` request instead of one `/quote` per holding. The previous
        # fan-out was an UNBOUNDED `asyncio.gather` — no semaphore, unlike
        # `get_batch_quotes` — so a 100-holding portfolio opened 100 concurrent requests
        # against a 20-connection pool. This is also a money path: the prices below
        # become `market_value = shares x price`, so fewer moving parts is the point.
        #
        # A symbol missing from the response is simply absent from the returned map, and
        # the caller falls back to the stored `market_value` for that row — exactly what
        # a failed individual fetch did before.
        try:
            rows = await price_source(self).get_quotes_list(list(tickers))
        except Exception as e:
            logger.warning(
                "[portfolio_insights] Batch quote fetch failed for %d tickers: %s: %s",
                len(tickers), type(e).__name__, e,
            )
            return {}
        return self._prices_from_rows(rows)

    async def _fetch_holding_prices(
        self, share_tickers: List[str], amount_tickers: List[str]
    ) -> Tuple[Dict[str, float], FrozenSet[str]]:
        """`_fetch_prices_checked` for one portfolio. A shares row is worth nothing without its
        price, so it waits for the feed. An amount has a value already (its last known one), so a
        portfolio of amounts waits `_AMOUNT_PRICE_SECONDS` at most: the read carries on and fills
        the shared quote caches for the next one."""
        read = self._fetch_prices_checked([*share_tickers, *amount_tickers])
        if share_tickers or not amount_tickers:
            return await read
        task = asyncio.create_task(read, name="portfolio_amount_prices")
        _price_reads.add(task)
        task.add_done_callback(_price_reads.discard)
        done, _ = await asyncio.wait({task}, timeout=_AMOUNT_PRICE_SECONDS)
        if done:
            return task.result()
        logger.warning("[portfolio_insights] quotes for %d dollar holdings took over %.0fs — "
                       "using their last known values", len(amount_tickers), _AMOUNT_PRICE_SECONDS)
        return {}, frozenset()

    async def _fetch_prices_checked(
        self, tickers: List[str]
    ) -> Tuple[Dict[str, float], FrozenSet[str]]:
        """Prices for the per-portfolio path, plus the UPPERCASE tickers that are missing
        BECAUSE the quote feed failed (the screener universe or CoinGecko was down) — as
        opposed to a ticker that simply has no quote (absent, not in the set).

        The price service never raises for an upstream failure (it folds every failed leg
        into "absent"), so the outage has to come from what it saw: `get_quotes_checked`.
        A raise here is unexpected (a bug, not an outage the service already absorbs) and
        is read as "every ticker's feed failed", so it refuses rather than scoring a
        different portfolio."""
        if not tickers:
            return {}, frozenset()
        try:
            quotes, failed = await price_source(self).get_quotes_checked(list(tickers))
        except Exception as e:
            logger.warning(
                "[portfolio_insights] quote read raised for %d tickers: %s: %s",
                len(tickers), type(e).__name__, e, exc_info=True,
            )
            return {}, frozenset(str(t).strip().upper() for t in tickers if t)
        if failed:
            logger.warning(
                "[portfolio_insights] quote feed failed for %d of %d tickers: %s",
                len(failed), len(tickers), sorted(failed)[:10],
            )
        rows = [q for q in (quotes or {}).values()]
        return self._prices_from_rows(rows), frozenset(failed or ())

    @staticmethod
    def _prices_from_rows(rows: Any) -> Dict[str, float]:
        """symbol → price for every row with a finite positive price."""
        prices: Dict[str, float] = {}
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            sym = row.get("symbol")
            raw = row.get("price")
            if not sym or raw is None:
                continue
            try:
                price = float(raw)
            except (TypeError, ValueError):
                continue
            # Guard non-finite: a NaN survives `> 0` and would become a NaN market value.
            if price > 0 and math.isfinite(price):
                prices[str(sym)] = price
        return prices
