"""
Index Detail Service — aggregates FMP data, computes derived stats,
and generates AI-powered snapshot stories via Gemini.

Serves the IndexDetailView screen on iOS.
"""

import asyncio
import json
import logging
import math
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.integrations.fmp import get_fmp_client, FMPClient, FMPUnavailableException
from app.utils.inflight import fail_shared_future
from app.integrations.fmp_entitlements import INDEX_CONSTITUENT_PATHS, is_entitled
from app.services.agents.persona_config import neutral_system_instruction
from app.config import settings
from app.integrations.gemini import _is_clean_finish, get_gemini_client
from app.schemas.index import (
    ChartDataPointResponse,
    IndexDetailResponse,
    IndexNewsArticleResponse,
    IndexProfileResponse,
    IndexSnapshotsDataResponse,
    KeyStatisticItem,
    KeyStatisticsGroupResponse,
    MacroForecastItemResponse,
    MacroForecastSnapshotResponse,
    MarketStatusResponse,
    PerformancePeriodResponse,
    SectorPerformanceEntryResponse,
    SectorPerformanceSnapshotResponse,
    ValuationSnapshotResponse,
)
from app.database import get_supabase
from app.utils.postgrest_paging import fetch_all_rows
from app.services.sector_benchmark_lookup import (
    MATURE_SAMPLE_FLOOR,
    TTM_MAX_AGE_DAYS,
    TTM_PERIOD_TYPE,
    servable_benchmark_rows,
)
from app.utils.market_hours import ET, market_status_fields, to_utc_instant
from app.services.ticker_report_cache import current_close_cycle_start
from app.services.price_service import price_source
from app.services.market_movers_service import get_market_movers_service

logger = logging.getLogger(__name__)

# Index symbols whose constituents endpoint was found unlicensed — announced once per
# process (a set, not a TTL: the licence does not change at runtime).
_CONSTITUENTS_UNENTITLED_LOGGED: set = set()


# ── Static index profile metadata ────────────────────────────────

# ── Index screens are served by their ETF proxy, and say so ──────────
#
# FMP answers 402 for every `^`-prefixed symbol: index market data is a separate package
# that is not on the Order Form, and `is_blocked_symbol` refuses these before any HTTP
# call. So each screen is backed by an ordinary, entitled ETF instead.
#
# ⚠️ THE RELABELLING IS THE FEATURE, NOT A SIDE EFFECT. SPY trades near $770 while the
# S&P 500 index sits near 6,600 — an order of magnitude apart. Showing SPY's price under
# an "S&P 500" heading would be the same class of fabrication as the BTC 52-week low this
# phase removed, so every user-visible PRICE field below describes the FUND: its name,
# its inception, its provider. The one deliberate exception is `number_of_constituents`,
# which is the INDEX's count (3,000 for the Nasdaq Composite) and is labelled "Index
# Constituents" on both the profile row and the key-stat tile — a fund that samples the
# index holds fewer names, and asserting its holding count from memory would be the same
# fabrication in the other direction. `documents/legal/fmp-16-datasets-build-or-free.md`
# accepts the cost explicitly ("users see ~600 not ~6,000").
#
# Proxy choice is measured, not assumed (all vs FRED daily series, 1Y to 2026-09-05,
# against a SPY-vs-VOO measurement floor of TE 0.78%):
#
#   ^GSPC → SPY   corr 0.9959  TE 1.15%  gap −0.09pp   ✅ at the floor
#   ^DJI  → DIA   corr 0.9979  TE 0.81%  gap −0.27pp   ✅ at the floor
#   ^IXIC → ONEQ  corr 0.9976  TE 1.28%  gap +0.06pp   ✅
#
# 🔴 NOT QQQ for `^IXIC`. QQQ tracks the Nasdaq-**100**; this screen is the Nasdaq
# **Composite**. Measured against FRED `NASDAQCOM`: QQQ scores corr 0.9728, TE 4.55% and
# a +2.54pp 1-year gap — four times ONEQ's tracking error, and wrong index besides. ONEQ
# (Fidelity Nasdaq Composite Index ETF) is entitled and tracks the right thing.
#
# No per-index P/E statistic lives here any more. The profiles carried a hard-coded
# `historical_avg_pe` (21 / 25 / 18) that the valuation snapshot set beside ONE market-wide
# composite, so the three screens drew opposite conclusions from the same number. The
# comparison is now the composite's own history (`_index_pe_history`, 2026-10-21).
_INDEX_PROFILES: Dict[str, Dict[str, Any]] = {
    "^GSPC": {
        "proxy_symbol": "SPY",
        "name": "SPDR S&P 500 ETF Trust",
        "description": (
            "SPDR S&P 500 ETF Trust (SPY) is an exchange-traded fund that tracks "
            "the S&P 500 Index — a market-capitalization-weighted index of 500 "
            "leading publicly traded U.S. companies. Prices and returns shown here "
            "are the fund's own, which track the index closely but are not identical "
            "to it."
        ),
        "exchange": "NYSE Arca",
        "number_of_constituents": 503,
        "weighting_methodology": "Market-Cap Weighted",
        "inception_date": "January 22, 1993",
        "index_provider": "State Street Global Advisors",
        "website": "www.ssga.com",
    },
    "^IXIC": {
        "proxy_symbol": "ONEQ",
        "name": "Fidelity Nasdaq Composite Index ETF",
        "description": (
            "Fidelity Nasdaq Composite Index ETF (ONEQ) tracks the Nasdaq Composite "
            "Index, which measures more than 3,000 stocks listed on the Nasdaq "
            "exchange and is heavily weighted toward technology. Prices and returns "
            "shown here are the fund's own, which track the index closely but are not "
            "identical to it."
        ),
        "exchange": "NASDAQ",
        "number_of_constituents": 3000,
        "weighting_methodology": "Market-Cap Weighted",
        "inception_date": "September 25, 2003",
        "index_provider": "Fidelity Investments",
        "website": "www.fidelity.com",
    },
    "^DJI": {
        "proxy_symbol": "DIA",
        "name": "SPDR Dow Jones Industrial Average ETF Trust",
        "description": (
            "SPDR Dow Jones Industrial Average ETF Trust (DIA) tracks the Dow Jones "
            "Industrial Average, a price-weighted index of 30 prominent U.S. "
            "companies. Prices and returns shown here are the fund's own, which "
            "track the index closely but are not identical to it."
        ),
        "exchange": "NYSE Arca",
        "number_of_constituents": 30,
        "weighting_methodology": "Price Weighted",
        "inception_date": "January 14, 1998",
        "index_provider": "State Street Global Advisors",
        "website": "www.ssga.com",
    },
}


def _proxy_for(symbol: str) -> str:
    """The entitled ETF that actually serves this screen.

    Falls back to the symbol itself so an unprofiled `^`-symbol keeps hitting the
    entitlement guard and failing loudly, rather than silently resolving to something
    plausible. `indices.py`'s route regex accepts far more than the three profiled
    symbols, so this path is reachable.
    """
    profile = _INDEX_PROFILES.get((symbol or "").upper())
    return (profile or {}).get("proxy_symbol") or symbol


def profiled_proxy_symbol(symbol: str) -> Optional[str]:
    """The proxy ETF behind a PROFILED index screen (^GSPC → SPY), or None.

    Unlike `_proxy_for` there is no fall-back to the symbol itself: the after-hours line
    (`extended_hours_service`) is decoration, so an unprofiled index answers "nothing"
    without a read instead of failing loudly.
    """
    profile = _INDEX_PROFILES.get((symbol or "").upper())
    return (profile or {}).get("proxy_symbol") or None


# ── Per-section in-memory cache ──────────────────────────────────
#
# This service used to have NO in-memory tier for the assembled response at all: every
# request went to Supabase and then re-quoted FMP before it could answer. The Supabase key
# carried range+interval over a payload whose only range-dependent field is `chart_data`,
# so each of the 7 range pills was a cold rebuild that re-fetched the same quote, the same
# multi-year history, the same GLOBAL sector-performance list and the same 503-row
# constituent list. Measured: ~32-36 FMP calls and ~10.5 MB of byte-identical history to
# browse one index, worst cold range 14.8 s.
#
# Now every section has its own key and a TTL matched to how fast that data really moves,
# and every range-INDEPENDENT section is keyed on the symbol alone (or on nothing at all,
# for sector performance, which is not index-specific).
#
# The TTL travels WITH the entry — the writer knows the section's volatility, so a reader
# cannot mismatch it.

_cache: Dict[str, Tuple] = {}
_CACHE_TTL_SECONDS = 300  # default when a writer declares nothing
_AI_CACHE_TTL_SECONDS = 3600  # 1 hour for AI-generated stories
# Short, so an outage (the official readings or Gemini) is tried again soon, and long enough that
# not every request asks.
_AI_FALLBACK_TTL_SECONDS = 300
_MACRO_CACHE_TTL_DAYS = 7  # 7 days for macro forecast (changes weekly)
# Past its TTL a row is still shown while it is rebuilt: every sentence in it carries its own date.
_MACRO_STALE_MAX_DAYS = 35

# "Avg. Volume (30D)" promises 30 sessions: the measured mean over the last 30 settled rows
# counts only when at least this many hold a usable volume (`commodity_service` uses the
# same floor); fewer is unknown, and the row falls back to the profile's plain "Avg. Volume".
_AVG_VOLUME_MIN_SESSIONS = 20

# Per-section TTLs, ordered by how fast the underlying data actually moves.
_QUOTE_TTL = 45             # live level + the quote-derived key-stat rows
# Open / Day High / Day Low of the proxy fund's session (`_get_session_ohl`). Longer than the
# quote: during the session each miss costs an EOD-window read AND a 5-minute intraday read,
# and the stock screen keeps the same three rows for the same 120 s (`_VOLATILE_TTL`). The
# key carries the session date, so the 09:30 turn never serves yesterday's range as today's.
_OHL_TTL = 120
_INTRADAY_CHART_TTL = 60    # 1D/1W bars; the only genuinely per-range fetch
_SECTOR_PERF_TTL = 900      # 15 min — today's sector moves, shared by every index
# 12h is the CEILING; both are also cut at the next settled close (`_cache_get_settled`).
# "Daily EOD bars only change at the close" was the premise and it is false for the LAST
# row — see `_settled_bars` below.
_HISTORY_TTL = 43_200       # 12h — daily EOD bars, close-cycle aligned
_DERIVED_TTL = 43_200       # 12h — performance periods + the moving averages, same
# `_compute_index_pe_from_sectors` pages its read: PostgREST clamps a response to ~1,000
# rows however large a `.limit()` you pass. The sector TTM pe_ratio set is one row per
# sector (11), so one page; the helper still reads to completion and warns at its backstop.
_PE_PAGE = 1000
_PE_MAX_PAGES = 20
# Fewer sectors than this with a mature TTM P/E median → the index P/E is unknown.
_INDEX_PE_MIN_SECTORS = 8

# The index P/E is ONE US-market composite, the same number on ^GSPC, ^IXIC and ^DJI, so it
# is compared only with its OWN history (owner decision 2026-10-21). It used to sit beside
# each index's hard-coded 10-year average (21x / 25x / 18x), so the same 21.2x read as "a
# premium" on the S&P and the Dow and "below average — suggesting potential value" on the
# Nasdaq. The history is the same composite (mean of the mature sector medians) per stored
# ANNUAL period, averaged over the newest 10 usable years — 22.14x for 2016-2025 on
# 2026-10-21. Fewer than 8 usable years in that window → no comparison at all.
_ANNUAL_PERIOD_TYPE = "annual"
_INDEX_PE_HISTORY_PERIOD = "10-year"
_INDEX_PE_HISTORY_YEARS = 10
_INDEX_PE_HISTORY_MIN_YEARS = 8
# Within ±5% of that average the story says "in line with", never "above" / "below".
_INDEX_PE_IN_LINE_BAND = 0.05

_CONSTITUENTS_TTL = 43_200  # 12h — index membership changes quarterly at most

# Hard cap on live entries — see stock_overview_service for rationale. Eviction
# is least-recently-written; a miss just re-fetches (no correctness impact).
_CACHE_MAX_ENTRIES = 1024

# Thundering-herd guard, keyed on the FULL request shape because the assembled response is
# range-specific. This service had none: N concurrent viewers of a cold ^GSPC each ran the
# entire fan-out, including the 503-row constituent list fetched for a single `len()`.
_inflight: Dict[str, asyncio.Future] = {}


def _cache_get(key: str) -> Optional[Any]:
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, value, entry_ttl = entry
    if time.time() - ts > entry_ttl:
        del _cache[key]
        return None
    return value


def _cache_set(key: str, value: Any, ttl: Optional[float] = None):
    _cache.pop(key, None)
    _cache[key] = (time.time(), value, ttl or _CACHE_TTL_SECONDS)
    if len(_cache) > _CACHE_MAX_ENTRIES:
        for _old in list(_cache.keys())[: len(_cache) - _CACHE_MAX_ENTRIES]:
            _cache.pop(_old, None)


# ── Settled-close alignment for everything derived from the daily history ─────
#
# The premise behind the 12h history / derived / Tier-2 TTLs — "daily EOD bars only
# change at the close" — is FALSE for the last row: FMP `historical-price-eod/full`
# includes the CURRENT session's partial bar. Live evidence (2026-09-16, read at ~21:35
# ET, five hours AFTER the close): the ^GSPC header said 754.05 / -0.44%, while the 1Y
# chart's last bar was `{2026-09-16, close 759.07, volume 5,894,959}` — every preceding
# bar carried 32-46M shares, so that was a ~10-minute snapshot the first viewer after
# 09:30 had pinned as "today's bar" into `index_cache` for 12h. The chart ended 0.66%
# ABOVE the live level, the day's high/low/volume were wrong, and every 1M/YTD/1Y return
# and moving average in `derived` was off by the same intraday move.
#
# Two halves, and both are needed:
#   1. `_settled_bars` — drop rows dated after the last SETTLED session before anything
#      is sliced, aggregated, derived or persisted. The cutoff is the date of the current
#      close cycle (`current_close_cycle_start`, weekday 18:00 ET, the same boundary the
#      report cache uses) rather than the 16:00 bell, so FMP has had time to finalise the
#      bar — at 16:02 the "closing" row is still settling.
#   2. `_cache_get_settled` / `_tier2_is_fresh` — an entry written BEFORE the current
#      cycle started is a MISS, whatever the rolling TTL says. Without this the fix trades
#      a wrong bar for a missing one: a history pulled at 17:59 (partial bar dropped) was
#      12h-fresh until 05:59 the next morning, so the completed bar never appeared until
#      then, and a Tier-2 chart rebuilt from it at 18:30 would have pinned the gap for a
#      further 12h.
#
# During the session the header carries the live level and 1D/1W are intraday fetches,
# so the daily charts simply end at the previous close — which is what "daily" means.


