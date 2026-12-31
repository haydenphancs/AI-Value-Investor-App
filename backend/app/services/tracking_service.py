"""
Tracking Service — aggregates watchlist + FMP market data for the Assets tab.

Design:
- All external calls (FMP, Supabase) run concurrently via asyncio.gather.
- Each section degrades gracefully: if one data source fails, the rest
  still return so the Assets tab always loads.
- Sparkline data is cached per-ticker for 5 minutes.
- Full feed is cached per-user for 30 seconds.
"""

import asyncio
import contextvars
import hashlib
import math
import time as _time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Optional, List, Dict, Any, Set, Tuple
import logging

from app.integrations.fmp import get_fmp_client, FMPClient, FMPUnavailableException
from app.integrations.fmp_entitlements import is_blocked_symbol
from app.services.chart_helper import (
    FULL_SPAN,
    after_hours_series,
    fetch_all_session_bars,
    fetch_extended_bars,
    fetch_sparkline_bars,
    intraday_span,
    latest_extended_print,
    latest_overnight_print,
    sparkline_precision,
    split_night_bars,
    _finite_or_none,
)
from app.services.asset_class import resolve_asset_class, symbol_trades_extended_hours
from app.services._classification_common import is_placeholder_text
from app.utils.postgrest_paging import fetch_all_rows
from app.utils.iso_dates import iso_utc_millis
from app.services.crypto_names import display_name_for_row
from app.database import get_supabase
from app.utils.supabase_errors import retry_idempotent_async
from app.schemas.tracking import (
    TrackedAssetResponse,
    AlertResponse,
    EarningsLiveResponse,
    TrackingFeedResponse,
    WhaleTradeItemResponse,
    AnalystRatingItemResponse,
    InsiderTransactionItemResponse,
)
from app.services._insider_common import (
    _display_name,
    classify_for_alerts,
    clean_role_title,
    is_equity_line,
    supersede_form4_amendments,
)
from app.services._analyst_common import (
    analyst_section_available,
    classify_for_alerts as classify_analyst_for_alerts,
)
from app.services._whale_common import (
    # Was a character-for-character clone below; the roll-up rule lives in ONE place.
    format_amount_short as _format_amount,
    parse_congress_amount_bounds,
    sum_amount_bounds,
    format_amount_range,
)
from app.services._whale_congress import ALERT_MAX_AGE_DAYS
from app.services._whale_row_rules import (
    collapse_redated_twins,
    iso_day,
    is_late_backfill_row,
)
from app.services.earnings_filing_service import _DUE_SLACK_SECONDS
from app.services.earnings_window_service import fetch_calendar_days
from app.services.extended_hours_service import (
    EXTENDED_HOURS_CLOSED_TTL,
    EXTENDED_HOURS_TTL,
    session_cache_tag,
)
from app.services.earnings_live_service import (
    LiveSnapshot,
    _revenue_estimate,
    card_fields,
    get_earnings_live_service,
    live_days,
    live_payload,
    newest_report,
    one_row_per_report,
    sheet_days,
)
from app.services._earnings_common import (
    parse_fmp_timing,
    timing_sentence,
    alert_report_time,
)
from app.config import settings
from app.core.client_app_version import (
    TRACKING_FEED_REASK_MIN_APP_VERSION,
    client_is_older_than,
)
from app.services.asset_class import uses_coingecko_price
from app.services.price_service import price_source
from app.services.listing_status_service import get_delisted_many
from app.services._shared_reads import SharedReadPool, detach, wait_until
from app.utils.market_hours import (
    ET,
    SESSION_REGULAR,
    is_trading_day,
    last_regular_session,
    latest_night_trade_date,
    session_phase,
)

logger = logging.getLogger(__name__)

#: Asset classes whose `company_profile_cache` row can actually carry a `sector`.
#: Everything else (crypto, indices, commodities, FX) has no sector by construction, so
#: leaving it in the backfill's "missing" set re-queries it on every single request.
_CLASSIFIABLE_ASSET_TYPES = {"stock", "etf"}


class _ReportDateOutOfWindow(Exception):
    """`get_earnings_live` was asked about a date past the calendar it reads. A class of its
    own so the endpoint answers 400 for this alone: pydantic's `ValidationError` is a
    `ValueError`, and catching that would call a response-shape bug bad input, unlogged."""


class WatchlistUnavailableError(Exception):
    """The user's watchlist rows could not be READ from Supabase.

    Deliberately NOT degraded into an empty feed. The iOS Assets tab purges any
    portfolio ticker that is absent from this feed, so an unreadable watchlist
    laundered into a successful empty response makes the client permanently
    delete every ticker — and every hand-entered shares/market_value — from every
    portfolio. Raising lets the endpoint answer 503 WATCHLIST_UNAVAILABLE, which
    the client can tell apart from "you have nothing on your watchlist".
    """


# ── Simple TTL Caches ───────────────────────────────────────────────

_feed_cache: Dict[str, Tuple[float, Any]] = {}
FEED_CACHE_TTL = 30  # 30 seconds per-user

# Hard cap on the number of cached feeds.
#
# The key space became caller-influenced with migration 108: guests are keyed per INSTALL
# (uuid5 of the X-Guest-Id header), so anyone can mint unlimited distinct keys just by varying
# that header. Each entry holds a full TrackingFeedResponse — every asset with quote, sparkline
# floats, and the earnings/whale/analyst/insider alert lists — and entries were only ever
# removed on a READ that found them expired. A key never read again was never freed, so the
# dict grew without bound for the life of the process: a slow OOM on a 512 MB Railway dyno,
# reachable by anyone with curl.
#
# The TTL is what keeps data fresh; this cap is what keeps the process alive.
_FEED_CACHE_MAX_ENTRIES = 500

# Value is the whole drawable series: closes PLUS the (from, to) session span iOS
# positions them with. Cached together because they describe the same bars — a
# cache that held only the closes would let a fresh span be paired with a stale
# series, drawing the line to a time its last bar never reached.
_sparkline_cache: Dict[str, Tuple[float, Tuple[List[float], float, float]]] = {}
# 2 minutes per-ticker. Bars arrive every 5 minutes, so this only ever costs the
# user half a bar of lag — but at the old 300s the line's end could sit a full
# bar behind the 30s-fresh quote beside it, which now READS as staleness because
# the span makes "where the data stops" visible instead of stretching it away.
SPARKLINE_CACHE_TTL = 120

# In-flight dedup on the per-user feed BUILD (CLAUDE.md invariant 4). Two clients on one
# account (phone + iPad, or a scripted pair) hitting the feed inside the same 30 s window
# used to run TWO full fan-outs — every per-ticker sparkline and insider call twice —
# because the cache is only written at the end. Keyed by user (`_feed_inflight_key`: and by
# the longer wait of an app that never re-asks); a joiner awaits the leader's future and gets
# the same response (or the same WatchlistUnavailableError).
_feed_inflight: Dict[str, asyncio.Future] = {}

# Per-user WRITE generation, bumped by `invalidate_feed_cache`. A build captures the
# generation it started under and `_feed_cache_set` refuses to pin a result from an
# older one; a joiner that adopted such a leader rebuilds instead of returning it.
#
# Why the pop in `invalidate_feed_cache` alone was not enough: the iOS 30 s price timer
# keeps a build running for as long as the Tracking tab is on screen — including while a
# detail screen is pushed over it — so a star tap's POST/DELETE routinely lands while a
# build that read the PRE-write watchlist is still in flight. That build then re-cached
# the stale list for another 30 s, and the client's post-confirm reconcile read it: a row
# the user had just removed came back, and a just-added one looked like an orphan to the
# client's portfolio purge (the client marker protects the add; nothing protected the
# remove).
_feed_generation: Dict[str, int] = {}
_feed_inflight_generation: Dict[str, int] = {}
# When the running build stops waiting for its slow parts (monotonic); absent = it waits for
# everything. A request joins only a build that ends within its own wait (`_outlasts_wait`).
_feed_inflight_ends: Dict[str, float] = {}
# One int per user who ever wrote; bounded so a long-lived process does not keep every
# guest install that ever added a ticker. Evicting a user resets them to generation 0,
# which only matters if a build for that user is in flight at that instant — those are
# skipped.
_FEED_GENERATION_MAX_ENTRIES = 10_000


# The suffix of an in-flight build that waits longer, for an app that never re-asks.
_FEED_INFLIGHT_OLD_APP_SUFFIX = "#old-app"


def _feed_inflight_key(user_id: str) -> str:
    """This request's `_feed_inflight` key: one build per user AND per wait.

    An app that never re-asks must not join a build that answers at the short budget — it
    would be handed exactly the partial rows its longer wait exists to avoid — and an app that
    does re-ask must not sit through the long one. The two builds cost no extra FMP call: their
    per-ticker reads are shared (`SharedReadPool`). `_feed_cache` stays keyed by user alone,
    because only a complete answer is ever cached.
    """
    if _feed_budget_seconds() > float(settings.TRACKING_FEED_BUDGET_SECONDS or 0):
        return user_id + _FEED_INFLIGHT_OLD_APP_SUFFIX
    return user_id


def _release_feed_inflight(user_id: str, future: "asyncio.Future") -> None:
    """Drop the in-flight entry under *user_id* (its `_feed_inflight_key`) — but only if it is
    still OURS.

    Identity-checked as defence in depth: a joiner that takes over after a cancelled
    leader installs its own future, and a leader's late `finally` must never pop a
    successor's entry (that would let a third caller start a duplicate fan-out and lose
    the generation the successor recorded). Today the cancelled leader's `finally` runs
    before the takeover, so the check is not observable through `get_tracking_feed`;
    it is pinned directly.
    """
    if _feed_inflight.get(user_id) is future:
        _feed_inflight.pop(user_id, None)
        _feed_inflight_generation.pop(user_id, None)
        _feed_inflight_ends.pop(user_id, None)


class _InflightLeaderCancelled(RuntimeError):
    """The leader's request went away before the build finished (client disconnect).

    `CancelledError` is a BaseException, so it would skip an `except Exception` and leave
    the future unresolved forever — every joiner would hang for the life of the process
    (`project_report_scaling`). The leader sets THIS on the future instead, and a joiner
    that receives it simply becomes the next leader rather than failing its own request
    for someone else's disconnect.
    """


# Per-ticker tier-1 cache for the insider (Form 4) fan-out, mirroring `_sparkline_cache`.
# This pass had NO cache at all: every feed build re-issued `insider-trading/search` for
# every watchlist ticker, 2× per minute per client. Form 4 data moves daily, so 10 min is
# comfortably fresh. Value is the per-ticker roll-up (or None — most tickers have no
# notable trade, and caching the None is where the saving is).
_insider_cache: Dict[str, Tuple[float, Any]] = {}
INSIDER_CACHE_TTL = 600
# Opportunistic sweep threshold — the key space is the union of every user's watchlist,
# which a scripted account can grow; entries are tiny but must not be unbounded.
_INSIDER_CACHE_SWEEP_AT = 5000

# Concurrency of each per-ticker fan-out (sparklines, insider). Unbounded, a 2,000-row
# watchlist launched 2,000 coroutines per pass; bounded, the same request costs the same
# number of calls but cannot open them all at once against FMP's per-minute window.
_PER_TICKER_FANOUT_CONCURRENCY = 16


def _insider_cache_get(ticker: str) -> Tuple[bool, Any]:
    """(hit, value). A cached None is a HIT — that is the common case and the saving."""
    entry = _insider_cache.get(ticker)
    if entry is None:
        return False, None
    ts, value = entry
    if _time.monotonic() - ts > INSIDER_CACHE_TTL:
        del _insider_cache[ticker]
        return False, None
    return True, value


def _insider_cache_set(ticker: str, value: Any) -> None:
    if len(_insider_cache) >= _INSIDER_CACHE_SWEEP_AT:
        now = _time.monotonic()
        for key in [k for k, (ts, _v) in _insider_cache.items() if now - ts > INSIDER_CACHE_TTL]:
            _insider_cache.pop(key, None)
        if len(_insider_cache) >= _INSIDER_CACHE_SWEEP_AT:
            # Still full of live entries: evict oldest-written first, like the feed cache.
            overflow = len(_insider_cache) - _INSIDER_CACHE_SWEEP_AT + 1
            for key in list(_insider_cache.keys())[:overflow]:
                _insider_cache.pop(key, None)
    _insider_cache[ticker] = (_time.monotonic(), value)


# Per-ticker tier-1 cache for the extended-hours print (`_get_extended_prints`). Keyed by
# TICKER, with the session the print was read for stored beside it — (monotonic_ts, tag,
# print) — so the dict stays bounded by the tickers ever asked about. The tag is
# "<last regular session>:<phase>": a mismatch is a miss, so 04:00, 16:00 and 20:00 ET each
# force a fresh read instead of serving yesterday's after-hours print into today's
# pre-market for a TTL. A cached None is a HIT (no trade after the bell, an empty FMP
# answer) — the same pin the sparkline keeps.
_extended_cache: Dict[str, Tuple[float, str, Optional[Dict[str, Any]]]] = {}
# Pre-market / after-hours: bars land every 5 minutes, so 60 s keeps the print within
# about one bar of FMP.
EXTENDED_PRINT_TTL = EXTENDED_HOURS_TTL
# 20:00-04:00 ET, weekends and holidays: the print cannot move. A half-day's 13:00-17:00
# after-hours also reads CLOSED in `session_phase`, so it refreshes at this pace too.
EXTENDED_PRINT_CLOSED_TTL = EXTENDED_HOURS_CLOSED_TTL
# Same key space as the insider cache (every user's watchlist), same bound.
_EXTENDED_CACHE_SWEEP_AT = 5000


