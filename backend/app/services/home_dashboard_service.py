"""
Home Dashboard Service — aggregates the redesigned Caydex Home screen
(`HomeDashboardView`) into a single response.

Six sections ride one `HomeDashboardResponse`: the "Market Pulse" strip (five ETF
proxies plus a Bitcoin tile, each with a live quote and an intraday sparkline), the
Daily Scanners, the App-Exclusive Signals (`signals_service`), the Emerging Frontiers
themes, the caller's watchlist strip and the Trillion-Dollar Club group
(`trillion_club_service`). Each one is built behind its own cache and timeout guard,
so a slow or failed section costs that section only.

Caching (CLAUDE.md invariant 4, lite):
- Every section except the watchlist strip is GLOBAL (one class-level cache shared by
  every caller). The pulse is fast-moving, so its in-memory tier lives 60 s
  (`_CACHE_TTL_SECONDS`, 45 s when degraded). A Supabase tier would only serve stale
  prices here, so it is intentionally omitted. Its regular-hours intraday sparklines (and
  the scanners' rank-1 lines) are memoized per symbol outside the regular session, where a
  finished session's bars cannot change (`_SPARK_MEMO_POST_CLOSE_DELAY_SECONDS`).
- An `_inflight` dedup future collapses concurrent cold-cache loads into ONE
  fan-out, preventing a thundering herd when many users open Home at once.
- Nobody should pay a cold build on the request path. `warm_all` (the boot warm) and
  `refresh_due_sections` (called every `HOME_WARM_TICK_SECONDS` by the Home warmer in
  `main.py`, around the clock) rebuild each shared section, plus the screener universe
  every equity quote reads, BEFORE its TTL runs out (the `_*_REFRESH_AHEAD_SECONDS`
  constants). A forced rebuild skips only the freshness check and still leads or joins
  the section's `_inflight` future, so there are never two builds of one section.
- When a guard times out, a cached copy is served only while it is still honest: under
  an age ceiling and from the same trading session (`_stale_serve_problem`), so
  yesterday's movers never appear under today's header. Past that the section ships
  empty and iOS hides it.

Each symbol degrades gracefully: a failed quote/history drops that one tile
rather than failing the whole strip.
"""

import asyncio
import functools
import hashlib
import json
import logging
import math
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple

from app.config import Settings, settings
from app.database import get_supabase
from app.utils.inflight import fail_shared_future
from app.utils.share_classes import least_cap
from app.services.active_group_service import (
    ActiveGroupUnavailable,
    fetch_ticker_metadata,
    get_active_group,
)
from app.integrations.fmp import get_fmp_client, FMPClient
from app.integrations.finra_short_interest import get_short_interest
from app.services.asset_class import trades_extended_hours, resolve_asset_class
from app.services.crypto_names import display_name_for_row
from app.services.free_float import (
    company_count,
    float_problem,
    newest_float_row,
    read_float_row,
    remembered_float_row,
    short_percent_of_float,
)
from app.services.chart_helper import (
    FULL_SPAN,
    fetch_chart_data,
    intraday_span,
    sparkline_precision,
)
# Pure tier table — no I/O and no service imports, so this is cycle-safe at module level
# (unlike signals_service, which imports FROM here and must stay function-local below).
from app.services.entitlements import (
    TIER_PRO,
    required_tier_for_signals,
    signals_unlocked,
)
from app.utils.market_hours import (
    ET as _ET_ZONE,
    SESSION_AFTERHOURS,
    SESSION_CLOSED,
    SESSION_PREMARKET,
    SESSION_REGULAR,
    last_completed_close,
    previous_trading_day,
    session_phase,
    session_trading_date,
)
from app.schemas.home_dashboard import (
    HomeDashboardResponse,
    MarketPulseItemResponse,
    ScannerGroupResponse,
    ScannerGroupsResponse,
    ScannerRowResponse,
    ThemesGroupResponse,
    TrendingThemeResponse,
)
from app.schemas.trillion_club import TrillionClubGroupResponse
from app.schemas.themes_detail import (
    THEME_NEWS_LIMIT,
    ThemeChangeResponse,
    ThemeConstituentResponse,
    ThemeDetailResponse,
    ThemeInsightResponse,
    ThemeNewsItemResponse,
    ThemePerformanceResponse,
    ThemePeriodReturnResponse,
)
from app.services.price_service import _UNIVERSE_TTL as _PRICE_UNIVERSE_TTL_SECONDS, price_source
from app.services.short_interest_basis import split_factor_since
from app.services.listing_status_service import get_delisted_many
from app.services.tracking_service import (
    extended_fields,
    get_extended_prints,
    overnight_fields,
)
from app.services.market_movers_service import (
    _UNIVERSE_TTL as _MOVERS_UNIVERSE_TTL_SECONDS,
    get_market_movers_service,
)

logger = logging.getLogger(__name__)


# ── Market Pulse universe ─────────────────────────────────────────────
# Order is meaningful — it drives the card order in the iOS strip.
# Every one of these was a blocked symbol — `^GSPC`, `^IXIC`, `^DJI`, `BTCUSD`, `GCUSD`,
# `CLUSD` — so `price_service.get_quote` short-circuited on all six and the strip rendered
# ZERO tiles. It is the first thing on the first screen.
#
# ⚠️ The tiles are now ETFs, and the `name` says so. A tile reading "S&P 500 · $770" would
# be off by a factor of ten against an index near 6,600; the fund's own name and price
# agree with each other. Proxy fidelity is measured — SPY TE 1.15%, DIA 0.81%, ONEQ 1.28%
# against a SPY-vs-VOO floor of 0.78% — and `^IXIC` uses ONEQ, NOT QQQ, because QQQ tracks
# the Nasdaq-100 (TE 4.55%, +2.54pp/yr) while this tile is the Composite.
#
# Gold is the physically-backed fund (drift = expense ratio). Crude is dropped rather than
# proxied: USO ran +202pp against WTI over 5.5 years, which is roll yield, not tracking.
# FRED's WTI spot is not usable HERE — the tiles carry a live intraday sparkline and FRED
# publishes ~5 business days behind.
#
# ⚠️ BITCOIN IS NOT IN THIS LIST, AND THAT IS DELIBERATE — see `_CRYPTO_PULSE_SYMBOL`.
#
# It is served as a sixth tile, but from a SEPARATE cache with its own TTL and outside this
# list, for two independent reasons:
#
#  1. **Completeness.** The strip's degraded-TTL gate is `len(pulse) < len(_PULSE_SYMBOLS)`.
#     Putting a symbol here that can fail on its own upstream (CoinGecko) would drop the
#     whole strip to `_CACHE_DEGRADED_TTL_SECONDS` (45s) whenever that one tile failed —
#     i.e. a CoinGecko outage would make the strip refetch MORE often, not less.
#  2. **Budget.** CoinGecko Basic is 100,000 calls/MONTH = 2.3/min sustained. This strip
#     rebuilds on a 60s TTL forever, so a BTC tile inside it costs ~86,400 calls/month —
#     ~86% of the entire monthly quota, for one tile. On its own 600s TTL it is ~8,640
#     (~8.6%). Measured against the live key on 2026-09-09: 394 calls used month-to-date.
_PULSE_SYMBOLS: List[Dict[str, str]] = [
    {"symbol": "SPY", "name": "S&P 500 ETF", "type": "etf"},
    # "Nasdaq ETF", not "Nasdaq Composite ETF" (TestFlight 2026-09-23): still ONEQ, the
    # Composite tracker — NOT QQQ, see above; the detail screen names the fund in full.
    {"symbol": "ONEQ", "name": "Nasdaq ETF", "type": "etf"},
    {"symbol": "DIA", "name": "Dow Jones ETF", "type": "etf"},
    {"symbol": "IWM", "name": "Russell 2000 ETF", "type": "etf"},
    {"symbol": "GLD", "name": "Gold ETF", "type": "etf"},
]

# The sixth tile. `type: "crypto"` is what selects the 24/7 session window for its
# sparkline; it is priced from CoinGecko via `price_service`'s `uses_coingecko_price` split.
_CRYPTO_PULSE_SYMBOL: Dict[str, str] = {
    "symbol": "BTCUSD", "name": "Bitcoin", "type": "crypto",
}
# 10 min, against the strip's 60s — see the budget note above.
_CRYPTO_PULSE_TTL_SECONDS = 600
_CRYPTO_PULSE_CACHE_KEY = "pulse:crypto"

# What a COMPLETE strip looks like to a caller: the entitled ETFs plus the crypto tile.
# Deliberately NOT used for the degraded-TTL gate — that stays on `len(_PULSE_SYMBOLS)`
# so a CoinGecko failure cannot shorten the whole strip's cache life.
_EXPECTED_PULSE_TILES = len(_PULSE_SYMBOLS) + 1


def _equity_tile_count(tiles) -> int:
    """How many of the ENTITLED-ETF tiles survived.

    The strip's degraded-TTL gate must ignore the crypto tile: it is served from a separate
    cache and a CoinGecko failure must not shorten the whole strip's cache life (an outage
    would then make it refetch MORE often). Counting the full list against
    `len(_PULSE_SYMBOLS)` also breaks the other way — a HEALTHY 6-tile strip compares
    unequal to 5 and gets pinned at the 45s degraded TTL forever.
    """
    return sum(1 for t in tiles if getattr(t, "type", None) != "crypto")



_SPARKLINE_POINTS = 30          # downsampled intraday closes per mini-chart
# ── Sparkline memo: a finished session's bars are final ──────────────
# The Home warmer rebuilds the pulse every ~40-50 s around the clock, and each build fetches
# five 5-min intraday series (`fetch_chart_data(..., "1D")`: 3 days plus a 7-day indicator
# warm-up, ~7-8 trading days, ~80-95 KB each) of which only the latest regular session is
# drawn. Outside 09:30-16:00 those regular-hours bars cannot change, so a series is memoized
# per (symbol, extended_hours) — `HomeDashboardService._spark_memo` — and reused until the
# next open. The rules (`_spark_memo_refusal` / `_spark_memo_problem`, both pure):
# - regular-hours series only: a 24/7 (crypto) or extended series is never memoized;
# - never in the regular session: there every build fetches, exactly as before;
# - fetched at least `_SPARK_MEMO_POST_CLOSE_DELAY_SECONDS` after that session's close
#   (13:00 on a half-day), so a closing bar that lands late is never frozen out;
# - its bars are the latest COMPLETED session's and reach the bell: 5-min bars are stamped at
#   their START, so a complete session ends with the bar one interval before the close (15:55,
#   or 12:55 on a half-day). `_SPARK_MEMO_COMPLETE_WITHIN_MINUTES` is that one interval, so a
#   feed still missing its final bar is refetched rather than frozen until the next open;
# - served only while that session is still the latest completed one, outside the regular
#   session (pre-market reuses the previous session's bars; 09:30 fetches again);
# - never a failure or an empty series.
# Outside the session a pulse rebuild then costs no chart call at all.
_SPARK_MEMO_POST_CLOSE_DELAY_SECONDS = 600
_SPARK_MEMO_COMPLETE_WITHIN_MINUTES = 5
# Five pulse ETFs plus the scanners' rank-1 heads; entries of an older session are dropped on
# every store, and this caps the rest.
_SPARK_MEMO_MAX_ENTRIES = 64
# 1 min — live market-data freshness ceiling. Was 300s, which meant the Market
# Pulse prices moved once every five minutes under a header that says "Markets
# Open" with a blinking green dot: the strip read as frozen, which is exactly the
# "it looks like the day is already done" complaint this change answers. The tile
# is 6 symbols behind ONE class-level cache shared by every user, so the cost of
# 5x-ing it is ~6 FMP calls/min globally — under 1% of the Premium 750/min budget.
_CACHE_TTL_SECONDS = 60
_CACHE_KEY = "dashboard"
# A build that lost tiles is cached only briefly. `_build_pulse` swallows per-tile
# failures and can NEVER raise, so "didn't raise" is not "succeeded" — without
# this, one 2-second FMP 429 pinned a partial (or empty) strip in a CLASS-level
# cache for the full 5 minutes, for every user.
_CACHE_DEGRADED_TTL_SECONDS = 45
# Ceiling on one pulse build. Scanners/signals/themes each have an 8s guard; pulse
# was the only bare `await` in the dashboard gather, so a single hung FMP call
# (30s httpx read timeout + retries) blew past the iOS 30s URLSession ceiling and
# turned the WHOLE Home screen into an error banner.
_PULSE_BUILD_TIMEOUT_SECONDS = 6
# Ceiling on the pulse's pre-market / after-hours read (`_pulse_extended_map`). It runs in
# the build's first gather, beside the quote and the sparklines, so it never adds to the
# 6 s guard serially; at the ceiling the tiles ship without a chip — never without a tile.
_PULSE_EXTENDED_TIMEOUT_SECONDS = 3
# Ceiling on serving a STALE strip from the guard's degraded paths. Unlike the
# scanners (a 20-min ranked list, where "any age" is fine), the pulse is live
# PRICES rendered under a freshly-computed "Markets Open" header with a green
# blinking dot, and nothing on the wire carries an as-of stamp. An empty build is
# deliberately never cached, so during a total FMP outage the same entry would
# otherwise be re-served forever, ageing without bound while the header keeps
# claiming the market is open. Past this ceiling the honest empty placeholder wins.
_STALE_SERVE_CEILING_SECONDS = _CACHE_TTL_SECONDS * 2   # 2 min


# ── Daily Scanners config ─────────────────────────────────────────────
# Thresholds are researched industry standards, not the mock's placeholders:
#   • RVOL ≥ 2.0× = standard "unusual volume" cutoff.
#   • Movers liquidity = price ≥ $5 (SEC penny-stock line) + avg vol ≥ 1M +
#     major exchange.
#   • Short interest ≥ 20% of float = "high" (context); list is ranked desc.
_SCANNER_ROWS = 10                          # top-N rows per leaderboard
_SCANNER_CACHE_TTL_SECONDS = 1200           # 20 min — scanners move slowly; the
                                            # short-interest scan is too costly for 5 min
_SCANNER_CACHE_KEY = "scanners"
#: How long a DEGRADED scanner build is held. `_build_scanner_groups` never raises (it
#: gathers with `return_exceptions=True`), so a build in which the shared universe was
#: unavailable — every `changePercentage` None, hence no gainers, no losers, no volume
#: rows — was an ordinary success and went into the 20-minute cache. That outlived the
#: outage by a wide margin: `market_movers_service` memoises its own degraded universe for
#: FIFTEEN SECONDS precisely so the next request recovers, and this pinned the empty
#: result over it for twenty minutes. Long enough to be a herd guard, short enough that
#: Home repopulates on its own.
_SCANNER_DEGRADED_TTL_SECONDS = 30
_SCANNER_BUILD_TIMEOUT_SECONDS = 8          # never let a cold shorts scan block the dashboard
_MOVERS_MIN_PRICE = 5.0
_MOVERS_MIN_AVG_VOLUME = 1_000_000
_MOVERS_EXCHANGES = {"NASDAQ", "NYSE", "AMEX"}
# Quality bar (market-cap floor) for movers + Heavy Traffic. FMP's
# biggest-gainers/losers are topped by micro-cap pumps (e.g. SDOT +247% at a
# $21M cap); $250M drops those while keeping real small/mid/large caps. Movers
# are ranked from the WHOLE in-play universe by % change (not the raw top-50
# lists), so most-actives backfill the list with real names and it isn't thin.
_SCANNER_MIN_MARKET_CAP = 250_000_000
_RVOL_MIN = 2.0
# A mover whose % change would render as "0.0%" is not a mover. The iOS row
# formats change with ONE decimal ("%+.1f%%"), so any |change| < 0.05 displays
# as "+0.0%"/"-0.0%". Dropping that range keeps a near-flat name off the board
# (and out of the #1 slot on a quiet session, when the dramatic movers are all
# sub-$5/ETFs and get filtered) and removes the signed-zero path where
# round(-0.003, 2) == -0.0 decodes as positive on iOS and paints a loser green.
_MOVERS_MIN_ABS_CHANGE_PCT = 0.05
# Bound the shared profile fan-out. Sized to fit the WHOLE in-play universe
# (≈ filtered gainers + losers + most-actives, ~65–90), so most-actives — the
# source of "real down names" that backfill Top Losers — aren't truncated.
# The card computes % of float as FINRA shares_short / CURRENT FMP float. A stale
# settlement date against a current float yields a misleading ratio, so a FINRA/
# Nasdaq print whose settlement is older than this is dropped. FINRA publishes
# ~twice monthly, so a latest print older than ~2 cycles means the name stopped
# being reported (delisted/halted) or the feed is stale. A precomputed % of
# float carries no settlement date and is internally date-consistent → exempt.
_SHORT_MAX_SETTLEMENT_AGE_DAYS = 60
# Only quote the top-N most-shorted candidates (rather than the whole universe)
# before applying the market-cap floor — covers the 10 floor-passers in realistic
# cases while bounding the per-build quote burst (rate hygiene under the pre-warm).
_SHORT_QUOTE_CANDIDATES = 25
# How long a remembered float row is used without asking FMP (it moves slowly; the memory is
# `free_float`'s, shared with the stock page, so the two show one percentage).
_FLOAT_TTL_SECONDS = 86_400


# ── Emerging Frontiers (server-driven Trending Themes) config ─────────
# Editorial megatrend cards live in the `trending_themes` Supabase table so
# editors add/remove cards or edit tickers/images with NO app release. Per card
# the backend computes ticker_count (len of the configured tickers) and
# change_percent (avg daily % over the RESOLVABLE tickers) from ONE FMP
# batch-quote fan-out over the deduped union of every active theme's tickers.
_THEMES_CACHE_TTL_SECONDS = 600             # 10 min — editorial rows + intraday % move slowly
_THEMES_CACHE_KEY = "themes"
# The user's own watchlist strip: a small number of indexed Supabase reads plus one
# batch quote, so it is still the fastest section here. Tighter timeout than the others
# because it must never be what makes Home feel slow. Raised 5 → 6 when the strip became
# group-aware (one extra indexed read for the active group, one for its membership).
_WATCHLIST_BUILD_TIMEOUT_SECONDS = 6
# A glanceable strip, not the Tracking tab. Bounds the batch-quote fan-out too.
_WATCHLIST_MAX_TILES = 12
# Shown when the user has no active group to name the strip after — the label this
# section carried unconditionally before migration 126.
_WATCHLIST_DEFAULT_TITLE = "Your Watchlist"

_THEMES_BUILD_TIMEOUT_SECONDS = 8           # never let a cold themes build block the dashboard
_THEMES_TABLE = "trending_themes"
_THEMES_MAX_ROWS = 50                        # sane ceiling on active theme cards
# Per-theme drill-down (GET /home/themes/{slug}) — its own 10-min cache, keyed by
# slug. Separate from the dashboard themes cache (different shape). Kept hot for every theme
# on the cards by the `theme_details` warm section (`_warm_theme_details`); before it, a page
# was built only on tap and nearly every open paid ~1 s of server time (production, 2026-12-22).
_THEME_DETAIL_CACHE_TTL_SECONDS = 600
_THEME_DETAIL_DEGRADED_TTL_SECONDS = 60      # built on a failed read — retry soon
_THEMES_DEGRADED_TTL_SECONDS = 60            # the same for the cards
# A change row's stock that came back with NO name (`HomeDashboardService._review_names`): asked
# again after this long. A name that resolved is kept for the whole review month instead.
_REVIEW_NAME_MISS_TTL_SECONDS = 6 * 3600
# How long a detail build waits for its news once everything else is ready. The FMP news call
# has a 30 s timeout and two retries, and the app gives up on the whole screen at 30 s.
_THEME_NEWS_WAIT_SECONDS = 4.0
_CARD_TREND_MAX_SESSIONS_OLD = 3             # older insights draw no trend on a card

# ── Honest stale serving (the guards' timeout fallbacks) ──────────────
# When a section's guard times out, the shielded build keeps running and the response
# carries the last cached copy instead — but only while that copy is still honest. The
# scanner and theme rows carry prices and the DAY's % move under a market header computed
# fresh on every request, so the old "any age" rule could show yesterday's movers under
# today's "Markets Open". Past these limits the section ships empty and iOS hides it.
#
# Scanners, in the regular session: 1500 s = the 1200 s TTL + 5 min, i.e. one missed warm
# cycle plus a slow rebuild. An hour-old ranking under "Today's Top Movers" would mislead.
# Outside the session the cards describe a session that has stopped moving, so 6 h; the
# same-session check (`_same_numbers_session`) stops a copy from crossing the next open.
_SCANNER_STALE_CEILING_IN_SESSION_SECONDS = 1500
_SCANNER_STALE_CEILING_OFF_SESSION_SECONDS = 21_600
# Themes, in session: 2 × the 600 s TTL — a card's % is an average over a basket and moves
# more slowly than one mover. Outside the session 6 h, for the same reason as the scanners.
_THEMES_STALE_CEILING_IN_SESSION_SECONDS = 1200
_THEMES_STALE_CEILING_OFF_SESSION_SECONDS = 21_600
# A build stamped just after the 09:30 open can still carry PRE-OPEN numbers, because the
# scanners read the market through TWO stacked 60 s caches: the screener universe
# (`price_service._UNIVERSE_TTL`) and the movers universe derived from it
# (`market_movers_service._UNIVERSE_TTL`, `movers:universe`, which `force=` does not bypass).
# Worst case: a sweep taken at 09:29:59 is served until 09:30:59, a movers universe derived
# from it then is served until 09:31:59, and a scanner build that STARTS then reads it. A
# scanner or theme build is stamped when it STARTS (`get_scanners` / `get_themes`), so how
# long it runs no longer matters — its shorts leg has no overall timeout. The screener
# universe is stamped when its sweep STARTS (`price_service._lead_or_join_universe`), so the
# FMP sweep's duration sits inside its own 60 s. The movers universe is a CPU-only derivation
# stamped when it ENDS; its rows can predate that stamp by the derivation, plus the sweep
# when the derivation itself had to trigger one (`_SESSION_GRACE_UPSTREAM_BUILD_SECONDS` is
# the margin). Residual, accepted: a derivation that triggers its own sweep slower than that
# margin right at the open (the warmer normally keeps the screener universe fresh, so the
# derivation finds one and sweeps nothing) can still date pre-open moves as today's until
# the next 900 s scanner refresh. Session membership is
# therefore judged with the stamp AND the clock shifted back by both TTLs + that margin + one
# warmer tick (the DECLARED `HOME_WARM_TICK_SECONDS` default, so an env override cannot move
# the grace): such a build is not passed off as today's, and the warmer rebuilds once, after
# the grace, from post-open inputs. The cost: for ~2.5 min after the open the pre-open
# cards stay in place (the warmer's session-change rebuild waits out the grace).
_SESSION_GRACE_UPSTREAM_BUILD_SECONDS = 20
_SESSION_GRACE_SECONDS = (
    _PRICE_UNIVERSE_TTL_SECONDS
    + _MOVERS_UNIVERSE_TTL_SECONDS
    + Settings.model_fields["HOME_WARM_TICK_SECONDS"].default
    + _SESSION_GRACE_UPSTREAM_BUILD_SECONDS
)   # 60 + 60 + 10 + 20 = 150 s; pinned by tests/test_home_dashboard_warmer.py
# A stamp further ahead of the clock than this is skew or a bad write, never "fresh".
_FUTURE_STAMP_TOLERANCE_SECONDS = 5

