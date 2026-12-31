"""
Technical Analysis Service — computes 18 technical indicators on daily and
weekly OHLCV data, produces a gauge score and full detail breakdown.

Uses the ``ta`` library (Technical Analysis Library in Python) for indicator
computation.  Follows the same service patterns as sentiment_service.py:
stateless class, in-memory TTL cache, singleton getter.
"""

import asyncio
import logging
import math
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np
import pandas as pd
import ta as ta_lib
from fastapi import HTTPException

from app.config import settings
from app.utils.inflight import fail_shared_future
from app.utils.market_hours import ET, last_completed_close, last_regular_session
from app.integrations.fmp import FMPClient, get_fmp_client
from app.schemas.technical_analysis import (
    FibonacciLevel,
    FibonacciRetracementData,
    IndicatorSignal,
    IndicatorSummary,
    LevelStrength,
    MovingAverageIndicator,
    OscillatorIndicator,
    PivotLevelType,
    PivotPointLevel,
    PivotPointsData,
    SupportResistanceData,
    SupportResistanceLevel,
    TechnicalAnalysisDetailResponse,
    TechnicalAnalysisResponse,
    TechnicalIndicatorResult,
    TechnicalSignal,
    VolumeAnalysisData,
    VolumeTrend,
)
from app.services.asset_class import detect_asset_class


def _analysable_symbol(ticker: str) -> str:
    """The entitled instrument whose OHLCV actually backs this screen.

    Index and commodity screens are served by proxy ETFs (Phase 4). Their own symbols are
    blocked, so technical analysis has to be computed on the proxy — which is what the
    chart, quote and history paths already do via `index_service._proxy_for` /
    `commodity_service._ref_of`.

    ⚠️ Raises for a commodity backed by a FRED SERIES rather than a fund. Crude Oil (`CL`)
    and Natural Gas (`NG`) resolve to `DCOILWTICO` / `DHHNGSP`, which are single daily
    values — no open/high/low/volume, so there is nothing to compute 18 indicators on.
    Sending a FRED series id to FMP would return an empty list and surface as "no data",
    inviting a retry that can never work; refusing contractually is the honest answer and
    is the code iOS already branches on.

    ⚠️ Only the COMMODITY CLASS (the `GCUSD` pair form `detect_asset_class` recognises)
    is treated as a commodity here. This helper runs on EVERY non-crypto ticker the stock
    TA route receives, and `commodity_service._root` is a bare `.replace("USD", "")`, so
    matching the bare root re-classified real two-letter equities: CL (Colgate-Palmolive)
    and NG (NovaGold) were refused as "priced from a FRED series", CC (Chemours) and KC
    (Kingsoft Cloud) as "no longer covered", and PL (Planet Labs) silently got 18
    indicators computed on PPLT — the platinum ETF — under its own name. The commodity
    screen always sends the pair form (the detail response's `symbol` IS `fmp_symbol`),
    so nothing legitimate is lost by requiring it. Same rule as the shared-helper trap
    recorded in `.claude/rules`: a helper applied to a caller whose ambiguity it does
    not have.

    Imports are function-scoped: both modules are heavy and import this one's siblings.
    """
    from app.integrations.fmp import FMPNotEntitledException

    sym = (ticker or "").upper()

    from app.services.index_service import _INDEX_PROFILES, _proxy_for
    if sym in _INDEX_PROFILES:
        return _proxy_for(sym)

    if detect_asset_class(sym) != "commodity":
        return sym

    from app.services.commodity_service import (
        _COMMODITY_PROFILES,
        _COMMODITY_SOURCE_ETF,
        _raise_if_withdrawn,
        _ref_of,
        _root,
        _source_of,
    )
    _raise_if_withdrawn(sym)
    if _root(sym) in _COMMODITY_PROFILES:
        if _source_of(sym) != _COMMODITY_SOURCE_ETF:
            raise FMPNotEntitledException(
                f"Technical analysis is unavailable for {sym}: it is priced from a FRED "
                f"daily series ({_ref_of(sym)}), which carries a single value per day — "
                f"there is no open/high/low/volume to compute indicators from."
            )
        return _ref_of(sym)

    return sym


logger = logging.getLogger(__name__)

# ── In-memory cache ──────────────────────────────────────────────
_cache: Dict[str, Tuple[float, Any]] = {}
_CACHE_TTL = 43_200  # 12 hours in seconds
_CACHE_TTL_RUNNING = 3_600  # while a session runs, its bar still grows
_CACHE_TTL_CRYPTO = 14_400  # 4 hours — crypto is 24/7 and more volatile

# Calendar days of daily history fetched for the FMP (equity / proxy) path. Sized for the
# WEEKLY frame, not the daily one: SMA/EMA(200) on weekly bars needs 200 weeks. 1500 days
# ≈ 1,035 trading rows ≈ 214 W-FRI bars. It was 600 (≈ 86 weekly bars), which left weekly
# SMA/EMA(100) and (200) uncomputable for EVERY ticker — emitted as null, classified
# Neutral and counted, so a stock's "7 of 18" weekly carried four dead rows and the weekly
# extremes were capped at [0.111, 0.889]. One FMP call either way; only the payload grows.
# Crypto is capped by CoinGecko Basic at 730 days (`crypto_service._history_days_cap`):
# ~104 W-SUN bars, so weekly (100) is computable there and (200) is not — those rows are
# listed with a null value and excluded from the count (see `_compute_timeframe_signal`).
_HISTORY_DAYS = 1500

# A verdict needs a QUORUM of computed indicators. With 10-13 bars exactly SMA(10) and
# EMA(10) compute — every other indicator is gated at 14/15/28/35 — so a unanimous
# two-row sample scored 0.5 + 2/(2·2) = 1.0 and published "Strong Buy · 2 of 2", which
# `_build_analysis` then averaged into the headline verdict. That is the whole reason the
# denominator is per-frame, turned against itself: a smaller sample must widen the
# uncertainty, not sharpen the verdict. Below the floor the frame degrades exactly as an
# empty one does (HOLD at the 0.5 midpoint); the rows themselves are still listed, and
# `total_indicators` still reports what shipped. Reachable in production on the WEEKLY
# frame of anything listed ~2-3 months ago, and on the daily frame of a new listing.
_MIN_GAUGE_INDICATORS = 5

# OBV is a CUMULATIVE sum seeded at the first bar of whatever frame it is handed, so its
# level — and its sign, which iOS colours bullish/bearish — is a pure function of how far
# back the fetch reached. Every other figure on the Volume card is a rolling tail or an
# `iloc[-1]` and is window-invariant. Pinning the accumulation window keeps the reading
# stable when `_HISTORY_DAYS` moves (widening it to 1500 flipped the sign on ~1 in 4
# synthetic walks) and makes it comparable between a coin and an equity.
_OBV_WINDOW_BARS = 252