def _settled_cutoff_date(now: Optional[datetime] = None) -> str:
    """ISO date of the most recent SETTLED session — the last row a daily chart may show."""
    return current_close_cycle_start(now).astimezone(ET).date().isoformat()


def _settled_bars(historical: List[Dict], now: Optional[datetime] = None) -> List[Dict]:
    """The daily rows whose session has settled: everything dated after the current close
    cycle's date is the in-progress bar (or a stray future-dated row) and is dropped.

    Total for any list input: non-dict rows are dropped, a row without a date is kept
    (it cannot be placed in time, and every consumer already tolerates it). `now` is
    injectable for tests.
    """
    from app.services.chart_helper import settled_bars

    # The filter is shared (`chart_helper.settled_bars`); the cutoff stays on this module's
    # own `current_close_cycle_start` binding so each service's clock can be frozen alone.
    return settled_bars(historical, _settled_cutoff_date(now))


def _cache_get_settled(key: str, *, year_aware: bool = False) -> Optional[Any]:
    """`_cache_get`, plus a MISS when the entry predates the current close cycle.

    For the history and derived keys only: their content changes exactly once per
    settled close, so an entry from the previous cycle is stale however young it is.

    `year_aware` (the derived bundle): also a MISS when the entry was written in an
    earlier ET year. Its `ytd_return` is computed against the year of the moment it was
    BUILT, and the close cycle has no year in it — a bundle built Dec 31 at 19:00 ET is
    still "this cycle" on Jan 1 (and through Monday when Jan 1 is a Saturday), so it served
    all of last year as "YTD" (2026-12-21 deep check, index-overview-03). ET, never UTC:
    19:00 ET on Dec 31 is already Jan 1 in UTC.
    """
    entry = _cache.get(key)
    if entry is not None and entry[0] < current_close_cycle_start().timestamp():
        _cache.pop(key, None)
        return None
    if (
        entry is not None and year_aware
        and datetime.fromtimestamp(entry[0], ET).year
        != datetime.fromtimestamp(time.time(), ET).year
    ):
        _cache.pop(key, None)
        return None
    return _cache_get(key)


# ── Background AI refresh: task ownership + per-symbol dedup ─────────
#
# The AI text is DECORATIVE prose wrapped around numbers the response already
# carries, and it has a deterministic fallback that is built
# BEFORE Gemini is ever called. Awaiting Gemini therefore bought nothing and cost
# everything: measured against production, a cold `^GSPC` build was 5.63s and the same
# assembly with these caches warm was 0.36s — ~5.3s of a user-visible shimmer spent on
# text we already had a version of. `^DJI` was 11.4s. Crypto has fired this in the
# background since it shipped; index and ETF never did.
#
# Two hazards, both of which the codebase has already been bitten by:
#
#  * `asyncio.create_task` keeps only a WEAK reference, so a fire-and-forget task can be
#    garbage-collected mid-flight (the documented CPython caveat that `main.py`'s
#    `background_tasks` list exists for). `_background_tasks` holds the strong ref.
#  * A task whose exception nobody retrieves is silent until GC, if ever. The done
#    callback logs it. WARNING, not ERROR: this work is best-effort and the user already
#    has readable prose — but per CLAUDE.md a deliberately non-fatal failure still gets a
#    marker, because silent degradation is the hardest bug to find.
_background_tasks: set = set()

# Keyed on the STORY (it is market-wide), deliberately not on the assembled request.
# `_inflight` below is keyed on the full (symbol, range, interval) shape, so ten cold viewers
# on ten different range pills or indices would each spawn their own Gemini call. This is the
# same class of hole `_get_history` needed its own dedup for.
_ai_refresh_inflight: set = set()


def _on_background_done(task) -> None:
    _background_tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning(
            "Index background task %r failed (prose stays on the template fallback): "
            "%s: %s", task.get_name(), type(exc).__name__, exc,
        )


def _spawn_background(coro, *, name: str) -> None:
    """Own a fire-and-forget task: strong ref + a loud death."""
    try:
        task = asyncio.create_task(coro, name=name)
    except RuntimeError as e:
        # No running loop (a sync test harness). Close the coroutine so Python does not
        # emit "coroutine was never awaited" and move on — the caller already has its
        # fallback.
        logger.warning("Index background spawn skipped for %s: %s", name, e)
        coro.close()
        return
    _background_tasks.add(task)
    task.add_done_callback(_on_background_done)


# ── The sector and macro stories: one per MARKET, never per index ────
#
# The sector moves and the economy are the same on every index screen ("For all indices").
#
# The sector sentence is code's alone. It is built per response from the sectors beside it. A model
# used to word it without being shown one value, so anything it added to the placeholders ("a broad
# rally", "most sectors finished higher") was a guess beside live numbers.
#
# The macro card states dated official readings. The model only grades each one; the sentence after
# a reading is ours, picked by that grade.

_MACRO_OUTLOOK_KEY = "ai_macro_outlook"
# Bump when the stored wording changes: a row lives for weeks.
_MACRO_ROW_KEY = "US_MARKET_V2"
# The model ANSWERED, unusably: asking again five minutes later buys the same answer.
_AI_BAD_ANSWER_HOLD_SECONDS = 3600

_NO_SECTORS_STORY = "Sector performance isn't available right now."
_NO_MACRO_STORY = "Official economic readings aren't available right now. Please check back later."


# ── Macro outlook: dated official readings ───────────────────────────

#: (id, title, the FRED series it is read from). The series are chat's own
#: (`chat_market_tools._MACRO_SERIES`), so the card and Ask Cay AI state the same readings.
_MACRO_GROUPS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ("interest_rates", "Interest Rates", ("FEDFUNDS",)),
    ("treasury_yields", "Treasury Yields", ("DGS10", "T10Y2Y")),
    ("inflation", "Inflation", ("CPIAUCSL", "PCEPILFE")),
    ("labor_market", "Labor Market", ("UNRATE",)),
)
_MACRO_PARTIAL_TTL_DAYS = 1    # a set missing a group is asked for again the next day

#: What a reading like this means, by group and signal. Reviewed words, never the model's: shown
#: one latest reading, it still wrote "at a two-decade high" and "the Fed will not cut soon" from
#: memory beside an official figure. Each is true at any time: no level, trend, record or forecast.
_MACRO_COMMENTS: Dict[str, Dict[str, str]] = {
    "interest_rates": {
        "positive": "Affordable borrowing tends to support company spending and share prices.",
        "neutral": "This rate sets the base cost of borrowing for companies and households.",
        "cautious": "Costly borrowing can weigh on company spending and share prices.",
    },
    "treasury_yields": {
        "positive": "When safe bonds pay less, stocks face less competition for investors' money.",
        "neutral": "Treasury yields show what investors can earn without taking stock-market risk.",
        "cautious": "When safe bonds pay more, stocks face more competition for investors' money.",
    },
    "inflation": {
        "positive": "Contained price growth tends to protect household budgets and company margins.",
        "neutral": "Price growth shapes household budgets, company costs and interest-rate decisions.",
        "cautious": "Fast price growth can squeeze household budgets and company margins.",
    },
    "labor_market": {
        "positive": "When most people who want a job have one, consumer spending tends to hold up.",
        "neutral": "Jobs drive household income, and household income drives consumer spending.",
        "cautious": "When more people are out of work, consumer spending tends to weaken.",
    },
}


def _macro_sentence(series: str, value: float, as_of: date) -> str:
    """One official reading in words, with its date. Monthly series name the month."""
    month = f"{as_of:%B %Y}"
    day = f"{as_of:%B} {as_of.day}, {as_of.year}"

    def _yoy(what: str) -> str:
        if value == 0:
            return f"{what} were unchanged from a year earlier in {month}."
        return (f"{what} were {abs(value):.1f}% {'higher' if value > 0 else 'lower'} "
                f"than a year earlier in {month}.")

    if series == "FEDFUNDS":
        return f"The effective federal funds rate averaged {value:.2f}% in {month}."
    if series == "DGS10":
        return f"The 10-year Treasury yield was {value:.2f}% on {day}."
    if series == "T10Y2Y":
        if value == 0:
            return f"The 10-year and 2-year yields were equal on {day}."
        side = "above" if value > 0 else "below"
        tail = "" if value > 0 else " (an inverted curve)"
        return (f"The 10-year yield was {abs(value):.2f} percentage points {side} "
                f"the 2-year on {day}{tail}.")
    if series == "CPIAUCSL":
        return _yoy("Consumer prices (CPI)")
    if series == "PCEPILFE":
        return _yoy("Core PCE prices, which leave out food and energy,")
    return f"The US unemployment rate was {value:.1f}% in {month}."


async def _read_macro_readings() -> Dict[str, str]:
    """`{group id: "dated sentence(s)"}` for the groups with at least one readable series.
    Empty when none could be read. Never raises."""
    try:
        from app.services import chat_market_tools as macro_tools

        series_of = {spec[1]: spec[0] for spec in macro_tools._MACRO_SERIES}
        block = await macro_tools._fetch_macro_block()
    except Exception as e:  # noqa: BLE001 — the card degrades to "not available"
        logger.warning("Index macro readings failed: %s: %s", type(e).__name__, e)
        return {}
    sentences: Dict[str, str] = {}
    for row in (block.get("readings") if isinstance(block, dict) else None) or []:
        try:
            series, value = series_of[row["label"]], float(row["value"])
            as_of = date.fromisoformat(str(row["as_of"])[:10])
        except (KeyError, TypeError, ValueError) as e:
            logger.warning("Index macro reading skipped (%s: %s)", type(e).__name__, e)
            continue
        if math.isfinite(value):
            sentences[series] = _macro_sentence(series, value, as_of)
    out: Dict[str, str] = {}
    for group, _title, members in _MACRO_GROUPS:
        text = " ".join(sentences[m] for m in members if m in sentences)
        if text:
            out[group] = text
    return out


def _macro_indicators(text: Any, readings: Dict[str, str]) -> List[MacroForecastItemResponse]:
    """The card's indicators: OUR title, dated reading and sentence, the model's signal. Every
    supplied group needs a valid signal, else [] (unusable). Any other text in it is ignored."""
    body = text if isinstance(text, str) else ""
    start, end = body.find("["), body.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        rows = json.loads(body[start:end + 1])
    except ValueError:
        return []
    by_id: Dict[str, Dict[str, Any]] = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            by_id.setdefault(row["id"].strip(), row)
    out: List[MacroForecastItemResponse] = []
    for group, title, _members in _MACRO_GROUPS:
        if group not in readings:
            continue
        row = by_id.get(group) or {}
        signal = str(row.get("signal") or "").strip().lower()
        if signal not in ("positive", "neutral", "cautious"):
            return []
        out.append(MacroForecastItemResponse(
            title=title, signal=signal,
            description=f"{readings[group]} {_MACRO_COMMENTS[group][signal]}",
        ))
    return out


def _macro_lead(indicators: List[MacroForecastItemResponse]) -> str:
    """The sentence above the cards, counted from the signals under it."""
    if not indicators:
        return _NO_MACRO_STORY
    counts = Counter(i.signal for i in indicators)
    positive, neutral, cautious = (counts.get(k, 0) for k in ("positive", "neutral", "cautious"))
    if positive == cautious:
        lean = "looks mixed" if positive else "looks neutral"
    else:
        lean = "leans positive" if positive > cautious else "leans cautious"
    n = len(indicators)
    return (
        f"The macro picture {lean}: of {n} indicator{'' if n == 1 else 's'}, {positive} positive, "
        f"{neutral} neutral and {cautious} cautious. Each figure is an official reading with its "
        "own date."
    )


# ── Helpers ──────────────────────────────────────────────────────


def _fmt(value: Optional[float], decimals: int = 2) -> str:
    """Format a number with commas and N decimal places."""
    if value is None:
        return "—"
    if abs(value) >= 1_000_000_000_000:
        return f"{value / 1_000_000_000_000:.1f}T"
    if abs(value) >= 1_000_000_000:
        return f"{value / 1_000_000_000:.1f}B"
    if abs(value) >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    return f"{value:,.{decimals}f}"


def _compute_return(prices: List[Dict], days_back: int) -> Optional[float]:
    """Compute % return over the last N trading days."""
    if not prices or len(prices) < 2:
        return None
    # prices are sorted chronologically (oldest first)
    # Not enough history to cover the requested window: return None so the caller
    # OMITS this period rather than mislabeling a shorter return under a longer
    # horizon label. (Supported indices have decades of history so this is a
    # defensive guard, but it keeps the helper consistent with stock/etf/crypto.)
    if len(prices) <= days_back:
        return None
    # A NaN/Inf close is truthy and slips past `not start`/`start == 0`, yielding a
    # NaN return that serializes to invalid-JSON `NaN` and crashes the iOS decode.
    # Route through the finite guard (as the chart path does) so it degrades to None.
    from app.services.chart_helper import _finite_or_none
    start = _finite_or_none(prices[-(days_back + 1)].get("close") or prices[-(days_back + 1)].get("adjClose"))
    end = _finite_or_none(prices[-1].get("close") or prices[-1].get("adjClose"))

    if not start or not end or start == 0:
        return None
    return ((end - start) / start) * 100


