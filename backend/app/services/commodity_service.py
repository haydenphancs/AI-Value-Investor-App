"""
Commodity Service — Aggregates FMP data for the CommodityDetailView screen.

Supports commodity symbols like GCUSD (Gold), SIUSD (Silver),
CLUSD (Crude Oil WTI), NGUSD (Natural Gas), etc.
"""

import asyncio
import bisect
import logging
import math
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any, Dict, List, Optional

from app.integrations.fmp import (
    FMPClient,
    FMPNotEntitledException,
    FMPUnavailableException,
    get_fmp_client,
)
from app.schemas.commodity import (
    BenchmarkSummaryResponse,
    CommodityChartPointResponse,
    CommodityDetailResponse,
    CommodityNewsArticleResponse,
    CommodityProfileResponse,
    KeyStatisticItem,
    KeyStatisticsGroupResponse,
    PerformancePeriodResponse,
    RelatedCommodityResponse,
)
from app.services.chart_helper import _finite_or_none, settled_bars, ytd_return
from app.utils.inflight import fail_shared_future
from app.services.benchmark_math import (
    cagr_between,
    format_since,
    overlapping_cagrs,
)
from app.utils.market_hours import ET, to_utc_instant
from app.services.price_service import price_source
from app.services.ticker_report_cache import current_close_cycle_start

logger = logging.getLogger(__name__)


# ── Per-section caches + in-flight dedup (CLAUDE.md invariant #4) ────
#
# This service used ONE key and ONE 5-minute TTL for a nine-section payload whose
# sections range from "moves every second" to "hardcoded constant". Because the key
# included range+interval, every range pill was a separate cold build that re-fetched
# the SAME quote, the SAME 972 KB / 4,333-row daily history and the SAME related quotes.
# Measured: browsing all 7 ranges of one commodity cost 55 FMP calls and pulled 6.6 MB
# of byte-identical history.
#
# Now each section is cached under its own key with a TTL matched to how fast that data
# actually changes, and the expensive range-INDEPENDENT sections are shared by every
# range. Same idea as index_service / stock_overview_service, which already run several
# TTLs inside one service.
#
# The TTL travels WITH the entry (index_service's variant) rather than being passed by
# the reader: the writer knows the section's volatility, and a reader cannot mismatch it.
_cache: Dict[str, tuple] = {}
_CACHE_TTL_SECONDS = 300  # default when a caller declares nothing

# Per-section TTLs, ordered by how fast the underlying data really moves.
#: FRED depth for a commodity screen: the NEWEST this-many daily prints. 12,000 business
#: days is ~46 years, so CL/NG reach their series' first print (DCOILWTICO starts 1986,
#: DHHNGSP 1997) and the ALL range / monthly MA(200) have their whole history. The old
#: 4,000 claimed to "cover ALL" and reached only ~2011. A constant: `limit` is part of
#: FRED's cache key, shared with the quote path.
_FRED_OBSERVATION_LIMIT: int = 12000
_QUOTE_TTL = 45          # live price / intraday key-stat rows
_RELATED_TTL = 60        # sibling commodity quotes — same data class, less prominent
_INTRADAY_CHART_TTL = 60 # 1D/1W bars; the only genuinely per-range fetch
# 12h is the CEILING; both are also cut at the next settled close (`_cache_get_settled`).
# "Daily EOD bars only change at the close" was the premise and it is false for the LAST
# row of an FMP-served (ETF-proxied metal) history — see `_settled_bars` below. A FRED
# series is a daily settlement published days behind, so the cut is a no-op for it.
_HISTORY_TTL = 43_200    # 12h — daily EOD bars, close-cycle aligned
_DERIVED_TTL = 43_200    # 12h — performance / benchmark / daily key stats, all from history
# Shape version of the `derived` bundle, part of BOTH tiers' keys. Bumped whenever a key
# is ADDED that the response reads: a bundle persisted by the previous build lacks it,
# and `.get()` would render "—" for the new rows for up to 12h after a deploy.
# v2 (2026-10-01): `high_52w` / `low_52w` / `ma_50` / `last_date` for the FRED rows.
# v3 (2026-12-21): Performance tiles measure N sessions (was N-1), carry the sibling
# screens' labels ("1 Month" … "10 Years") and a per-tile S&P line; `avg_volume_30d` needs
# a real 30-session window. A v2 row holds the old numbers under the old labels.
_DERIVED_SHAPE = "v3"

# A Performance tile's S&P line compares the SAME DATES, not the same row count: a FRED
# series (WTI, Henry Hub) ends ~5 business days before SPY, so `spy[-(days+1)]..spy[-1]`
# would measure a different window. Each end is SPY's close on or before the commodity
# row's date, and it is refused when that close is more than this many days earlier (a hole
# in either series would otherwise pair windows that do not match).
_SP_ANCHOR_MAX_GAP_DAYS = 7
# The tile's S&P line reads "S&P: +x%", the stock / ETF screens' word (their iOS mappers
# default `benchmarkLabel` to "S&P"); never the schema's longer "S&P 500" default.
_PERFORMANCE_BENCHMARK_LABEL = "S&P"

# "Avg. Volume (30D)" promises 30 sessions. The measured mean is kept only when the last 30
# settled rows hold at least this many usable volumes; otherwise it is None and the screen
# falls back to the profile figure under an unqualified "Avg. Volume" label.
_AVG_VOLUME_WINDOW = 30
_AVG_VOLUME_MIN_SESSIONS = 20

# A derived bundle built while SPY's history failed has no S&P line anywhere. Kept this
# long in memory only (never Tier 2), so the next request after it retries the benchmark
# instead of serving a comparison-less card until the next close cycle.
_DERIVED_NO_BENCHMARK_TTL = 300

# 52-week range from daily settlements: the trailing 365 calendar days ending at the last
# row. A series that does not reach back that far (within the gap) has no 52-week range —
# a six-month-old series must not print its half-year range under a "52-Week" label.
_52W_DAYS = 365
_52W_MAX_START_GAP_DAYS = 14

# Hard cap: `_cache_get` only evicts a key when that same key is read again after
# expiry, so on a long-lived Railway process a symbol fetched once would sit resident
# forever. Bounded, evicting least-recently-written. 1024 matches every sibling service
# — 256 was below the ~294 keys this service can hold, so it evicted under normal use.
_CACHE_MAX_ENTRIES = 1024


# ── Settled-close alignment for everything derived from the daily history ─────
#
# Same defect and same shape as `index_service` / `etf_service` (F16-2): FMP's
# `historical-price-eod/full` for the metal proxies (GLD/SLV/PPLT/PALL) includes the
# CURRENT session's partial bar, so the first viewer after 09:30 pinned a ~10-minute
# snapshot as "today's bar" into the derived section and every persisted daily chart for
# 12h — a chart that ended above/below the live level, and every 1M/YTD/1Y return and
# moving average off by the intraday move. Two halves: `_settled_bars` drops rows dated
# after the last SETTLED session (the current close cycle's date, weekday 18:00 ET — the
# same boundary the report cache uses, so FMP has finalised the bar), and
# `_cache_get_settled` / `_tier2_is_fresh` treat an entry written before the current
# cycle as a MISS whatever the rolling TTL says, so the completed bar lands as soon as the
# cycle turns instead of up to 12h later.


def _trailing_year_range(historical: List[Dict]) -> tuple:
    """``(low, high)`` of the positive, finite daily closes in the 365 days ending at the
    last dated row, or ``(None, None)``.

    None when the series does not reach back a full year (its first row is more than
    `_52W_MAX_START_GAP_DAYS` after the window start) or has no usable rows. Malformed
    rows (non-dict, bad date, NaN/zero/negative close) are skipped, never counted."""
    dated: List[tuple] = []
    for row in historical or []:
        if not isinstance(row, dict):
            continue
        close = _finite_or_none(row.get("close"))
        if close is None or close <= 0:
            continue
        try:
            day = date.fromisoformat(str(row.get("date") or "")[:10])
        except ValueError:
            continue
        dated.append((day, close))
    if not dated:
        return (None, None)
    dated.sort(key=lambda dc: dc[0])
    start = dated[-1][0] - timedelta(days=_52W_DAYS)
    if dated[0][0] > start + timedelta(days=_52W_MAX_START_GAP_DAYS):
        return (None, None)
    window = [c for d, c in dated if d >= start]
    return (min(window), max(window))


def _row_date(row: Any) -> Optional[date]:
    """The ISO date of a history row, or None for a non-dict / missing / malformed date."""
    if not isinstance(row, dict):
        return None
    try:
        return date.fromisoformat(str(row.get("date") or "")[:10])
    except ValueError:
        return None


def _dated_close_series(rows: Optional[List[Dict]]) -> tuple:
    """``(days, closes)``: the positive, finite closes sorted by date, as two parallel lists
    for `bisect`. Malformed rows (non-dict, bad date, NaN/zero/negative close) are skipped."""
    pairs: List[tuple] = []
    for row in rows or []:
        day = _row_date(row)
        if day is None:
            continue
        close = _finite_or_none(row.get("close"))
        if close is None or close <= 0:
            continue
        pairs.append((day, close))
    pairs.sort(key=lambda dc: dc[0])
    return [d for d, _ in pairs], [c for _, c in pairs]


def _close_at_or_before(series: tuple, day: Optional[date]) -> Optional[tuple]:
    """``(index, close)`` of the latest entry dated on or before ``day``, or None when there
    is none or it sits more than `_SP_ANCHOR_MAX_GAP_DAYS` before ``day``."""
    days, closes = series
    if day is None or not days:
        return None
    i = bisect.bisect_right(days, day) - 1
    if i < 0 or (day - days[i]).days > _SP_ANCHOR_MAX_GAP_DAYS:
        return None
    return i, closes[i]


def _sp_window_return(
    series: tuple, start_day: Optional[date], end_day: Optional[date],
) -> Optional[float]:
    """The S&P's % return between its closes on or before ``start_day`` and ``end_day``, or
    None when either end is unanchored or both resolve to the same session (no window)."""
    if start_day is None or end_day is None or start_day >= end_day:
        return None
    start, end = _close_at_or_before(series, start_day), _close_at_or_before(series, end_day)
    if start is None or end is None or start[0] >= end[0]:
        return None
    # The siblings' exact expression (`_compute_return`), so a metal fund's S&P line is
    # the ETF screen's to the last bit, not merely to the rounding.
    ret = ((end[1] - start[1]) / start[1]) * 100
    return ret if math.isfinite(ret) else None


def _sp_ytd_return(
    series: tuple, end_day: Optional[date], now: Optional[datetime],
) -> Optional[float]:
    """The S&P's YTD as of the commodity's own last date (the one shared `ytd_return`
    definition, fed only the SPY closes on or before ``end_day``)."""
    if end_day is None or _close_at_or_before(series, end_day) is None:
        return None
    days, closes = series
    upto = bisect.bisect_right(days, end_day)
    ret = ytd_return(
        [{"date": d.isoformat(), "close": c} for d, c in zip(days[:upto], closes[:upto])],
        now,
    )
    return ret if ret is not None and math.isfinite(ret) else None


def _settled_cutoff_date(now: Optional[datetime] = None) -> str:
    """ISO date of the most recent SETTLED session — the last row a daily chart may show."""
    return current_close_cycle_start(now).astimezone(ET).date().isoformat()


def _settled_bars(historical: List[Dict], now: Optional[datetime] = None) -> List[Dict]:
    """The daily rows whose session has settled; anything dated after the current close
    cycle's date is the in-progress bar (or a stray future-dated row) and is dropped.
    Non-dict rows are dropped; a row without a date is kept (every consumer tolerates it)."""
    # The filter is shared (`chart_helper.settled_bars`); the cutoff stays on this module's
    # own `current_close_cycle_start` binding so each service's clock can be frozen alone.
    return settled_bars(historical, _settled_cutoff_date(now))


def _cache_get_settled(key: str) -> Optional[Any]:
    """`_cache_get`, plus a MISS when the entry predates the current close cycle."""
    entry = _cache.get(key)
    if entry is not None and entry[0] < current_close_cycle_start().timestamp():
        _cache.pop(key, None)
        return None
    return _cache_get(key)


def _cache_get(key: str) -> Optional[Any]:
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, value, entry_ttl = entry
    if time.time() - ts > entry_ttl:
        del _cache[key]
        return None
    return value


def _cache_set(key: str, value: Any, ttl: Optional[float] = None) -> None:
    _cache.pop(key, None)
    _cache[key] = (time.time(), value, ttl or _CACHE_TTL_SECONDS)
    if len(_cache) > _CACHE_MAX_ENTRIES:
        for _old in list(_cache.keys())[: len(_cache) - _CACHE_MAX_ENTRIES]:
            _cache.pop(_old, None)