# The meter's stochastic row is the SLOW (14,3,3) oscillator — %K = SMA3(raw 14-bar %K) —
# the same one the asset-detail chart's "Stoch(14,3,3)" pane draws, so the two agree on
# the last bar. ONE name: the row label is also a lookup KEY (`_needs_high_low` drops the
# five range oscillators by name on a close-only source), so a label edited in one place
# only would let a close-only coin ship a stochastic computed from fabricated ranges.
STOCH_INDICATOR_NAME = "Stoch(14,3,3)"
# Slow %K's first value: 14 bars for raw %K, then a 3-bar SMA of it → index 15 (16 bars).
_STOCH_MIN_BARS = 16

# NOTE: there is deliberately no TOTAL_INDICATORS constant. The indicator count is
# per-frame (see `computed_total` in _compute_signals) because a source without
# intraday high/low ships fewer rows, and a constant denominator both miscounts them
# and makes the extreme verdicts unreachable.


def _cache_get(key: str, ttl: float = _CACHE_TTL) -> Optional[Any]:
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, value = entry
    if time.time() - ts > ttl:
        del _cache[key]
        return None
    return value


# Hard cap on the in-memory tier. Without it this dict grew with the number of DISTINCT
# keys ever requested and was never pruned: `_cache_get` only deletes an entry when that
# SAME key is read again after expiry, so a ticker fetched once and never revisited stayed
# resident for the life of the process. Across ~17 services on a long-lived Railway
# container that is a slow leak whose only resolution is an OOM restart — which drops every
# in-flight report with it. Bounded LRU-ish: evict from the head (least recently WRITTEN).
_CACHE_MAX_ENTRIES = 1024


# Thundering-herd guard. This service had NONE: a cold-start burst of N concurrent
# viewers of the same ticker each ran its own 600-day fetch AND its own pandas indicator
# pass. commodity_service has carried this guard for a while; this is the same pattern.
_inflight: Dict[str, asyncio.Future] = {}

# The gauge and the detail sheet behind it are made from ONE price frame, and both answers end
# with it. A frame of its own for each cost a second call, and over a day's turn the page said
# "Sell, 8 of 18" above a sheet that listed 11 Buy. While a session runs, its frame is renewed
# every hour (`_ttl`); `_session_key` replaces it when that session is finished.

# The sheet takes the page's frame a little past its end, so a sheet opened minutes after the
# page it lies on is made from the same prices.
_SHEET_GRACE = 900

# FMP's history carries the RUNNING session as a normal-looking row, so a day counts as
# finished only once its official close has had time to arrive.
_CLOSE_SETTLE = timedelta(minutes=30)


def _utcnow() -> datetime:
    """The clock this service reads, in one place so a test can set it."""
    return datetime.now(timezone.utc)


def _completed_session(is_crypto: bool, now: Optional[datetime] = None) -> Optional[date]:
    """The ET date of the newest session whose daily bar is finished; None for a coin, which
    never closes. `market_hours` knows the weekends, the holidays and the 1 PM half-days."""
    if is_crypto:
        return None
    return last_completed_close((now or _utcnow()) - _CLOSE_SETTLE).astimezone(ET).date()


def _session_key(ticker: str, completed: Optional[date]) -> str:
    """The cache identity of an answer: the ticker AND the session its levels describe. Keyed
    by ticker alone, an answer built at 3 PM was still served at 2 AM."""
    return ticker if completed is None else f"{ticker}:{completed.isoformat()}"


def _ttl(completed: Optional[date]) -> float:
    """How long a price frame and the answers made from it stay good. A session that has begun
    and is not ``completed`` yet has a growing bar: a frame of 9:31 kept all day said "Current
    Volume 0.6M, -99% vs prior day" at 2:30 PM, after 38M shares."""
    if completed is None:
        return _CACHE_TTL_CRYPTO
    running = last_regular_session(_utcnow()) > completed
    return _CACHE_TTL_RUNNING if running else _CACHE_TTL


def _frame_key(ticker: str, completed: Optional[date]) -> str:
    return f"ta_ohlcv:{_session_key(ticker, completed)}"


def _keep_with_frame(name: str, ticker: str, completed: Optional[date], answer: Any) -> None:
    """Store an answer with the age of its price frame, so the two answers end together."""
    frame = _cache.get(_frame_key(ticker, completed))
    _cache_set(f"{name}:{_session_key(ticker, completed)}", answer, frame and frame[0])


def _cache_set(key: str, value: Any, at: Optional[float] = None) -> None:
    _cache.pop(key, None)
    _cache[key] = (time.time() if at is None else at, value)
    if len(_cache) > _CACHE_MAX_ENTRIES:
        for _old in list(_cache.keys())[: len(_cache) - _CACHE_MAX_ENTRIES]:
            _cache.pop(_old, None)


def _round_price(v: Optional[float], default: float = 0.0) -> float:
    """Round a PRICE with magnitude-aware precision.

    Everything here used to be `round(x, 2)`, which is right for equities and destroys
    sub-cent assets: SHIB trades near $0.00000495 (verified live on
    /stable/historical-price-eod/full), so every pivot, every Fibonacci level, every
    support/resistance band and the current price all serialised as `0.0`. The Technical
    Analysis detail sheet then showed a full set of actionable price levels, all zero,
    for SHIB / PEPE / BONK and any other sub-penny coin.

    2 dp at/above $1, 6 dp down to $0.0001, 10 dp below that — enough to keep a
    meme-coin's levels distinguishable without turning equity prices into noise.
    """
    if v is None:
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(f):
        return default
    mag = abs(f)
    if mag >= 1:
        return round(f, 2)
    if mag >= 0.0001:
        return round(f, 6)
    return round(f, 10)


def _safe_float(v: Any) -> Optional[float]:
    """Convert a value to float, returning None for NaN / None / non-numeric."""
    if v is None:
        return None
    try:
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else f
    except (TypeError, ValueError):
        return None


def _safe_round(v: Optional[float], digits: int = 2) -> Optional[float]:
    """Round a BOUNDED reading (RSI, Stoch, StochRSI, ADX, CCI, Williams %R — all on a
    0-100 or ±100 scale, where 2 dp is right). A PRICE-scale value must use
    `_safe_round_price` instead."""
    return round(v, digits) if v is not None else None


def _safe_round_price(v: Optional[float]) -> Optional[float]:
    """Round a price-scale indicator value with magnitude-aware precision, keeping None.

    The moving averages ARE prices, and so are ATR and MACD (both in the asset's own
    units). Through the flat `_safe_round` every one of them collapsed for a sub-dollar
    coin: DOGE's weekly SMA(10) and SMA(20) both served 0.08 and its MACD served -0.01 —
    four moving averages rounded onto two distinct values, which reads as a broken table.
    (`_round_price` is the same rule the pivots, Fibonacci and S/R levels already use; it
    substitutes a default for None, which an indicator row must not do — a null there means
    "not enough history" and iOS renders it "—".)
    """
    return None if v is None else _round_price(v)


# ── Gauge ↔ Signal mapper ───────────────────────────────────────

def _gauge_to_signal(gauge_value: float) -> TechnicalSignal:
    """Map 0.0-1.0 gauge value to TechnicalSignal (matches Swift gaugeLevel)."""
    if gauge_value < 0.2:
        return TechnicalSignal.STRONG_SELL
    if gauge_value < 0.4:
        return TechnicalSignal.SELL
    if gauge_value < 0.6:
        return TechnicalSignal.HOLD
    if gauge_value < 0.8:
        return TechnicalSignal.BUY
    return TechnicalSignal.STRONG_BUY


