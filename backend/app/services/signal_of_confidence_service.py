"""
Signal of Confidence service — fetches cash flow, income, key metrics, and
price history from FMP, computes per-quarter shareholder yield data
(dividends, buybacks, shares outstanding), and returns a response matching
the iOS SignalOfConfidenceSectionData struct.

Uses a two-tier cache-aside pattern:
  Tier 1 — in-memory dict (5-minute TTL)
  Tier 2 — Supabase ``signal_of_confidence_cache`` table (24-hour TTL + earnings-aware)

Matches the iOS SignalOfConfidenceSectionData struct.
"""

import asyncio
import math
import logging
import re
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from app.services._buyback_verification import (
    SEC_BUYBACK_TAGS,
    SecBuybackFacts,
    buyback_overrides,
)
from app.services._earnings_common import (
    CALENDAR_UNKNOWN,
    EarningsStamp,
    next_earnings_stamp,
    stamp_is_persistable,
)
from app.database import get_supabase
from app.services._stale_while_revalidate import (
    KIND_PRICED,
    CachedRow,
    StaleWhileRevalidate,
    SwrPolicy,
    Tier2Probe,
    iso_utc,
    note_probe,
    read_cache_row_sync,
    with_build_time,
)
from app.integrations.sec_edgar import (
    SECConfigException,
    SECException,
    normalize_cik,
    user_agent_configured,
)
from app.services.sec_concept_service import get_sec_concept_service
from app.utils.currency import currency_code
from app.utils.depositary_shares import RATIO_CHANGES, history_on_ratio_of_today
from app.utils.inflight import fail_shared_future
from app.integrations.fmp import FMPNotEntitledException, get_fmp_client
from app.utils.market_cap_currency import (
    currencies_differ,
    statement_currencies,
    statement_currency_rate,
    trading_currency,
)
from app.utils.period_labels import annual_fiscal_year, quarterly_period_label
from app.utils.share_classes import WholeCount, as_sent, iso_day, newest_statement, symbol_key
from app.schemas.signal_of_confidence import (
    AnnualDividendSchema,
    DividendInfoSchema,
    SignalOfConfidenceDataPointSchema,
    SignalOfConfidenceResponse,
    SignalOfConfidenceSummarySchema,
)
from app.services.asset_class import profile_is_fund
from app.services.company_shares_service import get_company_shares_service
from app.services.corporate_actions_service import (
    AdjustmentEvent,
    corporate_actions_source,
    window_for_range,
)
from app.services.per_share_dividend_yield import PerShareYields, per_share_yields
from app.services.price_service import price_source

logger = logging.getLogger(__name__)

#: Bumped whenever `SignalOfConfidenceResponse` gains a field OR the way a stored value
#: is computed changes. `_check_supabase_cache` refuses any row that does not carry the
#: current value, so a formula fix reaches users on the next read instead of 24h later.
#:
#: 1 → pre-versioning rows (no key at all; they never match, which is the intent).
#: 2 → adds `dividend_info.annual_dividends` / `dividend_per_share*`, and corrects the
#:     `status` denominator to compare T12M against the 5-year average on the SAME
#:     point-in-time basis (JNJ was reported "Low").
#: 3 → the comparison baseline EXCLUDES its own numerator (it was self-referential, so a
#:     40% dividend cut still read "Fair"), `_ABOUT_AVERAGE` sends a payer yielding its own
#:     history to Fair rather than green, and `dividend_growth_pct` drops a partial first
#:     paying year (GOOGL read +38.3% for a 0.20 -> 0.21 quarterly raise).
#: 4 → dividend bars require the cash-flow OUTFLOW sign, use the preferred-inclusive
#:     `netDividendsPaid` only for a known payer, and are ZEROED when the per-share
#:     record (`ratios.dividendPerShare` + profile `lastDividend`) says the company pays
#:     no common dividend. PLUG — never a common payer, diluting 946M → 1.39B shares —
#:     charted a 1.75% annualised yield in Q2'26 from a mis-tagged `commonDividendsPaid`
#:     of -$16.5M (TestFlight, build 1.0 (8)). The card was already gated; the bars were
#:     not, so one screen said "no dividend" and "1.75%" at once.
#: 5 → the payer verdict is CURRENT, not historical: the most recent fiscal year's
#:     `dividendPerShare` (or the profile's TTM `lastDividend`) decides, so a company that
#:     STOPPED paying is treated like one that never started. INTC paid through FY2024
#:     and suspended in Q3 2024; "any year in the window" still called it a payer and let a
#:     −14.3B Q2'26 cash-flow line FMP tags `commonDividendsPaid` chart as an 8.79%
#:     dividend with status "Very High" beside "Dividend / Share (FY2025) $0.00". The bars
#:     are now zeroed; the card keeps the history (−100% over 5y) because the suspension
#:     is the story.
#: 6 → the bar gate is PER FISCAL YEAR (`dividend_by_year`): a quarter in a year whose
#:     per-share record is positive keeps its real bar, so INTC's last FY2024 dividend
#:     still charts and the 5-year average is a number, not "—". Bumped past 5 because
#:     rows stamped 5 were written (locally, into the shared cache table) by the
#:     intermediate build that zeroed every quarter.
#: 7 → (2026-09-30 Financials deep check) per-quarter yields are TRAILING-12-MONTH, not the
#:     quarter x4 (KO's unchanged dividend charted 0.12% → 5.85%); the dividend verdict
#:     compares the newest TTM point with TTM points at least four quarters older; the
#:     per-fiscal-year dividend map is keyed by `fiscalYear` (HD-style FYs read the
#:     neighbouring year); duplicate income/cash-flow rows are collapsed; a quarter with
#:     no market cap or no cash-flow row degrades the build instead of charting 0%; and
#:     the payload gains `share_count_change_known`, `avg_yield_window` and `degraded`.
#: 8 → (2026-09-30 round 2) x4-fallback points (no four consecutive cash-flow quarters)
#:     leave the dividend verdict's baseline and a fallback NEWEST point refuses the
#:     relative verdict — an annual payer's x4 bars read "Very High" for a flat dividend;
#:     the no-current-cap summary no longer reads one x4 quarter as the T12M; a newest
#:     quarter with no cash-flow row is trimmed instead of shipped as $0.
#: 9 → (2026-09-30 round 3) the trimmed newest edge is BOUNDED: more than
#:     `_MAX_CF_LAG_QUARTERS` trimmed, or a kept series ending more than
#:     `_CF_STALE_MAX_DAYS` before the newest income quarter, is a stale feed and marks the
#:     build `cash_flow` (blocking), not the ignorable `cash_flow_row`; a statement that
#:     answered but matched no displayed quarter is `cash_flow_statement_missing`
#:     (`cash_flow` stays for a leg that raised or answered a non-list).
#: 10 → (2026-10-01) bumped for:
#:     - P20: the earnings calendar is fetched with raise_errors=True and a failed fetch is
#:       never persisted, so a NULL `next_earnings_date` now means "no pending
#:       announcement"; an older row's NULL may be a swallowed calendar 429 (no report-day
#:       bound for up to 24h).
#:     - P19: each data point carries `cash_flow_reported`; a quarter with no cash-flow row
#:       (an interior or leading-edge vendor gap) ships False with 0.0 placeholders and no
#:       longer sets `cash_flow_row` (which now names only the trimmed newest edge), so the
#:       build persists. A v9 row would decode the flag as True and show its $0 as reported.
#:     - P19 fix pass: a summary with fewer than four known quarters in its window (an
#:       interior gap, a late-starting cash-flow history, a company listed under a year) is
#:       annualised (sum x 4/N) instead of read as a year — a v9 row of a young company
#:       persisted 3.0% "High" for a 4.0% "Very High" repurchaser, and v10 refuses it.
#: 11 → (2026-10-05, TestFlight 1.0 (11), CRWV) bumped for:
#:     - the per-share dividend record is COMMON-only: `ratios.dividendPerShare` is FMP's
#:       `netDividendsPaid / weightedAverageShsOut` — common PLUS preferred — so it is scaled
#:       by the common share of that fiscal year's dividend cash on the ANNUAL cash-flow
#:       statement (`_common_dividend_ratios`). CRWV has never paid a common dividend; its
#:       pre-IPO Series C preferred dividends ($57.7M FY2024, $29M FY2025) read as a payer
#:       record of $0.1428 / $0.0667 per share, so a $2.59M preferred payment FMP mis-tagged
#:       `commonDividendsPaid` in the Q2 2025 quarterly row charted as a lone "$3M"
#:       dividend bar and the card showed a dividend history. WFC / MET's DPS were also
#:       overstated by their preferred dividends (WFC FY2025 2.0396 → 1.7093, declared 1.70).
#:     - a one-quarter spike or dip in `weightedAverageShsOut` that contradicts both
#:       neighbouring quarters (FMP copies the ANNUAL weighted average into some fiscal-Q4
#:       rows: CRWV Q4 2025 read 435M between 498M and 527M while its own EPS implies ~508M)
#:       ships as `shares_outstanding: null` instead of a fake 13% buyback-like drop.
#:     - each data point carries `market_cap` (USD millions, the yields' denominator) so
#:       the Capital ($) view can keep an immaterial amount from filling the chart.
#: 12 → (2026-10-07, adversarial review of 11, which never deployed — bumped anyway, the v6
#:     precedent: a local server on the shared cache table may have stamped 11):
#:     - a quarter whose own EPS agrees with its count is never refused as a glitch (a real
#:       issuance / tender quarter beside FMP's annual copy was nulled);
#:     - the NEWEST fiscal-Q4 row is judged too, on its own EPS's word (the annual copy sits
#:       there from each 10-K to the next 10-Q);
#:     - a REFUSED newest displayed quarter never ships a null count (build 1.0 (10) prints
#:       a bold "0.00M"): it ships its EPS-implied count, or stays as FMP sent it;
#:     - an EMPTY annual cash-flow answer against a paying record is a failed leg
#:       (`annual_cash_flow`, not persisted).
#: 13 → (2026-10-08, final review; 12 never deployed — bumped for the same reason): the
#:     newest fiscal-Q4 row is refused only on the annual copy's SIGNATURE (its count IS the
#:     FY annual weighted average the annual statements imply) and replaced by its
#:     like-for-like EPS count — v12 judged it on raw net income / EPS, which preferred
#:     dividends and cent rounding bias, and replaced REAL 5-12% moves (a -7% tender read
#:     "Diluting"); and a newest count FMP sent as 0 / null / missing ships its
#:     like-for-like EPS count instead of null where one is sound (build 1.0 (10) printed
#:     "0.00M"). Values change; the shape does not.
#: 14 → (2026-10-08, round-5 review; 13 never deployed — bumped for the same reason):
#:     - the newest fiscal-Q4 refusal needs the reported count to have MOVED > 5% off the
#:       quarter before: a flat or slow count IS its year's annual average, and v13 replaced
#:       it with a noisy like-for-like figure (a flat 3% repurchaser read "Diluting");
#:     - an EPS estimate on the newest point is display only: the summary's share-count
#:       change and buyback verdict measure reported counts (a v13 row may carry a verdict
#:       an estimate moved);
#:     - a failed annual cash-flow leg with a fiscal-Q4 newest quarter is `annual_cash_flow`
#:       (memory only) — a v13 row may hold FMP's uncorrected copy from such a build.
#:     Values change; the shape does not.
#:     Round 6 (same day) needed NO bump: it changes only WHICH builds are persisted (a
#:     failed annual leg degrades only a newest fiscal-Q4 count the annual figure can change;
#:     a failed RATIOS leg counts there too) — never a value a given input produces.
#:     Round 7 likewise: a ratios answer that is not a list is `annual_ratios`, like a raise,
#:     so such a build is no longer stored; what any build holds is unchanged. Round 8 the
#:     same for a `[]` ratios answer beside a common dividend in the annual cash flow.
#: 15 → (2026-10-22) buybacks are checked against the company's SEC filing
#:     (`_buyback_verification`): FMP's `commonStockRepurchased` carried employee tax
#:     withholding or preferred redemptions in 11 of 120 surveyed quarters (INTC's $181M /
#:     $617M "buybacks" are RSU withholdings; Intel repurchased nothing). A v14 row may
#:     chart them. Values change; the shape does not.
#: 16 → (2026-12-20) the market cap the yields divide by is in the STATEMENTS' currency
#:     (`app.utils.market_cap_currency`): a v15 row of a non-USD filer divided local-currency
#:     cash by a US-dollar cap (TSM read a 22% dividend yield for 0.8%). Where no safe rate
#:     exists the summary carries `yields_known: false`. A filer that changed its reporting
#:     currency keeps only the quarters since the change (`_newest_currency_run`).
#: 17 → (2026-12-20) a half-year filer (RIO, BHP: Q2 / Q4 rows six months apart) gets a real
#:     trailing year, its last two halves: a v16 row summed the last FOUR rows (24 months)
#:     and annualised each six-month row x4, so every yield, the average and the verdicts
#:     read about 2x too high. `avg_yield_window` is then in years ("4Y").
#: 18 → (2026-12-20) the year's annual cash flow decides which rows cover six months, and each
#:     such point says so (`covers_six_months`). A v17 row could read a switched filer's halves
#:     as quarters (2x) or a growing quarterly filer with two missing quarters as halves.
#: 19: the first half of a filer that has just left quarterly reports is read as six months before
#:     its annual statement exists (`_opens_after_last_close`); a v18 row may hold it x4.
#: 20 → (2026-12-21, Financials deep check) the response says what currency its amounts are
#:     in (`reporting_currency`, `dividend_info.per_share_currency`) — a v19 row of TSM drew
#:     TWD 130B as "$130B"; yields that were never measured (no displayed quarter with cash,
#:     or a market-cap outage on the newest measured quarter) are `yields_known: false`, not
#:     0.0% "Low"; a failed profile no longer lets a foreign filer's cash divide a dollar cap;
#:     the buyback verdict is graded on the share change as printed (+0.04% read "Diluting
#:     (Mild)" beside "0.0%"); each point says when its share count is an estimate
#:     (`shares_estimated`) and the summary names the change's window
#:     (`share_count_change_from` / `_to`).
#: 21 → (2026-12-22) the response says when its amounts are in two currencies
#:     (`currency_mixed`: a filer under four quarters past a change of reporting currency).
#:     A v20 row left `reporting_currency` None for "mixed" and for "no code" alike, so the
#:     Financials tab printed "$" and the report took the revenue engine's (older) code for
#:     the newest bars; every surface now prints those amounts with no currency symbol.
#:     Same release: each annual dividend names its own `currency`, and `dividend_growth_pct`
#:     is measured within the newest currency's years (a v20 row compared TWD with USD).
#: 22 → (2026-12-25) a newest share count that collapsed while its own EPS did not is refused
#:     (now `_collapse_like`): a v21 row of BNS or TD shows shares down 30% and 33%. The count
#:     put in its place reads income after preferred dividends, as EPS does.
#: 23 → (2026-12-25) the same wrong share counts reached three more places in a v22 row: a year's
#:     dividend per share (BNS 2026 read 6.66 for 4.77, `_dividends_on_sound_counts`), the yield
#:     bars of every quarter FMP's market-cap history struck on one (1.4x too high for five
#:     Canadian banks, `_recounted_market_caps`), and a second broken quarter in a row, which
#:     would have shown the 30% fall again. Values change; the shape does not.
#: 24 → (2026-12-25, owner) every dividend yield on the card (headline, bars, average, status) is
#:     counted per share where the payments can be checked (`per_share_dividend_yield`), and the
#:     summary says so (`dividend_yield_basis`). A v23 row holds cash yields: four quarters can
#:     hold three or five payments (TD read 2.37% for 2.85%, KO 2.78% for 2.26%).
#: 26 → (2026-12-25; 25 belongs to another change under way) today's market cap counts every share
#:     class (`company_shares_service`): a v24 row of a two-class company could divide its trailing
#:     year of buybacks, and of dividends where they are counted in cash, by one class alone
#:     (yields up to 13% too high).
#: 27 → (2027-01-01) every quarter and year of a foreign company counts the same share
#:     (`_on_us_shares`): a v26 row of Sumitomo Mitsui shows 61% more shares and "Diluting" for 4%
#:     fewer, five market caps 40% too low, and a dividend growth of 38% for 129%.
_PAYLOAD_VERSION = 27

#: A verdict whose yield is unknown (`yields_known` False). Not "Low": that is a reading.
_VERDICT_UNKNOWN = "N/A"

#: The per-share record (`ratios.dividendPerShare`) is scaled by the common share of the
#: year's dividend cash only when that share is below this — common == net (no preferred
#: line) is the norm, and a ratio a hair under 1.0 from vendor rounding must not move a
#: payer's figure.
_COMMON_SHARE_UNCHANGED = 0.995
#: What the card reads per share, of a quarter and of a year.
_PER_SHARE_FIGURES = (
    "eps", "dividendPerShare", "operatingCashFlowPerShare", "netIncomePerShare")
#: On a row `_on_us_shares` put right, the count FMP sent: its market cap of that day stands on it too.
_COUNT_AS_SENT = "weightedAverageShsOutAsSent"
#: The common/preferred split is read only from a row whose two lines add up to its
#: `netDividendsPaid` — within 1% (or $1,000 of rounding), measured against the live rows
#: (WFC, MET, CRWV exact; ET FY2023 off by $3M of $4.2B).
_COMMON_SPLIT_TOLERANCE = 0.01
_COMMON_SPLIT_SLACK_USD = 1_000.0

#: A quarter's weighted-average share count that lies outside the range of BOTH adjacent
#: quarters by more than this fraction is a one-quarter vendor artifact, not a share count
#: (`_share_count_glitches`). Weighted averages are smooth; a real issuance or buyback moves
#: the count and it STAYS moved (a step), it does not snap back the next quarter (a V).
#: The tighter bound applies when the row's own EPS confirms it (net income / EPS lands
#: between the neighbours); without that confirmation only a gross V is refused.
_SHARES_GLITCH_CONFIRMED = 0.05
_SHARES_GLITCH_UNCONFIRMED = 0.10
#: |EPS| below this is too coarse after FMP's two-decimal rounding to imply a count (±10%
#: at 0.05), so it never confirms.
_SHARES_EPS_MIN = 0.05
#: How far outside the neighbours' range the EPS-implied count may land and still confirm
#: (EPS rounding plus the net income attributable to preferred / minority holders).
_SHARES_EPS_SLACK = 0.02
#: The newest fiscal-Q4 row is refused only when its count IS the fiscal year's annual
#: weighted average — FMP's copy — to within this fraction of the average the annual
#: statements already fetched imply (`_annual_share_counts`). FMP copies it exactly; the
#: derived average carries FMP's per-share rounding (live 2026-10-08: CRWV / AAPL exact,
#: WFC FY2025 0.05% off), so the margin is 4x that. Never alone: a flat count IS its annual
#: average too, so the count must also have moved off the quarter before
#: (`_share_count_glitches`).
_ANNUAL_COPY_TOLERANCE = 0.002
#: An EPS-implied count may STAND IN for a share count (the newest quarter only) only from
#: rows whose |EPS| is at least this: cent rounding then moves it by at most 5%
#: (0.005 / 0.10) — at 0.06 it was 5.7%, enough on its own to replace a real +6% move.
_SHARES_EPS_ESTIMATE_MIN = 0.10
#: A count this far under the last sound one is a broken row when its own EPS still puts it
#: within `_SHARES_GLITCH_CONFIRMED` of that one: FMP multiplied the October 2026 counts of Bank of
#: Nova Scotia and Toronto-Dominion by the CAD to USD rate (1,223M to 870M; EPS 1,207M), charted as a
#: 30% fall. Of 21,376 quarters (322 companies, from 2005) five fell so and none was a
#: buyback. Falls only: all fourteen rises of that kind were still there a quarter later.
_SHARES_COLLAPSE = 0.15
#: A SOUND count: the row's own EPS puts it within this fraction of the reported one. Without this
#: an inflated count becomes the reference, and the right ones after it read as a collapse.
_SHARES_SOUND_SLACK = 0.10
#: …and only when it lands within this fraction of the quarter it is anchored on.
_SHARES_ESTIMATE_BAND = 0.10
#: The anchor for a missing newest count may sit at most two quarters back.
_SHARES_ANCHOR_MAX_DAYS = 250

#: How many newest quarters the cash-flow statement may LAG the income statement by
#: before the trim stops being "the row has not landed yet" (round-2 R47) and becomes a
#: stale feed (round-3 P9): one filing. Two or more trimmed quarters rewound the series
#: and its T12M by years while reading only as the ignorable `cash_flow_row`.
_MAX_CF_LAG_QUARTERS = 1
#: …and the newest KEPT quarter may end at most this many days before the newest income
#: quarter (one ~91-day quarter of lag plus a 16-week fiscal quarter and slack). A gap in
#: the income history itself can stretch a single trimmed quarter past it.
_CF_STALE_MAX_DAYS = 200

#: A build that `degraded` names is never persisted; it lives this long in memory — long
#: enough to absorb a retry storm, short enough that the next refresh rebuilds it.
_DEGRADED_CACHE_TTL = 60

# ── Fund-shaped empty builds (2026-10-01) ─────────────────────────────────────────
# A fund (VB, SPY …) that reaches this card has no income or cash-flow statement: FMP
# answers both with a genuine 200 []. The build then has no data points, which the getter
# refuses as a possible outage (a 429 on the income leg looks the same once coerced) — so
# every view of a fund rebuilt it from FMP every 60 s. The ONE extra shape the cache admits
# is that empty build, and only when a POSITIVE fund flag on the FMP profile fetched in the
# SAME build says so (`asset_class.profile_is_fund`), both statement legs answered exactly
# `[]` (checked on the RAW answers, before `_as_list` turns an error dict into []), and no
# leg is degraded — never inferred from the empty answer itself. The row carries
# `security_kind: "fund"`; the reader admits an empty-build row only with that marker. The
# response is unchanged: iOS still sees `data_points == []`, `degraded == []`.
# No payload_version bump: no existing row carries the marker, and an older reader serves a
# marked row exactly as it serves the live build today.
# `SignalOfConfidenceResponse.degraded` ("non-empty means never written") stays true because
# this row's `degraded` is []; SYSTEM_DESIGN_GUIDELINES "A partial build is served, never
# stored" must still name this empty build (tests/test_fund_shape_caching_soc_hc.py).
_SECURITY_KIND_KEY = "security_kind"
_SECURITY_KIND_FUND = "fund"


def _is_empty_build(resp: Any) -> bool:
    """True for the shape EVERY build with no data points has: no points, and
    `_build_summary`'s empty branch, which always says the share count was not measured
    (``share_count_change_known=False``). The getter never persists that shape unless the
    build is fund-shaped, so the reader refuses it without the fund marker."""
    summary = getattr(resp, "summary", None)
    return (
        not getattr(resp, "data_points", None)
        and getattr(summary, "share_count_change_known", True) is False
    )


@dataclass
class _SocBuild:
    """`_build_signal_of_confidence_full`'s answer. ``fund_shape`` is True only for a
    fund's empty build (see the block above): the raw profile positively says fund, the
    raw quarterly income and cash-flow answers were both exactly ``[]``, the raw annual
    ratios answer was a list, no data point survived and nothing is degraded."""

    response: SignalOfConfidenceResponse
    next_earnings: EarningsStamp
    degraded: List[str]
    fund_shape: bool = False

#: Four cash-flow rows make a trailing twelve months only when they are CONSECUTIVE
#: quarters. Each step between period ends must be a real quarter: at least 8 weeks (a
#: shorter one is a fiscal-year-change stub) and at most 18 — not the nominal ~100 days,
#: because 16-week quarters exist (Costco's fiscal Q4 and Kroger's Q1 are 112 days).
_TTM_GAP_MIN_DAYS = 56
_TTM_GAP_MAX_DAYS = 125
#: …and the first and last period ends of the window at most ~10 months apart (nominal
#: 273 days, Costco 252-280), so three long steps cannot stretch it past a year.
_TTM_SPAN_MAX_DAYS = 300

#: A filer that reports every six months arrives as "quarterly" rows this far apart (26 or 27
#: weeks, a late or early close, and slack; `stock_overview_service`'s bounds).
_HALF_YEAR_GAP_MIN_DAYS = 150
_HALF_YEAR_GAP_MAX_DAYS = 215
#: Six-month gaps a stretch needs when no annual statement settles it: a quarterly filer with
#: two missing quarters leaves two.
_HALF_YEAR_MIN_GAPS = 3
#: The cash-flow lines whose rows are added up against the fiscal year's annual figure. Never
#: dividends or buybacks: a quarterly filer may pay only in Q2 and Q4.
_YEAR_SUM_LINES = (
    "depreciationAndAmortization", "operatingCashFlow", "capitalExpenditure", "netIncome",
)
_YEAR_SUM_TOLERANCE = 0.05
#: The first half after quarterly reports, before an annual statement can settle it: its opening
#: cash is the previous report's closing cash (within this), where a quarter after a missing one
#: opens with the missing quarter's close; and its depreciation is at least this many times a
#: quarter's. Measured 2026-12-20 on 80 companies, 646 simulated gaps each way: 581 halves found,
#: no missing quarter mistaken for one. Either test alone was wrong 22 to 28 times.
_HALF_OPENING_CASH_TOLERANCE = 0.01
_HALF_DEPRECIATION_MIN_RATIO = 1.6

#: An income period end with no cash-flow row on the SAME date may take one this close.
#: Quarters are >= 56 days apart, so a week can never pick a neighbouring quarter.
_CF_DATE_TOLERANCE_DAYS = 7

#: A period-end market cap more than this far from the median of its ±5-day neighbours is
#: a vendor glitch (a dropped digit, the AVGO class), not a price move: the median is used.
_MCAP_OUTLIER_FRACTION = 0.5
#: Neighbours needed before the median above means anything.
_MCAP_MEDIAN_MIN_POINTS = 3

#: A share count this far outside the quarterly counts of its own time is not the company's: the
#: one behind a historical market cap (`_recounted_market_caps`), or the one a year's dividend per
#: share is divided by (`_dividends_on_sound_counts`). FMP multiplies some by an exchange rate (0.72
#: for the Canadian banks) and corrects only the quarterly rows later. Measured 2026-12-25 over 322
#: companies: 12 have such a cap in their chart (the same 12 at 10%, 15% and 20%), 3 such a year.
_WRONG_COUNT = 0.15
#: Counts this many times apart are in other terms (an ADR's, a split restated in one place first).
_OTHER_TERMS = 1.5
#: How far back the price series is read. A half-year filer's oldest charted half ended up to 1,540
#: days ago (seven halves, and a report within 80 days of the next one's end), and the year of
#: dividends behind it opens a year and 45 days earlier (`per_share_dividend_yield`).
_CLOSES_LOOKBACK_DAYS = 1950
#: A year's four quarters each hold one dividend payment when none paid more than this times
#: another.
_EVEN_PAYMENTS = 1.5

#: An ex-dividend date derived from the price series within this many days counts as
#: "currently paying" when neither the per-share record nor the profile is available.
#: Wide enough to span an annual payer's gap; the derived dates are the LAST rung, so a
#: spurious one cannot override an authoritative zero record.
_EX_DIVIDEND_RECENCY_DAYS = 400

#: Half-open ratio band treated as "about its own average", and therefore Fair rather
#: than the green "High". See `_build_dividend_info` for why it is narrow.
_ABOUT_AVERAGE = (0.97, 1.03)

#: Quarters that make up the "trailing yield" the dividend verdict is about.
_TRAILING_POINTS = 4

#: Older quarters required before that trailing yield can be compared to a baseline at
#: all. Fewer than this and the ratio has too little independent history to mean anything
#: — `_build_dividend_info` falls back to the absolute yield ladder instead.
_MIN_BASELINE_POINTS = 4


#: Completed fiscal years of dividend history to request. Six spans a full cut-and-
#: recover cycle (Intel went 1.4598 -> 0.0000 across four) without bloating the card.
_ANNUAL_DIVIDEND_YEARS = 6

