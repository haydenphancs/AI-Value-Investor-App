"""Ask Cay AI's financials tool, `check_company_financials`: a company's reported figures.

WHY THIS EXISTS (the "Caydex data first" audit, 2026-10-08). Licensed, already-cached company
figures — statements, margins, the balance sheet, earnings results and dates, analysts'
revenue/EPS estimates, valuation multiples and the fair-value model, segments, dividends and
splits — never reached chat. Only the stock on screen got a thin enrichment; a NORMAL chat, or
any other ticker, got nothing, and the model answered revenue and EPS from memory.

WHAT IT READS — nothing new is fetched here. Only the cache-aside services the Financials and
Overview tabs already use (their in-memory and Supabase tiers and their in-flight dedup), so a
figure here is the figure on the screen:
  * `StockOverviewService.get_key_facts` — the Overview's Key Stats rows (the same builder),
    the statements' and the listing's currencies, the latest annual balance sheet's totals,
    and the fund flags;
  * `GrowthService` (revenue, GAAP diluted EPS, net income, operating income, free cash flow,
    and since 2026-11-14 operating cash flow and capital expenditure — the cash spent, shown
    positive; a bank's, insurer's, lender's or broker's free and operating cash flow are named
    "not meaningful for this company", never missing), `ProfitPowerService` (margins),
    `HealthSnapshotService`, `EarningsService` (results against estimates, the next report
    date), `ValuationSnapshotService` (multiples; the Caydex fair value only while
    `DCF_ENABLED`, else the third-party DCF, labelled so),
    `RevenueBreakdownService` (segments, as the Financials tab draws them: its names and its fold
    of unattributed revenue into "Other", `tab_revenue_sources`), `SignalOfConfidenceService`
    (dividends) and
    `CorporateActionsService.get_split_rows` (splits);
  * `AnalystService.get_analysis().estimates` ONLY while `analyst_estimates_available()` — the
    loader keeps nothing else from that response: ratings, price targets, grades and their
    distributions never leave it (they are outside the data licence).
Never Gemini, never the overview/index/ETF/crypto detail pipelines (each can call it).

COLD PATH. Every source runs as its own task; the tool waits at most `_BLOCK_WAIT_SECONDS`
(inside the 20 s handler ceiling, `gemini._TOOL_TIMEOUTS`). A source still running reads "not
loaded in this answer" — never zero — and keeps running (strong references in `_side_tasks`)
so the next question finds its cache warm. Concurrent calls for the same (ticker, section) —
parallel specialists — share one build (`_inflight`), and two sections asked in one round share
each SOURCE read (`_source_tasks`, per (source, ticker)): every section reads the key facts, and
a cold key-facts read is the overview's whole fundamentals fan-out.

A build that came back EMPTY because its own upstream legs failed (a degraded health or
valuation card, a fundamentals bundle with no profile or no balance sheet) is "did not load",
never "none reported" — an answered absence is only what a complete build says.

THE RESULT is compact text per period ("FY2025: 391.04B, +2.0% YoY, industry median +5.1%
YoY"), newest first, every block with its period, basis and currency (statements are never
converted; a price-based figure is in the trading currency, a statement figure in the reporting
currency; a missing currency is "not confirmed", never assumed US dollars). NaN, inf, None and
bools are omitted, never shown as 0; a negative figure keeps its sign. It trims itself below the
tool-result cap (`_fit`: oldest periods first, `shortened` stamped) so the blind pruner never
cuts it. No vendor is named anywhere in it (IDENTITY_RULE).

OLDER PERIODS (2026-10-09, eval `hallucination-bait`). The growth and margins lists show only the
newest periods, and read alone they said "the data goes back to Q4 2024" for a company whose
cache holds ~16 fiscal years and ~80 quarters. So every growth and margins block carries
`history` — the first and last fiscal year and quarter of the WHOLE cached series — and the
optional `period` (`chat_tools.normalize_period`: one fiscal year or quarter, never echoed) reads
that period's rows from the same series in the summary, growth and margins sections. An absent
period is answered from the real series: before its first period ("starts at"), after its last
(not reported yet / not ended yet / in the future) or a gap inside it — never "does not exist".
Fiscal is not calendar: `fiscal_calendar` places the period against the calendar from the latest
annual balance sheet's own period end (Apple's fiscal Q3 ends around June).
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
import re
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from app.services.agents.chat_tools import (
    FINANCIAL_SECTIONS,
    FINANCIALS_TOOL,
    FiscalPeriod,
    normalize_period,
    normalize_section,
    two_digit_year,
)
from app.services.asset_class import detect_asset_class
from app.utils.segment_names import OTHER_SEGMENT_NAME as _OTHER_ROW
from app.services.chat_security import neutralize_fences, normalize_text, sanitize_symbol
from app.services.price_service import price_source

logger = logging.getLogger(__name__)

# Below the tool-result cap (`GEMINI_TOOL_RESULT_MAX_CHARS`, 8000) so the structural pruner never
# cuts this result blind — plus room for the handler's fixed section note (`chat_tools`), which
# is added after this tool returns.
_BUDGET_MARGIN = 600
_NOTE_RESERVE = 300
# How long one answer waits for a source (inside the 20 s handler ceiling).
_BLOCK_WAIT_SECONDS = 15.0
_ANNUAL_ROWS = 5
_QUARTER_ROWS = 8
_EARNINGS_ROWS = 6
_ESTIMATE_ROWS = 5
_SEGMENT_ROWS = 12
_DIVIDEND_YEARS = 6
_SPLIT_ROWS = 10
_SPLIT_LOOKBACK_YEARS = 10
_LABEL_MAX = 24
_NAME_MAX = 60
_TEXT_MAX = 240
# Beyond these a figure is a unit or digit glitch, not data: omitted (and logged), never shown.
_MONEY_MAX = 1e18
_PER_SHARE_MAX = 1e9
_PCT_MAX = 1e7

_PLACEHOLDERS = frozenset({"", "-", "—", "N/A", "n/a"})

_NOT_LOADED = "not loaded in this answer (still loading) - never treat it as zero or none"
_FAILED = "could not be loaded right now - never treat it as zero or none"
_SHORTENED = ("some periods or detail were left out to fit this answer: anything not listed "
              "was not loaded - never zero or none")

_HOW_TO_READ = (
    "Caydex's financial data, newest period first. FY = fiscal year, Q = fiscal quarter, TTM = "
    "trailing twelve months. Give every figure with its period, its basis and its currency. "
    "Anything under 'unavailable', or absent, was not loaded - never treat it as zero or none "
    "(a series under 'not_meaningful_for_this_company' is left out on purpose). "
    "In Key Stats, 'Neg.' means the multiple is not meaningful because earnings are negative, "
    "and a Dividends value of 'None' means the company pays no dividend. Estimates are analysts' "
    "forecasts, not reported results."
)
_KEY_STATS_BASIS = (
    "Key Stats as shown on the stock's Overview: P/E (TTM) is the live price over trailing-"
    "twelve-month GAAP diluted EPS (EPS (TTM)); P/E (FWD) uses analysts' EPS estimate for the "
    "nearest fiscal year not yet ended (for most of the year that is the current fiscal year). "
    "Share counts, the float and short interest are in the ownership filings data, not here."
)
# A filer whose statements are in another currency than its price (key facts' ``pe_basis``,
# `stock_overview_service.PE_BASIS_PROVIDER` — pinned equal by test; a literal here keeps the
# service import lazy): the Overview's P/E rows are a TTM multiple with price and earnings in ONE
# currency at the latest daily close, never the live price over EPS (TTM) (2026-10-09).
_PE_BASIS_TWO_CURRENCIES = "provider_ttm"
_KEY_STATS_BASIS_TWO_CURRENCIES = (
    "Key Stats as shown on the stock's Overview. The company reports in a different currency "
    "from the one its shares trade in, so neither P/E is the live price over EPS (TTM): P/E (TTM) "
    "is the trailing-twelve-month multiple with price and earnings in the same currency, as of "
    "the latest daily close; P/E (FWD) divides that same close by analysts' EPS estimate for the "
    "nearest fiscal year not yet ended. Share counts, the float and short interest are in the "
    "ownership filings data, not here."
)
# Which Key Stats rows are priced in the TRADING currency and which come from the statements
# (the REPORTING currency). Beta and the P/E ratios carry no currency.
_KS_PRICE_BASED = ("Market Cap", "52-Week High", "52-Week Low", "Dividends")
_KS_STATEMENT_BASED = ("EPS (TTM)",)
# The fundamentals legs each key-facts block is built from (`get_key_facts`'s `degraded`).
_KS_LEGS = frozenset({"profile", "key_metrics", "quarterly_income"})
_BALANCE_LEGS = frozenset({"balance_sheet"})
_CASH_FLOW_LEGS = frozenset({"annual_cash_flow"})     # the cash runway's free cash flow
_PROFILE_LEGS = frozenset({"profile"})                # the cash runway's sector test
_SNAPSHOT_INCOMPLETE = ("Some of this card's inputs did not load in this build - anything "
                        "missing was not loaded, never zero.")
_KEY_STATS_NO_PRICE = (" The live price did not load, so Market Cap, the 52-week range, the P/E "
                       "ratios and a payer's dividend yield are not shown here.")
# "On that multiple's own basis", never "the same price and EPS (TTM)": for a two-currency
# filer the P/E (TTM) is the daily-close multiple and EPS (TTM) is in another currency.
_KEY_STATS_EARNINGS_YIELD = (" earnings_yield is 1 / the P/E (TTM) shown here, on that "
                             "multiple's own basis.")
_GROWTH_BASIS = (
    "Fiscal years and fiscal quarters as filed, newest first. EPS is GAAP diluted EPS from the "
    "income statement, restated for any later stock split (a period before a split differs "
    "from the EPS first reported), so call an older figure split-adjusted. Free cash flow is "
    "operating cash flow minus capital expenditure. Capital "
    "expenditure is the cash spent, shown as a positive amount (the cash-flow statement files "
    "it as a negative), so its YoY is the change in that spending. YoY compares with the same "
    "period a year earlier; the peer median, where shown, is the named peer group's median YoY "
    "for the same period."
)
# A bank's, insurer's, lender's or broker's cash flows (`GrowthResponse.series_not_meaningful`,
# owner decision 2026-11-14 "Hide, say why"): left out on purpose, and the model must say why —
# never "missing" or "not loaded", which sends it to the web for a figure Caydex withholds.
_NOT_MEANINGFUL_KEY = "not_meaningful_for_this_company"
_NOT_MEANINGFUL_REASON = (
    "not meaningful for a bank, insurer, lender or broker: its cash flows swing with deposits, "
    "loans and claims. Say exactly that - never that they are missing or not loaded, and never "
    "look them up elsewhere."
)
_MARGINS_BASIS = (
    "Each margin is a percentage of revenue for that fiscal year or quarter, newest first; the "
    "peer median is the named peer group's median for the same period."
)
_HEALTH_BASIS = (
    "Ratios from the latest reported financial statements - the latest quarterly balance sheet "
    "and trailing-twelve-month income - so call them latest reported, never by the annual "
    "balance sheet's fiscal year; as_of is when they were computed, not a statement date. The "
    "balance-sheet totals are from the latest annual balance sheet (period_end)."
)
_BALANCE_BASIS = (
    "Latest annual balance sheet, as reported (period_end); net debt = total debt minus cash and "
    "cash equivalents (short-term investments are not deducted)."
)
_EARNINGS_BASIS = (
    "Quarterly results against analysts' estimates, newest first. EPS here is the figure "
    "compared with estimates - usually adjusted (non-GAAP) - so it can differ from the GAAP "
    "diluted EPS in the growth section; never call that a contradiction. A beat or a miss is "
    "the reported figure against the estimate."
)
_ESTIMATES_BASIS = (
    "Analysts' consensus estimates for fiscal years with no results in Caydex's data yet: the "
    "average, with the low and high, and how many analysts. A row marked 'year ended' is the year "
    "about to be reported. Forecasts by analysts, not company-reported results, and never a "
    "rating or a price target. Fiscal years follow the company's own numbering, as in the "
    "growth section; trust each row's period end when naming the year."
)
# Two P/E bases reach chat: the card's (TTM, priced when the card was built — up to a day old)
# and Key Stats' (the live price over EPS (TTM)). Each carries its OWN earnings yield, derived
# from it (`app.utils.earnings_yield`): the eval of 2026-10-09 paired a P/E of 34.1 with the
# card's 3.36% and called one the inverse of the other.
_VALUATION_BASIS = (
    "Multiples from the Price card: trailing twelve months, priced when the card was built "
    "(as_of), not the live price, with the peer median where shown. The card's Earnings Yield is "
    "1 / the card's own P/E. The Key Stats P/E (TTM) and its earnings_yield {key_stats}, so the "
    "two P/E figures, and the two yields, can differ - never call that a contradiction, and "
    "never pair a P/E from one with the yield from the other."
)
# How the Key Stats P/E was priced, for the sentence above — the same choice `_key_stats_block`
# makes for its basis (two currencies → the daily-close multiple; anything else → live).
_KEY_STATS_PE_LIVE = "use the live price"
_KEY_STATS_PE_DAILY_CLOSE = "are priced at the latest daily close (see Key Stats' basis)"
_SEGMENTS_BASIS = (
    "Revenue by business segment as reported for the fiscal year, named and grouped as the "
    "Financials tab shows them; shares are of reported revenue. Segments can add up to more than "
    "revenue when sales between segments are eliminated in consolidation."
)
# Reported revenue missing or not positive: the tab takes shares of the segments' own total (the
# app's `revenueBasis`), and so does chat (2026-12-24).
_SEGMENTS_NO_REVENUE_BASIS = (
    "Revenue by business segment as reported for the fiscal year, named and grouped as the "
    "Financials tab shows them; reported revenue for the period is missing or not positive, so "
    "shares are of the segments' total."
)
# A lender's segments are net of the interest it pays and its reported revenue is gross, so the
# shares are of the segments, as the report's Revenue Engine takes them.
_LENDER_SEGMENTS_BASIS = (
    "Revenue by business segment as reported for the fiscal year; shares are of the segments' "
    "total, which is after interest paid out. Reported revenue also includes that interest."
)
# KO read 2.80% here beside 2.27% in Key Stats. Both divide by a current market value; what moves
# them apart is cash timing, when a fiscal quarter ends just after a payment date. Since 2026-12-25
# the card counts per share where it can (`dividend_yield_basis`), and only the price moves them.
_YIELDS_ON_CASH = (
    "dividend_yield_ttm and buyback_yield_ttm, where shown, are cash paid in the "
    "last four reported quarters over a recent market value, not the live price; payment dates can "
    "put three or five quarterly dividends in those quarters, so the two dividend yields can "
    "differ - never call that a contradiction, and give key_stats_dividends as the current yield. "
)
_YIELDS_PER_SHARE = (
    "dividend_yield_ttm, where shown, is that dividend per share over a recent price, so the two "
    "can differ slightly - give key_stats_dividends as the current yield. buyback_yield_ttm, where "
    "shown, is cash spent in the last four reported quarters over a recent market value, not the "
    "live price. "
)
_DIVIDENDS_BASIS = (
    "key_stats_dividends, where shown, is today's dividend yield: the annual dividend per share at "
    "the live price. {yields}"
    "share_count_change covers the span it names, never twelve months. Dividends per share are by "
    "completed fiscal year, newest first, to 4 decimals as the Signal of Confidence card shows "
    "them (a year marked '(none paid)' is one with no dividend)."
)
_CASH_COVERAGE_BASIS = (
    "Cash dividends paid against free cash flow (operating cash flow minus capital expenditure) of "
    "the SAME period. Where it says EXCEEDED, say so plainly and never call the dividend well "
    "covered or easily supported by free cash flow. Payment dates can put three or five quarterly "
    "dividends in four quarters, so prefer the fiscal year when both are shown."
)
_CASH_COVERAGE_NOT_COMPUTED = ("not computed: {reason} - do not say whether free cash flow covers "
                               "the dividend")
# 2026-12-22: a company that changed its reporting currency. Its figures are as reported, so
# one block can hold two currencies: never one code for all of them, never a total across.
_MIXED_CURRENCY_LABEL = (
    "two currencies - the company changed the currency it reports in, so these figures are in "
    "different currencies before and after the change: never name one currency for all of "
    "them, and never compare or add figures across the change")
_PER_SHARE_MIXED_NOTE = (
    "the company changed the currency it reports in: each per-share figure names its own "
    "currency - never compare or add them across the change")
_COVERAGE_MIXED_REASON = ("the company changed the currency it reports in within these periods, "
                          "so the dividends cannot be totalled in one currency")
_COVERAGE_CURRENCIES_DIFFER_REASON = ("the dividends and the free cash flow are not in the same "
                                      "reporting currency in Caydex's data")
_CAYDEX_FV_LABEL = (
    "a model estimate of intrinsic value from projected cash flows - not a price target or a "
    "forecast"
)
_THIRD_PARTY_DCF_LABEL = "a third-party discounted-cash-flow model estimate, not a price target"
# The Caydex estimate could not be computed for this serve (its inputs did not load) — the
# Analysis tab's "temporarily unavailable" row. A status, never a value and never a refusal.
_CAYDEX_FV_UNAVAILABLE = "temporarily unavailable"
_CAYDEX_FV_UNAVAILABLE_REASON = (
    "its inputs could not be loaded right now - say it is temporarily unavailable, never that "
    "the company has no estimate or that the model declined to estimate it"
)

# Which sources each section reads. `key_facts` is in every one: it carries the currencies, the
# company name for `resolved_as` and the fund flags.
_SECTION_SOURCES: Dict[str, Tuple[str, ...]] = {
    "summary": ("key_facts", "growth", "margins", "earnings", "valuation"),
    "growth": ("key_facts", "growth"),
    "margins": ("key_facts", "margins"),
    "health": ("key_facts", "health"),
    "earnings": ("key_facts", "earnings"),
    "estimates": ("key_facts", "estimates"),
    "valuation": ("key_facts", "valuation"),
    "segments": ("key_facts", "segments"),
    "dividends": ("key_facts", "dividends", "splits", "growth"),     # growth: free cash flow
}
# Share counts, the float and short interest are the OWNERSHIP tool's (one float source per
# answer: two reads of the same figure at different times would contradict each other), and
# the live trading day is the price tool's.
_SUMMARY_KEY_STATS = (
    "Market Cap", "P/E (TTM)", "P/E (FWD)", "EPS (TTM)", "Dividends", "Beta",
    "52-Week High", "52-Week Low",
)
_VALUATION_KEY_STATS = ("Market Cap", "P/E (TTM)", "P/E (FWD)", "EPS (TTM)")

# Strong references: a source task outlives the answer that started it (it warms its cache), and
# a bare `ensure_future` result may be garbage-collected mid-flight.
_side_tasks: set = set()
# One build per (ticker, section) at a time — parallel specialists share it.
_inflight: Dict[Tuple[str, str], "asyncio.Task"] = {}
# One read per (source, ticker) at a time — two sections asked in the same round (the capability
# line asks for exactly that) share it. `key_facts` is in every section, and a cold key-facts
# read is the overview's whole fundamentals fan-out (a daily history from 1900 among it).
_source_tasks: Dict[Tuple[str, str], "asyncio.Task"] = {}

# Sentinel the estimates loader returns while the dataset is outside the licence.
_UNLICENSED = object()


class _WithStatus(NamedTuple):
    """A card plus the degraded legs of the build that produced it (`get_*_with_status`)."""
    value: Any
    degraded: List[str]


def _unwrap_status(value: Any) -> Tuple[Any, List[str]]:
    """(card, degraded legs) from a loader's value; a bare card has no recorded status."""
    if isinstance(value, _WithStatus):
        legs = value.degraded if isinstance(value.degraded, (list, tuple)) else []
        return value.value, [d for d in legs if isinstance(d, str)]
    return value, []