def _count_summary(
    indicators: Union[List[MovingAverageIndicator], List[OscillatorIndicator]],
) -> IndicatorSummary:
    """Buy / Neutral / Sell counts over the rows that were COMPUTED. A row with a null
    value (not enough history) is listed but not counted — the same rule as the gauge
    in `_compute_timeframe_signal`, so the sheet's badges and the card's "N of M" agree."""
    computed = [i for i in indicators if i.value is not None]
    buy = sum(1 for i in computed if i.signal == IndicatorSignal.BUY)
    sell = sum(1 for i in computed if i.signal == IndicatorSignal.SELL)
    neutral = sum(1 for i in computed if i.signal == IndicatorSignal.NEUTRAL)
    return IndicatorSummary(buy_count=buy, neutral_count=neutral, sell_count=sell)


# ═══════════════════════════════════════════════════════════════════
async def _deduped(key: str, build):
    """Run `build()` once per key, sharing the result with concurrent callers.

    Mirrors news_cache_service._deduped: the join is SHIELDED so a joiner that gives up
    cannot cancel the future the leader is about to publish into, and the map entry is
    cleared in a `finally` so a cancellation cannot strand every later caller.
    """
    inflight = _inflight.get(key)
    if inflight is not None:
        logger.info("Technical analysis already in flight for %s — joining", key)
        return await asyncio.shield(inflight)

    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()
    _inflight[key] = fut
    try:
        result = await build()
        if not fut.done():
            fut.set_result(result)
        return result
    except BaseException as e:
        # BaseException, not Exception: a CancelledError must still resolve the future or
        # every joiner hangs forever waiting on a dead build.
        fail_shared_future(fut, e)
        raise
    finally:
        _inflight.pop(key, None)