def _compute_average(prices: List[Dict], days: int) -> Optional[float]:
    """Compute the average closing price over the last N trading days."""
    if not prices or len(prices) < days:
        # Use all available data if we have fewer days
        relevant = prices
    else:
        relevant = prices[-days:]

    if not relevant:
        return None

    # Finite guard, as `_compute_return` has: `inf > 0` is True, so one Infinity close
    # (this upstream emits bare NaN / Infinity tokens) made the 200-day average `inf`,
    # rendered "infT" for the rest of the close cycle (2026-12-21, index-overview-07). A
    # poisoned close is DROPPED, never swapped for `adjClose`: mixing dividend-adjusted
    # closes into an unadjusted average would bias it.
    from app.services.chart_helper import _finite_or_none

    closes = [
        c for c in (
            _finite_or_none(p.get("close") or p.get("adjClose"))
            for p in relevant if isinstance(p, dict)
        )
        if c is not None and c > 0
    ]
    return _finite_or_none(sum(closes) / len(closes)) if closes else None


def _compute_ytd_return(prices: List[Dict], now: Optional[datetime] = None) -> Optional[float]:
    """Year-to-date return from the previous year's last close — the one shared definition
    (`chart_helper.ytd_return`); this used to be one of five copies that baselined on the
    FIRST close of the (UTC) year instead."""
    from app.services.chart_helper import ytd_return

    return ytd_return(prices, now)


# ── The YTD year a derived bundle was COMPUTED for (2026-12-22, backend-assets-2) ──
#
# `_cache_get_settled(year_aware=True)` and `_tier2_is_fresh` judge a bundle by the ET
# year it was WRITTEN in. The YTD inside it was computed against the clock read a moment
# earlier, so a cold build whose YTD read the clock at 23:59:59.9 on Dec 31 (the whole
# year's return) and whose write was stamped 00:00:00.1 on Jan 1 passed both checks and
# showed last year's full return as "YTD" until the next close cycle. The bundle now says
# which ET year its YTD belongs to, and a bundle that does not say, or names another year,
# is a miss in both tiers (old bundles without the key: a one-time rebuild).
_DERIVED_YTD_YEAR_KEY = "ytd_et_year"


def _et_year_of(now: datetime) -> int:
    """The New York calendar year of an instant (a naive value is UTC)."""
    return (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(ET).year


def _derived_ytd_year_matches(bundle: Any, year: int) -> bool:
    """True only when `bundle` names `year` as the ET year its YTD was computed for."""
    if not isinstance(bundle, dict):
        return False
    stored = bundle.get(_DERIVED_YTD_YEAR_KEY)
    return isinstance(stored, int) and not isinstance(stored, bool) and stored == year


# ── Day High / Day Low contain the live price (2026-12-22, backend-assets-1) ──
#
# The session range (`_get_session_ohl`) is the max/min of the proxy's COMPLETED 5-minute
# bars, cached `_OHL_TTL` (120 s); the header price is the profile quote, cached
# `_QUOTE_TTL` (45 s) and ahead of the newest bar even when both are fresh. On every new
# intraday high the screen showed the price ABOVE its own Day High in one payload —
# impossible by definition. `crypto_service._contain_live_prints` widens for the same
# reason; this is the index twin, restricted to the window in which the price and the
# range describe the SAME session: regular hours only (pre-market shows the previous
# session's range; an after-hours print is not part of the regular session's range).


def _is_live_print(value: Any) -> bool:
    """A usable price print: a finite number above zero (never a bool, NaN or a 0 sentinel)."""
    return (
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and math.isfinite(value) and value > 0
    )


def _contain_price_in_day_range(
    price: Any, day_high: Any, day_low: Any
) -> Tuple[Any, Any]:
    """`(day_high, day_low)` widened to contain `price`. Pure; no clock.

    Only an end that is already KNOWN (finite, > 0) is widened: a single print never
    builds a range out of nothing, so an unknown end stays unknown ("—"). A non-finite or
    non-positive price widens nothing.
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


def _compute_index_pe_from_sectors(now: Optional[datetime] = None) -> Optional[float]:
    """
    Aggregate index P/E: the simple average of the SECTOR-aggregate TTM P/E medians.

    Reads `sector_benchmarks` rows with metric pe_ratio, period_type 'ttm' (the weekly
    current-snapshot job: every company's rolling 12 months from FMP /ratios-ttm, the
    same TTM the stock cards show) and industry '' (the sector rows), and returns their
    mean when at least _INDEX_PE_MIN_SECTORS sectors each carry a median from at least
    MATURE_SAMPLE_FLOOR companies — else None (the snapshot then says "unknown",
    `pe_known=False`, rather than averaging a handful of sectors).

    Every row passes the benchmark lookup's serving gate first
    (`sector_benchmark_lookup.servable_benchmark_rows`): a TTM row older than
    TTM_MAX_AGE_DAYS belongs to a run that no longer rewrites it and is not a current
    median.

    Why TTM, not the newest calendar quarter (until 2026-10-07): a calendar-quarter P/E
    median is annual-scale but swings with one quarter's prices and filers (Utilities
    Q1'26 15.4 → Q2'26 23.7 against a TTM of 20.1), and the newest quarter is hidden for
    75 days after it ends, so the index figure jumped whenever the "newest complete"
    quarter rolled over.

    Kept from the 2026-09-12 fix: **`industry = ''`** — `sector_benchmarks` is ONE table
    where `industry=''` IS the sector row (migration 072) and the jobs also write a row per
    INDUSTRY (153 against 11 sectors); without the filter the mean was an unweighted mean
    of industry medians. And the read is paged through `fetch_all_rows` (one row per
    sector today, but a page clamp must never truncate it silently).
    """
    try:
        supabase = get_supabase()
        # `fetch_all_rows`, NOT a hand-rolled `.range()` loop: the helper requires a
        # total ORDER BY (`sector_benchmarks.id`, the bigint identity) so a row can never
        # appear on two pages or on neither, and it WARNs when it hits its own backstop
        # instead of truncating quietly.
        rows: List[Dict[str, Any]] = fetch_all_rows(
            lambda: supabase.table("sector_benchmarks")
            .select("sector, period_label, median_value, sample_size, computed_at")
            .eq("metric_name", "pe_ratio")
            .eq("period_type", TTM_PERIOD_TYPE)
            .eq("industry", ""),
            order_by="id",
            what="index P/E: sector TTM P/E medians",
            page_size=_PE_PAGE,
            max_pages=_PE_MAX_PAGES,
        )
    except Exception as e:
        logger.warning(
            "index P/E: sector TTM P/E read failed: %s: %s — P/E reported unknown",
            type(e).__name__, e,
        )
        return None
    if not rows:
        logger.info("index P/E: no sector TTM P/E rows — P/E reported unknown")
        return None

    servable, dropped = servable_benchmark_rows(rows, TTM_PERIOD_TYPE, now=now)
    if dropped:
        logger.warning(
            "index P/E: ignored %d stale sector TTM P/E row(s) (older than %d days)",
            sum(dropped.values()), TTM_MAX_AGE_DAYS,
        )

    medians, thin = _mature_sector_medians(servable)
    if len(medians) < _INDEX_PE_MIN_SECTORS:
        logger.info(
            "index P/E: only %d sector(s) carry a mature TTM P/E median (need %d; thin: "
            "%s) — P/E reported unknown",
            len(medians), _INDEX_PE_MIN_SECTORS, ", ".join(sorted(thin)) or "none",
        )
        return None
    pes = list(medians.values())
    avg_pe = sum(pes) / len(pes)
    logger.info("Index PE computed from %d sector TTM medians: %.2f", len(pes), avg_pe)
    return round(avg_pe, 2)


def _mature_sector_medians(
    rows: List[Dict[str, Any]],
) -> Tuple[Dict[str, float], List[str]]:
    """One P/E median per sector from rows that already passed the serving gate, and the
    sectors held back as thin (sample under MATURE_SAMPLE_FLOOR).

    The table is unique per (sector, industry, metric, period), so a duplicate means a
    malformed read: the newest computed one wins. The composite and its history both go
    through here, so "a sector counts" means the same thing on both sides of the comparison.
    """
    per_sector: Dict[str, Tuple[str, float]] = {}
    thin: List[str] = []
    for row in rows:
        sector = row.get("sector")
        if not isinstance(sector, str) or not sector.strip():
            continue
        value = _finite_positive(row.get("median_value"))
        n = _finite_positive(row.get("sample_size"))
        if value is None:
            continue
        if n is None or n < MATURE_SAMPLE_FLOOR:
            thin.append(sector)
            continue
        computed = str(row.get("computed_at") or "")
        held = per_sector.get(sector)
        if held is None or computed > held[0]:
            per_sector[sector] = (computed, value)
    return {sector: value for sector, (_computed, value) in per_sector.items()}, thin


def _index_pe_history(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The composite's own 10-year average, from servable ANNUAL sector P/E rows. Pure.

    Per year: the mean of the mature sector medians, kept only when at least
    _INDEX_PE_MIN_SECTORS sectors carry one (the bar the current figure must clear). The
    window is the newest usable year and the nine before it; fewer than
    _INDEX_PE_HISTORY_MIN_YEARS usable years in it → None, never an average of a few years.
    A label that is not a 4-digit year is skipped.
    """
    by_year: Dict[int, List[Dict[str, Any]]] = {}
    for row in rows:
        label = row.get("period_label")
        if not isinstance(label, str) or not (len(label.strip()) == 4 and label.strip().isdigit()):
            continue
        by_year.setdefault(int(label.strip()), []).append(row)

    composites: Dict[int, float] = {}
    for year, year_rows in by_year.items():
        medians, _thin = _mature_sector_medians(year_rows)
        if len(medians) >= _INDEX_PE_MIN_SECTORS:
            composites[year] = sum(medians.values()) / len(medians)
    if not composites:
        return None
    last = max(composites)
    window = {
        year: value for year, value in composites.items()
        if last - _INDEX_PE_HISTORY_YEARS < year <= last
    }
    if len(window) < _INDEX_PE_HISTORY_MIN_YEARS:
        logger.info(
            "index P/E history: only %d usable year(s) in %d-%d (need %d) — no comparison",
            len(window), last - _INDEX_PE_HISTORY_YEARS + 1, last, _INDEX_PE_HISTORY_MIN_YEARS,
        )
        return None
    return {
        "avg": round(sum(window.values()) / len(window), 2),
        "years": len(window),
        "first_year": min(window),
        "last_year": last,
    }


def _compute_index_pe_basis(now: Optional[datetime] = None) -> Dict[str, Any]:
    """What the index P/E IS, for the words around it. Never raises.

    `sectors`: how many mature sector TTM medians the composite averages (None when the
    composite itself is unknown). `history`: `_index_pe_history` over the servable annual
    rows (None when unknown). One paged read of both period types — about 200 rows.
    """
    basis: Dict[str, Any] = {"sectors": None, "history": None}
    try:
        supabase = get_supabase()
        rows: List[Dict[str, Any]] = fetch_all_rows(
            lambda: supabase.table("sector_benchmarks")
            .select("sector, period_type, period_label, median_value, sample_size, computed_at")
            .eq("metric_name", "pe_ratio")
            .in_("period_type", [TTM_PERIOD_TYPE, _ANNUAL_PERIOD_TYPE])
            .eq("industry", ""),
            order_by="id",
            what="index P/E basis: sector TTM + annual P/E medians",
            page_size=_PE_PAGE,
            max_pages=_PE_MAX_PAGES,
        )
    except Exception as e:
        logger.warning(
            "index P/E basis: sector P/E read failed: %s: %s — no 10-year comparison",
            type(e).__name__, e,
        )
        return basis

    ttm, _ = servable_benchmark_rows(
        [r for r in rows if r.get("period_type") == TTM_PERIOD_TYPE], TTM_PERIOD_TYPE, now=now,
    )
    medians, _thin = _mature_sector_medians(ttm)
    if len(medians) >= _INDEX_PE_MIN_SECTORS:
        basis["sectors"] = len(medians)

    annual, dropped = servable_benchmark_rows(
        [r for r in rows if r.get("period_type") == _ANNUAL_PERIOD_TYPE],
        _ANNUAL_PERIOD_TYPE, now=now,
    )
    if dropped:
        logger.info("index P/E history: held back %s annual row(s)", dict(dropped))
    basis["history"] = _index_pe_history(annual)
    logger.info(
        "Index PE basis: %s sector TTM medians, history %s", basis["sectors"], basis["history"],
    )
    return basis


def _valuation_story(
    *, pe: Optional[float], pe_sectors: Optional[int], pe_history: Optional[Dict[str, Any]],
) -> str:
    """The valuation sentence. Code-owned, never the model's (owner decision 2026-10-21).

    Wording approved by the owner: the figure is named as the US market composite, and it
    is set only against the SAME composite's own 10-year average — "in line with" within
    ±5%, else "above" / "below". No verdict on top ("potential value", "pricing in
    growth", "a premium"): the badge carries the level. The placeholders are resolved on
    the device, as before (`IndexValuationSnapshot.resolvedStory`).
    """
    if not (pe and pe > 0):
        return (
            "The US market P/E isn't available right now. It's the average of the sector "
            "median P/Es, and not enough sectors reported this period for the figure to be "
            "meaningful. The rest of this snapshot is unaffected."
        )
    what = (
        f"the average of {pe_sectors} sector median P/Es" if pe_sectors
        else "the average of the sector median P/Es"
    )
    head = (
        f"The US market composite ({what}, the same on every index screen) trades at "
        "{PE_RATIO} earnings"
    )
    avg = (pe_history or {}).get("avg")
    if not (isinstance(avg, (int, float)) and math.isfinite(avg) and avg > 0):
        return head + "."
    ratio = pe / avg
    if ratio > 1 + _INDEX_PE_IN_LINE_BAND:
        relation = "above"
    elif ratio < 1 - _INDEX_PE_IN_LINE_BAND:
        relation = "below"
    else:
        relation = "in line with"
    return f"{head}, {relation} its own {{HISTORICAL_PERIOD}} average of about {{HISTORICAL_AVG_PE}}."


def _finite_positive(value: Any) -> Optional[float]:
    """`float(value)` when it is a finite number above zero, else None (bools rejected)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _snapshot_generated_date(now: Optional[datetime] = None) -> str:
    """The Market Snapshots' `generated_date`: the NEW YORK calendar date of `now`, ISO.

    iOS prints it as "Updated on <date> ET" (`IndexDetailSnapshotsSection`). It used to be
    the UTC calendar day, which is already tomorrow from 20:00 ET (19:00 while New York is
    on EST) until midnight ET — a snapshot built at 21:00 ET on Oct 29 said Oct 30. A naive
    `now` is read as UTC. `now` is injectable for tests.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(ET).date().isoformat()