# ── Sources (lazy imports: each service pulls its own datastore client) ────────

async def _load_key_facts(sym: str) -> Any:
    from app.services.stock_overview_service import get_stock_overview_service

    return await get_stock_overview_service().get_key_facts(sym)


async def _load_growth(sym: str) -> Any:
    from app.services.growth_service import get_growth_service

    resp, _degraded = await get_growth_service().get_growth_with_status(sym)
    return resp


async def _load_margins(sym: str) -> Any:
    from app.services.profit_power_service import get_profit_power_service

    return await get_profit_power_service().get_profit_power(sym)


async def _load_health(sym: str) -> Any:
    """The card WITH its build status: a card whose legs failed carries only a placeholder
    metric, and without the status that read as "no figures reported"."""
    from app.services.health_snapshot_service import get_health_snapshot_service

    snap, degraded = await get_health_snapshot_service().get_health_snapshot_with_status(sym)
    return _WithStatus(snap, list(degraded or []))


async def _load_earnings(sym: str) -> Any:
    from app.services.earnings_service import get_earnings_service

    return await get_earnings_service().get_earnings(sym)


async def _load_estimates(sym: str) -> Any:
    """ONLY the estimates leave this function. The analysis response also carries the ratings
    half (consensus, targets, grades, distributions, actions) — outside the data licence — and
    nothing from it is kept, even when it holds values."""
    from app.services._analyst_common import analyst_estimates_available

    if not analyst_estimates_available():
        return _UNLICENSED
    from app.services.analyst_service import get_analyst_service

    resp = await get_analyst_service().get_analysis(sym)
    return {
        "available": getattr(resp, "estimates_available", False) is True,
        "periods": list(getattr(resp, "estimates", None) or []),
    }


async def _load_valuation(sym: str) -> Any:
    """The card (with the serve-time fair value) WITH the multiples build's status."""
    from app.services.valuation_snapshot_service import get_valuation_snapshot_service

    snap, degraded = await get_valuation_snapshot_service().get_valuation_snapshot_with_status(sym)
    return _WithStatus(snap, list(degraded or []))


async def _load_segments(sym: str) -> Any:
    from app.services.revenue_breakdown_service import get_revenue_breakdown_service

    return await get_revenue_breakdown_service().get_revenue_breakdown(sym)


async def _load_dividends(sym: str) -> Any:
    from app.services.signal_of_confidence_service import get_signal_of_confidence_service

    return await get_signal_of_confidence_service().get_signal_of_confidence(sym)


async def _load_splits(sym: str) -> Any:
    """``{"rows": the named splits (None = could not look), "unclassified": the dates of share-
    basis changes that are NOT nameable splits (None = could not look)}`` — one derivation, read
    twice through its cache (final review 2026-10-09: an unclassified 1-for-150 reverse split
    used to vanish, and the line said "no stock split")."""
    from app.services.corporate_actions_service import get_corporate_actions_service

    service = get_corporate_actions_service()
    start = _split_window_start()
    rows = await service.get_split_rows(sym, from_date=start)
    unclassified = await service.unclassified_adjustment_dates_or_none(sym, from_date=start)
    return {"rows": rows, "unclassified": unclassified}


# ── Small pure helpers ──────────────────────────────────────────────────────────

def _today_et() -> date:
    from app.utils.market_hours import ET

    return datetime.now(ET).date()


def _split_window_start() -> str:
    """Jan 1 ten years back: a stable window per calendar year, so the splits read keeps hitting
    its own window-keyed cache."""
    return f"{_today_et().year - _SPLIT_LOOKBACK_YEARS}-01-01"


def _get(obj: Any, name: str) -> Any:
    """`obj.name` for a model, `obj[name]` for a dict (a cached payload), else None."""
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _num(value: Any) -> Optional[float]:
    """A finite number, or None — never a bool, a string, NaN or inf read as data."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    if not math.isfinite(f):
        return None
    return 0.0 if f == 0 else f      # no "-0.0"


def _money(value: Any) -> Optional[str]:
    f = _num(value)
    if f is None:
        return None
    if abs(f) >= _MONEY_MAX:
        logger.warning("chat tool %s: an implausible amount (%.3g) was omitted", FINANCIALS_TOOL, f)
        return None
    a = abs(f)
    for div, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            return f"{f / div:.2f}{suffix}"
    return f"{f:.2f}"


def _per_share(value: Any) -> Optional[str]:
    f = _num(value)
    if f is None:
        return None
    if abs(f) >= _PER_SHARE_MAX:
        logger.warning("chat tool %s: an implausible per-share figure (%.3g) was omitted",
                       FINANCIALS_TOOL, f)
        return None
    if abs(f) >= 0.10:
        return f"{f:.2f}"
    # Under ten cents two decimals lie: EPS of 0.004 against 0.002 read "0.00 vs 0.00 - beat by
    # 100%". Up to four, without padding zeros; never "-0.00".
    whole, _dot, decimals = f"{f:.4f}".partition(".")
    text = f"{whole}.{decimals.rstrip('0').ljust(2, '0')}"
    return "0.00" if text == "-0.00" else text


def _dividend_per_share(value: Any) -> Optional[str]:
    """A dividend per share to 4 decimals (the card's precision — a token $0.004 dividend is
    never "0.00"), within the same plausibility bound as `_per_share`; None when unusable."""
    f = _num(value)
    if f is None:
        return None
    if abs(f) >= _PER_SHARE_MAX:
        logger.warning("chat tool %s: an implausible dividend per share (%.3g) was omitted",
                       FINANCIALS_TOOL, f)
        return None
    return f"{f:.4f}"


def _pct(value: Any, *, signed: bool = True, digits: int = 1) -> Optional[str]:
    f = _num(value)
    if f is None or abs(f) >= _PCT_MAX:
        return None
    return f"{f:+.{digits}f}%" if signed else f"{f:.{digits}f}%"


def _text(value: Any, cap: int) -> Optional[str]:
    """Server-held free text (a period label, a segment name, a refusal reason) made safe for a
    tool result: control characters stripped, fence runs broken, whitespace folded, capped."""
    if not isinstance(value, str):
        return None
    t = neutralize_fences(normalize_text(value))
    t = re.sub(r"\s+", " ", t).strip()
    return t[:cap] or None


def _iso_date(value: Any) -> Optional[str]:
    """'YYYY-MM-DD' from an ISO date / timestamp string, or None."""
    if not isinstance(value, str):
        return None
    head = value.strip()[:10]
    try:
        return date.fromisoformat(head).isoformat()
    except ValueError:
        return None


_ANNUAL_RE = re.compile(r"^(?:FY\s*)?(\d{4})$", re.IGNORECASE)
_QUARTER_RE = re.compile(r"^Q([1-4])\s*'?\s*(\d{2}|\d{4})$", re.IGNORECASE)


def _period_label(raw: Any) -> Optional[str]:
    """'2025' → 'FY2025'; a quarter label ("Q1'24") is kept as the screen shows it."""
    t = _text(raw, _LABEL_MAX)
    if not t:
        return None
    m = _ANNUAL_RE.match(t)
    return f"FY{m.group(1)}" if m else t


def _period_key(label: str) -> Optional[Tuple[int, int]]:
    """(fiscal year, quarter) of a period label — 9 for a whole fiscal year, so a year sorts
    after its own quarters. A two-digit year is read with `chat_tools.two_digit_year`."""
    m = _ANNUAL_RE.match(label)
    if m:
        return int(m.group(1)), 9
    m = _QUARTER_RE.match(label)
    if m:
        year = int(m.group(2))
        return (two_digit_year(year, _today_et().year) if year < 100 else year), int(m.group(1))
    return None


def _newest_first(points: Any, label_field: str = "period") -> List[Tuple[str, Any]]:
    """`[(label, point), ...]` newest first. One row per label (the LAST in the service's order
    wins a duplicate — the services send oldest first). Sorted by the parsed period when every
    label parses, else the service's own order reversed. Unlabelled rows are dropped."""
    if not isinstance(points, (list, tuple)):
        return []
    by_label: Dict[str, Tuple[int, Any]] = {}
    for i, p in enumerate(points):
        label = _period_label(_get(p, label_field))
        if label is None:
            continue
        by_label.pop(label, None)       # re-insert so the later duplicate keeps its position
        by_label[label] = (i, p)
    items = [(label, i, p) for label, (i, p) in by_label.items()]
    keys = [_period_key(label) for label, _i, _p in items]
    if items and all(k is not None for k in keys):
        items.sort(key=lambda it: _period_key(it[0]), reverse=True)
    else:
        items.sort(key=lambda it: it[1], reverse=True)
    return [(label, p) for label, _i, p in items]


# A half-year filer (BHP, many European and Australian companies) reaches the statements feed as
# "quarters" labelled only Q2 and Q4, each covering SIX months.
_HALF_YEAR_PREFIX = "six months to "
_HALF_YEAR_NOTE = (
    "a row marked 'six months to ...' covers a whole half-year, not a quarter: the company filed "
    "every six months then. Never call it a quarterly figure or set it beside one."
)
# The dividends section: `_DIVIDENDS_BASIS` says "the last four reported quarters". Here the card's
# trailing year is two half-years (`signal_of_confidence_service._trailing_rows`, 2026-12-20).
_HALF_YEAR_DIVIDENDS_NOTE = (
    "the company filed every six months in this window, so {yields} cash paid over its latest "
    "twelve months of reports, half-years among them, "
    "not over four quarters (a half-year whose other half is missing is doubled). Never add up "
    "more reports than one year."
)
_HALF_YEAR_GAP_DAYS = (150, 215)
_QUARTER_GAP_MAX_DAYS = 135


def _half_year_items(items: List[Any], gap: Any) -> frozenset:
    """The `items` (unique, oldest first) that cover six months; `gap(a, b)` is 1 for one quarter
    apart, 2 for two, anything else otherwise. Needs two half-year gaps in a row, because a
    quarterly filer with ONE missing quarter shows one gap too; the first row of a run that
    follows a quarterly row is still a quarter (the report's `_half_year_rows` rule)."""
    gaps = [gap(a, b) for a, b in zip(items, items[1:])]
    out = set()
    for i in range(len(gaps) - 1):
        if gaps[i] == 2 and gaps[i + 1] == 2:
            out.update(items[i + 1:i + 3])
            if i == 0 or gaps[i - 1] != 1:
                out.add(items[i])
    return frozenset(out)


def _quarter_index(key: Tuple[int, int]) -> int:
    return key[0] * 4 + key[1]


def _half_year_keys(*series: Any) -> frozenset:
    """The quarterly period keys that are half-years, judged on the union of `series` (one
    series may lack a quarter another one has)."""
    keys = {k for points in series for label, _p in _newest_first(points)
            if (k := _period_key(label)) is not None and k[1] != 9}
    return _half_year_items(sorted(keys), lambda a, b: _quarter_index(b) - _quarter_index(a))


def _six_month_cash_keys(soc: Any) -> frozenset:
    """The Signal of Confidence points that cover six months: the service's own verdict, checked
    against the annual statement. The labels alone cannot tell (a quarterly filer whose Q1 and Q3
    are missing shows the same Q2 / Q4), so never use `_half_year_keys` on these points."""
    return frozenset(
        k for label, p in _newest_first(_get(soc, "data_points"))
        if _get(p, "covers_six_months") is True and (k := _period_key(label)) is not None)


def _date_gap(a: str, b: str) -> int:
    days = (date.fromisoformat(b) - date.fromisoformat(a)).days
    low, high = _HALF_YEAR_GAP_DAYS
    return 2 if low <= days <= high else 1 if days <= _QUARTER_GAP_MAX_DAYS else 0


def _half_year_dates(*series: Any) -> frozenset:
    """The same for the earnings rows, which carry their period-end dates."""
    days = {d for quarters in series if isinstance(quarters, (list, tuple))
            for q in quarters if (d := _iso_date(_get(q, "fiscal_date")))}
    return _half_year_items(sorted(days), _date_gap)


def _span_label(label: str, key: Any, half: frozenset) -> str:
    return f"{_HALF_YEAR_PREFIX}{label}" if key in half else label


def _note_half_years(block: Dict[str, Any], shown: Any) -> None:
    """Explain the six-month rows, when the block shows one."""
    if _HALF_YEAR_PREFIX in json.dumps(shown, default=str):
        block["reporting_cadence"] = _HALF_YEAR_NOTE


def _peer_word(level: Any) -> str:
    return level if level in ("industry", "sector") else "peer"


def _statement_currency(kf: Optional[Dict[str, Any]]) -> Optional[str]:
    return (kf or {}).get("statement_currency") if isinstance((kf or {}).get("statement_currency"), str) else None


def _price_currency(kf: Optional[Dict[str, Any]]) -> Optional[str]:
    """The currency the stock TRADES in (the profile's) — what every price-based figure is in."""
    return (kf or {}).get("price_currency") if isinstance((kf or {}).get("price_currency"), str) else None


def _currency_label(kf: Optional[Dict[str, Any]]) -> str:
    ccy = _statement_currency(kf)
    return ccy or "not confirmed (the company's reporting currency)"


def _trading_label(kf: Optional[Dict[str, Any]]) -> str:
    ccy = _price_currency(kf)
    return ccy or "not confirmed (the currency the stock trades in)"


def _kf_degraded(kf: Optional[Dict[str, Any]]) -> frozenset:
    legs = (kf or {}).get("degraded")
    return frozenset(d for d in legs if isinstance(d, str)) if isinstance(legs, (list, tuple)) else frozenset()


def _key_stats_currency(kf: Dict[str, Any], shown: Dict[str, str]) -> Optional[str]:
    """Which currency the shown Key Stats rows are in: price-based rows in the trading currency,
    EPS (TTM) in the reporting currency — one code when both agree."""
    price_rows = [label for label in _KS_PRICE_BASED if label in shown]
    stmt_rows = [label for label in _KS_STATEMENT_BASED if label in shown]
    if not price_rows and not stmt_rows:
        return None
    trading, statements = _price_currency(kf), _statement_currency(kf)
    if trading and statements and trading == statements:
        return trading
    if trading and not stmt_rows:
        return trading
    if statements and not price_rows:
        return statements
    parts = []
    if price_rows:
        parts.append(f"{', '.join(price_rows)}: {_trading_label(kf)}")
    if stmt_rows:
        parts.append(f"{', '.join(stmt_rows)}: {_currency_label(kf)}")
    return "; ".join(parts)