# ── In-memory cache ───────────────────────────────────────────────
# (written_at, value, ttl_seconds) — per-entry TTL so a DEGRADED build is held for
# `_DEGRADED_CACHE_TTL` only, not the full 5 minutes.
_cache: Dict[str, Tuple[float, Any, float]] = {}
_CACHE_TTL = 300  # 5 minutes


def _cache_get(key: str) -> Optional[Any]:
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, value, ttl = entry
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


def _cache_set(key: str, value: Any, ttl: Optional[float] = None) -> None:
    _cache.pop(key, None)
    _cache[key] = (time.time(), value, _CACHE_TTL if ttl is None else ttl)
    if len(_cache) > _CACHE_MAX_ENTRIES:
        for _old in list(_cache.keys())[: len(_cache) - _CACHE_MAX_ENTRIES]:
            _cache.pop(_old, None)


# ── In-flight deduplication ───────────────────────────────────────
_inflight: Dict[str, asyncio.Future] = {}

# ── Ticker validation ────────────────────────────────────────────
_TICKER_RE = re.compile(r"^[A-Z]{1,5}(-[A-Z]{1,2})?$")


def _validate_ticker(ticker: str) -> str:
    ticker = ticker.upper().strip()
    if not _TICKER_RE.match(ticker):
        raise ValueError(f"Invalid ticker symbol: {ticker!r}")
    return ticker


# ── Helpers ───────────────────────────────────────────────────────

def _safe_float(record: Dict[str, Any], key: str) -> Optional[float]:
    """Safely extract a float value from a dict."""
    val = record.get(key)
    if val is None:
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (ValueError, TypeError):
        return None


#: How long a build waits for the SEC buyback check (`_verify_buybacks`). Five concept
#: reads at the 5-per-second limiter are ~1 s warm; the bound is for SEC hanging, and the
#: shielded fetch keeps going past it to fill the cache for the next build.
_BUYBACK_CHECK_TIMEOUT_SECONDS = 10.0

#: The cache-only read a timed-out check falls back to (one Supabase select).
_BUYBACK_CACHE_READ_TIMEOUT_SECONDS = 3.0
#: Cached filing data "covers" a quarter ending up to this many days after its newest
#: period end — the rule's own period-end match tolerance.
_BUYBACK_COVERAGE_SLACK_DAYS = 7
#: The newest distinct cash-flow rows the chart can read: the 8 displayed quarters
#: (`recent = quarters[-8:]` in `_build_quarters`), the `_TRAILING_POINTS - 1` rows the
#: oldest trailing window reaches back to, and 3 for an income gap or an income feed one
#: quarter behind the cash flow (both measured: the read set ends at position 11).
_BUYBACK_CHECK_WINDOW_ROWS = 8 + (_TRAILING_POINTS - 1) + 3

_buyback_check_off_logged = False


