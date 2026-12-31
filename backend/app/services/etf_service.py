"""
ETF Detail Service — aggregates FMP data, computes derived stats,
and generates AI-powered snapshot analysis via Gemini.

Serves the ETFDetailView screen on iOS.
"""

import asyncio
import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from app.integrations.fmp import get_fmp_client, FMPClient, FMPUnavailableException
from app.utils.inflight import fail_shared_future
from app.services.agents.persona_config import neutral_system_instruction
from app.services.benchmark_math import format_since, overlapping_cagrs
from app.config import settings
from app.integrations.gemini import _is_clean_finish, get_gemini_client
from app.schemas.etf import (
    BenchmarkSummaryResponse,
    ETFAssetAllocationResponse,
    ETFConcentrationResponse,
    ETFDetailResponse,
    ETFDividendHistoryResponse,
    ETFDividendPaymentResponse,
    ETFHoldingsRiskResponse,
    ETFIdentityRatingResponse,
    ETFNetYieldResponse,
    ETFNewsArticleResponse,
    ETFProfileResponse,
    ETFSectorWeightResponse,
    ETFStrategyResponse,
    ETFTopHoldingResponse,
    KeyStatisticItem,
    KeyStatisticsGroupResponse,
    MarketStatusResponse,
    PerformancePeriodResponse,
    RelatedTickerResponse,
)
from app.utils.market_hours import ET, market_status_fields, to_utc_instant
from app.services.ticker_report_cache import current_close_cycle_start
from app.services.corporate_actions_service import (
    corporate_actions_source,
    estimated_dividend_amount,
)
from app.services.price_service import price_source

logger = logging.getLogger(__name__)


async def _no_dividend_feed() -> List[Dict]:
    """The per-payment dividend feed is outside the FMP licence (Market Calendar package).

    Stands in for `get_dividend_history` in the fundamentals fan-out so the section keeps
    its five-slot shape without issuing a call the entitlement guard refuses anyway.
    """
    return []

# The ex-dividend derivation window used ONLY for the pay-frequency label. The default
# open window (`corporate_actions_service.window_for_range(None, today)`) is 400 days,
# and `_infer_pay_frequency` refuses to name a cadence from fewer than three agreeing
# gaps — so inside 400 days a semi-annual payer (≤3 dates, ≤2 gaps) and an annual payer
# (≤2 dates) could never be labelled at all. Four years gives an annual payer 4 dates /
# 3 gaps; the 8-date cap in `_infer_pay_frequency` keeps a monthly payer from dragging
# in 48.
_PAY_FREQUENCY_LOOKBACK_DAYS = 4 * 365 + 30


def _pay_frequency_window(today: Optional[str] = None) -> Tuple[str, str]:
    """`(from, to)` ISO dates for the frequency derivation — see the constant above."""
    end = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    begin = datetime.strptime(end, "%Y-%m-%d") - timedelta(days=_PAY_FREQUENCY_LOOKBACK_DAYS)
    return begin.strftime("%Y-%m-%d"), end


# ── Derived dividend history (owner decision 2026-11-14) ─────────────────────────────────
#
# `/dividends` is outside the licence, so the per-payment history is DERIVED from the
# entitled `/dividend-adjusted` vs `/full` series (`corporate_actions_service`). Ex-dates are
# exact (SOXX 5/5 and AAPL 11/11 against the published lists). Amounts are an ESTIMATE —
# measured +0.9% .. +2.7% high on SOXX — so they are printed rounded to the cent with "≈",
# never as an exact figure. Pay dates are not recoverable at all and read "—".

#: Rows the detail card carries; the dedicated endpoint returns the whole window.
_DETAIL_DIVIDEND_ROWS = 20

#: `profile.lastDividend` (the TTM total) is replaced by the derived TTM only when the two
#: disagree by more than this. Measured over 49 ETFs: every agreeing fund sat within ~1%
#: (DIA, whose detection missed 3 of 12 monthly steps, at 6%); SOXX's figure was 2x because
#: FMP never restated it for the 3:1 split of 2026-11-05.
_YIELD_DISAGREEMENT = 0.25
_TTM_DAYS = 365

#: Fewer derived steps than this, with no recognisable cadence, are not shown as payments
#: (see `ETFService._derived_dividend_events`).
_MIN_UNPATTERNED_DIVIDEND_EVENTS = 3

#: Payments ONE year holds per cadence. The derived total sums exactly the newest N inside
#: the trailing 365 days, and fewer than N means "incomplete" — FMP's figure stays. Never a
#: band: an ex-date that drifts a few days earlier puts the SAME period's payment in the
#: window twice (annual 2x, semi-annual 1.5x — review 2026-11-14), and an upper bound of
#: N + 1 accepted that as complete and overrode a CORRECT yield. Fewer than N is the other
#: guard: a partly-detected payer (below the detection floor) must never pull a yield DOWN.
_TTM_PAYMENTS_BY_FREQUENCY: Dict[str, int] = {
    "Monthly": 12,
    "Quarterly": 4,
    "Semi-Annually": 2,
    "Annually": 1,
}


def _iso_day(value: Any) -> Optional[str]:
    """`YYYY-MM-DD` when ``value`` is a real calendar date, else None."""
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        return None


def _format_estimated_amount(amount: Optional[float]) -> str:
    """``"≈$0.11"``, or ``"—"`` when there is no estimate or it rounds below a cent."""
    if amount is None or not math.isfinite(amount):
        return "—"
    cents = round(amount, 2)
    if cents < 0.01:
        return "—"
    return f"≈${cents:,.2f}"


def _derived_dividend_rows(
    events: Any, limit: Optional[int] = None
) -> List[ETFDividendPaymentResponse]:
    """History rows from derived dividend events, newest first, one row per ex-date."""
    seen = set()
    dated = []
    for ev in events or []:
        day = _iso_day(getattr(ev, "date", None))
        if day is None or day in seen:
            continue
        seen.add(day)
        dated.append((day, ev))
    dated.sort(key=lambda pair: pair[0], reverse=True)
    if limit is not None:
        dated = dated[:limit]
    return [
        ETFDividendPaymentResponse(
            dividend_per_share=_format_estimated_amount(estimated_dividend_amount(ev)),
            ex_dividend_date=_format_date_readable(day),
            pay_date="—",
        )
        for day, ev in dated
    ]


def reconcile_dividend_yield(
    symbol: str,
    profile: Dict[str, Any],
    price: Any,
    profile_yield: float,
    profile_known: bool,
    events: Any,
    frequency: str,
    today: Optional[str] = None,
) -> Tuple[float, bool]:
    """``(dividend_yield_pct, known)`` — FMP's figure unless the derived TTM clearly beats it.

    The derived trailing-twelve-month total replaces `profile.lastDividend` only when ALL of:
    FMP reports a positive yield (an FMP zero or unknown is never overridden — ARKK, GLD);
    every payment in the window has an estimate; the payment count matches the cadence
    (`_TTM_PAYMENTS_BY_FREQUENCY`); and the two totals disagree by more than
    `_YIELD_DISAGREEMENT`. Any other case returns FMP's answer unchanged, so the 48 ETFs
    whose figures agree render byte-for-byte as before.
    """
    if not profile_known or profile_yield <= 0:
        return profile_yield, profile_known
    raw = (profile or {}).get("lastDividend")
    if raw is None:
        raw = (profile or {}).get("lastDiv")
    last_div = _finite_num(raw, default=-1.0)
    priced = _finite_num(price, default=-1.0)
    if last_div <= 0 or priced <= 0:
        return profile_yield, profile_known

    end = _iso_day(today) or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    start = (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=_TTM_DAYS)).strftime("%Y-%m-%d")
    in_window: List[Tuple[str, Any]] = []
    seen = set()
    for ev in events or []:
        day = _iso_day(getattr(ev, "date", None))
        if day is None or day in seen or not (start < day <= end):
            continue
        seen.add(day)
        in_window.append((day, ev))
    in_window.sort(key=lambda pair: pair[0], reverse=True)
    expected = _TTM_PAYMENTS_BY_FREQUENCY.get(frequency or "")
    # The newest `expected` payments are ONE year; anything older in the window is the
    # same period counted twice (see the constant). Unknown cadence: sum all, never trusted.
    counted = in_window[:expected] if expected else in_window
    amounts = [estimated_dividend_amount(ev) for _, ev in counted]
    known_amounts = [a for a in amounts if a is not None]
    derived_ttm = sum(known_amounts)
    if derived_ttm <= 0:
        return profile_yield, profile_known

    disagreement = abs(last_div / derived_ttm - 1.0)
    if disagreement <= _YIELD_DISAGREEMENT:
        return profile_yield, profile_known

    complete = (
        expected is not None
        and len(in_window) >= expected
        and len(known_amounts) == len(amounts) == expected
    )
    if not complete:
        logger.warning(
            "etf: %s dividend TTM disagrees — FMP lastDividend %.4f vs derived %.4f "
            "(%d payments, frequency %r); derived set incomplete, keeping FMP's yield",
            symbol, last_div, derived_ttm, len(amounts), frequency,
        )
        return profile_yield, profile_known
    derived_yield = round(derived_ttm / priced * 100, 2)
    logger.warning(
        "etf: %s dividend TTM disagrees — FMP lastDividend %.4f vs derived %.4f "
        "(%d %s payments); using the derived yield %.2f%% instead of %.2f%%",
        symbol, last_div, derived_ttm, len(amounts), frequency, derived_yield, profile_yield,
    )
    return derived_yield, True

# ── Per-section in-memory cache ──────────────────────────────────
#
# This service used ONE key and ONE 5-minute TTL over a payload whose sections range from
# "moves every second" (the quote) to "changes at a corporate action" (expense ratio,
# inception date). Because the key carried range+interval, every range pill was a separate
# cold build that re-fetched the SAME quote, the SAME 1.1 MB daily history and the SAME
# profile / holdings / sector weights / dividends. Measured: ~104 FMP calls and ~10 MB of
# byte-identical history to browse one ETF's 7 range pills, 84% of it duplicated.
#
# Now every section has its own key and a TTL matched to how fast that data really moves,
# and every range-INDEPENDENT section is keyed on the SYMBOL ALONE — which is the whole
# saving, since `chart_data` is the only field the range actually reaches. Same shape as
# commodity_service (migration 149) and index_service.
#
# The TTL travels WITH the entry rather than being supplied by the reader: the writer knows
# the section's volatility, so a reader cannot mismatch it. `_cache_get` still honours an
# explicit ttl argument for the call sites that predate this.

_cache: Dict[str, Tuple] = {}
_CACHE_TTL_SECONDS = 300  # default when a writer declares nothing
_AI_CACHE_TTL_SECONDS = 3600  # 1 hour for AI-generated snapshots
# A template fallback is cheap to regenerate but must not re-call Gemini on every
# request; short enough that a transient quota failure does not pin it for an hour,
# and short enough that it cannot outlive the background refresh that supersedes it.
_AI_FALLBACK_TTL_SECONDS = 300
# 12h, not 1h: the S&P history is daily EOD bars shared by every ETF on the platform, and
# it only changes at a close. At 1h it was re-pulled ~11x a day for no new data.
_SP_HIST_CACHE_TTL = 43_200

# Per-section TTLs, ordered by how fast the underlying data actually moves.
_QUOTE_TTL = 45             # live price + the quote-derived key-stat rows
_RELATED_TTL = 60           # sibling ETF quotes — same data class, less prominent
_INTRADAY_CHART_TTL = 60    # 1D/1W bars; the only genuinely per-range fetch
# 12h is the CEILING; both are also cut at the next settled close (`_cache_get_settled`).
# "Daily EOD bars only change at the close" was the premise and it is false for the LAST
# row — see `_settled_bars` below.
_HISTORY_TTL = 43_200       # 12h — daily EOD bars, close-cycle aligned
_DERIVED_TTL = 43_200       # 12h — performance periods + benchmark + sma_50, same
_FUNDAMENTALS_TTL = 43_200  # 12h — profile, etf-info, holdings, sectors, dividends
# A fundamentals bundle whose holdings AND sector-weightings legs both came back empty:
# both FMP reads swallow every error into [] (fmp.py), so this is as likely a transient
# failure as a fund FMP cannot break down. Kept in memory this long and NEVER persisted,
# so one bad moment cannot blank the ETF screen's Holdings tab (and Portfolio Insights'
# look-through) for 12 h in both tiers.
_FUNDAMENTALS_THIN_TTL = 1_800
# A fundamentals bundle with a leg that RAISED (etf/info re-raises a 429 / timeout / 5xx;
# a profile read can too): a known failure, so it is kept in memory this long and NEVER
# persisted. Persisted, one transient etf/info error pinned the fund as "no info" — the ETF
# screen's blank facts and look-through's "unavailable" — for 12 h in both tiers, on every
# process. Short: the failure is transient, and this is also the retry interval.
_FUNDAMENTALS_FAILED_LEG_TTL = 300
# Look-through only: "no usable composition for this fund right now" (every leg failed, or
# no etf/info and no older row that has it). A process-local backoff, never data: without
# it such a fund re-issued its four FMP calls (or a Supabase read) on every insights load.
_FUND_UNAVAILABLE_MEMO_TTL = 300
# Portfolio Insights look-through: cold fund builds it may start at once, process-wide.
# Each build is 4 FMP calls; an insights load reads up to PORTFOLIO_LOOKTHROUGH_MAX_FUNDS.
_FUND_COMPOSITION_COLD_BUILDS = 2
# Rows `_get_fundamentals` keeps from etf/holdings (a list this long may have been cut).
_FUND_HOLDERS_LIMIT = 20

# Hard cap on live entries — see stock_overview_service for rationale. Eviction
# is least-recently-written; a miss just re-fetches (no correctness impact).
_CACHE_MAX_ENTRIES = 1024


def _cache_get(key: str, ttl: Optional[float] = None) -> Optional[Any]:
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, value, entry_ttl = entry
    # An explicit reader TTL still wins, for the sites that predate per-entry TTLs.
    if time.time() - ts > (entry_ttl if ttl is None else ttl):
        del _cache[key]
        return None
    return value


def _cache_set(key: str, value: Any, ttl: Optional[float] = None) -> None:
    _cache.pop(key, None)
    _cache[key] = (time.time(), value, ttl or _CACHE_TTL_SECONDS)
    if len(_cache) > _CACHE_MAX_ENTRIES:
        for _old in list(_cache.keys())[: len(_cache) - _CACHE_MAX_ENTRIES]:
            _cache.pop(_old, None)


# ── Settled-close alignment for everything derived from the daily history ─────
#
# Twin of the block in `index_service` (same defect, same shape — the two services are
# structurally identical here and drifted apart before). The premise behind the 12h
# history / derived / Tier-2 TTLs — "daily EOD bars only change at the close" — is FALSE
# for the last row: FMP `historical-price-eod/full` includes the CURRENT session's
# partial bar. Live (2026-09-16, ~21:35 ET, after the close): SPY's 1Y chart ended on
# `{2026-09-16, close 759.07, volume 5.9M}` against a 754.05 header — a ~10-minute
# snapshot the first viewer after 09:30 had persisted as "today" for 12h. Every return
# in `performance_periods`, the benchmark and `sma_50` were off by the same intraday
# move for as long. GLD/SLV/PPLT/PALL commodity screens are ETF-backed and share it.
#
#   1. `_settled_bars` drops rows dated after the current close cycle's date
#      (`current_close_cycle_start`, weekday 18:00 ET) before anything is sliced,
#      aggregated, derived or persisted — 18:00 rather than the 16:00 bell so FMP has
#      finalised the bar.
#   2. `_cache_get_settled` / `_tier2_is_fresh` make an entry from the previous cycle a
#      MISS whatever the rolling TTL says; otherwise the fix trades a wrong bar for a
#      MISSING one (a 17:59 pull stays 12h-fresh with the settled bar absent, and a
#      Tier-2 chart rebuilt from it at 18:30 pins the gap for a further 12h).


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


def _et_year(ts: float) -> int:
    """The America/New_York calendar year of an epoch instant (Dec 31 19:00 ET is already
    Jan 1 in UTC, so the year must never be read off UTC)."""
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(ET).year


def _cache_get_settled(key: str, *, same_et_year: bool = False) -> Optional[Any]:
    """`_cache_get`, plus a MISS when the entry predates the current close cycle.

    For the history and derived keys only: their content changes exactly once per
    settled close, so an entry from the previous cycle is stale however young it is.

    `same_et_year` (the `derived` key): also a MISS when the entry was written in an
    earlier ET year. Its YTD tile is computed with the clock at BUILD time, and the close
    cycle has no year in it: a bundle built after Dec 31 18:00 ET is "current" until the
    next weekday 18:00 — all of Jan 1 (a holiday), or through Monday's session when Jan 1
    falls on a weekend — and showed the whole previous year under "YTD" (2026-12-21 deep
    check, the index-overview-03 pattern).
    """
    entry = _cache.get(key)
    if entry is not None and entry[0] < current_close_cycle_start().timestamp():
        _cache.pop(key, None)
        return None
    if (entry is not None and same_et_year
            and _et_year(entry[0]) != _et_year(time.time())):
        _cache.pop(key, None)
        return None
    return _cache_get(key)


# The ET year a `derived` bundle's YTD tile was COMPUTED for (`_get_derived`). The two
# write-time checks above cannot see a build whose YTD read the clock before ET midnight
# on Dec 31 and was written after it; this key can. Missing (a row from before the key
# existed) or any other year → a miss in both tiers.
_DERIVED_YTD_YEAR_KEY = "ytd_et_year"


def _derived_ytd_year(bundle: Any) -> Any:
    """The stored YTD year of a derived bundle, as stored (None when absent or not a dict)."""
    return bundle.get(_DERIVED_YTD_YEAR_KEY) if isinstance(bundle, dict) else None


def _derived_is_for_year(bundle: Any, et_year: int) -> bool:
    """True only for a dict whose stored YTD year is exactly the int `et_year` (a bool, a
    string "2026" or a float never pass — a malformed row is a rebuild, not a hit)."""
    year = _derived_ytd_year(bundle)
    return type(year) is int and year == et_year


# ── Background AI refresh: task ownership + per-symbol dedup ─────────
#
# See the long note in `index_service`. Short version: the ETF "hook" is ONE plain-English
# sentence with a deterministic fallback that is computed BEFORE Gemini is called, and
# awaiting it put a 90s-timeout upstream on the critical path of a screen measured at
# 5.89s cold (SCHD) against 0.14s warm. It now answers with the fallback and fills in
# behind the response, exactly as crypto has always done.
#
# `asyncio.create_task` keeps only a WEAK reference, so the handle has to be held or the
# task can be collected mid-flight; and an exception nobody retrieves is silent until GC.
_background_tasks: set = set()
# Keyed on the SYMBOL: `_inflight` below is keyed on the range, so viewers on different
# range pills of one cold ETF would each spawn their own Gemini call.
_ai_refresh_inflight: set = set()


# The prompt asks for 120 characters; a small overshoot is kept WHOLE (the card wraps). The
# tier-2 read uses the same bound, or it would cut what the refresh kept.
_HOOK_MAX_CHARS = 140


def _hook_from_tier2(payload: Any, symbol: str) -> Optional[str]:
    """The persisted hook, or None if the row is unusable.

    Re-validated rather than trusted: a Tier-2 row is JSON a PREVIOUS deploy wrote, and a
    bad one raising out of the middle of a build 500s the whole ETF screen for the life of
    the row. Drop it loudly and let the caller rebuild.
    """
    if not isinstance(payload, dict):
        return None
    hook = payload.get("hook")
    if not isinstance(hook, str) or not hook.strip():
        logger.warning(
            "ETF ai_hook tier-2 row for %s is unusable (%r) — rebuilding", symbol, hook,
        )
        return None
    return hook[:_HOOK_MAX_CHARS]


def _on_background_done(task) -> None:
    _background_tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning(
            "ETF background task %r failed (hook stays on the template fallback): %s: %s",
            task.get_name(), type(exc).__name__, exc,
        )


def _spawn_background(coro, *, name: str) -> None:
    """Own a fire-and-forget task: strong ref + a loud death."""
    try:
        task = asyncio.create_task(coro, name=name)
    except RuntimeError as e:
        logger.warning("ETF background spawn skipped for %s: %s", name, e)
        coro.close()
        return
    _background_tasks.add(task)
    task.add_done_callback(_on_background_done)


# Thundering-herd guard, keyed on the FULL request shape because the assembled response is
# range-specific. This service had none: N concurrent viewers of a cold SPY each ran the
# entire fan-out. The per-section fetchers dedup through their own keys within one build.
_inflight: Dict[str, asyncio.Future] = {}

# One cold `fundamentals` build per symbol, shared by every reader of that section (the
# ETF screen, chat fund facts, Portfolio Insights look-through). The build runs as its own
# task — never in a caller's frame, so a reader that goes away never fails the others.
_fundamentals_inflight: Dict[str, "asyncio.Task[Dict[str, Any]]"] = {}

# (loop, semaphore) bounding the look-through's cold fund builds, process-wide (see
# `_FUND_COMPOSITION_COLD_BUILDS`). Rebuilt for a new event loop (tests run one per test).
_cold_fund_gate: Optional[Tuple[Any, asyncio.Semaphore]] = None


def _cold_fund_build_gate() -> asyncio.Semaphore:
    global _cold_fund_gate
    loop = asyncio.get_running_loop()
    if _cold_fund_gate is None or _cold_fund_gate[0] is not loop:
        _cold_fund_gate = (loop, asyncio.Semaphore(_FUND_COMPOSITION_COLD_BUILDS))
    return _cold_fund_gate[1]