def _get_market_status() -> MarketStatusResponse:
    """Current session, delegated to the one holiday/half-day-aware implementation.

    This used to be a local copy of weekday+hour arithmetic — one of three — and it
    knew nothing about market holidays or the 13:00 ET half-days, so it reported
    "open" at 11:00 on Thanksgiving and until 16:00 the Friday after. `market_hours`
    owns the calendar (and `home_dashboard_service` already delegated to it).
    """
    return MarketStatusResponse(**market_status_fields())
# ── Main service ─────────────────────────────────────────────────




class IndexService:
    """Aggregates FMP data + Gemini AI for the Index Detail screen."""

    def __init__(self):
        self.fmp: FMPClient = get_fmp_client()
        self.supabase = get_supabase()

    # ── Supabase cache-aside ────────────────────────────────────

    @staticmethod
    def _cache_key(symbol: str, chart_range: str, interval: Optional[str]) -> str:
        """Cache key for one index detail payload.

        The INTERVAL is part of the key because the response's `chart_data` is built
        from it (`resolve_interval(chart_range, interval)` → `fetch_chart_data`). While
        the key was only `f"{symbol}_{chart_range}"`, opening 1D at 5-minute bars and
        then switching the interval picker to 1-hour returned the 5-minute candles —
        for the full 24h TTL, and for every other user of that index.
        """
        return f"{symbol}_{chart_range}_{interval or 'default'}"

    # ── Macro forecast Supabase cache (7-day TTL) ────────────────

    def _check_macro_cache(
        self, symbol: str,
    ) -> Optional[Tuple[str, List[MacroForecastItemResponse], bool]]:
        """(lead, indicators, fresh) from index_macro_forecast_cache, or None. Not fresh = past its
        TTL but within `_MACRO_STALE_MAX_DAYS`: show it, and rebuild."""
        try:
            row = (
                self.supabase.table("index_macro_forecast_cache")
                .select("story_template, indicators_json, cached_at")
                .eq("symbol", symbol.upper())
                .limit(1)
                .execute()
            )
            if not row.data:
                logger.info(f"Macro cache MISS for {symbol}")
                return None

            entry = row.data[0]
            cached_at_str = entry.get("cached_at")
            if not cached_at_str:
                return None

            cached_at = datetime.fromisoformat(
                cached_at_str.replace("Z", "+00:00")
            )
            age = datetime.now(timezone.utc) - cached_at
            stored = entry.get("indicators_json")
            full = isinstance(stored, list) and len(stored) >= len(_MACRO_GROUPS)
            if age > timedelta(days=_MACRO_STALE_MAX_DAYS):
                logger.info(f"Macro cache EXPIRED (age={age}) for {symbol}")
                return None
            fresh = age <= timedelta(
                days=_MACRO_CACHE_TTL_DAYS if full else _MACRO_PARTIAL_TTL_DAYS)

            story = entry.get("story_template", "")
            indicators_raw = entry.get("indicators_json", [])
            if story and indicators_raw:
                indicators = []
                for item in indicators_raw:
                    signal = item.get("signal", "neutral").lower()
                    if signal not in ("positive", "neutral", "cautious"):
                        signal = "neutral"
                    indicators.append(MacroForecastItemResponse(
                        title=item.get("title", ""),
                        description=item.get("description", ""),
                        signal=signal,
                    ))
                logger.info(
                    f"Macro cache {'HIT' if fresh else 'STALE'} for {symbol} (age={age})")
                return story, indicators, fresh

            return None
        except Exception as e:
            logger.warning(f"Macro cache check failed for {symbol}: {e}")
            return None

    def _upsert_macro_cache(
        self, symbol: str, story: str, indicators: list
    ) -> None:
        """Save macro forecast to Supabase (7-day TTL)."""
        try:
            indicators_json = [
                {"title": i.title, "description": i.description, "signal": i.signal}
                for i in indicators
            ]
            self.supabase.table("index_macro_forecast_cache").upsert(
                {
                    "symbol": symbol.upper(),
                    "story_template": story,
                    "indicators_json": indicators_json,
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="symbol",
            ).execute()
            logger.info(f"Macro forecast cached in Supabase for {symbol} (7-day TTL)")
        except Exception as e:
            logger.warning(f"Macro cache upsert failed for {symbol}: {e}")

    # ── Tier 2 (Supabase `index_cache`) ───────────────────────────
    #
    # Only sections that CANNOT contain a live price are persisted. That is what removes
    # the class of bug `_refresh_volatile` existed to patch: the monolith froze
    # `current_price` and every quote-derived key statistic into a 24-hour row, so a cache
    # hit served a day-old level. Here the quote is Tier-1 only, so a Tier-2 hit still
    # renders a level fetched seconds ago.
    #
    # `get_supabase()` is imported inside rather than read off `self`: the tests build this
    # service with `__new__`, so `__init__` never runs and `self.supabase` would not exist.

    _TIER2_TTL_HOURS = 12

    @staticmethod
    def _tier2_get(symbol: str, category: str) -> Optional[Any]:
        """Read one cached section, or None. Never raises.

        Accepts a list OR a dict payload — `chart` persists a list of bars.
        """
        try:
            from app.database import get_supabase

            row = (
                get_supabase()
                .table("index_cache")
                .select("response_json, cached_at")
                .eq("cache_key", f"{symbol}:{category}")
                .limit(1)
                .execute()
            )
            if not row.data:
                return None
            entry = row.data[0]
            cached_at = datetime.fromisoformat(
                (entry.get("cached_at") or "").replace("Z", "+00:00")
            )
            if not IndexService._tier2_is_fresh(category, cached_at):
                return None
            return entry.get("response_json")
        except Exception as e:
            logger.warning(
                "Index tier-2 read failed for %s/%s: %s: %s",
                symbol, category, type(e).__name__, e,
            )
            return None

    @staticmethod
    def _tier2_is_fresh(
        category: str, cached_at: datetime, now: Optional[datetime] = None
    ) -> bool:
        """Rolling 12h for the slow sections; close-cycle aligned for the daily ones.

        `derived` and every persisted `chart:*` row (only non-intraday charts persist)
        are pure functions of the settled daily history, so a row written before the
        current close cycle began describes the PREVIOUS session's bars — stale at any
        age, and fresh for up to ~72h over a weekend. See `_settled_bars`.

        `derived` is also year-bound: its `ytd_return` was computed against the ET year it
        was BUILT in, and the close cycle carries no year, so a row written Dec 31 after
        18:00 ET read as fresh on Jan 1 and served last year's full return as "YTD"
        (index-overview-03). The year is the ET year (`_cache_get_settled`, same rule).
        """
        now = now or datetime.now(timezone.utc)
        if category == "derived" or category.startswith("chart:"):
            if cached_at < current_close_cycle_start(now):
                return False
            if category == "derived":
                def _et_year(d: datetime) -> int:
                    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(ET).year
                return _et_year(cached_at) == _et_year(now)
            return True
        return now - cached_at <= timedelta(hours=IndexService._TIER2_TTL_HOURS)

    @staticmethod
    def _tier2_put(symbol: str, category: str, payload: Any) -> None:
        """Persist one section. Best-effort; a failure only costs a rebuild."""
        try:
            from app.database import get_supabase

            get_supabase().table("index_cache").upsert(
                {
                    "cache_key": f"{symbol}:{category}",
                    "symbol": symbol,
                    "category": category,
                    "response_json": payload,
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="cache_key",
            ).execute()
        except Exception as e:
            logger.warning(
                "Index tier-2 write failed for %s/%s: %s: %s",
                symbol, category, type(e).__name__, e,
            )

    # ── Per-section fetchers ──────────────────────────────────────

    async def _get_quote(self, symbol: str) -> Dict[str, Any]:
        """Live quote. Range-independent, so every range pill shares one fetch."""
        key = f"idx:quote:{symbol}"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        # The PROXY is what FMP will answer for; `symbol` stays the cache key and the
        # user-facing identity. Passing `symbol` here returned `{}` for every index —
        # `price_service.get_quote` short-circuits on `is_blocked_symbol` — which is what
        # painted "$0.00" under a live badge.
        proxy = _proxy_for(symbol)
        try:
            quote = await price_source(self).get_quote(proxy)
        except Exception as e:
            logger.warning(
                "Index quote fetch failed for %s (proxy %s): %s: %s",
                symbol, proxy, type(e).__name__, e,
            )
            return {}
        if not isinstance(quote, dict) or not quote:
            return {}
        _cache_set(key, quote, _QUOTE_TTL)
        return quote

    async def _get_session_ohl(self, symbol: str) -> Dict[str, float]:
        """`{open, dayHigh, dayLow}` of the proxy fund's session, else ``{}``. Never raises.

        The quote (`price_service`, `/stable/profile`) carries no `open` / `dayHigh` /
        `dayLow` since `/stable/quote` left the licence, so the three Key Statistics rows
        read "—" on every index screen, all day (2026-12-21 deep check, index-overview-01).
        The stock and commodity screens fill them from `session_ohl_for` — the same session
        gate and the same entitled sources (the session's EOD row, else its 5-minute bars) —
        called here on the PROXY fund with this service's own FMP client.

        FMP cost per miss: one 7-day EOD-window read, plus one single-day 5-minute read
        while today's EOD row is not written yet. Cached `_OHL_TTL` per index AND per
        session date. An unprofiled index has no proxy to ask: ``{}`` with no call. A
        legitimate ``{}`` (no bars yet) is cached like a hit; a failure is not. The detail
        gather has no `return_exceptions=True`, so this must never raise.
        """
        proxy = profiled_proxy_symbol(symbol)
        if not proxy:
            return {}
        try:
            from app.services import stock_overview_service as _sos

            # The session the three rows describe — `session_ohl_for`'s own rule: pre-market
            # still shows the LAST completed session. Keyed on it, so a pre-market entry
            # (yesterday's range) is never served after 09:30 under today's labels. Read
            # through `stock_overview_service`'s OWN clock bindings — the ones
            # `session_ohl_for` reads — so the key and the answer can never name two
            # different sessions (`commodity_service._get_session_ohl` does the same).
            session = _sos.session_trading_date()
            target = (
                _sos.previous_trading_day(session)
                if _sos.session_phase() == _sos.SESSION_PREMARKET else session
            )
            key = f"idx:ohl:{symbol.upper()}:{target.isoformat()}"
            hit = _cache_get(key)
            if hit is not None:
                return hit
            result = await _sos.session_ohl_for(self.fmp, proxy)
        except Exception as e:
            logger.warning(
                "[ohl-unavailable] index %s (proxy %s): %s: %s — Open / Day High / Day Low "
                "read as unknown for this request", symbol, proxy, type(e).__name__, e,
            )
            return {}
        if not isinstance(result, dict):
            logger.warning(
                "[ohl-unavailable] index %s (proxy %s): session_ohl_for returned %s, not a "
                "dict — Open / Day High / Day Low read as unknown", symbol, proxy,
                type(result).__name__,
            )
            return {}
        _cache_set(key, result, _OHL_TTL)
        return result

    async def _get_history(self, symbol: str) -> List[Dict]:
        """FULL daily history, oldest-first. Range-independent and 12h-cached.

        `_fetch_all_daily` rather than the old fixed 11-year window: every daily-or-coarser
        chart is now DERIVED from this one list, and the windows it has to satisfy are
        wider than 11 years — `_extract_chart_data` adds a 320-day warm-up, and a locally
        aggregated 5Y-weekly chart needs 1,484 days of warm-up on top of its 5 years. It
        also still has to cover the 10-year return.

        Deliberately Tier-1 only: reading ~1 MB back from Supabase is slower than the FMP
        call it would replace.

        A failed fetch is `[]` here (the screen degrades section by section); the paged
        chart history calls `_get_history_strict`, which raises instead — an empty list
        must never read there as "this index has no older bars".
        """
        try:
            return await self._get_history_strict(symbol)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(
                "Index history fetch failed for %s (proxy %s): %s: %s",
                symbol, _proxy_for(symbol), type(e).__name__, e,
            )
            return []

    async def _get_history_strict(self, symbol: str) -> List[Dict]:
        """`_get_history` without the swallow: the same cache and the same shared
        fetch of the proxy's history, but a failure RAISES."""
        key = f"idx:hist:{symbol}"
        # Close-cycle aligned: the list is served RAW (its last row may be today's
        # in-progress bar, which the price-recovery fallback in `_build_index_detail`
        # legitimately wants), but a list pulled in the previous cycle is a miss so the
        # settled bar lands as soon as the cycle turns. Consumers that persist or derive
        # from it go through `_settled_bars`.
        cached = _cache_get_settled(key)
        if cached is not None:
            return cached
        # Per-section dedup, separate from the detail-level one. Two callers inside a
        # SINGLE build (`_get_chart` and `_get_derived`) can both miss this key at the same
        # instant, and the detail guard cannot help because it is keyed on the range — as
        # are two concurrent users on different range pills of the same cold symbol.
        # Measured: a cold build fetched the history TWICE without this.
        if key in _inflight:
            return await asyncio.shield(_inflight[key])
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        _inflight[key] = fut
        try:
            from app.services.chart_helper import _fetch_all_daily
            historical = await _fetch_all_daily(self.fmp, _proxy_for(symbol))
            if historical:
                # `date` may be an explicit JSON null; `or ""` avoids a None<str TypeError.
                historical.sort(key=lambda p: p.get("date") or "")
                _cache_set(key, historical, _HISTORY_TTL)
            if not fut.done():
                fut.set_result(historical)
            return historical
        except asyncio.CancelledError:
            # CancelledError is a BaseException and would leave the future unresolved,
            # hanging every joiner for the life of the process.
            fail_shared_future(fut, RuntimeError("Index history fetch was cancelled"))
            raise
        except Exception as e:
            fail_shared_future(fut, e)
            raise
        finally:
            _inflight.pop(key, None)

    async def _get_sector_performance(self) -> List[Dict]:
        """Today's sector moves. NOT index-specific — one key serves every index.

        Worth more than it looks: when FMP's dedicated endpoint is unavailable the client
        falls back to `_sector_perf_from_etfs` (fmp.py), which is one batch quote plus
        ELEVEN historical calls. That used to run once per range pill, per index.
        """
        key = "idx:sectorperf"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        try:
            sector_raw = await get_market_movers_service().get_sector_performance()
        except Exception as e:
            logger.warning(
                "Index sector performance fetch failed: %s: %s", type(e).__name__, e
            )
            return []
        if not isinstance(sector_raw, list) or not sector_raw:
            return []
        _cache_set(key, sector_raw, _SECTOR_PERF_TTL)
        return sector_raw

    async def _get_constituent_count(self, symbol: str, fallback: int = 0) -> int:
        """The number of constituents — and ONLY the number.

        `get_index_constituents` returns the whole 503/3000-row membership list, and this
        service uses it for a single `len()`. The list is reduced to that one integer
        before anything is cached or persisted, so Tier 2 holds ~20 bytes instead of a
        megabyte of ticker rows.
        """
        key = f"idx:constituents:{symbol}"
        cached = _cache_get(key)
        if cached is not None:
            return cached

        db = await asyncio.to_thread(self._tier2_get, symbol, "constituents")
        if isinstance(db, dict) and isinstance(db.get("count"), int) and db["count"] > 0:
            _cache_set(key, db["count"], _CONSTITUENTS_TTL)
            return db["count"]

        # NOT proxied. `sp500-constituent` / `nasdaq-constituent` / `dowjones-constituent`
        # are the "Indexes" package and stay 402 whatever symbol you pass, so this takes
        # the fallback — the fund's published holding count from `_INDEX_PROFILES`. That
        # is a statement about the ETF, which is what the screen describes. The manifest
        # knows the package is unlicensed, so the call is not even attempted: a permanent,
        # by-design condition earns one INFO per process, not two WARNINGs per index per
        # pre-warm cycle (6 per half hour in prod). A NEW 402 on any other endpoint still
        # WARNs through `FMPClient._note_unpredicted_402`.
        path = INDEX_CONSTITUENT_PATHS.get(symbol.upper())
        if path and not is_entitled(path):
            if symbol not in _CONSTITUENTS_UNENTITLED_LOGGED:
                _CONSTITUENTS_UNENTITLED_LOGGED.add(symbol)
                logger.info(
                    "Index constituents for %s: %r is outside the FMP licence (Indexes "
                    "package) — using the profile constituent count (%s); logged once "
                    "per process", symbol, path, fallback,
                )
            return fallback
        try:
            rows = await self.fmp.get_index_constituents(symbol)
        except Exception as e:
            logger.warning(
                "Index constituents fetch failed for %s: %s: %s — using the index's "
                "profile constituent count (%s)",
                symbol, type(e).__name__, e, fallback,
            )
            return fallback
        count = len(rows) if isinstance(rows, list) else 0
        if count <= 0:
            # Do NOT cache a zero — it would pin "0 constituents" on the profile card for
            # 12 hours. Fall back to the static profile figure and retry next request.
            logger.warning(
                "Index constituents empty for %s — using the profile fallback (%s)",
                symbol, fallback,
            )
            return fallback
        _cache_set(key, count, _CONSTITUENTS_TTL)
        await asyncio.to_thread(self._tier2_put, symbol, "constituents", {"count": count})
        return count

    async def _get_derived(self, symbol: str) -> Dict[str, Any]:
        """Everything computed FROM the daily history: the moving averages, the 30-day
        average volume and the six performance returns.

        All are pure functions of a multi-thousand-row history and none reads the live
        quote, so persisting them lets a cold process serve a full screen without ever
        pulling the history — and nothing stale can hide in here.
        """
        key = f"idx:derived:{symbol}"
        # ONE clock read for this build (backend-assets-2): the YTD below is computed
        # against it, the bundle records its ET year, and both cache tiers are checked
        # against the same year — the same clock `_cache_get_settled` reads.
        now = datetime.fromtimestamp(time.time(), timezone.utc)
        ytd_year = _et_year_of(now)
        # Year-aware: the bundle's `ytd_return` belongs to the ET year it was built in —
        # by its write stamp here, and by the year it was COMPUTED for just below.
        cached = _cache_get_settled(key, year_aware=True)
        if cached is not None:
            if _derived_ytd_year_matches(cached, ytd_year):
                return cached
            _cache.pop(key, None)
            logger.info(
                "[derived-ytd-year] index %s: Tier-1 bundle's YTD was computed for ET year "
                "%r, not %d — rebuilding", symbol,
                cached.get(_DERIVED_YTD_YEAR_KEY) if isinstance(cached, dict) else None,
                ytd_year,
            )

        db = await asyncio.to_thread(self._tier2_get, symbol, "derived")
        if isinstance(db, dict) and db:
            if _derived_ytd_year_matches(db, ytd_year):
                logger.info("Index derived tier-2 HIT for %s", symbol)
                _cache_set(key, db, _DERIVED_TTL)
                return db
            logger.info(
                "[derived-ytd-year] index %s: Tier-2 bundle's YTD was computed for ET year "
                "%r, not %d — rebuilding", symbol, db.get(_DERIVED_YTD_YEAR_KEY), ytd_year,
            )

        # Settled bars only: the in-progress session would otherwise be the end anchor
        # of every return and the newest term of both moving averages, persisted 12h.
        historical = _settled_bars(await self._get_history(symbol))
        try:
            derived = self._derive_from_history(historical, now=now)
        except Exception as e:
            # Containment, not a substitute for the guard above. `_build_index_detail`
            # gathers this leg WITHOUT `return_exceptions=True`, so anything raised here
            # takes the entire screen down — and because the history is already cached,
            # it would do so on every request until that cache expired. An empty bundle
            # renders the stats as absent, which is the honest degrade.
            logger.exception(
                "Index derived stats failed for %s (%s: %s) — serving the screen "
                "without them rather than failing the whole build",
                symbol, type(e).__name__, e,
            )
            return {}

        # Degradation gate: an empty history yields a bundle of zeros and Nones, which
        # would pin an empty Performance card and a blank 200-day average for 12 hours.
        if not historical:
            logger.warning(
                "Index derived NOT persisted for %s (empty/failed history) — will "
                "rebuild on the next request", symbol,
            )
            return derived

        _cache_set(key, derived, _DERIVED_TTL)
        await asyncio.to_thread(self._tier2_put, symbol, "derived", derived)
        return derived

    @staticmethod
    def _derive_from_history(
        historical: List[Dict], now: Optional[datetime] = None
    ) -> Dict[str, Any]:
        """Pure: daily history -> the JSON-serialisable scalars the sections need.

        `now` is the clock the YTD is computed against (default: read once here); the
        bundle records its ET year under `_DERIVED_YTD_YEAR_KEY`, so a reader can tell the
        year the YTD belongs to from the bundle itself, not from when it was written.
        """
        from app.services.chart_helper import _finite_or_none

        now = now or datetime.fromtimestamp(time.time(), timezone.utc)

        # Filter ONCE here rather than guarding each helper below: `_compute_average`,
        # `_compute_return` and `_compute_ytd_return` all dereference `p.get(...)`, so a
        # single non-dict element in a malformed upstream list would AttributeError out of
        # whichever ran first. One filter makes this function total for any list input.
        historical = [d for d in (historical or []) if isinstance(d, dict)]

        # ⚠️ `if d.get("volume")` is NOT a guard, and `int()` is where it detonates.
        # This upstream emits bare NaN / Infinity JSON tokens (see the comment in
        # `_build_index_detail`), `json.loads` parses them, and **NaN is TRUTHY** — so a
        # single poisoned row survived the filter, made `sum(vols)` non-finite, and
        # `int(NaN)` raised ValueError (Infinity → OverflowError, a string volume →
        # TypeError). That escaped `_get_derived` into `_build_index_detail`'s gather,
        # which has no `return_exceptions=True`, so the WHOLE index screen 502'd.
        #
        # And it was STICKY: `_get_history` caches the raw rows for 12h BEFORE this runs,
        # so every retry rebuilt from the same poisoned list and failed identically for
        # the full TTL. `chart_helper._normalize_prices` guards the same field from the
        # same endpoint; this derived path simply never got it.
        vols = [
            v for v in (
                _finite_or_none(d.get("volume"))
                for d in historical[-30:]
            )
            if v is not None and v > 0
        ]
        # The row says "(30D)" and the measured mean now leads it (index-overview-02), so a
        # thin window is unknown (0), never a "30-day" mean of a handful of sessions — the
        # build then falls back to the profile figure under a plain "Avg. Volume" label.
        avg_volume_30d = (
            _finite_or_none(sum(vols) / len(vols))
            if len(vols) >= _AVG_VOLUME_MIN_SESSIONS else None
        )
        return {
            "avg_50": _compute_average(historical, 50),
            "avg_200": _compute_average(historical, 200),
            "avg_volume_30d": int(avg_volume_30d) if avg_volume_30d is not None else 0,
            "ytd_return": _compute_ytd_return(historical, now),
            _DERIVED_YTD_YEAR_KEY: _et_year_of(now),
            "one_month_return": _compute_return(historical, 21),
            "one_year_return": _compute_return(historical, 252),
            "three_year_return": (
                _compute_return(historical, 252 * 3) if len(historical) > 252 * 3 else None
            ),
            "five_year_return": (
                _compute_return(historical, 252 * 5) if len(historical) > 252 * 5 else None
            ),
            "ten_year_return": (
                _compute_return(historical, 252 * 10) if len(historical) > 252 * 10 else None
            ),
        }

    async def _get_pe(self) -> float:
        """Index P/E from the shared `sector_benchmarks` table.

        FMP returns no P/E for an index, so this is computed from sector rows. It was a
        SYNCHRONOUS Supabase read on the cold path of an async handler — one blocking call
        on the event loop per request, per range pill.
        """
        key = "idx:pe"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        pe = await asyncio.to_thread(_compute_index_pe_from_sectors)
        if pe:
            _cache_set(key, pe, _DERIVED_TTL)
        return pe or 0

    async def _get_pe_basis(self) -> Dict[str, Any]:
        """`_compute_index_pe_basis`, symbol-independent like `_get_pe`. Never raises.

        A complete basis is held as long as the P/E; a partial one (a failed read, too few
        usable years) only for the default TTL, so a recovery shows within minutes rather
        than leaving the comparison off for 12 hours.
        """
        key = "idx:pe_basis"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        basis = await asyncio.to_thread(_compute_index_pe_basis)
        complete = bool(basis.get("sectors")) and bool(basis.get("history"))
        _cache_set(key, basis, _DERIVED_TTL if complete else _CACHE_TTL_SECONDS)
        return basis

    async def _get_chart(
        self, symbol: str, chart_range: str, interval: Optional[str],
        fast_only: bool = False,
        *,
        strict: bool = False,
    ) -> List[ChartDataPointResponse]:
        """Chart bars for one range, derived from the shared history wherever possible.

        Only 1D (5min) and 1W (1hour) are genuinely sub-daily. Everything daily-or-coarser
        comes out of the history we already hold:
          * 3M/6M/1Y -> slice     (`_extract_chart_data`, warm-up included)
          * 5Y/ALL   -> aggregate (`_aggregate_prices` + `window_by_range`)
        Pre-fix, ALL re-ran the paged `_fetch_all_daily` on every single request.

        `fast_only` is the first-paint contract for `get_index_core`: serve bars from
        Tier-2, or from a single intraday fetch, but NEVER pull the daily history to make
        them. `_get_history` is `_fetch_all_daily` — up to five paged calls for 10-14k
        rows — and it is the one thing standing between core and a sub-second answer.
        Returning `[]` is honest and cheap: the full response is already in flight and
        fills the chart in a moment. Mirrors `_get_volatile(fast_only=...)` in
        `stock_overview_service`, which exists for exactly this reason.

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
            _finite_or_none,
            fetch_chart_data,
            resolve_interval,
            window_by_range,
        )

        resolved = resolve_interval(chart_range, interval)
        category = f"chart:{chart_range}:{resolved}"
        persistable = resolved not in INTRADAY_INTERVALS

        def _points(rows: List[Dict]) -> List[ChartDataPointResponse]:
            """Raw bars -> response models, with the finite guards the schema needs.

            A NaN close slips past a bare `> 0` and a NaN/Inf OHLCV serializes as an
            invalid JSON token, which 500s the whole index screen from inside Starlette.
            """
            out = []
            for p in rows:
                if not isinstance(p, dict):
                    continue
                close = _finite_or_none(p.get("close") or p.get("adjClose"))
                if close is None or close <= 0:
                    continue
                out.append(ChartDataPointResponse(
                    date=p.get("date"),
                    open=_finite_or_none(p.get("open")),
                    high=_finite_or_none(p.get("high")),
                    low=_finite_or_none(p.get("low")),
                    close=round(close, 2),
                    volume=_finite_or_none(p.get("volume")),
                ))
            return out

        if persistable:
            db = await asyncio.to_thread(self._tier2_get, symbol, category)
            if isinstance(db, list) and db:
                logger.info("Index chart tier-2 HIT for %s/%s", symbol, category)
                return _points(db)

        if fast_only and resolved not in INTRADAY_INTERVALS:
            # Every remaining path below needs `historical`. Under `fast_only` that pull
            # is exactly what we are here to avoid.
            logger.info(
                "Index core chart skipped for %s/%s — cold section, would need the "
                "daily history", symbol, category,
            )
            return []

        # Settled bars only, BEFORE the slice/aggregate and before `_tier2_put`: the
        # in-progress bar used to be persisted as "today" for 12h (see `_settled_bars`).
        historical = (
            [] if resolved in INTRADAY_INTERVALS
            else _settled_bars(await (
                self._get_history_strict(symbol) if strict else self._get_history(symbol)
            ))
        )

        if resolved in AGGREGATED_INTERVALS and historical:
            bars = _aggregate_prices(historical, resolved)
            if chart_range != "ALL":
                # ALL means the whole series; every other aggregated range is windowed —
                # with the interval's indicator warm-up kept.
                bars = window_by_range(bars, chart_range, resolved)
            if bars:
                await asyncio.to_thread(self._tier2_put, symbol, category, bars)
            return _points(bars)

        if resolved == "daily":
            points = self._extract_chart_data(historical, chart_range)
            if points:
                # `_extract_chart_data` returns response MODELS here (index is the only
                # service that does), so dump them before they reach JSONB.
                await asyncio.to_thread(
                    self._tier2_put, symbol, category, [p.model_dump() for p in points]
                )
            return points

        if resolved not in INTRADAY_INTERVALS:
            # Weekly / monthly / quarterly whose settled history answered EMPTY: an empty
            # chart, as the daily slice of the same history is. Falling through sent them
            # into the intraday leg below, whose strict "empty is a failed read" rule then
            # turned an answered-empty history into a 502 on 5Y / ALL only (fix-pass review
            # round 3, FP-BACKEND-1).
            return []

        # Genuinely intraday (1D/1W): its own short-lived key, never persisted.
        key = f"idx:chart:{symbol}:{chart_range}:{resolved}"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        try:
            raw_chart = await fetch_chart_data(
                self.fmp, _proxy_for(symbol), chart_range, interval
            )
        except Exception as e:
            if strict:
                raise
            logger.warning(
                "Index intraday chart failed for %s (proxy %s) %s: %s: %s",
                symbol, _proxy_for(symbol), chart_range, type(e).__name__, e,
            )
            return []
        points = _points(raw_chart if isinstance(raw_chart, list) else [])
        if strict and not points:
            # `fetch_chart_data` reads intraday leniently (an FMP error body on a 200 is
            # `[]`), and a 1D/1W window with its indicator warm-up always spans earlier
            # sessions, so an empty answer here is a failed read, never "no bars". The
            # chart-alone route must not answer it as an empty 200 (fix-pass review of
            # BE-3, 2026-12-21). Not cached.
            raise FMPUnavailableException(
                f"Index intraday chart for {symbol} (proxy {_proxy_for(symbol)}) "
                f"{chart_range} came back empty"
            )
        if points:
            _cache_set(key, points, _INTRADAY_CHART_TTL)
        return points

    # ── Main entry point ────────────────────────────────────────

    async def get_index_detail(
        self, symbol: str, chart_range: str = "3M", interval: str = None
    ) -> IndexDetailResponse:
        """Cache-aside wrapper (Tier-1 + in-flight dedup) around the build.

        The ASSEMBLED response keeps a SHORT TTL deliberately. Its expensive sections are
        cached individually for 12h, so a rebuild here costs zero FMP calls when they are
        warm — but the level header is part of this payload, and a long assembled TTL is
        what made the old Supabase row serve a day-old level under a live badge.

        This service previously had no in-memory tier at all: every request went to
        Supabase and then re-quoted FMP before it could answer.
        """
        cache_key = self._cache_key(symbol, chart_range, interval)

        cached = _cache_get(cache_key)
        if cached is not None:
            logger.info("Index detail in-memory HIT for %s", cache_key)
            return cached

        # SHIELDED join: a joiner that gives up must not cancel the shared future and take
        # every other waiter down with it.
        if cache_key in _inflight:
            logger.info("Index detail in-flight JOIN for %s", cache_key)
            return await asyncio.shield(_inflight[cache_key])

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[cache_key] = future
        try:
            result = await self._build_index_detail(
                symbol, chart_range=chart_range, interval=interval
            )
            # Never cache a degraded build: with the quote failed every numeric defaults to
            # 0, and pinning that shows "$0.00 (+0.00%)" to every viewer for the whole TTL.
            # `getattr`, not attribute access — a test double has no price to assess.
            price = getattr(result, "current_price", None)
            if price is None or price > 0:
                _cache_set(cache_key, result, _QUOTE_TTL)
            else:
                logger.warning(
                    "Index detail NOT cached for %s — no usable price (degraded build); "
                    "will rebuild on the next request", cache_key,
                )
            if not future.done():
                future.set_result(result)
            return result
        except asyncio.CancelledError:
            # CancelledError is a BaseException, so it skips the handler below and would
            # leave the future unresolved — every joiner would hang for the life of the
            # process. Hand them a normal exception, then honour our own cancellation.
            fail_shared_future(future, RuntimeError("index detail fetch was cancelled"))
            raise
        except Exception as e:
            fail_shared_future(future, e)
            raise
        finally:
            _inflight.pop(cache_key, None)

    async def get_index_chart(
        self, symbol: str, chart_range: str = "3M", interval: Optional[str] = None
    ) -> Dict[str, Any]:
        """`{symbol, prices}` for one range — the chart alone (see
        `etf_service.get_etf_chart`). The SAME builder as the detail's `chart_data`
        (`_get_chart`, which maps the index to its proxy); its points are response models,
        dumped to plain rows here."""
        bars = await self._get_chart(symbol, chart_range, interval, strict=True)
        rows = [b.model_dump() if hasattr(b, "model_dump") else b for b in (bars or [])]
        return {"symbol": symbol, "prices": rows}

    async def get_index_quote(
        self,
        symbol: str,
        chart_range: Optional[str] = None,
        interval: Optional[str] = None,
    ) -> "IndexQuoteResponse":
        """The light slice behind `GET /indices/{symbol}/quote`.

        PROJECTED from the full build rather than assembled from a second, parallel set of
        section builders. Every section is already cached, so the full assembly costs ZERO
        extra FMP calls here, and a second assembly path for the same fields is exactly how
        two code paths drift into disagreeing about one number.
        """
        from app.schemas.index import IndexQuoteResponse

        full = await self.get_index_detail(
            symbol, chart_range=chart_range or "3M", interval=interval
        )
        return IndexQuoteResponse(
            symbol=full.symbol,
            current_price=full.current_price,
            price_change=full.price_change,
            price_change_percent=full.price_change_percent,
            change_known=full.change_known,
            market_status=full.market_status,
            # Bars only when the caller asked for a range — the 30s loop skips them on a
            # daily chart, where nothing below the last candle can have moved.
            chart_data=full.chart_data if chart_range else [],
            key_statistics_groups=full.key_statistics_groups,
        )

    async def get_index_core(
        self,
        symbol: str,
        chart_range: str = "3M",
        interval: Optional[str] = None,
    ) -> "IndexCoreResponse":
        """FIRST PAINT: the header line and, when it is free, the chart.

        Deliberately NOT a projection of the full build — that is what `get_index_quote`
        is, and it is why `/quote` cannot serve first paint: on a cold cache it pays the
        entire assembly. This calls the SAME per-section builders, just two of them, so
        there is still exactly one code path per number and nothing can drift.

        What it must never touch, because each is seconds on a cold symbol:
          * `_get_derived`      — the daily history (`_fetch_all_daily`, 10-14k rows)
          * `_get_constituent_count`, `_get_pe`  — Supabase reads / a 503-row fetch
          * `_build_snapshots`  — the Gemini stories

        Measured motivation: the stock screen's full `/overview` is 7.94s cold on DECK and
        the screen still feels instant, because `/overview/core` answers in 0.32s. Index
        was 5.63s cold with no such split, so the whole screen shimmered — which is the
        TestFlight report this exists to fix.

        No assembled cache of its own: both sections are already cached at their own
        cadence (quote 45s, chart Tier-1/Tier-2 12h) and the assembly is free, so a second
        cache here would only be another thing to invalidate.
        """
        from app.schemas.index import IndexCoreResponse

        profile_meta = _INDEX_PROFILES.get(symbol.upper()) or {}
        index_name = profile_meta.get("name") or symbol.upper()

        quote, chart_data = await asyncio.gather(
            self._get_quote(symbol),
            self._get_chart(symbol, chart_range, interval, fast_only=True),
            return_exceptions=True,
        )
        if isinstance(chart_data, BaseException) or not isinstance(chart_data, list):
            logger.warning(
                "Index core chart failed for %s: %r — serving the header alone",
                symbol, chart_data,
            )
            chart_data = []
        if isinstance(quote, BaseException) or not isinstance(quote, dict):
            quote = {}

        from app.services.chart_helper import _finite_or_none

        def _q(key: str, default: float = 0.0) -> float:
            v = _finite_or_none(quote.get(key))
            return v if v is not None else default

        price = _q("price")
        if price <= 0:
            # A zero-price core would paint "$0.00" under a live badge and, being the
            # FIRST thing on screen, would look authoritative. Refuse instead: the client
            # fetches core with `try?`, so this simply leaves the skeleton up until the
            # full response lands. Same judgement as the degraded-build gate in
            # `get_index_detail`, one step earlier.
            #
            # TYPED, not a bare ValueError: `classify_exception` has no rule for
            # ValueError, so it fell through to `REPORT_GENERATION_FAILED` — a
            # 500-class code that `_UPSTREAM_CODES` excludes, i.e. "we broke"
            # rather than "the upstream has nothing". This is the latter, and the
            # full build one layer out now raises the same exception for the same
            # reason, so the two paths report identically.
            raise FMPUnavailableException(
                f"index core has no usable price for {symbol}"
            )

        change = _q("change")
        # `changePercentage` (singular) is the /stable spelling; `changesPercentage` is
        # the dead /api/v3 one. Reading only the plural is what pinned "+0.00%" on every
        # index for a whole release — keep both, in this order, exactly as the full build.
        change_pct = _finite_or_none(quote.get("changePercentage"))
        if change_pct is None:
            change_pct = _finite_or_none(quote.get("changesPercentage"))
        if change_pct is None:
            prev_close = _q("previousClose")
            if change and prev_close:
                try:
                    change_pct = round((change / prev_close) * 100, 4)
                except (TypeError, ValueError, ZeroDivisionError):
                    change_pct = None
        change_known = change_pct is not None
        if change_pct is None:
            change_pct = 0.0

        return IndexCoreResponse(
            symbol=symbol.upper(),
            index_name=index_name,
            current_price=price,
            price_change=change,
            price_change_percent=change_pct,
            change_known=change_known,
            market_status=_get_market_status(),
            chart_data=chart_data,
        )

    async def _build_index_detail(
        self, symbol: str, chart_range: str = "3M", interval: str = None
    ) -> IndexDetailResponse:
        """Assemble complete index detail data from the per-section caches."""
        # An unrecognised index gets NO profile, not the S&P 500's.
        #
        # This used to fall back to `_INDEX_PROFILES["^GSPC"]`, and `_INDEX_PROFILES` holds only
        # ^GSPC / ^IXIC / ^DJI — so any other symbol (`indices.py` accepts `^[A-Z0-9.\-]{1,12}`)
        # silently served the S&P 500's NAME, description, inception date, constituent count and
        # historical P/E as its own. Cay AI grounds on this payload and then states those as
        # fact about a completely different index. An empty profile degrades to blank fields,
        # which the UI already renders as absent — a gap the user can see, instead of a
        # confident lie they can't.
        profile_meta = _INDEX_PROFILES.get(symbol.upper()) or {}
        if not profile_meta:
            logger.warning(
                "index profile MISSING for %s — serving an unbranded profile rather than the "
                "S&P 500's. Add it to _INDEX_PROFILES if this index is now reachable.",
                symbol,
            )
        index_name = profile_meta.get("name") or symbol

        # ── Step 1: Parallel, per-section cached fetches ──────────
        #
        # Everything except the chart is keyed on the symbol alone — and sector performance
        # on nothing at all, since `get_sector_performance()` takes no symbol and the same
        # global list serves all three indices. These used to be re-fetched once per range
        # pill: 7 quotes, 7 multi-year histories, 7 sector lists and 7 constituent lists.
        #
        # `news_raw` stays `[]`: news comes from `GET /indices/{symbol}/news`. The key still
        # ships (schema default `[]`) because the Swift DTO is non-optional and omitting it
        # fails the whole screen's decode.
        (quote, chart_data, sector_raw, live_constituents, derived, pe_from_sectors,
         pe_basis, session_ohl) = (
            await asyncio.gather(
                self._get_quote(symbol),
                self._get_chart(symbol, chart_range, interval),
                self._get_sector_performance(),
                self._get_constituent_count(
                    symbol, fallback=profile_meta.get("number_of_constituents", 0)
                ),
                self._get_derived(symbol),
                self._get_pe(),
                self._get_pe_basis(),
                # Never raises (this gather has no `return_exceptions=True`).
                self._get_session_ohl(symbol),
            )
        )
        news_raw: List[Dict[str, Any]] = []

        # ── Step 2: Extract quote data ────────────────────────────
        if isinstance(quote, Exception) or not quote:
            logger.error(
                f"Quote data unavailable for {symbol}. "
                f"FMP returned: {type(quote).__name__}={quote}. "
                f"Check that FMP API key is valid and symbol '{symbol}' exists."
            )
        # `x or 0` is NOT a guard against a non-finite value: FMP emits bare NaN /
        # Infinity JSON tokens, `json.loads` parses them, and a NaN is TRUTHY — so it
        # sails through `or 0` and lands in the REQUIRED `current_price` /
        # `price_change` / `price_change_percent` floats. Starlette then renders with
        # `allow_nan=False` and 500s the whole index screen from INSIDE the renderer,
        # where this method's caller cannot catch it. Route every numeric through
        # `_finite_or_none` first, exactly as commodity_service already does.
        from app.services.chart_helper import _finite_or_none

        def _q(key: str, default: float = 0) -> float:
            v = _finite_or_none(quote.get(key))
            return v if v is not None else default

        def _q_opt(key: str) -> Optional[float]:
            """Like `_q` but keeps "absent" distinguishable from a measured zero.

            🔴 The display-only key statistics MUST use this. `PriceService._shape` emits a
            FIXED key set — symbol/name/price/change/changePercentage/previousClose/volume/
            avgVolume/marketCap/exchange (+ optional 52-week band) — and it has **no
            `open`, `dayHigh` or `dayLow`**, because `/stable/quote`, which carried them, is
            a blocked path. So `_q("open")` was not a rare miss: it returned the `0` default
            on EVERY index request, and `_fmt(0.0)` renders `"0.00"`, not `"—"`.
            The card therefore shipped `Open 0.00 / Day High 0.00 / Day Low 0.00` as facts,
            beside a real `current_price` and a live `market_status.status == "open"`.

            `commodity_service._build_commodity_detail` has always had this right — its
            local `_fmt` does `if not v: return "—"`. This is the index twin of that fix,
            and the same defect class as the fabricated BTC 52-week low.
            """
            return _finite_or_none(quote.get(key))

        price = _q("price")
        change = _q("change")
        # The live quote's own print, before any last-close fallback below: only a live
        # print may widen today's Day High / Day Low (backend-assets-1).
        price_is_live = price > 0

        # A failed quote must NOT become "$0.00" under a live "market open" badge.
        #
        # `_get_quote` swallows every failure to `{}` (and `price_service.get_quote`
        # short-circuits to `{}` for any symbol outside the FMP licence), after which
        # each `_q(...)` above defaults to 0 and the response below ships
        # `current_price=0.0, price_change=0.0, price_change_percent=0.0` beside a
        # `market_status` that says "open". Runtime-verified for every `^` symbol —
        # this was the steady state, not a rare failure.
        #
        # `get_index_core` already refuses this (it raises rather than paint $0.00) and
        # `get_index_detail`'s gate already refuses to CACHE a priceless build — but
        # nothing stopped this function RETURNING one. Recover the last settled close,
        # else fail loudly with the typed exception the endpoint maps to
        # `FMP_UNAVAILABLE`, so the user gets a retryable error instead of a fabricated
        # number. Mirrors `commodity_service._build_commodity_detail`.
        #
        # Unlike commodity's twin this awaits `_get_history` rather than peeking at the
        # Tier-1 cache: `_get_derived` can be answered from Tier-2 without ever
        # populating `idx:hist:`, so a cache-only read would raise on a cold process
        # that could have recovered. `_get_history` is Tier-1 cached AND `_inflight`
        # deduped and returns `[]` rather than raising, so the warm path costs a dict
        # lookup and the blocked-symbol path still lands on the raise below.
        if price <= 0:
            historical = await self._get_history(symbol)
            last_close = None
            prev_close_hist = None
            for row in reversed(historical):  # `_fetch_all_daily` is oldest-first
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
                    f"No usable quote or price history for index {symbol}"
                )
            logger.warning(
                "Index %s quote unavailable — falling back to last historical close "
                "%.4f (chart data is still live)", symbol, last_close,
            )
            price = last_close
            if prev_close_hist:
                change = last_close - prev_close_hist
                quote = dict(quote or {})
                quote.setdefault("previousClose", prev_close_hist)

        # FMP `/stable` renamed the daily move to the SINGULAR `changePercentage`;
        # `changesPercentage` is the dead /api/v3 spelling. Reading only the plural made
        # `price_change_percent` 0.0 on EVERY index response — the header badge showed
        # "+0.00%" for the S&P 500 all day, every day. commodity_service, chat_service
        # and the stock quote endpoint all read the singular first; this was the one
        # site that never moved. Compute from change/previousClose as a last resort.
        change_pct = _finite_or_none(quote.get("changePercentage"))
        if change_pct is None:
            change_pct = _finite_or_none(quote.get("changesPercentage"))
        # FMP doesn't return PE for indices — compute from sector benchmarks. ONLY the
        # composite: every screen now names this figure the US market composite and sets
        # it against the composite's own history, so a quote-borne `pe` (the proxy ETF's,
        # were `_shape` ever to carry one) must not slip in under that name.
        pe = pe_from_sectors or 0
        # `eps` was read here and never used. `_shape` has no `eps` key (and `/stable/quote`,
        # which had one, is blocked), so it could only ever be 0 — a dead read of a field
        # that cannot exist. Removed rather than left to look like a live input.
        prev_close = _q_opt("previousClose")
        # `None` is falsy, so the guard below behaves exactly as it did with the 0 default;
        # the difference is only that an absent previous close now renders "—", not "0.00".
        if change_pct is None and change and prev_close:
            try:
                change_pct = round((change / prev_close) * 100, 4)
            except (TypeError, ValueError, ZeroDivisionError):
                change_pct = None
        change_known = change_pct is not None
        change_pct = change_pct if change_pct is not None else 0
        # The proxy's session Open / High / Low (`_get_session_ohl`), merged into a COPY:
        # `_get_quote` hands out its cached dict by reference, shared by every range pill.
        if isinstance(session_ohl, dict) and session_ohl:
            quote = {**(quote or {}), **session_ohl}
        # Display-only rows: absent stays absent so `_fmt` renders "—".
        open_price = _q_opt("open")
        day_high = _q_opt("dayHigh")
        day_low = _q_opt("dayLow")
        # The cached session range lags the live print (completed 5-minute bars, 120 s
        # TTL): widen a KNOWN end to the price, only while both describe today's regular
        # session (`_contain_price_in_day_range`, backend-assets-1). An unknown end stays
        # "—"; a last-close fallback price is not a print of this session and widens nothing.
        if (
            price_is_live and isinstance(session_ohl, dict) and session_ohl
            and (day_high is not None or day_low is not None)
            and _session_range_is_live(f"index {symbol}")
        ):
            widened = _contain_price_in_day_range(price, day_high, day_low)
            if widened != (day_high, day_low):
                logger.info(
                    "index %s: session Day High/Low %s/%s widened to %s/%s to contain the "
                    "live price %s (the cached range lags the newest print)",
                    symbol, day_high, day_low, widened[0], widened[1], price,
                )
            day_high, day_low = widened
        year_high = _q_opt("yearHigh")
        year_low = _q_opt("yearLow")
        volume = _q_opt("volume")
        market_cap = _q("marketCap")

        # ── Step 3: Read the history-derived stats ────────────────
        # All six returns and both moving averages are pure functions of the daily history,
        # so they live in the 12h `derived` section and survive a redeploy without
        # re-pulling it. None of them reads the quote, which is why they are safe to
        # persist while the rows just above (Open / Day High / 52-Week High …) are not.
        avg_50 = derived.get("avg_50")
        avg_200 = derived.get("avg_200")
        # "Avg. Volume (30D)" is the MEASURED mean of the last 30 settled sessions FIRST.
        # The quote's `avgVolume` is the proxy's profile `averageVolume` — the figure the
        # stock screen labels "(3M)" — so it used to fill this row under a 30-day label
        # whenever it was present, i.e. always (index-overview-02). `_derive_from_history`
        # emits 0 for "no volumes", so 0 is unknown, never a measured zero. The upstream
        # figure is only the fallback, and then the row says plain "Avg. Volume", as the
        # ETF screen does, rather than claim a window it does not have.
        avg_volume_30d = _finite_or_none(derived.get("avg_volume_30d"))
        quote_avg_volume = _q_opt("avgVolume")
        if avg_volume_30d is not None and avg_volume_30d > 0:
            avg_volume, avg_volume_label = avg_volume_30d, "Avg. Volume (30D)"
        elif quote_avg_volume is not None and quote_avg_volume > 0:
            avg_volume, avg_volume_label = quote_avg_volume, "Avg. Volume"
        else:
            avg_volume, avg_volume_label = None, "Avg. Volume (30D)"
        ytd_return = derived.get("ytd_return")
        one_month_return = derived.get("one_month_return")
        one_year_return = derived.get("one_year_return")
        three_year_return = derived.get("three_year_return")
        five_year_return = derived.get("five_year_return")
        ten_year_return = derived.get("ten_year_return")

        # Forward P/E: NOT COMPUTED, and it never was.
        #
        # This used to be `pe * 0.85` — a flat 15% haircut on the trailing figure, with no
        # forward-earnings input of any kind. It shipped as a "Fwd P/E" metric pill AND was
        # narrated as "the forward P/E of 17.9x … suggests analysts expect earnings to catch
        # up", which is a fabricated statement about analyst expectations on every index,
        # every day. Forward estimates are the FMP "Analyst Estimates" package, which is not
        # on the Order Form, so there is no honest source — and an unknown number is None,
        # never a number derived from a different number.
        #
        # 0 is the wire sentinel the shipped builds already treat as unknown: iOS renders
        # `forwardPEDisplay` as "—" when `forwardPE <= 0` (IndexDetailModels.swift), and the
        # `{FORWARD_PE}` placeholder in the story resolves to the same "—". So this needs no
        # schema change and no new client build; what it needs is for the SENTENCE that
        # asserted the estimate to go, which it has: `_valuation_story` never mentions a
        # forward multiple.
        forward_pe = 0.0
        earnings_yield = (1 / pe * 100) if pe and pe > 0 else 0

        # Step 4 (build chart data) is gone: `chart_data` arrives from `_get_chart` in
        # step 1, which derives 5Y/ALL from the shared history instead of re-fetching it.
        # The old branch called `fetch_chart_data` for 1D/1W/5Y/ALL, and for ALL that was
        # `_fetch_all_daily` — up to 5 paged calls — on EVERY request.

        # ── Step 5: Build key statistics ──────────────────────────
        key_stats = self._build_key_statistics(
            open_price=open_price,
            prev_close=prev_close,
            day_high=day_high,
            day_low=day_low,
            year_high=year_high,
            year_low=year_low,
            avg_50=avg_50,
            avg_200=avg_200,
            volume=volume,
            avg_volume=avg_volume,
            avg_volume_label=avg_volume_label,
            constituents=live_constituents,
        )

        # ── Step 6: Build performance periods ─────────────────────
        perf_periods = self._build_performance_periods(
            one_month=one_month_return,
            ytd=ytd_return,
            one_year=one_year_return,
            three_year=three_year_return,
            five_year=five_year_return,
            ten_year=ten_year_return,
        )

        # ── Step 7: Build snapshots (AI-enhanced) ─────────────────
        snapshots = await self._build_snapshots(
            symbol=symbol,
            pe=pe,
            forward_pe=forward_pe,
            earnings_yield=earnings_yield,
            pe_basis=pe_basis if isinstance(pe_basis, dict) else {},
            sector_raw=sector_raw if isinstance(sector_raw, list) else [],
            index_name=index_name,
        )

        # ── Step 8: Build profile ─────────────────────────────────
        profile = IndexProfileResponse(
            description=profile_meta.get("description", ""),
            exchange=profile_meta.get("exchange", ""),
            number_of_constituents=live_constituents,
            weighting_methodology=profile_meta.get("weighting_methodology", ""),
            inception_date=profile_meta.get("inception_date", ""),
            index_provider=profile_meta.get("index_provider", ""),
            website=profile_meta.get("website", ""),
        )

        # ── Step 9: Build news ────────────────────────────────────
        news_articles = self._build_news(news_raw if isinstance(news_raw, list) else [])

        # ── Step 10: Build benchmark summary ──────────────────────
        # An index IS the market, so there is no separate benchmark to compare it
        # against. Both fields used to read the SAME per-index constant, which made
        # the Nasdaq screen render "S&P 500 Benchmark 12.2%" — the Nasdaq's own
        # long-run return wearing the S&P's label (the real S&P constant is 10.5).
        # It also silently disabled the verdict badge on EVERY index, because the
        # UI's `abs(avg - benchmark) > threshold` test can never be true when the
        # two sides are the same number.
        #
        # Emit None and let the UI hide the row, exactly as _build_performance_periods
        # already decided for `vs_market_percent` on the same screen. Both sides are
        # Optional (schemas/index.py:141, IndexDetailModels.swift:312), and
        # TickerDetailPerformanceSection gates the whole block on `if let`.
        benchmark = None

        response = IndexDetailResponse(
            symbol=symbol.upper(),
            index_name=index_name,
            current_price=price,
            price_change=change,
            price_change_percent=change_pct,
            change_known=change_known,
            market_status=_get_market_status(),
            chart_data=chart_data,
            key_statistics_groups=key_stats,
            performance_periods=perf_periods,
            snapshots_data=snapshots,
            index_profile=profile,
            benchmark_summary=benchmark,
            news_articles=news_articles,
        )

        # Caching of the ASSEMBLED response (and its degraded-build gate) belongs to
        # `get_index_detail`, which owns the in-flight future. The old Supabase upsert of
        # the whole payload is gone: a 24-hour row carrying `current_price` and every
        # quote-derived key statistic is precisely what made `_refresh_volatile` necessary.
        # Every expensive section is persisted individually now, and not one of them can
        # contain a price.
        return response

    # ── Chart helpers ────────────────────────────────────────────

    def _extract_chart_data(
        self, historical: List[Dict], chart_range: str
    ) -> List[ChartDataPointResponse]:
        """Extract OHLCV data for chart, filtered by range.

        Includes ~320 extra calendar days (~200 trading days) before the
        visible start so the frontend can compute MA(200) and other
        technical indicators during warm-up.  The frontend's
        ``TickerChartView.warmupCount`` hides these extra points from
        the displayed chart.
        """
        if not historical:
            return []

        from app.services.chart_helper import _finite_or_none, daily_range_days

        # The visible window plus the MA(200) warm-up. This map lived here and only here;
        # etf/crypto/commodity each carried a copy WITHOUT the warm-up, which is why their
        # moving averages never drew. One definition now, in chart_helper.
        today = datetime.now(tz=timezone.utc).date()
        cutoff = (today - timedelta(days=daily_range_days(chart_range))).isoformat()

        result = []
        for p in historical:
            if (p.get("date") or "") >= cutoff:
                # A non-finite (Inf) close slips past a bare `close > 0`, and raw
                # open/high/low/volume can carry a NaN/Inf token — either serializes
                # to invalid JSON and 500s the whole index detail. Sanitize all.
                close = _finite_or_none(p.get("close") or p.get("adjClose"))
                if close is not None and close > 0:
                    result.append(ChartDataPointResponse(
                        date=p.get("date"),
                        open=_finite_or_none(p.get("open")),
                        high=_finite_or_none(p.get("high")),
                        low=_finite_or_none(p.get("low")),
                        close=round(close, 2),
                        volume=_finite_or_none(p.get("volume")),
                    ))
        return result

    # ── Key statistics builder ───────────────────────────────────

    def _build_key_statistics(
        self, *, open_price, prev_close, day_high, day_low,
        year_high, year_low, avg_50, avg_200,
        volume, avg_volume, constituents,
        avg_volume_label: str = "Avg. Volume (30D)",
    ) -> List[KeyStatisticsGroupResponse]:
        # Grouped like every other value here and like the profile row two cards lower
        # (`formattedConstituents`: "3,000"); `str()` shipped "3000" (index-overview-08).
        # No count (an unprofiled index's 0, a bool, junk) is "—", never "0".
        n = constituents
        if isinstance(n, float) and math.isfinite(n) and n.is_integer():
            n = int(n)
        constituents_text = (
            f"{n:,}" if isinstance(n, int) and not isinstance(n, bool) and n > 0 else "—"
        )
        return [
            # Column 1: Price & Breadth
            KeyStatisticsGroupResponse(statistics=[
                # "Index" on purpose: the fund tracks the index but may sample it (ONEQ
                # holds fewer names than the Composite's ~3,000). Matches the profile row.
                KeyStatisticItem(label="Index Constituents", value=constituents_text),
                KeyStatisticItem(label="Open", value=_fmt(open_price)),
                KeyStatisticItem(label="Previous Close", value=_fmt(prev_close)),
                KeyStatisticItem(label="Day High", value=_fmt(day_high)),
                KeyStatisticItem(label="Day Low", value=_fmt(day_low)),
            ]),
            # Column 2: Range & Volume
            KeyStatisticsGroupResponse(statistics=[
                KeyStatisticItem(label="52-Week High", value=_fmt(year_high)),
                KeyStatisticItem(label="52-Week Low", value=_fmt(year_low)),
                KeyStatisticItem(label="200-Day Avg", value=_fmt(avg_200)),
                KeyStatisticItem(label="Volume", value=_fmt(volume, 0)),
                KeyStatisticItem(label=avg_volume_label, value=_fmt(avg_volume, 0)),
            ]),
        ]

    # ── Performance periods builder ──────────────────────────────

    def _build_performance_periods(
        self, *, one_month, ytd, one_year, three_year, five_year, ten_year,
    ) -> List[PerformancePeriodResponse]:
        from app.services.chart_helper import _finite_or_none

        periods = []
        for label, val in [
            ("1 Month", one_month),
            ("YTD", ytd),
            ("1 Year", one_year),
            ("3 Years", three_year),
            ("5 Years", five_year),
            ("10 Years", ten_year),
        ]:
            # Skip periods where data isn't available (or isn't a finite number).
            val = _finite_or_none(val)
            if val is None:
                continue
            periods.append(PerformancePeriodResponse(
                label=label,
                # `+ 0.0` collapses the signed zero: a -0.004% month rounds to -0.0, which
                # iOS signs with `>= 0` and prints "+-0.00%" (index-overview-04).
                change_percent=round(val, 2) + 0.0,
                # An index IS the market — there is no separate benchmark return for
                # this window. Echoing the index's own return here made the UI render
                # a bogus "S&P: +X%" line where X was the index's OWN %. Leave unset
                # so the vs-market line is hidden (both sides are Optional).
                vs_market_percent=None,
            ))
        return periods

    # ── Snapshots builder (with Gemini AI) ───────────────────────

    async def _build_snapshots(
        self, *, symbol, pe, forward_pe, earnings_yield, sector_raw, index_name,
        pe_basis: Optional[Dict[str, Any]] = None,
        now: Optional[datetime] = None,
    ) -> IndexSnapshotsDataResponse:
        """Build the three snapshot cards. The valuation sentence is code-owned
        (`_valuation_story`); the model grades only the macro readings.

        `pe_basis` is `_get_pe_basis()`: the sector count behind `pe` and the composite's
        own 10-year average. Absent or partial → the sentence names no count / makes no
        comparison, and `historical_avg_pe_known` is False. `now` (tests) dates the
        snapshot — `_snapshot_generated_date`.
        """
        pe_basis = pe_basis or {}

        # Parse sector performance
        sectors = []
        for item in sector_raw:
            sector_name = item.get("sector", "")
            change = item.get("changesPercentage")
            if change is None:
                change = item.get("changePercentage")
            if isinstance(change, str):
                try:
                    change = float(change.replace("%", ""))
                except (ValueError, TypeError):
                    change = None
            if change is None or not isinstance(change, (int, float)) or not math.isfinite(change):
                # An unreadable move is DROPPED, not published as 0.00% — a fabricated flat
                # sector in a snapshot the story template then narrates.
                continue
            if sector_name:
                sectors.append(SectorPerformanceEntryResponse(
                    sector=sector_name,
                    # `+ 0.0`: no "+-0.0%" chip from a -0.004% sector (index-overview-04).
                    change_percent=round(float(change), 2) + 0.0,
                ))

        # Sort sectors by change (best first)
        sectors.sort(key=lambda s: s.change_percent, reverse=True)

        # No valuation label here any more: it existed only for the model's valuation
        # prompt, and the badge was never on the wire (iOS derives it from `pe_ratio`).

        # ── Generate AI stories (or use templates) ────────────────
        sector_story, macro_story, macro_indicators = await self._generate_ai_stories(
            symbol=symbol,
            index_name=index_name,
            sectors=sectors[:11],       # the rows the card shows, so the counts agree
        )

        # Built per response, never cached with the prose: it reads the live `pe` and the
        # basis.
        pe_history = pe_basis.get("history") or None
        valuation_story = _valuation_story(
            pe=pe, pe_sectors=pe_basis.get("sectors"), pe_history=pe_history,
        )
        historical_avg_pe = _finite_positive((pe_history or {}).get("avg"))

        # The New York date: iOS labels it "ET" (see `_snapshot_generated_date`).
        today_str = _snapshot_generated_date(now)

        return IndexSnapshotsDataResponse(
            valuation=ValuationSnapshotResponse(
                # `pe_known` is the load-bearing field — see the note on the schema. The
                # three floats keep their 0 sentinel for wire compatibility with shipped
                # builds; `pe_known=False` is what tells the client not to believe them.
                pe_known=bool(pe and pe > 0),
                pe_ratio=round(pe, 1) if pe else 0,
                forward_pe=round(forward_pe, 1) if forward_pe else 0,
                earnings_yield=round(earnings_yield, 2) if earnings_yield else 0,
                # The composite's OWN 10-year average, the same on every index. Unknown →
                # the 0 sentinel plus `historical_avg_pe_known=False` (shipped builds decode
                # a plain Double, so it cannot be null).
                historical_avg_pe=round(historical_avg_pe, 1) if historical_avg_pe else 0.0,
                historical_period=_INDEX_PE_HISTORY_PERIOD,
                historical_avg_pe_known=historical_avg_pe is not None,
                story_template=valuation_story,
            ),
            sector_performance=SectorPerformanceSnapshotResponse(
                sectors=sectors[:11],  # Top 11 sectors
                story_template=sector_story,
            ),
            macro_forecast=MacroForecastSnapshotResponse(
                indicators=macro_indicators,
                story_template=macro_story,
            ),
            generated_date=today_str,
            generated_by="Cay AI",
        )

    async def _generate_ai_stories(
        self, *, symbol, index_name, sectors,
    ) -> Tuple[str, str, List[MacroForecastItemResponse]]:
        """Sector and macro stories, WITHOUT ever blocking on the model or the macro source: the
        macro half answers from a cache, or "not available", while a background task writes the
        real one for the next viewer. Nothing here is per index.

        Returns (sector_story, macro_story, macro_indicators).
        """
        return self._build_story_templates(
            sectors=sectors, macro_cached=await self._macro_outlook())

    @staticmethod
    def _build_story_templates(
        *, sectors, macro_cached,
    ) -> Tuple[str, str, List[MacroForecastItemResponse]]:
        """The stories as code assembles them. Pure, no I/O. The breadth verdict is derived per
        response from the sectors beside it: stored, last night's "solid" stood beside this
        morning's "1 of 11"."""
        macro_story, indicators = macro_cached or (_NO_MACRO_STORY, [])
        if not sectors:
            return (_NO_SECTORS_STORY, macro_story, indicators)

        advancing = sum(1 for s in sectors if round(s.change_percent, 2) > 0)
        breadth = "solid" if advancing > 0.65 * len(sectors) else "narrow"
        sector_story = (
            "{TOP_SECTOR} led the way at {TOP_SECTOR_CHANGE}, "
            "while {BOTTOM_SECTOR} lagged at {BOTTOM_SECTOR_CHANGE}. "
            f"{{ADVANCING_COUNT}} of {len(sectors)} sectors finished in the green "
            f"and {{DECLINING_COUNT}} declined — breadth is {breadth}."
        )
        return (sector_story, macro_story, indicators)

    @staticmethod
    def _spawn_story_refresh(key: str, make_coro) -> None:
        """One refresh per story in flight, whichever index or range asked."""
        if key in _ai_refresh_inflight:
            return
        _ai_refresh_inflight.add(key)
        _spawn_background(make_coro(), name=f"index-{key}")

    # ── Macro outlook ──

    async def _macro_outlook(self) -> Tuple[str, List[MacroForecastItemResponse]]:
        """(lead sentence, indicators). ("not available", []) until a real one exists: an
        undated claim about the economy is never shown in its place. An expired row stands in
        while it is rebuilt."""
        cached = _cache_get(_MACRO_OUTLOOK_KEY)
        if cached:
            return cached
        stored = await asyncio.to_thread(self._check_macro_cache, _MACRO_ROW_KEY)
        shown: Tuple[str, List[MacroForecastItemResponse]] = (_NO_MACRO_STORY, [])
        if stored is not None:
            lead, indicators, fresh = stored
            shown = (lead, indicators)
            if fresh:
                _cache_set(_MACRO_OUTLOOK_KEY, shown, _AI_CACHE_TTL_SECONDS)
                return shown
        # SHORT TTL: the refresh below replaces it, and after an outage the next view retries.
        _cache_set(_MACRO_OUTLOOK_KEY, shown, _AI_FALLBACK_TTL_SECONDS)
        self._spawn_story_refresh(
            _MACRO_OUTLOOK_KEY, lambda: self._refresh_macro_outlook(shown))
        return shown

    async def _refresh_macro_outlook(
        self, shown: Tuple[str, List[MacroForecastItemResponse]],
    ) -> None:
        """Background: dated official readings → one signal each → both tiers. No readings = no
        model call. Failures end at WARNING and leave `shown` (an expired row, or "not
        available") up; the next viewer after the hold retries."""
        standing = "the stored card stands" if shown[1] else "shown as not available"
        try:
            readings = await _read_macro_readings()
            if not readings:
                logger.warning(
                    "Index macro outlook: no official reading could be read — %s, next try in "
                    "%d s", standing, _AI_FALLBACK_TTL_SECONDS,
                )
                return
            lines = "\n".join(f"- {group}: {text}" for group, text in readings.items())
            prompt = f"""You are writing the economic outlook card for an investing app. Today is {_snapshot_generated_date()}.
These are the latest official US readings, and the ONLY economic facts you have:
{lines}

For EACH id above return one object:
- "id": exactly as given
- "signal": "positive", "neutral" or "cautious" for US stocks overall, judged from that reading alone

Output ONLY a JSON array:
[{{"id": "...", "signal": "positive|neutral|cautious"}}]"""
            ai_response = await get_gemini_client().generate_text(
                prompt=prompt,
                # Wrapped: IDENTITY_RULE + ADVICE_BOUNDARY (see persona_config).
                system_instruction=neutral_system_instruction(
                    "You grade official economic readings for US stock investors. "
                    "You use only the facts given."
                ),
                model_name=settings.INDEX_AI_MODEL,
                thinking_budget=0,
            )
            finish = ai_response.get("finish_reason")
            indicators = (
                _macro_indicators(ai_response.get("text"), readings)
                if _is_clean_finish(finish) else []
            )
            if not indicators:
                logger.warning(
                    "Index macro outlook answer unusable (finish_reason=%s) — %s, next try in "
                    "%d s", finish, standing, _AI_BAD_ANSWER_HOLD_SECONDS,
                )
                _cache_set(_MACRO_OUTLOOK_KEY, shown, _AI_BAD_ANSWER_HOLD_SECONDS)
                return
            result = (_macro_lead(indicators), indicators)
            _cache_set(_MACRO_OUTLOOK_KEY, result, _AI_CACHE_TTL_SECONDS)
            await asyncio.to_thread(self._upsert_macro_cache, _MACRO_ROW_KEY, *result)
        except Exception as e:
            logger.warning(
                "Index macro outlook refresh failed (%s: %s) — %s",
                type(e).__name__, e, standing,
            )
        finally:
            _ai_refresh_inflight.discard(_MACRO_OUTLOOK_KEY)

    # ── News builder ─────────────────────────────────────────────

    def _build_news(
        self, raw_articles: List[Dict],
    ) -> List[IndexNewsArticleResponse]:
        articles = []
        for item in raw_articles[:10]:
            # FMP's publishedDate is a naive America/New_York wall clock, but this field is
            # a timestamp the client renders, and the News tab now serves a true UTC instant
            # (news_cache_service._sanitize_published_at). Emitting the raw string here made
            # the same article read 4h apart on two screens. These detail builders bypass
            # news_cache_service entirely, so the ingest-level fix does NOT reach them.
            # Keep the `or ""` fallback: the field is REQUIRED and a None 500s the response.
            _raw_pub = item.get("publishedDate") or item.get("published_date") or ""
            _pub_dt = to_utc_instant(_raw_pub)
            published = _pub_dt.isoformat() if _pub_dt is not None else _raw_pub
            articles.append(IndexNewsArticleResponse(
                headline=item.get("title") or item.get("headline") or "",
                source_name=item.get("site") or item.get("source") or "Unknown",
                source_icon=None,
                sentiment="neutral",
                published_at=published,
                thumbnail_url=item.get("image") or item.get("thumbnail_url"),
                related_tickers=[s.strip() for s in (item.get("symbol") or "").split(",") if s.strip()],
                summary_bullets=[],
                article_url=item.get("url") or item.get("article_url"),
            ))
        return articles


# ── Singleton ────────────────────────────────────────────────────

_index_service: Optional[IndexService] = None


def get_index_service() -> IndexService:
    global _index_service
    if _index_service is None:
        _index_service = IndexService()
    return _index_service