# Thundering-herd guard. Keyed on the FULL request shape, because `chart_data` is built
# from range+interval — keying on the symbol alone is the bug that made the ETF range
# picker a no-op (see etf_service._cache_key).
_inflight: Dict[str, asyncio.Future] = {}


def _commodity_market_status(symbol: str = "") -> str:
    """Honest open/closed string for commodity futures (was hardcoded "Market Open",
    which showed a live status on weekends/holidays over a stale last close).

    CME Globex commodity futures run ~Sunday 6pm ET → Friday 5pm ET (with a short
    daily maintenance break). We conservatively report "Market Closed" only when we
    are confident it is closed — all day Saturday, Sunday before 6pm ET, and Friday
    after 5pm ET — and "Market Open" otherwise (the iOS decoder maps any non-open
    string to a closed state, so this never over-claims 'open'). The ~1h daily break
    is intentionally treated as open to avoid false 'closed' during active sessions.
    """
    # A FRED-sourced screen (WTI, Henry Hub) shows a SETTLED EIA spot print published
    # ~5 business days behind — measured 2026-09-08: DCOILWTICO newest 2026-09-01. Even
    # while the futures pit is open, the number on screen is not live, and "Market Open"
    # over it is the same false-liveness the index `$0.00` badge was. iOS maps any
    # non-"Market Open" string to a closed state, so this degrades cleanly on shipped
    # builds with no client change.
    if symbol and _source_of(symbol) == _COMMODITY_SOURCE_FRED:
        return "Market Closed"

    # An ETF-sourced screen (GLD / SLV / PPLT / PALL) shows the FUND's price, and a fund
    # keeps EQUITY hours — not the ~23h futures session this function was written for.
    # Reporting the futures session over an ETF price would claim the number on screen
    # was live at 03:00 ET, when the last trade was 16:00 the previous day. Same class of
    # error as the index "$0.00 under a live badge", just in the other direction.
    if symbol and _source_of(symbol) == _COMMODITY_SOURCE_ETF and _get_meta(symbol):
        from app.utils.market_hours import (
            SESSION_AFTERHOURS, SESSION_PREMARKET, SESSION_REGULAR, session_phase,
        )

        # PHASE-SPECIFIC, like the ETF's own screen. "Market Open" for the whole 04:00–20:00
        # ET span claimed a 16:00 profile print was live at 07:00, over a Trading Hours
        # card on the same screen reading "9:30 AM – 4:00 PM ET"; the client already maps
        # "Pre-Market" / "After-Hours" (`CommodityMarketStatus(backend:)`).
        return {
            SESSION_PREMARKET: "Pre-Market",
            SESSION_REGULAR: "Market Open",
            SESSION_AFTERHOURS: "After-Hours",
        }.get(session_phase(), "Market Closed")

    now = datetime.now(tz=ZoneInfo("America/New_York"))
    weekday = now.weekday()  # 0=Mon … 5=Sat, 6=Sun
    hour = now.hour
    if weekday == 5:  # Saturday — fully closed
        return "Market Closed"
    if weekday == 6 and hour < 18:  # Sunday before the 6pm ET reopen
        return "Market Closed"
    if weekday == 4 and hour >= 17:  # Friday after the 5pm ET close
        return "Market Closed"
    return "Market Open"


_NO_MARKET_CLOSE: Dict[str, Optional[str]] = {
    "market_closed_date": None,
    "market_closed_time": None,
    "market_closed_timezone": None,
}


def _commodity_market_closed_fields(
    symbol: str, status: str, now: Optional[datetime] = None,
) -> Dict[str, Optional[str]]:
    """The fund's LAST REAL CLOSE for a closed ETF-backed metal screen, else all None.

    GC/SI/PL/PA show GLD/SLV/PPLT/PALL's price, and those funds' own ETF screens say which
    close it is ("Closed Dec 18, 4:00 PM EST", from `market_status_fields()`); the metal
    screen said only "Market Closed". Sent only while ``status`` (this screen's own badge
    string) reads closed, and only when the shared helper agrees — so a boundary instant
    never pairs a live badge with a close stamp. A FRED series (WTI, Henry Hub) has no
    session close at all: its "As Of" row dates the print, so it stays dateless.
    """
    if (status != "Market Closed" or not symbol
            or _source_of(symbol) != _COMMODITY_SOURCE_ETF or not _get_meta(symbol)):
        return dict(_NO_MARKET_CLOSE)
    try:
        from app.utils.market_hours import WIRE_STATUS_CLOSED, market_status_fields
        fields = market_status_fields(now)
    except Exception as e:
        logger.warning(
            "Commodity %s: last-close stamp unavailable (%s: %s) — the closed badge "
            "goes out without its close line", symbol, type(e).__name__, e,
        )
        return dict(_NO_MARKET_CLOSE)
    if fields.get("status") != WIRE_STATUS_CLOSED or not fields.get("date"):
        return dict(_NO_MARKET_CLOSE)
    return {
        "market_closed_date": fields.get("date"),
        "market_closed_time": fields.get("time"),
        "market_closed_timezone": fields.get("timezone"),
    }


# ── Commodity metadata ────────────────────────────────────────────

# ── Commodity screens: fourteen became six, and every one names its source ──────
#
# FMP 402s all fourteen `*USD` futures codes (`BLOCKED_COMMODITY_SYMBOLS`) — commodity
# market data is a package that is not on the Order Form. Each surviving screen is served
# by something entitled, and the eight that had no honest source were REMOVED rather than
# re-pointed at something that lies.
#
# 🔴 REMOVED — no proxy exists (every candidate ETN is DELISTED, verified 2026-09-08:
#    `isActivelyTrading=false`, zero rows on `historical-price-eod/full`):
#      KC coffee  — JO, JJOFF, SGG   all empty
#      CT cotton  — BAL, JJCTF       all empty
#      CC cocoa   — NIB, CHOC        all empty
#    ⚠️ `COCO` is NOT cocoa. It is **The Vita Coco Company, Inc.**, a NASDAQ beverage
#    stock that trades happily and would have rendered a coconut-water share price under
#    a "Cocoa" heading. A ticker that resolves is not a proxy that is correct.
#
# 🔴 REMOVED — a proxy exists but it is futures-based, and futures funds are a different
#    asset from the commodity. Measured drift vs the underlying benchmark, 2021-01→2026-07:
#      HG copper   CPER  +10.7pp
#      ZC corn     CORN  +12.6pp
#      ZS soybeans SOYB  +37.1pp
#      SB sugar    CANE  +46.2pp
#      ZW wheat    WEAT  −20.5pp
#    (For scale, the same structure gives USO **+202pp** vs WTI and UNG **−69.9pp** vs
#    Henry Hub — roll yield, not tracking error.) `fmp-16-datasets-build-or-free.md`
#    rules these DROP. Do not "restore" one: a wrong number under a commodity heading is
#    worse than an absent screen.
#
# ✅ KEPT — energy from FRED spot, metals from PHYSICALLY-BACKED funds, which hold the
#    metal itself and so have no roll at all (GLD vs IAU drifts −1.8pp over 5.5 years,
#    i.e. the expense-ratio difference and nothing else).
#
# ⚠️ FRED's EIA series publish ~5 BUSINESS DAYS behind (measured 2026-09-08: DCOILWTICO
#    newest 2026-09-01, while FRED's own DGS10 was at 09-04). That is noise inside a
#    3-month macro window but NOT acceptable under a live badge, so a `fred`-sourced
#    screen reports its as-of date and never claims an open market.
_COMMODITY_SOURCE_FRED = "fred"
_COMMODITY_SOURCE_ETF = "etf"

# ⚠️ Every field on these profiles describes the INSTRUMENT WHOSE NUMBER IS SHOWN — the
# same rule as the header label. GC/SI/PL/PA are NYSE Arca funds (GLD/SLV/PPLT/PALL):
# equity hours, a $0.01 tick, and no contract — `contract_size`/`tick_size` are sent
# EMPTY rather than invented (iOS hides an empty row). CL/NG are EIA daily spot
# settlements via FRED: no exchange session, no contract. The COMEX/NYMEX futures
# metadata that used to sit here described GCUSD/CLUSD, which no screen shows.
_COMMODITY_PROFILES: Dict[str, Dict[str, Any]] = {
    "GC": {
        "name": "SPDR Gold Shares",
        "fmp_symbol": "GCUSD",
        "source": _COMMODITY_SOURCE_ETF,
        "ref": "GLD",
        "ref_name": "SPDR Gold Shares",
        "category": "metals",
        "exchange": "NYSE Arca",
        "trading_hours": "Mon–Fri 9:30 AM – 4:00 PM ET",
        "contract_size": "",
        "unit": "share",
        "tick_size": "$0.01",
        "major_producers": "China, Australia, Russia, USA, Canada",
        "major_consumers": "China, India, USA, Germany, Turkey",
        "description": "SPDR Gold Shares (GLD) is an exchange-traded fund that holds physical gold. Prices shown here are the FUND'S SHARE PRICE, not the gold spot price — a share represents a fraction of an ounce. Gold is a precious metal widely regarded as a store of value and safe-haven asset. Prices are driven by inflation expectations, interest rates, geopolitical risk, and US dollar strength. Central banks hold gold as reserve assets, and demand spans jewelry, electronics, and investment products.",
        "related": ["SIUSD", "PLUSD", "PAUSD"],
    },
    "SI": {
        "name": "iShares Silver Trust",
        "fmp_symbol": "SIUSD",
        "source": _COMMODITY_SOURCE_ETF,
        "ref": "SLV",
        "ref_name": "iShares Silver Trust",
        "category": "metals",
        "exchange": "NYSE Arca",
        "trading_hours": "Mon–Fri 9:30 AM – 4:00 PM ET",
        "contract_size": "",
        "unit": "share",
        "tick_size": "$0.01",
        "major_producers": "Mexico, Peru, China, Poland, Chile",
        "major_consumers": "USA, India, Japan, China, Germany",
        "description": "iShares Silver Trust (SLV) is an exchange-traded fund that holds physical silver. Prices shown here are the FUND'S SHARE PRICE, not the silver spot price — a share represents a fraction of an ounce. Silver is both a precious and industrial metal. It is used in electronics, solar panels, medical devices, and jewelry. Silver prices correlate with gold but are more volatile due to its dual nature as a store of value and industrial commodity.",
        "related": ["GCUSD", "PLUSD", "PAUSD"],
    },
    "PL": {
        "name": "abrdn Physical Platinum Shares",
        "fmp_symbol": "PLUSD",
        "source": _COMMODITY_SOURCE_ETF,
        "ref": "PPLT",
        "ref_name": "abrdn Physical Platinum Shares ETF",
        "category": "metals",
        "exchange": "NYSE Arca",
        "trading_hours": "Mon–Fri 9:30 AM – 4:00 PM ET",
        "contract_size": "",
        "unit": "share",
        "tick_size": "$0.01",
        "major_producers": "South Africa, Russia, Zimbabwe, Canada, USA",
        "major_consumers": "China, Europe, Japan, USA",
        "description": "abrdn Physical Platinum Shares (PPLT) is an exchange-traded fund that holds physical platinum. Prices shown here are the FUND'S SHARE PRICE, not the platinum spot price — a share represents a fraction of an ounce. Platinum is a rare precious metal used heavily in automotive catalytic converters, jewelry, and industrial applications. Supply is concentrated in South Africa, making prices sensitive to mining disruptions and energy costs there.",
        "related": ["PAUSD", "GCUSD", "SIUSD"],
    },
    "PA": {
        "name": "abrdn Physical Palladium Shares",
        "fmp_symbol": "PAUSD",
        "source": _COMMODITY_SOURCE_ETF,
        "ref": "PALL",
        "ref_name": "abrdn Physical Palladium Shares ETF",
        "category": "metals",
        "exchange": "NYSE Arca",
        "trading_hours": "Mon–Fri 9:30 AM – 4:00 PM ET",
        "contract_size": "",
        "unit": "share",
        "tick_size": "$0.01",
        "major_producers": "Russia, South Africa, Canada, USA, Zimbabwe",
        "major_consumers": "China, Europe, USA, Japan",
        "description": "abrdn Physical Palladium Shares (PALL) is an exchange-traded fund that holds physical palladium. Prices shown here are the FUND'S SHARE PRICE, not the palladium spot price — a share represents a fraction of an ounce. Palladium is a precious metal used primarily in gasoline-engine catalytic converters. Supply is highly concentrated in Russia and South Africa, and prices are sensitive to auto production cycles and substitution with platinum.",
        "related": ["PLUSD", "GCUSD", "SIUSD"],
    },
    "CL": {
        "name": "Crude Oil WTI",
        "fmp_symbol": "CLUSD",
        "source": _COMMODITY_SOURCE_FRED,
        "ref": "DCOILWTICO",
        "ref_name": "WTI spot, Cushing OK (EIA via FRED)",
        "category": "energy",
        "exchange": "Spot — Cushing, OK (EIA via FRED)",
        "trading_hours": "Daily settlement, published ~5 business days behind",
        "contract_size": "",
        "unit": "barrel",
        "tick_size": "",
        "major_producers": "USA, Saudi Arabia, Russia, Canada, Iraq",
        "major_consumers": "USA, China, India, Japan, Russia",
        "description": "West Texas Intermediate (WTI) is the US benchmark crude oil grade, priced at Cushing, Oklahoma. Prices respond to OPEC+ supply decisions, US shale output, inventory data, and global demand expectations.",
        "related": ["NGUSD"],
    },
    "NG": {
        "name": "Natural Gas",
        "fmp_symbol": "NGUSD",
        "source": _COMMODITY_SOURCE_FRED,
        "ref": "DHHNGSP",
        "ref_name": "Henry Hub spot (EIA via FRED)",
        "category": "energy",
        "exchange": "Spot — Henry Hub (EIA via FRED)",
        "trading_hours": "Daily settlement, published ~5 business days behind",
        "contract_size": "",
        "unit": "mmbtu",
        "tick_size": "",
        "major_producers": "USA, Russia, Iran, Qatar, Canada",
        "major_consumers": "USA, Russia, China, Iran, Japan",
        "description": "Henry Hub natural gas is the North American benchmark. Prices are driven by weather-linked heating and cooling demand, storage levels, LNG export volumes, and associated production from oil drilling.",
        "related": ["CLUSD"],
    },
}