def _rows_the_chart_reads(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The newest `_BUYBACK_CHECK_WINDOW_ROWS` rows by day, deduped first-wins the way
    `_build_quarters` keys its cash-flow rows: a buyback outside them cannot reach a bar or
    a trailing window, so it is no reason to call SEC (or to degrade when SEC fails)."""
    by_day: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        day = str(row.get("date") or "")[:10]
        if day and day not in by_day:
            by_day[day] = row
    newest = sorted(by_day, reverse=True)[:_BUYBACK_CHECK_WINDOW_ROWS]
    return [by_day[day] for day in newest]


def _is_outflow(value: Any) -> bool:
    """True when ``value`` is what `_gate_cash_flow_row` charts as a buyback (the same
    `_safe_float` reading, so the check and the gate agree on which rows have one)."""
    parsed = _safe_float({"v": value}, "v") if not isinstance(value, bool) else None
    return parsed is not None and parsed < 0


def _log_buyback_check_off() -> None:
    """Once per process: an unusable SEC User-Agent (blank, or not printable ASCII —
    `sec_edgar.user_agent_configured`) turns the buyback check off everywhere, so one
    ERROR says so rather than one per build."""
    global _buyback_check_off_logged
    if _buyback_check_off_logged:
        return
    _buyback_check_off_logged = True
    logger.error(
        "[soc-buyback-check-off] SEC_EDGAR_USER_AGENT is not set or is not printable ASCII "
        "— Signal of Confidence charts FMP's buyback figures unchecked (employee tax "
        "withholding included) until it is. Set it to 'Caydex <contact email>' (SEC "
        "fair-access policy)."
    )


def _retrieve_task_exception(task: "asyncio.Future") -> None:
    """Done-callback for a background fetch nobody awaits any more: reads its exception so
    asyncio does not log 'Task exception was never retrieved' for a failure the service
    already logged."""
    if not task.cancelled():
        task.exception()


# Quarter display labels come from app.utils.period_labels.quarterly_period_label
# (shared app-wide): the fiscal-year apostrophe form "Q4 '26", monotonic for
# off-calendar-fiscal companies. The Institutions / 13F chart is the only section
# that intentionally counts calendar quarters instead.


def _as_list(payload: Any) -> List[Dict[str, Any]]:
    """Normalize an FMP payload to a list of record dicts (see the sibling
    services): ``_make_request`` is typed ``-> Any`` and a bare error dict
    iterates as string keys → AttributeError → 502."""
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if payload:
        logger.warning(
            "signal_of_confidence: expected a list from FMP, got %s — degrading to empty",
            type(payload).__name__,
        )
    return []


def _build_market_cap_lookup(
    records: List[Dict[str, Any]], ticker: str = "", field: str = "marketCap",
) -> Dict[str, float]:
    """``{yyyy-MM-dd: marketCap}`` from FMP's historical-market-capitalization, or another
    ``field`` of a daily series (``close``).

    A row whose date is not a string (an epoch int, a list) is skipped and counted
    (2026-12-21, SOC-B-5): slicing it raised TypeError and failed the whole build, though
    this leg is best-effort (a missing day falls back to the current cap)."""
    lookup: Dict[str, float] = {}
    bad_dates = 0
    for rec in records:
        if not isinstance(rec, dict):
            continue
        raw = rec.get("date")
        if raw is None or raw == "":
            continue
        if not isinstance(raw, str):
            bad_dates += 1
            continue
        d = raw[:10]
        mc = _safe_float(rec, field)
        if d and mc is not None and mc > 0:
            lookup[d] = mc
    if bad_dates:
        logger.warning(
            "[soc-mcap-bad-date] ticker=%s step=historical_market_cap: %d row(s) with a "
            "non-string date skipped (%s)", ticker or "?", bad_dates, field,
        )
    return lookup


def _printed_share_change(pct: Any) -> float:
    """``pct`` as the app prints a share-count change: one decimal, half away from zero
    (`SignalOfConfidenceFormat.roundedShareCountChange`, Swift's `.rounded()`), ``-0.0``
    folded to ``0.0``. A non-number or non-finite value comes back as it was (as a float when
    it is one) so the ladder reads it as before."""
    try:
        value = float(pct)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(value):
        return value
    scaled = abs(value) * 10
    floor = math.floor(scaled)
    rounded = (floor + (1 if scaled - floor >= 0.5 else 0)) / 10
    return math.copysign(rounded, value) + 0.0


def _market_cap_on(date_str: str, lookup: Dict[str, float]) -> Optional[float]:
    """Market cap on ``date_str``, scanning back then forward up to 5 days.

    A fiscal period-end often falls on a weekend/holiday, so an exact match is
    not guaranteed. Mirrors ``earnings_service._find_close_price``.
    """
    if not date_str:
        return None
    if date_str in lookup:
        return lookup[date_str]
    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d")
    except ValueError:
        return None
    for delta in range(1, 6):
        key = (dt - timedelta(days=delta)).strftime("%Y-%m-%d")
        if key in lookup:
            return lookup[key]
    for delta in range(1, 6):
        key = (dt + timedelta(days=delta)).strftime("%Y-%m-%d")
        if key in lookup:
            return lookup[key]
    return None


def _robust_market_cap_on(
    date_str: str, lookup: Dict[str, float], ticker: str = "", what: str = "market cap",
) -> Optional[float]:
    """`_market_cap_on`, refusing a single-day vendor glitch (``what`` names the series in the log).

    `_build_market_cap_lookup` takes every positive value at face value, so one dropped
    digit on a period-end day (the AVGO class) moved that quarter's yield x10. When at
    least `_MCAP_MEDIAN_MIN_POINTS` values sit within ±5 days and the nearest one is more
    than `_MCAP_OUTLIER_FRACTION` away from their median, the median is used and logged.
    The quarter is never dropped — that would silently change the bar count.
    """
    nearest = _market_cap_on(date_str, lookup)
    if nearest is None:
        return None
    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d")
    except ValueError:
        return nearest
    window = [
        lookup[k]
        for k in ((dt + timedelta(days=delta)).strftime("%Y-%m-%d") for delta in range(-5, 6))
        if k in lookup
    ]
    if len(window) < _MCAP_MEDIAN_MIN_POINTS:
        return nearest
    median = statistics.median(window)
    if median > 0 and abs(nearest - median) / median > _MCAP_OUTLIER_FRACTION:
        logger.warning(
            "[soc-mcap-outlier] %s %s: %s %.0f is %.0f%% off the ±5-day median "
            "%.0f over %d days — using the median (a one-day vendor glitch would move this "
            "quarter's yield by the same factor)",
            ticker or "?", date_str[:10], what, nearest,
            abs(nearest - median) / median * 100, median, len(window),
        )
        return median
    return nearest


def _positive_finite(record: Any, *keys: str) -> Optional[float]:
    """First of ``keys`` holding a finite value > 0, else None (a 0 cap is not a cap)."""
    if not isinstance(record, dict):
        return None
    for key in keys:
        value = _safe_float(record, key)
        if value is not None and value > 0:
            return value
    return None


def _day(date_str: str) -> Optional[datetime]:
    try:
        return datetime.strptime(str(date_str)[:10], "%Y-%m-%d")
    except ValueError:
        return None


def _cash_known(dp: Any, missing: Set[str]) -> bool:
    """True when this point's cash was MEASURED: its label is not in the builder's
    ``missing`` set AND the point does not say ``cash_flow_reported=False`` (P19). Both,
    because a caller without the diagnostics (tests, older call sites) still holds the
    point's own flag, and a 0.0 placeholder summed as a measured zero dropped a steady
    repurchaser's T12M by a quarter."""
    return (
        getattr(dp, "period", None) not in missing
        and getattr(dp, "cash_flow_reported", True) is not False
    )


@dataclass(frozen=True)
class _ShareGlitch:
    """One share count `_share_count_glitches` refuses as a vendor artifact."""

    #: Why, for the `[soc-shares-glitch]` log line.
    detail: str
    #: The quarter's count as its OWN EPS puts it, set only when that EPS CONFIRMED the
    #: refusal: like with like against the quarter before (`_like_for_like_count`) where
    #: both rows' EPS is usable, else (an interior refusal only) the raw net income / EPS,
    #: which the neighbours' range already bounds. None for a refusal on the neighbours
    #: alone. `_build_quarters` ships it for the newest DISPLAYED quarter, which must never
    #: be null: build 1.0 (10) draws `dataPoints.last?.sharesOutstanding ?? 0` as a bold
    #: "0.00M" on the right axis. DISPLAY ONLY: the summary's share-count change and buyback
    #: verdict skip it (`_QuarterDiagnostics.estimated_share_periods`).
    estimate: Optional[float] = None


@dataclass(frozen=True)
class _TrailingCash:
    """Back-to-back cash-flow rows ending at the newest measured point, half-years among them."""

    dividend: float               # dollars, gated
    buyback: float
    quarters: int                 # what they cover: a half-year is 2; 4 = a whole year
    periods: Tuple[str, ...]      # the displayed labels among them


@dataclass
class _QuarterDiagnostics:
    """What `_build_quarters` could NOT measure, for the builder's degraded gate.

    The points' cash fields stay non-Optional numbers (shipped iOS decodes them as
    `Double`), so a gap travels beside them: here for the builder's gate, and on the
    point itself as `cash_flow_reported=False` (P19) for every reader of the wire.
    """

    #: Labels of quarters with no cash-flow row for their period end: the newest edge,
    #: TRIMMED from the series (round-2 R47), and interior / leading-edge gaps, which keep
    #: their point (0.0 placeholders flagged `cash_flow_reported=False`, skipped by the
    #: summary and the verdicts).
    missing_cash_flow_periods: List[str] = field(default_factory=list)
    #: True only when the newest edge was TRIMMED (the row has not landed yet). An interior
    #: or leading-edge gap never sets it (P19): it is a vendor history hole that may never
    #: close, flagged on its point, and must not keep the build out of the 24h tier.
    missing_cash_flow_recent: bool = False
    #: Labels that returned capital but had no usable market cap (yield charted 0.00%).
    unpriced_periods: List[str] = field(default_factory=list)
    #: Labels whose yield is the single quarter x4 (no consecutive four-quarter window).
    ttm_fallback_periods: List[str] = field(default_factory=list)
    #: Period end (yyyy-MM-dd) of the oldest displayed quarter, or None.
    oldest_period_end: Optional[str] = None
    #: Period end of every displayed point, in their order.
    period_ends: List[str] = field(default_factory=list)
    #: False when NO displayed quarter has a cash-flow row: the statement is missing, not
    #: lagging, and every point is an unknown (`cash_flow_reported=False`, 0.0
    #: placeholders) with nothing measured to show. The builder flags
    #: `cash_flow_statement_missing` (a 200 with nothing usable, possibly permanent).
    cash_flow_rows_found: bool = True
    #: True when the trimmed newest edge is longer than `_MAX_CF_LAG_QUARTERS` or the kept
    #: series ends more than `_CF_STALE_MAX_DAYS` before the newest income quarter: the
    #: cash-flow feed is STALE, not lagging one filing. The builder flags `cash_flow`.
    cash_flow_stale: bool = False
    #: Labels of points whose `shares_outstanding` is an EPS ESTIMATE, not a reported count
    #: (only ever the newest displayed quarter: a refused count's `_ShareGlitch.estimate`,
    #: or a count FMP sent as 0 / null). Display only — the summary's share-count change and
    #: buyback verdict skip them (round-5 review 2026-10-08: the estimate's error, up to the
    #: 10% band, flipped a flat repurchaser to "Diluting").
    estimated_share_periods: List[str] = field(default_factory=list)
    #: The fiscal year of the newest displayed quarter when it was judged as the NEWEST
    #: quarter (nothing trimmed after it) and only its missing annual weighted average stood
    #: between it and a verdict: a fiscal Q4 that moved past the bound with a like-for-like
    #: count that disagrees (`_newest_q4_copy_like`), so whether it is FMP's copy cannot be
    #: told. The builder marks the build with the failed annual leg's reason, else says so in
    #: a log. A count the annual figure could not change never sets it (round-6 review).
    newest_q4_unjudged_year: Optional[str] = None
    #: Labels of the displayed points whose row covers SIX months (`_half_year_dates`).
    #: Empty for a quarterly filer.
    half_year_periods: Set[str] = field(default_factory=set)
    #: The newest measured point's trailing cash, set only when a half-year is among the
    #: rows "the last four points" would add up. None → the summary sums its last four
    #: quarters, as for every quarterly filer.
    trailing_cash: Optional["_TrailingCash"] = None
    #: ``{fiscal_year: [(share count as judged, dividends paid)]}`` over the whole income history,
    #: for `_dividends_on_sound_counts`: a refused count is its own estimate, or None.
    quarters_by_year: Dict[str, List[Tuple[Optional[float], Optional[float]]]] = field(
        default_factory=dict
    )


# ── Service ───────────────────────────────────────────────────────

def _payments_unread(response: Any) -> bool:
    """True for a payer's build on cash yields only because its price series could not be read
    (`_per_share_yields`): never stored for a day, and never instead of a good stored card."""
    return getattr(getattr(response, "summary", None), "dividend_yield_basis", None) == "unread"


# ── Stale-while-revalidate (the detail route only; `_stale_while_revalidate`) ──
# PRICE-BEARING section (the yields divide by market cap): a stored row is served stale only
# while it was built in the current or the previous close cycle, never across a reported
# quarter, never degraded or empty (a fund's marked empty row included — it rebuilds, as
# today); the rebuild is this service's own strict getter.
_SWR = StaleWhileRevalidate(
    SwrPolicy(
        service="signal_of_confidence",
        kind=KIND_PRICED,
        is_degraded=lambda v: bool(getattr(v, "degraded", None))
        or not getattr(v, "data_points", None) or _payments_unread(v),
        # Look past a Tier-1 build only for a FAILED leg, never for an empty one: a fund's
        # empty build is its standing answer, and bypassing it cost every request a
        # Supabase read for the same object.
        tier1_bypass=lambda v: bool(getattr(v, "degraded", None)) or _payments_unread(v),
    ),
    lambda: _inflight,
)


class SignalOfConfidenceService:
    def __init__(self):
        self.fmp = get_fmp_client()
        self.supabase = get_supabase()

    async def get_signal_of_confidence(
        self, ticker: str, *, allow_stale: bool = False, _revalidate: bool = False,
    ) -> SignalOfConfidenceResponse:
        """Public entry point with two-tier caching and in-flight dedup.

        ``allow_stale`` (the detail route ONLY): after a strict Tier-2 miss, serve the stored
        row if `_stale_while_revalidate.classify_row` allows it and rebuild in the background.
        A stale value never enters Tier 1, so every other caller stays strict."""
        ticker = _validate_ticker(ticker)
        cache_key = f"signal_of_confidence:{ticker}" + get_company_shares_service().count_key(ticker)

        # ── Tier 1: in-memory cache ──
        cached = _cache_get(cache_key)
        # A stale-allowed caller (and the background rebuild, `_revalidate`) looks past a
        # Tier-1 build that FAILED (`SwrPolicy.bypasses_tier1`) to a good stored row / a build.
        if cached is not None and not (
            (allow_stale or _revalidate) and _SWR.policy.bypasses_tier1(cached)
        ):
            logger.info(f"Signal of confidence in-memory HIT for {ticker}")
            return cached

        # ── Tier 2: Supabase cache ──
        rebuild = lambda: self.get_signal_of_confidence(ticker, _revalidate=True)  # noqa: E731
        probe: Optional[Tier2Probe] = None
        if allow_stale:
            # The stale memo first: a row served within the last minute needs no Supabase read.
            memo_row = _SWR.serve_memo(cache_key, rebuild)
            if memo_row is not None:
                return memo_row.value
            if cached is not None and _SWR.recently_expired(cache_key):
                # A degraded Tier-1 build, and the stored row found unservable within the
                # minute: answer as a strict caller would, with no Supabase read.
                return cached
            probe = Tier2Probe()
        # The background rebuild skips Tier 2: its caller has just found the row not fresh.
        if _revalidate:
            db_cached = None
        elif probe is not None:
            db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker, probe)
        else:
            db_cached = await asyncio.to_thread(self._check_supabase_cache, ticker)
        if db_cached is not None:
            logger.info(f"Signal of confidence Supabase HIT for {ticker}")
            _cache_set(cache_key, db_cached)
            return db_cached

        # ── Stale-while-revalidate (opt-in) ──
        if allow_stale:
            stale = await _SWR.serve(
                cache_key,
                lambda: asyncio.to_thread(self._read_cache_row, ticker, probe),
                rebuild,
            )
            if stale is not None:
                return stale.value
            if cached is not None:  # the degraded Tier-1 build, as a strict caller gets
                return cached

        # ── In-flight deduplication ──
        if cache_key in _inflight:
            logger.info(f"Signal of confidence in-flight JOIN for {ticker}")
            return await asyncio.shield(_inflight[cache_key])

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[cache_key] = future

        try:
            logger.info(f"Signal of confidence cache MISS for {ticker} — fetching from FMP")
            build = await self._build_signal_of_confidence_full(ticker)
            result, next_earnings, degraded_slices = (
                with_build_time(build.response), build.next_earnings, build.degraded,
            )
            # A fund's empty build (see `_SocBuild`) is its permanent answer, not an
            # outage. Re-checked against what is actually served, so a verdict can never
            # carry a build that has points or reasons.
            fund_shape = (
                build.fund_shape and not degraded_slices and _is_empty_build(result)
            )

            # NEVER persist a degraded build. A single FMP 429 on the quarterly income
            # call is turned into `[]` by `return_exceptions=True`, `_build_data_points`
            # returns `[]`, and `_build_summary` takes its empty branch — producing a
            # structurally valid response reading total_yield 0.0 / dividend 0.0 /
            # buyback 0.0 / share change 0.0. Written to the 24-hour tier that is a
            # FABRICATED "returns nothing to shareholders" verdict for a day, for every
            # user, and it is frozen into the 20-credit report. The 5-minute in-memory
            # tier still absorbs the retry storm. Mirrors profit_power_service's gate.
            #
            # The same holds one layer down: a failed `ratios` or `profile` call leaves
            # the payer verdict without its per-share record, and a build that ran without
            # it must not be pinned for a day either (the record is what keeps PLUG's
            # mis-tagged dividend line off the chart).
            #
            # A degraded build also lives in memory for `_DEGRADED_CACHE_TTL` only, and
            # carries its reasons in `result.degraded` so the client skips its own cache.
            #
            # The one exception is a fund's empty build (`fund_shape`): no data points is
            # what a fund IS, so it is persisted (marked) and kept for the normal TTL.
            soc_degraded = (
                not getattr(result, "data_points", None) and not fund_shape
            ) or bool(degraded_slices)
            if soc_degraded:
                logger.warning(
                    "Signal of confidence NOT persisted for %s (degraded: %s) — held in "
                    "memory for %ds, then rebuilt",
                    ticker,
                    ", ".join(degraded_slices) if degraded_slices else "no data points survived the build",
                    _DEGRADED_CACHE_TTL,
                )
            elif next_earnings is CALENDAR_UNKNOWN:
                # Complete values (the calendar feeds none), but the 24h row would carry no
                # report-day bound. Not degraded: the memory tier keeps its normal TTL.
                if fund_shape:
                    logger.info(
                        "[fund-shape] ticker=%s step=%s", ticker, "signal_of_confidence_memory",
                    )
                logger.warning(
                    "Signal of confidence NOT persisted for %s (earnings calendar "
                    "unavailable — no report-day bound for the 24h row); served from memory",
                    ticker,
                )
            elif _payments_unread(result):
                # Complete values, on the card's other way of counting: a day of them would move a
                # payer's yields there and back. Not degraded, as above.
                logger.warning(
                    "Signal of confidence NOT persisted for %s (its dividend yields are from cash "
                    "only because the price series could not be read); served from memory",
                    ticker,
                )
            else:
                if fund_shape:
                    logger.info(
                        "[fund-shape] ticker=%s step=%s", ticker, "signal_of_confidence_write",
                    )
                # Persist to Supabase in background. `fund_shape` is POSITIONAL:
                # `run_in_executor` forwards no keywords.
                asyncio.get_running_loop().run_in_executor(
                    None,
                    self._upsert_supabase_cache_safe,
                    ticker,
                    result,
                    next_earnings,
                    fund_shape,
                )

            _cache_set(cache_key, result, ttl=_DEGRADED_CACHE_TTL if soc_degraded else None)
            if not future.done():
                future.set_result(result)
            return result
        except asyncio.CancelledError:
            # CancelledError is a BaseException, NOT an Exception, so it skips the handler
            # below and used to leave this future unresolved forever — every joiner attached
            # via `await _inflight[...]` then hung for the life of the process. Reachable
            # whenever the LEADER is a cancellable caller: a report run hitting
            # RESEARCH_PIPELINE_TIMEOUT_SECONDS, or any pre-warm task cancelled at shutdown.
            # Hand waiters a normal exception so they fail fast through their own error path.
            fail_shared_future(future, RuntimeError("in-flight fetch was cancelled"))
            raise
        except Exception as e:
            fail_shared_future(future, e)
            raise
        finally:
            _inflight.pop(cache_key, None)

    # ── Supabase helpers ──────────────────────────────────────────

    def _check_supabase_cache(
        self, ticker: str, probe: Optional[Tier2Probe] = None,
    ) -> Optional[SignalOfConfidenceResponse]:
        """Return cached response if fresh (< 24h and before next earnings)."""
        try:
            row = (
                self.supabase.table("signal_of_confidence_cache")
                .select("response_json, cached_at, next_earnings_date")
                .eq("ticker", ticker)
                .limit(1)
                .execute()
            )
            note_probe(probe, row.data)  # the stale read reuses this download
            if not row.data:
                return None

            entry = row.data[0]
            cached_at_str = entry.get("cached_at")
            if not cached_at_str:
                return None

            cached_at = datetime.fromisoformat(cached_at_str.replace("Z", "+00:00"))
            age = datetime.now(timezone.utc) - cached_at
            if age > timedelta(hours=24):
                logger.info(f"Supabase cache STALE (age={age}) for {ticker}")
                return None

            next_earnings = entry.get("next_earnings_date")
            if next_earnings:
                today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                if today_str >= next_earnings:
                    logger.info(f"Supabase cache STALE (past earnings {next_earnings}) for {ticker}")
                    return None

            return self._decode_cache_entry(ticker, entry, cached_at)

        except Exception as e:
            logger.warning(f"Supabase cache check failed for {ticker}: {e}")
            return None

    def _decode_cache_entry(
        self, ticker: str, entry: Dict[str, Any], cached_at: datetime,
    ) -> Optional[SignalOfConfidenceResponse]:
        """The CONTENT gates of a stored row (no freshness check), shared by the strict
        `_check_supabase_cache` and the stale-while-revalidate read. May raise: both callers
        wrap it. ``as_of`` is the row's ``cached_at``."""
        json_data = entry["response_json"]

        # SCHEMA DRIFT GUARD. `buyback_status` moved onto the summary so a
        # non-dividend payer could carry a buyback verdict at all. A row cached
        # BEFORE that change has no such key, and the Pydantic field's `"Low"`
        # default then silently fills it in — reproducing the exact defect (a
        # confident "Low" for the market's largest repurchasers) for a further 24h,
        # with nothing to distinguish it from a real measurement.
        #
        # A default is the wrong tool for a value that must be COMPUTED, so detect
        # the drift and recompute instead of serving a plausible-looking guess.
        # Self-limiting: it stops mattering once every cached row is rewritten.
        # A VERSION, not a key probe. The original guard tested
        # `"buyback_status" not in summary`, which detects exactly one historical
        # change and nothing since: rows written before `annual_dividends` existed
        # pass it and are served for 24h with the field defaulted to `[]` ("no
        # dividend history" for a dividend king), and — worse — rows written before
        # the `status` denominator was corrected pass it while carrying a value that
        # is simply WRONG (JNJ cached as "Low"). A key probe cannot see a changed
        # formula at all. Bump `_PAYLOAD_VERSION` whenever a field is added OR a
        # stored value's computation changes, and every stale row recomputes on its
        # next read. Self-limiting, same as before.
        version = (json_data or {}).get("payload_version")
        if version != _PAYLOAD_VERSION:
            logger.info(
                "Supabase cache STALE for %s (payload_version=%r, want %d) — recomputing",
                ticker, version, _PAYLOAD_VERSION,
            )
            return None
        # A degraded build is never written (see `get_signal_of_confidence`); a row
        # that nonetheless carries reasons is refused rather than served for 24h.
        if json_data.get("degraded"):
            logger.warning(
                "Supabase cache row for %s carries degraded=%r — refusing it and "
                "recomputing", ticker, json_data.get("degraded"),
            )
            return None
        security_kind = json_data.get(_SECURITY_KIND_KEY)
        # Not response fields; strip them so the model never sees them. (Pydantic v2
        # ignores extras by default, but relying on that would break the moment
        # someone sets `extra="forbid"`.)
        json_data = {
            k: v for k, v in json_data.items()
            if k not in ("payload_version", _SECURITY_KIND_KEY)
        }

        json_data["as_of"] = iso_utc(cached_at)
        resp = SignalOfConfidenceResponse(**json_data)
        # The empty build (no data points) is persisted ONLY for a fund, and then
        # marked. An unmarked one was written by hand or by a bug and could be the
        # fabricated "returns nothing to shareholders" verdict — refuse it.
        if _is_empty_build(resp):
            if security_kind != _SECURITY_KIND_FUND:
                logger.warning(
                    "Supabase cache row for %s is an EMPTY build (no data points) "
                    "without the fund marker (security_kind=%r) — refusing it and "
                    "recomputing", ticker, security_kind,
                )
                return None
            logger.info(
                "[fund-shape] ticker=%s step=%s", ticker, "signal_of_confidence_read",
            )
        return resp

    def _read_cache_row(
        self, ticker: str, probe: Optional[Tier2Probe] = None,
    ) -> Optional[CachedRow]:
        """The stale-while-revalidate read: the strict query and content gates, no freshness
        gate. Synchronous — call via asyncio.to_thread()."""
        return read_cache_row_sync(
            self.supabase, service="signal_of_confidence", table="signal_of_confidence_cache",
            columns="response_json, cached_at, next_earnings_date", ticker=ticker,
            decode=lambda entry, cached_at: self._decode_cache_entry(ticker, entry, cached_at),
            probe=probe,
        )

    def _upsert_supabase_cache_safe(
        self,
        ticker: str,
        result: SignalOfConfidenceResponse,
        next_earnings: EarningsStamp,
        fund_shape: bool = False,
    ) -> None:
        """Upsert to Supabase cache — safe wrapper that logs and swallows errors.

        ``fund_shape`` is the getter's verdict (`_SocBuild.fund_shape`); it stamps the
        `security_kind: "fund"` marker the reader needs to admit an empty build — and only
        onto a result that really is one."""
        if not stamp_is_persistable(next_earnings):
            # Belt-and-braces: the getter already refuses a CALENDAR_UNKNOWN build.
            logger.warning(
                "Signal of confidence upsert REFUSED for %s — next_earnings_date %r is not "
                "a date (an unread earnings calendar is never persisted)",
                ticker, next_earnings,
            )
            return
        try:
            response_json: Dict[str, Any] = {
                **result.model_dump(), "payload_version": _PAYLOAD_VERSION,
            }
            if fund_shape:
                if _is_empty_build(result) and not result.degraded:
                    response_json[_SECURITY_KIND_KEY] = _SECURITY_KIND_FUND
                else:
                    logger.warning(
                        "[fund-shape-refused] ticker=%s step=signal_of_confidence_write: a fund "
                        "verdict came with a build that is not the empty fund shape (%d data "
                        "point(s), degraded=%r) — written WITHOUT the fund marker",
                        ticker, len(result.data_points or []), result.degraded,
                    )
            self.supabase.table("signal_of_confidence_cache").upsert(
                {
                    "ticker": ticker,
                    "response_json": response_json,
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "next_earnings_date": next_earnings,
                },
                on_conflict="ticker",
            ).execute()
        except Exception as e:
            logger.warning(f"Supabase signal_of_confidence upsert failed for {ticker}: {e}")

    # ── Builder ───────────────────────────────────────────────────

    async def _build_signal_of_confidence(
        self, ticker: str
    ) -> Tuple[SignalOfConfidenceResponse, EarningsStamp, List[str]]:
        """Fetch FMP data, compute per-quarter shareholder yield, build response.

        Returns ``(response, next_earnings_date, degraded)`` — ``degraded`` names the
        upstream slices that RAISED and were substituted with an empty default; the
        caller refuses to persist such a build (see `get_signal_of_confidence`).
        ``next_earnings_date`` is CALENDAR_UNKNOWN when the calendar fetch failed: the
        response is complete (not degraded), but the getter never persists it.

        A thin adapter over `_build_signal_of_confidence_full` (which also carries the
        fund verdict the getter needs); the 3-tuple is kept because callers unpack it.
        """
        build = await self._build_signal_of_confidence_full(ticker)
        return build.response, build.next_earnings, build.degraded

    async def _build_signal_of_confidence_full(self, ticker: str) -> _SocBuild:
        """The build behind `_build_signal_of_confidence`, plus its fund verdict
        (`_SocBuild.fund_shape`)."""
        degraded: List[str] = []

        # Phase 1: parallel FMP fetch. historical-market-cap covers ~6y so every
        # displayed quarter can be valued at ITS OWN period end.
        today = datetime.now(timezone.utc).date()
        mcap_from = (today - timedelta(days=6 * 365)).strftime("%Y-%m-%d")
        mcap_to = today.strftime("%Y-%m-%d")
        closes_from = (today - timedelta(days=_CLOSES_LOOKBACK_DAYS)).strftime("%Y-%m-%d")

        (
            quarterly_cashflow,
            quarterly_income,
            quote_data,
            annual_ratios,
            ec_raw,
            hist_mcap_raw,
            dividend_events,
            profile_raw,
            annual_cashflow,
            closes_by_date,
        ) = await asyncio.gather(
            self.fmp.get_cash_flow_statement(ticker, period="quarter", limit=20),
            self.fmp.get_income_statement(ticker, period="quarter", limit=20),
            price_source(self).get_quote(ticker),
            # Was `get_dividend_history`, which is outside the FMP licence and answered
            # 402 on every request — a guaranteed failure occupying a slot in this gather.
            # `ratios` (annual) is entitled and carries the dividend AMOUNTS instead.
            self.fmp.get_financial_ratios(
                ticker, period="annual", limit=_ANNUAL_DIVIDEND_YEARS
            ),
            # raise_errors=True: the default swallows a 429 / 5xx / non-list body into
            # [] ("no announcements"), and the row was persisted with no report-day bound.
            self.fmp.get_earning_calendar_full(ticker, raise_errors=True),
            self.fmp.get_historical_market_cap(
                ticker, from_date=mcap_from, to_date=mcap_to, limit=2000
            ),
            # The dividend payments, derived from entitled price series. `/dividends` is 402,
            # so the ex-dividend row read a permanent "N/A" on every payer in the market. The
            # dates come back exact (AAPL 6/6, KO / MSFT / JNJ 6/6 each); the amounts go into
            # the dividend yields (`_per_share_yields`) and are never printed: those are
            # `annual_ratios` above. Asked over the closes' window (last leg below), so the two
            # reads of the price series are ONE call.
            corporate_actions_source(self).get_dividend_events_or_none(
                ticker, closes_from, mcap_to
            ),
            # `/stable/profile` carries `lastDividend` (the TTM per-share total, see
            # `etf_service`), the one live per-share signal a company that INITIATED a
            # dividend this fiscal year has before `ratios` (completed FYs only) catches
            # up. The quote row above is profile-backed but `_shape` does not forward it.
            self.fmp.get_company_profile(ticker),
            # The ANNUAL cash-flow statement splits each fiscal year's dividend cash into
            # common and preferred. `ratios.dividendPerShare` is the net (common +
            # preferred) per share, so this split is what makes it a COMMON record
            # (`_common_dividend_ratios`). The annual rows, not the quarterly ones: FMP
            # tagged CRWV's Q2 2025 preferred payment `commonDividendsPaid` in the
            # quarterly row while its FY2025 row books all $29M as preferred.
            self.fmp.get_cash_flow_statement(
                ticker, period="annual", limit=_ANNUAL_DIVIDEND_YEARS
            ),
            # The closes the historical market caps were struck on, which give back the share
            # count behind each (`_recounted_market_caps`). No extra call: the ex-dividend leg
            # asks for the same series and window, and the client merges the two.
            self._closes_by_date(ticker, closes_from, mcap_to),
            return_exceptions=True,
        )

        # Fund-shape inputs (`_SocBuild.fund_shape`), read from the RAW answers before any
        # substitution or `_as_list` coercion: a leg that raised, or answered an error dict
        # (silently coerced to [] below), is a failure — never a fund's empty answer. The
        # profile must be a dict that POSITIVELY says fund. The annual ratios still feed a
        # fund's card (`dividend_info`'s per-share history), so that leg must have answered
        # a list too (rows allowed): an error dict there is coerced to [] with no reason.
        raw_profile_is_fund = profile_is_fund(profile_raw)
        raw_income_answered_empty = isinstance(quarterly_income, list) and not quarterly_income
        raw_cashflow_answered_empty = (
            isinstance(quarterly_cashflow, list) and not quarterly_cashflow
        )
        raw_ratios_answered_list = isinstance(annual_ratios, list)
        # …and, for the newest fiscal-Q4 check (round-6 review), whether it answered `[]`.
        raw_ratios_answered_empty = raw_ratios_answered_list and not annual_ratios

        # Handle failures gracefully
        if isinstance(quarterly_cashflow, Exception):
            logger.error(f"Quarterly cash flow fetch failed for {ticker}: {quarterly_cashflow}")
            quarterly_cashflow = []
            degraded.append("cash_flow")
        if isinstance(quarterly_income, Exception):
            logger.error(f"Quarterly income fetch failed for {ticker}: {quarterly_income}")
            quarterly_income = []
            degraded.append("income")
        if isinstance(quote_data, Exception):
            logger.warning(f"Quote fetch failed for {ticker}: {quote_data}")
            quote_data = {}
        if isinstance(annual_ratios, Exception):
            logger.warning(
                "Annual ratios fetch failed for %s (%s: %s) — the dividend amounts and "
                "growth are omitted and the payer verdict runs without its per-share "
                "record; this build is served from memory only, not persisted",
                ticker, type(annual_ratios).__name__, annual_ratios,
            )
            annual_ratios = []
            degraded.append("annual_ratios")
        # The calendar is not a slice (it feeds no served value): its only use is the
        # cache row's next-earnings stamp. A failed fetch is CALENDAR_UNKNOWN, never
        # `degraded`; the getter serves that build from memory and never persists it.
        next_earnings = next_earnings_stamp(
            ec_raw, ticker=ticker, service="signal_of_confidence"
        )
        ec_raw = []
        if isinstance(dividend_events, Exception):
            logger.warning(
                "Ex-dividend date derivation failed for %s (%s: %s) — the date row is "
                "hidden rather than guessed",
                ticker, type(dividend_events).__name__, dividend_events,
            )
            dividend_events = None
        # The closes' window is the longer one: a payment older than the dates' own window is not
        # the last one of a company that still pays.
        dates_from = window_for_range(None, mcap_to)[0]
        ex_dividend_dates = [ev.date for ev in dividend_events or [] if ev.date > dates_from]
        if isinstance(hist_mcap_raw, Exception):
            logger.warning(
                f"Historical market cap fetch failed for {ticker}: {hist_mcap_raw} "
                f"— per-quarter yields fall back to the current market cap"
            )
            hist_mcap_raw = []
        # A FAILED profile leg (2026-12-21, SOC-B-2) leaves the trading currency unknown,
        # which `_statement_currency_cap_rate` must not read as "same currency".
        profile_failed = isinstance(profile_raw, Exception)
        if isinstance(profile_raw, Exception):
            logger.warning(
                "[soc-profile-unavailable] %s: %s: %s — the payer verdict falls back to "
                "the per-share record alone (an initiator may read as a non-payer for "
                "one refresh); this build is served from memory only, not persisted",
                ticker, type(profile_raw).__name__, profile_raw,
            )
            profile_raw = {}
            degraded.append("profile")
        if isinstance(profile_raw, list):
            profile_raw = profile_raw[0] if profile_raw and isinstance(profile_raw[0], dict) else {}
        profile = profile_raw if isinstance(profile_raw, dict) else {}

        # Normalize quote_data — FMP returns list for quote endpoint
        if isinstance(quote_data, list):
            quote_data = quote_data[0] if quote_data else {}
        if not isinstance(quote_data, dict):
            quote_data = {}

        # A cash-flow leg that answered something other than a list (an FMP error dict, a
        # null body) failed in all but name: `cash_flow`, the blocking reason, exactly like
        # a raise — NOT `cash_flow_statement_missing`, which is a real (possibly permanent)
        # 200 with no usable row and must not make the report uncacheable (round-3 P10).
        if not isinstance(quarterly_cashflow, list) and "cash_flow" not in degraded:
            logger.warning(
                "[soc-cashflow-not-a-list] ticker=%s step=cash_flow: the quarterly cash-flow "
                "leg answered %s, not a list — treated as a failed leg; this build is "
                "served from memory only, not persisted",
                ticker, type(quarterly_cashflow).__name__,
            )
            degraded.append("cash_flow")
        # The same for the ratios leg (round-7 review 2026-10-08): an error dict or a null
        # body is `annual_ratios`, exactly like a raise — payer or not. Without the per-share
        # record a never-payer cannot be told from a STOPPED payer (both read lastDividend 0;
        # only the record keeps INTC's real bars) or a payer's card kept (history, DPS and
        # growth erased), and it is what keeps PLUG's mis-tagged line off the chart: the
        # getter's rule above, a build that ran without it is never pinned for a day.
        if not raw_ratios_answered_list and "annual_ratios" not in degraded:
            logger.warning(
                "[soc-ratios-not-a-list] ticker=%s step=annual_ratios: the annual ratios leg "
                "answered %s, not a list — treated as a failed leg (the per-share dividend "
                "record is unknown); this build is served from memory only, not persisted",
                ticker, type(annual_ratios).__name__,
            )
            degraded.append("annual_ratios")
        # …and an EMPTY ratios answer while the annual cash-flow statement books a COMMON
        # dividend in some year (round-8 review): `ratios` is derived from those very
        # statements, so the record was erased, not absent — the mirror of
        # `[soc-annual-cashflow-empty]` below. Never on the profile's `lastDividend`: a
        # recent-IPO initiator's record is genuinely empty. A non-payer's `[]` (CRWV books
        # preferred dividends only) stays cacheable: its build is the healthy one (R6-1).
        if (
            raw_ratios_answered_empty
            and "annual_ratios" not in degraded
            and isinstance(annual_cashflow, list)
            and any(
                (paid := _safe_float(row, "commonDividendsPaid")) is not None and paid < 0
                for row in annual_cashflow if isinstance(row, dict)
            )
        ):
            logger.warning(
                "[soc-ratios-empty] ticker=%s step=annual_ratios: the annual ratios leg answered "
                "[] while the annual cash-flow statement books a common dividend — the "
                "per-share dividend record is unknown, not absent; this build is served from "
                "memory only, not persisted",
                ticker,
            )
            degraded.append("annual_ratios")

        # Ensure all are lists
        quarterly_cashflow = _as_list(quarterly_cashflow)
        quarterly_income = _as_list(quarterly_income)
        annual_ratios = _as_list(annual_ratios)
        hist_mcap_raw = _as_list(hist_mcap_raw)

        # The per-share record becomes COMMON-only before anything reads it (the payer
        # verdict, the per-fiscal-year bar gate, the card's history and growth all do).
        # Without the annual split a record with any positive year cannot be told apart
        # from preferred dividends (CRWV), so that build is not persisted; an all-zero
        # record has nothing to apportion and needs no split.
        annual_cashflow_failed = isinstance(annual_cashflow, Exception) or not isinstance(
            annual_cashflow, list
        )
        # An operating filer's EMPTY annual answer (its quarterly statement answered rows) is
        # a failed leg too for the newest fiscal-Q4 check below: a fiscal-Q4 row comes from
        # the very 10-K the annual statement is built from.
        annual_cashflow_empty = (
            not annual_cashflow_failed and not annual_cashflow and bool(quarterly_cashflow)
        )
        if annual_cashflow_failed:
            record_has_dividends = any(
                (v := _safe_float(r, "dividendPerShare")) is not None and v > 0
                for r in annual_ratios
            )
            logger.warning(
                "[soc-annual-cashflow-unavailable] ticker=%s step=annual_cash_flow: %s — the "
                "per-share dividend record cannot be split into common and preferred%s",
                ticker,
                (
                    f"{type(annual_cashflow).__name__}: {annual_cashflow}"
                    if isinstance(annual_cashflow, Exception)
                    else f"answered {type(annual_cashflow).__name__}, not a list"
                ),
                (
                    "; it is used as FMP sent it (preferred dividends included) and this "
                    "build is served from memory only, not persisted"
                    if record_has_dividends
                    else " (the record has no dividend year to split; the leg still matters "
                    "only for a newest fiscal-Q4 count that moved past the bound, and the "
                    "share-count warning names one when it does)"
                ),
            )
            if record_has_dividends:
                degraded.append("annual_cash_flow")
            annual_cashflow = []
        else:
            # The leg ANSWERED, but a dividend year may still have no readable split (review
            # 2026-10-07: an empty answer, or rows that lost `preferredDividendsPaid`, kept
            # the preferred-inclusive record and persisted it with no log line).
            annual_rows = _as_list(annual_cashflow)
            unsplit = self._dividend_years_without_split(
                annual_ratios, self._common_dividend_shares(annual_rows)
            )
            if unsplit and not annual_rows and quarterly_cashflow:
                # An operating filer (its quarterly statement answered rows) whose annual
                # statement came back EMPTY while `ratios` — derived from that very
                # statement — shows a paying year: a contradiction, so a bad answer, not the
                # company's state. Same as a failed leg: memory only, never persisted. A
                # fund's annual answer is a genuine [] (no quarterly rows either) and
                # never lands here.
                logger.warning(
                    "[soc-annual-cashflow-empty] ticker=%s step=annual_cash_flow: the annual "
                    "cash-flow statement answered [] while the per-share record shows "
                    "dividends in FY%s — the split into common and preferred is unknown, the "
                    "record is used as FMP sent it, and this build is served from memory "
                    "only, not persisted",
                    ticker, ", FY".join(unsplit),
                )
                degraded.append("annual_cash_flow")
            elif unsplit and annual_rows:
                # Rows came back but these years cannot be split (a missing line, lines that
                # do not add up). Possibly permanent vendor drift, so NOT a degraded reason
                # (it would keep every such payer's report out of the shared caches for
                # good); said loudly instead, because for a preferred issuer the record
                # below still includes preferred dividends for these years.
                logger.warning(
                    "[soc-annual-split-unreadable] ticker=%s step=annual_cash_flow: no "
                    "readable common/preferred split for FY%s (%d annual row(s) answered) — "
                    "the per-share record is used as FMP sent it for those years, preferred "
                    "dividends included",
                    ticker, ", FY".join(unsplit), len(annual_rows),
                )
            elif unsplit:
                # No statements at all — a fund (its per-share record is a distribution
                # history with no preferred line to separate). Nothing to correct.
                logger.info(
                    "[soc-annual-split-none] ticker=%s step=annual_cash_flow: no cash-flow "
                    "statements (annual or quarterly) — the per-share record for FY%s is used "
                    "as FMP sent it",
                    ticker, ", FY".join(unsplit),
                )
        annual_ratios = self._common_dividend_ratios(
            annual_ratios, _as_list(annual_cashflow), ticker
        )

        # Phase 2: build per-quarter data points
        #
        # The current cap falls back to the profile's own `marketCap` (`mktCap` on the
        # legacy shape). `price_service.get_quote` swallows a profile failure into `{}`, so
        # a split failure — its internal profile read down, our own profile call up — left
        # this None; with the historical series also down every yield read 0.00%, both
        # verdicts read "Low" for a top repurchaser, and nothing marked the build degraded.
        #
        # It counts every share class, where FMP's can leave one out (its history does not). The two
        # rows themselves stay as FMP sent them: the currency rate and the counts behind the history
        # below are read out of FMP's own pairs. Not where FMP counts a foreign company's US shares
        # wrong: its history can be wrong as well, and is judged by the count that took its place, and
        # the rate comes out of the repaired pair.
        quote_data = as_sent(quote_data)
        whole = await get_company_shares_service().company_rows(
            ticker, profile=quote_data if _positive_finite(quote_data, "marketCap") else profile,
            statements=quarterly_income, company=profile,
        )
        current_market_cap = _positive_finite(whole.profile, "marketCap", "mktCap")
        shares_now = self._shares_behind(profile) or self._shares_behind(quote_data)
        # One answer for the whole card: the filing can be read a moment later, between this cap and the
        # rate it is multiplied by.
        counted = get_company_shares_service().peek(ticker)
        if counted is not None and counted.us_shares:
            shares_now = counted.total
        if not whole.settled:
            logger.warning("[share-classes] sym=%s step=signal_of_confidence: share count not "
                           "checked yet — served from memory, NOT persisted", ticker)
            next_earnings = CALENDAR_UNKNOWN
        quarterly_income, annual_ratios, counts_checked = await self._on_us_shares(
            ticker, quarterly_income, annual_ratios, _as_list(annual_cashflow),
            (quote_data, profile), counted,
        )
        if not counts_checked:
            degraded.append("share_count_check")
        mcap_by_date = _build_market_cap_lookup(hist_mcap_raw, ticker=ticker)

        # Both caps above are in the trading currency (USD for an ADR); the cash they divide
        # is in the statements'. Put the caps in the statements' currency, or — with no safe
        # rate — publish no yield at all (2026-12-20). 1.0 for every same-currency filer, at
        # no extra call. One rate for every quarter: today's, so an older quarter ignores the
        # currency's move since.
        quarterly_cashflow = self._newest_currency_run(ticker, quarterly_cashflow)
        cap_rate, cap_rate_failed = await self._statement_currency_cap_rate(
            ticker, profile, quarterly_cashflow,
            profile_failed=profile_failed, quote=quote_data, counted=counted,
        )
        # What the amounts are in (2026-12-21, SOC-B-1): labelled, never converted. Rows in two
        # currencies (2026-12-22) name none AND say so: "mixed" is not "no code", which keeps "$".
        reporting_currency = self._reporting_currency(ticker, quarterly_cashflow)
        currency_mixed = self._currency_mixed(quarterly_cashflow)
        yields_known = cap_rate is not None
        traded_closes = closes_by_date      # in the shares' own currency, as the dividends are
        if cap_rate_failed:
            degraded.append("market_cap")
        if cap_rate is None:
            current_market_cap, mcap_by_date, closes_by_date = None, {}, {}
        elif cap_rate != 1.0:
            current_market_cap = (
                current_market_cap * cap_rate if current_market_cap is not None else None
            )
            mcap_by_date = {d: cap * cap_rate for d, cap in mcap_by_date.items()}
            closes_by_date = {d: close * cap_rate for d, close in closes_by_date.items()}
        if counted is not None and counted.changed is not None:
            quarterly_income = [self._on_ratio_of_today(row, counted) for row in quarterly_income]
            # The price itself, not the cap over the shares: FMP's two can be of two moments.
            price = _positive_finite(whole.profile, "price")
            closes_by_date, mcap_by_date = history_on_ratio_of_today(
                counted, closes_by_date, mcap_by_date, price * cap_rate if price and cap_rate else None)
            if not traded_closes:
                degraded.append("market_cap")   # nobody can tell which of its caps are of before

        # ONE payer verdict, shared by the bars and the card below, so the two can never
        # disagree again (the card said "no dividend" while the bars charted 1.75%).
        pays_common_dividend = self._pays_common_dividend(
            annual_ratios, profile, ex_dividend_dates
        )

        # FMP's `commonStockRepurchased` is sometimes employee tax withholding or preferred
        # redemptions (INTC's $181M / $617M "buybacks"). Checked against the company's SEC
        # filing; a figure is only ever LOWERED, and only where the filing explains it.
        buyback_override, buyback_check_failed = await self._verify_buybacks(
            ticker, quarterly_cashflow, profile
        )
        if buyback_check_failed:
            degraded.append("buyback_check")

        # The FY annual weighted averages the annual statements already fetched imply: what
        # recognises FMP's copy in the newest fiscal-Q4 row, and the count each year's dividend
        # per share was divided by (no extra call).
        annual_share_counts = self._annual_share_counts(annual_ratios, _as_list(annual_cashflow))
        data_points, diag = self._build_quarters(
            quarterly_cashflow,
            quarterly_income,
            current_market_cap,
            mcap_by_date,
            ticker,
            pays_common_dividend=pays_common_dividend,
            dividend_by_year=self._annual_dividend_map(annual_ratios),
            buyback_override=buyback_override,
            annual_share_counts=annual_share_counts,
            annual_cashflow=_as_list(annual_cashflow),
            closes_by_date=closes_by_date,
            shares_now=shares_now,
            counted=counted,
        )

        # Only the newest fiscal-Q4 quarter's missing annual weighted average stood between it
        # and a verdict — it moved past the bound and its like-for-like count disagrees — so
        # whether its count is FMP's copy cannot be told, and it ships as sent (round-5/6
        # review 2026-10-08). The average needs BOTH annual legs (`_annual_share_counts`).
        # A FAILED leg is a transient gap: memory only, never persisted, under its own
        # reason — the cash-flow statement (raised, not a list, or [] beside quarterly rows),
        # the ratios (raised or not a list — `annual_ratios` already, above, wherever the
        # newest quarter is — or [] while a statement answered rows). When both answered
        # rows the year is underivable (per-share figures gone, pairs that disagree):
        # possibly permanent vendor drift, so said, not degraded.
        if diag.newest_q4_unjudged_year is not None:
            failed_legs: List[str] = []
            if annual_cashflow_failed or annual_cashflow_empty:
                failed_legs.append("the annual cash-flow statement")
                if "annual_cash_flow" not in degraded:
                    degraded.append("annual_cash_flow")
            if (
                "annual_ratios" in degraded          # raised, or not a list (above)
                or (raw_ratios_answered_empty
                    and bool(_as_list(annual_cashflow) or quarterly_cashflow or quarterly_income))
            ):
                failed_legs.append("the annual ratios")
                if "annual_ratios" not in degraded:
                    degraded.append("annual_ratios")
            logger.warning(
                "[soc-annual-share-count-unavailable] ticker=%s step=annual_share_count: the "
                "newest quarter %s (fiscal Q4 of FY%s) moved past the bound and its own EPS "
                "disagrees with it, but %s — whether it is FMP's copy of the annual average "
                "cannot be told and the count ships as FMP sent it%s",
                ticker, data_points[-1].period if data_points else "?",
                diag.newest_q4_unjudged_year,
                (
                    " and ".join(failed_legs) + " failed" if failed_legs
                    else "no annual weighted average can be derived for that year"
                ),
                (
                    "; this build is served from memory only, not persisted"
                    if failed_legs
                    else " (both annual legs answered rows: possibly permanent vendor drift, "
                    "so the build stays cacheable)"
                ),
            )

        # A quarter that returned capital but could not be priced charts 0.00%, and the
        # verdicts below read that as "returns nothing". Served from memory only.
        # Not for a filer whose cap could not be put in its statements' currency: that is said
        # by `yields_known`, and a failed rate read is already degraded above.
        if diag.unpriced_periods and yields_known:
            logger.warning(
                "[soc-market-cap-unavailable] %s: %d quarter(s) returned capital but have "
                "no usable market cap (%s; current cap %s) — their yields read 0.00%%; "
                "this build is served from memory only, not persisted",
                ticker, len(diag.unpriced_periods), ", ".join(diag.unpriced_periods),
                "unavailable" if current_market_cap is None else "present",
            )
            degraded.append("market_cap")
        # A statement that ANSWERED (a list, no raise) but matched NO displayed quarter:
        # every bar is an unknown charted as $0 and both verdicts read "returns nothing",
        # so the report must not show the section. But unlike a raised leg it may be
        # PERMANENT for this ticker (an empty or off-cycle vendor feed), so it is its own
        # reason, `cash_flow_statement_missing`: the report collector drops the section
        # WITHOUT marking the report degraded, so the report stays cacheable instead of
        # being re-run and re-billed on every open (round-3 P10). `cash_flow` stays the
        # reason for a leg that raised or answered a non-list (above).
        if data_points and not diag.cash_flow_rows_found and "cash_flow" not in degraded:
            logger.warning(
                "[soc-cashflow-statement-empty] ticker=%s step=cash_flow: %d income quarter(s) "
                "but no cash-flow row for any of them (%d row(s) returned) — every yield is "
                "unknown; marked cash_flow_statement_missing; this build is served from "
                "memory only, not persisted",
                ticker, len(data_points), len(quarterly_cashflow),
            )
            degraded.append("cash_flow_statement_missing")
        # A trimmed newest edge longer than one filing's lag is a STALE feed: the series
        # and its T12M were rewound to quarters years old while reading only as the
        # ignorable `cash_flow_row`, which the report froze (round-3 P9). It is reported
        # as `cash_flow_statement_missing`: never persisted here, and the report DROPS the
        # section — but, being a vendor gap that may never close, it does not make every
        # report for the ticker uncacheable (owner decision 2026-10-01). The trim itself
        # stays (an unmeasured point is never $0). `_build_quarters` logs the detail under
        # [soc-cashflow-stale].
        if (
            diag.cash_flow_stale
            and "cash_flow" not in degraded
            and "cash_flow_statement_missing" not in degraded
        ):
            degraded.append("cash_flow_statement_missing")
        # `cash_flow_row` names ONLY a trimmed newest edge: the newest quarter's cash-flow
        # row has not landed yet, so the build stays out of the 24h tier until it does. An
        # interior or leading-edge gap emits NO reason (P19, 2026-10-01): it is a vendor
        # history hole that may never close, so it must not keep the ticker out of the
        # cache for up to four quarters; its point ships `cash_flow_reported=False` and is
        # skipped by the summary and the verdicts. Skip this when the whole cash-flow leg
        # failed, is stale, or matched nothing — "cash_flow" /
        # "cash_flow_statement_missing" already say so.
        if diag.missing_cash_flow_recent and not (
            {"cash_flow", "cash_flow_statement_missing"} & set(degraded)
        ):
            degraded.append("cash_flow_row")

        # Yields that were never MEASURED are unknown, not 0.0% "Low" (2026-12-21, SOC-IOS-3
        # / SOC-IOS-7): no displayed quarter has a cash-flow row (an empty, stale or failed
        # statement — the report drops this section for the same build), or the newest
        # measured quarter could not be priced and there is no current cap to fall back to.
        # The card then dashes its yields and keeps only a dilution verdict, as for a filer
        # with no safe currency rate; the degraded reasons above are unchanged.
        missing_for_yields = set(diag.missing_cash_flow_periods)
        measured_cash = [dp for dp in data_points if _cash_known(dp, missing_for_yields)]
        if yields_known and data_points and not measured_cash:
            logger.warning(
                "[soc-yields-unmeasured] ticker=%s step=summary: none of the %d displayed "
                "quarters has a cash-flow row — yields unknown, verdicts from the share count "
                "alone", ticker, len(data_points),
            )
            yields_known = False
        elif (
            yields_known and current_market_cap is None and measured_cash
            and measured_cash[-1].period in set(diag.unpriced_periods)
        ):
            logger.warning(
                "[soc-yields-unpriced] ticker=%s step=summary: the newest measured quarter %s "
                "has no market cap and there is no current cap — yields unknown, verdicts "
                "from the share count alone", ticker, measured_cash[-1].period,
            )
            yields_known = False
        # Points whose share count is the chart-only EPS estimate say so (SOC-B-4).
        estimated_periods = set(diag.estimated_share_periods)
        for dp in data_points:
            if dp.period in estimated_periods:
                dp.shares_estimated = True

        # Phase 3: build trailing-12-month summary
        missing_cf = set(diag.missing_cash_flow_periods)
        fallback_x4 = set(diag.ttm_fallback_periods)
        summary = self._build_summary(
            data_points, current_market_cap, missing_cash_flow_periods=missing_cf,
            ttm_fallback_periods=fallback_x4, ticker=ticker,
            estimated_share_periods=set(diag.estimated_share_periods),
            yields_known=yields_known,
            trailing_cash=diag.trailing_cash,
        )
        # Every dividend yield per share where the payments can be checked, else every one stays
        # cash over market cap (owner, 2026-12-25). A point with no cash-flow row stays unknown.
        per_share, summary.dividend_yield_basis = self._per_share_yields(
            ticker, profile, quote_data, dividend_events, traded_closes,
            [end for end, dp in zip(diag.period_ends, data_points) if _cash_known(dp, missing_cf)]
            if yields_known else [],
        )
        if per_share is not None:
            for end, dp in zip(diag.period_ends, data_points):
                dp.dividend_yield = per_share.by_end.get(end, dp.dividend_yield)
            summary.dividend_yield = per_share.now
            summary.total_yield = round(per_share.now + summary.buyback_yield, 2)
            fallback_x4 = set()             # its year of payments is whole: nothing is a quarter x4
        # How many of the newest points make up that trailing year (two half-years).
        trailing_points = (
            len(diag.trailing_cash.periods) if diag.trailing_cash is not None
            else _TRAILING_POINTS
        )

        # A spin-off inside the window makes every pre-spin historical cap too small
        # (FMP back-computes it from the spin-adjusted price series), so the older yields
        # the dividend verdict compares against are inflated by the spin factor. Asked only
        # when the RELATIVE verdict can run at all (the same inputs `_build_dividend_info`
        # uses): a trailing-twelve-month newest point and a positive baseline of enough
        # trailing-twelve-month points. Anything else runs the absolute ladder anyway, and
        # an unknown answer would degrade the build for nothing. Per share there is nothing to
        # ask: FMP lowers the old closes for a spin-off, and the payments are read from them.
        spinoff_in_window = False
        newest, baseline = self._verdict_points(
            data_points, missing_cf, fallback_x4, trailing_points
        )
        if (
            per_share is None
            and diag.oldest_period_end
            and newest is not None
            and newest.period not in fallback_x4
            and len(baseline) >= _MIN_BASELINE_POINTS
            and round(sum(dp.dividend_yield for dp in baseline) / len(baseline), 2) > 0
        ):
            checked = await self._spinoff_in_window(ticker, diag.oldest_period_end)
            if checked is None:
                # Unknown is NOT a spin-off: the relative verdict runs as it always did,
                # and the build stays out of the 24h tier so the next refresh re-checks.
                degraded.append("spinoff_check")
            spinoff_in_window = bool(checked)

        # Phase 4: build dividend info (optional)
        dividend_info = self._build_dividend_info(
            [],  # per-payment history is unlicensed; amounts come from `annual_ratios`
            summary.dividend_yield,
            summary.buyback_yield,
            summary.share_count_change,
            data_points=data_points,
            annual_ratios=self._dividends_on_sound_counts(
                annual_ratios, annual_share_counts, diag.quarters_by_year, ticker
            ),
            ex_dividend_dates=ex_dividend_dates,
            pays_common_dividend=pays_common_dividend,
            missing_cash_flow_periods=missing_cf,
            spinoff_in_window=spinoff_in_window,
            ttm_fallback_periods=fallback_x4,
            ticker=ticker,
            yields_known=yields_known,
            trailing_points=trailing_points,
            half_year_periods=diag.half_year_periods,
        )

        # Phase 5: `next_earnings` was stamped from the calendar slot right after the gather.

        response = SignalOfConfidenceResponse(
            symbol=ticker,
            data_points=data_points,
            summary=summary,
            dividend_info=dividend_info,
            reporting_currency=reporting_currency,
            currency_mixed=currency_mixed,
            degraded=list(degraded),
        )

        fund_shape = bool(
            raw_profile_is_fund
            and raw_income_answered_empty
            and raw_cashflow_answered_empty
            and raw_ratios_answered_list
            and not data_points
            and not degraded
        )
        if raw_profile_is_fund and not data_points and not fund_shape:
            # Diagnosable from logs alone: the profile says fund, but the empty build is
            # NOT admitted — a leg failed or answered something other than [].
            logger.info(
                "[fund-shape-refused] ticker=%s step=fund_check: the profile says fund but the "
                "empty build is not admitted (income answered []: %s, cash flow answered "
                "[]: %s, annual ratios answered a list: %s, degraded=%r) — it stays "
                "unpersisted",
                ticker, raw_income_answered_empty, raw_cashflow_answered_empty,
                raw_ratios_answered_list, degraded,
            )

        return _SocBuild(
            response=response,
            next_earnings=next_earnings,
            degraded=degraded,
            fund_shape=fund_shape,
        )

    async def _on_us_shares(
        self, ticker: str, income: List[Dict[str, Any]], ratios: List[Dict[str, Any]],
        annual_cashflow: List[Dict[str, Any]], company: Tuple[Dict[str, Any], ...],
        counted: Optional[WholeCount],
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool]:
        """(``income``, ``ratios``, checked): the quarterly and the annual rows of a foreign company with
        every share count, and every figure per share, on its US shares. FMP can count its ordinary
        shares in some rows and its US shares in others (`share_count_units`).

        The same rows when they count one kind of share, and when nothing proves that they do not. A row
        nobody can tell about has no count and no figure per share then, except for a zero.
        ``checked`` False: the company's reports could not be read this time."""
        if counted is not None and counted.changed is not None:
            # None of its reports says what its US share stands for today, so beside years they prove to
            # differ its quarters would be unknown. `own_count` puts those on today's US shares.
            return income, ratios, True
        own = counted.own_count if counted is not None else float     # a quarter it puts right is right
        quarters: Dict[Any, Optional[float]] = {}
        for row in income:
            count = (_positive_finite(row, "weightedAverageShsOut")
                     or self._eps_implied_shares(row, _SHARES_EPS_ESTIMATE_MIN))
            quarters.setdefault(iso_day(row.get("date")), count and own(count))
        readings = self._annual_count_readings(ratios, annual_cashflow)
        years: Dict[Any, Optional[float]] = {
            iso_day(row.get("date")): readings.get(year, [None])[0]
            for year, row in self._annual_rows_by_year(ratios).items()}
        for days in (quarters, years):
            days.pop(None, None)
        _count, _end, filer = newest_statement(income)
        (by_quarter, by_year), checked = await get_company_shares_service().share_factors(
            ticker, company=company, series=(quarters, years),
            cik=filer or next((row.get("cik") for row in company if row.get("cik")), None),
        )
        if symbol_key(ticker) in RATIO_CHANGES:
            # Its size beside the company's count tells which of five a quarter has, and nobody knows that one.
            by_quarter, by_year = dict.fromkeys(quarters), {}

        def on_us_shares(row: Dict[str, Any], factors: Dict[Any, Optional[float]]) -> Dict[str, Any]:
            factor = factors.get(iso_day(row.get("date")), 1.0)
            if factor == 1.0:
                return row
            count = _positive_finite(row, "weightedAverageShsOut")
            times = factor and factor * (own(count) / count if count else 1.0)
            per_share = {key: _safe_float(row, key) for key in _PER_SHARE_FIGURES}
            moved: Dict[str, Optional[float]] = {
                key: value and (value / times if times else None)
                for key, value in per_share.items() if value is not None}
            if count is not None:
                moved["weightedAverageShsOut"] = times and count * times
            return {**row, **moved, _COUNT_AS_SENT: count}

        if by_quarter or by_year:
            logger.warning(
                "[soc-share-units] ticker=%s step=shares: by the company's own reports FMP's statements "
                "do not count one kind of share — put on US shares: quarters %s; years %s", ticker,
                *(", ".join(f"{day} x{factor:.4g}" if factor else f"{day} unknown"
                            for day, factor in sorted(factors.items()) if factor != 1.0) or "none"
                  for factors in (by_quarter, by_year)))
        return ([on_us_shares(row, by_quarter) for row in income],
                [on_us_shares(row, by_year) for row in ratios], checked)

    async def _closes_by_date(
        self, ticker: str, from_date: str, to_date: str
    ) -> Dict[str, float]:
        """``{yyyy-MM-dd: split-adjusted close}``, or ``{}`` when the read failed: the historical
        market caps then stand as FMP sent them. Never raises, never a degraded reason."""
        try:
            rows = await self.fmp.get_historical_prices(ticker, from_date, to_date)
            if isinstance(rows, dict):
                rows = rows.get("historical")
            return _build_market_cap_lookup(_as_list(rows), ticker=ticker, field="close")
        except Exception as e:
            logger.warning(
                "[soc-closes-unavailable] ticker=%s step=closes: %s: %s — the share counts behind "
                "the historical market caps are not checked for this build",
                ticker, type(e).__name__, e,
            )
            return {}

    @staticmethod
    def _per_share_yields(
        ticker: str,
        profile: Dict[str, Any],
        quote: Dict[str, Any],
        events: Optional[List[AdjustmentEvent]],
        closes: Dict[str, float],
        ends: List[str],
    ) -> Tuple[Optional[PerShareYields], Optional[str]]:
        """``(the dividend yields per share, basis)``: today's and at each of ``ends``, or None when
        they cannot be checked (`per_share_dividend_yield`). ``basis`` is the summary's
        ``dividend_yield_basis``: "unread" when that is only because the price series of a payer
        could not be read this time."""
        paid = _positive_finite(profile, "lastDividend")
        if paid is None or not ends:
            return None, None
        if events is None or (events and not closes):
            logger.warning(
                "[soc-dividend-payments-unavailable] ticker=%s step=dividend_yield: the price "
                "series could not be read — every dividend yield is cash over market cap for "
                "this build, which is served from memory only, not persisted", ticker,
            )
            return None, "unread"
        price, before = _positive_finite(quote, "price"), _positive_finite(quote, "previousClose")
        if before is None:
            # The quote hides the day's change of a listing FMP marks inactive, and with it the close
            # before, until a trade shows (`price_service.profile_change_is_current`). FMP marks some
            # that trade on, and their card would change its way of counting with the hour it was
            # built. The profile row the quote is made from has both.
            price, change = _positive_finite(profile, "price"), _safe_float(profile, "change")
            before = max(price - change, 0.0) if price and change is not None else None
        try:
            yields, why = per_share_yields(
                events, closes,
                {end: _robust_market_cap_on(end, closes, ticker, what="close") for end in ends},
                paid, price, before,
            )
        except ValueError as e:             # a date in another shape: never the whole card
            yields, why = None, f"a date could not be read ({e})"
        if yields is None:
            logger.info(
                "[soc-dividend-yield-cash] ticker=%s step=dividend_yield: %s — every dividend "
                "yield is cash over market cap", ticker, why,
            )
        return yields, "per_share" if yields else None

    @staticmethod
    def _shares_behind(row: Any) -> Optional[float]:
        """The share count behind a quote or profile row's own market cap and price."""
        cap = _positive_finite(row, "marketCap", "mktCap")
        price = _positive_finite(row, "price")
        return cap / price if cap is not None and price is not None else None

    @staticmethod
    def _newest_currency_run(ticker: str, quarterly_cashflow: List[Any]) -> List[Any]:
        """The cash-flow rows since the filer last changed its reporting currency (2026-12-20).

        One older row in another currency left no single rate for the window, so every yield
        read "unknown" for years after the change, the trailing twelve months included. The
        rows before the change are dropped: their quarters read as not reported, never as
        amounts in the wrong currency. With fewer than `_TRAILING_POINTS` quarters since the
        change the list is returned as it came, and the yields stay unknown. A row that names
        no currency belongs to the run it sits in."""
        rows = [r for r in quarterly_cashflow if isinstance(r, dict)]
        rows.sort(key=lambda r: str(r.get("date") or ""), reverse=True)
        current: Optional[str] = None
        for row in rows:
            code = currency_code(row.get("reportedCurrency"))
            if code is None or code == current:
                continue
            if current is None:
                current = code
                continue
            cut = str(row.get("date") or "")
            run = [r for r in rows if str(r.get("date") or "") > cut]
            kept = len({str(r.get("date")) for r in run}) >= _TRAILING_POINTS
            logger.warning(
                "[soc-currency-change] ticker=%s: cash flow is in %s after %s and in %s up to it "
                "— %s", ticker, current, cut or "an undated row", code,
                "the older quarters are left out" if kept else
                "too few quarters since the change, so no yield can be published",
            )
            return run if kept else quarterly_cashflow
        return quarterly_cashflow

    @staticmethod
    def _charted_currencies(quarterly_cashflow: List[Any]) -> Set[str]:
        """The ISO codes the cash-flow rows the chart reads (`_rows_the_chart_reads`) state; a
        row that states none adds nothing. ONE reading for the label and the mixed flag."""
        rows = _rows_the_chart_reads([r for r in quarterly_cashflow if isinstance(r, dict)])
        return statement_currencies(rows)

    @classmethod
    def _currency_mixed(cls, quarterly_cashflow: List[Any]) -> bool:
        """True when the charted rows state two or more currencies (2026-12-22): a filer under
        `_TRAILING_POINTS` quarters past a change keeps both runs (`_newest_currency_run`), so
        no one label fits every bar. `_reporting_currency` is then None, and the readers print
        the amounts with NO currency symbol — None alone also means "no code", which keeps "$"."""
        return len(cls._charted_currencies(quarterly_cashflow)) > 1

    @classmethod
    def _reporting_currency(cls, ticker: str, quarterly_cashflow: List[Any]) -> Optional[str]:
        """The one ISO code of the cash-flow rows the chart reads (`_rows_the_chart_reads`),
        or None when none says or they disagree (logged; `_currency_mixed` tells the two apart)."""
        codes = cls._charted_currencies(quarterly_cashflow)
        if len(codes) == 1:
            return next(iter(codes))
        if codes:
            logger.info(
                "[soc-currency-mixed] ticker=%s: the charted cash-flow rows report in %s — "
                "no single currency label", ticker, ", ".join(sorted(codes)),
            )
        return None

    async def _statement_currency_cap_rate(
        self, ticker: str, profile: Dict[str, Any], quarterly_cashflow: List[Any],
        *, profile_failed: bool = False, quote: Any = None, counted: Optional[WholeCount] = None,
    ) -> Tuple[Optional[float], bool]:
        """``(rate, failed)``: what a trading-currency market cap is multiplied by to be in the
        currency of the cash-flow rows the yields are summed from.

        ``(1.0, False)`` when the two match or either is unknown. They differ → one
        `/key-metrics-ttm` call for FMP's own cap in the reporting currency
        (`statement_currency_rate`); ``None`` when that gives no safe rate — the yields are
        then unknown. ``failed`` is True only when the call failed transiently (the build must
        not be persisted); a usable answer with no cap, or a permanent refusal, is not.
        ``counted``: the company's own share count, as the caller's cap has it.
        """
        rows = [r for r in quarterly_cashflow if isinstance(r, dict)]
        # Only the rows the yields can read: an older currency change must not cost them.
        rows.sort(key=lambda r: str(r.get("date") or ""), reverse=True)
        rows = rows[:_BUYBACK_CHECK_WINDOW_ROWS]
        # A profile that FAILED says nothing about the trading currency (2026-12-21,
        # SOC-B-2): the quote's code stands in when it has one; with neither, a filer whose
        # statements are in one non-USD code cannot be priced in it — no yield (the build is
        # already degraded by the profile). A profile that ANSWERED without a currency keeps
        # the same-currency reading, as before.
        if trading_currency(profile) is None:
            quote_row = quote if isinstance(quote, dict) else {}
            if trading_currency(quote_row) is not None:
                profile = {"currency": quote_row.get("currency"), "price": quote_row.get("price"),
                           "marketCap": quote_row.get("marketCap")}
            elif profile_failed:
                codes = statement_currencies(rows)
                if len(codes) == 1 and codes != {"USD"}:
                    logger.warning(
                        "[soc-currency-unknown] ticker=%s step=profile: the profile failed and "
                        "the statements are in %s — the trading currency is unknown, so no "
                        "yield is published; this build is served from memory only",
                        ticker, next(iter(codes)),
                    )
                    return None, True
        if not currencies_differ(profile, rows):
            return 1.0, False
        failed = False
        try:
            key_metrics = await self.fmp.get_key_metrics_ttm(ticker)
            if not isinstance(key_metrics, list):
                raise TypeError(f"expected a list, got {type(key_metrics).__name__}")
        except Exception as e:
            failed = not isinstance(e, FMPNotEntitledException)
            logger.warning(
                "[soc-currency-rate-unavailable] ticker=%s step=key_metrics_ttm: %s: %s — the "
                "market cap cannot be put in the statements' currency, so no yield is "
                "published%s", ticker, type(e).__name__, e,
                "; this build is served from memory only, not persisted" if failed else "",
            )
            key_metrics = []
        if counted is not None and counted.us_shares:
            # FMP's two caps give the rate only while they count the same shares, and a foreign
            # company's can be wrong in the profile alone: 138 yen to the dollar at Sumitomo, for 163.
            whole = await get_company_shares_service().company_rows(
                ticker, profile=profile, key_metrics=next(iter(key_metrics), None), reported=rows)
            profile, key_metrics = whole.profile, whole.key_metrics
        return statement_currency_rate(profile, rows, key_metrics, ticker=ticker), failed

    async def _spinoff_in_window(self, ticker: str, oldest_period_end: str) -> Optional[bool]:
        """TRI-STATE: True when an adjustment the classifier could not name as a split (a
        spin-off) took effect after ``oldest_period_end``, False when the window was
        derived and holds none, **None when it could not be derived** (a price leg 429'd,
        timed out or came back short — or the call raised).

        ⚠️ Never `has_unclassified_adjustment` here. That method fails CLOSED (True) for
        the 13F magnitude backstop, and reading its "could not look" as "a spin-off
        happened" zeroed the baseline, so the absolute ladder ran on the T12M: a steady
        0.4% payer (AAPL-shaped) read red "Low" instead of "Fair", a 3% payer "High", and
        nothing marked the build degraded, so it was persisted for a day (round-2 R20).
        The caller keeps the relative verdict on None and marks the build degraded.
        """
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        try:
            from_date, to_date = window_for_range(oldest_period_end, today_str)
            answer = await corporate_actions_source(self).unclassified_adjustment_or_none(
                ticker, from_date, to_date,
                effective_from=oldest_period_end, effective_to=today_str,
            )
        except Exception as e:
            logger.warning(
                "[soc-spinoff-check-unavailable] ticker=%s step=spinoff_check: %s: %s — "
                "the window %s..%s could not be checked; the relative dividend verdict "
                "runs and the build is served from memory only, not persisted",
                ticker, type(e).__name__, e, oldest_period_end, today_str,
            )
            return None
        if answer is None:
            logger.warning(
                "[soc-spinoff-check-unavailable] ticker=%s step=spinoff_check: the price "
                "series for %s..%s could not be derived — NOT read as a spin-off; the "
                "relative dividend verdict runs and the build is served from memory only, "
                "not persisted",
                ticker, oldest_period_end, today_str,
            )
            return None
        return bool(answer)

    # ── Buybacks against the SEC filing ───────────────────────────

    async def _verify_buybacks(
        self,
        ticker: str,
        quarterly_cashflow: List[Dict[str, Any]],
        profile: Dict[str, Any],
    ) -> Tuple[Dict[str, float], bool]:
        """``({cash-flow row day: corrected buyback dollars}, check_failed)``.

        SEC is asked only when a row the chart can READ carries a buyback
        (`_BUYBACK_CHECK_WINDOW_ROWS`), so a company with none there (TSLA; AMZN, whose
        last buybacks are 2022 rows past the window) never calls SEC and never degrades.
        ``check_failed`` is True when the check could not be made: SEC failed or ran past
        `_BUYBACK_CHECK_TIMEOUT_SECONDS` with no cached filing data of at most 30 days, or
        cached data was all there was and it ends before a quarter it left unverified. The
        build is then served from memory only and the report refuses the section, like any
        failed leg. A company SEC holds no data for (a foreign filer, no CIK) and a check
        switched off (no usable User-Agent) keep FMP's figures and are NOT failures — they
        are steady states, and degrading them would keep those reports out of every shared
        cache for good.
        """
        rows = [r for r in quarterly_cashflow if isinstance(r, dict)]
        if not any(
            _is_outflow(r.get("commonStockRepurchased")) for r in _rows_the_chart_reads(rows)
        ):
            return {}, False
        if not user_agent_configured():
            _log_buyback_check_off()
            return {}, False
        cik = next(
            (c for c in (normalize_cik(r.get("cik")) for r in rows) if c), None
        ) or normalize_cik(profile.get("cik"))
        if cik is None:
            logger.info(
                "[soc-buyback-check-skipped] ticker=%s step=buyback_check: no CIK on the "
                "cash-flow rows or the profile — buybacks charted as FMP sends them",
                ticker,
            )
            return {}, False
        newest = max((str(r.get("date") or "") for r in rows), default="") or None

        # Shielded: a check that runs past the bound keeps going in the background and fills
        # the SEC cache for the next build, instead of being cancelled half-fetched.
        task = asyncio.ensure_future(
            get_sec_concept_service().get_concepts(
                cik, SEC_BUYBACK_TAGS, newest_period_end=newest
            )
        )
        try:
            sec = await asyncio.wait_for(
                asyncio.shield(task), timeout=_BUYBACK_CHECK_TIMEOUT_SECONDS
            )
        except SECConfigException:
            _log_buyback_check_off()
            return {}, False
        except asyncio.TimeoutError:
            # SEC is slow, not failed: the service's own stale fallback runs only once a
            # fetch has FAILED (its read timeout is 20 s), so ask the cache directly.
            sec = await self._cached_buyback_concepts(ticker, cik)
            if sec is None:
                logger.warning(
                    "[soc-buyback-check-unavailable] ticker=%s cik=%s step=buyback_check: "
                    "SEC did not answer within %ss and no cached filing data of at most 30 "
                    "days is left — buybacks charted as FMP sends them; this build is served "
                    "from memory only, not persisted",
                    ticker, cik, _BUYBACK_CHECK_TIMEOUT_SECONDS,
                )
                return {}, True
        except SECException as e:
            logger.warning(
                "[soc-buyback-check-unavailable] ticker=%s cik=%s step=buyback_check: %s: %s "
                "— no cached SEC data either; buybacks charted as FMP sends them; this build "
                "is served from memory only, not persisted",
                ticker, cik, type(e).__name__, e,
            )
            return {}, True
        except Exception as e:  # an unexpected failure must not take the chart down
            logger.error(
                "[soc-buyback-check-error] ticker=%s cik=%s step=buyback_check: %s: %s — "
                "buybacks charted as FMP sends them; this build is served from memory only, "
                "not persisted",
                ticker, cik, type(e).__name__, e, exc_info=True,
            )
            return {}, True
        finally:
            if not task.done():
                task.add_done_callback(_retrieve_task_exception)

        facts = SecBuybackFacts.from_concepts(sec.concepts)
        overrides, checks = buyback_overrides(rows, facts)
        unverified: List[str] = []
        for day, check in checks:
            if check.outcome == "corrected":
                logger.info(
                    "[soc-buyback-corrected] ticker=%s cik=%s date=%s step=buyback_check: "
                    "charted %.1fM — %s",
                    ticker, cik, day, check.dollars / 1e6, check.detail,
                )
            elif check.outcome in ("mismatch", "sec_higher"):
                logger.warning(
                    "[soc-buyback-sec-%s] ticker=%s cik=%s date=%s step=buyback_check: %s",
                    check.outcome.replace("_", "-"), ticker, cik, day, check.detail,
                )
            elif check.outcome == "unverified":
                unverified.append(day)
        if unverified:
            logger.info(
                "[soc-buyback-unverified] ticker=%s cik=%s step=buyback_check: %d quarter(s) "
                "(%s) have no SEC repurchase figure to compare — kept as FMP sends them",
                ticker, cik, len(unverified), ", ".join(unverified),
            )
        if sec.stale:
            # Cached data that ends BEFORE a quarter it left unverified could not check that
            # quarter at all — fresh data would have had its 10-Q. That is a failed check,
            # not a steady state: memory only, and the report refuses it.
            covered = facts.newest_end
            uncovered = [
                day for day in unverified
                if covered is not None
                and (d := _day(day)) is not None
                and (d.date() - covered).days > _BUYBACK_COVERAGE_SLACK_DAYS
            ]
            if uncovered:
                logger.warning(
                    "[soc-buyback-check-stale-gap] ticker=%s cik=%s step=buyback_check: SEC "
                    "was unavailable and the cached filing data (through %s) has no figure "
                    "for %s — buybacks charted as FMP sends them; this build is served from "
                    "memory only, not persisted",
                    ticker, cik, covered.isoformat(), ", ".join(uncovered),
                )
                return overrides, True
            logger.info(
                "[soc-buyback-check-stale] ticker=%s cik=%s step=buyback_check: SEC was "
                "unavailable — checked against cached filing data instead",
                ticker, cik,
            )
        return overrides, False

    async def _cached_buyback_concepts(self, ticker: str, cik: str) -> Any:
        """The SEC concept cache alone (no SEC call), bounded; None when it holds no usable
        answer or cannot be read."""
        try:
            return await asyncio.wait_for(
                get_sec_concept_service().get_cached_concepts(cik, SEC_BUYBACK_TAGS),
                timeout=_BUYBACK_CACHE_READ_TIMEOUT_SECONDS,
            )
        except Exception as e:  # incl. the timeout: the caller degrades on None
            logger.warning(
                "[soc-buyback-cache-read-failed] ticker=%s cik=%s step=buyback_check: %s: %s",
                ticker, cik, type(e).__name__, e,
            )
            return None

    # ── Per-quarter data points ───────────────────────────────────

    def _build_data_points(
        self,
        cashflow_records: List[Dict[str, Any]],
        income_records: List[Dict[str, Any]],
        current_market_cap: Optional[float],
        mcap_by_date: Optional[Dict[str, float]] = None,
        ticker: str = "",
        pays_common_dividend: Optional[bool] = None,
        dividend_by_year: Optional[Dict[str, float]] = None,
        buyback_override: Optional[Dict[str, float]] = None,
    ) -> List[SignalOfConfidenceDataPointSchema]:
        """The points of `_build_quarters`, without its diagnostics (callers that only
        chart). The builder uses `_build_quarters` so the gaps reach its degraded gate."""
        points, _diag = self._build_quarters(
            cashflow_records,
            income_records,
            current_market_cap,
            mcap_by_date,
            ticker,
            pays_common_dividend=pays_common_dividend,
            dividend_by_year=dividend_by_year,
            buyback_override=buyback_override,
        )
        return points

    @staticmethod
    def _gate_cash_flow_row(
        cf_rec: Dict[str, Any],
        quarter_pays: Optional[bool],
        ticker: str,
        date: str,
        *,
        buyback_override: Optional[float] = None,
    ) -> Tuple[Optional[float], float, bool]:
        """``(dividend_dollars | None, buyback_dollars, payer_line_missing)`` for one
        cash-flow row, both amounts as positive dollars.

        ``buyback_override`` is the SEC-checked figure for this row (`_verify_buybacks`). It
        can only LOWER FMP's: the check never raises a figure, and this gate holds that
        even if a caller passes a higher one.

        The dividend gates, in order:
        * `commonDividendsPaid` is the /stable field; legacy `dividendsPaid` only when that
          KEY is absent (a present 0 is a real zero); `netDividendsPaid` — common PLUS
          preferred — only for a known payer, because on a non-payer it charts preferred
          coupons as a common dividend.
        * Outflow sign, mirroring the buyback gate: a positive value is not a dividend (a
          reclass, a refund, a sign error), and neither is any value at all when the
          per-share record says the company pays no common dividend in this fiscal year.
        Run over EVERY row a trailing window touches — not only the displayed quarters —
        so a trailing sum can never add back a line the displayed bar would have refused.
        """
        dividends_paid_raw = _safe_float(cf_rec, "commonDividendsPaid")
        common_absent = cf_rec.get("commonDividendsPaid") is None
        if dividends_paid_raw is None and common_absent:
            dividends_paid_raw = _safe_float(cf_rec, "dividendsPaid")
        if (
            dividends_paid_raw is None
            and quarter_pays is True
            and common_absent
            and cf_rec.get("dividendsPaid") is None
        ):
            dividends_paid_raw = _safe_float(cf_rec, "netDividendsPaid")

        if quarter_pays is False:
            dividends_paid_raw = None
        elif dividends_paid_raw is not None and dividends_paid_raw >= 0:
            if dividends_paid_raw > 0:
                logger.info(
                    "[soc-dividend-sign] %s %s: dividend line %.0f is not an outflow "
                    "— charted as 0",
                    ticker or "?", date, dividends_paid_raw,
                )
            dividends_paid_raw = None
        # A known payer whose row carries no usable line: a data gap, not a measurement.
        missing_line = dividends_paid_raw is None and quarter_pays is True

        dividend = abs(dividends_paid_raw) if dividends_paid_raw else None

        # Buyback: commonStockRepurchased is negative when buying back; positive or zero
        # is issuance or nothing.
        repurchased_raw = _safe_float(cf_rec, "commonStockRepurchased")
        buyback = abs(repurchased_raw) if (repurchased_raw is not None and repurchased_raw < 0) else 0.0
        if (
            buyback_override is not None
            and not isinstance(buyback_override, bool)
            and math.isfinite(buyback_override)
        ):
            buyback = min(buyback, max(0.0, float(buyback_override)))
        return dividend, buyback, missing_line

    @staticmethod
    def _is_consecutive_window(dates: List[str]) -> bool:
        """True when ``dates`` (ascending period ends) are back-to-back fiscal quarters —
        see `_TTM_GAP_MIN_DAYS` / `_TTM_GAP_MAX_DAYS` / `_TTM_SPAN_MAX_DAYS`."""
        days = [_day(d) for d in dates]
        if any(d is None for d in days):
            return False
        for prev, cur in zip(days, days[1:]):
            gap = (cur - prev).days
            if gap < _TTM_GAP_MIN_DAYS or gap > _TTM_GAP_MAX_DAYS:
                return False
        return (days[-1] - days[0]).days <= _TTM_SPAN_MAX_DAYS

    @staticmethod
    def _proven_spans(
        cf_by_date: Dict[str, Dict[str, Any]], annual_cashflow: Any,
    ) -> Dict[str, bool]:
        """``{cash-flow date: covers six months}`` for the rows that end ~six months after the
        one before them in a fiscal year whose ANNUAL statement is on file. If the year's rows
        add up to the annual figures, nothing is missing and those rows are half-years; if they
        fall short by about the quarters the gaps could hide, they are quarters. Growth and
        season cannot blur it: both sides are the same year. A date is absent when the year is
        not comparable (no annual row, another currency, lines blank or restated)."""
        rows = sorted((day, d) for d in cf_by_date if (day := _day(d)) is not None)
        proven: Dict[str, bool] = {}
        for annual in _as_list(annual_cashflow):
            end = _day(str(annual.get("date") or "")[:10])
            if end is None:
                continue
            year = [
                (day, d) for day, d in rows
                if -_CF_DATE_TOLERANCE_DAYS <= (end - day).days < 365 - _TTM_GAP_MIN_DAYS // 2
            ]
            if not year or abs((end - year[-1][0]).days) > _CF_DATE_TOLERANCE_DAYS:
                continue
            gaps = [
                (day - before).days for before, (day, _d) in
                zip([end - timedelta(days=365)] + [day for day, _d in year], year)
            ]
            long = [
                d for gap, (_day_, d) in zip(gaps, year)
                if _HALF_YEAR_GAP_MIN_DAYS <= gap <= _HALF_YEAR_GAP_MAX_DAYS
            ]
            if not long or any(
                gap > _TTM_GAP_MAX_DAYS and d not in long for gap, (_day_, d) in zip(gaps, year)
            ):
                continue
            parts = [cf_by_date[d] for _day_, d in year]
            codes = {currency_code(r.get("reportedCurrency")) for r in [annual, *parts]} - {None}
            if len(codes) > 1:
                continue
            whole = short = 0
            for line in _YEAR_SUM_LINES:
                total = _safe_float(annual, line)
                values = [_safe_float(r, line) for r in parts]
                if not total or not all(values):     # 0 is FMP's blank
                    continue
                share = sum(values) / total
                if abs(share - 1.0) <= _YEAR_SUM_TOLERANCE:
                    whole += 1
                elif share < 1.0 - len(long) / 8.0:  # nearer a quarter per gap missing than none
                    short += 1
            if whole >= 2 and whole > short:
                proven.update((d, True) for d in long)
            elif short > whole:
                proven.update((d, False) for d in long)
        return proven

    @staticmethod
    def _opens_after_last_close(rows: List[Dict[str, Any]], i: int) -> bool:
        """True when ``rows[i]`` (cash-flow rows, oldest first), ~six months after ``rows[i-1]``,
        is a six-month report and not a quarter whose neighbour is missing: nothing lies between
        the two (`_HALF_OPENING_CASH_TOLERANCE`) and the row holds about two quarters of
        depreciation (`_HALF_DEPRECIATION_MIN_RATIO`). Asked only of the row right after quarterly
        ones, which are the yardstick; anything blank, or in two currencies, is False."""
        row, before = rows[i], rows[i - 1]
        opening = _safe_float(row, "cashAtBeginningOfPeriod")
        closing = _safe_float(before, "cashAtEndOfPeriod")
        if not opening or not closing or closing < 0:        # 0 is FMP's blank
            return False
        if abs(opening / closing - 1.0) > _HALF_OPENING_CASH_TOLERANCE:
            return False
        quarters = [before]
        for j in range(i - 1, max(0, i - _TRAILING_POINTS), -1):
            gap = (_day(rows[j]["date"]) - _day(rows[j - 1]["date"])).days
            if not _TTM_GAP_MIN_DAYS <= gap <= _TTM_GAP_MAX_DAYS:
                break
            quarters.append(rows[j - 1])
        if len(quarters) < 2:
            return False
        codes = {currency_code(r.get("reportedCurrency")) for r in [row, *quarters]} - {None}
        line = "depreciationAndAmortization"
        own, theirs = _safe_float(row, line), [_safe_float(r, line) for r in quarters]
        if len(codes) > 1 or not own or not all(t and t > 0 for t in theirs):
            return False
        return own / (sum(theirs) / len(theirs)) >= _HALF_DEPRECIATION_MIN_RATIO

    @staticmethod
    def _stretches(days: List[datetime]) -> List[Tuple[int, int, int]]:
        """``(first row, last row, six-month gaps)`` of each run of rows with no quarter-length
        gap. A run that starts right after a quarter leaves out the row it starts from: that
        row stands three months after another, so it is a quarter."""
        gaps = [(b - a).days for a, b in zip(days, days[1:])]
        out, start = [], 0
        while start < len(gaps):
            if gaps[start] <= _TTM_GAP_MAX_DAYS:
                start += 1
                continue
            end = start
            while end < len(gaps) and gaps[end] > _TTM_GAP_MAX_DAYS:
                end += 1
            found = sum(
                _HALF_YEAR_GAP_MIN_DAYS <= g <= _HALF_YEAR_GAP_MAX_DAYS for g in gaps[start:end]
            )
            out.append((start + 1 if start else 0, end, found))
            start = end
        return out

    @classmethod
    def _half_year_dates(
        cls,
        cf_by_date: Dict[str, Dict[str, Any]], income_by_date: Dict[str, Dict[str, Any]],
        annual_cashflow: Optional[List[Dict[str, Any]]] = None,
    ) -> Set[str]:
        """The period ends whose row covers SIX months (2026-12-20): FMP sends a half-year
        filer's halves as "quarters" labelled Q2 and Q4, and a quarterly filer with missing
        quarters leaves the same dates.

        The annual cash-flow statement decides where it can (`_proven_spans`). The first row of a
        year in progress that stands six months after quarterly ones is settled by its own opening
        cash and size (`_opens_after_last_close`). Any other row (a later one of that year, a
        year before the annual history) follows the nearest judged row of its own stretch. A stretch with no judged row goes by the dates of BOTH
        statements together, so a quarter one of them lacks is not read as a half-year (dates
        within `_CF_DATE_TOLERANCE_DAYS` are one period): half-years when it shows
        `_HALF_YEAR_MIN_GAPS` six-month gaps and no row is labelled Q1 or Q3, else quarters. A
        missing half (a ~365-day gap) does not end a stretch."""
        judged = cls._proven_spans(cf_by_date, annual_cashflow)
        cf_rows = sorted((day, d) for d in cf_by_date if (day := _day(d)) is not None)
        ordered = [{**cf_by_date[d], "date": d} for _day_, d in cf_rows]
        for first, last, _found in cls._stretches([day for day, _d in cf_rows]):
            run = cf_rows[first:last + 1]
            if (
                first and run[0][1] not in judged
                and _HALF_YEAR_GAP_MIN_DAYS
                <= (run[0][0] - cf_rows[first - 1][0]).days <= _HALF_YEAR_GAP_MAX_DAYS
                and cls._opens_after_last_close(ordered, first)
            ):
                judged[run[0][1]] = True
            known = [(day, judged[d]) for day, d in run if d in judged]
            if known:
                for day, d in run:
                    judged.setdefault(d, min(known, key=lambda k: abs((k[0] - day).days))[1])
        half: Set[str] = {d for d, six_months in judged.items() if six_months}

        periods: List[Tuple[datetime, List[str]]] = []
        for date in sorted(set(cf_by_date) | set(income_by_date)):
            day = _day(date)
            if day is None:
                continue
            if periods and (day - periods[-1][0]).days <= _CF_DATE_TOLERANCE_DAYS:
                periods[-1][1].append(date)
            else:
                periods.append((day, [date]))
        for first, last, found in cls._stretches([day for day, _dates in periods]):
            dates = [d for _day_, same in periods[first:last + 1] for d in same]
            if found < _HALF_YEAR_MIN_GAPS or any(d in judged for d in dates):
                continue
            labels = {
                str((statement.get(d) or {}).get("period") or "").strip().upper()
                for d in dates for statement in (income_by_date, cf_by_date)
            }
            if not labels & {"Q1", "Q3"}:            # a half-year never ends there
                half.update(dates)
        return half

    @staticmethod
    def _trailing_rows(dates: List[str], i: int, half: Set[str]) -> Tuple[List[str], int]:
        """``(rows, quarters covered)``: the back-to-back rows ending at ``dates[i]``, newest
        first, that fit in twelve months. Each row must start where the one before it ends: a
        half-year ~six months after it, a quarter ~three."""
        rows, covered = [dates[i]], 2 if dates[i] in half else 1
        while i > 0:
            cur, prev = _day(dates[i]), _day(dates[i - 1])
            low, high = (
                (_HALF_YEAR_GAP_MIN_DAYS, _HALF_YEAR_GAP_MAX_DAYS) if dates[i] in half
                else (_TTM_GAP_MIN_DAYS, _TTM_GAP_MAX_DAYS)
            )
            if cur is None or prev is None or not low <= (cur - prev).days <= high:
                break
            i -= 1
            length = 2 if dates[i] in half else 1
            if covered + length > _TRAILING_POINTS:
                break
            covered += length
            rows.append(dates[i])
        return rows, covered

    @classmethod
    def _on_ratio_of_today(cls, row: Dict[str, Any], counted: WholeCount) -> Dict[str, Any]:
        """A quarter's income ``row`` of a company whose US share has changed, its share count and its EPS
        per US share of today. FMP can divide some quarters once more than others, and `_judge_share_counts`
        takes such a one, or a right one between two, for an artifact unless the rounded EPS agrees. Without a
        count the EPS says which it is per: the newest quarter's dot is worked out of it."""
        sent, eps = _positive_finite(row, "weightedAverageShsOut"), _safe_float(row, "eps")
        count = sent or cls._eps_implied_shares(row, _SHARES_EPS_ESTIMATE_MIN)
        if count is None:
            return row
        own = counted.own_count(count)
        return {**row, "weightedAverageShsOut": sent and own, "eps": eps and eps * count / own}

    @staticmethod
    def _eps_implied_shares(
        rec: Any, min_eps: float = _SHARES_EPS_MIN, income: str = "netIncome",
    ) -> Optional[float]:
        """``|netIncome / eps|`` — the share count the row's own EPS implies — or None when
        EPS is too coarse to imply one (|EPS| < ``min_eps``), the two disagree in sign, or
        either is missing / zero / non-finite.

        ⚠️ BIASED, never a count by itself: basic EPS is struck after preferred dividends
        (a profitable preferred issuer's figure reads HIGH, a loss-maker's LOW — BAC / KEY
        ran 0.88-1.13x live) and rounded to cents. Comparisons against a count go through
        the neighbours' range or `_like_for_like_count`."""
        if not isinstance(rec, dict):
            return None
        net_income = _safe_float(rec, income)
        eps = _safe_float(rec, "eps")
        if net_income is None or eps is None or net_income == 0 or abs(eps) < min_eps:
            return None
        if (net_income > 0) != (eps > 0):
            return None
        implied = abs(net_income / eps)
        return implied if math.isfinite(implied) and implied > 0 else None

    @classmethod
    def _like_for_like_count(
        cls, rec: Any, anchor_rec: Any, anchor_count: Optional[float]
    ) -> Optional[float]:
        """The quarter's count as its own EPS puts it, LIKE WITH LIKE: its implied count
        scaled by the anchor quarter's reported-to-implied ratio,
        ``implied × anchor_count / implied_anchor``. Whatever sits between net income and
        EPS (preferred dividends, minority income) biases both rows the same way and
        cancels (final review 2026-10-08: the raw implied count turned a real -7% tender
        into "Diluting" and erased a real +10% issuance). They do not cancel when they move
        (TD's preferred dividends double every second quarter: 3% too many shares), so income
        after them is read where both rows give it (``bottomLineNetIncome``).

        None unless both rows' |EPS| is at least `_SHARES_EPS_ESTIMATE_MIN` and the result
        lands within `_SHARES_ESTIMATE_BAND` of ``anchor_count`` — a figure further out is
        not one this ratio can vouch for."""
        if anchor_count is None or not anchor_count > 0 or not math.isfinite(anchor_count):
            return None
        for income in ("bottomLineNetIncome", "netIncome"):
            implied = cls._eps_implied_shares(rec, _SHARES_EPS_ESTIMATE_MIN, income)
            implied_anchor = cls._eps_implied_shares(anchor_rec, _SHARES_EPS_ESTIMATE_MIN, income)
            if implied is not None and implied_anchor is not None:
                break
        else:
            return None
        estimate = implied * anchor_count / implied_anchor
        if not math.isfinite(estimate) or estimate <= 0:
            return None
        if abs(estimate / anchor_count - 1.0) > _SHARES_ESTIMATE_BAND:
            return None
        return estimate

    @classmethod
    def _unreported_newest_count(
        cls,
        quarters: List[Tuple[str, str, Dict[str, Any]]],
        newest_date: str,
        share_glitches: Dict[str, _ShareGlitch],
    ) -> Optional[float]:
        """A count for a newest quarter FMP sent as 0 / null / missing, or None.

        Anchored on the newest REPORTED quarter before it — not refused, at most
        `_SHARES_ANCHOR_MAX_DAYS` back: its like-for-like EPS count against that quarter
        (`_like_for_like_count`, which cancels the preferred / minority bias); only when the
        anchor's own EPS is unusable, the raw EPS-implied count, under the same |EPS| floor
        and band. Anything else is None — the point then ships as not reported."""
        ordered = sorted(quarters, key=lambda q: str(q[0]))
        index = next((k for k, q in enumerate(ordered) if q[0] == newest_date), None)
        newest_day = _day(newest_date)
        if index is None or newest_day is None:
            return None
        newest_rec = ordered[index][2]
        for k in range(index - 1, -1, -1):
            date, _label, rec = ordered[k]
            day = _day(date)
            if day is None:
                continue
            if (newest_day - day).days > _SHARES_ANCHOR_MAX_DAYS:
                return None
            count = _safe_float(rec, "weightedAverageShsOut")
            if count is None or count <= 0 or date in share_glitches:
                continue
            like = cls._like_for_like_count(newest_rec, rec, count)
            if like is not None:
                return like
            if cls._eps_implied_shares(rec, _SHARES_EPS_ESTIMATE_MIN) is None:
                raw = cls._eps_implied_shares(newest_rec, _SHARES_EPS_ESTIMATE_MIN)
                if raw is not None and abs(raw / count - 1.0) <= _SHARES_ESTIMATE_BAND:
                    return raw
            return None
        return None

    @classmethod
    def _per_share_currency(
        cls, annual_ratios: Any, years: List[str], ticker: str = "",
    ) -> Optional[str]:
        """The one ``reportedCurrency`` of the annual ratio rows behind ``years`` (the per-share
        dividends shown), or None when none says or they disagree (2026-12-21, SOC-IOS-1)."""
        by_year = cls._annual_rows_by_year(annual_ratios)
        codes = statement_currencies([by_year[y] for y in years if y in by_year])
        if len(codes) == 1:
            return next(iter(codes))
        if codes:
            logger.info(
                "[soc-per-share-currency-mixed] ticker=%s: the per-share dividends are in %s "
                "— no single currency label", ticker or "?", ", ".join(sorted(codes)),
            )
        return None

    @staticmethod
    def _annual_rows_by_year(rows: Any) -> Dict[str, Dict[str, Any]]:
        """``{fiscal_year: row}`` for annual statement rows: a row whose ``period`` is
        present and not ``FY`` is skipped (a quarter is not the year), and two rows for one
        fiscal year keep the later ``date`` (the `_annual_dividend_map` rule)."""
        out: Dict[str, Dict[str, Any]] = {}
        if not isinstance(rows, list):
            return out
        for row in rows:
            if not isinstance(row, dict):
                continue
            period = str(row.get("period") or "").strip().upper()
            if period and period != "FY":
                continue
            year = annual_fiscal_year(row)
            if len(year) != 4 or not year.isdigit():
                continue
            date = str(row.get("date") or "")[:10]
            kept = out.get(year)
            if kept is not None and date <= str(kept.get("date") or "")[:10]:
                continue
            out[year] = row
        return out

    @classmethod
    def _annual_share_counts(cls, annual_ratios: Any, annual_cashflow: Any) -> Dict[str, float]:
        """``{fiscal_year: annual weighted-average share count}``, with no extra call: FMP's
        annual `ratios` per-share figures are that year's statement totals over that count,
        so the annual cash-flow statement's totals divided by them give it back exactly
        (CRWV FY2025: operating cash flow 3,058M / 7.0299 per share = net income -1,167M /
        -2.6828 = 435,000,000 — the very figure FMP copied into its Q4 2025 row).

        A year is left out unless at least one pair is usable and every usable pair agrees
        within 0.5% — never a guess."""
        return {
            year: sum(counts) / len(counts)
            for year, counts in cls._annual_count_readings(annual_ratios, annual_cashflow).items()
            if max(counts) / min(counts) - 1.0 <= 0.005
        }

    @classmethod
    def _annual_count_readings(cls, annual_ratios: Any, annual_cashflow: Any) -> Dict[str, List[float]]:
        """``{fiscal_year: the count by each usable pair}``, the operating cash flow's first: its total
        and its figure per share are of one statement, while net income can differ between two."""
        ratios_by_year = cls._annual_rows_by_year(annual_ratios)
        cashflow_by_year = cls._annual_rows_by_year(annual_cashflow)
        out: Dict[str, List[float]] = {}
        for year, ratio_row in ratios_by_year.items():
            cash_row = cashflow_by_year.get(year)
            if cash_row is None:
                continue
            counts: List[float] = []
            for total_key, per_share_key in (
                ("operatingCashFlow", "operatingCashFlowPerShare"),
                ("netIncome", "netIncomePerShare"),
            ):
                total = _safe_float(cash_row, total_key)
                per_share = _safe_float(ratio_row, per_share_key)
                if total is None or per_share is None or total == 0 or abs(per_share) < 1e-6:
                    continue
                if (total > 0) != (per_share > 0):
                    continue
                count = total / per_share
                if math.isfinite(count) and count > 0:
                    counts.append(count)
            if counts:
                out[year] = counts
        return out

    @classmethod
    def _judge_share_counts(
        cls,
        quarters: List[Tuple[str, str, Dict[str, Any]]],
        annual_share_counts: Optional[Dict[str, float]] = None,
    ) -> Tuple[Dict[str, _ShareGlitch], Optional[str]]:
        """``({period_end: _ShareGlitch}, annual_year_needed)``: the quarters whose
        ``weightedAverageShsOut`` is a one-quarter vendor artifact rather than the quarter's
        count (`_share_count_glitches` is this half alone), and the fiscal year of the
        newest quarter when only its missing annual weighted average stood between it and
        a verdict — every other precondition of the newest rule held
        (`_newest_q4_copy_like`) — else None.

        A weighted average cannot jump and snap back: an issuance or buyback moves it and
        it stays moved. Measured live 2026-10-05: FMP copies the ANNUAL weighted average
        into fiscal-Q4 rows (CRWV Q4 2025 435M — its FY2025 annual figure — between Q3
        498M and Q1 2026 527M, while net income / EPS gives 508M; AAPL FY2025's Q4 is the
        annual figure too, but only 0.3% off its neighbours, so it is kept; MSFT, PG, CSCO,
        ADP, SMCI, STX and WDC's newest Q4 rows were all the annual figure on 2026-10-06).
        Charted, CRWV's dip read as a 13% share-count fall in a quarter with no buyback.

        * **A row whose own EPS agrees with its count is never refused** (the implied
          count within `_SHARES_EPS_SLACK`): whatever its neighbours say, that is what the
          filing reported. A real issuance, IPO or tender quarter sitting beside an annual
          copy looks like a V too — the copy is the neighbour that moved (review
          2026-10-07: a real 450M step beside a 376M copy, and a 20% tender at 800M beside
          a 900M copy, were both refused).
        * **An interior quarter** is refused when it lies outside the range of BOTH
          adjacent quarters (consecutive, both reporting a count) by more than
          `_SHARES_GLITCH_CONFIRMED` if its EPS-implied count lands inside that range
          (± `_SHARES_EPS_SLACK`, "confirmed"), else by more than
          `_SHARES_GLITCH_UNCONFIRMED`.
        * **The newest quarter** has one neighbour, so its own EPS cannot be trusted to
          convict it — net income / EPS is biased by preferred dividends and cent rounding,
          and judging the reported count against it replaced REAL 5-12% moves (final review
          2026-10-08: a -7% tender read "Diluting", a +10% issuance vanished). It is refused
          only on the artifact's own signature: a fiscal-Q4 row whose count MOVED more than
          `_SHARES_GLITCH_CONFIRMED` off the quarter before, IS the fiscal year's annual
          weighted average (``annual_share_counts``, within `_ANNUAL_COPY_TOLERANCE`), and
          whose like-for-like EPS count (`_like_for_like_count` against the quarter before,
          both |EPS| ≥ `_SHARES_EPS_ESTIMATE_MIN`) is more than `_SHARES_GLITCH_CONFIRMED`
          away from it — and never when that previous quarter is itself a confirmed
          artifact (nothing sound to anchor on). All three, because none convicts alone: a
          FLAT or slowly moving real count IS its year's annual average (within 0.2% below
          ~0.5% a year), and like for like is noise of its own — cent rounding on two rows
          (up to ~10% at |EPS| 0.10) and a preferred share that shifts with net income
          (round-5 review 2026-10-08: a flat 3% repurchaser read "Diluting"). FMP's copy of
          a year that moved does all three; a count that stayed put never moves.
        * **Any quarter** is refused on a collapse its own EPS does not know of
          (`_collapse_like`), measured in date order from the last SOUND count: one its own EPS
          agrees with (`_SHARES_SOUND_SLACK`), not refused above, with no quarter missing in
          between. The quarter before is not enough: FMP can break two in a row (the second then
          looks flat), and the right count after a broken or an inflated one must stand.
        * **A refusal on the neighbours alone is withdrawn beside a confirmed one**: the
          confirmed artifact is the likelier cause of the V.

        A confirmed refusal carries its ``estimate`` — the like-for-like count when usable
        (and, for an interior quarter, inside the neighbours' range), else for an interior
        quarter the raw EPS-implied count that range already bounds. The oldest quarter is
        never judged (it sits outside the eight displayed quarters of a twenty-quarter
        history). Rows are judged in date order whatever order they arrive in. A refused
        quarter ships ``shares_outstanding: None`` — the not-reported value every reader
        already handles (the line skips it, the label row prints "—", the summary's
        oldest → newest change ignores it) — except the newest DISPLAYED quarter, which
        `_build_quarters` never nulls (see `_ShareGlitch`).
        """
        quarters = sorted(quarters, key=lambda q: str(q[0]))
        n = len(quarters)
        counts: List[Optional[float]] = []
        days: List[Optional[datetime]] = []
        implied: List[Optional[float]] = []
        for date, _label, rec in quarters:
            value = _safe_float(rec, "weightedAverageShsOut")
            counts.append(value if (value is not None and value > 0) else None)
            days.append(_day(date))
            implied.append(cls._eps_implied_shares(rec))

        def consecutive(a: int, b: int) -> bool:
            if days[a] is None or days[b] is None:
                return False
            gap = (days[b] - days[a]).days
            return _TTM_GAP_MIN_DAYS <= gap <= _TTM_GAP_MAX_DAYS

        def millions(v: float) -> str:
            return f"{v / 1e6:,.1f}M"

        # Interior quarters, against both neighbours: (deviation, confirmed, detail, estimate).
        candidates: Dict[int, Tuple[float, bool, str, Optional[float]]] = {}
        for i in range(1, n - 1):
            cur, prev, nxt, imp = counts[i], counts[i - 1], counts[i + 1], implied[i]
            if cur is None or prev is None or nxt is None:
                continue
            if not (consecutive(i - 1, i) and consecutive(i, i + 1)):
                continue   # not three consecutive quarters: a move may span the gap
            if imp is not None and abs(imp / cur - 1.0) <= _SHARES_EPS_SLACK:
                continue   # the row's own EPS agrees with its count: a real count
            lo, hi = min(prev, nxt), max(prev, nxt)
            if cur > hi:
                deviation = cur / hi - 1.0
            elif cur < lo:
                deviation = 1.0 - cur / lo
            else:
                continue
            band_lo, band_hi = lo * (1.0 - _SHARES_EPS_SLACK), hi * (1.0 + _SHARES_EPS_SLACK)
            confirmed = imp is not None and band_lo <= imp <= band_hi
            bound = _SHARES_GLITCH_CONFIRMED if confirmed else _SHARES_GLITCH_UNCONFIRMED
            if deviation <= bound:
                continue
            estimate: Optional[float] = None
            if confirmed:
                like = cls._like_for_like_count(quarters[i][2], quarters[i - 1][2], prev)
                estimate = like if (like is not None and band_lo <= like <= band_hi) else imp
            date, label, _rec = quarters[i]
            candidates[i] = (
                deviation,
                confirmed,
                f"{label} {date} {millions(cur)} vs neighbours {millions(prev)} / "
                f"{millions(nxt)} ({deviation:.1%} outside"
                + (f", EPS implies {millions(imp)}" if confirmed else ", EPS unconfirmed")
                + ")",
                estimate,
            )

        # A collapse, against the last sound count.
        sound: Optional[int] = None
        for i, (date, label, rec) in enumerate(quarters):
            if i and not consecutive(i - 1, i):
                sound = None   # a move may span the gap
            cur = counts[i]
            if cur is None:
                continue
            if i not in candidates and cls._agrees_with_own_eps(rec, cur):
                sound = i
                continue
            base = counts[sound] if sound is not None else None
            if sound is None or base is None:
                continue
            like = cls._collapse_like(cur, base, rec, quarters[sound][2])
            if like is not None:
                candidates[i] = (
                    1.0 - cur / base,
                    True,
                    f"{label} {date} {millions(cur)} against {millions(base)} in "
                    f"{quarters[sound][1]} (like-for-like EPS puts it at {millions(like)})",
                    like,
                )

        # The newest quarter: refused only on the annual copy's own signature, and only once
        # every precondition that does NOT need the annual figure holds
        # (`_newest_q4_copy_like`). When they hold and the year has no annual figure, that
        # year is the answer's second half: the one case the annual statements could change.
        annual_year_needed: Optional[str] = None
        if n >= 2 and (n - 1) not in candidates:
            i = n - 1
            date, label, rec = quarters[i]
            cur, prev = counts[i], counts[i - 1]
            like = cls._newest_q4_copy_like(
                label, cur, prev, rec, quarters[i - 1][2],
                prev_is_artifact=(i - 1) in candidates and candidates[i - 1][1],
                consecutive=consecutive(i - 1, i),
            )
            if like is not None and cur is not None and prev is not None:
                year = annual_fiscal_year(rec)
                annual = (annual_share_counts or {}).get(year)
                if annual is None or not annual > 0:
                    annual_year_needed = year
                elif abs(cur / annual - 1.0) <= _ANNUAL_COPY_TOLERANCE:
                    candidates[i] = (
                        abs(cur / prev - 1.0),
                        True,
                        f"{label} {date} {millions(cur)} = the FY annual average "
                        f"{millions(annual)} (newest quarter; like-for-like EPS puts it at "
                        f"{millions(like)} beside {millions(prev)})",
                        like,
                    )

        confirmed_idx = {i for i, c in candidates.items() if c[1]}
        flagged: Dict[str, _ShareGlitch] = {}
        for i, (_dev, confirmed, detail, estimate) in sorted(candidates.items()):
            if not confirmed and ({i - 1, i + 1} & confirmed_idx):
                continue   # a confirmed artifact beside it is the likelier cause of the V
            flagged[quarters[i][0]] = _ShareGlitch(
                detail=detail, estimate=estimate if confirmed else None,
            )
        return flagged, annual_year_needed

    @classmethod
    def _share_count_glitches(
        cls,
        quarters: List[Tuple[str, str, Dict[str, Any]]],
        annual_share_counts: Optional[Dict[str, float]] = None,
    ) -> Dict[str, _ShareGlitch]:
        """The refusals of `_judge_share_counts` alone (``{period_end: _ShareGlitch}``)."""
        return cls._judge_share_counts(quarters, annual_share_counts)[0]

    @classmethod
    def _collapse_like(
        cls, cur: float, sound: float, rec: Any, sound_rec: Any
    ) -> Optional[float]:
        """A quarter's like-for-like count when its reported one collapsed (`_SHARES_COLLAPSE`)
        and its own EPS says the shares are still there, else None. A real tender is in its EPS
        too (GameStop's -18% and -20% of 2019), so it is never refused."""
        if cur >= sound * (1.0 - _SHARES_COLLAPSE):
            return None
        like = cls._like_for_like_count(rec, sound_rec, sound)
        if like is None or abs(like / sound - 1.0) > _SHARES_GLITCH_CONFIRMED:
            return None
        return like

    @classmethod
    def _agrees_with_own_eps(cls, rec: Any, count: float) -> bool:
        """True when the row's EPS puts its share count within `_SHARES_SOUND_SLACK` of ``count``
        (income after preferred dividends where the row gives it, as EPS is struck)."""
        for income in ("bottomLineNetIncome", "netIncome"):
            implied = cls._eps_implied_shares(rec, _SHARES_EPS_ESTIMATE_MIN, income)
            if implied is not None:
                return abs(implied / count - 1.0) <= _SHARES_SOUND_SLACK
        return False

    @classmethod
    def _newest_q4_copy_like(
        cls,
        label: str,
        cur: Optional[float],
        prev: Optional[float],
        rec: Any,
        prev_rec: Any,
        *,
        prev_is_artifact: bool,
        consecutive: bool,
    ) -> Optional[float]:
        """The newest quarter's like-for-like count when EVERY precondition of the
        annual-copy refusal that does not need the annual figure holds, else None:

        * a fiscal-Q4 label, both counts reported, consecutive with the quarter before,
          and that quarter not itself a confirmed artifact (nothing sound to anchor on);
        * the count MOVED more than `_SHARES_GLITCH_CONFIRMED` off it — a flat or slowly
          moving count IS its year's annual average (round-5 review 2026-10-08);
        * a usable like-for-like count (`_like_for_like_count`) more than
          `_SHARES_GLITCH_CONFIRMED` away from it.

        Only then can the annual figure change a value: it decides whether the count is
        FMP's copy. ONE place for both the refusal and the "the annual figure was needed"
        answer `_judge_share_counts` gives the builder, so the two cannot drift (round-6
        review 2026-10-08: a failed annual leg degraded flat counts it could not change)."""
        if not str(label).startswith("Q4") or cur is None or prev is None:
            return None
        if prev_is_artifact or not consecutive:
            return None
        if abs(cur / prev - 1.0) <= _SHARES_GLITCH_CONFIRMED:
            return None
        like = cls._like_for_like_count(rec, prev_rec, prev)
        if like is None or abs(like / cur - 1.0) <= _SHARES_GLITCH_CONFIRMED:
            return None
        return like

    @staticmethod
    def _recounted_market_caps(
        caps: Dict[str, Optional[float]],
        counts: Dict[str, Optional[float]],
        closes_by_date: Dict[str, float],
        shares_now: Optional[float],
        ticker: str = "",
        counted: Optional[WholeCount] = None,
        sent: Optional[Dict[str, Optional[float]]] = None,
    ) -> Dict[str, Optional[float]]:
        """``caps`` (``{period end: market cap}`` of the displayed quarters), with every cap FMP
        struck on a wrong share count replaced by that day's close x the quarter's own count.

        FMP's cap history is the adjusted close x the share count it held THAT day, and it is never
        corrected. Toronto-Dominion's count was multiplied by the CAD to USD rate from 2025-10-31 on,
        so its yields charted 1.4x too high; the ±5-day median cannot see a level that lasts for
        months. Cap / close gives the count back, and it is wrong when it lies more than
        `_WRONG_COUNT` outside the counts of the quarter and the ones beside it (``counts``: every
        quarter as judged, oldest first).

        Judged only while the newest count is also the one behind TODAY's cap (``shares_now``): with
        an ADR's terms, a second share class or a split that one side has not restated, the two are
        on different bases and neither is wrong. For the same reason a quarter whose counts are
        `_OTHER_TERMS` times apart from the newest is left alone, unless its cap stands on the very
        count FMP has wrong today (``counted``, a foreign company's US shares): so the older quarters
        of Sumitomo Mitsui, as long as its reports cannot be read (`_on_us_shares`).

        ``sent``: the counts that one put right, as FMP sent them. A cap nearer one of those than the
        right ones, of its own quarter or of the ones beside it, is wrong whatever else is known.

        Measured 2026-12-25 on the eight charted quarters of 322 companies: 12 companies, each a
        vendor error (five Canadian banks x0.72, UBS x1.22, GSK x0.5 for a quarter, BRK-B x1.73,
        and stale or partial counts at GGAL, IREN, CRML and MLGO)."""
        newest = next((c for c in reversed(list(counts.values())) if c), None)
        of_today = (
            newest is not None and shares_now is not None
            and abs(shares_now / newest - 1.0) <= _WRONG_COUNT)
        if not closes_by_date or not (of_today or sent):
            return caps
        ends = list(counts)
        out = dict(caps)
        rebuilt: List[str] = []
        for end, cap in caps.items():
            i = ends.index(end)
            beside = ends[max(0, i - 1): i + 2]
            near = [c for c in map(counts.get, beside) if c]
            close = _robust_market_cap_on(end, closes_by_date, ticker, what="close")
            if cap is None or close is None or not near:
                continue
            behind = cap / close
            wrong = [c for c in map((sent or {}).get, beside) if c]
            if any(abs(behind / c - 1.0) <= _WRONG_COUNT
                   and abs(math.log(behind / c)) < math.log(max(min(near) / behind, behind / max(near), 1.0))
                   for c in wrong):
                count = counts[end] or sum(near) / len(near)
            elif not of_today:
                continue
            elif max(near) > newest * _OTHER_TERMS or min(near) * _OTHER_TERMS < newest:
                if counted is None or not counted.us_shares or not counted.describes(behind):
                    continue
                count = counted.total
            elif min(near) * (1.0 - _WRONG_COUNT) <= behind <= max(near) * (1.0 + _WRONG_COUNT):
                continue
            else:
                count = counts[end] or sum(near) / len(near)
            out[end] = close * count
            rebuilt.append(f"{end} {behind / 1e6:,.1f}M -> {count / 1e6:,.1f}M")
        if rebuilt:
            logger.warning(
                "[soc-mcap-count] ticker=%s step=market_cap: FMP struck %d displayed quarter(s)' "
                "market cap on a share count the statements contradict (%s) — rebuilt as that "
                "day's close x the quarter's own count",
                ticker or "?", len(rebuilt), "; ".join(rebuilt),
            )
        return out

    def _build_quarters(
        self,
        cashflow_records: List[Dict[str, Any]],
        income_records: List[Dict[str, Any]],
        current_market_cap: Optional[float],
        mcap_by_date: Optional[Dict[str, float]] = None,
        ticker: str = "",
        pays_common_dividend: Optional[bool] = None,
        dividend_by_year: Optional[Dict[str, float]] = None,
        annual_share_counts: Optional[Dict[str, float]] = None,
        buyback_override: Optional[Dict[str, float]] = None,
        annual_cashflow: Optional[List[Dict[str, Any]]] = None,
        closes_by_date: Optional[Dict[str, float]] = None,
        shares_now: Optional[float] = None,
        counted: Optional[WholeCount] = None,
    ) -> Tuple[List[SignalOfConfidenceDataPointSchema], _QuarterDiagnostics]:
        """Build per-quarter data points from FMP data, plus what could not be measured.

        ``buyback_override`` (`_verify_buybacks`, ``{row date: dollars}``) replaces FMP's
        buyback for the rows the SEC filing corrected, everywhere a row is read — the bar,
        and every trailing window that touches it.

        ``annual_share_counts`` (`_annual_share_counts`, ``{fiscal_year: annual weighted
        average}``) lets `_share_count_glitches` recognise FMP's annual copy in the NEWEST
        fiscal-Q4 row; without it that row is never refused.

        ``closes_by_date`` (in the caps' currency) and ``shares_now`` (the count behind today's
        cap) let `_recounted_market_caps` replace a cap FMP struck on a wrong share count;
        without them every cap stands. ``counted``: a foreign company whose US shares FMP counts
        wrong. Its statements' counts can be off too: the line and the caps get `own_count`.

        **Yields are TRAILING TWELVE MONTHS** (owner decision, 2026-09-30): the gated cash
        of this quarter and the three before it, over the market cap at THIS quarter's
        period end (point-in-time — today's cap mis-states an old quarter by the whole
        re-rating since). They used to be the single quarter x4, but `commonDividendsPaid`
        is cash that happened to SETTLE in the quarter: KO's unchanged dividend charted
        0.12% / 2.92% / 2.92% / 5.85% against a 2.95% yield, and one accelerated buyback
        read 40% "annualised" and flattened every other bar. When the four rows are not
        consecutive quarters the quarter falls back to x4 and is logged.
        A half-year filer's year is its last two consecutive halves, and a lone half is x2
        (`_half_year_dates`, which checks the rows against ``annual_cashflow``;
        `_trailing_rows`, 2026-12-20).
        `dividend_amount` / `buyback_amount` stay the raw quarter's cash (the Capital view
        and the T12M summary add them up).

        ``pays_common_dividend`` is the shared per-share verdict from
        `_pays_common_dividend`: ``False`` zeroes every dividend bar regardless of the
        cash-flow line (the line is not the same question — PLUG's carried -$16.5M in
        Q2'26 with the outflow sign and everything, for a company that has never paid
        a common dividend), ``True`` additionally unlocks the preferred-inclusive
        `netDividendsPaid` fallback, ``None`` (record unavailable) trusts the sign-gated
        cash-flow line as before.

        ``dividend_by_year`` (``{fiscal_year: dividendPerShare}``, the same record the
        verdict is read from) makes the gate PER FISCAL YEAR: a quarter in a year that
        shows a positive per-share dividend is a payer's quarter whatever the current
        verdict, and a quarter in a year that shows zero is not. A company that STOPPED
        (INTC: paid through FY2024, FY2025 = 0) keeps its real FY2024 bars and loses only
        the fabricated ones; a quarter in a year the record does not cover (the FY in
        progress) falls back to the overall verdict.

        Duplicates are collapsed before the newest eight are taken, so the window always
        holds eight DISTINCT quarters: rows sharing a `date` keep FMP's first (newest-first
        order, so a restatement wins), and two dates sharing a display label (a fiscal
        year-end change) keep the later one. Two points with one label used to double-count
        the T12M summary and land in ONE iOS category column with the label rows drifting
        off their bars.
        """
        mcap_by_date = mcap_by_date or {}
        dividend_by_year = dividend_by_year or {}
        tag = ticker or "?"
        diag = _QuarterDiagnostics()

        # Cash-flow rows by period end — FIRST occurrence wins. This used to keep the
        # LAST, i.e. the stale original behind a restatement.
        cf_by_date: Dict[str, Dict[str, Any]] = {}
        dup_cf = 0
        for rec in cashflow_records:
            date = str(rec.get("date") or "")[:10]
            if not date:
                continue
            if date in cf_by_date:
                dup_cf += 1
                continue
            cf_by_date[date] = rec

        income_by_date: Dict[str, Dict[str, Any]] = {}
        dup_income = 0
        for rec in income_records:
            date = str(rec.get("date") or "")[:10]
            if not date:
                continue
            if date in income_by_date:
                dup_income += 1
                continue
            income_by_date[date] = rec

        # Ascending, labelled, one row per display label (the chronologically latest).
        # Fiscal-year labels so off-calendar-FY companies (e.g. Oracle) read
        # monotonically: fiscal Q1 (Aug 2025) -> "Q1 '26", not "Q1 '25".
        labelled: List[Optional[Tuple[str, str, Dict[str, Any]]]] = []
        slot_by_label: Dict[str, int] = {}
        dup_label = 0
        for date in sorted(income_by_date):
            rec = income_by_date[date]
            label = quarterly_period_label(rec, use_fiscal_year=True)
            if not label or not label.startswith("Q"):
                continue
            if label in slot_by_label:
                labelled[slot_by_label[label]] = None
                dup_label += 1
            slot_by_label[label] = len(labelled)
            labelled.append((date, label, rec))
        quarters = [q for q in labelled if q is not None]
        # One-quarter share-count artifacts, judged over the WHOLE income history (before
        # the newest-edge trim and the eight-quarter window) so the oldest displayed
        # quarter and the one before a trimmed edge still have both neighbours.
        share_glitches, annual_year_needed = self._judge_share_counts(
            quarters, annual_share_counts
        )
        if share_glitches:
            logger.warning(
                "[soc-shares-glitch] ticker=%s step=shares: %d quarter(s) report a weighted-"
                "average share count their neighbours and/or their own EPS contradict (%s) — "
                "a vendor artifact (FMP copies the annual average into fiscal-Q4 rows, or "
                "multiplies a count by an exchange rate), "
                "shipped as not reported (null) rather than charted; the newest displayed "
                "quarter is handled apart below",
                tag, len(share_glitches), "; ".join(g.detail for g in share_glitches.values()),
            )
        # Each quarter's count as judged: reported, a refusal's own estimate, or None.
        sent = {d: rec[_COUNT_AS_SENT] for d, _label, rec in quarters if _COUNT_AS_SENT in rec}

        def own(date: str, count: Optional[float]) -> Optional[float]:
            """``count`` of that quarter in today's shares; `_on_us_shares` has done its rows."""
            return count if not count or counted is None or date in sent else counted.own_count(count)

        counts: Dict[str, Optional[float]] = {}
        for date, _label, rec in quarters:
            reported = _safe_float(rec, "weightedAverageShsOut")
            counts[date] = (
                share_glitches[date].estimate if date in share_glitches
                else reported if reported is not None and reported > 0 else None
            )
        if dup_cf or dup_income or dup_label:
            logger.warning(
                "[soc-dup-label] %s: collapsed %d duplicate cash-flow date(s), %d duplicate "
                "income date(s) and %d duplicate quarter label(s) — one point per quarter",
                tag, dup_cf, dup_income, dup_label,
            )

        cf_dates = sorted(cf_by_date)
        cf_index = {d: i for i, d in enumerate(cf_dates)}
        cf_match: Dict[str, Optional[str]] = {}

        def cash_flow_date_for(income_date: str) -> Optional[str]:
            """The cash-flow row for an income period end: the exact date, else the
            nearest within ±`_CF_DATE_TOLERANCE_DAYS` that no income row claims exactly.
            Both statements come from one filing, so a near-miss is a vendor date wobble;
            without this a one-day mismatch would read "no cash-flow row" on every build
            and keep the ticker out of the 24h tier for good."""
            if income_date in cf_match:
                return cf_match[income_date]
            matched: Optional[str] = None
            if income_date in cf_by_date:
                matched = income_date
            else:
                target = _day(income_date)
                near = [] if target is None else [
                    (abs((_day(d) - target).days), d) for d in cf_dates
                    if d not in income_by_date and _day(d) is not None
                    and abs((_day(d) - target).days) <= _CF_DATE_TOLERANCE_DAYS
                ]
                if near:
                    matched = min(near)[1]
                    logger.info(
                        "[soc-cashflow-date-nudge] %s: income %s matched to cash-flow row %s",
                        tag, income_date, matched,
                    )
            cf_match[income_date] = matched
            return matched

        for date, _label, rec in quarters:
            net = _safe_float(cf_by_date.get(cash_flow_date_for(date) or "", {}), "netDividendsPaid")
            diag.quarters_by_year.setdefault(annual_fiscal_year(rec), []).append(
                (counts[date], None if net is None else -net)
            )

        # The NEWEST edge without a cash-flow row is trimmed BEFORE the window is taken
        # (round-2 R47): the cash-flow statement lags the income statement, so the newest
        # quarter's cash is UNKNOWN — and a point kept for its share count shipped "$0" /
        # "0.00%" on the wire with no marker, which the Financials bar labels, the report's
        # "Buybacks" header (`dataPoints.last`), its mini-chart and the Stage B prompt
        # ("it is not repurchasing stock") all read as a measured zero. Trimmed here, every
        # reader agrees: the series ends at the last quarter that HAS a cash-flow row, and
        # the window still holds eight quarters when the history has them. The labels stay
        # in `missing_cash_flow_periods` (logged; `cash_flow_row` keeps the build out of
        # the 24h tier until the row lands). Interior and leading-edge gaps keep their
        # point — the share line must stay continuous — flagged `cash_flow_reported=False`
        # and skipped by the summary and the verdicts; they set no reason (P19).
        # Only while an older quarter HAS a row: with none at all there is no edge to trim
        # to (the statement is missing, not lagging) and the builder flags
        # `cash_flow_statement_missing`. A trim longer than one filing is a stale feed
        # (`diag.cash_flow_stale`, below), which the builder flags as `cash_flow`.
        unmeasured_tail: List[Tuple[str, str]] = []
        if any(cash_flow_date_for(d) is not None for d, _lbl, _r in quarters):
            while quarters and cash_flow_date_for(quarters[-1][0]) is None:
                date, label, _rec = quarters.pop()
                unmeasured_tail.append((date, label))
        if unmeasured_tail:
            unmeasured_tail.reverse()
            diag.missing_cash_flow_periods.extend(lbl for _d, lbl in unmeasured_tail)
            diag.missing_cash_flow_recent = True
            logger.warning(
                "[soc-cashflow-row-missing] %s: no cash-flow row yet for the newest %d "
                "quarter(s) (%s) — trimmed from the series (their dividends and buybacks "
                "are unknown, not $0); it ends at %s; this build is served from memory "
                "only until the row lands",
                tag, len(unmeasured_tail),
                ", ".join(f"{lbl} {d}" for d, lbl in unmeasured_tail),
                f"{quarters[-1][1]} {quarters[-1][0]}" if quarters else "nothing",
            )
            # Bounded (round-3 P9): one filing of lag is "the row has not landed yet";
            # more is a STALE feed. The trim stays either way — the gate is the reason.
            newest_income = _day(unmeasured_tail[-1][0])
            newest_kept = _day(quarters[-1][0]) if quarters else None
            gap_days = (
                (newest_income - newest_kept).days
                if newest_income is not None and newest_kept is not None
                else None
            )
            if (
                len(unmeasured_tail) > _MAX_CF_LAG_QUARTERS
                or not quarters
                or (gap_days is not None and gap_days > _CF_STALE_MAX_DAYS)
            ):
                diag.cash_flow_stale = True
                logger.warning(
                    "[soc-cashflow-stale] ticker=%s step=cash_flow: the cash-flow statement "
                    "stops %d quarter(s) before the income statement (%s; newest kept %s, "
                    "%s day(s) behind; bounds %d quarter(s) / %d days) — a stale feed, not "
                    "a one-filing lag; the build is marked cash_flow and served from memory "
                    "only, not persisted",
                    tag, len(unmeasured_tail),
                    ", ".join(lbl for _d, lbl in unmeasured_tail),
                    f"{quarters[-1][1]} {quarters[-1][0]}" if quarters else "nothing",
                    "?" if gap_days is None else gap_days,
                    _MAX_CF_LAG_QUARTERS, _CF_STALE_MAX_DAYS,
                )

        # Only the missing annual average stood between the newest judged quarter and a
        # verdict (a fiscal Q4 that moved past the bound, with a like-for-like count that
        # disagrees — `_newest_q4_copy_like`), and it is still the newest displayed one
        # (nothing trimmed after it): whether its count is FMP's copy cannot be told. The
        # builder decides what that means (a failed annual leg → not persisted; else said in
        # a log). A count the annual figure could not change never gets here (round 6).
        if not unmeasured_tail and annual_year_needed is not None:
            diag.newest_q4_unjudged_year = annual_year_needed

        # Take the most recent 8 DISTINCT quarters.
        recent = quarters[-8:]
        diag.period_ends = [d for d, _lbl, _r in recent]
        if recent:
            diag.oldest_period_end = recent[0][0]
        diag.cash_flow_rows_found = any(
            cash_flow_date_for(d) is not None for d, _lbl, _r in recent
        )

        # The newest DISPLAYED quarter does not ship a null share count where a figure
        # exists: public build 1.0 (10) draws `dataPoints.last?.sharesOutstanding ?? 0` as a
        # bold "0.00M" over the axis minimum (the CD bug). Two ways it would be null:
        #   * it is a REFUSED count — it becomes the newest when the quarter after it is
        #     trimmed for a cash-flow row that has not landed (review 2026-10-07), or it is
        #     the newest fiscal-Q4 annual copy itself. A refusal its own EPS confirmed ships
        #     that refusal's estimate (`_ShareGlitch.estimate`); a refusal on the neighbours
        #     alone has no better figure → withdrawn, the count ships as FMP sent it.
        #   * FMP sent it as 0 / null / missing (live on CD's 2026-06-30 row; final review
        #     2026-10-08): its like-for-like EPS count against the newest REPORTED quarter
        #     before it (`_like_for_like_count`), else — when that quarter's own EPS is
        #     unusable — its raw EPS-implied count, either way only from |EPS| ≥
        #     `_SHARES_EPS_ESTIMATE_MIN` and within `_SHARES_ESTIMATE_BAND` of that quarter.
        #     No such figure → it stays null (said in the log): nothing is invented.
        # Either figure is an ESTIMATE for the chart's label (`diag.estimated_share_periods`):
        # the summary's share-count change and buyback verdict skip it (round-5 review).
        newest_shares_override: Dict[str, float] = {}
        if recent and recent[-1][0] in share_glitches:
            newest_date, newest_label, _newest_rec = recent[-1]
            glitch = share_glitches[newest_date]
            if glitch.estimate is not None:
                newest_shares_override[newest_date] = glitch.estimate
                diag.estimated_share_periods.append(newest_label)
                logger.warning(
                    "[soc-shares-glitch-newest] ticker=%s step=shares: the newest displayed "
                    "quarter %s %s is a refused count (%s) — shipped as the %.1fM its own "
                    "EPS puts it at, never null (build 1.0 (10) would print a bold '0.00M'); "
                    "display only, the summary measures reported counts",
                    tag, newest_label, newest_date, glitch.detail, glitch.estimate / 1e6,
                )
            else:
                share_glitches = {d: g for d, g in share_glitches.items() if d != newest_date}
                logger.warning(
                    "[soc-shares-glitch-newest] ticker=%s step=shares: the newest displayed "
                    "quarter %s %s was refused on its neighbours alone (%s) — kept as FMP "
                    "sent it: there is no better figure and it must not ship null",
                    tag, newest_label, newest_date, glitch.detail,
                )
        elif recent:
            newest_date, newest_label, newest_rec = recent[-1]
            raw_count = _safe_float(newest_rec, "weightedAverageShsOut")
            if raw_count is None or raw_count <= 0:
                estimate = self._unreported_newest_count(quarters, newest_date, share_glitches)
                if estimate is not None:
                    newest_shares_override[newest_date] = estimate
                    diag.estimated_share_periods.append(newest_label)
                    logger.warning(
                        "[soc-shares-newest-unreported] ticker=%s step=shares: FMP sent the "
                        "newest displayed quarter %s %s with weightedAverageShsOut=%r — "
                        "shipped as the %.1fM its own EPS puts it at, never null (build "
                        "1.0 (10) would print a bold '0.00M'); display only, the summary "
                        "measures reported counts",
                        tag, newest_label, newest_date, newest_rec.get("weightedAverageShsOut"),
                        estimate / 1e6,
                    )
                else:
                    logger.warning(
                        "[soc-shares-newest-unreported] ticker=%s step=shares: FMP sent the "
                        "newest displayed quarter %s %s with weightedAverageShsOut=%r and its "
                        "EPS gives no usable count beside the quarter before — shipped as "
                        "not reported (null)",
                        tag, newest_label, newest_date, newest_rec.get("weightedAverageShsOut"),
                    )

        def fiscal_year(date: str) -> str:
            src = income_by_date.get(date) or cf_by_date.get(date) or {}
            return str(src.get("fiscalYear") or src.get("calendarYear") or date[:4])

        def quarter_pays_for(date: str) -> Optional[bool]:
            # The verdict for THIS quarter: its fiscal year's per-share record when the
            # record covers it, else the overall (current) verdict.
            fy = fiscal_year(date)
            if fy in dividend_by_year:
                return dividend_by_year[fy] > 0
            return pays_common_dividend

        gated_by_date: Dict[str, Tuple[Optional[float], float, bool]] = {}

        def gated(date: str) -> Tuple[Optional[float], float, bool]:
            if date not in gated_by_date:
                gated_by_date[date] = self._gate_cash_flow_row(
                    cf_by_date[date], quarter_pays_for(date), ticker, date,
                    buyback_override=(buyback_override or {}).get(date),
                )
            return gated_by_date[date]

        half_dates = self._half_year_dates(cf_by_date, income_by_date, annual_cashflow)
        # Market cap AT EACH QUARTER'S PERIOD END (point-in-time).
        caps = self._recounted_market_caps(
            {d: _robust_market_cap_on(d, mcap_by_date, ticker) for d, _lbl, _r in recent},
            {d: own(d, n) for d, n in counts.items()},
            closes_by_date or {}, shares_now, tag, counted, sent,
        )
        label_by_cf: Dict[str, str] = {}
        results: List[SignalOfConfidenceDataPointSchema] = []
        interior_missing: List[str] = []
        fell_back_to_current = 0
        missing_line_for_payer = 0
        for date, label, rec in recent:
            # Shares outstanding from income statement (weighted average)
            # 0.0 is a SENTINEL here, not a share count — no listed company has zero
            # weighted-average shares. FMP does return `weightedAverageShsOut: 0` on real
            # rows (verified live: CD's newest quarter, 2026-06-30, while every older row
            # is populated), and collapsing that to 0.0 made it indistinguishable from a
            # measured value: the newest point read "0 shares outstanding" and the
            # share-count change came out as a flat -100%, rendered as a spectacular
            # buyback. Keep it as None so the summary can SKIP the point instead.
            shares_raw = _safe_float(rec, "weightedAverageShsOut")
            if date in newest_shares_override:
                # A refused newest count, replaced by its own EPS-implied count (above).
                shares_raw = newest_shares_override[date]
            shares_outstanding = (
                round(own(date, shares_raw) / 1_000_000, 2)
                if (shares_raw is not None and shares_raw > 0
                    and (date in newest_shares_override or date not in share_glitches))
                else None
            )

            cf_date = cash_flow_date_for(date)
            has_cash_flow = cf_date is not None
            if date in half_dates or cf_date in half_dates:
                diag.half_year_periods.add(label)
            if has_cash_flow:
                label_by_cf[cf_date] = label
                dividend, buyback, missing_line = gated(cf_date)
                if missing_line:
                    # Keep the point (the shares line must stay continuous) and say so,
                    # rather than dropping the quarter silently.
                    missing_line_for_payer += 1
            else:
                # An INTERIOR or LEADING-EDGE quarter with no cash-flow row (the newest
                # edge was trimmed above), or every quarter when the statement returned
                # nothing usable. The share count is real, so the point stays; its cash is
                # UNKNOWN — the point ships `cash_flow_reported=False` with 0.0
                # placeholders, and the label is recorded so the summary and the verdicts
                # skip it. It sets NO degraded reason (P19): a vendor history hole may never
                # close, and `cash_flow_row` (which kept the build out of the 24h tier) now
                # names only the trimmed newest edge.
                dividend, buyback = None, 0.0
                diag.missing_cash_flow_periods.append(label)
                interior_missing.append(f"{label} {date}")

            dividend_amount = round(dividend / 1_000_000, 2) if dividend else 0.0
            buyback_amount = round(buyback / 1_000_000, 2) if buyback else 0.0

            # The current cap only when the historical series doesn't reach this period.
            period_mcap = caps[date]
            if period_mcap is None:
                period_mcap = current_market_cap
                fell_back_to_current += 1

            # Trailing twelve months ending here, or this quarter x4 without a
            # consecutive window. With a half-year among those rows: the rows that make up
            # the year, scaled to four quarters when they cover less (a lone half x2).
            window: Optional[List[str]] = None
            annualise: float = 1
            if has_cash_flow:
                i = cf_index[cf_date]
                if half_dates.intersection(cf_dates[max(0, i - (_TRAILING_POINTS - 1)): i + 1]):
                    window, covered = self._trailing_rows(cf_dates, i, half_dates)
                    if covered < _TRAILING_POINTS:
                        annualise = _TRAILING_POINTS / covered
                        diag.ttm_fallback_periods.append(label)
                elif i >= _TRAILING_POINTS - 1:
                    candidate = cf_dates[i - (_TRAILING_POINTS - 1): i + 1]
                    if self._is_consecutive_window(candidate):
                        window = candidate
            if window is not None:
                dividend_sum = sum(gated(d)[0] or 0.0 for d in window)
                buyback_sum = sum(gated(d)[1] for d in window)
            else:
                dividend_sum = dividend or 0.0
                buyback_sum = buyback
                annualise = 4
                if has_cash_flow:
                    diag.ttm_fallback_periods.append(label)

            if period_mcap is not None and period_mcap > 0:
                dividend_yield = (
                    round(dividend_sum / period_mcap * 100 * annualise, 2)
                    if dividend_sum > 0 else 0.0
                )
                buyback_yield = (
                    round(buyback_sum / period_mcap * 100 * annualise, 2)
                    if buyback_sum > 0 else 0.0
                )
            else:
                dividend_yield = buyback_yield = 0.0
                if dividend_sum > 0 or buyback_sum > 0:
                    diag.unpriced_periods.append(label)

            results.append(SignalOfConfidenceDataPointSchema(
                period=label,
                dividend_yield=dividend_yield,
                buyback_yield=buyback_yield,
                dividend_amount=dividend_amount,
                buyback_amount=buyback_amount,
                shares_outstanding=shares_outstanding,
                cash_flow_reported=has_cash_flow,
                covers_six_months=True if label in diag.half_year_periods else None,
                # The yields' own denominator, for the Capital view's scale (iOS). None —
                # never 0 — when no cap was usable.
                market_cap=(
                    round(period_mcap / 1_000_000, 2)
                    if period_mcap is not None and period_mcap > 0
                    else None
                ),
            ))

        if half_dates and label_by_cf:
            # The rows "the last four points" would add up, from the newest measured one back.
            known = sorted(label_by_cf)[-_TRAILING_POINTS:]
            newest = cf_index[known[-1]]
            if half_dates.intersection(cf_dates[cf_index[known[0]]: newest + 1]):
                rows, covered = self._trailing_rows(cf_dates, newest, half_dates)
                diag.trailing_cash = _TrailingCash(
                    dividend=sum(gated(d)[0] or 0.0 for d in rows),
                    buyback=sum(gated(d)[1] for d in rows),
                    quarters=covered,
                    periods=tuple(label_by_cf[d] for d in rows if d in label_by_cf),
                )
            logger.info(
                "[soc-half-year] ticker=%s step=cadence: %d of %d displayed point(s) cover six "
                "months — a trailing year is two of them, a lone one is annualised x2%s",
                tag, len(diag.half_year_periods), len(results),
                "" if diag.trailing_cash is None else
                f"; the summary's year is {', '.join(diag.trailing_cash.periods)} "
                f"({diag.trailing_cash.quarters} of 4 quarters covered)",
            )
        if fell_back_to_current:
            logger.warning(
                "signal_of_confidence %s: %d/%d quarters had no historical market "
                "cap within +-5d of the period end — those yields use the CURRENT "
                "cap and are not point-in-time",
                tag, fell_back_to_current, len(results),
            )
        if missing_line_for_payer:
            logger.warning(
                "[soc-dividend-missing] %s: %d/%d quarters of a known payer carry no "
                "dividend outflow on the cash-flow row — charted as 0.00%%, which is a "
                "gap, not a measurement",
                tag, missing_line_for_payer, len(results),
            )
        if interior_missing:
            logger.warning(
                "[soc-cashflow-row-missing] ticker=%s step=cash_flow: no cash-flow row for "
                "%d/%d displayed quarter(s) (%s)%s — their dividends and buybacks are "
                "unknown: flagged cash_flow_reported=false (rendered '—'), left out of the "
                "T12M and the verdicts",
                tag, len(interior_missing), len(results), ", ".join(interior_missing),
                "" if cf_by_date else " (the cash-flow statement returned no rows at all)",
            )
        if diag.ttm_fallback_periods:
            logger.warning(
                "[soc-ttm-fallback] %s: %d/%d quarter(s) lack four consecutive cash-flow "
                "quarters (%s) — their yields are the single quarter x4 (a half-year x2), not "
                "trailing twelve months",
                tag, len(diag.ttm_fallback_periods), len(results),
                ", ".join(diag.ttm_fallback_periods),
            )

        return results, diag

    # ── Payer verdict ─────────────────────────────────────────────

    @staticmethod
    def _pays_common_dividend(
        annual_ratios: Any,
        profile: Optional[Dict[str, Any]] = None,
        ex_dividend_dates: Optional[List[str]] = None,
        today: Optional[datetime] = None,
    ) -> Optional[bool]:
        """Does this company pay a COMMON dividend — the one verdict both the bars and
        the card use, so they cannot disagree.

        The cash-flow ``commonDividendsPaid`` line is NOT the answer: FMP tags preferred
        coupons and one-off distributions onto it with the outflow sign intact (PLUG
        Q2'26: -$16.5M; TSLA: a single 0.01% quarter). The per-share record is:

        * ``True``  — the MOST RECENT completed fiscal year has ``dividendPerShare > 0``
          (`ratios`, period=annual), OR the profile's ``lastDividend`` (the TTM per-share
          total) is positive. The profile is what rescues a company that initiated its
          dividend THIS fiscal year, before `ratios` has a completed year to show — and a
          payer whose latest `ratios` row is a zero stub.
        * ``False`` — the most recent per-share year reads ZERO: a company that never
          paid (PLUG) or one that STOPPED. This used to be "any year in the window", which
          made INTC a payer on the strength of FY2020-24 (1.33 → 0.37/share, suspended
          Q3 2024) and let a −14.3B Q2'26 cash-flow line FMP tags ``commonDividendsPaid``
          chart as an 8.79% dividend against a FY2025 DPS of 0 and a profile
          ``lastDividend`` of 0. Older positive years are history, not a current dividend.
          Also ``False`` with no usable per-share year when the profile says zero.
        * ``None``  — no record: `ratios` failed, is empty, or the rows exist but the
          ``dividendPerShare`` key is gone (the /stable drift class — a truthiness test on
          the payload here would zero every payer in the market). As a last rung, an
          ex-dividend date derived from the price series within
          `_EX_DIVIDEND_RECENCY_DAYS` reads as ``True``; it is deliberately below the
          record so a spurious derived date cannot override an authoritative zero.
        """
        by_year = SignalOfConfidenceService._annual_dividend_map(annual_ratios)
        # Profile `lastDividend`, with the same two-key read `etf_service` uses. A present
        # 0 means "pays none" and must not fall through to `lastDiv` — `0 or x` would.
        last_div = None
        if isinstance(profile, dict):
            raw = profile.get("lastDividend")
            if raw is None:
                raw = profile.get("lastDiv")
            last_div = _safe_float({"v": raw}, "v")

        latest_dps = by_year[max(by_year)] if by_year else None   # keys are "YYYY"
        if (latest_dps is not None and latest_dps > 0) or (last_div is not None and last_div > 0):
            return True
        if latest_dps is not None and latest_dps == 0:
            return False
        if last_div is not None and last_div == 0:
            # No usable per-share year (the `ratios` call failed, is empty, or lost its
            # key) but the profile says zero. The profile is FMP's own TTM per-share
            # statement and is trusted ALONE for the True verdict above, so it is trusted
            # alone for False too — otherwise a single 429 on `ratios` sent PLUG back to
            # the cash-flow line and its 1.75% bar.
            return False

        now = today or datetime.now(timezone.utc)
        for d in ex_dividend_dates or []:
            try:
                dt = datetime.strptime(str(d)[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if 0 <= (now - dt).days <= _EX_DIVIDEND_RECENCY_DAYS:
                return True
        return None

    # ── Trailing-12-month summary ─────────────────────────────────

    def _build_summary(
        self,
        data_points: List[SignalOfConfidenceDataPointSchema],
        current_market_cap: Optional[float],
        missing_cash_flow_periods: Optional[Set[str]] = None,
        ttm_fallback_periods: Optional[Set[str]] = None,
        ticker: Optional[str] = None,
        estimated_share_periods: Optional[Set[str]] = None,
        yields_known: bool = True,
        trailing_cash: Optional[_TrailingCash] = None,
    ) -> SignalOfConfidenceSummarySchema:
        """Build T12M summary from the most recent 4 quarters that HAVE a cash-flow row.

        A quarter in ``missing_cash_flow_periods`` — or one whose point says
        ``cash_flow_reported=False`` (P19) — carries $0 because its cash is unknown, not
        because nothing was returned; summing it dropped a steady repurchaser's T12M by a
        quarter (4.0% "Very High" → 3.0% "High"). It is skipped.

        FEWER than four known quarters (an interior gap inside the newest four, a
        cash-flow history that starts late, a company listed under a year) are
        ANNUALISED — their sum x 4/N over the current cap — never summed as if they were a
        year: three steady $1B quarters on a $100B cap read 3.0% "High" for a 4.0% "Very
        High" repurchaser, one read 1.0% "Moderate" (fix pass, 2026-10-01). Since P19 such
        a build persists (a vendor hole sets no reason), so the estimate is logged under
        [soc-ttm-partial]. Today's cap, not each point's own: it is the denominator of the
        four-quarter sum too, and a point-in-time yield from two years back would carry the
        whole re-rating since.

        ``ttm_fallback_periods`` (labels whose yield is the single quarter x4) matters only
        on the no-current-cap fallback below, which reads a point's own yield.
        ``ticker`` only tags the log line.

        ``estimated_share_periods`` (`_QuarterDiagnostics.estimated_share_periods`) are
        points whose share count is an EPS estimate shipped for the chart's label only: the
        share-count change and the buyback verdict measure REPORTED counts and skip them —
        an estimate never moves a verdict (round-5 review 2026-10-08).

        ``yields_known`` False (2026-12-20): the cap could not be put in the statements'
        currency. The yields stay 0.0 on the wire (non-Optional on shipped iOS) under
        `yields_known=False`, and the buyback verdict is kept only where it rests on the
        share count alone (dilution), else "N/A" — never "Low".

        ``trailing_cash`` (`_QuarterDiagnostics.trailing_cash`, 2026-12-20) replaces "the last
        four points" when half-years are among them: four half-years are 24 months. Scaled to
        a year when it covers less, like a partial quarterly window.
        """

        if not data_points:
            return SignalOfConfidenceSummarySchema(
                total_yield=0.0,
                dividend_yield=0.0,
                buyback_yield=0.0,
                share_count_change=0.0,
                share_count_change_known=False,
                # No data points at all: 0 yield / 0 change classifies as "Low", which
                # is the honest reading of "we measured nothing".
                buyback_status=self._classify_buyback(0.0, 0.0),
            )

        missing = missing_cash_flow_periods or set()
        cash_points = [dp for dp in data_points if _cash_known(dp, missing)]
        # Last 4 measured quarters (or fewer if not enough data)
        last_4 = cash_points[-_TRAILING_POINTS:]

        # T12M dividend yield: sum of dollar amounts / market cap * 100
        # (amounts are already in millions, market cap is in raw dollars)
        total_div_amount = sum(dp.dividend_amount for dp in last_4)
        total_bb_amount = sum(dp.buyback_amount for dp in last_4)

        if not last_4:
            t12m_div_yield = t12m_bb_yield = 0.0
        elif trailing_cash is not None and current_market_cap and current_market_cap > 0:
            if trailing_cash.quarters < _TRAILING_POINTS:
                logger.warning(
                    "[soc-ttm-partial] ticker=%s step=summary: the half-year filer's newest "
                    "back-to-back reports (%s) cover %d of 4 quarters — the T12M is their sum "
                    "scaled to a year, an annualised estimate, not a reported year",
                    ticker or "?", ", ".join(trailing_cash.periods), trailing_cash.quarters,
                )
            to_yield = _TRAILING_POINTS / trailing_cash.quarters / current_market_cap * 100
            t12m_div_yield = round(trailing_cash.dividend * to_yield, 2)
            t12m_bb_yield = round(trailing_cash.buyback * to_yield, 2)
        elif current_market_cap and current_market_cap > 0:
            # Fewer than four known quarters are annualised (x 4/N), never read as a year.
            # `x * 4 / N` is exact for N == 4 (a power-of-two scale), so the full-window
            # answer is bit-for-bit unchanged.
            known = len(last_4)
            if known < _TRAILING_POINTS:
                logger.warning(
                    "[soc-ttm-partial] ticker=%s step=summary known=%d: only %d quarter(s) "
                    "with a cash-flow row in the trailing window (%s of %d displayed) — the "
                    "T12M is their sum x %d/%d over the current cap, an annualised estimate, "
                    "not a reported year",
                    ticker or "?", known, known,
                    ", ".join(dp.period for dp in last_4), len(data_points),
                    _TRAILING_POINTS, known,
                )
            annual_div_amount = total_div_amount * _TRAILING_POINTS / known
            annual_bb_amount = total_bb_amount * _TRAILING_POINTS / known
            # Convert millions back to raw for division
            t12m_div_yield = round(annual_div_amount * 1_000_000 / current_market_cap * 100, 2)
            t12m_bb_yield = round(annual_bb_amount * 1_000_000 / current_market_cap * 100, 2)
        elif last_4[-1].period not in (ttm_fallback_periods or set()):
            # Fallback: the newest measured point. Its yields are ALREADY a trailing twelve
            # months (see `_build_quarters`) — averaging four of them, as the x4 points once
            # needed, would smear the answer across seven quarters.
            t12m_div_yield = round(last_4[-1].dividend_yield, 2)
            t12m_bb_yield = round(last_4[-1].buyback_yield, 2)
        else:
            # …unless the newest point is itself the x4 fallback (no four consecutive
            # cash-flow quarters behind it): one Q4-heavy quarter x4 is not a year. The mean
            # of the last four measured points is the old x4-era estimate, smoother than
            # any single one of them (round-2 R48).
            t12m_div_yield = round(sum(dp.dividend_yield for dp in last_4) / len(last_4), 2)
            t12m_bb_yield = round(sum(dp.buyback_yield for dp in last_4) / len(last_4), 2)

        total_yield = round(t12m_div_yield + t12m_bb_yield, 2)

        # Share count change: oldest → newest across all data points.
        # Pick the oldest and newest points that actually REPORT a share count.
        # Anchoring on `data_points[0]`/`[-1]` regardless meant one unreported
        # quarter at either end produced a ±100% change out of nothing. With fewer than
        # two reported counts the change is UNKNOWN: 0.0 stays on the wire (a
        # non-Optional Double on shipped iOS) and `share_count_change_known` says so.
        # An EPS ESTIMATE is not a reported count (see the docstring).
        estimated = estimated_share_periods or set()
        measured = [
            dp for dp in data_points
            if dp.shares_outstanding is not None and dp.shares_outstanding > 0
            and dp.period not in estimated
        ]
        share_count_change_known = len(measured) >= 2
        change_from: Optional[str] = None
        change_to: Optional[str] = None
        if share_count_change_known:
            oldest_shares = measured[0].shares_outstanding
            newest_shares = measured[-1].shares_outstanding
            share_count_change = round(
                (newest_shares - oldest_shares) / oldest_shares * 100, 2
            )
            # The window the change is measured over: reported counts only (2026-12-21).
            change_from, change_to = measured[0].period, measured[-1].period
        else:
            share_count_change = 0.0

        if not yields_known:
            return SignalOfConfidenceSummarySchema(
                share_count_change=share_count_change,
                share_count_change_known=share_count_change_known,
                share_count_change_from=change_from,
                share_count_change_to=change_to,
                buyback_status=self._buyback_verdict_without_yield(share_count_change),
                yields_known=False,
            )

        return SignalOfConfidenceSummarySchema(
            total_yield=total_yield,
            dividend_yield=t12m_div_yield,
            buyback_yield=t12m_bb_yield,
            share_count_change=share_count_change,
            share_count_change_known=share_count_change_known,
            share_count_change_from=change_from,
            share_count_change_to=change_to,
            buyback_status=self._classify_buyback(t12m_bb_yield, share_count_change),
        )

    # ── Buyback status ────────────────────────────────────────────

    @staticmethod
    def _classify_buyback(
        t12m_buyback_yield: float, share_count_change: float
    ) -> str:
        """Buyback verdict from share-count change + buyback yield.

        Lifted out of `_build_dividend_info` because it never depended on dividends
        in the first place. That function returns None the moment `dividend_history`
        is empty — which is every non-payer, including AMZN, BRK-B and NFLX, three of
        the largest repurchasers on the market — so their buyback verdict was computed
        and then thrown away. The report's fallback then asserted a flat "Low".

        The share change is graded AS PRINTED (2026-12-21, SOC-IOS-5): one decimal, half away
        from zero (`_printed_share_change`) — a +0.04% change read "Diluting (Mild)" beside a
        card that prints "0.0%".
        """
        printed = _printed_share_change(share_count_change)
        if printed > 2.0:
            return "Diluting"
        if printed > 0:
            return "Diluting (Mild)"
        if t12m_buyback_yield < 1.0:
            return "Low"
        if t12m_buyback_yield < 2.0:
            return "Moderate"
        if t12m_buyback_yield < 4.0:
            return "High"
        return "Very High"

    @classmethod
    def _buyback_verdict_without_yield(cls, share_count_change: float) -> str:
        """The verdict when the buyback yield is unknown: dilution rests on the share count
        alone and stands; every other step of the ladder needs the yield. Graded as printed,
        like `_classify_buyback`."""
        if _printed_share_change(share_count_change) > 0:
            return cls._classify_buyback(0.0, share_count_change)
        return _VERDICT_UNKNOWN

    # ── Dividend info ─────────────────────────────────────────────

    @staticmethod
    def _annual_dividend_map(rows: Any) -> Dict[str, float]:
        """``{fiscal_year: dividendPerShare}`` from `ratios` (period=annual).

        Keyed by `annual_fiscal_year` — FMP ``fiscalYear`` first, the same field
        `_build_quarters` reads a quarter's year from (else the year of ``date`` - 7 days,
        so a 52/53-week year closing 2026-01-03 is 2025). It was keyed by the year of the
        fiscal-year-END date, so for a company that names its year by the START (Home
        Depot's FY ending 2026-02-01 is fiscal 2025) every quarter looked up its
        neighbouring year: the card read "FY2026" beside "Q4 '25" bars, an initiator's
        first paying year was zeroed, and a suspender's zero year charted again. Two rows
        mapping to one year keep the later-dated row, not whichever came last.
        """
        return {
            year: _safe_float(row, "dividendPerShare")
            for year, row in SignalOfConfidenceService._annual_dividend_rows(rows).items()
        }

    @staticmethod
    def _annual_dividend_rows(rows: Any) -> Dict[str, Dict[str, Any]]:
        """``{fiscal_year: the row whose dividendPerShare is that year's}``: the selection
        `_annual_dividend_map` reads (a usable, non-negative amount; two rows for one year keep
        the later-dated), so a year's amount and its ``reportedCurrency`` always come from ONE
        row (2026-12-22)."""
        chosen: Dict[str, Dict[str, Any]] = {}
        dated: Dict[str, str] = {}
        if not isinstance(rows, list):
            return chosen
        for row in rows:
            if not isinstance(row, dict):
                continue
            date = str(row.get("date") or "")[:10]
            year = annual_fiscal_year(row)
            if len(year) != 4 or not year.isdigit():
                continue
            value = _safe_float(row, "dividendPerShare")
            if value is None or value < 0:
                continue
            if year in chosen and date <= dated[year]:
                continue
            chosen[year] = row
            dated[year] = date
        return chosen

    @staticmethod
    def _common_dividend_shares(annual_cashflow: Any) -> Dict[str, float]:
        """``{fiscal_year: common share of that year's dividend cash}``, 0.0-1.0, from the
        ANNUAL cash-flow statement — only for years whose split can actually be read.

        `ratios.dividendPerShare` is FMP's ``|netDividendsPaid| / weightedAverageShsOut``,
        and ``netDividendsPaid`` is common PLUS preferred (verified 2026-10-05: WFC FY2025
        2.0396 = 6,484M / 3,179M shares, its common line alone 1.7093 against a declared
        $1.70; CRWV FY2025 0.0667 = 29M of Series C PREFERRED dividends / 435M shares,
        common 0). This is the fraction that turns it back into a common figure.

        A year is left out — its record then stays exactly as FMP sent it — when the
        split is unknowable: either ``commonDividendsPaid`` or ``preferredDividendsPaid``
        missing (or not a number), the two not adding up to ``netDividendsPaid`` (within
        `_COMMON_SPLIT_TOLERANCE` / `_COMMON_SPLIT_SLACK_USD` — a row that zeroed both lines
        and kept only the net must never read as "0% common" and erase a real payer), or
        nothing paid at all. With no net, the total is common + preferred. A row that is not
        annual (``period`` other than ``FY``) is never read: a quarter's split is not the
        year's. Two rows for one fiscal year keep the later ``date``, the
        `_annual_dividend_map` rule. Outflows are negative; an inflow (a refund, a sign
        error) on the common line counts as no common dividend, and the fraction is clamped
        to 1.0.
        """
        rows_by_year: Dict[str, Dict[str, Any]] = {}
        if not isinstance(annual_cashflow, list):
            return {}
        for row in annual_cashflow:
            if not isinstance(row, dict):
                continue
            period = str(row.get("period") or "").strip().upper()
            if period and period != "FY":
                continue
            year = annual_fiscal_year(row)
            if len(year) != 4 or not year.isdigit():
                continue
            date = str(row.get("date") or "")[:10]
            kept = rows_by_year.get(year)
            if kept is not None and date <= str(kept.get("date") or "")[:10]:
                continue
            rows_by_year[year] = row

        shares: Dict[str, float] = {}
        for year, row in rows_by_year.items():
            common = _safe_float(row, "commonDividendsPaid")
            preferred = _safe_float(row, "preferredDividendsPaid")
            if common is None or preferred is None:
                # Without BOTH lines the row does not say where the rest of the net went.
                continue
            total = _safe_float(row, "netDividendsPaid")
            if total is None:
                total = common + preferred
            elif abs(common + preferred - total) > max(
                _COMMON_SPLIT_TOLERANCE * abs(total), _COMMON_SPLIT_SLACK_USD
            ):
                # The two lines do not add up to the net (a vendor row that zeroed both
                # and kept only `netDividendsPaid`): the split is unknown, and reading it as
                # "0% common" would erase a real payer's dividend.
                continue
            total_out = max(0.0, -total)
            if total_out <= 0:
                continue
            common_out = max(0.0, -common)
            shares[year] = min(1.0, common_out / total_out)
        return shares

    @staticmethod
    def _dividend_years_without_split(annual_ratios: Any, shares: Dict[str, float]) -> List[str]:
        """Fiscal years (sorted) whose per-share record is POSITIVE but which
        `_common_dividend_shares` could not split — exactly the years the record stands for
        as FMP sent it, preferred dividends included. A zero or missing year needs no split."""
        years: Set[str] = set()
        if not isinstance(annual_ratios, list):
            return []
        for row in annual_ratios:
            if not isinstance(row, dict):
                continue
            year = annual_fiscal_year(row)
            dps = _safe_float(row, "dividendPerShare")
            if len(year) == 4 and year.isdigit() and dps is not None and dps > 0 \
                    and year not in shares:
                years.add(year)
        return sorted(years)

    @classmethod
    def _common_dividend_ratios(
        cls, annual_ratios: Any, annual_cashflow: Any, ticker: str = ""
    ) -> List[Dict[str, Any]]:
        """`annual_ratios` with each year's ``dividendPerShare`` scaled to its COMMON part.

        Every reader of the per-share record — `_pays_common_dividend`, the per-fiscal-
        year bar gate (`_annual_dividend_map`), `_build_annual_dividends`, the growth and
        the initiation check — reads these rows, so one correction here keeps them in
        step. Rows are copied, never mutated. A year without a readable split
        (`_common_dividend_shares`) keeps FMP's figure, as does a zero or missing one.

        The shape this exists for: CRWV (TestFlight 1.0 (11), 2026-10-04). It has never
        declared a common dividend; FY2024 / FY2025 read 0.1428 / 0.0667 per share from
        Series C preferred dividends, so it passed as a payer, the per-year gate kept a
        $2.59M preferred payment FMP mis-tagged `commonDividendsPaid` in the Q2 2025
        quarterly row (a lone "$3M" dividend bar on a $47B company), and the card showed
        a dividend history. Its annual rows book both years as 100% preferred → 0.0.
        """
        if not isinstance(annual_ratios, list):
            return annual_ratios
        shares = cls._common_dividend_shares(annual_cashflow)
        if not shares:
            return list(annual_ratios)
        corrected: List[Dict[str, Any]] = []
        changed: List[str] = []
        for row in annual_ratios:
            if not isinstance(row, dict):
                corrected.append(row)
                continue
            year = annual_fiscal_year(row)
            dps = _safe_float(row, "dividendPerShare")
            share = shares.get(year)
            if dps is None or dps <= 0 or share is None or share >= _COMMON_SHARE_UNCHANGED:
                corrected.append(row)
                continue
            common_dps = dps * share
            corrected.append({**row, "dividendPerShare": common_dps})
            changed.append(f"FY{year} {dps:.4f} -> {common_dps:.4f} (common {share:.1%})")
        if changed:
            logger.info(
                "[soc-dividend-common-share] ticker=%s step=annual_dividends: the per-share "
                "record includes non-common (preferred) dividends — scaled to the common "
                "share of each year's dividend cash: %s",
                ticker or "?", "; ".join(changed),
            )
        return corrected

    @staticmethod
    def _dividends_on_sound_counts(
        annual_ratios: List[Dict[str, Any]],
        annual_share_counts: Dict[str, float],
        quarters_by_year: Dict[str, List[Tuple[Optional[float], Optional[float]]]],
        ticker: str = "",
    ) -> List[Dict[str, Any]]:
        """`annual_ratios` without a dividend per share FMP divided by a wrong annual share count.

        Bank of Nova Scotia's 2026 was divided by 876.8M (the CAD to USD rate) where its quarters hold
        1,207M to 1,235M: 6.66 for 4.77, and "growth 75.7% over 5 years". A year is refused when its
        annual count (``annual_share_counts``) lies more than `_WRONG_COUNT` outside the counts of its
        four quarters (``quarters_by_year``, three of them known) while the last year that stood lies
        inside. When that one is outside too, the two statements are on different bases (a split
        restated in one of them first) and every year must stay on the same one.

        A refused year is put on its quarters' average count, but only when each quarter holds one
        like payment. Otherwise it is LEFT OUT: Toronto-Dominion pays on the last day of January, April,
        July and October, a weekend moves a payment into the next quarter, and its 2026 holds three.
        Over the right count that reads as a cut of 23% that never happened.

        For the card alone. The payer verdict and the bars' per-year gate read the whole record."""
        average: Dict[str, Optional[float]] = {}
        stood: Optional[float] = None
        for year in sorted(annual_share_counts):
            annual = annual_share_counts[year]
            rows = quarters_by_year.get(year, [])
            known = [count for count, _paid in rows if count]
            if len(rows) == 4 and len(known) >= 3 and stood is not None:
                low, high = min(known) * (1.0 - _WRONG_COUNT), max(known) * (1.0 + _WRONG_COUNT)
                if low <= stood <= high and not low <= annual <= high:
                    paid = [p or 0.0 for _count, p in rows]
                    even = min(paid) > 0 and max(paid) <= _EVEN_PAYMENTS * min(paid)
                    average[year] = sum(known) / len(known) if even else None
                    continue
            stood = annual
        out: List[Dict[str, Any]] = []
        said: List[str] = []
        for row in annual_ratios:
            year = annual_fiscal_year(row)
            dps = _safe_float(row, "dividendPerShare")
            if year not in average or dps is None or dps <= 0:
                out.append(row)
                continue
            annual, count = annual_share_counts[year], average[year]
            detail = f"FY{year} {dps:.4f} over {annual / 1e6:,.1f}M shares"
            if count is None:
                said.append(f"{detail} left out: its quarters do not hold four like payments")
                continue
            out.append({**row, "dividendPerShare": dps * annual / count})
            said.append(f"{detail} -> {dps * annual / count:.4f} over {count / 1e6:,.1f}M")
        if said:
            logger.warning(
                "[soc-dividend-count] ticker=%s step=annual_dividends: the annual share count is "
                "contradicted by the year's own quarters: %s", ticker or "?", "; ".join(said),
            )
        return out

    @staticmethod
    def _initiation_observed(rows: Any, series: List[AnnualDividendSchema]) -> bool:
        """True when the series' first paying year is one we watched the company START.

        The discriminator for a PARTIAL first year. `dividendPerShare` is a full-calendar
        -year total, so a company that initiates in Q2 or Q4 books a fraction of its
        run-rate in that year — and `_build_annual_dividends` trims the leading zeros, so
        that stub becomes `series[0]` and any growth measured from it is inflated.

        Requires an OBSERVED zero in the immediately preceding year, not a guess from the
        shape of the numbers. A mature payer whose window merely begins mid-stream has no
        such zero and is left alone; inferring "partial" from a large year-two rise would
        discard genuine raises.
        """
        if not series:
            return False
        by_year = SignalOfConfidenceService._annual_dividend_map(rows)
        try:
            prior = str(int(series[0].year) - 1)
        except (TypeError, ValueError):
            return False
        return by_year.get(prior) == 0.0

    @staticmethod
    def _build_annual_dividends(rows: Any) -> List[AnnualDividendSchema]:
        """Dividends per share by completed fiscal year, oldest first.

        Source is `ratios` (period=annual) — entitled, and verified exact against declared
        totals (KO 2024 = 1.9399 against a declared $1.94; 2025 = 2.0402 against $2.04).

        **Leading zeros are trimmed, interior and trailing zeros are kept.** The two look
        identical in the raw feed and mean opposite things: META and GOOGL read
        `0, 0, 0, 0, 2.0016, 2.1119` because they did not pay before 2024, while Intel
        reads `1.4598, 0.7370, 0.3736, 0.0000` because it wound its dividend down and
        suspended it. Rendering META's four $0.00 years would be noise; dropping Intel's
        would delete the most important fact in the series. A company that has never paid
        trims to nothing at all, which is how a non-payer ends up with no series rather
        than a flat line at zero.
        """
        by_year = SignalOfConfidenceService._annual_dividend_map(rows)
        # Each year names the currency of the row its amount came from (2026-12-22).
        source = SignalOfConfidenceService._annual_dividend_rows(rows)
        series = [
            AnnualDividendSchema(
                year=y, per_share=round(by_year[y], 4),
                currency=currency_code(source[y].get("reportedCurrency")),
            )
            for y in sorted(by_year)
        ]
        first_paid = next((i for i, p in enumerate(series) if p.per_share > 0), None)
        return [] if first_paid is None else series[first_paid:]

    @staticmethod
    def _dividend_growth(
        series: List[AnnualDividendSchema],
        first_year_partial: bool = False,
    ) -> Tuple[Optional[float], Optional[int]]:
        """Total growth across the series, or ``(None, None)`` when it is undefined.

        Undefined is not zero. The series always starts at the first paying year (see
        above), so a company that began paying inside the window has exactly ONE point and
        no rate — "+infinity%" is not a fact about GOOGL. A company that cut to nothing
        does have one, and it is -100%, which is the number a reader most needs to see.

        ⚠️ `first_year_partial` drops that first year, and it matters more than it looks.
        `dividendPerShare` is a full-CALENDAR-year total, so an initiation part-way
        through the year books a fraction of the run-rate. Measured live: GOOGL 2024 =
        0.60 (three $0.20 payments) against 2025 = 0.83 (0.20 + three 0.21) rendered
        "Dividend Growth +38.3% over 1y" in the gain colour, for a per-quarter dividend
        that went 0.20 -> 0.21. Worse for a Q4 initiation that is never raised again:
        0.25 then 1.00 five years running reads "+300.0% over 5y" for a FLAT dividend.
        Same class as the `0 -> N` case already handled by trimming; this one was missed
        because a stub year is non-zero. Dropping it can leave fewer than two full years,
        and then undefined is the honest answer — exactly as it already is above.
        """
        if first_year_partial:
            series = series[1:]
        # 2026-12-22: never across a change of reporting currency (TWD a share over USD a
        # share is not growth): measured over the newest currency's years, and fewer than two
        # there is undefined, like any short series. A cut to nothing is -100% in any currency.
        if not (series and series[-1].per_share == 0):
            series = SignalOfConfidenceService._newest_currency_years(series)
        if len(series) < 2:
            return None, None
        first, last = series[0].per_share, series[-1].per_share
        if first <= 0:
            return None, None
        years = int(series[-1].year) - int(series[0].year)
        if years <= 0:
            return None, None
        return round((last / first - 1.0) * 100.0, 1), years

    @staticmethod
    def _newest_currency_years(series: List[AnnualDividendSchema]) -> List[AnnualDividendSchema]:
        """The trailing years of ``series`` in its newest stated currency (2026-12-22). A
        series in one currency, or naming none, comes back whole. In one naming two or more, a
        year in another currency, or naming none (it could be either), ends the run."""
        codes = [getattr(a, "currency", None) for a in series]
        if len(set(codes) - {None}) < 2:
            return series
        newest = next(c for c in reversed(codes) if c)
        start = len(series)
        while start > 0 and codes[start - 1] == newest:
            start -= 1
        return series[start:]

    @staticmethod
    def _verdict_points(
        data_points: Optional[List[Any]],
        missing_cash_flow_periods: Optional[Set[str]] = None,
        ttm_fallback_periods: Optional[Set[str]] = None,
        trailing_points: int = _TRAILING_POINTS,
    ) -> Tuple[Optional[Any], List[Any]]:
        """``(newest, baseline)`` — the two sides of the relative dividend verdict.

        ``newest`` is the newest point whose cash is KNOWN (a quarter with no cash-flow row
        — in ``missing_cash_flow_periods`` or flagged ``cash_flow_reported=False`` — is
        skipped); ``baseline`` the known points at least ``trailing_points`` older than
        it (four quarters, or a half-year filer's two halves), so their trailing windows never overlap the newest one — minus any x4-fallback
        point (round-2 R48): a lumpy single quarter x4 is not a trailing twelve months, and
        an annual payer's x4 Q2 (4x its yield) and Q3 (0%) dragged a flat payer's baseline
        to half its real yield ("Very High" for a dividend that never moved). Whether
        ``newest`` is itself a fallback is the CALLER's check. Shared by
        `_build_dividend_info` and the builder's spin-off gate, so the lookup is spent
        exactly when the relative verdict can run.
        """
        missing = missing_cash_flow_periods or set()
        fallback = ttm_fallback_periods or set()
        points = [dp for dp in (data_points or []) if _cash_known(dp, missing)]
        if not points:
            return None, []
        baseline = [
            dp for dp in points[:-trailing_points]
            if getattr(dp, "period", None) not in fallback
        ]
        return points[-1], baseline

    def _build_dividend_info(
        self,
        dividend_history: List[Dict[str, Any]],
        t12m_dividend_yield: float,
        t12m_buyback_yield: float,
        share_count_change: float = 0.0,
        data_points: Optional[List] = None,
        annual_ratios: Optional[List[Dict[str, Any]]] = None,
        ex_dividend_dates: Optional[List[str]] = None,
        pays_common_dividend: Optional[bool] = None,
        missing_cash_flow_periods: Optional[Set[str]] = None,
        spinoff_in_window: bool = False,
        ttm_fallback_periods: Optional[Set[str]] = None,
        ticker: str = "",
        yields_known: bool = True,
        trailing_points: int = _TRAILING_POINTS,
        half_year_periods: Optional[Set[str]] = None,
    ) -> Optional[DividendInfoSchema]:
        """Build DividendInfo for a company that actually pays a dividend.

        ``missing_cash_flow_periods`` (labels whose cash is unknown), and any point flagged
        ``cash_flow_reported=False`` (P19), are left out of every average below. ``ttm_fallback_periods`` (labels whose yield is the single quarter
        x4) are left out of the verdict's baseline, and a fallback NEWEST point refuses the
        relative verdict (round-2 R48). ``spinoff_in_window`` refuses it too: before a spin-off
        FMP's historical cap is back-computed from the spin-adjusted prices, so it is too
        small by the spin factor and every older yield is inflated by it — a payer whose
        real yield never moved read "Low" (measured: a factor-2 spin, 4,4,4,4,4,2,2,2).

        ⚠️ THE GATE IS NOT `dividend_history`. It used to be, and that turned the whole
        card off for EVERY ticker on 2026-09-03: FMP's `/dividends` went outside the signed
        Order Form and answers 402, so `dividend_history` is now permanently `[]` — while
        every number this card renders is still perfectly available. `five_year_avg_yield`
        and `status` come from `data_points[].dividend_yield`, which is counted per share
        (`_per_share_yields`) or by `_build_data_points` from cash-flow `dividendsPaid` over
        historical market cap, and has never touched `/dividends` at all.

        So the gate is "does this company pay a dividend", answered by the yield. The one
        genuine loss is the per-payment metadata: the ex-dividend and payment dates below
        degrade to None, and the iOS card already renders "N/A" for a nil date rather than
        inventing one.
        """
        annual = self._build_annual_dividends(annual_ratios)
        # The verdict is computed ONCE in `_build_signal_of_confidence` and shared with
        # `_build_data_points`; callers that skip the builder (tests, older call sites)
        # get the same answer derived here from the record alone.
        if pays_common_dividend is None:
            pays_common_dividend = self._pays_common_dividend(annual_ratios)
        if pays_common_dividend is True:
            pays_dividend = True
        elif pays_common_dividend is False:
            # We HAVE the authoritative per-share record and it says the company does not
            # pay NOW. Trust it over the cash-flow yield, which is not the same question:
            # it is `dividendsPaid / market cap`, and that line picks up preferred and
            # one-off distributions. Measured — TSLA, which has never paid a common
            # dividend, shows a 0.01% trailing yield from a single quarter and used to
            # render a whole dividend card of em dashes on the strength of it.
            #
            # Two different "no": a company that has NEVER paid gets no card; a company
            # that STOPPED (INTC: 1.46 → 0.74 → 0.37 → 0 across FY2022-25) keeps it, because
            # the suspension IS the story — "Dividend / Share $0.00, −100% over 5y". The
            # bars are zeroed either way (`_build_data_points`); only the card's history
            # survives. Pinned by tests/test_annual_dividends.py::test_a_suspended_payer_keeps_its_card.
            pays_dividend = any(a.per_share > 0 for a in annual)
        else:
            # No series at all (the `ratios` fetch failed). Fall back to the yield rather
            # than hiding a real payer's card because one upstream call went down.
            pays_dividend = (
                t12m_dividend_yield > 0
                or any(getattr(dp, "dividend_yield", 0) > 0 for dp in (data_points or []))
            )
        if not dividend_history and not pays_dividend:
            return None
        growth_pct, growth_years = self._dividend_growth(
            annual, self._initiation_observed(annual_ratios, annual)
        )

        # Sort descending by date to find most recent
        sorted_divs = sorted(
            dividend_history,
            key=lambda d: d.get("date") or "",
            reverse=True,
        )

        # Most recent dividend entry
        latest = sorted_divs[0] if sorted_divs else {}
        ex_date = (latest.get("date") or "")[:10] or None
        # Fall back to the DERIVED dates (newest first). Only the date is recoverable this
        # way — the step size implies an amount to ~1%, which is not good enough to print
        # as money, so `payment_date` below stays absent and the amounts come from
        # `annual_ratios`.
        if not ex_date and ex_dividend_dates:
            ex_date = str(ex_dividend_dates[0])[:10] or None
        payment_date = (latest.get("paymentDate") or latest.get("payment_date") or "")[:10] or None

        # Historical average DIVIDEND yield from the quarterly data points.
        #
        # This value is compared against the T12M DIVIDEND yield below, so it
        # must be dividend-only. It previously summed `dividend_yield +
        # buyback_yield` and was then divided into a dividend-only numerator —
        # any large repurchaser got a systematically depressed ratio and was
        # mislabelled "Low". (Verified: 0.5% dividends + 3.5% buybacks every
        # quarter -> avg 4.0 -> ratio 0.125 -> "Low", for a company yielding
        # exactly its own average.)
        #
        # NOTE the window is the available data points (<= 8 quarters, see
        # _build_quarters), NOT five years — the schema field is named
        # `five_year_avg_yield` for backward compatibility with the shipped iOS
        # DTO, but it is a trailing average over whatever history we hold, and
        # `avg_yield_window` now says how much ("8Q"), so the card stops claiming "5Y".
        missing = missing_cash_flow_periods or set()
        points = [dp for dp in (data_points or []) if _cash_known(dp, missing)]
        five_year_avg_yield = 0.0
        avg_yield_window: Optional[str] = None
        if len(points) >= 4:
            dividend_yields = [dp.dividend_yield for dp in points]
            five_year_avg_yield = round(
                sum(dividend_yields) / len(dividend_yields), 2
            )
            avg_yield_window = f"{len(points)}Q"
            halves = sum(dp.period in half_year_periods for dp in points) if half_year_periods else 0
            if halves:
                # A half-year point spans two quarters: eight of them are "4Y", not "8Q".
                span = len(points) + halves
                avg_yield_window = f"{span // 4}Y" if span % 4 == 0 else f"{span}Q"
        else:
            # Fallback: use dividend history only
            yearly_yields: dict[str, float] = defaultdict(float)
            for d in sorted_divs:
                y = _safe_float(d, "yield")
                date_str = (d.get("date") or "")[:4]
                if y is not None and y > 0 and date_str:
                    yearly_yields[date_str] += y
            sorted_years = sorted(yearly_yields.keys(), reverse=True)
            annual_values = [yearly_yields[yr] for yr in sorted_years if yearly_yields[yr] > 0]
            annual_values = annual_values[:5]
            five_year_avg_yield = round(
                sum(annual_values) / len(annual_values), 2
            ) if annual_values else 0.0
            avg_yield_window = f"{len(annual_values)}Y" if annual_values else None
        if five_year_avg_yield <= 0:
            # No average to label (iOS renders the 0.0 as "—").
            avg_yield_window = None

        # Dividend yield status: compare the trailing yield to its own history.
        #
        # ⚠️ BOTH SIDES MUST USE THE SAME DENOMINATOR, and they did not. `t12m_dividend_yield`
        # (the summary) divides the last four quarters' dividends by the **current** market
        # cap, while `five_year_avg_yield` averages per-quarter yields each divided by that
        # quarter's **point-in-time** cap. So a stock that merely re-rated upward scored low
        # with no change whatsoever in its payout.
        #
        # Measured across 8 mega-caps, 4 changed verdict once the bases matched:
        #   JNJ  Low -> Fair   (a dividend king reported as "Low")
        #   MSFT Fair -> High     KO Fair -> High     WMT High -> Fair
        #
        # Same class as the bug the `five_year_avg_yield` comment above already fixed once
        # (a div+buyback denominator under a dividend-only numerator) — one layer deeper.
        # The verdict also reaches the 20-credit report via `capital_allocation.dividend_status`.
        #
        # `summary.dividend_yield` itself is untouched: it is a genuine current-cap yield and
        # is rendered as such elsewhere. Only the COMPARISON is put on a consistent footing.
        #
        # ⚠️ AND THE BASELINE MUST EXCLUDE THE NUMERATOR. Putting the trailing window on a
        # point-in-time basis fixed the units but made the ratio SELF-REFERENTIAL, because
        # `five_year_avg_yield` averages ALL points — the same four among them. Measured on
        # the intermediate version:
        #   4 points (all we hold for a recent initiator) -> ratio is IDENTICALLY 1.0,
        #     so a 0.05% token yield published as green "High";
        #   8 flat points -> ratio exactly 1.0, the first value of the "High" bucket, and a
        #     0.3% wiggle flipped the verdict Fair <-> High;
        #   8 points across a 40% dividend CUT -> still "Fair", because ratio = 2B/(A+B)
        #     compresses everything toward 1.0 and puts the ladder's ends out of reach.
        # So the baseline is the OLDER points only. `five_year_avg_yield` keeps its meaning
        # (the published trailing average over everything we hold) — only the comparison
        # denominator changes.
        #
        # Below `_MIN_BASELINE_POINTS` older quarters there is no independent history to
        # compare against, so the ratio is refused outright and the absolute ladder runs.
        # A fabricated verdict from a degenerate ratio is worse than an absolute one.
        #
        # The points are TRAILING-TWELVE-MONTH yields now (`_build_quarters`), so the
        # trailing side is the NEWEST point alone — averaging the last four would smear
        # seven quarters together — and the baseline is the points at least four quarters
        # older (`points[:-4]`), whose windows never overlap the newest one.
        #
        # x4-FALLBACK points (no four consecutive cash-flow quarters behind them) are not on
        # that basis: they are left out of the baseline (`_verdict_points`, then
        # `_MIN_BASELINE_POINTS` is re-checked), and a fallback NEWEST point refuses the
        # ratio outright — one Q4-heavy quarter x4 read "Very High", a Q1-light one "Low".
        fallback = ttm_fallback_periods or set()
        newest_point, baseline_points = self._verdict_points(
            data_points, missing, fallback, trailing_points
        )
        comparable_t12m = (
            round(newest_point.dividend_yield, 2)
            if newest_point is not None
            else t12m_dividend_yield
        )
        baseline_yield = (
            round(sum(dp.dividend_yield for dp in baseline_points) / len(baseline_points), 2)
            if len(baseline_points) >= _MIN_BASELINE_POINTS
            else 0.0
        )
        if (
            newest_point is not None
            and getattr(newest_point, "period", None) in fallback
            and baseline_yield > 0
        ):
            logger.warning(
                "[soc-ttm-fallback-verdict] ticker=%s: the newest point %s is the single "
                "quarter x4 (no four consecutive cash-flow quarters behind it) — the "
                "relative verdict (%.2f%% vs baseline %.2f%%) is refused and the absolute "
                "ladder runs on the T12M %.2f%%",
                ticker or "?", getattr(newest_point, "period", "?"), comparable_t12m,
                baseline_yield, t12m_dividend_yield,
            )
            baseline_yield = 0.0
        if spinoff_in_window and baseline_yield > 0:
            logger.warning(
                "[soc-spinoff-baseline] ticker=%s: an unclassified adjustment (spin-off) "
                "falls inside the window — the pre-spin historical caps are too small, so "
                "the relative verdict (newest %.2f%% vs baseline %.2f%%) is refused and the "
                "absolute ladder runs on the current-cap T12M %.2f%%",
                ticker or "?", comparable_t12m, baseline_yield, t12m_dividend_yield,
            )
            baseline_yield = 0.0

        if baseline_yield > 0:
            ratio = comparable_t12m / baseline_yield
            if _ABOUT_AVERAGE[0] <= ratio < _ABOUT_AVERAGE[1]:
                # "Yielding what it always has" is FAIR, not green.
                #
                # The bare `>= 1.0 -> High` cut split hairs it cannot actually measure:
                # T at 0.993 and VZ at 1.011 are 1.8% apart in trailing yield and were
                # rendered in different colours, one of them as a positive signal. The
                # basis fix above makes that boundary far more crowded than it used to
                # be — matched denominators put a stable payer very close to 1.0 by
                # construction, where the old mismatched ones scattered.
                #
                # Deliberately a NARROW band rather than a re-centred ladder. Measured
                # over 20 real payers, re-centring to 0.85/1.15 moves 10 of them and
                # drops JNJ (0.740) and CSCO (0.727) into "Low" — reintroducing exactly
                # the dividend-king-reads-Low defect this whole section was fixing. The
                # band moves one (VZ), which is the only genuine anomaly in the sample.
                status = "Fair"
            elif ratio < 0.7:
                status = "Low"
            elif ratio < 1.0:
                status = "Fair"
            elif ratio < 1.5:
                status = "High"
            else:
                status = "Very High"
        else:
            # No historical average — classify based on absolute yield
            if t12m_dividend_yield < 1.0:
                status = "Low"
            elif t12m_dividend_yield < 2.0:
                status = "Fair"
            elif t12m_dividend_yield < 4.0:
                status = "High"
            else:
                status = "Very High"

        # Same verdict the summary carries — kept on DividendInfo too so the existing
        # iOS DividendInfoCard row is unchanged for dividend payers.
        buyback_status = self._classify_buyback(t12m_buyback_yield, share_count_change)
        if not yields_known:
            # Both ladders above read yields that were never measured (2026-12-20).
            status = _VERDICT_UNKNOWN
            buyback_status = self._buyback_verdict_without_yield(share_count_change)

        return DividendInfoSchema(
            ex_dividend_date=ex_date,
            payment_date=payment_date,
            five_year_avg_yield=five_year_avg_yield,
            status=status,
            buyback_status=buyback_status,
            annual_dividends=annual,
            dividend_per_share=annual[-1].per_share if annual else None,
            dividend_per_share_year=annual[-1].year if annual else None,
            per_share_currency=self._per_share_currency(
                annual_ratios, [a.year for a in annual], ticker,
            ),
            dividend_growth_pct=growth_pct,
            dividend_growth_years=growth_years,
            avg_yield_window=avg_yield_window,
        )


# ── Singleton ─────────────────────────────────────────────────────

_signal_of_confidence_service: Optional[SignalOfConfidenceService] = None


def get_signal_of_confidence_service() -> SignalOfConfidenceService:
    global _signal_of_confidence_service
    if _signal_of_confidence_service is None:
        _signal_of_confidence_service = SignalOfConfidenceService()
    return _signal_of_confidence_service