# ── Refresh-ahead warm (`refresh_due_sections` / `warm_all`) ──────────
# A section is rebuilt once its entry is THIS old, so the Home warmer (one tick every
# `HOME_WARM_TICK_SECONDS`, around the clock) lands a new entry before any request finds
# the old one expired. The ordering each must keep — refresh-ahead + one tick + one
# worst-case build < TTL — is `warm_ordering_violations()`, pinned by
# tests/test_home_dashboard_warmer.py.
_PULSE_REFRESH_AHEAD_SECONDS = 40          # TTL 60: lands by 40 + 10 + 6 (its guard) = 56
_UNIVERSE_REFRESH_AHEAD_SECONDS = 45       # price_service._UNIVERSE_TTL 60; sweep ~1.5 s
# Inside one closed window (no US session: 20:00-04:00 ET, weekends, holidays) the universe
# stays fresh for `price_service._UNIVERSE_CLOSED_TTL` (900 s), so it is rebuilt this long
# before THAT runs out: at 840 s, ~4 sweeps an hour instead of ~70 while prices cannot move
# (`price_service._universe_in_closed_window` — the rule `_get_universe` applies). A stamp
# from another phase falls back to the 45 s age, which also makes the night's last sweep
# due at the first tick after 04:00 ET. The pulse keeps its 40 s cadence: its builds then
# reuse that universe, and their five sparklines come from `_spark_memo` (a finished
# session's bars are final), so they cost ~0 FMP calls (the CoinGecko tile has its own 600 s
# cache).
_UNIVERSE_CLOSED_REFRESH_AHEAD_MARGIN_SECONDS = 60
_THEMES_REFRESH_AHEAD_SECONDS = 480        # TTL 600 (the old 900 s warm left it cold 1/3)
# Theme detail pages (`theme_details`): TTL 600, like the cards. The section's age is its OLDEST
# page's; a pass rebuilds every page within `_THEME_DETAIL_WARM_GROUP_SECONDS` of that age too,
# so the pages stay in step (one pass every ~8 min, not one per page).
_THEME_DETAIL_REFRESH_AHEAD_SECONDS = 480
_THEME_DETAIL_WARM_GROUP_SECONDS = 60
# Pages built at once in a pass. Each build is a handful of Supabase reads off the event loop
# (row, news cache, closes) plus a cached price read: 4 keeps the thread pool free for requests.
# FMP cost: a MEMBER off the screener universe (an OTC or foreign listing, a stock delisted
# mid-month) still costs one profile call per build — the 30 s quote cache does not span the
# ~8 min between passes, and the cards' warm pays the same — while the REMOVED stocks' names
# are kept for the review month (`_review_names`), not asked again on every pass.
_THEME_DETAIL_WARM_CONCURRENCY = 4
# A pass's worst case: the card list's own guard (8 s; normally a cache hit) plus ceil(N / 4)
# rounds of one page each (~1 s, at most ~6 s when its news read runs to the 4 s wait). Today's
# 8 themes take 2 rounds (~20 s worst case); 60 s covers up to ~32 themes and keeps
# 480 + 10 + 60 = 550 < 600 (`warm_ordering_violations`).
_THEME_DETAIL_WARM_BUILD_BUDGET_SECONDS = 60
# Signals are rebuilt about twice a day (owner decision 2026-10-15): memory TTL 12 h of CONTENT
# age, refreshed 20 min before it. Hard-coded (signals_service imports THIS module at load);
# the order `_SIGNALS_TIER2_REUSE_SECONDS` (11.5 h) < this < `_SIGNALS_MEM_TTL_SECONDS` is
# pinned by test_home_dashboard_warmer — a Tier-2 row the warm reuses is never due on arrival.
_SIGNALS_REFRESH_AHEAD_SECONDS = 12 * 3600 - 20 * 60
_TRILLION_REFRESH_AHEAD_SECONDS = 480      # TTL 600; Supabase reads only
# Scanners refresh at `SCANNER_PREWARM_INTERVAL_SECONDS` (900), clamped so a misconfigured
# value can neither outlive the TTL nor rebuild on every tick.
_SCANNER_REFRESH_AHEAD_MARGIN_SECONDS = 120
_SCANNER_REFRESH_AHEAD_FLOOR_SECONDS = 60
# The universe has no guard of its own; its sweep measures ~1.5 s.
_UNIVERSE_BUILD_BUDGET_SECONDS = 3
# After a warm build fails, comes back degraded or writes nothing, that section is not
# kicked again for this long (or for the section's own degraded TTL when longer — signals
# hold 300 s, a rebuild being ~21 FMP calls). Without it a 10 s tick would retry an outage
# six times a minute.
_WARM_FAILURE_COOLDOWN_SECONDS = 45
#: Every section the warmer keeps hot, in kick order. `theme_details` (every theme's detail
#: page) comes after `themes`: it reads its slugs from the card list.
WARM_SECTIONS: Tuple[str, ...] = (
    "pulse", "universe", "scanners", "themes", "theme_details", "signals", "trillion",
)

_SHORT_UNIVERSE_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "short_interest_universe.json"
)
# Embedded fallback if the JSON isn't deployed/readable — keeps the card alive.
_SHORT_UNIVERSE_FALLBACK = [
    "BYND", "CVNA", "UPST", "WOLF", "BIGC", "FUBO", "AI", "LCID", "RIVN", "CHWY",
    "W", "KSS", "GME", "AMC", "MARA", "RIOT", "PLUG", "FCEL", "HOOD", "SOFI",
]


def _load_short_universe() -> List[str]:
    """Load the curated high-short-interest universe (committed JSON), with an
    embedded fallback so a missing/garbled file never kills the card."""
    try:
        with open(_SHORT_UNIVERSE_PATH, "r") as f:
            data = json.load(f)
        tickers = data.get("tickers") if isinstance(data, dict) else data
        if isinstance(tickers, list):
            cleaned: List[str] = []
            seen: set = set()
            for t in tickers:  # de-dup (order-preserving) so a dup can't double a row
                u = str(t).strip().upper()
                if u and u not in seen:
                    seen.add(u)
                    cleaned.append(u)
            if cleaned:
                return cleaned
    except Exception as exc:
        logger.warning(
            "Short-interest universe load failed (%s) — using embedded fallback", exc
        )
    return list(_SHORT_UNIVERSE_FALLBACK)


# ── Pure helpers (unit-tested without network) ────────────────────────


# session_phase() → the Home strip's header copy. Kept as a map so the phase
# vocabulary stays owned by utils/market_hours and only the wording lives here.
_PHASE_TEXT: Dict[str, Tuple[str, bool]] = {
    SESSION_PREMARKET: ("Pre-Market", False),
    SESSION_REGULAR: ("Markets Open", True),
    SESSION_AFTERHOURS: ("After Hours", False),
    SESSION_CLOSED: ("Markets Closed", False),
}


def _market_status(now: Optional[datetime] = None) -> Tuple[str, bool]:
    """Return ``(display_text, is_open)`` for the US equity session.

    Delegates to ``utils.market_hours.session_phase`` — the ONE holiday- and
    half-day-aware implementation — instead of re-deriving the bands here. The
    old local copy knew only weekday + time-of-day, so on the ~10 market holidays
    and 2 half-days a year the strip claimed "Markets Open" with a green blinking
    dot over stale closes. That mattered beyond cosmetics: this same helper gates
    ``main.py``'s scanner pre-warmer (which then burned FMP quota all day on a
    shut tape) and feeds ``chat_service``'s "these are the current numbers" line.

    ``now`` is injectable for testing and is interpreted as **ET when naive**.
    That localization is load-bearing: ``session_phase`` stamps a naive datetime
    as UTC (correct for its own callers), so passing one straight through would
    shift every boundary by 4–5 hours.
    """
    if now is not None and now.tzinfo is None:
        now = now.replace(tzinfo=_ET_ZONE)
    phase = session_phase(now)
    return _PHASE_TEXT.get(phase, ("Markets Closed", False))


def _numbers_session(ts: float) -> date:
    """The trading day whose day change a build stamped at ``ts`` (epoch s) describes.

    `session_trading_date` names the session that is live or just was, and pre-market that
    is TODAY — but the numbers are not today's. Until 09:30 the screener price still sits
    on the previous close, so `price_service._pick_denominator` divides by the close before
    it and the "day change" is the PREVIOUS session's move (`_no_session_since_close`).
    Pre-market therefore maps to the previous trading day, and the value changes exactly
    once per trading day, at the open (holidays and weekends keep the last session).
    """
    moment = datetime.fromtimestamp(ts, tz=timezone.utc)
    if session_phase(moment) == SESSION_PREMARKET:
        return previous_trading_day(moment.astimezone(_ET_ZONE).date())
    return session_trading_date(moment)


def _same_numbers_session(stamp: float, now: float) -> bool:
    """Do the numbers stamped at ``stamp`` describe the session the clock describes now?

    Both sides are shifted back by `_SESSION_GRACE_SECONDS` (see there): a build stamped in
    the first seconds after the open may still carry pre-market numbers, and shifting the
    clock too keeps a pre-open copy acceptable for that same short window instead of
    blanking the section, and makes the warmer rebuild once after it.
    """
    grace = _SESSION_GRACE_SECONDS
    return _numbers_session(stamp - grace) == _numbers_session(now - grace)


def _stale_serve_problem(
    stamp: float,
    *,
    in_session_ceiling: float,
    off_session_ceiling: float,
    now: Optional[float] = None,
) -> Optional[str]:
    """Why a cached copy stamped at ``stamp`` may NOT stand in for a timed-out build.

    None means it may. Three refusals: a stamp in the future (skew or a bad write), an age
    at or past the ceiling (``in_session_ceiling`` during the regular session, else
    ``off_session_ceiling``), and numbers from a different trading session than the one
    the response's market header describes. Pure; ``now`` is injectable (epoch seconds).
    """
    # NEVER raises: it runs inside the guards' `except` arms, and the dashboard gather has
    # no `return_exceptions` — an exception here would fail the whole Home response.
    try:
        now = time.time() if now is None else float(now)
        age = now - float(stamp)
        if age < -_FUTURE_STAMP_TOLERANCE_SECONDS:
            return f"stamped {-age:.0f}s in the future"
        in_session = (
            session_phase(datetime.fromtimestamp(now, tz=timezone.utc)) == SESSION_REGULAR
        )
        ceiling = in_session_ceiling if in_session else off_session_ceiling
        if age >= ceiling:
            where = "in the regular session" if in_session else "outside the regular session"
            return f"{age:.0f}s old, at or past the {ceiling:.0f}s ceiling {where}"
        if not _same_numbers_session(stamp, now):
            return (
                f"built for the {_numbers_session(stamp - _SESSION_GRACE_SECONDS)} session, "
                f"now it is the {_numbers_session(now - _SESSION_GRACE_SECONDS)} session"
            )
    except Exception as exc:  # noqa: BLE001 — see above; an unreadable stamp is not servable
        # `fromtimestamp` refuses an absurd stamp (OverflowError / OSError / ValueError);
        # a non-numeric one is a TypeError. Either way: not servable, and say why.
        return f"unreadable stamp {stamp!r}: {type(exc).__name__}: {exc}"
    return None


def _scanner_is_degraded(result: ScannerGroupsResponse) -> bool:
    """A scanner build that is not an answer: the universe pair is missing, or nothing came
    back at all (see `get_scanners` — the movers card ranks the whole universe, so a
    legitimately empty pair cannot happen)."""
    return (
        (result.movers is None and result.volume is None)
        or not (result.movers or result.volume or result.shorts)
    )


def _warm_tick_seconds() -> float:
    """The Home warmer's tick (`HOME_WARM_TICK_SECONDS`), floored at 1 s exactly as the loop
    in `main._run_home_dashboard_warmer` floors it. Read at call time so an env override is
    honoured."""
    return max(1.0, float(settings.HOME_WARM_TICK_SECONDS))


def _scanner_refresh_ahead_seconds() -> float:
    """`SCANNER_PREWARM_INTERVAL_SECONDS`, clamped into [floor, TTL − margin]."""
    configured = float(settings.SCANNER_PREWARM_INTERVAL_SECONDS)
    ceiling = _SCANNER_CACHE_TTL_SECONDS - _SCANNER_REFRESH_AHEAD_MARGIN_SECONDS
    return max(_SCANNER_REFRESH_AHEAD_FLOOR_SECONDS, min(configured, ceiling))