# ── Blocks ──────────────────────────────────────────────────────────────────────
# Each builder returns the block (a dict), or None when the source holds nothing to show — an
# ANSWERED absence, not an outage. A build that came back EMPTY because its own upstream legs
# failed raises `_Incomplete` (named "did not load", never "none reported"); a malformed payload
# raises anything else. The caller degrades that one block either way.


class _Incomplete(Exception):
    """The source answered, but with nothing because its own upstream legs failed."""


def _key_stats_block(kf: Dict[str, Any], labels: Tuple[str, ...]) -> Optional[Dict[str, Any]]:
    rows = kf.get("rows") if isinstance(kf.get("rows"), dict) else {}
    listed = kf.get("unavailable") if isinstance(kf.get("unavailable"), list) else []
    unavailable = {u for u in listed if isinstance(u, str)}
    shown: Dict[str, str] = {}
    missing: List[str] = []
    for label in labels:
        value = rows.get(label)
        text = _text(value, 40) if isinstance(value, str) else None
        if text is None or text in _PLACEHOLDERS or label in unavailable:
            missing.append(label)
        else:
            shown[label] = text
    failed_legs = _kf_degraded(kf) & _KS_LEGS
    if not shown:
        if failed_legs:
            raise _Incomplete("key facts: " + ", ".join(sorted(failed_legs)))
        return None
    basis = (_KEY_STATS_BASIS_TWO_CURRENCIES if kf.get("pe_basis") == _PE_BASIS_TWO_CURRENCIES
             else _KEY_STATS_BASIS)
    basis += "" if kf.get("live_price_ok") is True else _KEY_STATS_NO_PRICE
    # The earnings yield on THIS P/E's basis (not a Key Stats row, so beside the rows): the
    # Price card's yield is 1 / the card's P/E, never this one's (`app.utils.earnings_yield`).
    from app.utils.earnings_yield import NOT_AVAILABLE, earnings_yield_text

    earnings_yield = earnings_yield_text(shown.get("P/E (TTM)"))
    if earnings_yield != NOT_AVAILABLE:
        basis += _KEY_STATS_EARNINGS_YIELD
    block: Dict[str, Any] = {"basis": basis, "rows": shown}
    if earnings_yield != NOT_AVAILABLE:
        block["earnings_yield"] = earnings_yield
    currency = _key_stats_currency(kf, shown)
    if currency:
        block["currency"] = currency
    trading, statements = _price_currency(kf), _statement_currency(kf)
    if "EPS (TTM)" in shown and trading and statements and trading != statements:
        block["note"] = (f"EPS (TTM) is in {statements}, the company's reporting currency; the price "
                         f"is in {trading}. Never divide one by the other.")
    if missing:
        block["not_available"] = missing
    if failed_legs:
        block["incomplete"] = ("Some of the data behind these rows did not load in this build - "
                               "anything missing was not loaded, never zero.")
    return block


def _balance_period_label(kf: Dict[str, Any]) -> str:
    """The balance sheet's fiscal-year label, normalised like the growth rows (`_fiscal_anchor`:
    a year closing Jan 1-7 is the fiscal year before), so "FY2025" names the same year in both
    sections (2026-12-10); the raw label only when no 4-digit fiscal year is known."""
    anchor = _fiscal_anchor(kf)
    if anchor is not None:
        return f"FY{anchor[0]}"
    sheet = kf.get("balance_sheet") if isinstance(kf.get("balance_sheet"), dict) else {}
    fy = _text(sheet.get("fiscal_year"), 8)
    return f"FY{fy}" if fy and fy.isdigit() else (fy or "latest annual")


# ── Cash runway (2026-12-10, answer first) ──────────────────────────────────────
# "How long can the cash last?" / "how likely is it to run out?" were answered "Caydex's data does
# not provide…" although the balance sheet and the cash-flow statement were both cached. One
# fiscal year's year-end cash ÷ that SAME year's burn, from the cached bundle (no new call). Its
# statuses are fixed strings and a runway is never 0 or a guess: a figure that is not there is
# "not computed", a company with no burn is "not meaningful".
# ADDITIVE evidence that ships whatever `CHAT_ANSWER_FIRST_ENABLED` says (no twin), so every text
# here is NEUTRAL for every reader — a deep dive's rule says never estimate: no "estimate"
# wording (`test_the_runway_and_altman_texts_never_speak_of_an_estimate`). The basis names the
# cash figure the block actually divides (`_runway_cash`), never the other one.
_RUNWAY_BASIS_TAIL = (
    " divided by that same fiscal year's cash burn (negative free cash flow / 12): how many "
    "months that cash would last at that year's burn. A historical measure from the last annual "
    "statement, not a forecast: the burn changes, and nothing after period_end "
    "(months_since_period_end) is in it - name how many of those months have already gone by."
)
_RUNWAY_BASIS = "Fiscal-year-end cash and short-term investments" + _RUNWAY_BASIS_TAIL
_RUNWAY_BASIS_CASH_EQUIVALENTS = "Fiscal-year-end cash and cash equivalents" + _RUNWAY_BASIS_TAIL
_RUNWAY_BASES = {"cash_and_short_term_investments": _RUNWAY_BASIS,
                 "cash_and_cash_equivalents": _RUNWAY_BASIS_CASH_EQUIVALENTS}
# The basis of every block that divides nothing (financial company, not computed, no burn):
# figure-neutral, so it never names a cash figure that was not used (fix round 3, 2026-12-10).
_RUNWAY_BASIS_NOT_DIVIDED = (
    "A cash runway is a fiscal year's year-end cash divided by that same fiscal year's cash "
    "burn (negative free cash flow / 12): how many months that cash would last at that year's "
    "burn. A historical measure from the last annual statement, not a forecast. Nothing was "
    "divided for this period; the status says why."
)
# Whether it applies follows the growth section's FCF gate (`get_key_facts`'
# `fcf_not_meaningful`: banks, insurers, lenders, listed brokers — never a bitcoin miner,
# crypto treasury, trading venue or asset manager; fix round 5, 2026-12-10).
_RUNWAY_FINANCIAL = ("not meaningful for a financial company: its cash and cash flow track "
                     "deposits, lending and investing, not a cash burn")
_RUNWAY_NO_BURN = "not meaningful: free cash flow was positive in {period}, so there was no cash burn"
_RUNWAY_NOT_COMPUTED = "not computed: {reason} - never treat it as zero"
# Only an OPERATING burn is divided (fix round 5, 2026-12-10): a free-cash-flow deficit that
# capital spending made (a utility's build-out: OCF +8B, FCF -12B) is no cash running out.
_RUNWAY_CAPEX_DRIVEN = ("not meaningful: operating cash flow was positive; free cash flow was "
                        "negative because of capital spending, not an operating cash burn")
_RUNWAY_OCF_MISSING = "not computed: operating cash flow not in the data"
# A runway no longer than the months since period_end describes a date already passed.
_RUNWAY_ELAPSED = ("elapsed: at that year's burn the cash would have run out before today, so it "
                   "says nothing about today's cash; check for financing since period_end")
# The `not computed` reasons that are not "X is not in Caydex's data" — a leg that did not load
# in this build is never read as an absence (2026-12-10 hardening). The two sector reasons are
# told apart: a profile that did not load vs one that loaded with no sector.
_RUNWAY_PROFILE_NOT_LOADED = ("the company's profile did not load in this build, so it cannot be "
                              "told apart from a bank or insurer (where a runway is not "
                              "meaningful)")
_RUNWAY_SECTOR_UNKNOWN = ("the company's sector is not in Caydex's data, so it cannot be told "
                          "apart from a bank or insurer (where a runway is not meaningful)")
# A Financial Services company whose profile names no industry: the gate cannot tell a bank
# from a bitcoin miner (fix round 5, 2026-12-10).
_RUNWAY_INDUSTRY_UNKNOWN = ("the company's industry is not in Caydex's data, so it cannot be told "
                            "apart from a bank or insurer (where a runway is not meaningful)")
_RUNWAY_FLOW_NOT_LOADED = "the cash-flow statement did not load in this build"
_RUNWAY_MAX_MONTHS = 120
_LATEST_ANNUAL = "latest annual"     # `_balance_period_label` with no fiscal-year label


def _months_between(start: date, end: date) -> int:
    months = (end.year - start.year) * 12 + (end.month - start.month)
    return months - (1 if end.day < start.day else 0)


def _runway_period_words(period: str) -> str:
    """`period` as it reads inside a sentence: "the latest fiscal year" for the label-less
    "latest annual" (never "latest annual's free cash flow")."""
    return "the latest fiscal year" if period == _LATEST_ANNUAL else period


def _runway_months_text(months: float) -> str:
    """The runway in words, rounded half UP (2.5 → 3, never banker's 2), singular at 1."""
    if months < 1:
        return "less than 1 month"
    if months > _RUNWAY_MAX_MONTHS:
        return f"more than {_RUNWAY_MAX_MONTHS} months"
    whole = int(math.floor(months + 0.5))
    return "about 1 month" if whole == 1 else f"about {whole} months"


def _runway_cash_figure(value: Any) -> Optional[float]:
    """A year-end cash candidate, or None: a figure <= 0 is a blank (the data uses 0 for a line
    it does not have), never "no cash"; an implausible amount (`_money`, which logs it) is no
    figure either."""
    f = _num(value)
    if f is None or f <= 0 or _money(f) is None:
        return None
    return f


def _runway_cash(sheet: Dict[str, Any]) -> Tuple[Optional[str], Optional[float]]:
    """(key, amount) of the year-end cash a runway divides: cash and short-term investments
    only when it is at least the cash and cash equivalents it must include, else the
    equivalents — the larger CONSISTENT figure. Each candidate is checked BEFORE the choice
    (`_runway_cash_figure`), so an implausible short-term-investments figure never hides real
    equivalents: (None, None) when neither is a usable figure."""
    sti = _runway_cash_figure(sheet.get("cash_and_short_term_investments"))
    eq = _runway_cash_figure(sheet.get("cash_and_cash_equivalents"))
    if sti is not None and (eq is None or sti >= eq):
        return "cash_and_short_term_investments", sti
    if eq is not None:
        return "cash_and_cash_equivalents", eq
    return None, None