def _dict_rows(rows: Any) -> List[Dict[str, Any]]:
    return [dict(r) for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _composition_from_bundle(
    symbol: str, bundle: Dict[str, Any], *, fetched_at: Optional[datetime]
) -> Dict[str, Any]:
    """The look-through projection of a `fundamentals` bundle (fresh copies of every row,
    so a reader can never mutate the shared cache entry)."""
    etf_info = bundle.get("etf_info") if isinstance(bundle.get("etf_info"), dict) else {}
    profile = bundle.get("profile") if isinstance(bundle.get("profile"), dict) else {}
    holders = _dict_rows(bundle.get("holders"))
    sectors_list = _dict_rows(etf_info.get("sectorsList"))
    sector_weights = _dict_rows(bundle.get("sector_weights"))
    as_of: Optional[str] = None
    updated = etf_info.get("updatedAt")
    if isinstance(updated, str) and len(updated.strip()) >= 10:
        try:
            as_of = datetime.strptime(updated.strip()[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError:
            as_of = None
    if as_of is None and fetched_at is not None:
        as_of = fetched_at.astimezone(timezone.utc).strftime("%Y-%m-%d")
    name = etf_info.get("name") or profile.get("companyName")
    failed_legs = bundle.get("failed_legs")
    return {
        "symbol": symbol,
        "available": bool(etf_info or holders or sectors_list or sector_weights),
        "name": name if isinstance(name, str) else None,
        "asset_class": etf_info.get("assetClass") if isinstance(etf_info.get("assetClass"), str) else None,
        "sectors_list": sectors_list,
        "sector_weights": sector_weights,
        "holders": holders,
        "holders_complete": 0 < len(holders) < _FUND_HOLDERS_LIMIT,
        "etf_info_present": bool(etf_info),
        # True when the etf/info leg RAISED (a memory-only bundle, `_get_fundamentals`):
        # a missing info is then a passing failure, not "FMP has no info for this fund".
        "etf_info_failed": isinstance(failed_legs, list) and "etf_info" in failed_legs,
        "as_of": as_of,
    }


def _bundle_names_a_fund(bundle: Any) -> bool:
    """A `fundamentals` bundle whose etf/info leg answered with DATA: FMP's ETF package
    knows the symbol as a fund (etf/info answers empty for an operating company)."""
    if not isinstance(bundle, dict):
        return False
    info = bundle.get("etf_info")
    return isinstance(info, dict) and bool(info)


def fund_symbols_in_memory(symbols: Iterable[str]) -> Set[str]:
    """The ``symbols`` this process already holds an ETF `fundamentals` bundle WITH fund
    info for (the shared `etf:fund:{sym}` entry the ETF screen fills, or look-through's own
    `etf:fund_lt:{sym}`). Memory only: no I/O, no FMP call. Never raises (a bad entry is
    skipped). Zero-FMP evidence that a holding stored as "Stock" is a fund."""
    out: Set[str] = set()
    for raw in symbols:
        sym = raw.strip().upper() if isinstance(raw, str) else ""
        if not sym:
            continue
        try:
            if _bundle_names_a_fund(_cache_get(f"etf:fund:{sym}")):
                out.add(sym)
                continue
            mine = _cache_get(f"etf:fund_lt:{sym}")
            if isinstance(mine, dict) and mine.get("etf_info_present") is True:
                out.add(sym)
        except Exception as e:  # noqa: BLE001 — evidence is optional; the caller logs nothing else
            logger.warning("ETF fund evidence (memory) failed for %s: %s: %s",
                           sym, type(e).__name__, e)
    return out


def fund_symbols_from_snapshot_rows(rows: Any) -> Set[str]:
    """The symbols among `etf_snapshot_cache` rows (``symbol, response_json``, category
    ``fundamentals``) whose bundle has fund info. Pure; skips anything malformed. Any age
    counts: a symbol FMP once described as a fund does not stop being one."""
    out: Set[str] = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        sym = row.get("symbol")
        if (isinstance(sym, str) and sym.strip()
                and _bundle_names_a_fund(row.get("response_json"))):
            out.add(sym.strip().upper())
    return out


def _copy_composition(comp: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(comp)
    for k in ("sectors_list", "sector_weights", "holders"):
        out[k] = _dict_rows(comp.get(k))
    return out


def _composition_memory(
    sym: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """``(answer, fallback)`` for look-through from process memory alone (no I/O).

    ``answer`` is final: the shared bundle when it has etf/info, look-through's own entry
    (`etf:fund_lt:`), or — while the unavailable memo holds — what is known (the shared
    bundle's composition, else the clean no-info read the memo kept, else
    ``available: False``). Otherwise ``answer`` is None and
    ``fallback`` is the shared bundle's composition when that bundle LACKS etf/info: a
    failed etf/info leg (kept briefly) or a fund FMP has no info for — an older Tier-2 row
    may still have it, so the caller looks there before settling for the fallback."""
    fallback: Optional[Dict[str, Any]] = None
    shared = _cache_get(f"etf:fund:{sym}")
    if isinstance(shared, dict) and shared:
        comp = _composition_from_bundle(sym, shared, fetched_at=None)
        if comp["etf_info_present"]:
            return comp, None
        fallback = comp
    mine = _cache_get(f"etf:fund_lt:{sym}")
    if isinstance(mine, dict) and mine:
        return _copy_composition(mine), None
    memo = _cache_get(f"etf:fund_na:{sym}")
    if memo is not None:
        if fallback is not None:
            return fallback, None
        if isinstance(memo, dict) and memo:
            # A CLEAN read that had no fund info (`_remember_unavailable`): keep its verdict
            # — "FMP has nothing for it", lasting — for the whole memo window.
            return _copy_composition(memo), None
        return {"symbol": sym, "available": False}, None
    return None, fallback


def _is_clean_no_info_read(comp: Any) -> bool:
    """A composition whose etf/info leg ANSWERED (``etf_info_failed`` exactly False) with
    no fund info: FMP has nothing for the fund — lasting, unlike a leg that raised."""
    return (isinstance(comp, dict) and not comp.get("etf_info_present")
            and comp.get("etf_info_failed") is False)


def _remember_unavailable(sym: str, why: str, comp: Any = None) -> None:
    """Back off for `_FUND_UNAVAILABLE_MEMO_TTL` (look-through only; a memo, never data).

    A clean no-info read (``comp``, `_is_clean_no_info_read`) is kept AS the memo, so the
    window answers that same lasting verdict even when no bundle is cached (every leg
    answered empty and the profile too: the degradation gate keeps nothing). Anything
    else — a failed read, a non-dict bundle — stays the bare marker, which answers the
    passing ``{symbol, available: False}``."""
    value: Any = _copy_composition(comp) if _is_clean_no_info_read(comp) else True
    _cache_set(f"etf:fund_na:{sym}", value, _FUND_UNAVAILABLE_MEMO_TTL)
    logger.info(
        "ETF fund composition for %s unavailable (%s) — not asked again for %ds",
        sym, why, _FUND_UNAVAILABLE_MEMO_TTL,
    )


async def shutdown_fundamentals_builds(timeout: float = 2.0) -> None:
    """Cancel every `fundamentals` build still running and wait (bounded) for it to unwind.

    For the lifespan teardown, BEFORE `close_fmp_client()`: a build runs as its own task
    (`_fundamentals_inflight`), not in a request's frame, so nothing else cancels it, and a
    build still running when the client closes fails its joiners with closed-client errors.
    (Such a build no longer persists anything: a leg that raised is never written to Tier 2.)
    """
    loop = asyncio.get_running_loop()
    tasks = [t for t in list(_fundamentals_inflight.values())
             if not t.done() and t.get_loop() is loop]
    for task in tasks:
        task.cancel()
    if tasks:
        _done, pending = await asyncio.wait(tasks, timeout=timeout)
        if pending:
            logger.warning(
                "ETF fundamentals: %d build(s) still unwinding after %.1fs at shutdown",
                len(pending), timeout,
            )
    logger.info("ETF fundamentals shutdown: cancelled %d build(s)", len(tasks))


# ── Related ETF mappings ─────────────────────────────────────────

_RELATED_ETFS: Dict[str, List[str]] = {
    "SPY": ["VOO", "IVV", "QQQ", "DIA", "IWM", "VTI"],
    "VOO": ["SPY", "IVV", "VTI", "QQQ", "SCHX", "SPLG"],
    "IVV": ["SPY", "VOO", "VTI", "QQQ", "SCHX", "SPLG"],
    "QQQ": ["QQQM", "SPY", "VGT", "XLK", "IWM", "ARKK"],
    "DIA": ["SPY", "VOO", "IWM", "VTI", "SCHD", "VYM"],
    "IWM": ["IJR", "VB", "SCHA", "SPY", "QQQ", "DIA"],
    "VTI": ["ITOT", "SPTM", "SPY", "VOO", "SCHB", "IWV"],
    "ARKK": ["QQQ", "ARKW", "ARKG", "VGT", "XLK", "QQQM"],
    "SCHD": ["VYM", "DVY", "HDV", "DGRO", "VIG", "SDY"],
    "VYM": ["SCHD", "DVY", "HDV", "DGRO", "VIG", "SDY"],
    "XLK": ["VGT", "QQQ", "IGV", "FTEC", "IYW", "SMH"],
    "XLF": ["VFH", "IYF", "KBE", "KRE", "FNCL", "IYG"],
    "XLE": ["VDE", "IYE", "FENY", "OIH", "XOP", "AMLP"],
    "GLD": ["IAU", "SLV", "GLDM", "SGOL", "AAAU", "BAR"],
    "TLT": ["IEF", "SHY", "BND", "AGG", "VGLT", "EDV"],
    "BND": ["AGG", "BNDX", "TLT", "IEF", "SCHZ", "FBND"],
}

_DEFAULT_RELATED = ["SPY", "QQQ", "DIA", "IWM", "VTI", "SCHD"]
#: How many FMP stock-peers the related rail prices (in ONE batched read) before it keeps
#: the first 6 that survive. Small on purpose: a peer outside the screener universe costs
#: one `/stable/profile` read inside `price_service.get_quotes`.
_RELATED_PEER_PREFIX = 10
#: |beta| below this names no volatility label ("Volatility unknown"): 0.0 is how an
#: unknown beta arrives, and a near-zero beta only says the fund ignores the market.
_BETA_LABEL_FLOOR = 0.05


# ── Static ETF reference data (fallback when FMP premium endpoints are unavailable) ──

_ETF_REFERENCE: Dict[str, Dict[str, Any]] = {
    "SPY":  {"expense_ratio": 0.0945, "holdings": 503, "turnover": 2.0, "index": "S&P 500"},
    "VOO":  {"expense_ratio": 0.03,   "holdings": 504, "turnover": 2.4, "index": "S&P 500"},
    "IVV":  {"expense_ratio": 0.03,   "holdings": 503, "turnover": 5.0, "index": "S&P 500"},
    "QQQ":  {"expense_ratio": 0.20,   "holdings": 101, "turnover": 8.4, "index": "Nasdaq-100"},
    "QQQM": {"expense_ratio": 0.15,   "holdings": 101, "turnover": 8.4, "index": "Nasdaq-100"},
    "DIA":  {"expense_ratio": 0.16,   "holdings": 30,  "turnover": 14.0, "index": "Dow Jones Industrial"},
    "IWM":  {"expense_ratio": 0.19,   "holdings": 1974, "turnover": 18.0, "index": "Russell 2000"},
    "VTI":  {"expense_ratio": 0.03,   "holdings": 3636, "turnover": 2.2, "index": "CRSP US Total Market"},
    "ARKK": {"expense_ratio": 0.75,   "holdings": 35,  "turnover": 60.0, "index": "Active (No Index)"},
    "SCHD": {"expense_ratio": 0.06,   "holdings": 104, "turnover": 14.0, "index": "Dow Jones US Dividend 100"},
    "VYM":  {"expense_ratio": 0.06,   "holdings": 462, "turnover": 8.0, "index": "FTSE High Dividend Yield"},
    "XLK":  {"expense_ratio": 0.09,   "holdings": 69,  "turnover": 5.0, "index": "Technology Select Sector"},
    "XLF":  {"expense_ratio": 0.09,   "holdings": 72,  "turnover": 5.0, "index": "Financial Select Sector"},
    "XLE":  {"expense_ratio": 0.09,   "holdings": 23,  "turnover": 5.0, "index": "Energy Select Sector"},
    "GLD":  {"expense_ratio": 0.40,   "holdings": 1,   "turnover": 0.0, "index": "Gold Spot Price"},
    "TLT":  {"expense_ratio": 0.15,   "holdings": 36,  "turnover": 15.0, "index": "ICE US Treasury 20+ Year"},
    "BND":  {"expense_ratio": 0.03,   "holdings": 17400, "turnover": 40.0, "index": "Bloomberg US Aggregate"},
    "AGG":  {"expense_ratio": 0.03,   "holdings": 12200, "turnover": 40.0, "index": "Bloomberg US Aggregate"},
    "VGT":  {"expense_ratio": 0.10,   "holdings": 316, "turnover": 3.0, "index": "MSCI US IMI Info Tech"},
    "SPLG": {"expense_ratio": 0.02,   "holdings": 503, "turnover": 2.0, "index": "S&P 500"},
    "ITOT": {"expense_ratio": 0.03,   "holdings": 3496, "turnover": 4.0, "index": "S&P Total Market"},
    "IJR":  {"expense_ratio": 0.06,   "holdings": 602, "turnover": 16.0, "index": "S&P SmallCap 600"},
    "VB":   {"expense_ratio": 0.05,   "holdings": 1381, "turnover": 11.0, "index": "CRSP US Small Cap"},
    "SMH":  {"expense_ratio": 0.35,   "holdings": 26,  "turnover": 17.0, "index": "MVIS US Listed Semiconductor"},
    "DGRO": {"expense_ratio": 0.08,   "holdings": 407, "turnover": 14.0, "index": "Morningstar US Dividend Growth"},
    "VIG":  {"expense_ratio": 0.06,   "holdings": 315, "turnover": 10.0, "index": "S&P US Dividend Growers"},
}


# ── Helpers ──────────────────────────────────────────────────────


def _index_kind(index_tracked: Any) -> Tuple[Optional[str], Optional[str]]:
    """``("index", name)``, ``("active", None)`` or ``(None, None)`` when unknown.

    FMP sends no index field, so outside `_ETF_REFERENCE` the value is a dash — which means
    "not known", never "actively managed". ARKK's reference value is the text "Active (No Index)".
    """
    text = index_tracked.strip() if isinstance(index_tracked, str) else ""
    if text.lower() in ("", "—", "-", "n/a", "none", "unknown"):
        return None, None
    if text.lower().startswith("active"):
        return "active", None
    return "index", text


#: Size is stated only from words in the fund's or index's own name, or from an index that IS a
#: size by definition. The holdings count said "Large Cap" for every small-cap fund.
_SIZE_TAGS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("Large Cap", re.compile(r"\b(?:large|mega)[- ]?cap\b|\bs&p 500\b")),
    ("Mid Cap", re.compile(r"\bmid[- ]?cap\b")),
    ("Small Cap", re.compile(r"\b(?:small|micro)[- ]?cap\b|\brussell 2000\b")),
)
_INTERNATIONAL_RE = re.compile(
    r"\binternational\b|\bglobal\b(?! x\b)|\bemerging\b|\bex[- ]u\.?s\b|\beafe\b"
)


def _strategy_tags(*, name: Any, asset_class: Any, index_tracked: Any) -> List[str]:
    """At most four facts about the fund; an unknown one is left out, so this may be empty.

    Style words are read from the NAMES only: a description's "net asset value" or "long-term
    growth of capital" is not a Value or a Growth fund.
    """
    kind, index_name = _index_kind(index_tracked)
    words = " ".join(f"{name or ''} {index_name or ''}".lower().split())
    ac = (asset_class or "").lower()
    tags: List[str] = []

    if kind == "index":
        tags.append("Passive")
        if "spot price" not in words:       # a bullion trust follows a price, not an index
            tags.append("Index")
    elif kind == "active":
        tags.append("Active")

    if "bond" in ac or "fixed" in ac:
        tags.append("Bond")
    elif "commodity" in ac or "gold" in ac:
        tags.append("Thematic")
    elif "real estate" in ac or "reit" in ac:
        tags.append("Sector")
    elif "equity" in ac or ac == "":
        sizes = [tag for tag, pattern in _SIZE_TAGS if pattern.search(words)]
        if len(sizes) == 1:                 # "Small/Mid-Cap" is neither
            tags.append(sizes[0])

    if re.search(r"\bdividends?\b", words):
        tags.append("Dividend")
    if re.search(r"(?<!dividend )\bgrowth\b", words):
        tags.append("Growth")
    if re.search(r"\bvalue\b", words):
        tags.append("Value")
    if _INTERNATIONAL_RE.search(words):
        tags.append("International")
    return tags[:4]


def dividend_yield_from_profile(
    profile: Dict[str, Any], price: Any
) -> Tuple[float, bool]:
    """``(dividend_yield_pct, known)`` for an ETF, keeping "unknown" out of "zero".

    THREE distinct states, and the first version of this collapsed two of them:

    * a fund that genuinely distributes nothing -> ``(0.0, True)``. FMP reports
      ``lastDividend == 0`` for these; measured on ARKK, GLD, SLV, USO.
    * a fund we could not price, or whose profile leg failed -> ``(0.0, False)``. iOS
      renders ``—`` and the card says "We couldn't confirm this fund's dividend yield."
    * a real payer -> ``(pct, True)``.

    ⚠️ Two traps, both of which shipped:

    1. ``_finite_num`` returns its DEFAULT (0.0) on failure, never ``None``, so
       ``_finite_num(x) is not None`` is a constant ``True``. The flag collapsed to
       ``price > 0``, and a profile leg that 402'd or timed out published a confident
       "0.00%" beside "This fund doesn't currently pay a dividend" — precisely the
       fabrication the flag was added to prevent.
    2. ``a or b`` folds a GENUINE zero into the missing case:
       ``{"lastDividend": 0}`` -> ``0 or profile.get("lastDiv")`` -> ``None``. The two
       states this docstring calls distinguishable were being merged at the source.

    ⚠️ ``lastDividend`` is the TRAILING-TWELVE-MONTH TOTAL despite the name — AAPL
    reports 1.06, exactly its ``dividendPerShareTTM``. Reading it as one quarterly
    payment would understate the yield fourfold.
    """
    from app.services.chart_helper import _finite_or_none  # noqa: PLC0415

    raw = (profile or {}).get("lastDividend")
    if raw is None:
        raw = (profile or {}).get("lastDiv")
    last_div = _finite_or_none(raw)
    priced = _finite_or_none(price)

    known = last_div is not None and priced is not None and priced > 0
    if known and last_div > 0:
        return round((last_div / priced) * 100, 2), True
    return 0.0, known


def _sma(prices: List[Dict], window: int) -> Optional[float]:
    """Simple moving average of the last `window` closes, or None when there are not
    enough finite closes to fill the window (a young listing must read "—", not a
    number averaged over fewer days than its label claims).

    `prices` is the shared daily history, oldest first; a row's close is `close` or
    `adjClose`, like every other reader of that series in this file.
    """
    closes: List[float] = []
    for row in reversed(prices or []):
        if not isinstance(row, dict):
            continue
        c = row.get("close") or row.get("adjClose")
        if not isinstance(c, (int, float)) or isinstance(c, bool) or not math.isfinite(c) or c <= 0:
            continue
        closes.append(float(c))
        if len(closes) == window:
            return sum(closes) / window
    return None


def _finite_or_none_num(v: Any) -> Optional[float]:
    """Finite float or None — the three-state read `change_known` needs (a coerced 0.0
    cannot tell an unknown change from a flat day)."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _known_text(value: Any) -> str:
    """A non-blank string, stripped, else "" (unknown). Never a stand-in value."""
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _fund_identity(etf_info: Dict[str, Any]) -> Tuple[str, str, str]:
    """``(issuer, asset_class, domicile)`` from etf/info alone, "" where it is silent.

    ONE reader for the detail's profile, the `/profile` endpoint and `/holdings-risk`.
    Each used to fill a gap with a stand-in that reads as a fact: asset class "Equity"
    (and, from it, a 99.5% equities allocation), domicile "United States", and the FUND's
    own name as its issuer — a bond, gold or foreign fund called an American equity fund
    issued by itself, saved for 24 h when the etf/info read had merely failed (2026-12-21
    deep check). Callers display "" as "—"; an empty class makes no allocation.
    """
    issuer = _known_text(etf_info.get("etfCompany")) or _known_text(etf_info.get("companyName"))
    return issuer, _known_text(etf_info.get("assetClass")), _known_text(etf_info.get("domicile"))


def _failed_fund_legs(fund: Any, legs: Iterable[str]) -> List[str]:
    """Which of `legs` RAISED in this fundamentals bundle (`_get_fundamentals` tags them
    in `failed_legs`, and keeps such a bundle in memory only, never in Tier 2)."""
    failed = fund.get("failed_legs") if isinstance(fund, dict) else None
    if not isinstance(failed, list):
        return []
    return [leg for leg in legs if leg in failed]


def _no_asset_allocation(total_assets: Any) -> ETFAssetAllocationResponse:
    """The allocation of a fund whose asset class is unknown: every bucket 0.0 (the wire
    keeps its non-optional Doubles; the app draws an empty bar with no legend)."""
    return ETFAssetAllocationResponse(
        equities=0.0, bonds=0.0, crypto=0.0, commodities=0.0, cash=0.0,
        total_assets=_fmt(total_assets),
    )


def _finite_num(v: Any, default: float = 0.0) -> float:
    """Coerce to a finite float, or ``default``.

    FMP weight / price / change fields are forwarded straight into REQUIRED
    response floats (``weight``/``price``/``change_percent``) that have no Pydantic
    finiteness guard. ``float("NaN")`` / ``float("inf")`` SUCCEED (the string
    ``try`` only catches ValueError/TypeError), so a malformed holdings row could
    put a non-finite into the response — Starlette renders with ``allow_nan=False``
    and would raise, 500-ing the ENTIRE ETF detail (blanking valid price/chart/
    profile). Reject non-finite here, mirroring ``chart_helper._finite_or_none``.
    """
    try:
        f = float(v)
    except (ValueError, TypeError):
        return default
    return f if math.isfinite(f) else default


def _fmt(value: Optional[float], decimals: int = 2, prefix: str = "$") -> str:
    """Format a number with commas and N decimal places.

    Its three callers (Total Assets, Avg. Volume, the allocation header) are sizes, so an
    unknown, zero, negative or non-finite value is "—", never "0.00": a fund's assets or its
    average volume are never genuinely zero, and `_finite_num` folds an unknown into 0.0.
    The prefix stays on a value below $1M too — it used to be dropped there, so a $500K
    fund read "500,000.00" (2026-12-21 deep check)."""
    value = _finite_or_none_num(value)
    if value is None or value <= 0:
        return "—"
    if abs(value) >= 1_000_000_000_000:
        return f"{prefix}{value / 1_000_000_000_000:.1f}T"
    if abs(value) >= 1_000_000_000:
        return f"{prefix}{value / 1_000_000_000:.1f}B"
    if abs(value) >= 1_000_000:
        return f"{prefix}{value / 1_000_000:.1f}M"
    return f"{prefix}{value:,.{decimals}f}"


def _fmt_dollar(value: Optional[float], decimals: int = 2) -> str:
    """Format as dollar amount; an unknown, zero, negative or non-finite price is "—".

    `price_service._shape` OMITS the 52-week band when it is unknown, and the old
    `_finite_num` read turned the missing key into 0.0 — "52W High $0.00" beside a real
    price (2026-12-21 deep check). No price this formats is ever genuinely $0."""
    value = _finite_or_none_num(value)
    if value is None or value <= 0:
        return "—"
    return f"${value:,.{decimals}f}"


def _pct(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}%"


def _compute_return(prices: List[Dict], days_back: int) -> Optional[float]:
    """Compute % return over the last N trading days."""
    if not prices or len(prices) < 2:
        return None
    # Not enough history to cover the requested window: return None so the caller
    # OMITS this period rather than mislabeling a shorter (e.g. since-inception)
    # return under a "3Y"/"5Y"/"10Y" label (a young ETF would otherwise show its
    # full-history return identically for 3Y/5Y/10Y). Genuine since-inception CAGR
    # uses _build_benchmark_summary, not this fallback.
    if len(prices) <= days_back:
        return None
    # Finite-guard both ends: a NaN/Inf close is truthy and slips past
    # `not start`/`start == 0`, producing a NaN change_percent that serializes to an
    # invalid-JSON `NaN` token and crashes the iOS decode of the whole ETF detail
    # screen (change_percent is a non-optional Double on iOS). Matches index/commodity.
    from app.services.chart_helper import _finite_or_none
    start = _finite_or_none(prices[-(days_back + 1)].get("close") or prices[-(days_back + 1)].get("adjClose"))
    end = _finite_or_none(prices[-1].get("close") or prices[-1].get("adjClose"))

    if not start or not end or start == 0:
        return None
    return ((end - start) / start) * 100


def _compute_ytd_return(prices: List[Dict], now: Optional[datetime] = None) -> Optional[float]:
    """YTD from the previous year's last close — the one shared definition
    (`chart_helper.ytd_return`); this used to be one of five copies that baselined on the
    FIRST close of the (UTC) year instead."""
    from app.services.chart_helper import ytd_return

    return ytd_return(prices, now)


#: How far (calendar days) the S&P's observation may sit before an edge of the ETF's
#: window and still describe that date: a holiday or a short gap in the SPY series. A
#: wider miss means the two windows differ, and the S&P side is refused (None).
_SP_WINDOW_TOLERANCE_DAYS = 5


def _dated_closes(rows: Any) -> Tuple[List[Any], List[float]]:
    """``(dates, closes)`` sorted by date: every row with a parseable date and a finite,
    positive close (`close`, else `adjClose`); for a duplicated date the LAST row wins,
    as in `benchmark_math._observation_before`. Built once per series so each window
    edge is a bisect, not a scan of a multi-thousand-row history."""
    from app.services.chart_helper import _row_day

    by_day: Dict[Any, float] = {}
    for row in rows or []:
        d = _row_day(row)
        if d is None:
            continue
        raw = row.get("close") if row.get("close") is not None else row.get("adjClose")
        c = _finite_or_none_num(raw)
        if c is None or c <= 0:
            continue
        by_day[d] = c
    dates = sorted(by_day)
    return dates, [by_day[d] for d in dates]


def _close_on_or_before(index: Tuple[List[Any], List[float]], day: Any) -> Optional[Tuple[float, Any]]:
    """``(close, date)`` of the latest indexed row dated on or before `day`, else None."""
    import bisect

    dates, closes = index
    i = bisect.bisect_right(dates, day) - 1
    return (closes[i], dates[i]) if i >= 0 else None


def _sp_between(
    spy_index: Tuple[List[Any], List[float]], start_day: Any, end_day: Any
) -> Optional[float]:
    """The S&P's % move from its last close on or before `start_day` to its last close on
    or before `end_day`, or None when SPY has no close within the tolerance of either date
    (the window would not be the ETF's)."""
    if start_day is None or end_day is None or start_day >= end_day:
        return None
    start = _close_on_or_before(spy_index, start_day)
    end = _close_on_or_before(spy_index, end_day)
    if start is None or end is None or start[1] >= end[1]:
        return None
    if ((start_day - start[1]).days > _SP_WINDOW_TOLERANCE_DAYS
            or (end_day - end[1]).days > _SP_WINDOW_TOLERANCE_DAYS):
        return None
    return ((end[0] - start[0]) / start[0]) * 100


def _sp_return_on_window(
    etf_hist: List[Dict], spy_index: Tuple[List[Any], List[float]], days_back: int
) -> Optional[float]:
    """The S&P's return over the SAME dates `_compute_return(etf_hist, days_back)` measures:
    from the date of the ETF's row `days_back` sessions back to the date of its last row.

    Indexing SPY by its own position instead compared different windows whenever the
    ETF's rows had a hole or ended early (2026-12-21 deep check, stock-performance-02)."""
    from app.services.chart_helper import _row_day

    if not etf_hist or len(etf_hist) <= days_back:
        return None
    return _sp_between(
        spy_index, _row_day(etf_hist[-(days_back + 1)]), _row_day(etf_hist[-1])
    )


def _sp_ytd_on_window(
    etf_hist: List[Dict], spy_hist: List[Dict],
    spy_index: Tuple[List[Any], List[float]], now: Optional[datetime] = None,
) -> Optional[float]:
    """The S&P's YTD ending on the ETF's own last session: `ytd_return` over SPY's rows up
    to that date, refused (None) when SPY has no close within the tolerance of it. The
    end is the row `ytd_return` reads on the ETF's side — its latest dated row up to
    today (ET) — so a listing that stopped pricing in June compares Jan→Jun with Jan→Jun,
    never with Jan→Dec."""
    from app.services.chart_helper import _row_day

    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    today = now.astimezone(ET).date()
    end_day = None
    for row in etf_hist or []:
        d = _row_day(row)
        if d is not None and d <= today and (end_day is None or d > end_day):
            end_day = d
    if end_day is None:
        return None
    last = _close_on_or_before(spy_index, end_day)
    if last is None or (end_day - last[1]).days > _SP_WINDOW_TOLERANCE_DAYS:
        return None
    spy_cut = [
        r for r in (spy_hist or [])
        if (d := _row_day(r)) is not None and d <= end_day
    ]
    return _compute_ytd_return(spy_cut, now)


def _revalidate_rows(model, rows: Any, symbol: str, label: str) -> List[Any]:
    """Rebuild response models from a Tier-2 payload, dropping anything that no longer fits.

    A persisted row is JSON that a PREVIOUS deploy's schema wrote, so it can be missing a
    field this one requires. `Model(**row)` would then raise a ValidationError out of the
    middle of the build and 500 the whole screen — for up to 12 hours, for every viewer of
    that symbol, with no way to self-heal short of the TTL expiring.

    Drop the bad rows and log loudly instead. An empty Performance card is a visible,
    recoverable degradation; a 500 is not. (Related trap, from an earlier pass: an additive
    field with a DEFAULT is worse still — it laundered stale rows into a confident wrong
    value. Always ask what a cached row lacking the new key deserializes into.)
    """
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            out.append(model(**row))
        except Exception as e:
            logger.warning(
                "ETF tier-2 %s row for %s failed revalidation (stale schema?): %s: %s",
                label, symbol, type(e).__name__, e,
            )
    return out


def _get_market_status() -> MarketStatusResponse:
    """Current session, delegated to the one holiday/half-day-aware implementation.

    This used to be a local copy of weekday+hour arithmetic — one of three — and it
    knew nothing about market holidays or the 13:00 ET half-days, so it reported
    "open" at 11:00 on Thanksgiving and until 16:00 the Friday after. `market_hours`
    owns the calendar (and `home_dashboard_service` already delegated to it).
    """
    return MarketStatusResponse(**market_status_fields())
def _format_date_readable(date_str: str) -> str:
    """Convert YYYY-MM-DD to human-readable format like 'Dec 20, 2025'."""
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        return dt.strftime("%b %d, %Y")
    except (ValueError, TypeError):
        return date_str or "—"


# ── Main service ─────────────────────────────────────────────────




class ETFService:
    """Aggregates FMP data + Gemini AI for the ETF Detail screen."""

    def __init__(self):
        self.fmp: FMPClient = get_fmp_client()
        from app.database import get_supabase
        self.supabase = get_supabase()

    # ── Supabase cache-aside helpers ─────────────────────────────

    @staticmethod
    def _cache_key(symbol: str, chart_range: str, interval: Optional[str]) -> str:
        """Identity of one ETF detail payload: symbol AND the chart shape it was
        built for. See the comment at the cache check in `get_etf_detail`."""
        return f"{symbol.upper()}_{chart_range}_{interval or 'default'}"

    # ── Tier 2 (Supabase `etf_snapshot_cache`) ────────────────────
    #
    # The table already exists with UNIQUE(symbol, category) (migration 034) and already
    # serves the three side-endpoints, so the decomposition needs NO new migration — only
    # new category strings: `fundamentals`, `derived`, and `chart:{range}:{interval}`.
    #
    # Only sections that CANNOT contain a live price are persisted. That is what removes
    # the whole class of bug `_refresh_volatile` existed to patch: the monolith froze
    # `current_price` into a 24-hour row, so a cache hit served a day-old price and the
    # quote-derived key stats alongside it. Here the quote and the related quotes are
    # Tier-1 only, so a Tier-2 hit still renders a price fetched seconds ago.
    #
    # `get_supabase()` is imported inside rather than read off `self`: the tests build this
    # service with `__new__`, so `__init__` never runs and `self.supabase` would not exist.

    _TIER2_TTL_HOURS = 12

    @staticmethod
    def _tier2_get(symbol: str, category: str) -> Optional[Any]:
        """Read one cached section, or None. Never raises.

        Accepts a list OR a dict payload — `chart` persists a list of bars, and the older
        `_check_snapshot_cache` rejects anything that is not a dict.
        """
        try:
            from app.database import get_supabase

            row = (
                get_supabase()
                .table("etf_snapshot_cache")
                .select("response_json, cached_at")
                .eq("symbol", symbol)
                .eq("category", category)
                .limit(1)
                .execute()
            )
            if not row.data:
                return None
            entry = row.data[0]
            cached_at = datetime.fromisoformat(
                (entry.get("cached_at") or "").replace("Z", "+00:00")
            )
            if not ETFService._tier2_is_fresh(category, cached_at):
                return None
            return entry.get("response_json")
        except Exception as e:
            logger.warning(
                "ETF tier-2 read failed for %s/%s: %s: %s",
                symbol, category, type(e).__name__, e,
            )
            return None

    @staticmethod
    def _tier2_get_aged(
        symbol: str, category: str, max_age_hours: float
    ) -> Optional[Tuple[Any, datetime]]:
        """``(payload, cached_at)`` for a row at most ``max_age_hours`` old, else None.

        For Portfolio Insights look-through only, which accepts an older `fundamentals`
        row than the ETF screen does. Never raises (a failed read is a miss, logged)."""
        try:
            from app.database import get_supabase

            row = (
                get_supabase()
                .table("etf_snapshot_cache")
                .select("response_json, cached_at")
                .eq("symbol", symbol)
                .eq("category", category)
                .limit(1)
                .execute()
            )
            if not row.data:
                return None
            entry = row.data[0]
            cached_at = datetime.fromisoformat(
                (entry.get("cached_at") or "").replace("Z", "+00:00")
            )
            if cached_at.tzinfo is None:
                cached_at = cached_at.replace(tzinfo=timezone.utc)
            age = datetime.now(timezone.utc) - cached_at
            if age > timedelta(hours=max_age_hours) or age < -timedelta(minutes=5):
                return None
            return entry.get("response_json"), cached_at
        except Exception as e:
            logger.warning(
                "ETF tier-2 aged read failed for %s/%s: %s: %s",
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

        `derived` must also have been written in the CURRENT ET year: its YTD tile is
        computed at build time, and a row built after Dec 31 18:00 ET stayed close-cycle
        fresh through Jan 1 (through Monday when Jan 1 is a weekend) showing the whole
        previous year as "YTD" (see `_cache_get_settled`).
        """
        now = now or datetime.now(timezone.utc)
        if category == "derived" or category.startswith("chart:"):
            if cached_at < current_close_cycle_start(now):
                return False
            if category == "derived":
                at = cached_at if cached_at.tzinfo else cached_at.replace(tzinfo=timezone.utc)
                ref = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
                return at.astimezone(ET).year == ref.astimezone(ET).year
            return True
        return now - cached_at <= timedelta(hours=ETFService._TIER2_TTL_HOURS)

    @staticmethod
    def _tier2_put(symbol: str, category: str, payload: Any) -> None:
        """Persist one section. Best-effort; a failure only costs a rebuild."""
        try:
            from app.database import get_supabase

            get_supabase().table("etf_snapshot_cache").upsert(
                {
                    "symbol": symbol,
                    "category": category,
                    "response_json": payload,
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="symbol,category",
            ).execute()
        except Exception as e:
            logger.warning(
                "ETF tier-2 write failed for %s/%s: %s: %s",
                symbol, category, type(e).__name__, e,
            )

    # ── Per-section fetchers ──────────────────────────────────────
    #
    # Every one of these except `_get_chart` is keyed on the SYMBOL ALONE, deliberately:
    # none of them depends on the chart range. That is the entire saving — the quote, the
    # 1.1 MB history and the five fundamentals calls used to be re-issued once per pill.

    async def _get_quote(self, symbol: str) -> Dict[str, Any]:
        """Live quote. Range-independent, so every range pill shares one fetch."""
        key = f"etf:quote:{symbol}"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        try:
            quote = await price_source(self).get_quote(symbol)
        except Exception as e:
            logger.warning(
                "ETF quote fetch failed for %s: %s: %s", symbol, type(e).__name__, e
            )
            return {}
        if not isinstance(quote, dict) or not quote:
            return {}
        # Only a usable quote is cached — caching {} would pin a blank price header for
        # the whole TTL.
        _cache_set(key, quote, _QUOTE_TTL)
        return quote

    async def _get_fundamentals(self, symbol: str) -> Dict[str, Any]:
        """Profile + etf-info + holders + sector weights + dividends, as one 12h section.

        Five FMP calls that change at a corporate action, not at a tick, and that the old
        code re-issued on every range pill. Persisted, because none of them carries a live
        price — the `profile` payload does, so it is stored as an explicit PROJECTION of
        the fields this service actually reads rather than raw.

        `dividends` is stored as an EMPTY list: `/stable/dividends` is the "Market Calendar"
        package, which is not on the Order Form, so the call was refused by the entitlement
        pre-flight on every cold build and logged a WARNING for a permanent condition (one per
        symbol per 12 h). Ex-dividend DATES still come from the entitled price history — see
        `get_dividends`. The slot is kept so the section's shape (and Tier-2 rows written
        before 2026-09-11) stay valid.
        """
        key = f"etf:fund:{symbol}"
        cached = _cache_get(key)
        if cached is not None:
            return cached

        # One cold build per symbol: a concurrent reader (the ETF screen, chat fund facts,
        # look-through) joins it instead of issuing the same four FMP calls again. The
        # build runs as its own task, so a reader that goes away never fails the others.
        loop = asyncio.get_running_loop()
        running = _fundamentals_inflight.get(symbol)
        if running is not None and not running.done() and running.get_loop() is loop:
            return await asyncio.shield(running)

        async def _build() -> Dict[str, Any]:
            db = await asyncio.to_thread(self._tier2_get, symbol, "fundamentals")
            if isinstance(db, dict) and db:
                logger.info("ETF fundamentals tier-2 HIT for %s", symbol)
                _cache_set(key, db, _FUNDAMENTALS_TTL)
                return db

            results = await asyncio.gather(
                self.fmp.get_company_profile(symbol),
                self.fmp.get_etf_info(symbol),
                self.fmp.get_etf_holders(symbol, limit=_FUND_HOLDERS_LIMIT),
                self.fmp.get_etf_sector_weightings(symbol),
                _no_dividend_feed(),
                return_exceptions=True,
            )
            names = ("profile", "etf_info", "holders", "sector_weights", "dividends")
            # BaseException, not Exception: a leg CANCELLED under us (e.g. the FMP client
            # closing its in-flight leaders) comes back from gather as a CancelledError
            # instance, which is not an Exception — and was stored as the leg's VALUE.
            for name, r in zip(names, results):
                if isinstance(r, BaseException):
                    logger.error(
                        "ETF %s fetch failed for %s: %s: %s",
                        name, symbol, type(r).__name__, r,
                    )
            # The legs that RAISED. Not the dividend slot: a no-op (see the docstring).
            failed_legs = [
                name for name, r in zip(names[:4], results[:4])
                if isinstance(r, BaseException)
            ]

            def _ok(i, default):
                r = results[i]
                return default if isinstance(r, BaseException) or r is None else r

            profile = _ok(0, {})
            bundle: Dict[str, Any] = {
                # A PROJECTION, not the raw profile: `get_company_profile` returns `price` and
                # `changes`, and persisting those for 12h is exactly the stale-price bug this
                # design refuses to have. Only the price-free fields this service reads.
                "profile": {
                    k: profile.get(k)
                    for k in (
                        "companyName", "beta", "averageVolume", "lastDividend", "lastDiv",
                        "website", "description", "ipoDate", "marketCap",
                    )
                } if isinstance(profile, dict) else {},
                "etf_info": _ok(1, {}),
                "holders": _ok(2, []),
                "sector_weights": _ok(3, []),
                "dividends": _ok(4, []),
            }
            # Which legs RAISED, on the bundle itself, so a reader can tell "etf/info failed"
            # (passing) from "etf/info answered empty" (a fund FMP has no info for: lasting)
            # — both leave `etf_info` = {}. Set BEFORE the gate below, and only when a leg
            # failed: such a bundle is never persisted (the gate and the failed-leg branch
            # both return before `_tier2_put`), so no Tier-2 row ever carries the key.
            if failed_legs:
                bundle["failed_legs"] = list(failed_legs)

            # Degradation gate: a bundle where every call failed would pin an empty Holdings
            # tab, a blank expense ratio and a dashed dividend row for 12 hours.
            #
            # ⚠️ Test the VALUES, not the container. `bundle["profile"]` is a projection over
            # nine FIXED keys, so an empty upstream profile still yields
            # `{"companyName": None, "beta": None, ...}` — a nine-key dict, which is TRUTHY.
            # That made this gate dead code: `any([...])` was always True, so an
            # every-call-failed bundle was cached for 12h in memory AND upserted to Supabase,
            # exactly the outcome the gate exists to prevent.
            _profile_has_data = any(
                v is not None for v in (bundle["profile"] or {}).values()
            )
            if not any([bundle["etf_info"], bundle["holders"], _profile_has_data]):
                logger.warning(
                    "ETF fundamentals NOT cached for %s — every upstream call failed; "
                    "will rebuild on the next request", symbol,
                )
                return bundle

            # A leg RAISED (a 429, timeout or 5xx on etf/info — the holdings and sector
            # reads fold theirs into [] — or on the profile): the bundle is part-failure.
            # Memory only, for `_FUNDAMENTALS_FAILED_LEG_TTL`, never persisted — so the last
            # good Tier-2 row survives (look-through may still read it) and the next build,
            # minutes later, can succeed.
            if failed_legs:
                logger.warning(
                    "ETF fundamentals for %s: the %s leg(s) FAILED — kept %ds in memory "
                    "only, not persisted", symbol, ", ".join(failed_legs),
                    _FUNDAMENTALS_FAILED_LEG_TTL,
                )
                _cache_set(key, bundle, _FUNDAMENTALS_FAILED_LEG_TTL)
                return bundle

            # Holdings AND sector weightings both empty: either leg may have failed silently
            # (both FMP reads fold every error into []). Memory only, for
            # `_FUNDAMENTALS_THIN_TTL`, never persisted — and loud, so it is diagnosable.
            if not bundle["holders"] and not bundle["sector_weights"]:
                logger.warning(
                    "ETF fundamentals for %s came back with NO holdings and NO sector "
                    "weightings — kept %ds in memory only, not persisted", symbol,
                    _FUNDAMENTALS_THIN_TTL,
                )
                _cache_set(key, bundle, _FUNDAMENTALS_THIN_TTL)
                return bundle

            _cache_set(key, bundle, _FUNDAMENTALS_TTL)
            await asyncio.to_thread(self._tier2_put, symbol, "fundamentals", bundle)
            return bundle

        task = loop.create_task(_build(), name=f"etf-fundamentals:{symbol}")
        _fundamentals_inflight[symbol] = task

        def _settled(t: "asyncio.Task[Dict[str, Any]]") -> None:
            if _fundamentals_inflight.get(symbol) is t:
                _fundamentals_inflight.pop(symbol, None)
            if t.cancelled():
                return
            err = t.exception()
            if err is not None:
                # `_build`'s legs never raise (gather + return_exceptions; the Tier-2
                # helpers catch), so this is a bug: keep its stack.
                logger.warning(
                    "ETF fundamentals build failed for %s: %s: %s",
                    symbol, type(err).__name__, err, exc_info=err,
                )

        task.add_done_callback(_settled)
        return await asyncio.shield(task)

    async def _get_history(self, symbol: str) -> List[Dict]:
        """FULL daily history, oldest-first. Range-independent and 12h-cached.

        `_fetch_all_daily` rather than a single `from_date="1900-01-01"` call: FMP caps a
        response at 5,000 rows, so the old one-shot fetch silently TRUNCATED any ETF with
        more than ~19.8 years of history — SPY starts in 1993. Every daily-or-coarser
        chart is now derived from this one list, so a truncated tail would show up as a
        short ALL range and a wrong since-inception CAGR.

        Deliberately Tier-1 only: ~1 MB per symbol, and reading that back out of Supabase
        is slower than the FMP call it would replace.

        A failed fetch is `[]` here (the screen degrades section by section); the paged
        chart history calls `_get_history_strict`, which raises instead — an empty list
        must never read there as "this ETF has no older bars".
        """
        try:
            return await self._get_history_strict(symbol)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(
                "ETF history fetch failed for %s: %s: %s", symbol, type(e).__name__, e
            )
            return []

    async def _get_history_strict(self, symbol: str) -> List[Dict]:
        """`_get_history` without the swallow: the same cache and the same shared
        fetch, but a failure RAISES (an empty-but-answered history is still `[]`)."""
        key = f"etf:hist:{symbol}"
        # Close-cycle aligned: the list is served RAW (its last row may be today's
        # in-progress bar, which the price-recovery fallback in `_build_etf_detail`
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
            historical = await _fetch_all_daily(self.fmp, symbol)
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
            fail_shared_future(fut, RuntimeError("ETF history fetch was cancelled"))
            raise
        except Exception as e:
            fail_shared_future(fut, e)
            raise
        finally:
            _inflight.pop(key, None)

    async def _get_spy_history(self) -> List[Dict]:
        """The S&P 500 benchmark series, shared by every ETF on the platform.

        Delegates to `_get_history("SPY")` rather than keeping a second body: both want
        SPY's full daily series, and two functions writing the same key is how one of them
        silently drifts. It also inherits the `_fetch_all_daily` paging — the benchmark
        CAGR is computed from the FIRST available date, so a 5,000-row truncation would
        move the "since" date and change the number on screen.
        """
        return await self._get_history("SPY")

    async def _get_derived(self, symbol: str, index_tracked: str = "") -> Dict[str, Any]:
        """Everything computed FROM the two histories: performance periods + benchmark.

        This is the section that makes Tier 2 worth having — both are pure functions of a
        multi-thousand-row history, so persisting them lets a cold process serve a full
        screen without ever pulling the 1.1 MB. Neither reads the live quote, so nothing
        stale can hide in here.
        """
        key = f"etf:derived:{symbol}"
        # ONE instant for the YTD tile and for the year judged on read (2026-12-22 final
        # review, the commodity `_get_derived` pattern). The write-time year checks below
        # (`same_et_year`, `_tier2_is_fresh`) judge when a bundle was WRITTEN: a cold build
        # whose YTD read the clock at Dec 31 23:59:59 ET measured the whole year, was
        # written a moment after midnight and passed both as "this year's" YTD. The bundle
        # now carries the ET year its YTD was computed for (`_DERIVED_YTD_YEAR_KEY`), and
        # BOTH tiers miss on any other year or on a bundle without it. Read off
        # `time.time()`, the clock the memory tier's own checks use.
        now = datetime.fromtimestamp(time.time(), tz=timezone.utc)
        et_year = now.astimezone(ET).year
        # Year-aware: the YTD tile is computed at build time (see `_cache_get_settled`).
        cached = _cache_get_settled(key, same_et_year=True)
        if cached is not None:
            if _derived_is_for_year(cached, et_year):
                return cached
            _cache.pop(key, None)
            logger.info(
                "[etf-derived-year] %s memory bundle has YTD year %r, now %d — rebuilding",
                symbol, _derived_ytd_year(cached), et_year,
            )

        db = await asyncio.to_thread(self._tier2_get, symbol, "derived")
        # `sma_50` doubles as the payload version: a row written before it existed is a
        # MISS, not a hit with a blank moving average (the formatted-cache lesson — a
        # schema default laundering stale rows into confident wrong values). The YTD year
        # is the second version key: every row written before it existed misses once.
        if isinstance(db, dict) and db and "sma_50" in db:
            if _derived_is_for_year(db, et_year):
                logger.info("ETF derived tier-2 HIT for %s", symbol)
                _cache_set(key, db, _DERIVED_TTL)
                return db
            logger.info(
                "[etf-derived-year] %s tier-2 row has YTD year %r, now %d — rebuilding",
                symbol, _derived_ytd_year(db), et_year,
            )

        if symbol == "SPY":
            # The benchmark IS this ETF. Gathering both would run two concurrent misses on
            # one cache key and fetch the identical series twice.
            historical = await self._get_history(symbol)
            spy_hist = historical
        else:
            historical, spy_hist = await asyncio.gather(
                self._get_history(symbol), self._get_spy_history()
            )
        # Settled bars only: the in-progress session would otherwise be the end anchor
        # of every performance period, the benchmark's last point and the newest term
        # of `sma_50`, persisted 12h.
        historical = _settled_bars(historical)
        spy_hist = _settled_bars(spy_hist)
        # `now=now`: the YTD tile measures the year `et_year` names, never one read later.
        # (The settled cutoff above keeps its own, later clock read: it must not predate
        # the write stamp, or a build straddling 18:00 ET would drop the bar that just
        # settled and still be judged fresh for the new cycle.)
        perf = self._build_performance_periods(historical, spy_hist, now=now)
        bench = self._build_benchmark_summary(
            historical, spy_hist, symbol=symbol, index_tracked=index_tracked
        )
        derived = {
            "performance_periods": [p.model_dump() for p in perf],
            "benchmark_summary": bench.model_dump() if bench else None,
            # The quote source has no `priceAvg50` any more (`price_service._shape` emits
            # a fixed key set), so "50-Day Avg" was permanently "—" on both key-stat
            # lists while the full daily series sat in this very cache. Computed here,
            # persisted with the section, zero extra FMP calls.
            "sma_50": _sma(historical, 50),
            _DERIVED_YTD_YEAR_KEY: et_year,
        }

        # Degradation gate: a failed or empty history yields an empty Performance card.
        # Persisting that pins it for 12 hours.
        if not historical:
            logger.warning(
                "ETF derived NOT persisted for %s (empty/failed history) — will rebuild "
                "on the next request", symbol,
            )
            return derived

        # The S&P series failed (`_get_history` folds any error — a 429, a timeout — into
        # `[]`; SPY's own history is never genuinely empty): every tile has lost its
        # "S&P: x%" line and the benchmark row its S&P column. Persisted, that pinned the
        # loss until the next close cycle (all weekend from a Friday evening) for this ETF
        # although SPY recovers minutes later (2026-12-21 deep check). Served, kept in
        # memory for the failed-leg retry interval only, never written to Tier 2.
        if symbol != "SPY" and not spy_hist:
            logger.warning(
                "ETF derived for %s built WITHOUT the S&P benchmark (SPY history "
                "empty/failed) — kept %ds in memory only, not persisted",
                symbol, _FUNDAMENTALS_FAILED_LEG_TTL,
            )
            _cache_set(key, derived, _FUNDAMENTALS_FAILED_LEG_TTL)
            return derived

        _cache_set(key, derived, _DERIVED_TTL)
        await asyncio.to_thread(self._tier2_put, symbol, "derived", derived)
        return derived

    async def _get_chart(
        self, symbol: str, chart_range: str, interval: Optional[str],
        fast_only: bool = False,
        *,
        strict: bool = False,
    ) -> List[Dict]:
        """Chart bars for one range, derived from the shared history wherever possible.

        Only 1D (5min) and 1W (1hour) are genuinely sub-daily and need their own FMP call.
        Everything daily-or-coarser comes out of the history we already hold:
          * 3M/6M/1Y -> slice     (`_extract_chart_data`, as before)
          * 5Y/ALL   -> aggregate (`_aggregate_prices`, which `fetch_chart_data` was
                                   already calling — after re-fetching the very history we
                                   are holding, and for ALL that meant up to 5 paged calls
                                   on every single request)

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
        category = f"chart:{chart_range}:{resolved}"
        # Non-intraday bars move at a close, so they persist (settled bars only — see
        # `_settled_bars`; the row is fresh for one close cycle via `_tier2_is_fresh`).
        # An intraday series must NOT: a 12h-old 5-minute chart would paint yesterday's
        # session under a live header.
        persistable = resolved not in INTRADAY_INTERVALS

        if persistable:
            db = await asyncio.to_thread(self._tier2_get, symbol, category)
            if isinstance(db, list) and db:
                # Filter on the way OUT, not just on the way in. These rows were written by
                # a previous deploy, and iOS declares `close` non-optional on every chart
                # point — one row without a usable close fails the whole screen's decode.
                bars = [
                    r for r in db
                    if isinstance(r, dict) and isinstance(r.get("close"), (int, float))
                    and math.isfinite(r["close"]) and r["close"] > 0
                ]
                if bars:
                    logger.info("ETF chart tier-2 HIT for %s/%s", symbol, category)
                    return bars
                logger.warning(
                    "ETF chart tier-2 row for %s/%s had no usable bars — rebuilding",
                    symbol, category,
                )

        if fast_only and resolved not in INTRADAY_INTERVALS:
            # Every remaining path needs `historical`. Under `fast_only` that pull is
            # exactly what we are here to avoid.
            logger.info(
                "ETF core chart skipped for %s/%s — cold section, would need the daily "
                "history", symbol, category,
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
            return bars

        if resolved == "daily":
            bars = self._extract_chart_data(historical, chart_range)
            if bars:
                await asyncio.to_thread(self._tier2_put, symbol, category, bars)
            return bars

        if resolved not in INTRADAY_INTERVALS:
            # Weekly / monthly / quarterly whose settled history answered EMPTY: an empty
            # chart, as the daily slice of the same history is. Falling through sent them
            # into the intraday leg below, whose strict "empty is a failed read" rule then
            # turned an answered-empty history into a 502 on 5Y / ALL only (fix-pass review
            # round 3, FP-BACKEND-1).
            return []

        # Genuinely intraday (1D/1W): its own short-lived key, never persisted.
        key = f"etf:chart:{symbol}:{chart_range}:{resolved}"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        try:
            bars = await fetch_chart_data(self.fmp, symbol, chart_range, interval)
        except Exception as e:
            if strict:
                raise
            logger.warning(
                "ETF intraday chart failed for %s %s: %s: %s",
                symbol, chart_range, type(e).__name__, e,
            )
            return []
        if strict and not bars:
            # `fetch_chart_data` reads intraday leniently (an FMP error body on a 200 is
            # `[]`), and a 1D/1W window with its indicator warm-up always spans earlier
            # sessions, so an empty answer here is a failed read, never "no bars". The
            # chart-alone route must not answer it as an empty 200 (fix-pass review of
            # BE-3, 2026-12-21). Not cached.
            raise FMPUnavailableException(
                f"ETF intraday chart for {symbol} {chart_range} came back empty"
            )
        if bars:
            _cache_set(key, bars, _INTRADAY_CHART_TTL)
        return bars

    async def _get_related(self, symbol: str) -> List[RelatedTickerResponse]:
        """Related-ETF quotes. Range-independent, and previously not cached AT ALL —
        `_build_related_etfs` ran its peers lookup and batch quote on every single build,
        i.e. once per range pill."""
        key = f"etf:related:{symbol}"
        cached = _cache_get(key)
        if cached is not None:
            return cached
        related = await self._build_related_etfs(symbol)
        # Partial is fine to serve but not to cache: pinning a short list for the TTL is
        # how a "Related ETFs" row silently disappears for everyone.
        if related:
            _cache_set(key, related, _RELATED_TTL)
        return related

    # ── Main entry point ──────────────────────────────────────────

    async def get_etf_detail(
        self, symbol: str, chart_range: str = "3M", interval: str = None
    ) -> ETFDetailResponse:
        """Cache-aside wrapper (Tier-1 + in-flight dedup) around the build.

        The ASSEMBLED response keeps a SHORT TTL deliberately. Its expensive sections are
        cached individually for 12h, so a rebuild here costs zero FMP calls when they are
        warm — but the price header is part of this payload, and a 5-minute assembled TTL
        would serve a 5-minute-old price on a screen whose whole point is a live quote.
        Short outer TTL + long inner TTLs gives both.

        The old Supabase tier for the whole payload is gone: it was a 24-hour row carrying
        `current_price`, which is why `_refresh_volatile` had to exist at all.
        """
        symbol = symbol.upper()
        cache_key = self._cache_key(symbol, chart_range, interval)

        cached = _cache_get(cache_key)
        if cached is not None:
            logger.info("ETF detail in-memory HIT for %s", cache_key)
            return cached

        # SHIELDED join: a joiner that gives up must not cancel the shared future and take
        # every other waiter down with it.
        if cache_key in _inflight:
            logger.info("ETF detail in-flight JOIN for %s", cache_key)
            return await asyncio.shield(_inflight[cache_key])

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[cache_key] = future
        try:
            result = await self._build_etf_detail(
                symbol, chart_range=chart_range, interval=interval
            )
            # Never cache a degraded build: with the quote failed every price field is 0,
            # and pinning that shows "$0.00" to every viewer for the whole TTL.
            # `getattr`, not attribute access — the gate must judge only what it can
            # inspect, and a test double has no price to assess.
            price = getattr(result, "current_price", None)
            if price is None or price > 0:
                _cache_set(cache_key, result, _QUOTE_TTL)
            else:
                logger.warning(
                    "ETF detail NOT cached for %s — no usable price (degraded build); "
                    "will rebuild on the next request", cache_key,
                )
            if not future.done():
                future.set_result(result)
            return result
        except asyncio.CancelledError:
            # CancelledError is a BaseException, so it skips the handler below and would
            # leave the future unresolved — every joiner would hang for the life of the
            # process. Hand them a normal exception, then honour our own cancellation.
            fail_shared_future(future, RuntimeError("ETF detail fetch was cancelled"))
            raise
        except Exception as e:
            fail_shared_future(future, e)
            raise
        finally:
            _inflight.pop(cache_key, None)

    async def get_etf_core(
        self,
        symbol: str,
        chart_range: str = "3M",
        interval: Optional[str] = None,
    ) -> "ETFCoreResponse":
        """FIRST PAINT: the header line and, when it is free, the chart.

        Deliberately NOT a projection of the full build — that is what `get_etf_quote` is,
        and it is why `/quote` cannot serve first paint: on a cold cache it pays the entire
        assembly. This calls the SAME per-section builders, just two of them, so there is
        still exactly one code path per number and nothing can drift.

        What it must never touch, because each is seconds on a cold symbol:
          * `_get_fundamentals` — profile + etf-info + holders + sector weights + dividends
          * `_get_derived`      — the symbol history AND the SPY benchmark history
          * `_build_strategy`   — the Gemini hook

        SCHD measured 5.89s cold against 0.14s warm before this existed.
        """
        from app.schemas.etf import ETFCoreResponse

        symbol = symbol.upper()
        quote, chart_data = await asyncio.gather(
            self._get_quote(symbol),
            self._get_chart(symbol, chart_range, interval, fast_only=True),
            return_exceptions=True,
        )
        if isinstance(chart_data, BaseException) or not isinstance(chart_data, list):
            logger.warning(
                "ETF core chart failed for %s: %r — serving the header alone",
                symbol, chart_data,
            )
            chart_data = []
        if isinstance(quote, BaseException) or not isinstance(quote, dict):
            quote = {}

        price = _finite_num(quote.get("price"))
        if price <= 0:
            # A zero-price core would paint "$0.00" under a live badge as the FIRST thing
            # on screen. Refuse: the client fetches core with `try?`, so this simply
            # leaves the skeleton up until the full response lands.
            # TYPED, not a bare ValueError. `classify_exception` only maps a
            # ValueError whose message contains "profile" (→ TICKER_NOT_FOUND);
            # everything else falls through to a bare 500, which on this path the
            # client renders as "Something went wrong" for what is actually a
            # retryable upstream gap. `index_service` and `commodity_service`
            # already raise the typed exception for the identical condition.
            raise FMPUnavailableException(f"ETF core has no usable price for {symbol}")

        _raw_change = _finite_or_none_num(quote.get("change"))
        _raw_pct = _finite_or_none_num(
            quote.get("changePercentage") if quote.get("changePercentage") is not None
            else quote.get("changesPercentage")
        )
        # `is not None`, never truthiness: an explicit 0.0 is a KNOWN flat day. Only an
        # absent change is unknown — it used to fabricate "+$0.00 (+0.00%)" in green with
        # the dashed baseline on the live price (the index twin got `change_known`).
        change_known = _raw_change is not None or _raw_pct is not None
        change = _raw_change or 0.0
        change_pct = _raw_pct or 0.0
        prev_close = _finite_num(quote.get("previousClose"))
        if not change_pct and change and prev_close > 0:
            change_pct = round((change / prev_close) * 100, 4)

        name = quote.get("name")
        if not isinstance(name, str) or not name.strip():
            name = symbol

        return ETFCoreResponse(
            symbol=symbol,
            name=name,
            current_price=price,
            price_change=change,
            price_change_percent=change_pct,
            change_known=change_known,
            market_status=_get_market_status(),
            chart_data=chart_data,
        )

    async def get_etf_chart(
        self, symbol: str, chart_range: str = "3M", interval: Optional[str] = None
    ) -> Dict[str, Any]:
        """`{symbol, prices}` for one range — the chart alone.

        `/core` never carries 3M+ bars (`fast_only`) and `/quote` is a PROJECTION of the
        full build, so a screen opening on a remembered 3M+ (or a pill tapped during the
        cold first load) waited for the whole detail — 2-5 s cold — to draw a chart this
        returns in ~0.1-0.7 s. The SAME builder as the detail's `chart_data`
        (`_get_chart`), so the bars match whichever surface drew them first.
        """
        symbol = symbol.upper().strip()
        bars = await self._get_chart(symbol, chart_range, interval, strict=True)
        return {"symbol": symbol, "prices": list(bars or [])}

    async def get_etf_quote(
        self,
        symbol: str,
        chart_range: Optional[str] = None,
        interval: Optional[str] = None,
    ) -> "ETFQuoteResponse":
        """The light slice behind `GET /etfs/{symbol}/quote`.

        PROJECTED from the full build rather than assembled from a second, parallel set of
        section builders. That is deliberate: every section is already cached, so the full
        assembly costs ZERO extra FMP calls here, and a second assembly path for the same
        fields is exactly how two code paths drift into disagreeing about one number.

        What the client gains is the WIRE payload — roughly a fifth of the monolith, and
        no need to replace its whole view model on a 30-second tick. The sections dropped
        here (performance, benchmark, profile, identity, strategy, net yield, holdings)
        are all range-independent and cannot change between refreshes.
        """
        from app.schemas.etf import ETFQuoteResponse

        full = await self.get_etf_detail(
            symbol, chart_range=chart_range or "3M", interval=interval
        )
        return ETFQuoteResponse(
            symbol=full.symbol,
            current_price=full.current_price,
            price_change=full.price_change,
            price_change_percent=full.price_change_percent,
            change_known=full.change_known,
            market_status=full.market_status,
            # Bars only when the caller asked for a range — the 30s loop skips them on a
            # daily chart, where nothing below the last candle can have moved.
            chart_data=full.chart_data if chart_range else [],
            key_statistics=full.key_statistics,
            key_statistics_groups=full.key_statistics_groups,
            related_etfs=full.related_etfs,
        )

    async def _build_etf_detail(
        self, symbol: str, chart_range: str = "3M", interval: str = None
    ) -> ETFDetailResponse:
        """
        Assemble complete ETF detail data from the per-section caches.

        Steps:
          1. Parallel, per-section cached fetches
          2. Compute key statistics; read performance periods from `derived`
          3. Generate AI snapshots via Gemini (identity, strategy, net yield, holdings risk)
          4. Build related ETFs
          5. Assemble and return the response
        """
        symbol = symbol.upper()

        # ── Step 1: Parallel, per-section cached fetches ──────────
        #
        # All of these except the chart are keyed on the SYMBOL alone and shared by every
        # range pill. They used to be re-fetched per range: 7 quotes, 7 x 1.1 MB of
        # history, 7 profiles, 7 holdings lists. Still gathered concurrently, so a cold
        # build is no slower than before.
        #
        # The news call that used to sit here is GONE. It cost one FMP call per build for
        # a field iOS never reads — `toNewsArticles()` is defined and called nowhere, and
        # both ViewModels load news from `GET /etfs/{symbol}/news` instead.
        # `news_articles` stays in the response as its schema default `[]`, because the
        # Swift DTO is non-optional and omitting the key fails the WHOLE screen's decode.
        quote, fundamentals, chart_data, related_etfs = await asyncio.gather(
            self._get_quote(symbol),
            self._get_fundamentals(symbol),
            self._get_chart(symbol, chart_range, interval),
            self._get_related(symbol),
        )

        profile = fundamentals.get("profile") or {}
        etf_info = fundamentals.get("etf_info") or {}
        holders = fundamentals.get("holders") or []
        sector_weights = fundamentals.get("sector_weights") or []
        # The detail card shows a short table; the dedicated endpoint wants all 100.
        dividends = (fundamentals.get("dividends") or [])[:20]
        news_raw: List[Dict[str, Any]] = []

        # NOTE: the raw histories are deliberately NOT bound here. Everything that needed
        # them (chart bars, performance periods, benchmark CAGR) now reads a cached
        # section instead, and a local holding ~1 MB that nothing reads is the same dead
        # assignment `index_service` carried for months.

        # ── Step 2: Extract quote data ────────────────────────────
        # _finite_num (not raw float) — FMP can emit a NaN/Infinity JSON token for
        # a computed field; float("nan") succeeds and, forwarded into a REQUIRED
        # response float, makes Starlette (allow_nan=False) 500 the whole ETF detail.
        price = _finite_num(quote.get("price"))
        _raw_change = _finite_or_none_num(quote.get("change"))
        _raw_pct = _finite_or_none_num(
            quote.get("changePercentage") if quote.get("changePercentage") is not None
            else quote.get("changesPercentage")
        )
        change_known = _raw_change is not None or _raw_pct is not None
        change = _raw_change or 0.0
        change_pct = _raw_pct or 0.0
        prev_close = _finite_num(quote.get("previousClose"))
        # Safety net: compute from change/previousClose if FMP didn't return percentage
        if not change_pct and change and prev_close > 0:
            change_pct = round((change / prev_close) * 100, 4)

        # No usable quote (`_get_quote` degrades to `{}` on ANY exception, including the
        # un-retried FMP 429, and `_from_profile` yields `price: None` for a halted
        # listing). This used to fall straight through: `get_etf_detail` only declined
        # to CACHE the result, `get_etf_quote` projected it into the 30-s slice, and the
        # header flipped from $754.05 to "$0.00 —" under a live badge with "NAV $0.00"
        # beside it (`nav` then defaulted to `price`). Mirror `index_service` /
        # `commodity_service` / `get_etf_core`: recover the last settled close from the
        # history this build already holds, or refuse with the typed upstream error the
        # endpoint maps to FMP_UNAVAILABLE — never a fabricated zero with HTTP 200.
        # Sits ABOVE `dividend_yield_from_profile`, so it sees a real price.
        if price <= 0:
            from app.services.chart_helper import _finite_or_none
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
                    f"No usable quote or price history for ETF {symbol}"
                )
            logger.warning(
                "ETF %s quote unavailable — falling back to last historical close "
                "%.4f (chart data is still live)", symbol, last_close,
            )
            price = last_close
            if prev_close_hist:
                prev_close = prev_close_hist
                change = round(last_close - prev_close_hist, 6)
                change_pct = round((change / prev_close_hist) * 100, 4)
                change_known = True
            else:
                # One close is a price; it is not a day's move. Leave the flag false so
                # iOS renders "—" rather than a fabricated "+0.00 (+0.00%)".
                change, change_pct, change_known = 0.0, 0.0, False
        volume = quote.get("volume") or 0
        # Optional reads (None = unknown → "—"): `price_service._shape` OMITS the 52-week
        # band when it is unknown, and the recovered-price path above has `quote = {}`.
        # `_finite_num` made both 0.0 → "52W High $0.00" (2026-12-21 deep check).
        avg_volume = _finite_or_none_num(
            quote.get("avgVolume")
            or profile.get("averageVolume")
            or etf_info.get("avgVolume")
        )
        year_high = _finite_or_none_num(quote.get("yearHigh"))
        year_low = _finite_or_none_num(quote.get("yearLow"))
        # `price_avg_50` is resolved below from the `derived` section (the quote row has
        # carried no `priceAvg50` since the quote endpoint went unlicensed).
        market_cap = _finite_num(quote.get("marketCap") or profile.get("marketCap"))
        beta = _finite_num(profile.get("beta") or quote.get("beta"))

        # ETF-specific data (etf_info may be empty if FMP plan doesn't include it)
        # Fall back to static reference table for popular ETFs
        ref = _ETF_REFERENCE.get(symbol, {})

        expense_ratio = _finite_num(etf_info.get("expenseRatio") or ref.get("expense_ratio"))
        # The fund's STATED NAV only; None (an etf/info read that failed or carries no NAV)
        # renders "—". It used to default to `price`: the market price shown as NAV, and
        # re-struck on every 30-s `get_etf_quote` tick (2026-12-21 deep check).
        nav = _finite_or_none_num(etf_info.get("navPrice") or etf_info.get("nav"))
        # The fund's STATED assets only; 0.0 = unknown → "—". The listing's market value used to
        # stand in for them, printed as "Total Assets", and it is not what a fund holds (2026-12-28).
        total_assets = _finite_num(
            etf_info.get("assetsUnderManagement") or etf_info.get("totalAssets")
            or etf_info.get("aum") or etf_info.get("netAssets")
        )
        holdings_count = int(
            etf_info.get("holdingsCount") or etf_info.get("numberOfHoldings")
            or ref.get("holdings") or 0
        )
        # From etf/info alone; "" = unknown (see `_fund_identity`). `asset_class` stays ""
        # for the strategy tags (which tolerate it) and the allocation (none from an
        # unknown class); the DISPLAYED rows read "—".
        _issuer, asset_class, _domicile = _fund_identity(etf_info)
        etf_company = _issuer or "—"
        asset_class_display = asset_class or "—"
        inception_date_raw = (
            etf_info.get("inceptionDate") or profile.get("ipoDate") or ""
        )
        domicile = _domicile or "—"
        index_tracked = (
            etf_info.get("indexTracked") or etf_info.get("index")
            or ref.get("index") or "—"
        )
        website = etf_info.get("website") or profile.get("website") or ""
        if website.startswith("https://"):
            website = website[8:]
        elif website.startswith("http://"):
            website = website[7:]
        description = etf_info.get("description") or profile.get("description") or ""
        turnover = _finite_num(etf_info.get("turnover") or ref.get("turnover"))

        # Dividend yield, computed from `profile.lastDividend` over the price.
        #
        # ⚠️ This used to read `etf_info.get("dividendYield") or quote.get("dividendYield")`
        # first. BOTH of those are dead and had to be measured to find out: `etf/info`
        # carries no dividend or yield key at all for any ETF (its keys are assetClass,
        # assetsUnderManagement, avgVolume, description, domicile, etfCompany, expenseRatio,
        # holdingsCount, inceptionDate, isActivelyTrading, isin, name, nav, navCurrency,
        # sectorsList, securityCusip, symbol, updatedAt, website), and `quote` now comes
        # from `price_service`, whose shaped row has no `dividendYield` either. The
        # fallback below has silently been the only live path.
        #
        # ⚠️ `lastDividend` is the TRAILING-TWELVE-MONTH TOTAL despite the name — AAPL
        # reports 1.06, exactly its `dividendPerShareTTM`. Reading it as one quarterly
        # payment would understate the yield fourfold.
        #
        # ⚠️ TWO traps here, and the first version of this flag fell into both.
        #
        # See `dividend_yield_from_profile` — extracted so the three states can be
        # exercised directly. The previous guard was source-scan-only and passed
        # vacuously over a flag that was a tautology.
        dividend_yield, dividend_yield_known = dividend_yield_from_profile(profile, price)

        # Dividend events DERIVED from the entitled price series — one call, reused for the
        # history rows, the pay frequency and the yield cross-check below. `dividends` is
        # permanently `[]` (`/dividends` is outside the FMP licence), so this is the only
        # per-payment source. A failed derivation is `[]`: empty history, FMP's yield and a
        # "—" frequency, exactly what the card showed before.
        dividend_events = await self._derived_dividend_events(symbol)
        pay_frequency = self._infer_pay_frequency(dividends)
        if pay_frequency == "—" and dividend_events:
            pay_frequency = self._infer_pay_frequency(
                [{"date": ev.date} for ev in dividend_events]
            )
        # FMP's `lastDividend` is not restated after a split (SOXX, 3:1 on 2026-11-05: 0.57%
        # shown against a true 0.27%). See `reconcile_dividend_yield` for when the derived
        # total wins; every other case keeps FMP's figure unchanged.
        dividend_yield, dividend_yield_known = reconcile_dividend_yield(
            symbol, profile, price, dividend_yield, dividend_yield_known,
            dividend_events, pay_frequency,
        )

        # Step 3 (build chart data) is gone: `chart_data` now arrives from `_get_chart`
        # in step 1, which derives 5Y/ALL from the shared history instead of re-fetching
        # it. The old branch called `fetch_chart_data` for 1D/1W/5Y/ALL, and for ALL that
        # was `_fetch_all_daily` — up to 5 paged calls — on EVERY request.

        # ── Step 4: Build key statistics ──────────────────────────
        # Fetched HERE (not after the key statistics, where it used to sit) because the
        # 50-day average now comes from it. Same memo/Tier-2 read either way.
        derived = await self._get_derived(symbol, index_tracked=index_tracked)
        price_avg_50 = _finite_num(quote.get("priceAvg50")) or _finite_num(derived.get("sma_50"))
        key_statistics, key_statistics_groups = self._build_key_statistics(
            nav=nav,
            total_assets=total_assets,
            expense_ratio=expense_ratio,
            avg_volume=avg_volume,
            dividend_yield=dividend_yield,
            year_high=year_high,
            year_low=year_low,
            beta=beta,
            price_avg_50=price_avg_50,
            holdings_count=holdings_count,
            turnover=turnover,
            inception_date=inception_date_raw,
            asset_class=asset_class_display,
            domicile=domicile,
            index_tracked=index_tracked,
        )

        # ── Step 5: Performance periods + benchmark (vs S&P 500) ───
        # Both are pure functions of the two histories, so they live in the 12h `derived`
        # section and survive a redeploy without re-pulling the 1.1 MB. Re-validated
        # rather than trusted: a Tier-2 row is JSON that a previous schema wrote.
        perf_periods = _revalidate_rows(
            PerformancePeriodResponse, derived.get("performance_periods"), symbol, "performance"
        )

        # ── Step 6: Build holdings & sector data ──────────────────
        top_holdings = self._build_top_holdings(holders)
        top_sectors = self._build_sector_weights(sector_weights)
        concentration = self._build_concentration(top_holdings)

        # ── Step 7: Build dividend data ───────────────────────────
        # Licensed per-payment rows win if they ever come back; otherwise the derived rows
        # (exact ex-dates, "≈" amounts, pay date "—" — owner decision 2026-11-14).
        dividend_payments = (
            self._build_dividend_history(dividends)
            if dividends
            else _derived_dividend_rows(dividend_events, _DETAIL_DIVIDEND_ROWS)
        )

        # ── Step 8: Build snapshots (FMP data + Gemini for hook text) ──
        identity_rating = self._build_identity_rating(
            # A size BAND, never shown as a figure: when the fund states no assets, the listing's
            # market value still picks it, so a big fund is not scored as a tiny one.
            total_assets=total_assets or market_cap,
            beta=beta,
            expense_ratio=expense_ratio,
            inception_date=inception_date_raw,
            holdings_count=holdings_count,
        )
        strategy = await self._build_strategy(
            symbol=symbol,
            # The fund's own name, not the issuer's ("SPDR").
            name=(etf_info.get("name") or profile.get("companyName") or etf_company),
            description=description,
            asset_class=asset_class,
            index_tracked=index_tracked,
            holdings_count=holdings_count,
            top_holdings=top_holdings,
            top_sectors=top_sectors,
        )

        # ── Step 9: Build net yield ───────────────────────────────
        fee_per_10k = expense_ratio * 100  # expense_ratio is in %, so 0.0945% → $9.45
        yield_per_10k = dividend_yield * 100  # 1.22% → $122

        # Honest net-yield verdict. Note: expense_ratio == 0 here means the value
        # is UNAVAILABLE (FMP didn't return it and there's no reference entry),
        # NOT a genuinely free fund — never claim "$0 fees" / "charges nothing".
        if expense_ratio <= 0:
            fee_context = "Expense ratio unavailable for this fund."
            net_yield_verdict = "We couldn't confirm this fund's fees."
        elif not dividend_yield_known:
            # ⚠️ UNKNOWN IS NOT ZERO, and this branch is the reason `dividend_yield_known`
            # exists. It used to guard only the NUMBER: `formattedDividendYield` rendered
            # "—", while the two sentences beside it were still chosen by
            # `dividend_yield <= 0` and asserted a zero payout. So a fund whose price we
            # simply could not fetch showed `Yield: —` directly above "This fund doesn't
            # currently pay a dividend" — the exact fabrication the flag was added to stop.
            # Mirrors the `expense_ratio <= 0` arm above, which already got this right.
            fee_context = f"You pay ${fee_per_10k:.2f} per year on a $10,000 investment."
            net_yield_verdict = "We couldn't confirm this fund's dividend yield."
        elif dividend_yield <= 0:
            fee_context = f"You pay ${fee_per_10k:.2f} per year on a $10,000 investment."
            net_yield_verdict = "This fund doesn't currently pay a dividend — you only pay its fees."
        else:
            fee_context = f"You pay ${fee_per_10k:.2f} per year on a $10,000 investment."
            ratio = dividend_yield / expense_ratio
            if ratio >= 1.05:
                net_yield_verdict = f"This fund pays you {ratio:.1f}x more in dividends than it charges in fees."
            elif ratio >= 0.95:
                net_yield_verdict = "This fund's dividend yield roughly matches its expense ratio."
            else:
                net_yield_verdict = (
                    f"This fund's {expense_ratio:.2f}% fee is higher than its "
                    f"{dividend_yield:.2f}% dividend yield."
                )

        if not dividend_payments:
            last_payment = ETFDividendPaymentResponse(
                dividend_per_share="—",
                ex_dividend_date="—",
                pay_date="—",
            )
        else:
            last_payment = dividend_payments[0]

        # Pay frequency was derived above with the dividend events (Step 2): the DATES are
        # exact from the entitled `dividend-adjusted` vs `/full` series (verified: AAPL 6/6,
        # KO / MSFT / JNJ / SCHD 6/6 each). A fund below the detection floor (~0.04% per
        # payment) degrades to "—", which is what it already showed.

        net_yield = ETFNetYieldResponse(
            expense_ratio=expense_ratio,
            # 0.0 stays on the wire (shipped builds decode a plain Double); this is what
            # tells a current client to render "—" instead of "0%" beside the
            # "Expense ratio unavailable for this fund." sentence the backend already
            # produces. Same companion-bool pattern as `dividend_yield_known` beside it.
            expense_ratio_known=expense_ratio > 0,
            fee_context=fee_context,
            dividend_yield=dividend_yield,
            pay_frequency=pay_frequency,
            yield_context=(
                f"You earn ~${yield_per_10k:.0f} per year on a $10,000 investment."
                if dividend_yield_known
                # "You earn ~$0" is a claim, not an absence. Same reasoning as the verdict.
                else "We couldn't confirm this fund's dividend yield."
            ),
            verdict=net_yield_verdict,
            last_dividend_payment=last_payment,
            dividend_history=dividend_payments,
            dividend_yield_known=dividend_yield_known,
        )

        # Step 10 (related ETFs) now arrives from `_get_related` in step 1 — it used to
        # run its peers lookup and batch quote on every range pill.

        # ── Step 11: News ─────────────────────────────────────────
        # `news_raw` is permanently `[]`: the FMP news call was dropped from the fan-out
        # because iOS never reads this field. The key still ships (schema default `[]`)
        # because the Swift DTO is non-optional and omitting it fails the whole decode.
        news_articles = self._build_news(news_raw if isinstance(news_raw, list) else [])

        # ── Step 12: Build profile ────────────────────────────────
        inception_display = _format_date_readable(inception_date_raw)

        etf_profile = ETFProfileResponse(
            description=description,
            symbol=symbol,
            etf_company=etf_company,
            asset_class=asset_class_display,
            inception_date=inception_display,
            domicile=domicile,
            index_tracked=index_tracked,
            website=website,
        )

        # ── Step 13: Asset allocation (inferred) ──────────────────
        # `asset_class` is "" when etf/info does not state it → an all-zero allocation,
        # never an invented 99.5% equities (see `_infer_asset_allocation`).
        asset_alloc = self._infer_asset_allocation(
            asset_class=asset_class,
            total_assets=total_assets,
        )

        holdings_risk = ETFHoldingsRiskResponse(
            asset_allocation=asset_alloc,
            top_sectors=top_sectors[:5],
            top_holdings=top_holdings[:10],
            concentration=concentration,
        )

        # ── Step 14: Benchmark summary (proper CAGR) ────────────────
        # Read from the same `derived` bundle built in step 5. It is a function of the two
        # histories alone — no live price — which is why it is safe to persist.
        _bench = _revalidate_rows(
            BenchmarkSummaryResponse, [derived.get("benchmark_summary")], symbol, "benchmark"
        )
        # A row persisted before contract D1 carries no `return_basis`: filled in here.
        benchmark = self._stamp_price_basis(_bench[0] if _bench else None)

        # ── Assemble response ─────────────────────────────────────
        response = ETFDetailResponse(
            symbol=symbol,
            name=profile.get("companyName") or etf_company,
            current_price=price,
            price_change=change,
            price_change_percent=change_pct,
            change_known=change_known,
            market_status=_get_market_status(),
            chart_data=chart_data,
            key_statistics=key_statistics,
            key_statistics_groups=key_statistics_groups,
            performance_periods=perf_periods,
            identity_rating=identity_rating,
            strategy=strategy,
            net_yield=net_yield,
            holdings_risk=holdings_risk,
            etf_profile=etf_profile,
            related_etfs=related_etfs,
            benchmark_summary=benchmark,
            news_articles=news_articles,
        )

        # Caching of the ASSEMBLED response (and its degraded-build gate) belongs to
        # `get_etf_detail`, which owns the in-flight future. The old Supabase upsert of the
        # whole payload is gone: a 24-hour row carrying `current_price` is precisely what
        # made `_refresh_volatile` necessary. Every expensive section is persisted
        # individually now, and not one of them can contain a price.
        return response

    # ── Unified Snapshot Cache (etf_snapshot_cache) ────────────────
    # Single table with (symbol, category) unique constraint.
    # Categories: "dividend_history", "holdings_risk", etc.

    _SNAPSHOT_DB_TTL_HOURS = 24
    _SNAPSHOT_MEM_TTL = 3600  # 1 hour in-memory

    # Payload versions, stamped INSIDE `response_json` on write and popped on read, for the
    # categories whose builder changed what a field MEANS (2026-12-22 final review). Before
    # `_fund_identity`, a fund with a silent or failed etf/info was stored as its own issuer,
    # asset class "Equity", domicile "United States" and ~100% Equities; the response schemas
    # did not change, so those rows still validated and were served for up to 24 h over the
    # detail's corrected "—". A row without the key, or with any other version, is a MISS
    # and is rebuilt from the shared fundamentals bundle (no extra FMP call while that
    # bundle is cached). The category names stay as they are: the table COMMENT lists them,
    # and renamed rows would be orphaned. Bump a version whenever such a builder changes.
    _SNAPSHOT_PAYLOAD_VERSION_KEY = "_v"
    _SNAPSHOT_PAYLOAD_VERSIONS: Dict[str, int] = {"profile": 2, "holdings_risk": 2}

    def _check_snapshot_cache(self, symbol: str, category: str) -> Optional[Dict[str, Any]]:
        """Check Supabase etf_snapshot_cache (24h TTL; versioned categories must carry
        their current payload version, which is removed from the returned dict)."""
        try:
            row = (
                self.supabase.table("etf_snapshot_cache")
                .select("response_json, cached_at")
                .eq("symbol", symbol)
                .eq("category", category)
                .limit(1)
                .execute()
            )
            if not row.data:
                return None
            entry = row.data[0]
            cached_at_str = entry.get("cached_at")
            if not cached_at_str:
                return None
            cached_at = datetime.fromisoformat(cached_at_str.replace("Z", "+00:00"))
            age = datetime.now(timezone.utc) - cached_at
            if age > timedelta(hours=self._SNAPSHOT_DB_TTL_HOURS):
                logger.info(f"ETF snapshot STALE ({category}, age={age}) for {symbol}")
                return None
            data = entry.get("response_json")
            if data and isinstance(data, dict):
                want = self._SNAPSHOT_PAYLOAD_VERSIONS.get(category)
                if want is not None:
                    vkey = self._SNAPSHOT_PAYLOAD_VERSION_KEY
                    got = data.get(vkey)
                    # Exact int match: no key (a pre-version row), an older or newer
                    # version, a bool or a string are all a rebuild, never a hit.
                    if type(got) is not int or got != want:
                        logger.info(
                            "[etf-snapshot-version] %s/%s row has payload version %r, "
                            "want %d — rebuilding", symbol, category, got, want,
                        )
                        return None
                    data = {k: v for k, v in data.items() if k != vkey}
                logger.info(f"ETF snapshot HIT ({category}, age={age}) for {symbol}")
                return data
            return None
        except Exception as e:
            logger.warning(f"ETF snapshot check failed ({category}) for {symbol}: {e}")
            return None

    def _upsert_snapshot_cache(self, symbol: str, category: str, data: Dict[str, Any]) -> None:
        """Upsert into etf_snapshot_cache (stamping a versioned category's payload version)."""
        try:
            want = self._SNAPSHOT_PAYLOAD_VERSIONS.get(category)
            if want is not None:
                data = {**data, self._SNAPSHOT_PAYLOAD_VERSION_KEY: want}
            self.supabase.table("etf_snapshot_cache").upsert(
                {
                    "symbol": symbol,
                    "category": category,
                    "response_json": data,
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="symbol,category",
            ).execute()
            logger.info(f"ETF snapshot cached ({category}) for {symbol}")
        except Exception as e:
            logger.warning(f"ETF snapshot upsert failed ({category}) for {symbol}: {e}")

    # ── Derived dividend events (shared by the detail card and the endpoint) ──

    async def _derived_dividend_events(self, symbol: str) -> List[Any]:
        """Dividend steps over `_pay_frequency_window()`, newest first; `[]` on failure.

        Through the `corporate_actions_source` seam, so the detail card and the
        dedicated endpoint read the SAME cached derivation and cannot contradict each
        other (SPY once said "Pays Quarterly" on one and "—" on the other).
        """
        try:
            events = list(
                await corporate_actions_source(self).get_dividend_events(
                    symbol, *_pay_frequency_window()
                )
                or []
            )
        except Exception as e:
            logger.warning(
                "etf: dividend event derivation failed for %s (%s: %s) — no history, "
                "frequency unknown, FMP's yield kept", symbol, type(e).__name__, e,
            )
            return []
        # Thin evidence degrades to nothing, like the frequency label. FMP's dividend-
        # adjusted series holds level shifts no published list confirms — ARKK shows one on
        # 2023-09-08 (≈$0.36) and has paid nothing since Dec 2021 — and a lone step with no
        # cadence cannot be told apart from one. Two such steps are dropped; three or more,
        # or any recognised cadence, are kept.
        if (
            len(events) < _MIN_UNPATTERNED_DIVIDEND_EVENTS
            and self._infer_pay_frequency([{"date": ev.date} for ev in events]) == "—"
        ):
            if events:
                logger.info(
                    "etf: %s has %d derived dividend step(s) and no cadence (%s) — not "
                    "shown as payments", symbol, len(events),
                    ", ".join(str(ev.date) for ev in events),
                )
            return []
        return events

    # ── Dividend History (dedicated endpoint) ─────────────────────

    async def get_dividend_history(self, symbol: str) -> ETFDividendHistoryResponse:
        """
        Fetch full dividend history for an ETF.
        Two-tier cache: in-memory (1h) + Supabase etf_snapshot_cache (24h).
        """
        symbol = symbol.upper()
        category = "dividend_history"

        # ── Cache check: in-memory then Supabase ────────────────
        mem_key = f"etf_{category}_{symbol}"
        cached = _cache_get(mem_key, self._SNAPSHOT_MEM_TTL)
        if cached is not None:
            logger.info(f"Dividend in-memory HIT for {symbol}")
            return cached

        # OFF THE LOOP. These three side-endpoints (/etfs/{s}/dividends, /profile,
        # /holdings-risk) are request paths on a single uvicorn worker, and both calls are
        # plain sync PostgREST round trips — the same class the 2026-08-27 event-loop fix
        # threaded in `_get_fundamentals`/`_get_derived` two hundred lines above, missed
        # here because these endpoints have their OWN cache helpers.
        db_data = await asyncio.to_thread(self._check_snapshot_cache, symbol, category)
        if db_data is not None:
            try:
                response = ETFDividendHistoryResponse(**db_data)
                _cache_set(mem_key, response)
                return response
            except Exception as e:
                logger.warning(f"Dividend snapshot data invalid for {symbol}: {e}")

        # ── Read the SHARED fundamentals section ────────────────
        # These are the same FMP calls the detail fan-out makes. Going through
        # `_get_fundamentals` means opening the ETF screen and then this endpoint costs
        # ZERO extra FMP calls, instead of re-issuing the identical requests.
        # The shared section fetches limit=100 precisely so THIS endpoint can use it —
        # the detail card only renders 20, but truncating the section would silently cost
        # this screen 80 rows.
        raw_dividends = (await self._get_fundamentals(symbol)).get("dividends") or []
        if not raw_dividends:
            # `/dividends` is outside the FMP licence, so this is now the ONLY path — the
            # per-payment feed is permanently empty. Payment dates are unrecoverable and
            # amounts only estimable, but the ex-dividend DATES are exact from the entitled
            # price series, and a frequency needs nothing else.
            #
            # ⚠️ This derivation was originally wired into the DETAIL card only, so the two
            # screens contradicted each other: SPY's detail said "Pays Quarterly" while this
            # endpoint said "—" and showed nothing. Same source, same answer, both places.
            #
            # Since 2026-11-14 the ROWS are derived too (owner decision): exact ex-dates,
            # amounts estimated from the step size and printed with "≈", pay date "—".
            events = await self._derived_dividend_events(symbol)
            derived_frequency = (
                self._infer_pay_frequency([{"date": ev.date} for ev in events])
                if events else "—"
            )
            rows = _derived_dividend_rows(events)
            if not rows:
                # Nothing detected (a non-payer) or the derivation failed — the two are
                # indistinguishable here, so the next open simply derives again.
                logger.info(
                    "No dividend payments derived for %s (per-payment feed unlicensed); "
                    "frequency %r", symbol, derived_frequency,
                )
                return ETFDividendHistoryResponse(
                    symbol=symbol,
                    pay_frequency=derived_frequency,
                    total_dividends=0,
                    dividends=[],
                )
            # NOT cached here, in either tier. The derivation underneath is already cached
            # (`corporate_actions_service`, 15 min while the window touches today) and the
            # rows are a pure function of it, so re-building them costs no FMP call. A 1 h /
            # 24 h copy here let this screen keep yesterday's rows while the detail card
            # had re-derived a new ex-date — the two screens disagreeing (review 2026-11-14).
            return ETFDividendHistoryResponse(
                symbol=symbol,
                pay_frequency=derived_frequency,
                total_dividends=len(rows),
                dividends=rows,
            )

        # Use FMP's frequency field directly (first non-empty value)
        pay_frequency = "—"
        for d in raw_dividends:
            freq = d.get("frequency")
            if freq and freq != "—":
                pay_frequency = freq
                break

        # Format each dividend payment
        dividends = []
        for d in raw_dividends:
            div_amount = d.get("dividend") or d.get("adjDividend") or d.get("amount") or 0
            ex_date = d.get("date") or d.get("recordDate") or ""
            pay_date = d.get("paymentDate") or d.get("payDate") or ""

            dividends.append(ETFDividendPaymentResponse(
                dividend_per_share=f"${float(div_amount):.4f}" if div_amount else "—",
                ex_dividend_date=_format_date_readable(ex_date),
                pay_date=_format_date_readable(pay_date),
            ))

        response = ETFDividendHistoryResponse(
            symbol=symbol,
            pay_frequency=pay_frequency,
            total_dividends=len(dividends),
            dividends=dividends,
        )

        # ── Cache in both tiers ─────────────────────────────────
        _cache_set(mem_key, response)
        try:
            await asyncio.to_thread(
                self._upsert_snapshot_cache, symbol, category, response.model_dump()
            )
        except Exception as e:
            logger.warning(f"Dividend snapshot cache failed for {symbol}: {e}")

        return response

    # ── ETF Profile (dedicated endpoint) ───────────────────────────

    async def get_profile(self, symbol: str) -> ETFProfileResponse:
        """
        Fetch ETF profile data via dedicated endpoint.
        Two-tier cache: in-memory (1h) + Supabase etf_snapshot_cache (24h).
        """
        symbol = symbol.upper()
        category = "profile"

        # ── Cache check ─────────────────────────────────────────
        mem_key = f"etf_{category}_{symbol}"
        cached = _cache_get(mem_key, self._SNAPSHOT_MEM_TTL)
        if cached is not None:
            logger.info(f"Profile in-memory HIT for {symbol}")
            return cached

        # OFF THE LOOP. These three side-endpoints (/etfs/{s}/dividends, /profile,
        # /holdings-risk) are request paths on a single uvicorn worker, and both calls are
        # plain sync PostgREST round trips — the same class the 2026-08-27 event-loop fix
        # threaded in `_get_fundamentals`/`_get_derived` two hundred lines above, missed
        # here because these endpoints have their OWN cache helpers.
        db_data = await asyncio.to_thread(self._check_snapshot_cache, symbol, category)
        if db_data is not None:
            try:
                response = ETFProfileResponse(**db_data)
                _cache_set(mem_key, response)
                return response
            except Exception as e:
                logger.warning(f"Profile snapshot data invalid for {symbol}: {e}")

        # ── Read the SHARED fundamentals section ────────────────
        # These are the same FMP calls the detail fan-out makes. Going through
        # `_get_fundamentals` means opening the ETF screen and then this endpoint costs
        # ZERO extra FMP calls, instead of re-issuing the identical requests.
        # `profile` here is the price-free PROJECTION the section stores; every field this
        # builder reads (description / companyName / ipoDate / website) is in it.
        _fund = await self._get_fundamentals(symbol)
        etf_info = _fund.get("etf_info") or {}
        profile = _fund.get("profile") or {}

        # ── Build profile ───────────────────────────────────────
        description = etf_info.get("description") or profile.get("description") or ""
        # etf/info alone, "—" where it is silent — never "Equity", "United States" or the
        # fund's own name as its issuer (`_fund_identity`).
        _issuer, _asset_class, _domicile = _fund_identity(etf_info)
        etf_company = _issuer or "—"
        asset_class = _asset_class or "—"
        inception_date_raw = etf_info.get("inceptionDate") or profile.get("ipoDate") or ""
        domicile = _domicile or "—"
        ref = _ETF_REFERENCE.get(symbol, {})
        index_tracked = (
            etf_info.get("indexTracked") or etf_info.get("index")
            or ref.get("index") or "—"
        )
        website = etf_info.get("website") or profile.get("website") or ""
        if website.startswith("https://"):
            website = website[8:]
        elif website.startswith("http://"):
            website = website[7:]

        response = ETFProfileResponse(
            description=description,
            symbol=symbol,
            etf_company=etf_company,
            asset_class=asset_class,
            inception_date=_format_date_readable(inception_date_raw),
            domicile=domicile,
            index_tracked=index_tracked,
            website=website,
        )

        # ── Degraded build: served, never cached ────────────────
        # `_get_fundamentals` keeps a bundle whose profile or etf/info leg RAISED in memory
        # for `_FUNDAMENTALS_FAILED_LEG_TTL` only and never persists it. This endpoint used
        # to cache the profile built FROM it for 1 h + 24 h with no check, so one 429 showed
        # every viewer a blank issuer / class / inception for a day, over the detail's
        # correct copy (2026-12-21 deep check). BOTH tiers are skipped: the memory read uses
        # the 1 h reader TTL, which would override any short per-entry TTL. A rebuild reads
        # the memory-cached bundle, so serving uncached costs no FMP call.
        failed = _failed_fund_legs(_fund, ("profile", "etf_info"))
        no_data = not etf_info and not any(v is not None for v in profile.values())
        if failed or no_data:
            logger.warning(
                "ETF profile for %s built from DEGRADED fundamentals (%s) — served, "
                "not cached", symbol,
                f"failed legs: {', '.join(failed)}" if failed else "no etf/info and no profile",
            )
            return response

        # ── Cache in both tiers ─────────────────────────────────
        _cache_set(mem_key, response)
        try:
            await asyncio.to_thread(
                self._upsert_snapshot_cache, symbol, category, response.model_dump()
            )
        except Exception as e:
            logger.warning(f"Profile snapshot cache failed for {symbol}: {e}")

        return response

    # ── Holdings & Risk (dedicated endpoint) ─────────────────────

    async def get_holdings_risk(self, symbol: str) -> ETFHoldingsRiskResponse:
        """
        Fetch holdings & risk data for an ETF via dedicated endpoint.

        Data sources (2 parallel FMP calls):
          - etf/info → sectorsList (exposure), assetClass, AUM
          - etf/holdings → top holdings with weightPercentage

        Math:
          - Asset allocation: extracts "Cash & Others" from sectorsList for real cash %
          - Sectors: top 5 from sectorsList sorted by exposure desc
          - Holdings: top 10 from etf/holdings
          - Concentration: sum of top-10 weights with insight text
        """
        symbol = symbol.upper()
        category = "holdings_risk"

        # ── Cache check: in-memory then Supabase ────────────────
        mem_key = f"etf_{category}_{symbol}"
        cached = _cache_get(mem_key, self._SNAPSHOT_MEM_TTL)
        if cached is not None:
            logger.info(f"HoldingsRisk in-memory HIT for {symbol}")
            return cached

        # OFF THE LOOP. These three side-endpoints (/etfs/{s}/dividends, /profile,
        # /holdings-risk) are request paths on a single uvicorn worker, and both calls are
        # plain sync PostgREST round trips — the same class the 2026-08-27 event-loop fix
        # threaded in `_get_fundamentals`/`_get_derived` two hundred lines above, missed
        # here because these endpoints have their OWN cache helpers.
        db_data = await asyncio.to_thread(self._check_snapshot_cache, symbol, category)
        if db_data is not None:
            try:
                response = ETFHoldingsRiskResponse(**db_data)
                _cache_set(mem_key, response)
                return response
            except Exception as e:
                logger.warning(f"HoldingsRisk snapshot data invalid for {symbol}: {e}")

        # ── Read the SHARED fundamentals section ────────────────
        # These are the same FMP calls the detail fan-out makes. Going through
        # `_get_fundamentals` means opening the ETF screen and then this endpoint costs
        # ZERO extra FMP calls, instead of re-issuing the identical requests.
        _fund = await self._get_fundamentals(symbol)
        etf_info = _fund.get("etf_info") or {}
        holders = _fund.get("holders") or []

        # ── Build sectors from sectorsList ───────────────────────
        sectors_list = etf_info.get("sectorsList") or []
        top_sectors = self._build_sectors_from_info(sectors_list)

        # ── Build top holdings ──────────────────────────────────
        top_holdings = self._build_top_holdings(holders if isinstance(holders, list) else [])

        # ── Build concentration ─────────────────────────────────
        concentration = self._build_concentration(top_holdings)

        # ── Build asset allocation (uses real cash from sectorsList) ──
        # "" when etf/info does not state the class → no allocation, never "Equity"
        # (`_fund_identity`, `_build_asset_allocation`).
        _issuer, asset_class, _domicile = _fund_identity(etf_info)
        # `_finite_num`, not `float()`: a string or NaN AUM raised (500) or reached the wire.
        total_assets = _finite_num(
            etf_info.get("assetsUnderManagement")
            or etf_info.get("totalAssets")
            or etf_info.get("aum")
            or etf_info.get("netAssets")
            or 0
        )
        asset_alloc = self._build_asset_allocation(
            sectors_list=sectors_list,
            asset_class=asset_class,
            total_assets=total_assets,
        )

        response = ETFHoldingsRiskResponse(
            asset_allocation=asset_alloc,
            top_sectors=top_sectors[:5],
            top_holdings=top_holdings[:10],
            concentration=concentration,
        )

        # ── Degraded build: served, never cached ────────────────
        # The same two conditions under which `_get_fundamentals` refuses to persist the
        # bundle: a leg RAISED, or holdings AND sector weightings both came back empty (both
        # FMP reads fold every error into []). Cached anyway, a TLT build after one etf/info
        # 429 read "Equities 100%" with total assets "0.00" for 24 h, over the detail's
        # correct copy (2026-12-21 deep check). Both tiers skipped, as in `get_profile`.
        failed = _failed_fund_legs(_fund, ("etf_info", "holders", "sector_weights"))
        thin = not _fund.get("holders") and not _fund.get("sector_weights")
        if failed or thin:
            logger.warning(
                "ETF holdings_risk for %s built from DEGRADED fundamentals (%s) — served, "
                "not cached", symbol,
                f"failed legs: {', '.join(failed)}" if failed
                else "no holdings and no sector weightings",
            )
            return response

        # ── Cache in both tiers ─────────────────────────────────
        _cache_set(mem_key, response)
        try:
            await asyncio.to_thread(
                self._upsert_snapshot_cache, symbol, category, response.model_dump()
            )
        except Exception as e:
            logger.warning(f"HoldingsRisk snapshot cache failed for {symbol}: {e}")

        return response

    # ── Fund composition (Portfolio Insights look-through) ───────

    async def get_fund_composition(self, symbol: str) -> Dict[str, Any]:
        """A fund's composition for Portfolio Insights' look-through. NEVER raises.

        ``{symbol, available, name, asset_class, sectors_list, sector_weights, holders,
        holders_complete, etf_info_present, etf_info_failed, as_of}`` — raw FMP rows
        (copies), parsed by `portfolio_lookthrough.parse_fund`. ``etf_info_failed`` tells a
        RAISED etf/info leg (passing) from one that answered empty (FMP has no fund info:
        lasting) when ``etf_info_present`` is False. ``{symbol, available: False}`` on any
        failure (logged). Reads only the shared `fundamentals` section, in this order:

        1. the shared 12 h memory entry (`etf:fund:{sym}`) the ETF screen fills — 0 calls —
           when it has etf/info (one without it, e.g. a failed etf/info leg kept briefly, is
           only the FALLBACK of step 5);
        2. this reader's own memory entry (`etf:fund_lt:{sym}`);
        3. the unavailable memo (`etf:fund_na:{sym}`, `_FUND_UNAVAILABLE_MEMO_TTL`): answer
           what is known at once, no I/O (a clean no-info read is kept as the memo itself,
           so its lasting verdict holds for the window even with no bundle cached);
        4. when `PORTFOLIO_LOOKTHROUGH_MAX_AGE_DAYS` > 0, a Tier-2 row up to that old that
           has etf/info (and some breakdown) — kept ONLY under (2), never promoted into the
           shared entry, so the ETF screen never serves a week-old bundle; ``as_of`` says
           how old it is;
        5. the fallback from (1), if any (the memo is set);
        6. a cold `_get_fundamentals` build (4 FMP calls; writes both tiers unless a leg
           failed), at most `_FUND_COMPOSITION_COLD_BUILDS` at once process-wide. A build
           already running for the symbol is joined without taking a slot. An answer with
           no etf/info sets the memo.
        """
        sym = symbol.strip().upper() if isinstance(symbol, str) else ""
        if not sym:
            return {"symbol": "", "available": False}
        try:
            return await self._fund_composition(sym)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(
                "ETF fund composition failed for %s: %s: %s",
                sym, type(e).__name__, e, exc_info=True,
            )
            return {"symbol": sym, "available": False}

    def peek_fund_composition(self, symbol: str) -> Optional[Dict[str, Any]]:
        """`get_fund_composition`'s answer when process memory alone has it (steps 1-3:
        no I/O, no FMP call), else None. Never raises. Look-through reads a warm fund
        through this, so a slow upstream never holds back a fund already in memory."""
        sym = symbol.strip().upper() if isinstance(symbol, str) else ""
        if not sym:
            return None
        try:
            answer, _fallback = _composition_memory(sym)
        except Exception as e:  # noqa: BLE001 — a peek is optional; the read still runs
            logger.warning("ETF fund composition peek failed for %s: %s: %s",
                           sym, type(e).__name__, e, exc_info=True)
            return None
        return answer

    async def _fund_composition(self, sym: str) -> Dict[str, Any]:
        answer, fallback = _composition_memory(sym)
        if answer is not None:
            return answer

        lt_key = f"etf:fund_lt:{sym}"
        max_days = settings.PORTFOLIO_LOOKTHROUGH_MAX_AGE_DAYS
        if max_days > 0:
            got = await asyncio.to_thread(
                self._tier2_get_aged, sym, "fundamentals", float(max_days) * 24.0
            )
            if got is not None:
                payload, cached_at = got
                info = payload.get("etf_info") if isinstance(payload, dict) else None
                # Only a row that has etf/info AND some breakdown: a thin or malformed old
                # row falls through to a fresh build instead of answering "no breakdown".
                if (isinstance(info, dict) and info
                        and (payload.get("holders") or payload.get("sector_weights")
                             or info.get("sectorsList"))):
                    comp = _composition_from_bundle(sym, payload, fetched_at=cached_at)
                    age = (datetime.now(timezone.utc) - cached_at).total_seconds()
                    left = float(max_days) * 86_400.0 - age
                    _cache_set(lt_key, comp, max(60.0, min(float(_FUNDAMENTALS_TTL), left)))
                    logger.info(
                        "ETF fund composition for %s from a Tier-2 row %.1f h old "
                        "(look-through only)", sym, age / 3600.0,
                    )
                    return _copy_composition(comp)

        if fallback is not None:
            # The shared bundle lacks etf/info and no older row has it: a build now would
            # only return that same cached bundle.
            _remember_unavailable(sym, "no etf/info in the cached bundle or any row "
                                       "young enough", fallback)
            return fallback

        running = _fundamentals_inflight.get(sym)
        if (running is not None and not running.done()
                and running.get_loop() is asyncio.get_running_loop()):
            bundle = await self._get_fundamentals(sym)      # joins: takes no build slot
        else:
            async with _cold_fund_build_gate():
                bundle = await self._get_fundamentals(sym)
        if not isinstance(bundle, dict):
            logger.warning("ETF fund composition for %s: the bundle is %s, not a dict",
                           sym, type(bundle).__name__)
            _remember_unavailable(sym, f"the bundle is {type(bundle).__name__}")
            return {"symbol": sym, "available": False}
        comp = _composition_from_bundle(sym, bundle, fetched_at=datetime.now(timezone.utc))
        if not comp["available"]:
            _remember_unavailable(sym, "every fundamentals leg failed or was empty", comp)
        elif not comp["etf_info_present"]:
            _remember_unavailable(sym, "the fresh build has no etf/info", comp)
        return comp

    # ── Fund facts (Ask Cay AI's asset-profile tool) ─────────────

    async def get_fund_facts(self, symbol: str) -> Dict[str, Any]:
        """A fund's facts as one dict, for a reader that is not the ETF screen (Ask Cay AI).

        Reads ONLY the shared `_get_fundamentals` section — the same cached profile / etf-info
        / holdings / sector-weightings the Profile and Holdings & Risk endpoints build from
        (12 h memory + `etf_snapshot_cache`), so a warm fund costs no upstream call. It never
        touches `get_etf_detail`, `_build_strategy` or `_generate_hook_text` (Gemini) and
        never the quote (no price here). Same fallbacks as the screen (`_ETF_REFERENCE` for
        the fee, holdings count and index), each labelled when used.

        Unknown is OMITTED and named in ``unavailable`` — never 0: a 0 expense ratio is the
        screen's "—", not "free"; a holding whose weight cannot be read keeps its name and
        loses its weight; NaN, inf, negative and bool weights are not weights. Never raises:
        ``{"symbol", "available": False, "error", "upstream": True}`` when nothing could be
        read. Concurrent calls for one symbol share one build.
        """
        sym = (symbol or "").strip().upper() if isinstance(symbol, str) else ""
        if not sym:
            return {"available": False, "error": "no fund symbol supplied"}
        inflight: Dict[str, "asyncio.Task"] = self.__dict__.setdefault(
            "_fund_facts_inflight", {})

        def _num(value: Any) -> Optional[float]:
            if isinstance(value, bool) or value is None:
                return None
            if isinstance(value, str):
                value = value.replace("%", "").replace(",", "").strip()
            try:
                f = float(value)
            except (TypeError, ValueError):
                return None
            return f if math.isfinite(f) else None

        def _text(value: Any, cap: int = 120) -> Optional[str]:
            if not isinstance(value, str):
                return None
            t = value.strip()
            if not t or t.lower() in ("n/a", "na", "--", "-", "—", "none", "null", "unknown"):
                return None
            return t if len(t) <= cap else t[: cap - 1].rstrip() + "…"

        def _day(value: Any) -> Optional[str]:
            if not isinstance(value, str) or len(value.strip()) < 10:
                return None
            try:
                datetime.strptime(value.strip()[:10], "%Y-%m-%d")
            except ValueError:
                return None
            return value.strip()[:10]

        def _money(value: float, currency: Optional[str]) -> str:
            # The code only when navCurrency gives one: an unconfirmed currency was printed as
            # "USD" (final review 2026-10-09) — the bare figure now, and a field below says it is
            # not confirmed (the financials tool's own convention).
            head = f"{currency} " if currency else ""
            for div, unit in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
                if abs(value) >= div:
                    return f"{head}{value / div:.1f}{unit}"
            return f"{head}{value:,.0f}"

        async def _build() -> Dict[str, Any]:
            try:
                fund = await self._get_fundamentals(sym)
            except Exception as e:  # noqa: BLE001 — degrade to an answered outage
                logger.warning("fund facts: fundamentals read failed for %s: %s: %s",
                               sym, type(e).__name__, e)
                return {"symbol": sym, "available": False, "upstream": True,
                        "error": "fund data could not be loaded right now"}
            fund = fund if isinstance(fund, dict) else {}
            info = fund.get("etf_info") if isinstance(fund.get("etf_info"), dict) else {}
            profile = fund.get("profile") if isinstance(fund.get("profile"), dict) else {}
            holders = fund.get("holders") if isinstance(fund.get("holders"), list) else []
            sector_rows = (fund.get("sector_weights")
                           if isinstance(fund.get("sector_weights"), list) else [])
            ref = _ETF_REFERENCE.get(sym, {})
            out: Dict[str, Any] = {"symbol": sym, "available": True}
            unavailable: List[str] = []
            notes: List[str] = []

            name = _text(info.get("name") or profile.get("companyName"), 160)
            if name:
                out["name"] = name
            for key, value in (
                ("issuer", info.get("etfCompany") or info.get("companyName")),
                ("index_tracked", info.get("indexTracked") or info.get("index")),
                ("asset_class", info.get("assetClass")),
                ("domicile", info.get("domicile")),
            ):
                t = _text(value)
                if t:
                    out[key] = t
            if "index_tracked" not in out and _text(ref.get("index")):
                out["index_tracked"] = ref["index"]
                notes.append("index_tracked is from Caydex's reference table")
            inception = _day(info.get("inceptionDate")) or _day(profile.get("ipoDate"))
            if inception:
                out["inception_date"] = inception
            else:
                unavailable.append("inception date")

            fee = _num(info.get("expenseRatio"))
            fee_source = "fund data"
            if fee is None or fee <= 0:
                fee = _num(ref.get("expense_ratio"))
                fee_source = "Caydex's reference table (may be dated)"
            if fee is not None and 0 < fee < 100:
                out["expense_ratio_percent"] = round(fee, 4)
                out["expense_ratio_basis"] = f"annual expense ratio, % of assets — from {fee_source}"
            else:
                unavailable.append("expense ratio")

            # A real 3-letter code or nothing (`currency_code`): "USDX" or "us$" is unknown, never
            # truncated into a code.
            from app.utils.currency import currency_code
            currency = currency_code(info.get("navCurrency"))
            aum = _num(info.get("assetsUnderManagement") or info.get("totalAssets")
                       or info.get("aum") or info.get("netAssets"))
            if aum is not None and aum > 0:
                out["assets_under_management"] = _money(aum, currency)
                if currency is None:
                    out["assets_under_management_currency"] = (
                        "not confirmed (the fund's NAV currency) — never assume US dollars")
            else:
                unavailable.append("assets under management")

            count = _num(info.get("holdingsCount") or info.get("numberOfHoldings"))
            count_from_ref = False
            if count is None or count <= 0:
                count = _num(ref.get("holdings"))
                count_from_ref = True
            if count is not None and count > 0:
                out["holdings_count"] = int(count)
                if count_from_ref:
                    notes.append("holdings_count is from Caydex's reference table (may be dated)")
            else:
                unavailable.append("number of holdings")

            # Top holdings, by weight (rows of unknown weight after the weighted ones).
            weighted: List[Tuple[float, Dict[str, Any]]] = []
            unweighted: List[Dict[str, Any]] = []
            seen: set = set()
            stamps: List[str] = []
            for row in holders:
                if not isinstance(row, dict):
                    continue
                label = _text(row.get("name") or row.get("companyName"), 100)
                ticker = _text(row.get("asset") or row.get("symbol"), 16)
                if not label and not ticker:
                    continue
                # Two lots of one issuer (a Treasury fund) share a name and carry no symbol:
                # without a symbol, only the same security id at the same weight is a repeat.
                ident = None if ticker else _text(row.get("isin") or row.get("securityCusip"), 32)
                key: Optional[Tuple[str, ...]] = None
                if ticker:
                    key = (ticker, (label or "").lower())
                elif ident:
                    raw = row.get("weightPercentage")
                    key = ("", (label or "").lower(), ident.upper(),
                           str(raw if raw is not None else row.get("weight")))
                if key is not None:
                    if key in seen:
                        continue
                    seen.add(key)
                item: Dict[str, Any] = {}
                if ticker:
                    item["symbol"] = ticker
                if label:
                    item["name"] = label
                w = _num(row.get("weightPercentage") if row.get("weightPercentage") is not None
                         else row.get("weight"))
                stamp = _day(row.get("updatedAt") or row.get("updated") or row.get("date"))
                if stamp:
                    stamps.append(stamp)
                if w is not None and 0 < w <= 100:
                    item["weight_percent"] = round(w, 2)
                    weighted.append((w, item))
                else:
                    unweighted.append(item)
            weighted.sort(key=lambda p: p[0], reverse=True)
            top = [item for _, item in weighted] + unweighted
            top = top[:10]
            if top:
                out["top_holdings"] = top
                known = [h["weight_percent"] for h in top if "weight_percent" in h]
                if known:
                    out["top_holdings_weight_percent"] = round(sum(known), 1)
                    if len(known) < len(top):
                        notes.append("top_holdings_weight_percent sums only the holdings "
                                     "listed with a weight")
            else:
                unavailable.append("top holdings")

            # Sector weights: etf-info's list first (the screen's source), else the
            # sector-weightings rows. The "Cash & Others" row is the screen's allocation input,
            # never a sector — matched exactly as the screen matches it ("cash" AND "other").
            sectors: List[Dict[str, Any]] = []
            info_sectors = [r for r in info.get("sectorsList") or [] if isinstance(r, dict)] \
                if isinstance(info.get("sectorsList"), list) else []
            source_rows = info_sectors or sector_rows

            def _row_weight(row: Dict[str, Any]) -> Optional[float]:
                return _num(row.get("exposure") if row.get("exposure") is not None
                            else row.get("weightPercentage")
                            if row.get("weightPercentage") is not None else row.get("weight"))

            def _is_cash_row(label: Optional[str]) -> bool:
                low = (label or "").lower()
                return "cash" in low and "other" in low

            for row in source_rows or []:
                if not isinstance(row, dict):
                    continue
                label = _text(row.get("industry") or row.get("sector") or row.get("name"), 60)
                w = _row_weight(row)
                if not label or w is None or w < 0 or w > 100:
                    continue
                if _is_cash_row(label):
                    continue
                sectors.append({"sector": label, "weight_percent": round(w, 2)})
            # The allocation's cash line, read from the SAME rows the screen's builder reads.
            # An unreadable one (NaN, a bool, out of range) is not 0% cash — the builder would
            # coerce it to 0, so the allocation is declined instead.
            lumped = False
            cash_unreadable = False
            for row in info_sectors:
                if not _is_cash_row(_text(row.get("industry") or row.get("sector"), 60)):
                    continue
                w = _row_weight(row)
                if w is None or w < 0 or w > 100:
                    cash_unreadable = True
                elif w >= 95:
                    lumped = True
                break   # the builder reads the first cash row only
            sectors.sort(key=lambda r: r["weight_percent"], reverse=True)
            if sectors:
                out["sector_weights"] = sectors[:11]
            else:
                unavailable.append("sector weights")

            # Asset allocation: the screen's OWN builder (`_build_asset_allocation`, the
            # Holdings & Risk endpoint's), never a re-derivation. FMP lumps a fund it cannot
            # break down (TLT, BND, GLD) into one "Cash & Others" row at 100%; copying that row
            # told the model a bond fund was all cash. The builder knows that 100% is the
            # underlying bonds or gold. Implausible output (a bucket < 0 or > 100, or a total
            # far from 100) is omitted and named, never shown.
            # An unstated class is "", never "Equity": the builder then makes no allocation
            # (all buckets 0, so it is declined below) instead of an inferred all-equity mix
            # for what may be a bond, gold or crypto fund (2026-12-21 deep check).
            asset_class = _known_text(info.get("assetClass"))
            if not asset_class:
                notes.append("the fund data does not state this fund's asset class, so its "
                             "asset allocation cannot be stated")
            allocation: Dict[str, float] = {}
            try:
                if cash_unreadable:
                    raise ValueError("the fund's cash-and-other weight is unreadable")
                alloc = self._build_asset_allocation(
                    sectors_list=info_sectors, asset_class=asset_class,
                    total_assets=aum if aum is not None and aum > 0 else 0.0,
                )
                buckets = {"equities": alloc.equities, "bonds": alloc.bonds,
                           "commodities": alloc.commodities, "crypto": alloc.crypto,
                           "cash": alloc.cash}
                values = [_num(v) for v in buckets.values()]
                if all(v is not None and 0 <= v <= 100 for v in values) \
                        and abs(sum(values) - 100.0) <= 1.0:
                    allocation = {k: round(float(v), 2) for k, v in buckets.items()
                                  if float(v) > 0}
            except Exception as e:  # noqa: BLE001 — the rest of the facts stand without it
                logger.warning("fund facts: asset allocation failed for %s: %s: %s",
                               sym, type(e).__name__, e)
                allocation = {}
            ac_low = asset_class.lower()
            decomposable_lump = any(t in ac_low for t in (
                "bond", "fixed", "income", "commodity", "gold", "alternative"))
            if allocation and lumped and not decomposable_lump \
                    and allocation.get("cash", 0.0) >= 95:
                # The same lump on a fund the builder has no rule for (an equity or currency
                # fund): "100% cash" would be the lump, not the fund. Declined, not shown.
                allocation = {}
                notes.append("the fund data lumps this fund's holdings into one 'cash and "
                             "other' line, so its asset allocation cannot be stated")
            if allocation:
                out["asset_allocation_percent"] = allocation
                if "cash" in allocation:
                    out["cash_and_other_percent"] = allocation["cash"]
                if lumped and decomposable_lump:
                    notes.append(
                        "asset_allocation_percent is Caydex's estimate, as on the fund's "
                        "screen: the fund data does not break this fund's holdings down, so "
                        "about 5% is assumed to be operating cash and the rest is the fund's "
                        "asset class")
                elif not info_sectors:
                    notes.append("asset_allocation_percent is inferred from the asset class, "
                                 "as on the fund's screen (no cash line in the fund data)")
            else:
                unavailable.append("asset allocation")

            info_stamp = _day(info.get("updatedAt"))
            as_of = info_stamp or (max(stamps) if stamps else None)
            if as_of:
                out["as_of"] = as_of
            else:
                out["as_of_note"] = "fund data cached within the last 12 hours"
            if unavailable:
                out["unavailable"] = unavailable
            if notes:
                out["notes"] = notes
            if not info and not holders and not name:
                return {"symbol": sym, "available": False, "upstream": True,
                        "error": "fund data could not be loaded right now"}
            return out

        task = inflight.get(sym)
        if task is None:
            task = asyncio.ensure_future(_build())
            inflight[sym] = task

            def _done(t: "asyncio.Task", s: str = sym) -> None:
                if inflight.get(s) is t:
                    inflight.pop(s, None)
                if not t.cancelled() and t.exception() is not None:
                    logger.warning("fund facts: build for %s raised %s", s, t.exception())

            task.add_done_callback(_done)
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — `_build` never raises; belt and braces
            logger.warning("fund facts: failed for %s: %s: %s", sym, type(e).__name__, e)
            return {"symbol": sym, "available": False, "upstream": True,
                    "error": "fund data could not be loaded right now"}
        return json.loads(json.dumps(result))

    def _build_sectors_from_info(
        self, sectors_list: List[Dict]
    ) -> List[ETFSectorWeightResponse]:
        """Build sector weights from etf/info sectorsList field.

        sectorsList uses 'industry' and 'exposure' keys (vs 'sector'/'weightPercentage'
        from the separate etf/sector-weightings endpoint). Both return the same data.
        """
        results = []
        for s in sectors_list:
            name = s.get("industry") or s.get("sector") or s.get("name") or "—"
            weight = s.get("exposure") or s.get("weightPercentage") or s.get("weight") or 0
            if isinstance(weight, str):
                try:
                    weight = float(weight.replace("%", ""))
                except (ValueError, TypeError):
                    weight = 0

            # Skip "Cash & Others" from sector display (used in asset allocation instead)
            if "cash" in name.lower() and "other" in name.lower():
                continue

            results.append(ETFSectorWeightResponse(
                name=name,
                weight=round(_finite_num(weight), 2),
            ))

        results.sort(key=lambda x: x.weight, reverse=True)
        return results

    def _build_asset_allocation(
        self, *, sectors_list: List[Dict], asset_class: str, total_assets: float,
    ) -> ETFAssetAllocationResponse:
        """Build asset allocation using real cash % from FMP sectorsList.

        FMP's sectorsList includes a "Cash & Others" entry with the actual
        cash allocation percentage. For the rest, we infer from asset_class.

        Edge case: For bond ETFs, FMP often reports sectorsList as
        [{"industry": "Cash & Others", "exposure": 100}] because it can't
        break down bond sectors. In that case, 100% is actually bonds, not cash.
        We detect this by checking if "Cash & Others" is the ONLY sector AND
        the asset class indicates bonds.

        An UNSTATED class ("") is no allocation: every bucket 0. The remainder used to go
        to equities by default, a composition nothing measured for a bond, gold or crypto
        fund FMP has no etf/info for (2026-12-21 deep check).
        """
        ac = _known_text(asset_class).lower()
        if not ac:
            return _no_asset_allocation(total_assets)
        is_bond_etf = "bond" in ac or "fixed" in ac or "income" in ac
        # Physical-commodity / gold / alternative funds are the OTHER case FMP can't
        # decompose: it lumps the whole fund into "Cash & Others". Without this a
        # 100%-Cash gold ETF renders as 100% cash in the donut (remaining=0 → the
        # commodities branch below gets nothing), diverging from the _infer path.
        is_commodity_etf = "commodity" in ac or "gold" in ac or "alternative" in ac

        # Extract real cash % from sectorsList
        cash_pct = 0.0
        has_only_cash_sector = False
        for s in sectors_list:
            name = (s.get("industry") or s.get("sector") or "").lower()
            if "cash" in name and "other" in name:
                # Mirror _build_sectors_from_info: FMP exposure can be a '%'-suffixed
                # string OR a non-finite token. A bare float() would ValueError on
                # "3.5%" (→500) or pass NaN into the REQUIRED equities/cash floats
                # (→ allow_nan=False 500). Strip '%' then coerce through _finite_num.
                _raw_cash = s.get("exposure") or s.get("weightPercentage") or 0
                if isinstance(_raw_cash, str):
                    _raw_cash = _raw_cash.replace("%", "").strip()
                raw_cash = round(_finite_num(_raw_cash), 2)
                # If "Cash & Others" is ~100% AND FMP can't break this fund down
                # (bond OR commodity/gold/alternative), the 100% is really the
                # underlying asset, not cash — keep only a token operational cash so
                # `remaining` flows into the correct bucket below.
                if raw_cash >= 95 and (is_bond_etf or is_commodity_etf):
                    has_only_cash_sector = True
                    cash_pct = 5.0  # Typical operational cash
                else:
                    cash_pct = raw_cash
                break

        # Determine primary allocation from asset class
        remaining = round(100.0 - cash_pct, 2)

        commodities = 0.0
        if is_bond_etf:
            equities, bonds, crypto = 0.0, remaining, 0.0
        elif "crypto" in ac or "bitcoin" in ac or "digital" in ac:
            equities, bonds, crypto = 0.0, 0.0, remaining
        elif "commodity" in ac or "gold" in ac or "alternative" in ac:
            # Commodities are neither equity nor cash; a gold ETF shown as
            # "equities" (or the sibling _infer path's "100% cash") corrupts the
            # allocation donut. Route into the dedicated commodities bucket.
            equities, bonds, crypto, commodities = 0.0, 0.0, 0.0, remaining
        else:
            # Default: equity
            equities, bonds, crypto = remaining, 0.0, 0.0

        return ETFAssetAllocationResponse(
            equities=equities,
            bonds=bonds,
            crypto=crypto,
            commodities=commodities,
            cash=cash_pct,
            total_assets=_fmt(total_assets),
        )

    # ── Chart helpers ─────────────────────────────────────────────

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
            # `None >= cutoff` raises TypeError; guard before comparing.
            if not date or date < cutoff:
                continue
            # A NaN close survives `close <= 0` (nan comparisons are False) and a
            # non-finite open/high/low/volume forwarded raw serialize as an invalid
            # JSON `NaN`/`Infinity` token — Starlette (allow_nan=False) then 500s
            # the WHOLE ETF detail. Route every OHLCV value through _finite_or_none.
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

    # ── Key statistics builder ────────────────────────────────────

    def _build_key_statistics(
        self, *, nav, total_assets, expense_ratio, avg_volume,
        dividend_yield, year_high, year_low, beta, price_avg_50,
        holdings_count, turnover, inception_date, asset_class,
        domicile, index_tracked,
    ) -> Tuple[List[KeyStatisticItem], List[KeyStatisticsGroupResponse]]:
        """Build both flat and grouped key statistics."""

        flat = [
            KeyStatisticItem(label="NAV", value=_fmt_dollar(nav)),
            KeyStatisticItem(label="Total Assets", value=_fmt(total_assets)),
            KeyStatisticItem(
                label="Expense Ratio",
                value=f"{expense_ratio}%" if expense_ratio else "—",
                is_highlighted=True,
            ),
            KeyStatisticItem(label="Avg. Volume", value=_fmt(avg_volume, 0, prefix="")),
            KeyStatisticItem(label="Dividend Yield", value=_pct(dividend_yield) if dividend_yield else "—"),
            KeyStatisticItem(label="52W High", value=_fmt_dollar(year_high)),
            KeyStatisticItem(label="52W Low", value=_fmt_dollar(year_low)),
            KeyStatisticItem(label="Beta", value=f"{beta:.2f}" if beta else "—"),
            KeyStatisticItem(label="50-Day Avg", value=_fmt_dollar(price_avg_50) if price_avg_50 else "—"),
            KeyStatisticItem(label="Holdings", value=str(holdings_count) if holdings_count else "—"),
            KeyStatisticItem(label="Turnover", value=_pct(turnover) if turnover else "—"),
            KeyStatisticItem(label="Inception", value=_format_date_readable(inception_date)),
        ]

        groups = [
            # Column 1: Price & NAV
            KeyStatisticsGroupResponse(statistics=[
                KeyStatisticItem(label="NAV", value=_fmt_dollar(nav)),
                KeyStatisticItem(label="52W High", value=_fmt_dollar(year_high)),
                KeyStatisticItem(label="52W Low", value=_fmt_dollar(year_low)),
                KeyStatisticItem(label="Avg. Volume", value=_fmt(avg_volume, 0, prefix="")),
                KeyStatisticItem(label="Beta", value=f"{beta:.2f}" if beta else "—"),
            ]),
            # Column 2: Fund Details
            KeyStatisticsGroupResponse(statistics=[
                KeyStatisticItem(label="Total Assets", value=_fmt(total_assets)),
                KeyStatisticItem(
                    label="Expense Ratio",
                    value=f"{expense_ratio}%" if expense_ratio else "—",
                    is_highlighted=True,
                ),
                KeyStatisticItem(label="Dividend Yield", value=_pct(dividend_yield) if dividend_yield else "—"),
                KeyStatisticItem(label="50-Day Avg", value=_fmt_dollar(price_avg_50) if price_avg_50 else "—"),
                KeyStatisticItem(label="Turnover", value=_pct(turnover) if turnover else "—"),
            ]),
            # Column 3: Structure
            KeyStatisticsGroupResponse(statistics=[
                KeyStatisticItem(label="Holdings", value=str(holdings_count) if holdings_count else "—"),
                KeyStatisticItem(label="Inception", value=_format_date_readable(inception_date)),
                KeyStatisticItem(label="Asset Class", value=asset_class),
                KeyStatisticItem(label="Domicile", value=domicile),
                KeyStatisticItem(label="Index", value=index_tracked),
            ]),
        ]

        return flat, groups

    # ── Performance periods builder (with S&P 500 comparison) ─────

    def _build_performance_periods(
        self, etf_hist: List[Dict], spy_hist: List[Dict], *, now: Optional[datetime] = None,
    ) -> List[PerformancePeriodResponse]:
        """Build performance periods with real S&P 500 comparison.
        Follows same pattern as stock_overview_service._build_performance_periods.

        The S&P side is measured over the ETF's OWN window — the dates of the two rows the
        ETF's return reads (`_sp_return_on_window`, `_sp_ytd_on_window`). Indexing each
        series by its own row position compared different dates whenever the ETF's rows
        had a gap or ended early (a halt, a delisting, an intermittently priced listing):
        identical price paths read "1 Month +0.36% · S&P +0.21%" (2026-12-21 deep check).
        Every rounded figure gets `+ 0.0`: `round(-0.004, 2)` is -0.0, which the app
        printed "+-0.00%" in green."""
        periods = []
        definitions = [
            ("1 Month", 21),
            ("YTD", None),
            ("1 Year", 252),
            ("3 Years", 756),
            ("5 Years", 1260),
            ("10 Years", 2520),
        ]
        spy_index = _dated_closes(spy_hist)
        for label, days in definitions:
            if days is None:
                etf_ret = _compute_ytd_return(etf_hist, now)
                sp_ret = (_sp_ytd_on_window(etf_hist, spy_hist, spy_index, now)
                          if etf_ret is not None else None)
            else:
                etf_ret = _compute_return(etf_hist, days)
                sp_ret = (_sp_return_on_window(etf_hist, spy_index, days)
                          if etf_ret is not None else None)

            if etf_ret is not None:
                vs_market = round(etf_ret - sp_ret, 2) + 0.0 if sp_ret is not None else None
                periods.append(PerformancePeriodResponse(
                    label=label,
                    change_percent=round(etf_ret, 2) + 0.0,
                    vs_market_percent=vs_market,
                    sp_return_percent=round(sp_ret, 2) + 0.0 if sp_ret is not None else None,
                ))
        return periods

    # ── Benchmark summary builder (proper CAGR) ──────────────────

    def _build_benchmark_summary(
        self, etf_hist: List[Dict], spy_hist: List[Dict],
        *, symbol: str = "", index_tracked: str = "",
    ) -> Optional[BenchmarkSummaryResponse]:
        """Annualised (CAGR) return for the ETF next to the S&P 500, SAME WINDOW.

        ⚠️ This used to measure each side over its own full history — "ETF CAGR: from
        ETF's first available date to today, S&P CAGR: from S&P's first available date
        to today" — and its docstring described the differing "Since" dates as expected
        behaviour. It then sent `benchmark_since_date=None`, so the card showed ONE date
        and the reader took it to cover both columns. It never did: FMP caps a daily
        series at 5,000 rows, which puts SPY's full-history fetch at 2006-10-05.

        MEASURED against the live API on 2026-08-23: ARKK read 13.0% vs 9.1% under the
        old code (ARKK from 2014-10-31, the S&P from 2006-10-05) and reads 13.0% vs 12.0%
        now — the old card tripled ARKK's apparent edge over the market. SPY against
        itself returns 9.1% vs 9.1%, which is the check that the alignment is real.

        `overlapping_cagrs` measures both sides over the window they share and hands back
        the date that describes both.
        """
        if not etf_hist or len(etf_hist) < 252:
            return None

        etf_cagr, sp_cagr, since_iso = overlapping_cagrs(
            etf_hist, spy_hist, label=f"etf:{symbol or '?'}",
        )
        if etf_cagr is None:
            return None

        return BenchmarkSummaryResponse(
            avg_annual_return=etf_cagr,
            # Required float on the wire (the shipped iOS build decodes a non-optional
            # Double), so "we could not measure it" travels in `benchmark_available`
            # rather than as a null — or, as before, as an indistinguishable 0.0.
            sp_benchmark=sp_cagr if sp_cagr is not None else 0.0,
            benchmark_name="S&P 500",
            since_date=format_since(since_iso, style="day"),
            badge_threshold=0.0,
            window_label="All-time",
            benchmark_available=sp_cagr is not None,
            # Contract D1: both columns are split-adjusted CLOSES, no distributions
            # reinvested — the card says "price change", not "return".
            return_basis="price",
            basis_note=BenchmarkSummaryResponse.PRICE_ONLY_NOTE,
        )

    @staticmethod
    def _stamp_price_basis(
        summary: Optional[BenchmarkSummaryResponse],
    ) -> Optional[BenchmarkSummaryResponse]:
        """Contract D1 for a summary read back from the `derived` row (12 h, Tier 1 + 2).

        A row persisted before D1 has no basis, and the shape gate there (`sma_50`) cannot
        tell it apart. Re-pulling every ETF's multi-thousand-row history to rebuild it
        would cost a full FMP fetch per symbol, while the basis itself is a constant of
        this builder — so a missing one is filled in here. A basis the row already carries
        is kept as stored.
        """
        if summary is None or summary.return_basis is not None:
            return summary
        return summary.model_copy(update={
            "return_basis": "price",
            "basis_note": BenchmarkSummaryResponse.PRICE_ONLY_NOTE,
        })

    # ── Holdings builder ──────────────────────────────────────────

    def _build_top_holdings(
        self, holders: List[Dict]
    ) -> List[ETFTopHoldingResponse]:
        results = []
        for h in holders[:10]:
            weight = h.get("weightPercentage") or h.get("weight") or 0
            if isinstance(weight, str):
                try:
                    weight = float(weight.replace("%", ""))
                except (ValueError, TypeError):
                    weight = 0
            results.append(ETFTopHoldingResponse(
                symbol=h.get("asset") or h.get("symbol") or "—",
                name=h.get("name") or h.get("companyName") or "—",
                weight=round(_finite_num(weight), 2),
            ))
        return results

    # ── Sector weights builder ────────────────────────────────────

    def _build_sector_weights(
        self, sector_raw: List[Dict]
    ) -> List[ETFSectorWeightResponse]:
        results = []
        for s in sector_raw:
            weight = s.get("weightPercentage") or s.get("weight") or "0"
            if isinstance(weight, str):
                try:
                    weight = float(weight.replace("%", ""))
                except (ValueError, TypeError):
                    weight = 0
            sector_name = s.get("sector") or s.get("name") or "—"
            results.append(ETFSectorWeightResponse(
                name=sector_name,
                weight=round(_finite_num(weight), 2),
            ))
        # Sort largest first
        results.sort(key=lambda x: x.weight, reverse=True)
        return results

    # ── Concentration builder ─────────────────────────────────────

    def _build_concentration(
        self, top_holdings: List[ETFTopHoldingResponse]
    ) -> ETFConcentrationResponse:
        top_10 = top_holdings[:10]
        total_weight = sum(h.weight for h in top_10)
        n = len(top_10)

        # No holdings data → report honestly instead of mislabeling an unknown
        # fund as "well diversified" (green / low-risk) off a 0% total weight.
        # Rows whose weights are ALL unknown (`_build_top_holdings` writes a missing weight
        # as 0) are the same absence: "Only 0% in the top 10 holdings — well diversified"
        # was a verdict on nothing (2026-12-21 deep check).
        if n == 0 or not total_weight > 0:
            return ETFConcentrationResponse(
                top_n=0,
                weight=0.0,
                insight="Holdings data isn't available for this fund yet.",
            )

        # Grammar for one row, and "holdings", not "companies": a bond fund holds bonds and
        # a bullion trust one bar list — "just 1 companies" read wrong twice over.
        top = "the top holding" if n == 1 else f"the top {n} holdings"

        # Boundaries aligned with Swift ETFConcentrationLevel:
        #   < 20% → low (Well Diversified)
        #   20-35% → moderate (Moderate)
        #   >= 35% → high (Concentrated)
        if n == 1 and total_weight >= 95:
            insight = (
                "This fund holds a single position, so its value rides on that one holding."
            )
        elif total_weight >= 35:
            insight = (
                "Over a third of your money is in a single holding. "
                "If it stumbles, this fund feels it."
                if n == 1 else
                f"Over a third of your money is in just {n} holdings. "
                "If they stumble, this fund feels it."
            )
        elif total_weight >= 20:
            insight = (
                f"{top[0].upper()}{top[1:]} {'makes' if n == 1 else 'make'} up "
                f"{total_weight:.0f}% — moderate concentration with reasonable "
                "diversification."
            )
        else:
            insight = (
                f"Only {total_weight:.0f}% in {top} — "
                "this fund is well diversified across many holdings."
            )

        return ETFConcentrationResponse(
            top_n=n,
            weight=round(total_weight, 1),
            insight=insight,
        )

    # ── Dividend history builder ──────────────────────────────────

    def _build_dividend_history(
        self, dividends: List[Dict]
    ) -> List[ETFDividendPaymentResponse]:
        results = []
        for d in dividends:
            div_amount = d.get("dividend") or d.get("adjDividend") or d.get("amount") or 0
            ex_date = d.get("date") or d.get("recordDate") or ""
            pay_date = d.get("paymentDate") or d.get("payDate") or ""

            results.append(ETFDividendPaymentResponse(
                dividend_per_share=f"${float(div_amount):.4f}" if div_amount else "—",
                ex_dividend_date=_format_date_readable(ex_date),
                pay_date=_format_date_readable(pay_date),
            ))
        return results

    # ── Pay frequency inference ───────────────────────────────────

    def _infer_pay_frequency(self, dividends: List[Dict]) -> str:
        """Infer dividend pay frequency from payment dates."""
        if not dividends or len(dividends) < 2:
            return "—"

        dates = []
        for d in dividends[:8]:
            date_str = d.get("date") or d.get("recordDate") or ""
            try:
                dates.append(datetime.strptime(date_str, "%Y-%m-%d"))
            except (ValueError, TypeError):
                continue

        if len(dates) < 2:
            return "—"

        # Compute average gap between payments
        gaps = []
        for i in range(1, len(dates)):
            gaps.append(abs((dates[i - 1] - dates[i]).days))

        # ⚠️ Consistency before cadence. The dates now come from a derivation with a
        # detection floor (`_DIVIDEND_FACTOR_EPS`): a low-yield quarterly payer can
        # surface only 2 of its 4 ex-dates, which average to ~182 days and read as a
        # confident "Semi-Annually"; Q1+Q4 alone read "Annually". Two gaps that agree
        # cannot tell a partial detection from a real cadence, so a label needs at least
        # three gaps of the same size. Thin evidence degrades to "—" — the honest answer,
        # and what the card already showed before the derivation existed.
        if len(gaps) < 3 or not gaps or max(gaps) > 1.5 * min(gaps) or min(gaps) <= 0:
            return "—"

        avg_gap = sum(gaps) / len(gaps)

        if avg_gap < 45:
            return "Monthly"
        elif avg_gap < 120:
            return "Quarterly"
        elif avg_gap < 240:
            return "Semi-Annually"
        else:
            return "Annually"

    # ── Asset allocation inference ────────────────────────────────

    def _infer_asset_allocation(
        self, *, asset_class: str, total_assets: float,
    ) -> ETFAssetAllocationResponse:
        """Infer asset allocation from asset class (FMP doesn't provide granular breakdown).

        An UNSTATED class ("") infers nothing: every bucket 0, never the 99.5% equities /
        0.5% cash of the default arm below (2026-12-21 deep check)."""
        ac = _known_text(asset_class).lower()
        if not ac:
            return _no_asset_allocation(total_assets)
        commodities = 0.0
        if "bond" in ac or "fixed" in ac:
            equities, bonds, crypto, cash = 0, 95, 0, 5
        elif "crypto" in ac or "bitcoin" in ac:
            equities, bonds, crypto, cash = 0, 0, 95, 5
        elif "commodity" in ac or "gold" in ac or "alternative" in ac:
            # Was "0,0,0,100" (a gold ETF shown as 100% cash). Route into the
            # dedicated commodities bucket, matching _build_asset_allocation so the
            # detail screen and /holdings-risk endpoint agree.
            equities, bonds, crypto, cash, commodities = 0, 0, 0, 5, 95
        elif "real estate" in ac or "reit" in ac:
            equities, bonds, crypto, cash = 95, 0, 0, 5
        else:
            equities, bonds, crypto, cash = 99.5, 0, 0, 0.5

        return ETFAssetAllocationResponse(
            equities=equities,
            bonds=bonds,
            crypto=crypto,
            commodities=commodities,
            cash=cash,
            total_assets=_fmt(total_assets),
        )

    # ── Related ETFs builder ──────────────────────────────────────

    async def _build_related_etfs(
        self, symbol: str
    ) -> List[RelatedTickerResponse]:
        """Fetch related ETFs: curated table first, then FMP peers as fallback.

        Strategy:
          1. If symbol is in the curated _RELATED_ETFS table, use those (high quality).
          2. Otherwise, try FMP's stock peers endpoint.
          3. If FMP returns nothing, use _DEFAULT_RELATED.
        """
        from_peers = False
        if symbol in _RELATED_ETFS:
            related_symbols = _RELATED_ETFS[symbol]
        else:
            # Try FMP peers endpoint
            try:
                fmp_peers = await self.fmp.get_stock_peers(symbol)
                # Filter out mutual funds (5-char tickers ending in X) and non-alpha.
                # De-duplicated, self excluded, then a prefix of `_RELATED_PEER_PREFIX`
                # (not 6): a peer that is not an ETF, or has no price or day change, is
                # dropped AFTER pricing, and a 6-long prefix left nothing to backfill it —
                # the rail shrank to 3 cards (2026-12-21 deep check). Cut to 6 at the end.
                related_symbols = list(dict.fromkeys(
                    p for p in (fmp_peers or [])
                    if isinstance(p, str) and 2 <= len(p) <= 5 and p.isalpha()
                    and p.isupper() and not (len(p) == 5 and p.endswith("X"))
                    and p != symbol
                ))[:_RELATED_PEER_PREFIX]
                if related_symbols:
                    from_peers = True
                    logger.info(f"Related ETFs from FMP peers for {symbol}: {related_symbols}")
                else:
                    related_symbols = _DEFAULT_RELATED
            except Exception as e:
                logger.warning(f"FMP peers failed for {symbol}: {e}")
                related_symbols = _DEFAULT_RELATED

        # Exclude self
        related_symbols = [s for s in related_symbols if s != symbol]
        if not from_peers:
            related_symbols = related_symbols[:6]

        related = await self._price_related_etfs(symbol, related_symbols, etf_only=from_peers)
        if from_peers and not related:
            # No peer survived as a priced ETF: the default rail rather than none.
            logger.info(
                "Related ETFs for %s: no FMP peer is a priced ETF — using the default list",
                symbol,
            )
            related = await self._price_related_etfs(
                symbol, [s for s in _DEFAULT_RELATED if s != symbol][:6], etf_only=False,
            )
        return related[:6]

    async def _price_related_etfs(
        self, symbol: str, related_symbols: List[str], *, etf_only: bool,
    ) -> List[RelatedTickerResponse]:
        """Price `related_symbols` in ONE batched read and keep the rows the rail can show.

        `etf_only` (the FMP stock-peers fallback): keep only rows the price source marks
        `isEtf` True. `/stock-peers` is a COMPANY-peer endpoint and the app opens every card
        as an ETF screen, so an operating company there opened an ETF detail for a stock
        (2026-12-21 deep check). The curated and default lists are ETFs by construction.
        """
        if not related_symbols:
            return []

        # ONE `batch-quote` request for the peers instead of one `/quote` each. Same
        # field set (verified live), so this is a pure call-count reduction.
        try:
            rows = await price_source(self).get_quotes_list(related_symbols)
        except Exception as e:
            logger.warning(
                "Related-ETF batch quote failed for %s: %s: %s",
                symbol, type(e).__name__, e,
            )
            rows = []
        by_symbol = {
            str(r.get("symbol", "")).upper(): r
            for r in (rows or [])
            if isinstance(r, dict) and r.get("symbol")
        }

        related = []
        not_etfs: List[str] = []
        for sym in related_symbols:
            res = by_symbol.get(sym.upper())
            if not res:
                continue
            if etf_only and res.get("isEtf") is not True:
                not_etfs.append(sym)
                continue
            # Three-state reads, and an `is None` chain rather than `a or b` (which folds
            # a genuine 0.0 into the fallback key). `_finite_num(None)` is 0.0, and
            # `RelatedTickerResponse.change_percent` is a non-Optional Double on iOS
            # coloured off `>= 0`, so an UNKNOWN change used to render "+0.0%" in green:
            # the batch path (`price_service._from_screener`) answers
            # `changePercentage: None` for exactly a stale or missing close snapshot —
            # 46 stale symbols per batch in the 2026-09-17 log — and the whole `closes`
            # map degrades to `{}` on a Supabase error, which painted every sibling on
            # every ETF screen as a fabricated flat day. Mirror the crypto rail
            # (`crypto_service._build_related_cryptos`): OMIT the row, keep a real 0.0.
            rel_price = _finite_or_none_num(res.get("price"))
            rel_change = _finite_or_none_num(res.get("changePercentage"))
            if rel_change is None:
                rel_change = _finite_or_none_num(res.get("changesPercentage"))
            if rel_price is None or rel_price <= 0:
                logger.warning(
                    "Related ETF %s (for %s) has no usable price — omitting the row "
                    "rather than rendering $0.00", sym, symbol,
                )
                continue
            if rel_change is None:
                logger.info(
                    "Related ETF %s (for %s) has a price but no day change — omitting "
                    "the row rather than rendering a green +0.0%%", sym, symbol,
                )
                continue
            related.append(RelatedTickerResponse(
                symbol=sym,
                name=res.get("name") or sym,
                price=rel_price,
                change_percent=round(rel_change, 2),
            ))
        if not_etfs:
            logger.info(
                "Related ETFs for %s: dropped FMP peer(s) that are not ETFs: %s",
                symbol, ", ".join(not_etfs),
            )
        return related

    # ── News builder ──────────────────────────────────────────────

    def _build_news(
        self, raw_articles: List[Dict]
    ) -> List[ETFNewsArticleResponse]:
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
            articles.append(ETFNewsArticleResponse(
                headline=item.get("title") or item.get("headline") or "",
                source_name=item.get("site") or item.get("source") or "Unknown",
                source_icon=None,
                sentiment="neutral",
                published_at=published,
                thumbnail_url=item.get("image") or item.get("thumbnail_url"),
                related_tickers=[
                    s.strip() for s in (item.get("symbol") or "").split(",") if s.strip()
                ],
                summary_bullets=[],
                article_url=item.get("url") or item.get("article_url"),
            ))
        return articles

    # ── Identity Rating (100% FMP data) ────────────────────────────

    def _build_identity_rating(
        self, *, total_assets: float, beta: float, expense_ratio: float,
        inception_date: str, holdings_count: int,
    ) -> ETFIdentityRatingResponse:
        """
        Build identity rating from FMP data only.

        Score (1-5): Composite of AUM, age, expense ratio, and diversification.
        Volatility: Directly from beta.
        """
        # ── Score: weighted composite ────────────────────────────
        # AUM component (0-2 points)
        if total_assets > 50_000_000_000:
            aum_pts = 2.0
        elif total_assets > 10_000_000_000:
            aum_pts = 1.5
        elif total_assets > 1_000_000_000:
            aum_pts = 1.0
        elif total_assets > 100_000_000:
            aum_pts = 0.5
        else:
            aum_pts = 0.0

        # Age component (0-1 point) — older = more proven
        age_years = 0
        if inception_date:
            try:
                inception = datetime.strptime(inception_date, "%Y-%m-%d")
                age_years = (datetime.now() - inception).days / 365.25
            except (ValueError, TypeError):
                pass
        if age_years > 15:
            age_pts = 1.0
        elif age_years > 7:
            age_pts = 0.7
        elif age_years > 3:
            age_pts = 0.4
        else:
            age_pts = 0.1

        # Expense ratio component (0-1 point) — lower = better.
        #
        # ⚠️ `expense_ratio <= 0` means UNAVAILABLE, not free (the net-yield builder says
        # so in as many words: "expense_ratio == 0 here means the value is UNAVAILABLE …
        # NOT a genuinely free fund"). Scoring it against `<= 0.05` therefore awarded the
        # CHEAPEST-possible full point to a fund whose fee we never learned, inflating the
        # rating exactly when we know least. The component is DROPPED instead and the
        # remaining three are rescaled, so the score stays 0-5 and an unknown fee neither
        # helps nor punishes.
        fee_known = expense_ratio > 0
        if not fee_known:
            # MIDPOINT, not full marks and not zero. Rescaling the other three components
            # instead was tried and rejected: the AUM band is worth 2 points, so a large
            # well-diversified fund came out level with the cheapest fund in the catalogue
            # anyway. Scoring the unknown dimension as average is strictly below a known
            # cheap fee and strictly above a known expensive one, which is the whole point.
            fee_pts = 0.5
        elif expense_ratio <= 0.05:
            fee_pts = 1.0
        elif expense_ratio <= 0.15:
            fee_pts = 0.8
        elif expense_ratio <= 0.40:
            fee_pts = 0.5
        elif expense_ratio <= 0.75:
            fee_pts = 0.2
        else:
            fee_pts = 0.0

        # Diversification component (0-1 point)
        if holdings_count >= 500:
            div_pts = 1.0
        elif holdings_count >= 100:
            div_pts = 0.7
        elif holdings_count >= 30:
            div_pts = 0.4
        else:
            div_pts = 0.1

        raw_score = aum_pts + age_pts + fee_pts + div_pts  # 0-5
        # Half-up, not Python's half-to-even `round`: the component values are fixed, so
        # exact .5 sums are common (2.0 + 1.0 + 0.8 + 0.7 == 4.5), and `round` sent 4.5 DOWN
        # to 4 while 3.5 went UP to 4. The epsilon absorbs float noise such as 4.4999999.
        score = max(1, min(5, int(math.floor(raw_score + 0.5 + 1e-9))))

        # ── Volatility from beta ─────────────────────────────────
        # `beta` reaches here as 0.0 when it is UNKNOWN (`_finite_num` on a missing profile
        # beta — the Beta key stat beside it reads "—"), and a beta near zero says only
        # that the fund does not move WITH the market, not how much it moves (T-bills and
        # gold both sit there). Neither may produce a label: it used to read "Low
        # Volatility" for an unknown beta and "High Volatility" for -0.002 (2026-12-21
        # deep check). Only a clearly inverse fund (beta <= -0.5) is "High" on its sign.
        b = _finite_or_none_num(beta)
        if b is None or abs(b) < _BETA_LABEL_FLOOR:
            vol_label = "Volatility unknown"
        elif b <= -0.5:
            vol_label = "High Volatility"
        elif abs(b) < 0.8:
            vol_label = "Low Volatility"
        elif abs(b) < 1.2:
            vol_label = "Moderate Volatility"
        else:
            vol_label = "High Volatility"

        return ETFIdentityRatingResponse(
            score=score,
            max_score=5,
            volatility_label=vol_label,
        )

    # ── Strategy (FMP for tags, Gemini for hook text only) ───────

    async def _build_strategy(
        self, *, symbol: str, name: str, description: str,
        asset_class: str, index_tracked: str, holdings_count: int,
        top_holdings: List[ETFTopHoldingResponse],
        top_sectors: List[ETFSectorWeightResponse],
    ) -> ETFStrategyResponse:
        """
        Build strategy snapshot.
        Tags: `_strategy_tags` (asset class, index, the fund's own name); may be empty.
        Hook: Gemini generates a punchy one-liner; falls back to template.
        """
        tags = _strategy_tags(name=name, asset_class=asset_class, index_tracked=index_tracked)

        # ── Hook: Gemini for creative text, fallback to template ──
        fallback_hook = self._build_hook_fallback(
            asset_class=asset_class,
            index_tracked=index_tracked,
            holdings_count=holdings_count,
        )

        hook = await self._generate_hook_text(
            symbol=symbol,
            name=name,
            description=description,
            asset_class=asset_class,
            index_tracked=index_tracked,
            holdings_count=holdings_count,
            top_holdings=top_holdings,
            top_sectors=top_sectors,
            fallback=fallback_hook,
        )

        return ETFStrategyResponse(hook=hook, tags=tags)

    def _build_hook_fallback(
        self, *, asset_class: str, index_tracked: str, holdings_count: int,
    ) -> str:
        """Template-based hook when Gemini is unavailable. States only what is known."""
        kind, index_name = _index_kind(index_tracked)
        # 0 = unknown; 1 is a bullion trust's single line, which says nothing useful.
        tail = f", with {holdings_count:,} holdings." if holdings_count > 1 else "."
        if kind == "index":
            return f"Tracks the {index_name}{tail}"
        what = f"{(asset_class or '').strip().lower()} fund".strip()
        if kind == "active":
            return f"An actively managed {what}{tail}"
        return f"{'An' if what[0] in 'aeiou' else 'A'} {what}{tail}"

    async def _generate_hook_text(
        self, *, symbol: str, name: str, description: str,
        asset_class: str, index_tracked: str, holdings_count: int,
        top_holdings: List[ETFTopHoldingResponse],
        top_sectors: List[ETFSectorWeightResponse],
        fallback: str,
    ) -> str:
        """The one-sentence plain-English hook, WITHOUT ever blocking on Gemini.

        Lookup order:
          1. Tier-1 in-process dict (1h)
          2. Tier-2 `etf_snapshot_cache` category `ai_hook` (12h) — NEW; the hook used to
             live in the process dict alone, so every redeploy and every hour made the
             next viewer pay for it *inline*
          3. The deterministic `fallback` the caller already built, returned IMMEDIATELY,
             with Gemini fired behind the response

        The fallback is the same sentence a Gemini failure has always produced, so nothing
        regresses by not waiting — and SCHD's cold detail build stops carrying a Gemini
        round trip (measured 5.89s cold vs 0.14s warm) that a stall could stretch to
        `GEMINI_REQUEST_TIMEOUT_SECONDS` (90s).
        """
        cache_key = f"etf_hook_{symbol}"
        cached = _cache_get(cache_key, _AI_CACHE_TTL_SECONDS)
        if cached:
            return cached

        db = await asyncio.to_thread(self._tier2_get, symbol, "ai_hook")
        restored = _hook_from_tier2(db, symbol)
        if restored:
            logger.info("ETF ai_hook tier-2 HIT for %s", symbol)
            _cache_set(cache_key, restored, _AI_CACHE_TTL_SECONDS)
            return restored

        # SHORT TTL on the fallback: the long one belongs to real AI prose, and pinning
        # the template for an hour would both outlive and hide the refresh below.
        _cache_set(cache_key, fallback, _AI_FALLBACK_TTL_SECONDS)

        if symbol not in _ai_refresh_inflight:
            _ai_refresh_inflight.add(symbol)
            _spawn_background(
                self._refresh_hook_text(
                    symbol=symbol, name=name, description=description,
                    asset_class=asset_class, index_tracked=index_tracked,
                    holdings_count=holdings_count, top_holdings=top_holdings,
                    top_sectors=top_sectors, fallback=fallback,
                ),
                name=f"etf-ai-hook:{symbol}",
            )

        return fallback

    async def _refresh_hook_text(
        self, *, symbol: str, name: str, description: str,
        asset_class: str, index_tracked: str, holdings_count: int,
        top_holdings: List[ETFTopHoldingResponse],
        top_sectors: List[ETFSectorWeightResponse],
        fallback: str,
    ) -> None:
        """Background: ask Gemini for the hook and write BOTH tiers.

        Nobody awaits this, so it must never raise into the void — `_spawn_background`
        gives it a strong reference and a done-callback, and the `except` below keeps a
        Gemini failure at WARNING with the symbol attached. On failure the short-TTL
        fallback entry simply expires and the next viewer retries.
        """
        cache_key = f"etf_hook_{symbol}"
        try:
            try:
                gemini = get_gemini_client()

                holdings_text = ", ".join(
                    f"{h.symbol if h.symbol != '—' else h.name} ({h.weight}%)"
                    for h in top_holdings[:5]
                    if h.weight > 0 and (h.symbol != "—" or h.name != "—")
                ) or "Unknown"
                sectors_text = ", ".join(
                    f"{s.name} ({s.weight}%)" for s in top_sectors[:3]
                ) or "Unknown"
                kind, index_name = _index_kind(index_tracked)
                index_line = {"index": index_name, "active": "none (actively managed)"}.get(
                    kind, "Unknown")

                prompt = f"""Write ONE sentence (max 120 characters) that explains what this ETF does in plain English for a beginner investor.

ETF: {symbol} — {name}
Asset Class: {(asset_class or '').strip() or 'Unknown'}
Index Tracked: {index_line}
Holdings: {holdings_count if holdings_count > 0 else 'Unknown'}
Top Holdings: {holdings_text}
Top Sectors: {sectors_text}
Description: {(description or 'N/A')[:200]}

RULES:
- Max 120 characters total
- Plain English, no jargon
- Be direct and specific about what this fund actually does
- Use only the facts above. Leave out anything marked Unknown: never guess an index, a holdings count, or whether the fund is active or passive
- Do NOT start with "This ETF" or "This fund"
- Output ONLY the sentence, nothing else"""

                ai_response = await gemini.generate_text(
                    prompt=prompt,
                    # Wrapped: IDENTITY_RULE + ADVICE_BOUNDARY (see persona_config).
                    system_instruction=neutral_system_instruction(
                        "You are a concise financial writer. Output only the requested sentence."
                    ),
                    # Read per call (Railway variable, default "gemini-2.5-flash" = the
                    # string that was hard-coded here until 2026-11-16).
                    model_name=settings.ETF_AI_MODEL,
                    cache=False,   # a malformed answer must not be replayed to the retry
                    # No thinking — the output is ONE sentence of at most 120 characters.
                    # See index_service for the measurement behind this.
                    thinking_budget=0,
                )

                finish = ai_response.get("finish_reason")
                if not _is_clean_finish(finish):
                    logger.warning(
                        "Gemini hook for %s was cut (finish_reason=%s) — the fallback stands",
                        symbol, finish,
                    )
                    return
                text = ai_response.get("text", "").strip().strip('"').strip("'")
                # Remove any markdown or extra content
                text = text.split("\n")[0].strip()

                if text and len(text) <= _HOOK_MAX_CHARS:
                    hook = text
                    _cache_set(cache_key, hook, _AI_CACHE_TTL_SECONDS)
                    # Persist so a redeploy, a new Railway instance or the next hour does
                    # not re-pay for this. 12h via `_TIER2_TTL_HOURS`.
                    await asyncio.to_thread(
                        self._tier2_put, symbol, "ai_hook", {"hook": hook}
                    )
                    logger.info("ETF hook refreshed for %s: %s", symbol, hook)
                else:
                    logger.warning(
                        "Gemini hook too long or empty for %s — the fallback stands", symbol
                    )

            except Exception as e:
                logger.warning(
                    "ETF hook refresh failed for %s (%s: %s) — the fallback stands",
                    symbol, type(e).__name__, e,
                )

        finally:
            _ai_refresh_inflight.discard(symbol)


# ── Singleton ────────────────────────────────────────────────────

_etf_service: Optional[ETFService] = None


def get_etf_service() -> ETFService:
    global _etf_service
    if _etf_service is None:
        _etf_service = ETFService()
    return _etf_service