def _finite_float(v: Any) -> Optional[float]:
    """``float(v)`` but ``None`` for missing/non-numeric AND non-finite (NaN/inf).

    Non-finite values are the dangerous case: they pass naive ``x <= 0`` /
    ``x < threshold`` guards (every NaN comparison is False), survive into the
    response, and serialize as the non-standard JSON tokens ``NaN``/``Infinity``
    — which either 500s the endpoint or crashes the iOS decode of the WHOLE
    dashboard. Filtering them at the source keeps one bad upstream cell from
    poisoning the entire payload."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _downsample(values: List[float], target: int) -> List[float]:
    """Evenly downsample to at most *target* points, always keeping the FIRST
    and LAST (the iOS SparklineView colours green/red off the reference and dots
    values[-1], so the open baseline and end point must survive). Mirrors the
    holdings-card helper in tracking_service."""
    if len(values) <= target:
        return values
    step = (len(values) - 1) / (target - 1)
    idxs = sorted({round(i * step) for i in range(target)} | {0, len(values) - 1})
    return [values[i] for i in idxs]


def _intraday_sparkline(
    bars: Any,
    points: int = _SPARKLINE_POINTS,
    *,
    extended_hours: bool = False,
) -> Tuple[List[float], float, float]:
    """Pure transform: 1D intraday bars → (downsampled closes, span_from, span_to).

    Mirrors the holdings-card sparkline (tracking_service): keep only the MOST
    RECENT trading day (so warm-up bars from prior sessions don't fold several
    days into one tiny chart), take closes oldest-first, downsample to ``points``.

    The span is where those bars sit inside the asset's own session. It is the
    series' ONLY time axis — without it iOS spreads N points across the full tile
    width, which made a 10:15 tile pixel-identical to a completed day. ``points``
    cannot substitute: `_downsample` passes short series through untouched, so the
    count encodes elapsed time only accidentally and only before noon.

    ``extended_hours`` picks that session: 00:00–24:00 for the 24/7 assets
    (crypto, commodity futures), 09:30–16:00 otherwise. It MUST match the flag the
    bars were fetched with, or the span describes a window the series never had.

    Robust to the shapes FMP/chart_helper return:
    - non-list / fewer than 2 bars → ([], full span)
    - non-dict rows, missing/None/non-numeric/non-positive closes → skipped
    - fewer than 2 usable closes after filtering → ([], full span)

    Never fabricates a synthetic series — returns [] so the iOS SparklineView
    simply draws nothing rather than a fake trend.
    """
    if not isinstance(bars, list) or len(bars) < 2:
        return ([], *FULL_SPAN)

    dict_bars = [b for b in bars if isinstance(b, dict)]
    if not dict_bars:
        return ([], *FULL_SPAN)

    # chart_helper returns bars sorted oldest-first, so the last bar is newest.
    last_day = str(dict_bars[-1].get("date", ""))[:10]  # "YYYY-MM-DD"
    if last_day:
        day_bars = [
            b for b in dict_bars if str(b.get("date", "")).startswith(last_day)
        ]
    else:
        day_bars = dict_bars

    # Bars and closes stay in LOCKSTEP so the span is derived from the rows that
    # actually survived filtering — reading it off `day_bars` would let a dropped
    # final bar push the line's end past the last price it really has.
    usable: List[Dict[str, Any]] = []
    closes: List[float] = []
    for b in day_bars:
        cf = _finite_float(b.get("close"))
        if cf is not None and cf > 0:
            usable.append(b)
            closes.append(cf)

    if len(closes) < 2:
        return ([], *FULL_SPAN)
    span = intraday_span(usable, extended_hours=extended_hours)
    # Precision scales to the series' own magnitude. A flat round(c, 2) collapses
    # any sub-dollar asset into a handful of distinct levels, so the mini-chart
    # draws a dead-flat line next to a live non-zero % change. Mirrors
    # tracking_service._sparkline_precision (the holdings-card twin).
    sampled = _downsample(closes, points)
    digits = sparkline_precision(sampled)
    return ([round(c, digits) for c in sampled], *span)


# ── Sparkline memo (see `_SPARK_MEMO_POST_CLOSE_DELAY_SECONDS`) ────────

_SparkResult = Tuple[List[float], float, float]


@dataclass(frozen=True)
class _SparkMemo:
    """One finished session's sparkline. Immutable: the series is a tuple, and every serve
    hands out a fresh list, so no caller can edit what the next build reads."""

    session_day: date           # the ET trading day the bars describe
    fetched_at: float           # epoch s when the fetch was REQUESTED (not when it landed)
    series: Tuple[float, ...]
    span_from: float
    span_to: float

    def as_result(self) -> _SparkResult:
        return (list(self.series), self.span_from, self.span_to)


def _spark_last_bar(bars: Any) -> Optional[datetime]:
    """The LAST dict bar's ET wall-clock stamp (naive), or None.

    The same bar `_intraday_sparkline` reads its "latest day" from, so the memo's session
    day is the day the series actually draws. FMP intraday stamps are naive ET
    ("YYYY-MM-DD HH:MM:SS"); anything else (a daily bar, garbage) is None.
    """
    if not isinstance(bars, list):
        return None
    for bar in reversed(bars):
        if isinstance(bar, dict):
            try:
                return datetime.strptime(str(bar.get("date", "")), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
    return None


def _spark_memo_refusal(
    result: _SparkResult, last_bar: Optional[datetime], fetched_at: float
) -> Optional[Tuple[str, bool]]:
    """Why a regular-hours series fetched at ``fetched_at`` may NOT be memoized.

    None means it may. Otherwise ``(reason, notable)``: ``notable`` is False for the
    routine refusals (an empty series, the regular session, the minutes right after the
    close) and True when the feed itself looks behind — bars from an older session, or a
    series that stops short of the bell. Pure.
    """
    series = result[0]
    if len(series) < 2:
        return ("an empty series", False)
    moment = datetime.fromtimestamp(fetched_at, tz=timezone.utc)
    if session_phase(moment) == SESSION_REGULAR:
        return ("fetched in the regular session", False)
    close = last_completed_close(moment)
    since_close = fetched_at - close.timestamp()
    if since_close < _SPARK_MEMO_POST_CLOSE_DELAY_SECONDS:
        return (
            f"fetched {since_close:.0f}s after the close, under the "
            f"{_SPARK_MEMO_POST_CLOSE_DELAY_SECONDS}s settle delay",
            False,
        )
    close_et = close.astimezone(_ET_ZONE)
    if last_bar is None:
        return ("its last bar carries no intraday time", True)
    if last_bar.date() != close_et.date():
        return (
            f"its bars end on {last_bar.date()}, but the latest completed session is "
            f"{close_et.date()}",
            True,
        )
    close_minute = close_et.hour * 60 + close_et.minute
    last_minute = last_bar.hour * 60 + last_bar.minute
    if last_minute < close_minute - _SPARK_MEMO_COMPLETE_WITHIN_MINUTES:
        return (
            f"its last bar is {last_bar:%H:%M} ET, short of the {close_et:%H:%M} close",
            True,
        )
    return None


def _spark_memo_problem(memo: _SparkMemo, now: float) -> Optional[str]:
    """Why ``memo`` may NOT be served at ``now`` (epoch s); None means it may. Pure.

    Served only outside the regular session, while the session it describes is still the
    latest completed one, and only when it was fetched past that close's settle delay (the
    store already refuses anything else; checked again so a memo is never trusted on its
    own say-so). A memo stamped ahead of the clock (the clock stepped back) is refused.
    """
    if now < memo.fetched_at - _FUTURE_STAMP_TOLERANCE_SECONDS:
        return f"fetched {memo.fetched_at - now:.0f}s in the future"
    moment = datetime.fromtimestamp(now, tz=timezone.utc)
    if session_phase(moment) == SESSION_REGULAR:
        return "the regular session is live"
    close = last_completed_close(moment)
    latest = close.astimezone(_ET_ZONE).date()
    if memo.session_day != latest:
        return f"it describes {memo.session_day}, the latest completed session is {latest}"
    if memo.fetched_at < close.timestamp() + _SPARK_MEMO_POST_CLOSE_DELAY_SECONDS:
        return "it was fetched inside the close's settle delay"
    return None


# ── Scanner pure helpers (unit-tested without network) ────────────────


def _parse_pct(v: Any) -> Optional[float]:
    """Parse a percent that may be a float OR a string (``"+14.2%"``, ``"14.2"``,
    or accounting-negative ``"(2.3%)"``). Returns ``None`` for missing/garbage so
    one bad row degrades instead of poisoning a ranking."""
    if v is None:
        return None
    if isinstance(v, bool):
        return None  # bool is an int subclass — don't treat True/False as 1/0%
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    s = str(v).strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.replace("(", "").replace(")", "").replace("%", "").replace("+", "").replace(",", "").strip()
    val = _finite_float(s)  # rejects "nan"/"inf"/"Infinity" and non-numeric
    if val is None:
        return None
    return -val if neg else val


def _rvol(volume: Any, avg_volume: Any) -> Optional[float]:
    """Relative volume = today's volume / average volume. ``None`` when either is
    missing, non-finite, or non-positive (an unknown can't be ranked)."""
    v = _finite_float(volume)
    a = _finite_float(avg_volume)
    if v is None or a is None or v <= 0 or a <= 0:
        return None
    r = v / a
    return r if math.isfinite(r) and r > 0 else None


def _short_pct(shares_short: Any, float_shares: Any, precomputed_pct: Any) -> Optional[float]:
    """Short interest as % of float for one row of the card: the stock page's own rule
    (`free_float.short_percent_of_float`: worked out on the float, else the source's own
    percentage, never above 100%). ``None`` when neither gives a positive number."""
    return short_percent_of_float(
        {"shares_short": shares_short, "short_percent_of_float": precomputed_pct}, float_shares,
    ) or None


def _short_data_is_fresh(
    si: Dict[str, Any], *, now: Optional[datetime] = None
) -> bool:
    """True if a short-interest payload is fresh enough to compute % of float.

    The card divides a FINRA/Nasdaq ``shares_short`` (as of a settlement date) by
    the CURRENT FMP float, so a stale settlement against a current float produces
    a misleading ratio. When a ``settlement_date`` is present, require it within
    ``_SHORT_MAX_SETTLEMENT_AGE_DAYS``. When absent (a precomputed % of
    float is internally date-consistent) or unparseable, don't reject — the
    freshness guard is for the compute-from-float path, not a blanket filter.
    """
    sd = si.get("settlement_date") if isinstance(si, dict) else None
    if not sd:
        return True
    try:
        settled = datetime.strptime(str(sd)[:10], "%Y-%m-%d").replace(
            tzinfo=timezone.utc
        )
    except (ValueError, TypeError):
        return True
    if now is None:
        now = datetime.now(timezone.utc)
    return (now - settled).days <= _SHORT_MAX_SETTLEMENT_AGE_DAYS


def _is_quality_company(profile: Any) -> bool:
    """A liquid, real operating company (not an ETF/fund, not a micro-cap pump).
    Uses the FMP company profile, which carries marketCap, averageVolume, and the
    isEtf/isFund flags — the only reliable bulk source for these (the /quote
    endpoint returns avgVolume=0)."""
    if not isinstance(profile, dict):
        return False
    if profile.get("isEtf") or profile.get("isFund"):
        return False
    market_cap = _finite_float(least_cap(profile))
    avg_volume = _finite_float(profile.get("averageVolume"))
    # A MISSING/non-finite marketCap or averageVolume fails the gate (a NaN must
    # NOT slip through — NaN < threshold is False). This is also the one silent
    # data-loss case worth surfacing: the name already cleared the raw-list /
    # price / exchange gates upstream, so a sparse FMP profile (e.g. a freshly
    # listed name with no cap yet) is dropped here with no other trace. Log it at
    # debug so the loss is diagnosable; a present-but-too-small value is an
    # ordinary micro-cap filter and stays silent.
    if market_cap is None:
        logger.debug(
            "Quality gate dropped %s: marketCap missing/non-finite (%r)",
            profile.get("symbol"), profile.get("marketCap"),
        )
        return False
    if market_cap < _SCANNER_MIN_MARKET_CAP:
        return False
    if avg_volume is None:
        logger.debug(
            "Quality gate dropped %s: averageVolume missing/non-finite (%r)",
            profile.get("symbol"), profile.get("averageVolume"),
        )
        return False
    if avg_volume < _MOVERS_MIN_AVG_VOLUME:
        return False
    # THE PRICE FLOOR. `_MOVERS_MIN_PRICE` was defined and never read, so the "sub-$5
    # penny names" this gate's own docstring says it exists to keep out were only ever
    # excluded incidentally, by the market-cap and volume bars — and a $2 name with a
    # $250M cap and heavy volume passed all three and could head Today's Top Movers on a
    # +40% day. The profile carries `price`; a missing/non-finite one fails closed, like
    # the two checks above.
    price = _finite_float(profile.get("price"))
    if price is None:
        logger.debug(
            "Quality gate dropped %s: price missing/non-finite (%r)",
            profile.get("symbol"), profile.get("price"),
        )
        return False
    if price < _MOVERS_MIN_PRICE:
        return False
    return True


#: `ThemesGroupResponse._degraded`: why a card build is kept only briefly.
_THEMES_NO_PRICES = "prices"
_THEMES_NO_SIDE_READS = "review or insights"


def _themes_stale_problem(entry: Tuple[float, ThemesGroupResponse]) -> Optional[str]:
    """`_stale_serve_problem` for a cached card group, judged by when its prices were READ."""
    return _stale_serve_problem(
        entry[1]._built_at or entry[0],
        in_session_ceiling=_THEMES_STALE_CEILING_IN_SESSION_SECONDS,
        off_session_ceiling=_THEMES_STALE_CEILING_OFF_SESSION_SECONDS,
    )


def _degraded_themes_stamp(started: float) -> float:
    """A cache stamp that leaves a degraded card build `_THEMES_DEGRADED_TTL_SECONDS` to live."""
    return min(
        started, time.time() - (_THEMES_CACHE_TTL_SECONDS - _THEMES_DEGRADED_TTL_SECONDS)
    )


def _theme_detail_servable(entry: Tuple[float, Any], now: float) -> bool:
    """May a cached detail entry answer a request at ``now``? Under its TTL, and built for the
    session the clock describes: the rows carry the DAY's move, so a copy built before the
    09:30 open is not served after it, however young it is."""
    return (
        (now - entry[0]) < _THEME_DETAIL_CACHE_TTL_SECONDS
        and _same_numbers_session(getattr(entry[1], "_built_at", None) or entry[0], now)
    )


def _theme_subtitle(raw: Any) -> Optional[str]:
    """A theme row's ``subtitle`` for the Home card: stripped text, or None when it is absent,
    blank or not text (the iOS hero then draws the title alone until the detail arrives)."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    return text or None


def _canonical_symbol(symbol: Any) -> str:
    """Canonical join key for a ticker across FMP endpoints.

    FMP's mover lists and its profile endpoint disagree on the class-share
    delimiter — the biggest-losers / most-actives lists return e.g. ``"BRK-B"``
    while ``/stable/profile`` echoes ``"BRK.B"``. A raw uppercase compare then
    fails to join the two, silently dropping real class-share movers from the
    leaderboard. Folding ``"."`` → ``"-"`` makes both forms match. Returns
    ``""`` for missing/empty input.
    """
    return str(symbol or "").upper().replace(".", "-")


def _theme_change(tickers: List[str], change_map: Dict[str, float]) -> Optional[float]:
    """Average daily % change over an Emerging Frontiers theme's RESOLVABLE tickers.

    ``change_map`` is keyed by ``_canonical_symbol`` and holds ONLY finite
    percents (quotes FMP actually returned). A ticker with no quote is skipped —
    the card still reports the full configured ``ticker_count``. Returns ``None``
    when NO ticker resolves, so the iOS card hides the % badge rather than showing
    a fabricated 0%. The mean is routed through ``_finite_float`` (defensive
    against a degenerate all-huge set), rounded to 2 dp, with ``+ 0.0`` collapsing
    any signed ``-0.0`` (which decodes as positive/green on iOS)."""
    resolved: List[float] = []
    for t in tickers:
        v = change_map.get(_canonical_symbol(t))
        if v is not None:
            resolved.append(v)
    if not resolved:
        return None
    if len(resolved) * 2 < len(tickers):
        return None  # under half the list: one stock's move must not stand for the theme
    avg = _finite_float(sum(resolved) / len(resolved))
    if avg is None:
        return None
    return round(avg, 2) + 0.0


def _theme_tickers(raw: Any) -> List[str]:
    """A theme row's ``tickers`` as the card AND the detail read it: trimmed, upper case, in
    stored order, one entry per stock. A NULL element used to become the ticker "NONE", and
    "BRK.B" beside "BRK-B" counted one company twice."""
    out: List[str] = []
    seen: set = set()
    for item in raw if isinstance(raw, (list, tuple)) else ():
        ticker = str(item or "").strip().upper()
        key = _canonical_symbol(ticker)
        if key and key not in seen:
            seen.add(key)
            out.append(ticker)
    return out


def _quote_change(quote: Dict[str, Any]) -> Optional[float]:
    """A quote row's day change in percent; None when absent or not finite."""
    pct = _parse_pct(quote.get("changesPercentage"))
    return pct if pct is not None else _parse_pct(quote.get("changePercentage"))


def _changes_session(quotes: Iterable[Any]) -> Optional[str]:
    """The ONE trading day (ISO) a batch's day changes are read for, or None when no row is
    stamped.

    A row whose price still sits on the previous close carries the PREVIOUS session's move
    (`price_service._change_session`), so right after the open — or for a halted stock all
    day — a batch mixes two sessions, and averaging them printed yesterday's jump as part of
    today's number. The day most rows describe wins; a tie goes to the newer day."""
    days: Dict[str, int] = {}
    for q in quotes:
        day = _iso_date(q.get("changeSession")) if isinstance(q, dict) else None
        if day and _quote_change(q) is not None:
            days[day] = days.get(day, 0) + 1
    return max(days, key=lambda d: (days[d], d)) if days else None


def _change_in_session(quote: Dict[str, Any], session: Optional[str]) -> Optional[float]:
    """The row's change, unless it is stamped with a different day than ``session``. An
    unstamped row (the profile fallback) is kept: nothing says it is from another day."""
    day = _iso_date(quote.get("changeSession"))
    if session is not None and day is not None and day != session:
        return None
    return _quote_change(quote)


def _movers_from_universe(
    profile_map: Dict[str, Dict[str, Any]],
    change_map: Dict[str, float],
    *,
    positive: bool,
    rows: int = _SCANNER_ROWS,
) -> List[ScannerRowResponse]:
    """Rank the in-play quality universe by TODAY'S % change to build Top Movers.

    ``positive=True`` → top gainers (change > 0, ranked desc); ``positive=False``
    → top losers (change < 0, ranked asc). Ranking the whole universe (which
    includes most-actives) — rather than filtering FMP's raw top-50 % lists —
    means both directions reliably fill with ~``rows`` REAL companies: the
    dramatic quality movers lead, and notable moves among the most-traded names
    backfill. (FMP's biggest-losers top-50 is mostly sub-$5 penny names, so a
    raw-list filter yields only a handful of real companies.)"""
    scored: List[Tuple[float, float, str, float, Dict[str, Any]]] = []
    for symbol, p in profile_map.items():
        if not _is_quality_company(p):
            continue
        # Canonical lookup so a class-share whose profile symbol uses a different
        # delimiter than the raw mover list (e.g. profile "BRK.B" vs list
        # "BRK-B") still joins its change and isn't silently dropped.
        change = change_map.get(_canonical_symbol(symbol))
        if change is None or not math.isfinite(change):
            continue
        # Drop anything that would render as 0.0% (see _MOVERS_MIN_ABS_CHANGE_PCT)
        # — this also excludes the signed-zero range that would paint a "loser"
        # green on iOS (round(-0.003, 2) == -0.0, and -0.0 >= 0 is True in Swift).
        if abs(change) < _MOVERS_MIN_ABS_CHANGE_PCT:
            continue
        if (change > 0) != positive:
            continue
        price = _finite_float(p.get("price"))
        if price is None or price <= 0:
            continue
        market_cap = _finite_float(p.get("marketCap"))
        scored.append((change, market_cap or 0.0, symbol, price, p))
    # Rank by % change (gainers desc, losers asc), breaking ties by larger market
    # cap then symbol so the order is deterministic and defensible rather than
    # dependent on universe insertion order (which otherwise decides the #1
    # sparkline and the row-N cutoff). Both branches sort ascending on a
    # sign-adjusted key.
    if positive:
        scored.sort(key=lambda t: (-t[0], -t[1], t[2]))
    else:
        scored.sort(key=lambda t: (t[0], -t[1], t[2]))
    out: List[ScannerRowResponse] = []
    for i, (change, _market_cap, symbol, price, p) in enumerate(scored[:rows]):
        out.append(ScannerRowResponse(
            rank=i + 1,
            symbol=symbol,
            name=p.get("companyName") or symbol,
            price=round(price, 2),
            # `+ 0.0` collapses a possible signed -0.0 to 0.0 (defensive; the abs
            # floor above already excludes the near-zero range).
            change_percent=round(change, 2) + 0.0,
            market_cap=_finite_float(p.get("marketCap")),
        ))
    return out


def _volume_rows(
    profile_map: Dict[str, Dict[str, Any]],
    rows: int = _SCANNER_ROWS,
    rvol_min: float = _RVOL_MIN,
) -> List[ScannerRowResponse]:
    """Rank the in-play universe by relative volume (RVOL = volume / averageVolume,
    both from the profile), keeping only genuinely unusual REAL companies
    (RVOL ≥ 2.0×, not an ETF/fund, marketCap ≥ $300M). Mega-caps at ~1× and
    micro-cap pumps fall out."""
    scored: List[Tuple[float, str, float, float, Dict[str, Any]]] = []
    for symbol, p in profile_map.items():
        if not _is_quality_company(p):
            continue
        rvol = _rvol(p.get("volume"), p.get("averageVolume"))
        if rvol is None or rvol < rvol_min:
            continue
        price = _finite_float(p.get("price"))
        if price is None or price <= 0:
            continue
        change = _parse_pct(p.get("changePercentage"))
        if change is None:
            change = _parse_pct(p.get("changesPercentage"))
        if change is None:
            # Dropped, not published as `0.0`. `change_percent` is a non-Optional float
            # on the wire (shipped iOS builds decode a plain `Double`), so an unknown
            # change had nowhere to go but a fabricated flat day — printed in the gain
            # colour, on the Home screen, for a stock that may be down 8%. The universe
            # this reads from says so itself: "Callers must skip those rather than treat
            # them as 0.0%" (`market_movers_service.get_universe`). `_movers_rows` above
            # already skips; this arm was the outlier. Filtered BEFORE the top-N slice so
            # the leaderboard still fills every slot.
            continue
        scored.append((rvol, symbol, price, change, p))
    scored.sort(key=lambda t: t[0], reverse=True)
    out: List[ScannerRowResponse] = []
    for i, (rvol, symbol, price, change, p) in enumerate(scored[:rows]):
        out.append(ScannerRowResponse(
            rank=i + 1,
            symbol=symbol,
            name=p.get("companyName") or symbol,
            price=round(price, 2),
            change_percent=round(change, 2) + 0.0,
            market_cap=_finite_float(p.get("marketCap")),
            volume_multiple=round(rvol, 1),
        ))
    return out


def _short_rows(
    items: List[Dict[str, Any]],
    rows: int = _SCANNER_ROWS,
) -> List[ScannerRowResponse]:
    """Rank already-enriched short-interest items by % of float (desc), top N.
    Each item: ``{symbol, name, price, change_percent, short_percent_of_float}``."""
    valid = [
        it for it in items
        if isinstance(it, dict) and it.get("short_percent_of_float") is not None
    ]
    valid.sort(key=lambda it: it["short_percent_of_float"], reverse=True)
    out: List[ScannerRowResponse] = []
    for i, it in enumerate(valid[:rows]):
        out.append(ScannerRowResponse(
            rank=i + 1,
            symbol=(it.get("symbol") or "").upper(),
            name=it.get("name") or it.get("symbol") or "",
            # Both are guarded upstream (a row without a finite positive price / change
            # never reaches here); the `or 0.0` is signed-zero collapse, not a default.
            price=round((_finite_float(it.get("price")) or 0.0) + 0.0, 2),
            change_percent=round((_finite_float(it.get("change_percent")) or 0.0) + 0.0, 2),
            market_cap=_finite_float(it.get("market_cap")),
            short_percent_of_float=round(float(it["short_percent_of_float"]), 2),
        ))
    return out


# ── Refresh-ahead warm: one section's descriptor ──────────────────────

# The screener universe's cache key in `price_service` (a literal there). The warmer reads
# the entry's stamp to know when the universe is due; tests/test_home_dashboard_warmer.py
# pins that `refresh_universe` writes exactly this key, so a rename cannot leave the
# warmer believing the universe is always missing.
_PRICE_UNIVERSE_KEY = "price:universe"


@dataclass(frozen=True)
class _WarmSpec:
    """One section the Home warmer keeps hot.

    Every callable is a cheap synchronous read of the section's own class-level state,
    except ``build``, which returns the awaitable FORCED rebuild (it skips only the
    freshness check, and leads or joins the section's `_inflight` future).
    ``degraded`` is True when the current entry is not a good answer: a partial pulse, a
    scanner build without its universe pair, a signals build with a failed card, or a
    Trillion group invalidated by a job write.

    The three ``closed_*`` fields are the screener universe's alone: when
    ``closed_window(stamp, now)`` is True the entry lives ``closed_ttl_seconds`` and is
    rebuilt at ``closed_refresh_ahead_seconds`` instead of the pair above. None = one pair.
    """

    name: str
    ttl_seconds: float
    refresh_ahead_seconds: float
    build_budget_seconds: float
    cooldown_seconds: float
    session_bound: bool
    enabled: Callable[[], bool]
    stamp: Callable[[], Optional[float]]
    degraded: Callable[[], bool]
    busy: Callable[[], bool]
    build: Callable[[], Awaitable[Any]]
    closed_window: Optional[Callable[[float, float], bool]] = None
    closed_ttl_seconds: Optional[float] = None
    closed_refresh_ahead_seconds: Optional[float] = None
    # The section's own "not before" epoch: never due earlier, whatever its age. Signals use
    # it for a HELD entry's retry time, which a request-path hold sets without touching the
    # warmer's cooldown — without it the warmer rebuilt a failing source again on its next tick.
    not_before: Optional[Callable[[], float]] = None


def _entry_stamp(cache: Dict[str, Tuple[float, Any]], key: str) -> Optional[float]:
    entry = cache.get(key)
    return float(entry[0]) if entry is not None else None


# ── Service ───────────────────────────────────────────────────────────


class HomeDashboardService:
    """Builds the aggregated Caydex Home dashboard from FMP market data."""

    # Class-level so the cache/dedup are shared across requests.
    # NOTE: the pulse cache holds ONLY the Market Pulse list, NOT the whole
    # dashboard — see get_dashboard() for why (scanner freshness).
    _cache: Dict[str, Tuple[float, List[MarketPulseItemResponse]]] = {}
    _inflight: Dict[str, asyncio.Future] = {}
    # Scanners get their OWN, longer-lived cache (movers/volume/shorts change
    # slowly and the shorts scan is expensive) + their own dedup future.
    _scanner_cache: Dict[str, Tuple[float, ScannerGroupsResponse]] = {}
    _scanner_inflight: Dict[str, asyncio.Future] = {}
    # Emerging Frontiers themes: own 10-min cache + dedup future (editorial rows
    # from Supabase + one batch-quote fan-out; cheap but cached to avoid
    # re-reading + re-quoting on every dashboard request).
    _themes_cache: Dict[str, Tuple[float, ThemesGroupResponse]] = {}
    _themes_inflight: Dict[str, asyncio.Future] = {}
    # Per-theme drill-down cache, keyed by slug (kept hot by the `theme_details` warm).
    _theme_detail_cache: Dict[str, Tuple[float, ThemeDetailResponse]] = {}
    _theme_detail_inflight: Dict[str, asyncio.Future] = {}
    # The detail entries written from a DEGRADED build, keyed by slug and holding the very
    # entry tuple that was cached: an entry is degraded only while `_theme_detail_cache` still
    # holds that same object (a later good write, a clear or a test's fresh dict all end it).
    # The degraded stamp alone (back-dated to live a minute) could not tell the warmer.
    _theme_detail_degraded: Dict[str, Tuple[float, ThemeDetailResponse]] = {}
    # Slugs the detail warm found NOT active (the read answered "no such theme") although the
    # card group listed them, with the card group they were listed in. Skipped until the card
    # group changes, so a theme switched off in Studio does not keep the section due.
    _theme_detail_warm_gone: Tuple[Optional[ThemesGroupResponse], FrozenSet[str]] = (
        None, frozenset(),
    )
    # Company names for the "What changed" rows whose stock the list does not carry (every
    # removal; an addition edited out in Studio), for ONE review month:
    # `(run_month, {SYMBOL: (name, expires_at)})`. Every detail build needs them — the warm's,
    # every ~8 min around the clock, included — and a removed stock is often off the screener
    # universe (a delisted one always is), so each lookup was one FMP profile call per build.
    # A name is kept for the month (expires at +inf), a definite "no name" for
    # `_REVIEW_NAME_MISS_TTL_SECONDS`, a failed read never. Held per INSTANCE (production has
    # one, the singleton; a fresh service starts empty): this class-level None is only the
    # default, never mutated. Dropped by `refresh_theme_caches`.
    _review_names: Optional[Tuple[str, Dict[str, Tuple[str, float]]]] = None
    # Bumped when a monthly review publishes (`refresh_theme_caches`). A card or detail build
    # that began before the bump read the OLD lists, so it may answer its own callers but
    # must not write the cache.
    _themes_generation: int = 0
    # Until when the kept good cards are served without trying again (a price outage).
    _themes_hold_until: float = 0.0
    # Refresh-ahead warm (`refresh_due_sections`). At most ONE background build per
    # section, held by a strong reference (a bare `create_task` can be garbage-collected
    # mid-flight) and dropped by its own done-callback. `_warm_cooldown_until` is the
    # epoch time before which a section that just failed, or came back degraded, is not
    # kicked again.
    _warm_tasks: Dict[str, asyncio.Task] = {}
    _warm_cooldown_until: Dict[str, float] = {}
    # Finished-session sparklines, keyed (SYMBOL, extended_hours) — see
    # `_SPARK_MEMO_POST_CLOSE_DELAY_SECONDS`. `_spark_memo_noted` keeps the last notable
    # refusal logged per key, so a lagging feed logs once, not on every 40 s rebuild.
    _spark_memo: Dict[Tuple[str, bool], _SparkMemo] = {}
    _spark_memo_noted: Dict[Tuple[str, bool], str] = {}

    def __init__(self) -> None:
        self.fmp: FMPClient = get_fmp_client()

    # ── Public API ────────────────────────────────────────────────────

    async def get_dashboard(
        self, user_id: Optional[str] = None, tier: Optional[str] = None
    ) -> HomeDashboardResponse:
        """Aggregate the dashboard.

        Market status is computed FRESH each call (cheap datetime math, never
        stale on an open↔closed transition). The six sections are gathered
        concurrently, each from its OWN cache behind its own timeout guard: the
        Market Pulse (60 s), scanners (20 min), signals (rebuilt about twice a day: 12 h
        of content age in memory, 24 h in Supabase), themes (10 min), Trillion Club (10 min) and the uncached,
        per-user watchlist strip. The Home warmer (`refresh_due_sections`) rebuilds
        the shared ones before they expire, so a request normally reads memory only.

        Caching the sections under SEPARATE keys (rather than baking the whole
        response into one entry) is deliberate: a slow/cold section that misses its
        guard is never pinned as "empty" inside a dashboard-wide cache — it appears
        on the very next request as soon as its own shielded build lands. While it
        is missing, the guard serves its last copy only within that section's honest
        limits (`_stale_serve_problem`), else the section ships empty.

        ``tier`` gates the App-Exclusive Signals tickers only (Pro/Max); omitting it
        defaults to Free, i.e. locked. Nothing else on this screen is tier-gated.
        """
        # Signals (App-Exclusive) ride in the SAME response as a 3rd branch, each
        # behind its own cache + guard. The import is function-local to avoid a
        # module cycle — signals_service imports `_canonical_symbol`/`_finite_float`
        # from THIS module (same pattern the pre-warmer uses in main.py).
        from app.services.signals_service import get_signals_service, redact_signals

        pulse, scanners, signals, themes, watchlist, trillion_club = await asyncio.gather(
            self._get_pulse_guarded(),
            self._get_scanners_guarded(),
            get_signals_service().get_signals_guarded(),
            self._get_themes_guarded(),
            # The one user-scoped branch. Guarded and degrading exactly like its
            # siblings, so a slow or failed watchlist read costs this section only —
            # never the whole screen.
            self._get_watchlist_guarded(user_id),
            # Trillion-Dollar Club Bets. This gather has no return_exceptions, so the
            # branch must never raise — see `_get_trillion_club_guarded`.
            self._get_trillion_club_guarded(),
        )
        # App-Exclusive Signals are a Pro/Max surface. Redact AFTER the gather, per
        # request: `signals` is the SHARED cache object (one per process), so the gate has to be a
        # copy-on-read here rather than anything the service bakes into the cache —
        # a per-tier cache entry, or an in-place edit, would serve one caller's
        # entitlement to the next. `redact_signals` is pure and does not mutate.
        if not signals_unlocked(tier):
            signals = redact_signals(signals, required_tier_for_signals(tier) or TIER_PRO)

        status_text, is_open = _market_status()
        watchlist_title, watchlist_is_group, watchlist_tiles = watchlist
        return HomeDashboardResponse(
            market_status_text=status_text,
            market_is_open=is_open,
            pulse=pulse,
            scanners=scanners,
            signals=signals,
            themes=themes,
            watchlist=watchlist_tiles,
            watchlist_title=watchlist_title,
            watchlist_is_group=watchlist_is_group,
            trillion_club=trillion_club,
        )

    # ── Refresh-ahead warm (boot warm + the Home warmer loop) ─────────

    def _warm_spec(self, name: str) -> _WarmSpec:
        """The descriptor for one of `WARM_SECTIONS`.

        Built per call, with the sibling services imported function-locally: signals
        imports FROM this module (a module-level import would be a cycle), and a defect in
        the Trillion module must cost that one section — the same reason
        `_get_trillion_club_guarded` imports it inside its own try.
        """
        if name == "pulse":
            return _WarmSpec(
                name=name,
                ttl_seconds=_CACHE_TTL_SECONDS,
                refresh_ahead_seconds=_PULSE_REFRESH_AHEAD_SECONDS,
                build_budget_seconds=_PULSE_BUILD_TIMEOUT_SECONDS,
                cooldown_seconds=max(_WARM_FAILURE_COOLDOWN_SECONDS, _CACHE_DEGRADED_TTL_SECONDS),
                session_bound=False,
                enabled=lambda: True,
                stamp=lambda: _entry_stamp(self._cache, _CACHE_KEY),
                degraded=lambda: (
                    _CACHE_KEY in self._cache
                    and _equity_tile_count(self._cache[_CACHE_KEY][1]) < len(_PULSE_SYMBOLS)
                ),
                busy=lambda: _CACHE_KEY in self._inflight,
                build=lambda: self._get_pulse_cached(force=True),
            )
        if name == "universe":
            from app.services import price_service as prices

            return _WarmSpec(
                name=name,
                ttl_seconds=prices._UNIVERSE_TTL,
                refresh_ahead_seconds=_UNIVERSE_REFRESH_AHEAD_SECONDS,
                build_budget_seconds=_UNIVERSE_BUILD_BUDGET_SECONDS,
                cooldown_seconds=max(_WARM_FAILURE_COOLDOWN_SECONDS, prices._UNIVERSE_DEGRADED_TTL),
                session_bound=False,
                enabled=lambda: True,
                stamp=lambda: _entry_stamp(prices._cache, _PRICE_UNIVERSE_KEY),
                # An empty or failed sweep is never cached (the entry is good or absent).
                degraded=lambda: False,
                busy=lambda: _PRICE_UNIVERSE_KEY in prices._inflight,
                build=lambda: prices.get_price_service().refresh_universe(),
                # Prices cannot move in a closed window: the rule `_get_universe` applies
                # to the entry's freshness (see `_UNIVERSE_CLOSED_REFRESH_AHEAD_MARGIN_SECONDS`).
                closed_window=lambda stamp, now: prices._universe_in_closed_window(stamp, now),
                closed_ttl_seconds=prices._UNIVERSE_CLOSED_TTL,
                closed_refresh_ahead_seconds=(
                    prices._UNIVERSE_CLOSED_TTL - _UNIVERSE_CLOSED_REFRESH_AHEAD_MARGIN_SECONDS
                ),
            )
        if name == "scanners":
            return _WarmSpec(
                name=name,
                ttl_seconds=_SCANNER_CACHE_TTL_SECONDS,
                refresh_ahead_seconds=_scanner_refresh_ahead_seconds(),
                build_budget_seconds=_SCANNER_BUILD_TIMEOUT_SECONDS,
                cooldown_seconds=max(_WARM_FAILURE_COOLDOWN_SECONDS, _SCANNER_DEGRADED_TTL_SECONDS),
                session_bound=True,
                enabled=lambda: True,
                stamp=lambda: _entry_stamp(self._scanner_cache, _SCANNER_CACHE_KEY),
                degraded=lambda: (
                    _SCANNER_CACHE_KEY in self._scanner_cache
                    and _scanner_is_degraded(self._scanner_cache[_SCANNER_CACHE_KEY][1])
                ),
                busy=lambda: _SCANNER_CACHE_KEY in self._scanner_inflight,
                build=lambda: self.get_scanners(force=True),
            )
        if name == "themes":
            return _WarmSpec(
                name=name,
                ttl_seconds=_THEMES_CACHE_TTL_SECONDS,
                refresh_ahead_seconds=_THEMES_REFRESH_AHEAD_SECONDS,
                build_budget_seconds=_THEMES_BUILD_TIMEOUT_SECONDS,
                cooldown_seconds=_WARM_FAILURE_COOLDOWN_SECONDS,
                session_bound=True,
                enabled=lambda: True,
                stamp=lambda: _entry_stamp(self._themes_cache, _THEMES_CACHE_KEY),
                # A build that RAISED is not cached, but one made without prices (the price
                # service answers an outage with an empty batch) or on a failed side read is
                # kept for a minute and says so.
                degraded=lambda: (
                    _THEMES_CACHE_KEY in self._themes_cache
                    and self._themes_cache[_THEMES_CACHE_KEY][1]._degraded is not None
                ),
                busy=lambda: _THEMES_CACHE_KEY in self._themes_inflight,
                build=lambda: self.get_themes(force=True),
            )
        if name == "theme_details":
            # Every theme's detail page (GET /home/themes/{slug}), the slugs read from the
            # cached card group. See `_theme_details_stamp` / `_warm_theme_details`.
            return _WarmSpec(
                name=name,
                ttl_seconds=_THEME_DETAIL_CACHE_TTL_SECONDS,
                refresh_ahead_seconds=_THEME_DETAIL_REFRESH_AHEAD_SECONDS,
                build_budget_seconds=_THEME_DETAIL_WARM_BUILD_BUDGET_SECONDS,
                # A page built on a failed read lives `_THEME_DETAIL_DEGRADED_TTL_SECONDS`;
                # retrying sooner would only rebuild it against the same outage.
                cooldown_seconds=max(
                    _WARM_FAILURE_COOLDOWN_SECONDS, _THEME_DETAIL_DEGRADED_TTL_SECONDS,
                ),
                # The rows carry the DAY's move, like the cards.
                session_bound=True,
                # No active theme → nothing to warm (never "due" or "failed" every cooldown).
                enabled=lambda: self._theme_detail_warm_slugs() != [],
                stamp=self._theme_details_stamp,
                degraded=self._theme_details_degraded,
                busy=self._theme_details_busy,
                build=self._warm_theme_details,
            )
        if name == "signals":
            from app.services import signals_service as sig

            cls = sig.SignalsService
            key = sig._SIGNALS_CACHE_KEY
            return _WarmSpec(
                name=name,
                ttl_seconds=sig._SIGNALS_MEM_TTL_SECONDS,
                refresh_ahead_seconds=_SIGNALS_REFRESH_AHEAD_SECONDS,
                build_budget_seconds=sig._SIGNALS_BUILD_TIMEOUT_SECONDS,
                # A signals rebuild is ~21 FMP calls (8 of them the one-day-per-call earnings
                # calendar, 8 the two congress feeds); retry a failed card on the section's
                # own degraded cadence, not every 45 s.
                cooldown_seconds=max(_WARM_FAILURE_COOLDOWN_SECONDS, sig._SIGNALS_DEGRADED_TTL_SECONDS),
                session_bound=False,
                enabled=lambda: True,
                stamp=lambda: _entry_stamp(cls._cache, key),
                # A HELD entry (the good cards kept while their rebuild fails) is due again
                # after the cooldown exactly like a degraded one, so the warmer keeps retrying.
                degraded=lambda: key in cls._degraded_keys or key in cls._held_until,
                busy=lambda: key in cls._inflight,
                build=lambda: sig.get_signals_service().get_signals(force=True),
                # A hold's retry epoch gates the warmer too — a request-path hold sets it
                # without the warmer's cooldown, and the next tick would rebuild at once.
                not_before=lambda: cls._held_until.get(key, 0.0),
            )
        if name == "trillion":
            from app.services import trillion_club_service as tcs

            cls = tcs.TrillionClubService
            key = tcs._GROUP_KEY

            def _invalidated() -> bool:
                stamp = _entry_stamp(cls._group_cache, key)
                return stamp is not None and stamp <= cls._invalidated_at

            return _WarmSpec(
                name=name,
                ttl_seconds=tcs._CACHE_TTL_SECONDS,
                refresh_ahead_seconds=_TRILLION_REFRESH_AHEAD_SECONDS,
                build_budget_seconds=tcs._GROUP_TIMEOUT_SECONDS,
                cooldown_seconds=_WARM_FAILURE_COOLDOWN_SECONDS,
                session_bound=False,
                # Off → `get_group` reads nothing and caches nothing; warming it would
                # only "fail" every cooldown.
                enabled=lambda: bool(settings.TRILLION_CLUB_ENABLED),
                stamp=lambda: _entry_stamp(cls._group_cache, key),
                degraded=_invalidated,
                busy=lambda: key in cls._inflight,
                build=lambda: tcs.get_trillion_club_service().get_group(force=True),
            )
        raise KeyError(f"unknown Home warm section {name!r}")

    def warm_ordering_violations(self, tick_seconds: Optional[float] = None) -> List[str]:
        """Sections whose refresh-ahead + one tick + one worst-case build is NOT under the TTL.

        Empty is the invariant: then the warmer always lands a new entry before a request
        could find the old one expired. The Home warmer logs any violation at start-up (an
        env override of `HOME_WARM_TICK_SECONDS` or `SCANNER_PREWARM_INTERVAL_SECONDS` can
        break it); the tests pin it for the defaults.
        """
        tick = _warm_tick_seconds() if tick_seconds is None else float(tick_seconds)
        out: List[str] = []
        for name in WARM_SECTIONS:
            spec = self._warm_spec(name)
            pairs = [(name, spec.refresh_ahead_seconds, spec.ttl_seconds)]
            if spec.closed_ttl_seconds is not None and spec.closed_refresh_ahead_seconds is not None:
                # The universe's closed-window pair must keep the same ordering.
                pairs.append((
                    f"{name} (closed window)",
                    spec.closed_refresh_ahead_seconds, spec.closed_ttl_seconds,
                ))
            for label, ahead, ttl in pairs:
                total = ahead + tick + spec.build_budget_seconds
                if not total < ttl:
                    out.append(
                        f"{label}: refresh-ahead {ahead:.0f}s + tick {tick:.0f}s "
                        f"+ build {spec.build_budget_seconds:.0f}s = {total:.0f}s >= TTL "
                        f"{ttl:.0f}s"
                    )
        return out

    @classmethod
    def _warm_due_reason(cls, spec: _WarmSpec, now: float) -> Optional[str]:
        """Why ``spec`` should be rebuilt now, or None. Never awaits; pure dict reads."""
        if now < cls._warm_cooldown_until.get(spec.name, 0.0):
            return None
        if spec.not_before is not None and now < spec.not_before():
            return None
        stamp = spec.stamp()
        if stamp is None:
            return "missing"
        if spec.degraded():
            return "degraded"
        age = now - stamp
        if age < -_FUTURE_STAMP_TOLERANCE_SECONDS:
            return f"stamped {-age:.0f}s in the future"
        refresh_ahead = spec.refresh_ahead_seconds
        if (
            age >= refresh_ahead
            and spec.closed_window is not None
            and spec.closed_refresh_ahead_seconds is not None
            and spec.closed_window(stamp, now)
        ):
            # The universe inside one closed window lives longer (prices cannot move), so it
            # is due later. Any other phase pair — e.g. a stamp from the night read at
            # 04:00 ET — keeps the short age, so a phase change makes it due at once.
            refresh_ahead = spec.closed_refresh_ahead_seconds
        if age >= refresh_ahead:
            return f"{age:.0f}s old"
        if spec.session_bound and not _same_numbers_session(stamp, now):
            return "a new trading session"
        return None

    def refresh_due_sections(self, now: Optional[float] = None) -> List[str]:
        """Start ONE forced background rebuild for every section that is due; never awaits.

        Called by the Home warmer every `HOME_WARM_TICK_SECONDS`, around the clock. A
        section is due when its entry is missing, degraded, at least its refresh-ahead age
        old (the `_*_REFRESH_AHEAD_SECONDS` constants; the screener universe's is 840 s
        inside one closed window, where its TTL is 900 s), stamped in the future, or — for
        scanners, themes and theme details, whose rows carry the DAY's move — built for an
        earlier trading session. A section that just failed is skipped until its cooldown ends.

        Never two builds of one section: a section is skipped while its `_inflight` holds
        the key (a request is building it) or while this method's previous task for it is
        still running, and the forced build itself leads or joins that `_inflight` future.
        Because nothing here awaits a build, a slow scanner sweep never delays the pulse.

        ``now`` (epoch seconds) is injectable for tests. Returns the sections kicked.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning(
                "Home warm: refresh_due_sections called without a running event loop — "
                "nothing kicked"
            )
            return []
        now_ts = time.time() if now is None else float(now)
        kicked: List[str] = []
        notable: List[str] = []
        for name in WARM_SECTIONS:
            try:
                spec = self._warm_spec(name)
                if not spec.enabled():
                    continue
                reason = self._warm_due_reason(spec, now_ts)
                if reason is None or spec.busy():
                    continue
                running = self._warm_tasks.get(name)
                if running is not None and not running.done():
                    if running.get_loop() is loop:
                        continue
                    # Bound to a loop that is gone (a test's per-test loop, or a reloaded
                    # app): it can never finish here, so it must not block the section.
                    HomeDashboardService._warm_tasks.pop(name, None)
                task = loop.create_task(self._warm_one(spec, reason), name=f"home-warm:{name}")
                HomeDashboardService._warm_tasks[name] = task
                task.add_done_callback(
                    functools.partial(HomeDashboardService._on_warm_task_done, name)
                )
                kicked.append(name)
                if not reason.endswith("s old"):
                    notable.append(f"{name} ({reason})")
            except Exception as exc:  # noqa: BLE001 — one section never stops the others
                HomeDashboardService._warm_cooldown_until[name] = (
                    time.time() + _WARM_FAILURE_COOLDOWN_SECONDS
                )
                logger.warning(
                    "Home warm: could not check or kick the %s section: %s: %s — skipped "
                    "for %ds",
                    name, type(exc).__name__, exc, _WARM_FAILURE_COOLDOWN_SECONDS,
                    exc_info=True,
                )
        if notable:
            # Routine age refreshes (pulse ~1/min) stay at DEBUG; a missing, degraded or
            # session-crossing section is worth a line.
            logger.info("Home warm: rebuilding %s", ", ".join(notable))
        elif kicked:
            logger.debug("Home warm: rebuilding %s", ", ".join(kicked))
        return kicked

    async def _warm_one(self, spec: _WarmSpec, reason: str) -> bool:
        """Run one forced build and judge it. True only when it left a NEW, good entry.

        A build that raised, wrote nothing (an empty pulse, a failed themes read), left the
        old entry in place, or wrote a degraded one puts the section in cooldown and logs a
        WARNING; a success clears the cooldown. Never raises an `Exception`.
        """
        started = time.monotonic()
        try:
            before = spec.stamp()
            await spec.build()
        except Exception as exc:  # noqa: BLE001 — judged and logged here, never re-raised
            self._note_warm_failure(spec, f"{type(exc).__name__}: {exc}", exc_info=True)
            return False
        after = spec.stamp()
        if after is None:
            problem = "nothing was cached"
        elif after == before:
            problem = "the cached entry was not replaced"
        elif spec.degraded():
            problem = "the new entry is degraded"
        else:
            problem = None
        if problem is not None:
            self._note_warm_failure(spec, problem)
            return False
        if HomeDashboardService._warm_cooldown_until.pop(spec.name, None) is not None:
            logger.info("Home warm: %s recovered (%s)", spec.name, reason)
        logger.debug(
            "Home warm: %s rebuilt in %.2fs (%s)", spec.name, time.monotonic() - started, reason
        )
        return True

    @staticmethod
    def _note_warm_failure(spec: _WarmSpec, problem: str, *, exc_info: bool = False) -> None:
        HomeDashboardService._warm_cooldown_until[spec.name] = time.time() + spec.cooldown_seconds
        logger.warning(
            "Home warm: %s rebuild failed: %s — not retried for %.0fs",
            spec.name, problem, spec.cooldown_seconds,
            exc_info=exc_info,
        )

    @staticmethod
    def _on_warm_task_done(name: str, task: asyncio.Task) -> None:
        """Drop the strong reference, and retrieve anything `_warm_one` could not catch."""
        if HomeDashboardService._warm_tasks.get(name) is task:
            HomeDashboardService._warm_tasks.pop(name, None)
        if task.cancelled():
            logger.info("Home warm: %s rebuild cancelled", name)
            return
        exc = task.exception()
        if exc is not None:
            HomeDashboardService._warm_cooldown_until[name] = (
                time.time() + _WARM_FAILURE_COOLDOWN_SECONDS
            )
            logger.warning(
                "Home warm: %s rebuild task died: %s: %s — not retried for %ds",
                name, type(exc).__name__, exc, _WARM_FAILURE_COOLDOWN_SECONDS,
                exc_info=exc,
            )

    async def warm_all(self) -> Dict[str, bool]:
        """Force-rebuild every shared Home section, and the screener universe, concurrently.

        The boot warm: pulse, scanners, themes, every theme's detail page (joining the card
        build for its slugs), signals (its Supabase row reused while its content is under
        11.5 h old, else rebuilt), the Trillion group and `PriceService.refresh_universe()`. Each forced build leads or
        joins its section's `_inflight` future, so a request or warmer tick racing this
        never doubles a build. Returns ``{section: ok}`` — ok means the section now holds
        a NEW, good entry; a disabled section (the Trillion flag off) is left out.

        Never raises an `Exception`: each failed section logs one WARNING with its type and
        message (`_warm_one`). Cancellation propagates, and cancels the builds this call
        leads — the caller (the lifespan's boot warm) relies on that at shutdown.
        """
        started = time.monotonic()
        specs: List[_WarmSpec] = []
        outcome: Dict[str, bool] = {}
        for name in WARM_SECTIONS:
            try:
                spec = self._warm_spec(name)
                if spec.enabled():
                    specs.append(spec)
            except Exception as exc:  # noqa: BLE001 — that section fails, the rest warm
                outcome[name] = False
                logger.warning(
                    "Home warm-all: %s section unavailable: %s: %s",
                    name, type(exc).__name__, exc, exc_info=True,
                )
        results = await asyncio.gather(
            *(self._warm_one(spec, "boot warm") for spec in specs), return_exceptions=True
        )
        for spec, res in zip(specs, results):
            if isinstance(res, BaseException):
                # `_warm_one` catches every Exception, so this is a child's own
                # cancellation (or worse) — still one section, never the whole warm.
                logger.warning(
                    "Home warm-all: %s did not finish: %s: %s",
                    spec.name, type(res).__name__, res,
                )
                outcome[spec.name] = False
            else:
                outcome[spec.name] = bool(res)
        ordered = {name: outcome[name] for name in WARM_SECTIONS if name in outcome}
        failed = [name for name, ok in ordered.items() if not ok]
        log = logger.warning if failed else logger.info
        log(
            "Home warm-all: %d/%d sections warm in %.1fs%s",
            len(ordered) - len(failed), len(ordered), time.monotonic() - started,
            f" (not warm: {', '.join(failed)})" if failed else "",
        )
        return ordered

    @classmethod
    async def shutdown_warm_tasks(cls, timeout: float = 2.0) -> None:
        """Cancel every in-flight warm build and wait (bounded) for it to unwind.

        For the lifespan teardown, BEFORE the shared HTTP clients close: a warm build is a
        loose task, not one of `main.background_tasks`, and one still running would
        otherwise fail every request joined to it with closed-client errors.
        """
        loop = asyncio.get_running_loop()
        tasks = [t for t in cls._warm_tasks.values() if not t.done() and t.get_loop() is loop]
        for task in tasks:
            task.cancel()
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=timeout)
            if pending:
                logger.warning(
                    "Home warm: %d warm build(s) still unwinding after %.1fs at shutdown",
                    len(pending), timeout,
                )
        cls._warm_tasks.clear()

    # ── Trillion-Dollar Club Bets ─────────────────────────────────────

    async def _get_trillion_club_guarded(self) -> TrillionClubGroupResponse:
        """The Trillion-Dollar Club group, or an empty one. NEVER raises.

        `get_group_guarded` already promises not to raise; this second belt is for what it
        cannot cover — the service module failing to IMPORT (its own code, or the 13F rules
        it loads). The import is function-local for exactly that reason: a defect there
        must cost this section, not the module every Home request runs through."""
        try:
            from app.services.trillion_club_service import get_trillion_club_service

            return await get_trillion_club_service().get_group_guarded()
        except Exception as exc:  # noqa: BLE001 — a section degrades, Home never fails
            logger.warning(
                "Trillion club section unavailable: %s: %s", type(exc).__name__, exc,
                exc_info=True,
            )
            return TrillionClubGroupResponse()

    # ── Your Watchlist (user-scoped) ──────────────────────────────────

    async def _get_watchlist_guarded(
        self, user_id: Optional[str]
    ) -> Tuple[str, bool, List[MarketPulseItemResponse]]:
        """The caller's active-group tiles, the title, and whether that title names a group.

        DELIBERATELY NOT CACHED. Every other section on this screen uses a
        CLASS-LEVEL cache shared by all callers; keying one of those by user is how
        you end up serving one person's holdings to another, and this codebase has
        already been burned by exactly that class of bug. The cost is one Supabase
        read plus one batch-quote fan-out, both bounded and both behind the timeout
        below — cheap enough not to be worth the risk.
        """
        # The SHARED guest sentinel is not a user. Its rows are the pre-migration-108
        # pool that every signed-out install used to write into, so rendering them
        # would put strangers' tickers on an anonymous caller's Home — the very leak
        # 108 closes. The real client always sends X-Guest-Id, so this only affects
        # header-less callers, and for them "no section" is the honest answer.
        from app.dependencies import GUEST_USER_ID

        if not user_id or user_id == GUEST_USER_ID:
            return _WATCHLIST_DEFAULT_TITLE, False, []
        try:
            return await asyncio.wait_for(
                self._build_watchlist(user_id),
                _WATCHLIST_BUILD_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            # Degrade to "no section" rather than surfacing an error: Home is still a
            # complete screen without it. Logged so a persistently broken read is
            # greppable instead of silently looking like "user has no tickers".
            logger.warning(
                "Home watchlist strip unavailable for user=%s: %s: %s",
                user_id, type(exc).__name__, exc,
            )
            return _WATCHLIST_DEFAULT_TITLE, False, []

    async def _build_watchlist(
        self, user_id: str
    ) -> Tuple[str, bool, List[MarketPulseItemResponse]]:
        """The active group's tickers + one batch quote, under the group's own name.

        No sparkline: a per-ticker intraday series is one FMP call each, which would turn
        the most-visited screen into N+1 calls for a section that is a glanceable strip.

        FALLBACK LADDER — each step degrades to something honest, and every degradation is
        logged, because "user has no tickers" and "we could not read their group" render
        identically and only the log can tell them apart:

          1. active group with members  → its tickers, titled with its name
          2. active group but empty     → no tiles, still titled with its name (the user
                                          emptied THAT group; showing the master watchlist
                                          under its name would be a lie)
          3. no active group / read failed → master watchlist, titled "Your Watchlist"

        Step 3 is the pre-migration-126 behaviour, kept so a user mid-backfill, a client
        that has never opened Tracking, and a Supabase blip all still get a useful strip.
        """
        title = _WATCHLIST_DEFAULT_TITLE
        is_group = False
        symbols: List[str] = []
        rows: List[Dict[str, Any]] = []

        group = None
        try:
            group = await get_active_group(user_id)
        except ActiveGroupUnavailable as exc:
            logger.warning(
                "Home strip: active group unreadable for user=%s (%s) — "
                "falling back to the master watchlist",
                user_id, exc,
            )

        if group is not None:
            title = group.name or _WATCHLIST_DEFAULT_TITLE
            # Even a blank-named group is still a GROUP: the section must announce itself
            # rather than vanish, or creating a list reads as the strip breaking.
            is_group = True
            # First N in stored position order (portfolio_items.position) — the user's
            # CUSTOM order, the one they set by dragging in Manage Tickers — not
            # alphabetically and not by recency. This strip does NOT mirror Tracking or
            # Updates: those order by the device-local "Sort By" choice (Symbol, Price,
            # Date Added, ...), which the server never sees; they match this strip only
            # while that choice is Custom.
            symbols = group.tickers[:_WATCHLIST_MAX_TILES]
            if not symbols:
                logger.info(
                    "Home strip: active group %s is empty for user=%s — rendering no tiles",
                    group.id, user_id,
                )
                return title, is_group, []
            meta = await fetch_ticker_metadata(user_id, symbols)
            rows = [
                {"ticker": sym, **(meta.get(sym) or {})}
                for sym in symbols
            ]
        else:
            logger.info(
                "Home strip: no active group for user=%s — falling back to the master watchlist",
                user_id,
            )
            rows = await asyncio.to_thread(self._read_master_watchlist, user_id)
            symbols = list(dict.fromkeys(
                str(r["ticker"]).upper() for r in rows if r.get("ticker")
            ))

        if not symbols:
            return title, is_group, []

        quotes: Dict[str, Dict[str, Any]] = {}
        try:
            for q in await price_source(self).get_quotes_list(symbols):
                sym = q.get("symbol")
                if sym:
                    quotes[str(sym).upper()] = q
        except Exception as exc:
            # A tile with no quote is dropped below rather than shown at 0.00 — a
            # fabricated price on the user's OWN holdings is worse than no tile.
            logger.warning(
                "Home watchlist quotes failed for user=%s: %s: %s",
                user_id, type(exc).__name__, exc,
            )

        # The "Delisted" label, from the quotes already in hand (zero I/O for every symbol
        # that traded in the latest session; one shared bounded wait otherwise — inside
        # `_WATCHLIST_BUILD_TIMEOUT_SECONDS`). Never raises. Keys are UPPERCASE.
        listing_map = await get_delisted_many(quotes)

        by_ticker = {str(r["ticker"]).upper(): r for r in rows if r.get("ticker")}
        tiles: List[MarketPulseItemResponse] = []
        for sym in symbols:
            q = quotes.get(sym)
            if not q:
                continue
            listing = listing_map.get(str(sym).strip().upper())
            price = _finite_float(q.get("price"))
            change = _parse_pct(q.get("changePercentage"))
            if price is None or price <= 0:
                # A non-finite price would serialize to invalid JSON under allow_nan=False
                # and 500 the screen; a non-positive one is not a quote.
                continue
            # An UNKNOWN day change is the routine degraded state on the screener path —
            # `_from_screener` leaves `changePercentage` None whenever the
            # `market_close_snapshot` row is stale or missing (one missed overnight
            # ingest, or a thin name whose last print is days old). Dropping the tile
            # made every starred stock VANISH from Home after a missed ingest while
            # Tracking and Updates still listed them. Serve it with `change_known=False`,
            # exactly as `_fetch_pulse_item` does one function below; iOS gates the
            # sign, the colour and the dashed reference line on the flag.
            change_known = change is not None
            if not change_known and listing is not None:
                # A CONFIRMED delisting: the price is the last close and there is no day
                # change by design — not a data problem.
                logger.debug(
                    "Home watchlist: %s delisted %s — last close, no day change by design",
                    sym, listing.delisted_date,
                )
            elif not change_known and q.get("isActivelyTrading") is False:
                # FMP flags it inactive but no delisting is confirmed (not on FMP's list, it
                # traded after its row, the registry is cold, or a lookup is still running).
                # The "stale/missing close snapshot" wording below would be wrong here.
                logger.warning(
                    "Home watchlist: %s is flagged inactive by FMP (no delisting confirmed) "
                    "— no day change, serving with change_known=false", sym,
                )
            elif not change_known:
                logger.warning(
                    "Home watchlist: %s has no day change (stale/missing close snapshot) "
                    "— serving with change_known=false", sym,
                )
            row = by_ticker.get(sym, {})
            tiles.append(MarketPulseItemResponse(
                symbol=sym,
                name=display_name_for_row(sym, row.get("company_name")),
                # RESOLVED, not the raw column. `watchlist_items.asset_type` defaults to
                # 'Stock' (capital S — not even in iOS's lowercase vocabulary, so it fell
                # to `.stock`) and the add path only started writing it in 2026-09; every
                # older BTCUSD/SPY row still carries the default, and publishing it sent
                # a starred coin to the EQUITY screen. `resolve_asset_class` trusts a
                # meaningful stored value and otherwise decides from the symbol.
                type=resolve_asset_class(sym, row.get("asset_type")),
                price=price,
                change_percent=(round(change, 2) + 0.0) if change_known else 0.0,
                change_known=change_known,
                previous_close=_finite_float(q.get("previousClose")) if change_known else None,
                spark=[],
                # All four or none (`app/schemas/listing_status.py`).
                **(listing.wire() if listing is not None else {}),
            ))
        return title, is_group, tiles

    @staticmethod
    def _read_master_watchlist(user_id: str) -> List[Dict[str, Any]]:
        """Fallback source: the user's newest-added watchlist rows (pre-126 behaviour)."""
        return (
            get_supabase().table("watchlist_items")
            .select("ticker, company_name, asset_type, added_at")
            .eq("user_id", user_id)
            .order("added_at", desc=True)
            .limit(_WATCHLIST_MAX_TILES)
            .execute()
            .data
            or []
        )

    # ── Market Pulse (cache-aside) ────────────────────────────────────

    async def _get_pulse_cached(self, *, force: bool = False) -> List[MarketPulseItemResponse]:
        """The Market Pulse list, cache-aside + in-flight dedup.

        TTL depends on COMPLETENESS, not on "didn't raise": a full strip is good
        for `_CACHE_TTL_SECONDS` (60 s), a degraded one for 45 seconds. `_build_pulse`
        catches every per-tile failure and returns whatever survived, so it cannot
        raise — the old unconditional write meant a transient FMP blip pinned a
        partial or empty strip for the whole window, in a CLASS-level cache shared
        by every user. Every sibling builder in this file (get_scanners,
        get_themes, _float_row) already refuses to pin a degraded result.

        ``force`` (the warmers) skips ONLY the freshness check: a build already in
        flight is still joined, so a forced call never starts a second one.
        """
        cached = None if force else self._cache.get(_CACHE_KEY)
        if cached is not None:
            age = time.time() - cached[0]
            ttl = (
                _CACHE_TTL_SECONDS
                if _equity_tile_count(cached[1]) == len(_PULSE_SYMBOLS)
                else _CACHE_DEGRADED_TTL_SECONDS
            )
            if age < ttl:
                logger.debug("Market pulse served from in-memory cache")
                return cached[1]

        inflight = self._inflight.get(_CACHE_KEY)
        if inflight is not None:
            logger.debug("Market pulse joining in-flight fetch")
            return await asyncio.shield(inflight)

        loop = asyncio.get_event_loop()
        fut: asyncio.Future = loop.create_future()
        self._inflight[_CACHE_KEY] = fut
        try:
            pulse = await self._build_pulse()
            current = self._cache.get(_CACHE_KEY)
            if (
                force
                and _equity_tile_count(pulse) < len(_PULSE_SYMBOLS)
                and current is not None
                and _equity_tile_count(current[1]) == len(_PULSE_SYMBOLS)
                and 0 <= time.time() - current[0] < _CACHE_TTL_SECONDS
            ):
                # A forced refresh runs AHEAD of the TTL, so the complete strip it would
                # replace is still valid. Swapping in a partial one early — or handing
                # joiners an empty one — would make the warmer worse than no warmer; keep
                # the complete strip until it expires (the warmer backs off, and the next
                # build decides).
                logger.warning(
                    "Market pulse refresh came back degraded (%d/%d entitled tiles) — "
                    "keeping the complete strip (%.0fs old) until it expires",
                    _equity_tile_count(pulse), len(_PULSE_SYMBOLS), time.time() - current[0],
                )
                pulse = current[1]
            elif pulse:
                # An empty build is never cached at all (nothing to serve, and the
                # next request should retry immediately); a partial one is cached
                # so it can still be served as "last known good", but at the short
                # TTL resolved above.
                self._cache[_CACHE_KEY] = (time.time(), pulse)
                if _equity_tile_count(pulse) < len(_PULSE_SYMBOLS):
                    logger.warning(
                        "Market pulse degraded (%d/%d entitled tiles) — caching for only "
                        "%ds", _equity_tile_count(pulse), len(_PULSE_SYMBOLS),
                        _CACHE_DEGRADED_TTL_SECONDS,
                    )
            if not fut.done():
                fut.set_result(pulse)
            return pulse
        except BaseException as exc:  # propagate to all awaiters, then re-raise
            fail_shared_future(fut, exc)
            raise
        finally:
            self._inflight.pop(_CACHE_KEY, None)

    async def _get_pulse_guarded(self) -> List[MarketPulseItemResponse]:
        """`_get_pulse_cached` under a wall-clock ceiling, degrading to stale/empty.

        Mirrors `_get_scanners_guarded`. The `shield` is load-bearing: a per-request
        timeout must NOT cancel the shared build, because CancelledError is a
        BaseException that would poison every awaiter parked on `_inflight` (the
        documented scaling gotcha). The shielded build keeps running and warms the
        cache for the next request.
        """
        try:
            return await asyncio.wait_for(
                asyncio.shield(self._get_pulse_cached()),
                timeout=_PULSE_BUILD_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "Market pulse build exceeded %ds — falling back to the cached "
                "strip; the shielded build continues in the background",
                _PULSE_BUILD_TIMEOUT_SECONDS,
            )
            return self._stale_pulse()
        except Exception as exc:
            # Never let the strip take the whole dashboard down; the other three
            # sections are independent and already degrade on their own.
            logger.warning(
                "Market pulse failed: %s: %s — falling back to the cached strip",
                type(exc).__name__, exc,
            )
            return self._stale_pulse()

    def _stale_pulse(self) -> List[MarketPulseItemResponse]:
        """The cached strip, but only while it is young enough to pass off as live.

        Stale beats blank — up to a point. These prices render under a market
        status computed fresh on every request, so an unbounded stale serve would
        show a green "Markets Open" dot over quotes frozen half an hour ago with
        nothing on screen saying so. Past the ceiling, return nothing and let the
        client show its honest "Market data unavailable" placeholder.
        """
        cached = self._cache.get(_CACHE_KEY)
        if cached is None:
            return []
        age = time.time() - cached[0]
        if age >= _STALE_SERVE_CEILING_SECONDS:
            logger.warning(
                "Market pulse cache too old to serve (%.0fs >= %ds) — shipping an "
                "empty strip so the client shows 'Market data unavailable' rather "
                "than stale prices under a live market header",
                age, _STALE_SERVE_CEILING_SECONDS,
            )
            return []
        logger.info(
            "Serving stale market pulse (%d tiles, %.0fs old)", len(cached[1]), age
        )
        return cached[1]

    async def _pulse_quote_map(self) -> Dict[str, Dict[str, Any]]:
        """ONE batch quote for every ETF tile, keyed by upper-cased symbol. NEVER raises.

        One `batch-quote`-shaped request instead of one `/quote` per tile: it takes a
        comma-separated list and returns the identical field set (verified live across
        SPY / ONEQ / DIA / BRK-B), so this is the same data in 1 call, not 6.

        Best-effort: on failure it returns ``{}`` and every tile falls back to its own
        `/quote` (`_fetch_pulse_item`), so a batch outage degrades rather than blanks the
        strip.
        """
        quote_map: Dict[str, Dict[str, Any]] = {}
        try:
            rows = await price_source(self).get_quotes_list(
                [cfg["symbol"] for cfg in _PULSE_SYMBOLS]
            )
            for row in rows or []:
                if isinstance(row, dict) and row.get("symbol"):
                    quote_map[str(row["symbol"]).upper()] = row
        except Exception as e:
            logger.warning(
                "Pulse batch quote failed (%s: %s) — falling back to per-tile quotes",
                type(e).__name__, e,
            )
        return quote_map

    async def _pulse_extended_map(self) -> Dict[str, Dict[str, Any]]:
        """The newest pre-market / after-hours print per ETF tile, keyed by upper-cased
        symbol. NEVER raises.

        The Assets rows' own read (`tracking_service.get_extended_prints`) and its cache,
        so a symbol held on the Assets tab and shown here costs ONE FMP read per session
        phase, shared. 0 calls in the regular session; at most one per ETF a minute in
        pre-market / after-hours and one per 15 min when closed. The crypto tile is never
        asked (it trades round the clock). A failure or a read past
        `_PULSE_EXTENDED_TIMEOUT_SECONDS` costs every tile its chip, never the tile.
        """
        symbols = [cfg["symbol"] for cfg in _PULSE_SYMBOLS]
        try:
            prints = await asyncio.wait_for(
                get_extended_prints(
                    self.fmp, symbols,
                    {cfg["symbol"]: cfg.get("type", "") for cfg in _PULSE_SYMBOLS},
                    now=_pulse_now(),
                ),
                timeout=_PULSE_EXTENDED_TIMEOUT_SECONDS,
            )
        except Exception as e:
            logger.warning(
                "[HomePulse] extended-hours read failed (%s: %s) — tiles ship without a "
                "pre-market / after-hours chip",
                type(e).__name__, e,
            )
            return {}
        return {str(sym).upper(): found for sym, found in (prints or {}).items() if found}

    async def _build_pulse(self) -> List[MarketPulseItemResponse]:
        # ONE gather for every independent upstream read: the batch quote, the five
        # intraday sparklines and the crypto tile. The sparklines used to start only
        # after the batch quote returned (inside `_fetch_pulse_item`), which put the
        # whole quote leg (~0.2-0.4 s, a screener sweep when the universe is cold) in
        # front of every cold build. Same calls, same count — they just overlap now.
        #
        # The crypto tile rides the SAME gather. Awaiting it afterwards would add its
        # full latency to every cold build (measured: it doubled the build time under a
        # slow upstream, which matters because `_get_pulse_guarded` ships an empty strip
        # once the build passes `_PULSE_BUILD_TIMEOUT_SECONDS`).
        n = len(_PULSE_SYMBOLS)
        gathered = await asyncio.gather(
            self._pulse_quote_map(),
            *[
                self._fetch_sparkline(
                    cfg["symbol"], extended_hours=trades_extended_hours(cfg.get("type", ""))
                )
                for cfg in _PULSE_SYMBOLS
            ],
            self._get_crypto_pulse_tile(),
            self._pulse_extended_map(),
            return_exceptions=True,
        )
        quote_res, spark_results, crypto_res = gathered[0], gathered[1:1 + n], gathered[1 + n]
        extended_res = gathered[2 + n]
        if isinstance(extended_res, BaseException):
            # `_pulse_extended_map` never raises; this is a cancelled child (or a patched one).
            logger.warning(
                "[HomePulse] extended-hours read did not finish (%s: %s) — tiles ship "
                "without a pre-market / after-hours chip",
                type(extended_res).__name__, extended_res,
            )
            extended_map: Dict[str, Dict[str, Any]] = {}
        else:
            extended_map = extended_res or {}
        if isinstance(quote_res, BaseException):
            # `_pulse_quote_map` never raises; this is a cancelled child (or a patched one).
            logger.warning(
                "Pulse batch quote did not finish (%s: %s) — falling back to per-tile quotes",
                type(quote_res).__name__, quote_res,
            )
            quote_map: Dict[str, Dict[str, Any]] = {}
        else:
            quote_map = quote_res or {}

        sparks: List[Tuple[List[float], float, float]] = []
        for cfg, spark in zip(_PULSE_SYMBOLS, spark_results):
            if isinstance(spark, BaseException):
                # `_fetch_sparkline` never raises either. A failed series must cost the
                # line only — the tile still renders, exactly like a sparkline failure
                # inside `_fetch_pulse_item` — and must not trigger a second fetch.
                logger.warning(
                    "Pulse sparkline %s did not finish: %s: %s — tile served without it",
                    cfg["symbol"], type(spark).__name__, spark,
                )
                spark = ([], *FULL_SPAN)
            sparks.append(spark)

        results = await asyncio.gather(
            *[
                self._fetch_pulse_item(
                    cfg, quote_map.get(cfg["symbol"].upper()), spark=spark,
                    extended=extended_map.get(cfg["symbol"].upper()),
                )
                for cfg, spark in zip(_PULSE_SYMBOLS, sparks)
            ],
            return_exceptions=True,
        )
        pulse: List[MarketPulseItemResponse] = []
        for cfg, res in zip(_PULSE_SYMBOLS, results):
            if isinstance(res, BaseException):
                logger.warning(
                    "Pulse item %s failed: %s: %s",
                    cfg["symbol"], type(res).__name__, res,
                )
                continue
            if res is not None:
                pulse.append(res)

        if not pulse:
            logger.warning("Home dashboard: all %d pulse symbols failed", len(_PULSE_SYMBOLS))

        # Appended AFTER the completeness log above, and excluded from the degraded-TTL
        # gate by `_equity_tile_count`, so a CoinGecko failure cannot shorten the strip's
        # cache life.
        if isinstance(crypto_res, BaseException):
            logger.warning(
                "Crypto pulse tile failed: %s: %s — the rest of the strip is unaffected",
                type(crypto_res).__name__, crypto_res,
            )
        elif crypto_res is not None:
            pulse.append(crypto_res)
        return pulse

    async def get_crypto_pulse_tile(self) -> Optional[MarketPulseItemResponse]:
        """The Bitcoin pulse tile for OTHER surfaces — the widget's Market tile.

        A public door onto the SAME 600 s cache, so a second surface never becomes a second
        CoinGecko consumer: the Basic plan's monthly quota is the reason this tile has its
        own TTL at all (see `_PULSE_SYMBOLS`). Never raises; None means "omit the tile".
        """
        return await self._get_crypto_pulse_tile()

    async def _get_crypto_pulse_tile(self) -> Optional[MarketPulseItemResponse]:
        """The BTC tile, cached for `_CRYPTO_PULSE_TTL_SECONDS` independently of the strip.

        Returns None (tile simply absent) on any failure — never raises, and never counts
        against `len(_PULSE_SYMBOLS)`. See the budget note on `_PULSE_SYMBOLS`.
        """
        cached = self._cache.get(_CRYPTO_PULSE_CACHE_KEY)
        if cached is not None and time.time() - cached[0] < _CRYPTO_PULSE_TTL_SECONDS:
            return cached[1] or None

        try:
            tile = await self._fetch_pulse_item(_CRYPTO_PULSE_SYMBOL, None)
        except Exception as e:
            logger.warning(
                "Crypto pulse tile failed (%s: %s) — omitting it; the rest of the strip is "
                "unaffected", type(e).__name__, e,
            )
            return None
        if tile is not None:
            # Only a good tile is cached: pinning a miss for 10 minutes would be far worse
            # than for 60s, which is exactly why this cache is separate.
            self._cache[_CRYPTO_PULSE_CACHE_KEY] = (time.time(), tile)
        return tile

    # ── Daily Scanners ────────────────────────────────────────────────

    async def get_scanners(self, *, force: bool = False) -> ScannerGroupsResponse:
        """Build the three scanner cards, cache-aside (20-min) + in-flight dedup.

        Never re-raises: a build failure returns empty groups (and is NOT cached,
        so the next request retries). This keeps awaiters from being poisoned and
        keeps the shielded background build (see ``_get_scanners_guarded``) from
        leaving an unretrieved exception.

        ``force`` (the warmers) skips ONLY the freshness check: a build already in
        flight is still joined, so a forced call never starts a second one.
        """
        cached = None if force else self._scanner_cache.get(_SCANNER_CACHE_KEY)
        if cached is not None and (time.time() - cached[0]) < _SCANNER_CACHE_TTL_SECONDS:
            logger.debug("Scanners served from in-memory cache")
            return cached[1]

        inflight = self._scanner_inflight.get(_SCANNER_CACHE_KEY)
        if inflight is not None:
            logger.debug("Scanners joining in-flight build")
            return await asyncio.shield(inflight)

        loop = asyncio.get_event_loop()
        fut: asyncio.Future = loop.create_future()
        self._scanner_inflight[_SCANNER_CACHE_KEY] = fut
        try:
            try:
                # The entry is stamped with the build's START, not its end: movers and volume
                # read the market universe at the start, while the shorts leg (no overall
                # timeout) can run on for minutes. An end stamp let a slow build that read
                # pre-open numbers pass for today's session (`_same_numbers_session`, the
                # warmer's session check and `_stale_serve_problem` all read this stamp),
                # and the age it gives is the age of the numbers inside.
                started = time.time()
                result = await self._build_scanner_groups()
                # A degraded build is not an answer, and the cards are NOT independent:
                # movers and volume both come from one `get_scanner_inputs()` universe
                # read, while shorts read FINRA through its own 3-day cache. A universe
                # outage therefore yields movers=None, volume=None, shorts=<populated> —
                # the all-None test called that a healthy build and pinned "no Top Movers,
                # no Heavy Traffic" on Home for the full 20-minute TTL after a 15 s blip.
                # Degraded = the universe pair is missing, OR nothing at all came back.
                # (The movers card ranks the whole universe, so a legitimately empty pair
                # cannot happen.) Cached only briefly so the herd is still guarded while the
                # next request retries.
                degraded = _scanner_is_degraded(result)
                kept = self._still_good_scanners() if (force and degraded) else None
                if kept is not None:
                    # A forced refresh runs AHEAD of the TTL, so the good cards it would
                    # replace are still valid: keep them until they expire rather than
                    # swap in a degraded build early (the warmer backs off and retries).
                    logger.warning(
                        "Scanner refresh came back degraded — keeping the good cards "
                        "(%.0fs old) until they expire",
                        time.time() - kept[0],
                    )
                    result = kept[1]
                else:
                    stamp = started
                    if degraded:
                        # Held `_SCANNER_DEGRADED_TTL_SECONDS` from when it LANDS (a degraded
                        # entry is a herd guard, not an answer), and never later than its start.
                        stamp = min(
                            started,
                            time.time()
                            - (_SCANNER_CACHE_TTL_SECONDS - _SCANNER_DEGRADED_TTL_SECONDS),
                        )
                        logger.warning(
                            "Scanners built empty (movers/volume/shorts all unavailable) — "
                            "held for %ds, not the full %ds",
                            _SCANNER_DEGRADED_TTL_SECONDS, _SCANNER_CACHE_TTL_SECONDS,
                        )
                    self._scanner_cache[_SCANNER_CACHE_KEY] = (stamp, result)
            except Exception as exc:  # noqa: BLE001 — scanners must never fail the dashboard
                logger.warning("Scanner build failed: %s: %s", type(exc).__name__, exc)
                kept = self._still_good_scanners() if force else None
                # Empty and NOT cached → retries. A forced (early) refresh hands its
                # joiners the still-valid cards instead of an empty section.
                result = kept[1] if kept is not None else ScannerGroupsResponse()
            if not fut.done():
                fut.set_result(result)
            return result
        except BaseException as exc:
            # CancelledError (a BaseException, NOT caught above) on shutdown/cancel
            # must still settle the future, or a joined request hangs forever on a
            # popped-but-unresolved future. Mirrors get_dashboard / _get_pulse_cached.
            fail_shared_future(fut, exc)
            raise
        finally:
            self._scanner_inflight.pop(_SCANNER_CACHE_KEY, None)

    def _still_good_scanners(self) -> Optional[Tuple[float, ScannerGroupsResponse]]:
        """The cached scanner entry when it is good AND still inside its TTL, else None."""
        current = self._scanner_cache.get(_SCANNER_CACHE_KEY)
        if (
            current is not None
            and not _scanner_is_degraded(current[1])
            and 0 <= time.time() - current[0] < _SCANNER_CACHE_TTL_SECONDS
        ):
            return current
        return None

    async def _get_scanners_guarded(self) -> ScannerGroupsResponse:
        """Await scanners up to a hard timeout. ``asyncio.shield`` ensures a
        timeout never CANCELS the shared build (it keeps running in the
        background and caches for the next request) — we just stop waiting and
        ship the dashboard without scanners this round."""
        try:
            return await asyncio.wait_for(
                asyncio.shield(self.get_scanners()),
                _SCANNER_BUILD_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # TimeoutError or anything unexpected
            # The shielded build keeps running and will refresh _scanner_cache.
            # Meanwhile serve the last cached scanners — slightly stale cards beat a
            # blank section — but only while they are honest: under the age ceiling and
            # from the session the header describes. The rows carry prices and the
            # DAY's move, and "any age" (the old rule) put yesterday's movers under
            # today's "Markets Open".
            cached = self._scanner_cache.get(_SCANNER_CACHE_KEY)
            if cached is not None:
                problem = _stale_serve_problem(
                    cached[0],
                    in_session_ceiling=_SCANNER_STALE_CEILING_IN_SESSION_SECONDS,
                    off_session_ceiling=_SCANNER_STALE_CEILING_OFF_SESSION_SECONDS,
                )
                if problem is None:
                    logger.info(
                        "Scanners build slow (%s); serving last cached (age=%.0fs)",
                        type(exc).__name__, time.time() - cached[0],
                    )
                    return cached[1]
                logger.warning(
                    "Scanners build slow (%s: %s) and the cached copy is not servable (%s) "
                    "— shipping the section empty",
                    type(exc).__name__, exc, problem,
                )
                return ScannerGroupsResponse()
            logger.warning(
                "Scanners not ready this build (no cache yet): %s: %s",
                type(exc).__name__, exc,
            )
            return ScannerGroupsResponse()

    async def _build_scanner_groups(self) -> ScannerGroupsResponse:
        """Build all three cards concurrently; one card's failure → that card is
        ``None`` (iOS omits it), the others still render."""
        mv_result, shorts = await asyncio.gather(
            self._build_movers_and_volume(),
            self._build_shorts(),
            return_exceptions=True,
        )

        movers: Optional[ScannerGroupResponse] = None
        volume: Optional[ScannerGroupResponse] = None
        if isinstance(mv_result, BaseException):
            logger.warning(
                "Movers/volume scanner failed: %s: %s",
                type(mv_result).__name__, mv_result,
            )
        else:
            movers, volume = mv_result

        if isinstance(shorts, BaseException):
            logger.warning(
                "Shorts scanner failed: %s: %s", type(shorts).__name__, shorts
            )
            shorts = None

        return ScannerGroupsResponse(movers=movers, volume=volume, shorts=shorts)

    async def _build_movers_and_volume(
        self,
    ) -> Tuple[Optional[ScannerGroupResponse], Optional[ScannerGroupResponse]]:
        """Top Movers (gainers/losers) + Heavy Traffic (RVOL) share ONE batch of
        quotes over the in-play universe."""
        # ONE entitled screener sweep replaces three 402'd Market Performance calls
        # AND the profile fan-out that used to follow them.
        #
        # What this used to do: call biggest-gainers / biggest-losers / most-actives to
        # seed a candidate list, round-robin interleave them under a cap, then fan out
        # `get_company_profiles_batch` in chunks of 50 to fetch the marketCap /
        # averageVolume / isEtf that the quality gate and RVOL actually rank on.
        #
        # All three seed endpoints are now `402 Restricted Endpoint` — Market Performance
        # is in none of the nine purchased packages. `company-screener` IS entitled and
        # carries every one of those fields inline for the whole US universe in ~1 s, so
        # the seed calls and the entire fan-out both disappear rather than being replaced.
        #
        # The ranking below is untouched: `get_scanner_inputs` hands back exactly the
        # `(profile_map, change_map)` pair this function already built, in the same
        # profile shape, so `_is_quality_company` / `_movers_from_universe` / `_volume_rows`
        # and all of their hard-won guards keep working as-is.
        #
        # It also ranks a wider and cleaner pool. FMP's seed lists were capped at 50 each
        # and skewed to sub-$300M names and leveraged ETFs (measured 2026-09-07: six of
        # the top twenty at a $300M floor were 2x/3x products); this ranks every quality
        # company in the universe.
        profile_map, change_map = await get_market_movers_service().get_scanner_inputs()

        gainers = _movers_from_universe(profile_map, change_map, positive=True)
        losers = _movers_from_universe(profile_map, change_map, positive=False)
        volume_entries = _volume_rows(profile_map)

        await self._attach_rank1_sparks([gainers, losers, volume_entries])

        movers_group = (
            ScannerGroupResponse(kind="movers", gainers=gainers, losers=losers)
            if (gainers or losers) else None
        )
        volume_group = (
            ScannerGroupResponse(kind="volume", entries=volume_entries)
            if volume_entries else None
        )
        return movers_group, volume_group

    async def _build_shorts(self) -> Optional[ScannerGroupResponse]:
        """Skeptical Money — scan the curated universe for short interest, rank by
        % of float, top N. Bounded concurrency; per-ticker short interest is
        3-day cached, float is 24h cached, so warm runs are cheap."""
        universe = _load_short_universe()
        sem = asyncio.Semaphore(10)

        async def _one(ticker: str) -> Optional[Dict[str, Any]]:
            async with sem:
                try:
                    si = await get_short_interest(ticker)
                except Exception as exc:
                    logger.warning(
                        "Short interest for %s failed: %s: %s",
                        ticker, type(exc).__name__, exc,
                    )
                    return None
            if not si:
                return None
            if not _short_data_is_fresh(si):
                logger.debug(
                    "Skeptical Money: %s short data stale (settlement %s) — skipped",
                    ticker, si.get("settlement_date"),
                )
                return None
            shares_short = si.get("shares_short")
            precomputed = si.get("short_percent_of_float")
            # Fetch float to COMPUTE % when there's no usable precomputed value —
            # None OR <= 0 (an upstream glitch is falsy-but-present, and must not
            # suppress the FINRA/float compute path) — but we do have shares_short.
            precomputed_usable = isinstance(precomputed, (int, float)) and precomputed > 0
            float_row: Dict[str, Any] = {}
            if shares_short and not precomputed_usable:
                float_row = await self._float_row(ticker)
            pct = _short_pct(shares_short, float_row.get("floatShares"), precomputed)
            if pct is None:
                return None
            return {
                "symbol": ticker.upper(),
                "short_percent_of_float": pct,
                "float_row": float_row,
                # Carried through so the card can show "As of {settlement}" — the
                # FINRA print is bi-monthly, not a live daily figure. None for the
                # Precomputed-percent path (no settlement date).
                "settlement_date": si.get("settlement_date"),
            }

        results = await asyncio.gather(*[_one(t) for t in universe])
        items = [r for r in results if r is not None]
        if not items:
            return None

        # Rank by % of float, then quote the TOP candidates in one fan-out so the
        # $250M market-cap floor — the same quality bar the movers/volume cards
        # apply — can filter BEFORE the top-N cut. The most-shorted names skew
        # small, so filtering only the top 10 would leave gaps; we over-fetch a
        # bounded set (_SHORT_QUOTE_CANDIDATES) to keep the per-build quote burst
        # in check while reliably yielding 10 floor-passers.
        items.sort(key=lambda it: it["short_percent_of_float"], reverse=True)
        candidates = items[:_SHORT_QUOTE_CANDIDATES]
        candidate_symbols = [it["symbol"] for it in candidates]

        quotes = await price_source(self).get_quotes_list(candidate_symbols)
        qmap = {
            (q.get("symbol") or "").upper(): q
            for q in quotes
            if isinstance(q, dict) and q.get("symbol")
        }

        enriched: List[Dict[str, Any]] = []
        # Every floor-passer, most shorted first; the shown ten are picked below.
        for it in candidates:
            q = qmap.get(it["symbol"], {})
            market_cap = _finite_float(q.get("marketCap"))
            # $250M quality floor (parity with movers/volume). A missing/non-finite
            # market cap can't prove it clears the floor → drop.
            floor_cap = _finite_float(least_cap(q))
            if floor_cap is None or floor_cap < _SCANNER_MIN_MARKET_CAP:
                continue
            price_f = _finite_float(q.get("price"))
            if price_f is None or price_f <= 0:
                # Dropped, not published as `$0.00`: `ScannerRowResponse.price` is a
                # non-Optional float, and the profile fallback in `get_quotes` can hand
                # back a row with `price: None` (NaN/null) or `0` (halted/delisted) that
                # still clears the market-cap floor above. `_movers_from_universe` and
                # `_volume_rows` already skip `price <= 0`; this arm was the outlier.
                continue
            change = _parse_pct(q.get("changesPercentage"))
            if change is None:
                change = _parse_pct(q.get("changePercentage"))
            if change is None:
                # Dropped, not published as `0.0` — the same rule `_volume_rows` and
                # `_movers_from_universe` follow. `change_percent` is a non-Optional float
                # on the wire, so an unknown had nowhere to go but a fabricated flat day,
                # printed in the gain colour beside a real price. Heavily-shorted names
                # are exactly the ones that move.
                continue
            # The stock page's other half of the rule, which needs the company's own share
            # count: a percentage worked out on a float row from before new shares were issued
            # is "N/A" there and no row here; the next stock moves up (2026-12-28).
            problem = float_problem(
                it["float_row"].get("floatShares"), it["float_row"].get("outstandingShares"),
                company=company_count(q), percent=it["short_percent_of_float"],
            )
            if problem is not None:
                logger.info("Skeptical Money: %s left out, its float cannot be right (%s)",
                            it["symbol"], problem)
                continue
            enriched.append({
                "symbol": it["symbol"],
                "name": q.get("name") or it["symbol"],
                "price": price_f,
                "change_percent": change,
                "market_cap": market_cap,
                "short_percent_of_float": it["short_percent_of_float"],
                "settlement_date": it.get("settlement_date"),
            })

        enriched = await self._without_split_since_settlement(enriched)
        rows = _short_rows(enriched)
        if not rows:
            return None
        # Card-level "as of" = the latest settlement among the shown rows (ISO
        # strings sort chronologically); None when none carry a date.
        as_of = max(
            (e["settlement_date"] for e in enriched if e.get("settlement_date")),
            default=None,
        )
        await self._attach_rank1_sparks([rows])
        return ScannerGroupResponse(kind="shorts", entries=rows, as_of_date=as_of)

    async def _without_split_since_settlement(
        self, rows: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """The top `_SCANNER_ROWS` of `rows` (most shorted first), leaving out any name that
        split after its settlement (2026-12-20).

        The short position is as of the settlement and the float is today's, so after a 1-for-10
        reverse split the percentage reads ten times too high and the name heads the card. FMP's
        float follows a split late, so the figure cannot be corrected for certain either: the
        name waits for the next print, at most about two weeks. Only rows about to be SHOWN are
        checked (`split_factor_since`: two small reads each, remembered for six hours), the next
        ones that move up included. A row that cannot be checked stays."""
        kept, checked = list(rows), set()
        while True:
            due = [e for e in kept[:_SCANNER_ROWS]
                   if e["symbol"] not in checked and e.get("settlement_date")]
            if not due:
                return kept[:_SCANNER_ROWS]
            checked.update(e["symbol"] for e in due)
            factors = await asyncio.gather(*[
                split_factor_since(e["symbol"], e["settlement_date"], owner=self) for e in due
            ])
            split = {e["symbol"] for e, f in zip(due, factors) if f is not None and f != 1.0}
            if split:
                logger.info("Skeptical Money: left out until the next settlement, split since "
                            "this one: %s", ", ".join(sorted(split)))
                kept = [e for e in kept if e["symbol"] not in split]

    async def _attach_rank1_sparks(
        self, lists: List[List[ScannerRowResponse]]
    ) -> None:
        """Fetch a 1D intraday sparkline for the rank-1 (head) row of each
        non-empty list, in parallel, and attach it. Only rank-1 carries a spark
        (matching the iOS model); failures leave it ``[]``.

        Every scanner universe is US equities, so the default regular-hours window
        is the right one — these rows can never be a 24/7 asset.

        Note the scanner card's own 20-minute cache now SHOWS: the span makes the
        line stop where its data does, so a stale head row ends ~5% short of the
        card's width instead of being stretched to the edge. That is the honest
        rendering, not a regression."""
        heads = [rows[0] for rows in lists if rows]
        if not heads:
            return
        sparks = await asyncio.gather(
            *[self._fetch_sparkline(h.symbol) for h in heads]
        )
        for head, (spark, spark_from, spark_to) in zip(heads, sparks):
            head.spark = spark
            head.spark_from = spark_from
            head.spark_to = spark_to

    # ── Emerging Frontiers themes (server-driven, cache-aside + guard) ─

    async def get_themes(self, *, force: bool = False) -> ThemesGroupResponse:
        """Build the Emerging Frontiers cards, cache-aside (10-min) + in-flight dedup.

        Never re-raises: a build failure returns an empty group (NOT cached, so
        the next request retries). Mirrors ``get_scanners`` — keeps awaiters
        unpoisoned and the shielded background build (see ``_get_themes_guarded``)
        from leaving an unretrieved exception.

        ``force`` (the warmers) skips ONLY the freshness check: a build already in
        flight is still joined, so a forced call never starts a second one."""
        cached = None if force else self._themes_cache.get(_THEMES_CACHE_KEY)
        if cached is not None and (time.time() - cached[0]) < _THEMES_CACHE_TTL_SECONDS:
            logger.debug("Themes served from in-memory cache")
            return cached[1]
        if (
            cached is not None
            and time.time() < HomeDashboardService._themes_hold_until
            and _themes_stale_problem(cached) is None
        ):
            return cached[1]   # no prices a moment ago: every request would rebuild for nothing

        inflight = self._themes_inflight.get(_THEMES_CACHE_KEY)
        if inflight is not None:
            logger.debug("Themes joining in-flight build")
            return await asyncio.shield(inflight)

        loop = asyncio.get_event_loop()
        fut: asyncio.Future = loop.create_future()
        self._themes_inflight[_THEMES_CACHE_KEY] = fut
        generation = HomeDashboardService._themes_generation
        try:
            try:
                # Stamped with the build's START (as `get_scanners` is): the card % comes
                # from a universe read made after it, and the review/insight reads that end
                # the build can be slow, so an end stamp could pass pre-open numbers off as
                # today's session.
                started = time.time()
                result = await self._build_themes()
                # Cache ANY successful build — including a genuine "no active themes"
                # empty (mirrors get_scanners). _read_theme_rows now RAISES on a
                # Supabase error, so an empty here means the read succeeded with zero
                # active rows — safe to cache, and it stops re-reading Supabase every
                # request. Only a BUILD EXCEPTION (below) skips caching so it retries.
                result = self._settle_themes_build(result, started, generation)
            except Exception as exc:  # noqa: BLE001 — themes must never fail the dashboard
                logger.warning("Themes build failed: %s: %s", type(exc).__name__, exc)
                result = ThemesGroupResponse()  # empty; NOT cached → retries next request
            if not fut.done():
                fut.set_result(result)
            return result
        except BaseException as exc:
            # CancelledError (shutdown) must still settle the future or a joined
            # request hangs on a popped-but-unresolved future. Mirrors get_scanners.
            fail_shared_future(fut, exc)
            raise
        finally:
            # Only our OWN entry: a publish drops it, and a newer build may have taken the slot.
            if self._themes_inflight.get(_THEMES_CACHE_KEY) is fut:
                self._themes_inflight.pop(_THEMES_CACHE_KEY, None)

    def _settle_themes_build(
        self, result: ThemesGroupResponse, started: float, generation: int
    ) -> ThemesGroupResponse:
        """Cache a finished card build, or refuse to, and return what its callers get.

        * A review published while it ran: the build holds the old lists, so the cards that
          publish swapped in win.
        * Built without prices: the cards it would replace have theirs, so they stay while they
          are honest (`_stale_serve_problem`, the same lists), and for a minute nobody tries
          again. Otherwise the blank cards are kept for a minute only — an outage of seconds used to blank every % for ten.
        * A failed review or insights read: the new cards (fresh prices) for a minute.
        """
        result._built_at = started
        current = self._themes_cache.get(_THEMES_CACHE_KEY)
        if generation != HomeDashboardService._themes_generation:
            logger.info("Themes build started before a review was published — not cached")
            return current[1] if current is not None else result
        if result._degraded is None:
            HomeDashboardService._themes_hold_until = 0.0
            self._themes_cache[_THEMES_CACHE_KEY] = (started, result)
            return result
        if (
            result._degraded == _THEMES_NO_PRICES
            and current is not None
            and current[1]._degraded != _THEMES_NO_PRICES
            and current[1]._baskets == result._baskets
            and _themes_stale_problem(current) is None
        ):
            HomeDashboardService._themes_hold_until = (
                time.time() + _THEMES_DEGRADED_TTL_SECONDS
            )
            logger.warning(
                "Themes rebuilt without prices — keeping the good cards (%.0fs old)",
                time.time() - (current[1]._built_at or current[0]),
            )
            return current[1]
        logger.warning(
            "Themes build degraded (%s) — held for %ds, not the full %ds",
            result._degraded, _THEMES_DEGRADED_TTL_SECONDS, _THEMES_CACHE_TTL_SECONDS,
        )
        self._themes_cache[_THEMES_CACHE_KEY] = (_degraded_themes_stamp(started), result)
        return result

    async def _get_themes_guarded(self) -> ThemesGroupResponse:
        """Await themes up to a hard timeout. ``asyncio.shield`` ensures a timeout
        never CANCELS the shared build (it keeps running + caches for the next
        request) — we just stop waiting and ship the dashboard without themes this
        round, serving the last cached list if it is still honest (under the age
        ceiling and from the current trading session — the card % is the DAY's move)."""
        try:
            return await asyncio.wait_for(
                asyncio.shield(self.get_themes()),
                _THEMES_BUILD_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # TimeoutError or anything unexpected
            cached = self._themes_cache.get(_THEMES_CACHE_KEY)
            if cached is not None:
                problem = _themes_stale_problem(cached)
                if problem is None:
                    logger.info(
                        "Themes build slow (%s); serving last cached (age=%.0fs)",
                        type(exc).__name__, time.time() - (cached[1]._built_at or cached[0]),
                    )
                    return cached[1]
                logger.warning(
                    "Themes build slow (%s: %s) and the cached copy is not servable (%s) "
                    "— shipping the section empty",
                    type(exc).__name__, exc, problem,
                )
                return ThemesGroupResponse()
            logger.warning(
                "Themes not ready this build (no cache yet): %s: %s",
                type(exc).__name__, exc,
            )
            return ThemesGroupResponse()

    def _read_theme_rows(self) -> List[Dict[str, Any]]:
        """Read active theme rows from Supabase (SYNC — call via ``asyncio.to_thread``).

        Returns ``[]`` for a genuine "no active rows" (a CACHEABLE empty state), but
        RAISES on a Supabase error so ``get_themes`` does NOT pin a transient blip as
        empty for 10 min (it degrades UNcached and retries next request). Mirrors the
        detail-path ``_read_theme_row``. Function-local import avoids a load-time cycle."""
        from app.database import get_supabase

        sb = get_supabase()
        res = (
            sb.table(_THEMES_TABLE)
            # `*`, not a column list: `tickers_as_of` (migration 174) is read when present,
            # and a database that predates 174 still answers (same reason as the detail read).
            .select("*")
            .eq("is_active", True)
            .order("sort_order")
            .limit(_THEMES_MAX_ROWS)
            .execute()
        )
        return res.data or []

    async def _build_themes(self) -> ThemesGroupResponse:
        """Assemble the Emerging Frontiers cards.

        1. Read active rows from ``trending_themes``.
        2. Build the DEDUPED union of every theme's tickers and fetch quotes ONCE
           (``get_batch_quotes`` fans out per-ticker; querying per theme would
           re-fetch shared names N times).
        3. Per theme: ``ticker_count`` = len(configured tickers); ``change_percent``
           = avg daily % over the resolvable tickers (``_theme_change``)."""
        rows = await asyncio.to_thread(self._read_theme_rows)
        if not rows:
            return ThemesGroupResponse()

        # Normalize + DEDUPE each row's tickers once; build the deduped union for one
        # fetch. Per-row dedup matters: a duplicate in the editorial tickers[] array
        # would otherwise inflate ticker_count AND double-weight the average % change,
        # and disagree with the detail path (_build_constituents dedupes its union).
        row_tickers = [_theme_tickers(row.get("tickers")) for row in rows]
        union = {_canonical_symbol(t) for tickers in row_tickers for t in tickers}

        # Review info (monthly rotation) and insights read concurrently with the quotes;
        # both degrade to "nothing to show", never to a failed dashboard.
        slugs = [str(r.get("slug") or "").strip() for r in rows]
        review_task = asyncio.create_task(_latest_theme_review())
        insights_task = asyncio.create_task(_latest_theme_insights(slugs))

        change_map: Dict[str, float] = {}
        session: Optional[str] = None
        if union:
            # Fetch by the canonical (dash) form — FMP's /quote resolves BRK-B.
            quotes = await price_source(self).get_quotes_list(sorted(union))
            session = _changes_session(quotes)
            for q in quotes:
                if not isinstance(q, dict):
                    continue
                key = _canonical_symbol(q.get("symbol"))
                pct = _change_in_session(q, session)
                if key and pct is not None:  # only finite values (NaN/inf already dropped)
                    change_map[key] = pct
        # The day the % is about, so the app can say "today" or "Fri". The stamps know it;
        # without any, the clock does.
        change_date = session or _numbers_session(
            time.time() - _SESSION_GRACE_SECONDS).isoformat()

        review = await review_task
        insights = await insights_task
        themes: List[TrendingThemeResponse] = []
        for row, tickers in zip(rows, row_tickers):
            slug = str(row.get("slug") or "").strip()
            title = str(row.get("title") or "").strip()
            if not slug or not title:
                logger.warning(
                    "Skipping theme row with missing slug/title: slug=%r", row.get("slug")
                )
                continue
            accent_hex = (str(row.get("accent_hex") or "").strip()) or "22D3EE"
            change = _settled_theme_change(slug, insights.get(slug), tickers,
                                           _theme_change(tickers, change_map), change_date)
            themes.append(
                TrendingThemeResponse(
                    slug=slug,
                    title=title,
                    # Same column the detail's hero reads (`select("*")` above), so the app
                    # can paint the hero from the tapped card before the detail arrives.
                    subtitle=_theme_subtitle(row.get("subtitle")),
                    image_url=(row.get("image_url") or None),
                    accent_hex=accent_hex,
                    ticker_count=len(tickers),
                    change_percent=change,
                    change_date=change_date if change is not None else None,
                    updated_on=_iso_date(row.get("tickers_as_of")),
                    change_count=_review_change_count(review, slug, row.get("tickers_as_of")),
                    **_card_insight_fields(insights.get(slug), tickers,
                                           now=_theme_insights_now()),
                )
            )
        group = ThemesGroupResponse(themes=themes)
        group._baskets = tuple(
            (slug, tuple(tickers)) for slug, tickers in zip(slugs, row_tickers))
        if union and len(change_map) * 2 < len(union):
            # Every theme at once short of half its prices is an outage, not thin baskets.
            logger.warning(
                "Themes built with %d of %d day changes — treated as a price outage",
                len(change_map), len(union),
            )
            group._degraded = _THEMES_NO_PRICES
        elif getattr(review, "degraded", False) or isinstance(insights, _FailedInsightsRead):
            group._degraded = _THEMES_NO_SIDE_READS
        return group

    # ── Emerging Frontiers theme DETAIL (per-slug drill-down) ─────────

    async def get_theme_detail(
        self, slug: str, *, force: bool = False
    ) -> Optional[ThemeDetailResponse]:
        """Per-theme drill-down: the theme's hero (title/subtitle/image) + its live
        constituent companies. Cache-aside (10 min) + in-flight dedup, keyed by
        slug.

        ``force`` (the `theme_details` warm) skips ONLY the cache read: a build already in
        flight is still joined, a build begun before a review was published is still not
        cached, and a page built on a failed read is still kept for a minute only. A degraded
        build never replaces a still-servable GOOD page (`_settle_theme_detail`), so a
        refresh-ahead that meets an outage is no worse than no refresh.

        Returns ``None`` when no ACTIVE theme matches the slug (→ the endpoint
        404s). A transient FMP quote failure degrades to the header with an EMPTY
        constituent list (still cached — the header is valid). A Supabase read
        failure PROPAGATES so the endpoint returns a 502, not a misleading 404.

        The slug is matched CASE-SENSITIVELY (stripped only, NOT lowercased): the
        dashboard emits the row's slug verbatim (see ``_build_themes``) and the
        ``trending_themes.slug`` UNIQUE constraint is case-sensitive, so lowercasing
        here would 404 a legitimately-uppercase slug (e.g. "AI-Boom") that renders
        fine on the dashboard — and would also collide two distinct-cased rows in
        the cache."""
        key = (slug or "").strip()
        if not key:
            return None

        cached = None if force else self._theme_detail_cache.get(key)
        if cached is not None and _theme_detail_servable(cached, time.time()):
            logger.debug("Theme detail %s served from in-memory cache", key)
            return cached[1]

        inflight = self._theme_detail_inflight.get(key)
        if inflight is not None:
            logger.debug("Theme detail %s joining in-flight build", key)
            return await asyncio.shield(inflight)

        loop = asyncio.get_event_loop()
        fut: asyncio.Future = loop.create_future()
        self._theme_detail_inflight[key] = fut
        generation = HomeDashboardService._themes_generation
        try:
            flags: Dict[str, bool] = {}
            started = time.time()
            result = await self._build_theme_detail(key, flags=flags)
            # Cache a FOUND theme (even with empty constituents on a transient quote
            # failure). None (slug not found) is NOT cached, so a just-created theme
            # surfaces on the next request. A build that began before a monthly review was
            # published read the old list and is never cached.
            if result is not None and generation == HomeDashboardService._themes_generation:
                result = self._settle_theme_detail(
                    key, result, started, degraded=bool(flags.get("degraded")),
                )
            if not fut.done():
                fut.set_result(result)
            return result
        except BaseException as exc:  # settle awaiters (incl. CancelledError), then re-raise
            fail_shared_future(fut, exc)
            raise
        finally:
            if self._theme_detail_inflight.get(key) is fut:
                self._theme_detail_inflight.pop(key, None)

    def _settle_theme_detail(
        self, key: str, result: ThemeDetailResponse, started: float, *, degraded: bool,
    ) -> ThemeDetailResponse:
        """Cache a finished detail build (of the current generation), or refuse to; return what
        its callers get.

        Stamped with the build's START, the age of its prices. Built on a FAILED read (prices,
        review, insights, news) it is kept for a minute only — stamped as if nearly expired —
        and recorded in `_theme_detail_degraded` so the warmer can tell. But a degraded build
        never replaces a GOOD page that is still servable: the refresh-ahead warm rebuilds a
        page two minutes before it expires, and swapping a full page for one without its news
        or prices would make the warm worse than none. The good page stays (and is what the
        callers get) until it expires; the warmer, finding its entry unchanged, backs off and
        tries again.
        """
        result._built_at = started
        now = time.time()
        current = self._theme_detail_cache.get(key)
        if (
            degraded
            and current is not None
            and not self._theme_detail_is_degraded(key)
            and _theme_detail_servable(current, now)
        ):
            logger.warning(
                "Theme detail %s rebuilt on a failed read — keeping the good page (%.0fs old) "
                "until it expires",
                key, now - current[0],
            )
            return current[1]
        stamp = started
        if degraded:
            stamp = min(started, now - (
                _THEME_DETAIL_CACHE_TTL_SECONDS - _THEME_DETAIL_DEGRADED_TTL_SECONDS))
        entry = (stamp, result)
        self._theme_detail_cache[key] = entry
        if degraded:
            self._theme_detail_degraded[key] = entry
        else:
            self._theme_detail_degraded.pop(key, None)
        return result

    # ── Theme detail warm (the `theme_details` section of `WARM_SECTIONS`) ──
    #
    # Every theme on the Home cards gets its detail page built BEFORE anyone taps it: a page
    # built on tap cost ~1 s of server time on every open (production 2026-12-22: the theme
    # row, the news cache, its FMP fetch and two serial upserts on a miss). The slugs come from
    # the CACHED card group — the themes section owns that build and its retries — so a theme
    # the monthly rotation (or Studio) switches off stops being warmed when the cards change.

    def _theme_detail_is_degraded(self, slug: str) -> bool:
        """Is the cached page for ``slug`` the one a degraded build wrote?"""
        entry = self._theme_detail_cache.get(slug)
        return entry is not None and self._theme_detail_degraded.get(slug) is entry

    def _theme_detail_warm_slugs(self) -> Optional[List[str]]:
        """The slugs the detail warm keeps hot, in card order, or None while no card group is
        cached (cold, or every card build so far failed).

        [] means nothing to warm: no active theme, or every listed one was found switched off
        (`_theme_detail_warm_gone`, for this same card group only).
        """
        entry = self._themes_cache.get(_THEMES_CACHE_KEY)
        if entry is None:
            return None
        group = entry[1]
        gone_group, gone = HomeDashboardService._theme_detail_warm_gone
        skip = gone if gone_group is group else frozenset()
        out: List[str] = []
        seen: set = set()
        for theme in getattr(group, "themes", None) or ():
            slug = str(getattr(theme, "slug", "") or "").strip()
            if slug and slug not in seen and slug not in skip:
                seen.add(slug)
                out.append(slug)
        return out

    def _theme_details_stamp(self) -> Optional[float]:
        """The section's stamp: its OLDEST page's, or None while any listed theme has none (or
        no card group is cached) — a missing page makes the section due.

        With nothing to warm it is the card group's own stamp, so a pass that finds the list
        empty is judged a success (the section is then disabled, never "failed" each cooldown).
        """
        slugs = self._theme_detail_warm_slugs()
        if slugs is None:
            return None
        if not slugs:
            return _entry_stamp(self._themes_cache, _THEMES_CACHE_KEY)
        oldest: Optional[float] = None
        for slug in slugs:
            entry = self._theme_detail_cache.get(slug)
            if entry is None:
                return None
            stamp = float(entry[0])
            oldest = stamp if oldest is None else min(oldest, stamp)
        return oldest

    def _theme_details_degraded(self) -> bool:
        """True while any listed theme's page is one a degraded build wrote."""
        return any(self._theme_detail_is_degraded(s) for s in self._theme_detail_warm_slugs() or ())

    def _theme_details_busy(self) -> bool:
        """Skip this tick when a listed page is being built (a request leads it; the warm
        would only join), or while no card group is cached: the slugs come from it, and the
        themes section owns that build and its retries. The boot warm does not ask: there its
        pass joins the card build it runs beside."""
        slugs = self._theme_detail_warm_slugs()
        if slugs is None:
            return True
        return any(s in self._theme_detail_inflight for s in slugs)

    def _theme_detail_warm_reason(self, slug: str, now: float) -> Optional[str]:
        """Why a pass rebuilds this slug's page, or None. Every reason that makes the SECTION
        due (`_warm_due_reason` over the oldest page) makes that page due here too, so a due
        section never runs a pass that rebuilds nothing. A page within
        `_THEME_DETAIL_WARM_GROUP_SECONDS` of its refresh-ahead age is taken along."""
        entry = self._theme_detail_cache.get(slug)
        if entry is None:
            return "missing"
        if self._theme_detail_is_degraded(slug):
            return "degraded"
        age = now - float(entry[0])
        if age < -_FUTURE_STAMP_TOLERANCE_SECONDS:
            return f"stamped {-age:.0f}s in the future"
        if age >= _THEME_DETAIL_REFRESH_AHEAD_SECONDS - _THEME_DETAIL_WARM_GROUP_SECONDS:
            return f"{age:.0f}s old"
        if not _same_numbers_session(float(entry[0]), now):
            return "a new trading session"
        return None

    async def _warm_theme_details(self) -> Dict[str, str]:
        """The `theme_details` section's build: force-rebuild every listed theme's page that
        is due (on a cold process — the boot warm — that is every one), at most
        `_THEME_DETAIL_WARM_CONCURRENCY` at a time. Returns ``{slug: outcome}``.

        The slugs are the cached card group's. Only with none cached (the boot warm) is the
        card list read through `get_themes()`, which joins the themes section's build — never
        a second `trending_themes` scan beside a cached list, nor a retry of a failing card
        build behind the themes section's cooldown.

        One page failing never stops the others: each is logged with its slug, type and
        message, and `_warm_one` then judges the section by its stamp and `degraded`. A slug
        the detail read answers "not an active theme" for is set aside until the card group
        changes. Cancellation propagates (the lifespan's teardown).
        """
        if self._themes_cache.get(_THEMES_CACHE_KEY) is None:
            await self.get_themes()
        slugs = self._theme_detail_warm_slugs()
        if not slugs:
            return {}
        group_entry = self._themes_cache.get(_THEMES_CACHE_KEY)
        group = group_entry[1] if group_entry is not None else None
        now = time.time()
        due = [s for s in slugs if self._theme_detail_warm_reason(s, now) is not None]
        if not due:
            return {}
        before = {s: self._theme_detail_cache.get(s) for s in due}
        gate = asyncio.Semaphore(_THEME_DETAIL_WARM_CONCURRENCY)

        async def _one(slug: str) -> Optional[ThemeDetailResponse]:
            async with gate:
                return await self.get_theme_detail(slug, force=True)

        results = await asyncio.gather(*(_one(s) for s in due), return_exceptions=True)
        outcome: Dict[str, str] = {}
        gone: List[str] = []
        stack_logged = False
        for slug, res in zip(due, results):
            if isinstance(res, BaseException):
                # The theme-row read raised (Supabase), or a build this pass joined was
                # cancelled. One stack per pass: a Supabase outage fails every page alike.
                outcome[slug] = "failed"
                logger.warning(
                    "Home warm: theme detail %s not rebuilt: %s: %s",
                    slug, type(res).__name__, res,
                    exc_info=None if stack_logged else res,
                )
                stack_logged = True
            elif res is None:
                outcome[slug] = "gone"
                gone.append(slug)
            elif self._theme_detail_cache.get(slug) is before[slug]:
                # Kept the good page over a degraded build, or a review was published
                # mid-build (that build is never cached).
                outcome[slug] = "unchanged"
            elif self._theme_detail_is_degraded(slug):
                outcome[slug] = "degraded"
            else:
                outcome[slug] = "ok"
        if gone:
            gone_group, known = HomeDashboardService._theme_detail_warm_gone
            known = known if gone_group is group else frozenset()
            HomeDashboardService._theme_detail_warm_gone = (group, known | frozenset(gone))
            logger.info(
                "Home warm: theme(s) %s are on the cards but no longer active — not warmed "
                "until the card list changes",
                ", ".join(gone),
            )
        problems = {s: o for s, o in outcome.items() if o != "ok"}
        (logger.info if problems else logger.debug)(
            "Home warm: theme details rebuilt %d of %d%s",
            len(outcome) - len(problems), len(outcome),
            (" (" + ", ".join(f"{s}={o}" for s, o in problems.items()) + ")") if problems else "",
        )
        return outcome

    async def _build_theme_detail(
        self, slug: str, *, flags: Optional[Dict[str, Any]] = None
    ) -> Optional[ThemeDetailResponse]:
        """Read the theme row by slug, resolve its tickers to live constituents.

        `flags["degraded"]` is set when a read behind it failed (prices, the monthly review,
        the insights) or the news was too slow, so the caller can cache the result briefly."""
        row = await asyncio.to_thread(self._read_theme_row, slug)
        if row is None:
            return None
        flags = flags if flags is not None else {}
        tickers = _theme_tickers(row.get("tickers"))
        review_task = asyncio.create_task(_latest_theme_review())
        insights_task = asyncio.create_task(_latest_theme_insights([slug]))
        news_task = asyncio.create_task(_theme_news(slug, tickers))
        constituents = await self._build_constituents(tickers, flags=flags)
        day_change, day_change_date = flags.get("day_change") or (None, None)

        # Monthly review: each stock's role + "New", and what changed. All degrade to
        # nothing (never to an error) — the list itself is what the screen is for.
        latest = await review_task
        if getattr(latest, "degraded", False):
            flags["degraded"] = True
        review = latest.themes.get(slug)
        changes: List[ThemeChangeResponse] = []
        if review is not None:
            # Joined on the CANONICAL symbol, like the list itself: the review keeps the
            # stored form ("BRK.B") while the constituents are "BRK-B", and a raw lookup
            # lost the class share's tag, its "New" and its change-row name.
            roles = {_canonical_symbol(t): r for t, r in review.roles.items()}
            new = {_canonical_symbol(t) for t in review.new}
            constituents = [
                c.model_copy(update={"role": roles.get(c.ticker), "is_new": c.ticker in new})
                for c in constituents
            ]
            names = {c.ticker: c.company_name for c in constituents}
            # Removed stocks are no longer in the list, so their names are looked up; so is
            # any added one the list does not carry (a Studio edit after the review). Kept for
            # the review month, so the warm does not pay a profile call per build for them.
            unnamed = [ch.ticker for ch in review.changes
                       if not names.get(_canonical_symbol(ch.ticker))]
            if unnamed:
                names.update(await self._company_names(unnamed, run_month=review.run_month))
            changes = [ThemeChangeResponse(ticker=_canonical_symbol(ch.ticker),
                                           company_name=names.get(_canonical_symbol(ch.ticker), ""),
                                           action=ch.action, reason=ch.reason)
                       for ch in review.changes if _canonical_symbol(ch.ticker)]
        insights = await insights_task
        if isinstance(insights, _FailedInsightsRead):
            flags["degraded"] = True
        day_change = _settled_theme_change(slug, insights.get(slug), tickers,
                                           day_change, day_change_date)
        insight_fields = _detail_insight_fields(insights.get(slug), tickers)
        news_pool = await _bounded_theme_news(slug, news_task, flags)
        detail = ThemeDetailResponse(
            slug=str(row.get("slug") or slug),
            title=str(row.get("title") or "").strip(),
            subtitle=str(row.get("subtitle") or "").strip(),
            image_url=(row.get("image_url") or None),
            accent_hex=(str(row.get("accent_hex") or "").strip()) or "22D3EE",
            constituents=constituents,
            change_percent=day_change,
            change_date=day_change_date,
            # Only when THIS theme is in the latest review — same rule as the card's
            # change count. Otherwise the app would print "Reviewed <date> · No changes"
            # for a review it could not read, or one this theme was left out of.
            updated_on=_iso_date(row.get("tickers_as_of")) if review is not None else None,
            changes=changes,
            news=news_pool[:_THEME_NEWS_LIMIT],
            **insight_fields,
        )
        # Members whose quote did not resolve are in no list, so the Free prose gate cannot
        # check their names: it fails closed while any are missing (adversarial review
        # 2026-10-07). Not serialised — a private attribute of the cached detail.
        members = {_canonical_symbol(t) for t in tickers} - {""}
        unresolved = members - {c.ticker for c in constituents}
        if unresolved:
            logger.warning(
                "Theme detail %s: %d of %d member(s) did not resolve (%s) — the list omits "
                "them and the Free insight prose is locked for this build",
                slug, len(unresolved), len(members), ", ".join(sorted(unresolved)[:8]),
            )
        detail._unresolved_members = frozenset(unresolved)
        detail._news_pool = list(news_pool)
        return detail

    async def _company_names(self, tickers: List[str], *, run_month: str) -> Dict[str, str]:
        """Names for stocks no longer in the list (a removal's row), keyed by CANONICAL symbol.
        Best effort: a stock without one is simply absent (the row shows its ticker).

        Memoised for `run_month`'s review in `_review_names`: only the symbols it does not hold
        (or holds as an expired "no name") are asked, through `get_quotes_checked` so a FAILED
        read (kept for nobody) is told from a definite "no name" (kept for
        `_REVIEW_NAME_MISS_TTL_SECONDS`)."""
        wanted = sorted({_canonical_symbol(t) for t in tickers if _canonical_symbol(t)})
        now = time.time()
        memo_month, memo = self._review_names or (None, {})
        if memo_month != run_month:
            memo = {}
        names: Dict[str, str] = {}
        ask: List[str] = []
        for sym in wanted:
            hit = memo.get(sym)
            if hit is not None and hit[1] > now:
                if hit[0]:
                    names[sym] = hit[0]
            else:
                ask.append(sym)
        if not ask:
            return names
        try:
            quote_map, failed = await price_source(self).get_quotes_checked(ask)
        except Exception as exc:  # noqa: BLE001 — a missing name shows the ticker instead
            logger.warning("Theme change names unavailable for %s: %s: %s",
                           ", ".join(ask[:8]), type(exc).__name__, exc)
            return names
        fetched: Dict[str, str] = {}
        for key, q in (quote_map or {}).items():
            if not isinstance(q, dict):
                continue
            sym = _canonical_symbol(q.get("symbol") or key)
            name = str(q.get("name") or "").strip()
            if sym and name:
                fetched[sym] = name
        failed_syms = {_canonical_symbol(s) for s in (failed or ())}
        learned: Dict[str, Tuple[str, float]] = {}
        for sym in ask:
            if sym in fetched:
                learned[sym] = (fetched[sym], math.inf)
            elif sym not in failed_syms:
                learned[sym] = ("", now + _REVIEW_NAME_MISS_TTL_SECONDS)
        if failed_syms & set(ask):
            logger.warning("Theme change names: the price feed failed for %s — asked again "
                           "on the next build", ", ".join(sorted(failed_syms & set(ask))[:8]))
        if learned:
            # Re-read after the await: another build may have stored names meanwhile (merge,
            # never overwrite them). Expired misses are pruned; a newer month replaces the memo.
            cur_month, cur = self._review_names or (None, {})
            kept = {s: v for s, v in cur.items() if v[1] > now} if cur_month == run_month else {}
            self._review_names = (run_month, {**kept, **learned})
        names.update(fetched)
        return names

    async def _build_constituents(
        self, tickers: List[str], *, flags: Optional[Dict[str, Any]] = None
    ) -> List[ThemeConstituentResponse]:
        """Resolve a theme's tickers to live company rows (price, daily %, market
        cap, name) via ONE deduped batch-quote fan-out, ordered largest-cap first.
        Degrades to ``[]`` on an FMP failure (the hero still renders), and then sets
        ``flags["degraded"]`` — as it does when SOME members are missing because their feed
        failed. A member with no price at all (a delisted stock) does not set it: that would
        rebuild the page every minute for good."""
        flags = flags if flags is not None else {}
        if not tickers:
            return []
        union = sorted({_canonical_symbol(t) for t in tickers if _canonical_symbol(t)})
        if not union:
            return []
        try:
            quote_map, failed = await price_source(self).get_quotes_checked(union)
        except Exception as exc:  # noqa: BLE001 — degrade the list, never the screen
            logger.warning(
                "Theme constituents quote fetch failed: %s: %s", type(exc).__name__, exc
            )
            flags["degraded"] = True
            return []
        quotes = list(quote_map.values())
        if failed:
            logger.warning(
                "Theme constituents: the price feed failed for %d of %d member(s) (%s)",
                len(failed), len(union), ", ".join(sorted(failed)[:8]),
            )
            flags["degraded"] = True
        session = _changes_session(quotes)
        # The theme's own day change, by the Home card's rule and from the rows' own quotes, so
        # the badge beside "Companies" reads like the card and fits the list under it.
        moves = {_canonical_symbol(q.get("symbol")): _change_in_session(q, session)
                 for q in quotes if isinstance(q, dict)}
        day_change = _theme_change(tickers, {k: v for k, v in moves.items() if v is not None})
        if day_change is not None:
            flags["day_change"] = (day_change, session or _numbers_session(
                time.time() - _SESSION_GRACE_SECONDS).isoformat())

        rows: List[ThemeConstituentResponse] = []
        for q in quotes:
            if not isinstance(q, dict):
                continue
            sym = _canonical_symbol(q.get("symbol"))
            if not sym:
                continue
            price = _finite_float(q.get("price"))
            change = _change_in_session(q, session)
            market_cap = _finite_float(q.get("marketCap"))
            rows.append(
                ThemeConstituentResponse(
                    ticker=sym,
                    company_name=str(q.get("name") or "").strip(),
                    price=(round(price, 2) if price is not None else None),
                    change_percent=(round(change, 2) + 0.0 if change is not None else None),
                    market_cap=market_cap,
                )
            )
        # Largest market cap first (user choice). A missing cap sinks to the bottom;
        # deterministic tie-break by ticker so the order is stable across builds.
        rows.sort(key=lambda c: (-(c.market_cap or 0.0), c.ticker))
        if not rows or all(c.change_percent is None for c in rows):
            flags["degraded"] = True  # nothing priced, or no previous closes: not an answer
        return rows

    def _read_theme_row(self, slug: str) -> Optional[Dict[str, Any]]:
        """Read ONE active theme row by slug (SYNC — call via ``asyncio.to_thread``).

        ``select("*")`` (not an explicit column list) so this tolerates a DB that
        predates migration 082 — `subtitle` simply comes back absent → "". Returns
        ``None`` when no active row matches; RAISES on a Supabase error (so the
        endpoint surfaces a 502, not a misleading 404)."""
        from app.database import get_supabase

        sb = get_supabase()
        res = (
            sb.table(_THEMES_TABLE)
            .select("*")
            .eq("slug", slug)
            .eq("is_active", True)
            .limit(1)
            .execute()
        )
        data = res.data or []
        return data[0] if data else None

    async def _float_row(self, ticker: str) -> Dict[str, Any]:
        """FMP's shares-float row for a ticker, the one the stock page shows: from the shared
        memory for up to 24 hours (float moves slowly; only fetched when a short % must be
        computed), else read. A failed read is never remembered, so one blip cannot drop the
        ticker from the card for a day."""
        row = remembered_float_row(ticker, _FLOAT_TTL_SECONDS)
        if row is not None:
            return row
        try:
            row = await read_float_row(self.fmp, ticker)
        except Exception as exc:
            logger.warning("Shares float for %s failed: %s: %s", ticker, type(exc).__name__, exc)
        return newest_float_row(ticker, row)

    async def _fetch_pulse_item(
        self,
        cfg: Dict[str, str],
        quote: Optional[Dict[str, Any]] = None,
        *,
        spark: Optional[Tuple[List[float], float, float]] = None,
        extended: Optional[Dict[str, Any]] = None,
    ) -> Optional[MarketPulseItemResponse]:
        """Build one tile from a pre-fetched quote + an intraday sparkline.

        `extended` is this tile's `get_extended_prints` entry (`_pulse_extended_map`), or
        None: the pre-market / after-hours chip and gray tail, measured by the Assets rows'
        own rule (`extended_fields`) from this tile's regular price and drawn only beside a
        MEASURED day change (never a chip next to a "—").

        `quote` comes from the single `batch-quote` request in `_build_pulse`. When it
        is None (batch failed, or this symbol was missing from the response) the tile
        falls back to its own `/quote` — the pre-batch behaviour, kept so one bad batch
        degrades a tile rather than the strip.

        `spark` is the `_fetch_sparkline` result `_build_pulse` already fetched alongside
        the batch quote; given, this tile does not fetch its own. The crypto tile
        (`_get_crypto_pulse_tile`) passes neither and fetches both here.

        A missing quote/price drops the tile (returns None). Sparkline failure is
        non-fatal — the tile still renders with an empty series.
        """
        symbol = cfg["symbol"]
        if spark is not None:
            spark_result = spark
            if quote is None:
                quote = await price_source(self).get_quote(symbol)
        else:
            # Bitcoin trades 24/7 and the FMP commodity codes (GCUSD/CLUSD) are
            # continuously-quoted futures, so their intraday series must NOT be clipped
            # to the US equity session — that is what their own detail charts do
            # (crypto_service / commodity_service both pass extended_hours=True).
            # _PULSE_SYMBOLS already carries the class per tile.
            spark_task = self._fetch_sparkline(
                symbol, extended_hours=trades_extended_hours(cfg.get("type", ""))
            )
            if quote is None:
                quote, spark_result = await asyncio.gather(
                    price_source(self).get_quote(symbol), spark_task
                )
            else:
                spark_result = await spark_task
        spark_series, spark_from, spark_to = spark_result

        if not quote:
            logger.warning("No quote for pulse symbol %s — dropping tile", symbol)
            return None

        # FMP returns the % field as `changesPercentage`; some endpoints/versions
        # use the singular `changePercentage`. Accept either.
        change = quote.get("changesPercentage")
        if change is None:
            change = quote.get("changePercentage")

        # Route EVERY numeric through _finite_float: a non-finite (NaN/Inf) upstream
        # value passes a bare float() and, on the REQUIRED `price` field, serializes
        # as a non-standard JSON `NaN`/`Infinity` token → a hard 500 that poisons the
        # WHOLE dashboard for the cache window, defeating the per-tile drop. (Matches
        # every other builder in this file.)
        price_f = _finite_float(quote.get("price"))
        if price_f is None or price_f <= 0:
            logger.warning("Quote for %s has missing/bad price — dropping tile", symbol)
            return None

        change_f = _finite_float(change)
        change_known = change_f is not None
        if change_f is None:
            # THE THREE-STATE PATTERN, now made (2026-09-12). The note that used to sit
            # here said 0.0 renders "+0.00%" in GREEN — a tile asserting flat-and-up when
            # the move is unknown — and that the house answer was a `change_known`
            # companion bool "which has not been made". It has now.
            #
            # The premise that kept it tolerable had also expired: it read "these five
            # symbols are heavily traded ETFs read from `/stable/profile`, so an absent
            # change is a corrupt token rather than a routine state". `_build_pulse` now
            # reads them through the SCREENER batch (`get_quotes_list`), where
            # `_from_screener` leaves the change None on any stale/missing
            # `market_close_snapshot` row — the routine degraded state, not a corruption.
            # One missed overnight ingest painted all five tiles green at +0.00%.
            #
            # The tile is still NOT dropped: `test_pulse_non_finite_price_drops_tile_and_
            # never_serializes_nan` pins that a good PRICE survives a bad change. 0.0 stays
            # on the wire for shipped builds; `change_known=False` is what tells a current
            # client to render "—" in the neutral colour.
            logger.warning(
                "Quote for %s has a price but no usable change — tile served with "
                "change_known=false", symbol,
            )
            change_f = 0.0

        # Prior close → the dashed reference line on the iOS sparkline (drop if
        # missing/non-finite/non-positive so a bad value never anchors the line).
        prev_close_f = _finite_float(quote.get("previousClose"))
        previous_close = round(prev_close_f, 2) if (prev_close_f is not None and prev_close_f > 0) else None

        return MarketPulseItemResponse(
            symbol=symbol,
            name=cfg["name"],
            type=cfg["type"],
            price=round(price_f, 2),
            # `+ 0.0` collapses signed zero. round(-0.001, 2) is -0.0, and the iOS
            # repository colours off `changePercent >= 0` — which is TRUE for -0.0 —
            # while formatting with "%+.2f", which prints "-0.00". The tile would
            # read "-0.00%" in green. Same normalization _movers_from_universe and
            # _theme_change already apply.
            change_percent=round(change_f, 2) + 0.0,
            change_known=change_known,
            previous_close=previous_close,
            spark=spark_series,
            spark_from=spark_from,
            spark_to=spark_to,
            **extended_fields(extended if change_known else None, price_f, spark_series),
            **overnight_fields(extended if change_known else None, price_f),
        )

    async def _fetch_sparkline(
        self, symbol: str, extended_hours: bool = False
    ) -> Tuple[List[float], float, float]:
        """Latest-session 1D intraday closes (oldest-first) + their session span.

        Uses the SAME series the detail chart and the holdings cards draw (5-min
        intraday via the shared chart_helper), in the SAME session window that
        asset's detail chart uses — ``extended_hours=True`` for 24/7 assets
        (crypto, commodity futures), regular hours for equities and indices.

        That window is load-bearing, not cosmetic: ``_filter_regular_hours`` is a
        pure time-of-day test, so fetching a 24/7 series without it strips ~70% of
        the bars and ``_intraday_sparkline`` then pins the "latest day" to the last
        SURVIVING bar — the Bitcoin tile ends up drawing yesterday's 09:30–16:00
        slice beside a live price, contradicting both its own % change and the
        detail chart one tap away.

        Returns [] on failure — never a synthetic series. The span degrades to full
        width, i.e. the behaviour the tile had before spans existed.

        Outside the regular session a finished session's regular-hours series is served
        from `_spark_memo` instead of downloaded again (`_SPARK_MEMO_POST_CLOSE_DELAY_SECONDS`
        has the rules). In the regular session, and for every 24/7 series, this fetches
        exactly as before.
        """
        requested_at = time.time()
        memoized = self._spark_memo_get(symbol, extended_hours, requested_at)
        if memoized is not None:
            return memoized
        try:
            bars = await fetch_chart_data(
                self.fmp, symbol, "1D", extended_hours=extended_hours
            )
            # Same flag on both halves: the span describes the window the bars were
            # FETCHED in, so passing one and not the other would position a
            # regular-hours series against a 24h axis (or vice versa).
            result = _intraday_sparkline(bars, extended_hours=extended_hours)
        except Exception as exc:
            logger.warning(
                "Sparkline (1D intraday) for %s failed: %s: %s",
                symbol, type(exc).__name__, exc,
            )
            return ([], *FULL_SPAN)
        self._spark_memo_put(symbol, extended_hours, bars, result, requested_at)
        return result

    @classmethod
    def _spark_memo_get(
        cls, symbol: str, extended_hours: bool, now: float
    ) -> Optional[_SparkResult]:
        """The memoized series for ``symbol`` when it may be served at ``now``, else None.

        Never raises (`_fetch_sparkline` promises not to): an unexpected error is a miss,
        logged, and the caller fetches as it always did.
        """
        if extended_hours:
            return None
        try:
            key = (str(symbol).upper(), False)
            memo = cls._spark_memo.get(key)
            if memo is None:
                return None
            problem = _spark_memo_problem(memo, now)
            if problem is not None:
                logger.debug("Sparkline memo for %s not served: %s", key[0], problem)
                return None
            logger.debug(
                "Sparkline %s served from the memo (%s session, fetched %.0fs ago)",
                key[0], memo.session_day, now - memo.fetched_at,
            )
            return memo.as_result()
        except Exception as exc:  # noqa: BLE001 — a memo defect costs one fetch, never the tile
            logger.warning(
                "Sparkline memo read for %s failed: %s: %s — fetching instead",
                symbol, type(exc).__name__, exc, exc_info=True,
            )
            return None

    @classmethod
    def _spark_memo_put(
        cls,
        symbol: str,
        extended_hours: bool,
        bars: Any,
        result: _SparkResult,
        requested_at: float,
    ) -> None:
        """Memoize a freshly fetched series when `_spark_memo_refusal` allows it. Never raises.

        A store never replaces a memo fetched LATER (two concurrent builds can land out of
        order), and drops every entry of an older session; past `_SPARK_MEMO_MAX_ENTRIES`
        the oldest fetches go.
        """
        if extended_hours:
            return
        try:
            key = (str(symbol).upper(), False)
            last_bar = _spark_last_bar(bars)
            refusal = _spark_memo_refusal(result, last_bar, requested_at)
            if refusal is not None:
                reason, notable = refusal
                if notable and cls._spark_memo_noted.get(key) != reason:
                    if len(cls._spark_memo_noted) >= _SPARK_MEMO_MAX_ENTRIES:
                        cls._spark_memo_noted.clear()   # bounded; at worst a line repeats
                    cls._spark_memo_noted[key] = reason
                    logger.info(
                        "Sparkline %s not memoized: %s — fetched again on the next build",
                        key[0], reason,
                    )
                else:
                    logger.debug("Sparkline %s not memoized: %s", key[0], reason)
                return
            if last_bar is None:  # unreachable: `_spark_memo_refusal` refuses a missing bar
                return
            current = cls._spark_memo.get(key)
            if current is not None and current.fetched_at >= requested_at:
                logger.debug(
                    "Sparkline %s: a later fetch is already memoized — keeping it", key[0]
                )
                return
            memo = _SparkMemo(
                session_day=last_bar.date(),
                fetched_at=float(requested_at),
                series=tuple(float(v) for v in result[0]),
                span_from=float(result[1]),
                span_to=float(result[2]),
            )
            cls._spark_memo[key] = memo
            cls._spark_memo_noted.pop(key, None)
            for other, entry in list(cls._spark_memo.items()):
                if entry.session_day < memo.session_day:
                    cls._spark_memo.pop(other, None)
            if len(cls._spark_memo) > _SPARK_MEMO_MAX_ENTRIES:
                by_age = sorted(cls._spark_memo.items(), key=lambda kv: kv[1].fetched_at)
                for other, _entry in by_age[: len(by_age) - _SPARK_MEMO_MAX_ENTRIES]:
                    cls._spark_memo.pop(other, None)
            if current is None or current.session_day != memo.session_day:
                logger.info(
                    "Sparkline %s memoized for the %s session (%d points) — no chart call "
                    "for it until the next open",
                    key[0], memo.session_day, len(memo.series),
                )
        except Exception as exc:  # noqa: BLE001 — a failed store costs a later fetch only
            logger.warning(
                "Sparkline memo store for %s failed: %s: %s — it will be fetched again",
                symbol, type(exc).__name__, exc, exc_info=True,
            )


# ── Singleton ─────────────────────────────────────────────────────────

# ── Emerging Frontiers: monthly review + daily insights (migration 174) ──────────────
# Module-level so the rotation job can refresh the caches after it publishes. Every helper
# degrades to "nothing to show": the theme cards and detail must render exactly as they did
# before the rotation existed whenever its tables are missing or unreadable.

_THEME_NEWS_LIMIT = THEME_NEWS_LIMIT
# Asked for in the same ONE call: law-firm alerts are dropped and a Free caller is shown only
# news about the companies they can see, both AFTER the fetch. Asking for exactly eight let
# a burst of alerts, or of news about hidden companies, empty the section.
_THEME_NEWS_FETCH_LIMIT = 50


class _FailedNewsRead(list):
    """No news because the read FAILED (an empty list says there is none)."""


class _FailedInsightsRead(dict):
    """The insights read FAILED (a plain empty dict says there is no row yet). A page built on
    it must not live as long as a good one."""


async def _latest_theme_review():
    from app.services.theme_rotation.read_model import LatestReview, latest_review

    try:
        return await latest_review()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Theme review unavailable: %s: %s", type(exc).__name__, exc)
        return LatestReview(run_month=None)


async def _latest_theme_insights(slugs: List[str]) -> Dict[str, Dict[str, Any]]:
    try:
        from app.services.theme_insights_service import get_latest_insights, is_read_degraded

        wanted = [s for s in slugs if s]
        rows = await get_latest_insights(wanted) or {}
        # That service remembers a failure for a minute and answers it like "no row yet". Asked
        # HERE, before any other await: a later read of the same theme clears the note.
        return _FailedInsightsRead(rows) if is_read_degraded(wanted) else rows
    except Exception as exc:  # noqa: BLE001
        logger.warning("Theme insights unavailable: %s: %s", type(exc).__name__, exc)
        return _FailedInsightsRead()


# Strong references: a news read that outlived its build still has to finish (it fills the
# 6 h cache), and a bare task can be garbage-collected mid-flight.
_late_news_tasks: set = set()


async def _bounded_theme_news(
    slug: str, task: "asyncio.Task[List[ThemeNewsItemResponse]]", flags: Dict[str, bool]
) -> List[ThemeNewsItemResponse]:
    """The news when it arrives in time, else none for now. News is an extra: a hung read used
    to hold back the hero, the performance and the company list until the app gave up."""
    try:
        news = await asyncio.wait_for(asyncio.shield(task), _THEME_NEWS_WAIT_SECONDS)
        if isinstance(news, _FailedNewsRead):
            flags["degraded"] = True
        return news
    except asyncio.TimeoutError:
        logger.warning(
            "Theme news for %s not ready after %.0fs — the page ships without it",
            slug, _THEME_NEWS_WAIT_SECONDS,
        )
        _late_news_tasks.add(task)
        task.add_done_callback(_late_news_tasks.discard)
        flags["degraded"] = True
        return []


def _theme_news_key(slug: str, tickers: List[str]) -> str:
    """The news cache key. It names the LIST, not only the theme: after a monthly change the
    old list's headlines were served for up to six hours under the new one."""
    digest = hashlib.sha256(",".join(sorted(tickers)).encode()).hexdigest()[:8]
    return f"THEME-{slug}-{digest}"


async def _theme_news(slug: str, tickers: List[str]) -> List[ThemeNewsItemResponse]:
    """Recent news across ALL the theme's stocks (the index-news path: one multi-symbol FMP
    call, cached 6 h per list of stocks). Returns every usable item; the page shows the first
    `_THEME_NEWS_LIMIT`, a Free page the first that are about a company it shows."""
    symbols = [_canonical_symbol(t) for t in tickers if _canonical_symbol(t)]
    if not symbols:
        return []
    try:
        from app.services.news_cache_service import get_news_cache_service

        payload = await get_news_cache_service().get_index_news(
            _theme_news_key(slug, symbols), limit=_THEME_NEWS_FETCH_LIMIT,
            news_tickers=",".join(symbols),
        )
    except Exception as exc:  # noqa: BLE001 — news is an extra; the screen stands without it
        logger.warning("Theme news unavailable for %s: %s: %s", slug, type(exc).__name__, exc)
        return _FailedNewsRead()
    if (payload or {}).get("fetch_failed"):
        return _FailedNewsRead()
    from app.services.theme_insights_service import is_solicitation

    items: List[ThemeNewsItemResponse] = []
    for a in (payload or {}).get("articles") or []:
        title = str(a.get("headline") or "").strip()
        # Law-firm "shareholder alert" releases are solicitations, not news.
        if not title or is_solicitation(title):
            continue
        related = a.get("related_tickers") or []
        items.append(ThemeNewsItemResponse(
            title=title,
            source=str(a.get("source_name") or "").strip(),
            url=(a.get("article_url") or None),
            published_at=(str(a.get("published_at")) if a.get("published_at") else None),
            ticker=(str(related[0]).upper() if related else None),
        ))
    return items


def _chart_dates(one_year: Dict[str, Any], points: int) -> List[str]:
    """The dates of the chart's first, middle and last point, for the three labels under it.
    Empty unless the stored row has one valid, rising date per point: a label must never name
    a day its point is not on."""
    dates = one_year.get("dates")
    if not isinstance(dates, list) or points < 2 or len(dates) != points:
        return []
    picked = [_iso_date(dates[i]) for i in (0, (points - 1) // 2, points - 1)]
    if any(d is None for d in picked) or not picked[0] <= picked[1] < picked[2]:
        return []
    return [d for d in picked if d]


def _iso_date(value: Any) -> Optional[str]:
    """Strict YYYY-MM-DD (iOS parses exactly that). `strptime` alone accepted "2026-1-1"."""
    if not value:
        return None
    text = str(value)[:10]
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None


def _as_dict(value: Any) -> Dict[str, Any]:
    """A nested JSONB value that must be an object — anything else (a hand edit that
    stored a list) reads as empty, never as an AttributeError that hides every card."""
    return value if isinstance(value, dict) else {}


def _review_change_count(review: Any, slug: str, tickers_as_of: Any) -> Optional[int]:
    """Changes in the latest review — only when this theme WAS reviewed in it."""
    theme = getattr(review, "themes", {}).get(slug) if review is not None else None
    if theme is None or _iso_date(tickers_as_of) is None:
        return None
    return int(theme.change_count)


def _period_fraction(period: Any, key: str = "theme_return_pct") -> Optional[float]:
    """A stored PERCENT → the API's FRACTION, only when the period's coverage passed.

    `theme_insights_service` writes `status` ok | low_coverage | insufficient_history per
    period; anything but "ok" is null on the wire (never a number built on too few stocks).
    """
    if not isinstance(period, dict):
        return None
    if key == "theme_return_pct" and period.get("status") != "ok":
        return None
    pct = _finite_float(period.get(key))
    return pct / 100.0 if pct is not None else None


def _finite_series(values: Any) -> List[float]:
    """Finite points only; a series with ANY gap is dropped whole rather than drawn with
    silently shifted points."""
    if not isinstance(values, list) or len(values) < 2:
        return []
    out = [_finite_float(v) for v in values]
    return [v for v in out if v is not None] if all(v is not None for v in out) else []


def _pulse_now() -> datetime:
    """New York's clock for the pulse's extended-hours read, from the module's own
    `time.time()` so a test that pins `time` pins this too."""
    return datetime.fromtimestamp(time.time(), _ET_ZONE)


def _theme_insights_now() -> datetime:
    """The clock the card-trend age check reads (a seam for tests)."""
    return datetime.now(timezone.utc)


def _insight_basket_matches(row: Dict[str, Any], current: Optional[List[str]]) -> bool:
    """True when the insights row was computed on THIS list of stocks.

    On a rotation day the insights run (18:15 ET) goes BEFORE the rotation (18:30), and
    a catch-up or a Studio edit can change the list any time: until the next run, the row
    describes a basket that no longer exists while the app calls it "Current stocks".
    `current=None` skips the check."""
    if current is None:
        return True
    stored = _as_dict(row.get("performance")).get("constituents")
    if not isinstance(stored, list):
        return False
    have = {_canonical_symbol(c.get("ticker")) for c in stored if isinstance(c, dict)} - {""}
    want = {_canonical_symbol(t) for t in current} - {""}
    return bool(want) and have == want


def _card_trend_is_current(row: Dict[str, Any], now: datetime) -> bool:
    """The card's 1-month line carries no date, so it is drawn only from a row at most
    a few sessions old — a stalled job must not leave a month-old trend on every card."""
    as_of = _iso_date(_as_dict(row.get("performance")).get("as_of") or row.get("as_of"))
    if as_of is None:
        return False
    cutoff = last_completed_close(now).astimezone(_ET_ZONE).date()
    for _ in range(_CARD_TREND_MAX_SESSIONS_OLD):
        cutoff = previous_trading_day(cutoff)
    return datetime.strptime(as_of, "%Y-%m-%d").date() >= cutoff


def _card_insight_fields(row: Optional[Dict[str, Any]],
                         current: Optional[List[str]] = None, *,
                         now: Optional[datetime] = None) -> Dict[str, Any]:
    """`return_1m` / `spark_1m` for a card from the latest theme_daily_insights row —
    only when it was computed on the current list (`current`) and, given `now`, is recent."""
    if not row or not _insight_basket_matches(row, current):
        return {}
    if now is not None and not _card_trend_is_current(row, now):
        return {}
    periods = _as_dict(_as_dict(row.get("performance")).get("periods"))
    one_month = _as_dict(_as_dict(row.get("series")).get("one_month"))
    spark = _finite_series(one_month.get("theme"))
    return {"return_1m": _period_fraction(periods.get("1M")), "spark_1m": spark or None}


#: A gap this wide (percentage points) between the live average and the official one is not
#: price-feed drift: one of the two sources is wrong, and the log has to say so.
_SETTLED_CHANGE_WARN_GAP = 0.5


def _settled_theme_change(slug: str, row: Optional[Dict[str, Any]], current: List[str],
                          live: Optional[float], session: Optional[str]) -> Optional[float]:
    """The theme's day change: the note's official number once that session has one, else ``live``.

    The "Why it's moving" note is written from official closes; the live average uses the
    screener's last price, which can sit cents away ("+1.49%" above "rose 1.51%"; owner,
    2026-12-20: "Match the note"). A row exists only after its session closed, so a matching
    day means the market is shut. Never used for another day or another list of stocks, nor to
    fill in a blank: no live price is an outage, and is treated as one."""
    if live is None or session is None or not row or not _insight_basket_matches(row, current):
        return live
    perf = _as_dict(row.get("performance"))
    if _iso_date(perf.get("as_of") or row.get("as_of")) != session:
        return live
    day = _as_dict(_as_dict(perf.get("periods")).get("1D"))
    official = _finite_float(day.get("theme_return_pct")) if day.get("status") == "ok" else None
    if official is None:
        return live
    if abs(official - live) > _SETTLED_CHANGE_WARN_GAP:
        logger.warning(
            "Theme %s: official day change %.2f%% but live prices say %.2f%% for %s — a price "
            "or a close is wrong", slug, official, live, session,
        )
    return round(official, 2) + 0.0


def _detail_insight_fields(row: Optional[Dict[str, Any]],
                           current: Optional[List[str]] = None) -> Dict[str, Any]:
    """`performance` + `insight` for the detail screen from the latest insights row.

    Built on a different list than `current` (see `_insight_basket_matches`), the numbers
    are dropped — the card says "Current stocks" — and the dated summary stays, with its
    driver chips limited to stocks still in the list."""
    if not row:
        return {}
    out: Dict[str, Any] = {}
    same_basket = _insight_basket_matches(row, current)
    members = {_canonical_symbol(t) for t in current} if current is not None else None
    perf = _as_dict(row.get("performance"))
    stored = _as_dict(perf.get("periods"))
    periods = [ThemePeriodReturnResponse(
                   period=label,
                   theme=_period_fraction(stored.get(label)),
                   benchmark=_period_fraction(stored.get(label), "benchmark_return_pct"))
               for label in ("1M", "YTD", "1Y")]
    one_year = _as_dict(_as_dict(row.get("series")).get("one_year"))
    theme_series = _finite_series(one_year.get("theme"))
    bench_series = _finite_series(one_year.get("benchmark")) if theme_series else []
    if same_basket and any(p.theme is not None for p in periods):
        out["performance"] = ThemePerformanceResponse(
            as_of=_iso_date(perf.get("as_of") or row.get("as_of")), periods=periods,
            theme_series=theme_series,
            chart_dates=_chart_dates(one_year, len(theme_series)),
            benchmark_series=bench_series if len(bench_series) == len(theme_series) else [])
    summary = str(row.get("summary_text") or "").strip()
    if summary:
        drivers = row.get("drivers") if isinstance(row.get("drivers"), list) else []
        out["insight"] = ThemeInsightResponse(
            as_of=_iso_date(row.get("summary_as_of")),
            headline=str(row.get("summary_headline") or "").strip(),
            summary=summary,
            tickers=[str(d.get("ticker")).strip().upper() for d in drivers
                     if isinstance(d, dict) and str(d.get("ticker") or "").strip()
                     and (members is None or _canonical_symbol(d.get("ticker")) in members)],
        )
    return out


async def refresh_theme_caches() -> None:
    """After a rotation publishes: rebuild the theme cards and SWAP them in (never clear
    first — a cold build can come back empty and Home would hide the section), then drop
    the detail pages (the `theme_details` warm rebuilds them on its next tick). Other
    instances catch up within one TTL (10 min)."""
    from app.services.theme_rotation import read_model

    # First, before any await: a build already running read the old lists. It still answers
    # its own callers, but may not write the cache, and nobody new joins it.
    HomeDashboardService._themes_generation += 1
    HomeDashboardService._themes_inflight.clear()
    HomeDashboardService._theme_detail_inflight.clear()
    HomeDashboardService._theme_detail_cache.clear()
    HomeDashboardService._theme_detail_degraded.clear()
    HomeDashboardService._theme_detail_warm_gone = (None, frozenset())
    service = get_home_dashboard_service()
    service._review_names = None      # the new review's change rows are named afresh
    read_model.invalidate()
    try:
        from app.services.theme_insights_service import invalidate_cache

        invalidate_cache()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Theme insights cache not invalidated: %s: %s", type(exc).__name__, exc)
    try:
        started = time.time()
        fresh = await service._build_themes()
        if fresh.themes:
            # The new lists win even when their prices are missing — then only for a minute.
            fresh._built_at = started
            HomeDashboardService._themes_hold_until = 0.0
            stamp = started if fresh._degraded is None else _degraded_themes_stamp(started)
            HomeDashboardService._themes_cache[_THEMES_CACHE_KEY] = (stamp, fresh)
    except Exception as exc:  # noqa: BLE001 — the old cache stays; it expires in 10 min
        logger.warning("Theme cards not refreshed after rotation: %s: %s", type(exc).__name__, exc)
    # The `theme_details` warm finds every page missing on its next tick and rebuilds them on
    # the new lists (until then a tap builds its own page, as before the warm existed).
    HomeDashboardService._theme_detail_cache.clear()
    HomeDashboardService._theme_detail_degraded.clear()


_service: Optional[HomeDashboardService] = None


def get_home_dashboard_service() -> HomeDashboardService:
    global _service
    if _service is None:
        _service = HomeDashboardService()
    return _service