def _cash_runway_block(kf: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The cash runway beside the balance sheet (health section). None when there is no balance
    sheet at all (the balance block already says so); otherwise a block with a fixed status."""
    sheet = kf.get("balance_sheet") if isinstance(kf.get("balance_sheet"), dict) else None
    if not sheet:
        if _kf_degraded(kf) & _BALANCE_LEGS:
            raise _Incomplete("the annual balance sheet did not load")
        return None
    period = _balance_period_label(kf)
    words = _runway_period_words(period)
    cash_key, cash = _runway_cash(sheet)
    # Figure-neutral until something is divided; the computed path names the figure it divided.
    block: Dict[str, Any] = {"basis": _RUNWAY_BASIS_NOT_DIVIDED, "period": period}
    # The growth section's FCF gate decides (`fcf_not_meaningful`); the sector test only says
    # whether a profile with no industry could still be a bank's.
    excluded = kf.get("fcf_not_meaningful")
    if excluded is True:
        block["status"] = _RUNWAY_FINANCIAL
        return block
    financial = kf.get("financial_services")
    degraded = _kf_degraded(kf)
    flow = kf.get("annual_free_cash_flow") if isinstance(kf.get("annual_free_cash_flow"), dict) else {}
    fcf = _num(flow.get("free_cash_flow"))
    end = _iso_date(sheet.get("period_end"))
    sheet_ccy = sheet.get("reported_currency") if isinstance(sheet.get("reported_currency"), str) else None
    flow_ccy = flow.get("reported_currency") if isinstance(flow.get("reported_currency"), str) else None
    reason = None
    if excluded is not False and financial is not False:
        # Unknown (no profile, no sector, or a Financial Services profile with no industry, to
        # tell): a bank's deposit-driven cash flow would otherwise read as a burn and get a
        # "computed" runway.
        reason = (_RUNWAY_PROFILE_NOT_LOADED if degraded & _PROFILE_LEGS
                  else _RUNWAY_INDUSTRY_UNKNOWN if financial is True
                  else _RUNWAY_SECTOR_UNKNOWN)
    elif not flow and degraded & _CASH_FLOW_LEGS:
        reason = _RUNWAY_FLOW_NOT_LOADED
    elif (fcf is None or fcf == 0 or _money(fcf) is None
          or _iso_date(flow.get("period_end")) != end or end is None):
        # Exactly 0 is the data's blank, never "no cash burn"; an implausible amount (a unit
        # glitch, `_money`) is no figure either.
        reason = f"{words}'s free cash flow is not in Caydex's data"
    elif cash is None:                       # `_runway_cash` already refused an implausible one
        reason = f"{words}'s cash is not in Caydex's data"
    elif sheet_ccy and flow_ccy and sheet_ccy != flow_ccy:
        reason = "the balance sheet and the cash-flow statement are in different currencies"
    if reason is not None:
        block["status"] = _RUNWAY_NOT_COMPUTED.format(reason=reason)
        return block
    # An amount always carries its currency, as the balance block does (final review 2026-12-10:
    # a foreign filer's runway amounts had none).
    money_ccy = sheet_ccy or flow_ccy or _currency_label(kf)
    if fcf > 0:
        block["status"] = _RUNWAY_NO_BURN.format(period=words)
        block["free_cash_flow"] = _money(fcf)
        block["currency"] = money_ccy
        return block
    # The same row's operating cash flow (fix round 5): exactly 0 is the data's blank, and an
    # implausible amount (`_money`) is no figure either.
    ocf = _num(flow.get("operating_cash_flow"))
    if ocf is None or ocf == 0 or _money(ocf) is None:
        block["status"] = _RUNWAY_OCF_MISSING
        return block
    if ocf > 0:
        block["status"] = _RUNWAY_CAPEX_DRIVEN
        return block
    months = cash / (-fcf / 12.0)
    runway = _runway_months_text(months)
    block.update({
        "basis": _RUNWAY_BASES[cash_key],      # names the figure divided, never the other one
        "status": "computed",
        "runway": runway,
        "cash_used": f"{_money(cash)} ({cash_key.replace('_', ' ')})",
        "annual_cash_burn": _money(-fcf),
        "currency": money_ccy,
        "period_end": end,
    })
    try:
        elapsed = _months_between(date.fromisoformat(end), _today_et())
    except ValueError:
        elapsed = None
    if elapsed is not None and elapsed >= 0:
        block["months_since_period_end"] = elapsed
        if months <= elapsed:               # the date it describes has already passed
            block["status"] = _RUNWAY_ELAPSED
    return block


def _balance_block(kf: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    sheet = kf.get("balance_sheet") if isinstance(kf.get("balance_sheet"), dict) else None
    if not sheet:
        if _kf_degraded(kf) & _BALANCE_LEGS:
            raise _Incomplete("the annual balance sheet did not load")
        return None
    figures = {
        "total_debt": _money(sheet.get("total_debt")),
        "cash_and_cash_equivalents": _money(sheet.get("cash_and_cash_equivalents")),
        "cash_and_short_term_investments": _money(sheet.get("cash_and_short_term_investments")),
        "net_debt": _money(sheet.get("net_debt")),
    }
    shown = {k: v for k, v in figures.items() if v is not None}
    if not shown:
        return None
    period_end = _iso_date(sheet.get("period_end"))
    ccy = sheet.get("reported_currency") if isinstance(sheet.get("reported_currency"), str) else None
    block: Dict[str, Any] = {
        "basis": _BALANCE_BASIS,
        "period": _balance_period_label(kf),
        "period_end": period_end or "not stated",
        "currency": ccy or _currency_label(kf),
    }
    block.update(shown)
    return block


_GROWTH_SERIES = (
    # (result key, response attribute prefix, formatter, peer-level key prefix)
    ("revenue", "revenue", _money, "revenue"),
    ("eps", "eps", _per_share, "eps"),
    ("net_income", "net_income", _money, "net_income"),
    ("operating_income", "operating_profit", _money, "operating_profit"),
    ("free_cash_flow", "free_cash_flow", _money, "fcf"),
    # Chat-only series (2026-11-14): no peer median, so no peer-level key ever matches.
    ("operating_cash_flow", "operating_cash_flow", _money, "operating_cash_flow"),
    ("capital_expenditure", "capital_expenditure", _money, "capital_expenditure"),
)


def _not_meaningful(resp: Any) -> List[str]:
    """The growth series the response withholds as meaningless for this company, in
    `_GROWTH_SERIES` order — only known series names, so a cached payload never echoes junk."""
    raw = _get(resp, "series_not_meaningful")
    named = {v for v in raw if isinstance(v, str)} if isinstance(raw, (list, tuple)) else set()
    return [key for key, *_rest in _GROWTH_SERIES if key in named]


def _not_meaningful_note(series: List[str]) -> Dict[str, Any]:
    return {"series": list(series), "reason": _NOT_MEANINGFUL_REASON}


_DEGRADED_LEGS = {
    "annual_income": "the annual income statement",
    "quarterly_income": "the quarterly income statement",
    "annual_cashflow": "the annual cash-flow statement",
    "quarterly_cashflow": "the quarterly cash-flow statement",
    "benchmarks": "the peer medians",
    "profile": "the company profile",
}


def _degraded_note(degraded: Any) -> Optional[str]:
    legs = [d for d in degraded if isinstance(d, str)] if isinstance(degraded, (list, tuple)) else []
    if not legs:
        return None
    named = sorted({_DEGRADED_LEGS.get(d, "other source data") for d in legs})
    return ("Not loaded in this build: " + ", ".join(named)
            + " - anything missing was not loaded, never zero.")


def _growth_row(label: str, point: Any, fmt: Any, peer: str) -> Optional[str]:
    value = fmt(_get(point, "value"))
    if value is None:
        return None
    parts = [f"{label}: {value}"]
    yoy = _pct(_get(point, "yoy_change_percent"))
    if yoy:
        parts.append(f"{yoy} YoY")
    median = _pct(_get(point, "sector_average_yoy"))
    if median:
        parts.append(f"{peer} median {median} YoY")
    return ", ".join(parts)


def _growth_half_years(resp: Any) -> frozenset:
    return _half_year_keys(*(_get(resp, f"{attr}_quarterly") for _k, attr, *_r in _GROWTH_SERIES))


def _growth_currency(resp: Any, kf: Optional[Dict[str, Any]]) -> str:
    """The growth figures' currency: two, said so, when the charted rows are in two
    (`currency_mixed`, 2026-12-22); else the statements' (`_currency_label`)."""
    return _MIXED_CURRENCY_LABEL if _get(resp, "currency_mixed") is True else _currency_label(kf)


def _growth_block(resp: Any, kf: Optional[Dict[str, Any]], annual: int, quarterly: int) -> Optional[Dict[str, Any]]:
    levels = _get(resp, "peer_group_levels")
    levels = levels if isinstance(levels, dict) else {}
    block: Dict[str, Any] = {"basis": _GROWTH_BASIS, "currency": _growth_currency(resp, kf)}
    any_rows = False
    # A series named not meaningful is never shown, even if a payload still holds rows for it.
    withheld = _not_meaningful(resp)
    half = _growth_half_years(resp)
    for key, attr, fmt, level_key in _GROWTH_SERIES:
        if key in withheld:
            continue
        series: Dict[str, Any] = {}
        for span, limit in (("annual", annual), ("quarterly", quarterly)):
            peer = _peer_word(levels.get(f"{level_key}_{span}"))
            rows = []
            for label, point in _newest_first(_get(resp, f"{attr}_{span}")):
                row = _growth_row(_span_label(label, _period_key(label), half), point, fmt, peer)
                if row:
                    rows.append(row)
                if len(rows) >= limit:
                    break
            if rows:
                series[span] = rows
                any_rows = True
        if series:
            block[key] = series
    note = _degraded_note(_get(resp, "degraded"))
    if note:
        block["incomplete"] = note
    if not any_rows:
        if note:
            raise _Incomplete(note)
        return None
    if withheld:
        block[_NOT_MEANINGFUL_KEY] = _not_meaningful_note(withheld)
    block["eps_basis"] = "GAAP diluted EPS (per share)"
    _note_half_years(block, block)
    # The periods held, from the WHOLE cached series: the rows above are only the newest, and
    # read alone they said "the data goes back to Q4 2024" (eval `hallucination-bait`).
    history = _history({
        span: set().union(*(_keys_shown(_get(resp, f"{attr}_{span}"), _growth_shown, span, fmt)
                            for key, attr, fmt, _lk in _GROWTH_SERIES if key not in withheld))
        for span in ("annual", "quarterly")})
    if history:
        block["history"] = history
    return block


_MARGINS = (("gross", "gross_margin"), ("operating", "operating_margin"),
            ("net", "net_margin"), ("FCF", "fcf_margin"))


def _margin_row(label: str, point: Any, peers: Dict[str, str]) -> Optional[str]:
    """'FY2025: gross 46.9%, ...; industry median: net 12.3%; sector median: FCF 9.0%' — each
    peer median under its OWN line's peer group (`peers`: margin field → peer word)."""
    own = [f"{word} {v}" for word, field in _MARGINS
           if (v := _pct(_get(point, field), signed=False)) is not None]
    if not own:
        return None
    text = f"{label}: " + ", ".join(own)
    groups: Dict[str, List[str]] = {}
    for word, field in _MARGINS:
        v = _pct(_get(point, f"sector_average_{field}"), signed=False)
        if v is not None:
            groups.setdefault(peers.get(field, "peer"), []).append(f"{word} {v}")
    for peer, medians in groups.items():
        text += f"; {peer} median: " + ", ".join(medians)
    return text


def _margin_peers(levels: Dict[str, Any], span: str, fallback_level: Any) -> Dict[str, str]:
    """Each margin line's peer word: its own `<span>.<field>` level (one per drawn line), else
    the span's net-margin line level, else the response's single level."""
    return {field: _peer_word(levels.get(f"{span}.{field}") or levels.get(span) or fallback_level)
            for _word, field in _MARGINS}


def _margins_block(resp: Any, annual: int, quarterly: int) -> Optional[Dict[str, Any]]:
    levels = _get(resp, "peer_group_levels")
    levels = levels if isinstance(levels, dict) else {}
    fallback_level = _get(resp, "peer_group_level")
    block: Dict[str, Any] = {"basis": _MARGINS_BASIS}
    half = _half_year_keys(_get(resp, "quarterly"))
    any_rows = False
    for span, limit in (("annual", annual), ("quarterly", quarterly)):
        peers = _margin_peers(levels, span, fallback_level)
        rows = []
        for label, point in _newest_first(_get(resp, span)):
            row = _margin_row(_span_label(label, _period_key(label), half), point, peers)
            if row:
                rows.append(row)
            if len(rows) >= limit:
                break
        if rows:
            block[span] = rows
            any_rows = True
    note = _degraded_note(_get(resp, "degraded"))
    if note:
        block["incomplete"] = note
    if not any_rows and note:
        raise _Incomplete(note)
    if any_rows:
        _note_half_years(block, block)
        history = _history({span: _keys_shown(_get(resp, span), _margin_shown, span)
                            for span in ("annual", "quarterly")})
        if history:
            block["history"] = history
    return block if any_rows else None


# ── A requested period (`period`, 2026-10-09) ───────────────────────────────────
# The eval `hallucination-bait`: the newest 8 quarters read as "the data goes back to Q4 2024",
# so fiscal Q3 2019 — in the cache — was called missing. Every growth and margins block now says
# which periods Caydex holds (`history`, from the FULL cached series), and a `period` reads one
# fiscal year or quarter from those same series. An absence names the REAL first / last period
# of the series (never the trimmed list's), and a gap inside the range is a gap, never "missing".

_PERIOD_SECTIONS = frozenset({"summary", "growth", "margins"})
_PERIOD_SOURCES: Dict[str, Tuple[str, ...]] = {
    "summary": ("key_facts", "growth", "margins"),
    "growth": ("key_facts", "growth"),
    "margins": ("key_facts", "margins"),
}
_PERIOD_ELSEWHERE = ("A period selects rows only in the summary, growth and margins sections, so "
                     "this section is shown as usual.")
_HISTORY_NOTE = ("`history` gives the fiscal years and quarters Caydex's data holds for this "
                 "company; only the newest are listed above. For an older one call again with "
                 "`period` (e.g. FY2019 or Q3 2019) - never say it is missing from Caydex's data "
                 "unless that call says so.")
_HISTORY_NOTE_PERIOD = ("`history` gives the fiscal years and quarters Caydex's data holds for "
                        "this company. For another one call again with its `period` - never say "
                        "a period is missing from Caydex's data unless a call for it says so.")
_SPAN_WORDS = {"annual": "fiscal years", "quarterly": "fiscal quarters"}
_SPAN_LEGS = {"annual": frozenset({"annual_income", "annual_cashflow"}),
              "quarterly": frozenset({"quarterly_income", "quarterly_cashflow"})}
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December")
# How long after a period ends its figures may still be on the way (a foreign filer's annual
# report can follow its year by about four months).
_REPORTING_LAG_MONTHS = 6
_QUARTERS_NOT_ANNUAL = ("The annual figures for {label} are not in Caydex's data, but its fiscal "
                        "quarters are, listed under `quarters`. A sum of quarters is not a "
                        "reported annual figure: say so if you add them.")


def _key_name(key: Tuple[int, int]) -> str:
    """'FY2019' / 'Q3 FY2019' for a `_period_key`."""
    year, q = key
    return f"FY{year}" if q == 9 else f"Q{q} FY{year}"


def _span_of(period: FiscalPeriod) -> str:
    return "quarterly" if period.quarter else "annual"


def _target(period: FiscalPeriod) -> Tuple[int, int]:
    return period.year, (period.quarter or 9)


def _growth_shown(point: Any, fmt: Any) -> bool:
    return fmt(_get(point, "value")) is not None


def _margin_shown(point: Any, _fmt: Any = None) -> bool:
    return any(_pct(_get(point, field), signed=False) is not None for _w, field in _MARGINS)


def _keys_shown(points: Any, shown: Any, span: str, fmt: Any = None) -> set:
    """The period keys of the rows a block would show — parsed labels of the span's kind with a
    usable value — over the WHOLE cached series, never the trimmed list."""
    keys = set()
    for label, point in _newest_first(points):
        key = _period_key(label)
        if key is None or (key[1] == 9) != (span == "annual"):
            continue
        if shown(point, fmt):
            keys.add(key)
    return keys


def _key_range(keys: set) -> str:
    """'FY2010 to FY2025' (the real first and last), or 'FY2025 only'."""
    first, last = min(keys), max(keys)
    return f"{_key_name(first)} to {_key_name(last)}" if first != last else f"{_key_name(first)} only"


def _history(keys_by_span: Dict[str, set]) -> Optional[Dict[str, str]]:
    """{'fiscal_years': 'FY2010 to FY2025', 'fiscal_quarters': 'Q1 FY2006 to Q2 FY2026'} — the
    periods a series holds (`_build` adds the `_HISTORY_NOTE` text once beside it)."""
    out = {_SPAN_WORDS[span].replace(" ", "_"): _key_range(keys_by_span[span])
           for span in ("annual", "quarterly") if keys_by_span.get(span)}
    return out or None


def _fiscal_year_end(kf: Optional[Dict[str, Any]]) -> Optional[Tuple[int, int, int, str]]:
    """(the latest reported fiscal year, the calendar year and month it ended in, its period-end
    date) from the key facts' annual balance sheet — a close on day 1-7 of a month is read as the
    month before (a 52/53-week year ending 2026-01-03 is a December year end)."""
    anchor = _fiscal_anchor(kf)
    if anchor is None:
        return None
    fy, end = anchor
    adj = end - timedelta(days=7)
    return fy, adj.year, adj.month, end.isoformat()


def _approx_end(period: FiscalPeriod, fye: Tuple[int, int, int, str]) -> Tuple[int, int]:
    """(calendar year, month) the requested fiscal period most likely ended in, assuming the
    fiscal year end has not moved: the anchor's end month shifted by whole years, less three
    months per quarter before Q4."""
    fy, end_year, end_month, _iso = fye
    idx = (end_year + (period.year - fy)) * 12 + (end_month - 1)
    if period.quarter:
        idx -= 3 * (4 - period.quarter)
    return idx // 12, idx % 12 + 1


def _fiscal_calendar(kf: Optional[Dict[str, Any]], period: FiscalPeriod) -> str:
    """How the company's fiscal periods sit against the calendar (Apple's fiscal Q3 ends in
    June): read from the latest annual balance sheet's own period end, never assumed."""
    fye = _fiscal_year_end(kf)
    if fye is None:
        return ("These are the company's own fiscal periods. Its fiscal year end is not confirmed "
                "here, so they may not match calendar quarters or years: if the user means a "
                "calendar period, say you are giving the fiscal one.")
    fy, _year, month, iso = fye
    if month == 12:
        return (f"The company's fiscal year ends in December (FY{fy} ended {iso}), so its fiscal "
                "quarters line up with calendar quarters.")
    year, end_month = _approx_end(period, fye)
    today = _today_et()
    verb = "ends" if (year, end_month) >= (today.year, today.month) else "ended"
    return (f"Fiscal, not calendar: the company's fiscal year ends in {_MONTHS[month - 1]} (FY{fy} "
            f"ended {iso}), so {period.label} most likely {verb} around {_MONTHS[end_month - 1]} "
            f"{year}. If the user means a calendar quarter or year, say which fiscal period you "
            "are giving.")


# A period after the series' last reported one (2026-12-10, answer first). These notes are tool
# RESULTS: they also reach deep dives (whose system rule says never estimate) and rollback
# builds, so they never license estimating — the system prompt's ANSWER FIRST rule (absent on a
# deep dive) is what licenses a labelled scenario. Switch off → the pre-change texts, byte for
# byte (`_answer_first_on`). Each is a `str.format` template: {label} {last} {month} {year}.
_FUTURE_OUTLOOK = ("the estimates section holds analysts' estimates for future periods when "
                   "Caydex has them.")
_FUTURE_PERIOD_NOTE = ("{label} is in the future: the latest reported period in Caydex's data is "
                       "{last}. Never present any figure as {label}'s reported result; "
                       + _FUTURE_OUTLOOK)
_FUTURE_PERIOD_NOTE_PRE_ANSWER_FIRST = (
    "{label} is in the future: the latest reported period in Caydex's data is {last}. Never "
    "estimate or forecast it.")
_NOT_ENDED_NOTE = ("{label} has most likely not ended yet (around {month} {year}): the latest "
                   "reported period in Caydex's data is {last}. Never present any figure as its "
                   "reported result; " + _FUTURE_OUTLOOK)
_NOT_ENDED_NOTE_PRE_ANSWER_FIRST = (
    "{label} has most likely not ended yet (around {month} {year}): the latest reported period "
    "in Caydex's data is {last}. Never estimate it.")
# Never weaker than the pre-change "never estimate it" (a deep dive's rule says never
# estimate). The period has ended, so a cited web result MAY hold its reported figure: the note
# never forbids that one (fix round 5, 2026-12-10). The future / not-ended notes above keep
# "never present any figure as its reported result": no reported result can exist yet.
_NOT_REPORTED_NOTE = ("{label} is not in Caydex's data yet: the latest reported period is {last}. "
                      "It may not have been reported yet - never estimate it; only a cited web "
                      "result can give its reported figure.")
_NOT_REPORTED_NOTE_PRE_ANSWER_FIRST = (
    "{label} is not in Caydex's data yet: the latest reported period is {last}. It may not have "
    "been reported yet - never estimate it.")


def _answer_first_on() -> bool:
    """`CHAT_ANSWER_FIRST_ENABLED`, exactly True, read at CALL time (anything else is the
    pre-2026-12-10 text). Never per deep dive: both variants are deep-dive-safe."""
    from app.config import settings

    return settings.CHAT_ANSWER_FIRST_ENABLED is True


# The quarter a half-year filer never files: not a gap, and not "not reported yet".
_HALF_YEAR_ABSENCE = ("The company reports every six months around {label}, so it files no separate "
                      "{label}: never say it is missing, late or unreported. The nearest periods "
                      "Caydex's data holds are {nearest}; give one only as a six-month figure, "
                      "never as {label}, and never halve it.")


def _absence(period: FiscalPeriod, keys: set, other_keys: set,
             kf: Optional[Dict[str, Any]], half: frozenset = frozenset()) -> str:
    """Why `period` has no row, from the series' REAL first and last periods (`half` = those that
    are half-years)."""
    span = _span_of(period)
    other_span = "annual" if span == "quarterly" else "quarterly"
    words = _SPAN_WORDS[span]
    label = period.label
    if not keys:
        held = (f"; it holds {_SPAN_WORDS[other_span]} {_key_range(other_keys)}"
                if other_keys else "")
        return (f"Caydex's data holds no {words} for this company{held}. Never say the company "
                f"did not report {label}, and never estimate it.")
    first, last = min(keys), max(keys)
    want = _target(period)
    if want < first:
        return (f"Caydex's data for this company starts at {_key_name(first)} ({words}), so "
                f"{label} is earlier than Caydex's data goes. Say exactly that - never that the "
                "company did not report it or that the figure does not exist.")
    before = max((k for k in keys if k < want), default=None)
    after = min((k for k in keys if k > want), default=None)
    if period.quarter and before in half:
        step = _quarter_index(want) - _quarter_index(before)
        # Between two half-years, or the odd quarter just after the newest one.
        if step == 1 and (after is None or (after in half and
                                            _quarter_index(after) - _quarter_index(want) == 1)):
            nearest = " and ".join(_HALF_YEAR_PREFIX + _key_name(k)
                                   for k in (before, after) if k is not None)
            return _HALF_YEAR_ABSENCE.format(label=label, nearest=nearest)
    if want > last:
        today = _today_et()
        # Answer first (2026-12-10): never a licence to estimate. A future or unended period:
        # no figure as its REPORTED result, and a pointer to the analysts' estimates
        # (`_FUTURE_OUTLOOK`); an ended one: only a cited web result for its reported figure.
        on = _answer_first_on()
        if period.year > today.year + 1:
            return (_FUTURE_PERIOD_NOTE if on else _FUTURE_PERIOD_NOTE_PRE_ANSWER_FIRST).format(
                label=label, last=_key_name(last))
        fye = _fiscal_year_end(kf)
        end = _approx_end(period, fye) if fye is not None else None
        if end is not None and end >= (today.year, today.month):
            return (_NOT_ENDED_NOTE if on else _NOT_ENDED_NOTE_PRE_ANSWER_FIRST).format(
                label=label, last=_key_name(last), month=_MONTHS[end[1] - 1], year=end[0])
        # Ended within the reporting lag (a 10-K can follow its year by ~3 months, a foreign
        # filer's by ~4) — else the series simply ENDS there (an acquired or delisted company,
        # a filer that stopped reporting) and "not reported yet" would be false.
        months_ago = (today.year * 12 + today.month - (end[0] * 12 + end[1])) if end else None
        if (months_ago is not None and months_ago <= _REPORTING_LAG_MONTHS) or (
                end is None and period.year >= today.year - 1):
            return (_NOT_REPORTED_NOTE if on else _NOT_REPORTED_NOTE_PRE_ANSWER_FIRST).format(
                label=label, last=_key_name(last))
        return (f"Caydex's data for this company ends at {_key_name(last)} ({words}), so it "
                f"holds nothing for {label}. Say exactly that - never that the company did not "
                "report it, and never estimate it.")
    nearest = " and ".join(_key_name(k) for k in (before, after) if k is not None)
    return (f"Caydex's data has no row for {label}, although it holds {words} from "
            f"{_key_name(first)} to {_key_name(last)}: a gap in the filed data (for example "
            f"around a change of fiscal year end). The nearest periods it holds are {nearest}; "
            f"never present either as {label}, and never estimate it.")


def _failed_legs(degraded: Any) -> set:
    return {d for d in degraded if isinstance(d, str)} if isinstance(degraded, (list, tuple)) else set()


def _span_failed(degraded: Any, span: str) -> bool:
    return bool(_failed_legs(degraded) & _SPAN_LEGS[span])


# Which statement each growth series is read from (the service's `degraded` leg names).
_SERIES_STATEMENT = {"revenue": "income", "eps": "income", "net_income": "income",
                     "operating_income": "income", "free_cash_flow": "cashflow",
                     "operating_cash_flow": "cashflow", "capital_expenditure": "cashflow"}


def _money_exact(value: Any) -> Optional[str]:
    """`_money` plus the full amount as filed — one period's answer can carry it ("Apple's EXACT
    revenue in fiscal Q3 2019"), where the rounded "53.81B" alone could not."""
    short = _money(value)
    f = _num(value)
    if short is None or f is None or abs(f) < 1e4:
        return short
    return f"{short} ({f:,.0f} as reported)"


def _capex_exact(value: Any) -> Optional[str]:
    """Capital expenditure's exact form: the series holds the cash SPENT (positive), and the
    statement files it negative, so "as reported" would be false — "2.78B (2,777,000,000
    spent; filed as a negative)"."""
    short = _money(value)
    f = _num(value)
    if short is None or f is None or abs(f) < 1e4:
        return short
    return f"{short} ({f:,.0f} spent; filed as a negative)"


# The exact formatter of one period's row: a per-series override, else by the series' format.
_EXACT_BY_SERIES = {"capital_expenditure": _capex_exact}
_EXACT_BY_FORMAT = {_money: _money_exact}


def _exact_format(key: str, fmt: Any) -> Any:
    return _EXACT_BY_SERIES.get(key) or _EXACT_BY_FORMAT.get(fmt, fmt)


def _growth_period_block(resp: Any, kf: Optional[Dict[str, Any]],
                         period: FiscalPeriod) -> Optional[Dict[str, Any]]:
    """`period`'s rows from the growth series (every cached period, not the trimmed list), or an
    honest absence naming the series' real first and last periods."""
    levels = _get(resp, "peer_group_levels")
    levels = levels if isinstance(levels, dict) else {}
    span = _span_of(period)
    other_span = "annual" if span == "quarterly" else "quarterly"
    want = _target(period)
    keys = {"annual": set(), "quarterly": set()}
    found: Dict[str, str] = {}
    quarters: Dict[str, List[str]] = {}
    withheld = _not_meaningful(resp)
    half = _growth_half_years(resp)
    for key, attr, fmt, level_key in _GROWTH_SERIES:
        if key in withheld:
            continue        # named below as not meaningful, never shown
        exact = _exact_format(key, fmt)
        for s in ("annual", "quarterly"):
            peer = _peer_word(levels.get(f"{level_key}_{s}"))
            for label, point in _newest_first(_get(resp, f"{attr}_{s}")):
                pk = _period_key(label)
                if pk is None or (pk[1] == 9) != (s == "annual") or not _growth_shown(point, fmt):
                    continue
                keys[s].add(pk)
                if s == span and pk == want:
                    row = _growth_row(_span_label(period.label, pk, half), point, exact, peer)
                    if row and key not in found:
                        found[key] = row
                elif span == "annual" and s == "quarterly" and pk[0] == period.year:
                    row = _growth_row(_span_label(_key_name(pk), pk, half), point, exact, peer)
                    if row:
                        quarters.setdefault(key, []).append(row)
    degraded = _get(resp, "degraded")
    note = _degraded_note(degraded)
    if not keys["annual"] and not keys["quarterly"]:
        if note:
            raise _Incomplete(note)
        return None
    block: Dict[str, Any] = {"basis": _GROWTH_BASIS, "period": period.label,
                             "currency": _growth_currency(resp, kf)}
    if withheld:
        block[_NOT_MEANINGFUL_KEY] = _not_meaningful_note(withheld)
    if found:
        for key, _attr, _fmt, _lk in _GROWTH_SERIES:
            if key in found:
                block[key] = found[key]
        # A series whose statement leg failed in this build did not load; any other one has no
        # figure for this period in Caydex's data. Neither is ever zero. A series withheld as
        # not meaningful for this company is neither (it is named above).
        failed = _failed_legs(degraded)
        missing = [key for key, *_r in _GROWTH_SERIES if key not in found and key not in withheld]
        unloaded = [key for key in missing if f"{span}_{_SERIES_STATEMENT[key]}" in failed]
        absent = [key for key in missing if key not in unloaded]
        if unloaded:
            block["not_loaded_in_this_build"] = unloaded
        if absent:
            block["not_in_data_for_this_period"] = absent
        block["eps_basis"] = "GAAP diluted EPS (per share)"
    elif _span_failed(degraded, span):
        raise _Incomplete(f"{period.label}: {note}")
    elif quarters:
        block["note"] = _QUARTERS_NOT_ANNUAL.format(label=period.label)
        block["quarters"] = quarters
        block["eps_basis"] = "GAAP diluted EPS (per share)"
    else:
        block["not_in_data"] = _absence(period, keys[span], keys[other_span], kf, half)
    _note_half_years(block, [found, quarters])
    if note:
        block["incomplete"] = note
    history = _history(keys)
    if history:
        block["history"] = history
    return block


def _margins_period_block(resp: Any, kf: Optional[Dict[str, Any]],
                          period: FiscalPeriod) -> Optional[Dict[str, Any]]:
    """`period`'s margins from the whole cached series, or an honest absence."""
    levels = _get(resp, "peer_group_levels")
    levels = levels if isinstance(levels, dict) else {}
    fallback_level = _get(resp, "peer_group_level")
    span = _span_of(period)
    other_span = "annual" if span == "quarterly" else "quarterly"
    want = _target(period)
    keys = {"annual": set(), "quarterly": set()}
    found: Optional[str] = None
    quarters: List[str] = []
    half = _half_year_keys(_get(resp, "quarterly"))
    for s in ("annual", "quarterly"):
        peers = _margin_peers(levels, s, fallback_level)
        for label, point in _newest_first(_get(resp, s)):
            pk = _period_key(label)
            if pk is None or (pk[1] == 9) != (s == "annual") or not _margin_shown(point):
                continue
            keys[s].add(pk)
            if s == span and pk == want and found is None:
                found = _margin_row(_span_label(period.label, pk, half), point, peers)
            elif span == "annual" and s == "quarterly" and pk[0] == period.year:
                row = _margin_row(_span_label(_key_name(pk), pk, half), point, peers)
                if row:
                    quarters.append(row)
    degraded = _get(resp, "degraded")
    note = _degraded_note(degraded)
    if not keys["annual"] and not keys["quarterly"]:
        if note:
            raise _Incomplete(note)
        return None
    block: Dict[str, Any] = {"basis": _MARGINS_BASIS, "period": period.label}
    if found:
        block["margins"] = found
    elif _span_failed(degraded, span):
        raise _Incomplete(f"{period.label}: {note}")
    elif quarters:
        block["note"] = _QUARTERS_NOT_ANNUAL.format(label=period.label)
        block["quarters"] = quarters
    else:
        block["not_in_data"] = _absence(period, keys[span], keys[other_span], kf, half)
    _note_half_years(block, [found, quarters])
    if note:
        block["incomplete"] = note
    history = _history(keys)
    if history:
        block["history"] = history
    return block


def _snapshot_metrics(snap: Any, ticker: Optional[str] = None) -> Tuple[List[str], List[str]]:
    """`("Name: value", ...)` from a snapshot card (peer-worded names), and the names whose value
    is a placeholder. A card's Earnings Yield is re-derived from the card's own P/E
    (`with_derived_earnings_yield`) — the yield beside a P/E is always that P/E's inverse."""
    from app.utils.earnings_yield import with_derived_earnings_yield
    from app.utils.peer_wording import peer_worded_metric_name

    shown: List[str] = []
    missing: List[str] = []
    for metric in with_derived_earnings_yield(_get(snap, "metrics") or [], ticker):
        view = SimpleNamespace(name=_get(metric, "name"), peer_level=_get(metric, "peer_level"))
        name = _text(peer_worded_metric_name(view), _NAME_MAX)
        value = _text(_get(metric, "value"), 32)
        if not name:
            continue
        if value is None or value in _PLACEHOLDERS:
            missing.append(name)
        else:
            shown.append(f"{name}: {value}")
    return shown, missing


# How to read the Altman Z-Score row (2026-12-10): the JOBY answer treated the score as the
# whole answer to "what is the chance it goes bankrupt". Bands are the Health Check card's.
# Additive evidence on every build (no switch twin), so neutral wording: no "estimate".
_ALTMAN_Z_READING = (
    "Altman Z-Score bands (the Health Check card's): above 3.0 safe, 1.8 to 3.0 grey, 1.8 or "
    "below distress. It is one input to a risk assessment, not a probability of failure: it "
    "runs low by construction for a company with little revenue or a large accumulated deficit "
    "(an early-stage company), and the share of distress-zone companies that later failed in "
    "published studies is a base rate for similar companies, not a reported probability for "
    "this company."
)


def _health_block(value: Any) -> Optional[Dict[str, Any]]:
    """The Financial Health card. A degraded build with nothing to show (its legs failed — the
    card then carries only a placeholder metric) did not load; it never reads as "none"."""
    snap, degraded = _unwrap_status(value)
    shown, missing = _snapshot_metrics(snap)
    if not shown:
        if degraded:
            raise _Incomplete("the health card's build was degraded: " + ", ".join(degraded[:4]))
        return None
    block: Dict[str, Any] = {"basis": _HEALTH_BASIS, "ratios": shown}
    if any(row.lower().startswith("altman z") for row in shown):
        block["altman_z_reading"] = _ALTMAN_Z_READING
    as_of = _text(_get(snap, "computed_at"), 24)
    if as_of:
        block["as_of"] = as_of
    if missing:
        block["not_available"] = missing
    if degraded:
        block["incomplete"] = _SNAPSHOT_INCOMPLETE
    return block


_UPCOMING_ROWS = 2
_UNDATED = "9999-12-31"


def _earnings_rows(quarters: Any, fmt: Any, today: str, limit: int,
                   half: frozenset = frozenset()) -> Tuple[List[str], List[Tuple[str, str]]]:
    """(reported rows newest first, upcoming `(fiscal date, row)` NEAREST first).

    A quarter with no actual, or a period that ends after today, is pending — never a miss. Only
    quarters AFTER the newest reported one are pending (an older quarter with no result is a hole
    in the history, never "upcoming"), and the NEAREST `_UPCOMING_ROWS` are kept: the earnings
    service lists every future quarter it has an estimate for, so keeping the farthest would
    present a quarter nine months out as the next report. One row per fiscal date (the later
    row in the service's order wins a duplicate)."""
    if not isinstance(quarters, (list, tuple)):
        return [], []
    by_period: Dict[str, Tuple[str, int, Any]] = {}
    for i, q in enumerate(quarters):
        fiscal = _iso_date(_get(q, "fiscal_date")) or ""
        key = fiscal or f"label:{_text(_get(q, 'quarter'), 16) or i}"
        by_period[key] = (fiscal, i, q)
    reported_rows: List[Tuple[str, int, Any, str]] = []
    pending: List[Tuple[str, int, Any]] = []
    for fiscal, i, q in by_period.values():
        actual = fmt(_get(q, "actual_value"))
        if actual is None or (fiscal and fiscal > today):
            pending.append((fiscal, i, q))
        else:
            reported_rows.append((fiscal, i, q, actual))
    latest_reported = max((f for f, _i, _q, _a in reported_rows if f), default="")
    pending = [p for p in pending if not (p[0] and latest_reported and p[0] <= latest_reported)]
    pending.sort(key=lambda p: (p[0] or _UNDATED, p[1]))
    upcoming: List[Tuple[str, str]] = []
    for fiscal, _i, q in pending[:_UPCOMING_ROWS]:
        label = _span_label(_text(_get(q, "quarter"), 16) or "quarter", fiscal, half)
        head = f"{label} (period ending {fiscal})" if fiscal else label
        estimate = fmt(_get(q, "estimate_value")) if _get(q, "has_estimate") is not False else None
        # A period that has not ended is "upcoming"; one that ended with no result yet is "not
        # yet reported" — neither is ever a miss.
        state = "upcoming" if (not fiscal or fiscal > today) else "not yet reported in Caydex's data"
        upcoming.append((fiscal or _UNDATED,
                         f"{head}: {state}" + (f", estimate {estimate}" if estimate else "")))
    reported_rows.sort(key=lambda it: (it[0], it[1]), reverse=True)
    reported: List[str] = []
    for fiscal, _i, q, actual in reported_rows[:max(0, limit)]:
        label = _span_label(_text(_get(q, "quarter"), 16) or "quarter", fiscal, half)
        head = f"{label} (period ending {fiscal})" if fiscal else label
        has_estimate = _get(q, "has_estimate")
        estimate = fmt(_get(q, "estimate_value")) if has_estimate is not False else None
        surprise = _num(_get(q, "surprise_percent"))
        comparable = has_estimate is True or (has_estimate is None and surprise is not None)
        if comparable and estimate:
            text = f"{head}: {actual} vs estimate {estimate}"
            if surprise is not None and abs(surprise) < _PCT_MAX:
                if surprise > 0:
                    text += f" - beat by {surprise:.1f}%"
                elif surprise < 0:
                    text += f" - missed by {abs(surprise):.1f}%"
                else:
                    text += " - in line"
        else:
            text = f"{head}: {actual} (no comparable estimate)"
        reported.append(text)
    return reported, upcoming


def _next_report(ned: Any, today: str) -> Optional[str]:
    if ned is None:
        return None
    day = _iso_date(_get(ned, "date"))
    if not day:
        return None
    if day < today:
        return f"not yet announced in Caydex's data (the last known date, {day}, has passed)"
    status = ("confirmed by the company" if _get(ned, "is_confirmed") is True
              else "projected, not yet confirmed")
    timing = _text(_get(ned, "timing"), 40)
    return f"{day} ({status}" + (f", {timing}" if timing else "") + ")"


def _earnings_block(resp: Any, kf: Optional[Dict[str, Any]], limit: int) -> Optional[Dict[str, Any]]:
    today = _today_et().isoformat()
    eps_rows, rev_rows = _get(resp, "eps_quarters"), _get(resp, "revenue_quarters")
    half = _half_year_dates(eps_rows, rev_rows)
    eps, eps_up = _earnings_rows(eps_rows, _per_share, today, limit, half)
    rev, rev_up = _earnings_rows(rev_rows, _money, today, limit, half)
    nxt = _next_report(_get(resp, "next_earnings_date"), today)
    if not (eps or rev or eps_up or rev_up or nxt):
        if _get(resp, "degraded"):
            raise _Incomplete("the earnings build was partial")
        return None
    ccy = _statement_currency(kf)
    block: Dict[str, Any] = {
        "basis": _EARNINGS_BASIS,
        "currency": ("USD" if ccy == "USD" else
                     "not confirmed - results against estimates may be in US dollars or in the "
                     "company's reporting currency; never convert"),
    }
    if eps:
        block["eps"] = eps
    if rev:
        block["revenue"] = rev
    if eps_up or rev_up:
        # Nearest first across both series (EPS before revenue for the same quarter), so the
        # size trimmer — which drops the LAST entry — drops the farthest quarter first.
        merged = sorted([(day, 0, "EPS " + r) for day, r in eps_up]
                        + [(day, 1, "revenue " + r) for day, r in rev_up])
        block["upcoming"] = [row for _day, _kind, row in merged]
    _note_half_years(block, block)
    if nxt:
        block["next_report"] = nxt
    note = _degraded_note(_get(resp, "degraded"))
    if note:
        block["incomplete"] = note
    return block


def _range_text(rng: Any, fmt: Any) -> Optional[str]:
    avg = fmt(_get(rng, "avg")) if rng is not None else None
    if avg is None:
        return None
    low, high = fmt(_get(rng, "low")), fmt(_get(rng, "high"))
    if low and high:
        return f"{avg} (low {low}, high {high})"
    return avg


def _fiscal_anchor(kf: Optional[Dict[str, Any]]) -> Optional[Tuple[int, date]]:
    """(fiscal year, period end) of the latest REPORTED annual statement — the key facts' balance
    sheet carries FMP's own `fiscalYear` and its period end — normalised for a Jan 1-7 close
    (`annual_fiscal_year`). None without a real 4-digit fiscal year: a date-only guess is the
    calendar-year label this anchor exists to replace."""
    from app.utils.period_labels import annual_fiscal_year

    sheet = (kf or {}).get("balance_sheet")
    if not isinstance(sheet, dict):
        return None
    end = _iso_date(sheet.get("period_end"))
    raw_fy = sheet.get("fiscal_year")
    if not end or not (isinstance(raw_fy, str) and len(raw_fy.strip()) == 4 and raw_fy.strip().isdigit()):
        return None
    fy = annual_fiscal_year({"date": end, "fiscalYear": raw_fy.strip()})
    if not (len(fy) == 4 and fy.isdigit()):
        return None
    try:
        return int(fy), date.fromisoformat(end)
    except ValueError:
        return None


def _estimate_fiscal_label(day: Optional[str], anchor: Optional[Tuple[int, date]]) -> Optional[str]:
    """The company's own fiscal-year label for an estimate row ending on `day`: the newest
    reported fiscal year plus the whole years between the two period ends — the report's
    `_forecast_fiscal_label` math (final review 2026-10-09: the calendar year of the period end
    labelled Home Depot's FY2026, ending 2027-01-31, "FY2027", one ahead of its growth rows, and
    the year in between vanished). None when it cannot be anchored."""
    if not day or anchor is None:
        return None
    try:
        end = date.fromisoformat(day)
    except ValueError:
        return None
    fy, anchor_end = anchor
    return f"FY{fy + round((end - anchor_end).days / 365.25)}"


_ENDED_UNREPORTED = ", year ended, results not in Caydex's data yet"


def _ended_unreported(period: Any, anchor: Optional[Tuple[int, date]]) -> bool:
    """A fiscal year that has closed but is later than the last reported one: every December
    filer from 1 January until its annual report. Compared by fiscal YEAR (an estimate's period
    end can sit days off the filed one), and only within the reporting lag — a company that
    stopped reporting has no year "about to be reported"."""
    day = _iso_date(_get(period, "date"))
    if anchor is None or day is None or _get(period, "is_forward") is not False:
        return False
    end = date.fromisoformat(day)
    if _months_between(end, _today_et()) >= _REPORTING_LAG_MONTHS:
        return False
    label = _estimate_fiscal_label(day, anchor)
    return label is not None and int(label[2:]) > anchor[0]


def _estimates_block(payload: Dict[str, Any], kf: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    anchor = _fiscal_anchor(kf)
    periods = [p for p in payload.get("periods") or []
               if _get(p, "is_forward") is True or _ended_unreported(p, anchor)]
    periods.sort(key=lambda p: _iso_date(_get(p, "date")) or "9999-12-31")
    rows: List[str] = []
    for p in periods:
        day = _iso_date(_get(p, "date"))
        # Never the analyst feed's own "FY<calendar year of the period end>" label: with no
        # reported anchor the row is named by its period end alone.
        label = _estimate_fiscal_label(day, anchor) or (
            "fiscal year" if day else "a future fiscal year (undated)")
        parts = []
        rev = _range_text(_get(p, "revenue"), _money)
        if rev:
            n = _num(_get(p, "num_analysts_revenue"))
            parts.append(f"revenue {rev}" + (f", {int(n)} analysts" if n and n > 0 else ""))
        eps = _range_text(_get(p, "eps"), _per_share)
        if eps:
            n = _num(_get(p, "num_analysts_eps"))
            parts.append(f"EPS {eps}" + (f", {int(n)} analysts" if n and n > 0 else ""))
        if not parts:
            continue
        if label.startswith("FY"):
            ended = _ENDED_UNREPORTED if _get(p, "is_forward") is False else ""
            head = f"{label} (period ending {day}{ended})"
        else:
            head = f"fiscal year ending {day}" if day else label
        rows.append(head + ": " + "; ".join(parts))
        if len(rows) >= _ESTIMATE_ROWS:
            break
    if not rows:
        return None
    ccy = _statement_currency(kf)
    if ccy == "USD":
        currency = "USD"
    elif ccy:
        currency = f"{ccy} (the company's reporting currency, as published - never converted)"
    else:
        currency = "not confirmed (as published - never converted)"
    return {"basis": _ESTIMATES_BASIS, "currency": currency, "periods": rows}


def _ccy_code(raw: Any) -> Optional[str]:
    """A 3-letter currency code, upper-cased, or None — never a guess."""
    if not isinstance(raw, str):
        return None
    code = raw.strip().upper()
    return code if len(code) == 3 and code.isascii() and code.isalpha() else None


def _fair_value(snap: Any, kf: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """The Caydex estimate ONLY while `DCF_ENABLED` (it is unpublished otherwise); else the
    third-party DCF, labelled as one. Neither is ever a price target. Both are per-share values
    set against the live price, so they are in the currency the stock TRADES in (the estimate's
    own code when it carries one), never the statements' currency."""
    from app.config import settings

    trading = _price_currency(kf)
    if settings.DCF_ENABLED:
        est = _get(snap, "caydex_estimate")
        if est is None:
            # The estimate's inputs could not be fetched for this serve (an outage, not a
            # refusal — valuation_snapshot_service sets the flag True or leaves it None): say
            # so, or the answer reads as "Caydex has no estimate for this company".
            if _get(snap, "caydex_estimate_unavailable") is True:
                return {"source": "Caydex fair value model", "status": _CAYDEX_FV_UNAVAILABLE,
                        "reason": _CAYDEX_FV_UNAVAILABLE_REASON}
            return None
        status = _get(est, "status")
        if status == "refused":
            reason = _text(_get(est, "refusal_reason"), 200)
            return {"source": "Caydex fair value model", "status": "no estimate for this company",
                    "reason": reason or "the model declined to estimate this company"}
        if status != "ok":
            return None
        value = _per_share(_get(est, "fair_value"))
        if value is None:
            return None
        ccy = _ccy_code(_get(est, "currency")) or trading
        text = f"{value} {ccy} per share" if ccy else f"{value} per share"
        low, high = _per_share(_get(est, "range_low")), _per_share(_get(est, "range_high"))
        out: Dict[str, Any] = {"source": "Caydex fair value model", "value": text,
                               "currency": ccy or _trading_label(kf), "label": _CAYDEX_FV_LABEL}
        if low and high:
            out["range"] = f"{low} to {high}"
        as_of = _iso_date(_get(est, "as_of"))
        if as_of:
            out["as_of"] = as_of
        return out
    dcf = _get(snap, "dcf")
    if dcf is None:
        return None
    status = _get(dcf, "status")
    if status == "negative_cash_flow":
        return {"source": "third-party discounted-cash-flow model", "status": "no value",
                "reason": "the model's projected cash flow is negative, so it gives no value",
                "label": _THIRD_PARTY_DCF_LABEL}
    if status != "ok":
        return None
    value = _per_share(_get(dcf, "value"))
    if value is None:
        return None
    out = {"source": "third-party discounted-cash-flow model",
           "value": f"{value} {trading} per share" if trading else f"{value} per share",
           "currency": _trading_label(kf), "label": _THIRD_PARTY_DCF_LABEL}
    as_of = _iso_date(_get(dcf, "as_of"))
    if as_of:
        out["as_of"] = as_of
    return out


def _valuation_block(value: Any, kf: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """The Price card's multiples plus the fair value. A degraded multiples build with nothing to
    show (and no fair value) did not load; it never reads as "none"."""
    snap, degraded = _unwrap_status(value)
    shown, missing = _snapshot_metrics(snap, (kf or {}).get("ticker"))
    fair = _fair_value(snap, kf)
    # An unavailable estimate is not something to show: with no multiples beside it the card
    # did not load (the doors' refund gate counts that block as missing, never as an answer).
    fair_unavailable = isinstance(fair, dict) and fair.get("status") == _CAYDEX_FV_UNAVAILABLE
    if not shown and (not fair or fair_unavailable):
        if degraded:
            raise _Incomplete("the Price card's build was degraded: " + ", ".join(degraded[:4]))
        if fair_unavailable:
            raise _Incomplete("no multiples to show and the fair value's inputs did not load")
        return None
    priced = (_KEY_STATS_PE_DAILY_CLOSE
              if (kf or {}).get("pe_basis") == _PE_BASIS_TWO_CURRENCIES else _KEY_STATS_PE_LIVE)
    block: Dict[str, Any] = {"basis": _VALUATION_BASIS.format(key_stats=priced)}
    as_of = _text(_get(snap, "computed_at"), 24)
    if as_of:
        block["as_of"] = as_of
    if shown:
        block["multiples"] = shown
    if missing:
        block["not_available"] = missing
    if degraded:
        block["incomplete"] = _SNAPSHOT_INCOMPLETE
    if fair:
        block["fair_value"] = fair
    return block


_TOTAL_REVENUE_BAR = "Total Revenue"     # `revenue_breakdown_service._TOTAL_REVENUE_NAME`


def _is_revenue_placeholder(raw_sources: Any) -> bool:
    """The Revenue card's zero-height chart bar — exactly one source, named "Total Revenue", at
    0.0 — which the service draws whenever it has no revenue source at all (final review
    2026-10-09). It is a CHART placeholder, never a revenue figure: read as one, a just-listed
    company or a feed gap told the model it earned exactly zero. The honest POSITIVE Total
    Revenue fallback (no segmentation, revenue from the income statement) is not this shape."""
    if not isinstance(raw_sources, (list, tuple)) or len(raw_sources) != 1:
        return False
    src = raw_sources[0]
    value = _num(_get(src, "value"))
    return _get(src, "name") == _TOTAL_REVENUE_BAR and value == 0.0


def _segments_block(resp: Any, kf: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    fy = _text(_get(resp, "fiscal_year"), 8)
    reported = _num(_get(resp, "reported_revenue"))
    raw_sources = _get(resp, "revenue_sources") or []
    placeholder = _is_revenue_placeholder(raw_sources)
    if placeholder and reported is None:
        # The "we know nothing" card (income statement empty, revenue unreported): did not load
        # — never a zero, never "no segments".
        raise _Incomplete("the revenue breakdown carries only its chart placeholder")
    # The rows the Financials tab draws (2026-12-24, OTHER-3): its names (the XBRL member suffix
    # cut: "Wafer", never "Wafer [member]") and its fold of the revenue the segments leave
    # unattributed into "Other" — one helper, `tab_revenue_sources`, never a copy of either rule
    # here. Chat used to print the raw keys and a smaller "Other" than the screen beside it.
    from app.services.revenue_breakdown_service import _INTEREST_GAP_NAME, tab_revenue_sources

    tab_rows, folded = ([], None) if placeholder else tab_revenue_sources(resp)
    sources = []
    gaps = []
    for row in tab_rows:
        name = _text(row.name, _NAME_MAX)
        value = _num(row.value)
        if not name or value is None or abs(value) >= _MONEY_MAX:
            continue
        # Not a segment: no business earned it (`_INTEREST_GAP_NAME`). Told by the service's RAW
        # key, never the name shown: a filer's "Interest Paid and Other [member]" is a segment.
        if row.raw_name == _INTEREST_GAP_NAME:
            gaps.append(value)
            continue
        sources.append((name, value))
    sources.sort(key=lambda it: it[1], reverse=True)
    interest_gap = max(gaps) if gaps else None
    if interest_gap is not None:
        share_base, share_of, basis = (
            sum(v for _, v in sources), "segment revenue", _LENDER_SEGMENTS_BASIS)
    elif reported is None or reported <= 0:
        share_base, share_of, basis = (
            sum(v for _, v in sources), "segment revenue", _SEGMENTS_NO_REVENUE_BASIS)
    else:
        share_base, share_of, basis = reported, "reported revenue", _SEGMENTS_BASIS
    rows = []
    for name, value in sources[:_SEGMENT_ROWS]:
        text = f"{name}: {_money(value)}"
        if share_base is not None and share_base > 0:
            share = value / share_base * 100
            if math.isfinite(share) and abs(share) < _PCT_MAX:
                text += f" ({share:.1f}% of {share_of})"
        rows.append(text)
    degraded = _get(resp, "degraded") or []
    if not rows and reported is None:
        return None
    block: Dict[str, Any] = {
        "basis": basis,
        "period": f"FY{fy}" if fy and fy.isdigit() else (fy or "latest fiscal year"),
        "currency": _currency_label(kf),
    }
    if _money(reported):
        block["reported_revenue"] = _money(reported)
    if rows:
        block["segments"] = rows
    elif placeholder:
        # A REPORTED zero or negative revenue (a pre-revenue filer): the signed figure above is
        # the answer; the 0.0 bar is the chart's, never a segment.
        block["segments_note"] = "no segment breakdown was reported for this period"
    if len(sources) > _SEGMENT_ROWS:
        block["more_segments_not_shown"] = len(sources) - _SEGMENT_ROWS
    # Said beside the row, so the folded amount is never read as a segment the filer reported.
    if (folded is not None and _money(folded)
            and any(name == _OTHER_ROW for name, _ in sources[:_SEGMENT_ROWS])):
        block["other_includes"] = (
            f"Other includes {_money(folded)} of reported revenue that the segment figures do not "
            "attribute to any segment")
    if interest_gap is not None and _money(interest_gap):
        block["interest_paid"] = (
            f"Reported revenue includes about {_money(interest_gap)} of interest paid and other "
            "items, which no segment earns")
    elims = _money(_get(resp, "intersegment_eliminations"))
    if elims:
        block["intersegment_eliminations"] = (
            f"{elims} of sales between segments are removed in consolidation")
    if isinstance(degraded, (list, tuple)) and "segmentation_unavailable" in degraded:
        block["incomplete"] = "Segment detail did not load in this build; only total revenue is shown."
    return block


def _window_text(raw: Any) -> Optional[str]:
    """The average-yield window ('8Q' → 'the last 8 quarters', '5Y' → '5 years')."""
    t = _text(raw, 6)
    if not t:
        return None
    m = re.match(r"^(\d{1,2})([QY])$", t.upper())
    if not m:
        return t
    n, unit = int(m.group(1)), m.group(2)
    return f"the last {n} quarters" if unit == "Q" else f"{n} years"


def _coverage_row(label: str, paid: float, fcf: float) -> Optional[str]:
    paid_text, fcf_text = _money(paid), _money(fcf)
    if paid_text is None or fcf_text is None:
        return None
    text = f"{label}: dividends paid {paid_text}, free cash flow {fcf_text} - "
    if fcf < 0:
        return text + "dividends EXCEEDED free cash flow, which was negative"
    share = _pct(paid / fcf * 100, signed=False)
    if paid > fcf:
        return text + "dividends EXCEEDED free cash flow" + (f" ({share} of it)" if share else "")
    return text + f"dividends were {share} of free cash flow"


def _cash_coverage(soc: Any, growth: Any, kf: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Dividends paid against the free cash flow of the same periods (the live KO answer said a
    5.30B free cash flow "easily supports" 8.8B of dividends). The latest fiscal year whose four
    quarters are all measured, and the latest four quarters when they are not that year. None for
    a non-payer and where free cash flow means nothing (a bank, insurer, lender or broker)."""
    if _get(soc, "dividend_info") is None:
        return None
    kf = kf or {}
    pays_none = _pays_none_now(soc, kf)
    if kf.get("fcf_not_meaningful") is True or "free_cash_flow" in _not_meaningful(growth):
        return None

    def not_computed(reason: str) -> Optional[Dict[str, Any]]:
        if pays_none:       # a suspended payer keeps its card: a zero dividend is not missing data
            return None
        return {"status": _CASH_COVERAGE_NOT_COMPUTED.format(reason=reason)}

    if growth is None:
        return not_computed("free cash flow did not load in this answer")
    if kf.get("fcf_not_meaningful") is not False and kf.get("financial_services") is not False:
        return not_computed("the company could not be told apart from a bank or insurer")
    # 2026-12-22: never a total across a change of reporting currency. A quarter's dividends and
    # its free cash flow come from one cash-flow row, one currency, but a four-quarter or
    # fiscal-year total can straddle the change. Growth in two currencies is safe only when the
    # dividends name one (their quarters then sit after the change).
    soc_code, growth_code = _get(soc, "reporting_currency"), _get(growth, "reporting_currency")
    soc_code = soc_code if isinstance(soc_code, str) and soc_code else None
    growth_code = growth_code if isinstance(growth_code, str) and growth_code else None
    if (_get(soc, "currency_mixed") is True
            or (_get(growth, "currency_mixed") is True and soc_code is None)):
        return not_computed(_COVERAGE_MIXED_REASON)
    if soc_code and growth_code and soc_code != growth_code:
        return not_computed(_COVERAGE_CURRENCIES_DIFFER_REASON)

    paid: Dict[Tuple[int, int], Optional[float]] = {}
    for label, point in _newest_first(_get(soc, "data_points")):
        key = _period_key(label)
        if key is None or key[1] == 9:
            continue
        # A payer's 0.0 can be a blank dividend line as well as a quarter with no payment, so it
        # is unknown here: an understated total would read as "covered".
        amount = _num(_get(point, "dividend_amount"))
        known = _get(point, "cash_flow_reported") is not False and amount is not None and amount > 0
        paid[key] = amount * 1e6 if known else None

    def flows(span: str) -> Dict[Tuple[int, int], float]:
        return {k: v for label, p in _newest_first(_get(growth, f"free_cash_flow_{span}"))
                if (k := _period_key(label)) is not None and (k[1] == 9) == (span == "annual")
                and (v := _num(_get(p, "value")))}         # exactly 0 is the data's blank

    def total(keys: List[Tuple[int, int]], values: Dict[Tuple[int, int], Any]) -> Optional[float]:
        found = [values.get(k) for k in keys]
        return None if any(v is None for v in found) else sum(found)

    annual, quarterly = flows("annual"), flows("quarterly")
    half = _six_month_cash_keys(soc)
    rows: List[str] = []
    latest = sorted(paid)[-4:]
    for year in sorted({k[0] for k in paid}, reverse=True):
        quarters = [(year, q) for q in (1, 2, 3, 4)]
        if half.issuperset(quarters[1::2]):
            quarters = quarters[1::2]       # two half-years make the fiscal year
        spent, fcf = total(quarters, paid), annual.get((year, 9))
        if spent is None or fcf is None:
            continue
        row = _coverage_row(f"FY{year}", spent, fcf)
        if row:
            rows.append(row)
            if latest == quarters:
                latest = []
        break
    if (len(latest) == 4 and not half.intersection(latest)
            and _quarter_index(latest[-1]) - _quarter_index(latest[0]) == 3):
        spent, fcf = total(latest, paid), total(latest, quarterly)
        row = (_coverage_row(f"the four quarters {_key_range(set(latest))}", spent, fcf)
               if spent is not None and fcf else None)
        if row:
            rows.insert(0, row)
    if not rows:
        return not_computed("dividends and free cash flow are not both in Caydex's data for the "
                            "same four quarters or fiscal year")
    return {"basis": _CASH_COVERAGE_BASIS, "by_period": rows}


def _pays_none_now(soc: Any, kf: Dict[str, Any]) -> bool:
    """Whether the company pays no dividend today: Key Stats says so, or (with no Key Stats row)
    the last fiscal year and the last four reported quarters are all a measured zero."""
    rows = kf.get("rows") if isinstance(kf.get("rows"), dict) else {}
    row = rows.get("Dividends")
    row = row.strip() if isinstance(row, str) else ""
    if row and row not in _PLACEHOLDERS:
        return row == "None"
    if _num(_get(_get(soc, "dividend_info"), "dividend_per_share")) != 0:
        return False
    recent = [p for _label, p in _newest_first(_get(soc, "data_points"))][:4]
    return len(recent) == 4 and all(
        _get(p, "cash_flow_reported") is not False and _num(_get(p, "dividend_amount")) == 0
        for p in recent)


def _share_count_text(change: str, data_points: Any, half: frozenset) -> str:
    """The change with its window. Like the report, only the START is named: the newest point can
    be an estimate the summary skips."""
    start = next((_period_label(_get(p, "period")) for p in data_points or []
                  if (_num(_get(p, "shares_outstanding")) or 0) > 0), None)
    span = ("up to eight reports, half-years among them" if half
            else "up to eight quarters")
    return (f"{change} " + (f"since {start} " if start else "")
            + f"({span}, not a twelve-month change)")


def _trailing_year_has_half_years(points: Any, half: frozenset) -> bool:
    """Whether a half-year is among the last four reports with cash figures, so the card's
    trailing year is not four quarters. Until 2026-12-20 the card added those four up as one
    year and its yields were withheld here."""
    known = [_period_key(label) for label, p in _newest_first(points)
             if _get(p, "cash_flow_reported") is not False]
    return any(k in half for k in known[:4])


def _dividend_code(row: Any) -> Optional[str]:
    """An annual dividend's own ISO code (`currency`, 2026-12-22), or None."""
    code = _get(row, "currency")
    return code if isinstance(code, str) and re.fullmatch(r"[A-Z]{3}", code) else None


def _annual_dividend_codes(info: Any) -> Dict[str, str]:
    """``{fiscal year: ISO code}`` of the annual dividends that state one."""
    rows = _get(info, "annual_dividends")
    out: Dict[str, str] = {}
    for row in rows if isinstance(rows, (list, tuple)) else []:
        year, code = _text(_get(row, "year"), 8), _dividend_code(row)
        if year and code:
            out[year] = code
    return out


def _with_code(value: str, code: Optional[str]) -> str:
    return f"{value} {code}" if code else f"{value} (currency not stated)"


#: `share_count_check` (2027-01-01): FMP can count a foreign company's ordinary shares in some quarters
#: and years and its US shares in others, and the reports that tell which could not be read.
_SHARES_UNCHECKED = (
    "could not be checked against the company's own reports in this build - do not state a change in "
    "the share count, a dividend per share of earlier years or an average yield")


def _dividends_block(soc: Any, kf: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    summary = _get(soc, "summary")
    per_share = _get(summary, "dividend_yield_basis") == "per_share"
    basis = _DIVIDENDS_BASIS.format(yields=_YIELDS_PER_SHARE if per_share else _YIELDS_ON_CASH)
    block: Dict[str, Any] = {"basis": basis, "currency": _currency_label(kf)}
    rows = (kf or {}).get("rows") if isinstance((kf or {}).get("rows"), dict) else {}
    key_row = rows.get("Dividends")
    if isinstance(key_row, str) and key_row.strip() and key_row.strip() not in _PLACEHOLDERS:
        # The Key Stats row is the profile's annual dividend at the LIVE price: the trading
        # currency, not the statements' (which `per_share_by_year` below is in).
        block["key_stats_dividends"] = (
            "pays no dividend" if key_row.strip() == "None"
            else (f"{_text(key_row, 40)} (annual dividend per share in {_trading_label(kf)}, "
                  "and its yield at the live price)"))
    degraded = _get(soc, "degraded") or []
    legs = [d for d in degraded if isinstance(d, str)] if isinstance(degraded, (list, tuple)) else []
    # `buyback_check` (the SEC check on FMP's buyback figure could not run) and `share_count_check`
    # (see `_SHARES_UNCHECKED`) say nothing about whether there is a dividend: only the OTHER
    # reasons make it unconfirmed.
    buyback_unchecked = "buyback_check" in legs
    shares_unchecked = "share_count_check" in legs
    dividend_legs = [d for d in legs if d not in ("buyback_check", "share_count_check")]
    info = _get(soc, "dividend_info")
    half = _six_month_cash_keys(soc)
    if _trailing_year_has_half_years(_get(soc, "data_points"), half):
        block["reporting_cadence"] = _HALF_YEAR_DIVIDENDS_NOTE.format(
            yields="buyback_yield_ttm, where shown, is" if per_share
            else "dividend_yield_ttm and buyback_yield_ttm, where shown, are")
    if info is None:
        block["dividend"] = (
            "could not be confirmed in this build" if dividend_legs
            else "Caydex's records show no current dividend")
    else:
        # Yields to 2 dp — the precision Key Stats prints (0.45%, never rounded to 0.5%). A
        # PAYER's 0.0 is the service's "nothing measured" (no trailing cash-flow quarter known),
        # never a real yield — omitted like a zero buyback yield below.
        dy = _pct(_get(summary, "dividend_yield"), signed=False, digits=2)
        if dy and _num(_get(summary, "dividend_yield")) != 0:
            block["dividend_yield_ttm"] = dy
        # 4 decimals, the precision the Signal of Confidence card prints ("$%.4f"), and "(none
        # paid)" from the NUMBER (final review 2026-10-09): a 2-decimal string turned a real
        # $0.004 dividend into "0.00 (none paid)" and NVDA's $0.0160 into "0.02".
        # 2026-12-22: per-share years in two currencies (a company that changed its reporting
        # currency) each name their own code; the block's one code would mislabel some.
        codes = _annual_dividend_codes(info)
        mixed = len(set(codes.values())) > 1
        dps = _dividend_per_share(_get(info, "dividend_per_share"))
        dps_year = _text(_get(info, "dividend_per_share_year"), 8)
        if dps:
            if mixed:
                dps = _with_code(dps, codes.get(dps_year or ""))
            block["latest_fiscal_year_dividend_per_share"] = (
                f"FY{dps_year}: {dps}" if dps_year else dps)
        years = []
        for label, point in _newest_first(_get(info, "annual_dividends"), label_field="year"):
            raw = _get(point, "per_share")
            value = _dividend_per_share(raw)
            if value is not None:
                if mixed:
                    value = _with_code(value, _dividend_code(point))
                years.append(f"{label}: {value}" + (" (none paid)" if _num(raw) == 0 else ""))
            if len(years) >= _DIVIDEND_YEARS:
                break
        if years and not shares_unchecked:
            block["per_share_by_year"] = years
        if mixed:
            block["per_share_currency"] = _PER_SHARE_MIXED_NOTE
        growth = _pct(_get(info, "dividend_growth_pct"))
        span = _num(_get(info, "dividend_growth_years"))
        if growth and span and span > 0 and not shares_unchecked:
            block["dividend_growth"] = f"{growth} over {int(span)} years"
        avg = _pct(_get(info, "five_year_avg_yield"), signed=False, digits=2)
        window = _window_text(_get(info, "avg_yield_window"))
        if avg and window and not shares_unchecked:
            block["average_yield"] = f"{avg} (average over {window})"
        ex_date = _iso_date(_get(info, "ex_dividend_date"))
        if ex_date:
            block["latest_ex_dividend_date"] = ex_date
        pay = _iso_date(_get(info, "payment_date"))
        if pay:
            block["latest_payment_date"] = pay
    by = _pct(_get(summary, "buyback_yield"), signed=False, digits=2)
    if buyback_unchecked:
        # FMP's unchecked figure can be employee tax withholding (INTC's "buybacks"): the
        # report refuses such a build, and chat must not state its yield either.
        block["buybacks"] = ("could not be checked against the company's filing in this "
                             "build - do not state a buyback figure, and never treat it as zero")
    elif by and _num(_get(summary, "buyback_yield")) != 0:
        block["buyback_yield_ttm"] = by
    if shares_unchecked:
        block["share_count_change"] = _SHARES_UNCHECKED
    elif _get(summary, "share_count_change_known") is True:
        scc = _pct(_get(summary, "share_count_change"))
        if scc:
            block["share_count_change"] = _share_count_text(
                scc, _get(soc, "data_points"), half)
    return block


_UNCLASSIFIED_SPLIT = ("{day}: the share basis changed by an amount that could not be identified "
                       "as a split (possibly a large reverse split or a spin-off) - never say "
                       "there were no splits")
_UNCLASSIFIED_ROWS = 3


def _splits_text(value: Any, status: str) -> Any:
    """The splits line. `value` is `_load_splits`' dict (a bare list is read as the named rows
    with no unclassified changes). "No stock split" is said ONLY when both reads are clean: no
    named split AND no unclassified share-basis change in the window."""
    if isinstance(value, dict):
        rows, unclassified = value.get("rows"), value.get("unclassified")
    else:
        rows, unclassified = value, []
    if (status != "ok" or rows is None or not isinstance(rows, list)
            or unclassified is None or not isinstance(unclassified, list)):
        return "could not be checked right now - do not say there were none"
    odd = [_UNCLASSIFIED_SPLIT.format(day=d) for d in
           (_iso_date(u) for u in unclassified[:_UNCLASSIFIED_ROWS]) if d]
    if not rows:
        return odd or f"no stock split since {_split_window_start()}"
    out = []
    for row in rows[:_SPLIT_ROWS]:
        day = _iso_date(_get(row, "date"))
        num, den = _num(_get(row, "numerator")), _num(_get(row, "denominator"))
        if not day or not num or not den or num <= 0 or den <= 0:
            continue
        if num >= den:
            out.append(f"{day}: {num:g}-for-{den:g} split")
        else:
            out.append(f"{day}: 1-for-{den / num:g} reverse split")
    if not out:
        return odd or "could not be read - do not say there were none"
    return out + odd


# ── Assembly ────────────────────────────────────────────────────────────────────

def _resolved_as(sym: str, kf: Optional[Dict[str, Any]]) -> str:
    name = _text((kf or {}).get("company_name"), 100)
    text = (f"{name} ({sym})" if name else sym) + ": the listed company"
    if detect_asset_class(sym, include_bare_coins=True) == "crypto":
        text += ", not the cryptocurrency of the same symbol"
    return text


def _currency_block(kf: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    statements = _statement_currency(kf)
    trading = (kf or {}).get("price_currency") if isinstance((kf or {}).get("price_currency"), str) else None
    block: Dict[str, Any] = {
        "statements": statements or "not confirmed",
        "trading": trading or "not confirmed",
    }
    if statements and trading and statements != trading:
        block["note"] = (f"The financial statements are reported in {statements} while the stock "
                         f"trades in {trading}: never convert between them - give each figure "
                         "in its own currency.")
    elif not statements:
        block["note"] = ("The statements' currency is not confirmed: say 'in the company's "
                         "reporting currency', never assume US dollars.")
    return block


def _sections_available() -> List[str]:
    from app.services._analyst_common import analyst_estimates_available

    licensed = analyst_estimates_available()
    return [s for s in FINANCIAL_SECTIONS if s != "estimates" or licensed]


def _block_wait() -> float:
    return float(_BLOCK_WAIT_SECONDS)


def _on_this_loop(task: "asyncio.Task") -> bool:
    """A running task this event loop can await — never one left behind by a closed loop."""
    try:
        return not task.done() and task.get_loop() is asyncio.get_running_loop()
    except RuntimeError:
        return False


def _start_source(name: str, sym: str) -> "asyncio.Task":
    """One source read as a task held in `_side_tasks` until it finishes; a failure is logged
    with its stack (never a silent loss), even when no answer waits for it any more. A read of
    the same (source, symbol) already running is JOINED, never started twice — two sections in
    one round each read the key facts, and a cold read is the full fundamentals fan-out."""
    key = (name, sym)
    running = _source_tasks.get(key)
    if running is not None and _on_this_loop(running):
        logger.info("chat tool %s: joining the in-flight %s read for %s", FINANCIALS_TOOL, name, sym)
        return running
    loader = globals()[f"_load_{name}"]
    started = time.monotonic()
    task = asyncio.ensure_future(loader(sym))
    _side_tasks.add(task)
    _source_tasks[key] = task

    def _done(t: "asyncio.Task") -> None:
        _side_tasks.discard(t)
        if _source_tasks.get(key) is t:
            _source_tasks.pop(key, None)
        if t.cancelled():
            return
        exc = t.exception()
        if exc is not None:
            logger.warning(
                "chat tool %s: %s read failed for %s after %.1fs: %s: %s", FINANCIALS_TOOL,
                name, sym, time.monotonic() - started, type(exc).__name__, exc,
                exc_info=(type(exc), exc, exc.__traceback__),
            )

    task.add_done_callback(_done)
    return task


async def _is_unknown_symbol(sym: str) -> bool:
    """True only when the price source ANSWERED that it has no such listing. Every section of a
    made-up ticker fails to load, which read as an outage (and refunded the turn)."""
    try:
        return not await price_source().get_quote_strict(sym)
    except Exception as e:  # noqa: BLE001 — an outage is not an answer
        logger.warning("chat tool %s: could not check whether %s is listed: %s", FINANCIALS_TOOL,
                       sym, type(e).__name__)
        return False


async def _gather_sources(sym: str, names: Tuple[str, ...]) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Run the named sources together; wait at most `_block_wait()` for them. Returns the
    loaded values and each source's status: "ok", "not_loaded" (still running — it keeps going
    and warms its cache) or "failed"."""
    tasks = {name: _start_source(name, sym) for name in names}
    await asyncio.wait(set(tasks.values()), timeout=max(0.0, _block_wait()))
    loaded: Dict[str, Any] = {}
    status: Dict[str, str] = {}
    for name, task in tasks.items():
        if not task.done():
            status[name] = "not_loaded"
            logger.info("chat tool %s: %s for %s still loading after %.1fs — named as not loaded",
                        FINANCIALS_TOOL, name, sym, _block_wait())
        elif task.cancelled() or task.exception() is not None:
            status[name] = "failed"
        else:
            status[name] = "ok"
            loaded[name] = task.result()
    return loaded, status


# (result key, source, builder) per section. A builder takes (value, key facts) and returns a
# block or None (nothing to show — answered).
def _plan(sec: str, period: Optional[FiscalPeriod] = None) -> List[Tuple[str, str, Any]]:
    if period is not None:
        # One fiscal period, read from the whole cached series (`_PERIOD_SECTIONS` only).
        growth = ("growth", "growth", lambda v, kf: _growth_period_block(v, kf, period))
        margins = ("margins", "margins", lambda v, kf: _margins_period_block(v, kf, period))
        return {"summary": [growth, margins], "growth": [growth], "margins": [margins]}[sec]
    summary_stats = lambda kf, _kf: _key_stats_block(kf, _SUMMARY_KEY_STATS)  # noqa: E731
    return {
        "summary": [
            ("key_stats", "key_facts", summary_stats),
            ("balance_sheet", "key_facts", lambda kf, _kf: _balance_block(kf)),
            ("growth", "growth", lambda v, kf: _growth_block(v, kf, 1, 1)),
            ("margins", "margins", lambda v, _kf: _margins_block(v, 1, 1)),
            ("earnings", "earnings", lambda v, kf: _earnings_block(v, kf, 1)),
            ("valuation", "valuation", lambda v, kf: _valuation_block(v, kf)),
        ],
        "growth": [("growth", "growth", lambda v, kf: _growth_block(v, kf, _ANNUAL_ROWS, _QUARTER_ROWS))],
        "margins": [("margins", "margins", lambda v, _kf: _margins_block(v, _ANNUAL_ROWS, _QUARTER_ROWS))],
        "health": [
            ("health", "health", lambda v, _kf: _health_block(v)),
            ("balance_sheet", "key_facts", lambda kf, _kf: _balance_block(kf)),
            ("cash_runway", "key_facts", lambda kf, _kf: _cash_runway_block(kf)),
        ],
        "earnings": [("earnings", "earnings", lambda v, kf: _earnings_block(v, kf, _EARNINGS_ROWS))],
        "estimates": [("estimates", "estimates", None)],     # licence-aware, below
        "valuation": [
            ("valuation", "valuation", lambda v, kf: _valuation_block(v, kf)),
            ("key_stats", "key_facts", lambda kf, _kf: _key_stats_block(kf, _VALUATION_KEY_STATS)),
        ],
        "segments": [("segments", "segments", lambda v, kf: _segments_block(v, kf))],
        "dividends": [("dividends", "dividends", lambda v, kf: _dividends_block(v, kf))],
    }[sec]


#: The fixed, vendor-free error of a build that failed outright (the exception stays in the log).
_BUILD_FAILED = "company financials could not be loaded right now"

# An ANSWERED absence (a complete build with nothing to show) — still never a zero, and never
# "the company has none": Caydex's data not carrying a figure is not the company lacking it.
_NOTHING_REPORTED = ("no figures reported in Caydex's data for this company - never treat that "
                     "as zero or as the company having none")


async def _build(sym: str, sec: str, period: Optional[FiscalPeriod] = None) -> Dict[str, Any]:
    """One section's result for `sym` (unfitted) — with `period` (only for `_PERIOD_SECTIONS`),
    that one fiscal period's rows. Never raises."""
    try:
        sources = _SECTION_SOURCES[sec] if period is None else _PERIOD_SOURCES[sec]
        loaded, status = await _gather_sources(sym, sources)
        kf = loaded.get("key_facts") if isinstance(loaded.get("key_facts"), dict) else None
        if kf is not None and kf.get("is_fund") is True:
            # Answered, not an outage: a fund has holdings, not company statements.
            return {
                "ticker": sym,
                "resolved_as": _resolved_as(sym, kf).replace("the listed company", "a fund"),
                "error": "a fund has no company financial statements",
                "note": ("This symbol is a fund, not a company: describe it from the fund's own "
                         "profile data if you have it, never from company financial statements."),
            }
        result: Dict[str, Any] = {
            "ticker": sym,
            "resolved_as": _resolved_as(sym, kf),
            "section": sec,
            "sections_available": _sections_available(),
            "today": f"{_today_et().isoformat()} (US Eastern)",
            "currency": _currency_block(kf),
        }
        if period is not None:
            result["period"] = (f"{period.label}: the company's own fiscal "
                                + ("quarter" if period.quarter else "year"))
            result["fiscal_calendar"] = _fiscal_calendar(kf, period)
        unavailable: List[str] = []
        shown = 0
        upstream_missing = 0
        for key, source, builder in _plan(sec, period):
            state = status.get(source)
            if state != "ok":
                unavailable.append(f"{key}: {_NOT_LOADED if state == 'not_loaded' else _FAILED}")
                upstream_missing += 1
                continue
            value = loaded.get(source)
            try:
                if source == "estimates":
                    if value is _UNLICENSED:
                        unavailable.append("estimates: analysts' estimates are not available in "
                                           "Caydex's data")
                        continue
                    block = (_estimates_block(value, kf)
                             if isinstance(value, dict) and value.get("available") else None)
                    if block is None:
                        # Neutral: an analysis build whose estimates leg failed is cached
                        # with an empty list, indistinguishable from "no coverage".
                        unavailable.append("estimates: none in Caydex's data right now - never "
                                           "treat that as zero or as no analyst coverage")
                        continue
                else:
                    block = builder(value, kf)
            except _Incomplete as e:
                logger.info("chat tool %s: %s block for %s came back empty from a partial build "
                            "(%s)", FINANCIALS_TOOL, key, sym, e)
                unavailable.append(f"{key}: did not load in this build - never treat it as "
                                   "zero or none")
                upstream_missing += 1
                continue
            except Exception as e:  # noqa: BLE001 — one malformed payload degrades one block
                logger.warning("chat tool %s: %s block for %s could not be read: %s: %s",
                               FINANCIALS_TOOL, key, sym, type(e).__name__, e, exc_info=True)
                unavailable.append(f"{key}: could not be read - never treat it as zero or none")
                upstream_missing += 1
                continue
            if block is None:
                unavailable.append(f"{key}: {_NOTHING_REPORTED}")
                continue
            result[key] = block
            shown += 1
        if sec == "dividends" and isinstance(result.get("dividends"), dict):
            try:
                coverage = _cash_coverage(loaded.get("dividends"), loaded.get("growth"), kf)
            except Exception as e:  # noqa: BLE001 — one figure never costs the section
                logger.warning("chat tool %s: dividend cash coverage for %s could not be read: "
                               "%s: %s", FINANCIALS_TOOL, sym, type(e).__name__, e, exc_info=True)
                coverage = None
            if coverage is not None:
                result["dividends"]["cash_coverage"] = coverage
                if "status" in coverage:
                    logger.info("chat tool %s: dividend cash coverage for %s %s", FINANCIALS_TOOL,
                                sym, coverage["status"])
        if sec == "dividends":
            result["splits"] = _splits_text(loaded.get("splits"), status.get("splits", "failed"))
        if period is not None and period.quarter and any(
                isinstance(result.get(k), dict) and "reporting_cadence" in result[k]
                for k in ("growth", "margins")):
            result["period"] = f"{period.label}: a six-month period, not a fiscal quarter"
        if any(isinstance(result.get(k), dict) and "history" in result[k]
               for k in ("growth", "margins")):
            result["older_periods"] = _HISTORY_NOTE if period is None else _HISTORY_NOTE_PERIOD
        if unavailable:
            result["unavailable"] = unavailable
        result["how_to_read"] = _HOW_TO_READ
        if shown == 0 and upstream_missing:
            # Nothing usable reached the model: the doors' refund gate counts this as a failed tool.
            if await _is_unknown_symbol(sym):
                return {"ticker": sym, "section": sec, "error": "no listed company found under this ticker",
                        "note": "Say Caydex has no listed company under this ticker and ask the "
                                "user to check it; never say its data failed to load."}
            result["error"] = _BUILD_FAILED
            result["upstream"] = True
            result["note"] = "Say the figures could not be loaded right now; never say there are none."
        not_ok = {k: v for k, v in status.items() if v != "ok"}
        if not_ok:
            logger.info("chat tool %s: %s/%s served with %s", FINANCIALS_TOOL, sym, sec,
                        ", ".join(f"{k}={v}" for k, v in sorted(not_ok.items())))
        return result
    except Exception as e:  # noqa: BLE001 — a tool failure is data for the model
        from app.log_redaction import redact_secrets

        # The exception's class and text go to the LOG only: a class name carries a vendor
        # ("FMPRateLimitException") into model-facing text (final review 2026-10-09).
        logger.warning("chat tool %s failed for %s/%s%s: %s: %s", FINANCIALS_TOOL, sym, sec,
                       f" {period.label}" if period is not None else "",
                       type(e).__name__, redact_secrets(str(e))[:300], exc_info=True)
        return {"ticker": sym, "section": sec, "upstream": True,
                "error": _BUILD_FAILED,
                "note": "Company financials could not be loaded right now; never say there are none."}


def _inflight_build(sym: str, sec: str, period: Optional[FiscalPeriod] = None) -> "asyncio.Task":
    """The running build for (sym, sec[, period]), or a new one. A caller that goes away (a
    cancelled turn, the handler ceiling) never cancels it — it finishes and warms every cache it
    touched. A period build is keyed apart ("growth@Q3 FY2019"); it shares the SOURCE reads."""
    key = (sym, sec if period is None else f"{sec}@{period.label}")
    task = _inflight.get(key)
    if task is not None and _on_this_loop(task):
        logger.info("chat tool %s: joining the in-flight %s/%s build", FINANCIALS_TOOL, *key)
        return task
    task = asyncio.ensure_future(_build(sym, sec, period))
    _inflight[key] = task

    def _clear(t: "asyncio.Task", key: Tuple[str, str] = key) -> None:
        if _inflight.get(key) is t:
            _inflight.pop(key, None)

    task.add_done_callback(_clear)
    return task


# ── Size ────────────────────────────────────────────────────────────────────────

# List keys that may be shortened, cheapest first, each down to `keep` entries. Every list here
# is ordered newest (or nearest) first, so the entry dropped is the oldest (or farthest).
_TRIM = (
    ("quarterly", 0, 1), ("annual", 1, 1), ("eps", 2, 1), ("revenue", 2, 1), ("upcoming", 2, 1),
    ("per_share_by_year", 2, 1), ("periods", 2, 1), ("segments", 2, 3), ("splits", 3, 1),
    ("not_available", 3, 0), ("multiples", 4, 2), ("ratios", 4, 2),
)
_TRIM_RANK = {key: (rank, keep) for key, rank, keep in _TRIM}
# Whole blocks, least needed first — each dropped one is NAMED under `not_shown`.
_DROP_ORDER = ("balance_sheet", "cash_runway", "margins", "valuation", "earnings", "growth", "key_stats",
               "health", "estimates", "segments", "dividends", "splits", "unavailable")


def _size(result: Dict[str, Any]) -> int:
    return len(json.dumps(result, default=str))


def _trimmable_lists(node: Any, out: List[Tuple[int, int, list]]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, list) and key in _TRIM_RANK:
                rank, keep = _TRIM_RANK[key]
                out.append((rank, keep, value))
            elif isinstance(value, (dict, list)):
                _trimmable_lists(value, out)
    elif isinstance(node, list):
        for value in node:
            _trimmable_lists(value, out)


def _fit(result: Dict[str, Any], budget: int) -> Dict[str, Any]:
    """Shrink to `budget` characters of JSON: the oldest periods go first (quarterly before
    annual, then the other lists), then whole blocks by name, least needed first; anything cut
    stamps `shortened`. The result ALWAYS fits."""
    if _size(result) <= budget:
        return result
    lists: List[Tuple[int, int, list]] = []
    _trimmable_lists(result, lists)
    while _size(result) > budget:
        candidates = [(rank, -len(lst), i) for i, (rank, keep, lst) in enumerate(lists)
                      if len(lst) > keep]
        if not candidates:
            break
        _rank, _neg, i = min(candidates)
        lists[i][2].pop()
        result["shortened"] = _SHORTENED
    dropped: List[str] = []
    for key in _DROP_ORDER:
        if _size(result) <= budget:
            break
        if key in result:
            result.pop(key)
            dropped.append(key)
            result["not_shown"] = dropped
            result["shortened"] = _SHORTENED
    if _size(result) > budget:
        # Last resort: the envelope alone.
        keep = {k: result[k] for k in ("ticker", "resolved_as", "section", "period", "today",
                                       "error", "upstream", "note", "section_note", "period_note")
                if k in result}
        keep["shortened"] = _SHORTENED
        result.clear()
        result.update(keep)
    return result


def _budget() -> int:
    from app.config import settings

    try:
        cap = int(settings.GEMINI_TOOL_RESULT_MAX_CHARS or 8000)
    except (TypeError, ValueError):
        cap = 8000
    return max(2000, cap - _BUDGET_MARGIN - _NOTE_RESERVE)


# ── Entry point ─────────────────────────────────────────────────────────────────

# A US share class typed with a dot ("BRK.B", "BF.B") — the screens' and the data's spelling is
# the dash form. ONLY a one-letter A/B/C class on an all-letter base: every other dotted suffix
# is an exchange ("SHOP.TO", "VOD.L", "7203.T", "MC.PA" — the licence covers global listings)
# and is kept as typed, or every source would be asked for a symbol that does not exist.
_US_CLASS_DOT_RE = re.compile(r"^([A-Z]{1,6})\.([ABC])$")


def equity_symbol(sym: str) -> str:
    m = _US_CLASS_DOT_RE.match(sym)
    return f"{m.group(1)}-{m.group(2)}" if m else sym


def _refusal(ticker: Any) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """(symbol, None) for a symbol this tool covers, else (None, the answered refusal)."""
    sym = sanitize_symbol(ticker) if isinstance(ticker, str) else None
    if sym is None:
        return None, {"error": "invalid or missing ticker"}
    sym = equity_symbol(sym)
    if detect_asset_class(sym) != "stock":
        # Answered, not an outage: an index, a commodity or a coin has no company statements.
        return None, {"ticker": sym,
                      "error": "company financials exist only for a listed company's stock",
                      "note": ("This symbol is not a listed company: describe it from its own "
                               "profile or market data if you have it, never from company "
                               "financial statements.")}
    return sym, None


async def fetch_company_financials(ticker: Any, section: Any = "summary",
                                   period: Any = None) -> Dict[str, Any]:
    """`section` of `ticker`'s reported figures (see the module docstring). `section` is
    normalised (`chat_tools.normalize_section`): an unknown value serves the summary with a
    fixed note, never an echo. `period` (`chat_tools.normalize_period`: a `FiscalPeriod`, or the
    model's raw text) picks one fiscal year or quarter in the summary, growth and margins
    sections; an unreadable one serves the latest periods with a fixed note, and on any other
    section the section is served as usual with a fixed note. Never raises; every caller gets
    its own copy of the result."""
    try:
        sym, refusal = _refusal(ticker)
        if refusal is not None:
            return refusal
        sec, note = normalize_section(section)
        per, period_note = normalize_period(period)
        if per is not None and sec not in _PERIOD_SECTIONS:
            per, period_note = None, _PERIOD_ELSEWHERE
        result = copy.deepcopy(await asyncio.shield(_inflight_build(sym, sec, per)))
        if note:
            result["section_note"] = note
        if period_note:
            result["period_note"] = period_note
        return _fit(result, _budget())
    except Exception as e:  # noqa: BLE001 — never raises (CancelledError is not an Exception)
        from app.log_redaction import redact_secrets

        # Log only: never the exception's class or text in the model-facing result.
        logger.warning("chat tool %s failed: %s: %s", FINANCIALS_TOOL, type(e).__name__,
                       redact_secrets(str(e))[:300], exc_info=True)
        return {"upstream": True, "error": _BUILD_FAILED,
                "note": "Company financials could not be loaded right now; never say there are none."}