class TechnicalAnalysisService:
    """Stateless service for technical indicator computation."""

    def __init__(self) -> None:
        self.fmp: FMPClient = get_fmp_client()

    # ── Public API ─────────────────────────────────────────────

    async def get_analysis(self, ticker: str) -> TechnicalAnalysisResponse:
        """Gauge endpoint: daily + weekly signals, overall gauge value."""
        ticker = ticker.upper()
        # `detect_asset_class`, NOT a bare `endswith("USD")`. Every FMP commodity code
        # is exactly that shape — GCUSD, CLUSD, SIUSD, NGUSD, ZCUSD — so the suffix test
        # classified all 15 commodities as CRYPTO: they got the 4h crypto TTL instead of
        # 12h, and `_daily_to_weekly(..., is_crypto=True)` applied crypto weekly bucketing
        # to futures bars. `asset_class` already owns the commodity set and documents this
        # exact trap; this copy of the heuristic simply never got the fix.
        is_crypto = detect_asset_class(ticker) == "crypto"

        # Read once, so the cache key and the bars used can never name two different days.
        completed = _completed_session(is_crypto)
        key = _session_key(ticker, completed)
        cached = _cache_get(f"ta:{key}", _ttl(completed))
        if cached is not None:
            return cached

        return await _deduped(
            f"ta:build:{key}", lambda: self._build_analysis(ticker, is_crypto, completed)
        )

    async def _build_analysis(
        self, ticker: str, is_crypto: bool, completed: Optional[date] = None
    ) -> TechnicalAnalysisResponse:

        df_daily = await self._fetch_daily_ohlcv(ticker, completed)
        df_weekly = self._daily_to_weekly(df_daily, is_crypto=is_crypto)

        daily_result, daily_gauge, _, _ = self._compute_timeframe_signal(df_daily)
        weekly_result, weekly_gauge, _, _ = self._compute_timeframe_signal(df_weekly)

        # Overall gauge: average of the daily and weekly NET gauges (each already
        # centres NEUTRAL at 0.5), so a neutral/insufficient-data ticker reads HOLD.
        overall_gauge = (daily_gauge + weekly_gauge) / 2.0

        response = TechnicalAnalysisResponse(
            symbol=ticker,
            daily_signal=daily_result,
            weekly_signal=weekly_result,
            overall_signal=_gauge_to_signal(overall_gauge),
            gauge_value=round(overall_gauge, 4),
        )

        _keep_with_frame("ta", ticker, completed, response)
        return response

    async def get_analysis_detail(
        self, ticker: str
    ) -> TechnicalAnalysisDetailResponse:
        """Detail endpoint: full indicator breakdown + extras."""
        ticker = ticker.upper()
        # `detect_asset_class`, NOT a bare `endswith("USD")`. Every FMP commodity code
        # is exactly that shape — GCUSD, CLUSD, SIUSD, NGUSD, ZCUSD — so the suffix test
        # classified all 15 commodities as CRYPTO: they got the 4h crypto TTL instead of
        # 12h, and `_daily_to_weekly(..., is_crypto=True)` applied crypto weekly bucketing
        # to futures bars. `asset_class` already owns the commodity set and documents this
        # exact trap; this copy of the heuristic simply never got the fix.
        is_crypto = detect_asset_class(ticker) == "crypto"

        # Read once, as in `get_analysis`.
        completed = _completed_session(is_crypto)
        key = _session_key(ticker, completed)
        cached = _cache_get(f"ta_detail:{key}", _ttl(completed) + _SHEET_GRACE)
        if cached is not None:
            return cached

        # Same shield as `get_analysis`: N sheets opened at once build ONE response.
        return await _deduped(
            f"ta_detail:build:{key}",
            lambda: self._build_analysis_detail(ticker, is_crypto, completed),
        )

    async def _build_analysis_detail(
        self, ticker: str, is_crypto: bool, completed: Optional[date] = None
    ) -> TechnicalAnalysisDetailResponse:
        df_daily = await self._fetch_daily_ohlcv(ticker, completed, _SHEET_GRACE)
        df_weekly = self._daily_to_weekly(df_daily, is_crypto=is_crypto)

        _, _, ma_list, osc_list = self._compute_timeframe_signal(df_daily)
        _, _, weekly_ma_list, weekly_osc_list = self._compute_timeframe_signal(df_weekly)

        response = TechnicalAnalysisDetailResponse(
            symbol=ticker,
            # Daily
            moving_averages=ma_list,
            moving_averages_summary=_count_summary(ma_list),
            oscillators=osc_list,
            oscillators_summary=_count_summary(osc_list),
            # Weekly
            weekly_moving_averages=weekly_ma_list,
            weekly_moving_averages_summary=_count_summary(weekly_ma_list),
            weekly_oscillators=weekly_osc_list,
            weekly_oscillators_summary=_count_summary(weekly_osc_list),
            # Extras
            pivot_points=self._compute_pivot_points(df_daily, completed),
            volume_analysis=self._compute_volume_analysis(df_daily),
            fibonacci_retracement=self._compute_fibonacci(df_daily),
            support_resistance=self._compute_support_resistance(df_daily, completed),
        )

        _keep_with_frame("ta_detail", ticker, completed, response)
        return response

    # ── Data Fetching ──────────────────────────────────────────

    async def _fetch_daily_ohlcv(
        self, ticker: str, completed: Optional[date] = None, grace: float = 0
    ) -> pd.DataFrame:
        """`_HISTORY_DAYS` calendar days of daily OHLCV, one frame for both endpoints.

        ``completed`` is part of the key: a frame fetched at 3:50 PM holds the day's
        unfinished bar, and at 4:35 PM it would pass for the finished one.
        """
        ohlcv_key = _frame_key(ticker, completed)
        cached = _cache_get(ohlcv_key, _ttl(completed) + grace)
        if cached is not None:
            return cached
        df = await _deduped(ohlcv_key, lambda: self._fetch_daily_ohlcv_uncached(ticker))
        if df is not None and not df.empty:
            _cache_set(ohlcv_key, df)
            for name in ("ta", "ta_detail"):         # made from the frame this one replaces
                _cache.pop(f"{name}:{_session_key(ticker, completed)}", None)
        return df

    async def _fetch_daily_ohlcv_uncached(self, ticker: str) -> pd.DataFrame:
        """Fetch `_HISTORY_DAYS` calendar days of daily OHLCV (the CoinGecko cap for a coin)
        and return as DataFrame. See `_HISTORY_DAYS` for why the window is weekly-sized."""
        to_date = datetime.utcnow().strftime("%Y-%m-%d")
        from_date = (datetime.utcnow() - timedelta(days=_HISTORY_DAYS)).strftime("%Y-%m-%d")

        # ── Source gate ──────────────────────────────────────────────────────────
        # FMP 402s every `…USD` crypto pair, so crypto history comes from CoinGecko. The
        # FMP branch is preserved and reachable via `CRYPTO_PRICE_SOURCE=fmp`.
        #
        # ⚠️ CoinGecko's `market_chart` carries CLOSE AND VOLUME ONLY. The high/low
        # columns are created as all-NaN rather than left absent, because the final
        # `df[["open","high","low","close","volume"]]` would otherwise raise **KeyError**
        # — a hard 500, not a graceful degrade — and `_daily_to_weekly`'s
        # `.agg({"high":"max", ...})` would too.
        historical: List[Dict[str, Any]] = []
        from app.services.asset_class import uses_coingecko_price

        _is_crypto_source = (
            uses_coingecko_price(ticker)
            and str(settings.CRYPTO_PRICE_SOURCE or "").lower() != "fmp"
        )
        if _is_crypto_source:
            from app.services.crypto_service import get_crypto_service

            base = ticker.upper()
            for suffix in ("USDT", "USD"):
                if base.endswith(suffix) and len(base) > len(suffix):
                    base = base[: -len(suffix)]
                    break
            # The full plan cap (730 on CoinGecko Basic), not a 600 literal: the weekly
            # frame needs every bar it can get (104 W-SUN bars → weekly SMA/EMA(100) is
            # computable; 200 is not, and is listed as null). It is also the exact key
            # (`cg:hist:<BASE>:730:d`) the crypto detail screen already caches, so the
            # two share one `/market_chart` call instead of making two.
            days = get_crypto_service()._history_days_cap()
            # Through `crypto_service._cg_history`, not the client directly: that is the
            # 1 h daily memo + `_inflight` dedup + "unresolved id → serve once, never
            # cache" rule the detail screen already relies on. Going around it cost a
            # second `/market_chart` per TA request on a 100k-calls/month budget.
            historical = await get_crypto_service()._cg_history(base, days)
            # …and the RANGE for the recent sessions, which `market_chart` does not carry.
            # Classic pivots need the previous bar's high/low/close, and the Key Support &
            # Resistance card is derived from those pivots — so without this both came back
            # empty on every coin ("i don't see any", TestFlight 2026-09-22). `/ohlc?days=30`
            # is six 4-hour candles per day; bucketed by ET date they are a true session
            # range. Best-effort: a failure leaves the close-only frame exactly as it was.
            try:
                daily_range = await get_crypto_service()._cg_recent_daily_ohlc(base)
            except Exception as e:
                logger.warning(
                    "Recent OHLC unavailable for %s (%s: %s) — pivots and support/resistance "
                    "will stay empty for this coin", ticker, type(e).__name__, e,
                )
                daily_range = []
            if daily_range:
                by_date = {r.get("date"): r for r in daily_range if r.get("date")}
                filled = 0
                for row in historical:
                    src = by_date.get(row.get("date"))
                    if not src:
                        continue
                    # Only the columns `market_chart` lacks. `close` and `volume` stay the
                    # series every other crypto surface reads, so the chart, the header
                    # price and the indicators cannot disagree over a rounding.
                    for col in ("open", "high", "low"):
                        if src.get(col) is not None:
                            row[col] = src[col]
                    filled += 1
                logger.info(
                    "Merged %d daily ranges into %s's %d-row close-only history",
                    filled, ticker, len(historical),
                )
        else:
            # 🔴 Route index / commodity screens through their PROXY before touching FMP.
            #
            # Phase 4 moved those screens onto entitled ETFs, but this service never learned
            # about it: it fetched `historical-price-eod/full` with the screen's own symbol,
            # so `^GSPC` / `^IXIC` / `^DJI` and `GCUSD` / `SIUSD` / `PLUSD` / `PAUSD` all hit
            # the fatal entitlement guard. The endpoint then flattened that to a generic 502
            # and iOS showed "Couldn't load technical analysis." with a retry button that
            # could never succeed — the Analysis tab was dead on 9 screens.
            #
            # SPY / ONEQ / DIA / GLD / SLV / PPLT / PALL are all entitled and carry full
            # OHLCV, so the fix is the same symbol swap the rest of Phase 4 made.
            analysis_symbol = _analysable_symbol(ticker)
            raw = await self.fmp.get_historical_prices(analysis_symbol, from_date, to_date)

            # Parse FMP response
            if isinstance(raw, dict):
                historical = raw.get("historical", [])
            elif isinstance(raw, list):
                historical = raw

        if not historical:
            raise HTTPException(
                status_code=404,
                detail=f"No historical price data available for {ticker}",
            )

        # Sort oldest-first
        historical.sort(key=lambda p: p.get("date") or "")

        df = pd.DataFrame(historical)
        df["date"] = pd.to_datetime(df["date"])
        df = df.set_index("date").sort_index()

        for col in ["open", "high", "low", "close", "volume"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
            else:
                # PRESENT-but-NaN, never absent. The return below selects these five
                # columns by name; a missing one is a KeyError (HTTP 500), while a NaN
                # column flows through pandas and lets each indicator decide for itself
                # whether it can be computed. `_indicator_inputs_available` below is what
                # turns that NaN into an omitted row rather than a fabricated number.
                df[col] = float("nan")

        # Prefer adjClose when available and positive
        if "adjClose" in df.columns:
            adj = pd.to_numeric(df["adjClose"], errors="coerce")
            mask = adj.notna() & (adj > 0)
            df.loc[mask, "close"] = adj[mask]

        df = df.dropna(subset=["close"])

        if df.empty:
            raise HTTPException(
                status_code=404,
                detail=f"No valid price data for {ticker}",
            )

        return df[["open", "high", "low", "close", "volume"]]

    @staticmethod
    def _range_tail(df: pd.DataFrame) -> pd.DataFrame:
        """The longest CONTIGUOUS tail of bars that carry a high and a low.

        A coin's frame is close-only except for the ~30 recent sessions merged from
        `/ohlc` (see `_fetch_daily_ohlcv_uncached`), and the five range indicators must be
        fed from those bars alone. Handing them the whole frame does not merely waste the
        older rows: ADX and ATR are WILDER-smoothed, which carries a leading NaN all the
        way to the last value, so both came back null on every coin even though 30 real
        sessions were sitting there. Equity frames have a range on every bar, so this
        returns the frame unchanged and nothing about those screens moves.
        """
        if "high" not in df or "low" not in df or df.empty:
            return df.iloc[0:0]
        valid = (df["high"].notna() & df["low"].notna()).to_numpy()
        if not valid[-1]:
            return df.iloc[0:0]
        gaps = np.flatnonzero(~valid)
        return df if gaps.size == 0 else df.iloc[gaps[-1] + 1:]

    @staticmethod
    def _daily_to_weekly(df: pd.DataFrame, *, is_crypto: bool = False) -> pd.DataFrame:
        """Resample daily OHLCV into weekly bars.

        Stocks use W-FRI (week ending Friday — US market convention).
        Crypto uses W-SUN (week ending Sunday — 24/7 market, no sessions).

        ⚠️ A WEEK'S RANGE FALLS BACK TO ITS CLOSES, and uniformly. A coin's daily frame
        carries a true high/low only for the ~30 sessions merged from `/ohlc`, which is
        four or five weekly bars — and the five range indicators need fourteen, so the
        whole weekly half of the card was dashes (a coin read "11 of 18" where an equity
        read "18 of 18"). The week's own closes give every bucket a range: high = the
        highest close in the week, low = the lowest. It is narrower than the true range —
        an intraday spike that closed away is not in it — so it is applied to EVERY bucket
        or none. Mixing bases inside one series is the thing to avoid: 14-week Stoch over
        four true (wide) ranges and ten close-derived (narrow) ones reads the recent weeks
        as calmer than they were. An equity frame has a true range on every bar and is
        untouched.
        """
        rule = "W-SUN" if is_crypto else "W-FRI"
        weekly = (
            df.resample(rule)
            .agg(
                {
                    "open": "first",
                    "high": "max",
                    "low": "min",
                    "close": "last",
                    "volume": "sum",
                }
            )
            .dropna(subset=["close"])
        )
        if len(weekly) and (weekly["high"].isna().any() or weekly["low"].isna().any()):
            closes = df["close"].resample(rule)
            weekly["high"] = closes.max().reindex(weekly.index)
            weekly["low"] = closes.min().reindex(weekly.index)
        return weekly

    # ── Indicator Computation & Signal Classification ──────────

    def _compute_timeframe_signal(
        self, df: pd.DataFrame
    ) -> Tuple[
        TechnicalIndicatorResult,
        float,
        List[MovingAverageIndicator],
        List[OscillatorIndicator],
    ]:
        """Compute the indicators, classify signals, return result + lists.

        Up to 18 rows: 10 moving averages + 8 oscillators. Two things shrink what is
        COUNTED, and they are deliberately different shapes:

        * a source with no intraday high/low (CoinGecko) cannot compute five oscillators
          at all — those rows are DROPPED (13 ship for a coin);
        * a frame too short for an indicator's window (weekly SMA/EMA(200) on ~104 crypto
          bars; anything on a days-old listing) yields `value=None` — those rows are KEPT
          in the lists so the sheet shows which indicator needs more history, rendered
          "—" by iOS, classified Neutral, and EXCLUDED from `total_indicators`, the
          summary counts and the gauge. Counting them was the same defect as the old
          constant-18 denominator: phantom neutrals that capped the reachable verdicts
          and padded "N of M". A frame with nothing computable is "0 of 0" and HOLD.
        """
        close = df["close"]
        high = df["high"]
        low = df["low"]
        volume = df["volume"]
        # A source with no intraday range leaves these all-NaN (see
        # `_fetch_daily_ohlcv_uncached`). `.notna().any()` rather than a column check:
        # the columns are always PRESENT, because their absence is a KeyError.
        # The bars that carry a range — the whole frame for an equity, the merged tail for
        # a coin. `_has_high_low` follows it, so a source with no range anywhere still
        # drops the five range indicators rather than shipping five nulls.
        range_df = self._range_tail(df)
        range_high, range_low, range_close = (
            range_df["high"], range_df["low"], range_df["close"],
        ) if len(range_df) else (high, low, close)
        _has_high_low = len(range_df) > 0
        current_price = float(close.iloc[-1])

        # ── Moving Averages (10) ─────────────────────────────
        ma_configs: List[Tuple[str, Optional[float]]] = []
        for window in [10, 20, 50, 100, 200]:
            sma_val = _safe_float(
                ta_lib.trend.SMAIndicator(close, window=window).sma_indicator().iloc[-1]
            ) if len(df) >= window else None
            ma_configs.append((f"SMA({window})", sma_val))

        for window in [10, 20, 50, 100, 200]:
            ema_val = _safe_float(
                ta_lib.trend.EMAIndicator(close, window=window).ema_indicator().iloc[-1]
            ) if len(df) >= window else None
            ma_configs.append((f"EMA({window})", ema_val))

        ma_list: List[MovingAverageIndicator] = []
        for name, value in ma_configs:
            signal = self._classify_ma_signal(current_price, value)
            ma_list.append(
                MovingAverageIndicator(
                    name=name, value=_safe_round_price(value), signal=signal
                )
            )

        # ── Oscillators (8) ──────────────────────────────────
        # RSI
        rsi_val = _safe_float(
            ta_lib.momentum.RSIIndicator(close, window=14).rsi().iloc[-1]
        ) if len(df) >= 15 else None

        # Stochastic — the SLOW (14,3,3) %K, the one the chart's "Stoch(14,3,3)" pane draws:
        # raw %K over 14 bars, smoothed by a 3-bar SMA. `ta`'s `stoch()` is the FAST raw
        # %K and `stoch_signal()` is its 3-bar SMA (verified: equal to
        # `stoch().rolling(3).mean()`), so the slow %K is `stoch_signal()`. Its first value
        # needs 14 + 3 - 1 = 16 bars; with fewer the row is listed with "—" and not counted.
        stoch_k: Optional[float] = None
        if len(range_df) >= _STOCH_MIN_BARS:
            stoch = ta_lib.momentum.StochasticOscillator(
                range_high, range_low, range_close, window=14, smooth_window=3
            )
            stoch_k = _safe_float(stoch.stoch_signal().iloc[-1])

        # StochRSI
        stochrsi_k: Optional[float] = None
        if len(df) >= 28:
            stoch_rsi = ta_lib.momentum.StochRSIIndicator(
                close, window=14, smooth1=3, smooth2=3
            )
            # `ta` returns StochRSI on a 0–1 scale; the classifier (and RSI beside it,
            # and the iOS sample data) are 0–100. Un-scaled, every reading fell under
            # the `< 20 → BUY` gate — StochRSI was "Buy" on every asset, both frames,
            # including a 0.99 (= 99, textbook overbought) shown as "0.99 Buy".
            _k = stoch_rsi.stochrsi_k().iloc[-1]
            stochrsi_k = _safe_float(_k * 100 if _k is not None else _k)

        # MACD
        macd_line: Optional[float] = None
        macd_signal_val: Optional[float] = None
        if len(df) >= 35:
            macd_ind = ta_lib.trend.MACD(
                close, window_slow=26, window_fast=12, window_sign=9
            )
            macd_line = _safe_float(macd_ind.macd().iloc[-1])
            macd_signal_val = _safe_float(macd_ind.macd_signal().iloc[-1])

        # ADX
        adx_val: Optional[float] = None
        plus_di: Optional[float] = None
        minus_di: Optional[float] = None
        if len(range_df) >= 28:
            adx_ind = ta_lib.trend.ADXIndicator(range_high, range_low, range_close, window=14)
            adx_val = _safe_float(adx_ind.adx().iloc[-1])
            plus_di = _safe_float(adx_ind.adx_pos().iloc[-1])
            minus_di = _safe_float(adx_ind.adx_neg().iloc[-1])

        # Williams %R
        willr_val = _safe_float(
            ta_lib.momentum.WilliamsRIndicator(range_high, range_low, range_close, lbp=14)
            .williams_r()
            .iloc[-1]
        ) if len(range_df) >= 14 else None

        # CCI
        cci_val = _safe_float(
            ta_lib.trend.CCIIndicator(range_high, range_low, range_close, window=14).cci().iloc[-1]
        ) if len(range_df) >= 14 else None

        # ATR
        atr_val = _safe_float(
            ta_lib.volatility.AverageTrueRange(range_high, range_low, range_close, window=14)
            .average_true_range()
            .iloc[-1]
        ) if len(range_df) >= 14 else None

        osc_list: List[OscillatorIndicator] = [
            OscillatorIndicator(
                name="RSI(14)",
                value=_safe_round(rsi_val),
                signal=self._classify_rsi(rsi_val),
            ),
            OscillatorIndicator(
                name=STOCH_INDICATOR_NAME,
                value=_safe_round(stoch_k),
                signal=self._classify_stoch(stoch_k),
            ),
            OscillatorIndicator(
                name="StochRSI(14)",
                value=_safe_round(stochrsi_k),
                signal=self._classify_stochrsi(stochrsi_k),
            ),
            OscillatorIndicator(
                name="MACD(12,26)",
                value=_safe_round_price(macd_line),
                signal=self._classify_macd(macd_line, macd_signal_val),
            ),
            OscillatorIndicator(
                name="ADX(14)",
                value=_safe_round(adx_val),
                signal=self._classify_adx(adx_val, plus_di, minus_di),
            ),
            OscillatorIndicator(
                name="Williams %R",
                value=_safe_round(willr_val),
                signal=self._classify_williams(willr_val),
            ),
            OscillatorIndicator(
                name="CCI(14)",
                value=_safe_round(cci_val),
                signal=self._classify_cci(cci_val),
            ),
            OscillatorIndicator(
                name="ATR(14)",
                value=_safe_round_price(atr_val),
                signal=IndicatorSignal.NEUTRAL,  # ATR is non-directional
            ),
        ]

        # ── Drop the indicators this source cannot compute ───
        #
        # CoinGecko's `market_chart` carries close and volume but NO intraday high/low,
        # so five of the eight oscillators have no real inputs. Substituting close for
        # high/low would invent a range that was never observed; emitting them as
        # NEUTRAL would be worse still (see the gauge note below). They are removed.
        if not _has_high_low:
            _needs_high_low = {STOCH_INDICATOR_NAME, "ADX(14)", "Williams %R", "CCI(14)", "ATR(14)"}
            dropped = [o.name for o in osc_list if o.name in _needs_high_low]
            osc_list = [o for o in osc_list if o.name not in _needs_high_low]
            logger.info(
                "Technical analysis: omitting %s — this price source carries no "
                "intraday high/low", ", ".join(dropped),
            )

        # ── Gauge scoring ────────────────────────────────────
        # NET score: BUY pulls up, SELL pulls down, NEUTRAL sits at the 0.5 midpoint.
        # The old `buy_count / TOTAL_INDICATORS` counted ONLY buys, so an all-NEUTRAL
        # set (e.g. a freshly-listed ticker with <15 candles → every indicator None →
        # NEUTRAL) collapsed to gauge 0.0 → a fabricated "Strong Sell", and every
        # NEUTRAL indicator was silently scored as bearish (systematic bearish bias).
        #
        # 🔴 The denominator is the number of indicators ACTUALLY COMPUTED, not the
        # constant 18. With five dropped, a hardcoded 18 leaves five phantom neutrals in
        # `neutral_count` and — worse — caps the gauge's reachable range at
        # [0.5 − 13/36, 0.5 + 13/36] = [0.139, 0.861], so crypto could **never** reach
        # STRONG BUY or STRONG SELL however unanimous the real signals were. Every crypto
        # verdict would sit systematically closer to neutral, and "N of 18" would count
        # rows that were never shipped.
        # Only rows that were actually COMPUTED count. A null value is "needs more
        # history", not "neutral" — see the method docstring. `computed_total` is the
        # honest denominator; `denominator` keeps the division alive when it is 0.
        all_signals = [
            i.signal for i in (*ma_list, *osc_list) if i.value is not None
        ]
        computed_total = len(all_signals)
        buy_count = sum(1 for s in all_signals if s == IndicatorSignal.BUY)
        sell_count = sum(1 for s in all_signals if s == IndicatorSignal.SELL)
        neutral_count = computed_total - buy_count - sell_count
        if computed_total < _MIN_GAUGE_INDICATORS:
            # Too few readings to call it — see `_MIN_GAUGE_INDICATORS`.
            if computed_total:
                logger.info(
                    "Technical analysis: only %d indicator(s) computable on a %d-bar "
                    "frame — holding at the midpoint rather than scoring the sample",
                    computed_total, len(df),
                )
            gauge_value = 0.5
            signal = TechnicalSignal.HOLD
        else:
            gauge_value = min(
                1.0, max(0.0, 0.5 + (buy_count - sell_count) / (2 * computed_total))
            )
            signal = _gauge_to_signal(gauge_value)

        # "N of 18 indicators" should reflect the count AGREEING with the verdict,
        # not always the buy_count.
        if signal in (TechnicalSignal.BUY, TechnicalSignal.STRONG_BUY):
            matching = buy_count
        elif signal in (TechnicalSignal.SELL, TechnicalSignal.STRONG_SELL):
            matching = sell_count
        else:
            matching = neutral_count

        result = TechnicalIndicatorResult(
            signal=signal,
            matching_indicators=matching,
            # The wire number must match the rows actually shipped — iOS renders it
            # verbatim as "N of M indicators".
            total_indicators=computed_total,
        )
        return result, gauge_value, ma_list, osc_list

    # ── Signal classifiers ────────────────────────────────────

    @staticmethod
    def _classify_ma_signal(
        price: float, ma_val: Optional[float]
    ) -> IndicatorSignal:
        # `ma_val == 0` guard: _safe_float keeps a legitimate 0.0 (not None), and
        # `(price - 0) / 0` would raise ZeroDivisionError → 500 the whole response.
        if ma_val is None or ma_val == 0:
            return IndicatorSignal.NEUTRAL
        pct = (price - ma_val) / ma_val
        if pct > 0.005:
            return IndicatorSignal.BUY
        if pct < -0.005:
            return IndicatorSignal.SELL
        return IndicatorSignal.NEUTRAL

    @staticmethod
    def _classify_rsi(rsi: Optional[float]) -> IndicatorSignal:
        if rsi is None:
            return IndicatorSignal.NEUTRAL
        if rsi < 30:
            return IndicatorSignal.BUY
        if rsi > 70:
            return IndicatorSignal.SELL
        return IndicatorSignal.NEUTRAL

    @staticmethod
    def _classify_stoch(k: Optional[float]) -> IndicatorSignal:
        if k is None:
            return IndicatorSignal.NEUTRAL
        if k < 20:
            return IndicatorSignal.BUY
        if k > 80:
            return IndicatorSignal.SELL
        return IndicatorSignal.NEUTRAL

    @staticmethod
    def _classify_stochrsi(v: Optional[float]) -> IndicatorSignal:
        if v is None:
            return IndicatorSignal.NEUTRAL
        if v < 20:
            return IndicatorSignal.BUY
        if v > 80:
            return IndicatorSignal.SELL
        return IndicatorSignal.NEUTRAL

    @staticmethod
    def _classify_macd(
        macd_line: Optional[float], signal_line: Optional[float]
    ) -> IndicatorSignal:
        if macd_line is None or signal_line is None:
            return IndicatorSignal.NEUTRAL
        if macd_line > signal_line:
            return IndicatorSignal.BUY
        if macd_line < signal_line:
            return IndicatorSignal.SELL
        return IndicatorSignal.NEUTRAL

    @staticmethod
    def _classify_adx(
        adx: Optional[float],
        plus_di: Optional[float],
        minus_di: Optional[float],
    ) -> IndicatorSignal:
        if adx is None or plus_di is None or minus_di is None:
            return IndicatorSignal.NEUTRAL
        if adx > 25:
            if plus_di > minus_di:
                return IndicatorSignal.BUY
            if minus_di > plus_di:
                return IndicatorSignal.SELL
        return IndicatorSignal.NEUTRAL

    @staticmethod
    def _classify_williams(wr: Optional[float]) -> IndicatorSignal:
        if wr is None:
            return IndicatorSignal.NEUTRAL
        if wr < -80:
            return IndicatorSignal.BUY
        if wr > -20:
            return IndicatorSignal.SELL
        return IndicatorSignal.NEUTRAL

    @staticmethod
    def _classify_cci(cci: Optional[float]) -> IndicatorSignal:
        if cci is None:
            return IndicatorSignal.NEUTRAL
        if cci < -100:
            return IndicatorSignal.BUY
        if cci > 100:
            return IndicatorSignal.SELL
        return IndicatorSignal.NEUTRAL

    # ── Detail computations ───────────────────────────────────

    @staticmethod
    def _compute_pivot_points(
        df: pd.DataFrame, completed: Optional[date] = None
    ) -> PivotPointsData:
        """Classic pivot points from the H/L/C of the newest FINISHED daily bar.

        ``completed`` is the newest finished session (`_completed_session`). The second-newest
        row is that bar only while today's is still forming: from the close until the next
        open the newest row is the finished one, and Apple's "resistance" sat below its own
        price (2026-12-27). A coin (None) never closes, so its newest row always forms.
        """
        if completed is not None:
            finished = df[df.index < pd.Timestamp(completed) + pd.Timedelta(days=1)]
        else:
            finished = df.iloc[:-1] if len(df) >= 2 else df
        if finished.empty:
            return PivotPointsData(method="Classic Method", levels=[])
        prev = finished.iloc[-1]
        # The df is dropna'd on `close` only (see _fetch_daily_ohlcv), so a bar can
        # carry a NaN high/low (pd.to_numeric coerced a missing/non-numeric field).
        # A raw float(NaN) here would poison every REQUIRED PivotPointLevel.value (and
        # the SupportResistanceLevel.value that reuses them) → allow_nan=False 500s the
        # whole detail sheet. Degrade to no pivot levels, mirroring the volume guard.
        h = _safe_float(prev["high"])
        l_ = _safe_float(prev["low"])
        c = _safe_float(prev["close"])
        # At one price all day (a thinly traded listing) all seven levels are that price.
        if h is None or l_ is None or c is None or h <= l_:
            return PivotPointsData(method="Classic Method", levels=[])

        pivot = (h + l_ + c) / 3
        r1 = 2 * pivot - l_
        s1 = 2 * pivot - h
        r2 = pivot + (h - l_)
        s2 = pivot - (h - l_)
        r3 = h + 2 * (pivot - l_)
        s3 = l_ - 2 * (h - pivot)

        levels = [
            PivotPointLevel(name="R3", value=_round_price(r3), level_type=PivotLevelType.RESISTANCE),
            PivotPointLevel(name="R2", value=_round_price(r2), level_type=PivotLevelType.RESISTANCE),
            PivotPointLevel(name="R1", value=_round_price(r1), level_type=PivotLevelType.RESISTANCE),
            PivotPointLevel(name="Pivot", value=_round_price(pivot), level_type=PivotLevelType.PIVOT),
            PivotPointLevel(name="S1", value=_round_price(s1), level_type=PivotLevelType.SUPPORT),
            PivotPointLevel(name="S2", value=_round_price(s2), level_type=PivotLevelType.SUPPORT),
            PivotPointLevel(name="S3", value=_round_price(s3), level_type=PivotLevelType.SUPPORT),
        ]
        # After a very wide day the outer supports fall below zero, where no price can be.
        return PivotPointsData(
            method="Classic Method", levels=[level for level in levels if level.value > 0])

    @staticmethod
    def _compute_volume_analysis(df: pd.DataFrame) -> VolumeAnalysisData:
        """Volume metrics: current, change, 30d avg, trend, OBV, MFI."""
        # df is dropna'd on `close` only, so the latest bar can carry a NaN volume
        # (pd.to_numeric coerced a missing/non-numeric value). `NaN or 0` is NaN
        # (truthy), which would land in current_volume and serialize to an invalid
        # -JSON `NaN` that crashes the iOS decode. _safe_float degrades NaN→None→0.0,
        # matching every other indicator in this file.
        current_vol = _safe_float(df["volume"].iloc[-1]) or 0.0
        prev_vol = (_safe_float(df["volume"].iloc[-2]) or 0.0) if len(df) >= 2 else 0.0

        # A volume-less history (indices/commodities often have null volume, or a
        # brand-new listing) makes `.mean()` NaN → a raw float() lands NaN in the
        # REQUIRED avg_volume_30d → allow_nan=False 500s the detail sheet. Guard with
        # _safe_float like current_vol/obv/mfi already are.
        avg_30d = (
            (_safe_float(df["volume"].tail(30).mean()) if len(df) >= 30
             else _safe_float(df["volume"].mean())) or 0.0
        )
        vol_change = (
            ((current_vol - prev_vol) / prev_vol * 100) if prev_vol > 0 else 0.0
        )

        # Trend: 5d avg vs 20d avg (only feeds the trend comparison, but guard anyway)
        avg_5d = (_safe_float(df["volume"].tail(5).mean()) or 0.0) if len(df) >= 5 else current_vol
        avg_20d = (_safe_float(df["volume"].tail(20).mean()) or 0.0) if len(df) >= 20 else avg_30d

        if avg_5d > avg_20d * 1.1:
            trend = VolumeTrend.INCREASING
        elif avg_5d < avg_20d * 0.9:
            trend = VolumeTrend.DECREASING
        else:
            trend = VolumeTrend.STABLE

        # OBV over a FIXED window (see `_OBV_WINDOW_BARS`), not the whole fetch: the sum
        # is cumulative from its first bar, so a wider fetch silently rescales it and can
        # flip the sign iOS paints bullish/bearish.
        _obv_frame = df.tail(_OBV_WINDOW_BARS)
        obv_series = ta_lib.volume.OnBalanceVolumeIndicator(
            _obv_frame["close"], _obv_frame["volume"]
        ).on_balance_volume()
        obv_val = _safe_float(obv_series.iloc[-1]) or 0.0
        obv_normalized = obv_val / 1_000_000  # in millions

        # MFI needs high/low. Where the source has none, say so instead of defaulting.
        mfi_val: float = 50.0
        mfi_known = False
        _has_hl = bool(df["high"].notna().any() and df["low"].notna().any())
        if len(df) >= 14 and _has_hl:
            mfi_series = ta_lib.volume.MFIIndicator(
                df["high"], df["low"], df["close"], df["volume"], window=14
            ).money_flow_index()
            computed = _safe_float(mfi_series.iloc[-1])
            if computed is not None:
                mfi_val, mfi_known = computed, True
        if not mfi_known:
            logger.info(
                "Money Flow Index unavailable (high/low absent or too few bars) — "
                "flagged unknown rather than reported as a neutral 50"
            )

        return VolumeAnalysisData(
            current_volume=round(current_vol, 0),
            current_volume_change=round(vol_change, 1),
            avg_volume_30d=round(avg_30d, 0),
            volume_trend=trend,
            obv=round(obv_normalized, 2),
            money_flow_index=round(mfi_val, 2),
            money_flow_index_known=mfi_known,
        )

    @staticmethod
    def _compute_fibonacci(df: pd.DataFrame) -> FibonacciRetracementData:
        """Fibonacci retracement between the 52-week swing high and swing low.

        The window is 365 CALENDAR days off the index, not the last 252 rows: 252 rows
        is 52 weeks of trading days on an equity but only ~36 weeks on a 7-day crypto
        series, and the card is labelled "52-Week".

        Intraday high/low when the source has them (FMP); otherwise the CLOSING swing
        high/low (CoinGecko is close-only), labelled as such. A retracement drawn
        between closing extremes is an accepted convention — what is NOT acceptable is
        the old fallback `high = low = last close`, which put the same price on all
        seven rows: a fully drawn card of identical levels. That, and a flat window
        (`diff <= 0`), still emit NO levels.
        """
        if isinstance(df.index, pd.DatetimeIndex) and len(df):
            window = df[df.index >= df.index[-1] - pd.Timedelta(days=365)]
        else:
            window = df.tail(min(len(df), 252))

        basis = "52-Week Levels"
        # ⚠️ The intraday range must COVER the window it is labelled with. A coin's frame
        # carries real high/low for the last ~30 sessions only (merged from `/ohlc` so the
        # pivots can exist); `window["high"].max()` over that is a 30-day high, and printing
        # it as "52-Week" would be a fabricated number with a confident label. The first row
        # of the window having a range is the test — an equity's whole frame has one.
        _first = window.iloc[0] if len(window) else None
        _range_covers_window = (
            _first is not None
            and _safe_float(_first.get("high")) is not None
            and _safe_float(_first.get("low")) is not None
        )
        # high/low can be all-NaN (df is dropna'd on close only) → float(NaN) poisons
        # the REQUIRED FibonacciLevel.value → 500.
        high = _safe_float(window["high"].max()) if _range_covers_window else None
        low = _safe_float(window["low"].min()) if _range_covers_window else None
        if high is None or low is None:
            high = _safe_float(window["close"].max())
            low = _safe_float(window["close"].min())
            basis = "52-Week Levels · closing prices"
        if high is None or low is None or high - low <= 0:
            logger.info(
                "Fibonacci retracement unavailable — no usable 52-week range in this "
                "price source; emitting no levels rather than a flat retracement"
            )
            return FibonacciRetracementData(timeframe=basis, levels=[])
        diff = high - low

        fib_ratios = [0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0]
        fib_labels = ["0.0%", "23.6%", "38.2%", "50.0%", "61.8%", "78.6%", "100.0%"]

        levels = [
            FibonacciLevel(
                percentage=label,
                value=_round_price(high - diff * ratio),
                is_key=(ratio in (0.0, 0.382, 0.5, 0.618, 1.0)),
            )
            for ratio, label in zip(fib_ratios, fib_labels)
        ]

        return FibonacciRetracementData(timeframe=basis, levels=levels)

    def _compute_support_resistance(
        self, df: pd.DataFrame, completed: Optional[date] = None
    ) -> SupportResistanceData:
        """Derive S/R levels from pivot points, on the side of the price they belong to.

        A level the price has already passed is left out: a "resistance" below the price is
        not one. The Pivot Points card still lists all seven."""
        # Rounded like the levels, so a price sitting exactly on one still counts.
        current_price = _round_price(float(df["close"].iloc[-1]))
        pivot_data = self._compute_pivot_points(df, completed)

        strength_map = {
            "R1": LevelStrength.WEAK,
            "R2": LevelStrength.MODERATE,
            "R3": LevelStrength.STRONG,
            "S1": LevelStrength.WEAK,
            "S2": LevelStrength.MODERATE,
            "S3": LevelStrength.STRONG,
        }

        resistance: List[SupportResistanceLevel] = []
        support: List[SupportResistanceLevel] = []

        for level in pivot_data.levels:
            strength = strength_map.get(level.name, LevelStrength.MODERATE)
            if level.level_type == PivotLevelType.RESISTANCE and level.value >= current_price:
                resistance.append(
                    SupportResistanceLevel(
                        name=level.name, value=level.value, strength=strength
                    )
                )
            elif level.level_type == PivotLevelType.SUPPORT and level.value <= current_price:
                support.append(
                    SupportResistanceLevel(
                        name=level.name, value=level.value, strength=strength
                    )
                )

        return SupportResistanceData(
            current_price=current_price,
            resistance_levels=resistance,
            support_levels=support,
        )


# ── Singleton ────────────────────────────────────────────────────

_service: Optional[TechnicalAnalysisService] = None


def get_technical_analysis_service() -> TechnicalAnalysisService:
    global _service
    if _service is None:
        _service = TechnicalAnalysisService()
    return _service