def _extended_cache_get(
    ticker: str, tag: str, ttl: float
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """(hit, print). A print read for another session, or older than ``ttl``, is a miss."""
    entry = _extended_cache.get(ticker)
    if entry is None:
        return False, None
    ts, held_tag, value = entry
    if held_tag != tag or _time.monotonic() - ts > ttl:
        return False, None
    return True, value


def _extended_cache_set(ticker: str, tag: str, value: Optional[Dict[str, Any]]) -> None:
    if len(_extended_cache) >= _EXTENDED_CACHE_SWEEP_AT:
        now = _time.monotonic()
        for key in [k for k, (ts, _t, _v) in _extended_cache.items()
                    if now - ts > EXTENDED_PRINT_CLOSED_TTL]:
            _extended_cache.pop(key, None)
        if len(_extended_cache) >= _EXTENDED_CACHE_SWEEP_AT:
            overflow = len(_extended_cache) - _EXTENDED_CACHE_SWEEP_AT + 1
            for key in list(_extended_cache.keys())[:overflow]:
                _extended_cache.pop(key, None)
    _extended_cache[ticker] = (_time.monotonic(), tag, value)


# ── Time budget for one feed build (2026-12-21) ─────────────────────
#
# Measured in production, 2026-12-21: the Assets feed took 1.0-2.5 s whenever a poll had to
# re-read per-ticker FMP data (the sparkline cache lives 120 s, the extended-hours print 60 s
# after the bell), and 11.97 s when ONE after-hours chart read for JOBY hung — every row
# waited for the slowest of 20-60 calls. Owner: "showing something out first", with the rest
# loading behind it.
#
# With `TRACKING_FEED_BUDGET_SECONDS` > 0 a build therefore:
#   * always waits for the QUOTES in full (prices and day % are never left out), and for
#     any section that keeps no cache of its own (`_CUTTABLE_SECTIONS`);
#   * refreshes a per-ticker value past its refresh time through ONE shared read per key
#     (`SharedReadPool`) and waits for it at most until the deadline. Only a read still
#     running then is answered from the value it is refreshing — within the same session
#     day for a line, never past a bounded age, and never a print whose refresh FAILED;
#   * a value it does not have at all goes out empty at the deadline while its read keeps
#     going and fills the cache;
#   * gives an alert section that is still running at the deadline its last good answer for
#     this user (`_alert_sections_memo`), else nothing;
#   * says `complete: false` when anything was left out or served from a value whose
#     refresh had not landed, and is then NOT cached, so the app's re-ask a few seconds
#     later builds again (and joins the reads still running).
# 0 turns all of it off: the gather below waits for everything, as before.
#
# The re-ask is in the app from 1.06 on. An older one draws the partial answer and waits for
# its next poll, so its builds get `TRACKING_FEED_BUDGET_OLD_APP_SECONDS`
# (`_feed_budget_seconds`, 2026-12-24). The version is read only when a build picks its
# deadline and its in-flight key, never inside a section or a shared read: those results are
# shared by every user on every version.
#
# The budget reaches the section methods through a ContextVar so their signatures (pinned by
# the tests' stubs) stay as they are; a section called with no budget set behaves exactly as
# before, which is also what every caller other than the feed build gets.


# When the request now being answered started waiting (monotonic; `get_tracking_feed`).
_feed_request_began: "contextvars.ContextVar[Optional[float]]" = contextvars.ContextVar(
    "tracking_feed_request_began", default=None
)


def _feed_budget_seconds() -> float:
    """How long THIS request's build waits for its slow parts; 0 = for everything.

    Reads the caller's `X-App-Version` (request-scoped). No header, or one that does not
    parse, is not an old app: it gets the standard budget."""
    base = float(settings.TRACKING_FEED_BUDGET_SECONDS or 0)
    if base <= 0:
        return 0.0
    if client_is_older_than(TRACKING_FEED_REASK_MIN_APP_VERSION):
        # The longer wait is the REQUEST's, not each build's: one that already sat out a build
        # a watchlist write made useless gets what is left of it (never under the standard).
        began = _feed_request_began.get()
        waited = _time.monotonic() - began if began is not None else 0.0
        return max(base, float(settings.TRACKING_FEED_BUDGET_OLD_APP_SECONDS or 0) - waited)
    return base


# Requests that arrive together differ by milliseconds: they still share one build.
_FEED_JOIN_SLACK_SECONDS = 0.25


def _outlasts_wait(inflight_key: str) -> bool:
    """Whether the running build waits past what THIS request has left. Only an older app's
    request can meet one: it sat out a build a watchlist write made useless, and the request
    that followed the write has a whole wait of its own (5 s + 4.7 s when it joined that)."""
    ends = _feed_inflight_ends.get(inflight_key)
    if ends is None:
        return False
    return ends > _time.monotonic() + _feed_budget_seconds() + _FEED_JOIN_SLACK_SECONDS


def _longer_wait_left() -> float:
    """What is left of an older app's longer wait, seconds; 0 when the standard wait is all
    this request has (any app that re-asks, or a wait already used up)."""
    left = _feed_budget_seconds()
    return left if left > float(settings.TRACKING_FEED_BUDGET_SECONDS or 0) else 0.0


@dataclass
class _FeedBudget:
    """One feed build's deadline (event-loop time) and what it had to leave out."""

    deadline: float
    # Parts left out at the deadline (a section, or some rows of one) — the answer is partial.
    cut: Set[str] = field(default_factory=set)
    # Parts served from a value past its refresh time because its refresh had not landed.
    behind: Set[str] = field(default_factory=set)
    # Which rows, for the log line ("sparklines:JOBY"), capped at `_FEED_BUDGET_LOG_KEYS`:
    # the slow symbol must be greppable from the logs alone.
    keys: List[str] = field(default_factory=list)

    def remaining(self) -> float:
        return self.deadline - asyncio.get_running_loop().time()

    def mark_cut(self, section: str, key: Optional[str] = None) -> None:
        self.cut.add(section)
        self._note(section, key)

    def mark_behind(self, section: str, key: Optional[str] = None) -> None:
        self.behind.add(section)
        self._note(section, key)

    def _note(self, section: str, key: Optional[str]) -> None:
        if key is not None and len(self.keys) < _FEED_BUDGET_LOG_KEYS:
            self.keys.append(f"{section}:{key}")

    @property
    def complete(self) -> bool:
        return not self.cut and not self.behind


_feed_budget: "contextvars.ContextVar[Optional[_FeedBudget]]" = contextvars.ContextVar(
    "tracking_feed_budget", default=None
)

_FEED_BUDGET_LOG_KEYS = 12
# How old a per-ticker value may be and still be served while its refresh — waited for until
# the deadline first — is still running. Every such answer is `complete: false`.
#   * A sparkline: only a line whose OWN last bar is the session day a fresh read would draw
#     (`_sparkline_tags`), so yesterday's line never sits beside today's day %.
_SPARKLINE_STALE_MAX_SECONDS = 900
#   * An extended-hours print (a price): only for the same session tag, at most this much past
#     its own refresh time (one 5-minute bar after the 60 s pre-market / after-hours TTL),
#     and never once its refresh has FAILED — that row then has no chip, as before.
_EXTENDED_STALE_EXTRA_SECONDS = 240
#   * Form 4 data moves daily; an hour-old roll-up is still today's.
_INSIDER_STALE_MAX_SECONDS = 3600
# The whale_trades rows a watchlist reads (one Supabase query per build before this). They
# move when a hydration job runs (daily, six-hourly), so a minute is fresh and ten minutes is
# still serveable while the refresh runs. Keyed by the sorted ticker set; failures never kept.
_WHALE_ROWS_TTL_SECONDS = 60
_WHALE_ROWS_STALE_MAX_SECONDS = 600
_WHALE_ROWS_MAX_ENTRIES = 500
_whale_rows_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
# Whole sections still running at the deadline get this much longer before they are left
# out: the per-ticker sections end AT the deadline on their own and only need to assemble.
_SECTION_GRACE_SECONDS = 0.25
# The last good alert sections per user (`_alerts_with_memo`): served for a section still
# running at the deadline, only within the same watchlist generation and this age.
_ALERT_MEMO_MAX_AGE_SECONDS = 900
_ALERT_MEMO_MAX_ENTRIES = 500
# user → (generation, {section: (monotonic ts it was measured, alerts)}).
_alert_sections_memo: Dict[str, Tuple[int, Dict[str, Tuple[float, List[AlertResponse]]]]] = {}
# The session day a cached sparkline DRAWS — the date of its own last bar — key → (cache
# entry ts, "YYYY-MM-DD"). Written with the line by every read that stored one, so an entry
# without it (an empty line) is never served stale. Bounded with the cache.
_sparkline_tags: Dict[str, Tuple[float, str]] = {}
_SPARKLINE_CACHE_SWEEP_AT = 5000

_SPARKLINE_READS = SharedReadPool("tracking-sparkline", concurrency=_PER_TICKER_FANOUT_CONCURRENCY)
_EXTENDED_READS = SharedReadPool("tracking-extended", concurrency=_PER_TICKER_FANOUT_CONCURRENCY)
_INSIDER_READS = SharedReadPool("tracking-insider", concurrency=_PER_TICKER_FANOUT_CONCURRENCY)
# Keyed by a whole watchlist: its logs name the size and a hash, never the holdings.
_WHALE_READS = SharedReadPool(
    "tracking-whale-rows", concurrency=4,
    describe=lambda key: (
        f"{len(key.split(','))} tickers #{hashlib.sha256(key.encode()).hexdigest()[:10]}"
    ),
)


# What a budgeted refresh came to by the deadline (`_refresh_within_budget`).
_READ_RUNNING = "running"   # still running (or not started: the pool was at its cap)
_READ_FAILED = "failed"     # raised or was cancelled — its pool logged it
_READ_DONE = "done"


async def _refresh_within_budget(
    pool: SharedReadPool, key: str, factory: Any, budget: _FeedBudget,
) -> Tuple[str, Any]:
    """Start (or join) the ONE shared read for ``key`` and wait for it at most until the
    deadline. Never cancels it: a read still running fills its cache for the next answer."""
    task = pool.start(key, factory)
    if task is None:
        return _READ_RUNNING, None
    if not task.done():
        await wait_until([task], budget.remaining())
    if not task.done():
        return _READ_RUNNING, None
    if task.cancelled() or task.exception() is not None:
        return _READ_FAILED, None
    return _READ_DONE, task.result()


def _sparkline_tag_set(key: str, entry_ts: float, tag: str) -> None:
    if len(_sparkline_tags) >= _SPARKLINE_CACHE_SWEEP_AT:
        for k in [k for k in _sparkline_tags if k not in _sparkline_cache]:
            _sparkline_tags.pop(k, None)
        if len(_sparkline_tags) >= _SPARKLINE_CACHE_SWEEP_AT:
            overflow = len(_sparkline_tags) - _SPARKLINE_CACHE_SWEEP_AT + 1
            for k in list(_sparkline_tags.keys())[:overflow]:
                _sparkline_tags.pop(k, None)
    _sparkline_tags.pop(key, None)
    _sparkline_tags[key] = (entry_ts, tag)


def _sparkline_day(ticker: str, extended_hours: bool, line: List[float]) -> Optional[str]:
    """The session day *line* draws ("YYYY-MM-DD"), or None when it cannot be proved.

    Only when the cached entry holds this very line and its tag is that entry's: a read that
    landed after the row took its line may have replaced both, and its day is not this one's.
    """
    key = _sparkline_cache_key(ticker, extended_hours)
    entry = _sparkline_cache.get(key)
    tag = _sparkline_tags.get(key)
    if not line or entry is None or tag is None or tag[0] != entry[0] or entry[1][0] != line:
        return None
    return tag[1] or None


def _whale_rows_cache_set(key: str, rows: List[Dict[str, Any]]) -> None:
    _whale_rows_cache.pop(key, None)
    _whale_rows_cache[key] = (_time.monotonic(), rows)
    if len(_whale_rows_cache) > _WHALE_ROWS_MAX_ENTRIES:
        overflow = len(_whale_rows_cache) - _WHALE_ROWS_MAX_ENTRIES
        for k in list(_whale_rows_cache.keys())[:overflow]:
            _whale_rows_cache.pop(k, None)


def _alerts_with_memo(
    user_id: str,
    generation: int,
    budget: _FeedBudget,
    sections: Dict[str, List[AlertResponse]],
    failed: Set[str],
) -> Dict[str, List[AlertResponse]]:
    """This build's alert sections, a cut one replaced by the user's last good answer.

    A section that ended normally is the new last good answer. One left out at the deadline
    (`budget.cut`) takes the memo's when it is younger than `_ALERT_MEMO_MAX_AGE_SECONDS` and
    from the same watchlist generation — an empty list would read as "Nothing scheduled" and
    clear the user's alert cards for one poll. A section that RAISED, or could not be read
    (`_HeldAfterFailure`), keeps today's degraded answer (empty) and does not touch the memo.
    Neither does a build older than the memo: one that started before a watchlist write can still
    end after the build that followed it."""
    now = _time.monotonic()
    entry = _alert_sections_memo.get(user_id)
    held: Dict[str, Tuple[float, List[AlertResponse]]] = {}
    if entry is not None and entry[0] == generation:
        # Each section keeps the time IT was measured: a section cut build after build must
        # not keep an old answer alive by riding on the others' fresh stamps.
        held = {
            name: (ts, value) for name, (ts, value) in entry[1].items()
            if now - ts <= _ALERT_MEMO_MAX_AGE_SECONDS
        }
    out: Dict[str, List[AlertResponse]] = {}
    for name, value in sections.items():
        if name in budget.cut:
            kept = held.get(name)
            out[name] = kept[1] if kept is not None else value
        else:
            out[name] = value
            if name not in failed and not getattr(value, "fetch_failed", False):
                held[name] = (now, value)
    if entry is not None and entry[0] > generation:
        return out
    _alert_sections_memo.pop(user_id, None)
    _alert_sections_memo[user_id] = (generation, held)
    if len(_alert_sections_memo) > _ALERT_MEMO_MAX_ENTRIES:
        overflow = len(_alert_sections_memo) - _ALERT_MEMO_MAX_ENTRIES
        for k in list(_alert_sections_memo.keys())[:overflow]:
            _alert_sections_memo.pop(k, None)
    return out


def reset_feed_budget_state() -> None:
    """Forget every budget-mode cache and pool entry (tests' reset fixtures)."""
    _whale_rows_cache.clear()
    _alert_sections_memo.clear()
    _sparkline_tags.clear()
    for pool in (_SPARKLINE_READS, _EXTENDED_READS, _INSIDER_READS, _WHALE_READS):
        pool.clear()


def _has_extended_session(ticker: str, stored_type: Optional[str]) -> bool:
    """Whether a row can carry a pre-market / after-hours print at all.

    A licence-blocked symbol (index, commodity code, FX or crypto pair) has no FMP bars to
    read, and a coin has no extended session — it trades round the clock and its price is
    already live. A bare BTC / ETH is the listed ETF since migration 160 and qualifies.
    """
    if is_blocked_symbol(ticker):
        return False
    return resolve_asset_class(ticker, stored_type) not in ("crypto", "index")


def _fanout_tickers(tickers: List[str], user_id: str) -> List[str]:
    """The subset of the watchlist that gets the PER-TICKER enrichment this request.

    Bounds the READ, which a write cap cannot: rows already in production can exceed any
    cap added today. The feed still carries EVERY row (the client purges portfolio tickers
    missing from it); rows past the cap just come back with an empty sparkline and no
    insider alert. Newest-first, since that is the watchlist's own order.
    """
    cap = int(settings.TRACKING_FEED_MAX_TICKERS or 0)
    if cap <= 0 or len(tickers) <= cap:
        return tickers
    logger.warning(
        "[Tracking] user=%s has %d watchlist tickers — per-ticker enrichment capped at %d "
        "(TRACKING_FEED_MAX_TICKERS); the rest render without a sparkline/insider alert",
        user_id, len(tickers), cap,
    )
    return tickers[:cap]


def watchlist_is_full(supabase, user_id: str, ticker: str) -> bool:
    """True when adding `ticker` would push the user past `WATCHLIST_MAX_ITEMS`.

    Shared by BOTH insert paths — `POST /watchlist` and `POST /tracking/holdings` (an
    upsert into the same table) — because a cap on one is bypassable through the other.
    Counts rows OTHER than `ticker`, so a re-add / holdings edit of a ticker already on
    the list is never refused at the cap. Sync (postgrest is sync): call via `to_thread`.

    Fails OPEN with a WARNING: the cap is an abuse bound, not a correctness invariant, and
    refusing every add during a datastore blip would turn a 30 s Supabase hiccup into a
    user-visible "watchlist full". The insert itself still fails loudly if the store is
    really down.
    """
    cap = int(settings.WATCHLIST_MAX_ITEMS or 0)
    if cap <= 0:
        return False
    try:
        res = (
            supabase.table("watchlist_items")
            .select("id", count="exact")
            .eq("user_id", user_id)
            .neq("ticker", ticker)
            .limit(1)
            .execute()
        )
        count = res.count
        if count is None:
            # `count="exact"` unsupported by the client in use → cannot enforce; say so.
            logger.warning(
                "[Watchlist] row-cap check for user=%s got no count from PostgREST — "
                "cap not enforced for this add", user_id,
            )
            return False
        if int(count) >= cap:
            logger.warning(
                "[Watchlist] user=%s is at the watchlist cap (%d rows, cap %d) — refusing %s",
                user_id, count, cap, ticker,
            )
            return True
        return False
    except Exception as e:  # noqa: BLE001 — fail open, loudly
        logger.warning(
            "[Watchlist] row-cap check failed for user=%s (%s: %s) — cap not enforced "
            "for this add", user_id, type(e).__name__, e,
        )
        return False


def _feed_cache_get(user_id: str) -> Optional[TrackingFeedResponse]:
    entry = _feed_cache.get(user_id)
    if entry is None:
        return None
    ts, value = entry
    if _time.monotonic() - ts > FEED_CACHE_TTL:
        del _feed_cache[user_id]
        return None
    return value


def _feed_cache_set(
    user_id: str, value: TrackingFeedResponse, generation: Optional[int] = None
) -> None:
    # A build that started BEFORE a watchlist write must not pin what it read. `None`
    # (direct callers, tests) skips the check.
    if generation is not None and generation != _feed_generation.get(user_id, 0):
        logger.info(
            "[Tracking] feed build for user %s predates a watchlist write (gen %d < %d) "
            "— served, not cached", user_id, generation, _feed_generation.get(user_id, 0),
        )
        return
    # Move-to-end on write so the dict head is the least-recently-written, then evict from the
    # head past the cap. Mirrors `stock_overview_service._cache_set`. Expired entries are also
    # swept opportunistically here, because eviction on read alone never reclaims a key that
    # is never read again — which is every abandoned guest install.
    _feed_cache.pop(user_id, None)
    _feed_cache[user_id] = (_time.monotonic(), value)

    if len(_feed_cache) > _FEED_CACHE_MAX_ENTRIES:
        now = _time.monotonic()
        stale = [k for k, (ts, _v) in _feed_cache.items() if now - ts > FEED_CACHE_TTL]
        for key in stale:
            _feed_cache.pop(key, None)
        # Still over after dropping the expired ones → evict oldest-written first.
        if len(_feed_cache) > _FEED_CACHE_MAX_ENTRIES:
            overflow = len(_feed_cache) - _FEED_CACHE_MAX_ENTRIES
            for key in list(_feed_cache.keys())[:overflow]:
                _feed_cache.pop(key, None)
            logger.warning(
                "[Tracking] feed cache at cap (%d) — evicted %d least-recently-written entries",
                _FEED_CACHE_MAX_ENTRIES, overflow,
            )


def _text_or_none(value: Any, *, iso_code: bool = False) -> Optional[str]:
    """A stored/cached classification string, or None when it is a placeholder.
    ``iso_code=True`` for `country` ("NA" is Namibia, not a placeholder)."""
    if is_placeholder_text(value, iso_code=iso_code):
        return None
    return str(value).strip()


def invalidate_feed_cache(user_id: str) -> None:
    """Drop a user's cached feed after a watchlist/portfolio membership write.

    Load-bearing, not an optimisation. The Assets tab purges any portfolio ticker
    that is missing from this feed, and `addTickerFromSearch` refreshes the feed
    immediately after adding. Without this, that refresh reads the PRE-ADD cached
    response for up to `FEED_CACHE_TTL`, the just-added ticker looks like an
    orphan, and the client deletes it again server-side — the add silently undoes
    itself. The 30s price-refresh timer keeps the entry warm, so this is the
    common path, not a rare race.
    """
    # Bump FIRST and unconditionally: the entry to defeat may not exist yet — it is the
    # build in flight right now, which will try to write after this returns.
    _feed_generation[user_id] = _feed_generation.pop(user_id, 0) + 1   # move-to-end
    if len(_feed_generation) > _FEED_GENERATION_MAX_ENTRIES:
        for stale in list(_feed_generation.keys()):
            if len(_feed_generation) <= _FEED_GENERATION_MAX_ENTRIES:
                break
            if (
                stale == user_id
                or stale in _feed_inflight
                or stale + _FEED_INFLIGHT_OLD_APP_SUFFIX in _feed_inflight
            ):
                continue
            _feed_generation.pop(stale, None)
            # Its count starts again at 0: a memo from before would look newer for good.
            _alert_sections_memo.pop(stale, None)
    if _feed_cache.pop(user_id, None) is not None:
        logger.debug("[Tracking] feed cache invalidated for user %s", user_id)


def _sparkline_cache_key(ticker: str, extended_hours: bool) -> str:
    """Cache key for one ticker's sparkline series.

    MUST include the session window: the same ticker fetched with
    `extended_hours=True` and `False` yields two DIFFERENT series (the regular
    -hours variant is clipped to 09:30–16:00 ET). Keying on the ticker alone lets
    whichever request lands first pin its variant for every other caller.
    """
    return f"{ticker}:{'ext' if extended_hours else 'reg'}"


def _sparkline_cache_get(
    ticker: str, extended_hours: bool = False
) -> Optional[Tuple[List[float], float, float]]:
    key = _sparkline_cache_key(ticker, extended_hours)
    entry = _sparkline_cache.get(key)
    if entry is None:
        return None
    ts, value = entry
    if _time.monotonic() - ts > SPARKLINE_CACHE_TTL:
        del _sparkline_cache[key]
        return None
    return value


def _sparkline_cache_set(
    ticker: str,
    value: List[float],
    extended_hours: bool = False,
    span: Tuple[float, float] = FULL_SPAN,
) -> None:
    # Bounded like the insider and extended caches: the key space is every user's watchlist,
    # and since the time budget (2026-12-21) an expired entry is kept to be served stale, so
    # the read-side delete in `_sparkline_cache_get` no longer frees it.
    if len(_sparkline_cache) >= _SPARKLINE_CACHE_SWEEP_AT:
        now = _time.monotonic()
        keep_for = max(SPARKLINE_CACHE_TTL, _SPARKLINE_STALE_MAX_SECONDS)
        for key in [k for k, (ts, _v) in _sparkline_cache.items() if now - ts > keep_for]:
            _sparkline_cache.pop(key, None)
            _sparkline_tags.pop(key, None)
        if len(_sparkline_cache) >= _SPARKLINE_CACHE_SWEEP_AT:
            overflow = len(_sparkline_cache) - _SPARKLINE_CACHE_SWEEP_AT + 1
            for key in list(_sparkline_cache.keys())[:overflow]:
                _sparkline_cache.pop(key, None)
                _sparkline_tags.pop(key, None)
    key = _sparkline_cache_key(ticker, extended_hours)
    _sparkline_cache.pop(key, None)   # move-to-end: the dict head is the oldest write
    _sparkline_cache[key] = (_time.monotonic(), (value, span[0], span[1]))


# Re-exported under the module-private name the sparkline builder uses, so both
# sparkline paths share ONE precision rule (see chart_helper.sparkline_precision).
_sparkline_precision = sparkline_precision


def _downsample(values: List[float], target: int) -> List[float]:
    """Evenly downsample to at most *target* points, always keeping the FIRST
    and LAST (the iOS SparklineView colors green/red off values[0] and dots
    values[-1], so the open baseline and end point must survive)."""
    if len(values) <= target:
        return values
    step = (len(values) - 1) / (target - 1)
    idxs = sorted({round(i * step) for i in range(target)} | {0, len(values) - 1})
    return [values[i] for i in idxs]


# At most this many points in the after-hours tail: it covers at most four hours (48
# five-minute bars) drawn in ~40% of an 80pt chart, against the session's 30 in ~60%.
_AFTER_HOURS_SPARK_POINTS = 20


def _sample_on_clock(values: List[float], target: int) -> List[float]:
    """At most *target* points of an evenly TIMED series, each the value as of the moment
    iOS draws it.

    The tail is one close per five-minute slot (`chart_helper.after_hours_series`), and iOS
    spreads `count` points evenly from the bell to the tail's end, point j at (j + 1) / count
    of that run (`SparklineView.tailPoints`). So point j takes the close of the last slot
    that has ENDED by then: slot ⌊(j + 1)·n / count⌋ − 1. The last point is the last slot,
    the chip's own print. `_downsample` picks by index from the first point instead, which
    would draw each sampled close up to a slot early.
    """
    n = len(values)
    if n <= target:
        return values
    return [values[(j + 1) * n // target - 1] for j in range(target)]


def _after_hours_tail(
    tail: Any, sparkline: List[float]
) -> Tuple[List[float], Optional[float], Optional[float]]:
    """``(closes, regular_share, span_to)`` for one row's gray after-hours tail, or
    ``([], None, None)``.

    ``tail`` is `chart_helper.after_hours_series` output, carried on the row's extended
    print. All three or none: a tail only makes sense hung off a drawn session line (≥ 2
    points), on an axis where the session ends before the tail does
    (0 < regular_share < span_to <= 1). Every close is re-checked finite and positive —
    Starlette renders with allow_nan=False, so one NaN would 500 the whole feed. A bad one
    takes the price before it (the first good one when it leads) instead of being dropped:
    each close is a clock slot, and dropping one would pull every later point a slot early.
    Rounded at least as finely as the session line, so the two share one y-scale on iOS
    without the tail snapping to coarser steps.
    """
    none: Tuple[List[float], Optional[float], Optional[float]] = ([], None, None)
    if not isinstance(tail, dict) or len(sparkline) < 2:
        return none
    share = _finite_or_none(tail.get("regular_share"))
    span_to = _finite_or_none(tail.get("span_to"))
    raw = tail.get("closes")
    if share is None or span_to is None or not isinstance(raw, list):
        return none
    if not (0.0 < share < span_to <= 1.0):
        return none
    checked = [c if c is not None and c > 0 else None for c in (_finite_or_none(v) for v in raw)]
    first_good = next((c for c in checked if c is not None), None)
    if first_good is None:
        return none
    closes: List[float] = []
    carried = first_good
    for c in checked:
        if c is not None:
            carried = c
        closes.append(carried)
    sampled = _sample_on_clock(closes, _AFTER_HOURS_SPARK_POINTS)
    digits = max(sparkline_precision(sampled), sparkline_precision(sparkline))
    return [round(c, digits) for c in sampled], round(share, 4), round(span_to, 4)


async def get_extended_prints(
    fmp: FMPClient,
    tickers: List[str],
    asset_types: Optional[Dict[str, str]] = None,
    *,
    now: Optional[datetime] = None,
    budget: Optional[_FeedBudget] = None,
) -> Dict[str, Dict[str, Any]]:
    """The newest pre-market / after-hours print per ticker: ``{ticker: {price, session}}``.

    Outside the regular session only. The row's own price comes from the screener /
    profile, which hold the regular-session price until the next bell (the screener
    still reports Friday's close at 07:00 Monday), so this is the one place an
    extended-hours price reaches the Assets tab — read from the licensed
    `extended=true` 5-minute bars (`chart_helper.fetch_extended_bars`).

    During the regular session this returns ``{}`` WITHOUT an FMP call: the live
    price already is the latest trade. Overnight and at weekends the last
    after-hours print stays until pre-market starts at 04:00 ET (owner decision
    2026-10-30), held for `EXTENDED_PRINT_CLOSED_TTL`.

    ``asset_types`` maps ticker → the STORED ``asset_type`` column, a hint only, as
    in `_get_all_sparklines`. A row that cannot have a print (`_has_extended_session`)
    costs no call. A failed read logs and costs that row its print, nothing more,
    and is not cached, so the next build retries it. ``now`` is injectable for tests;
    the feed build passes none.

    While `OVERNIGHT_SESSION_ENABLED` is on the same one read also covers the night session
    (21:00-04:00 ET): an ``"overnight"`` price sits beside the two keys while it is the
    newest trade, alone when nothing traded after the bell, refreshed every 5 minutes.

    Module-level (not a method) so Home's Market Pulse (`home_dashboard_service`) reads the
    SAME cache with its own client: one FMP read per (ticker, session) serves both.

    ``budget`` (the Assets feed build only; Home passes none and is unchanged): a print past
    its TTL is re-read through one shared read per (ticker, session tag), waited for at most
    until the deadline. What that read answers is the row's chip — a FAILED read costs the
    row its chip, as without a budget. Only a read still running at the deadline lets the
    row keep the print it is refreshing: the same session tag, at most
    `_EXTENDED_STALE_EXTRA_SECONDS` past its TTL, and the answer is then `complete: false`.
    With nothing to keep, the row goes out without a chip while the read finishes.
    """
    asset_types = asset_types or {}
    if now is None:
        now = datetime.now(ET)
    phase = session_phase(now)
    if phase == SESSION_REGULAR:
        return {}
    tag, ttl = session_cache_tag(now)
    night_on = settings.OVERNIGHT_SESSION_ENABLED
    gate = asyncio.Semaphore(_PER_TICKER_FANOUT_CONCURRENCY)

    async def _fetch_one(ticker: str) -> Tuple[str, Optional[Dict[str, Any]]]:
        if not _has_extended_session(ticker, asset_types.get(ticker)):
            return ticker, None
        hit, held = _extended_cache_get(ticker, tag, ttl)
        if hit:
            return ticker, held
        if budget is not None:
            return await _within_budget(ticker, budget)
        async with gate:
            return await _read(ticker)

    async def _within_budget(
        ticker: str, budget: _FeedBudget
    ) -> Tuple[str, Optional[Dict[str, Any]]]:
        # Read BEFORE the refresh can replace it: the print this row may keep.
        entry = _extended_cache.get(ticker)
        keep: Optional[Tuple[Optional[Dict[str, Any]]]] = None
        if (
            entry is not None and entry[1] == tag
            and _time.monotonic() - entry[0] <= ttl + _EXTENDED_STALE_EXTRA_SECONDS
        ):
            keep = (entry[2],)
        state, got = await _refresh_within_budget(
            _EXTENDED_READS, f"{ticker}|{tag}", lambda: _read(ticker), budget,
        )
        if state == _READ_DONE:
            # The read's own answer — `(ticker, None)` when it FAILED (logged by `_read`):
            # a price chip is never kept past a refresh that could not confirm it.
            return got
        if state == _READ_FAILED:
            return ticker, None
        if keep is not None:
            budget.mark_behind("extended_prints", ticker)
            return ticker, keep[0]
        budget.mark_cut("extended_prints", ticker)
        return ticker, None

    async def _read(ticker: str) -> Tuple[str, Optional[Dict[str, Any]]]:
        # The print this read was sent to confirm. A FAILED read withdraws it, so no later
        # answer keeps it while the next read is still running — a price nobody could
        # confirm (review 2026-12-21). Only that very entry, and only while it is stale: a
        # fresh one (written by another reader while this one waited for the gate) stays.
        before = _extended_cache.get(ticker)
        try:
            if night_on:
                trade_date = latest_night_trade_date(now)
                bars, night = split_night_bars(
                    await fetch_all_session_bars(fmp, ticker, now=now),
                    trade_date, since=last_regular_session(now),
                )
            else:
                bars = await fetch_extended_bars(fmp, ticker, now=now)
        except Exception as exc:
            logger.warning(
                "Extended-hours print for %s failed: %s: %s",
                ticker, type(exc).__name__, exc,
            )
            if (before is not None and _extended_cache.get(ticker) is before
                    and (before[1] != tag or _time.monotonic() - before[0] > ttl)):
                _extended_cache.pop(ticker, None)
            return ticker, None
        found = latest_extended_print(bars)
        # The same bars also hold the session's after-hours trading: the Holdings
        # sparkline's gray tail (`chart_helper.after_hours_series`), at no extra call.
        # Cached WITH the print, so the two always describe the same read.
        tail = after_hours_series(bars) if found is not None else None
        if tail is not None:
            found = {**found, "after_hours": tail}
        if night_on:
            overnight = latest_overnight_print(bars, night, trade_date)
            if overnight is not None:
                found = {**(found or {}), "overnight": overnight["price"]}
        _extended_cache_set(ticker, tag, found)
        return ticker, found

    results = await asyncio.gather(*[_fetch_one(t) for t in tickers])
    return {t: found for t, found in results if found}


def extended_fields(
    ext: Optional[Dict[str, Any]], price: Optional[float], sparkline: List[float]
) -> Dict[str, Any]:
    """The six ``extended_*`` wire fields for one row, from its `get_extended_prints` entry.

    Shared by the Assets rows and Home's Market Pulse tiles, so the two can never state a
    different move for the same print. The move is measured from ``price`` — the
    regular-session price on screen (the screener holds the close until the next bell) —
    so the chip and the number beside it agree. Print, move and session: all three or none
    (a print with nothing to measure it from has no move to show). The gray after-hours
    tail (`_after_hours_tail`) only beside a chip. Never raises; every value is finite.
    """
    ext = ext if isinstance(ext, dict) else {}
    ext_price = _finite_or_none(ext.get("price"))
    price_f = _finite_or_none(price)
    session = ext.get("session")
    ext_change: Optional[float] = None
    if (
        ext_price is not None and ext_price > 0
        and price_f is not None and price_f > 0
        and session in ("pre_market", "after_hours")
    ):
        ext_change = _finite_or_none((ext_price - price_f) / price_f * 100.0)
    if ext_change is None:
        return {
            "extended_price": None,
            "extended_change_percent": None,
            "extended_session": None,
            "extended_sparkline": [],
            "extended_regular_share": None,
            "extended_span_to": None,
        }
    tail_closes, tail_share, tail_to = _after_hours_tail(ext.get("after_hours"), sparkline)
    return {
        "extended_price": round(ext_price, 2),
        # `+ 0.0`: the same signed-zero guard as `change_percent`.
        "extended_change_percent": round(ext_change, 2) + 0.0,
        "extended_session": session,
        "extended_sparkline": tail_closes,
        "extended_regular_share": tail_share,
        "extended_span_to": tail_to,
    }


def overnight_fields(
    ext: Optional[Dict[str, Any]], price: Optional[float]
) -> Dict[str, Any]:
    """The two ``overnight_*`` wire fields for one row, from its `get_extended_prints`
    entry: the night print and its move from ``price``, the regular close on screen. Both
    or neither. Beside `extended_fields`, never instead of it: the after-hours fields stay
    set at night, so an older client keeps its after-hours chip. Never raises."""
    night_price = _finite_or_none(ext.get("overnight")) if isinstance(ext, dict) else None
    price_f = _finite_or_none(price)
    change: Optional[float] = None
    if night_price is not None and night_price > 0 and price_f is not None and price_f > 0:
        change = _finite_or_none((night_price - price_f) / price_f * 100.0)
    if change is None:
        return {"overnight_price": None, "overnight_change_percent": None}
    return {
        "overnight_price": round(night_price, 2),
        "overnight_change_percent": round(change, 2) + 0.0,
    }


# ── Market-wide earnings calendar (process-wide, Tier 1 only) ─────────
#
# `_get_earnings_alerts` used to download the WHOLE market's 15-day `earnings-calendar`
# on every feed build — every cold open and every 30 s poll of every user — to keep the
# handful of rows on that user's watchlist. The window is the same for everyone, so the
# answer is memoised and shared by every build.
#
# ONE CALL PER ET DAY, never one 15-day request (2026-10-22, Sentry PYTHON-FASTAPI-4S):
# FMP cuts an `earnings-calendar` answer at 4,000 rows and keeps the NEWEST dates. In
# season the single request for 10-23..11-06 came back holding only Nov 4–6, so every
# watchlist alert for the next twelve days — today's and tomorrow's first — was missing.
# `fetch_calendar_days` is the shape every other calendar reader uses (the earnings
# window, Earnings Shockers, the marketing adapter): all-or-nothing, rows kept only under
# their own date, and a single day at the cap reported at ERROR. ET, not the server's
# UTC clock: from 20:00 ET the UTC date is already tomorrow.
#
# TWO SPEEDS (owner decision 2026-10-22): today and tomorrow are refetched after
# `EARNINGS_CALENDAR_TTL` (30 min), the 13 days after them after
# `EARNINGS_CALENDAR_FAR_TTL` (6 h) — a date that far out rarely moves within hours. That
# is ~2 calls a round and ~150 a day, not the 720 a 15-call round every 30 min would cost.
# A day's TTL follows its distance from today at READ time, so at the ET day roll the old
# day 2 becomes "tomorrow" and is refetched on the near schedule. One reader can ask for less
# old: the live sheet, before it says a report is listed nowhere (`later_days_since`).
#
# Tier 1 only, by design: the window moves daily and the rows are a pure function of the
# upstream, so a Supabase tier would only add a round trip to this memo.
#
# * ONE memo, for ONE client object, holding only the window's days (≤ 15), so the memory
#   is bounded. Keying on the client keeps a test's fake from being served another fake's
#   rows, and the memo holds the client strongly, so an `is` check can never match a
#   recycled object.
# * An empty DAY is stored (weekends are empty); an empty WINDOW is not (a cached empty
#   reads exactly like "nobody reports this fortnight" — the FMP deep-check lesson), nor
#   is a failure or a non-list answer.
# * A failed or empty round serves the days already held, however old (a calendar row is
#   a scheduled date, still true hours later), and the next round waits
#   `_EARNINGS_CALENDAR_FAILURE_RETRY_SECONDS`, so an FMP outage costs one round per wait,
#   not one per feed build of every user. What it serves says so (`_HeldAfterFailure`): a
#   held row is still true, but a row NOT held proves nothing.
# * `_earnings_calendar_inflight` dedups concurrent misses. A joiner is shielded, and a
#   joiner whose leader was CANCELLED (a client disconnect) takes over the download
#   rather than serving its own user a feed with no earnings alerts. One whose leader
#   stored fewer days than it needs (the live tick's `near_only` round) pays for the rest.
# * Coherent only within one process — the deploy runs exactly one uvicorn worker
#   (`tests/test_deploy_command_parity.py`).
# * The live loop reads this memo on a tick that starts exactly on its minute, and a round
#   stamps itself when it returns, so a TTL or a wait comes to its end a few seconds early
#   (`_DUE_SLACK_SECONDS`). An exact compare falls a moment short on that tick and costs a
#   minute: with nobody opening the app, "30 min" would be 31.
EARNINGS_CALENDAR_TTL = 1800
EARNINGS_CALENDAR_FAR_TTL = 6 * 3600
# Days 0 and 1 (today, tomorrow) are "near".
_EARNINGS_NEAR_DAYS = 2
# The window: today (ET) and the next 14 days.
_EARNINGS_ALERT_DAYS_AHEAD = 14
# Overall deadline for one round, INSIDE the leader: a `wait_for` around the leader itself
# would hand every joiner a cancellation. The client retries each call internally, so a
# slow upstream could otherwise hold the feed build for minutes.
_EARNINGS_CALENDAR_DEADLINE_SECONDS = 20.0
_EARNINGS_CALENDAR_FAILURE_RETRY_SECONDS = 120
# (client, {ET day: (monotonic stored-at, that day's rows)}) or None.
_earnings_calendar_memo: Optional[
    Tuple[Any, Dict[date, Tuple[float, List[Dict[str, Any]]]]]
] = None
# (id(client), first ET day) -> the leader's future. `id()` is safe here: the leader's
# frame holds the client until its `finally` has removed the entry.
_earnings_calendar_inflight: Dict[Tuple[int, date], asyncio.Future] = {}
# (client, monotonic time the next round may start) after a failed or empty round.
_earnings_calendar_retry_after: Optional[Tuple[Any, float]] = None


class _HeldAfterFailure(list):
    """The rows a failed or empty round served, which is all the days held, or none. They read
    as any list, but `fetch_failed`, as on `integrations.fmp.EmptyAfterFailure`, tells a reader
    about to say a report is listed nowhere that this answer cannot know that. The earnings
    cards of a feed carry it too (`TrackingFeedResponse.upcoming_known`)."""

    fetch_failed = True


def reset_earnings_calendar_cache() -> None:
    """Drop the memoised calendar, the in-flight map and the retry wait (tests)."""
    global _earnings_calendar_memo, _earnings_calendar_retry_after
    _earnings_calendar_memo = None
    _earnings_calendar_inflight.clear()
    _earnings_calendar_retry_after = None


def _et_today() -> date:
    """Today's ET calendar date. A function so tests can move the day."""
    return datetime.now(ET).date()


def _earnings_alert_days(today: date) -> List[date]:
    """``today`` and the next 14 ET days, oldest first."""
    return [today + timedelta(days=i) for i in range(_EARNINGS_ALERT_DAYS_AHEAD + 1)]


def _earnings_day_ttl(day: date, today: date) -> int:
    """30 min for today and tomorrow, 6 h for the days after."""
    if (day - today).days < _EARNINGS_NEAR_DAYS:
        return EARNINGS_CALENDAR_TTL
    return EARNINGS_CALENDAR_FAR_TTL


def _held_earnings_days(fmp: Any) -> Dict[date, Tuple[float, List[Dict[str, Any]]]]:
    """The days memoised for this client (any age), or an empty dict."""
    memo = _earnings_calendar_memo
    if memo is None or memo[0] is not fmp:
        return {}
    return memo[1]


def earnings_day_stored_at(fmp: Any, day: date) -> Optional[float]:
    """When ``day``'s rows were stored for this client, or None when that day is not held.

    Monotonic, the clock of the live service's own fetch. This is the rows' own age however
    they were served: a failed or empty round stores nothing, so held rows keep their stamp.
    Read it with no await between it and the rows in hand (`_cached_earnings_calendar`, or
    `_held_earnings_window` when the live tick folds without paying for a round), so it
    belongs to those rows.
    """
    entry = _held_earnings_days(fmp).get(day)
    return entry[0] if entry is not None else None


def _earnings_day_unread(fmp: Any, day: date, today: date) -> bool:
    """Has no answer told this memo about ``day``, today or later? A day not held has had none:
    a failed round, a cold window that came back empty, or the day a rollover could not add.
    A blank today on a trading day is stored like any blank day, and the memo cannot tell it
    from a blip, but a whole market reporting nothing on a trading day is no answer. Only today:
    FMP can honestly list nothing on a trading day a week out, and on those the day stands."""
    entry = _held_earnings_days(fmp).get(day)
    if entry is None:
        return True
    return day == today and not entry[1] and is_trading_day(day)


def _earnings_days_due(
    fmp: Any, days: List[date], today: date, later_days_since: Optional[float] = None
) -> List[date]:
    """The window's days that are missing or older than their TTL, oldest first, and the days
    after today stored before ``later_days_since`` (`_cached_earnings_calendar`)."""
    held = _held_earnings_days(fmp)
    now = _time.monotonic()
    return [
        d for d in days
        if d not in held
        or now - held[d][0] >= _earnings_day_ttl(d, today) - _DUE_SLACK_SECONDS
        or (later_days_since is not None and d > today and held[d][0] < later_days_since)
    ]


def _held_earnings_window(
    fmp: Any, days: List[date]
) -> Tuple[List[Dict[str, Any]], List[date]]:
    """``(rows of every held day, oldest first; the days not held at all)``."""
    held = _held_earnings_days(fmp)
    rows: List[Dict[str, Any]] = []
    missing: List[date] = []
    for d in days:
        entry = held.get(d)
        if entry is None:
            missing.append(d)
        else:
            rows.extend(entry[1])
    return rows, missing


def _near_only_due(
    fmp: Any, days: List[date], today: date, due: List[date]
) -> List[date]:
    """What a ``near_only`` round pays for out of the window's ``due`` days: today and tomorrow
    alone, while a day it leaves as held lists a row. Otherwise every due day.

    The round answers every held day of the window, and an answer with no row is the empty
    window this memo never stores. A blank today and tomorrow (a weekend, a market holiday)
    with no other held day listing anyone would be that answer: the live tick would pay for it
    again after every wait, all day, and a feed build inside a wait would serve no earnings
    alert. So that round pays for every due day instead, as a feed build does: the whole window
    after a restart, and again once the days it last read whole have rolled past."""
    near = [d for d in due if (d - today).days < _EARNINGS_NEAR_DAYS]
    kept, _ = _held_earnings_window(fmp, [d for d in days if d not in near])
    return near if kept else due


def _serve_held_earnings(
    fmp: Any, days: List[date], span: str, why: str, level: int
) -> Optional[List[Dict[str, Any]]]:
    """The held days of this window after a failed round (`_HeldAfterFailure`), or None when
    none is held.

    A day that was never fetched is left out: its alerts are missing, never wrong."""
    rows, missing = _held_earnings_window(fmp, days)
    if len(missing) == len(days):
        return None
    logger.log(
        level,
        "[Tracking] earnings calendar %s: %s — serving the held days (%d rows, %d of %d "
        "days%s)",
        span, why, len(rows), len(days) - len(missing), len(days),
        f"; not held: {', '.join(d.isoformat() for d in missing)}" if missing else "",
    )
    return _HeldAfterFailure(rows)


async def _fetch_earnings_days(
    fmp: Any, days: List[date]
) -> Dict[date, List[Dict[str, Any]]]:
    """One `earnings-calendar` call per day. Raises if any day fails
    (`fetch_calendar_days` is all-or-nothing)."""

    async def _one_day(*, from_date: str, to_date: str) -> Any:
        rows = await fmp.get_earnings_calendar(from_date=from_date, to_date=to_date)
        if getattr(rows, "fetch_failed", False):
            # An `EmptyAfterFailure` is an outage, not a day on which nobody reports.
            raise FMPUnavailableException(
                f"earnings calendar for {from_date} came back empty after a failed "
                f"fetch: {getattr(rows, 'reason', '')}"
            )
        return rows

    return await fetch_calendar_days(_one_day, days)


async def _cached_earnings_calendar(
    fmp: Any, today: date, *, later_days_since: Optional[float] = None,
    near_only: bool = False,
) -> List[Dict[str, Any]]:
    """The market-wide calendar for ``today`` .. ``today + 14`` (ET), oldest day first:
    memo → join → fetch the days that are due.

    A failed or empty round serves the days already held, flagged `fetch_failed`; with none
    held, a failure raises and the caller degrades to no alerts. The rows are SHARED with
    every other caller — read them, never mutate them.

    ``later_days_since`` (a moment on this memo's clock) also makes due the days after today
    stored before it: for a reader about to say a report is listed nowhere, which must not
    rest on a day held for hours.

    ``near_only`` pays for today and tomorrow alone (`_EARNINGS_NEAR_DAYS`) and leaves the later
    days as they are held, while the answer is still every held day of the window: the live
    tick's round, which reads today and holds tomorrow for the night
    (`earnings_live_service.earnings_live_tick`). While no day it leaves as held lists anyone,
    after a restart for one, it pays for every due day instead (`_near_only_due`). A feed build
    keeps the later days fresh when someone looks.

    A reader that joins a round in flight takes its answer only when it failed or came back
    empty. A round that stored its days may have paid for fewer than this reader's own (a
    ``near_only`` one, or one older than ``later_days_since``), so the joiner works out its due
    days again and is served from memory, or pays for the rest itself.
    """
    global _earnings_calendar_memo, _earnings_calendar_retry_after
    days = _earnings_alert_days(today)
    span = f"{days[0].isoformat()}..{days[-1].isoformat()}"
    key = (id(fmp), today)
    while True:
        due = _earnings_days_due(fmp, days, today, later_days_since)
        if near_only:
            due = _near_only_due(fmp, days, today, due)
        if not due:
            rows, _ = _held_earnings_window(fmp, days)
            logger.debug(
                "[Tracking] earnings calendar %s served from memory (%d rows)",
                span, len(rows),
            )
            return rows
        inflight = _earnings_calendar_inflight.get(key)
        if inflight is None:
            break
        try:
            # `shield`: a joiner that is itself cancelled must not cancel the download
            # every other caller is waiting on.
            joined = await asyncio.shield(inflight)
        except _InflightLeaderCancelled:
            # The leader's request went away mid-download. Take over instead of serving
            # this user a feed with no earnings alerts for someone else's disconnect.
            # The leader's `finally` has already removed its entry; dropping it here too
            # (identity-checked) guarantees this loop makes progress regardless.
            if _earnings_calendar_inflight.get(key) is inflight:
                _earnings_calendar_inflight.pop(key, None)
            logger.info(
                "[Tracking] earnings calendar %s: leader cancelled — a joiner takes "
                "over the download", span,
            )
            continue
        if getattr(joined, "fetch_failed", False):
            # The round failed or came back empty: this reader hears the same, and the
            # wait that round set holds for it too.
            return joined
        # The round stored its days, which need not be all of this reader's: work them out
        # again (the docstring).

    retry = _earnings_calendar_retry_after
    if retry is not None and retry[0] is fmp:
        wait = retry[1] - _time.monotonic()
        if wait > _DUE_SLACK_SECONDS:
            why = f"the last round failed; the next round in {wait:.0f} s"
            held_rows = _serve_held_earnings(fmp, days, span, why, logging.INFO)
            if held_rows is None:
                raise FMPUnavailableException(
                    f"[Tracking] earnings calendar {span}: {why}, and no day of this "
                    f"window is held"
                )
            return held_rows

    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()
    _earnings_calendar_inflight[key] = fut
    started = _time.monotonic()
    try:
        try:
            fetched = await asyncio.wait_for(
                _fetch_earnings_days(fmp, due),
                timeout=_EARNINGS_CALENDAR_DEADLINE_SECONDS,
            )
        except asyncio.TimeoutError as exc:
            raise FMPUnavailableException(
                f"[Tracking] earnings calendar {span}: {len(due)} day calls not done "
                f"within {_EARNINGS_CALENDAR_DEADLINE_SECONDS:.0f} s"
            ) from exc
        elapsed_ms = (_time.monotonic() - started) * 1000.0
        stored_at = _time.monotonic()
        window = set(days)
        # Only this window's days survive, so the memo never holds more than 15.
        held = {
            d: entry for d, entry in _held_earnings_days(fmp).items() if d in window
        }
        for d in due:
            held[d] = (stored_at, fetched.get(d, []))
        rows = [row for d in days for row in held.get(d, (0.0, []))[1]]
        if rows:
            _earnings_calendar_memo = (fmp, held)
            _earnings_calendar_retry_after = None
            logger.info(
                "[Tracking] earnings calendar %s: fetched %d of %d days in %.0f ms "
                "(%d rows in the window) — today and tomorrow memoised for %d s, later "
                "days for %d s",
                span, len(due), len(days), elapsed_ms, len(rows),
                EARNINGS_CALENDAR_TTL, EARNINGS_CALENDAR_FAR_TTL,
            )
        else:
            _earnings_calendar_retry_after = (
                fmp, _time.monotonic() + _EARNINGS_CALENDAR_FAILURE_RETRY_SECONDS
            )
            logger.warning(
                "[Tracking] earnings calendar %s returned NO rows (%d day calls) in "
                "%.0f ms — NOT memoised (an empty window cannot be told apart from a "
                "degraded one); the next round in %d s",
                span, len(due), elapsed_ms, _EARNINGS_CALENDAR_FAILURE_RETRY_SECONDS,
            )
            # The days held from an earlier round, as every build inside the wait gets.
            held_rows = _serve_held_earnings(
                fmp, days, span, "this round returned no rows", logging.WARNING
            )
            rows = _HeldAfterFailure() if held_rows is None else held_rows
        if not fut.done():
            fut.set_result(rows)
        return rows
    except asyncio.CancelledError:
        # BaseException — it skips the arms below. Hand joiners an exception they recover
        # from (they take over), or they would hang for the life of the process.
        if not fut.done():
            fut.set_exception(
                _InflightLeaderCancelled("earnings calendar leader cancelled")
            )
            fut.exception()  # mark retrieved: with no joiner nobody ever reads it
        raise
    except Exception as e:
        _earnings_calendar_retry_after = (
            fmp, _time.monotonic() + _EARNINGS_CALENDAR_FAILURE_RETRY_SECONDS
        )
        why = (
            f"this round failed ({type(e).__name__}: {e}); the next round in "
            f"{_EARNINGS_CALENDAR_FAILURE_RETRY_SECONDS} s"
        )
        held_rows = _serve_held_earnings(fmp, days, span, why, logging.WARNING)
        if held_rows is None:
            logger.warning(
                "[Tracking] earnings calendar %s: %s — no day of this window is held, "
                "so no earnings alerts until then", span, why,
            )
            if not fut.done():
                fut.set_exception(e)
                # Mark retrieved (see `get_tracking_feed`): the leader re-raises `e`
                # itself, and with no joiner the stored copy would be logged as never
                # retrieved.
                fut.exception()
            raise
        if not fut.done():
            fut.set_result(held_rows)
        return held_rows
    except BaseException as e:
        if not fut.done():
            fut.set_exception(e)
            fut.exception()
        raise
    finally:
        if _earnings_calendar_inflight.get(key) is fut:
            _earnings_calendar_inflight.pop(key, None)


def _recent_earnings_alert(snap: LiveSnapshot) -> AlertResponse:
    """One earnings card from before today, in the same shape `_get_earnings_alerts` builds."""
    month = snap.day.strftime("%b").upper()
    return AlertResponse(
        type="earnings",
        ticker=snap.symbol,
        company_name=snap.company_name or snap.symbol,
        title="Earnings Alert",
        description=f"{snap.symbol} reported earnings on {month} {snap.day.day}.",
        day=snap.day.day,
        month=month,
        eps_estimate=snap.eps.estimate,
        revenue_estimate=snap.revenue.estimate,
        **card_fields(snap, snap.day),
    )


# ── Service ─────────────────────────────────────────────────────────


class _Rows:
    """A `.data`-shaped wrapper so a paged read fits the retry helper's result contract."""

    __slots__ = ("data",)

    def __init__(self, data):
        self.data = data


#: "Insider Bought / Sold" and "Analyst Ratings": how far back the cards look, and the words that
#: say so. Two weeks, because a Form 4 comes days after its trade; the cards used to say "this
#: week" over a sale almost two weeks old (app check 2026-12-27).
_ROLLUP_WINDOW_DAYS = 14
_ROLLUP_WINDOW_LABEL = f"in the last {_ROLLUP_WINDOW_DAYS} days"
#: The insider cards count ONE trade per company, so their figure is not all that insiders traded.
#: Said in the window's words, because the app writes the card's sentence itself around them.
_INSIDER_WINDOW_LABEL = f"{_ROLLUP_WINDOW_LABEL} (largest trade per company)"
#: "Whales Bought / Sold": only the filing is new. The trades in it are weeks (Congress) or
#: months (13F) older, so no span of days would be true of them.
WHALE_WINDOW_LABEL = "in recent filings"
#: "Whales Bought / Sold": rows stored inside this window …
_WHALE_NEWS_DAYS = 7
#: … read from further back, so a row FMP re-dated and stored again can be recognised as the
#: one already announced.
_WHALE_TWIN_READ_DAYS = 21


def _whale_rows_in_the_news(
    rows: List[Dict[str, Any]], *, now: datetime, thirteen_f_floor: str
) -> List[Dict[str, Any]]:
    """The stored trades whose FILING is news this week. ``created_at`` says when a row was stored,
    which is not when the trade was disclosed, so each way the two part is filtered here:

    * a re-dated copy of a trade already stored in the SAME filing (`collapse_redated_twins`).
      Copies in a filing of their own are the writer's to remove (`plan_congress_sync`): only
      it sees both filings whole, and two real ones a day apart can share a trade;
    * a row added to a trade group stored days earlier: a repair, not a filing;
    * a politician's trade disclosed more than ``ALERT_MAX_AGE_DAYS`` ago: a history
      backfill or a first hydration. Judged on the DISCLOSURE date only; the trade's own
      date lags it by up to 45 days. Blank → kept;
    * a 13F row from before ``thirteen_f_floor``: a newly added whale's first hydration
      stores months-old filings with ``created_at`` = now. ⚠️ A 13F row's ``date`` is the
      QUARTER END the filing describes, never the filing date; a 7-day window on it once
      dropped every 13F row there was. Blank → kept.
    """
    newest = now - timedelta(days=_WHALE_NEWS_DAYS)
    disclosure_floor = now.date() - timedelta(days=ALERT_MAX_AGE_DAYS)
    out: List[Dict[str, Any]] = []
    for row in collapse_redated_twins(rows, within_group=True):
        stored = _aware_utc(row.get("created_at"))
        if stored is not None and stored < newest:
            continue
        if is_late_backfill_row(row):
            continue
        if row.get("amount_range"):
            disclosed = iso_day(row.get("disclosure_date"))
            if disclosed is not None and disclosed < disclosure_floor:
                continue
        else:
            trade_date = str(row.get("date") or "")[:10]
            if trade_date and trade_date < thirteen_f_floor:
                continue
        out.append(row)
    return out


def _aware_utc(value: Any) -> Optional[datetime]:
    """A stored timestamp as aware UTC, or None when it is missing or unreadable."""
    try:
        stamp = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=timezone.utc)


def _thirteen_f_floor(today: date) -> str:
    """First day of the calendar quarter BEFORE the one `today` falls in (ISO).

    A 13F row's `date` is the QUARTER END its filing describes, and a filing made
    during quarter Q describes Q-1 at the newest (SEC Rule 13f-1: due 45 days after
    the quarter ends). A row dated on/after Q-1's first day belongs to the latest
    filed quarter; anything older is a previous quarter, which only a first
    hydration writes. The first DAY rather than Q-1's end, because the hydrators'
    fallback date is `{year}-{q*3:02d}-30` (03-30 / 12-30 for Q1 / Q4).

    Mirrors `smart_money_sender._thirteen_f_floor` so the push and this card agree on
    which 13F rows are new; `tests/test_whale_13f_quarter_floor.py` pins the pair.
    """
    q0 = (today.month - 1) // 3
    year, prev = (today.year, q0 - 1) if q0 else (today.year - 1, 3)
    return date(year, prev * 3 + 1, 1).isoformat()


# One name per feed-gather member, in gather order (`_build_tracking_feed`): the error log
# and the time budget's `cut` set name a section by it.
_SECTION_NAMES: Tuple[str, ...] = (
    "batch_quotes",
    "sparklines",
    "earnings_alerts",
    "whale_trade_alerts",
    "analyst_rating_alerts",
    "insider_transaction_alerts",
    # results[6]: its value is ignored (it heals the watchlist dicts in place);
    # the name is what keeps a raise from turning into an IndexError in the log loop.
    "sector_backfill",
    # results[7]: a raise only costs the rows their extended-hours print.
    "extended_prints",
    # results[8]: a raise only costs the previous day's earnings cards.
    "recent_earnings_alerts",
)

# The sections a time-budgeted build may leave out at its deadline: each one's run, left
# going in the background, fills something the NEXT build reads (a per-ticker cache, the
# shared earnings calendar, the stored sectors), so the app's re-ask gets it. Any other
# section (the quotes; the analyst cards, which keep no cache) is waited for in full, as
# before — cutting it would lose its work and start it from scratch on every re-ask.
_CUTTABLE_SECTIONS: frozenset = frozenset({
    "sparklines",
    "earnings_alerts",
    "whale_trade_alerts",
    "insider_transaction_alerts",
    "sector_backfill",
    "extended_prints",
    "recent_earnings_alerts",
})


class TrackingService:
    """Builds the enriched tracking feed from Supabase watchlist + FMP data."""

    def __init__(self) -> None:
        self.fmp: FMPClient = get_fmp_client()

    async def get_tracking_feed(self, user_id: str) -> TrackingFeedResponse:
        """Return complete tracking feed for the Assets tab.

        Cache → in-flight join → build. The join is what stops two clients on one account
        (or two requests inside the 30 s TTL from one) from each running the full
        per-ticker fan-out; see `_feed_inflight`.

        A build that started before a watchlist write lists what the user no longer has. It
        is not joined, and its own caller gets a current list too: an app that sent the write
        while its load was running asks only once (2026-12-24).
        """
        began = _feed_request_began.set(_time.monotonic())
        try:
            return await self._current_tracking_feed(user_id)
        finally:
            _feed_request_began.reset(began)

    async def _current_tracking_feed(self, user_id: str) -> TrackingFeedResponse:
        """`get_tracking_feed`'s loop: the cached feed, the running build's, or its own."""
        inflight_key = _feed_inflight_key(user_id)
        built_once = False
        while True:
            cached = _feed_cache_get(user_id)
            if cached is not None:
                logger.debug("Tracking feed served from cache for user %s", user_id)
                return cached
            generation = _feed_generation.get(user_id, 0)
            leader = _feed_inflight.get(inflight_key)
            leader_generation = _feed_inflight_generation.get(inflight_key)
            if leader is None or (
                leader_generation is not None and leader_generation != generation
            ) or _outlasts_wait(inflight_key):
                # Nothing running, or a build a watchlist write already made useless: sitting
                # that one out first cost an older app its whole wait twice. The new build
                # takes over the entry; `_release_feed_inflight` is identity-checked.
                feed = await self._lead_feed_build(user_id, inflight_key, generation)
                if built_once or generation == _feed_generation.get(user_id, 0):
                    return feed
                # A write landed while it ran. Once more, and no further: a second write in a
                # row is answered by the request that follows it, as before.
                built_once = True
                continue
            try:
                # `shield`: a joiner that is itself cancelled must not cancel the shared
                # build out from under the leader and every other joiner.
                feed = await asyncio.shield(leader)
            except _InflightLeaderCancelled:
                # The leader's client went away mid-build. Take over rather than fail.
                continue
            if (
                leader_generation is not None
                and leader_generation != _feed_generation.get(user_id, 0)
            ):
                # A watchlist write landed while that build ran, so its result predates
                # it. The leader has not cached it (see `_feed_cache_set`) and has left
                # `_feed_inflight` by now; loop back and build a current one.
                continue
            wait_left = _longer_wait_left()
            if wait_left and not feed.complete:
                # That build's wait began before this request's, or was the short rest of one
                # (a rebuild after a write). An older app never asks again, so it uses what is
                # left of its own: the reads still running are shared, and each pass is shorter.
                logger.info(
                    "[Tracking] feed for user %s: joined a partial build with %.1fs of the "
                    "older-app wait left, building again", user_id, wait_left,
                )
                continue
            return feed

    async def _lead_feed_build(
        self, user_id: str, inflight_key: str, generation: int
    ) -> TrackingFeedResponse:
        """Run one build as the in-flight leader: joiners get its result, or its failure."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _feed_inflight[inflight_key] = future
        _feed_inflight_generation[inflight_key] = generation
        budget = _feed_budget_seconds()
        if budget > 0:
            _feed_inflight_ends[inflight_key] = _time.monotonic() + budget
        else:
            _feed_inflight_ends.pop(inflight_key, None)
        try:
            feed = await self._build_tracking_feed(user_id, generation=generation)
            if not future.done():
                future.set_result(feed)
            return feed
        except asyncio.CancelledError:
            # BaseException — it skips the handler below. Resolve the joiners with a
            # normal exception they can recover from (they re-loop and rebuild), or they
            # hang for the life of the process.
            if not future.done():
                future.set_exception(_InflightLeaderCancelled("tracking feed leader cancelled"))
                future.exception()  # mark retrieved — see the arm below
            raise
        except BaseException as e:
            if not future.done():
                future.set_exception(e)
                # Mark retrieved (ticker_data_cache.py idiom): the leader re-raises `e`
                # on its own frame, and in the COMMON case — one client, no concurrent
                # request inside the build window — no joiner ever awaits this future,
                # so it was garbage-collected unread and asyncio logged "Future exception
                # was never retrieved" at ERROR (a second Sentry event per failed build).
                # A joiner awaiting `asyncio.shield(future)` still receives the exception.
                future.exception()
            raise
        finally:
            _release_feed_inflight(inflight_key, future)

    async def _build_tracking_feed(
        self, user_id: str, *, generation: Optional[int] = None
    ) -> TrackingFeedResponse:
        """One uncached build of the feed. Only ever entered via `get_tracking_feed`.

        ``generation`` is the write generation the build started under; the cache write
        at the end is skipped when a watchlist write bumped it meanwhile.
        """

        # 1. Fetch user's watchlist from Supabase
        sb = get_supabase()

        def _read_watchlist():
            # PAGED past PostgREST's ~1,000-row clamp: a truncated read here dropped the
            # user's OLDEST tickers from the feed, and the client's `purgeTickers` then
            # removed them from every group. Paged on the unique id, ordered by
            # `added_at` in Python; wrapped so the retry helper's `.data` contract holds.
            rows = fetch_all_rows(
                lambda: sb.table("watchlist_items").select("*").eq("user_id", user_id),
                order_by="id",
                what=f"tracking feed watchlist user={user_id}",
            )
            rows.sort(key=lambda r: str(r.get("added_at") or ""), reverse=True)
            return _Rows(rows)

        try:
            # Idempotent (a pure read), so a Supabase gateway blip is RETRIED rather
            # than 503'd at the user. Supabase sits behind Cloudflare; a 520/525 edge
            # page made postgrest raise APIError('JSON could not be generated') and
            # this route was the only site where that reached a real person.
            # Via to_thread so the sync postgrest call stops blocking the event loop
            # on a hot request path (CLAUDE.md: never call Supabase synchronously
            # inside an async def).
            result = await retry_idempotent_async(
                _read_watchlist,
                what=f"watchlist read user={user_id}",
                logger=logger,
            )
            watchlist = result.data or []
        except Exception as exc:
            # NO LOGGING HERE — deliberately. This used to logger.exception AND the
            # endpoint re-logged with exc_info=True, so ONE datastore blip opened TWO
            # Sentry issues (`APIError` and `WatchlistUnavailableError`) that always
            # moved in lockstep. api/v1/endpoints/tracking.py is now the single
            # reporter: it is the layer that can tell a transient blip (WARNING) from
            # a genuine bug (ERROR + stack). `raise ... from exc` keeps the postgrest
            # APIError as __cause__, so the endpoint's exc_info still prints the
            # original traceback and the shared classifier can still read its .code.
            #
            # Still RAISES — never degrade a failed READ into an empty feed. The two
            # are indistinguishable on the wire, and the iOS Assets tab purges every
            # portfolio ticker missing from this feed, so a laundered read failure
            # permanently deletes the user's portfolios (tickers AND hand-entered
            # shares/market_value). The endpoint maps this to 503
            # WATCHLIST_UNAVAILABLE so the client can tell the two apart.
            raise WatchlistUnavailableError(
                f"watchlist read failed for user {user_id}: {type(exc).__name__}: {exc}"
            ) from exc

        if not watchlist:
            return TrackingFeedResponse()

        tickers = [item["ticker"] for item in watchlist]
        # Ticker → asset_type so the sparkline fetch can keep 24/7 assets (crypto,
        # continuously-quoted commodity futures) on their full intraday series
        # instead of clipping them to the US equity session. The stored column is
        # only a hint — it defaults to 'Stock' and `POST /api/v1/watchlist` (the
        # path the iOS add flow uses) never writes it — so `resolve_asset_class`
        # falls back to symbol detection. See services/asset_class.py.
        asset_types = {
            item["ticker"]: str(item.get("asset_type") or "").lower()
            for item in watchlist
            if item.get("ticker")
        }

        # 1b. Heal rows whose classification was never written.
        #
        # `sector`/`country` live on the watchlist row, but for most of this table's
        # life the only writers were `POST /tracking/holdings` and
        # `PortfolioInsightsService._enrich_missing` — and the latter only ever sees
        # tickers that already carry shares/market_value. A ticker added from the
        # watchlist star was therefore never classified by anything and reported
        # `"sector": null` forever. `POST /api/v1/watchlist` now persists it going
        # forward; this backfills the rows already stored NULL, so the fix does not
        # need a migration and does not wait for the user to re-add anything.
        #
        # Read from the SHARED `company_profile_cache` for the same reason
        # `widget_movers_service._industries` does: it is ticker-keyed, already warm,
        # and gives every user the same answer for the same stock.
        #
        # It runs INSIDE the gather below (its 7th member), not before it: awaited
        # serially it put one ~100 ms Supabase read in front of every build while any
        # equity/ETF row lacked a sector (common for ETFs). That is safe because
        #   * it only MUTATES `sector`/`country` on the watchlist dicts, which nothing in
        #     the gather reads — `tickers`, `asset_types` and `fanout` are computed above
        #     from `ticker`/`asset_type`, fields it never writes;
        #   * the merge (step 3) runs after the gather has finished, so it still serves
        #     the healed values on this request;
        #   * its write-back is still awaited inside it, so nothing is left detached;
        #   * a raise lands in `results[6]` and is logged as `sector_backfill` below —
        #     it never costs the feed (it also catches its own failures).

        # 2. Fetch data concurrently.
        #
        # Quotes, earnings and whale trades are ONE upstream read each whatever the list
        # size; sparklines and insider alerts are one FMP call PER TICKER, so those two
        # take the capped subset (`TRACKING_FEED_MAX_TICKERS`). Every row is still in the
        # feed either way — see `_fanout_tickers`.
        fanout = _fanout_tickers(tickers, user_id)
        budget_seconds = _feed_budget_seconds()
        budget: Optional[_FeedBudget] = None
        listing_task: Optional["asyncio.Task[Any]"] = None
        if budget_seconds > 0:
            # Set BEFORE the section coroutines become tasks: each task copies the context
            # at creation, which is how the budget reaches the sections (`_feed_budget`).
            budget = _FeedBudget(
                deadline=asyncio.get_running_loop().time() + budget_seconds,
            )
            budget_token = _feed_budget.set(budget)
        try:
            quotes_task = self._get_batch_quotes(tickers)
            sparklines_task = self._get_all_sparklines(fanout, asset_types)
            earnings_task = self._get_earnings_alerts(tickers)
            whale_task = self._get_whale_trade_alerts(tickers)
            analyst_task = self._get_analyst_rating_alerts(tickers)
            insider_task = self._get_insider_transaction_alerts(fanout, asset_types)
            backfill_task = self._backfill_classification(user_id, watchlist)
            # The pre-market / after-hours print, also one FMP call per ticker (outside the
            # regular session only), so it takes the capped subset like the sparklines.
            extended_task = self._get_extended_prints(fanout, asset_types)
            recent_earnings_task = self._get_recent_earnings_alerts(tickers)

            # ⚠️ Positions are load-bearing: results[0..5], [7] and [8] are unpacked by index below and
            # `section_names` is indexed by position. A new member goes LAST, with its name
            # appended to `section_names`.
            members = [
                quotes_task,
                sparklines_task,
                earnings_task,
                whale_task,
                analyst_task,
                insider_task,
                backfill_task,
                extended_task,
                recent_earnings_task,
            ]
            if budget is None:
                results = await asyncio.gather(*members, return_exceptions=True)
            else:
                results, listing_task = await self._gather_within_budget(
                    members, budget, user_id,
                )
        finally:
            if budget is not None:
                _feed_budget.reset(budget_token)

        quotes_map: Dict[str, Dict] = (
            results[0] if not isinstance(results[0], BaseException) else {}
        )
        sparklines_map: Dict[str, Tuple[List[float], float, float]] = (
            results[1] if not isinstance(results[1], BaseException) else {}
        )
        earnings_alerts: List[AlertResponse] = (
            results[2] if not isinstance(results[2], BaseException) else _HeldAfterFailure()
        )
        whale_alerts: List[AlertResponse] = (
            results[3] if not isinstance(results[3], BaseException) else []
        )
        analyst_alerts: List[AlertResponse] = (
            results[4] if not isinstance(results[4], BaseException) else []
        )
        insider_alerts: List[AlertResponse] = (
            results[5] if not isinstance(results[5], BaseException) else []
        )
        extended_map: Dict[str, Dict[str, Any]] = (
            results[7] if not isinstance(results[7], BaseException) else {}
        )
        recent_earnings_alerts: List[AlertResponse] = (
            results[8] if not isinstance(results[8], BaseException) else []
        )

        section_names = _SECTION_NAMES
        for idx, res in enumerate(results):
            if isinstance(res, BaseException):
                # exc_info=res: the gather result keeps its __traceback__, so the
                # section's own stack reaches the log (diagnosable with no repro).
                logger.error(
                    "[Tracking] %s failed for user %s: %s: %s",
                    section_names[idx], user_id, type(res).__name__, res,
                    exc_info=res,
                )

        if budget is not None:
            # A section left out at the deadline takes this user's last good answer (an
            # empty list would clear their alert cards for one poll); see `_alerts_with_memo`.
            kept = _alerts_with_memo(
                user_id,
                generation if generation is not None else _feed_generation.get(user_id, 0),
                budget,
                {
                    "earnings_alerts": earnings_alerts,
                    "whale_trade_alerts": whale_alerts,
                    "analyst_rating_alerts": analyst_alerts,
                    "insider_transaction_alerts": insider_alerts,
                    "recent_earnings_alerts": recent_earnings_alerts,
                },
                {section_names[i] for i, r in enumerate(results) if isinstance(r, BaseException)},
            )
            earnings_alerts = kept["earnings_alerts"]
            whale_alerts = kept["whale_trade_alerts"]
            analyst_alerts = kept["analyst_rating_alerts"]
            insider_alerts = kept["insider_transaction_alerts"]
            recent_earnings_alerts = kept["recent_earnings_alerts"]

        alerts: List[AlertResponse] = (
            earnings_alerts + whale_alerts + analyst_alerts + insider_alerts
        )

        # The "Delisted" label, from the quotes already in hand: zero I/O unless a quote
        # carries FMP's inactive flag AND the symbol did not trade in the latest session;
        # one shared bounded wait otherwise. Never raises. Keys are UPPERCASE. Under a time
        # budget it was started as soon as the quotes landed, beside the other sections.
        if listing_task is not None:
            listing_map = await listing_task
        else:
            listing_map = await get_delisted_many(quotes_map)

        # 3. Merge watchlist + quotes + sparklines into TrackedAssetResponse
        assets: List[TrackedAssetResponse] = []
        for item in watchlist:
            ticker = item.get("ticker", "")
            if not ticker:
                logger.warning("[Tracking] Skipping watchlist item with no ticker: %s", item)
                continue
            try:
                quote = quotes_map.get(ticker, {})
                # A missing entry (the whole sparkline gather failed) degrades to
                # no series at full span — the same thing the card drew before
                # spans existed, rather than a zero-width line.
                sparkline, spark_from, spark_to = sparklines_map.get(
                    ticker, ([], *FULL_SPAN)
                )

                # EVERY numeric goes through `_finite_or_none`. A bare float() is
                # the trap here: `float("nan")` is TRUTHY so a NaN survives the
                # `or` fallbacks below, `round(nan, 2)` doesn't raise so the
                # per-row `except` never fires, and Pydantic accepts it on the
                # REQUIRED `price`/`change_percent` fields. Starlette then renders
                # with allow_nan=False and 500s the WHOLE feed — one bad cell on
                # one ticker blanks the entire Assets tab, and the poisoned object
                # is already in `_feed_cache`, so it re-500s for the full TTL.
                # (Same guard commodity_service applies to this exact payload.)
                #
                # FMP spells this `changePercentage` for equities but
                # `changesPercentage` (plural) for crypto / indices /
                # commodities on the SAME /quote path — read both or those
                # non-stock rows always report a flat +0.00%. Mirrors the
                # defensive read in stock_overview_service / index_service.
                change_pct = _finite_or_none(quote.get("changePercentage"))
                if change_pct is None:
                    change_pct = _finite_or_none(quote.get("changesPercentage"))
                price_f = _finite_or_none(quote.get("price"))
                prev_close_f = _finite_or_none(quote.get("previousClose"))
                market_cap_f = _finite_or_none(quote.get("marketCap"))

                listing = listing_map.get(str(ticker).strip().upper())
                if quote and listing is not None and price_f is not None and change_pct is None:
                    # A CONFIRMED delisting has no day change by design: its price is the
                    # last close. Not a data problem, so not a per-build WARNING.
                    logger.debug(
                        "[Tracking] %s: delisted %s — last close %r, no day change by design",
                        ticker, listing.delisted_date, quote.get("price"),
                    )
                elif quote and (price_f is None or change_pct is None):
                    # Never silent: a quote that arrived but carried an unusable
                    # number is exactly the case that used to take the tab down.
                    logger.warning(
                        "[Tracking] %s: dropped non-finite/missing quote field(s) "
                        "(price=%r change=%r) — row degrades instead of 500ing the feed",
                        ticker, quote.get("price"), quote.get("changePercentage"),
                    )

                price_known = price_f is not None
                change_known = change_pct is not None
                price = price_f if price_f is not None else 0
                # `+ 0.0` collapses signed zero: round(-0.001, 2) is -0.0, and on
                # iOS `-0.0 >= 0` is true, so the row would show a green up-arrow
                # while formatting the value as "-0.00". Same normalization the
                # movers scanner applies for the same reason.
                change_pct = (change_pct if change_pct is not None else 0.0) + 0.0

                # The pre-market / after-hours print, measured from THIS row's price: the
                # regular-session price on screen (the screener holds the close until the
                # next bell), so the chip and the number beside it agree. All three fields
                # or none — a print with nothing to measure it from has no move to show.
                # The sparkline's gray after-hours tail rides only beside a chip
                # (`extended_fields`), so a row never draws extended trading it does not
                # also state as a number.
                extended = extended_fields(extended_map.get(ticker), price_f, sparkline)

                # Holding info — these columns live on watchlist_items and
                # are populated by the Portfolio Insights config sheet. iOS
                # uses them to pre-fill the inputs and decide which rows
                # count toward the diversification score.
                shares = item.get("shares")
                stored_value = item.get("market_value")

                assets.append(
                    TrackedAssetResponse(
                        ticker=ticker,
                        company_name=display_name_for_row(
                            ticker, item.get("company_name") or quote.get("name"),
                        ),
                        price=round(float(price), 2),
                        change_percent=round(float(change_pct), 2) + 0.0,
                        price_known=price_known,
                        change_known=change_known,
                        previous_close=round(prev_close_f, 2) if prev_close_f else None,
                        sparkline_data=sparkline,
                        spark_from=spark_from,
                        spark_to=spark_to,
                        spark_day=_sparkline_day(
                            ticker,
                            symbol_trades_extended_hours(ticker, asset_types.get(ticker)),
                            sparkline,
                        ),
                        logo_url=item.get("logo_url"),
                        # Sector/country live on the watchlist row (seeded on
                        # holdings-add and lazy-enriched by PortfolioInsights).
                        # The FMP *quote* endpoint doesn't return these, so the
                        # old `quote.get(...)` fallback was always null.
                        # Normalised on READ as well: rows that already hold a placeholder
                        # ("N/A") stay that way until migration 172 nulls them, and the
                        # Assets rows must not show it meanwhile.
                        sector=_text_or_none(item.get("sector")),
                        country=item.get("country"),
                        market_cap=market_cap_f if market_cap_f else None,
                        shares=_finite_or_none(shares),
                        market_value=_finite_or_none(stored_value),
                        # RESOLVED, not the raw column: the 'Stock' default was published
                        # verbatim for every coin/ETF row (see home_dashboard_service).
                        asset_type=resolve_asset_class(ticker, item.get("asset_type")),
                        **extended,
                        **overnight_fields(extended_map.get(ticker), price_f),
                        # The STAR date (`watchlist_items.added_at`, never rewritten), the
                        # Holdings "Date Added" sort key. Never raises: an unreadable value
                        # is None + a WARNING, never this row's `except` below.
                        added_at=iso_utc_millis(item.get("added_at"), ticker=ticker),
                        # All four or none (`app/schemas/listing_status.py`).
                        **(listing.wire() if listing is not None else {}),
                    )
                )
            except Exception as exc:
                logger.error("[Tracking] Failed to enrich ticker %s: %s", ticker, exc)
                # Still include the asset with minimal data so it shows in the list
                assets.append(
                    TrackedAssetResponse(
                        ticker=ticker,
                        company_name=item.get("company_name") or ticker,
                        price_known=False,
                        change_known=False,
                        # The class is pure symbol/column logic and cannot be what failed
                        # above. Without it this row went out as `asset_type: null`, iOS
                        # defaulted it to "stock", and a stored 'etf'/'index'/'commodity'
                        # row whose enrichment threw was pushed to the EQUITY screen on
                        # that refresh — the E3 DOGE routing bug through a side door.
                        asset_type=resolve_asset_class(ticker, item.get("asset_type")),
                        # Same reasoning: read from the stored row, and `iso_utc_millis`
                        # cannot raise, so this degraded row cannot fail on it either.
                        added_at=iso_utc_millis(item.get("added_at"), ticker=ticker),
                    )
                )

        complete = budget is None or budget.complete
        feed = TrackingFeedResponse(
            assets=assets, alerts=alerts, recent_earnings_alerts=recent_earnings_alerts,
            overnight_enabled=settings.OVERNIGHT_SESSION_ENABLED,
            complete=complete,
            upcoming_known=not getattr(earnings_alerts, "fetch_failed", False),
        )
        if not complete:
            # Never cached: the app's re-ask (and the next poll) must build again, by which
            # time the reads left running have filled their caches.
            logger.info(
                "[Tracking] feed for user %s answered at its %.2fs budget — still loading: "
                "%s; served while refreshing: %s; rows: %s (not cached)",
                user_id, budget_seconds, sorted(budget.cut) or "-",
                sorted(budget.behind) or "-", ", ".join(budget.keys) or "-",
            )
        # Don't PIN a fully-degraded feed. If the quote fan-out resolved nothing at
        # all, every row carries a placeholder price; caching that for the full TTL
        # makes one transient FMP blip look like a 30-second outage on the tab and
        # suppresses the retry the 30s client timer would otherwise perform.
        # Mirrors get_scanners' "empty, uncached → retries" posture.
        if quotes_map or not tickers:
            if complete:
                _feed_cache_set(user_id, feed, generation=generation)
        else:
            logger.warning(
                "[Tracking] all %d quotes unresolved for user %s — serving degraded "
                "feed UNCACHED so the next request retries",
                len(tickers), user_id,
            )
        return feed

    async def _gather_within_budget(
        self, members: List[Any], budget: _FeedBudget, user_id: str,
    ) -> Tuple[List[Any], "asyncio.Task[Any]"]:
        """The sections of one feed build, `gather`-shaped, within ``budget``.

        Same result list as ``asyncio.gather(*members, return_exceptions=True)``, except:
          * the QUOTES (member 0) and every section not in `_CUTTABLE_SECTIONS` are
            awaited in full — never cut;
          * the "Delisted" check starts as soon as the quotes land (returned task);
          * a cuttable member still running `_SECTION_GRACE_SECONDS` after the deadline is
            left running (`detach`: it fills its caches and logs how it ends), its slot
            holds its empty default, and its name goes into ``budget.cut``.
        Cancelled before that (the client went away), it cancels every member still
        running, exactly as the gather did — a section can lead a shared round (the
        earnings calendar), and a cancelled leader is what lets a joiner take over — and
        logs a member that had already RAISED, which the gather would have retrieved.
        """
        loop = asyncio.get_running_loop()
        tasks = [loop.create_task(m) for m in members]
        listing_task: Optional["asyncio.Task[Any]"] = None
        try:
            await asyncio.wait([tasks[0]])
            quotes = tasks[0].result() if (
                not tasks[0].cancelled() and tasks[0].exception() is None
            ) else {}
            listing_task = loop.create_task(
                get_delisted_many(quotes if isinstance(quotes, dict) else {})
            )
            rest = [
                t for i, t in enumerate(tasks)
                if i > 0 and _SECTION_NAMES[i] in _CUTTABLE_SECTIONS and not t.done()
            ]
            if rest:
                await wait_until(rest, budget.remaining() + _SECTION_GRACE_SECONDS)
            must = [
                t for i, t in enumerate(tasks)
                if i > 0 and _SECTION_NAMES[i] not in _CUTTABLE_SECTIONS and not t.done()
            ]
            if must:
                await asyncio.wait(must)
        except asyncio.CancelledError:
            for idx, t in enumerate(tasks):
                if not t.done():
                    t.cancel()
                elif not t.cancelled() and t.exception() is not None:
                    err = t.exception()
                    logger.error(
                        "[Tracking] %s failed for user %s (build cancelled): %s: %s",
                        _SECTION_NAMES[idx], user_id, type(err).__name__, err,
                        exc_info=err,
                    )
            if listing_task is not None and not listing_task.done():
                listing_task.cancel()
            raise
        defaults: List[Any] = [{}, {}, _HeldAfterFailure(), [], [], [], None, {}, []]
        results: List[Any] = []
        for idx, task in enumerate(tasks):
            if not task.done():
                name = _SECTION_NAMES[idx]
                budget.mark_cut(name)
                detach(task, f"tracking section {name} (user {user_id})")
                results.append(defaults[idx])
            elif task.cancelled():
                results.append(asyncio.CancelledError())
            elif task.exception() is not None:
                results.append(task.exception())
            else:
                results.append(task.result())
        return results, listing_task

    # ── Classification backfill ─────────────────────────────────────

    async def _backfill_classification(
        self, user_id: str, watchlist: List[Dict[str, Any]]
    ) -> None:
        """Fill missing `sector`/`country` on watchlist rows from the shared profile cache.

        MUTATES `watchlist` in place so this request already serves the healed values,
        and writes them back so the next request does not have to look again.

        Best-effort by design: this is cosmetic enrichment on a hot read path, so every
        failure degrades to "leave it null" and is logged rather than raised. A tracking
        feed that renders without a sector badge is fine; a 500 because a cache lookup
        blipped is not.
        """
        # EQUITIES ONLY. A coin, an index or a commodity has no `sector` in
        # `company_profile_cache` and never will, so an unfiltered list kept every one of
        # them permanently "missing": the same symbols were looked up on EVERY tracking
        # request, forever, and every lookup came back empty. `resolve_asset_class` is the
        # same classifier the rest of this file already uses, so a row's stored
        # `asset_type` is honoured and a ticker-shape fallback covers a row written before
        # the column existed.
        #
        # ETFs are included deliberately: FMP's profile DOES carry a sector for many of
        # them, and an ETF that has none simply stays unclassified as before.
        missing = [
            item for item in watchlist
            if item.get("ticker")
            and not item.get("sector")
            and resolve_asset_class(
                str(item["ticker"]), item.get("asset_type")
            ).lower() in _CLASSIFIABLE_ASSET_TYPES
        ]
        if not missing:
            return

        syms = sorted({str(item["ticker"]).upper() for item in missing})

        def _read_profiles() -> Dict[str, Dict[str, Any]]:
            res = (
                get_supabase()
                .table("company_profile_cache")
                .select("ticker, profile_json")
                .in_("ticker", syms)
                .execute()
            )
            return {
                str(r["ticker"]).upper(): (r.get("profile_json") or {})
                for r in (res.data or [])
                if r.get("ticker")
            }

        try:
            profiles = await asyncio.to_thread(_read_profiles)
        except Exception as exc:
            logger.warning(
                "[Tracking] sector backfill: profile cache read failed for %d ticker(s) "
                "(%s: %s) — serving rows unclassified",
                len(syms), type(exc).__name__, exc,
            )
            return

        healed: Dict[str, Dict[str, Any]] = {}
        for item in missing:
            prof = profiles.get(str(item["ticker"]).upper())
            if not prof:
                continue
            # Placeholder-aware, not just falsiness: `profile_json` has TWO writers —
            # `stock_overview_service` stores its formatted dict, whose empty sector is the
            # literal "N/A", and `whale_service` the raw FMP shape. "N/A" used to pass the
            # old `or ""` test, land in `watchlist_items.sector`, and (because both healers
            # test falsiness) could never be re-healed — it then rendered as a legend row
            # named "N/A" on the Diversification card.
            sector = _text_or_none(prof.get("sector"))
            if not sector:
                continue
            patch: Dict[str, Any] = {"sector": sector}
            # Only fill country when it is genuinely absent — the column has a 'US'
            # default, so an existing value is real data and must not be overwritten.
            if not item.get("country"):
                country = _text_or_none(prof.get("country"), iso_code=True)
                if country:
                    patch["country"] = country
            item.update(patch)
            healed[str(item["ticker"])] = patch

        if not healed:
            logger.info(
                "[Tracking] sector backfill: no cached profile for %d ticker(s): %s",
                len(syms), ", ".join(syms[:10]),
            )
            return

        def _persist() -> None:
            sb = get_supabase()
            for ticker, patch in healed.items():
                sb.table("watchlist_items").update(patch).eq(
                    "user_id", user_id
                ).eq("ticker", ticker).execute()

        try:
            await asyncio.to_thread(_persist)
            logger.info(
                "[Tracking] sector backfill: healed %d watchlist row(s): %s",
                len(healed), ", ".join(sorted(healed)[:10]),
            )
        except Exception as exc:
            # Non-fatal: the in-memory patch above still serves this request correctly,
            # we just pay the lookup again next time. Logged so a permanently failing
            # write (e.g. a permissions regression) is visible rather than silent.
            logger.warning(
                "[Tracking] sector backfill: write-back failed for %d row(s) (%s: %s)",
                len(healed), type(exc).__name__, exc,
            )

    # ── Batch Quotes ────────────────────────────────────────────────

    async def _get_batch_quotes(
        self, tickers: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        """Fetch real-time quotes for all tickers in a single FMP call."""
        try:
            quotes = await price_source(self).get_quotes_list(tickers)
            return {q["symbol"]: q for q in quotes if q.get("symbol")}
        except Exception as exc:
            logger.warning("Batch quotes failed: %s", exc)
            return {}

    # ── Sparklines ──────────────────────────────────────────────────

    async def _get_all_sparklines(
        self, tickers: List[str], asset_types: Optional[Dict[str, str]] = None
    ) -> Dict[str, Tuple[List[float], float, float]]:
        """Fetch sparkline data for all tickers concurrently.

        Each value is ``(closes, span_from, span_to)`` — the series plus where it
        sits inside that asset's session, so the card can leave the un-traded rest
        of the day blank instead of stretching the morning across the whole tile.

        ``asset_types`` maps ticker → the STORED ``asset_type`` column, used only
        as a hint: it defaults to ``'Stock'`` and ``POST /api/v1/watchlist`` (the
        path the iOS add-ticker flow uses) never writes it, so a Bitcoin row
        claims to be an equity. ``resolve_asset_class`` therefore falls back to
        symbol detection, and any 24/7 asset (crypto + continuously-quoted
        commodity futures) keeps its full intraday series instead of being
        clipped to the US equity session — which would fold most of its day away
        and diverge from the detail 1D chart one tap later.
        """
        asset_types = asset_types or {}
        # Bounded fan-out: the cache check stays outside the gate (free), only the
        # upstream fetch takes a slot.
        gate = asyncio.Semaphore(_PER_TICKER_FANOUT_CONCURRENCY)
        # Inside a feed build with a time budget (`_feed_budget`): a line past its TTL is
        # re-read through one shared read and waited for until the deadline; only a read
        # still running then (or failed) lets the row keep a line that draws the SAME
        # session day a fresh read would. A missing line waits only until the deadline.
        budget = _feed_budget.get()
        now_et = datetime.now(ET)
        # The day a fresh line draws: the latest regular session for an equity (its bars
        # are regular-session only), today's New York date for a 24/7 asset.
        regular_day = last_regular_session(now_et).isoformat() if budget is not None else ""
        calendar_day = now_et.date().isoformat()

        async def _fetch_one(ticker: str) -> Tuple[str, List[float], float, float]:
            # Resolve the session window FIRST — it is part of the cache identity
            # (the same ticker yields a different series under each window).
            extended_hours = symbol_trades_extended_hours(
                ticker, asset_types.get(ticker)
            )
            if budget is not None:
                return await _within_budget(ticker, extended_hours, budget)

            cached = _sparkline_cache_get(ticker, extended_hours)
            if cached is not None:
                return (ticker, *cached)

            async with gate:
                return await _fetch_uncached(ticker, extended_hours)

        async def _within_budget(
            ticker: str, extended_hours: bool, budget: _FeedBudget
        ) -> Tuple[str, List[float], float, float]:
            key = _sparkline_cache_key(ticker, extended_hours)
            entry = _sparkline_cache.get(key)
            keep: Optional[Tuple[float, Tuple[List[float], float, float]]] = None
            if entry is not None:
                age = _time.monotonic() - entry[0]
                if age <= SPARKLINE_CACHE_TTL:
                    return (ticker, *entry[1])
                # Never a line from another session day: yesterday's line beside today's
                # day % would draw a move that is not today's. The tag is the line's OWN
                # last bar date, so a Friday line read at Monday 09:31 never qualifies.
                fresh_day = calendar_day if extended_hours else regular_day
                if (
                    age <= _SPARKLINE_STALE_MAX_SECONDS
                    and _sparkline_tags.get(key) == (entry[0], fresh_day)
                ):
                    keep = entry
            state, got = await _refresh_within_budget(
                _SPARKLINE_READS, key, lambda: _fetch_uncached(ticker, extended_hours), budget,
            )
            if state == _READ_DONE:
                latest = _sparkline_cache.get(key)
                if keep is None or (latest is not None and latest is not keep):
                    # The read stored a line (an honest empty one included): that is the row's.
                    return got
                # The read FAILED and stored nothing: keep the same-day line below.
            if keep is None:
                if state == _READ_RUNNING:
                    # Still loading: no line this answer (iOS draws nothing for an empty
                    # series), never a guessed one. The read fills the cache for the re-ask.
                    budget.mark_cut("sparklines", ticker)
                return (ticker, [], *FULL_SPAN)
            budget.mark_behind("sparklines", ticker)
            return (ticker, *keep[1])

        async def _fetch_uncached(
            ticker: str, extended_hours: bool
        ) -> Tuple[str, List[float], float, float]:
            try:
                # Use the SAME series the TickerDetailView 1D chart draws:
                # 5-min intraday bars, oldest-first, via the shared chart_helper,
                # with the SAME session window that asset's detail chart uses
                # (crypto_service and commodity_service both pass
                # extended_hours=True). This keeps the holdings-card sparkline
                # consistent with the chart the user sees when they open the
                # ticker — the old path drew a ~1-month daily-EOD line, which
                # looked nothing like the 1D chart.
                # ── Source gate ──────────────────────────────────────────
                # FMP 402s every crypto pair, so this raised
                # FMPNotEntitledException for a coin and the row fell to the
                # except below — an empty sparkline beside a live price. The FMP
                # branch is preserved and reachable via `CRYPTO_PRICE_SOURCE=fmp`.
                #
                # `market_chart?days=1` is the 5-minute series, the same one the
                # crypto detail 1D chart now draws, so the card and the chart one
                # tap away agree. The adapter emits ET wall-clock timestamps,
                # which is what the `last_day` prefix match below assumes.
                if (
                    uses_coingecko_price(ticker)
                    and str(settings.CRYPTO_PRICE_SOURCE or "").lower() != "fmp"
                ):
                    from app.services.crypto_service import get_crypto_service
                    from app.services.coingecko_adapter import crypto_base_symbol

                    bars = await get_crypto_service()._cg_history(
                        crypto_base_symbol(ticker), 1, intraday=True
                    )
                else:
                    # The last 2-3 sessions only (`chart_helper.sparkline_window`):
                    # the detail chart's 1D fetch adds a 7-day indicator warm-up
                    # this card never draws, ~3x the bars per ticker for nothing.
                    bars = await fetch_sparkline_bars(
                        self.fmp, ticker, extended_hours=extended_hours
                    )
                if not bars:
                    # Honest empty — never fabricate. iOS SparklineView draws
                    # nothing for an empty/1-point series.
                    _sparkline_cache_set(ticker, [], extended_hours)
                    return (ticker, [], *FULL_SPAN)

                # Keep only the most recent trading day — mirrors the iOS
                # TradingDayHelper.filterToLatestDay step, so the 2-3 sessions
                # of the fetch window don't fold into one mini-chart.
                last_day = str(bars[-1].get("date", ""))[:10]  # "YYYY-MM-DD"
                day_bars = [
                    b for b in bars if str(b.get("date", "")).startswith(last_day)
                ]

                # `_finite_or_none` (not bare float()): chart_helper already drops
                # non-finite closes on the intraday path, but this list feeds a
                # REQUIRED `List[float]` that Starlette renders with
                # allow_nan=False — keep the guard local so a future chart_helper
                # branch can't silently reopen the hole.
                #
                # Bars and closes are kept in LOCKSTEP so the span below is
                # computed from the rows that actually survived. Deriving it from
                # `day_bars` instead would let a dropped final bar push the line's
                # end past the last price it really has.
                usable: List[Dict[str, Any]] = []
                closes: List[float] = []
                for b in day_bars:
                    c = _finite_or_none(b.get("close"))
                    if c is not None and c > 0:
                        usable.append(b)
                        closes.append(c)
                if len(closes) < 2:
                    _sparkline_cache_set(ticker, [], extended_hours)
                    return (ticker, [], *FULL_SPAN)

                # Where these bars sit inside their own session, as (from, to)
                # fractions. Without it iOS spreads the series across the FULL tile
                # width, so a 10:15 chart is pixel-identical to a closed day.
                span = intraday_span(usable, extended_hours=extended_hours)

                # ~78 five-min bars per session → downsample so the card payload
                # stays small and the tiny chart reads cleanly. Precision scales to
                # the series' own magnitude: a flat round(c, 2) collapses a $0.20
                # holding to 1–4 distinct levels, drawing a dead-flat line next to
                # a live "+0.39%".
                sampled = _downsample(closes, 30)
                digits = _sparkline_precision(sampled)
                sparkline = [round(c, digits) for c in sampled]
                _sparkline_cache_set(ticker, sparkline, extended_hours, span)
                # The day this line DRAWS, stamped with the entry it describes (no await in
                # between): what a budgeted build checks before keeping it past its TTL.
                key = _sparkline_cache_key(ticker, extended_hours)
                _sparkline_tag_set(key, _sparkline_cache[key][0], last_day)
                return (ticker, sparkline, *span)
            except Exception as exc:
                logger.warning(
                    "Sparkline (1D intraday) for %s failed: %s: %s",
                    ticker, type(exc).__name__, exc,
                )
                return (ticker, [], *FULL_SPAN)

        results = await asyncio.gather(*[_fetch_one(t) for t in tickers])
        return {t: (series, lo, hi) for t, series, lo, hi in results}

    # ── Extended-hours prints ───────────────────────────────────────

    async def _get_extended_prints(
        self,
        tickers: List[str],
        asset_types: Optional[Dict[str, str]] = None,
        *,
        now: Optional[datetime] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """The newest pre-market / after-hours print per ticker — `get_extended_prints`
        with this service's FMP client (the Assets feed's leg; Home's Market Pulse calls
        the module function directly, sharing the one `_extended_cache`). Inside a feed
        build with a time budget the reads respect it (`_feed_budget`)."""
        budget = _feed_budget.get()
        if budget is None:
            return await get_extended_prints(self.fmp, tickers, asset_types, now=now)
        return await get_extended_prints(
            self.fmp, tickers, asset_types, now=now, budget=budget,
        )

    # ── Earnings Alerts ─────────────────────────────────────────────

    async def _get_earnings_alerts(
        self, watchlist_tickers: List[str]
    ) -> List[AlertResponse]:
        """Fetch upcoming earnings from FMP, filtered to user's watchlist."""
        try:
            # One call per ET day, memoised market-wide (`_cached_earnings_calendar`:
            # today and tomorrow for 30 min, later days for 6 h); the rows are shared
            # with every other build, so this loop only reads them.
            today = _et_today()
            calendar = await _cached_earnings_calendar(self.fmp, today)
            if not calendar:
                # Nobody at all in two weeks is no answer, not a quiet fortnight.
                return _HeldAfterFailure()

            ticker_set = {t.upper() for t in watchlist_tickers}
            alerts: List[AlertResponse] = []
            # Live results ride on the same rows: today's are folded into the shared live
            # records, skipping any older than a record's last own fetch, so a card shows a
            # figure the moment either the memo or the company's own filing has one. This
            # build makes no live fetch: only the live loop does.
            live = get_earnings_live_service() if settings.EARNINGS_LIVE_ENABLED else None
            now = datetime.now(timezone.utc)
            if live is not None:
                live.observe_rows(today, calendar, now, symbols=ticker_set,
                                  stored_at=earnings_day_stored_at(self.fmp, today))

            # One card per report: FMP can list a report twice, and both cards would carry
            # one id on iOS. A non-dict row is skipped there too: the answer is memoised for
            # 30 min, so an `AttributeError` here would blank every user's earnings alerts
            # for that long.
            reports = one_row_per_report(calendar, today, symbols=ticker_set)
            for (symbol, _), entry in reports.items():
                # A malformed DICT row (a non-str field, anything that raises below)
                # costs only that row — never the whole section. The memo would keep an
                # all-or-nothing failure for 30 min.
                try:
                    # Parse date for day/month. A non-str date is treated as absent
                    # (strptime would raise TypeError, which `except ValueError` misses).
                    date_str = entry.get("date")
                    day = None
                    month = None
                    row_day: Optional[date] = None
                    if isinstance(date_str, str) and date_str:
                        try:
                            # [:10]: FMP sometimes sends a full timestamp, which
                            # the per-day fetch accepts under its own date.
                            dt = datetime.strptime(date_str[:10], "%Y-%m-%d")
                            day = dt.day
                            month = dt.strftime("%b").upper()
                            row_day = dt.date()
                        except ValueError:
                            pass

                    # Determine report time (shared parser keeps this in sync
                    # with the Financials Earnings section's next_earnings_date).
                    timing_token = parse_fmp_timing(entry.get("time"))
                    report_time = alert_report_time(timing_token)

                    # Consensus numbers — emitted as structured fields so the
                    # iOS detail view shows "EPS Est: $X | Rev Est: $YB" in the
                    # Consensus row without repeating the sentence.
                    # Same NaN trap as the insider bucket below: `float("nan")` does not
                    # raise, so the try/except lets it through into `AlertResponse`, and
                    # the feed 500s at serialization. `_finite_or_none` returns None for
                    # NaN/Inf/non-numeric alike, and both fields are Optional on the
                    # wire, so an unknown consensus renders as absent rather than as a
                    # fabricated 0.
                    # A revenue estimate of zero or less is no consensus at all, the record's
                    # own rule, so a card before the report never prints "$0".
                    eps_est = _finite_or_none(entry.get("epsEstimated"))
                    rev_est = _revenue_estimate(entry)

                    # One-line description for the card. iOS rebuilds its own
                    # version for the alert card, but keep a sane fallback here.
                    date_phrase = f"on {month} {day}" if day and month else ""
                    sentence = timing_sentence(timing_token)
                    pieces = [f"{symbol} reports earnings"]
                    if date_phrase:
                        pieces.append(date_phrase)
                    if sentence:
                        pieces.append(sentence)
                    full_desc = " ".join(pieces) + "."

                    # Only a real string names the company; anything else (a number, a
                    # dict) would fail AlertResponse validation, so it falls back to the
                    # symbol like a missing name does.
                    raw_name = entry.get("companyName")
                    company_name = raw_name if isinstance(raw_name, str) and raw_name else symbol

                    live_fields: Dict[str, Any] = {}
                    if live is not None and row_day is not None:
                        snap = live.snapshot(symbol, row_day, now) if row_day <= today else None
                        live_fields = card_fields(snap, row_day)
                        if snap is not None:
                            # The surprise came from the record's estimates: show those, as
                            # the sheet does. In this block only: `snap` is not reset per row.
                            eps_est, rev_est = snap.eps.estimate, snap.revenue.estimate

                    alerts.append(
                        AlertResponse(
                            type="earnings",
                            ticker=symbol,
                            company_name=company_name,
                            title="Earnings Alert",
                            description=full_desc,
                            day=day,
                            month=month,
                            report_time=report_time,
                            eps_estimate=eps_est,
                            revenue_estimate=rev_est,
                            **live_fields,
                        )
                    )
                except Exception as e:
                    logger.warning(
                        "[Tracking] earnings row skipped for %s: %s: %s",
                        symbol, type(e).__name__, e,
                    )
                    continue

            if not alerts and _held_earnings_window(self.fmp, _earnings_alert_days(today))[1]:
                # None on the days held, but a day of the window was never read.
                return _HeldAfterFailure()
            return alerts

        except Exception as exc:
            logger.warning("Earnings alerts failed: %s: %s", type(exc).__name__, exc)
            return _HeldAfterFailure()

    async def get_earnings_live(
        self, symbol: str, requested: Optional[date] = None, *, history: bool = True,
    ) -> EarningsLiveResponse:
        """`GET /tracking/earnings/{ticker}/live` — one report's live results for the sheet.

        No live fetch, like the feed: today's rows come from the shared Tracking memo and are
        folded into the shared live records, skipping any older than a record's last own
        fetch; the earlier live days' are already in those records. The report is `requested`
        when given (it must lie between the first of `sheet_days` and today + 14), else
        today's, else the one before today its card would name (`newest_report`), else the
        next one in the window. `sheet_days` reach one trading day past the live days because a
        held push can wake on that day, and opens its report by date. A `requested` date that
        has been read and holds neither a record nor a row has moved: the sheet follows the
        report to its next listed date, and answers `none` only when nothing is listed, since a
        pinned sheet saying "no report in the next two weeks" beside a row four days out would
        be false.

        A report that left its date had left it by the newest answer held for that date, while
        the days after today can be up to 6 h older (TWO SPEEDS above), and the new date is one
        of them. So before saying `none` the sheet asks the memo for the days older than that
        answer: at most once per answer, and only when someone is looking.

        `none` says a day was read and lists no report, and iOS stops asking on it, so a day
        nobody has read is never `none`, and a sheet pinned to one stays on it, past any later
        row: that row can be the next report's, with the figures one load away. From today on
        such a day is `_earnings_day_unread`. Before today it is a day the loop has yet to load
        (`awaits_first_load`), the first minute after a deploy or after midnight, or a day past
        the live days a restart left unread and this answer has just asked for. The answer
        reads as a report not in yet, with no extras, and `recheck` makes the sheet ask again
        until a read settles it.

        With EARNINGS_LIVE_ENABLED off the loop is idle, so nothing live is read, written or
        built: the memo row's consensus is the whole answer, `upcoming` for a row and `none`
        for no row, and no poll, because nothing a poll could wait for is coming.

        ``history`` False leaves the last four quarters and the year-ago block out, and so never
        builds them (`history_extras`: on report day 4 FMP calls a build, once its 6 h are up,
        or every 5 min while the build is degraded or failing). The Tracking card's round asks
        that way: it draws neither, and asks every 30 s outside price hours, 03:00 ET to
        midnight on the report day (2026-11-14 review).
        """
        sym = symbol.upper()
        today = _et_today()
        earlier = live_days(today)[:-1]
        floor = sheet_days(today)[0]
        if requested is not None and not floor <= requested <= today + timedelta(
            days=_EARNINGS_ALERT_DAYS_AHEAD
        ):
            raise _ReportDateOutOfWindow(
                f"report_date {requested.isoformat()} is outside {floor.isoformat()}.."
                f"{(today + timedelta(days=_EARNINGS_ALERT_DAYS_AHEAD)).isoformat()}"
            )
        now = datetime.now(timezone.utc)
        live = get_earnings_live_service() if settings.EARNINGS_LIVE_ENABLED else None
        if live is not None and requested is not None:
            live.sheet_asked(requested, today)

        def _snapshot(d: date) -> Optional[LiveSnapshot]:
            return live.snapshot(sym, d, now) if live is not None else None

        def _unread(d: date) -> bool:
            """Has nobody read `d` yet? Never so with the loop idle: no read is coming."""
            if live is None:
                return False
            if d < today:
                return live.awaits_first_load(d, today)
            return _earnings_day_unread(self.fmp, d, today)

        async def _listed(
            later_days_since: Optional[float] = None,
        ) -> Dict[date, Dict[str, Any]]:
            """Fold today's rows, and answer this ticker's by date. A failed read answers from
            the days already held; a day nobody has read is `_unread`, never `none`."""
            try:
                calendar = await _cached_earnings_calendar(
                    self.fmp, today, later_days_since=later_days_since
                )
            except Exception as e:
                logger.warning("[Tracking] earnings live %s: calendar unavailable on %s (%s: %s)",
                               sym, today.isoformat(), type(e).__name__, e)
                calendar = []
            if live is not None:
                live.observe_rows(today, calendar, now, symbols={sym},
                                  stored_at=earnings_day_stored_at(self.fmp, today))
            # The card's pick, so a future pair cannot show one consensus there and another
            # here.
            return {
                d: entry
                for (_, d), entry in one_row_per_report(calendar, today, symbols={sym}).items()
                if d is not None
            }

        rows = await _listed()
        held = newest_report(filter(None, map(_snapshot, earlier)))

        def _report_day() -> date:
            if requested is not None:
                known = (requested in rows or _snapshot(requested) is not None
                         or _unread(requested))
                return requested if known or not rows else min(rows)
            if today in rows:
                return today
            if held is not None:
                return held.day
            return min(rows) if rows else today

        day = _report_day()
        if day not in rows and _snapshot(day) is None and not _unread(day):
            # About to say `none`, so the days after today must be as new as the answer that
            # left the report out: the memo's, or for a day before today, which the memo does
            # not hold, the live loop's.
            answered_at = earnings_day_stored_at(self.fmp, day)
            if answered_at is None and live is not None:
                answered_at = live.fetched_at(day)
            logger.info("[Tracking] earnings live %s: nothing listed for %s, reading the days "
                        "after today as of its newest answer", sym, day.isoformat())
            rows = await _listed(answered_at)
            day = _report_day()
        snap = _snapshot(day) if day <= today else None
        row = rows.get(day) or {}
        raw_name = row.get("companyName")
        company = raw_name if isinstance(raw_name, str) and raw_name else None
        found = snap is not None or day in rows
        recheck = not found and _unread(day)
        if recheck:
            logger.info("[Tracking] earnings live %s: %s has not been read yet, so the sheet "
                        "asks again", sym, day.isoformat())
        extras = (await live.history_extras(sym, day)
                  if history and live is not None and found else None)
        payload = live_payload(
            sym, day, snap,
            company_name=company,
            eps_estimate=_finite_or_none(row.get("epsEstimated")),
            revenue_estimate=_revenue_estimate(row),
            extras=extras,
            today=today,
            found=found,
            recheck=recheck,
        )
        return EarningsLiveResponse(**payload)

    async def _get_recent_earnings_alerts(
        self, watchlist_tickers: List[str]
    ) -> List[AlertResponse]:
        """The earnings cards from before today — `recent_earnings_alerts`.

        Read-only: the live loop holds those days' rows (`earnings_live_service`), and with
        the loop off (EARNINGS_LIVE_ENABLED, or local dev) there are simply none.
        """
        if not settings.EARNINGS_LIVE_ENABLED or not watchlist_tickers:
            return []
        now = datetime.now(timezone.utc)
        snaps = get_earnings_live_service().recent_snapshots(watchlist_tickers, now)
        return [_recent_earnings_alert(s) for s in snaps]

    # ── Whale Trade Alerts ──────────────────────────────────────────

    @staticmethod
    async def _whale_rows_within_budget(
        ticker_list: List[str],
        read_stored: Any,
        budget: _FeedBudget,
    ) -> Optional[List[Dict[str, Any]]]:
        """The watchlist's stored whale rows inside a budgeted feed build: fresh for
        `_WHALE_ROWS_TTL_SECONDS`; past that, ONE shared read refreshes them and is waited
        for until the deadline. Rows up to `_WHALE_ROWS_STALE_MAX_SECONDS` old are kept only
        when that read is still running or failed (the answer is then `complete: false`); a
        missing set is marked cut. None = no rows to show (a failed read is never kept)."""
        key = ",".join(sorted(set(ticker_list)))
        entry = _whale_rows_cache.get(key)
        keep: Optional[List[Dict[str, Any]]] = None
        if entry is not None:
            age = _time.monotonic() - entry[0]
            if age <= _WHALE_ROWS_TTL_SECONDS:
                return entry[1]
            if age <= _WHALE_ROWS_STALE_MAX_SECONDS:
                keep = entry[1]

        async def _read_and_keep() -> Optional[List[Dict[str, Any]]]:
            rows = await read_stored()
            if rows is not None:
                _whale_rows_cache_set(key, rows)
            return rows

        state, got = await _refresh_within_budget(_WHALE_READS, key, _read_and_keep, budget)
        if state == _READ_DONE and got is not None:
            return got
        if keep is not None:
            budget.mark_behind("whale_trade_alerts", f"{len(ticker_list)} tickers")
            return keep
        if state == _READ_RUNNING:
            budget.mark_cut("whale_trade_alerts", f"{len(ticker_list)} tickers")
        return None

    async def _get_whale_trade_alerts(
        self, watchlist_tickers: List[str]
    ) -> List[AlertResponse]:
        """Aggregate recent whale trades on watchlist tickers.

        Returns at most two rolled-up alerts: one "Whales Bought" and one
        "Whales Sold", each carrying a per-ticker breakdown in
        `whale_trade_items`.
        """
        if not watchlist_tickers:
            return []

        ticker_list = [t.upper() for t in watchlist_tickers]
        now = datetime.now(timezone.utc)
        # Floor for a 13F row's own `date` — a QUARTER END, not a filing date — so
        # the first day of the previous calendar quarter (see `_whale_rows_in_the_news`).
        thirteen_f_floor = _thirteen_f_floor(datetime.now().date())
        read_from = (now - timedelta(days=_WHALE_TWIN_READ_DAYS)).isoformat()

        sb = get_supabase()

        async def _read_stored() -> Optional[List[Dict[str, Any]]]:
            """The stored rows, or None when the read failed (logged)."""
            try:
                # OFF THE LOOP. This sits inside the tracking feed's fan-out, so a
                # blocking PostgREST round trip here does not just stall this coroutine —
                # it stalls every sibling in the fan-out AND every other request on the
                # single uvicorn worker, which is the opposite of what gathering them is for.
                # PAGED: the 500 newest rows were an arbitrary cut on a filing day, when one
                # bulk upsert gives hundreds of rows the same `created_at`.
                return await asyncio.to_thread(
                    lambda: fetch_all_rows(
                        lambda: sb.table("whale_trades")
                        .select(
                            "id, ticker, company_name, action, amount, amount_range, date, "
                            "disclosure_date, created_at, whale_id, trade_group_id, "
                            "whales(name, avatar_url, firm_name), "
                            "whale_trade_groups(created_at)"
                        )
                        .in_("ticker", ticker_list)
                        .gte("created_at", read_from),
                        order_by="created_at",
                        then_by="id",
                        desc=True,
                        what="whale trades on watched tickers",
                    )
                )
            except Exception as exc:
                logger.warning(
                    "[Tracking] whale_trades query failed: %s: %s", type(exc).__name__, exc,
                )
                return None

        budget = _feed_budget.get()
        if budget is None:
            stored = await _read_stored()
        else:
            stored = await self._whale_rows_within_budget(ticker_list, _read_stored, budget)
        if stored is None:
            return []
        rows = _whale_rows_in_the_news(
            stored, now=now, thirteen_f_floor=thirteen_f_floor,
        )

        # First pass: bucket by (ticker, action, is_congress) — each bucket
        # becomes one item. Institutional (13F) and congressional trades on the
        # SAME ticker/action are kept in SEPARATE buckets so a precise 13F
        # figure is never flipped into a fuzzy STOCK-Act range (and mislabeled
        # is_congress) just because a congressperson also traded it that week.
        # Each row contributes (low, high) dollar bounds: for congress trades the
        # STOCK Act range; for institutional trades an exact point (low == high).
        # Summing the bounds yields an honest range for congress and collapses to
        # a single figure when everything is exact (13F only).
        buckets: Dict[Tuple[str, str, bool], Dict[str, Any]] = {}
        for row in rows:
            ticker = (row.get("ticker") or "").upper()
            action = (row.get("action") or "").upper()
            if not ticker or action not in ("BOUGHT", "SOLD"):
                continue
            is_congress_row = bool(row.get("amount_range"))
            key = (ticker, action, is_congress_row)
            bucket = buckets.setdefault(
                key,
                {
                    "company_name": row.get("company_name") or ticker,
                    "total_amount": 0.0,
                    "bounds": [],
                    "has_congress": False,
                    "whale_ids": set(),
                    "by_whale": {},     # whale_id → {name, avatar, firm, total}
                },
            )
            try:
                amt = float(row.get("amount") or 0)
            except (TypeError, ValueError):
                amt = 0.0
            if not math.isfinite(amt):
                amt = 0.0
            bucket["total_amount"] += amt
            amount_range = row.get("amount_range")
            if amount_range:
                # Congress row: honest STOCK Act range (explicit flag — do NOT
                # infer congress-ness from bound spread, since a malformed or
                # single-value bucket collapses to low==high and would leak a
                # precise dollar).
                bucket["has_congress"] = True
                bucket["bounds"].append(
                    parse_congress_amount_bounds(amount_range)
                )
            else:
                bucket["bounds"].append((amt, amt))
            whale_id = row.get("whale_id")
            if whale_id:
                bucket["whale_ids"].add(whale_id)
            whale = row.get("whales")
            if whale_id and isinstance(whale, dict) and whale.get("name"):
                entry = bucket["by_whale"].setdefault(whale_id, {
                    "id": whale_id,
                    "name": whale["name"],
                    "avatar": whale.get("avatar_url"),
                    "firm": (whale.get("firm_name") or "").strip() or None,
                    "total": 0.0,
                })
                entry["total"] += amt

        # Second pass: group items by action → one rolled-up alert per action.
        action_groups: Dict[str, List[WhaleTradeItemResponse]] = {
            "bought": [],
            "sold": [],
        }
        action_totals: Dict[str, float] = {"bought": 0.0, "sold": 0.0}
        action_bounds: Dict[str, List[Tuple[float, Optional[float]]]] = {
            "bought": [],
            "sold": [],
        }
        action_has_congress: Dict[str, bool] = {"bought": False, "sold": False}
        for (ticker, action, _is_congress_key), bucket in buckets.items():
            whale_count = len(bucket["whale_ids"])
            if whale_count == 0:
                continue
            action_word = "bought" if action == "BOUGHT" else "sold"
            # The whale the row NAMES: the one who moved the most money. It was whichever
            # row the read returned first, so "Citadel & 3 others" could name the smallest
            # of four and change between two refreshes.
            lead = min(
                bucket["by_whale"].values(),
                key=lambda w: (-w["total"], str(w["name"]), str(w["id"])),
                default={},
            )
            is_congress = bucket["has_congress"]
            amount_label = _format_amount_or_range(
                bucket["bounds"], bucket["total_amount"], is_congress
            )
            # Per-item summed bounds so iOS can re-aggregate an honest RANGE after
            # trimming to the active portfolio (13F: low == high == exact).
            item_low, item_high = sum_amount_bounds(bucket["bounds"])
            action_groups[action_word].append(
                WhaleTradeItemResponse(
                    ticker=ticker,
                    company_name=bucket["company_name"],
                    whale_count=whale_count,
                    amount=amount_label,
                    raw_amount=bucket["total_amount"],
                    raw_amount_low=item_low,
                    raw_amount_high=item_high,
                    is_congress=is_congress,
                    lead_whale_id=lead.get("id"),
                    lead_whale_name=lead.get("name"),
                    lead_whale_avatar_name=lead.get("avatar"),
                    lead_whale_firm=lead.get("firm"),
                )
            )
            action_totals[action_word] += bucket["total_amount"]
            action_bounds[action_word].extend(bucket["bounds"])
            if is_congress:
                action_has_congress[action_word] = True

        alerts: List[AlertResponse] = []
        for action_word in ("bought", "sold"):
            items = action_groups[action_word]
            if not items:
                continue
            # Largest position first (by midpoint magnitude, not the label)
            items.sort(key=lambda it: it.raw_amount, reverse=True)
            total_label = _format_amount_or_range(
                action_bounds[action_word],
                action_totals[action_word],
                action_has_congress[action_word],
            )
            title = "Whales Bought" if action_word == "bought" else "Whales Sold"
            # Dedup tickers for the sentence — a ticker can now appear as two
            # items (a congress bucket + a 13F bucket) in the same action group.
            desc_tickers = list(dict.fromkeys(it.ticker for it in items))
            description = (
                f"{_join_tickers(desc_tickers)} {WHALE_WINDOW_LABEL}"
                f" — totaling {total_label}."
            )
            alerts.append(
                AlertResponse(
                    type="whale_trade",
                    title=title,
                    description=description,
                    action=action_word,
                    total_amount=total_label,
                    time_window_label=WHALE_WINDOW_LABEL,
                    whale_trade_items=items,
                )
            )

        return alerts

    # ── Analyst Rating Alerts ───────────────────────────────────────

    async def _get_analyst_rating_alerts(
        self, watchlist_tickers: List[str]
    ) -> List[AlertResponse]:
        """Roll all recent analyst grade changes into a single alert.

        Gated on the entitlement manifest. `grades` is outside the signed FMP Order Form
        and answers 402, so this used to fan out one guaranteed-to-fail call PER WATCHLIST
        TICKER on every refresh, each one caught and logged as a warning — a 50-ticker
        watchlist produced 50 log lines and 50 wasted coroutines to arrive at `[]`.
        Skipping is not a behaviour change for the user (the alert could never fire), it
        just makes the skip deliberate and quiet. Flips back on by itself if the package is
        ever purchased.
        """
        if not watchlist_tickers:
            return []

        if not analyst_section_available():
            logger.debug(
                "tracking: analyst rating alerts skipped for %d ticker(s) — the grades "
                "endpoint is outside the FMP licence", len(watchlist_tickers),
            )
            return []

        cutoff = datetime.now() - timedelta(days=_ROLLUP_WINDOW_DAYS)

        async def _fetch_one(ticker: str) -> List[AnalystRatingItemResponse]:
            """Return EVERY material grade change on this ticker within the
            window (deduped to one per firm), not just the first — otherwise a
            ticker with two firm actions surfaces only one and the rolled-up
            'N rating changes' count silently under-reports."""
            try:
                grades = await self.fmp.get_grades(ticker, limit=20)
            except Exception as exc:
                logger.warning("Analyst grades for %s failed: %s", ticker, exc)
                return []
            if not isinstance(grades, list) or not grades:
                return []

            matches: List[AnalystRatingItemResponse] = []
            seen_firms: set = set()
            for entry in grades:
                date_str = entry.get("publishedDate") or entry.get("date") or ""
                dt = _parse_date(date_str)
                if dt is None or dt < cutoff:
                    continue

                firm = (
                    entry.get("gradingCompany")
                    or entry.get("analystCompany")
                    or entry.get("newsPublisher")
                    or "Analyst"
                )
                new_rating = entry.get("newGrade") or ""
                previous_rating = entry.get("previousGrade") or None

                # Shared normalizer keeps this in lockstep with the
                # Analysis tab's Actions screen — same row will be
                # classified the same way in both views.
                rating_action, material = classify_analyst_for_alerts(
                    entry.get("action"), previous_rating, new_rating
                )
                if not material:
                    # Maintain / reiterate — firm didn't change its view.
                    # Keep scanning for a material action within the window.
                    continue

                # One entry per firm — grades come newest-first, so the first
                # material row from a firm is its latest action. Guards against
                # a firm double-counting when it appears twice in the window.
                firm_key = firm.strip().lower()
                if firm_key in seen_firms:
                    continue
                seen_firms.add(firm_key)

                matches.append(
                    AnalystRatingItemResponse(
                        ticker=ticker.upper(),
                        firm_name=firm,
                        rating_action=rating_action,
                        new_rating=new_rating,
                        previous_rating=previous_rating,
                        price_target=_opt_float(entry.get("priceTarget")),
                        previous_price_target=_opt_float(
                            entry.get("previousPriceTarget")
                        ),
                        day=dt.day,
                        month=dt.strftime("%b").upper(),
                    )
                )
                # Bound the card: a ticker rarely has >5 material changes in
                # two weeks and the alert only shows a handful.
                if len(matches) >= 5:
                    break
            return matches

        results = await asyncio.gather(
            *[_fetch_one(t) for t in watchlist_tickers], return_exceptions=True
        )
        items: List[AnalystRatingItemResponse] = [
            it for r in results if isinstance(r, list) for it in r
        ]
        if not items:
            return []

        # Most notable first: upgrades/downgrades above reiterations
        rank = {"upgrade": 0, "downgrade": 1, "initiate": 2, "reiterate": 3}
        items.sort(key=lambda it: rank.get(it.rating_action, 4))

        # Dedup tickers for the sentence (a single ticker can now carry several
        # firm changes) while the count reflects the true number of changes.
        unique_tickers = list(dict.fromkeys(it.ticker for it in items))
        count_label = (
            "1 rating change" if len(items) == 1 else f"{len(items)} rating changes"
        )
        description = (
            f"{count_label} on {_join_tickers(unique_tickers)} {_ROLLUP_WINDOW_LABEL}."
        )
        return [
            AlertResponse(
                type="analyst_rating",
                title="Analyst Ratings",
                description=description,
                time_window_label=_ROLLUP_WINDOW_LABEL,
                analyst_rating_items=items,
            )
        ]

    # ── Insider Transaction Alerts ──────────────────────────────────

    async def _get_insider_transaction_alerts(
        self,
        watchlist_tickers: List[str],
        asset_types: Optional[Dict[str, str]] = None,
    ) -> List[AlertResponse]:
        """Roll up recent notable insider (Form 4) transactions into at most
        two alerts: one "Insider Bought" and one "Insider Sold".

        One `insider-trading/search` call per EQUITY ticker, through a 10-min per-ticker
        cache and a bounded gate. Coins, indices and commodities are skipped before the
        call: that endpoint is entitled and NOT symbol-gated (`fmp_entitlements`), so a
        BTCUSD row used to make a real HTTP round trip to be told nothing — not a pre-HTTP
        `FMPNotEntitledException`. `asset_types` is the stored column, a hint only;
        `resolve_asset_class` falls back to the symbol's shape.
        """
        if not watchlist_tickers:
            return []
        asset_types = asset_types or {}

        cutoff = datetime.now() - timedelta(days=_ROLLUP_WINDOW_DAYS)
        MIN_AMOUNT = 100_000  # $100K threshold to reduce noise
        gate = asyncio.Semaphore(_PER_TICKER_FANOUT_CONCURRENCY)
        # Inside a feed build with a time budget (`_feed_budget`): a roll-up past its TTL is
        # served while a background read refreshes it; a missing one waits only until the
        # deadline, and the section is then marked cut (the build serves the user's last
        # good insider cards instead of a partial list).
        budget = _feed_budget.get()

        async def _fetch_one(
            ticker: str,
        ) -> Optional[Tuple[str, InsiderTransactionItemResponse, float]]:
            """Return the most notable insider transaction per ticker, if any.

            Returns (action_word, item, raw_amount).
            """
            key = (ticker or "").upper()
            if not key:
                return None
            if resolve_asset_class(key, asset_types.get(ticker)).lower() not in _CLASSIFIABLE_ASSET_TYPES:
                return None
            if budget is not None:
                return await _within_budget(ticker, key, budget)
            hit, cached = _insider_cache_get(key)
            if hit:
                return cached
            async with gate:
                result, measured = await _fetch_uncached(ticker)
            # Only a MEASURED answer is cached (a genuine "no notable Form 4 in the window"
            # included). A failed fetch — an FMP 429 while the cold fan-out is over the
            # minute budget, a 5xx — used to be stored as `None` for the full TTL,
            # process-wide, so every user's feed read "no insider activity" for those
            # tickers for 10 minutes (W2 regress-C-3).
            if measured:
                _insider_cache_set(key, result)
            return result

        async def _within_budget(
            ticker: str, key: str, budget: _FeedBudget
        ) -> Optional[Tuple[str, InsiderTransactionItemResponse, float]]:
            entry = _insider_cache.get(key)
            keep: Optional[Tuple[Optional[Tuple[str, InsiderTransactionItemResponse, float]]]] = None
            if entry is not None:
                age = _time.monotonic() - entry[0]
                if age <= INSIDER_CACHE_TTL:
                    return entry[1]
                if age <= _INSIDER_STALE_MAX_SECONDS:
                    keep = (entry[1],)
            state, got = await _refresh_within_budget(
                _INSIDER_READS, key, lambda: _read_and_store(ticker, key), budget,
            )
            if state == _READ_DONE and got[1]:
                return got[0]
            # Still running, or the read FAILED (never kept as "no activity"): the roll-up
            # it was refreshing, else nothing for this ticker.
            if keep is not None:
                budget.mark_behind("insider_transaction_alerts", key)
                return keep[0]
            if state == _READ_RUNNING:
                budget.mark_cut("insider_transaction_alerts", key)
            return None

        async def _read_and_store(
            ticker: str, key: str
        ) -> Tuple[Optional[Tuple[str, InsiderTransactionItemResponse, float]], bool]:
            result, measured = await _fetch_uncached(ticker)
            # Same rule as the unbudgeted path: only a MEASURED answer is cached.
            if measured:
                _insider_cache_set(key, result)
            return result, measured

        async def _fetch_uncached(
            ticker: str,
        ) -> Tuple[Optional[Tuple[str, InsiderTransactionItemResponse, float]], bool]:
            """(alert or None, measured). `measured` is False when the fetch FAILED —
            including `get_insider_trading`'s own `[]`-on-rate-limit degradation, which
            surfaces here as an `EmptyAfterFailure`-style marker or a raise."""
            try:
                # A busy company files thirty lines in a day; a hundred cost the same one call.
                trades = await self.fmp.get_insider_trading(ticker, limit=100)
            except Exception as exc:
                logger.warning("Insider trading for %s failed: %s", ticker, exc)
                return None, False
            if getattr(trades, "fetch_failed", False):
                return None, False
            if not isinstance(trades, list) or not trades:
                return None, True

            # Aggregate by (insider_name, transaction_date, action) because
            # Form 4 filings often split one decision across many small rows. A Form 4/A
            # repeats its original's lines under the SAME trade date, so it is collapsed
            # first — summed into one bucket, a restated $1.3M sale read as $2.5M.
            buckets: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
            # Only the stock itself: a P-Purchase of preferred shares, notes or warrants is
            # not "Insider bought". Lenient (`strict=False`): an unlabeled or unusual equity
            # label still alerts. Filtered BEFORE supersession (`prepare_insider_rows`'
            # order), so a warrant-only 4/A can never be read as a correction of a stock line.
            equity = [
                t for t in trades
                if isinstance(t, dict) and is_equity_line(t.get("securityName"), strict=False)
            ]
            for tx in supersede_form4_amendments(equity):
                date_str = tx.get("transactionDate") or tx.get("filingDate") or ""
                dt = _parse_date(date_str)
                if dt is None or dt < cutoff:
                    continue

                # Shared classifier keeps this in lockstep with the Holders
                # tab — only surface trades the Holders tab would label
                # "Informative Buy/Sell". Option exercises, tax withholding,
                # and composite S+OE sales are filtered out.
                action_word, informative = classify_for_alerts(
                    tx.get("transactionType") or ""
                )
                if not informative:
                    continue

                # `_finite_or_none`, NOT bare float() — the rest of this file already
                # does this and these two lines were the gap.
                #
                # A bare `NaN` token in FMP's body parses cleanly (Python's json accepts
                # it), `NaN or 0` KEEPS the NaN because NaN is truthy, `float(nan)` does
                # not raise so `except (TypeError, ValueError)` never fires, and
                # `nan <= 0` is False so the row is not skipped. The NaN then lands in
                # `InsiderTransactionItemResponse.raw_amount`, which is a REQUIRED float,
                # and Starlette renders with allow_nan=False → the WHOLE Tracking feed
                # 500s from inside the renderer, past this function's own error handling.
                shares = _finite_or_none(tx.get("securitiesTransacted"))
                price = _finite_or_none(tx.get("price"))
                if shares is None or price is None:
                    continue
                amount = shares * price
                if not math.isfinite(amount) or amount <= 0:
                    continue

                insider_name, insider_title = _insider_name_and_title(tx)
                key = (insider_name, date_str, action_word)
                bucket = buckets.setdefault(
                    key,
                    {
                        "insider_title": insider_title,
                        "amount": 0.0,
                        "dt": dt,
                    },
                )
                bucket["amount"] += amount

            if not buckets:
                return None, True

            best: Optional[Tuple[Tuple[str, str, str], Dict[str, Any]]] = None
            for key, bucket in buckets.items():
                if bucket["amount"] < MIN_AMOUNT:
                    continue
                if best is None or bucket["amount"] > best[1]["amount"]:
                    best = (key, bucket)
            if best is None:
                return None, True

            (insider_name, _, action_word), bucket = best
            item = InsiderTransactionItemResponse(
                ticker=ticker.upper(),
                insider_name=insider_name,
                insider_title=bucket["insider_title"],
                amount=_format_amount(bucket["amount"]),
                raw_amount=bucket["amount"],
                day=bucket["dt"].day,
                month=bucket["dt"].strftime("%b").upper(),
            )
            return (action_word, item, bucket["amount"]), True

        results = await asyncio.gather(
            *[_fetch_one(t) for t in watchlist_tickers], return_exceptions=True
        )

        action_groups: Dict[str, List[InsiderTransactionItemResponse]] = {
            "bought": [],
            "sold": [],
        }
        action_totals: Dict[str, float] = {"bought": 0.0, "sold": 0.0}
        for res in results:
            if not isinstance(res, tuple):
                continue
            action_word, item, raw_amount = res
            action_groups[action_word].append(item)
            action_totals[action_word] += raw_amount

        alerts: List[AlertResponse] = []
        for action_word in ("bought", "sold"):
            items = action_groups[action_word]
            if not items:
                continue
            # Largest first by the EXACT numeric amount — never by re-parsing the
            # formatted label (rounding collisions like "$1000K" vs "$1.0M" can
            # otherwise order a smaller position above a larger one).
            items.sort(key=lambda it: it.raw_amount, reverse=True)
            total_label = _format_amount(action_totals[action_word])
            title = "Insider Bought" if action_word == "bought" else "Insider Sold"
            description = (
                f"{_join_tickers([it.ticker for it in items])} {_INSIDER_WINDOW_LABEL}"
                f" — totaling {total_label}."
            )
            alerts.append(
                AlertResponse(
                    type="insider_transaction",
                    title=title,
                    description=description,
                    action=action_word,
                    total_amount=total_label,
                    time_window_label=_INSIDER_WINDOW_LABEL,
                    insider_transaction_items=items,
                )
            )

        return alerts


# ── Helpers ─────────────────────────────────────────────────────────




def _format_amount_or_range(
    bounds: List[Tuple[float, Optional[float]]],
    midpoint_sum: float,
    is_congress: bool = False,
) -> str:
    """Format a rolled-up whale amount honestly.

    ``bounds`` is a list of ``(low, high)`` per underlying trade. Institutional
    (13F) trades are exact points (``low == high``); congressional trades are
    STOCK Act ranges.

    - ``is_congress`` True → ALWAYS render as a range/estimate, never a precise
      dollar (a malformed/single-value congress bucket collapses to
      ``low == high`` but must still not fake precision).
    - Otherwise → collapse to the single exact figure (13F-only bucket).
    """
    if not bounds:
        return _format_amount(midpoint_sum)
    if is_congress:
        low, high = sum_amount_bounds(bounds)
        # Malformed / single-value congress bounds collapse to low == high;
        # format_amount_range would then emit a bare precise dollar. Never show
        # false precision for a congressperson — mark it an estimate (or "—").
        if high is not None and abs(high - low) < 1.0:
            return f"~{_format_amount(low)}" if low >= 1.0 else "—"
        return format_amount_range(low, high)
    return _format_amount(midpoint_sum)


def _amount_sort_key(label: str) -> float:
    """Convert a $X.XB / $X.XM / $XK label back to a float for sorting."""
    if not label:
        return 0.0
    s = label.replace("$", "").replace(",", "").strip()
    mult = 1.0
    if s.endswith("B"):
        mult, s = 1_000_000_000.0, s[:-1]
    elif s.endswith("M"):
        mult, s = 1_000_000.0, s[:-1]
    elif s.endswith("K"):
        mult, s = 1_000.0, s[:-1]
    try:
        return float(s) * mult
    except ValueError:
        return 0.0


def _join_tickers(tickers: List[str], max_visible: int = 4) -> str:
    """Join tickers for card descriptions, truncating long lists."""
    if not tickers:
        return ""
    if len(tickers) <= max_visible:
        return ", ".join(tickers)
    head = ", ".join(tickers[:max_visible])
    return f"{head} and {len(tickers) - max_visible} more"


def _insider_name_and_title(tx: Dict[str, Any]) -> Tuple[str, str]:
    """A Form 4 row's filer, worded as on the Holders tab: ("Timothy S. Teter", "EVP, General
    Counsel and Sec"), from FMP's "Teter Timothy S." and "officer: EVP, General Counsel and Sec".
    A row with no name or no role reads "Insider", never an invented "Officer"."""
    name, role = tx.get("reportingName"), tx.get("typeOfOwner")
    title = clean_role_title(role) if isinstance(role, str) and role.strip() else "Insider"
    # A value that is not text is no name: the shared cleaner takes text only.
    return _display_name(name if isinstance(name, str) else None), title[:1].upper() + title[1:]


def _opt_float(value: Any) -> Optional[float]:
    """Return ``float(value)`` when possible, else ``None``."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_date(date_str: str) -> Optional[datetime]:
    """Parse a date string in common FMP formats."""
    if not date_str:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue
    return None


_RATING_RANK = {
    "strong sell": 0, "sell": 1, "underperform": 1, "underweight": 1,
    "hold": 2, "neutral": 2, "market perform": 2, "equal-weight": 2, "equal weight": 2,
    "buy": 3, "overweight": 3, "outperform": 3, "accumulate": 3,
    "strong buy": 4, "conviction buy": 4,
}


def _infer_rating_action(previous: str, new: str) -> str:
    """Infer upgrade/downgrade/reiterate from two rating labels."""
    prev = _RATING_RANK.get(previous.strip().lower())
    curr = _RATING_RANK.get(new.strip().lower())
    if prev is None or curr is None:
        return "reiterate"
    if curr > prev:
        return "upgrade"
    if curr < prev:
        return "downgrade"
    return "reiterate"