#: Screens deliberately withdrawn in Phase 4, with the reason surfaced to the caller.
#: Kept as data rather than deleted silently: these symbols still exist in
#: `asset_class._COMMODITY_SYMBOLS` (which classifies them for market-hours and news
#: routing) and can still arrive from a watchlist row saved before the change.
# Equity/ETF proxies whose news is ABOUT this commodity. FMP has no commodity news feed,
# so `news/stock` for a futures code (`GCUSD`) returns nothing at all.
#
# Lives here rather than in `endpoints/commodities.py` because two callers need it: the
# `/commodities/{symbol}/news` route AND `news_cache_service`'s scope router, which serves
# the Updates tab. Only the six covered roots appear — the withdrawn ones refuse.
COMMODITY_NEWS_TICKERS: Dict[str, str] = {
    "GC": "GLD,IAU,GOLD,NEM,AEM",
    "SI": "SLV,PAAS,WPM,AG",
    "CL": "USO,XLE,CVX,XOM,OXY",
    "NG": "UNG,LNG,AR,EQT",
    "PL": "PPLT,SBSW",
    "PA": "PALL,SBSW",
}


_WITHDRAWN_COMMODITIES: Dict[str, str] = {
    "KC": "coffee", "CT": "cotton", "CC": "cocoa",
    "HG": "copper", "ZW": "wheat", "ZC": "corn", "ZS": "soybeans", "SB": "sugar",
    # The remaining roots `asset_class._COMMODITY_SYMBOLS` classifies as commodities. They
    # fell through to `_resolve_fmp_symbol` → the generic entitlement error, which iOS
    # renders with a retry button that can never succeed; this table is what turns that
    # into the contractual FMP_NOT_ENTITLED with a human reason.
    "LB": "lumber", "OJ": "orange juice", "Z": "wheat",
}


def _resolve_fmp_symbol(symbol: str) -> str:
    symbol = symbol.upper().replace("USD", "")
    meta = _COMMODITY_PROFILES.get(symbol)
    if meta:
        return meta["fmp_symbol"]
    if not symbol.endswith("USD"):
        return f"{symbol}USD"
    return symbol


def _resolve_name(symbol: str) -> str:
    symbol = symbol.upper().replace("USD", "")
    meta = _COMMODITY_PROFILES.get(symbol)
    return meta["name"] if meta else symbol


def _get_meta(symbol: str) -> Dict[str, Any]:
    symbol = symbol.upper().replace("USD", "")
    return _COMMODITY_PROFILES.get(symbol, {})


def _root(symbol: str) -> str:
    return (symbol or "").upper().replace("USD", "")


def _raise_if_withdrawn(symbol: str) -> None:
    """Refuse a screen we deliberately stopped covering, with the reason.

    Raising the CONTRACTUAL exception rather than the transient one matters: retrying
    can never help, and `FMP_NOT_ENTITLED` is the code iOS already branches on. Without
    this the symbol would fall through to `{root}USD`, get refused by the entitlement
    guard anyway, and surface as a generic upstream error that invites a retry loop.
    """
    root = _root(symbol)
    reason = _WITHDRAWN_COMMODITIES.get(root)
    if reason:
        raise FMPNotEntitledException(
            f"{reason.title()} ({root}) is no longer covered: FMP's commodity package is "
            f"not on the Order Form, and every available proxy is either delisted or a "
            f"futures fund whose roll yield makes it a different asset."
        )


def _source_of(symbol: str) -> str:
    return (_get_meta(symbol) or {}).get("source") or _COMMODITY_SOURCE_ETF


def _ref_of(symbol: str) -> str:
    """The entitled instrument or FRED series actually behind this screen."""
    meta = _get_meta(symbol) or {}
    return meta.get("ref") or _resolve_fmp_symbol(symbol)


def etf_ref_for(symbol: str) -> Optional[str]:
    """The listed fund behind an ETF-sourced commodity screen (GC → GLD), or None.

    None for a FRED daily series (CL, NG: no intraday at all), a withdrawn root and an
    unprofiled symbol — the after-hours line (`extended_hours_service`) reads nothing for
    those, rather than guessing at an instrument the screen does not show.
    """
    meta = _get_meta(symbol)
    if not meta or meta.get("source") != _COMMODITY_SOURCE_ETF:
        return None
    return meta.get("ref") or None


# ── Day High / Day Low contain the live price (2026-12-22, backend-assets-1) ──
#
# A metal fund's session range (`_get_session_ohl`) is the max/min of its COMPLETED
# 5-minute bars, cached `_QUOTE_TTL`, while the header price is the profile quote — ahead
# of the newest bar even when both are fresh. On a new intraday high the screen showed the
# price ABOVE its own Day High in one payload. `crypto_service._contain_live_prints` and
# the index screen widen for the same reason; restricted to regular hours, when the price
# and the range describe the SAME session (pre-market shows the previous session's range;
# an after-hours print is not part of the regular session's range).


def _is_live_print(value: Any) -> bool:
    """A usable price print: a finite number above zero (never a bool, NaN or a 0 sentinel)."""
    return (
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and math.isfinite(value) and value > 0
    )


def _contain_price_in_day_range(price: Any, day_high: Any, day_low: Any) -> tuple:
    """`(day_high, day_low)` widened to contain `price`. Pure; no clock.

    Only an end that is already KNOWN (finite, > 0) is widened: a single print never
    builds a range out of nothing, so an unknown end (0 / None, rendered "—") stays
    unknown. A non-finite or non-positive price widens nothing.
    """
    if not _is_live_print(price):
        return day_high, day_low
    if _is_live_print(day_high):
        day_high = max(day_high, price)
    if _is_live_print(day_low):
        day_low = min(day_low, price)
    return day_high, day_low


def _session_range_is_live(label: str) -> bool:
    """True only while the session Open / High / Low describe TODAY's regular session —
    read through `stock_overview_service`'s own clock bindings, the ones `session_ohl_for`
    and `_get_session_ohl`'s key read. Never raises: a failed clock read widens nothing."""
    try:
        from app.services import stock_overview_service as _sos

        return (
            _sos.session_phase() == _sos.SESSION_REGULAR
            and _sos.ohl_target_session() == _sos.session_trading_date()
        )
    except Exception as e:
        logger.warning(
            "[ohl-widen-skipped] %s: session clock failed (%s: %s) — Day High / Day Low "
            "shown as cached, not widened to the live price", label, type(e).__name__, e,
        )
        return False



def _normalized_published_at(article: Dict[str, Any]) -> str:
    """FMP's publishedDate as a true UTC instant, falling back to the raw string.

    The wall clock FMP sends is naive America/New_York. The News tab now serves a
    normalised UTC instant (news_cache_service._sanitize_published_at), and this
    builder bypasses that path entirely, so without this the same article reads 4h
    apart on the commodity screen and the News tab. The field is REQUIRED, so an
    unparseable value degrades to the raw string rather than None (a None 500s the
    whole commodity detail — see the guard note at the call site).
    """
    raw = article.get("publishedDate") or article.get("published_date") or ""
    dt = to_utc_instant(raw)
    return dt.isoformat() if dt is not None else raw


class CommodityService:
    """Aggregates FMP data for the Commodity Detail screen."""

    def __init__(self):
        self.fmp: FMPClient = get_fmp_client()

    async def get_commodity_detail(
        self, symbol: str, chart_range: str = "3M", interval: str = None
    ) -> CommodityDetailResponse:
        """Cache-aside wrapper (per-section Tier 1 + in-flight dedup) around the build.

        The ASSEMBLED response keeps a short TTL deliberately. Its slow sections are now
        cached individually for 12h, so a rebuild here costs zero FMP calls when they are
        warm — but the price header is part of this payload, and a 5-minute assembled TTL
        would serve a 5-minute-old price on a screen whose whole point is a live quote.
        Short outer TTL + long inner TTLs is the combination that gives both.
        """
        cache_key = f"{symbol.upper().strip()}_{chart_range}_{interval or 'default'}"

        cached = _cache_get(cache_key)
        if cached is not None:
            logger.info("Commodity detail in-memory HIT for %s", cache_key)
            return cached

        # SHIELDED join: a joiner that gives up must not cancel the shared future and
        # take every other waiter down with it.
        if cache_key in _inflight:
            logger.info("Commodity detail in-flight JOIN for %s", cache_key)
            return await asyncio.shield(_inflight[cache_key])

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[cache_key] = future
        try:
            result = await self._build_commodity_detail(
                symbol, chart_range=chart_range, interval=interval
            )
            # Degradation gate. A build whose quote AND history both failed still returns
            # (the price falls back to the last close), but caching it pins the hole for
            # the whole TTL — the defect profit_power_service's gate exists to prevent.
            # The per-section caches already refuse to store their own empty results, so
            # this is the last line: never pin a priceless response.
            # `getattr`, not attribute access: the gate must judge only what it can
            # actually inspect. A build that is not a CommodityDetailResponse (test
            # doubles, future shapes) has no price to assess, so it is cached normally
            # rather than crashing the request on an AttributeError.
            price = getattr(result, "current_price", None)
            if price is None or price > 0:
                _cache_set(cache_key, result, _QUOTE_TTL)
            else:
                logger.warning(
                    "Commodity detail NOT cached for %s — no usable price "
                    "(degraded build); will rebuild on the next request",
                    cache_key,
                )
            if not future.done():
                future.set_result(result)
            return result
        except asyncio.CancelledError:
            # CancelledError is a BaseException, so it skips the handler below and would
            # leave the future unresolved — every joiner would hang for the life of the
            # process. Hand them a normal exception, then honour our own cancellation.
            fail_shared_future(future, RuntimeError("commodity detail fetch was cancelled"))
            raise
        except Exception as e:
            fail_shared_future(future, e)
            raise
        finally:
            _inflight.pop(cache_key, None)

    async def get_commodity_core(
        self,
        symbol: str,
        chart_range: str = "3M",
        interval: Optional[str] = None,
    ) -> "CommodityCoreResponse":
        """FIRST PAINT: the header line and, when it is free, the chart.

        Deliberately NOT a projection of the full build — that is what
        `get_commodity_quote` is, and it is why `/quote` cannot serve first paint: on a
        cold cache it pays the entire assembly. This calls the SAME per-section builders,
        just two of them, so there is still exactly one code path per number.

        Never touches `_get_derived` (the daily history plus the S&P benchmark leg) or the
        related-quote fan-out.
        """
        from app.schemas.commodity import CommodityCoreResponse

        # Strip only a TRAILING "USD" pair suffix — a global replace is the bug the crypto
        # endpoint was fixed for (it turned USDT into T). Same three lines as the full
        # build, deliberately: a core that resolved a symbol differently would be a
        # different asset.
        symbol = symbol.upper().strip()
        if len(symbol) > 3 and symbol.endswith("USD"):
            symbol = symbol[:-3]
        _raise_if_withdrawn(symbol)
        fmp_symbol = _resolve_fmp_symbol(symbol)
        commodity_name = _resolve_name(symbol)

        quote, chart_points = await asyncio.gather(
            self._get_quote(fmp_symbol),
            self._get_chart(fmp_symbol, chart_range, interval, fast_only=True),
            return_exceptions=True,
        )
        if isinstance(chart_points, BaseException) or not isinstance(chart_points, list):
            logger.warning(
                "Commodity core chart failed for %s: %r — serving the header alone",
                fmp_symbol, chart_points,
            )
            chart_points = []
        if isinstance(quote, BaseException) or not isinstance(quote, dict):
            quote = {}

        price = _finite_or_none(quote.get("price")) or 0
        if price <= 0:
            # A zero-price core would paint "$0.00" as the FIRST thing on screen. Refuse:
            # the client fetches core with `try?`, so the skeleton simply stays up.
            #
            # TYPED, not a bare ValueError — the index twin (`index_service.get_index_core`)
            # was fixed the same way: `classify_exception` has no rule for ValueError, so
            # it fell through to REPORT_GENERATION_FAILED (502, "we broke", Sentry) for what
            # is an upstream-has-nothing condition (503 FMP_UNAVAILABLE, retryable).
            raise FMPUnavailableException(
                f"commodity core has no usable price for {symbol}"
            )

        _raw_change = _finite_or_none(quote.get("change"))
        _raw_pct = (_finite_or_none(quote.get("changePercentage"))
                    if quote.get("changePercentage") is not None
                    else _finite_or_none(quote.get("changesPercentage")))
        # `is not None`, never truthiness: an explicit 0.0 is a KNOWN flat day; only an
        # absent change (a FRED series with a single observation, a profile row without
        # one) is unknown, and that must not render as "+$0.00 (+0.00%)".
        change_known = _raw_change is not None or _raw_pct is not None
        change = _raw_change or 0
        change_pct = _raw_pct or 0
        prev_close = _finite_or_none(quote.get("previousClose")) or 0
        if not change_pct and change and prev_close:
            try:
                change_pct = round((float(change) / float(prev_close)) * 100, 4)
            except (ValueError, TypeError, ZeroDivisionError):
                change_pct = 0

        chart_data = []
        for row in chart_points:
            # Defensive on BOTH required fields. `close` is a required float on the
            # response model, so a NaN or a missing key here serialises to an invalid
            # JSON token and 500s the screen from inside Starlette — where this method's
            # caller cannot catch it.
            if not isinstance(row, dict):
                continue
            date = row.get("date")
            close = _finite_or_none(row.get("close") or row.get("adjClose"))
            if not date or close is None or close <= 0:
                continue
            chart_data.append(CommodityChartPointResponse(
                date=date,
                open=_finite_or_none(row.get("open")),
                high=_finite_or_none(row.get("high")),
                low=_finite_or_none(row.get("low")),
                close=close,
                volume=_finite_or_none(row.get("volume")),
            ))

        # The full build's pairing: one status string, and the close stamp derived FROM it
        # (no I/O), so first paint already says which close a closed metal shows.
        market_status = _commodity_market_status(fmp_symbol)
        return CommodityCoreResponse(
            symbol=symbol,
            name=commodity_name,
            current_price=round(price, 2),
            price_change=round(change, 2),
            price_change_percent=round(change_pct, 2),
            change_known=change_known,
            market_status=market_status,
            **_commodity_market_closed_fields(fmp_symbol, market_status),
            chart_data=chart_data,
        )

    async def get_commodity_chart(
        self, symbol: str, chart_range: str = "3M", interval: Optional[str] = None
    ) -> Dict[str, Any]:
        """`{symbol, prices}` for one range — the chart alone (see
        `etf_service.get_etf_chart`). The SAME symbol mapping and builder as the detail's
        `chart_data` (`_resolve_fmp_symbol`, then `_get_chart`: the ETF ref's regular
        session, or FRED's daily spot, which has no intraday)."""
        display = symbol.upper().strip()
        # Like every other commodity entry point: a withdrawn screen is refused with the
        # contractual FMP_NOT_ENTITLED, never served an empty chart that invites a retry.
        _raise_if_withdrawn(display)
        fmp_symbol = _resolve_fmp_symbol(display)
        bars = await self._get_chart(fmp_symbol, chart_range, interval, strict=True)
        return {"symbol": display, "prices": list(bars or [])}

    async def get_commodity_quote(
        self,
        symbol: str,
        chart_range: Optional[str] = None,
        interval: Optional[str] = None,
    ) -> "CommodityQuoteResponse":
        """The light slice behind `GET /commodities/{symbol}/quote`.

        PROJECTED from the full build rather than assembled from a second, parallel set
        of section-builders. That is deliberate: every section is already cached, so the
        full assembly costs ZERO extra FMP calls here, and a second assembly path for the
        same fields is exactly how two code paths drift into disagreeing about the same
        number — the failure mode this whole pass has been unpicking.

        What the client actually gains is the WIRE payload: ~2 KB instead of ~10 KB, and
        no need to replace its entire view model on a 30-second tick. The sections dropped
        here (`performance_periods`, `benchmark_summary`, `commodity_profile`,
        `news_articles`) are all range-independent and cannot change between refreshes.
        """
        from app.schemas.commodity import CommodityQuoteResponse

        full = await self.get_commodity_detail(
            symbol,
            chart_range=chart_range or "3M",
            interval=interval,
        )
        return CommodityQuoteResponse(
            symbol=full.symbol,
            current_price=full.current_price,
            price_change=full.price_change,
            price_change_percent=full.price_change_percent,
            change_known=full.change_known,
            market_status=full.market_status,
            # Projected with the badge it belongs to — never recomputed here, or a refresh
            # at a boundary instant could pair one build's status with another's stamp.
            market_closed_date=full.market_closed_date,
            market_closed_time=full.market_closed_time,
            market_closed_timezone=full.market_closed_timezone,
            # Bars only when the caller asked for a range — the 30s loop skips them on a
            # daily chart, where nothing below the last candle can have moved.
            chart_data=full.chart_data if chart_range else [],
            key_statistics_groups=full.key_statistics_groups,
            related_commodities=full.related_commodities,
        )

    # ── Tier 2 (Supabase `commodity_cache`) ───────────────────────
    #
    # The header comment above used to argue that a Supabase tier was wrong here because
    # "24-hour rows are what made the ETF/Index screens serve a day-old price". That was
    # true of the MONOLITH — one row froze `current_price` along with everything else.
    #
    # After the decomposition the objection dissolves structurally rather than being
    # patched: only sections that CANNOT contain a live price are persisted. The quote and
    # the related quotes are Tier-1-only, so a Tier-2 hit still renders a price fetched
    # seconds ago. That is why this service needs no `_refresh_volatile` — its ETF/Index
    # siblings need one precisely because they persist the whole payload.
    #
    # `get_supabase()` is called here rather than cached on `self`: the tests construct
    # this service with `__new__`, so `__init__` never runs and `self.supabase` would not
    # exist on the hot path.

    _TIER2_TTL_HOURS = 12

    @staticmethod
    def _tier2_get(cache_key: str) -> Optional[Dict[str, Any]]:
        """Read one cached section, or None. Never raises.

        Best-effort by design: until migration 149 is applied this logs a warning about
        the missing relation and returns a MISS, so Tier 2 is simply inactive and Tier 1
        carries the load — slower on a cold process, never wrong.
        """
        try:
            from app.database import get_supabase

            row = (
                get_supabase()
                .table("commodity_cache")
                .select("response_json, cached_at, category")
                .eq("cache_key", cache_key)
                .limit(1)
                .execute()
            )
            if not row.data:
                return None
            entry = row.data[0]
            cached_at = datetime.fromisoformat(
                (entry.get("cached_at") or "").replace("Z", "+00:00")
            )
            if not CommodityService._tier2_is_fresh(
                # rsplit: a key may carry a shape version (`{sym}:v2:derived`); the
                # section name is always the LAST segment.
                str(entry.get("category") or cache_key.rsplit(":", 1)[-1]), cached_at
            ):
                return None
            return entry.get("response_json")
        except Exception as e:
            logger.warning(
                "Commodity tier-2 read failed for %s: %s: %s",
                cache_key, type(e).__name__, e,
            )
            return None

    @staticmethod
    def _tier2_is_fresh(
        category: str, cached_at: datetime, now: Optional[datetime] = None
    ) -> bool:
        """Rolling 12h for the slow sections; close-cycle aligned for the daily ones.

        `derived` and every persisted `chart:*` row are pure functions of the settled
        daily history, so a row written before the current close cycle began describes
        the PREVIOUS session's bars — stale at any age, and fresh for up to ~72h over a
        weekend under a rolling TTL. See `_settled_bars`.
        """
        now = now or datetime.now(timezone.utc)
        if category == "derived" or category.startswith("chart"):
            return cached_at >= current_close_cycle_start(now)
        return now - cached_at <= timedelta(hours=CommodityService._TIER2_TTL_HOURS)

    @staticmethod
    def _tier2_put(
        cache_key: str, symbol: str, category: str, payload: Dict[str, Any]
    ) -> None:
        """Persist one section. Best-effort; a failure only costs a rebuild."""
        try:
            from app.database import get_supabase

            get_supabase().table("commodity_cache").upsert(
                {
                    "cache_key": cache_key,
                    "symbol": symbol,
                    "category": category,
                    "response_json": payload,
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="cache_key",
            ).execute()
        except Exception as e:
            logger.warning(
                "Commodity tier-2 write failed for %s: %s: %s",
                cache_key, type(e).__name__, e,
            )

    # ── Per-section fetchers ──────────────────────────────────────
    #
    # Each is cached under its OWN key with its OWN TTL, and the three below are keyed
    # on the SYMBOL ALONE — deliberately, because none of them depends on the chart
    # range. That is the whole saving: the 972 KB history and the quote used to be
    # re-fetched once per range pill.

    async def _get_quote(self, fmp_symbol: str) -> Dict[str, Any]:
        """Live quote. Range-independent, so every range pill shares one fetch."""
        key = f"com:quote:{fmp_symbol}"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        source, ref = _source_of(fmp_symbol), _ref_of(fmp_symbol)
        try:
            if source == _COMMODITY_SOURCE_FRED:
                quote = await self._fred_quote(ref)
            else:
                quote = await price_source(self).get_quote(ref)
        except Exception as e:
            logger.warning(
                "Commodity quote fetch failed for %s (%s:%s): %s: %s",
                fmp_symbol, source, ref, type(e).__name__, e,
            )
            return {}
        if not isinstance(quote, dict) or not quote:
            return {}
        # Only a usable quote is cached — caching {} would pin a blank price header for
        # the whole TTL, which is the degradation gate this service never had.
        _cache_set(key, quote, _QUOTE_TTL)
        return quote

    async def _get_session_ohl(self, fmp_symbol: str) -> Dict[str, float]:
        """`{open, dayHigh, dayLow}` of the fund behind an ETF-sourced metal, else ``{}``.

        The quote for GLD/SLV/PPLT/PALL comes from `price_service` (`/stable/profile`),
        which carries no `open`/`dayHigh`/`dayLow` since `/stable/quote` left the licence —
        so the three Key Statistics rows read "—" on every metal screen, all day. The
        stock screen solved exactly this; `session_ohl_for` IS that solution (same session
        gate, same EOD/bars sources), called with this service's own FMP client.

        A FRED series has no session at all — one settled price a day — so it returns
        ``{}`` without a call; its rows are replaced, not filled (see the key-stats step).
        Never raises: three stat rows are not worth the screen. A legitimate ``{}``
        (pre-open, no bars yet) is cached like a hit; a failure is not.
        """
        if _source_of(fmp_symbol) != _COMMODITY_SOURCE_ETF:
            return {}
        ref = _ref_of(fmp_symbol)
        try:
            from app.services import stock_overview_service as _sos

            # Keyed on the SESSION the three rows describe — the same rule, read through
            # the same clock bindings, as `session_ohl_for`: pre-market describes the
            # previous trading day, everything else today's session. A session-blind key
            # served the previous day's range (cached at 09:29) under the live badge after
            # 09:30 — "a T-1 row must never be printed under today's labels" (2026-12-21).
            _session = _sos.session_trading_date()
            _target = (
                _sos.previous_trading_day(_session)
                if _sos.session_phase() == _sos.SESSION_PREMARKET else _session
            )
            key = f"com:ohl:{fmp_symbol}:{_target.isoformat()}"
        except Exception as e:
            logger.warning(
                "[ohl-unavailable] commodity %s (%s): session clock failed (%s: %s) — Open / "
                "Day High / Day Low read as unknown for this request",
                fmp_symbol, ref, type(e).__name__, e,
            )
            return {}
        hit = _cache_get(key)
        if hit is not None:
            return hit
        try:
            result = await _sos.session_ohl_for(self.fmp, ref)
        except Exception as e:
            logger.warning(
                "[ohl-unavailable] commodity %s (%s): %s: %s — Open / Day High / Day Low "
                "read as unknown for this request", fmp_symbol, ref, type(e).__name__, e,
            )
            return {}
        _cache_set(key, result, _QUOTE_TTL)
        return result

    async def _get_history(self, fmp_symbol: str) -> List[Dict[str, Any]]:
        """FULL daily history, oldest-first. Range-independent and 12h-cached.

        The full history (not the old hardcoded 2010 floor) because every daily-or-coarser
        chart is now DERIVED from this one list: 3M/6M/1Y by slicing, 5Y/ALL by
        aggregating. GCUSD really starts 2007-05-29 and FMP pages at 5,000 rows, so a
        2010-capped fetch would silently truncate the ALL range.

        Costs 1-2 paged calls once per symbol per 12h, replacing one 972 KB call per
        range per 5 minutes.

        A failed fetch is `[]` here (the screen degrades section by section); the paged
        chart history calls `_get_history_strict`, which raises instead.
        """
        try:
            return await self._get_history_strict(fmp_symbol)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(
                "Commodity history fetch failed for %s (%s:%s): %s: %s",
                fmp_symbol, _source_of(fmp_symbol), _ref_of(fmp_symbol),
                type(e).__name__, e,
            )
            return []

    async def _get_history_strict(self, fmp_symbol: str) -> List[Dict[str, Any]]:
        """`_get_history` without the swallow — a failure RAISES — and with the shared
        in-flight fetch it never had. `_get_derived` and `_get_chart` are gathered in one
        build, so on a cold symbol both missed this key at the same instant and fetched
        the full history TWICE (the ETF/index services fixed the same measured double
        fetch); the cache is written only after the fetch returns, so it cannot help."""
        key = f"com:hist:{fmp_symbol}"
        # Served RAW (the price-recovery fallback legitimately wants the partial bar), but
        # a list pulled in the previous cycle is a miss so the settled bar lands on time.
        # Consumers that persist or derive from it go through `_settled_bars`.
        cached = _cache_get_settled(key)
        if cached is not None:
            return cached
        if key in _inflight:
            return await asyncio.shield(_inflight[key])
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        _inflight[key] = fut
        try:
            source, ref = _source_of(fmp_symbol), _ref_of(fmp_symbol)
            if source == _COMMODITY_SOURCE_FRED:
                historical = await self._fred_history(ref)
                if not historical:
                    # `_fred_observations` answers `[]` for an unconfigured or failed FRED
                    # read; a FRED spot series is never genuinely empty. Raise, so the
                    # chart-alone route answers a typed error instead of an empty 200
                    # (fix-pass review of BE-3, 2026-12-21). `_get_history` still
                    # degrades the detail to `[]` (with its warning); nothing is cached.
                    raise FMPUnavailableException(
                        f"FRED series {ref} returned no observations for {fmp_symbol}"
                    )
            else:
                from app.services.chart_helper import _fetch_all_daily
                historical = await _fetch_all_daily(self.fmp, ref)
            if historical:
                # `date` may be an explicit JSON null (not just absent); `or ""` avoids
                # a None<str TypeError when sorting a malformed FMP row.
                historical.sort(key=lambda p: p.get("date") or "")
                _cache_set(key, historical, _HISTORY_TTL)
            if not fut.done():
                fut.set_result(historical)
            return historical
        except asyncio.CancelledError:
            # CancelledError is a BaseException and would leave the future unresolved,
            # hanging every joiner for the life of the process.
            fail_shared_future(fut, RuntimeError("Commodity history fetch was cancelled"))
            raise
        except Exception as e:
            fail_shared_future(fut, e)
            raise
        finally:
            _inflight.pop(key, None)

    async def _fred_observations(self, series_id: str):
        """Raw FRED observations, oldest-first, or [] when FRED is unconfigured/down.

        `limit` is part of FRED's cache key, so it is a constant: a screen that asked for
        a different depth per range would miss the 6h cache on every range change.
        """
        from app.integrations.fred import get_fred_client
        from app.services.price_window import series_from_observations

        client = get_fred_client()
        if not client.is_configured:
            logger.warning(
                "FRED is not configured — commodity series %s cannot be served", series_id
            )
            return []
        obs = await client.get_observations(series_id, limit=_FRED_OBSERVATION_LIMIT)
        return series_from_observations(obs)

    async def _fred_history(self, series_id: str) -> List[Dict[str, Any]]:
        """FRED spot as history rows.

        CLOSE ONLY, deliberately. A daily spot series carries one settled value per day;
        emitting `open=high=low=close` would render a candle asserting an intraday range
        that was never observed. The chart layer already treats open/high/low as optional
        and draws a line, and `_fmt`/`_fmt_vol` render a missing volume as "—".
        """
        return [
            {"date": d.isoformat(), "close": v}
            for d, v in await self._fred_observations(series_id)
        ]

    async def _fred_quote(self, series_id: str) -> Dict[str, Any]:
        """A quote shaped like `price_service._shape`, built from the last two prints.

        Omits `dayHigh`/`dayLow`/`volume`/`open` rather than zeroing them — the same rule
        `price_service` follows for its 52-week band: a key that is PRESENT-but-zero
        defeats the caller's `or 0` default and renders "$0.00", while an ABSENT key
        renders "—".
        """
        series = await self._fred_observations(series_id)
        if not series:
            return {}
        as_of, price = series[-1]
        row: Dict[str, Any] = {"price": price, "asOf": as_of.isoformat()}
        if len(series) >= 2:
            prev = series[-2][1]
            row["previousClose"] = prev
            if prev > 0:
                row["change"] = round(price - prev, 6)
                row["changePercentage"] = round((price / prev - 1.0) * 100.0, 4)
        return row

    async def _get_spy_history(self) -> List[Dict[str, Any]]:
        """S&P 500 daily history, oldest-first — the benchmark every commodity is scored
        against. Keyed WITHOUT the commodity symbol on purpose: the series is identical
        for all of them, so this is one fetch per 12h for the whole service rather than
        one per commodity.

        This replaced a hardcoded `sp_benchmark=10.5`. That literal was compared against
        a window the commodity chose, under a label naming that window, so the card
        rendered an "Outperforming"/"Underperforming" verdict against a number that had
        never been measured over anything.
        """
        key = "com:spy_hist"
        cached = _cache_get_settled(key)
        if cached is not None:
            return cached
        # Shared fetch: every cold commodity build asks for SPY at the same moment.
        if key in _inflight:
            try:
                return await asyncio.shield(_inflight[key])
            except asyncio.CancelledError:
                raise
            except Exception:
                return []  # the leader logged it; the benchmark degrades the same way
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        _inflight[key] = fut
        try:
            try:
                from app.services.chart_helper import _fetch_all_daily
                spy = await _fetch_all_daily(self.fmp, "SPY")
            except Exception as e:
                logger.warning(
                    "Commodity SPY benchmark history fetch failed: %s: %s",
                    type(e).__name__, e,
                )
                spy = []
            if not spy:
                logger.warning("Commodity SPY benchmark history came back empty")
            else:
                spy.sort(key=lambda p: p.get("date") or "")
                _cache_set(key, spy, _HISTORY_TTL)
            if not fut.done():
                fut.set_result(spy)
            return spy
        except asyncio.CancelledError:
            fail_shared_future(fut, RuntimeError("Commodity SPY history fetch was cancelled"))
            raise
        except Exception as e:
            fail_shared_future(fut, e)
            raise
        finally:
            _inflight.pop(key, None)

    async def _get_derived(self, fmp_symbol: str) -> Dict[str, Any]:
        """Everything computed FROM the daily history, cached in both tiers.

        This is the section that makes Tier 2 worth having. `performance_periods` and the
        daily key-stat rows are functions of the 4,333-row history alone, so persisting
        them lets a cold process serve a full screen WITHOUT ever fetching the 972 KB —
        the single most expensive thing this service does.

        Deliberately stores `bench_base` (the inception close + date) rather than a
        finished `benchmark_summary`: the benchmark's total-return figure is a function of
        the LIVE price, and persisting it would put a stale price in Tier 2 — the one
        thing this design refuses to do.
        """
        # The ET YEAR is part of BOTH keys: the bundle bakes in the YTD tile, and a close
        # cycle is not a calendar year. A bundle written Dec 31 after 18:00 ET stays inside
        # its close cycle until Jan 1 18:00 ET, so without the year every viewer on New
        # Year's Day read last year's whole return under "YTD" (2026-12-21 deep check).
        # The same instant feeds the YTD math below, so the key's year and the tile's year
        # cannot straddle midnight.
        now = datetime.now(timezone.utc)
        et_year = now.astimezone(ET).year
        key = f"com:derived:{_DERIVED_SHAPE}:{et_year}:{fmp_symbol}"
        cached = _cache_get_settled(key)
        if cached is not None:
            return cached

        # The version sits BEFORE the section name: readers (and tests) recognise a derived
        # row by its `:derived` suffix.
        tier2_key = f"{fmp_symbol}:{_DERIVED_SHAPE}:{et_year}:derived"
        db = await asyncio.to_thread(self._tier2_get, tier2_key)
        if db is not None:
            logger.info("Commodity derived tier-2 HIT for %s", fmp_symbol)
            _cache_set(key, db, _DERIVED_TTL)
            return db

        historical, spy_hist = await asyncio.gather(
            self._get_history(fmp_symbol), self._get_spy_history(),
        )
        # Settled bars only: the in-progress session would otherwise be the end anchor
        # of every return and the newest term of both moving averages, persisted 12h.
        historical, spy_hist = _settled_bars(historical), _settled_bars(spy_hist)
        derived = self._derive_from_history(historical, spy_hist, now=now)

        # Degradation gate: a history that failed or came back empty yields a bundle of
        # nulls. Persisting it would pin an empty Performance card and a blank 200-day
        # average for 12 hours. Mirrors profit_power_service's `if degraded: skip upsert`.
        if not historical or derived.get("last_close") is None:
            logger.warning(
                "Commodity derived NOT persisted for %s (empty/failed history) — "
                "will rebuild on the next request",
                fmp_symbol,
            )
            return derived

        # Second gate: SPY's history failed (`_get_spy_history` folds a 429 / timeout into
        # []; SPY's own series is never genuinely empty). The bundle is usable but has no
        # S&P line on any tile and no benchmark row; persisting it would pin that until the
        # next close cycle (~72h over a weekend). Memory only, briefly, then retry.
        if not spy_hist:
            logger.warning(
                "Commodity derived for %s built WITHOUT the S&P benchmark (SPY history "
                "empty/failed) — kept %ds in memory only, not persisted",
                fmp_symbol, _DERIVED_NO_BENCHMARK_TTL,
            )
            _cache_set(key, derived, _DERIVED_NO_BENCHMARK_TTL)
            return derived

        _cache_set(key, derived, _DERIVED_TTL)
        await asyncio.to_thread(
            self._tier2_put, tier2_key, fmp_symbol, "derived", derived
        )
        return derived

    def _derive_from_history(
        self,
        historical: List[Dict[str, Any]],
        spy_hist: Optional[List[Dict[str, Any]]] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Pure: daily history -> the JSON-serialisable scalars every section needs.

        ``now`` is the instant whose ET year the YTD tile measures (the caller's cache key
        carries the same year); None = the build time."""
        closes = [p.get("close", 0) for p in historical if p.get("close")]
        ma_200 = sum(closes[-200:]) / 200 if len(closes) >= 200 else None
        ma_50 = sum(closes[-50:]) / 50 if len(closes) >= 50 else None
        # The 52-week band from the settled daily closes. The metal funds already get one
        # from `/stable/profile`; a FRED spot series (crude, gas) has no quote that could
        # carry one, so this is its only source — and it is honest there: one settled
        # price a day IS the whole series, so its range is the range of those prints.
        low_52w, high_52w = _trailing_year_range(historical)
        last_date = next(
            (str(p.get("date"))[:10] for p in reversed(historical)
             if isinstance(p, dict) and p.get("date") and _finite_or_none(p.get("close"))),
            None,
        )

        # The mean of the last 30 settled sessions' volumes — the figure the screen labels
        # "Avg. Volume (30D)". Only finite, positive volumes count (a NaN token, a zero or a
        # negative is not a session's volume), and a window holding fewer than
        # `_AVG_VOLUME_MIN_SESSIONS` of them is None: three volumes averaged is not a 30-day
        # figure. A FRED series carries no volume at all, so it is always None there.
        avg_volume_30d = None
        volumes_30d = []
        for p in historical[-_AVG_VOLUME_WINDOW:]:
            v = _finite_or_none(p.get("volume")) if isinstance(p, dict) else None
            if v is not None and v > 0:
                volumes_30d.append(v)
        if (len(historical) >= _AVG_VOLUME_WINDOW
                and len(volumes_30d) >= _AVG_VOLUME_MIN_SESSIONS):
            avg_volume_30d = sum(volumes_30d) / len(volumes_30d)

        # `_build_performance` baselines off `historical[-1].close`, never the live quote,
        # so its output is a pure function of the history and is safe to persist verbatim.
        # The S&P line is SPY's settled closes on the commodity's own dates — same story.
        performance = [
            p.model_dump()
            for p in self._build_performance(historical, now=now, spy_hist=spy_hist)
        ]

        # ── Benchmark baseline: the SHARED window, not the commodity's own start ──
        #
        # `bench_base` is the commodity's close at the start of the window it and the
        # S&P BOTH cover, and `bench_sp_cagr` is the S&P's annualised return over that
        # same window. Storing the window rather than a finished summary is what lets
        # the commodity's own figure be recomputed from the LIVE price at response time
        # without ever persisting a price (see this method's caller).
        #
        # Neither value is a live quote: both are functions of closed daily bars, so
        # they are safe in Tier 2 for the full 12h.
        bench_base = None
        bench_sp_cagr = None
        bench_since = None
        if historical and len(historical) >= 252:
            _, bench_sp_cagr, bench_since = overlapping_cagrs(
                historical, spy_hist or [], label="commodity",
            )
            if bench_since:
                start_row = next(
                    (p for p in historical if (p.get("date") or "")[:10] >= bench_since),
                    None,
                )
                start_close = _finite_or_none((start_row or {}).get("close"))
                if start_close and start_close > 0:
                    bench_base = {
                        "close": start_close,
                        "date": (start_row.get("date") or "")[:10],
                    }
            if bench_base is None:
                logger.warning(
                    "Commodity benchmark baseline unavailable (%d history rows, "
                    "%d SPY rows) — the Performance card will omit the comparison",
                    len(historical), len(spy_hist or []),
                )

        return {
            "ma_200": _finite_or_none(ma_200),
            "ma_50": _finite_or_none(ma_50),
            "high_52w": high_52w,
            "low_52w": low_52w,
            "last_date": last_date,
            "avg_volume_30d": _finite_or_none(avg_volume_30d),
            "last_close": _finite_or_none(closes[-1]) if closes else None,
            "prev_close": _finite_or_none(closes[-2]) if len(closes) >= 2 else None,
            "performance_periods": performance,
            "bench_base": bench_base,
            "bench_sp_cagr": bench_sp_cagr,
            "bench_since": bench_since,
        }

    async def _get_related(
        self, root_symbol: str, related_symbols: List[str]
    ) -> List[tuple]:
        """Quotes for the sibling commodities. Range-independent.

        Keyed on the ROOT symbol rather than per sibling: the set is a fixed property of
        the root, and one key means one in-flight fan-out instead of N.
        """
        if not related_symbols:
            return []
        key = f"com:related:{root_symbol}"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        # Fetch the REF, keep the commodity code as the identity. `related_symbols` are
        # `*USD` futures codes — every one is refused by `is_blocked_symbol`, so quoting
        # them directly returned `{}` for all of them and "People Also Check" rendered
        # empty on every commodity screen. The tuple keeps the original symbol so the row
        # still links to the commodity screen rather than to the fund.
        # 🔴 Route each related symbol through `self._get_quote`, which is the ONE place
        # that branches on the symbol's SOURCE. This used to be
        # `price_source(self).get_quote(_ref_of(s))` — resolving the ref but skipping the
        # branch — so a FRED-backed neighbour sent a FRED SERIES ID to FMP:
        #
        #     CL  -> related ["NGUSD"] -> _ref_of -> "DHHNGSP"  (Henry Hub, a FRED id)
        #     NG  -> related ["CLUSD"] -> _ref_of -> "DCOILWTICO"
        #
        # `is_blocked_symbol("DCOILWTICO")` is False, so the call went out to
        # `/stable/profile?symbol=DCOILWTICO`, came back `[]`, and the row was dropped —
        # "People Also Check" was permanently empty on Crude Oil and Natural Gas. Worse,
        # partial results are deliberately not cached (below), so EVERY request re-fired
        # the useless call.
        #
        # Reusing `_get_quote` also picks up its per-symbol cache and its degradation gate.
        results = await asyncio.gather(
            *[self._get_quote(s) for s in related_symbols],
            return_exceptions=True,
        )
        related_quotes = [
            (sym, q)
            for sym, q in zip(related_symbols, results)
            if not isinstance(q, Exception) and q
        ]
        # Partial is fine to serve but NOT to cache: pinning a short list for the TTL is
        # how "People Also Check" silently loses a row for everyone.
        if len(related_quotes) == len(related_symbols):
            _cache_set(key, related_quotes, _RELATED_TTL)
        else:
            logger.warning(
                "Commodity related quotes partial for %s (%d/%d) — not cached",
                root_symbol, len(related_quotes), len(related_symbols),
            )
        return related_quotes

    async def _get_chart(
        self,
        fmp_symbol: str,
        chart_range: str,
        interval: Optional[str],
        fast_only: bool = False,
        *,
        strict: bool = False,
    ) -> List[Dict[str, Any]]:
        """Chart bars for one range, derived from `historical` wherever possible.

        Only 1D (5min) and 1W (1hour) are genuinely sub-daily and need their own FMP
        call. Everything daily-or-coarser comes out of the shared history:
          * 3M/6M/1Y  -> slice        (`_extract_chart_data`, as before)
          * 5Y/ALL    -> aggregate    (`_aggregate_prices`, which `fetch_chart_data`
                                       was already calling — after re-fetching the very
                                       history we are holding)

        `fast_only` is the first-paint contract for the `/core` endpoint: serve bars from
        Tier-2, or from a single intraday fetch, but NEVER pull the daily history to make
        them. That pull is the one thing standing between core and a sub-second answer;
        returning `[]` is honest and cheap, because the full response is already in flight
        and fills the chart a moment later. Mirrors `_get_volatile(fast_only=...)` in
        `stock_overview_service`.

        `strict` (keyword-only) is the chart-alone route's contract (`get_*_chart`): a failed
        history or intraday read RAISES, so the route answers a typed upstream error and the
        app keeps the bars it shows. Without it the failure came back as `[]` — a 200 the
        app reads as "this range has no bars" and draws as an empty chart (2026-12-21 deep
        check, BE-3). The detail build stays lenient: it degrades section by section.
        """
        from app.services.chart_helper import (
            AGGREGATED_INTERVALS,
            INTRADAY_INTERVALS,
            _aggregate_prices,
            fetch_chart_data,
            resolve_interval,
            window_by_range,
        )

        resolved = resolve_interval(chart_range, interval)

        # Non-intraday bars are close-cadence, so they persist. An intraday series must
        # NOT: a 12h-old 5-minute chart would paint yesterday's session under a live
        # header, which is precisely the staleness this design refuses to ship.
        tier2_key = f"{fmp_symbol}:chart:{chart_range}:{resolved}"
        persistable = resolved not in INTRADAY_INTERVALS

        if persistable:
            db = await asyncio.to_thread(self._tier2_get, tier2_key)
            if db:
                logger.info("Commodity chart tier-2 HIT for %s", tier2_key)
                return db

        if fast_only and resolved not in INTRADAY_INTERVALS:
            # Every remaining path needs `historical`. Under `fast_only` that pull is
            # exactly what we are here to avoid.
            logger.info(
                "Commodity core chart skipped for %s — cold section, would need the "
                "daily history", tier2_key,
            )
            return []

        # Settled bars only, BEFORE the slice/aggregate and before `_tier2_put`: the
        # in-progress bar used to be persisted as "today" for 12h (see `_settled_bars`).
        historical = (
            [] if resolved in INTRADAY_INTERVALS
            else _settled_bars(await (
                self._get_history_strict(fmp_symbol) if strict
                else self._get_history(fmp_symbol)
            ))
        )

        if resolved in AGGREGATED_INTERVALS and historical:
            bars = _aggregate_prices(historical, resolved)
            if chart_range != "ALL":
                # ALL means the whole series; every other aggregated range is windowed --
                # with the interval's indicator warm-up kept, which the local copy of this
                # trim silently dropped (5Y weekly lost ~210 leading bars, so MA(200) was
                # blank across the whole chart).
                bars = window_by_range(bars, chart_range, resolved)
            if bars:
                await asyncio.to_thread(
                    self._tier2_put, tier2_key, fmp_symbol, "chart", bars
                )
            return bars

        if resolved == "daily":
            bars = self._extract_chart_data(historical, chart_range)
            if bars:
                await asyncio.to_thread(
                    self._tier2_put, tier2_key, fmp_symbol, "chart", bars
                )
            return bars

        if resolved not in INTRADAY_INTERVALS:
            # Weekly / monthly / quarterly whose settled history answered EMPTY: an empty
            # chart, as the daily slice of the same history is. Falling through sent them
            # into the intraday leg below, whose strict "empty is a failed read" rule then
            # turned an answered-empty history into a 502 on 5Y / ALL only (fix-pass review
            # round 3, FP-BACKEND-1).
            return []

        # Genuinely intraday (1D/1W): its own short-lived key.
        key = f"com:chart:{fmp_symbol}:{chart_range}:{resolved}"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        # A FRED-sourced screen has NO intraday: the series is one settled value per
        # day, published ~5 business days behind. Returning [] leaves the 1D/1W pills
        # empty, which is the honest answer — synthesising bars from a single daily
        # close would invent an intraday range that was never observed.
        if _source_of(fmp_symbol) == _COMMODITY_SOURCE_FRED:
            logger.info(
                "Commodity %s is FRED-sourced (daily spot) — no intraday bars for %s",
                fmp_symbol, chart_range,
            )
            return []
        try:
            # Only ETF-backed refs reach this call (FRED returned [] above), and those
            # funds trade the REGULAR equity session. `extended_hours=True` dated from
            # the futures era (GCUSD, ~23h/day): it fetched GLD's 04:00–20:00 bars, and
            # iOS drew them on a 24-hour axis, so the 1D chart filled two-thirds of the
            # width. Matches `_commodity_market_status`'s ETF branch and the fund's own
            # ETF detail chart, which `etf_service` fetches on the regular session.
            bars = await fetch_chart_data(
                self.fmp, _ref_of(fmp_symbol), chart_range, interval, extended_hours=False
            )
        except Exception as e:
            if strict:
                raise
            logger.warning(
                "Commodity intraday chart failed for %s (ref %s) %s: %s: %s",
                fmp_symbol, _ref_of(fmp_symbol), chart_range, type(e).__name__, e,
            )
            return []
        if strict and not bars:
            # `fetch_chart_data` reads intraday leniently (an FMP error body on a 200 is
            # `[]`), and a 1D/1W window with its indicator warm-up always spans earlier
            # sessions, so an empty answer for an ETF-backed ref is a failed read, never
            # "no bars". (FRED returned its honest `[]` above, before any read.) Not cached
            # (fix-pass review of BE-3, 2026-12-21).
            raise FMPUnavailableException(
                f"Commodity intraday chart for {fmp_symbol} (ref {_ref_of(fmp_symbol)}) "
                f"{chart_range} came back empty"
            )
        if bars:
            _cache_set(key, bars, _INTRADAY_CHART_TTL)
        return bars

    @staticmethod
    def _build_related_commodities(related_quotes) -> List["RelatedCommodityResponse"]:
        """The "People Also Check" rail from `(symbol, quote)` pairs.

        THREE-state read, like `crypto_service._build_related_cryptos` and the ETF/stock
        rails (F16-7): a missing or non-finite price / change is a MISS and the row is
        OMITTED — `or 0` used to render "$0.00 +0.00%" for a related commodity whose quote
        carried no change (a FRED settlement series answers no day change at all), a
        confident flat day the app never measured. A real 0.0 move survives:
        `_finite_or_none` keeps it, only None drops the row. A non-dict quote is skipped.
        """
        out: List[RelatedCommodityResponse] = []
        for pair in related_quotes or []:
            try:
                sym, rq = pair
            except (TypeError, ValueError):
                continue
            if not isinstance(rq, dict):
                continue
            rel_name = _resolve_name(str(sym).replace("USD", ""))
            rel_price = _finite_or_none(rq.get("price"))
            # FMP returns the daily move under `changesPercentage` (plural) for most
            # symbols; reading only the singular key left every related commodity at
            # +0.00%. Singular (the /stable spelling) first, plural as the fallback.
            rel_change = _finite_or_none(rq.get("changePercentage"))
            if rel_change is None:
                rel_change = _finite_or_none(rq.get("changesPercentage"))
            if rel_price is None or rel_price <= 0 or rel_change is None:
                logger.info(
                    "commodity related rail: omitting %s (price=%r change=%r) rather than "
                    "fabricating a flat row", sym, rq.get("price"), rel_change,
                )
                continue
            out.append(RelatedCommodityResponse(
                symbol=sym, name=rel_name,
                price=round(rel_price, 2), change_percent=round(rel_change, 2),
            ))
        return out

    @staticmethod
    def _fred_key_statistics(
        *,
        price: float,
        prev_close: float,
        quote: Dict[str, Any],
        derived: Dict[str, Any],
        price_per_unit: str,
        fmt: Any,
    ) -> List[KeyStatisticsGroupResponse]:
        """Key Statistics for a FRED spot series (WTI, Henry Hub) — rows it can FILL.

        The equity layout asked a once-a-day settlement for an Open, a Day High/Low, a
        Volume and a 30-day average volume. None of those exists for an EIA spot price, so
        the card was half "—" forever (TestFlight follow-up, 2026-10-01). These rows are
        all computed from the series itself:
          * 50/200-day averages and the 52-week band — from the settled daily prints
            (`_derive_from_history`); the band is widened to include the live print, so
            the price can never sit outside its own 52-week range between refreshes;
          * "As Of" — the date of the latest settlement. FRED publishes EIA spot ~5
            business days behind, and nothing else on the screen says how old the price
            is (the header shows only "Market Closed");
          * "Source" — why there is no intraday range: a daily spot assessment.
        """
        high = _finite_or_none(derived.get("high_52w"))
        low = _finite_or_none(derived.get("low_52w"))
        if high is not None and low is not None and price and price > 0:
            high, low = max(high, price), min(low, price)

        as_of = "—"
        for raw in (quote.get("asOf"), derived.get("last_date")):
            try:
                as_of = date.fromisoformat(str(raw or "")[:10]).strftime("%b %-d, %Y")
                break
            except ValueError:
                continue

        return [
            KeyStatisticsGroupResponse(statistics=[
                KeyStatisticItem(label="Price/Unit", value=price_per_unit),
                KeyStatisticItem(label="Previous Close", value=fmt(prev_close)),
                KeyStatisticItem(label="50-Day Avg", value=fmt(derived.get("ma_50"))),
                KeyStatisticItem(label="200-Day Avg", value=fmt(derived.get("ma_200"))),
            ]),
            KeyStatisticsGroupResponse(statistics=[
                KeyStatisticItem(label="52-Week High", value=fmt(high)),
                KeyStatisticItem(label="52-Week Low", value=fmt(low)),
                KeyStatisticItem(label="As Of", value=as_of),
                KeyStatisticItem(label="Source", value="EIA daily spot"),
            ]),
        ]

    async def _build_commodity_detail(
        self, symbol: str, chart_range: str = "3M", interval: str = None
    ) -> CommodityDetailResponse:
        # Strip only a TRAILING "USD" pair suffix. A global replace is the bug the
        # crypto endpoint was fixed for (it turned USDT into T and USDC into C); harmless
        # for today's futures roots, but the same trap one new symbol away.
        symbol = symbol.upper().strip()
        if len(symbol) > 3 and symbol.endswith("USD"):
            symbol = symbol[:-3]
        _raise_if_withdrawn(symbol)
        fmp_symbol = _resolve_fmp_symbol(symbol)
        commodity_name = _resolve_name(symbol)
        meta = _get_meta(symbol)

        # ── Step 1: Parallel, per-section cached fetches ──────────
        #
        # All three are keyed on the SYMBOL alone and shared by every range pill. They
        # used to be re-fetched per range: 7 quotes, 7 x 972 KB of history and 28 related
        # quotes to browse one commodity. Still gathered concurrently, so a cold build is
        # no slower than before.
        #
        # The news call that used to sit here is GONE. It cost one FMP call per build and
        # returned `[]` every time — FMP publishes no news under a futures code like
        # GCUSD. The screen's News tab reads `GET /commodities/{sym}/news`, which resolves
        # proxy tickers and is already two-tier cached (6h). `news_articles` stays in the
        # response as its schema default `[]` because the iOS DTO is non-optional.
        related_symbols = meta.get("related", [])

        # `_get_derived` and `_get_chart` may both want the daily history; the shared
        # in-flight fetch in `_get_history_strict` hands the second caller the first one's
        # list rather than a second 972 KB fetch (the cache alone could not: it is written
        # only after the fetch returns). On a Tier-2 derived HIT with a non-daily range,
        # the history is never fetched at all.
        quote, derived, chart_points, related_quotes, session_ohl = await asyncio.gather(
            self._get_quote(fmp_symbol),
            self._get_derived(fmp_symbol),
            self._get_chart(fmp_symbol, chart_range, interval),
            self._get_related(symbol, related_symbols),
            self._get_session_ohl(fmp_symbol),
        )
        # Merged into a NEW dict: `price_service` and `_get_quote` cache the quote row by
        # reference, and a write into it would leak these keys into every other reader.
        if session_ohl:
            quote = {**quote, **session_ohl}
        news_raw: List[Dict[str, Any]] = []
        # Only the paths that genuinely need raw bars still touch the history; everything
        # else now reads the small `derived` bundle.
        historical = _cache_get(f"com:hist:{fmp_symbol}") or []

        # ── Step 2: Extract quote data ────────────────────────────
        # FMP quote numerics can be bare NaN/Inf JSON tokens; those are truthy so
        # `x or 0` keeps them, and they flow into the REQUIRED current_price/
        # price_change/price_change_percent Doubles → whole commodity screen fails to
        # decode on iOS (or 500s via Starlette allow_nan=False). Coerce to finite.
        from app.services.chart_helper import _finite_or_none
        price = _finite_or_none(quote.get("price")) or 0
        # The live quote's own print, before any last-close fallback below: only a live
        # print may widen today's Day High / Day Low (backend-assets-1).
        price_is_live = price > 0
        _raw_change = _finite_or_none(quote.get("change"))
        change = _raw_change or 0
        change_known = _raw_change is not None

        # A failed quote must NOT become "$0.00". `quote` degrades to `{}` above when
        # the FMP call raised, and every read below then defaults to 0 — so an FMP 429 or
        # timeout rendered gold at $0.00 (+0.00%) under a chart that still had real data.
        # Commodity is the worst place for that: it has no cache to fall back on and, unlike
        # ETF/Index, no live-price WebSocket to correct it afterwards. Recover the last
        # finite close from the history we already fetched (crypto_service does the same),
        # and only if that is missing too, fail loudly so the endpoint can return a typed
        # error the user can retry instead of a fabricated number.
        if price <= 0:
            last_close = None
            prev_close_hist = None
            for row in reversed(historical):
                if not isinstance(row, dict):
                    continue
                c = _finite_or_none(row.get("close") or row.get("adjClose"))
                if c is None or c <= 0:
                    continue
                if last_close is None:
                    last_close = c
                else:
                    prev_close_hist = c
                    break
            if last_close is None:
                raise FMPUnavailableException(
                    f"No usable quote or price history for commodity {fmp_symbol}"
                )
            logger.warning(
                "Commodity %s quote unavailable — falling back to last historical close "
                "%.4f (chart data is still live)", fmp_symbol, last_close,
            )
            price = last_close
            if prev_close_hist:
                change = last_close - prev_close_hist
                change_known = True
                quote = dict(quote or {})
                quote.setdefault("previousClose", prev_close_hist)
        # FMP /quote returns the daily move under `changesPercentage` (plural) for
        # most symbols; some feeds use `changePercentage`. Read both, then fall
        # back to computing it from change/previousClose so commodity screens
        # never show a hard 0.00%.
        _raw_pct = (_finite_or_none(quote.get("changePercentage"))
                    if quote.get("changePercentage") is not None
                    else _finite_or_none(quote.get("changesPercentage")))
        change_pct = _raw_pct or 0
        if _raw_pct is not None:
            change_known = True
        day_high = quote.get("dayHigh") or 0
        day_low = quote.get("dayLow") or 0
        # A metal fund's cached session range lags the live print (completed 5-minute
        # bars): widen a KNOWN end to the price, only while both describe today's regular
        # session (`_contain_price_in_day_range`, backend-assets-1). An unknown end (0)
        # stays "—"; a last-close fallback price widens nothing; a FRED series has no
        # session range at all (`_get_session_ohl` answers `{}` for it).
        if (
            price_is_live and session_ohl
            and _source_of(fmp_symbol) == _COMMODITY_SOURCE_ETF
            and (day_high or day_low)
            and _session_range_is_live(f"commodity {fmp_symbol}")
        ):
            widened = _contain_price_in_day_range(price, day_high, day_low)
            if widened != (day_high, day_low):
                logger.info(
                    "commodity %s: session Day High/Low %s/%s widened to %s/%s to contain "
                    "the live price %s (the cached range lags the newest print)",
                    fmp_symbol, day_high, day_low, widened[0], widened[1], price,
                )
            day_high, day_low = widened
        year_high = quote.get("yearHigh") or 0
        year_low = quote.get("yearLow") or 0
        volume = quote.get("volume") or 0
        avg_volume = quote.get("avgVolume") or 0
        open_price = quote.get("open") or 0
        prev_close = _finite_or_none(quote.get("previousClose")) or 0
        if not change_pct and change and prev_close:
            try:
                change_pct = round((float(change) / float(prev_close)) * 100, 4)
            except (ValueError, TypeError, ZeroDivisionError):
                change_pct = 0

        # ── Step 3: Build chart data ──────────────────────────────


        chart_data = [
            CommodityChartPointResponse(
                date=p["date"],
                open=p.get("open"),
                high=p.get("high"),
                low=p.get("low"),
                close=p["close"],
                volume=p.get("volume"),
            )
            for p in chart_points
        ]

        # ── Step 4: Build key statistics ──────────────────────────
        def _fmt(v, prefix="$", decimals=2):
            if not v:
                return "—"
            return f"{prefix}{v:,.{decimals}f}" if prefix else f"{v:,.{decimals}f}"

        def _fmt_vol(v):
            # A non-finite volume (bare NaN/Inf FMP token) is truthy and reaches
            # `str(int(v))`, where int(NaN)→ValueError / int(inf)→OverflowError,
            # 500-ing the whole commodity endpoint. Degrade to "—".
            if not v or (isinstance(v, float) and not math.isfinite(v)):
                return "—"
            if v >= 1_000_000:
                return f"{v / 1_000_000:.1f}M"
            if v >= 1_000:
                return f"{v / 1_000:.1f}K"
            return str(int(v))

        # From the cached `derived` bundle, NOT a re-scan of the raw history: on a Tier-2
        # hit the history was never fetched at all.
        ma_200 = derived.get("ma_200")

        # Price per unit (top-left, like Constituents in Index)
        _UNIT_ABBREV = {
            "troy_ounce": "/oz",
            "barrel": "/bbl",
            "pound": "/lb",
            "mmbtu": "/MMBtu",
            "gallon": "/gal",
            "bushel": "/bu",
            "ton": "/ton",
            "contract": "",
        }
        unit_abbrev = _UNIT_ABBREV.get(meta.get("unit", ""), "")
        price_per_unit = _fmt(price) + unit_abbrev if price else "—"

        # Avg volume: the MEASURED 30-session mean of the fund's settled bars (carried in
        # the `derived` bundle) is the only figure that may wear "(30D)". It used to be the
        # fallback, and the row printed the profile's `averageVolume` under "(30D)" — the
        # same field the stock screen calls "(3M)" and the ETF screen plain "Avg. Volume";
        # at most one of those windows can be true. The profile figure is now the fallback,
        # under the ETF screen's unqualified label (2026-12-21 deep check).
        _measured_avg_volume = _finite_or_none(derived.get("avg_volume_30d"))
        if _measured_avg_volume is not None and _measured_avg_volume > 0:
            avg_volume, avg_volume_label = _measured_avg_volume, "Avg. Volume (30D)"
        else:
            _profile_avg_volume = _finite_or_none(avg_volume)
            avg_volume = (
                _profile_avg_volume
                if _profile_avg_volume is not None and _profile_avg_volume > 0 else 0
            )
            avg_volume_label = "Avg. Volume"

        if _source_of(fmp_symbol) == _COMMODITY_SOURCE_FRED:
            key_statistics_groups = self._fred_key_statistics(
                price=price, prev_close=prev_close, quote=quote, derived=derived,
                price_per_unit=price_per_unit, fmt=_fmt,
            )
        else:
            key_statistics_groups = [
                # Left column (matches Index layout)
                KeyStatisticsGroupResponse(statistics=[
                    KeyStatisticItem(label="Price/Unit", value=price_per_unit),
                    KeyStatisticItem(label="Open", value=_fmt(open_price)),
                    KeyStatisticItem(label="Previous Close", value=_fmt(prev_close)),
                    KeyStatisticItem(label="Day High", value=_fmt(day_high)),
                    KeyStatisticItem(label="Day Low", value=_fmt(day_low)),
                ]),
                # Right column
                KeyStatisticsGroupResponse(statistics=[
                    KeyStatisticItem(label="52-Week High", value=_fmt(year_high)),
                    KeyStatisticItem(label="52-Week Low", value=_fmt(year_low)),
                    KeyStatisticItem(label="200-Day Avg", value=_fmt(ma_200)),
                    KeyStatisticItem(label="Volume", value=_fmt_vol(volume)),
                    KeyStatisticItem(label=avg_volume_label, value=_fmt_vol(avg_volume)),
                ]),
            ]

        # ── Step 5: Build performance periods ─────────────────────
        # Rebuilt from the persisted bundle. `_build_performance` baselines off the last
        # historical close (never the live quote), so its output is a pure function of the
        # history and round-trips through Tier 2 unchanged.
        # Per-row, not a comprehension that raises.
        #
        # These rows come back from the Supabase Tier-2 bundle, so their shape is whatever
        # the build that WROTE them used. `PerformancePeriodResponse(**row)` raises on a
        # non-dict, a missing required field, or an unexpected key — and unwrapped, that
        # escapes `_build_commodity_detail` and 500s the whole commodity screen for every
        # cached symbol until the TTL expires. Adding one required field to this model
        # would do it on the very next deploy.
        #
        # Every sibling cache (growth, profit_power, holders, the snapshot services)
        # already wraps its rehydration so a shape mismatch degrades instead of raising —
        # see the payload-version note in `valuation_snapshot_service`. This one did not.
        performance_periods = []
        _bad_rows = 0
        for row in (derived.get("performance_periods") or []):
            try:
                performance_periods.append(PerformancePeriodResponse(**row))
            except Exception:
                _bad_rows += 1
        if _bad_rows:
            logger.warning(
                "Commodity %s: %d persisted performance row(s) no longer match "
                "PerformancePeriodResponse — omitted. If the whole section is empty after "
                "a deploy, the cached bundle predates a schema change and needs a bump.",
                symbol, _bad_rows,
            )

        # ── Step 6: Build news ────────────────────────────────────
        news_articles = []
        if isinstance(news_raw, list):
            for article in news_raw[:10]:
                # Guard every REQUIRED str with a trailing `or ""`/`"Unknown"`: FMP can
                # return an explicit null title/publishedDate, and `.get(k, default)`
                # only covers a MISSING key — a present-null returns None into the
                # required published_at/headline/source_name → Pydantic 500s the whole
                # commodity detail. Mirrors the crypto/etf/index _build_news builders.
                # (source_name previously fell back to the publishedDate TIMESTAMP.)
                news_articles.append(CommodityNewsArticleResponse(
                    headline=article.get("title") or article.get("text") or "",
                    source_name=article.get("site") or article.get("publisher") or article.get("source") or "Unknown",
                    source_icon=None,
                    sentiment="neutral",
                    published_at=_normalized_published_at(article),
                    thumbnail_url=article.get("image") or article.get("thumbnail_url"),
                    related_tickers=[s.strip() for s in (article.get("symbol") or "").split(",") if s.strip()],
                    summary_bullets=[],
                    article_url=article.get("url") or article.get("article_url"),
                ))

        # ── Step 7: Build commodity profile ───────────────────────
        profile = CommodityProfileResponse(
            description=meta.get("description", ""),
            category=meta.get("category", ""),
            exchange=meta.get("exchange", ""),
            trading_hours=meta.get("trading_hours", ""),
            contract_size=meta.get("contract_size", ""),
            unit=meta.get("unit", ""),
            currency="USD",
            tick_size=meta.get("tick_size", ""),
            major_producers=meta.get("major_producers", ""),
            major_consumers=meta.get("major_consumers", ""),
        )

        # ── Step 8: Build related commodities ─────────────────────
        related_commodities = self._build_related_commodities(related_quotes)

        # ── Step 9: Build benchmark summary ───────────────────────
        # Use the earliest available data point for longest history
        # Recomputed from the persisted inception close + the LIVE price. The total-return
        # figure is a function of the current price, so persisting the finished summary
        # would put a stale price in Tier 2 — the one thing this design refuses to do.
        # ⚠️ Two bugs lived here, both visible on screen as confident numbers:
        #
        #   1. `avg_annual = total_return / years` is an ARITHMETIC mean, not a CAGR.
        #      Gold's ~+180% over 16 years read 11.3%/yr where the compound rate is
        #      6.6%/yr — and the label said "Average Annual Return".
        #   2. `sp_benchmark=10.5` was a hardcoded literal compared against whatever
        #      window the commodity happened to have, under a label naming that window.
        #      The card also rendered an "Outperforming"/"Underperforming" verdict off it.
        #      (`badge_threshold` is now SENT as 0.0 — the old "iOS falls back to 0" was
        #      wrong: the shared client decoder falls back to CRYPTO's 5.0.)
        #
        # There was a third, silent one: `if _bench_base and price` lets a NaN `price`
        # through (NaN is truthy), and it survived `round()` into the REQUIRED
        # `avg_annual_return` float, where Starlette's `allow_nan=False` 500s the whole
        # commodity detail. The `except Exception: pass` below could not catch it
        # because nothing raised.
        #
        # The commodity's side still ends on the LIVE price while the S&P's ends on its
        # last close — deliberate, and the same asymmetry this file has always had. Over
        # a 15-year CAGR the gap is orders of magnitude below the 1 dp published.
        benchmark = None
        _bench_base = derived.get("bench_base") or {}
        _live_price = _finite_or_none(price)
        if _bench_base and _live_price and _live_price > 0:
            avg_annual = cagr_between(
                _bench_base.get("close"),
                _live_price,
                _bench_base.get("date"),
                datetime.now(tz=timezone.utc).date().isoformat(),
            )
            if avg_annual is not None:
                sp_cagr = _finite_or_none(derived.get("bench_sp_cagr"))
                benchmark = BenchmarkSummaryResponse(
                    avg_annual_return=avg_annual,
                    # Required float on the wire (iOS decodes a non-optional Double),
                    # so "we could not measure it" travels in `benchmark_available`.
                    sp_benchmark=sp_cagr if sp_cagr is not None else 0.0,
                    benchmark_name="S&P 500",
                    # EXPLICIT, not defaulted on the client: the one shared
                    # `BenchmarkSummaryDTO` decoder falls back to crypto's 5.0, which
                    # suppressed the verdict badge on gold/silver/palladium. See the
                    # schema docstring.
                    badge_threshold=0.0,
                    since_date=format_since(
                        derived.get("bench_since") or _bench_base.get("date"), style="day"
                    ),
                    window_label="All-time",
                    benchmark_available=sp_cagr is not None,
                    # Contract D1: closes only. No `basis_note`: a commodity pays no
                    # distributions (the owner's delegate's call, 2026-12-21).
                    return_basis="price",
                    basis_note=None,
                )
            else:
                logger.warning(
                    "Commodity benchmark CAGR unmeasurable for %s (base=%s @ %s, "
                    "price=%s) — omitting the Performance comparison",
                    fmp_symbol, _bench_base.get("close"), _bench_base.get("date"), price,
                )

        # One status string, and the close stamp derived FROM it, so the two can never
        # disagree inside one response (see `_commodity_market_closed_fields`).
        market_status = _commodity_market_status(fmp_symbol)
        return CommodityDetailResponse(
            symbol=fmp_symbol,
            name=commodity_name,
            current_price=price,
            price_change=change,
            price_change_percent=change_pct,
            change_known=change_known,
            market_status=market_status,
            **_commodity_market_closed_fields(fmp_symbol, market_status),
            chart_data=chart_data,
            key_statistics_groups=key_statistics_groups,
            performance_periods=performance_periods,
            news_articles=news_articles,
            commodity_profile=profile,
            related_commodities=related_commodities,
            benchmark_summary=benchmark,
        )

    def _extract_chart_data(
        self, historical: List[Dict], chart_range: str
    ) -> List[Dict]:
        if not historical:
            return []

        from app.services.chart_helper import _finite_or_none, daily_range_days

        # The visible window PLUS the MA(200) warm-up, from the one shared definition.
        # This service used to carry its own copy of the range map with NO warm-up in it,
        # so the client's `TickerChartView.warmupCount` resolved to 0 and the moving
        # average never drew on a daily chart. index_service and stock_overview_service
        # always had the warm-up; these three never did.
        today = datetime.now(tz=timezone.utc).date()
        cutoff = (today - timedelta(days=daily_range_days(chart_range))).isoformat()

        result = []
        for p in historical:
            date = p.get("date")
            # `date` may be None (explicit null); `None >= cutoff` / `None < cutoff`
            # raises TypeError, so guard before comparing.
            if not date or date < cutoff:
                continue
            # A NaN close survives `close <= 0`, and raw open/high/low/volume can
            # carry a NaN/Inf token — either serializes to invalid JSON and 500s
            # the whole commodity detail. Route every OHLCV value through the guard.
            close = _finite_or_none(p.get("close") or p.get("adjClose"))
            if close is None or close <= 0:
                continue
            result.append({
                "date": date,
                "open": _finite_or_none(p.get("open")),
                "high": _finite_or_none(p.get("high")),
                "low": _finite_or_none(p.get("low")),
                "close": round(close, 2),
                "volume": _finite_or_none(p.get("volume")),
            })
        return result

    def _build_performance(
        self, historical: List[Dict], now: Optional[datetime] = None,
        *, spy_hist: Optional[List[Dict]] = None,
    ) -> List[PerformancePeriodResponse]:
        """The Performance tiles, in the stock / ETF / index screens' style.

        * Labels are theirs ("1 Month" … "10 Years"); the commodity keeps its two extra
          windows as "3 Months" / "6 Months" (dropping them would remove data).
        * A window of N sessions ends at the last settled close and starts N sessions
          earlier, ``historical[-(N + 1)]`` — the siblings' `_compute_return`. This used to
          start at ``historical[-N]``, one session short, so Gold (GLD's price) and the GLD
          ETF screen disagreed by one session's move on every tile.
        * Each tile carries the S&P's return over the SAME DATES (`_sp_window_return`) and
          the difference; None — no S&P line — when SPY cannot anchor both ends. The line
          is named "S&P", the stock / ETF tiles' word (their iOS mappers default to it):
          the schema's "S&P 500" default printed "S&P 500: +x%", which wraps a three-digit
          return onto two lines in the small phone's three-column tile.
        * Every figure is ``round(x, 2) + 0.0``: a return in (−0.005 %, 0) rounds to −0.0,
          which printed as a green "+-0.00%".
        """
        from app.services.chart_helper import _finite_or_none

        periods = [
            ("1 Month", 21), ("3 Months", 63), ("6 Months", 126), ("YTD", None),
            ("1 Year", 252), ("3 Years", 756), ("5 Years", 1260), ("10 Years", 2520),
        ]
        result = []
        if not historical:
            return result

        # A NaN/Inf close is truthy and survives `not x` / `x <= 0`, so it would flow
        # into change_percent as NaN and serialize to an invalid-JSON `NaN` token that
        # crashes the iOS decode of the whole screen. Route every close through the
        # finite guard (the chart path already does this).
        current_close = _finite_or_none(historical[-1].get("close"))
        if not current_close or current_close <= 0:
            return result

        spy_series = _dated_close_series(spy_hist) if spy_hist else None
        end_day = _row_date(historical[-1])

        for label, days in periods:
            if label == "YTD":
                # From the previous year's last close, in the ET year — the one shared
                # definition (`chart_helper.ytd_return`). This used to take the first row
                # on/after Jan 1 of the UTC year, so the first session's move was never
                # part of YTD and the row vanished from 19:00 ET on Dec 31.
                change_pct = ytd_return(historical, now)
                if change_pct is None:
                    continue
                sp_ret = _sp_ytd_return(spy_series, end_day, now) if spy_series else None
            else:
                # Not enough history to cover the window: OMIT the period rather than
                # clamp to the oldest row and mislabel a shorter return under the longer
                # horizon (e.g. a ~3y-old commodity's "10 Years" figure). Same guard and
                # anchor as the stock / ETF / index `_compute_return`.
                if len(historical) <= days:
                    continue
                start_row = historical[-(days + 1)]
                past_close = _finite_or_none(start_row.get("close"))
                if not past_close or past_close <= 0:
                    continue
                change_pct = ((current_close - past_close) / past_close) * 100
                sp_ret = (
                    _sp_window_return(spy_series, _row_date(start_row), end_day)
                    if spy_series else None
                )
            if not math.isfinite(change_pct):
                continue

            result.append(PerformancePeriodResponse(
                label=label,
                change_percent=round(change_pct, 2) + 0.0,
                sp_return_percent=round(sp_ret, 2) + 0.0 if sp_ret is not None else None,
                vs_market_percent=(
                    round(change_pct - sp_ret, 2) + 0.0 if sp_ret is not None else None
                ),
                benchmark_label=_PERFORMANCE_BENCHMARK_LABEL,
            ))

        return result


# ── Singleton ─────────────────────────────────────────────────────

_commodity_service: Optional[CommodityService] = None


def get_commodity_service() -> CommodityService:
    global _commodity_service
    if _commodity_service is None:
        _commodity_service = CommodityService()
    return _commodity_service
